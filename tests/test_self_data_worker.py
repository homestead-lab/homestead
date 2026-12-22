import base64
import hashlib
import http.client
import json
import os
import socket
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.environ.get("HOMESTEAD_TEST_SERVER_DIR", str(Path(__file__).resolve().parents[1] / "server")))
import homestead_http as HTTP
import homestead_self_data_worker as W
from homestead_storage_journal import Held
from test_self_data_coordinator import Cluster


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.c = Cluster()
        self.now = 1000
        self.runner = self.fresh()

    def fresh(self, **overrides):
        args = dict(namespace="lab", deployment="homestead", operation=self.c.handle["operation"],
                    anchor_uid=self.c.handle["uid"], worker_uid="coordinator-uid", clock=lambda: self.now)
        args.update(overrides)
        return W.Runner(self.c.read, self.c.send, lambda _: self.c.logs_text, self.c.admit, **args)

    def state(self):
        return self.c.fresh().load(**self.c.handle).state

    def test_full_worker_handoff_survives_new_runner_each_tick_without_data_files(self):
        c = self.c
        def tick():
            with mock.patch("builtins.open", side_effect=AssertionError("worker must not read the data volume")):
                return self.fresh().tick()
        self.assertEqual("quiesce", tick()["phase"])
        c.settle_stop()
        self.assertEqual("copy", tick()["phase"])
        self.assertEqual("copy", tick()["phase"])
        c.finish_copy()
        self.assertEqual("verify", tick()["phase"])
        tick()
        c.objects.pop("/api/v1/namespaces/lab/pods/copy-pod")
        self.assertEqual("switch", tick()["phase"])
        self.assertEqual("start", tick()["phase"])
        c.settle_stop(); tick(); c.settle_start()
        view = tick()
        self.assertEqual("done", view["status"])
        self.assertTrue(all(s["state"] == "complete" for s in view["stages"]))
        self.assertEqual("keep_both_volumes", view["retention_policy"])
        self.assertIsNone(view["copy_percent"])
        self.assertEqual("done", self.state()["runtime"]["state"])
        writes = len(c.sent)
        tick()
        self.assertEqual(writes, len(c.sent))

    def test_progress_polling_cannot_start_or_resume_work(self):
        before = len(self.c.sent)
        for _ in range(3): self.runner.snapshot()
        self.assertEqual(before, len(self.c.sent))
        self.assertEqual(2, self.c.objects[self.c.dep_path]["spec"]["replicas"])

    def test_phase_label_alone_does_not_prove_completion(self):
        anchor = self.c.fresh().load(**self.c.handle)
        anchor.state["phase"] = "done"
        view = W.progress(anchor, self.now)
        self.assertEqual("held", view["status"])
        self.assertEqual("current", view["stages"][-1]["state"])
        self.assertTrue(view["requires_review"])

    def test_preparing_worker_does_not_race_setup_checkpoints(self):
        self.c = Cluster(published=False)
        before = len(self.c.sent)
        result = self.fresh().tick()
        self.assertEqual("preparing", result["status"])
        self.assertEqual(before, len(self.c.sent))

    def test_durable_hold_prevents_restart_after_condition_clears(self):
        self.c.allow = False
        self.assertEqual("held", self.runner.tick()["status"])
        self.assertEqual("held", self.state()["runtime"]["state"])
        self.c.allow = True
        before = len(self.c.sent)
        self.assertEqual("held", self.fresh().tick()["status"])
        self.assertEqual(before, len(self.c.sent))
        with self.assertRaisesRegex(Held, "recovery review"): self.c.step()
        with self.assertRaises(Held):
            self.c.fresh().load(**self.c.handle).report("coordinator-uid", self.now, "running", "Overwrite hold")

    def test_lost_stop_reply_is_held_without_replaying_or_rolling_back(self):
        self.c.lost = lambda method, path, body: path == self.c.dep_path
        result = self.runner.tick()
        self.assertEqual("held", result["status"])
        self.assertTrue(result["requires_review"])
        self.c.lost = None
        self.c.settle_stop()
        self.fresh().tick()
        self.assertEqual(1, sum(path == self.c.dep_path for _, path, _ in self.c.sent))
        self.assertNotIn(self.c.job_path, self.c.objects)

    def test_api_outage_is_retried_then_held_and_saved_without_resuming(self):
        read = self.runner.read
        self.runner.read = mock.Mock(side_effect=OSError("private URL and token"))
        view = self.runner.tick()
        self.assertEqual("unknown", view["status"])
        self.assertNotIn("private", json.dumps(view))
        self.assertIsNone(self.runner.hold)  # retried next tick, for a bounded time
        self.now += W.OUTAGE_LIMIT
        self.assertEqual("unknown", self.runner.tick()["status"])
        self.runner.read = read
        self.assertEqual("held", self.runner.tick()["status"])
        self.assertEqual(2, self.c.objects[self.c.dep_path]["spec"]["replicas"])
        self.assertEqual("held", self.fresh().tick()["status"])

    def test_unexpected_error_is_not_persisted_or_exposed_raw(self):
        self.runner.admit = mock.Mock(side_effect=RuntimeError("private credentials"))
        view = self.runner.tick()
        self.assertEqual("held", view["status"])
        self.assertNotIn("private", json.dumps(view) + json.dumps(self.state()))

    def test_replaced_worker_cannot_write_status_or_mutate_workloads(self):
        before = len(self.c.sent)
        self.assertEqual("held", self.fresh(worker_uid="other-pod-uid").tick()["status"])
        self.assertEqual(before, len(self.c.sent))

    def test_lost_status_checkpoint_reply_is_not_success_or_a_workload_retry(self):
        self.c.lost = lambda method, path, body: path == self.c.anchor.path and json.loads(body["data"]["state.json"]).get("runtime", {}).get("state") == "running"
        view = self.runner.tick()
        self.assertNotEqual("done", view["status"])
        self.c.lost = None
        before = [(m, p) for m, p, _ in self.c.sent]
        self.fresh().tick()
        # Only the record (its heartbeat, and when the wait began): no stop, copy or switch request is sent again.
        self.assertEqual({("PUT", self.c.anchor.path)}, {(m, p) for m, p, _ in self.c.sent[len(before):]})
        self.assertNotIn(self.c.job_path, self.c.objects)

    def test_stale_heartbeat_is_not_reported_as_running(self):
        self.runner.tick()
        self.now += 61
        view = self.runner.snapshot()
        self.assertEqual("unknown", view["status"])
        self.assertTrue(view["stale"])
        self.assertEqual(1000, view["checked_at"])
        self.assertEqual("quiesce", view["phase"])

    def test_hold_survives_status_failure_in_same_process(self):
        self.c.allow = False
        self.c.reject = lambda method, path, body: path == self.c.anchor.path
        self.assertEqual("held", self.runner.tick()["status"])
        self.c.reject = None; self.c.allow = True
        self.assertEqual("held", self.runner.tick()["status"])
        self.assertEqual(2, self.c.objects[self.c.dep_path]["spec"]["replicas"])

    def test_concurrent_tick_only_reads_status(self):
        before = len(self.c.sent)
        with self.runner.lock:
            self.runner.tick()
        self.assertEqual(before, len(self.c.sent))

    def test_loop_stop_interrupts_wait_and_does_not_start_another_tick(self):
        stop = threading.Event()
        self.runner.tick = mock.Mock(side_effect=stop.set)
        thread = threading.Thread(target=self.runner.run, args=(stop, 30), daemon=True)
        thread.start(); thread.join(1)
        self.assertFalse(thread.is_alive())
        self.runner.tick.assert_called_once()


class StatusHttpTests(unittest.TestCase):
    def setUp(self):
        self.runner = mock.Mock(operation="a" * 24)
        self.runner.snapshot.return_value = {"status": "running", "phase": "copy", "copy_percent": None}
        self.token = "b" * 64
        self.http = W.status_server(("127.0.0.1", 0), self.runner, hashlib.sha256(self.token.encode()).hexdigest())
        self.thread = threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.path = "/api/self/data/handoff/" + self.runner.operation

    def close(self):
        self.http.shutdown(); self.http.server_close(); self.thread.join(1)

    def request(self, method="GET", path=None, token=None):
        conn = http.client.HTTPConnection(*self.http.server_address, timeout=2)
        try:
            headers = {"Authorization": "Bearer " + token} if token else {}
            conn.request(method, path or self.path, headers=headers)
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), json.loads(response.read())
        finally:
            conn.close()

    def test_progress_requires_exact_operation_scoped_token_in_header(self):
        for path, token, code in ((self.path, None, 401), (self.path, "c" * 64, 401),
                                   (self.path + "?token=" + self.token, None, 404),
                                   (self.path.replace("a" * 24, "d" * 24), self.token, 404)):
            self.assertEqual(code, self.request(path=path, token=token)[0])
        self.runner.snapshot.assert_not_called()
        status, headers, body = self.request(token=self.token)
        self.assertEqual(200, status)
        self.assertEqual("no-store", headers["Cache-Control"])
        self.assertEqual("no-referrer", headers["Referrer-Policy"])
        self.assertEqual("copy", body["phase"])
        self.runner.tick.assert_not_called()

    def test_mutations_are_refused_even_with_valid_token(self):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertEqual(405, self.request(method=method, token=self.token)[0])
        self.runner.snapshot.assert_not_called()
        self.runner.tick.assert_not_called()

    def test_health_is_progress_server_only_not_homestead_readiness(self):
        status, _, body = self.request(path="/healthz")
        self.assertEqual(200, status)
        self.assertEqual({"service": "data-move-progress"}, body)
        self.runner.snapshot.assert_not_called()

    def test_unknown_state_is_not_a_success_response(self):
        self.runner.snapshot.return_value = {"status": "unknown", "phase": None}
        status, _, body = self.request(token=self.token)
        self.assertEqual(503, status)
        self.assertIsNone(body["phase"])


class PageHttpTests(unittest.TestCase):
    """The page people watch during a move: how a browser may use it, and that it keeps
    answering several browsers at once. A real server on a real socket."""

    def setUp(self):
        self.runner = mock.Mock(operation="a" * 24)
        self.runner.snapshot.return_value = {"operation": "a" * 24, "status": "running", "phase": "copy"}
        self.runner.maintenance_ready.return_value = True
        self.token = "b" * 64
        self.path = "/api/self/data/handoff/" + self.runner.operation

    def serve(self):
        http_server = W.status_server(("127.0.0.1", 0), self.runner, hashlib.sha256(self.token.encode()).hexdigest(), maintenance=True)
        thread = threading.Thread(target=http_server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 1)
        self.addCleanup(http_server.server_close)
        self.addCleanup(http_server.shutdown)
        self.address = http_server.server_address
        return http_server

    def ask(self, path=None, method="GET", timeout=5):
        conn = http.client.HTTPConnection(*self.address, timeout=timeout)
        try:
            conn.request(method, path or self.path, headers={"Cookie": "homestead-data-move=" + self.token})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def silent(self, count):
        """Connections that say nothing, as the spare ones a browser opens."""
        for _ in range(count):
            conn = socket.create_connection(self.address, timeout=5)
            self.addCleanup(conn.close)
            yield conn

    def test_the_page_runs_its_own_script_and_style_and_nothing_else(self):
        self.serve()
        _, headers, page = self.ask("/")
        policy = dict(part.split(" ", 1) for part in headers["Content-Security-Policy"].split("; "))
        for tag, directive in (("script", "script-src"), ("style", "style-src")):
            text = page.split(f"<{tag}>".encode())[1].split(f"</{tag}>".encode())[0]
            digest = base64.b64encode(hashlib.sha256(text).digest()).decode()
            self.assertEqual(f"'sha256-{digest}'", policy[directive])
        self.assertEqual("'self'", policy["connect-src"], "it asks Homestead's own address how the move is going")
        for directive in ("default-src", "frame-ancestors", "form-action", "base-uri"):
            self.assertEqual("'none'", policy[directive])

    def test_answers_refusals_and_errors_have_the_same_protections(self):
        self.serve()
        for method, path, status in (("GET", "/settings", 200), ("GET", self.path + "/view", 200), ("GET", self.path, 200),
                                     ("GET", "/healthz", 200), ("GET", "/api/overview", 404), ("POST", "/", 405), ("HEAD", "/", 501)):
            with self.subTest(method=method, path=path):
                got, headers, _ = self.ask(path, method)
                self.assertEqual(status, got)
                self.assertEqual(("DENY", "nosniff", "no-referrer", "camera=(), microphone=(), geolocation=()"), tuple(
                    headers.get(name) for name in ("X-Frame-Options", "X-Content-Type-Options", "Referrer-Policy", "Permissions-Policy")))
                self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
                self.assertNotIn("unsafe", headers["Content-Security-Policy"])

    def test_progress_reaches_several_browsers_with_spare_connections_open(self):
        self.serve()
        held = list(self.silent(60))    # ten browsers with six each
        answers = []
        pollers = [threading.Thread(target=lambda: answers.extend(self.ask()[0] for _ in range(5))) for _ in range(10)]
        for poller in pollers:
            poller.start()
        for poller in pollers:
            poller.join(20)
        self.assertEqual([200] * 50, answers)
        self.assertEqual(60, len(held))

    def test_only_so_many_connections_are_open_at_once(self):
        with mock.patch.object(W, "PAGE_CONNECTIONS", 6, create=True), mock.patch.object(W, "PAGE_REQUESTS", 3, create=True):
            self.serve()
        held = list(self.silent(6))
        for _ in range(3):
            status, headers, _ = self.ask()
            self.assertEqual((503, "1"), (status, headers.get("Retry-After")))
        for conn in held:
            conn.close()
        self.assertEqual(200, self.until(200))

    def test_a_slow_cluster_holds_only_so_many_requests_and_the_health_checks_answer(self):
        with mock.patch.object(W, "PAGE_CONNECTIONS", 20, create=True), mock.patch.object(W, "PAGE_REQUESTS", 3, create=True):
            self.serve()
        asked, answer = threading.Semaphore(0), threading.Event()
        self.addCleanup(answer.set)
        view = self.runner.snapshot.return_value

        def slow():
            asked.release()
            answer.wait(10)
            return view
        self.runner.snapshot.side_effect = slow
        waiting, results = [], []
        for _ in range(3):
            waiting.append(threading.Thread(target=lambda: results.append(self.ask(timeout=15)[0]), daemon=True))
            waiting[-1].start()
            self.assertTrue(asked.acquire(timeout=5))
        # A fourth browser hears at once to come back, and the page asks again 3 seconds later.
        self.assertEqual(503, self.ask()[0])
        self.assertEqual([200, 200], [self.ask("/healthz")[0], self.ask("/readyz")[0]])
        answer.set()
        for thread in waiting:
            thread.join(5)
        self.assertEqual([200] * 3, results)
        self.assertEqual(200, self.until(200))

    def until(self, wanted):
        for _ in range(100):
            status = self.ask()[0]
            if status == wanted:
                break
            time.sleep(.02)
        return status

    def test_a_request_that_never_ends_is_given_up(self):
        with mock.patch.object(HTTP, "HEADER_SECONDS", .3):
            self.serve()
            conn, = self.silent(1)
            conn.sendall(b"GET / HTTP/1.1\r\nX-Slow: ")
            started = time.monotonic()
            with self.assertRaises(OSError):
                while time.monotonic() - started < 30:  # a byte at a time, never silent for long
                    conn.sendall(b"a")
                    time.sleep(.05)


if __name__ == "__main__":
    unittest.main()
