import copy
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "server"))
import homestead_combination_paths as paths
import homestead_combinations as C
from homestead_components import _move_path, next_step


class PathTests(unittest.TestCase):
    def setUp(self):
        self.live = {"homestead": "2.9.1-dev.24", "topology": "single-node", "kernel_package_version": "7.0.0-44.44",
                     "host": {"os": "ubuntu", "release": "26.04", "kernel": "7.0.0-44-generic", "arch": "amd64",
                              "sysctls": {"kernel.apparmor_restrict_unprivileged_unconfined": "0", "kernel.example": "1"}},
                     "parts": {"k3s": "v1.36.1+k3s1", "cdi": "v1.66.0", "longhorn": "v1.12.0"}}
        self.versions = {"k3s": ["v1.37.1+k3s1"], "cdi": ["v1.66.1", "v1.67.0"], "longhorn": ["v1.12.1", "v1.13.0"]}

    def record(self, changes=None, **overrides):
        spec = copy.deepcopy(self.live) | overrides
        spec["parts"] = {**spec["parts"], **(changes or {})}
        return {**spec, "id": C.identity(spec), "install_run": "https://github.com/homestead-lab/homestead/actions/runs/1234",
                "tested": "2026-12-11", "upgrades_from": []}

    def plan(self, rows, target=None, known_bad=None):
        doc = {"static_combinations": rows, "platform": known_bad or {}}
        return paths.plan(doc, self.live, self.versions, next_step, target and target["id"])

    def test_conditional_result_cannot_be_crossed_as_an_untested_step(self):
        self.live["topology"] = C.HA
        self.versions["cdi"].append("v1.68.0")
        middle = self.record({"cdi":"v1.67.0"})
        dest = self.record({"cdi":"v1.68.0"})
        self.assertEqual("needs-tests", self.plan([dest])["status"])
        for key in ("tested", "upgrades_from"):
            middle.pop(key)
        middle.update(id=C.conditional_id(middle), blocked_volumes=["rwx"], recovery_seconds=129)
        doc = {C.STATIC:[dest], C.CONDITIONAL:[middle]}
        self.assertEqual("unavailable", paths.plan(doc, self.live, self.versions, next_step)["status"])
        self.live["topology"] = "single-node"
        doc[C.STATIC] = [self.record({"cdi":"v1.68.0"})]
        self.assertEqual("unavailable", paths.plan(doc, self.live, self.versions, next_step)["status"])
        # An independently passing same-layout result can authorize this step.
        doc[C.STATIC].append(self.record({"cdi":"v1.67.0"}))
        self.assertEqual("tested-steps", paths.plan(doc, self.live, self.versions, next_step, doc[C.STATIC][0]["id"])["status"])

    def test_direct_from_an_unpublished_source_matches_existing_admission(self):
        dest = self.record({"cdi": "v1.67.0"})
        result = self.plan([dest])
        self.assertEqual(("direct", dest["id"]), (result["status"], result["target_id"]))
        step, = result["steps"]
        self.assertEqual(("cdi", "v1.66.0", "v1.67.0", dest["id"]), (step["part"], step["from"], step["to"], step["combination"]))
        self.assertEqual(dest, C.transition({"static_combinations": [dest]}, self.live, step["part"], step["to"]))
        self.assertEqual("v1.66.0", self.live["parts"]["cdi"])

    def test_each_step_is_admitted_and_preserves_actual_host_settings(self):
        middle = self.record({"cdi": "v1.67.0"})
        target = self.record({"cdi": "v1.67.0", "longhorn": "v1.13.0"})
        for signed in (middle, target):
            del signed["host"]["sysctls"]["kernel.example"]  # Only the tested subset is required.
            signed["id"] = C.identity(signed)
        result = self.plan([middle, target], target)
        self.assertEqual("tested-steps", result["status"])
        current = self.live
        for step in result["steps"]:
            row = C.transition({"static_combinations": [middle, target]}, current, step["part"], step["to"])
            self.assertEqual(row["id"], step["combination"])
            self.assertEqual(self.live["host"], step["spec"]["host"])
            current = step["spec"]
        self.assertEqual(["cdi", "longhorn"], [s["part"] for s in result["steps"]])
        self.assertEqual("current", self.plan([self.record()])["status"])

    def test_an_already_tested_installation_can_find_a_newer_set_through_an_untested_step(self):
        current = self.record()
        target = self.record({"cdi": "v1.67.0", "k3s": "v1.37.1+k3s1"})
        result = self.plan([current, target])
        self.assertEqual(("needs-tests", target["id"]), (result["status"], result["target_id"]))
        self.assertEqual("current", self.plan([current, target], current)["status"])

    def test_other_release_uses_the_same_set_but_still_needs_the_kernel_build(self):
        other = self.record(homestead="2.9.1-dev.25")
        self.assertEqual("current", self.plan([other])["status"])
        target = self.record({"cdi": "v1.67.0"}, homestead="2.9.0")
        result = self.plan([target])
        self.assertEqual(target["id"], result["target_id"])
        self.assertEqual(self.live["homestead"], result["steps"][0]["spec"]["homestead"])
        legacy = self.record()
        del legacy["kernel_package_version"]
        self.assertIn(self.live["kernel_package_version"], self.plan([legacy])["reason"])

    def test_missing_ci_steps_do_not_become_actions(self):
        dest = self.record({"cdi": "v1.67.0", "longhorn": "v1.13.0"})
        result = self.plan([dest])
        self.assertEqual("needs-tests", result["status"])
        first, second = result["steps"]
        self.assertIsNone(first["combination"])
        self.assertEqual(dest["id"], second["combination"])
        self.assertIsNone(C.transition({"static_combinations": [dest]}, self.live, first["part"], first["to"]))
        self.assertEqual(first["to"], first["spec"]["parts"][first["part"]])
        self.assertEqual(result, self.plan([dest]))

    def test_actual_offered_version_wins_even_when_the_user_selects_a_different_destination(self):
        patch1 = self.record({"cdi": "v1.66.1"})
        patch2 = self.record({"cdi": "v1.66.2"})
        next_minor = self.record({"cdi": "v1.67.0"})
        self.versions["cdi"].append("v1.66.2")
        rows = [patch1, patch2, next_minor]
        self.assertEqual("unavailable", self.plan(rows, patch1)["status"])
        self.assertEqual([patch2["id"], next_minor["id"]],
                         [s["combination"] for s in self.plan(rows, next_minor)["steps"]])

    def test_withdrawn_or_known_bad_missing_intermediates_are_never_proposed_to_ci(self):
        bad = self.record({"cdi": "v1.66.1"})
        dest = self.record({"cdi": "v1.67.0", "longhorn": "v1.13.0"})
        withdrawn = self.record({"cdi": "v1.67.0"}, withdrawn=True)
        self.versions["cdi"] = ["v1.66.1", "v1.67.0"]
        self.versions["longhorn"] = ["v1.13.0"]
        badlist = {"cdi": [{"status": "bad", "version": bad["parts"]["cdi"]}]}
        result = self.plan([withdrawn, bad, dest], dest, badlist)
        self.assertEqual("needs-tests", result["status"])
        self.assertEqual(["longhorn", "cdi"], [s["part"] for s in result["steps"]])
        withdrawn_longhorn = self.record({"longhorn": "v1.13.0"}, withdrawn=True)
        self.assertEqual("unavailable", self.plan([withdrawn, withdrawn_longhorn, bad, dest], dest, badlist)["status"])

    def test_changed_host_membership_and_frozen_parts_are_unreachable(self):
        dest = self.record({"cdi": "v1.67.0"})
        for change in ({"host": {**dest["host"], "kernel": "7.0.0-45-generic"}}, {"host": {**dest["host"], "sysctls": {"kernel.example": "0"}}},
                       {"kernel_package_version": "7.0.0-44.45"},
                       {"topology": "three-server-ha"}, {"parts": {**dest["parts"], "multus": "v4.3.118"}}):
            with self.subTest(change=change):
                self.assertEqual("unavailable", self.plan([dest | change])["status"])
        self.versions["cdi"] = [self.live["parts"]["cdi"]]
        self.assertEqual("unavailable", self.plan([dest])["status"])
        self.live["kernel_package_version"] = ""
        self.assertEqual("unavailable", self.plan([dest])["status"])
        self.assertIn("kernel package", self.plan([dest])["reason"])

    def test_host_holds_distinguish_a_known_problem_from_an_unsupported_layout(self):
        with patch.object(C, "available_host", return_value=False):
            self.assertIn("problem with the running kernel", self.plan([])["reason"])
        self.live["topology"] = "multi-node"
        self.assertIn("three-server", self.plan([])["reason"])

    def test_no_downgrade_major_jump_or_missing_dependency(self):
        for version in ("v0.65.0", "v2.0.0", "v1.69.0"):
            self.versions["cdi"] = [version]
            self.assertEqual("unavailable", self.plan([self.record({"cdi": version})])["status"])
        self.live["parts"]["macvtap"] = "v0.13.2"
        self.assertIn("KubeVirt", self.plan([self.record({"k3s": "v1.37.1+k3s1"})])["reason"])
        self.live["parts"]["kubevirt"] = "v1.10.0"
        self.assertEqual("unavailable", self.plan([self.record({"k3s": "v1.37.1+k3s1"})])["status"])

    def test_storage_review_does_not_hide_an_alternative_platform_move(self):
        storage = self.record({"cdi": "v1.67.0", "longhorn": "v1.13.0"})
        managed = self.record({"cdi": "v1.67.0", "k3s": "v1.37.1+k3s1"})
        doc = {"static_combinations": [storage, managed]}
        direct = _move_path(doc, self.live, self.versions, storage["id"])
        self.assertEqual("separate-review", direct["status"])
        self.assertIn("Longhorn", direct["reason"])
        self.assertEqual(managed["id"], _move_path(doc, self.live, self.versions)["target_id"])

    def test_exhaustion_is_distinct_from_a_missing_test(self):
        dest = self.record({"cdi": "v1.67.0", "longhorn": "v1.13.0"})
        with patch.object(paths, "MAX_STATES", 1):
            result = self.plan([dest])
        self.assertEqual("unavailable", result["status"])
        self.assertIn("limit", result["reason"])
        self.assertFalse(result["steps"])

    def test_old_chart_history_does_not_consume_the_candidate_search_budget(self):
        self.versions["longhorn"] += [f"v1.11.{patch}" for patch in range(700)]
        result = self.plan([self.record({"longhorn": "v1.13.0"})])
        self.assertEqual("direct", result["status"])
