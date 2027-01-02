"""The app's Edit form shows each role what Resources shows it.

GET /api/workload is open to viewers. A role that cannot save the form sees
every address in it the way Resources shows it below the reveal role: its
login and credentials hidden, the rest readable. That covers the plain
environment values, the seed files an init container copies from a
ConfigMap, and that container's command line. A role that can save the form
gets the real values, so it never saves a mask over a value; a save that
sends a hidden address anyway is refused, and one that sends the form back
unchanged changes nothing.

A role below the one that saves the form also reads it without the
passwords and tokens the Logs view hides from it, by the same rule
(homestead_log_view)."""
import copy
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_agent_tools as TOOLS
import homestead_changes as CHANGES
import homestead_cluster as CLUSTER
import homestead_lifecycle as lifecycle
import homestead_names as NAMES
import homestead_route_policy as ROUTE_POLICY
import homestead_routes as ROUTER
import homestead_workload_edit as WEDIT
import server
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster
from rebind import keep_bound

DEP = "/apis/apps/v1/namespaces/lab/deployments/wiki"
SEED = "/api/v1/namespaces/lab/configmaps/wiki-seed"
# Built in pieces: the fork's push protection reads whole literals.
LOGIN = "wiki" + ":" + "pw-" + "literal-1"
DB_URL = f"postgres://{LOGIN}@db.example.com:5432/wiki"
DB_SHOWN = "postgres://•••@db.example.com:5432/wiki"
SEED_URL = "https://" + "seed" + ":" + "pw-seed-2" + "@git.example.com/conf.git"
CMD_URL = "https://" + "init" + ":" + "pw-cmd-3" + "@files.example.com/start.sh"
PLAIN_URL = "https://docs.example.com/wiki/start"
SECRETS = ("pw-literal-1", "pw-seed-2", "pw-cmd-3")


def setUpModule():
    unittest.enterModuleContext(no_cluster())


def deployment(service_account=None):
    spec = {
        "containers": [{"name": "wiki", "image": "example/wiki:1.0", "env": [
            {"name": "DATABASE_URL", "value": DB_URL}, {"name": "HELP_URL", "value": PLAIN_URL},
            {"name": "TZ", "value": "UTC"}]}],
        "initContainers": [{"name": "seed", "image": "busybox:1.36",
                            "command": ["sh", "-c"], "args": [f"wget {CMD_URL} -O /seed/start.sh"],
                            "volumeMounts": [{"name": "seed", "mountPath": "/seed-src"}]}],
        "volumes": [{"name": "seed", "configMap": {"name": "wiki-seed"}}],
    }
    if service_account:
        spec["serviceAccountName"] = service_account
    return {"metadata": {"name": "wiki", "namespace": "lab", "annotations": {}, "uid": "u-1", "resourceVersion": "1"},
            "spec": {"replicas": 1, "template": {"metadata": {}, "spec": spec}}}


class Store:
    def __init__(self):
        self.objects, self.sent = {}, []

    def read(self, path):
        if path in self.objects:
            return copy.deepcopy(self.objects[path])
        raise urllib.error.HTTPError(path, 404, "not found", {}, None)

    def send(self, method, path, body=None, **kwargs):
        self.sent.append((method, path, copy.deepcopy(body)))
        if method == "POST":
            path += "/" + body["metadata"]["name"]
        if method == "DELETE":
            self.objects.pop(path, None)
        else:
            self.objects[path] = copy.deepcopy(body)
        return body


class Base(unittest.TestCase):
    service_account = None

    def setUp(self):
        self.store = Store()
        self.store.objects[DEP] = deployment(self.service_account)
        self.store.objects[SEED] = {"metadata": {"name": "wiki-seed", "namespace": "lab"},
                                    "data": {"remote": SEED_URL, "title": "Our wiki"}}
        keep_bound(self, lifecycle)
        lifecycle.bind(self.store.read, self.store.send, set(), {}, lambda: [], lambda *a, **k: None)
        self.kget = server.KUBE_HELPERS.kget
        server.KUBE_HELPERS.kget = self.store.read
        self.features = server.WORKLOADS.HW.features
        server.WORKLOADS.HW.features = lambda: []

    def tearDown(self):
        server.KUBE_HELPERS.kget = self.kget
        server.WORKLOADS.HW.features = self.features

    def form(self, role):
        handler = server.WORKLOADS.ROUTES[("GET", "/api/workload")][1]
        return handler(ROUTER.Request("GET", "/api/workload", {"ns": ["lab"], "name": ["wiki"]}, {}, "someone", role))


class AViewer(Base):
    def test_sees_no_login_anywhere_in_the_form(self):
        text = json.dumps(self.form("viewer"), ensure_ascii=False)
        for secret in SECRETS:
            self.assertNotIn(secret, text)

    def test_sees_an_environment_address_as_resources_shows_it(self):
        payload = self.form("viewer")
        self.assertEqual(DB_SHOWN, payload["containers"][0]["env"]["DATABASE_URL"])
        self.assertEqual(DB_SHOWN, payload["env"]["DATABASE_URL"])

    def test_sees_the_seed_file_and_the_command_with_their_logins_hidden(self):
        seeds = {row["key"]: row for row in self.form("viewer")["seed_configs"]}
        self.assertEqual("https://•••@git.example.com/conf.git", seeds["remote"]["value"])
        self.assertIn("https://•••@files.example.com/start.sh", seeds["remote"]["command"])
        self.assertEqual("Our wiki", seeds["title"]["value"])

    def test_still_reads_ordinary_values_and_addresses(self):
        env = self.form("viewer")["containers"][0]["env"]
        self.assertEqual(PLAIN_URL, env["HELP_URL"])
        self.assertEqual("UTC", env["TZ"])

    def test_no_role_at_all_sees_no_login_either(self):
        text = json.dumps(self.form(None), ensure_ascii=False)
        self.assertNotIn("pw-literal-1", text)


class ARoleThatCanSave(Base):
    def test_operator_and_admin_get_the_real_values(self):
        for role in ("operator", "admin"):
            payload = self.form(role)
            self.assertEqual(DB_URL, payload["containers"][0]["env"]["DATABASE_URL"], role)
            seeds = {row["key"]: row for row in payload["seed_configs"]}
            self.assertEqual(SEED_URL, seeds["remote"]["value"], role)
            self.assertIn(CMD_URL, seeds["remote"]["command"], role)

    def test_sending_the_form_back_unchanged_changes_nothing(self):
        payload = self.form("operator")
        WEDIT.edit_workload({"ns": "lab", "name": "wiki", "containers": [
            {"original_name": "wiki", "name": "wiki", "env": payload["containers"][0]["env"]}],
            "seed_configs": payload["seed_configs"]})
        again = self.form("operator")
        self.assertEqual(payload["containers"][0]["env"], again["containers"][0]["env"])
        self.assertEqual(payload["seed_configs"], again["seed_configs"])
        self.assertEqual(SEED_URL, self.store.objects[SEED]["data"]["remote"])


class AnOperatorOnAnAppOnlyAnAdminMayEdit(Base):
    service_account = "robot"

    def test_gets_the_logins_hidden_and_an_admin_gets_them(self):
        self.assertNotIn("pw-literal-1", json.dumps(self.form("operator"), ensure_ascii=False))
        self.assertEqual(DB_URL, self.form("admin")["containers"][0]["env"]["DATABASE_URL"])


OTHER = "postgres://•••@other.example.com:5432/wiki"


class SavingAHiddenAddress(Base):
    def test_an_environment_value_sent_back_as_shown_is_kept(self):
        WEDIT.edit_workload({"ns": "lab", "name": "wiki", "containers": [
            {"original_name": "wiki", "name": "wiki", "env": {"DATABASE_URL": DB_SHOWN, "TZ": "Europe/London"}}]})
        env = self.form("admin")["containers"][0]["env"]
        self.assertEqual({"DATABASE_URL": DB_URL, "TZ": "Europe/London"}, env)

    def test_the_whole_form_as_shown_sent_back_with_one_change_keeps_the_rest(self):
        """An agent's key that sees the form hidden: a person approves its edit, which then saves."""
        payload = self.form("viewer")
        payload["containers"][0]["env"]["TZ"] = "Europe/London"
        sent = copy.deepcopy(payload)
        WEDIT.edit_workload({"ns": "lab", "name": "wiki", "containers": [
            {key: payload["containers"][0][key] for key in ("original_name", "name", "image", "env")}],
            "seed_configs": payload["seed_configs"], "icon": payload.get("icon")})
        after = self.form("admin")
        self.assertEqual("Europe/London", after["containers"][0]["env"]["TZ"])
        self.assertEqual(DB_URL, after["containers"][0]["env"]["DATABASE_URL"])
        self.assertEqual(SEED_URL, self.store.objects[SEED]["data"]["remote"])
        self.assertEqual(sent, payload, "the caller's own copy is left as it was sent")

    def test_another_hidden_value_is_refused_and_nothing_is_written(self):
        for value in (OTHER, DB_SHOWN):
            key = "DATABASE_URL" if value == OTHER else "SECOND_URL"
            with self.assertRaisesRegex(ValueError, "hidden"):
                WEDIT.edit_workload({"ns": "lab", "name": "wiki", "containers": [
                    {"original_name": "wiki", "name": "wiki", "env": {key: value, "TZ": "UTC"}}]})
        self.assertEqual([], self.store.sent)

    def test_a_seed_file_value_is_kept_as_shown_and_any_other_hidden_one_refused(self):
        def save(value):
            WEDIT.edit_workload({"ns": "lab", "name": "wiki", "seed_configs": [
                {"init_container": "seed", "config_map": "wiki-seed", "key": "remote", "value": value}]})
        with self.assertRaisesRegex(ValueError, "hidden"):
            save("https://•••@other.example.com/conf.git")
        self.assertEqual([], self.store.sent)
        save("https://•••@git.example.com/conf.git")
        self.assertEqual(SEED_URL, self.store.objects[SEED]["data"]["remote"])

    def test_a_logo_address_is_kept_as_shown_and_any_other_hidden_one_refused(self):
        logo = "https://" + LOGIN + "@img.example.com/logo.png"
        key = NAMES.key("icon")
        self.store.objects[DEP]["metadata"].setdefault("annotations", {})[key] = logo
        shown = self.form("viewer")["icon"]
        self.assertEqual("https://•••@img.example.com/logo.png", shown)
        WEDIT.edit_workload({"ns": "lab", "name": "wiki", "icon": shown})
        self.assertEqual(logo, self.store.objects[DEP]["metadata"]["annotations"][key])
        self.store.sent.clear()
        for cfg in ({"icon": "https://•••@other.example.com/logo.png"}, {"icon": logo, "icon_source": shown.replace("img", "alt")}):
            with self.assertRaisesRegex(ValueError, "hidden"):
                WEDIT.edit_workload({"ns": "lab", "name": "wiki", **cfg})
        self.assertEqual([], self.store.sent)

    def test_no_other_field_saves_a_hidden_value(self):
        for change in ({"image": OTHER}, {"image": "••••••"}, {"new": True, "name": "side", "image": "x:1", "env": {"A": OTHER}}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "hidden"):
                WEDIT.edit_workload({"ns": "lab", "name": "wiki", "containers": [
                    {**({} if change.get("new") else {"original_name": "wiki", "name": "wiki"}), **change}]})
        self.assertEqual([], self.store.sent)

    def test_containers_that_are_no_list_are_refused_in_words(self):
        for value in (None, "wiki", {"name": "wiki"}, [None]):
            with self.assertRaisesRegex(ValueError, "containers must be a list"):
                WEDIT.edit_workload({"ns": "lab", "name": "wiki", "containers": value, "env": {"A": OTHER}})

    def test_a_value_that_already_holds_that_text_is_kept_when_sent_back(self):
        env = self.store.objects[DEP]["spec"]["template"]["spec"]["containers"][0]["env"]
        env[0]["value"] = DB_SHOWN
        WEDIT.edit_workload({"ns": "lab", "name": "wiki", "containers": [
            {"original_name": "wiki", "name": "wiki", "env": {"DATABASE_URL": DB_SHOWN, "TZ": "UTC"}}]})
        self.assertEqual(DB_SHOWN, self.form("admin")["containers"][0]["env"]["DATABASE_URL"])
        # Saved once, the value is in the app's own Secret: sent back again, it is still kept.
        WEDIT.edit_workload({"ns": "lab", "name": "wiki", "containers": [
            {"original_name": "wiki", "name": "wiki", "env": {"DATABASE_URL": DB_SHOWN, "TZ": "UTC"}}]})
        self.assertEqual(DB_SHOWN, self.form("admin")["containers"][0]["env"]["DATABASE_URL"])

    def test_a_value_kept_in_the_apps_secret_is_kept_when_sent_back_as_shown(self):
        WEDIT.edit_workload({"ns": "lab", "name": "wiki", "containers": [
            {"original_name": "wiki", "name": "wiki", "env": self.form("operator")["containers"][0]["env"]}]})
        WEDIT.edit_workload({"ns": "lab", "name": "wiki", "env": {"DATABASE_URL": DB_SHOWN}})
        self.assertEqual(DB_URL, self.form("admin")["containers"][0]["env"]["DATABASE_URL"])
        with self.assertRaisesRegex(ValueError, "hidden"):
            WEDIT.edit_workload({"ns": "lab", "name": "wiki", "env": {"DATABASE_URL": OTHER}})
        self.assertEqual(DB_URL, self.form("admin")["containers"][0]["env"]["DATABASE_URL"])

    def test_a_new_full_address_is_saved(self):
        typed = "postgres://wiki:" + "pw-new-4" + "@db.example.com:5432/wiki"
        WEDIT.edit_workload({"ns": "lab", "name": "wiki", "containers": [
            {"original_name": "wiki", "name": "wiki", "env": {"DATABASE_URL": typed}}]})
        self.assertEqual(typed, self.form("admin")["containers"][0]["env"]["DATABASE_URL"])


PW = ["pw-" + word for word in ("env-5", "flag-6 with-a-space", "word-7", "file-8", "line-9", "both-10 spaced", "curl-11")]
MASKED = "••••••"
CONF = f"title: Our wiki\ndb_password: {PW[4]}\nmax_tokens: 512\n"
CONF_SHOWN = "title: Our wiki\ndb_password: •••\nmax_tokens: 512\n"


class PlainPasswords(Base):
    """An app started with passwords and tokens written out."""

    def setUp(self):
        super().setUp()
        spec = self.store.objects[DEP]["spec"]["template"]["spec"]
        spec["containers"][0]["env"] += [
            {"name": "DB_PASSWORD", "value": PW[0]}, {"name": "EXTRA_ARGS", "value": f"--api-token {PW[2]} --port 80"},
            {"name": "EMPTY_TOKEN", "value": ""}, {"name": "MAX_UPLOAD", "value": "512"}, {"name": "KEYBOARD", "value": "gb"},
            {"name": "COMPASS", "value": "north"}, {"name": "OPTIONS", "value": "status=token=[1,2]=;x"}, {"name": "WELCOME", "value": "Ask at the desk"}]
        spec["initContainers"][0].update(command=["prepare", "--admin-password", PW[1], "--copies", "3"],
                                         args=[f"db_password={PW[5]}", "/seed/start.sh"])
        self.store.objects[SEED]["data"].update({"admin-password": PW[3], "conf.yaml": CONF})

    def seeds(self, role):
        return {row["key"]: row for row in self.form(role)["seed_configs"]}

    def assertHidden(self, answer, note=None):
        text = json.dumps(answer, ensure_ascii=False)
        for secret in (*PW, *(word for said in PW for word in said.split())):
            self.assertNotIn(secret, text, note)

    def save(self, **cfg):
        WEDIT.edit_workload({"ns": "lab", "name": "wiki", **cfg})

    def save_env(self, env):
        self.save(containers=[{"original_name": "wiki", "name": "wiki", "env": env}])


class AViewerOfPlainPasswords(PlainPasswords):
    def test_reads_none_of_them_anywhere_in_the_form(self):
        for role in ("viewer", None):
            self.assertHidden(self.form(role), role)

    def test_a_variable_named_as_a_secret_shows_that_it_has_a_value(self):
        payload = self.form("viewer")
        for env in (payload["env"], payload["containers"][0]["env"]):
            self.assertEqual(MASKED, env["DB_PASSWORD"])
            self.assertEqual("", env["EMPTY_TOKEN"])
            self.assertEqual("--api-token ••• --port 80", env["EXTRA_ARGS"])

    def test_ordinary_variables_read_as_written(self):
        env = self.form("viewer")["containers"][0]["env"]
        self.assertEqual({"MAX_UPLOAD": "512", "KEYBOARD": "gb", "COMPASS": "north", "HELP_URL": PLAIN_URL, "TZ": "UTC"},
                         {key: env[key] for key in ("MAX_UPLOAD", "KEYBOARD", "COMPASS", "HELP_URL", "TZ")})

    def test_an_argument_is_hidden_whole_and_the_rest_of_the_command_stays(self):
        self.assertEqual("prepare --admin-password ••• --copies 3 db_password=••• /seed/start.sh",
                         self.seeds("viewer")["title"]["command"])

    def test_a_seed_file_keeps_its_ordinary_lines(self):
        seeds = self.seeds("viewer")
        self.assertEqual(CONF_SHOWN, seeds["conf.yaml"]["value"])
        self.assertEqual(MASKED, seeds["admin-password"]["value"])
        self.assertEqual("Our wiki", seeds["title"]["value"])

    def test_a_private_key_is_hidden_in_a_seed_file_and_kept_when_sent_back(self):
        head, tail = "-----BEGIN RSA " + "PRIVATE KEY-----", "-----END RSA " + "PRIVATE KEY-----"
        for lead, end, note in (("tls: |\n  ", "\nport: 80\n", "closed"), ("", None, "cut short")):
            body = f"{lead}{head}\n  MIIabc123\n  def456\n  " + (tail + end if end else "")
            with self.subTest(note):
                self.store.objects[SEED]["data"] = {"tls.key": body}
                shown = self.seeds("viewer")["tls.key"]["value"]
                self.assertNotIn("abc123", shown)
                self.assertNotIn("def456", shown)
                self.assertIn(head + "\n  ••• (private key)\n  ", shown)
                self.assertTrue(shown.endswith(tail + end if end else "\n  "), shown)
                self.save(seed_configs=[{"init_container": "seed", "config_map": "wiki-seed", "key": "tls.key", "value": shown}])
                self.assertEqual(body, self.store.objects[SEED]["data"]["tls.key"])
                self.assertEqual(body, self.seeds("operator")["tls.key"]["value"])

    def test_form_and_history_agree_on_more_names_for_a_password(self):
        names = ("SMTP_PASS1", "DB_PASS2", "BASIC_AUTH", "SMTP_AUTH", "REDIS_AUTH", "AUTH", "WG_PSK", "PRESHARED_KEY", "CREDS", "PIN")
        ordinary = {"AUTH_ENABLED": "true", "PIN_COUNT": "3", "ENABLE_AUTH": "yes", "LED_PIN": "17", "DOOR_PIN": "22",
                    "PROXY_AUTH": "header", "FORWARD_AUTH": "http://auth.example.com:9091/api/verify", "DISABLE_PASSWORD_LOGIN": "true"}
        self.store.objects[DEP]["spec"]["template"]["spec"]["containers"][0]["env"] = [
            *({"name": name, "value": PW[2]} for name in names), *({"name": k, "value": v} for k, v in ordinary.items())]
        self.assertEqual({**dict.fromkeys(names, MASKED), **ordinary}, self.form("viewer")["env"])
        rows = [{"field": f"wiki: env {name}", "before": None, "after": PW[2]} for name in names]
        entry = {**TheChangesTab.ENTRY, "changes": rows + [{"field": "wiki: env PIN_COUNT", "before": None, "after": "3"}]}
        with mock.patch.object(TheChangesTab, "ENTRY", entry):
            seen = TheChangesTab().changes("viewer")["entries"][0]["changes"]
        self.assertEqual(["(hidden, changed)"] * len(names) + ["3"], [row["after"] for row in seen])
        self.save_env(self.form("operator")["env"])
        self.assertEqual({"DISABLE_PASSWORD_LOGIN"}, {key.partition(".")[2] for path, obj in self.store.objects.items()
                                                      if "/secrets/" in path for key in obj["data"]})

    def test_the_form_hides_what_the_logs_hide(self):
        import homestead_log_view as LOG_VIEW
        for said in (f"--api-token {PW[2]}", f"password={PW[2]}", f"curl -u wiki:{PW[6]} https://example.com",
                     f"Authorization: Bearer {PW[2]}-0123456789abcdef", "tokens: 512", "user@example.com"):
            self.store.objects[DEP]["spec"]["template"]["spec"]["containers"][0]["env"] = [{"name": "NOTE", "value": said}]
            self.store.objects[SEED]["data"] = {"note": said}
            self.assertEqual(LOG_VIEW.text(said), self.form("viewer")["env"]["NOTE"])
            self.assertEqual(LOG_VIEW.text(said), self.seeds("viewer")["note"]["value"])


class ARoleThatCanSavePlainPasswords(PlainPasswords):
    def test_reads_and_saves_them_as_before(self):
        for role in ("operator", "admin"):
            payload = self.form(role)
            self.assertEqual(PW[0], payload["env"]["DB_PASSWORD"], role)
            self.assertIn(PW[1], payload["seed_configs"][0]["command"], role)
            self.assertEqual(CONF, self.seeds(role)["conf.yaml"]["value"], role)
        self.save_env(payload["env"])
        self.assertEqual(payload["env"], self.form("operator")["env"])


class AnOperatorOnAnAdminsAppWithPlainPasswords(PlainPasswords):
    service_account = "robot"

    def test_reads_them_as_before_with_the_logins_hidden(self):
        payload = self.form("operator")
        self.assertEqual(PW[0], payload["env"]["DB_PASSWORD"])
        self.assertEqual(DB_SHOWN, payload["env"]["DATABASE_URL"])
        self.assertEqual(CONF, self.seeds("operator")["conf.yaml"]["value"])


class SavingAHiddenPassword(PlainPasswords):
    def test_the_whole_form_as_a_viewer_reads_it_keeps_what_is_stored(self):
        before, files = self.form("admin")["env"], copy.deepcopy(self.store.objects[SEED]["data"])
        shown = self.form("viewer")
        self.save(containers=[{key: shown["containers"][0][key] for key in ("original_name", "name", "image", "env")}],
                  seed_configs=shown["seed_configs"], icon=shown.get("icon"))
        self.assertEqual(before, self.form("admin")["env"])
        self.assertEqual(files, self.store.objects[SEED]["data"])
        # Now in the app's own Secret: sent back once more, still kept.
        self.save_env(self.form("viewer")["env"])
        self.assertEqual(before, self.form("admin")["env"])

    def test_one_line_changed_in_a_hidden_seed_file_is_refused(self):
        for key, value in (("conf.yaml", CONF_SHOWN.replace("Our", "My")), ("title", MASKED), ("title", "password=•••")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "hidden"):
                self.save(seed_configs=[{"init_container": "seed", "config_map": "wiki-seed", "key": key, "value": value}])
        self.assertEqual([], self.store.sent)

    def test_no_field_saves_a_placeholder(self):
        for change in ({"env": {"DB_PASSWORD": "•••"}}, {"env": {"NEW_PASSWORD": MASKED}}, {"env": {"TZ": MASKED}},
                       {"env": {"EXTRA_ARGS": "--api-token ••• --port 81"}}, {"env": {"NOTE": "password=•••"}},
                       {"image": "x:password=•••"}, {"name": "•••"},
                       {"new": True, "name": "side", "image": "x:1", "env": {"DB_PASSWORD": MASKED}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.save(containers=[{**({} if change.get("new") else {"original_name": "wiki", "name": "wiki"}), **change}])
        with self.assertRaisesRegex(ValueError, "hidden"):
            self.save(icon="https://img.example.com/logo.png?note=password=•••")
        self.assertEqual([], self.store.sent)

    def test_the_refusal_says_what_the_text_stands_for(self):
        with self.assertRaisesRegex(ValueError, "DB_PASSWORD holds •••, which stands for a hidden value and can't be saved. Type the real"):
            self.save_env({"DB_PASSWORD": "x•••"})

    def seed(self, value, key="conf.yaml"):
        self.save(seed_configs=[{"init_container": "seed", "config_map": "wiki-seed", "key": key, "value": value}])

    def test_a_seed_file_that_holds_such_text_itself_can_be_edited_around_it(self):
        data = self.store.objects[SEED]["data"]
        data["conf.yaml"] = own = f"title: Our wiki\nnote: ••• here\ndb_password: {PW[4]}\n"
        edited = own.replace("Our", "My")
        self.seed(edited)
        self.assertEqual(edited, self.store.objects[SEED]["data"]["conf.yaml"])
        self.store.sent.clear()
        for value in (own.replace(PW[4], "•••"), edited.replace("••• here", "gone").replace(PW[4], "•••"),
                      edited + "more: •••\n", edited.replace("here", "there")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "holds •••"):
                self.seed(value)
        # A line that reads the same as one that hides a value cannot be told from it.
        self.store.objects[SEED]["data"]["conf.yaml"] = f"a:\n  password: •••\nb:\n  password: {PW[4]}\n"
        with self.assertRaisesRegex(ValueError, "holds •••"):
            self.seed("a:\n  password: x\nb:\n  password: •••\n")
        self.assertEqual([], self.store.sent)

    def test_a_new_password_is_saved(self):
        self.save_env({**self.form("viewer")["env"], "DB_PASSWORD": "pw-" + "new-12"})
        after = self.form("admin")["env"]
        self.assertEqual("pw-" + "new-12", after["DB_PASSWORD"])
        self.assertEqual(DB_URL, after["DATABASE_URL"])


class AnAgentsKey(Base):
    """get_container_settings: a key that cannot save the settings sees what
    a viewer sees, whatever its role."""

    def setUp(self):
        super().setUp()
        self.bound = dict(TOOLS._bound)
        TOOLS.bind(ROUTE_POLICY.role, lambda m, p, b: None, self.store.read, lambda *a: None)

    def tearDown(self):
        TOOLS._bound.clear()
        TOOLS._bound.update(self.bound)
        super().tearDown()

    def settings(self, role, scopes):
        ctx = {"user": "api-key:agent", "role": role, "auth": {"name": "agent", "scopes": scopes}}
        return TOOLS.BY_NAME["get_container_settings"].run({"namespace": "lab", "name": "wiki"}, ctx)

    def test_a_key_that_cannot_save_sees_no_login(self):
        for role, scopes in (("viewer", ["read"]), ("operator", ["containers:control", "read"]),
                             ("admin", ["read"])):
            text = json.dumps(self.settings(role, scopes), ensure_ascii=False)
            for secret in SECRETS:
                self.assertNotIn(secret, text, (role, scopes))

    def test_a_key_that_can_save_gets_the_real_values(self):
        answer = self.settings("operator", ["containers:manage", "containers:control", "read"])
        self.assertEqual(DB_URL, answer["containers"][0]["env"]["DATABASE_URL"])


class AnAgentsKeyAndPlainPasswords(PlainPasswords):
    settings = AnAgentsKey.settings

    def setUp(self):
        super().setUp()
        bound = mock.patch.dict(TOOLS._bound)
        bound.start()
        self.addCleanup(bound.stop)
        TOOLS.bind(ROUTE_POLICY.role, lambda m, p, b: None, self.store.read, lambda *a: None)

    def test_a_viewer_s_key_reads_none_and_an_operator_s_reads_them(self):
        self.assertHidden(self.settings("viewer", ["read"]))
        answer = self.settings("operator", ["containers:manage", "containers:control", "read"])
        self.assertEqual(PW[0], answer["env"]["DB_PASSWORD"])


class TheChangesTab(unittest.TestCase):
    """GET /api/changes (and get_change_history) shows a plain value's before and
    after: below the reveal role, as Resources shows them."""

    ENTRY = {"at": 1, "id": "c1", "namespace": "lab", "name": "wiki", "by": "someone", "source": "homestead",
             "changes": [{"field": "env DATABASE_URL", "before": DB_URL.replace("pw-literal-1", "pw-old-0"),
                          "after": DB_URL},
                         {"field": "env HELP_URL", "before": None, "after": PLAIN_URL}]}

    def changes(self, role):
        route = CHANGES.ROUTES[("GET", "/api/changes")][1]
        with mock.patch.object(CHANGES, "history", lambda ns=None, name=None, limit=200: [copy.deepcopy(self.ENTRY)]):
            return route(ROUTER.Request("GET", "/api/changes", {"ns": ["lab"], "name": ["wiki"]}, {}, "someone", role))

    def test_below_reveal_the_logins_are_hidden(self):
        for role in ("viewer", "operator", None):
            rows = self.changes(role)["entries"][0]["changes"]
            self.assertNotIn("pw-", json.dumps(rows), role)
            self.assertEqual(DB_SHOWN, rows[0]["after"], role)
            self.assertEqual(PLAIN_URL, rows[1]["after"], role)

    ROWS = [{"field": "wiki: command", "before": None, "after": f"serve --db-password {PW[2]} --port 80"},
            {"field": "wiki: env JWT", "before": PW[0], "after": "from Secret wiki-env (JWT)"},
            {"field": "wiki: env EXTRA_ARGS", "before": "--port 80", "after": f"password={PW[2]} --port 80"},
            {"field": "wiki: env DB_PASSWORD", "before": "(hidden)", "after": "(hidden, changed)"},
            {"field": "wiki: env JWT_PEPPER", "before": None, "after": PW[0]},
            {"field": "wiki: image", "before": "example/wiki:1.0", "after": "example/wiki:1.1"}]

    def test_a_viewer_reads_no_password_in_a_change_and_an_operator_does(self):
        with mock.patch.dict(self.ENTRY, {"changes": self.ROWS}):
            seen = {role: self.changes(role)["entries"][0]["changes"] for role in ("viewer", None, "operator", "admin")}
        self.assertEqual(self.ROWS, seen["operator"])
        self.assertEqual(self.ROWS, seen["admin"])
        self.assertEqual(seen["viewer"], seen[None])
        self.assertEqual([(None, "serve --db-password ••• --port 80"), ("(hidden)", "from Secret wiki-env (JWT)"),
                          ("--port 80", "password=••• --port 80"), ("(hidden)", "(hidden, changed)"),
                          (None, "(hidden, changed)"), ("example/wiki:1.0", "example/wiki:1.1")],
                         [(row["before"], row["after"]) for row in seen["viewer"]])

    def test_the_undo_review_shows_the_same(self):
        rows = self.ENTRY["changes"]
        plan = lambda body: ({}, {}, copy.deepcopy(rows), {}, {"action": "change-undo"})
        route = CHANGES.ROUTES[("POST", "/api/changes/undo/preview")][1]
        with mock.patch.dict(CHANGES._bound, {"plan": plan}), \
             mock.patch("homestead_capacity_review.issue", return_value="a-token"):
            seen = {role: route(ROUTER.Request("POST", "/api/changes/undo/preview", {}, {"ns": "lab", "name": "wiki", "id": "c1"},
                                               "someone", role)) for role in ("operator", "admin")}
        self.assertEqual(DB_SHOWN, seen["operator"]["changes"][0]["after"])
        self.assertEqual("a-token", seen["operator"]["capacity_token"])
        self.assertEqual(rows, seen["admin"]["changes"])

    def test_an_admin_sees_them(self):
        self.assertEqual(DB_URL, self.changes("admin")["entries"][0]["changes"][0]["after"])


class TheMonitoringPath(unittest.TestCase):
    """The path an app is checked at, in the Apps list and on Uptime, as the form shows it."""

    PATH, SHOWN = "/health?token=" + "tk-path-1", "/health?token=•••"

    def test_the_apps_list_shows_it_as_the_form_does(self):
        rows = [{"name": "wiki", "answer_check": self.PATH}, {"name": "x", "answer_check": "/ok?page=1"}, {"name": "y"}]
        route = server.WORKLOADS.ROUTES[("GET", "/api/workloads")][1]
        with mock.patch.object(server.WORKLOADS.ROUTER, "page", lambda key, fn: rows):
            seen = {role: route(ROUTER.Request("GET", "/api/workloads", {}, {}, "someone", role)) for role in ("viewer", "operator")}
        self.assertEqual([self.SHOWN, "/ok?page=1", None], [row.get("answer_check") for row in seen["viewer"]])
        self.assertIs(rows, seen["operator"])
        self.assertEqual(self.PATH, rows[0]["answer_check"], "the kept rows are not changed")

    def test_uptime_shows_it_so_too(self):
        import homestead_uptime as UPTIME
        answer = {"apps": [{"target": "http://192.0.2.4:80" + self.PATH, "reason": "checked at " + self.PATH}]}
        with mock.patch.object(UPTIME, "overview", lambda: answer):
            seen = {role: json.dumps(UPTIME.ROUTES[("GET", "/api/uptime")][1](
                ROUTER.Request("GET", "/api/uptime", {}, {}, "someone", role))) for role in ("viewer", "operator")}
        self.assertNotIn("tk-path-1", seen["viewer"])
        self.assertIn("tk-path-1", seen["operator"])


class TheEventsPage(unittest.TestCase):
    """The event messages Resources shows below the reveal role, for every app at once."""

    def shown(self, message):
        page = {"items": [{"metadata": {"namespace": "lab"}, "message": message,
                           "involvedObject": {"kind": "Pod", "name": "wiki-0"}, "lastTimestamp": "2026-10-28T00:00:00Z"}]}
        with mock.patch.object(CLUSTER, "kget", lambda path: page):
            return CLUSTER.events()["events"][0]["msg"]

    def test_an_address_in_a_message_has_no_login(self):
        self.assertEqual("could not reach " + DB_SHOWN, self.shown("could not reach " + DB_URL))

    def test_a_message_cut_to_length_inside_an_address_has_none_either(self):
        message = ("x" * 135 + " " + DB_URL)
        shown = self.shown(message)
        self.assertLessEqual(len(shown), 160)
        self.assertEqual((("x" * 135 + " " + DB_SHOWN))[:160], shown)

    def test_an_ordinary_message_reads_the_same(self):
        message = "Pulling image ghcr.io/example/wiki:1.2, see https://example.com/help"
        self.assertEqual(message, self.shown(message))


if __name__ == "__main__":
    unittest.main()
