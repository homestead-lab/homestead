"""The settings modules keep themselves come back with a configuration
restore: UPS, alerts (webhook, log alerts, quiet hours), OS updates, weekly
trim, the host console, the platform version policy and, when ticked, the backup target. Only
the settings, each checked by its module before anything is written."""
import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_alert_webhook as WEBHOOK
import homestead_alerts as ALERTS
import homestead_config_backup as config
import homestead_config_parts as PARTS
import homestead_host_console as HOST_CONSOLE
import homestead_isos as ISOS
import homestead_kube as K
import homestead_logalerts as LOGALERTS
import homestead_longhorn as LH
import homestead_longhorn_target as TARGET
import homestead_os_rollout as OSR
import homestead_quiet_hours as QUIET
import homestead_shared as SHARED
import homestead_ups as UPS
import homestead_ups_rule as UPS_RULE
import homestead_validated as VALIDATED
import homestead_weekly_trim as TRIM
from fakes.kube import Kube
from rebind import keep_bound

PASS = "correct horse"
RULE = {"name": "Frames lost", "apps": ["media/player"], "query": "Unable to read frames", "regex": False,
        "case": False, "threshold": 10, "window": 1, "severity": "degraded"}


class ConfigPartsTests(unittest.TestCase):
    def setUp(self):
        self.kube = self.enterContext(Kube())
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = folder.name
        for target, name, value in ((SHARED, "DIR", self.dir), (ALERTS, "DATA_DIR", self.dir),
                                    (OSR, "DATA_DIR", self.dir), (HOST_CONSOLE, "DATA_DIR", self.dir), (TRIM, "DATA_DIR", self.dir),
                                    (VALIDATED, "DATA_DIR", self.dir), (LH, "kget", K.kget), (LH, "ksend", K.ksend),
                                    (ISOS, "kget", K.kget), (ISOS, "ksend", K.ksend),
                                    (WEBHOOK.OUTAGE, "_resolve", lambda host, port: ["198.51.100.20"])):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.leader = {}
        for name, fake in (("put", lambda section, value, **kw: self.leader.__setitem__(section, value)),
                           ("get", lambda section, *a, **kw: (self.leader.get(section), 0))):
            patcher = mock.patch.object(WEBHOOK.LEADER_STATE, name, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        keep_bound(self, LOGALERTS)
        LOGALERTS.bind(self.dir, workloads=lambda: [], withdraw=lambda *a: None)
        keep_bound(self, config)
        config.bind(K.kget, K.ksend, "2.9.1", PARTS.parts("lab", "lab", "homestead-settings"))

    # ------------------------------------------------------------ helpers
    def ids(self):
        return [p["id"] for p in config.PARTS]

    def round_trip(self, part, change):
        """Back the part up, change what is kept, restore it: the restore's answer."""
        doc = config.backup([part], PASS)
        change()
        return config.restore(doc, PASS, [part])

    def write(self, name, value):
        SHARED.write_json(os.path.join(self.dir, name), value)

    def read(self, name):
        with open(os.path.join(self.dir, name), encoding="utf-8") as handle:
            return json.load(handle)

    # ------------------------------------------------------------ the list
    def test_the_seven_settings_and_the_backup_target_are_parts(self):
        for part in ("ups", "alerts", "os-updates", "weekly-trim", "platform-policy", "backup-target"):
            self.assertIn(part, self.ids())

    def test_the_backup_target_is_backed_up_and_restored_only_when_ticked(self):
        target = {p["id"]: p for p in config.parts()}["backup-target"]
        self.assertFalse(target["backup_default"])
        self.assertFalse(target["default"])
        self.assertIn("keys", target["caution"])
        others = [p for p in config.parts() if p["id"] != "backup-target"]
        self.assertTrue(all(p["backup_default"] for p in others))

    # ------------------------------------------------------------ alerts
    def test_the_alert_webhook_log_alerts_and_quiet_hours_come_back(self):
        WEBHOOK.save({"webhook": "https://hooks.example.com/abc", "format": "ntfy", "min_severity": "critical", "lan": True})
        LOGALERTS.save(RULE, known_apps={"media/player"})
        with mock.patch.object(ALERTS, "log", return_value={"latest": 3}):
            QUIET.save("robin", {"on": True, "start": "22:00", "end": "07:00", "days": [0, 1], "tz": "UTC"}, 1000)

        def lose_everything():
            for name in ("alert-webhook.json", "logalerts.json", "quiet-hours.json"):
                os.remove(os.path.join(self.dir, name))
        with mock.patch.object(ALERTS, "log", return_value={"latest": 3}):
            result = self.round_trip("alerts", lose_everything)
        self.assertTrue(result["ok"], result)
        self.assertEqual("https://hooks.example.com/abc", WEBHOOK.load()["webhook"])
        self.assertEqual("ntfy", WEBHOOK.load()["format"])
        [rule] = LOGALERTS.listing()["rules"]
        self.assertEqual(("Frames lost", 10), (rule["name"], rule["threshold"]))
        robin = QUIET.view("robin", 1000)
        self.assertTrue(robin["on"])
        self.assertEqual(("22:00", "07:00", [0, 1]), (robin["start"], robin["end"], robin["days"]))

    def test_quiet_hours_held_copies_are_not_in_the_backup(self):
        with mock.patch.object(ALERTS, "log", return_value={"latest": 3}):
            QUIET.save("robin", {"on": True, "start": "22:00", "end": "07:00", "days": [0], "tz": "UTC"}, 1000)
        self.assertEqual({"robin": {"start": "22:00", "end": "07:00", "days": [0], "tz": "UTC"}},
                         PARTS._quiet_export())

    def test_a_log_alert_this_release_refuses_stops_the_restore_with_nothing_written(self):
        WEBHOOK.save({"webhook": "https://hooks.example.com/abc", "lan": True})
        LOGALERTS.save(RULE, known_apps={"media/player"})
        doc = config.backup(["alerts"], PASS)
        WEBHOOK.save({"webhook": "https://hooks.example.com/other", "lan": True})
        with mock.patch.object(LOGALERTS, "WINDOWS", (5, 15)):     # a release that no longer counts over 1 minute
            with self.assertRaises(ValueError) as caught:
                config.restore(doc, PASS, ["alerts"])
        self.assertIn("Nothing was restored", str(caught.exception))
        self.assertEqual("https://hooks.example.com/other", WEBHOOK.load()["webhook"], "the webhook was not written")

    # ------------------------------------------------------------ hosts
    def test_a_first_host_that_is_not_a_host_here_comes_back_and_does_not_block_the_restore(self):
        hosts = {"names": ["node-a"]}
        nodes = lambda path: {"items": [{"metadata": {"name": n}} for n in hosts["names"]]}
        with mock.patch.object(OSR, "kget", nodes, create=True):
            OSR.save_settings({"canary": "node-a", "soak_h": 6})
            doc = config.backup(["os-updates"], PASS)
            OSR.save_settings({})
            hosts["names"] = ["node-b"]
            self.assertTrue(config.restore(doc, PASS, ["os-updates"])["ok"])
        self.assertEqual(("node-a", 6), (OSR.settings()["canary"], OSR.settings()["soak_h"]))

    def test_os_update_settings_come_back_and_the_rollout_progress_stays(self):
        OSR.save_settings({"schedule": {"enabled": True, "days": ["sat"], "hour": 4, "tz": "Europe/Stockholm"},
                           "reboot": "never", "manage": "homestead"})
        doc = config.backup(["os-updates"], PASS)
        OSR.save_settings({})
        state = self.read("os-rollout.json")
        state["rollout"] = {"id": "r1"}
        self.write("os-rollout.json", state)
        self.assertTrue(config.restore(doc, PASS, ["os-updates"])["ok"])
        kept = self.read("os-rollout.json")
        self.assertEqual({"id": "r1"}, kept["rollout"], "the rollout under way is not the backup's")
        self.assertEqual(("never", "homestead", ["sat"]),
                         (kept["settings"]["reboot"], kept["settings"]["manage"], kept["settings"]["schedule"]["days"]))

    def test_weekly_trim_settings_come_back_without_its_results(self):
        self.write("weekly-trim.json", {"enabled": False, "weekday": 2, "hour": 5, "last": {"slot": 1}})
        result = self.round_trip("weekly-trim", lambda: self.write("weekly-trim.json", {"last": {"slot": 9}}))
        self.assertTrue(result["ok"], result)
        kept = self.read("weekly-trim.json")
        self.assertEqual((False, 2, 5), (kept["enabled"], kept["weekday"], kept["hour"]))
        self.assertEqual({"slot": 9}, kept["last"])

    def test_a_volume_longhorn_does_not_have_is_not_put_back_in_the_left_out_list(self):
        self.kube.add({"apiVersion": "longhorn.io/v1beta2", "kind": "Volume",
                       "metadata": {"name": "pvc-kept", "namespace": "longhorn-system"}})
        self.write("weekly-trim.json", {"enabled": True, "weekday": 5, "hour": 4,
                                        "left_out": {"pvc-kept": {"pvc": "media/rec", "by": "robin", "at": 1},
                                                     "pvc-gone": {"pvc": "old/data", "by": "robin", "at": 1}}})
        self.round_trip("weekly-trim", lambda: self.write("weekly-trim.json", {}))
        self.assertEqual(["pvc-kept"], list(self.read("weekly-trim.json")["left_out"]))

    def test_the_platform_version_policy_comes_back(self):
        VALIDATED.save_settings({"policy": "custom"})
        result = self.round_trip("platform-policy", lambda: VALIDATED.save_settings({"policy": "validated"}))
        self.assertTrue(result["ok"], result)
        self.assertEqual("custom", VALIDATED.settings()["platform"])

    def test_latest_stable_comes_back_as_latest_stable_not_custom(self):
        VALIDATED.save_settings({"policy": "latest"})
        result = self.round_trip("platform-policy", lambda: VALIDATED.save_settings({"policy": "validated"}))
        self.assertTrue(result["ok"], result)
        self.assertEqual("latest", VALIDATED.strategy())

    # ------------------------------------------------------------ UPS
    def test_the_ups_comes_back_with_its_shutdown_rule_turned_off(self):
        UPS._write({"host": "192.0.2.10", "port": 3493, "ups": "ups"})
        UPS_RULE._write_rule({"on": True, "after_minutes": 7, "runtime_below_minutes": 0})
        result = self.round_trip("ups", lambda: self.kube("DELETE", UPS._store()))
        self.assertTrue(result["ok"], result)
        self.assertEqual("192.0.2.10", UPS.load()["host"])
        rule = UPS_RULE.load_rule()
        self.assertEqual((False, 7), (rule["on"], rule["after_minutes"]),
                         "a rule that shuts the cluster down is turned on only by its own tick")

    # ------------------------------------------------------------ backup target
    def test_the_backup_target_comes_back_with_its_keys(self):
        self.kube.add({"apiVersion": "v1", "kind": "Secret",
                       "metadata": {"name": "my-keys", "namespace": "longhorn-system"},
                       "data": {"AWS_ACCESS_KEY_ID": base64.b64encode(b"AK1").decode(),
                                "AWS_SECRET_ACCESS_KEY": base64.b64encode(b"SK1").decode()}})
        self.kube.add({"apiVersion": "longhorn.io/v1beta2", "kind": "BackupTarget",
                       "metadata": {"name": "default", "namespace": "longhorn-system"},
                       "spec": {"backupTargetURL": "s3://backups@eu-north-1/", "credentialSecret": "my-keys",
                                "pollInterval": "5m"}})
        doc = config.backup(["backup-target"], PASS)
        self.kube("DELETE", f"{LH.API}/namespaces/longhorn-system/backuptargets/default")
        self.kube("DELETE", "/api/v1/namespaces/longhorn-system/secrets/my-keys")
        result = config.restore(doc, PASS, ["backup-target"])
        self.assertTrue(result["ok"], result)
        spec = self.kube.object(f"{LH.API}/namespaces/longhorn-system/backuptargets/default")["spec"]
        self.assertEqual("s3://backups@eu-north-1/", spec["backupTargetURL"])
        keys = TARGET._secret_keys(spec["credentialSecret"])
        self.assertEqual(("AK1", "SK1"), (keys["access_key"], keys["secret_key"]))

    def test_a_cifs_backup_target_comes_back_with_every_key_of_its_secret(self):
        creds = {"CIFS_USERNAME": "backup", "CIFS_PASSWORD": "pw-" + "123"}
        self.kube.add({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "cifs-keys", "namespace": "longhorn-system"},
                       "data": {k: base64.b64encode(v.encode()).decode() for k, v in creds.items()}})
        self.kube.add({"apiVersion": "longhorn.io/v1beta2", "kind": "BackupTarget",
                       "metadata": {"name": "default", "namespace": "longhorn-system"},
                       "spec": {"backupTargetURL": "cifs://192.0.2.30/backups", "credentialSecret": "cifs-keys",
                                "pollInterval": "300s"}})
        doc = config.backup(["backup-target"], PASS)
        self.kube("DELETE", f"{LH.API}/namespaces/longhorn-system/backuptargets/default")
        self.kube("DELETE", "/api/v1/namespaces/longhorn-system/secrets/cifs-keys")
        self.assertTrue(config.restore(doc, PASS, ["backup-target"])["ok"])
        spec = self.kube.object(f"{LH.API}/namespaces/longhorn-system/backuptargets/default")["spec"]
        self.assertEqual(("cifs://192.0.2.30/backups", "cifs-keys", "300s"),
                         (spec["backupTargetURL"], spec["credentialSecret"], spec["pollInterval"]))
        data = self.kube.object("/api/v1/namespaces/longhorn-system/secrets/cifs-keys")["data"]
        self.assertEqual(creds, {k: base64.b64decode(v).decode() for k, v in data.items()})

    def harvester(self, value):
        self.kube.add({"apiVersion": "harvesterhci.io/v1beta1", "kind": "Setting",
                       "metadata": {"name": "backup-target"}, "value": json.dumps(value) if value else ""})

    def harvester_value(self):
        raw = self.kube.object(TARGET.HARVESTER_TARGET).get("value") or ""
        return json.loads(raw) if raw else {}

    def test_a_harvester_s3_target_comes_back_with_its_keys_endpoint_and_addressing_style(self):
        s3 = {"type": "s3", "endpoint": "https://s3.example.com", "bucketName": "backups", "bucketRegion": "eu-north-1",
              "accessKeyId": "AK1", "secretAccessKey": "SK1", "virtualHostedStyle": True, "refreshIntervalInSeconds": 300}
        self.harvester(s3)
        doc = config.backup(["backup-target"], PASS)
        self.kube("DELETE", TARGET.HARVESTER_TARGET)
        self.harvester({})
        self.assertTrue(config.restore(doc, PASS, ["backup-target"])["ok"])
        self.assertEqual(s3, self.harvester_value())

    def test_a_harvester_nfs_target_comes_back(self):
        nfs = {"type": "nfs", "endpoint": "nfs://192.0.2.40:/backups", "refreshIntervalInSeconds": 60}
        self.harvester(nfs)
        doc = config.backup(["backup-target"], PASS)
        self.kube("DELETE", TARGET.HARVESTER_TARGET)
        self.harvester({})
        self.assertTrue(config.restore(doc, PASS, ["backup-target"])["ok"])
        self.assertEqual(nfs, self.harvester_value())

    def test_a_harvester_refusal_that_echoes_the_keys_never_shows_them(self):
        secret_key = "SK" + "-echoed-" + "9f2c"
        s3 = {"type": "s3", "endpoint": "https://s3.example.com", "bucketName": "backups", "bucketRegion": "eu-north-1",
              "accessKeyId": "AK-echoed", "secretAccessKey": secret_key, "virtualHostedStyle": False,
              "refreshIntervalInSeconds": 300}
        self.harvester(s3)
        doc = config.backup(["backup-target"], PASS)
        self.kube("DELETE", TARGET.HARVESTER_TARGET)
        self.harvester({})

        def refuse(method, path, body):
            raise self.kube._error(400, "BadRequest", f"admission webhook denied the request: {json.dumps(body)}", path)
        self.kube.react("PATCH", TARGET.HARVESTER_TARGET, refuse)
        result = config.restore(doc, PASS, ["backup-target"])
        self.assertFalse(result["ok"])
        shown = json.dumps(result)
        self.assertNotIn(secret_key, shown)
        self.assertNotIn("AK-echoed", shown)
        self.assertIn(PARTS.TARGET_REFUSED, result["parts"][0]["detail"])

    def s3_target(self, url="s3://backups@eu-north-1/", secret="my-keys"):
        self.kube.add({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": secret, "namespace": "longhorn-system"},
                       "data": {"AWS_ACCESS_KEY_ID": base64.b64encode(b"AK1").decode(),
                                "AWS_SECRET_ACCESS_KEY": base64.b64encode(b"SK1").decode()}})
        self.kube.add({"apiVersion": "longhorn.io/v1beta2", "kind": "BackupTarget",
                       "metadata": {"name": "default", "namespace": "longhorn-system"},
                       "spec": {"backupTargetURL": url, "credentialSecret": secret, "pollInterval": "5m"}})

    def target_spec(self):
        return self.kube.object(f"{LH.API}/namespaces/longhorn-system/backuptargets/default")["spec"]

    def test_a_target_changed_during_the_restore_keeps_the_change_and_its_secret(self):
        self.s3_target()
        doc = config.backup(["backup-target"], PASS)
        self.kube("PUT", f"{LH.API}/namespaces/longhorn-system/backuptargets/default",
                  {**self.kube.object(f"{LH.API}/namespaces/longhorn-system/backuptargets/default"),
                   "spec": {"backupTargetURL": "nfs://192.0.2.40:/old", "credentialSecret": "", "pollInterval": "5m"}})
        self.kube("PUT", "/api/v1/namespaces/longhorn-system/secrets/my-keys",
                  {**self.kube.object("/api/v1/namespaces/longhorn-system/secrets/my-keys"),
                   "data": {"AWS_ACCESS_KEY_ID": base64.b64encode(b"AK2").decode()}})
        before = TARGET.backup_target_state()
        admin = {"harvester": False, "value": {"backupTargetURL": "nfs://192.0.2.41:/new", "credentialSecret": "",
                                               "pollInterval": "5m"}}
        real = TARGET.replace_backup_target_state

        def admin_saves_first(expected, replacement):
            real(before, admin)         # an admin saves a new target between the read and the write
            return real(expected, replacement)
        with mock.patch.object(TARGET, "replace_backup_target_state", side_effect=admin_saves_first):
            result = config.restore(doc, PASS, ["backup-target"])
        self.assertFalse(result["ok"])
        self.assertEqual("nfs://192.0.2.41:/new", self.target_spec()["backupTargetURL"], "the admin's change stands")
        data = self.kube.object("/api/v1/namespaces/longhorn-system/secrets/my-keys")["data"]
        self.assertEqual({"AWS_ACCESS_KEY_ID": base64.b64encode(b"AK2").decode()}, data, "the Secret is put back")

    def test_putting_back_leaves_a_target_an_admin_changed_after_the_restore_wrote_it(self):
        self.s3_target()
        doc = config.backup(["backup-target", "os-updates"], PASS)
        self.kube("PUT", f"{LH.API}/namespaces/longhorn-system/backuptargets/default",
                  {**self.kube.object(f"{LH.API}/namespaces/longhorn-system/backuptargets/default"),
                   "spec": {"backupTargetURL": "nfs://192.0.2.40:/old", "credentialSecret": "", "pollInterval": "5m"}})
        target = next(p for p in config.PARTS if p["id"] == "backup-target")
        piece = target["pieces"][0]
        apply = piece["apply"]

        def apply_then_admin_saves(value):
            apply(value)
            TARGET.replace_backup_target_state(TARGET.backup_target_state(), {"harvester": False, "value": {
                "backupTargetURL": "nfs://192.0.2.41:/new", "credentialSecret": "", "pollInterval": "5m"}})
            raise RuntimeError("a later write failed")
        piece["apply"] = apply_then_admin_saves
        result = config.restore(doc, PASS, ["backup-target"])
        self.assertFalse(result["ok"])
        self.assertIn("may be partly restored", result["parts"][0]["detail"])
        self.assertEqual("nfs://192.0.2.41:/new", self.target_spec()["backupTargetURL"])

    def secret(self, name="my-keys"):
        found = K.get_optional(f"/api/v1/namespaces/longhorn-system/secrets/{name}")
        return None if found is None else {k: base64.b64decode(v) for k, v in (found.get("data") or {}).items()}

    def test_a_target_still_set_gets_its_deleted_secret_back(self):
        self.s3_target()
        doc = config.backup(["backup-target"], PASS)
        self.kube("DELETE", "/api/v1/namespaces/longhorn-system/secrets/my-keys")
        result = config.restore(doc, PASS, ["backup-target"])
        self.assertTrue(result["ok"], result)
        self.assertEqual({"AWS_ACCESS_KEY_ID": b"AK1", "AWS_SECRET_ACCESS_KEY": b"SK1"}, self.secret())

    def test_a_target_still_set_gets_its_secret_keys_back_when_they_changed(self):
        self.s3_target()
        doc = config.backup(["backup-target"], PASS)
        self.kube("PUT", "/api/v1/namespaces/longhorn-system/secrets/my-keys",
                  {**self.kube.object("/api/v1/namespaces/longhorn-system/secrets/my-keys"),
                   "data": {"AWS_ACCESS_KEY_ID": base64.b64encode(b"AK9").decode()}})
        self.assertTrue(config.restore(doc, PASS, ["backup-target"])["ok"])
        self.assertEqual({"AWS_ACCESS_KEY_ID": b"AK1", "AWS_SECRET_ACCESS_KEY": b"SK1"}, self.secret())

    def test_a_binary_value_in_the_targets_secret_comes_back_byte_for_byte(self):
        der = bytes([0x30, 0x82, 0x01, 0xff, 0x00, 0x80, 0xfe])
        self.s3_target()
        found = self.kube.object("/api/v1/namespaces/longhorn-system/secrets/my-keys")
        self.kube("PUT", "/api/v1/namespaces/longhorn-system/secrets/my-keys",
                  {**found, "data": {**found["data"], "AWS_CERT": base64.b64encode(der).decode()}})
        doc = config.backup(["backup-target"], PASS)
        self.kube("DELETE", "/api/v1/namespaces/longhorn-system/secrets/my-keys")
        self.assertTrue(config.restore(doc, PASS, ["backup-target"])["ok"])
        self.assertEqual(der, self.secret()["AWS_CERT"])

    def test_a_refused_target_write_leaves_keys_an_admin_saved_into_the_secret_meanwhile(self):
        self.s3_target()
        doc = config.backup(["backup-target"], PASS)
        self.kube("PUT", f"{LH.API}/namespaces/longhorn-system/backuptargets/default",
                  {**self.kube.object(f"{LH.API}/namespaces/longhorn-system/backuptargets/default"),
                   "spec": {"backupTargetURL": "nfs://192.0.2.40:/old", "credentialSecret": "", "pollInterval": "5m"}})
        self.kube("DELETE", "/api/v1/namespaces/longhorn-system/secrets/my-keys")
        before, real = TARGET.backup_target_state(), TARGET.replace_backup_target_state

        def admin_saves_first(expected, replacement):
            self.kube("PUT", "/api/v1/namespaces/longhorn-system/secrets/my-keys",
                      {**self.kube.object("/api/v1/namespaces/longhorn-system/secrets/my-keys"),
                       "data": {"AWS_ACCESS_KEY_ID": base64.b64encode(b"ADMIN").decode()}})
            real(before, {"harvester": False, "value": {"backupTargetURL": "nfs://192.0.2.41:/new",
                                                        "credentialSecret": "", "pollInterval": "5m"}})
            return real(expected, replacement)
        with mock.patch.object(TARGET, "replace_backup_target_state", side_effect=admin_saves_first):
            self.assertFalse(config.restore(doc, PASS, ["backup-target"])["ok"])
        self.assertEqual({"AWS_ACCESS_KEY_ID": b"ADMIN"}, self.secret(), "the admin's keys stay")

    def fail_after_target_write(self, then=None):
        """The target piece writes, then the part fails: what puts back runs."""
        piece = next(p for p in config.PARTS if p["id"] == "backup-target")["pieces"][0]
        apply = piece["apply"]

        def apply_then_fail(value):
            apply(value)
            if then:
                then()
            raise RuntimeError("a later write failed")
        piece["apply"] = apply_then_fail

    def set_secret(self, data, name="my-keys"):
        path = f"/api/v1/namespaces/longhorn-system/secrets/{name}"
        self.kube("PUT", path, {**self.kube.object(path), "data": {k: base64.b64encode(v).decode() for k, v in data.items()}})

    def test_a_failed_restore_puts_back_the_keys_an_unchanged_targets_secret_held(self):
        self.s3_target()
        doc = config.backup(["backup-target"], PASS)
        self.set_secret({"AWS_ACCESS_KEY_ID": b"AK9", "AWS_SECRET_ACCESS_KEY": b"SK9"})
        self.fail_after_target_write()
        result = config.restore(doc, PASS, ["backup-target"])
        self.assertIn("put back as it was", result["parts"][0]["detail"])
        self.assertEqual({"AWS_ACCESS_KEY_ID": b"AK9", "AWS_SECRET_ACCESS_KEY": b"SK9"}, self.secret())

    def test_a_failed_restore_removes_the_secret_it_made_for_an_unchanged_target(self):
        self.s3_target()
        doc = config.backup(["backup-target"], PASS)
        self.kube("DELETE", "/api/v1/namespaces/longhorn-system/secrets/my-keys")
        self.fail_after_target_write()
        result = config.restore(doc, PASS, ["backup-target"])
        self.assertIn("put back as it was", result["parts"][0]["detail"])
        self.assertIsNone(self.secret())
        self.assertEqual("my-keys", self.target_spec()["credentialSecret"])

    def test_a_secret_that_was_empty_before_the_restore_is_put_back_empty(self):
        self.s3_target()
        doc = config.backup(["backup-target"], PASS)
        self.set_secret({})
        self.fail_after_target_write()
        result = config.restore(doc, PASS, ["backup-target"])
        self.assertIn("put back as it was", result["parts"][0]["detail"])
        self.assertEqual({}, self.secret())

    def test_putting_back_leaves_keys_an_admin_saved_into_the_secret_after_the_restore_wrote_it(self):
        self.s3_target()
        doc = config.backup(["backup-target"], PASS)
        self.set_secret({"AWS_ACCESS_KEY_ID": b"AK9", "AWS_SECRET_ACCESS_KEY": b"SK9"})
        self.fail_after_target_write(then=lambda: self.set_secret({"AWS_ACCESS_KEY_ID": b"ADMIN"}))
        result = config.restore(doc, PASS, ["backup-target"])
        self.assertIn("may be partly restored", result["parts"][0]["detail"])
        self.assertEqual({"AWS_ACCESS_KEY_ID": b"ADMIN"}, self.secret())

    def test_credentials_not_stored_as_a_secret_holds_them_are_refused_before_anything_is_written(self):
        self.s3_target()
        piece = next(p for p in config.PARTS if p["id"] == "backup-target")["pieces"][0]
        export = piece["export"]
        secret_text = "SK" + "-plain-" + "77aa"
        for bad in (secret_text, base64.b64encode(b"SK1").decode()[:2] + " " + base64.b64encode(b"SK1").decode()[2:]):
            with self.subTest(bad=bad):
                piece["export"] = lambda: {**export(), "data": {"AWS_ACCESS_KEY_ID": base64.b64encode(b"AK1").decode(),
                                                               "AWS_SECRET_ACCESS_KEY": bad}}
                doc = config.backup(["backup-target"], PASS)
                piece["export"] = export
                self.kube.writes.clear()
                with self.assertRaises(ValueError) as caught:
                    config.restore(doc, PASS, ["backup-target"])
                self.assertIn("Nothing was restored", str(caught.exception))
                self.assertNotIn(secret_text, str(caught.exception))
                self.assertNotIn("SK1", str(caught.exception))
                self.assertEqual([], self.kube.writes, "nothing is written")

    def test_a_failed_restore_onto_no_target_removes_the_secret_it_made(self):
        self.s3_target()
        doc = config.backup(["backup-target"], PASS)
        self.kube("DELETE", f"{LH.API}/namespaces/longhorn-system/backuptargets/default")
        self.kube("DELETE", "/api/v1/namespaces/longhorn-system/secrets/my-keys")
        target = next(p for p in config.PARTS if p["id"] == "backup-target")
        piece = target["pieces"][0]
        apply = piece["apply"]

        def apply_then_fail(value):
            apply(value)
            raise RuntimeError("a later write failed")
        piece["apply"] = apply_then_fail
        result = config.restore(doc, PASS, ["backup-target"])
        self.assertIn("put back as it was", result["parts"][0]["detail"])
        self.assertIsNone(K.get_optional("/api/v1/namespaces/longhorn-system/secrets/my-keys"))
        self.assertEqual("", (TARGET.backup_target_state()["value"] or {}).get("backupTargetURL", ""))

    def test_a_backup_that_names_no_parts_holds_no_backup_target_keys(self):
        self.kube.add({"apiVersion": "longhorn.io/v1beta2", "kind": "BackupTarget",
                       "metadata": {"name": "default", "namespace": "longhorn-system"},
                       "spec": {"backupTargetURL": "nfs://192.0.2.40:/backups", "credentialSecret": "", "pollInterval": "5m"}})
        doc = config.backup(None, PASS)
        self.assertNotIn("backup-target", [p["id"] for p in doc["parts"]])

    # ------------------------------------------------------------ put back as it was
    def test_a_ups_restore_that_fails_half_way_leaves_the_shutdown_rule_on_as_it_was(self):
        UPS._write({"host": "192.0.2.10", "port": 3493, "ups": "ups"})
        UPS_RULE._write_rule({"on": True, "after_minutes": 7, "runtime_below_minutes": 0})
        doc = config.backup(["ups"], PASS)
        UPS._write({"host": "192.0.2.11", "port": 3493, "ups": "ups"})
        real, calls = UPS_RULE._write_rule, []

        def fails_once(value):
            calls.append(value)
            if len(calls) == 1:
                raise OSError("API server went away")
            return real(value)
        with mock.patch.object(UPS_RULE, "_write_rule", side_effect=fails_once):
            result = config.restore(doc, PASS, ["ups"])
        self.assertFalse(result["ok"])
        self.assertIn("put back as it was", result["parts"][0]["detail"])
        self.assertEqual("192.0.2.11", UPS.load()["host"])
        self.assertTrue(UPS_RULE.load_rule()["on"], "the rule is put back as it was, not as a restore turns it")

    def test_quiet_hours_put_back_turns_off_a_person_the_restore_turned_on(self):
        rule = {"on": True, "start": "22:00", "end": "07:00", "days": [0], "tz": "UTC"}
        with mock.patch.object(ALERTS, "log", return_value={"latest": 3}):
            QUIET.save("robin", rule, 1000)
            LOGALERTS.save(RULE, known_apps={"media/player"})
            doc = config.backup(["alerts"], PASS)
            QUIET.save("robin", {"on": False}, 1001)
            # Quiet hours are written first here, then the log alerts' write fails.
            alerts = config.PARTS[[p["id"] for p in config.PARTS].index("alerts")]
            quiet, rules = alerts["pieces"][2], dict(alerts["pieces"][1])
            rules["apply"] = mock.Mock(side_effect=OSError("disk full"))
            alerts["pieces"] = [quiet, rules]
            result = config.restore(doc, PASS, ["alerts"])
            self.assertFalse(result["ok"])
            self.assertFalse(QUIET.view("robin", 1002)["on"], "robin had quiet hours off before the restore")

    def test_quiet_hours_are_not_restored_while_the_alert_log_cannot_be_read_and_the_other_parts_are(self):
        with mock.patch.object(ALERTS, "log", return_value={"latest": 3}):
            QUIET.save("robin", {"on": True, "start": "22:00", "end": "07:00", "days": [0], "tz": "UTC"}, 1000)
        OSR.save_settings({"reboot": "never"})
        doc = config.backup(["alerts", "os-updates"], PASS)
        OSR.save_settings({})
        with mock.patch.object(ALERTS, "log", side_effect=OSError("alerts.json cannot be read")):
            result = config.restore(doc, PASS, ["alerts", "os-updates"])
        self.assertFalse(result["ok"])
        self.assertEqual([("alerts", "refused"), ("os-updates", "restored")],
                         [(r["id"], r["state"]) for r in result["parts"]])
        self.assertIn("alert log cannot be read", result["parts"][0]["detail"])
        self.assertEqual("never", OSR.settings()["reboot"])

    def test_the_weekly_trim_is_not_restored_while_longhorn_cannot_be_read_and_the_other_parts_are(self):
        self.write("weekly-trim.json", {"enabled": False, "weekday": 2, "hour": 5,
                                        "left_out": {"pvc-a": {"pvc": "media/rec", "by": "robin", "at": 1}}})
        VALIDATED.save_settings({"policy": "custom"})
        doc = config.backup(["weekly-trim", "platform-policy"], PASS)
        VALIDATED.save_settings({"policy": "validated"})
        self.kube.fail(f"{LH.API}/namespaces/longhorn-system/volumes", 503, times=10)
        result = config.restore(doc, PASS, ["weekly-trim", "platform-policy"])
        self.assertEqual([("weekly-trim", "refused"), ("platform-policy", "restored")],
                         [(r["id"], r["state"]) for r in result["parts"]])
        self.assertIn("Longhorn's volumes could not be read", result["parts"][0]["detail"])
        self.assertEqual("custom", VALIDATED.settings()["platform"])

    def test_a_restore_never_writes_over_a_ups_record_that_was_saved_valid_meanwhile(self):
        UPS._write({"host": "192.0.2.10", "port": 3493, "ups": "ups"})
        doc = config.backup(["ups"], PASS)
        UPS._write({"host": "192.0.2.99", "port": 3493, "ups": "ups"})
        garbled = ValueError("ups.json in homestead-ups is not valid JSON, so nothing was changed")
        with mock.patch.object(UPS, "_write", side_effect=garbled), \
                mock.patch.object(UPS, "_record_broken", side_effect=[True, False, False]):
            result = config.restore(doc, PASS, ["ups"])
        self.assertFalse(result["ok"])
        self.assertEqual("failed", result["parts"][0]["state"])
        self.assertIn("changed meanwhile", result["parts"][0]["detail"])
        self.assertEqual("192.0.2.99", UPS.load()["host"], "the valid record is kept")

    def test_a_ups_whose_record_here_cannot_be_read_is_repaired_by_a_restore(self):
        UPS._write({"host": "192.0.2.10", "port": 3493, "ups": "ups"})
        doc = config.backup(["ups"], PASS)
        self.kube.add({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": UPS._store().rsplit("/", 1)[1], "namespace": "lab"},
                       "data": {"ups.json": "[not settings]"}})
        result = config.restore(doc, PASS, ["ups"])
        self.assertTrue(result["ok"], result)
        self.assertIn("could not have been put back", result["detail"])
        self.assertEqual("192.0.2.10", UPS.load()["host"])

    # ------------------------------------------------------------ ISO library
    def test_the_iso_library_folders_and_keep_days_come_back(self):
        ISOS._save_settings(folders=[{"share": "media", "path": "isos"}], keep_days=30)
        result = self.round_trip("iso-library", lambda: self.kube("DELETE", f"/api/v1/namespaces/lab/configmaps/{ISOS.CONFIGMAP}"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(([{"share": "media", "path": "isos"}], 30), (ISOS.folders(), ISOS.keep_days()))

    # ------------------------------------------------------------ host console
    def test_whether_hosts_have_the_console_comes_back_and_each_hosts_own_record_stays(self):
        HOST_CONSOLE.set_cluster(True, "robin")
        self.write("host-consoles.json", dict(self.read("host-consoles.json"), **{"node-a": {"uid": "u1", "enabled": True}}))
        doc = config.backup(["host-console"], PASS)
        HOST_CONSOLE.set_cluster(False, "robin")
        result = config.restore(doc, PASS, ["host-console"])
        self.assertTrue(result["ok"], result)
        self.assertIs(True, HOST_CONSOLE.wanted())
        self.assertEqual({"uid": "u1", "enabled": True}, self.read("host-consoles.json")["node-a"])

    def test_a_console_setting_that_was_turned_off_comes_back_off(self):
        HOST_CONSOLE.set_cluster(False, "robin")
        result = self.round_trip("host-console", lambda: os.remove(os.path.join(self.dir, "host-consoles.json")))
        self.assertTrue(result["ok"], result)
        self.assertIs(False, HOST_CONSOLE.wanted())

    def test_a_host_console_setting_nobody_chose_is_not_in_the_backup(self):
        self.write("host-consoles.json", {"node-a": {"uid": "u1", "enabled": True}})
        self.assertEqual("empty", next(p["state"] for p in config.inspect(config.backup(["host-console"], PASS), PASS)["parts"]))

    def test_a_console_setting_that_is_not_on_or_off_is_refused_before_anything_is_written(self):
        HOST_CONSOLE.set_cluster(True, "robin")
        piece = next(p for p in config.PARTS if p["id"] == "host-console")["pieces"][0]
        export = piece["export"]
        piece["export"] = lambda: {"enabled": "yes"}
        doc = config.backup(["host-console"], PASS)
        piece["export"] = export
        before = self.read("host-consoles.json")
        with self.assertRaises(ValueError):
            config.restore(doc, PASS, ["host-console"])
        self.assertEqual(before, self.read("host-consoles.json"))

    def test_a_failed_restore_puts_a_console_setting_nobody_chose_back_to_unchosen(self):
        HOST_CONSOLE.set_cluster(True, "robin")
        doc = config.backup(["host-console"], PASS)
        self.write("host-consoles.json", {"node-a": {"uid": "u1", "enabled": True}})
        piece = next(p for p in config.PARTS if p["id"] == "host-console")["pieces"][0]
        apply = piece["apply"]

        def apply_then_fail(value):
            apply(value)
            raise RuntimeError("a later write failed")
        piece["apply"] = apply_then_fail
        result = config.restore(doc, PASS, ["host-console"])
        self.assertFalse(result["ok"])
        self.assertEqual({"node-a": {"uid": "u1", "enabled": True}}, self.read("host-consoles.json"))

    def test_a_backup_target_with_no_keys_for_s3_is_refused_before_anything_is_written(self):
        with self.assertRaises(ValueError):
            PARTS._target_check({"url": "s3://backups@eu-north-1/", "poll": "5m", "data": {}})
        with self.assertRaises(ValueError):
            PARTS._target_check({"url": "ftp://192.0.2.5/x"})


if __name__ == "__main__":
    unittest.main()
