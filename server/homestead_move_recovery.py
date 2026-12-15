"""Review a stopped first-host observation. Never replay a dispatch or shorten the wait."""
import copy
import re
import time

import homestead_combinations as COMBINATIONS
import homestead_operations as OPS
import homestead_os_canary as CANARY
import homestead_validated as POLICY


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


def eligible(item):
    ref = item["ref"]
    obs = ref.get("observation") or {}
    return bool(item["status"] == "running" and ref.get("stage") == "paused"
                and ref.get("approved") is True and not item.get("cancel_request")
                and ref.get("idx") == 1 and not ref.get("child") and obs
                and (obs.get("alert_stop") or _legacy_alert_stop(item)))


def summary(item):
    name = item["ref"]["observation"]["name"]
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


def _alerts(obs):
    entries = CANARY._log()
    read = CANARY._record(obs)
    if (not CANARY._complete(obs, entries, read) or not entries
            or (read and entries[0]["id"] > read[0] + 1)):
        raise ValueError("The alert history is incomplete. Start a new upgrade review.")
    raised = CANARY.new_alerts(obs["since"], entries, read[0] if read else None)
    if not raised or (obs.get("alert_stop") and not any(e["id"] == obs["alert_stop"] for e in raised)):
        raise ValueError("The original alert could not be verified. Start a new upgrade review.")
    active = CANARY._active(time.time())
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
    if (len(children) != 1 or children[0]["kind"] != "os-rollout" or children[0]["status"] != "succeeded"
            or children[0]["ref"].get("move_step") != 0):
        raise ValueError("Cannot confirm the completed host update. Start a new upgrade review.")
    if any(j["kind"] in ("host-os", "os-rollout", "node-power") and j["status"] not in OPS.TERMINAL for j in other):
        raise ValueError("Wait for the current host update or restart to finish.")


def _inspect(ident, expires=None):
    import homestead_combination_move as M
    items = OPS.stored()
    item = M._job(items, ident)
    if not eligible(item):
        raise ValueError("This upgrade is no longer waiting for recovery. Check Jobs.")
    M._require_approval(item)
    ref = copy.deepcopy(item["ref"])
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
    if problem := CANARY.checks(first["name"]):
        raise ValueError(problem)
    previous = plan["steps"][0]["spec"]["homestead"]
    M._check_live(ref, 1, review_release=True)
    M.KERNEL.check_restarts(plan, plan["steps"][1:])
    release = plan["steps"][0]["spec"]["homestead"]
    recovered, packages, cursor = _alerts(obs)
    now = int(time.time())
    if expires is None:
        expires = min(now + M.PREVIEW_SECONDS, ref["deadline"])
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
    token = M._digest([result, ref["checksum"], item["ref"]["checksum"], obs, cursor, ref["deadline"],
                       now >= result["until"]])
    obs.pop("alert_stop", None)
    obs["log_read"] = cursor
    return item, ref, {**result, "token": token}


def review(body):
    if set(body) != {"id"}:
        raise ValueError("Select the paused upgrade in Jobs.")
    with POLICY.POLICY_LOCK:
        return _inspect(body["id"])[2]


def resume(body):
    import homestead_combination_move as M
    if (set(body) != {"id", "expires", "token", "confirm"} or body["confirm"] is not True
            or type(body["expires"]) is not int):
        raise ValueError("Review the recovered cluster and confirm before continuing.")
    with POLICY.POLICY_LOCK:
        original, ref, result = _inspect(body["id"], body["expires"])
        if body["token"] != result["token"]:
            raise ValueError("The upgrade or alert history changed. Check again.")
        with OPS.transaction() as txn:
            item = M._job(txn.items, body["id"])
            if item != original or time.time() >= result["expires"]:
                raise ValueError("The paused job changed or this review expired. Check Jobs.")
            _idle(txn.items, item)
            item["ref"] = {**ref, "stage": "observing"}
            OPS._finish(item, "running", item["progress"], f"Monitoring {result['host']} again. The original waiting period still applies.")
            txn.save()
            return M._public(item)
