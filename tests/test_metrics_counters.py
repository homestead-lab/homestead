"""/metrics counts what failed (#1793): failed jobs by kind, Kubernetes API
errors by code, responses by class and failed notifications by channel, and
gives Homestead's own memory. Each counter is read the way Prometheus reads
it, from the /metrics text, before and after the real thing happened: a job
store in a temporary folder, a Kubernetes API and a web server on loopback,
and the alert webhook, app webhook and push senders."""
import http.server
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from http.client import HTTPConnection
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.environ.get("HOMESTEAD_TEST_SERVER_DIR", str(Path(__file__).resolve().parents[1] / "server")))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import server  # noqa: F401  (binds the modules as the server does)
import homestead_alert_webhook as ALERT_WEBHOOK
import homestead_http as HTTP
import homestead_kube as KUBE
import homestead_metrics as METRICS
import homestead_operations as OPS
import homestead_outage as OUTAGE
import homestead_push as PUSH
import homestead_read_deadline as DEADLINE
from rebind import keep_bound

LINE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*(?:\{[^}]*\})?) (\S+)$")
CLUSTER_SOURCES = ("kube_api", "replicas", "loops", "jobs", "alerts", "nodes", "apps", "backups")


def scrape():
    """/metrics as Prometheus reads it: {series: value}, and {family: type}.
    The sources that read the cluster are left empty: none is reached here."""
    with mock.patch.dict(METRICS.READERS, {source: (lambda: []) for source in CLUSTER_SOURCES}):
        body = METRICS.build()
    values, types = {}, {}
    for line in body.splitlines():
        if line.startswith("# TYPE "):
            _, _, family, kind = line.split()
            types[family] = kind
        elif not line.startswith("#"):
            series, value = LINE.match(line).groups()
            values[series] = float(value)
    return values, types


def counted(series):
    return scrape()[0].get(series, 0)


class Counters(unittest.TestCase):
    def grew(self, series, action):
        """How much series grew while action ran."""
        before = counted(series)
        action()
        return counted(series) - before


class FailedJobs(Counters):
    SERIES = 'homestead_jobs_failed_total{kind="volume-restore"}'

    def setUp(self):
        self.enterContext(mock.patch.object(OPS, "DATA_DIR", self.enterContext(tempfile.TemporaryDirectory())))

    def start(self):
        return OPS.start("volume-restore", "Restore example-data",
                         {"kind": "PersistentVolumeClaim", "name": "example-data", "namespace": "lab"},
                         "/volumes", {"namespace": "lab", "name": "example-data"})["id"]

    def test_a_job_that_fails_is_counted_once_by_its_kind(self):
        job = self.start()
        self.assertEqual(1, self.grew(self.SERIES, lambda: OPS.record_phase(job, "failed", 40, "The restore failed")))
        # Written again with the next job, it is the same failure: not counted again.
        self.assertEqual(0, self.grew(self.SERIES, self.start))

    def test_a_write_handed_jobs_it_never_read_counts_none(self):
        # Another copy failed the job after this copy last read the store; a
        # transaction handed that list without reading counts nothing as its own.
        job = self.start()
        failed = [{**row, "status": "failed"} if row["id"] == job else row for row in OPS.stored()]

        def save_unread():
            with OPS.transaction() as txn:
                txn.save(failed)
        self.assertEqual(0, self.grew(self.SERIES, save_unread))
        self.assertEqual("failed", next(row for row in OPS.stored() if row["id"] == job)["status"])

    def test_a_job_that_succeeds_is_not_counted(self):
        job = self.start()
        self.assertEqual(0, self.grew(self.SERIES, lambda: OPS.record_phase(job, "copying", 40, "Copying")))

    def test_every_kind_the_code_knows_is_shown_at_0_before_it_fails(self):
        # A series born at 1 is missed by increase(): every kind is there first.
        values = scrape()[0]
        for kind in OPS.RESOLVERS:
            self.assertIn(f'homestead_jobs_failed_total{{kind="{kind}"}}', values)

    def test_a_kind_a_job_brings_is_shown_at_0_then_counted(self):
        series = 'homestead_jobs_failed_total{kind="example-kind"}'
        self.assertNotIn(series, scrape()[0])
        job = OPS.start("example-kind", "Example", {"kind": "Pod", "name": "example", "namespace": "lab"}, "/", {})["id"]
        self.assertEqual(0, scrape()[0][series])
        OPS.record_phase(job, "failed", 10, "It failed")
        self.assertEqual(1, scrape()[0][series])

    def test_the_counter_says_it_is_one(self):
        self.start()
        self.assertEqual("counter", scrape()[1]["homestead_jobs_failed_total"])


class Api(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, status):
        self.status = status       # None: read the request and never answer
        self.release = threading.Event()
        self.refuse_token = None   # answer 401 to a request sent with this token
        super().__init__(("127.0.0.1", 0), ApiHandler)


class ApiHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.server.status is None:
            self.server.release.wait(5)
            self.close_connection = True
            return
        body = b'{"kind": "Status", "message": "the API server is not ready"}'
        refused = self.headers.get("Authorization") == f"Bearer {self.server.refuse_token}"
        self.send_response(401 if refused else self.server.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class KubernetesErrors(Counters):
    def serve(self, status):
        api = Api(status)
        threading.Thread(target=api.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(api.server_close)
        self.addCleanup(api.shutdown)
        self.addCleanup(api.release.set)
        host, port = api.server_address
        self.enterContext(mock.patch.object(KUBE, "API", f"http://{host}:{port}"))
        self.enterContext(mock.patch.object(KUBE, "TOKEN", "t0ken"))
        KUBE.close_connections()
        self.addCleanup(KUBE.close_connections)
        DEADLINE.end()
        self.addCleanup(DEADLINE.end)
        return api

    def errors(self):
        return {k: v for k, v in scrape()[0].items() if k.startswith("homestead_kube_api_errors_total")}

    def read(self):
        with self.assertRaises(urllib.error.HTTPError):
            KUBE.kget("/api/v1/namespaces")

    def test_an_error_answer_is_counted_by_its_code(self):
        self.serve(503)
        self.assertEqual(1, self.grew('homestead_kube_api_errors_total{code="503"}', self.read))

    def test_a_success_is_not_counted(self):
        self.serve(200)
        before = scrape()[0]
        KUBE.kget("/api/v1/namespaces")
        after = scrape()[0]
        self.assertEqual({k: v for k, v in before.items() if k.startswith("homestead_kube_api_errors_total")},
                         {k: v for k, v in after.items() if k.startswith("homestead_kube_api_errors_total")})

    def test_none_and_the_usual_codes_are_shown_at_0_from_the_start(self):
        values = scrape()[0]
        for code in ("none", "500", "503", "504"):
            self.assertIn(f'homestead_kube_api_errors_total{{code="{code}"}}', values)

    def test_the_request_s_own_deadline_running_out_is_not_counted(self):
        self.serve(None)            # the API reads the request and never answers
        before = self.errors()
        DEADLINE.begin(0.3)         # the request has 0.3 s for its reads: kget's timeout is cut to it
        with self.assertRaises(TimeoutError):
            KUBE.kget("/api/v1/namespaces")
        DEADLINE.end()
        self.assertEqual(before, self.errors())

    def test_a_401_asked_again_with_a_new_token_is_not_counted(self):
        api = self.serve(200)
        api.refuse_token = "old-token"

        class Token:
            text = "old-token"

            def __str__(self):
                return self.text

            def refused(self, sent):
                self.text = "new-token"
                return sent != self.text
        self.enterContext(mock.patch.object(KUBE, "TOKEN", Token()))
        before = self.errors()
        KUBE.kget("/api/v1/namespaces")
        self.assertEqual(before, self.errors())

    def test_no_answer_is_counted_as_none(self):
        self.serve(200)
        closed = Api(200)
        address = closed.server_address
        closed.server_close()      # nothing listens there now
        self.enterContext(mock.patch.object(KUBE, "API", "http://%s:%d" % address))

        def read():
            with self.assertRaises(OSError):
                KUBE.kget("/api/v1/namespaces")
        self.assertEqual(1, self.grew('homestead_kube_api_errors_total{code="none"}', read))


class Page(HTTP.LimitedHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/broken":
            self.send_error(500)
            return
        if self.path == "/missing":
            self.send_error(404)
            return
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Responses(Counters):
    def get(self, path):
        listener = HTTP.BoundedHTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(listener.server_close)
        self.addCleanup(listener.shutdown)
        connection = HTTPConnection(*listener.server_address, timeout=3)
        self.addCleanup(connection.close)
        connection.request("GET", path)
        response = connection.getresponse()
        response.read()
        return response.status

    def test_each_answer_is_counted_by_its_class(self):
        for path, status, kind in (("/broken", 500, "5xx"), ("/missing", 404, "4xx"), ("/", 200, "2xx")):
            with self.subTest(status=status):
                self.assertEqual(1, self.grew(f'homestead_http_responses_total{{class="{kind}"}}',
                                              lambda: self.assertEqual(status, self.get(path))))

    def test_the_503_of_a_full_server_is_counted(self):
        listener = HTTP.BoundedHTTPServer(("127.0.0.1", 0), Page, max_connections=2, max_open=2)
        threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(listener.server_close)
        self.addCleanup(listener.shutdown)
        held = [socket.create_connection(listener.server_address, timeout=3) for _ in range(2)]
        for sock in held:
            self.addCleanup(sock.close)
        end = time.monotonic() + 3
        while listener.open < 2 and time.monotonic() < end:
            time.sleep(0.01)

        def excess():
            with socket.create_connection(listener.server_address, timeout=3) as sock:
                self.assertIn(b" 503 ", sock.recv(4096).split(b"\r\n", 1)[0])
        # Counting takes a moment here, so a 503 sent before it is counted is seen (#1907).
        slow = [lambda code: time.sleep(0.2), *HTTP.RESPONSE_SENT]
        with mock.patch.object(HTTP, "RESPONSE_SENT", slow):
            self.assertEqual(1, self.grew('homestead_http_responses_total{class="5xx"}', excess))

    def test_every_class_is_there_from_the_start(self):
        values = scrape()[0]
        for kind in ("1xx", "2xx", "3xx", "4xx", "5xx"):
            self.assertIn(f'homestead_http_responses_total{{class="{kind}"}}', values)


class FailedNotifications(Counters):
    def series(self, channel):
        return f'homestead_notifications_failed_total{{channel="{channel}"}}'

    def test_every_channel_is_there_from_the_start(self):
        values = scrape()[0]
        for channel in ("alert_webhook", "app_webhook", "push"):
            self.assertIn(self.series(channel), values)

    def test_an_alert_webhook_call_that_fails_is_counted(self):
        shared = {}
        self.enterContext(mock.patch.object(ALERT_WEBHOOK.LEADER_STATE, "put",
                                            side_effect=lambda section, value, **kw: shared.__setitem__(section, value)))
        self.enterContext(mock.patch.object(ALERT_WEBHOOK.LEADER_STATE, "get",
                                            side_effect=lambda section, *a, **kw: (shared.get(section), 0)))
        self.enterContext(mock.patch.object(ALERT_WEBHOOK, "load",
                                            return_value={"webhook": "https://example.com/hook", "format": "generic"}))
        self.enterContext(mock.patch.object(ALERT_WEBHOOK.OUTAGE, "post", side_effect=OSError("HTTP 500")))
        alert = {"id": 7, "at": 100, "phase": "raised", "key": "health:Node:node-1", "category": "outage",
                 "severity": "critical", "title": "Host node-1 is not ready", "body": "", "href": "/nodes",
                 "signals": {"condition": 1}, "event": False}
        self.assertEqual(1, self.grew(self.series("alert_webhook"),
                                      lambda: ALERT_WEBHOOK.deliver([alert], start=lambda run: run())))

    def test_an_app_webhook_call_that_fails_is_counted(self):
        done = threading.Event()
        self.enterContext(mock.patch.object(OUTAGE.LEADER_STATE, "put", side_effect=lambda *a, **kw: done.set()))
        self.enterContext(mock.patch.object(OUTAGE, "_annotations", side_effect=OSError("the API server is away")))

        def send():
            OUTAGE._send_later("https://example.com/hook", OUTAGE.payload(
                {"kind": "app", "ns": "lab", "name": "example-app"}, "down"))
            self.assertTrue(done.wait(10))
        self.assertEqual(1, self.grew(self.series("app_webhook"), send))

    def test_a_push_that_fails_is_counted_and_a_device_gone_is_not(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        keep_bound(self, PUSH)
        PUSH.bind(folder)
        for end in ("broken", "gone", "live"):
            PUSH.subscribe("me", {"endpoint": f"https://fcm.googleapis.com/{end}"}, ["outage"])
        answers = {"broken": 503, "gone": 410, "live": 201}
        self.assertEqual(1, self.grew(self.series("push"), lambda: PUSH.send(
            lambda row: True, poster=lambda endpoint, urgency: answers[endpoint.rsplit("/", 1)[1]])))


class ProcessMemory(unittest.TestCase):
    def test_homestead_s_own_memory_is_given(self):
        values, types = scrape()
        self.assertGreater(values["homestead_process_resident_bytes"], 1024 * 1024)
        self.assertEqual("gauge", types["homestead_process_resident_bytes"])
        self.assertEqual(1, values['homestead_metrics_source_up{source="process"}'])


class LabelsStayBounded(unittest.TestCase):
    # The counters module itself, imported here only: the rest of this file reads /metrics.
    def setUp(self):
        import homestead_counters
        self.counters = homestead_counters

    def test_values_past_the_cap_are_counted_as_other(self):
        family = self.counters.KUBE_ERRORS
        self.enterContext(mock.patch.dict(self.counters._counts, {family: {}}))
        for code in range(1000, 1000 + self.counters.MAX_VALUES + 5):
            self.counters.kube_error(code)
        values = {k: v for k, v in scrape()[0].items() if k.startswith(family)}
        self.assertEqual(5, values[f'{family}{{code="other"}}'])
        self.assertEqual(self.counters.MAX_VALUES + 1, len(values))

    def test_a_value_that_is_not_a_short_word_is_counted_as_other(self):
        family = self.counters.FAILED_JOBS
        self.enterContext(mock.patch.dict(self.counters._counts, {family: {}}))
        self.counters.job_failed('Bad "kind"\nwith words')
        values = scrape()[0]
        self.assertEqual(1, values[f'{family}{{kind="other"}}'])
        self.assertFalse([k for k in values if "Bad" in k or "words" in k])

    def test_no_kind_or_code_outside_a_short_word_and_no_more_than_the_cap(self):
        values = scrape()[0]
        for series in values:
            for name, value in re.findall(r'([a-z_]+)="([^"]*)"', series):
                if name in ("kind", "code", "class", "channel"):
                    self.assertRegex(value, r"^[a-z0-9][a-z0-9_-]{0,39}$", series)


if __name__ == "__main__":
    unittest.main()
