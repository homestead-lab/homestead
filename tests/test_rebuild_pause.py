"""The only removable replica is a reviewed write-only target that was never healthy."""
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
        self.after_patch = lambda: None
        for p in (patch.object(pause.REVIEW,"_key",return_value=b"test-review"),
                  patch.object(pause.FAILURES,"by_volume",return_value={"data":{"count":3}})):
            p.start(); self.addCleanup(p.stop)

    def read(self,path):
        if path.endswith("/volumes/data"): return copy.deepcopy(self.volume)
        if "/engines?" in path: return {"items":[copy.deepcopy(self.engine)]}
        self.assertIn("/replicas?",path)
        return {"items":copy.deepcopy(list(self.replicas.values()))}

    def send(self,method,path,body,**kwargs):
        self.sent.append((method,path))
        if method == "PATCH":
            self.assertEqual(self.volume["metadata"]["resourceVersion"],body["metadata"]["resourceVersion"])
            self.volume["metadata"]["annotations"].update(body["metadata"]["annotations"])
            self.volume["spec"].update(body["spec"])
            self.after_patch()
        else:
            self.assertEqual(("DELETE","target"), (method,path.split("/")[-1]))
            self.assertEqual({"uid":"target-uid","resourceVersion":"2"},body["preconditions"])
            self.replicas.pop("target")
            self.engine["status"]["replicaModeMap"].pop("target")

    def review(self,action="pause"):
        cfg = {"volume":"data","action":action}
        return {**cfg,"capacity_token":pause.preview(cfg,"admin",self.read)["capacity_token"]}

    def change(self,cfg):
        return pause.change(cfg,"admin",self.read,self.send)

    def test_pause_resume_preserve_source_and_saved_protection_target(self):
        self.change(self.review())
        self.assertEqual({"source"},set(self.replicas))
        self.assertEqual(2,pause.saved(self.volume)["desired"])
        self.assertEqual(1,self.volume["spec"]["numberOfReplicas"])
        self.volume["status"]["state"] = "detached"
        self.change(self.review("resume"))
        self.assertIsNone(pause.saved(self.volume))
        self.assertEqual(2,self.volume["spec"]["numberOfReplicas"])

    def test_cannot_pause_without_repeated_failures_or_when_a_target_was_healthy(self):
        with patch.object(pause.FAILURES,"by_volume",return_value={"data":{"count":1}}), self.assertRaises(ValueError):
            self.review()
        self.replicas["target"]["spec"]["lastHealthyAt"] = "2026-12-01"
        with self.assertRaises(ValueError): self.review()
        self.assertEqual([],self.sent)

    def test_promotion_or_replacement_after_review_never_deletes_replica(self):
        cfg = self.review()
        self.replicas["target"]["metadata"]["uid"] = "other"
        with self.assertRaises(ValueError): self.change(cfg)
        self.assertEqual([],self.sent)
        cfg = self.review()
        self.after_patch = lambda: self.replicas["source"]["metadata"].update(uid="different-source")
        with self.assertRaises(ValueError): self.change(cfg)
        self.assertEqual(["PATCH"], [method for method,_ in self.sent])
        self.assertEqual(2,pause.saved(self.volume)["desired"])
        self.after_patch = lambda: None
        self.replicas["target"]["metadata"]["uid"] = "target-uid"
        self.change(self.review())
        self.assertEqual(["PATCH","DELETE"],[method for method,_ in self.sent])

    def test_resume_rejects_changed_count_and_foreign_marker(self):
        self.change(self.review())
        cfg = self.review("resume")
        self.volume["spec"]["numberOfReplicas"] = 3
        with self.assertRaises(ValueError): self.change(cfg)
        for marker in ({"uid":"old","kept":1,"desired":2},{"uid":"pv-uid","kept":True,"desired":2}):
            self.volume["metadata"]["annotations"][pause.KEY] = json.dumps(marker)
            self.assertTrue(pause.summary(self.volume)["invalid"])

    def test_can_pause_between_attempts_without_deleting_any_replica(self):
        self.replicas.pop("target")
        self.engine["status"]["replicaModeMap"].pop("target")
        self.change(self.review())
        self.assertEqual(["PATCH"],[method for method,_ in self.sent])
