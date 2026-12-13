"""A Helm release name already used by a chart for another namespace is refused
in words before the write, not as a raw 409 (#1731): every chart object is made in
kube-system, where its name is unique whatever namespace it installs into. On the
shared fake API, which answers a second POST of the same name with 409."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_helm as HELM
import homestead_kube as K
from fakes.kube import Kube
from rebind import keep_bound

CHARTS = "/apis/helm.cattle.io/v1/namespaces/kube-system/helmcharts"


def chart(name, home="kube-system", **spec):
    return {"apiVersion": "helm.cattle.io/v1", "kind": "HelmChart",
            "metadata": {"namespace": home, "name": name, "uid": f"uid-{name}-{home}"},
            "spec": {"chart": name, **spec}}


class HelmReleaseName(unittest.TestCase):
    def install(self, *charts, namespace="dashboards"):
        self.kube = self.enterContext(Kube(*charts))
        keep_bound(self, HELM)
        HELM.bind(K.kget, K.ksend)
        return HELM.install({"name": "grafana", "namespace": namespace,
                             "repo": "https://charts.example.com", "chart": "grafana"})

    def test_a_name_used_for_another_namespace_is_refused_in_words(self):
        with self.assertRaises(ValueError) as caught:
            self.install(chart("grafana", targetNamespace="monitoring"))
        self.assertIn("grafana", str(caught.exception))
        self.assertIn("monitoring", str(caught.exception))
        self.assertEqual([], self.kube.writes)

    def test_a_chart_with_no_target_namespace_takes_the_name_too(self):
        with self.assertRaises(ValueError):
            self.install(chart("grafana"))
        self.assertEqual([], self.kube.writes)

    def test_the_same_namespace_is_still_refused(self):
        with self.assertRaises(ValueError):
            self.install(chart("grafana", targetNamespace="dashboards"))
        self.assertEqual([], self.kube.writes)

    def refused_by(self, item):
        with self.assertRaises(ValueError) as caught:
            self.install(item)
        self.assertIn("already a chart in dashboards", str(caught.exception))
        self.assertEqual([], self.kube.writes)

    def test_a_chart_elsewhere_making_the_same_release_is_still_refused(self):
        """helm-controller also serves charts made outside kube-system (a GitOps tool's)."""
        self.refused_by(chart("grafana", home="flux-system", targetNamespace="dashboards"))

    def test_a_chart_elsewhere_with_no_target_makes_the_release_in_its_own_namespace(self):
        self.refused_by(chart("grafana", home="dashboards"))

    def test_a_chart_elsewhere_for_another_namespace_leaves_the_name_free(self):
        result = self.install(chart("grafana", home="flux-system", targetNamespace="monitoring"))
        self.assertTrue(result["ok"])
        self.assertTrue(self.kube.object(f"{CHARTS}/grafana"))

    def test_a_free_name_is_installed(self):
        result = self.install(chart("loki", targetNamespace="monitoring"))
        self.assertTrue(result["ok"])
        self.assertTrue(self.kube.object(f"{CHARTS}/grafana"))


if __name__ == "__main__":
    unittest.main()
