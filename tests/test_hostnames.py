"""The hostnames Homestead answers to, and which of them it knows as its own."""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from signin_harness import ADDR, AUTH, Browser, SignIn
from rebind import keep_bound
import homestead_request_source as SOURCE

WRONG = "incorrect username or password"
SERVER = Path(__file__).resolve().parents[1] / "server"
OWN = ("192.0.2.1", "192.0.2.1:8080", "[2001:db8::1]:8080", "localhost:8080", "homestead", "homestead.lab:80",
       "homestead.lab.svc", "Homestead.lab.svc.cluster.local.", None, "")
OTHERS = ("pages.example.net", "homestead.example.net", "homestead.lab.example.net", "192.0.2.1.example.net", "x" * 300)


class Hostnames(SignIn):
    def setUp(self):
        super().setUp()
        keep_bound(self, SOURCE)
        self.allow("")

    def allow(self, text, saved=lambda: ()):
        SOURCE.bind(text, "lab", saved)


class AnyNameIsAnswered(Hostnames):
    def test_signing_in_works_under_a_name_nobody_told_homestead_about(self):
        for host in (*OWN, *OTHERS):
            with self.subTest(host=host):
                browser = Browser(host=host)
                self.assertEqual(200, browser.sign_in().status)
                self.assertEqual("ada", browser.signed_in())

    def test_attempts_under_one_use_up_nobody_elses(self):
        errors = self.wrong(Browser(host=OTHERS[0]), 9)
        self.assertEqual([WRONG] * 8 + [AUTH.TOO_MANY], errors, "limited, on its own")
        for n in range(3):
            self.wrong(Browser(f"192.0.2.{60 + n}", host=OTHERS[0]), 8)
        self.assertEqual(AUTH.TOO_MANY, Browser("192.0.2.90", host=OTHERS[0]).sign_in().body["error"])
        self.assertEqual((0, 0), (self.counted(f"ip:{ADDR}"), self.counted("user:ada")))
        self.assertEqual(200, Browser().sign_in().status)

    def test_an_address_saved_in_homestead_is_its_own(self):
        self.allow("", lambda: ("https://Homestead.example.net/", None, "http://other.example.net:8080"))
        self.assertEqual([True, True, False], [SOURCE.recognised(h) for h in (OTHERS[1], "other.example.net", OTHERS[0])])
        self.wrong(Browser(host=OTHERS[1]), 1)
        self.assertEqual(1, self.counted(f"ip:{ADDR}"))

    def test_saved_addresses_that_cannot_be_read_stop_nobody(self):
        self.allow("", mock.Mock(side_effect=OSError("no volume")))
        self.assertEqual(200, Browser(host=OTHERS[1]).sign_in().status)

    def test_the_server_saves_the_setup_guides_address_and_the_links_one(self):
        """What server.py passes: the two places an address is saved in."""
        code = ("import server, homestead_request_source as S, homestead_setup as G, homestead_fleet as F\n"
                "G.load = lambda: {'https_url': 'https://one.example.com'}\n"
                "F._load = lambda *a, **k: ({'self': 'a', 'members': [{'id': 'b', 'url': 'https://b.example.com'},"
                " {'id': 'a', 'url': 'https://two.example.com'}]}, b'')\n"
                "print([S.recognised(h) for h in ('one.example.com', 'two.example.com', 'b.example.com')])")
        run = subprocess.run([sys.executable, "-c", code], cwd=SERVER, capture_output=True, text=True, timeout=60,
                             env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual("[True, True, False]", run.stdout.strip().splitlines()[-1], run.stderr)

    def test_a_person_access_vouches_for_is_counted_by_name_under_any_hostname(self):
        addr = SOURCE.Address("203.0.113.5", ADDR, {"email": "ada@example.com"}, OTHERS[0])
        self.assertEqual((False, "access-email:ada@example.com"), (addr.elsewhere, addr.source))


class OnlyTheNamesListed(Hostnames):
    def test_others_are_refused_for_every_kind_of_request(self):
        self.allow("home.example.com")
        for host in OTHERS:
            for method, path in (("GET", "/"), ("GET", "/app.js"), ("GET", "/api/auth/state"), ("POST", "/api/auth/login"),
                                 ("POST", "/mcp"), ("GET", "/api/v1/apps"), ("DELETE", "/api/keys"), ("GET", "/c/abc/")):
                with self.subTest(host=host[:30], path=path):
                    answer = Browser(host=host).send(method, path, {})
                    self.assertEqual((421, {"error": SOURCE.REFUSED}), (answer.status, answer.body))
        self.assertEqual([], self.history())

    def test_listed_names_addresses_and_health_checks_work(self):
        self.allow(" home.example.com, https://Second.example.com:8443/ third_one.lan")
        for host in ("home.example.com", "HOME.example.com:8080", "second.example.com", "third_one.lan", *OWN):
            with self.subTest(host=host):
                self.assertEqual(200, Browser(host=host).sign_in().status)
        self.assertEqual(200, Browser(host=OTHERS[0]).send("GET", "/healthz").status)
        self.assertNotEqual(421, Browser(host=OTHERS[0]).send("GET", "/readyz").status)

    def test_a_listed_name_is_homesteads_own_for_the_limits(self):
        self.allow("home.example.com")
        self.wrong(Browser(host="home.example.com"), 1)
        self.assertEqual(1, self.counted(f"ip:{ADDR}"))

    def test_a_saved_address_is_not_let_in_by_itself(self):
        self.allow("home.example.com", lambda: ("https://saved.example.com",))
        self.assertEqual(421, Browser(host="saved.example.com").sign_in().status)

    def test_empty_means_every_name(self):
        for text in ("", "  ", ",", None):
            self.allow(text)
            self.assertFalse(SOURCE.refused(OTHERS[0], "/"))

    def test_an_entry_that_cannot_be_read_stops_homestead_with_one_line(self):
        for text, shown in (("*.example.com", "*.example.com"), ("home.example.com;b", "home.example.com;b"),
                            ("ok.example.com,-x.", "-x."), ("a\x1b[2Jb", "a?[2Jb")):
            with self.subTest(text), self.assertRaises(SystemExit) as stop:
                self.allow(text)
            self.assertEqual(f'Homestead did not start: ALLOWED_HOSTNAMES has "{shown}". It must be hostnames, '
                             "separated by commas, such as homestead.example.com.", str(stop.exception))


if __name__ == "__main__":
    unittest.main()
