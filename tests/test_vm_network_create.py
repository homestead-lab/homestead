import copy, json, sys, unittest, urllib.error
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_networking as NET
import homestead_network_vms as VMNET
from rebind import keep_bound
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster


def setUpModule():
    # No cluster here: a read on the way to what a test checks fails at once, as on CI,
    # instead of looking the API server's name up (tests/fakes/kube.py no_cluster).
    unittest.enterModuleContext(no_cluster())


class VmNetworkFixture(unittest.TestCase):
    """Homestead said to make a VM network in Harvester's dashboard, which
    read as its own Networking page; it makes one itself now."""

    def setUp(self):
        self.sent, self.harvester, self.multus = [], True, True

        def get(path):
            if path == VMNET.CLUSTER_NETWORKS:
                if not self.harvester:
                    raise urllib.error.HTTPError(path, 404, "missing", {}, None)
                return {"items": [{"metadata": {"name": "mgmt"}}]}
            if path == VMNET.NAD_API + "/network-attachment-definitions" and self.multus:
                return {"resources": []}
            if path == "/apis/apps/v1/namespaces/kube-system/daemonsets":
                return {"items": [] if not self.multus else [{"metadata": {"name": "multus", "generation": 1}, "status": {
                    "observedGeneration": 1, "desiredNumberScheduled": 2, "updatedNumberScheduled": 2, "numberAvailable": 2}}]}
            raise urllib.error.HTTPError(path, 404, "missing", {}, None)
        keep_bound(self, NET)   # put back what NET.bind() sets
        NET.bind(get, lambda m, p, b=None, **k: self.sent.append((m, p, b)), {"kube-system"}, "lab", "")


class VmNetworkTests(VmNetworkFixture):
    def test_an_untagged_network_on_the_hosts_lan(self):
        VMNET.create_vm_network({"name": "lan"})
        method, path, body = self.sent[0]
        self.assertEqual("/apis/k8s.cni.cncf.io/v1/namespaces/default/network-attachment-definitions", path)
        config = json.loads(body["spec"]["config"])
        self.assertEqual(("bridge", "mgmt-br", {}), (config["type"], config["bridge"], config["ipam"]))
        self.assertNotIn("vlan", config)
        self.assertEqual("UntaggedNetwork", body["metadata"]["labels"]["network.harvesterhci.io/type"])

    def test_a_vlan_network(self):
        VMNET.create_vm_network({"name": "iot", "vlan": "20"})
        body = self.sent[0][2]
        self.assertEqual(20, json.loads(body["spec"]["config"])["vlan"])
        self.assertEqual(("L2VlanNetwork", "20"), (body["metadata"]["labels"]["network.harvesterhci.io/type"],
                                                   body["metadata"]["labels"]["network.harvesterhci.io/vlan-id"]))

    def test_a_bad_vlan_is_refused(self):
        with self.assertRaisesRegex(ValueError, "1 to 4094"):
            VMNET.create_vm_network({"name": "x", "vlan": "5000"})


class HostInterfaceFixture(VmNetworkFixture):
    """On k3s the form listed Harvester's cluster networks - none - so its
    dropdown was blank. Off Harvester a LAN network rides a host interface."""
    PROBES = {"n1": {"interfaces": [{"name": "eth0", "kind": "nic", "master": ""},
                                    {"name": "enp2s0", "kind": "nic", "master": "br0"},
                                    {"name": "br0", "kind": "bridge", "master": ""}]},
              "n2": {"interfaces": [{"name": "eth0", "kind": "nic", "master": ""}]}}

    def setUp(self):
        super().setUp()
        self.harvester = False
        self.PROBES = copy.deepcopy(self.PROBES)

    def bridge_everywhere(self):
        """n2 moved into br0 too."""
        self.PROBES["n2"]["interfaces"] = [{"name": "eth0", "kind": "nic", "master": ""},
                                           {"name": "enp2s0", "kind": "nic", "master": "br0"},
                                           {"name": "br0", "kind": "bridge", "master": ""}]

    def make(self, **cfg):
        VMNET.create_vm_network(dict({"name": "lan", "_probes": self.PROBES}, **cfg))
        return json.loads(self.sent[-1][2]["spec"]["config"])


class HostInterfaceNetworkTests(HostInterfaceFixture):
    def test_options_list_the_hosts_interfaces_those_on_every_host_first(self):
        options = VMNET.vm_network_options(self.PROBES)
        self.assertFalse(options["harvester"])
        self.assertTrue(options["multus"])
        self.assertEqual(["eth0", "br0", "enp2s0"], [row["name"] for row in options["interfaces"]])
        self.assertEqual(["n1", "n2"], options["interfaces"][0]["nodes"])

    def test_what_could_not_be_read_is_not_said_to_be_missing(self):
        whole = VMNET.STATE.kget
        for unread in (VMNET.CLUSTER_NETWORKS, VMNET.NAD_API + "/network-attachment-definitions",
                       "/apis/apps/v1/namespaces/kube-system/daemonsets"):
            with self.subTest(unread=unread):
                def get(path, unread=unread):
                    if path == unread:
                        raise urllib.error.HTTPError(path, 503, "unavailable", {}, None)
                    return whole(path)
                with mock.patch.object(VMNET.STATE, "kget", get):
                    self.assertIn("could not read", VMNET.vm_network_options(self.PROBES)["unread"])
                    with self.assertRaisesRegex(ValueError, "could not read"):
                        self.make(interface="eth0")
                self.assertEqual([], self.sent)

    def test_options_that_were_read_say_nothing_is_unread(self):
        self.assertEqual("", VMNET.vm_network_options(self.PROBES)["unread"])
        self.multus = False
        options = VMNET.vm_network_options(self.PROBES)
        self.assertEqual(("", False), (options["unread"], options["multus"]))
        with self.assertRaisesRegex(ValueError, "Multus is not installed"):
            self.make(interface="eth0")

    def test_a_host_bridge_carries_vms_and_containers(self):
        self.bridge_everywhere()
        config = self.make(interface="br0", vlan="30")
        self.assertEqual(("bridge", "br0", 30), (config["type"], config["bridge"], config["vlan"]))

    def test_a_nic_already_in_a_bridge_rides_the_bridge(self):
        self.bridge_everywhere()
        self.assertEqual(("bridge", "br0"), (self.make(interface="enp2s0")["type"], self.make(interface="enp2s0")["bridge"]))

    def test_a_plain_nic_gives_containers_macvlan(self):
        config = self.make(interface="eth0")
        self.assertEqual(("macvlan", "eth0", "bridge"), (config["type"], config["master"], config["mode"]))
        with self.assertRaisesRegex(ValueError, "no interface for VLAN 20. Add eth0.20 on eth0"):
            self.make(interface="eth0", vlan="20")
        self.PROBES["n1"]["interfaces"].append({"name": "eth0.20", "kind": "vlan", "master": ""})
        self.assertEqual("eth0.20", self.make(interface="eth0", vlan="20")["master"])

    def test_a_bridge_only_some_hosts_have_is_refused_naming_the_others(self):
        # The bridge plug-in made an empty br0 on n2 for a VM there: no LAN,
        # and n2 could not be moved into br0 afterwards (#1703).
        for interface in ("br0", "enp2s0"):
            with self.subTest(interface=interface):
                with self.assertRaisesRegex(ValueError, "br0 is only on n1. A VM or app on this network on n2 would get an "
                                                        "empty br0 with no LAN. Move the network of n2 into br0 first"):
                    self.make(interface=interface)
        self.assertEqual([], self.sent)

    def test_a_host_with_no_interface_reading_is_not_counted(self):
        # An older probe, or one whose interface read failed, says nothing
        # about br0: it neither refuses the bridge nor blanks the names (#1703).
        self.bridge_everywhere()
        self.PROBES["n3"] = {"cpu": 1}
        self.assertEqual(("bridge", "br0"), (self.make(interface="br0")["type"], self.make(interface="br0")["bridge"]))

    def test_an_existing_vlan_device_of_any_name_is_used(self):
        # netplan's vlans: named vlan20, not eth0.20; a second VLAN 20 on eth0
        # is refused by the kernel (#1703).
        for node in ("n1", "n2"):
            self.PROBES[node]["interfaces"].append({"name": "vlan20", "kind": "vlan", "master": "", "vlan_id": 20, "link": "eth0"})
        self.assertEqual("vlan20", self.make(interface="eth0", vlan="20")["master"])
        with self.assertRaisesRegex(ValueError, "no interface for VLAN 30"):
            self.make(interface="eth0", vlan="30")

    def test_without_multus_it_says_how_to_install_it(self):
        self.multus = False
        with self.assertRaisesRegex(ValueError, "Settings > Cluster > Add-ons"):
            self.make(interface="eth0")
        self.assertEqual([], self.sent)

    def test_an_odd_interface_name_is_refused(self):
        with self.assertRaisesRegex(ValueError, "host interface"):
            self.make(interface="eth0; reboot")

    def test_a_bad_vlan_is_refused(self):
        with self.assertRaisesRegex(ValueError, "1 to 4094"):
            self.make(interface="br0", vlan="5000")


if __name__ == "__main__":
    unittest.main()


class CreateOptionsUnreadNetworksTests(unittest.TestCase):
    """New VM, New k3s cluster and an app's LAN address all start from these
    options; a failed read of the VM networks said "There is no LAN network
    yet" with a Create button there, although the networks were there."""

    def options(self, nads):
        import homestead_vm_server as VMS
        whole = {"harvester": False, "cluster_networks": [], "multus": True, "unread": ""}
        stubs = {"storage_classes": lambda: [], "selectable_storage_classes": lambda rows: [],
                 "storage_class_facts": lambda rows: {}, "vm_default_class": lambda rows: "",
                 "kget": lambda path: {"items": []}, "vm_networks": lambda: ["pod"],
                 "vm_network_details": nads, "vm_subnets": lambda: [], "kubevirt_gates": lambda: []}
        with mock.patch.multiple(VMS, create=True, **stubs), \
                mock.patch.object(VMS.PLATFORM, "detect", return_value={"harvester": False, "cdi": False}), \
                mock.patch.object(VMS.VMNET, "vm_network_options", return_value=dict(whole)), \
                mock.patch.object(VMS.NODES, "node_temps", return_value={}), \
                mock.patch.object(VMS.VM_HARDWARE, "cpu_models", return_value=[]), \
                mock.patch.object(VMS.VM_HARDWARE, "read", return_value={}), \
                mock.patch.object(VMS.ISOS, "volumes", return_value=[]):
            return VMS.vm_create_options()

    def test_networks_that_could_not_be_read_are_said_to_be_unread_not_none(self):
        def nads(strict=False):
            if strict:
                raise urllib.error.HTTPError("nads", 503, "unavailable", {}, None)
            return []
        options = self.options(nads)
        self.assertEqual(options["network_details"], [])
        self.assertIn("could not read the LAN networks", options["vm_network_options"]["unread"])

    def test_networks_read_whole_are_not_unread(self):
        bridge = {"name": "lab/lan", "type": "bridge", "lan": True, "vms": True, "containers": True}
        options = self.options(lambda strict=False: [bridge])
        self.assertEqual(options["network_details"], [bridge])
        self.assertEqual(options["vm_network_options"]["unread"], "")
