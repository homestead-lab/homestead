"""A reviewed, volume-local pause for a repeatedly failing Longhorn V1 rebuild."""
import json
import re

import homestead_capacity_review as REVIEW
import homestead_kube as KUBE
import homestead_rebuild_failures as FAILURES

LH = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system"
KEY = "homestead.io/rebuild-pause"


def saved(volume):
    raw = (volume.get("metadata", {}).get("annotations") or {}).get(KEY)
    if raw is None:
        return None
    hold = json.loads(raw)
    if not (isinstance(hold, dict) and type(hold.get("kept")) is int and type(hold.get("desired")) is int
            and 0 < hold["kept"] < hold["desired"] <= 20 and hold.get("uid") == volume["metadata"]["uid"]):
        raise ValueError("The saved rebuild pause does not match this volume")
    return hold


def summary(volume):
    try:
        return saved(volume)
    except (KeyError, TypeError, ValueError):
        return {"invalid": True}


def _replicas(name, read):
    engines = KUBE.items(f"{LH}/engines?labelSelector=longhornvolume%3D{name}", read=read)
    if len(engines) != 1 or engines[0]["spec"]["volumeName"] != name:
        raise ValueError("A single active volume engine is required")
    engine = engines[0]
    modes = engine["status"].get("replicaModeMap") or {}
    if engine["status"].get("currentState") != "running" or not modes or set(modes.values()) - {"RW", "WO"}:
        raise ValueError("The engine cannot confirm its complete and rebuilding copies")
    replicas = KUBE.items(f"{LH}/replicas?labelSelector=longhornvolume%3D{name}", read=read)
    active = {}
    for replica in replicas:
        meta, spec = replica["metadata"], replica["spec"]
        key = meta["name"]
        if spec.get("volumeName") != name:
            raise ValueError("Replica ownership changed")
        if key not in modes:
            if not spec.get("failedAt") and (spec.get("healthyAt") or spec.get("lastHealthyAt") or spec.get("active")):
                raise ValueError("Another complete replica needs review")
            continue
        if (meta.get("deletionTimestamp") or not spec.get("active") or spec.get("failedAt") or
                replica["status"].get("currentState") != "running" or
                bool(spec.get("healthyAt")) != (modes[key] == "RW") or
                (modes[key] == "WO" and spec.get("lastHealthyAt"))):
            raise ValueError("Replica health changed. Refresh before pausing.")
        active[key] = replica
    if set(active) != set(modes) or "RW" not in modes.values():
        raise ValueError("No confirmed complete source for this rebuild")
    return engine, modes, active


def review(body, actor, read):
    name, action = body.get("volume"), body.get("action")
    if not isinstance(name, str) or len(name) > 253 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", name):
        raise ValueError("Choose a valid volume")
    if action not in ("pause", "resume"):
        raise ValueError("Choose pause or resume")
    volume = read(f"{LH}/volumes/{name}")
    meta, spec, status = volume["metadata"], volume["spec"], volume["status"]
    if meta["name"] != name or meta.get("deletionTimestamp") or spec.get("dataEngine", "v1") != "v1":
        raise ValueError("Choose an existing Longhorn V1 volume")
    hold = saved(volume)
    targets = {}
    proof = {}
    engine_uid = None
    if action == "resume":
        if not hold or spec["numberOfReplicas"] != hold["kept"]:
            raise ValueError("Copy settings changed. Review the current replica count.")
    else:
        if (status.get("state") != "attached" or spec.get("migrationNodeID") or status.get("restoreRequired")
                or status.get("isStandby") or spec.get("standby")):
            raise ValueError("Pause is available on attached volumes outside restore and migration")
        engine, modes, replicas = _replicas(name, read)
        engine_uid = engine["metadata"]["uid"]
        kept = sum(m == "RW" for m in modes.values())
        if not hold:
            since = FAILURES._timestamp(status.get("lastDegradedAt") or "")
            history = FAILURES.by_volume([engine], {name: since}) if since and status.get("robustness") == "degraded" else {}
            if history.get(name, {}).get("count", 0) < 2 or kept >= spec["numberOfReplicas"]:
                raise ValueError("Pause requires repeated failures during the current loss of redundancy")
            hold = {"uid": meta["uid"], "desired": spec["numberOfReplicas"], "kept": kept}
        elif hold["kept"] != kept or spec["numberOfReplicas"] != kept:
            raise ValueError("The complete copies changed. Review the volume before continuing.")
        targets = {n: r for n, r in replicas.items() if modes[n] == "WO"}
        proof = {n: [r["metadata"]["uid"], modes[n]] for n, r in replicas.items()}
    plan = {"volume": name, "action": action, **hold, "incomplete": sorted(targets)}
    context = {"actor": actor, "operation": "volume-rebuild", "plan": plan, "replicas": proof,
               "engine_uid": engine_uid, "generation": meta.get("generation", meta["resourceVersion"])}
    return plan, context, volume, targets


def preview(body, actor, read):
    plan, context, _, _ = review(body, actor, read)
    return {**plan, "capacity_token": REVIEW.issue({"volume": plan["volume"], "action": plan["action"]}, context)}


def change(body, actor, read, send):
    plan, context, volume, targets = review(body, actor, read)
    if not REVIEW.valid({k: body.get(k) for k in ("volume", "action", "capacity_token")}, context):
        raise ValueError("Review this volume and its current replicas again")
    name, action = plan["volume"], plan["action"]
    hold = {k: plan[k] for k in ("uid", "desired", "kept")}
    path = f"{LH}/volumes/{name}"
    if action == "resume" or saved(volume) is None:
        send("PATCH", path, {"metadata": {"resourceVersion": volume["metadata"]["resourceVersion"],
             "annotations": {KEY: json.dumps(hold) if action == "pause" else None}},
             "spec": {"numberOfReplicas": hold["kept" if action == "pause" else "desired"]}},
             ctype="application/merge-patch+json")
    for target, before in targets.items():
        current = read(path)
        if saved(current) != hold or current["spec"]["numberOfReplicas"] != hold["kept"]:
            raise ValueError("Replica settings changed during the pause")
        engine, modes, replicas = _replicas(name, read)
        if engine["metadata"]["uid"] != context["engine_uid"]:
            raise ValueError("The engine changed during the pause. Review the volume again.")
        if target not in modes:
            continue
        if (modes[target] != "WO" or replicas[target]["metadata"]["uid"] != before["metadata"]["uid"] or
                {n: r["metadata"]["uid"] for n, r in replicas.items() if modes[n] == "RW"} !=
                {n: uid for n, (uid, mode) in context["replicas"].items() if mode == "RW"}):
            raise ValueError("The rebuild target changed. Review the paused volume.")
        m = replicas[target]["metadata"]
        send("DELETE", f"{LH}/replicas/{target}", {"kind": "DeleteOptions", "apiVersion": "v1",
             "preconditions": {"uid": m["uid"], "resourceVersion": m["resourceVersion"]}})
    return {"ok": True, "detail": "Rebuild retries paused for this volume." if action == "pause" else
            f"Rebuild retries resumed. Longhorn will maintain {hold['desired']} copies."}
