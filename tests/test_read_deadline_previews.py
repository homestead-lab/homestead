"""Read-only previews and MCP read tools get the request's read deadline (#1780).

A page read (GET) has one deadline for all its Kubernetes reads and answers
503 "try again" when a slow API server runs it out (homestead_read_deadline,
#984). A POST that only reads - a preview or plan a person reviews before
acting - and an agent's read over /mcp (a POST too) now get the same
deadline; a change keeps its own timeouts, as before."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import server
import homestead_agent_tools as TOOLS
import homestead_kube as K
import homestead_mcp as MCP
import homestead_read_deadline as DEADLINE
import homestead_request_scope as SCOPE
import homestead_routes as ROUTES
from test_mcp import Base, key
from test_read_deadline import Clock

READS = 20          # each 2 s: within its own timeout, 40 s together
EACH = 2


class SlowCluster:
    """A crawling API server on the fake clock: every read takes EACH seconds,
    or its timeout and then fails, when that is shorter."""

    def __init__(self, test):
        self.clock = Clock()
        test.enterContext(mock.patch.object(DEADLINE, "clock", self.clock))
        test.enterContext(mock.patch.object(K, "transport", self.transport))
        test.addCleanup(DEADLINE.end)
        self.reads = 0

    def transport(self, method, path, body=None, ctype=None, timeout=15, accept=None):
        self.clock.advance(min(EACH, timeout))
        if EACH > timeout:
            raise TimeoutError("timed out")
        self.reads += 1
        return {"items": []}

    def page(self, *args):
        """What a route or tool does: READS reads in turn, then answers."""
        for _ in range(READS):
            K.kget("/api/v1/nodes")
        return {"ok": True}


class ListedPreviewTests(unittest.TestCase):
    """Through server.H.do_POST, as a browser's request arrives."""

    def setUp(self):
        self.cluster = SlowCluster(self)
        self.addCleanup(SCOPE.unbind)
        self.enterContext(mock.patch.object(server, "_self_data_boot_pending", False))
        ROUTES.table()

    def post(self, path):
        """(status, body, seconds it took) for a POST to path, whose route
        reads as SlowCluster.page does."""
        route = ROUTES._table[("POST", path)]
        self.enterContext(mock.patch.dict(ROUTES._table, {("POST", path): route._replace(handler=self.cluster.page)}))
        handler = object.__new__(server.H)
        handler.command, handler.path, handler.headers = "POST", path, {}
        handler._client_ip = lambda: "192.0.2.10"
        handler._send = mock.Mock()
        handler.user, handler.role = "ada", "admin"
        handler._body = lambda: {}
        handler._guard = lambda path: False
        started = self.cluster.clock.now
        handler.do_POST()
        code, body = handler._send.call_args.args[:2]
        return code, body, self.cluster.clock.now - started

    def test_every_listed_preview_is_a_post_route_homestead_has(self):
        self.assertTrue(SCOPE.READ_ONLY_POSTS)
        for path in SCOPE.READ_ONLY_POSTS:
            with self.subTest(path=path):
                self.assertIsNotNone(ROUTES.find("POST", path), "listed, but no such POST route")
                self.assertNotIn(path, SCOPE.LONG_CONNECTIONS)

    def test_a_listed_preview_on_a_crawling_api_server_answers_503_at_the_deadline(self):
        for path in ("/api/firewall/preview", "/api/vm/edit/preview", "/api/disks/retire/plan"):
            with self.subTest(path=path):
                code, body, took = self.post(path)
                self.assertEqual(503, code, body)
                self.assertEqual({"error": DEADLINE.MESSAGE, "unavailable": True}, body)
                self.assertLessEqual(took, DEADLINE.SECONDS)

    def test_a_change_keeps_its_own_timeouts(self):
        code, body, took = self.post("/api/firewall/save")
        self.assertEqual(200, code, body)
        self.assertEqual(READS * EACH, took)

    def test_the_balance_review_of_chosen_moves_answers_503_at_the_deadline(self):
        # The route preview_container_rebalance runs over MCP with picks.
        code, body, took = self.post("/api/workloads/rebalance/review")
        self.assertEqual(503, code, body)
        self.assertLessEqual(took, DEADLINE.SECONDS)

    def test_the_image_update_preview_is_not_cut(self):
        # Its registry reads come first and are not the cluster's: a slow
        # registry must not end in "the cluster's API server did not answer".
        self.enterContext(mock.patch.object(server.KUBE_HELPERS, "require_workload_target"))
        code, body, took = self.post("/api/image-updates/preview")
        self.assertEqual(200, code, body)
        self.assertEqual(READS * EACH, took)

    def test_a_preview_in_time_answers_as_before(self):
        with mock.patch(__name__ + ".READS", 3):
            code, body, took = self.post("/api/firewall/preview")
        self.assertEqual((200, {"ok": True}, 3 * EACH), (code, body, took))

    def test_the_deadline_ends_with_the_preview(self):
        self.post("/api/firewall/preview")
        self.assertIsNone(DEADLINE.remaining())


class McpReadTests(Base):
    """Through MCP.handle, as an agent's tools/call arrives."""

    def setUp(self):
        super().setUp()
        self.cluster = SlowCluster(self)

    def tool_call(self, name, args, k):
        tool = TOOLS.BY_NAME[name]
        self.enterContext(mock.patch.object(tool, "run", self.cluster.page))
        started = self.cluster.clock.now
        result = self.call(name, args, k)
        return result, self.cluster.clock.now - started

    def test_a_read_tool_on_a_crawling_api_server_answers_try_again_at_the_deadline(self):
        record = self.enterContext(mock.patch.object(MCP.AUDIT, "record", wraps=MCP.AUDIT.record))
        result, took = self.tool_call("get_status", {}, key())
        self.assertEqual(("error", "out of time"),
                         (record.call_args.args[4], record.call_args.kwargs["detail"]))
        self.assertTrue(result["isError"], result)
        self.assertEqual({"error": DEADLINE.MESSAGE, "unavailable": True}, json.loads(result["content"][0]["text"]))
        self.assertLessEqual(took, DEADLINE.SECONDS)
        self.assertIsNone(DEADLINE.remaining())

    def test_a_preview_tool_gets_the_deadline_too(self):
        result, took = self.tool_call("preview_edit_vm", {"settings": {}}, key(["read", "vms:manage"], role="operator"))
        self.assertTrue(result["isError"], result)
        self.assertLessEqual(took, DEADLINE.SECONDS)

    def test_a_change_tool_keeps_its_own_timeouts(self):
        result, took = self.tool_call("edit_vm", {"settings": {}}, key(["read", "vms:manage"], role="operator"))
        self.assertFalse(result.get("isError"), result)
        self.assertEqual(READS * EACH, took)

    def test_a_read_tool_in_time_answers_as_before(self):
        with mock.patch(__name__ + ".READS", 3):
            result, took = self.tool_call("get_status", {}, key())
        self.assertFalse(result.get("isError"), result)
        self.assertEqual(3 * EACH, took)

    def test_each_listed_preview_tool_runs_a_listed_preview_only(self):
        self.assertTrue(MCP.PREVIEW_TOOLS)
        for name in MCP.PREVIEW_TOOLS:
            with self.subTest(name=name):
                tool = TOOLS.BY_NAME[name]
                self.assertNotEqual(TOOLS.DESTRUCTIVE, tool.kind)
                asked = []
                with mock.patch.object(TOOLS, "call", lambda method, path, **kw: asked.append((method, path)) or {}):
                    tool.run({"settings": {}, "id": "x", "namespace": "lab", "name": "app", "node": "node-a"},
                             {"user": "api-key:claude", "role": "operator"})
                self.assertEqual(1, len(asked), asked)
                self.assertEqual("POST", asked[0][0])
                self.assertIn(asked[0][1], SCOPE.READ_ONLY_POSTS)


if __name__ == "__main__":
    unittest.main()
