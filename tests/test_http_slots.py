"""Connection slots (#705): an idle keep-alive connection does not hold one of the
server's request slots, a full server answers 503 instead of closing silently,
and idle connections are let go sooner when the server is busy."""
import os
import resource
import socket
import sys
import threading
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

import homestead_http as http


class Handler(http.LimitedHandler):
    protocol_version = "HTTP/1.1"
    release = None      # a threading.Event; /slow waits on it
    console_release = None
    probe_release = None
    console_refused = None      # targets whose console the quota refused (not the slot check)

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/boom":
            raise RuntimeError("handler failed")
        if self.path == "/slow":
            self.release.wait(5)
        if self.path == "/healthz?slow":
            self.probe_release.wait(5)
        if self.path.startswith("/console/"):
            _, _, user, target = self.path.split("/", 3)
            if not self._take_console(user, ("fixture", target)):
                self.console_refused.append(target)
                return
            self.send_response(101, "Switching Protocols")
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.end_headers()
            self.close_connection = True
            self.console_release.wait(5)
            return
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class SlotTests(unittest.TestCase):
    def test_forwarded_console_reserves_a_distinct_target_slot(self):
        handler = mock.Mock()
        handler.headers = {"Upgrade": "websocket"}
        handler.user = "ada"
        handler.path = "/api/console?ns=lab&pod=worker&container=main"
        handler._take_console.return_value = False
        self.assertFalse(http.reserve_fleet_console(handler, "remote-a", "/api/console"))
        handler._take_console.assert_called_once_with(
            "ada", ("fleet", "remote-a", "/api/console",
                    (("ns", "lab"), ("pod", "worker"), ("container", "main"))))
        handler._take_console.reset_mock()
        handler.headers = {}
        self.assertTrue(http.reserve_fleet_console(handler, "remote-a", "/api/console"))
        handler._take_console.assert_not_called()

    def serve(self, **limits):
        Handler.release = threading.Event()
        Handler.console_release = threading.Event()
        Handler.console_refused = []
        self.addCleanup(Handler.release.set)
        self.addCleanup(Handler.console_release.set)
        listener = http.BoundedHTTPServer(("127.0.0.1", 0), Handler, **limits)
        thread = threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(listener.server_close)
        self.addCleanup(listener.shutdown)
        return listener

    def client(self, listener):
        connection = HTTPConnection(*listener.server_address, timeout=3)
        self.addCleanup(connection.close)
        return connection

    def get(self, connection, path="/"):
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.getheader("Retry-After"), response.read()

    def until(self, check, seconds=2):
        end = time.monotonic() + seconds
        while not check() and time.monotonic() < end:
            time.sleep(0.01)
        return check()

    def console(self, listener, user="ada", target="pod-a"):
        connection = socket.create_connection(listener.server_address, timeout=3)
        self.addCleanup(connection.close)
        connection.sendall(f"GET /console/{user}/{target} HTTP/1.1\r\nHost: fixture\r\n\r\n".encode())
        answer = b""
        while b"\r\n\r\n" not in answer:
            answer += connection.recv(4096)
        return connection, answer

    def test_idle_keep_alive_connections_do_not_hold_request_slots(self):
        listener = self.serve(max_connections=2)
        idle = [self.client(listener) for _ in range(3)]
        for connection in idle:     # each makes a request, then stays open and idle
            self.assertEqual(200, self.get(connection)[0])
        self.assertEqual((200, None, b"ok"), self.get(self.client(listener)))

    def test_a_server_whose_request_slots_are_all_busy_answers_503(self):
        listener = self.serve(max_connections=2)
        busy = [threading.Thread(target=self.get, args=(self.client(listener), "/slow"), daemon=True) for _ in range(2)]
        for thread in busy:
            thread.start()
        self.assertTrue(self.until(lambda: listener.active == 2))
        status, retry, _ = self.get(self.client(listener))
        self.assertEqual(503, status)
        self.assertTrue(retry)
        Handler.release.set()
        for thread in busy:
            thread.join(3)
        self.assertTrue(self.until(lambda: listener.active == 0), "slots come back once requests finish")
        self.assertEqual(200, self.get(self.client(listener))[0])

    def busy(self, listener, count):
        """count /slow requests holding every ordinary slot."""
        threads = [threading.Thread(target=self.get, args=(self.client(listener), "/slow"), daemon=True)
                   for _ in range(count)]
        for thread in threads:
            thread.start()
        self.assertTrue(self.until(lambda: listener.active == count))
        return threads

    def test_liveness_and_readiness_are_answered_when_every_request_slot_is_busy(self):
        # #1733: a busy server is not a dead one; the kubelet must not restart it.
        listener = self.serve(max_connections=2)
        self.busy(listener, 2)
        self.assertEqual(503, self.get(self.client(listener))[0])
        for path in ("/healthz", "/readyz", "/readyz?check=data"):
            with self.subTest(path=path):
                self.assertEqual(200, self.get(self.client(listener), path)[0])
        self.assertEqual(2, listener.active, "a probe leaves the ordinary slots as they were")

    def test_probes_have_a_small_pool_of_their_own_and_no_more(self):
        listener = self.serve(max_connections=1, max_open=16)
        self.busy(listener, 1)
        held = [threading.Thread(target=self.get, args=(self.client(listener), "/healthz?slow"), daemon=True)
                for _ in range(http.PROBE_SLOTS)]
        Handler.probe_release = threading.Event()
        self.addCleanup(Handler.probe_release.set)
        for thread in held:
            thread.start()
        self.assertTrue(self.until(lambda: listener.probes_active == http.PROBE_SLOTS))
        self.assertEqual(503, self.get(self.client(listener), "/healthz")[0])
        Handler.probe_release.set()
        for thread in held:
            thread.join(3)
        self.assertTrue(self.until(lambda: listener.probes_active == 0))
        self.assertEqual(200, self.get(self.client(listener), "/healthz")[0])

    def test_only_a_get_of_a_probe_path_uses_the_probe_pool(self):
        listener = self.serve(max_connections=1)
        self.busy(listener, 1)
        for path in ("/healthzx", "/api/healthz", "/readyz/x"):
            with self.subTest(path=path):
                self.assertEqual(503, self.get(self.client(listener), path)[0])
        connection = self.client(listener)
        connection.request("POST", "/healthz", body=b"", headers={"Content-Length": "0"})
        self.assertEqual(503, connection.getresponse().status)

    def test_a_console_uses_its_own_pool_and_leaves_http_capacity(self):
        listener = self.serve(max_connections=1, max_consoles=1)
        _, accepted = self.console(listener)
        self.assertIn(b" 101 ", accepted.split(b"\r\n", 1)[0])
        self.assertTrue(self.until(lambda: listener.console_active == 1 and listener.active == 0))
        self.assertEqual((200, None, b"ok"), self.get(self.client(listener)))
        # That GET gives its slot back just after its answer; wait, or the console below can meet
        # the slot's own 503 instead of the console quota's.
        self.assertTrue(self.until(lambda: listener.active == 0), "the GET gives its request slot back")

        _, refused = self.console(listener, user="bea", target="pod-b")
        self.assertIn(b" 503 ", refused.split(b"\r\n", 1)[0])
        # Both refusals look the same on the wire (Retry-After: 1, empty body); only the console
        # quota's reaches the handler, which records it.
        self.assertTrue(self.until(lambda: Handler.console_refused == ["pod-b"]), "the console quota refused it")
        # The refusal is sent while it still holds the only request slot, given back just after.
        self.assertTrue(self.until(lambda: listener.active == 0), "the refused console gives its request slot back")
        self.assertEqual((200, None, b"ok"), self.get(self.client(listener)))
        Handler.console_release.set()
        self.assertTrue(self.until(lambda: listener.console_active == 0))

    def test_console_quotas_cover_user_target_and_global_limits(self):
        listener = self.serve(max_consoles=4, max_consoles_per_user=2, max_consoles_per_target=1)
        held = [("ada", "pod-a"), ("ada", "pod-b"), ("bea", "pod-c"), ("cy", "pod-d")]
        self.assertTrue(listener.take_console(*held[0]))
        self.assertFalse(listener.take_console("bea", "pod-a"), "target quota")
        self.assertTrue(listener.take_console(*held[1]))
        self.assertFalse(listener.take_console("ada", "pod-e"), "user quota")
        self.assertTrue(listener.take_console(*held[2]))
        self.assertTrue(listener.take_console(*held[3]))
        self.assertFalse(listener.take_console("dee", "pod-e"), "global quota")
        for console in held:
            listener.give_console(*console)
        self.assertEqual(0, listener.console_active)
        self.assertTrue(listener.take_console("dee", "pod-e"), "released capacity is reusable")
        listener.give_console("dee", "pod-e")

    def test_distinct_users_can_open_consoles_from_one_peer(self):
        listener = self.serve(max_connections=2)
        for number in range(5):
            _, response = self.console(listener, user=f"user-{number}", target=f"pod-{number}")
            self.assertIn(b" 101 ", response.split(b"\r\n", 1)[0])
        self.assertEqual((200, None, b"ok"), self.get(self.client(listener)))
        Handler.console_release.set()
        self.assertTrue(self.until(lambda: listener.console_active == 0))

    def test_console_limit_reserves_open_capacity_for_ordinary_requests(self):
        listener = self.serve(max_connections=2, max_open=3, max_consoles=10)
        self.assertEqual(1, listener.max_consoles)
        self.assertTrue(listener.take_console("ada", "pod-a"))
        self.assertFalse(listener.take_console("bea", "pod-b"))
        listener.give_console("ada", "pod-a")

    def test_too_many_open_connections_get_503_not_a_silent_close(self):
        listener = self.serve(max_connections=2, max_open=3)
        held = [socket.create_connection(listener.server_address, timeout=3) for _ in range(3)]
        for sock in held:
            self.addCleanup(sock.close)
        self.assertTrue(self.until(lambda: listener.open == 3))
        with socket.create_connection(listener.server_address, timeout=3) as excess:
            reply = excess.recv(4096)
        self.assertIn(b" 503 ", reply.split(b"\r\n", 1)[0])
        self.assertIn(b"Retry-After:", reply)

    def test_a_client_that_sends_its_request_first_still_gets_503_when_full(self):
        listener = self.serve(max_connections=2, max_open=2)
        held = [socket.create_connection(listener.server_address, timeout=3) for _ in range(2)]
        for sock in held:
            self.addCleanup(sock.close)
        self.assertTrue(self.until(lambda: listener.open == 2))
        with socket.create_connection(listener.server_address, timeout=3) as excess:
            excess.sendall(b"GET / HTTP/1.1\r\nHost: fixture\r\n\r\n")
            reply = excess.recv(4096)
        self.assertIn(b" 503 ", reply.split(b"\r\n", 1)[0])

    def test_a_request_whose_handler_fails_gives_its_slot_back(self):
        listener = self.serve(max_connections=1)
        with socket.create_connection(listener.server_address, timeout=3) as sock:
            sock.sendall(b"GET /boom HTTP/1.1\r\nHost: fixture\r\n\r\n")
            sock.recv(4096)
        self.assertTrue(self.until(lambda: listener.active == 0))
        self.assertEqual(200, self.get(self.client(listener))[0])

    def test_keep_alive_works_when_descriptors_are_numbered_above_1024(self):
        # select() cannot watch descriptor numbers of 1024 and above; a busy
        # server reaches them, and the next request must still be answered.
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if hard != resource.RLIM_INFINITY and hard < 1200:
            self.skipTest("this machine allows fewer than 1200 open files")
        resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, 1200), hard))
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (soft, hard))
        filler = [os.open(os.devnull, os.O_RDONLY) for _ in range(1100)]
        self.addCleanup(lambda: [os.close(fd) for fd in filler])
        listener = self.serve(max_connections=2)
        connection = self.client(listener)
        self.assertEqual(200, self.get(connection)[0])
        self.assertEqual(200, self.get(connection)[0], "the second request on the connection is answered")

    def test_idle_connections_are_let_go_sooner_when_most_are_open(self):
        listener = self.serve(max_connections=4, max_open=4)
        self.assertEqual(http.IDLE_SECONDS, listener.idle_timeout())
        with mock.patch.object(http, "BUSY_IDLE_SECONDS", 0.2):
            held = [self.client(listener) for _ in range(3)]
            for connection in held:
                self.assertEqual(200, self.get(connection)[0])
            self.assertTrue(self.until(lambda: listener.open == 3))
            self.assertEqual(0.2, listener.idle_timeout())
            # Idle connections are let go until the server is no longer busy;
            # the ones left then get the normal wait again.
            self.assertTrue(self.until(lambda: listener.open < http.BUSY_SHARE * listener.max_open, 3),
                            "idle connections close after the short wait while the server is busy")
            self.assertEqual(http.IDLE_SECONDS, listener.idle_timeout())


if __name__ == "__main__":
    unittest.main()
