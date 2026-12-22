"""
Node actions: the etcd quorum report, the checks before cordoning, draining,
rebooting or shutting down a host, and the actions themselves.

Split by feature from homestead_lifecycle (#623), moved unchanged. Names that
server.py binds there are read through it (L.name), so a replacement there
still applies; read and replace the names defined here, here.
"""
import time
import urllib.error
import homestead_cordon as CORDON
import homestead_names as NAMES
import homestead_self as SELF
import homestead_maintenance as MAINTENANCE
import homestead_drain_blockers as BLOCKERS


# --------------------------------------------------------------- node guards
def quorum_report():
    """How many etcd members we have, and whether we can afford to lose one."""
    nodes = L.kget("/api/v1/nodes").get("items", [])
    etcd, ready_etcd = [], []
    for n in nodes:
        labels = n["metadata"].get("labels", {})
        if "node-role.kubernetes.io/etcd" not in labels:
            continue
        name = n["metadata"]["name"]
        etcd.append(name)
        conds = {c["type"]: c["status"] for c in n["status"].get("conditions", [])}
        if conds.get("Ready") == "True":
            ready_etcd.append(name)
    total = len(etcd)
    need = total // 2 + 1
    return {"members": etcd, "ready": ready_etcd, "total": total,
            "quorum_needs": need, "can_lose": max(0, len(ready_etcd) - need)}


def node_action_check(node, action):
    """Refuse anything that would break etcd quorum. Returns (ok, reason, report)."""
    rep = quorum_report()
    is_etcd = node in rep["members"]
    if action in ("cordon", "uncordon"):
        return True, "", rep
    if not is_etcd:
        return True, "", rep
    if rep["can_lose"] < 1:
        return (False,
                f"Refusing: {len(rep['ready'])} of {rep['total']} etcd members are ready and "
                f"quorum needs {rep['quorum_needs']}. Taking {node} down would lose the cluster.",
                rep)
    return True, "", rep


def set_cordon(node, unschedulable, take_over=False):
    # Cordoning or uncordoning here makes the cordon this caller's: a cluster
    # upgrade's mark on it goes in the same patch, so the upgrade's end never
    # undoes it (homestead_components.CORDON_MARK). take_over, a person's
    # Cordon or Uncordon on the Hosts page only: every Homestead job's cordon
    # mark goes too (homestead_cordon), so the page never shows the person's
    # cordon as a job's. A job never takes over: another job's mark stays, and
    # that job still gives the host back at its end. A person's Cordon also
    # records when (CORDON.PERSON_CORDON): a host already cordoned keeps its
    # taint's time, so without it the upgrade would mark it again; any
    # uncordon here removes the record.
    marks = (CORDON.MARK, *CORDON.OLD_MARKS) if take_over else (NAMES.key("upgrade-cordon"),)
    annotations = {key: None for key in marks}
    if not unschedulable or take_over:
        annotations[CORDON.PERSON_CORDON] = (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                                             if unschedulable else None)
    L.ksend("PATCH", f"/api/v1/nodes/{node}",
          {"metadata": {"annotations": annotations},
           "spec": {"unschedulable": bool(unschedulable)}},
          ctype="application/merge-patch+json")
    L._bust("nodes", "ov", "node:", "impact:")
    return {"ok": True, "node": node, "cordoned": bool(unschedulable)}


LONGHORN_DRAIN_WAIT = 300   # seconds a drain waits on Longhorn's instance managers alone
# An instance-manager can also be held by Longhorn's node drain policy (such
# as its last volume copy), which no list Homestead reads shows.
POLICY_MAY_HOLD = "Longhorn's node drain policy may also hold the instance-manager. "


def drain(node, grace=30, include_system=False, reviewed_pods=None, wait=False, progress=None, resumed=False):
    """Evict workload pods off a node. DaemonSets and mirror pods are skipped
    because the scheduler will simply recreate them on the same node."""
    pods = MAINTENANCE.items(L.kget, "/api/v1/pods")
    if reviewed_pods is not None:
        here = [p for p in pods if (p.get("spec") or {}).get("nodeName") == node]
        now = [tuple(row) for row in MAINTENANCE.pod_snapshot(here)]
        reviewed = [tuple(row) for row in reviewed_pods]
        # A resumed drain finds some reviewed pods already gone; none may be new.
        changed = not set(now) <= set(reviewed) if resumed else now != reviewed
        if changed or any(not row[2] for row in reviewed):
            raise ValueError("The host's pods changed after the review, so nothing was sent. Review the host again.")
    evicted, skipped, targets = [], [], {}
    for p in pods:
        if p["spec"].get("nodeName") != node:
            continue
        ns, name = p["metadata"]["namespace"], p["metadata"]["name"]
        if p.get("status", {}).get("phase") in ("Succeeded", "Failed"):
            continue
        owners = p["metadata"].get("ownerReferences") or []
        if any(o.get("kind") == "DaemonSet" and o.get("controller") is True for o in owners):
            skipped.append(f"{ns}/{name} (daemonset)")
            continue
        if p["metadata"].get("annotations", {}).get("kubernetes.io/config.mirror"):
            skipped.append(f"{ns}/{name} (static)")
            continue
        if ns in L.SYS_NS and not include_system:
            skipped.append(f"{ns}/{name} (system)")
            continue
        targets[f"{ns}/{name}"] = p
    # Evict consumers first so Longhorn can detach their engines and release
    # its instance-manager budget. Never delete pods or edit that budget.
    targets = dict(sorted(targets.items(), key=lambda row: (MAINTENANCE.longhorn_instance_manager(row[1]), row[0])))
    frozen = MAINTENANCE.pod_snapshot([p for p in pods if (p.get("spec") or {}).get("nodeName") == node])
    started = time.monotonic()
    budgets = {}        # identity: [first refused at, refusal] of a budget whose copies are starting
    stale_since = None  # since when only engines that run elsewhere hold the instance-manager
    state = engines_read = cleans_itself = None     # what holds it, when that was read, Longhorn's own clean-up
    cleanup_read = False    # cleans_itself: Longhorn's grace period when it removes orphans itself, else None
    throttled = {}      # identity: when to ask again, after the API server's own 429
    now = started       # the clock as last read: once a round, after the evictions
    while targets:
        retrying = []
        for identity, p in targets.items():
            if identity in evicted or (p.get("metadata") or {}).get("deletionTimestamp"):
                continue
            if throttled.get(identity, 0) > now:
                continue    # its Retry-After has not passed; the drain's deadline still applies
            ns, name = p["metadata"]["namespace"], p["metadata"]["name"]
            throttled.pop(identity, None)   # throttled only while its latest answer is the API server's own 429
            try:
                L.ksend("POST", f"/api/v1/namespaces/{ns}/pods/{name}/eviction",
                      {"apiVersion": "policy/v1", "kind": "Eviction",
                       "metadata": {"name": name, "namespace": ns},
                       "deleteOptions": {"gracePeriodSeconds": int(grace),
                                         **({"preconditions": {"uid": p["metadata"]["uid"]}} if p["metadata"].get("uid") else {})}})
                evicted.append(identity)
            except urllib.error.HTTPError as e:
                if wait and e.code == 429 and MAINTENANCE.longhorn_instance_manager(p):
                    retrying.append(identity)
                elif wait and e.code == 429:
                    # A budget whose copies are not yet healthy, or whose
                    # status is behind an eviction just made, lets go once
                    # it catches up: waited on. One with nothing pending
                    # never will: refused now, naming it.
                    why = BLOCKERS.refusal(e, p, read=L.kget)
                    if why["passing"]:
                        retrying.append(identity)
                        budgets[identity] = [budgets.get(identity, [None])[0], why]
                    elif why.get("plain"):
                        # The API server's own 429: tried again after its
                        # Retry-After, within the drain's two minutes.
                        throttled[identity] = now + why.get("retry_after", 0)
                    else:
                        skipped.append(f"{identity} (HTTP 429: {why['why']})")
                elif wait and e.code == 404:
                    # It may have left between LIST and POST. The next complete
                    # inventory must confirm that before power can be sent.
                    evicted.append(identity)
                else:
                    skipped.append(f"{identity} (HTTP {e.code})")
        if not wait or any("(HTTP " in item for item in skipped):
            break
        live = [p for p in MAINTENANCE.items(L.kget, "/api/v1/pods")
                if (p.get("spec") or {}).get("nodeName") == node]
        changed = [row for row in MAINTENANCE.pod_snapshot([p for p in live if not MAINTENANCE.own_host_command(p)])
                   if row not in frozen]
        if changed:
            # Which: a pod that arrived, or one whose spec or labels changed -
            # by name, so the next look starts from it rather than a guess.
            before = {(row[0], row[1]) for row in frozen}
            which = ", ".join(f"{ns}/{name} {'changed' if (ns, name) in before else 'arrived'}"
                              for ns, name, *_ in changed[:4])
            raise ValueError(f"The host stays cordoned. Pods changed during the drain ({which}). "
                             "Nothing was sent. Review the host again.")
        remaining = {p["metadata"]["namespace"] + "/" + p["metadata"]["name"]: p for p in live
                     if MAINTENANCE.drainable(p)}
        targets = {name: remaining[name] for name in targets if name in remaining}
        if not targets:
            break
        waiting = [name for name in retrying if name in targets]
        held = [name for name in waiting if name in budgets]
        storage = [name for name in waiting if name not in budgets]
        for name in list(budgets):
            if name not in held:
                del budgets[name]
        now = time.monotonic()
        if storage:
            # The instance-manager's budget is 0 while it runs engines, and
            # it is refused a moment after its consumers leave: engines it
            # lists that still run here are progress. Once only engines that
            # run elsewhere (or their orphan records) hold it, nothing more
            # will let go, and the drain says what does - unless Longhorn
            # removes those orphan records itself (its auto-deletion setting).
            # Longhorn is read every ENGINES_EVERY seconds, not every round.
            if engines_read is None or now >= engines_read + BLOCKERS.ENGINES_EVERY:
                state, engines_read = BLOCKERS.engines_here(node, read=L.kget), now
                if not cleanup_read:
                    cleans_itself, cleanup_read = BLOCKERS.removes_instance_orphans(read=L.kget), True
            stale = state is not None and not state[0] and state[1] and cleans_itself is None
            stale_since = (stale_since if stale_since is not None else now) if stale else None
            if stale and now >= stale_since + BLOCKERS.STALE_GRACE:
                raise ValueError(f"The host stays cordoned. Longhorn still prevents eviction: {', '.join(sorted(storage)[:6])}, "
                                 f"and only engines that no longer run on {node} keep it. "
                                 f"Nothing was sent. {POLICY_MAY_HOLD}{BLOCKERS.say(node, state[1])[:1].upper()}{BLOCKERS.say(node, state[1])[1:]}")
        for name in held:
            budgets[name][0] = now if budgets[name][0] is None else budgets[name][0]
        # Each has its own deadline, and the first one passed ends the
        # drain. Longhorn lets its instance managers go once their engines
        # have moved off; V2 engines take longer than V1, so when nothing
        # but those is left, waiting longer is safe - it never forces
        # anything. A budget whose copies are starting is waited on from its
        # first refusal. Anything else that has not left has two minutes.
        # Longhorn's own clean-up of orphan records starts after its grace
        # period: waited for on top of the instance-manager's own time.
        others = [name for name in targets if name not in waiting and name not in throttled]
        slowed = [name for name in targets if name not in waiting and name in throttled]
        deadlines = ([(started + 120, 120, "Pods have not left the host", others)] if others else []) + \
            ([(started + 120, 120, BLOCKERS.THROTTLED[:1].upper() + BLOCKERS.THROTTLED[1:], slowed)] if slowed else []) + \
            ([(started + LONGHORN_DRAIN_WAIT + (cleans_itself or 0), LONGHORN_DRAIN_WAIT + (cleans_itself or 0),
               "Longhorn still prevents eviction", storage)] if storage else []) + \
            [(budgets[name][0] + BLOCKERS.BUDGET_WAIT, BLOCKERS.BUDGET_WAIT,
              "It was still waiting for " + budgets[name][1]["why"], [name]) for name in sorted(held)]
        deadline, limit, reason, late = min(deadlines, key=lambda row: row[0])
        names = ", ".join(sorted(late)[:6])
        if now >= deadline:
            stall = BLOCKERS.stall_reason(node, read=L.kget) or BLOCKERS.GENERAL_ADVICE
            also = POLICY_MAY_HOLD if late == storage else ""
            raise ValueError(f"The host stays cordoned. The drain timed out after {limit // 60} minutes. {reason}: {names}. "
                             f"Nothing was sent. {also}{stall[:1].upper()}{stall[1:]}")
        if progress:
            if held:
                said = "Waiting for " + "; ".join(budgets[name][1]["why"] for name in sorted(held)[:3]) + ": "
                names = ", ".join(sorted(held)[:6])
            elif storage:
                said = "Waiting for Longhorn to allow storage pod eviction: "
            else:
                said = "Waiting for drained pods to leave: "
            progress("draining", 10, said + names + ". Nothing has been sent to the host yet")
        time.sleep(2)
    L._bust("wl", "ov", "nodes", "flow", "impact:")
    return {"ok": True, "node": node, "evicted": evicted, "skipped": skipped}


def node_power(node, action, drain_first=True, before_send=None, reviewed_pods=None, progress=None, force=False, planned_outage=False,
               resumed=False, hold=None, send=None):
    """Reboot or shut down a host.

    Kubernetes cannot do this. We schedule a one-shot privileged pod pinned to
    the node that enters the host's namespaces and asks systemd. The pod is the
    only way in without SSH credentials.
    """
    if not L.NODE_POWER_ENABLED:
        raise PermissionError(
            "Host power control is disabled. It needs a privileged helper pod that enters the "
            "host namespaces. This installation has disabled it. Set ENABLE_NODE_POWER=true on the Homestead "
            "Deployment to turn it on. Cordon and drain work regardless.")
    if action not in ("reboot", "poweroff"):
        raise ValueError("action must be reboot or poweroff")
    if before_send is None or (not force and not planned_outage and (reviewed_pods is None or not drain_first)):
        raise ValueError("Nothing was sent. A reviewed drain and a new check are needed first.")
    report = progress or (lambda *args, **kwargs: None)
    steps = []
    if planned_outage:
        if force:
            raise ValueError("A planned outage cannot also be a forced action")
        report("verifying", 15, "Rechecking the planned single-host cluster outage")
        # The callback requires a fresh matching one-host inventory and review
        # token. Eviction would remove Homestead before it could send power.
        rep = quorum_report()
        before_send()
        if hold and hold():
            steps.append("stopped the apps and VMs that wait for the host")
        steps.append("planned whole-cluster outage: no cordon or drain")
        # send: the caller's own last step - on a single host, a helper that
        # waits for Homestead to stop before it powers the host.
        return (send or _send_power)(node, action, steps, rep, report)
    if force:
        # Overridden by an admin: no cordon or drain - which on a one-node
        # cluster would evict Homestead before it could send anything, and
        # leave the host cordoned after it came back. The host's own systemd
        # still stops everything in order.
        rep = quorum_report()
        report("verifying", 15, "Forced: checking the host has not changed since the review")
        before_send()
        steps.append("forced: no cordon or drain")
        return _send_power(node, action, steps, rep, report)
    rep = _prepare_host(node, action, drain_first, reviewed_pods, report, hold, resumed, steps)
    before_send()
    return _send_power(node, action, steps, rep, report)


def node_maintain(node, before_open, reviewed_pods, progress, planned_outage=False, resumed=False, hold=None):
    """Prepare a host for maintenance a person declared: as for power, without
    sending any, so it needs no power control. Cordon and drain work regardless.
    On a cluster's only host there is nothing to move it to: it just rechecks."""
    steps = []
    if planned_outage:
        progress("verifying", 15, "Rechecking the planned single-host cluster outage")
        before_open()
        steps.append("planned whole-cluster outage: no cordon or drain, nothing stopped")
        return {"steps": steps}
    _prepare_host(node, "maintenance", True, reviewed_pods, progress, hold, resumed, steps)
    before_open()
    return {"steps": steps}


def _prepare_host(node, action, drain_first, reviewed_pods, report, hold, resumed, steps):
    """Cordon, stop what waits for the host and drain it, then check quorum
    again. Returns that last check's report; steps gets what was done."""
    ok, why, rep = node_action_check(node, action)
    if not ok:
        raise PermissionError(why)

    report("cordoning", 5, "Cordoning the host. Nothing has been sent to the host yet")
    set_cordon(node, True)
    steps.append("cordoned")
    held = bool(hold and hold())
    if held:
        steps.append("stopped what waits for the host and moved its VMs")
    if drain_first:
        report("draining", 10, "Evicting app and system pods within their disruption budgets. Nothing has been sent to the host yet")
        # What was stopped or moved has gone from the reviewed pods; nothing may be new.
        d = drain(node, include_system=True, reviewed_pods=reviewed_pods, wait=True, progress=report, resumed=resumed or held)
        steps.append(f"drained {len(d['evicted'])} pod{'' if len(d['evicted']) == 1 else 's'}")
        refused = [item for item in d["skipped"] if "(HTTP " in item]
        if refused:
            raise ValueError("The host stays cordoned. The drain was refused for " + ", ".join(refused[:6]) +
                             ". Nothing was sent. Resolve the pod or disruption budget before trying again.")

    # A long drain can outlive the reviewed quorum, VM and replica state.
    report("verifying", 15, "Drain finished. Checking quorum, VMs, pods and volume copies again before the restart or shutdown")
    ok, why, rep = node_action_check(node, action)
    if not ok:
        raise PermissionError("The host stays cordoned, and nothing was sent: " + why)
    return rep


def _send_power(node, action, steps, rep, report):
    cmd = "systemctl reboot" if action == "reboot" else "systemctl poweroff"
    pod_name = f"homestead-{action}-{node.split('.')[0][-12:]}-{int(time.time()) % 100000}"
    # Where Homestead itself runs, as the hand-off helper (homestead_power_jobs):
    # an install need not have a namespace called lab.
    ns = SELF.NS
    body = {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": pod_name, "namespace": ns,
                     "labels": NAMES.labels("node-power")},
        "spec": {
            "nodeName": node, "hostPID": True, "hostIPC": True, "hostNetwork": True,
            "restartPolicy": "Never", "terminationGracePeriodSeconds": 1,
            # The command runs on the host itself; the pod needs no API access.
            "automountServiceAccountToken": False,
            "tolerations": [{"operator": "Exists"}],
            "containers": [{
                "name": "power",
                "image": NAMES.HELPER_IMAGE,
                "command": ["nsenter", "-t", "1", "-m", "-u", "-i", "-n", "-p", "--",
                            "sh", "-c", f"sleep 3; {cmd}"],
                "securityContext": {"privileged": True, "runAsUser": 0},
            }],
        },
    }
    # Persist the helper identity BEFORE submitting. A restart observes it;
    # it never guesses whether POST succeeded and sends a second command.
    report("sending", 20, "Starting the power helper. Its outcome is watched.",
           helper_pod=pod_name, helper_namespace=ns, started_epoch=time.time())
    receipt = L.ksend("POST", f"/api/v1/namespaces/{ns}/pods", body)
    meta = (receipt or {}).get("metadata") or {}
    if not meta.get("uid") or meta.get("name") != pod_name or meta.get("namespace") != ns:
        raise ValueError("Starting the power helper was not confirmed. Check the recorded helper before trying again.")
    report("observing", 20, "Power helper started. Waiting for the host to restart or shut down.", helper_uid=meta["uid"])
    steps.append(f"scheduled {action} helper ({pod_name})")
    L._bust()
    return {"ok": True, "node": node, "action": action, "steps": steps,
            "helper_pod": pod_name, "quorum": rep}


# homestead_lifecycle holds the bound state and imports this module, so it is imported last.
import homestead_lifecycle as L  # noqa: E402
