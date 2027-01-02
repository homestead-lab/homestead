"""An automatic update installs only once Longhorn holds every before-update
snapshot, ready to use (#1861). The job runs in the real job store, with the real
snapshot request, on the shared fake API; Longhorn's side is set by each test."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_alerts as ALERTS
import homestead_auth as AUTH
import homestead_autoupdate as AU
import homestead_kube as K
import homestead_longhorn as LH
import homestead_longhorn_volumes as LH_VOLUMES
import homestead_names as NAMES
import homestead_power_hold as POWER_HOLD
import homestead_schedules as SCHEDULES
import homestead_update_checks as CHECKS
import homestead_update_registry as REGISTRY
import homestead_updates as UPDATES
from fakes.snapshot_space import with_space
from homestead_recovery_space import BASE
from rebind import keep_bound
from test_job_cancel import OPS, Store

SNAPSHOTS = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system/snapshots"
DEP = "/apis/apps/v1/namespaces/lab/deployments/web"
IMAGE = "registry.example.com/web"
# What Longhorn says while it attaches a detached volume to snapshot it.
ATTACHING = ("failed to take snapshot because the volume engine pvc-a-e-0 is not running. "
             "Waiting for the volume to be attached")
# Longhorn v1.13.0, as read on a real cluster (names masked): a snapshot whose delete waits for an
# engine upgrade keeps readyToUse true and gets this error; the same wait before a snapshot is taken.
DELETE_DELAYED = ("snapshot deletion delayed: volume engine pvc-a-e-0 is upgrading from image  to "
                  "registry.example.com/longhorn-engine:v1.13.0")
CREATE_DELAYED = ("snapshot creation delayed: volume engine pvc-a-e-0 is upgrading from image  to "
                  "registry.example.com/longhorn-engine:v1.13.0")
LOST = "lost track of the corresponding snapshot info inside volume engine"


def claim(name, volume):
    return [{"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"namespace": "lab", "name": name},
             "spec": {"volumeName": volume}},
            {"apiVersion": "v1", "kind": "PersistentVolume", "metadata": {"name": volume},
             "spec": {"csi": {"driver": "driver.longhorn.io", "volumeHandle": volume}}}]


class Updates:
    """homestead_updates as the job uses it: an update is there until it is installed."""
    TRACKED = "homestead.io/update-sources"

    def __init__(self):
        self.installed = self.rolled_back = 0

    def _pod_containers(self, dep):
        return dep["spec"]["template"]["spec"]["containers"]

    def _annotation_json(self, dep, key):
        return json.loads((dep["metadata"].get("annotations") or {}).get(key) or "{}")

    def prepare_update(self, ns, name):
        if self.installed:
            raise ValueError("no image update is currently available")
        current, proposed = K.kget(DEP), K.kget(DEP)
        self._pod_containers(proposed)[0]["image"] = f"{IMAGE}@sha256:" + "b" * 64
        return {"current": current, "proposed": proposed, "before": {"app": f"{IMAGE}:latest"}}

    def commit_prepared(self, prepared):
        if prepared.get("action") == "rollback":
            self.rolled_back += 1
        else:
            self.installed += 1

    def prepare_rollback(self, ns, name):
        return {"current": K.kget(DEP), "action": "rollback"}


class SnapshotsFirst(Store):
    def setUp(self):
        super().setUp()
        keep_bound(self, AU)
        self.enterContext(mock.patch.object(LH, "kget", with_space(K.kget)))
        self.enterContext(mock.patch.object(LH, "ksend", K.ksend))
        for registry in (OPS.RESOLVERS, OPS.CANCEL_BLOCKS, OPS.CANCELLERS, AUTH._store_cache):
            self.enterContext(mock.patch.dict(registry))
        self.now = 1_000_000.0
        self.enterContext(mock.patch.object(AU.time, "time", lambda: self.now))
        self.updates, self.answers = Updates(), {}
        AU.bind(K.kget, K.ksend, self.updates, lambda: self.answers, LH_VOLUMES.create_snapshot,
                LH_VOLUMES.snapshots, lambda volume, name: None, NAMES)
        AU.register(OPS)
        self.kube.add({"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {
            "namespace": "lab", "name": "web", "uid": "dep-web", "annotations": {"homestead.io/update-mode": "auto", Updates.TRACKED: json.dumps({"app": f"{IMAGE}:latest"})}},
            "spec": {"replicas": 1, "template": {"spec": {
                "containers": [{"name": "app", "image": f"{IMAGE}:latest"}],
                "volumes": [{"name": n, "persistentVolumeClaim": {"claimName": f"web-{n}"}} for n in ("a", "b")]}}},
            "status": {}})
        for obj in claim("web-a", "pvc-a") + claim("web-b", "pvc-b"):
            self.kube.add(obj)

    def start(self, **ref):
        self.op = OPS.start(AU.KIND, "Update web automatically",
                            {"kind": "Deployment", "name": "web", "namespace": "lab"}, "/",
                            {"namespace": "lab", "name": "web", "phase": "snapshot", **ref})["id"]
        return self.op

    def round(self, after=3):
        """One round of the jobs loop on the leader, from the saved job."""
        self.now += after
        OPS.tick(lambda: True)
        return self.stored(self.op)

    def name(self, index):
        return f"before-update-{self.op[:12]}-{index}"

    def longhorn(self, index, **status):
        """Longhorn's answer for one snapshot it was asked for."""
        K.ksend("PATCH", f"{SNAPSHOTS}/{self.name(index)}/status", {"status": status}, "application/merge-patch+json")

    def ready(self, *indexes):
        for index in indexes:
            self.longhorn(index, readyToUse=True, creationTime="2026-12-20T10:00:00Z", error="")

    def asked_for(self):
        return [body["metadata"]["name"] for path, body in self.sent("POST") if path == SNAPSHOTS]

    def stopped(self, item, *words):
        self.assertEqual("failed", item["status"], item["message"])
        self.assertIn("Nothing was updated", item["message"])
        for word in words:
            self.assertIn(word, item["message"])
        self.assertEqual(0, self.updates.installed)

    def test_it_installs_only_once_every_snapshot_is_ready(self):
        self.start()
        item = self.round()
        self.assertEqual([self.name(0), self.name(1)], self.asked_for())
        self.assertEqual("running", item["status"])
        self.assertIn("Waiting for the snapshots of web-a, web-b", item["message"])
        self.ready(0)
        for _ in range(3):
            item = self.round()
        self.assertIn("Waiting for the snapshot of web-b", item["message"])
        self.assertEqual(0, self.updates.installed)
        self.ready(1)
        self.round()
        self.round()
        self.assertEqual(1, self.updates.installed)
        self.assertEqual(2, len(self.asked_for()), "each snapshot is asked for once, however long it takes")

    def test_a_failed_snapshot_stops_it_with_nothing_updated(self):
        self.start()
        self.round()
        self.ready(0)
        self.longhorn(1, readyToUse=False, error="no space left on the disk")
        self.stopped(self.round(), "the snapshot of web-b failed (no space left on the disk)")

    def test_a_ready_snapshot_with_an_error_left_over_is_ready(self):
        # Longhorn clears the error when it marks a snapshot ready; one written after does not undo that.
        self.start()
        self.round()
        self.ready(0)
        self.longhorn(1, readyToUse=True, creationTime="2026-12-20T10:00:00Z", error=DELETE_DELAYED)
        self.round()
        self.round()
        self.assertEqual(1, self.updates.installed)

    def test_a_ready_snapshot_that_is_being_deleted_stops_it(self):
        # The real shape: its delete waits for an engine upgrade, so readyToUse is still true.
        self.start()
        self.round()
        self.ready(0)
        self.longhorn(1, readyToUse=True, creationTime="2026-12-20T10:00:00Z", error=DELETE_DELAYED)
        snap = K.kget(f"{SNAPSHOTS}/{self.name(1)}")
        snap["metadata"]["deletionTimestamp"] = "2026-12-20T10:05:00Z"
        self.kube.discard(f"{SNAPSHOTS}/{self.name(1)}")
        self.kube.add(snap)
        self.stopped(self.round(), "the snapshot of web-b failed (it was removed)")

    def test_a_system_snapshot_shape_never_counts(self):
        # Real: readyToUse false, markRemoved true, no error.
        self.start()
        self.round()
        self.ready(0)
        self.longhorn(1, readyToUse=False, markRemoved=True, error="")
        self.stopped(self.round(), "the snapshot of web-b failed (it was removed)")

    def test_an_engine_upgrade_before_the_snapshot_is_a_wait(self):
        self.start()
        self.round()
        self.ready(0)
        self.longhorn(1, readyToUse=False, error=CREATE_DELAYED)
        item = self.round()
        self.assertEqual("running", item["status"], item["message"])
        self.ready(1)
        self.round()
        self.round()
        self.assertEqual(1, self.updates.installed)

    def test_a_snapshot_longhorn_lost_track_of_stops_it(self):
        self.start()
        self.round()
        self.ready(0)
        self.longhorn(1, readyToUse=False, creationTime="2026-12-20T10:00:00Z", error=LOST)
        self.stopped(self.round(), "web-b")

    def test_the_finish_names_a_ready_snapshot_with_an_error_left_over(self):
        # A job saved by the version before did not look: the message reads the snapshot then.
        self.start()
        self.round()
        self.ready(0, 1)
        self.longhorn(1, error=DELETE_DELAYED)
        job = self.stored(self.op)
        said = AU._snapshots_said({"snapshots": [{**row, "ready": False} for row in job["ref"]["snapshots"]]})
        self.assertIn(self.name(1), said)
        self.assertNotIn("could be confirmed", said)

    def test_one_that_is_removed_or_gone_stops_it(self):
        for gone in (False, True):
            with self.subTest(gone=gone):
                self.start()
                self.round()
                self.ready(0, 1)
                if gone:
                    self.kube.discard(f"{SNAPSHOTS}/{self.name(1)}")
                else:
                    self.longhorn(1, markRemoved=True)
                self.stopped(self.round(), "web-b")

    def test_one_that_is_never_ready_stops_it_after_the_limit(self):
        self.start()
        self.round()
        self.ready(0)
        self.assertEqual("running", self.round(after=AU.SNAPSHOT_WAIT - 10)["status"])
        self.stopped(self.round(after=20), "the snapshot of web-b was not ready after 10 minutes")

    def test_a_detached_volume_is_waited_for_while_longhorn_attaches_it(self):
        self.start()
        self.round()
        self.ready(0)
        self.longhorn(1, readyToUse=False, error=ATTACHING)
        self.assertEqual("running", self.round()["status"])
        self.ready(1)
        self.round()
        self.round()
        self.assertEqual(1, self.updates.installed)

    def test_a_volume_that_never_attaches_is_said(self):
        self.start()
        self.round()
        self.ready(0)
        self.longhorn(1, readyToUse=False, error=ATTACHING)
        self.stopped(self.round(after=AU.SNAPSHOT_WAIT + 1), "web-b was not ready", "still attaching the volume")

    def existing(self, index, volume, **status):
        self.kube.add({"apiVersion": "longhorn.io/v1beta2", "kind": "Snapshot", "metadata": {
            "namespace": "longhorn-system", "name": self.name(index)}, "spec": {"volume": volume}, "status": status})

    def test_one_that_already_exists_is_looked_at_before_it_is_trusted(self):
        for said, status, volume in (("failed", {"readyToUse": False, "error": "disk failure"}, "pvc-a"),
                                     ("waiting", {"readyToUse": False}, "pvc-a"),
                                     ("failed", {"readyToUse": True}, "pvc-other")):
            with self.subTest(status=status, volume=volume):
                self.start()
                self.existing(0, volume, **status)
                item = self.round()
                self.ready(1) if said == "waiting" else None
                if said == "waiting":
                    self.assertEqual("running", self.round()["status"])
                    self.assertEqual(0, self.updates.installed)
                    OPS.cancel(self.op, by="alice")
                else:
                    self.stopped(item, "web-a")

    def test_a_restart_in_the_middle_of_asking_carries_on(self):
        # The first snapshot was made, but Homestead stopped before it could save that.
        self.start()
        real = AU.longhorn_snapshot
        calls = []

        def dies(volume, name, annotations):
            if calls:
                raise KeyboardInterrupt
            calls.append(name)
            return real(volume, name, annotations)
        with mock.patch.object(AU, "longhorn_snapshot", dies), self.assertRaises(KeyboardInterrupt):
            OPS.tick(lambda: True)
        self.assertEqual("running", self.round()["status"])
        self.ready(0, 1)
        self.round()
        self.round()
        self.assertEqual(1, self.updates.installed)

    def test_a_read_that_fails_is_asked_again_and_not_taken_as_an_answer(self):
        self.start()
        self.round()
        self.ready(0, 1)
        self.kube.fail(f"{SNAPSHOTS}/{self.name(0)}", 500, times=1)
        self.assertEqual("running", self.round()["status"])
        self.assertEqual(0, self.updates.installed)
        self.round()
        self.round()
        self.assertEqual(1, self.updates.installed)

    def test_reads_that_keep_failing_past_the_limit_stop_it(self):
        self.start()
        self.round()
        self.kube.fail(f"{SNAPSHOTS}/{self.name(0)}", 500, times=99)
        self.assertEqual("running", self.round()["status"])
        self.stopped(self.round(after=AU.SNAPSHOT_WAIT + 1), "the snapshot of web-a could not be checked")

    def test_cancel_works_during_the_wait(self):
        self.start()
        self.round()
        self.assertTrue(next(row for row in OPS.snapshot() if row["id"] == self.op)["cancellable"])
        OPS.cancel(self.op, by="alice")
        self.ready(0, 1)
        item = self.round()
        self.assertEqual("cancelled", item["status"])
        self.assertEqual(0, self.updates.installed)

    # Jobs saved by the version before this one --------------------------------

    def saved_by_the_old_version(self, phase, **ref):
        self.start(phase=phase, skipped=[], **ref)
        rows = [{"claim": f"web-{c}", "volume": f"pvc-{c}", "snapshot": self.name(i)} for i, c in enumerate("ab")]
        items = OPS.stored()
        items[-1]["ref"]["snapshots"] = rows
        from fakes.job_store import put
        put(OPS, items)

    def test_an_old_job_that_has_not_installed_yet_looks_at_its_snapshots_first(self):
        for phase, ref in (("snapshotting", {}), ("update", {}), ("updating", {}), ("updating", {"before": {"app": "x"}})):
            with self.subTest(phase=phase, ref=ref):
                self.updates.installed = 0
                self.saved_by_the_old_version(phase, **ref)
                self.existing(0, "pvc-a", readyToUse=True)
                self.existing(1, "pvc-b", readyToUse=False)
                for _ in range(3):
                    item = self.round()
                self.assertEqual(("running", 0), (item["status"], self.updates.installed), item["message"])
                self.ready(1)
                self.round()
                self.round()
                self.assertEqual(1, self.updates.installed)
                self.drop_job()

    def drop_job(self):
        from fakes.job_store import put
        put(OPS, [item for item in OPS.stored() if item["id"] != self.op])

    def test_an_old_job_that_installed_names_only_snapshots_that_are_there(self):
        self.saved_by_the_old_version("watch", updated_at=self.now, rolled_at=self.now)
        self.existing(0, "pvc-a", readyToUse=True)
        self.existing(1, "pvc-b", readyToUse=False, error="disk failure")
        item = self.round()      # its pods are not ready, so it is rolled back
        self.assertEqual(("failed", 1), (item["status"], self.updates.rolled_back))
        self.assertIn(f"web-a ({self.name(0)})", item["message"])
        self.assertNotIn(self.name(1), item["message"])
        self.assertIn("No usable snapshot from before the update could be confirmed for web-b", item["message"])
        self.assertIn("Restore them from Data Protection", item["message"])

    def test_a_roll_back_with_no_usable_snapshot_does_not_say_to_restore_one(self):
        self.saved_by_the_old_version("rolling-back", why="it stopped answering")
        self.kube.fail(f"{SNAPSHOTS}/{self.name(0)}", 500, times=99)
        item = self.round()
        self.assertEqual(("failed", 1), (item["status"], self.updates.rolled_back))
        self.assertIn("could be confirmed for web-a, web-b", item["message"])
        self.assertNotIn("Restore them", item["message"])

    def test_a_restart_just_after_the_roll_back_still_says_it_was_rolled_back(self):
        self.saved_by_the_old_version("rolled-back", why="it stopped answering")
        self.existing(0, "pvc-a", readyToUse=True)
        self.existing(1, "pvc-b", readyToUse=True)
        item = self.round()
        self.assertIn("Rolled back: after the update it stopped answering", item["message"])
        self.assertEqual(0, self.updates.rolled_back, "not rolled back a second time")

    # Changed by a person during the wait ---------------------------------------

    def change(self, spec=None, annotations=None, image=None):
        body = {}
        if spec:
            body["spec"] = spec
        if annotations:
            body["metadata"] = {"annotations": annotations}
        if image:
            body["spec"] = {"template": {"spec": {"containers": [{"name": "app", "image": image}]}}}
        K.ksend("PATCH", DEP, body, "application/strategic-merge-patch+json")

    def recreated(self):
        dep = {k: v for k, v in K.kget(DEP).items()}
        self.kube.discard(DEP)
        dep["metadata"] = {"namespace": "lab", "name": "web", "uid": "dep-other", "annotations": dep["metadata"]["annotations"]}
        self.kube.add(dep)

    CHANGES = (("web is stopped", lambda t: t.change(spec={"replicas": 0})),
               ("web was removed", lambda t: t.kube.discard(DEP)),
               ("web was removed and made again", recreated),
               ("automatic updates were switched off", lambda t: t.change(annotations={"homestead.io/update-mode": None})),
               ("the image of web was changed", lambda t: t.change(image=f"{IMAGE}:other")))

    def called_off(self, item, why):
        self.assertEqual("cancelled", item["status"], item["message"])
        self.assertIn("Nothing was updated", item["message"])
        self.assertIn(why, item["message"])
        self.assertEqual(0, self.updates.installed)
        self.assertEqual([], [f for f in ALERTS.job_facts(OPS.snapshot()) if f["key"].endswith(self.op)], "no alert")

    def test_an_app_changed_during_the_wait_is_left_alone_without_an_alert_or_a_hold(self):
        original = K.kget(DEP)
        for why, change in self.CHANGES:
            with self.subTest(why):
                self.kube.discard(DEP)
                self.kube.add(json.loads(json.dumps(original)))
                _, offered = self.pick("sha256:one")
                self.start(offered=offered, window_closes=self.now + 3600)
                self.round()
                self.ready(0, 1)
                self.round()
                change(self)
                self.called_off(self.round(), why)
                self.assertIsNotNone(self.pick("sha256:one")[0], "started again later, it is updated as usual")

    def test_a_snapshot_that_fails_because_the_app_was_stopped_is_not_a_failed_update(self):
        self.start()
        self.round()
        self.change(spec={"replicas": 0})
        self.longhorn(0, readyToUse=False, error="the volume was detached")
        self.called_off(self.round(), "web is stopped")

    def test_an_app_removed_before_its_first_step_is_not_a_failed_update(self):
        self.start()
        self.kube.discard(DEP)
        self.called_off(self.round(), "web was removed")
        self.assertEqual([], self.asked_for())

    def test_a_check_that_fails_on_a_stopped_app_is_not_a_failed_update(self):
        # The real check can refuse a stopped app (no fixed image to roll back to).
        self.start()
        self.round()
        self.ready(0, 1)
        self.round()
        self.change(spec={"replicas": 0})
        with mock.patch.object(self.updates, "prepare_update", side_effect=ValueError("No fixed recovery image")):
            self.called_off(self.round(), "web is stopped")

    def test_a_change_between_the_look_and_the_install_is_looked_at_again(self):
        # The write is refused when the app changed after it was read; the next round sees why.
        self.start()
        self.round()
        self.ready(0, 1)
        self.round()

        def refused(prepared):
            self.change(spec={"replicas": 0})
            K.ksend("PUT", DEP, prepared["proposed"])
        with mock.patch.object(self.updates, "commit_prepared", refused):
            self.assertEqual("running", self.round()["status"])
        self.called_off(self.round(), "web is stopped")

    # Trying again -------------------------------------------------------------

    def pick(self, offered):
        row = {"ns": "lab", "name": "web", "update_mode": "auto", "desired": 1, "ready": 1}
        image = {"container": "app", "available": True, "candidate": f"{IMAGE}:latest", "source": f"{IMAGE}:latest",
                 "remote_digest": offered, "error": ""}
        report = {"workloads": [{"ns": "lab", "name": "web", "images": [image]}]}
        return AU.pick([row], report, {}, OPS.snapshot(), True, "maintenance_window"), AU.offered(report, "lab", "web")

    def test_after_a_failed_snapshot_it_waits_for_the_next_window_or_a_newer_update(self):
        _, offered = self.pick("sha256:one")
        self.start(offered=offered, window_closes=self.now + 3600)
        self.round()
        self.longhorn(0, readyToUse=False, error="disk failure")
        self.stopped(self.round(), "not tried again for this app until the update window closes")
        self.assertIsNone(self.pick("sha256:one")[0], "each try would leave one more snapshot behind")
        self.assertIsNotNone(self.pick("sha256:two")[0])
        self.now += 4000
        self.assertIsNotNone(self.pick("sha256:one")[0])

    def test_a_snapshot_refused_for_a_full_disk_waits_for_the_next_window(self):
        # Homestead's own check refuses it before Longhorn is asked, so a try a minute would fail the same way.
        _, offered = self.pick("sha256:one")
        full = with_space(K.kget)

        def read(path, *args, **kwargs):
            got = full(path, *args, **kwargs)
            if path == BASE + "/nodes":
                got["items"][0]["status"]["diskStatus"]["x"]["storageAvailable"] = 10
            return got
        self.start(offered=offered, window_closes=self.now + 3600)
        with mock.patch.object(LH, "kget", read):
            self.stopped(self.round(), "must be above 20%", "not tried again for this app until the update window closes")
        self.assertEqual([], self.asked_for())
        self.assertIsNone(self.pick("sha256:one")[0])
        self.assertIsNotNone(self.pick("sha256:two")[0])
        self.now += 4000
        self.assertIsNotNone(self.pick("sha256:one")[0])

    def test_a_stuck_share_waits_for_the_next_window(self):
        _, offered = self.pick("sha256:one")
        self.start(offered=offered, window_closes=self.now + 3600)
        with mock.patch.object(AU, "_claims_volumes", side_effect=AU.SHARE_HEALTH.Blocked("web-a may block new connections.")):
            self.stopped(self.round(), "may block new connections", "not tried again")
        self.assertIsNone(self.pick("sha256:one")[0])

    def test_a_share_found_stuck_just_before_the_install_waits_too(self):
        _, offered = self.pick("sha256:one")
        self.start(offered=offered, window_closes=self.now + 3600)
        self.round()
        self.ready(0, 1)
        self.round()
        with mock.patch.object(self.updates, "prepare_update", side_effect=AU.SHARE_HEALTH.Blocked("web-a may block new connections.")):
            self.stopped(self.round(), "may block new connections. While this job", "not tried again")
        self.assertIsNone(self.pick("sha256:one")[0])

    def test_a_snapshot_paused_for_a_storage_recovery_is_tried_again_soon(self):
        _, offered = self.pick("sha256:one")
        self.start(offered=offered, window_closes=self.now + 3600)
        with mock.patch.object(LH_VOLUMES.RECOVERY_SPACE, "policy", return_value=(25, 20, {"phase": "open"})):
            item = self.round()
        self.stopped(item, "while storage recovers")
        self.assertNotIn("not tried again", item["message"])
        self.assertIsNotNone(self.pick("sha256:one")[0])

    def test_a_disk_check_that_could_not_be_read_is_tried_again_soon(self):
        _, offered = self.pick("sha256:one")
        self.start(offered=offered, window_closes=self.now + 3600)
        with mock.patch.object(LH, "kget", side_effect=AU.KUBE.Incomplete("Refresh and try again.")):
            self.assertNotIn("not tried again", self.round()["message"])
        self.assertIsNotNone(self.pick("sha256:one")[0])

    def test_a_snapshot_longhorn_refused_is_tried_again_soon_as_before(self):
        _, offered = self.pick("sha256:one")
        self.start(offered=offered, window_closes=self.now + 3600)
        self.kube.fail(SNAPSHOTS, 500, method="POST")
        item = self.round()
        self.stopped(item, "the snapshot of web-a could not be made")
        self.assertNotIn("not tried again", item["message"])
        self.assertIsNotNone(self.pick("sha256:one")[0])


class RealRollout(Store):
    """The whole round trip with the real update check, rollout and roll-back on the
    fake API: only the registry's answers and the app's pods are stand-ins."""
    OLD, NEW = "sha256:" + "a" * 64, "sha256:" + "b" * 64

    def setUp(self):
        super().setUp()
        for module in (AU, UPDATES):
            keep_bound(self, module)
        for registry in (OPS.RESOLVERS, OPS.CANCEL_BLOCKS, OPS.CANCELLERS, AUTH._store_cache):
            self.enterContext(mock.patch.dict(registry))
        self.now, self.remote = 1_000_000.0, self.NEW
        self.enterContext(mock.patch.object(AU.time, "time", lambda: self.now))
        # A tag answers with its newest build, a digest with itself.
        self.enterContext(mock.patch.object(REGISTRY, "manifest_info", lambda ref, *a, **k: {
            "digest": ref.split("@")[1] if "@" in ref else self.remote, "children": []}))
        self.enterContext(mock.patch.object(REGISTRY, "_secret_credentials", lambda *a, **k: {}))
        self.enterContext(mock.patch.object(CHECKS, "refresh_soon", lambda ns, name: None))
        self.enterContext(mock.patch.object(UPDATES, "refresh_soon", lambda ns, name: None))
        UPDATES.bind(K.kget, K.ksend, "lab", self.tmp.name)
        AU.bind(K.kget, K.ksend, UPDATES, lambda: {}, None, None, None, NAMES)
        AU.register(OPS)
        self.kube.add({"apiVersion": "apps/v1", "kind": "Deployment",
                       "metadata": {"namespace": "lab", "name": "web", "uid": "dep-web",
                                    "annotations": {"homestead.io/update-mode": "auto",
                                                    UPDATES.TRACKED: json.dumps({"app": f"{IMAGE}:latest"})}},
                       "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "web"}}, "template": {
                           "metadata": {"labels": {"app": "web"}},
                           "spec": {"containers": [{"name": "app", "image": f"{IMAGE}@{self.OLD}"}]}}},
                       "status": {"replicas": 1}})
        self.closes = self.now + 4 * 3600

    def a_minute(self):
        """The leader's auto-update tick, then a round of the jobs loop."""
        self.now += 60
        row = {"ns": "lab", "name": "web", "update_mode": "auto", "desired": 1, "ready": 1}
        report = {"workloads": [CHECKS._check_deployment(K.kget(DEP), [], True, persist=False)]}
        if AU.pick([row], report, {}, OPS.snapshot(), self.now < self.closes, "maintenance_window"):
            OPS.start(AU.KIND, "Update web automatically", {"kind": "Deployment", "name": "web", "namespace": "lab"}, "/",
                      {"namespace": "lab", "name": "web", "phase": "snapshot",
                       "offered": AU.offered(report, "lab", "web"), "window_closes": self.closes})
        OPS.tick(lambda: True)

    def images(self):
        """The image of each rollout sent, in order."""
        return [body["spec"]["template"]["spec"]["containers"][0]["image"].split("@")[1]
                for path, body in self.sent("PUT") if path == DEP]


class RolledBackOnce(RealRollout):
    def test_an_update_that_was_rolled_back_is_not_installed_again_in_the_same_window(self):
        for _ in range(60):          # its new pods never become ready
            self.a_minute()
        self.assertEqual([self.NEW, self.OLD], self.images(), "installed once and rolled back once")
        jobs = [job for job in OPS.snapshot() if job["kind"] == AU.KIND]
        self.assertEqual(["failed"], [job["status"] for job in jobs])
        self.assertIn("Rolled back", jobs[0]["message"])
        self.assertIn("not tried again for this app until the update window closes", jobs[0]["message"])
        self.assertIn("You can still install it from Containers", jobs[0]["message"])
        # A person still can.
        UPDATES.commit_prepared(UPDATES.prepare_update("lab", "web"))
        self.assertEqual(self.NEW, self.images()[-1])

    def test_a_newer_update_or_the_next_window_goes_again(self):
        for _ in range(20):
            self.a_minute()
        self.assertEqual([self.NEW, self.OLD], self.images())
        self.remote = "sha256:" + "c" * 64
        for _ in range(4):
            self.a_minute()
        self.assertEqual(self.remote, self.images()[-1], "a newer update is tried at once")
        for _ in range(20):
            self.a_minute()
        self.now, self.closes = self.closes + 86400, self.closes + 2 * 86400
        before = len(self.images())
        for _ in range(4):
            self.a_minute()
        self.assertEqual([self.remote], self.images()[before:], "and the same one in the next window")


class Watched(RealRollout):
    """A person changes the app after the update is installed, while the job still
    watches it. Their change stands: no roll-back over it, and no alert."""

    def installed(self, rolled_out=False):
        while not self.images():
            self.a_minute()
        self.now += 3                 # the job's first look at it, a round later
        OPS.tick(lambda: True)
        if rolled_out:
            self.pods()
            self.a_minute()
            self.assertIn("pods are ready", self.job_()["message"])

    def pods(self, ready=1):
        """The app's pods, as its Deployment tells them."""
        generation = K.kget(DEP)["metadata"].get("generation", 0)
        K.ksend("PATCH", DEP + "/status", {"status": {"observedGeneration": generation, **{key: ready for key in (
            "replicas", "updatedReplicas", "readyReplicas", "availableReplicas")}}}, "application/merge-patch+json")

    def change(self, **spec):
        K.ksend("PATCH", DEP, {"spec": spec}, "application/strategic-merge-patch+json")

    def set_image(self, image):
        self.change(template={"spec": {"containers": [{"name": "app", "image": image}]}})

    def job_(self):
        jobs = [job for job in OPS.snapshot() if job["kind"] == AU.KIND]
        self.assertEqual(1, len(jobs))
        return jobs[0]

    def left(self, *words):
        """It ended by itself, over nobody's change and with no alert."""
        job = self.job_()
        self.assertEqual("cancelled", job["status"], job["message"])
        self.assertIn("The new version of web was never checked", job["message"])
        for word in words:
            self.assertIn(word, job["message"])
        self.assertEqual([self.NEW], self.images(), "not rolled back")
        self.assertEqual([], [f for f in ALERTS.job_facts(OPS.snapshot()) if f["key"].startswith("jobs:")])



class ChangedWhileWatched(Watched):
    """A person changes the app after the update is installed, while the job still
    watches it. Their change stands: no roll-back over it, and no alert."""

    def test_an_app_stopped_before_its_new_pods_are_ready_is_left_stopped_on_the_new_version(self):
        self.installed()
        self.change(replicas=0)
        self.pods(0)
        for _ in range(15):
            self.a_minute()
        self.left("web was stopped", "left stopped, on the new version")
        self.assertEqual(0, K.kget(DEP)["spec"]["replicas"])

    def test_an_app_stopped_while_it_is_asked_to_answer_is_left_too(self):
        self.installed(rolled_out=True)
        self.change(replicas=0)
        self.pods(0)
        self.a_minute()
        self.left("web was stopped")

    def test_an_app_stopped_after_the_update_is_not_held_off(self):
        self.installed()
        self.change(replicas=0)
        self.a_minute()
        self.change(replicas=1)         # started again: nobody watches it any more, and nothing is waiting
        for _ in range(15):
            self.a_minute()
        self.left("is not rolled back if it fails once you start it")
        self.remote = "sha256:" + "c" * 64
        for _ in range(3):
            self.a_minute()
        self.assertEqual(self.remote, self.images()[-1])

    def test_stopped_and_started_between_two_looks_it_is_still_watched(self):
        self.installed()
        self.change(replicas=0)
        self.change(replicas=1)
        self.a_minute()
        self.assertEqual("running", self.job_()["status"], self.job_()["message"])
        self.pods()
        for _ in range(4):
            self.a_minute()
        self.assertEqual("succeeded", self.job_()["status"], self.job_()["message"])

    def test_restarted_by_hand_once_it_was_ready_it_is_given_its_time_again(self):
        # A restart, or a stop and a start between two looks: no ready pod, but not a failure.
        self.installed(rolled_out=True)
        self.change(replicas=0)
        self.change(replicas=1)
        self.pods(0)
        self.a_minute()
        self.assertEqual("running", self.job_()["status"], self.job_()["message"])
        self.assertEqual([self.NEW], self.images())
        self.pods()
        for _ in range(4):
            self.a_minute()
        self.assertEqual("succeeded", self.job_()["status"], self.job_()["message"])

    def test_one_that_fails_after_that_restart_is_rolled_back(self):
        self.installed(rolled_out=True)
        self.change(replicas=0)
        self.change(replicas=1)
        self.pods(0)
        for _ in range(15):
            self.a_minute()
        self.assertEqual("failed", self.job_()["status"])
        self.assertEqual([self.NEW, self.OLD], self.images())

    def test_changes_that_keep_coming_do_not_put_off_the_roll_back_for_ever(self):
        self.installed(rolled_out=True)
        for _ in range(60):
            if self.job_()["status"] != "running":
                break
            self.pods()
            self.a_minute()
            self.change(template={"metadata": {"annotations": {     # something restarts it over and over
                NAMES.key("restartedAt"): str(self.now)}}})
            self.pods(0)
            self.a_minute()
        self.assertEqual("failed", self.job_()["status"])

    def test_a_failing_app_is_still_rolled_back(self):
        # Wanted, but with no pod that stays ready: not something a person did.
        self.installed(rolled_out=True)
        self.pods(0)
        self.a_minute()
        self.assertEqual("failed", self.job_()["status"])
        self.assertEqual([self.NEW, self.OLD], self.images())

    def test_an_app_removed_is_not_a_failed_update(self):
        self.installed()
        self.kube.discard(DEP)
        OPS.tick(lambda: True)
        self.left("web was removed")

    def test_an_app_made_again_under_the_same_name_is_not_touched(self):
        self.installed()
        dep = K.kget(DEP)
        self.kube.discard(DEP)
        dep["metadata"] = {"namespace": "lab", "name": "web", "uid": "dep-other"}
        self.kube.add(dep)
        OPS.tick(lambda: True)
        self.left("web was removed and made again")

    def test_an_image_a_person_set_stands(self):
        self.installed()
        self.set_image(f"{IMAGE}:mine")
        for _ in range(15):
            self.now += 60
            OPS.tick(lambda: True)
        self.left("the image of web was changed")
        self.assertEqual(f"{IMAGE}:mine", K.kget(DEP)["spec"]["template"]["spec"]["containers"][0]["image"])

    def test_a_person_who_rolled_it_back_does_not_get_it_again_in_the_same_window(self):
        self.installed()
        UPDATES.commit_prepared(UPDATES.prepare_rollback("lab", "web"))
        for _ in range(30):
            self.a_minute()
        job = self.job_()
        self.assertEqual("cancelled", job["status"], job["message"])
        self.assertIn("not tried again for this app until the update window closes", job["message"])
        self.assertEqual([self.NEW, self.OLD], self.images())

    def test_a_change_just_before_the_roll_back_is_seen(self):
        # Between the job's look and its roll-back, or while Homestead restarts in between.
        real = OPS.checkpoint

        def stopped_meanwhile(item, *args):
            real(item, *args)
            if item["ref"].get("phase") == "rolling-back":
                self.change(replicas=0)
        self.installed()
        with mock.patch.object(OPS, "checkpoint", stopped_meanwhile):
            for _ in range(12):
                self.a_minute()
        self.left("web was stopped")

    def test_a_roll_back_whose_reply_was_lost_is_not_undone(self):
        self.installed()
        self.kube.fail(DEP, 500, method="PUT", applied=True)
        for _ in range(15):
            self.a_minute()
        self.assertEqual("failed", self.job_()["status"])
        self.assertIn("Rolled back", self.job_()["message"])
        self.assertIn(self.OLD, K.kget(DEP)["spec"]["template"]["spec"]["containers"][0]["image"])


class HostHold(Watched):
    """A host restart (or a UPS hold) stops the app through the real power hold, and
    starts it again when the host is back."""

    def setUp(self):
        super().setUp()
        keep_bound(self, POWER_HOLD)
        POWER_HOLD.bind(K.kget, K.ksend)
        self.item = {"kind": "Deployment", "ns": "lab", "name": "web"}

    def hold(self):
        self.held = [POWER_HOLD.stop(self.item, "host-restart-1")]
        self.pods(0)

    def back(self):
        self.assertEqual((["lab/web"], []), POWER_HOLD.restore(self.held, "host-restart-1"))


class StoppedByHomestead(HostHold):
    """Nobody stopped it, so it is still watched."""

    def test_held_for_its_host_it_is_watched_again_once_started_and_rolled_back_if_it_fails(self):
        self.installed()
        self.hold()
        for _ in range(30):                      # longer than the rollout gets
            self.a_minute()
        job = self.job_()
        self.assertEqual("running", job["status"], job["message"])
        self.assertIn("stopped while its host restarts", job["message"])
        self.assertEqual([self.NEW], self.images())
        self.back()
        for _ in range(9):                       # its full time again, from the start
            self.a_minute()
        self.assertEqual("running", self.job_()["status"], self.job_()["message"])
        for _ in range(3):
            self.a_minute()
        self.assertEqual("failed", self.job_()["status"])
        self.assertEqual([self.NEW, self.OLD], self.images())
        self.assertTrue([f for f in ALERTS.job_facts(OPS.snapshot()) if f["key"].startswith("jobs:")])

    def test_held_after_it_was_ready_it_is_checked_as_usual_once_back(self):
        self.installed(rolled_out=True)
        self.hold()
        for _ in range(10):
            self.a_minute()
        self.assertEqual("running", self.job_()["status"], self.job_()["message"])
        self.back()
        self.a_minute()
        self.pods()
        for _ in range(4):
            self.a_minute()
        self.assertEqual("succeeded", self.job_()["status"], self.job_()["message"])
        self.assertEqual([self.NEW], self.images())

    def test_held_until_the_window_closes_it_ends_unchecked_and_not_rolled_back(self):
        self.installed()
        self.hold()
        while self.now < self.closes + 60:
            self.now += 600
            self.a_minute()
        job = self.job_()
        self.assertEqual("cancelled", job["status"], job["message"])
        self.assertIn("was not checked, because its host was restarted", job["message"])
        self.assertIn("not rolled back", job["message"])
        self.assertEqual([self.NEW], self.images())
        self.assertEqual([], [f for f in ALERTS.job_facts(OPS.snapshot()) if f["key"].startswith("jobs:")])

    def test_one_that_fails_and_is_then_held_is_still_rolled_back(self):
        # Rolling back is decided before the hold: the held app gets its old image.
        real = OPS.checkpoint

        def held_meanwhile(item, *args):
            real(item, *args)
            if item["ref"].get("phase") == "rolling-back" and not hasattr(self, "held"):
                self.hold()
        self.installed()
        with mock.patch.object(OPS, "checkpoint", held_meanwhile):
            for _ in range(12):
                self.a_minute()
        self.assertEqual("failed", self.job_()["status"], self.job_()["message"])
        self.assertEqual([self.NEW, self.OLD], self.images())


class StaleHoldMark(HostHold):
    def test_a_person_s_stop_with_a_mark_left_from_an_earlier_hold_is_theirs(self):
        # Held for a host before the update, then started by hand: the mark stays on.
        self.hold()
        self.change(replicas=1)
        self.pods()
        self.installed()
        self.change(replicas=0)
        self.pods(0)
        self.a_minute()
        self.left("web was stopped. It is left stopped")

    def test_started_by_hand_during_a_hold_then_stopped_by_hand_is_theirs(self):
        self.installed()
        self.hold()
        self.a_minute()
        self.change(replicas=1)       # a person's Start: the mark stays
        self.a_minute()
        self.change(replicas=0)
        self.pods(0)
        self.a_minute()
        self.left("web was stopped. It is left stopped")


class StoppedBySchedule(Watched):
    def test_a_stop_by_its_schedule_is_left_as_a_person_would_be(self):
        self.enterContext(mock.patch.object(SCHEDULES, "DATA_DIR", self.tmp.name))
        self.installed()
        stop = __import__("time").strftime("%H:%M", __import__("time").gmtime(self.now))
        item = {"kind": "app", "ns": "lab", "name": "web",
                "schedule": {"stop": stop, "start": None, "days": list(range(7)), "tz": "UTC", "since": 0}}
        SCHEDULES.tick([item], lambda item, action: self.change(replicas=0) or "stopped web", now=self.now)
        self.pods(0)
        self.a_minute()
        self.left("web was stopped by its schedule", "left stopped, on the new version")


class ChangedOtherwise(Watched):
    def test_a_setting_a_person_changed_is_left_and_not_rolled_back(self):
        self.installed()
        self.change(template={"spec": {"containers": [{"name": "app", "env": [{"name": "MODE", "value": "b"}]}]}})
        self.pods(0)
        for _ in range(15):
            self.a_minute()
        self.left("web was changed after the update was installed", "It is left as it was changed")
        self.assertEqual([{"name": "MODE", "value": "b"}], K.kget(DEP)["spec"]["template"]["spec"]["containers"][0]["env"])

    def test_resources_too(self):
        self.installed(rolled_out=True)
        self.change(template={"spec": {"containers": [{"name": "app", "resources": {"limits": {"memory": "1Gi"}}}]}})
        self.pods(0)
        self.a_minute()
        self.left("web was changed after the update was installed")

    def test_a_move_to_another_host_is_said_so(self):
        self.installed()
        self.change(template={"metadata": {"annotations": {NAMES.key("movedAt"): "2026-12-20T10:00:00Z"}},
                              "spec": {"nodeSelector": {"kubernetes.io/hostname": "node-b"}}})
        self.pods(0)
        self.a_minute()
        self.left("web was moved to another host")

    def test_what_an_admission_webhook_adds_on_install_is_no_change_of_a_person(self):
        real = K.ksend

        def webhook(method, path, body=None, *args, **kwargs):
            if method == "PUT" and path == DEP:
                body["spec"]["template"]["spec"]["containers"][0]["env"] = [{"name": "INJECTED", "value": "1"}]
            return real(method, path, body, *args, **kwargs)
        with mock.patch.object(UPDATES, "ksend", webhook):
            while not self.images():
                self.a_minute()
        for _ in range(15):           # its pods never become ready
            self.a_minute()
        self.assertEqual("failed", self.job_()["status"], self.job_()["message"])
        self.assertEqual([self.NEW, self.OLD], self.images())

    def test_a_restart_by_hand_is_no_change_of_its_settings(self):
        self.installed(rolled_out=True)
        self.change(template={"metadata": {"annotations": {NAMES.key("restartedAt"): "2026-12-20T10:00:00Z"}}})
        self.pods(0)
        self.a_minute()
        self.assertEqual("running", self.job_()["status"], self.job_()["message"])
        self.pods()
        for _ in range(4):
            self.a_minute()
        self.assertEqual("succeeded", self.job_()["status"], self.job_()["message"])


class TagLost(RealRollout):
    def test_an_app_whose_tag_was_found_again_is_updated_as_the_same_tag(self):
        # #1867: rolled back by an earlier version, so with no tag of its own recorded.
        old = f"{IMAGE}@{self.OLD}"
        K.ksend("PATCH", DEP, {"metadata": {"annotations": {UPDATES.TRACKED: "{}", UPDATES.PREVIOUS: json.dumps(
            {"images": {"app": f"{IMAGE}@{self.NEW}"}, "sources": {"app": f"{IMAGE}:latest"}})}}}, "application/merge-patch+json")
        UPDATES.ROLLOUTS._history({"action": "rollback", "namespace": "lab", "deployment": "web", "after": {"app": old}})
        for _ in range(4):
            self.a_minute()
        self.assertEqual([self.NEW], self.images(), [job["message"] for job in OPS.snapshot()])


if __name__ == "__main__":
    unittest.main()
