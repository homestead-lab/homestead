"""The UPS: one UPS read from a NUT server (upsd, TCP 3493), shown on the
Cluster page, with an alert when it runs on battery and a warning when it
cannot be read.

Homestead only reads. Each read is one short conversation: LIST VAR <ups>,
the answer up to its END line, then LOGOUT. It never signs in and never sends
the UPS a command, so it needs no NUT username or password: upsd answers
LIST VAR without a sign-in, and only commands that change the UPS (or tell
its clients to shut down) need one. Nothing here can start a shutdown.

A reading with neither OB (on battery) nor OL (on mains) in ups.status, an
ERR answer, silence, a timeout or an answer cut off is never "on battery" and
never "on mains": it is a failed read.
"""
import json
import math
import re
import socket
import threading
import time
import urllib.error

import homestead_kube as KUBE
import homestead_names as NAMES
import homestead_outage as OUTAGE
import homestead_routes as ROUTER
import homestead_self as SELF

DEFAULT_PORT = 3493
READ_SECONDS = 5.0              # the whole read: connect and every receive
MAX_ANSWER = 64 * 1024          # a real LIST VAR answer is a few KiB
# A NUT UPS name; nothing that could end the request line and start another.
UPS_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


class NutError(ValueError):
    """upsd answered ERR, or something the protocol does not allow."""


class Unreadable(ValueError):
    """The stored UPS record is there but is not settings: not JSON, not an
    object, or values a read could not use. Not raised for a read of the
    record that failed (the API server's answer cut off or garbled)."""


class SettingsError(ValueError):
    """Settings this module refuses, in its own words."""


class AddressRefused(OUTAGE.Refused):
    """An address the guard refuses (checked_addresses), in its own words."""


class NotDone(RuntimeError):
    """A step failed for a cause outside this module, said in fixed words (_said)."""


# ---- what an error may say -----------------------------------------------------
# GET /api/ups, the leader's share, the alerts and their pushes and Homestead's
# health reach every role, and the log reaches whoever reads it. An
# exception's text can carry object names, paths and API answers, so it goes
# into none of them: only the module's own sentences (these classes, which
# only this module raises with words it wrote) and, for anything else, a fixed
# sentence by error class with the type and an HTTP error's status code.
OWN = (NutError, Unreadable, SettingsError, AddressRefused, NotDone)
CLASS_WORDS = (
    (urllib.error.HTTPError, "The cluster's API server answered with an error"),
    (socket.gaierror, "The name could not be looked up"),
    (TimeoutError, "The connection timed out"),
    (ConnectionRefusedError, "The connection was refused"),
    (ConnectionError, "The connection broke off"),
    (OSError, "The connection failed"),
    (ValueError, "An answer could not be read"),
)
UNEXPECTED = "An unexpected error stopped it"


def _kind(error):
    """The error's type, and the status code of an HTTP error: never its text."""
    code = getattr(error, "code", None)
    return type(error).__name__ + (f" {code}" if isinstance(code, int) and not isinstance(code, bool) else "")


def _said(error, lead):
    """The one place an error becomes words people read. One of the module's
    own errors is its sentence; anything else is lead (a whole sentence on
    what failed), a fixed sentence by error class, and _kind()."""
    if isinstance(error, OWN):
        return str(error)[:200]
    words = next((text for cls, text in CLASS_WORDS if isinstance(error, cls)), UNEXPECTED)
    return f"{lead} {words} ({_kind(error)})."


_wake = threading.Event()       # a save wakes the loop for a reading now


# ---- the protocol: the read-only subset --------------------------------------
# LIST VAR <ups> answers
#   BEGIN LIST VAR <ups>
#   VAR <ups> <name> "<value>"
#   END LIST VAR <ups>
# or ERR <code> on one line.
ERR_WORDS = {
    "ACCESS-DENIED": "The NUT server refused the read. Allow this cluster's address in its upsd configuration.",
    "DATA-STALE": "The NUT server has no fresh data from the UPS.",
    "DRIVER-NOT-CONNECTED": "The NUT server's UPS driver is not running.",
}
NOT_NUT = "The NUT server's answer was not in the NUT protocol."
# Any other ERR: its code is named only when it looks like one (capital
# letters and dashes); the rest of the line is the server's and is not shown.
ERR_CODE = re.compile(r"[A-Z]{1,20}(?:-[A-Z]{1,20}){0,3}")
ERR_UNKNOWN = "The NUT server answered with an error Homestead does not know"


def _unquote(text):
    if len(text) < 2 or text[0] != '"' or text[-1] != '"':
        raise NutError(NOT_NUT)
    out, escaped = [], False
    for ch in text[1:-1]:
        if escaped:
            out.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        else:
            out.append(ch)
    return "".join(out)


def _err(ups, line):
    if line.startswith("ERR "):
        code = (line[4:].split() or [""])[0]
        if code == "UNKNOWN-UPS":     # ups is checked: UPS_NAME, before anything is sent
            raise NutError(f"The NUT server has no UPS named {ups}.")
        if code in ERR_WORDS:
            raise NutError(ERR_WORDS[code])
        if len(code) <= 40 and ERR_CODE.fullmatch(code):
            raise NutError(f"{ERR_UNKNOWN} (ERR {code}).")
        raise NutError(f"{ERR_UNKNOWN}.")


def parse_list_var(ups, lines):
    """LIST VAR's answer -> {name: value}. Anything but a whole answer for
    this UPS raises."""
    lines = [line.rstrip("\r\n") for line in lines if line.strip()]
    if lines:
        _err(ups, lines[0])
    if not lines or lines[0] != f"BEGIN LIST VAR {ups}" or lines[-1] != f"END LIST VAR {ups}":
        raise NutError(NOT_NUT)
    out, head = {}, f"VAR {ups} "
    for line in lines[1:-1]:
        if not line.startswith(head):
            raise NutError(NOT_NUT)
        name, _, value = line[len(head):].partition(" ")
        out[name] = _unquote(value)
    return out


MAX_RUNTIME = 7 * 24 * 3600     # a week: more is not a reading worth showing


def _number(value, low, high, over=0):
    """A finite number in [low, high]; up to `over` above high reads as high
    (a full battery reported as 101%). Anything else is None, shown as not
    reported: nan and inf read as floats, and an edge in place of a value
    out of range would be a false figure (a runtime of -60 is not "under a
    minute")."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number < low or number > high + over:
        return None
    return float(min(number, high))


# NUT's own status words, kept first when a broken upsd sends many more.
KNOWN_FLAGS = ("OB", "OL", "LB", "HB", "RB", "FSD", "CHRG", "DISCHRG", "BYPASS", "CAL", "OFF", "OVER",
               "TRIM", "BOOST", "ALARM", "WAIT")
MAX_FLAGS, MAX_FLAG = 16, 16


def _capped(flags):
    """At most MAX_FLAGS status words of at most MAX_FLAG characters: STATUS,
    the leader's share and GET /api/ups never carry a flood. NUT's words
    come first, so OB, OL and LB are never the ones dropped."""
    known = [flag for flag in KNOWN_FLAGS if flag in flags]
    other = sorted(flag[:MAX_FLAG] for flag in flags if flag not in KNOWN_FLAGS)
    return sorted(set((known + other)[:MAX_FLAGS]))


def reading(variables):
    """The few values shown, from LIST VAR. power: "battery" when ups.status
    has OB (it wins over OL), "mains" when it has OL, else None (no power
    state: OFF, BYPASS or ALARM alone, or "WAIT", which upsd serves while its
    driver has given no status, or ""; upsd 2.8.5 never leaves ups.status
    out, but a reading without it is no power state too)."""
    flags = set(str(variables.get("ups.status") or "").split())
    power = "battery" if "OB" in flags else "mains" if "OL" in flags else None
    return {"power": power, "flags": _capped(flags),
            "charge": _number(variables.get("battery.charge"), 0, 100, over=5),
            "runtime": _number(variables.get("battery.runtime"), 0, MAX_RUNTIME),
            "load": _number(variables.get("ups.load"), 0, 200),     # an overload (OVER) is over 100
            "model": str(variables.get("device.model") or variables.get("ups.model") or "")[:80],
            "driver": _driver(variables.get("driver.name"))}


DRIVER = re.compile(r"[A-Za-z0-9_.-]{1,40}")


def _driver(value):
    """driver.name when it looks like a NUT driver's name, else "": the card
    names it, so a test driver (dummy-ups) is not taken for a real UPS."""
    value = str(value or "")
    return value if DRIVER.fullmatch(value) else ""


def list_vars(addresses, port, ups, *, timeout=READ_SECONDS, limit=MAX_ANSWER):
    """Every variable of one UPS, in one short conversation with upsd at the
    first of addresses (checked already: checked_addresses) that answers.
    timeout covers the connect and every receive together; an answer over
    limit bytes is refused. NutError for the protocol, OSError for the
    connection."""
    if not isinstance(ups, str) or not UPS_NAME.fullmatch(ups):
        raise NutError("The UPS name is letters, numbers, dots, dashes and underscores, like ups.")
    deadline = time.monotonic() + timeout
    sock = OUTAGE._connect(list(addresses), int(port), timeout)
    try:
        peer = sock.getpeername()[0]
        sock.sendall(f"LIST VAR {ups}\n".encode("ascii"))
        data, lines, end, received = b"", [], f"END LIST VAR {ups}", 0
        while True:
            while b"\n" in data:
                line, data = data.split(b"\n", 1)
                text = line.decode("utf-8", "replace").rstrip("\r")
                if not lines:
                    _err(ups, text)
                lines.append(text)
                if text == end:
                    return parse_list_var(ups, lines)
            left = deadline - time.monotonic()
            if left <= 0:
                raise NutError(f"{_where(peer, port)} did not finish its answer within {timeout:g} seconds.")
            sock.settimeout(left)
            try:
                chunk = sock.recv(4096)
            except TimeoutError:
                raise NutError(f"{_where(peer, port)} did not finish its answer within {timeout:g} seconds.") from None
            if not chunk:
                raise NutError("The NUT server closed the connection before its answer ended.")
            received += len(chunk)
            if received > limit:
                raise NutError("The NUT server's answer is over 64 KiB, so it was not read.")
            data += chunk
    finally:
        try:
            sock.settimeout(0.2)
            sock.sendall(b"LOGOUT\n")
        except OSError:
            pass
        sock.close()


# ---- settings: one ConfigMap of its own, as MQTT keeps ----------------------
DEFAULTS = {"host": "", "port": DEFAULT_PORT, "ups": "ups"}
HOST = re.compile(r"[A-Za-z0-9.\-:]{1,253}")
UNREADABLE = "The UPS settings could not be read (ups.json is not a JSON object)."


def _store():
    return f"/api/v1/namespaces/{SELF.NS}/configmaps/{NAMES.object_name('ups')}"


def clean(cfg):
    """The connection settings, checked; ValueError names the field."""
    cfg = cfg if isinstance(cfg, dict) else {}
    host = str(cfg.get("host") or "").strip()
    if host.startswith("[") and host.endswith("]"):     # an IPv6 address as written in a URL
        host = host[1:-1]
    if host and not HOST.fullmatch(host):
        raise SettingsError("The NUT server is a host name or IP address, like 192.0.2.10.")
    port = cfg.get("port")
    try:
        port = DEFAULT_PORT if port is None or port == "" else int(port)
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        raise SettingsError("The port is between 1 and 65535.")
    name = cfg.get("ups")
    name = DEFAULTS["ups"] if name is None else str(name).strip()
    if not UPS_NAME.fullmatch(name):
        raise SettingsError("The UPS name is letters, numbers, dots, dashes and underscores, like ups.")
    return {"host": host, "port": port, "ups": name}


def _where(host, port):
    """host:port, with an IPv6 address in brackets so its port stands apart."""
    return f"[{host}]:{port}" if ":" in str(host) else f"{host}:{port}"


def checked_addresses(host, port):
    """Every address host resolves to, each checked: none may be this host,
    link-local, multicast, reserved or a cloud metadata address (the outage
    webhook's guard). LAN and public addresses are fine. Called on save and
    again on every read, and a read connects only to what it returns."""
    try:
        found = OUTAGE._resolve(host, port)
    except (OSError, UnicodeError):
        found = []
    if not found:
        raise NutError(f"{host} could not be found. Enter the NUT server's IP address.")
    if any(OUTAGE._kind(ip) == "never" for ip in found):
        raise AddressRefused(f"{host} is this host, a link-local or a cloud metadata address. "
                             "Homestead never reads a UPS there.")
    return list(found)


def _stored(raw):
    """The stored JSON object, {} when there is none; Unreadable otherwise."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise Unreadable(UNREADABLE)
    return raw


def _record(cm):
    """The settings in a ConfigMap as read; Unreadable when they are not."""
    text = ((cm or {}).get("data") or {}).get("ups.json")
    try:
        stored = _stored(json.loads(text) if text is not None else None)
    except Unreadable:
        raise
    except ValueError:
        raise Unreadable(UNREADABLE) from None
    try:
        return clean({**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}})
    except ValueError as error:
        said = _said(error, "A value is not one a read can use.")     # clean()'s own words
        raise Unreadable(f"The UPS settings could not be read. {said}") from None


def load():
    """The connection settings as stored, defaults filled in and checked as
    a save checks them. A missing ConfigMap is no UPS. Unreadable for a
    record that is not settings; a failed read raises as it failed."""
    return _record(KUBE.get_optional(_store()))


def save(body):
    """Save the connection settings. Keys the store holds that are not these
    are kept as they are. An empty host removes the UPS. A failure is said
    in the module's own words, or in fixed words by its class (_said)."""
    cfg = clean(body)
    try:
        if cfg["host"]:
            checked_addresses(cfg["host"], cfg["port"])
        _write(cfg)
    except (NutError, Unreadable, SettingsError):
        raise
    except Exception as error:
        refused = isinstance(error, (ValueError, AddressRefused))
        raise (SettingsError if refused else NotDone)(_said(error, SAVE_FAILED)) from None
    if not cfg["host"]:
        _withdraw_alerts()
    _wake.set()
    return {"ok": True, "config": public()}


SAVE_FAILED = "The UPS settings could not be saved."


def _write(cfg):
    """Write the settings, keeping the store's other keys."""
    def change(current):
        try:
            return {**_stored(current), **cfg}
        except Unreadable:
            raise Unreadable(UNREADABLE + " Nothing was changed.") from None
    try:
        KUBE.update_json(_store(), "ups.json", change, indent=1)
    except ValueError:
        # Remove UPS writes over a record that is not settings, so the page
        # can repair what it cannot read. Only when a read now shows the
        # record itself is broken: never on an answer that came back garbled.
        if cfg["host"] or not _record_broken():
            raise

        def overwrite(_):
            # Run again on every attempt (a 409 re-reads): a valid save made
            # meanwhile is never written over.
            if not _record_broken():
                raise SettingsError("The UPS settings changed meanwhile. Nothing was changed.")
            return dict(cfg)
        KUBE.update_json(_store(), "ups.json", overwrite, replace=True, indent=1)


def _record_broken():
    try:
        _record(KUBE.get_optional(_store()))
    except Unreadable:
        return True
    return False


def _withdraw_alerts():
    """Remove UPS: its alerts end as removed, not as "back on mains". The
    leader's last status, read before this, is then not taken as news
    (each fact carries its round's time as "collected")."""
    import homestead_alerts as ALERTS
    for key in ("ups:on-battery", "ups:not-reachable"):
        ALERTS.withdraw(key, "The UPS was removed", "Homestead no longer reads a UPS, so its UPS alerts end.")


def read_ups(cfg):
    """One reading of the UPS these settings name. The address is checked
    again first: a name may resolve somewhere else since it was saved."""
    addresses = checked_addresses(cfg["host"], cfg["port"])
    return reading(list_vars(addresses, cfg["port"], cfg["ups"]))


TEST_LIMIT, TEST_WINDOW = 5, 60   # Test connection: at most this many a minute, as the webhook tests
_tests = []
_tests_lock = threading.Lock()


def _allow_test(now=None):
    """At most TEST_LIMIT tests a minute from this copy of Homestead: an
    admin's Test connection is not a port scanner."""
    now = now or time.time()
    with _tests_lock:
        _tests[:] = [t for t in _tests if now - t < TEST_WINDOW]
        if len(_tests) >= TEST_LIMIT:
            return False
        _tests.append(now)
        return True


POWER_WORDS = {"mains": "is on mains power", "battery": "is on battery", None: "reports no power state"}


def test(body):
    """Test connection: one read with these settings, said in words."""
    cfg = clean(body)
    if not cfg["host"]:
        raise ValueError("Enter the NUT server's address first.")
    if not _allow_test():
        return ROUTER.Reply(429, {"error": f"At most {TEST_LIMIT} tests a minute. Wait a little and test again."})
    where = _where(cfg["host"], cfg["port"])
    try:
        got = read_ups(cfg)
    except NutError:
        raise
    except Exception as error:      # the guard's own words, or fixed words by class
        raise SettingsError(_said(error, f"{where} could not be reached.")) from None
    charge = f", at {got['charge']:.0f}% charge" if got["power"] and got["charge"] is not None else ""
    return {"ok": True, "detail": f"{where} answered. The UPS {POWER_WORDS[got['power']]}{charge}."}


def public():
    """What the page shows: the settings, and whether a UPS is set up."""
    try:
        cfg = load()
    except Unreadable as error:
        said = _said(error, UNREADABLE)
        return {**DEFAULTS, "configured": True, "status": {"state": "unread", "error": said}}
    except Exception as error:      # the API server did not answer, or garbled it
        raise NotDone(_said(error, SETTINGS_UNREAD)) from None
    return {**cfg, "configured": bool(cfg["host"])}


SETTINGS_UNREAD = "The UPS settings could not be read."


# Its routes and who may use them (homestead_routes.py). Viewers see the NUT
# server's address, as they see the MQTT broker's.
ROUTES = {
    ("GET", "/api/ups"): ("viewer", lambda request: public()),
    ("POST", "/api/ups"): ("admin", lambda request: save(request.body)),
    ("POST", "/api/ups/test"): ("admin", lambda request: test(request.body)),
}
