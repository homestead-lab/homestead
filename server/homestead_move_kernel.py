"""Kernel steps for one reviewed move. Never publish an exception as a general kernel offer."""
import re

import homestead_combinations as C
import homestead_conditional as GUARDED
import homestead_live_combination as LIVE
import homestead_validated as POLICY


def inventory(read, network_parts, document, *, restarting=None):
    hosts = {}
    platform = LIVE.current(read, network_parts, LIVE.host_reader(True, document, restarting=restarting),
                            kernel_hosts=hosts)
    if (platform["topology"] != C.HA or len(hosts) != 3 or platform["host"]["os"] != "ubuntu"
            or not all(C.valid_kernel_package_version(v) for _, v in hosts.values())):
        raise ValueError("A rolling kernel move needs three Ubuntu servers with verified kernel packages.")
    return {**platform, "kernel_package_version": "", "kernels": {k: list(v) for k, v in hosts.items()}}


def _number(kernel):
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)-(\d+)-generic", kernel)
    if not match:
        raise ValueError("A rolling move requires Ubuntu generic kernels.")
    return tuple(map(int, match.groups()))


def project(document, observed, target_id, *, custom=None):
    """Pin each host and its exact package. A mixed state carries no uniform kernel identity."""
    target = custom or next((row for row in C.rows(document) if row["id"] == target_id), None)
    if custom and (POLICY.settings() != POLICY.POLICIES["custom"] or not custom.get("untested")
                   or target_id != "custom-" + C.observed_identity(custom) or custom["id"] != target_id):
        raise ValueError("The custom kernel selection has changed. Review it again.")
    if not target:
        raise ValueError("The tested destination is no longer available.")
    kernel = target["host"]["kernel"]
    version = target.get("kernel_package_version")
    host = {**observed["host"], "kernel": kernel}
    uniform = {**observed, "host": host, "kernel_package_version": version}
    hosts = uniform.pop("kernels")
    if (observed["topology"] != C.HA or len(hosts) != 3 or host["os"] != "ubuntu"
            or not C.valid_kernel_package_version(version) or not C.available(document, uniform)
            or not C.matches_installed(document, target, {**uniform, "parts": target["parts"]})
            or target["parts"].keys() != observed["parts"].keys()
            or ("blocked_volumes" in target and not target.get("rolling_run"))):
        raise ValueError("Choose a tested three-host set that matches the host settings.")
    for row in C.rows(document) + list(GUARDED.guarded_steps(document, C.HA)):
        if (row.get("withdrawn") or "blocked_volumes" in row and row["id"] != target_id):
            if any(C.matches_installed(document, {**row, "withdrawn": False}, spec)
                   for spec in (uniform, {**uniform, "parts": target["parts"]})):
                raise ValueError("A required combination was withdrawn or needs a separate storage review.")
    steps = []
    # Finish the newest kernel group first. Replanning after any restart preserves the remaining order.
    order = sorted(sorted(hosts), key=lambda name: _number(hosts[name][0]), reverse=True)
    for name in order:
        old, revision = hosts[name]
        if [old, revision] == [kernel, version]:
            continue
        if (not C.valid_kernel_package_version(revision) or _number(old) >= _number(kernel)
                or not C.available_host(document, {**host, "kernel": old})):
            raise ValueError(f"Cannot safely move {name} from its current kernel package to {kernel}.")
        hosts = {**hosts, name: [kernel, version]}
        complete = all(pair == [kernel, version] for pair in hosts.values())
        after = uniform if complete else {**observed, "kernels": hosts}
        steps.append({"part": "kernel", "node": name, "from": old, "from_version": revision,
                      "to": kernel, "version": version, "spec": after, "combination": None})
    if not steps:
        raise ValueError("Host versions changed. Review the update again.")
    return steps, uniform


def first_host(steps):
    """A move uses single-host jobs. Choose and observe the first host at the parent level."""
    import homestead_os_rollout as rollout
    names = [s["node"] for s in steps if s["part"] == "kernel"]
    if len(names) < 2:
        return None
    config = rollout.settings()
    first = rollout._first_host(names, rollout.own_node(), config["canary"], rollout._nodes())
    if not first["name"]:
        raise ValueError("Cannot choose a first host. Check host health before starting.")
    return {"name": first["name"], "requested": first["chosen"], "fallback": first["fallback"],
            "wait": rollout._soak_s(config)}


def order_first(observed, steps, first):
    """Rebuild every intermediate host inventory in the exact reviewed order."""
    if not first:
        return steps
    name = first["name"]
    selected = next((s for s in steps if s.get("node") == name), None)
    if not selected:
        raise ValueError("The first host changed. Review the upgrade again.")
    hosts = dict(observed["kernels"])
    uniform = next(s["spec"] for s in reversed(steps) if s["part"] == "kernel")
    ordered = []
    for step in [selected, *(s for s in steps if s is not selected)]:
        if step["part"] == "kernel":
            hosts = {**hosts, step["node"]: [step["to"], step["version"]]}
            if len({tuple(v) for v in hosts.values()}) > 1:
                step = {**step, "spec": {**observed, "kernels": hosts}}
            else:
                step = {**step, "spec": uniform}
        ordered.append(step)
    return ordered


def check_first_settings(first):
    """The approved host preference and wait still apply after its restart."""
    import homestead_os_rollout as rollout
    settings = rollout.settings()
    if rollout._soak_s(settings) != first["wait"]:
        raise ValueError("The first host observation period changed. Review the upgrade again.")
    if settings["canary"] != first["requested"]:
        raise ValueError("The first host setting changed. Review the upgrade again.")


def check_first(first):
    """Avoid restarting the host running the leader first."""
    if not first:
        return
    import homestead_os_rollout as rollout
    check_first_settings(first)
    if first["name"] == rollout.own_node():
        raise ValueError(f"Homestead now coordinates updates from {first['name']}. "
                         "Review the upgrade again to choose a different first host.")


def preflight(steps, *, downtime=None, stopping=None):
    """What would stop each kernel step's restart, and the one-copy volumes it
    may leave. stopping, when given, gets each host's apps marked to stop while
    it restarts (homestead_host_restart): {host: {"names", "text"}}, which the
    move's review says and its token covers. They are never a reason here."""
    import homestead_host_restart as HOST_RESTART
    import homestead_os_rollout as rollout
    blocked = []
    remaining = {}
    for step in steps:
        if step["part"] != "kernel":
            continue
        name = step["node"]
        why, _, reasons = rollout.restart_check(name, False)
        names = [n for r in reasons if r.get("kind") == "will-stop" for n in r.get("names") or []]
        if names and stopping is not None:
            stopping[name] = {"names": names, "text": HOST_RESTART.said(names)}
        reasons = [r for r in reasons if r.get("kind") != "will-stop"]
        if why and reasons and all(
                (r.get("kind") == "one-copy-left" and r.get("remaining"))
                or (downtime is not None and r.get("kind") == "not-ready" and r.get("downtime")
                    and r.get("storage", {}).get("name")) for r in reasons):
            for reason in reasons:
                if reason["kind"] == "one-copy-left":
                    remaining[name] = reason["remaining"]
                else:
                    downtime.setdefault(name, {})[reason["storage"]["name"]] = reason["downtime"]
        elif why:
            entry = {"node": name, "reason": str(why)[:600]}
            if reasons:
                entry["checks"] = reasons
            blocked.append(entry)
    return blocked, remaining


def check_restarts(plan, steps):
    downtime, stopping = {}, {}
    blocked, remaining = preflight(steps, downtime=downtime, stopping=stopping)
    if blocked:
        raise ValueError(blocked[0]["reason"])
    if any(plan.get("will_stop", {}).get(step["node"]) != stopping.get(step["node"])
           for step in steps if step["part"] == "kernel"):
        raise ValueError("The apps that stop while a host restarts changed. Review the move again.")
    if any(plan.get("downtime", {}).get(step["node"]) != downtime.get(step["node"])
           for step in steps if step["part"] == "kernel"):
        raise ValueError("The disks or apps affected by downtime changed. Review the move again.")
    if any(plan.get("remaining", {}).get(name) != volumes for name, volumes in remaining.items()):
        raise ValueError("The volumes affected by a restart changed. Review the move again.")


def authorize(rollout, name, *, restarting=False):
    """Recheck the stored parent, exact child and live cluster before each host write."""
    import homestead_combination_move as move
    import homestead_components as components
    import homestead_operations as ops
    link = rollout["move"]
    children = [job for job in ops.stored() if job["kind"] == "os-rollout"
                and job["ref"].get("rollout") == rollout["id"] and job["ref"].get("move_id") == link["move_id"]]
    if len(children) != 1:
        raise ValueError("The reviewed host job or update policy changed.")
    child = children[0]["id"]
    ref, step = move.authorized_step(link["move_id"], pending_child_id=child)
    plan = ref["plan"]
    if plan.get("automatic") and not restarting:
        move.AUTO.require_window("cluster", plan["automatic"])
    policy = POLICY.POLICIES["custom" if "custom" in plan else "validated"]
    if POLICY.settings() != policy or rollout.get("kernel_policy") != policy["host"]:
        raise ValueError("The update policy changed. Review the move again.")
    if "custom" in plan and plan.get("strategy", "custom") != POLICY.strategy():
        raise ValueError("The upgrade strategy changed. Review the update again.")
    if (step["part"] != "kernel" or step["node"] != name or ref["idx"] != link["move_step"]
            or rollout["nodes"] != [name] or not ref.get("accept_restarts")):
        raise ValueError("The host or restart approval does not match the reviewed step.")
    POLICY.require_idle_platform([j for j in ops.stored() if j["id"] not in (link["move_id"], child)], ops.TERMINAL)
    if restarting:
        custom = None
        if "custom" in plan:
            target, doc = move.CUSTOM.destination(move.CUSTOM.catalogue(), plan["steps"][-1]["spec"])
            if target != plan["target_pin"]:
                raise ValueError("The selected destination changed before restart.")
            custom = target if target.get("untested") else None
        else:
            doc = GUARDED.scoped(POLICY.combination_catalog(), plan["target_id"], C.HA)
            if plan.get("automatic"):
                move.AUTO.eligible(plan, doc)
        expected = plan["steps"][ref["idx"] - 1]["spec"] if ref["idx"] else plan["source"]
        actual = inventory(components.kget, components.NETWORK_PARTS, doc, restarting=name)
        first = plan.get("first_host") if ref["idx"] == 0 else None
        check_first(first)
        steps, _ = project(doc, actual, plan["target_id"], custom=custom)
        if (actual != expected or not custom and plan["target_pin"] not in C.rows(doc)
                or order_first(actual, steps, first)[0] != step):
            raise ValueError("Host versions or signed destination changed before restart.")
        move.check_health(plan, actual)
    else:
        move.recheck_current(ref)
        check_restarts(ref["plan"], [step])
    move.authorized_step(link["move_id"], pending_child_id=child)
    copies = ref["plan"].get("remaining", {}).get(name)
    outage = plan.get("downtime", {}).get(name)
    return {"kernel": step["to"], "version": step["version"], **({"reviewed_copies": copies} if copies else {}),
            **({"reviewed_downtime": outage} if outage else {})}
