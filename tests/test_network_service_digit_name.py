"""Adding a Service for an app whose name starts with a digit (#1742).

Before Kubernetes 1.36 a Service name must start with a letter. The "add a
Service" route used to send the name and show the API server's raw 422; it now
refuses first, with the same sentence deploy gives (#1731). The shared fake API
does not validate names, so these tests ask for the refusal before any write."""
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_networking as networking
import homestead_settings_helpers as SETTINGS_HELPERS
from fakes.kube import no_cluster
from fakes.platform import plain_platform
from rebind import keep_bound

OLD = "v1.35.2+k3s1"
RELAXED = "v1.36.0+k3s1"


def setUpModule():
    unittest.enterModuleContext(no_cluster())


class DigitFirstServiceName(unittest.TestCase):
    def setUp(self):
        plain_platform(self)
        self.sent = []
        self.version = {"gitVersion": OLD}

        def deployment(name):
            return {"metadata": {"name": name, "namespace": "lab"},
                    "spec": {"replicas": 1, "selector": {"matchLabels": {"app": name}},
                             "template": {"metadata": {"labels": {"app": name}},
                                          "spec": {"containers": [{"name": name, "ports": [
                                              {"name": "web", "containerPort": 8080, "protocol": "TCP"}]}]}}}}
        self.objects = {
            "/api/v1/services": {"items": []},
            "/api/v1/namespaces/lab/services": {"items": []},
            "/apis/discovery.k8s.io/v1/endpointslices": {"items": []},
            "/apis/apps/v1/deployments": {"items": [deployment("2fauth"), deployment("web")]},
            "/api/v1/nodes": {"items": [{"status": {"addresses": [{"type": "InternalIP", "address": "192.0.2.210"}]}}]},
            "/apis/networking.k8s.io/v1/ingresses": {"items": []},
            "/apis/loadbalancer.harvesterhci.io/v1beta1/ippools": {"items": [{
                "metadata": {"name": "lab-pool"},
                "spec": {"ranges": [{"rangeStart": "192.0.2.242", "rangeEnd": "192.0.2.244"}]},
                "status": {"total": 3, "available": 3, "conditions": [{"type": "Ready", "status": "True"}]}}]},
            "/apis/apps/v1/namespaces/harvester-system/daemonsets/kube-vip": {
                "status": {"desiredNumberScheduled": 2, "numberReady": 2}},
        }
        for item in self.objects["/apis/apps/v1/deployments"]["items"]:
            self.objects[f"/apis/apps/v1/namespaces/lab/deployments/{item['metadata']['name']}"] = item

        def get(path):
            if path == "/version":
                if self.version is None:
                    raise TimeoutError("timed out")
                return self.version
            if path not in self.objects:
                raise urllib.error.HTTPError(path, 404, "not found", {}, None)
            return self.objects[path]

        def send(method, path, body=None, **kwargs):
            self.sent.append((method, path, body))
            return body

        keep_bound(self, networking)
        networking.bind(get, send, {"kube-system", "harvester-system"}, "lab", "192.0.2.242")
        SETTINGS_HELPERS.forget_kube_version()
        self.addCleanup(SETTINGS_HELPERS.forget_kube_version)

    def add(self, name):
        return networking.create_service(
            {"namespace": "lab", "name": name, "workload": name, "vip_mode": "automatic",
             "ports": [{"port": 8080, "target_port": 8080, "protocol": "TCP"}]})

    def test_refused_before_any_write_on_1_35_with_the_way_out(self):
        with self.assertRaises(ValueError) as caught:
            self.add("2fauth")
        self.assertIn("must start with a letter", str(caught.exception))
        self.assertIn("app-2fauth", str(caught.exception))
        self.assertEqual([], self.sent)

    def test_refused_when_the_version_cannot_be_read(self):
        self.version = None
        with self.assertRaises(ValueError) as caught:
            self.add("2fauth")
        self.assertIn("must start with a letter", str(caught.exception))
        self.assertEqual([], self.sent)

    def test_allowed_on_1_36(self):
        self.version = {"gitVersion": RELAXED}
        result = self.add("2fauth")
        self.assertTrue(result["ok"])
        self.assertEqual("2fauth", self.sent[0][2]["metadata"]["name"])

    def existing(self):
        """A digit-first Service that already exists (made when Kubernetes allowed it)."""
        service = {"metadata": {"name": "2fauth", "namespace": "lab", "uid": "svc-uid", "resourceVersion": "7",
                                "annotations": {"kube-vip.io/loadbalancerIPs": "192.0.2.242"}},
                   "spec": {"type": "LoadBalancer", "clusterIP": "10.43.0.20", "selector": {"app": "2fauth"},
                            "ports": [{"name": "web", "port": 8080, "targetPort": 8080, "protocol": "TCP"}]},
                   "status": {"loadBalancer": {"ingress": [{"ip": "192.0.2.242"}]}}}
        self.objects["/api/v1/services"] = {"items": [service]}
        self.objects["/api/v1/namespaces/lab/services"] = self.objects["/api/v1/services"]

    def test_editing_an_existing_digit_first_service_is_not_refused(self):
        self.existing()
        plan = networking.service_plan(
            {"namespace": "lab", "name": "2fauth", "workload": "2fauth", "update": True, "uid": "svc-uid",
             "resource_version": "7", "type": "LoadBalancer", "vip_mode": "manual", "vip": "192.0.2.243",
             "ports": [{"port": 8081, "target_port": 8080}]})
        self.assertEqual("2fauth", plan["name"])

    def test_recreating_a_digit_first_service_is_refused_before_the_old_one_goes(self):
        self.existing()
        with self.assertRaises(ValueError) as caught:
            networking.service_plan(
                {"namespace": "lab", "name": "2fauth", "workload": "2fauth", "replaces": "svc-uid",
                 "type": "ClusterIP", "vip_mode": "cluster",
                 "ports": [{"port": 8080, "target_port": 8080}]})
        self.assertIn("must start with a letter", str(caught.exception))
        self.assertEqual([], self.sent)

    def test_a_name_starting_with_a_letter_is_unaffected_and_reads_no_version(self):
        self.version = None
        result = self.add("web")
        self.assertTrue(result["ok"])
        self.assertEqual("web", self.sent[0][2]["metadata"]["name"])


if __name__ == "__main__":
    unittest.main()
