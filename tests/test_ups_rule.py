"""The UPS shutdown rule: off by default; with it on, a power cut that reaches
its limit starts the same cluster shutdown as the Shut down cluster button.
Every doubt resolves to not starting. No test here reaches a real cluster or a
real shutdown: the shutdown is a stub, or the real Shutdown class over the
in-memory API of test_cluster_shutdown."""
import ast
import json
import os

import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import homestead_ups as UPS  # noqa: E402
import homestead_ups_rule as RULE  # noqa: E402
from fakes.kube import Kube  # noqa: E402

STORE = "/api/v1/namespaces/lab/configmaps/homestead-ups"
REAL_SHARE = UPS._share     # the stepped tests patch it; the viewer tests put it back
ON = {"on": True, "after_minutes": 5, "runtime_below_minutes": 15}
FP = RULE.fingerprint(ON)
WALL = 1_000_000.0          # the wall clock of the last counted reading in cut()
AT_LIMIT = "OB"             # after reach_limit(), the battery reading that reaches the time limit


def seen(state="battery", flags=("OB",), fresh=True, runtime=None, wall=WALL + 10, look=None):
    return {"state": state, "flags": list(flags), "fresh": fresh, "runtime": runtime, "wall": wall, "look": look}


def mem(streak=0, last=None, low=0, counted=("o", 7)):
    """This copy's memory: readings in a row, the last one's monotonic time, and
    which reading of which cut it last counted (cut() below is reading 7 of "o")."""
    return {"streak": streak, "last": last, "low": low, "counted": counted if streak else None}


def cut(seconds=0.0, **more):
    """A stored countdown: power cut "o", counted to `seconds`, its last counted
    reading the 7th, at WALL."""
    return {"outage": "o", "rule": FP, "seconds": seconds, "at": WALL, "seq": 7, **more}


def decide(s, rule=ON, countdown=None, memory=None, mono=100.0):
    return RULE.decide(s, rule, {} if countdown is None else countdown,
                       memory or mem(), mono, "new")


class Decide(unittest.TestCase):
    """The one pure function: every row of the brief's table."""

    def test_what_never_starts_anything(self):
        rows = [
            ("silence (unreachable)", seen("unreachable", (), fresh=False)),
            ("no status", seen("no-status", ("WAIT",), fresh=False)),
            ("unread settings", seen("unread", (), fresh=False)),
            ("starting", seen("starting", (), fresh=False)),
            ("standby", seen("standby", (), fresh=False)),
            ("a late battery reading", seen("battery", ("OB",), fresh=False)),
            ("a late battery reading with LB", seen("battery", ("LB", "OB"), fresh=False)),
            ("a late battery reading with FSD", seen("battery", ("FSD", "OB"), fresh=False)),
            ("mains", seen("mains", ("OL",))),
            ("mains while charging after a cut", seen("mains", ("LB", "OL"))),
            ("mains with FSD", seen("mains", ("FSD", "OL"))),
            ("FSD alone is no power state", seen("no-status", ("FSD",), fresh=False)),
            ("OL and OB together", seen("battery", ("OB", "OL"))),
            ("OL OB LB together", seen("battery", ("LB", "OB", "OL"))),
            ("a calibration on battery", seen("battery", ("CAL", "OB"))),
            ("a calibration on battery with LB", seen("battery", ("CAL", "LB", "OB"))),
            ("one battery reading, little runtime", seen("battery", ("OB",), runtime=30.0)),
        ]
        for name, s in rows:
            for memory in (mem(), mem(5, 90.0, low=3)):
                for countdown in ({}, cut(290.0)):
                    view, _, _ = decide(s, countdown=countdown, memory=memory)
                    if name == "one battery reading, little runtime" and memory["streak"]:
                        continue    # the second reading in a row: a real trigger, tested below
                    self.assertNotEqual(view["phase"], "start", (name, memory, countdown))

    def test_held_reasons(self):
        counting = cut(120.0)
        for s, hold in ((seen("battery", ("OB", "OL")), "ambiguous"),
                        (seen("battery", ("CAL", "OB")), "calibrating"),
                        (seen("battery", ("CAL", "LB", "OB")), "calibrating"),
                        (seen("unreachable", (), fresh=False), "silent"),
                        (seen("battery", ("OB",), fresh=False), "silent")):
            view, record, memory = decide(s, countdown=counting, memory=mem(3, 90.0))
            self.assertEqual((view["phase"], view["hold"]), ("held", hold), s)
            self.assertEqual(record, counting, "a hold never advances the count")
            self.assertEqual(memory, RULE.FORGOTTEN, "the next battery reading starts a new run of readings")

    def test_rule_off_or_unreadable_starts_nothing(self):
        view, record, _ = decide(seen("battery", ("FSD", "OB")), rule={**ON, "on": False}, countdown=cut(290.0))
        self.assertEqual((view["phase"], record), ("idle", {}))
        view, record, _ = decide(seen("battery", ("FSD", "OB")), rule=None, countdown=cut(290.0))
        self.assertEqual((view["phase"], view["hold"], record), ("held", "rule", {}))

    def test_an_unreadable_countdown_starts_nothing_and_writes_nothing(self):
        view, record, _ = RULE.decide(seen("battery", ("FSD", "OB")), ON, None, mem(3, 90.0), 100.0, "new")
        self.assertEqual((view["phase"], view["hold"], record), ("held", "store", None))

    def test_low_battery_and_a_forced_shutdown_never_start_it(self):
        # A UPS reports LB or FSD with a minute or two of battery left: too
        # late for a shutdown that can take 30. Only the two limits start it.
        for flags in (("LB", "OB"), ("FSD", "OB"), ("FSD", "LB", "OB")):
            record, memory = {}, mem()
            for n in range(10):             # 100 seconds of them, well short of the 5-minute limit
                view, record, memory = decide(seen("battery", flags, wall=WALL + 10 * n), countdown=record,
                                              memory=memory, mono=100.0 + 10 * n)
                self.assertEqual(view["phase"], "counting", (flags, n))
            self.assertEqual(record["seconds"], 90.0, flags)
            # They count as battery readings toward the time limit, as any other.
            view, record, _ = decide(seen("battery", flags, wall=WALL + 100), countdown={**record, "seconds": 290.0},
                                     memory=memory, mono=200.0)
            self.assertEqual((view["phase"], view["reason"]), ("start", "On battery for 5 minutes"), flags)

    def test_time_on_battery_at_its_threshold_and_one_round_before(self):
        view, record, _ = decide(seen(), countdown=cut(280.0), memory=mem(2, 90.0), mono=99.0)
        self.assertEqual((view["phase"], record["seconds"]), ("counting", 289.0))
        self.assertEqual(view["left"], 11.0)
        view, record, _ = decide(seen(), countdown=cut(290.0), memory=mem(2, 90.0), mono=100.0)
        self.assertEqual((view["phase"], record["seconds"]), ("start", 300.0))
        self.assertEqual(view["reason"], "On battery for 5 minutes")

    def test_the_runtime_limit_is_off_by_default(self):
        self.assertEqual(RULE.RULE_DEFAULTS["runtime_below_minutes"], 0)
        off = {**RULE.RULE_DEFAULTS, "on": True}
        view, _, _ = RULE.decide(seen(runtime=1.0), off, {**cut(100.0), "rule": RULE.fingerprint(off)},
                                 mem(5, 90.0, low=5), 100.0, "new")
        self.assertEqual(view["phase"], "counting")

    def test_runtime_below_its_limit_needs_a_minute_counted_and_two_readings_below(self):
        low = 15 * 60 - 1
        self.assertEqual(decide(seen(runtime=low))[0]["phase"], "counting", "one reading is not enough")
        # Two readings below, but under a minute counted: a blip, not a power cut.
        view, _, _ = decide(seen(runtime=low), countdown=cut(40.0), memory=mem(1, 90.0, low=1))
        self.assertEqual(view["phase"], "counting", "40 + 10 seconds counted is under a minute")
        view, _, _ = decide(seen(runtime=low), countdown=cut(50.0), memory=mem(1, 90.0, low=1))
        self.assertEqual(view["phase"], "start", "a minute counted and two readings below")
        self.assertIn("runtime", view["reason"])
        # A minute counted, but the reading before was not below.
        view, _, _ = decide(seen(runtime=low), countdown=cut(100.0), memory=mem(1, 90.0, low=0))
        self.assertEqual(view["phase"], "counting")
        at = decide(seen(runtime=15 * 60.0), countdown=cut(100.0), memory=mem(1, 90.0, low=1))
        self.assertEqual(at[0]["phase"], "counting", "at the limit is not below it")
        for runtime in (None, 0, 0.0, float("nan"), float("inf"), "12", True, -5.0):
            view, _, memory = decide(seen(runtime=runtime), countdown=cut(100.0), memory=mem(1, 90.0, low=1))
            self.assertEqual((view["phase"], memory["low"]), ("counting", 0), runtime)
        off = {**ON, "runtime_below_minutes": 0}
        view, _, _ = RULE.decide(seen(runtime=1.0), off, {**cut(100.0), "rule": RULE.fingerprint(off)},
                                 mem(1, 90.0, low=1), 100.0, "new")
        self.assertEqual(view["phase"], "counting", "0 turns the runtime limit off")

    def test_a_runtime_of_zero_on_battery_is_not_reported(self):
        self.assertIsNone(RULE.usable_runtime(0))
        self.assertIsNone(RULE.usable_runtime(0.0))
        self.assertEqual(RULE.usable_runtime(600), 600.0)

    def test_the_count_is_battery_seconds_between_readings_in_a_row_capped(self):
        _, rec2, m = decide(seen(), countdown=cut(0.0), memory=mem(1, 0.0), mono=10.0)
        self.assertEqual((rec2["seconds"], m["streak"], m["last"], m["counted"]), (10.0, 2, 10.0, ("o", 8)))
        # A round that took long adds at most MAX_STEP: never jumps ahead.
        _, rec3, _ = decide(seen(), countdown=rec2, memory=m, mono=10.0 + 3 * 3600)
        self.assertEqual(rec3["seconds"], 10.0 + RULE.MAX_STEP)
        # The first reading after a gap in readings adds nothing.
        _, rec4, _ = decide(seen(), countdown=rec3, memory=mem(), mono=50000.0)
        self.assertEqual(rec4["seconds"], rec3["seconds"])

    def test_a_reading_another_copy_counted_since_adds_nothing_here(self):
        # This copy last counted reading 5; the record is at 7: another copy counted in between.
        _, record, _ = decide(seen(), countdown=cut(100.0), memory=mem(3, 90.0, counted=("o", 5)))
        self.assertEqual(record["seconds"], 100.0)

    def test_mains_clears_everything_and_a_new_cut_counts_again(self):
        for stored in (cut(200.0), {"outage": "o", "cancelled": True, "at": WALL},
                       {"outage": "o", "started": "a1", "at": WALL}):
            view, record, _ = decide(seen("mains", ("OL",)), countdown=stored)
            self.assertEqual((view["phase"], record), ("idle", {}))
        view, record, _ = decide(seen(), countdown={})
        self.assertEqual((view["phase"], record),
                         ("counting", {"outage": "new", "rule": FP, "seconds": 0.0, "seq": 1, "at": WALL + 10}))

    def test_a_late_mains_reading_clears_nothing(self):
        stored = cut(200.0)
        view, record, _ = decide(seen("mains", ("OL",), fresh=False), countdown=stored)
        self.assertEqual((view["phase"], record), ("held", stored))

    def test_cancelled_and_started_hold_for_the_rest_of_the_cut(self):
        for stored, hold in (({"outage": "o", "cancelled": True, "at": WALL, "seq": 7}, "cancelled"),
                             ({"outage": "o", "started": "a1", "at": WALL, "seq": 7}, "started")):
            for flags in (("OB",), ("LB", "OB"), ("FSD", "OB")):
                view, record, _ = decide(seen("battery", flags), countdown=stored, memory=mem(9, 90.0))
                self.assertEqual((view["phase"], view["hold"], record["outage"]), ("held", hold, "o"), flags)
                self.assertEqual(record.get("started"), stored.get("started"))

    def test_a_long_cut_with_a_cancel_never_looks_like_a_gap(self):
        # Its battery readings keep the cut's last reading fresh, an hour long.
        stored = {"outage": "o", "cancelled": True, "at": WALL, "seq": 7}
        memory = mem(1, 0.0)
        for n in range(1, 361):
            view, stored, memory = decide(seen(wall=WALL + 10 * n), countdown=stored, memory=memory, mono=10.0 * n)
        self.assertEqual((view["hold"], stored["outage"], stored["at"]), ("cancelled", "o", WALL + 3600))

    def test_a_rule_changed_mid_cut_counts_again_from_then(self):
        changed = {**ON, "after_minutes": 6}
        view, record, _ = RULE.decide(seen(), changed, cut(280.0), mem(3, 90.0), 100.0, "new")
        self.assertEqual((view["phase"], record["outage"], record["rule"], record["seconds"]),
                         ("counting", "o", RULE.fingerprint(changed), 0.0))

    def test_turning_the_rule_off_keeps_only_started_or_cancelled(self):
        off = {**ON, "on": False}
        marked = {"outage": "o", "started": "a", "at": WALL, "seq": 7}
        self.assertEqual(decide(seen(), rule=off, countdown=marked)[1], marked)
        self.assertEqual(decide(seen(), rule=off, countdown=cut(9.0))[1], {})

    def test_no_ups_clears_the_countdown(self):
        view, record, _ = decide(seen("off", (), fresh=False), countdown={"outage": "o", "started": "a"})
        self.assertEqual((view["phase"], record), ("idle", {}))

    def test_unreadable_ups_settings_keep_the_cancel_and_started_marks(self):
        for marks in ({"outage": "o", "started": "a", "at": WALL}, {"outage": "o", "cancelled": True, "at": WALL}):
            view, record, _ = decide(seen("unread", (), fresh=False), countdown=marks)
            self.assertEqual((view["phase"], record), ("idle", marks))
        self.assertEqual(decide(seen("unread", (), fresh=False), countdown=cut(100.0))[1], {})

    # -- a gap in readings ends a power cut (GAP) ------------------------------
    def test_a_count_held_for_three_hours_starts_a_new_cut_not_a_shutdown(self):
        # 4:50 counted, then no reading for 3 hours (mains may have come and gone unseen).
        view, record, _ = decide(seen(wall=WALL + 3 * 3600), countdown=cut(290.0), memory=mem())
        self.assertEqual((view["phase"], record["outage"], record["seconds"]), ("counting", "new", 0.0))
        view, record, _ = decide(seen(wall=WALL + 3 * 3600 + 10), countdown=record,
                                 memory=mem(1, 100.0, counted=("new", 1)), mono=110.0)
        self.assertEqual((view["phase"], record["seconds"]), ("counting", 10.0))

    def test_a_short_gap_continues_the_cut(self):
        view, record, _ = decide(seen(wall=WALL + 120), countdown=cut(290.0), memory=mem())
        self.assertEqual((view["phase"], record["outage"], record["seconds"]), ("counting", "o", 290.0))
        view, record, _ = decide(seen(wall=WALL + 130), countdown=record, memory=mem(1, 100.0, counted=("o", 8)),
                                 mono=110.0)
        self.assertEqual((view["phase"], record["seconds"]), ("start", 300.0))

    def test_no_gap_ends_a_cancel_or_a_started_mark(self):
        # Only a fresh mains reading does (or a started shutdown that was spent).
        for marks, hold in (({"outage": "o", "cancelled": True, "at": WALL, "seq": 3}, "cancelled"),
                            ({"outage": "o", "started": "a", "at": WALL, "seq": 3}, "unstarted")):
            for gap in (RULE.GAP + 1, 3 * 3600, -3600):
                view, record, _ = decide(seen(("battery"), ("FSD", "OB"), wall=WALL + gap, look="none"),
                                         countdown=marks, memory=mem(9, 90.0))
                self.assertEqual((view["phase"], view["hold"], record["outage"]), ("held", hold, "o"), (marks, gap))
                self.assertEqual((record.get("started"), record.get("cancelled")),
                                 (marks.get("started"), marks.get("cancelled")))

    def test_a_clock_that_went_back_or_an_unusable_time_is_a_gap(self):
        for at, wall in ((WALL, WALL - RULE.CLOCK_SLACK - 1), (None, WALL), ("x", WALL), (WALL, float("nan"))):
            _, record, _ = decide(seen(wall=wall), countdown={**cut(290.0), "at": at})
            self.assertEqual((record["outage"], record["seconds"]), ("new", 0.0), (at, wall))
        _, record, _ = decide(seen(wall=WALL - RULE.CLOCK_SLACK), countdown=cut(290.0))
        self.assertEqual(record["outage"], "o", "a clock a little behind is not a gap")

    # -- the started mark and its shutdown (the journal look) --------------------
    def test_a_started_mark_whose_shutdown_ran_and_was_released_is_spent(self):
        view, record, _ = decide(seen(look="spent"), countdown={"outage": "o", "started": "a", "at": WALL, "seq": 7})
        self.assertEqual((view["phase"], record["outage"]), ("counting", "new"))

    def test_a_started_mark_with_no_shutdown_behind_it_is_said_and_never_retried(self):
        marked = {"outage": "o", "started": "a", "at": WALL, "seq": 7}
        for flags in (("OB",), ("FSD", "OB"), ("LB", "OB")):
            view, record, _ = decide(seen("battery", flags, look="none"), countdown=marked, memory=mem(9, 90.0))
            self.assertEqual((view["phase"], view["hold"]), ("held", "unstarted"), flags)
            self.assertEqual(view["reason"], "The UPS rule could not shut the cluster down in this power cut. "
                                             "Shut it down by hand")
            self.assertEqual((record["outage"], record["started"]), ("o", "a"))

    def test_while_its_shutdown_runs_the_started_mark_is_kept_as_it_is(self):
        marked = {"outage": "o", "started": "a", "at": WALL, "seq": 7}
        for look in ("running", None):
            view, record, _ = decide(seen(wall=WALL + 3 * 3600, look=look), countdown=marked, memory=mem(9, 90.0))
            self.assertEqual((view["hold"], record), ("started", marked), look)

    def test_decide_is_pure(self):
        tree = ast.parse(open(RULE.__file__, encoding="utf-8").read())
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "decide")
        names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)} | \
                {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute)}
        for impure in ("KUBE", "time", "uuid", "open", "UPS", "STATUS", "_memory", "print", "monotonic"):
            self.assertNotIn(impure, names)


class Stub:
    """The shutdown as the rule sees it: review(), start(), state(), and read()
    for the journal's own record (its state, the power handover's commit and a
    cancel, as homestead_cluster_shutdown keeps them)."""

    def __init__(self, ready=True, blockers=(), refuse=None, journal=None):
        self.plan = {"ready": ready, "blockers": list(blockers), "review_token": "t1"}
        self.refuse, self.journal = refuse, journal
        self.calls, self.reviews, self.on_start = [], 0, None
        self.committed = self.cancelled = False
        self.reads = 0

    def __call__(self, review=False):
        return self

    def state(self):
        return self.journal

    def read(self):
        self.reads += 1
        journal = self.state()
        if journal is None:
            return None
        data = {"state": json.dumps(journal)}
        if self.committed:
            data["commit"] = json.dumps({"run": "r"})
        if self.cancelled:
            data["cancel"] = "true"
        return {"kind": "Secret", "data": data}

    def review(self):
        self.reviews += 1
        return dict(self.plan)

    def start(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.on_start:
            self.on_start()
        if self.refuse:
            raise self.refuse
        self.journal = {"phase": "draining", "progress": 25, "origin": kwargs.get("origin")}
        return {"operation": {"id": "job"}, "state": self.journal}


def configmap(rule=ON, countdown=None, host="192.0.2.10"):
    data = {"ups.json": json.dumps({"host": host, "port": 3493, "ups": "rack"})}
    if rule is not None:
        data["rule.json"] = rule if isinstance(rule, str) else json.dumps(rule)
    if countdown is not None:
        data["countdown.json"] = countdown if isinstance(countdown, str) else json.dumps(countdown)
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "homestead-ups", "namespace": "lab"}, "data": data}


class Stepped(unittest.TestCase):
    """The rule through the UPS loop's step(), with the shared fake API for the
    ConfigMap and a stub shutdown."""

    def setUp(self):
        UPS.reset()
        RULE.forget()
        self.addCleanup(UPS.reset)
        self.addCleanup(RULE.forget)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(UPS, "_share").start()
        self.audit = mock.patch.object(RULE, "_audit").start()
        self.ops = mock.Mock(name="OPS")
        mock.patch.object(RULE, "_ops", return_value=self.ops).start()
        self.stub = Stub()
        mock.patch.object(RULE, "_shutdown", side_effect=lambda: self.stub).start()
        mock.patch.object(RULE, "_reader", side_effect=lambda: self.stub).start()
        self.withdraw = mock.patch("homestead_alerts.withdraw").start()

    def kube(self, **kw):
        kube = Kube(configmap(**kw))
        self.enterContext(kube)
        return kube

    def step(self, mono, status="OB", runtime=None, now=None, fail=False, leading=True):
        values = {"ups.status": status}
        if runtime is not None:
            values["battery.runtime"] = str(runtime)

        def read(cfg):
            if fail:
                raise OSError("no answer")
            return UPS.reading(values)
        ticks = iter([mono, mono])
        return UPS.step(1_000_000 + mono if now is None else now, leading=leading, read=read,
                        beat=lambda *a, **k: None, clock=lambda: next(ticks))

    def reach_limit(self, at, minutes=5):
        """Battery readings every 10 seconds up to just before `at`, so the
        battery reading at `at` reaches the time limit and starts the shutdown."""
        for mono in range(int(at) - minutes * 60, int(at), 10):
            self.step(float(mono))

    def stored(self, kube, key="countdown.json"):
        text = (kube.object(STORE)["data"] or {}).get(key)
        return json.loads(text) if text is not None else None

    def starts(self):
        return len(self.stub.calls)

    # -- the outage clock --------------------------------------------------
    def test_counts_to_the_limit_and_starts_once_with_the_buttons_call(self):
        kube = self.kube()
        for mono in range(0, 300, 10):
            status = self.step(float(mono))
            self.assertEqual(status["rule"]["phase"], "counting", mono)
        self.assertEqual(self.starts(), 0)
        status = self.step(300.0)
        self.assertEqual(self.starts(), 1)
        outage = self.stored(kube)["outage"]
        self.assertEqual(self.stub.calls, [(({"confirm": "SHUT DOWN CLUSTER", "review_token": "t1"}, self.ops),
                                            {"origin": {"by": "ups", "outage": outage}})])
        self.assertEqual(status["rule"]["phase"], "started")
        for mono in range(310, 400, 10):
            self.step(float(mono), status=AT_LIMIT)
        self.assertEqual(self.starts(), 1, "never twice in one power cut")
        [line] = [c.args[0] for c in self.audit.call_args_list]
        self.assertEqual({k: line[k] for k in ("via", "user", "event", "method", "path")},
                         {"via": "leader", "user": "homestead", "event": "ups-shutdown", "method": "POST",
                          "path": "/api/cluster/shutdown"})
        self.assertIn("started by the UPS rule", line["detail"])

    def test_gaps_hold_the_count_and_never_restart_it(self):
        kube = self.kube()
        mono = 0.0
        # An intermittent link: two readings, a failed read, again and again.
        for _ in range(20):
            self.step(mono)
            self.step(mono + 10)
            self.step(mono + 20, fail=True)
            mono += 30
        seconds = self.stored(kube)["seconds"]
        self.assertEqual(seconds, 200.0, "10 s counted per pair of readings in a row, kept across every gap")
        self.assertEqual(self.starts(), 0)
        for _ in range(11):     # the first after a gap adds nothing, then 10 s each
            self.step(mono)
            mono += 10
        self.assertEqual(self.starts(), 1, "it reaches the limit in the end")

    def test_a_new_leader_continues_from_the_stored_count_never_ahead(self):
        kube = self.kube()
        for mono in range(0, 200, 10):
            self.step(float(mono))
        self.assertEqual(self.stored(kube)["seconds"], 190.0)
        UPS.reset()                  # another copy takes the lead: no memory of this one
        RULE.forget()
        # Its own monotonic clock reads quite differently; the wall clock goes on.
        self.step(5000.0, now=1_000_200)        # its first reading adds nothing
        self.assertEqual(self.stored(kube)["seconds"], 190.0)
        self.step(5010.0, now=1_000_210)
        self.assertEqual(self.stored(kube)["seconds"], 200.0)
        self.assertEqual(self.starts(), 0)

    def test_the_wall_clock_jumping_never_adds_time_it_only_counts_again(self):
        kube = self.kube()
        for n in range(10):
            self.step(10.0 * n, now=1000 + 10 * n)
        self.assertEqual(self.stored(kube)["seconds"], 90.0)
        first = self.stored(kube)["outage"]
        self.step(100.0, now=1100 + 3 * 3600)     # NTP steps 3 h forward: a gap, so a new count
        self.assertEqual((self.stored(kube)["seconds"], self.stored(kube)["outage"] != first), (0.0, True))
        self.step(110.0, now=1110 + 3 * 3600)
        self.step(120.0, now=1120 - 3 * 3600)     # and 6 h back: a gap again
        self.assertEqual(self.stored(kube)["seconds"], 0.0)
        self.assertEqual(self.starts(), 0)

    def test_a_restart_continues_the_same_outage(self):
        kube = self.kube(countdown={"outage": "cut-1", "rule": FP, "seconds": 250.0, "at": 1_000_000 - 20, "seq": 25})
        RULE.forget()
        UPS.reset()
        self.step(0.0)
        self.step(10.0)
        self.assertEqual(self.stored(kube), {"outage": "cut-1", "rule": FP, "seconds": 260.0, "at": 1_000_010, "seq": 27})

    def test_a_count_held_for_three_hours_then_a_fresh_pair_is_a_new_cut_and_starts_nothing(self):
        kube = self.kube()
        for mono in range(0, 300, 10):          # 4:50 counted
            self.step(float(mono))
        first = self.stored(kube)
        self.assertEqual(first["seconds"], 290.0)
        for mono in range(300, 300 + 3 * 3600, 10):     # three hours without a reading
            self.step(float(mono), fail=True)
        for mono in (300.0 + 3 * 3600, 310.0 + 3 * 3600):
            status = self.step(mono)
        self.assertEqual(self.starts(), 0)
        self.assertEqual(status["rule"]["phase"], "counting")
        self.assertNotEqual(self.stored(kube)["outage"], first["outage"])
        self.assertEqual(self.stored(kube)["seconds"], 10.0)

    def test_a_two_minute_gap_continues_the_cut(self):
        kube = self.kube()
        for mono in range(0, 290, 10):          # 4:40 counted
            self.step(float(mono))
        first = self.stored(kube)
        for mono in range(290, 410, 10):        # two minutes without a reading
            self.step(float(mono), fail=True)
        self.step(410.0)
        self.assertEqual((self.stored(kube)["outage"], self.stored(kube)["seconds"]), (first["outage"], 280.0))
        self.step(420.0)
        self.step(430.0)
        self.assertEqual(self.starts(), 1, "the count went on to the limit")

    def test_a_short_blip_with_a_low_runtime_starts_nothing(self):
        # A UPS whose normal runtime (10 minutes) is under the runtime limit (15):
        # a 15-second blip on battery is two readings below it.
        self.kube()
        for mono, status in ((0.0, "OL"), (10.0, "OB"), (20.0, "OB"), (30.0, "OL"), (40.0, "OL")):
            self.step(mono, status=status, runtime=600)
        self.assertEqual(self.starts(), 0)

    def test_a_low_runtime_starts_after_a_minute_on_battery(self):
        self.kube()
        for mono in range(0, 60, 10):
            self.step(float(mono), runtime=600)
        self.assertEqual(self.starts(), 0)
        self.step(60.0, runtime=600)
        self.assertEqual(self.starts(), 1)
        self.assertIn("runtime", self.audit.call_args.args[0]["detail"])

    def test_low_battery_and_forced_shutdown_readings_start_nothing_before_the_time_limit(self):
        self.kube()
        for mono in range(0, 300, 10):
            status = self.step(float(mono), status="OB LB" if mono % 20 else "OB FSD")
            self.assertEqual(status["rule"]["phase"], "counting", mono)
        self.assertEqual(self.starts(), 0)
        status = self.step(300.0, status="OB LB FSD")
        self.assertEqual(self.starts(), 1, "the time limit starts it")
        self.assertIn("On battery for 5 minutes", self.audit.call_args.args[0]["detail"])

    def test_a_rule_changed_mid_outage_counts_again(self):
        kube = self.kube()
        for mono in range(0, 200, 10):
            self.step(float(mono))
        RULE.save_rule({"on": True, "after_minutes": 4})
        self.step(200.0)
        self.assertEqual(self.stored(kube)["seconds"], 0.0)
        self.step(210.0)
        self.assertEqual(self.stored(kube)["seconds"], 10.0)

    # -- silence during a countdown -----------------------------------------
    def test_silence_holds_the_countdown_and_raises_the_alert(self):
        kube = self.kube()
        for mono in range(0, 100, 10):
            self.step(float(mono))
        before = self.stored(kube)
        for mono in range(100, 340, 10):        # four minutes: under GAP, so the same power cut
            status = self.step(float(mono), fail=True)
        self.assertEqual(self.stored(kube), before, "nothing advances while the UPS is silent")
        self.assertEqual(self.starts(), 0)
        self.assertEqual((status["rule"]["phase"], status["rule"]["hold"]), ("held", "silent"))
        held = [f for f in UPS.alert_facts(now=1_000_340) if f.get("key") == "ups:countdown-held"]
        self.assertEqual(len(held), 1)
        self.assertEqual((held[0]["severity"], held[0]["urgent"]), ("critical", True))
        self.assertIn("cannot be read", held[0]["title"])
        # Readings come back on battery: the count goes on from where it was.
        self.step(340.0)
        self.step(350.0)
        self.assertEqual(self.stored(kube)["seconds"], before["seconds"] + 10.0)
        self.assertEqual(self.stored(kube)["outage"], before["outage"])

    def test_silence_then_mains_cancels_the_countdown(self):
        kube = self.kube()
        for mono in range(0, 100, 10):
            self.step(float(mono))
        for mono in range(100, 200, 10):
            self.step(float(mono), fail=True)
        status = self.step(200.0, status="OL")
        self.assertEqual((self.stored(kube), status["rule"]["phase"]), ({}, "idle"))
        self.assertEqual([f for f in UPS.alert_facts(now=1_000_200) if "key" in f], [])

    def test_one_or_two_failed_reads_hold_without_the_alert_yet(self):
        self.kube()
        for mono in range(0, 100, 10):
            self.step(float(mono))
        self.step(100.0, fail=True)
        self.assertEqual(UPS.STATUS["rule"]["hold"], "silent")
        self.assertFalse([f for f in UPS.alert_facts(now=1_000_100) if f.get("key") == "ups:countdown-held"])

    def test_a_late_reading_during_a_countdown_raises_the_alert_at_the_look(self):
        self.kube()
        for mono in range(0, 100, 10):
            self.step(float(mono))
        # The loop hangs: no round runs; the alert loop still looks.
        facts = UPS.alert_facts(now=1_000_090 + 120)
        self.assertEqual([f["key"] for f in facts if f.get("key") == "ups:countdown-held"], ["ups:countdown-held"])

    def test_the_countdown_is_in_the_battery_alert(self):
        self.kube()
        for mono in range(0, 70, 10):
            self.step(float(mono))
        [battery] = [f for f in UPS.alert_facts(now=1_000_060) if f.get("key") == "ups:on-battery"]
        self.assertIn("The cluster shutdown starts in about 4 minutes unless power returns.", battery["body"])
        self.assertLessEqual(len(battery["body"]), 240)

    # -- blocked review -----------------------------------------------------
    def test_a_blocked_plan_starts_nothing_names_its_blockers_and_is_reviewed_every_30_seconds(self):
        self.kube()
        self.stub = Stub(ready=False, blockers=["Finish or recover job: Move app", "Every host must be Ready with a verified identity and boot ID"])
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.assertEqual((self.starts(), self.stub.reviews), (0, 1))
        for mono in (10.0, 20.0):
            self.step(mono, status=AT_LIMIT)
        self.assertEqual(self.stub.reviews, 1, "not every round")
        status = self.step(30.0, status=AT_LIMIT)
        self.assertEqual((self.stub.reviews, self.starts()), (2, 0))
        self.assertEqual(status["rule"]["blocker_count"], 2)
        [blocked] = [f for f in UPS.alert_facts(now=1_000_030) if f.get("key") == "ups:shutdown-blocked"]
        self.assertEqual((blocked["severity"], blocked["urgent"], blocked["category"]), ("critical", True, "outage"))
        self.assertTrue(blocked["body"].startswith("The cluster shutdown is blocked by 2 checks."), blocked["body"])
        self.assertIn("never forces", blocked["body"])
        self.assertLessEqual(len(blocked["body"]), 240)
        # Unblocked while the cut goes on: it starts, with the button's call.
        self.stub.plan.update(ready=True, blockers=[])
        self.step(40.0, status=AT_LIMIT)
        self.assertEqual(self.starts(), 0, "the next review is due at 60 s")
        self.step(60.0, status=AT_LIMIT)
        self.assertEqual(self.starts(), 1)
        args, kwargs = self.stub.calls[0]
        self.assertEqual(args[0], {"confirm": "SHUT DOWN CLUSTER", "review_token": "t1"})
        self.assertEqual(set(kwargs), {"origin"})

    def test_a_blocked_plan_then_mains_starts_nothing(self):
        self.kube()
        self.stub = Stub(ready=False, blockers=["Host node-a is not ready"])
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.stub.plan.update(ready=True, blockers=[])
        self.step(10.0, status="OL")
        self.step(40.0, status="OL")
        self.assertEqual(self.starts(), 0)

    def test_a_plan_that_changed_since_the_review_is_reviewed_again_not_started_on_it(self):
        kube = self.kube()
        self.stub.refuse = ValueError("The effect on the cluster changed. Review the shutdown again.")
        # The plan moved between the rule's review and start()'s own: a new token.
        self.stub.on_start = lambda: self.stub.plan.update(review_token="t2")
        self.reach_limit(0.0)
        status = self.step(0.0, status=AT_LIMIT)
        self.assertEqual(self.starts(), 1)
        self.assertEqual((status["rule"]["hold"], status["rule"]["blocker_count"]), ("changed", 0))
        self.assertEqual(status["rule"]["reason"], "The plan changed. Homestead reviews it again in 30 seconds")
        self.assertNotIn("started", self.stored(kube), "nothing was started, so the mark is taken back")
        keys = [f.get("key") for f in UPS.alert_facts(now=1_000_000)]
        self.assertNotIn("ups:shutdown-blocked", keys, "a changed plan is not a blocker")
        self.stub.refuse = self.stub.on_start = None
        self.step(10.0, status=AT_LIMIT)
        self.assertEqual(self.starts(), 1, "reviewed again 30 s later, not at once")
        self.step(30.0, status=AT_LIMIT)
        self.assertEqual(self.starts(), 2)
        self.assertEqual(self.stub.calls[1][0][0]["review_token"], "t2")

    def test_a_start_refused_with_the_same_plan_is_one_blocking_check(self):
        kube = self.kube()
        self.stub.refuse = ValueError("A shutdown already exists. Check it before trying again.")
        self.reach_limit(0.0)
        status = self.step(0.0, status=AT_LIMIT)
        self.assertEqual((status["rule"]["hold"], status["rule"]["blocker_count"]), ("blocked", 1))
        self.assertNotIn("started", self.stored(kube))

    # -- at most once -------------------------------------------------------
    def test_the_mark_is_stored_before_start_so_a_second_caller_sees_it(self):
        kube = self.kube()
        seen_inside = []

        def second_leader():
            # While the first start is still running, another copy takes a round.
            seen_inside.append(self.stored(kube).get("started"))
            memory = (dict(RULE._memory), dict(RULE._review))
            RULE.forget()
            RULE.rule_round(1_000_000, 500.0, fresh=True, still_leading=lambda: True,
                            store={"cm": kube.object(STORE), "ok": True})
            RULE._memory.update(memory[0])
            RULE._review.update(memory[1])
        self.stub.on_start = second_leader
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.assertTrue(seen_inside[0], "the mark was stored before start was called")
        self.assertEqual(self.starts(), 1)

    def test_two_leaders_racing_for_the_mark_start_once(self):
        kube = self.kube(countdown={"outage": "cut-2", "rule": FP, "seconds": 0.0})
        raced = []

        # The other copy's mark lands between this copy's read and its write.
        def other(method, path, body):
            stored = json.loads(body["data"].get("countdown.json") or "{}")
            if "started" in stored and not raced:
                raced.append(True)
                current = kube._objects[kube._key(kube._parse(STORE))]
                current["data"]["countdown.json"] = json.dumps({**stored, "started": "other"})
                current["metadata"]["resourceVersion"] = str(int(current["metadata"]["resourceVersion"]) + 7)
            return None
        kube.react("PUT", STORE, other)
        self.reach_limit(0.0)
        status = self.step(0.0, status=AT_LIMIT)
        self.assertEqual(raced, [True])
        self.assertEqual(self.starts(), 0, "the other copy marked it first")
        self.assertEqual(self.stored(kube)["started"], "other")
        self.assertEqual(status["rule"]["hold"], "started")

    def test_a_restart_right_after_start_does_not_start_again(self):
        kube = self.kube()
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.assertEqual(self.starts(), 1)
        UPS.reset()
        RULE.forget()
        self.stub.journal = None            # even a journal that cannot show it
        for mono in range(20, 400, 10):
            self.step(float(mono), status=AT_LIMIT)
        self.assertEqual(self.starts(), 1)
        self.assertTrue(self.stored(kube)["started"])

    def test_a_start_that_raises_after_writing_is_never_called_again_in_the_cut(self):
        kube = self.kube()

        def lost_reply():
            self.stub.journal = {"phase": "preparing", "origin": {"by": "ups", "outage": self.stored(kube)["outage"]}}
        self.stub.on_start = lost_reply
        self.stub.refuse = OSError("the reply was lost")
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.stub.refuse = None
        for mono in range(10, 200, 10):
            self.step(float(mono), status=AT_LIMIT)
        self.assertEqual(self.starts(), 1)
        self.assertTrue(self.stored(kube)["started"])

    def test_a_start_that_raises_and_the_journal_cannot_be_read_is_never_called_again(self):
        kube = self.kube()
        self.stub.refuse = ValueError("A shutdown already exists. Check it before trying again.")
        # Read once before the start (nothing there), then no more.
        with mock.patch.object(Stub, "state", side_effect=[None] + [OSError("timed out")] * 50):
            self.reach_limit(0.0)
            self.step(0.0, status=AT_LIMIT)
            for mono in range(10, 200, 10):
                self.step(float(mono), status=AT_LIMIT)
        self.assertEqual(self.starts(), 1)
        self.assertTrue(self.stored(kube)["started"])

    def test_a_failed_or_cancelled_rule_shutdown_is_not_started_again_in_the_cut(self):
        kube = self.kube()
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        outage = self.stored(kube)["outage"]
        for phase, rounds in (("failed", range(10, 100, 10)), ("released", range(100, 190, 10))):
            self.stub.journal = {"phase": phase, "origin": {"by": "ups", "outage": outage}}
            for mono in rounds:
                self.step(float(mono), status=AT_LIMIT)
        self.assertEqual(self.starts(), 1)
        # A new power cut counts again.
        self.step(200.0, status="OL")
        self.reach_limit(510.0)
        self.step(510.0, status=AT_LIMIT)
        self.assertEqual(self.starts(), 2)

    def test_a_copy_that_stopped_leading_before_the_start_starts_nothing(self):
        kube = self.kube()
        # Leading when the round began, not any more when the start comes.
        self.reach_limit(0.0)
        with mock.patch.object(UPS, "_is_leader", side_effect=[True, False, False, False]):
            UPS.step(1_000_000, read=lambda cfg: UPS.reading({"ups.status": AT_LIMIT}),
                     beat=lambda *a, **k: None, clock=lambda: 0.0)
        self.assertEqual(self.starts(), 0)
        stored = self.stored(kube)
        self.assertNotIn("started", stored)
        # The round did reach the limit: only the lost lead kept it from starting.
        self.assertGreaterEqual(stored["seconds"], 300)

    def test_a_shutdown_already_running_is_left_alone(self):
        self.kube()
        self.stub.journal = {"phase": "draining"}
        self.reach_limit(0.0)
        status = self.step(0.0, status=AT_LIMIT)
        self.assertEqual((self.starts(), status["rule"]["hold"]), (0, "running"))

    # -- a mark with no shutdown behind it (the journal look) ------------------
    def unstarted_facts(self, now):
        return [f for f in UPS.alert_facts(now=now) if f.get("key") == "ups:shutdown-not-started"]

    def test_a_mark_whose_start_never_wrote_a_shutdown_is_said_after_its_grace_and_never_retried(self):
        kube = self.kube()
        self.stub.refuse = OSError("the process died")       # start() raised: the mark stays
        # ... and the failure could not be kept in the record: only this copy knows.
        with mock.patch.object(RULE, "_failed", side_effect=OSError("timed out")):
            self.reach_limit(0.0)
            status = self.step(0.0, status=AT_LIMIT)
        self.stub.refuse = None
        self.assertEqual(self.starts(), 1)
        self.assertEqual(status["rule"]["hold"], "unstarted", "this copy saw the start fail: said at once")
        # Another copy, which did not see it: start() may still be writing, so not before START_GRACE.
        UPS.reset()
        RULE.forget()
        for mono in range(10, 60, 10):
            status = self.step(float(mono), status=AT_LIMIT)
            self.assertEqual(status["rule"]["hold"], "started", mono)
        self.assertEqual(self.unstarted_facts(1_000_050), [])
        for mono in range(60, 600, 10):
            status = self.step(float(mono), status=AT_LIMIT)
        self.assertEqual(self.starts(), 1, "never retried")
        self.assertEqual(status["rule"]["hold"], "unstarted")
        [fact] = self.unstarted_facts(1_000_590)
        self.assertEqual((fact["severity"], fact["urgent"], fact["category"]), ("critical", True, "outage"))
        self.assertEqual(fact["body"], "The UPS rule could not shut the cluster down in this power cut. "
                                       "Shut it down by hand.")
        self.assertTrue(self.stored(kube)["started"])
        # Fresh mains: the alert clears and the next cut counts again.
        self.step(600.0, status="OL")
        self.assertEqual(self.unstarted_facts(1_000_600), [])

    def test_a_failed_or_expired_rule_shutdown_is_said(self):
        for phase, deadline in (("failed", 1_000_000 + 1800), ("draining", 1_000_005)):
            UPS.reset()
            RULE.forget()
            kube = self.kube()
            self.stub = Stub()
            self.reach_limit(0.0)
            self.step(0.0, status=AT_LIMIT)
            outage = self.stored(kube)["outage"]
            self.stub.journal = {"phase": phase, "progress": 30, "deadline": deadline,
                                 "origin": {"by": "ups", "outage": outage}}
            for mono in range(10, 120, 10):
                status = self.step(float(mono), status=AT_LIMIT)
            self.assertEqual((status["rule"]["hold"], self.starts()), ("unstarted", 1), phase)
            self.assertEqual(len(self.unstarted_facts(1_000_110)), 1, phase)

    def test_a_rule_shutdown_that_runs_is_not_said(self):
        kube = self.kube()
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        for mono in range(10, 300, 10):
            status = self.step(float(mono), status=AT_LIMIT)
        self.assertEqual(status["rule"]["hold"], "started")
        self.assertEqual(self.unstarted_facts(1_000_290), [])
        self.assertTrue(self.stored(kube)["started"])

    def test_the_journal_is_looked_at_most_every_30_seconds(self):
        self.kube()
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        reads = self.stub.reads
        for mono in range(10, 310, 10):
            self.step(float(mono), status=AT_LIMIT)
        self.assertLessEqual(self.stub.reads - reads, 10)
        self.assertGreaterEqual(self.stub.reads - reads, 9)

    def test_a_started_mark_whose_shutdown_finished_and_was_released_is_spent(self):
        # Power came back mid-shutdown, the write fence refused the clear, the
        # cluster was recovered, and a second cut begins before the mark is cleared.
        kube = self.kube()
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        first = self.stored(kube)["outage"]
        self.stub.journal = {"phase": "released", "origin": {"by": "ups", "outage": first}}
        self.stub.committed = True
        status = self.step(10.0)
        self.assertEqual(status["rule"]["phase"], "counting")
        self.assertNotEqual(self.stored(kube)["outage"], first)
        self.assertNotIn("started", self.stored(kube))

    def test_a_released_shutdown_that_never_handed_power_over_is_not_spent(self):
        # Cancelled (or failed) and then recovered by hand: no second start in this cut.
        kube = self.kube()
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        first = self.stored(kube)["outage"]
        self.stub.journal = {"phase": "released", "origin": {"by": "ups", "outage": first}}
        for mono in range(10, 200, 10):
            status = self.step(float(mono), status=AT_LIMIT)
        self.assertEqual((status["rule"]["hold"], self.starts()), ("unstarted", 1))
        self.assertEqual(self.stored(kube)["outage"], first)

    def test_a_blocked_attempt_and_a_mark_with_no_start_leave_audit_lines(self):
        self.kube()
        self.stub = Stub(ready=False, blockers=["a", "b"])
        self.reach_limit(0.0)
        for mono in range(0, 100, 10):
            self.step(float(mono), status=AT_LIMIT)
        events = [c.args[0]["event"] for c in self.audit.call_args_list]
        self.assertEqual(events, ["ups-shutdown-blocked"], "once while the same checks block it")
        self.assertIn("2 checks", self.audit.call_args.args[0]["detail"])
        self.stub.plan.update(ready=True, blockers=[])
        self.stub.refuse = OSError("lost")
        for mono in range(100, 200, 10):
            self.step(float(mono), status=AT_LIMIT)
        events = [c.args[0]["event"] for c in self.audit.call_args_list]
        self.assertEqual(events, ["ups-shutdown-blocked", "ups-shutdown-unstarted"])
        self.assertIn("OSError", self.audit.call_args.args[0]["detail"])
        for line in self.audit.call_args_list:
            self.assertEqual((line.args[0]["via"], line.args[0]["user"]), ("leader", "homestead"))

    # -- this copy starts leading: its readings in a row are forgotten ----------
    def test_a_copy_that_starts_leading_forgets_its_readings_in_a_row(self):
        kube = self.kube()
        for mono in range(0, 100, 10):
            self.step(float(mono))
        self.assertEqual(self.stored(kube)["seconds"], 90.0)
        import homestead_leader as LEADER
        self.assertIn(RULE._new_term, LEADER._listeners)
        RULE._new_term()          # what the leader calls when this copy begins a term
        self.step(100.0)
        self.assertEqual(self.stored(kube)["seconds"], 90.0, "the first reading of a term adds nothing")
        self.step(110.0)
        self.assertEqual(self.stored(kube)["seconds"], 100.0)

    def test_the_round_goes_by_its_own_read_of_the_settings(self):
        kube = self.kube()

        def read(cfg):
            # A request on another thread reads the store meanwhile, after the
            # rule was turned off: this round still goes by what it read.
            kube.object(STORE)["data"]["rule.json"] = json.dumps({**ON, "on": False})
            UPS.public()
            return UPS.reading({"ups.status": "OB"})
        status = UPS.step(1_000_000, leading=True, read=read, beat=lambda *a, **k: None, clock=lambda: 0.0)
        self.assertEqual((status["rule"]["on"], status["rule"]["phase"]), (True, "counting"))
        self.assertFalse(hasattr(UPS, "_seen"), "no module-wide copy of the round's read")

    # -- a rule that fails every round ---------------------------------------------
    def test_a_rule_that_fails_every_round_tells_health_and_warns_after_three(self):
        self.kube()
        beats = []
        with mock.patch.object(RULE, "rule_round", side_effect=RuntimeError(MARKER)):
            for n, mono in enumerate((0.0, 10.0, 20.0)):
                ticks = iter([mono, mono])
                status = UPS.step(1_000_000 + mono, leading=True, read=lambda cfg: UPS.reading({"ups.status": "OL"}),
                                  beat=lambda *a, **k: beats.append(a), clock=lambda: next(ticks))
                failing = [f for f in UPS.alert_facts(now=1_000_000 + mono) if f.get("key") == "ups:rule-failing"]
                self.assertEqual(len(failing), 1 if n == 2 else 0, n)
        self.assertEqual(beats[-1][2], "The UPS shutdown rule failed this round (RuntimeError).")
        self.assertNotIn(MARKER, json.dumps(beats) + json.dumps(status, default=str))
        self.assertEqual((status["rule"]["hold"], status["rule"]["reason"]), ("error", RULE.HOLD_WORDS["error"]))
        self.assertEqual((failing[0]["severity"], failing[0]["category"]), ("degraded", "degraded"))
        # A round that works again ends it.
        status = self.step(30.0, status="OL")
        self.assertEqual([f for f in UPS.alert_facts(now=1_000_030) if f.get("key") == "ups:rule-failing"], [])

    def test_a_failing_round_with_the_rule_off_raises_no_warning(self):
        self.kube(rule={**ON, "on": False})
        with mock.patch.object(RULE, "rule_round", side_effect=RuntimeError("x")):
            for mono in (0.0, 10.0, 20.0, 30.0):
                self.step(mono, status="OL")
        self.assertEqual([f for f in UPS.alert_facts(now=1_000_030) if f.get("key") == "ups:rule-failing"], [])

    # -- the on-battery alert keeps the reading's age ----------------------------
    def test_a_late_battery_reading_keeps_its_age_in_the_alert_before_the_rules_sentence(self):
        self.kube()
        for mono in range(0, 70, 10):
            self.step(float(mono), runtime=4000)
        UPS._set(battery_gap=True, charge=99.0, runtime=4000.0)
        long = " The UPS rule says something long." * 8      # whatever the rule says, the age stays
        with mock.patch.object(RULE, "battery_sentence", return_value=long):
            [battery] = [f for f in UPS.alert_facts(now=1_000_060 + 600) if f.get("key") == "ups:on-battery"]
        self.assertLessEqual(len(battery["body"]), 240)
        self.assertIn("The last reading is 10 minutes old.", battery["body"])
        [battery] = [f for f in UPS.alert_facts(now=1_000_060 + 600) if f.get("key") == "ups:on-battery"]
        self.assertLess(battery["body"].index("old."), battery["body"].index("The cluster shutdown starts"))

    # -- cancel -------------------------------------------------------------
    def test_cancel_holds_for_the_rest_of_the_cut_and_ends_on_mains(self):
        kube = self.kube()
        self.step(0.0)
        self.step(10.0)
        RULE.cancel()
        for mono in range(20, 1000, 10):        # well past the time limit
            status = self.step(float(mono), status=AT_LIMIT)
        self.assertEqual((self.starts(), status["rule"]["hold"]), (0, "cancelled"))
        self.step(1000.0, status="OL")
        self.assertEqual(self.stored(kube), {})
        self.reach_limit(1310.0)
        self.step(1310.0, status=AT_LIMIT)
        self.assertEqual(self.starts(), 1)

    def test_cancel_refuses_with_no_countdown_and_after_the_start(self):
        self.kube(countdown={})
        with self.assertRaisesRegex(ValueError, "There is no UPS countdown to cancel"):
            RULE.cancel()
        self.kube(countdown={"outage": "o", "started": "a"})
        self.stub.journal = {"phase": "draining", "origin": {"by": "ups", "outage": "o"}}
        with self.assertRaisesRegex(ValueError, "The cluster shutdown has started"):
            RULE.cancel()

    # -- off, removed, unreadable ------------------------------------------
    def test_rule_off_starts_nothing_and_writes_nothing(self):
        kube = self.kube(rule={**ON, "on": False})
        for mono in range(0, 1000, 10):
            self.step(float(mono), status=AT_LIMIT)
        self.assertEqual(self.starts(), 0)
        self.assertEqual([w for w in kube.writes if w[1] == STORE], [])
        self.assertEqual(self.stub.reviews, 0, "the shutdown code is never touched")

    def test_no_rule_record_is_off(self):
        kube = self.kube(rule=None)
        for mono in range(0, 400, 10):
            self.step(float(mono), status=AT_LIMIT)
        self.assertEqual((self.starts(), kube.writes), (0, []))

    def test_unreadable_rule_settings_start_nothing_and_warn(self):
        kube = self.kube(rule="{not json", countdown={"outage": "o", "rule": FP, "seconds": 290.0})
        for mono in range(0, 100, 10):
            status = self.step(float(mono), status=AT_LIMIT)
        self.assertEqual((self.starts(), status["rule"]["hold"]), (0, "rule"))
        self.assertEqual(self.stored(kube), {})
        keys = [f.get("key") for f in UPS.alert_facts(now=1_000_090)]
        self.assertIn("ups:rule-unread", keys)

    def test_an_unreadable_countdown_record_starts_nothing(self):
        kube = self.kube(countdown="[broken")
        for mono in range(0, 400, 10):
            status = self.step(float(mono), status=AT_LIMIT)
        self.assertEqual((self.starts(), status["rule"]["hold"]), (0, "store"))
        self.assertEqual(kube.object(STORE)["data"]["countdown.json"], "[broken", "nothing writes over it")

    def test_a_countdown_that_cannot_be_saved_starts_nothing(self):
        kube = self.kube()
        kube.fail(STORE, 500, times=100, method="PUT")
        kube.fail("/api/v1/namespaces/lab/configmaps", 500, times=100, method="POST")
        for mono in range(0, 400, 10):
            self.step(float(mono), status=AT_LIMIT)
        self.assertEqual(self.starts(), 0)

    def test_while_its_shutdown_runs_a_refused_countdown_write_is_logged_once_a_minute(self):
        # Mains comes back while the rule's own shutdown runs: each round tries
        # to clear the countdown and the write fence refuses it. One line a
        # minute, in fixed words, not one every round.
        import contextlib
        import io
        kube = self.kube()
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.assertEqual(self.starts(), 1)
        fence = ValueError("A cluster shutdown is running. Open Cluster → Shut down cluster to see its progress.")
        out = io.StringIO()
        with mock.patch.object(RULE.KUBE, "update_json", side_effect=fence) as write, contextlib.redirect_stdout(out):
            for mono in range(10, 190, 10):
                self.step(float(mono), status="OL")
        self.assertEqual(write.call_count, 18, "every round still tries")
        said = [line for line in out.getvalue().splitlines() if "countdown" in line]
        self.assertEqual(said, ["ups rule: the countdown was not saved (ValueError). "
                                "This line repeats at most once a minute."] * 3)
        self.assertTrue(self.stored(kube)["started"], "the mark stays")

    def test_settings_that_cannot_be_read_hold_and_start_nothing(self):
        kube = self.kube()
        self.step(0.0)
        kube.fail(STORE, 500, times=100, method="GET")
        for mono in range(10, 1000, 10):
            status = self.step(float(mono), status=AT_LIMIT)
        self.assertEqual((self.starts(), status["rule"]["hold"]), (0, "store"))

    def test_removing_the_ups_clears_the_countdown_turns_the_rule_off_and_withdraws_its_alerts(self):
        kube = self.kube()
        self.step(0.0)
        self.step(10.0)
        import homestead_alerts as ALERTS
        with tempfile.TemporaryDirectory() as data, mock.patch.object(ALERTS, "DATA_DIR", data), \
             mock.patch.object(ALERTS, "withdraw") as withdraw:
            UPS.save({"host": ""})
        withdrawn = {c.args[0] for c in withdraw.call_args_list}
        self.assertTrue({"ups:shutdown-blocked", "ups:countdown-held", "ups:rule-unread"} <= withdrawn, withdrawn)
        self.assertFalse(json.loads(kube.object(STORE)["data"]["rule.json"])["on"])
        self.reach_limit(20.0)
        status = self.step(20.0, status=AT_LIMIT)
        self.assertEqual((self.starts(), self.stored(kube), status["rule"]["phase"]), (0, {}, "idle"))

    def test_a_ups_that_reports_no_runtime_is_said_when_the_runtime_limit_is_on(self):
        self.kube()
        self.assertTrue(self.step(0.0, status="OL")["rule"]["no_runtime"])
        self.assertFalse(self.step(10.0, status="OL", runtime=1200)["rule"]["no_runtime"])
        self.assertTrue(self.step(20.0, status="OB")["rule"]["no_runtime"])
        self.assertFalse(self.step(30.0, fail=True)["rule"].get("no_runtime"), "no reading says nothing")
        RULE.save_rule({"on": True, "runtime_below_minutes": 0})
        self.assertFalse(self.step(40.0, status="OL")["rule"]["no_runtime"])

    # -- no write storm ------------------------------------------------------
    def test_on_mains_with_the_rule_on_no_round_writes_and_the_shutdown_is_never_touched(self):
        kube = self.kube()
        for mono in range(0, 3600, 10):
            self.step(float(mono), status="OL")
        self.assertEqual(kube.writes, [])
        self.assertEqual((self.stub.reviews, self.starts()), (0, 0))
        self.audit.assert_not_called()
        self.ops.assert_not_called()

    def test_after_a_cut_one_write_clears_it_and_then_none(self):
        kube = self.kube()
        self.step(0.0)
        self.step(10.0)
        before = len(kube.writes)
        for mono in range(20, 400, 10):
            self.step(float(mono), status="OL")
        self.assertEqual(len(kube.writes) - before, 1)


MARKER = "MARKER-7f3a-secret-object-name"


class NothingFreeLeavesForViewers(unittest.TestCase):
    """The review is an admin action: its blocker texts and any exception's
    text never reach a viewer (GET /api/ups, the shared status, alerts and
    their pushes, the module's log lines). Admins see them through the
    existing admin review."""

    setUp = Stepped.setUp
    kube, step, stored, starts = Stepped.kube, Stepped.step, Stepped.stored, Stepped.starts
    reach_limit = Stepped.reach_limit

    def everything_a_viewer_can_read(self, run):
        import contextlib
        import io
        import homestead_alerts as ALERTS
        out = io.StringIO()
        with mock.patch.object(UPS, "_share", REAL_SHARE), \
             mock.patch.object(UPS.LEADER_STATE, "put") as put, contextlib.redirect_stdout(out):
            run()
            UPS._share(1_000_500)
        shared = json.dumps([c.args for c in put.call_args_list], default=str)
        facts = UPS.alert_facts(now=1_000_500)
        with tempfile.TemporaryDirectory() as data, mock.patch.object(ALERTS, "DATA_DIR", data):
            pushed = ALERTS.observe({"ups": facts}, now=1_000_500)
        with mock.patch.object(UPS.LEADER_STATE, "get", return_value=(None, 0)):
            answer = UPS.ROUTES[("GET", "/api/ups")][1](None)
        return {"GET /api/ups": json.dumps(answer, default=str), "shared": shared,
                "facts": json.dumps(facts), "pushed": json.dumps(pushed), "log": out.getvalue(),
                "countdown": json.dumps(self.stored(self.k))}

    def assert_hidden(self, seen):
        for where, text in seen.items():
            self.assertNotIn(MARKER, text, where)

    def test_a_blocker_text_reaches_no_viewer_but_the_admin_review_shows_it(self):
        self.k = self.kube()
        self.stub = Stub(ready=False, blockers=[f"Finish or recover job: {MARKER}", "Host node-a is not ready"])
        self.reach_limit(0.0)
        seen = self.everything_a_viewer_can_read(lambda: self.step(0.0, status=AT_LIMIT))
        self.assert_hidden(seen)
        self.assertEqual((UPS.STATUS["rule"]["hold"], UPS.STATUS["rule"]["blocker_count"]), ("blocked", 2))
        [blocked] = [f for f in UPS.alert_facts(now=1_000_500) if f.get("key") == "ups:shutdown-blocked"]
        self.assertEqual(blocked["body"].split(".")[0], "The cluster shutdown is blocked by 2 checks")
        import homestead_cluster_shutdown as CS
        with mock.patch.object(CS, "shutdown", self.stub):
            plan = CS.ROUTES[("GET", "/api/cluster/shutdown/plan")][1](None)
        self.assertEqual(CS.ROUTES[("GET", "/api/cluster/shutdown/plan")][0], "admin")
        self.assertIn(MARKER, json.dumps(plan))

    def test_a_review_that_raises_reaches_no_viewer(self):
        self.k = self.kube()
        self.stub.review = mock.Mock(side_effect=RuntimeError(MARKER))
        self.reach_limit(0.0)
        seen = self.everything_a_viewer_can_read(lambda: self.step(0.0, status=AT_LIMIT))
        self.assert_hidden(seen)
        self.assertEqual(UPS.STATUS["rule"]["hold"], "blocked")
        self.assertIn("RuntimeError", seen["log"])
        import homestead_cluster_shutdown as CS
        with mock.patch.object(CS, "shutdown", self.stub), self.assertRaisesRegex(RuntimeError, MARKER):
            CS.ROUTES[("GET", "/api/cluster/shutdown/plan")][1](None)

    def test_a_journal_read_that_raises_reaches_no_viewer(self):
        self.k = self.kube()
        self.stub.state = self.stub.public_state = mock.Mock(side_effect=OSError(MARKER))
        self.reach_limit(0.0)
        seen = self.everything_a_viewer_can_read(lambda: self.step(0.0, status=AT_LIMIT))
        self.assert_hidden(seen)
        self.assertEqual((UPS.STATUS["rule"]["hold"], UPS.STATUS["rule"]["reason"]), ("journal", RULE.HOLD_WORDS["journal"]))
        import homestead_cluster_shutdown as CS
        with mock.patch.object(CS, "shutdown", self.stub), self.assertRaisesRegex(OSError, MARKER):
            CS.ROUTES[("GET", "/api/cluster/shutdown")][1](None)

    def test_a_start_that_raises_reaches_no_viewer(self):
        self.k = self.kube()
        for error in (ValueError(MARKER), OSError(MARKER)):
            UPS.reset()
            RULE.forget()
            self.k = self.kube()
            self.stub = Stub(refuse=error)
            self.reach_limit(0.0)
            seen = self.everything_a_viewer_can_read(lambda: self.step(0.0, status=AT_LIMIT))
            self.assert_hidden(seen)
            self.assertNotIn(MARKER, json.dumps(UPS.STATUS["rule"]))

    def test_a_cancel_whose_journal_read_fails_says_only_what_failed(self):
        self.k = self.kube(countdown={"outage": "o", "rule": FP, "seconds": 9.0})
        with mock.patch.object(RULE, "_journal", side_effect=OSError(MARKER)):
            with self.assertRaises(ValueError) as caught:
                RULE.cancel()
        self.assertNotIn(MARKER, str(caught.exception))
        self.assertIn("OSError", str(caught.exception))

    def test_a_mark_with_no_shutdown_reaches_no_viewer_but_fixed_words(self):
        self.k = self.kube()
        self.stub.refuse = OSError(MARKER)

        def run():
            self.reach_limit(0.0)
            self.step(0.0, status=AT_LIMIT)
            self.stub.refuse = None
            self.stub.state = mock.Mock(return_value={"phase": "failed", "message": MARKER,
                                                      "origin": {"by": "ups", "outage": self.stored(self.k)["outage"]}})
            for mono in range(10, 100, 10):
                self.step(float(mono), status=AT_LIMIT)
        seen = self.everything_a_viewer_can_read(run)
        self.assert_hidden(seen)
        self.assertIn("ups:shutdown-not-started", seen["facts"])

    def test_one_place_says_what_an_error_was(self):
        self.assertIs(RULE._kind, UPS._kind)
        self.assertIs(RULE.IDLE, UPS.RULE_IDLE)

    def test_no_str_of_an_exception_anywhere_in_the_rule(self):
        source = open(RULE.__file__, encoding="utf-8").read()
        self.assertNotRegex(source, r"str\((error|again|b)\)")
        self.assertNotRegex(source, r"\{(error|again)[!:}]")


class RealShutdown(unittest.TestCase):
    """Once, the real Shutdown class over test_cluster_shutdown's in-memory
    API: the rule's start is the button's start, with the origin recorded."""

    def test_the_real_shutdown_class_takes_the_rules_start(self):
        import test_cluster_shutdown as TCS
        TCS.S.Shutdown._legacy_absent.clear()
        fake = TCS.Fake()
        ops = mock.Mock()
        ops.start.return_value = {"id": "job"}
        UPS.reset()
        RULE.forget()
        self.addCleanup(UPS.reset)
        self.addCleanup(RULE.forget)
        with Kube(configmap()), mock.patch.object(RULE, "_shutdown", return_value=fake.s), \
             mock.patch.object(RULE, "_ops", return_value=ops), mock.patch.object(RULE, "_audit"), \
             mock.patch.object(UPS, "_share"):
            for mono in range(-300, 10, 10):    # battery readings up to the time limit, then the start
                UPS.step(1_000_000 + mono, leading=True, read=lambda cfg: UPS.reading({"ups.status": AT_LIMIT}),
                         beat=lambda *a, **k: None, clock=lambda m=float(mono): m)
        state = fake.s.state()
        self.assertEqual(state["origin"]["by"], "ups")
        self.assertEqual(ops.start.call_args[0][1], "Shut down cluster · started by the UPS rule")
        self.assertEqual(ops.start.call_args[0][4]["started_by"], "ups")
        self.assertEqual(UPS.STATUS["rule"]["phase"], "started")


class Settings(unittest.TestCase):
    def setUp(self):
        # Turning the rule off withdraws its alerts: kept off the real data folder.
        self.enterContext(mock.patch("homestead_alerts.withdraw"))

    def test_the_rule_is_off_by_default(self):
        self.assertFalse(RULE.RULE_DEFAULTS["on"])
        with Kube(configmap(rule=None)):
            self.assertEqual(RULE.load_rule(), RULE.RULE_DEFAULTS)

    def test_turning_it_on_needs_a_ups_a_ticked_box_and_limits_in_range(self):
        with Kube(configmap(rule=None, host="")):
            with self.assertRaisesRegex(ValueError, "Set up the UPS before turning on the rule"):
                RULE.save_rule({"on": True, "ack": True})
        with Kube(configmap(rule=None)) as kube:
            with self.assertRaisesRegex(ValueError, "Tick the box"):
                RULE.save_rule({"on": True})
            for body, words in (({"after_minutes": 0}, "between 1 and 120"), ({"after_minutes": 121}, "between 1 and 120"),
                                ({"runtime_below_minutes": -1}, "between 0 and 120"),
                                ({"after_minutes": "x"}, "between 1 and 120")):
                with self.assertRaisesRegex(ValueError, words):
                    RULE.save_rule({"on": True, "ack": True, **body})
            RULE.save_rule({"on": True, "ack": True, "after_minutes": 7, "runtime_below_minutes": 0})
            self.assertEqual(json.loads(kube.object(STORE)["data"]["rule.json"]),
                             {"on": True, "after_minutes": 7, "runtime_below_minutes": 0})
            self.assertIn("ups.json", kube.object(STORE)["data"], "the connection is its own record")
            RULE.save_rule({"on": True, "after_minutes": 8})       # editing an on rule needs no box
            self.assertEqual(RULE.load_rule()["after_minutes"], 8)

    def test_turning_it_off_withdraws_its_alerts(self):
        with Kube(configmap()), mock.patch("homestead_alerts.withdraw") as withdraw:
            RULE.save_rule({"on": False})
        self.assertEqual({c.args[0] for c in withdraw.call_args_list},
                         {"ups:shutdown-started", "ups:shutdown-blocked", "ups:countdown-held", "ups:rule-unread",
                          "ups:shutdown-not-started", "ups:rule-failing", "ups:shutdown-unread",
                          "ups:runtime-limit-held", "ups:low-battery-on-mains"})
        self.assertIn("turned off", withdraw.call_args_list[0].args[1])

    def reading_now(self, state="mains", runtime=720.0, age=4):
        import time
        UPS.reset()
        self.addCleanup(UPS.reset)
        UPS._set(state=state, runtime=runtime, read_at=int(time.time()) - age)

    def test_a_runtime_limit_must_be_below_the_runtime_the_ups_reports_on_mains(self):
        self.reading_now(runtime=720.0)         # 12 minutes on mains
        with Kube(configmap(rule=None)) as kube:
            for limit in (12, 15):
                with self.assertRaises(ValueError) as caught:
                    RULE.save_rule({"on": True, "ack": True, "runtime_below_minutes": limit})
                self.assertTrue(str(caught.exception).startswith(
                    "The runtime limit must be below the 12 minutes the UPS reports now."), str(caught.exception))
            self.assertNotIn("rule.json", kube.object(STORE)["data"])
            RULE.save_rule({"on": True, "ack": True, "runtime_below_minutes": 11})
            self.assertEqual(RULE.load_rule()["runtime_below_minutes"], 11)
            RULE.save_rule({"after_minutes": 9})        # the limit unchanged: not checked again
            self.assertEqual(RULE.load_rule()["after_minutes"], 9)

    def test_a_runtime_limit_needs_a_ups_that_reports_runtime_on_mains(self):
        for state, runtime, age, words in (("mains", None, 4, "The UPS reports no runtime"),
                                           ("mains", 0.0, 4, "The UPS reports no runtime"),
                                           ("battery", 3000.0, 4, "while the UPS is on mains"),
                                           ("mains", 3000.0, 600, "while the UPS is on mains"),
                                           ("unreachable", None, 4, "while the UPS is on mains")):
            self.reading_now(state, runtime, age)
            with Kube(configmap(rule=None)):
                with self.assertRaisesRegex(ValueError, words):
                    RULE.save_rule({"on": True, "ack": True, "runtime_below_minutes": 5})
                RULE.save_rule({"on": True, "ack": True, "runtime_below_minutes": 0})

    def test_the_rule_route_says_only_what_failed_when_the_store_cannot_be_read(self):
        with Kube(configmap()) as kube:
            kube.fail(STORE, 500, times=5, method="GET")
            with mock.patch.object(RULE.KUBE, "get_optional", side_effect=OSError(MARKER)):
                with self.assertRaises(UPS.NotDone) as caught:
                    RULE.ROUTES[("GET", "/api/ups/rule")][1](None)
        self.assertNotIn(MARKER, str(caught.exception))
        self.assertEqual(str(caught.exception),
                         "The UPS shutdown rule's settings could not be read. The connection failed (OSError).")

    def test_a_broken_rule_record_is_written_over_by_a_save(self):
        with Kube(configmap(rule="{nope")) as kube:
            RULE.save_rule({"on": False})
            self.assertFalse(json.loads(kube.object(STORE)["data"]["rule.json"])["on"])

    def test_the_rule_is_read_on_its_own_route(self):
        with Kube(configmap()):
            self.assertEqual(RULE.ROUTES[("GET", "/api/ups/rule")][1](None), ON)
        with Kube(configmap(rule="{nope")):
            self.assertEqual(RULE.public_rule(), {**RULE.RULE_DEFAULTS, "unreadable": True})

    def test_rule_and_cancel_are_admin(self):
        import homestead_routes as ROUTER
        self.assertIn("homestead_ups_rule", ROUTER.MODULES)
        self.assertEqual({k: v[0] for k, v in RULE.ROUTES.items()},
                         {("GET", "/api/ups/rule"): "viewer", ("POST", "/api/ups/rule"): "admin",
                          ("POST", "/api/ups/cancel"): "admin"})


class NeverForcedNeverCommanded(unittest.TestCase):
    """A tree test: the rule's code path has no force, override or skip of the
    review, and nothing in it speaks to the UPS but the read-only client."""

    FILES = ("homestead_ups_rule.py", "homestead_ups.py")

    def source(self, name):
        return open(os.path.join(os.path.dirname(UPS.__file__), name), encoding="utf-8").read()

    def test_no_force_override_or_skip_argument_anywhere_in_the_rule(self):
        for name in self.FILES:
            tree = ast.parse(self.source(name))
            for node in ast.walk(tree):
                if isinstance(node, ast.keyword) and node.arg:
                    self.assertNotRegex(node.arg.lower(), r"force|override|skip|bypass|no_review|unchecked", (name, node.arg))
                if isinstance(node, ast.Call):
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            self.assertNotRegex(arg.value.lower(), r"\bforce\b|override|skip.?review", (name, arg.value))

    def test_start_is_called_once_in_the_rule_with_only_the_reviewed_token_and_an_origin(self):
        tree = ast.parse(self.source("homestead_ups_rule.py"))
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "start"]
        self.assertEqual(len(calls), 1)
        [call] = calls
        self.assertEqual([k.arg for k in call.keywords], ["origin"])
        body = ast.unparse(call.args[0])
        self.assertEqual(body, "{'confirm': CLUSTER_SHUTDOWN.CONFIRM, 'review_token': plan['review_token']}")

    def test_no_ups_command_is_ever_written(self):
        for name in self.FILES:
            text = self.source(name)
            for word in ("INSTCMD", "SET VAR", "USERNAME", "PASSWORD", "LOGIN", "PRIMARY", "MASTER", "FSD\\n", "\"FSD "):
                self.assertNotIn(word, text.replace("not FSD", ""), (name, word))
        rule = self.source("homestead_ups_rule.py")
        self.assertNotRegex(rule, r"sendall|socket|_connect|list_vars")


class DecideReview2(unittest.TestCase):
    """The second review's rows of decide()."""

    def test_a_shutdown_an_admin_cancelled_is_a_cancel_not_a_failure(self):
        marked = {"outage": "o", "started": "a", "at": WALL, "seq": 7}
        view, record, _ = decide(seen(look="cancelled"), countdown=marked, memory=mem(9, 90.0))
        self.assertEqual((view["phase"], view["hold"]), ("held", "cancelled"))
        self.assertEqual(view["reason"], "An admin cancelled the cluster shutdown of this power cut")
        self.assertEqual(record["started"], "a")

    def test_a_mark_with_a_cancel_holds_as_cancelled(self):
        both = {"outage": "o", "started": "a", "cancelled": True, "at": WALL, "seq": 7}
        for look in (None, "none", "running", "unread"):
            view, _, _ = decide(seen(look=look), countdown=both, memory=mem(9, 90.0))
            self.assertEqual(view["hold"], "cancelled", look)

    def test_a_shutdown_record_that_cannot_be_read_holds_the_mark_as_it_is(self):
        marked = {"outage": "o", "started": "a", "at": WALL, "seq": 7}
        view, record, _ = decide(seen(look="unread", wall=WALL + 3 * 3600), countdown=marked, memory=mem(9, 90.0))
        self.assertEqual((view["phase"], view["hold"], record), ("held", "journal", marked), "never a new cut")

    def test_a_runtime_limit_at_or_above_the_mains_runtime_holds_the_runtime_trigger(self):
        view, record, _ = decide(seen("mains", ("OL",), runtime=600.0), countdown=cut(100.0))
        self.assertEqual((view["phase"], view["runtime_held"], record), ("idle", True, {"runtime_held": True}))
        # In the next cut, a runtime below the limit on many readings starts nothing.
        view, record, memory = decide(seen(runtime=300.0), countdown=record)
        self.assertEqual((record["runtime_held"], view["runtime_held"]), (True, True))
        view, record, _ = decide(seen(runtime=300.0), countdown={**record, "seconds": 200.0},
                                 memory={**memory, "streak": 5, "low": 5, "last": 90.0})
        self.assertEqual(view["phase"], "counting")
        # The time limit still applies.
        view, _, _ = decide(seen(runtime=300.0), countdown={**record, "seconds": 300.0},
                            memory={**memory, "streak": 5, "low": 5, "last": 90.0})
        self.assertEqual((view["phase"], view["reason"]), ("start", "On battery for 5 minutes"))

    def test_a_mains_runtime_above_the_limit_sets_nothing_and_never_clears_a_hold(self):
        view, record, _ = decide(seen("mains", ("OL",), runtime=1800.0), countdown={})
        self.assertEqual((view["runtime_held"], record), (False, {}))
        view, record, _ = decide(seen("mains", ("OL",), runtime=1800.0), countdown={"runtime_held": True})
        self.assertEqual((view["runtime_held"], record), (True, {"runtime_held": True}), "only a save clears it")
        for state in ("off", "unread"):
            self.assertEqual(decide(seen(state, (), fresh=False), countdown={"runtime_held": True})[1],
                             {"runtime_held": True}, state)

    def test_the_hold_needs_the_limit_on(self):
        off = {**ON, "runtime_below_minutes": 0}
        view, record, _ = RULE.decide(seen("mains", ("OL",), runtime=60.0), off, {}, mem(), 100.0, "new")
        self.assertEqual(record, {})


class Review2(unittest.TestCase):
    """The second review's fixes, through step() with the shared fakes."""

    setUp = Stepped.setUp
    kube, step, stored, starts, unstarted_facts = Stepped.kube, Stepped.step, Stepped.stored, Stepped.starts, \
        Stepped.unstarted_facts
    reach_limit = Stepped.reach_limit

    def facts(self, key, now):
        return [f for f in UPS.alert_facts(now=now) if f.get("key") == key]

    # -- I1 -------------------------------------------------------------------------
    def test_a_start_that_wrote_its_record_and_then_failed_is_said_at_once_and_stays_said(self):
        kube = self.kube()

        def wrote_then_failed():
            self.stub.journal = {"phase": "preparing", "progress": 0, "deadline": 1_000_000 + 1800,
                                 "origin": {"by": "ups", "outage": self.stored(kube)["outage"]}}
        self.stub.on_start = wrote_then_failed
        self.stub.refuse = OSError("the coordinator pod could not be created")
        self.reach_limit(0.0)
        status = self.step(0.0, status=AT_LIMIT)
        self.assertEqual(status["rule"]["hold"], "unstarted")
        self.assertEqual(len(self.unstarted_facts(1_000_000)), 1)
        self.stub.refuse = None
        for mono in range(10, 120, 10):
            status = self.step(float(mono), status=AT_LIMIT)
            self.assertEqual(status["rule"]["hold"], "unstarted", mono)
        self.assertEqual(self.starts(), 1, "never retried")

    def test_a_rule_shutdown_stuck_in_its_first_phase_counts_as_not_running(self):
        kube = self.kube()
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        outage = self.stored(kube)["outage"]
        self.stub.journal = {"phase": "preparing", "progress": 0, "deadline": 1_000_000 + 1800,
                             "origin": {"by": "ups", "outage": outage}}
        grace = RULE.START_GRACE
        for mono in range(10, grace, 10):
            self.assertEqual(self.step(float(mono), status=AT_LIMIT)["rule"]["hold"], "started", mono)
        for mono in range(grace, grace + 70, 10):
            status = self.step(float(mono), status=AT_LIMIT)
        self.assertEqual(status["rule"]["hold"], "unstarted")
        # One that has moved on is running.
        RULE.forget()
        self.stub.journal = {**self.stub.journal, "progress": 10}
        self.assertEqual(self.step(grace + 70.0, status=AT_LIMIT)["rule"]["hold"], "started")

    # -- I2 -------------------------------------------------------------------------
    def test_an_admin_who_cancelled_the_rules_shutdown_gets_no_critical_alert(self):
        kube = self.kube()
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        outage = self.stored(kube)["outage"]
        self.stub.journal = {"phase": "failed", "progress": 25, "origin": {"by": "ups", "outage": outage}}
        self.stub.cancelled = True
        for mono in range(10, 120, 10):
            status = self.step(float(mono), status=AT_LIMIT)
        self.assertEqual(status["rule"]["hold"], "cancelled")
        self.assertEqual(self.unstarted_facts(1_000_110), [])
        self.assertEqual(self.starts(), 1)

    def test_cancel_accepts_a_mark_whose_shutdown_failed_or_was_cancelled_and_refuses_one_that_runs(self):
        kube = self.kube()
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        outage = self.stored(kube)["outage"]
        self.stub.journal = {"phase": "draining", "progress": 30, "origin": {"by": "ups", "outage": outage}}
        with self.assertRaisesRegex(ValueError, "The cluster shutdown has started"):
            RULE.cancel()
        for phase, cancelled in (("failed", False), ("draining", True)):
            self.stub.journal = {"phase": phase, "progress": 30, "origin": {"by": "ups", "outage": outage}}
            self.stub.cancelled = cancelled
            RULE.cancel()
            self.assertTrue(self.stored(kube)["cancelled"])
            self.assertEqual(self.stored(kube)["started"] is not None, True)
        status = self.step(10.0, status=AT_LIMIT)
        self.assertEqual(status["rule"]["hold"], "cancelled")
        self.assertEqual(self.unstarted_facts(1_000_010), [])

    def test_no_phase_named_cancelled_is_looked_for(self):
        source = open(RULE.__file__, encoding="utf-8").read()
        self.assertNotIn('"cancelled", "released"', source)
        self.assertNotIn('("failed", "cancelled"', source)

    # -- I3 -------------------------------------------------------------------------
    def test_a_shutdown_record_that_cannot_be_read_holds_and_warns_after_three_looks(self):
        kube = self.kube()
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.stub.read = mock.Mock(side_effect=OSError("timed out"))
        for mono in range(10, 70, 10):
            status = self.step(float(mono), status=AT_LIMIT)
        self.assertEqual(status["rule"]["hold"], "journal")
        self.assertEqual(self.facts("ups:shutdown-unread", 1_000_060), [], "two failed looks: not yet")
        for mono in range(70, 700, 10):
            status = self.step(float(mono), status=AT_LIMIT)
        self.assertEqual(status["rule"]["hold"], "journal")
        [fact] = self.facts("ups:shutdown-unread", 1_000_690)
        self.assertEqual((fact["severity"], fact["category"]), ("degraded", "degraded"))
        self.assertEqual(self.unstarted_facts(1_000_690), [])
        self.assertEqual(self.starts(), 1)
        self.assertTrue(self.stored(kube)["started"])

    # -- I4 -------------------------------------------------------------------------
    def test_a_runtime_limit_the_ups_no_longer_meets_on_mains_holds_its_trigger_across_a_leader_change(self):
        kube = self.kube()            # ON: a 15-minute runtime limit
        status = self.step(0.0, status="OL", runtime=600)
        self.assertTrue(status["rule"]["runtime_held"])
        self.assertEqual(self.stored(kube), {"runtime_held": True})
        [fact] = self.facts("ups:runtime-limit-held", 1_000_000)
        self.assertEqual(fact["body"], "The UPS runtime limit is above what the UPS reports on mains. "
                                       "The runtime trigger is off until the limit is saved again.")
        writes = len(kube.writes)
        self.step(10.0, status="OL", runtime=600)
        self.assertEqual(len(kube.writes), writes, "no write while nothing changes")
        UPS.reset()                   # another copy leads
        RULE.forget()
        for mono in range(20, 250, 10):
            status = self.step(float(mono), runtime=300)
        self.assertEqual(self.starts(), 0, "the runtime trigger is held")
        self.assertTrue(status["rule"]["runtime_held"])
        self.assertEqual(len(self.facts("ups:runtime-limit-held", 1_000_240)), 1)

    def test_saving_the_limit_again_ends_the_hold(self):
        kube = self.kube()
        self.step(0.0, status="OL", runtime=600)
        self.assertEqual(self.stored(kube), {"runtime_held": True})
        UPS._set(read_at=int(__import__("time").time()))      # a save checks against a reading of now
        with self.assertRaisesRegex(ValueError, "must be below the 10 minutes"):
            RULE.save_rule({"after_minutes": 6})        # the held limit is checked on any save
        RULE.save_rule({"runtime_below_minutes": 8})
        self.assertEqual(self.stored(kube), {})
        self.assertFalse(self.step(10.0, status="OL", runtime=600)["rule"]["runtime_held"])

    # -- I6 -------------------------------------------------------------------------
    def test_low_battery_on_mains_warns_while_the_rule_is_on(self):
        self.kube()
        self.step(0.0, status="OL LB")
        [fact] = self.facts("ups:low-battery-on-mains", 1_000_000)
        self.assertTrue(fact["body"].startswith("The UPS reports low battery while on mains."), fact["body"])
        self.assertIn("The battery may need replacing.", fact["body"])
        self.assertNotIn("any power cut", fact["body"], "low battery no longer starts the shutdown")
        for mono in range(10, 300, 10):
            self.step(float(mono), status="OL")
        self.assertEqual(len(self.facts("ups:low-battery-on-mains", 1_000_290)), 1, "recent: within the hour")
        self.step(3700.0, status="OL")
        self.assertEqual(self.facts("ups:low-battery-on-mains", 1_003_700), [])

    def test_low_battery_on_mains_with_the_rule_off_is_not_this_rules_warning(self):
        self.kube(rule={**ON, "on": False})
        self.step(0.0, status="OL LB")
        self.assertEqual(self.facts("ups:low-battery-on-mains", 1_000_000), [])

    # -- M1 -------------------------------------------------------------------------
    def test_a_count_that_was_not_saved_is_not_counted_on_from(self):
        kube = self.kube()
        self.step(0.0)
        kube.fail(STORE, 409, times=50, method="PUT")
        self.step(10.0)
        self.assertIsNone(RULE._memory["counted"])

    def test_while_a_persons_shutdown_runs_the_card_shows_the_hold_not_a_time(self):
        kube = self.kube()
        self.step(0.0)
        self.stub.journal = {"phase": "draining", "progress": 30}
        kube.fail(STORE, 400, times=50, method="PUT")        # the write fence refuses every write
        status = self.step(10.0)
        self.assertEqual((status["rule"]["phase"], status["rule"]["hold"]), ("held", "running"))

    # -- M3 -------------------------------------------------------------------------
    def test_turning_the_rule_on_mid_cut_starts_its_readings_in_a_row_again(self):
        self.kube(rule={**ON, "on": False})
        self.step(0.0, runtime=600)
        self.step(10.0, runtime=600)
        UPS._set(state="mains", runtime=4000.0, read_at=int(__import__("time").time()))
        RULE.save_rule({"on": True, "ack": True, "runtime_below_minutes": 15})
        for mono in range(20, 80, 10):
            self.step(float(mono), runtime=600)
        self.assertEqual(self.starts(), 0, "the readings before the save are not counted")
        self.step(80.0, runtime=600)
        self.assertEqual(self.starts(), 1, "a minute of readings after the save")

    # -- M2, M11, M12 ---------------------------------------------------------------
    def test_the_record_writes_name_their_key_every_time(self):
        import inspect
        for fn in (RULE._swap, RULE._mark):
            self.assertIs(inspect.signature(fn).parameters["key"].default, inspect.Parameter.empty, fn.__name__)

    def test_cancel_takes_no_body(self):
        import inspect
        self.assertEqual(list(inspect.signature(RULE.cancel).parameters), [])

    # -- M8, M9 ---------------------------------------------------------------------
    def test_every_rule_alert_link_is_written_out(self):
        import re
        source = open(RULE.__file__, encoding="utf-8").read()
        self.assertEqual(source.count('"href": href'), 0)
        self.assertGreaterEqual(len(re.findall(r'"href": "/system/cluster#clusterUps"', source)), 6)

    def test_the_countdown_says_when_the_shutdown_starts(self):
        self.kube()
        for mono in range(0, 70, 10):
            self.step(float(mono))
        [battery] = self.facts("ups:on-battery", 1_000_060)
        self.assertIn("The cluster shutdown starts in about 4 minutes unless power returns.", battery["body"])


class Review3(unittest.TestCase):
    """The third review's fixes (4 Dec), through step() with the shared fakes."""

    setUp = Stepped.setUp
    kube, step, stored, starts, unstarted_facts = Stepped.kube, Stepped.step, Stepped.stored, Stepped.starts, \
        Stepped.unstarted_facts
    reach_limit = Stepped.reach_limit
    facts = Review2.facts

    def elsewhere(self, body):
        """A save on another copy: this copy's own count of saves does not move."""
        saved = RULE._saved[0]
        try:
            return RULE.save_rule(body)
        finally:
            RULE._saved[0] = saved

    # -- B1, D3: a started or cancelled mark ends only with a fresh mains reading ----
    def run_started(self, kube):
        """A start, then its shutdown running for 400 s (longer than GAP)."""
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.assertEqual(self.starts(), 1)
        outage = self.stored(kube)["outage"]
        self.stub.journal = {"phase": "draining", "progress": 30, "deadline": 1_000_000 + 1800,
                             "origin": {"by": "ups", "outage": outage}}
        for mono in range(10, 410, 10):
            self.assertEqual(self.step(float(mono))["rule"]["hold"], "started", mono)
        return outage

    def test_a_rule_shutdown_cancelled_after_running_longer_than_gap_is_never_started_again(self):
        kube = self.kube()
        outage = self.run_started(kube)
        self.stub.cancelled = True          # an admin cancelled it from Shut down cluster
        for mono in range(410, 1200, 10):   # well past after_minutes of battery readings
            status = self.step(float(mono))
            if mono >= 440:                 # the look after LOOK_EVERY sees it
                self.assertEqual(status["rule"]["hold"], "cancelled", mono)
        self.assertEqual(self.starts(), 1, "at most one start in a power cut")
        self.assertEqual(self.stored(kube)["outage"], outage)
        self.stub.journal = {**self.stub.journal, "phase": "released"}     # recovered meanwhile
        self.step(1200.0, status="OL")
        self.reach_limit(1210.0)
        self.step(1210.0, status=AT_LIMIT)
        self.assertEqual(self.starts(), 2, "a fresh mains reading ends the cut")

    def test_a_rule_shutdown_that_failed_after_running_longer_than_gap_stays_said_and_is_never_started_again(self):
        kube = self.kube()
        outage = self.run_started(kube)
        for phase, rounds in (("failed", range(410, 800, 10)), ("released", range(800, 1200, 10))):
            self.stub.journal = {"phase": phase, "progress": 40, "deadline": 1_000_000 + 1800,
                                 "origin": {"by": "ups", "outage": outage}}
            for mono in rounds:
                status = self.step(float(mono))
                if mono >= 440:      # the look after LOOK_EVERY sees it
                    self.assertEqual(status["rule"]["hold"], "unstarted", (phase, mono))
                    self.assertEqual(len(self.unstarted_facts(1_000_000 + mono)), 1, (phase, mono))
                    self.assertEqual(self.facts("ups:shutdown-blocked", 1_000_000 + mono), [], (phase, mono))
        self.assertEqual(self.starts(), 1, "at most one start in a power cut")

    def test_a_cancel_holds_through_any_silence_until_a_fresh_mains_reading(self):
        kube = self.kube()
        self.step(0.0)
        self.step(10.0)
        RULE.cancel()
        for mono in range(20, 20 + 3600, 10):       # an hour with no answer from the UPS
            self.step(float(mono), fail=True)
        for mono in range(3620, 4400, 10):          # then the cut goes on, past the time limit
            status = self.step(float(mono), status=AT_LIMIT)
            self.assertEqual(status["rule"]["hold"], "cancelled", mono)
        self.assertEqual(self.starts(), 0)
        self.assertTrue(self.stored(kube)["cancelled"])
        self.step(4400.0, status="OL")
        self.assertEqual(self.stored(kube), {})

    # -- S1, D4: nothing counts while the rule is off; a turn-on counts from zero ----
    def test_low_runtime_readings_while_off_do_not_count_after_a_turn_on_on_another_copy(self):
        self.kube(rule={**ON, "on": False})
        for mono in range(0, 60, 10):
            self.step(float(mono), runtime=600)
        UPS._set(state="mains", runtime=4000.0, read_at=int(__import__("time").time()))
        self.elsewhere({"on": True, "ack": True, "runtime_below_minutes": 15})
        for mono in range(60, 120, 10):
            status = self.step(float(mono), runtime=600)
            self.assertEqual((self.starts(), status["rule"]["phase"]), (0, "counting"), mono)
        self.step(120.0, runtime=600)
        self.assertEqual(self.starts(), 1, "a minute of readings after the turn-on")

    def test_an_off_and_on_between_two_rounds_on_another_copy_counts_from_zero(self):
        kube = self.kube(rule={**ON, "runtime_below_minutes": 0})
        for mono in range(0, 210, 10):
            self.step(float(mono))
        self.assertEqual(self.stored(kube)["seconds"], 200.0)
        UPS._set(state="mains", runtime=4000.0, read_at=int(__import__("time").time()))
        self.elsewhere({"on": False})
        self.elsewhere({"on": True, "ack": True})
        status = self.step(210.0)
        self.assertEqual(self.starts(), 0, "the readings before the turn-on are not counted")
        self.assertEqual((status["rule"]["phase"], self.stored(kube)["seconds"]), ("counting", 0.0))
        self.assertEqual(status["rule"]["left"], 300.0, "the countdown starts at the turn-on")

    def test_decide_keeps_no_readings_in_a_row_while_the_rule_is_off(self):
        memory = mem()
        for n in range(3):
            _, _, memory = RULE.decide(seen("battery", ("OB",), runtime=30.0), {**ON, "on": False}, {}, memory, 10.0 * n,
                                       "new")
            self.assertEqual(memory, RULE.FORGOTTEN, n)

    # -- D2: a critical alert when the rule starts the shutdown ----------------------
    def test_a_started_shutdown_raises_one_critical_alert_until_the_cut_ends(self):
        self.kube()
        self.assertEqual(self.facts("ups:shutdown-started", 1_000_000), [])
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        [fact] = self.facts("ups:shutdown-started", 1_000_000)
        self.assertEqual((fact["severity"], fact["urgent"], fact["category"], fact["title"]),
                         ("critical", True, "outage", "The UPS rule started the cluster shutdown"))
        self.assertEqual(fact["href"], "/system/cluster#clusterUps")
        for mono in range(10, 200, 10):
            self.step(float(mono))
            self.assertEqual(len(self.facts("ups:shutdown-started", 1_000_000 + mono)), 1, mono)
        self.step(200.0, status="OL")
        self.assertEqual(self.facts("ups:shutdown-started", 1_000_200), [])

    def test_a_start_that_failed_raises_no_started_alert(self):
        self.kube()
        self.stub.refuse = OSError("the process died")
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.assertEqual(self.facts("ups:shutdown-started", 1_000_000), [])
        self.assertEqual(len(self.unstarted_facts(1_000_000)), 1)

    def test_the_started_alert_is_in_the_rules_alert_keys(self):
        self.assertIn("ups:shutdown-started", RULE.ALERT_KEYS)

    def test_the_first_battery_alert_waits_for_this_rounds_countdown(self):
        self.kube()
        self.step(0.0, status="OL")
        seen_mid_round = []
        real = RULE.rule_round

        def look_first(now, mono, **kw):
            seen_mid_round.append(UPS.alert_facts(now=now))     # the alert loop, between the read and the rule
            return real(now, mono, **kw)
        with mock.patch.object(RULE, "rule_round", side_effect=look_first):
            self.step(10.0)
        [mid] = seen_mid_round
        self.assertFalse([f for f in mid if f.get("key") == "ups:on-battery"],
                         "not raised from the reading before its countdown is known")
        [battery] = self.facts("ups:on-battery", 1_000_010)
        self.assertIn("The cluster shutdown starts in about 5 minutes unless power returns.", battery["body"])

    def test_a_battery_alert_is_never_held_longer_than_one_round(self):
        self.kube()
        self.step(0.0, status="OL")
        with mock.patch.object(RULE, "rule_round"):     # its part never ran for this reading
            self.step(10.0)
        self.assertEqual(self.facts("ups:on-battery", 1_000_010), [])
        self.assertEqual(len(self.facts("ups:on-battery", 1_000_010 + UPS.EVERY)), 1)

    # -- N1: a slow coordinator pod is not a failed start -----------------------------
    def test_a_rule_shutdown_still_preparing_after_two_minutes_is_running(self):
        kube = self.kube()
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        outage = self.stored(kube)["outage"]
        self.stub.journal = {"phase": "preparing", "progress": 0, "deadline": 1_000_000 + 1800,
                             "origin": {"by": "ups", "outage": outage}}
        for mono in range(10, 240, 10):
            status = self.step(float(mono))
            self.assertEqual(status["rule"]["hold"], "started", mono)
        self.assertEqual(self.unstarted_facts(1_000_230), [])
        self.assertGreaterEqual(RULE.START_GRACE, 240)



class Review4(unittest.TestCase):
    """The re-review of the third round (4 Dec), through step() with the shared fakes."""

    setUp = Stepped.setUp
    kube, step, stored, starts, unstarted_facts = Stepped.kube, Stepped.step, Stepped.stored, Stepped.starts, \
        Stepped.unstarted_facts
    reach_limit = Stepped.reach_limit
    facts = Review2.facts
    elsewhere = Review3.elsewhere

    def keys(self, now):
        return {f.get("key") for f in UPS.alert_facts(now=now)}

    def audited(self, event):
        return [c.args[0] for c in self.audit.call_args_list if c.args[0]["event"] == event]

    # -- 1: a hold of the store or the rule's round keeps what a mark's alert said ------
    def hold_rounds(self, kube, key, other, start):
        for mono in range(start, start + 70, 10):          # the store cannot be read for 7 rounds
            kube.fail(STORE, 500, times=1, method="GET")
            status = self.step(float(mono))
            self.assertEqual(status["rule"]["hold"], "store", mono)
            keys = self.keys(1_000_000 + mono)
            self.assertIn(key, keys, mono)
            self.assertNotIn(other, keys, mono)
        with mock.patch.object(RULE, "rule_round", side_effect=RuntimeError("boom")):
            for mono in range(start + 70, start + 140, 10):    # the rule's round fails for 7 rounds
                status = self.step(float(mono))
                self.assertEqual(status["rule"]["hold"], "error", mono)
                keys = self.keys(1_000_000 + mono)
                self.assertIn(key, keys, mono)
                self.assertNotIn(other, keys, mono)

    def test_a_started_alert_holds_through_a_store_or_round_that_fails(self):
        kube = self.kube()
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.assertIn("ups:shutdown-started", self.keys(1_000_000))
        self.hold_rounds(kube, "ups:shutdown-started", "ups:shutdown-not-started", 10)
        self.assertEqual(self.starts(), 1)

    def test_a_not_started_alert_holds_through_a_store_or_round_that_fails(self):
        kube = self.kube()
        self.stub.refuse = OSError("the process died")
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.stub.refuse = None
        self.assertIn("ups:shutdown-not-started", self.keys(1_000_000))
        self.hold_rounds(kube, "ups:shutdown-not-started", "ups:shutdown-started", 10)
        self.assertEqual(self.starts(), 1)

    # -- 2: a failed start is kept in the record, not only in this copy's memory --------
    def test_a_failed_start_stays_said_after_this_copy_forgets(self):
        kube = self.kube()
        self.stub.refuse = OSError("the process died")      # start() raised: nothing behind the mark
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.stub.refuse = None
        self.assertEqual(self.stored(kube)["failed"], self.stored(kube)["started"])
        self.assertEqual(len(self.audited("ups-shutdown-unstarted")), 1)
        for forgetting in (RULE.forget, lambda: self.elsewhere({"after_minutes": 6})):
            forgetting()
            RULE.forget()
            for mono in range(10, 400, 10):     # within START_GRACE and past it
                status = self.step(float(mono))
                self.assertEqual(status["rule"]["hold"], "unstarted", mono)
                keys = self.keys(1_000_000 + mono)
                self.assertNotIn("ups:shutdown-started", keys, mono)
                self.assertIn("ups:shutdown-not-started", keys, mono)
        self.assertEqual(len(self.audited("ups-shutdown-unstarted")), 1, "one audit line for the failed start")
        self.assertEqual(self.starts(), 1)

    # -- 4: a turn-on drops the count before it saves the rule --------------------------
    def test_a_turn_on_whose_rule_cannot_be_saved_leaves_the_rule_off(self):
        kube = self.kube(rule={**ON, "on": False, "runtime_below_minutes": 0},
                         countdown={"outage": "o", "rule": FP, "seconds": 200.0, "at": WALL, "seq": 3})
        kube.fail(STORE, 500, times=10, method="PUT", skip=1)     # the first write goes through, no other
        with self.assertRaises(Exception):
            RULE.save_rule({"on": True, "ack": True})
        kube.stop_failing()
        self.assertFalse(RULE.load_rule()["on"], "the rule is not on with an old count behind it")

    def test_a_turn_on_whose_count_cannot_be_dropped_saves_nothing(self):
        stored = {"outage": "o", "rule": FP, "seconds": 200.0, "at": WALL, "seq": 3}
        kube = self.kube(rule={**ON, "on": False, "runtime_below_minutes": 0}, countdown=stored)
        kube.fail(STORE, 500, times=10, method="PUT")             # no write goes through
        with self.assertRaises(Exception):
            RULE.save_rule({"on": True, "ack": True})
        kube.stop_failing()
        self.assertFalse(RULE.load_rule()["on"])
        self.assertEqual(self.stored(kube), stored, "nothing was saved")

    # -- round 3, 1: a failed start only loses its grace; the journal still decides -------
    def test_a_start_that_raised_after_its_shutdown_began_is_running_on_every_copy(self):
        kube = self.kube()

        def lost_reply():
            self.stub.journal = {"phase": "preparing", "progress": 0, "deadline": 1_000_000 + 1800,
                                 "origin": {"by": "ups", "outage": self.stored(kube)["outage"]}}
        self.stub.on_start = lost_reply
        self.stub.refuse = OSError("the reply to the pod's create was lost")
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.stub.refuse = None
        self.assertIn("failed", self.stored(kube))
        # The coordinator came up after all and reports progress.
        self.stub.journal = {**self.stub.journal, "phase": "draining", "progress": 30}
        for forgetting in (lambda: None, RULE.forget):
            forgetting()
            for mono in range(10, 120, 10):
                status = self.step(float(mono))
            self.assertEqual(status["rule"]["hold"], "started")
            keys = self.keys(1_000_110)
            self.assertIn("ups:shutdown-started", keys)
            self.assertNotIn("ups:shutdown-not-started", keys)
        self.assertEqual(self.starts(), 1)

    def test_a_failed_start_stuck_in_its_first_step_is_none_at_once_even_after_a_forget(self):
        kube = self.kube()

        def wrote_then_failed():
            self.stub.journal = {"phase": "preparing", "progress": 0, "deadline": 1_000_000 + 1800,
                                 "origin": {"by": "ups", "outage": self.stored(kube)["outage"]}}
        self.stub.on_start = wrote_then_failed
        self.stub.refuse = OSError("the coordinator pod could not be created")
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.stub.refuse = None
        RULE.forget()
        status = self.step(10.0)             # well within START_GRACE
        self.assertEqual(status["rule"]["hold"], "unstarted")
        self.assertNotIn("ups:shutdown-started", self.keys(1_000_010))

    # -- round 3, 2: a hold that cannot tell keeps "nothing said" after a cancel ----------
    def test_after_an_admin_cancelled_the_rules_shutdown_an_unreadable_record_raises_no_started_alert(self):
        self.kube()
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.stub.cancelled = True              # cancelled from Shut down cluster
        for mono in range(10, 60, 10):
            status = self.step(float(mono))
        self.assertEqual(status["rule"]["hold"], "cancelled")
        with mock.patch.object(Stub, "read", side_effect=OSError("timed out")):
            for mono in range(60, 200, 10):
                status = self.step(float(mono))
                self.assertNotIn("ups:shutdown-started", self.keys(1_000_000 + mono), mono)
        self.assertEqual(status["rule"]["hold"], "journal")


    # -- round 4: a new leader with no memory guesses from the record's failed start ------
    def test_a_new_leader_that_cannot_read_the_journal_says_a_recorded_failed_start_as_not_started(self):
        kube = self.kube()
        self.stub.refuse = OSError("the process died")
        self.reach_limit(0.0)
        self.step(0.0, status=AT_LIMIT)
        self.stub.refuse = None
        self.assertIn("failed", self.stored(kube))
        RULE.forget()
        UPS.reset("standby")                    # a new leader: nothing of the last view
        with mock.patch.object(Stub, "read", side_effect=OSError("timed out")):
            for mono in range(10, 60, 10):
                status = self.step(float(mono))
                self.assertEqual(status["rule"]["hold"], "journal", mono)
                keys = self.keys(1_000_000 + mono)
                self.assertIn("ups:shutdown-not-started", keys, mono)
                self.assertNotIn("ups:shutdown-started", keys, mono)


if __name__ == "__main__":
    unittest.main()
