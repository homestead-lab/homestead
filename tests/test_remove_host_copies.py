"""Remove host: does a healthy copy of each volume stay on another host? (#1862)

The objects are the ones recorded on a Longhorn 1.13 cluster
(tests/fixtures/longhorn_v1_13/): vol-a attached with running copies on node-b
and node-a, vol-b detached with stopped ones. node-b is the host that failed;
each case changes only the fields Longhorn or Kubernetes changes for it. A
failed node-b leaves vol-a's engine, which ran there, unknown. The recording
left out each Longhorn host's disks; they are added here from the disks its
copies name, as Longhorn 1.3 to 1.13 write them (diskStatus: by name, each with
its diskUUID and conditions).
"""
import contextlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_kube as K
import homestead_onboard as onboard
import homestead_operations as OPS
from fakes.kube import Kube
from rebind import keep_bound

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "longhorn_v1_13"
NODES = "/api/v1/nodes"
LONGHORN = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system"
REPLICAS, VOLUMES, LH_NODES = f"{LONGHORN}/replicas", f"{LONGHORN}/volumes", f"{LONGHORN}/nodes"


def recorded(name):
    """As recorded, without the finalizer (Longhorn's manager clears it at once
    when it lets go of an object) and the owner, whose uid is not in the recording."""
    items = json.loads((FIXTURES / name).read_text())["items"]
    for item in items:
        item["metadata"].pop("finalizers", None)
        item["metadata"].pop("ownerReferences", None)
    return items


def condition(kind, status="True"):
    return {"type": kind, "status": status, "reason": "", "message": "", "lastProbeTime": "", "lastTransitionTime": "2026-11-01T09:06:31Z"}


def longhorn_hosts():
    hosts = recorded("lh-nodes.json")
    for host in hosts:
        uuids = sorted({r["spec"]["diskID"] for r in recorded("replicas.json") if r["spec"]["nodeID"] == host["metadata"]["name"]})
        host["spec"]["disks"] = {f"disk-{uuid[-2:]}": {"allowScheduling": True, "path": "/var/lib/longhorn"} for uuid in uuids}
        host["status"]["diskStatus"] = {f"disk-{uuid[-2:]}": {"diskUUID": uuid, "conditions": [condition("Ready"), condition("Schedulable")]}
                                        for uuid in uuids}
    return hosts


class Jobs:
    TERMINAL = OPS.TERMINAL

    def __init__(self):
        self.done = []

    def stored(self):
        return []

    def transaction(self):
        return contextlib.nullcontext()

    def start(self, kind, title, resource, href, ref, message=""):
        self.done.append((kind, title))


class Case(unittest.TestCase):
    volume, here, other = "vol-a", "vol-a-r-1", "vol-a-r-2"

    def setUp(self):
        self.kube = self.enterContext(Kube(*longhorn_hosts(), *[item for name in ("nodes.json", "volumes.json", "engines.json", "replicas.json")
                                                                for item in recorded(name)]))
        self.enterContext(mock.patch.object(OPS, "DATA_DIR", self.enterContext(tempfile.TemporaryDirectory())))
        keep_bound(self, onboard)
        self.jobs = Jobs()
        onboard.bind(K.kget, K.ksend, "lab", self.jobs)
        self.down("node-b")
        self.edit(f"{LONGHORN}/engines/vol-a-e-0", lambda e: e["status"].update(currentState="unknown"))

    def edit(self, path, change):
        obj = self.kube.object(path)
        change(obj)
        self.kube.add(obj)

    def down(self, host):
        self.edit(f"{NODES}/{host}", lambda n: next(c for c in n["status"]["conditions"] if c["type"] == "Ready").update(status="Unknown"))

    def copy(self, name, spec=(), state=None):
        self.edit(f"{REPLICAS}/{name}", lambda r: (r["spec"].update(spec), state and r["status"].update(currentState=state)))

    def set_ready(self, status, disk=None):
        """What Longhorn says of node-a, or of one disk there; None takes the condition away."""
        def change(host):
            held = host["status"]["diskStatus"][disk] if disk else host["status"]
            held["conditions"] = [c for c in held["conditions"] if c["type"] != "Ready"] + ([condition("Ready", status)] if status else [])
        self.edit(f"{LH_NODES}/node-a", change)

    def rebuilding(self):
        self.copy(self.other, {"healthyAt": ""})

    def names(self, path):
        return [item["metadata"]["name"] for item in K.kget(path)["items"]]

    def lost(self, host="node-b"):
        return onboard.removal_plan(host)["lost_volumes"]

    def why(self, volume, host="node-b"):
        return next(row["why"] for row in onboard.removal_plan(host)["lost_detail"] if row["volume"] == volume)

    def refused_without_a_loss_accepted(self):
        for gone in (False, True):
            with self.subTest(gone=gone), self.assertRaisesRegex(ValueError, "no healthy copy on another host. Accept the loss first"):
                onboard.remove_node("node-b", gone=gone)
        self.assertEqual([], self.kube.writes, "nothing changed")


class ReviewTests(Case):
    def test_whole_copies_on_a_ready_host_lose_nothing_attached_or_detached(self):
        plan = onboard.removal_plan("node-b")
        self.assertEqual(([], ["vol-a", "vol-b"]), (plan["lost_volumes"], plan["rebuilt_volumes"]))
        onboard.remove_node("node-b", gone=True)
        self.assertEqual(["vol-a-r-2", "vol-b-r-1"], sorted(self.names(REPLICAS)))
        self.assertNotIn("node-b", self.names(LH_NODES))

    def test_a_copy_still_being_rebuilt_does_not_count(self):
        self.rebuilding()
        self.assertEqual(["vol-a"], self.lost())
        self.assertEqual("The copy on node-a is still being rebuilt.", self.why("vol-a"))
        self.assertTrue(any("does not hold all the data" in w for w in onboard.removal_plan("node-b")["warnings"]))
        self.refused_without_a_loss_accepted()

    def test_copies_on_a_host_that_is_also_down_do_not_count(self):
        """vol-b is detached; vol-a's copy on node-a still says running, as just after its host went down."""
        self.down("node-a")
        self.assertEqual(["vol-a", "vol-b"], self.lost())
        self.assertEqual("The copy on node-a is on a host that is also down.", self.why("vol-b"))
        self.assertTrue(any(w.startswith("node-a is also down.") and "2 volumes" in w and "Waiting is safer" in w
                            for w in onboard.removal_plan("node-b")["warnings"]))
        self.refused_without_a_loss_accepted()

    def test_a_copy_longhorn_says_is_unknown_does_not_count(self):
        """node-a is up: only the copy's own state says it is not serving."""
        self.copy("vol-a-r-2", state="unknown")
        self.assertEqual(["vol-a"], self.lost())
        self.assertEqual("Longhorn does not report the copy on node-a as healthy.", self.why("vol-a"))
        self.refused_without_a_loss_accepted()

    def test_a_copy_not_healthy_since_it_last_failed_does_not_count(self):
        """As after an automatic salvage: failedAt cleared, healthyAt kept. Longhorn itself then
        trusts the copy as the last one only when lastHealthyAt is after lastFailedAt."""
        for last_failed in ("2026-11-03T05:00:00Z", "not a time"):
            with self.subTest(last_failed):
                self.copy("vol-b-r-1", {"lastFailedAt": last_failed})
                self.assertEqual(["vol-b"], self.lost())
                self.assertEqual("The copy on node-a has not been healthy since it last failed.", self.why("vol-b"))
        self.copy("vol-b-r-1", {"lastFailedAt": "2026-11-03T04:00:00Z"})
        self.assertEqual([], self.lost(), "healthy again after it failed")
        self.copy("vol-b-r-1", {"lastFailedAt": ""})
        self.assertEqual([], self.lost(), "never failed")

    def test_the_review_names_volumes_by_their_claims_from_the_one_read(self):
        self.rebuilding()
        self.kube.fail(VOLUMES, 500, skip=1, times=9)
        row = onboard.removal_plan("node-b")["lost_detail"][0]
        self.assertEqual(("vol-a", "lab", "vol-a-claim"), (row["volume"], row["namespace"], row["claim"]))

    def test_a_copy_on_a_host_already_removed_does_not_count(self):
        """The other host was removed the standard way, so Longhorn still records its copies."""
        self.kube.discard(f"{NODES}/node-a")
        self.assertEqual(["vol-a", "vol-b"], self.lost())
        self.assertEqual("The copy on node-a is on a host that is no longer in the cluster.", self.why("vol-b"))
        self.assertFalse(any("may come back" in w for w in onboard.removal_plan("node-b")["warnings"]))
        self.refused_without_a_loss_accepted()

    def test_failed_deleting_and_unconfirmed_copies_do_not_count(self):
        for said, change in (
                ("The copy on node-a has failed.", lambda r: r["spec"].update(failedAt="2026-11-03T10:00:00Z")),
                ("The copy on node-a is being deleted.", lambda r: r["metadata"].update(deletionTimestamp="2026-11-03T10:00:00Z")),
                ("Longhorn does not report the copy on node-a as healthy.", lambda r: r["status"].update(currentState="stopped"))):
            with self.subTest(said):
                before = self.kube.object(f"{REPLICAS}/vol-a-r-2")
                self.edit(f"{REPLICAS}/vol-a-r-2", change)
                self.assertEqual(["vol-a"], self.lost())
                self.assertEqual(said, self.why("vol-a"))
                self.kube.discard(f"{REPLICAS}/vol-a-r-2")
                self.kube.add(before)

    def test_a_copy_on_a_disk_longhorn_does_not_report_as_ready_does_not_count(self):
        """vol-b is detached: its copies stay finished and stopped whatever happens to the disk."""
        for status in ("False", "Unknown"):
            with self.subTest(status):
                self.set_ready(status, "disk-10")
                self.assertEqual(["vol-b"], self.lost(), "vol-a's copy is on the host's other disk")
                self.assertEqual("The copy on node-a is on a disk that Longhorn does not report as Ready.", self.why("vol-b"))
                self.refused_without_a_loss_accepted()

    def test_copies_on_a_host_longhorn_does_not_report_as_ready_do_not_count(self):
        for status in ("False", "Unknown"):
            with self.subTest(status):
                self.set_ready(status)
                self.assertEqual(["vol-a", "vol-b"], self.lost())
                self.assertEqual("The copy on node-a is on a host that Longhorn does not report as Ready.", self.why("vol-b"))
                self.assertTrue(any(w.startswith("Longhorn does not report node-a as Ready.") and "2 volumes" in w
                                    and "Waiting is safer" in w for w in onboard.removal_plan("node-b")["warnings"]))
                self.refused_without_a_loss_accepted()

    def test_a_host_and_disks_set_to_take_no_new_copies_still_hold_good_ones(self):
        def no_new(host):
            host["spec"]["allowScheduling"] = False
            for disk in host["spec"]["disks"].values():
                disk["allowScheduling"] = False
            for held in (host["status"], *host["status"]["diskStatus"].values()):
                next(c for c in held["conditions"] if c["type"] == "Schedulable")["status"] = "False"
        self.edit(f"{LH_NODES}/node-a", no_new)
        self.assertEqual([], self.lost())

    def test_a_state_longhorn_does_not_give_stops_the_review(self):
        def unlisted(host):
            host["status"]["diskStatus"].pop("disk-10")
        whole = self.kube.object(f"{LH_NODES}/node-a")
        for said, change in (("no host condition", lambda: self.set_ready(None)),
                             ("no disk condition", lambda: self.set_ready(None, "disk-10")),
                             ("null conditions", lambda: self.edit(f"{LH_NODES}/node-a", lambda h: h["status"]["diskStatus"]["disk-10"].update(conditions=None))),
                             ("disk not listed", lambda: self.edit(f"{LH_NODES}/node-a", unlisted)),
                             ("host not listed", lambda: self.kube.discard(f"{LH_NODES}/node-a"))):
            with self.subTest(said):
                change()
                with self.assertRaisesRegex(ValueError, "node-a.*Try again"):
                    onboard.removal_plan("node-b")
                with self.assertRaisesRegex(ValueError, "Try again"):
                    onboard.remove_node("node-b", gone=True, accept_loss=True, reviewed_lost=["vol-a", "vol-b"])
                self.assertEqual([], self.kube.writes)
                self.kube.discard(f"{LH_NODES}/node-a")
                self.kube.add(whole)

    def test_a_missing_state_that_changes_nothing_does_not_stop_the_review(self):
        """vol-a's copy there is not counted anyway, and vol-b's is on the other disk."""
        self.rebuilding()
        self.set_ready(None, "disk-07")
        self.assertEqual(["vol-a"], self.lost())

    def test_a_failed_read_is_never_nothing_lost(self):
        for path in (REPLICAS, VOLUMES, NODES, LH_NODES, "/api/v1/persistentvolumes"):
            for failure in (500, 403, TimeoutError("timed out")) + ((404,) if path in (REPLICAS, VOLUMES, LH_NODES) else ()):
                with self.subTest(path=path, failure=failure):
                    self.kube.fail(path, failure, times=9)
                    with self.assertRaises(Exception):
                        onboard.removal_plan("node-b")
                    with self.assertRaises(Exception):
                        onboard.remove_node("node-b", gone=True)
                    self.assertEqual([], self.kube.writes)
                    self.kube.stop_failing()

    def test_a_cluster_without_longhorn_has_no_copies_to_lose(self):
        for path in (REPLICAS, VOLUMES, LH_NODES, f"{LONGHORN}/engines"):
            for name in self.names(path):
                self.kube.discard(f"{path}/{name}")
        self.kube.absent_groups = {"longhorn.io"}
        self.kube.add({"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "app", "namespace": "lab"}, "spec": {}})
        self.assertEqual([], self.lost())
        self.assertEqual("", onboard.cleanup_report()["longhorn_unread"])


class GoneForGoodTests(Case):
    def remove(self, *reviewed):
        result = onboard.remove_node("node-b", accept_loss=bool(reviewed), gone=True, reviewed_lost=reviewed)
        self.assertNotIn("node-b", self.names(NODES))
        self.assertEqual([("cluster-cleanup", "Removed node-b")], self.jobs.done, "the removal is recorded")
        return " | ".join(result["log"])

    def leftover(self):
        return next(n for n in onboard.cleanup_report()["stale_longhorn"] if n["name"] == "node-b")

    def keeps(self, *volumes):
        log = self.remove(*volumes)
        self.assertIn(f"with no healthy copy on another host ({', '.join(volumes)})", log)
        self.assertIn("vol-a-r-1", self.names(REPLICAS))
        self.assertEqual(list(volumes), self.leftover()["only_copies"], "the leftovers card agrees")
        self.assertIn("node-a", self.leftover()["why"])
        self.assertIn("Kept Longhorn's record", onboard.cleanup("longhorn", "node-b", force=True)["message"])
        self.assertIn("vol-a-r-1", self.names(REPLICAS), "Force keeps it too")

    def test_the_record_is_kept_while_the_other_copy_is_being_rebuilt(self):
        self.rebuilding()
        self.keeps("vol-a")

    def test_the_records_are_kept_while_the_other_host_is_down_too(self):
        self.down("node-a")
        self.keeps("vol-a", "vol-b")

    def finishes_when_not_deleted(self, failure):
        self.kube.fail(f"{REPLICAS}/vol-a-r-1", failure, method="DELETE")
        log = self.remove()
        self.assertIn("Longhorn did not delete the copy records of vol-a, so they were kept.", log)
        self.assertEqual(["vol-a-r-1", "vol-a-r-2", "vol-b-r-1"], sorted(self.names(REPLICAS)), "the others went on")
        self.assertNotIn("Deleted Longhorn's record of node-b", log)

    def test_a_record_longhorn_refuses_to_delete_does_not_stop_the_removal(self):
        self.finishes_when_not_deleted(400)

    def test_a_server_error_on_a_record_does_not_stop_the_removal(self):
        self.finishes_when_not_deleted(500)

    def test_no_answer_on_a_record_does_not_stop_the_removal(self):
        self.finishes_when_not_deleted(TimeoutError("timed out"))

    def test_a_copy_lost_during_the_removal_keeps_its_record(self):
        """node-a goes down after the review's read and before the records are deleted."""
        def went(method, path, body):
            self.down("node-a")
        self.kube.react("DELETE", f"{NODES}/node-b", went)
        self.assertIn("with no healthy copy on another host (vol-a, vol-b)", self.remove())
        self.assertEqual(4, len(self.names(REPLICAS)))

    def test_a_disk_that_fails_during_the_removal_keeps_the_record(self):
        self.kube.react("DELETE", f"{NODES}/node-b", lambda *_: self.set_ready("False", "disk-10"))
        self.assertIn("with no healthy copy on another host (vol-b)", self.remove())
        self.assertIn("vol-b-r-2", self.names(REPLICAS))

    def test_a_disk_state_that_goes_missing_during_the_removal_keeps_the_records(self):
        self.kube.react("DELETE", f"{NODES}/node-b", lambda *_: self.set_ready(None, "disk-10"))
        self.assertIn("could not be read again", self.remove())
        self.assertEqual(4, len(self.names(REPLICAS)))

    def test_copies_that_cannot_be_read_again_keep_their_records(self):
        def unread(method, path, body):
            self.kube.fail(REPLICAS, 500, times=9)
        self.kube.react("DELETE", f"{NODES}/node-b", unread)
        result = onboard.remove_node("node-b", gone=True)
        self.kube.stop_failing()
        self.assertIn("could not be read again", " | ".join(result["log"]))
        self.assertEqual(4, len(self.names(REPLICAS)))
        self.assertTrue(self.jobs.done)


class LeftoverTests(Case):
    def setUp(self):
        super().setUp()
        self.kube.discard(f"{NODES}/node-b")

    def test_unread_copies_are_not_safe_to_delete(self):
        for path in (REPLICAS, VOLUMES, LH_NODES):
            with self.subTest(path):
                self.kube.fail(path, 500, times=99)
                report = onboard.cleanup_report()
                self.assertEqual([], report["stale_longhorn"])
                self.assertIn("could not be read", report["longhorn_unread"])
                with self.assertRaisesRegex(ValueError, "could not be read"):
                    onboard.cleanup("longhorn", "node-b", force=True)
                self.assertEqual([], self.kube.writes)
                self.kube.stop_failing()

    def test_a_disk_that_is_not_ready_or_has_no_state_keeps_the_record(self):
        self.set_ready("False", "disk-10")
        row = next(n for n in onboard.cleanup_report()["stale_longhorn"] if n["name"] == "node-b")
        self.assertEqual(["vol-b"], row["only_copies"])
        self.set_ready(None, "disk-10")
        self.assertIn("node-a", onboard.cleanup_report()["longhorn_unread"])
        with self.assertRaisesRegex(ValueError, "Try again"):
            onboard.cleanup("longhorn", "node-b", force=True)
        self.assertEqual([], self.kube.writes)

    def test_a_copy_in_doubt_does_not_hide_a_clean_host(self):
        self.kube.add({"apiVersion": "longhorn.io/v1beta2", "kind": "Node",
                       "metadata": {"name": "node-x", "namespace": "longhorn-system"}, "spec": {}, "status": {"conditions": []}})
        self.set_ready(None, "disk-10")
        report = onboard.cleanup_report()
        self.assertIn("node-a", report["longhorn_unread"])
        self.assertEqual([("node-x", 0)], [(n["name"], n["replicas"]) for n in report["stale_longhorn"]])
        self.assertIn("Deleted", onboard.cleanup("longhorn", "node-x")["message"])
        with self.assertRaisesRegex(ValueError, "Try again"):
            onboard.cleanup("longhorn", "node-b", force=True)

    def test_force_says_when_longhorn_refuses_and_keeps_the_rest(self):
        self.kube.fail(f"{REPLICAS}/vol-a-r-1", 400, method="DELETE")
        with self.assertRaisesRegex(ValueError, "Not deleted: vol-a"):
            onboard.cleanup("longhorn", "node-b", force=True)
        self.assertIn("node-b", self.names(LH_NODES))


if __name__ == "__main__":
    unittest.main()
