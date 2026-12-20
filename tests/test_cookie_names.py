"""Homestead's own cookies over HTTPS and plain HTTP: the names a browser is
given, the ones read, and what releases before and linked Homesteads make of them."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from signin_harness import AUTH, PASSWORD, Browser, SignIn, token_of_the_release_before
import homestead_cookies as COOKIES
import homestead_routes as ROUTES

HOST = "__Host-homestead_session"
PLAIN = "homestead_session"


def read_by_the_release_before(header):
    """Its H._cookies: the last value of each name, names as they are."""
    out = {}
    for part in (header or "").split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            out[k] = v
    return out


def token_a_linked_homestead_reads(answer):
    """What homestead_fleet._login and homestead_move._token do, in every release."""
    cookie = answer.headers.get("Set-Cookie", "")
    return cookie.split("homestead_session=", 1)[-1].split(";", 1)[0] if cookie else ""


class OverHttps(SignIn):
    def enter(self):
        browser = Browser(tls=True)
        self.assertEqual(200, browser.sign_in().status)
        return browser

    def extend(self, browser):
        with mock.patch.object(AUTH, "REFRESH_AFTER", 2):       # every use extends the session
            return browser.send("GET", "/api/auth/preferences/dashboard")

    def test_signing_in_sets_the_name_tied_to_this_address(self):
        browser = self.enter()
        line = browser.sign_in().set_cookies[0]
        self.assertTrue(line.startswith(HOST + "="))
        self.assertIn("; Path=/; HttpOnly; SameSite=Strict; Secure", line)
        self.assertNotIn("Domain", line)
        self.assertEqual({HOST, PLAIN, "__Host-homestead_browser"}, set(browser.cookies))

    def test_it_wins_over_whatever_the_plain_name_holds(self):
        browser = self.enter()
        robin = Browser()
        robin.sign_in("robin")
        browser.cookies[PLAIN] = robin.cookies[PLAIN]
        self.assertEqual("ada", browser.signed_in())

    def test_two_values_under_the_plain_name_are_signed_out(self):
        ada, robin = Browser(), Browser()
        ada.sign_in()
        robin.sign_in("robin")
        a, r = ada.cookies[PLAIN], robin.cookies[PLAIN]
        state = lambda cookie: Browser().send("GET", "/api/auth/state", cookie=cookie).body["user"]
        self.assertEqual([None, None, "ada"], [state(f"{PLAIN}={x}; {PLAIN}={y}") for x, y in ((a, r), (r, a), (a, a))])
        browser = self.enter()
        self.assertEqual("ada", state(f"{PLAIN}={r}; {HOST}={browser.cookies[HOST]}; {PLAIN}={a}"))

    def test_a_sign_in_by_a_copy_on_the_release_before_is_kept(self):
        """It sets only the plain name, beside a __Host- one that no longer holds."""
        browser = self.enter()
        AUTH.logout_everywhere("ada")
        self.assertIsNone(browser.signed_in())
        browser.cookies[PLAIN] = token_of_the_release_before(self.store(), "ada")
        self.assertEqual("ada", browser.signed_in())
        self.extend(browser)
        self.assertEqual(({HOST}, "ada"), ({n for n in browser.cookies if "session" in n}, browser.signed_in()))

    def test_a_plain_cookie_does_not_replace_a_session_that_holds(self):
        browser = self.enter()
        browser.cookies[PLAIN] = token_of_the_release_before(self.store(), "robin")
        self.assertEqual("ada", browser.signed_in())

    def test_signing_in_over_https_mends_two_plain_cookies(self):
        ada, robin = Browser(), Browser()
        ada.sign_in()
        robin.sign_in("robin")
        two = f"{PLAIN}={ada.cookies[PLAIN]}; {PLAIN}={robin.cookies[PLAIN]}"
        answer = Browser(tls=True).send("POST", "/api/auth/login", {"username": "ada", "password": PASSWORD}, cookie=two)
        host = answer.set_cookies[0].split(";")[0]
        self.assertEqual(200, answer.status)
        self.assertEqual("ada", Browser(tls=True).send("GET", "/api/auth/state", cookie=f"{two}; {host}").body["user"])

    def test_a_session_from_before_moves_when_it_is_extended(self):
        browser = Browser(tls=True)
        browser.cookies[PLAIN] = token_of_the_release_before(self.store(), "ada")
        self.assertEqual("ada", browser.signed_in())
        self.extend(browser)
        self.assertEqual({HOST, PLAIN}, set(browser.cookies), "a copy on the release before may answer next")
        self.assertEqual("ada", browser.signed_in())
        self.extend(browser)
        self.assertEqual({HOST}, set(browser.cookies), "the plain one is cleared")
        self.assertEqual("ada", browser.signed_in())
        self.assertEqual(1, len(self.extend(browser).set_cookies))

    def test_signing_out_clears_both_names(self):
        browser = self.enter()
        browser.send("POST", "/api/auth/logout", {})
        self.assertEqual({"__Host-homestead_browser"}, set(browser.cookies))

    def test_a_copy_on_the_release_before_knows_a_session_made_here(self):
        browser = self.enter()
        sent = "; ".join(f"{k}={v}" for k, v in browser.cookies.items())
        self.assertEqual("ada", AUTH.verify_token(read_by_the_release_before(sent)[PLAIN])["user"])

    def test_a_linked_homestead_signs_in_whatever_its_release(self):
        for tls in (False, True):
            with self.subTest(tls=tls):
                token = token_a_linked_homestead_reads(Browser(tls=tls).sign_in())
                self.assertEqual("ada", AUTH.verify_token(token)["user"])
                answer = Browser(tls=tls).send("GET", "/api/auth/state", cookie=f"{PLAIN}={token}")
                self.assertEqual("ada", answer.body["user"], "it sends the plain name")


class OverPlainHttp(SignIn):
    def test_only_the_plain_names_are_set(self):
        browser = Browser()
        answer = browser.sign_in()
        self.assertEqual({PLAIN, "homestead_browser"}, set(browser.cookies))
        self.assertFalse([line for line in answer.set_cookies if "Secure" in line or "__Host-" in line])
        with mock.patch.object(AUTH, "REFRESH_AFTER", 2):
            answer = browser.send("GET", "/api/auth/preferences/dashboard")
        self.assertEqual([True], [line.startswith(PLAIN + "=") for line in answer.set_cookies])


class TwoPlainCookies(SignIn):
    def test_signing_in_over_plain_http_says_what_to_do(self):
        ada, robin = Browser(), Browser()
        ada.sign_in()
        robin.sign_in("robin")
        AUTH._attempts.clear()
        two = f"{PLAIN}={ada.cookies[PLAIN]}; {PLAIN}={robin.cookies[PLAIN]}"
        answer = Browser().send("POST", "/api/auth/login", {"username": "ada", "password": PASSWORD}, cookie=two)
        self.assertEqual((409, COOKIES.CLEAR_THEM), (answer.status, answer.body["error"]))
        self.assertEqual([], answer.set_cookies)
        self.assertEqual(({}, 0), (AUTH._attempts, self.counted("user:ada")))
        self.assertLess(len(COOKIES.CLEAR_THEM.split(". ")[0]), 90)


class Reading(unittest.TestCase):
    def test_what_a_header_holds(self):
        cases = (("homestead_cluster=a", {"homestead_cluster": "a"}),
                 ("homestead_cluster=a; __Host-homestead_cluster=b", {"homestead_cluster": "b"}),
                 ("homestead_cluster=a; homestead_cluster=b", {}),
                 ("homestead_session=a; homestead_session=b", {"homestead_session": COOKIES.TWO_SESSIONS}),
                 ("homestead_session=a; homestead_session=a", {"homestead_session": "a"}),
                 ("__Host-homestead_cluster=a; __Host-homestead_cluster=b; homestead_cluster=c", {}),
                 ("other=1; other=2;  x=a=b; bare", {"other": "2", "x": "a=b"}), ("", {}), (None, {}))
        for header, read in cases:
            with self.subTest(header):
                self.assertEqual(read, COOKIES.read(header))

    def test_other_cookies_keep_their_one_name(self):
        name = ROUTES.MOVE_COOKIE.NAME
        cookie = ROUTES.Cookie(name, "t", ROUTES.MOVE_COOKIE.PATH, 60)
        self.assertEqual([ROUTES.cookie_header(cookie, True)], ROUTES.cookie_lines(cookie, True))


if __name__ == "__main__":
    unittest.main()
