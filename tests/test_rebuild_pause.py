"""Reviewed changes to the per-volume retry target preserve complete replicas."""
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_rebuild_pause as pause


class RetryControls(unittest.TestCase):
    def setUp(self):
        self.volume = {"metadata":{"name":"data", "uid":"pv-uid", "resourceVersion":"8","annotations":{}},
            "spec":{"numberOfReplicas":2}, "status":{"state":"attached","robustness":"degraded","lastDegradedAt":"2026-12-01T09:00:00Z"}}
        self.engine = {"metadata":{"uid":"engine"}, "spec":{"volumeName":"data"},
            "status":{"currentState":"running","replicaModeMap":{"source":"RW","target":"WO"}}}
        self.replicas = {name: {"metadata":{"name":name,"uid":name+"-uid","resourceVersion":"2"},
            "spec":{"volumeName":"data","active":True,"healthyAt":"2026-01-01" if name == "source" else ""},
            "status":{"currentState":"running"}} for name in ("source","target")}
        self.sent = []

        for p in (patch.object(pause.REVIEW,"_key",return_value=b"test-review"),
                  patch.object(pause.FAILURES,"by_volume",return_value={"data":{"count":3}})):
            p.start(); self.addCleanup(p.stop)

    def read(self,path):
        if path.endswith("/volumes/data"): return copy.deepcopy(self.volume)
        if "/engines?" in path: return {"items":[copy.deepcopy(self.engine)]}
        self.assertIn("/replicas?",path)
        return {"items":copy.deepcopy(list(self.replicas.values()))}

    def send(self, method, path, body, **kwargs):
        self.assertEqual(("PATCH", pause.LH + "/volumes/data"), (method, path))
        metadata = self.volume["metadata"]
        self.assertEqual(metadata["resourceVersion"], body["metadata"]["resourceVersion"])
        metadata["resourceVersion"] = str(int(metadata["resourceVersion"]) + 1)
        marker = body["metadata"]["annotations"][pause.KEY]
        if marker is None:
            metadata["annotations"].pop(pause.KEY, None)
        else:
            metadata["annotations"][pause.KEY] = marker
        self.volume["spec"].update(body.get("spec", {}))
        self.sent.append(body)

    def review(self, action="pause"):
        cfg = {"volume": "data", "action": action}
        return {**cfg, "capacity_token": pause.preview(cfg, "admin", self.read)["capacity_token"]}

    def change(self, cfg):
        return pause.change(cfg, "admin", self.read, self.send)

    def between_attempts(self):
        self.replicas.pop("target")
        self.engine["status"]["replicaModeMap"].pop("target")

    def settle(self):
        pause.settle("data", self.read, self.send)

    def test_pause_between_attempts_and_resume_while_detached(self):
        self.between_attempts()
        self.change(self.review())
        self.assertEqual(2, pause.saved(self.volume)["desired"])
        self.assertEqual(1, self.volume["spec"]["numberOfReplicas"])
        self.volume["status"]["state"] = "detached"
        self.change(self.review("resume"))
        self.assertIsNone(pause.saved(self.volume))
        self.assertEqual(2, self.volume["spec"]["numberOfReplicas"])

    def test_active_target_is_kept_until_attempt_finishes(self):
        self.change(self.review())
        self.settle()
        self.assertTrue(pause.saved(self.volume)["pending"])
        self.assertEqual({"source", "target"}, set(self.replicas))
        self.assertEqual(1, len(self.sent))
        self.assertNotIn("spec", self.sent[0])
        self.between_attempts()
        self.settle()
        self.settle()
        self.assertEqual(2, len(self.sent))
        self.assertEqual({"numberOfReplicas": 1}, self.sent[1]["spec"])
        self.assertFalse(pause.saved(self.volume).get("pending"))
        self.change(self.review("resume"))
        self.assertEqual(2, self.volume["spec"]["numberOfReplicas"])

    def test_successful_rebuild_clears_request_and_keeps_both_copies(self):
        self.change(self.review())
        self.engine["status"]["replicaModeMap"]["target"] = "RW"
        self.replicas["target"]["spec"]["healthyAt"] = "2026-12-01"
        self.volume["status"]["robustness"] = "healthy"
        self.settle()
        self.assertIsNone(pause.saved(self.volume))
        self.assertEqual(2, self.volume["spec"]["numberOfReplicas"])
        self.assertTrue(all("spec" not in body for body in self.sent))

    def test_reused_write_only_target_can_finish_its_current_attempt(self):
        self.replicas["target"]["spec"]["lastHealthyAt"] = "2026-01-01"
        self.change(self.review())
        self.settle()
        self.assertTrue(pause.saved(self.volume)["pending"])
        self.assertEqual(2, self.volume["spec"]["numberOfReplicas"])

    def test_can_cancel_pending_pause(self):
        self.change(self.review())
        self.change(self.review("resume"))
        self.between_attempts()
        self.settle()
        self.assertIsNone(pause.saved(self.volume))
        self.assertTrue(all("spec" not in body for body in self.sent))

    def test_changed_source_engine_or_incident_cannot_reduce_count(self):
        self.change(self.review())
        self.between_attempts()
        for obj, key in [(self.replicas["source"]["metadata"], "uid"), (self.engine["metadata"], "uid"),
                         (self.volume["status"], "lastDegradedAt")]:
            with self.subTest(key=key), patch.dict(obj, {key: "different"}):
                self.settle()
                self.assertEqual(1, len(self.sent))

    def test_rejects_single_failure_or_unsafe_replica(self):
        with patch.object(pause.FAILURES, "by_volume", return_value={"data": {"count": 1}}), self.assertRaises(ValueError):
            self.review()
        with patch.dict(self.replicas["source"]["spec"], {"lastFailedAt": "2026-12-01"}), self.assertRaises(ValueError):
            self.review()
        self.assertEqual([], self.sent)

    def test_stale_review_or_wrong_actor_cannot_pause(self):
        cfg = self.review()
        with self.assertRaises(ValueError):
            pause.change(cfg, "other", self.read, self.send)
        self.replicas["target"]["metadata"]["uid"] = "other"
        with self.assertRaises(ValueError):
            self.change(cfg)
        self.assertEqual([], self.sent)

    def test_resume_rejects_changed_count_and_foreign_marker(self):
        self.change(self.review())
        cfg = self.review("resume")
        self.volume["spec"]["numberOfReplicas"] = 3
        with self.assertRaises(ValueError):
            self.change(cfg)
        for marker in ({"uid":"old","kept":1,"desired":2},{"uid":"pv-uid","kept":True,"desired":2}):
            self.volume["metadata"]["annotations"][pause.KEY] = json.dumps(marker)
            self.assertTrue(pause.summary(self.volume)["invalid"])
