"""A linked Homestead's answers, as this one passes them on: this one's security
headers, and everything else as the member sent it. Both ends are real sockets:
the browser asks the real handler, which relays to a small member."""
import gzip
import socket
import sys
import threading
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_auth as AUTH
import homestead_fleet as FLEET
import homestead_http as HTTP
import homestead_icons as ICONS
import server
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster

# What 2.10.0 sends with every answer, and what its pages are written for.
RELEASED = [("Content-Security-Policy",
             "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
             "font-src 'self' data:; img-src 'self' data: blob: https:; connect-src 'self'; worker-src 'self' blob:; "
             "frame-ancestors 'none'; form-action 'self'; base-uri 'self'; object-src 'none'"),
            ("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "same-origin"),
            ("Permissions-Policy", "camera=(), microphone=(), geolocation=()")]
HSTS = ("Strict-Transport-Security", "max-age=31536000")
# Another set than ours, to tell whose headers arrive.
OTHER = [("Content-Security-Policy", "default-src *; frame-ancestors *"), ("content-security-policy", "script-src *"),
         ("Content-Security-Policy-Report-Only", "default-src 'none'"), ("X-Frame-Options", "SAMEORIGIN"),
         ("X-Content-Type-Options", "none"), ("Referrer-Policy", "unsafe-url"), ("Permissions-Policy", "camera=*"),
         ("Strict-Transport-Security", "max-age=5; includeSubDomains")]
NAMES = {name.lower() for name, _ in [*OTHER, HSTS]}
PAGE = b"<!doctype html><title>Shed</title><script>/* the member's own */</script><button onclick=\"go()\">Go</button>"


def setUpModule():
    unittest.enterModuleContext(no_cluster())


class Member(BaseHTTPRequestHandler):
    """Answers every request with server.answer: (status, headers, body)."""
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        status, headers, body = self.server.answer
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET

    def log_message(self, *args):
        pass


class Relayed(unittest.TestCase):
    def setUp(self):
        self.member = self.started(ThreadingHTTPServer(("127.0.0.1", 0), Member))
        self.entry = self.started(HTTP.BoundedHTTPServer(("127.0.0.1", 0), server.H))
        self.url = f"http://127.0.0.1:{self.member.server_address[1]}"
        self.enterContext(mock.patch.object(server.CFACCESS, "enabled", return_value=False))
        self.enterContext(mock.patch.object(AUTH, "verify_token", return_value={
            "user": "ada", "role": "admin", "remember": False, "started": 1, "expires": 2}))
        self.enterContext(mock.patch.object(FLEET, "self_id", return_value="me"))
        self.enterContext(mock.patch.object(FLEET, "sign", return_value={}))
        self.enterContext(mock.patch.object(FLEET, "member", side_effect=lambda ref: {"id": ref, "name": "Shed", "url": self.url}))

    def started(self, listener):
        threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(listener.server_close)
        self.addCleanup(listener.shutdown)
        return listener

    def ask(self, path="/", **headers):
        """(status, headers, body) for a browser that picked Shed in the top bar."""
        conn = HTTPConnection(*self.entry.server_address, timeout=5)
        try:
            conn.request("GET", path, headers={"Cookie": "homestead_session=tok; homestead_cluster=shed1",
                                               **{name.replace("_", "-"): value for name, value in headers.items()}})
            reply = conn.getresponse()
            return reply.status, reply.getheaders(), reply.read()
        finally:
            conn.close()

    def answers(self, *headers, body=PAGE, status=200):
        self.member.answer = (status, [*headers, ("Content-Length", str(len(body)))], body)

    @staticmethod
    def security(headers):
        return [(name, value) for name, value in headers if name.lower() in NAMES]

    def ours(self):
        """What this Homestead sends with an answer of its own."""
        sent = self.security(self.ask("/healthz")[1])
        self.assertIn("X-Frame-Options", dict(sent))
        return sent

    def test_pages_of_a_linked_homestead_carry_this_ones_headers(self):
        for theirs in (OTHER, RELEASED, []):
            with self.subTest(theirs=len(theirs)):
                self.answers(("Content-Type", "text/html; charset=utf-8"), *theirs)
                status, headers, body = self.ask()
                self.assertEqual((200, PAGE), (status, body))
                self.assertEqual(self.ours(), self.security(headers))

    def test_staying_on_https_follows_this_homesteads_own_connection(self):
        self.answers(("Content-Type", "text/html"), *OTHER)
        self.assertIn(HSTS, self.security(self.ask(X_Forwarded_Proto="https")[1]))
        self.assertNotIn("strict-transport-security", [name.lower() for name, _ in self.ask()[1]])

    def test_type_caching_and_version_stay_the_members(self):
        body = gzip.compress(b"let theirs = 1;", mtime=0)
        theirs = [("Content-Type", "application/javascript"), ("Cache-Control", "public, max-age=31536000, immutable"),
                  ("ETag", '"abc"'), ("Vary", "Accept-Encoding"), ("Content-Encoding", "gzip"), ("X-Homestead-Version", "2.10.0")]
        self.answers(*theirs, *RELEASED, body=body)
        status, headers, got = self.ask("/js/theirs.js?v=2.10.0")
        self.assertEqual((200, body), (status, got))
        for header in theirs:
            self.assertEqual(1, headers.count(header), header)

    def test_a_file_that_did_not_change_is_still_answered_304(self):
        self.member.answer = (304, [("ETag", '"abc"'), ("Cache-Control", "no-cache"), *OTHER], b"")
        status, headers, body = self.ask("/style.css", If_None_Match='"abc"')
        self.assertEqual((304, b""), (status, body))
        self.assertIn(("ETag", '"abc"'), headers)
        self.assertEqual(self.ours(), self.security(headers))

    def test_a_download_stays_a_download(self):
        attachment = ("Content-Disposition", "attachment; filename*=UTF-8''notes.zip")
        for sized in (True, False):
            with self.subTest(sized=sized):
                body = b"PK" + bytes(200_000)
                self.member.answer = (200, [("Content-Type", "application/zip"), attachment, ("Cache-Control", "no-store"), *RELEASED,
                                            *([("Content-Length", str(len(body)))] if sized else [("Connection", "close")])], body)
                status, headers, got = self.ask("/api/snapshot/download")
                self.assertEqual((200, body), (status, got))
                self.assertIn(attachment, headers)
                self.assertEqual("application/zip", dict(headers)["Content-Type"])
                self.assertEqual(self.ours(), self.security(headers))

    def test_an_svg_opened_on_its_own_stays_a_picture(self):
        """The policy for an SVG goes with it, as when this Homestead serves one."""
        for ctype in ("image/svg+xml", "Image/SVG+xml; charset=utf-8", "\r\n image/svg+xml"):
            with self.subTest(ctype=ctype):
                self.answers(("Content-Type", ctype), ("Content-Security-Policy", ICONS.SVG_POLICY), *RELEASED, body=b"<svg/>")
                _, headers, _ = self.ask("/api/icons/" + "a" * 64 + ".svg")
                policies = [value for name, value in headers if name == "Content-Security-Policy"]
                self.assertEqual({ICONS.SVG_POLICY, dict(self.ours())["Content-Security-Policy"]}, set(policies))

    def test_everything_the_released_pages_use_is_allowed_here(self):
        """A member on 2.10.0 serves its own pages, written for its own policy. When this
        fails, the policy here is about to stop something on those pages."""
        ours = dict(part.split(" ", 1) for part in dict(self.ours())["Content-Security-Policy"].split("; "))
        for part in dict(RELEASED)["Content-Security-Policy"].split("; "):
            directive, sources = part.split(" ", 1)
            with self.subTest(directive=directive):
                self.assertLessEqual(set(sources.split()), set(ours[directive].split()))
                # A hash or nonce beside 'unsafe-inline' switches it off, so it counts as missing.
                self.assertNotRegex(ours[directive], "'(nonce|sha[0-9]+)-")

    def test_an_unusual_head_leaves_none_of_the_members_behind(self):
        """Other spellings a browser accepts: a space before the colon, a value carried on
        over a second line, and lines ended by a line feed or a carriage return alone."""
        raw = (b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nX-Frame-Options : SAMEORIGIN\r\n"
               b"Content-Security-Policy: default-src *;\r\n frame-ancestors *\r\nX-Kept: one\r\n two\r\n"
               b"X-Other: 1\nReferrer-Policy: unsafe-url\rSet-Cookie: homestead_session=theirs\r\nContent-Length: 2")
        out, upgrade = FLEET.response_head(raw)
        self.assertFalse(upgrade)
        text = out.decode()
        for gone in ("SAMEORIGIN", "default-src *", "frame-ancestors *", "unsafe-url", "theirs"):
            self.assertNotIn(gone, text)
        self.assertIn("X-Kept: one two\r\n", text)
        self.assertEqual(1, text.count("Content-Security-Policy:"))

    def test_only_an_upgrade_is_answered_as_one(self):
        """A status line is read by its number, not by the words after it."""
        out, upgrade = FLEET.response_head(b"HTTP/1.1 200 room 101 ready\r\nContent-Type: text/html")
        self.assertFalse(upgrade)
        self.assertIn(b"Content-Security-Policy: ", out)

    def raw_member(self, answer):
        """A member that answers one connection with these bytes; the request's head is kept."""
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        self.url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        self.asked = b""

        def member():
            conn, _ = listener.accept()
            with conn:
                while b"\r\n\r\n" not in self.asked:
                    self.asked += conn.recv(8192)
                conn.sendall(answer)
        threading.Thread(target=member, daemon=True).start()

    def test_the_answer_after_interim_ones_is_the_one_passed_on(self):
        final = (b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nX-Frame-Options: SAMEORIGIN\r\n"
                 b"Set-Cookie: homestead_session=theirs\r\nContent-Length: 2\r\nConnection: close\r\n\r\nhi")
        for interim in (b"HTTP/1.1 100 Continue\r\n\r\n",
                        b"HTTP/1.1 103 Early Hints\r\nLink: </style.css>; rel=preload\r\n\r\n" * 2):
            with self.subTest(interim=interim[:25]):
                self.raw_member(interim + final)
                status, headers, body = self.ask()
                self.assertEqual((200, b"hi"), (status, body))
                self.assertEqual(self.ours(), self.security(headers))
                self.assertNotIn("set-cookie", [name.lower() for name, _ in headers])

    def test_a_member_that_never_gets_to_its_answer_is_given_up(self):
        self.raw_member(b"HTTP/1.1 103 Early Hints\r\n\r\n" * 50 + b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
        self.assertEqual(502, self.ask()[0])

    def test_a_member_is_not_asked_to_wait_for_the_body(self):
        """This Homestead has the whole body before it relays: it answers Expect itself."""
        self.raw_member(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nhi")
        self.assertEqual(200, self.ask(Expect="100-continue")[0])
        self.assertNotIn(b"expect:", self.asked.lower())

    def test_an_upgrade_nobody_asked_for_is_refused(self):
        self.raw_member(b"HTTP/1.1 101 Switching Protocols\r\nX-Frame-Options: SAMEORIGIN\r\nUpgrade: websocket\r\n\r\n")
        status, headers, _ = self.ask()
        self.assertEqual(502, status)
        self.assertEqual(self.ours(), self.security(headers))

    def test_an_upgrade_to_a_console_is_passed_on_as_it_came(self):
        head = (b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                b"Sec-WebSocket-Accept: abc\r\nSec-WebSocket-Protocol: v5\r\n\r\n")
        self.raw_member(head + b"hello")
        host = f"127.0.0.1:{self.entry.server_address[1]}"
        with socket.create_connection(self.entry.server_address, timeout=5) as browser:
            browser.sendall(f"GET /api/vm/console?ns=lab&vm=web HTTP/1.1\r\nHost: {host}\r\nOrigin: http://{host}\r\n"
                            "Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: k\r\n"
                            "Cookie: homestead_session=tok; homestead_cluster=shed1\r\n\r\n".encode())
            got = b""
            while not got.endswith(b"hello"):
                chunk = browser.recv(4096)
                if not chunk:
                    break
                got += chunk
        self.assertEqual(head + b"hello", got)


if __name__ == "__main__":
    unittest.main()
