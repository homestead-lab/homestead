"""Practise UPS shutdown: the UPS rule's own code, end to end, against a
made-up power cut, stopping at the last step before anything changes. It can
never start the cluster shutdown: it is given only the shutdown's record and
review, which read, and these tests check that start() is never called, for
every trigger, and that no code of it names a start. No test here reaches a
real cluster, UPS or shutdown: the shared fake API and a stub shutdown."""
import ast
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import homestead_alerts as ALERTS  # noqa: E402
import homestead_push as PUSH  # noqa: E402
import homestead_quiet_hours as QUIET  # noqa: E402
import homestead_ups as UPS  # noqa: E402
import homestead_ups_practice as PRACTICE  # noqa: E402
import homestead_ups_rule as RULE  # noqa: E402
from fakes.kube import Kube  # noqa: E402
from test_ups_rule import AT_LIMIT, MARKER, ON, STORE, Stub, configmap  # noqa: E402

READING = {"power": "mains", "runtime": 2400.0, "charge": 100.0, "load": 20.0, "model": "Example UPS",
           "driver": "usbhid-ups", "flags": ["OL"]}


class Practice(unittest.TestCase):
    def setUp(self):
        UPS.reset()
        RULE.forget()
        self.addCleanup(UPS.reset)
        self.addCleanup(RULE.forget)
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(PRACTICE._runs.update, running=False, at=[], unended=False)
        PRACTICE._runs.update(running=False, at=[], unended=False)
        mock.patch.object(UPS, "_share").start()
        mock.patch.object(UPS, "_is_leader", return_value=True).start()
        self.read = mock.patch.object(UPS, "read_ups", return_value=dict(READING)).start()
        self.stub = Stub()
        mock.patch.object(RULE, "_shutdown", side_effect=lambda: self.stub).start()
        mock.patch.object(RULE, "_reader", side_effect=lambda: self.stub).start()
        mock.patch.object(RULE, "_audit").start()
        self.data = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.data, ignore_errors=True))
        mock.patch.object(ALERTS, "DATA_DIR", self.data).start()
        self.raised = []
        real_observe = ALERTS.observe

        def observe(results, now=None):
            fresh = real_observe(results, now)
            self.raised.append((results, fresh))
            return fresh
        self.observe = mock.patch.object(ALERTS, "observe", side_effect=observe).start()
        self.withdrawn = []
        real_withdraw = ALERTS.withdraw

        def withdraw(key, title, body, now=None):
            entry = real_withdraw(key, title, body, now)
            self.withdrawn.append((key, title, body, entry))
            return entry
        mock.patch.object(ALERTS, "withdraw", side_effect=withdraw).start()
        # Pushes go to admins only (D1): no real person or device here.
        mock.patch.object(PRACTICE, "_admins", return_value={"ada"}).start()
        self.send = mock.patch.object(PUSH, "send", return_value={"sent": 0, "removed": 0, "statuses": []}).start()

    def kube(self, rule=None, **kw):
        kube = Kube(configmap(rule={**ON, "on": False} if rule is None else rule, **kw))
        self.enterContext(kube)
        return kube

    def practise(self, trigger="time"):
        return PRACTICE.ROUTES[("POST", "/api/ups/practice")][1](type("R", (), {"body": {"trigger": trigger}})())

    def keys_raised(self):
        return [f["key"] for results, _ in self.raised for facts in results.values() for f in facts]

    # -- each trigger, end to end, never a start -----------------------------------
    def test_every_trigger_reaches_the_shutdown_would_start_now_and_start_is_never_called(self):
        for trigger in PRACTICE.TRIGGERS:
            self.stub = Stub()
            self.stub.start = mock.Mock(side_effect=AssertionError("start() was called"))
            kube = self.kube()
            PRACTICE._runs.update(running=False, at=[])
            got = self.practise(trigger)
            self.assertEqual((got["outcome"], got["words"]), ("start", "The shutdown would start now."), trigger)
            self.stub.start.assert_not_called()
            self.assertEqual(self.stub.reviews, 1, trigger)
            self.assertEqual(got["plan"], {"hosts": 0, "apps": 0, "volumes": 0, "vms": 0})
            data = kube.object(STORE)["data"]
            self.assertNotIn("countdown.json", data, "the real countdown is never touched")
            self.assertEqual(json.loads(data[PRACTICE.PRACTICE_KEY]), {}, "the practice record is cleared at the end")
        self.assertEqual(got["trigger"], "runtime")

    def test_the_practice_walks_the_rules_real_records_in_its_own_key(self):
        kube = self.kube()
        written = []
        kube.react("PUT", STORE, lambda method, path, body: written.append(dict(body["data"])) or None)
        got = self.practise("time")
        practice = [json.loads(w[PRACTICE.PRACTICE_KEY]) for w in written if PRACTICE.PRACTICE_KEY in w]
        self.assertTrue(any(p.get("outage", "").startswith("practice-") and "seconds" in p for p in practice), practice)
        self.assertTrue(any(p.get("started") for p in practice), "the start is marked, in the practice record")
        self.assertTrue(all("countdown.json" not in w for w in written))
        self.assertEqual((got["reason"], got["readings"]), ("On battery for 5 minutes", 31))

    def test_time_on_battery_is_simulated_not_waited_for(self):
        self.kube(rule={**ON, "on": False, "after_minutes": 120})
        got = self.practise("time")
        self.assertEqual((got["outcome"], got["after"]), ("start", 7200))
        self.assertEqual(got["reason"], "On battery for 120 minutes")

    def test_the_runtime_trigger_is_practised_only_when_it_is_set(self):
        self.kube(rule={**ON, "on": False, "runtime_below_minutes": 0})
        with self.assertRaisesRegex(ValueError, "The runtime limit is off"):
            self.practise("runtime")
        got = self.practise("time")
        self.assertEqual(got["outcome"], "start")

    def test_it_runs_whether_the_rule_is_on_or_off(self):
        for on in (True, False):
            self.kube(rule={**ON, "on": on})
            PRACTICE._runs.update(running=False, at=[])
            self.assertEqual(self.practise("time")["outcome"], "start", on)

    def test_a_blocked_review_says_how_many_checks_and_names_them_to_the_admin_only(self):
        self.kube()
        self.stub = Stub(ready=False, blockers=[f"Finish or recover job: {MARKER}", "Host node-a is not ready"])
        got = self.practise("time")
        self.assertEqual((got["outcome"], got["words"]), ("blocked", "The shutdown would be blocked by 2 checks."))
        self.assertEqual(got["blockers"], [f"Finish or recover job: {MARKER}", "Host node-a is not ready"])
        self.assertIn("ups-practice:shutdown-blocked", self.keys_raised())
        pushed = json.dumps([fresh for _, fresh in self.raised]) + json.dumps([w[:3] for w in self.withdrawn])
        self.assertNotIn(MARKER, pushed)
        self.assertIn("blocked by 2 checks", pushed)

    def test_a_review_that_raises_is_one_blocking_check_in_fixed_words(self):
        self.kube()
        self.stub.review = mock.Mock(side_effect=RuntimeError(MARKER))
        got = self.practise("time")
        self.assertEqual((got["outcome"], got["words"]), ("blocked", "The shutdown would be blocked by 1 check."))
        self.assertNotIn(MARKER, json.dumps(got))

    # -- what reaches a phone ------------------------------------------------------
    def test_the_alert_a_real_countdown_sends_is_sent_as_practice_and_ends_with_the_run(self):
        self.kube()
        self.practise("time")
        [(results, fresh)] = self.raised[:1]
        self.assertEqual(list(results), ["ups-practice"])
        [entry] = fresh
        self.assertEqual((entry["key"], entry["title"], entry["severity"], entry["category"]),
                         ("ups-practice:on-battery", "Practice: The UPS is on battery", "degraded", "outage"))
        self.assertTrue(entry["admins"], "for admins only")
        self.assertTrue(entry["body"].startswith("Practice only: no power was cut and nothing shuts down."), entry["body"])
        self.assertIn("The cluster shutdown starts in about 5 minutes unless power returns.", entry["body"])
        self.assertLessEqual(len(entry["body"]), 240)
        ended = {w[0]: w for w in self.withdrawn}
        self.assertEqual(set(ended), set(PRACTICE.ALERT_KEYS))
        self.assertEqual(ended["ups-practice:on-battery"][3]["title"], "Practice: The UPS shutdown practice ended")
        self.assertEqual(ALERTS.active(), [], "nothing of the practice stays raised")

    def test_it_never_touches_the_real_alerts_countdown_or_marks(self):
        kube = self.kube(rule=ON)
        UPS.STATUS["rule"] = before = {**RULE.IDLE, "on": True, "phase": "idle"}
        self.practise("time")
        for results, _ in self.raised:
            self.assertEqual(list(results), ["ups-practice"])
        self.assertTrue(all(w[0].startswith("ups-practice:") for w in self.withdrawn))
        self.assertIs(UPS.STATUS["rule"], before)
        self.assertNotIn("countdown.json", kube.object(STORE)["data"])
        self.assertEqual(RULE._memory["streak"], 0)

    # -- when it refuses -------------------------------------------------------------
    def test_it_refuses_during_a_real_power_cut_or_shutdown(self):
        UPS._set(state="battery")
        self.kube()
        with self.assertRaisesRegex(ValueError, "The UPS is on battery"):
            self.practise()
        UPS.reset()
        self.kube(countdown={"outage": "cut-1", "rule": RULE.fingerprint(ON), "seconds": 20.0})
        with self.assertRaisesRegex(ValueError, "A UPS countdown is running"):
            self.practise()
        self.kube()
        self.stub.journal = {"phase": "draining"}
        with self.assertRaisesRegex(ValueError, "A cluster shutdown record exists"):
            self.practise()
        self.stub.journal = {"phase": "released"}       # an earlier shutdown, over
        self.assertEqual(self.practise()["outcome"], "start")
        self.read.return_value = {**READING, "power": "battery", "flags": ["OB"]}
        with self.assertRaisesRegex(ValueError, "The UPS is on battery"):
            self.practise()

    def test_a_real_cut_during_a_practice_run_stops_it_and_the_real_rule_takes_over(self):
        kube = self.kube(rule=ON)
        real_review = self.stub.review

        def review():
            UPS._set(state="battery", read_at=1_000_000)     # the loop read OB meanwhile
            return real_review()
        self.stub.review = review
        got = self.practise("time")
        self.assertEqual(got["outcome"], "stopped")
        self.assertEqual(got["words"], "A real power cut began, so the practice stopped. The UPS rule takes over.")
        self.assertEqual(self.stub.calls, [])
        self.assertEqual(json.loads(kube.object(STORE)["data"][PRACTICE.PRACTICE_KEY]), {})
        # The real rule, with nothing from the practice.
        self.stub.review = real_review
        self.assertEqual(RULE._memory["streak"], 0)
        for mono in range(0, 310, 10):      # battery readings up to the time limit
            UPS.step(1_000_000 + mono, leading=True, read=lambda cfg: UPS.reading({"ups.status": AT_LIMIT}),
                     beat=lambda *a, **k: None, clock=lambda m=float(mono): m)
        self.assertEqual(len(self.stub.calls), 1)
        real = json.loads(kube.object(STORE)["data"]["countdown.json"])
        self.assertFalse(real["outage"].startswith("practice-"))

    def test_one_at_a_time_and_a_few_an_hour(self):
        self.kube()
        PRACTICE._runs.update(running=True)
        with self.assertRaisesRegex(ValueError, "A practice run is going"):
            self.practise()
        PRACTICE._runs.update(running=False)
        for _ in range(PRACTICE.LIMIT):
            self.assertEqual(self.practise()["outcome"], "start")
        reply = self.practise()
        self.assertEqual(reply.code, 429)
        self.assertEqual(self.stub.reviews, PRACTICE.LIMIT)

    def test_a_copy_that_does_not_lead_says_to_try_again_and_touches_nothing(self):
        # With two or more copies, about half the presses reach one that does
        # not lead: a short answer the dialog shows as such, to press again.
        self.kube()
        with mock.patch.object(UPS, "_is_leader", return_value=False):
            reply = self.practise()
        self.assertEqual(reply.code, 503)
        self.assertEqual(reply.body, {"error": "This copy of Homestead does not lead the cluster, so it cannot run a "
                                               "practice. Try again in a moment.", "retry": True})
        self.assertIn(("Retry-After", "2"), reply.headers)
        import homestead_routes as ROUTER
        for header in reply.headers:
            ROUTER.check_header(*header)
        self.assertEqual((self.stub.reviews, self.read.call_count), (0, 0))
        self.assertEqual(self.withdrawn, [], "a run going on the leading copy keeps its alerts")
        self.assertEqual((PRACTICE._runs["at"], PRACTICE._runs["running"]), ([], False), "not counted")
        self.assertEqual(self.practise()["outcome"], "start", "the leading copy runs it")

    def test_it_needs_a_ups_and_a_trigger_it_knows(self):
        self.kube(host="")
        with self.assertRaisesRegex(ValueError, "Set up the UPS"):
            self.practise()
        self.kube()
        for trigger in ("cosmic-rays", "low-battery", "fsd"):
            with self.assertRaisesRegex(ValueError, "Pick what to practise: time on battery or runtime."):
                self.practise(trigger)

    # -- what the rule would see now --------------------------------------------------
    def test_it_reads_the_ups_once_and_shows_what_the_rule_would_see(self):
        self.kube()
        self.read.return_value = {**READING, "runtime": 720.0, "driver": "dummy-ups"}
        got = self.practise("time")
        self.assertEqual(self.read.call_count, 1)
        self.assertEqual(got["reading"], {"state": "mains", "runtime": 720.0, "charge": 100.0, "flags": ["OL"],
                                          "driver": "dummy-ups"})

    def test_a_ups_that_cannot_be_read_is_said_in_fixed_words(self):
        self.kube()
        self.read.side_effect = OSError(MARKER)
        got = self.practise("time")
        self.assertEqual(got["reading"], {"error": "The UPS could not be read. The connection failed (OSError)."})
        self.assertEqual(got["outcome"], "start", "the practice itself goes on")

    # -- it cannot start the shutdown --------------------------------------------------
    def test_no_code_of_the_practice_names_a_start(self):
        source = open(PRACTICE.__file__, encoding="utf-8").read()
        tree = ast.parse(source)
        attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        self.assertNotIn("start", attrs)
        self.assertTrue({"_attempt", "trigger", "CONFIRM"}.isdisjoint(attrs | names))
        # What it shares with the rule reads only.
        rule = ast.parse(open(RULE.__file__, encoding="utf-8").read())
        check = next(n for n in rule.body if isinstance(n, ast.FunctionDef) and n.name == "check")
        self.assertNotIn("start", {n.attr for n in ast.walk(check) if isinstance(n, ast.Attribute)})

    def test_what_the_practice_is_given_of_the_shutdown_has_no_start(self):
        given = PRACTICE._review_only()
        self.assertFalse(hasattr(given, "start"))
        self.assertEqual(sorted(PRACTICE.ReviewOnly.__slots__), ["review", "state"])
        with self.assertRaises(AttributeError):
            given.start = lambda *a, **k: None

    # -- the route ------------------------------------------------------------------
    def test_the_route_is_admin(self):
        self.assertEqual({k: v[0] for k, v in PRACTICE.ROUTES.items()}, {("POST", "/api/ups/practice"): "admin"})
        import homestead_routes as ROUTER
        self.assertIn("homestead_ups_practice", ROUTER.MODULES)

    def test_a_new_term_ends_a_practice_alert_a_crash_left(self):
        import homestead_leader as LEADER
        self.assertIn(PRACTICE._leftovers, LEADER._listeners)
        ALERTS.observe({"ups-practice": [{"key": "ups-practice:on-battery", "category": "outage", "severity": "critical",
                                          "urgent": True, "title": "Practice: The UPS is on battery", "body": "x"}]})
        self.assertEqual(len(ALERTS.active()), 1)
        PRACTICE._leftovers()
        self.assertEqual(ALERTS.active(), [])
        PRACTICE._runs.update(running=True)
        ALERTS.observe({"ups-practice": [{"key": "ups-practice:on-battery", "category": "outage", "severity": "critical",
                                          "urgent": True, "title": "Practice: The UPS is on battery", "body": "x"}]})
        PRACTICE._leftovers()
        self.assertEqual(len(ALERTS.active()), 1, "a run that is going keeps its alert")


class PracticeReview2(unittest.TestCase):
    """The second review's fixes to the practice run."""

    setUp = Practice.setUp
    kube, practise, keys_raised = Practice.kube, Practice.practise, Practice.keys_raised

    def test_low_battery_on_mains_is_said_in_the_result(self):
        self.kube()
        self.read.return_value = {**READING, "flags": ["LB", "OL"]}
        got = self.practise("time")
        self.assertTrue(got["lb_on_mains"])
        self.assertIn("The battery may need replacing.", got["lb_words"])
        self.read.return_value = dict(READING)
        self.assertFalse(self.practise("time")["lb_on_mains"])

    def test_a_refusal_after_the_checks_does_not_count_toward_the_limit(self):
        self.kube()
        self.read.return_value = {**READING, "power": "battery", "flags": ["OB"]}
        for _ in range(PRACTICE.LIMIT + 2):
            with self.assertRaisesRegex(ValueError, "The UPS is on battery"):
                self.practise()
        self.assertEqual(PRACTICE._runs["at"], [])

    def test_the_practice_blocked_alert_promises_no_second_look(self):
        self.kube()
        self.stub = Stub(ready=False, blockers=["a", "b"])
        self.practise("time")
        bodies = [f["body"] for results, _ in self.raised for facts in results.values() for f in facts]
        self.assertTrue(any("blocked by 2 checks" in b for b in bodies))
        self.assertFalse(any("checks again" in b for b in bodies))

    def test_what_the_practice_is_given_holds_plain_functions(self):
        given = PRACTICE._review_only()
        for fn in (given.state, given.review):
            self.assertFalse(hasattr(fn, "__self__"))
        self.assertEqual(given.review(), self.stub.plan)

    def test_an_end_that_failed_is_tried_again_at_the_next_round(self):
        self.kube()
        real = PRACTICE._end_alerts
        with mock.patch.object(PRACTICE, "_end_alerts", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.practise("time")
        self.assertTrue(PRACTICE._runs["unended"])
        self.assertEqual(len(ALERTS.active(admins=True)), 1, "still raised")
        self.assertIn(PRACTICE._end_if_left, UPS.ROUND_HOOKS)
        ticks = iter([0.0, 0.0])
        with mock.patch.object(PRACTICE, "_end_alerts", side_effect=real):
            UPS.step(1_000_000, leading=True, read=lambda cfg: UPS.reading({"ups.status": "OL"}),
                     beat=lambda *a, **k: None, clock=lambda: next(ticks))
        self.assertEqual(ALERTS.active(), [])
        self.assertFalse(PRACTICE._runs["unended"])

    def test_the_practice_alert_link_is_written_out(self):
        source = open(PRACTICE.__file__, encoding="utf-8").read()
        self.assertIn('"href": "/system/cluster#clusterUps"', source)



class PracticeReview3(unittest.TestCase):
    """D1 (4 Dec): practice alerts reach admins only, and are not critical, so
    quiet hours hold their pushes like any other that is not critical."""

    setUp = Practice.setUp
    kube, practise = Practice.kube, Practice.practise

    def bell(self, role):
        mock.patch.object(ALERTS, "DEVICES", [lambda user: []]).start()
        mock.patch.object(ALERTS, "AGENTS", [lambda: None]).start()
        mock.patch.object(ALERTS, "HEALTH", [lambda: None]).start()
        return ALERTS.ROUTES[("GET", "/api/alerts")][1](type("R", (), {"user": "someone", "role": role})())

    def test_every_practice_alert_is_for_admins_and_not_critical(self):
        self.kube()
        self.stub = Stub(ready=False, blockers=["a"])
        self.practise("time")
        facts = [f for results, _ in self.raised for facts in results.values() for f in facts]
        self.assertEqual({f["key"] for f in facts}, set(PRACTICE.ALERT_KEYS))
        for fact in facts:
            self.assertEqual((fact["severity"], fact.get("admins")), ("degraded", True), fact["key"])

    def test_the_bell_shows_practice_alerts_to_admins_only(self):
        ALERTS.observe({"ups-practice": [PRACTICE._fact("on-battery", "The UPS is on battery", "x")]})
        for role in ("viewer", "operator"):
            got = self.bell(role)
            self.assertEqual([a["key"] for a in got["active"]], [], role)
            self.assertEqual([a["key"] for a in got["log"]], [], role)
        got = self.bell("admin")
        self.assertEqual([a["key"] for a in got["active"]], ["ups-practice:on-battery"])
        self.assertEqual([a["key"] for a in got["log"]], ["ups-practice:on-battery"])
        self.assertEqual(ALERTS.active(), [], "nothing else that reads alerts sees it")
        self.assertEqual(ALERTS.log()["alerts"], [])

    def test_a_practice_push_wakes_only_admins_devices_and_is_not_high_urgency(self):
        self.kube()
        self.practise("time")
        [call] = self.send.call_args_list
        wants = call.args[0]
        self.assertTrue(wants({"user": "ada", "categories": ["outage"]}))
        self.assertFalse(wants({"user": "vic", "categories": ["outage"]}), "not an admin")
        self.assertFalse(wants({"user": "ada", "categories": ["jobs"]}), "a device that does not want it")
        self.assertEqual(call.kwargs.get("urgency", "normal"), "normal")

    def test_quiet_hours_hold_a_practice_push(self):
        self.kube()
        with mock.patch.object(QUIET, "hold", side_effect=lambda visible, wanted, now, lock=None:
                               {user: [] for user in visible}) as hold:
            self.practise("time")
        self.assertEqual(list(hold.call_args.args[0]), ["ada"])
        [call] = self.send.call_args_list
        self.assertFalse(call.args[0]({"user": "ada", "categories": ["outage"]}), "held for the night")

    def test_the_admins_are_the_accounts_with_the_admin_role(self):
        mock.patch.stopall()
        import homestead_auth as AUTH
        with mock.patch.object(AUTH, "list_users", return_value=[{"name": "ada", "role": "admin"},
                                                                  {"name": "olly", "role": "operator"},
                                                                  {"name": "vic", "role": "viewer"}]):
            self.assertEqual(PRACTICE._admins(), {"ada"})

    def test_a_device_is_handed_practice_lines_only_when_its_person_is_an_admin(self):
        ALERTS.observe({"ups-practice": [PRACTICE._fact("on-battery", "The UPS is on battery", "x")]})
        rows = [{"user": user, "endpoint": f"https://fcm.googleapis.com/{user}", "categories": ["outage"],
                 "cursor": 0, "device": "phone", "created": 0} for user in ("ada", "vic")]
        mock.patch.object(PUSH, "_read", return_value=rows).start()
        mock.patch.object(PUSH, "advance").start()
        route = PUSH.ROUTES[("POST", "/api/alerts/pending")][1]

        def handed(user, role):
            request = type("R", (), {"user": user, "role": role,
                                     "body": {"endpoint": f"https://fcm.googleapis.com/{user}", "confirm_delivery": True}})()
            return [a["key"] for a in route(request)["alerts"]]
        self.assertEqual(handed("vic", "viewer"), [])
        self.assertEqual(handed("ada", "admin"), ["ups-practice:on-battery"])


    def test_a_push_that_fails_never_stops_the_run(self):
        self.kube()
        with mock.patch.object(PUSH, "wake", side_effect=OSError("the push service is down")):
            got = self.practise("time")
        self.assertEqual(got["outcome"], "start")
        self.assertEqual(ALERTS.active(admins=True), [], "its alerts still end with the run")

    def test_quiet_hours_set_for_tonight_hold_a_practice_push(self):
        import datetime
        import homestead_shared as SHARED
        self.kube()
        mock.patch.object(SHARED, "DIR", self.data).start()
        mock.patch.object(PUSH, "DATA_DIR", self.data).start()
        device = {"user": "ada", "endpoint": "https://fcm.googleapis.com/ada", "categories": ["outage"],
                  "cursor": 0, "device": "phone", "created": 0}
        mock.patch.object(PUSH, "_read", return_value=[device]).start()
        now = datetime.datetime.now(datetime.timezone.utc)
        clock = lambda t: t.strftime("%H:%M")
        QUIET.save("ada", {"on": True, "start": clock(now - datetime.timedelta(hours=2)),
                           "end": clock(now + datetime.timedelta(hours=2)), "days": list(range(7)), "tz": "UTC"},
                   now.timestamp())
        self.practise("time")
        [call] = self.send.call_args_list
        self.assertFalse(call.args[0](device), "a practice push is not critical: the night holds it")


if __name__ == "__main__":
    unittest.main()
