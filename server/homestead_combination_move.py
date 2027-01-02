"""One expiring approval for an exact ordered platform move. Each write belongs to a normal upgrade job."""
import hashlib
import json
import time
from contextlib import nullcontext

import homestead_components as COMPONENTS
import homestead_combination_paths as PATHS
import homestead_combinations as COMBINATIONS
import homestead_conditional as CONDITIONAL
import homestead_disk_host_lock as HOST_LOCK
import homestead_operations as OPS
import homestead_validated as POLICY
import homestead_validation_parts as PARTS
import homestead_move_kernel as KERNEL
import homestead_move_recovery as RECOVERY
import homestead_move_storage as STORAGE
import homestead_custom_move as CUSTOM
import homestead_automatic_updates as AUTO

KIND = "combination-move"
PREVIEW_SECONDS = 600
RUN_SECONDS = 4 * 3600
MAX_STEPS = 12
# After a step the cluster is often still settling: VMs migrating after a
# KubeVirt update, pods and Longhorn engines restarted by a k3s restart. A move
# waits this long for that before it pauses, and reads the cluster's health at
# most every SETTLE_RECHECK seconds meanwhile, not every jobs round.
SETTLE_SECONDS = 20 * 60
SETTLE_RECHECK = 15
# New handlers must declare whether their native workflow needs separate choices.
SUPPORTED = {"k3s", "rke2", "cdi", "kubevirt", "multus", "kube-vip", "macvtap"}


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _job(items, ident):
    match = next((item for item in items if item["id"] == ident and item["kind"] == KIND), None)
    if not match:
        raise ValueError("This move could not be found. Open a new review.")
    return match


def _public(item):
    ref = item["ref"]
    return {"operation": item["id"], "status": item["status"], "phase": ref["stage"], "message": OPS.plain_message(item["message"]),
            "step": ref["idx"], "total": len(ref["plan"]["steps"]), "child": ref.get("child"),
            "expires": ref.get("deadline", ref["plan"]["expires"])}


def _live(target_id):
    if POLICY.settings()["platform"] != "validated":
        raise ValueError("Choose Validated only before reviewing a managed move.")
    report = COMPONENTS.report(force=True, live=True)
    inventory = report.get("installed_combination", {})
    mixed = set(inventory.get("host_differences", {})) == {"kernel"}
    if not inventory.get("spec") and not mixed:
        raise ValueError(inventory.get("reason") or "Could not verify all installed versions.")
    doc = POLICY.combination_catalog()
    if not doc:
        raise ValueError("The signed catalogue is unavailable.")
    observed = inventory.get("spec")
    doc = CONDITIONAL.scoped(doc, target_id, COMBINATIONS.HA if mixed else observed["topology"])
    target = next((r for r in COMBINATIONS.rows(doc) if r["id"] == target_id), None)
    if not target:
        raise ValueError("The reviewed target is no longer in the signed catalogue.")
    if mixed or observed["host"]["kernel"] != target["host"]["kernel"]:
        if POLICY.settings() != POLICY.POLICIES["validated"]:
            raise ValueError("Choose Validated only for kernel and platform updates.")
        observed = KERNEL.inventory(COMPONENTS.kget, COMPONENTS.NETWORK_PARTS, doc)
    versions = {}
    for row in report["components"]:
        part = row.get("validation_part")
        if part and row["how"] in PARTS.MANAGED and target["parts"].get(part) != observed["parts"].get(part):
            releases, error = COMPONENTS.releases(part)
            if error:
                raise ValueError(f"Could not verify the published versions of {part}.")
            versions[part] = releases
    return observed, doc, versions


def _health(spec, baseline=None):
    import homestead_combination_health as HEALTH
    return HEALTH.observe(COMPONENTS.kget, spec["parts"], baseline=baseline, jobs=OPS.stored())


def _route(spec, doc, versions, target_id):
    kernels = []
    if "kernels" in spec:
        kernels, spec = KERNEL.project(doc, spec, target_id)
    result = PATHS.plan(doc, spec, versions, COMPONENTS.next_step, target_id=target_id)
    if result["status"] not in ("direct", "tested-steps", "needs-tests", "current"):
        raise ValueError(result["reason"])
    target = next(r for r in COMBINATIONS.rows(doc) if r["id"] == result["target_id"])
    return kernels + result["steps"], target


def _review(ref):
    plan = ref.get("plan")
    if not plan or ref.get("checksum") != _digest(plan):
        raise ValueError("The stored review changed. Open a new review.")
    return plan


def _check_live(ref, index, *, review_release=False):
    plan = _review(ref)
    report = None
    if "custom" in plan:
        if plan.get("strategy", "custom") != POLICY.strategy() and POLICY.settings() == POLICY.POLICIES["custom"]:
            raise ValueError("The upgrade strategy changed. Review the update again.")
        observed, remaining, target, report = CUSTOM.plan(plan["custom"], check_latest=(
            plan.get("strategy") == "latest" and not ref.get("approved")))
    else:
        observed, doc, versions = _live(plan["target_id"])
        if review_release and index and observed["homestead"] != plan["steps"][index - 1]["spec"]["homestead"]:
            # Only the isolated copy in a recovery review may be re-pinned.
            # The signed target, package, route and actual inventory still have to match below.
            RECOVERY.review_release(plan, observed["homestead"])
    expected = plan["steps"][index - 1]["spec"] if index else plan["source"]
    if observed != expected:
        if (index and "custom" not in plan and observed.get("homestead")
                and observed == {**expected, "homestead": observed["homestead"]}):
            raise RECOVERY.ReleaseChanged("Homestead updated during this upgrade. Review the remaining steps.")
        raise ValueError("The installed versions or host settings differ from the reviewed step. Review the cluster again.")
    if "custom" not in plan:
        remaining, target = _route(observed, doc, versions, plan["target_id"])
        if plan.get("automatic"):
            AUTO.eligible(plan, doc)
    if index == 0 and plan.get("first_host"):
        KERNEL.check_first(plan["first_host"])
        remaining = KERNEL.order_first(observed, remaining, plan["first_host"])
    if target != plan["target_pin"] or remaining != plan["steps"][index:]:
        raise ValueError("The destination or remaining steps changed. Open a new review.")
    check_health(plan, observed)
    return report


def check_health(plan, observed):
    _health(observed, plan["health"])
    if "disks" in plan:
        CONDITIONAL.headroom(COMPONENTS.kget, plan["disks"], topology=observed["topology"])


def _check_health(ref, index):
    """Only the cluster's health (and disk headroom) against the review, for the
    reviewed versions at this step: no inventory, catalogue or release lists."""
    plan = _review(ref)
    check_health(plan, plan["steps"][index - 1]["spec"] if index else plan["source"])


def _settled(ref, index):
    """_check_live(ref, index), giving a cluster still settling SETTLE_SECONDS from
    its first such result at this step boundary. Returns the message to show while
    it waits, or None once every check passes. A real change, or a cluster that
    has not settled in time, raises and pauses the move as before.

    One window per boundary: it starts at the first unsettled result after the
    step and is kept until the next step is dispatched, so a boundary waits at
    most SETTLE_SECONDS however often its result flips. While it waits only the
    health is read, every SETTLE_RECHECK seconds; the full check (inventory,
    signed catalogue, published releases) runs when the window starts and again
    once the health passes."""
    import homestead_combination_health as HEALTH
    now = time.time()
    window = ref.get("settling") if (ref.get("settling") or {}).get("idx") == index else None
    waiting = bool(window and window.get("message"))
    if waiting and now - window["checked"] < SETTLE_RECHECK:
        return window["message"]
    try:
        # A distribution restart can report its new version before apps and
        # storage return. Check readiness before trying to inventory that host.
        if waiting or (index and ref["plan"]["steps"][index - 1]["part"] in ("k3s", "rke2")):
            _check_health(ref, index)
        _check_live(ref, index)
    except HEALTH.NotSettled as error:
        since = window["since"] if window else now
        if now - since >= SETTLE_SECONDS:
            ref.pop("settling", None)
            raise ValueError(f"The cluster did not settle within {SETTLE_SECONDS // 60} minutes. {error}") from error
        message = f"{OPS.plain_message(str(error))} Checking every {SETTLE_RECHECK} seconds for up to {SETTLE_SECONDS // 60} minutes."
        ref["settling"] = {"idx": index, "since": since, "checked": now, "message": message}
        return message
    if window:
        window.update(message="", checked=now)  # passed; its start stays for this boundary's next check
    return None


def recheck_current(ref):
    """Cover a child's delayed upstream write with fresh inventory, evidence and workload health."""
    return _check_live(ref, ref["idx"])


def review_blocker(steps):
    if not 1 <= len(steps) <= MAX_STEPS:
        return "This move needs between one and twelve component changes."
    for step in steps:
        if step["part"] == "kernel":
            continue
        if step["part"] == "longhorn":
            return ("Review the Longhorn update separately in Settings > Updates. "
                    "Storage upgrades require their own backup and upgrade choices. "
                    "If the update is held, wait for a matching tested set.")
        if step["part"] not in SUPPORTED:
            return f"Review {PARTS.NAMES[step['part']]} separately in Settings > Updates before planning the remaining steps."
    return ""


def preview(body, *, automatic=None):
    target_id = body.get("target_id")
    custom = set(body) == {"custom"}
    if body == {"choices": True} or body == {"latest": True}:
        with POLICY.POLICY_LOCK:
            latest = POLICY.strategy() == "latest"
            if latest != ("latest" in body):
                raise ValueError("The upgrade strategy changed. Refresh Settings.")
            return CUSTOM.options(latest_only=latest)
    if not custom and (set(body) != {"target_id"} or not isinstance(target_id, str) or not target_id):
        raise ValueError("Choose the tested destination first.")
    with POLICY.POLICY_LOCK:
        if custom:
            strategy = POLICY.strategy()
            observed, steps, target, _ = CUSTOM.plan(body["custom"], check_latest=strategy == "latest")
            if not steps:
                raise ValueError("These versions are already installed.")
        else:
            POLICY.require_confirmed(automatic=bool(automatic))
            observed, doc, versions = _live(target_id)
            steps, target = _route(observed, doc, versions, target_id)
        if reason := review_blocker(steps):
            raise ValueError(reason)
        rolling = "kernels" in observed
        first = KERNEL.first_host(steps) if rolling else None
        steps = KERNEL.order_first(observed, steps, first)
        downtime, stopping = {}, {}
        blockers, remaining = KERNEL.preflight(steps, downtime=downtime, stopping=stopping) if rolling else ([], {})
        if any(step["part"] in PARTS.DISTRIBUTIONS for step in steps):
            try:
                COMPONENTS.review_controller()
            except ValueError as error:
                blockers.append({"node": "Kubernetes upgrade controller", "reason": str(error), "kind": "upgrade-controller"})
        try:
            evidence = _health(observed)
        except ValueError as error:
            if not rolling:
                raise
            blockers.append({"node": "Cluster", "reason": str(error)})
        disks = None
        if "blocked_volumes" in target or "tested_topology" in target:
            try:
                disks = CONDITIONAL.headroom(COMPONENTS.kget, topology=observed["topology"])
            except ValueError as error:
                blockers.append({"node": "Storage", "reason": str(error), "kind": "disk-space"})
        if blockers:
            # A blocked preview has no approval ID and cannot be submitted.
            return {"steps": steps, "blocked": blockers, "target_pin": target,
                    "downtime": downtime, "remaining": remaining, **({"will_stop": stopping} if stopping else {})}
        pin = {"source": observed, "steps": steps, "target_id": target["id"], "target_pin": target,
               "health": evidence, "untested": any(s["combination"] is None for s in steps), "run_seconds": RUN_SECONDS}
        if first:
            pin["first_host"] = first
            pin["run_seconds"] += first["wait"]
        if custom:
            pin["custom"] = body["custom"]
            pin["strategy"] = strategy
            pin["untested"] = pin["untested"] or bool(target.get("untested"))
        if remaining:
            pin["remaining"] = remaining
        if downtime:
            pin["downtime"] = downtime
        if stopping:
            # Apps marked to stop while their host restarts: said, and in the token.
            pin["will_stop"] = stopping
        if disks is not None:
            pin["disks"] = disks
        if rolling and "longhorn" in observed["parts"]:
            pin["storage_prep"] = STORAGE.review(steps)
        if automatic:
            AUTO.require_window("cluster", automatic)
            AUTO.eligible(pin, doc)
            import homestead_os_rollout as OS
            # Signed rolling tests cover the temporary host split. No blanket
            # consent to an untested platform step is recorded.
            pin.update(automatic=automatic, untested=False, monitor_seconds=OS._soak_s(OS.settings()))
            # Allow time between weekly windows, but retain a finite deadline.
            pin["run_seconds"] += 8 * AUTO.DAY * (len(steps) + 3)
        key = _digest(pin)
        now = int(time.time())
        with OPS.transaction() as txn:
            for item in txn.items:
                ref = item["ref"]
                if (item["kind"] == KIND and item["status"] not in OPS.TERMINAL and ref["stage"] == "review"
                        and ref["key"] == key and ref["plan"]["expires"] > now):
                    return {**_review(ref), "id": item["id"], "checksum": ref["checksum"]}
            plan = {**pin, "created": now, "expires": now + PREVIEW_SECONDS}
            ref = {"plan": plan, "key": key, "checksum": _digest(plan), "stage": "review", "idx": 0}
            title = "Conditional platform update" if "disks" in pin else "Move to a tested combination"
            if "rolling_run" in target or "tested_topology" in target:
                title = "Validated platform update"
            if rolling:
                title = "Move to a tested set"
            if custom:
                title = "Upgrade cluster"
            if automatic:
                title = "Automatic cluster update"
            job = OPS.start(KIND, title, {"kind": "Cluster", "name": "Platform"},
                            "/settings?tab=updates#settingsComponents", ref, "Waiting for approval of these exact steps.")
            return {**plan, "id": job["id"], "checksum": ref["checksum"]}


def start(body):
    if set(body) - {"id", "checksum", "confirm", "accept_untested", "accept_disk_risk", "accept_restarts",
                    "accept_one_remaining", "accept_destination", "accept_downtime", "preparation", "create_snapshot"}:
        raise ValueError("Start accepts only the stored review and its confirmations. Open a new review to change the plan.")
    with POLICY.POLICY_LOCK:
        current = _job(OPS.stored(), body.get("id"))
        ref = current["ref"]
        plan = _review(ref)
        if plan.get("automatic"):
            AUTO.require_window("cluster", plan["automatic"])
        if (body.get("checksum") != ref["checksum"] or body.get("confirm") is not True
                or (plan["untested"] and body.get("accept_untested") is not True)):
            raise ValueError("Confirm the exact move and explicitly accept every untested intermediate combination.")
        if "disks" in plan and body.get("accept_disk_risk") is not True:
            raise ValueError("Confirm that a restart with low disk space could leave volumes offline.")
        rolling = "kernels" in plan["source"]
        if plan["target_pin"].get("untested") and body.get("accept_destination") is not True:
            raise ValueError("Confirm that the final versions have not been tested together.")
        if rolling and body.get("accept_restarts") is not True:
            raise ValueError("Confirm the listed kernel changes and host restarts.")
        if plan.get("remaining") and body.get("accept_one_remaining") is not True:
            raise ValueError("Confirm the temporary loss of a second copy on the listed volumes.")
        if plan.get("downtime") and body.get("accept_downtime") is not True:
            raise ValueError("Confirm the listed downtime and temporary Longhorn policy for this upgrade.")
        mode = STORAGE.selection(plan, body)
        preparing = mode in ("check", "snapshot")
        if ref.get("approved"):
            if ref.get("preparation") != mode:
                raise ValueError("This upgrade has already started with another storage choice. Check Jobs.")
            return _public(current)
        if (current["status"] in OPS.TERMINAL or ref["stage"] != "review" or plan["expires"] <= time.time()
                or current.get("cancel_request")):
            raise ValueError("This review has ended. Open a new review.")
        if "custom" not in plan:
            POLICY.require_confirmed(automatic=bool(plan.get("automatic")))
        _check_live(ref, 0)
        if any(step["part"] in PARTS.DISTRIBUTIONS for step in plan["steps"]):
            COMPONENTS.review_controller()
        if rolling:
            KERNEL.check_restarts(plan, plan["steps"])
        if plan.get("downtime"):
            import homestead_restart_downtime as DOWNTIME
            DOWNTIME.require_permission(COMPONENTS.ksend)
        with OPS.transaction() as txn:
            item = _job(txn.items, current["id"])
            if item != current or time.time() >= plan["expires"]:
                raise ValueError("This review changed or expired. Open a new review.")
            POLICY.require_idle_platform(txn.items, OPS.TERMINAL)
            if (rolling or plan.get("automatic")) and any(j["kind"] in ("host-os", "os-rollout", "node-power") and j["status"] not in OPS.TERMINAL for j in txn.items):
                raise ValueError("Wait for the current host update or restart to finish.")
            item["ref"].update(approved=True, accept_untested=body.get("accept_untested") is True,
                               accept_restarts=rolling,
                               accept_destination=body.get("accept_destination") is True,
                               accept_one_remaining=body.get("accept_one_remaining") is True,
                               accept_downtime=bool(plan.get("downtime")) and body.get("accept_downtime") is True,
                               accept_disk_risk=body.get("accept_disk_risk") is True,
                               deadline=int(time.time()) + plan["run_seconds"] + (STORAGE.PREP.TIMEOUT if preparing else 0),
                               platform_part=KIND, stage="preparing" if preparing else "ready", preparation=mode)
            OPS._finish(item, "running", 0, "Checking health before preparing storage." if preparing else
                        "Approved. Checking health before the first step.")
            txn.save()
            return _public(item)


def _require_approval(item):
    """The same live consents and deadline guard both recovery and dispatch."""
    ref = item["ref"]
    plan = _review(ref)
    if (item["status"] != "running" or item.get("cancel_request") or ref.get("approved") is not True
            or ref.get("platform_part") != KIND or (plan["untested"] and ref.get("accept_untested") is not True)
            or ("disks" in plan and ref.get("accept_disk_risk") is not True)
            or ("kernels" in plan["source"] and ref.get("accept_restarts") is not True)
            or (plan.get("remaining") and ref.get("accept_one_remaining") is not True)
            or (plan.get("downtime") and ref.get("accept_downtime") is not True)
            or (plan["target_pin"].get("untested") and ref.get("accept_destination") is not True)
            or time.time() >= ref.get("deadline", 0) or not 0 <= ref["idx"] < len(plan["steps"])):
        raise ValueError("The move no longer authorizes this step.")
    return plan


def authorized_step(operation_id, *, pending_child_id=None):
    """For the private dispatcher while the policy lock is held. Never accept a step from an HTTP caller."""
    items = OPS.stored()
    item = _job(items, operation_id)
    ref = item["ref"]
    plan = _require_approval(item)
    children = _children(items, item)
    if pending_child_id:
        if (ref["stage"] not in ("dispatching", "waiting") or len(children) != 1 or children[0]["id"] != pending_child_id
                or (ref.get("child") and ref["child"] != pending_child_id)
                or children[0]["status"] not in ("queued", "running") or children[0].get("cancel_request")):
            raise ValueError("This child job no longer owns the reviewed step.")
    elif ref["stage"] != "dispatching" or children:
        raise ValueError("This step has already been claimed or has no saved dispatch intent.")
    if plan.get("automatic") and not pending_child_id:
        AUTO.require_window("cluster", plan["automatic"])
    return ref, plan["steps"][ref["idx"]]


def _children(items, item):
    step = item["ref"]["plan"]["steps"][item["ref"]["idx"]]
    kind = "os-rollout" if step["part"] == "kernel" else "platform-upgrade"
    return [j for j in items if j["kind"] == kind and j["ref"].get("move_id") == item["id"]
            and j["ref"].get("move_step") == item["ref"]["idx"]]


def resolve(item):
    import homestead_os_rollout as rollout
    ref = item["ref"]
    stage = ref["stage"]
    progress = item["progress"]
    # Always the OS update lock before the policy lock, never the other way round (a
    # rollout step that holds the policy lock takes no OS update lock).
    dispatch_host = stage == "ready" and ref["plan"]["steps"][ref["idx"]]["part"] == "kernel"
    # A paused job only checks expiry. Waiting on the policy lock held by a
    # recovery review could replace the pause reason with a timeout. The job
    # store still compares the original record before committing any expiry.
    # Any other stage is a job's own step: it waits, a person's request is bounded.
    policy_lock = nullcontext() if stage == "paused" else POLICY.POLICY_LOCK.waiting()
    with rollout._lock if dispatch_host else nullcontext(), policy_lock:
        if time.time() >= ref.get("deadline", ref["plan"]["expires"]):
            ref["stage"] = "expired"
            return "cancelled", progress, "The approval expired. Open a new review for remaining steps."
        if stage in ("review", "paused"):
            return item["status"], progress, item["message"]
        ref.pop("checking", None)
        try:
            plan = _review(ref)
            index = ref["idx"]
            if stage == "preparing":
                return STORAGE.advance(item)
            if stage == "observing":
                verdict, message = rollout.CANARY.watch(ref["observation"])
                if verdict == "wait":
                    return "running", progress, OPS.plain_message(message)
                if verdict != "go":
                    raise ValueError(message)
                ref["stage"] = "ready"
                return "running", progress, "First host checks passed. Checking the next host."
            if stage in ("waiting", "dispatching"):
                children = _children(OPS.stored(), item)
                if len(children) != 1 or (ref.get("child") and ref["child"] != children[0]["id"]):
                    raise ValueError("Cannot confirm which job started this step. Check Jobs before opening a new review.")
                child = children[0]
                ref.update(child=child["id"], stage="waiting")
                if child["status"] not in OPS.TERMINAL:
                    if child["ref"].get("health_wait"):
                        ref["checking"] = True
                        return "running", progress, OPS.plain_message(child["ref"]["health_wait"])
                    # Forward the public status only. Output stays in the step's
                    # own role-filtered log, never in the parent job history.
                    step = plan["steps"][index]
                    label = step.get("node") or PARTS.NAMES.get(step["part"], step["part"])
                    message = child.get("message") or f"Preparing the update for {label}."
                    return "running", progress, OPS.plain_message(message)
                if child["status"] != "succeeded":
                    raise ValueError(child.get("message") or "The component upgrade did not finish successfully. Check its job before continuing.")
                if plan["steps"][index]["part"] == "kernel":
                    try:
                        _check_live(ref, index + 1)
                    except RECOVERY.ReleaseChanged:
                        raise
                    except ValueError as error:
                        ref["checking"] = True
                        return "running", progress, f"Waiting for recovery after restart. {OPS.plain_message(str(error))}"
                elif waiting := _settled(ref, index + 1):
                    return "running", progress, waiting
                ref.pop("child", None)
                ref.update(idx=index + 1, stage="ready")
                if index == 0 and plan.get("first_host"):
                    first = plan["first_host"]
                    ref.update(stage="observing", observation={"name": first["name"], "wait": first["wait"],
                                                              "since": time.time()})
                    return "running", int(100 / len(plan["steps"])), f"Checking {first['name']} before updating other hosts."
                if ref["idx"] == len(plan["steps"]):
                    ref["stage"] = "complete"
                    if "custom" in plan:
                        return "succeeded", 100, "The selected versions are installed. Final health checks passed."
                    if "rolling_run" in plan["target_pin"] or "tested_topology" in plan["target_pin"]:
                        return "succeeded", 100, "Validated update complete. Health checks passed."
                    if "disks" in plan:
                        return "succeeded", 100, "Conditional update complete. Health checks passed. Keep free space on every disk."
                    return "succeeded", 100, "The cluster matches the tested destination. The final health checks passed."
                return "running", int(100 * ref["idx"] / len(plan["steps"])), "Step completed and health checks passed."
            if stage != "ready":
                raise ValueError("This move has no valid next step. Open a new review.")
            if plan.get("automatic") and not AUTO.open_now("cluster", plan["automatic"]):
                return "running", progress, AUTO.WAIT
            if waiting := _settled(ref, index):
                return "running", progress, waiting
            if plan["steps"][index]["part"] in ("longhorn", *PARTS.DISTRIBUTIONS) and (waiting := HOST_LOCK.running()):
                return "running", progress, waiting    # its upgrade would be refused, which pauses the move
            ref.pop("settling", None)
            ref["stage"] = "dispatching"
            OPS.checkpoint(item)
            try:
                if dispatch_host:
                    authorized_step(item["id"])
                    rollout.start("asked-hosts", only=[plan["steps"][index]["node"]], restart="when-needed",
                                  reviewed_policy="any" if "custom" in plan else "validated",
                                  move={"move_id": item["id"], "move_step": index})
                else:
                    COMPONENTS.dispatch_reviewed_step(item["id"])
            except Exception:
                if len(_children(OPS.stored(), item)) != 1:
                    raise
                # A durable child owns even a submission whose reply was lost.
            children = _children(OPS.stored(), item)
            if len(children) != 1:
                raise ValueError("The component job could not be confirmed. Check Jobs before opening a new review.")
            ref.update(stage="waiting", child=children[0]["id"])
            return "running", progress, f"Started the {plan['steps'][index]['part']} upgrade."
        except OPS.Superseded:
            raise
        except Exception as error:
            # Even a timeout is ambiguous after dispatch. Never repeat a write on recovery.
            ref["stage"] = "paused"
            if stage == "ready" and isinstance(error, COMPONENTS.ControllerOwnership) and not ref.get("child"):
                ref["controller_stop"] = True
                return "running", progress, RECOVERY.summary(item)
            if isinstance(error, RECOVERY.ReleaseChanged) and stage in ("waiting", "dispatching") and ref.get("child"):
                ref["release_stop"] = True
                return "running", progress, RECOVERY.summary(item)
            if stage == "observing" and RECOVERY.eligible(item):
                return "running", progress, RECOVERY.summary(item)
            return "running", progress, f"Move paused. {OPS.plain_message(str(error))} Cancel the remaining steps to start a new review."


def status(ident=None):
    items = OPS.stored()
    if ident:
        return _public(_job(items, ident))
    active = next((j for j in items if j["kind"] == KIND and j["status"] not in OPS.TERMINAL and j["ref"].get("approved")), None)
    return _public(active) if active else {"operation": None}


def cancel(ident):
    with POLICY.POLICY_LOCK, OPS.transaction() as txn:
        item = _job(txn.items, ident)
        if item["status"] not in OPS.TERMINAL:
            item["ref"]["stage"] = "cancelled"
            OPS._finish(item, "cancelled", item["progress"], "Remaining steps cancelled. Any submitted upgrade has its own job.")
            txn.save()
        return _public(item)


def cancel_plan(_item):
    return {"mode": "stop", "action": "Cancel remaining steps", "keeps": ["Any submitted upgrade continues under its own job."],
            "needs": "admin"}


def cancel_run(item, _options):
    item["ref"]["stage"] = "cancelled"
    return "Remaining steps cancelled. Any submitted upgrade has its own job."


def job_view(item, out):
    """Only share the progress needed by Jobs. Keep the approval and health baseline private."""
    ref = item["ref"]
    steps = ref.get("plan", {}).get("steps", [])
    out["move"] = {"phase": ref.get("stage"), "completed": ref.get("idx", 0), "child": ref.get("child"),
                   "steps": [{"name": f"Restart {s['node']}" if s["part"] == "kernel" else PARTS.NAMES.get(s["part"], s["part"]), "from": s["from"], "to": s["to"],
                              "tested": (bool(s["combination"]) or bool(ref["plan"].get("automatic")) and s["part"] == "kernel")
                              and not ("disks" in ref["plan"] and s is steps[-1])} for s in steps]}
    if RECOVERY.eligible(item):
        out["move"]["review_recovery"] = True
        if RECOVERY.controller_stop(item):
            out["move"]["controller_review"] = True
        if ref.get("release_stop"):
            out["move"]["release_review"] = True
        out["message"] = RECOVERY.summary(item)
    if RECOVERY.can_skip_wait(item):
        obs = ref["observation"]
        out["move"]["monitoring_until"] = obs["since"] + obs["wait"]
    if ref.get("checking") or (ref.get("settling") or {}).get("message"):
        out["move"]["checking"] = True
    if ref.get("preparation"):
        out["move"]["preparation"] = "done" if ref.get("prepared") else ref["preparation"]
    if item["status"] == "succeeded" and ref.get("temporary"):
        out["move"]["cleanup"] = {"hosts": ref["plan"]["storage_prep"]["hosts"], "names": ref["temporary"]}
    if "disks" in ref.get("plan", {}):
        out["move"]["conditional"] = True
        if ref["plan"]["target_pin"].get("rolling_run") or ref["plan"]["target_pin"].get("tested_topology"):
            out["move"]["validated_with_warning"] = True
            if steps[-1]["part"] != "kernel":
                out["move"]["steps"][-1]["tested"] = True
    if "custom" in ref.get("plan", {}):
        out["move"]["custom"] = True


def register(ops):
    ops.VIEWS[KIND] = job_view
    ops.RESOLVERS[KIND] = resolve
    ops.CANCELLERS[KIND] = (cancel_plan, cancel_run)
    ops.OUTSIDE_LOCK.add(KIND)


ROUTES = {
    ("POST", "/api/cluster/components/move/recovery"): ("admin", lambda request: RECOVERY.review(request.body)),
    ("POST", "/api/cluster/components/move/resume"): ("admin", lambda request: RECOVERY.resume(request.body)),
    ("POST", "/api/cluster/components/move/skip-wait/review"): ("admin", lambda request: RECOVERY.review(request.body, skip_wait=True)),
    ("POST", "/api/cluster/components/move/skip-wait"): ("admin", lambda request: RECOVERY.resume(request.body, skip_wait=True)),
    ("POST", "/api/cluster/components/move/preview"): ("admin", lambda request: preview(request.body)),
    ("POST", "/api/cluster/components/move/start"): ("admin", lambda request: start(request.body)),
    ("POST", "/api/cluster/components/move/cancel"): ("admin", lambda request: cancel(request.body.get("id"))),
    ("GET", "/api/cluster/components/move/status"): ("viewer", lambda request: status((request.query.get("id") or [None])[0])),
}
