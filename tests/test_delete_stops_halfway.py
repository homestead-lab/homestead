"""Deleting an app, and removing an import's app and volumes, against the fake API server: one delete that
fails leaves a state a second try can finish, and what is said is true."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import homestead_container_import as CONTAINER_IMPORT
import homestead_deploy_server as DEPLOY_SERVER
import homestead_imports as imports
import homestead_kube as K
import homestead_network_services as SVC
import homestead_network_state as STATE
from fakes.kube import Kube
from rebind import keep_bound

NS = "lab"
APP = f"/apis/apps/v1/namespaces/{NS}/deployments/frigate"


def service(name):
    return {"apiVersion": "v1", "kind": "Service", "metadata": {"namespace": NS, "name": name},
            "spec": {"selector": {"app": "frigate"}}}


def svc_path(name):
    return f"/api/v1/namespaces/{NS}/services/{name}"


class World(unittest.TestCase):
    def setUp(self):
        self.kube = self.enterContext(Kube())
        self.kube.add({"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"namespace": NS, "name": "frigate"},
                       "spec": {"selector": {"matchLabels": {"app": "frigate"}}}})
        for name in ("frigate", "frigate-rtsp", "frigate-web"):
            self.kube.add(service(name))
        self.enterContext(mock.patch.object(STATE, "kget", K.kget))

    def there(self, *paths):
        return [path for path in paths if self.kube.object(path) is not None]


class DeleteAppTests(World):
    def delete_keeping_network(self):
        """The same, with the caller's own patch of the LAN network."""
        with mock.patch.multiple(DEPLOY_SERVER, require_workload_target=mock.DEFAULT, guard_self=mock.DEFAULT,
                                 guard_managed_smb=mock.DEFAULT, kget=K.kget, ksend=K.ksend, create=True), \
                mock.patch.object(DEPLOY_SERVER.OUTAGE, "forget"):
            return DEPLOY_SERVER.delete_workload(NS, "frigate")

    def delete(self):
        with mock.patch.object(DEPLOY_SERVER.LAN, "remove_nad"):
            return self.delete_keeping_network()

    def test_a_service_that_cannot_be_deleted_is_named_and_a_second_try_finishes(self):
        self.kube.fail(svc_path("frigate-rtsp"), 500, method="DELETE")
        with self.assertRaises(ValueError) as caught:
            self.delete()
        said = str(caught.exception)
        self.assertIn("address frigate-rtsp", said)
        self.assertIn("Still there", said)
        self.assertEqual([svc_path("frigate-rtsp")], self.there(svc_path("frigate"), svc_path("frigate-rtsp"), svc_path("frigate-web")),
                         "every other address was still tried")
        self.assertIsNotNone(self.kube.object(APP), "the app stays, so the next try finds all its addresses")
        self.assertIn("frigate-rtsp", self.delete())
        self.assertEqual([], self.there(APP, svc_path("frigate"), svc_path("frigate-rtsp"), svc_path("frigate-web")))

    def with_secret(self):
        dep = self.kube.object(APP)
        dep["metadata"].setdefault("annotations", {})["homestead.io/env-secret"] = "frigate-env"
        self.kube.add(dep)
        self.kube.add({"apiVersion": "v1", "kind": "Secret",
                       "metadata": {"namespace": NS, "name": "frigate-env", "labels": {"homestead.io/env-for": "frigate"}}})
        return f"/api/v1/namespaces/{NS}/secrets/frigate-env"

    def test_a_secret_that_cannot_be_deleted_keeps_the_app_and_a_second_try_finishes(self):
        secret = self.with_secret()
        self.kube.fail(secret, 500, method="DELETE")
        with self.assertRaises(ValueError) as caught:
            self.delete()
        said = str(caught.exception)
        self.assertIn("Deleted this time: address frigate", said)
        self.assertIn("Still there: its variables' Secret, app frigate", said)
        self.assertNotIn("Deleted this time: nothing", said)
        self.assertIsNotNone(self.kube.object(APP), "the app stays: the Secret is found from it")
        self.assertIsNotNone(self.kube.object(secret))
        self.delete()
        self.assertEqual([], self.there(APP, secret))

    def test_an_app_that_fails_after_the_secret_went_is_named_and_the_network_is_kept(self):
        secret = self.with_secret()
        self.kube.fail(APP, 500, method="DELETE")
        with mock.patch.object(DEPLOY_SERVER.LAN, "remove_nad") as network, \
                self.assertRaises(ValueError) as caught:
            self.delete_keeping_network()
        self.assertIn("Deleted this time: address frigate, address frigate-rtsp, address frigate-web, its variables' Secret.", str(caught.exception))
        self.assertIn("Still there: app frigate", str(caught.exception))
        network.assert_not_called()
        self.assertIsNone(self.kube.object(secret))

    def test_the_app_is_named_among_what_was_deleted(self):
        removed_network = mock.Mock()
        with mock.patch.object(DEPLOY_SERVER.LAN, "remove_nad", removed_network):
            self.delete_keeping_network()
        removed_network.assert_called_once_with(NS, "frigate")

    def test_a_service_delete_that_times_out_is_said_like_any_other(self):
        self.kube.fail(svc_path("frigate-rtsp"), TimeoutError("read timed out"), method="DELETE")
        with self.assertRaises(ValueError) as caught:
            self.delete()
        self.assertIn("Deleted this time: address frigate, address frigate-web", str(caught.exception))
        self.assertIn("Still there: address frigate-rtsp", str(caught.exception))

    def test_the_app_that_cannot_be_deleted_is_named_and_gone_on_a_second_try(self):
        self.kube.fail(APP, 500, method="DELETE")
        with self.assertRaisesRegex(ValueError, "Still there: app frigate"):
            self.delete()
        self.assertEqual([], self.there(svc_path("frigate"), svc_path("frigate-rtsp"), svc_path("frigate-web")))
        self.delete()
        self.assertIsNone(self.kube.object(APP))

    def test_an_app_that_is_already_gone_is_not_a_failure(self):
        self.kube.discard(APP)
        self.delete()      # its own address goes; the others cannot be found without the app, and a try never gets this far with one left
        self.assertEqual([], self.there(svc_path("frigate")))

    def test_an_app_that_cannot_be_read_is_not_deleted(self):
        self.kube.fail(APP, 500, method="GET", times=5)
        with self.assertRaises(Exception):
            self.delete()
        self.assertEqual([], self.kube.writes)

    def test_services_that_cannot_be_listed_stop_it_before_any_delete(self):
        self.kube.fail("/api/v1/namespaces/lab/services", 500, method="GET", times=5)
        with self.assertRaises(ValueError):
            self.delete()
        self.assertEqual([], self.kube.writes)


class RemoveImportTests(World):
    def setUp(self):
        super().setUp()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.enterContext(mock.patch.object(imports.OPS, "DATA_DIR", temporary.name))
        self.kube.add({"apiVersion": "batch/v1", "kind": "Job", "metadata": {
            "namespace": NS, "name": "homestead-import-frigate", "labels": {"homestead.io/app": "frigate"},
            "annotations": {"homestead.io/import-workload": "frigate", "homestead.io/import-volume": "frigate-appdata",
                            "homestead.io/import-volume-created": "true"}}})
        self.kube.add({"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"namespace": NS, "name": "frigate-appdata"}})
        keep_bound(self, imports, imports.NAMES)
        imports.bind(K.kget, K.ksend, lambda *a, **k: {}, lambda cfg: ({}, None), NS, {})
        self.job = f"/apis/batch/v1/namespaces/{NS}/jobs/homestead-import-frigate"
        self.claim = f"/api/v1/namespaces/{NS}/persistentvolumeclaims/frigate-appdata"

    def remove(self):
        request = mock.Mock(body={"name": "homestead-import-frigate", "namespace": NS, "remove_workload": True,
                                  "remove_volumes": ["frigate-appdata"]})
        with mock.patch.object(imports, "guard_managed_smb", create=True), \
                mock.patch.object(imports, "workload_service_names", side_effect=SVC.workload_service_names, create=True):
            return imports._delete_import(request)

    def test_a_service_that_cannot_be_deleted_keeps_the_import_so_a_second_try_finishes(self):
        self.kube.fail(svc_path("frigate-rtsp"), 500, method="DELETE")
        with self.assertRaises(ValueError) as caught:
            self.remove()
        said = str(caught.exception)
        self.assertIn("address frigate-rtsp", said)
        self.assertIn("volume frigate-appdata, not tried", said)
        self.assertNotRegex(said, "will not delete|Import .* removed")
        self.assertEqual([svc_path("frigate-rtsp")], self.there(svc_path("frigate"), svc_path("frigate-rtsp"), svc_path("frigate-web")))
        self.assertEqual([APP, self.job, self.claim], self.there(APP, self.job, self.claim),
                         "the app, the Job (its record) and the volume are kept for the next try")
        result = self.remove()
        self.assertEqual(["workload frigate", "volume frigate-appdata"], result["removed"])
        self.assertEqual([], self.there(APP, self.job, self.claim, svc_path("frigate-rtsp")))

    def test_a_volume_that_cannot_be_deleted_keeps_the_job_and_is_named(self):
        self.kube.fail(self.claim, 500, method="DELETE")
        with self.assertRaises(ValueError) as caught:
            self.remove()
        self.assertIn("Still there: volume frigate-appdata", str(caught.exception))
        self.assertIsNone(self.kube.object(APP))
        self.assertIsNotNone(self.kube.object(self.job))
        self.remove()
        self.assertEqual([], self.there(self.job, self.claim))

    def test_a_job_that_cannot_be_deleted_says_what_was_removed(self):
        self.kube.fail(self.job, 500, method="DELETE")
        with self.assertRaises(ValueError) as caught:
            self.remove()
        said = str(caught.exception)
        self.assertIn("Removed this time:", said)
        self.assertIn("workload frigate", said)
        self.assertIn("Still there: the copy job", said)
        self.assertIsNotNone(self.kube.object(self.job))
        self.remove()
        self.assertEqual([], self.there(self.job, APP, self.claim))

    def test_a_pre_pull_that_cannot_be_stopped_is_named_and_not_blamed_on_the_copy_job(self):
        pull = f"/apis/apps/v1/namespaces/{NS}/daemonsets/homestead-pull-frigate"
        self.kube.add({"apiVersion": "apps/v1", "kind": "DaemonSet",
                       "metadata": {"namespace": NS, "name": "homestead-pull-frigate"}})
        self.kube.fail(pull, 500, method="DELETE")
        with self.assertRaises(ValueError) as caught:
            self.remove()
        said = str(caught.exception)
        self.assertIn("Removed this time:", said)
        self.assertIn("workload frigate", said)
        self.assertIn("Still there: the image pre-pull homestead-pull-frigate (stop it from the image cache page)", said)
        self.assertNotIn("copy job", said)
        self.assertNotIn("Remove the import again", said)
        self.assertEqual([], self.there(self.job, APP, self.claim), "the import is removed: nothing to remove again")

    def test_a_copy_pod_that_cannot_be_deleted_is_named_with_what_to_do(self):
        pod = f"/api/v1/namespaces/{NS}/pods/homestead-import-frigate-x9f2"
        self.kube.add({"apiVersion": "v1", "kind": "Pod", "metadata": {
            "namespace": NS, "name": "homestead-import-frigate-x9f2", "labels": {"job-name": "homestead-import-frigate"}}})
        self.kube.fail(pod, 500, method="DELETE")
        with self.assertRaises(ValueError) as caught:
            self.remove()
        said = str(caught.exception)
        self.assertIn("Still there: its copy pod", said)
        self.assertIn("homestead-import-frigate-x9f2", said)
        self.assertNotIn("Remove the import again", said)
        self.assertIsNone(self.kube.object(self.job))

    def test_a_service_delete_that_times_out_keeps_the_import_and_is_said(self):
        self.kube.fail(svc_path("frigate-web"), TimeoutError("read timed out"), method="DELETE")
        with self.assertRaisesRegex(ValueError, "Still there: address frigate-web"):
            self.remove()
        self.assertIsNotNone(self.kube.object(self.job))

    def test_pods_that_had_not_stopped_are_said(self):
        with mock.patch.object(CONTAINER_IMPORT, "wait_for_pods_gone", return_value=False):
            result = self.remove()
        self.assertIn("pods had not stopped yet", result["message"])

    def test_a_volume_that_cannot_be_checked_afterwards_is_said_not_skipped(self):
        self.kube.fail(self.claim, 500, method="GET")
        result = self.remove()
        self.assertIn("could not check whether frigate-appdata has finished deleting", result["message"])
        self.assertIsNone(self.kube.object(self.claim))


if __name__ == "__main__":
    unittest.main()
