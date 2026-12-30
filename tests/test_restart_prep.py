"""Restart prep against an in-memory Longhorn API. No real storage or host calls."""
import copy
import json
import sys
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_longhorn as lh
import homestead_restart_prep as prep
import homestead_storage_conflicts as conflicts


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
        self.reads = getattr(self, "reads", [])
        self.reads.append(path[len(prep.API)+1:])
        path, _, query = path.partition("?")
        kind, *name = path[len(prep.API)+1:].split("/")
        if name:
            return next((x for x in self.data[kind] if x["metadata"]["name"] == name[0]), None)
        items = self.data[kind]
        selector = urllib.parse.parse_qs(query).get("labelSelector")
        if selector:
            # Longhorn labels replicas, engines and snapshots longhornvolume=<volume>
            # (longhorn-manager types.GetVolumeLabels); the stand-ins carry it in their spec.
            label, _, volume = selector[0].partition("=")
            self.assertEqual("longhornvolume", label)
            items = [x for x in items if (x["spec"].get("volumeName") or x["spec"].get("volume")) == volume]
        return dict(items=items)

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

    def queue(self):
        for key in ("volumes", "engines", "replicas", "snapshots"):
            extra = copy.deepcopy(self.data[key])
            for row in extra:
                row["metadata"]["name"] += "2"
                row["metadata"]["uid"] += "2"
                if key == "volumes":
                    row["status"]["kubernetesStatus"]["pvcName"] = "second"
                elif key == "snapshots":
                    row["spec"]["volume"] = "disk2"
                else:
                    row["spec"]["volumeName"] = "disk2"
                    if key == "engines":
                        row["status"]["replicaModeMap"] = {"a2":"RW", "b2":"RW"}
                        tree = row["status"]["snapshots"]
                        tree["base2"] = tree.pop("base")
                        tree["volume-head"]["parent"] = "base2"
            self.data[key].extend(extra)
        rows = prep.review(lh, ["b", "a"])["volumes"]
        self.assertEqual([r["volume"] for r in rows], ["disk", "disk2"])
        return [dict(node=r["node"], volume=r["volume"], token=r["token"], action="check") for r in rows]

    def test_managed_queue_deduplicates_and_stops_writes_when_parent_stops(self):
        import homestead_move_storage as storage
        plan = storage.review([{"part":"kernel","node":"a"},{"part":"kernel","node":"b"},{"part":"cdi"}])
        self.assertEqual(["disk"], [v["volume"] for v in plan["volumes"]])
        self.assertTrue(plan["volumes"][0]["check"])
        self.assertTrue(plan["volumes"][0]["snapshot"])
        self.assertNotIn("targets", plan["volumes"][0])
        prep._batch(lh, storage._queue(plan, "snapshot"), move_id="move")
        ref = self.start.call_args.args[4]
        self.assertEqual([ref["snapshot"]], ref["temporary"])
        self.assertEqual("failed", self.step(dict(ref=ref, progress=0)))
        self.assertFalse(self.writes)

    def test_queue_serializes_checks_survives_reload_and_blocks_power(self):
        items = self.queue()
        prep.start(lh, {"items":items})
        self.assertTrue({"node-power", "os-rollout", "cluster-shutdown"} <= set(self.start.call_args.kwargs["unless"]))
        job = dict(kind=prep.KIND, status="running", ref=self.start.call_args.args[4], progress=0)
        for kind in ("os-rollout", "node-power", "cluster-shutdown"):
            with self.assertRaisesRegex(ValueError, "preparation"):
                conflicts.require_clear([job], kind, {})
        self.assertTrue(prep.OPS._conflict_snapshot([job], "snapshot-delete", {"volume":"disk2"}, {}))
        self.assertIn(("claim","lab","second"), conflicts.targets(prep.KIND, job["ref"]))
        self.assertEqual(self.step(job), "running")
        self.assertEqual(len(self.writes), 1)
        self.v["status"]["lastOnDemandSnapshotHashingCompleteAt"] = self.v["spec"]["snapshotHashingRequestedAt"]
        self.snap["status"].update(checksum="123abc", checksumCalculatedAt="2026-12-12T20:23:18Z")
        job = json.loads(json.dumps(job))
        self.assertEqual(prep.resolve(dict(job, message="waiting"))[0], "running")
        job["ref"].pop("poll_after", None)
        self.assertEqual(prep.resolve(job)[:2], ("running", 50))
        self.assertEqual(job["ref"]["volume"], "disk2")
        self.assertEqual(len(self.writes), 1)
        self.data["volumes"][1]["metadata"]["uid"] = "replacement"
        self.assertEqual(self.step(job), "failed")
        self.assertEqual(len(self.writes), 1)

    def test_entire_queue_requires_valid_review_and_specific_consent(self):
        items = self.queue()
        for bad in ([], items * 2, [items[0], dict(items[1], token="stale")],
                    [items[0], dict(items[1], action="snapshot", create_snapshot=True)]):
            with self.assertRaises(ValueError):
                prep.start(lh, {"items":bad})
        self.start.assert_not_called()
        self.assertFalse(self.writes)
        prep.start(lh, {"items":[dict(items[0], action="snapshot"), items[1]], "create_snapshot":True})
        self.assertTrue(self.start.call_args.args[4]["snapshot"])
        self.assertFalse(self.start.call_args.args[4]["pending"][0]["snapshot"])

    def test_later_snapshot_has_its_own_time_to_reach_the_engine(self):
        job = self.job("snapshot")
        job["ref"]["since"] -= 3600
        self.assertEqual(self.step(job), "running")
        self.data["snapshots"][-1]["status"] = dict(userCreated=True, readyToUse=True)
        self.assertEqual(self.step(job), "running")
        job["ref"]["snapshot_at"] -= 100
        self.assertEqual(self.step(job), "failed")

    def test_queue_succeeds_only_after_longhorn_finishes(self):
        prep.start(lh, {"items":[self.config()]})
        job = dict(ref=self.start.call_args.args[4], progress=0)
        self.assertEqual(self.step(job), "running")
        self.complete()
        self.assertEqual(self.step(job), "succeeded")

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

    def test_preparation_does_not_stack_saved_snapshots_on_single_or_queued_requests(self):
        job = self.job("snapshot")
        self.snap["metadata"]["annotations"] = {prep.OWNER: "disk-uid"}
        row = self.row()
        self.assertEqual(row["actions"], ["check"])
        self.assertEqual(row["saved"], ["base"])
        self.assertIn("review cleanup", row["warning"])
        with self.assertRaisesRegex(ValueError, "previous restart snapshot"):
            prep.start(lh, self.config("snapshot"))
        self.assertEqual(self.step(job), "failed")
        self.assertFalse(self.writes)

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
        reviewed = []

        def read(path):
            # Changed after the step's own review of the volume (its snapshots, then
            # the volume), before the snapshot is taken.
            if "snapshots?" in path:
                reviewed.append("snapshots")
            elif path.endswith("/volumes/disk") and reviewed:
                if reviewed[-1] == "volume":
                    return changed
                reviewed.append("volume")
            return self.get(path)
        with patch.object(lh, "kget", side_effect=read):
            self.assertEqual("failed", self.step(pending))
        self.assertFalse(self.writes)

    def other_volume(self):
        """A second volume on the same hosts, which one volume's preparation never reads."""
        for key in ("volumes", "engines", "replicas", "snapshots"):
            for row in copy.deepcopy(self.data[key]):
                row["metadata"]["name"] += "-other"
                row["spec"]["volumeName" if key in ("engines", "replicas") else "volume"] = "disk-other"
                self.data[key].append(row)

    def test_preparing_one_volume_reads_only_that_volume(self):
        self.other_volume()
        job = self.job("snapshot")
        self.reads.clear()
        self.assertEqual(self.step(job), "running")
        self.assertEqual(self.step(job), "running")
        whole = [r for r in self.reads if r in ("volumes", "replicas", "engines", "snapshots")]
        self.assertEqual([], whole, "no whole-cluster list of volumes, replicas, engines or snapshots")
        self.assertIn("volumes/disk", self.reads)

    def test_a_volume_name_over_40_characters_is_read_from_the_whole_lists(self):
        # Longhorn labels a replica or engine with the name shortened to 40 characters
        # (AutoCorrectName), so a label lookup by the full name would find no copies.
        long = "volume-with-a-name-longer-than-forty-chars"
        self.assertGreater(len(long), 40)
        self.v["metadata"]["name"] = long
        for key, field in (("replicas", "volumeName"), ("engines", "volumeName"), ("snapshots", "volume")):
            for row in self.data[key]:
                row["spec"][field] = long
        row = prep.review(lh, "a")["volumes"][0]
        self.reads.clear()
        prep.start(lh, dict(node="a", volume=long, action="snapshot", token=row["token"], create_snapshot=True))
        self.assertIn("snapshots", self.reads, "read from the whole list, as before")
        self.assertFalse([r for r in self.reads if "labelSelector" in r])
        self.assertTrue(self.start.called, "and it is prepared")

    def test_a_volume_degraded_while_longhorn_checks_keeps_the_job_running(self):
        job = self.job()
        self.assertEqual(self.step(job), "running")
        self.assertEqual("hash", job["ref"]["phase"])
        self.v["status"]["robustness"] = "degraded"
        job["ref"].pop("poll_after", None)
        status, _, message = prep.resolve(job)
        self.assertEqual("running", status)
        self.assertIn("Waiting for the volume to be healthy again", message)
        self.complete()
        self.assertEqual(self.step(job), "running", "hashing ended, but the volume is not healthy yet")
        self.v["status"]["robustness"] = "healthy"
        self.assertEqual(self.step(job), "succeeded")

    def test_a_copy_rebuilt_during_the_check_fails_and_says_so(self):
        job = self.job()
        self.step(job)
        self.v["status"]["robustness"] = "degraded"
        self.assertEqual(self.step(job), "running")
        self.data["replicas"][0]["spec"]["healthyAt"] = "2026-11-03"    # rebuilt
        self.v["status"]["robustness"] = "healthy"
        self.complete()
        job["ref"].pop("poll_after", None)
        status, _, message = prep.resolve(job)
        self.assertEqual("failed", status)
        self.assertIn("A copy of this volume was rebuilt during the check", message)
        self.assertNotIn("Storage changed", message)

    def test_a_replaced_volume_during_the_check_still_fails(self):
        job = self.job()
        self.step(job)
        self.v["status"]["robustness"] = "degraded"
        self.v["metadata"]["uid"] = "replacement"
        self.assertEqual(self.step(job), "failed")

    def in_an_upgrade(self, job):
        # A reviewed cluster upgrade's storage stage marks its preparation with the upgrade's
        # job. Marked once the check is asked for: before that, a marked step also looks for
        # the upgrade's own job, which these tests do not have.
        self.assertEqual(self.step(job), "running")
        self.assertEqual("hash", job["ref"]["phase"])
        job["ref"]["move_id"] = "upgrade-1"
        return job

    def test_a_degraded_volume_in_an_upgrades_preparation_says_hosts_stay_online(self):
        job = self.in_an_upgrade(self.job())
        self.v["status"]["robustness"] = "degraded"
        job["ref"].pop("poll_after", None)
        status, _, message = prep.resolve(job)
        self.assertEqual("running", status)
        self.assertIn("Hosts stay online.", message)
        self.assertNotIn("The host is still running", message)

    def test_a_copy_rebuilt_in_an_upgrades_preparation_asks_to_review_the_upgrade_again(self):
        job = self.in_an_upgrade(self.job())
        self.data["replicas"][0]["spec"]["healthyAt"] = "2026-11-03"    # rebuilt
        self.complete()
        job["ref"].pop("poll_after", None)
        status, _, message = prep.resolve(job)
        self.assertEqual("failed", status)
        self.assertIn("A copy of this volume was rebuilt during the check. Review the upgrade again.", message)
        self.assertNotIn("Prepare it again", message)

    def test_a_volume_row_without_its_copies_still_starts(self):
        # The copies are pinned when the volume's row lists them; a row without them
        # (a stand-in for the inventory) starts as before.
        whole = prep.inventory
        bare = lambda *args, **kwargs: [{k: v for k, v in r.items() if k != "copies"} for r in whole(*args, **kwargs)]
        with patch.object(prep, "inventory", side_effect=bare):
            job = self.job()
        self.assertNotIn("copies", job["ref"])
        self.assertEqual("running", self.step(job))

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
