"""Run the online and frozen phases through the durable job and review routes."""
import copy
from unittest import mock

from test_storage_recovery import RecoveryFixture
from test_reclass_handoff import CopyCluster
from fakes.lhcap import hosts
import homestead_reclass as rc
import homestead_volume_recovery as volume

LH = volume.LH
DRIVER = "driver.longhorn.io"


class ManagedVolumeRecovery(RecoveryFixture):
    def setUp(self):
        with mock.patch.object(CopyCluster, "stop"):
            super().setUp()
        self.warnings = []
        c = self.cluster
        params = {"numberOfReplicas": "2", "diskSelector": "recovery"}
        sc = {"name": "new", "provisioner": DRIVER, "parameters": params, "replicas": 2}
        self.patch(rc, "storage_classes", return_value=[sc])
        self.patch(rc, "capacity", return_value=hosts(80, 80))
        c.objects["/apis/storage.k8s.io/v1/storageclasses/new"] = {
            "metadata": {"name": "new", "uid": "class-new", "resourceVersion": "1"}, "apiVersion": "storage.k8s.io/v1",
            "kind": "StorageClass", "reclaimPolicy": "Delete", "provisioner": DRIVER, "parameters": params}
        self.original = "/api/v1/namespaces/lab/persistentvolumeclaims/data"
        self.app = "/apis/apps/v1/namespaces/lab/deployments/app"
        c.objects[self.original]["spec"]["accessModes"] = ["ReadWriteMany"]
        real_bind = c.bind_volume
        def bind(name, pv):
            real_bind(name, pv)
            c.objects["/api/v1/persistentvolumes/" + pv]["spec"]["csi"] = {"driver": DRIVER, "volumeHandle": pv}
        c.bind_volume = bind
        bind("data", "pv-data")
        self.nodes = [self.node("a", False), self.node("b", True), self.node("c", True)]
        self.dest = [self.replica(n, "pv-copy") for n in ("b", "c")]
        self.modes = {"b": "RW", "c": "RW"}
        self.volume_status = {"state":"attached","robustness":"healthy"}
        self.patch(rc, "kget", side_effect=self.read)
        result = rc.plan("lab", "data", "new", capture=True, recovery=True)
        self.assertTrue(result["ok"], result["blockers"])
        c.item["ref"].update(storage_protocol=2, handoff_phase="seed", recovery_disks=result["source_disks"],
                recovery_copies=2, recovery_targets=result["eligible_disks"], claim_spec={"accessModes":["ReadWriteMany"], "volumeMode":"Filesystem"},
                copy_claims={"data":result["_source_binding"]}, review_fences=result["_fences"], consumers=result["consumers"])
        c.checkpoint(c.item)
        self.save()

    def patch(self, target, name, **kwargs):
        p = mock.patch.object(target, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    @staticmethod
    def node(name, eligible):
        conditions = [{"type": t, "status": "True"} for t in ("Ready", "Schedulable")]
        return {"metadata":{"name": name}, "spec":{"allowScheduling":True, "disks":{
            "hdd":{"allowScheduling":True,"tags":["recovery"] if eligible else []}}},
            "status":{"conditions":conditions, "diskStatus":{"hdd":{"diskUUID":name,
            "storageScheduled":0, "storageMaximum":100 * rc.GiB, "storageAvailable":80 * rc.GiB, "conditions":conditions}}}}

    @staticmethod
    def replica(name, handle):
        return {"metadata":{"name": name}, "spec":{"volumeName": handle, "diskID":name, "nodeID":name,
                "healthyAt":"2026-01-01", "active":True}, "status":{"currentState":"running"}}

    def read(self, path):
        if path == LH + "/nodes":
            return {"items":copy.deepcopy(self.nodes)}
        if path == LH + "/settings/storage-over-provisioning-percentage":
            return {"value":"100"}
        if path == LH + "/settings/storage-minimal-available-percentage":
            return {"value":"20"}
        if path.startswith(LH + "/replicas?"):
            rows = [self.replica("a", "pv-data")] if path.endswith("pv-data") else self.dest
            return {"items":copy.deepcopy(rows)}
        if path.startswith(LH + "/engines?"):
            return {"items":[{"spec":{"volumeName":"pv-copy"}, "status":{"currentState":"running","replicaModeMap":self.modes}}]}
        if path.startswith(LH + "/volumes/"):
            return {"metadata":{"name":path.rsplit("/", 1)[1]}, "spec":{"numberOfReplicas":2},
                    "status":self.volume_status}
        if path == LH + "/volumes":
            return {"items":[]}
        return self.cluster.read(path)

    def seed(self):
        self.assertEqual(12, self.poll()[1])
        self.assertEqual(20, self.poll()[1])
        c = self.cluster
        job = c.objects["/apis/batch/v1/namespaces/lab/jobs/data-copy-job-seed"]
        podspec = job["spec"]["template"]["spec"]
        self.assertTrue(podspec["volumes"][0]["persistentVolumeClaim"]["readOnly"])
        self.assertTrue(podspec["containers"][0]["volumeMounts"][0]["readOnly"])
        job["status"] = {"conditions":[{"type":"Complete","status":"True"}]}
        path = c.add("v1","pods","seed-pod","Pod",copy.deepcopy(podspec))
        c.objects[path]["metadata"]["ownerReferences"] = [{"kind":"Job","controller":True,"uid":job["metadata"]["uid"]}]
        c.objects[path]["status"] = {"phase":"Succeeded"}
        with mock.patch.object(rc, "ktext", return_value="==> seeded\n"):
            self.assertEqual(40, self.poll()[1])
        self.assertEqual(1, c.objects[self.app]["spec"]["replicas"])
        self.assertTrue(self.load()["ref"]["awaiting_cutover"])
        self.assertNotIn("copy_verified", self.load()["ref"])

    def test_full_recovery_requires_second_review_and_keeps_original_volume(self):
        self.seed()
        meta = self.cluster.objects[self.original]["metadata"]
        meta.update(labels={"backup": "daily"}, annotations={"example.org/team":"media", "pv.kubernetes.io/bind-completed":"yes"})
        meta["resourceVersion"] = "2"
        before = len(self.cluster.sent)
        self.poll()
        self.assertEqual(before, len(self.cluster.sent))
        self.act("continue")
        self.assertEqual(1, self.cluster.objects[self.app]["spec"]["replicas"])
        self.assertEqual(5, self.poll()[1])
        self.assertEqual(0, self.cluster.objects[self.app]["spec"]["replicas"])
        self.assertEqual(20, self.poll()[1])
        self.cluster.complete()
        self.assertEqual(75, self.poll()[1])
        self.assertTrue(self.load()["ref"]["copy_verified"])
        for _ in range(20):
            outcome = self.poll()
            self.assertNotEqual("failed", outcome[0], outcome)
            if self.load()["ref"]["handoff_phase"] == "restart":
                break
        replacement = self.cluster.objects[self.original]
        self.assertEqual("pv-copy", replacement["spec"]["volumeName"])
        self.assertEqual({"backup": "daily"}, replacement["metadata"]["labels"])
        self.assertEqual({"example.org/team":"media"}, replacement["metadata"]["annotations"])
        self.assertEqual("Retain", self.cluster.objects["/api/v1/persistentvolumes/pv-data"]["spec"]["persistentVolumeReclaimPolicy"])
        self.modes["b"] = "WO"
        self.assertEqual("failed", self.poll()[0])
        self.assertEqual(0, self.cluster.objects[self.app]["spec"]["replicas"])
        self.modes["b"] = "RW"
        self.act("finish")
        self.assertEqual(93, self.poll()[1])
        app = self.cluster.objects[self.app]
        app["status"] = {"observedGeneration":app["metadata"]["generation"], "replicas":1,
                         "updatedReplicas":1, "readyReplicas":1, "availableReplicas":1}
        self.assertEqual("succeeded", self.poll()[0])

    def test_detached_replacement_must_have_two_safe_copies(self):
        self.seed()
        self.volume_status.update(state="detached", robustness="unknown")
        for replica in self.dest:
            replica["status"]["currentState"] = "stopped"
        self.assertTrue(self.preview()["plan"]["can_continue"])
        for changes in ({"active":False}, {"evictionRequested":True}, {"lastFailedAt":"2026-12-10T01:00:00Z"}):
            with self.subTest(changes=changes), mock.patch.dict(self.dest[0]["spec"], changes):
                self.assertFalse(self.preview()["plan"]["can_continue"])
        self.volume_status["robustness"] = "faulted"
        self.assertFalse(self.preview()["plan"]["can_continue"])

    def test_rollback_while_waiting_for_cutover_keeps_source_online(self):
        self.seed()
        del self.cluster.objects["/apis/batch/v1/namespaces/lab/jobs/data-copy-job-seed"]
        self.dest[0]["spec"]["diskID"] = "unexpected"
        preview = self.preview()
        self.assertFalse(preview["plan"]["can_continue"])
        self.assertTrue(preview["plan"]["can_rollback"])
        self.act("rollback", preview)
        for _ in range(16):
            status, _, message = self.poll()
            self.assertNotEqual("failed", status, message)
            if status == "cancelled":
                break
        self.assertEqual("cancelled", status)
        self.assertEqual(1, self.cluster.objects[self.app]["spec"]["replicas"])
        self.assertEqual("pv-data", self.cluster.objects[self.original]["spec"]["volumeName"])

    def test_writers_changing_after_approval_require_fresh_review(self):
        self.seed()
        self.act("continue")
        self.cluster.objects[self.app]["metadata"]["resourceVersion"] = "2"
        self.assertEqual(40, self.poll()[1])
        self.assertTrue(self.load()["ref"]["awaiting_cutover"])
        self.assertEqual(1, self.cluster.objects[self.app]["spec"]["replicas"])

    def test_destination_placement_and_failed_final_verify_preserve_claim(self):
        self.seed()
        before = self.preview()
        self.modes["b"] = "WO"
        self.assertFalse(self.preview()["plan"]["can_continue"])
        with self.assertRaises(ValueError):
            self.act("continue", before)
        self.modes["b"] = "RW"
        self.act("continue")
        self.poll(); self.poll()
        self.cluster.complete()
        with mock.patch.object(rc, "ktext", return_value="==> copied files differ"):
            self.assertEqual("failed", self.poll()[0])
        self.assertEqual("pv-data", self.cluster.objects[self.original]["spec"]["volumeName"])
        self.assertNotIn("copy_verified", self.load()["ref"])

    def test_refuse_overlapping_disks_and_insufficient_headroom(self):
        self.nodes[0]["spec"]["disks"]["hdd"]["tags"] = ["recovery"]
        def plan():
            return rc.plan("lab","data","new",capture=True,recovery=True)
        self.assertIn("original replica disk", " ".join(plan()["blockers"]))
        self.nodes[0]["spec"]["disks"]["hdd"]["tags"] = []
        self.nodes[1]["status"]["diskStatus"]["hdd"]["storageAvailable"] = 22 * rc.GiB
        self.assertIn("above the disk reserve", " ".join(plan()["blockers"]))
        self.dest[0]["spec"]["diskID"] = "a"
        self.poll()
        self.assertEqual("failed", self.poll()[0])
        self.assertEqual(1, self.cluster.objects[self.app]["spec"]["replicas"])
