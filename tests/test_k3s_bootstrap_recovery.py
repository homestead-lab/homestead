"""Provisioning intent precedes writes; failed batches never destroy data."""
import copy
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_k3scluster as cluster
import homestead_operations as ops
from fakes.job_store import put, store_writes
import homestead_cancel as cancel
import homestead_vms as vms
import homestead_ipam as ipam


class BootstrapRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(ops, "DATA_DIR", self.tmp.name)
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(ops, "CLEANUPS", {"k3s-cluster"})
        patch.start()
        self.addCleanup(patch.stop)
        self.cfg = {"name": "test", "network": "default/lan", "servers": 1, "agents": 1,
                    "version_policy": "custom", "k3s_version": "v1.34.1+k3s1",
                    "addresses": ["192.0.2.20", "192.0.2.21"], "password": "test-private-password"}
        patch = mock.patch.object(cluster, "check", return_value="")
        patch.start()
        self.addCleanup(patch.stop)
        self.token = "test-private-join-token"
        self.prepared = cluster.prepare(self.cfg, self.token)
        self.created = []
        self.review = {"capacity_token": f"{int(time.time()) + 600}.test-batch-approval"}

    def send(self, method, path, body, **kw):
        value = copy.deepcopy(body)
        value["metadata"].update(uid=value["metadata"]["name"] + "-uid", resourceVersion="1")
        return value

    def create(self, cfg, send):
        item = ops.stored()[-1]
        self.assertEqual("provisioning", item["ref"]["phase"])
        self.assertEqual(cfg["name"], item["ref"]["attempted"])
        self.created.append(copy.deepcopy(cfg))
        vm = send("POST", "/apis/kubevirt.io/v1/namespaces/lab/virtualmachines", {
            "apiVersion": "kubevirt.io/v1", "kind": "VirtualMachine", "metadata": {"namespace": "lab", "name": cfg["name"]}})
        return {"vm_identity": vm["metadata"]}

    def commit(self, create_one=None, **kw):
        """The batch as the reviewed build sends it: approval and resource writer."""
        return cluster.commit(self.prepared, ops, create_one=create_one or self.create, review=self.review, send=self.send, **kw)

    def test_prepare_is_pure_deterministic_with_supplied_token_and_macs(self):
        cfg = {**self.cfg, "macs": {"test-server-1": "52:54:00:11:22:33"}}
        before = copy.deepcopy(cfg)
        a, b = cluster.prepare(cfg, self.token), cluster.prepare(cfg, self.token)
        self.assertEqual(a, b)
        self.assertEqual(before, cfg)
        self.assertEqual("52:54:00:11:22:33", a["configs"][0]["mac"])
        self.assertIn(self.token, a["configs"][1]["cloud_init"])
        self.assertEqual([], ops.stored())

    def test_invalid_version_address_and_resources_fail_before_any_job_or_vm(self):
        for change in ({"k3s_version": "v1.2.3;bad"}, {"addresses": ["not-an-ip", "192.0.2.21"]},
                       {"memory": "0Gi"}, {"cores": 0}, {"disk_gb": 0}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                cluster.prepare({**self.cfg, **change})
        self.assertEqual([], ops.stored())

    def test_job_exists_before_first_write_and_records_receipts_not_secrets(self):
        result = self.commit()
        self.assertEqual("running", result["status"])
        item = ops.stored()[-1]
        self.assertEqual("awaiting-ready", item["ref"]["phase"])
        self.assertEqual(2, len(item["ref"]["created"]))
        text = json.dumps(ops.stored())
        for private in (self.cfg["password"], self.token, "cloud_init", "#cloud-config"):
            self.assertNotIn(private, text)

    def test_failure_on_second_node_retains_first_and_uncertain_second(self):
        def create(cfg, send):
            if cfg["name"].endswith("agent-1"):
                raise RuntimeError(self.cfg["password"] + " " + self.token)
            return self.create(cfg, send)
        with mock.patch.object(vms, "delete") as delete:
            with self.assertRaisesRegex(ValueError, "The resources are kept") as error:
                self.commit(create)
            delete.assert_not_called()
        item = ops.stored()[-1]
        self.assertEqual("failed", item["status"])
        self.assertEqual("test-agent-1", item["ref"]["attempted"])
        self.assertEqual(1, len(item["ref"]["created"]))
        self.assertFalse(ops._public(item)["cleanable"], "a reviewed batch is recovered, never cleaned up")
        self.assertTrue(ops._public(item)["mutation_recovery"])
        self.assertTrue(ops._public(item)["tracking_only"])
        self.assertFalse(ops._public(item)["dismissible"])
        for private in (self.cfg["password"], self.token):
            self.assertNotIn(private, json.dumps(item) + str(error.exception))

    def test_missing_creation_identity_stops_before_next_vm(self):
        calls = []
        with self.assertRaisesRegex(ValueError, "Stopped at test-server-1"):
            self.commit(lambda cfg, send: calls.append(cfg["name"]) or {})
        self.assertEqual(["test-server-1"], calls)
        self.assertEqual("test-server-1", ops.stored()[-1]["ref"]["attempted"])

    def test_before_node_gate_stops_remaining_writes_without_cleanup(self):
        def gate(cfg, made):
            if made:
                self.assertEqual("test-server-1-uid", made[0]["identity"]["uid"])
                raise ValueError("fresh capacity no longer fits")
        with self.assertRaisesRegex(ValueError, "Stopped at test-agent-1"):
            self.commit(before_node=gate)
        self.assertEqual(1, len(self.created))
        self.assertEqual("", ops.stored()[-1]["ref"]["attempted"])

    def test_job_persistence_failure_prevents_vm_creation(self):
        with store_writes(ops, fail=OSError("full disk")):
            with self.assertRaises(OSError):
                self.commit()
        self.assertEqual([], self.created)

    def test_receipt_persistence_failure_never_automatically_replays_or_deletes(self):
        record = ops.record_phase
        def phase(*args, **kwargs):
            if kwargs.get("created"):
                raise OSError("full disk")
            return record(*args, **kwargs)
        with mock.patch.object(ops, "record_phase", side_effect=phase):
            with self.assertRaisesRegex(ValueError, "The resources are kept"):
                self.commit()
        self.assertEqual(1, len(self.created))
        self.assertEqual("test-server-1", ops.stored()[-1]["ref"]["attempted"])

    def test_active_batch_deduplicates_before_second_dispatch(self):
        self.commit()
        with self.assertRaisesRegex(ValueError, "already has job"):
            self.commit()
        # A fresh approval for the same batch (same namespace and name, other
        # VMs) is still refused while the first one runs: the same-batch rule.
        other = copy.deepcopy(self.prepared)
        for node, vm in zip(other["plan"]["nodes"], other["configs"]):
            node["name"] = vm["name"] = node["name"].replace("test-", "other-")
        with self.assertRaisesRegex(ValueError, "needs recovery|already running"):
            cluster.commit(other, ops, create_one=self.create, send=self.send,
                           review={"capacity_token": f"{int(time.time()) + 600}.another-approval"})
        self.assertEqual(2, len(self.created))
        self.assertEqual(1, len(ops.stored()))

    def test_history_limit_cannot_evict_active_intent_or_retained_failure(self):
        items = [{"id": "in-flight", "status": "running", "ref": {}},
                 {"id": "partial", "status": "failed", "ref": {"retain_resources": True}}]
        items += [{"id": str(i), "status": "succeeded", "ref": {}} for i in range(8)]
        with mock.patch.object(ops, "MAX_OPERATIONS", 3):
            put(ops, items)
        self.assertEqual(["in-flight", "partial", "5", "6", "7"], [row["id"] for row in ops.stored()])

    def test_provisioning_monitor_never_declares_success_or_replays_a_write(self):
        item = {"ref": {"phase": "provisioning", "nodes": self.prepared["plan"]["nodes"], "started": time.time()}, "progress": 4}
        with mock.patch.object(cluster, "kget") as read:
            self.assertEqual("running", cluster.status(item)[0])
            item["ref"]["started"] -= cluster.START_LIMIT + 1
            self.assertEqual("failed", cluster.status(item)[0])
            read.assert_not_called()

    def test_new_job_cancel_cannot_delete_resources_or_race_dispatch(self):
        item = {"ref": {"retain_resources": True, "phase": "provisioning"}}
        self.assertFalse(cancel.k3s_plan(item)["can"])
        with mock.patch.object(vms, "delete") as delete, mock.patch.object(ipam, "update") as forget:
            with self.assertRaises(ValueError):
                cancel.k3s_cancel(item, {})
            item["ref"]["phase"] = "awaiting-ready"
            self.assertEqual("forget", cancel.k3s_plan(item)["mode"])
            self.assertIn("are kept", cancel.k3s_cancel(item, {}))
            delete.assert_not_called()
            forget.assert_not_called()

    def test_readiness_never_accepts_replacement_vm_by_name(self):
        self.commit()
        item = ops.stored()[-1]
        with mock.patch.object(cluster, "kget", return_value={"metadata": {"uid": "replacing it"}}):
            status, _, message = cluster.status(item)
        self.assertEqual("failed", status)
        self.assertIn("replaced", message)


if __name__ == "__main__":
    unittest.main()
