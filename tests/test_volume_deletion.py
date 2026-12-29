import sys
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_volumes as volumes
sys.path.insert(0, str(Path(__file__).resolve().parent))
from rebind import keep_bound


class VolumeDeletionTests(unittest.TestCase):
    def setUp(self):
        self.objects = {}
        self.sent = []
        self.snapshot_rows = []
        self.backup_rows = []
        self.cache = {"vol": [1, []], "stor": [1, {}], "unrelated": [1, {}]}

        def get(path):
            if path in self.objects:
                return self.objects[path]
            if path.endswith(("/pods", "/deployments", "/statefulsets", "/daemonsets", "/jobs",
                              "/cronjobs", "/virtualmachines")):
                return {"items": []}
            raise urllib.error.HTTPError(path, 404, "missing", {}, None)

        def send(method, path, body=None, ctype="application/json", timeout=15):
            self.sent.append((method, path, body, ctype))
            return {}

        keep_bound(self, volumes)
        volumes.bind(get, send, lambda name: self.snapshot_rows,
                     lambda name, strict=False: self.backup_rows, self.cache,
                     {"kube-system", "longhorn-system"}, "lab")

    def claim(self, policy="Delete", state="detached", node="", actual=0, labels=None, name="media"):
        self.objects[f"/api/v1/namespaces/lab/persistentvolumeclaims/{name}"] = {
            "metadata": {"name": name, "namespace": "lab", "uid": "uid-1",
                         "resourceVersion": "10", "labels": labels or {}},
            "spec": {"volumeName": "pv-1", "storageClassName": "longhorn-r2",
                     "accessModes": ["ReadWriteOnce"],
                     "resources": {"requests": {"storage": "10Gi"}}},
            "status": {"phase": "Bound"},
        }
        self.objects["/api/v1/persistentvolumes/pv-1"] = {
            "metadata": {"name": "pv-1"},
            "spec": {"persistentVolumeReclaimPolicy": policy,
                     "csi": {"driver": "driver.longhorn.io", "volumeHandle": "lh-1"}},
        }
        self.objects["/apis/longhorn.io/v1beta2/namespaces/longhorn-system/volumes/lh-1"] = {
            "metadata": {"name": "lh-1"},
            "spec": {"numberOfReplicas": 3},
            "status": {"state": state, "currentNodeID": node,
                       "robustness": "healthy", "actualSize": actual},
        }

    def test_plan_exposes_mounts_data_protection_and_attachment_blockers(self):
        self.claim(state="attached", node="harvester-node2", actual=2 * 1024 ** 3)
        pod_spec = {
            "nodeName": "harvester-node2",
            "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": "media"}}],
            "containers": [{"name": "app", "volumeMounts": [{"name": "data", "mountPath": "/config"}]}],
        }
        self.objects["/api/v1/namespaces/lab/pods"] = {"items": [{
            "metadata": {"name": "frigate-abc", "namespace": "lab"},
            "spec": pod_spec, "status": {"phase": "Running"},
        }]}
        self.objects["/apis/apps/v1/namespaces/lab/deployments"] = {"items": [{
            "metadata": {"name": "frigate", "namespace": "lab"},
            "spec": {"replicas": 1, "template": {"spec": pod_spec}},
        }]}
        self.snapshot_rows = [{"name": "before-upgrade"}, {"name": "daily"}]
        self.backup_rows = [{"name": "backup-1"}]

        plan = volumes.deletion_plan("lab", "media")

        self.assertTrue(plan["blocked"])
        self.assertEqual(2.0, plan["longhorn"]["actual_gb"])
        self.assertEqual(3, plan["longhorn"]["replicas"])
        self.assertEqual(2, plan["snapshots"]["count"])
        self.assertEqual(1, plan["backups"]["count"])
        self.assertEqual("/config", plan["consumers"][0]["mounts"][0]["path"])
        self.assertTrue(any("Remove this volume from the settings" in reason for reason in plan["blocking_reasons"]))
        self.assertTrue(any("attached" in reason for reason in plan["blocking_reasons"]))

    def test_permanent_delete_sets_delete_policy_and_uses_uid_precondition(self):
        self.claim(policy="Retain", actual=1024)

        result = volumes.delete({"namespace": "lab", "name": "media", "uid": "uid-1",
                                 "action": "delete_data", "confirmation": "media"})

        self.assertEqual("delete_data", result["action"])
        self.assertEqual("Delete", self.sent[0][2]["spec"]["persistentVolumeReclaimPolicy"])
        self.assertEqual("application/merge-patch+json", self.sent[0][3])
        self.assertEqual("DELETE", self.sent[1][0])
        self.assertEqual("uid-1", self.sent[1][2]["preconditions"]["uid"])
        self.assertNotIn("vol", self.cache)
        self.assertIn("unrelated", self.cache)

    def test_orphan_longhorn_volume_delete_keeps_the_full_version_check(self):
        # Row 98 J: user data. Unlike Homestead's own helpers, a Longhorn
        # volume changed since the preview must not be deleted.
        plan = {"namespace": "lab", "name": "media", "uid": "lh-uid", "resource_version": "42",
                "pv": {"name": "", "uid": ""}, "longhorn": {"name": "lh-1"}}
        volumes.delete_orphan(plan, {"action": "delete_data", "pv_uid": ""})
        self.assertEqual(("DELETE", "/apis/longhorn.io/v1beta2/namespaces/longhorn-system/volumes/lh-1"), self.sent[0][:2])
        self.assertEqual({"uid": "lh-uid", "resourceVersion": "42"}, self.sent[0][2]["preconditions"])

    def test_claim_only_delete_forces_retain_policy(self):
        self.claim(policy="Delete", actual=1024)

        result = volumes.delete({"namespace": "lab", "name": "media", "uid": "uid-1",
                                 "action": "delete_claim", "confirmation": "media"})

        self.assertEqual("delete_claim", result["action"])
        self.assertEqual("Retain", self.sent[0][2]["spec"]["persistentVolumeReclaimPolicy"])
        self.assertEqual("DELETE", self.sent[1][0])

    def test_active_volume_is_refused_even_with_exact_confirmation(self):
        self.claim(state="attached", node="harvester-node1")
        with self.assertRaisesRegex(PermissionError, "deletion blocked"):
            volumes.delete({"namespace": "lab", "name": "media", "uid": "uid-1",
                            "action": "delete_data", "confirmation": "media"})
        self.assertEqual([], self.sent)

    def test_stale_preview_and_inexact_confirmation_are_refused(self):
        self.claim()
        with self.assertRaisesRegex(ValueError, "changed after the preview"):
            volumes.delete({"namespace": "lab", "name": "media", "uid": "old",
                            "action": "delete_data", "confirmation": "media"})
        with self.assertRaisesRegex(ValueError, "exactly"):
            volumes.delete({"namespace": "lab", "name": "media", "uid": "uid-1",
                            "action": "delete_data", "confirmation": "Media"})

    def test_scaled_down_controller_still_blocks_breaking_its_claim_reference(self):
        self.claim()
        self.objects["/apis/apps/v1/namespaces/lab/deployments"] = {"items": [{
            "metadata": {"name": "archive", "namespace": "lab"},
            "spec": {"replicas": 0, "template": {"spec": {
                "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": "media"}}],
                "containers": [{"name": "archive", "volumeMounts": [{"name": "data", "mountPath": "/data"}]}],
            }}},
        }]}
        plan = volumes.deletion_plan("lab", "media")
        self.assertTrue(plan["blocked"])
        self.assertFalse(plan["consumers"][0]["active"])
        self.assertTrue(any("Stopping them alone will not remove the link" in reason for reason in plan["blocking_reasons"]))

    def test_a_finished_import_job_does_not_block_the_volume_it_filled(self):
        """The copy job outlives the import; it must not trap the volume."""
        self.claim()
        self.objects["/apis/batch/v1/namespaces/lab/jobs"] = {"items": [{
            "metadata": {"name": "homestead-import-media", "namespace": "lab"},
            "spec": {"template": {"spec": {
                "volumes": [{"name": "appdata", "persistentVolumeClaim": {"claimName": "media"}}],
                "containers": [{"name": "copy", "volumeMounts": [{"name": "appdata", "mountPath": "/appdata"}]}],
            }}},
            "status": {"active": 0, "succeeded": 1},
        }]}

        plan = volumes.deletion_plan("lab", "media")

        self.assertFalse(plan["blocked"], "a completed job is not a reason to refuse")
        self.assertEqual(["homestead-import-media"], plan["removable_jobs"])
        self.assertEqual(1, len(plan["stale_consumers"]))

    def test_deleting_the_claim_clears_the_finished_job_first(self):
        self.claim()
        self.objects["/apis/batch/v1/namespaces/lab/jobs"] = {"items": [{
            "metadata": {"name": "homestead-import-media", "namespace": "lab"},
            "spec": {"template": {"spec": {
                "volumes": [{"name": "appdata", "persistentVolumeClaim": {"claimName": "media"}}],
                "containers": [{"name": "copy", "volumeMounts": [{"name": "appdata", "mountPath": "/appdata"}]}],
            }}},
            "status": {"active": 0, "succeeded": 1},
        }]}

        volumes.delete({"namespace": "lab", "name": "media", "uid": "uid-1",
                        "action": "delete_claim", "confirmation": "media"})

        deletes = [path for method, path, *_ in self.sent if method == "DELETE"]
        self.assertTrue(any("jobs/homestead-import-media" in path for path in deletes))
        self.assertTrue(any("persistentvolumeclaims/media" in path for path in deletes))
        self.assertLess([i for i, p in enumerate(deletes) if "jobs/" in p][0],
                        [i for i, p in enumerate(deletes) if "persistentvolumeclaims/" in p][0],
                        "the job goes before the claim, or the claim can hang in Terminating")

    def test_the_claim_homestead_uses_is_hard_blocked(self):
        self.claim(labels={"app": "homestead"})
        self.objects["/apis/apps/v1/namespaces/lab/deployments"] = {"items": [{
            "metadata": {"name": "homestead", "namespace": "lab"},
            "spec": {"replicas": 1, "template": {"spec": {
                "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": "media"}}]}}},
        }]}
        plan = volumes.deletion_plan("lab", "media")
        self.assertTrue(any("Homestead" in reason for reason in plan["blocking_reasons"]))

    def test_homesteads_old_data_claim_can_go_once_it_has_moved(self):
        """After its data moves to another class, the old claim is a copy
        nothing uses - it was protected by its name for good."""
        self.claim(labels={"app": "homestead"})
        plan = volumes.deletion_plan("lab", "media")
        self.assertFalse(any("Homestead" in reason for reason in plan["blocking_reasons"]))

    def test_the_name_still_protects_when_users_cannot_be_read(self):
        self.claim(labels={"app": "homestead"})
        self.objects["/apis/apps/v1/namespaces/lab/deployments"] = None   # unreadable
        plan = volumes.deletion_plan("lab", "media")
        self.assertTrue(any("Homestead" in reason for reason in plan["blocking_reasons"]))

    def test_a_cronjob_that_mounts_the_claim_blocks_the_delete(self):
        """A CronJob between runs has no pod, so only its template says it
        needs the claim; the next run would find it gone."""
        self.claim()
        self.objects["/apis/batch/v1/namespaces/lab/cronjobs"] = {"items": [{
            "metadata": {"name": "nightly", "namespace": "lab"},
            "spec": {"jobTemplate": {"spec": {"template": {"spec": {
                "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": "media"}}],
                "containers": [{"name": "backup", "volumeMounts": [{"name": "data", "mountPath": "/data"}]}],
            }}}}},
        }]}
        plan = volumes.deletion_plan("lab", "media")
        self.assertEqual([("CronJob", "nightly")], [(row["kind"], row["name"]) for row in plan["consumers"]])
        self.assertTrue(plan["blocked"])
        self.assertTrue(any("scheduled jobs" in reason for reason in plan["blocking_reasons"]))

    def test_a_powered_off_vms_data_volume_disk_blocks_the_delete(self):
        """A VM disk given as dataVolume names the claim without a
        persistentVolumeClaim entry; powered off, it is not attached either."""
        self.claim()
        self.objects["/apis/kubevirt.io/v1/namespaces/lab/virtualmachines"] = {"items": [{
            "metadata": {"name": "router", "namespace": "lab"},
            "spec": {"runStrategy": "Halted", "template": {"spec": {
                "volumes": [{"name": "rootdisk", "dataVolume": {"name": "media"}}]}}},
        }]}
        plan = volumes.deletion_plan("lab", "media")
        self.assertEqual([("VirtualMachine", "router")], [(row["kind"], row["name"]) for row in plan["consumers"]])
        self.assertTrue(plan["blocked"])

    def test_a_statefulset_scaled_to_zero_still_owns_its_template_claim(self):
        """data-db-0 comes from volumeClaimTemplates, not the pod template's
        volumes; scaled back up, the set would make a new, empty claim."""
        self.claim(name="data-db-0")
        self.objects["/apis/apps/v1/namespaces/lab/statefulsets"] = {"items": [{
            "metadata": {"name": "db", "namespace": "lab"},
            "spec": {"replicas": 0, "template": {"spec": {
                "containers": [{"name": "db", "volumeMounts": [{"name": "data", "mountPath": "/var/lib/db"}]}]}},
                "volumeClaimTemplates": [{"metadata": {"name": "data"}}]},
        }]}
        plan = volumes.deletion_plan("lab", "data-db-0")
        self.assertEqual([("StatefulSet", "db")], [(row["kind"], row["name"]) for row in plan["consumers"]])
        self.assertEqual("/var/lib/db", plan["consumers"][0]["mounts"][0]["path"])
        self.assertTrue(plan["blocked"])

    def test_an_unreadable_cronjob_list_blocks_the_delete(self):
        self.claim()
        self.objects["/apis/batch/v1/namespaces/lab/cronjobs"] = None   # unreadable
        plan = volumes.deletion_plan("lab", "media")
        self.assertIn("the app dependency list is incomplete", plan["blocking_reasons"])

    def test_an_unreadable_backup_list_keeps_permanent_delete_off(self):
        # #TBD-backup-delete-checks: a failed read of Longhorn's backups read as
        # "0 backups are kept", with permanent deletion still enabled.
        import homestead_longhorn as LH
        import homestead_longhorn_backups as BACKUPS
        from unittest import mock
        self.claim()
        volumes.bind(volumes.kget, volumes.ksend, lambda name: [], BACKUPS.backups, self.cache,
                     {"kube-system", "longhorn-system"}, "lab")
        refused = urllib.error.HTTPError("backups", 503, "unavailable", {}, None)
        with mock.patch.object(LH, "kget", side_effect=refused):
            plan = volumes.deletion_plan("lab", "media")
        self.assertFalse(plan["inventory_complete"])
        self.assertFalse(plan["actions"]["delete_data"]["enabled"])
        self.assertTrue(any("backup inventory unavailable" in w for w in plan["warnings"]))
        # Unknown, not "0 restorable": the review must not say no backup is kept.
        self.assertTrue(plan["backups"]["unread"])
        self.assertNotIn("restorable", plan["backups"])

    def test_only_restorable_backups_count_as_kept(self):
        self.claim()
        self.backup_rows = [
            {"name": "b-3", "state": "InProgress", "restorable": False, "created": ""},
            {"name": "b-2", "state": "Error", "restorable": False, "created": "2026-12-02T02:30:00Z"},
            {"name": "b-1", "state": "Completed", "restorable": True, "created": "2026-12-01T02:30:00Z"},
        ]
        backups = volumes.deletion_plan("lab", "media")["backups"]
        self.assertEqual(3, backups["count"])
        self.assertEqual(1, backups["restorable"])
        self.assertEqual("2026-12-01T02:30:00Z", backups["newest_restorable"])
        self.assertEqual(1, backups["running"])

    def test_no_restorable_backup_says_none_and_no_date(self):
        self.claim()
        self.backup_rows = [{"name": "b-1", "state": "Error", "restorable": False, "created": "2026-12-01T02:30:00Z"}]
        backups = volumes.deletion_plan("lab", "media")["backups"]
        self.assertEqual((0, "", 0), (backups["restorable"], backups["newest_restorable"], backups["running"]))

    def test_the_backup_list_route_says_it_could_not_read_rather_than_none(self):
        # The Snapshots dialog and the volume panel say "could not be read" only
        # when the route fails; an empty answer read as "no backups".
        import homestead_longhorn as LH
        from unittest import mock
        route = LH.ROUTES[("GET", "/api/lh/backups")][1]
        refused = urllib.error.HTTPError("backups", 503, "unavailable", {}, None)
        with mock.patch.object(LH, "kget", side_effect=refused):
            with self.assertRaises(urllib.error.HTTPError):
                route(SimpleNamespace(query={"volume": ["lh-1"]}))

    def asked_review(self, **query):
        """The review as a page asks for it (#1905): `unbound` says it showed no volume."""
        route = volumes.ROUTES[("GET", "/api/volumes/delete-plan")][1]
        with mock.patch.object(volumes, "_review", lambda plan: plan):
            return route(SimpleNamespace(query={"ns": ["lab"], "name": ["media"], **{k: [v] for k, v in query.items()}}))

    def test_a_claim_with_a_volume_is_refused_when_the_page_showed_none(self):
        self.claim()
        with self.assertRaisesRegex(ValueError, "bound to pv-1"):
            self.asked_review(unbound="1")

    def test_a_claim_that_has_no_volume_is_reviewed(self):
        self.claim()
        self.objects["/api/v1/namespaces/lab/persistentvolumeclaims/media"]["spec"].pop("volumeName")
        plan = self.asked_review(unbound="1")
        self.assertEqual("uid-1", plan["uid"])
        self.assertTrue(plan["actions"]["delete_claim"]["enabled"])

    def test_a_page_that_names_the_volume_or_says_nothing_is_answered_as_before(self):
        self.claim()
        self.assertEqual("pv-1", self.asked_review(volume="lh-1")["pv"]["name"])
        self.assertEqual("pv-1", self.asked_review()["pv"]["name"])


if __name__ == "__main__":
    unittest.main()
