"""A settings save changes only the sections it sends, and one based on
settings that have changed since is refused (#601)."""
import copy
import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import server
import homestead_update_checks as CHECKS
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster


STORED = server.APP_SETTINGS.validate({
    "site_name": "Shed", "catalog_url": "https://example.com/feed",
    "updates": {"policy": "maintenance_window", "notify_failures": False,
                "maintenance": {"days": [5, 6], "start": "03:00", "duration_minutes": 60}},
    "placement": {"rebalance": "suggest", "mode": "spread"}})


def setUpModule():
    # No cluster here: a read on the way to what a test checks fails at once, as on CI,
    # instead of looking the API server's name up (tests/fakes/kube.py no_cluster).
    unittest.enterModuleContext(no_cluster())


class SettingsMergeTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(self.forget)
        self.forget()

    def forget(self):
        for key in [k for k in server._cache if k.startswith("settings")]:
            server._cache.pop(key, None)

    def call(self, method, body=None, revision="7", put_fails=None, before=None, stored=None):
        text = stored if isinstance(stored, str) else json.dumps(STORED if stored is None else stored)
        current = {"metadata": {"resourceVersion": revision}, "data": {"settings.json": text}}
        handler = object.__new__(server.H)
        handler.path, handler.headers = "/api/settings", {}
        handler._guard = lambda path: False
        handler._body = lambda: copy.deepcopy(body)
        handler._client_ip = lambda: "127.0.0.1"
        handler._send = mock.Mock()
        with mock.patch.object(server.KUBE_HELPERS, "kget", return_value=copy.deepcopy(current)), \
             mock.patch.object(server.KUBE_HELPERS, "ksend", side_effect=put_fails) as send, \
             mock.patch.object(CHECKS, "invalidate"), \
             mock.patch.object(server.SETTINGS_HELPERS, "_fleet_rename"):
            if before:
                before()
            getattr(handler, "do_" + method)()
        return handler._send.call_args.args, send

    def saved(self, send):
        send.assert_called_once()
        method, path, body = send.call_args.args
        self.assertEqual("PUT", method)
        return json.loads(body["data"]["settings.json"])

    def test_the_settings_carry_the_revision_they_were_read_at(self):
        result, _ = self.call("GET")
        self.assertEqual(200, result[0])
        self.assertEqual("7", result[1]["revision"])

    def test_the_settings_carry_the_revision_when_another_reader_filled_the_cache_first(self):
        # The placement loop, MCP and others cache the settings without one.
        fill = lambda: server.CACHE.cached("settings", 15, server.SETTINGS_HELPERS.get_app_settings)
        result, _ = self.call("GET", before=fill)
        self.assertEqual("7", result[1]["revision"])

    def test_a_save_of_one_section_keeps_every_other_section(self):
        result, send = self.call("POST", {"mcp": {"enabled": True}})
        self.assertEqual(200, result[0])
        saved = self.saved(send)
        self.assertTrue(saved["mcp"]["enabled"])
        for section in ("site_name", "catalog_url", "updates", "placement", "thresholds", "smart"):
            self.assertEqual(STORED[section], saved[section], section)
        self.assertEqual(saved, {k: v for k, v in result[1].items() if k not in ("ok", "revision")})

    def test_a_save_of_part_of_a_section_keeps_the_rest_of_it(self):
        window = {"days": [0], "start": "01:00", "duration_minutes": 30}
        result, send = self.call("POST", {"updates": {"maintenance": window}})
        self.assertEqual(200, result[0])
        saved = self.saved(send)
        self.assertEqual(window, saved["updates"]["maintenance"])
        self.assertEqual("maintenance_window", saved["updates"]["policy"])
        self.assertFalse(saved["updates"]["notify_failures"])

    def test_a_save_based_on_the_current_revision_is_made(self):
        result, send = self.call("POST", {**STORED, "site_name": "Barn", "revision": "7"})
        self.assertEqual(200, result[0])
        self.assertEqual("Barn", self.saved(send)["site_name"])
        self.assertEqual("7", send.call_args.args[2]["metadata"]["resourceVersion"])

    def test_a_save_based_on_settings_changed_since_is_refused_and_changes_nothing(self):
        result, send = self.call("POST", {**STORED, "site_name": "Barn", "revision": "6"})
        self.assertEqual(409, result[0])
        send.assert_not_called()
        self.assertIn("changed", result[1]["error"])
        self.assertEqual("Shed", result[1]["settings"]["site_name"])
        self.assertEqual("7", result[1]["settings"]["revision"])

    def test_a_save_that_loses_the_race_to_kubernetes_is_refused_too(self):
        conflict = urllib.error.HTTPError("/api/v1", 409, "Conflict", {}, io.BytesIO(b"{}"))
        result, send = self.call("POST", {"site_name": "Barn", "revision": "7"}, put_fails=conflict)
        self.assertEqual(409, result[0])
        self.assertIn("changed", result[1]["error"])

    def test_a_save_before_the_settings_were_ever_stored_needs_no_revision(self):
        missing = urllib.error.HTTPError("/api/v1", 404, "Not Found", {}, io.BytesIO(b"{}"))
        with mock.patch.object(server.KUBE_HELPERS, "kget", side_effect=missing), \
             mock.patch.object(server.KUBE_HELPERS, "ksend") as send, \
             mock.patch.object(CHECKS, "invalidate"), \
             mock.patch.object(server.SETTINGS_HELPERS, "_fleet_rename"):
            saved = server.SETTINGS_HELPERS.save_app_settings({"site_name": "Barn", "revision": ""})
        self.assertEqual("Barn", saved["site_name"])
        self.assertEqual("POST", send.call_args.args[0])

    def test_an_invalid_section_is_refused_and_changes_nothing(self):
        result, send = self.call("POST", {"mcp": {"enabled": "yes"}})
        self.assertEqual(400, result[0])
        send.assert_not_called()



# A stored value this release refuses: "auto" after a rollback to a release
# that does not know it, a typo in a hand edit, a restore from a newer release.
REFUSED = {**copy.deepcopy(STORED), "placement": {**STORED["placement"], "rebalance": "sometimes"}}


class RefusedStoredSettingTests(unittest.TestCase):
    setUp, forget, call, saved = (SettingsMergeTests.setUp, SettingsMergeTests.forget,
                                  SettingsMergeTests.call, SettingsMergeTests.saved)

    def test_only_the_refused_section_falls_back_to_its_defaults(self):
        result, _ = self.call("GET", stored=REFUSED)
        self.assertEqual(200, result[0])
        settings = result[1]
        self.assertEqual("Shed", settings["site_name"])
        self.assertEqual(STORED["updates"], settings["updates"])
        self.assertEqual("off", settings["placement"]["rebalance"])
        self.assertEqual("7", settings["revision"])

    def test_the_settings_name_the_section_that_was_refused_and_why(self):
        result, _ = self.call("GET", stored=REFUSED)
        [refused] = result[1]["unaccepted"]
        self.assertEqual("placement", refused["section"])
        self.assertTrue(refused["label"])
        self.assertIn("after a host comes back", refused["error"])

    def test_settings_that_are_all_accepted_name_nothing(self):
        result, _ = self.call("GET")
        self.assertEqual([], result[1]["unaccepted"])

    def test_every_other_reader_gets_the_stored_values_too(self):
        with mock.patch.object(server.KUBE_HELPERS, "kget", return_value={
                "metadata": {"resourceVersion": "7"}, "data": {"settings.json": json.dumps(REFUSED)}}):
            settings = server.SETTINGS_HELPERS.get_app_settings()
        self.assertEqual("maintenance_window", settings["updates"]["policy"])
        self.assertEqual([5, 6], settings["updates"]["maintenance"]["days"])

    def test_a_save_of_another_section_keeps_every_stored_setting(self):
        result, send = self.call("POST", {"mcp": {"enabled": True}, "revision": "7"}, stored=REFUSED)
        self.assertEqual(200, result[0])
        saved = self.saved(send)
        self.assertTrue(saved["mcp"]["enabled"])
        self.assertEqual(REFUSED["placement"], saved["placement"])
        for section in ("site_name", "catalog_url", "updates", "thresholds", "smart"):
            self.assertEqual(STORED[section], saved[section], section)

    def test_a_save_of_the_whole_document_as_read_keeps_the_refused_section(self):
        # The Settings page, and server code that reads, changes and saves,
        # send back every section as read: the refused one shows its defaults.
        read, _ = self.call("GET", stored=REFUSED)
        body = {k: v for k, v in read[1].items() if k not in ("info", "unaccepted")}
        self.forget()
        result, send = self.call("POST", {**body, "site_name": "Barn"}, stored=REFUSED)
        self.assertEqual(200, result[0])
        saved = self.saved(send)
        self.assertEqual("Barn", saved["site_name"])
        self.assertEqual("sometimes", saved["placement"]["rebalance"])

    def test_a_save_that_changes_the_refused_section_replaces_it(self):
        change = {"placement": {"rebalance": "suggest", "mode": "spread"}, "revision": "7"}
        result, send = self.call("POST", change, stored=REFUSED)
        self.assertEqual(200, result[0])
        self.assertEqual("suggest", self.saved(send)["placement"]["rebalance"])

    def test_a_change_to_the_refused_section_is_still_checked(self):
        change = {"placement": {"rebalance": "never", "mode": "spread"}, "revision": "7"}
        result, send = self.call("POST", change, stored=REFUSED)
        self.assertEqual(400, result[0])
        send.assert_not_called()

    def test_a_save_keeps_settings_this_release_does_not_know(self):
        newer = {**copy.deepcopy(STORED), "backups": {"window": "01:00"}}
        newer["updates"] = {**newer["updates"], "hold_minutes": 30}
        result, send = self.call("POST", {"site_name": "Barn", "revision": "7"}, stored=newer)
        self.assertEqual(200, result[0])
        saved = self.saved(send)
        self.assertEqual({"window": "01:00"}, saved["backups"])
        self.assertEqual(30, saved["updates"]["hold_minutes"])
        self.assertEqual("maintenance_window", saved["updates"]["policy"])
        self.assertNotIn("revision", saved)

    def test_stored_settings_that_cannot_be_read_at_all_are_named_and_kept_aside_on_save(self):
        read, _ = self.call("GET", stored="{not json")
        self.assertEqual("", read[1]["unaccepted"][0]["section"])
        self.assertEqual("", read[1]["site_name"])
        self.forget()
        result, send = self.call("POST", {"site_name": "Barn", "revision": "7"}, stored="{not json")
        self.assertEqual(200, result[0])
        body = send.call_args.args[2]
        self.assertEqual("{not json", body["data"]["settings.unreadable.json"])
        self.assertEqual("Barn", json.loads(body["data"]["settings.json"])["site_name"])


    def test_the_text_kept_beside_survives_every_later_save(self):
        later = {"metadata": {"resourceVersion": "8"},
                 "data": {"settings.json": json.dumps(STORED), "settings.unreadable.json": "{not json"}}
        with mock.patch.object(server.KUBE_HELPERS, "kget", return_value=later), \
             mock.patch.object(server.KUBE_HELPERS, "ksend") as send, \
             mock.patch.object(CHECKS, "invalidate"), \
             mock.patch.object(server.SETTINGS_HELPERS, "_fleet_rename"):
            server.SETTINGS_HELPERS.save_app_settings({"site_name": "Barn", "revision": "8"})
        self.assertEqual("{not json", send.call_args.args[2]["data"]["settings.unreadable.json"])

    def test_use_the_default_saves_the_default_over_the_refused_section(self):
        read, _ = self.call("GET", stored=REFUSED)
        body = {k: v for k, v in read[1].items() if k not in ("info", "unaccepted")}
        self.forget()
        result, send = self.call("POST", {**body, "reset": ["placement"]}, stored=REFUSED)
        self.assertEqual(200, result[0])
        saved = self.saved(send)
        self.assertEqual("off", saved["placement"]["rebalance"])
        self.assertNotIn("reset", saved)
        self.assertNotIn("unaccepted", result[1], "nothing refused is left")

    def test_a_reset_that_is_not_a_list_of_section_names_is_refused(self):
        for reset in ([{}], "placement", [["placement"]]):
            with self.subTest(reset=reset):
                result, send = self.call("POST", {"site_name": "Barn", "reset": reset}, stored=REFUSED)
                self.assertEqual(400, result[0])
                send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
