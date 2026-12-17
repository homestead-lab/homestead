"""The checkout pressure control collects independent evidence from the disposable hosts."""
import json
import unittest
from unittest.mock import Mock, patch

from test_tested_combinations import FIXTURE, ci, runner

checks = runner.checks


def objects(mode, original_owner=True):
    pv, claim, uid = "pvc-" + mode, "claim-" + mode, "volume-" + mode
    owner = {"uid": uid if original_owner else "other-volume"}
    engine = {"kind": "Engine", "metadata": {"uid": "engine-" + mode, "ownerReferences": [owner]},
              "spec": {"volumeName": pv, "active": True, "salvageRequested": True},
              "status": {"replicaModeMap": None}}
    replica = {"kind": "Replica", "metadata": {"uid": "copy-" + mode, "name": pv + "-r-1", "ownerReferences": [owner]},
               "spec": {"volumeName": pv, "active": True, "nodeID": "node-1", "diskID": "disk-1",
                        "healthyAt": "before", "failedAt": "after"},
               "status": {"currentState": "stopped"}}
    return [{"metadata": {"uid": claim}, "spec": {"volumeName": pv}},
            {"metadata": {"uid": "pv-uid-" + mode}, "spec": {"claimRef": {"uid": claim},
                                                            "csi": {"driver": "driver.longhorn.io", "volumeHandle": pv}}},
            {"metadata": {"uid": uid}, "spec": {"numberOfReplicas": 1}, "status": {"state": "detached", "robustness": "faulted"}},
            {"items": [engine, replica]}]


class PressureCaptureTests(unittest.TestCase):
    def guest(self, owner=True):
        guest = Mock()
        guest.ssh.return_value = "node-1\nboot-id\n2026-12-11T14:49:00Z\n"
        values = {"auto-salvage": "true", "storage-minimal-available-percentage": "99"}
        settings = {"items": [{"metadata": {"name": k}, "value": v} for k, v in values.items()]}
        disk = {"diskUUID": "disk-1", "conditions": [{"type": "Ready", "status": "True"},
                {"type": "Schedulable", "status": "False", "reason": "DiskPressure"}]}
        nodes = {"items": [{"metadata": {"name": "node-1"}, "status": {"diskStatus": {"default": disk}}}]}
        logs = ('msg="Bringing up 0 replicas for auto-salvage" volume=pvc-rwo-unrelated\n'
                'msg="Bringing up 0 replicas for auto-salvage" volume=pvc-rwx\n')
        guest.kubectl.side_effect = [json.dumps(settings), json.dumps(nodes), logs,
                                     *map(json.dumps, objects("rwo", owner) + objects("rwx"))]
        return guest

    def test_disk_and_zero_candidate_observations_are_bound_to_current_boot_and_specific_volume(self):
        guest = self.guest()
        result = checks.pressure_snapshot(guest, blocked=True)
        self.assertEqual("99", result["floor"])
        self.assertTrue(result["auto_salvage"])
        self.assertEqual({"ready": True, "schedulable": False, "reason": "DiskPressure"}, result["nodes"]["node-1"]["disk-1"])
        self.assertEqual({"node-1": "boot-id"}, result["boots"])
        self.assertIn("--since-time=2026-12-11T14:49:00Z", guest.kubectl.call_args_list[2].args[0])
        self.assertFalse(result["volumes"]["rwo"]["zero_salvage"])
        saved = result["volumes"]["rwx"]
        self.assertTrue(saved["zero_salvage"])
        self.assertTrue(saved["salvage_requested"])
        self.assertEqual(("claim-rwx", "pvc-rwx", "volume-rwx", "engine-rwx"), tuple(saved[k] for k in ("pvc_uid", "pv", "uid", "engine_uid")))
        self.assertEqual("disk-1", saved["replicas"][0]["disk"])
        self.assertEqual("copy-rwx", saved["replicas"][0]["uid"])

    def test_an_unrelated_longhorn_engine_or_copy_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "different volume"):
            checks.pressure_snapshot(self.guest(owner=False), blocked=True)

    def test_reader_latches_changed_contents_even_if_its_last_probe_only_reports_an_unavailable_mount(self):
        guest, control = Mock(), {"marker_mismatch": False}
        guest.kubectl.side_effect = ["other-0", "marker-1", RuntimeError("unavailable")]
        def wait(what, read, seconds):
            self.assertEqual(600, seconds)
            self.assertNotEqual(True, read())
            self.assertNotEqual(True, read())
            raise RuntimeError("timed out")
        guest.wait.side_effect = wait
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            checks.read_holders(guest, "marker", "pressure", pressure_control=control)
        self.assertTrue(control["marker_mismatch"])

    def test_missing_file_on_a_running_reader_cannot_be_retried_into_a_pass(self):
        guest, control = Mock(), {}
        guest.kubectl.side_effect = ["original-0", RuntimeError("cat: can't open '/mnt/0/mark': No such file or directory"),
                                     "original-1"]
        def wait(_, probe, seconds):
            self.assertIn("No such file", probe())
            self.assertIn("No such file", probe())
        guest.wait.side_effect = wait
        checks.read_holders(guest, "original", "pressure", pressure_control=control)
        self.assertTrue(control["marker_mismatch"])
        self.assertEqual(2, guest.kubectl.call_count)

    def test_only_the_post_boot_marker_failure_records_elapsed_time_and_blocked_snapshot(self):
        guest, control = Mock(), {}
        guest.ssh.return_value = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        with patch.object(checks, "seed"), patch.object(checks, "pressure", return_value="25"), \
                patch.object(checks, "pressure_snapshot", side_effect=["before", "blocked"]) as observe, \
                patch.object(checks, "read_holders", side_effect=[None, RuntimeError("timed out")]), \
                patch.object(runner.vm.time, "monotonic", side_effect=[2000, 2602.3]), self.assertRaisesRegex(RuntimeError, "timed out"):
            runner.vm.restart(guest, "marker", "pressure", {}, {}, {"pressure_control": control})
        self.assertEqual({"before": "before", "blocked": "blocked", "original_floor": "25", "marker_wait_seconds": 602,
                          "marker_mismatch": False}, control)
        self.assertTrue(observe.call_args.kwargs["blocked"])
        self.assertIn("sysrq-trigger", guest.ssh.call_args.args[0])

    def test_qualification_refuses_a_release_build_before_install(self):
        with self.assertRaisesRegex(ValueError, "checkout build"):
            runner.run({}, "fresh", None, qualification=True)

    def test_failed_release_restores_floor_before_waiting_for_upgrade_files(self):
        self._failed_restart({})

    def test_failed_control_records_target_identity_and_leaves_under_pressure_upgrade_files_unverified(self):
        self._failed_restart({"pressure_control": {}})

    def _failed_restart(self, fixture):
        trial = ci.proof_trial(FIXTURE)
        row = {}
        def reboot(guest, marker, prefix, after, before, state):
            if "pressure_control" in state:
                state["pressure_control"]["blocked"] = {"floor": "99"}
            raise RuntimeError("original markers unavailable after the power cut")
        with patch.object(runner.vm, "install"), patch.object(runner, "wait_for_deployment"), \
                patch.object(runner, "verify_stack", side_effect=lambda g, desired: desired), \
                patch.object(runner, "kernel_packages", return_value={"single-node": "44.44"}), \
                patch.object(checks, "seed"), patch.object(checks, "read_holders") as read, \
                patch.object(runner, "apply_upgrade"), patch.object(runner.vm, "restart", side_effect=reboot):
            runner.run_guest(Mock(), trial, "upgrade", "pressure", row, "package", ("checkout", None), fixture=fixture)
        self.assertEqual(2, read.call_count)
        self.assertIn("before_upgrade", row)
        self.assertIn("after_upgrade", row)
        self.assertNotIn("after_upgrade_restart", row)
        self.assertNotIn("after_upgrade_relief", row)
        self.assertFalse(row["checks"][0]["passed"])
        self.assertEqual(trial["target"], row["after_restart"])
        self.assertEqual({"single-node": "44.44"}, row["kernel_packages"]["after_restart"])
