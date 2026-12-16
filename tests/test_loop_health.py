"""Homestead's own background tasks, watched (#1733): a task that keeps
failing or stops raises an alert, and a leader whose Alerts or Jobs task
hangs hands the lease over."""
import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_heartbeats as HEARTBEATS
import homestead_leader as LEADER
import homestead_leader_state as LEADER_STATE
import homestead_loop_health as LOOP_HEALTH
import homestead_self_data_fence as SELF_DATA_FENCE
from rebind import keep_bound
from test_replicas import FakeLeases

NOW = 1_800_000_000.0


class Alerts(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(HEARTBEATS.HEART, clear=True))
        self.enterContext(mock.patch.object(LEADER, "is_leader", return_value=True))
        self.enterContext(mock.patch.object(HEARTBEATS.time, "time", return_value=NOW))

    def beat(self, name, every, error=None, at=NOW):
        with mock.patch.object(HEARTBEATS.time, "time", return_value=at):
            HEARTBEATS.beat(name, every, error)

    def fail(self, name, every, times, apart, error="boom", at=NOW):
        for n in range(times):
            self.beat(name, every, error=error, at=at + n * apart)

    def test_a_task_that_keeps_failing_raises_a_degraded_alert_naming_it(self):
        self.beat("restore-tests", 3600)
        self.fail("restore-tests", 3600, 3, 200, "could not reach https://user:hunter2@example.com/x", at=NOW + 1)
        facts = LOOP_HEALTH.alert_facts(NOW + 402)
        self.assertEqual(1, len(facts))
        fact = facts[0]
        self.assertEqual(("self-loops:restore-tests", "degraded", "degraded", "Homestead task failing: Restore tests"),
                         (fact["key"], fact["category"], fact["severity"], fact["title"]))
        self.assertTrue(fact["body"].startswith("Its last 3 rounds failed, over 6 minutes: could not reach https://"),
                        fact["body"])
        self.assertNotIn("hunter2", fact["body"])
        self.assertEqual("/settings?tab=about#selfHealthCard", fact["href"])

    def test_a_stopped_jobs_task_is_critical(self):
        self.beat("jobs", 5, at=NOW - 3600)
        [fact] = LOOP_HEALTH.alert_facts(NOW)
        self.assertEqual(("Homestead task not running: Jobs", "critical", "outage"),
                         (fact["title"], fact["severity"], fact["category"]))
        self.assertEqual("It last finished a round 60 minutes ago. Homestead keeps trying.", fact["body"])

    def test_healthy_and_not_yet_started_tasks_raise_nothing(self):
        self.beat("schedules", 60)
        self.assertEqual([], LOOP_HEALTH.alert_facts(NOW + 30))

    def test_a_task_that_recovers_drops_its_alert(self):
        self.fail("schedules", 60, 6, 60)
        self.assertEqual(1, len(LOOP_HEALTH.alert_facts(NOW + 301)))
        self.beat("schedules", 60, at=NOW + 360)
        self.assertEqual([], LOOP_HEALTH.alert_facts(NOW + 361))

    def test_one_failed_round_at_start_raises_nothing(self):
        """The first round of an hourly task fails while the API settles after
        a power cut; it stays failing until its next round, and is no alert."""
        self.beat("restore-tests", 3600, error="the API is not answering yet")
        self.assertEqual([], LOOP_HEALTH.alert_facts(NOW + 3000))
        self.beat("restore-tests", 3600, at=NOW + 3600)
        self.assertEqual([], LOOP_HEALTH.alert_facts(NOW + 3601))

    def test_many_quick_failures_alert_only_after_five_minutes(self):
        self.fail("schedules", 60, 4, 60)
        self.assertEqual([], LOOP_HEALTH.alert_facts(NOW + 181))
        self.fail("schedules", 60, 2, 60, at=NOW + 240)
        self.assertEqual(1, len(LOOP_HEALTH.alert_facts(NOW + 301)))

    def test_an_hourly_task_alerts_after_two_failed_rounds(self):
        self.fail("restore-tests", 3600, 1, 3600)
        self.assertEqual([], LOOP_HEALTH.alert_facts(NOW + 3000))
        self.fail("restore-tests", 3600, 1, 3600, at=NOW + 3600)
        [fact] = LOOP_HEALTH.alert_facts(NOW + 3601)
        self.assertTrue(fact["body"].startswith("Its last 2 rounds failed, over 60 minutes"), fact["body"])

    def test_a_held_round_ends_a_run_of_failures(self):
        self.fail("schedules", 60, 2, 60)
        self.beat("schedules", 60, error=SELF_DATA_FENCE.MoveHeld("held"), at=NOW + 120)
        self.fail("schedules", 60, 2, 60, at=NOW + 1800)
        self.assertEqual([], LOOP_HEALTH.alert_facts(NOW + 1861), "two failures since the hold, not four")
        self.fail("schedules", 60, 1, 60, at=NOW + 1920)
        self.assertEqual([], LOOP_HEALTH.alert_facts(NOW + 1921), "three, but not yet for 5 minutes")
        self.assertEqual(1, len(LOOP_HEALTH.alert_facts(NOW + 2101)))

    def test_a_copy_that_leads_again_after_a_long_standby_raises_nothing(self):
        """Its leader-only beats are from its last term, hours ago: judged
        from the new term's start, they are not late yet."""
        with mock.patch.object(HEARTBEATS.time, "time", return_value=NOW - 5 * 3600), \
                mock.patch.object(LEADER_STATE, "put"):
            HEARTBEATS.beat("forecast", 3600, leader_only=True)
        with mock.patch.object(LEADER, "leading_since", return_value=NOW - 60):
            self.assertEqual([], LOOP_HEALTH.alert_facts(NOW))
        with mock.patch.object(LEADER, "leading_since", return_value=NOW - 4 * 3600):
            [fact] = LOOP_HEALTH.alert_facts(NOW)
        self.assertEqual("Homestead task not running: Storage forecast", fact["title"])

    def test_rounds_a_data_move_holds_raise_nothing(self):
        held = SELF_DATA_FENCE.MoveHeld("Homestead is finishing current work for its data move")
        self.fail("schedules", 60, 10, 60, error=held)
        self.assertEqual([], LOOP_HEALTH.alert_facts(NOW + 600))


class StuckLeader(unittest.TestCase):
    def test_a_leader_whose_jobs_task_stopped_long_enough_is_stuck(self):
        rows = {"jobs": {"every": 5, "last_ok": NOW - 301}, "alerts": {"every": 20, "last_ok": NOW}}
        self.assertIn("Jobs task has not finished a round for 5 minutes", LOOP_HEALTH.stuck(rows, NOW - 3600, NOW))

    def test_the_limit_is_ten_rounds_when_that_is_longer(self):
        rows = {"alerts": {"every": 60, "last_ok": NOW - 500}}
        self.assertEqual("", LOOP_HEALTH.stuck(rows, NOW - 3600, NOW))
        self.assertNotEqual("", LOOP_HEALTH.stuck(rows, NOW - 3600, NOW + 101))

    def test_a_new_term_is_not_judged_on_the_beats_of_an_old_one(self):
        rows = {"jobs": {"every": 5, "last_ok": NOW - 7200}}
        self.assertEqual("", LOOP_HEALTH.stuck(rows, NOW - 60, NOW))
        self.assertEqual("", LOOP_HEALTH.stuck(rows, 0, NOW), "not leading")

    def test_a_task_that_finishes_rounds_but_fails_them_does_not_hand_over(self):
        """Another copy would fail the same way: its alert says so instead."""
        rows = {"jobs": {"every": 5, "last_ok": NOW - 900, "seen": NOW - 5, "error": "boom", "error_at": NOW - 5}}
        self.assertEqual("", LOOP_HEALTH.stuck(rows, NOW - 3600, NOW))
        self.assertNotEqual("", LOOP_HEALTH.stuck(rows, NOW - 3600, NOW + 301), "a hang, counted from its last round")

    def test_a_first_round_that_hangs_counts_from_the_start_of_the_term(self):
        self.assertEqual("", LOOP_HEALTH.stuck({}, NOW - 299, NOW, begun={"jobs"}))
        self.assertIn("Jobs task has not finished a round for 5 minutes",
                      LOOP_HEALTH.stuck({}, NOW - 301, NOW, begun={"jobs"}))
        self.assertEqual("", LOOP_HEALTH.stuck({}, NOW - 3600, NOW), "a loop that has not started is not judged")

    def test_other_tasks_never_make_the_leader_hand_over(self):
        self.assertEqual("", LOOP_HEALTH.stuck({"history": {"every": 60, "last_ok": 1}}, NOW - 9999, NOW))


class HandOver(unittest.TestCase):
    """LEADER.run with the loop-health check registered at import."""

    def setUp(self):
        self.store = FakeLeases()
        keep_bound(self, LEADER)
        LEADER.bind(self.store.get, self.store.send, "lab")
        # Its term is put back: renewed on this test's own clock (1000 s on), it would
        # still lead by a fresh CI runner's clock, and later tests take leader-only paths.
        self.enterContext(mock.patch.dict(LEADER._state))
        LEADER._state.update(leader=False, holder="")
        self.addCleanup(LEADER._held_back.__setitem__, 0, 0.0)
        self.enterContext(mock.patch.dict(HEARTBEATS.HEART, clear=True))
        # Loops other test files ran said they began: not this leader's.
        self.enterContext(mock.patch.object(HEARTBEATS, "BEGUN", set()))
        self.log = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.clock = [1000.0]
        self.enterContext(mock.patch.object(LEADER.time, "monotonic", side_effect=lambda: self.clock[0]))

    def rounds(self, count):
        left = [count]

        def sleep(_):
            left[0] -= 1
            if not left[0]:
                raise StopIteration
        with mock.patch.object(LEADER.time, "sleep", side_effect=sleep), self.assertRaises(StopIteration):
            LEADER.run()

    def test_a_stuck_leader_hands_over_and_with_one_copy_takes_it_back_later(self):
        self.rounds(1)
        self.assertTrue(LEADER.is_leader())
        since = LEADER.leading_since()
        HEARTBEATS.HEART["jobs"] = {"every": 5, "leader_only": True, "last_ok": since - 10, "error": "", "error_at": 0}
        with mock.patch.object(LOOP_HEALTH.time, "time", return_value=since + 400):
            self.rounds(1)
            self.assertFalse(LEADER.is_leader())
            self.assertEqual("", self.store.lease["spec"]["holderIdentity"])
            self.assertIn("leader: giving the lease up: its Jobs task", self.log.getvalue())
            self.rounds(3)
            self.assertFalse(LEADER.is_leader(), "left free for another copy for a lease's length")
            self.clock[0] += LEADER.DURATION + 1
            with mock.patch.object(LEADER.time, "time", return_value=since + 400):
                self.rounds(2)
        self.assertTrue(LEADER.is_leader(), "nobody else took it: this copy leads again")
        self.assertEqual(since + 400, LEADER.leading_since(), "a new term, judged from now")


class HeldByADataMove(HandOver):
    """A data move's freeze or fence holds the Alerts and Jobs tasks on purpose:
    their rounds fail with Held. Two copies, a fence longer than STUCK_FLOOR:
    the leader keeps the lease, so it does not pass back and forth."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(LEADER_STATE, "put"))
        self.now = [NOW]
        self.enterContext(mock.patch.object(LEADER.time, "time", side_effect=lambda: self.now[0]))
        self.enterContext(mock.patch.object(LOOP_HEALTH.time, "time", side_effect=lambda: self.now[0]))
        self.enterContext(mock.patch.object(HEARTBEATS.time, "time", side_effect=lambda: self.now[0]))

    def as_copy(self, name):
        return mock.patch.object(LEADER, "IDENTITY", name)

    def fenced_minutes(self, minutes, error):
        """Every RENEW_EVERY s for minutes: the tasks' rounds fail with error
        (Jobs every 5 s, Alerts every 20 s), copy-a runs its leader round and
        copy-b tries to take the lease. -> the holders seen."""
        holders = set()
        for step in range(int(minutes * 60 // LEADER.RENEW_EVERY)):
            self.now[0] += LEADER.RENEW_EVERY
            self.clock[0] += LEADER.RENEW_EVERY
            with self.as_copy("copy-a"):
                if step % 4 == 0:
                    HEARTBEATS.beat("alerts", 20, error, leader_only=True)
                HEARTBEATS.beat("jobs", 5, error, leader_only=True)
                self.rounds(1)
            with self.as_copy("copy-b"), mock.patch.object(LEADER, "_state", dict(LEADER._state)):
                LEADER.attempt()
            holders.add(self.store.lease["spec"]["holderIdentity"])
        return holders

    def test_the_leader_keeps_the_lease_through_a_fence_longer_than_five_minutes(self):
        with self.as_copy("copy-a"):
            HEARTBEATS.beat("alerts", 20, leader_only=True)
            HEARTBEATS.beat("jobs", 5, leader_only=True)
            self.rounds(1)
        held = SELF_DATA_FENCE.MoveHeld("Homestead is finishing current work for its data move. Wait before making changes")
        self.assertEqual({"copy-a"}, self.fenced_minutes(12, held))
        self.assertNotIn("giving the lease up", self.log.getvalue())

    def test_rounds_failing_for_another_reason_keep_the_lease_too(self):
        with self.as_copy("copy-a"):
            HEARTBEATS.beat("alerts", 20, leader_only=True)
            HEARTBEATS.beat("jobs", 5, leader_only=True)
            self.rounds(1)
        self.assertEqual({"copy-a"}, self.fenced_minutes(12, OSError("disk full")))
        self.assertNotIn("giving the lease up", self.log.getvalue())

    def test_a_task_that_hangs_hands_the_lease_to_the_other_copy(self):
        with self.as_copy("copy-a"):
            HEARTBEATS.beat("alerts", 20, leader_only=True)
            HEARTBEATS.beat("jobs", 5, leader_only=True)
            self.rounds(1)
        holders = set()
        for _ in range(int(6 * 60 // LEADER.RENEW_EVERY)):     # Jobs beats; Alerts hangs
            self.now[0] += LEADER.RENEW_EVERY
            self.clock[0] += LEADER.RENEW_EVERY
            with self.as_copy("copy-a"):
                HEARTBEATS.beat("jobs", 5, leader_only=True)
                self.rounds(1)
            with self.as_copy("copy-b"), mock.patch.object(LEADER, "_state", dict(LEADER._state)):
                LEADER.attempt()
            holders.add(self.store.lease["spec"]["holderIdentity"])
        self.assertIn("copy-b", holders)
        self.assertIn("leader: giving the lease up: its Alerts and notifications task", self.log.getvalue())

if __name__ == "__main__":
    unittest.main()
