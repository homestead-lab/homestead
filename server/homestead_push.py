"""Web Push to installed Homestead apps, without a crypto package.

A push here carries no payload: it only wakes the app's service worker, which
then asks Homestead - over its own signed-in HTTPS connection - what the alert
was. Payloads would have to be encrypted (ECDH and AES-GCM), which the
standard library cannot do; an empty push needs only the VAPID signature that
proves which server sent it, and that is ECDSA, which homestead_ecdsa does.

Subscriptions are per device, each with the kinds of alert that device wants.
A subscription's endpoint is a URL Homestead will POST to, so only the push
services browsers actually use are accepted: anything else would let a signed-in
user point Homestead at an address inside the network.
"""
import base64
import homestead_counters as COUNTERS
import homestead_shared as SHARED
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import homestead_alerts as ALERTS
import homestead_ecdsa as EC

DATA_DIR = "/data"
CONTACT = "https://github.com/homestead-lab/homestead"
# Shared with any other Homestead replica on the same data volume.
_lock = SHARED.SharedLock("push")
_key_cache = {}

# The push services browsers subscribe to. Chrome and Edge on Android use FCM,
# Firefox autopush, Safari Apple's service, Edge on Windows WNS.
PUSH_HOSTS = ("fcm.googleapis.com", "push.services.mozilla.com", "push.apple.com",
              "notify.windows.com")
CATEGORIES = {
    "outage": "Critical conditions: hosts not ready, faulted volumes and critical drive warnings",
    "degraded": "Warnings: reduced protection, storage limits and workloads not ready",
    "jobs": "Failed jobs: background operations that need review",
    "joins": "Hosts joining: registration and readiness",
    "updates": "Updates: container images, host updates and platform upgrade results",
    "agents": "AI agents: requests waiting for someone to approve them",
    "logs": "Log alerts: a saved log search crossed its threshold (counts only, never the lines)",
}
DEFAULT_CATEGORIES = ["outage", "degraded", "jobs", "joins", "agents"]


# What bind() puts back for an argument it is not given: the module's own default,
# not the last bind's (a test's fake must not outlive the test).
_UNBOUND = {"CONTACT": CONTACT}


def bind(data_dir, contact=""):
    global DATA_DIR, CONTACT
    DATA_DIR = data_dir
    CONTACT = contact if contact else _UNBOUND["CONTACT"]


def _b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


# ------------------------------------------------------------------ keys
def _key_path():
    return os.path.join(DATA_DIR, "vapid.json")


def private_key():
    """This server's VAPID key, made once and kept with Homestead's data."""
    with _lock:
        if "private" in _key_cache:
            return _key_cache["private"]
        # A new key would orphan every browser subscribed with the old one,
        # so one is made only when the file is missing, never when it could
        # not be looked at.
        try:
            os.stat(_key_path())
            missing = False
        except FileNotFoundError:
            missing = True
        except OSError as error:
            raise SHARED.Unreadable(f"Homestead could not read vapid.json on its data volume ({error.strerror}), "
                                    "so it changed nothing; the saved key is kept") from error
        if missing:
            private = EC.new_private_key()
            SHARED.write_json(_key_path(), {"private": f"{private:064x}", "created": int(time.time())}, mode=0o600)
        else:
            saved = SHARED.read_json(_key_path(), {})
            try:
                private = int(saved["private"], 16)
            except (TypeError, KeyError, ValueError) as error:
                raise SHARED.Unreadable("vapid.json on Homestead's data volume does not hold a valid push key, "
                                        "so it changed nothing; the saved key is kept") from error
        _key_cache["private"] = private
        _key_cache["public"] = EC.public_bytes(EC.public_key(private))
        return private


def public_key():
    """The application server key browsers subscribe with, base64url."""
    private_key()
    return _b64(_key_cache["public"])


def vapid_authorization(endpoint, now=None):
    """The Authorization header a push service checks: a short ES256 token."""
    parsed = urllib.parse.urlparse(endpoint)
    header = _b64(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = _b64(json.dumps({"aud": f"{parsed.scheme}://{parsed.netloc}",
                              "exp": int((now or time.time()) + 12 * 3600), "sub": CONTACT},
                             separators=(",", ":")).encode())
    signing_input = f"{header}.{claims}".encode()
    signature = EC.signature_bytes(EC.sign(private_key(), signing_input))
    return f"vapid t={header}.{claims}.{_b64(signature)}, k={public_key()}"


# ------------------------------------------------------------ subscriptions
def _subs_path():
    return os.path.join(DATA_DIR, "push.json")


def _read():
    return SHARED.read_json(_subs_path(), [])


def _write(rows):
    SHARED.write_json(_subs_path(), rows, mode=0o600, indent=1)


def endpoint_allowed(endpoint):
    try:
        parsed = urllib.parse.urlparse(str(endpoint or ""))
        port = parsed.port
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or parsed.username or parsed.password or port not in (None, 443):
        return False
    return len(endpoint) <= 1024 and any(host == h or host.endswith("." + h) for h in PUSH_HOSTS)


def tag(endpoint):
    """A short name for one device, safe to keep beside an alert meant only for it."""
    return hashlib.sha256(str(endpoint).encode()).hexdigest()[:16]


def subscribe(user, subscription, categories=None, device="", replaces="", cursor=0):
    """Remembers a device. A browser swapping its subscription keeps its choices."""
    endpoint = str((subscription or {}).get("endpoint") or "")
    if not endpoint_allowed(endpoint):
        raise ValueError("that is not a push service this browser would use")
    with _lock:
        rows = _read()
        old = next((r for r in rows if r["endpoint"] in (endpoint, replaces) and r["user"] == user), None)
        if categories is None:
            categories = (old or {}).get("categories", DEFAULT_CATEGORIES)
        wanted = [c for c in CATEGORIES if c in categories]
        # One browser, one subscription: whoever signed in there last owns it.
        rows = [r for r in rows if r["endpoint"] != endpoint and
                not (replaces and r["endpoint"] == replaces and r["user"] == user)]
        rows.append({"user": user, "endpoint": endpoint, "categories": wanted,
                     "device": str(device or (old or {}).get("device", ""))[:120],
                     "created": (old or {}).get("created", int(time.time())),
                     "cursor": (old or {}).get("cursor", cursor), "failures": 0,
                     "last_ok": (old or {}).get("last_ok", 0)})
        _write(rows[-200:])
    return {"ok": True, "categories": wanted}


def unsubscribe(user, endpoint):
    with _lock:
        rows = _read()
        kept = [r for r in rows if not (r["endpoint"] == endpoint and r["user"] == user)]
        _write(kept)
    return {"ok": True, "removed": len(rows) - len(kept)}


def mine(user, endpoint):
    return next((r for r in _read() if r["user"] == user and r["endpoint"] == endpoint), None)


def devices(user):
    return [{"device": r["device"], "categories": r["categories"], "created": r["created"],
             "last_ok": r.get("last_ok", 0), "failures": r.get("failures", 0), "tag": tag(r["endpoint"])}
            for r in _read() if r["user"] == user]


def advance(user, endpoint, cursor):
    """Remembers what a device has been shown, so the next push asks from there."""
    with _lock:
        rows = _read()
        for r in rows:
            if r["user"] == user and r["endpoint"] == endpoint:
                r["cursor"] = max(r.get("cursor", 0), int(cursor))
        _write(rows)


# ------------------------------------------------------------------ send
def _post(endpoint, urgency):
    request = urllib.request.Request(endpoint, data=b"", method="POST", headers={
        "Authorization": vapid_authorization(endpoint), "TTL": "86400", "Urgency": urgency,
        "Content-Length": "0"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def send(wants, urgency="normal", poster=None):
    """Pushes to every device whose categories `wants` accepts; drops dead ones."""
    poster = poster or _post
    sent = gone = 0
    statuses = []
    for row in _read():
        if not wants(row):
            continue
        try:
            status = poster(row["endpoint"], urgency)
        except Exception:
            status = 0
        statuses.append(status)
        if status not in (200, 201, 202, 204, 404, 410):
            COUNTERS.notification_failed("push")      # a device that has gone (404, 410) is let go, not a failure
        with _lock:
            rows = _read()
            for r in rows:
                if r["endpoint"] != row["endpoint"]:
                    continue
                if status in (200, 201, 202, 204):
                    r.update(failures=0, last_ok=int(time.time()))
                    sent += 1
                else:
                    r["failures"] = r.get("failures", 0) + 1
            if status in (404, 410):
                # The browser has let this subscription go.
                rows = [r for r in rows if r["endpoint"] != row["endpoint"]]
                gone += 1
            _write(rows)
    return {"sent": sent, "removed": gone, "statuses": statuses}


def wake(fresh, users):
    """Wakes the devices of these people that want one of these alerts, as the
    alert loop does: each person's acknowledgements, then their quiet hours,
    which hold what is not critical. For alerts raised outside the alert loop
    for some people only (a UPS shutdown practice, for admins)."""
    import homestead_quiet_hours as QUIET
    users = set(users)
    visible = QUIET.hold({user: ALERTS.for_user(fresh, user) for user in users}, QUIET.kinds, time.time())
    urgent = any(e["severity"] == "critical" and e["phase"] in ("raised", "worsened") for e in fresh)
    return send(lambda row: row["user"] in users and any(
                    e["category"] in row["categories"] for e in visible.get(row["user"]) or []),
                urgency="high" if urgent else "normal")


def pending(user, endpoint, confirm_delivery=False, admins=False):
    """What a device has not been shown yet, for its service worker after a push.
    admins: its person is an admin, so lines for admins only are handed too."""
    row = mine(user, endpoint) if endpoint else None
    wanted = set(row["categories"]) if row else set()
    active = len([a for a in ALERTS.active(user=user, admins=admins)
                  if a.get("announced", 0) > 0 and not a["acknowledged"]])
    if not row:
        return {"alerts": [], "active": active, "known": False}
    got = ALERTS.log(after=row.get("cursor", 0), categories=wanted | set(ALERTS.PRIVATE), limit=300, admins=admins)
    own = tag(endpoint)
    # What quiet hours held for this person is never handed out one by one:
    # it is in the one push that ends them.
    hide = HIDE[0](user, got["latest"])
    # A test is this device's own; a summary (#921) goes to every device of its
    # person, the end of quiet hours to each that wants a kind it tells of.
    alerts = [a for a in got["alerts"] if not hide(a) and (
              a["category"] not in ALERTS.PRIVATE or a["category"] == "test" and a.get("to") == own
              or a["category"] in ALERTS.PER_PERSON and a.get("for") == user
              and (not a.get("kinds") or bool(wanted & set(a["kinds"]))))]
    # Replace old raises with their latest outcome before displaying a backlog.
    latest = {a["key"]: a for a in alerts}
    current = {a["key"]: a for a in ALERTS.active(admins=admins)}
    alerts = ALERTS.for_user([a for a in latest.values() if a.get("event") or a["category"] == "test"
                             or a["phase"] == "resolved" or a["id"] == current.get(a["key"], {}).get("announced")], user)
    if not confirm_delivery:  # Compatibility with already installed workers.
        advance(user, endpoint, got["latest"])
    return {"alerts": alerts, "active": active, "known": True, "latest": got["latest"]}


def status(user, endpoint):
    """Whether this device is set up here, and how its pushes have gone."""
    row = mine(user, endpoint)
    return {"known": bool(row), "tag": tag(row["endpoint"]) if row else "",
            "categories": (row or {}).get("categories", []),
            "last_ok": (row or {}).get("last_ok", 0),
            "failures": (row or {}).get("failures", 0)}


# Its routes and who may use them (homestead_routes.py). The bell's own list
# is homestead_alerts'; it is told this person's devices from here.
ALERTS.DEVICES[0] = devices
# Which log lines a person's devices are not handed, as a test of a line:
# homestead_quiet_hours sets it.
HIDE = [lambda user, latest=None: (lambda entry: False)]
ROUTES = {
    ("POST", "/api/alerts/pending"): ("viewer", lambda request: pending(
        request.user, str(request.body.get("endpoint") or ""), request.body.get("confirm_delivery") is True,
        admins=ALERTS.is_admin(request))),
    # A new device starts from the latest alert: it is not sent the backlog.
    ("POST", "/api/push/subscribe"): ("viewer", lambda request: subscribe(
        request.user, request.body.get("subscription"), request.body.get("categories"), request.body.get("device", ""),
        request.body.get("replaces", ""), cursor=ALERTS.log(limit=0)["latest"])),
    ("POST", "/api/push/status"): ("viewer", lambda request: status(request.user, str(request.body.get("endpoint") or ""))),
    ("POST", "/api/push/unsubscribe"): ("viewer", lambda request: unsubscribe(request.user, str(request.body.get("endpoint") or ""))),
    ("GET", "/api/push/key"): ("viewer", lambda request: {"key": public_key(), "categories": CATEGORIES, "defaults": DEFAULT_CATEGORIES}),
}
