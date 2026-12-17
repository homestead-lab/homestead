#!/usr/bin/env python3
"""Validate a kernel or platform version the way people install Homestead
(issue #1348, section 5.4).

On a CI runner with /dev/kvm: boot a fresh Ubuntu minimal cloud image, optionally
with a candidate kernel installed and booted, install Homestead with the
published installer and its defaults (k3s, Longhorn, KubeVirt), and run the
smoke checks:

- k3s and Homestead Ready;
- a Longhorn ReadWriteOnce and a ReadWriteMany volume written and read back;
- a KubeVirt VM and a live serial console, a CDI import and node-probe telemetry;
- a Longhorn snapshot backed up to an external S3 store, restored to a separate volume and read;
- two unclean restarts, including one with Longhorn reporting disk pressure.
  Read-only pods verify the original markers after each new boot.

The KubeVirt VM is a third level of virtualisation on a CI runner, so it runs
in KubeVirt's emulation mode: QEMU, its threads and the host's AppArmor
profile are the same, which is what the check is for.

Writes results.json: each check, passed or failed, with what it saw, and the
features a failure affects. Exits 1 when a check failed.

    python3 tests/integration/validation_vm.py [--kernel PACKAGE=VERSION] [--release resolute]
"""
import argparse
import json
import os
import pathlib
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import urllib.request
import urllib.error
import uuid
from contextlib import contextmanager, ExitStack

import validation_checks as checks
import validation_platform as platform_checks
import validation_checkout

# Ubuntu minimal, as Homestead recommends (Installing on k3s).
IMAGE = "https://cloud-images.ubuntu.com/minimal/daily/{release}/current/{release}-minimal-cloudimg-amd64.img"
INSTALLER = "https://raw.githubusercontent.com/homestead-lab/homestead/main/scripts/install.sh"
SSH_PORT = 2222
APPARMOR = "kernel.apparmor_restrict_unprivileged_unconfined"
SMOKE_CHECKS = {"install", "homestead", "volumes", "node-probe", "cdi-import", "vm", "console", "backup-restore", "unclean-restart"}
NATIVE_CHECKS = SMOKE_CHECKS | {"pressure-install", "pressure-homestead", "disk-pressure-restart"}
AFFECTS = {"homestead": ["homestead"], "volumes": ["longhorn"], "vm": ["kubevirt"], "unclean-restart": ["homestead", "longhorn"]}
AFFECTS.update({"disk-pressure-restart": ["homestead", "longhorn"], "backup-restore": ["longhorn"], "pressure-install": ["homestead"],
                "pressure-homestead": ["homestead"],
                "console": ["kubevirt"], "cdi-import": ["cdi"], "node-probe": ["nodeprobe"]})


def log(message):
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


class Guest:
    def __init__(self, work, key, address="127.0.0.1", port=SSH_PORT):
        self.work, self.key = work, key
        self.address, self.port = address, port

    def ssh(self, command, timeout=600, check=True, stdin=None, input_text=None, errors="strict"):
        done = subprocess.run(["ssh", "-i", str(self.key), "-p", str(self.port), "-o", "StrictHostKeyChecking=no",
                               "-o", "UserKnownHostsFile=/dev/null", "-o", "ConnectTimeout=10", "-o", "LogLevel=ERROR",
                               f"ubuntu@{self.address}", command], capture_output=True, text=True, timeout=timeout,
                              stdin=stdin, input=input_text, errors=errors)
        if check and done.returncode != 0:
            raise RuntimeError(f"{command[:80]}: exit {done.returncode}: {done.stdout[-900:]}\n{done.stderr[-900:]}")
        return done.stdout

    rke2 = False

    def kubectl(self, args, **options):
        tool = ("sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml " if self.rke2
                else "sudo k3s kubectl ")
        return self.ssh(tool + args, **options)

    def wait_ssh(self, seconds):
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                if "up" in self.ssh("echo up", timeout=20, check=False):
                    return
            except subprocess.TimeoutExpired:
                pass
            time.sleep(5)
        raise RuntimeError("the guest did not answer on SSH")

    def wait(self, what, check, seconds, every=10):
        deadline, last = time.time() + seconds, ""
        while time.time() < deadline:
            try:
                last = check()
                if last is True:
                    return
            except (RuntimeError, subprocess.TimeoutExpired) as error:
                last = str(error)[-300:]
            time.sleep(every)
        raise RuntimeError(f"{what} did not happen within {seconds // 60} minutes; last seen: {last}")


def boot(work, release, kernel, sysctls, base, console, network=None, boot_selection=""):
    """The cloud image, a cloud-init seed, and QEMU started with KVM."""
    if not base.exists():
        log(f"downloading the {release} cloud image")
        urllib.request.urlretrieve(IMAGE.format(release=release), base)
    disk = work / "disk.qcow2"
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", str(base), str(disk), "60G"], check=True)
    key = work / "key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    runcmd = ["echo 1 > /proc/sys/kernel/sysrq"]
    for setting in sysctls:
        # A workaround the list records, tried as it would be on a host: now and for every boot.
        name, value = setting.split("=", 1)
        runcmd += [f"echo '{name} = {value}' >> /etc/sysctl.d/90-validation.conf", f"sysctl -w {name}={value}"]
    if kernel:
        package, version = kernel.split("=", 1)
        abi = package[len("linux-image-"):]
        runcmd += [f"apt-get update -qq",
                   f"DEBIAN_FRONTEND=noninteractive apt-get install -y -qq {package}={version} linux-modules-{abi}={version}",
                   (boot_selection + " && " if boot_selection else "") + "touch /var/lib/cloud/candidate-installed", "reboot"]
    user_data = "#cloud-config\n" + json.dumps({
        "users": [{"name": "ubuntu", "sudo": "ALL=(ALL) NOPASSWD:ALL", "shell": "/bin/bash",
                   "ssh_authorized_keys": [key.with_suffix(".pub").read_text().strip()]}],
        "growpart": {"mode": "auto", "devices": ["/"]}, "runcmd": runcmd})
    (work / "user-data").write_text(user_data)
    name = network["name"] if network else "node-1"
    (work / "meta-data").write_text(f"instance-id: validation-{name}\nlocal-hostname: {name}\n")
    seed = work / "seed.img"
    cloud = ["cloud-localds"]
    cpus = max(2, os.cpu_count() or 2)
    memory = int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 2 * 0.8)
    device = "virtio-net-pci,netdev=n0"
    netdev = f"user,id=n0,hostfwd=tcp:127.0.0.1:{SSH_PORT}-:22"
    if network:
        address, gateway, mac = (network[k] for k in ("address", "gateway", "mac"))
        config = {"version": 2, "ethernets": {"lan": {"match": {"macaddress": mac},
                  "addresses": [address + "/24"], "routes": [{"to": "default", "via": gateway}],
                  "nameservers": {"addresses": [gateway]}}}}
        config_file = work / "network-config"
        config_file.write_text(json.dumps(config))
        cloud.append("--network-config=" + str(config_file))
        netdev = f"tap,id=n0,ifname={network['tap']},script=no,downscript=no"
        device += ",mac=" + mac
        cpus, memory = 2, network["memory"]
    subprocess.run(cloud + [str(seed), str(work / "user-data"), str(work / "meta-data")], check=True)
    log(f"booting with {cpus} CPUs and {memory} MiB")
    qemu = subprocess.Popen(["qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-smp", str(cpus), "-m", str(memory),
                             "-drive", f"file={disk},if=virtio", "-drive", f"file={seed},if=virtio,format=raw",
                             "-netdev", netdev, "-device", device,
                             "-display", "none", "-serial", f"file:{console}"])
    return qemu, Guest(work, key, network["address"], 22) if network else Guest(work, key)


def install(guest, kernel, pin="", homestead="", host_package="", checkout=None, installer_ref=None, join=None):
    if kernel:
        package = kernel.split("=", 1)[0]
        guest.wait("the candidate kernel's boot",
                   lambda: package[len("linux-image-"):] in guest.ssh("test -f /var/lib/cloud/candidate-installed && uname -r", check=False) or "not yet",
                   1500, every=15)
    if host_package:
        install_host_package(guest, host_package)
    log("running the installer, as a person would")
    # The answers a person accepting the defaults gives; unattended, the
    # installer asks for each one it would otherwise show.
    env = ("HS_VERSION_POLICY=custom HS_ROLE=new HS_DIST=k3s HS_LONGHORN=yes HS_KUBEVIRT=yes HS_NODEPROBE=yes HS_CONSOLE=yes "
           "HS_LONGHORN_VOLUME=0 HS_NODE_IP=$(hostname -I | cut -d' ' -f1) HS_YES=1")
    if pin:
        if pin.startswith("HS_DIST="):
            env = env.replace("HS_DIST=k3s ", "")
        env += " " + pin
    if homestead:
        env += f" HS_VERSION={homestead}"
    if checkout:
        installer = validation_checkout.prepare(guest, *checkout)
        if homestead:
            if not re.fullmatch(r"\d+\.\d+\.\d+(?:-dev\.\d+)?", homestead):
                raise ValueError("invalid Homestead version for the checkout manifest")
            guest.ssh(f"sudo ln -s main {validation_checkout.ASSETS}/v{homestead}")
        env += " HOMESTEAD_REF=main"
    else:
        installer = "/tmp/install.sh"
        source = INSTALLER
        if installer_ref is not None:
            if not re.fullmatch(r"v\d+\.\d+\.\d+(?:-dev\.\d+)?", installer_ref):
                raise ValueError("the combination installer must be a versioned Homestead release")
            source = INSTALLER.replace("/main/", f"/{installer_ref}/")
        guest.ssh(f"curl --retry 3 -fsSL {source} -o {installer}")
    if join:
        server, token, storage_path = join
        env = env.replace("HS_ROLE=new", "HS_ROLE=server") + " HS_SERVER=" + shlex.quote(server)
        env += " HS_LONGHORN_DATA_PATH=" + shlex.quote(storage_path)
        guest.ssh(f'read -r token && sudo env HS_TOKEN="$token" {env} sh {installer} > /tmp/install.log 2>&1',
                  input_text=token + "\n", timeout=3600)
        return
    def launch(options):
        guest.ssh(f"sudo {options} sh {installer} > /tmp/install.log 2>&1 "
                  "|| (tail -n 60 /tmp/install.log; exit 1)", timeout=3600)
    try:
        launch(env)
    except RuntimeError as error:
        if "k3s's release could not be found" not in str(error) or "HS_K8S_VERSION=" in env:
            raise
        # The installer falls back to the latest public release when the
        # channel is unavailable. Resolve that fallback from the outer runner.
        request = urllib.request.Request("https://api.github.com/repos/k3s-io/k3s/releases/latest",
                                         headers={"User-Agent": "homestead-validation"})
        with urllib.request.urlopen(request, timeout=30) as response:
            version = json.load(response)["tag_name"]
        if not re.fullmatch(r"v\d+\.\d+\.\d+\+k3s\d+", version):
            raise ValueError("k3s did not return a stable release")
        log(f"guest could not resolve the k3s channel; retrying the installer with {version}")
        launch(f"{env} HS_K8S_VERSION={version}")


def install_host_package(guest, selection):
    if not re.fullmatch(r"(apparmor|linux-firmware)=[0-9][A-Za-z0-9.+:~\-]*", selection):
        raise ValueError("unsupported host package or version")
    guest.ssh("sudo cloud-init status --wait >/dev/null && sudo apt-get update -qq && "
              f"sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq {shlex.quote(selection)}")
    old_boot = guest.ssh("cat /proc/sys/kernel/random/boot_id").strip()
    guest.ssh("sudo systemctl reboot", check=False)
    guest.wait("candidate package reboot", lambda: new_boot(guest, old_boot), 600)
    name, version = selection.split("=", 1)
    actual = guest.ssh("dpkg-query -W -f='${Version}' " + name).strip()
    if actual != version:
        raise ValueError(f"{name} is {actual}, expected {version}")


def new_boot(guest, previous):
    value = guest.ssh("cat /proc/sys/kernel/random/boot_id", timeout=15, check=False).strip()
    return bool(re.fullmatch(r"[0-9a-f-]{36}", value)) and value != previous


def homestead_ready(guest):
    out = guest.kubectl("-n lab get deploy homestead -o jsonpath='{.status.readyReplicas}'", check=False).strip()
    return True if out == "1" else f"homestead ready replicas: {out or 'none'}"


VM = """
apiVersion: kubevirt.io/v1
kind: VirtualMachineInstance
metadata: {name: smoke-vm, namespace: default}
spec:
  domain:
    devices:
      disks:
      - {name: root, disk: {bus: virtio}}
      - {name: cloudinit, disk: {bus: virtio}}
    resources: {requests: {memory: 128Mi}}
  volumes:
  - name: root
    containerDisk: {image: quay.io/kubevirt/cirros-container-disk-demo:latest}
  - name: cloudinit
    cloudInitNoCloud:
      userData: |
        #!/bin/sh
        echo "console ready" > /dev/ttyS0
"""


def apply(guest, manifest):
    guest.kubectl("apply -f - <<'EOF'\n" + textwrap.dedent(manifest) + "\nEOF")


class VMCrash(Exception):
    """A terminal guest crash should not use the retry budget for API reads."""


def vm_running(guest, since):
    phase = guest.kubectl("-n default get vmi smoke-vm -o jsonpath='{.status.phase}'", check=False).strip()
    crashed = guest.kubectl("-n default get events --field-selector involvedObject.name=smoke-vm "
                            "-o jsonpath='{range .items[*]}{.reason}: {.message}{\"\\n\"}{end}'", check=False)
    if "crashed" in crashed.lower() or phase == "Failed":
        raise VMCrash(f"the VM crashed: {crashed[-1200:]}")
    if phase != "Running":
        return f"VM phase: {phase or 'not there'}"
    return True if time.time() - since >= 60 else "running, watching for a minute"


def check(results, name, fn):
    started = time.time()
    try:
        fn()
        results.append({"check": name, "passed": True, "seconds": int(time.time() - started)})
        log(f"PASS {name}")
    except Exception as error:
        entry = {"check": name, "passed": False, "seconds": int(time.time() - started),
                 "detail": str(error)[-1500:], "affects": AFFECTS.get(name, [])}
        if isinstance(error, urllib.error.URLError) or (name in ("install", "pressure-install") and any(
                msg in str(error) for msg in ("release could not be found", "Could not resolve host", "Could not resolve '",
                                              "API rate limit exceeded", "Temporary failure resolving"))):
            entry["inconclusive"] = True
        results.append(entry)
        log(f"FAIL {name}: {error}")


def version_check(results, guest, candidate, name="platform-version"):
    proof = {}
    check(results, name, lambda: proof.update(platform_checks.identify(guest, candidate)))
    results[-1].update(proof)


@contextmanager
def fresh_guest(work, args, prefix):
    # The read-only Ubuntu cloud image is shared. Each install gets its own
    # disk, cloud-init seed and SSH key, and releases its disk before the next.
    console = work / ("console.log" if prefix == "smoke" else "pressure-console.log")
    with tempfile.TemporaryDirectory(prefix=prefix + "-", dir=work) as tmp:
        qemu, guest = boot(pathlib.Path(tmp), args.release, args.kernel, args.sysctl,
                           work / f"{args.release}.img", console, boot_selection=getattr(args, "boot_selection", ""))
        try:
            guest.wait_ssh(900)
            yield guest
        finally:
            qemu.terminate()
            try:
                qemu.wait(timeout=30)
            except subprocess.TimeoutExpired:
                qemu.kill()
                qemu.wait()


def configure_install(args, guest, checkout):
    pin = ""
    if args.platform:
        part, _ = platform_checks.selection(args.platform)
        pin = platform_checks.pin(args.platform)
        guest.rke2 = part == "rke2"
    install(guest, args.kernel, pin, args.homestead, args.host_package, checkout)
    if checkout:
        deployed = guest.kubectl("-n lab get deployment homestead "
                                 "-o jsonpath='{.spec.template.spec.containers[?(@.name==\"homestead\")].image}'")
        if deployed.strip() != checkout[0]:
            raise RuntimeError("The installed Homestead deployment does not use the checkout image")


def apparmor_reading(guest):
    at, value = guest.ssh("date +%s && sysctl -n " + APPARMOR, timeout=20).strip().splitlines()
    if value not in ("0", "1"):
        raise ValueError("Unable to observe the AppArmor setting")
    return {"at": int(at), "value": value}


def smoke(guest, marker, results, stores, *, observe_apparmor=False):
    check(results, "volumes", lambda: checks.seed(guest, marker))
    check(results, "node-probe", lambda: checks.telemetry(guest))
    check(results, "cdi-import", lambda: checks.import_disk(guest))
    since = time.time()
    readings = {}
    def exercise_vm():
        if observe_apparmor:
            readings["before"] = apparmor_reading(guest)
        try:
            apply(guest, VM)
            guest.wait("the VM running a minute", lambda: vm_running(guest, since), 1200)
        finally:
            if observe_apparmor:
                readings["after"] = apparmor_reading(guest)
    check(results, "vm", exercise_vm)
    if observe_apparmor:
        results[-1]["apparmor"] = readings
    if results[-1]["passed"]:
        check(results, "console", lambda: checks.console(guest))
    else:
        results.append({"check": "console", "passed": False, "blocked_by": "vm", "affects": ["kubevirt"]})
    def backup():
        stores.enter_context(checks.backup_store(guest))
        checks.backup_restore(guest, marker)
    check(results, "backup-restore", backup)


def restart(guest, marker, prefix, evidence, before, fixture, members=None, pressure_nodes=None):
    baseline = fixture.get("pressure_baseline")
    if prefix == "pressure":
        checks.seed(guest, marker, prefix)
        if baseline is not None:
            import qualification_pressure
            def healthy():
                baseline["normal"] = checks.pressure_snapshot(guest, members)
                try:
                    qualification_pressure.healthy_copies(baseline["normal"], fixture["boots"], pressured=False)
                except ValueError as error:
                    return str(error)
                return True
            guest.wait("all original copies healthy before simulating low disk space", healthy, 600)
        fixture["original_floor"] = (checks.pressure(guest, members, pressure_nodes) if members else checks.pressure(guest))
    control = fixture.get("pressure_control")
    marker_control = fixture.get("marker_control", control)
    options = {"pressure_control": marker_control} if marker_control is not None else {}
    if marker_control is not None:
        marker_control.setdefault("marker_mismatch", False)
    checks.read_holders(guest, marker, prefix, before, **options)
    if prefix == "pressure" and baseline is not None:
        baseline["pressured"] = checks.pressure_snapshot(guest, members)
        qualification_pressure.verify_baseline(baseline, fixture["boots"])
        if fixture["original_floor"] != baseline["normal"]["floor"]:
            raise ValueError("The storage baseline changed before the power cut")
    if control is not None:
        control["original_floor"] = fixture["original_floor"]
        control["before"] = checks.pressure_snapshot(guest, members)
    if members:
        import validation_ha
        validation_ha.reboot(members)
    else:
        previous = guest.ssh("cat /proc/sys/kernel/random/boot_id").strip()
        if not re.fullmatch(r"[0-9a-f-]{36}", previous):
            raise ValueError("No valid boot ID before the power cut")
        try:
            guest.ssh("sudo sh -c 'echo 1 > /proc/sys/kernel/sysrq; echo b > /proc/sysrq-trigger'", timeout=20, check=False)
        except subprocess.TimeoutExpired:
            pass  # A hard reset can leave SSH waiting. The new boot ID proves it ran.
        guest.wait("a new boot after the unclean restart", lambda: new_boot(guest, previous), 900)
    guest.wait("Homestead Ready after the restart", lambda: homestead_ready(guest), 1800)
    if control is None:
        checks.read_holders(guest, marker, prefix, evidence, **options)
    else:
        started = time.monotonic()
        try:
            checks.read_holders(guest, marker, prefix, evidence, **options)
        except RuntimeError:
            control["marker_wait_seconds"] = int(time.monotonic() - started)
            control["blocked"] = checks.pressure_snapshot(guest, members, blocked=True)
            raise


def network_trial(results, guest, part):
    prerequisite = platform_checks.PARTS.NETWORK_PREREQUISITES.get(part)
    if prerequisite:
        provider, version = prerequisite
        proof = {}
        def exercise_provider():
            proof.update(platform_checks.identify(guest, f"{provider}={version}"))
            platform_checks.network_check(guest, provider)
        check(results, "platform-network-prerequisite", exercise_provider)
        results[-1].update(proof, part=provider, required_by=part)
        if not results[-1]["passed"]:
            results[-1]["inconclusive"] = True
            results.append({"check": "platform-network", "part": part, "passed": False, "inconclusive": True,
                            "blocked_by": provider, "detail": f"{provider} {version} did not pass its network test"})
            return
    check(results, "platform-network", lambda: platform_checks.network_check(guest, part))
    results[-1].update(part=part, affects=[part])


def observe_pr_guest(guest, sysctls):
    return {"test_environment": platform_checks.environment(guest, sysctls or [APPARMOR + "=1"]),
            "machine_id": guest.ssh("cat /etc/machine-id").strip()}


def homestead_pod(guest):
    """The handoff Job shares labels with the app. Only inspect the deployment's ready pods."""
    rows = json.loads(guest.kubectl("-n lab get deployments,replicasets,pods -o json --request-timeout=15s",
                                    timeout=30))["items"]
    def resources(kind):
        return (r for r in rows if r["kind"] == kind and not r["metadata"].get("deletionTimestamp"))
    def owned(row, kind, uids):
        return any(o.get("controller") and o.get("kind") == kind and o.get("uid") in uids
                   for o in row["metadata"].get("ownerReferences", []))
    app = next((r for r in resources("Deployment") if r["metadata"]["name"] == "homestead"), None)
    if not app:
        raise RuntimeError("Waiting for the Homestead deployment")
    images = [c["image"] for c in app["spec"]["template"]["spec"]["containers"] if c["name"] == "homestead"]
    replicas = {r["metadata"]["uid"] for r in resources("ReplicaSet")
                if owned(r, "Deployment", {app["metadata"]["uid"]})}
    pending = []
    for pod in resources("Pod"):
        if not owned(pod, "ReplicaSet", replicas):
            continue
        status = pod.get("status", {})
        if (status.get("phase") == "Running"
                and any(c["type"] == "Ready" and c["status"] == "True" for c in status.get("conditions", []))
                and len(images) == 1 and any(c["name"] == "homestead" and c["image"] == images[0]
                                              for c in pod["spec"]["containers"])):
            return shlex.quote("pod/" + pod["metadata"]["name"])
        reasons = [c["state"]["waiting"].get("reason", "waiting")
                   for c in status.get("containerStatuses", []) if "waiting" in c.get("state", {})]
        phase = status.get("phase", "unknown")
        pending.append(f"{pod['metadata']['name']} {phase} {' '.join(reasons)}".strip())
    detail = ", ".join(pending) or "no active pods owned by the deployment"
    raise RuntimeError("Waiting for a ready Homestead pod owned by the current deployment: " + detail)


def observe_pr_restart(guest, sysctls):
    reading = apparmor_reading(guest)
    observed = observe_pr_guest(guest, sysctls or [APPARMOR + "=" + reading["value"]])
    if not sysctls and reading["value"] == "0":
        # The host controller persists its own one-time result. Neither change
        # the setting nor infer who changed it from the runtime value alone.
        name = guest.ssh("hostname").strip()
        receipt = json.loads(guest.kubectl(f"-n lab exec {homestead_pod(guest)} -c homestead -- cat /data/apparmor-fix.json")).get(name) or {}
        conf = guest.ssh("cat /etc/sysctl.d/91-homestead-apparmor.conf")
        assignments = [line.strip() for line in conf.splitlines() if line.strip() and not line.lstrip().startswith("#")]
        observed["apparmor_remediation"] = {"node": name, "result": receipt.get("result"), "applied_at": receipt.get("at"),
                                            "observed_at": reading["at"], "persistent": assignments == [APPARMOR + " = 0"]}
    return observed


def run(args):
    work = pathlib.Path(args.work or tempfile.mkdtemp(prefix="homestead-validation-")).resolve()
    work.mkdir(parents=True, exist_ok=True)
    results = []
    checkout = validation_checkout.build(work) if args.checkout else None
    pr_smoke = getattr(args, "pr_qualification", False)
    trials = [("smoke", "unclean-restart")]
    if not pr_smoke:
        trials.append(("pressure", "disk-pressure-restart"))
    for prefix, trial in trials:
        try:
            with fresh_guest(work, args, prefix) as guest, ExitStack() as stores:
                check(results, "install" if prefix == "smoke" else "pressure-install",
                      lambda: configure_install(args, guest, checkout))
                if checkout:
                    results[-1]["checkout_image"] = checkout[0]
                if not results[-1]["passed"]:
                    break
                ready = "homestead" if prefix == "smoke" else "pressure-homestead"
                check(results, ready, lambda: guest.wait("Homestead Ready", lambda: homestead_ready(guest), 1800))
                if not results[-1]["passed"]:
                    continue
                if pr_smoke:
                    results[-1].update(observe_pr_guest(guest, args.sysctl))
                if args.platform:
                    part, version = platform_checks.selection(args.platform)
                    version_check(results, guest, args.platform,
                                  "platform-version" if prefix == "smoke" else "platform-version-pressure")
                    if not results[-1]["passed"]:
                        continue
                marker = uuid.uuid4().hex
                if prefix == "smoke":
                    if args.platform and "platform-network" in platform_checks.PARTS.REGISTRY[part].checks:
                        network_trial(results, guest, part)
                    smoke(guest, marker, results, stores, observe_apparmor=pr_smoke)
                if args.platform:
                    first = next((row for row in results if row["check"] == "platform-inventory"), {})
                    versions = (platform_checks.pressure_inventory(guest, first["installed_with"])
                                if prefix == "pressure" and first.get("installed_with") else platform_checks.inventory(guest))
                    environment = platform_checks.environment(guest, args.sysctl)
                    name = "platform-inventory" if prefix == "smoke" else "platform-inventory-pressure"
                    results.append({"check": name, "passed": versions.get(part) == version,
                                    "installed_with": versions, "test_environment": environment})
                    if prefix == "pressure":
                        if first.get("installed_with") != versions or first.get("test_environment") != environment:
                            results[-1].update(passed=False, inconclusive=True,
                                               detail="The two guests did not report the same platform and host versions.")
                before, evidence, fixture = {}, {}, {}
                if pr_smoke:
                    fixture["marker_control"] = {"marker_mismatch": False}
                check(results, trial, lambda: restart(guest, marker, prefix, evidence, before, fixture))
                results[-1].update(before_restart=before, volumes=evidence)
                if pr_smoke:
                    results[-1]["marker_mismatch"] = fixture["marker_control"]["marker_mismatch"]
                    if results[-1]["passed"]:
                        results[-1].update(observe_pr_restart(guest, args.sysctl))
                try:
                    (work / f"{prefix}-recovery.txt").write_text(checks.recovery_diagnostics(guest, prefix, evidence))
                    (work / ("cluster.txt" if prefix == "smoke" else "pressure-cluster.txt")).write_text(
                        guest.kubectl("get nodes,pods -A -o wide", check=False)
                        + guest.kubectl("get events -A --sort-by=.lastTimestamp", check=False)[-18000:])
                except (RuntimeError, subprocess.TimeoutExpired) as error:
                    log(f"{prefix} recovery diagnostics incomplete: {error}")
                if checkout and fixture.get("original_floor") and evidence and not results[-1]["passed"]:
                    # Record recovery after relief separately from the native unattended result.
                    results[-1]["after_pressure_released"] = checks.after_pressure(guest, fixture["original_floor"], marker)
        except Exception as error:
            entry = {"check": f"{prefix}-guest", "passed": False, "detail": str(error)[-1500:], "affects": ["homestead"]}
            if isinstance(error, urllib.error.URLError):
                entry["inconclusive"] = True
            results.append(entry)
    return results, work


def originals_verified(row, prefix):
    for field in ("before_restart", "volumes"):
        markers = row.get(field) or {}
        if set(markers) != {"rwo", "rwx"} or not all(
                item.get("reader") == f"{prefix}-{mode}-reader" and item.get("verified") is True
                and item.get("detail") == "original marker matched" for mode, item in markers.items()):
            return False
    return True


def native_passed(results):
    by_name = {row["check"]: row for row in results}
    return (len(by_name) == len(results) and NATIVE_CHECKS <= by_name.keys() and all(row["passed"] is True for row in results)
            and originals_verified(by_name["unclean-restart"], "smoke") and originals_verified(by_name["disk-pressure-restart"], "pressure"))


def qualify_pr(results, workaround, revision):
    """Check the validator under ordinary disk conditions; this cannot certify a kernel."""
    by_name = {row["check"]: row for row in results}
    if set(by_name) != SMOKE_CHECKS or len(results) != len(by_name):
        raise ValueError("The standalone rehearsal has missing, extra or duplicate checks")
    if any(type(row.get("passed")) is not bool or row.get("inconclusive") for row in results):
        raise ValueError("A standalone check was inconclusive")
    if (not re.fullmatch(r"[0-9a-f]{40}", revision)
            or by_name["install"].get("checkout_image") != "docker.io/library/homestead-validation:" + revision):
        raise ValueError("The guest must run the exact checkout under test")
    failures = {name for name, row in by_name.items() if not row["passed"]}
    unexpected = failures - {"vm", "console"}
    if unexpected:
        raise ValueError("Unexpected failed checks: " + ", ".join(sorted(unexpected)))
    guest, reboot = by_name["homestead"], by_name["unclean-restart"]
    if not re.fullmatch(r"[0-9a-f]{32}", guest.get("machine_id", "")) or reboot.get("machine_id") != guest["machine_id"]:
        raise ValueError("The ordinary restart must preserve the guest's machine identity")
    env = guest.get("test_environment") or {}
    expected = "0" if workaround else "1"
    readings = by_name["vm"].get("apparmor") or {}
    before, after = readings.get("before") or {}, readings.get("after") or {}
    if (not env.get("kernel") or env.get("architecture") != "x86_64"
            or not re.fullmatch(r"Ubuntu 26\.04(?:\.\d+)?(?: LTS)?", env.get("os", ""))
            or env.get("sysctls") != {APPARMOR: expected} or before.get("value") != expected or after.get("value") != expected
            or type(before.get("at")) is not int or type(after.get("at")) is not int or not 0 < before["at"] <= after["at"]):
        raise ValueError("The running kernel and AppArmor setting must be observed while exercising the VM")
    if reboot.get("marker_mismatch") is not False:
        raise ValueError("The ordinary restart is missing marker integrity evidence or observed incorrect file contents")
    if not originals_verified(reboot, "smoke"):
        raise ValueError("The ordinary restart is missing original RWO or RWX marker evidence")
    if failures:
        crash = by_name["vm"].get("detail", "")
        # Run 49925010287 reproduced this exact plain-kernel denial on -48.
        # This classifies the PR control only. The VM check remains failed.
        if (workaround or env["kernel"] not in ("7.0.0-43-generic", "7.0.0-44-generic", "7.0.0-48-generic")
                or failures != {"vm", "console"}
                or by_name["console"].get("blocked_by") != "vm" or not crash.startswith("the VM crashed: ")
                or "qemu:cpus_kick_thread: Permission denied" not in crash):
            raise ValueError("Unexpected VM or serial console failure")
        if reboot.get("test_environment") != env:
            receipt = reboot.get("apparmor_remediation") or {}
            if (reboot.get("test_environment") != env | {"sysctls": {APPARMOR: "0"}}
                    or not receipt.get("node") or receipt.get("result") != "SET 1" or receipt.get("persistent") is not True
                    or type(receipt.get("applied_at")) is not int or type(receipt.get("observed_at")) is not int
                    or not after["at"] <= receipt["applied_at"] <= receipt["observed_at"]):
                raise ValueError("Post-restart drift lacks a verified Homestead AppArmor repair after the VM failure")
            return {"qualified": True, "outcome": "known-negative",
                    "reason": "QEMU reproduced the recorded signal denial with AppArmor set to 1. Homestead then recorded its fix on this host and the persisted setting was 0 after restart."}
        return {"qualified": True, "outcome": "known-negative",
                "reason": "The plain kernel reproduced the recorded QEMU signal denial, which prevented the serial console check."}
    if reboot.get("test_environment") != env:
        raise ValueError("The OS, architecture, kernel and AppArmor setting must match before and after restart")
    return {"qualified": True, "outcome": "passed", "reason": "All ordinary checks passed, including both original files after restart."}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kernel", default="", help="a candidate kernel, as linux-image-<abi>=<version>")
    parser.add_argument("--host-package", default="", help="Ubuntu apparmor or linux-firmware as package=version")
    parser.add_argument("--pr-qualification", action="store_true",
                        help="qualify the disposable pull request control separately from the native results")
    parser.add_argument("--release", default="resolute", help="the Ubuntu cloud image release (26.04: resolute)")
    parser.add_argument("--platform", default="", help="a platform candidate, as part=version (" + ", ".join(platform_checks.PARTS.REGISTRY) + ")")
    parser.add_argument("--candidate", default="{}", help="the candidate as the daily workflow found it, kept in the results")
    parser.add_argument("--sysctl", action="append", default=[], help="a kernel setting to apply first, as key=value")
    parser.add_argument("--homestead", default="", help="the Homestead release to install, as 2.8.335 (empty: the newest stable)")
    parser.add_argument("--work", default="")
    parser.add_argument("--checkout", action="store_true", help="install this checkout in both disposable guests")
    args = parser.parse_args()
    if args.pr_qualification and (os.environ.get("GITHUB_EVENT_NAME") != "pull_request" or not args.checkout
            or args.kernel or args.platform or args.host_package or args.homestead or args.candidate != "{}"
            or args.release != "resolute" or args.sysctl not in ([], [APPARMOR + "=0"])):
        parser.error("PR qualification is restricted to the paired default-kernel checkout rehearsals")
    if args.checkout and args.homestead:
        parser.error("choose either the checkout or a published Homestead version")
    if args.kernel and not args.kernel.startswith("linux-image-"):
        sys.exit("--kernel is linux-image-<abi>=<version>")
    if args.homestead and not re.fullmatch(r"\d+\.\d+\.\d+(-dev\.\d+)?", args.homestead):
        sys.exit("--homestead is a release, as 2.8.335 or 2.8.335-dev.14")
    if args.platform:
        try:
            platform_checks.selection(args.platform)
        except ValueError as error:
            parser.error(str(error))
    results, work = run(args)
    report = {"release": args.release, "kernel": args.kernel, "platform": args.platform, "sysctl": args.sysctl,
              "homestead": args.homestead,
              "candidate": json.loads(args.candidate), "passed": native_passed(results),
              "checks": results, "run": os.environ.get("GITHUB_SERVER_URL", "") + "/" + os.environ.get("GITHUB_REPOSITORY", "")
              + "/actions/runs/" + os.environ.get("GITHUB_RUN_ID", "")}
    success = report["passed"]
    if args.pr_qualification:
        try:
            result = qualify_pr(results, bool(args.sysctl), os.environ.get("GITHUB_SHA", ""))
        except ValueError as error:
            result = {"qualified": False, "outcome": "failed", "reason": str(error)}
        report["pr_qualification"] = result
        report["scope"] = "pr-validator-smoke"
        report["ordinary_checks_passed"] = SMOKE_CHECKS == {r["check"] for r in results} and all(r["passed"] for r in results)
        success = result["qualified"]
        summary = (f"Ordinary kernel checks: {'passed' if report['ordinary_checks_passed'] else 'failed'}. "
                   f"PR qualification: {result['outcome']}. {result['reason']} "
                   "This tests the validator only. Kernel certification also requires the separate disk-pressure rehearsal.")
        print(summary)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
                stream.write(summary + "\n")
    (work / "results.json").write_text(json.dumps(report, indent=1))
    print(json.dumps(report, indent=1))
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
