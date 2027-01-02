"""A healthy-looking deployment can have a Longhorn file server stuck in failover."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_names as NAMES
import homestead_share_health as H
import homestead_update_rollouts as R
import homestead_os_rollout as OS
import homestead_combination_health as HEALTH
import homestead_storage_leftovers as STORAGE


def stamp(seconds):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def obj(name, spec=None, status=None, **metadata):
    return {"metadata": {"name": name, "uid": name + "-uid", "resourceVersion": "11", **metadata},
            "spec": spec or {}, "status": status or {}}


def items(*rows):
    return {"items": list(rows)}


class SharedStorageTests(unittest.TestCase):
    def setUp(self):
        self.vol = obj("pv", dict(accessMode="rwx", numberOfReplicas=2, dataEngine="v1"),
                       dict(shareState="running", currentNodeID="a", state="attached", robustness="unknown",
                            kubernetesStatus=dict(namespace="lab", pvcName="data", workloadsStatus=[dict(workloadName="app")])))
        owner = [dict(controller=True, kind="ShareManager", apiVersion="longhorn.io/v1beta2", name="pv", uid="manager")]
        self.lease = obj("pv", dict(holderIdentity="a", leaseDurationSeconds=7, acquireTime=None, renewTime=None),
                         managedFields=[dict(time=stamp(181))], ownerReferences=owner)
        self.pod = obj("share-manager-pv", dict(nodeName="a"), dict(phase="Running"), ownerReferences=owner,
                       labels={"longhorn.io/component": "share-manager", "longhorn.io/share-manager": "pv"})
        im = "instance-manager-abc"
        image = "docker.io/longhornio/longhorn-engine:v1.13.0"
        addresses = {"r1": "10.0.0.1:10001", "r2": "10.0.0.2:10002"}
        self.engine = obj("engine", dict(nodeID="a", volumeName="pv", image=image, desireState="running",
                                         replicaAddressMap=addresses),
                          dict(currentState="unknown", currentImage=image, instanceManagerName=im,
                               currentReplicaAddressMap=addresses))
        self.replicas = items(*(obj("r" + str(i), dict(volumeName="pv", nodeID=node, healthyAt=stamp(200)))
                                for i, node in enumerate(("a", "b"), 1)))
        self.nodes = items(*(obj(n, status=dict(conditions=[dict(type="Ready", status="True")])) for n in "ab"))
        self.dep = obj("app", dict(template=dict(spec=dict(volumes=[dict(persistentVolumeClaim={"claimName": "data"})]))),
                       namespace="lab")
        process = dict(state="running", portStart=10121, uuid="engine-process", conditions={"FilesystemReadOnly": False})
        self.data = {
            H.LH + "volumes": items(self.vol), H.LH + "volumes/pv": self.vol,
            H.LEASE[:-1]: items(self.lease), H.LEASE + "pv": self.lease,
            H.PODS + "share-manager-pv": self.pod,
            H.PODS + im: obj(im, dict(nodeName="a"), dict(podIP="10.0.0.1", phase="Running"),
                             labels={"longhorn.io/component": "instance-manager"}),
            H.LH + "instancemanagers/" + im: obj(im, dict(nodeID="a"), dict(
                currentState="running", ip="10.0.0.1", instanceEngines={"engine": dict(status=process)})),
            H.LH + "engines?labelSelector=longhornvolume%3Dpv": items(self.engine),
            H.LH + "replicas?labelSelector=longhornvolume%3Dpv": self.replicas,
            "/api/v1/nodes": self.nodes,
            "/api/v1/namespaces/lab/persistentvolumeclaims/data": obj("data", dict(accessModes=["ReadWriteMany"], volumeName="pv")),
            "/api/v1/persistentvolumes/pv": obj("pv", dict(csi=dict(driver="driver.longhorn.io", volumeHandle="pv"))),
        }
        self.answer = SimpleNamespace(exit_code=0, stderr="", cut=False,
            stdout="ADDRESS MODE CHAIN\ntcp://10.0.0.2:10002 RW\ntcp://10.0.0.1:10001 RW [head]\n")
        self.read = self.enterContext(patch.object(H.KUBE, "kget", side_effect=self.data.__getitem__))
        self.send = self.enterContext(patch.object(H.KUBE, "ksend"))
        self.enterContext(patch.object(H.OPS, "stored", return_value=[]))
        self.stall = self.enterContext(patch.object(H.PORTS, "recent_stall", return_value=""))
        self.cli = self.enterContext(patch.object(H.HOST, "run", return_value=self.answer))

    def approval(self):
        row = H.review("pv")
        self.assertEqual(row["apps"], ["app"])
        self.assertEqual(row["copies"], 2)
        return dict(volume="pv", token=row["token"], backup=True, confirm=row["label"])

    def test_live_renewal_and_expiry_even_when_all_copies_look_healthy(self):
        self.vol["status"]["robustness"] = "healthy"
        self.assertEqual(H.alerts()[0]["key"], "share-heartbeat:pv")
        self.lease["spec"].update(acquireTime=stamp(90), renewTime=stamp(31))
        self.assertIn("heartbeat", H.scan()[0]["reason"])
        self.lease["spec"]["renewTime"] = stamp(1)
        self.assertTrue(H.review("pv")["healthy"])
        self.assertEqual(H.scan(), [])
        self.data[H.LEASE[:-1]] = items()
        self.assertEqual(H.scan(), [])  # no fast failover
        self.cli.assert_not_called()
        self.send.assert_not_called()

    def test_detached_migratable_and_unrelated_volumes_ignored(self):
        for key, value in (("migratable", True), ("accessMode", "rwo")):
            self.assertFalse(H.findings([{**self.vol, "spec": {**self.vol["spec"], key: value}}], self.read))
        self.vol["status"]["state"] = "detached"
        self.assertFalse(H.findings([self.vol], self.read))
        self.assertFalse(H.inspect(self.vol, self.lease)["healthy"])
        self.read.assert_not_called()

    def test_only_affected_app_is_blocked_at_commit_and_storage_gate(self):
        with patch.object(R.U, "kget", self.read), patch.object(R.U, "ksend") as send:
            with self.assertRaisesRegex(H.Blocked, "lab/data"):
                R.commit_prepared({"proposed": self.dep, "action": "update"})
            send.assert_not_called()
        with self.assertRaisesRegex(HEALTH.NotSettled, "Cluster Health"):
            self.data[H.LH + "engines"] = items(self.engine)
            HEALTH._storage(self.read, {}, {})
        with patch.object(OS, "kget", self.read), patch.object(OS.PORTS, "recent_stall", return_value=""):
            self.assertIn("lab/data", OS._upgrade_guard())
        self.data["/api/v1/namespaces/lab/persistentvolumeclaims/data"]["spec"]["accessModes"] = ["ReadWriteOnce"]
        H.check_app(self.dep, self.read)
        self.cli.assert_not_called()

    def test_checked_replacement_is_scoped_and_never_forced(self):
        for suffix in ("", "/review"):
            self.assertEqual(STORAGE.ROUTES["POST", "/api/storage/share-recovery" + suffix][0], "admin")
        body = self.approval()
        self.send.assert_not_called()
        self.assertEqual(H.recover(body), {"requested": True})
        self.assertEqual(self.cli.call_count, 2)
        self.assertIn(" --url 10.0.0.1:10121 ls", self.cli.call_args.args[1])
        self.send.assert_called_once_with("DELETE", H.PODS + "share-manager-pv",
            {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": "share-manager-pv-uid", "resourceVersion": "11"}})

    def test_incomplete_or_stale_approval_cannot_restart(self):
        body = self.approval()
        for bad in (None, [], {}, {**body, "backup": 1}, {**body, "confirm": "pv"}, {**body, "token": "old"}):
            with self.assertRaises(ValueError):
                H.recover(bad)
        self.pod["metadata"]["uid"] = "replaced"
        with self.assertRaises(ValueError):
            H.recover(body)
        self.send.assert_not_called()

    def test_refuse_if_lease_changes_during_live_check(self):
        body = self.approval()
        def change(*args, **kwargs):
            self.data[H.LEASE + "pv"] = obj("pv", resourceVersion="12")
            return self.answer
        self.cli.side_effect = change
        with self.assertRaisesRegex(ValueError, "heartbeat changed"):
            H.recover(body)
        self.send.assert_not_called()

    def test_network_fault_or_missing_host_blocks_restart(self):
        body = self.approval()
        self.stall.return_value = "Check the network on host a"
        self.assertIn("network", H.review("pv")["blocked"])
        with self.assertRaises(ValueError):
            H.recover(body)
        self.stall.return_value = ""
        self.replicas["items"][1]["spec"]["nodeID"] = "absent"
        with self.assertRaises(ValueError):
            H.recover(body)
        self.send.assert_not_called()

    def test_partial_cli_output_or_read_only_filesystem_cannot_authorize_a_restart(self):
        self.answer.cut = True
        self.assertIn("blocked", H.review("pv"))
        self.answer.cut = False
        im = self.data[H.LH + "instancemanagers/instance-manager-abc"]
        im["status"]["instanceEngines"]["engine"]["status"]["conditions"]["FilesystemReadOnly"] = True
        self.assertIn("blocked", H.review("pv"))
        self.send.assert_not_called()

    def test_automatic_snapshot_cannot_start_on_stuck_share(self):
        import homestead_autoupdate as auto
        self.dep["metadata"]["annotations"] = {"homestead.io/update-mode": "auto"}
        self.data["/apis/apps/v1/namespaces/lab/deployments/app"] = self.dep
        with patch.object(auto, "kget", self.read), patch.object(auto, "names", NAMES), patch.object(auto, "longhorn_snapshot") as start:
            result = auto.resolve({"ref": dict(namespace="lab", name="app")}, self.fail)
            self.assertEqual(result[0], "failed")
            self.assertIn("Cluster Health", result[2])
            start.assert_not_called()

    def test_no_recovery_for_missing_or_unsafe_evidence(self):
        for obj_, key, value in [
            (self.lease["metadata"], "managedFields", [{"time": stamp(9)}]),
            (self.lease["spec"], "renewTime", stamp(300)),
            (self.nodes["items"][1]["spec"], "unschedulable", True),
            (self.vol["spec"], "numberOfReplicas", 1),
            (self.replicas["items"][1]["spec"], "failedAt", stamp(3)),
            (self.replicas["items"][1]["spec"], "nodeID", "a"),
            (self.engine["status"], "currentImage", "unexpected"),
            (self.pod["metadata"], "ownerReferences", []),
        ]:
            with self.subTest(key=key), patch.dict(obj_, {key: value}):
                self.assertIn("blocked", H.review("pv"))
        self.cli.assert_not_called()
        body = self.approval()
        for faulty in ("WO", "ERR", "unknown"):
            with patch.object(self.answer, "stdout", self.answer.stdout.replace("RW", faulty)):
                with self.assertRaises(ValueError):
                    H.recover(body)
        self.send.assert_not_called()
