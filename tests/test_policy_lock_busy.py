"""The platform policy lock, when another change holds it (#1743).

A platform step or a kernel-hold round can hold it for minutes. A request on
the same replica used to wait for as long as that took, with a request slot
held; one on another replica gave up after 10 s saying "The shared job store
is busy", which is another lock. Both now give up after the same 10 s and say
what is in the way. Every other strict shared lock keeps its wait."""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_shared as SHARED
import homestead_validated as VALIDATED
from rebind import keep_bound

BUSY = "Another platform or kernel change is running. Try again in a minute."


class PolicyLockBusy(unittest.TestCase):
    def setUp(self):
        keep_bound(self, VALIDATED)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        VALIDATED.DATA_DIR = folder.name
        self.folder = folder.name
        self.enterContext(mock.patch.object(VALIDATED.POLICY_LOCK, "timeout", 0.3))

    def held_elsewhere(self, lock):
        """lock held by another thread until the returned event is set."""
        taken, release = threading.Event(), threading.Event()

        def hold():
            with lock:
                taken.set()
                release.wait(10)
        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        self.assertTrue(taken.wait(5))
        self.addCleanup(holder.join, 5)
        self.addCleanup(release.set)
        return release

    def attempt(self, lock):
        """Taking lock from this test's own thread: (finished, error)."""
        result = {}

        def take():
            try:
                with lock:
                    result["error"] = None
            except Exception as error:
                result["error"] = error
        taker = threading.Thread(target=take, daemon=True)
        taker.start()
        taker.join(timeout=3)
        return not taker.is_alive(), result.get("error")

    def test_a_request_on_the_same_replica_gives_up_and_says_why(self):
        self.held_elsewhere(VALIDATED.POLICY_LOCK)
        finished, error = self.attempt(VALIDATED.POLICY_LOCK)
        self.assertTrue(finished, "it no longer waits without limit")
        self.assertIsInstance(error, TimeoutError)
        self.assertEqual(BUSY, str(error))

    def test_a_request_on_another_replica_names_the_change_in_the_way(self):
        # Another replica: another lock object on the same file.
        other = SHARED.SharedLock("platform-update-policy", strict=True, directory=lambda: self.folder)
        self.held_elsewhere(other)
        finished, error = self.attempt(VALIDATED.POLICY_LOCK)
        self.assertTrue(finished)
        self.assertEqual(BUSY, str(error))
        self.assertNotIn("job store", str(error))

    def test_it_is_taken_once_the_other_change_ends(self):
        release = self.held_elsewhere(VALIDATED.POLICY_LOCK)
        threading.Timer(0.1, release.set).start()
        finished, error = self.attempt(VALIDATED.POLICY_LOCK)
        self.assertEqual((True, None), (finished, error))

    def test_a_kernel_hold_round_meeting_it_waits_for_the_next_round_without_counting_a_failure(self):
        import homestead_kernel_hold as KERNEL
        self.held_elsewhere(VALIDATED.POLICY_LOCK)
        facts = {"package_manager": "apt"}
        with mock.patch.object(KERNEL, "_ready_nodes", return_value={"node-a", "node-b"}), \
                mock.patch.object(KERNEL, "_reconcile") as reconcile:
            self.assertEqual({}, KERNEL.tick({"node-a": facts, "node-b": facts}, now=1000))
        reconcile.assert_not_called()
        self.assertEqual({}, KERNEL._FAILED, "no host is made to wait for it")

    def test_automatic_work_keeps_waiting_on_the_same_replica(self):
        # An OS update step, a platform move's own step and the list's download are
        # retried by Homestead itself: no "Try again in a minute" for nobody to read.
        release = self.held_elsewhere(VALIDATED.POLICY_LOCK)
        threading.Timer(0.8, release.set).start()
        finished, error = self.attempt(VALIDATED.POLICY_LOCK.waiting())
        self.assertEqual((True, None), (finished, error), "it waited past the request bound")

    def test_automatic_work_meeting_another_replica_says_no_instruction(self):
        other = SHARED.SharedLock("platform-update-policy", strict=True, directory=lambda: self.folder)
        self.held_elsewhere(other)
        finished, error = self.attempt(VALIDATED.POLICY_LOCK.waiting())
        self.assertTrue(finished)
        self.assertIsInstance(error, TimeoutError)
        self.assertEqual("Another platform or kernel change is running", str(error))

    def test_a_request_after_automatic_work_is_bounded_again(self):
        with VALIDATED.POLICY_LOCK.waiting():
            pass
        self.held_elsewhere(VALIDATED.POLICY_LOCK)
        finished, error = self.attempt(VALIDATED.POLICY_LOCK)
        self.assertTrue(finished)
        self.assertEqual(BUSY, str(error))

    def released_after(self, seconds=0.8):
        release = self.held_elsewhere(VALIDATED.POLICY_LOCK)
        threading.Timer(seconds, release.set).start()

    def test_a_platform_moves_own_step_waits(self):
        import homestead_combination_move as MOVE
        self.released_after()
        item = {"status": "running", "progress": 40, "message": "Paused.",
                "ref": {"stage": "paused", "deadline": 4_000_000_000, "plan": {"expires": 4_000_000_000}}}
        finished, error = self.attempt_call(lambda: MOVE.resolve(item))
        self.assertEqual((True, None), (finished, error))

    def test_the_lists_download_waits(self):
        import test_validated_versions as LISTS
        self.enterContext(mock.patch.object(VALIDATED, "PUBLIC_KEY", LISTS.PUBLIC))
        VALIDATED.fetch = lambda url, **options: json.dumps(LISTS.signed(LISTS.newer("2100-01-01T00:00:00Z")))
        self.released_after()
        answer = {}
        finished, error = self.attempt_call(lambda: answer.setdefault("note", VALIDATED.tick(now=LISTS.T)))
        self.assertEqual((True, None), (finished, error))
        self.assertIn("downloaded", answer["note"])
        self.assertNotIn("could not", answer["note"], "not a fetch error")

    def test_an_os_update_runs_install_waits_and_a_persons_install_is_bounded(self):
        import homestead_host_os as HOST_OS
        self.enterContext(mock.patch.object(HOST_OS, "_launch_upgrade", return_value="apt"))
        self.released_after()
        finished, error = self.attempt_call(lambda: HOST_OS.upgrade_begin("node-a", {"x": 1}, {"retried": True}))
        self.assertEqual((True, None), (finished, error), "the run's own step waited")
        self.held_elsewhere(VALIDATED.POLICY_LOCK)
        finished, error = self.attempt_call(lambda: HOST_OS.upgrade_begin("node-a", {"x": 1}, {}))
        self.assertTrue(finished)
        self.assertEqual(BUSY, str(error), "a person's Install is told")

    def test_a_moves_kernel_install_waits(self):
        import homestead_host_os as HOST_OS
        import homestead_move_kernel as MOVE
        offer = {"kernel": "7.0.0-48-generic", "version": "7.0.0-48.48"}
        self.enterContext(mock.patch.object(MOVE, "authorize", return_value=offer))
        self.enterContext(mock.patch.object(HOST_OS.KERNEL_HOLD, "install_command", return_value="install"))
        self.enterContext(mock.patch.object(HOST_OS, "_launch_command", return_value="run"))
        self.released_after()
        rollout = {"kernel_policy": "validated", "node": {"name": "node-a"}}
        finished, error = self.attempt_call(lambda: HOST_OS.stage_move_kernel("node-a", {}, rollout))
        self.assertEqual((True, None), (finished, error), "the move's own install waited past the request bound")
        self.assertEqual(offer, rollout["node"]["staged_kernel"])

    def test_the_updates_page_read_answers_while_a_platform_change_holds_the_lock(self):
        # Both files are replaced atomically, so the page reads them without the lock.
        VALIDATED.save_settings({"policy": "latest"})
        self.held_elsewhere(VALIDATED.POLICY_LOCK)
        answer = {}
        finished, error = self.attempt_call(lambda: answer.update(VALIDATED.preferences()))
        self.assertEqual((True, None), (finished, error), "it neither waits nor fails")
        self.assertEqual("latest", answer["strategy"])

    def test_a_platform_upgrade_jobs_own_status_check_waits(self):
        # The job's own resolver, not a person's request: no "Try again in a minute" on a job.
        import contextlib
        import homestead_components as COMPONENTS
        item = {"id": "job-1", "status": "running", "progress": 10, "message": "Upgrading"}
        self.enterContext(mock.patch.object(COMPONENTS.OPS, "dispatch_guard", contextlib.nullcontext))
        self.enterContext(mock.patch.object(COMPONENTS.OPS, "stored", return_value=[dict(item)]))
        self.enterContext(mock.patch.object(COMPONENTS, "status", return_value=("running", 20, "Still upgrading")))
        self.released_after()
        answer = {}
        finished, error = self.attempt_call(lambda: answer.setdefault("status", COMPONENTS._job_status(item)))
        self.assertEqual((True, None), (finished, error), "the job's own check waited past the request bound")
        self.assertEqual(("running", 20, "Still upgrading"), answer["status"])

    def attempt_call(self, call):
        result = {}

        def run():
            try:
                call()
                result["error"] = None
            except Exception as error:
                result["error"] = error
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(timeout=3)
        return not worker.is_alive(), result.get("error")

    def test_other_strict_locks_keep_their_wait_on_the_same_replica(self):
        lock = SHARED.SharedLock("another-store", strict=True, directory=lambda: self.folder, timeout=0.1)
        release = self.held_elsewhere(lock)
        threading.Timer(0.5, release.set).start()
        finished, error = self.attempt(lock)
        self.assertEqual((True, None), (finished, error), "it waited past its timeout, as before")


if __name__ == "__main__":
    unittest.main()
