import sys
import unittest
import urllib.error
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "tests"))

import homestead_multus as MULTUS
import homestead_platform as PLATFORM
from rebind import keep_bound


def isolate(test):
    """Start each test unbound with an empty cache, and put back afterwards the kget
    and cache that were there before: server binds PLATFORM.kget once, at import, so
    leaving it None fails every later test that detects the platform (the page
    snapshot's, in a reversed-order run)."""
    keep_bound(test, PLATFORM)
    saved = dict(PLATFORM._cached)
    test.addCleanup(lambda: (PLATFORM._cached.clear(), PLATFORM._cached.update(saved)))
    PLATFORM.bind(None)
    PLATFORM._cached.update(at=0.0, value=None, failed_at=0.0)


def fake(groups, kubelet, daemonsets=(), extra=None):
    extra = extra or {}

    def get(path):
        if path == "/apis":
            return {"groups": [{"name": g} for g in groups]}
        if path == "/api/v1/nodes":
            return {"items": [{"metadata": {"name": "n1", "labels": {"node-role.kubernetes.io/control-plane": "true"}},
                               "status": {"nodeInfo": {"kubeletVersion": kubelet, "architecture": "amd64"},
                                          "addresses": [{"type": "InternalIP", "address": "10.0.0.5"}]}}]}
        if path in extra:
            return extra[path]
        if path == "/apis/apps/v1/namespaces/kube-system/daemonsets":
            return {"items": [{"metadata": {"name": d}} for d in daemonsets]}
        raise urllib.error.HTTPError(path, 404, "missing", None, None)
    return get


class PlatformTests(unittest.TestCase):
    def setUp(self):
        isolate(self)

    def use(self, *args, **kw):
        PLATFORM.bind(fake(*args, **kw))
        PLATFORM._cached.update(at=0.0, value=None)
        return PLATFORM.detect()

    def test_harvester_keeps_kube_vip_whatever_else_is_installed(self):
        p = self.use({"harvesterhci.io", "longhorn.io", "kubevirt.io", "helm.cattle.io", "metallb.io"}, "v1.31.4+rke2r1")
        self.assertEqual(("harvester", "kube-vip", True, True), (p["distribution"], p["load_balancer"], p["longhorn"], p["kubevirt"]))
        self.assertEqual({"kube-vip.io/loadbalancerIPs": "192.0.2.242"}, PLATFORM.vip_annotations("192.0.2.242"))

    def test_a_plain_k3s_cluster(self):
        p = self.use({"helm.cattle.io"}, "v1.31.4+k3s1", daemonsets=("svclb-traefik-abc",))
        self.assertEqual(("k3s", "servicelb", False, False, ["10.0.0.5"]),
                         (p["distribution"], p["load_balancer"], p["longhorn"], p["kubevirt"], p["control_plane"]))
        guide = PLATFORM.join_guide()
        self.assertIn("K3S_URL=https://10.0.0.5:6443", guide["agent"])
        self.assertIn('INSTALL_K3S_VERSION="v1.31.4+k3s1"', guide["agent"])
        self.assertEqual("/var/lib/rancher/k3s/server/node-token", guide["token_file"])

    def test_metallb_gets_its_own_annotations_and_pools(self):
        self.use({"metallb.io"}, "v1.30.2", extra={"/apis/metallb.io/v1beta1/ipaddresspools": {"items": [
            {"metadata": {"name": "lan"}, "spec": {"addresses": ["192.0.2.240-192.0.2.250", "10.9.0.0/28"]}}]}})
        self.assertEqual({"metallb.universe.tf/loadBalancerIPs": "192.0.2.241", "metallb.universe.tf/allow-shared-ip": "homestead"},
                         PLATFORM.vip_annotations("192.0.2.241"))
        pools = PLATFORM.metallb_pools()
        self.assertEqual([{"rangeStart": "192.0.2.240", "rangeEnd": "192.0.2.250"}, {"subnet": "10.9.0.0/28"}],
                         pools[0]["spec"]["ranges"])
        self.assertEqual({}, PLATFORM.vip_annotations(""))

    def test_rke2_with_its_servicelb_on_has_kube_vip_take_only_its_class(self):
        # Homestead's installer turns RKE2's ServiceLB on: kube-vip beside it
        # must take only its own class, or it announces the nodes' addresses.
        p = self.use({"helm.cattle.io"}, "v1.31.4+rke2r1", daemonsets=("svclb-homestead-abc", "rke2-canal"))
        self.assertTrue(p["servicelb"])
        self.assertEqual("servicelb", p["load_balancer"])

    def test_rke2_without_servicelb_has_none(self):
        p = self.use({"helm.cattle.io"}, "v1.31.4+rke2r1", daemonsets=("rke2-canal",))
        self.assertFalse(p["servicelb"])

    def test_rke2_join_uses_the_supervisor_port(self):
        self.use(set(), "v1.31.4+rke2r1")
        guide = PLATFORM.join_guide()
        self.assertIn("server: https://10.0.0.5:9345", guide["config"])

    def test_join_storage_reads_both_existing_layouts_without_a_default(self):
        path = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system/settings/default-data-path"
        for value in ("/mnt/longhorn-os", "/var/lib/longhorn", "/custom/data"):
            self.use({"longhorn.io"}, "v1.31.4+k3s1", extra={path: {"value": value}})
            guide = PLATFORM.join_guide()
            self.assertEqual(value, guide["storage_path"])
            self.assertEqual(value != "/custom/data", guide["storage_supported"])
            self.assertIn(f"/v{PLATFORM.VERSION}/", guide["installer_url"])
        for error in (OSError("timeout"), urllib.error.HTTPError(path, 403, "forbidden", None, None)):
            with mock.patch.object(PLATFORM, "kget", side_effect=error):
                setting = PLATFORM.join_storage()
            self.assertIsNone(setting["storage_path"])
            self.assertFalse(setting["storage_supported"])

    def with_args(self, args):
        node = {"metadata": {"name": "n1", "labels": {"node-role.kubernetes.io/control-plane": "true"},
                             "annotations": {"k3s.io/node-args": args}},
                "status": {"nodeInfo": {"kubeletVersion": "v1.31.4+k3s1", "architecture": "amd64"},
                           "addresses": [{"type": "InternalIP", "address": "192.0.2.5"}],
                           "conditions": [{"type": "Ready", "status": "True"}]}}
        PLATFORM.bind(lambda path: {"items": [node]} if path == "/api/v1/nodes" else fake({"helm.cattle.io"}, "v1.31.4+k3s1")(path))
        PLATFORM._cached.update(at=0.0, value=None)
        return PLATFORM.join_guide()

    def test_a_tiebreaker_joins_as_a_server_with_its_taint_and_label(self):
        guide = self.with_args('["server","--cluster-init"]')
        self.assertIn("sh -s - server --server https://192.0.2.5:6443", guide["tiebreaker"])
        self.assertIn("--node-taint node-role/tiebreaker=true:NoSchedule --node-label node-role/tiebreaker=true", guide["tiebreaker"])
        self.assertNotIn("node-role/tiebreaker", guide["server_join"])
        self.assertIn("K3S_URL=https://192.0.2.5:6443", guide["agent"])
        self.assertIn("HS_ROLE=tiebreaker sh -s -- --check", guide["check"])

    def test_cluster_wide_settings_are_copied_in_both_forms(self):
        guide = self.with_args('["server","--cluster-init","--disable","traefik","--disable=servicelb",'
                               '"--default-local-storage-path=/data/local","--cluster-cidr","10.42.0.0/16",'
                               '"--secrets-encryption","--node-ip","192.0.2.5","--node-name","n1"]')
        self.assertEqual(["--disable", "traefik", "--disable", "servicelb", "--default-local-storage-path", "/data/local",
                          "--cluster-cidr", "10.42.0.0/16", "--secrets-encryption"], guide["shared_settings"])
        self.assertTrue(guide["settings_known"])
        self.assertIn("--default-local-storage-path /data/local", guide["server_join"])
        self.assertNotIn("--node-ip", guide["server_join"])
        self.assertNotIn("--node-name", guide["server_join"])

    def test_tokens_and_datastore_secrets_are_never_copied(self):
        guide = self.with_args('["server","--token","********","--agent-token=secret",'
                               '"--datastore-endpoint","postgres://u:p@db.example.com/k3s"]')
        for leaked in ("secret", "postgres", "********", "--token", "--agent-token", "--datastore-endpoint"):
            self.assertNotIn(leaked, guide["server_join"] + guide["tiebreaker"], leaked)

    def test_a_switch_a_server_turned_off_is_not_copied_as_on(self):
        guide = self.with_args('["server","--embedded-registry=false","--secrets-encryption=true","--disable-kube-proxy=0"]')
        self.assertEqual(["--secrets-encryption"], guide["shared_settings"])

    def test_a_value_with_a_space_is_quoted(self):
        guide = self.with_args('["server","--default-local-storage-path","/mnt/my data"]')
        self.assertIn("--default-local-storage-path '/mnt/my data'", guide["server_join"])

    def test_no_readable_settings_says_so(self):
        guide = self.with_args("not json")
        self.assertEqual(([], False), (guide["shared_settings"], guide["settings_known"]))
        self.assertIn("--default-local-storage-path", guide["shared_flags"])


def failing(path_failing, base, error=None):
    """base, except that one read fails the way a timeout or a 500 does."""
    def get(path):
        if path == path_failing:
            raise error or OSError("timed out")
        return base(path)
    return get


class FailedReadTests(unittest.TestCase):
    """A read that failed is not "absent", and is never kept as the answer (#620)."""
    LONGHORN_K3S = ({"helm.cattle.io", "longhorn.io", "kubevirt.io"}, "v1.31.4+k3s1")

    def setUp(self):
        isolate(self)

    def good(self):
        PLATFORM.bind(fake(*self.LONGHORN_K3S))
        first = PLATFORM.detect()
        PLATFORM._cached["at"] = 0.0          # past its five minutes
        return first

    def test_a_failed_read_keeps_the_last_good_answer(self):
        first = self.good()
        for path in ("/apis", "/api/v1/nodes"):
            with self.subTest(path=path):
                PLATFORM._cached["failed_at"] = 0.0
                PLATFORM.bind(failing(path, fake(*self.LONGHORN_K3S)))
                self.assertEqual(first, PLATFORM.detect())
                self.assertTrue(PLATFORM.detect()["longhorn"])

    def test_the_failure_is_not_kept_and_the_next_read_counts(self):
        self.good()
        PLATFORM.bind(failing("/apis", fake(*self.LONGHORN_K3S)))
        PLATFORM.detect()
        PLATFORM._cached["failed_at"] = 0.0   # 15 s later
        PLATFORM.bind(fake({"helm.cattle.io", "longhorn.io", "kubevirt.io", "cdi.kubevirt.io"}, "v1.31.4+k3s1"))
        self.assertTrue(PLATFORM.detect()["cdi"])

    def test_after_a_failure_the_cluster_is_asked_again_only_after_a_while(self):
        self.good()
        calls = []
        broken = failing("/apis", fake(*self.LONGHORN_K3S))
        PLATFORM.bind(lambda path: calls.append(path) or broken(path))
        PLATFORM.detect()
        asked = len(calls)
        PLATFORM.detect()
        self.assertEqual(asked, len(calls), "asked again at once")
        PLATFORM.detect(force=True)
        self.assertGreater(len(calls), asked, "a forced look asks again")

    def test_a_read_that_hangs_before_failing_still_waits_before_asking_again(self):
        self.good()
        clock, calls = [1000.0], []
        broken = failing("/apis", fake(*self.LONGHORN_K3S))

        def slow(path):
            calls.append(path)
            clock[0] += 20                    # each read hangs until it times out
            return broken(path)
        PLATFORM.bind(slow)
        with mock.patch.object(PLATFORM.time, "time", lambda: clock[0]):
            PLATFORM.detect()
            asked = len(calls)
            PLATFORM.detect()
        self.assertEqual(asked, len(calls), "asked again at once after a slow failure")

    def test_callers_that_act_on_it_do_not_guess_either(self):
        import homestead_network_inventory as INV
        import homestead_runtime as RUNTIME
        PLATFORM.bind(failing("/apis", fake(*self.LONGHORN_K3S)))
        for ask in (RUNTIME.binaries, INV.node_addresses_only, INV.servicelb_present):
            with self.subTest(ask=ask.__name__):
                PLATFORM._cached.update(at=0.0, value=None, failed_at=0.0)
                with self.assertRaisesRegex(ValueError, "could not read"):
                    ask()

    def test_with_no_good_answer_yet_it_says_so_instead_of_guessing(self):
        for path in ("/apis", "/api/v1/nodes"):
            with self.subTest(path=path):
                PLATFORM._cached.update(at=0.0, value=None, failed_at=0.0)
                PLATFORM.bind(failing(path, fake(*self.LONGHORN_K3S)))
                with self.assertRaisesRegex(ValueError, "could not read"):
                    PLATFORM.detect()

    def test_kube_vip_that_could_not_be_read_is_not_absent(self):
        base = fake({"helm.cattle.io"}, "v1.31.4+k3s1")
        error = urllib.error.HTTPError(PLATFORM.KUBE_VIP_DAEMONSETS[0], 500, "boom", None, None)
        PLATFORM.bind(failing(PLATFORM.KUBE_VIP_DAEMONSETS[0], base, error))
        with self.assertRaisesRegex(ValueError, "could not read"):
            PLATFORM.detect()

    def test_servicelb_on_rke2_that_could_not_be_read_is_not_off(self):
        base = fake({"helm.cattle.io"}, "v1.31.4+rke2r1", daemonsets=("svclb-homestead-abc",))
        PLATFORM.bind(failing("/apis/apps/v1/namespaces/kube-system/daemonsets", base))
        with self.assertRaisesRegex(ValueError, "could not read"):
            PLATFORM.detect()



class MultusUnreadTests(unittest.TestCase):
    """Multus's status could not be read: that is not "Multus is not ready", and what is known stands."""
    GROUPS = {"helm.cattle.io", "k8s.cni.cncf.io"}
    KUBELET = "v1.31.4+k3s1"
    READY = {"metadata": {"name": "multus", "generation": 1},
             "status": {"desiredNumberScheduled": 2, "numberAvailable": 2, "updatedNumberScheduled": 2,
                        "observedGeneration": 1}}

    def setUp(self):
        isolate(self)
        self.clock = [100000.0]
        self.enterContext(mock.patch.object(PLATFORM.time, "time", lambda: self.clock[0]))

    def cluster(self, *groups, agents=None):
        return fake(self.GROUPS | set(groups), self.KUBELET, extra={
            MULTUS.NAD_LIST: {"items": []}, MULTUS.DAEMONSETS: {"items": [self.READY] if agents is None else agents}})

    def unread(self, path, *groups):
        # k3s reads these DaemonSets only for Multus, so nothing else fails with them.
        return failing(path, self.cluster(*groups))

    def test_a_known_ready_multus_stays_when_its_status_cannot_be_read(self):
        for path in (MULTUS.NAD_LIST, MULTUS.DAEMONSETS):
            with self.subTest(path=path):
                PLATFORM._cached.update(at=0.0, value=None, failed_at=0.0)
                PLATFORM.bind(self.cluster())
                self.assertTrue(PLATFORM.detect()["multus"])
                self.clock[0] += PLATFORM.TTL + 1
                PLATFORM.bind(self.unread(path, "cdi.kubevirt.io"))
                p = PLATFORM.detect()
                self.assertTrue(p["multus"], "could not read became not there")
                self.assertTrue(p["cdi"], "what could be read is taken")

    def test_the_cluster_is_asked_again_soon_not_after_five_minutes(self):
        PLATFORM.bind(self.unread(MULTUS.DAEMONSETS))
        self.assertIsNone(PLATFORM.detect()["multus"], "not known, rather than not there")
        calls, whole = [], self.cluster()
        PLATFORM.bind(lambda path: calls.append(path) or whole(path))
        self.clock[0] += PLATFORM.RETRY - 1
        PLATFORM.detect()
        self.assertEqual([], calls, "asked again at once")
        self.clock[0] += 2
        self.assertTrue(PLATFORM.detect()["multus"])
        self.clock[0] += PLATFORM.TTL - 1
        asked = len(calls)
        PLATFORM.detect()
        self.assertEqual(asked, len(calls), "a whole answer is kept its five minutes")

    def test_a_lasting_refusal_is_asked_less_and_less_often_not_every_fifteen_seconds(self):
        PLATFORM._cached.update(at=0.0, value=None, failed_at=0.0)
        refused = urllib.error.HTTPError(MULTUS.DAEMONSETS, 403, "forbidden", {}, None)
        calls, base = [], failing(MULTUS.DAEMONSETS, self.cluster(), refused)
        PLATFORM.bind(lambda path: calls.append(path) or base(path))
        PLATFORM.detect()
        asked = []
        for _ in range(40):                       # 40 x 15 s: ten minutes of pages asking
            self.clock[0] += PLATFORM.RETRY
            before = len(calls)
            PLATFORM.detect()
            asked.append(len(calls) > before)
        self.assertLessEqual(sum(asked), 7, "asked again every 15 s")
        self.assertTrue(any(asked[-20:]), "still asked again within five minutes")
        PLATFORM.bind(self.cluster())
        self.clock[0] += PLATFORM.TTL
        self.assertTrue(PLATFORM.detect()["multus"])
        PLATFORM.bind(failing(MULTUS.DAEMONSETS, self.cluster(), refused))
        self.clock[0] += PLATFORM.TTL + 1
        PLATFORM.detect()
        calls.clear()
        PLATFORM.bind(lambda path: calls.append(path) or self.cluster()(path))
        self.clock[0] += PLATFORM.RETRY + 1
        PLATFORM.detect()
        self.assertTrue(calls, "a whole read starts the count again: the next miss is asked again after 15 s")

    def test_an_incomplete_list_of_agents_is_not_no_agents(self):
        PLATFORM.bind(self.cluster())
        PLATFORM.detect()
        self.clock[0] += PLATFORM.TTL + 1
        base = self.cluster()
        for answer in ({}, {"items": [], "metadata": {"continue": "more"}}):
            with self.subTest(answer=answer):
                PLATFORM._cached["failed_at"] = 0.0
                PLATFORM.bind(lambda path: answer if path == MULTUS.DAEMONSETS else base(path))
                self.assertTrue(PLATFORM.detect()["multus"])

    def test_agents_that_were_read_and_are_not_ready_are_kept_as_that(self):
        stopped = {**self.READY, "status": {**self.READY["status"], "numberAvailable": 1}}
        for agents in ([stopped], []):
            with self.subTest(agents=len(agents)):
                PLATFORM._cached.update(at=0.0, value=None, failed_at=0.0)
                PLATFORM.bind(self.cluster(agents=agents))
                self.assertIs(False, PLATFORM.detect()["multus"])
                calls = []
                PLATFORM.bind(lambda path: calls.append(path) or self.cluster()(path))
                self.clock[0] += PLATFORM.TTL - 1
                PLATFORM.detect()
                self.assertEqual([], calls, "an answer that was read is kept its five minutes")


class AddressesWithoutAPlatformTests(unittest.TestCase):
    """What a Service needs for its virtual IP is not guessed when the cluster could not be read."""

    def setUp(self):
        isolate(self)
        PLATFORM.bind(failing("/apis", fake({"metallb.io"}, "v1.31.4+k3s1")))

    def test_no_annotations_or_class_are_made_up(self):
        for ask in (PLATFORM.vip_annotations, PLATFORM.vip_spec):
            with self.subTest(ask=ask.__name__):
                with self.assertRaisesRegex(ValueError, "could not read what this cluster runs"):
                    ask("192.0.2.80")
                self.assertEqual({}, ask(""), "a Service without one needs nothing")


def setUpModule():
    """These tests leave the platform unbound with an empty cache. Other modules hold server.py's
    PLATFORM.detect, so put back the reader and the cache this file found."""
    kept = PLATFORM.kget, dict(PLATFORM._cached)
    unittest.addModuleCleanup(lambda: (PLATFORM.bind(kept[0]), PLATFORM._cached.update(kept[1])))


if __name__ == "__main__":
    unittest.main()
