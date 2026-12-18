"""The first host of an OS update, as a canary (issue #1348, section 5.3).

On a cluster of more than one host, an OS update (homestead_os_rollout) goes
first to one host, the canary: the least loaded one that is not running
Homestead's leader, so a bad update hurts the fewest apps and never Homestead
first. Once it is updated and restarted the run waits, checking it at each
step, and goes on to the other hosts only after the run's wait (its "wait",
chosen in the settings, #1652; SOAK, a day, for a soak saved before) in which
the checks kept passing and no degraded or critical alert was raised or got
worse (other than the run's own, a host's waiting security updates, which are
what it installs, and an expiry date coming closer). A check that fails stops
the run, so the other hosts stay on what they run.

"Raised" is what the bell, push and the alert webhook were told: the alert
log (#1526). A condition still inside its hold was told to nobody, and one
Homestead puts right within it (a Service address it records again) is not
news; at the end of the wait the run waits for such a condition to clear or
be raised, for at most SETTLE.

A volume that is degraded, not faulted, is one whose copy is missing or
rebuilding while it stays readable and writable. A restart or an update
causes that, and Longhorn repairs it, so such an alert stops the run only if
the volume is still degraded VOLUME_SETTLE after it was raised, or is
degraded again after Longhorn repaired it. One that is repaired is not
counted, and the run waits for one still repairing at the end of the wait. A
faulted volume, or one that gets worse, still stops it at once.

The checks need nothing from CI, as the spec says: the host is Ready, the
pods Homestead depends on there (Longhorn's manager, KubeVirt's handler, the
node probe) are Ready, and nothing on it is crash-looping.
"""
import datetime
import re
import time

kget = None
alerts = None          # () -> the alert log's entries, oldest first (homestead_alerts.log)
held = None            # () -> the alert store's rows (homestead_alerts.active)
SOAK = 24 * 3600
# The waits a person may choose (homestead_os_rollout settings "soak_h"), in hours.
# 0 is no wait: the other hosts follow as soon as the first host passes its checks.
WAITS = (0, 1, 6, 12, 24, 48)
# How long after the wait the run waits for a held condition: twice the
# longest hold a condition asks for (homestead_alerts.JOB_STALLED, 30 min).
# One that has neither cleared nor been raised by then never settles: its
# source could not be read, or it keeps coming back within the store's grace.
SETTLE = 3600
SERIOUS = ("degraded", "critical")
# The OS update's own alerts (homestead_os_rollout._alert) never stop it.
OWN = "os-update-"
# A degraded volume's alert (homestead_alerts health facts) and how long the
# run gives its repair: rebuilding a large copy on hard disks takes hours.
VOLUME = "health:Volume:"
VOLUME_SETTLE = 6 * 3600
PROBE_STARTUP = 120
NEEDED = {"longhorn-manager": "Longhorn's manager", "virt-handler": "KubeVirt's handler",
          "homestead-nodeprobe": "the node probe"}


def bind(_kget, _alerts, _held=None):
    global kget, alerts, held
    kget, alerts, held = _kget, _alerts, _held


def _pods(node):
    path = f"/api/v1/pods?fieldSelector=spec.nodeName%3D{node}"
    return (kget(path) or {}).get("items", [])


def pick(names, own):
    """The canary: the host with the fewest pods that is not `own` (the
    leader's), or None when there is no second host to keep it from."""
    candidates = [name for name in names if name != own]
    if len(names) < 2 or not candidates:
        return None
    try:
        load = {name: len(_pods(name)) for name in candidates}
    except Exception:
        return candidates[0]
    return min(candidates, key=lambda name: (load[name], name))


def span(seconds):
    """A wait in words: "an hour", "6 hours", "a day", "2 days"."""
    hours = int(seconds) // 3600
    if hours and hours % 24 == 0:
        return "a day" if hours == 24 else f"{hours // 24} days"
    return "an hour" if hours == 1 else f"{hours} hours"


def wait_s(value):
    """A run's wait in seconds: its own (0 is no wait), or a day when it has
    none (a run saved before #1652) or an unreadable one."""
    try:
        wait = float(value)
    except (TypeError, ValueError):
        return SOAK
    return wait if wait >= 0 else SOAK


def wait_of(canary):
    """The soak's wait in seconds (wait_s of its "wait")."""
    return wait_s(canary.get("wait"))


def _ready(pod):
    return any(c.get("type") == "Ready" and c.get("status") == "True"
               for c in (pod.get("status") or {}).get("conditions") or [])


def _probe_check(node, pods, observation, now):
    """Only Homestead's own replacement probe gets time to start. Missing
    pods, repeated replacements or a crash must never advance the move."""
    import homestead_self as SELF
    owned = [p for p in pods if p["metadata"].get("namespace") == SELF.NS
             and any(o.get("kind") == "DaemonSet" and o.get("name") == "homestead-nodeprobe"
                     and o.get("controller") is True for o in p["metadata"].get("ownerReferences", []))]
    if not owned and not observation.get("probe_required"):
        return ""
    observation["probe_required"] = True
    problem = f"the node probe on {node} is not Ready"
    live = [p for p in owned if not p["metadata"].get("deletionTimestamp")]
    if not live and observation.get("probe_ready_uid"):
        # A rollout may briefly have no pod between deletion and creation.
        # This only holds the run. The same deadline covers the new pod.
        until = observation.setdefault("probe_until", now + PROBE_STARTUP)
        return "" if now < until else problem
    if len(live) != 1:
        return problem
    probe = live[0]
    meta, status = probe["metadata"], probe.get("status") or {}
    uid = meta.get("uid")
    if not uid:
        return problem
    if _ready(probe):
        observation.pop("probe_until", None)
        observation["probe_ready_uid"] = uid
        return ""
    try:
        created = datetime.datetime.fromisoformat(meta["creationTimestamp"].replace("Z", "+00:00")).timestamp()
    except (KeyError, TypeError, ValueError, AttributeError):
        return problem
    containers = (status.get("initContainerStatuses") or []) + (status.get("containerStatuses") or [])
    if (uid == observation.get("probe_ready_uid") or not observation["since"] <= created <= now
            or status.get("phase") not in ("Pending", "Running")
            or any(s.get("restartCount") or (s.get("state", {}).get("waiting") or {}).get("reason") not in
                   (None, "ContainerCreating", "PodInitializing") for s in containers)):
        return problem
    # Keep the original limit across polls, replacements and leader changes.
    until = observation.setdefault("probe_until", created + PROBE_STARTUP)
    return "" if now < until else problem


def checks(node, *, observation=None, now=None):
    """What is wrong with the canary now, or "" when the checks pass."""
    item = kget(f"/api/v1/nodes/{node}") or {}
    if not any(c.get("type") == "Ready" and c.get("status") == "True"
               for c in (item.get("status") or {}).get("conditions") or []):
        return f"{node} is not Ready"
    pods = _pods(node)
    for prefix, what in NEEDED.items():
        found = [p for p in pods if p["metadata"]["name"].startswith(prefix)]
        if prefix == "homestead-nodeprobe" and observation is not None:
            problem = _probe_check(node, found, observation, now)
            if problem:
                return problem
            if observation.get("probe_required"):
                continue
        if found and not any(_ready(p) for p in found):
            return f"{what} on {node} is not Ready"
    looping = sorted(p["metadata"]["name"] for p in pods for s in (p.get("status") or {}).get("containerStatuses") or []
                     if ((s.get("state") or {}).get("waiting") or {}).get("reason") == "CrashLoopBackOff")
    if looping:
        return f"{', '.join(looping[:3])} on {node} keep{'s' if len(looping) == 1 else ''} crashing"
    return ""


def _log():
    if alerts:
        return alerts()
    import homestead_alerts as ALERTS
    return ALERTS.log(limit=ALERTS.LOG_SIZE, strict=True)["alerts"]


def _active(now):
    if held:
        return held()
    import homestead_alerts as ALERTS
    return ALERTS.active(now=now)


def waiting_updates(row):
    """Whether this alert is a host's waiting security updates
    (homestead_host_os.alert_facts): what an update installs, not a fault. Its
    count grows when new fixes are published, as a daily package refresh finds
    them, not because the first host broke."""
    return bool(re.fullmatch(r"hostos:[^:]+:security", str(row.get("key") or "")))


def _counted(row):
    """Whether this alert can stop the run: not the OS update's own, and not a
    host's waiting security updates."""
    return not str(row.get("key") or "").startswith(OWN) and not waiting_updates(row)


def _nearer(entry):
    """An expiry alert (homestead_expiry) grown worse: its date is fixed, so
    only the days passing made it worse, not the update. Raised during the wait,
    it still counts. A storage forecast is not one: how fast a disk fills is
    part of it, and an update can change that."""
    return entry.get("phase") == "worsened" and str(entry.get("key") or "").startswith("expiry:")


def new_alerts(since, entries=None, after=None):
    """Degraded or critical conditions raised, or grown worse, since the
    soak began, from the alert log: also one that began before the soak, and
    one raised and cleared between two looks. Events (a failed job, the OS
    update's own notices) are not counted, as they were not before #1526.
    Once the canary has read the log, "since" is by entry id (after), which
    only grows, so a clock set back hides nothing; before that, by the
    entries' whole seconds."""
    return [e for e in (_log() if entries is None else entries)
            if e.get("phase") in ("raised", "worsened") and e.get("severity") in SERIOUS
            and not e.get("event") and _counted(e) and not _nearer(e)
            and (int(e.get("id") or 0) > after if after is not None else int(e.get("at") or 0) >= int(since))]


def _whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _record(canary):
    """What the canary read before, from the soak ("log_read", saved with the
    OS update's state, so a restart or a leader change keeps it): [the last
    id from before the soak, the highest id read, that entry's time]. None
    before the first read (also a soak a previous release began); "bad"
    when it is there but damaged."""
    if "log_read" not in canary:
        return None
    read = canary["log_read"]
    if (isinstance(read, list) and len(read) == 3 and _whole(read[0]) and _whole(read[1])
            and 0 <= read[0] <= read[1] and (read[2] is None or _whole(read[2]))):
        return read
    return "bad"


def _complete(canary, entries, read):
    """Whether the log still holds every entry since the soak began. Ids only
    grow, and entries leave the log from its front (LOG_SIZE) or, for a
    person's summary, when their next one replaces it - never a condition's.
    So with what was read: the newest id is at least the highest read (or
    the log was lost and begun again), the oldest is at most one past it
    (or entries after it fell off unread), and the entry read last, if still
    there, is unchanged. Before the first read the oldest entry must be from
    before the soak."""
    if read == "bad":
        return False
    ids = [e.get("id") for e in entries]
    if not all(_whole(i) for i in ids):
        return False
    if read is None:
        return not entries or int(entries[0].get("at") or 0) < int(canary["since"])
    if not ids:
        return read[1] == 0
    same = [e for e in entries if e["id"] == read[1]]
    return ids[-1] >= read[1] and ids[0] <= read[1] + 1 and all(e.get("at") == read[2] for e in same)


def _remember(canary, entries, read):
    if isinstance(read, list):
        start, last = read[0], entries[-1] if entries else {"id": read[1], "at": read[2]}
    else:
        start = max([e["id"] for e in entries if int(e.get("at") or 0) < int(canary["since"])], default=0)
        last = entries[-1] if entries else {"id": 0, "at": None}
    canary["log_read"] = [start, last["id"], last.get("at")]


def pending(since, now=None):
    """Degraded or critical conditions that began in the soak and are still
    in their hold: not news yet, but the canary does not pass while one may
    become news."""
    return [row for row in _active(time.time() if now is None else now)
            if row.get("announced", 0) == 0 and not row.get("event") and _counted(row)
            and row.get("severity") in SERIOUS and float(row.get("since") or 0) >= since]


def repairs(raised, active, now):
    """raised split in two: what stops the run, and the degraded volumes still
    being repaired. A volume no longer active was repaired, and is neither.
    One still degraded stops the run when it was raised again in the soak (it
    was degraded again after a repair) or its latest alert is VOLUME_SETTLE
    old; each such entry carries why ("again" or "stayed")."""
    stops, volumes = [], {}
    for entry in raised:
        key = str(entry.get("key") or "")
        if key.startswith(VOLUME) and entry.get("severity") == "degraded":
            volumes.setdefault(key, []).append(entry)
        else:
            stops.append(entry)
    keys = {row.get("key") for row in active}
    waiting = []
    for key, entries in volumes.items():
        if key not in keys:
            continue
        latest = entries[-1]
        if sum(1 for e in entries if e.get("phase") == "raised") > 1:
            stops.append({**latest, "volume": "again"})
        elif now - int(latest.get("at") or 0) >= VOLUME_SETTLE:
            stops.append({**latest, "volume": "stayed"})
        else:
            waiting.append(latest)
    return sorted(stops, key=lambda e: int(e.get("id") or 0)), waiting


def _volume(entry):
    return str(entry.get("key") or "").removeprefix(VOLUME) or "a volume"


def watch(canary, now=None, *, skip_wait=False):
    """One look at the soaking canary: ("wait", message), ("go", message) or
    ("stop", why). A canary marked "unrestarted" installed updates that wait
    for a restart the run does not do: its words say so, so a passed wait does
    not read as a tested restart (W2 item 2, 11-5)."""
    now = time.time() if now is None else now
    node, since = canary["name"], float(canary["since"])
    unrestarted = " (installed, not restarted)" if canary.get("unrestarted") else ""
    who = f"{node} is the canary{unrestarted}"
    wait = wait_of(canary)
    words = span(wait) if wait else "its checks"
    # "the canary's day" for a day, as before; any other length is its wait.
    period = "day" if wait == SOAK else "wait"
    try:
        wrong = checks(node, observation=canary, now=now)
    except Exception as error:
        return "wait", f"{node}: checking the canary again ({str(error)[:80]})"
    if wrong:
        if wrong == f"the node probe on {node} is not Ready":
            canary["probe_stop"] = True
        return "stop", f"the canary failed its checks: {wrong}. The other hosts were left as they are"
    try:
        entries = _log()
    except Exception as error:
        return "wait", f"{node}: reading the alert log again ({str(error)[:80]})"
    read = _record(canary)
    raised = new_alerts(since, entries, read[0] if isinstance(read, list) else None)
    repairing = []
    if any(str(e.get("key") or "").startswith(VOLUME) for e in raised):
        try:
            raised, repairing = repairs(raised, _active(now), now)
        except Exception as error:
            return "wait", f"{node}: reading the alerts again ({str(error)[:80]})"
    if raised:
        first = raised[0]
        canary["alert_stop"] = first.get("id")
        title = str(first.get("title") or "an alert")
        what = "an alert was raised"
        if first.get("phase") == "worsened":
            what, title = "an alert got worse", title.removeprefix("Worsened: ")
        if first.get("volume") == "again":
            what = "a volume was degraded again after Longhorn repaired it"
        elif first.get("volume") == "stayed":
            what = f"a volume stayed degraded for {VOLUME_SETTLE // 3600} h"
        return "stop", (f"{what} while the canary soaked: {title} (see the Timeline). "
                        "The other hosts were left as they are")
    if not _complete(canary, entries, read):
        return "stop", (f"the alert log no longer goes back to when the canary's {period} began, so Homestead "
                        "cannot tell whether an alert was raised in it. The other hosts were left as they are")
    _remember(canary, entries, read)
    if canary.get("probe_until"):
        return "wait", f"Waiting for the node probe on {node} to start. Other hosts will wait until it is ready."
    # A continued run credits the time the host already ran its updates.
    left = wait - (now - since) - float(canary.get("credit") or 0)
    mending = ", ".join(_volume(e) for e in repairing[:3])
    if left > 0 and not skip_wait:
        return "wait", (f"Monitoring {node}{unrestarted}. The other hosts follow in {int(left // 3600)} h "
                        f"{int(left % 3600 // 60)} min if checks pass."
                        + (f" Longhorn is repairing {mending}." if mending else ""))
    if repairing:
        if skip_wait:
            return "wait", f"Wait for Longhorn to finish repairing {mending}, then check again."
        return "wait", (f"{who}: {words} passed. Waiting for Longhorn to finish repairing {mending}, "
                        f"for at most {VOLUME_SETTLE // 3600} h after its alert")
    waiting = pending(since, now)
    if waiting:
        row = waiting[0]
        title = row.get("title") or "a condition"
        if skip_wait:
            return "wait", f"Homestead is still checking {title}. Check again after it clears."
        if -left >= SETTLE:
            unread = " Homestead could not check it for over an hour." if row.get("stale") else ""
            return "stop", (f"{title} neither cleared nor was raised as an alert within {SETTLE // 3600} h "
                            f"after the canary's {period}.{unread} The other hosts were left as they are")
        return "wait", (f"{who}: {words} passed. Waiting up to {SETTLE // 3600} h for "
                        f"{title} to clear or to be raised as an alert")
    return "go", f"{node} passed its checks{unrestarted}" if skip_wait else f"{node} passed {words} as the canary{unrestarted}"
