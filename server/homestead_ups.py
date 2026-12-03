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
import math
import re
import time

import homestead_outage as OUTAGE

DEFAULT_PORT = 3493
READ_SECONDS = 5.0              # the whole read: connect and every receive
MAX_ANSWER = 64 * 1024          # a real LIST VAR answer is a few KiB
# A NUT UPS name; nothing that could end the request line and start another.
UPS_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


class NutError(ValueError):
    """upsd answered ERR, or something the protocol does not allow."""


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


def _where(host, port):
    """host:port, with an IPv6 address in brackets so its port stands apart."""
    return f"[{host}]:{port}" if ":" in str(host) else f"{host}:{port}"
