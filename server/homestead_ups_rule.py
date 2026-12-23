"""The UPS shutdown rule: optional, off by default. With it on, a power cut
that reaches its limit starts the same cluster shutdown as the Shut down
cluster button (homestead_cluster_shutdown: the same review, the same checks,
the same token, the same job), on the leading copy only, with no person
present.

Every doubt resolves to not starting:
- only a fresh battery reading (OB, read this round, not late) moves the rule;
  silence, a late reading and no power state start nothing (the time goes on,
  below); OL with OB and a calibration (CAL) hold it: the count does not
  advance and nothing starts;
- the time on battery is real time since the power cut began, counted while
  the last fresh reading said on battery: a failed read, or a silence of any
  length, neither ends nor pauses it when the next fresh reading is on battery
  again (only that reading moves the rule, so nothing starts in the silence).
  Between two readings of this copy it is measured on the monotonic clock,
  else on the wall clock since the cut's latest reading; it is kept in the
  cluster (countdown.json) so a new leader or a restart carries on from it,
  until MAINS_READINGS fresh mains readings in a row end the power cut (a
  battery reading between them keeps the cut, its count and its marks). A
  wall clock that went back more than CLOCK_SLACK starts a new count: a clock
  set back is not time on battery. So does a silence longer than the runtime
  the UPS last reported on battery when the UPS then reports clearly more
  runtime than that (the battery recharged, so mains came back unseen), and
  any silence longer than that runtime plus SHUTDOWN_ALLOWANCE; with no
  runtime, a silence longer than the time limit plus SHUTDOWN_ALLOWANCE. That
  ends a cancelled or failed start too. After MISSED_READS failed reads in a
  row, the start needs two fresh battery readings in a row again. The time up to and after a reading that is
  not a clean battery reading (OL OB, CAL) is not counted; reads that keep
  failing during a countdown raise the countdown alert (READS_FAILING);
- only the time and runtime limits start it, each after READINGS readings in
  a row; low battery (LB) and a forced shutdown (FSD) never do, as a UPS
  reports them with too little battery left for the shutdown; the runtime limit is off by default, needs RUNTIME_AFTER seconds
  counted first, and is held when the UPS reports on mains no more runtime
  than the limit (a battery that recharges after a cut, or an ageing one),
  until a fresh mains reading reports clearly more than the limit
  (_clearly_more: RUNTIME_MARGIN or RUNTIME_MARGIN_PART of it, whichever is
  more) or the limit is saved again;
- a review that is not ready starts nothing, raises an alert with a count of
  what blocks it, and is tried again every REVIEW_EVERY seconds; it is never
  forced;
- a disk being set up or erased holds the start for DISK_WAIT seconds at most,
  counted as time on battery from the first review that found one and kept in
  the countdown record (disk_wait), so a restart, a new leader or another disk
  change never starts the wait again. Then the shutdown goes ahead and its
  record names the disk change. On low battery or a forced shutdown it does
  not wait. A wait marks nothing: it is no attempt;
- the start is marked in the countdown record, with the version read, before
  start() is called, so a second caller sees it and never starts again in the
  same power cut; a mark with no shutdown behind it is said, never retried;
- nothing is counted while the rule is off, and a turn-on counts from zero.

decide() is the one place the rule decides; it does no I/O. rule_round() is the
loop's part: it reads what decide() needs, saves what it returns and, when it
says start, calls trigger(). Homestead sends the UPS no command, ever.
"""
import datetime
import json
import math
import os
import time
import uuid

import homestead_kube as KUBE
import homestead_leader as LEADER
import homestead_ups as UPS

RULE_KEY = "rule.json"              # the rule's settings, a record of its own
COUNTDOWN_KEY = "countdown.json"    # the power cut being counted, in the cluster
RULE_DEFAULTS = {"on": False, "after_minutes": 5, "runtime_below_minutes": 0}
RULE_RANGES = {"after_minutes": (1, 120), "runtime_below_minutes": (0, 120)}
RANGE_WORDS = {"after_minutes": "Minutes on battery is between 1 and 120.",
               "runtime_below_minutes": "Minutes of runtime is between 0 and 120."}
DISK_WAIT = 120                     # a running disk change holds the start this long at most
REVIEW_EVERY = 30                   # a blocked review is tried again this often
LOOK_EVERY = 30                     # a start's shutdown record is looked at this often
LOOK_FAILS = 3                      # failed looks in a row before the warning
# Seconds a start has to write its record and make progress: the coordinator
# pod may wait to be scheduled, pull its image and review the cluster before
# its first report. Only what is said depends on it: a mark is never retried.
START_GRACE = 300
READINGS = 2                        # readings in a row the time and runtime limits need
MAINS_READINGS = 3                  # fresh mains readings in a row that end a power cut (about 30 s)
RUNTIME_AFTER = 60                  # seconds counted on battery before the runtime limit can start it
CLOCK_SLACK = UPS.STALE_AFTER       # a wall clock this far behind the cut's latest reading is not yet set back
# Reads that keep failing during a countdown: the alert is raised at READS_FAILING
# failed reads among the last READS_WINDOW, and ends after READS_WINDOW good reads in a row.
READS_WINDOW = 5
READS_FAILING = 2
# Failed reads in a row after which the next battery reading starts a new run of
# readings in a row: the time is kept, but the start needs two fresh readings again.
MISSED_READS = UPS.FAILS_UNREACHABLE
# An assumption: no power cut stays unseen longer than the time limit (or the runtime
# last reported) plus the 30 minutes a cluster shutdown is given
# (homestead_cluster_shutdown.LIFETIME). Past that, the rule could not have shut down
# in time anyway, so a longer silence is taken as mains back unseen.
SHUTDOWN_ALLOWANCE = 1800
# A runtime is clearly more than another when it is higher by this many seconds or
# this part of it, whichever is more: an estimate moves with the load.
RUNTIME_MARGIN, RUNTIME_MARGIN_PART = 60, 0.1
RULE_FAILS = 3                      # rounds failed in a row before the warning
LB_ON_MAINS_FOR = 3600              # low battery on a mains reading is warned about for this long
ORIGIN = "ups"                      # homestead_cluster_shutdown.ORIGINS
ALERT_KEYS = ("ups:shutdown-started", "ups:shutdown-blocked", "ups:countdown-held", "ups:rule-unread",
              "ups:shutdown-not-started",
              "ups:rule-failing", "ups:shutdown-unread", "ups:runtime-limit-held", "ups:low-battery-on-mains")

# Why a rule holds, said in the card and the alerts.
HOLD_WORDS = {
    "store": "The UPS countdown record could not be read or saved",
    "rule": "The UPS shutdown rule's settings could not be read",
    "silent": "The UPS cannot be read",
    "ambiguous": "The UPS reports mains and battery at once (OL OB)",
    "calibrating": "The UPS is calibrating its battery (CAL)",
    "cancelled": "The UPS shutdown is cancelled for this power cut",
    "started": "The UPS rule started the cluster shutdown in this power cut",
    "unstarted": "The UPS rule could not shut the cluster down in this power cut. Shut it down by hand",
    "running": "A cluster shutdown is already running",
    "journal": "The cluster shutdown's record could not be read",
    "blocked": "The cluster shutdown review is not ready",
    "disk": "A disk is being changed. The cluster shutdown waits for it, at most 2 minutes",
    "changed": "The plan changed. Homestead reviews it again in 30 seconds",
    "leading": "This copy of Homestead stopped leading",
    "error": "The UPS shutdown rule failed this round",
}
CANCELLED_SHUTDOWN = "An admin cancelled the cluster shutdown of this power cut"
RUNTIME_HELD_WORDS = ("On mains, the UPS reported less runtime than the runtime limit. This happens while the battery "
                      "recharges after a power cut, or with an ageing battery. The runtime trigger is off until the UPS "
                      "reports clearly more than the limit on mains.")
LB_ON_MAINS_WORDS = "The UPS reports low battery while on mains. The battery may need replacing."
IDLE = UPS.RULE_IDLE
# This copy's memory of readings: how many in a row, the last one's monotonic
# time, how many in a row had a runtime below the limit, which reading of
# which power cut it last counted, and how many reads failed since the last.
FORGOTTEN = {"streak": 0, "last": None, "low": 0, "counted": None, "missed": 0}
_kind = UPS._kind


def fingerprint(rule):
    """The limits a count was made under: a change counts again from then."""
    return f"{rule['after_minutes']}:{rule['runtime_below_minutes']}"


def usable_runtime(value):
    """A runtime the rule goes by: a finite number of seconds above 0. A UPS
    that sends 0 on battery is taken as not reporting it, never as below the
    limit."""
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0
    return float(value) if ok else None


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _clearly_more(runtime, base):
    """A runtime higher than base by RUNTIME_MARGIN, or RUNTIME_MARGIN_PART of base."""
    return runtime > base + max(RUNTIME_MARGIN, base * RUNTIME_MARGIN_PART)


def _went_back(at, wall):
    """Whether this reading's wall clock (wall) is more than CLOCK_SLACK
    before the cut's latest reading (at): a clock set back, so the count
    starts again. A time that cannot be read counts as set back too."""
    if not (_finite(at) and _finite(wall)):
        return True
    return wall - at < -CLOCK_SLACK


# ---- settings and the countdown record ---------------------------------------
def _minutes(body, key):
    value = body.get(key, RULE_DEFAULTS[key])
    low, high = RULE_RANGES[key]
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(RANGE_WORDS[key]) from None
    if isinstance(value, bool) or number != value and str(number) != str(value).strip() or not low <= number <= high:
        raise ValueError(RANGE_WORDS[key])
    return number


def clean_rule(body):
    """The rule's settings, checked; ValueError names the field."""
    body = body if isinstance(body, dict) else {}
    return {"on": body.get("on") is True, "after_minutes": _minutes(body, "after_minutes"),
            "runtime_below_minutes": _minutes(body, "runtime_below_minutes")}


def _json_key(cm, key):
    """The JSON object stored under key, {} when absent; UPS.Unreadable when
    it is there but not an object."""
    text = ((cm or {}).get("data") or {}).get(key)
    if text is None:
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        raise UPS.Unreadable(f"{key} is not JSON.") from None
    if not isinstance(value, dict):
        raise UPS.Unreadable(f"{key} is not a JSON object.")
    return value


def _rule_of(cm):
    stored = _json_key(cm, RULE_KEY)
    try:
        return clean_rule({**RULE_DEFAULTS, **{k: v for k, v in stored.items() if k in RULE_DEFAULTS}})
    except ValueError:
        raise UPS.Unreadable(f"{RULE_KEY} has values out of range.") from None


def _countdown_of(cm, key=COUNTDOWN_KEY):
    stored = _json_key(cm, key)
    if "seconds" in stored and not (_finite(stored["seconds"]) and stored["seconds"] >= 0):
        raise UPS.Unreadable(f"{key} has no usable count.")
    return stored


def load_rule():
    """The rule's settings as stored, defaults filled in; UPS.Unreadable for
    a record that is not settings."""
    return _rule_of(KUBE.get_optional(UPS._store()))


RULE_UNREAD = "The UPS shutdown rule's settings could not be read."


def public_rule():
    """GET /api/ups/rule: the settings, or the defaults marked unreadable. A
    read that failed says so in fixed words (UPS._said), never its text."""
    try:
        return load_rule()
    except UPS.Unreadable:
        return {**RULE_DEFAULTS, "unreadable": True}
    except Exception as error:
        raise UPS.NotDone(UPS._said(error, RULE_UNREAD)) from None


def _write_rule(value):
    try:
        KUBE.update_json(UPS._store(), RULE_KEY, lambda _: dict(value), indent=1)
    except ValueError:      # the stored rule is not JSON: a save is what repairs it
        KUBE.update_json(UPS._store(), RULE_KEY, lambda _: dict(value), replace=True, indent=1)


def _check_runtime_limit(minutes):
    """A runtime limit is set only against the runtime the UPS reports now,
    on mains: a UPS that reports 12 minutes on mains would meet a 15-minute
    limit at once in any power cut."""
    status = UPS.shown_status()
    on_mains = status.get("state") == "mains" and not status.get("stale")
    if not on_mains:
        raise ValueError("Set a runtime limit while the UPS is on mains. Homestead checks it against the "
                         "runtime the UPS reports then.")
    runtime = usable_runtime(status.get("runtime"))
    if runtime is None:
        raise ValueError("The UPS reports no runtime, so a runtime limit cannot work. Set it to 0.")
    if minutes * 60 >= runtime:
        raise ValueError(f"The runtime limit must be below the {int(runtime // 60)} minutes the UPS reports now. "
                         "Set a lower limit, or 0 to turn it off.")


def _time_limit_warning(minutes):
    """A time limit the battery may not reach: said with the save, never
    refused. Only the newest reading counts, and only a fresh mains one
    with a runtime: on battery the runtime says how much is left, not how
    much a full battery holds."""
    status = UPS.shown_status()
    if status.get("state") != "mains" or status.get("stale"):
        return ""
    runtime = usable_runtime(status.get("runtime"))
    if runtime is None or minutes * 60 < runtime:
        return ""
    return (f"The battery may run out before the time limit. The UPS reports about {_about(runtime)} of runtime "
            f"on mains, and the limit is {_about(minutes * 60)} on battery.")


def _runtime_held():
    try:
        return bool(_countdown_of(KUBE.get_optional(UPS._store())).get("runtime_held"))
    except UPS.Unreadable:
        return False


def _drop(keys):
    """Take keys out of the countdown record; one that is not JSON is left
    as it is (decide() holds on it, so nothing is counted from it)."""
    try:
        KUBE.update_json(UPS._store(), COUNTDOWN_KEY,
                         lambda now: {k: v for k, v in (now if isinstance(now, dict) else {}).items() if k not in keys})
    except ValueError:
        pass


def save_rule(body):
    """POST /api/ups/rule (admin). Turning it on needs a UPS and the ticked
    box the dialog shows under the shutdown plan. A save ends a held runtime
    limit (checked again here), and this copy's readings in a row. A time
    limit the UPS reports too little runtime for is saved, with a warning."""
    body = body if isinstance(body, dict) else {}
    try:
        current = load_rule()
    except UPS.Unreadable:
        current = dict(RULE_DEFAULTS)
    new = clean_rule({**current, **{k: v for k, v in body.items() if k in RULE_DEFAULTS}})
    held = _runtime_held()
    if new["on"]:
        if not UPS.load()["host"]:
            raise ValueError("Set up the UPS before turning on the rule.")
        if not current["on"] and body.get("ack") is not True:
            raise ValueError("Tick the box to turn on the rule.")
        limit = new["runtime_below_minutes"]
        if limit and (not current["on"] or limit != current["runtime_below_minutes"] or held):
            _check_runtime_limit(limit)
    # A turn-on counts from zero: the count goes from the record, so the leader
    # counts again whichever copy took this save (decide: a record with no
    # "rule" counts from this reading, readings in a row included). Dropped
    # before the rule is saved (one key per write): a turn-on that fails
    # leaves the rule off, never on over an old count.
    if new["on"] and not current["on"]:
        _drop(("rule", "seconds"))
    _write_rule(new)
    if held:
        _drop(("runtime_held",))
    _saved[0] += 1          # readings counted while the rule was off or different start nothing now
    if not new["on"]:
        _withdraw("The UPS shutdown rule was turned off",
                  "Homestead no longer runs the cluster shutdown by itself in a power cut.")
    UPS._wake.set()
    warning = _time_limit_warning(new["after_minutes"]) if new["on"] else ""
    return {"ok": True, "rule": new, **({"warning": warning} if warning else {})}


def turn_off_for_removal():
    """Remove UPS: a rule that is on is turned off, so a UPS added later does
    not find it on. Its alerts are withdrawn by UPS._withdraw_alerts."""
    cm = KUBE.get_optional(UPS._store())
    if RULE_KEY not in ((cm or {}).get("data") or {}):
        return
    try:
        rule = _rule_of(cm)
    except UPS.Unreadable:
        rule = dict(RULE_DEFAULTS, on=True)
    if rule["on"]:
        _write_rule({**rule, "on": False})


def rule_on(store, before):
    """Whether the rule is on, for a round that failed: from the round's own
    read, else as the last round left it; on when the record cannot tell."""
    if not (store or {}).get("ok"):
        return bool((before or {}).get("on"))
    try:
        return _rule_of(store.get("cm"))["on"]
    except Exception:
        return True


def _withdraw(title, body):
    import homestead_alerts as ALERTS
    for key in ALERT_KEYS:
        ALERTS.withdraw(key, title, body)


class _Changed(ValueError):
    """The countdown record is not what this round decided from."""

    def __init__(self, current):
        super().__init__("The UPS countdown record changed meanwhile.")
        self.current = current


def _swap(expected, new, key):
    """Write new over the record under key only while it still is expected:
    the write names the version read (update_json), and on a conflict the
    new value is checked again, so a cancel or another copy's change is
    never written over. key is always given: no caller writes the real
    countdown by leaving it out."""
    def change(current):
        current = current if isinstance(current, dict) else {}
        if current != expected:
            raise _Changed(current)
        return new
    KUBE.update_json(UPS._store(), key, change)


def _mark(outage, attempt, now, key):
    """Mark this power cut's start, and when, in the record under key, before
    start() is called."""
    def change(current):
        current = current if isinstance(current, dict) else {}
        if current.get("outage") != outage or current.get("started") or current.get("cancelled"):
            raise _Changed(current)
        return {**current, "started": attempt, "marked_at": now}
    KUBE.update_json(UPS._store(), key, change)


def _failed(outage, attempt):
    """Keep in the record that this attempt's start() failed, beside its mark,
    so on every copy, after a restart and a rule save, the start gets no
    grace: its journal decides (_look), and a hold that cannot read the
    journal says it as not started (_mark_said)."""
    def change(current):
        current = current if isinstance(current, dict) else {}
        if current.get("outage") != outage or current.get("started") != attempt:
            raise _Changed(current)
        return {**current, "failed": attempt}
    KUBE.update_json(UPS._store(), COUNTDOWN_KEY, change)


def _unmark(outage, attempt):
    """Take back this attempt's mark: only after start() refused before it
    wrote anything, and only this attempt's own mark."""
    def change(current):
        current = current if isinstance(current, dict) else {}
        if current.get("outage") != outage or current.get("started") != attempt:
            raise _Changed(current)
        return {k: v for k, v in current.items() if k not in ("started", "marked_at")}
    KUBE.update_json(UPS._store(), COUNTDOWN_KEY, change)


RUNS_ALREADY = "The cluster shutdown has started. Cancel it from Shut down cluster until the power handover."


def cancel():
    """POST /api/ups/cancel (admin): no shutdown in this power cut, low
    battery included; only MAINS_READINGS fresh mains readings in a row end
    the cancel, however long the UPS is silent before them. A mark whose shutdown runs is cancelled from that
    shutdown; one whose shutdown failed, was cancelled or never ran is
    cancelled here."""
    try:
        journal = _journal()
    except Exception as error:
        raise ValueError(f"The cluster shutdown's record could not be read ({_kind(error)}). Try again.") from None

    def change(current):
        current = current if isinstance(current, dict) else {}
        if not current.get("outage"):
            raise ValueError("There is no UPS countdown to cancel.")
        origin = (journal or {}).get("origin") or {}
        ours = bool(journal) and origin.get("by") == ORIGIN and origin.get("outage") == current["outage"]
        if current.get("started") and ours and journal.get("phase") not in ("failed", "released") \
                and not journal.get("cancelled"):
            raise ValueError(RUNS_ALREADY)
        return {**current, "cancelled": True}
    KUBE.update_json(UPS._store(), COUNTDOWN_KEY, change)
    _withdraw("The UPS shutdown was cancelled", "An admin cancelled the UPS shutdown for this power cut.")
    UPS._wake.set()
    return {"ok": True}


# ---- the decision: pure ------------------------------------------------------
def decide(seen, rule, countdown, memory, mono, new_id):
    """What the rule does with this round's reading. No I/O, no clock.

    seen: {"state", "fresh", "flags", "runtime", "wall", "look"}: the UPS
    state after this round, whether this round read a power state that is
    not late, the round's wall-clock time (to count time between copies and
    to find a clock set back) and,
    when the countdown carries a started mark, what the shutdown record says
    of it ("running", "spent": ran to its power handover and was released,
    "cancelled": an admin cancelled it, "none": no shutdown behind the mark,
    "unread": the record could not be read; None: not looked at).
    rule: the settings, or None when they could not be read. countdown: the
    stored record ({} for none), or None when it could not be read.
    memory: this copy's memory of readings (FORGOTTEN keys). mono: this
    reading's monotonic time. new_id: the id a new power cut gets.

    Returns (view, record, memory): view["phase"] is idle, counting (with
    "left" seconds), start, or held (with "hold" and "reason"); record is
    what to store (None: nothing; equal to countdown: no write)."""
    state, flags, fresh = seen.get("state"), set(seen.get("flags") or ()), bool(seen.get("fresh"))
    wall, look = seen.get("wall"), seen.get("look")
    runtime = usable_runtime(seen.get("runtime"))
    below = rule["runtime_below_minutes"] * 60 if rule else 0
    clean = fresh and state == "battery" and "OL" not in flags and "CAL" not in flags
    before = {**FORGOTTEN, **(memory or {})}
    if clean:
        # After MISSED_READS failed reads in a row, this reading starts the readings in a row again.
        again = int(before["missed"] or 0) >= MISSED_READS
        memory = {"streak": 1 if again else int(before["streak"] or 0) + 1, "last": mono, "counted": before["counted"],
                  "low": (1 if again else int(before["low"] or 0) + 1) if below and runtime is not None and runtime < below
                  else 0, "missed": 0}
    elif fresh:     # a reading that is not a clean battery one ends the readings in a row
        memory = dict(FORGOTTEN)
    else:           # no reading this round (a failed read): nothing is known, so nothing ends
        memory = {**before, "missed": int(before["missed"] or 0) + 1}
    on = bool(rule and rule.get("on"))
    if not on:                          # nothing counts while the rule is off or unreadable
        memory = dict(FORGOTTEN)
    # The runtime limit held: the UPS reports, on mains, no more runtime than
    # the limit. Set here, kept in the record through every cut, ended by a
    # fresh mains reading above the limit (a battery that has recharged) or a save.
    # It ends only clearly above the limit (_clearly_more), so an estimate that moves with the load does not
    # set and end it reading by reading.
    on_mains = fresh and state == "mains" and on and bool(below) and runtime is not None
    recharged = on_mains and _clearly_more(runtime, below)
    runtime_held = (bool((countdown or {}).get("runtime_held")) and not recharged) or (
        on_mains and below >= runtime)

    def view(phase, hold="", reason="", left=None, record=None):
        record = record or {}
        counting = "seconds" in record and not record.get("started") and not record.get("cancelled")
        return {**IDLE, "phase": phase, "hold": hold, "reason": reason or HOLD_WORDS.get(hold, ""),
                "left": left, "seconds": float(record.get("seconds") or 0.0), "countdown": counting, "on": on,
                "runtime_held": runtime_held, "marked": bool(record.get("started"))}

    def done(shown, record):
        if record is not None and runtime_held:
            record = {**record, "runtime_held": True}
        return shown, record, memory

    def frozen(record):
        """Time left on a held countdown, as it stood."""
        if rule and "seconds" in record:
            return max(0.0, rule["after_minutes"] * 60 - record["seconds"])
        return None

    def silence(record):
        """Seconds since the cut's latest battery reading: on this copy's
        monotonic clock when this copy counted that reading, else on the wall
        clock."""
        if before["last"] is not None and before["counted"] == (record.get("outage"), record.get("seq")):
            return max(0.0, mono - before["last"])
        at = record.get("at")
        return max(0.0, wall - at) if _finite(at) and _finite(wall) else 0.0

    def since(record):
        """Seconds on battery since the cut's latest reading; none after a
        reading that was not a clean battery reading."""
        return 0.0 if record.get("paused") else silence(record)

    def too_long(record):
        """Mains came back unseen during a silence, so this is another cut:
        the silence is longer than the runtime the UPS last reported on
        battery and the UPS now reports clearly more than that (the battery
        recharged). A battery still running down reports less, and an
        estimate that moves with the load not clearly more, so near its end
        a silence does not restart the count. Whatever the UPS reports, a
        silence longer than that runtime plus SHUTDOWN_ALLOWANCE does; with
        no runtime, one longer than the time limit plus SHUTDOWN_ALLOWANCE."""
        last, quiet = record.get("runtime"), silence(record)
        if _finite(last):
            if quiet > last + SHUTDOWN_ALLOWANCE:
                return True
            if runtime is not None:
                return quiet > last and _clearly_more(runtime, last)
        return quiet > rule["after_minutes"] * 60 + SHUTDOWN_ALLOWANCE

    def counted(record):
        """This reading is the cut's latest: a later one only adds time when
        this copy counted the one before it (another copy may have since)."""
        record = {**record, "seq": int(record.get("seq") or 0) + 1, "at": wall}
        if runtime is not None:         # what a later silence is measured against (too_long)
            record["runtime"] = runtime
        memory["counted"] = (record["outage"], record["seq"])
        return record

    if countdown is None:
        return done(view("held", "store"), None)
    record = {k: v for k, v in countdown.items() if k != "runtime_held"}
    if state == "off":                  # no UPS
        return done(view("idle", reason="No UPS is read"), {})
    if fresh and state == "mains":      # power is back: after MAINS_READINGS in a row the power cut is over
        run = int(record.get("mains") or 0) + 1
        if not record.get("outage") or run >= MAINS_READINGS:
            return done(view("idle", reason="On mains"), {})
        # A blip, until more mains readings follow: the cut, its count and its marks are kept,
        # and the time from this reading on is not counted.
        record = {**record, "mains": run, "paused": True}
        return done(view("idle", reason="On mains"), record)
    if record.get("started") and look == "spent":
        record = {}                     # its shutdown ran to the end and was recovered: a new cut
    # While the mark's shutdown runs, or nothing can tell, the record stays as it is.
    pinned = bool(record.get("started")) and look in (None, "running", "unread")
    # A started or cancelled mark holds for the whole cut, however long the UPS
    # is silent: only MAINS_READINGS fresh mains readings (above) or a spent shutdown end it.
    marked = bool(record.get("started") or record.get("cancelled"))
    # A silence too long for one cut ends a cancelled or failed start too; a shutdown that runs keeps its mark.
    if fresh and state == "battery" and record.get("outage") and (
            not marked and _went_back(record.get("at"), wall) or not pinned and rule and too_long(record)):
        record = {}                     # the clock was set back, or the silence was too long for one cut
    kept = {k: record[k] for k in ("outage", "started", "failed", "cancelled", "marked_at", "at", "seq") if k in record} \
        if record.get("started") or record.get("cancelled") else {}
    if state == "unread":               # the UPS settings cannot be read: keep only the marks
        return done(view("idle", reason="No UPS is read"), kept)
    if rule is None:
        return done(view("held", "rule", record=kept), kept)
    if not on:
        return done(view("idle", reason="The rule is off"), kept)
    if fresh and state == "battery" and not pinned:
        record = {k: v for k, v in record.items() if k != "mains"}   # a battery reading: the cut goes on
    if record.get("started") or record.get("cancelled"):
        if clean and not pinned:        # the cut's latest reading, for a clock set back
            record = counted({k: v for k, v in record.items() if k != "paused"})
        if record.get("cancelled"):
            shown = view("held", "cancelled", record=record)
        elif look == "cancelled":       # a person's decision, not a failure
            shown = view("held", "cancelled", reason=CANCELLED_SHUTDOWN, record=record)
        else:
            hold = {"none": "unstarted", "unread": "journal"}.get(look, "started")
            shown = view("held", hold, record=record)
        return done(shown, record)
    if not fresh or state != "battery":
        if record.get("mains"):         # the last fresh reading was mains: no countdown runs
            return done(view("idle", reason="On mains"), record)
        if "seconds" in record:
            # The time goes on in the silence; only a fresh battery reading counts it in.
            left = frozen(record)
            left = None if left is None else max(0.0, left - since(record))
            return done(view("held", "silent", left=left, record=record), record)
        return done(view("idle", reason="Waiting for a battery reading"), record)
    if "OL" in flags or "CAL" in flags:
        # Not a clean battery reading: the time up to the next clean one is not counted.
        if "seconds" in record:
            record = {**record, "paused": True}
        hold = "ambiguous" if "OL" in flags else "calibrating"
        return done(view("held", hold, left=frozen(record), record=record), record)
    if not record.get("outage"):
        record = {"outage": new_id}
    if record.get("rule") != fingerprint(rule):     # a new cut, turned on or changed: counts from now
        record = {"outage": record["outage"], "rule": fingerprint(rule), "seconds": 0.0}
        # Readings in a row too: none before this one counts toward a limit.
        memory.update(streak=1, low=int(bool(below and runtime is not None and runtime < below)))
    else:
        step = since(record)
        record = {k: v for k, v in record.items() if k != "paused"}
        record["seconds"] = round(float(record.get("seconds") or 0.0) + step, 1)
    record = counted(record)
    seconds, limit = record["seconds"], rule["after_minutes"] * 60
    if memory["streak"] >= READINGS:
        if below and not runtime_held and memory["low"] >= READINGS and seconds >= RUNTIME_AFTER:
            return done(view("start", reason=f"About {int(runtime // 60)} minutes of runtime left, below "
                                             f"{rule['runtime_below_minutes']}", record=record), record)
        if seconds >= limit:
            return done(view("start", reason=f"On battery for {rule['after_minutes']} minutes", record=record), record)
    left = max(0.0, limit - seconds)
    if below and runtime is not None and not runtime_held:
        left = min(left, max(0.0, runtime - below, RUNTIME_AFTER - seconds))
    return done(view("counting", left=left, record=record), record)


# ---- the loop's part -----------------------------------------------------------
_memory = {"term": None, **FORGOTTEN}
_review = {"outage": None, "at": None, "view": None, "audited": None, "past": False}
_looked = {"mark": None, "at": None, "look": None, "audited": None, "failed": None, "fails": 0}
_lb_mains = {"at": None}            # when this copy last saw LB on a mains reading (monotonic)
_reads = {"failed": [], "failing": False}   # this copy's last READS_WINDOW reads (True: failed)
QUIET_FOR = 60                      # a log line that repeats every round: at most this often (seconds)
_quiet = {"unsaved_at": None}       # when "the countdown was not saved" was last logged (monotonic)
_led = [0]                          # terms this copy has begun as leader (homestead_leader.when_leading)
_saved = [0]                        # rule saves on this copy (save_rule)


def _new_term():
    """This copy begins a term as leader: its readings in a row are another
    term's, and are forgotten at its next round."""
    _led[0] += 1


LEADER.when_leading(_new_term)


def forget():
    """This copy's memory of readings in a row, of its last review and of its
    last look at the shutdown record: gone on a leader change, a rule save,
    new settings and in tests."""
    _memory.update(term=None, **FORGOTTEN)
    _review.update(outage=None, at=None, view=None, audited=None, past=False)
    _looked.update(mark=None, at=None, look=None, audited=None, failed=None, fails=0)
    _lb_mains.update(at=None)
    _reads.update(failed=[], failing=False)
    _quiet.update(unsaved_at=None)


def _shutdown():
    """The cluster shutdown as the button's route makes it (review=True finds
    the image the helpers run)."""
    import homestead_cluster_shutdown as CLUSTER_SHUTDOWN
    return CLUSTER_SHUTDOWN.shutdown(review=True)


def _reader():
    """The cluster shutdown for reading its record only."""
    import homestead_cluster_shutdown as CLUSTER_SHUTDOWN
    return CLUSTER_SHUTDOWN.shutdown()


def _journal_state():
    return _reader().state()


def _journal():
    """The shutdown record's state, with whether the power handover was
    committed and whether it was cancelled (the cancel flag the shutdown
    keeps beside its state); None when there is none."""
    journal = _reader().read()
    if not journal:
        return None
    data = journal.get("data") or {}
    return {**json.loads(data.get("state") or "{}"), "committed": "commit" in data, "cancelled": bool(data.get("cancel"))}


def _ops():
    import homestead_operations as OPS
    return OPS


def _audit(entry):
    import homestead_audit as AUDIT
    AUDIT.emit(entry)


def _audit_line(event, detail):
    """One audit line for what the rule did, as the leader, in fixed words."""
    at = datetime.datetime.fromtimestamp(time.time(), datetime.timezone.utc)
    _audit({"v": 1, "at": at.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "replica": os.environ.get("HOSTNAME", ""), "via": "leader", "user": "homestead",
            "event": event, "method": "POST", "path": "/api/cluster/shutdown", "detail": detail[:160]})


def _set_view(view, status):
    """The rule's view, with the reading it was decided on (read_at): the
    on-battery alert waits for this reading's view (UPS.alert_facts)."""
    with UPS._lock:
        UPS.STATUS["rule"] = {**view, "read_at": status.get("read_at")}


def _look(record, now, mono):
    """What the shutdown record says of this cut's started mark, at most
    every LOOK_EVERY seconds: "running" (its shutdown runs, or a start is
    still within START_GRACE), "spent" (it ran to its power handover and was
    released), "cancelled" (an admin cancelled it), "unread" (the record
    could not be read) or "none" (no shutdown behind the mark: never written,
    failed, past its deadline, or still in its first phase with no progress
    after START_GRACE). A start() that raised (this copy saw it, or the
    record's "failed") gets no grace: only its journal can say it runs."""
    mark = (record.get("outage"), record.get("started"))
    # A start() that raised may still have begun the shutdown (a reply lost
    # after its pod was created): it only loses its grace, and the journal decides.
    doubted = _looked["failed"] == mark or bool(record.get("failed")) and record.get("failed") == record.get("started")
    if _looked["mark"] != mark:
        _looked.update(fails=0)
    elif _looked["at"] is not None and 0 <= mono - _looked["at"] < LOOK_EVERY:
        return _looked["look"]
    try:
        journal = _journal()
    except Exception as error:      # cannot tell: held as it is, and said after LOOK_FAILS
        print(f"ups rule: the cluster shutdown's record could not be read ({_kind(error)})", flush=True)
        _looked["fails"] += 1
        look = "unread"
    else:
        _looked["fails"] = 0
        state = journal or {}
        origin = state.get("origin") or {}
        ours = bool(journal) and origin.get("by") == ORIGIN and origin.get("outage") == record.get("outage")
        phase = state.get("phase")
        young = not doubted and _finite(record.get("marked_at")) and 0 <= now - record["marked_at"] < START_GRACE
        expired = _finite(state.get("deadline")) and now > state["deadline"] and phase != "handoff"
        stuck = phase == "preparing" and not state.get("progress") and not young
        if ours and phase == "released" and state.get("committed"):
            look = "spent"
        elif ours and state.get("cancelled"):
            look = "cancelled"
        elif ours and phase not in ("failed", "released") and not expired and not stuck:
            look = "running"
        elif not ours and young:        # start() may still be writing its record
            look = "running"
        else:
            look = "none"
    _looked.update(mark=mark, at=mono, look=look)
    return look


def _busy():
    """Why a countdown was not saved: a shutdown that runs (its write fence
    refuses every write), or the record itself."""
    try:
        journal = _journal_state()
    except Exception:
        return "store"
    return "running" if journal and journal.get("phase") not in ("released", "failed") else "store"


def rule_round(now, mono, *, fresh, still_leading, store):
    """The rule's part of one UPS round, on the leader, after the read. store
    is what this round's read of the UPS ConfigMap got ({"cm", "ok"}), passed
    in by step(); when that read failed, the rule holds."""
    term = (UPS._term[0], _led[0], _saved[0])
    if _memory["term"] != term:
        forget()
        _memory["term"] = term
    with UPS._lock:
        status = dict(UPS.STATUS)
    before = status.get("rule") or IDLE
    if not (store or {}).get("ok"):
        # The settings were not read this round: hold whatever was going on.
        _memory.update(FORGOTTEN)
        _set_view({**before, "phase": "held", "hold": "store", "reason": HOLD_WORDS["store"]}
                  if before.get("on") else dict(IDLE), status)
        return
    cm = store.get("cm")
    try:
        rule = _rule_of(cm)
    except UPS.Unreadable:
        rule = None
    try:
        countdown = _countdown_of(cm, COUNTDOWN_KEY)
    except UPS.Unreadable:
        countdown = None
    on = bool(rule and rule["on"])
    look = _look(countdown, now, mono) if on and (countdown or {}).get("started") else None
    flags = status.get("flags") or []
    seen = {"state": status["state"], "flags": flags, "runtime": status.get("runtime"),
            # Read this round, so not late: a late reading only exists while no round runs.
            "fresh": bool(fresh) and status["state"] in ("mains", "battery") and not status.get("fails"),
            "wall": now, "look": look}
    if seen["fresh"] and status["state"] == "mains" and "LB" in flags:
        _lb_mains["at"] = mono
    failing = _reads_failing(not seen["fresh"])
    view, record, memory = decide(seen, rule, countdown, {k: _memory[k] for k in FORGOTTEN}, mono,
                                  uuid.uuid4().hex[:16])
    _memory.update(memory)
    if record is not None and record != countdown:
        try:
            _swap(countdown, record, COUNTDOWN_KEY)
            _quiet["unsaved_at"] = None
        except Exception as error:      # not saved: a start never follows, and nothing was counted
            _memory["counted"] = None
            # While a shutdown runs, the write fence refuses every round's
            # write (a mains reading clearing the countdown): one line a minute.
            if _quiet["unsaved_at"] is None or mono - _quiet["unsaved_at"] >= QUIET_FOR:
                _quiet["unsaved_at"] = mono
                print(f"ups rule: the countdown was not saved ({_kind(error)}). "
                      "This line repeats at most once a minute.", flush=True)
            if view["phase"] in ("start", "counting"):
                view = _held(view, _busy())
    if view["phase"] == "start":
        view = trigger(record["outage"], view, now, mono, still_leading, past=_waited(record, flags))
    if view.get("hold") == "unstarted" and look == "none":    # a start that failed was audited by _attempt()
        kept = record or countdown or {}
        mark = kept.get("outage"), kept.get("started")
        if _looked["audited"] != mark and not (kept.get("failed") and kept.get("failed") == kept.get("started")):
            _looked["audited"] = mark
            _audit_line("ups-shutdown-unstarted", "the UPS rule marked a start in this power cut, "
                                                  "but no cluster shutdown runs for it")
    lb_on_mains = on and _lb_mains["at"] is not None and 0 <= mono - _lb_mains["at"] < LB_ON_MAINS_FOR
    # A UPS that reports no runtime turns the runtime limit off unsaid: the card says it.
    marks = record or countdown or {}
    doubted = _looked["failed"] == (marks.get("outage"), marks.get("started")) or \
        bool(marks.get("failed")) and marks.get("failed") == marks.get("started")
    said = _mark_said(view, before, doubted)
    # A mark said is a mark kept, never a countdown: a later hold keeps it so.
    _set_view({**view, "mark_said": said, **({"marked": True, "countdown": False} if said else {}), "no_runtime": bool(on and rule["runtime_below_minutes"] and seen["fresh"]
                                          and usable_runtime(seen["runtime"]) is None),
               "look_fails": _looked["fails"] if view.get("hold") == "journal" else 0,
               "lb_on_mains": lb_on_mains, "reads_failing": failing}, status)


def _reads_failing(failed):
    """Whether the UPS reads keep failing: READS_FAILING failed reads among
    the last READS_WINDOW raise it, and READS_WINDOW good reads in a row end
    it, so a link that fails now and then says so without flapping."""
    _reads["failed"] = (_reads["failed"] + [bool(failed)])[-READS_WINDOW:]
    count = sum(_reads["failed"])
    if count >= READS_FAILING:
        _reads["failing"] = True
    elif count == 0:
        _reads["failing"] = False
    return _reads["failing"]


def _mark_said(view, before, doubted=False):
    """Which of the mark's two alerts the view raises, "started" or
    "unstarted" (or ""): a hold that cannot tell (the shutdown's record, the
    countdown record or the rule's round could not be read) keeps the last
    one said, so neither ends and is raised again over a slow API server.
    With nothing said yet (a new leader), a start known to have raised
    (doubted) is guessed as not started, any other as started."""
    hold = view.get("hold")
    if hold == "unstarted":
        return "unstarted"
    if view.get("phase") == "started" or hold == "started":
        return "started"
    if view.get("marked") and hold in UNSURE:
        before = before or {}
        # What was said last, "" included (a cancel); a guess only for a view from before mark_said.
        guess = "unstarted" if doubted else "started" if hold == "journal" else ""
        return before["mark_said"] if "mark_said" in before else guess
    return ""


UNSURE = ("journal", "store", "error")      # holds that cannot tell what became of a mark


def _waited(record, flags):
    """Whether a disk change holds the start no longer: DISK_WAIT seconds on
    battery since a review first found one, or a battery about to end."""
    began = record.get("disk_wait")
    return bool({"LB", "FSD"} & set(flags)) or _finite(began) and record["seconds"] - began >= DISK_WAIT


def _waits(outage, seconds):
    """Keep in the record when this power cut's one wait for a disk change began."""
    def change(current):
        current = current if isinstance(current, dict) else {}
        if current.get("outage") != outage or "disk_wait" in current:
            raise _Changed(current)
        return {**current, "disk_wait": seconds}
    try:
        KUBE.update_json(UPS._store(), COUNTDOWN_KEY, change)
    except _Changed:
        pass                            # it began before, or the cut is another one
    except Exception as error:          # the next review tries again
        print(f"ups rule: the wait for a disk change was not saved ({_kind(error)})", flush=True)


def _held(view, hold, blockers=0):
    """A held view: the fixed words of HOLD_WORDS and a count of blockers,
    never their text: viewers read it (GET /api/ups, the shared status,
    alerts). Admins see the blockers in the Shut down cluster review."""
    return {**view, "phase": "held", "hold": hold, "reason": HOLD_WORDS[hold], "blocker_count": int(blockers)}


def trigger(outage, view, now, mono, still_leading, past=False):
    """Start the cluster shutdown for this power cut as the button does: a
    review, and start() with its token, only when the review is ready. A
    blocked review is looked at again every REVIEW_EVERY seconds; nothing is
    ever forced. past: a disk change is waited for no longer (_waited), so the
    plan is looked at again at once. Returns the view to show."""
    if _review["outage"] == outage and _review["past"] == past and _review["at"] is not None and mono - _review["at"] < REVIEW_EVERY:
        last = _review["view"] or _held(view, "blocked")
        return {**last, "seconds": view["seconds"], "left": view["left"]}
    _review.update(outage=outage, at=mono, past=past)
    _review["view"] = _attempt(outage, view, now, still_leading, past)
    outcome = (outage, _review["view"].get("hold"), _review["view"].get("blocker_count"))
    if outcome[1] == "disk" and _review["audited"] != outcome:
        _review["audited"] = outcome
        _audit_line("ups-shutdown-blocked", "the UPS rule waits up to 2 minutes for a disk change")
    if outcome[1] in ("blocked", "changed") and _review["audited"] != outcome:
        _review["audited"] = outcome
        _audit_line("ups-shutdown-blocked", "the UPS rule did not start the cluster shutdown: "
                    + (f"blocked by {plural(outcome[2], 'check')}" if outcome[1] == "blocked" else "the plan changed"))
    return _review["view"]


def plural(count, word):
    return f"1 {word}" if count == 1 else f"{count} {word}s"


def _weigh(view, plan, past):
    """What a plan that is not ready holds, or None when all that blocks it is a
    disk change waited for long enough (past)."""
    disk, blockers = plan.get("disk_blockers") or [], plan.get("blockers") or []
    others = [b for b in blockers if b not in disk]
    if disk and not others:
        return None if past else _held(view, "disk")
    return _held(view, "blocked", blockers=max(1, len(others if past else blockers)))


def check(outage, view, shutdown, past=False):
    """Everything the rule does before a start that only reads: the shutdown
    record, then the review. shutdown is anything with state() and review().
    Returns (held view, plan) when nothing may start (plan: the review, or
    None), or (None, plan) when the plan is ready, or blocked only by a disk
    change that is waited for no longer (past)."""
    try:
        journal = shutdown.state()
    except Exception as error:
        print(f"ups rule: the cluster shutdown's record could not be read ({_kind(error)})", flush=True)
        return _held(view, "journal"), None
    origin = (journal or {}).get("origin") or {}
    if journal and origin.get("by") == ORIGIN and origin.get("outage") == outage:
        return _held(view, "started"), None
    if journal and journal.get("phase") not in ("released", "failed"):
        return _held(view, "running"), None
    try:
        plan = shutdown.review()
    except Exception as error:
        print(f"ups rule: the shutdown review failed ({_kind(error)})", flush=True)
        return _held(view, "blocked", blockers=1), None
    return (None if plan.get("ready") else _weigh(view, plan, past)), plan


def _attempt(outage, view, now, still_leading, past=False):
    import homestead_cluster_shutdown as CLUSTER_SHUTDOWN
    try:
        shutdown = _shutdown()
    except Exception as error:
        print(f"ups rule: the cluster shutdown could not be read ({_kind(error)})", flush=True)
        return _held(view, "journal")
    held, plan = check(outage, view, shutdown, past)
    if plan and plan.get("disk_blockers"):
        _waits(outage, view["seconds"])
    if held:
        return held
    if not still_leading():
        return _held(view, "leading")
    attempt = uuid.uuid4().hex[:16]
    try:
        _mark(outage, attempt, now, COUNTDOWN_KEY)
    except _Changed as changed:
        current = changed.current
        return _held(view, "started" if current.get("started") else "cancelled" if current.get("cancelled") else "store")
    except Exception as error:
        print(f"ups rule: the start was not marked, so nothing started ({_kind(error)})", flush=True)
        return _held(view, "store")
    try:
        done = shutdown.start({"confirm": CLUSTER_SHUTDOWN.CONFIRM, "review_token": plan["review_token"]}, _ops(),
                              origin={"by": ORIGIN, "outage": outage, **({"past_disk_change": True} if past else {})})
    except Exception as error:
        # Taken back only when start() certainly wrote nothing: it refused
        # (a ValueError) and the journal, read again, is not this cut's.
        # Otherwise the mark stays (never again in this power cut), and the
        # start is said at once as not having shut the cluster down.
        try:
            after = shutdown.state()
            ours = ((after or {}).get("origin") or {}).get("outage") == outage
        except Exception:
            ours = None
        if ours is False and isinstance(error, ValueError):
            try:
                _unmark(outage, attempt)
            except Exception as again:
                print(f"ups rule: the mark could not be taken back ({_kind(again)})", flush=True)
            else:
                return _refused(outage, view, shutdown, plan, past)
        print(f"ups rule: the cluster shutdown start failed ({_kind(error)})", flush=True)
        _audit_line("ups-shutdown-unstarted", f"the UPS rule marked a start, but the start failed ({_kind(error)})")
        _looked["audited"] = _looked["failed"] = (outage, attempt)     # one line; "none" from now on
        try:
            _failed(outage, attempt)        # and on every copy, after a restart or a save
        except Exception as again:
            print(f"ups rule: the failed start was not kept in the record ({_kind(again)})", flush=True)
        return _held(view, "unstarted")
    _audit_line("ups-shutdown", f"started by the UPS rule: {view['reason'][:120]}")
    if still := ((done or {}).get("state") or {}).get("disk_change"):
        _audit_line("ups-shutdown", f"went ahead with a disk change still running: {still}")
    return {**view, "phase": "started", "hold": "", "blocker_count": 0}


def _refused(outage, view, shutdown, plan, past):
    """start() refused before it wrote anything. A plan that moved between
    the two reviews is said as such, not as a blocker; it is reviewed again
    at the next REVIEW_EVERY."""
    try:
        again = shutdown.review()
    except Exception as error:
        print(f"ups rule: the shutdown review failed ({_kind(error)})", flush=True)
        return _held(view, "blocked", blockers=1)
    if again.get("disk_blockers"):
        _waits(outage, view["seconds"])
    held = None if again.get("ready") else _weigh(view, again, past)
    if held:
        return held
    if again.get("review_token") != plan.get("review_token"):
        return _held(view, "changed")
    return _held(view, "blocked", blockers=1)


# ---- what people see -----------------------------------------------------------
def _about(seconds):
    minutes = max(1, int(seconds / 60 + 0.5))
    return "1 minute" if minutes == 1 else f"{minutes} minutes"


def battery_sentence(status):
    """One more sentence for the on-battery alert, by what the rule is doing."""
    view = status.get("rule") or IDLE
    if not view.get("on"):
        return ""
    phase, hold = view.get("phase"), view.get("hold")
    if phase == "counting" and view.get("left") is not None:
        return f" The cluster shutdown starts in about {_about(view['left'])} unless power returns."
    if hold == "unstarted":
        return " The UPS rule could not shut the cluster down. Shut it down by hand."
    if phase in ("start", "started") or hold == "started":
        return " The UPS rule started the cluster shutdown."
    if hold == "cancelled":
        return " The UPS shutdown is cancelled for this power cut."
    if hold == "blocked":
        return " The UPS rule cannot start the cluster shutdown yet."
    if hold == "disk":
        return " The cluster shutdown waits up to 2 minutes for a disk change to finish."
    if hold == "running":
        return " A cluster shutdown is already running."
    return ""


def facts(status, now):
    """The rule's alerts, from STATUS["rule"] only. Each link is written out
    (tests/test_alert_links.py reads them)."""
    view = status.get("rule") or IDLE
    out = []
    said = view.get("mark_said") if view.get("marked") and view.get("hold") in UNSURE else _mark_said(view, None)
    if said == "started":
        # Critical, so quiet hours never hold it: the cluster goes offline.
        out.append({"key": "ups:shutdown-started", "category": "outage", "severity": "critical", "urgent": True,
                    "title": "The UPS rule started the cluster shutdown",
                    "resolved": "The power is back, or the UPS rule's shutdown stopped",
                    "body": "The cluster goes offline: apps stop and the hosts stay off until turned on. Power "
                            "coming back does not stop it. An admin can cancel it until the power handover.",
                    "href": "/system/cluster#clusterUps"})
    if view.get("hold") == "blocked" and view.get("blocker_count"):
        # A count, never the review's words: every role that gets alerts and
        # pushes reads this. An admin sees what blocks it on the Cluster page.
        count = int(view["blocker_count"])
        out.append({"key": "ups:shutdown-blocked", "category": "outage", "severity": "critical", "urgent": True,
                    "title": "The UPS shutdown cannot start", "resolved": "The UPS shutdown is no longer blocked",
                    "body": f"The cluster shutdown is blocked by {plural(count, 'check')}. Homestead checks again every "
                            "30 seconds and never forces it. An admin sees what blocks it on the Cluster page.",
                    "href": "/system/cluster#clusterUps", "signals": {"blockers": count}})
    if said == "unstarted":
        out.append({"key": "ups:shutdown-not-started", "category": "outage", "severity": "critical", "urgent": True,
                    "title": "The UPS rule could not shut the cluster down",
                    "resolved": "The power cut the UPS rule could not shut the cluster down in is over",
                    "body": f"{HOLD_WORDS['unstarted']}.", "href": "/system/cluster#clusterUps"})
    silent = (view.get("hold") == "silent" and (status.get("fails", 0) >= UPS.FAILS_UNREACHABLE
                                                 or status.get("state") in ("unreachable", "no-status", "unread"))) \
        or (view.get("countdown") and view.get("phase") in ("counting", "held") and UPS._stale(status, now))
    failing = view.get("reads_failing") and view.get("phase") in ("counting", "held") \
        and view.get("hold") in ("", "silent")
    if view.get("countdown") and (silent or failing or view.get("hold") in ("store", "ambiguous", "calibrating",
                                                                           "journal")):
        left = view.get("left")
        stands = "" if not isinstance(left, (int, float)) else " The time limit has passed." if left <= 0 \
            else f" It stands at about {_about(left)} left."
        if silent or failing:
            # The time on battery goes on: only the start waits for fresh battery readings.
            title = "The UPS cannot be read during a shutdown countdown" if silent \
                else "UPS reads keep failing during a shutdown countdown"
            cause = "No fresh UPS reading came." if silent else "UPS reads keep failing."
            body = f"{cause} The time on battery is still counted, but the cluster shutdown starts only on " \
                   f"fresh battery readings.{stands}"
            resolved = "The UPS is read again during the shutdown countdown"
        else:
            title = "The UPS shutdown countdown is on hold"
            body = f"{HOLD_WORDS[view['hold']]}. The countdown is on hold and the cluster shutdown does not start " \
                   f"without a fresh battery reading.{stands}"
            resolved = "The UPS shutdown countdown is no longer on hold"
        out.append({"key": "ups:countdown-held", "category": "outage", "severity": "critical", "urgent": True,
                    "title": title, "resolved": resolved,
                    "body": body[:240], "href": "/system/cluster#clusterUps", "signals": {"condition": 1}})
    if view.get("hold") == "rule":
        out.append({"key": "ups:rule-unread", "category": "degraded", "severity": "degraded",
                    "title": "The UPS shutdown rule's settings could not be read",
                    "resolved": "The UPS shutdown rule's settings can be read again",
                    "body": "rule.json is not settings. The rule does not run until it is saved again in "
                            "Settings > Connections > UPS.", "href": "/system/cluster#clusterUps"})
    if view.get("hold") == "error" and view.get("on") and int(view.get("fails") or 0) >= RULE_FAILS:
        out.append({"key": "ups:rule-failing", "category": "degraded", "severity": "degraded",
                    "title": "The UPS shutdown rule cannot run",
                    "resolved": "The UPS shutdown rule runs again",
                    "body": f"The UPS shutdown rule failed {RULE_FAILS} rounds in a row, so it cannot start the "
                            "cluster shutdown in a power cut. Homestead's health gives the kind of error.",
                    "href": "/system/cluster#clusterUps"})
    if view.get("hold") == "journal" and int(view.get("look_fails") or 0) >= LOOK_FAILS:
        out.append({"key": "ups:shutdown-unread", "category": "degraded", "severity": "degraded",
                    "title": "The UPS shutdown's state cannot be read",
                    "resolved": "The UPS shutdown's state can be read again",
                    "body": f"The cluster shutdown's record could not be read {LOOK_FAILS} times in a row, so "
                            "Homestead cannot tell whether the UPS rule's shutdown runs. The rule starts no other.",
                    "href": "/system/cluster#clusterUps"})
    if view.get("on") and view.get("runtime_held"):
        out.append({"key": "ups:runtime-limit-held", "category": "degraded", "severity": "degraded",
                    "title": "The UPS runtime trigger is off for now",
                    "resolved": "The UPS runtime trigger is on again",
                    "body": RUNTIME_HELD_WORDS, "href": "/system/cluster#clusterUps"})
    if view.get("on") and view.get("lb_on_mains"):
        out.append({"key": "ups:low-battery-on-mains", "category": "degraded", "severity": "degraded",
                    "title": "The UPS reports low battery on mains",
                    "resolved": "The UPS no longer reports low battery on mains",
                    "body": LB_ON_MAINS_WORDS, "href": "/system/cluster#clusterUps"})
    return out


# Its routes and who may use them (homestead_routes.py). Every shutdown route
# is admin; viewers see whether the rule is on.
ROUTES = {
    ("GET", "/api/ups/rule"): ("viewer", lambda request: public_rule()),
    ("POST", "/api/ups/rule"): ("admin", lambda request: save_rule(request.body)),
    ("POST", "/api/ups/cancel"): ("admin", lambda request: cancel()),
}
