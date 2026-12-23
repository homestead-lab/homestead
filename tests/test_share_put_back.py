"""A share change that does not start puts the SMB server's earlier settings
back, so the shares that worked keep working. With two copies of Homestead, the
other copy can save a share change while this one waits for its own to start.
The put-back then must not write over that change: it writes nothing and says
so. When nothing else changed, it puts back as before, also past an annotation
the leader writes meanwhile."""
import base64
import json
import os
import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.environ.get("HOMESTEAD_TEST_SERVER_DIR", str(Path(__file__).resolve().parents[1] / "server")))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_auth as AUTH
import homestead_kube as K
import homestead_shares as SHARES
from fakes.kube import Kube
from rebind import keep_bound

DEPLOYMENT = "/apis/apps/v1/namespaces/lab/deployments/homestead-smb"
MAP = "/api/v1/namespaces/lab/configmaps/homestead-shares"
SECRET = "/api/v1/namespaces/lab/secrets/homestead-share-credentials"
ROWS = [{"name": "photos", "pvc": "photos-data", "path": "/shares/photos", "size_gb": 10,
         "user": "ada", "public": False, "read_only": False}]


def encoded(value):
    return base64.b64encode(json.dumps(value).encode()).decode()


def objects():
    credentials = {"photos": {"user": "ada", "password": "pw-old"},
                   "user:ada": {"user": "ada", "password": "pw-old"}}
    return (
        {"apiVersion": "v1", "kind": "ConfigMap",
         "metadata": {"name": "homestead-shares", "namespace": "lab"},
         "data": {"shares.json": json.dumps(ROWS)}},
        {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
         "metadata": {"name": "homestead-share-credentials", "namespace": "lab"},
         "data": {"credentials.json": encoded(credentials)}},
        {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
         "metadata": {"name": "photos-data", "namespace": "lab"},
         "spec": {"accessModes": ["ReadWriteMany"], "resources": {"requests": {"storage": "10Gi"}}},
         "status": {"phase": "Bound", "capacity": {"storage": "10Gi"}}},
        {"apiVersion": "apps/v1", "kind": "Deployment",
         "metadata": {"name": "homestead-smb", "namespace": "lab", "generation": 1},
         "spec": {"replicas": 1, "template": {"metadata": {"labels": {"app": "homestead-smb"}}, "spec": {
             "containers": [{"name": "homestead-smb", "image": "example.com/smb:1", "args": []}]}}}},
    )


def container(deployment):
    return deployment["spec"]["template"]["spec"]["containers"][0]


def served_password(deployment, user):
    """The password the server signs this user in with: its login, from the
    Secret its arguments name, with each \\0ooo turned back into its byte."""
    args = container(deployment)["args"]
    text = next(args[i + 1].split(";", 1)[1] for i, arg in enumerate(args)
                if arg == "-u" and args[i + 1].startswith(user + ";"))
    named = re.fullmatch(r"\$\((\w+)\)", text)
    if named:
        ref = next(item["valueFrom"]["secretKeyRef"] for item in container(deployment)["env"]
                   if item["name"] == named[1])
        data = K.kget(f"/api/v1/namespaces/lab/secrets/{ref['name']}")["data"]
        text = base64.b64decode(data[ref["key"]]).decode()
    return re.sub(rb"\\0(\d{3})", lambda m: bytes([int(m[1], 8)]), text.encode()).decode()


def saved_password(kube, user):
    return json.loads(base64.b64decode(kube.object(SECRET)["data"]["credentials.json"]))["user:" + user]["password"]


class Clock:
    """The module's clock: sleeping moves it on, so the 45 s wait takes no real time."""
    def __init__(self):
        self.now = 1_000_000.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def __getattr__(self, name):
        return getattr(time, name)


BLOCKER = "0/3 nodes are available: 3 Insufficient memory. Preemption is not helpful for scheduling."


class PutBackTests(unittest.TestCase):
    def setUp(self):
        keep_bound(self, SHARES, SHARES.NAMES)
        # The change note of each write reads the account store: keep it as it was.
        self.enterContext(mock.patch.dict(AUTH._store_cache))
        self.kube = self.enterContext(Kube(*objects()))
        SHARES.bind(K.kget, K.send, lambda *a, **k: None, "lab", {})
        # Bring the server to what the saved settings say, as a running one is.
        with mock.patch.object(SHARES, "_samba_ready", return_value=False):
            SHARES.apply_samba(*SHARES._state()[:2])
        self.enterContext(mock.patch.object(SHARES, "time", Clock()))
        self.blocker = self.enterContext(mock.patch.object(SHARES, "_samba_blocker", return_value=""))
        self.ready = self.enterContext(mock.patch.object(SHARES, "_samba_ready"))

    def change_password_while(self, meanwhile):
        """Copy A changes ada's password and its SMB pod never starts. meanwhile()
        runs once, while A waits: Samba was serving before A's change."""
        calls = []

        def ready():
            calls.append(1)
            if len(calls) == 2:
                meanwhile()
            return len(calls) == 1
        self.ready.side_effect = ready
        with self.assertRaises((ValueError, RuntimeError)) as caught:
            SHARES.save_user("ada", "pw-new", "password")
        return str(caught.exception)

    def other_copy_makes_photos_read_only(self):
        # Copy B: its own pod is not serving yet, so it does not wait, and says the share was updated.
        self.ready.side_effect, self.ready.return_value = None, False
        self.other = SHARES.edit_share("photos", 10, "ada", "", False, read_only=True)["message"]

    def test_a_change_saved_meanwhile_on_another_copy_is_not_written_over(self):
        self.blocker.return_value = BLOCKER
        message = self.change_password_while(self.other_copy_makes_photos_read_only)

        self.assertEqual("Share photos updated. Samba is restarting.", self.other)
        live = self.kube.object(DEPLOYMENT)
        self.assertEqual([True], [mount.get("readOnly", False) for mount in container(live)["volumeMounts"]],
                         "the share copy B made read-only is served read-only")
        saved = json.loads(self.kube.object(MAP)["data"]["shares.json"])
        self.assertEqual([True], [row["read_only"] for row in saved])
        # What is saved is what is served: nothing was put back over B's change.
        self.assertEqual(saved_password(self.kube, "ada"), served_password(live, "ada"))
        # Cause first, then the way out, then what Kubernetes said, with one full stop.
        self.assertEqual("Samba could not start with this change. The SMB server was changed elsewhere meanwhile, "
                         "so the previous shares were not put back. Open the shares again and check them. "
                         "Kubernetes said: " + BLOCKER, message)

    def test_with_nothing_changed_meanwhile_the_previous_shares_are_put_back(self):
        before = self.kube.object(DEPLOYMENT)

        message = self.change_password_while(lambda: None)

        self.assertIn("previous shares were restored", message)
        live = self.kube.object(DEPLOYMENT)
        self.assertEqual(before["spec"]["template"], live["spec"]["template"])
        self.assertEqual("pw-old", served_password(live, "ada"))
        self.assertEqual("pw-old", saved_password(self.kube, "ada"))

    def test_an_annotation_written_meanwhile_does_not_stop_the_put_back(self):
        """The leader notes shares it took offline on the Deployment itself. That
        write moves its generation as any annotation does, and changes no share."""
        before = self.kube.object(DEPLOYMENT)

        def leader_writes_a_note():
            live = self.kube.object(DEPLOYMENT)
            live["metadata"].setdefault("annotations", {})["example.com/note"] = "kept"
            K.send("PUT", DEPLOYMENT, live)
        message = self.change_password_while(leader_writes_a_note)

        self.assertIn("previous shares were restored", message)
        live = self.kube.object(DEPLOYMENT)
        self.assertEqual(before["spec"]["template"], live["spec"]["template"])
        self.assertEqual("pw-old", saved_password(self.kube, "ada"))

    def test_a_put_back_refused_once_by_a_status_write_is_made_on_a_fresh_read(self):
        # The controller can write the status while the pod fails, which moves the
        # resourceVersion: the API answers the put-back 409 once.
        before = self.kube.object(DEPLOYMENT)
        self.kube.fail(DEPLOYMENT, 409, method="PUT", skip=1)

        message = self.change_password_while(lambda: None)

        self.assertIn("previous shares were restored", message)
        self.assertEqual(before["spec"]["template"], self.kube.object(DEPLOYMENT)["spec"]["template"])

    def test_a_change_between_the_check_and_the_put_back_is_not_written_over(self):
        """Another copy writes the server after the put-back read it: the API refuses
        the put-back (409), and the fresh read shows the other change."""
        puts = []

        def other_copy_first(method, path, body):
            puts.append(1)
            if len(puts) == 2:   # copy A's put-back, after its own change
                self.ready.side_effect, self.ready.return_value = None, False
                SHARES.edit_share("photos", 10, "ada", "", False, read_only=True)
            return None
        self.kube.react("PUT", DEPLOYMENT, other_copy_first)

        message = self.change_password_while(lambda: None)

        self.assertIn("changed elsewhere meanwhile", message)
        self.assertNotIn("restored", message)
        live = self.kube.object(DEPLOYMENT)
        self.assertEqual([True], [mount.get("readOnly", False) for mount in container(live)["volumeMounts"]])
        self.assertEqual(saved_password(self.kube, "ada"), served_password(live, "ada"))


    def test_a_server_removed_meanwhile_is_not_made_again(self):
        """Nothing is put back over a removed SMB server, and this change stays saved."""
        message = self.change_password_while(lambda: self.kube.discard(DEPLOYMENT))

        self.assertIsNone(self.kube.object(DEPLOYMENT))
        self.assertFalse([path for method, path, *_ in self.kube.writes
                          if method == "POST" and "deployments" in path])
        self.assertIn("changed elsewhere meanwhile", message)
        self.assertEqual("pw-new", saved_password(self.kube, "ada"))

    def test_the_leaders_recovery_note_written_meanwhile_does_not_stop_the_put_back(self):
        """The leader's own check, on this or the other copy, finds the server as
        written and only notes what it saw: it re-sends the whole Deployment."""
        before = self.kube.object(DEPLOYMENT)
        notes = []

        def leader_checks():
            with mock.patch.object(SHARES.RECOVERY, "observe", return_value=({}, "Example warning")):
                notes.append(SHARES.reconcile_samba()["state"])
        message = self.change_password_while(leader_checks)

        self.assertEqual(["current"], notes)
        self.assertTrue([body for method, path, body, _ in self.kube.writes if method == "PUT" and path == DEPLOYMENT
                         and "Example warning" in json.dumps(body["metadata"].get("annotations") or {})],
                        "the leader wrote its note while copy A waited")
        self.assertIn("previous shares were restored", message)
        self.assertEqual(before["spec"]["template"], self.kube.object(DEPLOYMENT)["spec"]["template"])

    def test_settings_saved_meanwhile_are_kept_and_said_once(self):
        """Another writer changes the saved share list but not the server: the server
        is put back, the newer list is kept, and the answer has no doubled full stop."""
        def other_saves_the_list():
            saved = self.kube.object(MAP)
            saved["data"]["shares.json"] = json.dumps(ROWS + [dict(ROWS[0], name="music", path="/shares/music")])
            K.send("PUT", MAP, saved)
        message = self.change_password_while(other_saves_the_list)

        self.assertIn("previous shares were restored. The share settings could not be restored", message)
        self.assertNotIn("..", message)
        self.assertEqual(["photos", "music"], [row["name"] for row in json.loads(self.kube.object(MAP)["data"]["shares.json"])])


if __name__ == "__main__":
    unittest.main()
