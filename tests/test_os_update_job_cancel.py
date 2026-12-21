"""A running OS update is stopped from OS updates, not cancelled from the job list.

Stop in OS updates, for admins, ends the run once the host being updated is
done. Cancel in the job list is not offered while the run goes on, and says
where Stop is, on the page, in its review and to an agent's cancel_job alike.
Once the run has ended, or its record is gone, its job is cleared as before."""
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_cancel_rerun_kinds import Base, OPS  # the shared store and fake API
import homestead_os_rollout as ROLLOUT
import homestead_shared as SHARED

# Every step a run saves while it goes on, and a run told to stop after its host.
PHASES = ("hold", "next", "check", "staging-kernel", "starting-security", "installing", "restart",
          "restarting", "canary", "done")


def public(op):
    return next(row for row in OPS.snapshot() if row["id"] == op)


def cancel_route(op, role):
    request = types.SimpleNamespace(body={"id": op}, role=role, user="ada")
    return OPS.ROUTES[("POST", "/api/operations/cancel")][1](request)


class OsUpdateJob(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(ROLLOUT, "DATA_DIR", self.tmp.name))
        self.path = os.path.join(self.tmp.name, "os-rollout.json")

    def save(self, state):
        SHARED.write_json(self.path, state)

    def running(self, **fields):
        self.save({"rollout": {"id": "os-1", "status": "running", "nodes": ["node-a", "node-b"], "index": 0,
                               "node": {"name": "node-a"}, "message": "Installing updates on node-a", **fields}})

    def started(self):
        self.running()
        op = self.job("os-rollout", {"rollout": "os-1"}, name="node-a")
        self.leader_round()
        self.assertEqual("running", self.stored(op)["status"])
        return op


class WhileItRuns(OsUpdateJob):
    def test_cancel_is_refused_at_every_step_and_the_run_and_its_job_go_on(self):
        op = self.started()
        for fields in [{"phase": phase} for phase in PHASES] + [{"phase": "installing", "stop": True}]:
            with self.subTest(**fields):
                self.running(**fields)
                saved = SHARED.read_json(self.path, {})
                self.assertFalse(public(op)["cancellable"])
                plan = OPS.cancel_plan(op)
                self.assertFalse(plan["can"])
                self.assertIn("Its job ends when the update ends.", plan["why_not"])
                self.assertIn("an admin uses Stop in OS updates", plan["why_not"])
                for role in ("operator", "admin"):
                    with self.assertRaises(ValueError) as refused:
                        cancel_route(op, role)
                    self.assertEqual(plan["why_not"], str(refused.exception))
                with self.assertRaises(ValueError):
                    OPS.cancel(op, by="ada")
                self.leader_round()
                job = self.stored(op)
                self.assertEqual("running", job["status"])
                self.assertNotIn("cancel_request", job)
                self.assertEqual(saved, SHARED.read_json(self.path, {}))

    def test_a_record_that_cannot_be_read_is_taken_as_a_run_still_going(self):
        op = self.started()
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        self.assertFalse(public(op)["cancellable"])
        self.assertFalse(OPS.cancel_plan(op)["can"])
        with self.assertRaises(ValueError):
            OPS.cancel(op, by="ada")
        self.assertEqual("running", self.stored(op)["status"])

    def test_stop_stays_with_admins_and_ends_the_run_after_its_host(self):
        self.assertEqual("admin", ROLLOUT.ROUTES[("POST", "/api/os-updates/stop")][0])
        op = self.started()
        ROLLOUT.stop()
        self.assertTrue(SHARED.read_json(self.path, {})["rollout"]["stop"])
        self.leader_round()
        self.assertEqual("running", self.stored(op)["status"])


class OnceItHasEnded(OsUpdateJob):
    def test_a_stopped_run_ends_its_job_which_can_then_be_dismissed(self):
        op = self.started()
        self.running(status="stopped", index=1, message="Stopped after node-a")
        self.leader_round()
        self.assertEqual("cancelled", self.stored(op)["status"])
        self.assertTrue(public(op)["dismissible"])
        OPS.dismiss(op)
        self.assertEqual([], [row for row in OPS.stored() if row["id"] == op])

    def test_a_finished_run_ends_its_job_which_can_then_be_dismissed(self):
        op = self.started()
        self.save({"last_rollout": {"id": "os-1", "status": "succeeded", "nodes": ["node-a", "node-b"], "index": 2,
                                    "message": "Updated 2 hosts"}})
        self.leader_round()
        self.assertEqual("succeeded", self.stored(op)["status"])
        OPS.dismiss(op)
        self.assertEqual([], [row for row in OPS.stored() if row["id"] == op])

    def test_a_job_whose_run_record_is_gone_can_still_be_cancelled(self):
        op = self.started()
        self.save({"rollout": {"id": "os-2", "status": "running", "nodes": ["node-b"], "index": 0}})
        self.assertTrue(public(op)["cancellable"])
        self.assertTrue(OPS.cancel_plan(op)["can"])
        OPS.cancel(op, by="ada")
        self.assertEqual("cancelled", self.stored(op)["status"])

    def test_a_job_whose_run_record_is_gone_fails_and_can_be_dismissed(self):
        op = self.started()
        self.save({})
        self.leader_round()
        job = self.stored(op)
        self.assertEqual("failed", job["status"])
        self.assertIn("record is gone", job["message"])
        OPS.dismiss(op)
        self.assertEqual([], [row for row in OPS.stored() if row["id"] == op])


if __name__ == "__main__":
    unittest.main()
