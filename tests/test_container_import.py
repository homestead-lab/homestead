import copy
import json
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

import homestead_imports as imports
import homestead_container_import as CONTAINER_IMPORT
import homestead_storage_classes as STORAGE_CLASSES
import urllib.error
from fixtures_source import source
from fakes.storage_classes import storage_classes
from rebind import keep_bound


class ContainerImportStorageTests(unittest.TestCase):
    def setUp(self):
        # A volume named with no class goes on the one default class (#1125).
        storage_classes(self, "longhorn-r2")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        journal = mock.patch.object(imports.OPS, "DATA_DIR", temporary.name)
        journal.start()
        self.addCleanup(journal.stop)
        self.sent = []
        self.created = []

        def get(path):
            if path.endswith("/configmaps/homestead-sources"):
                return {"data": {"sources.json": json.dumps([source(**{
                    "name": "unraid", "host": "192.0.2.10", "user": "root", "base_path": "/mnt/user/appdata",
                })])}}
            if path.endswith("/persistentvolumeclaims/shared-appdata"):
                return {"spec": {"storageClassName": "longhorn-rwx", "accessModes": ["ReadWriteMany"]}}
            raise AssertionError(path)

        def send(method, path, body=None, **kwargs):
            self.sent.append((method, path, copy.deepcopy(body)))
            return body or {}

        def create_pvc(ns, name, size, storage_class=None, access_mode="ReadWriteOnce"):
            self.created.append((ns, name, size, storage_class, access_mode))

        def build_deployment(cfg):
            return ({"metadata": {"name": cfg["name"], "namespace": cfg["namespace"]}}, None)

        keep_bound(self, imports, imports.NAMES)   # put back what imports.bind() sets, and the names client it hands on
        imports.bind(get, send, create_pvc, build_deployment, "lab", {})
        self.original_sleep = imports.time.sleep
        imports.time.sleep = lambda _: None

    def tearDown(self):
        imports.time.sleep = self.original_sleep

    def config(self, **extra):
        return {"source": "unraid", "remote_path": "/mnt/user/appdata/example", "name": "example",
                "image": "example/app:latest", "create_workload": False, **extra}

    def test_new_import_uses_selected_longhorn_settings(self):
        result = CONTAINER_IMPORT.import_container(self.config(
            pvc_name="example-config", size_gb=25, storage_class="longhorn-rwx",
            access_mode="ReadWriteMany"))
        self.assertEqual([("lab", "example-config", 25, "longhorn-rwx", "ReadWriteMany")], self.created)
        self.assertEqual("example-config", result["pvc"])
        self.assertEqual("ReadWriteMany", result["access_mode"])
        job = next(body for method, path, body in self.sent if method == "POST" and path.endswith("/jobs"))
        claim = job["spec"]["template"]["spec"]["volumes"][0]["persistentVolumeClaim"]["claimName"]
        self.assertEqual("example-config", claim)

    def test_the_job_records_every_volume_so_cleanup_can_offer_them(self):
        CONTAINER_IMPORT.import_container(self.config(volumes=[
            {"name": "example-config", "create": True, "size_gb": 10},
            {"name": "example-clips", "create": True, "size_gb": 500},
            {"name": "shared-appdata", "create": False}]))

        job = next(body for method, path, body in self.sent if method == "POST" and path.endswith("/jobs"))
        annotations = job["metadata"]["annotations"]
        self.assertEqual("example-config,example-clips,shared-appdata",
                         annotations["homestead.io/import-volumes"])
        self.assertEqual("example-config,example-clips",
                         annotations["homestead.io/import-volumes-created"],
                         "a borrowed claim is never this import's to delete")

    def test_existing_import_reuses_selected_claim_without_creating_one(self):
        result = CONTAINER_IMPORT.import_container(self.config(
            pvc_name="shared-appdata", reuse_existing=True, size_gb=1))
        self.assertEqual([], self.created)
        self.assertEqual("longhorn-rwx", result["storage_class"])
        self.assertEqual("ReadWriteMany", result["access_mode"])

    def reads(self, fail=None):
        """Count the storage-class reads; fail makes each one fail."""
        rows, count = STORAGE_CLASSES.storage_classes(), []

        def read():
            count.append(1)
            if fail:
                raise fail
            return rows
        self.enterContext(mock.patch.object(STORAGE_CLASSES, "storage_classes", read))
        return count

    def test_a_reuse_only_import_does_not_read_the_storage_classes(self):
        """A borrowed claim keeps its own class: nothing to choose, so no read
        and no new way to fail."""
        count = self.reads(fail=AssertionError("a reuse-only import read the storage classes"))
        result = CONTAINER_IMPORT.import_container(self.config(pvc_name="shared-appdata", reuse_existing=True, size_gb=1))
        self.assertEqual([], count)
        self.assertEqual("longhorn-rwx", result["storage_class"])

    def test_new_volumes_with_no_class_read_the_classes_once(self):
        count = self.reads()
        CONTAINER_IMPORT.import_container(self.config(volumes=[
            {"name": "example-config", "create": True, "size_gb": 10},
            {"name": "example-clips", "create": True, "size_gb": 500},
            {"name": "shared-appdata", "create": False}]))
        self.assertEqual(1, len(count), "one read for the whole import, not one per volume or per pass")
        self.assertEqual(["longhorn-r2", "longhorn-r2"], [row[3] for row in self.created])

    def test_an_unread_class_list_is_said_and_nothing_is_made(self):
        self.reads(fail=urllib.error.URLError("connection refused"))
        with self.assertRaisesRegex(RuntimeError, "Homestead could not read the storage classes. It did not "
                                                  "choose one for the imported volumes: .*connection refused"):
            CONTAINER_IMPORT.import_container(self.config(pvc_name="example-config", size_gb=10))
        self.assertEqual([], self.created)
        self.assertEqual([], self.sent)


if __name__ == "__main__":
    unittest.main()


class ImportJobRemovalTests(unittest.TestCase):
    """A failed import must be clearable, or it traps its own volume."""

    def setUp(self):
        self.sent = []
        self.job = {}
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        journal = mock.patch.object(imports.OPS, "DATA_DIR", temporary.name)
        journal.start()
        self.addCleanup(journal.stop)
        self.deployments = set()
        self.unreadable = {}    # path part -> the error a read of it fails with

        def get(path):
            for part, error in self.unreadable.items():
                if part in path:
                    raise error
            if "/deployments/" in path:
                if path.rsplit("/", 1)[-1] in self.deployments:
                    return {"metadata": {"name": path.rsplit("/", 1)[-1]}}
                raise urllib.error.HTTPError(path, 404, "not found", {}, None)
            if "/jobs/" in path:
                if not self.job:
                    raise urllib.error.HTTPError(path, 404, "not found", {}, None)
                return self.job
            return {}

        keep_bound(self, imports, imports.NAMES)   # put back what imports.bind() sets, and the names client it hands on
        imports.bind(get, lambda method, path, body=None, **kw:
                     self.sent.append((method, path)) or {},
                     lambda *a, **k: {}, lambda cfg: ({}, None), "lab", {})

    def test_a_failed_import_job_can_be_removed(self):
        result = CONTAINER_IMPORT.delete_import("homestead-import-obsidian")

        deleted = [path for method, path in self.sent if method == "DELETE"]
        self.assertIn("/apis/batch/v1/namespaces/lab/jobs/homestead-import-obsidian"
                      "?propagationPolicy=Background", deleted)
        self.assertIn("removed", result["message"])

    # A read that failed is not an object that is missing: the plan said "nothing made" and the
    # clean-up then acted on whatever it found.
    FAILURES = (urllib.error.HTTPError("/x", 500, "busy", {}, None),
                urllib.error.HTTPError("/x", 403, "forbidden", {}, None),
                TimeoutError("read timed out"), urllib.error.URLError("connection refused"))

    def annotated_job(self):
        self.job = {"metadata": {"name": "homestead-import-obsidian", "namespace": "lab",
                                 "annotations": {"homestead.io/import-workload": "obsidian",
                                                 "homestead.io/import-volume": "obsidian-appdata",
                                                 "homestead.io/import-volume-created": "true"}}}

    def test_a_job_that_could_not_be_read_fails_the_plan(self):
        for error in self.FAILURES:
            with self.subTest(error=repr(error)):
                self.unreadable = {"/jobs/": error}
                with self.assertRaises(type(error)):
                    CONTAINER_IMPORT.import_cleanup_plan("homestead-import-obsidian")

    def test_an_app_that_could_not_be_read_fails_the_plan(self):
        self.annotated_job()
        self.deployments = {"obsidian"}
        for error in self.FAILURES:
            with self.subTest(error=repr(error)):
                self.unreadable = {"/deployments/": error}
                with self.assertRaises(type(error)):
                    CONTAINER_IMPORT.import_cleanup_plan("homestead-import-obsidian")

    def test_a_job_that_is_not_there_is_an_import_it_knows_nothing_of(self):
        plan = CONTAINER_IMPORT.import_cleanup_plan("homestead-import-obsidian")
        self.assertEqual((False, ""), (plan["known"], plan["workload"]))

    def test_cleaning_up_stops_before_deleting_when_the_copy_pods_cannot_be_listed(self):
        for error in self.FAILURES:
            with self.subTest(error=repr(error)):
                self.sent.clear()
                self.unreadable = {"/pods?": error}
                with self.assertRaises(type(error)):
                    CONTAINER_IMPORT.delete_import("homestead-import-obsidian")
                self.assertEqual([], self.sent, "nothing is deleted on a guess")

    def test_cleaning_up_stops_before_deleting_when_the_pre_pulls_cannot_be_listed(self):
        self.unreadable = {"/daemonsets/": TimeoutError("read timed out")}
        with self.assertRaises(TimeoutError):
            CONTAINER_IMPORT.delete_import("homestead-import-obsidian")
        self.assertEqual([], self.sent)

    def test_a_pre_pull_that_is_not_there_is_not_stopped(self):
        self.assertFalse(CONTAINER_IMPORT._daemonset_exists("pull-obsidian"))

    def test_pods_that_cannot_be_read_are_not_reported_gone(self):
        self.unreadable = {"/pods?": TimeoutError("read timed out")}
        self.assertFalse(CONTAINER_IMPORT.wait_for_pods_gone("lab", "app=obsidian", seconds=0))

    def test_a_pod_list_that_fails_once_is_asked_again_until_the_pods_are_gone(self):
        answers = [TimeoutError("read timed out"), {"items": [{"metadata": {"name": "p"}}]}, {"items": []}]

        def get(path):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        keep_bound(self, imports, imports.NAMES)
        imports.bind(get, lambda *a, **k: {}, lambda *a, **k: {}, lambda cfg: ({}, None), "lab", {})
        with mock.patch.object(CONTAINER_IMPORT.time, "sleep"):
            self.assertTrue(CONTAINER_IMPORT.wait_for_pods_gone("lab", "app=obsidian"))

    def test_the_copy_pods_read_before_the_delete_are_the_ones_stopped(self):
        """The pods listed before the delete are the ones stopped, not a list read again after the Job
        is gone. Without that list, the stop reads them itself, and a read that fails raises."""
        self.unreadable = {"/pods?": TimeoutError("read timed out")}
        with mock.patch.object(CONTAINER_IMPORT, "_job_pods_listed", return_value=[]):
            stopped = CONTAINER_IMPORT._stop_job_pods("homestead-import-obsidian", seconds=5, ns="lab",
                                                      pods=[{"metadata": {"name": "homestead-import-obsidian-x9f2"}}])
        self.assertEqual(["homestead-import-obsidian-x9f2"], stopped)
        with self.assertRaises(TimeoutError):
            CONTAINER_IMPORT._stop_job_pods("homestead-import-obsidian", seconds=0, ns="lab")

    def test_a_copy_pod_that_is_still_there_when_the_wait_runs_out_is_a_pod_left(self):
        pod = [{"metadata": {"name": "homestead-import-obsidian-x9f2"}}]
        clock = iter(range(0, 1000, 5))
        fake_time = mock.Mock(time=lambda: next(clock), sleep=lambda _: None)
        for still in (pod, None):     # still listed, or the list cannot be read
            with self.subTest(still=still), mock.patch.object(CONTAINER_IMPORT, "time", fake_time), \
                    mock.patch.object(CONTAINER_IMPORT, "_job_pods_listed",
                                      **({"return_value": still} if still else {"side_effect": TimeoutError("read timed out")})):
                with self.assertRaisesRegex(TimeoutError, "had not stopped"):
                    CONTAINER_IMPORT._stop_job_pods("homestead-import-obsidian", seconds=20, ns="lab", pods=pod)

    def test_removing_an_import_whose_copy_pod_will_not_stop_names_the_pod_as_left(self):
        """On the Imports page: the Job is deleted (as Kubernetes does) before the wait for the pod runs out."""
        self.annotated_job()
        pod = [{"metadata": {"name": "homestead-import-obsidian-x9f2"}}]

        def send(method, path, body=None, **kw):
            self.sent.append((method, path))
            if method == "DELETE" and "/jobs/" in path:
                self.job = {}
            return {}
        keep_bound(self, imports, imports.NAMES)
        imports.bind(imports.kget, send, lambda *a, **k: {}, lambda cfg: ({}, None), "lab", {})
        clock = iter(range(0, 1000, 5))
        request = mock.Mock(body={"name": "homestead-import-obsidian", "namespace": "lab"})
        with mock.patch.object(CONTAINER_IMPORT, "time", mock.Mock(time=lambda: next(clock), sleep=lambda _: None)), \
                mock.patch.object(CONTAINER_IMPORT, "_job_pods_listed", return_value=pod), \
                mock.patch.object(CONTAINER_IMPORT, "_drop_source_copy"):
            with self.assertRaises(ValueError) as caught:
                imports._delete_import(request)
        message = str(caught.exception)
        self.assertIn("Import homestead-import-obsidian was removed, but not everything with it. Still there: "
                      "its copy pod", message)
        self.assertIn("homestead-import-obsidian-x9f2", message)

    def delete_with_service_answer(self, error):
        """The legacy removal of an app, its Service deletion answering with error."""
        self.annotated_job()
        self.deployments = {"obsidian"}

        def send(method, path, body=None, **kw):
            self.sent.append((method, path))
            if "/services/" in path:
                raise error
            return {}
        keep_bound(self, imports, imports.NAMES)
        imports.bind(imports.kget, send, lambda *a, **k: {}, lambda cfg: ({}, None), "lab", {})
        request = mock.Mock(body={"name": "homestead-import-obsidian", "namespace": "lab", "remove_workload": True})
        with mock.patch.object(imports, "guard_managed_smb", create=True), \
                mock.patch.object(imports, "workload_service_names", return_value=[], create=True), \
                mock.patch.object(CONTAINER_IMPORT, "wait_for_pods_gone"):
            return imports._delete_import(request)

    def test_a_service_that_was_already_gone_is_passed_over(self):
        result = self.delete_with_service_answer(urllib.error.HTTPError("/x", 404, "gone", {}, None))
        self.assertIn("workload obsidian", result["removed"])

    def test_a_service_that_could_not_be_deleted_is_said_not_passed_over(self):
        with self.assertRaisesRegex(ValueError, "Still there: address obsidian"):
            self.delete_with_service_answer(urllib.error.HTTPError("/x", 500, "busy", {}, None))

    def test_removing_the_app_of_an_import_reads_its_services_before_deleting_anything(self):
        self.annotated_job()
        self.deployments = {"obsidian"}
        keep_bound(self, imports, imports.NAMES)
        imports.bind(imports.kget, lambda method, path, body=None, **kw: self.sent.append((method, path)) or {},
                     lambda *a, **k: {}, lambda cfg: ({}, None), "lab", {})
        request = mock.Mock(body={"name": "homestead-import-obsidian", "namespace": "lab", "remove_workload": True})
        unread = ValueError("Homestead could not read the cluster's Services, so nothing was changed.")
        with mock.patch.object(imports, "guard_managed_smb", create=True), \
                mock.patch.object(imports, "workload_service_names", side_effect=unread, create=True):
            with self.assertRaises(ValueError):
                imports._delete_import(request)
        self.assertEqual([], self.sent, "not the Job, not the app")

    def test_cancelling_a_running_copy_kills_its_pod_before_returning(self):
        """Background deletion leaves rsync running, holding the volumes open."""
        pods = {"items": [{"metadata": {"name": "homestead-import-obsidian-x9f2"}}]}
        original = imports.kget

        def get(path):
            if "/pods?" in path:
                return pods if "homestead-import-obsidian" in path else {"items": []}
            return original(path)

        def send(method, path, body=None, **kwargs):
            self.sent.append((method, path))
            if "/pods/" in path:
                pods["items"] = []
            return {}

        keep_bound(self, imports, imports.NAMES)   # put back what imports.bind() sets, and the names client it hands on
        imports.bind(get, send, lambda *a, **k: {}, lambda cfg: ({}, None), "lab", {})

        result = CONTAINER_IMPORT.delete_import("homestead-import-obsidian")

        self.assertEqual(["homestead-import-obsidian-x9f2"], result["pods_removed"])
        pod_delete = next(path for method, path in self.sent if "/pods/" in path)
        self.assertIn("gracePeriodSeconds=0", pod_delete)
        self.assertLess(self.sent.index(("DELETE", pod_delete)), len(self.sent),
                        "the pod goes before the caller deletes any claim")

    def test_a_cleanup_plan_reports_what_the_import_created(self):
        self.job = {"metadata": {"name": "homestead-import-obsidian", "namespace": "lab",
                                 "labels": {"homestead.io/app": "obsidian"},
                                 "annotations": {"homestead.io/import-workload": "obsidian",
                                                 "homestead.io/import-volume": "obsidian-appdata",
                                                 "homestead.io/import-volume-created": "true"}}}
        self.deployments = {"obsidian"}

        plan = CONTAINER_IMPORT.import_cleanup_plan("homestead-import-obsidian")

        self.assertEqual(("obsidian", "obsidian-appdata", True, True),
                         (plan["workload"], plan["volume"], plan["volume_created"], plan["known"]))

    def test_a_borrowed_volume_is_never_offered_for_deletion(self):
        self.job = {"metadata": {"name": "homestead-import-plex", "namespace": "lab",
                                 "annotations": {"homestead.io/import-workload": "plex",
                                                 "homestead.io/import-volume": "plexmedia",
                                                 "homestead.io/import-volume-created": "false"}}}
        self.deployments = {"plex"}

        self.assertFalse(CONTAINER_IMPORT.import_cleanup_plan("homestead-import-plex")["volume_created"])

    def test_every_volume_an_import_created_is_offered(self):
        """An import that filled appdata and recordings has to clean up both."""
        self.job = {"metadata": {"name": "homestead-import-frigate", "namespace": "lab",
                                 "annotations": {
                                     "homestead.io/import-workload": "frigate",
                                     "homestead.io/import-volume": "frigate-appdata",
                                     "homestead.io/import-volume-created": "true",
                                     "homestead.io/import-volumes": "frigate-appdata,frigate-recordings",
                                     "homestead.io/import-volumes-created":
                                         "frigate-appdata,frigate-recordings"}}}
        self.deployments = {"frigate"}

        plan = CONTAINER_IMPORT.import_cleanup_plan("homestead-import-frigate")

        self.assertEqual([{"name": "frigate-appdata", "created": True},
                          {"name": "frigate-recordings", "created": True}], plan["volumes"])

    def test_a_volume_the_import_borrowed_is_listed_but_not_deletable(self):
        self.job = {"metadata": {"name": "homestead-import-frigate", "namespace": "lab",
                                 "annotations": {
                                     "homestead.io/import-workload": "frigate",
                                     "homestead.io/import-volume": "frigate-appdata",
                                     "homestead.io/import-volume-created": "true",
                                     "homestead.io/import-volumes": "frigate-appdata,cctv-archive",
                                     "homestead.io/import-volumes-created": "frigate-appdata"}}}
        self.deployments = {"frigate"}

        plan = CONTAINER_IMPORT.import_cleanup_plan("homestead-import-frigate")

        self.assertEqual([True, False], [row["created"] for row in plan["volumes"]])

    def test_an_import_recorded_before_the_list_still_offers_its_volume(self):
        self.job = {"metadata": {"name": "homestead-import-obsidian", "namespace": "lab",
                                 "annotations": {"homestead.io/import-workload": "obsidian",
                                                 "homestead.io/import-volume": "obsidian-appdata",
                                                 "homestead.io/import-volume-created": "true"}}}
        self.deployments = {"obsidian"}

        plan = CONTAINER_IMPORT.import_cleanup_plan("homestead-import-obsidian")

        self.assertEqual([{"name": "obsidian-appdata", "created": True}], plan["volumes"])

    def test_a_workload_already_gone_is_not_offered_either(self):
        self.job = {"metadata": {"name": "homestead-import-obsidian", "namespace": "lab",
                                 "annotations": {"homestead.io/import-workload": "obsidian",
                                                 "homestead.io/import-volume": "obsidian-appdata",
                                                 "homestead.io/import-volume-created": "true"}}}
        self.deployments = set()

        self.assertEqual("", CONTAINER_IMPORT.import_cleanup_plan("homestead-import-obsidian")["workload"])

    def test_an_import_from_before_the_record_says_it_does_not_know(self):
        self.job = {"metadata": {"name": "homestead-import-old", "namespace": "lab",
                                 "labels": {"homestead.io/app": "old"}}}
        self.deployments = {"old"}

        plan = CONTAINER_IMPORT.import_cleanup_plan("homestead-import-old")

        self.assertFalse(plan["known"])
        self.assertFalse(plan["volume_created"], "an unknown volume is never deletable")

    def test_only_homestead_import_jobs_are_removable(self):
        for name in ("", "kube-system-thing", "homestead-pull-frigate", "../../etc"):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "unknown import job"):
                    CONTAINER_IMPORT.delete_import(name)
        self.assertEqual([], self.sent)


class ImportStatusNamespaceTests(unittest.TestCase):
    """Transfers lists imports in every namespace, and a copy elsewhere gives
    back the source password it borrowed once it has finished."""

    def test_every_namespace_is_listed_and_a_finished_copy_drops_its_password(self):
        label = imports.NAMES.key("task")
        jobs = {"items": [
            {"metadata": {"name": "homestead-import-a", "namespace": "lab", "labels": {label: "import"}},
             "status": {"succeeded": 1}},
            {"metadata": {"name": "homestead-import-b", "namespace": "media", "labels": {label: "import"}},
             "status": {"succeeded": 1}},
            {"metadata": {"name": "homestead-import-c", "namespace": "media", "labels": {label: "import"}},
             "status": {"active": 1}}]}
        asked, sent = [], []

        def get(path):
            asked.append(path)
            if path.startswith("/apis/batch/v1/jobs?"):
                return jobs
            return {"items": []}
        with mock.patch.object(imports, "kget", side_effect=get), \
             mock.patch.object(imports.NAMES, "kget", side_effect=get), \
             mock.patch.object(imports, "ksend", side_effect=lambda *a, **k: sent.append(a[:2])), \
             mock.patch.object(imports, "NS", "lab"):
            rows = CONTAINER_IMPORT.import_status()
            self.assertEqual([], sent, "listing the imports removes nothing (#622)")
            CONTAINER_IMPORT._drop_finished_copies()
        self.assertEqual({("lab", "homestead-import-a"), ("media", "homestead-import-b"), ("media", "homestead-import-c")},
                         {(r["namespace"], r["name"]) for r in rows})
        self.assertEqual([("DELETE", "/api/v1/namespaces/media/secrets/homestead-import-b-source")], sent,
                         "only the finished copy outside the default namespace, never the source's own")
