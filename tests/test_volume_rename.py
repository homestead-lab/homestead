"""A PVC rename must survive lost replies while preserving the originally reviewed disk."""

import contextlib
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_volume_rename as R
from fakes.kube import Kube


def obj(name, spec, status=None, **meta):
    return {
        "metadata": {"name": name, "namespace": "lab", "uid": "uid-" + name, "resourceVersion": "1", **meta},
        "spec": spec,
        "status": status or {},
    }


class RenameFixture:
    def __init__(self):
        self.base = R.claim_paths("lab")
        self.dep = "/apis/apps/v1/namespaces/lab/deployments/smb"
        self.pv = "/api/v1/persistentvolumes/disk"
        self.cm = "/api/v1/namespaces/lab/configmaps/homestead-shares"
        self.src = self.base + "/old"
        self.dst = self.base + "/new"
        self.vol = R.LH + "/volumes/handle"
        seed = {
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
        self.api = Kube()
        kinds = (
            (self.src, "v1", "PersistentVolumeClaim", "lab"),
            (self.dep, "apps/v1", "Deployment", "lab"),
            (self.cm, "v1", "ConfigMap", "lab"),
            (self.pv, "v1", "PersistentVolume", None),
            (self.vol, "longhorn.io/v1beta2", "Volume", "longhorn-system"),
            (R.LH + "/volumeattachments/handle", "longhorn.io/v1beta2", "VolumeAttachment", "longhorn-system"),
        )
        for path, version, kind, namespace in kinds:
            row = seed[path]
            row.update(apiVersion=version, kind=kind)
            row["metadata"]["namespace"] = namespace
            assert self.api.add(row) == path
        rep = obj(
            "r",
            {"volumeName": "handle", "healthyAt": "2026-01-01", "active": True},
            namespace="longhorn-system",
            labels={"longhornvolume": "handle"},
        )
        self.api.add(dict(rep, apiVersion="longhorn.io/v1beta2", kind="Replica"))
        self.fail_after = None
        self.ops = type("Ops", (), {"checkpoint": lambda _, item: None})()

    def consumers(self, ns, claim):
        app = self.read(self.dep)
        if claim in R.mount_names(app["spec"]["template"]["spec"]):
            return [{"kind": "Deployment", "name": "smb"}]
        return []

    def read(self, path):
        return self.api("GET", path)

    def update_fields(self, path, section, **fields):
        row = self.read(path)
        row.setdefault(section, {}).update(fields)
        self.api.add(row)

    def send(self, method, path, body, ctype=None):
        # The common fake enforces Kubernetes write semantics. Model only the
        # controller reactions the claim handoff waits for.
        result = self.api(method, path, body, ctype)
        if method == "POST" and path == self.base:
            self.update_fields(self.dst, "status", phase="Pending")
        if method == "DELETE" and path == self.src:
            assert self.read(self.pv)["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
            assert self.api.object(self.dst)
            self.update_fields(self.pv, "status", phase="Released")
        if path == self.pv and self.read(path)["spec"]["claimRef"]["name"] == "new":
            assert not self.api.object(self.src)
            self.update_fields(path, "status", phase="Bound")
            self.update_fields(self.dst, "status", phase="Bound")
        if path == self.dep:
            app = self.read(path)
            count = app["spec"]["replicas"]
            self.update_fields(
                path,
                "status",
                readyReplicas=count,
                updatedReplicas=count,
                observedGeneration=app["metadata"]["generation"],
            )
            self.update_fields(self.vol, "status", state="attached" if count else "detached")
        if len(self.api.writes) == self.fail_after:
            raise TimeoutError("simulated lost response after the API applied the request")
        return result


class Rename(unittest.TestCase):
    def setUp(self):
        self.k = RenameFixture()
        self.enterContext(patch.object(R.RECLASS, "consumers", side_effect=lambda *args: self.k.consumers(*args)))
        self.enterContext(patch.object(R.SHARES, "CONFIGMAP", return_value="homestead-shares"))
        self.enterContext(patch.object(R.SHARES, "NAMESPACE", "lab"))
        self.enterContext(patch.object(R.SHARES, "SAMBA_NAME", "smb"))
        self.enterContext(patch.object(R.KUBE, "kget", side_effect=lambda path: self.k.read(path)))
        self.enterContext(patch.object(R.KUBE, "ksend", side_effect=lambda *a, **kw: self.k.send(*a, **kw)))
        self.enterContext(patch("homestead_deploy_server.copy_admission", return_value={"blocked": False}))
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
                self.k = RenameFixture()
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
                self.assertEqual(sum((m, p) == ("DELETE", self.k.src) for m, p, *_ in self.k.api.writes), 1)
                self.assertIsNone(self.k.api.object(self.k.src))
                self.assertEqual(
                    self.k.read(self.k.pv)["spec"]["claimRef"]["uid"], self.k.read(self.k.dst)["metadata"]["uid"]
                )
                self.assertEqual(self.k.read(self.k.pv)["spec"]["persistentVolumeReclaimPolicy"], "Delete")
                self.assertEqual(self.k.read(self.k.dst)["spec"]["volumeName"], "disk")
                self.assertEqual(self.k.read(self.k.dst)["metadata"]["labels"], {"team": "media"})
                self.assertEqual(self.k.read(self.k.dep)["spec"]["replicas"], 1)
                self.assertEqual(
                    self.k.read(self.k.dep)["spec"]["template"]["spec"]["volumes"][0]["persistentVolumeClaim"][
                        "claimName"
                    ],
                    "new",
                )
                self.assertEqual(
                    [r["pvc"] for r in json.loads(self.k.read(self.k.cm)["data"]["shares.json"])], ["new", "elsewhere"]
                )
                self.assertFalse(item["ref"]["retain_resources"])

    def test_stalled_handoff_times_out_with_data_and_recovery_record_retained(self):
        item = self.item()
        item["ref"]["phase_started"] = 10
        with patch.object(R.time, "time", return_value=11 + R.PHASE_TIMEOUT):
            state, _, message = R.resolve(item, self.k.read, self.k.send, self.k.ops, lambda *_: False)
        self.assertEqual(state, "failed")
        self.assertIn("resume", message)
        self.assertTrue(item["ref"]["retain_resources"])
        self.assertEqual(self.k.api.writes, [])

    def test_destination_collision_and_changed_source_refuse_before_any_deletion(self):
        self.k.api.add(dict(obj("new", {}), kind="PersistentVolumeClaim", apiVersion="v1"))
        with self.assertRaisesRegex(ValueError, "already in use"):
            self.item()
        self.k.api.discard(self.k.dst)
        item = self.item()
        self.k.update_fields(self.k.src, "metadata", uid="unrelated")
        with self.assertRaisesRegex(ValueError, "different claim"):
            self.tick(item)
        self.assertFalse(self.k.api.writes)

    def test_bad_names_and_manual_attachments_refuse_before_start(self):
        for bad in ("bad..name", "old.-name", "old.name-"):
            with self.assertRaises(ValueError):
                R.review({**self.body, "new_name": bad}, self.k.read, lambda *_: False)
        self.k.update_fields(
            R.LH + "/volumeattachments/handle", "spec", attachmentTickets={"manual": {"type": "longhorn-api"}}
        )
        with self.assertRaisesRegex(ValueError, "external attachments"):
            self.item()
        self.assertEqual(self.k.api.writes, [])

    def test_foreign_pv_binding_and_missing_retain_prevent_release(self):
        item = self.item()
        while item["ref"]["phase"] != "release":
            self.tick(item)
        self.k.update_fields(self.k.pv, "spec", persistentVolumeReclaimPolicy="Delete")
        with self.assertRaisesRegex(ValueError, "Retain"):
            self.tick(item)
        self.k.update_fields(self.k.pv, "spec", persistentVolumeReclaimPolicy="Retain")
        self.k.update_fields(self.k.pv, "spec", claimRef={"name": "old", "namespace": "lab", "uid": "other"})
        with self.assertRaisesRegex(ValueError, "another owner"):
            self.tick(item)
        self.assertIsNotNone(self.k.api.object(self.k.src))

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
            self.assertEqual(p["interrupted_shares"], ["archive", "music"])
            b = {**self.body, "token": p["token"], "acknowledge": True, "confirm": "lab/new"}
            self.assertEqual(call(b, "operator", True)["id"], "ok")
            with self.assertRaises(ValueError):
                call(b, "somebody else", True)
            with self.assertRaises(ValueError):
                call({**b, "confirm": "new"}, "operator", True)
            self.k.update_fields(self.k.dep, "spec", replicas=2)
            with self.assertRaises(ValueError):
                call(b, "operator", True)
