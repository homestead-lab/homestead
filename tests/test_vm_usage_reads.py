"""Where the VMs' disk traffic is read from, and how long that may take: the
pods of KubeVirt's own virt-handler DaemonSet, over a real local HTTPS socket,
on a thread of its own so the pages' cycle goes on meanwhile."""
import http.server
import ssl
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_kube as K
import homestead_kube_metrics as METRICS
import homestead_vmusage as U
from fakes.kube import Kube
from rebind import keep_bound
from test_real_answers import _certificate

VM = ("lab", "pihole")


def counters(read, written, name="pihole"):
    return (f'kubevirt_vmi_storage_read_traffic_bytes_total{{drive="root",name="{name}",namespace="lab"}} {read}\n'
            f'kubevirt_vmi_storage_write_traffic_bytes_total{{drive="root",name="{name}",namespace="lab"}} {written}\n')


def kubevirt(ns="kubevirt", phase="Deployed", observed="5d1c8f0e", target="5d1c8f0e"):
    """KubeVirt's settings object, with the status its operator writes."""
    status = {"phase": phase, "targetDeploymentID": target, "observedDeploymentID": observed}
    return {"apiVersion": "kubevirt.io/v1", "kind": "KubeVirt", "metadata": {"name": "kubevirt", "namespace": ns, "uid": f"kv-{ns}"},
            "status": {key: value for key, value in status.items() if value}}


def daemonset(ns="kubevirt", name="virt-handler", uid="ds-1"):
    return {"apiVersion": "apps/v1", "kind": "DaemonSet",
            "metadata": {"name": name, "namespace": ns, "uid": uid, "labels": {"kubevirt.io": "virt-handler"}}}


def handler(node, ip, ns="kubevirt", uid="ds-1", owner="virt-handler", **reference):
    """A virt-handler pod with the fields a v1.9.1 cluster gives it."""
    owners = [{"apiVersion": "apps/v1", "kind": "DaemonSet", "name": owner, "uid": uid,
               "controller": True, "blockOwnerDeletion": True, **reference}] if uid else []
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": f"handler-{node}", "namespace": ns, "labels": {"kubevirt.io": "virt-handler"},
                         "ownerReferences": owners},
            "spec": {"nodeName": node}, "status": {"phase": "Running", "podIP": ip}}


class Cluster(unittest.TestCase):
    def setUp(self):
        keep_bound(self, U)
        for name, value in (("_readings", []), ("_note", {"io": ""})):
            self.enterContext(mock.patch.object(U, name, value))
        # No metrics-server here: only disk traffic is looked at.
        self.enterContext(mock.patch.object(METRICS, "read", lambda *a, **k: ([], {"state": "absent"})))

    def cluster(self, *objects):
        kube = self.enterContext(Kube(*objects))
        U.bind(K.kget)
        return kube

    def asked(self, answers=None, now=1000):
        """The addresses one sample asks; answers[ip] is what each gives."""
        seen = []

        def fetch(ip):
            seen.append(ip)
            return (answers or {}).get(ip, "")
        U.sample(fetch=fetch, now=now)
        return sorted(seen)


class WhichPodsTests(Cluster):
    def test_only_the_handlers_kubevirt_runs_are_asked(self):
        self.cluster(kubevirt(), daemonset(), handler("n1", "192.0.2.1"), handler("n2", "192.0.2.2"),
                     daemonset("lab", uid="ds-lab"), handler("n1", "192.0.2.50", ns="lab", uid="ds-lab"),
                     handler("n3", "192.0.2.51", ns="lab", uid="ds-1"),        # names the owner from elsewhere
                     handler("n4", "192.0.2.52", uid=None),                    # no owner
                     handler("n5", "192.0.2.53", uid="ds-earlier"),            # another DaemonSet's uid
                     handler("n6", "192.0.2.54", controller=False))
        self.assertEqual(["192.0.2.1", "192.0.2.2"], self.asked())

    def test_handlers_are_found_wherever_kubevirt_is_installed(self):
        for ns in ("kubevirt", "harvester-system", "virtualization"):
            with self.subTest(ns=ns), Kube(kubevirt(ns), daemonset(ns), handler("n1", "192.0.2.1", ns=ns),
                                           handler("n2", "192.0.2.50", ns="lab")):
                U.bind(K.kget)
                self.assertEqual(["192.0.2.1"], self.asked())

    def test_without_kubevirt_no_pod_is_asked(self):
        for what, kube in (("not installed", Kube(handler("n1", "192.0.2.50", ns="lab"), absent_groups=("kubevirt.io",))),
                           ("removed", Kube(handler("n1", "192.0.2.50", ns="lab")))):
            with self.subTest(what), kube:
                U.bind(K.kget)
                self.assertEqual([], self.asked())
                self.assertEqual(({}, "no virt-handler found to read disk traffic from"), U.usage(now=1000))

    def test_only_a_kubevirt_its_operator_has_deployed_counts(self):
        waiting = kubevirt("lab", phase="", observed="", target="")
        installing = kubevirt("lab", phase="Deploying", observed="")
        for what, unfinished in (("no status", waiting), ("being installed", installing)):
            for deployed in ([], [kubevirt(), daemonset(), handler("n1", "192.0.2.1")]):
                with self.subTest(what, beside_a_deployed_one=bool(deployed)), \
                        Kube(unfinished, daemonset("lab", uid="ds-lab"),
                             handler("n2", "192.0.2.50", ns="lab", uid="ds-lab"), *deployed):
                    U.bind(K.kget)
                    self.assertEqual(["192.0.2.1"] if deployed else [], self.asked())

    def test_a_kubevirt_being_upgraded_still_counts(self):
        # The operator keeps the last deployment it observed until the new one
        # is up; the phase is Deployed throughout.
        self.cluster(kubevirt(target="9b7e2a41"), daemonset(), handler("n1", "192.0.2.1"))
        self.assertEqual(["192.0.2.1"], self.asked())

    def test_readings_carry_on_through_a_kubevirt_upgrade(self):
        # The operator rolls the DaemonSet host by host, or makes it again
        # under a new uid: the next sample asks the pods there are then.
        kube = self.cluster(kubevirt(), daemonset(), handler("n1", "192.0.2.1"))
        self.asked({"192.0.2.1": counters(0, 0)}, now=1000)
        kube.discard("/api/v1/namespaces/kubevirt/pods/handler-n1")
        kube.discard("/apis/apps/v1/namespaces/kubevirt/daemonsets/virt-handler")
        kube.add(daemonset(uid="ds-2"))
        kube.add(handler("n1", "192.0.2.9", uid="ds-2"))
        self.assertEqual(["192.0.2.9"], self.asked({"192.0.2.9": counters(3000, 600)}, now=1030))
        self.assertEqual({"read_bps": 100, "write_bps": 20}, U.usage(now=1031)[0][VM])

    def test_a_cluster_that_does_not_answer_is_not_called_one_without_kubevirt(self):
        for path in ("/apis/kubevirt.io/v1/kubevirts", "/apis/apps/v1/namespaces/kubevirt/daemonsets",
                     "/api/v1/namespaces/kubevirt/pods"):
            for code in (403, 500):
                with self.subTest(path, code=code), Kube(kubevirt(), daemonset(), handler("n1", "192.0.2.1")) as kube:
                    U.bind(K.kget)
                    kube.fail(path, code, times=9)
                    self.assertEqual([], self.asked())
                    self.assertIn("could not be read", U.usage(now=1000)[1])


class NoAnswerTests(Cluster):
    def test_a_host_that_stops_answering_shows_no_reading(self):
        for others in (0, 1):
            with self.subTest(other_hosts=others):
                U._readings.clear()
                self.cluster(kubevirt(), daemonset(), handler("n1", "192.0.2.1"),
                             *[handler("n2", "192.0.2.2")] * others)

                def fetch(ip, count, up=True):
                    if ip == "192.0.2.1" and not up:
                        raise OSError("connection refused")
                    return counters(count, count, "pihole" if ip == "192.0.2.1" else "other")
                for now, up, shown in ((1000, True, False), (1030, True, True), (1060, False, False),
                                       (1090, True, False), (1120, True, True)):
                    U.sample(fetch=lambda ip: fetch(ip, now, up), now=now)
                    got, note = U.usage(now=now + 1)
                    self.assertEqual(shown, VM in got, f"at {now}")
                    self.assertEqual(not up, "n1 did not answer" in note)


class Answers(http.server.BaseHTTPRequestHandler):
    """virt-handler's /metrics on each loopback address: server.answers[ip]
    writes the body."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.end_headers()          # no length: the end of the answer is the end of the connection
        try:
            self.server.answers[self.connection.getsockname()[0]](self)
        except OSError:
            pass                    # the reader gave up


def whole(text):
    return lambda request: request.wfile.write(text.encode())


class OverASocketTests(Cluster):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*_certificate(folder.name))
        cls.server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Answers)
        cls.server.daemon_threads = True
        cls.server.block_on_close = False
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True, do_handshake_on_connect=False)
        threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        super().setUp()
        self.over = threading.Event()
        self.addCleanup(self.over.set)
        self.enterContext(mock.patch.object(U, "PORT", self.server.server_address[1]))

    def hosts(self, **answers):
        """One virt-handler per host, at 127.0.0.2 and up, giving answers[host]."""
        ips = {host: f"127.0.0.{i}" for i, host in enumerate(answers, 2)}
        self.server.answers = {ips[host]: answer for host, answer in answers.items()}
        self.cluster(kubevirt(), daemonset(), *(handler(host, ip) for host, ip in ips.items()))

    def trickle(self, seconds):
        """A valid answer that keeps coming, a byte at a time."""
        def answer(request):
            end = time.monotonic() + seconds
            while time.monotonic() < end and not self.over.wait(0.05):
                request.wfile.write(b"#")
                request.wfile.flush()
            request.wfile.write(("\n" + counters(1, 1, "slow")).encode())
        return answer

    def test_a_slow_answer_ends_in_time_and_the_other_hosts_are_read(self):
        self.hosts(n1=whole(counters(0, 0)), n2=self.trickle(6))
        with mock.patch.object(U, "SECONDS", 1, create=True):
            started = time.monotonic()
            U.sample(now=1000)
            self.assertLess(time.monotonic() - started, 4)
            self.hosts(n1=whole(counters(3000, 600)), n2=self.trickle(0))
            U.sample(now=1030)
        got = U.usage(now=1031)[0]
        self.assertEqual({"read_bps": 100, "write_bps": 20}, got[VM])
        self.assertNotIn(("lab", "slow"), got, "no reading, not a zero")

    def test_an_answer_past_the_limit_is_given_up_and_its_host_named(self):
        self.hosts(n1=whole(counters(0, 0)), n2=whole(counters(0, 0, "big") + "# padding\n" * 30_000))
        with mock.patch.object(U, "LIMIT", 100 << 10, create=True):
            U.sample(now=1000)
        self.assertEqual("virt-handler on n2 did not answer, so disk traffic there is unknown", U.usage(now=1000)[1])

    def test_a_full_host_s_answer_is_read_whole(self):
        # 200 VMs, on a host set to take that many pods, at 250 series each
        # (some 8 MB, an estimate: no real host's answer has been measured).
        series = "".join(f'kubevirt_vmi_made_up_{i}_total{{kubernetes_vmi_label_app="x",name="vm-%d",namespace="lab",'
                         f'node="n1",owner="None",state="running",workload="none"}} 1.234567e+09\n' for i in range(250))
        text = "".join(series.replace("%d", str(vm)) + counters(vm, vm, f"vm-{vm}") for vm in range(200))
        self.assertGreater(len(text), 7 << 20)
        self.assertLess(len(text), U.LIMIT * 2 / 3, "there is room to spare")
        self.hosts(n1=whole(text))
        U.sample(now=1000)
        U.sample(now=1030)
        self.assertEqual(("", 200), (U.usage(now=1031)[1], len(U.usage(now=1031)[0])))

    def test_the_pages_cycle_goes_on_while_a_host_answers_slowly(self):
        import server
        OV = server.OVERVIEW_ROUTES
        self.hosts(n1=self.trickle(4))
        cycles, three = [], threading.Event()

        class Stop(Exception):
            pass

        def tick(*args, **kwargs):
            cycles.append(time.monotonic())
            if len(cycles) >= 3:
                three.set()

        def rest(seconds):
            if three.is_set():
                raise Stop

        def loop():
            try:
                OV._sampler()
            except Stop:
                pass
        with mock.patch.object(OV.PAGES, "tick", tick), mock.patch.object(OV.PAGES, "sleep", rest), \
                mock.patch.object(OV, "page_inputs", dict), mock.patch.object(OV, "page_builders", list):
            thread = threading.Thread(target=loop, daemon=True)
            started = time.monotonic()
            thread.start()
            ticked = three.wait(2)
            self.over.set()         # the host finishes its answer
            thread.join(10)
            self.assertTrue(ticked, "the pages waited for VM usage")
            self.assertLess(cycles[2] - started, 2)
            end = time.monotonic() + 10
            while not U._readings and time.monotonic() < end:
                time.sleep(0.01)
        self.assertEqual([("lab", "slow")], [vm for reading in U._readings for vm in reading["io"]],
                         "the reading still arrives, once")


class OneAtATimeTests(unittest.TestCase):
    def test_a_sample_is_not_started_while_the_last_one_runs(self):
        go, done, running = threading.Event(), threading.Semaphore(0), []

        def sample():
            running.append(1)
            go.wait(10)
            done.release()
            if len(running) == 1:
                raise OSError("a sample that fails does not stop the ones after it")
        with mock.patch.object(U, "sample", sample), mock.patch("builtins.print"):
            self.assertEqual([True, False, False], [U.sample_apart() for _ in range(3)])
            go.set()
            self.assertTrue(done.acquire(timeout=10))
            end = time.monotonic() + 10
            while not U.sample_apart() and time.monotonic() < end:
                time.sleep(0.01)
            self.assertTrue(done.acquire(timeout=10), "the next one starts once it has ended")
        self.assertEqual(2, len(running))


if __name__ == "__main__":
    unittest.main()
