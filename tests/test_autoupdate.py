import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

import homestead_autoupdate as AU
import homestead_names as NAMES
sys.path.insert(0, str(ROOT / "tests"))
from rebind import keep_bound


def workload(name="sonarr", mode="auto", **extra):
    row = {"ns": "lab", "name": name, "update_mode": mode, "desired": 1, "ready": 1}
    row.update(extra)
    return row


def entry(name="sonarr", candidate="lscr.io/linuxserver/sonarr:latest", source="lscr.io/linuxserver/sonarr:latest", **extra):
    row = {"ns": "lab", "name": name, "available": True, "managed": "",
           "images": [{"container": "app", "available": True, "candidate": candidate, "source": source, "error": ""}]}
    row.update(extra)
    return row


class PickTests(unittest.TestCase):
    def setUp(self):
        keep_bound(self, AU)
        AU.names = NAMES

    def pick(self, workloads, entries, answers=None, ops=(), window=True, policy="maintenance_window"):
        return AU.pick(workloads, {"workloads": entries}, answers or {}, list(ops), window, policy)

    def test_an_auto_app_with_a_same_tag_update_inside_the_window(self):
        self.assertEqual("sonarr", self.pick([workload()], [entry()])["name"])

    def test_never_outside_the_window_or_when_policy_is_notify_only(self):
        self.assertIsNone(self.pick([workload()], [entry()], window=False))
        self.assertIsNone(self.pick([workload()], [entry()], policy="notify_only"))

    def test_a_new_build_of_a_pinned_tag_is_the_same_tag(self):
        # #874: pinned as tag@digest, the check follows the tag itself.
        pinned = "postgres:16-alpine@sha256:" + "a" * 64
        self.assertEqual("sonarr", self.pick([workload()], [entry(candidate="postgres:16-alpine", source=pinned)])["name"])

    def test_a_new_version_waits_for_someone(self):
        self.assertIsNone(self.pick([workload()], [entry(candidate="lscr.io/linuxserver/sonarr:5.0", source="lscr.io/linuxserver/sonarr:4.0")]))

    def test_what_is_never_updated_on_its_own(self):
        cases = [
            ([workload(mode="manual")], [entry()], {}),
            ([workload()], [entry(managed="flux")], {}),
            ([workload(ready=0)], [entry()], {}),
            ([workload(desired=0, ready=0)], [entry()], {}),
            ([workload(self=True)], [entry()], {}),
            ([workload()], [entry()], {"lab/sonarr": {"state": "down"}}),
            ([workload()], [entry()], {"lab/sonarr": {"state": "unknown"}}),
        ]
        for workloads, entries, answers in cases:
            with self.subTest(case=(workloads, entries, answers)):
                self.assertIsNone(self.pick(workloads, entries, answers))

    def test_an_app_without_a_check_is_judged_by_readiness(self):
        self.assertIsNotNone(self.pick([workload()], [entry()], {"lab/sonarr": {"state": "off", "why": "no address to ask"}}))
        self.assertIsNone(self.pick([workload()], [entry()], {"lab/sonarr": {"state": "off", "why": "stopped"}}))

    def test_one_at_a_time(self):
        self.assertIsNone(self.pick([workload()], [entry()], ops=[{"kind": AU.KIND, "status": "running"}]))
        self.assertIsNotNone(self.pick([workload()], [entry()], ops=[{"kind": AU.KIND, "status": "failed"}]))

    def cancelled(self, closes=2000.0, offered=None, name="sonarr"):
        """A person's cancel of this app's automatic update, as the job list shows it."""
        return {"kind": AU.KIND, "status": "cancelled", "auto_update": {
            "namespace": "lab", "name": name, "window_closes": closes,
            "offered": offered if offered is not None else AU.offered({"workloads": [entry()]}, "lab", "sonarr")}}

    def test_a_cancelled_update_is_not_started_again_in_the_same_window(self):
        # #1716: a cancel before install said the update was not installed; the next tick installed it.
        picked = AU.pick([workload()], {"workloads": [entry()]}, {}, [self.cancelled()], True, "maintenance_window", now=1000.0)
        self.assertIsNone(picked)

    def test_another_app_still_goes(self):
        picked = AU.pick([workload(), workload("radarr")], {"workloads": [entry(), entry("radarr")]}, {},
                         [self.cancelled()], True, "maintenance_window", now=1000.0)
        self.assertEqual("radarr", picked["name"])

    def test_it_goes_again_once_the_window_has_closed(self):
        picked = AU.pick([workload()], {"workloads": [entry()]}, {}, [self.cancelled(closes=900.0)], True,
                         "maintenance_window", now=1000.0)
        self.assertEqual("sonarr", picked["name"])

    def test_a_newer_update_goes_in_the_same_window(self):
        newer = entry()
        newer["images"][0]["remote_digest"] = "sha256:" + "b" * 64
        picked = AU.pick([workload()], {"workloads": [newer]}, {}, [self.cancelled()], True, "maintenance_window", now=1000.0)
        self.assertEqual("sonarr", picked["name"])

    def test_an_image_error_holds_it_back(self):
        bad = entry()
        bad["images"].append({"container": "side", "available": False, "error": "registry authentication required"})
        self.assertIsNone(self.pick([workload()], [bad]))


class FakeUpdates:
    TRACKED = "homestead.io/update-sources"

    def __init__(self, test):
        self.test, self.committed, self.rolled_back, self.available = test, 0, 0, True

    def _pod_containers(self, dep):
        return dep["spec"]["template"]["spec"]["containers"]

    def _annotation_json(self, dep, key):
        import json
        return json.loads((dep["metadata"].get("annotations") or {}).get(key) or "{}")

    def prepare_update(self, ns, name):
        if not self.available:
            raise ValueError("no image update is currently available")
        import json
        current = copy.deepcopy(self.test.dep)
        proposed = copy.deepcopy(current)
        proposed["spec"]["template"]["spec"]["containers"][0]["image"] = "lscr.io/linuxserver/sonarr@sha256:" + "b" * 64
        proposed["metadata"]["annotations"][self.TRACKED] = json.dumps({"app": self.test.candidate})
        return {"current": current, "proposed": proposed, "before": {"app": "lscr.io/linuxserver/sonarr@sha256:" + "a" * 64}}

    def prepare_rollback(self, ns, name):
        return {"current": copy.deepcopy(self.test.dep), "action": "rollback"}

    def commit_prepared(self, prepared):
        if prepared.get("action") == "rollback":
            self.rolled_back += 1
            return
        self.test.dep["spec"] = copy.deepcopy(prepared["proposed"]["spec"])
        self.committed += 1
        self.available = False
        self.test.dep["metadata"]["generation"] += 1


class JobTests(unittest.TestCase):
    def setUp(self):
        import json
        keep_bound(self, AU)
        self.candidate = "lscr.io/linuxserver/sonarr:latest"
        self.dep = {"metadata": {"name": "sonarr", "namespace": "lab", "generation": 4,
                                 "annotations": {"homestead.io/update-mode": "auto", "homestead.io/update-sources": json.dumps({"app": "lscr.io/linuxserver/sonarr:latest"})}},
                    "spec": {"replicas": 1, "template": {"spec": {
                        "containers": [{"name": "app", "image": "lscr.io/linuxserver/sonarr@sha256:" + "a" * 64}],
                        "volumes": [{"name": "config", "persistentVolumeClaim": {"claimName": "sonarr-config"}},
                                    {"name": "media", "persistentVolumeClaim": {"claimName": "media-nfs"}}]}}},
                    "status": {"observedGeneration": 4, "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1, "availableReplicas": 1}}
        self.snapshots, self.answer, self.checkpoints = [], {}, 0
        self.updates = FakeUpdates(self)

        self.pods = None

        def kget(path):
            if path.endswith("/deployments/sonarr"):
                return copy.deepcopy(self.dep)
            if self.pods is not None and path.startswith("/api/v1/namespaces/lab/pods?labelSelector="):
                self.assertEqual("/api/v1/namespaces/lab/pods?labelSelector=app%3Dsonarr", path)
                return {"items": copy.deepcopy(self.pods)}
            if path.endswith("/persistentvolumeclaims/sonarr-config"):
                return {"spec": {"volumeName": "pvc-1"}}
            if path.endswith("/persistentvolumeclaims/media-nfs"):
                return {"spec": {"volumeName": "pv-nfs"}}
            if path.endswith("/persistentvolumes/pvc-1"):
                return {"spec": {"csi": {"driver": "driver.longhorn.io", "volumeHandle": "pvc-1"}}}
            if path.endswith("/persistentvolumes/pv-nfs"):
                return {"spec": {"nfs": {"server": "192.0.2.5"}}}
            if "/snapshots/" in path:          # ready at once; test_autoupdate_snapshots.py has the rest
                volume = next(v for v, name, _ in self.snapshots if path.endswith(f"/snapshots/{name}"))
                return {"metadata": {"name": path.rsplit("/", 1)[1]}, "spec": {"volume": volume}, "status": {"readyToUse": True}}
            raise AssertionError(path)
        AU.bind(kget, None, self.updates, lambda: self.answer,
                lambda volume, name, annotations: self.snapshots.append((volume, name, annotations)),
                lambda volume: [], lambda volume, name: None, NAMES)
        self.item = {"id": "0123456789abcdef0123", "progress": 0,
                     "ref": {"namespace": "lab", "name": "sonarr", "phase": "snapshot"}}

    def step(self, now):
        def checkpoint(item):
            self.checkpoints += 1
        return AU.resolve(self.item, checkpoint, now=now)

    def roll_out(self):
        self.dep["status"]["observedGeneration"] = self.dep["metadata"]["generation"]

    def test_snapshot_update_and_answering_again(self):
        self.assertEqual("running", self.step(1000)[0])
        self.assertEqual([("pvc-1", "before-update-0123456789ab-0", {"homestead.io/before-update": "lab/sonarr"})], self.snapshots,
                         "Longhorn volumes only; the NFS share is noted, not snapshotted")
        self.assertEqual(["media-nfs"], self.item["ref"]["skipped"])
        self.assertEqual(("running", 50), self.step(1010)[:2])
        self.assertEqual(1, self.updates.committed)
        self.dep["status"]["observedGeneration"] = 4           # the new pods are not there yet
        self.assertEqual(55, self.step(1020)[1])
        self.roll_out()
        self.assertEqual(70, self.step(1100)[1])
        self.answer = {"lab/sonarr": {"state": "up", "last": {"at": 1050, "ok": True}}}
        self.assertEqual("running", self.step(1110)[0], "an answer from before the new pods does not count")
        self.answer = {"lab/sonarr": {"state": "up", "last": {"at": 1160, "ok": True}}}
        status, progress, message = self.step(1170)
        self.assertEqual("succeeded", status)
        self.assertIn("answering again", message)
        self.assertIn("sonarr-config (before-update-0123456789ab-0)", message)
        self.assertEqual(0, self.updates.rolled_back)

    def test_it_stops_answering_so_it_is_rolled_back(self):
        for now in (1000, 1010):
            self.step(now)
        self.roll_out()
        self.step(1100)
        self.answer = {"lab/sonarr": {"state": "down", "last": {"at": 1280, "ok": False, "error": "HTTP 502"}}}
        status, _, message = self.step(1290)
        self.assertEqual("failed", status)
        self.assertEqual(1, self.updates.rolled_back)
        self.assertIn("stopped answering (HTTP 502)", message)
        self.assertIn("Restore them from Data Protection", message)

    def test_new_pods_that_never_become_ready_are_rolled_back(self):
        for now in (1000, 1010):
            self.step(now)
        self.dep["status"]["observedGeneration"] = 4
        self.assertEqual("running", self.step(1300)[0])
        status, _, message = self.step(1010 + AU.ROLLOUT_WAIT + 1)
        self.assertEqual(("failed", 1), (status, self.updates.rolled_back))
        self.assertIn("not ready after 10 minutes", message)

    def test_new_pods_waiting_in_their_start_gate_are_not_rolled_back(self):
        """Starts after (#746): a new pod waiting for an app it needs is not a
        broken update, and the old image would wait for it just the same."""
        import json
        self.dep["metadata"]["annotations"]["homestead.io/starts-after"] = json.dumps(
            {"after": [{"ns": "data", "app": "db", "service": "db", "port": 5432}], "timeout": 900, "on_timeout": "wait"})
        self.dep["spec"]["selector"] = {"matchLabels": {"app": "sonarr"}}
        self.pods = [{"metadata": {"name": "sonarr-new"}, "status": {"initContainerStatuses": [
            {"name": "homestead-start-gate", "state": {"running": {"startedAt": "2026-10-22T00:00:00Z"}}}]}}]
        for now in (1000, 1010):
            self.step(now)
        self.dep["status"]["observedGeneration"] = 4
        status, _, message = self.step(1010 + AU.ROLLOUT_WAIT + 1)
        self.assertEqual(("running", 0), (status, self.updates.rolled_back))
        self.assertIn("waiting for db (Starts after)", message)
        status, _, message = self.step(1010 + AU.ROLLOUT_WAIT + 900 + 1)
        self.assertEqual(("failed", 0), (status, self.updates.rolled_back))
        self.assertIn("Not rolled back: its new pods are still waiting for db (Starts after)", message)
        self.pods[0]["status"]["initContainerStatuses"] = []
        self.item["ref"]["phase"] = "watch"
        status, _, message = self.step(1010 + AU.ROLLOUT_WAIT + 1)
        self.assertEqual(("failed", 1), (status, self.updates.rolled_back), "not waiting in the gate: rolled back as before")

    def test_silence_after_starting_is_rolled_back(self):
        for now in (1000, 1010):
            self.step(now)
        self.roll_out()
        self.step(1100)
        self.answer = {"lab/sonarr": {"state": "up", "last": {"at": 1090, "ok": True}}}
        self.assertEqual("failed", self.step(1100 + AU.ANSWER_WAIT + 1)[0])

    def test_an_app_without_a_check_only_has_to_stay_ready(self):
        for now in (1000, 1010):
            self.step(now)
        self.roll_out()
        self.step(1100)
        self.answer = {"lab/sonarr": {"state": "off", "why": "no address to ask"}}
        self.assertEqual("running", self.step(1150)[0])
        self.assertEqual("succeeded", self.step(1100 + AU.STEADY)[0])

    def test_a_version_jump_found_at_the_last_moment_is_not_installed(self):
        self.candidate = "lscr.io/linuxserver/sonarr:5.0"
        self.step(1000)
        status, _, message = self.step(1010)
        self.assertEqual(("failed", 0), (status, self.updates.committed))
        self.assertIn("new version", message)

    def test_a_restart_after_the_update_was_written_carries_on(self):
        self.step(1000)
        self.step(1010)
        self.item["ref"]["phase"] = "updating"           # as if it stopped just after the write
        self.assertEqual(("running", 50), self.step(1020)[:2])
        self.assertEqual(1, self.updates.committed, "not installed twice")
        self.assertEqual("watch", self.item["ref"]["phase"])

    def test_nothing_left_to_install_is_not_a_failure(self):
        self.updates.available = False
        self.step(1000)
        self.assertEqual("succeeded", self.step(1010)[0])

    def test_every_step_is_saved_before_it_writes(self):
        self.step(1000)
        before = self.checkpoints
        self.step(1010)
        self.assertGreaterEqual(self.checkpoints - before, 2, "updating is saved before the write, watch after")


class TidyTests(unittest.TestCase):
    def setUp(self):
        keep_bound(self, AU)

    def test_keeps_the_newest_two_before_update_snapshots(self):
        removed = []
        AU.bind(None, None, None, lambda: {}, None,
                lambda volume: [{"name": f"before-update-x-{i}", "created": f"2026-10-0{i}T00:00:00Z"} for i in range(1, 5)]
                + [{"name": "homestead-manual", "created": "2026-09-01T00:00:00Z"}],
                lambda volume, name: removed.append(name), NAMES)
        AU.tidy([{"kind": AU.KIND, "status": "succeeded", "auto_update": {"snapshots": [{"volume": "pvc-1", "snapshot": "before-update-x-4"}]}},
                 {"kind": AU.KIND, "status": "failed", "auto_update": {"snapshots": [{"volume": "pvc-2", "snapshot": "y"}]}}])
        self.assertEqual(["before-update-x-2", "before-update-x-1"], removed, "manual snapshots and failed updates' are left alone")

    def test_each_job_is_tidied_once(self):
        asked = []
        AU._tidied.clear()
        AU.bind(None, None, None, lambda: {}, None, lambda volume: asked.append(volume) or [],
                lambda volume, name: None, NAMES)
        jobs = [{"id": "job-1", "kind": AU.KIND, "status": "succeeded",
                 "auto_update": {"snapshots": [{"volume": "pvc-1", "snapshot": "before-update-x-1"}]}}]
        AU.tidy(jobs)
        AU.tidy(jobs)
        self.assertEqual(["pvc-1"], asked, "Longhorn is asked once, not every minute")

    def test_a_ready_snapshot_with_an_error_left_over_is_kept_as_usable(self):
        removed = []
        delayed = "snapshot deletion delayed: volume engine pvc-a-e-0 is upgrading from image  to v1.13.0"
        rows = [{"name": "before-update-1-0", "created": "2026-12-01T00:00:00Z", "ready": True, "error": delayed},
                {"name": "before-update-2-0", "created": "2026-12-02T00:00:00Z", "ready": False, "error": ""},
                {"name": "before-update-3-0", "created": "2026-12-03T00:00:00Z", "ready": True, "error": ""}]
        AU.bind(None, None, None, lambda: {}, None, lambda volume: rows, lambda volume, name: removed.append(name), NAMES)
        AU.tidy([{"kind": AU.KIND, "status": "succeeded",
                  "auto_update": {"snapshots": [{"volume": "pvc-a", "snapshot": "before-update-3-0"}]}}])
        self.assertEqual(["before-update-2-0"], removed)

    def test_a_failed_snapshot_takes_no_place_from_one_that_can_be_used(self):
        removed = []
        rows = [{"name": "before-update-1-0", "created": "2026-12-01T00:00:00Z", "ready": True, "error": ""},
                {"name": "before-update-2-0", "created": "2026-12-02T00:00:00Z", "ready": False, "error": "lost"},
                {"name": "before-update-3-0", "created": "2026-12-03T00:00:00Z", "ready": True, "error": ""}]
        AU.bind(None, None, None, lambda: {}, None, lambda volume: rows, lambda volume, name: removed.append(name), NAMES)
        AU.tidy([{"kind": AU.KIND, "status": "succeeded",
                  "auto_update": {"snapshots": [{"volume": "pvc-a", "snapshot": "before-update-3-0"}]}}])
        self.assertEqual(["before-update-2-0"], removed)


class RealUpdatesTests(unittest.TestCase):
    def test_after_an_update_containers_is_refreshed_through_the_real_updates_module(self):
        # server.py hands homestead_updates to bind(); _refresh asks it for
        # refresh_soon by name, so the module must still offer it.
        import homestead_updates as UPDATES
        from unittest import mock
        with mock.patch.object(AU, "updates", UPDATES), mock.patch.object(UPDATES, "refresh_soon") as refresh:
            AU._refresh("lab", "app")
        refresh.assert_called_once_with("lab", "app")


if __name__ == "__main__":
    unittest.main()
