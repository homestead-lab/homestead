"""A shared store that cannot lock its file says so (#1734).

A non-strict SharedLock whose lock file could not be locked (an NFS lock
manager away, a share restarting) used to carry on with only the thread
lock and no word, so two copies of Homestead could each undo the other's
change. The write still goes ahead (a one-copy install sees no difference),
but the log says it once per store and an alert stands until it locks again."""
import errno
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_shared as SHARED


class SharedLockFailureTests(unittest.TestCase):
    def setUp(self):
        self.dir = self.enterContext(tempfile.TemporaryDirectory())
        SHARED._UNLOCKED.clear()
        self.addCleanup(SHARED._UNLOCKED.clear)
        self.said = self.enterContext(mock.patch("builtins.print"))

    def lock(self, name="alerts"):
        return SHARED.SharedLock(name, directory=lambda: self.dir)

    def no_locking(self):
        failure = OSError(errno.ENOLCK, "No locks available")
        return mock.patch.object(SHARED.fcntl, "flock", side_effect=failure)

    def test_a_store_that_cannot_lock_still_saves_and_raises_an_alert(self):
        path = os.path.join(self.dir, "alerts.json")
        with self.no_locking():
            SHARED.update_file(path, lambda value: value.update(acknowledged=True), self.lock(), {})
        self.assertEqual({"acknowledged": True}, SHARED.read_json(path, {}))
        facts = SHARED.alert_facts()
        self.assertEqual(["shared-locks"], [fact["key"] for fact in facts])
        self.assertIn("alerts", facts[0]["body"])
        self.assertIn("No locks available", facts[0]["body"])

    def test_it_is_logged_once_per_store(self):
        with self.no_locking():
            for _ in range(3):
                with self.lock():
                    pass
            with self.lock("push"):
                pass
        lines = [call.args[0] for call in self.said.call_args_list]
        self.assertEqual(1, sum("alerts store could not lock" in line for line in lines))
        self.assertEqual(1, sum("push store could not lock" in line for line in lines))

    def test_the_alert_ends_once_the_store_locks_again(self):
        with self.no_locking():
            with self.lock():
                pass
        with self.lock():
            pass
        self.assertEqual([], SHARED.alert_facts())

    def test_the_alert_ends_an_hour_after_the_last_failure(self):
        with self.no_locking():
            with self.lock():
                pass
        later = SHARED.time.time() + SHARED.UNLOCKED_FOR + 1
        self.assertEqual([], SHARED.alert_facts(now=later))

    def test_no_data_directory_at_all_stays_silent(self):
        """A test tree or the demo has no data volume: nothing to hold off."""
        missing = os.path.join(self.dir, "absent")
        with self.no_locking():
            with SHARED.SharedLock("alerts", directory=lambda: missing):
                pass
        self.assertEqual([], SHARED.alert_facts())

    def test_a_strict_lock_still_refuses_rather_than_carry_on(self):
        with self.no_locking():
            with self.assertRaises(OSError):
                with SHARED.SharedLock("operations", strict=True, directory=lambda: self.dir):
                    pass


if __name__ == "__main__":
    unittest.main()
