"""Where the VMs' disk traffic is read from: the pods of KubeVirt's own
virt-handler DaemonSet."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_kube as K
import homestead_kube_metrics as METRICS
import homestead_vmusage as U
from fakes.kube import Kube
from rebind import keep_bound

VM = ("lab", "pihole")


def counters(read, written, name="pihole"):
    return (f'kubevirt_vmi_storage_read_traffic_bytes_total{{drive="root",name="{name}",namespace="lab"}} {read}\n'
            f'kubevirt_vmi_storage_write_traffic_bytes_total{{drive="root",name="{name}",namespace="lab"}} {written}\n')


def kubevirt(ns="kubevirt", phase="Deployed", observed="5d1c8f0e", target="5d1c8f0e"):
    """KubeVirt's settings object, with the status its operator writes."""
    status = {"phase": phase, "targetDeploymentID": target, "observedDeploymentID": observed}
    return {"apiVersion": "kubevirt.io/v1", "kind": "KubeVirt", "metadata": {"name": "kubevirt", "namespace": ns, "uid": f"kv-{ns}"},
            "status": {key: value for key, value in status.items() if value}}


def daemonset(ns="kubevirt", name="virt-handler", uid="ds-1"):
    return {"apiVersion": "apps/v1", "kind": "DaemonSet",
            "metadata": {"name": name, "namespace": ns, "uid": uid, "labels": {"kubevirt.io": "virt-handler"}}}


def handler(node, ip, ns="kubevirt", uid="ds-1", owner="virt-handler", **reference):
    """A virt-handler pod with the fields a v1.9.1 cluster gives it."""
    owners = [{"apiVersion": "apps/v1", "kind": "DaemonSet", "name": owner, "uid": uid,
               "controller": True, "blockOwnerDeletion": True, **reference}] if uid else []
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": f"handler-{node}", "namespace": ns, "labels": {"kubevirt.io": "virt-handler"},
                         "ownerReferences": owners},
            "spec": {"nodeName": node}, "status": {"phase": "Running", "podIP": ip}}


class Cluster(unittest.TestCase):
    def setUp(self):
        keep_bound(self, U)
        for name, value in (("_readings", []), ("_note", {"io": ""})):
            self.enterContext(mock.patch.object(U, name, value))
        # No metrics-server here: only disk traffic is looked at.
        self.enterContext(mock.patch.object(METRICS, "read", lambda *a, **k: ([], {"state": "absent"})))

    def cluster(self, *objects):
        kube = self.enterContext(Kube(*objects))
        U.bind(K.kget)
        return kube

    def asked(self, answers=None, now=1000):
        """The addresses one sample asks; answers[ip] is what each gives."""
        seen = []

        def fetch(ip):
            seen.append(ip)
            return (answers or {}).get(ip, "")
        U.sample(fetch=fetch, now=now)
        return sorted(seen)


class WhichPodsTests(Cluster):
    def test_only_the_handlers_kubevirt_runs_are_asked(self):
        self.cluster(kubevirt(), daemonset(), handler("n1", "192.0.2.1"), handler("n2", "192.0.2.2"),
                     daemonset("lab", uid="ds-lab"), handler("n1", "192.0.2.50", ns="lab", uid="ds-lab"),
                     handler("n3", "192.0.2.51", ns="lab", uid="ds-1"),        # names the owner from elsewhere
                     handler("n4", "192.0.2.52", uid=None),                    # no owner
                     handler("n5", "192.0.2.53", uid="ds-earlier"),            # another DaemonSet's uid
                     handler("n6", "192.0.2.54", controller=False))
        self.assertEqual(["192.0.2.1", "192.0.2.2"], self.asked())

    def test_handlers_are_found_wherever_kubevirt_is_installed(self):
        for ns in ("kubevirt", "harvester-system", "virtualization"):
            with self.subTest(ns=ns), Kube(kubevirt(ns), daemonset(ns), handler("n1", "192.0.2.1", ns=ns),
                                           handler("n2", "192.0.2.50", ns="lab")):
                U.bind(K.kget)
                self.assertEqual(["192.0.2.1"], self.asked())

    def test_without_kubevirt_no_pod_is_asked(self):
        for what, kube in (("not installed", Kube(handler("n1", "192.0.2.50", ns="lab"), absent_groups=("kubevirt.io",))),
                           ("removed", Kube(handler("n1", "192.0.2.50", ns="lab")))):
            with self.subTest(what), kube:
                U.bind(K.kget)
                self.assertEqual([], self.asked())
                self.assertEqual(({}, "no virt-handler found to read disk traffic from"), U.usage(now=1000))

    def test_only_a_kubevirt_its_operator_has_deployed_counts(self):
        waiting = kubevirt("lab", phase="", observed="", target="")
        installing = kubevirt("lab", phase="Deploying", observed="")
        for what, unfinished in (("no status", waiting), ("being installed", installing)):
            for deployed in ([], [kubevirt(), daemonset(), handler("n1", "192.0.2.1")]):
                with self.subTest(what, beside_a_deployed_one=bool(deployed)), \
                        Kube(unfinished, daemonset("lab", uid="ds-lab"),
                             handler("n2", "192.0.2.50", ns="lab", uid="ds-lab"), *deployed):
                    U.bind(K.kget)
                    self.assertEqual(["192.0.2.1"] if deployed else [], self.asked())

    def test_a_kubevirt_being_upgraded_still_counts(self):
        # The operator keeps the last deployment it observed until the new one
        # is up; the phase is Deployed throughout.
        self.cluster(kubevirt(target="9b7e2a41"), daemonset(), handler("n1", "192.0.2.1"))
        self.assertEqual(["192.0.2.1"], self.asked())

    def test_readings_carry_on_through_a_kubevirt_upgrade(self):
        # The operator rolls the DaemonSet host by host, or makes it again
        # under a new uid: the next sample asks the pods there are then.
        kube = self.cluster(kubevirt(), daemonset(), handler("n1", "192.0.2.1"))
        self.asked({"192.0.2.1": counters(0, 0)}, now=1000)
        kube.discard("/api/v1/namespaces/kubevirt/pods/handler-n1")
        kube.discard("/apis/apps/v1/namespaces/kubevirt/daemonsets/virt-handler")
        kube.add(daemonset(uid="ds-2"))
        kube.add(handler("n1", "192.0.2.9", uid="ds-2"))
        self.assertEqual(["192.0.2.9"], self.asked({"192.0.2.9": counters(3000, 600)}, now=1030))
        self.assertEqual({"read_bps": 100, "write_bps": 20}, U.usage(now=1031)[0][VM])

    def test_a_cluster_that_does_not_answer_is_not_called_one_without_kubevirt(self):
        for path in ("/apis/kubevirt.io/v1/kubevirts", "/apis/apps/v1/namespaces/kubevirt/daemonsets",
                     "/api/v1/namespaces/kubevirt/pods"):
            for code in (403, 500):
                with self.subTest(path, code=code), Kube(kubevirt(), daemonset(), handler("n1", "192.0.2.1")) as kube:
                    U.bind(K.kget)
                    kube.fail(path, code, times=9)
                    self.assertEqual([], self.asked())
                    self.assertIn("could not be read", U.usage(now=1000)[1])


if __name__ == "__main__":
    unittest.main()
