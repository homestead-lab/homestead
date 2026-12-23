"""An object in Resources, as a role that may not edit apps reads it.

Such a role reads an app's Edit form and logs with plain passwords and tokens
hidden (homestead_log_view). Resources shows it the same object's YAML, its
events and its row in the list by the same rule (homestead_resource_view). An
operator and an admin read them as before. A copy that holds a hidden value
is not saved, whoever sends it."""
import base64
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_agent_tools as TOOLS
import homestead_fleet as FLEET
import homestead_fleet_routes as FLEET_ROUTES
import homestead_flow as FLOW
import homestead_imports as IMPORTS
import homestead_nodes as NODES
import homestead_overview_server as OVERVIEW
import homestead_resources as RES
import homestead_routes as ROUTER
import homestead_storage as STORAGE
import homestead_vm_create as VM_CREATE
import homestead_vm_edit as VM_EDIT
import homestead_vm_list as VM_LIST
import homestead_vm_review as VM_REVIEW
import homestead_vms as VMS
import homestead_workloads as WORKLOADS
import server  # noqa: F401  (binds the agent tools and the route table)
import test_viewer_helm_values as BASE

PW = ["pw-" + word for word in ("env-1", "arg two", "file-3", "probe-4", "event-5", "class-6", "volume-7", "note-8",
                                "status-9", "init-10", "user-11", "binary-12", "column-13", "cron-14")]
PEM = "MIIE" + "vQIBADANBg"
KEY = "-----BEGIN " + "PRIVATE KEY-----"
B64 = lambda text: base64.b64encode(text.encode()).decode()
WIKI = "/apis/apps/v1/namespaces/lab/deployments/wiki"
FILES = "/api/v1/namespaces/lab/configmaps/files"
LITERAL = "/api/v1/namespaces/lab/configmaps/literal"
CLASS = "/apis/storage.k8s.io/v1/storageclasses/smb"
VOLUME = "/api/v1/persistentvolumes/pv-1"
POD = "/api/v1/namespaces/lab/pods/wiki-1"
CRON = "/apis/batch/v1/namespaces/lab/cronjobs/nightly"
WIDGET = "/apis/widgets.example.com/v1/namespaces/lab/widgets/w2"
CONTAINER = {
    "name": "wiki", "image": "example/wiki:1.0@sha256:" + "ab" * 32,
    "command": ["curl", "--port", "80", "--db-password"], "args": [PW[1], "-u", f"bob:{PW[10]}", "--verbose"],
    "env": [{"name": "DB_PASSWORD", "value": PW[0]}, {"name": "TZ", "value": "Europe/London"},
            {"name": "EXTRA", "value": f"--port 80 --token {PW[0]}"},
            {"name": "REF", "valueFrom": {"secretKeyRef": {"name": "wiki-env", "key": "password"}}}],
    "livenessProbe": {"httpGet": {"path": "/health", "port": 80, "httpHeaders": [
        {"name": "Authorization", "value": PW[3]}, {"name": "Accept", "value": "text/html"}]}},
    "lifecycle": {"preStop": {"exec": {"command": ["sh", "-c", f"export API_TOKEN={PW[3]}; bye"]}}}}
OBJECTS = {
    WIKI: {"apiVersion": "apps/v1", "kind": "Deployment",
           "metadata": {"name": "wiki", "namespace": "lab", "resourceVersion": "5", "labels": {"app": "wiki"},
                        "annotations": {"homestead.io/note": f"admin password={PW[7]}", "homestead.io/group": "web"}},
           "spec": {"replicas": 1, "template": {
               "metadata": {"annotations": {"homestead.io/note": f"password={PW[7]}"}},
               "spec": {"containers": [CONTAINER], "initContainers": [{
                   "name": "seed", "image": "example/seed:1", "command": ["seed", f"--password={PW[9]}"]}]}}},
           "status": {"replicas": 1, "conditions": [{"type": "Available", "message": f"login failed, password={PW[8]}"}]}},
    FILES: {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "files", "namespace": "lab", "resourceVersion": "5"},
            "data": {"app.ini": f"port=80\ndb_password={PW[2]}\nlang=en\n", "password": PW[2], "port": "80",
                     "tls.pem": f"{KEY}\n{PEM}\n{KEY.replace('BEGIN', 'END')}\n", "settings.json": json.dumps({"a": 1, "token": PW[2]})},
            "binaryData": {"old.ini": B64(f"password={PW[11]}\n"), "logo.png": base64.b64encode(b"\x89PNG\r\n\xff").decode(),
                           "readme": B64("hello\n")}},
    LITERAL: {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "literal", "namespace": "lab", "resourceVersion": "5"},
              "data": {"theme.css": "a::after { content: '•••'; }\n", "port": "80"}},
    CLASS: {"apiVersion": "storage.k8s.io/v1", "kind": "StorageClass", "metadata": {"name": "smb", "resourceVersion": "5"},
            "provisioner": "smb.csi.example.com", "mountOptions": ["vers=3.0", f"username=bob,password={PW[5]}"],
            "parameters": {"share": "media", "password": PW[5], "csi.storage.k8s.io/provisioner-secret-name": "smb-login"}},
    VOLUME: {"apiVersion": "v1", "kind": "PersistentVolume", "metadata": {"name": "pv-1", "resourceVersion": "5"},
             "spec": {"csi": {"driver": "smb.csi.example.com", "volumeHandle": "h-1",
                              "volumeAttributes": {"share": "media", "password": PW[6]}}}},
    POD: {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "wiki-1", "namespace": "lab", "resourceVersion": "5"},
          "spec": {"containers": [CONTAINER]}, "status": {"phase": "Running", "containerStatuses": [
              {"name": "wiki", "lastState": {"terminated": {"message": f"fatal: password={PW[8]}", "exitCode": 1}}}]}},
    CRON: {"apiVersion": "batch/v1", "kind": "CronJob", "metadata": {"name": "nightly", "namespace": "lab", "resourceVersion": "5"},
           "spec": {"schedule": "0 3 * * *", "jobTemplate": {"spec": {"template": {"spec": {"containers": [
               {"name": "dump", "image": "example/dump:1", "command": ["sh", "-c", f"dump --password {PW[13]} > /out"]}]}}}}}},
    WIDGET: {"apiVersion": "widgets.example.com/v1", "kind": "Widget",
             "metadata": {"name": "w2", "namespace": "lab", "resourceVersion": "5"}, "spec": {"adminLogin": PW[12]},
             "status": {"conditions": [{"type": "Ready", "message": f"refused, password={PW[8]}"}]}},
}


class Base(BASE.Base):
    def setUp(self):
        patcher = mock.patch.dict(BASE.OBJECTS, OBJECTS)
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()

    def ask(self, path, role, what="/api/resources/object"):
        parts = path.strip("/").split("/")
        group, version = ("", parts[1]) if parts[0] == "api" else (parts[1], parts[2])
        namespaced = "namespaces" in parts
        self.target = (group, version, parts[-2], parts[-3] if namespaced else "", parts[-1])
        query = dict(zip(("group", "version", "resource", "ns", "name"), ([value] for value in self.target)))
        return OVERVIEW.ROUTES[("GET", what)][1](ROUTER.Request("GET", what, query, {}, "someone", role))

    def assertHidden(self, answer):
        said = json.dumps(answer, ensure_ascii=False)
        for secret in [*PW, PEM, *(B64(f"password={word}\n") for word in PW)]:
            self.assertNotIn(secret, said)


class WhatAViewerReads(Base):
    def test_no_plain_password_is_in_any_object(self):
        for path in OBJECTS:
            for role in ("viewer", None):
                with self.subTest(path=path, role=role):
                    answer = self.ask(path, role)
                    self.assertHidden(answer)
                    self.assertEqual(path != LITERAL, answer["values_hidden"])

    def test_an_app_keeps_everything_else(self):
        obj = self.ask(WIKI, "viewer")["object"]
        pod = obj["spec"]["template"]["spec"]
        container = pod["containers"][0]
        self.assertEqual(["curl", "--port", "80", "--db-password"], container["command"])
        self.assertEqual(["•••", "-u", "•••", "--verbose"], container["args"])
        self.assertEqual([{"name": "DB_PASSWORD", "value": "••••••"}, {"name": "TZ", "value": "Europe/London"},
                          {"name": "EXTRA", "value": "--port 80 --token •••"}, CONTAINER["env"][3]], container["env"])
        self.assertEqual([{"name": "Authorization", "value": "••••••"}, {"name": "Accept", "value": "text/html"}],
                         container["livenessProbe"]["httpGet"]["httpHeaders"])
        self.assertEqual("export API_TOKEN=•••; bye", container["lifecycle"]["preStop"]["exec"]["command"][2])
        self.assertEqual(["seed", "--password=•••"], pod["initContainers"][0]["command"])
        self.assertEqual(CONTAINER["image"], container["image"])
        self.assertEqual({"homestead.io/note": "admin password=•••", "homestead.io/group": "web"}, obj["metadata"]["annotations"])
        self.assertEqual("login failed, password=•••", obj["status"]["conditions"][0]["message"])
        self.assertEqual({"app": "wiki"}, obj["metadata"]["labels"])

    def test_a_configmap_keeps_everything_else(self):
        obj = self.ask(FILES, "viewer")["object"]
        self.assertEqual("port=80\ndb_password=•••\nlang=en\n", obj["data"]["app.ini"])
        self.assertEqual(("••••••", "80"), (obj["data"]["password"], obj["data"]["port"]))
        self.assertEqual({"old.ini": "••• (hidden)", "logo.png": OBJECTS[FILES]["binaryData"]["logo.png"], "readme": B64("hello\n")},
                         obj["binaryData"])
        self.assertEqual(OBJECTS[LITERAL]["data"], self.ask(LITERAL, "viewer")["object"]["data"])

    def test_storage_keeps_everything_else(self):
        obj = self.ask(CLASS, "viewer")["object"]
        self.assertEqual({"share": "media", "password": "••••••", "csi.storage.k8s.io/provisioner-secret-name": "smb-login"},
                         obj["parameters"])
        self.assertEqual(["vers=3.0", "username=bob,password=•••"], obj["mountOptions"])
        self.assertEqual({"share": "media", "password": "••••••"},
                         self.ask(VOLUME, "viewer")["object"]["spec"]["csi"]["volumeAttributes"])

    def test_what_was_hidden_is_named(self):
        hidden = self.ask(WIKI, "viewer")["hidden"]
        for path in ("spec.template.spec.containers[0].env[0].value", "spec.template.spec.containers[0].args[0]",
                     "metadata.annotations.homestead.io/note", "status.conditions[0].message"):
            self.assertIn(path, hidden)

    def test_the_form_and_resources_show_the_same_variable(self):
        import homestead_log_view as LOG_VIEW
        for row in self.ask(WIKI, "viewer")["object"]["spec"]["template"]["spec"]["containers"][0]["env"][:3]:
            stored = next(held["value"] for held in CONTAINER["env"] if held["name"] == row["name"])
            self.assertEqual(LOG_VIEW.variable(row["name"], stored), row["value"])

    def test_an_agents_viewer_key_reads_the_same(self):
        self.ask(WIKI, "viewer")
        query = dict(zip(("group", "version", "resource", "ns", "name"), self.target))
        self.assertHidden(TOOLS.call("GET", "/api/resources/object", query, user="api-key:agent", role="viewer"))

    def test_the_list_hides_them_too(self):
        table = {"columnDefinitions": [{"name": "Name"}, {"name": "Password"}, {"name": "Message"}, {"name": "Count", "type": "integer"}],
                 "rows": [{"cells": ["w2", PW[12], f"password={PW[8]}", 3], "object": {"metadata": {"name": "w2"}}}]}
        RES.table_get = lambda path: copy.deepcopy(table)
        self.assertEqual(["w2", "••••••", "password=•••", 3], self.ask(WIDGET, "viewer", "/api/resources/list")["rows"][0]["cells"])
        for role in ("operator", "admin"):
            self.assertEqual(table["rows"][0]["cells"], self.ask(WIDGET, role, "/api/resources/list")["rows"][0]["cells"])


class WhatOthersRead(Base):
    def test_an_operator_and_an_admin_read_them_as_before(self):
        for path in OBJECTS:
            stored = self.c.kube.object(path)
            with self.subTest(path=path):
                self.assertEqual(stored, self.ask(path, "admin")["object"])
                self.assertEqual(stored, self.ask(path, "admin", "/api/resources/reveal")["object"])
                if path != WIDGET:
                    self.assertEqual(stored, self.ask(path, "operator")["object"])
        self.assertIn(PW[8], json.dumps(self.ask(WIDGET, "operator")["object"]["status"]))


class Events(Base):
    MESSAGE = f"Back-off: password={PW[4]} " + "x" * 330 + " ghp_" + "a1B2" * 9 + " end"

    def events(self, role):
        items = [{"type": "Warning", "reason": "Failed", "message": self.MESSAGE, "lastTimestamp": "2026-12-22T10:00:00Z"},
                 {"type": "Normal", "reason": "Pulled", "lastTimestamp": "2026-12-22T09:00:00Z"}]
        with mock.patch.object(RES, "kget", lambda path: {"items": copy.deepcopy(items)}):
            return RES.ROUTES[("GET", "/api/resources/events")][1](
                ROUTER.Request("GET", "/api/resources/events", {"ns": ["lab"], "name": ["wiki"]}, {}, "someone", role))

    def test_a_viewer_reads_messages_with_passwords_hidden_and_a_cut_shows_no_part(self):
        said = self.events("viewer")[0]["message"]
        self.assertTrue(said.startswith("Back-off: password=••• xxx"), said)
        self.assertNotIn("ghp_", said)

    def test_an_operator_and_an_admin_read_them_as_before(self):
        for role in ("operator", "admin"):
            self.assertEqual(self.MESSAGE[:400], self.events(role)[0]["message"])
            self.assertEqual("", self.events(role)[1]["message"])

    def test_a_vms_page_shows_its_events_by_the_same_rule(self):
        answer = {"name": "vm1", "events": [{"message": f"password={PW[4]}"}], "conditions": [{"message": f"password={PW[4]}"}]}
        for role, hidden in (("viewer", True), ("operator", False), ("admin", False)):
            with mock.patch.object(VMS, "detail", lambda *a, **k: copy.deepcopy(answer)):
                said = json.dumps(VMS.ROUTES[("GET", "/api/vm")][1](ROUTER.Request("GET", "/api/vm", {}, {}, "someone", role)))
            self.assertEqual(hidden, PW[4] not in said, role)


class ATokenWhereAMessageIsCut(unittest.TestCase):
    """A VM's page cuts long messages; a token that stands there is left out whole."""

    TOKENS = ("ghp_" + "a1B2" * 9, "npm_" + "c3D4" * 9, "Bearer " + "e5F6" * 8)

    def messages(self, length):
        """Each token at every place across a cut at length, and the part of it that says too much."""
        for token in self.TOKENS:
            for before in range(length - len(token) - 1, length):
                yield ("word " * 100)[:before - 1] + " " + token + " the end", token.split(" ")[-1][:5]

    def said(self, role, answer):
        return json.dumps(VMS.for_role(role, answer), ensure_ascii=False)

    def check(self, length, show):
        for message, part in self.messages(length):
            with self.subTest(message=message[-60:]):
                answer = show(message)
                self.assertNotIn(part, self.said("viewer", answer))
                self.assertIn("word word", self.said("viewer", answer))
                self.assertIn("word word", self.said("operator", answer))

    def detail(self, condition="", event=""):
        vm = {"metadata": {"name": "vm1", "namespace": "lab"}, "spec": {"template": {"spec": {}}},
              "status": {"conditions": [{"type": "Failure", "status": "True", "message": condition}]}}
        read = lambda path: {"items": [{"type": "Warning", "message": event}]} if "/events" in path else {}
        with mock.patch.object(VMS, "_get", return_value=vm), mock.patch.object(VMS, "kget", return_value={}), \
                mock.patch.object(RES, "kget", read), mock.patch.object(VMS, "events_for", RES.events_for), \
                mock.patch.object(VM_LIST, "_row", side_effect=lambda *a, **k: {"disks": []}), \
                mock.patch.object(VM_LIST, "_claims", return_value={}), mock.patch.object(VM_LIST, "_datavolumes", return_value={}), \
                mock.patch.object(VM_LIST, "_filling", return_value=[]), mock.patch.object(VM_EDIT, "_read_cloud_init", return_value={}):
            return VMS.detail("lab", "vm1", include_sensitive=False)

    def test_an_event(self):
        self.check(400, lambda message: self.detail(event=message)["events"])

    def test_a_condition(self):
        self.check(300, lambda message: self.detail(condition=message)["conditions"])

    def test_what_is_wrong_with_the_vm(self):
        self.check(300, lambda message: VMS._problem({"status": {"conditions": [
            {"type": "Failure", "status": "True", "message": message}]}}, {}))

    def test_why_a_disk_is_not_filling(self):
        def why(message):
            with mock.patch.object(VMS, "kget", return_value={}), mock.patch.object(VMS, "events_for", lambda *a: []):
                return VM_LIST._why_not_filling("lab", {"metadata": {"name": "disk"}, "status": {"conditions": [
                    {"type": "Running", "status": "False", "message": message}]}})
        self.check(240, why)

    def test_why_an_image_is_not_downloading(self):
        def image(message):
            item = {"metadata": {"name": "i1", "namespace": "lab"}, "spec": {}, "status": {"conditions": [
                {"type": "Imported", "status": "False", "reason": "ImportFailed", "message": message}]}}
            with mock.patch.object(VM_CREATE.I, "kget", lambda path: {"items": [item]}):
                return [VM_CREATE.list_vm_images()[0]["message"]]
        self.check(240, image)

    def test_the_lists_of_disks_and_images_follow_the_rule(self):
        rows = [{"name": "d1", "message": f"import failed, password={PW[4]}"}]
        for path, reader in (("/api/vm-disks", "list_vm_disks"), ("/api/images/vm", "vm_image_cache")):
            for role, hidden in (("viewer", True), ("operator", False), ("admin", False)):
                ROUTER.forget("vmimages")
                with self.subTest(path=path, role=role), mock.patch.object(VM_CREATE, reader, lambda: copy.deepcopy(rows)):
                    said = json.dumps(IMPORTS.ROUTES[("GET", path)][1](ROUTER.Request("GET", path, {}, {}, "someone", role)))
                    self.assertEqual(hidden, PW[4] not in said)
        ROUTER.forget("vmimages")

    def test_a_message_without_one_is_cut_where_it_was(self):
        for message in ("word " * 100, "x" * 500, '{"a": "' + "y " * 300, "password=" + "z" * 500):
            self.assertEqual(message[:400], self.detail(event=message)["events"][0]["message"])


    def test_colour_codes_do_not_shorten_what_is_left(self):
        said = "\x1b[31mimport failed\x1b[0m, password=" + PW[4] + " " + "word " * 100
        for role in ("viewer", "operator"):
            shown = json.loads(self.said(role, self.detail(event=said)["events"]))[0]["message"]
            self.assertTrue(shown.startswith("import failed, password="), shown)
            self.assertGreater(len(shown), 390)
        self.assertEqual("\x1b[31mfailed\x1b[0m", self.detail(event="\x1b[31mfailed\x1b[0m")["events"][0]["message"])

    def test_a_message_that_is_one_json_object(self):
        """An operator reads the start of it as it was sent; a viewer reads that with the values hidden."""
        address = "https://bob:" + PW[10] + "@images.example.com/a.img"
        for given in ({"url": address, "reason": "word " * 100}, {"url": address, "env": {"DB_PASSWORD": PW[0]}, "reason": "word " * 100},
                      {"reason": "word " * 100, "url": address}):
            for space in ((", ", ": "), (",", ":")):
                message = json.dumps(given, separators=space)
                with self.subTest(message=message[:90]):
                    answer = self.detail(event=message)["events"]
                    self.assertEqual(message[:400], answer[0]["message"])
                    said = self.said("viewer", answer)
                    self.assertIn("word word", said)
                    for secret in (PW[0], PW[10]):
                        self.assertNotIn(secret, said)

    def test_a_json_object_cut_inside_a_value(self):
        for token in self.TOKENS:
            for name in ("message", "password"):
                for before in range(330, 400):
                    message = json.dumps({"reason": "x" * before, name: token, "url": "https://bob:" + PW[10] + "@h.example.com/"},
                                         separators=(",", ":"))
                    with self.subTest(name=name, before=before, token=token[:6]):
                        answer = self.detail(event=message)["events"]
                        self.assertNotIn(token.split(" ")[-1][:5], self.said("viewer", answer))
                        shown = answer[0]["message"].removesuffix("…")
                        self.assertTrue(message.startswith(shown), shown[-60:])
                        self.assertGreater(len(shown), 320)


    def test_a_cut_json_object_shows_a_viewer_no_more_than_the_whole_of_it(self):
        address = "https://bob:" + PW[10] + "@images.example.com/a.img"
        for given in ({"args": f"curl -u bob:{PW[3]} h", "url": address}, {"env": [{"value": PW[0], "name": "DB_PASSWORD"}], "url": address}):
            for reason in ({}, {"reason": "caf\u00e9 " * 90}):
                message = json.dumps({**given, **reason, "end": "word " * 100}, separators=(",", ":"))
                for start in ("", "2026-12-22T10:00:00Z "):
                    answer = self.detail(event=start + message)["events"]
                    said = self.said("viewer", answer)
                    for secret in (PW[0], PW[3], PW[10]):
                        self.assertNotIn(secret, said)
                    self.assertTrue((start + message).startswith(answer[0]["message"].removesuffix("…")))


class TheSameRowsOnTwoRoutes(unittest.TestCase):
    """Rows that two routes send read the same on both, for every role."""

    ROW = {"ns": "lab", "name": "one", "id": "one", "message": f"import failed, password={PW[4]}",
           "problem": f"cannot read https://bob:{PW[10]}@images.example.com/a.img",
           "filling": [{"disk": "d1", "why": [f"--db-password {PW[1].split()[0]}"]}],
           "answer_check": f"/health?token={PW[3]}"}
    # What each list that is gathered from every cluster is read with, and the key it is kept under.
    READERS = {"workloads": (WORKLOADS, "get_workloads", "wl"), "vms": (VM_LIST, "list_vms", "vms"),
               "nodes": (NODES, "get_nodes", "nodes"), "volumes": (STORAGE, "get_volumes", "vol"), "flow": (FLOW, "view", "")}
    SECRETS = (PW[4], PW[10], PW[1].split()[0], PW[3])

    def setUp(self):
        home = {"id": "home", "name": "Home", "handle": "home", "self": True, "reachable": True}
        self.enterContext(mock.patch.object(FLEET, "summary", return_value={"self": "home", "members": [home]}))
        self.fresh()
        self.addCleanup(self.fresh)

    def fresh(self):
        for key in ("wl", "vms", "nodes", "vol", "vmimages"):
            ROUTER.forget(key)

    def ask(self, path, role):
        self.fresh()
        answer = ROUTER.find("GET", path).handler(ROUTER.Request("GET", path, {}, {}, "someone", role))
        return answer.body if isinstance(answer, ROUTER.Reply) else answer

    def test_a_list_of_every_cluster_shows_this_ones_rows_as_its_own_list_does(self):
        self.assertEqual(set(FLEET_ROUTES.FLEET_LISTS), set(self.READERS))
        for what, (module, reader, _) in self.READERS.items():
            rows = {"workloads": [self.ROW]} if what == "flow" else [self.ROW]
            kept = copy.deepcopy(rows)
            for role in (None, "viewer", "operator", "admin"):
                with self.subTest(what=what, role=role), mock.patch.object(module, reader, lambda *a, **k: rows):
                    own, gathered = self.ask(f"/api/{what}", role), self.ask(f"/api/fleet/all/{what}", role)
                    gathered = gathered["clusters"] if what == "flow" else gathered
                    self.assertEqual([own] if what == "flow" else own,
                                     [{key: value for key, value in row.items() if key != "site"} for row in gathered])
                    self.assertEqual(kept, rows)

    def test_what_a_viewer_reads_of_the_vms_and_apps_of_every_cluster(self):
        for what, field in (("vms", None), ("workloads", "answer_check")):
            module, reader, _ = self.READERS[what]
            with mock.patch.object(module, reader, lambda *a, **k: [self.ROW]):
                for role, hidden in (("viewer", True), ("operator", False), ("admin", False)):
                    row = self.ask(f"/api/fleet/all/{what}", role)[0]
                    said = json.dumps(row[field] if field else row)
                    for secret in (PW[3],) if field else (PW[4], PW[1].split()[0], PW[3]):
                        self.assertEqual(hidden, secret not in said, (what, role))

    def test_the_new_vm_form_shows_images_as_their_own_list_does(self):
        rows = [{"namespace": "lab", "name": "i1", **self.ROW}]
        with mock.patch.object(VM_CREATE, "list_vm_images", lambda *a, **k: copy.deepcopy(rows)), \
                mock.patch.object(VM_CREATE, "vm_image_cache", lambda: {"images": VM_CREATE.list_vm_images()}), \
                mock.patch.object(VM_REVIEW, "create_options", lambda: {"images": VM_CREATE.list_vm_images()}):
            for role in (None, "viewer", "operator", "admin"):
                form = self.ask("/api/vm/create-options", role)["images"]
                self.assertEqual(self.ask("/api/images/vm", role)["images"], form, role)
                self.assertEqual(role in ("operator", "admin"), PW[4] in json.dumps(form), role)


class SavingACopy(Base):
    def save(self, yaml):
        return RES.ROUTES[("POST", "/api/resources/save")][1](ROUTER.Request(
            "POST", "/api/resources/save", {}, {**dict(zip(("group", "version", "resource", "ns", "name"), self.target)), "yaml": yaml},
            "someone", "admin"))

    def create(self, yaml):
        return RES.ROUTES[("POST", "/api/resources/create")][1](
            ROUTER.Request("POST", "/api/resources/create", {}, {"yaml": yaml, "ns": "lab"}, "someone", "admin"))

    def test_a_viewers_copy_is_refused_for_every_object(self):
        for path in OBJECTS:
            if path == LITERAL:
                continue
            yaml = self.ask(path, "viewer")["yaml"]
            with self.subTest(path=path):
                with self.assertRaisesRegex(ValueError, "hidden"):
                    self.save(yaml)
                with self.assertRaisesRegex(ValueError, "hidden"):
                    self.create(yaml)
        self.assertEqual([], self.c.sent)

    def test_each_hidden_text_alone_is_refused_and_named(self):
        for path in (WIKI, FILES, CLASS, VOLUME, POD, CRON):
            shown = self.ask(path, "viewer")
            self.assertTrue(shown["hidden"], path)
            if path == WIKI:
                self.assertIn("spec.template.spec.containers[0].env[0].value", shown["hidden"])
            for place in shown["hidden"]:
                obj = copy.deepcopy(OBJECTS[path])
                node, held = obj, shown["object"]
                *steps, last = self.steps(place, obj)
                for step in steps:
                    node, held = node[step], held[step]
                node[last] = held[last]
                with self.subTest(path=path, place=place), self.assertRaisesRegex(ValueError, "hidden"):
                    self.save(RES.YAML.dump(obj))
        self.assertEqual([], self.c.sent)

    def steps(self, place, node):
        """The keys of a path as the answer writes it (a key can hold a dot)."""
        out = []
        while place:
            if isinstance(node, list):
                key, _, place = place[1:].partition("]")
                key = int(key)
            else:
                key = max((k for k in node if place == k or place.startswith((f"{k}.", f"{k}["))), key=len)
                place = place[len(key):]
            place = place.removeprefix(".")
            out.append(key)
            node = node[key]
        return out

    def test_the_refusal_says_where_and_what_to_do(self):
        obj = copy.deepcopy(OBJECTS[WIKI])
        obj["spec"]["template"]["spec"]["containers"][0]["env"][2]["value"] = "--port 80 --token •••"
        self.ask(WIKI, "admin")
        with self.assertRaises(ValueError) as refused:
            self.save(RES.YAML.dump(obj))
        self.assertEqual("spec.template.spec.containers[0].env[2].value holds •••, which stands for a hidden value and can't be "
                         "saved. Type the real value, or open the object as an admin and edit that copy.", str(refused.exception))

    def test_an_admins_copy_saves_as_it_is_or_edited(self):
        for path in OBJECTS:
            answer = self.ask(path, "admin")
            with self.subTest(path=path):
                self.save(answer["yaml"])
                self.assertEqual(self.c.kube.object(path), self.c.sent[-1][2])
        self.ask(WIKI, "admin")
        obj = copy.deepcopy(OBJECTS[WIKI])
        obj["spec"]["template"]["spec"]["containers"][0]["env"][0]["value"] = "pw-" + "new-1"
        self.save(RES.YAML.dump(obj))
        self.assertEqual(obj, self.c.sent[-1][2])

    def test_a_text_that_holds_the_dots_already_can_be_edited_around(self):
        yaml = self.ask(LITERAL, "admin")["yaml"]
        self.save(yaml.replace('"80"', '"81"').replace("'80'", '"81"'))
        self.assertEqual({**OBJECTS[LITERAL]["data"], "port": "81"}, self.c.sent[-1][2]["data"])
        with self.assertRaisesRegex(ValueError, "data.theme.css holds •••"):
            self.save(yaml.replace("content:", "contents:"))

    def test_a_page_with_a_longer_row_of_dots_is_saved_and_edited(self):
        page = '<input type="password" placeholder="••••••••">\n<p>Hello</p>\n'
        obj = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "literal", "namespace": "lab"}, "data": {"login.html": page}}
        self.create(RES.YAML.dump(obj))
        self.assertEqual(page, self.c.sent[-1][2]["data"]["login.html"])
        self.c.change(LITERAL, lambda held: held.update(data={"login.html": page}))
        held = self.ask(LITERAL, "admin")["object"]
        self.assertEqual(page, self.ask(LITERAL, "viewer")["object"]["data"]["login.html"])
        held["data"]["login.html"] = page.replace("Hello", "Welcome")
        self.save(RES.YAML.dump(held))
        self.assertEqual(held["data"], self.c.sent[-1][2]["data"])

    def test_a_hidden_value_beside_dots_of_the_text_s_own_is_refused_too(self):
        for own in ("•", "••", "••••••••"):
            def dots(obj):
                obj["data"] = {"f": "x ghp_" + "a1B2" * 9 + own + " end"}
            self.c.change(LITERAL, dots)
            shown = self.ask(LITERAL, "viewer")
            self.assertNotIn("a1B2", shown["yaml"])
            with self.subTest(own=own), self.assertRaisesRegex(ValueError, "data.f holds •••"):
                self.save(shown["yaml"])

    def test_arguments_that_hold_the_dots_already_can_be_moved(self):
        def dots(obj):
            obj["spec"]["template"]["spec"]["containers"][0]["args"] = ["--banner=•••", "--verbose"]
        self.c.change(WIKI, dots)
        obj = self.ask(WIKI, "admin")["object"]
        args = obj["spec"]["template"]["spec"]["containers"][0]["args"]
        args.insert(0, "--port=80")
        self.save(RES.YAML.dump(obj))
        self.assertEqual(["--port=80", "--banner=•••", "--verbose"],
                         self.c.sent[-1][2]["spec"]["template"]["spec"]["containers"][0]["args"])
        args.append("--banner=•••")
        with self.assertRaisesRegex(ValueError, "holds •••"):
            self.save(RES.YAML.dump(obj))

    def test_a_hidden_value_pasted_into_a_field_hidden_whole_is_refused_and_a_real_one_with_dots_is_saved(self):
        widget, chart = copy.deepcopy(OBJECTS[WIDGET]), "/apis/helm.cattle.io/v1/namespaces/kube-system/helmchartconfigs/traefik"
        self.ask(WIDGET, "admin")
        for spec in ({"start": "serve --password=•••"}, {"env": [{"name": "X", "value": "••••••"}]}, {"password": "••••••"}):
            with self.subTest(spec=spec), self.assertRaisesRegex(ValueError, "holds •••"):
                self.save(RES.YAML.dump({**widget, "spec": spec}))
        self.save(RES.YAML.dump({**widget, "spec": {"banner": "Loading •••"}}))
        values = self.ask(chart, "admin")["object"]
        for said, saved in (("banner: Loading •••\n", True), ("auth:\n  adminPassword: •••\n", False)):
            values["spec"]["valuesContent"] = said
            if saved:
                self.save(RES.YAML.dump(values))
                self.assertEqual(said, self.c.sent[-1][2]["spec"]["valuesContent"])
            else:
                with self.assertRaisesRegex(ValueError, "spec.valuesContent holds •••"):
                    self.save(RES.YAML.dump(values))

    def test_an_ordinary_save_reads_nothing_more(self):
        obj = self.ask(WIKI, "admin")["object"]
        asked, get = [], self.c.get
        with mock.patch.object(RES, "kget", lambda path: asked.append(path) or get(path)):
            self.save(RES.YAML.dump(obj))
        self.assertEqual([], asked)


if __name__ == "__main__":
    unittest.main()
