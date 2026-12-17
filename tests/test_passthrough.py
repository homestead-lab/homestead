import base64
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_kube as K
import homestead_host_access as HOSTACCESS
import homestead_operations as OPS
import homestead_passthrough as PASS
from fakes.kube import Kube

HOST = """CMDLINE BOOT_IMAGE=/vmlinuz root=/dev/mapper/vg-root ro intel_iommu=on iommu=pt
GROUPS 18
CPU GenuineIntel
PCI 0000:00:00.0|0x8086|0x3e30|0x060000|skl_uncore|0|0|
PCI 0000:01:00.0|0x10de|0x1e87|0x030000|nouveau|12|1|
PCI 0000:01:00.1|0x10de|0x10f8|0x040300|snd_hda_intel|12|0|
PCI 0000:00:01.0|0x8086|0x1901|0x060400|pcieport|12|0|
PCI 0000:03:00.0|0x8086|0x1533|0x020000|igb|15|0|enp3s0
PCI 0000:04:00.0|0x144d|0xa808|0x010802|nvme|16|0|
NAME 0000:01:00.0 "VGA compatible controller" "NVIDIA Corporation" "TU104 [GeForce RTX 2080]" -ra1 "" ""
USB 0bda|8153|00|Realtek|USB 10/100/1000 LAN|2-1
USB 1d6b|0003|09|Linux Foundation|3.0 root hub|usb2
USB 1a6e|089a|00||Coral|1-4
DEFAULT enp3s0
MOUNTED /sys/devices/pci0000:00/0000:00:1d.0/0000:04:00.0/nvme/nvme0/nvme0n1
END
"""


class Host:
    def __init__(self, out=HOST, action_out="OK\n"):
        self.out, self.action_out, self.scripts, self.changes = out, action_out, [], []

    def run(self, node, script, timeout=60, change=""):
        self.scripts.append(script)
        self.changes.append(change)
        return (self.out if script.startswith('echo "CMDLINE') else self.action_out), ""


KV_PATH = "/apis/kubevirt.io/v1/namespaces/kubevirt/kubevirts/kubevirt"


class Scene:
    """KubeVirt and one host, on the shared fake API (tests/fakes/kube.py).
    Its writes go round the real write guards, and KubeVirt's settings are
    patched the way the API server patches them."""

    def __init__(self, test, kv=None, harvester=False):
        kv = kv or {"metadata": {"name": "kubevirt", "namespace": "kubevirt"},
                    "spec": {"configuration": {"developerConfiguration": {"featureGates": []}}}}
        # The storage guard takes the job store's lock, which lives under its DATA_DIR.
        test.enterContext(mock.patch.object(OPS, "DATA_DIR", test.enterContext(tempfile.TemporaryDirectory())))
        self.kube = test.enterContext(Kube(
            {"apiVersion": "kubevirt.io/v1", "kind": "KubeVirt", **kv},
            {"apiVersion": "v1", "kind": "Node", "metadata": {"name": "node-1"},
             "status": {"allocatable": {"homestead.io/pci-10de-1e87": "1", "cpu": "8"}}}))
        self.harvester = harvester

    @property
    def kv(self):
        return self.kube.object(KV_PATH)

    @property
    def sent(self):
        return [(method, path, body) for method, path, body, _ in self.kube.writes]

    def edit(self, path, change):
        """Someone else changes the object at path; change(obj) edits a copy."""
        obj = self.kube.object(path)
        change(obj)
        self.kube.add(obj)

    def permit(self, devices):
        """The devices KubeVirt may hand out, as somebody saved them."""
        self.edit(KV_PATH, lambda kv: kv["spec"]["configuration"].update(permittedHostDevices=devices))


class PassthroughTests(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.cluster, self.host = Scene(self), Host()
        storage = mock.patch.object(PASS, "longhorn_block_paths", return_value=[])
        storage.start()
        self.addCleanup(storage.stop)
        self.bind()

    def bind(self, harvester=False):
        saved = (PASS.kget, PASS.ksend, PASS.hostrun, PASS.platform, PASS.DATA_DIR)
        self.addCleanup(lambda: PASS.bind(*saved))
        PASS.bind(K.kget, K.ksend, self.host,
                  lambda force=False: {"harvester": harvester, "distribution": "rke2" if harvester else "k3s"}, self.data)

    def test_a_host_is_read_with_its_iommu_groups_and_what_it_cannot_give_away(self):
        facts = PASS.inspect("node-1")
        self.assertTrue(facts["iommu"] and facts["cmdline_iommu"])
        rows = {r["address"]: r for r in facts["pci"]}
        gpu = rows["0000:01:00.0"]
        self.assertEqual(("NVIDIA Corporation TU104 [GeForce RTX 2080]", "nouveau", True, True),
                         (gpu["name"], gpu["driver"], gpu["boot_vga"], gpu["offered"]))
        self.assertEqual(["0000:01:00.1", "0000:00:01.0"], gpu["group_members"])
        self.assertIn("carries this host's network", rows["0000:03:00.0"]["problems"][0])
        self.assertIn("in use", rows["0000:04:00.0"]["problems"][0])
        self.assertFalse(rows["0000:00:00.0"]["offered"], "the chipset is not offered")
        self.assertEqual({"0bda:8153", "1a6e:089a"}, {f"{u['vendor']}:{u['product']}" for u in facts["usb"]},
                         "root hubs are left out")

    def test_resource_usage_distinguishes_saved_configurations_and_active_instances(self):
        self.cluster.permit({"pciHostDevices": [
            {"resourceName": "example/gpu", "pciVendorSelector": "10DE:1E87"}]})
        spec = {"domain": {"devices": {"hostDevices": [{"deviceName": "example/gpu"}]}}}
        for name in ("running", "stopped"):
            self.cluster.kube.add({"apiVersion": "kubevirt.io/v1", "kind": "VirtualMachine", "metadata": {"namespace": "lab", "name": name},
                                   "spec": {"template": {"spec": spec}}})
        vmis = [{"apiVersion": "kubevirt.io/v1", "kind": "VirtualMachineInstance", "metadata": {"namespace": "lab", "name": name},
                 "spec": spec, "status": {"phase": phase}}
                for name, phase in (("running", "Running"), ("pending", "Pending"), ("stopped", "Failed"))]
        for vmi in vmis:
            self.cluster.kube.add(vmi)
        row = PASS.resources(with_usage=True)["resources"][0]
        self.assertEqual(["lab/running", "lab/stopped"], row["configured_vms"])
        self.assertEqual(["lab/pending", "lab/running"], row["active_vms"])
        self.cluster.kube.react("GET", "/apis/kubevirt.io/v1/virtualmachineinstances",   # a list cut short
                                lambda method, path, body: {"items": vmis, "metadata": {"continue": "more"}})
        self.assertIn("usage_error", PASS.resources(with_usage=True))

    def test_a_gpu_goes_to_vfio_with_its_group_but_not_the_bridge_and_kubevirt_is_told(self):
        result = PASS.give("node-1", "0000:01:00.0")
        self.assertEqual(["0000:01:00.0", "0000:01:00.1"], result["moved"])
        script = self.host.scripts[-1]
        for part in ("modprobe vfio-pci", "driver_override", "drivers_probe", "homestead-vfio.service",
                     "systemctl enable", "/etc/homestead/vfio.list"):
            self.assertIn(part, script)
        self.assertNotIn("0000:00:01.0", script, "the PCI bridge stays with the host")
        permitted = self.cluster.kv["spec"]["configuration"]["permittedHostDevices"]["pciHostDevices"]
        self.assertEqual({("10DE:1E87", "homestead.io/pci-10de-1e87"), ("10DE:10F8", "homestead.io/pci-10de-10f8")},
                         {(r["pciVendorSelector"], r["resourceName"]) for r in permitted})
        self.assertIn("HostDevices", self.cluster.kv["spec"]["configuration"]["developerConfiguration"]["featureGates"])

    def test_the_hosts_network_and_system_disk_are_refused(self):
        for address, words in (("0000:03:00.0", "network"), ("0000:04:00.0", "in use")):
            with self.subTest(words=words), self.assertRaisesRegex(ValueError, words):
                PASS.give("node-1", address)
        self.assertFalse(any("driver_override" in s for s in self.host.scripts), "nothing was unbound")

    def test_nothing_is_handed_over_without_iommu(self):
        self.host.out = HOST.replace("GROUPS 18", "GROUPS 0")
        with self.assertRaisesRegex(ValueError, "IOMMU is off"):
            PASS.give("node-1", "0000:01:00.0")

    def test_iommu_goes_in_grub_for_the_next_restart(self):
        self.host.out = HOST.replace("GROUPS 18", "GROUPS 0")
        self.host.action_out = "OK intel_iommu=on iommu=pt\n"
        result = PASS.enable_iommu("node-1")
        self.assertTrue(result["restart_needed"])
        script = self.host.scripts[-1]
        self.assertIn("intel_iommu=on iommu=pt", script)
        self.assertIn("grub.homestead-backup", script)
        self.assertIn("update-grub", script)
        self.assertEqual(["", "Turn on IOMMU on node-1"], self.host.changes, "the look is a read; the change takes the lease")

    def test_a_device_given_back_is_no_longer_offered(self):
        PASS.give("node-1", "0000:01:00.0")
        PASS.take_back("node-1", "0000:01:00.0")
        script = self.host.scripts[-1]
        self.assertIn('echo > "$d/driver_override"', script)
        self.assertEqual([], self.cluster.kv["spec"]["configuration"]["permittedHostDevices"]["pciHostDevices"])

    def test_a_device_no_longer_on_the_host_is_still_taken_off_the_offer(self):
        PASS.give("node-1", "0000:01:00.0")
        # The card is pulled from the host before it is given back.
        self.host.out = "\n".join(line for line in HOST.splitlines() if "0000:01:00" not in line) + "\n"
        PASS.take_back("node-1", "0000:01:00.0")
        self.assertEqual([], self.cluster.kv["spec"]["configuration"]["permittedHostDevices"]["pciHostDevices"])

    def test_usb_is_offered_by_vendor_and_product(self):
        PASS.allow_usb("1a6e", "089a")
        usb = self.cluster.kv["spec"]["configuration"]["permittedHostDevices"]["usb"]
        self.assertEqual([{"resourceName": "homestead.io/usb-1a6e-089a", "selectors": [{"vendor": "1a6e", "product": "089a"}]}], usb)
        with self.assertRaisesRegex(ValueError, "vendor and product"):
            PASS.allow_usb("zz", "1")

    def test_inventory_survives_rebinding_and_keeps_device_names_without_host_work(self):
        facts = PASS.inspect("node-1")
        self.assertGreater(facts["inspected_at"], 0)
        self.bind()
        scripts = len(self.host.scripts)
        self.assertEqual(facts, PASS.inventory("node-1")["facts"])
        self.assertIsNone(PASS.inventory("missing")["facts"])
        self.cluster.permit({
            "pciHostDevices": [{"pciVendorSelector": "10DE:1E87", "resourceName": "other.test/gpu"}],
            "usb": [{"resourceName": "homestead.io/usb-1a6e-089a", "selectors": [{"vendor": "1a6e", "product": "089a"}]}]})
        gpu, usb = PASS.resources()["resources"]
        self.assertEqual("NVIDIA Corporation TU104 [GeForce RTX 2080]", gpu["label"])
        self.assertEqual("10DE:1E87", gpu["selector"])
        self.assertTrue(gpu["gpu"])
        self.assertFalse(usb["gpu"])
        self.assertEqual("0000:01:00.0", gpu["devices"][0]["address"])
        self.assertEqual("12", gpu["devices"][0]["group"])
        self.assertEqual([], gpu["nodes"], "a custom resource is not allocated merely because its hardware matches")
        self.assertEqual("Coral", usb["label"])
        self.assertEqual([], usb["nodes"], "cached names do not claim current availability")
        self.assertEqual(scripts, len(self.host.scripts), "reading names does not start helpers")
        self.assertEqual([], self.cluster.sent)

    def test_incomplete_inspection_cannot_replace_last_good_inventory(self):
        facts = PASS.inspect("node-1")
        self.host.out = "PCI partial\n"
        with self.assertRaisesRegex(ValueError, "could not check"):
            PASS.inspect("node-1")
        self.assertEqual(facts, PASS.inventory("node-1")["facts"])

    def test_retained_inventory_is_not_used_to_authorize_a_handoff(self):
        PASS.inspect("node-1")
        self.host.out = HOST.replace("GROUPS 18", "GROUPS 0")
        with self.assertRaisesRegex(ValueError, "IOMMU is off"):
            PASS.give("node-1", "0000:01:00.0")
        self.assertFalse(any("driver_override" in s for s in self.host.scripts))

    def test_display_cache_write_failure_does_not_block_inspection(self):
        with mock.patch.object(PASS.SHARED, "write_json", side_effect=OSError("read-only data")):
            facts = PASS.inspect("node-1")
        self.assertTrue(facts["complete"])
        self.assertEqual("read-only data", facts["inventory_error"])

    def test_refresh_replaces_removed_devices_and_dead_nodes_do_not_label_resources(self):
        PASS.inspect("node-1")
        self.cluster.permit({
            "pciHostDevices": [{"pciVendorSelector": "10DE:1E87", "resourceName": "homestead.io/pci-10de-1e87"}]})
        self.host.out = "\n".join(line for line in HOST.splitlines() if "0000:01:00.0" not in line) + "\n"
        PASS.inspect("node-1")
        self.assertEqual("10DE:1E87", PASS.resources()["resources"][0]["label"])
        self.host.out = HOST
        PASS.inspect("removed-node")
        self.assertEqual([], PASS.resources()["resources"][0]["devices"])

    def test_harvester_names_and_group_zero_come_from_current_inventory_crs(self):
        self.bind(harvester=True)
        self.cluster.permit({
            "pciHostDevices": [{"resourceName": "homestead.io/pci-10de-1e87"}]})
        path = f"{PASS.HV}/pcidevices"
        for device in [
            {"metadata": {"name": "node-1-0000010000"}, "status": {"nodeName": "node-1", "address": "0000:01:00.0", "classId": "0300",
                "iommuGroup": 0, "description": "Named GPU", "resourceName": "homestead.io/pci-10de-1e87"}},
            {"metadata": {"name": "node-1-0000010001"}, "status": {"nodeName": "node-1", "address": "0000:01:00.1", "classId": "0403",
                "iommuGroup": 0, "description": "Named audio"}}]:
            self.cluster.kube.add({"apiVersion": "devices.harvesterhci.io/v1beta1", "kind": "PCIDevice", **device})
        facts = PASS.inspect("node-1")
        self.assertEqual(["0000:01:00.1"], facts["pci"][0]["group_members"])
        gpu = PASS.resources()["resources"][0]
        self.assertEqual("Named GPU", gpu["label"])
        self.assertTrue(gpu["gpu"])
        self.assertEqual(0, gpu["devices"][0]["group"])
        for name in ("node-1-0000010000", "node-1-0000010001"):
            self.cluster.kube.discard(f"{path}/{name}")
        self.assertEqual([], PASS.resources()["resources"][0]["devices"], "old Harvester snapshots do not override live CRs")
        self.assertEqual([], self.host.scripts)

    def test_invalid_display_inventory_is_ignored(self):
        path = Path(self.data, "passthrough-inventory.json")
        for value in ("broken", '[]', '{"node-1": []}', '{"node-1": {"complete": true}}'):
            path.write_text(value, encoding="utf-8")
            self.assertIsNone(PASS.inventory("node-1")["facts"])
            self.assertEqual([], PASS.resources()["resources"])

    def test_the_scripts_are_valid_shell(self):
        for script in (PASS.INSPECT, PASS.vfio_script(["0000:01:00.0"], True), PASS.vfio_script(["0000:01:00.0"], False),
                       PASS.iommu_script("intel"), PASS.BOOT_SCRIPT, PASS.capture_script("0000:01:00.0")):
            try:
                result = subprocess.run(["sh", "-n"], input=script, text=True, capture_output=True)
            except FileNotFoundError:
                self.skipTest("no sh here")
            self.assertEqual(0, result.returncode, result.stderr)


ROM = b"\x55\xaa" + b"\x00" * 4094


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.gpu = {"address": "0000:01:00.0", "class": "0300", "driver": "vfio-pci",
                    "vendor": "10de", "device": "1c30", "resource": "example/gpu", "group_members": []}
        self.rom = bytearray(1024)
        self.rom[:2] = b"\x55\xaa"
        self.rom[24:26] = (32).to_bytes(2, "little")
        self.rom[32:36] = b"PCIR"
        self.rom[36:38] = (0x10de).to_bytes(2, "little")
        self.rom[38:40] = (0x1c30).to_bytes(2, "little")
        self.rom[48:50] = (2).to_bytes(2, "little")
        self.rom[53] = 128
        self.host = mock.Mock()
        self.read = mock.patch.object(PASS, "inspect", return_value={"pci": [self.gpu]})
        self.read.start()
        self.addCleanup(self.read.stop)
        self.get = mock.patch.object(PASS, "kget", return_value={"items": []})
        self.get.start()
        self.addCleanup(self.get.stop)
        self.runner = mock.patch.object(PASS, "hostrun", self.host)
        self.runner.start()
        self.addCleanup(self.runner.stop)

    def capture(self, raw=None):
        self.host.run.return_value = ("ROM\n" + base64.b64encode(self.rom if raw is None else raw).decode() + "\nEND\n", "")
        return PASS.capture_vbios("node-1", self.gpu["address"])

    def test_download_matches_card_and_read_is_bounded_without_unbinding(self):
        result = self.capture()
        self.assertEqual(bytes(self.rom), base64.b64decode(result["data"]))
        self.assertTrue(result["filename"].endswith("-10de-1c30.rom"))
        script = self.host.run.call_args.args[1]
        self.assertIn("count=161", script)
        self.assertIn('echo 0 > "$d/rom"', script)
        self.assertNotIn("unbind", script)
        self.assertNotIn("reset", script)

    def test_active_host_driver_and_non_gpu_are_refused_without_read(self):
        for driver, klass in (("i915", "0300"), ("vfio-pci", "0200")):
            self.gpu.update(driver=driver, **{"class": klass})
            with self.assertRaises(ValueError):
                self.capture()
        self.host.run.assert_not_called()

    def test_vm_use_and_failed_inventory_are_refused_without_read(self):
        PASS.kget.return_value = {"items": [{"metadata": {"name": "busy"}, "status": {"nodeName": "node-1", "phase": "Running"},
            "spec": {"domain": {"devices": {"hostDevices": [{"deviceName": "example/gpu"}]}}}}]}
        with self.assertRaisesRegex(ValueError, "Stop VM busy"):
            self.capture()
        PASS.kget.side_effect = OSError("unavailable")
        with self.assertRaisesRegex(ValueError, "could not check which VMs"):
            self.capture()
        self.host.run.assert_not_called()

    def test_bad_truncated_wrong_card_and_oversized_roms_are_not_downloaded(self):
        wrong = bytearray(self.rom)
        wrong[38:40] = (0xffff).to_bytes(2, "little")
        for raw in (b"MZ", self.rom[:600], wrong, b"\x55\xaa" + b"\0" * PASS.ROM_LIMIT):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                self.capture(raw)

    def test_read_failure_is_actionable_and_shell_input_is_checked(self):
        self.host.run.return_value = ("ERR This GPU ROM cannot be read\n", "")
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            PASS.capture_vbios("node-1", self.gpu["address"])
        with self.assertRaises(ValueError):
            PASS.capture_script("0000:01:00.0; reboot")

    def test_capture_wakes_card_and_restores_power_policy_after_success_or_read_failure(self):
        if not shutil.which("sh"):
            self.skipTest("no sh here")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            device = root / "gpu"
            (device / "power").mkdir(parents=True)
            (device / "rom").write_text("0\n")
            fixture = root / "fixture.rom"
            fixture.write_bytes(self.rom)
            commands = root / "bin"
            commands.mkdir()
            dd = commands / "dd"
            dd.write_text('''#!/bin/sh
[ "$(cat "$GPU_TEST_DEVICE/power/control")" = on ] || exit 9
[ "$GPU_TEST_FAIL" != 1 ] || exit 1
for arg; do case "$arg" in of=*) output=${arg#of=} ;; esac; done
cat "$GPU_TEST_ROM" > "$output"
''', encoding="utf-8")
            dd.chmod(0o755)
            script = PASS.capture_script(self.gpu["address"]).replace(
                "d=/sys/bus/pci/devices/" + self.gpu["address"], "d=" + shlex.quote(device.as_posix()))
            # Set PATH inside sh so this also works with Git Bash on Windows.
            script = "PATH=" + shlex.quote(commands.as_posix()) + ":$PATH\n" + script
            for policy in ("auto", "on"):
                for fail in ("0", "1"):
                    with self.subTest(policy=policy, fail=fail):
                        (device / "power/control").write_text(policy + "\n")
                        result = subprocess.run(["sh"], input=script, text=True, capture_output=True,
                            env={**os.environ, "GPU_TEST_DEVICE": device.as_posix(),
                                 "GPU_TEST_ROM": fixture.as_posix(), "GPU_TEST_FAIL": fail})
                        self.assertEqual(policy, (device / "power/control").read_text().strip())
                        self.assertEqual("0", (device / "rom").read_text().strip())
                        if fail == "1":
                            self.assertNotEqual(0, result.returncode)
                            self.assertIn("GPU ROM cannot be read", result.stdout)
                        else:
                            self.assertEqual(0, result.returncode, result.stderr)
                            self.assertEqual(bytes(self.rom), base64.b64decode("".join(result.stdout.splitlines()[1:-1])))

    def test_capture_route_requires_admin(self):
        import homestead_route_policy as policy
        self.assertEqual("admin", policy.role("/api/passthrough/vbios/capture", "POST"))


class VmTests(unittest.TestCase):
    def setUp(self):
        self.cluster = Scene(self, {"metadata": {"name": "kubevirt", "namespace": "kubevirt"},
                                "spec": {"configuration": {"developerConfiguration": {"featureGates": []},
                                                           "permittedHostDevices": {"pciHostDevices": [
                                                               {"pciVendorSelector": "10DE:1E87", "resourceName": "homestead.io/pci-10de-1e87"}]}}}})
        saved = (PASS.kget, PASS.ksend, PASS.hostrun, PASS.platform, PASS.DATA_DIR)
        self.addCleanup(lambda: PASS.bind(*saved))
        PASS.bind(K.kget, K.ksend, Host(), lambda force=False: {"distribution": "k3s"}, tempfile.mkdtemp())

    def vm(self):
        return {"metadata": {"name": "gaming"}, "spec": {"template": {"metadata": {}, "spec": {"domain": {"devices": {}}}}}}

    def test_only_admins_can_change_vm_devices_or_roms(self):
        resource = "homestead.io/pci-10de-1e87"
        changes = (
            {"add": [{"resource": resource}]},
            {"map": {"gpu": resource}},
            {"remove": ["gpu"]},
            {"roms": {"gpu": base64.b64encode(ROM).decode()}},
        )
        for change in changes:
            with self.subTest(change=change):
                vm, effects = self.vm(), []
                before = json.loads(json.dumps(vm))
                with HOSTACCESS.acting_as("operator"), self.assertRaisesRegex(HOSTACCESS.Refused, "only an admin"):
                    PASS.edit_vm(vm, "lab", change, effects)
                self.assertEqual(before, vm)
                self.assertEqual([], effects)

        vm = self.vm()
        with HOSTACCESS.acting_as("admin"):
            self.assertTrue(PASS.edit_vm(vm, "lab", {"add": [{"resource": resource}]}, []))
        self.assertEqual(resource, PASS.vm_devices(vm)[0]["resource"])

    def test_a_device_vms_may_use_is_added_and_one_they_may_not_is_refused(self):
        vm, effects = self.vm(), []
        self.assertTrue(PASS.edit_vm(vm, "lab", {"add": [{"resource": "homestead.io/pci-10de-1e87"}]}, effects))
        self.assertEqual([{"name": "hostdev-0", "deviceName": "homestead.io/pci-10de-1e87"}],
                         vm["spec"]["template"]["spec"]["domain"]["devices"]["hostDevices"])
        with self.assertRaisesRegex(ValueError, "Give it to VMs from its host"):
            PASS.edit_vm(self.vm(), "lab", {"add": [{"resource": "homestead.io/pci-dead-beef"}]}, [])

    def test_a_rom_rides_in_a_hook_script_of_the_vms_own(self):
        vm, effects = self.vm(), []
        PASS.edit_vm(vm, "lab", {"add": [{"resource": "homestead.io/pci-10de-1e87"}],
                                 "roms": {"hostdev-0": base64.b64encode(ROM).decode()}}, effects)
        annotations = vm["spec"]["template"]["metadata"]["annotations"]
        hook = json.loads(annotations[PASS.HOOK_ANNOTATION])
        self.assertEqual([{"args": ["--version", "v1alpha2"], "configMap": {"name": "gaming-vbios", "key": "vbios.py",
                                                                           "hookPath": "/usr/bin/onDefineDomain"}}], hook)
        configmap = next(e for e in effects if e["kind"] == "configmap")
        self.assertIn("gaming-vbios", configmap["path"])
        self.assertIn({"kind": "kubevirt-gates", "gates": ["Sidecar"]}, effects)
        # Saved, the ROM is read back from its ConfigMap for the next edit.
        self.cluster.kube.add(configmap["body"])
        self.assertEqual({"hostdev-0": ROM}, PASS.current_roms(vm, "lab"))

    def test_the_hook_names_the_rom_on_the_right_device_and_never_breaks_the_vm(self):
        script = PASS.hook_script({"hostdev-0": ROM}, sidecar_index=2)
        domain = ("<domain><devices><hostdev type='pci'><alias name='ua-hostdevice-hostdev-0'/></hostdev>"
                  "<hostdev type='pci'><alias name='ua-hostdevice-hostdev-1'/></hostdev></devices></domain>")
        with tempfile.TemporaryDirectory() as hooks:
            # Model the sidecar's subPath mount and compute's parent mount.
            sidecar = Path(hooks, "hook-sidecar-2")
            sidecar.mkdir()
            code = script.replace('HOOKS = "/var/run/kubevirt-hooks"', f"HOOKS = {json.dumps(str(sidecar))}")
            code = code.replace('QEMU_HOOKS = "/var/run/kubevirt-hooks/hook-sidecar-2"', f"QEMU_HOOKS = {json.dumps(str(sidecar))}")
            out = subprocess.run([sys.executable, "-c", code, "--vmi", "{}", "--domain", domain],
                                 capture_output=True, text=True)
            self.assertIn(f"<rom bar=\"on\" file=\"{hooks}", out.stdout.replace("\\\\", "\\"))
            self.assertEqual(1, out.stdout.count("<rom"), "only the device the ROM is for")
            import xml.etree.ElementTree as ET
            path = ET.fromstring(out.stdout).find(".//rom").get("file")
            self.assertEqual(ROM, Path(path).read_bytes(), "QEMU can open the generated ROM path")
            self.assertEqual(str(sidecar / "vbios-hostdev-0.rom"), path)
        broken = subprocess.run([sys.executable, "-c", script, "--vmi", "{}", "--domain", "<not xml"],
                                capture_output=True, text=True)
        self.assertEqual("<not xml", broken.stdout, "the domain goes on unchanged")

    def test_new_devices_have_stable_names_and_existing_devices_can_be_remapped(self):
        vm = self.vm()
        resource = "homestead.io/pci-10de-1e87"
        PASS.edit_vm(vm, "lab", {"add": [{"name": "gpu-main", "resource": resource}],
                                "roms": {"gpu-main": base64.b64encode(ROM).decode()}}, [])
        self.assertEqual("gpu-main", PASS.vm_devices(vm)[0]["name"])
        with mock.patch.object(PASS, "resources", return_value={"resources": [{"resource": "example.test/gpu-new"}]}):
            PASS.edit_vm(vm, "lab", {"map": {"gpu-main": "example.test/gpu-new"}}, [], {"gpu-main": ROM})
        self.assertEqual("example.test/gpu-new", PASS.vm_devices(vm)[0]["resource"])
        self.assertTrue(PASS.vm_devices(vm)[0]["rom"])
        with self.assertRaisesRegex(ValueError, "unique valid name"):
            PASS.edit_vm(vm, "lab", {"add": [{"name": "gpu-main", "resource": resource}]}, [])

    def test_missing_managed_rom_is_not_silently_lost(self):
        vm = self.vm()
        PASS.edit_vm(vm, "lab", {"add": [{"resource": "homestead.io/pci-10de-1e87"}],
                                "roms": {"hostdev-0": base64.b64encode(ROM).decode()}}, [])
        with self.assertRaisesRegex(ValueError, "vBIOS ConfigMap is missing or incomplete"):
            PASS.current_roms(vm, "lab")

    def test_gpu_mapping_and_roms_cannot_target_usb_resources(self):
        vm = self.vm()
        vm["spec"]["template"]["spec"]["domain"]["devices"]["gpus"] = [{"name": "gpu", "deviceName": "old/gpu"}]
        with mock.patch.object(PASS, "resources", return_value={"resources": [{"resource": "example.test/usb", "kind": "usb"}]}):
            with self.assertRaisesRegex(ValueError, "needs a PCI device"):
                PASS.edit_vm(vm, "lab", {"map": {"gpu": "example.test/usb"}}, [])
            with self.assertRaisesRegex(ValueError, "USB devices cannot use"):
                PASS.edit_vm(self.vm(), "lab", {"add": [{"name": "usb", "resource": "example.test/usb"}],
                    "roms": {"usb": base64.b64encode(ROM).decode()}}, [])

    def test_combined_rom_limit_is_checked_before_a_configmap_is_written(self):
        rom = base64.b64encode(b"\x55\xaa" + b"\x00" * (400 * 1024)).decode()
        resource = "homestead.io/pci-10de-1e87"
        with self.assertRaisesRegex(ValueError, "vBIOS files together"):
            PASS.edit_vm(self.vm(), "lab", {"add": [{"resource": resource}, {"resource": resource}],
                "roms": {"hostdev-0": rom, "hostdev-1": rom}}, [])

    def test_roms_are_checked(self):
        for raw, words in ((b"MZ" + b"\x00" * 10, "55 AA"), (b"\x55\xaa" + b"\x00" * (PASS.ROM_LIMIT + 1), "fits")):
            with self.subTest(words=words), self.assertRaisesRegex(ValueError, words):
                PASS.check_rom(base64.b64encode(raw).decode())

    def test_removing_the_device_removes_its_rom_and_the_hook(self):
        vm, effects = self.vm(), []
        PASS.edit_vm(vm, "lab", {"add": [{"resource": "homestead.io/pci-10de-1e87"}],
                                 "roms": {"hostdev-0": base64.b64encode(ROM).decode()}}, effects)
        effects = []
        PASS.edit_vm(vm, "lab", {"remove": ["hostdev-0"]}, effects, {"hostdev-0": ROM})
        self.assertNotIn("hostDevices", vm["spec"]["template"]["spec"]["domain"]["devices"])
        self.assertNotIn("annotations", vm["spec"]["template"]["metadata"])
        self.assertEqual({"kind": "configmap", "path": "/api/v1/namespaces/lab/configmaps/gaming-vbios", "body": None},
                         next(e for e in effects if e["kind"] == "configmap"))


if __name__ == "__main__":
    unittest.main()
