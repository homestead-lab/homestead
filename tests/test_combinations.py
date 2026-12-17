"""Catalogue proofs used by the installer and the live update API."""
import copy
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "server"))
import homestead_combinations as C
import homestead_validated as V

SWITCH = "kernel.apparmor_restrict_unprivileged_unconfined"
RUN = "https://github.com/homestead-lab/homestead/actions/runs/1234"


def entry(parts=None, host=None, parents=(), topology="single-node"):
    row = {"parts": parts or {"k3s": "v1.37.1+k3s1", "cdi": "v1.66.1"},
           "host": host or {"os": "ubuntu", "release": "26.04", "kernel": "7.0.0-44-generic",
                             "arch": "amd64", "sysctls": {SWITCH: "0"}},
           "homestead": "2.9.1-dev.22", "topology": topology, "tested": "2026-12-10",
           "install_run": RUN, "upgrades_from": [{"id": r["id"], "run": RUN} for r in parents]}
    row["id"] = C.identity(row)
    if parents:
        row["supersedes"] = parents[0]["id"]
        if "kernel_package_version" in parents[0]:
            row["kernel_package_version"] = parents[0]["kernel_package_version"]
    return row


class CombinationTests(unittest.TestCase):
    def setUp(self):
        self.a = entry() | {"kernel_package_version": "7.0.0-44.44"}
        self.b = entry({**self.a["parts"], "cdi": "v1.67.0"}, parents=[self.a]) | {"kernel_package_version": "7.0.0-44.44"}
        self.doc = {"combinations": [self.a, self.b]}

    def latest(self, row, **different):
        spec = {**row, **different}
        return C.latest_install(self.doc, spec["parts"], spec["host"], spec["topology"], spec["homestead"])

    def test_installer_selects_last_promoted_complete_profile(self):
        C.check(self.doc, signing=True)
        self.assertEqual(self.b, self.latest(self.a))
        self.assertIsNone(self.latest(self.a, parts=["k3s"]))
        self.assertIsNone(self.latest(self.a, topology="multi-node"))
        self.assertIsNone(self.latest(self.a, homestead="2.9.1"))
        for change in ({"kernel": "different"}, {"sysctls": {}}, {"sysctls": {SWITCH: "1"}}, {"arch": "arm64"}):
            self.assertIsNone(self.latest(self.a, host={**self.a["host"], **change}))
        extra = {**self.a["host"], "sysctls": {SWITCH: "0", "an.unrelated.setting": "1"}}
        self.assertEqual(self.b, self.latest(self.a, host=extra))

    def test_exact_ha_section_is_invisible_to_legacy_readers_and_cannot_match_worker_layouts(self):
        ha = entry(topology=C.HA)
        legacy = entry(topology="multi-node")
        doc = {"combinations": [self.a, legacy], "ha_combinations": [ha]}
        C.check(doc, signing=True)
        self.assertEqual(ha, C.latest_install(doc, ha["parts"], ha["host"], C.layout(3, 3), ha["homestead"]))
        for topology in ("multi-node", C.layout(2, 1), C.layout(3, 1), C.layout(4, 3)):
            self.assertIsNone(C.latest_install(doc, ha["parts"], ha["host"], topology, ha["homestead"]))
        with self.assertRaises(ValueError):
            C.check({"combinations": [ha]}, signing=True)

    def test_late_rehearsal_of_an_older_release_preserves_newer_channel_choice(self):
        newest = {**self.a, "homestead": "2.9.1-dev.25"}
        newest["id"] = C.identity(newest)
        doc = {"combinations": [newest, self.a]}
        C.check(doc, signing=True)
        self.assertEqual(newest, C.latest_install(doc, newest["parts"], newest["host"], "single-node", None, channel="dev"))
        self.assertEqual(self.a, C.latest_install(doc, newest["parts"], newest["host"], "single-node", self.a["homestead"]))

    def test_full_target_accepts_an_unlisted_source_and_optional_edge_is_distinct(self):
        self.assertEqual(self.b, C.transition(self.doc, self.a, "cdi", "v1.67.0"))
        target = dict(self.b, upgrades_from=[])
        target.pop("supersedes")
        independent = C.check({C.STATIC: [target]}, signing=True)
        self.assertEqual(target, C.transition(independent, self.a, "cdi", "v1.67.0"))
        proof = C.platform_proof(independent, self.a, target)
        self.assertEqual({"source_id": C.observed_identity(self.a), "combination": target["id"],
                          "tested": target["tested"], "install_run": RUN}, proof)
        self.assertNotEqual(self.a["id"], proof["source_id"])
        self.assertIsNone(C.transition(self.doc, {**self.a, "parts": {**self.a["parts"], "multus": "v4.3.118"}},
                                       "cdi", "v1.67.0"))
        self.assertIsNone(C.transition(self.doc, self.b, "cdi", "v1.66.1"))

    def test_static_target_requires_exact_observed_kernel_and_signed_full_host(self):
        for release in ("2.9.1", "2.9.2-dev.4"):
            current = self.a | {"homestead": release}
            self.assertEqual(self.a, C.installed_record(self.doc, current))
            self.assertEqual(self.b, C.transition(self.doc, current, "cdi", "v1.67.0"))
            legacy = dict(self.a)
            del legacy["kernel_package_version"]
            self.assertFalse(C.matches_installed(self.doc, legacy, current))
        for change in ({"kernel_package_version": ""}, {"kernel_package_version": "7.0.0-44.45"},
                       {"homestead": ""}, {"topology": C.HA}, {"host": self.a["host"] | {"sysctls": {}}}):
            with self.subTest(change=change):
                self.assertIsNone(C.transition(self.doc, self.a | change, "cdi", "v1.67.0"))
        target = dict(self.b)
        del target["kernel_package_version"]
        self.assertIsNone(C.transition({"combinations": [target]}, self.a, "cdi", "v1.67.0"))
        with self.assertRaisesRegex(ValueError, "kernel revision"):
            C.check({C.STATIC: [target]}, signing=True)
        self.assertFalse(C.supported_step("v1.31.2+k3s1", "v1.33.1+k3s1"))

    def test_activity_on_a_withdrawn_or_bad_source_never_becomes_the_targets_static_evidence(self):
        for changed in ("withdrawn", "known-bad"):
            doc = copy.deepcopy(self.doc)
            if changed == "withdrawn":
                doc["combinations"][0]["withdrawn"] = True
            else:
                doc["platform"] = {"cdi": [{"status": "bad", "version": self.a["parts"]["cdi"]}]}
            target = C.transition(doc, self.a, "cdi", self.b["parts"]["cdi"])
            with self.subTest(changed=changed):
                self.assertEqual(self.b, target)
                self.assertNotIn("run", C.platform_proof(doc, self.a, target))

    def test_independent_platform_edges_may_reference_a_later_row_without_changing_legacy_history(self):
        target = dict(self.b)
        target.pop("supersedes")
        document = C.check({C.STATIC: [target, self.a]}, signing=True)
        proof = C.platform_proof(document, self.a, target)
        self.assertEqual((self.a["id"], RUN), (proof["upgrade_source"], proof["run"]))
        self.assertNotEqual(proof["source_id"], proof["upgrade_source"])
        with self.assertRaisesRegex(ValueError, "upgrade source"):
            C.check({"combinations": [self.b], C.STATIC: [self.a]}, signing=True)

    def test_independent_sets_keep_newest_whole_platform_even_when_older_set_is_rehearsed_later(self):
        def static(k3s, cdi):
            return entry({"k3s": k3s, "cdi": cdi}) | {"kernel_package_version": self.a["kernel_package_version"]}
        current = static("v1.37.2+k3s1", "v1.67.0")
        older = static("v1.37.1+k3s1", "v1.66.1")
        alternative = static("v1.37.1+k3s1", "v1.68.0")
        self.doc = C.check({C.STATIC: [current, older]}, signing=True)
        self.assertEqual(current, self.latest(self.a))
        self.doc[C.STATIC].append(alternative)
        self.assertEqual(alternative, self.latest(self.a))
        self.doc[C.STATIC].append(static("v1.37.0+k3s1", "v1.67.0"))
        self.assertEqual(alternative, self.latest(self.a))

    def test_parallel_promotions_need_retest_after_first_one_merges(self):
        sibling = entry({**self.a["parts"], "k3s": "v1.37.3+k3s1"}, parents=[self.a])
        with self.assertRaisesRegex(ValueError, "new recommendation"):
            C.check({"combinations": [self.a, self.b, sibling]}, signing=True)
        joined = entry({**self.b["parts"], "k3s": "v1.37.3+k3s1"}, parents=[self.b])
        C.check({"combinations": [self.a, self.b, joined]}, signing=True)
        joined["upgrades_from"].append({"id": self.a["id"], "run": RUN})
        with self.assertRaisesRegex(ValueError, "one changed"):
            C.check({"combinations": [self.a, self.b, joined]}, signing=True)

    def test_invalid_proof_or_ambiguous_identity_cannot_be_signed(self):
        for change in ({"tested": "2026-02-30"}, {"install_run": "https://example.invalid/1"},
                       {"id": "wrong"}, {"upgrades_from": [{"id": "unknown", "run": RUN}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                C.check({"combinations": [self.a, {**self.b, **change}]}, signing=True)
        self.a["host"]["sysctls"].clear()
        with self.assertRaisesRegex(ValueError, "AppArmor"):
            C.check({"combinations": [self.a]}, signing=True)

    def test_withdrawn_or_newly_bad_destination_is_not_recommended(self):
        self.b["withdrawn"] = True
        self.assertEqual(self.a, self.latest(self.a))
        self.assertIsNone(C.transition(self.doc, self.a, "cdi", "v1.67.0"))
        self.b["withdrawn"] = False
        self.doc["platform"] = {"cdi": [{"version": "v1.67.0", "status": "bad"}]}
        self.assertEqual(self.a, self.latest(self.a))

    def test_known_bad_kernel_needs_observed_mitigation(self):
        bad = {"status": "bad", "package": "linux-image-" + self.a["host"]["kernel"]}
        self.doc["host"] = {"ubuntu-26.04-amd64": [bad]}
        self.assertIsNone(self.latest(self.a))
        bad["workaround"] = {"sysctl": {SWITCH: "0"}}
        self.assertEqual(self.b, self.latest(self.a))

    def test_withdrawal_preserves_history_and_permits_rehearsal_from_last_good(self):
        self.b["withdrawn"] = True
        replacement = entry({**self.a["parts"], "k3s": "v1.37.3+k3s1"}, parents=[self.a]) | {"kernel_package_version": self.a["kernel_package_version"]}
        replacement["supersedes"] = C.last_promotion(self.doc, self.a)["id"]
        self.doc["combinations"].append(replacement)
        C.check(self.doc, signing=True)
        self.assertEqual(replacement, self.latest(self.a))
        self.assertEqual(replacement, C.transition(self.doc, self.a, "k3s", "v1.37.3+k3s1"))

    def test_unsigned_builtin_does_not_authorize_a_combination(self):
        signed = copy.deepcopy(self.doc)
        with patch.object(V, "current", return_value=(signed, "built-in")), patch.object(V, "verify", return_value=False):
            self.assertEqual({}, V.combination_catalog())
        with patch.object(V, "current", return_value=(signed, "downloaded")), patch.object(V, "verify", return_value=True):
            self.assertEqual(signed, V.combination_catalog())
