"""A PVC rename must survive lost replies while preserving the originally reviewed disk."""

import contextlib
import copy
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_volume_rename as R


def obj(name, spec, status=None, **meta):
    return {
        "metadata": {"name": name, "namespace": "lab", "uid": "uid-" + name, "resourceVersion": "1", **meta},
        "spec": spec,
        "status": status or {},
    }


class Cluster:
    def __init__(self):
        self.base = R.claim_paths("lab")
        self.dep = "/apis/apps/v1/namespaces/lab/deployments/smb"
        self.pv = "/api/v1/persistentvolumes/disk"
        self.cm = "/api/v1/namespaces/lab/configmaps/homestead-shares"
        self.src = self.base + "/old"
        self.dst = self.base + "/new"
        self.vol = R.LH + "/volumes/handle"
        self.rows = {
            self.src: obj(
                "old",
                {"volumeName": "disk", "storageClassName": "lh", "resources": {"requests": {"storage": "40Gi"}}},
                {"phase": "Bound"},
                labels={"team": "media"},
            ),
            self.pv: obj(
                "disk",
                {
                    "persistentVolumeReclaimPolicy": "Delete",
                    "claimRef": {"name": "old", "namespace": "lab", "uid": "uid-old"},
                    "csi": {"driver": "driver.longhorn.io", "volumeHandle": "handle"},
                },
                {"phase": "Bound"},
            ),
            self.dep: obj(
                "smb",
                {
                    "replicas": 1,
                    "template": {
                        "spec": {"volumes": [{"name": "files", "persistentVolumeClaim": {"claimName": "old"}}]}
                    },
                },
                {"readyReplicas": 1, "updatedReplicas": 1},
                generation=1,
            ),
            self.vol: obj("handle", {"numberOfReplicas": 1}, {"state": "attached", "robustness": "healthy"}),
            R.LH + "/volumeattachments/handle": obj("handle", {"attachmentTickets": {}}),
            self.cm: {
                **obj("homestead-shares", {}),
                "data": {
                    "shares.json": json.dumps(
                        [{"name": "archive", "pvc": "old"}, {"name": "music", "pvc": "elsewhere"}]
                    )
                },
            },
        }
        self.rep = obj("r", {"volumeName": "handle", "healthyAt": "2026-01-01", "active": True})
        self.writes = []
        self.fail_after = None
        self.ops = type("Ops", (), {"checkpoint": lambda _, item: None})()

    def consumers(self, ns, claim):
        app = self.rows[self.dep]
        if claim in R.mount_names(app["spec"]["template"]["spec"]):
            return [{"kind": "Deployment", "name": "smb"}]
        return []

    def read(self, path):
        if path in self.rows:
            return copy.deepcopy(self.rows[path])
        if path.startswith(R.LH + "/replicas?"):
            return {"items": [copy.deepcopy(self.rep)]}
        if path == "/api/v1/persistentvolumes":
            return {"items": [copy.deepcopy(self.rows[self.pv])]}
        if path.endswith(("/pods", "/replicasets", "/jobs", "/horizontalpodautoscalers")):
            return {"items": []}
        raise urllib.error.HTTPError(path, 404, "Missing", {}, None)

    def send(self, method, path, body, ctype=None):
        self.writes.append((method, path))
        if method == "POST":
            assert path == self.base and self.dst not in self.rows
            meta = body["metadata"]
            self.rows[self.dst] = obj(
                "new",
                copy.deepcopy(body["spec"]),
                {"phase": "Pending"},
                labels=meta["labels"],
                annotations=meta["annotations"],
            )
        elif method == "DELETE":
            assert path == self.src and self.rows[self.pv]["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
            assert body["preconditions"] == R.JOURNAL.identity(self.rows[path])
            assert self.dst in self.rows
            del self.rows[path]
            self.rows[self.pv]["status"]["phase"] = "Released"
        else:

            def merge(target, changes):
                for k, v in changes.items():
                    if v is None:
                        target.pop(k, None)
                    elif isinstance(v, dict):
                        merge(target.setdefault(k, {}), v)
                    else:
                        target[k] = copy.deepcopy(v)

            o = self.rows[path]
            assert (
                o["metadata"]["uid"] == body["metadata"]["uid"]
                and o["metadata"]["resourceVersion"] == body["metadata"]["resourceVersion"]
            )
            merge(o, body)
            o["metadata"]["resourceVersion"] = str(int(o["metadata"]["resourceVersion"]) + 1)
            if path == self.pv and o["spec"]["claimRef"]["name"] == "new":
                assert self.src not in self.rows
                o["status"]["phase"] = self.rows[self.dst]["status"]["phase"] = "Bound"
            if path == self.dep:
                count = o["spec"]["replicas"]
                o["status"].update(readyReplicas=count, updatedReplicas=count, observedGeneration=1)
                self.rows[self.vol]["status"]["state"] = "attached" if count else "detached"
        if len(self.writes) == self.fail_after:
            raise TimeoutError("simulated lost response after the API applied the request")


class Rename(unittest.TestCase):
    def setUp(self):
        self.k = Cluster()
        self.enterContext(patch.object(R.RECLASS, "consumers", side_effect=lambda *args: self.k.consumers(*args)))
        self.enterContext(patch.object(R.SHARES, "CONFIGMAP", return_value="homestead-shares"))
        self.enterContext(patch.object(R.SHARES, "NAMESPACE", "lab"))
        self.body = {"namespace": "lab", "claim": "old", "new_name": "new"}

    def item(self):
        return {
            "id": "rename-job",
            "kind": R.KIND,
            "progress": 0,
            "ref": {
                **R.review(self.body, self.k.read, lambda n, c: False),
                "phase": "reserve",
                "retain_resources": True,
            },
        }

    def tick(self, item):
        return R.progress(item, self.k.read, self.k.send, self.k.ops.checkpoint, lambda n, c: False)

    def test_each_lost_response_resumes_without_changing_backing_or_other_shares(self):
        for lost in range(1, 10):
            with self.subTest(write=lost):
                self.k = Cluster()
                item = self.item()
                self.k.fail_after = lost
                for _ in range(25):
                    try:
                        result = self.tick(item)
                    except TimeoutError:
                        continue
                    if result[0] == "succeeded":
                        break
                self.assertEqual(result[0], "succeeded")
                self.assertEqual(self.k.writes.count(("DELETE", self.k.src)), 1)
                self.assertNotIn(self.k.src, self.k.rows)
                self.assertEqual(self.k.rows[self.k.pv]["spec"]["claimRef"]["uid"], "uid-new")
                self.assertEqual(self.k.rows[self.k.pv]["spec"]["persistentVolumeReclaimPolicy"], "Delete")
                self.assertEqual(self.k.rows[self.k.dst]["spec"]["volumeName"], "disk")
                self.assertEqual(self.k.rows[self.k.dst]["metadata"]["labels"], {"team": "media"})
                self.assertEqual(self.k.rows[self.k.dep]["spec"]["replicas"], 1)
                self.assertEqual(
                    self.k.rows[self.k.dep]["spec"]["template"]["spec"]["volumes"][0]["persistentVolumeClaim"][
                        "claimName"
                    ],
                    "new",
                )
                self.assertEqual(
                    [r["pvc"] for r in json.loads(self.k.rows[self.k.cm]["data"]["shares.json"])], ["new", "elsewhere"]
                )
                self.assertFalse(item["ref"]["retain_resources"])

    def test_destination_collision_and_changed_source_refuse_before_any_deletion(self):
        self.k.rows[self.k.dst] = obj("new", {})
        with self.assertRaisesRegex(ValueError, "already in use"):
            self.item()
        del self.k.rows[self.k.dst]
        item = self.item()
        self.k.rows[self.k.src]["metadata"]["uid"] = "unrelated"
        with self.assertRaisesRegex(ValueError, "different claim"):
            self.tick(item)
        self.assertFalse(self.k.writes)

    def test_bad_names_and_manual_attachments_refuse_before_start(self):
        for bad in ("bad..name", "old.-name", "old.name-"):
            with self.assertRaises(ValueError):
                R.review({**self.body, "new_name": bad}, self.k.read, lambda *_: False)
        self.k.rows[R.LH + "/volumeattachments/handle"]["spec"]["attachmentTickets"] = {
            "manual": {"type": "longhorn-api"}
        }
        with self.assertRaisesRegex(ValueError, "external attachments"):
            self.item()
        self.assertEqual(self.k.writes, [])

    def test_foreign_pv_binding_and_missing_retain_prevent_release(self):
        item = self.item()
        while item["ref"]["phase"] != "release":
            self.tick(item)
        self.k.rows[self.k.pv]["spec"]["persistentVolumeReclaimPolicy"] = "Delete"
        with self.assertRaisesRegex(ValueError, "Retain"):
            self.tick(item)
        self.k.rows[self.k.pv]["spec"]["persistentVolumeReclaimPolicy"] = "Retain"
        self.k.rows[self.k.pv]["spec"]["claimRef"]["uid"] = "other"
        with self.assertRaisesRegex(ValueError, "another owner"):
            self.tick(item)
        self.assertIn(self.k.src, self.k.rows)

    def test_review_binds_actor_and_rechecks_workload_shape(self):
        class Ops:
            transaction = staticmethod(contextlib.nullcontext)
            stored = staticmethod(lambda: [])
            start = staticmethod(lambda *a, **kw: {"id": "ok"})

        with patch.object(R.REVIEW, "_key", return_value=b"test"):

            def call(body, actor, apply):
                return R.start(body, actor, self.k.read, Ops, lambda n, c: False, apply)

            p = call(self.body, "operator", False)
            self.assertEqual(p["shares"], ["archive"])
            b = {**self.body, "token": p["token"], "acknowledge": True, "confirm": "lab/new"}
            self.assertEqual(call(b, "operator", True)["id"], "ok")
            with self.assertRaises(ValueError):
                call(b, "somebody else", True)
            with self.assertRaises(ValueError):
                call({**b, "confirm": "new"}, "operator", True)
            self.k.rows[self.k.dep]["spec"]["replicas"] = 2
            with self.assertRaises(ValueError):
                call(b, "operator", True)
