"""Which attempts a sign-in counts against, and who keeps a way in."""
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from signin_harness import ADDR, AUTH, PASSWORD, Browser, SignIn, another_copy

WRONG = "incorrect username or password"


class KnownBrowsers(SignIn):
    def test_a_browser_used_before_signs_in_while_its_address_is_held_back(self):
        mine, theirs = Browser(), Browser()     # one address: what a Service makes of every client
        self.assertEqual(200, mine.sign_in().status)
        mine.send("POST", "/api/auth/logout", {})
        self.assertEqual([WRONG] * 8 + [AUTH.TOO_MANY], self.wrong(theirs, 9))
        self.assertEqual(401, theirs.sign_in().status)
        self.assertEqual(200, mine.sign_in().status)

    def test_a_browser_used_before_signs_in_while_the_account_is_held_back(self):
        mine = Browser("192.0.2.1")
        mine.sign_in()
        for n in range(3):
            self.wrong(Browser(f"192.0.2.{60 + n}"), 8)
        self.assertEqual(AUTH.TOO_MANY, Browser("192.0.2.90").sign_in().body["error"])
        self.assertEqual(200, mine.sign_in().status)

    def test_its_own_wrong_passwords_are_limited_on_every_copy(self):
        mine = Browser()
        mine.sign_in()
        self.assertEqual([WRONG] * 8, self.wrong(mine, 8))
        self.fresh_copy()                       # another copy, or this one restarted
        self.assertEqual(AUTH.TOO_MANY, mine.sign_in().body["error"])
        self.assertEqual(0, self.counted(f"ip:{ADDR}"))

    def test_the_cookie_signs_nobody_in_and_counts_for_its_own_account_only(self):
        mine = Browser()
        mine.sign_in()
        known = mine.cookies["homestead_browser"]
        self.assertIsNone(AUTH.verify_token(known))
        other = Browser()
        other.cookies["homestead_session"] = known
        self.assertIsNone(other.signed_in())
        self.wrong(Browser(), 8)
        self.assertEqual(AUTH.TOO_MANY, mine.sign_in("robin").body["error"])

    def test_a_session_is_not_taken_for_a_known_browser(self):
        mine = Browser()
        mine.sign_in()
        self.wrong(Browser(), 8)
        other = Browser()
        for value in (mine.cookies["homestead_session"], "x", "a.b", ".", "é.é", mine.cookies["homestead_browser"] + "x"):
            with self.subTest(value=value[:8]):
                other.cookies["homestead_browser"] = value
                self.assertEqual(AUTH.TOO_MANY, other.sign_in().body["error"])

    def test_it_stops_counting_once_the_account_changed(self):
        mine = Browser()
        mine.sign_in()
        AUTH.logout_everywhere("ada")
        self.wrong(Browser(), 8)
        self.assertEqual(AUTH.TOO_MANY, mine.sign_in().body["error"])

    def test_it_stops_counting_at_its_end(self):
        mine = Browser()
        mine.sign_in()
        self.wrong(Browser(), 8)
        with mock.patch.object(AUTH, "BROWSER_TTL", -1):
            mine.cookies["homestead_browser"] = AUTH.known_browser("ada")
        self.assertEqual(AUTH.TOO_MANY, mine.sign_in().body["error"])

    def test_two_copies_agree_on_a_known_browser(self):
        second = another_copy()
        token = AUTH.known_browser("ada")
        self.wrong(Browser(), 8)
        self.assertTrue(second.login("ada", PASSWORD, ADDR, browser=token))
        with self.assertRaisesRegex(PermissionError, "too many"):
            second.login("ada", PASSWORD, ADDR)

    def test_the_session_cookie_comes_first(self):
        """A linked Homestead that signs in here reads the first Set-Cookie only."""
        lines = Browser().sign_in().set_cookies
        self.assertTrue(lines[0].startswith("homestead_session="))
        self.assertTrue(lines[1].startswith("homestead_browser="))
        self.assertIn("; HttpOnly; SameSite=Strict", lines[1])

    def test_signing_in_does_not_depend_on_it(self):
        mine = Browser()
        mine.cookies["homestead_browser"] = "left-by-something-else"
        self.assertEqual(200, mine.sign_in().status)
        with mock.patch.object(AUTH, "known_browser", return_value=""):
            answer = Browser().sign_in()
        self.assertEqual((200, 1), (answer.status, len(answer.set_cookies)))


class Counting(SignIn):
    def test_a_name_no_account_can_have_is_refused_uncounted(self):
        answer = Browser().sign_in("a" * 65)
        self.assertEqual((400, "That username is too long. It can have at most 64 characters."),
                         (answer.status, answer.body["error"]))
        self.assertNotIn("login_limits", self.store())
        self.assertEqual([], self.history())

    def test_every_name_an_account_can_have_signs_in(self):
        AUTH.create_user("r" * 32, PASSWORD)
        self.assertEqual(200, Browser().sign_in(" " + "R" * 32 + " ").status)

    def test_a_sign_in_is_at_most_4_kib(self):
        body = json.dumps({"username": "ada", "password": "x" * 4096}).encode()
        answer = Browser().send("POST", "/api/auth/login", raw=body)
        self.assertEqual((413, "that request is larger than Homestead accepts"), (answer.status, answer.body["error"]))
        self.assertNotIn("login_limits", self.store())
        fits = json.dumps({"username": "ada", "password": PASSWORD}).encode().ljust(4096)
        self.assertEqual(200, Browser().send("POST", "/api/auth/login", raw=fits).status)

    def test_names_without_an_account_share_a_bounded_set_of_counters(self):
        with mock.patch.object(AUTH, "UNKNOWN_SLOTS", 2):
            for n in range(6):
                Browser(f"192.0.2.{n + 1}").sign_in(f"nobody-{n}", "x")
                self.assertEqual(0, self.counted(f"user:nobody-{n}"))
        self.assertLessEqual(len(self.store()["login_limits"]), 6 + 2)

    def test_a_name_without_an_account_is_answered_as_an_account_is(self):
        def answers(name, net):
            AUTH._attempts.clear()
            return [e for n in range(3) for e in self.wrong(Browser(f"{net}.{n + 1}"), 8, name)]
        known, unknown = answers("ada", "192.0.2"), answers("nobody", "198.51.100")
        self.assertEqual(known, unknown)
        self.assertEqual(4, known.count(AUTH.TOO_MANY))

    def test_a_full_table_refuses_only_what_it_does_not_hold_yet(self):
        mine = Browser("192.0.2.1")
        mine.sign_in()
        again = Browser("192.0.2.2")
        self.wrong(again, 1)
        with mock.patch.object(AUTH, "MAX_SHARED", 2), mock.patch.object(AUTH, "MAX_TRACKED", 2):
            self.assertEqual(AUTH.TOO_MANY, Browser("192.0.2.3").sign_in().body["error"])
            self.assertEqual([WRONG], self.wrong(again, 1))
            self.assertEqual(200, again.sign_in().status)
            self.assertEqual(200, mine.sign_in().status, "a browser used before has room of its own")

    def test_an_address_held_back_costs_no_read(self):
        self.wrong(Browser(), 8)
        with mock.patch.object(AUTH, "_load", side_effect=AssertionError("no read")):
            self.assertEqual(AUTH.TOO_MANY, Browser().sign_in().body["error"])

    def test_counts_from_the_release_before_still_hold(self):
        """Both releases name the address and the account alike while they run side by side."""
        self.wrong(Browser(), 1)
        self.assertEqual((1, 1), (self.counted(f"ip:{ADDR}"), self.counted("user:ada")))
        now = time.time()
        self.assertTrue(all(isinstance(t, float) and t <= now for hits in self.store()["login_limits"].values() for t in hits))


class PasswordLength(SignIn):
    WIDEST = "\U0001f511"            # JSON escapes it as two \\u escapes: 12 bytes

    def test_the_longest_password_that_can_be_set_always_signs_in(self):
        longest = self.WIDEST * AUTH.MAX_PASSWORD
        AUTH.create_user("r" * 32, longest)
        worst = {"username": self.WIDEST * AUTH.MAX_USERNAME, "password": longest, "remember": False}
        self.assertLessEqual(len(json.dumps(worst).encode()), AUTH.BODY_LIMITS["/api/auth/login"])
        body = json.dumps({"username": "r" * 32, "password": longest, "remember": True}).encode()
        self.assertEqual(200, Browser().send("POST", "/api/auth/login", raw=body).status)

    def test_a_longer_one_cannot_be_set(self):
        admin = Browser()
        admin.sign_in()
        longer = "x" * (AUTH.MAX_PASSWORD + 1)
        added = admin.send("POST", "/api/auth/users", {"username": "sam", "password": longer, "role": "viewer"})
        self.assertEqual((400, "That password is too long. It can have at most 256 characters."),
                         (added.status, added.body["error"]))
        changed = admin.send("POST", "/api/auth/password", {"old": PASSWORD, "new": longer})
        self.assertEqual((400, "That new password is too long. It can have at most 256 characters."),
                         (changed.status, changed.body["error"]))
        self.assertEqual(200, Browser().sign_in().status, "the password is as it was")
        with self.assertRaisesRegex(ValueError, "too long"):
            AUTH.create_user("first", longer, first_only=True)

    def test_a_longer_one_saved_before_still_signs_in(self):
        before = "y" * 3000
        data = AUTH._load(force=True)
        user = data["users"]["robin"]
        user["hash"] = AUTH._hash(before, user["salt"])
        AUTH._save(data)
        self.assertEqual(200, Browser().sign_in("robin", before).status)
class ChangingThePassword(SignIn):
    NEW = "a-whole-new-passphrase"

    def change(self, browser, old=PASSWORD, new=NEW):
        answer = browser.send("POST", "/api/auth/password", {"old": old, "new": new})
        return answer.status, answer.body.get("error")

    def signed_in(self):
        browser = Browser()
        browser.sign_in()
        return browser

    def test_wrong_current_passwords_are_limited_as_sign_ins_are(self):
        mine = self.signed_in()
        self.assertEqual([(403, "current password is incorrect")] * 8,
                         [self.change(mine, old=f"guess-{n}") for n in range(8)])
        self.assertEqual((403, AUTH.TOO_MANY), self.change(mine))
        self.assertEqual(AUTH.TOO_MANY, mine.sign_in().body["error"], "one limit for both")
        self.assertEqual("ada", mine.signed_in(), "the session itself goes on")
        self.assertEqual(200, Browser("192.0.2.77").sign_in().status, "the password is as it was")

    def test_the_new_passwords_length_is_checked_first(self):
        mine = self.signed_in()
        with mock.patch.object(AUTH, "_hash", side_effect=AssertionError("nothing is hashed")):
            answers = {self.change(mine, old=old, new="short") for old in (PASSWORD, "not-the-password")}
        self.assertEqual({(400, "new password must be at least 10 characters")}, answers)
        self.assertFalse(self.store().get("login_limits"))

    def test_it_waits_for_a_hashing_slot_like_a_sign_in(self):
        mine = self.signed_in()
        for _ in range(4):
            self.assertTrue(AUTH._password_slots.acquire(blocking=False))
            self.addCleanup(AUTH._password_slots.release)
        self.assertEqual((403, AUTH.TOO_MANY), self.change(mine))

    def test_a_changed_password_keeps_this_browser_signed_in_and_known(self):
        mine, elsewhere = self.signed_in(), self.signed_in()
        self.assertEqual((200, None), self.change(mine))
        self.assertEqual(("ada", None), (mine.signed_in(), elsewhere.signed_in()))
        self.wrong(Browser(), 8)
        self.assertEqual(200, mine.sign_in(password=self.NEW).status)

    def test_a_browser_signed_in_before_the_update_can_change_it(self):
        mine = self.signed_in()
        del mine.cookies["homestead_browser"]
        self.assertEqual((200, None), self.change(mine))


class Recovery(SignIn):
    def test_the_read_only_sign_in_knows_the_browser_too(self):
        known = AUTH.known_browser("ada")
        AUTH._attempts[f"ip:{ADDR}"] = [time.time()] * AUTH.MAX_ATTEMPTS
        writes = len(self.kube.writes)
        self.assertTrue(AUTH.login_read_only("ada", PASSWORD, ADDR, browser=known))
        with self.assertRaisesRegex(PermissionError, "too many"):
            AUTH.login_read_only("ada", PASSWORD, ADDR)
        self.assertEqual(writes, len(self.kube.writes))


if __name__ == "__main__":
    unittest.main()
