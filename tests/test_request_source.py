"""What limits count a request by, and what is shown of where it came from."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from signin_harness import ADDR, AUTH, Browser, SignIn
import homestead_api_keys as KEYS
import homestead_cfaccess as CFACCESS
import homestead_request_source as SOURCE

WRONG = "incorrect username or password"


class ThroughAccess(SignIn):
    """Cloudflare Access is set up; the token's claims are what it signed."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(CFACCESS, "TEAM", "https://team.example.com"))
        self.enterContext(mock.patch.object(CFACCESS, "AUDIENCES", {"aud"}))
        self.claims = {"email": "Ada@example.com"}
        self.enterContext(mock.patch.object(CFACCESS, "verify", lambda token: dict(self.claims)))

    def browser(self, reported, peer=ADDR):
        return Browser(peer, **{"Cf-Connecting-Ip": reported, "Cf-Ray": "r1", "Cf-Access-Jwt-Assertion": "a.b.c"})

    def test_attempts_follow_the_person_whatever_address_is_reported(self):
        errors = [self.wrong(self.browser(f"203.0.113.{n}"), 1, user=f"name-{n}")[0] for n in range(9)]
        self.assertEqual([WRONG] * 8 + [AUTH.TOO_MANY], errors)
        self.assertEqual(8, self.counted("ip:access-email:ada@example.com"))

    def test_another_person_through_the_same_tunnel_is_not_held_back(self):
        self.wrong(self.browser("203.0.113.5"), 8, user="robin")
        self.claims = {"email": "robin@example.com"}
        self.assertEqual(200, self.browser("203.0.113.5").sign_in().status)

    def test_service_tokens_are_told_apart_by_their_client_id(self):
        self.claims = {"common_name": "one.access", "sub": ""}
        self.wrong(self.browser("203.0.113.5"), 8, user="robin")
        self.assertEqual(AUTH.TOO_MANY, self.browser("203.0.113.6").sign_in().body["error"])
        self.claims = {"common_name": "two.access", "sub": ""}
        self.assertEqual(200, self.browser("203.0.113.5").sign_in().status)

    def test_the_history_has_both_addresses(self):
        self.browser("203.0.113.5").sign_in()
        row = self.history()[0]
        self.assertEqual(("203.0.113.5", ADDR, "Cloudflare"), (row["ip"], row["peer"], row["via"]))
        Browser("192.0.2.9").sign_in()      # from the LAN, with Access set up
        row = self.history()[0]
        self.assertEqual(("192.0.2.9", False, ""), (row["ip"], "peer" in row, row["via"]))

    def test_a_right_key_asks_nothing_about_who_sent_it(self):
        token = KEYS.create("Bot", ["read"], 86400, [], "ada")["token"]
        with mock.patch.object(SOURCE.Address, "source", property(lambda a: self.fail("worked out"))):
            self.assertEqual("Bot", KEYS.verify(token, SOURCE.Address("203.0.113.5", ADDR, self.claims))["name"])

    def test_wrong_api_keys_follow_the_person_too(self):
        for n in range(KEYS.FAILURES_ALLOWED + 1):
            answer = self.browser(f"203.0.113.{n}").send("GET", "/api/v1/apps", Authorization="Bearer hs_x_y")
        self.assertIn("too many wrong API keys", str(answer.body))
        self.claims = {"email": "robin@example.com"}
        answer = self.browser("203.0.113.1").send("GET", "/api/v1/apps", Authorization="Bearer hs_x_y")
        self.assertNotIn("too many wrong API keys", str(answer.body))


class Identity(unittest.TestCase):
    def test_names_are_never_taken_for_an_address(self):
        cases = (({"email": " Ada@Example.com ", "sub": "s"}, "access-email:ada@example.com"),
                 ({"email": "", "common_name": "one.access"}, "access-common_name:one.access"),
                 ({"sub": "8f1"}, "access-sub:8f1"), ({"email": 7}, ""), ({}, ""), (None, ""))
        for claims, named in cases:
            with self.subTest(claims):
                self.assertEqual(named, SOURCE.identity(claims))
                self.assertEqual(named or "192.0.2.9", SOURCE.Address("203.0.113.5", "192.0.2.9", claims).source)

    def test_a_key_held_to_networks(self):
        """A reported internet address is checked as it is; for a private one the
        connection's own address counts."""
        rec = {"networks": ["10.0.0.0/8", "198.51.100.0/24", "fd00::/8"]}
        Address = SOURCE.Address
        cases = ((Address("198.51.100.7", "10.42.0.7"), True), (Address("203.0.113.5", "10.42.0.7"), False),
                 (Address("10.1.2.3", "192.0.2.9"), False), (Address("::ffff:10.1.2.3", "192.0.2.9"), False),
                 (Address("fd00::1", "192.0.2.9"), False), (Address("no address", "192.0.2.9"), False),
                 (Address("10.1.2.3"), True), ("10.1.2.3", True))
        for addr, allowed in cases:
            with self.subTest(addr=str(addr)):
                self.assertEqual(allowed, KEYS._allowed_from(rec, KEYS._network_address(addr)))


if __name__ == "__main__":
    unittest.main()
