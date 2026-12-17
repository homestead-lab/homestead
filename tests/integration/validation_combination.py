"""Rehearse a full fresh combination, or an in-place update from an approved combination."""
import argparse
import json
import os
import pathlib
import re
import shlex
import sys
import uuid
from contextlib import ExitStack
from types import SimpleNamespace

import validation_ha as ha
import validation_checkout
import validation_checks as checks
import validation_kernel_roll as rolling
import validation_platform as platform
import validation_vm as vm

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import tested_combinations as combos
import validated_candidates as candidates
import homestead_update_registry as registry


def pins(desired):
    parts = desired["parts"]
    distro, = parts.keys() & platform.PARTS.DISTRIBUTIONS.keys()
    options = [f"HS_DIST={distro}", "HS_KUBEVIP=yes", "HS_MULTUS=yes",
               f"HS_K8S_VERSION={parts[distro]}", f"HOMESTEAD_REF=v{desired['homestead']}"]
    for name, version in sorted(parts.items()):
        if name == distro:
            continue
        option = "HS_MACVTAP_VERSION" if name == "macvtap" else platform.PARTS.REGISTRY[name].pin
        if not platform.ENV_PIN.fullmatch(option):
            raise ValueError(f"the combination installer needs an exact option for {name}")
        options.append(f"{option}={version}")
    return " ".join(options)


def host_info(guest, desired):
    os_name, release = guest.ssh('. /etc/os-release && printf "%s\\n%s\\n" "$ID" "$VERSION_ID"').strip().splitlines()
    return {"os": os_name, "release": release, "arch": guest.ssh("dpkg --print-architecture").strip(),
            "kernel": guest.ssh("uname -r").strip(),
            "sysctls": {key: guest.ssh("sysctl -n " + shlex.quote(key)).strip() for key in desired["host"]["sysctls"]}}


def observed(guest, desired, members=None, evidence=None):
    if members:
        evidence[:] = ha.members(members, desired, host_info)
        host = evidence[0]['host']
    else:
        nodes = json.loads(guest.kubectl("get nodes -o json"))["items"]
        if len(nodes) != 1 or not any(c["type"] == "Ready" and c["status"] == "True" for c in nodes[0]["status"]["conditions"]):
            raise ValueError("the cluster did not report one ready node")
        host = host_info(guest, desired)
    versions = guest.kubectl(f"-n lab exec {vm.homestead_pod(guest)} -c homestead -- python3 -c "
                             + shlex.quote("import os,sys;sys.path.insert(0,'/srv');import homestead_version as v;"
                                           "print(v.VERSION, os.environ.get('HOMESTEAD_VERSION', ''))")).split()
    if len(versions) != 2 or versions[0] != versions[1]:
        raise ValueError("the running Homestead image and its source release differ")
    release = versions[0]
    return {"parts": platform.inventory(guest), "host": host, "homestead": release, "topology": combos.combinations.HA if members else "single-node"}


def verify_stack(guest, desired, members=None, evidence=None):
    seen = {}
    def ready():
        seen.clear()
        seen.update(observed(guest, desired, members, evidence) if members else observed(guest, desired))
        return True if seen == desired else f"observed {seen}"
    guest.wait("exact requested host and running platform", ready, 1200)
    return dict(seen)


def kernel_packages(guest, selection, members=None):
    """Check the package for the running ABI against the exact archive pin on every machine."""
    result = {}
    for machine in members or [guest]:
        installed = machine.ssh(
            '''dpkg-query -W -f='${db:Status-Status} ${Package}=${Version}' "linux-image-$(uname -r)"'''
        ).strip()
        if installed != "installed " + selection:
            raise ValueError(f"The running kernel package is {installed!r}, expected installed {selection}.")
        result[machine.address if members else "single-node"] = installed.rsplit("=", 1)[1]
    return result


# The setup code, generated password and session cookie stay inside the disposable VM.
# The caller sees only the HTTP result. Store the cookie in an owner-only guest file.
CLIENT = '''
import base64, http.cookiejar, json, os, secrets, subprocess, sys, urllib.request
os.umask(0o077)
args = json.loads(sys.argv[1])
kubectl = args["kubectl"]
def kget(*command):
    return subprocess.check_output(kubectl + list(command), text=True).strip()
ip = kget("-n","lab","get","svc","homestead","-o","jsonpath={.spec.clusterIP}")
url = "http://" + ip + ":8088" + args["path"]
jar = http.cookiejar.MozillaCookieJar(os.path.expanduser("~/.combination-session"))
if os.path.isfile(jar.filename):
    jar.load(ignore_discard=True)
body = args.get("body")
if args["path"] == "/api/auth/setup":
    code = kget("-n","lab","get","secret","homestead-setup","-o","jsonpath={.data.code}")
    body = {"username":"rehearsal","password":secrets.token_urlsafe(32),"setup_code":base64.b64decode(code).decode()}
request = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type":"application/json","X-Homestead-Auth":"1"})
try:
    with urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar)).open(request, timeout=args["timeout"]) as response:
        result = json.load(response)
except urllib.error.HTTPError as error:
    if error.code == args.get("expect_error"):
        print(json.dumps({"status": error.code, "response": json.load(error)}))
        raise SystemExit(0)
    raise SystemExit(f"{args['path']}: HTTP {error.code}: {error.read(400).decode(errors='replace')}")
if args.get("expect_error"):
    raise SystemExit(f"{args['path']} unexpectedly accepted an unreviewed upgrade")
jar.save(ignore_discard=True)
print(json.dumps({} if args["path"] == "/api/auth/setup" else result))
'''


def api(guest, path, body=None, *, expect_error=None):
    command = ["sudo", "/var/lib/rancher/rke2/bin/kubectl", "--kubeconfig", "/etc/rancher/rke2/rke2.yaml"] if guest.rke2 else ["sudo", "k3s", "kubectl"]
    # A forced read fetches each project's release history, including paginated fallback.
    timeout = 120 if path == "/api/cluster/components?force=1" else 30
    request = json.dumps({"kubectl": command, "path": path, "body": body, "expect_error": expect_error, "timeout": timeout})
    return json.loads(guest.ssh("python3 - " + shlex.quote(request), input_text=CLIENT, timeout=timeout + 30))


def check_upgrade_refusal(guest, row_id, wanted):
    # Exercise the admin write on an installed checkout, before opting into the untested trial.
    settings = api(guest, "/api/updates/validated/settings", {"policy": "validated"})
    if settings["settings"] != {"platform": "validated", "host": "validated"}:
        raise ValueError("the guest did not enter Validated only")
    inventory = {}
    def target_visible():
        report = api(guest, "/api/cluster/components?force=1")
        row, = [r for r in report["components"] if r["id"] == row_id]
        if row.get("error"):
            return f"{row_id} upstream release discovery failed: {row['error']}"
        if wanted != row.get("next") and not any(r["version"] == wanted for r in row.get("held", [])):
            return f"{row_id}: installed {row.get('installed')}, newest {row.get('newest')}, expected {wanted}"
        inventory.update(installed=row["installed"], target=wanted, source=row["release_source"])
        return True
    guest.wait(f"the genuine published {row_id} target to appear in Updates", target_visible, 300, every=35)
    def operations():
        return {op["id"] for op in api(guest, "/api/operations") if op.get("kind") == "platform-upgrade"}
    previous = operations()
    response = api(guest, "/api/cluster/components/upgrade",
                   {"component": row_id, "to": wanted, "source_id": "unreviewed", "target_id": "unreviewed"}, expect_error=400)
    reason = response["response"].get("error", "")
    if not reason.startswith(("No signed tested combination matches this update on this cluster.", "The tested combination differs from the review.")):
        raise ValueError(f"the expected combination-policy refusal was not observed: {reason}")
    if operations() != previous:
        raise ValueError("Homestead started a platform upgrade for a refused combination")
    return {"status": response["status"], "reason": reason, "upgrade_started": False, "inventory": inventory}


def apply_upgrade(guest, source, target, *, checkout=False):
    part = combos.transition(source, target)
    row_id = platform.PARTS.REGISTRY[part].row
    api(guest, "/api/auth/setup", {})
    proof = check_upgrade_refusal(guest, row_id, target["parts"][part]) if checkout else None
    api(guest, "/api/updates/validated/settings", {"platform": "custom", "host": "any"})
    report = api(guest, "/api/cluster/components?force=1")
    row, = [r for r in report["components"] if r["id"] == row_id]
    wanted = target["parts"][part]
    if row.get("next") != wanted or row.get("installed", "").removeprefix("v") != source["parts"][part].removeprefix("v"):
        raise ValueError(f"the product offers {row.get('next')!r} from {row.get('installed')!r}, not this transition")
    response = api(guest, "/api/cluster/components/upgrade", {"component": row_id, "to": wanted})
    operation = response["operation"]["id"]
    def finished():
        op = next((job for job in api(guest, "/api/operations") if job["id"] == operation), {})
        if op.get("status") in ("failed", "cancelled"):
            raise ValueError(f"the product upgrade {operation} ended {op['status']}: {op.get('message', '')}")
        return True if op.get("status") == "succeeded" else str(op.get("status") or "waiting for operation")
    guest.wait("the Homestead upgrade operation to succeed", finished, 3600)
    result = {"id": operation, "status": "succeeded", "component": part, "from": source["parts"][part], "to": wanted}
    if proof:
        result["validated_only_refusal"] = proof
    return result


def matches_deployment_image(expected, deployed):
    """The release installer can pin its own image while the peers join."""
    if deployed == [expected]:
        return True
    repo = "ghcr.io/homestead-lab/homestead"
    if (len(deployed) != 1 or not expected.startswith(repo + ":")
            or not re.fullmatch(r"\d+\.\d+\.\d+(?:-dev\.\d+)?", expected[len(repo) + 1:])
            or not deployed[0].startswith(repo + "@")
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", deployed[0][len(repo) + 1:])):
        return False
    # Resolve the approved tag on the runner. Never resolve a guest-supplied
    # reference or treat another image reporting the same version as proof.
    return deployed[0] == repo + "@" + registry.manifest_digest(expected)


def wait_for_deployment(guest, image):
    def ready():
        deployment = json.loads(guest.kubectl("--request-timeout=15s -n lab get deployment homestead -o json", timeout=30))
        containers = deployment["spec"]["template"]["spec"]["containers"]
        deployed = [c["image"] for c in containers if c["name"] == "homestead"]
        if not matches_deployment_image(image, deployed):
            raise ValueError(f"the guest deployment does not use the requested Homestead image {image}: {deployed}")
        count = deployment.get("status", {}).get("readyReplicas", 0)
        desired = deployment["spec"].get("replicas", 1)
        return True if count == desired and desired > 0 else f"Homestead reports {count} of {desired} ready replicas"
    guest.wait("the requested Homestead deployment to be Ready", ready, 1800)


def observe_stage(guest, trial, phase, stage, receipt, kernel, members):
    initial = phase == "upgrade" and stage == "before"
    desired = trial["source"] if initial else trial["target"]
    if members:
        seen = verify_stack(guest, desired, members, receipt.setdefault("nodes_" + stage, []))
    else:
        seen = verify_stack(guest, desired)
    expected = kernel
    if "kernel" in trial and not initial:
        expected = "linux-image-" + desired["host"]["kernel"] + "=" + trial["kernel"]["to_version"]
    packages = kernel_packages(guest, expected, members)
    if stage == "after_relief":
        receipt["kernel_packages_after_relief"] = packages
    else:
        receipt.setdefault("kernel_packages", {})[stage] = packages
    receipt[stage] = seen


def run_guest(guest, trial, phase, prefix, receipt, kernel, checkout=None, members=None, fixture=None):
    target = trial["target"]
    initial = trial["source"] if phase == "upgrade" else target
    guest.rke2 = "rke2" in initial["parts"]
    vm.install(guest, kernel, pins(initial), initial["homestead"], checkout=checkout,
               installer_ref=None if checkout else "v" + initial["homestead"])
    if members:
        storage_path = ha.storage_path(guest)
        token = guest.ssh("sudo cat /var/lib/rancher/k3s/server/node-token").strip()
        for peer in members[1:]:
            vm.install(peer, kernel, pins(initial), initial["homestead"], checkout=checkout,
                       installer_ref=None if checkout else "v" + initial["homestead"], join=(guest.address, token, storage_path))
    image = checkout[0] if checkout else "ghcr.io/homestead-lab/homestead:" + initial["homestead"]
    wait_for_deployment(guest, image)
    observe_stage(guest, trial, phase, "before", receipt, kernel, members)
    if members:
        checks.prepare_readers(guest, receipt["nodes_before"])
    marker = uuid.uuid4().hex
    marker_options = {"pressure_control": fixture["marker_control"]} if fixture and "marker_control" in fixture else {}
    if phase == "upgrade":
        storage_class = rolling.ha_storage_class(guest) if members and "kernel" in trial else "longhorn"
        checks.seed(guest, marker, "edge", storage_class)
        checks.read_holders(guest, marker, "edge", receipt.setdefault("before_upgrade", {}), **marker_options)
        if "kernel" in trial:
            rolling.run(guest, members, trial, marker, receipt.setdefault("kernel_roll", []), host_info, kernel_packages)
        else:
            receipt["operation"] = apply_upgrade(guest, initial, target, checkout=bool(checkout))
        checks.read_holders(guest, marker, "edge", receipt.setdefault("after_upgrade", {}), **marker_options)
    observe_stage(guest, trial, phase, "after", receipt, kernel, members)
    rows = receipt.setdefault("checks", [])
    with ExitStack() as stores:
        if prefix == "smoke":
            vm.smoke(guest, marker, rows, stores)
            for name in sorted(target["parts"], key=lambda p: p in platform.PARTS.NETWORK_PREREQUISITES):
                if "platform-network" in platform.PARTS.REGISTRY[name].checks:
                    vm.check(rows, "network-" + name, lambda n=name: platform.network_check(guest, n))
        before, after = {}, {}
        if fixture is None:
            fixture = {}
        fixture["marker"] = marker
        if prefix == "pressure" and members:
            fixture["pressure_baseline"] = receipt["pressure_baseline"] = {}
            fixture["boots"] = {n["name"]: n["boot_id"] for n in receipt["nodes_after"]}
        vm.check(rows, combos.RESTARTS[prefix], lambda: vm.restart(guest, marker, prefix, after, before, fixture,
                 **({"members": members, "pressure_nodes": receipt.setdefault("pressure_nodes", [])} if members else {})))
        rows[-1].update(before_restart=before, volumes=after)
        # Do not spend a second ten-minute window on upgrade files before restoring the floor.
        if phase == "upgrade" and (prefix != "pressure" or rows[-1]["passed"]):
            checks.read_holders(guest, marker, "edge", receipt.setdefault("after_upgrade_restart", {}), **marker_options)
        observe_stage(guest, trial, phase, "after_restart", receipt, kernel, members)


def record_recovery(guest, work, prefix, row, fixture, is_ha, members=None):
    reboot = next((c for c in row.get("checks", []) if c["check"] == combos.RESTARTS[prefix]), {})
    try:
        # During a kernel roll only the edge claims exist. Keep the last
        # host's evidence even when storage failed before its marker read.
        claims, evidence = prefix, reboot.get("volumes", {})
        if "kernel_roll" in row and "checks" not in row:
            claims = "edge"
            last = (row["kernel_roll"] or [{}])[-1]
            evidence = row.get("after_upgrade", last.get("volumes", {}))
        (work / f"{prefix}-recovery.txt").write_text(checks.recovery_diagnostics(guest, claims, evidence))
    finally:
        if prefix == "pressure" and "original_floor" in fixture and (is_ha or reboot.get("passed") is False):
            options = {"marker_control": fixture["marker_control"]} if "marker_control" in fixture else {}
            recovery = checks.after_pressure(guest, fixture["original_floor"], fixture["marker"], **options)
            row["checks"].append({"check": "pressure-relief", "passed": combos.markers(recovery["volumes"]), **recovery})
            if fixture.get("pressure_control", {}).get("blocked"):
                fixture["pressure_control"]["relieved"] = checks.pressure_snapshot(guest, members)
            (work / "pressure-relief-recovery.txt").write_text(checks.recovery_diagnostics(guest, prefix, recovery["volumes"]))


def daily_packages(packages):
    if set(packages) != set(candidates.HOST_PACKAGES):
        raise ValueError("Expected every managed Ubuntu host package")
    pins = [shlex.quote(f"{name}={packages[name]}") for name in sorted(packages)]
    return "DEBIAN_FRONTEND=noninteractive apt-get install -y -qq " + " ".join(pins)


def observe_packages(members, packages):
    result = {}
    for peer in members:
        output = peer.ssh("dpkg-query -W -f='${db:Status-Status} ${Package}=${Version}\\n' "
                          + " ".join(sorted(packages)))
        installed = dict(line[10:].split("=", 1) for line in output.splitlines() if line.startswith("installed "))
        if installed != packages:
            raise ValueError(f"{peer.address} has different host packages: {installed}")
        result[peer.address] = installed
    if len(result) != 3:
        raise ValueError("Expected host package observations from three servers")
    return result


def run(trial, phase, work, *, checkout=False, qualification=None, host_packages=None):
    if qualification and not checkout:
        raise ValueError("PR qualification requires a checkout build")
    target = trial["target"]
    combos.supported(target)
    if phase == "upgrade":
        if not trial["source"]:
            raise ValueError("a seed cannot have an upgrade rehearsal")
        combos.transition(trial["source"], target)
    host = trial["source"]["host"] if phase == "upgrade" else target["host"]
    package = "linux-image-" + host["kernel"]
    version = candidates.host_packages().get(package)
    if not version:
        raise ValueError(f"{package} is unavailable from the tested Ubuntu archive")
    planned = trial.get("kernel", {}).get("from_version") if phase == "upgrade" and "kernel" in trial else trial.get("kernel_package_version")
    if planned and version != planned:
        raise ValueError("The Ubuntu archive package differs from the exact revision approved for this rehearsal")
    if "kernel" in trial:
        expected = trial["kernel"]["from_version" if phase == "upgrade" else "to_version"]
        if version != expected or combos.transition(trial["source"], target) != "kernel":
            raise ValueError("kernel trial does not match the available archive revision and baseline")
    args = SimpleNamespace(release="resolute", kernel=package + "=" + version,
                           sysctl=[f"{k}={v}" for k, v in host["sysctls"].items()],
                           boot_selection=rolling.boot_selection(host["kernel"]))
    if host_packages is not None:
        # Stage the host packages in cloud-init before the initial kernel reboot.
        args.boot_selection = daily_packages(host_packages) + " && " + args.boot_selection
    result = {"trial": trial, "phase": phase, "build": "checkout" if checkout else "release",
              "run": os.environ["RUN_URL"], "attempt": int(os.environ["GITHUB_RUN_ATTEMPT"]),
              "revision": os.environ["TEST_REVISION"], "guests": {}}
    work.mkdir(parents=True, exist_ok=True)
    image = validation_checkout.build(work, target["homestead"]) if checkout else None
    if qualification:
        result["control"] = qualification
    preview = trial.get("kind") == "kernel-preview"
    for prefix in (("smoke",) if qualification == "ordinary" or preview else combos.RESTARTS):
        row = result["guests"][prefix] = {}
        try:
            is_ha = target['topology'] == combos.combinations.HA
            with (ha.cluster if is_ha else vm.fresh_guest)(work, args, prefix) as group:
                guest = group[0] if is_ha else group
                fixture = {"marker_control": {}}
                members = group if is_ha else None
                if qualification and prefix == "pressure":
                    fixture["pressure_control"] = row["pressure_control"] = fixture["marker_control"]
                try:
                    run_guest(guest, trial, phase, prefix, row, args.kernel, image,
                              members=members, fixture=fixture)
                finally:
                    record_recovery(guest, work, prefix, row, fixture, is_ha, members)
                if fixture.get("pressure_control", {}).get("relieved"):
                    observe_stage(guest, trial, phase, "after_relief", row, args.kernel, members)
                if (phase == "upgrade" and prefix == "pressure" and "after_upgrade_restart" not in row
                        and any(c["check"] == "pressure-relief" for c in row["checks"])):
                    checks.read_holders(guest, fixture["marker"], "edge", row.setdefault("after_upgrade_relief", {}),
                                        pressure_control=fixture["marker_control"])
                if fixture["marker_control"].get("marker_mismatch") is True:
                    raise ValueError("A workload reader observed a missing or changed original file")
                if host_packages is not None:
                    row["host_packages"] = observe_packages(members, host_packages)
        except Exception as error:
            row["error"] = str(error)[-1500:]
            vm.log(f"{prefix} trial failed: {row['error']}")
        (work / "combination-receipt.json").write_text(json.dumps(result, indent=2))
    if preview:
        combos.validate_preview(result, trial, phase, result["run"], result["revision"])
    elif qualification:
        verdict = combos.qualify_checkout(result, trial, phase, result["run"], result["revision"], qualification)
        vm.log(f"PR validator qualification: {verdict}")
    else:
        try:
            combos.validate_receipt(result, trial, phase, result["run"], result["revision"])
        except ValueError:
            if host_packages is None or phase != "fresh":
                raise
            # The daily report is diagnostic only. The catalogue workflow
            # still fails this rehearsal and proposes the warning separately.
            return combos.conditional_record(result, trial, result["run"], result["revision"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["fresh", "upgrade"])
    parser.add_argument("work", type=pathlib.Path)
    parser.add_argument("--checkout", action="store_true", help="test the local PR build without attesting a release")
    parser.add_argument("--qualification", choices=("ordinary", "pressure"), help="evaluate the designated PR checkout control")
    args = parser.parse_args()
    run(json.loads(os.environ["TRIAL"]), args.phase, args.work, checkout=args.checkout, qualification=args.qualification)
