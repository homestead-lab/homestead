"""The daily shortcut can save CI time but cannot approve a catalogue update."""
import copy
import json
import unittest
from unittest.mock import Mock, patch

from test_tested_combinations import FIXTURE, REVISION, RUN, ci, runner
from test_combination_provenance import Github, KEY, provenance, signed
from test_rolling_kernel import proof
from test_conditional_combinations import outcome
import latest_validation as daily

REPO = "homestead-lab/homestead"


def baseline(guest):
    from test_qualification_controls import inject_control
    fixture = copy.deepcopy(guest)
    inject_control(dict(phase="fresh", trial={"target": {"topology": ci.combinations.HA}}, guests={"pressure": fixture}))
    control = fixture["pressure_control"]
    normal, pressured = control["relieved"], control["before"]
    normal["boots"] = pressured["boots"]
    for stage in (normal, pressured):
        for mode, volume in stage["volumes"].items():
            volume["desired"] = 3
            volume["replicas"] = [dict(volume["replicas"][0], node=name, disk="disk-" + name, uid=mode + name)
                                  for name in stage["boots"]]
    return dict(normal=normal, pressured=pressured)


def plans():
    fixture = json.loads(FIXTURE.read_text())
    packages = {"linux-image-7.0.0-44-generic": "7.0.0-44.44", "linux-image-7.0.0-48-generic": "7.0.0-48.48",
                "apparmor": "4.1.2-2", "linux-firmware": "20261120.1"}
    versions = {k: [v] for k, v in fixture["parts"].items()}
    with patch.object(ci.candidates, "host_packages", return_value=packages), \
            patch.object(ci, "homestead_releases", return_value=["2.9.0"]), \
            patch.object(ci, "available_versions", return_value=versions):
        return daily.plan({}, Mock(), "")


class Publication(unittest.TestCase):
    def setUp(self):
        self.trials = plans()
        self.pair = {p: proof(self.trials["upgrade"], p) for p in daily.PHASES}
        self.pair["fresh"]["trial"] = self.trials["fresh"]
        guest = self.pair["fresh"]["guests"]["pressure"]
        guest["pressure_baseline"] = baseline(guest)
        del self.pair["upgrade"]["guests"]["pressure"]
        for receipt in self.pair.values():
            receipt["attempt"] = 1
            for guest in receipt["guests"].values():
                guest["host_packages"] = {n["address"]: self.trials["packages"].copy() for n in guest["nodes_before"]}
                for step in guest.get("kernel_roll", []):
                    step["homestead_pod"] = "pod/homestead-test"
        self.old = signed({"generated": "2020-01-01T00:00:00Z"})
        self.new = self.propose(self.old)
        api = self.api = Github(self.trials["fresh"], self.new["generated"][:10])
        api.run.update(path=provenance.DAILY_WORKFLOW, display_title=daily.DAILY)
        api.workflow["path"] = provenance.DAILY_WORKFLOW
        api.artifacts.clear()
        api.add(10, "daily-plan-1", "plan.json", dict(run=RUN, revision=REVISION, attempt=1, trials=self.trials))
        for i, phase in enumerate(daily.PHASES, 11):
            api.add(i, "daily-receipt-1-" + phase, "combination-receipt.json", self.pair[phase])

    def propose(self, old):
        return daily.proposal(old, self.trials, self.pair, RUN, REVISION, 1)

    def verify(self, new):
        provenance.check_publication(self.old, new, key=KEY, rehearsals=provenance.Rehearsals(self.api.get))

    def test_daily_set_has_no_transition_and_repeats_do_not_rewrite_it(self):
        self.verify(self.new)
        self.assertFalse(self.new[ci.combinations.STATIC][0]["upgrades_from"])
        self.assertEqual(self.propose(self.new), self.new)

    def test_signer_rechecks_attempt_branch_and_both_receipts(self):
        for attr in (dict(head_branch="other"), dict(display_title="Individual version diagnostics"),
                     dict(conclusion="failure"), dict(run_attempt=2), dict(workflow_id=99)):
            with patch.dict(self.api.run, attr), self.assertRaises(ValueError):
                self.verify(self.new)
        for receipt in self.pair.values():
            for attr in (dict(attempt=2), dict(build="checkout"), dict(control="smoke")):
                with patch.dict(receipt, attr), self.assertRaises(ValueError):
                    self.verify(self.new)
            with patch.dict(receipt["guests"]["smoke"], host_packages={}), self.assertRaises(ValueError):
                self.verify(self.new)
        self.pair["upgrade"]["guests"]["smoke"]["kernel_roll"][1].pop("homestead_pod")
        with self.assertRaises(ValueError):
            self.verify(self.new)

    def test_signer_requires_the_same_healthy_copies_at_both_floors(self):
        pressure = self.pair["fresh"]["guests"]["pressure"]
        with patch.dict(pressure, pressure_baseline={}), self.assertRaises(ValueError):
            self.verify(self.new)
        for stage in ("normal", "pressured"):
            observed = pressure["pressure_baseline"][stage]
            for mode in ("rwo", "rwx"):
                copy = observed["volumes"][mode]["replicas"][-1]
                for changed in (dict(mode="WO"), dict(failed_at="before"), dict(active=False),
                                dict(uid="replacement"), dict(healthy_at="later"), dict(state="stopped")):
                    with self.subTest(stage=stage, mode=mode, changed=changed), patch.dict(copy, changed), self.assertRaises(ValueError):
                        self.verify(self.new)

    def test_waits_for_all_copies_and_rechecks_after_pressure_before_cutting_power(self):
        import validation_ha
        guest = Mock()
        pressure = self.pair["fresh"]["guests"]["pressure"]["pressure_baseline"]
        stale = copy.deepcopy(pressure["normal"])
        stale["volumes"]["rwx"]["replicas"][1]["failed_at"] = "before"
        def wait(_, probe, seconds):
            self.assertEqual(seconds, 600)
            self.assertIn("rwx", probe())
            self.assertIs(probe(), True)
        guest.wait.side_effect = wait
        for changed in (True, False):
            final = copy.deepcopy(pressure["pressured"])
            if changed:
                final["volumes"]["rwx"]["replicas"][0]["mode"] = "WO"
            fixture = dict(pressure_baseline={}, boots=pressure["normal"]["boots"])
            with patch.object(runner.checks, "seed"), patch.object(runner.checks, "read_holders"), \
                    patch.object(runner.checks, "pressure", return_value="25"), \
                    patch.object(runner.checks, "pressure_snapshot", side_effect=[stale, pressure["normal"], final]), \
                    patch.object(validation_ha, "reboot", side_effect=RuntimeError("power cut")) as restart:
                with self.assertRaisesRegex(ValueError if changed else RuntimeError, "rwx" if changed else "power cut"):
                    runner.vm.restart(guest, "original", "pressure", {}, {}, fixture, members=[guest]*3)
                self.assertEqual(restart.called, not changed)

    def test_recovery_cannot_certify_a_pass_or_a_same_run_warning(self):
        pressure = self.pair["fresh"]["guests"]["pressure"]
        pressure["checks"] = outcome()["guests"]["pressure"]["checks"]
        with self.assertRaises(ValueError):
            self.verify(self.new)
        recovered = self.propose(self.old)
        self.verify(recovered)
        self.assertFalse(ci.combinations.rows(recovered))
        row, = ci.combinations.check_conditional(recovered)
        with self.assertRaises(ValueError):
            provenance.Rehearsals(self.api.get).load(RUN, warning=(row, recovered["generated"][:10]))
        pressure["checks"].pop()
        with self.assertRaises(ValueError):
            self.propose(self.old)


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
