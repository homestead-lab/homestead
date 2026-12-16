"""Stopping a copy of Homestead (#1733), on a real HTTP server and threads.

On SIGTERM a copy leaves the Service (readiness fails), hands the lease over
and, with two or more copies, keeps answering for a moment; then it takes no
new request, lets the ones in flight finish (up to DRAIN), and exits."""
import contextlib
import io
import sys
import threading
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_http as HTTP
import homestead_leader as LEADER
import homestead_readyz as READYZ
import homestead_shutdown as SHUTDOWN
sys.path.insert(0, str(Path(__file__).resolve().parent))
from rebind import keep_bound
from test_replicas import FakeLeases


class Handler(HTTP.LimitedHandler):
    protocol_version = "HTTP/1.1"
    release = None

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/slow":
            self.release.wait(10)
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Stopping(unittest.TestCase):
    def setUp(self):
        Handler.release = threading.Event()
        self.addCleanup(Handler.release.set)
        self.server = HTTP.BoundedHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(SHUTDOWN._stopping.clear)
        self.exited = threading.Event()
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def get(self, path="/"):
        connection = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def stop(self, rolls, release=lambda: None, steps_wait=lambda seconds: True):
        worker = threading.Thread(target=SHUTDOWN.stop, args=(self.server,), kwargs=dict(
            rolls=rolls if callable(rolls) else lambda: rolls, release=release, steps_wait=steps_wait,
            exit=lambda code: self.exited.set()), daemon=True)
        worker.start()
        return worker

    def until(self, check, seconds=3):
        end = time.monotonic() + seconds
        while not check() and time.monotonic() < end:
            time.sleep(0.01)
        return check()

    def test_with_several_copies_it_leaves_the_service_first_then_finishes_what_is_in_flight(self):
        slow = []
        threading.Thread(target=lambda: slow.append(self.get("/slow")), daemon=True).start()
        self.assertTrue(self.until(lambda: self.server.active == 1))
        with mock.patch.object(SHUTDOWN, "LINGER", 0.5):
            self.stop(rolls=True)
            self.assertTrue(self.until(SHUTDOWN.stopping))
            self.assertEqual(503, READYZ.answer().code, "not ready at once")
            self.assertEqual(200, self.get()[0], "still answering while the Service lets it go")
            self.assertTrue(self.until(lambda: self.server.closing))
        self.assertEqual(503, self.get()[0], "no new request once closing")
        self.assertFalse(self.exited.is_set(), "a request in flight is waited for")
        Handler.release.set()
        self.assertTrue(self.until(self.exited.is_set))
        self.assertEqual([(200, b"ok")], slow)

    def test_without_another_pod_serving_it_does_not_linger(self):
        with mock.patch.object(SHUTDOWN, "LINGER", 5):
            started = time.monotonic()
            self.stop(rolls=False)
            self.assertTrue(self.until(self.exited.is_set, 2))
        self.assertLess(time.monotonic() - started, 2)

    def test_a_request_that_never_ends_holds_the_exit_for_drain_seconds_only(self):
        threading.Thread(target=self.get, args=("/slow",), daemon=True).start()
        self.assertTrue(self.until(lambda: self.server.active == 1))
        with mock.patch.object(SHUTDOWN, "DRAIN", 0.5):
            self.stop(rolls=False)
            self.assertTrue(self.until(self.exited.is_set, 3))

    def test_job_steps_get_what_is_left_of_the_drain(self):
        waited = []
        self.stop(rolls=False, steps_wait=lambda seconds: waited.append(seconds) or True)
        self.assertTrue(self.until(self.exited.is_set))
        self.assertEqual(1, len(waited))
        self.assertGreater(waited[0], SHUTDOWN.DRAIN - 1)

    def test_a_lease_release_that_hangs_does_not_hold_the_stop(self):
        hang = threading.Event()
        self.addCleanup(hang.set)
        with mock.patch.object(SHUTDOWN, "RELEASE_WAIT", 0.2):
            self.stop(rolls=False, release=lambda: hang.wait(10))
            self.assertTrue(self.until(self.exited.is_set, 2))

    def test_a_slow_deployment_read_counts_as_rolling_and_holds_the_stop_release_wait_at_most(self):
        hang = threading.Event()
        self.addCleanup(hang.set)
        with mock.patch.object(SHUTDOWN, "RELEASE_WAIT", 0.2), mock.patch.object(SHUTDOWN, "LINGER", 0.3):
            started = time.monotonic()
            self.stop(rolls=lambda: hang.wait(10))
            self.assertTrue(self.until(self.exited.is_set, 2))
        self.assertGreaterEqual(time.monotonic() - started, 0.5, "lingered: it could not tell")
        self.assertLess(time.monotonic() - started, 1.5)

    def test_every_step_shares_one_deadline_inside_the_grace_period(self):
        """Release, the Deployment read, the linger and a request that never
        ends would take 0.4 + 0.4 + 5 + 20 s here; the stop still ends
        GRACE - MARGIN (2 s) after SIGTERM. The upper bound leaves a busy
        test machine 4 s of slack, far below the 25 s an unclamped stop takes."""
        hang = threading.Event()
        self.addCleanup(hang.set)
        threading.Thread(target=self.get, args=("/slow",), daemon=True).start()
        self.assertTrue(self.until(lambda: self.server.active == 1))
        waited = []
        with mock.patch.object(SHUTDOWN, "GRACE", 3), mock.patch.object(SHUTDOWN, "RELEASE_WAIT", 0.4):
            started = time.monotonic()
            self.stop(rolls=lambda: hang.wait(10), release=lambda: hang.wait(10),
                      steps_wait=lambda seconds: waited.append(seconds) or True)
            self.assertTrue(self.until(self.exited.is_set, 10))
        took = time.monotonic() - started
        self.assertLess(took, 3 - SHUTDOWN.MARGIN + 4)
        self.assertGreater(took, 3 - SHUTDOWN.MARGIN - 0.3, "used what was left for the request in flight")
        self.assertLessEqual(waited[0], 0.1)

    def test_the_whole_stop_fits_in_the_grace_period(self):
        self.assertLessEqual(2 * SHUTDOWN.RELEASE_WAIT + SHUTDOWN.LINGER + SHUTDOWN.DRAIN,
                             SHUTDOWN.GRACE - SHUTDOWN.MARGIN,
                             "release, Deployment read, linger and drain at their longest still fit")
        root = Path(__file__).resolve().parents[1]
        for manifest in ("deploy/deploy.yaml", "charts/homestead/templates/homestead.yaml"):
            with self.subTest(manifest=manifest):
                text = (root / manifest).read_text(encoding="utf-8")
                self.assertTrue(f"terminationGracePeriodSeconds: {SHUTDOWN.GRACE}\n      tolerations:" in text,
                                "the Deployment's grace period is homestead_shutdown.GRACE")


class Rolling(unittest.TestCase):
    """Whether another pod serves while this one stops: one read of the Deployment."""

    def rolls(self, spec):
        answer = mock.Mock(side_effect=spec) if isinstance(spec, Exception) else mock.Mock(return_value={"spec": spec})
        with mock.patch.object(SHUTDOWN.KUBE, "kget", answer):
            return SHUTDOWN.rolling()

    def test_a_rolling_update_lingers_even_with_one_copy(self):
        self.assertTrue(self.rolls({"replicas": 1, "strategy": {"type": "RollingUpdate"}}))

    def test_recreate_with_one_copy_does_not_linger(self):
        self.assertFalse(self.rolls({"replicas": 1, "strategy": {"type": "Recreate"}}))

    def test_recreate_with_two_copies_lingers(self):
        self.assertTrue(self.rolls({"replicas": 2, "strategy": {"type": "Recreate"}}))

    def test_a_deployment_that_could_not_be_read_lingers(self):
        self.assertTrue(self.rolls(OSError("timed out")))

class LeaseWhileStopping(unittest.TestCase):
    def setUp(self):
        self.store = FakeLeases()
        keep_bound(self, LEADER)
        LEADER.bind(self.store.get, self.store.send, "lab")
        self.enterContext(mock.patch.dict(LEADER._state))  # its term is put back
        LEADER._state.update(leader=False, holder="")
        self.addCleanup(LEADER._held_back.__setitem__, 0, 0.0)
        self.addCleanup(SHUTDOWN._stopping.clear)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def rounds(self, count):
        """count rounds of LEADER.run, then stop it."""
        left = [count]

        def sleep(_):
            left[0] -= 1
            if not left[0]:
                raise StopIteration
        with mock.patch.object(LEADER.time, "sleep", side_effect=sleep), self.assertRaises(StopIteration):
            LEADER.run()

    def test_a_stopping_copy_gives_the_lease_up_and_does_not_take_it_back(self):
        self.rounds(1)
        self.assertTrue(LEADER.is_leader())
        SHUTDOWN._stopping.set()
        self.rounds(3)
        self.assertFalse(LEADER.is_leader())
        self.assertEqual("", self.store.lease["spec"]["holderIdentity"], "free for another copy")


if __name__ == "__main__":
    unittest.main()
