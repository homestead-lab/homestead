"""No real disks or API server. Every destructive path must pass the same checks."""
from contextlib import nullcontext
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_replica_cleanup as C
import homestead_power_jobs as POWER
import homestead_lhrebuild as REBUILD

UID = "12345678-0000-1234-5678-abcdef123456"
VOL = "pvc-" + UID
DIR = VOL + "-01234567"
READY = [{"type": "Ready", "status": "True"}]


def obj(name, spec, status):
    return {"metadata": {"name": name, "uid": name + "-uid", "resourceVersion": "7",
                         "creationTimestamp": "2020-11-11T00:00:00Z"}, "spec": spec, "status": status}


class Cleanup(unittest.TestCase):
    def setUp(self):
        self.o = obj("orphan", {"nodeID": "a", "orphanType": "replica", "parameters": {
            "DiskName": "hdd", "DiskPath": "/mnt/disk", "DiskUUID": "a-disk", "DataName": DIR,
            "DiskType": "filesystem"}}, {"ownerID": "a", "conditions": [
                {"type": "DataCleanable", "status": "True"}, {"type": "Error", "status": "False"}]})
        self.nodes = [obj(n, {"disks": {"hdd": {"path": "/mnt/disk"}}}, {"conditions": READY,
                          "diskStatus": {"hdd": {"conditions": READY, "diskUUID": n + "-disk"}}}) for n in "abc"]
        self.v = obj(VOL, {"dataEngine": "v1", "numberOfReplicas": 2}, {"state": "attached",
            "robustness": "healthy", "kubernetesStatus": {"namespace": "lab", "pvcName": "media"}})
        self.rs = [obj(n, {"nodeID": n, "diskID": n + "-disk", "diskPath": "/mnt/disk",
            "volumeName": VOL, "dataDirectoryName": VOL + "-" + n * 8, "healthyAt": "then",
            "active": True, "engineName": "engine"}, {"currentState": "running"}) for n in "bc"]
        self.engine = obj("engine", {"volumeName": VOL}, {"currentState": "running",
            "replicaModeMap": {"b": "RW", "c": "RW"}})
        self.pvc = obj("media", {"volumeName": VOL}, {"phase": "Bound"})
        self.pvc["metadata"]["uid"] = UID
        self.pv = obj(VOL, {"claimRef": {"name": "media", "namespace": "lab", "uid": UID},
            "csi": {"volumeHandle": VOL, "driver": "driver.longhorn.io"}}, {"phase": "Bound"})
        self.data = {C.LH + k: {"items": v} for k, v in {"orphans": [self.o], "volumes": [self.v],
            "replicas": self.rs, "engines": [self.engine], "nodes": self.nodes}.items()}
        self.data["/api/v1/persistentvolumes/" + VOL] = self.pv
        self.data["/api/v1/namespaces/lab/persistentvolumeclaims/media"] = self.pvc
        self.data["/api/v1/nodes"] = {"items": self.nodes}
        self.audit = self.enterContext(patch.object(C.AUDIT, "emit"))
        self.send = Mock()
        self.read = self.data.__getitem__
        self.enterContext(patch.object(C.GUARD, "volume", side_effect=lambda *_: nullcontext()))
        self.jobs = self.enterContext(patch.object(C.OPS, "stored", return_value=[]))
        C._seen.clear()
        self.addCleanup(C._seen.clear)

    def plan(self):
        row, = C.handle({"node": "a"}, self.read, self.send)["rows"]
        self.assertEqual("lab/media", row["claim"])
        self.assertNotIn("why", row)
        return {"node": "a", "confirm": True, "records": [row]}

    def test_manual_fenced_deletion_and_admin_routes(self):
        plan = self.plan()
        self.send.assert_not_called()
        for path in ("replica-cleanup", "replica-cleanup/setting"):
            self.assertEqual("admin", REBUILD.ROUTES[("POST", "/api/longhorn/" + path)][0])
        self.assertEqual({"requested": 1}, C.handle(plan, self.read, self.send))
        self.assertEqual("review", self.audit.call_args.args[0]["via"])
        self.send.assert_called_once_with("DELETE", C.DRAIN.ORPHANS + "/orphan",
            {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": "orphan-uid", "resourceVersion": "7"}})

    def test_never_deletes_after_ambiguity_or_identity_change(self):
        plan = self.plan()
        for d, key, value in [
            (self.engine["status"], "purgeStatus", {"copy": {"isPurging": True}}),
            (self.engine["status"], "backupStatus", {"copy": {"state": "in_progress"}}),
            (self.engine["status"], "rebuildStatus", {"copy": {"isRebuilding": True}}),
            (self.nodes[0]["status"], "conditions", []),
            (self.v["spec"], "numberOfReplicas", 3), (self.v["spec"], "numberOfReplicas", 1),
            (self.v["status"], "robustness", "degraded"), (self.v["status"], "state", "detached"),
            (self.pvc["metadata"], "uid", "different"), (self.pv["spec"]["csi"], "volumeHandle", "other"),
            (self.o["metadata"], "resourceVersion", "8"), (self.o["metadata"], "uid", "another"),
            (self.o["metadata"], "creationTimestamp", "2099-11-11T00:00:00Z"),
            (self.o["status"]["conditions"][0], "status", "False"),
            (self.o["spec"], "orphanType", "replica-instance"), (self.o["spec"]["parameters"], "DiskUUID", "b-disk"),
            (self.o["spec"]["parameters"], "DataName", "../" + DIR),
            (self.rs[0]["spec"], "dataDirectoryName", DIR), (self.rs[0]["metadata"], "uid", "new"),
            (self.rs[0]["spec"], "nodeID", "c"), (self.rs[0]["spec"], "failedAt", "now"),
            (self.engine["status"]["replicaModeMap"], "b", "WO"), (plan, "confirm", False)]:
            with self.subTest(key=key, value=value), patch.dict(d, {key: value}):
                with self.assertRaises(ValueError):
                    C.handle(plan, self.read, self.send)
        self.jobs.return_value = [{"status": "running"}]
        with self.assertRaises(ValueError):
            C.handle(plan, self.read, self.send)
        self.send.assert_not_called()

    def test_partial_inventory_blocks_both_paths(self):
        plan = self.plan()
        self.data[C.LH + "replicas"]["metadata"] = {"continue": "cut"}
        with self.assertRaises(C.KUBE.Incomplete):
            C.handle(plan, self.read, self.send)
        with self.assertRaises(C.KUBE.Incomplete):
            C.tick(self.read, self.send, lambda: True)
        self.send.assert_not_called()

    def test_auto_cleanup_resets_on_health_loss_or_leader_gap(self):
        for t in range(0, 900, 60):
            C.tick(self.read, self.send, lambda: True, now=t)
        with patch.dict(self.v["status"], robustness="degraded"):
            C.tick(self.read, self.send, lambda: True, now=900)
        C.tick(self.read, self.send, lambda: True, now=960)
        C.tick(self.read, self.send, lambda: False, now=1020)
        C.tick(self.read, self.send, lambda: True, now=1080)
        for t in range(2100, 3000, 60):
            C.tick(self.read, self.send, lambda: True, now=t)
        self.send.assert_not_called()
        C.tick(self.read, self.send, lambda: True, now=3000)
        self.send.assert_called_once()
        self.assertEqual("leader", self.audit.call_args.args[0]["via"])

    def test_cleanup_must_be_enabled_explicitly(self):
        import homestead_app_settings as settings
        self.assertFalse(settings.validate({})["longhorn"]["cleanup_verified_replicas"])
        with self.assertRaises(ValueError):
            settings.validate({"longhorn": {"cleanup_verified_replicas": "false"}})
        with patch.object(REBUILD, "app_settings", return_value={"longhorn": {"cleanup_verified_replicas": True}}):
            self.assertTrue(REBUILD.cleanup_enabled())

    def test_upgrade_explains_data_without_telling_people_to_tick_a_restart(self):
        rows = C.DRAIN._orphan_rows("a", [self.o], {})
        check, = POWER._drain_parts(rows)
        self.assertEqual("drain-replica-data", check["kind"])
        self.assertNotIn("Tick", check["clears"])
        self.assertNotIn(DIR, str(check))
