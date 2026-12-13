"""Restart prep against an in-memory Longhorn API. No real storage or host calls."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_longhorn as lh
import homestead_restart_prep as prep


def obj(name, spec=None, **status):
    return dict(metadata=dict(name=name, uid=name+"-uid", resourceVersion="13"),
                spec=spec or {}, status=status)


class Preparation(unittest.TestCase):
    def setUp(self):
        self.v = obj("disk", dict(dataEngine="v1", numberOfReplicas=2, snapshotMaxCount=250),
                     state="attached", robustness="healthy", kubernetesStatus=dict(namespace="lab", pvcName="data"))
        self.snap = obj("base", dict(volume="disk"), readyToUse=True, userCreated=True)
        self.tree = {"volume-head": dict(size=str(5*prep.GIB), parent="base"),
                     "base": dict(usercreated=True, size=str(10*prep.GIB))}
        self.engine = obj("eng", dict(volumeName="disk"), currentState="running",
                          replicaModeMap=dict(a="RW", b="RW"), snapshots=self.tree)
        self.data = dict(volumes=[self.v], engines=[self.engine], snapshots=[self.snap], nodes=[], replicas=[],
                         settings=[dict(metadata=dict(name="fast-replica-rebuild-enabled"), value='{"v1":"true"}'),
                                   dict(metadata=dict(name="storage-minimal-available-percentage"), value="20"),
                                   dict(metadata=dict(name="snapshot-data-integrity"), value='{"v1":"fast-check"}')])
        for host in "ab":
            disk = dict(diskUUID=host, storageMaximum=100*prep.GIB, storageAvailable=50*prep.GIB,
                        conditions=[dict(type="Ready", status="True")])
            self.data["nodes"].append(obj(host, diskStatus={"disk": disk}))
            self.data["replicas"].append(obj(host, dict(volumeName="disk", diskID=host, nodeID=host,
                                                        healthyAt="2026-11-02"), currentState="running"))
        self.writes = []
        self.enterContext(patch.object(lh, "kget", self.get))
        self.enterContext(patch.object(lh, "ksend", self.send))
        self.enterContext(patch.object(prep.OPS, "stored", return_value=[]))
        self.enterContext(patch.object(prep.OPS, "transaction"))
        self.start = self.enterContext(patch.object(prep.OPS, "start"))

    def get(self, path):
        self.assertTrue(path.startswith(prep.API + "/"))
        kind, *name = path[len(prep.API)+1:].split("/")
        if name:
            return next((x for x in self.data[kind] if x["metadata"]["name"] == name[0]), None)
        return dict(items=self.data[kind])

    def send(self, method, path, body, *args):
        self.writes.append((method, path, body))
        if method == "POST":
            self.assertEqual(path, prep.API + "/snapshots")
            body["metadata"]["uid"] = "made"
            self.data["snapshots"].append(body)
            return body
        self.assertEqual((method, path, args), ("PATCH", prep.API + "/volumes/disk", ("application/merge-patch+json",)))
        self.assertEqual(body["metadata"], dict(resourceVersion="13", uid="disk-uid"))
        self.assertEqual(set(body["spec"]), {"snapshotHashingRequestedAt"})
        self.v["spec"].update(body["spec"])

    def row(self):
        return prep.review(lh, "a")["volumes"][0]

    def config(self, action="check"):
        return dict(node="a", volume="disk", action=action, token=self.row()["token"],
                    create_snapshot=action == "snapshot")

    def job(self, action="check"):
        prep.start(lh, self.config(action))
        self.assertIn(prep.KIND, self.start.call_args.kwargs["unless"])
        return json.loads(json.dumps(dict(ref=self.start.call_args.args[4], progress=0)))

    def step(self, job):
        job["ref"].pop("poll_after", None)
        return prep.resolve(job)[0]

    def complete(self):
        self.v["status"]["lastOnDemandSnapshotHashingCompleteAt"] = self.v["spec"]["snapshotHashingRequestedAt"]
        for snap in self.data["snapshots"]:
            snap["status"].update(checksum="123abc", checksumCalculatedAt="2026-12-12T20:23:18Z")

    def test_accepted_is_not_complete(self):
        self.assertEqual(self.row()["actions"], ["check", "snapshot"])
        job = self.job()
        self.assertEqual(self.step(job), "running")
        self.assertEqual(self.step(job), "running")
        self.v["status"]["lastOnDemandSnapshotHashingCompleteAt"] = job["ref"]["stamp"]
        self.assertEqual(self.step(job), "running")
        self.complete()
        self.assertEqual(self.step(job), "succeeded")
        self.assertEqual([w[0] for w in self.writes], ["PATCH"])
        self.assertEqual(self.row()["actions"], ["snapshot"])

    def test_one_time_snapshot_then_hash_and_keep(self):
        job = self.job("snapshot")
        before = json.loads(json.dumps(job))
        self.assertEqual(self.step(job), "running")
        self.assertEqual(self.step(before), "running")  # retry after lost response
        snap = self.data["snapshots"][-1]
        name = snap["metadata"]["name"]
        self.assertEqual(snap["metadata"]["annotations"][prep.OWNER], "disk-uid")
        self.assertEqual(len(self.writes), 1)
        snap["status"] = dict(userCreated=True, readyToUse=True)
        self.tree[name] = dict(size=self.tree["volume-head"]["size"], usercreated=True)
        self.tree["volume-head"] = dict(size="0", parent=name)
        self.assertEqual(self.step(job), "running")
        self.complete()
        self.assertEqual(self.step(job), "succeeded")
        self.assertEqual(self.row()["saved"], [name])
        self.assertEqual([w[0] for w in self.writes], ["POST", "PATCH"])

    def test_explicit_consent(self):
        for ack in [None, "true", False, 1]:
            with self.assertRaises(ValueError):
                prep.start(lh, dict(self.config("snapshot"), create_snapshot=ack))
        self.start.assert_not_called()

    def test_fresh_identity_before_writes_and_success(self):
        cfg = self.config()
        self.snap["metadata"]["uid"] = "new"
        with self.assertRaises(ValueError):
            prep.start(lh, cfg)
        job = self.job()
        self.data["replicas"][0]["metadata"]["uid"] = "replacement"
        self.assertEqual(self.step(job), "failed")
        self.assertFalse(self.writes)
        job = self.job()
        self.step(job)
        self.complete()
        self.v["metadata"]["uid"] = "other"
        self.assertEqual(self.step(job), "failed")

    def test_interrupted_snapshot_refuses_replacement(self):
        job = self.job("snapshot")
        self.step(job)
        self.data["snapshots"][-1]["metadata"]["uid"] = "other"
        self.assertEqual(self.step(job), "failed")
        self.assertEqual(len(self.writes), 1)

    def test_skip_unsafe_or_busy_volumes(self):
        for target, fields in [
            (self.v["metadata"], dict(labels={prep.EXCLUDED:"enabled"})),
            (self.v["status"], dict(robustness="degraded")), (self.v["spec"], dict(numberOfReplicas=1)),
            (self.v["spec"], dict(dataEngine="v2")), (self.engine["status"]["replicaModeMap"], dict(a="WO")),
            (self.engine["status"], dict(purgeStatus={"a":{"isPurging":True}})),
            (self.engine["status"], dict(rebuildStatus={"a":{"isRebuilding":True}})),
            (self.v["spec"], dict(snapshotHashingRequestedAt="pending")),
            (self.data["settings"][0], dict(value="false")),
            (self.snap["metadata"], dict(deletionTimestamp="now")),
            (self.data["nodes"][0]["status"]["diskStatus"]["disk"], dict(storageAvailable=10)),
        ]:
            with self.subTest(fields), patch.dict(target, fields):
                self.assertFalse(self.row()["actions"])
        self.assertFalse(self.writes)

    def test_integrity_policy_respects_volume_override_and_fails_closed(self):
        sp = self.v["spec"]
        sp["snapshotDataIntegrity"] = "ignored"
        setting = self.data["settings"][-1]
        for value in ("disabled", '{"v1":"disabled","v2":"enabled"}', '{"v2":"enabled"}', "{", None):
            with self.subTest(value), patch.dict(setting, value=value):
                self.assertEqual([], self.row()["actions"])
                with patch.dict(sp, snapshotDataIntegrity="enabled"):
                    self.assertIn("check", self.row()["actions"])
        setting["value"] = "fast-check"
        self.assertIn("check", self.row()["actions"])
        sp["snapshotDataIntegrity"] = "disabled"
        self.assertFalse(self.row()["actions"])
        self.assertIn("off", self.row()["reason"])

    def test_policy_change_prevents_snapshot_and_ends_wait(self):
        pending = self.job("snapshot")
        setting = self.data["settings"][-1]
        with patch.dict(setting, value="disabled"):
            self.assertEqual("failed", self.step(pending))
        self.assertFalse(self.writes)
        running = self.job()
        self.assertEqual("running", self.step(running))
        setting["value"] = "disabled"
        self.assertEqual("failed", self.step(running))
        self.assertEqual([w[0] for w in self.writes], ["PATCH"])

    def test_renamed_claim_requires_new_review(self):
        pending = self.job("snapshot")
        self.v["status"]["kubernetesStatus"]["pvcName"] = "renamed"
        self.assertEqual("failed", self.step(pending))
        self.assertFalse(self.writes)

    def test_last_moment_volume_change_refuses_snapshot(self):
        pending = self.job("snapshot")
        changed = dict(self.v, metadata=dict(self.v["metadata"], resourceVersion="14"))
        with patch.object(lh, "kget", side_effect=lambda path: changed if path.endswith("/volumes/disk") else self.get(path)):
            self.assertEqual("failed", self.step(pending))
        self.assertFalse(self.writes)

    def test_limited_space_still_allows_existing(self):
        self.data["nodes"][0]["status"]["diskStatus"]["disk"]["storageAvailable"] = 21*prep.GIB
        self.assertEqual(self.row()["actions"], ["check"])
        self.assertIn("reserve", self.row()["warning"])

    def test_empty_snapshot_chain_requires_opt_in(self):
        self.data["snapshots"].clear()
        del self.tree["base"]
        self.tree["volume-head"]["parent"] = ""
        self.assertEqual(self.row()["actions"], ["snapshot"])
        self.tree["volume-head"]["size"] = "12"
        self.assertEqual(self.row()["actions"], [])

    def test_inventory_must_be_complete(self):
        with patch.object(lh, "kget", return_value=dict(items=[], metadata={"continue":"token"})):
            with self.assertRaises(ValueError):
                self.row()
        self.assertEqual(lh.ROUTES[("POST", "/api/lh/restart-prep")][0], "admin")
