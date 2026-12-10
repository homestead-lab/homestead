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
    if hold.get("pending") and (not hold.get("engine") or not hold.get("since") or
            not isinstance(hold.get("sources"), dict) or len(hold["sources"]) != hold["kept"] or
            not all(isinstance(uid, str) and uid for uid in hold["sources"].values())):
        raise ValueError("The pending pause is missing its reviewed replicas")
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
                (modes[key] == "RW" and not FAILURES.safe_complete_replica(spec))):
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
    engine_uid, proof = None, {}
    if action == "resume":
        if not hold or spec["numberOfReplicas"] != hold["desired" if hold.get("pending") else "kept"]:
            raise ValueError("Copy settings changed. Review the current replica count.")
    else:
        if hold:
            raise ValueError("This volume already has a rebuild pause. Refresh its status.")
        if not _attached(volume):
            raise ValueError("Pause is available on attached volumes outside restore and migration")
        engine, modes, replicas = _replicas(name, read)
        engine_uid = engine["metadata"]["uid"]
        proof = {n: [r["metadata"]["uid"], modes[n]] for n, r in replicas.items()}
        kept = sum(m == "RW" for m in modes.values())
        since = FAILURES._timestamp(status.get("lastDegradedAt") or "")
        history = FAILURES.by_volume([engine], {name: since}) if since and status.get("robustness") == "degraded" else {}
        if history.get(name, {}).get("count", 0) < 2 or kept >= spec["numberOfReplicas"]:
            raise ValueError("Pause requires repeated failures during the current loss of redundancy")
        hold = {"uid": meta["uid"], "desired": spec["numberOfReplicas"], "kept": kept}
    plan = {"volume": name, "action": action, **{k: hold[k] for k in ("uid", "desired", "kept")},
            "pending": bool(hold.get("pending")), "incomplete": sorted(n for n, (_, mode) in proof.items() if mode == "WO")}
    context = {"actor": actor, "operation": "volume-rebuild", "plan": plan, "replicas": proof, "saved": hold,
               "engine_uid": engine_uid, "generation": meta.get("generation", meta["resourceVersion"])}
    return plan, context, volume


def _attached(volume):
    spec, status = volume["spec"], volume["status"]
    return (status.get("state") == "attached" and not spec.get("migrationNodeID") and
            not status.get("restoreRequired") and not status.get("isStandby") and not spec.get("standby"))


def preview(body, actor, read):
    plan, context, _ = review(body, actor, read)
    return {**plan, "capacity_token": REVIEW.issue({"volume": plan["volume"], "action": plan["action"]}, context)}


def _patch(volume, hold, send, count=None):
    meta = volume["metadata"]
    payload = {"metadata": {"resourceVersion": meta["resourceVersion"],
                            "annotations": {KEY: json.dumps(hold) if hold else None}}}
    if count is not None:
        payload["spec"] = {"numberOfReplicas": count}
    send("PATCH", f"{LH}/volumes/{meta['name']}", payload, ctype="application/merge-patch+json")


def settle(name, read, send):
    """Only lower the target between attempts, with the original complete sources still present."""
    volume = read(f"{LH}/volumes/{name}")
    hold = saved(volume)
    if not hold or not hold.get("pending") or volume["spec"]["numberOfReplicas"] != hold["desired"]:
        return
    if volume["metadata"].get("deletionTimestamp") or not _attached(volume):
        return
    engine, modes, replicas = _replicas(name, read)
    if "WO" in modes.values():
        return
    if len(replicas) >= hold["desired"] and volume["status"].get("robustness") == "healthy":
        _patch(volume, None, send)
        return
    if (engine["metadata"]["uid"] != hold["engine"] or volume["status"].get("robustness") != "degraded" or
            volume["status"].get("lastDegradedAt") != hold["since"] or
            {n:r["metadata"]["uid"] for n, r in replicas.items()} != hold["sources"]):
        return
    _patch(volume, {k:hold[k] for k in ("uid", "kept", "desired")}, send, hold["kept"])


def change(body, actor, read, send):
    plan, context, volume = review(body, actor, read)
    if not REVIEW.valid({k: body.get(k) for k in ("volume", "action", "capacity_token")}, context):
        raise ValueError("Review this volume and its current replicas again")
    if plan["action"] == "resume":
        _patch(volume, None, send, None if plan["pending"] else plan["desired"])
        return {"ok": True, "detail": f"Longhorn will maintain {plan['desired']} copies."}
    hold = dict(context["saved"])
    if plan["incomplete"]:
        hold.update(pending=True, engine=context["engine_uid"], since=volume["status"]["lastDegradedAt"],
                    sources={n:uid for n, (uid, mode) in context["replicas"].items() if mode == "RW"})
        _patch(volume, hold, send)
        return {"ok": True, "detail": "Pause requested. The current rebuild can finish. Homestead checks between retries."}
    _patch(volume, hold, send, plan["kept"])
    return {"ok": True, "detail": "Rebuild retries paused for this volume."}
