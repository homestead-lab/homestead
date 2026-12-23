"""The platform upgrade write must independently match the observed source and its signed route."""
import copy
import base64
import gzip
import json
import multiprocessing
import tempfile
import unittest
import urllib.error
from pathlib import Path
import sys
from unittest import mock
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_components as COMPONENTS
import homestead_live_combination as LIVE
import homestead_validated as VALIDATED
from test_combinations import entry
from test_components import Cluster, LH_VERSION_SETTING, helmchart, node
from test_validated_versions import Store, T, confirmed_now, newer, signed


def _request_platform_change_worker(directory, entered, proceed, attempts, outcomes):
    COMPONENTS.OPS.DATA_DIR = VALIDATED.DATA_DIR = directory
    VALIDATED.clock = confirmed_now    # a spawned process: the list it uses counts as confirmed
    def submit(_cfg):
        with attempts.get_lock():
            attempts.value += 1
        entered.set()
        if not proceed.wait(12):
            raise TimeoutError("test submit timed out")
    row = {"id":"multus","name":"Multus","installed":"v4.3.117","next":"v4.3.118","how":"helmchart"}
    with mock.patch.object(COMPONENTS, "_component", return_value=row), mock.patch.object(
            COMPONENTS, "helm_upgrade", side_effect=submit), mock.patch.object(COMPONENTS, "app_version", return_value=""):
        try:
            reply = COMPONENTS._upgrade_route(SimpleNamespace(body={"component":"multus", "to":"v4.3.118"}))
            outcomes.put(("accepted", reply["operation"]["id"]))
        except ValueError as error:
            outcomes.put(("held", str(error)))


class CrossWorkerTests(unittest.TestCase):
    def test_simultaneous_requests_from_separate_workers_dispatch_once(self):
        ctx = multiprocessing.get_context("spawn")
        with tempfile.TemporaryDirectory() as directory:
            entered, proceed, attempts, outcomes = ctx.Event(), ctx.Event(), ctx.Value("i", 0), ctx.Queue()
            workers = [ctx.Process(target=_request_platform_change_worker,
                       args=(directory,entered,proceed,attempts,outcomes)) for _ in range(2)]
            try:
                workers[0].start()
                self.assertTrue(entered.wait(10))
                workers[1].start()
                proceed.set()
                results = sorted(outcomes.get(timeout=15) for _ in workers)
                self.assertEqual(["accepted","held"], [kind for kind, _ in results])
                self.assertIn("current platform upgrade", results[1][1])
                self.assertEqual(1, attempts.value)
            finally:
                proceed.set()
                for worker in workers:
                    if worker.pid:
                        worker.join(5)
                        if worker.is_alive():
                            worker.terminate()
                            worker.join(5)


class AdmissionTests(Store):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(COMPONENTS.OPS, "DATA_DIR", VALIDATED.DATA_DIR))
        self.cluster = Cluster(self, {"distribution": "k3s", "longhorn": True},
                               node("one"), LH_VERSION_SETTING, helmchart("longhorn"))
        self.enterContext(mock.patch.object(VALIDATED, "settings", return_value={"platform":"validated", "host":"validated"}))
        self.source = entry(parts={"k3s":"v1.31.12+k3s1", "longhorn":"v1.8.1"})
        self.source["kernel_package_version"] = "7.0.0-44.44"
        self.dest = entry(parts={**self.source["parts"], "longhorn":"v1.8.2"}, parents=[self.source])
        self.review = {"source_id": VALIDATED.COMBINATIONS.observed_identity(self.source), "target_id": self.dest["id"]}
        self.answer = signed(newer(combinations=[self.source, self.dest]))
        VALIDATED.tick(now=T)

    def row(self):
        return next(r for r in COMPONENTS.report()["components"] if r["id"] == "longhorn")

    def test_unsupported_catalogue_and_offline_host_are_distinct_from_an_update_offer(self):
        with mock.patch.object(VALIDATED, "combination_catalog", return_value={}):
            empty = COMPONENTS.report()["installed_combination"]
        self.assertTrue(empty["no_catalogue"])
        self.assertNotIn("move", empty)
        with mock.patch.object(LIVE, "current", side_effect=LIVE.HostNotReady("one")):
            pending = COMPONENTS.report()["installed_combination"]
        self.assertEqual("one", pending["waiting_for"])
        self.assertNotIn("move", pending)
        self.assertNotIn("no_catalogue", pending)

    def test_differing_hosts_never_offer_an_individual_platform_upgrade(self):
        mismatch = LIVE.HostDifferences({"one": {"kernel": "k1"}, "two": {"kernel": "k2"}})
        with mock.patch.object(LIVE, "current", side_effect=mismatch):
            installed = COMPONENTS.report()["installed_combination"]
            self.assertFalse(self.row()["next"])
        self.assertEqual({"kernel": {"one": "k1", "two": "k2"}}, installed["host_differences"])
        self.assertNotIn("spec", installed)
        self.assertNotIn("move", installed)

    def test_admin_write_rechecks_and_accepts_only_the_signed_edge(self):
        with mock.patch.object(LIVE, "current", return_value=self.source), mock.patch.object(LIVE, "host_reader") as host:
            row = self.row()
            self.assertEqual(self.dest["id"], row["tested_upgrade"]["combination"])
            self.assertEqual("v1.8.2", row["next"])
            self.assertEqual("v1.8.2", COMPONENTS.upgrade("longhorn", "v1.8.2", self.review)["to"])
            self.assertEqual([False, True], [call.args[0] for call in host.call_args_list])

    def test_stale_or_missing_review_cannot_apply(self):
        with mock.patch.object(LIVE, "current", return_value=self.source):
            for stale in ({}, self.review | {"source_id": "old"}, self.review | {"target_id": "old"}):
                with self.subTest(stale=stale), self.assertRaisesRegex(ValueError, "differs from the review"):
                    COMPONENTS.upgrade("longhorn", "v1.8.2", stale)
        self.assertFalse(self.cluster.helm_calls)

    def test_changed_inventory_between_read_and_write_blocks_helm_even_with_ack(self):
        changed = {**self.source, "parts": {**self.source["parts"], "macvtap":"v0.13.2"}}
        with mock.patch.object(LIVE, "current", side_effect=[self.source, changed]):
            self.assertEqual("v1.8.2", self.row()["next"])
            with self.assertRaisesRegex(ValueError, "No signed tested combination"):
                COMPONENTS.upgrade("longhorn", "v1.8.2", {"accept_check":True,"platform":"custom"})
        self.assertEqual([], self.cluster.helm_calls)

    def test_unlisted_source_can_move_to_a_signed_static_set_with_only_fresh_test_evidence(self):
        target = dict(self.dest, upgrades_from=[])
        target.pop("supersedes")
        catalog = signed(newer(static_combinations=[target]))
        with mock.patch.object(VALIDATED, "current", return_value=(catalog, "downloaded")), \
                mock.patch.object(LIVE, "current", return_value=self.source):
            proof = self.row()["tested_upgrade"]
            self.assertEqual(target["install_run"], proof["install_run"])
            self.assertNotIn("run", proof)
            self.assertNotIn("upgrade_source", proof)
            self.assertEqual("v1.8.2", COMPONENTS.upgrade("longhorn", "v1.8.2", self.review)["to"])

    def test_unsigned_profile_and_unread_live_state_hold_the_update(self):
        with mock.patch.object(VALIDATED, "verify", return_value=False):
            self.assertEqual("", self.row()["next"])
        with mock.patch.object(LIVE, "current", side_effect=ValueError("missing host kernel")):
            self.assertIn("missing host kernel", self.row()["versions_note"])
            with self.assertRaisesRegex(ValueError, "missing host kernel"):
                COMPONENTS.upgrade("longhorn", "v1.8.2")
        self.assertEqual([], self.cluster.helm_calls)

    def test_request_rechecks_observed_source_even_if_the_target_is_still_eligible(self):
        changed = self.source | {"host": self.source["host"] | {"sysctls": self.source["host"]["sysctls"] | {"extra.setting": "1"}}}
        with mock.patch.object(LIVE, "current", return_value=changed), self.assertRaisesRegex(ValueError, "differs from the review"):
            COMPONENTS._upgrade_route(SimpleNamespace(body={"component": "longhorn", "to": "v1.8.2", **self.review}))
        self.assertFalse(self.cluster.helm_calls)

    def test_delayed_distribution_plans_recheck_the_binding_after_the_controller_is_ready(self):
        pending = {"ref": {"component": "cluster", "phase": "controller", "to": "v1.32.2+k3s1", "combination_review": self.review}}
        changed = {"next": "v1.32.2+k3s1", "tested_upgrade": {"source_id": "another-observed-stack", "combination": self.dest["id"]}}
        with mock.patch.object(COMPONENTS, "_controller_ready", return_value=True), mock.patch.object(COMPONENTS, "_component", return_value=changed), \
                mock.patch.object(COMPONENTS, "_write_plans") as write:
            status, _, message = COMPONENTS.status(pending)
        self.assertEqual("failed", status)
        self.assertIn("differs from the review", message)
        write.assert_not_called()

    def test_unwritable_operation_store_refuses_before_first_cluster_change(self):
        with mock.patch.object(LIVE, "current", return_value=self.source), mock.patch.object(
                COMPONENTS.OPS, "start", side_effect=OSError("operation disk full")):
            with self.assertRaisesRegex(OSError, "operation disk full"):
                COMPONENTS._upgrade_route(SimpleNamespace(body={"component":"longhorn", "to":"v1.8.2", **self.review}))
        self.assertEqual([], self.cluster.helm_calls)

    def test_lost_dispatch_reply_has_one_durable_job_and_second_request_never_resends(self):
        request = SimpleNamespace(body={"component":"longhorn", "to":"v1.8.2", **self.review})
        def remember(*args, unless):
            self.assertEqual(("platform-upgrade",), unless)
            self.cluster.jobs.append({"kind": args[0], "id":"one", "status":"queued", "ref": args[4]})
            return self.cluster.jobs[0]
        def uncertain(payload):
            self.assertEqual(payload["version"], self.cluster.jobs[0]["ref"]["to"].lstrip("v"))
            raise TimeoutError("reply lost")
        with mock.patch.object(LIVE, "current", return_value=self.source), mock.patch.object(
                COMPONENTS.OPS, "start", side_effect=remember), mock.patch.object(
                COMPONENTS.OPS, "record_phase") as update, mock.patch.object(
                COMPONENTS, "helm_upgrade", side_effect=uncertain) as write:
            with self.assertRaisesRegex(ValueError, "in Jobs"):
                COMPONENTS._upgrade_route(request)
            with self.assertRaisesRegex(ValueError, "current platform upgrade"):
                COMPONENTS._upgrade_route(request)
            self.assertEqual(1, write.call_count)
            self.assertEqual("one", update.call_args.args[0])


class InventoryTests(unittest.TestCase):
    def test_move_preview_only_offers_the_same_signed_step_as_the_upgrade_handler(self):
        source = entry()
        proposed = {**source, "id": "target"}
        current = {"id": "cdi", "validation_part": "cdi", "how": "helmchart", "next": "v1.67.0",
                   "tested_upgrade": {"source_id": "observed", "combination": "target"}}
        route = {"status": "direct", "target_id": "target", "steps": [
            {"part": "cdi", "to": "v1.67.0", "combination": "target"}]}
        with mock.patch.object(VALIDATED, "settings", return_value={"platform": "validated"}), mock.patch.object(
                COMPONENTS, "report", return_value={"installed_combination": {"spec": source}, "components": [current]}), mock.patch.object(
                COMPONENTS, "releases", return_value=(["v1.67.0"], "")), mock.patch.object(
                VALIDATED, "combination_catalog", return_value={"static_combinations": [proposed]}), mock.patch(
                "homestead_combination_paths.plan", side_effect=lambda *a, **kw: dict(route)):
            request = SimpleNamespace(query={"target": ["target"]})
            preview = COMPONENTS._path_route(request)
            self.assertEqual(("cdi", "observed"), (preview["next_component"], preview["next_source_id"]))
            current["tested_upgrade"]["combination"] = "newer-target"
            self.assertNotIn("next_component", COMPONENTS._path_route(request))

    def setUp(self):
        self.host = entry()["host"]
        self.nodes = [{"metadata":{"name":"n1"}, "status":{"conditions":[{"type":"Ready","status":"True"}],
                       "nodeInfo":{"kubeletVersion":"v1.37.3+k3s1"}}}]
        self.api = {"/api/v1/nodes":{"items":self.nodes}, "/apis":{"groups":[{"name":"apps"}]},
                    "/apis/apps/v1/daemonsets":{"items":[]}}

    def read(self, path):
        if path in self.api:
            return self.api[path]
        raise urllib.error.HTTPError(path, 404, "not found", {}, None)

    def spec(self):
        return LIVE.current(self.read, COMPONENTS.NETWORK_PARTS, lambda *_: self.host)

    def test_absent_optional_parts_and_mixed_distribution_hosts(self):
        spec = self.spec()
        self.assertEqual({"k3s":"v1.37.3+k3s1"}, spec["parts"])
        self.assertEqual("single-node", spec["topology"])
        other = copy.deepcopy(self.nodes[0])
        other["metadata"]["name"] = "n2"
        other["status"]["nodeInfo"]["kubeletVersion"] = "v1.37.2+k3s1"
        self.nodes.append(other)
        with self.assertRaisesRegex(ValueError, "single Kubernetes distribution"):
            self.spec()

    def test_rolling_distribution_accepts_only_the_exact_intermediate_inventory(self):
        for name in ("n2", "n3"):
            other = copy.deepcopy(self.nodes[0])
            other["metadata"]["name"] = name
            other["status"]["nodeInfo"]["kubeletVersion"] = "v1.37.2+k3s1"
            self.nodes.append(other)
        for node in self.nodes:
            node["metadata"]["labels"] = {"node-role.kubernetes.io/control-plane": "true", "node-role.kubernetes.io/etcd": "true"}
        versions = {n["metadata"]["name"]: n["status"]["nodeInfo"]["kubeletVersion"] for n in self.nodes}
        def rolling():
            return LIVE.current(self.read, COMPONENTS.NETWORK_PARTS, lambda *_: self.host, rolling=(versions, versions["n2"]))
        self.assertEqual({"k3s": versions["n2"]}, rolling()["parts"])
        with self.assertRaisesRegex(ValueError, "single Kubernetes distribution"):
            self.spec()
        self.nodes[2]["status"]["nodeInfo"]["kubeletVersion"] = versions["n1"]
        with self.assertRaisesRegex(ValueError, "update order"):
            rolling()

    def test_mixed_kernels_list_every_host_and_preserve_rolling_checks(self):
        for name in ("n2", "n3"):
            item = copy.deepcopy(self.nodes[0])
            item["metadata"]["name"] = name
            self.nodes.append(item)
        for node in self.nodes:
            node["metadata"]["labels"] = {"node-role.kubernetes.io/control-plane": "", "node-role.kubernetes.io/etcd": ""}
        versions = {"n1": "7.0.0-43-generic", "n2": "7.0.0-38-generic", "n3": "7.0.0-38-generic"}
        def facts(name, info):
            return {**self.host, "kernel": versions[name], "kernel_package_version": versions[name] + ".1"}
        with self.assertRaises(LIVE.HostDifferences) as mismatch:
            LIVE.current(self.read, COMPONENTS.NETWORK_PARTS, facts)
        self.assertEqual({"kernel": versions}, mismatch.exception.differences)
        target = entry(parts={"k3s":"v1.37.4+k3s1"}, topology="three-server-ha")
        target["kernel_package_version"] = "7.0.0-44.44"
        def compare(row):
            return COMPONENTS._newer_kernel_set({"ha_combinations":[row]}, mismatch.exception.platform, versions.values())
        self.assertEqual({"id":target["id"], "kernel":"7.0.0-44-generic", "changes":target["parts"], "requires_disk_check":False},
                         compare(target))
        self.assertIsNone(compare(dict(target, withdrawn=True)))
        self.assertIsNone(compare(dict(target, parts={"k3s":"v1.37.2+k3s1"})))
        self.assertIsNone(compare(dict(target, host=dict(self.host, kernel="7.0.0-42-generic"))))
        self.assertIsNone(compare(dict(target, host=dict(self.host, arch="arm64"))))
        self.assertIsNone(compare(dict(target, kernel_package_version=None)))
        self.assertIsNone(compare(dict(target, topology="single-node")))
        self.assertIsNone(compare(dict(target, parts={**target["parts"], "cdi":"v1.67.0"})))
        hosts = {}
        LIVE.current(self.read, COMPONENTS.NETWORK_PARTS, facts, kernel_hosts=hosts)
        self.assertEqual({n: (v, v + ".1") for n, v in versions.items()}, hosts)
        self.nodes[-1]["status"]["conditions"] = []
        with self.assertRaises(LIVE.HostNotReady):
            LIVE.current(self.read, COMPONENTS.NETWORK_PARTS, facts)

    def test_only_changed_host_fields_are_reported(self):
        other = {**self.host, "arch": "arm64", "kernel_package_version": "different",
                 "sysctls": {**self.host["sysctls"], "net.example": "1"}}
        fields = LIVE.HostDifferences({"one": self.host, "two": other}).differences
        self.assertEqual({"arch", "kernel_package_version", "net.example"}, set(fields))
        self.assertEqual({"one": None, "two": "1"}, fields["net.example"])

    def test_unread_optional_chart_never_means_not_installed(self):
        def denied(path):
            if path.endswith("/helmcharts"):
                raise urllib.error.HTTPError(path, 403, "cannot inspect chart", {}, None)
            return self.read(path)
        with self.assertRaises(urllib.error.HTTPError):
            LIVE.current(denied, COMPONENTS.NETWORK_PARTS, lambda *_: self.host)

    def test_active_install_blocks_review_without_suggesting_a_restart(self):
        facts = dict(id="ubuntu", version="26.04", arch="amd64", kernel="7.0.0-38-generic", boot_id="first",
                     sysctl={LIVE.APPARMOR: "0"}, reboot_for="linux-image-7.0.0-43-generic")
        info = dict(bootID="first", kernelVersion=facts["kernel"], architecture="amd64")
        for updating, node in ((True, None), (False, "n1")):
            with mock.patch.object(LIVE.HOST_OS, "facts_by_host", return_value={"n1": dict(facts, upgrading=updating)}):
                with self.assertRaises(LIVE.HostUpdatePending) as pending:
                    LIVE.host_reader()("n1", info)
                self.assertEqual(pending.exception.restart_node, node)
                self.assertEqual("restart" in str(pending.exception), not updating)
                if not updating:
                    self.assertIn("Kernel 7.0.0-43-generic is pending on n1", str(pending.exception))
                    self.assertIn("Compatibility after restart is unconfirmed", str(pending.exception))
        multiple = "linux-image-7.0.0-43-generic linux-image-7.0.0-48-generic"
        self.assertIn("A kernel change", str(LIVE.HostUpdatePending("n1", False, multiple)))

    def test_unready_or_unknown_host_refuses_comparison(self):
        self.nodes[0]["status"]["conditions"][0]["status"] = "Unknown"
        with self.assertRaisesRegex(LIVE.HostNotReady, "must be Ready") as pending:
            self.spec()
        self.assertEqual("n1", pending.exception.node)
        with mock.patch.object(LIVE.HOST_OS, "facts_by_host", return_value={}):
            with self.assertRaisesRegex(ValueError, "Refresh Host OS"):
                LIVE.host_reader()("n1", {})

    def test_ready_macvtap_with_a_bare_or_foreign_image_is_not_a_version_observation(self):
        ds = {"metadata":{"name":"macvtap-cni","namespace":"kube-system","generation":1},
              "status":{"desiredNumberScheduled":1,"updatedNumberScheduled":1,"numberReady":1,"observedGeneration":1},
              "spec":{"template":{"spec":{"containers":[{"name":"macvtap-cni","image":"v0.13.2"}]}}}}
        self.api["/apis/apps/v1/daemonsets"]["items"].append(ds)
        with self.assertRaisesRegex(ValueError, "macvtap version"):
            self.spec()
        ds["spec"]["template"]["spec"]["containers"][0]["image"] = "quay.io/kubevirt/macvtap-cni:v0.13.2"
        self.assertEqual("v0.13.2", self.spec()["parts"]["macvtap"])

    def test_same_name_chart_from_another_repository_cannot_verify_a_combination(self):
        chart = {"spec":{"repo":"https://elsewhere.example","chart":"rke2-multus"}}
        with self.assertRaisesRegex(ValueError, "upstream repository"):
            LIVE._helm(self.read, "multus", [], chart)

    def test_chart_software_override_blocks_even_when_chart_version_is_unchanged(self):
        defaults = {"image":{"repository":"upstream","tag":"tested"}}
        self.assertTrue(LIVE._image_override({"image":{"tag":"custom"}}, defaults))
        self.assertTrue(LIVE._image_override({"global":{"systemDefaultRegistry":"somewhere.test"}}, {}))
        self.assertFalse(LIVE._image_override({"image":{"tag":"tested"}, "imagePullSecrets":["guest"]}, defaults))

    def test_network_agent_and_init_images_match_the_daemonsets_in_the_deployed_helm_manifest(self):
        for part, version in (("kube-vip", "0.11.2"), ("multus", "v4.3.118")):
            index, chart = LIVE.PARTS.CHART_INDEX[part]
            namespace = "custom-network"
            annotations = {"meta.helm.sh/release-name": part, "meta.helm.sh/release-namespace": namespace}
            pod = {"containers": [{"name": "agent", "image": "registry.example/agent:1.2"}],
                   "initContainers": [{"name": "install-cni", "image": "registry.example/cni@sha256:" + "a" * 64}]}
            ds = {"kind": "DaemonSet", "apiVersion":"apps/v1", "metadata":{"name": part}, "spec":{"template":{"spec": pod}}}
            release = {"name": part, "namespace": namespace, "info": {"status": "deployed"},
                       "chart": {"metadata": {"name": chart, "version": version}},
                       "manifest": "---\n# Source: chart/config.yaml\napiVersion: v1\nkind: ConfigMap\nmetadata: {name: config}\n"
                       + "---\n# Source: chart/daemonset.yaml\n" + LIVE.YAML.dump(ds)}
            live = copy.deepcopy(ds)
            live["metadata"].update(namespace=namespace, generation=2, annotations=annotations)
            live["status"] = {"observedGeneration":2,"numberReady":3,"desiredNumberScheduled":3,"updatedNumberScheduled":3}
            entry = {"spec":{"chart":chart, "repo":index.rsplit("/", 1)[0], "targetNamespace":namespace, "version":version}}
            def match(workloads, record):
                with mock.patch.object(LIVE.HELM, "decode", return_value=record):
                    return LIVE._helm(lambda _: {"items":[{"metadata":{"labels":{"version":"4"}}}]}, part, workloads, entry)
            with self.subTest(part=part):
                self.assertEqual(version, match([live], release))
                # The container runtime can expand Docker Hub's implicit registry and official library.
                for short, full in (("busybox:1.36","docker.io/library/busybox:1.36"),
                                    ("rancher/multus:v4","docker.io/rancher/multus:v4")):
                    normalized = copy.deepcopy(live)
                    normalized["spec"]["template"]["spec"]["containers"][0]["image"] = full
                    equivalent = release | {"manifest": release["manifest"].replace("registry.example/agent:1.2", short)}
                    self.assertEqual(version, match([normalized], equivalent))
                    normalized["spec"]["template"]["spec"]["containers"][0]["image"] = full.replace("docker.io/", "quay.io/")
                    with self.assertRaisesRegex(ValueError, "container images"):
                        match([normalized], equivalent)
                for kind in ("containers", "initContainers"):
                    drift = copy.deepcopy(live)
                    drift["spec"]["template"]["spec"][kind][0]["image"] = "registry.example/different:1.2"
                    with self.assertRaisesRegex(ValueError, "container images"):
                        match([drift], release)
                missing = copy.deepcopy(live)
                del missing["spec"]["template"]["spec"]["initContainers"]
                with self.assertRaisesRegex(ValueError, "container images"):
                    match([missing], release)
                for manifest in ("", release["manifest"] + "\n" + release["manifest"], json.dumps(ds | {
                        "metadata": {"name":part,"namespace":"different"}})):
                    with self.assertRaisesRegex(ValueError, "deployed chart"):
                        match([live], release | {"manifest": manifest})
                extra = copy.deepcopy(live)
                extra["metadata"]["name"] += "-cni"
                with self.assertRaisesRegex(ValueError, "deployed chart"):
                    match([live, extra], release)

    def test_real_kube_vip_helm_release_matches_the_running_workload(self):
        # helm template kube-vip kube-vip-0.11.1.tgz -n kube-system using
        # homestead_addons.kube_vip_values("ens3", True). Keep the original
        # formatting, notably the stand-alone empty resources collection.
        manifest = (Path(__file__).parent / "fixtures/kube-vip-0.11.1-daemonset.yaml").read_text(encoding="utf-8")
        version, namespace = "0.11.1", "kube-system"
        name = "kube-vip"
        record = {"name": name, "namespace": namespace, "info": {"status": "deployed"}, "manifest": manifest,
                  "chart": {"metadata": {"name": name, "version": version, "appVersion": "v1.2.3"}}}
        payload = base64.b64encode(base64.b64encode(gzip.compress(json.dumps(record).encode()))).decode()
        secret = {"metadata": {"labels": {"version": "1"}}, "data": {"release": payload}}
        selector = "/api/v1/namespaces/kube-system/secrets?labelSelector=owner%3Dhelm%2Cname%3Dkube-vip"
        read = {selector: {"items": [secret]}}.__getitem__
        chart = {"spec": {"repo": "https://kube-vip.github.io/helm-charts", "chart": name,
                          "targetNamespace": namespace, "version": version}}
        container = {"name": name, "image": "ghcr.io/kube-vip/kube-vip:v1.2.3"}
        live = {"metadata": {"namespace": namespace, "name": name, "generation": 1, "annotations": {
                    "meta.helm.sh/release-name": name, "meta.helm.sh/release-namespace": namespace}},
                "spec": {"template": {"spec": {"containers": [container]}}},
                "status": {"observedGeneration": 1, "numberReady": 1, "desiredNumberScheduled": 1, "updatedNumberScheduled": 1}}
        self.assertEqual(version, LIVE._helm(read, name, [live], chart))
        container["image"] = "example.org/kube-vip/kube-vip:v1.2.3"
        with self.assertRaisesRegex(ValueError, "container images"):
            LIVE._helm(read, name, [live], chart)

    def test_upstream_manifest_and_packaged_helm_operator_require_the_observed_release_and_ready_deployment(self):
        for part, name, ver, field, group, path in (
                ("kubevirt", "virt-operator", "v1.10.0", "observedKubeVirtVersion", "kubevirt.io", "v1/kubevirts"),
                ("cdi", "cdi-operator", "v1.66.1", "observedVersion", "cdi.kubevirt.io", "v1beta1/cdis")):
            self.api["/apis"]["groups"] = [{"name":group}, {"name":"helm.cattle.io"}]
            release_name = "homestead-" + part
            cr = {"metadata":{"name":part}, "spec":{}, "status":{"phase":"Deployed",field:ver}}
            if part == "kubevirt":
                cr["metadata"]["namespace"] = part
            dep = {"kind":"Deployment","apiVersion":"apps/v1","metadata":{"name":name,"namespace":part,"generation":2},
                   "spec":{"replicas":2,"template":{"spec":{"containers":[{"name":name,"image":f"quay.io/kubevirt/{name}:{ver}"}]}}},
                   "status":{"replicas":2,"readyReplicas":2,"availableReplicas":2,"updatedReplicas":2,"observedGeneration":2}}
            charts = self.api["/apis/helm.cattle.io/v1/namespaces/kube-system/helmcharts"] = {"items":[]}
            self.api["/apis/" + group + "/" + path] = {"items":[cr]}
            self.api[f"/apis/apps/v1/namespaces/{part}/deployments/{name}"] = dep
            with self.subTest(part=part):
                self.assertEqual(ver, self.spec()["parts"][part])
                operator = dep["spec"]["template"]["spec"]["containers"][0]
                for image in (f"example.org/{name}:{ver}", f"quay.io/kubevirt/{name}:v1.0.1",
                              f"quay.io/kubevirt/{name}@sha256:" + "a" * 64):
                    with mock.patch.dict(operator, image=image), self.assertRaisesRegex(ValueError, "upstream release"):
                        self.spec()
                for bad in ({"readyReplicas":1},{"updatedReplicas":1},{"observedGeneration":1}):
                    with mock.patch.dict(dep["status"], bad), self.assertRaisesRegex(ValueError, "deployment to be ready"):
                        self.spec()
                with mock.patch.dict(dep["metadata"],labels={"app.kubernetes.io/managed-by":"unknown"}), self.assertRaisesRegex(ValueError, "owner"):
                    self.spec()
                chart = {"metadata":{"name":release_name},"spec":{"chartContent":"encoded", "targetNamespace":"kube-system"}}
                charts["items"].append(chart)
                for obj in (cr, dep):
                    obj["metadata"]["annotations"] = {"meta.helm.sh/release-name":release_name,
                                                      "meta.helm.sh/release-namespace":"kube-system"}
                self.api[f"/api/v1/namespaces/kube-system/secrets?labelSelector=owner%3Dhelm%2Cname%3D{release_name}"] = {
                    "items":[{"metadata":{"labels":{"version":"1"}}}]}
                release = {"name":release_name,"namespace":"kube-system","info":{"status":"deployed"},
                           "chart":{"metadata":{"name":part,"version":ver[1:],"appVersion":ver}}, "manifest":json.dumps(dep)}
                with mock.patch.object(LIVE.HELM,"decode",return_value=release):
                    self.assertEqual(ver, self.spec()["parts"][part])
                    with mock.patch.dict(release["chart"]["metadata"], appVersion="v1.0.1"), self.assertRaisesRegex(ValueError, "Helm release"):
                        self.spec()
                    with mock.patch.dict(cr["metadata"]["annotations"], {"meta.helm.sh/release-name":"other"}), self.assertRaisesRegex(ValueError, "Helm owner"):
                        self.spec()

    def test_image_release_label_must_match_the_actual_build(self):
        with mock.patch.dict(LIVE.os.environ, {"HOMESTEAD_VERSION":"0.0.0"}):
            with self.assertRaisesRegex(ValueError, "different release"):
                self.spec()


if __name__ == "__main__":
    unittest.main()
