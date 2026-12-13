"""Ordered reboot evidence binds signed kernel paths to exact hosts and original workloads."""
import copy
import unittest
from unittest.mock import Mock

from test_tested_combinations import FIXTURE, REVISION, RUN, ci, receipt, runner


PACKAGES = {"linux-image-7.0.0-44-generic": "7.0.0-44.44", "linux-image-7.0.0-45-generic": "7.0.0-45.45"}


def proof(trial, phase):
    result = receipt(trial, phase)
    pin = trial["kernel"]
    ha = trial["target"]["topology"] == ci.combinations.HA
    addresses = [f"192.0.2.{i}" for i in (1, 2, 3)] if ha else ["single-node"]
    for group, guest in result["guests"].items():
        source, target = trial["source"], trial["target"]
        start = source if phase == "upgrade" else target
        before = {a: dict(uid="uid" + a, boot_id="before" + a, machine_id="machine" + a, ready=True, host=start["host"],
                          package=pin["from_version" if phase == "upgrade" else "to_version"]) for a in addresses}
        current = copy.deepcopy(before)
        if phase == "upgrade":
            guest["kernel_roll"] = []
            for node in addresses:
                prior = copy.deepcopy(current)
                current[node].update(boot_id="after" + node, host=target["host"], package=pin["to_version"])
                storage = {mode: {"uid": mode + "-uid", "copies": ["node" + a for a in addresses[:2]], "desired": min(2, len(addresses))}
                           for mode in ("rwo", "rwx")}
                step = dict(node=node, before=prior, after=copy.deepcopy(current), volumes=guest["before_upgrade"],
                            storage_before=storage, storage_after=copy.deepcopy(storage))
                if ha:
                    writer, reader = [a for a in addresses if a != node]
                    step["quorum"] = dict(offline=node, writer=writer, reader=reader, uid="uid", nonce=node, read_nonce=node)
                guest["kernel_roll"].append(step)
        guest["kernel_packages"] = {}
        for stage, state in (("before", before), ("after", current), ("after_restart", current)):
            guest["kernel_packages"][stage] = {a: s["package"] for a, s in state.items()}
            if ha:
                guest["nodes_" + stage] = [s | dict(address=a, name="node" + a, role="server", kubelet=target["parts"]["k3s"],
                                                    boot_id=("reboot" if stage == "after_restart" else "") + s["boot_id"])
                                           for a, s in state.items()]
        if ha and group == "pressure":
            guest["pressure_nodes"] = ["node" + a for a in addresses]
    return result


class KernelRollTests(unittest.TestCase):
    def setUp(self):
        self.trial = ci.proof_trial(FIXTURE, "k3s-ha3", PACKAGES)
        self.src, self.dst = self.trial["source"], self.trial["target"]
        self.pin = self.trial["kernel"]
        source = dict(id=ci.combinations.identity(self.src), **self.src, tested="2025-01-01", install_run=RUN, upgrades_from=[])
        self.document = {"ha_combinations": [source]}
        self.receipts = [proof(self.trial, phase) for phase in ("fresh", "upgrade")]

    def test_preview_needs_no_signed_source_but_cannot_publish_even_with_one(self):
        request = dict(source=self.src, target=self.dst)
        trial = ci.kernel_preview({}, request, PACKAGES)
        preview = proof(trial, "upgrade")
        del preview["guests"]["pressure"]
        ci.validate_preview(preview, trial, "upgrade", RUN, REVISION)
        with self.assertRaises(ValueError):
            ci.record(self.document, trial, [preview], RUN, REVISION)
        with self.assertRaises(ValueError):
            ci.trial_phases(trial)
        preview["guests"]["smoke"]["kernel_roll"].pop()
        with self.assertRaises(ValueError):
            ci.validate_preview(preview, trial, "upgrade", RUN, REVISION)
        for invalid in (dict(source=self.dst, target=self.src), dict(request, target=self.dst | {"homestead": "1.2.3"})):
            with self.assertRaises(ValueError):
                ci.kernel_preview({}, invalid, PACKAGES)
        with self.assertRaises(ValueError):
            ci.kernel_preview({}, request, {})
        self.document["ha_combinations"][0]["withdrawn"] = True
        with self.assertRaises(ValueError):
            ci.kernel_preview(self.document, request, PACKAGES)

    def test_discover_publish_and_resolve_only_the_proven_path(self):
        versions = {p: [v] for p, v in self.src["parts"].items()}
        static = ci.candidates_for_profile(self.document, [(self.dst["homestead"], self.dst["host"])], ci.combinations.HA,
                                          versions, 0, PACKAGES)
        self.assertEqual(("install", None, self.dst), (static["kind"], static["source"], static["target"]))
        picked = ci.kernel_plan(self.document, self.trial)  # Explicit combined runs remain replayable.
        published = ci.record(self.document, picked, self.receipts, RUN, REVISION)
        target = published["ha_combinations"][-1]
        self.assertEqual(target["kernel_upgrades_from"], [dict(id=ci.combinations.identity(self.src), run=RUN, **self.pin)])
        self.assertFalse(target["upgrades_from"])
        def match(src=self.src, before=self.pin["from_version"], after=self.pin["to_version"]):
            return ci.combinations.kernel_transition(published, src, before, self.dst["host"]["kernel"], after)
        self.assertEqual(target, match())
        self.assertIsNone(match(before="9.0"))
        self.assertIsNone(match(after="9.0"))
        self.assertIsNone(match(src=self.src | {"topology": "single-node"}))
        self.assertIsNone(match(src=self.src | {"parts": self.src["parts"] | {"cdi": "v1.67.0"}}))
        # A destination previously certified by a fresh boot keeps its existing install evidence.
        fresh_only = copy.deepcopy(published)
        fresh_only["ha_combinations"][-1].pop("kernel_upgrades_from")
        fresh_only["ha_combinations"][-1]["install_run"] = RUN + "1"
        self.assertEqual(RUN + "1", ci.record(fresh_only, picked, self.receipts, RUN, REVISION)["ha_combinations"][-1]["install_run"])
        with self.assertRaises(ValueError):
            ci.kernel_plan(published, picked)

    def test_reject_interrupted_or_fabricated_peer_roll_and_different_package(self):
        for mutate in (
                lambda s: s.pop(), lambda s: s.reverse(),
                lambda s: s[1].update(node=s[0]["node"]),
                lambda s: s[1]["before"]["192.0.2.1"].update(boot_id="extra-restart"),
                lambda s: s[2]["after"]["192.0.2.1"].update(boot_id="extra-restart"),
                lambda s: s[0]["after"][s[0]["node"]].update(package="9"),
                lambda s: s[1]["quorum"].update(reader=s[1]["quorum"]["writer"]),
                lambda s: s[2]["quorum"].update(read_nonce="stale"),
                lambda s: s[2]["after"]["192.0.2.3"].update(boot_id="before192.0.2.3"),
                lambda s: s[0]["volumes"].pop("rwx"), lambda s: s[0]["storage_after"].pop("rwx"),
                lambda s: s[0]["storage_before"]["rwx"].update(desired=1, copies=["node192.0.2.1"]),
                lambda s: s[1]["storage_after"]["rwx"].update(uid="replaced")):
            receipts = copy.deepcopy(self.receipts)
            mutate(receipts[1]["guests"]["pressure"]["kernel_roll"])
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                ci.record(self.document, self.trial, receipts, RUN, REVISION)
        for idx in (0, 1):
            invalid = copy.deepcopy(self.receipts)
            invalid[idx]["guests"]["smoke"]["kernel_packages"]["before"]["192.0.2.1"] = "8"
            with self.assertRaises(ValueError):
                ci.record(self.document, self.trial, invalid, RUN, REVISION)

    def test_single_node_edge_requires_real_reboot_and_volume_reads(self):
        trial = ci.proof_trial(FIXTURE, "k3s-single", PACKAGES)
        passed = proof(trial, "upgrade")
        ci.validate_receipt(passed, trial, "upgrade", RUN, REVISION)
        passed["guests"]["smoke"]["kernel_roll"][0]["after"]["single-node"]["boot_id"] = "beforesingle-node"
        with self.assertRaises(ValueError):
            ci.validate_receipt(passed, trial, "upgrade", RUN, REVISION)

    def test_signer_replays_the_roll_on_adding_an_edge_to_a_previously_signed_install(self):
        from test_combination_provenance import Github, KEY, provenance, signed
        candidate = ci.record(self.document, self.trial, self.receipts, RUN, REVISION)
        previous = copy.deepcopy(candidate)
        previous["generated"] = "2020-01-01T00:00:00Z"
        previous["ha_combinations"][-1].pop("kernel_upgrades_from")
        github = Github(self.trial, candidate["ha_combinations"][-1]["tested"])
        for n, r in enumerate(self.receipts, 11):
            github.entries[n] = ("combination-receipt.json", r | {"attempt": 1})
        def verify():
            provenance.check_publication(signed(previous), candidate, key=KEY, rehearsals=provenance.Rehearsals(github.get))
        verify()
        candidate["ha_combinations"][-1]["kernel_upgrades_from"][0]["from_version"] = "7.0.0-44.99"
        with self.assertRaisesRegex(ValueError, "rolling kernel"):
            verify()
        candidate["ha_combinations"][-1]["kernel_upgrades_from"][0]["from_version"] = self.pin["from_version"]
        github.entries[12][1]["guests"]["pressure"]["kernel_roll"][1].pop("quorum")
        with self.assertRaisesRegex(ValueError, "quorum"):
            verify()

    def test_quorum_probe_requires_the_second_live_peer_to_observe_the_write(self):
        import json
        from unittest.mock import patch
        machines = {addr: Mock() for addr in ("node1", "node2", "node3")}
        response = {"metadata": {"uid": "committed"}, "data": {"nonce": "random"}}
        for node in ("node2", "node3"):
            machines[node].kubectl.side_effect = [RuntimeError("ServiceUnavailable"), json.dumps(response)]
            machines[node].wait = runner.vm.Guest(None, None).wait
        with patch.object(runner.rolling.uuid, "uuid4", return_value=Mock(hex="random")), patch.object(runner.vm.time, "sleep"):
            machines["node3"].kubectl.side_effect = [RuntimeError("ServiceUnavailable"), json.dumps(response), "deleted"]
            evidence = runner.rolling.witness(machines, "node1")
            self.assertEqual({"reader": "node3", "writer": "node2", "offline": "node1", "nonce": "random",
                              "read_nonce": "random", "uid": "committed"}, evidence)
        self.assertIn("stop k3s", machines["node1"].ssh.call_args_list[0].args[0])
        self.assertIn("inactive", machines["node1"].ssh.call_args.args[0])
        first, retry = machines["node2"].kubectl.call_args_list
        self.assertEqual(first, retry)
        self.assertIn("apply --server-side", first.args[0])
        self.assertEqual("random", json.loads(first.kwargs["input_text"])["data"]["nonce"])
        for mutation in ({"data": {"nonce": "stale"}}, {"metadata": {"uid": "other"}}):
            machines["node2"].kubectl.side_effect = [json.dumps(response)]
            machines["node3"].kubectl.side_effect = [json.dumps(response | mutation)]
            with self.subTest(mutation=mutation), patch.object(runner.rolling.uuid, "uuid4", return_value=Mock(hex="random")), \
                    self.assertRaisesRegex(ValueError, "did not agree"):
                runner.rolling.witness(machines, "node1")

    def test_incomplete_roll_diagnoses_the_actual_claims_without_reusing_prior_success(self):
        from unittest.mock import MagicMock, patch
        guest, work = Mock(), MagicMock()
        row = {"kernel_roll": [{"volumes": {"rwx": {"verified": True}}}, {"node": "third"}]}
        with patch.object(runner.checks, "recovery_diagnostics", return_value="") as diagnostic:
            runner.record_recovery(guest, work, "smoke", row, {}, True)
            diagnostic.assert_called_once_with(guest, "edge", {})
            row["checks"] = []
            runner.record_recovery(guest, work, "smoke", row, {}, True)
            diagnostic.assert_called_with(guest, "smoke", {})

    def test_first_storage_read_retries_api_disconnect_without_skipping_any_copy(self):
        import json
        from unittest.mock import patch
        guest = runner.vm.Guest(None, None)
        volume = json.dumps({"metadata": {"uid": "original"}, "spec": {"numberOfReplicas": 2},
                             "status": {"robustness": "healthy"}})
        engines = json.dumps({"items": [{"spec": {}, "status": {"currentState": "running",
                              "replicaModeMap": {"a": "RW", "b": "RW"}}}]})
        replicas = json.dumps({"items": [{"metadata": {"name": n}, "spec": {"nodeID": n},
                                         "status": {"currentState": "running"}} for n in ("a", "b")]})
        replies = [RuntimeError("connection refused")] + ["pv", volume, engines, replicas] * 2
        with patch.object(guest, "kubectl", side_effect=replies) as query, patch.object(runner.vm.time, "sleep"):
            checked = runner.rolling.volumes(guest, True)
        self.assertEqual(query.call_args_list[0], query.call_args_list[1])
        self.assertEqual({"rwo", "rwx"}, set(checked))
        self.assertTrue(all(row["copies"] == ["a", "b"] for row in checked.values()))
        with patch.object(guest, "kubectl", return_value=""), self.assertRaisesRegex(ValueError, "no bound volume"):
            runner.rolling.volumes(guest, True)

    def test_failed_storage_reads_stop_the_runner_before_upgrading_the_next_host(self):
        from unittest.mock import patch
        members = [Mock(address=f"192.0.2.{n}") for n in (1, 2, 3)]
        state = {g.address: {"boot_id": g.address, "host": self.src["host"]} for g in members}
        members[0].ssh.return_value = "linux-headers-7.0.0-44-generic=7.0.0-44.44\nlinux-modules-extra-7.0.0-44-generic=7.0.0-44.44\n"
        steps = []
        with patch.object(runner.rolling, "snapshot", return_value=state), patch.object(runner.rolling, "volumes"), \
                patch.object(runner.rolling, "witness"), patch.object(runner.rolling, "boot_selection", return_value="true"), \
                patch.object(runner.checks, "read_holders", side_effect=RuntimeError("RWX marker missing")), \
                self.assertRaisesRegex(RuntimeError, "RWX marker"):
            runner.rolling.run(members[0], members, self.trial, "marker", steps, Mock(), Mock())
        self.assertEqual(1, len(steps))
        install = members[0].ssh.call_args_list[1].args[0]
        self.assertIn("linux-image-7.0.0-45-generic=7.0.0-45.45", install)
        self.assertIn("linux-modules-7.0.0-45-generic=7.0.0-45.45", install)
        self.assertIn("linux-headers-7.0.0-45-generic=7.0.0-45.45", install)
        self.assertIn("linux-modules-extra-7.0.0-45-generic=7.0.0-45.45", install)
        self.assertIn("homestead-kernel-restart", install)
        for peer in members[1:]:
            peer.ssh.assert_not_called()

    def test_healthy_test_volumes_do_not_let_a_roll_pass_an_unavailable_app(self):
        from unittest.mock import patch
        members = [Mock(address=f"192.0.2.{n}") for n in (1, 2, 3)]
        first = members[0]
        state = {g.address: {"boot_id": g.address, "host": self.src["host"]} for g in members}
        first.kubectl.return_value = "ok"
        first.wait = runner.vm.Guest(None, None).wait
        steps = []
        with patch.object(runner.rolling, "snapshot", return_value=state), patch.object(runner.rolling, "volumes"), \
                patch.object(runner.rolling, "stage") as stage, patch.object(runner.rolling, "witness"), \
                patch.object(runner.vm, "new_boot", return_value=True), patch.object(runner.checks, "read_holders"), \
                patch.object(runner.vm, "homestead_pod", side_effect=RuntimeError("ContainerCreating")), \
                patch.object(runner.vm.time, "sleep"), patch.object(runner.vm.time, "time", side_effect=[0, 0, 1, 1, 2, 2, 1203]), \
                self.assertRaisesRegex(RuntimeError, "Homestead to return after rebooting 192.0.2.1.*ContainerCreating"):
            runner.rolling.run(first, members, self.trial, "marker", steps, Mock(), Mock())
        stage.assert_called_once()
        self.assertEqual(1, len(steps))
        self.assertNotIn("homestead_pod", steps[0])

    def test_rebooted_server_must_rejoin_with_its_own_api_ready(self):
        from unittest.mock import patch
        members = [Mock(address=f"192.0.2.{n}") for n in (1, 2, 3)]
        first = members[0]
        state = {g.address: {"boot_id": g.address, "host": self.src["host"]} for g in members}
        first.wait = runner.vm.Guest(None, None).wait
        first.kubectl.return_value = "not ready"
        with patch.object(runner.rolling, "snapshot", return_value=state) as snapshot, patch.object(runner.rolling, "volumes"), \
                patch.object(runner.rolling, "stage") as stage, patch.object(runner.rolling, "witness"), \
                patch.object(runner.vm, "new_boot", return_value=True), patch.object(runner.vm.time, "sleep"), \
                patch.object(runner.vm.time, "time", side_effect=[0, 0, 1, 1, 905]), \
                self.assertRaisesRegex(RuntimeError, "local Kubernetes API"):
            runner.rolling.run(first, members, self.trial, "marker", [], Mock(), Mock())
        self.assertIn("--server=https://127.0.0.1:6443", first.kubectl.call_args.args[0])
        snapshot.assert_called_once()
        stage.assert_called_once()
