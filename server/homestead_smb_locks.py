"""Share-root locks. The elected replica samples, admins can review a specific incident."""
import os
import time

import homestead_alerts as ALERTS
import homestead_leader as LEADER
import homestead_shared as SHARED
import homestead_smb_sessions as SESSIONS

LOCK = SHARED.SharedLock("smb-locks", strict=True, bounded=True, timeout=3)
WAIT = 120
GAP = 150
COOLDOWN = 900
ERROR = "Could not verify SMB locks. No automatic disconnects until checks resume."


def _path():
    return os.path.join(SHARED.DIR, "smb-locks.json")


def _load():
    return SHARED.read_json(_path(), {})


def _save(state):
    SHARED.write_json(_path(), state, durable=True)


def view():
    state = _load()
    stale = time.time() - (state.get("checked") or 0) > GAP
    return {"automatic": state.get("automatic") is True, "checked": state.get("checked"),
            "warning": state.get("warning") or (ERROR if stale and state.get("checked") else ""),
            "locks": [] if stale else state.get("locks", []), "last": state.get("last")}


def _notice(row, title, body):
    return {"key": "smb-lock:" + row["id"], "admins": True, "urgent": True, "href": "/shares",
            "title": title, "body": body, "category": "degraded", "severity": "degraded"}


def _alerts(state):
    facts = [_notice(row, f"{row['share']} has an exclusive folder lock",
                     f"{row['device']} may be blocking other devices. Review Network shares.")
             for row in state["locks"] if row["persistent"]]
    ALERTS.observe({"smb-lock": facts})


def _restore(state, get, ns, name, token, automatic):
    # Resolve only a server-observed token. The client never supplies a pod, PID or share.
    current, target, _ = SESSIONS.snapshot(get, ns, name)
    row = next((r for r in current if r["id"] == token and r["safe"]), None)
    reviewed = next((r for r in state["locks"] if r["id"] == token and r["safe"]), None)
    if not row or not reviewed:
        raise ValueError("The lock or open files changed. Check again before restoring access.")
    if automatic and not LEADER.is_leader():
        return
    # Persist the attempt before sending it. An ambiguous outcome, failover or
    # a client immediately reconnecting must not cause a disconnect loop.
    now = time.time()
    state["last"] = {"at": now, "share": row["share"], "device": reviewed["device"],
                     "automatic": automatic, "verified": False, "id": token}
    _save(state)
    try:
        SESSIONS.release(target, row)
        time.sleep(1)
        after, _, _ = SESSIONS.snapshot(get, ns, name)
        if any(item["share"] == row["share"] for item in after):
            raise ValueError("The share is still locked.")
    except Exception:
        state.update(locks=[], warning="Could not confirm the lock cleared. Check the share again.")
        _save(state)
        ALERTS.note(_notice(reviewed, f"Check access to {row['share']}", state["warning"]))
        raise ValueError(state["warning"]) from None
    state["last"]["verified"] = True
    state["locks"] = [r for r in state["locks"] if r["share"] != row["share"]]
    _save(state)
    ALERTS.note({**_notice(reviewed, f"Cleared a folder lock on {row['share']}",
                           f"Disconnected {reviewed['device']} from this share. Reopen the folder if needed."),
                 "severity": "info"})


def _sample(state, get, ns, name, automatic):
    now = time.time()
    previous = {r["id"]: r for r in state.get("locks", [])} if 0 <= now - (state.get("checked") or 0) <= GAP else {}
    try:
        rows, _, pod_ip = SESSIONS.snapshot(get, ns, name)
    except Exception:
        state.update(locks=[], checked=now, warning=ERROR)
        _save(state)
        ALERTS.observe({"smb-lock": None})
        return
    SESSIONS.devices(get, ns, name, pod_ip, [r for r in rows if r["id"] not in previous])
    observed = []
    for row in rows:
        prior = previous.get(row["id"], {})
        since = prior.get("since", now)
        safe_since = prior.get("safe_since") if prior.get("safe") and row["safe"] else None
        observed.append({"id": row["id"], "share": row["share"], "safe": row["safe"],
                         "device": prior.get("device") or row.get("device") or SESSIONS.UNKNOWN,
                         "since": since, "persistent": now - since >= WAIT,
                         "safe_since": safe_since or now})
    state.update(locks=observed, checked=now, warning="")
    _save(state)
    _alerts(state)
    last = state.get("last") or {}
    if not automatic or state.get("automatic") is not True or now - last.get("at", 0) < COOLDOWN:
        return
    for row in observed:
        if (row["safe"] and row["device"] != SESSIONS.UNKNOWN and now - row["safe_since"] >= WAIT
                and last.get("id") != row["id"]):
            _restore(state, get, ns, name, row["id"], True)
            _alerts(state)
            break


def tick(get, ns, name, enabled):
    if not LEADER.is_leader():
        return
    with LOCK:
        state = _load()
        if enabled:
            _sample(state, get, ns, name, True)
        elif state.get("checked"):
            state.update(locks=[], checked=None, warning="")
            _save(state)
            _alerts(state)


def action(get, ns, name, body):
    if not isinstance(body, dict):
        raise ValueError("Review the SMB lock action first.")
    with LOCK:
        state = _load()
        if body == {"action": "check"}:
            _sample(state, get, ns, name, False)
        elif (set(body) == {"action", "enabled", "confirm"} and body["action"] == "automatic"
              and type(body["enabled"]) is bool and body["confirm"] is True):
            state["automatic"] = body["enabled"]
            state["locks"] = []
            state["checked"] = None
            _save(state)
        elif (set(body) == {"action", "id", "confirm"} and body["action"] == "restore"
              and body["confirm"] is True and isinstance(body["id"], str)):
            if not state.get("checked") or not 0 <= time.time() - state["checked"] <= GAP:
                raise ValueError("This lock check has expired. Check again.")
            _restore(state, get, ns, name, body["id"], False)
            _alerts(state)
        else:
            raise ValueError("Review the SMB lock action first.")
        return view()
