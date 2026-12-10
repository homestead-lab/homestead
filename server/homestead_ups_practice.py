"""Practise UPS shutdown: the UPS shutdown rule's own code, end to end,
against a made-up power cut, stopping at the last step before anything
changes. An admin runs it from Settings > Connections > UPS, whether the rule
is on or off, to see what a power cut would do without powering anything off.

What it runs, in order, all of it the rule's:
- one real read of the UPS, to show what the rule would see now;
- decide() over simulated readings for the trigger picked (on battery for the
  set time, or a runtime below the limit),
  in simulated time, so it takes seconds, not minutes;
- the countdown record's writes (_swap, then _mark) in a record of its own,
  PRACTICE_KEY, never the real countdown;
- check(): the shutdown record and the real, read-only shutdown review
  against the real cluster;
- then, where the rule would call start(), it reports what would happen.

It cannot start the shutdown: it is given a ReviewOnly, two plain functions
that read the shutdown's record and review it, and no code here names a
start (tests/test_ups_practice.py checks both). It raises the alert a real
countdown raises, titled "Practice: ...", under keys of its own, to admins
only: in their bell and as a push to their devices. It is not critical, so
quiet hours hold its push as any other. It ends when the run ends (or, if
that fails, at the UPS loop's next round). The alert webhook does not get
it: the rule's alerts reach the webhook through the alert loop, which a
practice does not use. It refuses during a real power cut or shutdown, and
stops if one begins meanwhile.

Only the leading copy runs it. With several copies, a request that reaches
one that does not lead gets NOT_LEADING: a 503 marked retry, with a
Retry-After, that the dialog shows as a short notice to try again (the next
press may reach the leader). It is not forwarded: Homestead has no way to
pass a request to the leading copy. It is refused before anything else, so
it neither counts toward LIMIT nor touches a run going on the leader.
"""
import threading
import time
import uuid

import homestead_kube as KUBE
import homestead_leader as LEADER
import homestead_routes as ROUTER
import homestead_ups as UPS
import homestead_ups_rule as RULE

PRACTICE_KEY = "practice.json"          # its countdown record: never countdown.json
TRIGGERS = ("time", "runtime")
LIMIT, WINDOW = 4, 3600                 # practice runs an hour, from this copy
STEP = UPS.EVERY                        # seconds between simulated readings, as the loop reads
SOURCE = "ups-practice"                 # its alerts' source and key prefix: never the rule's
ALERT_KEYS = (SOURCE + ":on-battery", SOURCE + ":shutdown-blocked")
PRACTICE_WORDS = "Practice only: no power was cut and nothing shuts down. "
ENDED = ("Practice: The UPS shutdown practice ended", "Nothing was shut down. It was a practice run.")
STOPPED = "A real power cut began, so the practice stopped. The UPS rule takes over."
NOT_LEADING = "This copy of Homestead does not lead the cluster, so it cannot run a practice. Try again in a moment."
_lock = threading.Lock()
_runs = {"running": False, "at": [], "unended": False}


class ReviewOnly:
    """What a practice run is given of the cluster shutdown: its record and
    its review, which only read. There is no start to call."""
    __slots__ = ("state", "review")

    def __init__(self, state, review):
        self.state, self.review = state, review


def _review_only():
    """Two plain functions over the shutdown's state() and review(); the
    shutdown itself is not kept here, and nothing else of it is passed on."""
    shutdown = RULE._shutdown()
    read_state, read_plan = shutdown.state, shutdown.review
    del shutdown

    def state():
        return read_state()

    def review():
        return read_plan()
    return ReviewOnly(state, review)

def _readings(what, rule):
    """The made-up power cut: (monotonic seconds, ups.status words, runtime)
    for each simulated reading, every STEP seconds, until well past the limit."""
    rounds = rule["after_minutes"] * 60 // STEP + RULE.READINGS + 2
    below = rule["runtime_below_minutes"] * 60
    for n in range(rounds):
        mono = float(n * STEP)
        if what == "runtime":
            yield mono, ["OB"], float(max(1, below - 30))
        else:
            yield mono, ["OB"], None


def _real_cut():
    """Why a practice may not go on now, in fixed words, or None."""
    with UPS._lock:
        state = UPS.STATUS.get("state")
    if state == "battery":
        return "The UPS is on battery now. A practice run waits for mains."
    try:
        countdown = RULE._countdown_of(KUBE.get_optional(UPS._store()))
        journal = RULE._journal_state()
    except Exception as error:
        return UPS._said(error, "The UPS countdown or the cluster shutdown's record could not be read.")
    if countdown.get("outage"):
        return "A UPS countdown is running. A practice run waits until it ends."
    if journal and journal.get("phase") != "released":
        return "A cluster shutdown record exists. A practice run waits until it is recovered."
    return None


def _reading_now(cfg):
    """One read of the UPS: what the rule would see now. A failed read is
    said in fixed words (UPS._said)."""
    try:
        got = UPS.read_ups(cfg)
    except Exception as error:
        return {"error": UPS._said(error, UPS.READ_FAILED)}
    return {"state": got["power"], "runtime": got["runtime"], "charge": got["charge"], "flags": got["flags"],
            "driver": got["driver"]}


def _admins():
    """The accounts with the admin role: who gets a practice's alerts."""
    import homestead_auth as AUTH
    return {u["name"] for u in AUTH.list_users() if u.get("role") == "admin"}


def _alert(facts):
    """The practice's alerts, raised at once (urgent) for admins only, and
    pushed to their devices. A push that fails never stops the run."""
    import homestead_alerts as ALERTS
    import homestead_push as PUSH
    fresh = ALERTS.observe({SOURCE: [dict(f) for f in facts]})
    try:
        PUSH.wake(fresh, _admins())
    except Exception as error:
        print(f"ups practice: its push was not sent ({UPS._kind(error)})", flush=True)


def _end_alerts():
    import homestead_alerts as ALERTS
    for key in ALERT_KEYS:
        ALERTS.withdraw(key, *ENDED)


def _leftovers():
    """A new term as leader: a practice alert a crashed run left ends now."""
    if not _runs["running"]:
        try:
            _end_alerts()
        except Exception as error:
            print(f"ups practice: its alerts were not ended ({UPS._kind(error)})", flush=True)


def _end_if_left():
    """After each UPS round on the leader: a run whose end failed is ended now."""
    if _runs["unended"] and not _runs["running"]:
        _end_alerts()
        _runs["unended"] = False


LEADER.when_leading(_leftovers)
if _end_if_left not in UPS.ROUND_HOOKS:
    UPS.ROUND_HOOKS.append(_end_if_left)


def _fact(name, title, body, **more):
    # Not critical, so quiet hours hold it; for admins only (homestead_alerts).
    return {"key": f"{SOURCE}:{name}", "category": "outage", "severity": "degraded", "urgent": True, "admins": True,
            "title": "Practice: " + title, "body": (PRACTICE_WORDS + body)[:240],
            "href": "/system/cluster#clusterUps", "resolved": ENDED[0], **more}


def practise(body):
    """POST /api/ups/practice (admin): one practice run, for the trigger picked."""
    body = body if isinstance(body, dict) else {}
    what = body.get("trigger")
    if what not in TRIGGERS:
        raise ValueError("Pick what to practise: time on battery or runtime.")
    if not UPS._is_leader():
        return ROUTER.Reply(503, {"error": NOT_LEADING, "retry": True}, headers=(("Retry-After", "2"),))
    now = time.time()
    with _lock:
        if _runs["running"]:
            raise ValueError("A practice run is going already. Wait for it to end.")
        _runs["at"] = [t for t in _runs["at"] if 0 <= now - t < WINDOW]
        if len(_runs["at"]) >= LIMIT:
            return ROUTER.Reply(429, {"error": f"At most {LIMIT} practice runs an hour. Try again later."})
        _runs["running"] = True
    try:
        return _run(what, now)
    finally:
        with _lock:
            _runs["running"] = False
        try:
            _end_alerts()
        except Exception:
            _runs["unended"] = True     # the UPS loop's next round tries again (_end_if_left)
            raise


def _run(what, now):
    cfg = UPS.load()
    if not cfg["host"]:
        raise ValueError("Set up the UPS before a practice run.")
    try:
        rule = {**RULE.load_rule(), "on": True}
    except UPS.Unreadable:
        raise ValueError("The UPS shutdown rule's settings could not be read. Save them again first.") from None
    if what == "runtime" and not rule["runtime_below_minutes"]:
        raise ValueError("The runtime limit is off, so there is nothing to practise for it.")
    stop = _real_cut()
    if stop:
        raise ValueError(stop)
    reading = _reading_now(cfg)
    if reading.get("state") == "battery":
        raise ValueError("The UPS is on battery now. A practice run waits for mains.")
    with _lock:         # only a run that starts counts toward LIMIT; a refusal does not
        _runs["at"].append(now)
    lb = reading.get("state") == "mains" and "LB" in (reading.get("flags") or [])
    out = {"ok": True, "trigger": what, "reading": reading, "plan": None, "blockers": [],
           "lb_on_mains": lb, "lb_words": RULE.LB_ON_MAINS_WORDS if lb else ""}
    try:
        _clear()
        return {**out, **_simulate(what, rule, now)}
    finally:
        _clear()


def _clear():
    """The practice record, empty: before a run (over whatever a crashed run
    left) and after it."""
    KUBE.update_json(UPS._store(), PRACTICE_KEY, lambda _: {}, replace=True)


def _status(view, mono, runtime):
    """The status a real round would have had at this simulated reading, for
    the alert text the rule's own functions write."""
    return {"state": "battery", "battery_for": mono, "battery_gap": False, "battery_partial": False,
            "charge": None, "runtime": runtime, "flags": [], "rule": view}


def _simulate(what, rule, now):
    """The made-up power cut through the rule's code, up to where it would
    call start()."""
    outage = "practice-" + uuid.uuid4().hex[:12]
    memory, record, view, facts = dict(RULE.FORGOTTEN), {}, None, []
    for count, (mono, flags, runtime) in enumerate(_readings(what, rule), start=1):
        seen = {"state": "battery", "flags": flags, "fresh": True, "runtime": runtime, "wall": now + mono, "look": None}
        view, record, memory = RULE.decide(seen, rule, record, memory, mono, outage)
        if not facts:       # the first reading of a cut: what reaches a phone first
            status = _status(view, mono, runtime)
            facts.append(_fact("on-battery", "The UPS is on battery",
                               (UPS._battery_body(status, now) + RULE.battery_sentence(status)).strip()))
            _alert(facts)
        if view["phase"] == "start":
            break
    else:
        return {"outcome": "held", "words": "The made-up power cut did not reach a limit.", "reason": ""}
    done = {"reason": view["reason"], "after": int(mono), "readings": count}
    RULE._swap({}, record, PRACTICE_KEY)        # _run() emptied it before the run
    if _real_cut():
        return {**done, "outcome": "stopped", "words": STOPPED}
    try:
        given = _review_only()
    except Exception as error:
        print(f"ups practice: the cluster shutdown could not be read ({UPS._kind(error)})", flush=True)
        return {**done, "outcome": "held", "words": RULE.HOLD_WORDS["journal"] + "."}
    held, plan = RULE.check(record["outage"], view, given)
    if _real_cut():
        return {**done, "outcome": "stopped", "words": STOPPED}
    if held and held["hold"] == "blocked":
        count = held["blocker_count"]
        facts.append(_fact("shutdown-blocked", "The UPS shutdown cannot start",
                           f"The cluster shutdown is blocked by {RULE.plural(count, 'check')}. In a real power cut "
                           "Homestead never forces it.", signals={"blockers": count}))
        _alert(facts)
        return {**done, "outcome": "blocked", "words": f"The shutdown would be blocked by {RULE.plural(count, 'check')}.",
                "blockers": list((plan or {}).get("blockers") or [])}
    if held:
        return {**done, "outcome": "held", "words": held["reason"] + "."}
    if not UPS._is_leader():
        return {**done, "outcome": "held", "words": RULE.HOLD_WORDS["leading"] + "."}
    RULE._mark(record["outage"], uuid.uuid4().hex[:16], now, PRACTICE_KEY)
    # Here the rule calls start(). The practice stops.
    return {**done, "outcome": "start", "words": "The shutdown would start now.",
            "plan": {"hosts": len(plan.get("nodes") or []), "apps": int(plan.get("pods") or 0),
                     "volumes": int(plan.get("volumes") or 0), "vms": len(plan.get("vms") or [])}}


# Its route and who may use it (homestead_routes.py): admins only, and no AI
# agent tool reaches it (tests/test_mcp.py, ADMIN_UI_ONLY).
ROUTES = {
    ("POST", "/api/ups/practice"): ("admin", lambda request: practise(request.body)),
}
