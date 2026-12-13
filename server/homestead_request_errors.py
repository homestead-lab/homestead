"""A request that fails unexpectedly (#1733): logged once, answered with a
reference the person can quote.

server.py's three catch-all arms (do_GET, do_POST, do_DELETE) call
unexpected(). It prints one line to Homestead's log - a short reference, the
method, the path without its query, the error's type - and the traceback, with
an address's login and secret parameters masked (homestead_value_masks). The
person sees the same reference:
- an error Homestead raises on purpose (a RuntimeError, or an error class a
  Homestead module defines) keeps its words, which say what to do;
- a network fault on the way to the cluster API, a host or a pod (a timeout, a
  refused or reset connection, a name that does not resolve) says what could
  not be reached: "Homestead could not reach the cluster API in time";
- any other error (KeyError, TypeError, AttributeError ...) is a fault in
  Homestead, and its text means nothing to a person: "Something went wrong".

A route reads a body field it needs as request.body["name"]; a request that
lacks it is the request's fault, not Homestead's. homestead_routes.call hands
the route a Body, whose missing field raises Missing: a ValueError, so 400
"name is required".
"""
import errno
import secrets
import socket
import traceback
import urllib.error
import urllib.parse

import homestead_value_masks as VALUE_MASKS

GENERIC = "Something went wrong (ref {ref}). The details are in Homestead's log."


class Missing(ValueError):
    """A field the request body has to carry, and does not."""

    def __init__(self, field):
        super().__init__(f"{field} is required")
        self.field = field


class Body(dict):
    """A request's JSON object; a field it lacks raises Missing, not KeyError."""

    def __missing__(self, field):
        raise Missing(field)


def body(value):
    """value as a Body when it is a JSON object, else as it was."""
    return Body(value) if type(value) is dict else value


# What the innermost frame's module reaches, for a network fault's message.
REACHES = {"homestead_kube": "the cluster API", "homestead_kube_metrics": "the cluster API",
           "homestead_hostrun": "a host", "homestead_host_access": "a host", "homestead_kubelet_stats": "a host",
           "homestead_pod_exec": "a pod", "homestead_source_ssh": "the import source"}
NETWORK_ERRNOS = {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ETIMEDOUT, errno.ECONNREFUSED,
                  errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE}


def _network(error):
    """Whether error is a network fault (not a file error, which is also an OSError)."""
    if isinstance(error, urllib.error.URLError) and not isinstance(error, urllib.error.HTTPError):
        return True
    return isinstance(error, (TimeoutError, ConnectionError, socket.gaierror, socket.herror)) or (
        isinstance(error, OSError) and error.errno in NETWORK_ERRNOS)


def _timed_out(error):
    reason = getattr(error, "reason", None)
    return isinstance(error, TimeoutError) or isinstance(reason, TimeoutError) or getattr(error, "errno", None) == errno.ETIMEDOUT


def _reached(error):
    """What error failed to reach, from the innermost frame in a module that reaches something."""
    for frame in reversed(traceback.extract_tb(error.__traceback__)):
        module = frame.filename.rsplit("/", 1)[-1].removesuffix(".py")
        if module in REACHES:
            return REACHES[module]
    return "a service it needed"


def _own(error):
    """Whether error is one Homestead raises on purpose, with words for a person."""
    if getattr(error, "whole", None):
        return True
    if isinstance(error, RuntimeError):
        return bool(str(error))
    module = type(error).__module__ or ""
    # server.py runs as __main__; under tests it is imported as server.
    return (module.startswith("homestead_") or module in ("server", "__main__")) and bool(str(error))


def text(error, ref):
    """What the person is shown for error, under reference ref. Homestead's own
    errors come first: ExecTimeout is a TimeoutError, but its words say what
    happened on the host, which "could not reach" would hide."""
    if _own(error):
        words = VALUE_MASKS.strip_url_secrets(str(getattr(error, "whole", None) or error))
        return f"{words} (ref {ref})"
    if _network(error):
        return f"Homestead could not reach {_reached(error)}{' in time' if _timed_out(error) else ''} (ref {ref})"
    return GENERIC.format(ref=ref)


CLIENT_GONE = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


def _client_gone(error):
    """Whether error is the person's own connection closing while Homestead
    wrote its answer: the innermost frame is the server's socket writer."""
    if not isinstance(error, CLIENT_GONE):
        return False
    frames = traceback.extract_tb(error.__traceback__)
    if not frames:
        return False
    last = frames[-1]
    return last.filename.endswith(("socketserver.py", "socket.py")) and last.name in ("write", "sendall", "flush")


def log(method, path, error, ref, trace):
    """The log lines for error: one line to find it by, then the traceback."""
    path = urllib.parse.urlparse(path or "").path
    lines = f"error ref={ref} {method} {path} {type(error).__name__}\n{trace.rstrip()}"
    return VALUE_MASKS.strip_url_secrets(lines)


def unexpected(handler, error):
    """Log error, raised while handler answered its request, and answer 500.
    Called inside the except arm, so the traceback is error's. A client that
    went away while it was answered is not an error: no log line, no answer."""
    if _client_gone(error):
        handler.close_connection = True
        return None
    ref = secrets.token_hex(3)
    print(log(getattr(handler, "command", "") or "", getattr(handler, "path", "") or "", error, ref, traceback.format_exc()), flush=True)
    return handler._send(500, {"error": text(error, ref), "ref": ref})
