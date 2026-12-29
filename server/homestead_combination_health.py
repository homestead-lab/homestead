"""Fresh, read-only safety checks between steps of a reviewed platform move."""
from datetime import datetime, timezone

import homestead_cluster as CLUSTER
import homestead_combinations as COMBINATIONS
import homestead_kube as KUBE
import homestead_lease_clock as LEASE_CLOCK
import homestead_lhrebuild as REBUILD
import homestead_namespaces as NAMESPACES
import homestead_operations as OPS
import homestead_ports as PORTS
import homestead_share_health as SHARE_HEALTH
import homestead_rebuild_pause as PAUSE
import homestead_storage as STORAGE
import homestead_storage_conflicts as CONFLICTS


LH = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system/"
APPS = "/apis/apps/v1/"
KV = "/apis/kubevirt.io/v1/"
LEASES = "/apis/coordination.k8s.io/v1/namespaces/kube-node-lease/leases"


class NotSettled(ValueError):
    """The cluster is still converging (a rollout, a restart, a migration, a
    rebuild): a move waits a while for it after a step. A plain ValueError is a
    real change or problem and pauses the move at once."""


def _required(ok, message):
    if not ok:
        raise ValueError(message)


def _settling(ok, message):
    if not ok:
        raise NotSettled(message)


def _key(obj, namespaced=True):
    meta = obj["metadata"]
    name = (meta["namespace"] + "/" if namespaced else "") + meta["name"]
    _required(meta["uid"] and (not namespaced or meta["namespace"]) and meta["name"], "A cluster resource has no identity.")
    return name


def _ready(obj):
    return any(c["type"] == "Ready" and c["status"] == "True" for c in obj["status"].get("conditions", []))


def _hosts(read, snapshot, now):
    nodes = KUBE.items("/api/v1/nodes", read=read)
    leases = {lease["metadata"]["name"]: lease["spec"] for lease in KUBE.items(LEASES, read=read)}
    voters = 0
    for node in nodes:
        name, meta = _key(node, False), node["metadata"]
        _required(name not in snapshot["hosts"] and not meta.get("deletionTimestamp"), f"Host {name} must be Ready and available for scheduling.")
        _settling(_ready(node), f"Host {name} is still coming back online.")
        _settling(not node["spec"].get("unschedulable"), f"Host {name} is online but cannot accept workloads yet.")
        conditions = {c["type"]: c["status"] for c in node["status"]["conditions"]}
        for issue in ("DiskPressure", "MemoryPressure", "PIDPressure"):
            _settling(conditions.get(issue) == "False", f"Host {name} has not cleared {issue}.")
        _settling(conditions.get("NetworkUnavailable", "False") == "False", f"Host {name} reports a network problem.")
        lease = leases.get(name) or {}
        duration = lease.get("leaseDurationSeconds")
        valid = type(duration) is int and 0 < duration <= 120
        # Renewed within its duration by this copy's clock, not by the host's stamp (#1747).
        renewing = valid and LEASE_CLOCK.renewing(f"{LEASES}/{name}", lease, duration, now=now.timestamp())
        _settling(lease.get("holderIdentity") == name and renewing, f"Host {name} has no current kubelet heartbeat.")
        roles = sorted(k for k in meta.get("labels", {}) if k.startswith("node-role.kubernetes.io/"))
        server = bool({"node-role.kubernetes.io/control-plane", "node-role.kubernetes.io/master"} & set(roles))
        if len(nodes) == 1:
            _required(server, "Cannot verify a Ready control plane for this single-host cluster.")
        voters += int(server and "node-role.kubernetes.io/etcd" in roles)
        snapshot["hosts"][name] = [meta["uid"], roles]
    _required(COMBINATIONS.layout(len(nodes), voters), "The visible hosts do not match a tested control-plane layout.")


def _workloads(read, snapshot):
    controllers = {}
    for kind, resource in (("Deployment", "deployments"), ("StatefulSet", "statefulsets"), ("DaemonSet", "daemonsets")):
        for obj in KUBE.items(APPS + resource, read=read):
            name, meta, spec, status = _key(obj), obj["metadata"], obj["spec"], obj["status"]
            wanted = status["desiredNumberScheduled"] if kind == "DaemonSet" else spec.get("replicas", 1)
            _required(type(wanted) is int and wanted >= 0, f"Cannot verify the requested size of {name}.")
            if not wanted:
                continue
            ok = not meta.get("deletionTimestamp") and status.get("observedGeneration") == meta["generation"]
            if kind == "DaemonSet":
                ok = ok and status.get("numberReady") == wanted and status.get("numberAvailable") == wanted
                if spec.get("updateStrategy", {}).get("type") != "OnDelete":
                    ok = ok and status.get("updatedNumberScheduled") == wanted
            elif kind == "Deployment":
                ok = ok and all(status.get(key) == wanted for key in ("readyReplicas", "availableReplicas", "updatedReplicas"))
            else:
                ok = ok and status.get("readyReplicas") == wanted and status.get("availableReplicas", wanted) == wanted
                strategy = spec.get("updateStrategy") or {}
                if strategy.get("type") != "OnDelete":
                    start = (spec.get("ordinals") or {}).get("start", 0)
                    partition = (strategy.get("rollingUpdate") or {}).get("partition", 0)
                    ok = ok and status.get("updatedReplicas", 0) >= max(0, min(wanted, start + wanted - partition))
            ready = status.get("numberReady" if kind == "DaemonSet" else "readyReplicas") or 0
            _settling(ok, f"Waiting for {name} to finish updating ({kind}, {ready} of {wanted} ready).")
            # A platform release can legitimately replace its own controller.
            # Retain the stable identity and requested scale of user workloads.
            system = NAMESPACES.is_system({"metadata": {"name": meta["namespace"]}})
            snapshot["workloads"][kind + "/" + name] = [None if system else meta["uid"], wanted]
            controllers[meta["uid"]] = (kind, name, wanted)
    return controllers


def _pods(read, snapshot, controllers):
    claims, live, launchers = set(), {}, set()
    owners_by_set = {}
    for rs in KUBE.items(APPS + "replicasets", read=read):
        for owner in rs["metadata"].get("ownerReferences") or []:
            if owner.get("controller") is True and owner["kind"] == "Deployment" and owner["uid"] in controllers:
                owners_by_set[rs["metadata"]["uid"]] = owner["uid"]
    for pod in KUBE.items("/api/v1/pods", read=read):
        name, meta, spec, status = _key(pod), pod["metadata"], pod["spec"], pod["status"]
        owners = meta.get("ownerReferences") or []
        if meta.get("deletionTimestamp"):
            continue
        # Batch and maintenance helper pods run to completion and may be
        # pending intentionally. Controllers and persistent workloads must be ready.
        vm_owners = {o["uid"] for o in owners if o.get("kind") == "VirtualMachineInstance" and o.get("controller") is True}
        critical = spec.get("priorityClassName") in ("system-node-critical", "system-cluster-critical")
        if any(o.get("kind") == "Job" for o in owners) or (spec.get("restartPolicy", "Always") != "Always" and not vm_owners and not critical):
            continue
        if owners and status.get("phase") in ("Succeeded", "Failed"):
            continue  # A controller's replaced pod is history; its current desired capacity was checked separately.
        _settling(CLUSTER._pod_ready(pod) and _ready(pod), f"Wait for pod {name} and its containers to become Ready.")
        _required(spec.get("nodeName") in snapshot["hosts"], f"Pod {name} must be running on a reviewed Ready host.")
        labels = meta.get("labels") or {}
        if labels.get("kubevirt.io") == "virt-launcher" and labels.get("kubevirt.io/created-by") in vm_owners:
            launchers.add((labels["kubevirt.io/created-by"], spec["nodeName"]))
        for owner in owners:
            if owner.get("controller") is not True:
                continue
            uid = owners_by_set.get(owner["uid"]) if owner["kind"] == "ReplicaSet" else owner["uid"]
            if uid in controllers:
                live.setdefault(uid, set()).add(spec["nodeName"] if controllers[uid][0] == "DaemonSet" else meta["uid"])
        if not owners and not meta.get("annotations", {}).get("kubernetes.io/config.mirror"):
            snapshot["workloads"]["Pod/" + name] = [meta["uid"], 1]
        elif meta.get("annotations", {}).get("kubernetes.io/config.mirror"):
            snapshot["workloads"]["Pod/" + name] = [None, 1]
        for volume in spec.get("volumes", []):
            if "persistentVolumeClaim" in volume:
                claims.add(meta["namespace"] + "/" + volume["persistentVolumeClaim"]["claimName"])
    for uid, (kind, name, desired) in controllers.items():
        _settling(len(live.get(uid, set())) >= desired, f"Wait for {desired} live Ready pods of {kind} {name}.")
    return claims, launchers


def _vms(read, snapshot, launchers):
    instances = {_key(vmi): vmi for vmi in KUBE.items(KV + "virtualmachineinstances", read=read)}
    skipped = set()
    for vm in KUBE.items(KV + "virtualmachines", read=read):
        name, spec = _key(vm), vm["spec"]
        strategy = spec.get("runStrategy")
        if not strategy:
            _required(type(spec.get("running")) is bool, f"Cannot read whether virtual machine {name} should be running.")
            strategy = "Always" if spec["running"] else "Halted"
        _required(strategy in ("Always", "RerunOnFailure", "Once", "Manual", "Halted", "WaitAsReceiver"),
                  f"Unknown run strategy on virtual machine {name}.")
        instance = instances.get(name)
        stopped = not instance or instance["status"].get("phase") in ("Succeeded", "Failed")
        if stopped and (strategy in ("Halted", "Manual", "WaitAsReceiver")
                        or strategy in ("Once", "RerunOnFailure") and vm["status"].get("printableStatus") == "Stopped"
                        and (not instance or instance["status"]["phase"] == "Succeeded")):
            skipped.add(name)
            continue
        _required(not vm["metadata"].get("deletionTimestamp"), f"Wait for virtual machine {name} to recover.")
        _settling(vm["status"].get("ready") is True
                  and any(o.get("uid") == vm["metadata"]["uid"] and o.get("kind") == "VirtualMachine"
                          for o in (instance or {}).get("metadata", {}).get("ownerReferences", [])), f"Wait for virtual machine {name} to recover.")
        snapshot["workloads"]["VirtualMachine/" + name] = [vm["metadata"]["uid"], 1]
    for name, vmi in instances.items():
        if name in skipped:
            continue
        _settling(not vmi["metadata"].get("deletionTimestamp") and vmi["status"].get("phase") == "Running" and _ready(vmi),
                  f"Wait for virtual machine instance {name} to be Running and Ready.")
        _settling((vmi["metadata"]["uid"], vmi["status"].get("nodeName")) in launchers,
                  f"Wait for the running launcher pod on the current host of virtual machine {name}.")
        migration = vmi["status"].get("migrationState") or {}
        _settling(not migration or migration.get("completed") is True, f"Wait for the migration of {name} to finish.")
        if "VirtualMachine/" + name not in snapshot["workloads"]:
            snapshot["workloads"]["VirtualMachineInstance/" + name] = [vmi["metadata"]["uid"], 1]


def _claims(read, names, snapshot):
    if not names:
        return set()
    claims = {_key(c): c for c in KUBE.items("/api/v1/persistentvolumeclaims", read=read)}
    pvs = {_key(pv, False): pv for pv in KUBE.items("/api/v1/persistentvolumes", read=read)}
    handles = set()
    for name in sorted(names):
        claim = claims.get(name) or {}
        pv = pvs.get(claim.get("spec", {}).get("volumeName")) or {}
        _required(claim.get("status", {}).get("phase") == pv.get("status", {}).get("phase") == "Bound"
                  and not claim["metadata"].get("deletionTimestamp") and not pv["metadata"].get("deletionTimestamp")
                  and pv["spec"]["claimRef"]["uid"] == claim["metadata"]["uid"], f"Workload storage {name} must retain its bound disk.")
        csi = pv["spec"].get("csi") or {}
        if csi.get("driver") == "driver.longhorn.io":
            _required(csi.get("volumeHandle"), f"Missing Longhorn disk identity for {name}.")
            handles.add(csi["volumeHandle"])
        snapshot["claims"][name] = [claim["metadata"]["uid"], pv["metadata"]["uid"], csi.get("volumeHandle", "")]
    return handles


def _storage_wait(busy, labels):
    """Show the fault first, otherwise the slowest operation and its live progress."""
    work = []
    for volume, operations in busy.items():
        for key, title in (("rebuild", "copy rebuild"), ("restore", "restore"), ("snapshot_cleanup", "snapshot cleanup")):
            row = operations.get(key)
            if not row:
                continue
            name = labels.get(volume, volume)
            if row.get("error") or row.get("errors"):
                raise ValueError(f"The {title} failed for {name}. Check this volume in Storage before continuing.")
            percent = row.get("pct", row.get("percent"))
            progress = "" if percent is None else f" ({percent}%)"
            work.append((percent if percent is not None else 101, f"{name} · {title}{progress}"))
    if work:
        more = f" and {len(work) - 1} more" if len(work) > 1 else ""
        raise NotSettled(f"Waiting for {min(work)[1]}{more}.")


def _storage(read, handles, snapshot):
    engines = KUBE.items(LH + "engines", read=read)
    volumes = KUBE.items(LH + "volumes", read=read)
    try:
        SHARE_HEALTH.require_healthy(volumes, read)
    except SHARE_HEALTH.Blocked as error:
        raise NotSettled(str(error)) from error
    replicas = KUBE.items(LH + "replicas", read=read)
    disks = {}
    for node in KUBE.items(LH + "nodes", read=read):
        for disk in (node["status"].get("diskStatus") or {}).values():
            if disk.get("diskUUID"):
                disks[(_key(node, False), disk["diskUUID"])] = {c["type"]: c for c in disk["conditions"]}
    busy = STORAGE._engine_progress(engines)
    labels = {identity[2]: claim for claim, identity in snapshot["claims"].items() if identity[2]}
    for volume in volumes:
        claim = volume["status"].get("kubernetesStatus") or {}
        if claim.get("namespace") and claim.get("pvcName"):
            labels.setdefault(_key(volume, False), f"{claim['namespace']}/{claim['pvcName']}")
    _storage_wait(busy, labels)
    for engine in engines:
        for backup in (engine["status"].get("backupStatus") or {}).values():
            handle = engine["spec"]["volumeName"]
            _settling(backup.get("state", "").lower() in ("complete", "completed", "error"),
                      f"Waiting for the backup of {labels.get(handle, handle)} to finish.")
    for volume in volumes:
        name, meta, status = _key(volume, False), volume["metadata"], volume["status"]
        state, robustness = status.get("state"), status.get("robustness")
        label = labels.get(name, name)
        _required(not PAUSE.summary(volume), f"Longhorn rebuild retries are paused or unverified for volume {label}.")
        if state == "detached" and name not in handles and robustness in ("healthy", "unknown"):
            continue
        wanted = volume["spec"]["numberOfReplicas"]
        _required(not meta.get("deletionTimestamp") and type(wanted) is int and wanted > 0 and not status.get("restoreRequired"),
                  f"Longhorn volume {label} must finish recovery and have all its copies.")
        _required(robustness != "faulted", f"Longhorn volume {label} has failed. Check the volume in Storage.")
        _settling(state == "attached", f"Waiting for {label} to reconnect.")
        _settling(robustness == "healthy", f"Waiting for {label} to recover all required copies.")
        def owned(obj):
            return (obj["spec"].get("volumeName") == name and obj["spec"].get("active") is True
                    and not obj["metadata"].get("deletionTimestamp")
                    and any(o.get("uid") == meta["uid"] for o in obj["metadata"].get("ownerReferences", [])))
        current = [e for e in engines if owned(e)]
        _settling(len(current) == 1 and current[0]["status"].get("currentState") == "running", f"Waiting for the storage engine for {label} to start.")
        modes = current[0]["status"].get("replicaModeMap") or {}
        copies = [r for r in replicas if owned(r) and REBUILD.whole(r) and r["status"].get("currentState") == "running"
                  and r["spec"].get("healthyAt") and r["spec"].get("diskID")
                  and modes.get(r["metadata"]["name"]) == "RW" and r["spec"].get("nodeID") in snapshot["hosts"]]
        _settling(len(copies) == wanted and len({r["spec"]["nodeID"] for r in copies}) == wanted
                  and len({r["spec"]["diskID"] for r in copies}) == wanted
                  and set(modes.values()) == {"RW"} and len(modes) == wanted,
                  f"Waiting for {wanted} independent healthy copies of {label}.")
        for replica in copies:
            spec = replica["spec"]
            conditions = disks.get((spec["nodeID"], spec["diskID"]), {})
            _required(conditions.get("Ready", {}).get("status") == "True" and conditions.get("Schedulable", {}).get("status") == "True",
                      f"Longhorn disk {spec['diskID']} on {spec['nodeID']} must be ready and have space for volume {label}.")
        snapshot["volumes"][name] = [meta["uid"], wanted]
    _required(handles <= snapshot["volumes"].keys(), "A mounted claim has no matching healthy Longhorn volume.")


def observe(read, parts, *, baseline=None, jobs=None, readyz=None, now=None):
    """Return resource identities/desired capacity. Re-run before/after each change with the original baseline."""
    stage = "storage operations"
    try:
        for job in OPS.stored() if jobs is None else jobs:
            kind = job["kind"]
            if CONFLICTS.unresolved(job) or (job["status"] not in OPS.TERMINAL and
                    (kind in CONFLICTS.KINDS or kind.startswith(("volume-", "disk-", "snapshot-", "backup", "longhorn-", "vm-disk-"))
                     or kind in ("reclass", "restore-swap", "restore-test", "workload-copy", "weekly-trim",
                                 "self-data-handoff", "self-data-prepare", "host-move"))):
                raise ValueError(f"Finish the storage job {job.get('title') or kind} before moving the platform.")
        stage = "Kubernetes API and datastore readiness"
        answer = (readyz or KUBE.raw_get)("/readyz")
        _settling(answer.strip() == "ok", "Kubernetes and its datastore must pass the API readiness checks.")
        result = {"hosts": {}, "workloads": {}, "claims": {}, "volumes": {}}
        stage = "host readiness and heartbeats"
        _hosts(read, result, now or datetime.now(timezone.utc))
        network = PORTS.recent_stall()
        _settling(not network, network)
        stage = "running applications"
        controllers = _workloads(read, result)
        claims, launchers = _pods(read, result, controllers)
        if "kubevirt" in parts:
            stage = "virtual machines"
            _vms(read, result, launchers)
        _required(result["workloads"], "Cannot verify any running cluster workloads.")
        stage = "bound workloads and storage copies"
        handles = _claims(read, claims, result)
        if "longhorn" in parts or handles:
            _storage(read, handles, result)
        if baseline is not None:
            _required(baseline.keys() == result.keys() and baseline["hosts"] == result["hosts"],
                      "Host membership or roles changed since review. Review the move again.")
            for group in ("workloads", "claims", "volumes"):
                for key, prior in baseline[group].items():
                    _required(result[group].get(key) == prior, f"{key} changed or has not recovered since review. Check it before continuing.")
        return result
    except ValueError:
        raise
    except Exception as error:
        # A read that fails (a server restarting on its new version) is not a finding about the cluster.
        raise NotSettled(f"Cannot verify {stage}. Refresh cluster health before continuing.") from error
