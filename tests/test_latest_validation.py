"""The daily shortcut can save CI time but cannot approve a catalogue update."""
import copy
import json
import unittest
from unittest.mock import Mock, patch

from test_tested_combinations import FIXTURE, ci, runner
import latest_validation as daily

REPO = "homestead-lab/homestead"


def plans():
    fixture = json.loads(FIXTURE.read_text())
    packages = {"linux-image-7.0.0-44-generic": "7.0.0-44.44", "linux-image-7.0.0-48-generic": "7.0.0-48.48",
                "apparmor": "4.1.2-2", "linux-firmware": "20261120.1"}
    versions = {k: [v] for k, v in fixture["parts"].items()}
    with patch.object(ci.candidates, "host_packages", return_value=packages), \
            patch.object(ci, "homestead_releases", return_value=["2.9.0"]), \
            patch.object(ci, "available_versions", return_value=versions):
        return daily.plan({}, Mock(), "")


class Daily(unittest.TestCase):
    def test_latest_and_rolling_have_the_same_complete_target(self):
        plan = plans()
        roll, fresh = plan["upgrade"], plan["fresh"]
        self.assertEqual(fresh["target"], roll["target"])
        self.assertEqual(fresh["target"]["topology"], ci.combinations.HA)
        self.assertEqual(fresh["target"]["host"]["sysctls"], {ci.APPARMOR: "0"})
        self.assertEqual(roll["kernel"], {"from_version": "7.0.0-44.44", "to_version": "7.0.0-48.48"})
        self.assertEqual(roll["kernel"]["to_version"], fresh["kernel_package_version"])
        self.assertEqual(ci.trial_phases(fresh), ("fresh",))
        self.assertEqual(set(plan["packages"]), set(ci.candidates.HOST_PACKAGES))
        plan["fresh"]["kernel_package_version"] = "7.0.0-48.48.1"
        with self.assertRaisesRegex(ValueError, "same final set"):
            daily.fingerprint(plan)

    def test_every_pin_matters_but_app_release_does_not(self):
        plan = plans()
        key = daily.fingerprint(plan)
        changed = copy.deepcopy(plan)
        for side in ("source", "target"):
            changed["upgrade"][side]["homestead"] = "2.9.1"
        self.assertEqual(key, daily.fingerprint(changed))
        roll = plan["upgrade"]
        for fields in (roll["kernel"], roll["target"]["parts"], roll["target"]["host"]["sysctls"],
                       plan["packages"]):
            for name in fields:
                updated = {"kernel_package_version": "changed"} if name == "to_version" else {}
                with self.subTest(name=name), patch.dict(fields, {name: "changed"}), patch.dict(plan["fresh"], updated):
                    self.assertNotEqual(key, daily.fingerprint(plan))

    def test_host_packages_must_be_installed_at_exact_versions_on_all_three(self):
        packages = plans()["packages"]
        hosts = [Mock(address=str(i)) for i in range(3)]
        for guest in hosts:
            guest.ssh.return_value = "installed apparmor=4.1.2-2\ninstalled linux-firmware=20261120.1\n"
        self.assertEqual(len(runner.observe_packages(hosts, packages)), 3)
        with self.assertRaises(ValueError):
            runner.observe_packages(hosts[:2], packages)
        for output in ("", "installed apparmor=4.1.2-2", "installed apparmor=4.1.2-2\ninstalled linux-firmware=1"):
            hosts[2].ssh.return_value = output
            with self.assertRaises(ValueError):
                runner.observe_packages(hosts, packages)
        with self.assertRaises(ValueError):
            runner.daily_packages({"other": "2"})

    def history(self, result="success", branch="dev", jobs=None, skip=False):
        run = dict(id=2, run_number=2, display_title=daily.DAILY, head_branch=branch, head_repository={"full_name": REPO},
                   path=".github/workflows/validated-candidates.yml", conclusion=result, run_attempt=1, html_url="proof")
        runs = [run]
        calls = {"runs/2/attempts/1/jobs": {"jobs": self.checks if jobs is None else jobs}}
        if skip:
            runs.append(dict(run, id=3, run_number=3, conclusion="success"))
            calls["runs/3/attempts/1/jobs"] = {"jobs": [dict(name="latest", steps=[
                dict(name="Reuse previous three-host checks", conclusion="success")])]}
        return daily.last_success(lambda path: {"workflow_runs": runs} if "?" in path else calls[path], REPO, "dev", 4, "key")

    checks = [dict(name=f"Three hosts / {p} / key", conclusion="success") for p in ("fresh", "upgrade")]

    def test_reuse_only_matching_actual_success(self):
        self.assertEqual(self.history(), "proof")
        self.assertEqual(self.history(skip=True), "proof")
        self.assertIsNone(self.history(branch="feature"))
        for result in (None, "cancelled", "failure", "timed_out", "skipped"):
            self.assertIsNone(self.history(result=result))
            self.assertIsNone(self.history(jobs=[self.checks[0], dict(self.checks[1], conclusion=result)]))
        self.assertIsNone(self.history(jobs=self.checks[:1]))
        self.assertIsNone(self.history(jobs=[dict(j, name=j["name"] + "other") for j in self.checks]))
