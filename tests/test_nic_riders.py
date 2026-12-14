"""What rides a host's interface through Homestead's LAN networks, read from
its own records (#1703): macvtap and macvlan devices sit in the pods' network
namespaces, where the host's /sys does not show them, and the kernel refuses
to put an interface that carries them into a bond or a bridge."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "tests"))
import homestead_kube as K
import homestead_nic_riders as RIDERS
from fakes.kube import Kube


def nad(ns, name, config, resource=""):
    meta = {"namespace": ns, "name": name}
    if resource:
        meta["annotations"] = {"k8s.v1.cni.cncf.io/resourceName": resource}
    return {"apiVersion": "k8s.cni.cncf.io/v1", "kind": "NetworkAttachmentDefinition", "metadata": meta,
            "spec": {"config": json.dumps(config)}}


def pod(ns, name, networks, node="h1", vm="", phase="Running"):
    labels = {"vm.kubevirt.io/name": vm} if vm else {}
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"namespace": ns, "name": name, "labels": labels,
                         "annotations": {"k8s.v1.cni.cncf.io/networks": networks} if networks else {}},
            "spec": {"nodeName": node}, "status": {"phase": phase}}


NADS = [
    nad("default", "lan-vms", {"cniVersion": "0.3.1", "name": "lan-vms", "type": "macvtap"},
        "macvtap.network.kubevirt.io/enp1s0"),
    nad("media", "lan", {"cniVersion": "0.3.1", "name": "lan", "type": "macvlan", "master": "enp1s0", "mode": "bridge"}),
    nad("media", "iot", {"type": "macvlan", "master": "enp1s0.20"}),
    nad("default", "br", {"type": "bridge", "bridge": "br0"}),
    nad("default", "other-nic", {"type": "macvlan", "master": "enp2s0"}),
]


class RefusalTests(unittest.TestCase):
    def cluster(self, *pods, nads=NADS, absent_groups=()):
        """The shared fake API server holding these LAN networks and pods."""
        return self.enterContext(Kube(*nads, *pods, absent_groups=absent_groups))

    def test_vms_and_apps_on_the_nic_on_this_host_refuse_it_by_name(self):
        self.cluster(pod("default", "virt-launcher-web-x1", json.dumps([{"name": "lan-vms", "namespace": "default"}]), vm="web"),
                     pod("media", "player-7d9-abc", "lan@lan0"),
                     pod("media", "elsewhere-1", "lan", node="h2"))
        said = RIDERS.refusals(K.kget, "h1", ["enp1s0", "enp2s0"], "a bond")
        self.assertEqual(1, len(said))
        self.assertIn("enp1s0 carries the LAN network of VM default/web, app media/player-7d9-abc on h1", said[0])
        self.assertIn("cannot put enp1s0 in a bond", said[0])
        self.assertIn("Move them to another host or stop them first", said[0])
        self.assertNotIn("elsewhere", said[0], "another host's pods do not count")

    def test_a_network_on_a_bridge_or_a_vlan_or_another_nic_does_not_count(self):
        self.cluster(pod("media", "a", "iot"), pod("default", "b", "br"), pod("default", "c", "other-nic"))
        self.assertEqual([], RIDERS.refusals(K.kget, "h1", ["enp1s0"], "br0"))

    def test_a_finished_pod_does_not_count(self):
        self.cluster(pod("media", "job-1", "lan", phase="Succeeded"))
        self.assertEqual([], RIDERS.refusals(K.kget, "h1", ["enp1s0"], "br0"))

    def test_no_lan_network_on_the_nic_reads_no_pods(self):
        kube = self.cluster(pod("default", "b", "br"), nads=[NADS[3]])
        self.assertEqual([], RIDERS.refusals(K.kget, "h1", ["enp1s0"], "br0"))
        self.assertEqual([RIDERS.NADS], [path for path, _ in kube.reads])

    def test_a_cluster_without_lan_networks_has_nothing_riding(self):
        self.cluster(pod("media", "a", "lan"), absent_groups=("k8s.cni.cncf.io",))
        self.assertEqual([], RIDERS.refusals(K.kget, "h1", ["enp1s0"], "a bond"))

    def test_records_that_cannot_be_read_refuse_the_change(self):
        for path in (RIDERS.NADS, "/api/v1/pods"):
            with self.subTest(path=path):
                kube = self.cluster(pod("media", "a", "lan"))
                kube.fail(path, 503)
                said = RIDERS.refusals(K.kget, "h1", ["enp1s0"], "a bond")
                self.assertEqual(1, len(said))
                self.assertIn("Homestead could not check which VMs and apps on h1 use enp1s0", said[0])
                self.assertIn("503", said[0])

    def test_a_bond_that_is_deleted_and_made_again_says_so(self):
        self.cluster(pod("media", "a", "lan"), nads=[nad("media", "lan", {"type": "macvlan", "master": "bond0"})])
        said = RIDERS.refusals(K.kget, "h1", ["bond0"])
        self.assertEqual(1, len(said))
        self.assertIn("bond0 carries the LAN network of app media/a on h1. The change deletes bond0 and creates it again", said[0])

    def test_a_network_made_as_a_plugin_list_counts(self):
        # A LAN network made outside Homestead may be a conflist (#1703).
        self.cluster(pod("media", "a", "chained"),
                     nads=[nad("media", "chained", {"cniVersion": "0.4.0", "name": "chained", "plugins": [
                         {"type": "macvlan", "master": "enp1s0", "mode": "bridge"}, {"type": "tuning"}]})])
        said = RIDERS.refusals(K.kget, "h1", ["enp1s0"], "a bond")
        self.assertEqual(1, len(said))
        self.assertIn("enp1s0 carries the LAN network of app media/a on h1", said[0])

    def test_a_macvlan_with_no_master_rides_the_default_route_interface(self):
        # The macvlan plug-in then takes the interface of the host's default route.
        nads = [nad("media", "plain", {"type": "macvlan", "mode": "bridge"})]
        self.cluster(pod("media", "a", "plain"), nads=nads)
        said = RIDERS.refusals(K.kget, "h1", ["enp1s0"], "br0", default="enp1s0")
        self.assertIn("enp1s0 carries the LAN network of app media/a on h1", " ".join(said))
        self.assertEqual([], RIDERS.refusals(K.kget, "h1", ["enp1s0"], "br0", default="enp2s0"))

    def test_many_are_counted_after_the_first_five(self):
        self.cluster(*[pod("media", f"app-{n}", "lan") for n in range(8)])
        self.assertIn("app media/app-4 and 3 more on h1", RIDERS.refusals(K.kget, "h1", ["enp1s0"], "br0")[0])


if __name__ == "__main__":
    unittest.main()
