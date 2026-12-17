"""The post-restart probe must be unable to recreate data it is verifying."""
import base64
import gzip
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent / "integration"))
import validation_checks as checks
import validation_checkout
import validation_vm
import validation_platform as platform


class CandidateSmokeTests(unittest.TestCase):
    def test_backup_admission_retry_keeps_the_same_object_and_fails_on_rejection(self):
        guest = validation_vm.Guest(None, None)
        for kind in ("Snapshot", "Backup", "Volume"):
            obj = {"apiVersion": "longhorn.io/v1beta2", "kind": kind,
                   "metadata": {"name": "smoke", "namespace": "longhorn-system"}}
            timeout = RuntimeError('failed calling webhook "validator.longhorn.io": context deadline exceeded')
            with self.subTest(kind=kind), patch.object(validation_vm.time, "sleep"), \
                    patch.object(guest, "kubectl", side_effect=["ok", timeout, "ok", "created"]) as calls:
                checks.resource(guest, obj)
                self.assertEqual(calls.call_args_list[1], calls.call_args_list[3])
                self.assertIn(json.dumps(obj), calls.call_args_list[3].args[0])
            with patch.object(guest, "kubectl", side_effect=["ok", RuntimeError("admission denied")]) as calls, \
                    self.assertRaisesRegex(ValueError, "admission denied"):
                checks.resource(guest, obj)
            self.assertEqual(2, calls.call_count)

    def test_restore_waits_for_the_external_backup_inventory_then_reads_a_separate_volume(self):
        guest = Mock()
        source = "pvc-source"
        backup = {"status":{"url":"s3://validation@us-east-1/?backup=smoke-backup&volume=pvc-source","volumeSize":"1073741824"}}
        target_writes = []
        restores = iter([RuntimeError("connection refused"), ("attached", False), ("detached", True), ("detached", False)])
        def kubectl(command, **options):
            if "get --raw=/readyz" in command:
                return "ok"
            if "patch backuptargets.longhorn.io default" in command:
                target_writes.append(command)
                if len(target_writes) == 1:
                    raise RuntimeError('failed calling webhook "mutator.longhorn.io": context deadline exceeded')
                return "patched"
            if command.startswith("get pvc smoke-rwo"):
                return source
            if "get backups.longhorn.io" in command:
                return json.dumps(backup)
            if "get volumes.longhorn.io/smoke-restored" in command:
                result = next(restores)
                if isinstance(result, Exception):
                    raise result
                state, required = result
                return json.dumps({"metadata": {}, "spec":{"fromBackup":backup["status"]["url"]},
                                   "status":{"state":state,"restoreRequired":required}})
            if "get backupvolumes.longhorn.io" in command:
                self.assertIn("backup-target=default,backup-volume=pvc-source", command)
                return json.dumps({"items": next(inventories)})
        waiting = {"metadata": {}, "status":{"lastBackupName":"earlier"}}
        published = {"metadata": {}, "status":{"lastBackupName":"smoke-backup"}}
        inventories = iter([[], [waiting], [{**published,"metadata":{"deletionTimestamp":"now"}}], [published]])
        guest.kubectl.side_effect = kubectl
        with patch.object(checks, "resource") as create, patch.object(checks, "wait_for"), patch.object(checks, "read_markers") as read:
            def wait(what, probe, seconds, **options):
                if "default backup target" in what:
                    self.assertEqual(180, seconds)
                    self.assertIsNot(probe(), True)
                    self.assertIs(probe(), True)
                    return
                if "restored backup" in what:
                    self.assertEqual(900, seconds)
                    self.assertIn("unavailable", probe())
                    self.assertEqual([False, False, True], [probe() for _ in range(3)])
                    read.assert_not_called()
                    return
                self.assertTrue("external backup inventory" in what and seconds > 0)
                self.assertEqual([False,False,False,True], [probe() for _ in range(4)])
                self.assertFalse(any(c.args[1]["kind"] == "Volume" for c in create.call_args_list))
            guest.wait.side_effect = wait
            checks.backup_restore(guest,"original")
        self.assertEqual(2, len(target_writes))
        self.assertEqual(target_writes[0], target_writes[1])
        self.assertIn("--type=merge", target_writes[0])
        restored, = [c.args[1] for c in create.call_args_list if c.args[1]["kind"] == "Volume"]
        self.assertEqual(("smoke-restored", backup["status"]["url"]), (restored["metadata"]["name"],restored["spec"]["fromBackup"]))
        read.assert_called_once_with(guest, "smoke-restore-reader", ["smoke-restored"], ["original-0"])

    def test_checkout_helpers_use_the_same_local_image_without_publishing(self):
        with patch.object(validation_checkout.subprocess, "check_output", return_value="a"*40), \
                patch.object(validation_checkout.subprocess, "run") as run:
            image, archive = validation_checkout.build(Path("work"), "2.9.1-dev.50")
            alias = "ghcr.io/homestead-lab/homestead:2.9.1-dev.50"
            commands = [c.args[0] for c in run.call_args_list]
            self.assertEqual(commands[1:], [["docker", "tag", image, alias],
                                             ["docker", "save", "-o", str(archive), image, alias]])
            self.assertTrue(image.endswith("a"*40))

    def test_checkout_image_is_preloaded_before_install_and_used_by_the_manifest(self):
        guest = Mock(rke2=False)
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "image.tar"
            archive.touch()
            image = "docker.io/library/homestead-validation:" + "a" * 40
            script = validation_checkout.prepare(guest, image, archive)
        calls = guest.ssh.call_args_list
        self.assertIn("/var/lib/rancher/k3s/agent/images/", calls[1].args[0])
        self.assertIn("stdin", calls[1].kwargs)
        manifest = calls[-1].kwargs["input_text"]
        self.assertGreaterEqual(manifest.count("image: " + image), 2)
        self.assertNotIn("image: ghcr.io/homestead-lab/homestead:", manifest)
        self.assertTrue(script.endswith("/main/scripts/install.sh"))

    def test_environment_uses_running_kernel_and_verifies_applied_workaround(self):
        guest = Mock()
        guest.ssh.side_effect = ["7.0.0-test\nx86_64\nUbuntu 26.04.1 LTS\n", "0\n"]
        env = platform.environment(guest, ["kernel.example=0"])
        self.assertEqual(env, {"kernel": "7.0.0-test", "architecture": "x86_64", "os": "Ubuntu 26.04.1 LTS",
                               "sysctls": {"kernel.example": "0"}})
        guest.ssh.side_effect = ["7.0.0-test\nx86_64\nUbuntu\n", "1\n"]
        with self.assertRaisesRegex(ValueError, "differs"):
            platform.environment(guest, ["kernel.example=0"])

    def test_every_managed_component_has_concrete_install_observation_and_workload_proofs(self):
        registry = platform.PARTS.REGISTRY
        installer = (Path(__file__).resolve().parents[1] / "scripts/install.sh").read_text(encoding="utf-8")
        for part, spec in registry.items():
            with self.subTest(part=part):
                platform.check_registration(part, spec)
                if platform.ENV_PIN.fullmatch(spec.pin):
                    self.assertIn("given " + spec.pin.split()[-1], installer, f"{part}: installer must read its pin")
                else:
                    self.assertTrue(callable(platform.INSTALLERS[spec.pin]))
                self.assertTrue(callable(platform.OBSERVERS[spec.observe]))
        future = registry["multus"]._replace(row="future-network")
        for spec, reason in (
            (future._replace(release=""), "release repository"),
            (future._replace(pin=""), "installer"),
            (future._replace(observe="guess"), "observer"),
            (future._replace(checks=()), "workload check"),
            (future._replace(checks=("homestead",)), "no functional rehearsal"),
            (future, "functional network probe"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                platform.check_registration("future-network", spec)

    def test_pressure_inventory_waits_for_missing_versions_without_combining_samples(self):
        expected = {"k3s": "v1.37.3+k3s1", "cdi": "v1.67.0", "kubevirt": "v1.10.0"}
        guest = Mock()
        def wait(what, probe, seconds):
            self.assertEqual(300, seconds)
            self.assertIn("kubevirt", probe())
            self.assertIn("cdi", probe())
            self.assertIs(probe(), True)
        guest.wait.side_effect = wait
        samples = [{"cdi": expected["cdi"]}, {"kubevirt": expected["kubevirt"]}, expected.copy()]
        with patch.object(platform, "inventory", side_effect=samples):
            self.assertIs(samples[-1], platform.pressure_inventory(guest, expected))

    def test_pressure_inventory_preserves_partial_conflicting_and_extra_versions(self):
        expected = {"k3s": "v1.37.3+k3s1", "cdi": "v1.67.0"}
        for seen in ({"k3s": expected["k3s"]}, {"cdi": "v1.66.1"}, expected | {"multus": "4.3.214"}):
            guest = Mock()
            def wait(what, probe, seconds):
                if seen == {"k3s": expected["k3s"]}:
                    self.assertIn("cdi", probe())
                    raise RuntimeError("deadline")
                self.assertIs(probe(), True)
            guest.wait.side_effect = wait
            with self.subTest(seen=seen), patch.object(platform, "inventory", return_value=seen) as read:
                self.assertEqual(seen, platform.pressure_inventory(guest, expected))
                read.assert_called_once_with(guest)

    def test_platform_input_pins_a_specific_stable_version(self):
        self.assertEqual("HS_MULTUS_VERSION=4.3.214", platform.pin("multus=4.3.214"))
        for value in ("unknown=v1.2.3", "cdi=latest", "kubevirt=v1.2.3;false",
                      "k3s=v1.2.3+rke2r1", "multus=4.3.214 extra", "macvtap=0.13.2", "cdi=1.67.0", "kubevirt=1.10.0",
                      "longhorn=1.13.0"):
            with self.assertRaises(ValueError, msg=value):
                platform.pin(value)

    def test_observed_multus_version_comes_from_the_deployed_chart(self):
        release = {"name": "multus", "info": {"status": "deployed"},
                   "chart": {"metadata": {"name": "rke2-multus", "version": "4.3.214", "appVersion": "4.3.2"}}}
        guest = Mock()
        def secret():
            packed = base64.b64encode(base64.b64encode(gzip.compress(json.dumps(release).encode()))).decode()
            guest.kubectl.return_value = json.dumps({"items": [{"data": {"release": packed}}]})
        secret()
        self.assertEqual("4.3.214", platform.observed(guest, "multus"))
        release["info"]["status"] = "failed"
        secret()
        self.assertEqual("", platform.observed(guest, "multus"))

    def test_multus_waits_for_a_new_sandbox_processed_by_the_cni(self):
        guest = Mock()
        annotation = "k8s.v1.cni.cncf.io/network-status"
        observations = iter([{}, {annotation: json.dumps([{"default": True, "ips": ["10.42.0.9"]}])}])
        attempts = iter([False, True])
        def kubectl(command, **kwargs):
            if "raw=/readyz" in command:
                return "ok"
            if "--for=create ds/multus" in command and not next(attempts):
                raise RuntimeError("connection refused")
            if command.startswith("get pod/multus-startup-probe"):
                return json.dumps({"metadata": {"annotations": next(observations)}})
        guest.kubectl.side_effect = kubectl
        def wait(what, probe, seconds, **kwargs):
            self.assertNotEqual(True, probe(), "the pre-Multus pod must not pass")
            self.assertTrue(probe())
        guest.wait.side_effect = wait
        platform._wait_multus(guest)
        commands = [call.args[0] for call in guest.kubectl.call_args_list]
        self.assertEqual(2, sum("--for=create ds/multus" in cmd for cmd in commands))
        self.assertIn("rollout status ds/multus", commands[4])
        self.assertEqual(2, sum(command.startswith("delete pod/multus-startup-probe") for command in commands))
        self.assertEqual(2, sum(command.startswith("apply -f") for command in commands))

    def test_multus_traffic_probe_requires_secondary_attachment_and_peer_reachability(self):
        guest = Mock()
        with patch.object(platform, "_wait_multus"), patch.object(platform, "_networks") as networks:
            networks.return_value = [{"name": "cbr0", "interface": "eth0", "default": True}]
            with self.assertRaisesRegex(ValueError, "did not report the requested secondary attachment"):
                platform._multus(guest)
            networks.return_value.append({"name": "default/smoke-secondary", "interface": "net1"})
            guest.kubectl.return_value = "5: net1    inet 198.18.0.4/24"
            platform._multus(guest)
        commands = [call.args[0] for call in guest.kubectl.call_args_list]
        self.assertTrue(any("ping -I net1 -c 3 -W 5 198.18.0.4" in cmd for cmd in commands))
        self.assertIn("pod/smoke-net-two", commands[-1])
        self.assertIn("Succeeded", commands[-1])

    def test_macvtap_needs_the_pinned_multus_chart_and_its_secondary_traffic(self):
        self.assertEqual("HS_MULTUS_VERSION=v4.3.118", platform.pin("macvtap=v0.13.2"))
        for success in (False, True):
            checked = []
            def network(guest, part):
                checked.append(part)
                if part == "multus" and not success:
                    raise RuntimeError("secondary peer unreachable")
            with patch.object(platform, "identify", return_value={"observed_version": "v4.3.118"}) as version, \
                 patch.object(platform, "network_check", side_effect=network):
                rows, guest = [], Mock()
                validation_vm.network_trial(rows, guest, "macvtap")
                version.assert_called_once_with(guest, "multus=v4.3.118")
            self.assertEqual("v4.3.118", rows[0]["observed_version"])
            self.assertEqual(success, rows[-1]["passed"])
            if success:
                self.assertEqual(["multus", "macvtap"], checked)
            else:
                self.assertEqual(["multus"], checked)
                self.assertTrue(rows[-1]["inconclusive"])
                self.assertEqual("multus", rows[-1]["blocked_by"])

    def test_diagnostic_bytes_and_timeout_do_not_change_workload_checks(self):
        guest = validation_vm.Guest(None, "key")
        def run(args, **kwargs):
            if "describe pods" in args[-1]:
                raise checks.subprocess.TimeoutExpired(args, 30)
            raw = b"pvc-first" if "jsonpath=" in args[-1] else b"partial \xeb"
            return Mock(stdout=raw.decode("utf-8", errors=kwargs["errors"]), returncode=0)
        with patch.object(validation_vm.subprocess, "run", side_effect=run):
            log = checks.recovery_diagnostics(guest, "smoke", {"rwo": {"verified":False}})
            self.assertIn(r"partial \xeb", log)
            self.assertIn("diagnostic timed out", log)
            self.assertIn("logs share-manager-pvc-first", log)
            self.assertIn('"verified": false', log)
            with self.assertRaises(UnicodeDecodeError):
                guest.ssh("dpkg-query")
            with self.assertRaises(checks.subprocess.TimeoutExpired):
                guest.kubectl("describe pods")

    def test_pressure_diagnostics_keep_the_manager_decision_for_the_original_volume(self):
        guest = Mock()
        guest.kubectl.side_effect = lambda cmd, **kwargs: "pvc-first" if "jsonpath=" in cmd else "controller state"
        data = checks.recovery_diagnostics(guest, "pressure", {})
        for text in ("nodes.longhorn.io -o yaml", "instancemanagers.longhorn.io -o yaml", "auto-salvage",
                     "logs -l app=pressure-rwo-reader -c check --previous",
                     "logs -l app=pressure-rwx-reader -c check --previous",
                     "logs -l app=longhorn-manager", "grep -F -- pvc-first"):
            self.assertIn(text, data)

    def kernel_pr_rows(self, workaround=False):
        rows = {name: {"check": name, "passed": True} for name in validation_vm.SMOKE_CHECKS}
        rows["install"]["checkout_image"] = "docker.io/library/homestead-validation:" + "a" * 40
        rows["vm"]["apparmor"] = {k: {"at": n, "value": "0" if workaround else "1"}
                                  for k, n in (("before", 100), ("after", 110))}
        for name in ("homestead", "unclean-restart"):
            rows[name].update(machine_id="a" * 32, test_environment={
                "kernel": "7.0.0-44-generic", "architecture": "x86_64", "os": "Ubuntu 26.04.1 LTS",
                "sysctls": {validation_vm.APPARMOR: "0" if workaround else "1"}})
        reboot = rows["unclean-restart"]
        reboot["marker_mismatch"] = False
        for key in ("before_restart", "volumes"):
            reboot[key] = {mode: {"verified": True, "reader": f"smoke-{mode}-reader",
                                  "detail": "original marker matched"} for mode in ("rwo", "rwx")}
        return rows

    def test_plain_and_workaround_require_all_normal_checks_and_original_files(self):
        for workaround in (False, True):
            rows = self.kernel_pr_rows(workaround)
            qualify = lambda: validation_vm.qualify_pr(list(rows.values()), workaround, "a" * 40)
            self.assertEqual("passed", qualify()["outcome"])
            for name in ("backup-restore", "volumes", "unclean-restart", "node-probe", "cdi-import"):
                with self.subTest(check=name, workaround=workaround):
                    rows[name]["passed"] = False
                    with self.assertRaisesRegex(ValueError, name):
                        qualify()
                    rows[name]["passed"] = True
            reboot = rows["unclean-restart"]
            reboot["marker_mismatch"] = True
            with self.assertRaisesRegex(ValueError, "incorrect file contents"):
                qualify()
            reboot["marker_mismatch"] = False
            for mode in ("rwo", "rwx"):
                reboot["volumes"][mode]["verified"] = False
                with self.assertRaisesRegex(ValueError, "original"):
                    qualify()
                reboot["volumes"][mode]["verified"] = True
            rows.pop("backup-restore")
            with self.assertRaisesRegex(ValueError, "missing"):
                qualify()

    def test_paired_qualification_observes_checkout_and_workaround_across_the_reboot(self):
        rows = self.kernel_pr_rows()
        def qualify(workaround=False, revision="a" * 40):
            return validation_vm.qualify_pr(list(rows.values()), workaround, revision)
        with self.assertRaisesRegex(ValueError, "AppArmor"):
            qualify(workaround=True)
        with self.assertRaisesRegex(ValueError, "checkout"):
            qualify(revision="b" * 40)
        rows["unclean-restart"]["test_environment"]["sysctls"][validation_vm.APPARMOR] = "0"
        with self.assertRaisesRegex(ValueError, "AppArmor"):
            qualify()
        rows["unclean-restart"]["machine_id"] = "b" * 32
        with self.assertRaisesRegex(ValueError, "identity"):
            qualify()

    def test_plain_48_denial_is_negative_evidence_and_never_a_kernel_pass(self):
        for kernel, workaround in (("7.0.0-48-generic",False), ("7.0.0-48-generic",True), ("7.0.0-49-generic",False)):
            rows = self.kernel_pr_rows(workaround)
            for name in ("homestead", "unclean-restart"):
                rows[name]["test_environment"]["kernel"] = kernel
            rows["console"].update(passed=False, blocked_by="vm")
            rows["vm"].update(passed=False, detail="the VM crashed: qemu:cpus_kick_thread: Permission denied")
            results = list(rows.values())
            if workaround or kernel != "7.0.0-48-generic":
                with self.assertRaisesRegex(ValueError, "VM"):
                    validation_vm.qualify_pr(results, workaround, "a"*40)
            else:
                self.assertEqual("known-negative", validation_vm.qualify_pr(results, False, "a"*40)["outcome"])
                self.assertFalse(rows["vm"]["passed"])

    def test_only_the_plain_kernel_can_reproduce_the_specific_recorded_qemu_failure(self):
        for workaround in (False, True):
            rows = self.kernel_pr_rows(workaround)
            qualify = lambda: validation_vm.qualify_pr(list(rows.values()), workaround, "a" * 40)
            rows["console"].update(passed=False, blocked_by="vm")
            rows["vm"].update(passed=False, detail="the VM crashed: failed to pull VM image")
            with self.assertRaisesRegex(ValueError, "VM"):
                qualify()
            rows["vm"]["detail"] = "the VM crashed: qemu:cpus_kick_thread: Permission denied"
            if workaround:
                with self.assertRaisesRegex(ValueError, "VM"):
                    qualify()
            else:
                self.assertEqual("known-negative", qualify()["outcome"])
                self.assertIs(rows["vm"]["passed"], False)

    def test_only_a_proven_later_homestead_fix_can_change_the_plain_negative_controls_setting(self):
        rows = self.kernel_pr_rows()
        rows["console"].update(passed=False, blocked_by="vm")
        rows["vm"].update(passed=False, detail="the VM crashed: qemu:cpus_kick_thread: Permission denied")
        reboot = rows["unclean-restart"]
        reboot["test_environment"]["sysctls"][validation_vm.APPARMOR] = "0"
        evidence = {"node": "node-1", "applied_at": 120, "observed_at": 190, "persistent": True, "result": "SET 1"}
        qualify = lambda: validation_vm.qualify_pr(list(rows.values()), False, "a" * 40)
        for bad in ({}, {"applied_at": 99}, {"result": "KEPT 0"}, {"persistent": False}, {"observed_at": 109}):
            reboot["apparmor_remediation"] = evidence | bad if bad else {}
            with self.assertRaisesRegex(ValueError, "AppArmor repair"):
                qualify()
        reboot["apparmor_remediation"] = evidence
        self.assertEqual("known-negative", qualify()["outcome"])
        rows["vm"]["apparmor"]["after"]["value"] = "0"
        with self.assertRaisesRegex(ValueError, "exercising the VM"):
            qualify()
        rows["vm"]["apparmor"]["after"]["value"] = "1"
        rows["vm"]["passed"] = rows["console"]["passed"] = True
        with self.assertRaisesRegex(ValueError, "AppArmor setting must match"):
            qualify()

    def test_transient_api_loss_must_recover_before_the_actual_console_can_pass(self):
        guest = Mock(rke2=False)
        guest.kubectl.side_effect = ["unavailable", "ok", RuntimeError("connection refused"), "ok", json.dumps({"items": []}),
                                     "ok", json.dumps({"items": [{"status":{"phase":"Deployed","observedKubeVirtVersion":"v1.10.0"}}]})]
        def wait(what, probe, limit, **_):
            self.assertEqual(360 if "KubeVirt" in what else 1200, limit)
            if "KubeVirt" in what:
                for _ in range(3):
                    self.assertIsNot(probe(), True)
                    guest.ssh.assert_not_called()
            self.assertIs(probe(), True)
        guest.wait.side_effect = wait
        checks.console(guest)
        self.assertIn("virtctl-v1.10.0", guest.ssh.call_args_list[0].args[0])
        self.assertIn("assword:", guest.ssh.call_args_list[-1].args[0])

    def test_slow_boot_is_retried_but_never_counts_as_console_input(self):
        guest = validation_vm.Guest(None, None)
        discovery = json.dumps({"items":[{"status":{"phase":"Deployed","observedKubeVirtVersion":"v1.10.0"}}]})
        with patch.object(guest, "kubectl", side_effect=["ok", discovery]), \
                patch.object(guest, "ssh", side_effect=["", RuntimeError("booting PCI"), ""]) as ssh, \
                patch.object(validation_vm.time, "sleep"), \
                patch.object(validation_vm.time, "time", side_effect=[0, 0, 0, 0, 480]):
            checks.console(guest)
        self.assertEqual(ssh.call_count, 3)
        script = ssh.call_args.args[0]
        self.assertIn("set timeout 360", script)
        self.assertLess(script.index("smoke-probe"), script.index("assword:"))
        self.assertGreater(ssh.call_args.kwargs["timeout"], 480)

    def test_an_unready_api_cannot_pass_the_console_check(self):
        guest = validation_vm.Guest(None, None)
        with patch.object(guest, "kubectl", side_effect=RuntimeError("readyz check failed")), \
                patch.object(guest, "ssh") as console, patch.object(validation_vm.time, "sleep"), \
                patch.object(validation_vm.time, "time", side_effect=[0, 0, 181, 361]), \
                self.assertRaisesRegex(RuntimeError, "within 6 minutes.*readyz check failed"):
            checks.console(guest)
        console.assert_not_called()

    def test_readiness_never_substitutes_for_the_write_and_permanent_errors_fail(self):
        guest = Mock()
        guest.kubectl.return_value = "ok"
        action = Mock(side_effect=[RuntimeError("the server is currently unable to handle the request"), True])
        def wait(_what, probe, limit, **_):
            self.assertEqual(180, limit)
            self.assertIsNot(probe(), True)
            self.assertIs(probe(), True)
        guest.wait.side_effect = wait
        checks.wait_ready_api(guest, "backup secret", action)
        self.assertEqual(2, action.call_count)
        with self.assertRaisesRegex(ValueError, "Forbidden"):
            checks.wait_ready_api(guest, "backup secret", Mock(side_effect=RuntimeError("Forbidden")))

    def test_only_the_pr_validator_skips_the_dedicated_pressure_guest(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        for pr, expected in ((True, ["smoke"]), (False, ["smoke", "pressure"])):
            with self.subTest(pr=pr), tempfile.TemporaryDirectory() as tmp:
                guest = Mock()
                guest.kubectl.return_value = ""
                with patch.object(validation_vm, "fresh_guest", return_value=nullcontext(guest)) as guests, \
                     patch.object(validation_vm, "configure_install"), patch.object(validation_vm, "smoke"), \
                     patch.object(validation_vm, "observe_pr_guest", return_value={}), \
                     patch.object(validation_vm, "restart") as restarts, patch.object(checks, "recovery_diagnostics", return_value=""):
                    validation_vm.run(SimpleNamespace(work=tmp, checkout=False, pr_qualification=pr, sysctl=[], platform=""))
                self.assertEqual(expected, [call.args[2] for call in guests.call_args_list])
                self.assertEqual(expected, [call.args[2] for call in restarts.call_args_list])

    def test_manual_and_candidate_results_need_a_full_unassisted_pressure_restart(self):
        rows = self.kernel_pr_rows()
        self.assertFalse(validation_vm.native_passed(list(rows.values())))
        for name in ("pressure-install", "pressure-homestead", "disk-pressure-restart"):
            rows[name] = {"check": name, "passed": True}
        pressure = rows["disk-pressure-restart"]
        for field in ("before_restart", "volumes"):
            pressure[field] = {mode: {"reader": f"pressure-{mode}-reader", "verified": True, "detail": "original marker matched"}
                               for mode in ("rwo", "rwx")}
        self.assertTrue(validation_vm.native_passed(list(rows.values())))
        for name in ("unclean-restart", "disk-pressure-restart"):
            for field in ("before_restart", "volumes"):
                for mode in ("rwo", "rwx"):
                    value = rows[name][field][mode]
                    value["verified"] = False
                    self.assertFalse(validation_vm.native_passed(list(rows.values())))
                    value["verified"] = True
        pressure.update(passed=False, after_pressure_released={"volumes": pressure["volumes"]})
        self.assertFalse(validation_vm.native_passed(list(rows.values())))

    def test_checkout_qualification_keeps_failed_native_report_and_never_runs_in_canonical_workflows(self):
        rows = self.kernel_pr_rows()
        rows["vm"].update(passed=False, detail="the VM crashed: qemu:cpus_kick_thread: Permission denied")
        rows["console"].update(passed=False, blocked_by="vm")
        all_rows = list(rows.values())
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            summary = directory / "summary.md"
            args = ["validation_vm.py", "--checkout", "--pr-qualification"]
            with patch.object(sys, "argv", args), patch.object(validation_vm, "run", return_value=(all_rows, directory)) as run, \
                 patch("builtins.print"), patch.dict(os.environ, GITHUB_SHA="a" * 40, GITHUB_STEP_SUMMARY=str(summary)):
                for event in ("workflow_dispatch", "schedule"):
                    with patch.dict(os.environ, GITHUB_EVENT_NAME=event), self.assertRaises(SystemExit) as exit_:
                        validation_vm.main()
                    self.assertEqual(2, exit_.exception.code)
                run.assert_not_called()
                with patch.dict(os.environ, GITHUB_EVENT_NAME="pull_request"), self.assertRaises(SystemExit) as exit_:
                    validation_vm.main()
                self.assertEqual(0, exit_.exception.code)
                report = json.loads((directory / "results.json").read_text())
                self.assertIs(report["passed"], False)
                self.assertEqual("known-negative", report["pr_qualification"]["outcome"])
                self.assertIn("Ordinary kernel checks: failed", summary.read_text())
                self.assertIn("tests the validator only", summary.read_text())
                self.assertEqual("pr-validator-smoke", report["scope"])
                for row in all_rows:
                    row["passed"] = True
                with patch.object(sys, "argv", ["validation_vm.py"]), self.assertRaises(SystemExit) as exit_:
                    validation_vm.main()
                self.assertEqual(1, exit_.exception.code)
                native = json.loads((directory / "results.json").read_text())
                self.assertNotIn("pr_qualification", native)
                self.assertIs(native["passed"], False, "ordinary-only results must never qualify a released kernel")

    def test_reader_image_runs_without_volumes_on_every_guest_before_seeding(self):
        guest = Mock()
        hosts = ["node-1", "node-2", "node-3"]
        with patch.object(checks, "resource") as create, patch.object(checks, "wait_for") as wait:
            checks.prepare_readers(guest, [{"name": n} for n in hosts])
        pods = [call.args[1] for call in create.call_args_list]
        self.assertEqual([pod["spec"]["nodeName"] for pod in pods], hosts)
        for pod, call in zip(pods, wait.call_args_list, strict=True):
            self.assertNotIn("volumes", pod["spec"])
            self.assertEqual(pod["spec"]["containers"][0]["image"], checks.READER_IMAGE)
            self.assertEqual(call.args[1:], ("pod/" + pod["metadata"]["name"], "status.phase", "Succeeded"))
        guest.kubectl.assert_called_once_with("delete pod prepare-reader-0 prepare-reader-1 prepare-reader-2 --wait=true")
        with patch.object(checks, "resource"), patch.object(checks, "wait_for", side_effect=RuntimeError("unavailable")):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                checks.prepare_readers(guest, [{"name": hosts[0]}])

    def test_original_writer_detaches_before_readers_start(self):
        guest = Mock()
        guest.kubectl.side_effect = lambda cmd, **_: "pvc-a" if "get pvc smoke-rwo" in cmd else "pvc-b"
        with patch.object(checks, "read_holders") as read:
            checks.seed(guest, "test")
        commands = [c.args[0] for c in guest.kubectl.call_args_list]
        deleted = next(i for i,c in enumerate(commands) if c.startswith("delete pod smoke-seed"))
        self.assertTrue(any("wait pod/smoke-seed " in c and "=Succeeded" in c and "--timeout=1200s" in c
                            for c in commands[:deleted]))
        reader = next(i for i,c in enumerate(commands) if "smoke-rwo-reader" in c)
        for pv in ("pvc-a", "pvc-b"):
            wait = next(i for i,c in enumerate(commands) if f"volumes.longhorn.io/{pv}" in c and "=detached" in c)
            self.assertTrue(deleted < wait < reader)
        read.assert_called_once_with(guest, "test", "smoke")

    def test_reader_mounts_original_claims_read_only_and_compares_each_marker(self):
        guest = Mock()
        checks.read_markers(guest, "one", checks.CLAIMS, ["first", "second"])
        apply = guest.kubectl.call_args_list[0].args[0]
        spec = json.loads(apply.splitlines()[1])["spec"]
        self.assertEqual([v["persistentVolumeClaim"]["claimName"] for v in spec["volumes"]], checks.CLAIMS)
        self.assertTrue(all(m["readOnly"] for m in spec["containers"][0]["volumeMounts"]))
        shell = spec["containers"][0]["command"][-1]
        self.assertIn('test "$(cat /mnt/0/mark)" = first', shell)
        self.assertIn('test "$(cat /mnt/1/mark)" = second', shell)

    def test_independent_readers_keep_the_other_volumes_result_on_a_mount_failure(self):
        guest = Mock()
        evidence = {}

        def once(what, probe, timeout):
            self.assertIsNot(probe(), True)
            self.assertTrue(evidence["rwx"]["verified"])
            self.assertFalse(evidence["rwo"]["verified"])
            self.assertIs(probe(), True)

        guest.wait.side_effect = once
        guest.kubectl.side_effect = [RuntimeError("RWO attach pending"), "original-1\n", "original-0\n"]
        checks.read_holders(guest, "original", "pressure", evidence)
        self.assertEqual([c.args[0] for c in guest.kubectl.call_args_list], [
            "exec deployment/pressure-rwo-reader -- cat /mnt/0/mark",
            "exec deployment/pressure-rwx-reader -- cat /mnt/0/mark",
            "exec deployment/pressure-rwo-reader -- cat /mnt/0/mark",
        ])

    def test_a_different_marker_cannot_pass(self):
        guest = Mock()
        evidence = {}
        guest.wait.side_effect = lambda _, probe, timeout: self.assertIsNot(probe(), True)
        guest.kubectl.side_effect = ["another-0", "original-1"]
        checks.read_holders(guest, "original", "smoke", evidence)
        self.assertFalse(evidence["rwo"]["verified"])
        self.assertTrue(evidence["rwx"]["verified"])

    def test_wrong_contents_cannot_be_overwritten_by_a_retry_without_a_control(self):
        guest, evidence = Mock(), {}
        def twice(what, probe, timeout):
            self.assertIsNot(probe(), True)
            self.assertIsNot(probe(), True)
        guest.wait.side_effect = twice
        guest.kubectl.side_effect = ["different-0", "original-1", "original-0"]
        checks.read_holders(guest, "original", "edge", evidence)
        self.assertEqual("marker contents differ", evidence["rwo"]["detail"])
        self.assertEqual(2, guest.kubectl.call_count)

    def test_reboot_requires_longhorn_to_report_disk_pressure(self):
        guest = Mock()
        guest.wait.side_effect = lambda what, check, timeout: self.assertTrue(check())
        guest.kubectl.side_effect = ["25", "", json.dumps({"items": [{"status": {"diskStatus": {
            "one": {"conditions": [{"type": "Schedulable", "status": "False", "reason": "DiskPressure"}]}}}}]})]
        self.assertEqual("25", checks.pressure(guest))

    def test_pressure_relief_observes_the_existing_files_after_a_guarded_setting_restore(self):
        guest = Mock()
        with patch.object(checks, "read_holders") as read, patch.object(checks.time, "monotonic", side_effect=[100, 107.4]):
            result = checks.after_pressure(guest, "25", "original")
        args = guest.kubectl.call_args.args[0]
        self.assertIn('"op": "test", "path": "/value", "value": "99"', args)
        self.assertIn('"op": "replace", "path": "/value", "value": "25"', args)
        read.assert_called_once_with(guest, "original", "pressure", result["volumes"])
        self.assertEqual(8, result["elapsed_seconds"])
        self.assertEqual("25", result["restored_free_space_floor"])
        guest.kubectl.side_effect = RuntimeError("setting has changed")
        result = checks.after_pressure(guest, "25", "original")
        self.assertNotIn("restored_free_space_floor", result)
        self.assertNotIn("elapsed_seconds", result)
