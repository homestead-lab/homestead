import base64
import copy
import json
import sys
import unittest
import urllib.error
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_vms as VMS
import homestead_vm_edit as VM_EDIT
import homestead_vm_list as VM_LIST
from rebind import bound_names, keep_bound
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster

# A VM whose DataVolume CDI refused: its URL was a file name.
VM = {"metadata": {"name": "web", "namespace": "lab", "uid": "u1", "resourceVersion": "10"},
      "spec": {"runStrategy": "RerunOnFailure",
               "dataVolumeTemplates": [{"metadata": {"name": "web-disk"},
                                        "spec": {"source": {"http": {"url": "ubuntu.img"}},
                                                 "pvc": {"resources": {"requests": {"storage": "20Gi"}}, "storageClassName": "longhorn-r2"}}}],
               "template": {"spec": {
                   "domain": {"cpu": {"cores": 2}, "memory": {"guest": "2Gi"},
                              "devices": {"disks": [{"name": "root", "disk": {"bus": "virtio"}, "bootOrder": 1},
                                                    {"name": "cloudinit", "disk": {"bus": "virtio"}}],
                                          "interfaces": [{"name": "default", "masquerade": {}, "model": "virtio"}]}},
                   "networks": [{"name": "default", "pod": {}}],
                   "volumes": [{"name": "root", "dataVolume": {"name": "web-disk"}},
                               {"name": "cloudinit", "cloudInitNoCloud": {"secretRef": {"name": "web-ci"}}}]}}},
      "status": {"printableStatus": "Stopped",
                 "conditions": [{"type": "Ready", "status": "False", "message": "VMI does not exist"},
                                {"type": "Failure", "status": "True",
                                 "message": "Error encountered while creating DataVolumes: Invalid source URL"}]}}
MADE = {"metadata": {"name": "web-old"}, "spec": {"resources": {"requests": {"storage": "10Gi"}}},
        "status": {"capacity": {"storage": "10Gi"}}}


def setUpModule():
    # No cluster here: a read on the way to what a test checks fails at once, as on CI,
    # instead of looking the API server's name up (tests/fakes/kube.py no_cluster).
    unittest.enterModuleContext(no_cluster())


class Cluster:
    def __init__(self, platform):
        self.vm = copy.deepcopy(VM)
        self.sent = []
        self.secret = {"userdata": base64.b64encode(b"#cloud-config\n").decode()}
        # Six test files share this fixture. What it replaces is put back when the
        # file's tests end (module cleanups run last first, so the first Cluster's
        # restore wins): a later file that reads VMs through server.py's binding,
        # once server has been imported, must not get this fake's 404s.
        # Everything VMS.bind() sets (bound_names), and the two it patches by hand.
        saved = {name: getattr(VMS, name) for name in (*bound_names(VMS), "platform", "images")}
        unittest.addModuleCleanup(lambda: [setattr(VMS, name, value) for name, value in saved.items()])
        VMS.bind(self.get, self.send, lambda *a, **k: [])
        VMS.platform = lambda: platform
        VMS.images = lambda: [{"name": "image-ubuntu", "namespace": "default", "display": "ubuntu", "size_gb": 3.5,
                               "storage_class": "longhorn-image-ubuntu"}]

    def get(self, path):
        if path.endswith("/virtualmachines/web"):
            return copy.deepcopy(self.vm)
        if path.endswith("/persistentvolumeclaims"):
            return {"items": [MADE]}
        if path.endswith("/secrets/web-ci"):
            return {"metadata": {"uid": "secret-uid", "resourceVersion": "20"}, "data": dict(self.secret)}
        if path.endswith("/datavolumes/web-disk"):
            return {"metadata": {"name": "web-disk", "uid": "dv-uid", "resourceVersion": "30"},
                    "status": {"phase": "ImportInProgress"}}
        if path.endswith("/namespaces/lab/datavolumes"):
            return {"items": [{"metadata": {"name": "web-disk", "namespace": "lab"},
                               "status": {"phase": "ImportInProgress", "progress": "47.5%"}}]}
        raise urllib.error.HTTPError(path, 404, "missing", None, None)

    def send(self, method, path, body=None, **kw):
        self.sent.append((method, path, body))
        if method == "PUT":
            self.vm = body
        return body


class VmEditTests(unittest.TestCase):
    def setUp(self):
        keep_bound(self, VMS)   # Cluster binds VMS; its module cleanup only runs when the file ends

    def test_a_refused_disk_says_so_and_a_stopped_vm_is_not_a_problem(self):
        Cluster({"harvester": True, "cdi": True})
        row = VM_LIST._row(copy.deepcopy(VM), {})
        self.assertIn("Invalid source URL", row["problem"])
        self.assertIn("never made", row["problem"])
        vm = copy.deepcopy(VM)
        vm["status"]["conditions"] = vm["status"]["conditions"][:1]
        self.assertEqual("", VM_LIST._row(vm, {})["problem"])

    def test_an_unmade_disk_takes_a_new_source(self):
        c = Cluster({"harvester": False, "cdi": True})
        with self.assertRaisesRegex(ValueError, "not a download address"):
            VM_EDIT.edit("lab", "web", {"disks": [{"name": "root", "source": {"url": "ubuntu.img"}}]})
        with self.assertRaisesRegex(ValueError, "existing DataVolume"):
            VM_EDIT.edit("lab", "web", {"disks": [{"name": "root", "source": {"url": "https://example.test/u.img"}}]})
        self.assertEqual([], c.sent)
        def read(path):
            if path.endswith("/datavolumes/web-disk"):
                raise urllib.error.HTTPError(path, 404, "not created", {}, None)
            return c.get(path)
        with mock.patch.object(VMS, "kget", side_effect=read):
            VM_EDIT.edit("lab", "web", {"disks": [{"name": "root", "source": {"url": "https://example.test/u.img"}}]})
        template = c.vm["spec"]["dataVolumeTemplates"][0]
        self.assertEqual("https://example.test/u.img", template["spec"]["source"]["http"]["url"])
        self.assertEqual({"resources": {"requests": {"storage": "20Gi"}}, "storageClassName": "longhorn-r2"},
                         template["spec"]["storage"])
        self.assertFalse(any(method == "DELETE" for method, _, _ in c.sent))

    def test_on_harvester_an_unmade_disk_can_become_an_image(self):
        c = Cluster({"harvester": True, "cdi": True})
        def read(path):
            if path.endswith("/datavolumes/web-disk"):
                raise urllib.error.HTTPError(path, 404, "not created", {}, None)
            return c.get(path)
        with mock.patch.object(VMS, "kget", side_effect=read):
            VM_EDIT.edit("lab", "web", {"disks": [{"name": "root", "source": {"image": "default/image-ubuntu"}}]})
        self.assertNotIn("dataVolumeTemplates", c.vm["spec"])
        claim = json.loads(c.vm["metadata"]["annotations"][VMS.CLAIM_TEMPLATES])[0]
        self.assertEqual(("web-disk", "longhorn-image-ubuntu"),
                         (claim["metadata"]["name"], claim["spec"]["storageClassName"]))
        self.assertEqual({"name": "root", "persistentVolumeClaim": {"claimName": "web-disk"}},
                         c.vm["spec"]["template"]["spec"]["volumes"][0])

    def test_adding_disks_nics_and_changing_boot_and_host(self):
        c = Cluster({"harvester": False, "cdi": False})
        VM_EDIT.edit("lab", "web", {"node": "node-1",
                                "disks": [{"name": "root", "boot": "2", "bus": "sata"}],
                                "add_disks": [{"kind": "disk", "size": "30", "storage_class": "local-path", "boot": 1}],
                                "nics": [{"name": "default", "model": "e1000", "mac": "52:54:00:AA:BB:CC"}],
                                "add_nics": [{"network": "default/vlan1"}]})
        tspec = c.vm["spec"]["template"]["spec"]
        disks = tspec["domain"]["devices"]["disks"]
        self.assertEqual((2, "sata"), (disks[0]["bootOrder"], disks[0]["disk"]["bus"]))
        self.assertEqual({"name": "disk-0", "disk": {"bus": "virtio"}, "bootOrder": 1}, disks[-1])
        post = next(b for m, p, b in c.sent if m == "POST")
        self.assertEqual(("web-disk-0", "30Gi", "local-path"),
                         (post["metadata"]["name"], post["spec"]["resources"]["requests"]["storage"],
                          post["spec"]["storageClassName"]))
        self.assertEqual({"kubernetes.io/hostname": "node-1"}, tspec["nodeSelector"])
        ifaces = tspec["domain"]["devices"]["interfaces"]
        self.assertEqual(("e1000", "52:54:00:aa:bb:cc"), (ifaces[0]["model"], ifaces[0]["macAddress"]))
        self.assertEqual({"name": "nic-0", "model": "virtio", "bridge": {}}, ifaces[1])
        self.assertEqual({"name": "nic-0", "multus": {"networkName": "default/vlan1"}}, tspec["networks"][1])
        with self.assertRaisesRegex(ValueError, "CD-ROM needs"):
            VM_EDIT.edit("lab", "web", {"add_disks": [{"kind": "cd-rom"}]})
        with self.assertRaisesRegex(ValueError, "pod network once"):
            VM_EDIT.edit("lab", "web", {"add_nics": [{"network": "pod"}]})

    def test_a_multicast_mac_is_refused_as_create_refuses_it(self):
        c = Cluster({"harvester": False, "cdi": False})
        with self.assertRaisesRegex(ValueError, "MAC must be a unicast hardware address like 52:54:00:12:34:56"):
            VM_EDIT.edit("lab", "web", {"nics": [{"name": "default", "mac": "01:00:5E:00:00:01"}]})
        self.assertEqual([], [m for m, p, b in c.sent if m in ("PUT", "PATCH")], "nothing is written")

    def test_detaching_keeps_the_volume_and_drops_its_template(self):
        c = Cluster({"harvester": False, "cdi": True})
        result = VM_EDIT.edit("lab", "web", {"disks": [{"name": "root", "remove": True}]})
        self.assertNotIn("dataVolumeTemplates", c.vm["spec"])
        self.assertEqual(["cloudinit"], [d["name"] for d in c.vm["spec"]["template"]["spec"]["domain"]["devices"]["disks"]])
        self.assertIn("detached and kept", result["detail"])
        self.assertFalse([m for m, p, b in c.sent if m == "DELETE" and "persistentvolumeclaims" in p])

    def test_deleting_mid_download_stops_it_instead_of_keeping_half_a_disk(self):
        c = Cluster({"harvester": False, "cdi": True})
        self.assertEqual([{"claim": "web-disk", "phase": "ImportInProgress", "progress": 47.5,
                           "seconds": 0, "stuck": False, "why": []}],
                         VM_LIST._filling(copy.deepcopy(VM), VM_LIST._datavolumes("lab")))
        result = VMS.delete("lab", "web")
        self.assertFalse([p for m, p, b in c.sent if m == "PATCH"])       # never released
        vm_delete = next(b for m, p, b in c.sent if m == "DELETE" and p.endswith("/virtualmachines/web"))
        self.assertEqual("Foreground", vm_delete["propagationPolicy"])
        self.assertIn(("DELETE", "/apis/cdi.kubevirt.io/v1beta1/namespaces/lab/datavolumes/web-disk", None), c.sent)
        self.assertIn("unfinished download", result["detail"])
        deleting = copy.deepcopy(VM)
        deleting["metadata"]["deletionTimestamp"] = "2026-09-24T12:00:00Z"
        self.assertEqual(("Deleting", []), (VM_LIST._row(deleting, {})["status"], VM_LIST._row(deleting, {})["actions"]))

    def test_an_import_stuck_scheduled_says_why(self):
        c = Cluster({"harvester": False, "cdi": True})
        dv = {"metadata": {"name": "web-disk", "namespace": "lab", "creationTimestamp": "2020-01-01T00:00:00Z"},
              "status": {"phase": "ImportScheduled",
                         "conditions": [{"type": "Bound", "status": "False", "message": "PVC prime-u9 Pending"}]}}
        pods = {"items": [{"metadata": {"name": "importer-prime-u9"},
                           "status": {"conditions": [{"type": "PodScheduled", "status": "False",
                                                      "message": "0/3 nodes are available: 3 Insufficient memory."}]}}]}
        get = c.get
        c.get = lambda path: (pods if path.endswith("/pods") else
                              {"metadata": {"uid": "u9"}} if path.endswith("/persistentvolumeclaims/web-disk") else get(path))
        keep_bound(self, VMS)   # put back what VMS.bind() sets
        VMS.bind(c.get, c.send, lambda ns, name, uid="": [{"type": "Warning", "message": f"{name}: waiting"}]
                 if name.startswith("prime-u9") and not name.endswith("scratch") else [])
        row = VM_LIST._filling(copy.deepcopy(VM), {("lab", "web-disk"): dv})[0]
        self.assertTrue(row["stuck"])
        self.assertEqual(["PVC prime-u9 Pending",
                          "the importer cannot be placed: 0/3 nodes are available: 3 Insufficient memory.",
                          "prime-u9: waiting"], row["why"])

    def test_a_vm_waiting_on_its_harvester_image_shows_the_download(self):
        Cluster({"harvester": True, "cdi": True})
        VMS.images = lambda: [{"name": "image-abc", "namespace": "lab", "display": "ubuntu.img", "progress": 42,
                               "ready": False, "failed": False, "message": ""}]
        vm = copy.deepcopy(VM)
        vm["spec"].pop("dataVolumeTemplates")
        vm["status"] = {"printableStatus": "Provisioning", "conditions": []}
        vm["metadata"]["annotations"] = {VMS.CLAIM_TEMPLATES: json.dumps([
            {"metadata": {"name": "web-disk", "annotations": {"harvesterhci.io/imageId": "lab/image-abc"}}}])}
        row = VM_LIST._row(vm, {})
        self.assertEqual([("web-disk", "ImageDownloading", 42.0)],
                         [(f["claim"], f["phase"], f["progress"]) for f in row["filling"]])

    def test_cloud_init_in_harvesters_secret_is_edited_there(self):
        c = Cluster({"harvester": True, "cdi": True})
        self.assertEqual({"user_data": "#cloud-config\n", "network_data": "", "source": "secret"},
                         VM_EDIT._read_cloud_init(copy.deepcopy(VM), "lab"))
        VM_EDIT.edit("lab", "web", {"cloud_init": {"user_data": "#cloud-config\nhostname: web\n", "network_data": ""}})
        patch = next(b for m, p, b in c.sent if m == "PATCH" and p.endswith("/secrets/web-ci"))
        self.assertEqual("#cloud-config\nhostname: web\n", base64.b64decode(patch["data"]["userdata"]).decode())


def _vms_bound():
    return VMS.kget, VMS.ksend, VMS.events_for, VMS.platform, VMS.images


class ClusterFixtureTests(unittest.TestCase):
    """Cluster binds homestead_vms to its fake for the file's tests; when the file
    ends, the next file reads VMs through server.py's binding again."""

    def test_the_cluster_puts_back_what_it_bound_when_its_file_ends(self):
        before = _vms_bound()
        Cluster({"harvester": False, "cdi": True})
        self.assertNotEqual(before, _vms_bound())
        # Running the module cleanups ends the file's no_cluster() too: put it back
        # when this test ends, pass or fail, for the rest of the file.
        self.addCleanup(lambda: unittest.enterModuleContext(no_cluster()))
        unittest.doModuleCleanups()
        self.assertEqual(before, _vms_bound())


if __name__ == "__main__":
    unittest.main()
