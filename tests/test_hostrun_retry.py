"""A host just back can show its helper Running before the API server reaches
its kubelet: the exec is refused and nothing ran, so it is tried again. Seen
on RKE2 in the release suite, after a host failed and came back."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_pod_exec as POD_EXEC
import homestead_hostrun as HOSTRUN
import homestead_kube as K
from fakes.kube import Kube


class Cluster:
    """The exec answers. The API is the shared fake (tests/fakes/kube.py), where a
    helper pod that is made starts Running, as it does once its node is up."""

    def __init__(self, answers):
        self.answers, self.calls = list(answers), 0
        self.pods, self.argvs = [], []

    def send(self, method, path, body=None, **kw):
        result = K.ksend(method, path, body, **kw)
        if method == "POST" and path.endswith("/pods"):
            self.pods.append(body)
            K.ksend("PATCH", f"{path}/{body['metadata']['name']}/status", {"status": {"phase": "Running"}},
                    ctype="application/merge-patch+json")
        return result

    def exec_in(self, *args, **kwargs):
        self.calls += 1
        self.argvs.append(args[2])
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer, ""


class RetryTests(unittest.TestCase):
    def run_with(self, *answers):
        cluster = Cluster(answers)
        self.enterContext(Kube())
        self.enterContext(mock.patch.multiple(HOSTRUN, kget=HOSTRUN.kget, ksend=HOSTRUN.ksend,
                                              exec_in=HOSTRUN.exec_in, NS=HOSTRUN.NS))
        HOSTRUN.bind(K.kget, cluster.send, cluster.exec_in, "lab")
        paused = []
        try:
            return HOSTRUN.run("node-2", "echo ok", sleep=paused.append), cluster, paused
        except Exception as error:
            return error, cluster, paused

    def test_a_refused_exec_is_tried_again_until_the_kubelet_answers(self):
        refused = POD_EXEC.ExecRefused("Kubernetes refused to run a command in homestead-host-node-2 (HTTP/1.1 500)")
        result, cluster, paused = self.run_with(refused, refused, b"ok\n")
        self.assertEqual(("ok\n", ""), result)
        self.assertEqual(3, cluster.calls)
        self.assertEqual([HOSTRUN.EXEC_PAUSE] * 2, paused)
        self.assertEqual([], K.kget("/api/v1/namespaces/lab/pods")["items"], "the helper is removed after the run")

    def test_it_gives_up_with_the_api_servers_answer(self):
        refused = POD_EXEC.ExecRefused("Kubernetes refused to run a command in homestead-host-node-2 (HTTP/1.1 500)")
        result, cluster, _ = self.run_with(*[refused] * HOSTRUN.EXEC_TRIES)
        self.assertIsInstance(result, POD_EXEC.ExecRefused)
        self.assertIn("HTTP/1.1 500", str(result))
        self.assertEqual(HOSTRUN.EXEC_TRIES, cluster.calls)

    def test_other_failures_are_not_run_again(self):
        # Once the exec is open the script may have run: never twice.
        result, cluster, paused = self.run_with(ConnectionError("connection reset mid-run"))
        self.assertIsInstance(result, ConnectionError)
        self.assertEqual(1, cluster.calls)
        self.assertEqual([], paused)

    def test_the_refusal_says_what_the_api_server_said(self):
        class Sock:
            closed = False
            def settimeout(self, _): pass
            def recv(self, _):
                return b'3f\r\n{"kind":"Status","message":"error dialing backend: no tunnel for node-2"}\r\n0\r\n\r\n'
            def close(self): self.closed = True
        sock = Sock()
        error = POD_EXEC._refused(sock, "homestead-host-node-2", "HTTP/1.1 500 Internal Server Error")
        self.assertIsInstance(error, POD_EXEC.ExecRefused)
        self.assertIn("HTTP/1.1 500", str(error))
        self.assertIn("error dialing backend: no tunnel for node-2", str(error))
        self.assertTrue(sock.closed)

    def test_retries_cover_a_tunnel_reconnecting(self):
        self.assertGreaterEqual(HOSTRUN.EXEC_TRIES * HOSTRUN.EXEC_PAUSE, 90)

    def test_a_refusal_is_still_a_connection_error_for_other_callers(self):
        self.assertTrue(issubclass(POD_EXEC.ExecRefused, ConnectionError))


class HelperPodTests(unittest.TestCase):
    def cluster(self, runs):
        cluster = Cluster([b"ok"] * runs)
        self.enterContext(Kube())
        self.enterContext(mock.patch.multiple(HOSTRUN, kget=HOSTRUN.kget, ksend=HOSTRUN.ksend,
                                              exec_in=HOSTRUN.exec_in, NS=HOSTRUN.NS))
        HOSTRUN.bind(K.kget, cluster.send, cluster.exec_in, "lab")
        return cluster

    def test_the_helper_starts_without_a_cluster_token(self):
        cluster = self.cluster(1)
        HOSTRUN.run("node-2", "echo ok")
        self.assertIs(False, cluster.pods[0]["spec"].get("automountServiceAccountToken"))

    def test_every_script_runs_in_the_hosts_mount_namespace(self):
        # So a script reads the host's files, never the pod's: what lets the
        # pod go without a cluster token.
        cluster = self.cluster(3)
        HOSTRUN.run("node-2", "read")
        HOSTRUN.run("node-2", "fed", stdin=b"input")
        HOSTRUN.run("node-2", "write", change="Change something")
        self.assertEqual(["read", "fed", "write"], [argv[-1] for argv in cluster.argvs])
        for argv in cluster.argvs:
            entry = argv[:argv.index("--")]
            self.assertEqual(["nsenter", "-t", "1", "-m"], entry[:4])


if __name__ == "__main__":
    unittest.main()
