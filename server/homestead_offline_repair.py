"""Admin review of a detached, single-copy original: one free block or a second replica."""
import contextlib
import json
import re
import shlex
from pathlib import Path

import homestead_capacity_review as REVIEW
import homestead_hostrun as HOST
import homestead_kube as KUBE
import homestead_names as NAMES
import homestead_operations as OPS
import homestead_rebuild_pause as PAUSE
import homestead_routes as ROUTER
import homestead_storage_guard as GUARD
from homestead_rebuild_failures import safe_complete_replica

LH = PAUSE.LH
NATIVE_REPAIR = NAMES.key("offline-repair-original")
WORKER = Path(__file__).with_name("homestead_offline_block.py")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def name(value):
    require(isinstance(value, str) and len(value) <= 253 and re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", value),
            "Choose a valid volume, node or claim.")
    return value


def identity(obj):
    meta = obj["metadata"]
    require(not meta.get("deletionTimestamp") and meta.get("uid"), "A reviewed resource is disappearing.")
    return meta["uid"]


def original(read, volume, retained=None):
    v = read(f"{LH}/volumes/{volume}")
    spec, status = v["spec"], v["status"]
    require(v["metadata"]["name"] == volume and spec.get("dataEngine") == "v1" and spec["numberOfReplicas"] == 1
            and spec.get("cloneMode") not in ("linked-clone", "linkedClone") and not status.get("isStandby")
            and status["state"] == "detached" and status.get("robustness") != "faulted" and not status.get("restoreRequired")
            and not any(spec.get(k) for k in ("nodeID","migrationNodeID","standby","backingImage","encrypted"))
            and not status.get("currentNodeID"), "Choose a detached Longhorn V1 original with one copy outside restore or migration.")
    if retained:
        pv = read("/api/v1/persistentvolumes/" + name(retained))
        ref = pv["spec"]["claimRef"]
        marker = pv["metadata"].get("annotations", {}).get(NAMES.key("reclass-old"))
        require(marker == f"{ref['namespace']}/{ref['name']}" and ref.get("uid") and pv["status"]["phase"] == "Released"
                and pv["spec"]["persistentVolumeReclaimPolicy"] == "Retain", "This PV is no longer a retained original.")
        # A replacement can already have the old claim's name. Confirm the physical PV instead.
        label = "PV/" + name(retained)
        bound_uid = None
    else:
        ks = status["kubernetesStatus"]
        ns, claim = name(ks["namespace"]), name(ks["pvcName"])
        pvc = read(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{claim}")
        pv = read("/api/v1/persistentvolumes/" + name(pvc["spec"]["volumeName"]))
        bound_uid = identity(pvc)
        require(pvc["status"]["phase"] == pv["status"]["phase"] == "Bound" and
                pv["spec"]["claimRef"]["uid"] == bound_uid, "The original claim binding changed.")
        label = f"{ns}/{claim}"
    csi = pv["spec"]["csi"]
    require(csi["driver"] == "driver.longhorn.io" and csi["volumeHandle"] == volume, "The PV points at another volume.")
    owners = [p["metadata"]["uid"] for p in KUBE.items("/api/v1/persistentvolumes", read=read)
              if (p["spec"].get("csi") or {}).get("driver") == "driver.longhorn.io"
              and p["spec"]["csi"].get("volumeHandle") == volume]
    require(owners == [identity(pv)], "Another PV references this original volume.")
    va = read(f"{LH}/volumeattachments/{volume}")
    require(not va["spec"]["attachmentTickets"], "A client has requested this volume.")
    for pod in ([] if retained else KUBE.items(f"/api/v1/namespaces/{ns}/pods", read=read)):
        if pod.get("status", {}).get("phase") not in ("Succeeded", "Failed"):
            require(all(m.get("persistentVolumeClaim", {}).get("claimName") != claim for m in pod["spec"].get("volumes", [])),
                    "A pod uses the original claim. Stop its writers before proceeding.")
    selector = "?labelSelector=longhornvolume%3D" + volume
    objects = []
    for kind in ("replicas", "engines"):
        rows = KUBE.items(f"{LH}/{kind}{selector}", read=read)
        require(len(rows) == 1, "A single stopped engine and a single complete source replica are required.")
        obj = rows[0]
        require(obj["spec"]["volumeName"] == volume and obj["spec"]["desireState"] == obj["status"]["currentState"] == "stopped",
                "The engine or replica is changing state.")
        objects.append(obj)
    replica, engine = objects
    rs = replica["spec"]
    require(safe_complete_replica(rs), "Longhorn cannot confirm the original replica is complete.")
    hold = PAUSE.saved(v)
    require(not hold or (not hold.get("pending") and hold["kept"] == 1 and hold["desired"] == 2),
            "Review the existing retry pause and its protection target first.")
    pin = {"ids":[identity(o) for o in (v, pv, va, replica, engine)], "claim_uid":bound_uid, "volume":volume,
           "claim":label, "host":name(rs["nodeID"]), "disk_id":rs["diskID"],
           "replica":replica["metadata"]["name"], "size":int(spec["size"]), "pause":hold,
           "volume_mode":pv["spec"].get("volumeMode","Filesystem"), "generation":v["metadata"]["generation"]}
    return v, rs, pin


def capacity(read, v, pin):
    floor = int(read(f"{LH}/settings/storage-minimal-available-percentage")["value"])
    over = int(read(f"{LH}/settings/storage-over-provisioning-percentage")["value"])
    require(0 <= floor <= 100 and over > 0, "Invalid Longhorn capacity settings.")
    actual, size = int(v["status"]["actualSize"]), pin["size"]
    require(actual > 0 and size > 0, "Longhorn has not reported the snapshot-chain size.")
    tags = v["spec"].get("diskSelector") or []
    hosts = v["spec"].get("nodeSelector") or []
    def empty_setting(kind):
        value = read(f"{LH}/settings/allow-empty-{kind}-selector-volume")["value"]
        require(value in ("false", "true"), "Unknown Longhorn selector policy.")
        return value == "true"
    empty_disks = not tags and empty_setting("disk")
    empty_hosts = not hosts and empty_setting("node")
    def matches(want, have, allow_empty):
        return set(want) <= set(have or []) and bool(want or not have or allow_empty)
    def ready(obj, types):
        return types <= {c["type"] for c in obj.get("conditions", []) if c.get("status") == "True"}
    zone_policy = v["spec"].get("replicaZoneSoftAntiAffinity") or "ignored"
    require(zone_policy in ("ignored","enabled","disabled"), "Unknown volume zone policy.")
    if zone_policy == "ignored":
        setting = read(f"{LH}/settings/replica-zone-soft-anti-affinity")["value"]
        require(setting in ("false","true"), "Unknown cluster zone policy.")
        distinct_zone = setting == "false"
    else:
        distinct_zone = zone_policy == "disabled"
    nodes = KUBE.items(f"{LH}/nodes", read=read)
    source = [n for n in nodes if n["metadata"]["name"] == pin["host"]]
    require(len(source) == 1, "Cannot confirm the source replica's host zone.")
    source_zone = source[0]["status"].get("zone") or ""
    rows = []
    for n in nodes:
        host, spec = n["metadata"]["name"], n["spec"]
        if (host == pin["host"] or not spec["allowScheduling"] or spec.get("evictionRequested") or
                not ready(n["status"], {"Ready","Schedulable"}) or not matches(hosts, spec.get("tags"), empty_hosts)):
            continue
        for disk, ds in spec["disks"].items():
            status = n["status"]["diskStatus"].get(disk, {})
            if (not ds["allowScheduling"] or ds.get("evictionRequested") or ds.get("diskType","filesystem") != "filesystem"
                    or not matches(tags, ds.get("tags"), empty_disks) or not status.get("diskUUID")
                    or status["diskUUID"] == pin["disk_id"] or not ready(status, {"Ready"})):
                continue
            maximum, reserved, scheduled, available = (int(status["storageMaximum"]), int(ds["storageReserved"]),
                                                       int(status["storageScheduled"]), int(status["storageAvailable"]))
            require(0 <= reserved <= maximum and 0 <= available <= maximum and scheduled >= 0, "Invalid disk capacity report.")
            # Longhorn requires strictly more available space than the reserve after the copy.
            usable = available - maximum * floor // 100 - 1
            scheduled_room = (maximum - reserved) * over // 100 - scheduled
            same_zone = distinct_zone and (n["status"].get("zone") or "") == source_zone
            fits = not same_zone and usable >= actual and scheduled_room >= size and ready(status, {"Schedulable"})
            rows.append({"host":host, "disk":disk, "id":status["diskUUID"], "usable":max(0,usable),
                         "short":max(0,actual-usable), "logical_short":max(0,size-scheduled_room), "same_zone":same_zone, "fits":fits})
    return {"actual":actual, "floor":floor, "disks":sorted(rows, key=lambda r:(r["host"], r["disk"]))}


def host_config(body, read, pin, rs):
    disk = read(f"{LH}/nodes/{pin['host']}")
    matches = [d for key, d in disk["spec"]["disks"].items()
               if disk["status"]["diskStatus"].get(key, {}).get("diskUUID") == rs["diskID"]]
    require(len(matches) == 1 and matches[0]["path"] == rs["diskPath"] and matches[0].get("diskType","filesystem") == "filesystem",
            "The replica directory and its disk do not agree.")
    directory = rs["dataDirectoryName"]
    require(re.fullmatch(re.escape(pin["volume"]) + r"-[a-f0-9]+", directory), "Unrecognized replica directory.")
    require(pin["volume_mode"] == "Filesystem", "Block-mode claims cannot use filesystem free-block repair.")
    snapshot, device = body.get("snapshot"), body.get("device")
    require(isinstance(snapshot, str) and len(snapshot) <= 220 and re.fullmatch(r"volume-snap-[A-Za-z0-9_-]+\.img", snapshot)
            and isinstance(device, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", device),
            "Enter the base snapshot filename and the kernel disk name.")
    for key in ("block", "sector"):
        require(type(body.get(key)) is int and 0 <= body[key] < 2**53, "Enter nonnegative block and sector numbers.")
    return {"directory":directory, "disk":rs["diskPath"], "disk_id":rs["diskID"], "size":pin["size"],
            "snapshot":snapshot, "device":device, "block":body["block"], "sector":body["sector"]}


def inspect_host(pin, config, approved=None):
    payload = json.dumps({"config":config, "approved":approved})
    # Kubernetes exec v4 has no stdin EOF. Read exactly the bundled worker length.
    source = WORKER.read_bytes()
    loader = f"import sys; exec(compile(sys.stdin.buffer.read({len(source)}), '<offline-repair>', 'exec'))"
    result = HOST.run(pin["host"], "exec python3 -I -c " + shlex.quote(loader) + " " + shlex.quote(payload), stdin=source,
                      timeout=180, change="Repair an offline Longhorn snapshot block" if approved else "")
    require(result.exit_code == 0 and not result.cut, (result.stderr or "The host inspection could not finish.")[-500:])
    return json.loads(result.stdout)


def handle(body, actor, read, send, apply=False):
    volume, action = name(body.get("volume")), body.get("action")
    require(action in ("block","rebuild"), "Choose a repair action.")
    with contextlib.ExitStack() as guard:
        guard.enter_context(GUARD.volume(OPS, read, volume))
        v, rs, pin = original(read, volume, body.get("retained"))
        context = {"actor":actor, "original":pin, "action":action}
        config = {"volume":volume, "action":action}
        plan = {"claim":pin["claim"], "volume":volume, "host":pin["host"], "replica":pin["replica"], "action":action}
        if action == "rebuild":
            require("offlineRebuilding" in v["spec"] and "replicaSoftAntiAffinity" in v["spec"] and
                    v["spec"].get("dataLocality") != "strict-local", "This volume does not support an independent offline rebuild.")
            plan.update(capacity(read,v,pin))
            targets = [r["id"] for r in plan["disks"] if r["fits"]]
            plan["allowed"] = bool(targets)
            context.update(targets=targets, actual=plan["actual"], floor=plan["floor"])
        else:
            host = host_config(body,read,pin,rs)
            context["block"] = host
            if apply:
                fingerprint = body.get("fingerprint")
                require(isinstance(fingerprint,str) and re.fullmatch("[a-f0-9]{64}",fingerprint), "Inspect the block first.")
            else:
                # A slow read from failing media must not hold up unrelated operations.
                # Apply repeats the cluster checks and the host proof under the write guard.
                guard.close()
                result = inspect_host(pin, host)
                plan.update(result, allowed=not result["readable"])
                fingerprint = result.get("fingerprint")
            context["fingerprint"] = fingerprint
        if not apply:
            if plan["allowed"]:
                plan["capacity_token"] = REVIEW.issue(config,context)
            return plan
        require(body.get("confirm") == pin["claim"] and body.get("acknowledge") is True and
                REVIEW.valid({**config, "capacity_token":body.get("capacity_token")}, context),
                "Review the current original and type its exact claim name to confirm.")
        if action == "block":
            result = inspect_host(pin, host, fingerprint)
            return {"ok":True, "checksum":result["checksum"], "detail":"Zeroed one 4 KiB block and verified the full 2 MiB SHA-256."}
        require(plan["allowed"], "No independent disk has enough capacity above its reserve.")
        meta = {"resourceVersion":v["metadata"]["resourceVersion"], "annotations":{NATIVE_REPAIR:identity(v)}}
        if pin["pause"]:
            meta["annotations"][PAUSE.KEY] = None
        send("PATCH", f"{LH}/volumes/{volume}", {"metadata":meta, "spec":{"numberOfReplicas":2,
             "replicaSoftAntiAffinity":"disabled", "offlineRebuilding":"enabled"}}, ctype="application/merge-patch+json")
        ROUTER.forget("volumes","vol","lhrebuild")
        return {"ok":True, "detail":"Requested two copies on separate hosts. Follow the rebuild on Volumes."}
