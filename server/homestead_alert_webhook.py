"""Alerts to a webhook: Generic JSON, ntfy or Gotify (#741, part 2).

Push reaches the browsers and phones that subscribed. An admin can also send
alerts - a host not ready, a drive failing, a backup that failed, an app out
of restarts - to one webhook of their own, from Settings > Connections. Off
until set, so nothing changes for anyone who does not.

Everything that makes a webhook safe is part 1's (homestead_outage), used
here rather than copied: the address check, the formats, where a webhook may
go (every resolved address checked, loopback, link-local and metadata never,
a LAN address only when an admin allowed it, no redirect), the address shown
only up to its host, and Send a test's limit. What is sent is what push
says: each alert once as it is raised, worsens or clears (homestead_alerts
already keeps an unchanged condition from repeating), from the leader only,
at or above the minimum severity chosen.

Kept in alert-webhook.json beside alerts.json, readable only by Homestead:
the address can carry a token anywhere after its host.
"""
import os
import queue
import threading
import time

import homestead_alerts as ALERTS
import homestead_counters as COUNTERS
import homestead_leader_state as LEADER_STATE
import homestead_log_view as LOG_VIEW
import homestead_outage as OUTAGE
import homestead_routes as ROUTER
import homestead_shared as SHARED

SEVERITIES = ("info", "degraded", "critical")
DEFAULT_SEVERITY = "degraded"
# A burst - a host going down takes its apps with it - is cut short with one summary.
MAX_PER_ROUND = 10
# Alerts sent and not yet cleared, so a clear is sent for each even when the
# alert eased below the level chosen before it cleared (the leader's, shared).
SENT = "alert-webhook-sent"
MAX_SENT = 500
# Calls that did not go through, tried again for up to an hour, at most 50
# (the oldest are dropped first when more pile up), and the failing streak
# (#1732). A change of webhook (off, on, a new address) bumps the generation
# and starts afresh: what waited for one address never goes to another.
OUTBOX = "alert-webhook-outbox"
FAILING = "alert-webhook-failing"
GENERATION = "alert-webhook-generation"
RETRY_FOR = 3600
MAX_WAITING = 50
RETRY_FIRST = 60
RETRY_MAX = 600
# Calls failing this long is an alert in the bell, never sent to the webhook itself.
WEBHOOK_FAILING = 600
OWN = "alert-webhook:"
# Answers about the call itself: sent again, it is refused again. Dropped at
# once and counted. Anything else (no answer, 401/403 a token being fixed, 404 a
# route still loading, 5xx, 408, 429) is tried again for the hour (#1732).
REFUSED = (400, 405, 411, 413, 414, 415, 422)
_lock = SHARED.SharedLock("alert-webhook")
_last = {}
# One sender, in the order the rounds came: a slow webhook never has a clear
# overtake its alert, nor do threads pile up behind it.
_queue = queue.Queue()
_worker = []


def _path():
    return os.path.join(ALERTS.DATA_DIR, "alert-webhook.json")


def load():
    """The webhook as kept, token and all - never for the browser - or None."""
    cfg = SHARED.read_json(_path(), {})
    return cfg if cfg.get("webhook") else None


def clean(value, before=None):
    """{"webhook", "format", "min_severity", "lan"?} as given, checked; None for off.
    An address shown hidden keeps the stored one, only on the same scheme, host and port."""
    value = value if isinstance(value, dict) else {}
    before = before or {}
    url = OUTAGE.webhook_url(OUTAGE.restore(OUTAGE.webhook_url(value.get("webhook")), before.get("webhook")))
    if not url:
        return None
    fmt = str(value.get("format") or "generic")
    if fmt not in OUTAGE.FORMATS:
        raise ValueError("the webhook format is generic, ntfy or gotify")
    least = str(value.get("min_severity") or DEFAULT_SEVERITY)
    if least not in SEVERITIES:
        raise ValueError("send alerts from info, degraded or critical up")
    out = {"webhook": url, "format": fmt, "min_severity": least}
    if value.get("lan"):
        out["lan"] = True
    return out


def save(value):
    """Admin-only (ROUTES): the webhook, checked as part 1 checks an outage webhook's."""
    given = value.get("webhook") if isinstance(value, dict) else ""
    with _lock:
        try:
            before = (load() or {}).get("webhook")
        except Exception:
            before = None
        # Turning it off needs nothing kept, so it works even when the store cannot be read.
        cfg = clean(value, load()) if str(given or "").strip() else None
        if cfg:
            try:
                OUTAGE.destination(cfg["webhook"], bool(cfg.get("lan")))
            except OUTAGE.Refused as error:
                raise ValueError(str(error)) from None
            except OSError:
                pass    # not found now: checked again at each call
            SHARED.write_json(_path(), cfg, mode=0o600)
        else:
            try:
                os.remove(_path())
            except FileNotFoundError:
                pass
        if not cfg or cfg["webhook"] != before:
            # Off, on or a new address: it starts afresh, and a round still
            # running for the one before writes nothing back (_send_round).
            LEADER_STATE.put(GENERATION, _generation() + 1)
            LEADER_STATE.put(SENT, [])
            LEADER_STATE.put(OUTBOX, [])
            LEADER_STATE.put(FAILING, {})
    return {"ok": True, **public(),
            "detail": "Alerts go to the webhook" if cfg else "Alerts go to no webhook"}


def _last_call():
    shared, _ = LEADER_STATE.get("alert-webhook")
    mine = _last.get("call")
    if isinstance(shared, dict) and (not mine or shared.get("at", 0) > mine.get("at", 0)):
        return LOG_VIEW.everywhere(shared)
    return LOG_VIEW.everywhere(mine)


def public(cfg=None):
    """As anyone may read it: the address only up to its host."""
    cfg = cfg if cfg is not None else load()
    if not cfg:
        return {"webhook": "", "format": "generic", "min_severity": DEFAULT_SEVERITY, "lan": False, "last": None}
    return {"webhook": OUTAGE.hide(cfg["webhook"]), "format": cfg.get("format", "generic"),
            "min_severity": cfg.get("min_severity", DEFAULT_SEVERITY), "lan": bool(cfg.get("lan")), "last": _last_call()}


TAGS = {"critical": "rotating_light", "degraded": "warning", "info": "information_source"}
LEVEL = {"critical": "high", "degraded": "default", "info": "low"}


def notice(entry):
    """What ntfy and Gotify show for one alert: its title, its body, a level and a tag."""
    resolved = entry.get("phase") == "resolved"
    severity = entry.get("severity", "info")
    return {"agent": "Homestead alerts", "title": entry.get("title") or "Homestead",
            "message": entry.get("body") or entry.get("title") or "",
            "level": "default" if resolved else LEVEL.get(severity, "default"),
            "tags": "white_check_mark" if resolved else TAGS.get(severity, "house")}


def body(entry):
    """Generic JSON: the alert's fields, and a sentence as text, content and message for chat services."""
    title, detail = entry.get("title") or "", entry.get("body") or ""
    sentence = f"{title}: {detail}" if detail else title
    return {"event": "alert", "phase": entry.get("phase", "raised"), "severity": entry.get("severity", "info"),
            "category": entry.get("category", ""), "key": entry.get("key", ""), "title": title, "body": detail,
            "href": entry.get("href", "/"), "at": entry.get("at") or round(time.time()),
            "text": sentence, "content": sentence, "message": sentence}


def _wanted(entry, least):
    return entry.get("category") not in ALERTS.PRIVATE and \
        SEVERITIES.index(entry.get("severity") if entry.get("severity") in SEVERITIES else "info") >= SEVERITIES.index(least)


def _record(result):
    if result.get("ok") is False:
        COUNTERS.notification_failed("alert_webhook")
    _last["call"] = result
    LEADER_STATE.put("alert-webhook", result)


def _sent():
    found, _ = LEADER_STATE.get(SENT)
    return [k for k in found if isinstance(k, str)] if isinstance(found, list) else []


def _generation():
    found, _ = LEADER_STATE.get(GENERATION)
    return found if isinstance(found, int) else 0


def _waiting():
    found, _ = LEADER_STATE.get(OUTBOX)
    # One an earlier version queued goes out as one queued now.
    return [{**w, "entry": ALERTS._plain_fact(w["entry"])} for w in found if isinstance(w, dict) and isinstance(w.get("entry"), dict)] \
        if isinstance(found, list) else []


def _failing():
    found, _ = LEADER_STATE.get(FAILING)
    return LOG_VIEW.everywhere(found) if isinstance(found, dict) and found.get("since") else {}


def _pick(fresh, least, sent, waiting):
    """The alerts to send: at or above the level, and the clear of any alert
    sent before, whatever its severity now (it may have eased first). An alert
    that cleared while its raise still waits to go out sends neither: the
    waiting calls for its key are taken back (#1732)."""
    picked, coming = [], set()
    for e in fresh or []:
        key = e.get("key")
        if str(key or "").startswith(OWN):
            continue       # the bell's word that the webhook fails: news only where the webhook is not
        if e.get("phase") == "resolved":
            for w in list(waiting):
                if w["entry"].get("phase") == "resolved":
                    continue
                if w["entry"].get("key") == key:
                    waiting.remove(w)
                elif key in w.get("covers", ()):    # a summary no longer speaks for it
                    w["covers"] = [k for k in w["covers"] if k != key]
            if key in sent or key in coming:
                picked.append(e)
        elif _wanted(e, least):
            picked.append(e)
            coming.add(key)      # its clear in this same round follows it
    return picked


def _summary(left):
    """One call for what a burst left out: how many, and whether they cleared."""
    cleared = all(e.get("phase") == "resolved" for e in left)
    worst = max((e.get("severity", "info") for e in left), key=lambda s: SEVERITIES.index(s) if s in SEVERITIES else 0)
    return {"phase": "resolved" if cleared else "raised", "severity": worst, "category": "summary", "key": "summary",
            "title": "More alerts cleared" if cleared else "More alerts",
            "body": f"{len(left)} more alerts {'cleared' if cleared else 'too'}: open Homestead to see them all"}


def _enqueue(run):
    if not (_worker and _worker[0].is_alive()):
        def work():
            while True:
                job = _queue.get()
                try:
                    job()
                except Exception as error:
                    print(f"alert webhook: {str(error)[:160]}", flush=True)
                finally:
                    _queue.task_done()
        _worker[:] = [threading.Thread(target=work, name="alert-webhook", daemon=True)]
        _worker[0].start()
    _queue.put(run)


def _refused(error):
    """A call the receiver answered and refused for what it is (REFUSED)."""
    words = str(error)
    return any(words.startswith(f"HTTP {code}") for code in REFUSED)


def _alerts(n):
    return f"{n} alert{'' if n == 1 else 's'}"


def _send_round(fresh, now):
    """One round, on the sender's thread: the new calls join what waits, then
    what is due goes out oldest first. A key counts as sent only once its call
    went through, so a clear follows only an alert the receiver has."""
    with _lock:
        # One snapshot of the webhook as it is now: a round queued before a
        # change of webhook sends nothing of the old one to the new address.
        cfg, generation = load(), _generation()
        if not cfg:
            return 0
        sent, waiting, failing = _sent(), _waiting(), _failing()
    picked = _pick(fresh, cfg.get("min_severity", DEFAULT_SEVERITY), set(sent), waiting)
    calls = [{"entry": e, "first": now} for e in picked[:MAX_PER_ROUND]]
    if len(picked) > MAX_PER_ROUND:
        left = picked[MAX_PER_ROUND:]
        calls.append({"entry": _summary(left), "first": now,
                      "covers": [e.get("key") for e in left if e.get("phase") != "resolved" and e.get("key")],
                      "clears": [e.get("key") for e in left if e.get("phase") == "resolved" and e.get("key")]})
    waiting += calls
    # An hour of tries is enough: what is older is over or stale by now.
    expired = sum(1 for w in waiting if now - w.get("first", now) > RETRY_FOR)
    waiting = [w for w in waiting if now - w.get("first", now) <= RETRY_FOR]
    over = max(0, len(waiting) - MAX_WAITING)
    waiting = waiting[over:]       # the oldest are dropped first
    result = None
    if waiting and now >= failing.get("retry_at", 0):
        result = {"at": round(now), "ok": True, "sent": 0}
        done, refused, failed = 0, 0, False
        for w in waiting[:MAX_PER_ROUND + 1]:
            e = w["entry"]
            try:
                OUTAGE.post(cfg["webhook"], body(e), cfg.get("format", "generic"), bool(cfg.get("lan")), notice(e))
            except Exception as error:
                result.update(ok=False, error=OUTAGE.scrub(str(error), cfg["webhook"])[:200])
                if not _refused(error):
                    failed = True
                    break               # the receiver is away: the rest wait their turn
                done += 1               # refused for what it is: sent again, refused again
                refused += 1
                continue
            done += 1
            result["sent"] += 1
            key = e.get("key")
            if e.get("phase") == "resolved":
                sent = [k for k in sent if k != key]
            else:
                for k in ([key] if key and key != "summary" and not e.get("event") else []) + list(w.get("covers", ())):
                    if k not in sent:
                        sent.append(k)
            if w.get("clears"):
                sent = [k for k in sent if k not in w["clears"]]
        waiting = waiting[done:]
        if refused:
            result["error"] = f"{result['error']}; {_alerts(refused)} refused and dropped"
        if failed:
            streak = failing.get("streak", 0) + 1
            failing = {"since": failing.get("since") or now, "streak": streak, "error": result["error"],
                       "tried": now,
                       # Backing off: 1, 2, 4, 8, then every 10 minutes.
                       "retry_at": now + min(RETRY_MAX, RETRY_FIRST * 2 ** (streak - 1))}
        else:
            failing = {}
    if expired or over:
        notes = [result["error"]] if result and result.get("error") else []
        last = "" if notes else (failing.get("error") or (_last_call() or {}).get("error") or "")
        if expired:
            notes.append(f"{_alerts(expired)} could not be sent within an hour and "
                         f"{'was' if expired == 1 else 'were'} dropped" + (f" (last error: {last})" if last else ""))
        if over:
            notes.append(f"{_alerts(over)} dropped: more than {MAX_WAITING} were waiting")
        result = {**(result or {"sent": 0}), "at": round(now), "ok": False, "error": "; ".join(notes)}
    if not waiting:
        failing = {}       # nothing left to try: nothing is failing now
    with _lock:
        # Turned off or pointed elsewhere while this round ran: save() reset
        # what it had to, and this round's state is not that webhook's.
        if _generation() != generation:
            return len(calls)
        LEADER_STATE.put(SENT, sent[-MAX_SENT:])
        LEADER_STATE.put(OUTBOX, waiting)
        LEADER_STATE.put(FAILING, failing)
    if result:
        _record(result)
    return len(calls)


def deliver(fresh, start=None, now=None):
    """Sends the alerts just raised, worsened or cleared, and what earlier
    rounds could not, one round after another on Homestead's own sender, so a
    slow webhook holds up nothing. Called every alert round, even with nothing
    new, so what waits is tried again."""
    try:
        cfg = load()
    except Exception as error:
        _record({"at": round(time.time()), "ok": False, "error": str(error)[:200]})
        return 0
    if not cfg:
        return 0
    if not fresh and not _waiting():
        return 0
    (start or _enqueue)(lambda: _send_round(fresh, now or time.time()))
    return len(fresh or [])


def alert_facts(now=None):
    """The bell's own word while calls to the webhook are being tried and
    failing, for WEBHOOK_FAILING seconds: it reaches devices by push, not by
    the webhook. Gone at the next call that goes through, when nothing is left
    to try, or when the webhook is turned off."""
    failing = _failing()
    now = now or time.time()
    if not failing or now - failing["since"] < WEBHOOK_FAILING or not load():
        return []
    waiting = len(_waiting())
    if not waiting:
        return []
    return [{"key": f"{OWN}failing", "category": "degraded", "severity": "degraded",
             "title": "The alert webhook is not taking alerts",
             "resolved": "The alert webhook is taking alerts again",
             "body": (f"Calls to the alert webhook have failed for {int((now - failing['since']) // 60)} minutes: "
                      f"{failing.get('error') or 'no answer'}. {_alerts(waiting)} "
                      f"{'waits' if waiting == 1 else 'wait'}; Homestead tries each again for up to an hour "
                      "after it was raised."),
             "signals": {"condition": 1}, "href": "/settings?tab=connections"}]


def test_webhook(b):
    """Send a test now, in the format chosen in the dialog (saved or not); part 1's limit."""
    url = OUTAGE.webhook_url(b.get("webhook"))
    if not url:
        raise ValueError("type the webhook address to test")
    fmt = str(b.get("format") or "generic")
    if fmt not in OUTAGE.FORMATS:
        raise ValueError("the webhook format is generic, ntfy or gotify")
    stored = load() if OUTAGE.HIDDEN in url else None
    url = OUTAGE.webhook_url(OUTAGE.restore(url, (stored or {}).get("webhook")))
    if not OUTAGE._allow_test():
        return ROUTER.Reply(429, {"error": f"At most {OUTAGE.TEST_LIMIT} tests a minute. Wait a little and send it again."})
    sample = {"phase": "raised", "severity": "info", "category": "test", "key": "test",
              "title": "Homestead", "body": "A test alert from Homestead"}
    shown = {**notice(sample), "level": "default", "tags": "test_tube"}
    what = {"ntfy": "ntfy", "gotify": "Gotify"}.get(fmt, "The webhook")
    try:
        OUTAGE.post(url, {**body(sample), "event": "test"}, fmt, True, shown)    # an admin's test may reach the LAN
    except Exception as error:
        return {"ok": False, "detail": f"{what} did not take it: {OUTAGE.scrub(str(error), url)[:200]}"}
    return {"ok": True, "detail": f"{what} took the test"}


ROUTES = {
    ("GET", "/api/alerts/webhook"): ("viewer", lambda request: public()),
    ("POST", "/api/alerts/webhook"): ("admin", lambda request: save(request.body)),
    # Admin-only: it sends a request from inside the cluster to any address typed.
    ("POST", "/api/alerts/webhook/test"): ("admin", lambda request: test_webhook(request.body)),
}
