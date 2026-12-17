"""Opt-in security and tested cluster updates. Only the elected leader schedules work."""
import secrets
import time

import homestead_recovery as WINDOWS

WAIT = "Waiting for the next maintenance window. Health checks must pass before the next step."
DAY = 86400


def window_settings():
    import homestead_settings_helpers as SETTINGS
    settings = SETTINGS.app_settings_with_revision()
    if settings["unaccepted"]:
        raise ValueError("Review the unreadable settings before scheduling updates.")
    return settings["updates"]["maintenance"]


def view(state):
    saved = state.get("automatic") or {}
    return {key: saved.get(key, default) for key, default in (
        ("security", False), ("cluster", False), ("revision", ""), ("message", ""), ("attention", False))}


def save(body):
    import homestead_os_rollout as OS
    if (not isinstance(body, dict) or set(body) != {"security", "cluster", "revision", "soak_h", "confirm", "maintenance"}
            or body["confirm"] is not True or any(type(body[k]) is not bool for k in ("security", "cluster"))):
        raise ValueError("Confirm which automatic updates to allow.")
    enabled = body["security"] or body["cluster"]
    if enabled:
        if body["maintenance"] != window_settings():
            raise ValueError("The maintenance window changed. Refresh Updates.")
        if body["cluster"] and OS.VALIDATED.strategy() != "validated":
            raise ValueError("Choose Validated only to schedule cluster updates.")
        if type(body["soak_h"]) is not int or body["soak_h"] not in OS.CANARY.WAITS or not body["soak_h"]:
            raise ValueError("Choose a monitoring period of at least one hour.")
    # Never take over host security updates before verifying all hosts can use this installer.
    if body["security"] and not view(OS._load())["security"]:
        check_installer()
    with OS._lock:
        state = OS._load()
        old = view(state)
        if old["revision"] != body["revision"]:
            raise ValueError("Automatic updates changed. Refresh Updates.")
        config = OS.settings(state)
        if enabled:
            if config["schedule"]["enabled"]:
                raise ValueError("Turn off the weekly OS schedule in Host updates first.")
            if config["reboot"] != "when-needed":
                raise ValueError("Allow restarts when needed in Host updates first.")
            config["soak_h"] = body["soak_h"]
            state["settings"] = config
        # Preserve attempted windows on edits. Saving twice cannot launch the same update twice.
        record = state.setdefault("automatic", {})
        record.update(security=body["security"], cluster=body["cluster"], revision=secrets.token_hex(12),
                      message="", attention=False, retry=0, security_blocked=False)
        OS._save(state)
        return view(state)


def enabled(state, kind, revision):
    import homestead_os_rollout as OS
    saved = view(state)
    config = OS.settings(state)
    if (not revision or not saved[kind] or saved["revision"] != revision or config["schedule"]["enabled"]
            or not config["soak_h"] or config["reboot"] != "when-needed"):
        raise ValueError("The automatic update settings changed. Review the remaining updates.")
    if kind == "cluster" and OS.VALIDATED.strategy() != "validated":
        raise ValueError("Automatic cluster updates need Validated only. Review the update strategy.")


def open_now(kind, revision, now=None):
    import homestead_os_rollout as OS
    enabled(OS._load(), kind, revision)
    return WINDOWS.window(window_settings(), time.time() if now is None else now)[0]


def require_window(kind, revision):
    if not open_now(kind, revision):
        raise ValueError(WAIT)


def eligible(plan, document):
    """Only signed destinations and steps. A mixed kernel step needs exact rolling test evidence."""
    import homestead_combinations as C
    if not plan["steps"] or "custom" in plan or plan["target_pin"].get("untested"):
        raise ValueError("Review this destination in Kernel and platform updates.")
    if "disks" in plan or plan.get("remaining") or plan.get("downtime"):
        raise ValueError("Review storage and downtime before updating this cluster.")
    for step in plan["steps"]:
        if step["part"] == "kernel":
            source = plan["source"]
            actual = {**source, "host": {**source["host"], "kernel": step["from"]},
                      "kernel_package_version": step["from_version"]}
            proof = C.kernel_transition(document, actual, step["from_version"], step["to"], step["version"])
            destination = {**actual, "host": {**actual["host"], "kernel": step["to"]},
                           "kernel_package_version": step["version"]}
            if not proof or not C.matches_installed(document, proof, destination) or "blocked_volumes" in proof:
                raise ValueError("This kernel change needs review. No matching rolling restart test was found.")
        elif not step.get("combination"):
            raise ValueError("An intermediate combination needs review in Kernel and platform updates.")


def check_installer():
    import homestead_os_rollout as OS
    hosts = OS._nodes()
    if not hosts:
        raise ValueError("Cannot check security update support. Check Hosts.")
    for name, row in hosts.items():
        if not OS._ready(row) or not OS.host_os.security_supported(name):
            raise ValueError(f"Check {name} is ready and runs Ubuntu or Debian with python3-apt. The installer needs manual review.")


def health(baseline=None):
    import homestead_os_rollout as OS
    import homestead_combination_health as HEALTH
    # Only capability discovery is shared. HEALTH reads live resources on every check.
    platform = OS.platform(5) or {}
    if platform.get("harvester") or platform.get("distribution") not in ("k3s", "rke2"):
        raise ValueError("Cannot verify host update support.")
    return HEALTH.observe(OS.kget, {k for k in ("kubevirt", "longhorn") if platform.get(k)}, baseline=baseline)


def security_hosts():
    import homestead_os_rollout as OS
    names = []
    hosts = OS._nodes()
    if not hosts:
        raise ValueError("Cannot check the hosts for security updates.")
    for name, row in sorted(hosts.items()):
        if not OS._ready(row) or not OS._not_in_maintenance(name):
            raise ValueError(f"Wait for {name} to be ready before installing security updates.")
        facts = OS.host_os.read(name, refresh=True)
        if security_packages(name, facts):
            names.append(name)
    return names


def security_packages(name, facts):
    import homestead_os_package_policy as PACKAGES
    if facts.get("package_manager") != "apt" or facts.get("id") not in ("ubuntu", "debian"):
        raise ValueError(f"Security scheduling supports Ubuntu and Debian hosts with APT. Review {name} manually.")
    if (not facts.get("refreshed") or facts.get("upgrading") or facts.get("reboot") or facts.get("kernel_pending")
            or (facts.get("auto") or {}).get("unconfirmed")):
        raise ValueError(f"Review pending updates or a restart on {name} before scheduling security fixes.")
    return [row["name"] for row in facts["updates"] if row["security"] and not PACKAGES.kernel_package("apt", row["name"])]


def start_cluster(revision, leader):
    import homestead_cluster_offers as OFFERS
    import homestead_combination_move as MOVE
    report = OFFERS.COMPONENTS.report(force=True, live=True)
    target = OFFERS._tested(report)
    if target is None:
        raise ValueError("Could not verify the next tested update. Check Kernel and platform updates.")
    if not target:
        return "No newer tested cluster update."
    plan = MOVE.preview({"target_id": target[0]}, automatic=revision)
    if plan.get("blocked"):
        raise ValueError(plan["blocked"][0]["reason"])
    body = {"id": plan["id"], "checksum": plan["checksum"], "confirm": True, "accept_restarts": True}
    storage = plan.get("storage_prep") or {}
    if storage.get("volumes") or storage.get("unavailable"):
        body["preparation"] = "check" if any(r["check"] for r in storage["volumes"]) else "skip"
    if not leader():
        raise ValueError("The active Homestead host changed. Review cluster updates.")
    MOVE.start(body)
    return "Cluster update submitted. See Jobs for the result."


def _record(revision, **values):
    import homestead_os_rollout as OS
    with OS._lock:
        state = OS._load()
        if view(state)["revision"] != revision:
            return False
        state["automatic"].update(values)
        OS._save(state)
        return True


def tick(now=None, *, leader=lambda: True):
    """Claim each window once, before dispatch. Leader changes cannot replay a claim."""
    import homestead_os_rollout as OS
    now = time.time() if now is None else now
    state = OS._load()
    config = state.get("automatic") or {}
    if not (config.get("security") or config.get("cluster")) or config.get("retry", 0) > now:
        return
    revision = config["revision"]
    if (state.get("rollout") or {}).get("status") == "running":
        return
    try:
        window = WINDOWS.window_key(window_settings(), now)
        if not window:
            return
        kind = next((k for k in ("security", "cluster") if config.get(k) and config.get(k + "_window") != window), None)
        if not kind or (kind == "cluster" and config.get("security_blocked")) or not leader():
            return
        if OS._busy_cluster() or OS._in_the_way():
            return
        if any(j["kind"] in ("host-os", "node-power", "os-rollout", "combination-move", "platform-upgrade")
               and j["status"] not in OS.OPS.TERMINAL for j in OS.OPS.stored()):
            return
        with OS._lock:
            fresh = OS._load()
            enabled(fresh, kind, revision)
            record = fresh["automatic"]
            if record != config:
                return
            record[kind + "_window"] = window
            if kind == "security":
                # Only a clean package check or a completed security run unlocks
                # the cluster update. A crash or a failed check must not do so.
                record["security_blocked"] = True
            record.update(message="Checking for updates.", attention=False)
            OS._save(fresh)
        if kind == "security":
            hosts = security_hosts()
            if hosts:
                if not leader():
                    raise ValueError("The active Homestead host changed. Review security updates.")
                require_window(kind, revision)
                OS.start("security", only=hosts, restart="when-needed", automatic=revision)
                message = "Security updates started. Follow progress in Jobs."
            else:
                message = "No host security updates are waiting."
                _record(revision, security_blocked=False)
        else:
            message = start_cluster(revision, leader)
        _record(revision, message=message)
    except Exception as error:
        reason = OS.OPS.plain_message(str(error))[:300] or "Review automatic updates in Settings."
        if _record(revision, message=reason, attention=True, retry=int(now + 900)):
            OS._alert({"key": f"os-update-automatic:{revision}", "category": "updates", "severity": "degraded",
                       "event": True, "title": "Automatic updates need review", "body": reason,
                       "href": "/settings?tab=updates"})
