"""Clean only unused Longhorn v1 replica directories backed by a healthy, bound claim.

Longhorn's cluster-wide deletion setting does not wait for the replacement
copies. Leave it alone. Manual cleanup and the opt-in leader loop share the
same live checks and delete only the reviewed orphan, never a replica.
"""
import datetime
import hashlib
import json
import os
import re
import time

import homestead_audit as AUDIT
import homestead_drain_blockers as DRAIN
import homestead_kube as KUBE
import homestead_operations as OPS
import homestead_storage_guard as GUARD

LH = DRAIN.LH + "/"
DIRECTORY = re.compile(r"(pvc-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})-[0-9a-f]{8}")
MIN_AGE = 3600
STABLE = 900
_seen = {}


def _live(obj):
    return bool(obj and obj["metadata"].get("uid") and not obj["metadata"].get("deletionTimestamp"))


def _conditions(obj):
    return {c["type"]: c["status"] for c in obj["conditions"]}


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _disk(nodes, node, key):
    host = nodes.get(node)
    _check(_live(host), "Check the storage host.")
    disk = host["status"]["diskStatus"][key]
    cfg = host["spec"]["disks"][key]
    _check(_conditions(host["status"]).get("Ready") == "True"
           and _conditions(disk).get("Ready") == "True" and disk["diskUUID"]
           and not host["spec"].get("evictionRequested") and not cfg.get("evictionRequested"),
           "Wait for the host and disk to be ready.")
    return cfg["path"], disk["diskUUID"]


def _inventory(read):
    def listing(kind):
        return KUBE.items(LH + kind, read=read)
    ready = {n["metadata"]["name"] for n in KUBE.items("/api/v1/nodes", read=read)
             if _live(n) and _conditions(n["status"]).get("Ready") == "True"}
    return ({v["metadata"]["name"]: v for v in listing("volumes")},
            {n["metadata"]["name"]: n for n in listing("nodes") if n["metadata"]["name"] in ready},
            listing("replicas"), listing("engines"))


def _verify(row, orphan, inventory, read, now):
    volumes, nodes, replicas, engines = inventory
    meta, spec, status = orphan["metadata"], orphan["spec"], orphan["status"]
    p, node = spec["parameters"], spec["nodeID"]
    match = DIRECTORY.fullmatch(p["DataName"])
    _check(match and spec["orphanType"] in DRAIN.REPLICA_DATA and p["DiskType"] == "filesystem",
           "Review this type of data in Longhorn.")
    name = match[1]
    volume = volumes.get(name)
    _check(_live(volume), "Longhorn cannot confirm the original volume. Keep this data for recovery.")
    vs, state = volume["spec"], volume["status"]
    ks = state["kubernetesStatus"]
    ns, claim = ks["namespace"], ks["pvcName"]
    _check(ns and claim and DRAIN._NAME.fullmatch(ns) and DRAIN._NAME.fullmatch(claim),
           "Cannot identify the current claim.")
    row["claim"] = f"{ns}/{claim}"
    _check(_live(orphan) and meta.get("resourceVersion") and status["ownerID"] == node
           and _conditions(status).get("DataCleanable") == "True" and _conditions(status).get("Error") == "False",
           "Wait for Longhorn to confirm this data can be cleaned up.")
    created = datetime.datetime.fromisoformat(meta["creationTimestamp"].replace("Z", "+00:00"))
    _check(created.tzinfo and now - created.timestamp() >= MIN_AGE, "Wait one hour after Longhorn detects leftover data.")
    _check(_disk(nodes, node, p["DiskName"]) == (p["DiskPath"], p["DiskUUID"]),
           "The original disk has changed.")
    _check(not any(r["spec"]["dataDirectoryName"] == p["DataName"] for r in replicas),
           "Longhorn still references this directory.")
    pv = read("/api/v1/persistentvolumes/" + name)
    pvc = read(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{claim}")
    ref, csi = pv["spec"]["claimRef"], pv["spec"]["csi"]
    _check(_live(pv) and _live(pvc) and pv["status"]["phase"] == pvc["status"]["phase"] == "Bound"
           and ref["name"] == claim and ref["namespace"] == ns and ref["uid"] == pvc["metadata"]["uid"] == name[4:]
           and pvc["spec"]["volumeName"] == csi["volumeHandle"] == name and csi["driver"] == "driver.longhorn.io",
           "The original claim and disk no longer match.")
    count = vs["numberOfReplicas"]
    rs = [r for r in replicas if r["spec"]["volumeName"] == name]
    es = [e for e in engines if e["spec"]["volumeName"] == name]
    annotations = volume["metadata"].get("annotations") or {}
    _check(vs["dataEngine"] == "v1" and state["state"] == "attached" and state["robustness"] == "healthy"
           and not any(state.get(k) for k in ("currentMigrationNodeID", "restoreRequired", "expansionRequired", "isStandby"))
           and not vs.get("migrationNodeID") and not vs.get("standby")
           and not {"homestead.io/rebalancing", "homestead.io/rebuild-pause"}.intersection(annotations)
           and len(es) == 1 and _live(es[0]) and es[0]["status"]["currentState"] == "running",
           "Wait for the volume to be attached, healthy and idle.")
    from homestead_storage import _engine_progress
    engine = es[0]
    _check(not _engine_progress(es) and not engine["status"].get("isExpanding")
           and not engine["status"].get("snapshotsError")
           and all(b.get("state") in ("complete", "completed") for b in (engine["status"].get("backupStatus") or {}).values()),
           "Wait for storage operations to finish and resolve any storage errors.")
    _check(len({r["spec"]["nodeID"] for r in rs}) == len(rs) == count >= 2
           and engine["status"]["replicaModeMap"] == {r["metadata"]["name"]: "RW" for r in rs},
           "All requested copies must be healthy on separate hosts, with at least two copies.")
    identities = []
    for r in rs:
        s = r["spec"]
        host = nodes[s["nodeID"]]
        keys = [k for k, d in host["status"]["diskStatus"].items() if d["diskUUID"] == s["diskID"]]
        _check(_live(r) and len(keys) == 1 and _disk(nodes, s["nodeID"], keys[0])[0] == s["diskPath"]
               and s["active"] is True and s["healthyAt"] and not s.get("failedAt") and not s.get("evictionRequested")
               and not s.get("salvageRequested") and s["dataDirectoryName"] and s["engineName"] == engine["metadata"]["name"]
               and r["status"]["currentState"] == "running", "Wait for every copy to finish and become healthy.")
        identities.append((r["metadata"]["uid"], s["nodeID"], s["diskID"], s["healthyAt"], s.get("lastHealthyAt")))
    row.update(copies=count, volume=name, uid=meta["uid"], resourceVersion=meta["resourceVersion"])
    return (meta["uid"], meta["resourceVersion"], volume["metadata"]["uid"], engine["metadata"]["uid"], tuple(sorted(identities)))


def review(node, read, now=None, *, only=None):
    now = time.time() if now is None else now
    candidates = [o for o in KUBE.items(DRAIN.ORPHANS, read=read)
                  if o["spec"].get("orphanType") in DRAIN.REPLICA_DATA and o["spec"].get("nodeID") == node
                  and (only is None or o["metadata"]["name"] == only)]
    inventory = _inventory(read) if candidates else None
    rows = []
    for orphan in candidates:
        row = {"name": orphan["metadata"]["name"], "node": node}
        try:
            row["identity"] = _verify(row, orphan, inventory, read, now)
        except ValueError as error:
            row["why"] = str(error)
        except (KeyError, TypeError, AttributeError):
            row["why"] = "Storage information is incomplete. Check the volume in Longhorn."
        rows.append(row)
    return rows


def _remove(row, read, send, allowed, *, automatic=False):
    with GUARD.volume(OPS, read, row["volume"]):
        _check(not any(i["status"] not in OPS.TERMINAL for i in OPS.stored()), "Wait for active jobs to finish.")
        fresh = next(iter(review(row["node"], read, only=row["name"])), None)
        _check(fresh and fresh.get("identity") and fresh["identity"] == row["identity"] and allowed(),
               "Storage changed. Review the remaining copies again.")
        send("DELETE", DRAIN.ORPHANS + "/" + row["name"],
             {"apiVersion": "v1", "kind": "DeleteOptions",
              "preconditions": {k: row[k] for k in ("uid", "resourceVersion")}})
    at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    AUDIT.emit({"v": 1, "at": at, "replica": os.environ.get("HOSTNAME", ""),
                "via": "leader" if automatic else "review", "user": "homestead",
                "event": "replica-cleanup-requested", "method": "DELETE", "path": DRAIN.ORPHANS + "/" + row["name"],
                "detail": f"{row['claim']} on {row['node']} · {row['copies']} healthy copies verified"})


def handle(body, read, send):
    node = body.get("node")
    if not isinstance(node, str) or not DRAIN._NODE.fullmatch(node):
        raise ValueError("Choose a host.")
    rows = review(node, read)
    for row in rows:
        if row.get("identity"):
            row["token"] = hashlib.sha256(json.dumps(row["identity"]).encode()).hexdigest()
    if set(body) == {"node"}:
        return {"rows": [{k: v for k, v in r.items() if k != "identity"} for r in rows]}
    _check(body.get("confirm") is True and set(body) == {"node", "records", "confirm"}, "Confirm permanent deletion.")
    _, records = DRAIN.remove_request(body)
    by_name = {r["name"]: r for r in rows if r.get("identity")}
    selected = []
    for record, original in zip(records, body["records"]):
        row = by_name.pop(record["name"], None)
        _check(row and original.get("token") == row["token"] and all(row[k] == v for k, v in record.items()),
               "Storage changed. Review cleanup again.")
        selected.append(row)
    for row in selected:
        _remove(row, read, send, lambda: True)
    return {"requested": len(selected)}


def tick(read, send, allowed, now=None):
    """One per minute, after 15 minutes of consecutive healthy observations on this leader."""
    now = time.monotonic() if now is None else now
    previous = _seen.copy()
    _seen.clear()
    if not allowed():
        return
    nodes = {o["spec"]["nodeID"] for o in KUBE.items(DRAIN.ORPHANS, read=read)
             if o["spec"].get("orphanType") in DRAIN.REPLICA_DATA}
    ready = []
    for node in sorted(nodes):
        for row in review(node, read):
            key = row.get("identity")
            if not key:
                continue
            start, last = previous.get(key, (now, now))
            if now - last > 120:
                start = now
            _seen[key] = (start, now)
            if now - start >= STABLE:
                ready.append(row)
    if ready:
        _remove(ready[0], read, send, allowed, automatic=True)
