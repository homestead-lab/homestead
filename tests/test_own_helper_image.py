"""The node probe, the runtime helpers and every other helper pod run
Homestead's own image, of the running release: one image Homestead builds,
upgrades and scans, rather than a stock python:3.12-alpine or alpine:3.24 that
can lag Alpine's security fixes (November 2026, krb5-libs; December 2026,
OpenSSL and busybox). An init container or sidecar written into a long-running
pod keeps the image it was written with, so an upgrade restarts nothing."""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import homestead_hostrun as HOSTRUN
import homestead_names as NAMES
import homestead_nodeshell as NODESHELL
import homestead_probe as PROBE
import homestead_runtime as RUNTIME
import homestead_share_recycle as RECYCLE
import homestead_shares as SHARES
import homestead_specs as SPECS
import homestead_version
import homestead_volowner as VOLOWNER


class OwnImageTests(unittest.TestCase):
    def test_the_probe_runs_homesteads_image_of_this_release_as_root(self):
        daemonset = PROBE.manifest("2.8.400")[1]
        containers = {c["name"]: c for c in daemonset["spec"]["template"]["spec"]["containers"]}
        for name in ("probe", "smart"):
            self.assertEqual(NAMES.IMAGE + ":2.8.400", containers[name]["image"], name)
        # The stock image ran it as root; Homestead's defaults to its own user.
        security = containers["probe"]["securityContext"]
        self.assertEqual((0, False, ["ALL"], True),
                         (security["runAsUser"], security["allowPrivilegeEscalation"],
                          security["capabilities"]["drop"], security["readOnlyRootFilesystem"]))

    def test_runtime_helpers_run_homesteads_image_of_this_release(self):
        with mock.patch("homestead_platform.detect", lambda *_: {"distribution": "k3s"}):
            pod = RUNTIME.pod("p", "lab", "node1", "true", "image-scan")
        self.assertEqual(NAMES.IMAGE + ":" + homestead_version.VERSION, pod["spec"]["containers"][0]["image"])

    def test_no_stock_python_image_is_pulled_or_shipped(self):
        # homestead_probe names it only to replace it in a probe installed before.
        self.assertNotIn("python:3.12-alpine", repr(PROBE.manifest("2.8.400")))
        self.assertEqual(("python:3.12-alpine",), PROBE.MANAGED_IMAGES)
        for rel in ("server/homestead_runtime.py", "deploy/nodeprobe.yaml",
                    "charts/homestead/templates/nodeprobe.yaml", "charts/homestead/Chart.yaml"):
            with self.subTest(rel=rel):
                self.assertNotIn("python:3.12-alpine", (ROOT / rel).read_text(encoding="utf-8"))


class HelperPodTests(unittest.TestCase):
    def test_the_helper_image_is_homesteads_of_this_release(self):
        self.assertEqual(NAMES.IMAGE + ":" + homestead_version.VERSION, NAMES.HELPER_IMAGE)

    def test_no_server_module_runs_the_stock_alpine_image(self):
        # homestead_names recognises it in pods written before; a scheduled
        # job's image is the person's own choice, alpine:3.24 its default.
        allowed = {"homestead_names.py", "homestead_scheduled_jobs.py"}
        for path in sorted((ROOT / "server").glob("*.py")):
            if path.name not in allowed:
                with self.subTest(path=path.name):
                    self.assertNotIn('"alpine:3.24', path.read_text(encoding="utf-8"))

    def test_host_helpers_are_privileged_and_root_on_an_image_that_defaults_to_its_own_user(self):
        for pod in (HOSTRUN.body("node-1"), NODESHELL.body("node-1", until=0)):
            container = pod["spec"]["containers"][0]
            self.assertEqual(NAMES.HELPER_IMAGE, container["image"])
            self.assertEqual({"privileged": True, "runAsUser": 0}, container["securityContext"])

    def test_every_helper_container_that_ran_as_alpines_root_asks_for_root(self):
        # The stock image ran as root; Homestead's runs as 10001 unless asked.
        for rel in ("homestead_container_import.py", "homestead_imports.py", "homestead_isos.py",
                    "homestead_unraid_vms.py", "homestead_node_actions.py", "homestead_reclass.py",
                    "homestead_restructure.py", "homestead_files.py"):
            text = (ROOT / "server" / rel).read_text(encoding="utf-8")
            with self.subTest(rel=rel):
                self.assertEqual(text.count('"image": NAMES.HELPER_IMAGE') + text.count('"image": IMAGE'),
                                 text.count('"runAsUser": 0'))

    def test_samba_and_app_init_containers_use_it_when_written(self):
        self.assertEqual(NAMES.HELPER_IMAGE, VOLOWNER.init_container([("data", "", 1000, 1000, 0o755)])["image"])
        self.assertEqual(NAMES.HELPER_IMAGE, SHARES.shared_group_init([{"name": "v0"}], 101)["image"])
        cleaner = RECYCLE.cleaner([{"name": "media", "recycle_days": 7}], {"media": {"name": "v0"}})
        self.assertEqual(NAMES.HELPER_IMAGE, cleaner["image"])

    def test_a_written_helper_keeps_its_image_until_something_else_changes(self):
        rendered = SHARES.shared_group_init([{"name": "v0"}], 101)
        for old in ("alpine:3.24", "ghcr.io/homestead-lab/homestead:2.9.1-dev.8"):
            with self.subTest(old=old):
                written = {**rendered, "image": old}
                self.assertEqual(old, SPECS.kept_image(written, rendered)["image"])
                changed = SHARES.shared_group_init([{"name": "v0"}, {"name": "v1"}], 101)
                self.assertEqual(NAMES.HELPER_IMAGE, SPECS.kept_image(written, changed)["image"])
        self.assertEqual(NAMES.HELPER_IMAGE, SPECS.kept_image({**rendered, "image": "example/x:1"}, rendered)["image"],
                         "an image Homestead never wrote is replaced")
        self.assertIs(rendered, SPECS.kept_image(None, rendered))

    def test_the_recycle_cleaner_keeps_its_image_across_an_upgrade(self):
        rows, mounts = [{"name": "media", "recycle_days": 7}], {"media": {"name": "v0"}}
        old = {**RECYCLE.cleaner(rows, mounts), "image": "alpine:3.24"}
        spec = {"containers": [{"name": "samba"}, old]}
        RECYCLE.place_cleaner(spec, "samba", rows, mounts)
        self.assertEqual("alpine:3.24", spec["containers"][1]["image"])
        RECYCLE.place_cleaner(spec, "samba", [{"name": "media", "recycle_days": 30}], mounts)
        self.assertEqual(NAMES.HELPER_IMAGE, spec["containers"][1]["image"])

    def test_the_release_scan_pulls_no_stock_helper_image(self):
        script = (ROOT / "scripts" / "security_scan.sh").read_text(encoding="utf-8")
        self.assertNotIn("alpine", script)
        self.assertFalse((ROOT / "scripts" / "trivyignore-helpers").exists())


if __name__ == "__main__":
    unittest.main()
