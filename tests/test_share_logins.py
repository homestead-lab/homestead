"""The SMB server gets its passwords from a Secret, and every share, user and
login stays as it was when an existing server is changed over."""
import base64
import json
import re
import string
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_auth as AUTH
import homestead_kube as K
import homestead_operations as OPS
import homestead_share_servers as SERVERS
import homestead_shares as SHARES
from fakes.kube import Kube
from rebind import keep_bound

DEPLOYMENT = "/apis/apps/v1/namespaces/lab/deployments/homestead-smb"
LEGACY = "/apis/apps/v1/namespaces/lab/deployments/samba"
SECRET = "/api/v1/namespaces/lab/secrets/homestead-share-credentials"
LOGINS = "/api/v1/namespaces/lab/secrets/homestead-share-logins"
MAP = "/api/v1/namespaces/lab/configmaps/homestead-shares"
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"
IMAGE = "example.com/smb:1"
# Every character a person can type but ";", which a password cannot hold,
# between letters and at the ends, and the spacing that is easily lost.
SPECIAL = [c for c in string.punctuation + " \t" if c != ";"]
AS_TYPED = [f"a{c}b" for c in SPECIAL] + [f"{c}ab{c}" for c in SPECIAL] + [c * 2 + "a" for c in SPECIAL] + [
    "a  b   c", "a * b", "a$(b)c", "$(USERID)", "a\\nb\\\\c", "\\0101", "pass-\u00e5\u00e4\u00f6-\u20ac", "0123"]


def encoded(text):
    return base64.b64encode(text.encode()).decode()


def rows(*names, user="ada", **extra):
    return [{"name": name, "pvc": "data", "sub_path": name, "path": f"/shares/{name}", "user": user,
             "public": False, **extra} for name in names]


def config(shares):
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "homestead-shares", "namespace": "lab"},
            "data": {"shares.json": json.dumps(shares)}}


def secret(passwords):
    """The saved passwords, as {entry: (user, password)}."""
    return {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": "homestead-share-credentials", "namespace": "lab"},
            "data": {"credentials.json": encoded(json.dumps(
                {name: {"user": user, "password": password} for name, (user, password) in passwords.items()}))}}


def claim(name="data", phase="Bound"):
    return {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": name, "namespace": "lab"},
            "spec": {"accessModes": ["ReadWriteOnce"], "storageClassName": "grows",
                     "resources": {"requests": {"storage": "10Gi"}}},
            "status": {"phase": phase, "capacity": {"storage": "10Gi"}}}


def whole_arguments(shares, users):
    """The server's arguments as earlier releases wrote them."""
    args = ["-r"]
    for row in shares:
        args += ["-s", f"{row['name']};/shares/{row['name']};yes;no;no;{row['user']}"]
    for user, text in users.items():
        args += ["-u", f"{user};{text}"]
    return args


def earlier(shares, users, name="homestead-smb", **meta):
    """A server as earlier releases wrote it."""
    return {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": name, "namespace": "lab", **meta},
            "spec": {"replicas": 1, "revisionHistoryLimit": 10, "selector": {"matchLabels": {"app": name}},
                     "template": {"metadata": {"labels": {"app": name}}, "spec": {
                         "containers": [{"name": name, "image": IMAGE, "args": whole_arguments(shares, users),
                                         "volumeMounts": [{"name": "v", "mountPath": f"/shares/{row['name']}",
                                                           "subPath": row["name"]} for row in shares]}],
                         "volumes": [{"name": "v", "persistentVolumeClaim": {"claimName": "data"}}]}}}}


def container(deployment):
    return deployment["spec"]["template"]["spec"]["containers"][0]


def started_with(kube):
    """The arguments a server started now gets. As the kubelet does: every
    variable needs its Secret key, and $(NAME) is filled in once."""
    box, env = container(kube.object(DEPLOYMENT)), {}
    for item in box.get("env") or []:
        ref = (item.get("valueFrom") or {}).get("secretKeyRef")
        if ref:
            data = (kube.object(f"/api/v1/namespaces/lab/secrets/{ref['name']}") or {}).get("data") or {}
            if ref["key"] not in data:
                raise AssertionError(f"the server cannot start: no {ref['key']} in {ref['name']}")
            env[item["name"]] = base64.b64decode(data[ref["key"]]).decode()
        else:
            env[item["name"]] = item.get("value", "")
    return [re.sub(r"\$(\$|\(([^)]*)\))", lambda m: "$" if m[1] == "$" else env.get(m[2], m[0]), arg)
            for arg in box["args"]]


def logins(kube):
    """{user: password} the server signs in. Each login has to be plain
    letters and digits, with \\0ooo for every other byte."""
    args, found = started_with(kube), {}
    for flag, value in zip(args, args[1:]):
        if flag != "-u":
            continue
        user, text, *_ = value.split(";")
        if not re.fullmatch(r"(?:[A-Za-z0-9_.-]|\\0[0-3][0-7]{2})*", text):
            raise AssertionError(f"{text!r} does not reach the server as it is")
        found[user] = re.sub(rb"\\0(\d{3})", lambda m: bytes([int(m[1], 8)]), text.encode()).decode()
    return found


class Case(unittest.TestCase):
    def setUp(self):
        keep_bound(self, SHARES, SHARES.NAMES)
        keep_bound(self, SERVERS)
        # A write asks who is signed in, which keeps the account store read.
        self.enterContext(mock.patch.dict(AUTH._store_cache, {"at": 0, "data": None}, clear=True))
        self.enterContext(mock.patch.object(SHARES.LOGINS, "_UNUSED_SINCE", {}, create=True)
                          if hasattr(SHARES, "LOGINS") else mock.MagicMock())
        # Growing a volume asks the jobs, which are in a file here.
        self.enterContext(mock.patch.object(OPS, "DATA_DIR", self.enterContext(tempfile.TemporaryDirectory())))
        # The server here is ready unless a test says otherwise.
        self.ready = self.enterContext(mock.patch.object(SHARES, "_samba_ready", return_value=True))
        self.enterContext(mock.patch.object(SHARES, "_samba_blocker", return_value=""))
        self.enterContext(mock.patch.object(SHARES.RECOVERY, "observe", return_value=({}, "")))

    def does_not_start(self):
        """The server serves until the next write of it, which never becomes ready."""
        self.enterContext(mock.patch.object(SHARES, "NOT_STARTED", {}, create=True))
        self.enterContext(mock.patch.object(SHARES, "ROLLOUT_TIMEOUT", 0))

    def cluster(self, *objects):
        kube = self.enterContext(Kube(*objects))
        self.bind()
        self.enterContext(mock.patch.object(SHARES, "install", SERVERS.install_samba))
        return kube

    @staticmethod
    def bind(send=None):
        SHARES.bind(K.kget, send or K.send, lambda *a, **k: None, "lab", {})
        SERVERS.bind(K.kget, send or K.send, lambda cfg: (None, None), "lab", {})

    def existing(self, password="pw-ada", running=None, **meta):
        """Two shares of one user, as an earlier release left them."""
        shares = rows("media", "photos")
        return self.cluster(
            config(shares), claim(), earlier(shares, {"ada": running or password}, **meta),
            secret({name: ("ada", password) for name in ("media", "photos", "user:ada")}),
            {"apiVersion": "storage.k8s.io/v1", "kind": "StorageClass", "metadata": {"name": "grows"},
             "allowVolumeExpansion": True})

    def check(self, at=None, **options):
        """One background check, at a time of its own when at is given."""
        if at is None:
            return SHARES.reconcile_samba(IMAGE, **options)["state"]
        with mock.patch.object(SHARES.time, "time", return_value=at):
            return SHARES.reconcile_samba(IMAGE, **options)["state"]

    def settle(self):
        for _ in range(3):
            if self.check() == "current":
                return
        self.fail("the server is changed at every check")

    @staticmethod
    def stored(kube):
        """Every password and login the two Secrets hold, as text."""
        return [base64.b64decode(value).decode() for path in (SECRET, LOGINS)
                for value in ((kube.object(path) or {}).get("data") or {}).values()]


class ChangeOverTests(Case):
    def test_an_existing_server_keeps_every_share_user_and_password_and_restarts_once(self):
        kube = self.existing()
        before = container(kube.object(DEPLOYMENT))
        self.assertEqual("repaired", self.check())
        after = kube.object(DEPLOYMENT)
        self.assertNotIn("pw-ada", json.dumps(after))
        self.assertEqual({"ada": "pw-ada"}, logins(kube))
        self.assertEqual(sorted(m["mountPath"] for m in before["volumeMounts"]),
                         sorted(m["mountPath"] for m in container(after)["volumeMounts"]))
        self.assertEqual([{"user": "ada", "has_password": True, "shares": ["media", "photos"]}], SHARES.list_users())
        self.assertEqual("current", self.check())
        self.assertEqual(after["spec"], kube.object(DEPLOYMENT)["spec"])

    def test_a_server_with_no_saved_records_keeps_its_shares_and_passwords(self):
        kube = self.cluster(claim(), earlier(rows("media"), {"ada": "pw-ada"}))
        self.settle()
        self.assertEqual(["media"], [row["name"] for row in SHARES.list_shares()])
        self.assertEqual({"ada": "pw-ada"}, logins(kube))
        self.assertNotIn("pw-ada", json.dumps(kube.object(DEPLOYMENT)))

    def test_an_older_samba_workload_is_renamed_with_its_users(self):
        kube = self.cluster(claim(), earlier(rows("media"), {"ada": "pw-ada"}, name="samba"),
                            {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "samba", "namespace": "lab"},
                             "spec": {"type": "ClusterIP", "ports": [{"port": 445}], "selector": {"app": "samba"}}})
        status = {"readyReplicas": 1, "updatedReplicas": 1, "observedGeneration": 99}
        kube.react("PATCH", DEPLOYMENT, lambda *_: kube.add({**kube.object(DEPLOYMENT), "status": status}))
        SERVERS.install_samba()
        self.assertIsNone(kube.object(LEGACY))
        self.assertEqual({"ada": "pw-ada"}, logins(kube))
        self.assertNotIn("pw-ada", json.dumps(kube.object(DEPLOYMENT)))

    def test_the_settings_kubectl_applied_are_not_kept_beside_the_server(self):
        kube = self.existing(annotations={LAST_APPLIED: "{}", "note": "kept"})
        self.settle()
        notes = kube.object(DEPLOYMENT)["metadata"]["annotations"]
        self.assertNotIn(LAST_APPLIED, notes)
        self.assertEqual("kept", notes["note"])

    def test_the_server_keeps_no_earlier_replicasets(self):
        kube = self.existing()
        self.settle()
        self.assertEqual(0, kube.object(DEPLOYMENT)["spec"]["revisionHistoryLimit"])

    def test_several_users_each_keep_their_own_password(self):
        shares = rows("media") + rows("backup", user="bob")
        kube = self.cluster(config(shares), claim(), earlier(shares, {"ada": "pw-ada", "bob": "pw-bob"}),
                            secret({"media": ("ada", "pw-ada"), "backup": ("bob", "pw-bob")}))
        self.settle()
        self.assertEqual({"ada": "pw-ada", "bob": "pw-bob"}, logins(kube))
        SHARES.delete_share("backup")
        self.assertEqual({"ada": "pw-ada"}, logins(kube))

    def test_the_server_is_reported_in_step_after_the_change(self):
        self.existing()
        self.settle()
        with mock.patch.object(SERVERS, "SAMBA_IMAGE", IMAGE):
            state = SERVERS.samba_state()
        self.assertTrue(state["in_sync"], state)
        self.assertEqual(["media", "photos"], state["served_shares"])

    def test_a_private_share_with_no_entry_of_its_own_uses_its_users_password(self):
        kube = self.existing()
        self.settle()
        saved = kube.object(SECRET)
        saved["data"] = secret({"media": ("ada", "pw-ada"), "user:ada": ("ada", "pw-ada")})["data"]
        K.send("PUT", SECRET, saved)
        self.settle()
        self.assertEqual({"ada": "pw-ada"}, logins(kube))
        self.assertTrue(all(row["has_password"] for row in SHARES.list_shares()))


class PasswordTests(Case):
    def test_a_password_reaches_the_server_exactly_as_typed(self):
        kube = self.existing()
        for password in AS_TYPED:
            with self.subTest(password=password):
                SHARES.save_user("ada", password, "password")
                self.assertEqual({"ada": password}, logins(kube))
                self.assertEqual(password, SHARES.account_password(SHARES._state()[1], "ada"))
                self.assertEqual("current", self.check())

    def test_a_new_password_starts_the_server_again(self):
        kube = self.existing()
        self.settle()
        before = container(kube.object(DEPLOYMENT))
        SHARES.save_user("ada", "pw-new", "password")
        self.assertNotEqual(before["env"], container(kube.object(DEPLOYMENT))["env"])
        self.assertEqual({"ada": "pw-new"}, logins(kube))

    def test_the_name_of_a_login_says_nothing_about_the_password(self):
        found = []
        for _ in range(2):
            with Kube(config(rows("media")), claim(), earlier(rows("media"), {"ada": "pw-ada"}),
                      secret({"media": ("ada", "pw-ada")})) as kube:
                self.bind()
                SHARES.reconcile_samba(IMAGE)
                found.append(next(item["valueFrom"]["secretKeyRef"]["key"] for item in
                                  container(kube.object(DEPLOYMENT))["env"] if "valueFrom" in item))
        self.assertNotEqual(*found)

    def test_saving_a_share_with_the_same_access_leaves_the_server_alone(self):
        kube = self.existing()
        self.settle()
        running, saved = kube.object(DEPLOYMENT)["spec"], kube.object(LOGINS)["data"]
        for size in (10, 20):
            with self.subTest(size=size):
                self.assertFalse(SHARES.edit_share("media", size, "ada", "", False)["deployment_updated"])
                self.assertEqual("current", self.check())
                self.assertEqual(running, kube.object(DEPLOYMENT)["spec"])
                self.assertEqual(saved, kube.object(LOGINS)["data"])

    def test_a_share_added_for_a_user_keeps_that_users_login(self):
        kube = self.existing()
        self.settle()
        saved = kube.object(LOGINS)["data"]
        SHARES.create_share("music", 0, "ada", "", False, pvc="data", sub_path="music", account_mode="existing")
        self.assertEqual(saved, kube.object(LOGINS)["data"])
        self.assertEqual({"ada": "pw-ada"}, logins(kube))


class EscapedTextTests(Case):
    """A server set up by hand, with its password written escaped."""
    ESCAPED = {r"a\$b": "a$b", r"a\"b": 'a"b', r"a\`b": "a`b", r"a\\\\b": "a\\b", r"\$a b\\\\\$": "$a b\\$"}
    # One character left as it is, or one that may be read otherwise: the text means what it says.
    NOT_CERTAIN = (r"a\$b$c", r"a\\b", r"a\nb", r"a\$b  c", r"a\$*", r"a\$(USERID)", "a\\$\tb")

    def test_a_login_that_works_goes_on_working(self):
        for text, password in self.ESCAPED.items():
            with self.subTest(text=text):
                kube = self.existing(text)
                self.settle()
                self.assertEqual({"ada": password}, logins(kube))

    def test_so_it_does_for_a_server_with_no_saved_records(self):
        kube = self.cluster(claim(), earlier(rows("media"), {"ada": r"a\$b"}))
        self.settle()
        self.assertEqual({"ada": "a$b"}, logins(kube))

    def test_any_other_text_means_what_it_says(self):
        for text in self.NOT_CERTAIN:
            with self.subTest(text=text):
                kube = self.existing(text)
                self.settle()
                self.assertEqual({"ada": text}, logins(kube))

    def test_a_saved_text_the_server_does_not_run_with_means_what_it_says(self):
        kube = self.existing(r"a\$b", running="pw-ada")
        self.settle()
        self.assertEqual({"ada": r"a\$b"}, logins(kube))

    def test_a_password_set_later_means_what_it_says(self):
        kube = self.existing(r"a\$b")
        self.settle()
        for text in ("pw-new", r"x\$y", r"a\$b"):
            with self.subTest(text=text):
                SHARES.save_user("ada", text, "password")
                self.assertEqual({"ada": text}, logins(kube))
                self.assertEqual("current", self.check())

    def test_a_password_set_as_the_first_change_means_what_it_says(self):
        for text in (r"x\$y", r"a\$b"):
            with self.subTest(text=text):
                kube = self.existing(r"a\$b")
                SHARES.save_user("ada", text, "password")
                self.assertEqual({"ada": text}, logins(kube))
                self.assertEqual("current", self.check())

    def test_it_goes_on_meaning_that_when_other_settings_change(self):
        kube = self.existing(r"a\$b")
        self.settle()
        SHARES.edit_share("media", 10, "ada", "", False, read_only=True)
        SHARES.create_share("music", 0, "ada", "", False, pvc="data", sub_path="music", account_mode="existing")
        self.assertEqual({"ada": "a$b"}, logins(kube))
        self.assertEqual("current", self.check())

    def test_a_password_set_later_is_not_taken_for_an_escaped_one_after_an_older_release(self):
        kube = self.existing()
        self.settle()
        SHARES.save_user("ada", r"x\$y", "password")
        older_release_ran(kube, {"ada": r"x\$y"})
        self.settle()
        self.assertEqual({"ada": r"x\$y"}, logins(kube))

    def test_a_login_kept_once_is_kept_after_an_older_release(self):
        kube = self.existing(r"a\$b")
        self.settle()
        older_release_ran(kube, {"ada": r"a\$b"})
        self.settle()
        self.assertEqual({"ada": "a$b"}, logins(kube))

    def test_a_login_kept_once_is_kept_when_the_servers_copy_is_gone(self):
        kube = self.existing(r"a\$b")
        self.settle()
        K.send("DELETE", LOGINS)
        self.settle()
        self.assertEqual({"ada": "a$b"}, logins(kube))

    def test_a_login_kept_once_is_kept_on_a_cluster_rebuilt_from_the_config_backup(self):
        kube = self.existing(r"a\$b")
        self.settle()
        backup = {path: kube.object(path) for path in (MAP, SECRET)}
        server = kube.object(DEPLOYMENT)
        rebuilt = self.cluster(*backup.values(), claim(), server)
        self.settle()
        self.assertEqual({"ada": "a$b"}, logins(rebuilt))

    def test_a_login_kept_once_is_kept_after_an_older_release_when_the_servers_copy_is_gone(self):
        kube = self.existing(r"a\$b")
        self.settle()
        older_release_ran(kube, {"ada": r"a\$b"})
        self.settle()
        K.send("DELETE", LOGINS)
        self.settle()
        self.assertEqual({"ada": "a$b"}, logins(kube))

    def test_a_kept_login_stays_with_an_entry_left_from_an_earlier_share(self):
        kube = self.cluster(
            config(rows("media")), claim(), earlier(rows("media"), {"ada": r"a\$b"}),
            secret({"removed": ("ada", "pw-older"), "media": ("ada", r"a\$b")}))
        self.assertEqual("repaired", self.check(900))
        for at in (1000, 1600, 1700, 2400):
            self.assertEqual("current", self.check(at), at)
        self.assertEqual({"ada": "a$b"}, logins(kube))

    def test_the_other_fields_of_a_login_set_up_by_hand_stay(self):
        kube = self.existing("pw-ada;1005")
        self.settle()
        self.assertEqual({"ada": "pw-ada"}, logins(kube))
        self.assertIn("ada;pw-ada;1005", started_with(kube))


def older_release_ran(kube, users):
    """What the release before this one leaves when it runs again for a while:
    whole arguments, the variables it does not know, and plain saved entries."""
    server = kube.object(DEPLOYMENT)
    container(server)["args"] = whole_arguments(rows("media", "photos"), users)
    kube.add(server)
    saved = kube.object(SECRET)
    saved["data"] = secret({name: (user, text) for user, text in users.items()
                            for name in ("media", "photos", f"user:{user}")})["data"]
    kube.add(saved)


class OlderReleaseAndRestoreTests(Case):
    def test_a_server_of_an_older_release_still_starts_after_an_older_backup_is_restored(self):
        kube = self.existing()
        self.settle()
        older_release_ran(kube, {"ada": "pw-ada"})
        restored = kube.object(SECRET)
        restored["data"] = secret({"media": ("ada", "pw-ada"), "photos": ("ada", "pw-ada")})["data"]
        K.send("PUT", SECRET, restored)
        self.assertEqual({"ada": "pw-ada"}, logins(kube))

    def test_passwords_put_back_from_a_config_backup_are_used(self):
        kube = self.existing()
        self.settle()
        SHARES.save_user("ada", "pw-new", "password")
        restored = kube.object(SECRET)
        restored["data"] = secret({"media": ("ada", "pw-ada"), "photos": ("ada", "pw-ada")})["data"]
        K.send("PUT", SECRET, restored)
        self.assertEqual({"ada": "pw-new"}, logins(kube), "the server can start until the next check")
        self.settle()
        self.assertEqual({"ada": "pw-ada"}, logins(kube))

    def test_a_share_saved_without_a_password_entry_gets_its_account_password_saved(self):
        shares = rows("media", "photos")
        kube = self.cluster(config(shares), claim(), earlier(shares, {"ada": "pw-ada"}),
                            secret({"media": ("ada", "pw-ada"), "user:ada": ("ada", "pw-ada")}))
        self.settle()
        saved = json.loads(base64.b64decode(kube.object(SECRET)["data"]["credentials.json"]))
        self.assertEqual("pw-ada", saved["photos"]["password"], "an older release reads each share's own entry")

    def test_the_config_backup_holds_the_saved_passwords_and_not_the_servers_copy(self):
        import homestead_config_parts as PARTS
        part = next(p for p in PARTS.parts("lab", "lab", "homestead-settings") if p["id"] == "shares")
        names = [name for _, _, name in part["objects"]]
        self.assertIn(SHARES.SECRET(), names)
        self.assertNotIn(SHARES.LOGIN_SECRET(), names)


class EarlierLoginTests(Case):
    """An earlier login goes once no server can start with it any more."""

    def keys(self, kube):
        return {name for name in kube.object(LOGINS)["data"] if name.startswith("login.")}

    def test_it_goes_after_the_new_server_has_served_for_ten_minutes(self):
        kube = self.existing()
        self.settle()
        SHARES.save_user("ada", "pw-new", "password")
        for at in (1000, 1060, 1599):
            self.assertEqual("current", self.check(at))
            self.assertEqual(2, len(self.keys(kube)), at)
        self.assertEqual("current", self.check(1600))
        self.assertFalse([text for text in self.stored(kube) if "pw-ada" in text])
        self.assertEqual({"ada": "pw-new"}, logins(kube))

    def test_nothing_of_an_earlier_password_stays_when_its_text_was_an_escaped_one(self):
        kube = self.existing(r"a\$b")
        self.settle()
        SHARES.save_user("ada", "pw-new", "password")
        self.check(1000)
        self.check(1600)
        self.assertEqual({"ada": "pw-new"}, logins(kube))
        self.assertEqual(1, len(kube.object(LOGINS)["data"]))

    def test_the_ten_minutes_start_again_when_the_server_stops_serving(self):
        kube = self.existing()
        self.settle()
        SHARES.save_user("ada", "pw-new", "password")
        self.check(1000)
        self.ready.return_value = False
        self.check(1500)
        self.ready.return_value = True
        for at in (1700, 2299):
            self.check(at)
            self.assertEqual(2, len(self.keys(kube)), at)
        self.check(2300)
        self.assertEqual(1, len(self.keys(kube)))

    def test_a_removed_users_password_goes_too(self):
        kube = self.existing()
        SHARES.save_user("bob", "pw-bob")
        SHARES.create_share("music", 0, "bob", "", False, pvc="data", sub_path="music")
        SHARES.delete_share("music")
        SHARES.delete_user("bob")
        self.check(1000)
        self.check(1600)
        self.assertFalse([text for text in self.stored(kube) if "pw-bob" in text])

    def test_a_login_written_meanwhile_by_another_copy_is_kept(self):
        """The clean-up read the Secret before the other copy wrote to it."""
        kube = self.existing()
        self.settle()
        SHARES.save_user("ada", "pw-new", "password")
        self.check(1000)

        def send(method, path, body=None, **options):
            if method == "PUT" and path == LOGINS:
                self.bind()
                other = kube.object(LOGINS)
                other["data"]["login.0123.bob"] = encoded("pw-bob")
                K.send("PUT", LOGINS, other)
            return K.send(method, path, body, **options)
        self.bind(send)
        self.check(1600)
        self.assertIn("login.0123.bob", kube.object(LOGINS)["data"])


class RetryTests(Case):
    """The background check, after a change that did not start was put back at 1000."""

    def setUp(self):
        super().setUp()
        self.kube = self.existing()
        self.does_not_start()
        with self.assertRaisesRegex(ValueError, "previous shares were restored"):
            self.check(1000)
        self.enterContext(mock.patch.object(SHARES, "ROLLOUT_TIMEOUT", 45))
        self.before = self.kube.object(DEPLOYMENT)

    def waits(self, at):
        with self.assertRaisesRegex(ValueError, "previous server is kept"):
            self.check(at)
        self.assertEqual(self.before["spec"], self.kube.object(DEPLOYMENT)["spec"], f"the server is not interrupted at {at}")

    def test_shares_that_are_served_are_interrupted_at_most_once_an_hour(self):
        for at in (1060, 1120, 4599):
            self.waits(at)
        self.assertEqual("repaired", self.check(4600))

    def test_the_server_from_before_gets_its_time_to_start(self):
        self.ready.return_value = False
        for at in (1060, 1299):
            self.waits(at)
        self.ready.return_value = True      # it serves again after four and a half minutes
        self.waits(1301)

    def test_a_server_that_stays_down_after_that_is_repaired_at_once(self):
        self.ready.return_value = False
        self.waits(1060)
        self.assertEqual("repaired", self.check(1300))

    def test_repair_tries_at_once(self):
        self.assertEqual("repaired", self.check(1060, retry_recovery=True))

    def test_other_settings_are_not_held_up(self):
        SHARES.edit_share("media", 10, "ada", "pw-new", False)
        self.assertEqual("current", self.check(1060))
        self.assertEqual({"ada": "pw-new"}, logins(self.kube))

    def test_a_volume_that_stops_answering_is_still_counted_while_waiting(self):
        self.enterContext(mock.patch.object(SHARES.RECOVERY, "observe", return_value=({"data": ("unavailable", "gone")}, "")))
        for at in (1060, 1100):
            self.waits(at)
        self.assertIn("data", SHARES.RECOVERY.read(self.kube.object(DEPLOYMENT)).get("pending", {}))
        self.assertEqual("repaired", self.check(1120), "a minute on, its shares are left out: another change")
        self.assertIn("data", SHARES.RECOVERY.read(self.kube.object(DEPLOYMENT))["suspended"])

    def test_waiting_adds_no_logins(self):
        saved = self.kube.object(LOGINS)["data"]
        for at in (1060, 1120):
            self.waits(at)
        self.assertEqual(saved, self.kube.object(LOGINS)["data"])


class FailedChangeTests(Case):
    def two_copies(self, during):
        """during() runs, as another copy of Homestead would, right after each
        write of the server."""
        def send(method, path, body=None, **options):
            answer = K.send(method, path, body, **options)
            if method == "PUT" and path == DEPLOYMENT:
                self.bind()
                try:
                    during()
                finally:
                    self.bind(send)
            return answer
        self.bind(send)

    def test_a_change_over_that_does_not_start_puts_the_old_server_back(self):
        kube = self.existing()
        before = kube.object(DEPLOYMENT)
        self.does_not_start()
        with self.assertRaisesRegex(ValueError, "previous shares were restored"):
            self.check()
        self.assertEqual(before["spec"], kube.object(DEPLOYMENT)["spec"])
        self.assertEqual("pw-ada", SHARES.account_password(SHARES._state()[1], "ada"))

    def test_the_server_can_start_at_every_step_of_a_password_change_that_is_put_back(self):
        kube = self.existing()
        self.settle()
        before, saved, steps = kube.object(DEPLOYMENT), kube.object(SECRET)["data"], []
        self.does_not_start()
        self.two_copies(lambda: steps.append(logins(kube)))
        with self.assertRaisesRegex(ValueError, "previous shares were restored"):
            SHARES.save_user("ada", "pw-new", "password")
        self.assertEqual([{"ada": "pw-new"}, {"ada": "pw-ada"}], steps)
        self.assertEqual(before["spec"], kube.object(DEPLOYMENT)["spec"])
        self.assertEqual(saved, kube.object(SECRET)["data"])

    def put_back_with_two_copies(self, kube, change):
        """change() is put back, and another copy makes its checks meanwhile."""
        before, saved = kube.object(DEPLOYMENT), kube.object(SECRET)["data"]
        for serving in (False, True):
            with self.subTest(serving_at_the_other_copys_check=serving):
                self.does_not_start()
                done = []

                def other_copy():
                    if not done:
                        done.append(True)
                        self.ready.return_value = serving
                        for at in (1000, 1045):
                            self.check(at)
                        self.ready.return_value = True
                self.two_copies(other_copy)
                with self.assertRaisesRegex(ValueError, "previous shares were restored"):
                    change()
                self.assertEqual({"ada": "pw-ada"}, logins(kube), "the server put back can start")
                self.assertEqual(before["spec"], kube.object(DEPLOYMENT)["spec"])
                self.assertEqual(saved, kube.object(SECRET)["data"])

    def test_a_share_whose_volume_does_not_mount_leaves_the_others_served_with_two_copies(self):
        kube = self.existing()
        self.settle()
        kube.add(claim("stuck"))
        self.put_back_with_two_copies(kube, lambda: SHARES.create_share(
            "music", 0, "bob", "pw-bob", False, pvc="stuck"))

    def test_a_password_change_that_is_put_back_leaves_the_shares_served_with_two_copies(self):
        kube = self.existing()
        self.settle()
        self.put_back_with_two_copies(kube, lambda: SHARES.save_user("ada", "pw-new", "password"))

    def test_a_password_changed_on_another_copy_during_a_check_stays(self):
        kube = self.existing()
        self.settle()
        done = []

        def observe(*args, **kwargs):
            if not done:    # the check has read the saved passwords; another copy now changes one
                done.append(True)
                SHARES.save_user("ada", "pw-new", "password")
            return {}, ""
        with mock.patch.object(SHARES.RECOVERY, "observe", side_effect=observe):
            self.check()
        self.assertTrue(done)
        saved = json.loads(base64.b64decode(kube.object(SECRET)["data"]["credentials.json"]))
        self.assertEqual("pw-new", saved["user:ada"]["password"])
        self.settle()
        self.assertEqual({"ada": "pw-new"}, logins(kube))

    def test_a_change_refused_because_the_server_changed_elsewhere_is_not_held(self):
        kube = self.existing()
        earlier_template = kube.object(DEPLOYMENT)["spec"]["template"]
        self.does_not_start()
        done = []

        def elsewhere():
            if not done:    # another copy (an earlier release) writes the server while this change waits
                done.append(True)
                server = kube.object(DEPLOYMENT)
                server["spec"]["template"] = earlier_template
                K.send("PUT", DEPLOYMENT, server)
        self.two_copies(elsewhere)
        with self.assertRaisesRegex(ValueError, "changed elsewhere meanwhile"):
            self.check(1000)
        with self.assertRaisesRegex(ValueError, "previous shares were restored"):
            self.check(1060)

    def test_a_refused_write_changes_nothing(self):
        kube = self.existing()
        before = kube.object(DEPLOYMENT)
        kube.fail(DEPLOYMENT, 422, method="PUT")
        with self.assertRaises(Exception):
            SHARES.save_user("ada", "pw-new", "password")
        self.assertEqual(before["spec"], kube.object(DEPLOYMENT)["spec"])
        self.assertEqual("pw-ada", SHARES.account_password(SHARES._state()[1], "ada"))

    def test_the_server_is_not_written_when_its_logins_cannot_be(self):
        kube = self.existing()
        before = kube.object(DEPLOYMENT)
        kube.fail("/api/v1/namespaces/lab/secrets", 500, method="POST")
        with self.assertRaises(Exception):
            self.check()
        self.assertEqual(before, kube.object(DEPLOYMENT))


if __name__ == "__main__":
    unittest.main()
