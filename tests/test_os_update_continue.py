"""Continuing an OS update that stopped after its first host.

A run stops after its first host when that host's day-long check stops it, or
when the host was updated but not restarted (homestead_os_rollout). Continue
reviews it again, read now: the first host, restarted if it still needs that,
then the hosts the run left alone. The time the first host has already run its
updates counts towards its day, and alerts count from the new run's start. The
stopped run's alert says it in one sentence, with the run's own words behind
Details, and links to the dialog where Continue is.

Reads go through the real kget, the real review and the real job store over
the fake API server (tests/test_os_rollout_hosts.Runs)."""
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_drain_blockers as BLOCKERS
import homestead_os_canary as CANARY
import homestead_os_rollout as ROLLOUT
from test_drain_blockers import claim, engine, engine_orphan
from test_os_rollout import facts
from test_os_rollout_hosts import Runs, host

HOUR = 3600


def stamp(at):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def stopped(**extra):
    """A run of three hosts that stopped after node-b, its first."""
    return {"id": "os-1", "status": "stopped", "reason": "asked", "nodes": ["node-b", "node-c", "node-a"], "index": 1,
            "canary": "node-b", "canary_unrestarted": True, "phase": "done", "node": {}, "stop": True,
            "results": [{"node": "node-b", "ok": True, "restarted": False, "restart_needed": True, "updates": 2,
                         "note": "updates installed, but the restart was not done: a pod is stuck"}],
            "message": "node-b was updated first but not restarted, so the update stopped there and the other hosts were "
                       "left as they are. They follow only once node-b has run its updates for a day; needing a restart: "
                       "node-b (a pod is stuck)", **extra}


class ContinueTests(Runs):
    def setUp(self):
        super().setUp()
        self.own = "node-a"
        self.hosts.facts["node-b"] = facts(reboot=True)

    def save(self, rollout):
        state = ROLLOUT._load()
        state["rollout"] = rollout
        ROLLOUT._save(state)

    def ready_since(self, name, at):
        node = host(name)
        node["status"]["conditions"][0]["lastTransitionTime"] = stamp(at)
        self.kube.add(node)

    def test_there_is_nothing_to_continue_without_a_stopped_run(self):
        with self.assertRaisesRegex(ValueError, "No stopped OS update"):
            ROLLOUT.continue_preview()
        self.save({**stopped(), "status": "succeeded"})
        with self.assertRaisesRegex(ValueError, "No stopped OS update"):
            ROLLOUT.continue_preview()

    def test_the_review_reads_the_first_host_and_the_hosts_left_alone_now(self):
        self.save(stopped())
        review = ROLLOUT.continue_preview()
        self.assertEqual(("node-b", "os-1"), (review["canary"], review["continues"]))
        self.assertEqual(["node-b", "node-c", "node-a"], [h["node"] for h in review["hosts"]], "Homestead's host last")
        self.assertTrue(review["hosts"][0]["reboot"])
        self.assertEqual(0, review["credit_s"], "a host still waiting for its restart has run nothing new")
        self.assertIn("needing a restart: node-b", review["stopped"])

    def test_continuing_restarts_the_first_host_then_goes_on_as_one_run(self):
        self.save(stopped())
        review = ROLLOUT.continue_preview()
        answer = ROLLOUT.continue_asked({"review_token": review["review_token"], "continues": "os-1"})
        rollout = answer["rollout"]
        self.assertEqual(("node-b", ["node-b", "node-c", "node-a"], "os-1"),
                         (rollout["canary"], rollout["nodes"], rollout["continues"]))
        self.assertEqual("Continue the OS update (3 hosts)", ROLLOUT.title(rollout))
        for _ in range(8):
            ROLLOUT.tick(now=1000)
        self.assertEqual(["node-b"], self.sent, "the first host is restarted, with the review's checks")
        self.assertEqual([], ROLLOUT.alert_facts(), "the stopped run's alert is gone once a new run begins")

    def test_continuing_with_a_tested_kernel_waits_for_a_confirmed_list(self):
        self.save(stopped())
        listed = ROLLOUT.VALIDATED._when(ROLLOUT.VALIDATED.current()[0]["generated"])
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED, "clock", lambda: listed + 31 * 86400, create=True))
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED, "combination_catalog", return_value={"combinations": [{}]}))
        kernel = {"kernel": "7.0.0-49-generic", "version": "7.0.0-49.49", "source_id": "a", "target_id": "b"}
        with mock.patch.object(ROLLOUT.KERNEL_COMBINATION, "updates", return_value={"node-c": kernel}):
            body = {"review_token": ROLLOUT.continue_preview()["review_token"], "continues": "os-1"}
            with self.assertRaisesRegex(ValueError, "last confirmed its tested-versions list"):
                ROLLOUT.continue_asked(body)
        self.assertEqual("os-1", ROLLOUT._load()["rollout"]["id"], "no new run")
        body = {"review_token": ROLLOUT.continue_preview()["review_token"], "continues": "os-1"}
        self.assertEqual("os-1", ROLLOUT.continue_asked(body)["rollout"]["continues"], "without a kernel it goes on")

    def test_a_review_that_no_longer_holds_is_refused_with_a_fresh_one(self):
        self.save(stopped())
        review = ROLLOUT.continue_preview()
        answer = ROLLOUT.continue_asked({"review_token": "old", "continues": "os-1"})
        self.assertEqual(409, answer.code)
        self.assertEqual(review["review_token"], answer.body["preview"]["review_token"])
        answer = ROLLOUT.continue_asked({"review_token": review["review_token"], "continues": "os-0"})
        self.assertEqual(409, answer.code, "another stopped run than the one reviewed")
        self.assertEqual("stopped", ROLLOUT._load()["rollout"]["status"], "nothing started")

    def test_the_time_the_first_host_already_ran_its_updates_counts_towards_its_day(self):
        now = time.time()
        self.hosts.facts["node-b"] = facts()          # restarted since, by a person
        self.ready_since("node-b", now - 10 * HOUR)
        self.save(stopped(canary_unrestarted=False, canary_failed="an alert was raised while the canary soaked: x"))
        review = ROLLOUT.continue_preview(now=now)
        self.assertAlmostEqual(10 * HOUR, review["credit_s"], delta=120)
        rollout = ROLLOUT.continue_asked({"review_token": review["review_token"], "continues": "os-1"})["rollout"]
        self.assertAlmostEqual(10 * HOUR, rollout["canary_credit"], delta=120)
        for _ in range(6):
            ROLLOUT.tick(now=now)
            if ROLLOUT._load()["rollout"].get("phase") == "canary":
                break
        soak = ROLLOUT._load()["rollout"]["soak"]
        self.assertEqual("node-b", soak["name"])
        self.assertAlmostEqual(10 * HOUR, soak["credit"], delta=120)
        with mock.patch.object(CANARY, "checks", return_value=""), mock.patch.object(CANARY, "_log", return_value=[]):
            verdict, words = CANARY.watch(soak, now=soak["since"] + 60)
        self.assertEqual("wait", verdict)
        self.assertIn("follow in 13 h", words, "a day less the 10 h it has run, from the run's start")

    def test_no_credit_when_the_first_host_installs_or_restarts_in_this_run(self):
        state = {"rollout": {"id": "os-2", "status": "running", "phase": "next", "index": 1, "nodes": ["node-b", "node-a"],
                             "canary": "node-b", "canary_credit": 5 * HOUR, "node": {}, "stop": False,
                             "results": [{"node": "node-b", "ok": True, "updates": 3, "restarted": True}]}}
        with mock.patch.object(ROLLOUT, "settings", lambda state=None: {**ROLLOUT.DEFAULTS, "manage": "homestead"}):
            ROLLOUT.step(state, now=1000)
        self.assertNotIn("credit", state["rollout"]["soak"], "what it runs now is new")


class StoppedAlertTests(Runs):
    def test_the_alert_says_it_in_a_sentence_with_the_runs_words_behind_details(self):
        self.job("os-rollout", rollout="os-1")
        state = ROLLOUT._load()
        state["rollout"] = stopped()
        ROLLOUT._save(state)
        [fact] = ROLLOUT.alert_facts()
        self.assertEqual("node-b was updated but not restarted, so node-c and node-a were not updated. Continue the update "
                         "shows what holds it now and finishes it. Dismissing its job clears this alert.", fact["body"])
        self.assertIn("needing a restart: node-b (a pod is stuck)", fact["more"])
        self.assertEqual("/nodes?panel=os-updates", fact["href"])

    def test_the_bell_keeps_the_full_words(self):
        import homestead_alerts as ALERTS
        self.job("os-rollout", rollout="os-1")
        state = ROLLOUT._load()
        state["rollout"] = stopped(canary_unrestarted=False, canary_failed="the canary failed its checks: node-b is not Ready")
        ROLLOUT._save(state)
        for at in range(1000, 1200, 20):
            ALERTS.observe({"os-update": ROLLOUT.alert_facts()}, now=at)
        [row] = [a for a in ALERTS.active() if a["key"] == "os-update-stopped:os-1"]
        self.assertTrue(row["body"].startswith("node-b's check found a problem during its day, so node-c and node-a were not updated."))
        self.assertIn("needing a restart", row["more"])


class VolumeNamesTests(unittest.TestCase):
    def test_leftover_records_name_volumes_by_their_claims(self):
        orphans = [engine_orphan("pvc-0a1b", 1), engine_orphan("pvc-2c3d", 2)]
        for orphan in orphans:
            orphan["spec"]["nodeID"] = "node-a"
        engines = BLOCKERS._engines_by_name([engine("pvc-0a1b", "node-b"), engine("pvc-2c3d", "node-b")])
        [row] = BLOCKERS._orphan_rows("node-a", orphans, engines, claims=[claim("esphome-appdata", "lab", "pvc-0a1b")])
        self.assertIn("for volumes lab/esphome-appdata, pvc-2c3d, now running on node-b", row["what"],
                      "a claim's name where there is one, the volume's otherwise")


if __name__ == "__main__":
    unittest.main()
