"""A host restart or shutdown can be cancelled until it is sent (#1736).

The job cordons the host, stops what waits for it and drains it; the drain can
wait up to about 30 minutes. Cancel marks the job, its worker stops at its next
recorded step (about 2 s into a drain), nothing is sent, and the host is put
back: its own cordon off, what waited started again, and the job says what it
put back. Once the send is recorded, Cancel is refused as before.

Through the routes, the cancel and the job's own record, on the fake API
server: the real review, job store, cordon marks, app hold and the job's worker
thread. Only the drain's wait is given (it reports each round, as the real one does)."""
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_auth as AUTH
import homestead_lifecycle as LC
import homestead_node_actions as NODE_ACTIONS
import homestead_operations as OPS
import homestead_power as POWER
import homestead_power_hold as HOLD
import homestead_power_jobs as JOBS
from test_power_stop_uncordon import Case, req

IN_THE_BACKGROUND = JOBS._power_in_background
HELPER = "/api/v1/namespaces/lab/pods"
APP = "/apis/apps/v1/namespaces/lab/deployments/web"


class Gone(BaseException):
    """The copy running the job goes mid-drain: nothing is recorded."""


class Background(Case):
    """The job runs on its own thread, as Host actions starts it."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(AUTH._store_cache))     # who cancelled is read from the user store
        self.enterContext(mock.patch.object(JOBS, "_power_in_background", IN_THE_BACKGROUND))
        self.enterContext(mock.patch.object(JOBS, "CANCEL_POLL", 0.01, create=True))     # created on code without it, so a test there fails on what happens
        self.rounds = 0
        self.release = threading.Event()     # lets a waiting drain finish, so no worker outlives its test
        self.enterContext(mock.patch.object(NODE_ACTIONS, "drain", self.waits))

    def waits(self, node, include_system=False, reviewed_pods=None, wait=False, progress=None, resumed=False, grace=30):
        """A drain waiting on a disruption budget: it reports each round until it is let go."""
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not self.release.is_set():
            self.rounds += 1
            progress("draining", 10, "Waiting for the disruption budget: lab/web-1. Nothing has been sent to the host yet")
            time.sleep(0.01)
        return {"evicted": [], "skipped": []}

    def start(self, action="reboot"):
        item = self.send(action=action, drain=NODE_ACTIONS.drain)
        self.addCleanup(self.until, lambda: item["id"] not in JOBS._POWER_RESUMING, "the worker to end")
        self.addCleanup(self.release.set)
        return item["id"]

    def until(self, check, what="the job to get there"):
        deadline = time.monotonic() + 10
        while not check():
            self.assertLess(time.monotonic(), deadline, f"timed out waiting for {what}")
            time.sleep(0.01)

    def job(self, op):
        return next(i for i in OPS.stored() if i["id"] == op)

    def draining(self, op):
        self.until(lambda: self.job(op)["ref"].get("phase") == "draining" and self.rounds > 1, "the drain")

    def sent(self):
        return [w for w in self.kube.writes if w[0] == "POST" and w[1] == HELPER]

    def public(self, op):
        return OPS._public(self.job(op))

    def gone_mid_drain(self):
        """The first copy running the job goes mid-drain, leaving it cordoned and draining."""
        def gone(*args, **kwargs):
            raise Gone()
        with mock.patch.object(NODE_ACTIONS, "drain", gone), \
                mock.patch.object(JOBS, "_power_in_background", self.run_now), self.assertRaises(Gone):
            self.send(drain=gone)
        op = next(i["id"] for i in OPS.stored() if i["kind"] == "node-power")
        JOBS._POWER_RESUMING.discard(op)    # what that copy knew went with it
        self.assertEqual("draining", self.job(op)["ref"]["phase"])
        self.assertTrue(self.cordoned())
        return op


class CancelWhileDrained(Background):
    def test_cancelled_while_the_drain_waits_nothing_is_sent_and_the_host_is_put_back(self):
        op = self.start()
        self.draining(op)
        self.assertTrue(self.cordoned())
        self.assertTrue(self.public(op)["cancellable"])
        plan = OPS.cancel_plan(op)
        self.assertTrue(plan["can"], plan["why_not"])
        self.assertEqual("rollback", plan["mode"])
        self.assertIn("Nothing is sent to the host", plan["undo"])
        OPS.cancel(op, by="alice")
        item = self.job(op)
        self.assertEqual("cancelled", item["status"], item["message"])
        self.assertTrue(item["message"].startswith(
            "Cancelled. Nothing was sent. The host was uncordoned, because this job had cordoned it."), item["message"])
        self.assertFalse(self.cordoned(), "the job's own cordon comes off")
        self.until(lambda: op not in JOBS._POWER_RESUMING, "the worker to end")
        rounds = self.rounds
        time.sleep(0.1)
        self.assertEqual(rounds, self.rounds, "the drain stopped")
        self.assertEqual([], self.sent(), "no power helper was started")
        self.assertFalse(JOBS._plan(req(node="node-a", action="reboot"))["cordoned"], "a second attempt starts clean")

    def test_a_host_cordoned_before_the_job_stays_cordoned(self):
        self.cordon_by_hand()
        op = self.start()
        self.draining(op)
        OPS.cancel(op, by="alice")
        self.assertTrue(self.cordoned())
        self.assertIn("The host stays cordoned, as it was before this job", self.job(op)["message"])

    def test_what_waited_for_the_host_starts_again(self):
        self.kube.add({"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"namespace": "lab", "name": "web"},
                       "spec": {"replicas": 2}})
        app = {"id": "Deployment/lab/web", "kind": "Deployment", "ns": "lab", "name": "web"}

        def hold(operation_id, power_plan, progress):
            # The hold step's own choice is the review's; what it does to the app is real.
            progress("holding", 8, "Stopping 1 app(s)", held=[{**app, "was": None}])
            progress("holding", 8, "Waiting for them to stop", held=[HOLD.stop(app, operation_id)])
            return True
        with mock.patch.object(JOBS, "hold_for_power", hold):
            op = self.start()
            self.draining(op)
        self.assertEqual(0, self.kube.object(APP)["spec"]["replicas"])
        OPS.cancel(op, by="alice")
        item = self.job(op)
        self.assertEqual(2, self.kube.object(APP)["spec"]["replicas"], "started again as it ran")
        self.assertIn("Started again: lab/web", item["message"])
        self.assertEqual(["lab/web"], item["ref"]["restored"]["started"])

    def fails_once_cancelled(self):
        """A drain that fails just as the cancel comes in. Returns the drain, an event set
        once it runs (node_power records "draining" itself before it calls the drain, so
        that phase alone does not say the drain has started), and what the job's cordon
        record was there."""
        in_the_drain, at_the_drain = threading.Event(), []

        def drain(node, include_system=False, reviewed_pods=None, wait=False, progress=None, resumed=False, grace=30):
            self.rounds += 1
            progress("draining", 10, "Waiting for the disruption budget. Nothing has been sent to the host yet")
            ref = next(i for i in OPS.stored() if i["kind"] == "node-power")["ref"]
            at_the_drain.append({key: ref.get(key) for key in ("own_cordon", "cordon_held", "cordon_taken")})
            in_the_drain.set()
            self.until(lambda: any(i["status"] == OPS.CANCELLING for i in OPS.stored()), "the cancel to be marked")
            raise ValueError("The host stays cordoned. The drain timed out after 2 minutes. Pods have not left the host: "
                             "lab/web-1. Nothing was sent. Check the disruption budget")
        return drain, in_the_drain, at_the_drain

    def assert_put_back_once_by_the_job(self, op, at_the_drain):
        item = self.job(op)
        self.assertEqual([{"own_cordon": True, "cordon_held": True, "cordon_taken": None}], at_the_drain,
                         "the job's own marked cordon, at the drain")
        self.assertEqual("cancelled", item["status"], item["message"])
        self.assertTrue(item["message"].startswith("Cancelled. Nothing was sent. The host was uncordoned"), item["message"])
        self.assertIn("The drain timed out", item["message"])
        self.assertEqual(1, item["message"].count("uncordoned"), "put back once")
        self.assertEqual("draining", item["ref"]["phase"], "a cancel run again still finds a step it may cancel")
        self.assertFalse(self.cordoned())

    def test_a_drain_that_fails_as_the_cancel_comes_in_is_put_back_once_and_says_so(self):
        drain, in_the_drain, at_the_drain = self.fails_once_cancelled()
        with mock.patch.object(NODE_ACTIONS, "drain", drain):
            op = self.start()
            self.assertTrue(in_the_drain.wait(10), "the drain did not start")
            OPS.cancel(op, by="alice")
        self.assert_put_back_once_by_the_job(op, at_the_drain)

    def test_a_job_that_puts_back_and_ends_while_the_cancel_looks_is_not_put_back_again(self):
        # The job's worker puts the host back, answers the cancel and ends between the
        # cancel's read of the job and its look at whether the worker still runs. The drain
        # fails only once that read has been made: a busy machine could end the worker first.
        fails, in_the_drain, at_the_drain = self.fails_once_cancelled()
        read, opened, looked = OPS.stored, [], threading.Event()

        def drain(*args, **kwargs):
            try:
                return fails(*args, **kwargs)
            finally:
                looked.wait(10)

        def the_worker_ends_after_this_read():
            items = read()
            job = next((i for i in items if i["kind"] == "node-power"), None)
            if (threading.current_thread() is threading.main_thread() and not opened and job
                    and job["status"] == OPS.CANCELLING and "worker_stopped" not in job["ref"]):
                opened.append(job["id"])
                looked.set()
                self.until(lambda: job["id"] not in JOBS._POWER_RESUMING, "the worker to end")
            return items
        with mock.patch.object(NODE_ACTIONS, "drain", drain), mock.patch.object(OPS, "stored", the_worker_ends_after_this_read):
            op = self.start()
            self.addCleanup(looked.set)
            self.assertTrue(in_the_drain.wait(10), "the drain did not start")
            OPS.cancel(op, by="alice")
        self.assertEqual([op], opened, "the cancel read the job while its worker was still running")
        self.assert_put_back_once_by_the_job(op, at_the_drain)

    def test_maintenance_is_still_not_cancelled_while_its_host_is_prepared(self):
        op = self.start(action="maintenance")
        self.draining(op)
        self.assertFalse(self.public(op)["cancellable"])
        with self.assertRaises(ValueError):
            OPS.cancel(op, by="alice")
        self.assertTrue(self.cordoned())


class CancelRacingTheSend(Background):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(NODE_ACTIONS, "drain", lambda *a, **k: {"evicted": [], "skipped": []}))

    def test_a_cancel_between_the_last_check_and_the_send_wins_and_nothing_is_sent(self):
        answers = []

        def checked_then_cancelled(power_plan):
            # The recheck has passed; a person presses Cancel before the send's own step.
            op = next(i["id"] for i in OPS.stored() if i["kind"] == "node-power")
            pressed = threading.Thread(target=lambda: answers.append(OPS.cancel(op, by="alice")))
            pressed.start()
            self.until(lambda: self.job(op)["status"] == OPS.CANCELLING, "the cancel to be marked")
            self.addCleanup(pressed.join, 10)
        with mock.patch.object(POWER, "recheck_after_drain", checked_then_cancelled):
            op = self.start()
            self.until(lambda: self.job(op)["status"] == "cancelled", "the cancel to finish")
        self.assertEqual([], self.sent(), "the send's own step was refused, so no helper was started")
        self.assertFalse(self.cordoned())
        self.assertTrue(self.job(op)["message"].startswith("Cancelled. Nothing was sent."), self.job(op)["message"])

    def test_a_cancel_after_the_send_is_recorded_loses_and_the_restart_goes_on(self):
        refused = []
        send = LC.ksend

        def helper_sent(method, path, body=None, *args, **kwargs):
            if method == "POST" and path == HELPER:
                # The send's own step is recorded: a cancel now is too late.
                op = next(i["id"] for i in OPS.stored() if i["kind"] == "node-power")
                try:
                    OPS.cancel(op, by="alice")
                except ValueError as error:
                    refused.append(str(error))
            return send(method, path, body, *args, **kwargs)
        with mock.patch.object(LC, "ksend", helper_sent):
            op = self.start()
            self.until(lambda: self.job(op)["ref"].get("phase") == "observing", "the helper to start")
        self.assertEqual(1, len(self.sent()))
        self.assertEqual(1, len(refused), refused)
        self.assertIn("after it has been sent", refused[0])
        self.assertEqual("running", self.job(op)["status"])
        self.assertTrue(self.cordoned())


class CancelAnotherCopyRuns(Background):
    def test_a_copy_that_carried_the_job_on_stops_for_the_cancel_too(self):
        op = self.gone_mid_drain()
        self.enterContext(mock.patch.object(POWER, "WORKER_GONE", lambda pod, restarts=None: pod == "homestead-a"))
        self.enterContext(mock.patch.object(JOBS, "POD_NAME", "homestead-b"))
        self.assertTrue(JOBS.resume_power_job(self.job(op)))
        self.until(lambda: self.job(op)["ref"].get("worker") == "homestead-b", "the takeover")
        self.draining(op)
        OPS.cancel(op, by="alice")
        self.assertEqual("cancelled", self.job(op)["status"])
        self.until(lambda: op not in JOBS._POWER_RESUMING, "the second copy's worker to end")
        rounds = self.rounds
        time.sleep(0.1)
        self.assertEqual(rounds, self.rounds, "the second copy's drain stopped")
        self.assertFalse(self.cordoned())
        self.assertEqual([], self.sent())

    def test_a_cancel_pressed_again_after_one_that_did_not_finish_does_not_wait_for_a_stopped_worker(self):
        op = self.gone_mid_drain()
        self.enterContext(mock.patch.object(POWER, "WORKER_GONE", lambda pod, restarts=None: pod == "homestead-a"))
        self.enterContext(mock.patch.object(JOBS, "POD_NAME", "homestead-b"))
        JOBS.resume_power_job(self.job(op))
        self.until(lambda: self.job(op)["ref"].get("worker") == "homestead-b", "the takeover")
        self.draining(op)
        with mock.patch.object(OPS, "keep_cancel_ref", side_effect=OSError("store busy")), \
                self.assertRaisesRegex(ValueError, "store busy"):
            OPS.cancel(op, by="alice")
        self.until(lambda: op not in JOBS._POWER_RESUMING, "the stopped worker to end")
        self.assertEqual("running", self.job(op)["status"])
        # Pressed again on a third copy; the second, which stopped for the first cancel, is still alive.
        self.enterContext(mock.patch.object(JOBS, "POD_NAME", "homestead-c"))
        self.enterContext(mock.patch.object(POWER, "WORKER_GONE", lambda pod, restarts=None: False))
        pressed = threading.Thread(target=OPS.cancel, args=(op,), kwargs={"by": "alice"}, daemon=True)
        pressed.start()
        pressed.join(5)
        self.assertFalse(pressed.is_alive(), "the second cancel did not wait for a worker that had stopped")
        self.assertEqual("cancelled", self.job(op)["status"])
        self.assertFalse(self.cordoned())

    def test_with_no_copy_left_running_it_the_cancel_puts_the_host_back_itself(self):
        op = self.gone_mid_drain()
        self.enterContext(mock.patch.object(POWER, "WORKER_GONE", lambda pod, restarts=None: True))
        OPS.cancel(op, by="alice")
        item = self.job(op)
        self.assertEqual("cancelled", item["status"])
        self.assertFalse(self.cordoned())
        self.assertIn("The host was uncordoned", item["message"])

    def test_a_worker_alive_but_silent_for_half_an_hour_counts_as_stopped(self):
        op = self.gone_mid_drain()
        # Another copy, alive, named as the worker; its last step was recorded an hour ago.
        self.enterContext(mock.patch.object(POWER, "WORKER_GONE", lambda pod, restarts=None: False))
        self.enterContext(mock.patch.object(JOBS, "POD_NAME", "homestead-b"))
        with OPS._lock:
            items = OPS._read()
            next(i for i in items if i["id"] == op)["ref"]["phase_at"] = time.time() - 3600
            OPS._write(items)
        OPS.cancel(op, by="alice")
        self.assertEqual("cancelled", self.job(op)["status"])
        self.assertFalse(self.cordoned())


class CancelPutsLonghornsRuleBackFirst(Background):
    """A restart that relaxed Longhorn's restart policy for reviewed downtime puts it back
    before anything else, and a cancel never cuts that short."""

    def downtime(self, restore):
        fake = types.ModuleType("homestead_restart_downtime")
        fake.restore = restore
        self.enterContext(mock.patch.dict(sys.modules, {"homestead_restart_downtime": fake}))
        op = self.gone_mid_drain()
        with OPS._lock:
            items = OPS._read()
            ref = next(i for i in items if i["id"] == op)["ref"]
            ref["plan"] = {**ref["plan"], "downtime": {"disk": {"claim": "lab/win"}}}
            OPS._write(items)
        self.enterContext(mock.patch.object(POWER, "WORKER_GONE", lambda pod, restarts=None: True))
        return op

    def test_the_rule_goes_back_before_the_cordon_comes_off(self):
        order = []
        op = self.downtime(lambda read, send, plan, job: order.append(("restored", self.cordoned())))
        self.assertIn("Longhorn's restart policy is put back first", OPS.cancel_plan(op)["undo"])
        OPS.cancel(op, by="alice")
        self.assertEqual([("restored", True)], order, "put back once, while the host was still cordoned")
        self.assertEqual("cancelled", self.job(op)["status"])
        self.assertFalse(self.cordoned())

    def test_a_rule_that_cannot_be_put_back_yet_is_left_to_the_job_and_nothing_else_moves(self):
        def fails(read, send, plan, job):
            raise OSError("API unavailable")
        op = self.downtime(fails)
        with self.assertRaisesRegex(ValueError, "could not be put back yet"):
            OPS.cancel(op, by="alice")
        item = self.job(op)
        self.assertEqual("running", item["status"], "the job is not ended with the rule relaxed")
        self.assertEqual("restoring-policy", item["ref"]["phase"], "its resolver retries the rule, then the rest")
        self.assertTrue(self.cordoned(), "the cordon stays until the rule is back")
        self.assertFalse(self.public(op)["cancellable"], "putting the rule back is never cancelled")


if __name__ == "__main__":
    unittest.main()
