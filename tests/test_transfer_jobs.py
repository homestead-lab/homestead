"""Copies between volumes with two or more copies of Homestead
(homestead_transfer_jobs): a poll, a Close or the leader's idle sweep can
reach a copy other than the one running the job. That copy's memory knows
nothing of it; the job file on the shared data volume does.

"Another copy" here is this process with the files module's memory emptied
(its _JOBS and BUSY_CLAIMS), over one temporary data folder: what two
copies share is that folder, and nothing else."""
import errno
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_files as files
import homestead_shared as SHARED
import homestead_transfer_jobs as JOBS
from rebind import keep_bound

REAL_THREAD = files.threading.Thread
HELPER_A, HELPER_B = files.pod_name("data-a"), files.pod_name("data-b")


class Base(unittest.TestCase):
    def setUp(self):
        keep_bound(self, files)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.sent, self.started = [], []
        patches = [mock.patch.object(SHARED, "DIR", folder.name),
                   mock.patch.object(files, "open_session", side_effect=lambda ns, pvc: {"namespace": ns, "pod": files.pod_name(pvc)}),
                   mock.patch.object(files, "_touch", return_value=True),
                   mock.patch.object(files, "_sh", side_effect=lambda ns, pod, script, **k:
                                     (b"", "") if "for n in" in script else (b"yes", "")),
                   mock.patch.object(files.threading, "Thread", side_effect=self.thread),
                   mock.patch.dict(JOBS._unreadable, since=None)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(files._JOBS.clear)
        self.addCleanup(files.BUSY_CLAIMS.clear)
        helpers = {HELPER_A: helper("data-a"), HELPER_B: helper("data-b")}
        files.bind(lambda path: helpers[path.rsplit("/", 1)[-1]],
                   lambda method, path, body=None, **kw: self.sent.append((method, path)) or {},
                   None, "", None, {"kube-system"})

    def thread(self, target, args=(), name="", daemon=True):
        """The copy is held, not run: it is still running for the test. Any
        other thread (a job's heartbeat) is a real one."""
        if name != "files-transfer":
            return REAL_THREAD(target=target, args=args, name=name, daemon=daemon)
        return mock.Mock(start=lambda: self.started.append((target, args)))

    def start_copy(self, move=True):
        answer = files.transfer({"namespace": "lab", "pvc": "data-a", "path": ""},
                                {"namespace": "lab", "pvc": "data-b", "path": ""}, ["a"], move=move)
        return answer["job"]["id"]

    @staticmethod
    def as_another_copy():
        files._JOBS.clear()
        files.BUSY_CLAIMS.clear()

    def deleted(self):
        return [path for method, path in self.sent if method == "DELETE"]


def helper(claim):
    return {"metadata": {"name": files.pod_name(claim), "namespace": "lab", "uid": "u-" + claim, "resourceVersion": "1",
                         "creationTimestamp": "2026-12-13T00:00:00Z", "labels": {"homestead.io/task": "files"},
                         "annotations": {files.SEEN: "1"}},
            "spec": {"activeDeadlineSeconds": 14400,
                     "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": claim}}]},
            "status": {"phase": "Running"}}


class Polls(Base):
    def test_a_copy_started_in_another_copy_of_homestead_is_shown_running_here(self):
        job = self.start_copy()
        self.as_another_copy()
        shown = files.transfer_status(job)
        self.assertEqual(("running", "data-a", "data-b"), (shown["status"], shown["from"], shown["to"]))
        self.assertNotIn("uses", shown)

    def test_its_progress_and_its_end_are_what_its_copy_last_saved(self):
        job = self.start_copy()
        record = files._JOBS[job]
        record["bytes"] = 4096
        JOBS.put(record)
        self.as_another_copy()
        self.assertEqual(4096, files.transfer_status(job)["bytes"])
        record.update(status="done", finished=time.time())
        JOBS.put(record)
        self.assertEqual("done", files.transfer_status(job)["status"])

    def test_a_copy_whose_homestead_stopped_is_shown_failed_after_a_minute(self):
        job = self.start_copy()
        JOBS.put(files._JOBS[job], now=time.time() - JOBS.STOPPED_AFTER - 1)
        self.as_another_copy()
        shown = files.transfer_status(job)
        self.assertEqual(("failed", JOBS.STOPPED), (shown["status"], shown["error"]))

    def test_the_heartbeat_keeps_saving_while_the_job_runs_and_saves_its_end(self):
        job = self.start_copy()
        record = files._JOBS[job]
        beats = []
        real_put = JOBS.put
        with mock.patch.object(JOBS, "BEAT_EVERY", 0.01), \
                mock.patch.object(JOBS, "put", side_effect=lambda j, now=None: beats.append(j["status"]) or real_put(j, now)):
            with JOBS.running(record):
                deadline = time.time() + 2
                while len(beats) < 3 and time.time() < deadline:
                    time.sleep(0.01)
                record.update(status="done", finished=time.time())
        self.assertGreaterEqual(beats.count("running"), 2)
        self.assertEqual("done", beats[-1])
        self.assertNotIn(("lab", "data-b"), JOBS.busy_claims())


class Closing(Base):
    def test_closing_during_a_copy_keeps_both_helpers(self):
        self.start_copy()
        for claim in ("data-a", "data-b"):
            self.assertEqual({"ok": True, "stopped": False, "busy": True}, files.close_session("lab", claim))
        self.assertEqual([], self.deleted())

    def test_closing_in_another_copy_of_homestead_keeps_them_too(self):
        self.start_copy()
        self.as_another_copy()
        self.assertTrue(files.close_session("lab", "data-b")["busy"])
        self.assertEqual([], self.deleted())

    def test_once_the_copy_has_ended_closing_stops_the_helper(self):
        job = self.start_copy()
        target, args = self.started[0]
        with mock.patch.object(files, "_transfer", side_effect=lambda j, *a: j.update(status="done", finished=time.time())):
            target(*args)
        self.assertEqual(set(), files.BUSY_CLAIMS)
        self.assertEqual("done", files.transfer_status(job)["status"])
        self.assertNotIn("busy", files.close_session("lab", "data-b", wait=1, sleep=lambda _: None))
        self.assertEqual(["/api/v1/namespaces/lab/pods/" + HELPER_B], self.deleted())

    def test_closing_while_the_job_file_cannot_be_read_keeps_the_helper(self):
        self.start_copy()
        self.as_another_copy()
        with mock.patch.object(SHARED, "read_json", side_effect=SHARED.Unreadable("temporary read error")):
            self.assertIs(True, files.close_session("lab", "data-b").get("busy"))
        self.assertEqual([], self.deleted())

    def test_a_copy_whose_homestead_stopped_no_longer_holds_its_helpers(self):
        job = self.start_copy()
        JOBS.put(files._JOBS[job], now=time.time() - JOBS.STOPPED_AFTER - 1)
        self.as_another_copy()
        with mock.patch.object(files, "_pod_status", return_value=None):
            self.assertNotIn("busy", files.close_session("lab", "data-b"))


class IdleSweep(Base):
    def setUp(self):
        super().setUp()
        pods = {"items": [helper("data-a"), helper("data-b")]}
        files.bind(lambda path: pods, lambda method, path, body=None, **kw: self.sent.append((method, path)) or {},
                   None, "", None, {"kube-system"})

    def test_the_leader_leaves_helpers_a_copy_in_another_copy_uses(self):
        self.start_copy()
        self.as_another_copy()
        self.assertEqual([], files.cleanup(time.time()))

    def test_read_error_defers_cleanup(self):
        # Review of #1713: one failed read made both helpers look idle mid-copy.
        self.start_copy()
        self.as_another_copy()
        now = time.time()
        self.assertEqual([], files.cleanup(now))
        with mock.patch.object(SHARED, "read_json", side_effect=SHARED.Unreadable("temporary read error")):
            self.assertEqual([], files.cleanup(now + 1))
        self.assertEqual([], files.cleanup(now + 2))
        self.assertEqual([], self.deleted())
        # A copy whose Homestead stopped beating still frees them.
        self.assertEqual(sorted([HELPER_A, HELPER_B]), sorted(files.cleanup(now + JOBS.STOPPED_AFTER + 2)))

    def test_a_job_file_unreadable_for_longer_than_a_stopped_copy_frees_helpers(self):
        self.start_copy()
        self.as_another_copy()
        now = time.time()
        with mock.patch.object(SHARED, "read_json", side_effect=SHARED.Unreadable("read error")):
            self.assertEqual([], files.cleanup(now))
            self.assertEqual([], files.cleanup(now + JOBS.STOPPED_AFTER))
            self.assertEqual(sorted([HELPER_A, HELPER_B]), sorted(files.cleanup(now + JOBS.STOPPED_AFTER + 1)))

    def test_it_removes_idle_helpers_no_job_uses(self):
        self.assertEqual(sorted([HELPER_A, HELPER_B]), sorted(files.cleanup(time.time())))


class Store(unittest.TestCase):
    def test_finished_jobs_go_after_an_hour_and_an_unwritable_volume_never_raises(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(SHARED, "DIR", folder):
            now = time.time()
            JOBS.put({"id": "old", "status": "done", "finished": now - 3700, "uses": JOBS.uses()}, now=now - 3700)
            JOBS.put({"id": "new", "status": "running", "uses": JOBS.uses(claims=[("lab", "x")])}, now=now)
            self.assertIsNone(JOBS.get("old", now))
            self.assertEqual({("lab", "x")}, JOBS.busy_claims(now))
        with mock.patch.object(SHARED, "update_file", side_effect=OSError("read-only file system")), \
                mock.patch.object(SHARED, "read_json", side_effect=SHARED.Unreadable("unreadable")):
            self.assertFalse(JOBS.put({"id": "x", "status": "running"}))
            with mock.patch.dict(JOBS._unreadable, since=None), self.assertRaises(JOBS.Unknown):
                JOBS.busy_claims()
            self.assertIsNone(JOBS.get("x"))

    def test_a_file_that_cannot_be_read_is_started_again_and_said_once(self):
        # Review of #1700 (N1): otherwise every copy kept its jobs to itself for good.
        import io
        import json
        import os
        from contextlib import redirect_stdout
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(SHARED, "DIR", folder), \
                mock.patch.object(JOBS, "_said", set(), create=True):
            with open(os.path.join(folder, "transfer-jobs.json"), "w") as handle:
                handle.write("{not json")
            said = io.StringIO()
            with redirect_stdout(said):
                self.assertTrue(JOBS.put({"id": "a", "status": "running", "uses": JOBS.uses(claims=[("lab", "x")])}))
                self.assertTrue(JOBS.put({"id": "b", "status": "running", "uses": JOBS.uses()}))
            with open(os.path.join(folder, "transfer-jobs.json")) as handle:
                self.assertEqual({"a", "b"}, set(json.load(handle)["jobs"]))
            self.assertEqual({("lab", "x")}, JOBS.busy_claims())
            self.assertEqual(1, said.getvalue().count("starts its list"))

    def test_a_read_that_failed_on_the_volume_keeps_other_copies_jobs(self):
        # Review of #1713: a temporary I/O error is not a broken file.
        def io_error(path, default):
            raise SHARED.Unreadable("temporary read error") from OSError(errno.EIO, "Input/output error")
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(SHARED, "DIR", folder), \
                mock.patch.object(JOBS, "_said", set(), create=True):
            JOBS.put({"id": "z", "status": "running", "uses": JOBS.uses(claims=[("lab", "x")])})
            with open(os.path.join(folder, "transfer-jobs.json")) as handle:
                before = json.load(handle)
            with mock.patch.object(SHARED, "read_json", side_effect=io_error):
                self.assertFalse(JOBS.put({"id": "a", "status": "running", "uses": JOBS.uses()}))
            with open(os.path.join(folder, "transfer-jobs.json")) as handle:
                self.assertEqual(before, json.load(handle))

    def test_a_file_in_another_format_is_left_as_it_is(self):
        # Review of #1700 (N3): in a rolling update two formats must not wipe each other's jobs.
        import json
        import os
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(SHARED, "DIR", folder), \
                mock.patch.object(JOBS, "_said", set(), create=True):
            other = {"format": JOBS.FORMAT + 1, "jobs": {"z": {"id": "z", "anything": 1}}}
            with open(os.path.join(folder, "transfer-jobs.json"), "w") as handle:
                json.dump(other, handle)
            self.assertFalse(JOBS.put({"id": "a", "status": "running", "uses": JOBS.uses()}))
            with open(os.path.join(folder, "transfer-jobs.json")) as handle:
                self.assertEqual(other, json.load(handle))


if __name__ == "__main__":
    unittest.main()
