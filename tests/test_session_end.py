"""Signing out ends the session: on every copy, in every browser and console
that holds it, and no other session."""
import base64
import json
import socket
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from signin_harness import (AUTH, PASSWORD, Browser, SignIn, another_copy, claims, server,
                            token_of_the_release_before)
import homestead_sessions as SESSIONS


def holding(token):
    browser = Browser()
    browser.cookies["homestead_session"] = token
    return browser


class SigningOut(SignIn):
    def enter(self, **body):
        browser = Browser()
        self.assertEqual(200, browser.sign_in(**body).status)
        return browser, browser.cookies["homestead_session"]

    def out(self, browser):
        return browser.send("POST", "/api/auth/logout", {})

    def test_the_session_ends_wherever_it_is_open_and_others_go_on(self):
        mine, token = self.enter()
        other, _ = self.enter()             # in the same second: only the id tells them apart
        self.assertEqual("ada", holding(token).signed_in())
        answer = self.out(mine)
        self.assertEqual((200, {"ok": True}), (answer.status, answer.body))
        self.assertIsNone(holding(token).signed_in())
        self.assertEqual(401, self.out(holding(token)).status)
        self.assertEqual("ada", other.signed_in())
        self.assertEqual("signout", self.history()[0]["event"])

    def test_every_copy_sees_it(self):
        second = another_copy()
        mine, token = self.enter()
        self.assertEqual("ada", second.verify_token(token)["user"])
        self.out(mine)
        self.assertIsNone(second.verify_token(token, force=True))
        second._store_cache["at"] -= 10     # a read: once its copy of the accounts is old enough
        self.assertIsNone(second.verify_token(token))

    def test_an_extended_session_is_the_same_session(self):
        mine, token = self.enter(remember=True)
        with mock.patch.object(AUTH, "REFRESH_AFTER", 2):       # every use extends it
            self.assertTrue(mine.send("GET", "/api/auth/preferences/dashboard").set_cookies, "extended")
        extended = mine.cookies["homestead_session"]
        self.assertEqual(claims(token)["sid"], claims(extended)["sid"])
        self.out(mine)
        self.assertIsNone(holding(token).signed_in())
        self.assertIsNone(holding(extended).signed_in())

    def test_signing_out_while_the_session_is_being_extended_ends_both(self):
        mine, _ = self.enter()
        with mock.patch.object(AUTH, "REFRESH_AFTER", 2):
            answer = self.out(mine)
        fresh = answer.set_cookies[0].split(";")[0].split("=", 1)[1]
        self.assertTrue(fresh)
        self.assertIsNone(holding(fresh).signed_in())
        self.assertNotIn("homestead_session", mine.cookies)

    def test_an_open_console_closes_at_its_next_check(self):
        _, token = self.enter()
        handler = mock.Mock(spec=server.H, _fleet_from=None)
        handler._cookies.return_value = {"homestead_session": token}
        allowed = server.H._console_authorizer(handler, "operator")
        near, far = socket.socketpair()
        self.addCleanup(near.close)
        self.addCleanup(far.close)
        stopped = threading.Event()
        with mock.patch.object(SESSIONS, "CHECK_SECONDS", 0.05):
            SESSIONS.watch("ada", allowed, stopped, near)
            self.assertFalse(stopped.wait(0.3), "open while the session is")
            self.out(holding(token))
            self.assertTrue(stopped.wait(5))

    def test_accounts_that_cannot_be_saved_leave_the_session_open(self):
        mine, token = self.enter()
        self.kube.fail(self.path(), 503, times=9, method="PUT")
        self.assertEqual(503, self.out(mine).status)
        self.assertEqual("ada", mine.signed_in(), "the page says signing out failed, and it did")
        self.kube.stop_failing()
        self.assertEqual(200, self.out(mine).status)
        self.assertIsNone(holding(token).signed_in())

    def test_a_change_on_another_copy_at_the_same_moment_is_kept(self):
        mine, token = self.enter()
        second, real, raced = another_copy(), AUTH._save, []

        def save(data):
            if not raced:
                raced.append(second.set_role("robin", "operator", "ada"))
            return real(data)
        with mock.patch.object(AUTH, "_save", save):
            self.assertEqual(200, self.out(mine).status)
        self.assertEqual("operator", self.store()["users"]["robin"]["role"])
        self.assertIsNone(holding(token).signed_in())


class SessionsFromTheReleaseBefore(SignIn):
    def test_the_update_signs_nobody_out(self):
        for remember in (False, True):
            token = token_of_the_release_before(self.store(), "ada", time.time() - 3600, remember)
            with self.subTest(remember=remember):
                browser = holding(token)
                self.assertEqual("ada", browser.signed_in())
                self.assertEqual(200, browser.send("GET", "/api/auth/preferences/dashboard").status)

    def test_they_are_extended_and_ended_by_account_and_sign_in_time(self):
        began = int(time.time()) - 8 * 3600
        first = token_of_the_release_before(self.store(), "ada", began, expires=time.time() + 3600)
        other = token_of_the_release_before(self.store(), "ada", began + 1)
        robin = token_of_the_release_before(self.store(), "robin", began)
        mine = holding(first)
        mine.send("GET", "/api/auth/preferences/dashboard")
        extended = mine.cookies["homestead_session"]
        self.assertNotEqual(first, extended)
        self.assertEqual(began, claims(extended)["iat"])
        self.assertNotIn("sid", claims(extended), "still the same session as the copy it was extended from")
        self.assertEqual(200, mine.send("POST", "/api/auth/logout", {}).status)
        self.assertEqual([None, None, "ada", "robin"],
                         [holding(t).signed_in() for t in (first, extended, other, robin)])

    def test_a_session_an_older_copy_extended_ends_with_the_rest(self):
        """The release before drops the id when it extends a session."""
        mine = Browser()
        mine.sign_in()
        token = mine.cookies["homestead_session"]
        older = token_of_the_release_before(self.store(), "ada", claims(token)["iat"])
        self.assertEqual("ada", holding(older).signed_in())
        holding(older).send("POST", "/api/auth/logout", {})
        self.assertEqual([None, None], [holding(t).signed_in() for t in (token, older)])

    def test_the_release_before_reads_todays_tokens(self):
        """What it checks in a token, as it checks it: going back signs nobody out."""
        mine = Browser()
        mine.sign_in()
        payload, user = claims(mine.cookies["homestead_session"]), self.store()["users"]["ada"]
        self.assertEqual(2, payload["format"])
        self.assertEqual(("ada", user["id"], user["ver"]), (payload["u"], payload["account"], payload["v"]))
        self.assertTrue(all(isinstance(payload[k], (int, float)) for k in ("exp", "iat")))


class TheList(SignIn):
    def sessions(self, n, user="ada"):
        # Started apart, as sessions are; the list is what is tested here.
        return [AUTH.verify_token(AUTH.issue_token(user, started=int(time.time()) - i, sid=f"s{i}")) for i in range(n)]

    def rows(self):
        return [row for rows in self.store().get("ended_sessions", {}).values() for row in rows]

    def test_a_session_stays_listed_until_no_copy_of_it_can_be_valid(self):
        token = AUTH.issue_token("ada", remember=True)
        AUTH.end_session(AUTH.verify_token(token))
        self.assertGreaterEqual(self.rows()[0][2], claims(token)["exp"] + AUTH.MAX_STALE_SECONDS)
        later = time.time() + AUTH.REMEMBER_TTL + AUTH.ENDED_SPARE + 60
        session = self.sessions(2)[1]
        with mock.patch.object(AUTH.time, "time", lambda: later):
            AUTH.end_session(session)
        self.assertEqual(["s1"], [row[1] for row in self.rows()], "the first one has run out")

    def test_a_full_list_ends_every_session_of_that_account_only(self):
        robin = AUTH.issue_token("robin")
        for caps in ({"ENDED_PER_ACCOUNT": 2}, {"ENDED_TOTAL": 2}):
            with self.subTest(caps), mock.patch.multiple(AUTH, **caps):
                for who in self.sessions(3):
                    AUTH.end_session(who)
                self.assertEqual([], self.rows(), "a new version needs no list")
        self.assertEqual(3, self.store()["users"]["ada"]["ver"])
        self.assertEqual("robin", AUTH.verify_token(robin)["user"])

    def test_an_account_that_is_gone_leaves_nothing_behind(self):
        AUTH.end_session(self.sessions(1, "robin")[0])
        self.assertEqual(1, len(self.rows()))
        AUTH.delete_user("robin", "ada")
        AUTH.end_session(self.sessions(1)[0])
        self.assertEqual([self.store()["users"]["ada"]["id"]], list(self.store()["ended_sessions"]))

    def test_signing_out_everywhere_and_a_new_password_clear_it(self):
        for change in (lambda: AUTH.logout_everywhere("ada"),
                       lambda: AUTH.change_password("ada", PASSWORD, "a-whole-new-passphrase")):
            AUTH.end_session(self.sessions(1)[0])
            self.assertEqual(1, len(self.rows()))
            change()
            self.assertEqual([], self.rows())


class AScriptThatSignsInAndOut(SignIn):
    """At the real sizes: a row is about 50 bytes, 500 of them cover a sign-out
    every 94 seconds for the 13 hours an ordinary session is listed."""

    def test_the_persons_own_browser_stays_signed_in(self):
        mine = Browser()
        mine.sign_in(remember=True)
        for n in range(499):        # with the one below, 500 sign-outs
            self.assertFalse(AUTH.end_session(AUTH.verify_token(AUTH.issue_token("ada", started=int(time.time()) - n, sid=f"s{n}"))))
        script = Browser("192.0.2.80")
        script.sign_in()
        self.assertEqual(200, script.send("POST", "/api/auth/logout", {}).status)
        self.assertEqual("ada", mine.signed_in())
        self.assertEqual("signout", self.history()[0]["event"])
        self.assertLess(len(self.kube.object(self.path())["data"]["store.json"]), 64 * 1024)

    def test_past_the_limit_every_session_ends_and_the_history_says_why(self):
        mine = Browser()
        mine.sign_in()
        with mock.patch.object(AUTH, "ENDED_PER_ACCOUNT", 3):
            for _ in range(4):
                script = Browser("192.0.2.80")
                script.sign_in()
                script.send("POST", "/api/auth/logout", {})
        self.assertIsNone(mine.signed_in())
        row = self.history()[0]
        self.assertEqual(("signout-everywhere", "ada"), (row["event"], row["user"]))
        self.assertEqual(AUTH.ENDED_EVERYWHERE, row["detail"])

    def test_the_whole_list_fits_the_accounts_secret(self):
        self.assertGreaterEqual(AUTH.ENDED_PER_ACCOUNT, 500)
        self.assertGreaterEqual(AUTH.ENDED_TOTAL, 10 * AUTH.ENDED_PER_ACCOUNT)
        row = ["%d" % 1797762494, "x" * 16, 1800354494]
        self.assertLess(AUTH.ENDED_TOTAL * (len(json.dumps(row)) + 2), 512 * 1024, "a Secret holds at most 1 MiB")


class TheAccountsSecret(SignIn):
    """A Secret holds at most 1 MiB of data."""

    def put(self, change):
        data = AUTH._load(force=True)
        change(data)
        secret = self.kube.object(self.path())
        secret["data"]["store.json"] = base64.b64encode(json.dumps(
            {k: v for k, v in data.items() if k != "_rv"}).encode()).decode()
        self.kube.add(secret)
        self.fresh_copy()

    def size(self):
        return len(base64.b64decode(self.kube.object(self.path())["data"]["store.json"]))

    def ada(self):
        data = AUTH._load(force=True)
        return AUTH._account_id(data, "ada", data["users"]["ada"])

    def test_sessions_that_ran_out_make_room_for_any_change(self):
        account, gone = self.ada(), int(time.time()) - 60
        self.put(lambda data: data.setdefault("ended_sessions", {}).update(
            {account: [[gone - n, f"s{n:015d}", gone] for n in range(25000)],
             "a" * 64: [[gone, "", gone + 86400]] * 2000}))
        self.assertGreater(self.size(), AUTH.SECRET_LIMIT)
        self.assertEqual(["incorrect username or password"], self.wrong(Browser(), 1))
        self.assertLess(self.size(), 64 * 1024)
        self.assertEqual({}, self.store()["ended_sessions"])
        self.assertEqual(1, self.counted("user:ada"))

    def test_a_change_that_cannot_fit_is_refused_and_says_so(self):
        browser = Browser()
        browser.sign_in()
        token = browser.cookies["homestead_session"]
        self.put(lambda data: data["users"]["robin"].update(dashboard={"revision": None, "layout": "x" * AUTH.SECRET_LIMIT}))
        before = self.kube.object(self.path())["data"]["store.json"]
        answer = browser.send("POST", "/api/auth/logout", {})
        self.assertEqual((400, AUTH.STORE_FULL), (answer.status, answer.body.get("error")))
        self.assertEqual(before, self.kube.object(self.path())["data"]["store.json"])
        self.assertEqual("ada", holding(token).signed_in())

    def test_signing_in_then_says_so_too(self):
        self.put(lambda data: data["users"]["robin"].update(dashboard={"revision": None, "layout": "x" * AUTH.SECRET_LIMIT}))
        answer = Browser().sign_in()
        self.assertEqual((400, AUTH.STORE_FULL), (answer.status, answer.body.get("error")))


class ASaveThatFails(SignIn):
    """This copy goes on as the accounts were until a change is saved."""

    def test_a_password_change_that_was_not_saved_changes_nothing(self):
        robin = Browser("192.0.2.83")
        robin.sign_in("robin")
        writes = len(self.kube.writes)
        self.assertEqual(200, robin.send("POST", "/api/auth/password", {"old": PASSWORD, "new": "another-new-passphrase"}).status)
        saves = len(self.kube.writes) - writes          # the last one is the change itself
        browser = Browser()
        browser.sign_in()
        self.kube.fail(self.path(), 500, method="PUT", skip=saves - 1)
        answer = browser.send("POST", "/api/auth/password", {"old": PASSWORD, "new": "a-whole-new-passphrase"})
        self.assertNotEqual(200, answer.status)
        self.assertEqual("ada", browser.signed_in())
        self.assertEqual(200, Browser("192.0.2.81").sign_in().status)
        self.assertNotEqual(200, Browser("192.0.2.82").sign_in(password="a-whole-new-passphrase").status)

    def test_signing_out_everywhere_that_was_not_saved_ends_nothing(self):
        browser = Browser()
        browser.sign_in()
        self.kube.fail(self.path(), 500, method="PUT")
        self.assertNotEqual(200, browser.send("POST", "/api/auth/signout-everywhere", {}).status)
        self.assertEqual("ada", browser.signed_in())


class Recovery(SignIn):
    def send(self, mode, **headers):
        self.enterContext(mock.patch.object(server, "_self_data_boot_pending", True))
        self.enterContext(mock.patch.object(server, "self_data_boot_status", lambda: {"mode": mode, "operation": "a" * 24}))
        browser = holding(AUTH.issue_token("ada"))
        writes = len(self.kube.writes)
        answer = browser.send("POST", "/api/auth/logout", {}, **headers)
        self.assertEqual(writes, len(self.kube.writes))
        return answer, browser

    def test_signing_out_while_a_data_move_is_paused_clears_the_cookie_only(self):
        answer, browser = self.send("recovery")
        self.assertEqual((200, {}), (answer.status, browser.cookies))
        self.assertEqual([], self.history())

    def test_the_cross_site_guard_holds_there_too(self):
        answer, browser = self.send("recovery", **{"X-Homestead-Auth": None})
        self.assertEqual((403, 1), (answer.status, len(browser.cookies)))

    def test_while_a_data_move_runs_it_waits_as_everything_does(self):
        self.assertEqual(503, self.send("start")[0].status)


if __name__ == "__main__":
    unittest.main()
