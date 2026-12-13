import sys
import contextlib
import unittest
from unittest import mock
import urllib.error
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_imports as imports
import homestead_vm_create as VM_CREATE
from fakes.storage_classes import storage_classes
sys.path.insert(0, str(Path(__file__).resolve().parent))
from rebind import keep_bound


class VmDiskImportTests(unittest.TestCase):
    def setUp(self):
        self.objects = {}
        self.sent = []

        def get(path):
            if path in self.objects:
                return self.objects[path]
            if path.endswith(("/persistentvolumeclaims", "/persistentvolumes", "/pods")):
                return {"items": []}
            raise urllib.error.HTTPError(path, 404, "missing", {}, None)

        def send(method, path, body=None, **kwargs):
            self.sent.append((method, path, body))
            return body

        keep_bound(self, imports)
        imports.kget = get
        imports.ksend = send
        imports.NS = "lab"
        imports._cache = {}
        class Ops:
            @staticmethod
            def dispatch_guard():
                return contextlib.nullcontext()

            @staticmethod
            def start(kind, title, resource, href, ref, message):
                return {"id": "op1"}

            @staticmethod
            def record_phase(*args, **kwargs):
                return {"id": "op1"}
        self.ops = Ops

    def test_import_builds_cdi_datavolume_without_returning_source_url(self):
        secret_url = "https://images.example.test/server.qcow2?token=sensitive"
        result = VM_CREATE.import_vm_disk({
            "namespace": "lab", "name": "server-disk", "source_url": secret_url,
            "size_gb": 32, "storage_class": "longhorn-r2",
            "access_mode": "ReadWriteOnce", "checksum": "sha256:" + "a" * 64,
        }, ops=self.ops)
        self.assertNotIn("sensitive", repr(result))
        method, path, body = self.sent[-1]
        self.assertEqual("POST", method)
        self.assertEqual(
            "/apis/cdi.kubevirt.io/v1beta1/namespaces/lab/datavolumes", path)
        self.assertEqual("kubevirt", body["spec"]["contentType"])
        self.assertEqual(secret_url, body["spec"]["source"]["http"]["url"])
        self.assertEqual("sha256:" + "a" * 64,
                         body["spec"]["source"]["http"]["checksum"])
        self.assertEqual("32Gi", body["spec"]["storage"]["resources"]["requests"]["storage"])
        self.assertEqual("Filesystem", body["spec"]["storage"]["volumeMode"])
        self.assertNotIn("url", repr(body["metadata"]))

    def test_an_unnamed_class_follows_the_one_rule(self):
        """No class named: the one class every new volume goes on (#1125), not
        a fixed longhorn-r2; here the install class is absent and Harvester's
        is the cluster's default."""
        storage_classes(self, {"name": "harvester-longhorn", "provisioner": "driver.longhorn.io",
                                                  "default": True, "internal": False, "made_for": ""}, install="longhorn-r2")
        VM_CREATE.import_vm_disk({"namespace": "lab", "name": "server-disk",
                                  "source_url": "https://images.example.test/server.qcow2"}, ops=self.ops)
        self.assertEqual("harvester-longhorn", self.sent[-1][2]["spec"]["storage"]["storageClassName"])

    def test_an_unread_class_list_is_said_and_nothing_is_sent(self):
        def unread():
            raise urllib.error.URLError("connection refused")
        storage_classes(self)
        self.enterContext(mock.patch.object(VM_CREATE.STORAGE_CLASSES, "storage_classes", unread))
        with self.assertRaisesRegex(RuntimeError, "Homestead could not read the storage classes. It did not "
                                                  "choose one for the disk: .*connection refused"):
            VM_CREATE.import_vm_disk({"namespace": "lab", "name": "server-disk",
                                      "source_url": "https://images.example.test/server.qcow2"}, ops=self.ops)
        self.assertEqual([], self.sent)

    def test_import_rejects_unsafe_source_and_bad_checksum(self):
        with self.assertRaisesRegex(ValueError, "HTTP or HTTPS"):
            VM_CREATE.import_vm_disk({"name": "disk", "source_url": "file:///tmp/disk.qcow2"})
        with self.assertRaisesRegex(ValueError, "credentials"):
            VM_CREATE.import_vm_disk({"name": "disk", "source_url": "https://user:pass@example.test/a.vmdk"})
        with self.assertRaisesRegex(ValueError, "checksum"):
            VM_CREATE.import_vm_disk({"name": "disk", "source_url": "https://example.test/a.vmdk",
                                    "checksum": "sha256:1234"})
        self.assertEqual([], self.sent)

    def test_plan_blocks_either_datavolume_or_pvc_conflict(self):
        dv_path = "/apis/cdi.kubevirt.io/v1beta1/namespaces/lab/datavolumes/taken"
        pvc_path = "/api/v1/namespaces/lab/persistentvolumeclaims/taken"
        self.objects[dv_path] = {"metadata": {"name": "taken"}}
        self.objects[pvc_path] = {"metadata": {"name": "taken"}}
        plan = VM_CREATE.vm_disk_import_plan("lab", "taken")
        self.assertFalse(plan["ready"])
        self.assertEqual({"DataVolume", "PersistentVolumeClaim"},
                         {item["kind"] for item in plan["conflicts"]})
        with self.assertRaisesRegex(ValueError, "already exists"):
            VM_CREATE.import_vm_disk({"name": "taken", "source_url": "https://example.test/a.qcow2"})

    def test_list_returns_status_but_never_source_url(self):
        self.objects["/apis/cdi.kubevirt.io/v1beta1/datavolumes"] = {"items": [{
            "metadata": {"namespace": "lab", "name": "router-disk",
                         "labels": {VM_CREATE.VM_DISK_LABEL: "true"}},
            "spec": {"source": {"http": {"url": "https://example.test/a.vmdk?token=secret"}},
                     "storage": {"storageClassName": "longhorn-r2",
                                 "accessModes": ["ReadWriteOnce"],
                                 "resources": {"requests": {"storage": "16Gi"}}}},
            "status": {"phase": "ImportInProgress", "progress": "47.3%", "claimName": "router-disk"},
        }]}
        self.objects["/apis/kubevirt.io/v1/virtualmachines"] = {"items": []}
        rows = VM_CREATE.list_vm_disks()
        self.assertEqual(47.3, rows[0]["progress"])
        self.assertEqual("16Gi", rows[0]["capacity"])
        self.assertNotIn("example.test", repr(rows))
        self.assertNotIn("secret", repr(rows))

    def test_vm_can_attach_completed_import_without_copy_or_password(self):
        disk_path = "/apis/cdi.kubevirt.io/v1beta1/namespaces/lab/datavolumes/server-disk"
        self.objects[disk_path] = {"status": {"phase": "Succeeded"}}
        self.objects["/apis/kubevirt.io/v1/virtualmachines"] = {"items": []}
        result = VM_CREATE.commit_vm(VM_CREATE.prepare_vm({"name": "server", "namespace": "lab",
                                                             "disk_import": "server-disk", "password": ""}))
        vm = self.sent[-1][2]
        self.assertEqual("server-disk", result["datavolume"])
        self.assertNotIn("dataVolumeTemplates", vm["spec"])
        pod_spec = vm["spec"]["template"]["spec"]
        self.assertEqual([{"name": "root", "dataVolume": {"name": "server-disk"}}],
                         pod_spec["volumes"])
        self.assertEqual(1, len(pod_spec["domain"]["devices"]["disks"]))

    def test_vm_refuses_incomplete_or_already_attached_import(self):
        disk_path = "/apis/cdi.kubevirt.io/v1beta1/namespaces/lab/datavolumes/server-disk"
        self.objects[disk_path] = {"status": {"phase": "ImportInProgress"}}
        with self.assertRaisesRegex(ValueError, "not ready"):
            VM_CREATE.commit_vm(VM_CREATE.prepare_vm({"name": "server", "disk_import": "server-disk"}))
        self.objects[disk_path]["status"]["phase"] = "Succeeded"
        self.objects["/apis/kubevirt.io/v1/virtualmachines"] = {"items": [{
            "metadata": {"namespace": "lab", "name": "existing"},
            "spec": {"template": {"spec": {"volumes": [
                {"name": "root", "dataVolume": {"name": "server-disk"}}]}}},
        }]}
        with self.assertRaisesRegex(ValueError, "already attached"):
            VM_CREATE.commit_vm(VM_CREATE.prepare_vm({"name": "server", "disk_import": "server-disk"}))


if __name__ == "__main__":
    unittest.main()


class ImportedVmDisksTests(unittest.TestCase):
    """A VM from Unraid: its boot disk on the bus it was installed on, and more."""
    setUp = VmDiskImportTests.setUp

    def ready(self, name):
        self.objects[f"/apis/cdi.kubevirt.io/v1beta1/namespaces/lab/datavolumes/{name}"] = {"status": {"phase": "Succeeded"}}

    def test_the_boot_bus_and_extra_disks_come_through(self):
        self.objects["/apis/kubevirt.io/v1/virtualmachines"] = {"items": []}
        self.ready("win-disk"); self.ready("win-disk-2")
        prepared = VM_CREATE.prepare_vm({"name": "win", "disk_import": "win-disk", "disk_bus": "sata", "start": False,
                                       "extra_disks": [{"name": "win-disk-2", "bus": "virtio"}]}, {"cdi": True})
        spec = prepared["vm"]["spec"]["template"]["spec"]
        self.assertEqual([{"name": "root", "disk": {"bus": "sata"}, "bootOrder": 1},
                          {"name": "disk2", "disk": {"bus": "virtio"}}], spec["domain"]["devices"]["disks"])
        self.assertEqual({"name": "disk2", "dataVolume": {"name": "win-disk-2"}}, spec["volumes"][1])
        self.assertEqual("Halted", prepared["vm"]["spec"]["runStrategy"])

    def test_an_extra_disk_not_yet_arrived_is_refused(self):
        self.objects["/apis/kubevirt.io/v1/virtualmachines"] = {"items": []}
        self.ready("win-disk")
        with self.assertRaises(ValueError):
            VM_CREATE.prepare_vm({"name": "win", "disk_import": "win-disk", "extra_disks": ["win-disk-2"]}, {"cdi": True})
        with self.assertRaises(ValueError):
            VM_CREATE.prepare_vm({"name": "win", "disk_import": "win-disk", "disk_bus": "ide"}, {"cdi": True})
