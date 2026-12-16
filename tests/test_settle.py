"""Start-up checks are tried again until the API answers (#1733)."""
import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_cluster_server as CLUSTER_SERVER
import homestead_probe as PROBE
import homestead_self as SELF
import homestead_self_data_server as SELF_DATA_SERVER
import homestead_settle as SETTLE
from test_self import RBAC, SelfTest, installed


class Settle(unittest.TestCase):
    def setUp(self):
        self.log = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.waits = []

    def test_a_check_is_tried_again_with_growing_waits_until_it_answers(self):
        answers = iter([RuntimeError("the API timed out"), False, False, False, False, False, True])

        def check():
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer
        SETTLE.settle("node probe", check, sleep=self.waits.append)
        self.assertEqual([30, 60, 120, 240, 480, 600], self.waits)
        self.assertEqual("node probe: not checked (the API timed out); trying again, first in 30 s\n",
                         self.log.getvalue(), "the first miss is logged, the rest are quiet")

    def test_a_check_that_answers_at_once_never_waits(self):
        SETTLE.settle("permissions", lambda: True, sleep=self.waits.append)
        self.assertEqual(([], ""), (self.waits, self.log.getvalue()))


def counted(waits, most=10):
    """A sleep that records its waits, and stops a check that never settles."""
    def sleep(seconds):
        waits.append(seconds)
        if len(waits) > most:
            raise AssertionError(f"still trying after {most} waits")
    return sleep


class PermissionsAfterAnApiError(SelfTest):
    def setUp(self):
        self.log = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def test_a_binding_the_api_could_not_read_is_unknown_not_a_command_to_run(self):
        kube = self.use(installed())
        kube.fail(f"{RBAC}/clusterrolebindings/homestead", 503, times=1)
        self.assertEqual("unknown", SELF.reconcile()["state"])
        self.assertEqual("current", SELF.reconcile()["state"], "the next try reads it")

    def test_a_role_the_api_could_not_read_is_unknown(self):
        kube = self.use(installed())
        kube.fail(f"{RBAC}/clusterroles/homestead", 500, times=1, method="GET")
        self.assertEqual("unknown", SELF.reconcile()["state"])

    def test_a_refusal_still_shows_the_command(self):
        kube = self.use(installed())
        kube.fail(f"{RBAC}/clusterroles/homestead", 403, times=99, method="GET")
        self.assertEqual("manual", SELF.reconcile()["state"])

    def test_start_up_tries_the_permissions_again_until_the_api_answers(self):
        kube = self.use(installed(rules=SELF.desired_rules()[:-2]))
        kube.fail(f"{RBAC}/clusterrolebindings/homestead", 503, times=2)
        waits = []
        with mock.patch.object(SETTLE.time, "sleep", side_effect=counted(waits)), \
                mock.patch.object(SELF_DATA_SERVER, "self_data_activity", contextlib.nullcontext, create=True):
            SELF_DATA_SERVER._reconcile_permissions()
        self.assertEqual([30, 60], waits)
        self.assertEqual(SELF.desired_rules(), self.role(), "brought up to the release once the API answered")
        self.assertIn("permissions: updated", self.log.getvalue())


class ProbeAfterAnApiError(unittest.TestCase):
    def setUp(self):
        self.log = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(mock.patch.object(CLUSTER_SERVER, "self_data_activity", contextlib.nullcontext, create=True))
        self.enterContext(mock.patch.object(CLUSTER_SERVER.NODES, "start_probes"))
        self.enterContext(mock.patch.object(CLUSTER_SERVER.ALLOCATION_PROBE, "reconcile",
                                            return_value={"state": "current", "detail": ""}))
        self.waits = []
        self.enterContext(mock.patch.object(SETTLE.time, "sleep", side_effect=counted(self.waits)))
        self.enterContext(mock.patch.object(CLUSTER_SERVER, "HOMESTEAD_VERSION", "2.9.1", create=True))

    def reconcile(self, *results):
        """PROBE.reconcile answers results in turn; each is (state, UNREAD)."""
        answers = iter(results)

        def one(version):
            state, unread = next(answers)
            PROBE.UNREAD[0] = unread
            return {"state": state, "detail": f"probe {state}"}
        self.addCleanup(PROBE.UNREAD.__setitem__, 0, "")
        return mock.patch.object(PROBE, "reconcile", side_effect=one)

    def test_an_unread_probe_is_tried_again_until_it_is_updated(self):
        with self.reconcile(("unknown", "timed out"), ("error", ""), ("updated", "")), \
                mock.patch.object(PROBE, "shipped_scripts", return_value={"x.py": "x"}):
            CLUSTER_SERVER._upgrade_node_probe()
        self.assertEqual([30, 60], self.waits)
        self.assertIn("node probe: probe updated", self.log.getvalue())

    def test_a_refused_read_and_an_absent_probe_are_answers(self):
        for answer in (("unknown", "HTTP 403"), ("absent", "")):
            with self.subTest(answer=answer), self.reconcile(answer), \
                    mock.patch.object(PROBE, "shipped_scripts", return_value={"x.py": "x"}):
                CLUSTER_SERVER._upgrade_node_probe()
            self.assertEqual([], self.waits)


class OwnStrategyAfterAnApiError(unittest.TestCase):
    def test_the_strategy_is_read_again_after_an_api_error(self):
        import urllib.error
        reads = iter([urllib.error.URLError("refused"), {"spec": {"strategy": {"type": "Recreate"}}}])

        def kget(path):
            answer = next(reads)
            if isinstance(answer, Exception):
                raise answer
            return answer
        waits = []
        with contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(SELF_DATA_SERVER, "kget", side_effect=kget, create=True), \
                mock.patch.object(SELF_DATA_SERVER, "homestead_data_volume", return_value={"shareable": False}), \
                mock.patch.object(SELF_DATA_SERVER, "ksend", create=True) as send, \
                mock.patch.object(SETTLE.time, "sleep", side_effect=counted(waits)):
            SELF_DATA_SERVER.fit_own_strategy()
        self.assertEqual([30], waits)
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
