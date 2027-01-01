"""Release one k3s or RKE2 host at a time during a reviewed move."""
import time

import homestead_combination_health as HEALTH
import homestead_combination_move as MOVE
import homestead_components as COMPONENTS
import homestead_operations as OPS
import homestead_validated as POLICY


def _inventory(plan, step):
    hosts, versions = [], {}
    baseline = plan["health"]["hosts"]
    for node in COMPONENTS.KUBE.items("/api/v1/nodes", read=COMPONENTS.kget):
        meta = node["metadata"]
        name, labels = meta["name"], meta.get("labels") or {}
        hostname = labels.get("kubernetes.io/hostname")
        server = labels.get(COMPONENTS.CONTROL_PLANE) == "true"
        if (name not in baseline or baseline[name][0] != meta["uid"] or meta.get("deletionTimestamp")
                or not hostname or (not server and COMPONENTS.CONTROL_PLANE in labels)):
            raise ValueError(f"Cannot confirm the identity or role of {name}. Check Hosts before continuing.")
        hosts.append({"name": name, "hostname": hostname, "server": server, "distribution": step["part"]})
        versions[name] = node["status"]["nodeInfo"]["kubeletVersion"]
    if (not hosts or versions.keys() != baseline.keys() or len(hosts) != len(baseline)
            or len({h["hostname"] for h in hosts}) != len(hosts) or not any(h["server"] for h in hosts)):
        raise ValueError("Check the host list and unique hostnames before continuing.")
    return sorted(hosts, key=lambda h: (not h["server"], h["name"])), versions


def _approval(item):
    ref = item["ref"]
    parent, step = MOVE.authorized_step(ref["move_id"], pending_child_id=item["id"])
    if (parent["idx"] != ref["move_step"] or step["part"] not in ("k3s", "rke2")
            or step["to"] != ref["to"] or step["from"] != ref["from"]):
        raise ValueError("The Kubernetes update differs from the approved step.")
    return parent, step


def _between_hosts(parent, step, versions):
    """Only the approved per-host version split may differ from the review."""
    plan = parent["plan"]
    custom = "custom" in plan
    if POLICY.settings() != POLICY.POLICIES["custom" if custom else "validated"]:
        raise ValueError("The cluster update settings changed. Review the update again.")
    if custom:
        if plan.get("strategy", "custom") != POLICY.strategy():
            raise ValueError("The upgrade strategy changed. Review the update again.")
        destination, doc = MOVE.CUSTOM.destination(MOVE.CUSTOM.catalogue(), plan["steps"][-1]["spec"])
        if destination != plan["target_pin"]:
            raise ValueError("The selected destination changed. Review the update again.")
        MOVE.CUSTOM.destination(doc, step["spec"])
    else:
        doc = MOVE.CONDITIONAL.scoped(POLICY.combination_catalog(), plan["target_id"], plan["source"]["topology"])
    # Check readiness before querying software on a host that may still be
    # starting. A recovering API, app or disk is a wait, not a version mismatch.
    MOVE.check_health(plan, step["spec"])
    live = COMPONENTS.LIVE_COMBINATION
    observed = live.current(COMPONENTS.kget, COMPONENTS.NETWORK_PARTS, live.host_reader(True, doc),
                            rolling=(versions, step["from"]))
    if custom:
        if observed | {"parts": observed["parts"] | {step["part"]: step["to"]}} != step["spec"]:
            raise ValueError("The platform or host settings changed during the upgrade.")
    else:
        COMPONENTS._check_move_destination(doc, observed, parent, step)


def _progress(item, parent, step):
    ref = item["ref"]
    sent = ref.get("hosts_sent", 0)
    plan = parent["plan"]
    order, versions = _inventory(plan, step)
    if sent and order != ref["host_order"]:
        raise ValueError("The host names or roles changed during the upgrade.")
    current = order[sent - 1]["name"] if sent else ""
    progress = int(95 * sent / len(order))
    for index, host in enumerate(order):
        version = versions[host["name"]]
        if (version != (step["to"] if index < sent else step["from"])
                and not (index == sent - 1 and version == step["from"])):
            raise ValueError(f"Unexpected Kubernetes version on {host['name']}. Check Hosts before continuing.")
    if sent:
        failed, output = COMPONENTS._failed_upgrade_job(strict=True)
        if failed:
            OPS.note_output(item, output)
            raise ValueError(failed)
        if versions[current] != step["to"] or any(COMPONENTS._upgrade_work().values()):
            if time.time() - ref["sent_at"] >= COMPONENTS.NODE_WAIT:
                raise ValueError(f"{current} did not finish updating within {COMPONENTS.NODE_WAIT // 60} minutes.")
            return "running", int(95 * (sent - 1) / len(order)), f"Waiting for {current} to finish updating to {step['to']}."
        if sent == len(order):
            # The parent verifies the uniform inventory and health after plan cleanup.
            return COMPONENTS._end(item, ("succeeded", 100, f"All hosts run {step['to']}."))
    target = order[sent]
    name = target["name"]
    if plan.get("automatic"):
        import homestead_os_canary as CANARY
        if sent == 1 and not ref.get("monitored"):
            observation = ref.setdefault("observation", {"name": current, "since": time.time(), "wait": plan["monitor_seconds"]})
            verdict, message = CANARY.watch(observation)
            if verdict == "wait":
                return "running", progress, message
            if verdict != "go":
                raise ValueError(message)
            ref["monitored"] = True
        if not MOVE.AUTO.open_now("cluster", plan["automatic"]):
            return "running", progress, MOVE.AUTO.WAIT
    if ref.get("health_wait") and time.time() - ref["checked_at"] < MOVE.SETTLE_RECHECK:
        return "running", progress, ref["health_wait"]
    try:
        if sent:
            POLICY.require_idle_platform([j for j in OPS.stored() if j["id"] not in (ref["move_id"], item["id"])], OPS.TERMINAL)
            _between_hosts(parent, step, versions)
        else:
            _, checked, found, _ = COMPONENTS._reviewed_move_step(ref["move_id"], child_id=item["id"])
            if checked != step or found["id"] != "cluster":
                raise ValueError("The approved Kubernetes update changed.")
            MOVE.recheck_current(parent)
    except (HEALTH.NotSettled, COMPONENTS.LIVE_COMBINATION.HostNotReady) as error:
        context = f"{current} updated. " if current else ""
        message = f"{context}{error} {name} starts when checks pass."
        ref.update(health_wait=OPS.plain_message(message), checked_at=time.time())
        return "running", progress, ref["health_wait"]
    # Re-read after slow host checks. Never grant a whole role to the controller.
    if _inventory(plan, step) != (order, versions) or any(COMPONENTS._upgrade_work().values()):
        raise ValueError("Host versions or upgrade jobs changed during the health checks.")
    with OPS.dispatch_guard():
        latest, latest_step = _approval(item)
        if latest["checksum"] != parent["checksum"] or latest_step != step:
            raise ValueError("The approved Kubernetes update changed.")
        if plan.get("automatic"):
            MOVE.AUTO.require_window("cluster", plan["automatic"])
        ref.pop("health_wait", None)
        ref.update(host_order=order, hosts_sent=sent + 1, sent_at=time.time())
        # If the API reply is lost, observe this host. Never retry a write or
        # give another host permission just because a worker was restarted.
        OPS.checkpoint(item)
        COMPONENTS._write_plans(step["to"], reviewed=True, host=target, operation=item["id"],
                                controller_identity=latest.get("controller_identity"))
    return "running", progress, f"Updating {name} · host {sent + 1} of {len(order)}."


def advance(item):
    with POLICY.POLICY_LOCK:
        try:
            return _progress(item, *_approval(item))
        except OPS.Superseded:
            raise
        except ValueError as error:
            item["ref"].pop("health_wait", None)
            outcome = "failed", item.get("progress", 0), OPS.plain_message(str(error))
            return COMPONENTS._end(item, outcome) if item["ref"].get("hosts_sent") else outcome
