"""Candidate checks inside validation_vm's disposable, single-host Ubuntu guest."""
import ipaddress
import math
import json
import os
import re
import secrets
import shlex
import subprocess
import time
from contextlib import contextmanager


def backup_write(guest, name, command):
    # A ready API can still lose contact with Longhorn's admission webhook.
    # Only retry identical named applies and the fixed target merge patch.
    # Completion and restored data are checked separately by backup_restore.
    def submit():
        guest.kubectl("--request-timeout=30s " + command, timeout=45)
        return True
    wait_ready_api(guest, "Longhorn admission for " + name, submit)


def resource(guest, obj):
    manifest = " -f - <<'MANIFEST'\n" + json.dumps(obj) + "\nMANIFEST"
    if (obj["apiVersion"] == "longhorn.io/v1beta2" and obj["kind"] in {"Snapshot", "Backup", "Volume"}
            and obj["metadata"].get("name")):
        backup_write(guest, obj["metadata"]["name"], "apply" + manifest)
    else:
        guest.kubectl("apply" + manifest)


def claim(name, mode="ReadWriteOnce"):
    spec = {"storageClassName": "longhorn", "accessModes": [mode],
            "resources": {"requests": {"storage": "1Gi"}}}
    return {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": name}, "spec": spec}


READER_IMAGE = "busybox:1.36"


def prepare_readers(guest, nodes):
    """Finish unpacking and running the reader image before creating any test data."""
    names = []
    for index, node in enumerate(nodes):
        name = f"prepare-reader-{index}"
        names.append(name)
        resource(guest, {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name},
                         "spec": {"nodeName": node["name"], "restartPolicy": "Never",
                                  "automountServiceAccountToken": False,
                                  "containers": [{"name": "check", "image": READER_IMAGE,
                                                  "command": ["sh", "-ec", "sleep 1; sync"]}]}})
    for name in names:
        wait_for(guest, "pod/" + name, "status.phase", "Succeeded", seconds=300)
    guest.kubectl("delete pod " + " ".join(names) + " --wait=true")


def mount(guest, name, claims, command, readonly=True, deployment=False):
    mounts = [{"name": "disk-" + str(i), "mountPath": "/mnt/" + str(i), "readOnly": readonly}
              for i in range(len(claims))]
    spec = {"restartPolicy": "Always" if deployment else "Never", "containers": [{"name": "check", "image": READER_IMAGE,
                              "command": ["sh", "-ec", command], "volumeMounts": mounts}],
            "volumes": [{"name": m["name"], "persistentVolumeClaim": {"claimName": pvc}}
                        for m, pvc in zip(mounts, claims)]}
    if deployment:
        labels = {"app": name}
        resource(guest, {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": name}, "spec": {
                 "replicas": 1, "selector": {"matchLabels": labels}, "template": {"metadata": {"labels": labels}, "spec": spec}}})
    else:
        resource(guest, {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name}, "spec": spec})


CLAIMS = ["smoke-rwo", "smoke-rwx"]


def seed(guest, marker, prefix="smoke", storage_class="longhorn"):
    claims = [prefix + "-rwo", prefix + "-rwx"]
    for name, mode in zip(claims, ["ReadWriteOnce", "ReadWriteMany"]):
        pvc = claim(name, mode)
        pvc["spec"]["storageClassName"] = storage_class
        resource(guest, pvc)
    writer = prefix + "-seed"
    mount(guest, writer, claims,
          f"echo {marker}-0 > /mnt/0/mark; echo {marker}-1 > /mnt/1/mark; sync", readonly=False)
    # Cold Longhorn attachment and NFS startup can take longer than the
    # recovery window. No disk pressure or restart has been applied yet.
    wait_for(guest, "pod/" + writer, "status.phase", "Succeeded", seconds=1200)
    guest.kubectl(f"delete pod {writer} --wait=true")
    # Pod deletion can precede CSI detach. A reader racing the old writer's
    # detach can stay Ready on a stale NFS mount. Finish the handoff before
    # opening either reader, never remount after the power cut.
    for name in claims:
        pv = guest.kubectl(f"get pvc {name} -o jsonpath='{{.spec.volumeName}}'").strip()
        if not re.fullmatch(r"pvc-[a-f0-9-]+", pv):
            raise ValueError(f"Cannot identify the original volume for {name}")
        wait_for(guest, f"-n longhorn-system volumes.longhorn.io/{pv}", "status.state", "detached")
    for name in claims:
        mount(guest, name + "-reader", [name], "sleep 86400", deployment=True)
    read_holders(guest, marker, prefix)


def read_holders(guest, marker, prefix, evidence=None, *, pressure_control=None):
    """A blocked RWX mount cannot keep the RWO reader from reporting its own result."""
    seen = {} if evidence is None else evidence
    mismatched = set()

    def read():
        for i, mode in enumerate(("rwo", "rwx")):
            # A later retry may recover a mount, but cannot undo a read of the wrong file.
            if mode in mismatched or seen.get(mode, {}).get("verified"):
                continue
            reader = f"{prefix}-{mode}-reader"
            try:
                value = guest.kubectl(f"exec deployment/{reader} -- cat /mnt/0/mark", timeout=20)
                verified = value.splitlines() == [f"{marker}-{i}"]
                if not verified:
                    mismatched.add(mode)
                    if pressure_control is not None:
                        pressure_control["marker_mismatch"] = True
                seen[mode] = {"reader": reader, "verified": verified,
                              "detail": "original marker matched" if verified else "marker contents differ"}
            except (RuntimeError, subprocess.TimeoutExpired) as error:
                if re.search(r"cat: [^\n]*/mnt/0/mark['\"]?: No such file or directory", str(error)):
                    mismatched.add(mode)
                    if pressure_control is not None:
                        pressure_control["marker_mismatch"] = True
                seen[mode] = {"reader": reader, "verified": False, "detail": str(error)[-200:]}
        return all(row["verified"] for row in seen.values()) or "; ".join(
            f"{mode}: {row['detail']}" for mode, row in seen.items())

    guest.wait("readers to verify their original volume markers", read, 600)


def pressure_snapshot(guest, members=None, *, blocked=False):
    """Observe the original pressure PVCs, their Longhorn copies and every guest's disk and boot."""
    ns = "-n longhorn-system "
    def get(resource):
        return json.loads(guest.kubectl(resource + " -o json --request-timeout=15s", timeout=30))
    settings = get(ns + "get settings.longhorn.io storage-minimal-available-percentage auto-salvage")
    values = {s["metadata"]["name"]: s["value"] for s in settings["items"]}
    result = {"floor": values["storage-minimal-available-percentage"], "auto_salvage": values["auto-salvage"] == "true",
              "nodes": {}, "boots": {}, "volumes": {}}
    boot_times = []
    for machine in members or [guest]:
        name, boot, since = machine.ssh(
            """hostname && cat /proc/sys/kernel/random/boot_id && date -u -d "@$(awk '/^btime / {print $2}' /proc/stat)" '+%Y-%m-%dT%H:%M:%SZ'""",
            timeout=20).splitlines()
        result["boots"][name] = boot
        boot_times.append(since)
    for node in get(ns + "get nodes.longhorn.io")["items"]:
        disks = result["nodes"][node["metadata"]["name"]] = {}
        for disk in node["status"]["diskStatus"].values():
            conditions = {c["type"]: c for c in disk["conditions"]}
            sched = conditions["Schedulable"]
            disks[disk["diskUUID"]] = {"ready": conditions["Ready"]["status"] == "True",
                                       "schedulable": {"True": True, "False": False}.get(sched["status"]),
                                       "reason": sched.get("reason", "")}
    logs = ""
    if blocked:
        # Only the controller's own post-reboot, per-volume decision is evidence of a refused salvage.
        logs = guest.kubectl(ns + "logs -l app=longhorn-manager -c longhorn-manager --prefix --tail=20000 --since-time="
                             + shlex.quote(max(boot_times)) + " | grep -F 'Bringing up 0 replicas for auto-salvage' | tail -500",
                             timeout=60)
    for mode in ("rwo", "rwx"):
        claim = get("get pvc pressure-" + mode)
        pv = claim["spec"]["volumeName"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", pv):
            raise ValueError("The pressure claim must name its bound PV")
        persistent_volume = get("get pv " + pv)
        binding = persistent_volume["spec"]
        if binding["claimRef"]["uid"] != claim["metadata"]["uid"] or binding["csi"]["driver"] != "driver.longhorn.io":
            raise ValueError("The pressure claim must remain bound to its own Longhorn volume")
        if binding["csi"]["volumeHandle"] != pv:
            raise ValueError("The pressure PV and dynamic Longhorn volume differ")
        volume = get(ns + "get volumes.longhorn.io " + pv)
        uid = volume["metadata"]["uid"]
        owned = get(ns + "get engines.longhorn.io,replicas.longhorn.io -l longhornvolume=" + pv)["items"]
        if any(obj["spec"]["volumeName"] != pv or not any(o["uid"] == uid for o in obj["metadata"]["ownerReferences"])
               for obj in owned):
            raise ValueError("Longhorn engine or replica belongs to a different volume")
        engine, = [obj for obj in owned if obj["kind"] == "Engine" and obj["spec"]["active"]]
        modes = engine["status"].get("replicaModeMap") or {}
        replicas = []
        for obj in owned:
            if obj["kind"] == "Replica":
                spec = obj["spec"]
                replicas.append(dict(uid=obj["metadata"]["uid"], node=spec["nodeID"], disk=spec["diskID"],
                                     healthy_at=spec.get("healthyAt", ""), last_healthy_at=spec.get("lastHealthyAt", ""),
                                     failed_at=spec.get("failedAt", ""), active=spec["active"], state=obj["status"]["currentState"],
                                     mode=modes.get(obj["metadata"]["name"], "")))
        refused = any('msg="Bringing up 0 replicas for auto-salvage"' in line
                      and "volume=" + pv in line.split() for line in logs.splitlines())
        result["volumes"][mode] = dict(pvc_uid=claim["metadata"]["uid"], pv=pv, pv_uid=persistent_volume["metadata"]["uid"],
                                       uid=uid, state=volume["status"]["state"],
                                       robustness=volume["status"]["robustness"], replicas=replicas,
                                       desired=volume["spec"]["numberOfReplicas"], engine_uid=engine["metadata"]["uid"],
                                       salvage_requested=engine["spec"]["salvageRequested"], zero_salvage=refused)
    return result


def recovery_diagnostics(guest, prefix, evidence):
    """Keep controller and workload evidence for each reader, including a reader that succeeded."""
    def diagnostic(command, timeout=30):
        # A container log can end in the middle of a byte sequence. Escape it
        # only in the human-readable attachment, never in a check or receipt.
        try:
            return guest.kubectl(command, check=False, timeout=timeout, errors="backslashreplace")
        except subprocess.TimeoutExpired:
            return f"[diagnostic timed out after {timeout}s: {command}]"

    sections = [json.dumps(evidence, indent=2)]
    if not evidence:
        sections.append(diagnostic(f"describe pod/{prefix}-seed"))
    ns = "-n longhorn-system"
    for mode in ("rwo", "rwx"):
        pvc = f"{prefix}-{mode}"
        pv = diagnostic(f"get pvc {pvc} -o jsonpath='{{.spec.volumeName}}'").strip()
        commands = [f"get pvc {pvc} -o wide", f"describe pods -l app={pvc}-reader"]
        if not evidence.get(mode, {}).get("verified"):
            commands.append(f"logs -l app={pvc}-reader -c check --previous --tail=15 --limit-bytes=2048")
        if re.fullmatch(r"[a-z0-9][a-z0-9.-]*", pv):
            commands.extend([
                f"{ns} get volumes.longhorn.io {pv} -o yaml",
                f"{ns} get engines.longhorn.io,replicas.longhorn.io -l longhornvolume={pv} -o yaml",
                f"{ns} get volumeattachments.longhorn.io {pv} -o yaml",
                f"{ns} get events --field-selector involvedObject.name={pv} --sort-by=.lastTimestamp",
            ])
            if mode == "rwx":
                commands.extend([f"{ns} get sharemanagers.longhorn.io {pv} -o yaml",
                                 f"{ns} get settings.longhorn.io rwx-volume-fast-failover -o yaml",
                                 f"{ns} get leases.coordination.k8s.io {pv} -o yaml",
                                 f"{ns} describe pod share-manager-{pv}",
                                 f"{ns} logs share-manager-{pv} --all-containers --tail=100"])
        for cmd in commands:
            sections.extend([cmd, diagnostic(cmd)])
    if prefix == "pressure":
        for cmd in (f"{ns} get nodes.longhorn.io -o yaml",
                    f"{ns} get settings.longhorn.io storage-minimal-available-percentage auto-salvage -o yaml",
                    f"{ns} get instancemanagers.longhorn.io -o yaml"):
            sections.extend([cmd, diagnostic(cmd)])
        # Capture the transient post-boot decision, which final CR state cannot identify.
        for mode in ("rwo", "rwx"):
            pvc = f"{prefix}-{mode}"
            pv = diagnostic(f"get pvc {pvc} -o jsonpath='{{.spec.volumeName}}'").strip()
            if re.fullmatch(r"[a-z0-9][a-z0-9.-]*", pv):
                cmd = (f"{ns} logs -l app=longhorn-manager -c longhorn-manager --since=40m --tail=12000 --prefix "
                       f"| grep -F -- {pv} | tail -150")
                sections.extend([cmd, diagnostic(cmd, timeout=45)])
    return "\n".join(sections)


def wait_for(guest, obj, field, value, seconds=600):
    guest.kubectl(f"wait {obj} --for=jsonpath='{{.{field}}}'={value} --timeout={seconds}s", timeout=seconds + 20)


def read_markers(guest, pod, claims, markers):
    command = " && ".join(f'test "$(cat /mnt/{i}/mark)" = {shlex.quote(marker)}' for i, marker in enumerate(markers))
    mount(guest, pod, claims, command)
    wait_for(guest, "pod/" + pod, "status.phase", "Succeeded")


def wait_ready_api(guest, purpose, action, *, seconds=180):
    """Wait for an actually ready API, then retry only this read or idempotent prerequisite."""
    def attempt():
        if guest.kubectl("get --raw=/readyz --request-timeout=10s", timeout=20).strip() != "ok":
            return "Kubernetes API or datastore not ready"
        try:
            return action()
        except RuntimeError as error:
            if not any(signal in str(error).lower() for signal in (
                    "connection refused", "connection reset", "unable to handle the request", "serviceunavailable",
                    "service unavailable", "i/o timeout", "context deadline exceeded", "unexpected eof")):
                raise ValueError(str(error)) from error
            return "Kubernetes API became unavailable during the request"

    guest.wait(purpose, attempt, seconds, every=5)


@contextmanager
def backup_store(guest):
    """Bind the external backup store to the disposable guests\u0027 private network."""
    bridged = guest.address.startswith("192.168.86.")
    bind = "192.168.86.1" if bridged else "127.0.0.1"
    endpoint = "192.168.86.1" if bridged else "10.0.2.2"
    key = secrets.token_hex(18)
    env = dict(os.environ, RUSTFS_ACCESS_KEY="smoke", RUSTFS_SECRET_KEY=key,
               AWS_ACCESS_KEY_ID="smoke", AWS_SECRET_ACCESS_KEY=key, AWS_DEFAULT_REGION="us-east-1")
    name = "smoke-backup-" + secrets.token_hex(4)
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "-p", f"{bind}:19000:9000",
                    "-e", "RUSTFS_ACCESS_KEY", "-e", "RUSTFS_SECRET_KEY", "rustfs/rustfs:1.0.0"], env=env, check=True)
    try:
        def create_bucket():
            result = subprocess.run(["aws", "--endpoint-url", f"http://{bind}:19000", "s3api", "create-bucket",
                                     "--bucket", "validation"], env=env, capture_output=True, text=True, timeout=30)
            return True if result.returncode == 0 else result.stderr[-200:]
        guest.wait("runner backup bucket", create_bucket, 120)
        def configure_store():
            resource(guest, {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "smoke-store", "namespace": "longhorn-system"},
                             "stringData": {"AWS_ACCESS_KEY_ID": "smoke", "AWS_SECRET_ACCESS_KEY": key,
                                            "AWS_ENDPOINTS": f"http://{endpoint}:19000", "VIRTUAL_HOSTED_STYLE": "false"}})
            return True
        wait_ready_api(guest, "the ready API to accept the backup store credentials", configure_store)
        yield
    finally:
        subprocess.run(["docker", "rm", "-f", name], check=False)


def backup_restore(guest, marker):
    patch = json.dumps({"spec": {"backupTargetURL": "s3://validation@us-east-1/", "credentialSecret": "smoke-store", "pollInterval": "10s"}})
    backup_write(guest, "the default backup target",
                 "-n longhorn-system patch backuptargets.longhorn.io default --type=merge -p " + shlex.quote(patch))
    wait_for(guest, "-n longhorn-system backuptargets.longhorn.io/default", "status.available", "true")
    volume = guest.kubectl("get pvc smoke-rwo -o jsonpath='{.spec.volumeName}'").strip()
    ns = "-n longhorn-system"
    api = "longhorn.io/v1beta2"
    meta = {"name": "smoke-backup", "namespace": "longhorn-system"}
    resource(guest, {"apiVersion": api, "kind": "Snapshot", "metadata": meta,
                     "spec": {"volume": volume, "createSnapshot": True}})
    wait_for(guest, ns + " snapshots.longhorn.io/smoke-backup", "status.readyToUse", "true")
    resource(guest, {"apiVersion": api, "kind": "Backup", "metadata": {**meta, "labels": {"backup-volume": volume}},
                     "spec": {"snapshotName": "smoke-backup", "backupMode": "full"}})
    wait_for(guest, ns + " backups.longhorn.io/smoke-backup", "status.state", "Completed", 900)
    backup = json.loads(guest.kubectl(ns + " get backups.longhorn.io smoke-backup -o json"))["status"]
    # Completing the upload precedes the backup-target controller's external-store inventory.
    # Restore admission resolves the source using this target and volume label pair.
    selector = shlex.quote(f"backup-target=default,backup-volume={volume}")
    def indexed():
        rows = json.loads(guest.kubectl(f"{ns} get backupvolumes.longhorn.io -l {selector} -o json"))["items"]
        return (len(rows) == 1 and not rows[0]["metadata"].get("deletionTimestamp")
                and rows[0].get("status", {}).get("lastBackupName") == "smoke-backup")
    guest.wait("the external backup inventory to list smoke-backup for " + volume, indexed, 300)
    resource(guest, {"apiVersion": api, "kind": "Volume", "metadata": {**meta, "name": "smoke-restored"},
                     "spec": {"fromBackup": backup["url"], "size": backup["volumeSize"], "numberOfReplicas": 1,
                              "frontend": "blockdev", "dataEngine": "v1"}})
    # A watch can be disconnected during API recovery. Re-read both conditions
    # together without ever repeating the restore or skipping the file check.
    def restored_volume():
        result = json.loads(guest.kubectl(ns + " get volumes.longhorn.io/smoke-restored -o json --request-timeout=10s", timeout=20))
        status = result.get("status", {})
        return (not result["metadata"].get("deletionTimestamp") and result["spec"]["fromBackup"] == backup["url"]
                and status.get("state") == "detached" and status.get("restoreRequired") is False)
    wait_ready_api(guest, "the restored backup to be detached and complete", restored_volume, seconds=900)
    restored = claim("smoke-restored")
    restored["spec"]["volumeName"] = "smoke-restored"
    resource(guest, {"apiVersion": "v1", "kind": "PersistentVolume", "metadata": {"name": "smoke-restored"},
                     "spec": {"storageClassName": "longhorn", "capacity": {"storage": backup["volumeSize"]},
                              "accessModes": ["ReadWriteOnce"], "claimRef": {"namespace": "default", "name": "smoke-restored"},
                              "csi": {"driver": "driver.longhorn.io", "volumeHandle": "smoke-restored", "fsType": "ext4"}}})
    resource(guest, restored)
    read_markers(guest, "smoke-restore-reader", ["smoke-restored"], [marker + "-0"])


def import_disk(guest):
    resource(guest, {"apiVersion": "cdi.kubevirt.io/v1beta1", "kind": "DataVolume",
                     "metadata": {"name": "smoke-import", "annotations": {"cdi.kubevirt.io/storage.bind.immediate.requested": "true"}},
                     "spec": {"source": {"registry": {"url": "docker://quay.io/kubevirt/cirros-container-disk-demo:latest",
                                                      "pullMethod": "node"}},
                              "pvc": claim("smoke-import")["spec"]}})
    wait_for(guest, "datavolume/smoke-import", "status.phase", "Succeeded", 900)


def console(guest):
    version = ""
    def deployed_kubevirt():
        nonlocal version
        objects = json.loads(guest.kubectl("-n kubevirt get kubevirts.kubevirt.io -o json --request-timeout=10s", timeout=20))["items"]
        if len(objects) != 1 or objects[0].get("status", {}).get("phase") != "Deployed":
            return "waiting for one deployed KubeVirt installation"
        version = objects[0]["status"].get("observedKubeVirtVersion", "")
        return True if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", version) else "waiting for the installed KubeVirt version"
    # Discovery, guest boot and console interaction have separate deadlines.
    wait_ready_api(guest, "the ready KubeVirt installation for the serial console", deployed_kubevirt, seconds=360)
    cfg = "/etc/rancher/rke2/rke2.yaml" if guest.rke2 else "/etc/rancher/k3s/k3s.yaml"
    guest.ssh("sudo apt-get update -qq && sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq expect "
              f"&& curl -fsSL --retry 3 https://github.com/kubevirt/kubevirt/releases/download/{version}/virtctl-{version}-linux-amd64 "
              "-o /tmp/smoke-virtctl && chmod +x /tmp/smoke-virtctl")
    # The nested CirrOS kernel can still be enumerating PCI devices after
    # six minutes on the shared runner. Stay connected while it boots. A boot
    # message or an open socket alone never counts as a console response.
    login_wait = 360
    script = ("expect <<'EXPECT'\nset timeout 60\n"
              f"spawn sudo /tmp/smoke-virtctl --kubeconfig {cfg} -n default console smoke-vm\n"
              'expect {\n  -re "Successfully connected to .* console" {send "\\r"}\n  timeout {exit 1}\n  eof {exit 1}\n}\n'
              f'set timeout {login_wait}\n'
              'expect {\n  -re "login:" {send "smoke-probe\\r"}\n  timeout {exit 1}\n  eof {exit 1}\n}\n'
              'set timeout 60\n'
              'expect {\n  -re "assword:" {exit 0}\n  timeout {exit 1}\n  eof {exit 1}\n}\nEXPECT')
    def answered():
        guest.ssh(script, timeout=login_wait + 140)
        return True
    guest.wait("a response to input at the guest console", answered, 1200)


def telemetry(guest):
    addr = guest.kubectl("-n lab get pod -l app=homestead-nodeprobe -o jsonpath='{.items[0].status.podIP}'").strip()
    data = json.loads(guest.ssh(f"curl -fsS --max-time 10 http://{ipaddress.IPv4Address(addr)}:9099/"))
    if not data.get("disks") or not all(isinstance(data.get(k), list) for k in ("thermal", "hwmon")):
        raise ValueError("node probe did not report drives and thermal inventory")
    # A guest with no emulated sensors legitimately has no temperatures.
    if data.get("sensors") != len(data["thermal"]) + len(data["hwmon"]):
        raise ValueError("node probe sensor count disagrees with its readings")


def pressure(guest, members=None, pressure_nodes=None):
    # Raise the free-space threshold inside this disposable cluster. Its data
    # filesystem retains room to write while Longhorn really refuses placement.
    original = guest.kubectl("-n longhorn-system get settings.longhorn.io storage-minimal-available-percentage "
                             "-o jsonpath='{.value}'").strip()
    if not original.isdecimal() or not 0 <= int(original) < 99:
        raise ValueError("expected the fresh guest to have a free-space floor below 99%")
    guest.kubectl("""-n longhorn-system patch settings.longhorn.io storage-minimal-available-percentage --type=merge -p '{"value":"99"}'""")
    names = {g.ssh('hostname').strip() for g in members} if members else set()
    def under_pressure():
        nodes = json.loads(guest.kubectl("-n longhorn-system get nodes.longhorn.io -o json"))["items"]
        if members and (len(names) != 3 or {n["metadata"]["name"] for n in nodes} != names
                        or not all(n.get("status", {}).get("diskStatus") for n in nodes)):
            return False
        disks = [d for n in nodes for d in n["status"]["diskStatus"].values()]
        return bool(disks) and all(any(c["type"] == "Schedulable" and c["status"] == "False" and c.get("reason") == "DiskPressure"
                                       for c in disk.get("conditions", [])) for disk in disks)
    guest.wait("Longhorn disks under pressure", under_pressure, 300)
    if members:
        pressure_nodes[:] = sorted(names)
    return original


def after_pressure(guest, original, marker, *, marker_control=None):
    """Observe the same files after the fixture releases pressure. Keep the original verdict."""
    outcome = {"volumes": {}}
    started = None
    patch = [{"op": "test", "path": "/value", "value": "99"},
             {"op": "replace", "path": "/value", "value": original}]
    try:
        guest.kubectl("-n longhorn-system patch settings.longhorn.io storage-minimal-available-percentage "
                      "--type=json -p " + shlex.quote(json.dumps(patch)))
        started = time.monotonic()
        outcome["restored_free_space_floor"] = original
        options = {"pressure_control": marker_control} if marker_control is not None else {}
        read_holders(guest, marker, "pressure", outcome["volumes"], **options)
    except (ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        outcome["detail"] = str(error)[-1000:]
    if started is not None:
        outcome["elapsed_seconds"] = math.ceil(time.monotonic() - started)
    return outcome
