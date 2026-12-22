"""One signed request to a host's drive-health helper is good once, on that
host; and Homestead and the helper understand each other while only one of them
has been updated.

The helper runs behind a real HTTP server here, and Homestead's real client
asks it. The earlier release's two sides are kept below as they were."""
import hashlib
import hmac
import importlib.util
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import homestead_node_probes as PROBES
import homestead_smart as SMART
from homestead_http import BoundedHTTPServer
sys.path.insert(0, str(ROOT / "tests"))
from rebind import keep_bound

KEY = b"test-signing-key"
POD = {"spec": {"nodeName": "node-1"},
       "status": {"phase": "Running", "podIP": "192.0.2.9", "containerStatuses": [{"name": "smart", "ready": True}]}}
START = {"node": "node-1", "disk": "sda", "test": "short"}


def signed_as_before(message):
    """Homestead's headers in the release before the one-time value."""
    stamp = str(int(time.time()))
    return {"X-Homestead-Time": stamp,
            "X-Homestead-Signature": hmac.new(KEY, stamp.encode() + b"." + message, hashlib.sha256).hexdigest()}


def load_helper(store, node="node-1"):
    spec = importlib.util.spec_from_file_location("smart_helper_signing", ROOT / "server" / "probe" / "smart.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.AUTH_STORE, module.NODE = store, node
    module.disks = lambda: [("sda", "/host/dev/sda")]
    module.report = lambda name, path, wake=True: {"name": name, "available": True, "supported_tests": ["short"]}
    module.device_type = lambda name: "sat"
    module.started = []
    module.run = lambda args, timeout=15: module.started.append(args) or (0, {}, "")
    return module


def earlier(module):
    """The helper of the release before: it knows no one-time value, and its answers do not name a form."""
    def refusal(raw, headers, reading):
        good = module.signature_ok(raw, headers.get("X-Homestead-Time", ""), headers.get("X-Homestead-Signature", ""))
        return "" if good else "request signature is invalid"

    def send_json(self, code, value):
        raw = json.dumps(value, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    module.refusal, module.H.send_json = refusal, send_json
    return module


class Base(unittest.TestCase):
    def setUp(self):
        keep_bound(self, SMART, SMART.NAMES)
        SMART.bind(lambda path: {"items": [POD]}, "lab", lambda: KEY)
        SMART.reset()
        self.addCleanup(SMART.reset)
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.store = str(Path(folder) / "key")
        Path(self.store).write_bytes(KEY)
        self.enterContext(mock.patch.object(SMART.SHARED, "DIR", folder))
        self.sent = []          # the headers of each request Homestead sent
        self.held = None        # with captured(): the requests kept from the helper

    def serve(self, module):
        """The helper on a real socket, reached where Homestead looks for it."""
        server = BoundedHTTPServer(("127.0.0.1", 0), module.H, max_connections=8)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()

        def stop():
            server.shutdown()
            server.server_close()
            thread.join(5)
        self.addCleanup(stop)
        self.address = f"http://127.0.0.1:{server.server_address[1]}"
        real = urllib.request.urlopen

        def urlopen(request, timeout=None):
            if isinstance(request, str):
                request = urllib.request.Request(request)
            self.sent.append(dict(request.header_items()))
            if self.held is not None:
                self.held.append((dict(request.header_items()), request.data))
                raise urllib.error.URLError("held back")
            request.full_url = request.full_url.replace("http://192.0.2.9:9100", self.address)
            return real(request, timeout=timeout)
        self.enterContext(mock.patch.object(SMART.urllib.request, "urlopen", urlopen))
        return module

    def captured(self, body=None):
        """(headers, body) of the request Homestead makes, which the helper has not seen."""
        self.held = []
        with self.assertRaises(urllib.error.URLError):
            SMART._request("node-1", body=body)
        (request,), self.held = self.held, None
        return request

    def post(self, headers, path="/", body=None):
        """(status, answer) of a request sent as it is."""
        request = urllib.request.Request(self.address + path, data=body, headers=headers, method="POST" if body else "GET")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=10) as answer:
                return answer.status, json.loads(answer.read())
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.loads(error.read())


class PairingTests(Base):
    """Homestead and the helper, each from this release or the one before."""

    def test_both_from_this_release(self):
        helper = self.serve(load_helper(self.store))
        self.assertEqual("sda", SMART.disk("node-1", "sda")["name"])
        self.assertEqual(["sda"], list(PROBES._smart(POD)))
        SMART._request("node-1", body=START)
        self.assertEqual(1, len(helper.started))
        self.assertEqual(3, len(self.sent), "asked once each")
        self.assertTrue(all("X-homestead-once" in headers for headers in self.sent))

    def test_this_homestead_and_an_earlier_helper(self):
        helper = self.serve(earlier(load_helper(self.store)))
        self.assertEqual(["sda"], [row["name"] for row in SMART.inventory("node-1")["disks"]])
        self.assertEqual("sda", SMART.disk("node-1", "sda")["name"])
        self.assertEqual(["sda"], list(PROBES._smart(POD)), "the background reads too")
        SMART._request("node-1", body=START)
        self.assertEqual(1, len(helper.started), "a self-test starts, once")
        self.assertEqual([True, False] * 4, ["X-homestead-once" in headers for headers in self.sent])

    def test_an_earlier_homestead_and_this_helper(self):
        helper = self.serve(load_helper(self.store))
        code, answer = self.post(signed_as_before(b"GET /"))
        self.assertEqual((200, ["sda"]), (code, [row["name"] for row in answer["disks"]]))
        self.assertEqual(200, self.post(signed_as_before(b"GET /?disk=sda"), "/?disk=sda")[0])
        raw = json.dumps(START).encode()
        code, answer = self.post(signed_as_before(raw), body=raw)
        self.assertEqual(403, code)
        self.assertIn("Update Homestead", answer["error"])
        self.assertEqual([], helper.started)

    def test_both_from_the_release_before(self):
        self.serve(earlier(load_helper(self.store)))
        self.assertEqual(200, self.post(signed_as_before(b"GET /"))[0])


class OnceTests(Base):
    """Each request here is one Homestead's own client made, sent as it was."""

    def setUp(self):
        super().setUp()
        self.helper = self.serve(load_helper(self.store))

    def test_a_request_is_answered_once(self):
        for body in (None, START):
            with self.subTest(body=body):
                headers, raw = self.captured(body)
                self.assertEqual(200, self.post(headers, body=raw)[0])
                self.assertEqual((403, {"error": "request signature is invalid"}), self.post(headers, body=raw))
        self.assertEqual(1, len(self.helper.started))

    def test_the_same_request_at_the_same_time_is_answered_once(self):
        (headers, _), codes = self.captured(), []
        threads = [threading.Thread(target=lambda: codes.append(self.post(headers)[0])) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual([200] + [403] * 5, sorted(codes))

    def test_a_request_for_another_host_is_refused(self):
        headers, _ = self.captured()
        self.serve(load_helper(self.store, node="node-2"))
        self.assertEqual(403, self.post(headers)[0])

    def test_a_request_for_another_path_or_without_its_one_time_value_is_refused(self):
        headers, _ = self.captured()
        self.assertEqual(403, self.post(headers, "/?disk=sda")[0])
        self.assertEqual(403, self.post({k: v for k, v in headers.items() if k != "X-homestead-once"})[0])
        self.assertEqual(403, self.post(dict(headers, **{"X-homestead-once": "x"}))[0])
        self.assertEqual(200, self.post(headers)[0], "a refused request does not use it up")

    def test_a_refusal_by_this_helper_is_not_asked_again_in_the_earlier_form(self):
        Path(self.store).write_bytes(b"another key")
        with self.assertRaisesRegex(ValueError, "request signature is invalid"):
            SMART.inventory("node-1")
        self.assertEqual(1, len(self.sent))

    def test_values_are_forgotten_once_their_time_is_over(self):
        now = [1000.0]
        self.helper._clock = lambda: now[0]
        self.assertTrue(self.helper.first_use("a"))
        now[0] += self.helper.USED_SECONDS
        self.assertFalse(self.helper.first_use("a"))
        now[0] += 1
        self.assertTrue(self.helper.first_use("b"))
        self.assertEqual(["b"], list(self.helper._used))
        with mock.patch.object(self.helper, "USED_MOST", 1):
            self.assertFalse(self.helper.first_use("c"), "bounded")


class WithoutAKeyTests(Base):
    def test_the_background_read_goes_unsigned_and_the_helper_refuses_it(self):
        self.serve(load_helper(self.store))
        SMART.signing_key = mock.Mock(side_effect=OSError("no key"))
        self.assertIsNone(PROBES._smart(POD))
        self.assertEqual(1, len(self.sent))


if __name__ == "__main__":
    unittest.main()
