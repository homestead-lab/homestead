"""The optional, reviewed Longhorn stage of a managed kernel rollout."""
import time

import homestead_operations as OPS
import homestead_restart_prep as PREP


def review(steps):
    import homestead_longhorn as lh
    hosts = [s["node"] for s in steps if s["part"] == "kernel"]
    try:
        rows = PREP.review(lh, hosts)["volumes"]
    except Exception:
        return {"hosts": hosts, "unavailable": True, "volumes": []}
    eligible = []
    for row in rows:
        snapshot = "snapshot" in row["actions"] and not row.get("saved")
        check = "check" in row["actions"]
        if snapshot or check:
            eligible.append({k: row[k] for k in ("node", "volume", "token", "claim", "namespace", "head", "unchecked")}
                            | {"snapshot": snapshot, "check": check})
    if len(eligible) > 256:
        return {"hosts": hosts, "unavailable": True, "volumes": []}
    return {"hosts": hosts, "volumes": eligible, "excluded": len(rows) - len(eligible)}


def selection(plan, body):
    storage = plan.get("storage_prep")
    mode = body.get("preparation")
    if not storage or not (storage["volumes"] or storage.get("unavailable")):
        if mode is not None or body.get("create_snapshot"):
            raise ValueError("This review does not include storage preparation.")
        return None
    if mode not in ("skip", "check", "snapshot"):
        raise ValueError("Choose how to prepare storage or explicitly skip preparation.")
    if (mode == "snapshot") != (body.get("create_snapshot") is True):
        raise ValueError("Confirm the listed one-time snapshots before continuing.")
    if mode != "skip" and not any(row[mode] for row in storage["volumes"]):
        raise ValueError("This storage preparation option is unavailable. Refresh the review.")
    return mode


def _queue(storage, mode):
    items = []
    for row in storage["volumes"]:
        take = mode == "snapshot" and row["snapshot"]
        if take or row["check"]:
            items.append({k: row[k] for k in ("node", "volume", "token")} | {"action": "snapshot" if take else "check"})
    return {"items": items, "create_snapshot": mode == "snapshot"}


def advance(item):
    import homestead_combination_move as move
    import homestead_longhorn as lh
    ref = item["ref"]
    plan = move._review(ref)
    children = [j for j in OPS.stored() if j["kind"] == PREP.KIND and j["ref"].get("move_id") == item["id"]]
    if not children and not ref.get("prep_sent"):
        move.recheck_current(ref)
        ref["prep_sent"] = True
        OPS.checkpoint(item)
        job = PREP._batch(lh, _queue(plan["storage_prep"], ref["preparation"]), move_id=item["id"])
        ref["child"] = job["id"]
        return "running", 0, "Preparing storage. Hosts stay online until checks finish."
    if len(children) != 1 or ref.get("child", children[0]["id"]) != children[0]["id"]:
        raise ValueError("Cannot verify the storage preparation job. Check Jobs before continuing.")
    child = children[0]
    ref["child"] = child["id"]
    if child["status"] not in OPS.TERMINAL:
        return "running", 0, OPS.plain_message(child["message"])
    if child["status"] != "succeeded":
        raise ValueError(f"Storage preparation stopped. {child['message']}")
    ref.pop("child", None)
    ref.update(prepared=True, temporary=child["ref"]["temporary"], stage="ready",
               deadline=min(ref["deadline"], int(time.time()) + plan["run_seconds"]))
    return "running", 0, "Storage prepared. Rechecking the cluster before updating the first host."
