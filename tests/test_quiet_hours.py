"""Quiet hours: when they hold pushes, what they hold, and the one push that ends them."""
import datetime
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_alerts as ALERTS
import homestead_push as PUSH
import homestead_quiet_hours as Q
import homestead_shared as SHARED

UTC = datetime.timezone.utc


def at(*parts):
    return int(datetime.datetime(*parts, tzinfo=UTC).timestamp())


EVERY = list(range(7))


def setting(start="23:00", end="07:00", days=EVERY, tz="UTC", on=True):
    return {"on": on, "start": start, "end": end, "days": list(days), "tz": tz}


NIGHT, DAY = at(2026, 1, 15, 3), at(2026, 1, 15, 12)      # Thursday 15 January 2026


class WindowTests(unittest.TestCase):
    def test_a_night_belongs_to_the_day_it_starts(self):
        r = setting(days=[4])                                  # Friday
        self.assertEqual((at(2026, 1, 16, 23), at(2026, 1, 17, 7)), Q.window(r, at(2026, 1, 16, 23)))
        self.assertIsNotNone(Q.window(r, at(2026, 1, 17, 6, 59)))
        self.assertIsNone(Q.window(r, at(2026, 1, 17, 7)))
        self.assertIsNone(Q.window(r, at(2026, 1, 17, 23, 30)))  # Saturday night: not chosen
        self.assertIsNone(Q.window(r, at(2026, 1, 16, 22, 59)))
        self.assertIsNone(Q.window(r, at(2026, 1, 15, 23, 30)))  # Thursday night: not chosen

    def test_a_window_inside_one_day(self):
        r = setting(start="13:00", end="15:30")
        self.assertEqual((at(2026, 1, 15, 13), at(2026, 1, 15, 15, 30)), Q.window(r, at(2026, 1, 15, 14)))
        self.assertIsNone(Q.window(r, at(2026, 1, 15, 15, 30)))

    def test_clocks_forward_an_end_they_skip_is_when_they_change(self):
        # London, 29 March 2026: 01:00 GMT becomes 02:00 BST at 01:00 UTC; 01:30 never happens.
        r = setting(start="23:00", end="01:30", tz="Europe/London")
        self.assertEqual((at(2026, 3, 28, 23), at(2026, 3, 29, 1)), Q.window(r, at(2026, 3, 29, 0, 59)))
        self.assertIsNone(Q.window(r, at(2026, 3, 29, 1)))
        self.assertIsNone(Q.window(r, at(2026, 3, 29, 21, 59)))
        self.assertIsNotNone(Q.window(r, at(2026, 3, 29, 22)))   # Sunday 23:00 BST

    def test_clocks_forward_a_start_they_skip_is_when_they_change(self):
        r = setting(start="01:30", end="07:00", tz="Europe/London")
        self.assertIsNone(Q.window(r, at(2026, 3, 29, 0, 59)))
        self.assertEqual((at(2026, 3, 29, 1), at(2026, 3, 29, 6)), Q.window(r, at(2026, 3, 29, 1)))

    def test_clocks_back_an_end_they_repeat_is_its_first_time(self):
        # London, 25 October 2026: 02:00 BST becomes 01:00 GMT at 01:00 UTC; 01:00-01:59 happens twice.
        r = setting(start="23:00", end="01:30", tz="Europe/London")
        self.assertEqual((at(2026, 10, 24, 22), at(2026, 10, 25, 0, 30)), Q.window(r, at(2026, 10, 25, 0, 29)))
        self.assertIsNone(Q.window(r, at(2026, 10, 25, 0, 30)))
        self.assertIsNone(Q.window(r, at(2026, 10, 25, 1, 10)))  # 01:10 GMT, the second time round

    def test_clocks_back_a_start_they_repeat_is_its_first_time(self):
        r = setting(start="01:15", end="07:00", tz="Europe/London")
        self.assertEqual((at(2026, 10, 25, 0, 15), at(2026, 10, 25, 7)), Q.window(r, at(2026, 10, 25, 1, 5)))

    def test_a_zone_ahead_of_utc_counts_its_own_date(self):
        # 10:30 UTC on Thursday 15 January is 23:30 in Auckland (UTC+13), Thursday night.
        self.assertIsNotNone(Q.window(setting(days=[3], tz="Pacific/Auckland"), at(2026, 1, 15, 10, 30)))
        self.assertIsNone(Q.window(setting(days=[2], tz="Pacific/Auckland"), at(2026, 1, 15, 10, 30)))

    def test_off_or_an_unknown_zone_is_never_quiet(self):
        self.assertIsNone(Q.window(setting(on=False), NIGHT))
        self.assertIsNone(Q.window(setting(tz="Mars/Olympus"), NIGHT))


class DataDir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for target, name, value in ((SHARED, "DIR", self.tmp.name), (ALERTS, "DATA_DIR", self.tmp.name),
                                    (PUSH, "DATA_DIR", self.tmp.name), (Q, "_failed", [None]), (Q, "_said", [0.0, 0.0])):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def file(self):
        with open(os.path.join(self.tmp.name, Q.FILE), encoding="utf-8") as handle:
            return json.load(handle)

    def held(self, user):
        """The log ids of a person's held copies, in the ledger's order (duplicates show)."""
        return [e["id"] for e in (self.file()["users"].get(user) or {}).get("held") or []]

    def held_ids(self, user):
        return set(self.held(user))

    def kept(self, user, lines, now, latest=None):
        """The ids of lines a device of this person is not handed (push's HIDE hook, as pending() calls it)."""
        hide = PUSH.HIDE[0](user, ALERTS.log(limit=0)["latest"] if latest is None else latest, now=now)
        return {line["id"] for line in lines if hide(line)}

    def put(self, text):
        with open(os.path.join(self.tmp.name, Q.FILE), "w", encoding="utf-8") as handle:
            handle.write(text)


class SettingTests(DataDir):
    def test_off_by_default(self):
        self.assertFalse(Q.view("alice", NIGHT)["on"])

    def test_bad_settings_are_refused(self):
        for bad in ({}, {"on": "yes"}, setting(start="7:00"), setting(start="24:00"), setting(end="07:60"),
                    setting(start="07:00", end="07:00"), setting(days=[]), setting(days=[7]), setting(days=["Mon"]),
                    setting(days=[True]), setting(tz="Mars/Olympus"), setting(tz="../../etc")):
            with self.subTest(bad):
                with self.assertRaises(ValueError) as refused:
                    Q.save("alice", bad, NIGHT)
                # A refusal reaches a toast and a notice title: it reads as a sentence.
                self.assertRegex(str(refused.exception), r"^[A-Z][^\n]*\.$")

    def test_no_account_no_setting(self):
        with self.assertRaises(ValueError):
            Q.save("", setting(), NIGHT)

    def test_saving_during_its_own_window_takes_effect_at_once(self):
        shown = Q.save("alice", setting(), NIGHT)
        self.assertEqual((True, at(2026, 1, 15, 7)), (shown["quiet_now"], shown["until"]))

    def test_by_day_the_next_start_is_shown(self):
        Q.save("alice", setting(), DAY)
        shown = Q.view("alice", DAY)
        self.assertEqual((False, at(2026, 1, 15, 23)), (shown["quiet_now"], shown["next"]))
        self.assertEqual(("23:00", "07:00", EVERY, "UTC"), (shown["start"], shown["end"], shown["days"], shown["tz"]))

    def test_days_are_kept_once_each_in_order(self):
        self.assertEqual([0, 4, 6], Q.save("alice", setting(days=[6, 0, 4, 0]), DAY)["days"])

    def test_turning_off_keeps_the_times_for_next_time(self):
        Q.save("alice", setting(start="22:30"), DAY)
        shown = Q.save("alice", {"on": False}, DAY)
        self.assertEqual((False, "22:30", None), (shown["on"], shown["start"], shown["next"]))

    def test_a_zone_this_server_no_longer_knows_is_said_not_held(self):
        self.put(json.dumps({"users": {"alice": setting(tz="Mars/Olympus")}}))
        shown = Q.view("alice", NIGHT)
        self.assertEqual((True, False, None), (shown["on"], shown["quiet_now"], shown["next"]))

    def test_an_unreadable_file_is_said_not_read_as_off(self):
        self.put("{")
        with self.assertRaises(SHARED.Unreadable):
            Q.view("alice", NIGHT)

    def test_an_account_removed_loses_its_row(self):
        Q.save("alice", setting(), DAY)
        Q.save("bob", setting(), DAY)
        Q.forget_user("alice")
        self.assertEqual(["bob"], list(self.file()["users"]))

    def test_removing_an_account_forgets_its_quiet_hours(self):
        import homestead_auth_routes as AUTH_ROUTES
        request = types.SimpleNamespace(user="root", body={"username": "Alice"})
        with mock.patch.object(AUTH_ROUTES, "connected", lambda r: None), \
                mock.patch.object(AUTH_ROUTES.AUTH, "delete_user", lambda *a: None), \
                mock.patch.object(AUTH_ROUTES.AUTH, "list_users", lambda: []), \
                mock.patch.object(AUTH_ROUTES, "signin", lambda *a, **k: None), \
                mock.patch.object(AUTH_ROUTES.SUMMARY, "forget_user"), \
                mock.patch.object(AUTH_ROUTES.QUIET, "forget_user") as forget:
            AUTH_ROUTES.remove_user(request)
        forget.assert_called_once_with("alice")

    def test_an_account_removed_while_the_file_cannot_be_read_is_still_removed_and_says_so(self):
        import homestead_auth_routes as AUTH_ROUTES
        request = types.SimpleNamespace(user="root", body={"username": "Alice"})
        said = []
        with mock.patch.object(AUTH_ROUTES, "connected", lambda r: None), \
                mock.patch.object(AUTH_ROUTES.AUTH, "delete_user") as delete, \
                mock.patch.object(AUTH_ROUTES.AUTH, "list_users", lambda: []), \
                mock.patch.object(AUTH_ROUTES, "signin", lambda *a, **k: said.append(k.get("detail"))), \
                mock.patch.object(AUTH_ROUTES.SUMMARY, "forget_user"), \
                mock.patch.object(AUTH_ROUTES.QUIET, "forget_user", side_effect=SHARED.Unreadable("quiet-hours.json")), \
                mock.patch("builtins.print"):
            self.assertEqual({"ok": True, "users": []}, AUTH_ROUTES.remove_user(request))
        delete.assert_called_once()
        self.assertIn("quiet hours setting was not removed", said[0])

    def test_routes(self):
        import homestead_audit as AUDIT
        import homestead_routes as ROUTES
        self.assertIn("homestead_quiet_hours", ROUTES.MODULES)
        self.assertEqual("viewer", Q.ROUTES[("GET", "/api/alerts/quiet-hours")][0])
        self.assertEqual("viewer", Q.ROUTES[("POST", "/api/alerts/quiet-hours")][0])
        self.assertIn(("POST", "/api/alerts/quiet-hours"), AUDIT.NOT_AUDITED)
        with mock.patch.object(Q.time, "time", lambda: DAY):
            Q.ROUTES[("POST", "/api/alerts/quiet-hours")][1](types.SimpleNamespace(user="bob", body=setting()))
            shown = Q.ROUTES[("GET", "/api/alerts/quiet-hours")][1](types.SimpleNamespace(user="bob"))
        self.assertEqual(["bob"], list(self.file()["users"]))
        self.assertTrue(shown["on"])


def entry(id, key="disk:node-a", severity="degraded", phase="raised", category="degraded",
          title="Disk almost full on node-a", at=0, event=False):
    return {"id": id, "key": key, "severity": severity, "phase": phase, "category": category,
            "title": title, "at": at, "event": event}


WANTS = lambda user: {"outage", "degraded", "jobs", "updates", "agents"}     # noqa: E731


def logged(key="disk:node-a", severity="degraded", phase="raised", category="degraded",
           title="Disk almost full on node-a", at=NIGHT, event=False):
    """A line written to the alert log as observe() and note() write them."""
    with ALERTS._lock:
        state = ALERTS._load()
        line = ALERTS._append(state, {"key": key, "category": category, "severity": severity, "title": title,
                                      "event": event}, phase, at)
        ALERTS._save(state)
    return line


class HoldTests(DataDir):
    def setUp(self):
        super().setUp()
        Q.save("alice", setting(), DAY - 86400)        # saved the day before: this night is wholly quiet
        PUSH.subscribe("alice", {"endpoint": "https://fcm.googleapis.com/alice"}, sorted(WANTS("alice")))

    def test_a_warning_is_held_at_night(self):
        e = logged()
        self.assertEqual({"alice": []}, Q.hold({"alice": [e]}, WANTS, NIGHT))
        self.assertEqual({e["id"]}, self.held_ids("alice"))
        self.assertEqual(1, Q.view("alice", NIGHT)["held"])

    def test_by_day_nothing_is_held(self):
        e = logged(at=DAY)
        self.assertEqual({"alice": [e]}, Q.hold({"alice": [e]}, WANTS, DAY))
        self.assertEqual(set(), self.held_ids("alice"))

    def test_a_critical_is_never_held_whatever_its_category(self):
        for n, (category, phase) in enumerate([("outage", "raised"), ("degraded", "raised"),
                                               ("updates", "raised"), ("degraded", "worsened")]):
            e = logged(key=f"k{n}", severity="critical", category=category, phase=phase)
            with self.subTest(category=category, phase=phase):
                self.assertEqual({"alice": [e]}, Q.hold({"alice": [e]}, WANTS, NIGHT))
        self.assertEqual(set(), self.held_ids("alice"))

    def test_the_clear_of_a_critical_is_held(self):
        e = logged(severity="critical", category="outage", phase="resolved")
        self.assertEqual({"alice": []}, Q.hold({"alice": [e]}, WANTS, NIGHT))

    def test_an_ai_agent_request_is_held(self):
        e = logged(key="agent:1", severity="info", category="agents")
        self.assertEqual({"alice": []}, Q.hold({"alice": [e]}, WANTS, NIGHT))

    def test_a_kind_no_device_wants_is_not_held(self):
        e = logged(category="updates")
        self.assertEqual({"alice": [e]}, Q.hold({"alice": [e]}, lambda user: {"outage"}, NIGHT))
        self.assertEqual(set(), self.held_ids("alice"))

    def test_another_persons_alerts_are_not_held(self):
        e = logged()
        self.assertEqual({"bob": [e]}, Q.hold({"bob": [e]}, WANTS, NIGHT))

    def test_holding_the_same_entry_twice_keeps_one(self):          # a second leader, briefly
        e = logged()
        Q.hold({"alice": [e]}, WANTS, NIGHT)
        self.assertEqual({"alice": []}, Q.hold({"alice": [e]}, WANTS, NIGHT + 20))
        self.assertEqual([e["id"]], self.held("alice"))

    def test_a_critical_pushed_replaces_what_was_held_for_that_condition(self):
        warning = logged()
        Q.hold({"alice": [warning]}, WANTS, NIGHT)
        worse = logged(severity="critical", phase="worsened", at=NIGHT + 20)
        self.assertEqual({"alice": [worse]}, Q.hold({"alice": [worse]}, WANTS, NIGHT + 20))
        # Not counted in the morning, and still never handed out on its own.
        self.assertEqual((0, {warning["id"]}), (Q.view("alice", NIGHT + 20)["held"],
                                                self.kept("alice", [warning, worse], NIGHT + 20)))

    def test_a_clear_after_the_critical_stays_held_however_often_it_is_looked_at(self):
        Q.hold({"alice": [logged()]}, WANTS, NIGHT)
        worse = logged(severity="critical", phase="worsened", at=NIGHT + 20)
        Q.hold({"alice": [worse]}, WANTS, NIGHT + 20)
        cleared = logged(phase="resolved", at=NIGHT + 40)
        Q.hold({"alice": [cleared]}, WANTS, NIGHT + 40)
        for look in (60, 80):
            Q.hold({}, WANTS, NIGHT + look)
        self.assertEqual([cleared["id"]], [e["id"] for e in self.file()["users"]["alice"]["held"]])

    def test_a_critical_whose_look_failed_still_replaces_what_was_held(self):
        Q.hold({"alice": [logged()]}, WANTS, NIGHT)
        worse = logged(severity="critical", phase="worsened", at=NIGHT + 20)
        with mock.patch.object(Q.SHARED, "update_file", side_effect=TimeoutError("busy")), mock.patch("builtins.print"):
            self.assertEqual({"alice": [worse]}, Q.hold({"alice": [worse]}, WANTS, NIGHT + 20))
        Q.hold({}, WANTS, NIGHT + 40)                   # the next look finds it in the log
        self.assertEqual(0, Q.view("alice", NIGHT + 40)["held"])

    def test_an_unreadable_file_holds_nothing(self):
        self.put("{")
        e = logged()
        with mock.patch("builtins.print"):
            self.assertEqual({"alice": [e]}, Q.hold({"alice": [e]}, WANTS, NIGHT))
            self.assertFalse(Q.hider("alice", now=NIGHT + 1)(e))

    def test_a_write_that_fails_holds_it_at_the_next_look_and_does_not_wake(self):
        e = logged()
        with mock.patch.object(SHARED, "WRITE_GUARD", mock.Mock(side_effect=ValueError("Homestead's data is being moved"))), \
                mock.patch("builtins.print"):
            self.assertEqual({"alice": []}, Q.hold({"alice": [e]}, WANTS, NIGHT))
        Q.hold({}, WANTS, NIGHT + 20)
        self.assertEqual({e["id"]}, self.held_ids("alice"))

    def test_a_busy_store_does_not_hold_up_a_push(self):
        import threading
        import time as clock
        taken, done = threading.Event(), threading.Event()

        def busy():
            with Q._lock:
                taken.set()
                done.wait(10)
        other = threading.Thread(target=busy)
        other.start()
        self.addCleanup(other.join)
        self.addCleanup(done.set)
        taken.wait(5)
        warning, critical = logged(), logged(key="host:node-a", severity="critical", category="outage")
        began = clock.monotonic()
        with mock.patch("builtins.print"):
            self.assertEqual({"alice": [critical]}, Q.hold({"alice": [warning, critical]}, WANTS, NIGHT))
        self.assertLess(clock.monotonic() - began, 4)
        done.set()
        other.join(5)
        Q.hold({}, WANTS, NIGHT + 20)                   # the warning is held at the next look
        self.assertEqual({warning["id"]}, self.held_ids("alice"))

    def test_a_write_that_failed_after_the_rename_is_read_back(self):
        # The file was replaced, then the directory's fsync failed: what the file holds decides.
        real = SHARED.update_file

        def replaced_then_failed(*args, **kwargs):
            real(*args, **kwargs)
            raise OSError("fsync failed")
        e = logged()
        with mock.patch.object(Q.SHARED, "update_file", replaced_then_failed), mock.patch("builtins.print"):
            self.assertEqual({"alice": []}, Q.hold({"alice": [e]}, WANTS, NIGHT))
        self.assertEqual(({e["id"]}, 1), (self.held_ids("alice"), Q.view("alice", NIGHT)["held"]))

    def test_the_ledger_keeps_the_newest_300_conditions(self):
        lines = [logged(key=f"k{n}") for n in range(1, 306)]
        Q.hold({"alice": lines}, WANTS, NIGHT)
        self.assertEqual([e["id"] for e in lines[5:]], self.held("alice"))

    def test_nobody_quiet_takes_no_lock(self):
        Q.save("alice", {"on": False}, DAY)
        e = logged()
        with mock.patch.object(Q.SHARED, "update_file") as update:
            self.assertEqual({"alice": [e]}, Q.hold({"alice": [e]}, WANTS, NIGHT))
        update.assert_not_called()

    def test_turned_on_at_night_holds_only_what_comes_after(self):
        before = logged(at=NIGHT - 600)                 # pushed as usual: bob had no quiet hours yet
        Q.save("bob", setting(start="22:00"), NIGHT)
        Q.hold({}, WANTS, NIGHT + 20)
        after = logged(at=NIGHT + 30)
        Q.hold({"bob": [after]}, WANTS, NIGHT + 30)
        self.assertEqual({after["id"]}, self.held_ids("bob"))
        self.assertNotIn(before["id"], self.held_ids("bob"))

    def test_off_and_on_again_does_not_hold_what_was_pushed_between(self):
        held = logged()
        Q.hold({"alice": [held]}, WANTS, NIGHT)
        Q.save("alice", {"on": False}, NIGHT + 60)
        between = logged(at=NIGHT + 100)
        self.assertEqual({"alice": [between]}, Q.hold({"alice": [between]}, WANTS, NIGHT + 100))
        Q.save("alice", setting(), NIGHT + 200)
        Q.hold({}, WANTS, NIGHT + 220)
        self.assertEqual({held["id"]}, self.held_ids("alice"))

    def test_a_line_stamped_just_before_the_night_by_a_slower_clock_is_held(self):
        Q.save("bob", setting(start="22:00"), DAY)
        e = logged(at=at(2026, 1, 15, 21, 59, 58))
        Q.hold({}, WANTS, at(2026, 1, 15, 22, 0, 1))
        self.assertEqual({e["id"]}, self.held_ids("bob"))
        # Held tonight, so not sent seconds later as if a night had ended.
        self.assertEqual([], Q.step(at(2026, 1, 15, 22, 0, 21), [{"name": "bob"}]))

    def test_during_quiet_hours_a_line_no_look_has_held_yet_is_not_handed_to_a_device(self):
        line = logged(at=NIGHT + 5)
        critical = logged(key="host:node-a", severity="critical", category="outage", at=NIGHT + 5)
        hide = Q.hider("alice", now=NIGHT + 6)
        self.assertEqual((True, False), (hide(line), hide(critical)))
        self.assertFalse(Q.hider("alice", now=DAY)(logged(at=DAY)))

    def test_a_line_written_while_a_look_waits_is_held_once(self):
        first = logged(at=NIGHT)
        Q.hold({}, WANTS, NIGHT + 5)
        second = logged(key="k2", at=NIGHT + 20)
        written = []

        def meanwhile(user):            # another copy writes a line while this look works out what is wanted
            written.append(logged(key="k3", at=NIGHT + 21))
            return WANTS(user)
        Q.hold({}, meanwhile, NIGHT + 25)
        Q.hold({}, WANTS, NIGHT + 45)
        self.assertEqual([first["id"], second["id"], written[0]["id"]], self.held("alice"))

    def test_a_line_written_in_the_second_quiet_hours_were_saved_is_not_held(self):
        before = logged(at=NIGHT)                      # pushed as usual, the same second
        Q.save("bob", setting(), NIGHT)
        after = logged(key="k2", at=NIGHT)
        Q.hold({}, WANTS, NIGHT + 5)
        self.assertEqual({after["id"]}, self.held_ids("bob"))
        self.assertNotIn(before["id"], self.held_ids("bob"))

    def test_saving_again_unchanged_keeps_what_waits(self):
        Q.save("bob", setting(), NIGHT)
        line = logged(at=NIGHT + 10)
        Q.save("bob", setting(), NIGHT + 20)
        Q.hold({}, WANTS, NIGHT + 25)
        self.assertEqual({line["id"]}, self.held_ids("bob"))

    def test_a_device_asking_another_copy_is_not_handed_what_the_leader_held(self):
        import importlib.util
        e = logged()
        Q.hold({"alice": [e]}, WANTS, NIGHT)
        hook = PUSH.HIDE[0]
        self.addCleanup(PUSH.HIDE.__setitem__, 0, hook)
        spec = importlib.util.spec_from_file_location("quiet_hours_replica", Q.__file__)
        replica = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(replica)
        self.assertTrue(replica.hider("alice", now=DAY)(e))         # after the night too: it is hidden

    def test_an_unreadable_file_is_said_at_most_once_a_minute_when_devices_ask(self):
        self.put("{")
        with mock.patch("builtins.print") as said, mock.patch.object(Q.time, "time", lambda: NIGHT):
            for _ in range(5):
                Q.hider("alice")
        self.assertEqual(1, said.call_count)


class PrivateTests(DataDir):
    def test_the_end_push_is_kept_out_of_the_bell_the_timeline_and_the_webhook(self):
        import homestead_alert_webhook as HOOK
        import homestead_timeline as T
        self.assertIn("quiet", ALERTS.PRIVATE)
        self.assertFalse(HOOK._wanted({"category": "quiet", "severity": "critical"}, "info"))
        ALERTS.note({"key": "quiet:alice:1", "category": "quiet", "severity": "info", "event": True,
                     "for": "alice", "title": "1 alert held during quiet hours"})
        with mock.patch.object(ALERTS, "AGENTS", [lambda: {}]), mock.patch.object(ALERTS, "DEVICES", [lambda user: []]):
            shared = ALERTS.ROUTES[("GET", "/api/alerts")][1](types.SimpleNamespace(user="bob"))["log"]
        self.assertEqual([], shared)
        self.assertEqual([], T._alerts(0, 10 ** 10, "admin", []))

    def test_a_persons_newer_end_push_replaces_their_older_one(self):
        for n, user in ((1, "alice"), (2, "bob"), (3, "alice")):
            ALERTS.note({"key": f"quiet:{user}:{n}", "category": "quiet", "severity": "info", "event": True,
                         "for": user, "title": f"{n} alerts held during quiet hours"}, n)
        self.assertEqual(["2 alerts held during quiet hours", "3 alerts held during quiet hours"],
                         [e["title"] for e in ALERTS.log(limit=50)["alerts"] if e["category"] == "quiet"])

    def test_an_end_push_never_removes_a_summary(self):
        ALERTS.note({"key": "summary:alice:1", "category": "summary", "severity": "info", "event": True,
                     "for": "alice", "title": "Past day: 1 change"}, 1)
        ALERTS.note({"key": "quiet:alice:2", "category": "quiet", "severity": "info", "event": True,
                     "for": "alice", "title": "1 alert held during quiet hours"}, 2)
        self.assertEqual(["summary", "quiet"], [e["category"] for e in ALERTS.log(limit=50)["alerts"]])


class ComposeTests(unittest.TestCase):
    def test_conditions_are_counted_not_entries_and_what_cleared_is_named(self):
        words = Q.compose([entry(1, at=100), entry(2, phase="resolved", title="Cleared: Disk almost full on node-a", at=200),
                           entry(3, key="jobs:j", category="jobs", title="Job failed: Backup", at=300, event=True)])
        self.assertEqual("2 alerts held during quiet hours · 1 cleared", words["title"])
        self.assertEqual("Job failed: Backup · Cleared: Disk almost full on node-a", words["body"])
        self.assertEqual("/timeline?since=100", words["href"])

    def test_newest_first_by_each_conditions_latest_entry(self):
        words = Q.compose([entry(1, at=100), entry(2, key="jobs:j", category="jobs", title="Job failed: Backup", at=200),
                           entry(3, phase="resolved", title="Cleared: Disk almost full on node-a", at=300)])
        self.assertEqual("Cleared: Disk almost full on node-a · Job failed: Backup", words["body"])

    def test_one_alert(self):
        self.assertEqual("1 alert held during quiet hours", Q.compose([entry(1, at=5)])["title"])

    def test_the_words_are_bounded(self):
        words = Q.compose([entry(n, key=f"k{n}", title="x" * 90, at=n) for n in range(1, 41)])
        self.assertLessEqual(len(words["title"]), 100)
        self.assertLessEqual(len(words["body"]), 240)
        self.assertRegex(words["body"], r"^x{90} · x{90} · 38 more$")


ALICE_PHONE, ALICE_TABLET = "https://fcm.googleapis.com/alice-phone", "https://fcm.googleapis.com/alice-tablet"
BOB_PHONE = "https://fcm.googleapis.com/bob-phone"


class EndPushTests(DataDir):
    END = at(2026, 1, 15, 7, 0, 20)
    USERS = [{"name": "alice"}, {"name": "bob"}]

    def setUp(self):
        super().setUp()
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["degraded"])
        PUSH.subscribe("alice", {"endpoint": ALICE_TABLET}, ["degraded"])
        PUSH.subscribe("bob", {"endpoint": BOB_PHONE})
        self.posted = []
        patcher = mock.patch.object(PUSH, "_post", lambda endpoint, urgency: self.posted.append((endpoint, urgency)) or 201)
        patcher.start()
        self.addCleanup(patcher.stop)
        Q.save("alice", setting(), DAY - 86400)
        # A real condition, so its log id and its active row exist.
        fact = {"key": "disk:node-a", "category": "degraded", "severity": "degraded", "title": "Disk almost full on node-a"}
        ALERTS.observe({"disk": [fact]}, NIGHT - 70)
        raised = ALERTS.observe({"disk": [fact]}, NIGHT)
        self.assertEqual({"alice": []}, Q.hold({"alice": raised}, WANTS, NIGHT))

    def test_nothing_is_sent_while_quiet(self):
        self.assertEqual([], Q.step(NIGHT + 60, self.USERS))
        self.assertEqual([], self.posted)

    def test_one_push_when_quiet_hours_end(self):
        self.assertEqual([("alice", "sent to 2 devices")], Q.step(self.END, self.USERS))
        self.assertEqual({ALICE_PHONE, ALICE_TABLET}, {e for e, _ in self.posted})
        self.assertEqual(["1 alert held during quiet hours"],
                         [a["title"] for a in PUSH.pending("alice", ALICE_PHONE)["alerts"]])
        self.assertEqual([], [a for a in PUSH.pending("bob", BOB_PHONE)["alerts"] if a["category"] == "quiet"])
        self.assertEqual((self.END, "sent to 2 devices", 0), tuple(Q.view("alice", self.END)[k]
                                                                   for k in ("sent_at", "result", "held")))

    def test_sent_once_across_a_restart_and_a_second_leader(self):
        Q.step(self.END, self.USERS)
        self.assertEqual([], Q.step(self.END, self.USERS))
        self.assertEqual([], Q.step(self.END + 20, self.USERS))
        self.assertEqual(2, len(self.posted))

    def test_claimed_before_sent(self):
        with mock.patch.object(PUSH, "send", side_effect=RuntimeError("push service down")):
            self.assertEqual([("alice", "not sent: push service down")], Q.step(self.END, self.USERS))
        self.assertEqual([], Q.step(self.END + 20, self.USERS))
        self.assertEqual("not sent: push service down", Q.view("alice", self.END)["result"])

    def test_no_claim_no_send(self):
        with mock.patch.object(SHARED, "WRITE_GUARD", mock.Mock(side_effect=ValueError("Homestead's data is being moved"))), \
                mock.patch("builtins.print"):
            with self.assertRaises(RuntimeError):         # nothing could be recorded: the loop shows it
                Q.step(self.END, self.USERS)
        self.assertEqual([], self.posted)
        self.assertEqual("", Q.view("alice", self.END)["result"])
        self.assertEqual([("alice", "sent to 2 devices")], Q.step(self.END + 20, self.USERS))

    def test_a_quiet_night_sends_nothing(self):
        PUSH.subscribe("bob", {"endpoint": BOB_PHONE}, ["jobs"])           # no warnings on bob's phone
        Q.save("bob", setting(), DAY - 86400)
        self.assertEqual([("alice", "sent to 2 devices")], Q.step(self.END, self.USERS))   # bob held nothing

    def test_changing_quiet_hours_at_night_sends_what_was_held_at_the_next_round(self):
        self.assertEqual(1, Q.save("alice", setting(start="22:00"), NIGHT + 30)["releasing"])
        self.assertEqual([("alice", "sent to 2 devices")], Q.step(NIGHT + 40, self.USERS))
        self.assertEqual({"alice": []}, Q.hold({"alice": [logged(key="k9", at=NIGHT + 50)]}, WANTS, NIGHT + 50))  # still quiet
        self.assertEqual([], Q.step(NIGHT + 60, self.USERS))

    def test_turning_off_at_night_sends_what_was_held(self):
        self.assertEqual(1, Q.save("alice", {"on": False}, NIGHT + 30)["releasing"])
        self.assertEqual([("alice", "sent to 2 devices")], Q.step(NIGHT + 40, self.USERS))
        line = logged(key="k9", at=NIGHT + 50)
        self.assertEqual({"alice": [line]}, Q.hold({"alice": [line]}, WANTS, NIGHT + 50))

    def test_saving_again_unchanged_sends_nothing_early(self):
        self.assertEqual(0, Q.save("alice", setting(), NIGHT + 30)["releasing"])
        self.assertEqual([], Q.step(NIGHT + 40, self.USERS))

    def test_a_condition_acknowledged_before_the_end_is_not_counted(self):
        version = ALERTS.active(user="alice")[0]["version"]
        ALERTS.acknowledge("alice", "disk:node-a", version)
        self.assertEqual([("alice", "nothing left to send")], Q.step(self.END, self.USERS))
        self.assertEqual([], self.posted)

    def test_an_account_removed_is_sent_nothing(self):
        self.assertEqual([], Q.step(self.END, [{"name": "bob"}]))
        self.assertEqual([], self.posted)

    def test_a_row_an_account_removal_left_is_dropped_and_a_new_account_of_that_name_starts_with_none(self):
        # Removing alice could not forget her row (the file was unreadable then): it is still there.
        self.assertEqual([], Q.step(self.END, [{"name": "bob"}]))
        self.assertNotIn("alice", self.file()["users"])
        self.assertFalse(Q.view("alice", self.END)["on"])
        # A new account named alice, the next night: nothing of the old setting holds its alerts.
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["degraded"])
        line = logged(key="k9", at=NIGHT + 86400)
        self.assertEqual({"alice": [line]}, Q.hold({"alice": [line]}, WANTS, NIGHT + 86400))
        self.assertEqual([], Q.step(self.END + 86400, self.USERS))
        self.assertNotIn("alice", self.file()["users"])

    def test_no_device_left(self):
        for endpoint in (ALICE_PHONE, ALICE_TABLET):
            PUSH.unsubscribe("alice", endpoint)
        self.assertEqual([("alice", "no device of this account has notifications on")], Q.step(self.END, self.USERS))

    def test_nobody_held_anything_reads_no_accounts(self):
        Q.step(self.END, self.USERS)
        import homestead_auth as AUTH
        with mock.patch.object(AUTH, "list_users", mock.Mock(side_effect=AssertionError("read"))):
            self.assertEqual([], Q.step(self.END + 20))

    def test_an_unreadable_file_is_reported(self):
        self.put("{")
        with self.assertRaises(SHARED.Unreadable):
            Q.step(self.END, self.USERS)

    def test_clock_change_nights_send_once(self):
        Q.step(self.END, self.USERS)                                       # send what setUp held first
        for start, end in ((at(2026, 3, 28, 23, 30), at(2026, 3, 29, 3)),      # forward: 01:30 never
                           (at(2026, 10, 24, 22, 30), at(2026, 10, 25, 3))):   # back: 01:30 twice
            with self.subTest(start=start):
                Q.save("alice", setting(start="23:00", end="01:30", tz="Europe/London"), start - 3600)
                line = logged(key=f"k{start}", at=start)
                Q.hold({"alice": [line]}, WANTS, start)
                sends = [(now, s) for now in range(start + 60, end, 60) for s in Q.step(now, self.USERS)]
                # Sent once, at the first round once the clocks reach 01:30 (or jump past it).
                ended = at(2026, 10, 25, 0, 30) if start < at(2026, 10, 25) and start > at(2026, 10, 1) \
                    else at(2026, 3, 29, 1)
                self.assertEqual([(ended, ("alice", "sent to 2 devices"))], sends)

    def test_a_gap_shorter_than_one_round_still_ends_the_night(self):
        # 07:00 to 06:59: one minute a day is not quiet, and a round can miss it.
        Q.step(self.END, self.USERS)
        Q.save("alice", setting(start="07:00", end="06:59"), self.END)
        Q.hold({"alice": [logged(key="k20", at=self.END + 60)]}, WANTS, self.END + 60)
        next_night = at(2026, 1, 16, 7, 0, 10)        # the round after 06:59 lands in the next night
        Q.hold({"alice": [logged(key="k21", at=next_night)]}, WANTS, next_night)
        self.assertEqual([("alice", "sent to 2 devices")], Q.step(next_night, self.USERS))
        self.assertEqual(["1 alert held during quiet hours"],
                         [a["title"] for a in PUSH.pending("alice", ALICE_PHONE)["alerts"]])
        self.assertEqual(1, Q.view("alice", next_night)["held"])        # tonight's stays for tonight
        self.assertEqual([], Q.step(next_night + 20, self.USERS))

    def test_a_line_noted_at_night_is_held_and_counted(self):
        # Lines that do not come from a round of observe(): an OS rollout's, a log alert's, a withdraw.
        ALERTS.note({"key": "os:node-a", "category": "degraded", "severity": "degraded", "event": True,
                     "title": "OS update held on node-a"}, NIGHT + 100)
        self.assertEqual([], Q.step(NIGHT + 120, self.USERS))               # still quiet: held, not sent
        self.assertIn(ALERTS.log(limit=1)["alerts"][-1]["id"], self.held_ids("alice"))
        self.assertEqual([("alice", "sent to 2 devices")], Q.step(self.END, self.USERS))
        end = [a for a in PUSH.pending("alice", ALICE_PHONE)["alerts"]]
        self.assertEqual(["2 alerts held during quiet hours"], [a["title"] for a in end])
        self.assertIn("OS update held on node-a", end[0]["body"])

    def test_a_line_from_the_nights_last_seconds_is_counted_not_shown_alone(self):
        ALERTS.note({"key": "os:node-a", "category": "degraded", "severity": "degraded", "event": True,
                     "title": "OS update held on node-a"}, at(2026, 1, 15, 6, 59, 55))
        self.assertEqual([("alice", "sent to 2 devices")], Q.step(self.END, self.USERS))
        self.assertEqual(["2 alerts held during quiet hours"],
                         [a["title"] for a in PUSH.pending("alice", ALICE_PHONE)["alerts"]])

    def test_a_line_pushed_while_the_file_could_not_be_read_is_still_counted(self):
        line = ALERTS.note({"key": "os:node-a", "category": "degraded", "severity": "degraded", "event": True,
                            "title": "OS update held on node-a"}, NIGHT + 100)
        with mock.patch.object(Q.SHARED, "read_json", side_effect=SHARED.Unreadable("a moment's read error")), \
                mock.patch("builtins.print"):
            self.assertEqual({"alice": [line]}, Q.hold({"alice": [line]}, WANTS, NIGHT + 100))     # pushed
        self.assertEqual([("alice", "sent to 2 devices")], Q.step(self.END, self.USERS))
        end = PUSH.pending("alice", ALICE_PHONE)["alerts"]
        self.assertEqual(["2 alerts held during quiet hours"], [a["title"] for a in end])
        self.assertIn("OS update held on node-a", end[0]["body"])

    def test_a_store_that_cannot_be_written_all_night_says_so_and_tells_everything_once_it_can(self):
        ALERTS.note({"key": "os:node-a", "category": "degraded", "severity": "degraded", "event": True,
                     "title": "OS update held on node-a"}, NIGHT + 100)
        moved = mock.Mock(side_effect=ValueError("Homestead's data is being moved"))
        with mock.patch.object(SHARED, "WRITE_GUARD", moved), mock.patch("builtins.print"):
            for round_at in (NIGHT + 120, self.END - 10, self.END + 20, self.END + 900):
                with self.assertRaises(RuntimeError):
                    Q.step(round_at, self.USERS)
        self.assertEqual([], self.posted)
        self.assertEqual([("alice", "sent to 2 devices")], Q.step(self.END + 1800, self.USERS))
        end = PUSH.pending("alice", ALICE_PHONE)["alerts"]
        self.assertEqual(["2 alerts held during quiet hours"], [a["title"] for a in end])
        self.assertEqual([], Q.step(self.END + 1820, self.USERS))

    def test_a_line_after_the_nights_last_round_is_counted_when_the_next_night_has_begun(self):
        Q.step(self.END, self.USERS)
        Q.save("alice", setting(start="07:00", end="06:59"), self.END)
        Q.hold({"alice": [logged(key="k20", at=self.END + 60)]}, WANTS, self.END + 60)
        Q.step(at(2026, 1, 16, 6, 58, 50), self.USERS)                     # night A's last round
        ALERTS.note({"key": "os:node-a", "category": "degraded", "severity": "degraded", "event": True,
                     "title": "OS update held on node-a"}, at(2026, 1, 16, 6, 58, 58))
        self.assertEqual([("alice", "sent to 2 devices")], Q.step(at(2026, 1, 16, 7, 0, 10), self.USERS))
        self.assertEqual(["2 alerts held during quiet hours"],
                         [a["title"] for a in PUSH.pending("alice", ALICE_PHONE)["alerts"]])

    def test_a_line_from_before_quiet_hours_is_not_held(self):
        ALERTS.note({"key": "os:node-a", "category": "degraded", "severity": "degraded", "event": True,
                     "title": "OS update held on node-a"}, at(2026, 1, 14, 22))
        Q.step(NIGHT + 120, self.USERS)
        self.assertNotIn(ALERTS.log(limit=1)["alerts"][-1]["id"], self.held_ids("alice"))

    def test_the_end_push_is_not_counted_again_after_a_claim(self):
        Q.save("alice", setting(start="22:00"), NIGHT + 30)        # flush: sent now, still quiet
        Q.step(NIGHT + 40, self.USERS)
        self.assertEqual([], Q.step(NIGHT + 60, self.USERS))
        self.assertEqual(0, Q.view("alice", NIGHT + 60)["held"])


class _StopLoop(Exception):
    pass


class LoopTests(unittest.TestCase):
    def run_rounds(self, leading, step, rounds=1):
        """Q.run for some rounds; returns the beats it gave."""
        import homestead_heartbeats as HEART
        import homestead_leader as LEADER
        beats, left = [], [rounds]

        def sleep(seconds):
            left[0] -= 1
            if not left[0]:
                raise _StopLoop()
        with mock.patch.object(LEADER, "is_leader", lambda: leading), \
                mock.patch.object(HEART, "beat", lambda *a, **k: beats.append(a)), \
                mock.patch.object(Q, "step", step), mock.patch("builtins.print"):
            with self.assertRaises(_StopLoop):
                Q.run(sleep=sleep, clock=lambda: NIGHT)
        return beats

    def test_the_end_push_thread_steps_only_on_the_leader(self):
        for leading, calls in ((False, 0), (True, 1)):
            with self.subTest(leading=leading):
                step = mock.Mock(return_value=[])
                beats = self.run_rounds(leading, step)
                self.assertEqual(calls, step.call_count)
                self.assertEqual([("quiet-hours", Q.EVERY)] if leading else [], beats)

    def test_a_round_that_could_not_record_beats_with_an_error_and_the_next_tries_again(self):
        step = mock.Mock(side_effect=[RuntimeError("quiet hours could not record held alerts: busy"), []])
        beats = self.run_rounds(True, step, rounds=2)
        self.assertEqual(2, step.call_count)
        self.assertIn("busy", str(beats[0][2]))
        self.assertEqual(("quiet-hours", Q.EVERY), beats[1])

    def test_the_loop_is_named_on_homesteads_health(self):
        import homestead_self_health as SELF_HEALTH
        self.assertEqual("Quiet hours", SELF_HEALTH.LOOP_WORDS["quiet-hours"])

    def test_the_alerts_loop_starts_the_end_push_thread_and_never_runs_it_itself(self):
        import contextlib
        import homestead_overview_server as OV

        def stop(seconds):
            raise _StopLoop()
        with mock.patch.object(OV.LOGALERTS, "start", lambda: None), \
                mock.patch.object(OV.SUMMARY, "start", lambda: None), \
                mock.patch.object(OV.UPS, "start", lambda activity=None: None), \
                mock.patch.object(OV.QUIET, "start") as start, \
                mock.patch.object(OV.QUIET, "step") as step, \
                mock.patch.object(OV.LEADER, "is_leader", lambda: True), \
                mock.patch.object(OV, "self_data_activity", contextlib.nullcontext, create=True), \
                mock.patch.object(OV, "beat", lambda *a, **k: None, create=True), \
                mock.patch.object(OV, "_settle_node_down", lambda: None), \
                mock.patch.object(OV.LHCAP.RECOVERY_SPACE, "tick", lambda *_: None), \
                mock.patch.object(OV, "_alert_sources", lambda: {}), \
                mock.patch.object(OV.ALERTS, "observe", lambda results: []), \
                mock.patch.object(OV, "push_alerts", lambda fresh: None), \
                mock.patch.object(OV.time, "sleep", stop):
            with self.assertRaises(_StopLoop):
                OV._alerts_loop()
        start.assert_called_once_with()
        step.assert_not_called()


class OneRuleTests(DataDir):
    """The one rule, through push_alerts, pending, step and save: what a look holds is what
    a device is not handed, a critical is never either, and nothing in the file stops a push."""
    USERS = [{"name": "alice"}, {"name": "bob"}]
    START, END = at(2026, 1, 14, 23), at(2026, 1, 15, 7)

    def setUp(self):
        super().setUp()
        self.posted = []
        patcher = mock.patch.object(PUSH, "_post", lambda endpoint, urgency: self.posted.append((endpoint, urgency)) or 201)
        patcher.start()
        self.addCleanup(patcher.stop)

    def reset(self):
        for name in os.listdir(self.tmp.name):
            if name.endswith(".json"):
                os.remove(os.path.join(self.tmp.name, name))
        self.posted.clear()

    def push_alerts(self, fresh, now):
        import homestead_overview_server as OV
        with mock.patch.object(OV.AUTH, "list_users", return_value=self.USERS), \
                mock.patch.object(OV.ALERT_WEBHOOK, "deliver", lambda fresh: None), \
                mock.patch.object(Q.time, "time", lambda: now):
            OV.push_alerts(fresh)
        return list(self.posted)

    def handed(self, user, endpoint, now):
        """The ids a device is handed when it asks what is new (its place is not moved)."""
        with mock.patch.object(Q.time, "time", lambda: now):
            return [a["id"] for a in PUSH.pending(user, endpoint, confirm_delivery=True)["alerts"]]

    def end_push(self, user, endpoint, now):
        with mock.patch.object(Q.time, "time", lambda: now):
            return [a for a in PUSH.pending(user, endpoint, confirm_delivery=True)["alerts"] if a["category"] == "quiet"]

    def test_a_bad_row_holds_and_hides_nothing_for_that_person_only(self):
        for name, bad in (("days a number", {**setting(), "days": 5}), ("days text", {**setting(), "days": "0123"}),
                          ("held a number", {**setting(), "held": 5}), ("a list", [setting()])):
            with self.subTest(name):
                self.reset()
                PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["outage", "degraded"])
                PUSH.subscribe("bob", {"endpoint": BOB_PHONE}, ["degraded"])
                Q.save("bob", setting(), DAY - 86400)
                data = self.file()
                data["users"]["alice"] = bad
                self.put(json.dumps(data))
                critical = ALERTS.note({"key": "host:node-a", "category": "outage", "severity": "critical",
                                        "event": True, "title": "Host node-a is not ready"}, NIGHT)
                warning = ALERTS.note({"key": "os:node-a", "category": "degraded", "severity": "degraded",
                                       "event": True, "title": "OS update held on node-a"}, NIGHT)
                self.assertEqual([(ALICE_PHONE, "high")], self.push_alerts([critical, warning], NIGHT))
                self.assertEqual([critical["id"], warning["id"]], self.handed("alice", ALICE_PHONE, NIGHT + 5))
                self.assertEqual(([], [warning["id"]]), (self.handed("bob", BOB_PHONE, NIGHT + 5), self.held("bob")))
                self.assertEqual([("bob", "sent to 1 device")], Q.step(self.END + 20, self.USERS))

    def table(self, stamp, prefix=""):
        """One event line for each severity and phase, in a kind the device wants."""
        return {(severity, phase): logged(key=f"{prefix}{severity}:{phase}", severity=severity, phase=phase,
                                          category="outage", at=stamp, event=True)
                for severity in ("critical", "degraded", "info") for phase in ("raised", "worsened", "resolved")}

    def test_a_critical_inside_a_nights_range_is_handed_out(self):
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["outage"])
        Q.save("alice", setting(), DAY - 86400)
        lines = self.table(NIGHT)
        Q.hold({"alice": list(lines.values())}, WANTS, NIGHT)
        for when, now in (("the night open", NIGHT + 10), ("the night told", self.END + 30)):
            if now > self.END:
                self.assertEqual([("alice", "sent to 1 device")], Q.step(self.END + 20, self.USERS))
            handed = self.handed("alice", ALICE_PHONE, now)
            for (severity, phase), line in lines.items():
                with self.subTest(when, severity=severity, phase=phase):
                    self.assertEqual(severity == "critical" and phase != "resolved", line["id"] in handed)

    def test_right_after_the_alert_log_starts_again_everything_is_handed_out(self):
        for n in range(30):
            logged(key=f"day:{n}", at=DAY - 2 * 86400)
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["outage"])
        Q.save("alice", setting(), DAY - 86400)            # the range starts after id 30
        os.remove(os.path.join(self.tmp.name, "alerts.json"))
        lines = self.table(NIGHT)                             # ids 1 to 9 of a new log
        for when in ("before any look", "after a look"):
            if when == "after a look":
                self.assertEqual({"alice": list(lines.values())}, Q.hold({"alice": list(lines.values())}, WANTS, NIGHT + 20))
            handed = self.handed("alice", ALICE_PHONE, NIGHT + 30)
            for (severity, phase), line in lines.items():
                with self.subTest(when, severity=severity, phase=phase):
                    self.assertIn(line["id"], handed)

    def test_a_line_a_failed_look_left_is_told_when_the_setting_changes(self):
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["outage", "degraded"])
        Q.save("alice", setting(), DAY - 86400)
        two = at(2026, 1, 15, 2)
        warning = ALERTS.note({"key": "os:node-a", "category": "degraded", "severity": "degraded", "event": True,
                               "title": "OS update held on node-a"}, two)
        critical = ALERTS.note({"key": "host:node-a", "category": "outage", "severity": "critical", "event": True,
                                "title": "Host node-a is not ready"}, two + 5)
        moved = mock.Mock(side_effect=ValueError("Homestead's data is being moved"))
        with mock.patch.object(SHARED, "WRITE_GUARD", moved), mock.patch("builtins.print"):
            self.assertEqual({"alice": []}, Q.hold({"alice": [warning]}, WANTS, two))
            self.assertEqual({"alice": [critical]}, Q.hold({"alice": [critical]}, WANTS, two + 5))
        self.assertEqual(([], [critical["id"]]), (self.held("alice"), self.handed("alice", ALICE_PHONE, two + 6)))
        Q.save("alice", setting(end="06:00"), two + 10)
        self.assertEqual([("alice", "sent to 1 device")], Q.step(two + 20, self.USERS))
        told = self.end_push("alice", ALICE_PHONE, two + 25)
        self.assertEqual(["1 alert held during quiet hours"], [a["title"] for a in told])
        self.assertIn("OS update held on node-a", told[0]["body"])
        self.assertEqual([told[0]["id"]], [i for i in self.handed("alice", ALICE_PHONE, two + 25) if i != critical["id"]])

    def test_what_a_look_holds_is_what_a_device_is_not_handed(self):
        import importlib.util
        wanted = {"degraded", "jobs", "outage"}
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, sorted(wanted))
        Q.save("alice", setting(), DAY - 86400)
        start, end = self.START, self.END
        lines = [logged(key=f"summary:{n}", category="summary", severity="info", at=NIGHT + n, event=True) for n in range(3)]
        for stamp in (start - 60, start - 6, start - 5, start, start + 1, NIGHT, end - 1, end, end + 5):
            for category in ("degraded", "jobs", "updates"):
                for severity, phase in (("degraded", "raised"), ("critical", "raised"), ("critical", "worsened"),
                                        ("critical", "resolved"), ("info", "raised")):
                    lines.append(logged(key=f"{category}:{severity}:{phase}:{stamp}", severity=severity, phase=phase,
                                        category=category, at=stamp, event=True))
        now = end + 10                                   # the night has ended; no end push claimed yet
        pushed = {e["id"] for e in Q.hold({"alice": lines}, lambda user: wanted, now)["alice"]}
        asked = {e["id"] for e in lines if e["category"] in wanted}     # what this device can be handed at all
        held_back = {e["id"] for e in lines} - pushed
        kept = asked - set(self.handed("alice", ALICE_PHONE, now))
        self.assertEqual((kept, kept), (held_back, set(self.held("alice"))))
        self.assertEqual(len(kept), len(self.held("alice")))
        # The rule's edges: five seconds of grace at the start, none at the end; never a critical raise.
        by_key = {e["key"]: e["id"] for e in lines}
        self.assertTrue({by_key[f"jobs:degraded:raised:{s}"] for s in (start - 5, end - 1)} <= kept)
        self.assertFalse({by_key[f"jobs:degraded:raised:{s}"] for s in (start - 6, end)} & kept)
        self.assertFalse({by_key[f"degraded:critical:worsened:{NIGHT}"], by_key["summary:1"]} & kept)
        hook = PUSH.HIDE[0]
        self.addCleanup(PUSH.HIDE.__setitem__, 0, hook)
        spec = importlib.util.spec_from_file_location("quiet_hours_parity_replica", Q.__file__)
        replica = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(replica)                 # a second copy, reading the same file
        self.assertIsNot(hook, PUSH.HIDE[0])
        self.assertEqual(kept, asked - set(self.handed("alice", ALICE_PHONE, now)))
        # After a change cuts the night, and after its end push is claimed (to_id set): the same lines, still.
        Q.save("alice", setting(end="06:00"), now + 5)
        self.assertEqual(kept, asked - set(self.handed("alice", ALICE_PHONE, now + 6)))
        self.assertEqual([("alice", "sent to 1 device")], Q.step(now + 20, self.USERS))
        self.assertEqual(([], kept), (self.held("alice"), asked - set(self.handed("alice", ALICE_PHONE, now + 30))))

    def test_a_line_from_a_clock_two_minutes_off_near_the_end_is_never_lost(self):
        end = self.END
        for case in ("stamped after the end, written before it", "stamped before the end, written after the claim",
                     "stamped before the end, written after it but before the claim"):
            with self.subTest(case):
                self.reset()
                PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["degraded"])
                Q.save("alice", setting(), DAY - 86400)
                Q.hold({"alice": [logged(key="disk:node-b", at=NIGHT)]}, WANTS, NIGHT)
                stamp, look = {"stamped after the end, written before it": (end + 60, end - 60),
                               "stamped before the end, written after the claim": (end - 90, end + 40),
                               "stamped before the end, written after it but before the claim": (end - 90, end + 10)}[case]
                if look > end + 20:
                    Q.step(end + 20, self.USERS)
                line = logged(key="os:node-a", title="OS update held on node-a", at=stamp, event=True)
                pushed = Q.hold({"alice": [line]}, WANTS, look)["alice"] == [line]
                Q.step(end + 20, self.USERS)
                told = "OS update held on node-a" in self.end_push("alice", ALICE_PHONE, end + 50)[0]["body"]
                shown = line["id"] in self.handed("alice", ALICE_PHONE, end + 50)
                self.assertTrue(told != (pushed and shown), (told, pushed, shown))

    def test_the_alert_log_starting_again_holds_no_line_twice_and_hides_none_it_should_show(self):
        for n in range(5):
            logged(key=f"day:{n}", at=DAY - 2 * 86400)
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["degraded"])
        Q.save("alice", setting(), DAY - 86400)            # the range starts after id 5
        before = [logged(key=f"a{n}", at=NIGHT + n) for n in range(2)]
        Q.hold({"alice": before}, WANTS, NIGHT + 5)
        os.remove(os.path.join(self.tmp.name, "alerts.json"))
        restarted = [logged(key=f"b{n}", at=NIGHT + 100 + n, event=True) for n in range(3)]   # ids 1 to 3
        ids = [e["id"] for e in restarted]
        self.assertEqual(ids, self.handed("alice", ALICE_PHONE, NIGHT + 110))
        for look in (120, 140, 160):
            self.assertEqual({"alice": restarted}, Q.hold({"alice": restarted}, WANTS, NIGHT + look))
        self.assertEqual([6, 7], self.held("alice"))
        self.assertEqual(ids, self.handed("alice", ALICE_PHONE, NIGHT + 170))
        later = logged(key="b9", at=NIGHT + 200, event=True)                            # id 4: the rebuilt range holds it
        self.assertEqual({"alice": []}, Q.hold({"alice": [later]}, WANTS, NIGHT + 200))
        for look in (220, 240):
            Q.hold({}, WANTS, NIGHT + look)
        self.assertEqual([6, 7, later["id"]], self.held("alice"))
        self.assertEqual(ids, self.handed("alice", ALICE_PHONE, NIGHT + 250))
        self.assertEqual([("alice", "sent to 1 device")], Q.step(self.END + 20, self.USERS))
        self.assertEqual(["3 alerts held during quiet hours"],
                         [a["title"] for a in self.end_push("alice", ALICE_PHONE, self.END + 30)])

    def test_the_end_push_wakes_only_devices_that_want_what_was_held(self):
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["degraded"])
        PUSH.subscribe("alice", {"endpoint": ALICE_TABLET}, ["jobs"])
        Q.save("alice", setting(), DAY - 86400)
        self.assertEqual({"alice": []}, Q.hold({"alice": [logged()]}, WANTS, NIGHT))
        self.assertEqual([], self.posted)
        self.assertEqual([("alice", "sent to 1 device")], Q.step(self.END + 20, self.USERS))
        self.assertEqual([ALICE_PHONE], [endpoint for endpoint, _ in self.posted])

    def test_a_store_that_refuses_the_hold_shows_on_the_beat_and_another_persons_end_push_still_goes(self):
        import contextlib
        import homestead_heartbeats as HEART
        import homestead_leader as LEADER
        import homestead_overview_server as OV
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["degraded"])
        PUSH.subscribe("bob", {"endpoint": BOB_PHONE}, ["degraded"])
        Q.save("alice", setting(), DAY - 86400)
        Q.save("bob", setting(start="20:00", end="03:00"), DAY - 86400)
        Q.hold({"bob": [logged(key="k1", at=NIGHT - 3600)]}, WANTS, NIGHT - 3600)
        warning = logged(key="k2", at=NIGHT + 20)
        refused, beats = [], []

        def guard(path):                # the store refuses the look's hold and the end-push round's, then takes writes
            if path.endswith(Q.FILE) and len(refused) < 2:
                refused.append(path)
                raise ValueError("Homestead's data is being moved")

        def stop(seconds):
            raise _StopLoop()
        with mock.patch.object(Q.time, "time", lambda: NIGHT + 20), \
                mock.patch.object(SHARED, "WRITE_GUARD", guard), \
                mock.patch.object(OV.AUTH, "list_users", return_value=self.USERS), \
                mock.patch.object(OV.ALERT_WEBHOOK, "deliver", lambda fresh: None), \
                mock.patch("builtins.print"):
            with mock.patch.object(OV.LOGALERTS, "start", lambda: None), \
                    mock.patch.object(OV.SUMMARY, "start", lambda: None), \
                    mock.patch.object(OV.UPS, "start", lambda activity=None: None), \
                    mock.patch.object(OV.QUIET, "start", lambda: None), \
                    mock.patch.object(OV.LEADER, "is_leader", lambda: True), \
                    mock.patch.object(OV, "self_data_activity", contextlib.nullcontext, create=True), \
                    mock.patch.object(OV, "beat", lambda *a, **k: beats.append(a), create=True), \
                    mock.patch.object(OV, "_settle_node_down", lambda: None), \
                    mock.patch.object(OV.LHCAP.RECOVERY_SPACE, "tick", lambda *_: None), \
                    mock.patch.object(OV, "_alert_sources", lambda: {}), \
                    mock.patch.object(OV.ALERTS, "observe", lambda results: [warning]), \
                    mock.patch.object(OV.time, "sleep", stop):
                with self.assertRaises(_StopLoop):
                    OV._alerts_loop()                   # the look: alice's warning pushes nothing
            with mock.patch.object(LEADER, "is_leader", lambda: True), \
                    mock.patch.object(HEART, "beat", lambda *a, **k: beats.append(a)):
                with self.assertRaises(_StopLoop):
                    Q.run(sleep=stop, clock=lambda: NIGHT + 20)     # the end-push round
        self.assertEqual(2, len(refused))
        # Bob's phone: woken for the warning (his night is over) and for his end push; alice's never.
        self.assertEqual([BOB_PHONE, BOB_PHONE], [endpoint for endpoint, _ in self.posted])
        self.assertEqual(["1 alert held during quiet hours"],
                         [a["title"] for a in self.end_push("bob", BOB_PHONE, NIGHT + 30)])
        self.assertEqual([("alerts", OV.LOOK_SECONDS)], [b[:2] for b in beats[:1]])
        self.assertEqual("quiet-hours", beats[1][0])
        self.assertIn("could not record", str(beats[1][2]))
        self.assertNotIn(warning["id"], self.held("alice"))
        Q.hold({}, WANTS, NIGHT + 40)                                                     # the next look holds it
        self.assertIn(warning["id"], self.held("alice"))

    def test_a_busy_store_holds_up_neither_a_look_nor_a_critical_and_the_end_push_comes_a_round_later(self):
        import threading
        import time as clock
        import homestead_heartbeats as HEART
        import homestead_leader as LEADER
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["outage", "degraded"])
        Q.save("alice", setting(), DAY - 86400)
        Q.hold({"alice": [logged(key="disk:node-b", at=NIGHT)]}, WANTS, NIGHT)
        taken, done = threading.Event(), threading.Event()

        def busy():
            with Q._lock:
                taken.set()
                done.wait(30)
        other = threading.Thread(target=busy)
        other.start()
        self.addCleanup(other.join)
        self.addCleanup(done.set)
        taken.wait(5)
        critical = ALERTS.note({"key": "host:node-a", "category": "outage", "severity": "critical", "event": True,
                                "title": "Host node-a is not ready"}, NIGHT + 60)
        warning = logged(key="os:node-a", at=NIGHT + 60)        # new: this look has something to record
        began = clock.monotonic()
        with mock.patch("builtins.print"):
            posted = self.push_alerts([critical, warning], NIGHT + 60)
        self.assertLess(clock.monotonic() - began, 4)
        self.assertEqual([(ALICE_PHONE, "high")], posted)
        beats, rounds = [], []

        def sleep(seconds):             # the store is free again from the second round
            rounds.append(seconds)
            done.set()
            other.join(5)
            if len(rounds) == 2:
                raise _StopLoop()
        with mock.patch.object(LEADER, "is_leader", lambda: True), \
                mock.patch.object(HEART, "beat", lambda *a, **k: beats.append(a)), \
                mock.patch("homestead_auth.list_users", return_value=self.USERS), mock.patch("builtins.print"):
            with self.assertRaises(_StopLoop):
                Q.run(sleep=sleep, clock=lambda: self.END + 20)
        self.assertIn("could not record", str(beats[0][2]))
        self.assertEqual(("quiet-hours", Q.EVERY), beats[1])
        self.assertEqual(["2 alerts held during quiet hours"],      # the warning the busy look left is counted too
                         [a["title"] for a in self.end_push("alice", ALICE_PHONE, self.END + 30)])

    def test_lines_that_overflow_the_log_between_two_looks(self):
        Q.save("alice", setting(), DAY - 86400)
        fresh = [logged(key=f"f{n}", at=NIGHT + 100) for n in range(20)]
        # Before the look, 290 more lines (stamped earlier by a copy whose clock is behind) push the
        # first ten of the round out of the alert log.
        noted = [logged(key=f"n{n}", at=NIGHT + 50) for n in range(290)]
        self.assertEqual(300, len(ALERTS.log(limit=1000)["alerts"]))
        self.assertEqual({"alice": []}, Q.hold({"alice": fresh}, WANTS, NIGHT + 110))
        # The round's own lines are held from the round; of the rest, the newest held 300 are kept.
        self.assertEqual([e["id"] for e in noted[10:] + fresh], self.held("alice"))

    def test_a_flapping_alert_never_pushes_an_earlier_condition_out_of_the_end_push(self):
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["degraded"])
        Q.save("alice", setting(), DAY - 86400)
        backup = logged(key="jobs:backup", title="Backup failed", at=self.START + 600)
        Q.hold({"alice": [backup]}, WANTS, self.START + 600)
        midnight = at(2026, 1, 15)
        for n in range(380):            # one app raised and cleared every 2.5 minutes, a look every ten lines
            stamp = midnight + n * 60
            logged(key="app:flapper", title="App not ready" if n % 2 == 0 else "Cleared: App not ready",
                   phase="raised" if n % 2 == 0 else "resolved", at=stamp)
            if n % 10 == 9:
                Q.hold({}, WANTS, stamp)
        self.assertEqual(2, Q.view("alice", self.END - 60)["held"])
        self.assertEqual([("alice", "sent to 1 device")], Q.step(self.END + 20, self.USERS))
        told = self.end_push("alice", ALICE_PHONE, self.END + 30)[0]
        self.assertEqual("2 alerts held during quiet hours · 1 cleared", told["title"])
        self.assertIn("Backup failed", told["body"])
        self.assertEqual(f"/timeline?since={self.START + 600}", told["href"])

    def test_a_save_while_the_alert_log_cannot_be_read_is_refused(self):
        with open(os.path.join(self.tmp.name, "alerts.json"), "w", encoding="utf-8") as handle:
            handle.write("{")
        with self.assertRaises(ValueError) as refused:
            Q.save("bob", setting(), NIGHT)
        self.assertEqual("Quiet hours were not saved: the alert log could not be read. Try again in a minute.",
                         str(refused.exception))
        self.assertFalse(Q.view("bob", NIGHT)["on"])

    def test_a_told_night_keeps_its_lines_back_while_they_are_in_the_alert_log(self):
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["degraded"])
        Q.save("alice", setting(), DAY - 86400)
        line = logged(key="disk:node-b", at=NIGHT, event=True)
        Q.hold({"alice": [line]}, WANTS, NIGHT)
        Q.step(self.END + 20, self.USERS)
        for n in range(400):            # a person's summaries replace each other: ids move on, the line stays
            ALERTS.note({"key": f"summary:zed:{n}", "category": "summary", "severity": "info", "event": True,
                         "for": "zed", "title": "Past day"}, self.END + 30)
        next_end = self.END + 86400 + 20
        self.assertEqual([], Q.step(next_end, self.USERS))           # the next night is closed: ranges pruned
        self.assertNotIn(line["id"], self.handed("alice", ALICE_PHONE, next_end))
        self.assertEqual([self.START], [n["start"] for n in self.file()["users"]["alice"]["nights"]][:1])

    def test_a_night_claimed_once_is_not_claimed_again_when_another_copy_reads_its_times_differently(self):
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["degraded"])
        Q.save("alice", setting(), DAY - 86400)
        line = logged(key="disk:node-b", at=NIGHT, event=True)
        Q.hold({"alice": [line]}, WANTS, NIGHT)
        self.assertEqual([("alice", "sent to 1 device")], Q.step(self.END + 20, self.USERS))
        real = Q._first_at
        with mock.patch.object(Q, "_first_at", lambda day, minutes, zone: real(day, minutes, zone) + 60):
            # A time zone database a minute off (another copy, or after an upgrade): the night reads 23:01 to 07:01.
            self.assertEqual([], Q.step(self.END + 90, self.USERS))
            self.assertNotIn(line["id"], self.handed("alice", ALICE_PHONE, self.END + 95))
        self.assertEqual(1, len(self.posted))

    def test_the_end_push_line_is_not_handed_to_a_device_that_wants_none_of_what_was_held(self):
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["degraded"])
        PUSH.subscribe("alice", {"endpoint": ALICE_TABLET}, ["jobs"])
        Q.save("alice", setting(), DAY - 86400)
        Q.hold({"alice": [logged()]}, WANTS, NIGHT)
        Q.step(self.END + 20, self.USERS)
        self.assertEqual((1, 0), (len(self.end_push("alice", ALICE_PHONE, self.END + 30)),
                                  len(self.end_push("alice", ALICE_TABLET, self.END + 30))))

    def test_a_critical_that_cleared_before_a_late_device_asked_shows_nothing_and_is_counted(self):
        # Documents the behaviour: a phone offline at 02:00 asks at 02:10, after the condition
        # cleared; the clear is held and the raise is no longer current, so nothing is shown.
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["outage"])
        Q.save("alice", setting(), DAY - 86400)
        two = at(2026, 1, 15, 2)
        fact = {"key": "host:node-a", "category": "outage", "severity": "critical", "title": "Host node-a is not ready"}
        ALERTS.observe({"hosts": [fact]}, two - 70)
        raised = ALERTS.observe({"hosts": [fact]}, two)
        self.assertEqual([(ALICE_PHONE, "high")], self.push_alerts(raised, two))
        for stamp in (two + 300, two + 400):
            fresh = ALERTS.observe({"hosts": []}, stamp)
            if fresh:
                self.assertEqual([(ALICE_PHONE, "high")], self.push_alerts(fresh, stamp))    # the clear woke nothing
        self.assertEqual([], self.handed("alice", ALICE_PHONE, two + 600))
        self.assertEqual([("alice", "sent to 1 device")], Q.step(self.END + 20, self.USERS))
        self.assertEqual("1 alert held during quiet hours · 1 cleared",
                         self.end_push("alice", ALICE_PHONE, self.END + 30)[0]["title"])

    def test_one_rows_unexpected_error_never_stops_another_persons_end_push(self):
        PUSH.subscribe("bob", {"endpoint": BOB_PHONE}, ["degraded"])
        Q.save("alice", setting(start="22:00"), DAY - 86400)
        Q.save("bob", setting(), DAY - 86400)
        Q.hold({"bob": [logged()]}, WANTS, NIGHT)
        real = Q._due

        def due(row, now):
            if row.get("start") == "22:00":
                raise RuntimeError("something unexpected")
            return real(row, now)
        with mock.patch.object(Q, "_due", due), mock.patch("builtins.print"):
            with self.assertRaises(RuntimeError):
                Q.step(self.END + 20, self.USERS)
        self.assertEqual([BOB_PHONE], [endpoint for endpoint, _ in self.posted])

    def test_an_unreadable_file_is_said_at_most_once_a_minute_by_the_looks(self):
        self.put("{")
        line = logged()
        with mock.patch("builtins.print") as said:
            for look in range(5):
                self.assertEqual({"alice": [line]}, Q.hold({"alice": [line]}, WANTS, NIGHT + 10 * look))
        self.assertEqual(1, said.call_count)

    def test_a_claim_on_the_end_push_round_never_holds_up_a_look_in_the_same_copy(self):
        import threading
        import time as clock
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["degraded"])
        PUSH.subscribe("bob", {"endpoint": BOB_PHONE}, ["outage", "degraded"])
        Q.save("alice", setting(), DAY - 86400)
        Q.save("bob", setting(start="06:00", end="12:00"), DAY - 86400)     # bob is quiet at 07:00
        Q.hold({"alice": [logged(key="disk:node-b", at=NIGHT)]}, WANTS, NIGHT)
        inside, leave = threading.Event(), threading.Event()
        real = Q._record

        def slow(row, *args):           # the end-push round's claim, stalled while it holds its lock
            if threading.current_thread().name == "claimer":
                inside.set()
                leave.wait(10)
            return real(row, *args)
        claimer = threading.Thread(target=lambda: Q._claim("alice", self.END + 20, {"degraded"}), name="claimer")
        self.addCleanup(claimer.join, 15)
        self.addCleanup(leave.set)
        with mock.patch.object(Q, "_record", slow):
            claimer.start()
            self.assertTrue(inside.wait(5))
            critical = ALERTS.note({"key": "host:node-a", "category": "outage", "severity": "critical", "event": True,
                                    "title": "Host node-a is not ready"}, self.END + 20)
            warning = logged(key="os:node-a", at=self.END + 20)     # bob's: this look has something to record
            began = clock.monotonic()
            with mock.patch("builtins.print"):
                posted = self.push_alerts([critical, warning], self.END + 20)
            took = clock.monotonic() - began
            leave.set()
            claimer.join(15)
        self.assertLess(took, 4)
        self.assertIn((BOB_PHONE, "high"), posted)

    def test_turning_quiet_hours_off_and_on_many_times_keeps_the_row_small(self):
        Q.save("alice", setting(), DAY - 86400)
        for n in range(500):            # no alert at all meanwhile: no night covers any line
            Q.save("alice", {"on": False}, NIGHT + 2 * n)
            Q.save("alice", setting(), NIGHT + 2 * n + 1)
        self.assertLessEqual(len(self.file()["users"]["alice"]["nights"]), 1)

    def test_quiet_hours_can_be_turned_off_while_the_alert_log_cannot_be_read(self):
        PUSH.subscribe("alice", {"endpoint": ALICE_PHONE}, ["degraded"])
        Q.save("alice", setting(), DAY - 86400)
        warning = ALERTS.note({"key": "os:node-a", "category": "degraded", "severity": "degraded", "event": True,
                               "title": "OS update held on node-a"}, NIGHT)
        moved = mock.Mock(side_effect=ValueError("Homestead's data is being moved"))
        with mock.patch.object(SHARED, "WRITE_GUARD", moved), mock.patch("builtins.print"):
            self.assertEqual({"alice": []}, Q.hold({"alice": [warning]}, WANTS, NIGHT))   # kept back, not recorded
        path = os.path.join(self.tmp.name, "alerts.json")
        with open(path, "rb") as handle:
            good = handle.read()
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{")
        self.assertFalse(Q.save("alice", {"on": False}, NIGHT + 10)["on"])
        with self.assertRaises(ValueError):                 # turning on still needs the log
            Q.save("alice", setting(), NIGHT + 15)
        with open(path, "wb") as handle:
            handle.write(good)
        self.assertEqual([("alice", "sent to 1 device")], Q.step(NIGHT + 30, self.USERS))
        self.assertIn("OS update held on node-a", self.end_push("alice", ALICE_PHONE, NIGHT + 40)[0]["body"])
        self.assertNotIn(warning["id"], self.handed("alice", ALICE_PHONE, NIGHT + 40))


if __name__ == "__main__":
    unittest.main()
