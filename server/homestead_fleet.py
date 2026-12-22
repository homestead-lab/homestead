"""Linked clusters: several Homesteads managed from any one of them.

Every linked Homestead keeps the same list of members and the same key. The
key signs every call one member makes to another - a page, an API call or a
console forwarded for a person, or one Homestead asking another for a move -
so no member keeps a password for another, and a call cannot be altered or
replayed on the way.

A person signs in to one member, whichever one they can reach, and picks a
cluster from the top bar. From then on the member they signed in to relays
the whole app - pages, API, consoles - to the one they picked, and signs each
request with who they are and their role. The member that answers serves its
own pages and applies its own rules to that role, as if they had signed in
there. Only one member needs to be reachable from outside.

Linking is done once with an admin account on the other Homestead, which is
used for that one sign-in and not kept. Unlinking a member changes the key,
so the one that left can no longer speak for the rest.
"""
import base64
import copy
import hashlib
import hmac
import json
import re
import secrets
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import homestead_audit as AUDIT_LOG
import homestead_fetch as FETCH
import homestead_icons as ICONS
import homestead_cookies as COOKIES
import homestead_names as NAMES
import homestead_response_headers as RESPONSE_HEADERS
import homestead_sessions as SESSIONS

kget = ksend = None
NS = "lab"
VERSION = ""
# What linked Homesteads say to each other. It goes up only when one would
# misread the other.
PROTOCOL = 1
COOKIE = COOKIES.CLUSTER
CONFIG = "homestead-fleet"
SECRET = "homestead-fleet-key"
# How far apart two members' clocks may be, and so how long a signed request
# stays valid.
SKEW = 300
TIMEOUT = 15
SHOWN_ADDRESS_MAX = 120     # the most of a redirect's address an error shows
# A member's answer: read to at most this many bytes (the same as the
# largest request body Homestead takes), and all of it within the call's
# timeout. It was read whole, and the timeout was per wait on the socket.
ANSWER_MAX_BYTES = 8 << 20
REASON_MAX_BYTES = 64 << 10
# How long the Fleet page waits for all the members' checks together.
SUMMARY_WAIT = 6
# member id -> the thread checking it, while it runs (summary()).
_checking = {}
_checking_lock = threading.Lock()

H_FROM = "X-Homestead-Fleet"
H_TIME = "X-Homestead-Fleet-Time"
H_NONCE = "X-Homestead-Fleet-Nonce"
H_USER = "X-Homestead-Fleet-User"
H_ROLE = "X-Homestead-Fleet-Role"
H_SIG = "X-Homestead-Fleet-Signature"

# Answered by the Homestead a person signed in to, never passed on: their own
# account and session, their devices' notifications, and the switch itself.
LOCAL = {"/api/fleet/switch", "/api/fleet/home", "/api/auth/login", "/api/auth/logout",
         "/api/auth/setup", "/api/auth/password", "/api/auth/signout-everywhere",
         "/api/auth/preferences/dashboard",
         "/api/push/subscribe", "/api/push/unsubscribe", "/api/push/test", "/api/push/status",
         "/api/alerts/pending", "/api/alerts/delivered", "/healthz", "/readyz", "/metrics"}
ROLES = ("viewer", "operator", "admin")
# Not passed on: they describe one connection, or who is asking, which the
# signature says instead. The caller's own Authorization (an API key) is
# for this Homestead only; the member trusts the signature, never a key.
HOP = {"connection", "keep-alive", "proxy-connection", "authorization", "proxy-authorization", "te", "trailer",
       "transfer-encoding", "upgrade", "host", "cookie", "content-length", "expect"}
# Interim answers (100, 103) a member may send before the answer itself.
INTERIM_MAX = 8

_site = lambda: ""
_address = lambda: ""
_lock = threading.RLock()
_cache = {"at": 0.0, "state": None, "key": None}
_nonces = {}
_status = {}


class Unreachable(Exception):
    """The other Homestead could not be asked. Worth trying again."""


class Moved(ValueError):
    """The other Homestead's address sends its calls to another address."""


def bind(_kget, _ksend, namespace, version="", site=None, address=None, earlier=None):
    """address: where this Homestead is reached now - its VIP once it has
    one. earlier: addresses it gave out before that (the node's own), which
    a stored address still showing is moved on from."""
    global kget, ksend, NS, VERSION, _site, _address, _earlier
    kget, ksend, NS, VERSION = _kget, _ksend, namespace, version
    _site = site or (lambda: "")
    _address = address or (lambda: "")
    _earlier = earlier or (lambda: ())
    _cache.update(at=0.0, state=None, key=None)


# ------------------------------------------------------------------ storage
def handle(name, taken=()):
    """A short, stable name for a member: what moves and URLs call it."""
    base = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")[:40].strip("-") or "homestead"
    out, n = base, 2
    while out in taken:
        out, n = f"{base}-{n}", n + 1
    return out


# A member's handle is part of the name a person it relays acts as here
# (fleet:<handle>:<name>), so it holds no ':'.
HANDLE = re.compile(r"[a-z0-9-]{1,40}")


def _plain_handles(rows):
    """Member records as kept: a handle that is not plain is made plain."""
    return [dict(m, handle=handle(m["handle"])) if m.get("handle") and not HANDLE.fullmatch(str(m["handle"])) else m
            for m in rows]


def _read():
    try:
        found = kget(f"/api/v1/namespaces/{NS}/configmaps/{CONFIG}")
        state = json.loads((found.get("data") or {}).get("fleet.json", "{}"))
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        state = {}
    key, _ = _read_key()
    return (state if isinstance(state, dict) else {}), key


def _read_key():
    """The clusters' key as stored, and the Secret it was read from (None when there is none)."""
    try:
        secret = kget(f"/api/v1/namespaces/{NS}/secrets/{SECRET}")
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        error.close()
        return b"", None
    return base64.b64decode((secret.get("data") or {}).get("key", "") or ""), secret


# In fleet.json: which key the list was saved with, so a key write that comes
# late cannot put an older list's key beside a newer list.
KEY_ID = "keyId"
# Also in fleet.json, beside keyId: when this Homestead saved the list naming
# that key (its own clock), and, for a key change made here, what finishes it
# (KEY_MADE: the change, the members it is for, the attempts made, and a MAC
# under the key stored before it; never a key). A list that names a key not
# stored after KEY_RESUME_AFTER seconds is finished by finish_key_change()
# when KEY_MADE says how, and shown on the Fleet page otherwise. KEY_UNTOLD:
# the members a finished change could not reach yet.
KEY_AT = "keyAt"
KEY_MADE = "keyMade"
KEY_UNTOLD = "keyUntold"
KEY_RESUME_AFTER = 60
# How soon after that the leader's platform loop, every ten minutes
# (homestead_storage_server._host_fix_loop), runs finish_key_change().
FINISHED_WITHIN = "within 15 minutes"
_unagreed = {}      # the keyId this copy saw named and not stored, for a list without KEY_AT, and since when


class KeyNotStored(RuntimeError):
    """The list naming a new key was saved, and the key was not stored."""


def _key_id(key):
    """Names a key without giving it away."""
    return hmac.new(key, b"homestead-fleet-key-id", hashlib.sha256).hexdigest()[:16]


def _mark_mac(key, mark, key_id):
    """Binds a KEY_MADE to the key stored when it was saved and to the keyId beside it."""
    body = json.dumps({**{k: v for k, v in mark.items() if k != "mac"}, KEY_ID: key_id}, sort_keys=True)
    return hmac.new(key, b"homestead-fleet-key-made\n" + body.encode(), hashlib.sha256).hexdigest()


# In the key's Secret, beside it: the key it replaced, while a finished key
# change still has members to send the new one to (KEY_UNTOLD).
PREVIOUS = "previous"


class _Unchanged(Exception):
    """The change has nothing to save."""


def _change(fn):
    """Change the links on what is stored when they are saved (#621).

    fn(state, key) gets the list and key as stored now and returns the
    (state, key) to save - key None keeps the stored one - or None when there
    is nothing to save. A change made here that has a new key returns
    (state, key, made): made is saved as KEY_MADE, so the change is finished
    even when its key is not stored. The list is written with the version
    read, so a change another copy of Homestead saved meanwhile makes this one
    read again and call fn again on that. A list or key that cannot be read
    stops the change: nothing is ever saved over them. A new key is written
    after the list, and only while the list stored is still the one saved with
    it, and for a change made here only while the key stored is still the
    one read with the list; KeyNotStored when that write fails. Returns the (state, key) stored."""
    import homestead_kube as KUBE
    with _lock:
        made = {}

        def apply(stored):
            if stored is not None and not isinstance(stored, dict):
                raise ValueError("The list of linked clusters is not a JSON object, so nothing was changed")
            state = stored or {}
            key, _ = _read_key()
            result = fn(copy.deepcopy(state), key)
            if result is None:
                made.update(state=state, key=key, new=None)
                raise _Unchanged
            new_state, new_key, *started = result
            own = {k: new_state[k] for k in (KEY_ID, KEY_AT, KEY_MADE, KEY_UNTOLD) if k in new_state}
            new_state = {k: v for k, v in new_state.items() if k not in own}
            if new_key is not None:
                new_state.update({KEY_ID: _key_id(new_key), KEY_AT: time.time()})
                if started and started[0] and key:
                    mark = {k: v for k, v in started[0].items() if k != "mac"}
                    new_state[KEY_MADE] = dict(mark, mac=_mark_mac(key, mark, new_state[KEY_ID]))
            else:
                new_state.update({k: state[k] for k in (KEY_ID, KEY_AT, KEY_MADE) if state.get(k)})
                untold = own[KEY_UNTOLD] if KEY_UNTOLD in own else state.get(KEY_UNTOLD)
                if untold:
                    new_state[KEY_UNTOLD] = untold
            # A change made here signs with the key read here, so its key is
            # stored only while that key is (expect); a key taken from another
            # member is stored as before.
            made.update(state=new_state, key=key if new_key is None else new_key, new=new_key,
                        prior=key if KEY_MADE in new_state and new_key is not None else b"")
            return new_state
        try:
            try:
                KUBE.update_json(f"/api/v1/namespaces/{NS}/configmaps/{CONFIG}", "fleet.json", apply,
                                 read=kget, write=ksend, indent=2)
            except _Unchanged:
                pass
            try:
                stored = made["new"] is None or _store_key(made["new"], expect=made["prior"])
            except Exception as error:
                reason = str(error).rstrip(".")[:160]
                raise KeyNotStored(f"The linked clusters' new key could not be stored ({reason}).") from error
            if not stored:
                # A list saved since with another key won: this copy uses those.
                made["state"], made["key"] = _read()
        except BaseException:
            _cache.update(at=0.0)       # whatever was saved, the next look reads it
            raise
        _cache.update(at=time.time(), state=made["state"], key=made["key"])
        return made["state"], made["key"]


def _store_key(key, attempts=4, expect=b"", previous=None):
    """Write the key a list was just saved with. The Secret is written with the
    version read; a list saved since with another key wins, and its own
    writer stores that key. expect: the key stored when the list was saved;
    a key another writer stored since is never replaced. previous: kept
    beside the key (PREVIOUS) for members still to be sent it; any other
    write drops it."""
    path = f"/api/v1/namespaces/{NS}/secrets/{SECRET}"
    encoded = base64.b64encode(key).decode()
    for _ in range(attempts):
        stored_key, current = _read_key()
        try:
            listed = json.loads((kget(f"/api/v1/namespaces/{NS}/configmaps/{CONFIG}").get("data") or {})
                                .get("fleet.json") or "{}")
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            error.close()
            listed = {}
        except ValueError:
            listed = None               # not a list this copy saved
        # The list was just saved naming this key. Any other list now - one
        # with another key, one an older Homestead saved with none, or none
        # at all - has its own writer, whose key this must not replace.
        if not isinstance(listed, dict) or listed.get(KEY_ID) != _key_id(key):
            return False
        if current is not None and stored_key == key and previous is None \
                and PREVIOUS not in (current.get("data") or {}):
            return True
        if expect and current is not None and stored_key not in (expect, key):
            raise RuntimeError("another change stored a different key meanwhile")
        data = {k: v for k, v in ((current or {}).get("data") or {}).items() if k != PREVIOUS}
        data["key"] = encoded
        if previous:
            data[PREVIOUS] = base64.b64encode(previous).decode()
        try:
            if current is None:
                ksend("POST", path.rsplit("/", 1)[0], {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
                                                     "metadata": {"name": SECRET, "namespace": NS}, "data": data})
            else:
                ksend("PUT", path, dict(current, data=data))
            return True
        except urllib.error.HTTPError as error:
            # 409: written or created meanwhile; 404 on the update: deleted meanwhile.
            if error.code != 409 and not (error.code == 404 and current is not None):
                raise
            error.close()
    raise RuntimeError("the linked clusters' key kept changing while it was being saved")


def _settled(state):
    """The list a change is made on has this Homestead's own id."""
    if not state.get("self"):
        raise ValueError("The list of linked clusters was removed in the meantime, so nothing was changed. Try again.")
    return state


def _load(fresh=False):
    """This Homestead's view of the links, read at most every few seconds."""
    with _lock:
        if not fresh and _cache["state"] is not None and time.time() - _cache["at"] < 5:
            return _cache["state"], _cache["key"]
        try:
            state, key = _read()
        except Exception:
            # The API server is briefly away: keep what was known.
            if _cache["state"] is not None and time.time() - _cache["at"] <= 30:
                return _cache["state"], _cache["key"]
            return {}, b""
        _cache.update(at=time.time(), state=state, key=key)
        return state, key


def _self_record(state=None, url=None):
    state = state or {}
    mine = next((m for m in state.get("members", []) if m.get("id") == state.get("self")), {})
    name = str(_site() or "").strip() or mine.get("name") or "Homestead"
    return {"id": state.get("self", ""), "handle": mine.get("handle") or handle(name),
            "name": name, "url": url or mine.get("url") or _address(),
            "added": mine.get("added") or time.strftime("%Y-%m-%d %H:%M")}


def _ensure():
    """The links as stored, created alone on first use: an id and a key.
    Only when they are not there: a list or key that cannot be read stops it."""
    def fn(state, key):
        changed, new_key = False, None
        if not state.get("self"):
            state = {"self": secrets.token_hex(6), "revision": 1, "updated": time.time(), "members": []}
            changed = True
        if not any(m.get("id") == state["self"] for m in state.get("members", [])):
            state.setdefault("members", []).insert(0, _self_record(state))
            changed = True
        if not key:
            new_key = secrets.token_bytes(32)
            changed = True
        return (state, new_key) if changed else None
    return _change(fn)


def self_id():
    return _load()[0].get("self", "")


def own_url():
    """The address linked clusters reach this Homestead at; "" when it has no links."""
    state = _load()[0]
    return next((m.get("url") or "" for m in state.get("members", []) if m.get("id") == state.get("self")), "")


def members():
    return list(_load()[0].get("members", []))


def others():
    me = self_id()
    return [m for m in members() if m.get("id") != me]


def linked():
    return len(members()) > 1


def member(ref):
    """A member by its id or its handle."""
    return next((m for m in members() if ref and ref in (m.get("id"), m.get("handle"))), None)


def words(name):
    """A recorded identity as a person reads it, for text Homestead writes:
    "alice (via Office)", "Office", "API key backup", "ada approving Claude Code".
    The same rules as UI.who in web/js/ui.js; tests/fixtures/who-cases.json holds
    the cases both follow. A linked Homestead is named by its member name, or its
    handle when the member list cannot be read.

    The name may come from a linked Homestead, so it is read at most WORDS_DEPTH
    levels deep (the rest is shown as recorded), and reading it never raises into
    the text it is for: anything unexpected gives the name as recorded."""
    s = "" if name is None else str(name)
    try:
        return _words(s, 0)
    except Exception:
        return s


WORDS_DEPTH = 3


def _words(s, depth):
    if depth >= WORDS_DEPTH:
        return s
    rest = s.split(":", 1)[1] if ":" in s else s
    cut = rest.find(":")

    def linked_name(handle):
        try:
            found = next((m for m in members() if m.get("handle") == handle), None)
        except Exception:
            found = None
        return (found or {}).get("name") or handle

    if s.startswith("api-key:"):
        return f"API key {rest}"
    if s.startswith("approving:") and cut > 0:
        return f"{_words(rest[cut + 1:], depth + 1)} approving {rest[:cut]}"
    if not s.startswith("fleet:"):
        return s
    if cut < 0 or cut == len(rest) - 1:
        return linked_name(rest if cut < 0 else rest[:cut])
    return f"{_words(rest[cut + 1:], depth + 1)} (via {linked_name(rest[:cut])})"


# ------------------------------------------------------------------ signing
def _digest(sender, stamp, nonce, method, target, user, role, body):
    return "\n".join([sender, stamp, nonce, method.upper(), target, user, role,
                      hashlib.sha256(body or b"").hexdigest()]).encode()


def sign(method, target, body=b"", user="", role="admin", key=None):
    """Headers that let another member know this request is from here, for whom.
    key: sign with this one, not the one stored - the key the members still
    hold while a new one is on its way to them."""
    state, stored = _load()
    key = key or stored
    if not key or not state.get("self"):
        return {}
    stamp, nonce = str(int(time.time())), secrets.token_hex(12)
    mac = hmac.new(key, _digest(state["self"], stamp, nonce, method, target, user, role, body),
                   hashlib.sha256).digest()
    return {H_FROM: state["self"], H_TIME: stamp, H_NONCE: nonce, H_USER: user, H_ROLE: role,
            H_SIG: base64.urlsafe_b64encode(mac).decode().rstrip("=")}


def signed(headers):
    return bool(headers.get(H_FROM))


def verify(headers, method, target, body=b""):
    """Who a signed request is from and for, or PermissionError.

    A person forwarded by another member is `fleet:<that member's handle>:<name>`,
    with the role they hold there. A call Homestead makes itself - a move, a
    sync - is `fleet:<handle>`, as admin. No account made since usernames
    stopped taking ':' can have such a name, so a person relayed here does not
    share alerts, setup, diagnostics or history with a local account.
    """
    sender, stamp = headers.get(H_FROM, ""), headers.get(H_TIME, "")
    nonce, user, role = headers.get(H_NONCE, ""), headers.get(H_USER, ""), headers.get(H_ROLE, "")
    state, key = _load()
    origin = next((m for m in state.get("members", []) if m.get("id") == sender), None)
    if not key or not origin or sender == state.get("self"):
        raise PermissionError("not signed by a linked Homestead")
    try:
        age = abs(time.time() - int(stamp))
    except ValueError:
        raise PermissionError("signed request has no time") from None
    if age > SKEW:
        raise PermissionError("signed request is too old, or the clocks differ by more than five minutes")
    given = headers.get(H_SIG, "")
    mac = base64.urlsafe_b64encode(hmac.new(key, _digest(sender, stamp, nonce, method, target, user, role, body),
                                            hashlib.sha256).digest()).decode().rstrip("=")
    if not nonce or not hmac.compare_digest(given, mac):
        raise PermissionError("signature does not match")
    _claim_nonce(sender, nonce)
    with _lock:
        now = time.time()
        for seen in [n for n, until in _nonces.items() if until < now]:
            _nonces.pop(seen, None)
        if nonce in _nonces:
            raise PermissionError("signed request was already used")
        _nonces[nonce] = now + 2 * SKEW
    if role and role not in ROLES:
        raise PermissionError("unknown role")
    via = f"fleet:{origin['handle'] if HANDLE.fullmatch(origin.get('handle') or '') else sender}"
    # A name from an older Homestead, or a crafted one, may hold ':'; written as
    # the look-alike '∶' (as agent key names are), it cannot pass for another form.
    user = str(user or "").replace(":", "∶")
    return {"sender": origin, "role": role, "user": (f"{via}:{user}" if user else via) if role else ""}


class ReplayStore:
    """The nonces linked Homesteads have used, shared by every copy of this
    one through a ConfigMap whose resourceVersion is the replay boundary.

    A claim is durable before it returns, as before, so a nonce one copy
    took is refused by the other. What changed (#985): claims that arrive
    while a write is under way wait for it and then go out together in the
    next write, one GET and one PUT for the batch instead of per request;
    and the ConfigMap as this copy last wrote it is kept, so a claim reads
    it again only after another copy changed it (the PUT answers 409)."""
    LIMIT = 8000

    def __init__(self):
        self._cv = threading.Condition()
        self._pending = []          # tickets waiting for the next write
        self._writing = False
        self._current = None        # the ConfigMap as this copy last wrote or read it

    def claim(self, sender, nonce):
        ticket = {"digest": hashlib.sha256((sender + ":" + nonce).encode()).hexdigest(), "done": False, "error": None}
        with self._cv:
            self._pending.append(ticket)
            while not ticket["done"]:
                if self._writing:
                    self._cv.wait()
                    continue
                self._writing, batch, self._pending = True, self._pending, []
                self._cv.release()
                try:
                    self._write(batch)
                finally:
                    self._cv.acquire()
                    self._writing = False
                    self._cv.notify_all()
        if ticket["error"]:
            raise PermissionError(ticket["error"])

    def _write(self, batch):
        path = f"/api/v1/namespaces/{NS}/configmaps/{NAMES.BRAND}-fleet-replay"
        try:
            for _attempt in range(4):
                current = self._current
                if current is None:
                    try:
                        current = kget(path)
                    except urllib.error.HTTPError as error:
                        if error.code != 404:
                            raise PermissionError("fleet replay store is unavailable") from error
                        current = {}
                now = time.time()
                records = {k: until for k, until in json.loads((current.get("data") or {}).get("nonces", "{}")).items()
                           if until > now}
                for ticket in batch:
                    ticket["error"] = None
                    if ticket["digest"] in records:
                        ticket["error"] = "signed request was already used"
                    elif len(records) >= self.LIMIT:
                        ticket["error"] = "The linked clusters' request limit was reached. Try again later."
                    else:
                        records[ticket["digest"]] = now + 2 * SKEW
                if all(ticket["error"] for ticket in batch):
                    return
                meta = {"name": NAMES.BRAND + "-fleet-replay", "namespace": NS}
                if current.get("metadata", {}).get("resourceVersion"):
                    meta["resourceVersion"] = current["metadata"]["resourceVersion"]
                body = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": meta,
                        "data": {"nonces": json.dumps(records, separators=(",", ":"))}}
                try:
                    written = ksend("PUT" if current else "POST", path if current else path.rsplit("/", 1)[0], body)
                except urllib.error.HTTPError as error:
                    self._current = None        # changed or gone elsewhere: read it again
                    if error.code not in (404, 409):
                        raise PermissionError("fleet replay store is unavailable") from error
                    continue
                kept = written if isinstance(written, dict) and (written.get("metadata") or {}).get("resourceVersion") else None
                self._current = kept and {"metadata": kept["metadata"], "data": kept.get("data") or {}}
                return
            raise PermissionError("The linked clusters' request store is busy. Try again.")
        except PermissionError as error:
            for ticket in batch:
                ticket["error"] = ticket["error"] or str(error)
        except Exception as error:
            self._current = None
            for ticket in batch:
                ticket["error"] = "fleet replay store is unavailable"
            print(f"Fleet replay store: {str(error)[:200]}", flush=True)
        finally:
            for ticket in batch:
                ticket["done"] = True


_replay = ReplayStore()


def _claim_nonce(sender, nonce):
    """Kubernetes resourceVersion provides a replay boundary across replicas."""
    _replay.claim(sender, nonce)


def console_authorizer(sender):
    state, key = _load()
    def valid():
        fresh_state, fresh_key = _read()
        return bool(key and fresh_key and hmac.compare_digest(key, fresh_key) and
                    any(m.get("id") == sender for m in fresh_state.get("members", [])))
    return valid


# ------------------------------------------------------------------ calling
def _open(request, timeout, deadline, cuts):
    context = ssl.create_default_context() if request.full_url.startswith("https") else None
    # Every connection's socket goes to a FETCH.Cut (into cuts), shut at deadline whatever it
    # waits for; redirects by the rule of every other outside read: credentials stay on their origin.
    opener = FETCH._opener(deadline, cuts, context, "the linked cluster's answer")
    return opener.open(request, timeout=timeout)


def _moved_to(sent, error):
    """Where a failed call was redirected, when that is another origin: the
    address shown (scheme, host and port only, cut at SHOWN_ADDRESS_MAX) and
    whether it may be used, or None. "" is an address not shown."""
    to = error.geturl() or sent
    if 300 <= error.code < 400 and to == sent and error.headers:
        to = urllib.parse.urljoin(sent, error.headers.get("Location") or "")
    try:
        if FETCH._origin(to) == FETCH._origin(sent):
            return None
        parts = urllib.parse.urlsplit(to)
        scheme, host, port = parts.scheme.lower(), parts.hostname or "", parts.port
    except ValueError:
        return "", False
    if scheme not in ("http", "https") or not re.fullmatch(r"[a-z0-9.-]+|[0-9a-f:.]+", host):
        return "", False
    shown = f"{scheme}://{f'[{host}]' if ':' in host else host}{f':{port}' if port else ''}"
    if len(shown) > SHOWN_ADDRESS_MAX:
        shown = shown[:SHOWN_ADDRESS_MAX - 1] + "\u2026"
    return shown, scheme == "https" or sent.startswith("http:")


def _reason(error):
    try:
        return str(json.loads(error.read(REASON_MAX_BYTES).decode("utf-8", "replace") or "{}").get("error") or "")[:240]
    except Exception:
        return ""


def _json(url, method, path, body=None, token="", headers=None, timeout=TIMEOUT):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url.rstrip("/") + path, data=data, method=method)
    request.add_header("Accept", "application/json")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    if method != "GET":
        request.add_header("X-Homestead-Auth", "1")
    if token:
        request.add_header("Cookie", f"homestead_session={token}")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    deadline = time.monotonic() + timeout
    cuts = []
    late = f"no answer within {timeout:g} seconds"
    try:
        with _open(request, timeout, deadline, cuts) as response:
            body = FETCH.read(response, ANSWER_MAX_BYTES, deadline, "the linked cluster's answer")
            if any(cut.fired.is_set() for cut in cuts):     # cut short: what was read is not an answer
                raise Unreachable(late)
            return json.loads(body.decode() or "{}"), response
    except urllib.error.HTTPError as error:
        reason = _reason(error)
        if any(cut.fired.is_set() for cut in cuts):
            # The refusal's body trickled past the deadline: the member did
            # answer, so its status stands; what was read of the reason does not.
            reason = ""
        moved = _moved_to(request.full_url, error)
        if moved:
            shown, usable = moved
            said = (f"the address redirects to {shown}. Change the address to that one" if usable else
                    "the address redirects somewhere Homestead does not follow. "
                    "A linked cluster's address must be an https address that answers by itself")
            said += f" ({reason or f'HTTP {error.code}'})."
            raise (Unreachable if error.code >= 500 else Moved)(said) from error
        if error.code >= 500:
            raise Unreachable(reason or f"HTTP {error.code}") from error
        raise ValueError(reason or f"HTTP {error.code}") from error
    except Unreachable:
        raise
    except ValueError as error:
        if any(cut.fired.is_set() for cut in cuts):
            raise Unreachable(late) from error
        raise
    except Exception as error:
        if any(cut.fired.is_set() for cut in cuts) or isinstance(getattr(error, "reason", error), TimeoutError):
            raise Unreachable(late) from error
        raise Unreachable(f"no answer from {url}: {str(error)[:120]}") from error
    finally:
        for cut in cuts:
            cut.cancel()
            cut.close()


def call(ref, method, path, body=None, timeout=TIMEOUT, user="", role="admin", signing_key=None):
    """Ask another member, signed. Returns its JSON answer."""
    target = member(ref) if isinstance(ref, str) else ref
    if not target:
        raise ValueError(f"no linked cluster called {ref}")
    data = json.dumps(body).encode() if body is not None else b""
    full = urllib.parse.urlparse(target["url"].rstrip("/") + path)
    signature = sign(method, full.path + (f"?{full.query}" if full.query else ""), data, user, role, key=signing_key)
    try:
        payload, _ = _json(target["url"], method, path, body, headers=signature, timeout=timeout)
    except ValueError as error:
        raise ValueError(f"{target.get('name')}: {error}") from error
    except Unreachable as error:
        raise Unreachable(f"{target.get('name')}: {error}") from error
    return payload


def _clean_url(url):
    url = str(url or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("an address is a http:// or https:// URL")
    return url


# ------------------------------------------------------------------ state
def hello():
    """Which Homestead this is, as a linked one asks."""
    state, _ = _load()
    mine = _self_record(state)
    return {"id": state.get("self", ""), "handle": mine["handle"], "name": mine["name"],
            "version": VERSION, "protocol": PROTOCOL, "revision": int(state.get("revision") or 0),
            "members": len(state.get("members", []))}


def shared_state():
    """The member list, for a member that fell behind. Never the key."""
    state, _ = _load()
    return {"revision": int(state.get("revision") or 0), "updated": state.get("updated", 0),
            "members": state.get("members", [])}


def check(target):
    """Whether a member answers, and what it runs. Remembered for half a minute."""
    seen = _status.get(target["id"])
    if seen and time.time() - seen["at"] < 30:
        return seen
    try:
        there = call(target, "GET", "/api/fleet/hello", timeout=4)
        row = {"at": time.time(), "reachable": True, "version": there.get("version", ""),
               "name": there.get("name") or target.get("name"), "revision": int(there.get("revision") or 0),
               "protocol": int(there.get("protocol") or 0), "error": ""}
    except Exception as error:
        row = {"at": time.time(), "reachable": False, "version": "", "name": target.get("name"),
               "revision": 0, "protocol": 0, "error": str(error)[:200]}
    _status[target["id"]] = row
    return row


def _check_into(row, checks):
    try:
        checks[row["id"]] = check(row)
    finally:
        with _checking_lock:
            if _checking.get(row["id"]) is threading.current_thread():
                del _checking[row["id"]]


def _start_checks(rows, checks):
    """A thread checking each member into checks, unless one from an earlier
    page load still runs for it (a member that does not answer would gain a
    thread per page load): that one is waited for instead."""
    threads = []
    for row in rows:
        with _checking_lock:
            running = _checking.get(row["id"])
            if running is not None and running.is_alive():
                threads.append(running)
                continue
            thread = _checking[row["id"]] = threading.Thread(target=_check_into, args=(row, checks), daemon=True)
        thread.start()
        threads.append(thread)
    return threads


def _wait(threads, end):
    for thread in threads:
        thread.join(max(0, end - time.monotonic()))


def _pending(member_id):
    """A member with no answer in this page load: its last known state, or
    none, marked as still being checked while its check runs."""
    last = _status.get(member_id) or {}
    with _checking_lock:
        running = member_id in _checking
    if not running:
        return last
    return {**last, "checking": True, "error": last.get("error") or "still checking"}


def follow_address(previous=()):
    """Move this Homestead's stored address onto its VIP when the stored one
    is only the address it was given before it had one - the node's own, or
    none, or a VIP it has just left (previous). An address an admin typed
    is theirs and stays. Returns the new one, told to the other members."""
    state, _ = _load()
    mine = next((m for m in state.get("members", []) if m.get("id") == state.get("self")), None)
    now = _address()
    given = set(_earlier() or ()) | set(previous)

    def movable(mine):
        return bool(mine and now and mine.get("url") != now and (not mine.get("url") or mine["url"] in given))
    if not movable(mine):
        return ""
    # Checked again on the list as saved: an address typed meanwhile on another copy stays.
    return now if set_address(now, only_if=movable).get("saved", True) else ""


def summary(via=None):
    """Every linked cluster, with whether it answers here and what it runs."""
    state, _ = _load()
    if not state.get("self"):
        state, _ = _ensure()
    me = state["self"]
    rows = [m for m in state.get("members", []) if m.get("id") != me]
    checks = {}
    end = time.monotonic() + SUMMARY_WAIT     # one wait for all of them, not one each
    _wait(_start_checks(rows, checks), end)
    # A member that has heard of a newer list than this one: bring it here.
    seen_now = dict(checks)   # a late check may still add to checks
    ahead = max((c for c in seen_now.values() if c.get("reachable")), key=lambda c: c["revision"], default=None)
    if ahead and ahead["revision"] > int(state.get("revision") or 0):
        source = next((m for m in rows if seen_now.get(m["id"]) is ahead), None)
        try:
            adopt(call(source, "GET", "/api/fleet/state", timeout=4))
            state, _ = _load(fresh=True)
        except Exception:
            pass
        # The members only the newer list names: checked as the others were,
        # within what is left of the same wait.
        newcomers = [row for row in state.get("members", []) if row.get("id") != me and row["id"] not in seen_now]
        _wait(_start_checks(newcomers, checks), end)
    seen_now = dict(checks)
    out = []
    for m in state.get("members", []):
        mine = m.get("id") == me
        seen = {} if mine else seen_now.get(m["id"]) or _pending(m["id"])
        out.append({"id": m["id"], "handle": m.get("handle", ""), "url": m.get("url", ""),
                    "name": _self_record(state)["name"] if mine else seen.get("name") or m.get("name", ""),
                    "self": mine, "version": VERSION if mine else seen.get("version", ""),
                    "reachable": True if mine else bool(seen.get("reachable")),
                    "error": "" if mine else seen.get("error", ""),
                    "compatible": True if mine else (seen.get("protocol") in (0, PROTOCOL) or not seen.get("reachable")),
                    "checking": False if mine else bool(seen.get("checking")),
                    # Whether it has ever answered a check, even with an error: every
                    # check's row has "at". The web says "still checking" only without one (#1083).
                    "answered": True if mine else "at" in seen})
    return {"self": me, "protocol": PROTOCOL, "linked": len(out) > 1, "members": out,
            "via": (via or {}).get("name", ""), "via_id": (via or {}).get("id", ""),
            "address": _self_record(state)["url"], "suggested_address": _address(),
            "notice": _key_notice(*_load())}


def adopt(incoming, sender=None):
    """Take a newer member list from another member.

    The newer list wins. A list without this Homestead in it means it was
    unlinked: it goes back to standing alone, with a key of its own.
    """
    revision = int(incoming.get("revision") or 0)
    rows = _plain_handles([m for m in incoming.get("members") or [] if isinstance(m, dict) and m.get("id")])
    outcome = {}

    def fn(state, key):
        _settled(state)
        ours = int(state.get("revision") or 0)
        if revision < ours or (revision == ours and rows == state.get("members")):
            outcome.clear()
            outcome.update(changed=False, revision=ours)
            return None
        if not any(m["id"] == state["self"] for m in rows):
            fresh = {"self": state["self"], "revision": revision + 1, "updated": time.time(),
                     "members": [_self_record(state)]}
            outcome.clear()
            outcome.update(changed=True, left=True, revision=fresh["revision"])
            return fresh, secrets.token_bytes(32), {"change": "leave", "rest": [], "revision": 0}
        outcome.clear()
        outcome.update(changed=True, revision=revision)
        return {"self": state["self"], "revision": revision, "updated": incoming.get("updated") or time.time(),
                "members": rows}, (base64.b64decode(incoming["key"]) if incoming.get("key") else None)
    with _lock:
        _ensure()
        _change(fn)
        if outcome.get("left"):
            _status.clear()
        return dict(outcome)


def _broadcast(state, skip=(), key=None, signing_key=None, missed_ids=None, must_take=False):
    """Tell every other member about a change. Returns who could not be told
    (and adds their ids to missed_ids). must_take: a member that answers
    without taking the list sent (it holds a newer one) counts as not told."""
    payload = {"revision": state["revision"], "updated": state["updated"], "members": state["members"]}
    if key:
        payload["key"] = base64.b64encode(key).decode()
    missed = []
    for m in state["members"]:
        if m["id"] == state["self"] or m["id"] in skip:
            continue
        try:
            answer = call(m, "POST", "/api/fleet/sync", payload, timeout=8, signing_key=signing_key)
            if must_take and not (isinstance(answer, dict) and answer.get("changed") is True):
                raise ValueError("it did not take the list sent")
        except Exception as error:
            missed.append(f"{m.get('name')}: {str(error)[:160]}")
            if missed_ids is not None:
                missed_ids.append(m["id"])
    return missed


# ------------------------------------------------------------------ linking
def _login(url, username, password):
    try:
        _, response = _json(url, "POST", "/api/auth/login",
                            {"username": username, "password": password, "remember": False})
    except Moved:
        raise
    except ValueError as error:
        raise ValueError(f"that Homestead refused the sign-in: {error}") from error
    except Unreachable as error:
        raise ValueError(f"Homestead could not reach that Homestead: {error}") from error
    cookie = response.headers.get("Set-Cookie", "")
    token = cookie.split("homestead_session=", 1)[-1].split(";", 1)[0] if cookie else ""
    if not token:
        raise ValueError("that Homestead signed in but sent no session")
    return token


def _plain(url):
    return str(url or "").strip().lower().startswith("http://")


def _refuse_plain(sent_to, what, plain_ok):
    """Secrets cross plain http:// only when the person agreed to it (#602)."""
    plain = [m for m in sent_to if _plain(m.get("url"))]
    if plain and not plain_ok:
        names = ", ".join(f"{m.get('name') or m.get('url')} ({m.get('url')})" for m in plain)
        raise ValueError(f"{what} would go unencrypted to {names}: that is a plain http:// address. "
                         "Agree to send it unencrypted, or give it an https:// address. Nothing was sent.")


# How long a link waits for a key change saved on another copy to store its
# key: its list (naming the key) is written first, the key a moment after.
KEY_SETTLE = 3


def _agreed_key():
    """The list and key as stored, once the list names the key stored.

    A key write normally follows its list write immediately, so wait briefly
    for it. If they still differ, do not give the stored key to a new member:
    an unlinked member may still hold it, and the writer may yet store the key
    the list names. A later link can proceed once the key change is finished.
    """
    end = time.monotonic() + KEY_SETTLE
    state, key = _ensure()
    while state.get(KEY_ID) not in (None, _key_id(key)) and time.monotonic() < end:
        time.sleep(0.1)
        state, key = _ensure()
    if state.get(KEY_ID) not in (None, _key_id(key)):
        age = _unfinished_for(state, key)
        if age is not None and age >= KEY_RESUME_AFTER:
            notice = _key_notice(state, key)
            if notice:
                guidance = f"Open the Fleet page for recovery instructions. {notice['detail']}"
            elif _resumable(state, key):
                guidance = (f"Homestead tries to finish it on its own {FINISHED_WITHIN}. "
                            "If it remains blocked, open the Fleet page.")
            else:
                guidance = "Open the Fleet page for recovery instructions."
        else:
            guidance = ("The key change can still finish. Try again shortly. "
                        "If the link stays blocked for 15 minutes, open the Fleet page for recovery instructions.")
        raise ValueError(f"The linked clusters' key change is not finished. {guidance}")
    return state, key


class _Stale(Exception):
    """What a link was sent on changed before it was saved."""


def _unlink_accepted(record, rows, revision, key, reason):
    """Tell a Homestead that accepted a link not saved here to stand alone
    again: the list it was sent, without it, under a newer revision, signed
    with the key it was sent. Returns what to tell the person."""
    name = record.get("name") or record["url"]
    try:
        told = call(record, "POST", "/api/fleet/sync",
                    {"revision": revision + 1, "updated": time.time(), "members": rows},
                    timeout=8, signing_key=key).get("left")
        error = "" if told else "it did not stand alone"
    except Exception as failed:
        error = str(failed)[:160]
    if not error:
        return f"{name} was not linked: {reason} while it was being asked. {name} was told to stand alone again. Try again."
    return (f"{name} was not linked: {reason} while it was being asked, and {name} could not be told ({error}). "
            f"Open {name}, unlink it there, then try again.")


def join(url, username, password, own_url="", plain_ok=False):
    """Link another Homestead to this one and every one already linked here.

    The account is used for this one sign-in; it must be an admin there. The
    other Homestead must stand alone: joining two groups is done one member
    at a time, so nothing is linked by accident.
    """
    url = _clean_url(url)
    state, key = _ensure()
    own = own_url or _self_record(state)["url"]
    if not own:
        raise ValueError("say how the other Homestead reaches this one: this one's address, with its port")
    own = _clean_url(own)
    if any(m.get("url") == url for m in state.get("members", [])):
        raise ValueError("that address is already linked")
    _refuse_plain([{"url": url}, {"name": "this Homestead's address", "url": own}],
                  "the admin password and the clusters' key", plain_ok)
    token = _login(url, username, password)
    try:
        there, _ = _json(url, "GET", "/api/fleet", token=token)
    except ValueError as error:
        raise ValueError(f"That Homestead cannot be linked. Update it to {VERSION} first ({error}).") from error
    if any(m.get("id") == there.get("self") for m in state.get("members", [])):
        raise ValueError(f"{(there.get('members') or [{}])[0].get('name') or 'that Homestead'} is already linked")
    if len(there.get("members") or []) > 1:
        raise ValueError(f"that Homestead is already linked with {len(there['members']) - 1} other cluster(s). "
                         "Unlink it there first, or link this one from there.")
    if int(there.get("protocol") or 0) != PROTOCOL:
        raise ValueError("That Homestead links clusters differently. Update both to the same release first.")
    state, key = _agreed_key()
    me = state["self"]
    rows = [dict(m, url=own) if m["id"] == me else m for m in state["members"]]
    revision = int(state.get("revision") or 0) + 1
    # Asked without the lock (#1546): every Fleet read and change takes it,
    # and the other Homestead may be slow to answer.
    record, _ = _json(url, "POST", "/api/fleet/accept", {
        "key": base64.b64encode(key).decode(), "members": rows, "revision": revision, "url": url}, token=token)
    if not record.get("id"):
        raise ValueError("that Homestead did not say who it is")
    record = _plain_handles([{k: record.get(k, "") for k in ("id", "handle", "name", "added")}])[0]
    record["url"] = url
    sent = rows + [record]

    def fn(state, stored_key):
        # What the other Homestead was sent must still hold on the list stored
        # now: every member it was sent, the key it was sent, the address not
        # linked since. A change another copy saved meanwhile that keeps those
        # (a rename, an address, a member linked) stays, under a newer revision,
        # and the new member hears the list as saved.
        if state.get("self") != me:
            raise _Stale("the list of linked clusters was removed")
        # The list names its key (KEY_ID) before the key itself is stored: a
        # list saved meanwhile with a new key shows here before its key does.
        if (not stored_key or not hmac.compare_digest(stored_key, key)
                or state.get(KEY_ID) not in (None, _key_id(key))):
            raise _Stale("the linked clusters' key changed")
        if not {m["id"] for m in rows} <= {m.get("id") for m in state.get("members", [])}:
            raise _Stale("a linked cluster was unlinked")
        if any(m.get("url") == url and m.get("id") != record["id"] for m in state.get("members", [])):
            raise _Stale("that address was linked")
        now = [dict(m, url=own) if m["id"] == me else m
               for m in state.get("members", []) if m["id"] != record["id"]]
        return {"self": me, "revision": max(int(state.get("revision") or 0) + 1, revision),
                "updated": time.time(), "members": now + [record]}, None
    try:
        state, _ = _change(fn)
    except _Stale as stale:
        raise ValueError(_unlink_accepted(record, rows, revision, key, str(stale))) from None
    _status.pop(record["id"], None)
    # The new member already has the list it was sent - unless another copy
    # changed the list meanwhile: then it hears the list as saved too.
    fresh = state["revision"] == revision and state["members"] == sent
    missed = _broadcast(state, skip=(record["id"],) if fresh else ())
    return {"ok": True, "member": record, "missed": missed}


def accept(body):
    """Be linked by another Homestead: take its key and its members."""
    taken = {}

    def fn(state, _key):
        # Checked again on the list stored now: a link saved meanwhile by
        # another copy is refused the same way.
        _settled(state)
        if len(state.get("members", [])) > 1:
            raise ValueError("This Homestead is already linked. Unlink it first.")
        mine = _self_record(state, url=url)
        mine["handle"] = handle(mine["name"], {m.get("handle") for m in rows})
        taken["mine"] = mine
        return {"self": state["self"], "revision": int(body.get("revision") or 1), "updated": time.time(),
                "members": rows + [mine]}, base64.b64decode(body["key"])
    with _lock:
        state, _ = _ensure()
        if len(state.get("members", [])) > 1:
            raise ValueError("This Homestead is already linked. Unlink it first.")
        rows = _plain_handles([m for m in body.get("members") or [] if isinstance(m, dict) and m.get("id")])
        if not rows or not body.get("key"):
            raise ValueError("nothing to link to")
        url = _clean_url(body.get("url") or "")
        _change(fn)
        _status.clear()
        return taken["mine"]


def remove(ref, plain_ok=False):
    """Unlink a member. The rest get a new key; the one leaving is told first."""
    state, key = _ensure()
    target = member(ref)
    if not target:
        raise ValueError(f"no linked cluster called {ref}")
    if target["id"] == state["self"]:
        return leave(plain_ok)
    rows = [m for m in state["members"] if m["id"] != target["id"]]
    _refuse_plain([m for m in rows if m["id"] != state["self"]], "the clusters' new key", plain_ok)
    state = {"self": state["self"], "revision": int(state.get("revision") or 0) + 1,
             "updated": time.time(), "members": rows}
    try:
        call(target, "POST", "/api/fleet/sync",
             {"revision": state["revision"], "updated": state["updated"], "members": rows}, timeout=8)
        told = True
    except Exception:
        told = False
    fresh, told_revision, held = secrets.token_bytes(32), state["revision"], {}

    def fn(state, key):
        # On the list stored now: a change another copy saved meanwhile stays,
        # and the new key goes to exactly the members of the list saved.
        _settled(state)
        rows = [m for m in state.get("members", []) if m["id"] != target["id"]]
        _refuse_plain([m for m in rows if m["id"] != state["self"]], "the clusters' new key", plain_ok)
        sent_to = [[m["id"], m.get("url")] for m in rows if m["id"] != state["self"]]
        agreed = [pair for pair in sent_to if plain_ok is True and _plain(pair[1])]
        held["key"] = key
        return {"self": state["self"], "revision": max(int(state.get("revision") or 0) + 1, told_revision),
                "updated": time.time(), "members": rows}, fresh, {"change": "remove", "removed": target["id"],
                                                         "for": sent_to, "plainAgreed": agreed}
    try:
        saved, in_force = _change(fn)
    except KeyNotStored as error:
        _status.pop(target["id"], None)
        forget_answers(target["id"])
        raise ValueError(f"{target.get('name') or ref} is unlinked here. {error} Homestead stores a new key "
                         f"and sends it to the other clusters on its own {FINISHED_WITHIN}.") from None
    # Saved first, then sent, signed with the key the members still hold: the
    # key never reaches a member another copy unlinked meanwhile. When a list
    # saved since with another key won, that list's own writer sends its key.
    missed = _broadcast(saved, key=fresh, signing_key=held["key"]) if in_force == fresh else []
    _status.pop(target["id"], None)
    forget_answers(target["id"])
    return {"ok": True, "told": told, "missed": missed}


def leave(plain_ok=False):
    """Stop being linked: the others keep each other, this one stands alone."""
    state, key = _ensure()
    rows = [m for m in state["members"] if m["id"] != state["self"]]
    if not rows:
        return {"ok": True, "missed": []}
    _refuse_plain(rows, "the clusters' new key", plain_ok)
    rest = {}

    def fn(state, key):
        # The rest are the members of the list as saved: one another copy
        # unlinked meanwhile is not sent their new key.
        _settled(state)
        others = [m for m in state.get("members", []) if m["id"] != state["self"]]
        _refuse_plain(others, "the clusters' new key", plain_ok)
        revision = int(state.get("revision") or 0) + 1
        rest.update(held=key, group={"self": state["self"], "revision": revision, "updated": time.time(),
                                     "members": others})
        return {"self": state["self"], "revision": revision + 1, "updated": time.time(),
                "members": [_self_record(state)]}, secrets.token_bytes(32), \
            {"change": "leave", "rest": others, "revision": revision,
             "plainAgreed": [[m["id"], m.get("url")] for m in others if plain_ok is True and _plain(m.get("url"))]}
    try:
        _change(fn)
    except KeyNotStored as error:
        _status.clear()
        forget_answers()
        raise ValueError(f"This cluster stands alone here. {error} Homestead finishes unlinking it and tells "
                         f"the other clusters on its own {FINISHED_WITHIN}.") from None
    # The rest get a key this one forgets, so it cannot speak for them after;
    # signed with the key they still hold, as this one now has its own.
    missed = _broadcast(rest["group"], key=secrets.token_bytes(32), signing_key=rest["held"]) \
        if rest["group"]["members"] else []
    _status.clear()
    forget_answers()
    return {"ok": True, "missed": missed}


def _unfinished_for(state, key):
    """How long, in seconds, the list has named a key other than the one
    stored; None when they agree, or when no key is stored (_ensure() creates
    one). Timed from KEY_AT, this Homestead's own clock; for a list without it
    (saved by an older release), from when this copy first saw it."""
    named = state.get(KEY_ID)
    if not key or not named or named == _key_id(key):
        return None
    at = state.get(KEY_AT)
    if isinstance(at, (int, float)) and time.time() >= at:
        return time.time() - at
    with _lock:
        if named not in _unagreed:
            _unagreed.clear()
            _unagreed[named] = time.monotonic()
        return time.monotonic() - _unagreed[named]


def _resumable(state, key):
    """(made, members to tell) when the list's KEY_MADE says how to finish its
    key change here, else None. KEY_MADE must carry a MAC under the key stored
    now (the one stored when it was saved), and apply: an unlink while this
    Homestead is on the list and the cluster unlinked is not, or a leave while
    it stands alone. A plain http:// member only when the person agreed to
    that member for the change."""
    made, me = state.get(KEY_MADE), state.get("self")
    if not isinstance(made, dict) or not me or not key or not state.get(KEY_ID):
        return None
    if not hmac.compare_digest(str(made.get("mac") or ""), _mark_mac(key, made, state[KEY_ID])):
        return None
    members = [m for m in state.get("members") or [] if isinstance(m, dict)]
    ids = [m.get("id") for m in members]
    if made.get("change") == "remove" and me in ids and made.get("removed") and made["removed"] not in ids:
        # Only the members the unlink was for, at the addresses they had: a
        # member linked or moved since needs a person.
        rest = [m for m in members if m.get("id") != me]
        if not all(_may_send(made, m) for m in rest):
            return None
    elif made.get("change") == "leave" and ids == [me]:
        rest = [m for m in made.get("rest") or [] if isinstance(m, dict) and m.get("id") not in (None, "", me)]
        if not all(_may_send(made, m, [[r["id"], r.get("url")] for r in rest]) for m in rest):
            return None
    else:
        return None
    return made, rest


def _may_send(made, m, recorded=None):
    """A key change's key may go to member m: m was one the change was for,
    at the address it has now, and a plain http:// address only when the
    person agreed to it for that member at that address."""
    pair = [m.get("id"), m.get("url")]
    if pair not in (recorded if recorded is not None else made.get("for") or []):
        return False
    return not _plain(pair[1]) or pair in (made.get("plainAgreed") or [])


def _tell_untold():
    """Send the key in force to the members a finished unlink could not reach
    (KEY_UNTOLD), signed with the key they hold (PREVIOUS). Each one reached is
    taken off the list; once none is left, PREVIOUS is deleted."""
    state, key = _read()
    untold, made = state.get(KEY_UNTOLD) or [], state.get(KEY_MADE) or {}
    if not untold or made.get("change") != "remove" or not key or state.get(KEY_ID) != _key_id(key):
        return ""
    _, secret = _read_key()
    previous = base64.b64decode(((secret or {}).get("data") or {}).get(PREVIOUS) or "")
    if not previous or not hmac.compare_digest(str(made.get("mac") or ""), _mark_mac(previous, made, state[KEY_ID])):
        return ""
    named = state[KEY_ID]
    # Checked again before each send: a member at another address, or at a
    # plain http:// one nobody agreed to, stays untold and shown.
    listed = {m.get("id") for m in state.get("members", [])}
    sending = [m["id"] for m in state.get("members", []) if m.get("id") in untold and _may_send(made, m)]
    # A member whose answer was lost may hold the key already: one that
    # accepts a read signed with it is counted as told.
    for m in state.get("members", []):
        if m.get("id") in sending:
            try:
                call(m, "GET", "/api/fleet/hello", timeout=4)
                sending.remove(m["id"])
                untold = [i for i in untold if i != m["id"]]
            except Exception:
                pass
    told_before = len(state.get(KEY_UNTOLD) or []) - len(untold)
    missed = []
    _broadcast(state, skip=[m["id"] for m in state.get("members", []) if m.get("id") not in sending],
               key=key, signing_key=previous, missed_ids=missed, must_take=True)
    # A member no longer listed is dropped: it is not one of the clusters any more.
    still = [i for i in untold if i in listed and (i in missed or i not in sending)]

    def fn(state, _key):
        if state.get(KEY_ID) != named or state.get(KEY_UNTOLD) == still:
            return None
        return dict(state, **{KEY_UNTOLD: [i for i in state.get(KEY_UNTOLD) or [] if i in still]}), None
    _change(fn)
    if not still:
        _store_key(key)             # the same key, without PREVIOUS
    told = told_before + len(untold) - len(still)
    return f"the clusters' key reached {told} more member(s)" if told else ""


def finish_key_change():
    """Finish a key change made here whose key was not stored: a new key,
    stored, then sent to the members the change was for, signed with the key
    they hold (the one stored). Only once the list has named the key not
    stored for KEY_RESUME_AFTER, and only on the list as it is when saved: a
    key change another copy stored, finished or made meanwhile is left as it
    is. A member not reached is kept in KEY_UNTOLD: after an unlink it is sent
    the key again on each later run (_tell_untold), after a leave it is shown.
    Attempts are counted in KEY_MADE, and the revision moves only once.
    Returns what was done, for the log, or "" when nothing was."""
    told = _tell_untold()
    state, key = _read()
    age = _unfinished_for(state, key)
    if age is None or age < KEY_RESUME_AFTER or not _resumable(state, key):
        return told
    named, fresh, done = state[KEY_ID], secrets.token_bytes(32), {}

    def fn(state, key):
        done.clear()
        found = _resumable(state, key)
        if state.get(KEY_ID) != named or _unfinished_for(state, key) is None or not found:
            return None
        made, rest = found
        current, target = int(state.get("revision") or 0), made.get("to")
        if not isinstance(target, int) or current > target:
            target = current + 1
        made = dict(made, tries=int(made.get("tries") or 0) + 1, to=target)
        done.update(held=key, made=made, rest=rest)
        return dict(state, revision=target, updated=time.time()), fresh, made
    saved, in_force = _change(fn)
    if not done or in_force != fresh:
        return told
    made, rest, missed = done["made"], done["rest"], []
    if made["change"] == "remove":
        _broadcast(saved, skip=[m["id"] for m in saved["members"] if m["id"] not in {r["id"] for r in rest}],
                   key=fresh, signing_key=done["held"], missed_ids=missed, must_take=True)
    else:
        group = {"self": saved["self"], "revision": int(made.get("revision") or 0), "updated": time.time(),
                 "members": rest}
        _broadcast(group, key=secrets.token_bytes(32), signing_key=done["held"], missed_ids=missed, must_take=True)
    if missed:
        # Recorded first, so a member not reached is shown even if keeping
        # the key it holds then fails.
        _change(lambda state, _key: (dict(state, **{KEY_UNTOLD: missed}), None)
                if state.get(KEY_ID) == _key_id(fresh) else None)
        if made["change"] == "remove":
            _store_key(fresh, previous=done["held"])
    _status.clear()
    return "an unfinished key change was finished" + (f"; {len(missed)} member(s) not reached yet" if missed else "")


def _mark(state, key):
    """The list's KEY_MADE when its MAC holds under key, else None."""
    made = state.get(KEY_MADE)
    if not isinstance(made, dict) or not key or not state.get(KEY_ID):
        return None
    return made if hmac.compare_digest(str(made.get("mac") or ""), _mark_mac(key, made, state[KEY_ID])) else None


def _key_notice(state, key):
    """What the Fleet page shows: a key change that cannot be finished here
    (the key the other members hold is not known here, or the cluster an
    unlink was for is listed again), one whose finish keeps failing, or
    members a finished one has not reached yet."""
    age = _unfinished_for(state, key)
    members = [m for m in state.get("members") or [] if isinstance(m, dict)]
    if age is not None:
        if age < KEY_RESUME_AFTER:
            return None
        found = _resumable(state, key)
        made = found[0] if found else _mark(state, key)
        again = next((m for m in members if made and made.get("change") == "remove"
                      and m.get("id") == made.get("removed")), None)
        if again:
            name = again.get("name") or again.get("id")
            return {"title": f"{name} is listed again after it was unlinked.",
                    "detail": f"Another cluster still listed {name}, so its unlink was not finished. "
                              f"Unlink {name} again."}
        me = state.get("self")
        moved = [m for m in members if made and made.get("change") == "remove" and not found
                 and m.get("id") != me and not _may_send(made, m)]
        if moved:
            names = ", ".join(m.get("name") or m.get("id") for m in moved)
            return {"title": "An unlink is not finished, because the linked clusters changed since.",
                    "detail": "Homestead sends the new key on its own only to the clusters the unlink was for, "
                              f"at the addresses they had then. {names} is not one of them now. "
                              f"Unlink {names} here, then link it again."}
        if not found:
            return {"title": "This cluster does not hold the same key as the other linked clusters.",
                    "detail": "A change of the clusters' key was not stored here, so the other clusters may not "
                              "accept this one. Unlink this cluster here, and on another cluster that lists it, "
                              "then link it again."}
        if int(found[0].get("tries") or 0) >= 1:
            return {"title": "A change of the clusters' key is not finished.",
                    "detail": "Homestead could not store the new key, and tries again every ten minutes. "
                              "If this notice stays, check that Homestead can save its settings in the cluster."}
        return None
    untold, made = state.get(KEY_UNTOLD) or [], state.get(KEY_MADE) or {}
    if made.get("change") == "leave":
        names = ", ".join(m.get("name") or m.get("id") for m in made.get("rest") or []
                          if isinstance(m, dict) and m.get("id") in untold)
        return {"title": "Some clusters still list this cluster as linked.",
                "detail": f"{names} did not hear that this cluster left. Unlink this cluster on each of them. "
                          "This notice stays until the clusters' key next changes here, such as when another "
                          "cluster links this one."} if names else None
    shown = [m for m in members if m.get("id") in untold]
    if not shown:
        return None
    names = ", ".join(m.get("name") or m.get("id") for m in shown)
    try:
        _, secret = _read_key()
    except Exception:
        secret = None           # not read: nothing is promised
    # Tried again only while the earlier key is kept, and only for a member
    # still at the address the unlink was for (_tell_untold).
    again = [m.get("name") or m.get("id") for m in shown if _may_send(made, m)] \
        if PREVIOUS in ((secret or {}).get("data") or {}) else []
    return {"title": "The clusters' new key did not reach every linked cluster.",
            "detail": f"Not received by {names}. "
                      + (f"Homestead tries again every ten minutes for {', '.join(again)}. " if again else "")
                      + "Unlink a cluster that stays on this list, then link it again."}


def set_address(url, only_if=None):
    """Where the other members reach this Homestead. only_if(record) is checked
    on this Homestead's record as stored when it is saved; when it says no,
    nothing is saved or told and the answer says "saved": False."""
    url = _clean_url(url)
    saved = []

    def fn(state, _key):
        _settled(state)
        saved.clear()
        if only_if is not None and not only_if(next((m for m in state.get("members", [])
                                                      if m.get("id") == state["self"]), None)):
            return None
        saved.append(1)
        rows = [dict(m, url=url) if m["id"] == state["self"] else m for m in state.get("members", [])]
        return {"self": state["self"], "revision": int(state.get("revision") or 0) + 1,
                "updated": time.time(), "members": rows}, None
    with _lock:
        _ensure()
        state, _ = _change(fn)
    if not saved:
        return {"ok": True, "missed": [], "saved": False}
    return {"ok": True, "missed": _broadcast(state)}


def _renamed(state, name):
    """This Homestead's record, when the other members still have another name for it."""
    mine = next((m for m in state.get("members", []) if m.get("id") == state.get("self")), None)
    if not mine or not name or mine.get("name") == name or len(state.get("members", [])) < 2:
        return None
    return mine


def refresh_name():
    """Carry a renamed site to the other members, so the switch says it."""
    name = str(_site() or "").strip()
    if not _renamed(_load()[0], name):
        return
    renamed = []

    def fn(state, _key):
        renamed.clear()
        if not _renamed(state, name):
            return None
        renamed.append(1)
        rows = [dict(m, name=name) if m["id"] == state["self"] else m for m in state["members"]]
        return {"self": state["self"], "revision": int(state.get("revision") or 0) + 1,
                "updated": time.time(), "members": rows}, None
    state, _ = _change(fn)
    if renamed:
        _broadcast(state)


# ------------------------------------------------------------------ relaying
def local_path(path):
    return path in LOCAL


def _connect(url, timeout=6):
    parsed = urllib.parse.urlparse(url)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    sock = socket.create_connection((parsed.hostname, port), timeout=timeout)
    if parsed.scheme == "https":
        sock = ssl.create_default_context().wrap_socket(sock, server_hostname=parsed.hostname)
    return sock, parsed


def _read_head(sock, data=b"", limit=65536):
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(8192)
        if not chunk:
            break
        data += chunk
        if len(data) > limit:
            raise Unreachable("the other Homestead sent an oversized answer")
    head, _, rest = data.partition(b"\r\n\r\n")
    return head, rest


def _answer_head(sock, websocket):
    """The head of the answer itself, and what was read after it. Interim ones
    before it are not passed on: only one head is written to the browser. An
    upgrade is an answer only to a request for one."""
    rest = b""
    for _ in range(INTERIM_MAX + 1):
        head, rest = _read_head(sock, rest)
        if not head:
            raise Unreachable("the other Homestead closed the connection")
        status = re.match(rb"HTTP/1\.[01] ([1-5][0-9][0-9])(?![^ \r\n])", head)
        if not status or status[1] == b"101" and not websocket:
            raise Unreachable("the other Homestead sent an answer that does not fit the request")
        if status[1] == b"101" or status[1] >= b"200":
            return head, rest
    raise Unreachable("the other Homestead sent too many interim answers")


def request_head(method, target, host, headers, body, signature, websocket=False, origin=""):
    """The request as the other member gets it: the person's own headers,
    less their cookies and anything about this one connection, plus the
    signature that says who they are. A console's Origin, already checked
    against this Homestead, is presented as the member's own, which it checks
    as it would for any console."""
    lines = [f"{method} {target} HTTP/1.1", f"Host: {host}"]
    for name, value in headers.items():
        low = name.lower()
        if low in HOP or low.startswith("cf-") or low.startswith("x-homestead-fleet") or low.startswith("x-forwarded"):
            continue
        if low == "origin" and origin:
            continue
        lines.append(f"{name}: {value}")
    if origin:
        lines.append(f"Origin: {origin}")
    lines += ["Upgrade: websocket", "Connection: Upgrade"] if websocket else ["Connection: close"]
    if body or method in ("POST", "PUT", "PATCH", "DELETE"):
        lines.append(f"Content-Length: {len(body)}")
    lines += [f"{name}: {value}" for name, value in signature.items()]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace")


def response_head(head, cookies=(), keep_version=True, tls=False):
    """The answer as the browser gets it: the other member's own cookies are
    not this origin's to set; this one's session refresh is. How a browser may
    use the answer is this Homestead's to say too, whatever release the member
    runs: its security headers are replaced (tls: the browser reached this one
    encrypted). A console's upgrade keeps the head it came with. The member's
    version is the page's only when the member serves the page (the cluster
    picked in the top bar); an action this page sends to one linked cluster -
    updating it, above all - must not make the page think it was updated."""
    # As a browser may read it: a line that starts with a space goes on from the one
    # before, and a line feed or a carriage return alone also ends a line.
    lines = re.split("\r\n|\n|\r", re.sub("(\r\n|\n|\r)[ \t]+", " ", head.decode("latin-1")))
    status = lines[0]
    upgrade = status.split(" ")[1:2] == ["101"]
    replaced = {"set-cookie"} | (set() if upgrade else {"connection"} | RESPONSE_HEADERS.REPLACED)
    if not keep_version:
        replaced.add("x-homestead-version")
    kept, picture = [], False
    for line in filter(None, lines[1:]):
        name, _, value = line.partition(":")
        name = name.strip().lower()
        picture = picture or name == "content-type" and value.split(";")[0].strip().lower() == "image/svg+xml"
        if name not in replaced:
            kept.append(line)
    if not upgrade:
        kept.append("Connection: close")
        if picture:     # opened on its own, an SVG is a document: nothing in it may run
            kept.append(f"Content-Security-Policy: {ICONS.SVG_POLICY}")
        kept += [f"{name}: {value}" for name, value in RESPONSE_HEADERS.security(tls)]
    kept += [f"Set-Cookie: {cookie}" for cookie in cookies]
    return ("\r\n".join([status] + kept) + "\r\n\r\n").encode("latin-1"), upgrade


def forward(handler, ref, body, user="", role="", cookies=(), tls=False):
    """Relay one request from the browser to a linked member, and its answer back.

    Raises Unreachable before anything is sent to the browser, so the caller
    can still answer with an error of its own.
    """
    AUDIT_LOG.note(to=ref)      # the audit line says where it went; the member writes its own
    target = member(ref)
    if not target:
        raise Unreachable("that cluster is no longer linked")
    websocket = (handler.headers.get("Upgrade") or "").lower() == "websocket"
    if websocket:
        # A console from another site is refused here, as it would be anywhere -
        # checked as a console on this cluster checks it: against the address the
        # browser used, which a proxy or tunnel in front gives as X-Forwarded-Host.
        origin = urllib.parse.urlparse(handler.headers.get("Origin") or "").netloc.lower()
        host = handler.headers.get("X-Forwarded-Host") or handler.headers.get("Host") or ""
        if not origin or origin != host.lower():
            raise PermissionError("console websocket origin rejected")
    try:
        sock, parsed = _connect(target["url"])
    except Exception as error:
        raise Unreachable(f"{target.get('name')} did not answer: {str(error)[:120]}") from error
    path = parsed.path.rstrip("/") + handler.path
    try:
        sock.sendall(request_head(handler.command, path, parsed.netloc, handler.headers, body,
                                  sign(handler.command, path, body, user, role), websocket,
                                  f"{parsed.scheme}://{parsed.netloc}" if websocket else "") + body)
        sock.settimeout(None if websocket else 900)
        head, rest = _answer_head(sock, websocket)
    except Unreachable:
        sock.close()
        raise
    except Exception as error:
        sock.close()
        raise Unreachable(f"{target.get('name')} did not answer: {str(error)[:120]}") from error
    # Named on the request itself (a header, or a console's hs_cluster), not
    # the top bar's choice: the page here is this Homestead's, not the member's.
    query = urllib.parse.parse_qs(urllib.parse.urlparse(handler.path).query)
    named = bool(handler.headers.get("X-Homestead-Cluster") or query.get("hs_cluster"))
    out, upgrade = response_head(head, cookies, keep_version=not named, tls=tls)
    handler.close_connection = True
    try:
        handler.wfile.write(out + rest)
        if upgrade:
            _pipe_both(handler, sock)
        else:
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                handler.wfile.write(chunk)
        handler.wfile.flush()
    except OSError:
        pass
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _pipe_both(handler, sock):
    """A console: bytes both ways until either end hangs up."""
    done = threading.Event()
    if hasattr(handler, "_console_authorizer"):
        handler.connection.settimeout(None)
        need = "admin" if urllib.parse.urlparse(handler.path).path == "/api/node/shell" else "operator"
        SESSIONS.watch(handler.user, handler._console_authorizer(need), done, handler.connection, sock)

    def browser_to_member():
        try:
            while not done.is_set():
                chunk = handler.rfile.read1(65536)
                if not chunk:
                    break
                sock.sendall(chunk)
        except OSError:
            pass
        finally:
            done.set()
            try:
                sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass
    thread = threading.Thread(target=browser_to_member, daemon=True)
    thread.start()
    try:
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            handler.wfile.write(chunk)
    except OSError:
        pass
    finally:
        done.set()


def unreachable_page(name, error):
    """What a browser sees when the cluster it switched to does not answer."""
    from html import escape
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(name)} is not answering · Homestead</title>
<style>body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b0b0d;color:#eee;font:15px/1.5 system-ui,sans-serif}}
main{{max-width:440px;padding:24px}}h1{{font-size:20px;margin:0 0 8px}}p{{color:#aaa}}a{{display:inline-block;margin-top:14px;padding:9px 16px;border-radius:10px;background:#fff;color:#000;text-decoration:none;font-weight:600}}</style></head>
<body><main><h1>{escape(name)} is not answering</h1><p>This Homestead could not reach it: {escape(str(error))}</p>
<a href="/api/fleet/home">Back to this cluster</a></main></body></html>"""


def _own_name(user):
    """The name to ask another member for: a person relayed here by their own,
    as the member that relayed them would; a local account's whole."""
    user = str(user or "")
    if not user.startswith("fleet:"):
        return user
    return user.split(":", 2)[2] if user.count(":") >= 2 else ""


# Each linked Homestead's last answer, per list and per person asking (#705). The
# view of all clusters answers at once with what has arrived; a Homestead that is
# slow fills in on a later refresh instead of holding up the rest, and is asked
# again only once its earlier question has come back.
ANSWER_BUDGET = 2          # seconds a gather waits for linked Homesteads
ANSWER_KEEP = 300          # a last answer older than this is no longer shown (out of reach only)
NOT_ANSWERING = 3          # misses in a row before a Homestead is said not to be answering
_answers = {}
_answers_lock = threading.Lock()


def forget_answers(member_id=None):
    """Drop the kept answers of one member, or of every member (unlinking)."""
    with _answers_lock:
        for key in [key for key in _answers if member_id in (None, key[1])]:
            del _answers[key]


def _said(error, m):
    """What went wrong, said once: without the member's name again or its address."""
    if isinstance(error, Unreachable):
        return "it did not answer"
    text = str(error)
    if text.startswith(f"{m['name']}: "):
        text = text[len(m["name"]) + 2:]
    return text[:200]


def _ask(entry, done, m, what, user, role):
    """Ask one member, keep its answer in entry, then set done: the Event of
    the gather that asked, never a fresher one a later gather swapped in."""
    try:
        result = call(m, "GET", f"/api/{what}", timeout=12, user=_own_name(user), role=role)
        if what == "flow" and (not isinstance(result, dict) or
                any(not isinstance(result.get(key), list) for key in ("workloads", "volumes", "nodes", "vips"))):
            raise ValueError("Architecture data is unavailable")
        if what != "flow" and not isinstance(result, list):
            raise ValueError("the answer is not a list")
        with _answers_lock:
            entry.update(result=result, at=time.time(), misses=0, error="")
    except ValueError as error:
        # A refusal (HTTP 4xx) or an answer that makes no sense: the rows
        # kept from before are not shown any more.
        with _answers_lock:
            entry.update(result=None, at=0, misses=entry["misses"] + 1, error=_said(error, m))
    except Exception as error:
        # Out of reach, timed out or failing (5xx): the last rows stay, with their age.
        with _answers_lock:
            entry.update(misses=entry["misses"] + 1, error=_said(error, m))
    finally:
        with _answers_lock:
            entry["pending"] = False
        done.set()


def gather(what, local, user, role):
    """Gather tagged resource lists or Architecture graphs from linked clusters.

    Each cluster is asked as the person asking, so it shows them what their
    role lets them see there. A cluster that has not answered within
    ANSWER_BUDGET is named rather than holding up the rest: its last answer, if
    recent, is shown with its age, and it fills in on a later refresh. local
    answers for this cluster.
    """
    view = summary()
    tags = {m["id"]: {"id": m["id"], "name": m["name"], "handle": m["handle"], "self": m["self"]}
            for m in view["members"]}
    deadline = time.monotonic() + ANSWER_BUDGET
    asked = []
    for m in view["members"]:
        if m["self"] or not m["reachable"]:
            continue
        with _answers_lock:
            entry = _answers.setdefault((what, m["id"], user, role),
                                        {"result": None, "at": 0, "misses": 0, "error": "",
                                         "pending": False, "done": threading.Event()})
            start = not entry["pending"]
            if start:
                entry["pending"], entry["done"] = True, threading.Event()
            done = entry["done"]
        if start:
            threading.Thread(target=_ask, args=(entry, done, m, what, user, role), daemon=True).start()
        asked.append((m, entry, done))
    results = {}
    # One never heard from while its first check runs is waiting, as the
    # cluster menu says "still checking" (#1083); one whose last check failed is not answering.
    missing = [{"id": m["id"], "name": m["name"], "error": "has not answered yet", "state": "waiting"}
               if m.get("checking") and m.get("answered") is False else
               {"id": m["id"], "name": m["name"], "error": m.get("error") or "not answering",
                "state": "not answering"}
               for m in view["members"] if not m["self"] and not m["reachable"]]
    try:
        results[view["self"]] = local()
    except Exception as error:
        # The local Volumes read raises when Longhorn could not be read
        # (#1002): this cluster is named, the others' rows are kept.
        if what not in ("flow", "volumes"):
            raise
        missing.append({"id": view["self"], "name": tags[view["self"]]["name"], "error": str(error)[:200],
                        "state": "error"})
    for m, entry, done in asked:
        done.wait(max(0.0, deadline - time.monotonic()))
        with _answers_lock:
            # Whether the question this gather asked has come back: a later
            # gather may already have asked again and set "pending" anew.
            pending, misses, error = not done.is_set(), entry["misses"], entry["error"]
            result, at = entry["result"], entry["at"]
        if not pending and not misses:
            results[m["id"]] = result
            continue
        note = {"id": m["id"], "name": m["name"],
                "state": "not answering" if misses >= NOT_ANSWERING else "waiting" if pending else "error",
                "error": error or "has not answered yet"}
        # Its age now, after the wait; never below 0 should the clock step back.
        age = max(0.0, time.time() - at)
        if result is not None and age <= ANSWER_KEEP:
            note["age_s"] = int(age)
            results[m["id"]] = result
            tags[m["id"]] = {**tags[m["id"]], "age_s": note["age_s"]}
        missing.append(note)
    rows = []
    for m in view["members"]:
        result = results.get(m["id"])
        entries = [result] if what == "flow" and result is not None else result or []
        for row in entries:
            if isinstance(row, dict):
                rows.append({**(row if m["self"] else _their_logos(row, m["id"], what)), "site": tags[m["id"]]})
    return ({"clusters": rows, "missing": missing} if what == "flow" else rows), missing


def _their_logos(row, member_id, what):
    """A linked cluster's rows name its logos as /api/icons/ paths of its own
    (#1211): each is asked of that cluster (hs_cluster, as a console names it),
    since this one's cache may not hold it. An older Homestead's picture inside
    the value is kept; any other value is no logo, since the page would load
    it. Copies: the kept answer is not changed."""
    def named(item):
        if not isinstance(item, dict) or not item.get("icon") or ICONS.is_picture_data(item["icon"]):
            return item
        icon = item["icon"]
        if ICONS.is_reference(icon):
            return {**item, "icon": f"{icon}?hs_cluster={urllib.parse.quote(member_id, safe='')}"}
        return {**item, "icon": ""}
    if what == "flow":
        return {**row, "workloads": [named(w) for w in row.get("workloads") or []]} if "workloads" in row else row
    return named(row)


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("GET", "/api/fleet/hello"): ("viewer", lambda request: hello()),
}
