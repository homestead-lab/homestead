"""Managed SMB rename and mutation guards, without a live cluster."""
import copy
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import server
import homestead_share_servers as SERVERS
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster
from fakes.platform import plain_platform


def setUpModule():
    # A read on the way to what these tests check fails at once, as on CI (tests/fakes/kube.py no_cluster).
    unittest.enterModuleContext(no_cluster())


class SmbMigrationTests(unittest.TestCase):
    def setUp(self):
        # What the moved address is set up for: these tests ran on a guessed kube-vip before (#620).
        plain_platform(self, load_balancer="kube-vip")
        self.namespace = server.SMB_NAMESPACE
        self.old_dep = SERVERS._smb_path("deployments", "samba")
        self.new_dep = SERVERS._smb_path("deployments", server.SMB_NAME)
        self.old_svc = SERVERS._smb_path("services", "samba")
        self.new_svc = SERVERS._smb_path("services", server.SMB_NAME)
        self.objects = {
            self.old_dep: {
                "apiVersion": "apps/v1", "kind": "Deployment",
                "metadata": {"name": "samba", "namespace": self.namespace, "generation": 1},
                "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "samba"}},
                         "template": {"metadata": {"labels": {"app": "samba"}}, "spec": {
                             "containers": [{"name": "samba", "image": "dperson/samba:latest",
                                             "args": ["-p", "-s", "media;/shares/media;yes;no;no;lab"],
                                             "volumeMounts": [{"name": "manual", "mountPath": "/shares/media"}]}],
                             "volumes": [{"name": "manual", "persistentVolumeClaim": {"claimName": "share-media"}}]}}},
                "status": {"readyReplicas": 1, "updatedReplicas": 1, "observedGeneration": 1}},
            self.old_svc: {
                "apiVersion": "v1", "kind": "Service",
                "metadata": {"name": "samba", "namespace": self.namespace},
                "spec": {"type": "LoadBalancer", "selector": {"app": "samba"},
                         "clusterIP": "10.43.1.2", "ports": [{"name": "smb", "port": 445,
                                                               "targetPort": 445, "nodePort": 30445}]},
                "status": {"loadBalancer": {"ingress": [{"ip": "192.0.2.245"}]}}}}
        self.sent = []

    def get(self, path, **_kwargs):
        if path not in self.objects:
            raise urllib.error.HTTPError(path, 404, "not found", {}, None)
        return copy.deepcopy(self.objects[path])

    def send(self, method, path, body=None, **_kwargs):
        self.sent.append((method, path, copy.deepcopy(body)))
        if method == "POST":
            path += "/" + body["metadata"]["name"]
        if method == "DELETE":
            self.objects.pop(path, None)
            return {}
        if method == "PATCH":
            obj = self.objects[path]
            obj["spec"].update(body["spec"])
            if path == self.new_dep and obj["spec"]["replicas"]:
                obj["status"] = {"readyReplicas": 1, "updatedReplicas": 1,
                                 "observedGeneration": 1}
            return copy.deepcopy(obj)
        self.objects[path] = copy.deepcopy(body)
        return copy.deepcopy(body)

    def test_legacy_workload_is_recreated_with_same_vip_and_canonical_mounts(self):
        rows = [{"name": "media", "pvc": "share-media", "path": "/shares/media",
                 "user": "lab", "public": False}]
        creds = {"media": {"user": "lab", "password": "pw"}}
        with mock.patch.object(SERVERS, "kget", self.get), \
                mock.patch.object(SERVERS, "ksend", self.send), \
                mock.patch.object(server.SHARES, "kget", self.get), \
                mock.patch.object(server.SHARES, "ksend", self.send), \
                mock.patch.object(server.SHARES, "_state", return_value=(rows, creds, None, None, None)):
            SERVERS.install_samba()
        self.assertNotIn(self.old_dep, self.objects)
        self.assertNotIn(self.old_svc, self.objects)
        dep = self.objects[self.new_dep]
        self.assertEqual(server.SMB_NAME, dep["spec"]["template"]["spec"]["containers"][0]["name"])
        self.assertEqual(["/shares/media"], [m["mountPath"] for m in
                          dep["spec"]["template"]["spec"]["containers"][0]["volumeMounts"]])
        self.assertEqual("192.0.2.245", self.objects[self.new_svc]["metadata"]["annotations"]
                         .get("kube-vip.io/loadbalancerIPs"))
        self.assertNotIn("clusterIP", self.objects[self.new_svc]["spec"])

    def test_failed_cutover_restores_the_legacy_service(self):
        def fail_new_service(method, path, body=None, **kwargs):
            if method == "POST" and path.endswith("/services") and body["metadata"]["name"] == server.SMB_NAME:
                raise ValueError("service rejected")
            return self.send(method, path, body, **kwargs)

        with mock.patch.object(SERVERS, "kget", self.get), \
                mock.patch.object(SERVERS, "ksend", fail_new_service), \
                mock.patch.object(server.SHARES, "_state", return_value=([], {}, None, None, None)):
            with self.assertRaisesRegex(ValueError, "service rejected"):
                SERVERS.install_samba()
        self.assertIn(self.old_dep, self.objects)
        self.assertIn(self.old_svc, self.objects)
        self.assertNotIn(self.new_dep, self.objects)
        self.assertNotIn(self.new_svc, self.objects)

    def test_a_failed_cutover_puts_the_legacy_service_back_when_the_platform_can_no_longer_be_read(self):
        unread = SERVERS.PLATFORM.Unread("Homestead could not read what this cluster runs; try again in a moment")
        def fail_new_service(method, path, body=None, **kwargs):
            if method == "POST" and path.endswith("/services") and body["metadata"]["name"] == server.SMB_NAME:
                # From here on the cluster cannot be read: putting back must not depend on it.
                self.enterContext(mock.patch.object(SERVERS.PLATFORM, "detect", side_effect=unread))
                raise ValueError("service rejected")
            return self.send(method, path, body, **kwargs)

        with mock.patch.object(SERVERS, "kget", self.get), \
                mock.patch.object(SERVERS, "ksend", fail_new_service), \
                mock.patch.object(server.SHARES, "_state", return_value=([], {}, None, None, None)):
            with self.assertRaisesRegex(ValueError, "service rejected"):
                SERVERS.install_samba()
        self.assertIn(self.old_svc, self.objects, "the legacy Service is put back")
        self.assertEqual("192.0.2.245", self.objects[self.old_svc]["metadata"]["annotations"]
                         .get("kube-vip.io/loadbalancerIPs"), "on the address it had")
        self.assertIn(self.old_dep, self.objects)
        self.assertNotIn(self.new_dep, self.objects)

    def test_a_failed_cutover_puts_the_legacy_service_back_as_it_was(self):
        old = self.objects[self.old_svc]
        # Everything the cluster sets on a Service it has made, as a read returns it.
        server_set_meta = {"resourceVersion": "9", "uid": "u1", "generation": 2,
                           "creationTimestamp": "2026-01-01T00:00:00Z", "managedFields": [{"manager": "kubectl"}],
                           "selfLink": "/api/v1/namespaces/lab/services/samba",
                           "deletionTimestamp": "2026-01-02T00:00:00Z", "deletionGracePeriodSeconds": 0,
                           "ownerReferences": [{"kind": "Deployment", "name": "samba", "uid": "u0"}]}
        server_set_spec = {"clusterIP": "10.43.1.2", "clusterIPs": ["10.43.1.2"], "ipFamilies": ["IPv4"],
                           "healthCheckNodePort": 31000}
        old["metadata"].update({"labels": {"app": "samba", "team": "files"}, **server_set_meta,
                                "annotations": {"kube-vip.io/loadbalancerIPs": "192.0.2.245", "note": "kept"}})
        old["spec"].update({"selector": {"app": "samba", "tier": "files"}, "externalTrafficPolicy": "Local",
                            "ipFamilyPolicy": "SingleStack", **server_set_spec})

        def fail_new_service(method, path, body=None, **kwargs):
            if method == "POST" and path.endswith("/services") and body["metadata"]["name"] == server.SMB_NAME:
                raise ValueError("service rejected")
            return self.send(method, path, body, **kwargs)

        with mock.patch.object(SERVERS, "kget", self.get), \
                mock.patch.object(SERVERS, "ksend", fail_new_service), \
                mock.patch.object(server.SHARES, "_state", return_value=([], {}, None, None, None)):
            with self.assertRaisesRegex(ValueError, "service rejected"):
                SERVERS.install_samba()
        back = self.objects[self.old_svc]
        self.assertEqual({"app": "samba", "tier": "files"}, back["spec"]["selector"], "its own selector")
        self.assertEqual({"app": "samba", "team": "files"}, back["metadata"]["labels"], "its own labels, none added")
        self.assertEqual({"kube-vip.io/loadbalancerIPs": "192.0.2.245", "note": "kept"},
                         back["metadata"]["annotations"])
        self.assertEqual("Local", back["spec"]["externalTrafficPolicy"])
        self.assertEqual("SingleStack", back["spec"]["ipFamilyPolicy"])
        self.assertEqual([{"name": "smb", "port": 445, "targetPort": 445}], back["spec"]["ports"],
                         "the cluster gives a new node port")
        self.assertEqual(set(), set(server_set_spec) & set(back["spec"]), "the cluster sets these again")
        self.assertEqual(set(), set(server_set_meta) & set(back["metadata"]), "the cluster sets these again")
        self.assertNotIn("status", back)

    def test_a_legacy_service_on_metallbs_own_address_key_keeps_it_as_its_one_address(self):
        self.objects[self.old_svc]["metadata"]["annotations"] = {"metallb.io/loadBalancerIPs": "192.0.2.245"}
        address_keys = ("kube-vip.io/loadbalancerIPs", "metallb.universe.tf/loadBalancerIPs",
                        "metallb.io/loadBalancerIPs")
        unread = SERVERS.PLATFORM.Unread("Homestead could not read what this cluster runs; try again in a moment")
        legacy = copy.deepcopy(self.objects)
        for platform in ({"load_balancer": "metallb"}, {"load_balancer": "kube-vip"}, unread):
            with self.subTest(platform=platform):
                self.objects, self.sent = copy.deepcopy(legacy), []
                with mock.patch.object(SERVERS, "kget", self.get), \
                        mock.patch.object(SERVERS, "ksend", self.send), \
                        mock.patch.object(SERVERS.PLATFORM, "detect",
                                          **({"side_effect": platform} if platform is unread else
                                             {"return_value": platform})), \
                        mock.patch.object(server.SHARES, "_state", return_value=([], {}, None, None, None)):
                    SERVERS.install_samba()
                annotations = self.objects[self.new_svc]["metadata"]["annotations"]
                self.assertEqual({"metallb.io/loadBalancerIPs": "192.0.2.245"},
                                 {k: v for k, v in annotations.items() if k in address_keys})
                self.assertNotIn("metallb.universe.tf/allow-shared-ip", annotations)

    def test_the_smb_and_nfs_readouts_show_an_address_set_with_metallbs_own_key(self):
        dep = SERVERS._smb_new_object(self.objects[self.old_dep], server.SMB_NAME)
        self.objects[self.new_dep] = dep
        self.objects[SERVERS._smb_path("deployments", SERVERS.NFS.NAME)] = {
            "metadata": {"name": SERVERS.NFS.NAME}, "spec": {"replicas": 1}}
        for name, address in ((server.SMB_NAME, "192.0.2.246"), (SERVERS.NFS.NAME, "192.0.2.247")):
            # Not yet given its address: only the annotation says which it asked for.
            self.objects[SERVERS._smb_path("services", name)] = {
                "apiVersion": "v1", "kind": "Service",
                "metadata": {"name": name, "namespace": self.namespace,
                             "annotations": {"metallb.io/loadBalancerIPs": address}},
                "spec": {"type": "LoadBalancer"}}
        with mock.patch.object(SERVERS, "kget", self.get), \
                mock.patch.object(server.SHARES, "_state", return_value=([], {}, None, None, dep)):
            self.assertEqual("192.0.2.246", SERVERS.samba_state()["address"])
            self.assertEqual("192.0.2.247", SERVERS.nfs_state()["address"])

    def test_a_migration_with_nothing_known_of_the_platform_changes_nothing(self):
        unread = SERVERS.PLATFORM.Unread("Homestead could not read what this cluster runs; try again in a moment")
        with mock.patch.object(SERVERS, "kget", self.get), \
                mock.patch.object(SERVERS, "ksend", self.send), \
                mock.patch.object(SERVERS.PLATFORM, "detect", side_effect=unread), \
                mock.patch.object(server.SHARES, "_state", return_value=([], {}, None, None, None)):
            with self.assertRaises(SERVERS.PLATFORM.Unread):
                SERVERS.install_samba()
        self.assertEqual([], self.sent, "refused before anything was written")

    def test_status_detects_a_duplicate_mount_even_when_share_names_match(self):
        rows = [{"name": "media", "pvc": "share-media", "path": "/shares/media",
                 "user": "lab", "public": False}]
        creds = {"media": {"user": "lab", "password": "pw"}}
        dep = SERVERS._smb_new_object(self.objects[self.old_dep], server.SMB_NAME)
        dep = server.SHARES.configured_deployment(dep, rows, creds)
        container = dep["spec"]["template"]["spec"]["containers"][0]
        container["volumeMounts"].append({"name": "manual", "mountPath": "/shares/media"})
        dep["spec"]["template"]["spec"]["volumes"].append(
            {"name": "manual", "persistentVolumeClaim": {"claimName": "share-media"}})
        self.objects[self.new_dep] = dep
        with mock.patch.object(SERVERS, "kget", self.get), \
                mock.patch.object(server.SHARES, "_state", return_value=(rows, creds, None, None, dep)):
            state = SERVERS.samba_state()
        self.assertEqual(["media"], state["served_shares"])
        self.assertFalse(state["in_sync"])

    def test_status_accepts_kubernetes_omission_of_empty_permission_override(self):
        rows = [{"name": "media", "pvc": "share-media", "path": "/shares/media",
                 "user": "lab", "public": False}]
        creds = {"media": {"user": "lab", "password": "pw"}}
        dep = SERVERS._smb_new_object(self.objects[self.old_dep], server.SMB_NAME)
        dep = server.SHARES.configured_deployment(dep, rows, creds)
        for item in dep["spec"]["template"]["spec"]["containers"][0]["env"]:
            if item["name"] == "PERMISSIONS":
                item.pop("value")
        self.objects[self.new_dep] = dep
        with mock.patch.object(SERVERS, "kget", self.get), \
                mock.patch.object(server.SHARES, "_state", return_value=(rows, creds, None, None, dep)):
            state = SERVERS.samba_state()
        self.assertTrue(state["in_sync"])

    def test_general_workload_mutations_reject_managed_names(self):
        for name in ("samba", server.SMB_NAME):
            with self.assertRaisesRegex(ValueError, "Network Shares"):
                server.OVERVIEW_ROUTES.guard_managed_smb(self.namespace, name)
            with self.assertRaisesRegex(ValueError, "Network Shares"):
                server.STORAGE_ROUTES.guard_smb_object("Deployment", self.namespace, name)
            with self.assertRaisesRegex(ValueError, "Network Shares"):
                server.STORAGE_ROUTES.guard_smb_object("Service", self.namespace, name)
        for kind, name in (("ConfigMap", server.SHARES.CONFIGMAP()),
                           ("Secret", server.SHARES.SECRET()),
                           ("Secret", server.SHARES.LOGIN_SECRET())):
            with self.assertRaisesRegex(ValueError, "Network Shares"):
                server.STORAGE_ROUTES.guard_smb_object(kind, self.namespace, name)

    def test_disabling_and_removing_smb_never_delete_share_volumes(self):
        pvc_path = f"/api/v1/namespaces/{self.namespace}/persistentvolumeclaims/share-media"
        config_path = f"/api/v1/namespaces/{self.namespace}/configmaps/{server.SHARES.CONFIGMAP()}"
        secret_path = f"/api/v1/namespaces/{self.namespace}/secrets/{server.SHARES.SECRET()}"
        self.objects[self.new_dep] = SERVERS._smb_new_object(self.objects[self.old_dep], server.SMB_NAME)
        self.objects[self.new_svc] = SERVERS._smb_new_object(self.objects[self.old_svc], server.SMB_NAME)
        for path in (pvc_path, config_path, secret_path):
            self.objects[path] = {"metadata": {"name": path.rsplit("/", 1)[1]}}
        with mock.patch.object(SERVERS, "kget", self.get), \
                mock.patch.object(SERVERS, "ksend", self.send), \
                mock.patch.object(SERVERS, "samba_state", return_value={
                    "installed": True, "enabled": True, "name": server.SMB_NAME}):
            SERVERS.set_samba(False)
            self.assertEqual(0, self.objects[self.new_dep]["spec"]["replicas"])
            SERVERS.remove_samba()
        self.assertNotIn(self.new_dep, self.objects)
        self.assertNotIn(self.new_svc, self.objects)
        for path in (pvc_path, config_path, secret_path):
            self.assertIn(path, self.objects)
        self.assertFalse(any(method == "DELETE" and
                             ("/persistentvolumeclaims/" in path or "/configmaps/" in path or "/secrets/" in path)
                             for method, path, _ in self.sent))


if __name__ == "__main__":
    unittest.main()
