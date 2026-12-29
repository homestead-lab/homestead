"""Longhorn shared filesystem health. Inspection never starts recovery."""
import hashlib
import ipaddress
import re
from datetime import datetime, timezone

import homestead_kube as KUBE
import homestead_hostrun as HOST
import homestead_operations as OPS
import homestead_ports as PORTS
import homestead_storage_guard as GUARD

LH = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system/"
LEASE = "/apis/coordination.k8s.io/v1/namespaces/longhorn-system/leases/"
PODS = "/api/v1/namespaces/longhorn-system/pods/"
REVIEW = "Review shared storage in Cluster Health."


class Blocked(ValueError):
    """A safe, actionable explanation for the operator."""


def _age(stamp):
    if not stamp:
        return None
    return (datetime.now(timezone.utc) - datetime.fromisoformat(stamp.replace("Z", "+00:00"))).total_seconds()


def _shared(volume):
    spec = volume.get("spec") or {}
    return spec.get("accessMode") == "rwx" and not spec.get("migratable")


def _label(volume):
    claim = volume["status"].get("kubernetesStatus") or {}
    return "/".join(filter(None, (claim.get("namespace"), claim.get("pvcName")))) if claim.get("pvcName") else volume["metadata"]["name"]


def inspect(volume, lease):
    """A missed renewal and Longhorn's cleared failover marker are different.
    Neither is sufficient on its own to authorize a restart."""
    state = volume["status"]
    spec = (lease or {}).get("spec") or {}
    holder = spec.get("holderIdentity")
    healthy = state.get("robustness") == "healthy" and state.get("state") == "attached"
    running = state.get("shareState") == "running"
    reason = ""
    if state.get("state") != "attached":
        reason = "The volume is not attached. Check its status in Volumes."
    elif lease is not None and not holder:
        reason = "Longhorn has not assigned a file server yet."
    elif holder and (not spec.get("acquireTime") or not spec.get("renewTime")):
        reason = "Longhorn has not finished moving the file server."
    elif holder and _age(spec["renewTime"]) > max(30, 3 * spec["leaseDurationSeconds"]):
        reason = "The file server stopped sending its heartbeat."
    elif holder and holder != state.get("currentNodeID"):
        reason = "Longhorn has not confirmed the new file server location."
    elif not running or state.get("robustness") not in ("healthy", "degraded"):
        reason = "Longhorn cannot confirm that new connections can use this volume."
    return {"volume": volume["metadata"]["name"], "label": _label(volume),
            "host": holder or state.get("currentNodeID", ""), "reason": reason,
            "healthy": healthy and running and not reason}


def findings(volumes, read):
    shared = [v for v in volumes if _shared(v) and v["status"].get("state") == "attached"]
    if not shared:
        return []
    leases = {r["metadata"]["name"]: r for r in KUBE.items(LEASE[:-1], read=read)}
    return [row for v in shared if (row := inspect(v, leases.get(v["metadata"]["name"])))["reason"]]


def scan(read=None):
    read = read or KUBE.kget
    return findings(KUBE.items(LH + "volumes", optional_group="longhorn.io", read=read), read)


def alerts():
    return [{"key": "share-heartbeat:" + r["volume"], "category": "degraded", "severity": "degraded",
             "title": r["label"] + " may block new connections", "body": r["reason"] + " " + REVIEW,
             "href": "/system/cluster?section=health", "admins": True} for r in scan()]


def require_healthy(volumes, read):
    rows = findings(volumes, read)
    if rows:
        row = rows[0]
        raise Blocked(f"{row['label']} may block new connections. {row['reason']} {REVIEW}")


def check_claim(handle, read):
    name = KUBE.request_name(handle)
    volume = read(LH + "volumes/" + name)
    _need(_named(volume) == name and volume["spec"].get("accessMode") == "rwx",
          f"Cannot confirm the shared storage configuration. {REVIEW}")
    require_healthy([volume], read)


def check_app(dep, read):
    """Check only the claims mounted by this rollout. Never gate unrelated apps."""
    volumes = dep["spec"]["template"]["spec"].get("volumes") or []
    for mount in volumes:
        claim = (mount.get("persistentVolumeClaim") or {}).get("claimName")
        if not claim:
            continue
        ns = dep["metadata"]["namespace"]
        try:
            pvc = read(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{claim}")["spec"]
            if "ReadWriteMany" not in pvc["accessModes"]:
                continue
            pv = read("/api/v1/persistentvolumes/" + pvc["volumeName"])["spec"]
            csi = pv.get("csi") or {}
            if csi.get("driver") != "driver.longhorn.io":
                continue
            check_claim(csi["volumeHandle"], read)
        except Blocked:
            raise
        except Exception as error:
            raise ValueError(f"Cannot check storage for {ns}/{claim}. {REVIEW}") from error


def _need(condition, message):
    if not condition:
        raise Blocked(message)


def _named(obj):
    return obj["metadata"]["name"]


def _engine_evidence(volume, read, nodes):
    """An unknown engine record is not proof of data loss or of healthy copies.
    Ask the running V1 engine for its membership, without writing to it."""
    name = _named(volume)
    wanted = volume["spec"]["numberOfReplicas"]
    _need(type(wanted) is int and wanted >= 2 and volume["spec"].get("dataEngine") == "v1",
          "Guided restart needs at least two copies on a Longhorn V1 volume.")
    engines = KUBE.items(LH + "engines?labelSelector=longhornvolume%3D" + name, read=read)
    _need(len(engines) == 1, "Wait for a single storage engine.")
    engine = engines[0]
    spec, state = engine["spec"], engine["status"]
    node = volume["status"]["currentNodeID"]
    _need(spec["volumeName"] == name and spec["nodeID"] == node and spec["desireState"] == "running"
          and state["currentState"] == "unknown" and not engine["metadata"].get("deletionTimestamp")
          and not spec.get("requestedBackupRestore") and not state.get("isExpanding")
          and not any(s.get("isRebuilding") for s in (state.get("rebuildStatus") or {}).values())
          and not any(s.get("isPurging") for s in (state.get("purgeStatus") or {}).values())
          and not any(s.get("state") == "in_progress" for s in (state.get("backupStatus") or {}).values())
          and not any(c.get("type") == "FilesystemReadOnly" and c.get("status") == "True"
                      for c in state.get("conditions") or []), "The storage engine changed or needs inspection.")
    image = state["currentImage"]
    _need(re.fullmatch(r"docker.io/longhornio/longhorn-engine:v1\.\d+\.\d+", image) and image == spec["image"],
          "Homestead cannot verify this engine version.")
    im = KUBE.request_name(state["instanceManagerName"])
    manager = read(LH + "instancemanagers/" + im)
    process = manager["status"]["instanceEngines"][_named(engine)]["status"]
    port = process["portStart"]
    ip = str(ipaddress.IPv4Address(manager["status"]["ip"]))
    _need(im.startswith("instance-manager-") and manager["spec"]["nodeID"] == node
          and manager["status"]["currentState"] == "running" and process["state"] == "running"
          and process["uuid"] and str(process["conditions"]["FilesystemReadOnly"]).lower() == "false"
          and type(port) is int and 0 < port <= 65535, "The storage process is unavailable.")
    replicas = KUBE.items(LH + "replicas?labelSelector=longhornvolume%3D" + name, read=read)
    addresses = spec["replicaAddressMap"]
    locations = {r["spec"]["nodeID"] for r in replicas}
    _need(len(replicas) == wanted and len(set(addresses.values())) == wanted
          and len(locations) == wanted and locations.issubset(nodes)
          and state["currentReplicaAddressMap"] == addresses and set(addresses) == {_named(r) for r in replicas}
          and all(r["spec"]["volumeName"] == name and r["spec"]["healthyAt"] and not r["spec"].get("failedAt")
                  and not r["metadata"].get("deletionTimestamp") for r in replicas),
          "Wait for all copies on separate hosts before restarting.")
    # Interactive pod exec stays confined to the installation namespace.
    # Read through the existing host helper, using the manager's host path.
    instance = read(PODS + im)
    _need(instance["spec"]["nodeName"] == node and instance["status"]["podIP"] == ip
          and instance["status"]["phase"] == "Running" and not instance["metadata"].get("deletionTimestamp")
          and instance["metadata"]["labels"].get("longhorn.io/component") == "instance-manager",
          "The host running this storage engine changed. Check again.")
    binary = "/var/lib/longhorn/engine-binaries/" + image.replace("/", "-").replace(":", "-") + "/longhorn"
    answer = HOST.run(node, f"exec {binary} --url {ip}:{port} ls", timeout=10, wait=12)
    lines = answer.stdout.strip().splitlines()
    rows = [line.split() for line in lines[1:]]
    _need(answer.exit_code == 0 and not answer.cut and not answer.stderr.strip() and lines
          and lines[0].split()[:2] == ["ADDRESS", "MODE"] and len(rows) == wanted
          and all(len(row) >= 2 and row[1] == "RW" for row in rows)
          and {row[0] for row in rows} == {"tcp://" + addr for addr in addresses.values()},
          "Could not verify all live copies as ready for reads and writes.")
    return (engine["metadata"]["uid"], im, process["uuid"], ip, port, sorted(addresses.items()))


def _no_conflict(name, read):
    network = PORTS.recent_stall()
    _need(not network, network)
    _need(not GUARD.reasons(OPS.stored(), handle=name, read=read), GUARD.PROTECTED)


def _evidence(v, lease, read):
    name = _named(v)
    holder = lease["spec"]["holderIdentity"]
    status = v["status"]
    _need(holder and not lease["spec"].get("acquireTime") and not lease["spec"].get("renewTime")
          and status.get("currentNodeID") == holder and status.get("robustness") == "unknown"
          and status.get("state") == "attached" and status.get("shareState") == "running"
          and not v["metadata"].get("deletionTimestamp") and not status.get("restoreRequired")
          and not v["spec"].get("migrationNodeID") and not v["spec"].get("disableFrontend")
          and not status.get("isStandby") and not status.get("expansionRequired")
          and lease["metadata"].get("uid") and lease["metadata"].get("resourceVersion")
          and _named(lease) == name and not lease["metadata"].get("deletionTimestamp"),
          "Wait for Longhorn to finish recovery, then check again.")
    times = [m["time"] for m in lease["metadata"].get("managedFields", []) if m.get("time")]
    _need(times and min(_age(t) for t in times) >= 180, "Allow three minutes for automatic recovery first.")
    nodes = KUBE.items("/api/v1/nodes", read=read)
    _need(len(nodes) >= 2 and holder in {_named(n) for n in nodes}
          and all(not n["metadata"].get("deletionTimestamp") and not n["spec"].get("unschedulable")
                  and any(c["type"] == "Ready" and c["status"] == "True"
                  for c in n["status"]["conditions"]) for n in nodes), "Wait for all hosts to be ready and accepting work.")
    pod = read(PODS + "share-manager-" + name)
    meta = pod["metadata"]
    _need(not meta.get("deletionTimestamp") and meta.get("uid") and meta.get("resourceVersion")
          and meta["labels"].get("longhorn.io/component") == "share-manager"
          and meta["labels"].get("longhorn.io/share-manager") == name and pod["spec"]["nodeName"] == holder
          and meta["name"] == "share-manager-" + name and pod["status"]["phase"] == "Running"
          and any(r.get("controller") and r["kind"] == "ShareManager" and r["name"] == name
                  and r["apiVersion"] == "longhorn.io/v1beta2" and r.get("uid")
                  and any(o.get("uid") == r["uid"] and o.get("kind") == "ShareManager"
                          for o in lease["metadata"]["ownerReferences"]) for r in meta["ownerReferences"]),
          "The original file server is no longer running. Check again.")
    _no_conflict(name, read)
    evidence = _engine_evidence(v, read, {_named(n) for n in nodes})
    token = (name, v["metadata"]["uid"], holder, meta["uid"], lease["metadata"]["uid"],
             lease["metadata"]["resourceVersion"], evidence)
    return token, meta


def review(name, confirmation=None):
    name = KUBE.request_name(name)
    read = KUBE.kget
    volume = read(LH + "volumes/" + name)
    _need(_shared(volume) and _named(volume) == name, "Select a Longhorn shared filesystem.")
    lease = KUBE.get_optional(LEASE + name, read=read)
    row = inspect(volume, lease)
    row["apps"] = sorted({w["workloadName"] for w in (volume["status"].get("kubernetesStatus") or {})
                          .get("workloadsStatus") or [] if w.get("workloadName")})
    if confirmation is None and not row["reason"]:
        if not lease or not lease["spec"].get("renewTime"):
            row.update(healthy=False, blocked="Cannot confirm a current file server heartbeat. Check Volumes.")
        return row
    try:
        token, meta = _evidence(volume, lease, read)
    except Exception as error:
        if confirmation is not None:
            raise ValueError("The checks no longer pass. Review the volume again.") from error
        row["blocked"] = str(error) if isinstance(error, Blocked) else "Cannot verify the file server and its live copies."
        return row
    token = hashlib.sha256(repr((token, row["label"], row["apps"])).encode()).hexdigest()
    row.update(token=token, copies=volume["spec"]["numberOfReplicas"])
    if confirmation is not None:
        _need(confirmation == {"volume": name, "token": token, "backup": True, "confirm": row["label"]}
              and confirmation["backup"] is True, "Verify a separate backup and confirm the volume name.")
        _no_conflict(name, read)
        latest = read(LH + "volumes/" + name)
        _need(latest["metadata"]["uid"] == volume["metadata"]["uid"] and latest["spec"] == volume["spec"]
              and latest["status"] == volume["status"] and not latest["metadata"].get("deletionTimestamp"),
              "The volume changed. Check again.")
        current = read(LEASE + name)
        _need(current["metadata"]["resourceVersion"] == lease["metadata"]["resourceVersion"],
              "The heartbeat changed. Check again.")
        KUBE.ksend("DELETE", PODS + meta["name"], {"apiVersion": "v1", "kind": "DeleteOptions",
                    "preconditions": {"uid": meta["uid"], "resourceVersion": meta["resourceVersion"]}})
        return {"requested": True}
    return row


def recover(body):
    _need(isinstance(body, dict) and body.get("backup") is True and body.get("token") and body.get("confirm"),
          "Review the volume and verify a separate backup first.")
    return review(body.get("volume"), body)
