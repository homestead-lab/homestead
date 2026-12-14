import os, sys, tempfile, unittest
from pathlib import Path
# probe.py imports homestead_http, which ships beside it in the probe's manifest.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server" / "probe"))
import probe


class ProbeInterfaceTests(unittest.TestCase):
    """The host's interfaces, for a LAN network off Harvester: NICs, bridges
    and the bridge a NIC is in - never the pod network's own."""

    def test_nics_bridges_and_what_they_are_in(self):
        with tempfile.TemporaryDirectory() as sys_root:
            net = Path(sys_root, "class", "net")
            for name, parts in (("eth0", ["device"]), ("enp2s0", ["device"]), ("br0", ["bridge"]),
                                ("bond0", ["bonding"]), ("eth0.20", []), ("veth12ab", ["device"]),
                                ("flannel.1", []), ("cni0", ["bridge"]), ("lo", [])):
                (net / name).mkdir(parents=True)
                (net / name / "operstate").write_text("up\n")
                for part in parts:
                    (net / name / part).mkdir()
            try:
                os.symlink(net / "br0", net / "enp2s0" / "master")
                linked = True
            except OSError:  # Windows without symlink rights
                linked = False
            old, probe.SYS = probe.SYS, sys_root
            try:
                rows = {row["name"]: row for row in probe.interfaces()}
            finally:
                probe.SYS = old
        self.assertEqual({"eth0", "enp2s0", "br0", "bond0", "eth0.20"}, set(rows))
        self.assertEqual("nic", rows["enp2s0"]["kind"])
        if linked:
            self.assertEqual("br0", rows["enp2s0"]["master"])
        self.assertEqual(("bridge", "bond", "vlan"), (rows["br0"]["kind"], rows["bond0"]["kind"], rows["eth0.20"]["kind"]))
        self.assertTrue(rows["eth0"]["up"])


class ProbeVlanTests(unittest.TestCase):
    """netplan's vlans: are often named vlan20 or storage, not nic.20. Such a
    VLAN was skipped, so a LAN network on VLAN 20 advised adding a second
    VLAN 20 on the NIC, which the kernel refuses (#1703)."""

    def test_vlans_are_found_by_type_with_their_id_and_nic(self):
        with tempfile.TemporaryDirectory() as root:
            net = Path(root, "sys", "class", "net")
            for name, uevent in (("enp1s0", ""), ("vlan20", "DEVTYPE=vlan\nINTERFACE=vlan20\n"),
                                 ("storage", "DEVTYPE=vlan\nINTERFACE=storage\n"), ("wg0", "DEVTYPE=wireguard\n")):
                (net / name).mkdir(parents=True)
                (net / name / "operstate").write_text("up\n")
                (net / name / "uevent").write_text(uevent)
            (net / "enp1s0" / "device").mkdir()
            Path(root, "proc", "1", "net", "vlan").mkdir(parents=True)
            Path(root, "proc", "1", "net", "vlan", "config").write_text(
                "VLAN Dev name\t | VLAN ID\nName-Type: VLAN_NAME_TYPE_RAW_PLUS_VID_NO_PAD\n"
                "vlan20         | 20  | enp1s0\nstorage        | 30  | enp1s0\n")
            old = probe.SYS, probe.PROC
            probe.SYS, probe.PROC = str(Path(root, "sys")), str(Path(root, "proc"))
            try:
                rows = {row["name"]: row for row in probe.interfaces()}
            finally:
                probe.SYS, probe.PROC = old
        self.assertEqual({"enp1s0", "vlan20", "storage"}, set(rows), "a WireGuard link is not a LAN interface")
        self.assertEqual(("vlan", 20, "enp1s0"), (rows["vlan20"]["kind"], rows["vlan20"]["vlan_id"], rows["vlan20"]["link"]))
        self.assertEqual(("vlan", 30, "enp1s0"), (rows["storage"]["kind"], rows["storage"]["vlan_id"], rows["storage"]["link"]))


class ProbeV2Tests(unittest.TestCase):
    def test_cpu_flags_and_kernel_modules(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, "proc").mkdir()
            Path(root, "proc", "cpuinfo").write_text("processor : 0" + chr(10) + "flags : fpu sse4_1 sse4_2 avx" + chr(10))
            for name in ("vfio_pci", "nvme_tcp"):
                Path(root, "sys", "module", name).mkdir(parents=True)
            old = probe.SYS, probe.PROC
            probe.SYS, probe.PROC = str(Path(root, "sys")), str(Path(root, "proc"))
            try:
                facts = probe.v2_facts()
            finally:
                probe.SYS, probe.PROC = old
        self.assertTrue(facts["sse4_2"])
        self.assertEqual({"vfio_pci": True, "uio_pci_generic": False, "nvme_tcp": True}, facts["modules"])


if __name__ == "__main__":
    unittest.main()
