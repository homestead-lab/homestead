"""Bounded HTTP connections and deadlines, including slow trickle clients.

MAX_CONNECTIONS ordinary requests may be handled at once, and a server keeps
at most four times as many connections open. An idle keep-alive connection
holds no request slot. Upgraded consoles move to a smaller, separately bounded
pool, so they cannot consume the ordinary request slots. When a limit is
reached the client gets 503 with Retry-After, not a closed socket, and when
most open connections are in use idle ones leave after BUSY_IDLE_SECONDS.
A GET of /healthz or /readyz that finds every ordinary slot busy takes one of
PROBE_SLOTS kept for it, so liveness does not fail on a server that is only
waiting."""
import heapq
import selectors
import socket
import re
import threading
import time
import urllib.parse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

IDLE_SECONDS = 15
BUSY_IDLE_SECONDS = 2
BUSY_SHARE = 0.75       # share of max_open in use from which idle connections are let go sooner
HEADER_SECONDS = 15
BODY_SECONDS = 30
MAX_CONNECTIONS = 64
# Kept for the kubelet's probes when every ordinary slot is busy (#1733): a
# Homestead waiting on a slow API is not dead, and a restart would cut its work.
PROBE_SLOTS = 4
PROBE_PATHS = ("/healthz", "/readyz")
MAX_CONSOLES = 16
MAX_CONSOLES_PER_USER = 4
MAX_CONSOLES_PER_TARGET = 2
REFUSED = (b"HTTP/1.1 503 Service Unavailable\r\nRetry-After: 1\r\nContent-Length: 0\r\n"
           b"Connection: close\r\n\r\n")


def fleet_console_target(target, path, url):
    """Keep each forwarded console's quota scoped to its requested resource."""
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    fields = {"/api/console": ("ns", "pod", "container"),
              "/api/node/shell": ("node",), "/api/vm/console": ("ns", "vm")}.get(path, ())
    identity = tuple((name, (query.get(name) or [""])[0]) for name in fields)
    return ("fleet", target, path, identity)


def reserve_fleet_console(handler, target, path):
    """Reserve a console slot before forwarding an upgraded connection."""
    if (handler.headers.get("Upgrade") or "").lower() != "websocket":
        return True
    return handler._take_console(handler.user, fleet_console_target(target, path, handler.path))


class _Deadlines:
    """Every request's deadline on one timer thread (#985): a threading.Timer
    per header and body read started an OS thread for each request."""
    def __init__(self):
        self._cv = threading.Condition()
        self._heap = []
        self._seq = 0
        self._thread = None

    def add(self, connection, seconds):
        entry = [time.monotonic() + seconds, 0, connection, True]
        with self._cv:
            self._seq += 1
            entry[1] = self._seq
            heapq.heappush(self._heap, entry)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="http-deadlines", daemon=True)
                self._thread.start()
            elif self._heap[0] is entry:
                self._cv.notify()
        return entry

    def cancel(self, entry):
        with self._cv:
            entry[3] = False
            entry[2] = None             # do not keep the socket until its time comes

    def _run(self):
        while True:
            with self._cv:
                while self._heap and not self._heap[0][3]:
                    heapq.heappop(self._heap)
                if not self._heap:
                    self._cv.wait()
                    continue
                wait = self._heap[0][0] - time.monotonic()
                if wait > 0:
                    self._cv.wait(wait)
                    continue
                entry = heapq.heappop(self._heap)
                connection, entry[3] = entry[2], False
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


_DEADLINES = _Deadlines()


@contextmanager
def deadline(connection, seconds):
    entry = _DEADLINES.add(connection, seconds)
    try:
        yield
    finally:
        _DEADLINES.cancel(entry)


def closes_after(handler, code):
    """Whether an answer with this status ends the connection. Errors close
    it, so a body the request still had cannot be read as the next request;
    an expected 404 or 409 to a request that sent no body keeps it, so a
    missing icon does not cost the browser a new connection and handshake (#985)."""
    if code < 400:
        return False
    headers = getattr(handler, "headers", None) or {}
    sent_body = headers.get("Transfer-Encoding") or (headers.get("Content-Length") or "0").strip() not in ("", "0")
    return code not in (404, 409) or bool(sent_body)


class BoundedHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, *args, max_connections=MAX_CONNECTIONS, max_open=None,
                 max_consoles=MAX_CONSOLES, max_consoles_per_user=MAX_CONSOLES_PER_USER,
                 max_consoles_per_target=MAX_CONSOLES_PER_TARGET, **kwargs):
        self._slots = threading.BoundedSemaphore(max_connections)
        self._probe_slots = threading.BoundedSemaphore(PROBE_SLOTS)
        self.probes_active = 0  # probes answered from PROBE_SLOTS
        # Set while the copy stops (homestead_shutdown): no new request is
        # taken, and the ones in flight finish.
        self.closing = False
        self.max_open = max_open or 4 * max_connections
        self._count = threading.Lock()
        self.open = 0       # connections open, idle or not
        self.active = 0     # requests being handled
        # Console sockets count toward max_open too. Keep enough open capacity
        # for every ordinary request slot even when a caller supplies tighter limits.
        self.max_consoles = min(max_consoles, max(0, self.max_open - max_connections))
        self.max_consoles_per_user = max_consoles_per_user
        self.max_consoles_per_target = max_consoles_per_target
        self._console_count = threading.Lock()
        self.console_active = 0
        self._consoles_by_user = {}
        self._consoles_by_target = {}
        # Readable while the server is busy, so idle waits wake once when it
        # becomes busy instead of polling for it.
        self.pressure, self._pressure_w = socket.socketpair()
        self.pressure.setblocking(False)
        self._busy = False
        super().__init__(*args, **kwargs)

    def server_close(self):
        super().server_close()
        for end in (self.pressure, self._pressure_w):
            try:
                end.close()
            except OSError:
                pass

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(IDLE_SECONDS)
        return connection, address

    def idle_timeout(self):
        """How long an idle keep-alive connection may wait for its next request."""
        return BUSY_IDLE_SECONDS if self.open >= BUSY_SHARE * self.max_open else IDLE_SECONDS

    def _counted(self, change):
        """Change the open count and keep the pressure signal in step (holds _count)."""
        self.open += change
        busy = self.open >= BUSY_SHARE * self.max_open
        if busy == self._busy:
            return
        self._busy = busy
        try:
            if busy:
                self._pressure_w.send(b"!")
            else:
                self.pressure.recv(16)
        except OSError:
            pass

    def take_slot(self):
        if self.closing or not self._slots.acquire(blocking=False):
            return False
        with self._count:
            self.active += 1
        return True

    def give_slot(self):
        with self._count:
            self.active -= 1
        self._slots.release()

    def take_probe_slot(self):
        """One of PROBE_SLOTS, for a probe that found every ordinary slot busy."""
        if not self._probe_slots.acquire(blocking=False):
            return False
        with self._count:
            self.probes_active += 1
        return True

    def give_probe_slot(self):
        with self._count:
            self.probes_active -= 1
        self._probe_slots.release()

    def take_console(self, user, target):
        """Move one validated upgrade into quotas separate from HTTP requests."""
        with self._console_count:
            if (self.console_active >= self.max_consoles or
                    self._consoles_by_user.get(user, 0) >= self.max_consoles_per_user or
                    self._consoles_by_target.get(target, 0) >= self.max_consoles_per_target):
                return False
            self.console_active += 1
            for counts, key in ((self._consoles_by_user, user), (self._consoles_by_target, target)):
                counts[key] = counts.get(key, 0) + 1
        return True

    def give_console(self, user, target):
        with self._console_count:
            self.console_active -= 1
            for counts, key in ((self._consoles_by_user, user), (self._consoles_by_target, target)):
                left = counts[key] - 1
                if left:
                    counts[key] = left
                else:
                    counts.pop(key)

    def _refuse(self, request):
        try:
            request.settimeout(0.5)
            _sent(503)    # before it is sent, as every other answer is (send_response)
            request.sendall(REFUSED)
        except OSError:
            pass
        self.shutdown_request(request)

    def process_request(self, request, client_address):
        with self._count:
            full = self.open >= self.max_open or self.closing
            if not full:
                self._counted(+1)
        if full:
            self._refuse(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            with self._count:
                self._counted(-1)
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._count:
                self._counted(-1)


# Called at the start of every request, on its thread: what another module keeps
# per request on the thread (homestead_routes' notes) is cleared, so nothing from
# one request on a kept-alive connection is read as the next one's.
REQUEST_STARTED = []
# Called with the status of every answer as it is sent (homestead_metrics counts
# them). A list, not an import: the node probe ships this file on its own.
RESPONSE_SENT = []


def _sent(code):
    for hook in RESPONSE_SENT:
        try:
            hook(code)
        except Exception:
            pass    # a hook never changes what is answered


class LimitedHandler(BaseHTTPRequestHandler):
    """For standalone helpers: header deadline plus strict small body framing.

    after_request, when set, is called once per request whose request line
    arrived, after its answer is sent and its slot given back, with _status
    (the status sent, None if its headers never came) and _started set; what
    it raises is ignored. It must return at once: a connection refused at the
    cap, a request line too long or never sent reaches no hook. Everything known
    about a request is cleared before the next one on a kept-alive connection,
    so nothing from one request is read as the next one's."""
    timeout = IDLE_SECONDS
    max_body = 4096
    _slot = False
    _probe_slot = False
    _served = False
    after_request = None
    _status = _started = None
    _console = None
    PER_REQUEST = ("user", "role", "_access", "_status", "_started", "_raw", "_fleet_from", "api_key",
                   "headers", "path", "_console")

    def _next_request_arrives(self):
        """Wait, holding no request slot, for the client's next request on a
        kept-alive connection. One wait for the whole allowance; it wakes early
        only if the server becomes busy, and then shortens to the busy
        allowance. A selector (epoll/poll), not select(), so descriptor numbers
        above 1024 work. (Pipelined requests already read into the buffer are
        not seen here; browsers do not pipeline.)"""
        idle = getattr(self.server, "idle_timeout", None)
        if idle is None:
            return True
        started = time.monotonic()
        with selectors.DefaultSelector() as waiting:
            try:
                waiting.register(self.connection, selectors.EVENT_READ)
                waiting.register(self.server.pressure, selectors.EVENT_READ)
            except (OSError, ValueError, KeyError):
                return False
            while True:
                left = idle() - (time.monotonic() - started)
                if left <= 0:
                    return False
                ready = {key.fileobj for key, _ in waiting.select(left)}
                if self.connection in ready:
                    return True
                if self.server.pressure in ready:   # busy now: stop watching, shorter allowance
                    waiting.unregister(self.server.pressure)

    def handle_one_request(self):
        # The first request's header deadline counts from the connection's
        # opening; only later requests on a kept-alive connection wait idle.
        if self._served and not self._next_request_arrives():
            self.close_connection = True
            return
        self._served = True
        for name in self.PER_REQUEST:
            setattr(self, name, None)
        for reset in REQUEST_STARTED:
            try:
                reset()
            except Exception:
                pass
        self._header_deadline = deadline(self.connection, HEADER_SECONDS)
        self._header_deadline.__enter__()
        try:
            super().handle_one_request()
        except OSError:
            self.close_connection = True
        finally:
            if self._header_deadline:
                self._header_deadline.__exit__(None, None, None)
            if self._slot:
                self._slot = False
                self.server.give_slot()
            if self._probe_slot:
                self._probe_slot = False
                self.server.give_probe_slot()
            if self._console:
                console, self._console = self._console, None
                self.server.give_console(*console)
            if self.after_request is not None and self._started is not None:
                try:
                    self.after_request()
                except Exception:
                    pass    # a hook never changes what was answered

    def _take_slot(self):
        """A request holds a slot until it is answered; with none free it gets 503."""
        take = getattr(self.server, "take_slot", None)
        if take is None or take():
            self._slot = take is not None
            return True
        if (self.command == "GET" and urllib.parse.urlsplit(self.path).path in PROBE_PATHS
                and getattr(self.server, "take_probe_slot", lambda: False)()):
            self._probe_slot = True
            return True
        self.send_response(503)
        self.send_header("Retry-After", "1")
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        return False

    def _take_console(self, user, target):
        """Admit an upgrade, then release its ordinary request capacity."""
        take = getattr(self.server, "take_console", None)
        if take is None:
            return True
        console = (user, target)
        if not take(*console):
            self.send_response(503)
            self.send_header("Retry-After", "1")
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            return False
        self._console = console
        if self._slot:
            self._slot = False
            self.server.give_slot()
        return True

    def send_response(self, code, message=None):
        self._status = code
        _sent(code)
        super().send_response(code, message)

    def parse_request(self):
        self._started = time.monotonic()
        valid = super().parse_request()
        self._header_deadline.__exit__(None, None, None)
        self._header_deadline = None
        if not valid:
            return False
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get("Transfer-Encoding") or len(lengths) > 1 or
                lengths and not re.fullmatch(r"[0-9]+", lengths[0])):
            self.send_error(400, "invalid request framing")
            self.close_connection = True
            return False
        if lengths and int(lengths[0]) > self.max_body:
            self.send_error(413)
            self.close_connection = True
            return False
        if self.command not in ("POST", "PUT", "PATCH") and lengths and int(lengths[0]):
            self.send_error(400, "unexpected request body")
            self.close_connection = True
            return False
        return self._take_slot()
