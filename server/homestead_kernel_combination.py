"""Find the signed kernel upgrade that every host in this cluster can complete."""
import copy
import os
import time

import homestead_combinations as COMBINATIONS
import homestead_validated as VALIDATED


def offer(document, spec, hosts, name):
    source = hosts.get(name)
    if not source or not COMBINATIONS.valid_kernel_package_version(source[1]):
        return {"reason": "Refresh host information to identify the running kernel package."}
    current = {**spec, "host": {**spec["host"], "kernel": source[0]}, "kernel_package_version": source[1]}
    observed = set(hosts.values())
    for row in reversed(COMBINATIONS.rows(document)):
        target = (row["host"]["kernel"], row.get("kernel_package_version"))
        if target == source or not observed <= {source, target}:
            continue
        if not row.get("kernel_upgrades_from") or not COMBINATIONS.valid_kernel_package_version(target[1]):
            continue
        dest = COMBINATIONS.kernel_transition(document, current, source[1], *target)
        if not dest or dest["id"] != row["id"]:
            continue
        for edge in dest["kernel_upgrades_from"]:
            baseline = next((r for r in COMBINATIONS.rows(document) if r["id"] == edge["id"]), None)
            if (baseline and COMBINATIONS.matches_installed(document, baseline, current)
                    and edge["from_version"] == source[1] and edge["to_version"] == target[1]):
                return {"from": source[0], "from_version": source[1], "kernel": target[0], "version": target[1],
                        "source_id": edge["id"], "target_id": row["id"], "run": edge["run"]}
    return {"no_match": True, "reason": "No signed kernel upgrade matches the versions running on these hosts."}


# The offer from stored host facts, {key: (at, offers)}: the OS updates dialog polls
# every 3 s and every Hosts page build asks, and each answer is 8 to 14 cluster reads.
# Kept OFFER_KEEP seconds for the same hosts, list and stored facts. A live offer
# (an install about to start) is never kept.
_OFFERS = {}
OFFER_KEEP = 60


def _stored_facts_stamp():
    import homestead_host_os as HOST_OS
    try:
        found = os.stat(HOST_OS._path())
    except OSError:
        return None
    return found.st_ino, found.st_mtime_ns, found.st_size


def updates(names, *, live=False, fresh=False, restarting=None):
    """{name: offer}. fresh: worked out now, not from the last minute's (a run's
    step, which acts on it; Start and Continue), and kept for the next look.
    restarting: the host about to restart (#1773), read live and never kept."""
    if not names or VALIDATED.settings()["host"] != "validated":
        return {}
    document = VALIDATED.combination_catalog()
    if live or restarting or not any(row.get("kernel_upgrades_from") for row in COMBINATIONS.rows(document)):
        return _updates(names, document, live, restarting)
    key = (tuple(sorted(set(names))), document.get("generated"), document.get("signature"), _stored_facts_stamp())
    now = time.monotonic()
    kept = _OFFERS.get(key)
    if not fresh and kept and 0 <= now - kept[0] < OFFER_KEEP:
        return copy.deepcopy(kept[1])
    # A fresh look is kept too: after a Start that found the review stale (409),
    # the review asked again shows the fresh offer, not the minute-old one.
    offers = _updates(names, document, live)
    _OFFERS.clear()
    _OFFERS[key] = (now, copy.deepcopy(offers))
    return offers


def _updates(names, document, live, restarting=None):
    import homestead_components as COMPONENTS
    import homestead_live_combination as LIVE
    if any(row.get("kernel_upgrades_from") for row in COMBINATIONS.rows(document)):
        try:
            hosts = {}
            reader = LIVE.host_reader(live, document, restarting=restarting) if restarting else LIVE.host_reader(live, document)
            spec = LIVE.current(COMPONENTS.kget, COMPONENTS.NETWORK_PARTS, reader,
                                kernel_hosts=hosts)
            return {name: offer(document, spec, hosts, name) for name in names}
        except Exception as error:
            reason = f"Cannot verify the installed combination. {str(error)[:200]}"
    else:
        return {name: {"no_match": True, "reason": "No tested kernel update is available for this cluster."}
                for name in names}
    return {name: {"reason": reason} for name in names}


def unreviewed_rule():
    """Why a kernel no person reviewed (the weekly OS update) waits: the
    tested-versions list is not confirmed. "" when it need not."""
    try:
        VALIDATED.require_confirmed(automatic=True)
    except VALIDATED.NotConfirmed as error:
        return str(error)
    return ""


def unreviewed(offer, rule=None):
    """(the offer, "") for a kernel no person reviewed, or (no kernel but the
    reason, the reason) when it waits: it stays held and the other packages go
    ahead. rule: the answer a run got when it started; None asks now."""
    if not (offer or {}).get("kernel"):
        return offer, ""
    waits = unreviewed_rule() if rule is None else rule
    return ({"reason": waits}, waits) if waits else (offer, "")


def reviewed_ids(offer):
    return {key: offer[key] for key in ("source_id", "target_id") if key in offer}
