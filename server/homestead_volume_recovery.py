"""Placement and file-copy checks for recovery onto independent Longhorn disks."""
import homestead_copy_move as COPY_MOVE
from homestead_rebuild_failures import safe_complete_replica
import homestead_kube as KUBE
import homestead_storage_journal as JOURNAL

LH = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system"


def _ready(conditions, types):
    return types <= {c["type"] for c in conditions if c["status"] == "True"}


def source_disks(read, name):
    rows = KUBE.items(f"{LH}/replicas?labelSelector=longhornvolume%3D{name}", read=read)
    disks = {r["spec"]["diskID"] for r in rows if r["spec"].get("volumeName") == name and r["spec"].get("diskID")}
    if not disks:
        raise JOURNAL.Held("The original replica disks could not be identified")
    return disks


def review(read, source, storage_class, blockers, *, size, required_bytes):
    params = storage_class.get("parameters", {})
    count = int(params.get("numberOfReplicas") or 0)
    if (source.get("csi_driver") != "driver.longhorn.io" or storage_class.get("provisioner") != "driver.longhorn.io"
            or count < 2 or params.get("fromBackup") or params.get("backingImage") or
            params.get("dataEngine", "v1") != "v1"):
        blockers.append("Choose a fresh Longhorn V1 filesystem class with at least two replicas")
        return [], []
    source_volume = read(f"{LH}/volumes/{source['csi_handle']}")
    if source_volume["spec"].get("dataEngine", "v1") != "v1":
        blockers.append("The original must use the Longhorn V1 data engine")
    original = source_disks(read, source["csi_handle"])
    floor = int(read(f"{LH}/settings/{COPY_MOVE.MINIMAL_FREE}")["value"]) if required_bytes else 0
    over = int(read(f"{LH}/settings/{COPY_MOVE.OVERPROVISION}")["value"]) if required_bytes else 0
    if not 0 <= floor <= 100:
        raise JOURNAL.Held("The Longhorn free-space reserve is invalid")
    def tags(key):
        return {s.strip() for s in params.get(key, "").split(",") if s.strip()}
    eligible = []
    for n in KUBE.items(f"{LH}/nodes", read=read):
        spec = n["spec"]
        if not spec.get("allowScheduling") or not tags("nodeSelector") <= set(spec.get("tags") or []):
            continue
        for key, disk in spec.get("disks", {}).items():
            if not disk.get("allowScheduling") or not tags("diskSelector") <= set(disk.get("tags") or []):
                continue
            status = n.get("status", {}).get("diskStatus", {}).get(key, {})
            if status.get("diskUUID") in original:
                blockers.append("This class can place a copy on an original replica disk. Choose a class restricted to independent disks.")
                return sorted(original), []
            if disk.get("evictionRequested") or spec.get("evictionRequested"):
                continue
            if required_bytes:
                if any(status.get(k) is None for k in ("storageMaximum", "storageScheduled", "storageAvailable")):
                    continue
                budget = {"maximum":status["storageMaximum"], "reserved":disk.get("storageReserved", 0),
                          "scheduled":status["storageScheduled"], "available":status["storageAvailable"]}
                if not COPY_MOVE.disk_room(budget, size, required_bytes, over, floor)[0]:
                    continue
            if (status.get("diskUUID") and _ready(n.get("status", {}).get("conditions", []), {"Ready"}) and
                    _ready(status.get("conditions", []), {"Ready", "Schedulable"})):
                eligible.append({"host": n["metadata"]["name"], "disk": key, "uid": status["diskUUID"]})
    if len({d["host"] for d in eligible}) < count:
        blockers.append(f"The destination needs {count} distinct schedulable hosts with room above the disk reserve")
    return sorted(original), sorted(eligible, key=lambda d: (d["host"], d["disk"]))


def check_destination(read, ref, *, complete=False):
    name = ref["copy_claims"][ref["temp"]].get("csi_handle")
    if not name:
        return False
    if ref["copy_claims"][ref["temp"]].get("csi_driver") != "driver.longhorn.io":
        raise JOURNAL.Held("The replacement has an unexpected storage driver")
    original = set(ref["recovery_disks"]) | source_disks(read, ref["copy_claims"][ref["claim"]]["csi_handle"])
    if name == ref["copy_claims"][ref["claim"]]["csi_handle"]:
        raise JOURNAL.Held("The recovery destination points to the original volume")
    volume = read(f"{LH}/volumes/{name}")
    rows = KUBE.items(f"{LH}/replicas?labelSelector=longhornvolume%3D{name}", read=read)
    active = [r for r in rows if not (r["spec"].get("failedAt") or r["metadata"].get("deletionTimestamp"))]
    if any(r["spec"].get("volumeName") != name or r["spec"].get("diskID") in original for r in active):
        raise JOURNAL.Held("The replacement was scheduled on an original disk or its ownership changed")
    wanted = ref["recovery_copies"]
    if volume["metadata"].get("deletionTimestamp") or volume["spec"].get("dataEngine", "v1") != "v1":
        raise JOURNAL.Held("The replacement volume changed or is being removed")
    if volume["spec"]["numberOfReplicas"] != wanted:
        raise JOURNAL.Held("The replacement replica count changed from the reviewed target")
    if len(active) != wanted or any(not r["spec"].get("nodeID") or not r["spec"].get("diskID") for r in active):
        return False
    reviewed = {(d["host"], d["uid"]) for d in ref["recovery_targets"]}
    if any((r["spec"]["nodeID"], r["spec"]["diskID"]) not in reviewed for r in active):
        raise JOURNAL.Held("A replacement replica was placed outside the reviewed destination disks")
    if len({r["spec"]["diskID"] for r in active}) != wanted or len({r["spec"]["nodeID"] for r in active}) != wanted:
        raise JOURNAL.Held("The replacement replicas must be on separate hosts")
    if complete:
        if any(not safe_complete_replica(r["spec"]) for r in active):
            return False
        status = volume["status"]
        if status.get("robustness") not in ("healthy", "unknown") or status.get("restoreRequired"):
            return False
        if status["state"] == "attached":
            engines = KUBE.items(f"{LH}/engines?labelSelector=longhornvolume%3D{name}", read=read)
            expected = {r["metadata"]["name"]: "RW" for r in active}
            if (len(engines) != 1 or engines[0]["spec"].get("volumeName") != name or
                    engines[0]["status"].get("currentState") != "running" or
                    engines[0]["status"].get("replicaModeMap") != expected or status.get("robustness") != "healthy" or
                    any(r["status"].get("currentState") != "running" for r in active)):
                return False
        elif status["state"] != "detached" or any(r["status"].get("currentState") != "stopped" for r in active):
            return False
    return True


def file_script(online):
    start = ["set -eu -o pipefail", "apk add --no-cache rsync >/dev/null", "echo '==> copying'"]
    rsync = "rsync -aHAXxS --numeric-ids"
    progress = " --info=progress2 --no-inc-recursive /src/ /dst/ | tr '\\r' '\\n'"
    if online:
        return "\n".join(start + ["rc=0", rsync + progress + " || rc=$?",
                        'case "$rc" in 0|24) ;; *) exit "$rc";; esac', "sync", "echo '==> seeded'"])
    # A newly formatted ext4 destination has an empty lost+found of its own.
    # Protect it only when absent from the source and verified to be empty.
    return "\n".join(start + ["set --", "if [ ! -e /src/lost+found ] && [ ! -L /src/lost+found ] && [ -d /dst/lost+found ]; then",
                     "  test ! -L /dst/lost+found", "  find /dst/lost+found -mindepth 1 -print -quit >/tmp/recovery-entries",
                     "  test ! -s /tmp/recovery-entries", "  set -- '--filter=P /lost+found/'", "fi",
                     rsync + ' --checksum --delete-delay "$@"' + progress, "sync", "echo '==> verifying'",
                     rsync + ' -nc --delete --itemize-changes "$@" /src/ /dst/ >/tmp/recovery-differences',
                     'if test -s /tmp/recovery-differences; then echo "==> copied files differ"; exit 3; fi',
                     "echo '==> verified'"])
