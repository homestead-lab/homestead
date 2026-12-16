"""Each background task says when it last did its work, and what went wrong
if it did not, so Settings > Homestead can say whether Homestead is healthy
rather than only whether it answers.

A task that runs on the leader only beats there; the leader shares those
beats (homestead_leader_state) so a page another replica answers shows them
too, instead of "standby" for every one.
"""
import threading
import time

import homestead_leader as LEADER
import homestead_leader_state as LEADER_STATE
from homestead_storage_journal import Held

HEART = {}
_heart_lock = threading.Lock()
BEGUN = set()       # tasks whose loop has started, beaten or not (homestead_loop_health)
SHARE_EVERY = 30


def heartbeats():
    """Each background task's last beat, copied under the lock."""
    with _heart_lock:
        return {k: dict(v) for k, v in HEART.items()}


def begin(name):
    """Say name's loop has started: a first round that hangs, before any beat,
    still counts as a stuck task (homestead_loop_health.stuck)."""
    BEGUN.add(name)


def beat(name, every, error=None, leader_only=False):
    now = time.time()
    with _heart_lock:
        row = HEART.setdefault(name, {"every": every, "leader_only": leader_only, "last_ok": 0, "error": "", "error_at": 0})
        row["seen"] = now
        if error is None:
            row["last_ok"] = now
            row["error"] = ""
            row["fails"] = 0
        else:
            row["error"], row["error_at"] = str(error)[:200], now
            if isinstance(error, Held):
                # Held on purpose (a data move's freeze or fence): not a failure to
                # alert on, and it ends a run of failures (#1733).
                row["held_at"] = now
                row["fails"] = 0
            else:
                # Failed rounds in a row, and since when: one failure is not an alert (#1733).
                if not row.get("fails"):
                    row["failing_since"] = now
                row["fails"] = row.get("fails", 0) + 1
        # Only the leader shares: a standby replica's copy would replace the
        # leader's beats with its own, which has none of the leader's tasks.
        shared = ({k: dict(v) for k, v in HEART.items() if v.get("leader_only")}
                  if leader_only and LEADER.is_leader() else None)
    if shared is not None:
        # Written at once when a task starts or stops failing, else every SHARE_EVERY seconds.
        LEADER_STATE.put("heartbeats", shared, every=SHARE_EVERY,
                         key=tuple(sorted((k, bool(v["error"])) for k, v in shared.items())), now=now)


def leader_beats(max_age=600):
    """The leader's beats for its leader-only tasks, while fresh; {} if not."""
    value, _ = LEADER_STATE.get("heartbeats", max_age=max_age)
    return value if isinstance(value, dict) else {}
