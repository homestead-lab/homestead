"""What every answer says about how a browser may use it (homestead_response_headers)."""
import base64
import hashlib
import http.client
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
import server
import homestead_http as HTTP

POLICY = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
          "font-src 'self' data:; img-src 'self' data: blob: https:; connect-src 'self'; worker-src 'self' blob:; "
          "frame-ancestors 'none'; form-action 'self'; base-uri 'self'; object-src 'none'")
SENT = [("Content-Security-Policy", POLICY), ("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "same-origin"), ("Permissions-Policy", "camera=(), microphone=(), geolocation=()")]
HSTS = ("Strict-Transport-Security", "max-age=31536000")
NAMES = {name for name, _ in [*SENT, HSTS]}


class EveryAnswer(unittest.TestCase):
    """The real handler on a real socket: the same headers, in the same order, on each kind of answer."""

    def setUp(self):
        listener = HTTP.BoundedHTTPServer(("127.0.0.1", 0), server.H)
        threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(listener.server_close)
        self.addCleanup(listener.shutdown)
        self.address = listener.server_address
        self.enterContext(mock.patch.object(server, "WEBROOT", str(ROOT / "web")))
        self.enterContext(mock.patch.object(server.CFACCESS, "enabled", return_value=False))
        self.enterContext(mock.patch.object(server.H, "_who", return_value=None))

    def get(self, path, **headers):
        client = http.client.HTTPConnection(*self.address, timeout=5)
        try:
            client.request("GET", path, headers={name.replace("_", "-"): value for name, value in headers.items()})
            response = client.getresponse()
            self.body = response.read()
            return response.status, response.getheaders()
        finally:
            client.close()

    def security(self, headers):
        return [(name, value) for name, value in headers if name in NAMES]

    def test_pages_files_and_api_answers_send_the_same_headers(self):
        for path, status in (("/", 200), ("/style.css", 200), ("/api/overview", 401), ("/js/none.js", 404)):
            with self.subTest(path=path):
                got, headers = self.get(path)
                self.assertEqual((status, SENT), (got, self.security(headers)))

    def test_a_file_that_did_not_change_sends_them_too(self):
        _, headers = self.get("/style.css")
        status, headers = self.get("/style.css", If_None_Match=dict(headers)["ETag"])
        self.assertEqual((304, SENT), (status, self.security(headers)))

    def test_over_https_the_browser_is_told_to_stay_on_it(self):
        for said, extra in (("https", [HSTS]), ("HTTPS, http", [HSTS]), ("http", []), ("http, https", [])):
            with self.subTest(said=said):
                _, headers = self.get("/", X_Forwarded_Proto=said)
                self.assertEqual(SENT + extra, self.security(headers))

    def test_the_apps_page_has_one_inline_script_and_its_hash_is_known(self):
        """Ready for a policy without 'unsafe-inline': the hash comes from the file, so it
        follows every change to that script, and it fits the page as it is served."""
        import homestead_response_headers as RESPONSE_HEADERS
        written = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        found = RESPONSE_HEADERS.inline_hashes(written, "script")
        text = written.split("<script>")[1].split("</script>")[0]
        self.assertEqual(["'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"], found)
        self.get("/")
        self.assertEqual(found, RESPONSE_HEADERS.inline_hashes(self.body.decode(), "script"))
        # Not in the policy while pages have inline handlers: browsers would ignore 'unsafe-inline' beside it.
        self.assertNotIn("sha256-", RESPONSE_HEADERS.POLICY)
        self.assertIn("script-src 'self' 'unsafe-inline';", RESPONSE_HEADERS.POLICY)

    def test_only_scripts_written_in_the_page_have_a_hash(self):
        import homestead_response_headers as RESPONSE_HEADERS
        page = '<script src="/js/a.js"></script><SCRIPT type="module">one</SCRIPT ><script>\ntwo</script><scripts>x</scripts>'
        self.assertEqual(["'sha256-" + base64.b64encode(hashlib.sha256(text).digest()).decode() + "'" for text in (b"one", b"\ntwo")],
                         RESPONSE_HEADERS.inline_hashes(page, "script"))


if __name__ == "__main__":
    unittest.main()
