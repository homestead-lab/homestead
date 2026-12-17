"""A fresh install qualifies one exact set. Optional upgrade evidence has its own provenance."""
import copy
import datetime
import json
import unittest
from unittest.mock import patch

from test_combination_provenance import Github, KEY, provenance, signed
from test_tested_combinations import ci, FIXTURE, PACKAGE_REVISION, promote, receipt, REVISION, RUN, with_kernel_evidence
from test_rolling_kernel import PACKAGES, proof as rolling_receipt


class StaticRehearsals(unittest.TestCase):
    def setUp(self):
        sample = ci.proof_trial(FIXTURE)
        self.source, self.target = sample["source"], sample["target"]
        self.initial = {"generated": "2020-01-01T00:00:00Z"}

    def install(self, document, target, run=RUN):
        trial = ci.install_plan(document, target, PACKAGE_REVISION)
        fresh = dict(with_kernel_evidence(receipt(trial, "fresh")), run=run)
        return ci.record(document, trial, [fresh], run, REVISION)

    def test_two_fresh_sets_in_same_environment_need_no_transition(self):
        first = self.install(self.initial, self.source, RUN + "1")
        multi = self.target | {"parts": self.target["parts"] | {"kube-vip": "0.11.2"}}
        second = self.install(first, multi)
        a, b = second[ci.combinations.STATIC]
        self.assertEqual(first[ci.combinations.STATIC][0], a)
        self.assertEqual((RUN, [], PACKAGE_REVISION), (b["install_run"], b["upgrades_from"], b["kernel_package_version"]))
        self.assertNotIn("supersedes", b)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            ci.edge_plan(second, a["id"], b["id"])

    def test_default_branch_dispatch_selects_static_sets_and_rotates_optional_sunday_trials(self):
        sunday = datetime.date(2026, 12, 13)
        with patch.object(ci, "optional_transition", return_value="upgrade") as edge, patch.object(ci, "discover", return_value="install"):
            self.assertEqual("install", ci.scheduled_trial({}, "auto", sunday - datetime.timedelta(days=1), "", "auto"))
            edge.assert_not_called()
            self.assertEqual("upgrade", ci.scheduled_trial({}, "auto", sunday, "", "auto"))
            edge.return_value = None
            self.assertEqual("install", ci.scheduled_trial({}, "auto", sunday, "", "auto"))
            self.assertIsNone(ci.scheduled_trial({}, "transition", sunday, "", "auto"))

    def test_latest_stable_parts_get_a_reserved_turn_per_layout_and_channel_while_failures_leave_room_for_neighbors(self):
        history = self.install(self.initial, self.source)
        stable = self.target["parts"] | {"kube-vip":"0.11.2"}
        previous = self.source["parts"]
        versions = {k:[v, previous[k]] if v != previous[k] else [v] for k,v in stable.items()}
        versions["rke2"] = ["v1.37.3+rke2r1"]
        def environments(_fetch, _token, packages):
            packages["linux-image-" + self.target["host"]["kernel"]] = PACKAGE_REVISION
            # The checkout itself can be a stable release. Exercise both channels on every build.
            return [(v, self.target["host"]) for v in ("3.0.0", "3.0.1-dev.1")]
        with patch.object(ci, "environments", side_effect=environments), patch.object(
                ci.candidates, "releases", side_effect=lambda part, *_: versions[part]):
            trials = [ci.discover(history, day=d) for d in range(24)]
        for start in (0,12):
            latest = [trials[start+i] for i in (0, 2, 3, 6, 8, 9)]
            identities = set()
            for trial in latest:
                target = trial["target"]
                distro, = target["parts"].keys() & {"k3s","rke2"}
                expected = {k: v for k, v in stable.items() if k != "k3s"} | {distro: versions[distro][0]}
                self.assertEqual(expected, target["parts"])
                identities.add((target["topology"], distro, target["homestead"]))
            self.assertEqual(4, len(identities))
            self.assertFalse(any(layout == "single-node" and distro == "k3s" for layout, distro, _ in identities))
        self.assertTrue(any(t["target"]["parts"]["cdi"] == previous["cdi"] for t in trials))
        self.assertTrue(all(t["source"] is None for t in trials))

    def test_scheduler_skips_an_exact_platform_already_tested_with_another_release(self):
        history = self.install(self.initial, self.source)
        host = self.source["host"]
        versions = {k: [v] for k, v in self.source["parts"].items()}
        args = (history, [("3.0.0", host)], self.source["topology"], versions, 0)
        package = "linux-image-" + host["kernel"]
        self.assertIsNone(ci.candidates_for_profile(*args, {package: PACKAGE_REVISION}))
        self.assertIsNotNone(ci.candidates_for_profile(*args, {package: PACKAGE_REVISION + ".1"}))

    def test_failed_or_partial_fresh_and_pr_receipts_cannot_publish(self):
        trial = ci.install_plan(self.initial, self.target, PACKAGE_REVISION)
        for change in (lambda r: r["guests"]["pressure"]["checks"][0].update(passed=False),
                       lambda r: r["guests"]["smoke"].pop("after_restart"), lambda r: r.update(build="checkout"),
                       lambda r: r["guests"]["pressure"].pop("kernel_packages"),
                       lambda r: with_kernel_evidence(r, PACKAGE_REVISION + ".2"), lambda r: r.update(phase="upgrade")):
            fresh = with_kernel_evidence(receipt(trial, "fresh"))
            change(fresh)
            with self.subTest(change=change), self.assertRaises(ValueError):
                ci.record(self.initial, trial, [fresh], RUN, REVISION)
        with self.assertRaises(ValueError):
            ci.install_plan(self.initial, self.target, None)

    def test_full_stack_upstream_selection_skips_prereleases_and_unpublished_drafts(self):
        urls = {}
        for part, version in self.target["parts"].items():
            source = ci.parts.REGISTRY[part].release
            if isinstance(source, tuple):
                url, chart = source
                urls[url] = f"entries:\n  {chart}:\n  - version: {version}-rc.1\n  - version: {version}\n".encode()
            else:
                url = f"https://api.github.com/repos/{source}/releases?per_page=30"
                releases = [{"tag_name": version.replace("1.", "8.", 1), "prerelease": True},
                            {"tag_name": version.replace("1.", "9.", 1), "draft": True}]
                if part == "cdi":
                    urls[url.split("?")[0] + "/latest"] = json.dumps({"tag_name":version}).encode()
                else:
                    releases.append({"tag_name": version})
                urls[url] = json.dumps(releases).encode()
        versions = ci.available_versions({}, "k3s", lambda url, *args: urls[url], "")
        self.assertEqual({k:[v] for k,v in self.target["parts"].items()}, versions)

    def test_legacy_seed_can_gain_its_observed_revision_only_without_historical_edges(self):
        old = promote(self.initial, self.source)
        refreshed = self.install(old, self.source, RUN + "8")
        self.assertEqual(1, len(ci.combinations.rows(refreshed)))
        self.assertEqual((PACKAGE_REVISION, RUN + "8"), tuple(refreshed["combinations"][0][k] for k in ("kernel_package_version", "install_run")))
        with_edge = promote(old, self.target)
        for endpoint in (self.source, self.target):
            with self.subTest(endpoint=endpoint), self.assertRaisesRegex(ValueError, "already has evidence"):
                ci.install_plan(with_edge, endpoint, PACKAGE_REVISION)
        with self.assertRaisesRegex(ValueError, "already has evidence"):
            ci.install_plan(refreshed, self.source, PACKAGE_REVISION)

    def test_optional_edge_is_independent_and_cannot_supply_fresh_evidence(self):
        first = self.install(self.initial, self.source, RUN + "1")
        before = self.install(first, self.target, RUN + "2")
        source, target = before[ci.combinations.STATIC]
        edge = ci.edge_plan(before, source["id"], target["id"])
        self.assertEqual(("upgrade",), ci.trial_phases(edge))
        self.assertEqual(edge, ci.optional_transition(before, 0, "k3s-single"))
        self.assertIsNone(ci.optional_transition(before, 0, "auto"))
        self.assertIsNone(ci.optional_transition(before, 0, "k3s-ha3"))
        success = with_kernel_evidence(receipt(edge, "upgrade"))
        failed = copy.deepcopy(success)
        failed["guests"]["pressure"]["checks"][0]["passed"] = False
        with self.assertRaises(ValueError):
            ci.record(before, edge, [failed], RUN, REVISION)
        self.assertEqual([], target["upgrades_from"])
        after = ci.record(before, edge, [success], RUN, REVISION)
        self.assertEqual(target | {"upgrades_from": [{"id": source["id"], "run": RUN}]}, after[ci.combinations.STATIC][-1])
        self.assertIsNone(ci.optional_transition(after, 0, "k3s-single"))
        before["generated"] = "2021-01-01T00:00:00Z"
        api = Github(edge, target["tested"])
        with_kernel_evidence(api.entries[11][1])
        def verify(candidate):
            provenance.check_publication(signed(before), candidate, key=KEY, rehearsals=provenance.Rehearsals(api.get))
        verify(after)
        fake = copy.deepcopy(after)
        fake[ci.combinations.STATIC][-1]["install_run"] = RUN
        with self.assertRaisesRegex(ValueError, "install run"):
            verify(fake)
        api.run["conclusion"] = "failure"
        with self.assertRaisesRegex(ValueError, "successful release rehearsal"):
            verify(after)

    def test_upgrade_only_kernel_run_adds_only_its_exact_rolling_proof_to_previously_qualified_sets(self):
        pair = ci.proof_trial(FIXTURE, "k3s-ha3", PACKAGES)
        document = self.initial
        for endpoint, pin, install_run in (("source", "from_version", RUN + "1"), ("target", "to_version", RUN + "2")):
            target, version = pair[endpoint], pair["kernel"][pin]
            install = ci.install_plan(document, target, version)
            # The fresh fixture reports the same installed ABI on all three simulated hosts.
            measured = rolling_receipt({"source": target, "target": target, "kernel": {
                "from_version": version, "to_version": version}}, "fresh")
            measured.update(trial=install, run=install_run)
            document = ci.record(document, install, [measured], install_run, REVISION)
        source, target = document[ci.combinations.STATIC]
        edge = ci.edge_plan(document, source["id"], target["id"])
        self.assertEqual(pair["kernel"], edge["kernel"])
        measured = rolling_receipt(edge, "upgrade")
        invalid = copy.deepcopy(measured)
        invalid["guests"]["smoke"]["kernel_roll"].pop()
        with self.assertRaisesRegex(ValueError, "kernel reboot"):
            ci.record(document, edge, [invalid], RUN, REVISION)
        updated = ci.record(document, edge, [measured], RUN, REVISION)
        saved = updated[ci.combinations.STATIC][-1]
        self.assertEqual(target | {"kernel_upgrades_from": [{"id": source["id"], "run": RUN, **pair["kernel"]}]}, saved)

    def test_signer_replays_fresh_only_and_refuses_fabricated_edge(self):
        old = self.install(self.initial, self.source, RUN + "1")
        old["generated"] = "2021-01-01T00:00:00Z"
        updated = self.install(old, self.target)
        trial = ci.install_plan(old, self.target, PACKAGE_REVISION)
        api = Github(trial, updated[ci.combinations.STATIC][-1]["tested"])
        with_kernel_evidence(api.entries[11][1])
        def verify():
            provenance.check_publication(signed(old), updated, key=KEY, rehearsals=provenance.Rehearsals(api.get))
        verify()
        api.entries[11][1]["build"] = "checkout"
        with self.assertRaisesRegex(ValueError, "checkout|Checkout"):
            verify()
        api.entries[11][1]["build"] = "release"
        updated[ci.combinations.STATIC][-1]["upgrades_from"].append({"id": ci.combinations.identity(self.source), "run": RUN})
        with self.assertRaisesRegex(ValueError, "upgrade run"):
            verify()
