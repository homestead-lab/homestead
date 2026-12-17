"""Only the requested full stack and its real in-place workload rehearsal may be promoted."""
import copy
import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/integration"))
import validation_combination as runner
import tested_combinations as ci

RUN = "https://github.com/homestead-lab/homestead/actions/runs/42"
REVISION = "a" * 40
FIXTURE = ROOT / "tests/integration/combination-proof.json"
PACKAGE_REVISION = "7.0.0-44.44.1"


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
            row.update(before_upgrade=original, after_upgrade=original, after_upgrade_restart=original)
            if part != "kernel":
                row["operation"] = {"id": "op-" + prefix, "status": "succeeded", "component": part,
                                    "from": source["parts"][part], "to": target["parts"][part]}
    return copy.deepcopy({"trial": trial, "phase": phase, "build": "release", "run": RUN, "revision": REVISION, "guests": guests})


def promote(document, target):
    trial = ci.plan(document, target)
    phases = ["fresh", "upgrade"] if trial["source"] else ["fresh"]
    return ci.record(document, trial, [receipt(trial, phase) for phase in phases], RUN, REVISION)


def with_kernel_evidence(proof, revision=PACKAGE_REVISION):
    for guest in proof["guests"].values():
        guest["kernel_packages"] = {}
        for stage in ("before", "after", "after_restart"):
            machines = [r["address"] for r in guest.get("nodes_" + stage, [])] or ["single-node"]
            guest["kernel_packages"][stage] = dict.fromkeys(machines, revision)
    return proof


class TestedCombinationTests(unittest.TestCase):
    def setUp(self):
        self.pair = ci.proof_trial(FIXTURE)
        self.source, self.target = self.pair["source"], self.pair["target"]
        self.document = promote({}, self.source)

    def one_environment(self, fetch, token, packages):
        packages["linux-image-" + self.source["host"]["kernel"]] = PACKAGE_REVISION
        return [(self.source["homestead"], self.source["host"])]

    def test_restoring_floor_records_single_node_diagnostics_but_cannot_pass_a_failed_pressure_check(self):
        trial = {"target": self.source, "source": None}
        result = receipt(trial, "fresh")
        guest = result["guests"]["pressure"]
        reboot = guest["checks"][0]
        reboot.update(passed=False, volumes={mode: {"verified": False} for mode in ("rwo", "rwx")})
        relief = {"restored_free_space_floor": "25", "volumes": {mode: {"verified": True} for mode in ("rwo", "rwx")}}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(runner.checks, "recovery_diagnostics", side_effect=["DiskPressure", "Schedulable"]) as collect, \
                patch.object(runner.checks, "after_pressure", return_value=relief) as restore:
            work = pathlib.Path(tmp)
            machine = Mock()
            runner.record_recovery(machine, work, "pressure", guest, {"original_floor": "25", "marker": "original"}, False)
            self.assertEqual("DiskPressure", (work / "pressure-recovery.txt").read_text())
            self.assertEqual("Schedulable", (work / "pressure-relief-recovery.txt").read_text())
            self.assertEqual([reboot["volumes"], relief["volumes"]], [call.args[-1] for call in collect.call_args_list])
            restore.assert_called_once_with(machine, "25", "original")
        self.assertTrue(guest["checks"][1]["passed"])
        with self.assertRaisesRegex(ValueError, "original RWO/RWX"):
            ci.validate_receipt(result, trial, "fresh", RUN, REVISION)

    def test_initial_seed_requires_storage_and_network_proof(self):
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

    def test_kernel_revision_requires_unanimous_evidence_on_all_stages_guests_and_phases(self):
        self.assertNotIn("kernel_package_version", self.document["combinations"][0])  # Previous receipt format.
        proofs = [with_kernel_evidence(receipt(self.pair, phase)) for phase in ("fresh", "upgrade")]
        row = ci.record(self.document, self.pair, proofs, RUN, REVISION)["combinations"][-1]
        self.assertEqual(PACKAGE_REVISION, row["kernel_package_version"])
        for mutate in (
                lambda p: p[1]["guests"]["smoke"].pop("kernel_packages"),
                lambda p: p[0]["guests"]["pressure"]["kernel_packages"].pop("after_restart"),
                lambda p: p[1]["guests"]["smoke"]["kernel_packages"]["after"].update({"single-node": ""}),
                lambda p: with_kernel_evidence(p[1], "7.0.0-44.45"),
                lambda p: [g.pop("kernel_packages") for g in p[1]["guests"].values()]):
            altered = copy.deepcopy(proofs)
            mutate(altered)
            with self.subTest(mutate=mutate), self.assertRaisesRegex(ValueError, "[Kk]ernel"):
                ci.record(self.document, self.pair, altered, RUN, REVISION)

    def test_dpkg_revision_is_observed_for_each_running_guest_not_inferred_from_requested_pin(self):
        guests = [Mock(address=f"192.0.2.{i}") for i in (1, 2, 3)]
        pin = "linux-image-7.0.0-44-generic=" + PACKAGE_REVISION
        for guest in guests:
            guest.ssh.return_value = "installed " + pin
        self.assertEqual(dict.fromkeys([g.address for g in guests], PACKAGE_REVISION),
                         runner.kernel_packages(guests[0], pin, guests))
        for guest in guests:
            command = guest.ssh.call_args.args[0]
            self.assertIn("dpkg-query", command)
            self.assertIn("linux-image-$(uname -r)", command)
        for unexpected in ("config-files " + pin, "installed " + pin + ".1", "installed linux-image-other=" + PACKAGE_REVISION):
            guests[1].ssh.return_value = unexpected
            with self.assertRaisesRegex(ValueError, "running kernel"):
                runner.kernel_packages(guests[0], pin, guests)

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

    def test_automatic_k3s_uses_three_servers_and_single_host_is_still_explicit(self):
        versions = {p: [v] for p, v in self.source["parts"].items()}
        versions["cdi"] = ["v1.67.0", "v1.66.1"]
        versions["rke2"] = ["v1.37.3+rke2r1"]
        with patch.object(ci, "environments", side_effect=self.one_environment), patch.object(
                ci.candidates, "releases", side_effect=lambda p, *_: versions[p]):
            trials = [ci.discover({}, day=d) for d in range(6)]
            single = ci.discover({}, day=0, profile="k3s-single")
            excluded = {"platform": {"cdi": [{"version": "v1.67.0", "status": "bad"}]}}
            older = ci.discover(excluded, day=0, profile="k3s-ha3")
        self.assertTrue(all(t["source"] is None for t in trials))
        self.assertEqual("single-node", single["target"]["topology"])
        self.assertIn("k3s", single["target"]["parts"])
        self.assertEqual(4, sum("k3s" in t["target"]["parts"] for t in trials))
        self.assertEqual({("k3s", ci.combinations.HA), ("rke2", "single-node")},
                         {(next(iter(t["target"]["parts"].keys() & ci.parts.DISTRIBUTIONS.keys())), t["target"]["topology"]) for t in trials})
        self.assertEqual({"v1.67.0", "v1.66.1"}, {t["target"]["parts"]["cdi"] for t in trials})
        self.assertEqual("v1.66.1", older["target"]["parts"]["cdi"])

    def test_official_release_and_kernel_feeds_rotate_multiple_versions_and_settings(self):
        def published(tag, prerelease=False, draft=False):
            return {"tag_name": tag, "published_at": "2026-12-01", "draft": draft, "prerelease": prerelease}
        entries = [published("validated-versions"), published("v3.0.0", draft=True), published("v2.8.1", prerelease=True),
                   published("v2.9.0-dev.2", True), published("v2.9.0-dev.10", True), published("v2.7.1")]
        def github(url, _headers):
            return json.dumps(published("v2.8.0") if url.endswith("/latest") else entries).encode()
        kernels = {"linux-image-7.0.0-45-generic": "A", "linux-image-7.0.0-44-generic": "B", "apparmor": "1"}
        with patch.object(ci.candidates, "host_packages", return_value=kernels):
            envs = ci.environments(github, "")
        self.assertEqual({"2.8.0", "2.7.1", "2.9.0-dev.10", "2.9.0-dev.2"}, {r for r, _ in envs})
        self.assertEqual({"7.0.0-45-generic", "7.0.0-44-generic"}, {h["kernel"] for _, h in envs})
        self.assertEqual({"0", "1"}, {h["sysctls"][ci.APPARMOR] for _, h in envs})
        self.assertEqual("0", envs[0][1]["sysctls"][ci.APPARMOR])

    def test_ha_reports_a_changed_host_setting_separately_from_a_kubelet_mismatch(self):
        members = [Mock(address=f"192.0.2.{n}") for n in (1, 2, 3)]
        node = {"metadata": {"name": "node-1", "labels": {"node-role.kubernetes.io/control-plane": "",
                                                         "node-role.kubernetes.io/etcd": ""}},
                "status": {"addresses": [{"type": "InternalIP", "address": members[0].address}],
                           "conditions": [{"type": "Ready", "status": "True"}],
                           "nodeInfo": {"machineID": "machine", "bootID": "boot",
                                        "kubeletVersion": self.source["parts"]["k3s"]}}}
        members[0].kubectl.return_value = json.dumps({"items": [node] * 3})
        members[0].ssh.return_value = "machine boot"
        host = self.source["host"] | {"sysctls": {ci.APPARMOR: "1"}}
        with self.assertRaisesRegex(RuntimeError, "node-1 host mismatch: sysctls expected .*observed .*1"):
            runner.ha.members(members, self.source, Mock(return_value=host))

    def test_ha_requires_three_independent_servers_after_both_restarts(self):
        source = copy.deepcopy(self.source)
        source["topology"] = ci.combinations.HA
        trial = ci.plan({}, source)
        passed = receipt(trial, "fresh")
        for group, row in passed["guests"].items():
            for stage in ("nodes_before", "nodes_after", "nodes_after_restart"):
                row[stage] = [dict(name=f"node-{n}", role="server", ready=True, address=f"192.0.2.{n}",
                                   uid=f"uid-{n}", machine_id=f"id-{n}", boot_id=f"{stage}-{n}", host=source["host"],
                                   kubelet=source["parts"]["k3s"]) for n in (1, 2, 3)]
            if group == "pressure":
                row["pressure_nodes"] = ["node-1", "node-2", "node-3"]
        with_kernel_evidence(passed)
        published = ci.record(self.document, trial, [passed], RUN, REVISION)
        self.assertEqual(self.document["combinations"], published["combinations"])
        self.assertEqual(source, ci.spec(published["ha_combinations"][0]))
        for mutate in [
                lambda r: r["nodes_before"].pop(),
                lambda r: r["nodes_after"][1].update(machine_id="id-1"),
                lambda r: r["nodes_after_restart"][2].update(uid="replacement"),
                lambda r: r["nodes_after_restart"][0].update(boot_id="nodes_after-1"),
                lambda r: r["nodes_before"][0].update(role="agent"),
                lambda r: r["nodes_after"][0].update(host={}),
                lambda r: r["nodes_after_restart"][1].update(kubelet="older"),
                lambda r: r["pressure_nodes"].pop(),
                lambda r: r["kernel_packages"]["before"].pop("192.0.2.3"),
                lambda r: r["kernel_packages"]["after_restart"].update({"192.0.2.2": "7.0.0-44.45"})]:
            invalid = copy.deepcopy(passed)
            mutate(invalid["guests"]["pressure"])
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                ci.record(self.document, trial, [invalid], RUN, REVISION)

    def test_daily_offers_latest_full_set_and_single_part_neighbors_for_existing_environment(self):
        versions = {"kube-vip": ["0.11.2"], "cdi": ["v1.67.0"], "macvtap": ["v0.14.0"]}
        self.document["platform_addons"] = {"macvtap": [{"version": "v0.14.0", "status": "bad"}]}
        with patch.object(ci, "environments", side_effect=self.one_environment), patch.object(
                ci.candidates, "releases", side_effect=lambda key, *_: versions.get(key, []) + [self.source["parts"][key]]):
            trials = [ci.discover(self.document, day=d, profile="k3s-single") for d in range(12)]
        changed = {frozenset(p for p,v in self.source["parts"].items() if v != t["target"]["parts"][p]) for t in trials}
        self.assertTrue({frozenset(["kube-vip"]), frozenset(["cdi"]), frozenset(["cdi", "kube-vip"])} <= changed)
        self.assertTrue(all(t["source"] is None and t["kind"] == "install" for t in trials))

    def test_kernel_neighbors_share_rotation_with_platform_updates_and_new_environments(self):
        source = copy.deepcopy(self.source)
        source["host"]["sysctls"]["vm.swappiness"] = "10"
        doc = promote({}, source)
        kernel = "7.0.0-45-generic"
        published_host = dict(self.source["host"], kernel=kernel)
        envs = [("3.0.0", published_host)]
        versions = {name: [v] for name, v in source["parts"].items()}
        versions["cdi"].insert(0, self.target["parts"]["cdi"])
        def next_trials(catalogue, turns):
            packages = {"linux-image-" + k: PACKAGE_REVISION for k in (source["host"]["kernel"], kernel)}
            return [ci.candidates_for_profile(catalogue, envs, source["topology"], versions, day, packages) for day in turns]
        expected = source | {"host": source["host"] | {"kernel": kernel}}
        choices = next_trials(doc, range(18))
        neighbor = ci.install_plan(doc, expected, PACKAGE_REVISION)
        self.assertIn(neighbor, choices)
        self.assertTrue(any(t["target"] == (source | {"parts": self.target["parts"]}) for t in choices))
        self.assertEqual(("3.0.0", None), (choices[0]["target"]["homestead"], choices[0]["source"]))
        published = ci.record(doc, neighbor, [with_kernel_evidence(receipt(neighbor, "fresh"))], RUN, REVISION)
        self.assertEqual([], published[ci.combinations.STATIC][-1]["upgrades_from"])
        self.assertNotIn(neighbor, next_trials(published, range(6)))
        withdrawn = copy.deepcopy(doc)
        withdrawn["combinations"][0]["withdrawn"] = True
        self.assertNotIn(neighbor, next_trials(withdrawn, range(6)))
        bad_kernel = {"package": "linux-image-" + kernel, "version": "7.0.0-45.1", "status": "bad"}
        self.assertNotIn(neighbor, next_trials(doc | {"host": {ci.candidates.HOST_KEY: [bad_kernel]}}, range(6)))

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
        self.assertEqual({"platform": "custom", "host": "any"}, api.call_args_list[1].args[2])
        self.assertEqual(("/api/cluster/components/upgrade", {"component": "cdi", "to": target}), api.call_args_list[3].args[1:])
        for unavailable in ({"id": "cdi", "installed": installed, "next": "v2.0.0"},
                            {"id": "cdi", "installed": target, "next": target}):
            with patch.object(runner, "api", side_effect=[{}, {}, {"components": [unavailable]}]) as api, self.assertRaises(ValueError):
                runner.apply_upgrade(guest, self.source, self.target)
            self.assertEqual(3, api.call_count)
        replies[-1] = [{"id": "123", "status": "failed"}]
        with patch.object(runner, "api", side_effect=replies), self.assertRaisesRegex(ValueError, "failed"):
            runner.apply_upgrade(guest, self.source, self.target)

    def test_checkout_must_demonstrate_a_policy_refusal_before_using_custom_versions(self):
        policy = {"settings": {"platform": "validated", "host": "validated"}}
        sources = "https://api.github.com/repos/kubevirt/containerized-data-importer/releases?per_page=60"
        row = {"id":"cdi", "installed":"v1.66.1", "next":"", "held":[{"version":"v1.67.0"}], "release_source":sources}
        published = {"components":[row]}
        refusal = {"status": 400, "response": {"error": "No signed tested combination matches this update on this cluster."}}
        for reply, operations, expected_error in (
            (refusal, [], ""),
            ({"status": 400, "response": {"error": "CDI installation unavailable"}}, [], "expected combination-policy"),
            ({"status": 400, "response": {"error": "CDI v1.66.1 is the newest there is"}}, [], "expected combination-policy"),
            (refusal, [{"id": "unexpected", "kind": "platform-upgrade"}], "started a platform upgrade"),
        ):
            with self.subTest(reply=reply, operations=operations), patch.object(
                    runner, "api", side_effect=[policy, published, [], reply, operations]) as api:
                guest = Mock()
                guest.wait.side_effect = lambda _, check, *args, **kw: self.assertIs(True, check())
                if expected_error:
                    with self.assertRaisesRegex(ValueError, expected_error):
                        runner.check_upgrade_refusal(guest, "cdi", "v1.67.0")
                else:
                    proof = runner.check_upgrade_refusal(guest, "cdi", "v1.67.0")
                    self.assertFalse(proof["upgrade_started"])
                    self.assertEqual({"source":sources,"target":"v1.67.0","installed":"v1.66.1"}, proof["inventory"])
                self.assertEqual(400, api.call_args_list[3].kwargs["expect_error"])
        for unseen, error in ((dict(row, error="HTTP 403"), "HTTP 403"), (dict(row, held=[]), "expected v1.67.0")):
            guest = Mock()
            def wait(_, check, *args, **kw):
                raise RuntimeError(check())
            guest.wait.side_effect = wait
            with patch.object(runner, "api", side_effect=[policy, {"components":[unseen]}]) as api, self.assertRaisesRegex(RuntimeError, error):
                runner.check_upgrade_refusal(guest, "cdi", "v1.67.0")
            self.assertEqual(2, api.call_count)

    def test_release_guest_requires_the_official_image_before_collecting_proof(self):
        guest = runner.vm.Guest(None, None)
        deployment = {"spec": {"template": {"spec": {"containers": [{"name": "homestead", "image": "local/homestead"}]}}},
                      "status": {"readyReplicas": 1}}
        with patch.object(runner.vm, "install"), patch.object(guest, "kubectl", return_value=json.dumps(deployment)), \
                self.assertRaisesRegex(ValueError, "requested Homestead image"):
            runner.run_guest(guest, self.pair, "fresh", "smoke", {}, "candidate-kernel")

    def test_pinned_release_must_match_the_official_tag_and_repository(self):
        repo = "ghcr.io/homestead-lab/homestead"
        image, digest = repo + ":2.9.0", "sha256:" + "a" * 64
        pinned = repo + "@" + digest
        with patch.object(runner.registry, "manifest_digest", return_value=digest) as lookup:
            self.assertTrue(runner.matches_deployment_image(image, [image]))
            for actual in ([], [pinned, pinned], [repo + ":2.9.1"], ["other@" + digest], [pinned[:-1]]):
                self.assertFalse(runner.matches_deployment_image(image, actual))
            self.assertFalse(runner.matches_deployment_image("local:checkout", [pinned]))
            lookup.assert_not_called()
            self.assertTrue(runner.matches_deployment_image(image, [pinned]))
            lookup.assert_called_once_with(image)
            self.assertFalse(runner.matches_deployment_image(image, [pinned[:-1] + "b"]))
            lookup.side_effect = TimeoutError("registry unavailable")
            with self.assertRaises(TimeoutError):
                runner.matches_deployment_image(image, [pinned])

    def test_combination_waits_for_deployment_api_and_ready_replica_after_server_joins(self):
        guest = runner.vm.Guest(None, None)
        image = "ghcr.io/homestead-lab/homestead:" + self.target["homestead"]
        deployment = {"spec": {"template": {"spec": {"containers": [{"name": "homestead", "image": image}]}}}}
        replies = [RuntimeError("ServiceUnavailable"), json.dumps(deployment),
                   json.dumps(deployment | {"status": {"readyReplicas": 1}})]
        with patch.object(guest, "kubectl", side_effect=replies) as query, patch.object(runner.vm.time, "sleep"):
            runner.wait_for_deployment(guest, image)
        self.assertEqual(3, query.call_count)
        with patch.object(guest, "kubectl", side_effect=RuntimeError("ServiceUnavailable")), \
                patch.object(runner.vm.time, "time", side_effect=[1000, 1000, 2801]), patch.object(runner.vm.time, "sleep"), \
                self.assertRaisesRegex(RuntimeError, "30 minutes.*ServiceUnavailable"):
            runner.wait_for_deployment(guest, image)

    def test_two_ready_replicas_are_accepted_when_both_were_requested(self):
        svc = Mock()
        app = {"spec": {"replicas": 2, "template": {"spec": {"containers": [{"name": "homestead", "image": "im"}]}}},
               "status": {"readyReplicas": 2}}
        svc.kubectl.return_value = json.dumps(app)
        svc.wait.side_effect = lambda what, probe, timeout: self.assertIs(probe(), True)
        runner.wait_for_deployment(svc, "im")

    def test_pod_selection_ignores_handoff_jobs_stale_owners_and_unready_replicas(self):
        svc = Mock()
        def item(kind, name, owner=None, image="im", ready="True"):
            ref = [{"controller": True, "kind": owner[0], "uid": owner[1]}] if owner else []
            spec = {"containers": [{"name": "homestead", "image": image}]}
            return {"kind": kind, "metadata": {"name": name, "uid": name, "ownerReferences": ref},
                    "spec": {"template": {"spec": spec}} if kind == "Deployment" else spec,
                    "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": ready}]}}
        owner = ("ReplicaSet", "current")
        starting = item("Pod", "starting", owner, ready="False")
        starting["status"]["containerStatuses"] = [{"state": {"waiting": {"reason": "ContainerCreating"}}}]
        rows = [item("Deployment", "homestead"), item("ReplicaSet", "current", ("Deployment", "homestead")),
                item("ReplicaSet", "old", ("Deployment", "other")),
                item("Pod", "homestead-handoff", ("Job", "handoff")), item("Pod", "stale", ("ReplicaSet", "old")),
                starting, item("Pod", "wrong", owner, image="previous")]
        ending = item("Pod", "ending", owner)
        ending["metadata"]["deletionTimestamp"] = "2026-12-12T01:00:00Z"
        rows.append(ending)
        svc.kubectl.return_value = json.dumps({"items": rows})
        with self.assertRaisesRegex(RuntimeError, "ready Homestead pod.*starting Running ContainerCreating") as failure:
            runner.vm.homestead_pod(svc)
        self.assertNotIn("handoff", str(failure.exception))
        self.assertNotIn("stale", str(failure.exception))
        svc.kubectl.return_value = json.dumps({"items": rows + [item("Pod", "right", owner)]})
        self.assertEqual("pod/right", runner.vm.homestead_pod(svc))

    @patch.object(runner.vm, "homestead_pod", return_value="pod/active")
    def test_verify_runtime_identity_and_real_release_installer(self, select_pod):
        svc = Mock(rke2=False)
        svc.ssh.side_effect = ["ubuntu\n26.04\n", "amd64\n", "7.0.0-44-generic\n", "0\n"]
        svc.kubectl.side_effect = [json.dumps({"items": [{"status": {"conditions": [{"type": "Ready", "status": "True"}]}}]}), " ".join([self.target["homestead"]] * 2)]
        with patch.object(runner.platform, "inventory", return_value=self.target["parts"]):
            self.assertEqual(self.target, runner.observed(svc, self.target))
        select_pod.assert_called_once_with(svc)
        self.assertIn("exec pod/active -c homestead", svc.kubectl.call_args.args[0])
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


    def test_ha_join_uses_the_storage_setting_of_the_first_server(self):
        leader, peer = Mock(), Mock()
        for folder in ("/mnt/longhorn-os", "/var/lib/longhorn"):
            leader.kubectl.return_value = folder
            path = runner.ha.storage_path(leader)
            self.assertIn("default-data-path", leader.kubectl.call_args.args[0])
            runner.vm.install(peer, "", installer_ref="v2.9.1-dev.23", join=("192.0.2.11", "join-token", path))
            command = peer.ssh.call_args.args[0]
            self.assertIn("HS_LONGHORN_DATA_PATH=" + folder, command)
            self.assertNotIn("join-token", command)
            self.assertEqual("join-token\n", peer.ssh.call_args.kwargs["input_text"])
        leader.kubectl.return_value = ""
        with self.assertRaisesRegex(ValueError, "storage folder"):
            runner.ha.storage_path(leader)


if __name__ == "__main__":
    unittest.main()
