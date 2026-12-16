"""The first host of an OS update as a canary (issue #1348, section 5.3)."""
import datetime
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_os_canary as CANARY
import homestead_os_rollout as ROLLOUT
from rebind import keep_bound

T = 1_800_000_000


def ready(name):
    return {"metadata": {"name": name}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}


def pod(name, ok=True, looping=False):
    return {"metadata": {"name": name},
            "status": {"conditions": [{"type": "Ready", "status": "True" if ok else "False"}],
                       "containerStatuses": [{"state": {"waiting": {"reason": "CrashLoopBackOff"}}}] if looping else []}}


def probe(uid, created, ok=False):
    item = pod("homestead-nodeprobe-" + uid, ok)
    item["metadata"].update(namespace="lab", uid=uid,
        creationTimestamp=datetime.datetime.fromtimestamp(created, datetime.timezone.utc).isoformat(),
        ownerReferences=[dict(kind="DaemonSet", name="homestead-nodeprobe", controller=True)])
    item["status"].update(phase="Running", containerStatuses=[dict(state={"running":{}}, restartCount=0)])
    return item


class Cluster:
    def __init__(self):
        self.nodes = {"a": ready("a"), "b": ready("b"), "c": ready("c")}
        self.pods = {"a": [pod("x")] * 5, "b": [pod("x")] * 2, "c": [pod("x")]}

    def get(self, path):
        if path.startswith("/api/v1/nodes/"):
            return self.nodes[path.rsplit("/", 1)[1]]
        return {"items": self.pods[path.rsplit("%3D", 1)[1]]}


class CanaryTests(unittest.TestCase):
    def setUp(self):
        keep_bound(self, CANARY)
        self.cluster = Cluster()
        self.alerts = []
        self.held = []
        CANARY.bind(self.cluster.get, lambda: self.alerts, lambda: self.held)

    def test_the_least_loaded_host_that_is_not_the_leader_s(self):
        self.assertEqual("b", CANARY.pick(["a", "b", "c"], "c"))
        self.assertEqual("c", CANARY.pick(["a", "b", "c"], "a"))
        self.assertIsNone(CANARY.pick(["a"], "b"), "one host: no canary")

    def test_the_checks(self):
        self.assertEqual("", CANARY.checks("b"))
        self.cluster.pods["b"] = [pod("virt-handler-x", ok=False)]
        self.assertEqual("KubeVirt's handler on b is not Ready", CANARY.checks("b"))
        self.cluster.pods["b"] = [pod("virt-handler-x"), pod("web-1", looping=True)]
        self.assertEqual("web-1 on b keeps crashing", CANARY.checks("b"))
        self.cluster.nodes["b"] = {"metadata": {"name": "b"}, "status": {"conditions": []}}
        self.assertEqual("b is not Ready", CANARY.checks("b"))

    def test_replacement_probe_waits_without_extending_monitoring_or_allowing_skip(self):
        obs = {"name":"b", "since":T, "wait":60}
        self.cluster.pods["b"] = [probe("old", T-200, True)]
        self.assertEqual("wait", CANARY.watch(obs, T+4)[0])
        self.cluster.pods["b"] = []
        self.assertEqual("wait", CANARY.watch(obs, T+49, skip_wait=True)[0])
        self.assertEqual("stop", CANARY.watch(dict(obs), T+49+CANARY.PROBE_STARTUP)[0])
        self.cluster.pods["b"] = [probe("new", T+50)]
        self.assertEqual("wait", CANARY.watch(obs, T+52, skip_wait=True)[0])
        verdict, message = CANARY.watch(obs, T+66)
        self.assertEqual("wait", verdict)
        self.assertIn("node probe", message)
        self.cluster.pods["b"] = [probe("new", T+50, True)]
        self.assertEqual("go", CANARY.watch(obs, T+83)[0])
        self.assertEqual(T, obs["since"])
        self.assertNotIn("probe_until", obs)
        self.cluster.pods["b"] = [probe("new", T+50)]
        self.assertEqual("stop", CANARY.watch(obs, T+84)[0], "an established probe lost readiness")

    def test_probe_startup_cannot_renew_or_hide_other_failures(self):
        obs = {"name":"b", "since":T, "wait":0}
        self.cluster.pods["b"] = [probe("new", T+10)]
        self.assertEqual("wait", CANARY.watch(obs,T+12)[0])
        self.cluster.pods["b"] = [probe("again", T+100)]
        self.assertEqual("stop", CANARY.watch(dict(obs),T+10+CANARY.PROBE_STARTUP)[0])
        self.cluster.pods["b"] = []
        self.assertEqual("stop", CANARY.watch(dict(obs),T+22)[0])
        self.cluster.pods["b"] = [probe("new", T+10), pod("web", looping=True)]
        self.assertIn("crashing", CANARY.watch(dict(obs), T+25)[1])
        self.cluster.pods["b"] = [probe("new", T+10)]
        self.alerts.append(dict(id=1, at=T+30, severity="critical", phase="raised", title="disk fault"))
        self.assertIn("disk fault", CANARY.watch(dict(obs), T+31)[1])
        self.alerts.clear()
        self.cluster.pods["b"][0]["status"]["containerStatuses"][0]["restartCount"] = 1
        self.assertEqual("stop", CANARY.watch(dict(obs),T+32)[0])

    def test_a_day_of_passing_checks_and_no_new_alert_lets_the_others_follow(self):
        soak = {"name": "b", "since": T}
        verdict, words = CANARY.watch(soak, now=T + 3600)
        self.assertEqual("wait", verdict)
        self.assertIn("follow in 23 h", words)
        self.assertEqual("go", CANARY.watch(soak, now=T + CANARY.SOAK)[0])
        soak = {"name": "b", "since": T}          # a new day, first read with these entries in the log
        self.alerts = [{"id": 1, "phase": "raised", "severity": "degraded", "at": T - 100, "title": "from before"},
                       {"id": 2, "phase": "raised", "severity": "info", "at": T + 10, "title": "info"},
                       {"id": 3, "phase": "resolved", "severity": "degraded", "at": T + 20, "title": "Cleared: from before"}]
        self.assertEqual("go", CANARY.watch(soak, now=T + CANARY.SOAK)[0], "info, or raised before the soak")
        self.alerts.append({"id": 4, "phase": "raised", "severity": "degraded", "at": T + 50, "title": "Volume web-data is degraded"})
        verdict, words = CANARY.watch(soak, now=T + 60)
        self.assertEqual(("stop", True), (verdict, "Volume web-data is degraded" in words))

    def test_at_the_end_of_the_day_a_held_condition_makes_the_others_wait(self):
        soak = {"name": "b", "since": T}
        self.held = [{"key": "address:192.0.2.50", "severity": "degraded", "announced": 0, "since": T + 100,
                      "title": "Service address 192.0.2.50 has no route"},
                     {"key": "x", "severity": "degraded", "announced": 0, "since": T - 100, "title": "from before"},
                     {"key": "y", "severity": "info", "announced": 0, "since": T + 100, "title": "info"}]
        verdict, words = CANARY.watch(soak, now=T + 3600)
        self.assertEqual(("wait", True), (verdict, "follow in" in words), "during the day: held is not news")
        verdict, words = CANARY.watch(soak, now=T + CANARY.SOAK)
        self.assertEqual(("wait", True), (verdict, "Service address 192.0.2.50 has no route" in words))
        verdict, words = CANARY.watch(soak, now=T + CANARY.SOAK + CANARY.SETTLE)
        self.assertEqual(("stop", True), (verdict, "neither cleared nor was raised" in words))
        self.held = self.held[1:]
        self.assertEqual("go", CANARY.watch(soak, now=T + CANARY.SOAK + 60)[0], "from before the day, or info")


class RolloutTests(unittest.TestCase):
    def rollout(self, **extra):
        return {"rollout": {"id": "os-1", "status": "running", "phase": "next", "index": 1, "nodes": ["b", "a"],
                            "canary": "b", "results": [{"node": "b", "ok": True, "note": "updated", "restarted": True}],
                            "node": {}, "stop": False, **extra}}

    def test_after_the_canary_the_run_soaks_then_goes_on(self):
        state = self.rollout()
        with mock.patch.object(ROLLOUT, "settings", lambda state=None: {**ROLLOUT.DEFAULTS, "manage": "homestead"}):
            self.assertTrue(ROLLOUT.step(state, now=T))
            self.assertEqual(("canary", {"name": "b", "since": T}), (state["rollout"]["phase"], state["rollout"]["soak"]))
            with mock.patch.object(CANARY, "watch", lambda soak, now: ("wait", "waiting")):
                ROLLOUT.step(state, now=T + 60)
            self.assertEqual("canary", state["rollout"]["phase"])
            with mock.patch.object(CANARY, "watch", lambda soak, now: ("go", "passed")):
                ROLLOUT.step(state, now=T + CANARY.SOAK)
            self.assertEqual(("next", True), (state["rollout"]["phase"], state["rollout"]["canary_passed"]))

    def test_a_failing_canary_stops_the_run_and_says_why(self):
        state = self.rollout()
        with mock.patch.object(ROLLOUT, "settings", lambda state=None: {**ROLLOUT.DEFAULTS, "manage": "homestead"}):
            ROLLOUT.step(state, now=T)
            with mock.patch.object(CANARY, "watch", lambda soak, now: ("stop", "the canary failed its checks: b is not Ready")):
                ROLLOUT.step(state, now=T + 60)
            self.assertTrue(state["rollout"]["stop"])
            ROLLOUT.step(state, now=T + 120)
        # A hold, not a host that broke (#1527): the other hosts were left as they are.
        self.assertEqual("stopped", state["rollout"]["status"])
        self.assertIn("b was updated first, and restarted, then its check stopped the update. The canary failed its checks: b is not Ready",
                      state["rollout"]["message"])

    def test_a_canary_whose_restart_was_not_done_stops_the_run_at_once(self):
        state = self.rollout(results=[{"node": "b", "ok": True, "restarted": False, "restart_needed": True,
                                       "note": "updates installed, but the restart was not done: a pod is stuck"}])
        with mock.patch.object(ROLLOUT, "settings", lambda state=None: {**ROLLOUT.DEFAULTS, "manage": "homestead"}):
            ROLLOUT.step(state, now=T)
            self.assertNotEqual("canary", state["rollout"]["phase"], "a day on what it ran before tests nothing")
            ROLLOUT.step(state, now=T + 60)
        rollout = state["rollout"]
        self.assertEqual("stopped", rollout["status"])
        self.assertIn("b was updated first but not restarted, so the update stopped there and the other hosts were left "
                      "as they are. They follow only once b has run its updates for a day", rollout["message"])
        self.assertIn("needing a restart: b (a pod is stuck)", rollout["message"], "and what holds it")
        self.assertNotIn("a", [r["node"] for r in rollout["results"]], "the other host was left as it is")
        with mock.patch.object(ROLLOUT, "_load", lambda: state), \
                mock.patch.object(ROLLOUT.OPS, "stored", lambda: [{"id": "op-1", "kind": "os-rollout", "ref": {"rollout": "os-1"}}]):
            facts = ROLLOUT.alert_facts()
        self.assertEqual(["An OS update stopped after its first host"], [f["title"] for f in facts])
        self.assertIn("b was updated but not restarted, so a was not updated. Continue the update", facts[0]["body"])

    def test_with_no_wait_a_stopped_run_never_speaks_of_a_day(self):
        # #1652, No wait (soak_s 0): a 0 must not read as a run saved before the wait (a day).
        state = self.rollout(soak_s=0, results=[{"node": "b", "ok": True, "restarted": False, "restart_needed": True,
                                                  "note": "updates installed, but the restart was not done: a pod is stuck"}])
        with mock.patch.object(ROLLOUT, "settings", lambda state=None: {**ROLLOUT.DEFAULTS, "manage": "homestead"}):
            ROLLOUT.step(state, now=T)
            ROLLOUT.step(state, now=T + 60)
        self.assertIn("They follow only once b has run its updates and passed its checks", state["rollout"]["message"])
        self.assertNotIn("a day", state["rollout"]["message"])
        failed = self.rollout(soak_s=0)
        with mock.patch.object(ROLLOUT, "settings", lambda state=None: {**ROLLOUT.DEFAULTS, "manage": "homestead"}):
            ROLLOUT.step(failed, now=T)
            with mock.patch.object(CANARY, "watch", lambda soak, now: ("stop", "the canary failed its checks: b is not Ready")):
                ROLLOUT.step(failed, now=T + 60)
            ROLLOUT.step(failed, now=T + 120)
        with mock.patch.object(ROLLOUT, "_load", lambda: failed), \
                mock.patch.object(ROLLOUT.OPS, "stored", lambda: [{"id": "op-1", "kind": "os-rollout", "ref": {"rollout": "os-1"}}]):
            facts = ROLLOUT.alert_facts()
        self.assertIn("b's check found a problem during its wait", facts[0]["body"])

    def test_a_run_that_does_not_restart_hosts_still_soaks_its_canary(self):
        state = self.rollout(restart="never", results=[{"node": "b", "ok": True, "restart_needed": True,
                                                        "note": "Updates installed. " + ROLLOUT.NEEDS_RESTART}])
        with mock.patch.object(ROLLOUT, "settings", lambda state=None: {**ROLLOUT.DEFAULTS, "manage": "homestead"}):
            ROLLOUT.step(state, now=T)
        self.assertEqual("canary", state["rollout"]["phase"])

    def unrestarted(self, **extra):
        """A run with restarts off whose first host installed updates that need a restart:
        the row the run's install step writes under Never."""
        return self.rollout(restart="never", results=[{"node": "b", "ok": True, "restarted": False, "restart_needed": True,
                                                       "installed": True, "note": "Updates installed. " + ROLLOUT.NEEDS_RESTART}],
                            **extra)

    def test_a_first_host_that_was_not_restarted_is_named_so_through_its_wait_and_in_the_job(self):
        # W2 item 2 (11-5), option C: the wait stays, and nothing reads as a tested restart.
        keep_bound(self, CANARY)
        cluster = Cluster()
        CANARY.bind(cluster.get, lambda: [], lambda: [])
        state = self.unrestarted()
        with mock.patch.object(ROLLOUT, "settings", lambda state=None: {**ROLLOUT.DEFAULTS, "manage": "homestead"}), \
                mock.patch.object(ROLLOUT, "_nodes", lambda: {}):
            ROLLOUT.step(state, now=T)
            rollout = state["rollout"]
            self.assertEqual("canary", rollout["phase"], "the wait itself is kept")
            self.assertIn("b is the canary (installed, not restarted): the other hosts follow", rollout["message"])
            ROLLOUT.step(state, now=T + 3600)
            self.assertEqual("canary", rollout["phase"])
            self.assertIn("Monitoring b (installed, not restarted). The other hosts follow in", rollout["message"])
            ROLLOUT.step(state, now=T + CANARY.SOAK)
            self.assertTrue(rollout["canary_passed"], "a day of passing checks still lets the others follow")
            self.assertIn("b passed a day as the canary (installed, not restarted)", rollout["message"])
            for minute in range(1, 4):
                ROLLOUT.step(state, now=T + CANARY.SOAK + 60 * minute)
        self.assertEqual("done", rollout["phase"])
        self.assertIn("b went first (installed, not restarted)", rollout["message"], "the job's last words say so")
        self.assertEqual(1, rollout["message"].count("b "), "and name it once: " + rollout["message"])

    def test_a_restarted_first_host_reads_as_before(self):
        keep_bound(self, CANARY)
        cluster = Cluster()
        CANARY.bind(cluster.get, lambda: [], lambda: [])
        state = self.rollout()
        with mock.patch.object(ROLLOUT, "settings", lambda state=None: {**ROLLOUT.DEFAULTS, "manage": "homestead"}), \
                mock.patch.object(ROLLOUT, "_nodes", lambda: {}):
            for at in (T, T + 3600, T + CANARY.SOAK, T + CANARY.SOAK + 60, T + CANARY.SOAK + 120):
                ROLLOUT.step(state, now=at)
                self.assertNotIn("not restarted", state["rollout"]["message"])

    def test_a_stopped_run_whose_first_host_was_not_restarted_says_so_in_the_job_and_the_alert(self):
        state = self.unrestarted()
        with mock.patch.object(ROLLOUT, "settings", lambda state=None: {**ROLLOUT.DEFAULTS, "manage": "homestead"}):
            ROLLOUT.step(state, now=T)
            with mock.patch.object(CANARY, "watch", lambda soak, now: ("stop", "the canary failed its checks: b is not Ready")):
                ROLLOUT.step(state, now=T + 60)
            ROLLOUT.step(state, now=T + 120)
        self.assertEqual("stopped", state["rollout"]["status"])
        self.assertIn("b was updated first (installed, not restarted), then its check stopped the update",
                      state["rollout"]["message"])
        self.assertNotIn("needing a restart: b", state["rollout"]["message"], "named once")
        with mock.patch.object(ROLLOUT, "_load", lambda: state), \
                mock.patch.object(ROLLOUT.OPS, "stored", lambda: [{"id": "op-1", "kind": "os-rollout", "ref": {"rollout": "os-1"}}]):
            facts = ROLLOUT.alert_facts()
        self.assertIn("The check of b (installed, not restarted) found a problem during its day, so a was not updated",
                      facts[0]["body"])

    def test_the_mark_survives_the_run_state_being_saved_and_read_again(self):
        # The run's state is JSON on disk (_save/_load): a restart or a new leader reads it back mid-wait.
        import json
        keep_bound(self, CANARY)
        cluster = Cluster()
        CANARY.bind(cluster.get, lambda: [], lambda: [])
        state = self.unrestarted()
        with mock.patch.object(ROLLOUT, "settings", lambda state=None: {**ROLLOUT.DEFAULTS, "manage": "homestead"}), \
                mock.patch.object(ROLLOUT, "_nodes", lambda: {}):
            ROLLOUT.step(state, now=T)
            state = json.loads(json.dumps(state))
            ROLLOUT.step(state, now=T + 3600)
            self.assertIn("Monitoring b (installed, not restarted). The other hosts follow in", state["rollout"]["message"])
            state = json.loads(json.dumps(state))
            for at in (T + CANARY.SOAK, T + CANARY.SOAK + 60, T + CANARY.SOAK + 120, T + CANARY.SOAK + 180):
                ROLLOUT.step(state, now=at)
                state = json.loads(json.dumps(state))
        self.assertEqual("done", state["rollout"]["phase"])
        self.assertIn("b went first (installed, not restarted)", state["rollout"]["message"])

    def test_a_first_host_that_was_already_up_to_date_is_not_called_installed(self):
        # Nothing installed in this run, only a restart left from before: its wait reads as before.
        keep_bound(self, CANARY)
        cluster = Cluster()
        CANARY.bind(cluster.get, lambda: [], lambda: [])
        state = self.rollout(restart="never", results=[{"node": "b", "ok": True, "restarted": False, "restart_needed": True,
                                                        "note": "Up to date. " + ROLLOUT.NEEDS_RESTART}])
        with mock.patch.object(ROLLOUT, "settings", lambda state=None: {**ROLLOUT.DEFAULTS, "manage": "homestead"}), \
                mock.patch.object(ROLLOUT, "_nodes", lambda: {}):
            for at in (T, T + 3600, T + CANARY.SOAK, T + CANARY.SOAK + 60, T + CANARY.SOAK + 120):
                ROLLOUT.step(state, now=at)
                self.assertNotIn("installed", state["rollout"]["message"])
        self.assertEqual("done", state["rollout"]["phase"])

    def test_no_canary_on_one_host_or_when_the_first_host_failed(self):
        for extra in ({"canary": ""}, {"results": [{"node": "b", "ok": False, "note": "x"}]}):
            state = self.rollout(**extra)
            with mock.patch.object(ROLLOUT, "settings", lambda state=None: {**ROLLOUT.DEFAULTS, "manage": "homestead"}), \
                    mock.patch.object(ROLLOUT, "_busy_host", lambda name: "busy"),                     mock.patch.object(ROLLOUT, "_nodes", lambda: {}):
                ROLLOUT.step(state, now=T)
            self.assertNotEqual("canary", state["rollout"]["phase"])


if __name__ == "__main__":
    unittest.main()
