"""An alert source that raises on every look is no longer silent (#1732): its
alerts are held as before, its first failure is logged and then at most
hourly, and after ten minutes one alert names every source Homestead cannot
check, cleared when they can be checked again."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_alerts as ALERTS

T0 = 1_000_000.0


def broken():
    raise PermissionError("pods is forbidden")


class SourceFailureTests(unittest.TestCase):
    def setUp(self):
        ALERTS._source_failures.clear()
        self.addCleanup(ALERTS._source_failures.clear)

    def look(self, at, **sources):
        results, out = {}, io.StringIO()
        with contextlib.redirect_stdout(out):
            for name, fn in sources.items():
                ALERTS.read_source(results, name, fn, T0 + at)
            ALERTS.read_source(results, "alert-sources", lambda: ALERTS.source_facts(T0 + at), T0 + at)
        return results, out.getvalue()

    def test_a_failing_source_is_held_and_logged_once_then_hourly(self):
        results, log = self.look(0, jobs=broken, disks=lambda: [])
        self.assertIsNone(results["jobs"])
        self.assertEqual([], results["disks"])
        self.assertIn("could not check jobs (PermissionError: pods is forbidden)", log)
        _, log = self.look(60, jobs=broken)
        self.assertEqual("", log)
        _, log = self.look(ALERTS.SOURCE_LOG_EVERY, jobs=broken)
        self.assertIn("could not check jobs", log)

    def test_ten_minutes_of_failures_is_one_alert_naming_the_sources(self):
        results, _ = self.look(0, jobs=broken, disks=broken, ports=lambda: [])
        self.assertEqual([], results["alert-sources"])
        results, _ = self.look(ALERTS.SOURCE_QUIET, jobs=broken, disks=broken, ports=lambda: [])
        facts = results["alert-sources"]
        self.assertEqual(["alert-sources:unreadable"], [f["key"] for f in facts])
        self.assertEqual("degraded", facts[0]["severity"])
        self.assertIn("disks, jobs", facts[0]["body"])
        self.assertNotIn("ports", facts[0]["body"])

    def test_a_source_that_reads_again_is_logged_and_leaves_the_alert(self):
        self.look(0, jobs=broken)
        results, log = self.look(ALERTS.SOURCE_QUIET + 60, jobs=lambda: [])
        self.assertIn("jobs can be checked again", log)
        self.assertEqual([], results["alert-sources"])

    def test_a_copy_that_stops_being_leader_forgets_its_failure_times(self):
        self.look(0, jobs=broken)
        ALERTS.forget_sources()
        results, _ = self.look(ALERTS.SOURCE_QUIET, jobs=broken)
        self.assertEqual([], results["alert-sources"], "the 10 minutes start again from its first look as leader")

    def test_the_bell_raises_it_and_clears_it(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with mock.patch.object(ALERTS, "DATA_DIR", folder.name), contextlib.redirect_stdout(io.StringIO()):
            raised = []
            for at in range(0, ALERTS.SOURCE_QUIET + 2 * ALERTS.HOLD + 60, 60):
                results, _ = self.look(at, jobs=broken)
                raised += ALERTS.observe(results, now=T0 + at)
            self.assertEqual([("raised", "Homestead cannot check some alerts")],
                             [(e["phase"], e["title"]) for e in raised])
            cleared = []
            start = ALERTS.SOURCE_QUIET + 3 * ALERTS.HOLD
            for at in range(start, start + 3 * ALERTS.HOLD, 60):
                results, _ = self.look(at, jobs=lambda: [])
                cleared += ALERTS.observe(results, now=T0 + at)
            self.assertEqual(["resolved"], [e["phase"] for e in cleared])


if __name__ == "__main__":
    unittest.main()
