"""A list Homestead could not read is not an empty one (#1734).

The shared label lookup used to answer [] whenever Kubernetes failed, so the
Image cache page said no pulls or scans were running, the leader's tick took
"no scans running" as a reason to start more, and SMART said its helper was
not running on a host when Homestead only failed to list its helpers."""
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_imports as imports
import homestead_image_cache as IMAGES
import homestead_names as names
import homestead_pullwatch as PULLWATCH
import homestead_smart as smart
sys.path.insert(0, str(Path(__file__).resolve().parent))
from rebind import keep_bound


def refuse(_path):
    raise urllib.error.HTTPError("/api", 503, "Service Unavailable", {}, None)


class LabelLookupTests(unittest.TestCase):
    def setUp(self):
        keep_bound(self, names)

    def test_a_failed_list_raises(self):
        names.bind(refuse)
        with self.assertRaises(urllib.error.HTTPError):
            names.find("/apis/batch/v1/namespaces/lab/jobs", "task", "import")

    def test_a_list_cut_short_raises(self):
        names.bind(lambda path: {"items": [{"metadata": {"name": "a"}}], "metadata": {"continue": "token"}})
        with self.assertRaises(ValueError):
            names.find("/apis/batch/v1/namespaces/lab/jobs", "task")

    def test_an_answer_without_items_raises(self):
        names.bind(lambda path: {"kind": "Status"})
        with self.assertRaises(ValueError):
            names.find("/apis/batch/v1/namespaces/lab/jobs", "task")

    def test_an_empty_list_is_still_nothing_found(self):
        names.bind(lambda path: {"items": []})
        self.assertEqual([], names.find("/apis/batch/v1/namespaces/lab/jobs", "task"))

    def test_the_node_probe_pods_that_could_not_be_listed_raise(self):
        names.bind(refuse)
        with self.assertRaises(urllib.error.HTTPError):
            names.nodeprobe_pods("lab")


class ImageCachePageTests(unittest.TestCase):
    def setUp(self):
        keep_bound(self, imports, imports.NAMES)
        imports.kget = refuse
        imports.NAMES.bind(refuse)

    def test_running_pulls_that_could_not_be_read_are_an_error_not_none(self):
        with self.assertRaises(urllib.error.HTTPError):
            IMAGES.prepull_status(sweep=False)

    def test_running_scans_that_could_not_be_read_are_an_error_not_none(self):
        with self.assertRaises(urllib.error.HTTPError):
            IMAGES._collect_scans()

    def test_the_leaders_tick_starts_no_scan_when_it_could_not_read_the_running_ones(self):
        started = []
        real = IMAGES._rescan_if_stale
        IMAGES._rescan_if_stale = lambda nodes: started.append(nodes)
        self.addCleanup(setattr, IMAGES, "_rescan_if_stale", real)
        hosts_only = lambda path: {"items": [{"metadata": {"name": "node-a"}}]} if path == "/api/v1/nodes" else refuse(path)
        imports.kget = hosts_only
        imports.NAMES.bind(hosts_only)
        swept = []
        real_sweep = imports.sweep_source_secrets
        imports.sweep_source_secrets = lambda *a, **k: swept.append(1)
        self.addCleanup(setattr, imports, "sweep_source_secrets", real_sweep)
        import homestead_image_cleanup as CLEANUP
        self.enterContext(mock.patch.object(CLEANUP, "auto_tick", lambda: None))   # its own hourly round
        IMAGES.tick()
        self.assertEqual([], started)
        self.assertEqual([1], swept, "the rest of the tick still runs")

    def test_a_jobs_list_that_could_not_be_read_skips_only_its_part_of_the_tick(self):
        swept = []
        real = imports.sweep_source_secrets
        imports.sweep_source_secrets = lambda *a, **k: swept.append(1)
        self.addCleanup(setattr, imports, "sweep_source_secrets", real)
        import homestead_image_cleanup as CLEANUP
        self.enterContext(mock.patch.object(CLEANUP, "auto_tick", lambda: None))   # its own hourly round
        jobs_refused = lambda path: refuse(path) if path.startswith("/apis/batch/v1/jobs") else {"items": []}
        imports.kget = jobs_refused
        imports.NAMES.bind(jobs_refused)
        IMAGES.tick()
        self.assertEqual([1], swept, "the passwords no source names are still removed")


class PullWatchSweepTests(unittest.TestCase):
    def setUp(self):
        keep_bound(self, PULLWATCH, names)

    def test_a_sweep_that_cannot_list_its_watchers_removes_nothing_and_does_not_fail(self):
        sent = []
        names.bind(refuse)
        PULLWATCH.ksend = lambda *args, **kwargs: sent.append(args)
        PULLWATCH.sweep(now=10**9)
        self.assertEqual([], sent)


class SmartHelperTests(unittest.TestCase):
    def setUp(self):
        keep_bound(self, smart, names)

    def test_smart_says_it_could_not_read_its_helpers_rather_than_that_none_runs(self):
        names.bind(refuse)
        with self.assertRaises(ValueError) as caught:
            smart._probe("node-a")
        self.assertIn("could not read", str(caught.exception))
        self.assertNotIn("not running", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
