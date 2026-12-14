"""Data protection groups, coverage, backups of gone volumes and target keys."""
import copy
import json
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

import homestead_longhorn as LH
import homestead_longhorn_jobs as JOBS
import homestead_longhorn_volumes as VOLUMES
import homestead_longhorn_target as BACKUP_TARGET
import homestead_longhorn_backups as BACKUPS

G, J = LH.GROUP_LABEL, LH.JOB_LABEL
API = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system"


def volume(name, pvc, labels):
    return {"metadata": {"name": name, "labels": dict(labels)},
            "spec": {"size": str(5 * 1024 ** 3)},
            "status": {"kubernetesStatus": {"pvcName": pvc, "namespace": "lab"}, "robustness": "healthy"}}


def job(name, task, groups):
    return {"metadata": {"name": name, "resourceVersion": "1"},
            "spec": {"name": name, "task": task, "cron": "0 2 * * *", "retain": 7, "concurrency": 1,
                     "groups": list(groups)}}


class FakeLonghorn:
    """Longhorn's volumes, jobs and PVCs, patched as the API would."""

    def __init__(self):
        self.volumes = {
            "pvc-a": volume("pvc-a", "frigate", {G + "default": "enabled"}),
            "pvc-b": volume("pvc-b", "plex", {G + "default": "enabled"}),
            "pvc-c": volume("pvc-c", "paperless", {G + "media": "enabled"}),
        }
        self.jobs = {"daily": job("daily", "snapshot", ["default"]),
                     "trim": job("trim", "filesystem-trim", ["default", "media"])}
        self.pvcs = {"frigate": {"metadata": {"labels": {}}}, "plex": {"metadata": {"labels": {VOLUMES.SOURCE_LABEL: "enabled"}}},
                     "paperless": {"metadata": {"labels": {}}}}
        self.secrets = {}
        self.sent = []

    def get(self, path):
        return copy.deepcopy(self._get(path))

    def _get(self, path):
        if "/recurringjobs/" in path:
            if path.rsplit("/", 1)[-1] in self.jobs:
                return self.jobs[path.rsplit("/", 1)[-1]]
            raise urllib.error.HTTPError(path, 404, "missing", None, None)
        if path.endswith("/volumes"):
            return {"items": list(self.volumes.values())}
        if "/volumes/" in path:
            return self.volumes[path.rsplit("/", 1)[-1]]
        if path.endswith("/recurringjobs"):
            return {"items": list(self.jobs.values())}
        if path.endswith("/cronjobs"):
            return {"items": []}
        if "/persistentvolumeclaims/" in path:
            return self.pvcs[path.rsplit("/", 1)[-1]]
        if "/secrets/" in path:
            name = path.rsplit("/", 1)[-1]
            if name in self.secrets:
                return self.secrets[name]
            raise urllib.error.HTTPError(path, 404, "missing", None, None)
        if path.endswith("/backuptargets"):
            return {"items": []}
        if "/backuptargets/" in path:
            raise urllib.error.HTTPError(path, 404, "missing", None, None)
        if path.endswith("/backupvolumes"):
            return {"items": [
                {"metadata": {"name": "pvc-a"}, "status": {"lastBackupAt": "2026-09-20T02:00:00Z", "size": "1048576"}},
                {"metadata": {"name": "pvc-gone"}, "status": {
                    "lastBackupAt": "2026-09-01T02:00:00Z",
                    "labels": {"KubernetesStatus": json.dumps({"pvcName": "old-app", "namespace": "lab"})}}}]}
        if path.endswith("/backups"):
            return {"items": [{"metadata": {"name": "b1", "labels": {"backup-volume": "pvc-gone"}}, "status": {}},
                              {"metadata": {"name": "b2", "labels": {"backup-volume": "pvc-gone"}}, "status": {}}]}
        raise AssertionError(path)

    def send(self, method, path, body=None, **kwargs):
        self.sent.append((method, path, copy.deepcopy(body)))
        if method == "PATCH" and "/volumes/" in path:
            if path.rsplit("/", 1)[-1] not in self.volumes:
                raise urllib.error.HTTPError(path, 404, "missing", None, None)
            labels = self.volumes[path.rsplit("/", 1)[-1]]["metadata"]["labels"]
            for key, value in body["metadata"]["labels"].items():
                if value is None:
                    labels.pop(key, None)
                else:
                    labels[key] = value
            # Longhorn puts a volume with no job or group label in default.
            if not any(k.startswith((G, J)) for k in labels):
                labels[G + "default"] = "enabled"
        elif method == "PUT" and "/recurringjobs/" in path:
            self.jobs[body["metadata"]["name"]] = body
        elif method == "POST" and path.endswith("/secrets"):
            self.secrets[body["metadata"]["name"]] = body
        return body or {}


class GroupTests(unittest.TestCase):
    def setUp(self):
        self.lh = FakeLonghorn()
        saved = (LH.kget, LH.ksend, LH._cache, LH.DEFAULT_NS)
        self.addCleanup(lambda: LH.bind(*saved))   # put back what server.py bound
        LH.bind(self.lh.get, self.lh.send, {})

    def labels(self, name):
        return self.lh.volumes[name]["metadata"]["labels"]

    def test_a_new_group_takes_its_volumes_out_of_default_and_names_its_jobs(self):
        result = VOLUMES.save_group({"name": "cameras", "volumes": ["pvc-a"], "jobs": ["daily"]})

        self.assertEqual({G + "cameras": "enabled"}, self.labels("pvc-a"))
        self.assertEqual(["pvc-a"], result["left_default"])
        self.assertEqual(["default", "cameras"], self.lh.jobs["daily"]["spec"]["groups"])
        self.assertEqual({G + "default": "enabled"}, self.labels("pvc-b"))

    def test_joining_can_keep_default_too(self):
        VOLUMES.save_group({"name": "cameras", "volumes": ["pvc-a"], "leave_default": False})
        self.assertEqual({G + "default": "enabled", G + "cameras": "enabled"}, self.labels("pvc-a"))

    def test_a_group_with_nothing_in_it_is_refused(self):
        with self.assertRaisesRegex(ValueError, "not kept anywhere"):
            VOLUMES.save_group({"name": "empty"})
        with self.assertRaisesRegex(ValueError, "lowercase"):
            VOLUMES.save_group({"name": "Bad Name", "volumes": ["pvc-a"]})

    def test_renaming_moves_members_and_jobs(self):
        VOLUMES.save_group({"original": "media", "name": "films", "volumes": ["pvc-c"], "jobs": ["trim"]})

        self.assertEqual({G + "films": "enabled"}, self.labels("pvc-c"))
        self.assertEqual(["default", "films"], self.lh.jobs["trim"]["spec"]["groups"])

    def test_a_volume_leaving_its_only_group_goes_back_to_default(self):
        result = VOLUMES.save_group({"name": "media", "volumes": [], "jobs": ["trim"]})

        self.assertEqual(["pvc-c"], result["back_to_default"])
        self.assertEqual({G + "default": "enabled"}, self.labels("pvc-c"))

    def test_default_keeps_a_volume_that_has_nowhere_else_to_go(self):
        result = VOLUMES.save_group({"name": "default", "volumes": [], "jobs": ["daily"]})
        self.assertEqual(["pvc-a", "pvc-b"], result["kept_in_default"])

    def test_the_pvc_is_labelled_when_longhorn_reads_labels_from_it(self):
        VOLUMES.assign("pvc-b", "cameras")
        pvc_patches = [path for method, path, _ in self.lh.sent if method == "PATCH" and "persistentvolumeclaims" in path]
        self.assertEqual(["/api/v1/namespaces/lab/persistentvolumeclaims/plex"], pvc_patches)
        VOLUMES.assign("pvc-a", "cameras")
        self.assertEqual(1, sum("persistentvolumeclaims" in path for method, path, _ in self.lh.sent if method == "PATCH"))

    def test_putting_volumes_in_a_group_says_which_changed(self):
        result = VOLUMES.bulk_assign(["pvc-a", "pvc-gone"], "cameras")
        self.assertTrue(result["ok"])
        self.assertEqual(["pvc-a"], result["updated"])
        self.assertEqual(1, len(result["failed"]))
        self.assertEqual({G + "default": "enabled", G + "cameras": "enabled"}, self.labels("pvc-a"))

    def test_putting_volumes_in_a_group_that_changes_none_is_not_ok(self):
        """#1709: every volume failed and the answer still said ok."""
        result = VOLUMES.bulk_assign(["pvc-gone", "pvc-lost"], "cameras")
        self.assertFalse(result["ok"])
        self.assertEqual([], result["updated"])
        self.assertEqual(["pvc-gone", "pvc-lost"], [f.split(":")[0] for f in result["failed"]])
        self.assertIn("No volume was changed", result["error"])

    def test_a_new_volume_takes_the_old_volumes_schedules_exactly(self):
        # #09-5: a restore or class move puts the app on a new volume, which Longhorn
        # puts in default only; it takes the old one's groups and jobs instead.
        self.lh.volumes["pvc-c"]["metadata"]["labels"][J + "nightly"] = "enabled"
        self.lh.volumes["pvc-new"] = volume("pvc-new", "paperless-restore", {G + "default": "enabled"})
        self.lh.pvcs["paperless-restore"] = {"metadata": {"labels": {}}}
        said = VOLUMES.carry_schedules("pvc-c", "pvc-new")
        self.assertEqual({G + "media": "enabled", J + "nightly": "enabled"}, self.labels("pvc-new"))
        self.assertEqual(["group media", "job nightly"], said)
        self.assertEqual({G + "media": "enabled", J + "nightly": "enabled"}, self.labels("pvc-c"), "the old one keeps its own")

    def test_carrying_schedules_labels_the_pvc_when_longhorn_reads_them_from_it(self):
        self.lh.volumes["pvc-new"] = volume("pvc-new", "plex", {G + "default": "enabled"})
        VOLUMES.carry_schedules("pvc-c", "pvc-new")
        pvc_patch = [b for m, p, b in self.lh.sent if p.endswith("/persistentvolumeclaims/plex")]
        self.assertEqual([{"metadata": {"labels": {G + "media": "enabled"}}}], pvc_patch)

    def test_the_claim_named_is_labelled_and_the_source_switch_is_not_a_schedule(self):
        # The claim is named by the caller: Longhorn's status may still name the temporary one.
        self.lh.volumes["pvc-c"]["metadata"]["labels"][VOLUMES.SOURCE_LABEL] = "enabled"
        self.lh.volumes["pvc-new"] = volume("pvc-new", "data-temp", {G + "default": "enabled"})
        self.lh.pvcs["paperless"]["metadata"]["labels"] = {VOLUMES.SOURCE_LABEL: "enabled", G + "default": "enabled"}
        said = VOLUMES.carry_schedules("pvc-c", "pvc-new", claim=("lab", "paperless"))
        self.assertEqual(["group media"], said)
        pvc_patch = [b for m, p, b in self.lh.sent if p.endswith("/persistentvolumeclaims/paperless")]
        self.assertEqual([{"metadata": {"labels": {G + "default": None, G + "media": "enabled"}}}], pvc_patch)
        self.assertNotIn(VOLUMES.SOURCE_LABEL, self.labels("pvc-new"))

    def test_a_change_saved_meanwhile_is_read_again_not_written_over(self):
        # The patch names the resourceVersion read; a 409 reads the volume again.
        self.lh.volumes["pvc-new"] = volume("pvc-new", "frigate", {G + "default": "enabled"})
        self.lh.volumes["pvc-new"]["metadata"]["resourceVersion"] = "7"
        send, refused = self.lh.send, []

        def conflict_once(method, path, body=None, **kwargs):
            if path.endswith("/volumes/pvc-new") and not refused:
                refused.append(body)
                self.lh.volumes["pvc-new"]["metadata"].update(resourceVersion="8")
                self.lh.volumes["pvc-new"]["metadata"]["labels"][J + "hourly"] = "enabled"   # saved meanwhile
                raise urllib.error.HTTPError(path, 409, "Conflict", None, None)
            return send(method, path, body, **kwargs)
        self.lh.send = conflict_once
        VOLUMES.carry_schedules("pvc-c", "pvc-new", read=self.lh.get, send=conflict_once)
        self.assertEqual("7", refused[0]["metadata"]["resourceVersion"])
        volume_patch = [b for m, p, b in self.lh.sent if p.endswith("/volumes/pvc-new")]
        self.assertEqual([{"metadata": {"labels": {G + "default": None, J + "hourly": None, G + "media": "enabled"},
                                        "resourceVersion": "8"}}], volume_patch)
        self.assertEqual({G + "media": "enabled"}, self.labels("pvc-new"))

    def test_a_volume_already_in_the_same_schedules_is_not_written(self):
        self.lh.volumes["pvc-new"] = volume("pvc-new", "frigate", {G + "default": "enabled"})
        self.assertEqual(["group default"], VOLUMES.carry_schedules("pvc-a", "pvc-new"))
        self.assertEqual([], self.lh.sent)

    def test_deleting_says_what_it_leaves_behind(self):
        result = VOLUMES.delete_group("media")

        self.assertEqual(["paperless"], result["back_to_default"])
        self.assertEqual([], result["idle_jobs"])
        self.assertEqual(["default"], self.lh.jobs["trim"]["spec"]["groups"])
        with self.assertRaisesRegex(ValueError, "Longhorn's own"):
            VOLUMES.delete_group("default")


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.lh = FakeLonghorn()
        saved = (LH.kget, LH.ksend, LH._cache, LH.DEFAULT_NS)
        self.addCleanup(lambda: LH.bind(*saved))   # put back what server.py bound
        LH.bind(self.lh.get, self.lh.send, {})

    def test_a_trim_alone_protects_nothing(self):
        view = LH.overview()

        by_name = {v["name"]: v for v in view["volumes"]}
        self.assertEqual(["daily"], by_name["pvc-a"]["protected_by"])
        self.assertEqual([], by_name["pvc-c"]["protected_by"])
        self.assertEqual((2, 0, ["paperless"]), (view["protected"], view["backed_up"], view["unprotected"]))
        self.assertEqual({"name": "media", "volumes": ["pvc-c"], "jobs": ["trim"]},
                         next(g for g in view["group_rows"] if g["name"] == "media"))

    def test_cleanups_and_trims_keep_nothing(self):
        JOBS.save_job({"name": "weekly-cleanup", "task": "snapshot-cleanup", "cron": "30 4 * * 6", "retain": 0})
        self.assertEqual(0, self.lh.sent[-1][2]["spec"]["retain"])
        with self.assertRaisesRegex(ValueError, "at least 1"):
            JOBS.save_job({"name": "snap", "task": "snapshot", "cron": "0 2 * * *", "retain": 0})


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.lh = FakeLonghorn()
        saved = (LH.kget, LH.ksend, LH._cache, LH.DEFAULT_NS)
        self.addCleanup(lambda: LH.bind(*saved))   # put back what server.py bound
        LH.bind(self.lh.get, self.lh.send, {})

    def test_backups_of_a_deleted_volume_are_listed(self):
        rows = {row["name"]: row for row in BACKUPS.backup_volumes()}

        self.assertFalse(rows["pvc-gone"]["exists"])
        self.assertEqual("old-app", rows["pvc-gone"]["pvc"])
        self.assertEqual(2, rows["pvc-gone"]["count"])
        self.assertTrue(rows["pvc-a"]["exists"])
        self.assertEqual("frigate", rows["pvc-a"]["pvc"])

    def test_typed_s3_keys_become_the_targets_secret(self):
        BACKUP_TARGET.set_backup_target("s3://backups@us-east-1/", "", "5m",
                             {"access_key": "AK", "secret_key": "SK", "endpoint": "http://192.0.2.20:9000"})

        secret = self.lh.secrets[BACKUP_TARGET.TARGET_SECRET]
        self.assertEqual({"AWS_ACCESS_KEY_ID": "AK", "AWS_SECRET_ACCESS_KEY": "SK",
                          "AWS_ENDPOINTS": "http://192.0.2.20:9000"}, secret["stringData"])
        target = [body for method, path, body in self.lh.sent if path.endswith("/backuptargets")][0]
        self.assertEqual(BACKUP_TARGET.TARGET_SECRET, target["spec"]["credentialSecret"])

    def test_a_target_that_cannot_work_is_refused(self):
        with self.assertRaisesRegex(ValueError, "keys"):
            BACKUP_TARGET.set_backup_target("s3://backups@us-east-1/")
        with self.assertRaisesRegex(ValueError, "starts with"):
            BACKUP_TARGET.set_backup_target("backups@us-east-1/")
        with self.assertRaisesRegex(ValueError, "both"):
            BACKUP_TARGET.set_backup_target("s3://b@r/", keys={"access_key": "AK"})


if __name__ == "__main__":
    unittest.main()
