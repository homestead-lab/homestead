"""An app whose selector uses only matchExpressions owns its own pods, not
every pod in its namespace (#TBD-image-update-checks)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

import server
from fakes.kube import Kube

WORKLOADS = server.WORKLOADS


def deployment(name, selector):
    return {"apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": name, "namespace": "lab", "annotations": {}, "labels": {}},
            "spec": {"replicas": 1, "selector": selector,
                     "template": {"metadata": {"labels": {"app": name, "tier": "web"}},
                                  "spec": {"containers": [{"name": "main", "image": "example.com/app:1"}]}}},
            "status": {"readyReplicas": 1}}


def pod(name, app, node):
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": name, "namespace": "lab", "labels": {"app": app, "tier": "web"}},
            "spec": {"nodeName": node, "containers": [{"name": "main", "image": "example.com/app:1"}]},
            "status": {"phase": "Running", "startTime": "2026-12-01T00:00:00Z",
                       "containerStatuses": [{"name": "main", "ready": True, "restartCount": 0, "state": {"running": {}}}]}}


def service(name, selector, port):
    return {"apiVersion": "v1", "kind": "Service", "metadata": {"name": name, "namespace": "lab"},
            "spec": {"selector": selector, "ports": [{"port": port, "protocol": "TCP"}]}, "status": {}}


class SelectorExpressions(unittest.TestCase):
    def rows(self, *extra):
        objects = [
            deployment("expr", {"matchExpressions": [{"key": "app", "operator": "In", "values": ["expr"]}]}),
            deployment("plain", {"matchLabels": {"app": "plain"}}),
            pod("expr-1", "expr", "node-a"), pod("plain-1", "plain", "node-b"), pod("plain-2", "plain", "node-c"),
            service("expr", {"app": "expr"}, 8080), service("plain", {"app": "plain"}, 9090), *extra]
        with Kube(*objects):
            return {row["name"]: row for row in WORKLOADS.get_workloads()}

    def test_an_expressions_only_app_counts_only_its_own_pods(self):
        row = self.rows()["expr"]
        self.assertEqual(1, row["pod_count"])
        self.assertEqual(["node-a"], row["nodes"])

    def test_its_service_ports_are_found(self):
        rows = self.rows()
        self.assertEqual([8080], [p["port"] for p in rows["expr"]["ports"]])
        self.assertEqual([9090], [p["port"] for p in rows["plain"]["ports"]])

    def test_a_plain_selector_is_matched_as_before(self):
        row = self.rows()["plain"]
        self.assertEqual(2, row["pod_count"])
        self.assertEqual(["node-b", "node-c"], row["nodes"])

    def test_a_service_selecting_a_template_label_outside_matchlabels_is_found(self):
        rows = self.rows(service("web", {"app": "plain", "tier": "web"}, 443))
        self.assertEqual([443, 9090], sorted(p["port"] for p in rows["plain"]["ports"]))


if __name__ == "__main__":
    unittest.main()
