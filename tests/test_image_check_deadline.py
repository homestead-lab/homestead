"""An image check's registry scan does not spend the request's 15 seconds (#1954).

A GET has one deadline for its Kubernetes reads (homestead_read_deadline,
#984). GET /api/image-updates asks every registry first, which takes longer
than that on a cluster with a few dozen apps, and the update policy read
after it was then refused: Check now answered 503 with its result in hand."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import server
import homestead_forced as FORCED
import homestead_kube as K
import homestead_read_deadline as DEADLINE
import homestead_request_scope as SCOPE
import homestead_routes as ROUTES
import homestead_updates as UPDATES
from test_read_deadline import Clock

SLOW = DEADLINE.SECONDS * 3
APPS = [{"metadata": {"namespace": "apps", "name": name}, "spec": {"template": {"spec": {"containers": []}}}}
        for name in ("web", "own")]


class ImageCheckDeadlineTests(unittest.TestCase):
    """Through server.H.do_GET, as a browser's request arrives."""

    def setUp(self):
        self.clock = Clock()
        self.enterContext(mock.patch.object(DEADLINE, "clock", self.clock))
        self.enterContext(mock.patch.object(server, "_self_data_boot_pending", False))
        self.enterContext(mock.patch.object(K, "transport", self.transport))
        self.enterContext(mock.patch.object(UPDATES.CHECKS, "_check_deployment", self.check))
        self.enterContext(mock.patch.object(UPDATES, "PART", lambda ns, name: "self" if name == "own" else ""))
        FORCED.reset()
        UPDATES.CHECKS.invalidate()
        ROUTES.table()
        for undo in (SCOPE.unbind, FORCED.reset, UPDATES.CHECKS.invalidate):
            self.addCleanup(undo)
        self.registries = self.cluster = 0      # seconds: one app's check, one cluster read
        self.hangs = ""                         # the reads whose path ends so never answer
        self.scanned, self.policy_left = [], []

    def transport(self, method, path, body=None, ctype=None, timeout=15, accept=None):
        wait = 3600 if self.hangs and path.endswith(self.hangs) else self.cluster
        if "/configmaps/" in path:
            self.policy_left.append(DEADLINE.remaining())
        self.clock.advance(min(wait, timeout))
        if wait > timeout:
            raise TimeoutError("timed out")
        if path.endswith("/apis/apps/v1/deployments"):
            return {"items": APPS}
        if "/configmaps/" in path:
            return {"metadata": {"resourceVersion": "1"}, "data": {"settings.json": "{}"}}
        return {"items": []}

    def check(self, dep, pods, force=False, **_):
        name = dep["metadata"]["name"]
        self.scanned.append(name)
        self.clock.advance(self.registries)
        return {"ns": "apps", "name": name, "images": [], "available": True, "managed": {}}

    def get(self, path):
        handler = object.__new__(server.H)
        handler.command, handler.path, handler.headers = "GET", path, {}
        handler._client_ip = lambda: "192.0.2.10"
        handler._send = mock.Mock()
        handler.user, handler.role = "ada", "admin"
        handler._guard = lambda path: False
        started = self.clock.now
        handler.do_GET()
        code, body = handler._send.call_args.args[:2]
        return code, body, self.clock.now - started

    def test_check_now_answers_when_the_registries_take_longer_than_the_deadline(self):
        self.registries = SLOW
        code, body, _ = self.get("/api/image-updates?force=1")
        self.assertEqual(200, code, body)
        self.assertEqual(["own", "web"], sorted(self.scanned))
        self.assertIn("allows_install", body["policy"])

    def test_check_now_for_homestead_alone_answers_too(self):
        self.registries = SLOW
        code, body, _ = self.get("/api/image-updates?force=1&only=homestead")
        self.assertEqual((200, ["own"]), (code, self.scanned), body)

    def test_the_first_read_after_a_start_answers_too(self):
        self.registries = SLOW
        code, body, _ = self.get("/api/image-updates")
        self.assertEqual((200, 1), (code, body.get("updates")), body)

    def test_the_policy_is_read_within_the_deadline(self):
        for path in ("/api/image-updates?force=1", "/api/image-updates"):
            with self.subTest(path=path):
                self.policy_left.clear()
                self.get(path)
                self.assertIsNotNone(self.policy_left[0])
                self.assertLessEqual(self.policy_left[0], DEADLINE.SECONDS)

    def test_a_cluster_that_does_not_answer_still_ends_the_request_in_time(self):
        for hangs in ("", "/deployments"):      # every read, or only those after the policy
            self.cluster, self.hangs = (0, hangs) if hangs else (3600, "")
            for path in ("/api/image-updates?force=1", "/api/image-updates"):
                with self.subTest(hangs=hangs or "all", path=path):
                    code, body, took = self.get(path)
                    self.assertGreaterEqual(code, 500, body)
                    self.assertLessEqual(took, DEADLINE.SECONDS)
        self.assertEqual([], self.scanned)

    def test_the_deadline_is_back_for_the_next_request(self):
        self.get("/api/image-updates?force=1")
        SCOPE.begin(mock.Mock(path="/api/nodes", command="GET"))
        self.assertEqual(DEADLINE.SECONDS, DEADLINE.remaining())


if __name__ == "__main__":
    unittest.main()
