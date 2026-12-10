"""Only the requested full stack and its real in-place workload rehearsal may be promoted."""
import copy
import json
import pathlib
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/integration"))
import validation_combination as runner
import tested_combinations as ci

RUN = "https://github.com/homestead-lab/homestead/actions/runs/42"
REVISION = "a" * 40
FIXTURE = ROOT / "tests/integration/combination-proof.json"


def receipt(trial, phase):
    source, target = trial["source"], trial["target"]
    guests = {}
    for prefix, reboot in ci.RESTARTS.items():
        original = {mode: {"verified": True} for mode in ("rwo", "rwx")}
        rows = [{"check": reboot, "passed": True, "volumes": original, "before_restart": original}]
        if prefix == "smoke":
            rows.extend({"check": name, "passed": True} for name in ci.SMOKE | {"network-kube-vip", "network-multus", "network-macvtap"})
        row = guests[prefix] = {"before": source if phase == "upgrade" else target, "after": target, "after_restart": target, "checks": rows}
        if phase == "upgrade":
            part = ci.transition(source, target)
            row.update(before_upgrade=original, after_upgrade=original, after_upgrade_restart=original, operation={
                "id": "op-" + prefix, "status": "succeeded", "component": part,
                "from": source["parts"][part], "to": target["parts"][part]})
    return copy.deepcopy({"trial": trial, "phase": phase, "build": "release", "run": RUN, "revision": REVISION, "guests": guests})


def promote(document, target):
    trial = ci.plan(document, target)
    phases = ["fresh", "upgrade"] if trial["source"] else ["fresh"]
    return ci.record(document, trial, [receipt(trial, phase) for phase in phases], RUN, REVISION)


class TestedCombinationTests(unittest.TestCase):
    def setUp(self):
        self.pair = ci.proof_trial(FIXTURE)
        self.source, self.target = self.pair["source"], self.pair["target"]
        self.document = promote({}, self.source)

    def test_seed_is_explicit_and_storage_and_network_proof_required(self):
        self.assertIsNone(ci.discover({}, fetch=Mock(side_effect=AssertionError)))
        self.assertEqual([], self.document["combinations"][0]["upgrades_from"])
        self.assertNotIn("supersedes", self.document["combinations"][0])
        trial = ci.plan({}, self.source)
        for mutate in [
            lambda r: r.update(build="checkout"), lambda r: r.update(revision="b" * 40),
            lambda r: r.update(run=RUN + "0"),
            lambda r: r["guests"].pop("pressure"),
            lambda r: r["guests"]["pressure"]["checks"][0]["volumes"].pop("rwx"),
            lambda r: r["guests"]["smoke"]["checks"][0].pop("before_restart"),
            lambda r: r["guests"]["smoke"].update(checks=[c for c in r["guests"]["smoke"]["checks"] if c["check"] != "network-macvtap"]),
            lambda r: r["guests"]["pressure"].update(after_restart={}),
            lambda r: r["guests"]["smoke"].update(error="install failed"),
        ]:
            row = receipt(trial, "fresh")
            mutate(row)
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                ci.record({}, trial, [row], RUN, REVISION)

    def test_exact_upgrade_from_last_recommendation_has_separate_fresh_install(self):
        trial = ci.plan(self.document, self.target)
        self.assertEqual(self.pair, trial)
        fresh = receipt(trial, "fresh")
        with self.assertRaisesRegex(ValueError, "phase"):
            ci.record(self.document, trial, [fresh], RUN, REVISION)
        for mutate in [
            lambda g: g["smoke"]["operation"].update(status="failed"),
            lambda g: g["pressure"]["operation"].update(to="v9.9.9"),
            lambda g: g["pressure"].pop("before_upgrade"),
            lambda g: g["smoke"].pop("after_upgrade"),
            lambda g: g["pressure"].pop("after_upgrade_restart"),
            lambda g: g["smoke"].update(before=self.target),
        ]:
            upgrade = receipt(trial, "upgrade")
            mutate(upgrade["guests"])
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                ci.record(self.document, trial, [fresh, upgrade], RUN, REVISION)
        successor = promote(self.document, self.target)["combinations"][-1]
        self.assertEqual([{"id": ci.combinations.identity(self.source), "run": RUN}], successor["upgrades_from"])
        self.assertEqual(ci.combinations.identity(self.source), successor["supersedes"])
        self.assertEqual(1, len(self.document["combinations"]))

    def test_competing_promotion_and_withdrawal(self):
        competitor = copy.deepcopy(self.source)
        competitor["parts"]["kube-vip"] = "0.11.2"
        newer = promote(self.document, competitor)
        with self.assertRaises(ValueError):
            ci.record(newer, self.pair, [receipt(self.pair, p) for p in ("fresh", "upgrade")], RUN, REVISION)
        newer["combinations"][-1]["withdrawn"] = True
        restored = promote(newer, self.target)["combinations"][-1]
        self.assertEqual(ci.combinations.identity(competitor), restored["supersedes"])
        self.assertEqual(ci.combinations.identity(self.source), restored["upgrades_from"][0]["id"])
        with self.assertRaisesRegex(ValueError, "already"):
            ci.plan(newer, competitor)

    def test_refuse_unsupported_hosts_partial_profiles_and_known_bad_targets(self):
        for key, value in (("kernel", "7.0.0-45-generic"), ("arch", "arm64")):
            changed = copy.deepcopy(self.target)
            changed["host"][key] = value
            with self.assertRaises(ValueError):
                ci.transition(self.source, changed)
        for mutation in (lambda s: s["parts"].pop("macvtap"), lambda s: s.update(topology="multi-node")):
            row = copy.deepcopy(self.source)
            mutation(row)
            with self.assertRaises(ValueError):
                ci.plan({}, row)
        with self.assertRaisesRegex(ValueError, "known-bad"):
            ci.plan({"platform_addons": {"kube-vip": [{"version": "v0.11.1", "status": "bad"}]}}, self.target)
        with self.assertRaises(ValueError):
            ci.transition(self.target, self.source)

    def test_daily_rotates_one_real_candidate_per_baseline_without_mixing_parts(self):
        versions = {"kube-vip": ["0.11.2"], "cdi": ["v1.67.0"], "macvtap": ["v0.14.0"]}
        self.document["platform_addons"] = {"macvtap": [{"version": "v0.14.0", "status": "bad"}]}
        with patch.object(ci.candidates, "releases", side_effect=lambda key, *_: versions.get(key, [])):
            trials = [ci.discover(self.document, day=d) for d in range(2)]
        self.assertEqual({"kube-vip", "cdi"}, {ci.transition(t["source"], t["target"]) for t in trials})
        self.assertTrue(all(t["source"] == self.source for t in trials))

    def test_all_requested_parts_are_pinned_and_registered(self):
        options = runner.pins(self.source).split()
        self.assertIn("HS_DIST=k3s", options)
        self.assertIn("HS_MACVTAP_VERSION=v0.13.2", options)
        for key, value in self.source["parts"].items():
            arg = {"k3s": "HS_K8S_VERSION", "macvtap": "HS_MACVTAP_VERSION"}.get(key, runner.platform.PARTS.REGISTRY[key].pin)
            self.assertIn(f"{arg}={value}", options)
        distro = copy.deepcopy(self.source)
        del distro["parts"]["k3s"]
        distro["parts"]["rke2"] = "v1.37.1+rke2r1"
        self.assertIn("HS_DIST=rke2", runner.pins(distro))
        self.assertIn("HS_K8S_VERSION=v1.37.1+rke2r1", runner.pins(distro))

    def test_real_upgrade_api_must_offer_requested_version_and_complete(self):
        guest = Mock()
        guest.wait.side_effect = lambda label, fn, timeout: self.assertTrue(fn())
        installed, target = self.source["parts"]["cdi"], self.target["parts"]["cdi"]
        replies = [{}, {}, {"components": [{"id": "cdi", "installed": installed, "next": target}]},
                   {"operation": {"id": "123"}}, [{"id": "123", "status": "succeeded"}]]
        with patch.object(runner, "api", side_effect=replies) as api:
            row = runner.apply_upgrade(guest, self.source, self.target)
        self.assertEqual("123", row["id"])
        self.assertEqual({"platform": "custom", "host": "validated"}, api.call_args_list[1].args[2])
        self.assertEqual(("/api/cluster/components/upgrade", {"component": "cdi", "to": target}), api.call_args_list[3].args[1:])
        for unavailable in ({"id": "cdi", "installed": installed, "next": "v2.0.0"},
                            {"id": "cdi", "installed": target, "next": target}):
            with patch.object(runner, "api", side_effect=[{}, {}, {"components": [unavailable]}]) as api, self.assertRaises(ValueError):
                runner.apply_upgrade(guest, self.source, self.target)
            self.assertEqual(3, api.call_count)
        replies[-1] = [{"id": "123", "status": "failed"}]
        with patch.object(runner, "api", side_effect=replies), self.assertRaisesRegex(ValueError, "failed"):
            runner.apply_upgrade(guest, self.source, self.target)

    def test_release_guest_requires_the_official_image_before_collecting_proof(self):
        guest = Mock()
        guest.kubectl.return_value = "local/homestead:" + self.target["homestead"]
        with patch.object(runner.vm, "install"), self.assertRaisesRegex(ValueError, "requested Homestead image"):
            runner.run_guest(guest, self.pair, "fresh", "smoke", {}, "candidate-kernel")
        guest.wait.assert_not_called()

    def test_verify_runtime_identity_and_real_release_installer(self):
        svc = Mock(rke2=False)
        svc.ssh.side_effect = ["ubuntu\n26.04\n", "amd64\n", "7.0.0-44-generic\n", "0\n"]
        svc.kubectl.side_effect = [json.dumps({"items": [{"status": {"conditions": [{"type": "Ready", "status": "True"}]}}]}), " ".join([self.target["homestead"]] * 2)]
        with patch.object(runner.platform, "inventory", return_value=self.target["parts"]):
            self.assertEqual(self.target, runner.observed(svc, self.target))
        svc.ssh.side_effect = ["ubuntu\n26.04\n", "amd64", "7.0.0-44-generic", "0"]
        svc.kubectl.side_effect = [json.dumps({"items": [{"status": {"conditions": [{"type": "Ready", "status": "True"}]}}]}),
                                   self.target["homestead"] + " dev"]
        with self.assertRaisesRegex(ValueError, "release differ"):
            runner.observed(svc, self.target)
        guest = Mock()
        runner.vm.install(guest, "", installer_ref="v" + self.source["homestead"])
        self.assertIn("/v" + self.source["homestead"] + "/scripts/install.sh", guest.ssh.call_args_list[0].args[0])
        self.assertIn("HS_VERSION_POLICY=custom", guest.ssh.call_args_list[1].args[0])
        with self.assertRaises(ValueError):
            runner.vm.install(guest, "", installer_ref="main")


if __name__ == "__main__":
    unittest.main()
