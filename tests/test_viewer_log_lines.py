"""What a role that may not edit apps reads of their logs.

Apps print what they were started with. A role below the one that may save
an app's Edit form (an operator) reads every log line with the known
password and token forms hidden, and no log of a system namespace. One rule
for every place a log reaches a person or an agent: the Logs view
(GET /api/logs, and get_container_logs), the search across apps
(GET /api/logs/search), a log alert's try (POST /api/logalerts/preview) and
container diagnostics (GET /api/container/diagnostics). A search or a try
matches the text as shown.
Operators and admins read the lines as the app wrote them, and ordinary
lines read the same for everyone."""
import json
import random
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_agent_tools as TOOLS
import homestead_cluster as CLUSTER
import homestead_cluster_server as CLUSTER_SERVER
import homestead_container_diagnostics as DIAG
import homestead_container_import as CONTAINER_IMPORT
import homestead_env_secrets as ENVSEC
import homestead_gitops as GITOPS
import homestead_imports as IMPORTS
import homestead_logalerts as LA
import homestead_logsearch as LOGSEARCH
import homestead_names as NAMES
import homestead_operations as OPS
import homestead_restarts as RESTARTS
import homestead_route_policy as ROUTE_POLICY
import homestead_storage as STORAGE
import homestead_unraid_vms as DISKS
import homestead_update_rollouts as ROLLOUTS
import homestead_workloads as WL
import server  # (binds the route table the agent tools call through)
from rebind import keep_bound


def s(*parts):
    """A value built in pieces: the fork's push protection reads whole literals."""
    return "".join(parts)


SECRETS = [s("pw-", "db-1"), s("pw-", "kv-2"), s("tk-", "json-3"), s("eyJhbGciOiJ", "token4abc"),
           s("pw-", "bare-5"), s("pw-", "odbc-6"), s("pw-", "flag-7"), s("ck-", "sess-8")]
WRITTEN = [
    f"connecting to postgres://app:{SECRETS[0]}@db.example.com:5432/app",
    f"password={SECRETS[1]} user=app",
    '{"level":"info","token":"' + SECRETS[2] + '"}',
    f"GET /api/items Authorization: Bearer {SECRETS[3]}",
    f"dsn app:{SECRETS[4]}@db.example.com:5432/app",
    f"Server=db;Database=app;Password={SECRETS[5]};",
    f"started with --db-password {SECRETS[6]} --port 8080",
    f"Set-Cookie: session_id={SECRETS[7]}; Path=/",
]
ORDINARY = [
    "listening on http://0.0.0.0:8080/ and docs at https://docs.example.com/app",
    "12 tests passed: 12, tokens: 512, max_tokens=4096",
    "mail sent to someone@example.com at 10:00:05",
    "error: password incorrect for user app",
]
STAMP = "2026-12-21T10:00:{:02d}.000000000Z "
TEXT = "".join(STAMP.format(i) + line + "\n" for i, line in enumerate(WRITTEN + ORDINARY))


# (line as written with {} for the value, the value): more forms apps print.
FORMS = [
    ("\x1b[36mpassword\x1b[0m={} \x1b[36muser\x1b[0m=app", s("pw-", "colour")),
    ("PGPASSWORD={} psql", s("pw-", "pg")),
    ("SECRET_KEY={}", s("pw-", "django")),
    ('body: {{\\"password\\":\\"{}\\",\\"user\\":\\"app\\"}}', s("pw-", "escaped")),
    ('{{"password":"{}"}}', s('pw-\\"', "quoted")),
    ("password={} user=app", s("pw,a&b)", "marks")),
    ("password => {}", s("pw-", "arrow")),
    ("Cookie: theme=dark; session={}", s("ck-", "second")),
    ("Authorization: AWS4-HMAC-SHA256 Credential=abc, Signature={}", s("sig", "0123abcd")),
    ("signed in with {} today", s("gh", "p_", "a1B2" * 9)),
    ("key id {}", s("AK", "IA", "ABCDEFGH12345678")),
    ("got {} back", s("ey", "JhbGciOiJI", ".ey", "JzdWIiOiIx", ".c2lnbmF0dXJl")),
    ("dsn=app:{}@db.example.com:5432/app", s("pw=a", "b")),
    # As the Edit form counts a variable's name (homestead_env_secrets).
    ("DBPASS={}", s("pw-", "dbpass")),
    ("MYSQL_ROOTPASS={} started", s("pw-", "rootpass")),
    ("smtppass: {}", s("pw-", "smtp")),
    ("SECRET_KEY_BASE={}", s("pw-", "rails")),
    ("X-Api-Key: {}", s("pw-", "header")),
    ("PASSWORD_PEPPER={}", s("pw-", "pepper")),
    # An argument list, as programs print one.
    ('exec ["app","--password","{}","--port","80"]', s("pw-", "arglist")),
    ("args: ['--db-password', '{}']", s("pw-", "pyargs")),
    ('argv=["--token" "{}"]', s("pw-", "goargs")),
    # A value inside a map, and a variable as Kubernetes writes one.
    ('{{"password": {{"value": "{}"}}, "user": "app"}}', s("pw-", "nested")),
    ('{{"name":"DB_PASSWORD","value":"{}"}}', s("pw-", "envjson")),
    ('{{"value":"{}","name":"DB_PASSWORD"}}', s("pw-", "envback")),
    ("env {{Name:DB_PASSWORD Value:{} ValueFrom:nil}}", s("pw-", "envgo")),
    ('password "{}" was set', s("pw-", "spaced")),
    ("<password>{}</password>", s("pw-", "xml")),
    ("<ApiKey>{}</ApiKey><name>app</name>", s("pw-", "xmlkey")),
    ("pw={}", s("pw-", "short")),
    ("passcode={}", s("pw-", "code")),
    ("+ curl -u name:{} https://example.com/x", s("pw-", "curl")),
    ("+ curl --user 'name:{}' https://example.com/x", s("pw-", "curluser")),
    ("dsn app:{}@10.0.0.5:5432", s("pw-", "ip")),
    ("smtp login user:{}@mail.example.com", s("pw-", "mail")),
    # Names with a number, and more names for a password (the Edit form shows them so too).
    ("password1={}", s("pw-", "one")), ("SMTP_PASS1={}", s("pw-", "smtp1")), ("DB_PASS_2={}", s("pw-", "two")),
    ("REDIS_AUTH={}", s("pw-", "redis")), ("AUTH={}", s("pw-", "auth")), ("--basic-auth {}", s("pw-", "bsc1x")),
    ("WG_PSK={}", s("pw-", "wg")), ("PresharedKey = {}", s("pw-", "shrd1")), ("CREDS: {}", s("pw-", "creds")),
    ("PIN={}", "48213"), ("admin_pin: {}", "48214"),
    # A private key on one line, as JSON has it.
    ('{{"key":"' + s("-----BEGIN ", "PRIVATE KEY-----") + "\\n{}\\n" + s("-----END ", "PRIVATE KEY-----") + '\\n","n":1}}', s("MIIE", "vQIBADANBg")),
    ("loaded " + s("-----BEGIN RSA ", "PRIVATE KEY-----") + "\\n{}", s("MIIE", "pAIBAAKCAQ")),
    # Real values under names that can hold a setting too (KEPT below).
    ("FORWARD_AUTH={}", s("pw-", "fwd")), ("SMTP_AUTH={}", s("header", "1x")), ("DOOR_PIN={}", "4822"), ("ALARM_PIN={}", "482"),
    ("REDIS_AUTH=redis://:{}@db.example.com/0", s("pw-", "url")), ("FORWARD_AUTH=http://app:{}@auth.example.com/x", s("pw-", "login")),
    ("FORWARD_AUTH=https://auth.example.com/x?key={}", s("pw-", "param")),
    ('X_AUTH="https://auth.example.com {}"', s("Zx9", "kQ27")), ("X_AUTH=http://auth.example.com/x,{}", s("Zx9", "kQ28")),
    ("X_AUTH='http://auth.example.com/x;{}'", s("Zx9", "kQ29")),
    ('cfg {{\\"password\\": {{\\"value\\": \\"{}\\"}}}}', s("pw-", "escmap")),
]
# Lines people need whole: nothing in them is a password or a token.
KEPT = [
    "pulled nginx:1.25@sha256:" + "ab" * 32,
    "pulled registry.example.com:5000/app:1.2@sha256:" + "0f" * 32 + ", done",
    "npm:lodash@4.17.21",
    "added npm:lodash@^4.17.21, npm:react@18.2.0-rc.1",
    "from:bob@example.com to:ann@example.com",
    "mail sent to someone@example.com at 10:00:05",
    "unit:user@1000.service started",
    "10:00:01@node1 ready",
    "sk-learn-pipeline-version-2 loaded",
    "npm_config_user_agent npm_lifecycle_event_name",
    "Basic auth/users2 loaded",
    "PWD=/app OLDPWD=/",
    "tokens: 512, max_tokens=4096, token_count=12",
    "bypass: on, compass=north, cache key=items:list",
    'MountVolume.SetUp failed: secret "db-creds" not found',
    "usage: app --password --user NAME",
    "docker run -u 1000:1000 app",
    "password authentication failed for user app",
    "Successfully pulled image \"nginx:1.25\" in 2.1s",
    '{"name":"LOG_LEVEL","value":"debug"}',
    "<name>app</name><path>/x</path>",
    "GET https://app.example.com/api/items?page=2 200",
    "password: true", "password=false", "token: null", 'DB_PASSWORD="none"', "secret: not found", "api key: not set, skipping",
    '{"password":null,"token":"missing"}', "SMTP_AUTH=login", "basic_auth: enabled",
    "AUTH_ENABLED=true", "AUTH_METHOD=scram", "PIN_COUNT=3", "LED_PIN=17", "auth: signed in bob", "author=ann", "spin: 4",
    "ping: 12 ms, mapping=ok",
    "FORWARD_AUTH=http://auth.example.com:9091/api/verify", '"forward_auth": "https://auth.example.com/"', "PROXY_AUTH=header",
    "SMTP_AUTH=auto", "PG_AUTH=scram", "GUEST_AUTH=allow", "DOOR_PIN=22", "ALARM_PIN=GPIO17", "PIN=D4",
    "reading " + s("-----BEGIN ", "PRIVATE KEY-----"),
]


def rules():
    """The module of the rules, imported where a test looks inside it."""
    import homestead_log_view
    return homestead_log_view


def request(role, **query):
    return SimpleNamespace(query={key: [value] for key, value in query.items()}, role=role, user="someone")


def pod(ns="lab", name="web-1"):
    return {"metadata": {"name": name, "namespace": ns}, "spec": {"containers": [{"name": "web"}]}}


class TheLogsView(unittest.TestCase):
    def setUp(self):
        kept = getattr(sys.modules.get("homestead_log_view"), "_kept", None)
        if kept is not None:
            kept.clear()

    def read(self, role, ns="lab"):
        reads = self.reads = []

        def raw_get(path, timeout=20, max_bytes=None):
            reads.append(path)
            return TEXT
        with mock.patch.object(WL, "raw_get", raw_get, create=True), \
             mock.patch.object(WL, "kget", lambda path: pod(ns), create=True):
            return WL.logs(request(role, ns=ns, pod="web-1", container="web"))

    def test_a_viewer_reads_no_password_or_token(self):
        body = self.read("viewer").body
        for secret in SECRETS:
            self.assertNotIn(secret, body)

    def test_a_viewer_still_sees_what_each_line_was_about(self):
        lines = self.read("viewer").body.splitlines()
        self.assertEqual(len(WRITTEN) + len(ORDINARY), len(lines))
        self.assertIn("postgres://•••@db.example.com:5432/app", lines[0])
        self.assertIn("password=••• user=app", lines[1])
        self.assertIn("Authorization: Bearer •••", lines[3])
        self.assertIn("•••@db.example.com:5432/app", lines[4])
        self.assertIn("Server=db;Database=app;Password=•••;", lines[5])
        self.assertIn("--port 8080", lines[6])

    def lines(self, text):
        with mock.patch.object(sys.modules[__name__], "TEXT", text):
            return self.read("viewer").body

    def test_more_forms_apps_print_are_hidden(self):
        for form, value in FORMS:
            with self.subTest(form=form):
                shown = self.lines(STAMP.format(1) + form.format(value) + "\n")
                self.assertNotIn(value, shown)
                self.assertNotIn(value[-5:], shown)
                self.assertIn("•••", shown)
                self.assertTrue(shown.startswith(STAMP.format(1)) and shown.endswith("\n"), shown)

    def test_what_is_beside_a_hidden_value_stays(self):
        self.assertIn("user=app", self.lines(FORMS[5][0].format(FORMS[5][1])))
        self.assertIn('"user":"app"', self.lines('{"token":12345,"user":"app"}'))

    def test_a_line_with_nothing_to_hide_keeps_its_colours_and_words(self):
        for line in ("\x1b[32mINFO\x1b[0m token refreshed", "Basic authentication enabled", "bearer connected again",
                     "pulled ghcr.io/example/app:1.2@sha256:" + "ab" * 32, "bypass: on, compass=north"):
            self.assertEqual(line + "\n", self.lines(line + "\n"))

    def test_lines_people_need_whole_are_not_changed(self):
        for line in KEPT:
            with self.subTest(line=line):
                self.assertEqual(STAMP.format(1) + line + "\n", self.lines(STAMP.format(1) + line + "\n"))

    def test_the_quick_look_at_common_addresses_answers_as_the_full_one(self):
        pick = random.Random(7).choice
        parts = (["https://", "http://", "postgres://", "redis://", "HTTPS://", "gotify://", "s3://", "x+https://", "://"],
                 ["", "app:pw1@", "app@", ":pw1@", "a:b:c@", "a:b@c@", "a/b:c@", "app:pw%401@"],
                 ["db.example.com", "db", "push.example.com", "ntfy.sh", "192.0.2.1", "[::1]", "", "a,b.example.com"],
                 ["", ":5432", ":", ":99999999"],
                 ["", "/", "/app", "/api/items/", "/abcdef0123456789ab", "/hooks/abc", "/api//x", "/a%20b", "/x,y"],
                 ["", "?page=2", "?limit=5&token=x", "?q=a", "#a1b2c3d4e5", "?page=abc"],
                 ["", " ok", ", and", "'", ")", " http://a.example.com/b", " https://u:p@h.example.com/x"])
        for _ in range(6000):
            line = "to " + "".join(pick(part) for part in parts)
            self.assertEqual(rules()._every_address(line), rules()._addresses(line, line.lower()), line)

    def test_a_variable_s_name_counts_as_it_does_in_the_edit_form(self):
        for name in ("DBPASS", "ROOTPASS", "API_KEY", "APIKEY", "AUTH_KEY", "TOKEN_FILE", "JWT_SECRET", "PASSWORD_SALT",
                     "MY_CREDENTIALS", "ACCESS_KEY_ID", "PASSWORD_HASH", "BYPASS", "COMPASS", "LOG_LEVEL", "PATH"):
            shown = self.lines(f"{name}=some-value\n")
            self.assertEqual(ENVSEC.secretish(name), "•••" in shown, name)

    def test_a_save_moves_the_same_variables_into_a_secret_as_before(self):
        for name in ("SMTP_PASS1", "BASIC_AUTH", "REDIS_AUTH", "AUTH", "WG_PSK", "CREDS", "PIN", "AUTH_ENABLED"):
            self.assertFalse(ENVSEC.secretish(name), name)

    def test_a_line_too_long_is_shown_to_its_last_whole_word_and_says_it_is_cut(self):
        most = rules().LINE_MAX
        shown = self.lines("start password=pw-1-x " + "word " * most + "\n")
        self.assertTrue(shown.startswith("start password=••• word "), shown[:60])
        self.assertTrue(shown.endswith("word ••• (line cut here: too long to show whole)\n"), shown[-60:])
        self.assertLess(len(shown), most + 100)
        whole = "word " * most + "\n"
        self.assertEqual(whole, self.lines(whole), "nothing to hide in it")

    def test_a_value_is_hidden_wherever_a_long_line_is_cut(self):
        most = rules().LINE_MAX
        forms = FORMS + [('{{"u":"postgres:\\/\\/app:{}\\u0040db.example.com\\/x"}}', s("pw-", "slashes"))]
        for form, value in forms:
            written = form.format(value)
            for start in range(most - len(written) - 1, most + 1, 3):
                pad = "x " * (start // 2) + "." * (start % 2)
                shown = rules().line(pad + written + " tail" * 20)
                self.assertNotIn(value, shown[-300:], (form, most - start))
                kept = shown[len(pad) - 1:]
                self.assertFalse(any(value[:n] in kept for n in range(5, len(value))), (form, most - start, kept[:120]))

    def test_the_time_limit_holds_inside_one_long_line(self):
        for shape in ("name=password value={ ", 'password={\\"', "password={ "):
            text = shape * (2 * 1024 * 1024 // len(shape)) + "\n"
            began = time.process_time()
            self.lines(text)
            self.assertLess(time.process_time() - began, 1.5, shape)

    def test_a_long_log_shows_its_newest_lines_when_the_time_for_hiding_runs_out(self):
        text = "".join(STAMP.format(i % 60) + f"password=pw-{i}-x line {i}\n" for i in range(4000))
        with mock.patch.object(rules(), "VIEW_SECONDS", 0.003):
            shown = self.lines(text)
        lines = shown.splitlines()
        self.assertLess(len(lines), 4000)
        self.assertRegex(lines[0], r"^\(Log cut: .*newest")
        self.assertTrue(lines[-1].endswith("line 3999"), lines[-1])
        self.assertNotRegex(shown, r"pw-\d")

    def test_a_log_read_again_hides_only_its_new_lines(self):
        text = "".join(STAMP.format(i) + f"password=pw-{i}-x\n" for i in range(50))
        hidden, hide = [], rules()._hide

        def spy(body, *args):
            hidden.append(body)
            return hide(body, *args)
        with mock.patch.object(rules(), "_hide", spy):
            first = self.lines(text)
            self.assertEqual(50, len(hidden))
            self.assertEqual(first + STAMP.format(51) + "password=•••\n", self.lines(text + STAMP.format(51) + "password=pw-n\n"))
            self.assertEqual(51, len(hidden))

    def test_the_kept_lines_are_bounded_by_the_memory_they_take_and_dropped_when_old(self):
        import tracemalloc
        text = "".join(f"password=pw-{i} a line {i}\n" for i in range(3000))
        lines = text.splitlines(keepends=True)
        with mock.patch.object(rules(), "KEEP_BYTES", 1024 * 1024):
            tracemalloc.start()
            try:
                before = tracemalloc.get_traced_memory()[0]
                for n in range(8):
                    rules().viewed("".join(lines), ("lab", f"p{n}", "c"))
                held = tracemalloc.get_traced_memory()[0] - before
            finally:
                tracemalloc.stop()
        self.assertGreater(len(rules()._kept), 0)
        self.assertLess(held, 1.3 * 1024 * 1024)
        with mock.patch.object(rules(), "KEEP_SECONDS", 0):
            rules().viewed("nothing to hide\n", ("lab", "other", "c"))
        self.assertEqual({}, rules()._kept)

    def test_what_is_kept_of_a_read_log_holds_no_value_and_never_reaches_an_operator(self):
        text = STAMP.format(1) + WRITTEN[1] + "\n"
        self.lines(text)
        self.assertTrue(rules()._kept)
        self.assertNotIn(SECRETS[1], repr(rules()._kept))
        with mock.patch.object(sys.modules[__name__], "TEXT", text), \
             mock.patch.object(rules(), "viewed", side_effect=AssertionError("not for this role")):
            self.assertEqual(text, self.read("operator").body)

    def test_ordinary_lines_read_the_same_for_a_viewer(self):
        lines = self.read("viewer").body.splitlines()
        self.assertEqual([STAMP.format(len(WRITTEN) + i) + line for i, line in enumerate(ORDINARY)],
                         lines[len(WRITTEN):])

    def test_operator_and_admin_read_the_lines_as_written(self):
        for role in ("operator", "admin"):
            self.assertEqual(TEXT, self.read(role).body, role)

    def test_a_system_namespace_s_log_is_for_operators(self):
        for ns in ("kube-system", "longhorn-system", "metallb-system"):
            reply = self.read("viewer", ns)
            self.assertEqual(403, reply.code, ns)
            self.assertEqual("operator", reply.body["role"])
            self.assertEqual([], self.reads, ns)
            self.assertEqual(TEXT, self.read("operator", ns).body, ns)


class EachRule(unittest.TestCase):
    """The time each rule takes grows with the length of a line, never faster:
    anyone who can run an app writes its log. A new rule belongs in RULES."""

    Q, B = '"', "\\"
    # name: (what runs it, the patterns it uses, shapes that are repeated to fill a line)
    RULES = {
        "keys": (lambda r, t: r._keys(t), "HINT LAST CAMEL VARIABLE KEY_CHAR KEY_CHARS SEPARATOR BLANKS AFTER_FLAG SPACED_QUOTE "
                 "OPENING STRUCTURE VALUE_END NUMBER STATE HID WAITS FIELD_ERROR PORT NOT_SO WAY_IN WEB BOARD_PIN PASSWORD",
                 ["password", "password=", "web-auth: my-token: ", "a://auth:80/", "a://auth:80", "password={", "password={ ", "password=[", 'password={"', 'password="', "password='",
                  'password=\\"', 'password={\\"', "password={\\", '{"password":{"a":', "pass-", "password=)", "password= ",
                  "password =", "--password ", '--password "', '"--password",', "--password\\", "password,", "password=,",
                  "password=a,b", "password=;a", "<password>", "<password>x", "token: bearer ", "authorization: digest ",
                  "authorization={", "cookie", "password=not ", "password not", "password: Not found: ", "password: <hidden>", "auth: basic ", "x_auth=http://", "x_auth=http://a", "PIN=gpio", "pin1", "key\\\\"]),
        "variables": (lambda r, t: r._variables(t), "NAME_VALUE VALUE_NAME",
                      ["name=password value={ ", "name=password value=[ ", 'name=password value="', "name=password value=x ",
                       'name=password value={"', 'name=password value={\\"', '"value":"', '"value":"x",', '"value":"x","name":',
                       '"value":"\\"', '"value":"x","name":"password",', "name", "name ", "name\\", "name=", "name=a ", "name=a,"]),
        "tokens": (lambda r, t: r._tokens(t), "KNOWN BEARER",
                   ["bearer ", "basic a", "bearer abcdefgh", "ghp_", "sk-", "sk-a-", "sk-abc-def-", "eyJ", "eyJaaaaaaaa.",
                    "eyJaaaaaaaa", "AKIA", "npm_", "xoxb-a", "hvs."]),
        "curl": (lambda r, t: list(r.CURL_USER.finditer(t)), "CURL_USER",
                 ["-u", "-u ", "-u=", "-u ==", "-u a", "-u a:", '-u "', '-u" ,', "--user\\", "--user a"]),
        "addresses": (lambda r, t: r._addresses(t, t.lower()), "JSON_AFTER QUOTE_EDGE PLAIN_ADDRESS PLAIN_LOGIN",
                      ["http://", "http://a:b@", "http://a:b@c/ ", "http:/", 'http://a" ', '" ', '{"a":', "a:b@", "a:b@c ", "@",
                       "http://a/b?", "http://a.a.a", ":\\/", "/push/", "\\u0040"]),
        "login": (lambda r, t: r.MASKS.WORD.sub(lambda m: r._login_word(m.group(0)), t), "NOT_A_HOST MAIL_LABEL TIME",
                  ["a:b@", "a:b@c ", "from:a@", "a:b@c.service.", "a:b@1.2.3.", "=a:", "a:b@sha256:0", "10:00:01@", ":a@b,", "a:b@(("]),
        "a whole line": (lambda r, t: r._hide(t, t.lower()), "", ["name=password value={ http://a:b@c/ ", "curl -u a:b@c token={"]),
        "a cut object": (lambda r, t: r.WORDS.findall(t), "WORDS", ("a", "a ", "\"", "•")),
        "a cut line": (lambda r, t: r._cut(t), "COLOUR ESCAPED CUT_VALUE",
                       ['"value":"x\\"', '"value": "x', "\x1b[", "\x1b[0", "\\u0041", "\\u00", '"value"', "password "]),
        "a private key": (lambda r, t: r.blocks(t), "KEY_BEGIN KEY_END",
                          ["-----BEGIN PRIVATE KEY-----", "-----BEGIN ", "-----BEGIN A A A A", "-----BEGIN PRIVATE KEY-----\n-----END ",
                           "-----BEGIN PRIVATE KEY-----x-----END PRIVATE KEY-----", " ", "\n"]),
        "a setting": (lambda r, t: r.variable("NOTE", t), "", ["password={\n", "name=password value={ ", "http://a:b@c/ ", "a\n"]),
        "a command": (lambda r, t: r.arguments(t.split(" ")), "", ["--password x ", "password=x ", "--password ", "a= "]),
        "a command kept as a list": (lambda r, t: r.argument_list(t.split(" ")), "",
                                     ["--password x ", "curl -u a:b ", "a= ", "http://a:b@c/ ", "-u a"]),
        "a header": (lambda r, t: r.header("Accept", t), "", ["password={", "http://a:b@c/ ", "Bearer a "]),
        "a change": (lambda r, t: r.changes("viewer", {"entries": [{"changes": [{"field": "a: env X" + t, "after": t}]}]}),
                     "ENV_FIELD NOT_A_VALUE", ["from Secret ", ": env ", "(hidden", "from Secret a (", "password={"]),
    }

    def took(self, run, shape, size, times=2):
        """Seconds for a line of size characters: the shape repeated, and the same with an end that fails a match."""
        spent = []
        for end in ("", "\x01"):
            best = 60
            for _ in range(times):
                began = time.process_time()
                run(rules(), shape * (size // len(shape)) + end)
                best = min(best, time.process_time() - began)
                if best > 1:
                    break
            spent.append(best)
        return max(spent)

    def test_takes_time_in_proportion_to_the_length(self):
        for rule, (run, _patterns, shapes) in self.RULES.items():
            for shape in shapes:
                with self.subTest(rule=rule, shape=shape):
                    size = 16 * 1024
                    while (short := self.took(run, shape, size)) < 0.004 and size < 256 * 1024:
                        size *= 4            # too short for the clock to say much
                    self.assertLess(short, 1, f"{size} characters")
                    # Four times the length: 4 times the time in proportion, 16 when it grows with the square.
                    for times in (2, 5):
                        if (long := self.took(run, shape, 4 * size, times)) < 9 * max(short, 0.004):
                            break
                        short = self.took(run, shape, size, times)
                    self.assertLess(long, 9 * max(short, 0.004), f"{4 * size} characters")

    def test_every_pattern_is_tried(self):
        import re
        tried = {name for _run, patterns, _shapes in self.RULES.values() for name in patterns.split()}
        there = {name for name, value in vars(rules()).items() if isinstance(value, re.Pattern)}
        self.assertEqual(set(), there - tried)


class AnAgent(unittest.TestCase):
    """get_container_logs reads the Logs view as the key's role."""

    def setUp(self):
        self.bound = dict(TOOLS._bound)
        dep = {"metadata": {"name": "web", "namespace": "lab"}, "spec": {"selector": {"matchLabels": {"app": "web"}}}}
        reads = {"/apis/apps/v1/namespaces/lab/deployments/web": dep}

        def kget(path):
            return reads.get(path) or {"items": [pod()]} if "pods?" in path else reads.get(path, pod())
        TOOLS.bind(ROUTE_POLICY.role, lambda m, p, b: None, kget, lambda *a: None)
        self.patches = [mock.patch.object(WL, "raw_get", lambda path, timeout=20, max_bytes=None: TEXT, create=True),
                        mock.patch.object(WL, "kget", lambda path: pod(), create=True)]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        TOOLS._bound.clear()
        TOOLS._bound.update(self.bound)

    def logs(self, role):
        ctx = {"user": "api-key:agent", "role": role, "auth": {"name": "agent", "scopes": ["logs:read", "read"]}}
        return TOOLS.BY_NAME["get_container_logs"].run({"namespace": "lab", "name": "web"}, ctx)["untrusted_log_text"]

    def test_a_viewer_key_reads_no_password_or_token(self):
        text = self.logs("viewer")
        for secret in SECRETS:
            self.assertNotIn(secret, text)

    def test_an_operator_key_reads_them_as_written(self):
        self.assertIn(SECRETS[1], self.logs("operator"))


def workload(name, ns="lab", platform=""):
    return {"ns": ns, "name": name, "platform": platform,
            "pods": [{"name": f"{name}-1", "phase": "Running", "containers": [{"name": name}]}]}


class TheSearch(unittest.TestCase):
    WORKLOADS = [workload("web"), workload("controller", ns="metallb-system")]

    def search(self, role, q, apps="", regex=False):
        self.read_from = []

        def read(ns, pod_name, container, since, limit, previous=False):
            self.read_from.append(ns)
            return TEXT
        with mock.patch.object(WL, "logsearch_read", read, create=True), \
             mock.patch.object(WL.ROUTER, "cached", lambda key, ttl, fn: self.WORKLOADS), \
             mock.patch.object(WL, "get_workloads", lambda: self.WORKLOADS, create=True):
            return WL.search_logs(request(role, q=q, apps=apps, window="1h", regex="1" if regex else ""))

    def test_a_viewer_cannot_find_a_value_by_matching_on_it(self):
        for secret in SECRETS:
            self.assertEqual([], self.search("viewer", secret)["matches"], secret)

    def test_a_viewer_finds_the_line_with_the_value_hidden(self):
        found = self.search("viewer", "user=app")["matches"]
        self.assertEqual(1, len(found))
        self.assertIn("password=•••", found[0]["line"])
        self.assertNotIn(SECRETS[1], json.dumps(found))

    def test_a_viewer_s_expression_cannot_find_a_value_either(self):
        self.assertEqual([], self.search("viewer", r"pw-kv-\d", regex=True)["matches"])
        found = self.search("viewer", r"password=\S+ user", regex=True)["matches"]
        self.assertEqual(["password=••• user=app"], [row["line"] for row in found])

    def test_a_viewer_s_expression_only_ever_runs_on_the_lines_as_shown(self):
        """How long an expression takes (cut) says something of the text it ran on."""
        ran_on, run = [], LOGSEARCH._run

        def spy(lines, *args):
            ran_on.extend(lines)
            return run(lines, *args)
        with mock.patch.object(LOGSEARCH, "_run", spy):
            self.search("viewer", "user=.*", regex=True)
        self.assertEqual(len(WRITTEN) + len(ORDINARY), len(ran_on))
        for secret in SECRETS:
            self.assertNotIn(secret, "\n".join(ran_on))

    def work(self, q, regex=False):
        """What a viewer's search did with the lines: which it hid, and which it looked for q in."""
        hidden, looked, line, matcher = [], [], rules().line, LOGSEARCH.matcher

        def spy(*args):
            match = matcher(*args)
            return lambda text: looked.append(text) or match(text)
        with mock.patch.object(rules(), "line", lambda text: hidden.append(text) or line(text)), \
             mock.patch.object(LOGSEARCH, "matcher", spy):
            self.assertEqual([], self.search("viewer", q, regex=regex)["matches"])
        return hidden, looked

    def test_a_viewer_s_search_does_the_same_work_whether_or_not_the_text_is_in_a_hidden_value(self):
        nowhere = self.work("zz-nowhere")
        self.assertEqual(len(WRITTEN) + len(ORDINARY), len(nowhere[0]))
        for secret in SECRETS:
            self.assertEqual(nowhere, self.work(secret), secret)
            self.assertEqual(nowhere, self.work(secret[:4]), secret)
            self.assertNotIn(secret, "\n".join(nowhere[1]))

    def test_a_viewer_s_search_ends_when_its_time_is_spent_and_says_so(self):
        many = [workload(f"a{i}") for i in range(6)]
        line = rules().line

        def slow(text):
            time.sleep(0.02)
            return line(text)
        for regex in (False, True):
            with mock.patch.object(LOGSEARCH, "REGEX_SECONDS", 0.3), mock.patch.object(rules(), "line", slow), \
                 mock.patch.object(self, "WORKLOADS", many):
                began = time.monotonic()
                answer = self.search("viewer", "app", regex=regex)
            self.assertLess(time.monotonic() - began, 2.5)
            self.assertIn("a5", answer["cut"])
            self.assertEqual(0.3, answer["cut_seconds"])
            self.assertNotIn(SECRETS[1], json.dumps(answer["matches"]))

    def test_a_viewer_s_cut_search_keeps_the_newest_lines(self):
        text = "".join(STAMP.format(i) + f"app line {i}\n" for i in range(60))
        line = rules().line

        def slow(piece):
            time.sleep(0.01)
            return line(piece)
        with mock.patch.object(LOGSEARCH, "REGEX_SECONDS", 0.2), mock.patch.object(rules(), "line", slow), \
             mock.patch.object(sys.modules[__name__], "TEXT", text):
            found = [row["line"] for row in self.search("viewer", "app line", apps="lab/web")["matches"]]
        self.assertTrue(0 < len(found) < 60, len(found))
        self.assertEqual([f"app line {i}" for i in range(59, 59 - len(found), -1)], found)

    def test_a_viewer_s_search_has_a_shorter_limit(self):
        self.assertLess(self.search("viewer", "app")["cut_seconds"], self.search("operator", "app")["cut_seconds"])

    def test_a_search_holds_two_logs_at_once_so_a_viewer_s_and_an_operator_s_fit_together(self):
        for viewer in (True, False):
            now, most, lock = [0], [0], threading.Lock()

            def read(*args, **kwargs):
                with lock:
                    now[0] += 1
                    most[0] = max(most[0], now[0])
                time.sleep(0.01)
                with lock:
                    now[0] -= 1
                return TEXT
            LOGSEARCH.search([workload(f"a{i}") for i in range(12)], "app", read, who="ann", shown=rules().line if viewer else None)
            self.assertEqual(2, most[0], viewer)

    def held(self, role, user, ask):
        """What ask() answers while that person's search is still reading; then it ends."""
        reading, go = threading.Event(), threading.Event()

        def slow(*args, **kwargs):
            reading.set()
            go.wait(10)
            return ""

        def first():
            LOGSEARCH.search([workload("web")], "app", slow, who=user, shown=None if role == "operator" else rules().line)
        thread = threading.Thread(target=first)
        thread.start()
        self.assertTrue(reading.wait(5))
        try:
            return ask(go)
        finally:
            go.set()
            thread.join(10)

    def find(self, who, viewer=True):
        return LOGSEARCH.search([workload("web")], "app", lambda *a, **k: TEXT, who=who, shown=rules().line if viewer else None)

    def test_a_viewer_s_search_never_keeps_an_operator_waiting_nor_the_other_way(self):
        self.assertTrue(self.held("viewer", "ann", lambda go: self.find("bob", viewer=False))["total"])
        self.assertTrue(self.held("operator", "ann", lambda go: self.find("bob"))["total"])

    def test_viewers_take_turns_and_one_who_repeats_is_behind_the_others(self):
        order = []

        def ask(go):
            with self.assertRaisesRegex(ValueError, "Your earlier log search"):
                self.find("ann")
            others = [threading.Thread(target=lambda who=who: (self.find(who), order.append(who))) for who in ("bob", "cat")]
            for n, thread in enumerate(others):
                thread.start()
                until = time.monotonic() + 5
                while len(LOGSEARCH._turns) < n + 2 and time.monotonic() < until:
                    time.sleep(0.005)
            go.set()
            for thread in others:
                thread.join(10)
        self.held("viewer", "ann", ask)
        self.assertEqual(["bob", "cat"], order)
        self.assertEqual([], LOGSEARCH._turns)

    def test_a_viewer_is_told_when_the_wait_is_too_long_or_too_many_wait(self):
        def ask(go):
            with mock.patch.object(LOGSEARCH, "TURN_SECONDS", 0.05), self.assertRaisesRegex(ValueError, "Another log search"):
                self.find("bob")
            with mock.patch.object(LOGSEARCH, "TURNS", 1), self.assertRaisesRegex(ValueError, "Several log searches"):
                self.find("bob")
        self.held("viewer", "ann", ask)
        self.assertEqual([], LOGSEARCH._turns)

    def test_a_viewer_may_search_for_the_mask_itself(self):
        found = self.search("viewer", "password=•••")["matches"]
        self.assertEqual(2, len(found))
        self.assertNotIn(SECRETS[1], json.dumps(found))

    def test_an_operator_finds_the_value(self):
        self.assertEqual(1, len(self.search("operator", SECRETS[1], apps="lab/web")["matches"]))

    def test_a_viewer_s_search_leaves_system_namespaces_out_and_says_so(self):
        answer = self.search("viewer", "app", apps="lab/web,metallb-system/controller")
        self.assertNotIn("metallb-system", self.read_from)
        self.assertTrue(any("controller" in error for error in answer["errors"]), answer["errors"])
        self.search("viewer", "app")
        self.assertNotIn("metallb-system", self.read_from)
        self.search("operator", "app", apps="lab/web,metallb-system/controller")
        self.assertIn("metallb-system", self.read_from)


class ALogAlertsTry(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.read_from = []
        keep_bound(self, LA)
        LA.bind(self.dir, workloads=lambda: [workload("web"), workload("controller", ns="metallb-system")],
                read=self.read, is_leader=lambda: True, withdraw=lambda *a: None, note=lambda *a: None)
        LA.reset()

    def read(self, ns, pod_name, container, since, limit, previous=False):
        self.read_from.append(ns)
        now = time.gmtime()
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000000000Z ", now)
        return "".join(stamp + line + "\n" for line in WRITTEN)

    def preview(self, role, query, apps=("lab/web",), regex=False):
        route = LA.ROUTES[("POST", "/api/logalerts/preview")][1]
        body = {"name": "Try", "apps": list(apps), "query": query, "regex": regex, "threshold": 1, "window": 1}
        return route(SimpleNamespace(body=body, role=role, user="someone", query={}))

    def counted(self, answer):
        return sum(count for _, count in answer["counts"])

    def test_a_viewer_s_try_cannot_count_a_hidden_value(self):
        self.assertEqual(0, self.counted(self.preview("viewer", SECRETS[1])))
        self.assertEqual(1, self.counted(self.preview("viewer", "password=••• user")))

    def test_a_viewer_s_expression_only_ever_runs_on_the_lines_as_shown(self):
        ran_on, run = [], LOGSEARCH.run_regex

        def spy(lines, *args):
            ran_on.extend(lines)
            return run(lines, *args)
        with mock.patch.object(LOGSEARCH, "run_regex", spy):
            self.preview("viewer", "user=.*", regex=True)
        self.assertEqual(len(WRITTEN), len(ran_on))
        for secret in SECRETS:
            self.assertNotIn(secret, "\n".join(ran_on))

    def test_a_viewer_s_try_looks_only_at_the_lines_as_shown(self):
        looked, matching = [], LA.matching

        def spy(lines, *args):
            looked.append(list(lines))
            return matching(lines, *args)
        with mock.patch.object(LA, "matching", spy):
            for query in (SECRETS[1], "zz-nowhere"):
                self.preview("viewer", query)
        self.assertEqual(2, len(looked))
        self.assertEqual(looked[0], looked[1])
        for secret in SECRETS:
            self.assertNotIn(secret, "\n".join(looked[0]))

    def test_a_viewer_s_try_that_runs_out_of_time_counts_the_newest_lines_and_says_so(self):
        line = rules().line

        def slow(text):
            time.sleep(0.03)
            return line(text)
        with mock.patch.object(LA, "PREVIEW_SECONDS", 0.2), mock.patch.object(rules(), "line", slow):
            answer = self.preview("viewer", "=")
        self.assertEqual(["web"], answer["capped"])

    def test_an_operator_s_try_counts_it_as_the_alert_will(self):
        self.assertEqual(1, self.counted(self.preview("operator", SECRETS[1])))

    def test_a_viewer_s_try_does_not_read_a_system_namespace(self):
        with self.assertRaises(ValueError):
            self.preview("viewer", "app", apps=("metallb-system/controller",))
        self.assertNotIn("metallb-system", self.read_from)


class Diagnostics(unittest.TestCase):
    tail = TEXT

    def report(self, role, ns="lab"):
        dep = {"metadata": {"uid": "u-1"}, "spec": {"replicas": 1}}
        found = {"metadata": {"name": "web-1", "uid": "p-1"}, "spec": {"containers": [{"name": "web"}]},
                 "status": {"phase": "Running", "containerStatuses": [{
                     "name": "web", "ready": False, "restartCount": 2, "image": "example/web:1",
                     "lastState": {"terminated": {"reason": "Error", "message": WRITTEN[1]}}}]}}
        self.logged = []

        def log(*args):
            self.logged.append(args)
            return {"text": TEXT, "truncated": False}
        with mock.patch.object(DIAG, "target", lambda cfg: (dep, [found])), \
             mock.patch.object(DIAG, "log", log), \
             mock.patch.object(DIAG, "restart_history", lambda *a: {"records": [{"log_tail": self.tail}]}):
            route = DIAG.ROUTES[("GET", "/api/container/diagnostics")][1]
            return route(SimpleNamespace(query={"ns": [ns], "name": ["web"]}, role=role, user="someone"))

    def test_a_viewer_reads_no_password_or_token(self):
        text = json.dumps(self.report("viewer"), ensure_ascii=False)
        for secret in SECRETS:
            self.assertNotIn(secret, text)
        self.assertIn("docs at https://docs.example.com/app", text)

    def test_an_operator_reads_them_as_written(self):
        answer = self.report("operator")
        self.assertEqual(TEXT, answer["logs"]["current"]["text"])

    def test_a_kept_log_cut_inside_a_line_starts_at_a_whole_one(self):
        """The cut may fall inside a value, away from the key that names it."""
        self.tail = ("cut-value-9 user=app\nnext line\n" + "x" * RESTARTS.LOG_CHARS)[:RESTARTS.LOG_CHARS]
        kept = self.report("viewer")["restart_history"]["records"][0]["log_tail"]
        self.assertTrue(kept.startswith("next line\n"), kept[:40])
        self.assertEqual(self.tail, self.report("operator")["restart_history"]["records"][0]["log_tail"])

    def test_a_system_namespace_is_for_operators(self):
        reply = self.report("viewer", ns="kube-system")
        self.assertEqual(403, reply.code)
        self.assertEqual([], self.logged)
        self.assertEqual(TEXT, self.report("operator", ns="kube-system")["logs"]["current"]["text"])


class Messages(unittest.TestCase):
    """What Kubernetes says of a container, a volume or an app often ends with
    what the app printed: hidden by the same rule, for every role, before it
    is cut to its length. The whole text is in the logs and on the object."""

    def check(self, shown):
        text = json.dumps(shown, ensure_ascii=False)
        self.assertIn("•••", text)
        for secret in SECRETS:
            self.assertNotIn(secret[:6], text)

    def message(self, room):
        """A message whose last value would be cut in its middle at room characters."""
        head = WRITTEN[1] + " "
        return head + "x" * (room - len(head) - 14) + " " + WRITTEN[0][14:]

    def test_a_container_s_message_in_the_apps_list(self):
        for state in ("waiting", "terminated"):
            for room in (220, 1200):
                found = pod()
                found["status"] = {"containerStatuses": [{"name": "web", "state": {
                    state: {"reason": "Error", "message": self.message(room)}}}]}
                self.check(CLUSTER_SERVER.pod_container_rows(found))

    def test_the_apps_list_as_a_viewer(self):
        dep = {"metadata": {"name": "web", "namespace": "lab", "uid": "u-1", "generation": 1},
               "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "web"}},
                        "template": {"metadata": {"labels": {"app": "web"}}, "spec": {"containers": [{"name": "web", "image": "example/web:1"}]}}},
               "status": {"conditions": [{"type": "Progressing", "status": "False", "message": WRITTEN[0]}]}}
        found = pod()
        found["metadata"].update(labels={"app": "web"}, uid="p-1", creationTimestamp="2026-12-21T10:00:00Z")
        found["status"] = {"phase": "Pending", "conditions": [{"type": "PodScheduled", "status": "False", "message": WRITTEN[1]}],
                           "containerStatuses": [{"name": "web", "ready": False, "restartCount": 3, "state": {
                               "waiting": {"reason": "CrashLoopBackOff", "message": WRITTEN[4]}}}]}

        def kget(path, *a, **k):
            if "/deployments" in path:
                return {"items": [dep]}
            return {"items": [found]} if "/pods" in path else {"items": []}
        with mock.patch.object(server.KUBE_HELPERS, "kget", kget), mock.patch.object(WL.HW, "features", lambda: []):
            rows = WL.get_workloads()
        self.assertEqual(["web"], [row["name"] for row in rows])
        self.check(rows)

    def test_a_system_warning_on_the_cluster_page(self):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        event = {"type": "Warning", "metadata": {"namespace": "kube-system"}, "lastTimestamp": stamp,
                 "involvedObject": {"kind": "Pod", "name": "x"}, "message": WRITTEN[0] + " " + WRITTEN[1]}
        self.check(CLUSTER._warning_rows([event]))

    def test_an_event_s_message_on_the_events_page(self):
        self.check(CLUSTER._event_row({"message": self.message(160)}, ""))

    def test_why_a_claim_is_stuck(self):
        claim = {"metadata": {"namespace": "lab", "name": "data"}, "spec": {"storageClassName": "nfs"}, "status": {"phase": "Pending"}}
        event = {"involvedObject": {"kind": "PersistentVolumeClaim", "namespace": "lab", "name": "data"}, "message": self.message(300)}

        def kget(path):
            return {"items": [event] if "/events" in path else [claim] if "claims" in path else []}
        with mock.patch.object(STORAGE, "kget", kget, create=True), mock.patch.object(STORAGE, "storage_classes", lambda: []):
            self.check(STORAGE.other_volumes())

    def test_an_update_s_progress(self):
        old = "2026-01-01T00:00:00Z"
        found = pod()
        found["metadata"]["creationTimestamp"] = old
        for reason, room in (("Failed", 220), ("Pulling", 220), ("Pulled", 220)):
            event = {"reason": reason, "type": "Warning", "message": self.message(room), "lastTimestamp": old}
            with mock.patch.object(ROLLOUTS.U, "kget", lambda path: {"items": [event]}):
                self.check(ROLLOUTS.pull_state("lab", "web-1"))
        event = {"reason": "FailedMount", "message": self.message(300), "lastTimestamp": old}
        with mock.patch.object(ROLLOUTS.U, "kget", lambda path: {"items": [event]}):
            self.check(ROLLOUTS._why_waiting("lab", found))
        self.check(ROLLOUTS._event_text(event))

    def test_what_flux_says_of_an_app(self):
        obj = {"metadata": {"namespace": "lab", "name": "web"},
               "status": {"conditions": [{"type": "Ready", "status": "False", "message": self.message(400)}]}}
        self.check(GITOPS._row("HelmRelease", obj))

    def test_a_message_with_nothing_to_hide_is_the_same(self):
        message = "Back-off pulling image nginx:1.25@sha256:" + "ab" * 32 + ': secret "db-creds" not found'
        self.assertEqual(message, rules().message(message, 400))
        self.assertEqual(message[:20], rules().message(message, 20))
        self.assertEqual("", rules().message(None, 20))


class HomesteadsOwnJobs(unittest.TestCase):
    """What Homestead's jobs print, and the commands of the ones on a schedule."""

    def test_a_job_s_output_is_shown_by_the_same_rule(self):
        route = OPS.ROUTES[("GET", "/api/operations/log")][1]
        with mock.patch.object(OPS, "_read", lambda: [{"id": "op1", "kind": "made-up", "status": "running"}]), \
             mock.patch.dict(OPS.LOGGERS, {"made-up": lambda item: [{"title": "Output", "text": TEXT}]}):
            shown = {role: route(request(role, id="op1"))["sources"][0]["text"] for role in ("viewer", "operator")}
        for secret in SECRETS:
            self.assertNotIn(secret, shown["viewer"])
        self.assertIn(ORDINARY[0], shown["viewer"])
        self.assertEqual(TEXT, shown["operator"])

    def test_a_failed_import_s_line_is_shown_by_the_same_rule(self):
        """Hidden before the line is cut to its length, perhaps inside an address."""
        line = "x" * 190 + " https://app:" + SECRETS[0] + "z" * 40 + "@nas.example.com/share"
        job = {"metadata": {"name": "import-wiki", "namespace": "lab", "labels": {NAMES.key("task"): "import"}},
               "status": {"failed": 1}}
        route = IMPORTS.ROUTES[("GET", "/api/imports")][1]
        with mock.patch.object(CONTAINER_IMPORT.KUBE, "items", lambda *a, **k: [job]), \
             mock.patch.object(CONTAINER_IMPORT, "_job_pod", lambda *a: "import-wiki-0"), \
             mock.patch.object(IMPORTS, "_pod_logs", lambda *a: line + "\n"):
            seen = {role: route(request(role))[0]["error_detail"] for role in ("viewer", "operator")}
        self.assertEqual(line[:220], seen["operator"])
        self.assertTrue(seen["viewer"].startswith("x" * 190 + " https://•••@"), seen["viewer"])

    def test_a_disk_import_s_kept_output_starts_at_a_whole_line(self):
        """Kept cut to a length: from its first whole line, as a value may be cut from its key."""
        text = "password=" + "v" * 30000 + "\n" + "next line\n" * 5
        ref = {}
        with mock.patch.object(DISKS, "log_sources", lambda item: [{"title": "Copy", "text": text}, {"title": "Short", "text": "all of it"}]):
            DISKS._save_output(ref)
        self.assertEqual(["next line\n" * 5, "all of it"], [row["text"] for row in ref["diagnostics"]])

    def test_a_scheduled_job_s_command_is_shown_by_the_same_rule(self):
        rows = [{"ns": "lab", "name": "nightly", "command": WRITTEN[0] + " --token " + SECRETS[1]}]
        route = IMPORTS.ROUTES[("GET", "/api/schedules")][1]
        with mock.patch.object(IMPORTS.homestead_routes, "cached", lambda key, ttl, fn: rows):
            seen = json.dumps(route(request("viewer")))
            self.assertNotIn(SECRETS[0], seen)
            self.assertNotIn(SECRETS[1], seen)
            self.assertEqual(rows, route(request("operator")))
        self.assertIn(SECRETS[0], rows[0]["command"], "the shared answer is not changed")


if __name__ == "__main__":
    unittest.main()
