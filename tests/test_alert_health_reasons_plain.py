"""A health alert's text is made plain like the other outside texts in alerts.

A health issue's reason can quote what Longhorn or Kubernetes answered (the
weekly trim's "Longhorn said: ...", a workload's problem line) or name the
backup target and why it cannot be reached. The alert's body, and what the
notification channels send, shows it as alerts show any outside error
(homestead_alerts.plain_error): no addresses or values named like a password,
key or token; a Longhorn volume's name and Homestead's own words kept."""
import io
import json
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_alert_webhook as WEBHOOK
import homestead_alerts as ALERTS
import homestead_cluster as CLUSTER
import homestead_longhorn_jobs as LH_JOBS
import homestead_overview_server as OV
import homestead_workloads as WORKLOADS
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import Kube
from rebind import keep_bound
import server  # noqa: F401  (binds what the Apps reader uses, as the app does)

NO_MAINTENANCE = (set(), set(), {"open": {}, "ran_out": {}, "ending": {}})
VOLUME = "pvc-0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
SECRET = "hun" + "ter" + "2-value"
BACKUP_JOB = {"name": "nightly", "task": "backup", "covers": 2}
LONG_AGO = "2026-01-01T00:00:00Z"


def app_with_pod(pod_name, status):
    """A Deployment of one replica, none ready, and its one pod with this status."""
    labels = {"app": pod_name}
    deployment = {"apiVersion": "apps/v1", "kind": "Deployment",
                  "metadata": {"namespace": "apps", "name": "app", "creationTimestamp": LONG_AGO},
                  "spec": {"replicas": 1, "selector": {"matchLabels": labels},
                           "template": {"metadata": {"labels": labels},
                                        "spec": {"containers": [{"name": "main", "image": "app:1"}]}}},
                  "status": {"replicas": 1, "readyReplicas": 0, "unavailableReplicas": 1}}
    pod = {"apiVersion": "v1", "kind": "Pod",
           "metadata": {"namespace": "apps", "name": pod_name, "labels": labels, "creationTimestamp": LONG_AGO},
           "spec": {"containers": [{"name": "main", "image": "app:1"}]}, "status": status}
    return deployment, pod


def waiting(reason, message):
    return {"phase": "Pending", "containerStatuses": [{"name": "main", "ready": False,
                                                       "state": {"waiting": {"reason": reason, "message": message}}}]}


def unplaced(message):
    return {"phase": "Pending", "conditions": [{"type": "PodScheduled", "status": "False",
                                                "reason": "Unschedulable", "message": message}]}


def trim_message(longhorn_message):
    """The message the weekly trim keeps for a volume Longhorn would not trim,
    made by the real request with Longhorn's answer as its error body."""
    body = json.dumps({"code": "Server Error", "message": longhorn_message}).encode()
    error = urllib.error.HTTPError("http://longhorn-backend:9500/v1/volumes/x", 500, "Internal Server Error",
                                   {}, io.BytesIO(body))
    with mock.patch.object(LH_JOBS.urllib.request, "urlopen", side_effect=error):
        try:
            LH_JOBS._backend("POST", "/v1/volumes/x?action=trimFilesystem")
        except ValueError as failed:
            return str(failed)
    raise AssertionError("the trim request did not fail")


def trim_state(message):
    return {"enabled": True, "last": {"slot": 1, "at": 2, "trimmed": [], "skipped": [], "unconfirmed": [],
                                      "failed": [{"volume": VOLUME, "pvc": "data-a", "message": message}]}}


class AlertHealthReasonsPlain(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        keep_bound(self, ALERTS)
        ALERTS.bind(temp.name)

    def raised(self, issues):
        """The alert entries raised for these health issues, as observe gives them."""
        with mock.patch.object(ALERTS.HISTORY, "maintenance_view", return_value=NO_MAINTENANCE):
            facts = ALERTS.health_facts({"health_issues": issues})
            ALERTS.observe({"health": facts}, 1000)
            entries = ALERTS.observe({"health": facts}, 1000 + ALERTS.HOLD)
        self.assertEqual(["raised"], [e["phase"] for e in entries])
        return entries[0]

    def assertNowhere(self, entry, *texts):
        sent = [entry["body"], WEBHOOK.body(entry)["text"], WEBHOOK.notice(entry)["message"]]
        for text in texts:
            for where in sent:
                self.assertNotIn(text, where)

    def test_the_weekly_trim_quotes_longhorn_without_its_addresses_or_values(self):
        said = (f"unable to trim filesystem for volume {VOLUME}: rpc error: dial tcp 192.0.2.10:10000: "
                f"connect: connection refused; replica tcp://198.51.100.7:10010 token={SECRET}")
        entry = self.raised(OV.protection_issues([], {}, trim_state(trim_message(said))))
        self.assertNowhere(entry, "192.0.2.10", "198.51.100.7", SECRET)
        self.assertIn("Weekly trim failed:", entry["body"])
        self.assertIn("Trim now on its snapshot panel tries it now", entry["body"])
        self.assertIn(f"Longhorn said: unable to trim filesystem for volume {VOLUME}", entry["body"],
                      "the volume's name stays for a person to act on")

    def test_the_backup_target_is_named_without_its_address(self):
        target = {"configured": True, "available": False, "url": "nfs://192.0.2.20:/export/backups",
                  "reason": "error listing backup volumes: dial tcp 192.0.2.20:2049: i/o timeout"}
        entry = self.raised(OV.protection_issues([BACKUP_JOB], target))
        self.assertNowhere(entry, "192.0.2.20", "/export/backups")
        self.assertIn("cannot be reached: error listing backup volumes", entry["body"])

    def test_a_workload_problem_line_hides_a_named_value_and_a_host(self):
        issue = {"severity": "degraded", "kind": "Workload", "name": "apps/app-a",
                 "reason": f"app-a: ErrImagePull - registry.example.com:5000 said password={SECRET}"}
        entry = self.raised([issue])
        self.assertNowhere(entry, "registry.example.com", SECRET)
        self.assertIn("ErrImagePull", entry["body"])

    def workload_issues(self, pod_name, status):
        """The Workload health issues the real Apps reader and health rules make for this pod."""
        with Kube(*app_with_pod(pod_name, status)):
            workloads = WORKLOADS.get_workloads()
        issues = [i for i in CLUSTER.classify_cluster_health([], workloads, [])["health_issues"]
                  if i["kind"] == "Workload"]
        self.assertEqual(1, len(issues), issues)
        return issues

    def test_a_generated_pod_name_and_its_waiting_reason_stay(self):
        pod = "app-a-7d9f8b6c5d-x2kqz"
        entry = self.raised(self.workload_issues(pod, waiting(
            "ErrImagePull", 'failed to pull image "registry.example.com:5000/app:1": pull access denied')))
        self.assertTrue(entry["body"].startswith(f"{pod}: ErrImagePull - the registry refused it"), entry["body"])
        self.assertNowhere(entry, "registry.example.com")

    def test_a_pod_named_like_a_secret_word_keeps_its_waiting_reason(self):
        for pod in ("auth-0", "signal-0", "token-cache-0"):
            with self.subTest(pod=pod):
                self.setUp()
                entry = self.raised(self.workload_issues(pod, waiting(
                    "CrashLoopBackOff", "back-off 5m0s restarting failed container main")))
                self.assertEqual(f"{pod}: CrashLoopBackOff", entry["body"])

    def test_a_name_before_another_word_is_made_plain_as_a_whole(self):
        issue = {"severity": "degraded", "kind": "Workload", "name": "apps/app-c",
                 "reason": "auth-0: Opensesame - see 192.0.2.50"}
        entry = self.raised([issue])
        self.assertEqual("auth-0: <hidden> - see <address>", entry["body"],
                         "only the waiting reasons the Apps reader names a pod for are kept")

    def test_a_pod_that_cannot_be_placed_keeps_its_name_and_hides_an_address(self):
        pod = "app-b-6c8d7f9b4-q7w2m"
        entry = self.raised(self.workload_issues(pod, unplaced(
            "0/1 nodes are available: 1 node(s) at 192.0.2.40:10250 did not answer")))
        self.assertTrue(entry["body"].startswith(f"{pod} cannot be placed: 0/1 nodes are available"), entry["body"])
        self.assertNowhere(entry, "192.0.2.40")

    def test_homesteads_own_reasons_are_kept_whole(self):
        reasons = ["This cluster has one host, so Longhorn keeps 1 of the 3 copies this volume asks for. An admin "
                   "can match its copies to hosts: Cluster Health, Match copies to hosts",
                   "Longhorn is rebuilding or missing a replica"]
        entry = self.raised([{"severity": "degraded", "kind": "Volume", "name": "data-b", "reason": r} for r in reasons])
        self.assertEqual("; ".join(reasons), entry["body"])

    def test_a_very_long_reason_is_read_only_as_far_as_the_rules_read(self):
        issue = {"severity": "degraded", "kind": "Workload", "name": "apps/app-b",
                 "reason": "x.y-z " * 20_000 + "192.0.2.30:443"}
        started = time.monotonic()
        entry = self.raised([issue])
        self.assertLess(time.monotonic() - started, 5)
        self.assertLessEqual(len(entry["body"]), ALERTS._HEAD + 2)
        self.assertTrue(entry["body"].endswith(" …"), entry["body"][-20:])
        self.assertNowhere(entry, "192.0.2.30")


if __name__ == "__main__":
    unittest.main()
