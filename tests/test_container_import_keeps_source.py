"""A container import keeps what the container ran with on the source (#1702).

Each test reads a container the way Docker reports it, and checks what the
import offers or creates from it.
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

import homestead_imports as imports
import homestead_container_import as CONTAINER_IMPORT
import homestead_deploy_manifests as MANIFESTS
# Importing server binds the modules (the storage classes included), so it
# happens here, before setUpModule's fakes, never in the middle of the file.
import server
from fixtures_source import source
from fakes.storage_classes import storage_classes
from rebind import keep_bound


class _Module:
    enterContext = staticmethod(unittest.enterModuleContext)


def setUpModule():
    storage_classes(_Module, "longhorn-r2")


SOURCE = source(host="192.0.2.10")


def docker_inspect(config=None, host=None, mounts=None):
    """One container as `docker inspect` prints it."""
    return {"Id": "a" * 64, "Name": "/app", "State": {"Running": False},
            "Config": {"Image": "example/app:1", "Env": [], **(config or {})},
            "HostConfig": {"NetworkMode": "bridge", **(host or {})},
            "Mounts": mounts or []}


class _Inspecting(unittest.TestCase):
    def setUp(self):
        self.script, self.extra = "", []
        self.probe = imports.run_probe

        def probe(tag, script, src, timeout=70):
            self.script = script
            return json.dumps([self.item], indent=2).splitlines() + self.extra

        imports.run_probe = probe
        imports._source = lambda name: dict(SOURCE)
        # Hardware features are read from the cluster otherwise.
        self.features = imports.hardware_features
        imports.hardware_features = lambda: []

    def tearDown(self):
        imports.run_probe = self.probe
        imports.hardware_features = self.features

    def inspect(self, item, extra=()):
        self.item, self.extra = item, list(extra)
        return imports.inspect_source_container("tower", "app")


class CommandAndUserTests(_Inspecting):
    """15-3: what the container ran, and as whom, comes with it."""

    def test_entrypoint_command_working_folder_and_user_are_read(self):
        cfg = self.inspect(docker_inspect(config={
            "Entrypoint": ["cloudflared", "--no-autoupdate"], "Cmd": ["tunnel", "run"],
            "WorkingDir": "/srv", "User": "99:100"}))

        self.assertEqual(["cloudflared", "--no-autoupdate"], cfg["command"])
        self.assertEqual(["tunnel", "run"], cfg["args"])
        self.assertEqual("/srv", cfg["working_dir"])
        self.assertEqual((99, 100), (cfg["run_as_user"], cfg["run_as_group"]))

    def test_a_command_without_an_entrypoint_runs_as_the_whole_command(self):
        """Docker runs Cmd on its own when the entrypoint is empty; Kubernetes
        would put the image's entrypoint in front of args."""
        cfg = self.inspect(docker_inspect(config={"Entrypoint": None, "Cmd": ["python", "app.py"]}))

        self.assertEqual(["python", "app.py"], cfg["command"])
        self.assertEqual([], cfg["args"])

    def test_a_user_id_without_a_group_carries_only_the_user(self):
        cfg = self.inspect(docker_inspect(config={"User": "1000"}))

        self.assertEqual(1000, cfg["run_as_user"])
        self.assertIsNone(cfg["run_as_group"])

    def test_a_user_id_kubernetes_cannot_hold_is_not_carried(self):
        cfg = self.inspect(docker_inspect(config={"User": "4294967294"}))

        self.assertIsNone(cfg["run_as_user"])

    def test_an_emptied_entrypoint_is_no_entrypoint(self):
        """docker run --entrypoint "" stores [""]: Docker then runs Cmd on its own."""
        cfg = self.inspect(docker_inspect(config={"Entrypoint": [""], "Cmd": ["python", "app.py"]}))

        self.assertEqual((["python", "app.py"], []), (cfg["command"], cfg["args"]))

    def test_empty_arguments_after_an_entrypoint_are_kept(self):
        """An empty argument is still an argument: the program gets it as written."""
        for cmd in ([""], ["", ""], ["", "x", ""], []):
            with self.subTest(cmd=cmd):
                cfg = self.inspect(docker_inspect(config={"Entrypoint": ["app"], "Cmd": cmd}))

                self.assertEqual((["app"], cmd), (cfg["command"], cfg["args"]))

    def test_a_user_name_is_reported_but_not_carried(self):
        cfg = self.inspect(docker_inspect(config={"User": "nobody"}))

        self.assertEqual("nobody", cfg["user"])
        self.assertIsNone(cfg["run_as_user"])

    def test_nothing_set_carries_nothing(self):
        cfg = self.inspect(docker_inspect())

        self.assertEqual(([], [], "", None), (cfg["command"], cfg["args"], cfg["working_dir"], cfg["run_as_user"]))


class PortTests(_Inspecting):
    """15-5: only what the source published goes on the LAN."""

    def test_a_port_the_image_declares_but_the_source_never_published_is_not_exposed(self):
        cfg = self.inspect(docker_inspect(
            config={"ExposedPorts": {"80/tcp": {}, "443/tcp": {}}},
            host={"PortBindings": {"80/tcp": [{"HostIp": "", "HostPort": "8080"}]}}))

        self.assertEqual({(80, 8080, True), (443, 443, False)},
                         {(p["container"], p["host"], p["expose"]) for p in cfg["ports"]})

    def test_a_port_published_on_a_random_host_port_is_still_published(self):
        cfg = self.inspect(docker_inspect(host={"PortBindings": {"53/udp": [{"HostPort": ""}]}}))

        self.assertEqual([(53, 53, "UDP", True)],
                         [(p["container"], p["host"], p["protocol"], p["expose"]) for p in cfg["ports"]])

    def test_publish_all_put_every_declared_port_on_the_lan(self):
        """docker run -P publishes every declared port, with no bindings listed."""
        cfg = self.inspect(docker_inspect(config={"ExposedPorts": {"80/tcp": {}, "443/tcp": {}}},
                                          host={"PublishAllPorts": True, "PortBindings": {}}))

        self.assertEqual([True, True], [p["expose"] for p in cfg["ports"]])

    def test_on_the_host_network_every_port_was_on_the_lan(self):
        cfg = self.inspect(docker_inspect(config={"ExposedPorts": {"8123/tcp": {}}},
                                          host={"NetworkMode": "host"}))

        self.assertTrue(cfg["ports"][0]["expose"])


class _Importing(unittest.TestCase):
    def setUp(self):
        self.bodies, self.built = [], []
        keep_bound(self, imports, imports.NAMES)
        imports.bind(lambda path: {"items": []},
                     lambda method, path, body=None, **kw: self.bodies.append(body) or
                     {**(body or {}), "metadata": {**(body or {}).get("metadata", {}), "uid": "created-object"}},
                     lambda *a, **k: {},
                     lambda cfg: self.built.append(cfg) or ({"metadata": {"name": cfg["name"]}}, None), "lab", {})
        imports._source = lambda name: dict(SOURCE)

    def run_import(self, **cfg):
        CONTAINER_IMPORT.import_container({"source": "tower", "name": "app", "image": "app:1",
                                           "volumes": [{"name": "app-appdata", "size_gb": 5}], **cfg})
        return self.built[-1]

    def script(self):
        job = next(body for body in self.bodies if body and body.get("kind") == "Job")
        return job["spec"]["template"]["spec"]["containers"][0]["command"][-1]


class CommandReachesTheAppTests(_Importing):
    def test_the_command_and_user_reach_the_app(self):
        built = self.run_import(mappings=[], command=["cloudflared"], args=["tunnel", "run"],
                                working_dir="/srv", run_as_user=99, run_as_group=100)

        self.assertEqual((["cloudflared"], ["tunnel", "run"], "/srv", 99, 100),
                         (built["command"], built["args"], built["working_dir"],
                          built["run_as_user"], built["run_as_group"]))

    def test_an_import_without_them_sets_none(self):
        built = self.run_import(mappings=[])

        for key in ("command", "args", "working_dir", "run_as_user", "run_as_group"):
            self.assertIn(built.get(key), (None, [], ""), key)

    def test_a_user_id_above_65535_carries_as_kubernetes_allows(self):
        built = self.run_import(mappings=[], run_as_user=100000, run_as_group=100000)

        self.assertEqual((100000, 100000), (built["run_as_user"], built["run_as_group"]))

    def test_a_user_id_kubernetes_cannot_hold_is_refused(self):
        with self.assertRaisesRegex(ValueError, "user"):
            self.run_import(mappings=[], run_as_user=2 ** 31)

    def test_a_user_that_is_not_a_number_is_refused(self):
        with self.assertRaisesRegex(ValueError, "user"):
            self.run_import(mappings=[], run_as_user="root")


class SharedSourceTests(_Importing):
    """15-6: one host folder mounted at two container paths."""

    def test_a_folder_mounted_twice_is_copied_once_and_mounted_at_both_paths(self):
        built = self.run_import(mappings=[
            {"remote_path": "/mnt/user/appdata/arr", "mount_path": "/config"},
            {"remote_path": "/mnt/user/appdata/media", "mount_path": "/media", "bytes": 4096},
            {"remote_path": "/mnt/user/appdata/media", "mount_path": "/data", "bytes": 4096}],
            source_consistency="stopped")

        mounts = {v["path"]: (v["source"], v["sub_path"]) for v in built["volumes"]}
        self.assertEqual(mounts["/media"], mounts["/data"], "both paths see the same folder")
        self.assertNotEqual(mounts["/config"], mounts["/media"])
        script = self.script()
        self.assertEqual(1, script.count(":/mnt/user/appdata/media/"), "the folder is copied once")
        self.assertIn("step 2/2", script)

    def test_rows_of_one_folder_on_different_volumes_are_each_copied(self):
        CONTAINER_IMPORT.import_container({
            "source": "tower", "name": "app", "image": "app:1", "source_consistency": "stopped",
            "volumes": [{"name": "app-a", "size_gb": 5}, {"name": "app-b", "size_gb": 5}],
            "mappings": [{"remote_path": "/mnt/user/appdata/media", "mount_path": "/media", "pvc": "app-a"},
                         {"remote_path": "/mnt/user/appdata/media", "mount_path": "/data", "pvc": "app-b"}]})

        self.assertEqual(2, self.script().count(":/mnt/user/appdata/media/"))


class SingleFileInspectTests(_Inspecting):
    """15-7: the inspect says which mounts are single files."""

    def test_a_bind_mount_of_a_file_is_reported_as_a_file(self):
        cfg = self.inspect(docker_inspect(mounts=[
            {"Type": "bind", "Source": "/mnt/user/appdata/app", "Destination": "/config"},
            {"Type": "bind", "Source": "/mnt/user/appdata/app/config.yml", "Destination": "/app/config.yml"}]),
            extra=["FILE /mnt/user/appdata/app/config.yml"])

        self.assertEqual({"/config": False, "/app/config.yml": True},
                         {m["path"]: m["file"] for m in cfg["mounts"]})
        self.assertIn("[ -f", self.script, "the source is asked, in the same connection")


class SingleFileCopyTests(_Importing):
    """15-7: a single file is copied as a file and mounted as that file."""

    def test_a_file_is_copied_without_a_trailing_slash_and_mounted_as_the_file(self):
        built = self.run_import(source_consistency="stopped", mappings=[
            {"remote_path": "/mnt/user/appdata/app", "mount_path": "/config"},
            {"remote_path": "/mnt/user/appdata/app/config.yml", "mount_path": "/app/config.yml", "file": True}])

        mounts = {v["path"]: v["sub_path"] for v in built["volumes"]}
        self.assertEqual("config.yml/config.yml", mounts["/app/config.yml"])
        script = self.script()
        self.assertIn(":/mnt/user/appdata/app/config.yml /appdata/config.yml/", script)
        self.assertNotIn(":/mnt/user/appdata/app/config.yml/", script)

    def test_a_lone_file_on_its_volume_is_mounted_by_its_name(self):
        built = self.run_import(source_consistency="stopped", mappings=[
            {"remote_path": "/mnt/user/appdata/app/config.yml", "mount_path": "/app/config.yml", "file": True}])

        self.assertEqual("config.yml", built["volumes"][0]["sub_path"])

    def test_the_copy_checks_each_source_is_still_a_file_or_a_folder_first(self):
        self.run_import(source_consistency="stopped", mappings=[
            {"remote_path": "/mnt/user/appdata/app", "mount_path": "/config"},
            {"remote_path": "/mnt/user/appdata/app/config.yml", "mount_path": "/app/config.yml", "file": True}])

        script = self.script()
        self.assertIn("[ -d /mnt/user/appdata/app ]", script)
        self.assertIn("[ -f /mnt/user/appdata/app/config.yml ]", script)
        self.assertLess(script.index("[ -f /mnt/user/appdata/app/config.yml ]"), script.index("rsync -aH"))

    def test_a_file_cannot_be_mounted_empty(self):
        with self.assertRaisesRegex(ValueError, "single file"):
            self.run_import(mappings=[{"remote_path": "/mnt/user/appdata/app/config.yml",
                                       "mount_path": "/app/config.yml", "file": True, "copy": False}])


class FsGroupPolicyTests(unittest.TestCase):
    """15-8: the group is handed over once, not walked at every start."""

    def setUp(self):
        self.features = server.HW.features
        server.HW.features = lambda: []

    def tearDown(self):
        server.HW.features = self.features

    def test_a_pod_given_a_group_changes_ownership_only_when_the_volume_root_differs(self):
        deployment, _ = MANIFESTS.build_deployment({
            "name": "plex", "workload_name": "plex", "container_name": "plex", "image": "plex:1",
            "namespace": "lab", "fs_group": 100,
            "volumes": [{"path": "/config", "source": "plex-appdata", "type": "pvc"}]})

        security = deployment["spec"]["template"]["spec"]["securityContext"]
        self.assertEqual((100, "OnRootMismatch"), (security["fsGroup"], security["fsGroupChangePolicy"]))


class TmpfsSizeTests(_Inspecting):
    """15-14: a tmpfs size Docker accepts is not read as 1 MiB."""

    def sizes(self, **tmpfs):
        cfg = self.inspect(docker_inspect(host={"Tmpfs": tmpfs}))
        return {m["path"]: m["size_mb"] for m in cfg["mounts"] if m["type"] == "tmpfs"}

    def test_terabytes_and_decimals_are_read(self):
        self.assertEqual({"/a": 1024 * 1024, "/b": 1536},
                         self.sizes(**{"/a": "rw,size=1t", "/b": "size=1.5g"}))

    def test_a_percentage_is_unknown_so_the_default_applies(self):
        self.assertEqual({"/tmp/cache": 0}, self.sizes(**{"/tmp/cache": "rw,size=50%"}))


class PermissionMessageTests(unittest.TestCase):
    """15-15: a file the copy cannot read is not a refused sign-in."""

    def test_a_file_rsync_cannot_read_is_named_as_that(self):
        progress = CONTAINER_IMPORT.import_progress("\n".join([
            "==> step 1/1 appdata :: 192.0.2.10:/mnt/user/appdata/app -> /config",
            'rsync: [sender] send_files failed to open "/mnt/user/appdata/app/db.key": Permission denied (13)',
            "rsync error: some files/attrs were not transferred (see previous errors) (code 23) at main.c(1338)"]))

        self.assertEqual("some files on the source could not be read", progress["error"])
        self.assertIn("db.key", progress["error_detail"])

    def test_a_refused_sign_in_is_still_named_as_that(self):
        progress = CONTAINER_IMPORT.import_progress(
            "==> step 1/1 appdata :: a -> /config\nroot@192.0.2.10: Permission denied (publickey,password).")

        self.assertEqual("the source refused the credentials", progress["error"])


if __name__ == "__main__":
    unittest.main()
