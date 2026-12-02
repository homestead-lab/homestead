import sys
import calendar
import time
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

import server


class AppSettingsTests(unittest.TestCase):
    def test_defaults_are_complete(self):
        settings = server.APP_SETTINGS.validate({})
        self.assertEqual({"cpu", "memory", "disk", "temperature"}, set(settings["thresholds"]))
        self.assertLess(settings["thresholds"]["memory"]["warning"],
                        settings["thresholds"]["memory"]["critical"])
        self.assertEqual("approval_required", settings["updates"]["policy"])
        self.assertEqual(2, settings["smart"]["pending_replace"])
        self.assertNotIn("pending_critical", settings["smart"])

    def test_partial_update_uses_defaults_for_other_metrics(self):
        settings = server.APP_SETTINGS.validate({
            "thresholds": {"memory": {"warning": 76, "critical": 91}},
        })
        self.assertEqual({"warning": 76, "critical": 91}, settings["thresholds"]["memory"])
        self.assertEqual(server.DEFAULT_APP_SETTINGS["thresholds"]["cpu"], settings["thresholds"]["cpu"])

    def test_warning_must_be_below_critical(self):
        with self.assertRaisesRegex(ValueError, "memory thresholds"):
            server.APP_SETTINGS.validate({
                "thresholds": {"memory": {"warning": 90, "critical": 90}},
            })

    def test_percentage_and_temperature_limits_differ(self):
        settings = server.APP_SETTINGS.validate({
            "thresholds": {"temperature": {"warning": 92, "critical": 110}},
        })
        self.assertEqual(110, settings["thresholds"]["temperature"]["critical"])
        with self.assertRaisesRegex(ValueError, "disk thresholds"):
            server.APP_SETTINGS.validate({
                "thresholds": {"disk": {"warning": 90, "critical": 110}},
            })

    def test_update_policy_validation(self):
        settings = server.APP_SETTINGS.validate({"updates": {
            "policy": "maintenance_window", "notify_available": False,
            "notify_failures": True,
            "maintenance": {"days": [0, 2, 4], "start": "23:30", "duration_minutes": 90},
        }})
        self.assertEqual([0, 2, 4], settings["updates"]["maintenance"]["days"])
        with self.assertRaisesRegex(ValueError, "update policy"):
            server.APP_SETTINGS.validate({"updates": {"policy": "automatic"}})
        with self.assertRaisesRegex(ValueError, "HH:MM"):
            server.APP_SETTINGS.validate({"updates": {
                "maintenance": {"start": "2am"}}})

    def test_release_channel_defaults_to_prod_and_only_admins_can_change_it(self):
        self.assertEqual("prod", server.APP_SETTINGS.validate({})["updates"]["channel"])
        self.assertEqual("dev", server.APP_SETTINGS.validate({"updates": {"channel": "dev"}})["updates"]["channel"])
        self.assertEqual("admin", server.needed_role("/api/image-updates/channel", "POST"))
        for channel in ("edge", "", None):
            with self.assertRaisesRegex(ValueError, "update channel"):
                server.APP_SETTINGS.validate({"updates": {"channel": channel}})

    def test_maintenance_window_handles_midnight_and_approval(self):
        settings = server.APP_SETTINGS.validate({"updates": {
            "policy": "maintenance_window",
            "maintenance": {"days": [0], "start": "23:30", "duration_minutes": 90},
        }})
        monday = calendar.timegm(time.strptime("2026-09-21T23:45:00Z", "%Y-%m-%dT%H:%M:%SZ"))
        tuesday_carry = calendar.timegm(time.strptime("2026-09-22T00:30:00Z", "%Y-%m-%dT%H:%M:%SZ"))
        tuesday_closed = calendar.timegm(time.strptime("2026-09-22T01:15:00Z", "%Y-%m-%dT%H:%M:%SZ"))
        self.assertTrue(server.SETTINGS_HELPERS.update_policy_status(settings, monday)["allows_install"])
        self.assertTrue(server.SETTINGS_HELPERS.update_policy_status(settings, tuesday_carry)["allows_install"])
        self.assertFalse(server.SETTINGS_HELPERS.update_policy_status(settings, tuesday_closed)["allows_install"])
        with self.assertRaisesRegex(PermissionError, "explicit approval"):
            server.SETTINGS_HELPERS.enforce_update_policy({}, settings, monday)
        self.assertTrue(server.SETTINGS_HELPERS.enforce_update_policy({"approved": True}, settings, monday)["allows_install"])

    def test_notify_only_is_enforced_server_side(self):
        settings = server.APP_SETTINGS.validate({"updates": {"policy": "notify_only"}})
        with self.assertRaisesRegex(PermissionError, "notify only"):
            server.SETTINGS_HELPERS.enforce_update_policy({"approved": True}, settings)

    def test_image_cleanup_is_admin_only(self):
        self.assertEqual("admin", server.needed_role("/api/images/cleanup", "POST"))

    def test_the_old_pending_setting_keeps_only_a_figure_someone_raised(self):
        """pending_critical defaulted to 1, so a stored 1 is that default and
        takes the new one; a figure someone raised is kept as pending_replace."""
        old = lambda count: server.APP_SETTINGS.validate({"smart": {"pending_critical": count}})["smart"]
        self.assertEqual(2, old(1)["pending_replace"])
        self.assertEqual(5, old(5)["pending_replace"])
        both = server.APP_SETTINGS.validate({"smart": {"pending_critical": 5, "pending_replace": 4}})["smart"]
        self.assertEqual(4, both["pending_replace"])
        self.assertNotIn("pending_critical", both)

    def test_smart_policy_and_test_authorization(self):
        settings = server.APP_SETTINGS.validate({"smart": {
            "temperature": {"warning": 60, "critical": 72},
            "reallocated_warning": 4, "pending_replace": 3,
            "uncorrectable_critical": 3, "notify_failures": False,
        }})
        self.assertEqual(72, settings["smart"]["temperature"]["critical"])
        self.assertEqual(3, settings["smart"]["pending_replace"])
        self.assertFalse(settings["smart"]["notify_failures"])
        with self.assertRaisesRegex(ValueError, "drive temperature"):
            server.APP_SETTINGS.validate({"smart": {
                "temperature": {"warning": 80, "critical": 70}}})
        self.assertEqual("viewer", server.needed_role("/api/node/smart", "GET"))
        self.assertEqual("admin", server.needed_role("/api/node/smart/test", "POST"))

    def test_volume_impact_is_viewable_but_deletion_is_admin_only(self):
        self.assertEqual("viewer", server.needed_role("/api/volumes/delete-plan", "GET"))
        self.assertEqual("admin", server.needed_role("/api/volumes/delete", "POST"))


class SiteNameTests(unittest.TestCase):
    """What to call this installation, shown where HOMELAB used to be."""

    def test_it_is_empty_until_someone_names_it(self):
        self.assertEqual("", server.APP_SETTINGS.validate({})["site_name"])

    def test_a_name_is_kept_and_trimmed(self):
        self.assertEqual("Loft rack",
                         server.APP_SETTINGS.validate({"site_name": "  Loft rack  "})["site_name"])

    def test_a_name_too_long_for_the_sidebar_is_refused(self):
        with self.assertRaisesRegex(ValueError, "40 characters"):
            server.APP_SETTINGS.validate({"site_name": "x" * 41})

    def test_it_can_be_cleared_again(self):
        self.assertEqual("", server.APP_SETTINGS.validate({"site_name": "   "})["site_name"])


class AuditFileSettingTests(unittest.TestCase):
    """Whether the audit log (#738) is also kept on the data volume: on until an admin turns it off."""

    def test_it_is_on_by_default(self):
        self.assertEqual({"file": True}, server.APP_SETTINGS.validate({})["audit"])

    def test_it_can_be_turned_off(self):
        self.assertEqual({"file": False}, server.APP_SETTINGS.validate({"audit": {"file": False}})["audit"])

    def test_it_must_be_on_or_off(self):
        for value in ("no", 0, None, [True]):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "audit log file must be on or off"):
                server.APP_SETTINGS.validate({"audit": {"file": value}})


class PlacementSettingTests(unittest.TestCase):
    def test_moving_back_after_a_host_returns_defaults_to_off_and_takes_only_its_modes(self):
        self.assertEqual("off", server.APP_SETTINGS.validate({})["placement"]["rebalance"])
        self.assertEqual("window", server.APP_SETTINGS.validate({"placement": {"rebalance": "window"}})["placement"]["rebalance"])
        with self.assertRaisesRegex(ValueError, "off, suggest or window"):
            server.APP_SETTINGS.validate({"placement": {"rebalance": "always"}})


if __name__ == "__main__":
    unittest.main()
