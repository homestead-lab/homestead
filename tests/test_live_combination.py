"""The platform upgrade write must independently match the observed source and its signed route."""
import copy
import multiprocessing
import tempfile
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


def _request_platform_change_worker(directory, entered, proceed, attempts, outcomes):
    COMPONENTS.OPS.DATA_DIR = VALIDATED.DATA_DIR = directory
    def submit(_cfg):
        with attempts.get_lock():
            attempts.value += 1
        entered.set()
        if not proceed.wait(12):
            raise TimeoutError("test submit timed out")
    row = {"id":"multus","name":"Multus","installed":"v4.3.117","next":"v4.3.118","how":"helmchart"}
    with mock.patch.object(COMPONENTS, "_component", return_value=row), mock.patch.object(
            COMPONENTS, "helm_upgrade", side_effect=submit), mock.patch.object(COMPONENTS, "app_version", return_value=""):
        try:
            reply = COMPONENTS._upgrade_route(SimpleNamespace(body={"component":"multus", "to":"v4.3.118"}))
            outcomes.put(("accepted", reply["operation"]["id"]))
        except ValueError as error:
            outcomes.put(("held", str(error)))


class CrossWorkerTests(unittest.TestCase):
    def test_simultaneous_requests_from_separate_workers_dispatch_once(self):
        ctx = multiprocessing.get_context("spawn")
        with tempfile.TemporaryDirectory() as directory:
            entered, proceed, attempts, outcomes = ctx.Event(), ctx.Event(), ctx.Value("i", 0), ctx.Queue()
            workers = [ctx.Process(target=_request_platform_change_worker,
                       args=(directory,entered,proceed,attempts,outcomes)) for _ in range(2)]
            try:
                workers[0].start()
                self.assertTrue(entered.wait(10))
                workers[1].start()
                proceed.set()
                results = sorted(outcomes.get(timeout=15) for _ in workers)
                self.assertEqual(["accepted","held"], [kind for kind, _ in results])
                self.assertIn("current platform upgrade", results[1][1])
                self.assertEqual(1, attempts.value)
            finally:
                proceed.set()
                for worker in workers:
                    if worker.pid:
                        worker.join(5)
                        if worker.is_alive():
                            worker.terminate()
                            worker.join(5)


class AdmissionTests(Store):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(COMPONENTS.OPS, "DATA_DIR", VALIDATED.DATA_DIR))
        self.cluster = Cluster(self, {"distribution": "k3s", "longhorn": True},
                               node("one"), LH_VERSION_SETTING, helmchart("longhorn"))
        self.enterContext(mock.patch.object(VALIDATED, "settings", return_value={"platform":"validated", "host":"validated"}))
        self.source = entry(parts={"k3s":"v1.31.12+k3s1", "longhorn":"v1.8.1"})
        self.dest = entry(parts={**self.source["parts"], "longhorn":"v1.8.2"}, parents=[self.source])
        self.review = {"source_id": self.source["id"], "target_id": self.dest["id"]}
        self.answer = signed(newer(combinations=[self.source, self.dest]))
        VALIDATED.tick(now=T)

    def row(self):
        return next(r for r in COMPONENTS.report()["components"] if r["id"] == "longhorn")

    def test_admin_write_rechecks_and_accepts_only_the_signed_edge(self):
        with mock.patch.object(LIVE, "current", return_value=self.source), mock.patch.object(LIVE, "host_reader") as host:
            row = self.row()
            self.assertEqual(self.dest["id"], row["tested_upgrade"]["combination"])
            self.assertEqual("v1.8.2", row["next"])
            self.assertEqual("v1.8.2", COMPONENTS.upgrade("longhorn", "v1.8.2", self.review)["to"])
            self.assertEqual([False, True], [call.args[0] for call in host.call_args_list])

    def test_stale_or_missing_review_cannot_apply(self):
        with mock.patch.object(LIVE, "current", return_value=self.source):
            for stale in ({}, self.review | {"source_id": "old"}, self.review | {"target_id": "old"}):
                with self.subTest(stale=stale), self.assertRaisesRegex(ValueError, "differs from the review"):
                    COMPONENTS.upgrade("longhorn", "v1.8.2", stale)
        self.assertFalse(self.cluster.helm_calls)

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
                COMPONENTS._upgrade_route(SimpleNamespace(body={"component":"longhorn", "to":"v1.8.2", **self.review}))
        self.assertEqual([], self.cluster.helm_calls)

    def test_lost_dispatch_reply_has_one_durable_job_and_second_request_never_resends(self):
        request = SimpleNamespace(body={"component":"longhorn", "to":"v1.8.2", **self.review})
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

    def test_ready_macvtap_with_a_bare_or_foreign_image_is_not_a_version_observation(self):
        ds = {"metadata":{"name":"macvtap-cni","namespace":"kube-system","generation":1},
              "status":{"desiredNumberScheduled":1,"updatedNumberScheduled":1,"numberReady":1,"observedGeneration":1},
              "spec":{"template":{"spec":{"containers":[{"name":"macvtap-cni","image":"v0.13.2"}]}}}}
        self.api["/apis/apps/v1/daemonsets"]["items"].append(ds)
        with self.assertRaisesRegex(ValueError, "macvtap version"):
            self.spec()
        ds["spec"]["template"]["spec"]["containers"][0]["image"] = "quay.io/kubevirt/macvtap-cni:v0.13.2"
        self.assertEqual("v0.13.2", self.spec()["parts"]["macvtap"])

    def test_same_name_chart_from_another_repository_cannot_verify_a_combination(self):
        chart = {"spec":{"repo":"https://elsewhere.example","chart":"rke2-multus"}}
        with self.assertRaisesRegex(ValueError, "upstream repository"):
            LIVE._helm(self.read, "multus", [], chart)

    def test_chart_software_override_blocks_even_when_chart_version_is_unchanged(self):
        defaults = {"image":{"repository":"upstream","tag":"tested"}}
        self.assertTrue(LIVE._image_override({"image":{"tag":"custom"}}, defaults))
        self.assertTrue(LIVE._image_override({"global":{"systemDefaultRegistry":"somewhere.test"}}, {}))
        self.assertFalse(LIVE._image_override({"image":{"tag":"tested"}, "imagePullSecrets":["guest"]}, defaults))

    def test_image_release_label_must_match_the_actual_build(self):
        with mock.patch.dict(LIVE.os.environ, {"HOMESTEAD_VERSION":"0.0.0"}):
            with self.assertRaisesRegex(ValueError, "different release"):
                self.spec()


if __name__ == "__main__":
    unittest.main()
