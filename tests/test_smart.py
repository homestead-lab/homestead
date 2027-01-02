import hashlib
import hmac
import json
import sys
import time
import re
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import homestead_smart as smart
import server
sys.path.insert(0, str(ROOT / "tests"))
from rebind import keep_bound


class _Response:
    def __init__(self, value):
        self.value = json.dumps(value).encode()
    def __enter__(self):
        return self
    def __exit__(self, *_):
        return False
    def read(self):
        return self.value


class SmartTests(unittest.TestCase):
    def setUp(self):
        def get(_path):
            return {"items": [{
                "spec": {"nodeName": "node-1"},
                "status": {"phase": "Running", "podIP": "10.42.0.9",
                           "containerStatuses": [{"name": "smart", "ready": True}]},
            }]}
        keep_bound(self, smart, smart.NAMES)
        smart.bind(get, "lab", lambda: b"test-signing-key")

    def test_mutating_helper_request_is_timestamped_and_signed(self):
        captured = {}
        def open_request(request, timeout=0):
            captured.update(headers=dict(request.header_items()), body=request.data, timeout=timeout)
            return _Response({"ok": True})
        with mock.patch.object(smart.urllib.request, "urlopen", open_request):
            smart._request("node-1", body={"node": "node-1", "disk": "sda", "test": "short"})
        stamp, once = captured["headers"]["X-homestead-time"], captured["headers"]["X-homestead-once"]
        expected = hmac.new(b"test-signing-key", b"homestead.smart.v2\0" + f"{stamp}\0node-1\0{once}\0".encode()
                            + captured["body"], hashlib.sha256).hexdigest()
        self.assertEqual(expected, captured["headers"]["X-homestead-signature"])
        self.assertLess(abs(time.time() - int(stamp)), 3)

    def test_start_revalidates_support_and_returns_durable_operation_reference(self):
        report = {"name": "sda", "available": True, "supported_tests": ["short"],
                  "test": {"active": False}}
        with mock.patch.object(smart, "disk", return_value=report), \
             mock.patch.object(smart, "_request", return_value={
                 "expected_seconds": 120, "baseline": "old", "started_epoch": 100,
                 "message": "test started"}):
            result = smart.start_test("node-1", "sda", "short")
        self.assertEqual(120, result["expected_seconds"])
        self.assertEqual("old", result["baseline"])
        with mock.patch.object(smart, "disk", return_value=report):
            with self.assertRaisesRegex(ValueError, "does not advertise"):
                smart.start_test("node-1", "sda", "long")

    def test_progress_uses_drive_remaining_percentage_and_new_log_result(self):
        active = {"test": {"active": True, "remaining_percent": 60,
                            "status": "Self-test in progress"}, "self_tests": []}
        with mock.patch.object(smart, "disk", return_value=active):
            state = smart.progress({"node": "node-1", "disk": "sda", "test": "short",
                                    "started_epoch": int(time.time()) - 30,
                                    "expected_seconds": 120, "baseline": "old"})
        self.assertEqual(("running", 40, "Self-test in progress"), state)
        complete = {"test": {"active": False}, "self_tests": [{
            "signature": "new", "status": "Completed without error"}]}
        with mock.patch.object(smart, "disk", return_value=complete):
            state = smart.progress({"node": "node-1", "disk": "sda", "test": "short",
                                    "started_epoch": int(time.time()) - 90,
                                    "expected_seconds": 120, "baseline": "old"})
        self.assertEqual("succeeded", state[0])
        failed = {"test": {"active": False}, "self_tests": [{
            "signature": "new", "status": "Completed: read failure"}]}
        with mock.patch.object(smart, "disk", return_value=failed):
            self.assertEqual("failed", smart.progress({
                "node": "node-1", "disk": "sda", "test": "short",
                "started_epoch": int(time.time()) - 90,
                "expected_seconds": 120, "baseline": "old"})[0])

    def test_drive_findings_use_configured_thresholds(self):
        report = {"available": True, "health": "passed", "temperature_c": 58,
                  "reallocated": 2, "pending": 0, "uncorrectable": 0}
        issues = server.NODES.smart_disk_issues(report, {
            "temperature": {"warning": 55, "critical": 65},
            "reallocated_warning": 1, "pending_replace": 2,
            "uncorrectable_critical": 1})
        self.assertEqual(2, len(issues))
        self.assertTrue(all(row["severity"] == "degraded" for row in issues))
        critical = server.NODES.smart_disk_issues({**report, "health": "failed", "pending": 1}, {
            "temperature": {"warning": 55, "critical": 65},
            "reallocated_warning": 5, "pending_replace": 2,
            "uncorrectable_critical": 1})
        self.assertTrue(any(row["severity"] == "critical" for row in critical))

    def test_nodeprobe_keeps_privileged_smart_access_isolated(self):
        manifest = (ROOT / "deploy" / "nodeprobe.yaml").read_text(encoding="utf-8")
        self.assertIn("- name: smart", manifest)
        self.assertIn("privileged: true", manifest)
        probe_section = manifest.split("- name: probe", 1)[1].split("- name: smart", 1)[0]
        self.assertNotIn("privileged: true", probe_section)
        self.assertIn("X-Homestead-Signature", manifest)
        self.assertIn("secretName: homestead-smart-key", manifest)
        self.assertIn('["-d", device_type(name), "-a", "-j", path]', manifest)
        self.assertIn('["-d", device_type(name), "-t", test, "-j", path]', manifest)
        # Up to the next script in the ConfigMap, whichever it is.
        script = re.split(r"\n  [\w.]+: \|\n", manifest.split("  smart.py: |\n", 1)[1], 1)[0].split("\n---", 1)[0]
        source = "\n".join(line[4:] if line.startswith("    ") else line
                           for line in script.splitlines())
        compile(source, "smart.py", "exec")


class DiskHealthVerdictTests(unittest.TestCase):
    """One word for a drive, drawn from the counters rather than its own bit."""

    CFG = {"temperature": {"warning": 55, "critical": 65}, "reallocated_warning": 1,
           "pending_replace": 2, "uncorrectable_critical": 1, "notify_failures": True}

    def verdict(self, **report):
        base = {"available": True, "health": "passed", "temperature_c": 36,
                "reallocated": 0, "pending": 0, "uncorrectable": 0, "media_errors": 0}
        return server.NODES.smart_disk_health({**base, **report}, self.CFG)

    def test_a_clean_drive_is_healthy(self):
        result = self.verdict()

        self.assertEqual("healthy", result["state"])
        self.assertEqual([], result["issues"])
        self.assertIn("no reported defects", result["summary"])

    def test_a_drive_that_passes_its_own_check_can_still_need_attention(self):
        """The whole point: a disk reallocating sectors reports PASSED for
        years. The counter is the warning, not the overall-health bit."""
        result = self.verdict(reallocated=24)

        self.assertEqual("attention", result["state"])
        self.assertEqual("24 reallocated sectors", result["summary"])

    def test_pending_sectors_at_the_policy_figure_are_critical_however_the_drive_feels(self):
        result = self.verdict(pending=2)

        self.assertEqual("critical", result["state"])

    def test_one_pending_sector_is_watched_not_replaced(self):
        """A pending sector often clears or is remapped when written again:
        one is a drive to watch, and only more of them is one to replace."""
        result = self.verdict(pending=1)

        self.assertEqual("attention", result["state"])
        self.assertEqual([("degraded", "1 pending sector")], [(i["severity"], i["reason"]) for i in result["issues"]])

    def test_a_policy_of_one_makes_a_single_pending_sector_critical(self):
        cfg = {**self.CFG, "pending_replace": 1}
        base = {"available": True, "health": "passed", "temperature_c": 36,
                "reallocated": 0, "pending": 1, "uncorrectable": 0, "media_errors": 0}
        self.assertEqual("critical", server.NODES.smart_disk_health(base, cfg)["state"])

    def test_a_failed_newest_self_test_makes_the_drive_critical(self):
        result = self.verdict(pending=1, self_tests=[
            {"type": "Extended offline", "status": "Completed: read failure", "lifetime_hours": 51000},
            {"type": "Short offline", "status": "Completed without error", "lifetime_hours": 50000}])

        self.assertEqual("critical", result["state"])
        self.assertIn("The last self-test failed (Completed: read failure)", result["summary"])

    def test_an_old_failure_or_a_test_the_host_stopped_is_not_a_failed_self_test(self):
        older = self.verdict(self_tests=[
            {"type": "Short offline", "status": "Completed without error"},
            {"type": "Extended offline", "status": "Completed: read failure"}])
        stopped = self.verdict(self_tests=[{"type": "Extended offline", "status": "Aborted by host"}])

        self.assertEqual(("healthy", "healthy"), (older["state"], stopped["state"]))

    def test_the_failing_overall_health_bit_is_still_believed(self):
        self.assertEqual("critical", self.verdict(health="failed")["state"])

    def test_a_hot_drive_is_judged_against_the_configured_threshold(self):
        self.assertEqual("attention", self.verdict(temperature_c=56)["state"])
        self.assertEqual("critical", self.verdict(temperature_c=70)["state"])

    def test_every_finding_is_named_not_just_the_worst(self):
        result = self.verdict(reallocated=3, pending=1)

        self.assertEqual(2, len(result["issues"]))
        self.assertIn("3 reallocated sectors", result["summary"])
        self.assertIn("1 pending sector", result["summary"])

    def test_life_remaining_is_reported_with_what_measured_it(self):
        result = self.verdict(wear={"life_pct": 94, "basis": "NVMe endurance used",
                                    "spare_pct": 100, "spare_floor_pct": 10})

        self.assertEqual(94, result["life_pct"])
        self.assertEqual("NVMe endurance used", result["life_basis"])
        self.assertEqual("healthy", result["state"])

    def test_a_worn_drive_needs_attention_before_it_fails(self):
        result = self.verdict(wear={"life_pct": 18, "basis": "SSD life left"})

        self.assertEqual("attention", result["state"])
        self.assertIn("18% of rated life remains", result["summary"])

    def test_a_drive_at_the_end_of_its_endurance_is_critical(self):
        result = self.verdict(wear={"life_pct": 4, "basis": "NVMe endurance used"})

        self.assertEqual("critical", result["state"])
        self.assertIn("Only 4% of rated life remains", result["summary"])

    def test_spare_blocks_at_the_drives_own_floor_are_critical(self):
        result = self.verdict(wear={"life_pct": 80, "basis": "NVMe endurance used",
                                    "spare_pct": 9, "spare_floor_pct": 10})

        self.assertEqual("critical", result["state"])
        self.assertIn("spare blocks are down to 9%", result["summary"])

    def test_a_drive_that_reports_no_wear_figure_says_nothing_rather_than_zero(self):
        result = self.verdict()

        self.assertIsNone(result["life_pct"], "no figure is not the same as none left")
        self.assertEqual("healthy", result["state"])

    def test_an_old_probe_is_told_apart_from_a_silent_drive(self):
        """A probe that never reported wear is a probe to update, not a drive
        with nothing to say - and the two looked identical."""
        old_probe = server.NODES.smart_disk_health(
            {"available": True, "health": "passed", "temperature_c": 40}, self.CFG)
        current = self.verdict(wear={"life_pct": None, "basis": ""})

        self.assertTrue(old_probe["stale_probe"])
        self.assertFalse(current["stale_probe"])
        self.assertIsNone(old_probe["life_pct"])

    def test_a_drive_without_smart_says_so_rather_than_healthy(self):
        result = server.NODES.smart_disk_health(
            {"available": False, "unavailable_reason": "USB bridge hides SMART"}, self.CFG)

        self.assertEqual("unavailable", result["state"])
        self.assertEqual("USB bridge hides SMART", result["summary"])

    def test_no_report_at_all_is_not_a_pass(self):
        self.assertEqual("unavailable", server.NODES.smart_disk_health(None, self.CFG)["state"])

class DriveWordsTests(unittest.TestCase):
    """The alert names a drive in the words its page uses."""

    def test_the_alert_title_says_watch_replace_or_too_hot(self):
        import homestead_alerts as ALERTS
        verdict = ALERTS.drive_verdict
        self.assertEqual("needs watching", verdict([{"severity": "degraded", "metric": "pending"}]))
        self.assertEqual("needs replacing", verdict([{"severity": "critical", "metric": "pending"},
                                                     {"severity": "degraded", "metric": "temperature"}]))
        self.assertEqual("is too hot", verdict([{"severity": "critical", "metric": "temperature"}]))
        self.assertEqual("needs replacing", verdict([{"severity": "critical", "metric": "temperature"},
                                                     {"severity": "critical", "metric": "self_test"}]))


if __name__ == "__main__":
    unittest.main()
