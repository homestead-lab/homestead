"""Host OS updates across a k3s or RKE2 cluster: one host at a time, now or
in a weekly window, and who else may update the hosts meanwhile.

A rollout takes the Ready hosts in turn, or the ones a person chose - the one
Homestead's leader runs on last - and for each: refreshes its package lists, installs what is waiting
(homestead_host_os, detached on the host), and, when an update asks for a
restart and the settings allow one, restarts it the way Host actions does:
the reviewed plan, cordon, drain through disruption budgets, reboot, and a
wait for the new boot and for the host's Longhorn volumes to be healthy
(homestead_power) - then uncordons it, unless it was cordoned before. Only
then is the next host touched.

A host whose restart the review refuses - running VMs, the cluster's only
etcd member, a volume with its only healthy copy there, a volume left on one
healthy copy elsewhere (unless the setting or this run allows that, #1696),
anything that would keep it from draining - keeps its updates and is reported as needing a restart; the rollout
goes on. A failed install stops it: something is wrong with that host's
packages, and the next host would likely fail the same way.

The engine is a state machine kept in /data and advanced by the leader, so
a rollout survives Homestead itself being drained off a host: a new leader
picks it up where it was. A restart interrupted that way - Homestead evicted
before it could send the reboot - is tried once more.

Ubuntu's own automatic updates (unattended-upgrades) run on their own timer,
and with Automatic-Reboot set restart hosts on their own. Homestead holds
them off - a file in /etc/apt/apt.conf.d switching them off, removed again
to let them go - on every Ready host while a rollout runs, the ones outside it
too, and for good when the settings say Homestead manages updates.
"""
import copy
import datetime
import hashlib
import json
import os
import threading
import time
import urllib.error

import homestead_alerts as ALERTS
import homestead_automatic_updates as AUTO
import homestead_drain_blockers as DRAIN_BLOCKERS
import homestead_history as HISTORY
import homestead_kernel_combination as KERNEL_COMBINATION
import homestead_log_view as LOG_VIEW
import homestead_os_package_policy as PACKAGE_POLICY
import homestead_lhcapacity as LHCAP
import homestead_os_canary as CANARY
import homestead_operations as OPS
import homestead_ports as PORTS
import homestead_share_health as SHARE_HEALTH
import homestead_routes as ROUTER
import homestead_shared as SHARED
import homestead_storage_conflicts as STORAGE_CONFLICTS
import homestead_validated as VALIDATED

kget = platform = host_os = None
reboot = None           # (node, allow_one_copy, allow_host_data) -> operation id; raises with the review's reason
operation = None        # operation id -> the job-tray item, or None
set_cordon = None       # (node, bool)
power_job = None        # (node, since epoch) -> id of a power job for it not failed, or ""
restart_check = None    # (node, allow_one_copy, allow_host_data) -> (what the review would refuse with today or "", may it clear by itself, its reasons as parts)
own_node = lambda: ""
announce = lambda rollout: None   # rollout -> its job-tray entry
DATA_DIR = "/data"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULTS = {"schedule": {"enabled": False, "days": ["sun"], "hour": 3, "tz": "", "offset_min": 0},
            # one_copy: restart a host when every volume keeps a healthy copy on another
            # host (#1696). It replaced single_copy, which read as "even the only copy".
            # host_data: restart a host whose apps keep data on the host itself (decision 6).
            "reboot": "when-needed", "one_copy": False, "host_data": False, "manage": "ubuntu",
            # The first host of a run of several (homestead_os_canary): a host's name, or "" for
            # automatic, and how long the other hosts wait for it, in hours (#1652).
            "canary": "", "soak_h": 24}
# How a first host that is not used is named in the words saying so.
SAVED_FIRST = "the first host in the settings"
INSTALL_LIMIT = 2 * 3600
RESTART_LIMIT = 45 * 60
# A step that keeps raising (a host gone or NotReady, its OS read cut short)
# ends the rollout after this long, as a job's resolver would (homestead_job_errors).
ERROR_LIMIT = 30 * 60
# An error this long after the one before starts a new streak (Homestead was down).
ERROR_GAP = 5 * 60
# A drain check's failed read, what Longhorn clears by itself and a volume with
# fewer healthy copies than it wants (a rebuild about to start) wait this long.
COPIES_WAIT = 15 * 60
# A copy rebuilding - the hosts restarted before this one leave theirs rebuilding
# for a while - is waited for until it has finished, up to this long (#1696).
REBUILD_WAIT = 4 * 3600
# An API server busy with a host rejoining answers 429 or 5xx for a while.
TRANSIENT_WAIT = 10 * 60
# A hold that failed is tried again this long after that try ended. A try can take
# well over a minute (hostrun: up to 60 s for its helper, 45 s for the script, up to
# 90 s more on a refused exec), as can reading a host not read yet, so tries run
# outside the rollout's lock and at most one host fails per step (_hold_round).
HOLD_RETRY = 60
# Failing this long, a hold is news: the dialog says so and an alert goes out.
HOLD_NOTICE = 3 * 60
# A weekly window something is in the way of looks again this often while its
# hour lasts. Five minutes: such jobs take minutes or more, and each look is a
# read of the job store, a save and a line in the log.
WINDOW_RETRY = 5 * 60
# A refused restart's note names what refused it, every drain blocker included.
NOTE_LIMIT = 2000
# A host whose install may still be running after its run ended (#1540) is looked at
# this often while no run goes: one command on the host, as each look of a run is.
INSTALL_LOOK = 60
# A host that does not answer is looked at half as often after each failed look, down to this.
INSTALL_LOOK_MAX = 15 * 60
# While a run's host installs, it is looked at this often at most: each look is a
# helper pod on that host, as a lone host update job's is (homestead_job_cadence, #975).
RUN_LOOK = 30
clock = time.monotonic
_lock = SHARED.SharedLock("os-rollout")


def bind(_kget, _platform, _host_os, _reboot, _operation, _set_cordon, _own_node, data_dir="/data", _announce=None,
         _power_job=None, _restart_check=None):
    global kget, platform, host_os, reboot, operation, set_cordon, own_node, DATA_DIR, announce, power_job, restart_check
    kget, platform, host_os, reboot, operation, set_cordon = _kget, _platform, _host_os, _reboot, _operation, _set_cordon
    CANARY.kget = _kget
    own_node, DATA_DIR = _own_node, data_dir
    announce = _announce or (lambda rollout: None)
    power_job, restart_check = _power_job, _restart_check


def _transient(error):
    """The API server busy or briefly away - not a review's refusal."""
    if isinstance(error, urllib.error.HTTPError):
        return error.code == 429 or error.code >= 500
    return isinstance(error, (urllib.error.URLError, TimeoutError, ConnectionError))


def _policy_busy(error):
    """The platform policy lock's own timeout: a platform or kernel change holds it."""
    lock = VALIDATED.POLICY_LOCK
    return isinstance(error, TimeoutError) and str(error) in (lock.busy, lock.busy_retried)


def _path():
    return os.path.join(DATA_DIR, "os-rollout.json")


def _load():
    return SHARED.read_json(_path(), {})


def _save(state):
    SHARED.write_json(_path(), state, indent=1, sort_keys=True)


def settings(state=None):
    saved = (state if state is not None else _load()).get("settings") or {}
    out = {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}
    out["schedule"] = {**DEFAULTS["schedule"], **(saved.get("schedule") or {})}
    if "one_copy" not in saved and "single_copy" in saved:
        # Saved before #1696: "even the only copy" also allowed data on the host,
        # so on turns both new settings on. The only-copy case itself is never
        # allowed unattended any more.
        out["one_copy"] = out["host_data"] = bool(saved["single_copy"])
    return out


def _one_copy_asked(cfg, key="one_copy"):
    """A setting as a save asks for it; an older page sends single_copy, which
    stood for both."""
    return bool(cfg[key] if key in cfg else cfg.get("single_copy"))


def save_settings(cfg, check_host=True):
    """Check and keep the settings. Returns them as kept."""
    kept = clean_settings(cfg, check_host)
    with _lock:
        state = _load()
        if any(AUTO.view(state)[key] for key in ("security", "cluster")):
            if kept["schedule"]["enabled"] or kept["reboot"] != "when-needed" or not kept["soak_h"]:
                raise ValueError("Turn off automatic updates before changing restart or weekly schedule settings.")
        state["settings"] = kept
        _save(state)
    return kept


def clean_settings(cfg, check_host=True):
    """The settings as they are kept, checked; ValueError names the field.
    check_host=False (a configuration restore) leaves the first host
    unchecked against this cluster, as a saved one is: start() falls back
    for a first host that is not usable here."""
    cfg = cfg or {}
    schedule = cfg.get("schedule") or {}
    days = [d for d in schedule.get("days") or [] if d in DAYS]
    try:
        hour = int(schedule.get("hour", 3))
        offset = int(schedule.get("offset_min", 0))
    except (TypeError, ValueError):
        raise ValueError("the hour is 0 to 23") from None
    if not 0 <= hour <= 23:
        raise ValueError("the hour is 0 to 23")
    if schedule.get("enabled") and not days:
        raise ValueError("choose at least one day for the window")
    if cfg.get("reboot", "when-needed") not in ("when-needed", "never"):
        raise ValueError("restart is when-needed or never")
    if cfg.get("manage", "ubuntu") not in ("homestead", "ubuntu"):
        raise ValueError("updates are managed by homestead or ubuntu")
    canary = cfg.get("canary") or ""
    if not isinstance(canary, str) or len(canary) > 253:
        raise ValueError("the first host is a host's name, or empty for automatic")
    # Checked only when newly chosen: a saved first host the leader has moved onto since
    # (or one that left) must not block saving anything else. start() falls back for it.
    if check_host and canary and canary != settings().get("canary"):
        if canary == own_node():
            raise ValueError(_LEADER_FIRST.format(canary))
        try:
            known = _nodes()
        except Exception:
            raise ValueError("The hosts could not be read, so the first host was not saved. Try again.") from None
        if canary not in known:
            raise ValueError(f"{canary} is not a host of this cluster. Choose another host.")
    soak = cfg.get("soak_h", DEFAULTS["soak_h"])
    if isinstance(soak, bool) or not isinstance(soak, int) or soak not in CANARY.WAITS:
        raise ValueError("the wait before the other hosts is none, or 1, 6, 12, 24 or 48 hours")
    kept = {"schedule": {"enabled": bool(schedule.get("enabled")), "days": days or ["sun"], "hour": hour,
                         "tz": str(schedule.get("tz") or "")[:64], "offset_min": max(-900, min(900, offset))},
            "reboot": cfg.get("reboot", "when-needed"), "one_copy": _one_copy_asked(cfg),
            "host_data": _one_copy_asked(cfg, "host_data"), "manage": cfg.get("manage", "ubuntu"), "canary": canary, "soak_h": soak}
    return kept


def local_now(schedule, now=None):
    """The window's own clock: its time zone where this Python knows it, else
    the offset the browser gave when the window was saved."""
    now = datetime.datetime.fromtimestamp(now or time.time(), datetime.timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        if schedule.get("tz"):
            return now.astimezone(ZoneInfo(schedule["tz"]))
    except Exception:
        pass
    return now + datetime.timedelta(minutes=int(schedule.get("offset_min") or 0))


def due(state, now=None):
    """Whether the weekly window is open now and has not run in it yet."""
    schedule = settings(state)["schedule"]
    if not schedule["enabled"]:
        return False
    local = local_now(schedule, now)
    if DAYS[local.weekday()] not in schedule["days"] or local.hour != schedule["hour"]:
        return False
    return (now or time.time()) - (state.get("last_scheduled") or 0) > 20 * 3600


def _ready(item):
    return any(c.get("type") == "Ready" and c.get("status") == "True"
               for c in (item.get("status") or {}).get("conditions") or [])


def _nodes():
    return {n["metadata"]["name"]: n for n in (kget("/api/v1/nodes") or {}).get("items", [])}


RUNNING = "An OS update is already running. It must end first."
_LEADER_FIRST = "Homestead's leader runs on {}, so it cannot go first. Choose another host."


def _first_host(names, own, wanted, nodes, source=SAVED_FIRST, scope=None):
    """The first host of a run over names: wanted when it may go first, else the
    automatic one (homestead_os_canary.pick: the fewest apps, never the leader's
    host). wanted is a host or "" for automatic. Returns name ("" when the run
    has one host), chosen (wanted), auto, fallback (why wanted is not used, and
    who goes first instead) and choices (the run's hosts that may go first).
    scope: the hosts the run was asked for (names, or every host for a run of
    every host): a wanted host outside it is "not part of this update" first."""
    ready = {name for name, item in nodes.items() if _ready(item)}
    several = len(names) > 1
    choices = [name for name in names if name != own and name in ready] if several else []
    auto = (CANARY.pick(names, own) or "") if several else ""
    name, fallback = auto, ""
    if wanted and several:
        if wanted in choices:
            name = wanted
        else:
            why = ("runs Homestead's leader" if wanted == own
                   else "is not part of this update" if wanted not in (names if scope is None else scope) or wanted not in nodes
                   else "is not Ready")
            fallback = f"{wanted}, {source}, {why}." + (f" {auto} goes first instead." if auto else "")
    return {"name": name, "chosen": wanted or "", "auto": auto, "fallback": fallback, "choices": choices}


def _soak_s(config):
    """The settings' wait before the other hosts, in seconds."""
    soak = config.get("soak_h")
    return int(DEFAULTS["soak_h"] if soak is None else soak) * 3600
# Jobs across the cluster that a smaller run waits for, as they restart or stop hosts.
CLUSTER_JOBS = ("cluster-shutdown", "platform-upgrade", "harvester-upgrade", "k3s-cluster", "restart-prep")


def _rebalancing():
    """Whether Balance hosts is moving containers: an update window's
    rollout drains and reboots the hosts it is moving them to, so the
    scheduled one waits for it. An unreadable job list does not hold it up."""
    try:
        return any(i.get("kind") == "container-rebalance" and i.get("status") not in OPS.TERMINAL for i in OPS.stored())
    except Exception:
        return False


def _upgrade_guard():
    network = PORTS.recent_stall()
    if network:
        return network
    rows = SHARE_HEALTH.scan(kget)
    if rows:
        return f"{rows[0]['label']} may block new connections. {rows[0]['reason']} {SHARE_HEALTH.REVIEW}"
    return ""


def _busy_cluster(move_id=None):
    """Why no chosen host can start: a job across the cluster, or Balance hosts
    moving containers onto the hosts this would drain. "" when none. An
    unreadable job list raises: it is no proof that nothing runs."""
    for item in OPS.stored():
        if (item.get("kind") == "combination-move" and item.get("ref", {}).get("approved")
                and item.get("status") not in OPS.TERMINAL and item.get("id") != move_id):
            return "Wait for the move to a tested set to finish."
        if item.get("kind") in CLUSTER_JOBS and item.get("status") not in OPS.TERMINAL:
            return f"{item.get('title') or item.get('kind')} is running. It must end first."
    return "Containers are being rebalanced. That must end first." if _rebalancing() else _upgrade_guard()


def _in_rows(rows, name):
    """Whether a job's list of hosts names this one: names, or rows with a node."""
    return isinstance(rows, list) and any(row == name or isinstance(row, dict) and row.get("node") == name for row in rows)


def _busy_host(name):
    """Why this host can't start: an install an earlier run left that may still be
    running (#1540), or a job not ended that names it, of any kind, so that a kind
    added later is refused rather than run into. "" when none. The install would
    otherwise fail inside the run and wait out its error limit."""
    row = (_load().get("installing") or {}).get(name)
    if row is not None:
        why = f"{name} may still be installing updates from an earlier OS update"
        try:
            nodes = _nodes()
            ready = name in nodes and _ready(nodes[name])
        except Exception:
            ready = True    # unknown: the text the record gives
        if not ready:
            return f"{why}. Homestead checks again once {name} is Ready and no OS update runs. See {host_os.LOG} on {name}."
        if row.get("unread"):
            return (f"{why}, and Homestead cannot reach it to check. Make sure {name} answers. Homestead tries again "
                    f"within {INSTALL_LOOK_MAX // 60} minutes while no OS update runs. See {host_os.LOG} on {name}.")
        return (f"{why}. Homestead checks about once a minute while no OS update runs, and starts none there until "
                f"that install has ended. See {host_os.LOG} on {name}.")
    for item in OPS.stored():
        ref = item.get("ref") or {}
        resource = item.get("resource") or {}
        if (item.get("kind") != "os-rollout" and item.get("status") not in OPS.TERMINAL
                and (ref.get("node") == name or _in_rows(ref.get("nodes"), name)
                     or (resource.get("kind") == "Node" and resource.get("name") == name))):
            return f"{name} has a job running: {item.get('title') or item.get('kind')}"
    return ""


def start(reason="asked", now=None, only=None, restart=None, canary=None, credit=0, continues="", soak=None,
          reviewed_kernels=None, reviewed_policy=None, move=None, one_copy_once=(), automatic=None, security_review=None):
    """Begin a rollout over every Ready host, or the hosts in only, all or
    none. restart ("when-needed" or "never") is this run's own answer, over the
    settings. Returns it. A run whose job can't be made does not start: what was
    saved goes back, and as the lock is held all the while nothing has moved.
    canary: this run's first host, "" for automatic, None for the settings'
    (#1652); one that may not go first falls back to automatic, saying why.
    soak: the seconds the other hosts wait for it, None for the settings'.
    credit: the seconds a continued run's first host has already run its
    updates (continue_asked). one_copy_once: the hosts a person allowed, for this
    run only, to restart with volumes left on one healthy copy elsewhere (#1696)."""
    p = platform(True) or {}
    if p.get("harvester") or p.get("distribution") not in ("k3s", "rke2"):
        raise ValueError("Homestead updates the OS of k3s and RKE2 hosts. Harvester updates its own.")
    if restart not in (None, "when-needed", "never"):
        raise ValueError("restart is when-needed or never")
    with _lock:
        state = _load()
        current = state.get("rollout") or {}
        if current.get("status") == "running":
            raise ValueError(RUNNING)
        own, config = own_node(), settings(state)
        if automatic:
            AUTO.enabled(state, "security", automatic)
        nodes = _nodes()
        ready = sorted(name for name, item in nodes.items() if _ready(item))
        names = ready
        if only is not None:
            names = [name for name in ready if name in only]
            missing = [name for name in only if name not in ready]
            if missing:
                raise ValueError("Not Ready, so left alone: " + ", ".join(missing))
        # The window too: _in_the_way does not cover host jobs, and _open_window turns this refusal into a skip and a retry.
        why = (_busy_cluster(move["move_id"]) if move else _busy_cluster()) or next(filter(None, (_busy_host(name) for name in names)), "")
        if why:
            raise ValueError(why)
        # The host Homestead's leader runs on goes last: draining it moves Homestead.
        names.sort(key=lambda name: name == own)
        if not names:
            raise ValueError("no host is Ready")
        # On more than one host one goes first, as the canary (homestead_os_canary):
        # the chosen one, else the least loaded. The others wait for it to pass.
        asked = canary
        first = _first_host(names, own, config["canary"] if asked is None else asked, nodes,
                            SAVED_FIRST if asked is None else "the chosen first host", list(nodes) if only is None else only)
        canary = first["name"]
        if automatic and len(names) > 1 and not canary:
            raise ValueError("Cannot choose a first host to monitor.")
        if canary:
            names.remove(canary)
            names.insert(0, canary)
        now = now or time.time()
        rollout = {"id": f"os-{int(now)}", "reason": reason, "started": int(now), "nodes": names, "index": 0,
                   "canary": canary or "", "soak_s": int(_soak_s(config) if soak is None else soak),
                   "phase": "hold", "status": "running", "results": [], "message": "Holding automatic updates off",
                   "stop": False, "node": {},
                   # Not only the run's hosts: another host's own automatic update
                   # must not restart it while this one is drained.
                   "held_hosts": ready, "kernel_policy": reviewed_policy or VALIDATED.settings()["host"]}
        if security_review:
            packages = {h["node"]: sorted(u["name"] for u in h["updates"]) for h in security_review["hosts"]}
            if (names != [h["node"] for h in security_review["hosts"]] or restart != "never"
                    or (len(names) > 1 and (not own or canary != names[0]))
                    or rollout["soak_s"] != security_review["soak_s"] or not all(packages.values())):
                raise ValueError("The host order or monitoring period changed. Review security updates again.")
            rollout["reviewed_security"] = packages
        if automatic:
            AUTO.require_window("security", automatic)
            rollout["automatic"] = automatic
        if move:
            if len(names) != 1 or restart != "when-needed" or reviewed_policy not in ("validated", "any"):
                raise ValueError("A reviewed kernel step must restart one host.")
            rollout.update(move=move, id=f"os-{move['move_id']}-{move['move_step']}")
        if restart:
            rollout["restart"] = restart
        if reviewed_kernels is not None:
            rollout["reviewed_kernels"] = reviewed_kernels
        elif not move and not automatic and rollout["kernel_policy"] == "validated":
            # Asked once, so every host of this run gets the same kernel, however long it takes.
            rollout["kernel_rule"] = KERNEL_COMBINATION.unreviewed_rule()
        if first["fallback"]:
            rollout["canary_fallback"] = first["fallback"]
        # The time already run counts only for the host that ran it.
        if canary and canary == asked and credit > 0:
            rollout["canary_credit"] = int(min(credit, rollout["soak_s"]))
        if continues:
            rollout["continues"] = continues
        if one_copy_once:
            rollout["one_copy_once"] = sorted(set(one_copy_once) & set(names))
        before = {key: state[key] for key in ("rollout", "last_scheduled", "window_skip") if key in state}
        state["rollout"] = rollout
        if reason != "asked-hosts":
            state.pop("window_skip", None)    # every host is getting what the window would have done
        if reason == "schedule":
            state["last_scheduled"] = int(now)
        _save(state)
        try:
            rollout["operation"] = announce(rollout)
        except Exception as error:
            for key in ("rollout", "last_scheduled", "window_skip"):
                state.pop(key, None)
            state.update(before)
            _save(state)
            raise ValueError(str(error)[:300]) from error
    return rollout


def stop():
    """Stop after the host being worked on: nothing is cut off halfway. A host
    waiting for its restart ends at once, not restarted (step)."""
    with _lock:
        state = _load()
        rollout = state.get("rollout") or {}
        if rollout.get("status") != "running":
            raise ValueError("No OS update is running")
        rollout["stop"] = True
        rollout["message"] = "Stopping after " + (rollout.get("node", {}).get("name") or "this host")
        _save(state)
    return rollout


def _monitoring(state, now):
    """Describe the remaining timer of this run, including runs started before the skip action existed."""
    run = state.get("rollout") or {}
    soak, nodes, results = run.get("soak") or {}, run.get("nodes") or [], run.get("results") or []
    if (run.get("status") != "running" or run.get("phase") != "canary" or run.get("stop") or run.get("move")
            or run.get("skip_request") or run.get("canary_passed") or run.get("index") != 1 or len(nodes) < 2
            or len(results) != 1 or not results[0].get("ok") or results[0].get("node") != nodes[0]
            or not run.get("id") or not run.get("canary") or run["canary"] != nodes[0] or soak.get("name") != nodes[0]):
        return None
    until = soak["since"] + CANARY.wait_of(soak) - (soak.get("credit") or 0)
    if not soak["since"] <= now < until:
        return None
    review = {"id": run["id"], "first": nodes[0], "next": nodes[1], "until": until,
              "unrestarted": bool(soak.get("unrestarted")), "restart": run.get("restart") or settings(state)["reboot"]}
    # Bind confirmation to this observation and host order, not the changing countdown or alert cursor.
    scope = [review, nodes, soak["since"], run.get("last_skip_request")]
    review["token"] = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    return review


def _active_job(ident):
    return any(job.get("kind") == "os-rollout" and (job.get("ref") or {}).get("rollout") == ident
               and job.get("status") == "running" and not job.get("cancel_request") for job in OPS.stored())


def skip_wait(body):
    if not isinstance(body, dict) or body.get("confirm") is not True:
        raise ValueError("Confirm that you want to skip the remaining monitoring time.")

    def checked():
        state = _load()
        review = _monitoring(state, time.time())
        if not review or review["id"] != body.get("id") or review["token"] != body.get("token"):
            raise ValueError("The OS update or its monitoring period changed. Check Jobs again.")
        return state

    # Give the administrator an immediate reason if the host is unhealthy or a repair is unfinished.
    # Checks can take time, so never hold the rollout lock while asking the cluster.
    run = checked()["rollout"]
    verdict, reason = CANARY.watch(copy.deepcopy(run["soak"]), skip_wait=True)
    if verdict != "go":
        raise ValueError(reason)
    with _lock:
        state = checked()
        run = state["rollout"]
        if not _active_job(run["id"]):
            raise ValueError("This OS update is no longer active. Check Jobs again.")
        # Only the leader advances a rollout. An offline leader must not act on a stale request later.
        run["skip_request"] = {"at": time.time(), "token": body["token"]}
        run["message"] = f"Checking {run['canary']} again before continuing the OS update."
        _save(state)
    return {"ok": True, "detail": run["message"]}


def _holds(state, want_hold, names):
    """Ubuntu's automatic updates held off (or let go) on each host that has them.
    A host whose install may still be running stays held (#1540)."""
    done = []
    installing = state.get("installing") or {}
    for name in names:
        if not want_hold and name in installing:
            continue
        auto = (host_os.stored(name) or {}).get("auto") or {}
        if auto.get("tool") != "unattended-upgrades" or bool(auto.get("held")) == want_hold:
            continue
        try:
            host_os.set_hold(name, want_hold)
            done.append(name)
        except Exception as error:
            print(f"OS updates: {name}: could not {'hold' if want_hold else 'release'} unattended-upgrades: "
                  f"{str(error)[:120]}", flush=True)
    return done


def _hold_round(now):
    """Before every step of a run: automatic updates held on every Ready host, so
    one that comes back at any point is caught, and a hold that failed or a host
    not read yet is tried again. A host already held costs no command. A run goes
    on installing ordinary fixes while a hold is retried. No drain may start
    until the holds have been verified on a fresh read.

    The tries are outside the lock, so Stop, a start and Save settings don't wait
    on a host that doesn't answer. That is safe because tick is the one place that
    moves a run, one step after another on the leader, and what a try found is
    written back to a fresh read of the state, for the same run only. A hold that
    lands after its run ended (a leader that moved meanwhile) is let go by the next
    tick, as with any hold a run leaves. The first host to fail ends the round."""
    with _lock:
        rollout = _load().get("rollout") or {}
    if rollout.get("status") != "running":
        return
    restarting = rollout.get("phase") == "restart"
    try:
        ready = sorted(name for name, item in _nodes().items() if _ready(item))
        if not ready:
            raise ValueError("Cannot identify the Ready hosts.")
    except Exception:
        if restarting:
            with _lock:
                state = _load()
                current = state.get("rollout") or {}
                if current.get("id") == rollout["id"] and current.get("phase") == "restart":
                    current["hold_unread"] = True
                    _save(state)
        return
    base = now or time.time()
    failed = {name: row for name, row in (rollout.get("hold_failed") or {}).items() if name in ready}
    # Those not failing first, so that a host that keeps failing doesn't keep them waiting.
    todo = [name for name in ready if name not in failed] + [name for name in ready if name in failed and base >= failed[name].get("retry_at", 0)]
    started, held, failure = clock(), [], None
    for name in todo:
        try:
            facts = host_os.read(name) if restarting else host_os.stored(name) or host_os.read(name)
            if restarting and (not facts or "auto" not in facts):
                raise ValueError("Cannot confirm automatic update settings.")
            auto = (facts or {}).get("auto") or {}
            if auto.get("tool") == "unattended-upgrades" and not auto.get("held"):
                host_os.set_hold(name, True)
                if restarting:
                    auto = host_os.read(name)["auto"]
                    if not auto.get("held"):
                        raise ValueError("The automatic update pause did not take effect.")
            if restarting and (auto.get("unconfirmed") or auto.get("tool") == "dnf-automatic"):
                raise ValueError("Cannot confirm automatic updates are paused.")
            held.append(name)
        except Exception as error:
            failure = (name, " ".join(str(error).split())[:200])
            print(f"OS updates: {name}: could not hold unattended-upgrades: {getattr(error, 'whole', failure[1])}", flush=True)
            break
    spent = clock() - started
    with _lock:
        state = _load()
        current = state.get("rollout") or {}
        if current.get("id") != rollout.get("id") or current.get("status") != "running":
            return
        before = json.dumps([current.get("held_hosts"), current.get("hold_failed") or {}, current.get("error_last")], sort_keys=True)
        current["held_hosts"] = _held_hosts(current) + [name for name in ready if name not in _held_hosts(current)]
        failed = {name: row for name, row in (current.get("hold_failed") or {}).items() if name in ready and name not in held}
        if failure:
            row = failed.setdefault(failure[0], {"since": base})
            row.update(error=failure[1], retry_at=base + int(spent) + HOLD_RETRY)
        if isinstance(current.get("error_last"), (int, float)):
            # Time here is not time the step's errors stopped: an error after a slow
            # try is the same streak, not "Homestead was down" (ERROR_GAP).
            current["error_last"] += spent
        for name, row in failed.items():
            if base + spent - row["since"] >= HOLD_NOTICE and not row.get("noted"):
                row["noted"] = True
                _alert({"key": f"os-update-hold:{current.get('id')}:{name}", "category": "degraded", "severity": "degraded", "event": True,
                        "title": f"Automatic updates could not be held on {name} during an OS update",
                        "body": f"{row['error']}. Homestead will not start another restart until it can confirm automatic updates are paused.",
                        "href": "/nodes"})
        current["hold_failed"] = failed
        cleared = restarting and current.pop("hold_unread", False)
        if cleared or json.dumps([current.get("held_hosts"), failed, current.get("error_last")], sort_keys=True) != before:
            _save(state)


def _left_installing(state, name, now):
    """name's install may go on after its run: held, and not started by a new run,
    until _install_round sees it has ended (#1540)."""
    state.setdefault("installing", {})[name] = {"since": int(now), "run": (state.get("rollout") or {}).get("id", "")}


def _install_round(now):
    """While no run goes, each host left installing is looked at again, at most
    every INSTALL_LOOK: once its install unit is no longer active, the install has
    ended, however it ended. A host that cannot be read stays, and waits twice as
    long after each failed look, up to INSTALL_LOOK_MAX. A host not Ready, or gone,
    stays too and is not looked at: each look is a helper pod that could wait a
    minute for nothing. The looks are outside the lock, as _hold_round's tries are."""
    now = now or time.time()
    state = _load()
    rows = state.get("installing") or {}
    if not rows or (state.get("rollout") or {}).get("status") == "running":
        return
    try:
        nodes = _nodes()
    except Exception:
        return    # the node list is read again next tick
    seen, ended = {}, []
    for name, row in sorted(rows.items()):
        if now - row.get("looked", 0) < row.get("wait", INSTALL_LOOK):
            continue
        seen[name] = {"since": row.get("since"), "run": row.get("run"), "unread": "", "wait": INSTALL_LOOK}
        if name not in nodes or not _ready(nodes[name]):
            continue
        try:
            if not host_os.upgrade_state(name).get("active"):
                ended.append(name)
        except Exception as error:
            seen[name]["unread"] = "unreachable"
            seen[name]["wait"] = min(INSTALL_LOOK_MAX, 2 * row.get("wait", INSTALL_LOOK))
            print(f"OS updates: {name}: whether its earlier install has ended could not be read: "
                  f"{' '.join(str(error).split())[:120]}", flush=True)
    if not seen:
        return
    with _lock:
        state = _load()
        rows = state.get("installing") or {}
        for name, look in seen.items():
            row = rows.get(name)
            if row is None or (row.get("since"), row.get("run")) != (look["since"], look["run"]):
                continue    # recorded again since this look began: the newer record stays
            if name in ended:
                rows.pop(name)
            else:
                row.update(looked=now, unread=look["unread"], wait=look["wait"])
        if rows:
            state["installing"] = rows
        else:
            state.pop("installing", None)
        _save(state)


def _alert(fact):
    """An alert for a person. It never stops what raised it."""
    try:
        ALERTS.note(fact)
    except Exception as error:
        print(f"OS updates: the alert was not raised: {str(error)[:120]}", flush=True)


# A host that needs a restart, with restarts off (the setting, or this run's
# own answer): its note, and the reason the summary gives.
NEEDS_RESTART = "It needs a restart, which this run does not do."
NOT_RESTARTING = "this run does not restart hosts"
# A first host whose wait ran on updates it installed that wait for a restart (restarts
# off): the job and the alert say so, so its passed wait does not read as a tested restart.
UNRESTARTED = " (installed, not restarted)"


def _soaked_unrestarted(rollout):
    return bool((rollout.get("soak") or {}).get("unrestarted"))


def _result(rollout, ok, note, **extra):
    waits = (rollout.get("node") or {}).get("kernel_waits")
    if ok and waits:
        note = f"{note.rstrip('.')}. The tested kernel update waits. {waits}"
    node = rollout.get("node") or {}
    if rollout.get("reviewed_security") and ok and extra.get("restart_needed"):
        # The operator approved packages only. No other host until this one has restarted.
        rollout["stop"] = True
    elif rollout.get("automatic") or rollout.get("reviewed_security"):
        if not ok or extra.get("restart_needed"):
            rollout.update(stop=True, failed=True)
        elif node.get("updates"):
            rollout["verify_security"] = {"name": node["name"], "since": node.get("security_since", time.time()), "wait": 0}
    rollout["results"].append({"node": node.get("name", ""), "ok": ok, "note": note,
                               "updates": node.get("updates", 0), "security": node.get("security", 0),
                               "restarted": node.get("restarted", False), **extra})
    rollout["index"] += 1
    rollout["phase"], rollout["node"] = "next", {}


def _uncordon(rollout):
    node = rollout.get("node") or {}
    # A cordon a person's maintenance put on since isn't the rollout's to take
    # off, and one it can't tell about stays.
    if node.get("cordoned_before") is False and node.get("name") and _in_maintenance(node["name"]) is False:
        set_cordon(node["name"], False)


def _in_maintenance(name):
    """Whether a person has this host in maintenance; None when that can't be
    read, which is not the same as no."""
    try:
        return bool(HISTORY.declared_for(name, strict=True))
    except Exception as error:
        print(f"OS updates: {name}: its maintenance could not be read: {str(error)[:120]}", flush=True)
        return None


def current_host():
    """The host a running rollout is working on now, or "". """
    rollout = _load().get("rollout") or {}
    return (rollout.get("node") or {}).get("name") or "" if rollout.get("status") == "running" else ""


def _not_in_maintenance(name):
    """Whether this host's turn may go on. An unread history raises: _failing
    waits it out for ERROR_LIMIT, then ends the rollout and lets go of the holds."""
    declared = _in_maintenance(name)
    if declared is None:
        raise ValueError(f"Whether {name} is in maintenance could not be read")
    return not declared


def _pending_kernel(facts):
    return facts.get("kernel_pending") or any(
        package.startswith(("linux-image-", "linux-modules-", "kernel-", "kernel.")) or package == "kernel"
        for package in (facts.get("reboot_for") or "").split())


def _ordinary_restart(rollout, node, name, config):
    """An ordinary OS update can encounter an image installed outside this run."""
    with VALIDATED.POLICY_LOCK.waiting():    # the run's own restart: it waits, a person's request is bounded
        policy = VALIDATED.settings()["host"]
        if rollout.get("kernel_policy", policy) != policy:
            raise ValueError("The kernel policy changed. Review the host restart again.")
        if policy == "validated":
            facts = host_os.read(name)
            staged = node.get("staged_kernel")
            if not facts or facts.get("upgrading"):
                raise ValueError(f"Cannot verify the update state on {name}. Check Host updates.")
            if staged:
                offer = KERNEL_COMBINATION.updates([name], live=True, restarting=name).get(name)
                package = f"linux-image-{staged['kernel']}={staged['version']}"
                if (staged != offer or not facts.get("kernel_pending") or facts.get("boot_kernel") != staged["kernel"]
                        or package not in facts.get("kernels", [])):
                    raise ValueError(f"Cannot verify the tested kernel on {name}. Review Host updates before restarting.")
            elif _pending_kernel(facts):
                raise ValueError(f"{name} has a pending kernel outside this update. Review the restart in Host updates.")
        if rollout.get("automatic"):
            facts = host_os.read(name)
            if _pending_kernel(facts) or facts.get("upgrading"):
                raise ValueError("Review the pending kernel or package installation before restarting.")
            return reboot(name, False, False)
        return reboot(name, config["one_copy"] or name in (rollout.get("one_copy_once") or ()), config["host_data"])


def step(state, now=None):
    """One step of the running rollout. Returns True when it moved."""
    now = now or time.time()
    rollout = state.get("rollout") or {}
    if rollout.get("status") != "running":
        return False
    config = settings(state)
    if rollout.get("restart"):
        config["reboot"] = rollout["restart"]
    phase, node = rollout["phase"], rollout.get("node") or {}
    if (rollout.get("automatic") or rollout.get("reviewed_security")) and not rollout.get("stop"):
        if phase == "next" and rollout.get("verify_security"):
            verdict, reason = CANARY.watch(rollout["verify_security"], now)
            if verdict == "wait":
                rollout["message"] = reason
                return False
            if verdict == "go":
                try:
                    AUTO.health(rollout.get("security_health"))
                except ValueError as error:
                    if now - rollout["verify_security"].setdefault("settling", now) < 20 * 60:
                        rollout["message"] = f"Waiting for recovery after security updates. {str(error)[:200]}"
                        return False
                    verdict, reason = "stop", str(error)[:300]
            rollout.pop("verify_security")
            if verdict != "go":
                rollout.update(stop=True, failed=True, security_error=reason)
        if phase in ("next", "check") and rollout["index"] < len(rollout["nodes"]) and not rollout.get("stop"):
            # Observe the first host immediately, even if the window has just closed.
            monitoring = (phase == "next" and rollout["index"] == 1 and rollout.get("canary")
                          and not rollout.get("canary_passed"))
            if not monitoring:
                try:
                    if rollout.get("hold_failed") or rollout.get("hold_unread"):
                        raise ValueError("Cannot verify that automatic OS updates are paused.")
                    if rollout.get("automatic") and not AUTO.open_now("security", rollout["automatic"], now):
                        rollout["message"] = AUTO.WAIT
                        return False
                except ValueError as error:
                    rollout.update(stop=True, failed=True, security_error=str(error), phase="next")
                    return True
    if rollout.get("move") and rollout.get("hold_failed") and phase in ("hold", "check"):
        rollout.update(stop=True, failed=True, phase="next", message="Could not pause automatic updates.")
        return True
    if phase == "hold":
        rollout["phase"] = "next"
        rollout["message"] = rollout.get("canary_fallback") or "Starting with " + rollout["nodes"][0]
        return True
    if phase == "canary":
        if rollout.get("stop"):
            rollout["phase"] = "next"
            return True
        # Consume once. A pending check or repair keeps the original wait in force.
        request = rollout.pop("skip_request", None)
        skip = False
        if request:
            review = _monitoring(state, now)
            skip = (0 <= now - request["at"] < 120 and review and request["token"] == review["token"]
                    and _active_job(rollout["id"]))
            rollout["last_skip_request"] = request["at"]
        if skip:
            verdict, words = CANARY.watch(rollout["soak"], now, skip_wait=True)
        else:
            verdict, words = CANARY.watch(rollout["soak"], now)
        if verdict == "go":
            rollout["canary_passed"], rollout["phase"] = True, "next"
            if skip:
                rollout["wait_skipped_at"] = int(now)
                first = rollout["results"][0]
                first["note"] = first.get("note", "").rstrip(".") + ". An administrator skipped the remaining monitoring time."
        elif verdict == "wait" and request:
            rollout["message"] = ("Monitoring continues. " + words)[:300]
            return False
        elif verdict == "stop":
            # A hold, not a host that broke: the run ends "stopped", the other hosts left as they are (#1527).
            rollout["stop"], rollout["phase"] = True, "next"
            rollout["canary_failed"] = words
        changed = rollout.get("message") != words
        rollout["message"] = words[:300]
        return verdict != "wait" or changed
    if phase == "next":
        # The canary updated and restarted: the other hosts wait for its soak.
        first = (rollout.get("results") or [{}])[0]
        if (rollout.get("canary") and rollout["index"] == 1 and len(rollout["nodes"]) > 1 and not rollout.get("stop")
                and not rollout.get("canary_passed") and first.get("node") == rollout["canary"] and first.get("ok")
                # Skipped only for the one-copy question: done, not restarted, and the run goes
                # on with the other hosts, no watch of a host that runs what it ran (#1696).
                and "one_copy" not in first):
            if first.get("restart_needed") and config["reboot"] == "when-needed":
                # Its updates wait for a restart that was not done: a day on what
                # it ran before tests nothing, so the run ends here and says why.
                rollout["stop"], rollout["canary_unrestarted"] = True, True
                return True
            rollout["phase"], rollout["soak"] = "canary", {"name": rollout["canary"], "since": now}
            if first.get("installed") and first.get("restart_needed") and not first.get("restarted"):
                # Restarts off: the wait is kept, but the host runs what it ran before the
                # updates it installed, so the job and the alert say so (W2 item 2, 11-5). A
                # host that was already up to date installed nothing, and reads as before.
                rollout["soak"]["unrestarted"] = True
            # The run's own wait: a setting changed since does not change it. A run saved
            # before #1652 has none, and its canary keeps a day (homestead_os_canary.wait_of).
            if rollout.get("soak_s") is not None:
                rollout["soak"]["wait"] = int(rollout["soak_s"])
            wait = CANARY.wait_of(rollout["soak"])
            if rollout.get("canary_credit") and not first.get("updates") and not first.get("restarted"):
                # A continued run whose first host already runs its updates: the
                # time it has run counts. Alerts still count from now.
                rollout["soak"]["credit"] = rollout["canary_credit"]
            rollout["message"] = (f"{rollout['canary']} is the canary{UNRESTARTED if rollout['soak'].get('unrestarted') else ''}: "
                                  "the other hosts follow "
                                  + (f"after {CANARY.span(wait)} of it passing" if wait else "once it passes its checks"))
            return True
        if rollout.get("stop") or rollout["index"] >= len(rollout["nodes"]):
            return _finish(state, rollout, now)
        name = rollout["nodes"][rollout["index"]]
        item = _nodes().get(name)
        rollout["node"] = {"name": name, "attempts": 0}
        if not item or not _ready(item):
            _result(rollout, False, "not Ready, so left alone")
            return True
        if not _not_in_maintenance(name):
            _result(rollout, False, "in maintenance, so left alone")
            return True
        guard = _upgrade_guard()
        if guard:
            _result(rollout, False, guard)
            rollout.update(stop=True, failed=True)
            return True
        rollout["node"]["cordoned_before"] = bool((item.get("spec") or {}).get("unschedulable"))
        rollout["phase"], rollout["message"] = "check", f"Refreshing the package lists on {name}"
        return True
    name = node["name"]
    if phase == "starting-security":
        _left_installing(state, name, now)
        _result(rollout, False, "A security update was interrupted. Check the host before trying again.")
        return True
    if phase == "staging-kernel":
        # A lost reply cannot authorize a second launch.
        _left_installing(state, name, now)
        _result(rollout, False, "Kernel installation was interrupted. Check Host updates before reviewing again.")
        rollout["stop"], rollout["failed"] = True, True
        return True
    if phase == "check":
        facts = host_os.read(name, refresh=True)
        if rollout.get("automatic") or rollout.get("reviewed_security"):
            try:
                packages = AUTO.security_packages(name, facts)
                if rollout.get("reviewed_security") and sorted(packages) != rollout["reviewed_security"].get(name):
                    raise ValueError(f"Security packages changed on {name}. Review the new list in Host updates.")
                if not packages:
                    _result(rollout, True, "No security updates are waiting.")
                    return True
                if problem := CANARY.checks(name):
                    raise ValueError(problem)
                rollout["security_health"] = AUTO.health(rollout.get("security_health"))
                node.update(updates=len(packages), security=len(packages), since=now, security_since=now)
                rollout["phase"] = "starting-security"
                _write_ahead(state)
                host_os.start_security(name, facts, node, rollout)
            except Exception as error:
                _result(rollout, False, str(error)[:NOTE_LIMIT])
                return True
            rollout.update(phase="installing", message=f"Installing security updates on {name}.")
            return True
        if facts.get("upgrading"):
            # An install Homestead is not following: upgrade_begin would refuse it (#1540).
            _left_installing(state, name, now)
            _result(rollout, False, f"an earlier install is still running, so left alone. See {host_os.LOG} there")
            return True
        if rollout.get("move"):
            if rollout.get("stop"):
                _result(rollout, False, "Stopped before installing the kernel.")
                rollout["failed"] = True
                return True
            rollout["phase"] = "staging-kernel"
            _write_ahead(state)
            try:
                host_os.stage_move_kernel(name, facts, rollout)
            except Exception as error:
                _result(rollout, False, str(error)[:NOTE_LIMIT])
                rollout["stop"], rollout["failed"] = True, True
                return True
            node.update(updates=1, security=0, since=now)
            rollout.update(phase="installing", message=f"Installing kernel {node['staged_kernel']['kernel']} on {name}")
            return True
        if "reviewed_kernels" in rollout:
            node["reviewed_kernel"] = rollout["reviewed_kernels"].get(name, {})
        candidate = KERNEL_COMBINATION.updates([name], fresh=True).get(name, {})
        if "reviewed_kernels" not in rollout:
            # "": a run an older release started, which goes on as it began.
            candidate, waits = KERNEL_COMBINATION.unreviewed(candidate, rollout.get("kernel_rule", ""))
            if waits:
                node["kernel_waits"] = waits
        facts = PACKAGE_POLICY.inventory(facts, validated=bool(candidate), offer=candidate)
        node.update(updates=len(facts.get("updates") or []), security=facts.get("security", 0))
        if node["updates"] or candidate.get("kernel") or node.get("reviewed_kernel"):
            # The run's own step (retried): it waits for a platform change rather
            # than failing on the bound a person's request has.
            node["reviewed_policy"], node["retried"] = rollout.get("kernel_policy", "validated"), True
            node["kernel_rule"] = rollout.get("kernel_rule", "")
            try:
                host_os.upgrade_begin(name, facts, node)
            finally:
                node.pop("reviewed_policy", None)
                node.pop("retried", None)
                node.pop("kernel_rule", None)
            rollout["phase"], node["since"] = "installing", now
            rollout["message"] = f"Installing {node['updates']} update{'s' if node['updates'] != 1 else ''} on {name}"
        elif facts.get("reboot") and config["reboot"] == "when-needed":
            rollout["phase"], rollout["message"] = "restart", f"{name} is up to date, and needs a restart"
        elif facts.get("reboot"):
            _result(rollout, True, "Up to date. " + NEEDS_RESTART, restart_needed=True)
        else:
            _result(rollout, True, "up to date")
        return True
    if phase == "installing":
        looked = node.get("looked")
        if (isinstance(looked, (int, float)) and 0 <= now - looked < RUN_LOOK
                and now - node.get("since", now) <= INSTALL_LIMIT):
            return False
        node["looked"] = now
        # A launch that timed out is read only by its own id: an older result
        # on the host must not move the rollout on to a restart.
        state_now = host_os.upgrade_state(name, **({"run": node.get("run", "")} if node.get("unconfirmed") or rollout.get("move") else {}))
        if not state_now["running"]:
            host_os.upgrade_done(name, node)
            node.pop("looked", None)
        if state_now["running"]:
            # Moved only when what it says changed: tick takes another step
            # straight away while one moves, and here that is another look.
            said = (rollout.get("message"), rollout.get("output"))
            if now - node.get("since", now) > INSTALL_LIMIT:
                # Its install is in a state no one knows: failed, as an install that stopped with an error is (#1530).
                _left_installing(state, name, now)
                _result(rollout, False, f"updates did not finish within two hours. See {host_os.LOG} there")
                rollout["stop"], rollout["failed"] = True, True
                return True
            if node.get("unconfirmed") and not state_now.get("active"):
                # The log's last line may be an earlier install's.
                rollout["message"] = (f"{name} needs attention: the update launch did not finish within "
                                      f"{node['unconfirmed']:g} seconds, so Homestead cannot tell whether it started. "
                                      f"{name} stays held while Homestead looks for its result. If there is none within two "
                                      f"hours, the rollout stops. Check {host_os.LOG} on {name}.")
            elif state_now.get("last"):
                # The host's line goes to the job's Log (status), not to the job list.
                rollout["output"] = [OPS.plain_message(f"{name} said {state_now['last']}")[:240]]
                rollout["message"] = (f"Installing kernel updates on {name}." if rollout.get("move") else
                                      f"Installing updates on {name}. Its latest output is in the job's Log, under Jobs.")
            else:
                rollout["message"] = f"Installing updates on {name}"
            return said != (rollout.get("message"), rollout.get("output"))
        if state_now.get("code") not in ("0", 0):
            _result(rollout, False, f"the package manager stopped with code {state_now.get('code')}. "
                                    f"Its output is in {host_os.LOG} there")
            rollout["stop"], rollout["failed"] = True, True
            return True
        facts = host_os.read(name)
        if facts.get("reboot") and config["reboot"] == "when-needed":
            rollout["phase"], rollout["message"] = "restart", f"Updates are installed on {name}. Restarting it."
        elif facts.get("reboot"):
            _result(rollout, True, "Updates installed. " + NEEDS_RESTART, restart_needed=True, installed=True)
        else:
            _result(rollout, True, "updates installed")
        return True
    if phase == "restart":
        # The restart runs its drain from here, and Homestead itself may be
        # drained off the host mid-way. The job it started carries on under
        # another replica, so a new leader takes that job up rather than
        # asking for a second restart, which the cordoned host would refuse.
        existing = power_job(name, rollout.get("started", 0)) if power_job else ""
        if existing:
            node["op"] = existing
            node.pop("waiting", None)
            node.pop("wait_why", None)
            rollout["phase"], node["since"] = "restarting", now
            rollout["message"] = f"Draining and restarting {name}"
            return True
        if rollout.get("hold_failed") or rollout.get("hold_unread"):
            peers = ", ".join(sorted(rollout.get("hold_failed") or {})) or "all hosts"
            _uncordon(rollout)
            _result(rollout, False, f"Cannot confirm automatic updates are paused on {peers}. Review the restart.",
                    restart_needed=True)
            rollout.update(stop=True, failed=True)
            return True
        if rollout.get("stop") and node.get("waiting"):
            # Stop during a wait ends the run at once (Andreas, 5 Nov): nobody asked
            # for this host to restart later by itself, even if what held it clears.
            return _stopped_waiting(rollout, node.get("wait_why") or "")
        # A person may have declared maintenance since this host's turn began.
        if not _not_in_maintenance(name):
            _result(rollout, True, "in maintenance, so not restarted", restart_needed=True)
            return True
        guard = _upgrade_guard()
        if guard:
            _uncordon(rollout)
            _result(rollout, False, guard, restart_needed=True)
            rollout.update(stop=True, failed=True)
            return True
        node["attempts"] = node.get("attempts", 0) + 1
        try:
            if rollout.get("move"):
                import homestead_move_kernel as MOVE
                with VALIDATED.POLICY_LOCK.waiting():    # the run's own restart: it waits, a person's request is bounded
                    # A Stop that came while this waited for the lock is read from the file
                    # (an atomic replace, so no OS update lock is taken inside this one).
                    stored = _load().get("rollout") or {}
                    if rollout.get("stop") or (stored.get("id") == rollout.get("id") and stored.get("stop")):
                        return _stopped_waiting(rollout, "Stopped before the kernel restart.")
                    staged = MOVE.authorize(rollout, name, restarting=True)
                    facts = host_os.read(name)
                    package = f"linux-image-{staged['kernel']}={staged['version']}"
                    if (staged != node.get("staged_kernel") or not facts.get("kernel_pending")
                            or facts.get("boot_kernel") != staged["kernel"]
                            or package not in facts.get("kernels", [])):
                        raise ValueError(f"Cannot verify the reviewed kernel package on {name}.")
                    copies = staged.get("reviewed_copies")
                    try:
                        downtime = staged.get("reviewed_downtime")
                        node["op"] = reboot(name, False, **({"reviewed_copies": copies} if copies else {}),
                                            **({"reviewed_downtime": downtime} if downtime else {}))
                    except DRAIN_BLOCKERS.AsksOneCopy as error:
                        # A move never takes the one-copy setting: copies its review did not
                        # pin are a change since then, not a question for Settings (#1696).
                        raise ValueError("The volumes affected by this restart changed. Review the move again.") from error
            else:
                node["op"] = _ordinary_restart(rollout, node, name, config)
        except Exception as error:
            wait_why = str(error)[:NOTE_LIMIT]
            if _transient(error) and now - node.setdefault("busy_since", now) < TRANSIENT_WAIT:
                if rollout.get("stop"):
                    return _stopped_waiting(rollout, wait_why)
                node["attempts"] -= 1
                node["waiting"], node["wait_why"] = True, wait_why
                rollout["message"] = (f"Another platform or kernel change is running, so restarting {name} is tried again."
                                      if _policy_busy(error) else
                                      f"The Kubernetes API is busy ({str(error)[:60]}), so restarting {name} is tried again.")
                return True
            parts = {}
            for part in getattr(error, "reasons", None) or []:
                parts.setdefault(part.get("kind"), part)
            # A copy rebuilding is waited for until it has finished; the rest that
            # may clear by itself up to 15 minutes (#1696).
            limit = REBUILD_WAIT if "rebuilding" in parts else COPIES_WAIT
            if isinstance(error, DRAIN_BLOCKERS.MayClear) and now - node.setdefault("copies_since", now) < limit:
                if rollout.get("stop"):
                    return _stopped_waiting(rollout, wait_why)
                node["waiting"], node["wait_why"] = True, wait_why
                # Copies on the hosts restarted before are still rebuilding, or a
                # read or Longhorn may answer soon: wait rather than leave this
                # host for a person. Once a tick: the review is many reads.
                node["attempts"] -= 1
                elapsed = int((now - node["copies_since"]) // 60)
                rollout["message"] = _waiting_words(name, parts, error, elapsed, limit // 60)
                return False
            if isinstance(error, DRAIN_BLOCKERS.AsksOneCopy):
                # Nothing to wait for: the host keeps its updates, the run goes on,
                # and the summary and an alert say how to allow it (#1696).
                left = parts.get("one-copy-left") or {}
                _uncordon(rollout)
                _result(rollout, True, f"updates installed, but not restarted: {_one_copy_why(left)}", restart_needed=True,
                        one_copy=list(left.get("names") or []))
                return True
            # Refused by the review, or stopped before power was sent: the
            # host keeps its updates and waits for someone.
            _uncordon(rollout)
            _result(rollout, True, f"updates installed, but the restart was not done: {str(error)[:NOTE_LIMIT]}", restart_needed=True)
            return True
        node.pop("waiting", None)
        node.pop("wait_why", None)
        rollout["phase"], node["since"] = "restarting", now
        rollout["message"] = f"Draining and restarting {name}"
        return True
    if phase == "restarting":
        item = operation(node.get("op")) or {}
        status = item.get("status")
        if status == "succeeded":
            staged = node.get("staged_kernel")
            if staged:
                facts = host_os.read(name)
                if (facts.get("kernel"), facts.get("kernel_package_version")) != (staged["kernel"], staged["version"]):
                    _result(rollout, False, f"{name} restarted on a different kernel than the reviewed package {staged['version']}")
                    rollout["stop"], rollout["failed"] = True, True
                    return True
            _uncordon(rollout)
            node["restarted"] = True
            _result(rollout, True, "updates installed and restarted")
            return True
        if status == "cancelled":
            # A person cancelled the restart before it was sent (#1736): the host keeps its
            # updates and waits for someone, as when the review refuses it. Never tried again.
            _uncordon(rollout)
            _result(rollout, True, f"updates installed, but the restart was not done: {(item.get('message') or '')[:NOTE_LIMIT]}",
                    restart_needed=True)
            return True
        if status == "failed" or not item:
            message = item.get("message") or "its restart job is gone"
            # The power job's words for "nothing reached the host", old and new.
            if any(words in message.lower() for words in ("nothing was sent", "stopped before the restart or shutdown was sent",
                                                          "power was not sent", "stopped before power was sent")):
                if node.get("attempts", 0) < 2:
                    # Homestead itself was likely drained off it mid-way.
                    rollout["phase"], rollout["message"] = "restart", f"Restarting {name} again ({message[:80]})"
                    return True
            _result(rollout, False, f"restart did not complete: {message[:220]}")
            rollout["stop"], rollout["failed"] = True, True
            return True
        if now - node.get("since", now) > RESTART_LIMIT:
            _result(rollout, False, "the restart was not confirmed within 45 minutes. It is left cordoned")
            rollout["stop"], rollout["failed"] = True, True
            return True
        rollout["message"] = (f"Restarting {name}. {item['message']}" if item.get("message") else f"Restarting {name}")[:200]
        return False
    return False


def _waiting_words(name, parts, error, elapsed, limit):
    """What a host waiting for its restart waits for, said as it is (#1696): the
    volumes and their progress while copies rebuild, the volumes Longhorn has to
    rebuild, or the review's own words. Then the time so far and what the end of
    the wait means (#1706): the host stays online and needs a manual restart."""
    if "rebuilding" in parts:
        what = f"Restarting {name} waits for copies to finish rebuilding: " + ", ".join(parts["rebuilding"].get("names") or [])
    elif "copies-missing" in parts:
        what = (f"Restarting {name} waits up to 15 minutes for Longhorn to rebuild copies of "
                + ", ".join(parts["copies-missing"].get("names") or []))
    else:
        what = f"Restarting {name} is waiting up to 15 minutes ({str(error)[:160]})"
    return (f"{what}. {elapsed} of {limit} minutes elapsed. If it is still held up then, "
            f"{name} will stay online and need a manual restart.")


def _one_copy_why(part):
    count, names = part.get("count") or len(part.get("names") or []), part.get("names") or []
    return (f"restarting it leaves {count} volume{'' if count == 1 else 's'} on one healthy copy until it is back"
            + (f" ({', '.join(names)}{', and more' if count > len(names) else ''})" if names else ""))


# What a host left for a one-copy restart needs, in the run's summary (#1696).
ONE_COPY_NEXT = "allow one-copy restarts under Settings on the OS updates card, or restart {} from Host actions"


def _stopped_waiting(rollout, why):
    """Stop arrived while a host waited for its restart: it keeps what it installed
    and waits for a person, and the run ends without restarting it."""
    _uncordon(rollout)
    rollout["stopped_waiting"] = True
    _result(rollout, True, f"updates installed, but the restart was not done. It stopped while waiting: {why}", restart_needed=True)
    return True


def _held_hosts(rollout):
    """The hosts this run holds. A run saved before it held them all has its own."""
    return rollout.get("held_hosts") or rollout["nodes"]


def _move_holds(now):
    """Keep automatic OS changes paused between reviewed restarts, including the first-host wait."""
    try:
        jobs = OPS.stored()
    except (OSError, SHARED.Unreadable):
        # Retain an existing move's holds until its approval can be checked.
        return True
    for job in jobs:
        if job["kind"] != "combination-move" or job["status"] in OPS.TERMINAL:
            continue
        ref = job["ref"]
        if (ref.get("approved") and ref.get("stage") in ("ready", "dispatching", "waiting", "observing")
                and ref.get("deadline", 0) > now and ref.get("plan", {}).get("first_host")
                and any(s["part"] == "kernel" for s in ref["plan"]["steps"][ref["idx"]:])):
            return True
    return False


def _finish(state, rollout, now):
    if not AUTO.view(state)["security"] and settings(state)["manage"] != "homestead" and not (rollout.get("move") and _move_holds(now)):
        _holds(state, False, _held_hosts(rollout))
    results = rollout["results"]
    if rollout.get("move") and not (len(results) == 1 and results[0]["ok"] and results[0].get("restarted")):
        rollout["failed"] = True
    restarted = sum(1 for r in results if r.get("restarted"))
    waiting = [r for r in results if r.get("restart_needed")]
    rollout["status"] = "failed" if rollout.get("failed") else "stopped" if rollout.get("stop") and \
        (rollout["index"] < len(rollout["nodes"]) or rollout.get("stopped_waiting")) else "succeeded"
    rollout["finished"] = int(now)
    # A host left alone or that failed is not done (#1530); the last that failed is named below.
    done = sum(1 for r in results if r["ok"])
    words = [f"{done} host{'s' if done != 1 else ''} done", f"{restarted} restarted"]
    if rollout.get("wait_skipped_at"):
        words.append("an administrator skipped the remaining monitoring time")
    if rollout.get("canary_failed"):
        # What happened to which host, first (#1527): the canary is the one host done.
        first = results[0] if results else {}
        why = rollout["canary_failed"]
        how = ", and restarted" if first.get("restarted") else UNRESTARTED if _soaked_unrestarted(rollout) else ""
        words = [f"{rollout['canary']} was updated first{how}, "
                 f"then its check stopped the update. {why[:1].upper()}{why[1:]}"]
    elif rollout.get("canary_unrestarted"):
        words = [f"{rollout['canary']} was updated first but not restarted, so the update stopped there and the other "
                 f"hosts were left as they are. They follow only once {rollout['canary']} has run its updates"
                 + (f" for {CANARY.span(wait)}" if (wait := CANARY.wait_s(rollout.get('soak_s'))) else " and passed its checks")]
    if rollout.get("canary_passed") and _soaked_unrestarted(rollout):
        words.append(f"{rollout['canary']} went first{UNRESTARTED}")
    if (rollout.get("canary_passed") or rollout.get("canary_failed")) and _soaked_unrestarted(rollout):
        # Named once: the words above already say it waits for a restart.
        waiting = [r for r in waiting if r["node"] != rollout["canary"]]
    one_copy = [r for r in waiting if "one_copy" in r]
    if one_copy:
        named = [r["node"] for r in one_copy]
        words.append(f"{_and(named)} need{'s' if len(named) == 1 else ''} a restart: "
                     + ONE_COPY_NEXT.format("it" if len(named) == 1 else "them"))
    waiting = [r for r in waiting if "one_copy" not in r]
    if waiting:
        # Why the first was not restarted - the review's reason - so the job
        # says what to fix, not only who waits.
        note = waiting[0]["note"]
        why = NOT_RESTARTING if note.endswith(NEEDS_RESTART) else next(
            (note.split(marker, 1)[1] for marker in ("restart was not done: ", "restart was not done. ", "restart not done: ")
             if marker in note), note)
        named = ", ".join(r["node"] for r in waiting)
        words.append(f"needing a restart: {named} ({why if len(waiting) == 1 else waiting[0]['node'] + ': ' + why})")
    failed = [r for r in results if not r["ok"]]
    if failed:
        words.append(f"{failed[-1]['node']}: {failed[-1]['note']}")
    for name, row in sorted((rollout.get("hold_failed") or {}).items()):
        words.append(f"automatic updates could not be held on {name} ({row.get('error')})")
    if rollout.get("security_error"):
        words.append(rollout["security_error"])
    rollout["message"] = "; ".join(words)
    if rollout.get("automatic") and AUTO.view(state)["revision"] == rollout["automatic"]:
        blocked = rollout["status"] != "succeeded"
        state["automatic"].update(message=rollout["message"], attention=blocked, security_blocked=blocked)
        if blocked:
            _alert({"key": "os-update-security:" + rollout["id"], "category": "updates", "severity": "degraded",
                    "event": True, "title": "Security updates stopped", "body": rollout["message"],
                    "href": "/settings?tab=updates#settingsHostUpdates"})
    rollout["phase"] = "done"
    state["last_rollout"] = {k: rollout.get(k) for k in ("id", "status", "finished", "message", "reason", "nodes", "index")}
    return True


def _failing(state, error, now=None):
    """A step raised. Waited out for ERROR_LIMIT (INSTALL_LIMIT while a host
    installs); after that the host being
    updated is marked failed with the error and the rollout ends, which lets go
    of the hosts' automatic-update holds and lets a new rollout start. What
    may still be going on is left alone: a host still installing keeps its own
    hold, which lapses by itself, and a host being restarted stays cordoned."""
    now = now or time.time()
    rollout = state.get("rollout") or {}
    text = " ".join(str(error).split())[:200]
    if getattr(error, "output", None):
        # What the host printed goes to the job's Log (job_status), not to the job list.
        name = (rollout.get("node") or {}).get("name") or "the host"
        rollout["output"] = [OPS.plain_message(f"{name} said {line}")[:240] for line in error.output]
        text += ". The host's output is in the job's Log"
    since, last = rollout.get("error_since"), rollout.get("error_last", rollout.get("error_since"))
    if (not isinstance(since, (int, float)) or not isinstance(last, (int, float))
            or since > now or last > now or now - last > ERROR_GAP):
        since = now   # the first error, a clock behind, or Homestead was down: a new streak
    rollout["error_since"], rollout["error_last"] = since, now
    phase = rollout.get("phase")
    # A host installing gets its install time, as a lone host-os job does.
    limit = INSTALL_LIMIT if phase == "installing" else ERROR_LIMIT
    if now - since <= limit or rollout.get("status") != "running":
        rollout["message"] = f"The rollout is waiting and tries again. {text[:1].upper()}{text[1:]}."
        return False
    if phase == "installing" and (rollout.get("node") or {}).get("name"):
        # Its install was started, so it may still be running (#1540).
        _left_installing(state, (rollout.get("node") or {}).get("name"), now)
    left = (". Its updates may still be installing" if phase == "installing" else
            ". It is left cordoned" if phase in ("restart", "restarting") else "")
    _result(rollout, False, f"no answer for {limit // 60} min: {text}{left}")
    rollout["stop"], rollout["failed"] = True, True
    rollout.pop("error_since", None)
    rollout.pop("error_last", None)
    return _finish(state, rollout, now)


def _in_the_way():
    """The job that would refuse a rollout's job, named, or "". Asked without
    making anything, one job at a time so that the answer can name it, so a
    window can look every few minutes at the cost of one read."""
    conflicts = OPS.CONFLICTS.get("os-rollout")
    ref = {"rollout": "window"}
    for item in OPS.stored():
        if item.get("kind") == "container-rebalance" and item.get("status") not in OPS.TERMINAL:
            return f"{item.get('title') or item.get('kind')} is running"
        try:
            why = conflicts([item], "os-rollout", ref, None) if conflicts else ""
            if not why:
                STORAGE_CONFLICTS.require_clear([item], "os-rollout", ref)
        except ValueError as error:
            why = str(error)
        if why:
            return f"{item.get('title') or item.get('kind')} is in the way ({why})"
    return ""


def _open_window(state, now):
    """The weekly window is open: start, or say why not. A skip is kept beside
    Last run until a window or an update of every host runs, into later weeks
    too, and each window that is skipped raises one alert."""
    skip = state.get("window_skip") or {}
    if now - skip.get("last_try", 0) < WINDOW_RETRY:
        return
    blip = False
    try:
        why = _in_the_way()
    except Exception as error:
        why, blip = f"the job list could not be read: {str(error)[:200]}", True
    if not why:
        try:
            start("schedule", now)
            return
        except ValueError as error:
            why = str(error)
        except Exception as error:    # a read that failed, say: the next look may run
            why, blip = f"Homestead could not start it: {str(error)[:200]}", True
    print(f"OS updates: the window opened but {why}", flush=True)
    new_window = now - skip.get("first", 0) > 20 * 3600
    alerted = skip.get("alerted", False) and not new_window
    with _lock:
        fresh = _load()
        fresh["window_skip"] = {"why": why[:400], "first": int(now if new_window else skip["first"]), "last_try": int(now),
                                "blip": blip, "alerted": alerted or not blip}
        _save(fresh)
    if not alerted and not blip:
        _window_alert(fresh["window_skip"])


def _window_alert(skip):
    _alert({"key": f"os-update-window:{skip['first']}", "category": "degraded", "severity": "degraded", "event": True,
            "title": "The weekly OS update window is being skipped",
            "body": f"{skip['why']}. It looks again every {WINDOW_RETRY // 60} minutes until its hour ends, then in its next window.",
            "href": "/nodes"})


def _window_lost(state, now):
    """The window's hour ended on a read that kept failing: that was no blip after all."""
    skip = state.get("window_skip") or {}
    if not skip.get("blip") or due(state, now):
        return
    with _lock:
        fresh = _load()
        current = fresh.get("window_skip") or {}
        if not current.get("blip"):
            return
        current["blip"], alert, current["alerted"] = False, not current.get("alerted"), True
        _save(fresh)
    if alert:
        _window_alert(current)


def _same_step(before, fresh):
    """Whether fresh still holds the step that was taken from before: the same run,
    running, at the same phase and host, with no step written since (another leader
    for a moment can go restart, restarting, restart again). Stop, Save settings and
    the hold round change none of these."""
    def where(state):
        rollout = state.get("rollout") or {}
        return (rollout.get("id"), rollout.get("status"), rollout.get("phase"), (rollout.get("node") or {}).get("name"),
                rollout.get("steps_written", 0))
    return where(before) == where(fresh)


def _merged(before, mine, fresh):
    """The step's changes (mine against before) on top of fresh: what someone
    else changed meanwhile and the step did not (a Stop, the settings) stays."""
    def merge(old, new, now):
        out = dict(now)
        for key in set(old) | set(new):
            if key in new and (key not in old or new[key] != old[key]):
                out[key] = new[key]
            elif key not in new and key in old:
                out.pop(key, None)
        return out
    state = merge(before, mine, fresh)
    if isinstance(mine.get("rollout"), dict) and isinstance(fresh.get("rollout"), dict):
        state["rollout"] = merge(before.get("rollout") or {}, mine["rollout"], fresh["rollout"])
    return state


# The step tick() is running on this thread: the state it was taken from, which a
# write ahead (_write_ahead) moves on so the step's own write is not read as another's.
_TICK = threading.local()


class _Moved(Exception):
    """Another leader moved the run before the step could write ahead: the step stops there."""


def _sync(target, source):
    """target made equal to source in place, keeping the nested dicts a step holds."""
    for key in list(target):
        if key not in source:
            del target[key]
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _sync(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


def _write_ahead(state):
    """Save the step's state now, before something that must not happen twice
    (#1767's kernel launch). Inside tick() it goes through the same locked
    compare-and-merge as the step's write-back, which then starts from it; a run
    another leader moved meanwhile raises _Moved, before anything is launched.
    Never called with POLICY_LOCK held: that lock is taken after this one."""
    before = getattr(_TICK, "before", None)
    with _lock:
        if before is None:
            _save(state)
            return
        fresh = _load()
        if not _same_step(before, fresh):
            raise _Moved()
        merged = _merged(before, state, fresh)
        if isinstance(merged.get("rollout"), dict):
            merged["rollout"]["steps_written"] = (before.get("rollout") or {}).get("steps_written", 0) + 1
        _save(merged)
    _sync(state, merged)
    _TICK.before = copy.deepcopy(merged)


def tick(now=None):
    """Keep holds as the settings say, start a due window, move a rollout on."""
    p = platform() or {}
    if p.get("harvester") or p.get("distribution") not in ("k3s", "rke2"):
        return None
    _install_round(now)
    with _lock:
        state = _load()
        running = (state.get("rollout") or {}).get("status") == "running"
        config = settings(state)
        if not running:
            ready = [name for name, item in _nodes().items() if _ready(item)]
            between_hosts = bool((state.get("rollout") or {}).get("move")) and _move_holds(now or time.time())
            _holds(state, config["manage"] == "homestead" or AUTO.view(state)["security"] or between_hosts, ready)
        _save(state)
    if not running and due(state, now):
        _open_window(state, now or time.time())
    elif not running:
        _window_lost(state, now)
    moved = False
    for _ in range(4):
        _hold_round(now)
        # The step's host work (a package-list refresh, a look at an install, a
        # restart's review) is outside the lock, so Stop, Save settings and Start
        # never wait on a host, as _hold_round's tries don't. Its result is
        # written to a fresh read, for the same step of the same run only.
        with _lock:
            state = _load()
        _TICK.before = copy.deepcopy(state)
        try:
            advanced = step(state, now)
            for key in ("error_since", "error_last"):
                (state.get("rollout") or {}).pop(key, None)
        except _Moved:
            with _lock:
                state = _load()
            break    # another tick moved this run before the step wrote ahead: its state stands
        except Exception as error:
            advanced = _failing(state, error, now)
        finally:
            before = _TICK.before
            _TICK.before = None
        with _lock:
            fresh = _load()
            if not _same_step(before, fresh):
                state = fresh
                break    # another tick (a new leader) moved this run meanwhile: its state stands
            state = _merged(before, state, fresh)
            if isinstance(state.get("rollout"), dict):
                state["rollout"]["steps_written"] = (before.get("rollout") or {}).get("steps_written", 0) + 1
            _save(state)
        moved = moved or advanced
        if not advanced:
            break
    return (state.get("rollout") or {}) if moved else None


# A stopped run is over, so its job has to end: "stopped" is no job status (OPS.TERMINAL),
# and a job that doesn't end holds up what waits for os-rollout jobs. It stays "stopped"
# on the run itself, which the OS updates dialog shows.
JOB_STATUS = {"stopped": "cancelled"}


def status(item):
    """The job-tray line for a rollout: (status, progress, message)."""
    rollout = _load().get("rollout") or {}
    if rollout.get("id") != (item.get("ref") or {}).get("rollout"):
        last = _load().get("last_rollout") or {}
        if last.get("id") == (item.get("ref") or {}).get("rollout"):
            return JOB_STATUS.get(last.get("status"), last.get("status") or "succeeded"), _progress(last), last.get("message") or ""
        return "failed", item.get("progress", 0), "this rollout's record is gone"
    return JOB_STATUS.get(rollout.get("status"), rollout.get("status", "running")), _progress(rollout), rollout.get("message", "")


def _progress(rollout):
    """The share of the run's hosts reached: under 100 while it runs; for a stopped
    run, not a full bar for hosts it left alone (#1527); 100 for any other end."""
    total = max(1, len(rollout.get("nodes") or []))
    share = int((rollout.get("index") or 0) * 100 / total)
    status = rollout.get("status", "running")
    return min(99, share) if status == "running" else share if status == "stopped" and "index" in rollout else 100


def _and(names):
    """Names as a sentence lists them: "a", "a and b", "a, b and c"."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}" if names else ""


def alert_facts():
    """A run its first host's check stopped, as an alert (#1527), and a run that
    left hosts unrestarted for a one-copy restart (#1696), each until a new run
    starts or its job is dismissed. Raised after the run ended or stopped, and
    gone once a new run begins, so never new during that run's check
    (homestead_os_canary)."""
    rollout = _load().get("rollout") or {}
    stopped = rollout.get("status") == "stopped" and (rollout.get("canary_failed") or rollout.get("canary_unrestarted"))
    one_copy = [r["node"] for r in rollout.get("results") or [] if "one_copy" in r and r.get("restart_needed")]
    if rollout.get("status") in (None, "running") or not (stopped or one_copy):
        return []
    # Its job, found by its ref: start() saves the run before the job is made.
    job = next((item.get("id") for item in OPS.stored() if item.get("kind") == "os-rollout"
                and (item.get("ref") or {}).get("rollout") == rollout.get("id")), "")
    if not job:
        return []    # its job was dismissed
    if not stopped:
        return [_one_copy_fact(rollout, one_copy)]
    canary, left = rollout["canary"], [n for n in rollout["nodes"][rollout.get("index") or 0:] if n != rollout["canary"]]
    found = f"found a problem during its {'day' if CANARY.wait_s(rollout.get('soak_s')) == CANARY.SOAK else 'wait'}"
    why = (f"{canary} was updated but not restarted" if rollout.get("canary_unrestarted")
           else f"The check of {canary}{UNRESTARTED} {found}" if _soaked_unrestarted(rollout)
           else f"{canary}'s check {found}")
    return [{"key": f"os-update-stopped:{rollout.get('id')}", "category": "degraded", "severity": "degraded",
             "title": "An OS update stopped after its first host",
             "resolved": "The stopped OS update no longer needs attention",
             "body": (f"{why}, so {_and(left) or 'the other hosts'} {'was' if len(left) == 1 else 'were'} not updated. "
                      "Continue the update shows what holds it now and finishes it. Dismissing its job clears this alert."),
             # The run's own words, whole: the bell shows them behind More (homestead_alerts keeps the field).
             "more": f"{rollout.get('message') or rollout.get('canary_failed') or ''}.",
             "href": "/nodes?panel=os-updates"}]


def _one_copy_fact(rollout, names):
    """The question a run with nobody there could not ask (#1696), as an alert: OS
    updates offers Allow this time and Always allow for these hosts."""
    one = len(names) == 1
    return {"key": f"os-update-one-copy:{rollout.get('id')}", "category": "degraded", "severity": "degraded",
            "title": f"An OS update did not restart {names[0] if one else f'{len(names)} hosts'}",
            "resolved": "The OS update's one-copy restart no longer needs attention",
            "body": (f"Restarting {'it' if one else 'them'} leaves volumes on one healthy copy until {'it is' if one else 'they are'} back. "
                     "Open OS updates to allow it this time or always. The setting is under Settings on the OS updates card."),
            "more": f"{_and(names)}. {rollout.get('message') or ''}.",
            "href": "/nodes?panel=os-updates"}


def job_status(item):
    """status(item), with what the host being updated printed (output) noted in
    the job's Log: the job list says only the rollout's own sentence."""
    found = status(item)
    state = _load()
    rollout = state.get("rollout") or {}
    item.pop("os_monitoring", None)
    if rollout.get("id") == (item.get("ref") or {}).get("rollout"):
        if not item.get("cancel_request") and (monitor := _monitoring(state, time.time())):
            item["os_monitoring"] = monitor
        if rollout.get("output"):
            OPS.note_output(item, rollout["output"])
        # One host per managed step. The rollout percentage counts finished
        # hosts, so it stays at zero throughout installation and restart.
        if rollout.get("move"):
            item["upgrade_stage"] = {
                "check": "Checking packages", "staging-kernel": "Preparing kernel",
                "installing": "Installing", "restart": "Preparing restart", "restarting": "Restarting",
            }.get(rollout.get("phase"), "")
    return found


def report(choices=False):
    """The OS update state for the dialog and the Settings card. choices adds
    canary_choices, the hosts the first-host setting may name (#1652): asked only
    when the settings are opened, as it reads the leader's pod. With the leader's
    host unknown no host is offered, as none is known to be safe."""
    state = _load()
    p = platform(30) or {}
    hosts = host_os.report()
    found = {"applies": not p.get("harvester") and p.get("distribution") in ("k3s", "rke2"),
             "settings": settings(state), "automatic": LOG_VIEW.everywhere(AUTO.view(state)),
             # Shown to viewers: what a host or Kubernetes said in it reads as in the job.
             "rollout": LOG_VIEW.everywhere(state.get("rollout")), "last": LOG_VIEW.everywhere(state.get("last_rollout")),
             "window_skip": LOG_VIEW.everywhere(state.get("window_skip")) if settings(state)["schedule"]["enabled"] else None,
             **{k: v for k, v in hosts.items() if k in ("hosts", "every_s", "checking")}}
    if found.get("rollout") and "security_health" in found["rollout"]:
        found["rollout"] = {key: val for key, val in found["rollout"].items() if key != "security_health"}
    if monitor := _monitoring(state, time.time()):
        found["rollout"] = dict(found["rollout"], os_monitoring=monitor)
    if choices:
        own = own_node()
        found["canary_choices"] = sorted(name for name in hosts.get("hosts") or {} if name != own) if own else []
    return found


def title(rollout):
    """The job tray's name for a rollout."""
    names = rollout["nodes"]
    if rollout.get("automatic") or rollout.get("reviewed_security"):
        return f"Install security updates on {len(names)} host{'s' if len(names) != 1 else ''}"
    if rollout.get("move"):
        return f"Update the kernel and restart {names[0]}"
    if rollout.get("continues"):
        return f"Continue the OS update ({len(names)} host{'s' if len(names) != 1 else ''})"
    if rollout.get("reason") != "asked-hosts":
        return f"Update every host's OS ({len(names)} hosts)"
    return f"Update {names[0]}'s OS" if len(names) == 1 else f"Update the OS of {len(names)} hosts"


def stop_asked():
    rollout = stop()
    node = rollout.get("node") or {}
    return {"ok": True, "rollout": LOG_VIEW.everywhere(rollout),
            "detail": (f"Stopping now. {node.get('name')} does not restart by itself. It keeps its updates and waits to be restarted."
                       if node.get("waiting") else "Stopping once the host being updated is done")}


def _chosen(names):
    """A list of hosts as asked for: at least one, each named. Only an absent
    list means every host, never an empty or a broken one."""
    if not isinstance(names, list) or not names or not all(isinstance(n, str) and n for n in names):
        raise ValueError("Which hosts? Name at least one")
    return list(dict.fromkeys(names))


def preview(names, first=None, source=SAVED_FIRST, soak=None, fresh=False, security=False):
    """What an update of these hosts would do, for its review, and what the
    restart checks would say today. Read only. Hosts in the order they would
    run. blocked says why it can't start now; restart_refusal only means that
    host would install and then wait for a person, and restart_reasons says the
    same one reason at a time; will_stop names the apps marked to stop while
    their host restarts that the restart would stop. The token follows what the person would be
    agreeing to, not the time anything was read; the reasons are not in it, as
    the words already are. first_host is the host that would go first (first,
    else the settings', else automatic; _first_host), and soak_s how long the
    others wait for it (soak, else the settings'). fresh: the kernel offer worked
    out now, not the last minute's, for a Start or Continue that compares tokens."""
    names = _chosen(names)
    p = platform(30) or {}
    if p.get("harvester") or p.get("distribution") not in ("k3s", "rke2"):
        raise ValueError("Homestead updates the OS of k3s and RKE2 hosts. Harvester updates its own.")
    state = _load()
    config = settings(state)
    nodes, own = _nodes(), own_node()
    try:
        lone = [] if security else LHCAP.salvage_status()["rows"]
    except Exception:
        lone = []   # the alert says it too
    hosts = []
    offers = {} if security else KERNEL_COMBINATION.updates(names, fresh=fresh)
    for name in sorted(names, key=lambda name: (name == own, name)):
        facts = host_os.stored(name) or {}
        offer = PACKAGE_POLICY.kernel_observation(facts, offers.get(name, {}))
        facts = PACKAGE_POLICY.inventory(facts, validated=name in offers, offer=offers.get(name))
        ready = name in nodes and _ready(nodes[name])
        refusal, may_clear, reasons, unread, will_stop = "", False, [], "", []
        if security:
            # The manual security action cannot reboot, install a kernel or approve
            # downtime. A change in restart eligibility cannot invalidate this review.
            if facts.get("package_manager") != "apt" or facts.get("id") not in ("ubuntu", "debian"):
                raise ValueError(f"Use the full OS update review for {name}. Security-only updates require Ubuntu or Debian with APT.")
            if facts.get("reboot") or facts.get("kernel_pending"):
                raise ValueError(f"Review the pending restart for {name} in Hosts before installing security updates.")
            if facts.get("upgrading") or (facts.get("auto") or {}).get("unconfirmed"):
                raise ValueError(f"Check the update status of {name} before continuing.")
            rows = [u for u in facts.get("updates", []) if u.get("security") and not PACKAGE_POLICY.kernel_package("apt", u["name"])]
            facts = dict(facts, updates=rows, security=len(rows))
            offer = {}
        elif ready:
            try:
                if restart_check is None:
                    raise ValueError("the restart checks are not available")
                refusal, may_clear, reasons = restart_check(name, config["one_copy"], config["host_data"])
                # Apps marked to stop while their host restarts: said, never a reason (homestead_host_restart).
                will_stop = [n for r in reasons if r.get("kind") == "will-stop" for n in r.get("names") or []]
                reasons = [r for r in reasons if r.get("kind") != "will-stop"]
            except Exception as error:
                unread = str(error)[:200]
        if name in offers and _pending_kernel(facts):
            note = "A kernel installed outside this update could start on the next restart."
            if refusal and not reasons:
                reasons.append({"kind": "restart", "text": refusal})
            reasons.insert(0, {"kind": "pending-kernel", "text": note})
            refusal = " ".join(filter(None, (note, refusal)))
            may_clear = False
        hosts.append({"node": name, "ready": ready, "updates": facts.get("updates") or [], "security": facts.get("security", 0),
                      "kernel_update": offer,
                      "reboot": bool(facts.get("reboot")), "reboot_for": facts.get("reboot_for") or "", "at": facts.get("at"),
                      "homestead_here": name == own, "restart_refusal": refusal, "restart_may_clear": may_clear, "restart_unread": unread,
                      "restart_reasons": reasons, "will_stop": will_stop,
                      # All that holds it is the one-copy question a person can answer (#1696).
                      "one_copy_ask": bool(refusal) and not may_clear and bool(reasons)
                      and all(r.get("kind") == "one-copy-left" for r in reasons),
                      "busy": _busy_host(name), "unclean_restart": LHCAP.unclean_restart_warning(lone, name)})
    first_host = _first_host([h["node"] for h in hosts], own, config["canary"] if first is None else first, nodes, source)
    hosts.sort(key=lambda h: h["node"] != first_host["name"])
    soak_s = int(_soak_s(config) if soak is None else soak)
    missing = [h["node"] for h in hosts if not h["ready"]]
    blocked = (RUNNING if (state.get("rollout") or {}).get("status") == "running" else "") or _busy_cluster() \
        or ("Not Ready, so left alone: " + ", ".join(missing) if missing else "") \
        or next((h["busy"] for h in hosts if h["busy"]), "")
    # Not who answered: with two replicas, that and the order differ between requests.
    agreed = [[h["node"], sorted(u.get("name", "") for u in h["updates"]), h["security"], h["reboot"],
               h["restart_refusal"], h["restart_may_clear"], bool(h["restart_unread"]), h["busy"],
               KERNEL_COMBINATION.reviewed_ids(h["kernel_update"]), *([h["will_stop"]] if h["will_stop"] else [])]
              for h in sorted(hosts, key=lambda h: h["node"])]
    if security:
        if len(hosts) > 1 and (not own or not first_host["name"]):
            blocked = blocked or "Cannot confirm which host to update first. Check the hosts and try again."
        if any(not h["updates"] for h in hosts):
            blocked = blocked or "The list of hosts with security fixes changed. Check now in Host updates."
        scope = ["security-only", "never", agreed, [h["node"] for h in hosts], soak_s, blocked]
        return {"hosts": hosts, "restart_policy": "never", "security_only": True, "blocked": blocked,
                "review_token": hashlib.sha256(json.dumps(scope).encode()).hexdigest(),
                "first_host": first_host, "soak_s": soak_s}
    policy = VALIDATED.settings()["host"]
    token = hashlib.sha256(json.dumps([agreed, policy, config["reboot"], config["one_copy"], config["host_data"], blocked, soak_s]).encode()).hexdigest()
    return {"hosts": hosts, "restart_policy": config["reboot"], "one_copy": config["one_copy"], "host_data": config["host_data"],
            "blocked": blocked,
            "review_token": token, "kernel_policy": policy, "first_host": first_host, "soak_s": soak_s}


def start_asked(body=None):
    """Every host when no list is named; otherwise the hosts a person reviewed:
    a review that no longer holds is refused (409) with a fresh one."""
    body = body or {}
    security = body.get("scope") == "security"
    if "scope" in body and (not security or "nodes" not in body or body.get("restart") != "never"
                            or "one_copy" in body or "canary" in body):
        raise ValueError("Review security updates without automatic restarts.")
    if "nodes" not in body:
        # Older clients have no kernel preview. Preserve ordinary OS updates
        # and require a new review before adding a signed kernel to that run.
        policy = VALIDATED.settings()["host"]
        rollout = start("asked", restart=body.get("restart"), reviewed_policy=policy,
                        reviewed_kernels={} if policy == "validated" else None)
        return {"ok": True, "rollout": rollout, "operation": rollout.get("operation"),
                "detail": f"Updating {len(rollout['nodes'])} hosts one at a time. Follow it under Jobs."}
    names = _chosen(body["nodes"])
    answer = _one_copy_answer(body)
    review = preview(names, fresh=True, security=security)
    if review["blocked"]:
        raise ValueError(review["blocked"])
    if body.get("review_token") != review["review_token"]:
        return ROUTER.Reply(409, {"error": "Something changed since this was reviewed. Review it again.", "preview": review})
    if security:
        rollout = start("asked-hosts", only=names, restart="never", canary=review["first_host"]["name"],
                        security_review=review)
        return {"ok": True, "operation": rollout.get("operation"), "detail": "Security updates started. Follow progress in Jobs."}
    reviewed = {h["node"]: KERNEL_COMBINATION.reviewed_ids(h["kernel_update"]) for h in review["hosts"]}
    if any(reviewed.values()):
        VALIDATED.require_confirmed()
    # This run's first host: absent for the settings', "" for automatic (#1652).
    canary = body.get("canary")
    if canary is not None and len(review["hosts"]) > 1 and canary != "" and canary not in review["first_host"]["choices"]:
        if canary == own_node():
            raise ValueError(_LEADER_FIRST.format(canary))
        raise ValueError("That first host is not one of the hosts in this update that can go first.")
    rollout = start("asked-hosts", only=names, restart=body.get("restart"), canary=canary, reviewed_kernels=reviewed,
                    reviewed_policy=review["kernel_policy"], one_copy_once=_allowed_once(review, answer))
    which = rollout["nodes"][0] if len(rollout["nodes"]) == 1 else f"{len(rollout['nodes'])} hosts"
    return {"ok": True, "rollout": rollout, "operation": rollout.get("operation"),
            "detail": f"Updating {which}. Follow it under Jobs." + _one_copy_saved(answer)}


ONE_COPY_ANSWERS = ("", "once", "always")


def _one_copy_answer(body):
    """The review's answer to the one-copy question (#1696): none, this run, or
    the setting saved."""
    answer = body.get("one_copy") or ""
    if answer not in ONE_COPY_ANSWERS:
        raise ValueError("The one-copy answer is once, always or none")
    return answer


def _allowed_once(review, answer):
    """The hosts the review asked about, when the answer allows them: only those
    the person saw, never one that would go offline (one_copy_ask)."""
    return [h["node"] for h in review["hosts"] if h.get("one_copy_ask")] if answer else []


def _one_copy_saved(answer):
    """Always allow keeps the setting, after the run has started with the hosts
    allowed this time: a save that fails then changes nothing this run does."""
    if answer != "always":
        return ""
    with _lock:
        state = _load()
        state["settings"] = {**settings(state), "one_copy": True}
        _save(state)
    return " One-copy restarts are now allowed. The setting is under Settings on the OS updates card."


NOTHING_TO_CONTINUE = "No stopped OS update is waiting to continue."


def stopped_after_first(state=None):
    """The last run, when it stopped after its first host (its check stopped it,
    or it was not restarted) and can be continued; else None."""
    rollout = (state if state is not None else _load()).get("rollout") or {}
    if (rollout.get("status") == "stopped" and rollout.get("canary")
            and not rollout.get("automatic") and not rollout.get("reviewed_security")
            and (rollout.get("canary_failed") or rollout.get("canary_unrestarted"))):
        return rollout
    return None


def _ready_since(name):
    """When name last became Ready (its Ready condition's lastTransitionTime),
    or None: after a restart, about when it came back."""
    item = _nodes().get(name) or {}
    for condition in (item.get("status") or {}).get("conditions") or []:
        if condition.get("type") == "Ready" and condition.get("status") == "True":
            try:
                return datetime.datetime.strptime(condition.get("lastTransitionTime") or "",
                                                  "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()
            except ValueError:
                return None
    return None


def _credit(name, now, limit=CANARY.SOAK):
    """The seconds name has already run its updates, for a continued run: since
    it was last Ready, when nothing waits on it (no update, no restart); else 0.
    At most limit, the run's wait."""
    facts = host_os.stored(name) or {}
    since = _ready_since(name)
    if facts.get("reboot") or facts.get("updates") or since is None:
        return 0
    return int(min(limit, max(0, now - since)))


def continue_preview(now=None, fresh=False):
    """What continuing the stopped run would do, read now: its first host and the
    hosts it left alone, each with what its restart checks say today (preview),
    and how long the first host has already run its updates (credit_s). It keeps
    the stopped run's wait (soak_s) and first host, unless that host now runs
    Homestead's leader: then the automatic one goes first, with no time credited."""
    rollout = stopped_after_first()
    if not rollout:
        raise ValueError(NOTHING_TO_CONTINUE)
    canary = rollout["canary"]
    rest = [name for name in rollout["nodes"][rollout.get("index") or 0:] if name != canary]
    soak = int(CANARY.wait_s(rollout.get("soak_s")))
    review = preview([canary] + rest, first=canary, source="the stopped update's first host", soak=soak, fresh=fresh)
    first = review["first_host"]["name"] or canary
    review.update(canary=first, credit_s=_credit(canary, now or time.time(), soak) if first == canary else 0,
                  stopped=LOG_VIEW.outside(rollout.get("message")), continues=rollout.get("id"))
    return review


def continue_asked(body=None):
    """Continue the stopped run as reviewed: its first host again (restarted if it
    still needs that, with the time it already ran credited), then the hosts it
    left alone. A review that no longer holds is refused (409) with a fresh one."""
    body = body or {}
    answer = _one_copy_answer(body)
    review = continue_preview(fresh=True)
    if review["blocked"]:
        raise ValueError(review["blocked"])
    if body.get("review_token") != review["review_token"] or body.get("continues") != review["continues"]:
        return ROUTER.Reply(409, {"error": "Something changed since this was reviewed. Review it again.", "preview": review})
    names = [h["node"] for h in review["hosts"]]
    reviewed = {h["node"]: KERNEL_COMBINATION.reviewed_ids(h["kernel_update"]) for h in review["hosts"]}
    if any(reviewed.values()):
        VALIDATED.require_confirmed()
    rollout = start("asked-hosts", only=names, restart=body.get("restart"), canary=review["canary"],
                    credit=review["credit_s"], continues=review["continues"], soak=review["soak_s"],
                    reviewed_kernels=reviewed, reviewed_policy=review["kernel_policy"],
                    one_copy_once=_allowed_once(review, answer))
    return {"ok": True, "rollout": rollout, "operation": rollout.get("operation"),
            "detail": f"Continuing the update with {review['canary']}. Follow it under Jobs." + _one_copy_saved(answer)}


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("POST", "/api/os-updates/start"): ("admin", lambda request: start_asked(request.body)),
    ("GET", "/api/os-updates/preview"): ("admin", lambda request: preview(request.query.get("node"), security=request.query.get("scope") == ["security"])),
    ("GET", "/api/os-updates"): ("viewer", lambda request: report(bool(request.query.get("choices")))),
    ("POST", "/api/os-updates/settings"): ("admin", lambda request: {"ok": True, "settings": save_settings(request.body)}),
    ("POST", "/api/os-updates/automatic"): ("admin", lambda request: {"ok": True, "automatic": AUTO.save(request.body)}),
    ("POST", "/api/os-updates/stop"): ("admin", lambda request: stop_asked()),
    ("POST", "/api/os-updates/skip-wait"): ("admin", lambda request: skip_wait(request.body)),
    ("GET", "/api/os-updates/continue"): ("admin", lambda request: continue_preview()),
    ("POST", "/api/os-updates/continue"): ("admin", lambda request: continue_asked(request.body)),
}


def register(ops):
    """The job store's entry for an OS update rolled across the hosts (#622)."""
    ops.RESOLVERS["os-rollout"] = job_status
