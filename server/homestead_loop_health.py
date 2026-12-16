"""Homestead's own background tasks, watched (#1733).

Settings > About > Homestead's health shows each background task as ok,
late or failing (homestead_self_health.loop_states), and so does /metrics;
nothing else did. Schedules, housekeeping and jobs raise alerts for their own
items, but a task that raised every round, or hung, was silent unless someone
opened Settings, and a leader whose tasks hung kept the lease, so no other
copy took over.

- alert_facts() is an alert source (homestead_overview_server): one alert
  per task that is late (a leader-only one judged from this term's start
  too), or keeps failing (FAIL_ROUNDS rounds in a row, 2 for a task that runs
  every half hour or less often, and for at least FAIL_FLOOR seconds; one
  failed round, as at a cold start, is not an alert), naming it as Settings
  does. A round a data move's freeze or fence held on purpose (Held) is not
  a failure, and ends a run of failures. Jobs and Alerts are
  critical, the others degraded. The Alerts task cannot raise its own alert
  while it hangs: for that the remedy is the hand-over below.
- stuck() is a reason for the leader to hand the lease over
  (homestead_leader.decline_when): its Alerts or Jobs task hangs, that is it
  has not finished a round, failed or not, for STUCK_ROUNDS times its period,
  and at least STUCK_FLOOR seconds, counted from when this term began. A
  first round that hangs before any beat counts from the term's start too
  (HEARTBEATS.begin). A task that finishes rounds but fails them does not
  hand over: another copy would fail the same way, and its alert says so.
  With one copy the lease is taken back after a lease's length, and is not
  handed over again for at least STUCK_FLOOR (the term starts again).
"""
import time

import homestead_heartbeats as HEARTBEATS
import homestead_leader as LEADER
import homestead_self_health as SELF_HEALTH
import homestead_value_masks as VALUE_MASKS

CRITICAL = ("alerts", "jobs")
STUCK_ROUNDS = 10
STUCK_FLOOR = 300
FAIL_ROUNDS = 3
FAIL_ROUNDS_SLOW = 2        # for a task whose period is SLOW or longer
SLOW = 1800
FAIL_FLOOR = 300
HREF = "/settings?tab=about#selfHealthCard"


def _ago(seconds):
    minutes = max(1, int(seconds // 60))
    return f"{minutes} minute{'' if minutes == 1 else 's'}" if minutes < 120 else f"{minutes // 60} hours"


def _keeps_failing(row, now):
    """Whether row (a heartbeat) has failed FAIL_ROUNDS rounds in a row (2 for a
    task that runs every half hour or less often), for at least FAIL_FLOOR
    seconds, and its last error was not a hold."""
    if (row.get("held_at") or 0) >= (row.get("error_at") or 0) > 0:
        return False
    rounds = FAIL_ROUNDS_SLOW if (row.get("every") or 0) >= SLOW else FAIL_ROUNDS
    return row.get("fails", 0) >= rounds and now - (row.get("failing_since") or now) >= FAIL_FLOOR


def _late_this_term(row, now, since):
    """A leader-only task is judged from this term's start too: a copy that
    leads again after a long standby has old beats, not a late task."""
    if not row.get("leader_only") or not since:
        return True
    return now - max(row.get("last_ok") or 0, since) > max(3 * (row.get("every") or 0), 120)


def facts(loops, now, rows, since=0):
    """The alerts for loops (loop_states' rows) at now; rows are the heartbeats
    they were made from, since when this copy has led (0: not leading)."""
    out = []
    for loop in loops:
        if loop["state"] not in ("failing", "late"):
            continue
        row = rows.get(loop["name"]) or {}
        if loop["state"] == "failing" and not _keeps_failing(row, now):
            continue
        if loop["state"] == "late" and not _late_this_term(row, now, since):
            continue
        critical = loop["name"] in CRITICAL
        if loop["state"] == "failing":
            title = f"Homestead task failing: {loop['label']}"
            error = VALUE_MASKS.cut(VALUE_MASKS.strip_url_secrets(loop.get("error") or ""), 160)
            failed = f"Its last {row['fails']} rounds failed, over {_ago(now - row['failing_since'])}"
            body = f"{failed}: {error}" if error else f"{failed}."
        else:
            title = f"Homestead task not running: {loop['label']}"
            body = (f"It last finished a round {_ago(now - loop['last_ok'])} ago." if loop.get("last_ok")
                    else "It has not finished a round since Homestead started.")
        out.append({"key": f"self-loops:{loop['name']}", "category": "outage" if critical else "degraded",
                    "severity": "critical" if critical else "degraded", "title": title,
                    "body": body + " Homestead keeps trying.", "href": HREF})
    return out


def alert_facts(now=None):
    """This copy's own tasks, as alerts (the leader evaluates alerts)."""
    now = time.time() if now is None else now
    rows = HEARTBEATS.heartbeats()
    return facts(SELF_HEALTH.loop_states(rows, {}, LEADER.is_leader(), now), now, rows, LEADER.leading_since())


def stuck(rows, since, now, begun=()):
    """Why a leader since `since` should hand the lease over, or "": its Alerts
    or Jobs task hangs (no round finished, whatever its outcome). A task in
    begun with no row yet hangs in its first round."""
    if not since:
        return ""
    for name in CRITICAL:
        row = rows.get(name)
        if not row and name not in begun:
            continue
        row = row or {}
        limit = max(STUCK_ROUNDS * (row.get("every") or 0), STUCK_FLOOR)
        idle = now - max(row.get("seen") or 0, row.get("last_ok") or 0, since)
        if idle > limit:
            return f"its {SELF_HEALTH.LOOP_WORDS.get(name, name)} task has not finished a round for {_ago(idle)}"
    return ""


def _stuck_now():
    return stuck(HEARTBEATS.heartbeats(), LEADER.leading_since(), time.time(), HEARTBEATS.BEGUN)


LEADER.decline_when(_stuck_now)
