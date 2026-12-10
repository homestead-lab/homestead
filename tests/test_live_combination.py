"""The platform upgrade write must independently match the observed source and its signed route."""
import copy
import unittest
import urllib.error
from pathlib import Path
import sys
from unittest import mock
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_components as COMPONENTS
import homestead_live_combination as LIVE
import homestead_validated as VALIDATED
from test_combinations import entry
from test_components import Cluster, LH_VERSION_SETTING, helmchart, node
from test_validated_versions import Store, T, newer, signed


class AdmissionTests(Store):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(COMPONENTS.OPS, "DATA_DIR", VALIDATED.DATA_DIR))
        self.cluster = Cluster(self, {"distribution": "k3s", "longhorn": True},
                               node("one"), LH_VERSION_SETTING, helmchart("longhorn"))
        self.enterContext(mock.patch.object(VALIDATED, "settings", return_value={"platform":"validated", "host":"validated"}))
        self.source = entry(parts={"k3s":"v1.31.12+k3s1", "longhorn":"v1.8.1"})
        self.dest = entry(parts={**self.source["parts"], "longhorn":"v1.8.2"}, parents=[self.source])
        self.answer = signed(newer(combinations=[self.source, self.dest]))
        VALIDATED.tick(now=T)

    def row(self):
        return next(r for r in COMPONENTS.report()["components"] if r["id"] == "longhorn")

    def test_admin_write_rechecks_and_accepts_only_the_signed_edge(self):
        with mock.patch.object(LIVE, "current", return_value=self.source), mock.patch.object(LIVE, "host_reader") as host:
            row = self.row()
            self.assertEqual(self.dest["id"], row["tested_upgrade"]["combination"])
            self.assertEqual("v1.8.2", row["next"])
            self.assertEqual("v1.8.2", COMPONENTS.upgrade("longhorn", "v1.8.2")["to"])
            self.assertEqual([False, True], [call.args[0] for call in host.call_args_list])

    def test_changed_inventory_between_read_and_write_blocks_helm_even_with_ack(self):
        changed = {**self.source, "parts": {**self.source["parts"], "macvtap":"v0.13.2"}}
        with mock.patch.object(LIVE, "current", side_effect=[self.source, changed]):
            self.assertEqual("v1.8.2", self.row()["next"])
            with self.assertRaisesRegex(ValueError, "No tested upgrade path"):
                COMPONENTS.upgrade("longhorn", "v1.8.2", {"accept_check":True,"platform":"custom"})
        self.assertEqual([], self.cluster.helm_calls)

    def test_unsigned_profile_and_unread_live_state_hold_the_update(self):
        with mock.patch.object(VALIDATED, "verify", return_value=False):
            self.assertEqual("", self.row()["next"])
        with mock.patch.object(LIVE, "current", side_effect=ValueError("missing host kernel")):
            self.assertIn("missing host kernel", self.row()["versions_note"])
            with self.assertRaisesRegex(ValueError, "missing host kernel"):
                COMPONENTS.upgrade("longhorn", "v1.8.2")
        self.assertEqual([], self.cluster.helm_calls)

    def test_unwritable_operation_store_refuses_before_first_cluster_change(self):
        with mock.patch.object(LIVE, "current", return_value=self.source), mock.patch.object(
                COMPONENTS.OPS, "start", side_effect=OSError("operation disk full")):
            with self.assertRaisesRegex(OSError, "operation disk full"):
                COMPONENTS._upgrade_route(SimpleNamespace(body={"component":"longhorn", "to":"v1.8.2"}))
        self.assertEqual([], self.cluster.helm_calls)

    def test_lost_dispatch_reply_has_one_durable_job_and_second_request_never_resends(self):
        request = SimpleNamespace(body={"component":"longhorn", "to":"v1.8.2"})
        def remember(*args, unless):
            self.assertEqual(("platform-upgrade",), unless)
            self.cluster.jobs.append({"kind": args[0], "id":"one", "status":"queued", "ref": args[4]})
            return self.cluster.jobs[0]
        def uncertain(payload):
            self.assertEqual(payload["version"], self.cluster.jobs[0]["ref"]["to"].lstrip("v"))
            raise TimeoutError("reply lost")
        with mock.patch.object(LIVE, "current", return_value=self.source), mock.patch.object(
                COMPONENTS.OPS, "start", side_effect=remember), mock.patch.object(
                COMPONENTS.OPS, "record_phase") as update, mock.patch.object(
                COMPONENTS, "helm_upgrade", side_effect=uncertain) as write:
            with self.assertRaisesRegex(ValueError, "in Jobs"):
                COMPONENTS._upgrade_route(request)
            with self.assertRaisesRegex(ValueError, "current platform upgrade"):
                COMPONENTS._upgrade_route(request)
            self.assertEqual(1, write.call_count)
            self.assertEqual("one", update.call_args.args[0])


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.host = entry()["host"]
        self.nodes = [{"metadata":{"name":"n1"}, "status":{"conditions":[{"type":"Ready","status":"True"}],
                       "nodeInfo":{"kubeletVersion":"v1.37.3+k3s1"}}}]
        self.api = {"/api/v1/nodes":{"items":self.nodes}, "/apis":{"groups":[{"name":"apps"}]},
                    "/apis/apps/v1/daemonsets":{"items":[]}}

    def read(self, path):
        if path in self.api:
            return self.api[path]
        raise urllib.error.HTTPError(path, 404, "not found", {}, None)

    def spec(self):
        return LIVE.current(self.read, COMPONENTS.NETWORK_PARTS, lambda *_: self.host)

    def test_absent_optional_parts_and_mixed_distribution_hosts(self):
        spec = self.spec()
        self.assertEqual({"k3s":"v1.37.3+k3s1"}, spec["parts"])
        self.assertEqual("single-node", spec["topology"])
        other = copy.deepcopy(self.nodes[0])
        other["metadata"]["name"] = "n2"
        other["status"]["nodeInfo"]["kubeletVersion"] = "v1.37.2+k3s1"
        self.nodes.append(other)
        with self.assertRaisesRegex(ValueError, "single Kubernetes distribution"):
            self.spec()

    def test_unread_optional_chart_never_means_not_installed(self):
        def denied(path):
            if path.endswith("/helmcharts"):
                raise urllib.error.HTTPError(path, 403, "cannot inspect chart", {}, None)
            return self.read(path)
        with self.assertRaises(urllib.error.HTTPError):
            LIVE.current(denied, COMPONENTS.NETWORK_PARTS, lambda *_: self.host)

    def test_unready_or_unknown_host_refuses_comparison(self):
        self.nodes[0]["status"]["conditions"][0]["status"] = "Unknown"
        with self.assertRaisesRegex(ValueError, "must be Ready"):
            self.spec()
        with mock.patch.object(LIVE.HOST_OS, "facts_by_host", return_value={}):
            with self.assertRaisesRegex(ValueError, "Refresh Host OS"):
                LIVE.host_reader()("n1", {})


if __name__ == "__main__":
    unittest.main()
