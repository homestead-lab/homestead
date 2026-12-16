"""Twice-daily cluster update notices. Read the same destinations as Settings."""
import hashlib
import json
import time

import homestead_alerts as ALERTS
import homestead_components as COMPONENTS
import homestead_conditional as CONDITIONAL
import homestead_custom_move as CUSTOM
import homestead_host_os as HOST
import homestead_operations as OPS
import homestead_update_checks as CHECKS
import homestead_validated as POLICY


def _busy():
    return any(job.get("kind") in ("combination-move", "platform-upgrade") and job.get("status") not in OPS.TERMINAL
               for job in OPS.snapshot())


def _tested(report):
    """Follow nextValidatedUpdate in Settings. Never infer a set from individual releases."""
    installed = report["installed_combination"]
    if installed.get("restart_node") or installed.get("waiting_for") or installed.get("no_catalogue"):
        return None
    route = installed.get("move") or {}
    if route.get("target_id") and route.get("steps") and route.get("status") in ("direct", "tested-steps", "needs-tests"):
        note = ("Some steps need your approval because they have not been tested." if route.get("untested")
                else "A newer combination has been tested for this cluster.")
        return route["target_id"], note
    guarded = next(iter(installed.get("conditional") or []), None)
    if guarded and not guarded.get("reason") and (guarded.get("disk_check") or {}).get("state") == "ready":
        target = guarded["target"]
        if target.get("id"):
            return target["id"], "Review disk space before updating."

    differences = installed.get("host_differences") or {}
    if differences and set(differences) not in ({"kernel"}, {"kernel_package_version"}):
        return None
    hosts = HOST.report()
    if hosts.get("checking", {}).get("running"):
        return None
    rows = hosts["hosts"]
    for host in rows.values():
        update = host.get("kernel_update") or {}
        if update.get("kernel") and update.get("source_id") and update.get("target_id") and not update.get("reason"):
            return update["target_id"], f"Kernel {update['kernel']} is available."
    for part in report["components"]:
        target = (part.get("tested_upgrade") or {}).get("combination")
        if target and part.get("next"):
            return target, f"{part['name']} {part['next']} is available."
    if route.get("status") == "separate-review" or any(c.get("error") for c in report["components"]):
        return None
    newer = installed.get("newer_set")
    if not rows:
        return None
    if differences:
        field, versions = next(iter(differences.items()))
        if any(rows.get(name, {}).get(field) != version or not (rows[name].get("kernel_update") or {}).get("no_match")
               for name, version in versions.items()):
            return None
    elif not installed.get("spec"):
        return None
    if not newer or not newer.get("id"):
        # A complete check found nothing newer. None is reserved for checks
        # that could not determine availability and must preserve prior data.
        return ()
    disk = installed.get("disk_check")
    if newer.get("requires_disk_check") and not disk:
        disk = CONDITIONAL.disk_check(COMPONENTS.kget, POLICY.COMBINATIONS.HA)
    if disk and disk.get("state") != "ready":
        return None
    return newer["id"], f"Includes kernel {newer['kernel']}. Review any intermediate steps."


def offer(strategy):
    if strategy not in ("validated", "latest"):
        return []
    platform = COMPONENTS.platform(30) or {}
    if platform.get("harvester") or platform.get("distribution") not in COMPONENTS.PARTS.DISTRIBUTIONS:
        return None
    if strategy == "latest":
        latest = CUSTOM.options(latest_only=True).get("latest")
        if not latest:
            return []
        target = {"kernel": latest["kernel"], "parts": latest["parts"]}
        title = "Stable cluster upgrade available"
        note = "These versions may not have been tested together."
    else:
        report = COMPONENTS.report(force=True)
        if report.get("strategy") != strategy or report.get("harvester"):
            return None
        tested = _tested(report)
        if tested is None:
            return None
        if not tested:
            return []
        target, note = tested
        title = "Tested cluster update available"
        guarded = next(iter(report["installed_combination"].get("conditional") or []), None)
        if guarded and guarded["target"].get("id") == target:
            row = guarded["target"]
            if not row.get("rolling_run") and not row.get("tested_topology"):
                title = "Conditional cluster update available"
    digest = hashlib.sha256(json.dumps(target, sort_keys=True).encode()).hexdigest()[:24]
    return [{"key": f"cluster-update:{strategy}:{digest}", "event": True, "category": "updates", "severity": "info",
             "title": title, "body": (note + " Review in Settings › Updates.").strip(),
             "strategy": strategy, "checked": int(time.time()), "valid_for": CHECKS.FRESH_FOR,
             "href": "/settings?tab=updates#settingsComponents"}]


def check(leader, send, activity):
    """Slow inventory reads must not delay health alerts or hold the policy lock."""
    if not leader() or _busy():
        return
    strategy = POLICY.strategy()
    revision = ALERTS.cluster_revision()
    facts = offer(strategy)
    if facts is None or not leader() or _busy() or strategy != POLICY.strategy():
        return
    with activity():
        send(ALERTS.observe({"cluster-update": facts}, cluster_revision=revision))


def run(leader, send, activity, sleep=time.sleep):
    next_check = 0
    while True:
        try:
            if not leader():
                next_check = 0
            elif time.monotonic() >= next_check:
                next_check = time.monotonic() + CHECKS.FRESH_FOR
                check(leader, send, activity)
        except Exception as error:
            print(f"cluster update check: {str(error)[:160]}", flush=True)
        sleep(60)
