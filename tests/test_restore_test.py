import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

import homestead_kube as K
import homestead_names as NAMES
import homestead_changes as CHANGES
import homestead_host_access as HOSTACCESS
import homestead_operations as OPS
import homestead_restore_test as RT
from fakes.kube import Kube
from fakes.lhcap import hosts
from rebind import keep_bound

DEPLOYMENT = "/apis/apps/v1/namespaces/lab/deployments/paperless"


def deployment():
    return {"apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": "paperless", "namespace": "lab", "labels": {"app": "paperless"},
                         "annotations": {}, "generation": 1},
            "spec": {"template": {"metadata": {"labels": {"app": "paperless"},
                                               "annotations": {"k8s.v1.cni.cncf.io/networks": "default/lan"}},
                                  "spec": {
                "hostNetwork": True, "dnsPolicy": "ClusterFirstWithHostNet", "nodeName": "node2",
                "nodeSelector": {"gpu": "yes"}, "serviceAccountName": "paperless",
                "containers": [{"name": "app", "image": "example/paperless:2",
                                "ports": [{"containerPort": 8000, "hostPort": 8000}, {"containerPort": 53, "protocol": "UDP"}],
                                "resources": {"requests": {"cpu": "100m", "memory": "512Mi", "gpu.intel.com/i915": "1"},
                                              "limits": {"memory": "1Gi", "squat.ai/coral": "1"}}}],
                "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": "paperless-data"}},
                            {"name": "cache", "persistentVolumeClaim": {"claimName": "paperless-cache"}},
                            {"name": "media", "nfs": {"server": "192.0.2.5", "path": "/media"}},
                            {"name": "dev", "hostPath": {"path": "/dev/dri"}},
                            {"name": "conf", "configMap": {"name": "paperless-conf"}},
                            {"name": "env", "secret": {"secretName": "paperless-env"}}]}}}}



def claim(name, volume):
    return {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": name, "namespace": "lab"},
            "spec": {"volumeName": volume, "storageClassName": "longhorn"}}


def volume(name):
    return {"apiVersion": "v1", "kind": "PersistentVolume", "metadata": {"name": name},
            "spec": {"csi": {"driver": "driver.longhorn.io", "volumeHandle": name}}}


class Cluster:
    """What a restore test reads and writes, on the shared fake API (tests/fakes/kube.py)."""
    def __init__(self, case):
        # The shared fake runs the real write guards; the storage guard takes the
        # job store's lock, which lives under its DATA_DIR.
        case.enterContext(mock.patch.object(OPS, "DATA_DIR", case.enterContext(tempfile.TemporaryDirectory())))
        # No signed-in person on this thread, whatever an earlier test left behind: the write guards read who is asking.
        case.enterContext(mock.patch.object(HOSTACCESS, "role", lambda: None))
        case.enterContext(mock.patch.object(CHANGES.REQUEST, "user", None, create=True))
        # And no signing key for the change note, so no Deployment write carries a changedBy mark: with
        # the key bound by an earlier test it would, and the bodies these tests compare would differ.
        case.enterContext(mock.patch.object(CHANGES, "_author_key", mock.Mock(side_effect=OSError("no key"))))
        self.kube = case.enterContext(Kube(
            deployment(), claim("paperless-data", "pvc-data"), claim("paperless-cache", "pvc-cache"),
            volume("pvc-data"), volume("pvc-cache")))
        self.restored, self.restore_state = [], "succeeded"
        self.answer = {"ok": True, "port": 8000}

    @property
    def sent(self):
        return [(method, path, body) for method, path, body, _ in self.kube.writes]

    def set_pod(self, item, status):
        """The copy's pod, as Kubernetes keeps it: found by the label the test puts on it."""
        self.kube.add({"apiVersion": "v1", "kind": "Pod",
                       "metadata": {"name": "restore-test-pod", "namespace": "lab",
                                    "labels": {NAMES.key(RT.LABEL): item["id"]}},
                       "status": status})

    def change_deployment(self, change):
        found = self.kube.object(DEPLOYMENT)
        change(found)
        found["metadata"]["generation"] += 1
        # Kube.add preserves an object's resourceVersion when one is supplied.
        # A real Deployment spec update receives a new version and generation.
        found["metadata"].pop("resourceVersion", None)
        self.kube.add(found)

    def update_deployment_without_spec_change(self, change):
        found = self.kube.object(DEPLOYMENT)
        change(found)
        found["metadata"].pop("resourceVersion", None)
        self.kube.add(found)


class Base(unittest.TestCase):
    def setUp(self):
        self.c = Cluster(self)
        backups = {"pvc-data": [{"name": "backup-data-2", "restorable": True, "created": "2026-10-06", "volume_size_gb": 20},
                                {"name": "backup-data-1", "restorable": True, "created": "2026-10-01", "volume_size_gb": 20}],
                   "pvc-cache": [{"name": "backup-cache-1", "restorable": False}]}

        def restore(cfg):
            self.c.restored.append(cfg)
            self.c.kube.add({"apiVersion": "v1", "kind": "PersistentVolumeClaim",
                             "metadata": {"namespace": cfg["namespace"], "name": cfg["name"]}})
            return {"ok": True}
        for name in ("kget", "ksend"):
            self.addCleanup(setattr, RT, name, getattr(RT, name))
        keep_bound(self, RT)   # put back what RT.bind() sets
        RT.bind(K.kget, K.ksend, NAMES, lambda volume: backups.get(volume, []), restore,
                lambda item: (self.c.restore_state, 100 if self.c.restore_state == "succeeded" else 40, "restoring"),
                lambda: [], lambda: hosts(500, 300, 200), lambda target: self.c.answer, lambda: "lab")
        self.item = {"id": "abcdef0123456789abcdef", "progress": 0,
                     "ref": {"namespace": "lab", "name": "paperless", "phase": "plan"}}
        self.saves = 0

    def step(self, now):
        def checkpoint(item):
            self.saves += 1
        return RT.resolve(self.item, checkpoint, now=now)

    def ready_pod(self, ip="10.42.1.9"):
        self.c.set_pod(self.item, {"podIP": ip, "conditions": [{"type": "Ready", "status": "True"}]})


class PlanTests(Base):
    def test_newest_completed_backup_per_longhorn_volume(self):
        rows, without = RT.plan("lab", deployment())
        self.assertEqual([("paperless-data", "backup-data-2", 20)], [(r["claim"], r["backup"], r["size_gb"]) for r in rows])
        self.assertEqual([{"claim": "paperless-cache", "why": "no completed backup"}], without)

    def on_a_class_that_waits_for_its_app(self, *claims):
        self.c.kube.add({"apiVersion": "storage.k8s.io/v1", "kind": "StorageClass", "metadata": {"name": "late"},
                         "provisioner": "driver.longhorn.io", "volumeBindingMode": "WaitForFirstConsumer"})
        for name in claims:
            path = f"/api/v1/namespaces/lab/persistentvolumeclaims/{name}"
            K.ksend("PATCH", path, {"spec": {"storageClassName": "late"}}, ctype="application/merge-patch+json")

    def test_a_volume_on_a_class_a_restore_cannot_use_is_listed_as_not_tested(self):
        self.on_a_class_that_waits_for_its_app("paperless-data")
        rows, without = RT.plan("lab", deployment())
        self.assertEqual([], rows)
        reasons = {w["claim"]: w["why"] for w in without}
        self.assertIn("once an app mounts it", reasons["paperless-data"])
        self.assertNotIn("choose another", reasons["paperless-data"])

    def test_a_test_with_nothing_else_to_restore_ends_saying_why_and_restores_nothing(self):
        self.on_a_class_that_waits_for_its_app("paperless-data")
        status, _, message = self.step(10 ** 9)
        self.assertEqual("succeeded", status)
        self.assertIn("once an app mounts it", message)
        self.assertEqual([], self.c.restored)

    def test_room_at_each_volumes_copies(self):
        rows = [{"size_gb": 100, "storage_class": "longhorn"}]
        classes = {"longhorn": {"numberOfReplicas": "3"}}
        self.assertTrue(RT.room_for(rows, hosts(500, 150, 150), classes))
        self.assertFalse(RT.room_for(rows, hosts(500, 150, 100), classes), "120 GB needed at three copies")
        self.assertFalse(RT.room_for(rows * 5, hosts(500, 150, 150), classes), "and the whole test must fit")

    def test_room_only_on_the_disks_and_hosts_a_class_s_tags_allow(self):
        # #16-4: the restore goes to its class, so only its tagged disks count.
        rows = [{"size_gb": 100, "storage_class": "fast"}]
        cap = hosts(2000)
        cap["nodes"].append(hosts(50, disk_tags=["ssd"])["nodes"][0] | {"name": "node2"})
        self.assertFalse(RT.room_for(rows, cap, {"fast": {"numberOfReplicas": "1", "diskSelector": "ssd"}}))
        self.assertTrue(RT.room_for(rows, cap, {"fast": {"numberOfReplicas": "1"}}))
        self.assertFalse(RT.room_for(rows, cap, {"fast": {"numberOfReplicas": "1", "nodeSelector": "gpu"}}))
        self.assertFalse(RT.room_for(rows, hosts(500, 500, 500), {"fast": {"numberOfReplicas": "4"}}),
                         "four copies need four hosts")


class PickTests(Base):
    def w(me, **extra):
        row = {"ns": "lab", "name": "paperless", "claims": ["paperless-data"], "restore_tested": None}
        row.update(extra)
        return row

    def test_off_in_the_window_and_one_at_a_time(self):
        self.assertIsNone(RT.pick([self.w()], [], False, False, 10**9, {}))
        self.assertIsNone(RT.pick([self.w()], [], True, True, 10**9, {}))
        self.assertIsNone(RT.pick([self.w()], [{"kind": RT.KIND, "status": "running"}], True, False, 10**9, {}))
        self.assertEqual("paperless", RT.pick([self.w()], [], True, False, 10**9, {})["name"])

    def test_tested_this_month_waits(self):
        now = 10**9
        self.assertIsNone(RT.pick([self.w(restore_tested={"at": now - 86400})], [], True, False, now, {}))
        self.assertIsNotNone(RT.pick([self.w(restore_tested={"at": now - RT.EVERY - 1})], [], True, False, now, {}))

    def test_homesteads_own_and_shares_are_never_tested(self):
        for extra in ({"self": True}, {"homestead": "self"}, {"managed_smb": True}, {"platform": True}, {"claims": []}):
            with self.subTest(extra=extra):
                self.assertIsNone(RT.pick([self.w(**extra)], [], True, False, 10**9, {}))


class CopyTests(Base):
    def copy(self):
        rows = [{"claim": "paperless-data", "restored": "restore-test-abcdef0123-0"}]
        return RT.copy_of(deployment(), self.item, rows)

    def test_the_copy_cannot_touch_anything_real(self):
        dep = self.copy()
        spec = dep["spec"]["template"]["spec"]
        volumes = {v["name"]: v for v in spec["volumes"]}
        self.assertEqual({"claimName": "restore-test-abcdef0123-0"}, volumes["data"]["persistentVolumeClaim"])
        for name in ("cache", "media", "dev"):
            self.assertEqual({"name": name, "emptyDir": {}}, volumes[name], f"{name} is replaced by an empty volume")
        self.assertIn("configMap", volumes["conf"])
        self.assertIn("secret", volumes["env"])
        for key in ("hostNetwork", "nodeName", "nodeSelector"):
            self.assertNotIn(key, spec)
        self.assertEqual("ClusterFirst", spec["dnsPolicy"])
        self.assertIs(False, spec["automountServiceAccountToken"])
        container = spec["containers"][0]
        self.assertNotIn("hostPort", container["ports"][0])
        self.assertEqual({"cpu": "100m", "memory": "512Mi"}, container["resources"]["requests"])
        self.assertEqual({"memory": "1Gi"}, container["resources"]["limits"])

    def test_no_projected_service_account_token(self):
        dep = deployment()
        dep["spec"]["template"]["spec"]["volumes"] += [
            {"name": "token", "projected": {"sources": [{"serviceAccountToken": {"path": "token"}}]}},
            {"name": "mixed", "projected": {"sources": [{"serviceAccountToken": {"path": "t"}}, {"configMap": {"name": "c"}}]}}]
        volumes = {v["name"]: v for v in RT.copy_of(dep, self.item, [])["spec"]["template"]["spec"]["volumes"]}
        self.assertEqual({"name": "token", "emptyDir": {}}, volumes["token"])
        self.assertEqual([{"configMap": {"name": "c"}}], volumes["mixed"]["projected"]["sources"])
        self.assertFalse(RT.privileged(dep))
        dep["spec"]["template"]["spec"]["containers"][0]["securityContext"] = {"privileged": True}
        self.assertTrue(RT.privileged(dep))

    def test_no_service_selects_it_and_no_lan_attachment(self):
        dep = self.copy()
        labels = dep["spec"]["template"]["metadata"]["labels"]
        self.assertEqual({"homestead.io/restore-test": self.item["id"]}, labels, "not app=paperless")
        self.assertNotIn("annotations", dep["spec"]["template"]["metadata"])

    def test_the_fence_lets_in_only_homestead_and_out_only_dns(self):
        policy = RT.fence(self.item, "lab")["spec"]
        self.assertEqual(["Ingress", "Egress"], policy["policyTypes"])
        self.assertEqual({"app": "homestead"}, policy["ingress"][0]["from"][0]["podSelector"]["matchLabels"])
        self.assertEqual({53}, {p["port"] for p in policy["egress"][0]["ports"]})
        self.assertNotIn("to", policy["egress"][0])


class JobTests(Base):
    def approve_current_plan(self):
        dep = K.kget(DEPLOYMENT)
        self.item["ref"]["approved_plan"] = RT.approval_plan("lab", "paperless", dep)

    def test_status_and_label_writes_do_not_expire_an_approved_job(self):
        for change in (lambda dep: dep.setdefault("status", {}).update(readyReplicas=1),
                       lambda dep: dep["metadata"]["labels"].update(team="docs")):
            with self.subTest(change=change):
                self.approve_current_plan()
                before = self.c.kube.object(DEPLOYMENT)["metadata"]
                self.c.update_deployment_without_spec_change(change)
                after = self.c.kube.object(DEPLOYMENT)["metadata"]
                self.assertNotEqual(before["resourceVersion"], after["resourceVersion"])
                self.assertEqual(before["generation"], after["generation"])
                self.assertEqual("running", self.step(1000)[0])
                self.assertEqual(["backup-data-2"], [r["backup"] for r in self.c.restored])
                self.c.restored.clear()
                self.item["ref"] = {"namespace": "lab", "name": "paperless", "phase": "plan"}

    def test_legacy_resource_version_approval_is_rejected_before_restore(self):
        self.approve_current_plan()
        approved = self.item["ref"]["approved_plan"]["deployment"]
        approved["resourceVersion"] = self.c.kube.object(DEPLOYMENT)["metadata"]["resourceVersion"]
        approved.pop("generation")
        status, _, message = self.step(1000)
        self.assertEqual("failed", status)
        self.assertIn("changed after", message)
        self.assertEqual([], self.c.restored)

    def test_an_approved_job_refuses_a_changed_deployment_before_restoring(self):
        self.approve_current_plan()
        self.c.change_deployment(lambda dep: dep["spec"]["template"]["spec"]["containers"][0].update(
            image="example/changed:1"))
        status, _, message = self.step(1000)
        self.assertEqual("failed", status)
        self.assertIn("changed after", message)
        self.assertEqual([], self.c.restored)

    def test_an_approved_job_refuses_a_changed_deployment_before_copying(self):
        self.approve_current_plan()
        self.assertEqual("running", self.step(1000)[0])
        self.c.change_deployment(lambda dep: dep["spec"]["template"]["spec"]["containers"][0].update(
            image="example/changed:1"))
        status, _, message = self.step(1100)
        self.assertEqual("failed", status)
        self.assertIn("copy was not started", message)
        self.assertNotIn("/apis/apps/v1/namespaces/lab/deployments",
                         [p for m, p, _ in self.c.sent if m == "POST"])
        self.assertIn(("DELETE", "/api/v1/namespaces/lab/persistentvolumeclaims/restore-test-abcdef0123-0", None),
                      self.c.sent)

    def test_a_passing_test_cleans_up_and_records_on_the_app(self):
        self.assertEqual("running", self.step(1000)[0])
        self.assertEqual(["backup-data-2"], [r["backup"] for r in self.c.restored])
        self.assertEqual("restore-test-abcdef0123-0", self.c.restored[0]["name"])
        self.assertEqual(("running", 70), self.step(1100)[:2])
        created = [p for m, p, _ in self.c.sent if m == "POST"]
        self.assertEqual(["/apis/networking.k8s.io/v1/namespaces/lab/networkpolicies", "/apis/apps/v1/namespaces/lab/deployments"], created,
                         "the fence goes up before the copy")
        self.assertEqual("running", self.step(1110)[0])
        self.ready_pod()
        status, _, message = self.step(1200)
        self.assertEqual("succeeded", status)
        self.assertIn("answered on port 8000", message)
        self.assertIn("paperless-cache (no completed backup)", message)
        deleted = {p.rsplit("/", 1)[-1] for m, p, _ in self.c.sent if m == "DELETE"}
        self.assertEqual({"restore-test-abcdef0123", "restore-test-abcdef0123-0"}, deleted)
        patch = [b for m, p, b in self.c.sent if m == "PATCH"][-1]
        result = json.loads(patch["metadata"]["annotations"]["homestead.io/restore-tested"])
        self.assertTrue(result["ok"])

    def test_each_restore_is_followed_with_the_backup_it_restores(self):
        # The volume-restore resolver ends a restore Longhorn finished on fewer
        # copies only when it knows which backup this restore is of.
        asked = []
        RT.restore_status = lambda item: asked.append(item["ref"]) or ("running", 40, "restoring")
        self.assertEqual("running", self.step(1000)[0])
        self.assertEqual([{"namespace": "lab", "name": "restore-test-abcdef0123-0", "backup": "backup-data-2"}],
                         asked)

    def test_a_restore_that_fails_cleans_up_and_fails(self):
        self.c.restore_state = "failed"
        status, _, message = self.step(1000)
        self.assertEqual("failed", status)
        self.assertIn("did not restore", message)
        self.assertIn(("DELETE", "/api/v1/namespaces/lab/persistentvolumeclaims/restore-test-abcdef0123-0", None), self.c.sent)

    def test_a_copy_that_crashes_on_the_restored_data_fails(self):
        self.step(1000)
        self.step(1100)
        self.c.set_pod(self.item, {"containerStatuses": [{"name": "app", "state": {"waiting": {"reason": "CrashLoopBackOff"}}}]})
        self.assertEqual("running", self.step(1150)[0], "a crash loop gets a little time")
        status, _, message = self.step(1100 + 181)
        self.assertEqual("failed", status)
        self.assertIn("CrashLoopBackOff", message)
        result = json.loads([b for m, p, b in self.c.sent if m == "PATCH"][-1]["metadata"]["annotations"]["homestead.io/restore-tested"])
        self.assertFalse(result["ok"])

    def test_ready_but_silent_fails_after_a_while(self):
        self.step(1000)
        self.step(1100)
        self.ready_pod()
        self.c.answer = {"ok": False, "error": "connection refused"}
        self.assertEqual("running", self.step(1200)[0])
        status, _, message = self.step(1200 + RT.ANSWER_WAIT + 1)
        self.assertEqual("failed", status)
        self.assertIn("did not answer on 8000", message)

    def test_a_restart_before_the_copy_was_made_makes_it(self):
        self.step(1000)
        self.item["ref"].update(phase="checking", copy_at=1100, ports=[8000])
        self.step(1110)
        self.assertIn("/apis/apps/v1/namespaces/lab/deployments", [p for m, p, _ in self.c.sent if m == "POST"])

    def test_a_copy_an_admission_policy_refuses_fails_and_frees_its_disk(self):
        self.step(1000)
        self.c.kube.fail("/apis/apps/v1/namespaces/lab/deployments", 403, times=99, method="POST")
        status, _, message = self.step(1100)
        self.assertEqual("failed", status, "a refusal is final: the next test can run")
        self.assertIn("Kubernetes refused the test's copy of the app", message)
        self.assertIn(("DELETE", "/api/v1/namespaces/lab/persistentvolumeclaims/restore-test-abcdef0123-0", None), self.c.sent)
        self.assertIn(("DELETE", "/apis/networking.k8s.io/v1/namespaces/lab/networkpolicies/restore-test-abcdef0123", None), self.c.sent,
                      "the fence made before the refusal goes too")
        result = json.loads([b for m, p, b in self.c.sent if m == "PATCH"][-1]["metadata"]["annotations"]["homestead.io/restore-tested"])
        self.assertFalse(result["ok"])

    def test_a_copy_that_cannot_be_made_for_now_waits_only_until_the_deadline(self):
        self.step(1000)
        self.c.kube.fail("/apis/apps/v1/namespaces/lab/deployments", 503, times=99, method="POST")
        status, _, message = self.step(1100)
        self.assertEqual("running", status)
        self.assertIn("could not be made yet", message)
        self.assertEqual("running", self.step(1200)[0])
        status, _, message = self.step(1100 + RT.READY_WAIT + 1)
        self.assertEqual("failed", status)
        self.assertIn("could not be made", message)
        self.assertIn(("DELETE", "/api/v1/namespaces/lab/persistentvolumeclaims/restore-test-abcdef0123-0", None), self.c.sent)

    def test_a_running_test_can_be_cancelled_and_removes_only_what_it_made(self):
        ops = type("Ops", (), {"RESOLVERS": {}, "CANCELLERS": {}, "checkpoint": staticmethod(lambda item: None)})
        RT.register(ops)
        cancel_plan, cancel_run = ops.CANCELLERS[RT.KIND]
        self.step(1000)
        self.step(1100)
        plan = cancel_plan(self.item)
        self.assertEqual(("stop", "admin"), (plan["mode"], plan["needs"]))
        self.assertTrue(any("app itself is not touched" in line for line in plan["keeps"]))
        before = len(self.c.sent)
        message = cancel_run(self.item, [])
        deleted = {p for m, p, _ in self.c.sent[before:] if m == "DELETE"}
        self.assertEqual({"/apis/apps/v1/namespaces/lab/deployments/restore-test-abcdef0123",
                          "/apis/networking.k8s.io/v1/namespaces/lab/networkpolicies/restore-test-abcdef0123",
                          "/api/v1/namespaces/lab/persistentvolumeclaims/restore-test-abcdef0123-0"}, deleted)
        self.assertNotIn(DEPLOYMENT, deleted)
        self.assertNotIn("PATCH", [m for m, _, _ in self.c.sent[before:]], "a cancelled test records no result on the app")
        self.assertIn("Cancelled", message)

    def test_a_cancel_that_cannot_remove_something_says_what_is_left(self):
        ops = type("Ops", (), {"RESOLVERS": {}, "CANCELLERS": {}, "checkpoint": staticmethod(lambda item: None)})
        RT.register(ops)
        self.step(1000)
        self.c.kube.fail("/api/v1/namespaces/lab/persistentvolumeclaims/restore-test-abcdef0123-0", 500, times=99, method="DELETE")
        with self.assertRaises(ValueError) as caught:
            ops.CANCELLERS[RT.KIND][1](self.item, [])
        self.assertIn("restore-test-abcdef0123-0", str(caught.exception))

    def test_kubernetes_reason_is_shown_with_any_address_credentials_masked(self):
        self.step(1000)
        reason = "admission webhook denied: env DB_URL=postgres://app:" + "hunter2" + "@db.example.com/x is not allowed"
        self.c.kube.react("POST", "/apis/apps/v1/namespaces/lab/deployments", lambda m, p, b: (_ for _ in ()).throw(
            RT.urllib.error.HTTPError(p, 403, "Forbidden", {}, io.BytesIO(json.dumps({"message": reason}).encode()))))
        status, _, message = self.step(1100)
        self.assertEqual("failed", status)
        self.assertIn("admission webhook denied", message)
        self.assertNotIn("hunter2", message)
        result = [b for m, p, b in self.c.sent if m == "PATCH"][-1]["metadata"]["annotations"]["homestead.io/restore-tested"]
        self.assertNotIn("hunter2", result)

    def test_a_refused_fence_is_named(self):
        self.step(1000)
        self.c.kube.fail("/apis/networking.k8s.io/v1/namespaces/lab/networkpolicies", 403, times=99, method="POST")
        status, _, message = self.step(1100)
        self.assertEqual("failed", status)
        self.assertIn("Kubernetes refused the test's network fence", message)

    def test_homesteads_own_token_refused_is_tried_again(self):
        self.step(1000)
        self.c.kube.fail("/apis/apps/v1/namespaces/lab/deployments", 401, times=99, method="POST")
        self.assertEqual("running", self.step(1100)[0], "a 401 is Homestead's token, not the copy")

    def test_a_refusal_when_the_copy_is_made_again_after_a_restart_ends_the_test(self):
        self.step(1000)
        self.item["ref"].update(phase="checking", copy_at=1100, ports=[8000])
        self.c.kube.fail("/apis/apps/v1/namespaces/lab/deployments", 422, times=99, method="POST")
        status, _, message = self.step(1110)
        self.assertEqual("failed", status)
        self.assertIn("Kubernetes refused", message)

    def test_a_cancel_that_failed_part_way_only_finishes_removing_and_records_nothing(self):
        ops = type("Ops", (), {"RESOLVERS": {}, "CANCELLERS": {}, "checkpoint": staticmethod(lambda item: None)})
        RT.register(ops)
        self.step(1000)
        self.step(1100)
        self.c.kube.fail("/api/v1/namespaces/lab/persistentvolumeclaims/restore-test-abcdef0123-0", 500, times=1, method="DELETE")
        with self.assertRaises(ValueError):
            ops.CANCELLERS[RT.KIND][1](self.item, [])
        before = len(self.c.sent)
        status, _, message = self.step(1200)          # the job store put it back to running
        self.assertEqual("cancelled", status)
        self.assertIn("Cancelled", message)
        writes = [(m, p) for m, p, _ in self.c.sent[before:]]
        self.assertIn(("DELETE", "/api/v1/namespaces/lab/persistentvolumeclaims/restore-test-abcdef0123-0"), writes)
        self.assertNotIn("POST", [m for m, _ in writes], "the test is not carried on")
        self.assertNotIn("PATCH", [m for m, _ in writes], "and no result is recorded on the app")

    def test_an_app_with_nothing_to_restore_is_not_a_failure(self):
        self.c.change_deployment(lambda dep: dep["spec"]["template"]["spec"].update(volumes=[]))
        self.assertEqual("succeeded", self.step(1000)[0])
        self.assertEqual([], self.c.restored)



class SettingTests(unittest.TestCase):
    def test_off_by_default_and_only_true_or_false(self):
        import server
        self.assertEqual({"enabled": False}, server.APP_SETTINGS.validate({})["restore_tests"])
        self.assertEqual({"enabled": True}, server.APP_SETTINGS.validate({"restore_tests": {"enabled": True}})["restore_tests"])
        with self.assertRaises(ValueError):
            server.APP_SETTINGS.validate({"restore_tests": {"enabled": "yes"}})


# A password inside an address that outside text quotes, built in pieces.
WORD = "hun" + "ter2"
ADDRESS = "postgres://app:" + WORD + "@db.example.com/x"


class MessagesMasked(Base):
    """Every outside text a restore test copies into its job message or the
    app's result has any address login masked, for every role."""

    def result(self):
        patches = [b for m, p, b in self.c.sent if m == "PATCH" and p == DEPLOYMENT]
        return patches[-1]["metadata"]["annotations"]["homestead.io/restore-tested"] if patches else ""

    def assertMasked(self, *texts):
        for text in texts:
            self.assertNotIn(WORD, text)
        self.assertTrue(any("postgres://•••@db.example.com" in text for text in texts), texts)

    def to_checking(self):
        self.step(1000)
        self.assertEqual("running", self.step(1100)[0])

    def test_a_waiting_copys_message(self):
        self.to_checking()
        self.c.set_pod(self.item, {"containerStatuses": [{"name": "app", "state": {"waiting": {
            "reason": "CreateContainerConfigError", "message": f"env DB_URL={ADDRESS} could not be read"}}}]})
        status, _, waiting = self.step(1200)
        self.assertEqual("running", status)
        self.assertIn("CreateContainerConfigError", waiting)
        status, _, message = self.step(1100 + RT.READY_WAIT + 10)
        self.assertEqual("failed", status)
        self.assertMasked(waiting)
        self.assertMasked(message, self.result())

    def test_a_long_waiting_message_is_cut_without_showing_part_of_a_login(self):
        self.to_checking()
        self.c.set_pod(self.item, {"containerStatuses": [{"name": "app", "state": {"waiting": {
            "reason": "CreateContainerError", "message": "x" * 120 + " " + ADDRESS}}}]})
        _, _, waiting = self.step(1200)
        self.assertNotIn("postgres://app", waiting)
        self.assertNotIn("hun", waiting)

    def test_a_copy_that_cannot_be_scheduled(self):
        self.to_checking()
        self.c.set_pod(self.item, {"conditions": [{"type": "PodScheduled", "status": "False",
                                                   "message": f"0/3 nodes: mount {ADDRESS} failed"}]})
        _, _, waiting = self.step(1200)
        _, _, message = self.step(1100 + RT.READY_WAIT + 10)
        self.assertMasked(waiting)
        self.assertMasked(message, self.result())

    def test_a_restore_that_is_refused(self):
        def refused(cfg):
            raise ValueError(f"the backup target {ADDRESS} did not answer")
        with mock.patch.object(RT, "restore", refused):
            status, _, message = self.step(1000)
        self.assertEqual("failed", status)
        self.assertMasked(message, self.result())

    def test_a_restore_that_says_it_was_not_created(self):
        with mock.patch.object(RT, "restore", lambda cfg: {"created": False, "message": f"target {ADDRESS} is read-only"}):
            status, _, message = self.step(1000)
        self.assertEqual("failed", status)
        self.assertMasked(message, self.result())

    def test_a_restore_that_fails_or_is_still_going(self):
        with mock.patch.object(RT, "restore_status", lambda item: ("running", 40, f"reading {ADDRESS}")):
            status, _, going = self.step(1000)
        self.assertEqual("running", status)
        self.assertMasked(going)
        with mock.patch.object(RT, "restore_status", lambda item: ("failed", 40, f"could not read {ADDRESS}")):
            status, _, message = self.step(1010)
        self.assertEqual("failed", status)
        self.assertMasked(message, self.result())

    def test_a_copy_that_does_not_answer(self):
        self.to_checking()
        self.ready_pod()
        self.c.answer = {"ok": False, "error": f"redirected to {ADDRESS}"}
        self.assertEqual("running", self.step(1200)[0])
        status, _, message = self.step(1200 + RT.ANSWER_WAIT + 10)
        self.assertEqual("failed", status)
        self.assertMasked(message, self.result())

    def test_a_copy_that_cannot_be_made_yet(self):
        self.step(1000)
        self.c.kube.fail("/apis/apps/v1/namespaces/lab/deployments", OSError(f"proxy {ADDRESS} refused"), times=99, method="POST")
        status, _, message = self.step(1100)
        self.assertEqual("running", status)
        self.assertMasked(message)

    def test_what_could_not_be_removed(self):
        self.to_checking()
        copy_path = "/apis/apps/v1/namespaces/lab/deployments/" + RT._copy_name(self.item)
        self.c.kube.fail(copy_path, OSError(f"proxy {ADDRESS} refused"), times=99, method="DELETE")
        status, _, message = self.step(1100 + RT.READY_WAIT + 10)
        self.assertEqual("failed", status)
        self.assertIn("Remove them manually", message)
        self.assertMasked(message, self.result())
        self.item["ref"].pop("cancelled", None)
        with self.assertRaises(ValueError) as caught:
            RT.cancel_run(self.item, [])
        self.assertMasked(str(caught.exception))

    # A login whose secret starts with digits: a cut inside it, before masking, leaves a host and port.
    LONG = "postgres://zqxuser:" + "1234" + "5678pw@db.example.com/x"

    def assertNoLoginPart(self, text):
        self.assertNotRegex(text, r"postgres://(?!•••)")
        self.assertNotIn("1234", text)

    def fresh(self, n):
        self.item = {"id": f"{n:04x}ef0123456789abcdef", "progress": 0,
                     "ref": {"namespace": "lab", "name": "paperless", "phase": "plan"}}

    def cuts(self, limit, before=0):
        """Padding that puts the cut at each place from the address's start to past its login."""
        return [limit - before - place for place in range(len(self.LONG.split("@")[0]) + 2)]

    def test_a_refused_restore_is_cut_without_showing_part_of_a_login(self):
        for n, pad in enumerate(self.cuts(160)):
            with self.subTest(pad=pad):
                self.fresh(n)
                with mock.patch.object(RT, "restore", mock.Mock(side_effect=ValueError("p" * (pad - 1) + " " + self.LONG))):
                    status, _, message = self.step(1000)
                self.assertEqual("failed", status)
                self.assertNoLoginPart(message)
                self.assertNoLoginPart(self.result())

    def test_a_copy_not_made_in_time_is_cut_without_showing_part_of_a_login(self):
        error = []
        # The fence is made first on every round, so each round meets this error.
        self.c.kube.react("POST", "/apis/networking.k8s.io/v1/namespaces/lab/networkpolicies",
                          lambda m, p, b: (_ for _ in ()).throw(OSError(error[-1])))
        for n, pad in enumerate(self.cuts(160)):
            with self.subTest(pad=pad):
                self.fresh(n)
                error.append("p" * (pad - 1) + " " + self.LONG)
                self.step(1000)
                self.assertEqual("running", self.step(1100)[0])
                status, _, message = self.step(1100 + RT.READY_WAIT + 10)
                self.assertEqual("failed", status)
                self.assertIn("could not be made yet", message)
                self.assertNoLoginPart(message)
                self.assertNoLoginPart(self.result())

    def test_a_copy_that_cannot_be_built_is_cut_without_showing_part_of_a_login(self):
        before = len("the test's copy of the app could not be built from the app (KeyError: '")
        for n, pad in enumerate(self.cuts(200, before)):
            with self.subTest(pad=pad):
                self.fresh(n)
                self.step(1000)
                with mock.patch.object(RT, "copy_of", mock.Mock(side_effect=KeyError("p" * (pad - 1) + " " + self.LONG))):
                    status, _, message = self.step(1100)
                self.assertEqual("failed", status)
                self.assertIn("could not be built from the app", message)
                self.assertNoLoginPart(message)
                self.assertNoLoginPart(self.result())

    def test_a_waiting_message_is_cut_without_showing_part_of_a_login(self):
        self.to_checking()
        for n, pad in enumerate(self.cuts(140)):
            with self.subTest(pad=pad):
                self.c.set_pod(self.item, {"containerStatuses": [{"name": "app", "state": {"waiting": {
                    "reason": "CreateContainerError", "message": "p" * (pad - 1) + " " + self.LONG}}}]})
                status, _, waiting = self.step(1200 + n)
                self.assertEqual("running", status)
                self.assertNoLoginPart(waiting)

    def test_a_message_without_an_address_is_unchanged(self):
        self.to_checking()
        self.c.set_pod(self.item, {"conditions": [{"type": "PodScheduled", "status": "False",
                                                   "message": "0/3 nodes are available: 3 Insufficient memory."}]})
        self.assertEqual("Waiting for the copy to be ready: 0/3 nodes are available: 3 Insufficient memory.",
                         self.step(1200)[2])


if __name__ == "__main__":
    unittest.main()
