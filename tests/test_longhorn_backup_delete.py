"""Deleting one backup (#TBD-backup-delete-checks): the review says what is lost,
the delete is pinned to the backup that was reviewed, and a backup a restore is
still reading is not deleted. Before, only the name was checked."""
import sys
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_longhorn as LH
import homestead_longhorn_backups as BACKUPS

API = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system"


def backup(name, volume="pvc-media", state="Completed", uid=None):
    return {"metadata": {"name": name, "uid": uid or f"uid-{name}", "labels": {"backup-volume": volume}},
            "status": {"state": state, "url": f"s3://bucket@region/?backup={name}&volume={volume}" if state == "Completed" else "",
                       "backupCreatedAt": f"2026-12-0{name[-1]}T02:30:00Z", "volumeName": volume}}


class BackupDeleteTests(unittest.TestCase):
    def setUp(self):
        self.backups = [backup("b-1"), backup("b-2")]
        self.volumes = [{"metadata": {"name": "pvc-media"}, "spec": {}, "status": {"state": "attached"}}]
        self.sent = []
        self.unreadable = False
        self.enterContext(mock.patch.object(LH, "kget", self.get))
        self.enterContext(mock.patch.object(LH, "ksend", lambda *a, **kw: self.sent.append(a) or {}))

    def get(self, path, **_):
        if self.unreadable and "/backups?" in path:
            raise urllib.error.HTTPError(path, 503, "unavailable", {}, None)
        if path.startswith(f"{API}/backups?"):
            selector = urllib.parse.unquote(path.split("labelSelector=")[1]).split("=")[1]
            return {"items": [b for b in self.backups if b["metadata"]["labels"]["backup-volume"] == selector]}
        if path.startswith(f"{API}/backups/"):
            found = [b for b in self.backups if b["metadata"]["name"] == path.rsplit("/", 1)[1]]
            if found:
                return found[0]
        if path == f"{API}/volumes":
            return {"items": self.volumes}
        if path.startswith(f"{API}/volumes/"):
            found = [v for v in self.volumes if v["metadata"]["name"] == path.rsplit("/", 1)[1]]
            if found:
                return found[0]
        raise urllib.error.HTTPError(path, 404, "not found", {}, None)

    def test_the_review_names_the_volume_and_the_restorable_backups_left(self):
        p = BACKUPS.delete_plan("b-1")
        self.assertEqual(("b-1", "uid-b-1", "pvc-media"), (p["name"], p["uid"], p["volume"]))
        self.assertTrue(p["volume_exists"])
        self.assertEqual(1, p["restorable_left"])
        self.assertFalse(p["last_restorable"])
        self.assertEqual([], p["blockers"])

    def test_the_last_restorable_backup_of_a_deleted_volume_says_so(self):
        self.backups = [backup("b-1"), backup("b-2", state="Error")]
        self.volumes = []
        p = BACKUPS.delete_plan("b-1")
        self.assertFalse(p["volume_exists"])
        self.assertEqual(0, p["restorable_left"])
        self.assertTrue(p["last_restorable"])

    def test_a_failed_backup_is_never_the_last_restorable_one(self):
        self.backups = [backup("b-1", state="Error")]
        self.assertFalse(BACKUPS.delete_plan("b-1")["last_restorable"])

    def test_a_backup_list_that_cannot_be_read_stops_the_review(self):
        self.unreadable = True
        with self.assertRaises(urllib.error.HTTPError):
            BACKUPS.delete_plan("b-1")

    def test_a_backup_a_restore_is_still_reading_is_refused(self):
        self.volumes.append({"metadata": {"name": "restored"}, "spec": {"fromBackup": backup("b-1")["status"]["url"]},
                             "status": {"restoreRequired": True, "restoreInitiated": True}})
        p = BACKUPS.delete_plan("b-1")
        self.assertEqual(1, len(p["blockers"]))
        self.assertIn("restored", p["blockers"][0])
        with self.assertRaises(ValueError):
            BACKUPS.delete_backup("b-1", uid="uid-b-1", confirmation="b-1")
        self.assertEqual([], self.sent)

    def test_a_restore_longhorn_has_not_started_yet_holds_the_backup_too(self):
        self.volumes.append({"metadata": {"name": "pvc-new"}, "spec": {"fromBackup": backup("b-1")["status"]["url"]},
                             "status": {"restoreRequired": False, "restoreInitiated": False,
                                        "kubernetesStatus": {"pvcName": "restored-data"}}})
        blockers = BACKUPS.delete_plan("b-1")["blockers"]
        self.assertEqual(1, len(blockers))
        self.assertIn("restored-data", blockers[0])
        self.assertNotIn("pvc-new", blockers[0])

    def test_a_finished_restore_does_not_hold_the_backup(self):
        self.volumes.append({"metadata": {"name": "restored"}, "spec": {"fromBackup": backup("b-1")["status"]["url"]},
                             "status": {"restoreRequired": False, "restoreInitiated": True}})
        self.assertEqual([], BACKUPS.delete_plan("b-1")["blockers"])

    def test_the_delete_is_pinned_to_the_reviewed_backup(self):
        BACKUPS.delete_backup("b-1", uid="uid-b-1", confirmation="b-1")
        method, path, body = self.sent[0][:3]
        self.assertEqual(("DELETE", f"{API}/backups/b-1"), (method, path))
        self.assertEqual({"uid": "uid-b-1"}, body["preconditions"])

    def test_a_backup_made_again_under_the_name_or_an_inexact_name_is_not_deleted(self):
        for uid, confirmation in (("uid-old", "b-1"), ("", "b-1"), ("uid-b-1", "b-"), ("uid-b-1", "")):
            with self.subTest(uid=uid, confirmation=confirmation):
                with self.assertRaises(ValueError):
                    BACKUPS.delete_backup("b-1", uid=uid, confirmation=confirmation)
        self.assertEqual([], self.sent)

    def test_the_routes_pass_the_review_and_its_identity(self):
        from types import SimpleNamespace
        plan = LH.ROUTES[("GET", "/api/lh/backup/delete-plan")]
        self.assertEqual("viewer", plan[0])
        self.assertEqual("uid-b-1", plan[1](SimpleNamespace(query={"name": ["b-1"]}))["uid"])
        delete = LH.ROUTES[("POST", "/api/lh/backup/delete")][1]
        delete(SimpleNamespace(body={"name": "b-1", "uid": "uid-b-1", "confirmation": "b-1"}))
        self.assertEqual("DELETE", self.sent[0][0])

    def agent_plan(self, name="b-1"):
        import homestead_agent_tools as TOOLS
        answer = lambda method, path, query=None, **_: LH.ROUTES[(method, path)][1](
            __import__("types").SimpleNamespace(query={k: [v] for k, v in (query or {}).items()}))
        with mock.patch.object(TOOLS, "call", answer), mock.patch.object(TOOLS, "_as", lambda ctx: {}):
            return TOOLS, TOOLS._plan_delete_backup({"backup": name}, {})

    def test_the_agent_tool_plans_from_the_same_review_and_sends_its_identity(self):
        self.backups = [backup("b-1")]
        self.volumes = []
        _, (shown, body) = self.agent_plan()
        self.assertTrue(shown["plan"]["last_restorable"])
        self.assertIn("last restorable backup", shown["action"])
        self.assertIn("pvc-media no longer exists", shown["action"])
        self.assertEqual({"name": "b-1", "uid": "uid-b-1", "confirmation": "b-1"}, body)

    def test_the_agent_tool_refuses_a_backup_a_restore_is_reading(self):
        self.volumes.append({"metadata": {"name": "restored"}, "spec": {"fromBackup": backup("b-1")["status"]["url"]},
                             "status": {"restoreRequired": True, "restoreInitiated": True}})
        import homestead_agent_tools as TOOLS
        with self.assertRaisesRegex(TOOLS.ToolError, "restored"):
            self.agent_plan()


if __name__ == "__main__":
    unittest.main()
