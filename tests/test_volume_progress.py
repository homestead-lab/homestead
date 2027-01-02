import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import server
import homestead_storage as STORAGE


def engine(volume, rebuild=None, restore=None):
    return {"metadata": {"name": f"{volume}-e-0", "labels": {"longhornvolume": volume}},
            "spec": {"volumeName": volume},
            "status": {"rebuildStatus": rebuild or {}, "restoreStatus": restore or {}}}


def lh_volume(name, **status):
    return {"metadata": {"name": name},
            "spec": {"size": str(10 * 1024**3), "numberOfReplicas": 3},
            "status": {"state": "attached", "robustness": "degraded",
                       "kubernetesStatus": {"namespace": "lab", "pvcName": name}, **status}}


class EngineProgressTests(unittest.TestCase):
    """How far a rebuild or restore has got lives on Longhorn's engine, not
    the volume, so Volumes showed "degraded" with no idea of when it ends."""

    def test_existing_snapshots_do_not_look_like_pending_creation(self):
        def snap(status, **meta):
            return {"spec": {"volume": "db", "createSnapshot": True}, "status": status, "metadata": meta}
        self.assertEqual({"db": {"create": 1, "cleanup": 1}}, STORAGE._pending_snapshots([
            snap({}), snap({"readyToUse": True}), snap({"creationTime": "2026-12-06T00:00:00Z"}),
            snap({"error": "failed"}), snap({"readyToUse": True}, deletionTimestamp="now")]))

    def test_a_rebuild_reports_its_slowest_replica(self):
        progress = STORAGE._engine_progress([engine("pvc-a", rebuild={
            "tcp://10.0.0.1:10000": {"isRebuilding": True, "progress": 72},
            "tcp://10.0.0.2:10000": {"isRebuilding": True, "progress": 35},
            "tcp://10.0.0.3:10000": {"isRebuilding": False, "progress": 0}})])

        self.assertEqual({"pct": 35, "replicas": 2, "error": ""}, progress["pvc-a"]["rebuild"])

    def test_a_restore_reports_its_progress(self):
        progress = STORAGE._engine_progress([engine("pvc-b", restore={
            "tcp://10.0.0.1:10000": {"isRestoring": True, "progress": 41},
            "tcp://10.0.0.2:10000": {"isRestoring": True, "progress": 44}})])

        self.assertEqual({"pct": 41, "error": ""}, progress["pvc-b"]["restore"])

    def test_external_merge_shares_the_volume_with_a_rebuild(self):
        row = engine("pvc-a", rebuild={"r1": {"isRebuilding": True, "progress": 11}})
        samples = {"r1": {"isPurging": True, "progress": 64},
                   "r2": {"isPurging": True, "progress": 42}, "missing": None}
        row["status"]["purgeStatus"] = samples
        progress = STORAGE._engine_progress([row])["pvc-a"]
        self.assertEqual(42, progress["snapshot_cleanup"]["percent"])
        self.assertEqual(11, progress["rebuild"]["pct"])
        for key in ("r1", "r2"):
            samples[key]["isPurging"] = False
        self.assertNotIn("snapshot_cleanup", STORAGE._engine_progress([row])["pvc-a"])

    def test_a_failed_restore_says_why(self):
        progress = STORAGE._engine_progress([engine("pvc-c", restore={
            "tcp://10.0.0.1:10000": {"isRestoring": False, "progress": 12,
                                     "error": "backup target unreachable"}})])

        self.assertEqual("backup target unreachable", progress["pvc-c"]["restore"]["error"])

    def test_finished_work_leaves_nothing_behind(self):
        progress = STORAGE._engine_progress([engine("pvc-d",
            rebuild={"tcp://10.0.0.1:10000": {"isRebuilding": False, "progress": 100}},
            restore={"tcp://10.0.0.1:10000": {"isRestoring": False, "progress": 100,
                                              "lastRestored": "backup-1"}})])

        self.assertEqual({}, progress)


class VolumesListTests(unittest.TestCase):
    def setUp(self):
        # STORAGE reads the cluster through server.py's client in these tests.
        for name in ("kget", "ksend"):
            self.addCleanup(setattr, STORAGE, name, getattr(STORAGE, name))
            setattr(STORAGE, name, lambda *a, _name=name, **k: getattr(server.KUBE_HELPERS, _name)(*a, **k))
        self._kget = server.KUBE_HELPERS.kget

    def tearDown(self):
        server.KUBE_HELPERS.kget = self._kget

    def serve(self, volumes, engines, snapshots=None, replicas=None):
        def kget(path):
            if path.endswith("/replicas") and replicas is not None:
                return {"items": replicas}
            if path.endswith("/volumes"):
                return {"items": volumes}
            if path.endswith("/engines"):
                return {"items": engines}
            if path.endswith("/snapshots") and snapshots is not None:
                return snapshots
            return {"items": []}
        server.KUBE_HELPERS.kget = kget
        return {row["name"]: row for row in STORAGE.get_volumes()}

    def test_only_a_requested_incomplete_target_reports_waiting(self):
        vol = lh_volume("disk")
        eng = engine("disk")
        eng["status"].update(currentState="running", replicaModeMap={"source": "RW"})
        source = {"metadata": {"name": "source"}, "spec": {"volumeName": "disk", "nodeID": "one", "healthyAt": "then"},
                  "status": {"currentState": "running"}}
        target = {"metadata": {"name": "target"}, "status": {"currentState": "stopped"},
                  "spec": {"volumeName": "disk", "nodeID": "two", "active": True, "desireState": "running"}}
        def waiting(**changes):
            replica = dict(target, spec=dict(target["spec"], **changes))
            return self.serve([vol], [eng], replicas=[source, replica])["disk"]["rebuild_waiting"]
        self.assertEqual(["two"], waiting())
        for change in (dict(failedAt="now"), dict(active=False), dict(healthyAt="now"), dict(desireState="stopped")):
            self.assertFalse(waiting(**change))
        eng["status"]["rebuildStatus"] = {"target": {"isRebuilding": True}}
        self.assertFalse(waiting())
        eng["status"]["rebuildStatus"] = {}
        vol["status"]["conditions"] = [{"type": "Scheduled", "status": "False"}]
        self.assertFalse(waiting())

    def test_degraded_during_cleanup_is_not_already_transferring(self):
        eng = engine("disk")
        eng["status"].update(currentState="running", replicaModeMap={"source": "RW"},
                             purgeStatus={"source": {"isPurging": True, "progress": 21}})
        target = {"metadata": {"name": "target"}, "status": {"currentState": "running"},
                  "spec": {"volumeName": "disk", "nodeID": "two", "active": True, "lastFailedAt": "then",
                           "rebuildRetryCount": 3, "desireState": "running"}}
        row = self.serve([lh_volume("disk")], [eng], replicas=[target])["disk"]
        self.assertIn("Snapshot cleanup", row["health_reason"])
        self.assertIsNone(row["rebuild"])
        self.assertEqual(21, row["snapshot_cleanup"]["percent"])
        self.assertEqual("then", row["copies"][0]["last_failed_at"])
        self.assertEqual(3, row["copies"][0]["retry_count"])
        eng["status"].pop("purgeStatus")
        self.assertNotIn("is rebuilding", self.serve([lh_volume("disk")], [eng])["disk"]["health_reason"])

    def test_snapshot_badge_counts_ready_entries_per_volume(self):
        def snap(name, **status):
            return {"metadata": {"name": name}, "spec": {"volume": "a"}, "status": status}

        deleting = snap("deleting", readyToUse=True)
        deleting["metadata"]["deletionTimestamp"] = "now"
        rows = self.serve([lh_volume("a"), lh_volume("b")], [], {"items": [
            snap("daily", readyToUse=True, userCreated=True), snap("system", readyToUse=True),
            snap("creating"), snap("removed", readyToUse=True, markRemoved=True),
            snap("failed", readyToUse=True, error="failed"), deleting]})
        self.assertEqual(2, rows["a"]["ready_snapshot_count"])
        self.assertEqual({"cleanup": 1}, rows["a"]["pending_snapshots"])
        self.assertEqual(0, rows["b"]["ready_snapshot_count"])

    def test_unread_snapshot_counts_are_not_zero(self):
        for listing in ({}, {"metadata": {"continue": "more"}, "items": []}):
            rows = self.serve([lh_volume("a")], [], listing)
            self.assertIsNone(rows["a"]["ready_snapshot_count"])

    def test_the_list_carries_rebuild_and_restore_progress(self):
        rows = self.serve(
            [lh_volume("pvc-a"), lh_volume("pvc-b", restoreRequired=True), lh_volume("pvc-c")],
            [engine("pvc-a", rebuild={"r1": {"isRebuilding": True, "progress": 63}}),
             engine("pvc-b", restore={"r1": {"isRestoring": True, "progress": 41}})])

        self.assertEqual(63, rows["pvc-a"]["rebuild"]["pct"])
        self.assertEqual(41, rows["pvc-b"]["restore"]["pct"])
        self.assertIsNone(rows["pvc-c"]["rebuild"])
        self.assertIsNone(rows["pvc-c"]["restore"])

    def test_faulted_volume_reaches_normal_list_entry_with_disk_pressure_reason(self):
        from test_salvage_blocked_alert import lhnode, replica
        disk = lhnode("node-1", {"store": ("uuid-a", False, "DiskPressure", 20, 100)})
        disk["status"]["conditions"] = [{"type": "Ready", "status": "True"}]
        disk["status"]["diskStatus"]["store"]["conditions"].append({"type": "Ready", "status": "True"})
        r = replica("pvc-data", "node-1", "uuid-a", failed=True)
        r["metadata"] = {"name": "real-replica"}
        data = {"replicas": {"items": [r]}, "volumes": {"items": [lh_volume("pvc-data", state="detached", robustness="faulted")]},
                "nodes": {"items": [disk]}, "storage-minimal-available-percentage": {"value": "25"}}
        server.KUBE_HELPERS.kget = lambda path: data.get(path.rsplit("/", 1)[-1], {"items": []})
        row, = STORAGE.get_volumes()
        self.assertIn("5.1 GiB more", row["recovery_block"]["detail"])
        partial = replica("pvc-data", "node-2", "uuid-b", healthy=False, failed=True)
        partial["metadata"] = {"name": "incomplete-rebuild"}
        data["replicas"]["items"].append(partial)
        row, = STORAGE.get_volumes()
        self.assertIn("5.1 GiB more", row["recovery_block"]["detail"])
        disk["status"]["diskStatus"]["store"]["conditions"][0]["status"] = "True"
        row, = STORAGE.get_volumes()
        self.assertIsNone(row["recovery_block"])

    def test_current_attempt_keeps_the_last_failure_until_recovery(self):
        from unittest.mock import patch
        from homestead_rebuild_failures import SHARED
        vol = lh_volume("pvc-a", lastDegradedAt="2026-10-28T03:00:00Z")
        eng = engine("pvc-a", rebuild={"target": {"isRebuilding": True, "progress": 7}})
        eng["metadata"]["uid"] = "engine-1"
        record = {"engine": "engine-1", "count": 2, "first": 1793156410, "last": 1793156490,
                  "reason": "read volume-snap-example.img: input/output error"}
        copies = {"pvc-a": [{"node": "source", "disk": "sda", "whole": True},
                            {"node": "target", "disk": "sda", "whole": False, "rebuilding": True}]}
        probes = {host: {"disks": [{"name": "sda", "smart": {"available": True, "pending": pending}}]}
                  for host, pending in (("source", 1), ("target", 7))}
        with (patch.object(SHARED, "read_json", return_value={"event-1": record}),
              patch.object(STORAGE, "volume_copies", return_value=copies),
              patch.object(STORAGE.NODES, "node_temps", return_value=probes),
              patch.object(STORAGE.NODES, "get_app_settings", return_value={})):
            row = self.serve([vol], [eng])["pvc-a"]
            self.assertEqual(2, row["rebuild_failure"]["count"])
            self.assertEqual("pvc-a is rebuilding on target. Its only complete copy is on source/sda, "
                             "which reports 1 pending sector.", row["rebuild_failure"]["headline"])
            self.assertIn("New attempt · 7% complete", row["health_reason"])
            self.assertIn("2 rebuild issues", row["rebuild_failure"]["history"])
            self.assertIn("Preserve the snapshot chain", row["health_reason"])
            self.assertEqual(7, row["rebuild"]["pct"])
            self.assertIn("input/output error", row["health_reason"])
            vol["status"]["robustness"] = "healthy"
            self.assertIsNone(self.serve([vol], [eng])["pvc-a"]["rebuild_failure"])

    def test_a_restore_not_yet_on_the_engine_still_shows(self):
        rows = self.serve([lh_volume("pvc-b", restoreRequired=True)], [])

        self.assertEqual({"pct": 0, "error": ""}, rows["pvc-b"]["restore"])

    def test_a_standby_volume_is_not_a_restore_in_progress(self):
        """A disaster-recovery standby keeps restoreRequired for good."""
        rows = self.serve([lh_volume("pvc-dr", restoreRequired=True, isStandby=True)], [])

        self.assertIsNone(rows["pvc-dr"]["restore"])

    def test_a_degraded_volume_says_since_when(self):
        """Longhorn's lastDegradedAt is the repairing grace's clock (#941):
        it survives a Homestead restart, which a first sighting would not."""
        rows = self.serve([lh_volume("pvc-a", lastDegradedAt="2026-10-28T03:00:00Z"),
                           lh_volume("pvc-b", robustness="healthy", lastDegradedAt="")], [])

        self.assertEqual(1793156400, rows["pvc-a"]["degraded_since"])
        self.assertIsNone(rows["pvc-b"]["degraded_since"])

    def test_volumes_are_listed_when_engines_cannot_be_read(self):
        def kget(path):
            if path.endswith("/engines"):
                raise PermissionError("forbidden")
            if path.endswith("/replicas"):
                return {"items": [{"metadata": {"name": "copy"}, "spec": {"volumeName": "pvc-a", "nodeID": "host"},
                                   "status": {"currentState": "running"}}]}
            return {"items": [lh_volume("pvc-a")] if path.endswith("/volumes") else []}
        server.KUBE_HELPERS.kget = kget

        rows = STORAGE.get_volumes()

        self.assertEqual(["pvc-a"], [row["name"] for row in rows])
        self.assertIsNone(rows[0]["rebuild"])
        copy, = rows[0]["copies"]
        self.assertFalse(copy["healthy"] or copy["whole"])
        self.assertEqual("unknown", copy["state"])


if __name__ == "__main__":
    unittest.main()
