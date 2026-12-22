"""Quiet hours: each person can set hours, on chosen days and in their own
time zone, in which pushes for alerts that are not critical wait. When the
hours end, one push lists what waited. Only the push waits: the bell, the
badge, the Timeline, the alert log and the alert webhook are unchanged.

Kept per person in quiet-hours.json on the data volume (any copy, any
restart): the setting, the range of alert-log ids it covers, the nights it
closed, and a copy of each alert held (the shared log keeps LOG_SIZE lines).
One rule, belongs(), decides: a leader look records every line that belongs
to a night (hold), and a device is not handed one (hider, PUSH.HIDE). What a
look cannot record a later look holds and counts: told twice, never not at
all. A row not as this module writes it holds and hides nothing for that
person, and nothing here stops push_alerts or pending(). The end push is
claimed under the shared lock before it is sent: never twice.
"""
import copy
import datetime
import os
import re
import threading
import time
import zoneinfo

import homestead_alerts as ALERTS
import homestead_push as PUSH
import homestead_shared as SHARED

FILE = "quiet-hours.json"
# Held copies kept per person (the newest).
KEEP = ALERTS.LOG_SIZE
# Day numbers are 0 (Monday) to WEEK - 1 (Sunday); a next start is found within a week.
WEEK = 7
# Days of nights the rule goes back through: older nights hold and keep back nothing.
DAYS_BACK = 7
# Seconds before a night's start a line may be stamped and still held: another copy's clock may lag.
GRACE = 5
# Seconds between quiet hours rounds, on their own thread: the same 20 seconds as the alert look.
EVERY = 20
# Push words (docs/notifications.md, "Delivery and wording").
TITLE_MAX, BODY_MAX = 100, 240
# Strict, so never a lock of this process only: every copy takes it. This instance serves
# save() and forget_user(); the hold and the round (its claim included) have their own below.
_lock = SHARED.SharedLock("quiet-hours", strict=True)
# The hold runs before a push, the end push on its own round: a busy store records nothing
# that round rather than keep a critical, or the next round, waiting. One instance per
# thread: an instance's own thread lock has no timeout, so the alert look and the end-push
# round must meet only at the file lock, which keeps its two seconds.
_hold_lock = SHARED.SharedLock("quiet-hours", strict=True, timeout=2)
_round_lock = SHARED.SharedLock("quiet-hours", strict=True, timeout=2)
# What the last hold could not record, for step() to report (the quiet hours loop shows failing).
_failed = [None]
# When an unreadable file was last said from pending() [0] and from a look [1]: at most once a minute.
_said = [0.0, 0.0]
_starting, _started = threading.Lock(), []
_DUMP = {"separators": (",", ":"), "sort_keys": True, "mode": 0o600}
_CLOCK = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")
# The shape of what this module writes; the reader refuses anything else.
_COPY = {"id": int, "key": str, "category": str, "severity": str, "phase": str, "title": str, "at": int,
         "event": bool, "first": int, "ends": int}
_NIGHT = {"start": int, "end": int, "from_id": int, "to_id": int, "told": bool}


def _path():
    return os.path.join(SHARED.DIR, FILE)


def _users(data):
    users = data.get("users") if isinstance(data, dict) else None
    return users if isinstance(users, dict) else {}


def _shaped(value, shape):
    return isinstance(value, dict) and all(type(value.get(k)) is t for k, t in shape.items())


def _row(raw):
    """The one reader of a person's row: a clean copy, or None when any part
    of it is not as this module writes it. None holds and hides nothing."""
    if not isinstance(raw, dict) or type(raw.get("on")) is not bool:
        return None
    row = {"on": raw["on"], "since": raw.get("since", {"id": 0, "at": 0}), "held": raw.get("held", []),
           "nights": raw.get("nights", []), "sent_at": raw.get("sent_at"), "result": raw.get("result", "")}
    row.update({k: raw.get(k) for k in ("start", "end", "days", "tz") if k in raw or row["on"]})
    days = row.get("days", [0])
    good = (all(isinstance(row.get(k, "00:00"), str) and _CLOCK.fullmatch(row.get(k, "00:00")) for k in ("start", "end"))
            and isinstance(days, list) and days and all(type(d) is int and 0 <= d < WEEK for d in days)
            and isinstance(row.get("tz", ""), str) and _shaped(row["since"], {"id": int, "at": int})
            and isinstance(row["held"], list) and all(_shaped(e, _COPY) for e in row["held"])
            and isinstance(row["nights"], list) and all(_shaped(n, _NIGHT) for n in row["nights"])
            and (row["sent_at"] is None or type(row["sent_at"]) is int) and isinstance(row["result"], str))
    if not good:
        return None
    row = copy.deepcopy(row)
    for held in row["held"]:        # one held by an earlier version is told as the alert log shows it now
        held["title"] = ALERTS._plain_fact(held)["title"]
    return row


# ------------------------------------------------------------ the window
def _zone(name):
    """The person's zone. One this server does not know is refused on save,
    never quietly read as UTC."""
    if not isinstance(name, str) or not name or len(name) > 64 or ".." in name or name.startswith("/"):
        raise ValueError("The time zone is not one Homestead knows.")
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"The time zone {name} is not one Homestead knows.") from None


def _clock(value, what):
    """Minutes past midnight, from a strict HH:MM."""
    found = _CLOCK.fullmatch(value) if isinstance(value, str) else None
    if not found:
        raise ValueError(f"The {what} time must be HH:MM, 00:00 to 23:59.")
    return int(found[1]) * 60 + int(found[2])


def _first_at(day, minutes, zone):
    """The first instant on day at which the local clock reads that time or
    later. A time the clocks skip is the moment they change; a time they
    repeat is its first occurrence. So a night ends once, whatever the clocks do."""
    wanted = datetime.datetime(day.year, day.month, day.day, minutes // 60, minutes % 60)
    first = int(wanted.replace(tzinfo=zone, fold=0).timestamp())
    if datetime.datetime.fromtimestamp(first, zone).replace(tzinfo=None) == wanted:
        return first
    # Skipped: fold 0 and fold 1 read it with the offsets either side of the
    # change. Between them the clock jumps past it; find the second it does.
    low, high = sorted((int(wanted.replace(tzinfo=zone, fold=1).timestamp()), first))
    if datetime.datetime.fromtimestamp(low, zone).replace(tzinfo=None) >= wanted:
        return low
    while high - low > 1:
        middle = (low + high) // 2
        if datetime.datetime.fromtimestamp(middle, zone).replace(tzinfo=None) >= wanted:
            high = middle
        else:
            low = middle
    return high


def _windows(row, now, first, last):
    """(start, end) of each chosen night starting from first to last days
    after the local date of now. Raises ValueError for a row that cannot be read."""
    zone = _zone(row.get("tz"))
    start, end = _clock(row.get("start"), "start"), _clock(row.get("end"), "end")
    today = datetime.datetime.fromtimestamp(now, zone).date()
    for n in range(first, last + 1):
        day = today + datetime.timedelta(days=n)
        if day.weekday() in row.get("days", []):
            # A night belongs to the day it starts; one that runs past midnight ends the next day.
            ends = day + datetime.timedelta(days=1) if end <= start else day
            yield _first_at(day, start, zone), _first_at(ends, end, zone)


def _found(row, find):
    """None when off, or in a zone this server no longer knows (fail open: not quiet)."""
    try:
        return find() if row and row.get("on") is True else None
    except ValueError:
        return None


def window(row, now):
    """(start, end) of the quiet window now is in, or None."""
    return _found(row, lambda: next(((s, e) for s, e in _windows(row, now, -1, 0) if s <= now < e), None))


def next_start(row, now):
    return _found(row, lambda: next((s for s, _ in _windows(row, now, -1, WEEK) if s > now), None))


# ------------------------------------------------------------- the rule
def never_held(entry):
    """Critical, being raised or getting worse, whatever its kind: the rule
    push already uses for high urgency. Its clear is held."""
    return entry.get("severity") == "critical" and entry.get("phase") in ("raised", "worsened")


def belongs(night, line, kinds, latest=None):
    """The one rule: whether a log line belongs to a night, so a look holds it
    and a device is not handed it. A critical never does, checked first."""
    if never_held(line) or line.get("category") in ALERTS.PRIVATE:
        return False
    if latest is not None and latest < night["from_id"]:
        return False                # the alert log started again: these ids are not its
    found, at = line.get("id"), line.get("at")
    high = night.get("to_id", -1)       # -1: no end yet (open, or cut while the log could not be read)
    return type(found) is int and night["from_id"] < found and (high < 0 or found <= high) and type(at) is int \
        and night["start"] - GRACE <= at < night["end"] and line.get("category") in kinds


def _unclosed(row, now):
    """The nights not yet closed: the setting's of the last DAYS_BACK days, begun
    (GRACE early) and ending after the range began, over every id after its start."""
    if not row["on"]:
        return []
    try:
        found = list(_windows(row, now, -DAYS_BACK, 0))
    except ValueError:
        return []
    closed, since = {(n["start"], n["end"]) for n in row["nights"]}, row["since"]
    return [{"start": s, "end": e, "from_id": since["id"]} for s, e in found
            if s - GRACE <= now and e > since["at"] and (s, e) not in closed]


def _rule(raw, kinds, latest, now):
    """For one person, whether a line is kept from their devices: the rule
    over every night of their row. Anything wrong keeps nothing back."""
    try:
        row = _row(raw)
        nights = _unclosed(row, now) + row["nights"] if row else []
        wanted = set(kinds()) if nights else set()
    except Exception:
        return lambda line: False

    def kept(line):
        try:
            return any(belongs(n, line, wanted, latest) for n in nights)
        except Exception:
            return False
    return kept


# ------------------------------------------------------------- the setting
def clean(body):
    """The setting as asked for, checked; None for Off."""
    body = body if isinstance(body, dict) else {}
    if not isinstance(body.get("on"), bool):
        raise ValueError("Quiet hours must be on or off.")
    if not body["on"]:
        return None
    start, end = _clock(body.get("start"), "start"), _clock(body.get("end"), "end")
    if start == end:
        raise ValueError("Quiet hours need a start and an end that differ.")
    days = body.get("days")
    if not isinstance(days, list) or not days:
        raise ValueError("Choose at least one day.")
    if any(type(d) is not int or not 0 <= d < WEEK for d in days):
        raise ValueError("Days are 0 (Monday) to 6 (Sunday).")
    _zone(body.get("tz"))
    return {"start": body["start"], "end": body["end"], "days": sorted(set(days)), "tz": body["tz"]}


def _held_count(row):
    """Conditions held, not entries: a condition raised and cleared is one."""
    return len({e["key"] for e in (row or {}).get("held", [])})


def _shown(row, now):
    row = row or {"on": False}
    shown = {"on": row["on"], "start": row.get("start"), "end": row.get("end"), "days": list(row.get("days") or []),
             "tz": row.get("tz"), "quiet_now": False, "until": None, "next": next_start(row, now),
             "held": _held_count(row), "sent_at": row.get("sent_at"), "result": row.get("result") or ""}
    quiet = window(row, now)
    if quiet:
        shown.update(quiet_now=True, until=quiet[1])
    return shown


def view(user, now):
    """Raises SHARED.Unreadable when the file is there but unreadable: the answer
    says so, never Off. A row that cannot be read shows as Off."""
    return _shown(_row(_users(SHARED.read_json(_path(), {})).get(user)) if user else None, now)


def save(user, body, now):
    """Holds lines written from now on, also during its own window. A change, or
    Off, closes the old setting's open nights here, keeping their ranges: the leader
    records what no look did and sends it all at the next quiet hours round. Unchanged: nothing."""
    if not user:
        raise ValueError("Only a signed-in account can have quiet hours.")
    wanted = clean(body)
    now = int(now)

    def change(data):
        users = _users(data)
        data["users"] = users
        old = _row(users.get(user)) or _row({"on": False})
        if wanted is None:
            same = not old["on"]
        else:
            same = old["on"] and all(old.get(k) == v for k, v in wanted.items())
        if same:
            return SHARED.Unchanged((old, 0))
        # By the log's sequence, not a time, so the same second and another copy's clock cannot blur it.
        try:
            latest = ALERTS.log(limit=0, strict=True)["latest"]
        except Exception:
            if wanted is not None:      # Off is always allowed: its nights' ends are found at the claim
                raise ValueError("Quiet hours were not saved: the alert log could not be read. Try again in a minute.") from None
            latest = -1
        row = users[user] = {**old, **(wanted or {}), "on": wanted is not None}
        # A cut night that can cover no line is not kept, so turning on and off never grows the row.
        row["nights"] = old["nights"] + [{**n, "end": min(n["end"], now + 1), "to_id": latest, "told": False}
                                         for n in _unclosed(old, now) if latest < 0 or n["from_id"] < latest]
        row["held"] = [{**e, "ends": min(e["ends"], now + 1)} for e in old["held"]]
        if wanted is not None:
            row["since"] = {"id": latest, "at": now}
        return row, _held_count(old)

    row, releasing = SHARED.update_file(_path(), change, _lock, {}, durable=True, **_DUMP)
    return {**_shown(row, now), "releasing": releasing}


# ---------------------------------------------------------------- the hold
def _copy(line, night, first):
    """What the end push needs of a condition's latest line (the log may lose it by
    morning), when the condition was first held (the link), and when its night ends."""
    return {"id": line["id"], "key": str(line.get("key") or ""), "category": line["category"],
            "severity": str(line.get("severity") or ""), "phase": str(line.get("phase") or ""),
            "title": str(line.get("title") or ""), "at": line["at"], "event": bool(line.get("event")),
            "first": first, "ends": night["end"]}


def _record(row, nights, lines, kinds, latest):
    """Keeps one copy per condition, its latest line that belongs to one of these
    nights; a critical told since takes out an older copy. The newest KEEP conditions."""
    held, told = {e["key"]: e for e in row["held"]}, {}
    for line in lines:
        if type(line.get("id")) is not int or type(line.get("at")) is not int:
            continue
        night, key = next((n for n in nights if belongs(n, line, kinds, latest)), None), str(line.get("key") or "")
        old = held.get(key)
        if night and (old is None or (old["at"], old["id"]) < (line["at"], line["id"])):
            held[key] = _copy(line, night, min(line["at"], old["first"]) if old else line["at"])
        elif night:
            old["first"] = min(old["first"], line["at"])
        elif never_held(line) and line.get("category") in kinds:
            told[key] = max(told.get(key, (0, 0)), (line["at"], line["id"]))
    row["held"] = sorted((e for e in held.values() if told.get(e["key"], (0, 0)) <= (e["at"], e["id"])),
                         key=lambda e: (e["at"], e["id"]))[-KEEP:]


def kinds(user):
    """The kinds of alert this person's devices ask for."""
    return {c for d in PUSH.devices(user) for c in d["categories"]}


def hider(user, latest=None, now=None):
    """For homestead_push.pending (PUSH.HIDE), without a lock; an unreadable file keeps nothing back."""
    now = time.time() if now is None else now
    try:
        raw = _users(SHARED.read_json(_path(), {})).get(user)
    except Exception as error:
        if now - _said[0] >= 60:
            _said[0] = now
            print(f"quiet hours: {str(error)[:160]}; nothing hidden", flush=True)
        return lambda line: False
    return _rule(raw, lambda: kinds(user), latest, now)


def _read_back(visible, wanted, now):
    """After a look that could not record: what the file says belongs to a night is
    not woken for (a later look counts it); an unreadable file pushes everything."""
    try:
        users, latest = _users(SHARED.read_json(_path(), {})), ALERTS.log(limit=0)["latest"]
    except Exception:
        return visible
    kept = {user: _rule(users.get(user), lambda: wanted(user), latest, now) for user in visible}
    return {user: [e for e in entries if not kept[user](e)] for user, entries in visible.items()}


def hold(visible, wanted, now, lock=None):
    """The entries to push now, per person, from visible ({user: [entry]}): what
    belongs to a night is recorded instead, with every line of the log that belongs.
    wanted(user): the kinds their devices ask for. A look that cannot record is noted
    for step() and pushes as _read_back says; one person's fault is theirs alone."""
    failed = []
    try:
        data = SHARED.read_json(_path(), {})
        wants = {}
        for user, raw in _users(data).items():
            try:
                if (row := _row(raw)) and (_unclosed(row, now) or any(not n["told"] for n in row["nights"])):
                    wants[user] = set(wanted(user))
            except Exception as error:      # this person pushes as without quiet hours
                failed.append(f"{user}: {error}")
        if not wants:
            _failed[0] = "; ".join(failed)[:160] or None
            return visible          # nobody quiet now: no lock taken, nothing written

        def change(data):
            users, got = _users(data), ALERTS.log(limit=KEEP, strict=True)
            pushed, changed = {}, False
            for user in wants:
                try:
                    row = _row(users.get(user))
                    if row is None:
                        continue
                    before = copy.deepcopy(row)
                    if row["on"] and got["latest"] < row["since"]["id"]:   # the alert log started again
                        row["since"] = {"id": got["latest"], "at": int(now)}
                    _record(row, _unclosed(row, now) + [n for n in row["nights"] if not n["told"]],
                            got["alerts"] + list(visible.get(user) or []), wants[user], got["latest"])
                    kept = _rule(row, lambda: wants[user], got["latest"], now)
                    pushed[user] = [e for e in visible.get(user) or [] if not kept(e)]
                    if row != before:
                        users[user], changed = row, True
                except Exception as error:
                    failed.append(f"{user}: {error}")
            return pushed if changed else SHARED.Unchanged(pushed)
        # Tried first on what was read without the lock: most looks hold nothing new.
        tried = change(data)
        if not isinstance(tried, SHARED.Unchanged):
            failed.clear()
            tried = SHARED.Unchanged(SHARED.update_file(_path(), change, lock or _hold_lock, {}, durable=True, **_DUMP))
    except Exception as error:      # never silence alerts because quiet hours failed
        _failed[0] = str(error)[:160]
        if now - _said[1] >= 60:
            _said[1] = now
            print(f"quiet hours: {_failed[0]}; held at a later look", flush=True)
        return _read_back(visible, wanted, now)
    _failed[0] = "; ".join(failed)[:160] or None
    return {**visible, **{user: entries for user, entries in tried.result.items() if user in visible}}


# ------------------------------------------------------------ the end push
def compose(held):
    """The end push's words: conditions counted, each by its latest entry, newest first."""
    order = sorted((e for e in held if isinstance(e, dict)), key=lambda e: (e.get("at") or 0, e.get("id") or 0))
    latest = {}
    for e in order:
        latest[e.get("key")] = e
    count = len(latest)
    cleared = sum(1 for e in latest.values() if e.get("phase") == "resolved")
    title = f"{count} alert{'s' if count != 1 else ''} held during quiet hours"
    if cleared:
        title += f" · {cleared} cleared"
    newest = sorted(latest.values(), key=lambda e: (e.get("at") or 0, e.get("id") or 0), reverse=True)
    titles = [str(e.get("title") or "") for e in newest]
    parts = []
    for n, text in enumerate(titles):
        rest = len(titles) - n - 1
        if len(" · ".join(parts + [text] + ([f"{rest} more"] if rest else []))) > BODY_MAX:
            break
        parts.append(text)
    left = len(titles) - len(parts)
    body = " · ".join(parts + ([f"{left} more"] if left else []))
    since = min((int(e.get("first") or e.get("at") or 0) for e in order), default=0)
    return {"title": title[:TITLE_MAX], "body": body, "href": f"/timeline?since={since}"}


def _due(row, now):
    """A night a change closed or that has ended, or a held copy whose night is over."""
    return any(not n["told"] for n in row["nights"]) or any(e["ends"] <= now for e in row["held"]) \
        or any(n["end"] <= now for n in _unclosed(row, now))


def _claim(user, now, kinds):
    """Under the lock: records what the nights to close cover, closes them at the log's
    latest, and takes the copies whose night is over; None when there are none."""
    def change(data):
        users = _users(data)
        row = _row(users.get(user))
        if row is None or not _due(row, now):
            return SHARED.Unchanged(None)
        got = ALERTS.log(limit=KEEP, strict=True)
        ended = [{**n, "to_id": got["latest"], "told": True} for n in _unclosed(row, now) if n["end"] <= now]
        for n in row["nights"]:
            n["to_id"] = got["latest"] if n["to_id"] < 0 else n["to_id"]    # cut while the log could not be read
        _record(row, ended + [n for n in row["nights"] if not n["told"]], got["alerts"], kinds, got["latest"])
        closed = [{**n, "told": True} for n in row["nights"] + ended]
        if ended:                       # every night ending by then is closed: none is read again as open
            row["since"]["at"] = max(row["since"]["at"], max(n["end"] for n in ended))
        # A range is dropped once no line of it is left in the log, or the night is older than the rule goes back.
        oldest = min((e["id"] for e in got["alerts"]), default=got["latest"] + 1)
        row["nights"] = [n for n in closed if oldest <= n["to_id"] <= got["latest"] and n["from_id"] < n["to_id"]
                         and n["end"] > now - (DAYS_BACK + 1) * 86400]
        if closed and not _unclosed(row, now):
            # No night open: the range moves past the newest closed one, so a night read again
            # with other times (another copy's zone data) covers no line already told.
            newest = max(closed, key=lambda n: n["to_id"])
            row["since"] = {"id": max(row["since"]["id"], newest["to_id"]), "at": max(row["since"]["at"], newest["end"])}
        taken = [e for e in row["held"] if e["ends"] <= now]
        row["held"] = [e for e in row["held"] if e["ends"] > now]
        if taken:
            row.update(sent_at=int(now), result="")
        users[user] = row
        return taken or None
    return SHARED.update_file(_path(), change, _round_lock, {}, durable=True, **_DUMP)


def _record_result(user, result):
    def change(data):
        row = _users(data).get(user)
        if isinstance(row, dict):
            row["result"] = result[:200]
    try:
        SHARED.update_file(_path(), change, _round_lock, {}, **_DUMP)
    except Exception as error:      # what the setting shows is not worth more than the send
        print(f"quiet hours: result not kept: {str(error)[:160]}", flush=True)


def _send(user, now):
    """Claims, then wakes the person's devices that want a kind held. A failed claim raises."""
    taken = _claim(user, now, kinds(user))
    if not taken:
        return None                 # another copy claimed it first, or nothing was held
    try:
        left = ALERTS.for_user(taken, user)     # what the person acknowledged meanwhile is not told again
        held_kinds = {e["category"] for e in left}
        if not left:
            said = "nothing left to send"
        elif not PUSH.devices(user):
            said = "no device of this account has notifications on"
        else:
            ALERTS.note({"key": f"quiet:{user}:{int(now)}", "category": "quiet", "severity": "info", "event": True,
                         "for": user, "kinds": sorted(held_kinds), **compose(left)}, now)
            result = PUSH.send(lambda device: device["user"] == user and bool(held_kinds & set(device["categories"])))
            said = f"sent to {result['sent']} device{'s' if result['sent'] != 1 else ''}"
    except Exception as error:
        said = f"not sent: {str(error)[:160]}"
    _record_result(user, said)
    return said


def _drop(gone, seen):
    """Under the round's lock, in one write: the rows of accounts no longer there, each
    only while it is still the row step() read (a new account's fresh save is kept)."""
    def change(data):
        users = _users(data)
        dropped = [user for user in gone if user in users and users[user] == seen.get(user)]
        for user in dropped:
            users.pop(user)
        return None if dropped else SHARED.Unchanged(None)
    SHARED.update_file(_path(), change, _round_lock, {}, durable=True, **_DUMP)


def step(now=None, users=None):
    """On the leader, each round of run(): one push to each person whose quiet hours
    ended with something held; [(user, what happened)]. A due row whose account is gone
    is dropped. Raises when the file cannot be read or a hold, claim or drop could not
    record, so the round shows failing."""
    now = int(time.time() if now is None else now)
    # Lines no look held (a note(), a failed look, a night's last seconds) are held before anything is sent.
    hold({}, kinds, now, _round_lock)
    failed = [_failed[0]] if _failed[0] else []
    due, seen = [], _users(SHARED.read_json(_path(), {}))
    for user, raw in sorted(seen.items()):
        try:
            if (row := _row(raw)) and _due(row, now):
                due.append(user)
        except Exception as error:      # one row's fault never stops the others' pushes
            failed.append(f"{user}: {str(error)[:160]}")
    if due and users is None:       # nothing due: the accounts are not read
        import homestead_auth as AUTH
        users = AUTH.list_users()
    here = {u["name"] for u in users or []}
    gone = [user for user in due if user not in here]
    if gone:
        # A row its account's removal left (forget_user failed then) is sent nothing and dropped,
        # so a new account of that name starts with no setting.
        try:
            _drop(gone, seen)
        except Exception as error:
            failed.append(f"{', '.join(gone)}: {str(error)[:160]}")
    done = []
    for user in due:
        if user in gone:
            continue
        try:
            said = _send(user, now)
        except Exception as error:      # one person's claim never stops the others'
            print(f"quiet hours: {user}: {str(error)[:160]}", flush=True)
            failed.append(f"{user}: {str(error)[:160]}")
            continue
        if said is not None:
            done.append((user, said))
    if failed:
        raise RuntimeError(f"quiet hours could not record held alerts: {'; '.join(failed)}")
    return done


def run(sleep=time.sleep, clock=time.time):
    """Every EVERY seconds on the leader, on a thread of its own: a busy store or a
    slow push service holds up only this round, never the alert look's pushes."""
    import homestead_heartbeats as HEART
    import homestead_leader as LEADER
    while True:
        if LEADER.is_leader():
            try:
                step(clock())
                HEART.beat("quiet-hours", EVERY, leader_only=True)
            except Exception as error:
                HEART.beat("quiet-hours", EVERY, error, leader_only=True)
                print(f"quiet hours: {str(error)[:160]}", flush=True)
        sleep(EVERY)


def start():
    """Start the worker once; the alert loop calls this before its own loop."""
    with _starting:
        if _started:
            return
        _started.append(threading.Thread(target=run, name="quiet-hours-push", daemon=True))
    _started[0].start()


def forget_user(user):
    """An account removed: its setting goes too, so a new account of the same name
    never inherits it. Most people have no row: nothing is locked or written."""
    if user not in _users(SHARED.read_json(_path(), {})):
        return

    def change(data):
        _users(data).pop(user, None)
    SHARED.update_file(_path(), change, _lock, {}, **_DUMP)


def _post(request):
    return save(request.user, request.body, time.time())


# A device is handed nothing quiet hours keep, through push's hook (as ALERTS.DEVICES is set there).
PUSH.HIDE[0] = hider
ROUTES = {
    ("GET", "/api/alerts/quiet-hours"): ("viewer", lambda request: view(request.user, time.time())),
    ("POST", "/api/alerts/quiet-hours"): ("viewer", _post),
}
