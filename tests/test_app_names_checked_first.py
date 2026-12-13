"""An app name Kubernetes will refuse for its Service is refused before anything
is created (#1731).

Kubernetes 1.36 turned on RelaxedServiceNameValidation by default. Before it a
Service name must start with a letter, so an app called 2fauth with a published
port got its claims and Deployment, and then the API server refused its Service.
The shared fake API does not validate names, so these tests ask for the refusal
before any write, which the old code never gave."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_auth as AUTH
import homestead_deploy_manifests as MANIFESTS
import homestead_kube as K
import homestead_names_helpers as NAMES_HELPERS
import homestead_settings_helpers as SETTINGS_HELPERS
import server
import test_compose_apply as COMPOSE_TESTS
import test_import_capacity as IMPORT_TESTS
import test_rollout_capacity as ROLLOUT_TESTS
from fakes.kube import Kube
from fakes.platform import plain_platform

NS = "lab"
OLD = "v1.35.2+k3s1"
RELAXED = "v1.36.0+k3s1"


def at_version(test, kube, version):
    """The fake API server answers GET /version as this release, read fresh."""
    SETTINGS_HELPERS.forget_kube_version()
    test.addCleanup(SETTINGS_HELPERS.forget_kube_version)
    kube.react("GET", "/version", lambda method, path, body: {"major": "1", "gitVersion": version})


class TheRule(unittest.TestCase):
    def test_a_digit_first_name_is_refused_before_1_36_with_the_way_out(self):
        for version in (OLD, "v1.28.15", "v1.31.4+k3s1"):
            with self.subTest(version=version), self.assertRaises(ValueError) as caught:
                NAMES_HELPERS.service_name("2fauth", version)
            self.assertIn("app-2fauth", str(caught.exception))
            self.assertIn("letter", str(caught.exception))

    def test_an_unknown_version_refuses_it_too(self):
        for version in ("", "unknown", None):
            with self.subTest(version=version), self.assertRaises(ValueError):
                NAMES_HELPERS.service_name("3proxy", version)

    def test_the_suggested_name_is_one_kubernetes_takes(self):
        longest = "1" + "a" * 58           # app-<it> is 63 characters
        with self.assertRaises(ValueError) as caught:
            NAMES_HELPERS.service_name(longest, OLD)
        self.assertIn(f"app-{longest}", str(caught.exception))
        too_long = "1" + "a" * 59
        with self.assertRaises(ValueError) as caught:
            NAMES_HELPERS.service_name(too_long, OLD)
        self.assertNotIn("app-", str(caught.exception))
        self.assertIn("start with a letter", str(caught.exception))

    def test_the_words_fit_an_app_reached_only_inside_the_cluster(self):
        with self.assertRaises(ValueError) as caught:
            NAMES_HELPERS.service_name("2fauth", OLD)
        self.assertNotIn("published", str(caught.exception))

    def test_1_36_and_newer_accept_it(self):
        for version in (RELAXED, "v1.37.1", "v2.0.0"):
            with self.subTest(version=version):
                self.assertEqual("2fauth", NAMES_HELPERS.service_name("2fauth", version))

    def test_a_letter_first_name_passes_whatever_the_version(self):
        for version in (OLD, "", RELAXED):
            with self.subTest(version=version):
                self.assertEqual("media", NAMES_HELPERS.service_name("media", version))


class Deploy(unittest.TestCase):
    """run_deploy for real against the shared fake API; the steps around it that
    read other parts of the cluster (network, bindings, icons, operations) are stubbed."""

    def setUp(self):
        plain_platform(self)
        self.enterContext(mock.patch.dict(AUTH._store_cache))   # settings read on the way fill it
        self.kube = self.enterContext(Kube())
        self.enterContext(mock.patch("homestead_vip_registry.registered", return_value=[]))
        for module, name in ((MANIFESTS, "analyze_deploy_intent"), (server.DEPLOY, "ensure_profile_compatible"),
                             (server.DEPLOY, "prepare_deploy_network"), (server.DEPLOY, "apply_deploy_bindings"),
                             (server.DEPLOY, "apply_generated_secrets"), (server.DEPLOY, "prepare_lan")):
            self.enterContext(mock.patch.object(module, name, side_effect=lambda b, *a, **k: b))
        self.enterContext(mock.patch.object(server.DEPLOY, "guard_managed_smb"))
        self.enterContext(mock.patch.object(server.DEPLOY, "persist_icon_config"))
        self.enterContext(mock.patch.object(server.DEPLOY.VOLOWNER, "prepare", side_effect=lambda b: b))
        self.enterContext(mock.patch.object(server.DEPLOY.OPS, "start", return_value={"id": "op"}))
        self.enterContext(mock.patch.object(server.DEPLOY, "kget", K.kget))
        self.enterContext(mock.patch.object(server.DEPLOY, "ksend", K.ksend))

    def cfg(self, name, **extra):
        cfg = {"name": name, "image": "example/app", "namespace": NS, "network_mode": "internal",
               "ports": [{"container": 8080, "host": 8080, "expose": True}],
               "volumes": [{"type": "pvc", "source": f"{name}-data", "path": "/data", "size_gb": 1, "new": True}],
               "hardware": [], "env": {"TZ": "UTC"}}
        cfg.update(extra)
        return cfg

    def test_a_digit_first_app_with_a_port_is_refused_before_anything_is_created(self):
        at_version(self, self.kube, OLD)
        with self.assertRaises(ValueError) as caught:
            server.DEPLOY.run_deploy(self.cfg("2fauth"))
        self.assertIn("app-2fauth", str(caught.exception))
        self.assertEqual([], self.kube.writes, "no claim, Secret or Deployment is left half-made")

    def test_the_same_app_deploys_whole_on_1_36(self):
        at_version(self, self.kube, RELAXED)
        result = server.DEPLOY.run_deploy(self.cfg("2fauth"))
        self.assertEqual("2fauth", result["name"])
        self.assertTrue(self.kube.object(f"/apis/apps/v1/namespaces/{NS}/deployments/2fauth"))
        self.assertTrue(self.kube.object(f"/api/v1/namespaces/{NS}/services/2fauth"))

    def test_a_digit_first_app_without_a_service_still_deploys_on_older_releases(self):
        at_version(self, self.kube, OLD)
        result = server.DEPLOY.run_deploy(self.cfg("2fauth", ports=[]))
        self.assertEqual("2fauth", result["name"])
        self.assertTrue(self.kube.object(f"/apis/apps/v1/namespaces/{NS}/deployments/2fauth"))

    def test_an_unreadable_version_refuses_rather_than_guesses(self):
        SETTINGS_HELPERS.forget_kube_version()
        self.addCleanup(SETTINGS_HELPERS.forget_kube_version)
        self.kube.fail("/version", 503, times=5)
        with self.assertRaises(ValueError):
            server.DEPLOY.run_deploy(self.cfg("2fauth"))
        self.assertEqual([], self.kube.writes)

    def test_the_build_every_path_shares_refuses_it(self):
        """Import (prepare_import), Compose (compose_preparation) and the App Store
        build the app with build_deployment before their first write."""
        at_version(self, self.kube, OLD)
        with self.assertRaises(ValueError):
            MANIFESTS.build_deployment(self.cfg("1password-connect", volumes=[]))
        dep, svc = MANIFESTS.build_deployment(self.cfg("password-connect", volumes=[]))
        self.assertEqual("password-connect", svc["metadata"]["name"])


COMPOSE = """services:
  2fauth:
    image: example/2fauth
    ports: ["8000:8000"]
  web:
    image: example/web
    ports: ["8080:80"]
"""


class Compose(unittest.TestCase):
    def setUp(self):
        plain_platform(self)
        self.enterContext(mock.patch.dict(AUTH._store_cache))   # settings read on the way fill it
        self.kube = self.enterContext(Kube())
        self.enterContext(mock.patch.object(server.HW, "features", return_value=[]))

    def report(self):
        return server.DEPLOY_ROUTES.compose_report({"text": COMPOSE, "namespace": NS})

    def test_the_preview_marks_the_service_whose_name_would_be_refused(self):
        at_version(self, self.kube, OLD)
        report = self.report()
        rows = {row["name"]: row for row in report["services"]}
        self.assertFalse(report["ok"])
        self.assertEqual([2], [e["line"] for e in rows["2fauth"]["errors"]])
        self.assertIn("app-2fauth", rows["2fauth"]["errors"][0]["message"])
        self.assertEqual([], rows["web"]["errors"])

    def test_on_1_36_the_file_is_fine(self):
        at_version(self, self.kube, RELAXED)
        report = self.report()
        self.assertTrue(report["ok"], report)


class ComposeApply(unittest.TestCase):
    """compose_apply end to end, with test_compose_apply's cluster and its run_deploy
    stand-in, which records each app it is asked to create."""
    setUp, apply, _deploy = (COMPOSE_TESTS.ComposeApplyTests.setUp, COMPOSE_TESTS.ComposeApplyTests.apply,
                             COMPOSE_TESTS.ComposeApplyTests._deploy)

    def get(self, path):
        if path == "/version":
            return {"major": "1", "gitVersion": self.version}
        return COMPOSE_TESTS.ComposeApplyTests.get(self, path)

    def at(self, version):
        self.version = version
        SETTINGS_HELPERS.forget_kube_version()
        self.addCleanup(SETTINGS_HELPERS.forget_kube_version)

    def test_the_whole_batch_is_refused_before_any_app_is_created(self):
        self.at(OLD)
        with self.assertRaisesRegex(ValueError, "app-2fauth"):
            self.apply({"text": COMPOSE, "namespace": NS})
        self.assertEqual([], self.created)

    def test_on_1_36_the_batch_is_created(self):
        self.at(RELAXED)
        result = self.apply({"text": COMPOSE, "namespace": NS})
        self.assertEqual({"ok": True, "created": ["2fauth", "web"]}, result)


class Import(unittest.TestCase):
    """An import end to end (/api/import/preview, then /api/import), with
    test_import_capacity's cluster; its ksend stand-in records every write. The
    read-only address choice before it (prepare_deploy) reads the whole network
    inventory, which that cluster does not hold, so it passes the body through, and
    no VIP is registered."""
    get = ROLLOUT_TESTS.RolloutCapacityTests.get
    call = IMPORT_TESTS.ImportCapacityTests.call

    def setUp(self):
        IMPORT_TESTS.ImportCapacityTests.setUp(self)
        self.enterContext(mock.patch.object(server.DEPLOY_ROUTES.SVC, "prepare_deploy", side_effect=lambda cfg: cfg))
        self.enterContext(mock.patch("homestead_vip_registry.registered", return_value=[]))

    def at(self, version):
        self.objects["/version"] = {"major": "1", "gitVersion": version}
        SETTINGS_HELPERS.forget_kube_version()
        self.addCleanup(SETTINGS_HELPERS.forget_kube_version)

    def named(self, name):
        return {**self.body, "name": name, "ports": [{"container": 8000, "host": 8000, "expose": True}]}

    def test_a_digit_first_import_is_refused_at_preview_and_at_import_with_no_writes(self):
        self.at(OLD)
        for path in ("/api/import/preview", "/api/import"):
            with self.subTest(path=path):
                response, writes, pvc, icons, jobs = self.call(path, self.named("2fauth"))
                self.assertNotEqual(200, response[0], response)
                self.assertIn("app-2fauth", str(response), response)
                for mutation in (writes, pvc, jobs):
                    mutation.assert_not_called()

    def test_on_1_36_the_same_import_reviews(self):
        self.at(RELAXED)
        response, writes, *_ = self.call("/api/import/preview", self.named("2fauth"))
        self.assertEqual(200, response[0], response)
        writes.assert_not_called()


if __name__ == "__main__":
    unittest.main()
