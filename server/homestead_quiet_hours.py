"""Quiet hours: each person can set hours, on chosen days and in their own
time zone, in which pushes for alerts that are not critical will wait. This
part keeps the setting and works out its windows; nothing is held yet.

Kept per person in quiet-hours.json on the data volume (any copy, any
restart). A row not as this module writes it reads as Off.
"""
import copy
import datetime
import os
import re
import time
import zoneinfo

import homestead_shared as SHARED

FILE = "quiet-hours.json"
# Day numbers are 0 (Monday) to WEEK - 1 (Sunday); a next start is found within a week.
WEEK = 7
# Strict, so never a lock of this process only: every copy takes it. This instance serves
# save() and forget_user().
_lock = SHARED.SharedLock("quiet-hours", strict=True)
_DUMP = {"separators": (",", ":"), "sort_keys": True, "mode": 0o600}
_CLOCK = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")


def _path():
    return os.path.join(SHARED.DIR, FILE)


def _users(data):
    users = data.get("users") if isinstance(data, dict) else None
    return users if isinstance(users, dict) else {}


def _row(raw):
    """The one reader of a person's row: a clean copy, or None when any part
    of it is not as this module writes it."""
    if not isinstance(raw, dict) or type(raw.get("on")) is not bool:
        return None
    row = {"on": raw["on"]}
    row.update({k: raw.get(k) for k in ("start", "end", "days", "tz") if k in raw or row["on"]})
    days = row.get("days", [0])
    good = (all(isinstance(row.get(k, "00:00"), str) and _CLOCK.fullmatch(row.get(k, "00:00")) for k in ("start", "end"))
            and isinstance(days, list) and days and all(type(d) is int and 0 <= d < WEEK for d in days)
            and isinstance(row.get("tz", ""), str))
    return copy.deepcopy(row) if good else None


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


def _shown(row, now):
    row = row or {"on": False}
    shown = {"on": row["on"], "start": row.get("start"), "end": row.get("end"), "days": list(row.get("days") or []),
             "tz": row.get("tz"), "quiet_now": False, "until": None, "next": next_start(row, now)}
    quiet = window(row, now)
    if quiet:
        shown.update(quiet_now=True, until=quiet[1])
    return shown


def view(user, now):
    """Raises SHARED.Unreadable when the file is there but unreadable: the answer
    says so, never Off. A row that cannot be read shows as Off."""
    return _shown(_row(_users(SHARED.read_json(_path(), {})).get(user)) if user else None, now)


def save(user, body, now):
    """The setting, from now on, also during its own window. Off keeps the times
    for next time. Saved again unchanged: nothing is written."""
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
            return SHARED.Unchanged(old)
        row = users[user] = {**old, **(wanted or {}), "on": wanted is not None}
        return row

    return _shown(SHARED.update_file(_path(), change, _lock, {}, durable=True, **_DUMP), now)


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


ROUTES = {
    ("GET", "/api/alerts/quiet-hours"): ("viewer", lambda request: view(request.user, time.time())),
    ("POST", "/api/alerts/quiet-hours"): ("viewer", _post),
}
