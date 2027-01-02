"""Homestead's pods, and only they, reach the node probe's ports (homestead_probe_access)."""
import contextlib
import copy
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_kube as K
import homestead_operations as OPS
import homestead_probe as PROBE
import homestead_probe_access as ACCESS
from fakes.kube import Kube

POLICIES = "/apis/networking.k8s.io/v1/namespaces/lab/networkpolicies"
OURS = f"{POLICIES}/homestead-nodeprobe"
DAEMONSET = "/apis/apps/v1/namespaces/lab/daemonsets/homestead-nodeprobe"
POD = "homestead-7d9f8-abcde"


def homestead(namespace="lab", labels=None, **spec):
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": POD, "namespace": namespace, "labels": {"app": "homestead"} if labels is None else labels},
            "spec": {"containers": [{"name": "homestead"}], **spec}}


class Base(unittest.TestCase):
    def cluster(self, *objects, probe=True, **spec):
        """The probe as Homestead installs it (its pods with these spec fields too) and what else there is."""
        # The shared fake runs the real write guards; the storage guard takes the job store's lock.
        self.enterContext(mock.patch.object(OPS, "DATA_DIR", self.enterContext(tempfile.TemporaryDirectory())))
        self.kube = self.enterContext(Kube(*(objects or (homestead(),))))
        if probe:
            daemonset = copy.deepcopy(PROBE.manifest("9.9.9", namespace="lab")[1])
            daemonset["spec"]["template"]["spec"].update(spec)
            self.kube.add(daemonset)

    def ensure(self, home="lab", pod=POD):
        return ACCESS.ensure(K.kget, K.ksend, "lab", home, pod)

    def written(self):
        return [(method, path) for method, path, _, _ in self.kube.writes]


class PolicyTests(Base):
    def test_homesteads_pods_reach_the_probes_three_ports(self):
        self.cluster(homestead("homestead"))
        self.assertEqual("made", self.ensure("homestead"))
        made = self.kube.object(OURS)
        self.assertEqual({"podSelector": {"matchLabels": {"app": "homestead-nodeprobe"}},
                          "policyTypes": ["Ingress"],
                          "ingress": [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "homestead"}},
                                                 "podSelector": {"matchLabels": {"app": "homestead"}}}],
                                       "ports": [{"protocol": "TCP", "port": port} for port in (9099, 9100, 9101)]}]},
                         made["spec"])
        self.assertEqual("true", made["metadata"]["labels"]["homestead.io/managed"])

    def test_the_ports_are_the_ones_the_probe_answers_on(self):
        containers = PROBE.manifest("9.9.9")[1]["spec"]["template"]["spec"]["containers"]
        ports = [port["containerPort"] for c in containers for port in c["ports"]]
        allocation = (Path(PROBE.SCRIPTS) / "allocation_http.py").read_text(encoding="utf-8")
        self.assertIn('Server(("0.0.0.0", 9101))', allocation)
        self.assertEqual([*ports, 9101], list(ACCESS.PORTS))

    def test_it_goes_with_the_probe(self):
        self.cluster()
        self.ensure()
        uid = self.kube.object(DAEMONSET)["metadata"]["uid"]
        self.assertEqual([{"apiVersion": "apps/v1", "kind": "DaemonSet", "name": "homestead-nodeprobe", "uid": uid}],
                         self.kube.object(OURS)["metadata"]["ownerReferences"])
        K.ksend("DELETE", DAEMONSET + "?propagationPolicy=Background")
        self.assertIsNone(self.kube.object(OURS))
        self.assertEqual("", self.ensure())
        self.assertIsNone(self.kube.object(OURS), "none without a probe")

    def test_a_probe_installed_again_owns_it(self):
        self.cluster()
        self.ensure()
        old = self.kube.object(OURS)
        K.ksend("DELETE", DAEMONSET)
        self.kube.add(PROBE.manifest("9.9.9", namespace="lab")[1])
        # Kubernetes has not collected the old one yet.
        old["metadata"].pop("resourceVersion", None)
        self.kube.add(old)
        self.assertEqual("updated", self.ensure())
        self.assertEqual(self.kube.object(DAEMONSET)["metadata"]["uid"],
                         self.kube.object(OURS)["metadata"]["ownerReferences"][0]["uid"])

    def test_checking_again_writes_nothing_and_a_change_is_put_back(self):
        self.cluster()
        self.ensure()
        self.kube.writes.clear()
        self.assertEqual("", self.ensure())
        self.assertEqual([], self.kube.writes)
        K.ksend("PATCH", OURS, {"spec": {"ingress": []}}, ctype="application/merge-patch+json")
        self.assertEqual("updated", self.ensure())
        self.assertTrue(self.kube.object(OURS)["spec"]["ingress"])

    def test_someone_elses_policy_for_the_probe_is_left_alone(self):
        theirs = {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {"name": "metrics", "namespace": "lab"},
                  "spec": {"podSelector": {"matchLabels": {"app": "homestead-nodeprobe"}}, "policyTypes": ["Ingress"],
                           "ingress": [{"from": [{"namespaceSelector": {}}]}]}}
        self.cluster(homestead(), theirs)
        self.assertEqual("made", self.ensure())
        self.assertEqual([("POST", POLICIES)], self.written())

    def test_a_same_name_policy_is_not_adopted_or_deleted(self):
        for host_network in (False, True):
            for change in ("unmarked", "unowned", "another owner"):
                with self.subTest(host_network=host_network, change=change):
                    self.cluster(homestead(hostNetwork=host_network))
                    obj = ACCESS.policy(self.kube.object(DAEMONSET), "lab")
                    meta = obj["metadata"]
                    if change == "unmarked":
                        meta.pop("labels")
                    elif change == "unowned":
                        meta.pop("ownerReferences")
                    else:
                        meta["ownerReferences"][0]["name"] = "metrics"
                    self.kube.add(obj)
                    self.assertEqual("", self.ensure())
                    self.assertEqual([], self.written())
                    self.assertIsNotNone(self.kube.object(OURS))

    def test_delete_is_conditional_on_the_exact_policy_reviewed(self):
        self.cluster(homestead(hostNetwork=True))
        self.kube.add(ACCESS.policy(self.kube.object(DAEMONSET), "lab"))
        meta = self.kube.object(OURS)["metadata"]
        self.assertEqual("removed", self.ensure())
        self.assertEqual({k: meta[k] for k in ("uid", "resourceVersion")}, self.kube.writes[-1][2]["preconditions"])

    def test_another_replica_making_it_first_is_fine(self):
        self.cluster()
        self.kube.fail(POLICIES, 409, method="POST")
        self.assertEqual("", self.ensure())


class NoPolicyTests(Base):
    """Where a policy could keep Homestead itself out, or apply to nothing, there is none."""

    def test_none_where_it_cannot_tell_homesteads_pods_from_others(self):
        cases = {"the probe is on the host's network": ((homestead(),), {"hostNetwork": True}),
                 "Homestead is on the host's network": ((homestead(hostNetwork=True),), {}),
                 "Homestead's pods have no app label": ((homestead(labels={"app": "panel"}),), {}),
                 "Homestead does not find its own pod": ((dict(homestead(), metadata={"name": "other", "namespace": "lab"}),), {})}
        for why, (objects, spec) in cases.items():
            with self.subTest(why):
                self.cluster(*objects, **spec)
                self.assertEqual("", self.ensure())
                self.assertEqual([], self.kube.writes)
                # One from before that change is taken away, so the readings go on.
                self.kube.add(ACCESS.policy(self.kube.object(DAEMONSET), "lab"))
                self.assertEqual("removed", self.ensure())
                self.assertIsNone(self.kube.object(OURS))
                self.assertIn("removed", ACCESS.LOG["removed"])

    def test_a_read_that_fails_changes_nothing(self):
        for path in (DAEMONSET, f"/api/v1/namespaces/lab/pods/{POD}", OURS):
            with self.subTest(path):
                self.cluster()
                self.kube.fail(path, 500)
                with self.assertRaises(OSError):
                    self.ensure()
                self.assertEqual([], self.kube.writes)

    def test_nothing_without_a_probe(self):
        self.cluster(probe=False)
        self.assertEqual("", self.ensure())
        self.assertEqual([], self.kube.writes)


class LeaderLoopTests(unittest.TestCase):
    def loop(self, leader):
        import homestead_storage_server as STORAGE

        class Stop(BaseException):
            pass
        clock = mock.Mock(wraps=time)
        clock.sleep = mock.Mock(side_effect=[None, Stop])
        with mock.patch.object(STORAGE, "time", clock), \
                mock.patch.object(STORAGE.LEADER, "is_leader", return_value=leader), \
                mock.patch.object(STORAGE.HOST_LIMITS, "tick", side_effect=RuntimeError("no hosts")), \
                mock.patch.object(STORAGE.FLEET, "finish_key_change", mock.Mock(return_value=""), create=True), \
                mock.patch.object(STORAGE, "beat", mock.Mock(), create=True), \
                mock.patch.object(STORAGE, "self_data_activity", contextlib.nullcontext, create=True), \
                mock.patch.object(STORAGE.PROBE_ACCESS, "ensure", return_value="") as ensure, \
                self.assertRaises(Stop):
            STORAGE._host_fix_loop()
        return STORAGE, ensure

    def test_the_leader_keeps_it_whatever_the_rest_of_the_loop_does(self):
        storage, ensure = self.loop(True)
        ensure.assert_called_once_with(storage.LH.kget, storage.LH.ksend, PROBE.NS, storage.SELF.NS, storage.SELF.POD)
        self.loop(False)[1].assert_not_called()


if __name__ == "__main__":
    unittest.main()
