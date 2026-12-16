"""A request that fails unexpectedly (#1733), through the real HTTP handler.

Every 500 leaves one line and its traceback in Homestead's log, under a short
reference the person is shown. Errors Homestead raises on purpose keep their
words; a network fault says what could not be reached; any other crash reads
"Something went wrong". A request missing a body
field is the request's fault: 400, naming the field."""
import contextlib
import http.client
import io
import json
import socket
import socketserver
import sys
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_fleet as FLEET
import homestead_hostrun as HOSTRUN
import homestead_http as HTTP
import homestead_kube as KUBE
import homestead_routes as MODULE_ROUTES
import homestead_workloads as WORKLOADS
import server
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster

CSRF = {"X-Homestead-Auth": "1", "Content-Type": "application/json"}


def setUpModule():
    unittest.enterModuleContext(no_cluster())


class Served(unittest.TestCase):
    """A real server.H on 127.0.0.1:0, signed in as an admin."""

    def setUp(self):
        listener = HTTP.BoundedHTTPServer(("127.0.0.1", 0), server.H)
        threading.Thread(target=listener.serve_forever, daemon=True).start()
        self.addCleanup(listener.server_close)
        self.addCleanup(listener.shutdown)
        self.address = listener.server_address
        self.enterContext(mock.patch.object(server.CFACCESS, "enabled", return_value=False))
        self.enterContext(mock.patch.object(server.H, "log_error"))
        self.enterContext(mock.patch.object(
            server.H, "_who", side_effect=lambda: {"user": "ada", "role": "admin", "stale": False}))
        self.log = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.log))

    def crash(self, method, path, error):
        """The route for (method, path) raises error, wherever it is looked up."""
        find = MODULE_ROUTES.find

        def found(m, p):
            route = find(m, p)
            if route is not None and (m, p) == (method, path):
                def boom(request):
                    raise error
                return route._replace(handler=boom)
            return route
        self.enterContext(mock.patch.object(MODULE_ROUTES, "find", side_effect=found))

    def request(self, method, path, body=None):
        client = http.client.HTTPConnection(*self.address, timeout=5)
        try:
            client.request(method, path, body=None if body is None else json.dumps(body), headers=CSRF)
            response = client.getresponse()
            return response.status, json.loads(response.read() or b"null")
        finally:
            client.close()


class UnexpectedErrors(Served):
    def test_a_crash_answers_a_plain_message_with_a_reference_and_logs_the_traceback(self):
        self.crash("POST", "/api/restart", KeyError("internal_field"))
        status, body = self.request("POST", "/api/restart", {"ns": "lab", "name": "web"})
        self.assertEqual(500, status)
        self.assertRegex(body["ref"], r"^[0-9a-f]{6}$")
        self.assertEqual(f"Something went wrong (ref {body['ref']}). The details are in Homestead's log.", body["error"])
        self.assertNotIn("internal_field", body["error"])
        log = self.log.getvalue()
        self.assertIn(f"error ref={body['ref']} POST /api/restart KeyError", log)
        self.assertIn("Traceback (most recent call last)", log)
        self.assertIn("internal_field", log)

    def test_an_error_homestead_raises_on_purpose_keeps_its_words(self):
        self.crash("POST", "/api/restart", RuntimeError("Longhorn's volumes could not be read: timed out"))
        status, body = self.request("POST", "/api/restart", {"ns": "lab", "name": "web"})
        self.assertEqual(500, status)
        self.assertEqual(f"Longhorn's volumes could not be read: timed out (ref {body['ref']})", body["error"])
        self.assertIn(f"error ref={body['ref']} POST /api/restart RuntimeError", self.log.getvalue())

    def test_an_error_class_of_homestead_s_own_keeps_its_words(self):
        self.crash("POST", "/api/restart", FLEET.Unreachable("the other Homestead did not answer"))
        status, body = self.request("POST", "/api/restart", {"ns": "lab", "name": "web"})
        self.assertEqual(500, status)
        self.assertTrue(body["error"].startswith("the other Homestead did not answer (ref "), body)

    def test_a_get_and_a_delete_crash_are_logged_the_same_way(self):
        for method, path in (("GET", "/api/logs"), ("DELETE", "/api/workload/lab/web")):
            route = MODULE_ROUTES.find(method, path)
            self.assertIsNotNone(route, path)
            with self.subTest(method=method):
                self.log.truncate(0)
                with mock.patch.object(MODULE_ROUTES, "find",
                                       return_value=route._replace(handler=mock.Mock(side_effect=AttributeError("x")))):
                    status, body = self.request(method, path)
                self.assertEqual(500, status)
                self.assertIn("Something went wrong (ref ", body["error"])
                self.assertIn(f"error ref={body['ref']} {method} {path} AttributeError", self.log.getvalue())

    def test_the_log_line_leaves_the_query_out_and_masks_an_address_login(self):
        self.crash("GET", "/api/logs", OSError("could not reach https://user:hunter2@example.com/x"))
        status, body = self.request("GET", "/api/logs?token=abc")
        self.assertEqual(500, status)
        log = self.log.getvalue()
        self.assertIn(f"error ref={body['ref']} GET /api/logs OSError", log)
        self.assertNotIn("token=abc", log)
        self.assertNotIn("hunter2", log)


class NetworkFaults(Served):
    """A fault on the way to the cluster or a host keeps a plain message saying
    what could not be reached, not the generic crash text (#1733)."""
    def read_the_cluster(self, error):
        """GET /api/logs reads the cluster through homestead_kube, whose request fails with error."""
        self.enterContext(mock.patch.object(KUBE, "_request", side_effect=error))
        route = MODULE_ROUTES.find("GET", "/api/logs")
        self.enterContext(mock.patch.object(MODULE_ROUTES, "find", return_value=route._replace(
            handler=lambda request: KUBE.kget("/api/v1/namespaces/lab/pods/web"))))
        return self.request("GET", "/api/logs")

    def test_a_cluster_api_timeout_says_it_could_not_reach_the_cluster_api_in_time(self):
        status, body = self.read_the_cluster(TimeoutError("timed out"))
        self.assertEqual(500, status)
        self.assertEqual(f"Homestead could not reach the cluster API in time (ref {body['ref']})", body["error"])
        log = self.log.getvalue()
        self.assertIn(f"error ref={body['ref']} GET /api/logs TimeoutError", log)
        self.assertIn("Traceback (most recent call last)", log)

    def test_a_refused_cluster_connection_says_it_could_not_reach_the_cluster_api(self):
        status, body = self.read_the_cluster(ConnectionRefusedError(111, "Connection refused"))
        self.assertEqual((500, f"Homestead could not reach the cluster API (ref {body['ref']})"),
                         (status, body["error"]))

    def test_a_url_error_from_elsewhere_says_it_could_not_reach_a_service(self):
        self.crash("GET", "/api/logs", urllib.error.URLError(OSError(113, "No route to host")))
        status, body = self.request("GET", "/api/logs")
        self.assertEqual((500, f"Homestead could not reach a service it needed (ref {body['ref']})"),
                         (status, body["error"]))

    def test_a_host_script_that_ran_too_long_keeps_homestead_s_words(self):
        """hostrun re-raises the exec's ExecTimeout (a TimeoutError) with what
        happened on the host: the host was reached, so its words stay."""
        def exec_in(*args, **kwargs):
            raise HOSTRUN.POD_EXEC.ExecTimeout("timed out", b"", "", 5)

        def kget(path, *args, **kwargs):
            return {"items": []} if "labelSelector" in path else {"status": {"phase": "Running"}}
        for name, value in (("kget", kget), ("ksend", lambda *a, **k: {}), ("exec_in", exec_in), ("NS", "homestead")):
            self.enterContext(mock.patch.object(HOSTRUN, name, value, create=True))
        route = MODULE_ROUTES.find("GET", "/api/logs")
        self.enterContext(mock.patch.object(MODULE_ROUTES, "find", return_value=route._replace(
            handler=lambda request: HOSTRUN.run("node-1", "true", timeout=5))))
        status, body = self.request("GET", "/api/logs")
        self.assertEqual(500, status)
        self.assertTrue(body["error"].startswith("The script on node-1 did not finish within 5 seconds"), body)
        self.assertIn("what it changed on node-1 before then stays changed", body["error"])
        self.assertNotIn("could not reach", body["error"])

    def test_a_file_error_is_not_a_network_fault(self):
        self.crash("GET", "/api/logs", FileNotFoundError(2, "No such file or directory"))
        status, body = self.request("GET", "/api/logs")
        self.assertEqual(500, status)
        self.assertIn("Something went wrong (ref ", body["error"])

class ClientGone(Served):
    def test_a_client_that_went_away_while_answered_is_not_logged_as_an_error(self):
        mine, theirs = socket.socketpair()
        self.addCleanup(mine.close)
        theirs.close()
        writer = socketserver._SocketWriter(mine)

        def answer(request):
            for _ in range(64):     # the first writes may land in the buffer
                writer.write(b"x" * 65536)
        route = MODULE_ROUTES.find("GET", "/api/logs")
        self.enterContext(mock.patch.object(MODULE_ROUTES, "find", return_value=route._replace(handler=answer)))
        with self.assertRaises((http.client.RemoteDisconnected, ConnectionResetError)):
            self.request("GET", "/api/logs")
        self.assertNotIn("error ref=", self.log.getvalue())

class MissingBodyFields(Served):
    def test_restart_without_a_namespace_is_a_bad_request_naming_the_field(self):
        status, body = self.request("POST", "/api/restart", {})
        self.assertEqual((400, {"error": "ns is required"}), (status, body))
        self.assertNotIn("Traceback", self.log.getvalue())

    def test_cordon_without_a_host_is_a_bad_request_naming_the_field(self):
        status, body = self.request("POST", "/api/node/cordon", {"cordon": True})
        self.assertEqual((400, {"error": "node is required"}), (status, body))

    def test_a_key_error_raised_deeper_in_the_handler_is_still_a_logged_crash(self):
        # Only a field the request lacks is the request's fault; a KeyError
        # from Homestead's own data is a fault to find in the log.
        with mock.patch.object(WORKLOADS, "restart_workload", side_effect=KeyError("spec")):
            status, body = self.request("POST", "/api/restart", {"ns": "lab", "name": "web"})
        self.assertEqual(500, status)
        self.assertIn(f"error ref={body['ref']} POST /api/restart KeyError", self.log.getvalue())


if __name__ == "__main__":
    unittest.main()
