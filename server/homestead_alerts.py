"""Durable, debounced conditions and events, with per-account acknowledgement.

Acknowledgement suppresses the observed baseline, never the underlying health
finding. New signals, higher severity or worse measurements re-arm an incident.
Source failures retain prior observations; only confirmed absence resolves it.
"""
import bisect
import functools
import hashlib
import http.client
import json
import os
import re
import time
import urllib.error
import homestead_history as HISTORY
import homestead_log_view as LOG_VIEW
import homestead_read_deadline as DEADLINE
import homestead_restart_hold as RESTART
import homestead_shared as SHARED
import homestead_value_masks as MASKS

DATA_DIR = "/data"
HOLD = 60
# An alert held while its host restarts (homestead_restart_hold) gets this
# long to clear by itself once the host is back.
RESTART_GRACE = RESTART.RESTART_GRACE
# Longhorn's volumes not read for this long is news of its own (#1002 follow-up).
# The read fails when the cluster's API does not answer (the volumes are
# custom resources the API server serves itself, #1082): a slow or restarting
# API server, an upgrade or a reboot settles within minutes; ten minutes is
# well past that, and well before held alerts go stale.
LONGHORN_QUIET = 600
# An alert held this long because its source could not be read says it is
# the last known state. It stays open: only a read that no longer finds it
# resolves it.
STALE = 3600
LOG_SIZE = 300
WITHDRAWN_KEEP = 600            # seconds a withdrawn key outranks facts taken before it
# Writers change alerts.json under this lock, which also waits for and is
# refused by a data move (write_scope). Readers take neither (#906): every
# write replaces the file whole (write_json: a temporary file, fsync, a
# rename), so a reader sees the old file or the new one, never part of one,
# and the alert list stays readable while Homestead's data is moved.
_lock = SHARED.SharedLock("alerts")
SEVERITY = {"info": 0, "degraded": 1, "critical": 2}
# Log lines meant for one person: their summary (#921) and the push that ends
# their quiet hours (homestead_quiet_hours). Each person keeps only the latest of each.
PER_PERSON = ("summary", "quiet")
# Log lines meant for one device (a test) or one person (PER_PERSON):
# never in the shared list, the Timeline or the alert webhook.
PRIVATE = ("test",) + PER_PERSON
# A condition for admins only (a UPS shutdown practice): its fact and its log
# lines carry "admins": True. log() and active() leave them out unless asked
# (admins=True: the bell and a device's pending list, for an admin), so the
# Timeline, the API, metrics and every other reader never see them.


def bind(data_dir):
    global DATA_DIR
    DATA_DIR = data_dir


def _path():
    return os.path.join(DATA_DIR, "alerts.json")


def _load(strict=False):
    """The alert state. Read leniently (a bad file is a fresh start), or with
    strict, through SHARED.read_json: a file that is there but can't be read
    raises Unreadable, for a reader that must say so."""
    if strict:
        state = SHARED.read_json(_path(), {})
    else:
        try:
            state = SHARED.load_json(_path())
            if not isinstance(state, dict):
                raise ValueError("Invalid alert state")
        except (OSError, ValueError):
            state = {}
    for key, default in (("seq", 0), ("active", {}), ("log", []), ("acknowledgements", {})):
        state.setdefault(key, default)
    return _plain_state(state)


@functools.lru_cache(maxsize=4096)
def _plain_text(text):
    """text as it is kept and sent. Reading its own output again changes
    nothing, so a kept error compares equal to the same error reported anew."""
    for _ in range(4):
        shown = LOG_VIEW.outside(text)
        if shown == text:
            break
        text = shown
    return text


# Where Homestead itself writes a name or an address and ": " in an alert, by
# how its key starts. An app can be named web-auth or token: what follows its
# name there is no password of that name.
_FIRST = re.compile(r"^.{1,300}?: ")
_NAMED = {"uptime:": (("body",), _FIRST), "agents:": (("body",), _FIRST),
          "hostos:": (("title",), re.compile(r"^[A-Za-z0-9.-]{1,253}: ")),
          "logs:": (("title", "resolved"), re.compile(r"^.{1,300}: (?=[0-9]+ matching lines|paused by Homestead|back under [0-9])")),
          "recovery:rebalance": (("body",), re.compile(r"(?:(?<=: )|(?<=; ))[a-z0-9.-]{1,253}/[a-z0-9.-]{1,253}: "))}
_TARGET = re.compile(r"([a-z]+://[^/?#\s]*|[^\s/?#]+?(?: [^\s/?#]+?){0,4})(:[0-9]{1,5})?((?:[/?#].*)?)")


def _plain_name(name):
    """The name or address an app is asked at, in front of its error. Its host
    and port stay; a login, a path or a token in it is hidden as anywhere else."""
    found = _TARGET.fullmatch(name)
    if not found:
        return _plain_text(name)
    at, port, rest = MASKS.strip_url_secrets(found.group(1)), found.group(2) or "", found.group(3)
    return (at if "://" in at else _plain_text(at)) + port + _plain_text(rest)


def _plain_words(key, field, text):
    """An alert's title or text, plain. A name Homestead put in front (_NAMED)
    is read as an address only, and what stands between the names by itself."""
    fields, names = next((row for start, row in _NAMED.items() if key.startswith(start)), ((), None))
    if field not in fields:
        return _plain_text(text)
    out, at = [], 0
    for found in names.finditer(text):
        out += [_plain_text(text[at:found.start()]), (_plain_name if key.startswith("uptime:") else _plain_text)(found.group(0)[:-2]) + ": "]
        at = found.end()
    return "".join(out) + _plain_text(text[at:])


def _plain_fact(fact):
    """A copy of an alert, or of a line of the log, with the values of
    passwords and tokens in its words hidden for everyone. Its key stays as it is."""
    key = str(fact.get("key") or "")
    out = {**fact, **{name: _plain_words(key, name, fact[name]) for name in ("title", "body", "more", "resolved")
                      if isinstance(fact.get(name), str)}}
    if isinstance(fact.get("signals"), dict):
        out["signals"] = {name: _plain_text(value) if isinstance(value, str) else value
                          for name, value in fact["signals"].items()}
    if isinstance(fact.get("notice"), dict):
        out["notice"] = _plain_fact(fact["notice"])
    return out


def _plain_state(state):
    """The alert state with every text plain, one kept by an earlier version
    too: also what a new look is compared with, so an alert is not raised
    again because its words are hidden now."""
    plain = lambda row: _plain_fact(row) if isinstance(row, dict) else row
    state["active"] = {key: plain(row) for key, row in state["active"].items()}
    state["log"] = [plain(entry) for entry in state["log"]]
    for account in state["acknowledgements"].values():
        for ack in account.values():
            if isinstance(ack, dict) and isinstance(ack.get("baseline"), dict):
                ack["baseline"] = _plain_fact(ack["baseline"])
    return state


def _save(state):
    SHARED.write_json(_path(), state)


def _snapshot(fact):
    return {"severity": SEVERITY.get(fact.get("severity"), 0),
            "signals": fact.get("signals") or {"condition": 1}}


def _worse(current, baseline):
    """A higher severity, or a signal that grew. A signal is a number that
    grows as things get worse; one that is text (an error message) is worse
    when it changed, rather than compared by alphabetical order."""
    def grew(value, before):
        numbers = (int, float)
        if isinstance(value, numbers) and isinstance(before, numbers) and not isinstance(value, bool):
            return value > before
        return before is not None and value != before or before is None and bool(value)
    signals = baseline.get("signals", {})
    return current["severity"] > baseline.get("severity", 0) or any(
        grew(value, signals.get(key, 0 if isinstance(value, (int, float)) else None))
        for key, value in current["signals"].items())


def _version(row):
    return hashlib.sha256(json.dumps([row.get("since"), _snapshot(row)],
                                     sort_keys=True).encode()).hexdigest()


def _acknowledged(state, user, row):
    ack = state["acknowledgements"].get(user, {}).get(row["key"])
    return bool(ack and ack["incident"] == row.get("since", row.get("incident"))
                and not _worse(_snapshot(row), ack["baseline"]))


def _append(state, fact, phase, now):
    fact = _plain_fact(fact)
    state["seq"] += 1
    resolved = phase == "resolved"
    entry = {"id": state["seq"], "at": int(now), "phase": phase, "key": fact["key"],
             "category": fact["category"], "severity": fact.get("severity", "info"),
             "title": (fact.get("resolved") or f"Cleared: {fact['title']}") if resolved else fact["title"],
             "body": "This condition is no longer reported." if resolved else fact.get("body", ""),
             "href": fact.get("href", "/"), "incident": fact.get("since"),
             "signals": fact.get("signals") or {"condition": 1}, "event": bool(fact.get("event"))}
    if fact.get("more") and not resolved:
        entry["more"] = fact["more"]    # the full words a short body leaves out, for the Timeline
    if fact.get("admins"):
        entry["admins"] = True
    if phase == "worsened":
        entry["title"] = "Worsened: " + entry["title"]
    state["log"] = (state["log"] + [entry])[-LOG_SIZE:]
    return entry


def _source(key, row):
    # Older releases used a singular key prefix for the addresses source.
    return row.get("source") or ("addresses" if key.startswith("address:") else key.split(":", 1)[0])


def observe(results, now=None, *, cluster_revision=None):
    now = time.time() if now is None else now
    with _lock:
        state = _load()
        # A slow inventory can span an entire upgrade, even a cleared job.
        # Compare under the same lock as retirement before recording its result.
        if cluster_revision is not None and cluster_revision != state.get("cluster_revision", 0):
            results = {k: v for k, v in results.items() if k != "cluster-update"}
            if not results:
                return []
        watched = set(state.get("sources") or [])
        active, fresh, seen = state["active"], [], set()
        maintenance = []

        def look():
            # The hosts Homestead is restarting: read once, and only when an alert asks.
            if not maintenance:
                maintenance.append(RESTART.view(HISTORY, now))
            return maintenance[0]
        for source, facts in results.items():
            if facts is None:
                for k, row in active.items():
                    if _source(k, row) == source:
                        seen.add(k)
                        row["missing"] = 0
                        row.pop("worsening_since", None)
                        row.setdefault("held_since", now)
                        # One held while its host restarts keeps when it started (homestead_restart_hold).
                        if not row["announced"] and not row.get("restart_hold"):
                            row["since"] = now
                continue
            seeding = source not in watched
            watched.add(source)
            for fact in facts:
                # unknown_key/unknown_prefix: not read, so held and, after
                # STALE, last known. keep_key: read, and nothing new about
                # it (a run still going): kept as current.
                if "unknown_prefix" in fact or "unknown_key" in fact or "keep_key" in fact:
                    for k, row in active.items():
                        if k in (fact.get("unknown_key"), fact.get("keep_key")) or (
                                "unknown_prefix" in fact and k.startswith(fact["unknown_prefix"])):
                            seen.add(k)
                            row["missing"] = 0
                            row.pop("worsening_since", None)
                            if "keep_key" in fact:
                                row.pop("held_since", None)
                            else:
                                row.setdefault("held_since", now)
                            if not row["announced"] and not row.get("restart_hold"):
                                row["since"] = now
                    continue
                fact = _plain_fact(fact)
                collected = fact.pop("collected", None)
                if collected is not None and collected <= state.get("withdrawn", {}).get(fact["key"], -1):
                    continue   # taken before its source withdrew it (homestead_alerts.withdraw)
                key = fact["key"]
                seen.add(key)
                row = active.get(key)
                if row is None:
                    row = active[key] = {**fact, "source": source, "since": now, "announced": 0}
                else:
                    # Retain a baseline before updating a legacy persisted row.
                    if row.get("missing") and not row["announced"] and not row.get("restart_hold"):
                        row["since"] = now
                    row.setdefault("notice", _snapshot({**fact, "severity": row.get("severity")})
                                   if "signals" not in row and "signals" in fact else _snapshot(row))
                    row.update(fact)
                    if "away" not in fact:
                        row.pop("away", None)   # this look's attribution, never an earlier one's
                row["source"], row["missing"] = source, 0
                row.pop("held_since", None)
                if row["announced"]:
                    if row.get("event"):
                        continue
                    snap = _snapshot(row)
                    worse = _worse(snap, row.get("notice", snap)) or any(
                        ack.get("incident") == row["since"] and _worse(snap, ack["baseline"])
                        for account in state["acknowledgements"].values()
                        for ack in [account.get(key, {})] if ack)
                    if not worse:
                        row.pop("worsening_since", None)
                    elif "worsening_since" not in row:
                        row["worsening_since"] = now
                    elif now - row["worsening_since"] >= HOLD:
                        entry = _append(state, row, "worsened", now)
                        row["announced"], row["notice"] = entry["id"], snap
                        row.pop("worsening_since", None)
                        fresh.append(entry)
                    continue
                # Caused only by a host Homestead is restarting: held, not
                # raised, until it is back and its grace has passed.
                if not fact.get("event") and RESTART.hold(row, now, look):
                    continue
                # The first eligible destination is actionable on installation.
                # Other event sources may contain a backlog of old events.
                if fact.get("event") and seeding and source != "cluster-update":
                    row["announced"] = -1
                # A condition may ask to be held longer before it is raised:
                # one that settles by itself on its own time (a cluster
                # coming back) is not news within it.
                # One that waits on a person - an AI agent's request - is
                # raised on the first look: it expires if nobody sees it.
                elif fact.get("event") or fact.get("urgent") or now - row["since"] >= max(HOLD, int(fact.get("hold") or 0)):
                    entry = _append(state, row, "raised", now)
                    row["announced"], row["notice"] = entry["id"], _snapshot(row)
                    fresh.append(entry)
        for key in [k for k, row in active.items() if k not in seen and _source(k, row) in results]:
            row = active[key]
            row.setdefault("missing", 0)
            if not row["missing"]:
                row["missing"] = now
            if now - row["missing"] < HOLD and not row.get("event"):
                continue
            del active[key]
            if row["announced"] > 0 and not row.get("event"):
                fresh.append(_append(state, row, "resolved", now))
        # A worsening notification consumes only acknowledgements below its
        # new baseline. Higher acknowledged levels remain quiet.
        for entry in fresh:
            for account in state["acknowledgements"].values():
                ack = account.get(entry["key"])
                if ack and (entry["phase"] == "resolved" or (entry["phase"] == "worsened" and
                        _worse(_snapshot(entry), ack["baseline"]))):
                    account.pop(entry["key"], None)
        state["sources"] = sorted(watched)
        _save(state)
        return fresh


def withdraw(key, title, body, now=None):
    """A condition its source stopped watching on someone's say-so (a log
    alert deleted or paused): its row goes now, and one that was raised ends
    with this title and body rather than reading, a minute later, as if it
    had cleared. The entry, or None when nothing was raised.
    The alert loop may already hold a fact taken before this: observe skips
    a fact whose "collected" time is not after the withdraw."""
    now = now or time.time()
    with _lock:
        state = _load()
        row = state["active"].pop(key, None)
        entry = None
        if row and row.get("announced", 0) > 0 and not row.get("event"):
            entry = _append(state, {**row, "resolved": title}, "resolved", now)
            entry["body"] = _plain_text(body)
        for account in state["acknowledgements"].values():
            account.pop(key, None)
        withdrawn = state.setdefault("withdrawn", {})
        withdrawn[key] = now
        state["withdrawn"] = {k: at for k, at in withdrawn.items() if now - at < WITHDRAWN_KEEP}
        _save(state)
        return entry


class AlertChanged(ValueError):
    pass


def acknowledge(user, key, version, undo=False, now=None):
    """The user comes from the authenticated session, never the request body."""
    with _lock:
        state = _load()
        row = state["active"].get(key) if isinstance(key, str) else None
        if not row or row.get("event") or row.get("announced", 0) <= 0 or _version(row) != version:
            raise AlertChanged("This alert changed. Refresh and review its current state.")
        account = state["acknowledgements"].setdefault(user, {})
        if undo:
            account.pop(key, None)
        else:
            account[key] = {"baseline": _snapshot(row), "incident": row["since"],
                            "at": int(time.time() if now is None else now)}
        _save(state)
    return {"ok": True}


def forget_user(user):
    with _lock:
        state = _load()
        state["acknowledgements"].pop(user, None)
        _save(state)


def note(fact, now=None):
    with _lock:
        state = _load()
        if fact.get("category") in PER_PERSON:
            # A person's newer summary or end of quiet hours replaces their older
            # one of the same kind, so these never push real alerts out of the
            # log's LOG_SIZE lines (#921).
            state["log"] = [e for e in state["log"]
                            if e.get("category") != fact["category"] or e.get("for") != fact.get("for")]
        entry = _append(state, fact, "raised", now or time.time())
        if fact.get("to"):
            entry["to"] = fact["to"]
        if fact.get("for"):
            entry["for"] = fact["for"]
        if fact.get("kinds"):
            entry["kinds"] = list(fact["kinds"])      # the end of quiet hours: the kinds it tells of
        _save(state)
        return entry


# The readers below take no lock: see _lock.
def log(after=0, categories=None, limit=50, strict=False, admins=False):
    state = _load(strict)
    rows = [e for e in state["log"] if e["id"] > after and (categories is None or e["category"] in categories)
            and (admins or not e.get("admins"))]
    return {"latest": state["seq"], "alerts": rows[-limit:] if limit else []}


def for_user(entries, user):
    state = _load()
    return [e for e in entries if not e.get("key") or e.get("event") or e.get("phase") == "resolved"
            or not _acknowledged(state, user, state["active"].get(e["key"], e))]


def active(categories=None, user=None, now=None, admins=False):
    now = time.time() if now is None else now
    state = _load()
    rows = []
    for row in state["active"].values():
        if row.get("event") or (categories is not None and row["category"] not in categories) \
                or row.get("admins") and not admins:
            continue
        result = {k: v for k, v in row.items()
                  if k not in ("missing", "notice", "worsening_since", "held_since", "away", "restart_grace")}
        result["stale"] = now - row.get("held_since", now) >= STALE
        if result["stale"]:
            result["body"] = ("Last known, not current: Homestead has not been able to check this for over an hour. "
                              + (row.get("body") or ""))
        if user is not None:
            result.update(acknowledged=_acknowledged(state, user, row), version=_version(row))
        rows.append(result)
    return rows


def expected(admins=False):
    """The alerts held while a host restarts, by host (homestead_restart_hold)."""
    return RESTART.expected(row for row in _load()["active"].values() if admins or not row.get("admins"))


# ---------------------------------------------------------------- sources
def _held_facts(declared, down):
    """Apps stopped to wait for a host whose maintenance is over, or an End that
    didn't finish: stopped apps read as stopped, so nothing else would say so.
    A host down that ran out has its own, louder alert."""
    facts = []
    for state, event_of in (("ran_out", declared["ran_out"]), ("ending", declared["ending"])):
        for name, event in event_of.items():
            held = len(event.get("held") or [])
            if not held or (state == "ran_out" and name in down):
                continue
            apps = f"{held} app{'' if held == 1 else 's'}"
            title = (f"Maintenance on {name} ran out with {apps} still stopped" if state == "ran_out" else
                     f"Ending maintenance on {name} did not finish: {apps} may still be stopped")
            facts.append({"key": f"maintenance-held:{name}", "category": "degraded", "severity": "degraded", "title": title,
                          "resolved": f"Stopped-apps alert cleared on {name}: its maintenance was extended or ended, or its apps were started",
                          "body": f"{event['reason']}. Ending the maintenance starts them.",
                          "signals": {"held": held}, "href": f"/nodes?node={name}"})
    return facts


# A workload's problem line that starts with its pod, as homestead_workloads
# writes it: "{pod}: {waiting reason}[ - {why}]" or "{pod} cannot be placed: ...".
# The pod's name (a DNS label, no dots: never an address) and the waiting
# reason are what a person acts on; plain_error would take a generated pod
# name for a key, or a name like auth-0 for a field and hide the reason.
# Only the waiting reasons the Apps reader writes a pod's line for are kept
# (homestead_workloads reads this list); any other word is made plain.
FATAL_WAITS = frozenset({"ImagePullBackOff", "ErrImagePull", "CrashLoopBackOff",
                         "CreateContainerConfigError", "CreateContainerError"})
_POD_LEAD = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?(?:: (?:" + "|".join(sorted(FATAL_WAITS))
                       + r")(?= - |$)| cannot be placed:)")


def _plain_reason(issue):
    """A health issue's reason as its alert says it: made plain like any outside
    error (plain_error), since it may quote Longhorn or Kubernetes (the weekly
    trim's "Longhorn said: ...", a workload's problem line) or name the backup
    target. A workload's leading pod name and waiting reason stay as they are.
    Only the first _HEAD characters are read; nothing more is cut."""
    reason = str((issue.get("detail") if issue.get("rebuild_failed") else "") or issue.get("reason") or "")
    lead = _POD_LEAD.match(reason) if issue.get("kind") == "Workload" else None
    rest = plain_error(reason[lead.end():] if lead else reason, limit=_HEAD + len(" …"))
    return " ".join(part for part in (lead and lead.group(0), rest) if part)


def drive_verdict(issues):
    """A drive's findings in the words its page uses: a critical finding is a
    drive to replace, unless heat is all that is critical; anything else is
    watched."""
    critical = [i for i in issues if i.get("severity") == "critical"]
    if not critical:
        return "needs watching"
    return "is too hot" if all(i.get("metric") == "temperature" for i in critical) else "needs replacing"


def health_facts(overview):
    # One condition per resource, with every finding retained. The old loop
    # emitted duplicate disk keys, allowing the last finding to hide severity.
    grouped = {}
    # This cycle's issues, not the verdict's held ones (#941): alerts hold
    # them themselves, and holding twice would raise them after two holds.
    current = overview.get("current_issues")
    for issue in (overview.get("health_issues") if current is None else current) or []:
        kind, name = issue.get("kind", ""), issue.get("name", "")
        key = f"health:{kind}:{name}"
        row = grouped.setdefault(key, {"kind": kind, "name": name, "issues": []})
        row["issues"].append(issue)
    facts = []
    try:
        in_maintenance, overran, declared = HISTORY.maintenance_view()
    except Exception:
        in_maintenance, overran, declared = set(), set(), {"ran_out": {}, "ending": {}}   # with no way to tell, every host is reported
    for key, row in grouped.items():
        kind, name, issues = row["kind"], row["name"], row["issues"]
        critical = any(i.get("severity") == "critical" for i in issues)
        href = {"Node": "/nodes", "Disk": "/nodes", "Volume": "/volumes", "Backup": "/data-protection",
                "Trim": "/data-protection/settings#housekeeping"}.get(kind, "/containers")
        if all(i.get("one_host") for i in issues):
            # Short of hosts, not broken (#841): the offer is in Cluster Health.
            href = "/system/cluster?section=health"
        title = {"Node": f"Host {name} is not ready", "Disk": f"Drive {name} {drive_verdict(issues)}",
                 "Volume": f"Volume {name} is {'faulted' if critical else 'degraded'}",
                 "Workload": f"{name.split('/')[-1]} is not ready",
                 "Backup": f"Backup protection needs attention: {name}",
                 "Trim": f"Weekly trim failed: {name}"}.get(kind, f"{kind} {name}")
        if kind == "Volume":
            title = next((i["headline"] for i in issues if i.get("rebuild_failed") and i.get("headline")), title)
        resolved = {"Node": f"Host readiness warning cleared: {name}", "Volume": f"Volume warning cleared: {name}",
                    "Workload": f"Workload readiness warning cleared: {name.split('/')[-1]}",
                    "Disk": f"Drive warnings cleared: {name}", "Backup": f"Backup warning cleared: {name}",
                    "Trim": f"Weekly trim worked again: {name}"}.get(kind)
        signals = {i.get("metric") or "condition": i.get("value", 1) for i in issues}
        signals.update({"device:" + i["device_identity"]: 1 for i in issues if i.get("device_identity")})
        extra = {}
        # Caused only by a host being away (homestead_restart_hold): every
        # finding has to say so, and the same.
        aways = [i.get("away") for i in issues]
        if aways[0] and all(a == aways[0] for a in aways):
            extra["away"] = aways[0]
        if kind == "Node":
            # A host in maintenance Homestead caused is not news (#535); one
            # whose maintenance overran its job's limit has waited enough.
            if name in in_maintenance:
                continue
            ran_out = declared["ran_out"].get(name)
            if ran_out:
                # A person said when this host would be back, and it isn't:
                # one loud alert, in place of the plain "not ready". The words
                # say which came first, when the host's own record tells.
                down_at = next((n.get("ready_since") for n in overview.get("nodes") or [] if n.get("name") == name), None)
                later = bool(down_at) and ran_out.get("end") is not None and down_at > ran_out["end"]
                facts.append({"urgent": True, "key": f"maintenance-ran-out:{name}", "category": "outage",
                              "severity": "critical",
                              "title": (f"Host {name} went down after its maintenance ran out" if later
                                        else f"Maintenance on {name} ran out with the host down"),
                              "resolved": f"Maintenance on {name} no longer ran out: extended, ended or the host returned",
                              "body": (f"{ran_out['reason']}. The host was ready again after the maintenance ran out, and then went down. "
                                       "Its downtime counts as an outage from when it went down." if later else
                                       f"{ran_out['reason']}. Its downtime counts as an outage from when it ran out."),
                              "signals": signals, "href": f"/nodes?node={name}"})
                continue
            if name in overran:
                extra["urgent"] = True
        facts.append({**extra, "key": key, "category": "outage" if critical else "degraded",
                      "severity": "critical" if critical else "degraded", "title": title,
                      "resolved": resolved, "body": "; ".join(dict.fromkeys(_plain_reason(i) for i in issues)),
                      "signals": signals, "href": href})
    facts.extend(_held_facts(declared, {row["name"] for row in grouped.values() if row["kind"] == "Node"}))
    # Longhorn's volumes not read cannot prove that a volume warning cleared (#1002).
    if overview.get("volumes_unread"):
        facts.append({"unknown_prefix": "health:Volume:"})
    # Backup jobs or the weekly trim's state not read: their warnings stay open.
    for kind in sorted(overview.get("protection_unread") or {}):
        facts.append({"unknown_prefix": f"health:{kind}:"})
    # Missing SMART observations cannot prove that a disk warning cleared.
    for node in overview.get("nodes") or []:
        prefix = f"health:Disk:{node.get('name', 'unknown')}/"
        temps = node.get("temps")
        if not temps or not temps.get("disks"):
            facts.append({"unknown_prefix": prefix})
        else:
            for disk in temps["disks"]:
                smart = disk.get("smart") or {}
                # A drive left asleep with no reading kept (after a restart, #974) proves nothing either.
                if not smart.get("available") or (smart.get("asleep") and not smart.get("read_at")):
                    facts.append({"unknown_key": prefix + disk.get("name", "unknown")})
    return facts


# What an error may carry that a notification channel must not (#1082):
# addresses, URLs and token-shaped strings, each with what names it.
_PLAIN = [
    (re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.I), "<address>"),
    (re.compile(r"\b(host|server|address)=(['\"])[^'\"]*\2", re.I), r"\1=<address>"),
    (re.compile(r"(['\"])[a-z0-9-]+(?:\.[a-z0-9-]+)+\1", re.I), "<address>"),     # 'kube.example.com'
    (re.compile(r"(?<![\w.-])[a-z0-9-]+(?:\.[a-z0-9-]+)+:\d{1,5}\b", re.I), "<address>"),  # kube.internal:6443
    (re.compile(r"\bport=\d+", re.I), "port=<hidden>"),
    (re.compile(r"\bBearer\s+\S+", re.I), "Bearer <hidden>"),
    (re.compile(r"\[[0-9a-f:.]*:[0-9a-f:.]*\](?::\d+)?", re.I), "<address>"),
    (re.compile(r"(?<![\w:])(?:[0-9a-f]{1,4}:){3,7}[0-9a-f]{1,4}(?![\w:])"
                r"|(?<![\w:])(?:[0-9a-f]{1,4}:)+:(?:[0-9a-f]{1,4}(?::[0-9a-f]{1,4})*)?(?![\w:])", re.I), "<address>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "<address>"),
    (re.compile(r"(?<![A-Za-z0-9+_=-])(?=[A-Za-z0-9+_=-]*\d)[A-Za-z0-9+_=-]{20,}"), "<hidden>"),
]


# What _hidden_more looks for in _PLAIN's output. Each pattern is tried in
# bounded time: no nested quantifier, and a run is only entered at its start.
_FIELD = re.compile(r"(?<![A-Za-z0-9_.-])(\\?['\"]?)([A-Za-z0-9_.-]+)\1 ?[:=] ?")  # password=, "token": , X-Api-Key:
_QUOTED = {q: re.compile(q + r"(?:[^" + q + r"\\]|\\.)*" + q + "?") for q in "'\""}
_SCHEME = re.compile(r"(?i:basic|bearer|digest|negotiate|ntlm|token|apikey|hoba|mutual|oauth|dpop|kerberos"
                     r"|aws4-hmac-sha256) (?=\S)")
# Kubernetes' field error types: the type stays shown, a value it repeats is hidden.
_FIELD_ERROR = LOG_VIEW.FIELD_ERROR
_BLOCK = re.compile(r"[|>][-+]?(?= |$)")
_SIGNED = re.compile(r"eyJ[A-Za-z0-9_-]*(\.)?"
                     r"|<hidden>\.((?:<hidden>|[A-Za-z0-9_-])+\.(?:<hidden>|[A-Za-z0-9_-])+)(?![A-Za-z0-9_.-])")
_JOIN = re.compile(r"(?<![A-Za-z0-9])[a-z0-9]{6}\.[a-z0-9]{16}(?![A-Za-z0-9])")
_LETTERS = re.compile(r"(?<![A-Za-z])[A-Za-z]{24,}")
_SLASHED = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/=_-]*[/+][A-Za-z0-9+/=_-]*")
_WORD = re.compile(r"\S+")
_DIGEST = re.compile(r"sha\d{1,4}:")
_UPPER, _DIGIT = re.compile("[A-Z]"), re.compile("[0-9]")
_RUN = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=_.-<>")


def _upper_share(run):
    letters = sum(c.isalpha() for c in run)
    return letters, sum("A" <= c <= "Z" for c in run) / (letters or 1)


def _key_like(m):
    """A run of letters, or of pieces joined by / or +, that reads as a key
    rather than a word, a CamelCase name or a path."""
    run = m.group(0)
    if run.isalpha():
        return len(run) >= 48 or 0.25 <= _upper_share(run)[1] <= 0.75
    if sum(1 for piece in run.split("/") if _UPPER.search(piece) and _DIGIT.search(piece)) >= 2:
        return True
    letters, upper = _upper_share(run)
    return len(run) >= 30 and upper >= 0.25 and (1 - upper) * letters >= letters / 10


def _signed(m):
    """A token's head and a dot, or a hidden head and two parts that are
    not a lowercase name (a hidden name's domain stays shown)."""
    if m.group(0).startswith("eyJ"):
        return m.group(1) is not None
    return "<hidden>" in m.group(2) or bool(_UPPER.search(m.group(2)))


def _space(text, at):
    """Where the next space from at is, or the end of text."""
    found = text.find(" ", at)
    return len(text) if found < 0 else found


def _find(text, what, at, seen):
    """text.find(what, at), remembering the last answer in seen: the
    fields are read left to right, so each part of text is searched once."""
    start, found = seen.get(what, (len(text) + 1, -1))
    if not start <= at <= (len(text) if found < 0 else found):
        found = text.find(what, at)
        seen[what] = (at, found)
    return found


def _value_end(text, at, name, seen, typed=True):
    """Where the value of the field named name, starting at at, ends: the
    next space, and not before its closing quote, bracket or escaped quote.
    A block value and a header's value (Authorization, Cookie) run to the
    end, with a known scheme word and a field error's type left shown."""
    if name.lower().endswith(("authorization", "cookie")):    # a header's value runs to the end of its line
        scheme = _SCHEME.match(text, at) if name.lower().endswith("authorization") else None
        return (scheme.end() if scheme else at), len(text)
    if text.startswith(("\\\"", "\\'"), at):
        close = text.find(text[at:at + 2], at + 2)
        return at, _space(text, len(text) if close < 0 else close + 2)
    quoted = _QUOTED.get(text[at + 1:at + 2]) if text[at:at + 1] in tuple("bBuUrRfF") else None
    if quoted:
        return at, _space(text, quoted.match(text, at + 1).end())
    quoted = _QUOTED.get(text[at:at + 1])
    if quoted:
        return at, _space(text, quoted.match(text, at).end())
    if text.startswith("[", at):
        close, inner = _find(text, "]", at, seen), _find(text, "[", at + 1, seen)
        if close < 0 or -1 < inner < close:             # not closed, or a list in a list: to the end
            return at, len(text)
        return at, _space(text, close + 1)
    if text.startswith("{", at):                        # a map, whole: its value may stand after a space
        if "{" not in seen:                             # one not closed runs to the end, with all after it
            end = _space(text, LOG_VIEW.value_at(text, at)[1])
            if end == len(text):
                seen["{"] = end
            return at, end
        return at, seen["{"]
    if _BLOCK.match(text, at):
        return at, len(text)
    error = _FIELD_ERROR.match(text, at) if typed else None
    if error:
        return _value_end(text, error.end(), "", seen, False) if error.group(1) else (at, at)
    end = _space(text, at)
    if text.count('"', at, end) % 2:                    # a quoted part with a space in it
        close = text.find('"', end)
        end = len(text) if close < 0 else _space(text, close + 1)
    while text[end - 1:end] in (";", ",") and end < len(text):
        after = _space(text, end + 1)
        if "=" not in text[end + 1:after]:
            break
        end = after
    return at, end


def _hidden_more(text, shared=False):
    """text, already through _PLAIN, with more of it hidden: the value of a
    field named like a password, key or token, a login before an @, a signed
    token, a join token and a long key. It only turns parts of text into the
    marker, so nothing _PLAIN hid can show again. shared: also what the rule
    of the logs hides, read while the names in the text still stand."""
    seen = {}
    spans = [_value_end(text, m.end(), m.group(2), seen) for m in _FIELD.finditer(text)
             if MASKS.SECRET_WORD.search(m.group(2)) and not (shared and LOG_VIEW.host(text, *m.span(2)))]
    for word in _WORD.finditer(text):
        colon, at = word.group(0).find(":"), len(word.group(0))
        while colon >= 0 and (at := word.group(0).rfind("@", colon, at)) > colon:
            if not _DIGEST.match(word.group(0), at + 1):
                spans.append((word.start(), word.start() + at + 1))
                break
    for pattern, keep in ((_SIGNED, _signed), (_JOIN, None), (_LETTERS, _key_like), (_SLASHED, _key_like)):
        floor, at = 0, 0
        while m := pattern.search(text, at):
            at = max(m.end(), m.start() + 1)
            if keep and not keep(m):
                continue
            start, end = m.start(), m.end()             # the whole run it sits in
            while start > floor and text[start - 1] in _RUN:
                start -= 1
            while end < len(text) and text[end] in _RUN:
                end += 1
            spans.append((start, end))
            floor = at = end
    logs = set()
    if shared:
        logs = {span for span in LOG_VIEW.spans(text) if text[slice(*span)].strip("<>") not in ("hidden", "address")}
        logs -= set(spans)
        spans += logs
    out, shown = [], 0
    for start, end in sorted(s for s in spans if s[1] > s[0]):
        # What both rules hide in one stretch keeps this module's marker.
        word = LOG_VIEW.HIDDEN if (start, end) in logs else "<hidden>"
        if start > shown or not out:
            out += [text[shown:start], word]
        elif word == "<hidden>":
            out[-1] = word
        shown = max(shown, end)
    return "".join(out) + text[shown:]


# Two kinds of name are kept although _PLAIN hides them, as they are what a
# person needs to find the problem. _PLAIN's rules, their order and what each
# matches are untouched: where the rule that hides a kept name matches it, the
# name is set aside instead of replaced, and put back once every rule has run.
# _hidden_more then runs on that text as it does on _PLAIN's (a name set aside
# is one character to it, so a name inside a value it hides goes with the
# value). The text is then what _PLAIN and _hidden_more make of it, except that
# a kept name stands where _PLAIN would have put its marker. plain_error checks
# this on every call: with each slot given back its marker, the text must equal
# their own output, or their own output is what it returns. Kept:
# - a run the last rule hides (20 or more of letters, digits and +_=-) that is
#   wholly a Longhorn volume's name, its replica's or its engine's;
# - a quoted dotted name the address rule hides that is exactly one of the API
#   groups in Homestead's API paths or a Longhorn object it reads (a closed
#   list; any other may be a host).
_API_GROUPS = {
    "longhorn.io", "kubevirt.io", "cdi.kubevirt.io", "subresources.kubevirt.io", "upload.cdi.kubevirt.io",
    "storage.k8s.io", "snapshot.storage.k8s.io", "coordination.k8s.io", "networking.k8s.io", "scheduling.k8s.io",
    "metrics.k8s.io", "discovery.k8s.io", "rbac.authorization.k8s.io", "apiextensions.k8s.io",
    "admissionregistration.k8s.io", "certificates.k8s.io", "cluster.x-k8s.io", "helm.cattle.io", "upgrade.cattle.io",
    "k8s.cni.cncf.io", "harvesterhci.io", "network.harvesterhci.io", "loadbalancer.harvesterhci.io",
    "devices.harvesterhci.io", "metallb.io", "cert-manager.io",
    "volumes.longhorn.io", "engines.longhorn.io", "replicas.longhorn.io", "nodes.longhorn.io",
    "settings.longhorn.io", "volumeattachments.longhorn.io",
}
_VOLUME = re.compile(r"pvc-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?:-r-[0-9a-f]{8}|-e-\d{1,3})?")
# By the rule's place in _PLAIN (a test pins the rules and their order).
_KEPT = {2: lambda found: found[1:-1] in _API_GROUPS,
         len(_PLAIN) - 1: _VOLUME.fullmatch}
# A name set aside waits as one private-use character, its index into the
# list of names. The input's own private-use characters are replaced first,
# so a text cannot forge one, and only those indexes are put back. A rule
# or _hidden_more may take a slot into what it hides; the name then goes with
# it, and only slots still in the text are put back.
_SLOTS = re.compile("[\ue000-\uf8ff]")
_SLOT_COUNT = 0xf8ff - 0xe000 + 1


def _apply(index, text, kept):
    """The rule at index, as pattern.sub(word, text) applies it, but a match
    that is a kept name goes into kept and leaves its slot."""
    pattern, word = _PLAIN[index]
    keep = _KEPT.get(index)
    if keep is None:
        return pattern.sub(word, text)

    def replace(match):
        if keep(match.group(0)) and len(kept) < _SLOT_COUNT:
            kept.append((match.group(0), match.expand(word)))
            return chr(0xe000 + len(kept) - 1)
        return match.expand(word)
    return pattern.sub(replace, text)


# The rules read at most this many characters of an error, once it is one
# line: the first rule's time grows with the square of a run of joined words
# (measured: about 20 seconds at 100,000 characters), and at this length
# the slowest text found takes under 10 ms a pass. A real error from the API server
# or Longhorn is a few hundred characters, and at most 240 are shown.
_HEAD = 2000
_OPENER = re.compile(r"\b(?:host|server|address)=['\"]", re.I)    # where the second rule starts a match
_BEARER = re.compile(r"bearer$", re.I)                            # a word the sixth rule may join to the next


def _head(text):
    """text (one line, one space between words) and whether it was cut: when
    longer than _HEAD, its longest start of at most _HEAD characters that
    ends before a space, so every rule sees whole words, shortened while its
    last word ends in "bearer" (_PLAIN's sixth rule reads the word after it)
    or a quote the second rule may open (host=") is not followed by a quote
    that stays for it to close on (one in a word without "://", which the
    first rule may take). What _hidden_more reads past a space (a quoted or
    bracketed value, a header's or block's value) runs to the end of the
    head. So every character the head's text shows, the whole text's shows
    at the same place (tests: LongTextTests)."""
    if len(text) <= _HEAD:
        return text, False
    end = max(text.rfind(" ", 0, _HEAD + 1), 0)
    closers = [word.start() + at for word in _WORD.finditer(text, 0, end) if "://" not in word.group(0)
               for at, char in enumerate(word.group(0)) if char in "'\""]
    openers = [(m.start(), m.end() - 1) for m in _OPENER.finditer(text, 0, end)]
    quotes = [quote for _, quote in openers]
    while end:
        word = text.rfind(" ", 0, end) + 1
        if _BEARER.search(text, word, end):
            end = max(word - 1, 0)
            continue
        before = bisect.bisect_left(closers, end)
        last = closers[before - 1] if before else -1
        first = bisect.bisect_left(quotes, last)         # the first opener with no closer after its quote
        if first < len(openers) and openers[first][0] < end:
            end = max(text.rfind(" ", 0, openers[first][0]), 0)
            continue
        break
    return text[:end], True


def plain_error(text, limit=160):
    """An error as it may go to a notification channel: one short line, by
    these rules and then by the one logs are read by, cut at limit. A private
    key is hidden first, so its first line is not read as a name's value."""
    return _limited(LOG_VIEW.outside(alert_rules(LOG_VIEW.blocks(str(text or "")), shared=True)), limit)


def _limited(plain, limit):
    return plain if limit is None or len(plain) <= limit else plain[:limit - 1] + "…"


def alert_rules(text, limit=None, shared=False):
    """An error by the rules of this module alone: one line, with
    addresses, URLs and token-shaped strings replaced, cut at limit; a
    Longhorn volume's name and Homestead's API groups kept (above). Of a
    text longer than _HEAD characters only its head is read (_head), and
    " …" says so."""
    text, cut = _head(" ".join(str(text or "").split()))
    slotted, kept = _SLOTS.sub("\ufffd", text), []
    for index in range(len(_PLAIN)):
        slotted = _apply(index, slotted, kept)
    slotted = _hidden_more(slotted, shared)
    if not kept and not _SLOTS.search(text):
        plain = slotted                    # nothing set aside or cleared: the rules' own output
    else:
        plain = text
        for pattern, word in _PLAIN:
            plain = pattern.sub(word, plain)
        plain = _hidden_more(plain, shared)
        if kept and _SLOTS.sub(lambda m: kept[ord(m.group(0)) - 0xe000][1], slotted) == plain:
            plain = _SLOTS.sub(lambda m: kept[ord(m.group(0)) - 0xe000][0], slotted)
    if cut:
        plain = f"{plain} …".lstrip()
    return _limited(plain, limit)


# Failures that mean the API server did not answer: on this path every
# OSError is the network's - a timeout, a connection refused, reset or closed
# early, a host or network that cannot be reached (homestead_kube passes a
# socket's OSError on as it is), a name not found, a TLS error - and so is a
# broken HTTP answer.
_NO_ANSWER = (OSError, http.client.HTTPException)


def read_failure(error):
    """What a failed read of the cluster says, for an alert: whether the
    cluster's API did not answer, answered with an error, or the read failed
    otherwise (a list cut short, an answer not understood), with the error
    made plain. error may be the read's own or one raised from it."""
    cause = error.__cause__ or error
    if isinstance(cause, urllib.error.HTTPError):
        said = f"the cluster's API answered {cause.code} {plain_error(cause.reason)}".rstrip()
        return said + (": Homestead may be missing a permission" if cause.code == 403 else "")
    text = str(cause)
    if not text or isinstance(cause, KeyError):
        text = f"{type(cause).__name__} {text}".strip()
    if isinstance(cause, DEADLINE.Spent):               # its message is the page's ("Try again"), not an alert's
        return "the cluster's API did not answer in time"
    if isinstance(cause, _NO_ANSWER):                   # URLError is an OSError too
        return f"the cluster's API did not answer ({plain_error(text)})"
    return f"the read failed ({plain_error(text)})"


# An alert source that raises on every look holds its alerts as last known;
# this long of it is news of its own, and the log says so from the first one (#1732).
SOURCE_QUIET = 600
SOURCE_LOG_EVERY = 3600
_source_failures = {}       # name -> {"since", "logged", "error"}, on the leader


def read_source(results, name, fn, now=None):
    """results[name] = fn(), or None when it raised: that source's alerts are
    held, not cleared. Its first failure is logged, then at most hourly."""
    now = time.time() if now is None else now
    try:
        results[name] = fn()
    except Exception as error:
        results[name] = None
        seen = _source_failures.setdefault(name, {"since": now, "logged": 0})
        seen["error"] = f"{type(error).__name__}: {str(error)[:160]}"
        if now - seen["logged"] >= SOURCE_LOG_EVERY:
            seen["logged"] = now
            print(f"alerts: could not check {name} ({seen['error']}); its alerts keep their last known state",
                  flush=True)
    else:
        if _source_failures.pop(name, None) is not None:
            print(f"alerts: {name} can be checked again", flush=True)


def forget_sources():
    """A copy that stops being leader forgets when its sources began failing:
    leader again, it counts the 10 minutes from its own first look."""
    _source_failures.clear()


def source_facts(now=None):
    """One alert naming every source that has failed for SOURCE_QUIET."""
    now = time.time() if now is None else now
    names = sorted(n for n, seen in _source_failures.items() if now - seen["since"] >= SOURCE_QUIET)
    if not names:
        return []
    return [{"key": "alert-sources:unreadable", "category": "degraded", "severity": "degraded",
             "title": "Homestead cannot check some alerts",
             "resolved": "Homestead can check all its alerts again",
             "body": (f"Homestead has not been able to check {', '.join(names)} for at least {SOURCE_QUIET // 60} "
                      f"minutes: {_source_failures[names[0]].get('error', 'the check failed')}. Their alerts keep "
                      "their last known state until they can be checked again; Homestead's log has the details."),
             "signals": {"condition": 1}, "href": "/"}]


def longhorn_facts(overview):
    """Longhorn installed but its volumes not read: raised after LONGHORN_QUIET.
    It says what is known: the read failed, with its error. Longhorn itself
    may well be running (#1082)."""
    if not overview.get("volumes_unread"):
        return []
    # Already plain from read_failure; made plain again for an overview an
    # older copy of Homestead wrote.
    reason = plain_error(overview.get("volumes_unread_reason"), limit=240) or "the read failed"
    return [{"key": "longhorn:unread", "category": "degraded", "severity": "degraded",
             "title": "Longhorn's volumes can't be read", "resolved": "Longhorn's volumes can be read again",
             "body": (f"Homestead has not been able to read Longhorn's volumes for at least {LONGHORN_QUIET // 60} "
                      f"minutes: {reason}. Volume and disk alerts keep their last known state until the volumes "
                      "can be read again."),
             "signals": {"condition": 1}, "href": "/volumes", "hold": LONGHORN_QUIET}]


# A job that holds apps, or is undoing itself, and stays at one step this long, is news.
JOB_STALLED = 30 * 60


STEP_WORDS = {"rolling-back": "Undoing the change", "reviewed": "Waiting to start", "cordoning": "Stopping new apps on the host",
              "holding": "Stopping what waits for the host", "draining": "Moving apps and VMs off the host",
              "verifying": "Checking the cluster again", "running": "Running"}


def _step_words(step):
    return STEP_WORDS.get(step) or step.replace("-", " ").capitalize()


# The steps of a power job before power is sent (homestead_power.BEFORE_SEND).
POWER_BEFORE_SEND = ("reviewed", "cordoning", "holding", "draining", "verifying")


def _stalled_step(item):
    """The step a running stored job is at when it holds apps not started again, or is rolling back; "" otherwise.
    A power job that has sent power waits for the host on purpose, as long as it is off. A job being
    cancelled is at the step "cancelling": a cancel Homestead parked after a restart (nothing runs it
    until a person presses Cancel again), or one still running, may leave apps stopped (#1716)."""
    ref = item.get("ref") or {}
    if item.get("status") == "cancelling":
        return "parked" if (item.get("cancel_record") or {}).get("parked") else "cancelling"
    if item.get("status") != "running" or (item.get("kind") == "node-power" and ref.get("phase") not in POWER_BEFORE_SEND):
        return ""
    if (ref.get("held") and ref.get("restored") is None) or ref.get("phase") == "rolling-back":
        return ref.get("phase") or "running"
    return ""


# What a stuck cancel's alert says, by its step (_stalled_step).
CANCEL_STUCK = {
    "parked": ("Homestead restarted during this job's cancel and did not run it again. {cost} "
               "Open the job, review what it says, then press Cancel again."),
    "cancelling": ("This job has been cancelling for 30 minutes. {cost} "
                   "Open the job to see what the cancel is waiting for."),
}


def _cancel_cost(kind):
    """What a stuck cancel may leave: apps stopped only for a kind that moves
    data or holds a host or an app (homestead_job_errors.KEEPS_GUARDS)."""
    import homestead_job_errors as ERRORS
    return ("Apps may stay stopped until it ends." if kind in ERRORS.KEEPS_GUARDS
            else "What it changed may stay half done until it ends.")


def _stalled_job_fact(op, step, kind=""):
    title = op.get("title") or "Unnamed job"
    way_out = ("Choose Cancel on the job to end it." if op.get("cancellable") else
               "Cancel is not offered for this job. Open it for the way out.")
    body = CANCEL_STUCK[step].format(cost=_cancel_cost(kind)) if step in CANCEL_STUCK else (f"This job has stayed at the step \"{_step_words(step)}\" for 30 minutes. "
                                      f"Apps may stay stopped until it ends. {way_out}")
    # One alert per job and step: the hold below counts from when the job first showed this step.
    return {"key": f"jobs-stalled:{op['id']}:{step}", "category": "jobs", "severity": "degraded",
            "title": f"Job needs attention: {title}", "hold": JOB_STALLED, "signals": {"condition": 1},
            "resolved": f"Job no longer needs attention: {title}",
            "body": body,
            "href": f"/?job={op['id']}"}


def _stalled_job_facts(operations):
    """From the stored jobs (the page's view leaves out their steps); unread, the open ones are kept as they are."""
    import homestead_operations as OPS
    try:
        stored = {item.get("id"): item for item in OPS.stored()}
    except Exception:
        return [{"unknown_prefix": "jobs-stalled:"}]
    return [_stalled_job_fact(op, step, (stored.get(op.get("id")) or {}).get("kind", ""))
            for op in operations if op.get("status") in ("running", "cancelling")
            for step in [_stalled_step(stored.get(op.get("id")) or {})] if step]


def job_facts(operations):
    return _stalled_job_facts(operations) + [{"key": f"jobs:{op['id']}", "category": "jobs", "severity": "degraded", "event": True,
             "title": f"Job failed: {op.get('title', 'Unnamed job')}", "body": op.get("message", ""),
             # The job itself, with its error - not the page its work is about.
             "href": f"/?job={op['id']}"}
            for op in operations if op.get("status") == "failed"]


def join_facts(nodes):
    """A host joining: said once, when a node first appears; again once it is Ready."""
    facts = []
    for node in nodes:
        meta = node.get("metadata") or {}
        name, uid = meta.get("name", "a host"), meta.get("uid") or meta.get("name")
        ready = any(c.get("type") == "Ready" and c.get("status") == "True"
                    for c in (node.get("status") or {}).get("conditions") or [])
        facts.append({"key": f"joins:{uid}:seen", "category": "joins", "event": True, "severity": "info",
                      "title": f"{name} is joining the cluster", "body": "Kubernetes registered this host. Waiting for readiness.",
                      "href": f"/nodes?node={name}"})
        if ready:
            facts.append({"key": f"joins:{uid}:ready", "category": "joins", "event": True, "severity": "info",
                          "title": f"Host {name} is ready", "body": "Kubernetes reports this host as Ready.", "href": f"/nodes?node={name}"})
    return facts


def upgrade_facts(report):
    """A Harvester upgrade starting, finishing or failing, and a new stable
    release to upgrade to. Each is said once. None when Harvester's upgrades
    could not be read: the source could not look, so its events are kept."""
    if report is not None and report.get("history") is None:
        return None
    facts = []
    for up in (report or {}).get("history") or []:
        name, version = up.get("name", ""), up.get("version", "")
        facts.append({"key": f"platform:{name}:started", "category": "updates", "event": True, "severity": "info",
                      "title": f"Harvester upgrade to {version} started", "body": "Hosts are upgraded one at a time",
                      "href": "/system/cluster"})
        if up.get("state") in ("succeeded", "failed"):
            ok = up["state"] == "succeeded"
            facts.append({"key": f"platform:{name}:{up['state']}", "category": "updates", "event": True,
                          "severity": "info" if ok else "critical",
                          "title": f"Harvester upgrade to {version} {'completed' if ok else 'failed'}",
                          "body": "" if ok else (up.get("message") or "See the Cluster page"),
                          "href": "/system/cluster"})
    stable = (report or {}).get("stable")
    if stable and (report or {}).get("current"):
        facts.append({"key": f"platform:release:{stable['tag']}", "category": "updates", "event": True,
                      "severity": "info", "title": f"Harvester {stable['tag']} is available",
                      "body": f"This cluster runs v{report['current']}", "href": "/system/cluster"})
    return facts


def update_facts(report):
    facts = []
    for workload in (report or {}).get("workloads") or []:
        if not workload.get("available"):
            if any(i.get("error") for i in workload.get("images") or []):
                # Its check failed (a registry error or timeout): not "no update",
                # so an update alert already out is held, not raised again on the
                # next good check as a second push (#1732).
                facts.append({"unknown_prefix": f"updates:{workload['ns']}/{workload['name']}:"})
            continue
        targets = sorted(i.get("remote_digest") or i.get("candidate_tag") or ""
                         for i in workload.get("images") or [] if i.get("available"))
        tags = ", ".join(sorted({i.get("candidate_tag") for i in workload.get("images") or []
                                 if i.get("available") and i.get("candidate_tag")}))
        # Homestead's own release, and the helpers it runs, are updated from
        # Settings > Updates rather than as an app.
        own = workload.get("homestead")
        facts.append({"key": f"updates:{workload['ns']}/{workload['name']}:{'|'.join(targets)[:200]}",
                      "category": "updates", "severity": "info", "event": True,
                      "title": (f"Homestead {tags} is available" if own == "self" and tags
                                else f"Update available: {workload['name']}"),
                      "body": ("Review this update in Settings › Updates." if own
                               else f"A newer image is available{f' ({tags})' if tags else ''}"),
                      # Homestead's own card in Settings; an app's, the list of image updates.
                      "href": "/settings?tab=updates#homesteadUpdateCard" if own else "/containers?panel=updates"})
    return facts


# The bell: what is happening, the recent log, and where this person is told -
# their devices, which homestead_push keeps and sets here (DEVICES), so this
# module needs nothing of push.
DEVICES = [lambda user: []]
# AI agents' requests waiting for a person, and whether agents may connect -
# homestead_mcp sets it - so the bell and the sidebar can lead to /agents.
AGENTS = [lambda: {"enabled": False, "pending": 0}]
# The cluster's verdict for the sidebar's health pill, which every page reads
# from here (#940) - homestead_cluster sets it (health_brief).
HEALTH = [lambda: None]

def _unknown(read, *args):
    """The bell still answers when a store it shows could not be read: that part is unknown (None), not empty."""
    try:
        return read(*args)
    except SHARED.Unreadable:
        return None


def _health():
    """The pill's verdict, or None when it could not be read: the alerts it
    rides with are answered whatever went wrong reading it."""
    try:
        return HEALTH[0]()
    except Exception:
        return None


def is_admin(request):
    """Whether the signed-in person is an admin: they see alerts for admins only."""
    return getattr(request, "role", None) == "admin"


def cluster_revision():
    return _load(strict=True).get("cluster_revision", 0)


def retire_cluster_update():
    """A successful update invalidates offers even after Jobs is cleared.
    Preserve the event in history, and leave host and image notices alone."""
    with _lock:
        state = _load(strict=True)
        state["cluster_revision"] = state.get("cluster_revision", 0) + 1
        for key, row in list(state["active"].items()):
            if row.get("source") == "cluster-update" and row.get("event"):
                del state["active"][key]
        _save(state)


def cluster_update():
    """A current offer belongs in the bell, outside the health alert count.
    Its event stays in history after a strategy change or a missed check."""
    for row in _load()["active"].values():
        if row.get("source") != "cluster-update" or not row.get("event") or row.get("admins"):
            continue
        if not 0 <= time.time() - row.get("checked", 0) < row.get("valid_for", 0):
            continue
        import homestead_validated as policy
        if row.get("strategy") == policy.strategy():
            return {k: row[k] for k in ("title", "strategy", "checked")}
    return None


ROUTES = {
    ("GET", "/api/alerts"): ("viewer", lambda request: {
        "cluster_update": cluster_update(),
        "active": [a for a in active(user=request.user, admins=is_admin(request)) if a.get("announced", 0) > 0],
        "expected": expected(admins=is_admin(request)),
        "log": [a for a in log(limit=30, admins=is_admin(request))["alerts"] if a["category"] not in PRIVATE],
        "devices": _unknown(DEVICES[0], request.user), "agents": _unknown(AGENTS[0]),
        "health": _health()}),
}
