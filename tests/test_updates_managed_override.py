"""#1796: an admin says Homestead updates an app although Flux or Argo CD
marks it. The override is stored on the app, set and cleared on the route
that sets the "updated elsewhere" mark, by admins only; with it the app is
one Homestead updates, tiers, reserves for and orders again."""
import copy
import io
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_priority as PRIORITY
import homestead_requests as RESERVE
import homestead_routes as ROUTER
import homestead_start_order as START
import homestead_updates as UPDATES
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster
from rebind import keep_bound

PATH = "/apis/apps/v1/namespaces/lab/deployments/web"
ROUTE = ("POST", "/api/image-updates/managed")
FLUX = {"kustomize.toolkit.fluxcd.io/name": "apps", "kustomize.toolkit.fluxcd.io/namespace": "flux-system"}
ARGO = {"argocd.argoproj.io/instance": "media"}


def setUpModule():
    unittest.enterModuleContext(no_cluster())


def deployment(name="web", labels=None, annotations=None):
    return {"apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": name, "namespace": "lab", "resourceVersion": "7", "labels": dict(labels or {}),
                         "annotations": dict(annotations or {})},
            "spec": {"replicas": 1, "selector": {"matchLabels": {"app": name}},
                     "template": {"metadata": {"labels": {"app": name}},
                                  "spec": {"containers": [{"name": "main", "image": f"example/{name}:1"}]}}},
            "status": {"readyReplicas": 1}}


def not_found(path):
    return urllib.error.HTTPError(path, 404, "not found", {}, io.BytesIO())


class OverrideTests(unittest.TestCase):
    def setUp(self):
        self.dep = deployment(labels=FLUX)
        self.sent = []
        keep_bound(self, UPDATES)
        UPDATES.bind(self.kget, self.ksend, "lab", "/nonexistent")
        UPDATES.bind_routes({name: (lambda *args, **kwargs: None) for name in UPDATES.ROUTE_NEEDS}
                            | {"_dns_name": lambda value, what: value})

    def kget(self, path):
        if path == PATH:
            return copy.deepcopy(self.dep)
        if path == "/apis/scheduling.k8s.io/v1/priorityclasses":
            return {"items": []}
        raise not_found(path)

    def ksend(self, method, path, body=None, ctype=None):
        # A merge patch, as the API server applies it: None removes the key.
        self.sent.append((method, path, copy.deepcopy(body)))
        annotations = self.dep["metadata"].setdefault("annotations", {})
        for key, value in ((body or {}).get("metadata") or {}).get("annotations", {}).items():
            if value is None:
                annotations.pop(key, None)
            else:
                annotations[key] = value
        return copy.deepcopy(self.dep)

    def post(self, body, role="admin"):
        handler = UPDATES.ROUTES[ROUTE][1]
        return handler(ROUTER.Request("POST", ROUTE[1], {}, body, "someone", role))

    def test_an_admin_sets_the_override_on_the_existing_route(self):
        self.assertEqual("operator", UPDATES.ROUTES[ROUTE][0], "the route keeps its role; the handler checks the rest")
        answer = self.post({"ns": "lab", "name": "web", "here": True})
        self.assertEqual({}, answer["managed"], "Homestead updates it now")
        self.assertEqual({"by": "Flux", "source": "Kustomization flux-system/apps", "detected": True}, answer["overridden"])
        self.assertEqual([("PATCH", PATH, {"metadata": {"resourceVersion": "7", "annotations": {UPDATES.HERE: "true"}}})],
                         self.sent, "written against the object as read")

    def test_an_operator_may_not_set_or_clear_it_and_nothing_is_written(self):
        for here in (True, False):
            with self.subTest(here=here):
                answer = self.post({"ns": "lab", "name": "web", "here": here}, role="operator")
                self.assertIsInstance(answer, ROUTER.Reply)
                self.assertEqual(403, answer.code)
                self.assertEqual("admin", answer.body["role"])
        self.assertEqual([], self.sent)

    def test_an_operator_still_sets_the_updated_elsewhere_mark(self):
        self.dep = deployment()
        answer = self.post({"ns": "lab", "name": "web", "by": "Renovate"}, role="operator")
        self.assertEqual({"by": "Renovate", "source": "", "detected": False}, answer["managed"])

    def test_with_the_override_flux_and_argo_cd_marks_are_not_detected(self):
        for why, labels in (("Flux", FLUX), ("Argo CD", ARGO)):
            with self.subTest(why=why):
                dep = deployment(labels=labels, annotations={UPDATES.HERE: "true"})
                self.assertEqual({}, UPDATES.managed_by(dep))
                self.assertEqual(why, UPDATES.overridden(dep)["by"])
                self.assertTrue(UPDATES.managed_by(deployment(labels=labels))["detected"], "without it, detected")

    def test_the_updated_elsewhere_mark_still_wins_over_the_override(self):
        dep = deployment(labels=FLUX, annotations={UPDATES.HERE: "true", UPDATES.MANAGED: "Renovate"})
        self.assertEqual({"by": "Renovate", "source": "", "detected": False}, UPDATES.managed_by(dep))
        self.assertEqual({}, UPDATES.overridden(dep))

    def test_clearing_it_restores_detection(self):
        self.post({"ns": "lab", "name": "web", "here": True})
        answer = self.post({"ns": "lab", "name": "web", "here": False})
        self.assertEqual("Flux", answer["managed"]["by"])
        self.assertTrue(answer["managed"]["detected"])
        self.assertEqual({}, answer["overridden"])
        self.assertNotIn(UPDATES.HERE, self.dep["metadata"]["annotations"])

    def test_a_change_made_meanwhile_is_refused_in_plain_words(self):
        def conflict(method, path, body=None, ctype=None):
            raise urllib.error.HTTPError(path, 409, "the object has been modified", {}, io.BytesIO())
        UPDATES.bind(self.kget, conflict, "lab", "/nonexistent")
        with self.assertRaisesRegex(ValueError, r"^web changed while this was saved\. Nothing was changed\. Try again\.$"):
            self.post({"ns": "lab", "name": "web", "here": True})

    def test_an_app_without_gitops_marks_has_nothing_to_override(self):
        self.dep = deployment()
        with self.assertRaisesRegex(ValueError, "no Flux or Argo CD marks"):
            self.post({"ns": "lab", "name": "web", "here": True})
        with self.assertRaisesRegex(ValueError, "true or false"):
            self.post({"ns": "lab", "name": "web", "here": "yes"})
        self.assertEqual([], self.sent)

    def test_priority_and_reservations_then_allow_the_app(self):
        for module in (PRIORITY, RESERVE):
            keep_bound(self, module)
        PRIORITY.bind(self.kget, self.ksend, UPDATES.managed_by, ("homestead", "homestead"), {"kube-system"}, lambda: True)
        RESERVE.bind(self.kget, self.ksend, lambda: {}, UPDATES.managed_by, ("homestead", "homestead"), {"kube-system"}, lambda: True)
        with self.assertRaisesRegex(ValueError, "not one Homestead changes"):
            PRIORITY.check("lab", "web", "normal")
        with self.assertRaisesRegex(ValueError, "not one Homestead changes"):
            RESERVE.check("lab", "web", [])
        self.dep["metadata"]["annotations"][UPDATES.HERE] = "true"
        self.assertEqual("ready", PRIORITY.check("lab", "web", "normal"))
        self.assertEqual("applied", RESERVE.check("lab", "web", []))

    def test_start_order_then_allows_the_app(self):
        db = deployment("db")
        service = {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "db", "namespace": "lab"},
                   "spec": {"selector": {"app": "db"}, "ports": [{"port": 5432, "protocol": "TCP"}]}}
        wanted = {"after": [{"ns": "lab", "app": "db"}]}
        flux = deployment(labels=FLUX)
        with self.assertRaisesRegex(ValueError, "set where Flux applies it"):
            START.apply(flux, wanted, [flux, db], [service])
        overridden = deployment(labels=FLUX, annotations={UPDATES.HERE: "true"})
        START.apply(overridden, wanted, [overridden, db], [service])
        self.assertEqual("db", START.read(overridden)["after"][0]["app"])


if __name__ == "__main__":
    unittest.main()
