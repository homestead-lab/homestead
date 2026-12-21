"""A change to the accounts that could not be saved leaves this copy of
Homestead as it was: no read here shows it, forced or not."""
import base64
import json
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from signin_harness import AUTH, Browser, SignIn, another_copy  # noqa: E402


class AFailedSave(SignIn):
    def setUp(self):
        super().setUp()
        self.admin = Browser()
        self.admin.sign_in()

    def failing(self, path, body):
        """The route's answer while the accounts Secret refuses the write."""
        self.kube.fail(self.path(), 500, method="PUT")
        answer = self.admin.send("POST", path, body)
        self.assertEqual(500, answer.status, answer.body)
        return answer

    def users(self):
        return {u["name"]: u["role"] for u in self.admin.send("GET", "/api/auth/users").body}

    def keys(self):
        return sorted(k["name"] for k in self.admin.send("GET", "/api/auth/keys").body["keys"])

    def key(self, name):
        answer = self.admin.send("POST", "/api/auth/keys", {"name": name, "scopes": ["read"], "ttl_seconds": 86400})
        self.assertEqual(200, answer.status)
        return answer.body["key"]["id"]

    def test_a_role_change(self):
        robin = Browser("192.0.2.84")
        robin.sign_in("robin")
        self.failing("/api/auth/role", {"username": "robin", "role": "operator"})
        self.assertEqual("viewer", self.users()["robin"])
        self.assertEqual("viewer", robin.send("GET", "/api/auth/state").body["role"])

    def test_a_new_account(self):
        self.failing("/api/auth/users", {"username": "sam", "password": "a-long-enough-one", "role": "viewer"})
        self.assertNotIn("sam", self.users())

    def test_removing_an_account(self):
        robin = Browser("192.0.2.85")
        robin.sign_in("robin")
        self.failing("/api/auth/users/delete", {"username": "robin"})
        self.assertIn("robin", self.users())
        self.assertEqual("robin", robin.signed_in())

    def test_a_new_api_key(self):
        self.failing("/api/auth/keys", {"name": "ha", "scopes": ["read"], "ttl_seconds": 86400})
        self.assertEqual([], self.keys())

    def test_an_api_key_change(self):
        kid = self.key("ha")
        self.failing("/api/auth/keys/edit", {"id": kid, "name": "home"})
        self.assertEqual(["ha"], self.keys())

    def test_revoking_an_api_key(self):
        kid = self.key("ha")
        self.failing("/api/auth/keys/revoke", {"id": kid})
        self.assertEqual(["ha"], self.keys())


class TheSigningKey(SignIn):
    """Made the first time it is needed. It has no route of its own: the node
    probes and the smart helper ask for it (smart_signing_key)."""

    def test_a_key_that_was_not_saved_is_not_used(self):
        data = AUTH._load(force=True)
        secret = self.kube.object(self.path())
        stored = {k: v for k, v in data.items() if k not in ("_rv", "signing_key")}
        secret["data"]["store.json"] = base64.b64encode(json.dumps(stored).encode()).decode()
        self.kube.add(secret)
        self.fresh_copy()
        self.kube.fail(self.path(), 500, method="PUT")
        with self.assertRaises(urllib.error.HTTPError):
            AUTH.smart_signing_key()
        mine = AUTH.smart_signing_key()
        self.assertEqual(mine, another_copy().smart_signing_key(), "both copies sign with the key that was saved")


if __name__ == "__main__":
    unittest.main()
