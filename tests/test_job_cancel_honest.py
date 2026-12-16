"""Cancel says what it does, and is offered only where it does it (#1716).

An automatic update stops only before it installs anything; from then until it
has finished or rolled back, a cancel would stop its roll-back, so it is not
offered. A host restart or shutdown is never cancellable, and while its host is
prepared it says so truthfully. A job Homestead only follows says that its
cancel stops the steps Homestead had still to take."""
import sys
import time
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_cancel_rerun_kinds import Base, IMAGES, K, OPS  # the shared store and fake API


def public(op):
    return next(row for row in OPS.snapshot() if row["id"] == op)


class AutoUpdateCancel(Base):
    def update(self, phase):
        return self.job("auto-update", {"namespace": "lab", "name": "web", "phase": phase,
                                        "snapshots": [{"claim": "web-data", "volume": "pvc-1", "snapshot": "before-update-1"}]})

    def test_before_install_cancel_stops_it_and_says_nothing_is_installed(self):
        for phase in ("snapshot", "snapshotting"):
            with self.subTest(phase):
                op = self.update(phase)
                self.assertTrue(public(op)["cancellable"])
                plan = OPS.cancel_plan(op)
                self.assertTrue(plan["can"])
                self.assertEqual("stop", plan["mode"])
                undo = " ".join(plan["undo"])
                self.assertIn("The update is not installed", undo)
                self.assertIn("While this job stays in the job list", undo)
                self.assertIn("not tried again for this app until the update window closes", undo)
                self.assertTrue(any("snapshot" in line.lower() for line in plan["keeps"]), plan["keeps"])
                self.assertFalse(any("only stops showing" in line for line in plan["keeps"]), plan["keeps"])
                self.kube.writes.clear()
                OPS.cancel(op, by="alice")
                self.assertEqual("cancelled", self.stored(op)["status"])
                self.leader_round()
                self.assertEqual("cancelled", self.stored(op)["status"])
                self.assertEqual([], [row for row in self.kube.writes if row[0] != "GET"])

    def test_from_install_until_it_ends_cancel_is_not_offered_as_it_would_stop_the_roll_back(self):
        for phase in ("update", "updating", "watch", "rolling-back"):
            with self.subTest(phase):
                op = self.update(phase)
                self.assertFalse(public(op)["cancellable"])
                plan = OPS.cancel_plan(op)
                self.assertFalse(plan["can"])
                self.assertIn("roll", plan["why_not"])
                with self.assertRaises(ValueError):
                    OPS.cancel(op, by="alice")
                self.assertNotIn(self.stored(op)["status"], ("cancelled", OPS.CANCELLING))


class HostPowerCancel(Base):
    def power(self, phase, action="reboot"):
        # One host each: a second power job on a host is refused.
        return self.job("node-power", {"node": f"node-{phase}", "action": action, "phase": phase,
                                       "phase_at": 9e12, "started_epoch": 9e12})

    def test_while_a_restart_or_shutdown_is_prepared_cancel_is_offered_and_says_what_it_puts_back(self):
        for phase in ("reviewed", "cordoning", "holding", "draining", "verifying"):
            for action in ("reboot", "poweroff"):
                with self.subTest(phase=phase, action=action):
                    op = self.job("node-power", {"node": f"node-{phase}-{action}", "action": action, "phase": phase,
                                                 "phase_at": 9e12, "started_epoch": 9e12})
                    self.assertTrue(public(op)["cancellable"])
                    plan = OPS.cancel_plan(op)
                    self.assertTrue(plan["can"], plan["why_not"])
                    self.assertEqual("rollback", plan["mode"])
                    self.assertIn("Nothing is sent to the host", plan["undo"])
                    self.assertIn("The cordon this job put on comes off. A cordon from before it stays", plan["undo"])
                    self.assertIn("What was stopped to wait for the host starts again", plan["undo"])

    def test_once_sent_it_still_says_it_cannot_be_called_back(self):
        op = self.power("observing")
        self.assertFalse(public(op)["cancellable"])
        self.assertIn("after it has been sent", OPS.cancel_plan(op)["why_not"])

    def test_a_planned_outage_or_forced_job_does_not_promise_a_cordon_it_never_put_on(self):
        for flag in ("planned_outage", "forced"):
            with self.subTest(flag):
                op = self.job("node-power", {"node": f"node-{flag}", "action": "reboot", "phase": "verifying",
                                             flag: True, "phase_at": 9e12, "started_epoch": 9e12})
                why = OPS.cancel_plan(op)["why_not"]
                self.assertNotIn("cordon", why)
                self.assertIn("without sending anything", why)

    def test_maintenance_says_maintenance(self):
        op = self.power("draining", action="maintenance")
        self.assertFalse(public(op)["cancellable"])
        self.assertTrue(OPS.cancel_plan(op)["why_not"].startswith("Maintenance"))
        with self.assertRaises(ValueError):
            OPS.cancel(op, by="alice")


class HostMoveCancel(Base):
    PULL = {"apiVersion": "apps/v1", "kind": "DaemonSet",
            "metadata": {"namespace": IMAGES.I.NS, "name": "homestead-pull-web"}, "spec": {}}

    def setUp(self):
        super().setUp()
        import homestead_workloads as W    # host move reads the app through it, as server.py binds it
        self.enterContext(mock.patch.object(W, "kget", K.kget))

    def test_cancelled_while_its_image_is_pulled_the_pull_goes_and_the_app_is_not_moved(self):
        path = self.kube.add(self.PULL)
        op = self.job("host-move", {"namespace": "lab", "name": "web", "node": "node-b", "stage": "pulling",
                                    "pulls": ["homestead-pull-web"], "images": ["web:1"], "since": time.time(),
                                    "proposed": {"metadata": {"namespace": "lab", "name": "web"}}})
        plan = OPS.cancel_plan(op)
        self.assertEqual("stop", plan["mode"])
        self.assertIn("The app is not moved, unless its move was already sent", plan["undo"])
        OPS.cancel(op, by="alice")
        self.assertIsNone(self.kube.object(path))
        self.assertEqual("cancelled", self.stored(op)["status"])
        self.assertIn("not moved", self.stored(op)["message"])
        self.leader_round()
        self.assertFalse([row for row in self.kube.writes if row[0] in ("PUT", "PATCH")])

    def test_a_move_sent_whose_reply_was_lost_is_not_said_to_be_unmoved(self):
        app = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"namespace": "lab", "name": "web"},
               "spec": {"replicas": 1, "template": {"spec": {"nodeSelector": {"kubernetes.io/hostname": "node-b"}}}}}
        path = self.kube.add(app)
        sent = self.kube.object(path)    # the reviewed move, as it landed
        self.kube.add(self.PULL)
        op = self.job("host-move", {"namespace": "lab", "name": "web", "node": "node-b", "stage": "pulling",
                                    "pulls": ["homestead-pull-web"], "since": time.time(), "proposed": sent})
        OPS.cancel(op, by="alice")
        message = self.stored(op)["message"]
        self.assertNotIn("not moved", message)
        self.assertIn("already been sent", message)

    def test_once_the_move_is_written_it_says_kubernetes_carries_on(self):
        op = self.job("host-move", {"namespace": "lab", "name": "web", "node": "node-b", "stage": "rolling"})
        plan = OPS.cancel_plan(op)
        self.assertEqual("forget", plan["mode"])
        self.assertIn("carries on", " ".join(plan["keeps"]))


class FollowOnlyCancel(Base):
    def test_the_default_says_homesteads_own_steps_stop_too(self):
        op = self.job("weekly-trim", {"node": "node-a"})
        keeps = " ".join(OPS.cancel_plan(op)["keeps"])
        self.assertNotIn("has no way to stop", keeps)
        self.assertIn("not taken", keeps)
        self.assertIn("carries on", keeps)


    def test_the_review_of_a_restart_prep_an_upgrade_started_says_it_pauses_the_upgrade(self):
        child = self.job("restart-prep", {"move_id": "upgrade-1", "move_step": 0})
        keeps = " ".join(OPS.cancel_plan(child)["keeps"])
        self.assertIn("pauses the whole upgrade", keeps)
        self.assertIn("No host is updated", keeps)
        self.assertIn("not taken", keeps)    # the default line stays

    def test_the_review_of_a_restart_prep_on_its_own_does_not_mention_an_upgrade(self):
        alone = self.job("restart-prep", {"claim": "data"})
        self.assertNotIn("upgrade", " ".join(OPS.cancel_plan(alone)["keeps"]))


if __name__ == "__main__":
    unittest.main()
