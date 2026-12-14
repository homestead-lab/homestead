"""Homestead's configuration backed up to a sealed file, and restored part by part."""
import base64
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_config_backup as config
import homestead_kube as K
import homestead_routes as ROUTES
from fakes.kube import Kube
from rebind import keep_bound


KINDS = {"configmaps": "ConfigMap", "secrets": "Secret"}


def path(kind, name, namespace="lab"):
    return f"/api/v1/namespaces/{namespace}/{kind}/{name}"


PARTS = [
    {"id": "settings", "label": "Settings", "objects": [("configmaps", "lab", "homestead-settings")]},
    {"id": "users", "label": "Users and roles", "default": False, "caution": "signs everyone out",
     "objects": [("secrets", "lab", "homestead-auth")]},
    {"id": "ipam", "label": "IP addresses",
     "objects": [("configmaps", "lab", "homestead-ipam"), ("secrets", "lab", "homestead-unifi")]},
    {"id": "portal", "label": "Portal", "objects": [("configmaps", "lab", "homestead-portal")]},
]
SECRET = base64.b64encode(b'{"users":{"robin":{"hash":"x"}}}').decode()


class ConfigBackupTests(unittest.TestCase):
    """Runs on the shared fake API (tests/fakes/kube.py)."""
    def setUp(self):
        self.kube = self.enterContext(Kube())
        self.restored = []
        ROUTES._clear_notes()
        self.addCleanup(ROUTES._clear_notes)
        keep_bound(self, config)
        config.bind(K.kget, K.ksend, "2.8.212", PARTS, site=lambda: "Loft rack",
                    after_restore=self.restored.extend)
        self.put("configmaps", "homestead-settings", {"settings.json": '{"site_name":"Loft rack"}'})
        self.put("secrets", "homestead-auth", {"store.json": SECRET})
        self.put("configmaps", "homestead-ipam", {"ipam.json": '{"subnets":[1]}'})
        self.put("secrets", "homestead-unifi", {"key": base64.b64encode(b"unifi-key").decode()})

    def put(self, kind, name, data, namespace="lab"):
        """Someone (not the restore) leaves the object as it is now."""
        self.kube.add({"apiVersion": "v1", "kind": KINDS[kind],
                       "metadata": {"name": name, "namespace": namespace, "labels": {"homestead.io/managed": "true"}},
                       "data": data})

    def data(self, kind, name, namespace="lab"):
        return self.kube.object(path(kind, name, namespace))["data"]

    def test_the_file_says_what_it_holds_but_not_the_contents(self):
        doc = config.backup(None, "correct horse")
        text = json.dumps(doc)
        self.assertEqual("Loft rack", doc["site"])
        self.assertEqual(["settings", "users", "ipam", "portal"], [p["id"] for p in doc["parts"]])
        for secret in ("Loft rack\\\"", "unifi-key", SECRET, "subnets", "store.json"):
            self.assertNotIn(secret, text.replace('"site": "Loft rack"', ""))

    def test_a_short_passphrase_is_refused(self):
        with self.assertRaises(ValueError):
            config.backup(None, "short")

    def test_a_wrong_passphrase_is_refused(self):
        doc = config.backup(None, "correct horse")
        with self.assertRaises(PermissionError):
            config.inspect(doc, "wrong horse")

    def test_a_changed_file_is_refused(self):
        doc = config.backup(None, "correct horse")
        doc["site"] = "Somewhere else"
        with self.assertRaises(PermissionError):
            config.inspect(doc, "correct horse")
        doc = config.backup(None, "correct horse")
        data = bytearray(base64.b64decode(doc["data"]))
        data[0] ^= 1
        doc["data"] = base64.b64encode(bytes(data)).decode()
        with self.assertRaises(PermissionError):
            config.inspect(doc, "correct horse")

    def test_inspect_compares_each_part_with_now(self):
        doc = config.backup(None, "correct horse")
        self.put("configmaps", "homestead-ipam", {"ipam.json": '{"subnets":[1,2]}'})
        rows = {r["id"]: r for r in config.inspect(doc, "correct horse")["parts"]}
        self.assertEqual("same", rows["settings"]["state"])
        self.assertEqual("differs", rows["ipam"]["state"])
        self.assertEqual("empty", rows["portal"]["state"])
        self.assertFalse(rows["portal"]["restorable"])
        self.assertFalse(rows["users"]["default"])
        self.assertEqual("signs everyone out", rows["users"]["caution"])

    def test_only_the_chosen_parts_come_back(self):
        doc = config.backup(None, "correct horse")
        self.put("configmaps", "homestead-ipam", {"ipam.json": '{"subnets":[]}'})
        self.put("secrets", "homestead-unifi", {"key": base64.b64encode(b"new-key").decode()})
        self.put("configmaps", "homestead-settings", {"settings.json": '{"site_name":"Changed"}'})
        now = self.kube.object(path("configmaps", "homestead-ipam"))["metadata"]["resourceVersion"]
        result = config.restore(doc, "correct horse", ["ipam"])
        self.assertTrue(result["ok"])
        self.assertEqual(["ipam"], result["restored"])
        self.assertEqual([("ipam", "restored")], [(r["id"], r["state"]) for r in result["parts"]])
        self.assertNotIn("outcome", ROUTES._take_notes(), "a restore that finished is an ordinary success")
        self.assertEqual('{"subnets":[1]}', self.data("configmaps", "homestead-ipam")["ipam.json"])
        self.assertEqual(base64.b64encode(b"unifi-key").decode(), self.data("secrets", "homestead-unifi")["key"])
        self.assertEqual('{"site_name":"Changed"}', self.data("configmaps", "homestead-settings")["settings.json"])
        self.assertEqual(["ipam"], self.restored)
        # Its labels stay, and the update is made against the object as it is now.
        kept = self.kube.object(path("configmaps", "homestead-ipam"))["metadata"]
        self.assertEqual({"homestead.io/managed": "true"}, kept["labels"])
        put = [w for w in self.kube.writes if w[:2] == ("PUT", path("configmaps", "homestead-ipam"))]
        self.assertEqual(1, len(put))
        self.assertEqual(now, put[0][2]["metadata"].get("resourceVersion"), "the update names the version it read")

    def test_a_part_missing_here_is_created(self):
        doc = config.backup(["settings"], "correct horse")
        self.kube("DELETE", path("configmaps", "homestead-settings"))
        config.restore(doc, "correct horse", ["settings"])
        self.assertEqual('{"site_name":"Loft rack"}', self.data("configmaps", "homestead-settings")["settings.json"])

    def test_a_part_the_backup_did_not_hold_changes_nothing(self):
        doc = config.backup(None, "correct horse")
        self.put("configmaps", "homestead-portal", {"portal.json": "{}"})
        result = config.restore(doc, "correct horse", ["portal"])
        self.assertEqual([], result["restored"])
        self.assertEqual(["Portal"], result["skipped"])
        self.assertEqual([("portal", "skipped")], [(r["id"], r["state"]) for r in result["parts"]])
        self.assertEqual({"portal.json": "{}"}, self.data("configmaps", "homestead-portal"))

    def test_nothing_chosen_is_refused(self):
        doc = config.backup(None, "correct horse")
        with self.assertRaises(ValueError):
            config.restore(doc, "correct horse", [])

    def states(self, result):
        return [(r["id"], r["state"]) for r in result["parts"]]

    def test_a_failed_write_stops_the_restore_and_says_what_each_part_did(self):
        doc = config.backup(None, "correct horse")
        self.put("configmaps", "homestead-settings", {"settings.json": '{"site_name":"Changed"}'})
        self.put("configmaps", "homestead-ipam", {"ipam.json": '{"subnets":[]}'})
        self.put("secrets", "homestead-auth", {"store.json": "bmV3"})
        # The second object of IP addresses changed meanwhile: its PUT is refused.
        self.kube.fail(path("secrets", "homestead-unifi"), 409, method="PUT")
        result = config.restore(doc, "correct horse", ["settings", "ipam", "portal", "users"])
        self.assertFalse(result["ok"])
        self.assertEqual([("settings", "restored"), ("ipam", "failed"), ("portal", "not_started"),
                          ("users", "not_started")], self.states(result))
        self.assertEqual(["settings"], result["restored"])
        failed = result["parts"][1]
        self.assertIn("partly restored", failed["detail"])
        self.assertIn("homestead-unifi", failed["detail"], "it names the object whose write failed")
        self.assertLess(failed["detail"].index("partly restored"), failed["detail"].index("injected failure"),
                        "the cause comes first, then the full error")
        self.assertEqual("", result["parts"][2]["detail"], "a part not started says so by its state alone")
        self.assertEqual("error", ROUTES._take_notes().get("outcome"),
                         "answered 200 for the page, but the audit line says it did not succeed")
        self.assertIn("IP addresses", result["detail"])
        # What was written stays written; nothing after the failed part is touched.
        self.assertEqual('{"site_name":"Loft rack"}', self.data("configmaps", "homestead-settings")["settings.json"])
        self.assertEqual('{"subnets":[1]}', self.data("configmaps", "homestead-ipam")["ipam.json"])
        self.assertEqual({"store.json": "bmV3"}, self.data("secrets", "homestead-auth"))
        self.assertFalse([w for w in self.kube.writes if w[1] == path("secrets", "homestead-auth")])
        # The caches are cleared for every part written, the partly written one too.
        self.assertEqual(["settings", "ipam"], self.restored)

    def test_a_write_that_times_out_fails_its_part(self):
        doc = config.backup(None, "correct horse")
        self.kube.fail(path("configmaps", "homestead-settings"), TimeoutError("timed out"))
        result = config.restore(doc, "correct horse", ["settings", "ipam"])
        self.assertFalse(result["ok"])
        self.assertEqual([("settings", "failed"), ("ipam", "not_started")], self.states(result))
        self.assertIn("timed out", result["parts"][0]["detail"])
        self.assertEqual(["settings"], self.restored)

    def test_an_error_after_the_restore_does_not_hide_what_was_restored(self):
        def broken(parts):
            raise RuntimeError("cache unavailable")
        config.bind(K.kget, K.ksend, "2.8.212", PARTS, after_restore=broken)
        doc = config.backup(None, "correct horse")
        self.put("configmaps", "homestead-ipam", {"ipam.json": '{"subnets":[]}'})
        result = config.restore(doc, "correct horse", ["ipam"])
        self.assertFalse(result["ok"])
        self.assertEqual([("ipam", "restored")], self.states(result))
        self.assertIn("cache unavailable", result["detail"])
        self.assertTrue(result["detail"].startswith("Restored IP addresses."), result["detail"])
        self.assertEqual("error", ROUTES._take_notes().get("outcome"))
        self.assertEqual('{"subnets":[1]}', self.data("configmaps", "homestead-ipam")["ipam.json"])

    def test_an_unknown_part_is_refused_before_anything_is_written(self):
        doc = config.backup(None, "correct horse")
        with self.assertRaises(ValueError):
            config.restore(doc, "correct horse", ["settings", "nothing-like-this"])
        self.assertFalse([w for w in self.kube.writes if w[0] != "GET"])

    def test_another_file_is_not_mistaken_for_a_backup(self):
        with self.assertRaises(ValueError):
            config.inspect({"hello": "world"}, "correct horse")



class Store:
    """A setting a module keeps itself (a file on the data volume, say), as a
    part's piece: export, check and apply, over a plain value."""
    def __init__(self, value, refuse=None, fail_apply=False):
        self.value, self.refuse, self.fail_apply, self.applied = value, refuse, fail_apply, []

    def piece(self, name):
        return {"name": name, "export": lambda: self.value, "check": self.check, "apply": self.apply}

    def check(self, saved):
        if saved == self.refuse:
            raise ValueError(f"{saved} is not a value this release accepts")
        return {"checked": saved}

    def apply(self, checked):
        self.applied.append(checked)
        if self.fail_apply and checked.get("checked") != self.value:
            raise OSError("disk full")
        self.value = checked["checked"]


class ModulePartTests(unittest.TestCase):
    """Parts kept by their own module, beside the ConfigMap and Secret parts."""
    def setUp(self):
        self.kube = self.enterContext(Kube())
        ROUTES._clear_notes()
        self.addCleanup(ROUTES._clear_notes)
        keep_bound(self, config)
        self.hook, self.rules, self.trim = Store({"url": "https://example.com/hook"}), Store(["rule a"]), Store(None)
        self.restored = []
        self.bind()
        self.kube.add({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "homestead-settings", "namespace": "lab"},
                       "data": {"settings.json": '{"site_name":"Loft rack"}'}})

    def bind(self):
        parts = [
            {"id": "settings", "label": "Settings", "objects": [("configmaps", "lab", "homestead-settings")]},
            {"id": "alerts", "label": "Alerts", "pieces": [self.hook.piece("webhook"), self.rules.piece("rules")]},
            {"id": "trim", "label": "Weekly trim", "pieces": [self.trim.piece("trim")]},
            {"id": "target", "label": "Backup target", "default": False, "backup_default": False,
             "caution": "holds keys", "pieces": [Store({"url": "s3://bucket@region"}).piece("target")]},
        ]
        config.bind(K.kget, K.ksend, "2.8.212", parts, after_restore=self.restored.extend)

    def test_a_module_part_is_present_when_its_module_has_something_set(self):
        parts = {p["id"]: p for p in config.parts()}
        self.assertTrue(parts["alerts"]["present"])
        self.assertFalse(parts["trim"]["present"], "nothing set: nothing to back up")
        self.assertTrue(parts["settings"]["backup_default"])
        self.assertFalse(parts["target"]["backup_default"], "left out of a backup unless ticked")
        self.assertFalse(parts["target"]["default"])

    def test_a_module_part_comes_back_as_it_was_backed_up(self):
        doc = config.backup(["settings", "alerts"], "correct horse")
        self.hook.value, self.rules.value = {"url": "https://example.com/other"}, []
        rows = {r["id"]: r["state"] for r in config.inspect(doc, "correct horse")["parts"]}
        self.assertEqual({"settings": "same", "alerts": "differs"}, rows)
        result = config.restore(doc, "correct horse", ["alerts"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(["alerts"], result["restored"])
        self.assertEqual({"url": "https://example.com/hook"}, self.hook.value)
        self.assertEqual(["rule a"], self.rules.value)
        self.assertEqual(["alerts"], self.restored)

    def test_the_contents_of_a_module_part_are_sealed_like_the_rest(self):
        doc = config.backup(["alerts"], "correct horse")
        self.assertNotIn("example.com/hook", json.dumps(doc))

    def test_a_value_this_release_refuses_stops_the_restore_before_anything_is_written(self):
        self.rules.value = ["rule from a newer release"]
        doc = config.backup(["settings", "alerts"], "correct horse")
        self.rules.refuse = ["rule from a newer release"]
        self.rules.value, self.hook.value = [], {"url": "https://example.com/other"}
        self.kube.add({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "homestead-settings", "namespace": "lab"},
                       "data": {"settings.json": '{"site_name":"Changed"}'}})
        with self.assertRaises(ValueError) as caught:
            config.restore(doc, "correct horse", ["settings", "alerts"])
        self.assertIn("Alerts", str(caught.exception))
        self.assertIn("not a value this release accepts", str(caught.exception))
        self.assertIn("Nothing was restored", str(caught.exception))
        self.assertEqual([], self.hook.applied + self.rules.applied)
        self.assertFalse([w for w in self.kube.writes if w[0] != "GET"], "the settings part was not written either")
        self.assertEqual([], self.restored)

    def test_a_part_that_fails_half_way_is_put_back_as_it_was(self):
        doc = config.backup(["alerts"], "correct horse")
        self.hook.value, self.rules.value = {"url": "https://example.com/other"}, ["rule b"]
        self.rules.fail_apply = True
        result = config.restore(doc, "correct horse", ["alerts"])
        self.assertFalse(result["ok"])
        self.assertEqual([("alerts", "failed")], [(r["id"], r["state"]) for r in result["parts"]])
        self.assertIn("disk full", result["parts"][0]["detail"])
        self.assertIn("as it was", result["parts"][0]["detail"])
        self.assertEqual({"url": "https://example.com/other"}, self.hook.value, "the webhook written first is put back")
        self.assertEqual(["rule b"], self.rules.value)

    def test_a_piece_the_backup_did_not_hold_is_left_as_it_is(self):
        doc = config.backup(["trim"], "correct horse")
        self.trim.value = {"enabled": False}
        result = config.restore(doc, "correct horse", ["trim"])
        self.assertEqual(["Weekly trim"], result["skipped"])
        self.assertEqual({"enabled": False}, self.trim.value)
        self.assertEqual([], self.trim.applied)

    def test_a_module_part_that_cannot_be_read_stops_the_backup_and_names_it(self):
        def unreadable():
            raise OSError("alert-webhook.json is not JSON")
        self.hook.piece = lambda name, s=self.hook: {"name": name, "export": unreadable, "check": s.check, "apply": s.apply}
        self.bind()
        with self.assertRaises(ValueError) as caught:
            config.backup(["settings", "alerts"], "correct horse")
        self.assertIn("Alerts could not be read", str(caught.exception))
        self.assertIn("is not JSON", str(caught.exception))

    def unreadable_rules(self):
        def unreadable():
            raise OSError("logalerts.json is not JSON")
        self.rules.piece = lambda name, s=self.rules: {"name": name, "export": unreadable, "check": s.check, "apply": s.apply}
        self.bind()

    def test_a_part_whose_copy_here_cannot_be_read_is_written_anyway_and_the_answer_says_so(self):
        doc = config.backup(["settings", "alerts"], "correct horse")
        self.unreadable_rules()
        result = config.restore(doc, "correct horse", ["settings", "alerts"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(["settings", "alerts"], result["restored"])
        self.assertEqual(["rule a"], self.rules.value, "a restore is how a damaged store is repaired")
        self.assertIn("could not have been put back", result["detail"])
        self.assertIn("could not have been put back", result["parts"][1]["detail"])
        self.assertEqual("", result["parts"][0]["detail"])

    def test_a_failed_write_over_a_copy_that_could_not_be_read_says_it_was_not_put_back(self):
        doc = config.backup(["alerts"], "correct horse")
        self.hook.value = {"url": "https://example.com/other"}
        self.rules.value, self.rules.fail_apply = ["rule b"], True
        self.unreadable_rules()
        result = config.restore(doc, "correct horse", ["alerts"])
        self.assertFalse(result["ok"])
        detail = result["parts"][0]["detail"]
        self.assertIn("may be partly restored", detail)
        self.assertIn("could not have been put back", detail)
        self.assertEqual({"url": "https://example.com/other"}, self.hook.value, "the readable piece is put back")

    def test_a_part_refused_for_something_it_depends_on_is_not_written_and_the_others_go_ahead(self):
        doc = config.backup(["settings", "alerts"], "correct horse")
        self.kube.add({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "homestead-settings", "namespace": "lab"},
                       "data": {"settings.json": '{"site_name":"Changed"}'}})
        self.hook.value = {"url": "https://example.com/other"}

        def needs_the_log(value):
            raise ValueError("quiet hours cannot be restored while the alert log cannot be read")
        piece = self.hook.piece
        self.hook.piece = lambda name: {**piece(name), "prepare": needs_the_log}
        self.bind()
        result = config.restore(doc, "correct horse", ["settings", "alerts"])
        self.assertFalse(result["ok"])
        self.assertEqual([("settings", "restored"), ("alerts", "refused")],
                         [(r["id"], r["state"]) for r in result["parts"]])
        self.assertIn("alert log cannot be read", result["parts"][1]["detail"])
        self.assertIn("not restored: Alerts", result["detail"])
        self.assertEqual('{"site_name":"Loft rack"}', self.kube.object(path("configmaps", "homestead-settings"))["data"]["settings.json"])
        self.assertEqual([], self.hook.applied + self.rules.applied, "no piece of the refused part is written")

    def test_a_backup_that_names_no_parts_leaves_out_those_taken_only_when_ticked(self):
        doc = config.backup(None, "correct horse")
        self.assertEqual(["settings", "alerts", "trim"], [p["id"] for p in doc["parts"]])
        self.assertNotIn("target", config.unseal(doc, "correct horse"))

    def test_inspect_shows_a_part_it_cannot_read_here_as_differing_and_the_rest_as_they_are(self):
        doc = config.backup(["settings", "alerts"], "correct horse")
        self.unreadable_rules()
        rows = {r["id"]: r["state"] for r in config.inspect(doc, "correct horse")["parts"]}
        self.assertEqual({"settings": "same", "alerts": "differs"}, rows)

    def test_a_part_a_backup_made_by_an_older_release_lacks_is_skipped(self):
        doc = config.backup(["settings"], "correct horse")
        rows = {r["id"]: r for r in config.inspect(doc, "correct horse")["parts"]}
        self.assertEqual({"settings"}, set(rows))
        result = config.restore(doc, "correct horse", ["settings", "alerts"])
        self.assertTrue(result["ok"])
        self.assertEqual(["Alerts"], result["skipped"])


if __name__ == "__main__":
    unittest.main()
