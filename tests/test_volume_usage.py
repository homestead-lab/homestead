import copy
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_kube as K
import homestead_kubelet_stats as KSTATS
import homestead_volume_usage as usage
import server
import homestead_storage as STORAGE
from fakes.kube import Kube

GIB = 1024 ** 3
STAMP = "2026-09-26T19:00:00Z"
NOW = usage.timestamp(STAMP)
KEY = ("lab", "recordings")
SUMMARY = "/api/v1/nodes/node1/proxy/stats/summary"


class Scene:
    """What the cluster holds for a pod's volume; collect() puts the pods on a
    fresh shared fake API (tests/fakes/kube.py) and the kubelet's summary
    where the proxy path answers it."""

    def __init__(self):
        self.claims = {KEY: {"metadata": {"uid": "claim-1", "creationTimestamp": "2026-09-25T00:00:00Z"},
                             "spec": {"volumeName": "pvc-1"}}}
        self.pods = {"items": [{"metadata": {"uid": "pod-1", "namespace": "lab", "creationTimestamp": STAMP},
                                "spec": {"nodeName": "node1", "volumes": [{"persistentVolumeClaim": {"claimName": "recordings"}}]},
                                "status": {"phase": "Running"}}]}
        self.sample = {"pvcRef": {"namespace": "lab", "name": "recordings"}, "time": STAMP,
                       "usedBytes": 180 * GIB, "capacityBytes": 196 * GIB}
        self.summary = {"pods": [{"podRef": {"uid": "pod-1"}, "volume": [self.sample]}]}
        self.calls = []
        self.unreachable = ()

    def collect(self):
        def timed_out(method, path, body):
            raise TimeoutError()

        def get(path, **kw):
            self.calls.append((path, kw))
            return K.kget(path, **kw)
        pods = [{"apiVersion": "v1", "kind": "Pod", **pod, "metadata": dict(pod["metadata"], name=pod["metadata"]["uid"])}
                for pod in self.pods["items"]]
        with Kube(*pods) as kube:
            kube.react("GET", SUMMARY, lambda method, path, body: self.summary)
            if "metadata" in self.pods:   # a list cut short: more pods than one page
                kube.react("GET", "/api/v1/pods", lambda method, path, body: self.pods)
            for host in self.unreachable:
                kube.react("GET", f"/api/v1/nodes/{host}/proxy/stats/summary", timed_out)
            return usage.collect(get, self.claims, NOW)


class FilesystemUsageTests(unittest.TestCase):
    def setUp(self):
        # Each test's kubelet answers on its own, not from an earlier test's
        # reading (homestead_kubelet_stats keeps the last one, #976).
        KSTATS.reset()
        self.addCleanup(KSTATS.reset)

    def test_reports_filesystem_bytes_not_snapshot_footprint(self):
        c = Scene()
        result = c.collect()[KEY]
        self.assertEqual((180, 196, 91.8, "kubelet"),
                         (result["used_gb"], result["capacity_gb"], result["used_pct"], result["source"]))
        self.assertEqual(("/api/v1/nodes/node1/proxy/stats/summary", {"timeout": KSTATS.TIMEOUT}), c.calls[-1])

    def test_empty_filesystem_is_a_real_zero(self):
        c = Scene()
        c.sample["usedBytes"] = 0
        self.assertEqual(0, c.collect()[KEY]["used_pct"])

    def test_invalid_and_missing_values_are_unknown_not_clamped(self):
        for field, value in [("usedBytes", -1), ("usedBytes", 197 * GIB), ("usedBytes", True),
                             ("usedBytes", None), ("usedBytes", float("nan")), ("usedBytes", "123"),
                             ("capacityBytes", 0), ("capacityBytes", float("inf")), ("capacityBytes", None)]:
            with self.subTest(field=field, value=value):
                c = Scene()
                c.sample[field] = value
                self.assertEqual({}, c.collect())

    def test_stale_future_missing_and_unzoned_samples_are_unknown(self):
        for stamp in [None, "invalid", "2026-09-26T18:57:59Z", "2026-09-26T19:00:06Z", "2026-09-26T19:00:00"]:
            with self.subTest(stamp=stamp):
                c = Scene()
                c.sample["time"] = stamp
                self.assertEqual({}, c.collect())

    def test_matches_live_pod_identity_and_claim_namespace(self):
        c = Scene()
        c.summary["pods"][0]["podRef"]["uid"] = "old-pod"
        self.assertEqual({}, c.collect())
        c.summary["pods"][0]["podRef"]["uid"] = "pod-1"
        c.sample["pvcRef"]["namespace"] = "elsewhere"
        self.assertEqual({}, c.collect())

    def test_inactive_raw_block_and_replaced_claims_are_not_measured(self):
        for change in ("stopped", "block", "replacement", "no-pod-timestamp"):
            with self.subTest(change=change):
                c = Scene()
                if change == "stopped":
                    c.pods["items"][0]["status"]["phase"] = "Succeeded"
                elif change == "block":
                    c.claims[KEY]["spec"]["volumeMode"] = "Block"
                elif change == "replacement":
                    c.claims[KEY]["metadata"]["creationTimestamp"] = "2026-09-26T19:00:01Z"
                else:
                    c.pods["items"][0]["metadata"]["creationTimestamp"] = None   # the fake leaves the field out
                self.assertEqual({}, c.collect())
                self.assertEqual(1, len(c.calls))

    def test_shared_mounts_are_not_summed_and_newest_wins(self):
        c = Scene()
        second_pod = copy.deepcopy(c.pods["items"][0])
        second_pod["metadata"]["uid"] = "pod-2"
        c.pods["items"].append(second_pod)
        newer = dict(c.sample, usedBytes=175 * GIB, time="2026-09-26T19:00:01Z")
        c.summary["pods"].append({"podRef": {"uid": "pod-2"}, "volume": [newer]})
        self.assertEqual(175, c.collect()[KEY]["used_gb"])
        newer["time"] = STAMP
        self.assertEqual(180, c.collect()[KEY]["used_gb"])

    def test_unavailable_and_malformed_telemetry_stays_unknown(self):
        c = Scene()
        for response in [None, [], {}, {"pods": [None]}, {"pods": [{"podRef": None}]},
                         {"pods": [{"podRef": {"uid": "pod-1"}, "volume": [None, {"pvcRef": None}]}]},
                         {"pods": [{"podRef": {"uid": "pod-1"}, "volume": None}]}]:
            c.summary = response
            self.assertEqual({}, c.collect())
        c.pods["metadata"] = {"continue": "more"}
        self.assertEqual({}, c.collect())
        self.assertEqual({}, usage.collect(lambda *a, **kw: (_ for _ in ()).throw(PermissionError()), c.claims, NOW))

    def test_one_unreachable_node_does_not_hide_another_nodes_usage(self):
        c = Scene()
        other = copy.deepcopy(c.pods["items"][0])
        other["spec"]["nodeName"] = "offline"
        other["metadata"]["uid"] = "pod-2"
        c.pods["items"].append(other)
        c.unreachable = ("offline",)
        self.assertEqual(180, c.collect()[KEY]["used_gb"])


class VolumeUsageIntegrationTests(unittest.TestCase):
    def setUp(self):
        KSTATS.reset()
        self.addCleanup(KSTATS.reset)
        self.cluster = Scene()
        self.claim = self.cluster.claims[KEY]
        self.claim.update(apiVersion="v1", kind="PersistentVolumeClaim")
        self.claim["metadata"].update(namespace=KEY[0], name=KEY[1])
        self.volume = {"apiVersion": "longhorn.io/v1beta2", "kind": "Volume",
                       "metadata": {"namespace": "longhorn-system", "name": "pvc-1"}, "spec": {"size": str(200 * GIB)},
                       "status": {"state": "attached", "actualSize": str(292 * GIB),
                                  "kubernetesStatus": {"namespace": KEY[0], "pvcName": KEY[1]}}}
        self.metrics = {KEY: dict(used_gb=180, capacity_gb=196, used_pct=91.8, sample_at=time.time())}

    def read(self):
        self.enterContext(Kube(self.volume, self.claim))
        with patch.object(STORAGE, "kget", K.kget), patch.object(STORAGE, "claim_references", return_value={}), \
             patch.object(server.CACHE, "cached", side_effect=lambda key, ttl, fn: fn()), \
             patch.object(server.VOLUME_USAGE, "collect", return_value=self.metrics) as collect:
            return STORAGE.get_volumes()[0], collect

    def test_footprint_above_capacity_is_preserved_not_used_for_bar(self):
        row, _ = self.read()
        self.assertEqual((292, 200, 91.8, 180), (row["actual_gb"], row["size_gb"], row["used_pct"], row["filesystem"]["used_gb"]))

    def test_missing_or_stale_metrics_never_fall_back_to_footprint(self):
        for data in [{}, {KEY: dict(self.metrics[KEY], sample_at=time.time() - 121)}]:
            self.metrics = data
            row, _ = self.read()
            self.assertIsNone(row["filesystem"])
            self.assertIsNone(row["used_pct"])

    def test_detached_volume_does_not_query_or_display_metrics(self):
        self.volume["status"]["state"] = "detached"
        row, collect = self.read()
        collect.assert_not_called()
        self.assertIsNone(row["filesystem"])

    def test_replaced_claim_is_not_used_for_old_retained_volume(self):
        self.claim["spec"]["volumeName"] = "pvc-replacement"
        row, collect = self.read()
        collect.assert_not_called()
        self.assertTrue(row["unclaimed"])
        self.assertIsNone(row["filesystem"])

    def test_stopped_usage_survives_restart_and_stays_out_of_live_metrics(self):
        forecast = usage.FORECAST
        self.enterContext(patch.object(forecast, "DATA_DIR", self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(patch.object(usage, "_recent", usage.OrderedDict()))
        self.volume["metadata"].update(uid="volume-id")
        self.claim["status"] = {"phase": "Bound"}
        sample = self.metrics[KEY]
        sample.update(used_bytes=180 * GIB, capacity_bytes=196 * GIB)
        mounted, _ = self.read()
        self.assertIsNone(mounted["last_filesystem"])
        self.assertEqual("volume-id/claim-1", mounted["filesystem"]["binding"])
        forecast.observe([mounted], {})
        self.volume["status"]["state"] = "detached"
        for restart in (False, True):
            if restart:
                usage._recent.clear()
            stopped, collect = self.read()
            collect.assert_not_called()
            self.assertEqual(180, stopped["last_filesystem"]["used_gb"])
            self.assertEqual(sample["sample_at"], stopped["last_filesystem"]["sample_at"])
            self.assertIsNone(stopped["filesystem"])
            self.assertIsNone(stopped["used_pct"])
            self.assertEqual({}, forecast.series_rows([stopped], {}))
        self.volume["status"]["state"] = "attached"
        self.metrics = {}
        self.assertIsNone(self.read()[0]["last_filesystem"])

    def test_older_daily_usage_requires_both_objects_to_predate_the_reading(self):
        meta = {"name": "pvc-1", "uid": "volume-id", "creationTimestamp": "2026-09-25T00:00:00Z"}
        self.volume["metadata"].update(meta)
        self.claim["status"] = {"phase": "Bound"}
        key = usage.binding(self.volume, self.claim)
        row = dict(kind="volume", volume="pvc-1", label=KEY[1], namespace=KEY[0],
                   days={"2026-09-26": 0}, capacity=GIB)
        def last(**changes):
            return usage.last_measurement(self.volume, self.claim, key,
                                          {"volume:pvc-1": {**row, **changes}}, now=NOW)
        self.assertEqual(0, last()["used_gb"])
        for change in [dict(label="other"), dict(namespace="other"), dict(capacity=0),
                       dict(days={"2026-09-27": 1}), dict(days={"2026-05-10": 1}), dict(days={"bad": 1}),
                       dict(days={"2026-09-26": 2 * GIB}), dict(binding="different", sample_at=NOW)]:
            self.assertIsNone(last(**change))
        self.volume["metadata"]["creationTimestamp"] = STAMP
        self.assertIsNone(last())
        self.volume["metadata"].update(meta)
        self.claim["metadata"]["creationTimestamp"] = STAMP
        self.assertIsNone(last())

    def test_replaced_unbound_and_block_claims_cannot_reuse_a_saved_reading(self):
        self.enterContext(patch.object(usage, "_recent", usage.OrderedDict()))
        self.claim["status"] = {"phase": "Bound"}
        self.volume["metadata"]["uid"] = "volume-id"
        key = usage.binding(self.volume, self.claim)
        usage.remember(dict(binding=key, sample_at=NOW, used_gb=1))
        usage.remember(dict(binding=key, sample_at=NOW - 5, used_gb=3))
        self.assertEqual(1, usage.last_measurement(self.volume, self.claim, key, {}, NOW)["used_gb"])
        for meta in [self.claim["metadata"], self.volume["metadata"]]:
            with patch.dict(meta, uid="different"):
                changed = usage.binding(self.volume, self.claim)
                self.assertIsNone(usage.last_measurement(self.volume, self.claim, changed, {}, NOW))
        for section, change in [("status", {"phase":"Released"}), ("spec", {"volumeMode":"Block"}),
                                ("metadata", {"deletionTimestamp":STAMP}), ("spec", {"volumeName":"different"})]:
            with patch.dict(self.claim[section], change):
                self.assertIsNone(usage.binding(self.volume, self.claim))


class OneFilesystemsKeyTests(unittest.TestCase):
    """#986 §2: the filesystem figures are kept under one key whose value
    names the attached claims, so attach sets that come and go do not each
    leave a key behind until a restart."""

    def setUp(self):
        import homestead_routes
        self.routes = homestead_routes
        homestead_routes.forget_prefix("volume-filesystems")
        self.addCleanup(homestead_routes.forget_prefix, "volume-filesystems")

    def keys(self):
        return [k for k in self.routes._store[0] if k.startswith("volume-filesystems")]

    def read(self, uid):
        claim = {"metadata": {"uid": uid, "namespace": KEY[0], "name": KEY[1]}, "spec": {"volumeName": "pvc-1"}}
        volume = {"metadata": {"name": "pvc-1"}, "spec": {"size": str(200 * GIB)},
                  "status": {"state": "attached", "actualSize": str(20 * GIB),
                             "kubernetesStatus": {"namespace": KEY[0], "pvcName": KEY[1]}}}
        metrics = {KEY: dict(used_gb=int(uid[-1]), capacity_gb=196, used_pct=1.0, sample_at=time.time())}

        def get(path):
            if path.endswith("/volumes"):
                return {"items": [volume]}
            if path == "/api/v1/persistentvolumeclaims":
                return {"items": [claim]}
            return {"items": []}
        with patch.object(STORAGE, "kget", get), patch.object(STORAGE, "claim_references", return_value={}), \
             patch.object(server.VOLUME_USAGE, "collect", return_value=metrics) as collect:
            return STORAGE.get_volumes()[0], collect.call_count

    def test_two_attach_sets_in_a_row_leave_one_key(self):
        self.read("claim-1")
        self.read("claim-2")
        self.assertEqual(1, len(self.keys()))

    def test_a_new_attach_set_is_read_again_and_the_same_one_is_not(self):
        row, calls = self.read("claim-1")
        self.assertEqual((1, 1), (row["filesystem"]["used_gb"], calls))
        row, calls = self.read("claim-1")
        self.assertEqual((1, 0), (row["filesystem"]["used_gb"], calls))
        row, calls = self.read("claim-2")
        self.assertEqual((2, 1), (row["filesystem"]["used_gb"], calls))


if __name__ == "__main__":
    unittest.main()
