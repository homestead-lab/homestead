"""An upgrade has to finish itself: the probe reads scripts Homestead ships."""
import copy
import json
import os
import sys
import unittest
import urllib.error
from unittest import mock
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import homestead_probe as probe
sys.path.insert(0, str(Path(__file__).resolve().parent))
from rebind import keep_bound


class ShippedScriptTests(unittest.TestCase):
    def test_the_scripts_in_this_repo_compile(self):
        """If this breaks, an upgrade would push a broken probe to every node."""
        scripts = probe.shipped_scripts(ROOT / "server" / "probe")

        self.assertEqual({"probe.py", "smart.py", "homestead_http.py", "homestead_watchdog.py"}, set(scripts))
        for name, body in scripts.items():
            with self.subTest(script=name):
                compile(body, name, "exec")

    def test_a_missing_script_directory_is_not_an_exception(self):
        self.assertEqual({}, probe.shipped_scripts(ROOT / "server" / "nope"))

    def test_chart_ships_identical_topology_probe(self):
        self.assertEqual((ROOT / "server/probe/probe.py").read_text(encoding="utf-8"),
                         (ROOT / "charts/homestead/files/probe/probe.py").read_text(encoding="utf-8"))


class RenderedManifestTests(unittest.TestCase):
    """The file people apply and the objects Homestead installs are the same."""

    def test_the_checked_in_manifest_matches_what_the_code_describes(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import render_nodeprobe

        rendered = render_nodeprobe.render(render_nodeprobe.current_version())
        checked_in = (ROOT / "deploy" / "nodeprobe.yaml").read_text(encoding="utf-8")

        self.assertEqual(checked_in, rendered,
                         "run scripts/render_nodeprobe.py — the manifest is generated")

    def test_the_smart_sidecar_runs_this_release(self):
        containers = probe.manifest("9.9.9")[1]["spec"]["template"]["spec"]["containers"]
        smart = next(c for c in containers if c["name"] == "smart")

        self.assertEqual("ghcr.io/homestead-lab/homestead:9.9.9", smart["image"])

    def test_only_the_smart_sidecar_is_privileged(self):
        """The telemetry container reads sensors; it needs nothing special."""
        containers = probe.manifest("9.9.9")[1]["spec"]["template"]["spec"]["containers"]
        by_name = {c["name"]: c["securityContext"] for c in containers}

        self.assertTrue(by_name["smart"]["privileged"])
        self.assertNotIn("privileged", by_name["probe"])
        self.assertFalse(by_name["probe"]["allowPrivilegeEscalation"])
        self.assertEqual(["ALL"], by_name["probe"]["capabilities"]["drop"])


TOKEN = "/var/run/secrets/kubernetes.io/serviceaccount"


class TokenTests(unittest.TestCase):
    """The watchdog, in the probe container, is the one that asks Kubernetes."""

    def test_only_the_probe_container_reads_the_accounts_token(self):
        """Kubernetes puts the token in every container that mounts nothing over
        its folder, so each other container mounts an empty one there."""
        spec = probe.manifest("9.9.9")[1]["spec"]["template"]["spec"]
        self.assertNotIn("automountServiceAccountToken", spec, "the watchdog has the pod's own token")
        empty = {v["name"] for v in spec["volumes"] if "emptyDir" in v}
        covered = {c["name"]: [m["name"] in empty for m in c["volumeMounts"] if m["mountPath"] == TOKEN]
                   for c in spec["containers"]}
        self.assertEqual([], covered.pop("probe"))
        self.assertTrue(covered)
        for name, mounts in covered.items():
            self.assertEqual([True], mounts, name)

    def test_the_token_is_where_the_watchdog_reads_it(self):
        sys.path.insert(0, str(ROOT / "server" / "probe"))
        import homestead_watchdog
        self.assertEqual((TOKEN, TOKEN), (homestead_watchdog.SERVICE_ACCOUNT, probe.TOKEN_DIR))

    def test_the_manifest_and_the_chart_say_the_same_with_and_without_the_account(self):
        for path in ("deploy/nodeprobe.yaml", "charts/homestead/templates/nodeprobe.yaml"):
            with self.subTest(path):
                text = (ROOT / path).read_text(encoding="utf-8")
                text = text[text.index("kind: DaemonSet"):]
                self.assertNotIn("automountServiceAccountToken", text)
                self.assertEqual(1, text.count(f'mountPath: "{TOKEN}"'))
                self.assertGreater(text.index(TOKEN), text.index("- name: smart"))
                # Helm leaves out only the account's name with rbac.create false.
                for block in text.split("{{- if .Values.rbac.create }}")[1:]:
                    self.assertEqual("serviceAccountName: homestead-nodeprobe", block.split("{{- end }}")[0].strip())


class InstallTests(unittest.TestCase):
    """Installing is a decision, so Homestead does it only when asked."""

    def setUp(self):
        self.objects = {}
        self.sent = []
        keep_bound(self, probe, probe.NAMES)
        probe.bind(self._get, self._send, "lab")
        real = probe.shipped_scripts
        self.addCleanup(setattr, probe, "shipped_scripts", real)
        probe.shipped_scripts = lambda directory=None: {"probe.py": "x", "smart.py": "y"}

    def _get(self, path):
        key = path.split("?")[0]
        if key not in self.objects:
            raise urllib.error.HTTPError(path, 404, "missing", {}, None)
        return self.objects[key]

    def _send(self, method, path, body=None, **kwargs):
        self.sent.append((method, path.split("?")[0], body))
        return body or {}

    def test_install_creates_the_configmap_and_the_daemonset(self):
        result = probe.install("2.8.51")

        self.assertEqual("installed", result["state"])
        self.assertEqual(["/api/v1/namespaces/lab/configmaps",
                          "/apis/apps/v1/namespaces/lab/daemonsets"],
                         [p for _, p, _ in self.sent])
        daemonset = self.sent[1][2]
        self.assertEqual("homestead-nodeprobe", daemonset["metadata"]["name"])

    def test_installing_twice_is_refused_rather_than_duplicated(self):
        self.objects["/apis/apps/v1/namespaces/lab/daemonsets/homestead-nodeprobe"] = {
            "metadata": {"name": "homestead-nodeprobe"}}

        with self.assertRaisesRegex(ValueError, "already installed"):
            probe.install("2.8.51")
        self.assertEqual([], self.sent)

    def test_remove_takes_the_probe_away(self):
        result = probe.remove()

        self.assertEqual("absent", result["state"])
        deleted = [p for m, p, _ in self.sent if m == "DELETE"]
        self.assertIn("/apis/apps/v1/namespaces/lab/daemonsets/homestead-nodeprobe", deleted)
        self.assertFalse([p for p in deleted if "serviceaccounts" in p or "rbac" in p],
                         "the probe's account and Role ship with Homestead, and stay")

    def test_the_probe_gets_its_own_account_only_once_it_exists(self):
        probe.install("2.8.51")
        self.assertNotIn("serviceAccountName", self.sent[1][2]["spec"]["template"]["spec"],
                         "a pod naming a missing account never starts")
        self.sent.clear()
        self.objects.clear()
        self.objects["/api/v1/namespaces/lab/serviceaccounts/homestead-nodeprobe"] = {"metadata": {"name": "homestead-nodeprobe"}}
        probe.install("2.8.51")
        self.assertEqual("homestead-nodeprobe", self.sent[1][2]["spec"]["template"]["spec"]["serviceAccountName"])
        self.assertEqual(["/api/v1/namespaces/lab/configmaps", "/apis/apps/v1/namespaces/lab/daemonsets"],
                         [p for _, p, _ in self.sent], "Homestead creates no account, Role or binding")


class ProbeAccountTests(unittest.TestCase):
    """The probe's own account, Role and binding ship with Homestead
    (deploy.yaml, rbac.yaml, the chart); Homestead never writes them."""

    def docs(self, path):
        text = (ROOT / path).read_text(encoding="utf-8")
        return [d for d in text.split("\n---\n") if "name: homestead-nodeprobe\n" in d and "kind: DaemonSet" not in d
                and "kind: ConfigMap" not in d]

    def test_deploy_and_rbac_ship_the_account_and_a_role_reaching_homesteads_deployment_and_pods(self):
        for path in ("deploy/deploy.yaml", "deploy/rbac.yaml"):
            with self.subTest(path):
                docs = self.docs(path)
                self.assertEqual(["ServiceAccount", "Role", "RoleBinding"],
                                 [d.split("kind: ", 1)[1].split("\n", 1)[0] for d in docs])
                role = docs[1]
                self.assertIn("resources: [deployments]\n    resourceNames: [homestead]\n    verbs: [get]\n", role)
                self.assertIn("resources: [deployments/scale]\n    resourceNames: [homestead]\n    verbs: [patch]\n", role)
                self.assertIn("resources: [pods]\n    verbs: [get, list, delete]", role)
                self.assertNotIn("kind: ClusterRole", role, "a Role, so nothing outside Homestead's namespace")

    def test_the_install_files_say_what_homesteads_account_can_do(self):
        """The rule for every kind makes the account cluster-admin in effect: said
        where the rules begin, and no comment says a narrower one is a limit."""
        for path in ("deploy/deploy.yaml", "deploy/rbac.yaml", "charts/homestead/templates/rbac.yaml"):
            with self.subTest(path):
                text = (ROOT / path).read_text(encoding="utf-8")
                role = next(d for d in text.split("\n---\n") if "kind: ClusterRole\n" in d)
                self.assertIn('resources: ["*"]\n    verbs: [get, list, watch, create, update, patch, delete]', role)
                before = role.split("\nrules:\n")[0]
                self.assertIn("cluster-admin", before)
                self.assertIn("pods/exec", before)
                console = next(d for d in text.split("\n---\n") if "kind: Role\n" in d and "name: homestead-console" in d)
                self.assertIn("not a limit", console)
                self.assertNotIn("does not grant", " ".join(text.split()))

    def test_homestead_may_only_read_the_probes_account(self):
        import homestead_self as SELF
        rules = [r for r in SELF.desired_rules() if "serviceaccounts" in (r.get("resources") or [])]
        self.assertEqual([{"apiGroups": [""], "resources": ["serviceaccounts"], "resourceNames": ["homestead-nodeprobe"], "verbs": ["get"]}],
                         rules)


class ReconcileFixture(unittest.TestCase):
    def setUp(self):
        self.objects = {}
        self.sent = []
        keep_bound(self, probe, probe.NAMES)
        probe.bind(self._get, self._send, "lab")
        real = probe.shipped_scripts
        self.addCleanup(setattr, probe, "shipped_scripts", real)
        probe.shipped_scripts = lambda path=None: {
            "probe.py": "print(1)" + chr(10), "smart.py": "print(2)" + chr(10)}

    def _get(self, path):
        key = path.split("?")[0]
        if key not in self.objects:
            raise urllib.error.HTTPError(path, 404, "missing", {}, None)
        return self.objects[key]

    def _send(self, method, path, body=None, **kwargs):
        self.sent.append((method, path.split("?")[0], body))
        return body or {}

    def _install(self, name, scripts, version="2.8.49"):
        # As Kubernetes stores this release's DaemonSet, with a default of its own added.
        spec = copy.deepcopy(probe.manifest(version)[1]["spec"])
        spec["template"]["spec"]["containers"][0]["terminationMessagePath"] = "/dev/termination-log"
        spec["template"]["spec"]["dnsPolicy"] = "ClusterFirst"
        self.objects[f"/apis/apps/v1/namespaces/lab/daemonsets/{name}"] = {
            "metadata": {"name": name, "resourceVersion": "7"}, "spec": spec}
        self.objects[f"/api/v1/namespaces/lab/configmaps/{name}"] = {
            "metadata": {"name": name}, "data": scripts}


class ReconcileTests(ReconcileFixture):
    def test_an_out_of_date_probe_is_updated_and_restarted(self):
        self._install("homestead-nodeprobe", {"probe.py": "print(0)" + chr(10) + "",
                                              "smart.py": "print(0)" + chr(10) + ""})

        result = probe.reconcile("2.8.49")

        self.assertEqual("updated", result["state"])
        written = next(b for m, p, b in self.sent if m == "PUT" and "configmaps" in p)
        self.assertEqual("print(1)" + chr(10), written["data"]["probe.py"])
        self.assertIn(("PATCH", "/apis/apps/v1/namespaces/lab/daemonsets/homestead-nodeprobe"),
                      [(m, p) for m, p, _ in self.sent])

    def test_a_probe_from_before_its_account_gets_it_once_rbac_yaml_is_applied(self):
        self._install("homestead-nodeprobe", {"probe.py": "print(1)" + chr(10), "smart.py": "print(2)" + chr(10)})
        self.assertEqual("current", probe.reconcile("2.8.49")["state"], "no account yet: left as it is")
        self.objects["/api/v1/namespaces/lab/serviceaccounts/homestead-nodeprobe"] = {"metadata": {"name": "homestead-nodeprobe"}}
        result = probe.reconcile("2.8.49")
        self.assertIn("pod spec updated", result["detail"])
        patch = next(b for m, p, b in self.sent if m == "PATCH")
        self.assertEqual("homestead-nodeprobe", patch[1]["value"]["serviceAccountName"])

    def test_settings_shows_the_one_command_while_the_account_is_missing(self):
        self._install("homestead-nodeprobe", {"probe.py": "print(1)" + chr(10), "smart.py": "print(2)" + chr(10)})
        self.addCleanup(probe.ACCOUNT.__setitem__, 0, None)
        probe.reconcile("2.8.49")
        status = probe.status()
        self.assertIs(False, status["account"])
        self.assertRegex(status["account_command"],
                         r"^kubectl apply -f https://raw\.githubusercontent\.com/homestead-lab/homestead/v[0-9.]+(-dev\.\d+)?/deploy/rbac\.yaml$")
        self.objects["/api/v1/namespaces/lab/serviceaccounts/homestead-nodeprobe"] = {"metadata": {"name": "homestead-nodeprobe"}}
        probe.reconcile("2.8.49")
        self.assertNotIn("account_command", probe.status(), "gone once it is there")

    def test_on_a_helm_install_the_account_command_is_the_helm_upgrade(self):
        # deploy/rbac.yaml names lab/homestead: applied to a Helm install it
        # would rebind Homestead's own role away from Homestead.
        import homestead_self as SELF
        self._install("homestead-nodeprobe", {"probe.py": "print(1)" + chr(10), "smart.py": "print(2)" + chr(10)})
        self.addCleanup(probe.ACCOUNT.__setitem__, 0, None)
        self.addCleanup(SELF.bind, SELF.kget, SELF.ksend, SELF.NS, SELF.VERSION, SELF.DATA_DIR)
        SELF.bind(SELF.kget, SELF.ksend, "homestead", SELF.VERSION, SELF.DATA_DIR)
        probe.reconcile("2.8.49")
        with mock.patch.dict(os.environ, {"HOMESTEAD_HELM_RELEASE": "homestead"}):
            status = probe.status()
        self.assertRegex(status["account_command"], r"^helm upgrade homestead oci://\S+ -n homestead --version ")
        self.assertIn("Helm", status["account_note"])

    def test_a_probe_already_current_is_left_alone(self):
        self._install("homestead-nodeprobe", {"probe.py": "print(1)" + chr(10),
                                              "smart.py": "print(2)" + chr(10)})

        self.assertEqual("current", probe.reconcile("2.8.49")["state"])
        self.assertEqual([], self.sent, "no needless restart of every node's probe")

    def test_an_uninstalled_probe_is_not_installed_uninvited(self):
        """The SMART sidecar is privileged; running one is the operator's call."""
        result = probe.reconcile("2.8.49")

        self.assertEqual("absent", result["state"])
        self.assertEqual([], self.sent)

    def test_a_failed_read_is_unknown_not_absent(self):
        """installed() answers "" only on the API's own 404; None says it could not tell."""
        for failure in (urllib.error.HTTPError("/ds", 500, "down", {}, None), TimeoutError("timed out")):
            with self.subTest(failure=failure):
                probe.bind(lambda path, failure=failure: (_ for _ in ()).throw(failure), self._send, "lab")
                self.assertIsNone(probe.installed())
        probe.bind(self._get, self._send, "lab")
        self.assertEqual("", probe.installed())

    def test_a_probe_that_cannot_be_read_is_neither_installed_over_nor_reported_absent(self):
        probe.bind(lambda path: (_ for _ in ()).throw(TimeoutError("timed out")), self._send, "lab")

        self.assertEqual("unknown", probe.reconcile("2.8.49")["state"])
        with self.assertRaises(ValueError) as refused:
            probe.install("2.8.51")
        self.assertEqual([], self.sent)
        for text in (str(refused.exception), probe.status()["detail"]):
            self.assertIn("(timed out)", text)
            self.assertIn("Check Homestead's permissions and try again.", text)
            self.assertLess(len(text.split(". ")[0]), 90)

    def test_the_error_of_an_unread_probe_is_kept_apart_from_the_404(self):
        probe.bind(lambda path: (_ for _ in ()).throw(urllib.error.HTTPError("/ds", 403, "Forbidden", {}, None)), self._send, "lab")
        self.assertIsNone(probe.installed())
        self.assertIn("(HTTP 403)", probe.unread_reason())

    def test_other_keys_in_the_configmap_survive(self):
        self._install("homestead-nodeprobe", {"probe.py": "print(0)" + chr(10) + "",
                                              "smart.py": "print(0)" + chr(10) + "",
                                              "local.conf": "keep me"})

        probe.reconcile("2.8.49")

        written = next(b for m, p, b in self.sent if m == "PUT" and "configmaps" in p)
        self.assertEqual("keep me", written["data"]["local.conf"])


class PodSpecTests(ReconcileFixture):
    """An installed probe's pod spec follows the release too: its images, and
    the watchdog's record folder (homestead_watchdog.py)."""
    def _patches(self):
        return [b for m, p, b in self.sent if m == "PATCH" and isinstance(b, list)]

    def test_a_probe_on_the_stock_image_gets_this_releases_spec_and_keeps_its_additions(self):
        self._install("homestead-nodeprobe", {"probe.py": "print(1)" + chr(10), "smart.py": "print(2)" + chr(10)})
        spec = self.objects["/apis/apps/v1/namespaces/lab/daemonsets/homestead-nodeprobe"]["spec"]["template"]["spec"]
        spec["containers"][0]["image"] = "python:3.12-alpine"
        spec["containers"][0]["volumeMounts"] = spec["containers"][0]["volumeMounts"][:4]
        spec["volumes"] = [v for v in spec["volumes"] if v["name"] != "state"]
        spec["nodeSelector"] = {"kubernetes.io/os": "linux"}
        result = probe.reconcile("2.8.49")
        self.assertEqual("updated", result["state"])
        self.assertIn("pod spec updated", result["detail"])
        (patch,) = self._patches()
        self.assertEqual({"op": "test", "path": "/metadata/resourceVersion", "value": "7"}, patch[0])
        written = patch[1]["value"]
        self.assertEqual("ghcr.io/homestead-lab/homestead:2.8.49", written["containers"][0]["image"])
        self.assertIn({"name": "state", "mountPath": "/state"}, written["containers"][0]["volumeMounts"])
        self.assertIn({"name": "state", "hostPath": {"path": probe.STATE_DIR, "type": "DirectoryOrCreate"}}, written["volumes"])
        self.assertEqual({"kubernetes.io/os": "linux"}, written["nodeSelector"])

    def _spec(self):
        return self.objects["/apis/apps/v1/namespaces/lab/daemonsets/homestead-nodeprobe"]["spec"]["template"]["spec"]

    def _before(self, spec):
        """This pod spec as the release before wrote it: no container mounts anything over the token."""
        spec = copy.deepcopy(spec)
        for container in spec["containers"]:
            container["volumeMounts"] = [m for m in container["volumeMounts"] if m["mountPath"] != TOKEN]
        spec["volumes"] = [v for v in spec["volumes"] if "emptyDir" not in v]
        return spec

    def test_a_probe_from_the_release_before_keeps_the_token_in_the_probe_container_only(self):
        self._install("homestead-nodeprobe", {"probe.py": "print(1)" + chr(10), "smart.py": "print(2)" + chr(10)})
        daemonset = self.objects["/apis/apps/v1/namespaces/lab/daemonsets/homestead-nodeprobe"]
        daemonset["spec"]["template"]["spec"] = self._before(self._spec())
        self.assertIn("pod spec updated", probe.reconcile("2.8.49")["detail"])
        written = self._patches()[0][1]["value"]
        self.assertNotIn("automountServiceAccountToken", written)
        self.assertEqual({"probe": False, "smart": True},
                         {c["name"]: TOKEN in [m["mountPath"] for m in c["volumeMounts"]] for c in written["containers"]})

    def test_the_watchdog_keeps_its_token_when_homestead_goes_back_to_the_release_before(self):
        """That release writes its own containers and volumes over the installed
        pod spec and keeps every other field, one it does not know included."""
        self._install("homestead-nodeprobe", {"probe.py": "print(1)" + chr(10), "smart.py": "print(2)" + chr(10)})
        have = self._spec()
        before = self._before(have)
        after = {**have, "containers": before["containers"], "volumes": before["volumes"]}
        self.assertIsNot(False, after.get("automountServiceAccountToken"))
        self.assertEqual(before, after, "nothing of this release is left behind")

    def test_the_vm_placement_helper_stays_through_an_update(self):
        """Enabled in Settings, it is a third container in the same pods, on 9101."""
        self._install("homestead-nodeprobe", {"probe.py": "print(1)" + chr(10), "smart.py": "print(2)" + chr(10)})
        spec = self.objects["/apis/apps/v1/namespaces/lab/daemonsets/homestead-nodeprobe"]["spec"]["template"]["spec"]
        helper = {"name": "allocation", "image": "ghcr.io/homestead-lab/homestead:2.8.49",
                  "ports": [{"name": "allocation", "containerPort": 9101}],
                  "volumeMounts": [{"name": "allocation-no-token", "mountPath": "/var/run/secrets/kubernetes.io/serviceaccount",
                                    "readOnly": True}]}
        volume = {"name": "allocation-no-token", "emptyDir": {"medium": "Memory"}}
        spec["containers"].append(helper)
        spec["volumes"].append(volume)
        self.assertEqual("current", probe.reconcile("2.8.49")["state"])
        self.assertEqual([], self.sent, "nothing to change, so nothing restarts")
        probe.reconcile("2.8.50")
        written = self._patches()[0][1]["value"]
        self.assertEqual(["probe", "smart", "allocation"], [c["name"] for c in written["containers"]])
        self.assertEqual(helper, written["containers"][2])
        self.assertIn(volume, written["volumes"])

    def test_a_custom_image_is_kept(self):
        self._install("homestead-nodeprobe", {"probe.py": "print(1)" + chr(10), "smart.py": "print(2)" + chr(10)})
        spec = self.objects["/apis/apps/v1/namespaces/lab/daemonsets/homestead-nodeprobe"]["spec"]["template"]["spec"]
        spec["containers"][0]["image"] = "registry.example.com/my-probe:1"
        self.assertEqual("current", probe.reconcile("2.8.50")["state"])
        self.assertEqual([], self._patches())

    def test_a_probe_from_before_the_repository_moved_is_updated(self):
        """2.8.293's SMART sidecar runs ghcr.io/wjcloudy/homestead, the name
        from before homestead-lab: Homestead's own image, so it is updated."""
        self._install("homestead-nodeprobe", {"probe.py": "print(1)" + chr(10), "smart.py": "print(2)" + chr(10)})
        spec = self.objects["/apis/apps/v1/namespaces/lab/daemonsets/homestead-nodeprobe"]["spec"]["template"]["spec"]
        spec["containers"][0]["image"] = "python:3.12-alpine"
        spec["containers"][1]["image"] = "ghcr.io/wjcloudy/homestead:2.8.293"
        result = probe.reconcile("2.8.50")
        self.assertIn("pod spec updated", result["detail"])
        written = self._patches()[0][1]["value"]["containers"]
        self.assertEqual(["ghcr.io/homestead-lab/homestead:2.8.50"] * 2, [c["image"] for c in written])

    def test_the_watchdog_is_told_homesteads_data_without_restarting_the_probe(self):
        self._install("homestead-nodeprobe", {"probe.py": "print(1)" + chr(10), "smart.py": "print(2)" + chr(10)})
        self.objects["/api/v1/namespaces/lab/pods/homestead-7d9f8-abcde"] = {
            "metadata": {"ownerReferences": [{"kind": "ReplicaSet", "name": "homestead-7d9f8", "controller": True}]},
            "spec": {"volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": "homestead-data"}},
                                 {"name": "tmp", "emptyDir": {}}]}}
        with mock.patch.dict(os.environ, {"HOSTNAME": "homestead-7d9f8-abcde"}):
            result = probe.reconcile("2.8.49")
            self.assertEqual("updated", result["state"])
            written = next(b for m, p, b in self.sent if m == "PUT" and "configmaps" in p)
            self.assertEqual({"namespace": "lab", "deployment": "homestead", "claims": ["homestead-data"]},
                             json.loads(written["data"][probe.CONF]))
            self.assertEqual([], [p for m, p, b in self.sent if m == "PATCH"], "the probe rereads it: no restart")
            # Told once: the next start changes nothing.
            self.objects["/api/v1/namespaces/lab/configmaps/homestead-nodeprobe"]["data"] = written["data"]
            self.sent.clear()
            self.assertEqual("current", probe.reconcile("2.8.49")["state"])
            self.assertEqual([], self.sent)


if __name__ == "__main__":
    unittest.main()
