"""The normal review, durable Jobs loop and rollout, without a browser."""
import copy
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_image_update_capacity as fixtures
import homestead_host_access as access
import homestead_image_queue as queue
import homestead_operations as ops
import homestead_updates as updates


class QueueTests(unittest.TestCase):
    get = fixtures.ImageUpdateCapacityTests.get
    check = fixtures.ImageUpdateCapacityTests.check

    def setUp(self):
        fixtures.ImageUpdateCapacityTests.setUp(self)
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(ops, "DATA_DIR", tmp))
        self.addCleanup(ops._wake.clear)
        self.enterContext(patch.object(updates.CHECKS, "refresh_soon"))
        self.enterContext(patch.object(updates.ROLLOUTS, "_refresh_spares"))
        self.writes = []
        self.enterContext(patch.object(updates, "ksend", side_effect=self.put))
        self.other = copy.deepcopy(self.current)
        self.nodes[0]["allocatable"]["memory"] = "32Gi"
        self.nodes[0]["mem_cap_gb"] = 32
        self.other["metadata"].update(name="other", uid="dep-two")
        self.objects["/apis/apps/v1/namespaces/lab/deployments/other"] = self.other
        self.rows = []
        for name in ("shared", "other"):
            body = dict(self.body, name=name)
            preview = updates.preview_image_update(body)
            self.rows.append(dict(body, queue_review=preview["queue_review"], confirm_capacity=True))

    def put(self, method, path, dep):
        self.assertEqual("PUT", method)
        self.assertEqual("admin", access.role())
        self.writes.append(dep["metadata"]["name"])
        dep["metadata"]["generation"] += 1
        self.objects[path] = dep
        return dep

    def start(self, role="admin"):
        request = SimpleNamespace(body={"items": self.rows}, role=role)
        return updates.ROUTES["POST", "/api/image-updates/queue"][1](request)["operation"]

    def step(self):
        return ops.list_operations()[0]

    def test_leader_alone_advances_one_at_a_time_from_saved_state(self):
        job = self.start()
        self.assertTrue(job["cancellable"])
        self.assertEqual([], self.writes)
        self.assertEqual({"ns", "name", "phase"}, set(job["image_queue"][0]))
        self.assertNotIn("queue_review", json.dumps(ops.stored()))
        self.assertNotIn("example/main", json.dumps(ops.stored()))
        with self.assertRaisesRegex(ValueError, "running"):
            self.start()
        self.assertEqual("submitted", self.step()["image_queue"][0]["phase"])
        self.assertEqual("running", self.step()["status"])
        self.assertEqual(["shared"], self.writes)
        updates.ROLLOUTS.progress.return_value = {"phase": "ready", "ready": 1, "desired": 1}
        self.assertEqual(50, self.step()["progress"])
        self.assertEqual(["shared"], self.writes)
        with patch.object(queue.REVIEW, "valid", return_value=False):
            self.step()
        self.assertEqual(["shared", "other"], self.writes)
        final = self.step()
        self.assertEqual("succeeded", final["status"], final)
        self.assertEqual(["ready", "ready"], [r["phase"] for r in final["image_queue"]])

    def test_uncertain_write_is_observed_never_reissued(self):
        def lost(*args):
            self.put(*args)
            raise TimeoutError("lost response")
        updates.ksend.side_effect = lost
        self.start()
        self.step()
        updates.ROLLOUTS.progress.return_value = {"phase": "ready", "ready": 1}
        self.assertEqual("ready", self.step()["image_queue"][0]["phase"])
        self.assertEqual(["shared"], self.writes)

    def test_cancel_stops_remaining_updates_without_rollback(self):
        job = self.start()
        self.step()
        ops.cancel(job["id"])
        self.assertEqual("cancelled", self.step()["status"])
        self.assertEqual("not started", self.step()["image_queue"][1]["phase"])
        self.assertEqual(["shared"], self.writes)

    def test_replaced_rollout_cannot_advance(self):
        self.start()
        self.step()
        dep = self.objects["/apis/apps/v1/namespaces/lab/deployments/shared"]
        dep["metadata"]["generation"] += 1
        dep["spec"]["template"]["spec"]["containers"][0]["image"] = "different:latest"
        updates.ROLLOUTS.progress.return_value = {"phase": "ready"}
        self.assertEqual("failed", self.step()["status"])
        self.assertEqual(["shared"], self.writes)

    def test_metadata_bookkeeping_does_not_replace_the_rollout(self):
        self.start()
        self.step()
        dep = self.objects["/apis/apps/v1/namespaces/lab/deployments/shared"]
        dep["metadata"]["generation"] += 1
        dep["metadata"]["annotations"][updates.RAN] = "{}"
        updates.ROLLOUTS.progress.return_value = {"phase": "ready"}
        self.assertEqual("ready", self.step()["image_queue"][0]["phase"])

    def test_capacity_changes_stop_before_writing(self):
        self.start()
        self.nodes[0]["schedulable"] = False
        self.assertEqual("failed", self.step()["status"])
        self.assertFalse(self.writes)

    def test_closed_maintenance_window_stops_before_writing(self):
        self.start()
        with patch.object(updates, "enforce_update_policy", side_effect=PermissionError("Window closed")):
            self.assertIn("Window closed", self.step()["message"])
        self.assertFalse(self.writes)

    def test_operator_target_permissions_are_checked_again_in_the_worker(self):
        with patch.object(queue.KUBE, "require_workload_target") as guard:
            self.start("operator")
            self.assertEqual(2, guard.call_count)

            def refuse(*args):
                self.assertEqual("operator", access.role())
                raise access.Refused("Only administrators can change this app")

            guard.side_effect = refuse
            self.assertEqual("failed", self.step()["status"])
            self.assertFalse(self.writes)

    def test_approval_is_for_all_targets_before_any_write(self):
        with self.assertRaises(PermissionError):
            self.start("viewer")
        with patch.object(queue.REVIEW, "valid", return_value=False), self.assertRaises(ValueError):
            self.start()
        self.rows[1]["queue_review"] = self.rows[0]["queue_review"]
        with self.assertRaises(ValueError):
            self.start()
        self.rows[1] = self.rows[0]
        with self.assertRaises(ValueError):
            self.start()
        self.assertFalse(ops.stored())
        self.assertFalse(self.writes)

    def test_image_changed_after_review(self):
        self.start()
        self.digest = "sha256:" + "c" * 64
        self.assertEqual("failed", self.step()["status"])
        self.assertEqual([], self.writes)

    def test_failed_rollout_leaves_the_rest_for_review(self):
        self.start()
        self.step()
        updates.ROLLOUTS.progress.return_value = {"phase": "failed", "problems": ["Pull failed"]}
        job = self.step()
        self.assertIn("Pull failed", job["message"])
        self.assertEqual(["failed", "not started"], [r["phase"] for r in job["image_queue"]])
        self.assertEqual(["shared"], self.writes)
