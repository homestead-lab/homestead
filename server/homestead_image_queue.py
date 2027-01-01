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
MEMORY_WAIT = 90
MEMORY_RECHECK = 30
_RAM = re.compile(r"projected RAM reaches ([\d.]+)% \(warning at ([\d.]+)%\)")
_RESERVE = re.compile(r"less than ([\d.]+) GiB host reserve remains")
MARKER = NAMES.key("image-queue")


def _key(context, capacity):
    # Original dev.17 tickets and jobs have just this combined fingerprint.
    warnings = sorted({re.sub(r"\d+(?:\.\d+)?%", "#%", w) for w in capacity["warnings"]})
    return JOURNAL.digest([REVIEW.review_form(context), warnings])


def _warnings(capacity):
    # Preserve 2.10.1 fingerprints for queues that are already running.
    # Keep the host and original reading available for explaining a stop.
    warnings = {}

    def record(scope, host, message):
        normalized = re.sub(r"^projected RAM reaches [\d.]+% (?=\(warning at )", "projected RAM ", message)
        warnings[JOURNAL.digest([scope, host, normalized])] = (host, message)

    for scope, plan in (("after", capacity), ("overlap", capacity.get("rollout", {}).get("overlap") or {})):
        for node in plan.get("candidates", []):
            for message in node.get("warnings", []):
                record(scope, node["name"], message)
    for message in capacity["warnings"]:
        record("all", "", message)
    return warnings


def _checks(context, capacity):
    return {"app": JOURNAL.digest([context["uid"], context["settled"]]),
            "proposal": JOURNAL.digest(REVIEW.review_form(context)), "warnings": sorted(_warnings(capacity))}


def _wait_for_memory(row, added):
    # Only measured memory fluctuations can settle on their own. Never
    # defer a placement, missing metrics or other non-memory warning.
    readings = []
    for host, message in added:
        ram, reserve = _RAM.fullmatch(message), _RESERVE.fullmatch(message)
        if not ram and not reserve:
            where = f"{host} · " if host else ""
            raise ValueError(f"{where}{message.rstrip('.')}. Review remaining apps before updating.")
        if host:
            detail = (f"{host} may reach {ram[1]}% memory use (warning at {ram[2]}%)." if ram else
                      f"{host} may have less than {reserve[1]} GiB of memory free.")
            readings.append((bool(ram), detail))
    if not readings:
        raise ValueError(f"{added[0][1]}. Review remaining apps before updating.")
    detail = max(readings, key=lambda reading: reading[0])[1]
    now = time.time()
    deadline = row.setdefault("memory_deadline", now + MEMORY_WAIT)
    if now >= deadline:
        raise ValueError(f"{detail} No update started for this app. Review remaining apps to approve or free memory.")
    row["memory_recheck"] = min(now + MEMORY_RECHECK, deadline)
    row["memory_message"] = f"{detail} Checking every {MEMORY_RECHECK}s for up to {MEMORY_WAIT}s before asking for approval."
    return "memory", row["memory_message"]


def ticket(body, context, capacity):
    checks = _checks(context, capacity)
    key = JOURNAL.digest(checks)
    return {"key": key, "checks": checks, "token": REVIEW.issue(body, {"image-queue": key})}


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
            item = {"ns": ns, "name": name, "key": key, "phase": "waiting"}
            if "checks" in review:
                if not isinstance(review["checks"], dict) or JOURNAL.digest(review["checks"]) != key:
                    raise ValueError(f"Review {ns}/{name} again. Its checks do not match the approval.")
                item["checks"] = review["checks"]
            items.append(item)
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
            # Also recover dev.17 jobs. Every write has a persisted receipt
            # first, even if Kubernetes never returned the result.
            if phase == "failed" and not any(k in row for k in ("started", "spec", "uid")):
                phase = "not started"
                if out.get("message", "").endswith("The app, image or capacity review changed. Review the update again."):
                    out["message"] = (f"{row['ns']}/{row['name']} was not updated. Its previous review no longer matches. "
                                      "Choose Review remaining apps to check it again.")
            elif phase in ("waiting", "memory"):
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
    if row["phase"] == "memory" and time.time() < row["memory_recheck"]:
        return "memory", row["memory_message"]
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
    if capacity["blocked"]:
        raise ValueError("No host currently has room for this rollout or meets its requirements. Review remaining apps.")
    if "checks" in row:
        approved = row["checks"]
        current_checks = _checks(context, capacity)
        if JOURNAL.digest(approved) != row["key"]:
            raise ValueError("The saved review could not be verified. Review remaining apps.")
        if current_checks["app"] != approved["app"]:
            raise ValueError("The app configuration changed. Review remaining apps.")
        if current_checks["proposal"] != approved["proposal"]:
            raise ValueError("The proposed image or rollback image changed. Review remaining apps.")
        added = set(current_checks["warnings"]).difference(approved["warnings"])
        if added:
            return _wait_for_memory(row, [value for key, value in _warnings(capacity).items() if key in added])
    elif _key(context, capacity) != row["key"]:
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
