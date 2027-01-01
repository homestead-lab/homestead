"""Narrow, drain-only MCP restart policy on top of the normal power review."""
import hashlib
import json
import time

import homestead_kube as KUBE
import homestead_maintenance as MAINTENANCE
import homestead_operations as OPS
import homestead_ports as PORTS
import homestead_restart_ready as READY
import homestead_share_health as SHARES

BUSY = ("node-power", "os-rollout", "combination-move", "cluster-shutdown", "container-rebalance",
        "kernel-upgrade", "storage-rebalance", "volume-rename", "reclass")
TTL = 1800


def cluster_blocker(read):
    jobs = OPS.stored()
    busy = next((j for j in jobs if j.get("kind") in BUSY and j.get("status") not in OPS.TERMINAL), None)
    if busy:
        return f"Follow {busy.get('title') or busy['kind']} in Jobs before restarting."
    network = PORTS.recent_stall()
    if network:
        return network
    nodes = KUBE.items("/api/v1/nodes", read=read)
    if len(nodes) < 2 or any(n["spec"].get("unschedulable") or n["metadata"].get("deletionTimestamp")
                             or not any(c["type"] == "Ready" and c["status"] == "True"
                                        for c in n["status"]["conditions"]) for n in nodes):
        return "Wait until all hosts are ready and accepting workloads."
    volumes = KUBE.items(SHARES.LH + "volumes", read=read)
    rows = SHARES.findings(volumes, read)
    if rows:
        return f"{rows[0]['label']} may block new connections. {rows[0]['reason']} {SHARES.REVIEW}"
    for engine in KUBE.items(SHARES.LH + "engines", read=read):
        status = engine["status"]
        if (any(row.get(flag) for field, flag in (("rebuildStatus", "isRebuilding"), ("purgeStatus", "isPurging"),
                                                 ("restoreStatus", "isRestoring"))
                for row in (status.get(field) or {}).values())
                or any(row.get("state") == "in_progress" for row in (status.get("backupStatus") or {}).values())):
            return "Wait for the active storage operation to finish. Check Volumes before restarting."
    for v in volumes:
        state = v["status"]
        if (state["state"] not in ("attached", "detached") or state.get("restoreRequired") or state.get("expansionRequired")
                or state.get("robustness") not in (("healthy", "unknown") if state["state"] == "detached" else ("healthy",))):
            return f"Check {v['metadata']['name']} in Volumes. Wait for storage to be healthy."
    prior = READY.state(read, jobs, volumes=volumes)
    return READY.warning(prior) if prior.get("node") and not prior["ready"] else ""


def _local_effects(rows, blocked):
    """Only device mounts, temporary storage, Longhorn's manager and verified CSI sockets.
    Keep persistent host paths, other drivers and unverified claims blocked."""
    effects = []
    for row in rows:
        if not MAINTENANCE.on_host(row):
            continue
        pod, source, kind = (row.get(key) for key in ("pod", "source", "kind"))
        if not pod or not source:
            blocked.append("Incomplete local storage inventory. Review this host in Hosts.")
            continue
        if kind == "emptyDir (deleted by drain)":
            effect = "Temporary files are deleted"
        elif kind == "host-local path (not moved)" and row.get("instance_manager") is True:
            effect = "Longhorn manages this host path during the drain"
        elif (kind == "host-local path (not moved)" and row.get("csi_socket") is True
              and source == "/var/lib/kubelet/plugins/driver.longhorn.io"):
            effect = "Longhorn reconnects this storage controller to its local driver"
        elif (kind == "host-local path (not moved)" and row.get("controller_certs") is True
              and source in MAINTENANCE.CONTROLLER_CERTS):
            effect = "The upgrade controller reads certificate files from its new host"
        elif kind == "host-local path (not moved)" and source in ("/dev/dri", "/dev/bus/usb"):
            effect = "The device stays on this host. The app may be interrupted"
        else:
            blocked.append(f"{pod} uses {source} ({kind}). Review this storage in Hosts.")
            continue
        effects.append({"pod": pod, "source": source, "effect": effect})
    return sorted(effects, key=lambda item: (item["pod"], item["source"], item["effect"]))


def review(plan, read):
    """Return only reviewable facts. Never send raw pod specs or arbitrary options to MCP."""
    blocked = list(plan["blockers"])
    if not plan["ready"] or plan.get("operation"):
        if not blocked:
            blocked.append("Wait for the host checks to pass.")
    if (plan["action"] != "reboot" or plan["force"] or plan["planned_outage"] or plan["cordoned"]
            or not plan["node_uid"] or not plan["boot_id"] or not plan["review_token"]):
        blocked.append("Only a normal restart of a ready host in a multi-host cluster is supported.")
    if plan["drain_blockers"] or plan["requires_blocker_ack"]:
        blocked.extend(row.get("what") or "Review the drain blocker in Hosts." for row in plan["drain_blockers"])
        if not plan["drain_blockers"]:
            blocked.append("Resolve the drain blockers in Hosts before restarting.")
    pause = plan.get("store_pause") or {}
    idle = plan.get("idle_disk")
    moving = [i for i in plan["hold"] if i["id"] != pause.get("workload")]
    moves = sorted(i["id"] for i in moving)
    if plan["stranded"] or any("move" not in i["options"] or not i["hosts"] for i in moving):
        blocked.append("Some workloads cannot move. Review downtime in Hosts.")
    effects = _local_effects(plan["maintenance"]["local_storage"], blocked)
    if plan["storage_unknown"]:
        blocked.append("Cannot verify the storage inventory. Review it in Hosts.")
    reduced = []
    for v in plan["volumes"]:
        if (pause or idle) and v["name"] in plan["downtime"] and v["claim"] == (idle or pause["claim"]):
            continue
        if (v["risk"] not in ("single-copy", "resync") or v["healthy_elsewhere"] < 1
                or "rebuilding_pct" in v or not v["healthy_here"]
                or v["healthy_elsewhere"] + 1 < v["copies_wanted"]):
            blocked.append(f"{v['claim']} needs a complete copy on another host and all copies healthy.")
        if v["risk"] == "single-copy":
            reduced.append(v["claim"])
    if plan["requires_data_ack"] and not (reduced or effects or pause or idle):
        blocked.append("Review the storage risk in Hosts.")
    if not blocked:
        try:
            why = cluster_blocker(read)
        except Exception:
            why = "Cannot verify cluster and storage health. Check Cluster Health and review again."
        if why:
            blocked.append(why)
    return {"node": plan["node"], "ready": not blocked, "blockers": blocked, "move": moves,
            **({"store_pause": pause} if pause else {}),
            **({"idle_disk": idle} if idle else {}),
            "one_copy_remaining": sorted(reduced), "affected_volumes": len(plan["volumes"]),
            "local_effects": effects, "warnings": plan["warnings"]}


def token(plan, facts, issued):
    # The power review binds node UID, boot, quorum, pods, holds and volume copies.
    data = json.dumps([plan["review_token"], facts, issued], sort_keys=True).encode()
    return f"{issued}." + hashlib.sha256(data).hexdigest()


def preview(plan, read):
    facts = review(plan, read)
    if facts["ready"]:
        facts["review_token"] = token(plan, facts, int(time.time()))
    return facts


def validate(plan, read, supplied, accept, accept_local=False, accept_store=False, accept_idle=False):
    facts = review(plan, read)
    if not facts["ready"]:
        raise ValueError(" ".join(facts["blockers"])[:550])
    try:
        issued = int(str(supplied).partition(".")[0])
    except ValueError:
        issued = 0
    if not 0 <= time.time() - issued <= TTL or supplied != token(plan, facts, issued):
        raise ValueError("The host review changed or expired. Run preview_host_restart again.")
    if facts["one_copy_remaining"] and accept is not True:
        raise ValueError("Confirm temporary reduced redundancy for the listed volumes before restarting.")
    if facts["local_effects"] and accept_local is not True:
        raise ValueError("Confirm temporary file removal and host device interruptions before restarting.")
    if bool(facts.get("store_pause")) != (accept_store is True):
        raise ValueError("Review and confirm the interruption to backup storage.")
    if bool(facts.get("idle_disk")) != (accept_idle is True):
        raise ValueError("Review and confirm that the idle disk can stay offline.")
    return facts
