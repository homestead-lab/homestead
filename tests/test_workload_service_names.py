"""The Services that select a workload's pods are read before anything of the workload is deleted.
A read that fails is not "no Services": the deletion stops, and nothing is changed."""
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

import homestead_cancel as CANCEL
import homestead_deploy_server as DEPLOY_SERVER
import homestead_network_services as SVC

UNREAD = ValueError("Homestead could not read the cluster's Services, so nothing was changed. Try again in a moment.")


def http(code):
    return urllib.error.HTTPError("/x", code, "answer", {}, None)


class WorkloadServiceNamesTests(unittest.TestCase):
    def test_services_that_could_not_be_read_are_an_error_not_an_empty_list(self):
        for error in (UNREAD, http(500), TimeoutError("read timed out")):
            with self.subTest(error=repr(error)), mock.patch.object(SVC, "workload_services", side_effect=error):
                with self.assertRaises(type(error)):
                    SVC.workload_service_names("lab", "frigate")

    def test_a_workload_that_is_already_gone_has_no_services_to_find(self):
        with mock.patch.object(SVC, "workload_services", side_effect=http(404)):
            self.assertEqual([], SVC.workload_service_names("lab", "frigate"))

    def test_the_names_of_the_services_that_select_it(self):
        rows = [{"metadata": {"name": "frigate"}}, {"metadata": {"name": "frigate-rtsp"}}]
        with mock.patch.object(SVC, "workload_services", return_value=rows):
            self.assertEqual(["frigate", "frigate-rtsp"], SVC.workload_service_names("lab", "frigate"))


class DeletionStopsWhenServicesCannotBeReadTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(SVC, "workload_services", side_effect=UNREAD)
        patch.start()
        self.addCleanup(patch.stop)

    def test_deleting_a_workload_changes_nothing(self):
        send, nad = mock.Mock(), mock.Mock()
        with mock.patch.multiple(DEPLOY_SERVER, require_workload_target=mock.DEFAULT, guard_self=mock.DEFAULT,
                                 guard_managed_smb=mock.DEFAULT, ksend=send, create=True), \
                mock.patch.object(DEPLOY_SERVER.LAN, "remove_nad", nad), \
                mock.patch.object(DEPLOY_SERVER, "kget", return_value={}, create=True):
            with self.assertRaises(ValueError):
                DEPLOY_SERVER.delete_workload("lab", "frigate")
        send.assert_not_called()
        nad.assert_not_called()

    def test_cancelling_an_import_notes_nothing_and_so_removes_nothing(self):
        item = {"ref": {}}
        with mock.patch.object(CANCEL.OPS, "keep_cancel_ref") as keep:
            with self.assertRaises(ValueError):
                CANCEL._note_workload(item, "lab", "frigate", {"metadata": {"uid": "u"}})
        keep.assert_not_called()
        self.assertNotIn("cancel_removing", item["ref"])


if __name__ == "__main__":
    unittest.main()
