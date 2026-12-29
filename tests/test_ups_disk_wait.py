"""A power cut while a disk is formatted: the UPS rule's shutdown waits for the
disk change at most two minutes, then goes ahead (#1765).

End to end: the UPS loop's own round, the real rule and countdown record (in the
shared fake cluster), the real shutdown with its review, journal and coordinator
(over test_cluster_shutdown's in-memory API), the real job store and the real
per-host disk lock. Only the hosts and the UPS are made up.
"""
import contextlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import server  # noqa: F401  (binds homestead_cluster_server)
import homestead_cluster_server as CLUSTER
import homestead_cluster_shutdown as S
import homestead_disk_host_lock as HOST_LOCK
import homestead_hostrun as HOSTRUN
import homestead_operations as OPS
import homestead_ups as UPS
import homestead_ups_rule as RULE
import test_cluster_shutdown as TCS
from fakes import disk_change
from fakes.kube import Kube

RULE_ON = {"on": True, "after_minutes": 5, "runtime_below_minutes": 0}
STORE = "/api/v1/namespaces/lab/configmaps/homestead-ups"
WORDS = "Setting up /dev/sdb is running on node-1"


def host_helper(node="b", what="Setting up /dev/sdb", disk=True):
    """The pod a script runs in, as homestead_hostrun makes it: a disk change's,
    or with disk=False another holder's of the host's lock."""
    made = []

    def send(method, path, body=None, **_):
        if method == "POST" and path.endswith("/pods"):
            made.append(body)
            raise RuntimeError("only the pod is wanted")
    with HOST_LOCK.held(node, what, disk=disk) if what else contextlib.nullcontext(), \
            mock.patch.object(HOSTRUN, "ksend", send), mock.patch.object(HOSTRUN, "kget", lambda path: {"items": []}), \
            contextlib.suppress(RuntimeError):
        HOSTRUN.run(node, "true")
    [pod] = made
    pod["metadata"].update(uid="helper-uid")      # in the namespace hostrun makes it in
    pod["status"] = {"phase": "Running"}
    return pod


class Base(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(OPS, "DATA_DIR", self.enterContext(tempfile.TemporaryDirectory())))
        S.Shutdown._legacy_absent.clear()
        self.fake = TCS.Fake()
        self.fake.now = 1_000_000
        # What blocks it as server.py wires it: the real jobs and the real disk locks.
        wired = CLUSTER.cluster_shutdown()
        self.others = []
        self.fake.s.busy = lambda: list(self.others) + wired.busy()
        self.fake.s.disk_change = getattr(wired, "disk_change", None)
        self.fake.s.helpers = wired.helpers
        self.restart()
        self.addCleanup(UPS.reset)
        self.addCleanup(RULE.forget)
        self.kube = self.enterContext(Kube({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "homestead-ups", "namespace": "lab"},
                                            "data": {"ups.json": json.dumps({"host": "192.0.2.10", "port": 3493, "ups": "rack"}),
                                                     "rule.json": json.dumps(RULE_ON)}}))
        self.audit = []
        for name, value in (("_shutdown", lambda: self.fake.s), ("_reader", lambda: self.fake.s), ("_audit", self.audit.append)):
            self.enterContext(mock.patch.object(RULE, name, value))
        self.enterContext(mock.patch.object(UPS, "_share"))
        self.enterContext(mock.patch("homestead_alerts.withdraw"))

    def restart(self):
        """Homestead starts again, or another copy leads: nothing is left in memory."""
        UPS.reset()
        RULE.forget()

    def step(self, at, flags="OB", clock=0):
        """One UPS round, at seconds after the time limit."""
        mono = float(at + clock)
        return UPS.step(1_000_000 + at, leading=True, read=lambda cfg: UPS.reading({"ups.status": flags}),
                        beat=lambda *a, **k: None, clock=lambda: mono)["rule"]

    def steps(self, start, end, **kwargs):
        for at in range(start, end, 10):
            shown = self.step(at, **kwargs)
        return shown

    def record(self):
        return json.loads(self.kube.object(STORE)["data"]["countdown.json"])

    def started(self):
        return self.fake.s.state() is not None

    def coordinator(self):
        """The coordinator as its helper pod runs it (main): a Shutdown that knows
        only Homestead's namespace, and the rest from the saved plan."""
        s = S.Shutdown(self.fake.get, self.fake.send, "lab", "", "", clock=lambda: self.fake.now, sleep=self.fake.sleep)
        state = s.state()
        s.pod, s.image = state["plan"]["own"][1], state["plan"]["image"]
        return S.Coordinator(s, self.fake.journal["metadata"]["uid"], state["run"])


class WaitTests(Base):
    def test_it_waits_two_minutes_and_then_goes_ahead_and_its_record_names_the_disk_change(self):
        with disk_change.running():
            shown = self.steps(-300, 120)
            self.assertFalse(self.started())
            self.assertEqual(("held", "disk"), (shown["phase"], shown["hold"]))
            self.assertNotIn("started", self.record(), "a wait is no attempt: nothing marks the power cut")
            self.assertEqual("started", self.step(120)["phase"])
        state = self.fake.s.state()
        self.assertEqual(WORDS, state["disk_change"])
        self.assertEqual("ups", state["origin"]["by"])
        [job] = OPS.stored()
        self.assertEqual("cluster-shutdown", job["kind"])
        self.assertIn(WORDS, job["message"])
        self.assertIn(WORDS, self.fake.s.progress(job)[2], "and it stays said as the shutdown goes on")
        self.assertIn(WORDS, self.audit[-1]["detail"])

    def test_it_starts_as_soon_as_a_review_finds_the_disk_change_ended(self):
        with disk_change.running():
            self.steps(-300, 30)
            self.assertFalse(self.started())
        self.assertEqual("started", self.step(30)["phase"])
        self.assertNotIn("disk_change", self.fake.s.state())

    def test_a_second_disk_change_does_not_start_the_wait_again(self):
        with disk_change.running():
            self.steps(-300, 60)
        with disk_change.running("node-2", "Adding /mnt/data to Longhorn"):
            self.steps(60, 120)
            self.assertFalse(self.started())
            self.step(120)
        self.assertEqual("Adding /mnt/data to Longhorn is running on node-2", self.fake.s.state()["disk_change"])

    def test_a_restart_or_a_new_leader_during_the_wait_carries_on_from_it(self):
        with disk_change.running():
            self.steps(-300, 60)
            self.restart()
            self.steps(60, 120, clock=50_000)      # another process: its own monotonic clock
            self.assertFalse(self.started())
            self.assertEqual("started", self.step(120, clock=50_000)["phase"])

    def test_a_wait_whose_homestead_stopped_in_the_middle_of_the_script_ends_too(self):
        # The lock went with the process; the script's helper pod is still there.
        self.fake.pods.append(host_helper())
        shown = self.steps(-300, 120)
        self.assertEqual(("disk", False), (shown["hold"], self.started()))
        self.step(120)
        self.assertEqual("Setting up /dev/sdb is running on b", self.fake.s.state()["disk_change"])

    def test_low_battery_or_a_forced_shutdown_does_not_wait(self):
        for flags in ("OB LB", "OB FSD"):
            with self.subTest(flags=flags), disk_change.running():
                self.steps(-300, 0)
                self.assertEqual("started", self.step(0, flags=flags)["phase"])
                self.assertEqual(WORDS, self.fake.s.state()["disk_change"])
            self.doCleanups()
            self.setUp()

    def test_low_battery_during_the_wait_ends_it_at_that_reading(self):
        with disk_change.running():
            self.steps(-300, 20)
            self.assertFalse(self.started())
            self.assertEqual("started", self.step(20, flags="OB LB")["phase"])

    def test_low_battery_before_the_limit_still_starts_nothing(self):
        with disk_change.running():
            self.steps(-300, -10, flags="OB LB")
        self.assertFalse(self.started())

    def test_another_blocker_still_blocks_after_the_wait_and_is_counted_alone(self):
        self.others = ["Finish or recover job: Move app"]
        with disk_change.running():
            shown = self.steps(-300, 160)
            self.assertEqual(("blocked", 1, False), (shown["hold"], shown["blocker_count"], self.started()))
            self.others = []
            self.steps(160, 200)
        self.assertTrue(self.started(), "the wait ran meanwhile, so it is not waited again")

    def test_a_disk_lock_that_cannot_be_read_is_waited_for_and_never_for_good(self):
        def unread():
            raise OSError("stale handle")
        self.fake.s.disk_change = unread
        self.steps(-300, 120)
        self.assertFalse(self.started())
        self.step(120)
        self.assertEqual("Whether a disk change is running could not be read", self.fake.s.state()["disk_change"])

    def test_a_cancel_during_the_wait_holds(self):
        with disk_change.running():
            self.steps(-300, 60)
            RULE.cancel()
            self.assertEqual("cancelled", self.steps(60, 200)["hold"])
        self.assertFalse(self.started())

    def test_mains_back_during_the_wait_starts_nothing(self):
        with disk_change.running():
            self.steps(-300, 60)
            self.steps(60, 200, flags="OL")
        self.assertFalse(self.started())
        self.assertNotIn("disk_wait", self.record())

    def test_a_disk_change_that_starts_between_the_review_and_the_start_is_waited_for(self):
        review, ran = self.fake.s.review, []

        def reviewed(*args):
            plan = review(*args)
            if len(ran) == 2:
                self.enterContext(disk_change.running())     # after start()'s own review
            ran.append(1)
            return plan
        with mock.patch.object(self.fake.s, "review", reviewed):
            ran.append(1)
            shown = self.steps(-300, 10)
        self.assertEqual(("disk", False), (shown["hold"], self.started()))
        self.assertNotIn("started", self.record(), "refused before anything was written")
        self.steps(10, 130)
        self.assertTrue(self.started())

    def test_a_busy_job_store_at_the_start_is_tried_again_not_given_up_on(self):
        transaction, plans = OPS.transaction, []

        @contextlib.contextmanager
        def busy():
            if not plans:
                plans.append(1)
                raise TimeoutError("The shared job store is busy")
            with transaction() as tx:
                yield tx
        with mock.patch.object(OPS, "transaction", busy):
            shown = self.steps(-300, 10)
            self.assertEqual("blocked", shown["hold"])
            self.assertNotIn("started", self.record())
            self.steps(10, 40)
        self.assertTrue(self.started())


class OtherHoldersTests(Base):
    """Only a disk change is waited out. Anything else that holds a host's disk
    lock, such as an OS update's launch, blocks the shutdown as before."""
    LAUNCH = "The start of an OS update is running on b. Start this when it has finished."

    def test_an_os_updates_launch_is_never_passed_over(self):
        for flags in ("OB", "OB LB", "OB FSD"):
            with self.subTest(flags=flags), disk_change.running("b", "The start of an OS update", disk=False):
                shown = self.steps(-300, 400, flags=flags)
                self.assertEqual(("blocked", 1, False), (shown["hold"], shown["blocker_count"], self.started()))
                self.assertIn(self.LAUNCH, self.fake.s.review()["blockers"])
                self.assertEqual([], self.fake.s.review()["disk_blockers"])
            self.doCleanups()
            self.setUp()

    def test_its_helper_pod_is_not_marked_as_a_disk_change(self):
        helper = host_helper(what="The start of an OS update", disk=False)
        self.assertNotIn("annotations", helper["metadata"])
        self.fake.pods.append(helper)
        shown = self.steps(-300, 400, flags="OB LB")
        self.assertEqual(("blocked", False), (shown["hold"], self.started()))


class FailedDiskJobTests(Base):
    """A failed storage allocation not yet recovered keeps the shutdown from
    starting, as on dev. It is a named blocker, tried again every 30 s, and
    never makes the power cut's one start go to waste."""

    def allocation(self, phase):
        from fakes.job_store import put
        put(OPS, [{"id": "alloc-1", "kind": "disk-allocation", "title": "Give a disk's space to storage", "status": "failed",
                   "progress": 40, "message": "Growing stopped", "resource": {"kind": "Node", "name": "b"}, "href": "/nodes",
                   "started_at": "", "updated_at": "", "finished_at": "", "history": [], "ref": {"node": "b", "phase": phase}}])

    def test_it_is_named_and_retried_and_the_cut_is_not_given_up(self):
        self.allocation("growing")
        plan = self.fake.s.review()
        self.assertEqual(1, len(plan["blockers"]), plan["blockers"])
        self.assertIn("Finish disk preparation", plan["blockers"][0])
        shown = self.steps(-300, 200)
        self.assertEqual(("blocked", 1, False), (shown["hold"], shown["blocker_count"], self.started()))
        self.assertIsNone(self.fake.journal, "nothing was written")
        self.assertNotIn("started", self.record())
        self.allocation("complete")
        self.steps(200, 240)
        self.assertTrue(self.started())

    def test_a_person_is_refused_with_nothing_written(self):
        self.allocation("growing")
        plan = self.fake.s.review()
        with self.assertRaisesRegex(ValueError, "Finish disk preparation"):
            self.fake.s.start({"confirm": S.CONFIRM, "review_token": plan["review_token"]}, OPS)
        self.assertIsNone(self.fake.journal)


class GoingAheadTests(Base):
    """The shutdown that went ahead reaches the power handover past the disk change's helper."""

    def test_it_powers_off_with_the_helper_still_running(self):
        self.fake.pods.append(host_helper())
        self.steps(-300, 130)
        self.coordinator().execute()
        self.assertEqual("handoff", self.fake.s.state()["phase"], self.fake.s.state()["message"])
        self.assertFalse([c for c in self.fake.calls if "homestead-host-" in c[1]], "the helper is left to finish")

    def test_a_helper_that_ends_or_begins_before_the_drain_changes_nothing(self):
        for before, after in ((True, False), (False, True)):
            with self.subTest(before=before, after=after):
                helper = host_helper()
                self.fake.pods = [p for p in self.fake.pods if p["metadata"]["uid"] != "helper-uid"] + [helper] * before
                with disk_change.running("b"):
                    self.steps(-300, 130)
                self.fake.pods = [p for p in self.fake.pods if p["metadata"]["uid"] != "helper-uid"] + [helper] * after
                self.coordinator().execute()
                self.assertEqual("handoff", self.fake.s.state()["phase"], self.fake.s.state()["message"])
            self.doCleanups()
            self.setUp()

    def test_any_other_host_command_still_blocks_it(self):
        helper = host_helper(what="")
        self.fake.pods.append(helper)
        shown = self.steps(-300, 400)
        self.assertEqual(("blocked", False), (shown["hold"], self.started()))


class PersonTests(Base):
    """A shutdown a person starts stays refused while a disk change runs."""

    def ask(self):
        plan = self.fake.s.review()
        return self.fake.s.start({"confirm": S.CONFIRM, "review_token": plan["review_token"]}, OPS)

    def test_it_is_refused_however_long_the_disk_change_runs(self):
        with disk_change.running():
            for _ in range(3):
                self.fake.now += 600
                with self.assertRaisesRegex(ValueError, f"^{WORDS}. Start this when it has finished.$"):
                    self.ask()
        self.assertFalse(self.started())
        self.ask()
        self.assertNotIn("disk_change", self.fake.s.state())

    def test_the_lock_and_its_helper_are_one_blocker(self):
        self.fake.pods.append(host_helper())
        with disk_change.running("b"):
            self.assertEqual(["Setting up /dev/sdb is running on b. Start this when it has finished."],
                             self.fake.s.review()["blockers"])

    def test_a_disk_change_or_a_job_that_starts_after_the_review_refuses_it_before_anything_is_written(self):
        review = self.fake.s.review
        for late, words in ((lambda: self.enterContext(disk_change.running()), WORDS),
                            (lambda: self.others.append("Finish or recover job: Move app"), "Move app")):
            def reviewed(*args, late=late):
                plan = review(*args)
                late()
                return plan
            plan = review()
            with self.subTest(words=words), mock.patch.object(self.fake.s, "review", reviewed), \
                    self.assertRaisesRegex(ValueError, words):
                self.fake.s.start({"confirm": S.CONFIRM, "review_token": plan["review_token"]}, OPS)
            self.assertFalse(self.started())
            self.assertEqual([], OPS.stored())
            self.doCleanups()
            self.setUp()
            review = self.fake.s.review

    def test_a_person_cannot_ask_for_the_wait_to_be_over(self):
        with disk_change.running():
            plan = self.fake.s.review()
            with self.assertRaisesRegex(ValueError, WORDS):
                self.fake.s.start({"confirm": S.CONFIRM, "review_token": plan["review_token"], "past_disk_change": True,
                                   "origin": {"by": "ups", "past_disk_change": True}}, OPS)



class ApartMixin:
    """As a Helm install runs: Homestead in one namespace, its host helpers in
    the apps' namespace (the chart's workloadNamespace)."""

    def setUp(self):
        self.enterContext(mock.patch.object(HOSTRUN, "NS", "apps"))
        super().setUp()


class WaitApartTests(ApartMixin, WaitTests):
    pass


class GoingAheadApartTests(ApartMixin, GoingAheadTests):
    pass


class OtherHoldersApartTests(ApartMixin, OtherHoldersTests):
    pass


if __name__ == "__main__":
    unittest.main()
