"""Never change an unreviewed host or expose arbitrary firmware attributes."""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server" / "probe"))
import probe
import homestead_hp_power as HP


class Power(TestCase):
    def setUp(self):
        self.host = {"metadata": {"uid": "uid", "name": "host"}, "spec": {},
                     "status": {"nodeInfo": {"bootID": "boot"}, "conditions": [{"type": "Ready", "status": "True"}]}}
        self.body = dict(node="host", uid="uid", boot_id="boot", setting=HP.SETTINGS[0], old="Enable",
                         value="Disable", acknowledge=True, confirm="host")
        self.run = self.enterContext(mock.patch.object(HP.HOST, "run", return_value=SimpleNamespace(
            exit_code=0, cut=False, stdout="verified\n")))

    def test_probe_only_reports_supported_fields(self):
        values = {}
        with mock.patch.object(probe, "_read", side_effect=lambda path: values.get(path.replace("\\", "/"))):
            self.assertIsNone(probe.hp_power())
            base = probe.SYS + "/class/firmware-attributes/hp-bioscfg/"
            for key in (*HP.SETTINGS, "Secure Boot"):
                attr = base + "attributes/" + key + "/"
                values.update({attr + "current_value": "Enable", attr + "possible_values": "Disable;Enable",
                               attr + "type": "enumeration"})
            self.assertEqual(set(HP.SETTINGS), set(probe.hp_power()["settings"]))
            self.assertFalse(probe.hp_power()["editable"])
            for name in ("Setup Password", "SPM"):
                values[base + "authentication/" + name + "/is_enabled"] = "0"
            self.assertTrue(probe.hp_power()["editable"])
            values[base + "authentication/SPM/is_enabled"] = "1"
            self.assertFalse(probe.hp_power()["editable"])

    def test_probe_and_server_agree_on_every_choice(self):
        base = probe.SYS + "/class/firmware-attributes/hp-bioscfg/attributes/"
        for setting, options in HP.OPTIONS.items():
            prefix = base + setting + "/"
            for old in options:
                values = {prefix + "type": "enumeration", prefix + "possible_values": ";".join(options),
                          prefix + "current_value": old}
                with mock.patch.object(probe, "_read", side_effect=lambda path: values.get(path.replace("\\", "/"))):
                    self.assertEqual({setting: old}, probe.hp_power()["settings"])
                    values[prefix + "possible_values"] += ";Other"
                    self.assertIsNone(probe.hp_power())
                new = options[(options.index(old) + 1) % len(options)]
                body = dict(self.body, setting=setting, old=old, value=new)
                if setting in HP.READ_ONLY:
                    with self.assertRaises(ValueError):
                        HP.change(body, lambda _: self.host)
                else:
                    self.assertEqual(new, HP.change(body, lambda _: self.host)["value"])

    def test_ac_restore_is_an_explicit_choice_and_cannot_change_other_fields(self):
        body = dict(self.body, setting="After Power Loss", old="Power On", value="Previous State")
        for change in (dict(value="Power On"), dict(value="Enable"), dict(value="Power Off; true"),
                       dict(setting="Clear TPM"), dict(setting=[]), dict(setting="Wake On LAN")):
            with self.assertRaises(ValueError):
                HP.change({**body, **change}, lambda _: self.host)
        self.run.assert_not_called()
        HP.change(body, lambda _: self.host)
        script = self.run.call_args.args[1]
        self.assertIn("'Power Off;Power On;Previous State'", script)
        self.assertIn("'Power On'", script)
        self.assertIn("'Previous State' > current_value", script)
        self.assertNotIn("reboot", script)

    def test_reject_unreviewed_change(self):
        for changes in (dict(node="../"), dict(uid="new"), dict(boot_id="old"), dict(setting="Secure Boot"),
                        dict(confirm="other"), dict(old="Disable"), dict(value="Disable; true"), dict(acknowledge=1)):
            with self.assertRaises(ValueError):
                HP.change({**self.body, **changes}, lambda _: self.host)
        self.run.assert_not_called()

    def test_single_write_with_fresh_guards_and_readback(self):
        self.assertTrue(HP.change(self.body, lambda _: self.host)["saved"])
        node, script = self.run.call_args.args
        self.assertEqual(node, "host")
        self.assertTrue(self.run.call_args.kwargs["change"])
        self.assertEqual(1, script.count("> current_value"))
        self.assertNotIn("reboot", script)
        self.assertLess(script.index("Setup Password"), script.index("> current_value"))
        self.assertLess(script.index("= Enable"), script.index("> current_value"))
        self.assertGreater(script.index("= Disable"), script.index("> current_value"))
        self.run.return_value.exit_code = 1
        with self.assertRaises(ValueError):
            HP.change(self.body, lambda _: self.host)
