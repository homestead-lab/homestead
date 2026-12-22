"""Durable storage-move orchestration with replica-checked production dispatch.

The operations lock owns every resolver/inspection call. Stage functions share
one implementation for real work and read-only next-write inspection; preview
has a request-local journal and no cluster writer or durable checkpoint.
"""
import copy
import hashlib

import homestead_log_view as LOG_VIEW
import homestead_reclass as RC
import homestead_reclass_handoff as HANDOFF
import homestead_storage_journal as JOURNAL
import homestead_storage_guard as GUARD

PROTOCOL = 1
PHASES = ("seed", "stop", "copy", "cutover", "restart", "done", "rollback", "rolled-back")


def _initial_review(body, actor, ops):
    cfg, result, context = RC._review(body, actor, ops)
    # Initial approvals are specific to this engine. A legacy review must not
    # authorize the new hold/recovery semantics merely because its inputs match.
    context = {**context, "storage_protocol": 2 if cfg.get("recovery") else PROTOCOL}
    return cfg, result, context


def preview(body, actor, ops, *, runtime_check=None):
    if runtime_check is not None:
        runtime_check()
    cfg, result, context = _initial_review(body, actor, ops)
    return {key: value for key, value in result.items() if not key.startswith("_")} | {
        "warnings": result["warnings"] + ["If a step cannot be confirmed, the move pauses for review. The data is kept, and nothing is retried or rolled back automatically."],
        "capacity_token": RC.REVIEW.issue(cfg, context)}


def start_reviewed(body, actor, ops, *, runtime_check=None):
    """Persist the approved initial stop, without stopping any workload here."""
    with ops.transaction():
        if runtime_check is not None:
            runtime_check()
        cfg, result, context = _initial_review(body, actor, ops)
        token = str(body.get("capacity_token") or "")
        if (not result["ok"] or body.get("confirm_capacity") is not True or
                not RC.REVIEW.valid({**cfg, "capacity_token": token}, context)):
            raise ValueError("Review the current volume, affected workloads and warnings before starting the move")
        receipt = {"digest": hashlib.sha256(token.encode()).hexdigest(), "expires": int(token.split(".", 1)[0])}
        return RC.start(cfg["namespace"], cfg["claim"], cfg["target"], ops,
                        expected=result, handoff_review=receipt)


def check(item):
    ref = item.get("ref", {})
    if item.get("kind") != "reclass" or ref.get("storage_protocol") != (2 if "recovery_disks" in ref else PROTOCOL):
        raise JOURNAL.Held("This older storage job needs its own recovery steps, so it cannot use the new handover")
    if ref.get("handoff_phase") not in PHASES or (ref["handoff_phase"] == "seed" and ref["storage_protocol"] != 2):
        raise JOURNAL.Held("The storage move step is invalid. Check the job history.")


def recovery_cutover_review(ref):
    plan = RC.plan(ref["namespace"], ref["claim"], ref["target"], capture=True, recovery=True, seeded=True)
    if (plan["_source_binding"] != ref["online_seed"]["claims"].get(ref["claim"]) or
            plan["source_disks"] != ref["recovery_disks"] or plan["space"]["replicas"] != ref["recovery_copies"] or
            not RC.RECOVER.check_destination(RC.kget, ref, complete=True)):
        plan["blockers"].append("The source binding or replacement replica placement changed since the online copy")
        plan["ok"] = False
    return plan


def _decision(role, objects, result):
    return {"role": role, "warnings": sorted(set(result.get("warnings", []))),
            "blockers": sorted(set(result.get("blockers", []) + result.get("reasons", []))),
            "shapes": sorted({JOURNAL.shape(obj) for obj in objects})}


def _approved(item, decision):
    if not decision["warnings"]:
        return True  # fresh admission passed without any overridable warning
    granted = item["ref"].get("storage_approvals", {}).get(item["ref"]["handoff_phase"], {}).get(decision["role"], {})
    return (set(decision["warnings"]) <= set(granted.get("warnings", [])) and
            set(decision["shapes"]) <= set(granted.get("shapes", [])))


def step(item, checkpoint, helper_admission, restart_admission, *, inspecting=False, decisions=None, runtime_check=None):
    """One stage; a wait that outlives its deadline becomes a named hold.

    Inspection never holds on a deadline: it shows what a retry would do."""
    item.pop("_waited", None)
    try:
        result = _stage(item, checkpoint, helper_admission, restart_admission, inspecting=inspecting,
                        decisions=decisions, runtime_check=runtime_check)
    finally:
        waited = item.pop("_waited", None)
    if waited is None:
        item["ref"].pop("storage_wait", None)   # the move made progress
    elif not inspecting:
        late = HANDOFF.overdue(item, waited)
        if late:
            raise JOURNAL.Held(late)
    return result


def _stage(item, checkpoint, helper_admission, restart_admission, *, inspecting=False, decisions=None, runtime_check=None):
    check(item)
    ref, phase = item["ref"], item["ref"]["handoff_phase"]
    if ref.get("storage_hold") and not inspecting:
        raise JOURNAL.Held("The storage move is held. Review it before continuing.")
    if runtime_check is not None and phase not in ("done", "rolled-back"):
        runtime_check()
    def journal_factory(work, read, send, save):
        return JOURNAL.Journal(work, read, None if inspecting else send, None if inspecting else save,
                               preview=inspecting, before_write=runtime_check)
    def admit(role, objects, callback, value):
        result = callback(item, value)
        decision = _decision(role, objects, result)
        decision["phase"] = phase
        if decisions is not None:
            decisions.append(decision)
        if result.get("blocked") is not False:
            raise JOURNAL.Held("The current placement or storage limits block this step. Review the capacity before continuing.")
        if not inspecting and not _approved(item, decision):
            raise JOURNAL.Held("Review the current capacity warnings before continuing this storage move")
        return result
    helper = lambda obj: admit("helper", [obj], helper_admission, obj)
    restart = lambda proposals: admit("restart", [p["object"] for p in proposals], restart_admission, proposals)
    if phase == "seed":
        result = HANDOFF.copy_stage(item, checkpoint, helper, journal_factory=journal_factory, online=True)
        if ref.get("online_seed"):
            ref["handoff_phase"] = "stop"
            ref["awaiting_cutover"] = True
            checkpoint(item)
            return "running", 40, "Online copy ready. Review the write pause for final sync and cutover."
        return result
    if phase == "stop":
        if ref.get("awaiting_cutover"):
            return "running", 40, "Online copy ready. Review the write pause for final sync and cutover."
        if "online_seed" in ref and not any(w["step"].startswith("stop:") for w in ref.get("storage_writes", [])):
            reviewed = recovery_cutover_review(ref)
            if not reviewed["ok"] or reviewed["_fences"] != ref["review_fences"]:
                ref["awaiting_cutover"] = True
                checkpoint(item)
                return "running", 40, "The volume or its writers changed. Review the write pause again."
        elif not ref.get("storage_writes"):
            review = RC.plan(ref["namespace"], ref["claim"], ref["target"], capture=True)
            if not review["ok"] or review["_fences"] != ref.get("review_fences"):
                raise JOURNAL.Held("The volume or what uses it changed before stopping. Review the move again.")
        RC.journaled_stop(item, checkpoint, journal_factory=journal_factory)
        ref["handoff_phase"] = "copy"
        checkpoint(item)
        return "running", 5, "The apps' stop requests are confirmed. Waiting before copying."
    if phase == "copy":
        result = HANDOFF.copy_stage(item, checkpoint, helper, journal_factory=journal_factory)
        if ref.get("copy_verified"):
            ref["handoff_phase"] = "cutover"
            checkpoint(item)
        return result
    if phase == "cutover":
        result = HANDOFF.cutover_stage(item, checkpoint, restart, journal_factory=journal_factory)
        if ref.get("cutover_complete"):
            ref["handoff_phase"] = "restart"
            checkpoint(item)
        return result
    if phase == "restart":
        return HANDOFF.restart_stage(item, checkpoint, restart, journal_factory=journal_factory)
    if phase == "rollback":
        return HANDOFF.rollback_stage(item, checkpoint, restart, journal_factory=journal_factory)
    if phase == "rolled-back":
        return "cancelled", 100, "Move rolled back. The apps run on the original volume."
    return "succeeded", 100, "Storage move finished. The original copy is kept."


def resolve(item, checkpoint, helper_admission, restart_admission, *, runtime_check=None):
    """Failures become an explicit durable hold, not a retry or rollback."""
    try:
        with GUARD.dispatching(item):
            result = step(item, checkpoint, helper_admission, restart_admission, runtime_check=runtime_check)
        phase = item["ref"]["handoff_phase"]
        ui_phase = {"seed": "seed", "stop": "review" if item["ref"].get("awaiting_cutover") else "stop", "copy": "stop" if result[1] <= 8 else "verify" if item.get("copy", {}).get("verifying") else
                    "create" if not HANDOFF._receipt(item, "copy-job") else "copy",
                    "cutover": "swap", "restart": "start", "done": "done",
                    "rollback": "start", "rolled-back": "done"}[phase]
        RC._steps(item, ui_phase)
        if phase == "done":
            item["old_pv"] = item["ref"]["old_pv"]
        return result
    except Exception as error:
        message = LOG_VIEW.outside(error) if isinstance(error, JOURNAL.Held) else "Storage state could not be verified. Inspect retained resources before continuing."
        item["ref"].update(retain_resources=True, storage_hold=message)
        return "failed", item.get("progress", 0), message


def inspect(item, helper_admission, restart_admission, *, runtime_check=None):
    """Simulate until the next write or wait using the exact guarded stages."""
    check(item)
    work, decisions = copy.deepcopy(item), []
    before = JOURNAL.digest(work)
    result = {"next_write": None, "blockers": [], "decisions": decisions}
    try:
        # Advancing a phase without an API request is harmless in this copy.
        # Bound the walk so inspection can never spin on a waiting controller.
        for _ in PHASES:
            phase = work["ref"]["handoff_phase"]
            outcome = step(work, lambda _: None, helper_admission, restart_admission, inspecting=True,
                           decisions=decisions, runtime_check=runtime_check)
            result["message"] = outcome[2]
            if work["ref"]["handoff_phase"] == phase or outcome[0] in ("succeeded", "cancelled"):
                break
    except JOURNAL.NextWrite as proposed:
        result.update(next_write=proposed.plan, message="The next step is ready for review")
    except Exception as error:
        result["blockers"].append(str(error) if isinstance(error, JOURNAL.Held) else "The current storage state could not be confirmed. Check access to the cluster and the kept resources.")
    result["blocked"] = bool(result["blockers"])
    result["job_digest"] = before
    result["phase"] = work["ref"]["handoff_phase"]
    return result
