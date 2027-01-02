"""
Authentication for Homestead.

Design notes, because the choices matter more than the code:

* Passwords are PBKDF2-HMAC-SHA256 with a per-user salt and 600k iterations
  (OWASP's 2023 floor). stdlib only — no bcrypt/argon2 dependency.
* Sessions are *stateless signed tokens*, not server-side session objects.
  Homestead's pod restarts on every deploy; server-side sessions would log
  everyone out each time. The signing key lives in the same Secret as the
  users, so tokens survive a restart but die if the Secret is rotated.
* Signing out ends that one session on every copy of Homestead: the accounts
  Secret lists the sessions ended until they would have run out (end_session).
* Every user record carries a `ver`. Bumping it invalidates that user's
  existing tokens — that is how "log out everywhere" and password changes work.
* Login is rate-limited per client address, or per person behind Cloudflare
  Access. It is a lab tool, but an
  unauthenticated endpoint that does 600k PBKDF2 rounds is a free DoS
  otherwise.
* Roles are enforced **server-side, per route**. Hiding a button is a courtesy,
  not a control — a viewer who crafts the request by hand still gets a 403.
"""
import base64
import copy
import homestead_cookies as COOKIES
import homestead_names as NAMES
import homestead_read_deadline as DEADLINE
import homestead_env as ENV
import hashlib
import hmac
import json
import secrets
import threading
import time
import urllib.error
import homestead_sessions as SESSIONS

kget = ksend = None
NS = "lab"
def SECRET_NAME():
    """The credentials Secret, under whichever name this install already has."""
    return NAMES.object_name("auth", NS, kind="secrets")

ITERATIONS = 600_000
COOKIE = COOKIES.SESSION
# Set at every sign-in, and kept after signing out: this browser has signed in
# to that account before (known_browser). It signs nobody in.
BROWSER_COOKIE = COOKIES.BROWSER
BROWSER_TTL = 180 * 86400

# A session has two clocks. The idle window is how long a session survives with
# nothing happening, and it restarts on use - so nobody is signed out in the
# middle of working, which is the whole complaint with a fixed expiry. The
# absolute window is how long a session may live at all, however busy, and it
# does not restart: a cookie copied off a machine stops working eventually
# whatever the thief does with it.
SESSION_TTL = ENV.number("SESSION_TTL_HOURS", 12, "hours") * 3600
REMEMBER_TTL = ENV.number("SESSION_REMEMBER_DAYS", 30, "days") * 86400
ABSOLUTE_TTL = ENV.number("SESSION_MAX_DAYS", 90, "days") * 86400
# Refreshed halfway through rather than on every request, so an active browser
# is not handed a new cookie several times a second.
REFRESH_AFTER = 0.5


def idle_ttl(remember):
    return REMEMBER_TTL if remember else SESSION_TTL

# viewer < operator < admin
ROLES = ("viewer", "operator", "admin")
ROLE_RANK = {r: i for i, r in enumerate(ROLES)}

# Who made a change is recorded by name, and two of Homestead's own callers
# are too: "schedule" for a power schedule (homestead_changes.BY_SCHEDULE) and
# "api-key:<name>" for an API key. No account may take the first, and no
# account name has a ':', so none can pass for an API key.
RESERVED_USERNAMES = frozenset({"schedule"})


def rank(role):
    return ROLE_RANK.get(role or "viewer", 0)


def allows(user_role, needed):
    return rank(user_role) >= rank(needed)

_store_cache = {"at": 0, "data": None}
_attempts = {}          # "ip:<addr>", "user:<name>", "unknown:<slot>" or "browser:<id>" -> [timestamp, ...]
MAX_ATTEMPTS = 8
# Per account, across every address: an address can be changed, a name cannot.
MAX_USER_ATTEMPTS = 20
ATTEMPT_WINDOW = 300
MAX_TRACKED = 10000
MAX_SHARED = 1000       # the same, for the counts kept with the accounts
BROWSER_ROOM = 500      # more keys a full table still takes, for browsers that have signed in before
UNKNOWN_SLOTS = 256     # counters that names without an account share
# What a sign-in may hold, checked before anything is counted. create_user
# allows 32 characters, so no account's own name is refused.
MAX_USERNAME = 64
BODY_LIMITS = {"/api/auth/login": 4096}
# The longest password that can be set. A sign-in with it always fits in
# BODY_LIMITS, also when every character is escaped as JSON writes it (up to 12
# bytes each) beside a username of MAX_USERNAME. Sign-in itself checks no
# maximum, so a longer password saved before still signs in while it fits.
MAX_PASSWORD = 256
# Sessions ended by signing out, listed until no token of theirs can be valid.
# 500 cover one sign-out every 94 s for the 13 hours an ordinary session is
# listed, so a script that signs in and out leaves the person's own sessions be.
ENDED_PER_ACCOUNT = 500
ENDED_TOTAL = 5000      # about 250 KB of the Secret's 1 MiB
ENDED_EVERYWHERE = "Signed out so often that every session of this account was ended."
ENDED_SPARE = 3600      # a copy that has not read the sign-out yet may still extend the session
# A Secret holds at most 1 MiB of data. A save that would not fit is refused
# here with words, after the sessions that ran out have made what room they can.
SECRET_LIMIT = 1024 * 1024
STORE_FULL = ("Homestead's accounts are full, so this was not saved. "
              "Make a dashboard smaller, or try again in a few minutes.")
TOO_MANY = "too many attempts — wait a few minutes"
MAX_STALE_SECONDS = 30
# After a failed read the last good copy is used, without asking the cluster
# again, for this long - and never past MAX_STALE_SECONDS. A restarting API
# server would otherwise hold every request for its own timeout.
RETRY = 3
_store_reads = threading.Lock()
_store_read = None      # the read under way, which requests that find the copy expired wait for
_rate_lock = threading.RLock()
_password_slots = threading.BoundedSemaphore(4)


def bind(_kget, _ksend, _ns):
    global kget, ksend, NS
    kget, ksend, NS = _kget, _ksend, _ns
    NAMES.bind(_kget)


# ------------------------------------------------------------------ store
class StoreUnavailable(Exception):
    """The accounts could not be read, which is not the same as there being
    none. A slow or unreachable API server must never look like a fresh
    install: that offers first-admin setup to whoever asks, and saving it
    would replace every real account."""


def _usable_stale():
    """The last good read, while it is young enough to stand in for one."""
    data = _store_cache["data"]
    if data is not None and time.time() - _store_cache["at"] <= MAX_STALE_SECONDS:
        return data
    return None


def _unavailable(error, allow_stale=True):
    # The last good read stands in while the cluster is slow to answer; its
    # time is left alone, so it stops standing in MAX_STALE_SECONDS after it
    # was read, and the cluster is asked again after RETRY (_load).
    stale = _usable_stale() if allow_stale else None
    if stale is not None:
        return stale
    unavailable = StoreUnavailable("Homestead cannot read its accounts from the cluster right now. "
                                   "The Kubernetes API may be slow or unreachable.")
    unavailable.cause = unavailable_cause(error)
    raise unavailable


def unavailable_cause(error):
    """What stopped the read, said plainly; the raw error otherwise."""
    reason = str(error) or type(error).__name__
    lowered = reason.lower()
    if "errno -3" in lowered or "name resolution" in lowered or "name or service not known" in lowered:
        return "The cluster's DNS did not answer. The host running CoreDNS may be down."
    if "timed out" in lowered or "timeout" in lowered:
        return "The Kubernetes API did not answer in time."
    if "connection refused" in lowered:
        return "The Kubernetes API refused the connection."
    return reason[:160]


class WrongPassword(PermissionError):
    """The name and password do not match an account."""


class StoreConflict(ValueError):
    """The accounts changed on another replica between reading and saving."""


class StoreFull(ValueError):
    """Saving would take the accounts past what a Secret holds."""


def _wait_bound(in_request):
    """How long a request waits for a read another request began: as long as its
    own read would be given, and never past its own deadline (homestead_read_deadline)."""
    import homestead_kube as KUBE   # it imports this module, so not at the top
    return KUBE.OBJECT_TIMEOUT if in_request else KUBE.LIST_TIMEOUT


# Reads, saves and forgetting are put in order (as_of, a read's started) on
# time.monotonic(), which never goes back: on the wall clock, a step back (an
# NTP correction) kept every read from filling the copy for as long as the step
# (#1302). How old the copy is ("at", "failed_at") stays on the wall clock.
class _Read:
    """One read of the Secret, shared by everyone who asked while it ran."""
    def __init__(self, started):
        self.started, self.done = started, threading.Event()
        self.data = self.error = None


def invalidate():
    """Read the accounts afresh on the next request: the copy and any read
    already under way are both forgotten (a restored configuration)."""
    global _store_read
    with _store_reads:
        _store_cache.update(at=0, as_of=max(time.monotonic(), _store_cache.get("as_of", 0)))
        _store_read = None


def _cached(max_age, allow_stale):
    """The copy, when it may answer without a read; None otherwise."""
    now, data = time.time(), _store_cache["data"]
    if data is not None and now - _store_cache["at"] < max_age:
        return data
    # Within RETRY of a failed read the copy answers without a new read, while
    # it is young enough to use; a caller that wants a copy younger than RETRY
    # (API keys) always asks.
    if allow_stale and max_age >= RETRY and now - _store_cache.get("failed_at", 0) < RETRY:
        return _usable_stale()
    return None


def _load(force=False, max_age=10, allow_stale=True):
    global _store_read
    left = DEADLINE.remaining()
    wanted = _wait_bound(left is not None)
    cut = left is not None and left < wanted
    until = DEADLINE.clock() + wanted
    while True:
        if not force:
            data = _cached(max_age, allow_stale)
            if data is not None:
                return data
        with _store_reads:
            read = _store_read
            # A read begun moments ago is as good as a copy dated when it began;
            # one older than RETRY may be hung, so it gets a second read. A
            # forced read never takes one: it must see what is there now.
            joined = (not force and read is not None
                      and time.monotonic() - read.started < min(max_age, RETRY))
            if not joined:
                read = _store_read = _Read(time.monotonic())
        if not joined:
            return _lead(read, allow_stale)
        if not DEADLINE.wait(read.done, max(0, until - DEADLINE.clock())):
            # Waited as long as this request's own read would have been given.
            return _unavailable(DEADLINE.spent() if cut else TimeoutError("timed out"), allow_stale)
        if read.data is not None:
            return read.data
        if not isinstance(read.error, DEADLINE.Spent):
            return _unavailable(read.error, allow_stale)
        # The request that read ran out of its own time, not the cluster:
        # look again, and read for ourselves if nobody else is.


def _lead(read, allow_stale):
    global _store_read
    try:
        read.data = _read_store(read.started)
    except BaseException as e:
        read.error = e
        if not isinstance(e, Exception):
            raise
    finally:
        with _store_reads:
            # Only the cluster failing holds off the next read; a request
            # running out of its own time says nothing about the cluster, nor
            # does a read older than one that has since succeeded.
            if (read.error is not None and not isinstance(read.error, DEADLINE.Spent)
                    and read.started >= _store_cache.get("as_of", 0)):
                _store_cache["failed_at"] = time.time()
            if _store_read is read:
                _store_read = None
        read.done.set()
    if read.data is not None:
        return read.data
    return _unavailable(read.error, allow_stale)


def _read_store(started):
    try:
        sec = kget(f"/api/v1/namespaces/{NS}/secrets/{SECRET_NAME()}")
        raw = base64.b64decode(sec.get("data", {}).get("store.json", "") or "e30=")
        data = json.loads(raw.decode() or "{}")
        # The version read, so a save can say what it changed - and never write
        # over a change another replica made since (a revoked key coming back).
        data["_rv"] = (sec.get("metadata") or {}).get("resourceVersion")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        data = {}                       # no Secret yet: genuinely a fresh install
    data.setdefault("users", {})
    data.setdefault("signing_key", "")
    with _store_reads:
        # A read begun before a save here (or a newer read) answers its own
        # caller but does not replace that copy: a sign-out everywhere must not
        # come back because an older read finished after it.
        # An emptied copy (a conflict, invalidate()) keeps its as_of, so a read
        # begun before it stays out too, and as_of never moves back.
        if started >= _store_cache.get("as_of", 0):
            _store_cache.update(at=time.time(), data=data, failed_at=0, as_of=started)
    return data


def _fitting(data):
    """store.json for data, within SECRET_LIMIT. When it is over, ended sessions
    that ran out or whose account is gone are dropped first, as no token of
    theirs can be valid; StoreFull when that is not enough."""
    encoded = json.dumps({k: v for k, v in data.items() if k != "_rv"}).encode()
    if len(encoded) <= SECRET_LIMIT:
        return encoded
    if data.get("ended_sessions"):
        now = int(time.time())
        here = {_account_id(data, name, user) for name, user in (data.get("users") or {}).items()}
        ended = {account: [row for row in rows if row[2] > now]
                 for account, rows in data["ended_sessions"].items() if account in here}
        data["ended_sessions"] = {account: rows for account, rows in ended.items() if rows}
        encoded = json.dumps({k: v for k, v in data.items() if k != "_rv"}).encode()
        if len(encoded) <= SECRET_LIMIT:
            return encoded
    raise StoreFull(STORE_FULL)


def _save(data):
    body = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": SECRET_NAME(), "namespace": NS},
            "data": {"store.json": base64.b64encode(_fitting(data)).decode()}}
    if data.get("_rv"):
        body["metadata"]["resourceVersion"] = data["_rv"]
    try:
        # A missing record must use create, never an unconditional replacement
        # after another replica has completed setup in the meantime.
        answer = ksend("PUT" if data.get("_rv") else "POST",
                      f"/api/v1/namespaces/{NS}/secrets/{SECRET_NAME()}" if data.get("_rv") else f"/api/v1/namespaces/{NS}/secrets", body)
    except urllib.error.HTTPError as e:
        if e.code == 409:
            with _store_reads:
                _store_cache.update(at=0, data=None, as_of=max(time.monotonic(), _store_cache.get("as_of", 0)))
            raise StoreConflict("The accounts were changed elsewhere at the same moment. Try again.") from None
        raise
    data["_rv"] = ((answer or {}).get("metadata") or {}).get("resourceVersion")
    with _store_reads:
        _store_cache.update(at=time.time(), data=data, failed_at=0,
                            as_of=max(time.monotonic(), _store_cache.get("as_of", 0)))


def for_change(**kw):
    """The accounts, read now, as a copy to change and then save: what this
    copy holds takes the change only once the save has succeeded (_save)."""
    return copy.deepcopy(_load(force=True, **kw))


def _signing_key(data=None):
    data = data or _load()
    if not data.get("signing_key"):
        data = copy.deepcopy(data)
        data["signing_key"] = secrets.token_urlsafe(48)
        _save(data)
    return data["signing_key"].encode()


def smart_signing_key():
    return hmac.new(_signing_key(), b"homestead-smart-helper-v1", hashlib.sha256).digest()


def review_signing_key():
    """Read-only, domain-separated key for expiring capacity acknowledgements.

    Login/setup must have initialized the account Secret already. A preview
    must never create/repair credentials, and all Homestead replicas must agree.
    """
    key = _load().get("signing_key")
    if not key:
        raise StoreUnavailable("The deployment review key is unavailable. Sign in again before reviewing.")
    return hmac.new(key.encode(), b"homestead-capacity-review-v1", hashlib.sha256).digest()


def needs_setup():
    return not _load(force=True).get("users")


def list_users():
    return [{"name": u, "role": v.get("role", "admin"), "created": v.get("created", ""),
             "last_login": v.get("last_login", "")}
            for u, v in sorted(_load().get("users", {}).items())]


# Personal layouts live with the account, not a session or a browser. The Secret's
# resourceVersion makes the write atomic across Homestead replicas.
_DASHBOARD_WIDTHS = {"compute": (4, 6, 8, 12), "throughput": (4, 6, 8, 12),
                     "storage": (4, 6, 8, 12), "nodes": (4, 6, 8, 12), "cpu": (4, 6, 8, 12),
                     "memory": (4, 6, 8, 12), "history": (8, 12), "portal": (4, 6, 8, 12),
                     **{key: (4, 6, 8, 12) for key in ("health", "workloads", "containers", "vms", "backups", "updates", "jobs", "custom", "custom2", "custom3", "custom4", "monitoring", "timeline")}}


def _dashboard_layout(layout):
    if (not isinstance(layout, dict) or set(layout) != {"version", "items"}
            or type(layout["version"]) is not int or layout["version"] != 1
            or not isinstance(layout["items"], list) or len(layout["items"]) > len(_DASHBOARD_WIDTHS)):
        raise ValueError("Invalid dashboard layout")
    seen = set()
    for item in layout["items"]:
        if (not isinstance(item, dict) or not {"id", "width", "height"} <= set(item)
                or set(item) - {"id", "width", "height", "display", "column", "newRow", "groups", "status", "title", "format", "content"}):
            raise ValueError("Invalid dashboard widget")
        name = item["id"]
        if (not isinstance(name, str) or name not in _DASHBOARD_WIDTHS or name in seen
                or type(item["width"]) is not int or item["width"] not in _DASHBOARD_WIDTHS[name]
                or type(item["height"]) is not int or item["height"] not in (0, 240, 360, 520)):
            raise ValueError("Invalid dashboard widget or size")
        displays = {"nodes": ("compact", "detailed"), "portal": ("compact", "tiles")}
        if "display" in item and item["display"] not in displays.get(name, ()):
            raise ValueError("Invalid widget display")
        if "column" in item and (type(item["column"]) is not int or not 1 <= item["column"] <= 13 - item["width"]):
            raise ValueError("Invalid widget column")
        if "newRow" in item and type(item["newRow"]) is not bool:
            raise ValueError("Invalid widget row")
        if "groups" in item and (name not in ("containers", "portal") or not isinstance(item["groups"], list)
                or len(item["groups"]) > 100 or any(not isinstance(g, str) or len(g) > 40 for g in item["groups"])
                or len(set(item["groups"])) != len(item["groups"])):
            raise ValueError("Invalid widget groups")
        if "status" in item and (name not in ("containers", "vms") or item["status"] not in ("running", "stopped", "attention")):
            raise ValueError("Invalid widget status")
        custom_fields = {"title", "format", "content"} & set(item)
        if custom_fields and name not in ("custom", "custom2", "custom3", "custom4"):
            raise ValueError("Custom content is only supported by custom widgets")
        for key, limit in (("title", 80), ("content", 16384)):
            if key in item and (not isinstance(item[key], str) or len(item[key]) > limit):
                raise ValueError("Invalid custom widget " + key)
        if "format" in item and item["format"] not in ("text", "html"):
            raise ValueError("Invalid custom widget format")
        seen.add(name)
    return copy.deepcopy(layout)


def dashboard_preferences(username):
    data = _load(force=True, allow_stale=False)
    user = data["users"].get(username)
    if user is None:
        raise PermissionError("This account no longer exists. Sign in again.")
    return copy.deepcopy(user.get("dashboard", {"revision": None, "layout": None}))


def save_dashboard_preferences(username, body):
    if not isinstance(body, dict) or set(body) != {"revision", "layout"}:
        raise ValueError("Supply a dashboard layout and its revision")
    layout = _dashboard_layout(body["layout"])
    revision = body["revision"]
    if revision is not None and (not isinstance(revision, str) or len(revision) > 64):
        raise ValueError("Invalid dashboard revision")
    for attempt in range(3):
        data = copy.deepcopy(_load(force=True, allow_stale=False))
        user = data["users"].get(username)
        if user is None:
            raise PermissionError("This account no longer exists. Sign in again.")
        current = user.get("dashboard", {"revision": None, "layout": None})
        if current["revision"] != revision:
            raise StoreConflict("The dashboard changed in another session. Cancel and open the editor again to load the latest layout.")
        saved = {"revision": secrets.token_hex(16), "layout": layout}
        user["dashboard"] = saved
        try:
            _save(data)
            return copy.deepcopy(saved)
        except StoreConflict:
            # An unrelated account/password update can safely be merged after
            # rereading. A changed dashboard revision is rejected above.
            if attempt == 2:
                raise


def role_of(username):
    return _load().get("users", {}).get(username, {}).get("role", "viewer")


def set_role(username, role, acting_as):
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    data = for_change()
    u = data.get("users", {}).get(username)
    if not u:
        raise ValueError("no such user")
    if username == acting_as and role != "admin":
        raise PermissionError("An admin cannot remove their own admin role")
    admins = [n for n, v in data["users"].items() if v.get("role", "admin") == "admin"]
    if admins == [username] and role != "admin":
        raise PermissionError("cannot demote the only administrator")
    u["role"] = role
    _save(data)
    SESSIONS.revoke(username)
    return {"ok": True, "user": username, "role": role}


# ------------------------------------------------------------------ passwords
def _hash(password, salt):
    return base64.b64encode(
        hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), ITERATIONS)
    ).decode()


def _not_too_long(password, what):
    if len(password) > MAX_PASSWORD:
        raise ValueError(f"{what} is too long. It can have at most {MAX_PASSWORD} characters.")


def create_user(username, password, first_only=False, role="operator"):
    username = (username or "").strip().lower()
    if not username or not username.isascii() or len(username) < 3 or len(username) > 32:
        raise ValueError("username must be 3-32 ASCII characters")
    if username in RESERVED_USERNAMES:
        raise ValueError("Homestead uses that username for power schedules. Choose another.")
    if ":" in username:
        raise ValueError("a username cannot contain ':'")
    if not password or len(password) < 10:
        raise ValueError("password must be at least 10 characters")
    _not_too_long(password, "That password")
    data = for_change()
    if first_only and data.get("users"):
        raise PermissionError("setup has already been completed")
    if first_only:
        role = "admin"          # whoever sets the system up owns it
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    if username in data.get("users", {}):
        raise ValueError("that username already exists")
    salt = base64.b64encode(secrets.token_bytes(16)).decode()
    data.setdefault("users", {})[username] = {
        "salt": salt, "hash": _hash(password, salt), "ver": 1, "role": role,
        "id": secrets.token_urlsafe(24),
        "created": time.strftime("%Y-%m-%d %H:%M"), "last_login": "",
    }
    if not data.get("signing_key"):
        data["signing_key"] = secrets.token_urlsafe(48)      # saved with the account
    _save(data)
    return {"ok": True, "user": username, "role": role}


def change_password(username, old, new, addr="", browser=None):
    """addr and browser as for login(): the current password is checked under
    the same limits as a sign-in, and after the new one's length."""
    if not new or len(new) < 10:
        raise ValueError("new password must be at least 10 characters")
    _not_too_long(new, "That new password")
    try:
        checked, u = _check_password(username, old, addr, browser=browser)
    except WrongPassword:
        raise PermissionError("current password is incorrect") from None
    identity = (_account_id(checked, username, u), u.get("ver", 1))
    data = copy.deepcopy(_load(force=True, allow_stale=False))   # changed only once saved
    u = data.get("users", {}).get(username)
    if not u or identity != (_account_id(data, username, u), u.get("ver", 1)):
        raise PermissionError("The account changed at the same moment. Try again.")
    salt = base64.b64encode(secrets.token_bytes(16)).decode()
    _raise_version(data, username)
    u.update(salt=salt, hash=_hash(new, salt))
    _save(data)
    SESSIONS.revoke(username)
    return {"ok": True, "note": "other sessions signed out"}


def delete_user(username, acting_as):
    data = for_change()
    if username not in data.get("users", {}):
        raise ValueError("no such user")
    if len(data["users"]) == 1:
        raise PermissionError("cannot delete the only account")
    if username == acting_as:
        raise PermissionError("The account that is signed in cannot delete itself")
    admins = [n for n, v in data["users"].items() if v.get("role", "admin") == "admin"]
    if admins == [username]:
        raise PermissionError("cannot delete the only administrator")
    data["users"].pop(username)
    # Their API keys go with them: a key must never pass to someone given
    # the same name later.
    for kid in [k for k, rec in (data.get("api_keys") or {}).items() if rec.get("owner") == username]:
        data["api_keys"].pop(kid)
    _save(data)
    SESSIONS.revoke(username)
    return {"ok": True}


# ------------------------------------------------------------------ rate limit
def _rate_ok(key, limit=MAX_ATTEMPTS):
    with _rate_lock:
        now = time.time()
        hits = [t for t in _attempts.get(key, []) if now - t < ATTEMPT_WINDOW]
        if hits:
            _attempts[key] = hits
        else:
            _attempts.pop(key, None)
        return len(hits) < limit


def _rate_hit(key):
    with _rate_lock:
        if len(_attempts) >= MAX_TRACKED and key not in _attempts:
            raise PermissionError("too many attempts — wait a few minutes")
        _attempts.setdefault(key, []).append(time.time())


def _ip_key(addr):
    """The counter for where an attempt came from: an address, or who Cloudflare
    Access says it is (homestead_request_source.Address.source)."""
    return f"ip:{getattr(addr, 'source', addr)}"


def _name_key(kind, name, addr):
    """The counter for a name; another one for attempts under a hostname
    Homestead does not recognise, so those use up nobody's own."""
    return f"{kind}{'-elsewhere' if getattr(addr, 'elsewhere', False) else ''}:{name}"


def _reserve_attempt(username, addr, shared=True):
    """Count an attempt against the address and the name."""
    return _reserve({_ip_key(addr): MAX_ATTEMPTS, _name_key("user", username, addr): MAX_USER_ATTEMPTS}, shared)


def _room(limits, size):
    """How many keys a table of size takes before these are refused as new ones."""
    return size + (BROWSER_ROOM if all(key.startswith("browser:") for key in limits) else 0)


def _reserve(limits, shared):
    """Count in-flight attempts before any password work; never evict live limits.
    limits: each key counted, and how many attempts it allows."""
    with _rate_lock:
        now = time.time()
        for key in list(_attempts):
            hits = [t for t in _attempts[key] if now - t < ATTEMPT_WINDOW]
            if hits:
                _attempts[key] = hits
            else:
                del _attempts[key]
        fresh = sum(key not in _attempts for key in limits)
        if (not all(_rate_ok(key, limit) for key, limit in limits.items()) or
                fresh and len(_attempts) + fresh > _room(limits, MAX_TRACKED)):
            raise PermissionError(TOO_MANY)
        if shared:
            _shared_attempt(limits, now, reserve=True)
        for key in limits:
            _attempts.setdefault(key, []).append(now)
    return limits, now, shared


def _shared_attempt(keys, stamp, reserve):
    """Persist admission before hashing so replicas and restarts share the limit."""
    for attempt in range(4):
        data = copy.deepcopy(_load(force=True, allow_stale=False))
        limits = data.setdefault("login_limits", {})
        now = time.time()
        for key in list(limits):
            hits = [t for t in limits[key] if now - t < ATTEMPT_WINDOW]
            if hits:
                limits[key] = hits
            else:
                del limits[key]
        hashed = {hashlib.sha256(key.encode()).hexdigest(): allowed for key, allowed in keys.items()}
        if reserve:
            fresh = sum(key not in limits for key in hashed)
            if (fresh and len(limits) + fresh > _room(keys, MAX_SHARED) or
                    any(len(limits.get(key, [])) >= allowed for key, allowed in hashed.items())):
                raise PermissionError(TOO_MANY)
            for key in hashed:
                limits.setdefault(key, []).append(stamp)
        else:
            for key in hashed:
                hits = limits.get(key, [])
                if stamp in hits:
                    hits.remove(stamp)
                if not hits:
                    limits.pop(key, None)
        try:
            _save(data)
            return
        except StoreConflict:
            continue
    raise PermissionError("too many attempts at once, and the account store is busy. Try again.")


def _name(username):
    """The name as typed, made comparable; refused when no account can have it."""
    name = (username or "").strip().lower()
    if len(name) > MAX_USERNAME:
        raise ValueError(f"That username is too long. It can have at most {MAX_USERNAME} characters.")
    return name


def _limits_for(username, addr, browser):
    """What this attempt counts against. A browser that has signed in to the
    account before has a limit of its own, so attempts made elsewhere do not use
    it up. Anyone else counts against their address and the name. Names without
    an account share UNKNOWN_SLOTS counters, the same slot for the same name, so
    they are answered as accounts are and cannot fill the table."""
    if not browser and not _rate_ok(_ip_key(addr)):
        raise PermissionError(TOO_MANY)         # without asking the cluster
    data = _load(allow_stale=False)
    known = _browser_id(browser, username, data)
    if known:
        return {f"browser:{known}": MAX_ATTEMPTS}
    name = _name_key("user", username, addr)
    if username not in data.get("users", {}):
        digest = hmac.new((data.get("signing_key") or "").encode(),
                          b"homestead-unknown-name-v1:" + username.encode(), hashlib.sha256).digest()
        name = _name_key("unknown", int.from_bytes(digest[:4], "big") % UNKNOWN_SLOTS, addr)
    return {_ip_key(addr): MAX_ATTEMPTS, name: MAX_USER_ATTEMPTS}


def _release_attempt(reservation):
    keys, stamp, shared = reservation
    with _rate_lock:
        for key in keys:
            hits = _attempts.get(key, [])
            if stamp in hits:
                hits.remove(stamp)
            if not hits:
                _attempts.pop(key, None)
        try:
            if shared:
                _shared_attempt(keys, stamp, reserve=False)
        except (StoreUnavailable, StoreConflict, PermissionError, urllib.error.HTTPError):
            # Keeping a reservation is conservative; it expires in five minutes.
            pass


def _check_password(username, password, addr, read_only=False, browser=None):
    reservation = _reserve(_limits_for(username, addr, browser), shared=not read_only)
    if not _password_slots.acquire(blocking=False):
        _release_attempt(reservation)
        raise PermissionError(TOO_MANY)
    try:
        data = _load(force=True, allow_stale=False)
        u = data.get("users", {}).get(username)
        salt = u["salt"] if u else base64.b64encode(b"\0" * 16).decode()
        calc = _hash(password or "", salt)
        if not u or not hmac.compare_digest(calc, u["hash"]):
            raise WrongPassword("incorrect username or password")
        _release_attempt(reservation)
        return data, u
    except StoreUnavailable:
        _release_attempt(reservation)
        raise
    finally:
        _password_slots.release()


def _account_id(data, username, user):
    # Existing records have a unique random password salt. Bind new-format
    # sessions to it without writing during read-only data-move recovery.
    return user.get("id") or hmac.new(data["signing_key"].encode(),
        ("homestead-account-v2:" + username + ":" + user["salt"]).encode(),
        hashlib.sha256).hexdigest()


# ------------------------------------------------------------------ tokens
def _sign(payload_b64, key):
    return base64.urlsafe_b64encode(
        hmac.new(key, payload_b64.encode(), hashlib.sha256).digest()).decode().rstrip("=")


def issue_token(username, remember=False, started=None, identity=None, sid=None):
    """A signed session. `started` carries the original sign-in time forward
    through every refresh, so the absolute window cannot be extended by use.
    So does `sid`, the session's id. A session from before ids had none, and
    is known by its account and sign-in time (_ended)."""
    data = _load()
    u = data["users"][username]
    if identity is not None and identity != (_account_id(data, username, u), u.get("ver", 1)):
        raise PermissionError("The account changed during sign-in. Sign in again.")
    now = int(time.time())
    payload = {"u": username, "v": u.get("ver", 1), "account": _account_id(data, username, u),
               "format": 2, "r": u.get("role", "admin"),
               "iat": int(started or now), "rem": bool(remember),
               "exp": now + idle_ttl(remember)}
    sid = sid or (None if started else secrets.token_urlsafe(12))
    if sid:
        payload["sid"] = sid        # a release that does not know it ignores it
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{raw}.{_sign(raw, _signing_key(data))}"


def usable(token):
    """Whether a session token holds now; False when that cannot be told."""
    try:
        return verify_token(token) is not None
    except StoreUnavailable:
        return False


def refresh_token(who):
    """The same session (verify_token's answer), its idle window begun again."""
    return issue_token(who["user"], who["remember"], who["started"], sid=who.get("sid"))


def _ended(data, account, started, sid):
    """Whether someone signed out of this session. Only an id tells apart two
    sessions begun in the same second. One side may have none: a session from
    before ids, or one that an older copy extended, which drops the id."""
    return any(began == started and (not sid or not gone or gone == sid)
               for began, gone, _ in (data.get("ended_sessions") or {}).get(account, ()))


def _raise_version(data, username):
    """End every session of username: their tokens carry the version before."""
    u = data["users"][username]
    (data.get("ended_sessions") or {}).pop(_account_id(data, username, u), None)
    u["ver"] = u.get("ver", 1) + 1


def end_session(who):
    """Sign out of one session (verify_token's answer), on every copy. Kept with
    the accounts until any token of it has run out. When the list is full, every
    session of the account ends instead, which needs no list: then True."""
    for _ in range(4):
        data = copy.deepcopy(_load(force=True, allow_stale=False))
        users, now = data.get("users", {}), int(time.time())
        u = users.get(who["user"])
        if not u or _account_id(data, who["user"], u) != who["account"]:
            return              # the account is gone, and its sessions with it
        here = {_account_id(data, name, user) for name, user in users.items()}
        ended = {account: [row for row in rows if row[2] > now]
                 for account, rows in (data.get("ended_sessions") or {}).items() if account in here}
        data["ended_sessions"] = ended = {account: rows for account, rows in ended.items() if rows}
        if (len(ended.get(who["account"], ())) >= ENDED_PER_ACCOUNT
                or sum(map(len, ended.values())) >= ENDED_TOTAL):
            _raise_version(data, who["user"])
            everywhere = True
        else:
            everywhere = False
            until = max(who["expires"], now + idle_ttl(who["remember"])) + ENDED_SPARE
            ended.setdefault(who["account"], []).append([who["started"], who.get("sid") or "", until])
        try:
            _save(data)
            return everywhere
        except StoreConflict:
            continue
    raise StoreConflict("The accounts are busy. Try signing out again.")


def verify_token(token, force=False):
    if not token or "." not in token:
        return None
    raw, sig = token.rsplit(".", 1)
    data = _load(force=force, allow_stale=not force)
    if not data.get("signing_key"):
        return None
    if not hmac.compare_digest(sig, _sign(raw, _signing_key(data))):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except Exception:
        return None
    if (not isinstance(payload, dict) or payload.get("format") != 2 or
            not isinstance(payload.get("u"), str) or
            not isinstance(payload.get("exp"), (int, float)) or
            not isinstance(payload.get("iat"), (int, float))):
        return None
    now = time.time()
    if payload.get("exp", 0) < now:
        return None          # idle too long
    remember = bool(payload.get("rem"))
    started = int(payload.get("iat") or 0)
    # Format-2 tokens always carry their original issue time.
    if started and now - started > ABSOLUTE_TTL:
        return None          # alive too long, however active
    u = data.get("users", {}).get(payload.get("u"))
    if (not u or u.get("ver", 1) != payload.get("v") or
            payload.get("account") != _account_id(data, payload["u"], u)):
        return None          # password changed or user removed
    sid = payload.get("sid") if isinstance(payload.get("sid"), str) else ""
    if _ended(data, payload["account"], started, sid):
        return None          # signed out
    window = idle_ttl(remember)
    # role is re-read from the store, never trusted from the token, so a
    # demotion takes effect immediately rather than at the next sign-in
    return {"user": payload["u"], "role": u.get("role", "admin"),
            "remember": remember, "started": started or int(now),
            "account": payload["account"], "sid": sid,
            "expires": int(payload["exp"]),
            "stale": (payload["exp"] - now) < window * REFRESH_AFTER}


# ------------------------------------------------------------------ known browsers
def _browser_key(data):
    # Its own key, so this token can never pass for a session, nor the reverse.
    return hmac.new(data["signing_key"].encode(), b"homestead-known-browser-v1", hashlib.sha256).digest()


def known_browser(username):
    """What BROWSER_COOKIE holds after username signed in: an id of its own for
    this browser's attempts, tied to the account as it is now. "" when the
    accounts cannot be read: signing in does not depend on it."""
    try:
        data = _load()
    except StoreUnavailable:
        return ""
    u = data.get("users", {}).get(username)
    if not u or not data.get("signing_key"):
        return ""
    payload = {"a": _account_id(data, username, u), "v": u.get("ver", 1),
               "id": secrets.token_urlsafe(12), "exp": int(time.time()) + BROWSER_TTL}
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{raw}.{_sign(raw, _browser_key(data))}"


def _browser_id(token, username, data):
    """The id in a known_browser token, while it is username's and the account
    has not changed since (its password, or signing out everywhere)."""
    u = data.get("users", {}).get(username)
    if not token or not u or not data.get("signing_key"):
        return None
    raw, _, sig = token.rpartition(".")
    if not hmac.compare_digest(sig.encode(), _sign(raw, _browser_key(data)).encode()):
        return None
    payload = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))     # signed here: well formed
    if (payload["exp"] < time.time() or payload["v"] != u.get("ver", 1) or
            payload["a"] != _account_id(data, username, u)):
        return None
    return payload["id"]


def login(username, password, addr, remember=False, browser=None):
    """browser: what the request's BROWSER_COOKIE holds (known_browser)."""
    username = _name(username)
    data, u = _check_password(username, password, addr, browser=browser)
    identity = (_account_id(data, username, u), u.get("ver", 1))
    data = copy.deepcopy(_load(force=True, allow_stale=False))
    u = data.get("users", {}).get(username)
    if not u or identity != (_account_id(data, username, u), u.get("ver", 1)):
        raise PermissionError("The account changed during sign-in. Sign in again.")
    u["last_login"] = time.strftime("%Y-%m-%d %H:%M")
    _save(data)
    return issue_token(username, remember=remember, identity=identity)


def login_read_only(username, password, addr, remember=False, browser=None):
    """Sign in without writing: while a data move holds every write, an admin
    must still be able to sign in to give the move up. The last sign-in time
    is not recorded; attempts are limited as always (they are kept in memory)."""
    username = _name(username)
    data, u = _check_password(username, password, addr, read_only=True, browser=browser)
    return issue_token(username, remember=remember, identity=(_account_id(data, username, u), u.get("ver", 1)))


def logout_everywhere(username):
    # A copy: the accounts this copy holds change only once the save succeeds.
    data = copy.deepcopy(_load(force=True))
    u = data.get("users", {}).get(username)
    if u:
        _raise_version(data, username)
        _save(data)
        SESSIONS.revoke(username)
    return {"ok": True}


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("GET", "/api/auth/users"): ("admin", lambda request: list_users()),
}
