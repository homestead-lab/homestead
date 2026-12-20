"""Exercise the collector and dashboard endpoint, including slow-client isolation."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import server
from test_mqtt_history import overview


class StopLoop(BaseException):
    pass


def overview_only():
    """The page snapshot's cycle with only its overview part (#705), built by
    the module's get_overview so a test can stand in for it."""
    return [("ov", lambda got: server.OVERVIEW_ROUTES.get_overview())]


class DashboardHistoryApiTests(unittest.TestCase):
    def setUp(self):
        server.OVERVIEW_ROUTES.PAGES.reset()
        self.addCleanup(server.OVERVIEW_ROUTES.PAGES.reset)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.previous_dir = server.HISTORY.DATA_DIR
        server.HISTORY.bind(self.tmp.name)
        self.addCleanup(server.HISTORY.bind, self.previous_dir)

    def test_live_api_reads_persisted_metrics_without_holding_cache_lock_during_send(self):
        server.HISTORY.record_live(overview(12))
        handler = object.__new__(server.H)
        handler.path = "/api/history"
        handler._begin = lambda: None
        handler._fleet_target = lambda path: None
        handler._guard = lambda path: False
        sent = []
        def send(code, body):
            self.assertTrue(server._lock.acquire(blocking=False), "a slow client must not block collectors or cache reads")
            server._lock.release()
            sent.append((code, body))
        handler._send = send
        handler.do_GET()
        self.assertEqual(200, sent[0][0])
        self.assertEqual([12], sent[0][1]["cpu"])

    def test_sampler_persists_only_on_the_leader_and_keeps_vm_sampling(self):
        for leading in (False, True):
            with self.subTest(leading=leading), \
                    mock.patch.object(server.LEADER, "is_leader", return_value=leading), \
                    mock.patch.object(server.OVERVIEW_ROUTES, "get_overview", return_value=overview(17)), \
                    mock.patch.object(server.HISTORY, "record_live", wraps=server.HISTORY.record_live) as record, \
                    mock.patch.object(server.VMUSAGE, "sample_apart") as vm_sample, \
                    mock.patch.object(server, "beat"), \
                    mock.patch.object(server.OVERVIEW_ROUTES, "page_builders", overview_only), \
                    mock.patch.object(server.OVERVIEW_ROUTES, "page_inputs", dict), \
                    mock.patch.object(server.OVERVIEW_ROUTES.PAGES, "sleep", side_effect=StopLoop) as sleep:
                server.OVERVIEW_ROUTES.PAGES.reset()
                with self.assertRaises(StopLoop):
                    server.OVERVIEW_ROUTES._sampler()
                self.assertEqual(int(leading), record.call_count)
                vm_sample.assert_called_once()
                self.assertGreaterEqual(sleep.call_args.args[0], 1)
                self.assertLessEqual(sleep.call_args.args[0], 30)
        self.assertEqual([17], server.HISTORY.live_series()["cpu"])

    def test_only_the_leader_scans_the_cluster_and_beats_for_the_sampler(self):
        # #621: a standby replica ran the full overview scan every half minute
        # for nothing, and its leader-only beat wrote over the leader's shared
        # heartbeats. It still takes its own VM disk readings: they live in its
        # memory, and the pages it answers read them.
        for leading in (False, True):
            with self.subTest(leading=leading), \
                    mock.patch.object(server.LEADER, "is_leader", return_value=leading), \
                    mock.patch.object(server.OVERVIEW_ROUTES, "get_overview", return_value=overview(17)) as scan, \
                    mock.patch.object(server.HISTORY, "record_live"), \
                    mock.patch.object(server.VMUSAGE, "sample_apart") as vm_sample, \
                    mock.patch.object(server.OVERVIEW_ROUTES, "beat") as beat, \
                    mock.patch.object(server.OVERVIEW_ROUTES, "page_builders", overview_only), \
                    mock.patch.object(server.OVERVIEW_ROUTES, "page_inputs", dict), \
                    mock.patch.object(server.OVERVIEW_ROUTES.PAGES, "sleep", side_effect=StopLoop):
                server.OVERVIEW_ROUTES.PAGES.reset()
                with self.assertRaises(StopLoop):
                    server.OVERVIEW_ROUTES._sampler()
                self.assertEqual(int(leading), scan.call_count)
                self.assertEqual(int(leading), beat.call_count)
                vm_sample.assert_called_once()
