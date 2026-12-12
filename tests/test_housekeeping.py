import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_housekeeping as HK
sys.path.insert(0, str(Path(__file__).resolve().parent))
from rebind import keep_bound

NOW = 1_800_000_000

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster


def setUpModule():
    # A read on the way to what these tests check fails at once, as on CI (tests/fakes/kube.py no_cluster).
    unittest.enterModuleContext(no_cluster())


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.d = Path(self.dir.name)
        # A tidy also publishes its result. Never read or overwrite the real
        # leader's state, or inherit another test's result on writable systems.
        keep_bound(self, HK, HK.LEADER_STATE.SHARED)
        HK.LEADER_STATE.SHARED.bind(self.enterContext(tempfile.TemporaryDirectory()))
        HK.bind(self.dir.name)
        HK._last.update(at=0, result=None)
        self.addCleanup(HK._last.update, at=0, result=None)
        (self.d / "icons").mkdir()

    def tearDown(self):
        self.dir.cleanup()

    def put(self, name, text="x", age=0):
        path = self.d / name
        path.write_text(text)
        os.utime(path, (NOW - age, NOW - age))
        return path


class ReportTests(Base):
    def test_each_store_with_its_size_and_how_long_it_keeps(self):
        self.put("uptime.json", "u" * 3000)
        self.put("change-history.json", "c" * 1000)
        self.put("icons/a.png", "p" * 500)
        self.put("setup.json", "s" * 10)
        rep = HK.report()
        stores = {s["label"]: s for s in rep["stores"]}
        self.assertEqual(3000, stores["Monitoring history"]["size"])
        self.assertIn("30 days", stores["Monitoring history"]["kept"])
        self.assertEqual(1, stores["Logos"]["files"])
        self.assertEqual(10, stores["Settings and other state"]["size"], "anything unclaimed is still counted")
        self.assertEqual("Monitoring history", rep["stores"][0]["label"], "largest first")
        self.assertEqual(4510, rep["total"])


class ReportOnceTests(Base):
    """The page and the alerts loop ask every minute; walking the volume is a round trip per file."""

    def test_the_volume_is_walked_once_in_ten_minutes(self):
        self.put("uptime.json", "u" * 100)
        clock = [1000.0]
        with mock.patch.object(HK.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(HK, "_all_files", wraps=HK._all_files) as walk:
            first = HK.report()
            for _ in range(9):
                clock[0] += 60
                HK.report()
            self.assertEqual(1, walk.call_count, "ten reports in nine minutes")
            clock[0] += 61
            self.put("uptime.json", "u" * 400)
            later = HK.report()
        self.assertEqual(2, walk.call_count)
        self.assertEqual(100, {s["label"]: s for s in first["stores"]}["Monitoring history"]["size"])
        self.assertEqual(400, {s["label"]: s for s in later["stores"]}["Monitoring history"]["size"])

    def test_the_tidy_makes_the_next_report_fresh(self):
        self.put("uptime.json", "u" * 100)
        HK.report()
        self.put("setup.json", "s" * 10)
        HK.tidy_unused()
        self.assertEqual(10, {s["label"]: s for s in HK.report()["stores"]}["Settings and other state"]["size"])

    def test_the_volume_and_last_tidy_stay_current_between_walks(self):
        HK.report()
        with mock.patch.object(HK, "volume", return_value={"size": 1, "used": 1, "free": 0, "pct": 100.0}), \
                mock.patch.object(HK, "_last", {"at": 5, "result": "done"}):
            rep = HK.report()
        self.assertEqual((100.0, 5, "done"), (rep["volume"]["pct"], rep["last_at"], rep["last"]))

    def test_a_scan_that_began_before_a_tidy_is_not_kept(self):
        real = HK._all_files

        def walk_then_tidy():
            HK._scan_gen[0] += 1       # what tidy_unused does while this walk is running
            HK._scan_kept[0] = None
            return real()
        with mock.patch.object(HK, "_all_files", walk_then_tidy):
            HK.report()
        self.assertIsNone(HK._scan_kept[0])

    def test_the_leaders_newer_tidy_drops_the_kept_scan(self):
        with mock.patch.object(HK, "_all_files", wraps=HK._all_files) as walk:
            HK.report()
            HK.report()
            self.assertEqual(1, walk.call_count)
            with mock.patch.object(HK, "_last", {"at": round(time.time()) + 5, "result": "done"}):
                HK.report()
        self.assertEqual(2, walk.call_count)

    def test_the_answer_is_what_an_uncached_walk_gives(self):
        self.put("uptime.json", "u" * 3000)
        self.put("icons/a.png", "p" * 500)
        cached = HK.report()
        HK.report()
        HK._scan_kept[0] = None
        fresh = HK.report()
        self.assertEqual((cached["stores"], cached["total"]), (fresh["stores"], fresh["total"]))


class TidyTests(Base):
    def test_logs_keep_a_year_and_at_most_so_many_lines(self):
        old, recent = NOW - 400 * 86400, NOW - 10 * 86400
        self.put("image-update-history.jsonl", "".join(json.dumps({"at": iso(t), "n": i}) + "\n"
                                                        for i, t in enumerate([old, old, recent, recent])))
        self.put("console-audit.jsonl", "".join(json.dumps({"at": iso(recent), "n": i}) + "\n" for i in range(HK.LOG_LINES + 20)))
        result = HK.tidy([], NOW)
        updates = (self.d / "image-update-history.jsonl").read_text().splitlines()
        self.assertEqual([2, 3], [json.loads(l)["n"] for l in updates])
        audit = (self.d / "console-audit.jsonl").read_text().splitlines()
        self.assertEqual(HK.LOG_LINES, len(audit))
        self.assertEqual(20, json.loads(audit[0])["n"], "the newest are kept")
        self.assertGreater(result["freed"], 0)
        self.assertIn("trimmed image-update-history.jsonl", result["notes"])

    def test_logos_in_use_stay_and_unused_ones_go_after_a_month(self):
        self.put("icons/used.png", age=90 * 86400)
        self.put("icons/unused-old.png", age=40 * 86400)
        self.put("icons/unused-new.png", age=2 * 86400)
        HK.tidy(["/api/icons/used.png"], NOW)
        self.assertEqual({"used.png", "unused-new.png"}, {p.name for p in (self.d / "icons").iterdir()})

    def test_only_stale_leftovers_of_interrupted_writes_go(self):
        self.put("os-rollout.json.1.125057651448632.tmp", age=2 * 3600)
        self.put("alerts.json.7.99.tmp", age=60)                     # a write in progress
        self.put("icons/.icon-abc", age=2 * 3600)
        self.put("os-rollout.json", age=2 * 3600)
        self.put("notes.tmpl", age=2 * 3600)
        result = HK.tidy([], NOW)
        left = {p.name for p in self.d.iterdir()} | {p.name for p in (self.d / "icons").iterdir()}
        self.assertNotIn("os-rollout.json.1.125057651448632.tmp", left)
        self.assertNotIn(".icon-abc", left)
        self.assertIn("alerts.json.7.99.tmp", left)
        self.assertIn("os-rollout.json", left)
        self.assertIn("notes.tmpl", left)
        self.assertTrue(any("interrupted write" in n for n in result["notes"]))

    def test_under_pressure_logs_keep_half_and_unused_logos_go_at_once(self):
        self.put("icons/unused-new.png", age=86400)
        self.put("image-update-history.jsonl", "".join(json.dumps({"at": iso(NOW - d * 86400)}) + "\n" for d in (300, 100)))
        with mock.patch.object(HK, "volume", return_value={"size": 100, "used": 85, "free": 15, "pct": 85.0}):
            result = HK.tidy([], NOW)
        self.assertTrue(result["pressure"])
        self.assertEqual([], list((self.d / "icons").iterdir()))
        self.assertEqual(1, len((self.d / "image-update-history.jsonl").read_text().splitlines()), "300 days is past half a year")

    def test_nothing_to_do_writes_nothing(self):
        self.put("image-update-history.jsonl", json.dumps({"at": iso(NOW)}) + "\n")
        before = (self.d / "image-update-history.jsonl").stat().st_mtime
        result = HK.tidy([], NOW)
        self.assertEqual(([], 0), (result["notes"], result["freed"]))
        self.assertEqual(before, (self.d / "image-update-history.jsonl").stat().st_mtime)


class AlertTests(Base):
    def test_an_alert_names_the_biggest_stores(self):
        rep = {"volume": {"pct": 86.0}, "stores": [{"label": "Long-term stats", "size": 900 * 1024**2},
                                                    {"label": "Logos", "size": 50 * 1024**2}]}
        fact = HK.alert_facts(rep)[0]
        self.assertEqual(("degraded", "Homestead's data volume is 86% full"), (fact["severity"], fact["title"]))
        self.assertIn("Long-term stats (900 MiB)", fact["body"])
        self.assertEqual("critical", HK.alert_facts({"volume": {"pct": 96.0}, "stores": []})[0]["severity"])
        self.assertEqual([], HK.alert_facts({"volume": {"pct": 50.0}, "stores": []}))

    def test_a_volume_it_cannot_measure_keeps_the_alert_open(self):
        """statvfs failing (the volume fenced or stale during a data move) is not "has room again"."""
        import homestead_alerts as ALERTS
        with mock.patch.object(HK.os, "statvfs", side_effect=OSError(5, "Input/output error")):
            rep = {"volume": HK.volume(), "stores": []}
        self.assertIsNone(rep["volume"]["pct"])
        self.assertEqual([{"unknown_key": "housekeeping:volume"}], HK.alert_facts(rep))
        before = ALERTS.DATA_DIR
        self.addCleanup(ALERTS.bind, before)
        ALERTS.bind(tempfile.mkdtemp())
        full = {"housekeeping": HK.alert_facts({"volume": {"pct": 92.0}, "stores": []})}
        ALERTS.observe(full, now=1000)
        self.assertEqual(["raised"], [e["phase"] for e in ALERTS.observe(full, now=1100)])
        for later in (1200, 5000, 90000):
            self.assertEqual([], ALERTS.observe({"housekeeping": HK.alert_facts(rep)}, now=later), "nothing is pushed as cleared")
        self.assertIn("housekeeping:volume", ALERTS._load()["active"])


class ServerTests(Base):
    def test_unknown_references_keep_every_logo(self):
        import server
        self.put("icons/a.png", age=90 * 86400)
        with mock.patch.object(HK, "referenced_icons", return_value=None):
            HK.tidy_unused()
        self.assertTrue((self.d / "icons" / "a.png").exists(), "not knowing what is used, nothing is removed")


if __name__ == "__main__":
    unittest.main()
