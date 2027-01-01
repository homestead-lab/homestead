"""One durable job for a reviewed batch of container updates.

Only admission consumes short-lived approvals. Later steps reconstruct each
proposed change and compare it with the accepted one. No manifests, registry
credentials or reusable approval tokens go into the job store.
"""
import re
import time

import homestead_capacity_review as REVIEW
import homestead_host_access as ACCESS
import homestead_kube as KUBE
import homestead_names as NAMES
import homestead_storage_journal as JOURNAL

ROLLOUT_WAIT = 15 * 60
MARKER = NAMES.key("image-queue")


def _key(context, capacity):
    # Live RAM readings can change between steps. Keep host names, placement
    # constraints and the rest of each warning intact.
    warnings = sorted({re.sub(r"\d+(?:\.\d+)?%", "#%", w) for w in capacity["warnings"]})
    return JOURNAL.digest([REVIEW.review_form(context), warnings])


def ticket(body, context, capacity):
    key = _key(context, capacity)
    return {"key": key, "token": REVIEW.issue(body, {"image-queue": key})}


def _config(row):
    return {"ns": row["ns"], "name": row["name"], "action": "update", "approved": True}


def start(request):
    import homestead_operations as OPS
    import homestead_updates as U

    rows = request.body.get("items")
    if request.role not in ("operator", "admin"):
        raise PermissionError("Only operators and administrators can update apps.")
    if not isinstance(rows, list) or not 2 <= len(rows) <= 100:
        raise ValueError("Choose between 2 and 100 apps for a queue.")
    items, seen = [], set()
    with ACCESS.acting_as(request.role):
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"ns", "name", "action", "approved", "confirm_capacity", "queue_review"}:
                raise ValueError("Review each app before starting the queue.")
            ns, name = row["ns"], row["name"]
            if not ns or not name or row["action"] != "update" or row["approved"] is not True or row["confirm_capacity"] is not True:
                raise ValueError("Approve the image and capacity review for each app.")
            KUBE.require_workload_target(ns, name)
            if (ns, name) in seen or U.PART(ns, name):
                raise ValueError("Choose each app once. Update Homestead separately.")
            seen.add((ns, name))
            U.guard_managed_smb(ns, name)
            U.enforce_update_policy(_config(row))
            review = row["queue_review"]
            key = review.get("key") if isinstance(review, dict) else None
            if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key) or not REVIEW.valid(
                    {**_config(row), "capacity_token": review.get("token")}, {"image-queue": key}):
                raise ValueError(f"Review {ns}/{name} again. Its approval is missing, invalid or expired.")
            items.append({"ns": ns, "name": name, "key": key, "phase": "waiting"})
    op = OPS.start("image-queue", f"Update {len(items)} apps", {"kind": "Containers"}, "/containers",
                   {"role": request.role, "items": items, "index": 0},
                   f"Waiting to update {items[0]['name']}.", unless=("image-queue",))
    OPS.advance_soon()
    return {"operation": op}


def view(item, out):
    rows = []
    for row in item["ref"]["items"]:
        phase = row["phase"]
        if out["status"] in ("cancelled", "failed"):
            if phase == "waiting":
                phase = "not started"
            elif phase == "submitted":
                phase = "check app"
        rows.append({"ns": row["ns"], "name": row["name"], "phase": phase})
    out["image_queue"] = rows


def _refresh(row):
    import homestead_updates as U
    U.ROUTER.forget("wl", "ov")
    U.CHECKS.refresh_soon(row["ns"], row["name"])
    U.FORCED.forget(*U.FORCED_KEYS)


def _submit(item, row):
    import homestead_cluster_server as CLUSTER
    import homestead_operations as OPS
    import homestead_updates as U

    body = _config(row)
    KUBE.require_workload_target(row["ns"], row["name"])
    if U.PART(row["ns"], row["name"]):
        raise ValueError("Update Homestead separately.")
    try:
        prepared, capacity, context = CLUSTER.image_update_capacity_plan(body, "update")
    except ValueError as error:
        if str(error) != "no image update is currently available":
            raise
        # An update made elsewhere may itself still be rolling out.
        if U.ROLLOUTS.progress(row["ns"], row["name"])["phase"] != "ready":
            raise ValueError("Another rollout is not ready yet.") from error
        return "current", "Already up to date."
    if capacity["blocked"] or _key(context, capacity) != row["key"]:
        raise ValueError("The app, image or capacity review changed. Review the update again.")
    current = prepared["current"]["metadata"]
    proposed = prepared["proposed"]
    proposed["metadata"].setdefault("annotations", {})[MARKER] = item["id"]
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    U.ROLLOUTS.stamp_rollout(proposed["spec"], now)
    U.enforce_update_policy(body)
    # Before the only PUT, persist how to recognise it. Even a lost response
    # or a change of leader can now only lead to observation, never a retry.
    row.update(phase="submitted", uid=current["uid"], spec=JOURNAL.digest(proposed["spec"]), started=time.time())
    OPS.checkpoint(item)
    U.ROLLOUTS.commit_prepared(prepared, rollout_at=now)
    _refresh(row)
    return "submitted", "Waiting for the new version to be ready."


def _follow(item, row):
    import homestead_operations as OPS
    import homestead_updates as U

    ns, name = row["ns"], row["name"]
    dep = U.kget(f"/apis/apps/v1/namespaces/{ns}/deployments/{name}")
    meta = dep["metadata"]
    # Deployment annotation changes can raise generation without changing
    # the rollout. Compare the exact stamped spec and let progress() check
    # that Kubernetes observed the latest generation.
    if (meta["uid"] != row["uid"] or JOURNAL.digest(dep["spec"]) != row["spec"]
            or (meta.get("annotations") or {}).get(MARKER) != item["id"]):
        raise ValueError("Cannot confirm the approved rollout. Check the app before trying again.")
    state = U.ROLLOUTS.progress(ns, name, dep)
    status, _, message = OPS.rollout_status(state)
    if status == "succeeded":
        _refresh(row)
        return "ready", message
    if status == "failed":
        return "failed", message
    if time.time() - row["started"] >= ROLLOUT_WAIT:
        return "failed", "Still waiting after 15 minutes. Check the app before trying again."
    return "submitted", message


def resolve(item):
    ref = item["ref"]
    index, rows = ref["index"], ref["items"]
    row = rows[index]
    if ref.get("role") not in ("operator", "admin"):
        return "failed", 0, "The original update approval could not be verified."
    with ACCESS.acting_as(ref["role"]):
        following = row["phase"] == "submitted"
        try:
            phase, message = _follow(item, row) if following else _submit(item, row)
        except (ValueError, PermissionError) as error:
            phase, message = "failed", str(error)
    row["phase"] = phase
    if phase in ("ready", "current"):
        index += 1
        ref["index"] = index
        if index == len(rows):
            return "succeeded", 100, f"All {index} apps are up to date."
        message += f" Next up is {rows[index]['name']}."
    return ("failed" if phase == "failed" else "running", index * 100 // len(rows),
            f"{row['ns']}/{row['name']} · {message}")


def cancel_plan(_item):
    return {"mode": "stop", "undo": ["Stops the queue before the next app starts."],
            "keeps": ["Completed changes stay in place. Kubernetes finishes any update already started."]}


def cancel(_item, _options):
    return "Queue stopped. Updates already started can still finish."
