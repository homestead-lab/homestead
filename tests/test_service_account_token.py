"""The service-account token is read again (#1734).

It was read once at start: once the API server stopped accepting it (a pod
running about a year on k3s defaults, or sooner with extended expiry off),
every Kubernetes call answered 401 until Homestead restarted. Now the file is
read again every minute, and at once after a 401, and the refused request is
sent once more with the new token. A real local HTTP server checks the
Authorization header the client actually sends."""
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_kube as KUBE
import homestead_read_deadline as DEADLINE
try:
    import homestead_sa_token as SA_TOKEN
except ImportError:      # before #1734: the token was the file's text, read once
    SA_TOKEN = None


class TokenFile:
    def __init__(self, test, text):
        self.path = os.path.join(test.enterContext(tempfile.TemporaryDirectory()), "token")
        self.write(text)

    def write(self, text):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.now = [100.0]
        self.enterContext(mock.patch.object(SA_TOKEN, "_clock", lambda: self.now[0]))
        self.file = TokenFile(self, "first")
        self.token = SA_TOKEN.Token(self.file.path)

    def test_it_is_sent_as_the_files_text(self):
        self.assertEqual("Bearer first", f"Bearer {self.token}")
        self.assertTrue(self.token)

    def test_a_new_token_is_used_within_a_minute(self):
        self.file.write("second")
        self.now[0] += 30
        self.assertEqual("first", str(self.token))
        self.now[0] += 30
        self.assertEqual("second", str(self.token))

    def test_a_refusal_reads_the_file_at_once(self):
        self.file.write("second")
        self.assertTrue(self.token.refused("first"))
        self.assertEqual("second", str(self.token))
        self.assertFalse(self.token.refused("second"), "the same token again: nothing new to try")

    def test_a_refusal_of_a_token_another_request_has_replaced_is_tried_again(self):
        """Another request's minute re-read may load the new token between this
        request's header and its 401."""
        self.file.write("second")
        self.now[0] += 60
        self.assertEqual("second", str(self.token))
        self.assertTrue(self.token.refused("first"))

    def test_a_file_briefly_empty_keeps_the_last_token(self):
        self.file.write("")
        self.now[0] += 60
        self.assertEqual("first", str(self.token))

    def test_no_file_is_no_token(self):
        """The local demo has no cluster."""
        token = SA_TOKEN.Token(os.path.join(os.path.dirname(self.file.path), "absent"))
        self.assertFalse(token)

    def test_its_text_never_shows_in_a_log(self):
        self.assertNotIn("first", repr(self.token))


class OnlyTheNewToken(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.seen.append(self.headers.get("Authorization"))
        good = self.headers.get("Authorization") == "Bearer second"
        payload = json.dumps({"items": []} if good else {"kind": "Status", "code": 401}).encode()
        self.send_response(200 if good else 401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class RefusedRequestTests(unittest.TestCase):
    def setUp(self):
        self.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), OnlyTheNewToken)
        self.api.daemon_threads = True
        self.api.seen = []
        threading.Thread(target=self.api.serve_forever, daemon=True).start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)
        host, port = self.api.server_address
        self.file = TokenFile(self, "first")
        self.enterContext(mock.patch.object(KUBE, "API", f"http://{host}:{port}"))
        # As server.py hands it to the client (before #1734: the text, read once).
        token = SA_TOKEN.Token(self.file.path) if SA_TOKEN else open(self.file.path).read().strip()
        self.enterContext(mock.patch.object(KUBE, "TOKEN", token))
        KUBE.close_connections()
        self.addCleanup(KUBE.close_connections)
        DEADLINE.end()

    def test_a_request_refused_after_the_kubelet_wrote_a_new_token_is_sent_again_with_it(self):
        self.file.write("second")
        self.assertEqual({"items": []}, KUBE.transport("GET", "/api/v1/nodes"))
        self.assertEqual(["Bearer first", "Bearer second"], self.api.seen)

    def test_a_refusal_with_no_new_token_is_answered_as_it_is(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            KUBE.transport("GET", "/api/v1/nodes")
        self.assertEqual(401, caught.exception.code)
        self.assertEqual(["Bearer first"], self.api.seen)


if __name__ == "__main__":
    unittest.main()
