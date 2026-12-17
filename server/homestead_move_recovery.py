"""Review recoverable stops in an approved cluster upgrade."""
import copy
import re
import time
from contextlib import contextmanager

import homestead_combinations as COMBINATIONS
import homestead_operations as OPS
import homestead_os_canary as CANARY
import homestead_validated as POLICY
import homestead_validation_parts as PARTS


class ReleaseChanged(ValueError):
    """Only the Homestead release changed in the installed inventory."""


def _legacy_alert_stop(item):
    """Before dev.37 the alert stop was saved only in the job message."""
    message = item.get("message", "")
    # A dev.37 poll could time out on the review's policy lock and replace
    # that message. Accept only the adjacent stop at the same step, never an
    # older pause across another transition or a line of command output.
    if message == "Status temporarily unavailable: The shared job store is busy, so no job was started":
        history = item.get("history") or []
        if len(history) < 2 or history[-1].get("m") != message:
            return False
        if any(row.get("output") or row.get("s") != "running" or row.get("p") != item["progress"]
               for row in history[-2:]):
            return False
        message = history[-2].get("m", "")
    return message.startswith("Move paused. ") and "while the canary soaked:" in message


def _probe_stop(item):
    obs = item["ref"].get("observation") or {}
    if obs.get("alert_stop") or not obs.get("name"):
        return False
    # Through dev.40 a failed readiness check only saved this message. Never
    # infer a recoverable pause from a different host, a log line or a substring.
    return obs.get("probe_stop") is True or item.get("message") == (
        f"Move paused. the canary failed its checks: the node probe on {obs['name']} is not Ready. "
        "The other hosts were left as they are Cancel the remaining steps to start a new review.")


def controller_stop(item):
    # Through dev.46 only this exact pre-reservation refusal was persisted.
    # Never infer a safe retry from a log line or a generic dispatch error.
    ref = item["ref"]
    index = ref.get("idx")
    steps = ref.get("plan", {}).get("steps", [])
    return (not ref.get("child") and not ref.get("release_stop")
            and type(index) is int and 0 <= index < len(steps)
            and steps[index]["part"] in PARTS.DISTRIBUTIONS
            and (ref.get("controller_stop") is True or item.get("message") == (
                "Move paused. Review the Kubernetes controller separately. Homestead cannot confirm who manages it. "
                "Cancel the remaining steps to start a new review.")))


def eligible(item):
    ref = item["ref"]
    obs = ref.get("observation") or {}
    if controller_stop(item):
        return (item["status"] == "running" and ref.get("stage") == "paused"
                and ref.get("approved") is True and not item.get("cancel_request"))
    if ref.get("release_stop") is True:
        return bool(item["status"] == "running" and ref.get("stage") == "paused"
                    and ref.get("approved") is True and not item.get("cancel_request")
                    and ref.get("child") and "custom" not in ref["plan"])
    return bool(item["status"] == "running" and ref.get("stage") == "paused"
                and ref.get("approved") is True and not item.get("cancel_request")
                and ref.get("idx") == 1 and not ref.get("child") and obs
                and (obs.get("alert_stop") or _legacy_alert_stop(item) or _probe_stop(item)))


def can_skip_wait(item):
    ref = item["ref"]
    obs = ref.get("observation") or {}
    now = time.time()
    return bool(item["status"] == "running" and ref.get("stage") == "observing"
                and ref.get("approved") is True and not item.get("cancel_request")
                and ref.get("idx") == 1 and not ref.get("child") and not obs.get("alert_stop")
                and not obs.get("probe_until") and not obs.get("probe_stop")
                and len(ref["plan"]["steps"]) > 1 and now < ref.get("deadline", 0)
                and now < obs.get("since", 0) + obs.get("wait", 0))


def summary(item):
    if controller_stop(item):
        return ("Homestead could not verify who manages Kubernetes upgrades. The Kubernetes update hasn’t started. "
                "Check the controller and cluster health again to continue.")
    if item["ref"].get("release_stop"):
        ref = item["ref"]
        step = ref["plan"]["steps"][ref["idx"]]
        done = f"{step['node']} restarted" if step["part"] == "kernel" else f"{step['part']} updated"
        return f"{done}. Check cluster health and review the remaining steps. Completed updates won’t run again."
    name = item["ref"]["observation"]["name"]
    if _probe_stop(item):
        return (f"The node probe on {name} was unavailable during monitoring. "
                "No other host has restarted. Review the checks to resume monitoring.")
    return f"An alert paused monitoring after {name} updated. Review current health before continuing."


def review_release(plan, version):
    target = plan["target_pin"]
    package = target.get("kernel_package_version")
    if not COMBINATIONS.valid_kernel_package_version(package) or not COMBINATIONS.covers_release(target, version, package):
        raise ValueError("This Homestead release needs a new review of the tested set.")
    # Keep the original source and signed record intact. Only the installed
    # application version in the post-step inventories can have changed.
    for step in plan["steps"]:
        step["spec"] = {**step["spec"], "homestead": version}


def _alerts(obs, *, probe_stop=False):
    entries = CANARY._log()
    read = CANARY._record(obs)
    if (not CANARY._complete(obs, entries, read) or not entries
            or (read and entries[0]["id"] > read[0] + 1)):
        raise ValueError("The alert history is incomplete. Start a new upgrade review.")
    raised = CANARY.new_alerts(obs["since"], entries, read[0] if read else None)
    if (not raised and not probe_stop) or (obs.get("alert_stop") and not any(e["id"] == obs["alert_stop"] for e in raised)):
        raise ValueError("The original alert could not be verified. Start a new upgrade review.")
    active = CANARY._active(time.time())
    if probe_stop and CANARY.pending(obs["since"]):
        raise ValueError("A new health warning is still being checked. Wait for it to clear and check again.")
    current = {r["key"]: r for r in active if not r.get("event") and r.get("severity") in CANARY.SERIOUS}
    cleared = {e["key"]: e["id"] for e in entries if e.get("phase") == "resolved" and not e.get("event")}
    recovered, packages = set(), set()
    for e in raised:
        key = e["key"]
        if _security(e):
            continue
        if not key.startswith(CANARY.VOLUME):
            raise ValueError("Review the other alert in Timeline and start a new upgrade review. " + e["title"])
        name = CANARY._volume(e)
        if key in current or cleared.get(key, 0) <= e["id"]:
            raise ValueError(f"Recovery of {name} is unconfirmed. Check its copies in Volumes, then check again.")
        recovered.add(name)
    for row in current.values():
        if _security(row):
            packages.add(row["title"])
        elif not row["key"].startswith(CANARY.OWN):
            raise ValueError("Resolve the current alert first. " + row["title"])
    # Advance only to the reviewed log cursor. Later alerts remain visible to
    # watch(), including another failure on a just-recovered volume.
    end = entries[-1]
    return sorted(recovered), sorted(packages), [end["id"], end["id"], end["at"]]


def _security(row):
    return row.get("severity") == "degraded" and re.fullmatch(r"hostos:[^:]+:security", row["key"])


def _idle(items, item):
    other = [j for j in items if j["id"] != item["id"]]
    POLICY.require_idle_platform(other, OPS.TERMINAL)
    children = [j for j in other if j["ref"].get("move_id") == item["id"] and j["kind"] in ("os-rollout", "platform-upgrade")]
    if controller_stop(item):
        ref = item["ref"]
        completed = ref["plan"]["steps"][:ref["idx"]]
        if len(children) != len(completed):
            raise ValueError("Cannot confirm which updates started. Check Jobs and start a new review.")
        for index, step in enumerate(completed):
            matches = [j for j in children if j["ref"].get("move_step") == index]
            kernel = step["part"] == "kernel"
            if (len(matches) != 1 or matches[0]["status"] != "succeeded" or matches[0].get("cancel_request")
                    or matches[0]["kind"] != ("os-rollout" if kernel else "platform-upgrade")
                    or not kernel and any(matches[0]["ref"].get(key) != value for key, value in (
                        ("component", PARTS.REGISTRY[step["part"]].row), ("from", step["from"]), ("to", step["to"])))):
                raise ValueError("Cannot confirm the completed updates. Check Jobs and start a new review.")
    elif item["ref"].get("release_stop"):
        # Jobs may have trimmed older steps. The current child is retained
        # until its parent advances. Verify its exact identity on both reads.
        ref = item["ref"]
        index = ref["idx"]
        current = [j for j in children if j["ref"].get("move_step") == index]
        kind = "os-rollout" if ref["plan"]["steps"][index]["part"] == "kernel" else "platform-upgrade"
        if (len(current) != 1 or current[0]["kind"] != kind or current[0]["id"] != ref["child"]
                or current[0]["status"] != "succeeded" or current[0].get("cancel_request")
                or any(j["ref"].get("move_step", -1) > index for j in children)):
            raise ValueError("Cannot confirm the completed update. Check Jobs before starting a new review.")
    elif (len(children) != 1 or children[0]["kind"] != "os-rollout" or children[0]["status"] != "succeeded"
            or children[0]["ref"].get("move_step") != 0):
        raise ValueError("Cannot confirm the completed host update. Start a new upgrade review.")
    if any(j["kind"] in ("host-os", "os-rollout", "node-power") and j["status"] not in OPS.TERMINAL for j in other):
        raise ValueError("Wait for the current host update or restart to finish.")


def _inspect_remaining(item, ref, expires):
    import homestead_combination_move as M
    plan = ref["plan"]
    controller = controller_stop(item)
    # A controller refusal precedes the current step. A release stop follows it.
    boundary = ref["idx"] if controller else ref["idx"] + 1
    monitor = not controller and boundary == 1 and bool(plan.get("first_host"))
    if controller:
        ref["controller_identity"] = M.COMPONENTS.review_controller(recovery=True)
    if monitor:
        M.KERNEL.check_first_settings(plan["first_host"])
    M._check_live(ref, boundary, review_release=True)
    pending = plan["steps"][boundary:]
    M.KERNEL.check_restarts(plan, pending)
    hosts = {step["node"] for step in pending if step["part"] == "kernel"}
    now = int(time.time())
    limit = min(now + M.PREVIEW_SECONDS, ref["deadline"])
    expires = limit if expires is None else expires
    if not now < expires <= limit:
        raise ValueError("This review expired. Check again.")
    ref["checksum"] = M._digest(plan)
    view = {}
    M.job_view(item, view)
    result = dict(id=item["id"], expires=expires, monitor=monitor,
                  release=(plan["steps"][boundary - 1]["spec"] if boundary else plan["source"])["homestead"],
                  finished=[step["name"] for step in view["move"]["steps"][:boundary]],
                  steps=view["move"]["steps"][boundary:],
                  downtime=[dict(host=node, claim=disk["claim"], paused=bool(disk.get("workload")))
                            for node, disks in plan.get("downtime", {}).items() if node in hosts
                            for disk in disks.values()])
    result["controller_review" if controller else "release_review"] = True
    token = M._digest([result, item["ref"]["checksum"], ref["checksum"], ref["idx"], ref.get("child"),
                       ref.get("controller_identity"), ref["deadline"]])
    return item, ref, {**result, "token": token}


def _inspect(ident, expires=None, *, skip_wait=False):
    import homestead_combination_move as M
    items = OPS.stored()
    item = M._job(items, ident)
    if skip_wait and not can_skip_wait(item):
        raise ValueError("This upgrade is no longer waiting on first host monitoring. Check Jobs.")
    if not skip_wait and not eligible(item):
        raise ValueError("This upgrade is no longer waiting for recovery. Check Jobs.")
    M._require_approval(item)
    ref = copy.deepcopy(item["ref"])
    if ref.get("release_stop") or controller_stop(item):
        _idle(items, item)
        return _inspect_remaining(item, ref, expires)
    plan = ref["plan"]
    obs, first = ref["observation"], plan["first_host"]
    if (plan["steps"][0].get("node") != first["name"]
            or obs["name"] != first["name"] or obs["wait"] != first["wait"]
            or obs.get("credit") or not plan["created"] <= obs["since"] <= time.time()):
        raise ValueError("The original approval changed or expired. Start a new upgrade review.")
    _idle(items, item)
    # _idle verified the first restart succeeded. A leader election can now
    # put Homestead on that host without changing what was approved.
    M.KERNEL.check_first_settings(first)
    probe_stop = not skip_wait and _probe_stop(item)
    if not skip_wait and not probe_stop and (problem := CANARY.checks(first["name"])):
        raise ValueError(problem)
    previous = plan["steps"][0]["spec"]["homestead"]
    M._check_live(ref, 1, review_release=True)
    M.KERNEL.check_restarts(plan, plan["steps"][1:])
    release = plan["steps"][0]["spec"]["homestead"]
    if skip_wait:
        # Validate the entire original observation, even a brief alert between
        # polls. A skip cannot acknowledge alerts or change the start time.
        verdict, message = CANARY.watch(obs, skip_wait=True)
        if verdict != "go":
            raise ValueError(message)
        recovered, packages, cursor = [], [], obs["log_read"]
    else:
        if probe_stop:
            obs["probe_required"] = True
            if problem := CANARY.checks(first["name"], observation=obs, now=time.time()):
                raise ValueError(problem)
            if obs.get("probe_until") or not obs.get("probe_ready_uid"):
                raise ValueError(f"Waiting for the node probe on {first['name']} to become ready. Check again shortly.")
        recovered, packages, cursor = _alerts(obs, probe_stop=probe_stop)
    now = int(time.time())
    if expires is None:
        expires = min(now + M.PREVIEW_SECONDS, ref["deadline"])
        if skip_wait:
            expires = min(expires, int(obs["since"] + obs["wait"]))
    if not now < expires <= min(now + M.PREVIEW_SECONDS, ref["deadline"]):
        raise ValueError("This review expired. Check again.")
    ref["checksum"] = M._digest(plan)
    view = {}
    M.job_view(item, view)
    result = dict(id=ident, host=first["name"], until=obs["since"] + first["wait"], expires=expires,
                  steps=view["move"]["steps"][1:], recovered=recovered, security=packages,
                  downtime=[dict(host=node, claim=disk["claim"], paused=bool(disk.get("workload")))
                            for node, disks in plan.get("downtime", {}).items() if node != first["name"]
                            for disk in disks.values()],
                  release=release if release != previous else "")
    if skip_wait:
        result["next_host"] = plan["steps"][1]["node"]
    if probe_stop:
        result["probe_ready"] = True
    token = M._digest([skip_wait, result, ref["checksum"], item["ref"]["checksum"], obs, cursor, ref["deadline"],
                       now >= result["until"]])
    if not skip_wait:
        obs.pop("alert_stop", None)
        obs.pop("probe_stop", None)
        obs["log_read"] = cursor
    return item, ref, {**result, "token": token}


@contextmanager
def _review_lock(ident, skip_wait):
    # A running observation polls under the same policy lock. Keep the poll
    # from timing out and overwriting the countdown during a slow review.
    if not skip_wait:
        with POLICY.POLICY_LOCK:
            yield
        return
    import homestead_combination_move as M
    M._job(OPS.stored(), ident)
    try:
        with OPS._job_lock(ident), POLICY.POLICY_LOCK:
            yield
    except TimeoutError:
        raise ValueError("Homestead is checking the upgrade. Try again in a moment.") from None


def review(body, *, skip_wait=False):
    if set(body) != {"id"}:
        raise ValueError("Select the upgrade in Jobs.")
    with _review_lock(body["id"], skip_wait):
        return _inspect(body["id"], skip_wait=skip_wait)[2]


def resume(body, *, skip_wait=False):
    import homestead_combination_move as M
    if (set(body) != {"id", "expires", "token", "confirm"} or body["confirm"] is not True
            or type(body["expires"]) is not int):
        raise ValueError("Review cluster health and confirm before continuing.")
    with _review_lock(body["id"], skip_wait):
        original, ref, result = _inspect(body["id"], body["expires"], skip_wait=skip_wait)
        if body["token"] != result["token"]:
            raise ValueError("The upgrade or alert history changed. Check again.")
        with OPS.transaction() as txn:
            item = M._job(txn.items, body["id"])
            if item != original or time.time() >= result["expires"] or (skip_wait and not can_skip_wait(item)):
                raise ValueError("The job changed or this review expired. Check Jobs.")
            _idle(txn.items, item)
            if result.get("controller_review"):
                ref.pop("controller_stop", None)
                item["ref"] = {**ref, "stage": "ready"}
                message = "Checking health again before starting the Kubernetes update."
            elif result.get("release_review"):
                # Consume the same successful child through the usual resolver.
                # This also starts first-host monitoring when it is still due.
                ref.pop("release_stop")
                item["ref"] = {**ref, "stage": "waiting"}
                message = "Checking health again before continuing the upgrade."
            elif skip_wait:
                # Only the normal resolver may dispatch the next reviewed step.
                item["ref"] = {**ref, "stage": "ready"}
                message = f"Remaining monitoring time for {result['host']} skipped by an administrator. Checking the next step."
            else:
                item["ref"] = {**ref, "stage": "observing"}
                message = f"Monitoring {result['host']} again. The original waiting period still applies."
            OPS._finish(item, "running", item["progress"], message)
            txn.save()
            return M._public(item)
