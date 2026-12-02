"""Quiet hours: when they are quiet, and the setting each person keeps."""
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
        for target, name in ((SHARED, "DIR"), (ALERTS, "DATA_DIR")):
            patcher = mock.patch.object(target, name, self.tmp.name)
            patcher.start()
            self.addCleanup(patcher.stop)

    def file(self):
        with open(os.path.join(self.tmp.name, Q.FILE), encoding="utf-8") as handle:
            return json.load(handle)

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
