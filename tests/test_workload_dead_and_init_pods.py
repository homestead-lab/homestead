"""What an app's row says about its pods (#1732).

Dead pods - evicted, failed by a host's graceful shutdown, or completed -
stay in the cluster until something deletes them. They used to count toward
the app's Running for, its hosts and its pod count, so an app evicted ten
days ago and started again five minutes ago read "Running for 10 days" on the
evicted pod's host. They are still listed, with their phase.

A failing init container used to give no reason: only its app containers'
states were read, which wait at PodInitializing, so health said only "0/1
ready". Its wait is now read like theirs, and reaches the health alert."""
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import server
import homestead_cluster as CLUSTER
from fakes.kube import Kube

DAY = 86400


def stamp(seconds_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds_ago))


def deployment(ready=1, init=False):
    spec = {"containers": [{"name": "web", "image": "example.com/web:1"}]}
    if init:
        spec["initContainers"] = [{"name": "wait-for-db", "image": "example.com/wait:1"}]
    return {"apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"namespace": "lab", "name": "web", "annotations": {}, "labels": {},
                         "creationTimestamp": stamp(30 * DAY), "generation": 1},
            "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "web"}},
                     "template": {"metadata": {"labels": {"app": "web"}}, "spec": spec}},
            "status": {"replicas": 1, "updatedReplicas": 1, "readyReplicas": ready, "availableReplicas": ready,
                       "unavailableReplicas": 1 - ready, "observedGeneration": 1}}


def pod(name, node, started_ago, phase="Running", ready=True, reason="", waiting=None, init_waiting=None,
        deleting=False):
    status = {"phase": phase, "startTime": stamp(started_ago),
              "conditions": [{"type": "Ready", "status": "True" if ready else "False",
                              "lastTransitionTime": stamp(started_ago)},
                             {"type": "PodScheduled", "status": "True"}],
              "containerStatuses": [{"name": "web", "ready": ready, "restartCount": 0,
                                     "state": {"waiting": waiting} if waiting else {"running": {}}}]}
    if reason:
        status["reason"] = reason
    if init_waiting:
        status["initContainerStatuses"] = [{"name": "wait-for-db", "ready": False, "restartCount": 4,
                                            "state": {"waiting": init_waiting}}]
    metadata = {"namespace": "lab", "name": name, "labels": {"app": "web"}, "creationTimestamp": stamp(started_ago)}
    if deleting:
        metadata["deletionTimestamp"] = stamp(0)
    return {"apiVersion": "v1", "kind": "Pod", "metadata": metadata,
            "spec": {"nodeName": node, "containers": [{"name": "web", "image": "example.com/web:1"}]},
            "status": status}


def row(*objects):
    with Kube(*objects):
        rows = server.WORKLOADS.get_workloads()
    return next(w for w in rows if (w["ns"], w["name"]) == ("lab", "web"))


class DeadPodTests(unittest.TestCase):
    def test_an_evicted_pod_is_listed_but_not_counted(self):
        w = row(deployment(),
                pod("web-old", "node-a", 10 * DAY, phase="Failed", ready=False, reason="Evicted"),
                pod("web-new", "node-b", 300))
        self.assertLess(w["uptime"], 3600, "running for minutes, not since the evicted pod started")
        self.assertEqual(["node-b"], w["nodes"])
        self.assertEqual(1, w["pod_count"])
        self.assertEqual(1, w["container_count"])
        self.assertEqual({"web-old": "Failed", "web-new": "Running"}, {p["name"]: p["phase"] for p in w["pods"]})

    def test_a_completed_pod_is_not_counted_either(self):
        w = row(deployment(), pod("web-done", "node-a", 5 * DAY, phase="Succeeded", ready=False),
                pod("web-new", "node-b", 300))
        self.assertEqual((["node-b"], 1), (w["nodes"], w["pod_count"]))

    def test_a_pod_being_deleted_does_not_set_running_for(self):
        w = row(deployment(), pod("web-old", "node-a", 10 * DAY, deleting=True), pod("web-new", "node-b", 300))
        self.assertLess(w["uptime"], 3600)
        self.assertEqual(["node-b"], w["nodes"])


class InitContainerTests(unittest.TestCase):
    def test_a_crash_looping_init_container_is_the_apps_problem(self):
        w = row(deployment(ready=0, init=True),
                pod("web-1", "node-a", 900, ready=False, waiting={"reason": "PodInitializing"},
                    init_waiting={"reason": "CrashLoopBackOff", "message": "back-off 5m0s"}))
        self.assertEqual(["web-1: CrashLoopBackOff - init container wait-for-db"], w["problems"])
        self.assertIn({"container": "wait-for-db", "reason": "CrashLoopBackOff", "message": "back-off 5m0s"},
                      w["pods"][0]["waiting"])
        health = CLUSTER.classify_cluster_health([{"name": "node-a", "status": "Ready"}], [w], [])
        self.assertIn("CrashLoopBackOff", health["health_issues"][0]["reason"])
        self.assertIn("wait-for-db", health["health_issues"][0]["reason"])

    def test_a_failing_init_container_starts_no_image_pull_lookup(self):
        with mock.patch.object(server.WORKLOADS.ROLLOUTS, "pull_state") as pull:
            row(deployment(ready=0, init=True),
                pod("web-1", "node-a", 900, ready=False, waiting={"reason": "PodInitializing"},
                    init_waiting={"reason": "CrashLoopBackOff", "message": ""}))
        pull.assert_not_called()

    def test_an_init_container_that_is_fine_adds_nothing(self):
        w = row(deployment(init=True), pod("web-1", "node-a", 900))
        self.assertEqual([], w["problems"])


if __name__ == "__main__":
    unittest.main()
