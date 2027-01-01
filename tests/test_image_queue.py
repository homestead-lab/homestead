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

    def test_cleared_memory_warning_does_not_strand_second_app(self):
        self.nodes[0]["mem_used_gb"] = 26
        body = dict(self.body, name="other")
        high = updates.preview_image_update(body)
        self.assertTrue(any("host reserve" in w for w in high["capacity"]["warnings"]))
        self.rows[1]["queue_review"] = high["queue_review"]
        self.start()
        self.nodes[0]["mem_used_gb"] = 3
        self.step()
        updates.ROLLOUTS.progress.return_value = {"phase": "ready"}
        self.assertEqual(50, self.step()["progress"])
        self.assertEqual("submitted", self.step()["image_queue"][1]["phase"])
        self.assertEqual(["shared", "other"], self.writes)

    def test_persistent_memory_warning_waits_then_includes_app_in_review(self):
        self.start()
        self.nodes[0]["mem_used_gb"] = 26
        start = queue.time.time()
        with patch.object(queue.time, "time", return_value=start) as clock:
            job = self.step()
            self.assertEqual("running", job["status"])
            self.assertEqual("memory", job["image_queue"][0]["phase"])
            self.assertIn("a may reach 96.9%", job["message"])
            for elapsed in (30, 60):
                clock.return_value = start + elapsed
                self.assertEqual("running", self.step()["status"])
            clock.return_value = start + 90
            job = self.step()
        self.assertEqual("failed", job["status"])
        self.assertIn("Review remaining apps", job["message"])
        self.assertEqual(["not started", "not started"], [r["phase"] for r in job["image_queue"]])
        self.assertFalse(self.writes)

    def test_small_memory_spike_clears_and_queue_rechecks_before_one_write(self):
        import homestead_cluster_server as cluster
        self.enterContext(patch.dict(cluster.get_app_settings()["thresholds"]["memory"], critical=90))
        self.nodes[0].update(mem_cap_gb=15, mem_used_gb=13.2)
        resources = self.current["spec"]["template"]["spec"]["containers"][0]["resources"]
        resources["requests"]["memory"] = resources["limits"]["memory"] = "256Mi"
        self.rows[0]["queue_review"] = updates.preview_image_update(self.body)["queue_review"]
        self.start()
        self.nodes[0]["mem_used_gb"] = 13.3
        start = queue.time.time()
        with patch.object(queue.time, "time", return_value=start) as clock:
            job = self.step()
            self.assertIn("90.3%", job["message"])
            self.assertFalse(self.writes)
            self.nodes[0]["mem_used_gb"] = 13.2
            clock.return_value = start + 29
            with patch.object(updates.ROLLOUTS, "prepare_update") as lookup:
                self.assertEqual("memory", self.step()["image_queue"][0]["phase"])
                lookup.assert_not_called()
            clock.return_value = start + 30
            self.assertEqual("submitted", self.step()["image_queue"][0]["phase"])
            self.step()
        self.assertEqual(["shared"], self.writes)

    def test_changed_image_during_memory_wait_still_needs_approval(self):
        self.start()
        self.nodes[0]["mem_used_gb"] = 26
        self.assertEqual("memory", self.step()["image_queue"][0]["phase"])
        self.nodes[0]["mem_used_gb"] = 5
        self.digest = "sha256:" + "c" * 64
        with patch.object(queue.time, "time", return_value=queue.time.time() + 31):
            self.assertIn("image changed", self.step()["message"])
        self.assertFalse(self.writes)

    def test_cancel_during_memory_wait_keeps_all_unstarted_apps(self):
        job = self.start()
        self.nodes[0]["mem_used_gb"] = 26
        self.assertEqual("memory", self.step()["image_queue"][0]["phase"])
        ops.cancel(job["id"])
        self.assertEqual(["not started", "not started"], [r["phase"] for r in self.step()["image_queue"]])
        self.assertFalse(self.writes)

    def test_unavailable_metrics_require_review_immediately(self):
        self.start()
        self.nodes[0]["mem_metrics_available"] = False
        job = self.step()
        self.assertEqual("failed", job["status"])
        self.assertIn("a · live memory usage is unavailable", job["message"])
        self.assertFalse(self.writes)

    def test_live_reading_can_change_but_host_and_warning_threshold_stay_bound(self):
        def warnings(host, level, threshold):
            message = f"projected RAM reaches {level}% (warning at {threshold}%)"
            return queue._checks({"uid": "a", "settled": "b"}, {"warnings": [message],
                                  "candidates": [{"name": host, "warnings": [message]}]})["warnings"]
        initial = warnings("host1", 92.1, 90)
        self.assertEqual(initial, warnings("host1", 91, 90))
        self.assertNotEqual(initial, warnings("host2", 92.1, 90))
        self.assertNotEqual(initial, warnings("host1", 92.1, 85))

    def test_modified_warning_approval_rejected_at_admission(self):
        self.rows[1]["queue_review"]["checks"]["warnings"].append("added")
        with self.assertRaisesRegex(ValueError, "do not match"):
            self.start()
        self.assertFalse(ops.stored())

    def test_prior_release_ticket_still_requires_its_exact_review(self):
        import homestead_cluster_server as cluster
        _, capacity, context = cluster.image_update_capacity_plan(self.body, "update", preview=True)
        key = queue._key(context, capacity)
        self.rows[0]["queue_review"] = {"key": key, "token": queue.REVIEW.issue(self.body, {"image-queue": key})}
        self.start()
        self.assertEqual("submitted", self.step()["image_queue"][0]["phase"])
        self.assertEqual(["shared"], self.writes)

    def test_prior_release_preflight_failure_returns_unsubmitted_app_for_review(self):
        rows = [{"ns": "lab", "name": name, "phase": phase}
                for name, phase in [("first", "ready"), ("second", "failed"), ("third", "waiting")]]
        saved = {"kind": "image-queue", "status": "failed", "ref": {"items": rows},
                 "message": "lab/second · The app, image or capacity review changed. Review the update again."}
        job = ops._public(saved)
        self.assertIn("Review remaining apps", job["message"])
        self.assertEqual(["ready", "not started", "not started"], [r["phase"] for r in job["image_queue"]])
        rows[1]["started"] = 1
        self.assertEqual("failed", ops._public(saved)["image_queue"][1]["phase"])

    def test_changed_app_requires_new_approval(self):
        self.start()
        self.current["spec"]["replicas"] = 0
        self.assertIn("app configuration changed", self.step()["message"])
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
        job = self.step()
        self.assertEqual("failed", job["status"])
        self.assertIn("image changed", job["message"])
        self.assertEqual("not started", job["image_queue"][0]["phase"])
        self.assertEqual([], self.writes)

    def test_failed_rollout_leaves_the_rest_for_review(self):
        self.start()
        self.step()
        updates.ROLLOUTS.progress.return_value = {"phase": "failed", "problems": ["Pull failed"]}
        job = self.step()
        self.assertIn("Pull failed", job["message"])
        self.assertEqual(["failed", "not started"], [r["phase"] for r in job["image_queue"]])
        self.assertEqual(["shared"], self.writes)
