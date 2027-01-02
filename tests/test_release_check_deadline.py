"""Waiting for GitHub does not spend the time a page has for its cluster reads (#1958).

A GET has one deadline for its Kubernetes reads (homestead_read_deadline,
#984). The Cluster page's version checks ask GitHub and the chart servers in
between those reads: when they were slow, the next cluster read was refused
and Check now answered that the cluster's API server had not answered."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import server
import homestead_cache as CACHE
import homestead_cluster as CLUSTER
import homestead_components as COMPONENTS
import homestead_forced as FORCED
import homestead_kube as K
import homestead_read_deadline as DEADLINE
import homestead_request_scope as SCOPE
import homestead_routes as ROUTES
import homestead_upgrades as UPGRADES
from test_components import K3S_CHANNELS, LONGHORN
from test_read_deadline import Clock
from test_upgrades import RELEASES

NODES = {"items": [{"metadata": {"name": "node-a"}, "status": {"nodeInfo": {"kubeletVersion": "v1.31.12+k3s1"}}}]}
LH_SETTING = {"value": "v1.8.1"}
LH_CHART = {"metadata": {"name": "longhorn"}, "spec": {"chart": "longhorn"}}
SLOW = DEADLINE.SECONDS * 2
CHECK, PATH, HARVESTER = "/api/cluster/components?force=1", "/api/cluster/components/path", "/api/cluster/upgrades?force=1"


class ReleaseCheckDeadlineTests(unittest.TestCase):
    """Through server.H.do_GET, as a browser's request arrives."""

    def setUp(self):
        self.clock = Clock()
        self.platform = {"distribution": "k3s", "longhorn": True, "version": "1.31.12+k3s1"}
        self.enterContext(mock.patch.object(DEADLINE, "clock", self.clock))
        self.enterContext(mock.patch.object(server, "_self_data_boot_pending", False))
        self.enterContext(mock.patch.object(K, "transport", self.transport))
        self.enterContext(mock.patch.object(COMPONENTS, "platform", lambda *_: self.platform))
        self.enterContext(mock.patch.object(COMPONENTS, "fetch_json", self.published))
        self.enterContext(mock.patch.object(UPGRADES, "fetch", self.published))
        # Read on a thread of its own (homestead_cache), which would move this clock too.
        self.enterContext(mock.patch.object(CLUSTER, "harvester_version", lambda: "v1.5.0"))
        self.enterContext(mock.patch.dict(COMPONENTS._releases, clear=True))
        self.enterContext(mock.patch.dict(UPGRADES._releases, {"at": 0.0, "value": [], "error": ""}))
        ROUTES.table()
        for reset in (SCOPE.unbind, FORCED.reset, self.forget):
            reset()
            self.addCleanup(reset)
        self.github = self.cluster = 0      # seconds: one list of releases, one cluster read
        self.asked, self.reads = [], []

    @staticmethod
    def forget():
        CACHE.forget_where(lambda key: True)

    def published(self, url):
        self.asked.append(url)
        self.clock.advance(self.github)
        return K3S_CHANNELS if "k3s.io" in url else RELEASES if "harvester" in url else LONGHORN

    def transport(self, method, path, body=None, ctype=None, timeout=15, accept=None):
        self.reads.append(path)
        self.clock.advance(min(self.cluster, timeout))
        if self.cluster > timeout:
            raise TimeoutError("timed out")
        for known, value in (("/api/v1/nodes", NODES), ("/settings/current-longhorn-version", LH_SETTING),
                             ("/helmcharts/longhorn", LH_CHART)):
            if path.endswith(known):
                return value
        return {"items": []}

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

    def test_check_now_answers_when_github_is_slower_than_the_deadline(self):
        self.github = SLOW
        code, body, _ = self.get(CHECK)
        self.assertEqual(200, code, body)
        longhorn = next(row for row in body["components"] if row["id"] == "longhorn")
        self.assertEqual(("v1.8.1", "v1.9.1"), (longhorn["installed"], longhorn["newest"]))

    def test_the_path_to_a_tested_set_answers_too(self):
        self.github = SLOW
        code, body, _ = self.get(PATH)
        self.assertEqual(200, code, body)
        self.assertTrue(self.asked)

    def test_harvesters_releases_answer_too(self):
        self.platform, self.github = {"harvester": True}, SLOW
        code, body, _ = self.get(HARVESTER)
        self.assertEqual((200, ""), (code, body.get("unread")), body)
        self.assertEqual("v1.6.0-rc2", body["recent"][0]["tag"])

    def test_a_cluster_that_does_not_answer_still_ends_the_request_in_time(self):
        self.cluster = 3600
        for path in (CHECK, PATH, HARVESTER):
            with self.subTest(path=path):
                code, body, took = self.get(path)
                self.assertGreaterEqual(code, 500, body)
                self.assertLessEqual(took, DEADLINE.SECONDS)

    def test_slow_cluster_reads_still_share_one_deadline_around_a_slow_github(self):
        self.github, self.cluster = SLOW, 4
        code, body, took = self.get(CHECK)
        self.assertEqual(503, code, body)
        self.assertTrue(self.asked)
        self.assertEqual(DEADLINE.SECONDS, took - SLOW * len(self.asked))

    def test_a_fetch_that_fails_gives_its_time_back_too(self):
        def refused(url):
            self.published(url)
            raise TimeoutError("timed out")
        self.github = SLOW
        with mock.patch.object(COMPONENTS, "fetch_json", refused):
            code, body, _ = self.get(CHECK)
        self.assertEqual(200, code, body)
        longhorn = next(row for row in body["components"] if row["id"] == "longhorn")
        self.assertEqual(("v1.8.1", "timed out"), (longhorn["installed"], longhorn["error"]))

    def test_a_fetch_within_a_fetch_gives_its_time_back_once(self):
        DEADLINE.begin()
        self.clock.advance(5)
        with DEADLINE.outside():
            self.clock.advance(SLOW)
            with DEADLINE.outside():
                self.clock.advance(SLOW)
        self.assertEqual(DEADLINE.SECONDS - 5, DEADLINE.remaining())

    def test_without_a_deadline_there_is_still_none_after_a_fetch(self):
        DEADLINE.end()
        with DEADLINE.outside():
            self.clock.advance(SLOW)
        self.assertIsNone(DEADLINE.remaining())


if __name__ == "__main__":
    unittest.main()
