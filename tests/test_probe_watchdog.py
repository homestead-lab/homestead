"""The probe explains pressure blocks offline and resets a stale Homestead engine."""
import contextlib
import copy
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "probe"))
import homestead_watchdog as W

GiB = 1024 ** 3
CONF = {"namespace": "lab", "deployment": "homestead", "claims": ["homestead-data"]}


def volume(name="pvc-data", claim="homestead-data", users=None, state="detached", robustness="faulted", replicas=None):
    return {"name": name, "state": state, "robustness": robustness,
            "kubernetesStatus": {"namespace": "lab", "pvcName": claim, "workloadsStatus": users if users is not None else [
                {"podName": "homestead-7d9f8-abcde", "podStatus": "Pending", "workloadName": "homestead-7d9f8", "workloadType": "ReplicaSet"}]},
            "replicas": replicas if replicas is not None else [
                {"name": "pvc-data-r-1", "hostId": "node1", "diskID": "u-sata", "diskPath": "/mnt/sata", "failedAt": "2026-11-10T08:00:00Z"}]}


def node(name="node1", ready=True, allow=True, disks=None):
    return {"name": name, "allowScheduling": allow,
            "conditions": {"Ready": {"type": "Ready", "status": "True" if ready else "False"}},
            "disks": disks if disks is not None else {
                "sata": {"path": "/mnt/sata", "diskUUID": "u-sata", "allowScheduling": True, "storageAvailable": 20 * GiB,
                         "storageMaximum": 100 * GiB, "conditions": {"Schedulable": {"status": "False", "reason": "DiskPressure"}}},
                "nvme": {"path": "/mnt/nvme", "diskUUID": "u-nvme", "allowScheduling": True, "storageAvailable": 300 * GiB,
                         "storageMaximum": 400 * GiB, "conditions": {"Schedulable": {"status": "True"}}}}}


class Longhorn:
    def __init__(self):
        self.volumes, self.nodes, self.posts, self.refuse = [volume()], [node()], [], None

    def get(self, path):
        if path == "/volumes":
            return {"data": copy.deepcopy(self.volumes)}
        if path == "/nodes":
            return {"data": copy.deepcopy(self.nodes)}
        if path.startswith("/settings/"):
            return {"value": "25"}
        raise AssertionError(path)

    def post(self, path, body):
        self.posts.append((path, body))
        if self.refuse:
            raise self.refuse
        return {}


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "conf.json").write_text(json.dumps(CONF))
        (self.dir / "boot_id").write_text("boot-1\n")
        self.lh, self.now = Longhorn(), 1000.0
        self.dog = self.make("node1")

    def make(self, me):
        return W.Watchdog(me, get=self.lh.get, clock=lambda: self.now,
                          conf=str(self.dir / "conf.json"), state=str(self.dir / "state.json"), boot_id=str(self.dir / "boot_id"))

    def test_disk_pressure_waits_without_any_write_and_native_recovery_can_resume(self):
        for _ in range(3):
            self.now += 600
            self.assertEqual("waiting", self.dog.step())
            why = self.dog.snapshot()["detail"]
            for text in ("/mnt/sata on node1", "20.0 GiB free", "25%", "Free space"):
                self.assertIn(text, why)
            self.assertFalse((self.dir / "state.json").exists())
        self.lh.nodes[0]["disks"]["sata"]["conditions"]["Schedulable"]["status"] = "True"
        self.assertEqual("watching", self.dog.step())
        self.assertIn("Longhorn can attempt recovery", self.dog.snapshot()["detail"])
        self.assertEqual([], self.lh.posts)

    def test_it_waits_while_any_condition_is_missing(self):
        cases = {
            "longhorn salvages it itself": lambda: self.lh.volumes[0]["replicas"].append(
                {"name": "r-2", "hostId": "node1", "diskID": "u-nvme", "failedAt": "x"}),
            "attached": lambda: self.lh.volumes[0].update(state="attached"),
            "healthy": lambda: self.lh.volumes[0].update(robustness="healthy"),
            "a data move's copy job uses it": lambda: self.lh.volumes[0]["kubernetesStatus"]["workloadsStatus"].append(
                {"podName": "homestead-data-copy-1", "podStatus": "Pending", "workloadName": "homestead-data-copy-1", "workloadType": "Job"}),
            "nothing uses it": lambda: self.lh.volumes[0]["kubernetesStatus"].update(workloadsStatus=[]),
            "another app's volume": lambda: self.lh.volumes[0]["kubernetesStatus"].update(pvcName="jellyfin-config"),
            "its host is down": lambda: self.lh.nodes[0]["conditions"]["Ready"].update(status="False"),
            "homestead named nothing": lambda: (self.dir / "conf.json").write_text("{}"),
        }
        for label, change in cases.items():
            with self.subTest(label):
                self.lh, self.now = Longhorn(), 1000.0
                (self.dir / "conf.json").write_text(json.dumps(CONF))
                change()
                dog = self.make("node1")
                dog.step()
                self.now += 600
                self.assertIn(dog.step(), ("watching", "idle"))
                self.assertEqual([], self.lh.posts)

    def test_crd_style_conditions_and_a_host_that_takes_no_copies_count_too(self):
        self.lh.nodes = [node(allow=False, disks={"sata": {"path": "/mnt/sata", "diskUUID": "u-sata", "allowScheduling": True,
                                                            "conditions": [{"type": "Schedulable", "status": "True"}]}})]
        self.lh.nodes[0]["conditions"] = [{"type": "Ready", "status": "True"}]
        self.assertEqual("watching", self.dog.step())

    def test_longhorn_not_answering_is_said_and_resets_the_wait(self):
        self.assertEqual("waiting", self.dog.step())
        self.dog.get = lambda path: (_ for _ in ()).throw(OSError("no route"))
        self.assertEqual("unavailable", self.dog.step())
        self.assertIn("no route", self.dog.snapshot()["detail"])
        self.lh = Longhorn()
        self.dog.get = self.lh.get
        self.assertEqual("waiting", self.dog.step())


class AlertTests(unittest.TestCase):
    """Once Homestead is back, it says what the watchdog did (design 3.3)."""
    def setUp(self):
        sys.path.insert(0, str(ROOT / "server"))
        import homestead_probe
        self.probe = homestead_probe
        self.entry = {"boot_id": "b", "at": 1_800_000_000.0, "node": "node1", "volume": "pvc-data", "claim": "lab/homestead-data",
                      "replicas": ["r-1"], "path": "/mnt/sata", "available": 20 * GiB, "maximum": 100 * GiB, "minimal": 25,
                      "result": "accepted"}

    def facts(self, entry, now=1_800_000_600.0):
        return self.probe.watchdog_alert_facts({"node1": {"watchdog": {"salvaged": [entry]}}, "node2": {}}, now)

    def test_a_salvage_is_said_with_the_disk_and_the_fix(self):
        (fact,) = self.facts(self.entry)
        self.assertEqual("Homestead's data volume was salvaged after a restart", fact["title"])
        self.assertTrue(fact["body"].startswith("Disk /mnt/sata on node1 is below Longhorn's free space threshold: "
                                                "20.0 GiB free of 100.0 GiB, and Longhorn keeps 25% free"))
        self.assertIn("The node probe on node1 salvaged it at 2027-01-15 08:00 UTC.", fact["body"])
        self.assertIn("Move copies on Volumes", fact["body"])
        self.assertEqual(("watchdog-salvage:pvc-data:1800000000", "degraded"), (fact["key"], fact["severity"]))

    def test_an_unconfirmed_salvage_says_so_and_a_week_old_one_is_gone(self):
        (fact,) = self.facts(dict(self.entry, result="uncertain (timed out)", available=80 * GiB))
        self.assertIn("was not confirmed", fact["title"])
        self.assertIn("the request was uncertain (timed out). It is not tried again until that host restarts.", fact["body"])
        self.assertTrue(fact["body"].startswith("Longhorn does not place copies on disk /mnt/sata on node1, "))
        self.assertEqual([], self.facts(self.entry, now=self.entry["at"] + 8 * 86400))
        self.assertEqual([], self.facts({"at": "garbage"}))


def attached(running=False, users=None, host="node1"):
    """Homestead's data volume as Longhorn left it on 18 November 2026: attached, its engine not running."""
    v = volume(state="attached", robustness="unknown", replicas=[], users=users)
    v["controllers"] = [{"name": "pvc-data-e-0", "hostId": host, "running": running}]
    return v


def pod(name, ready=False, owner="homestead-7d9f8"):
    return {"metadata": {"name": name, "ownerReferences": [{"kind": "ReplicaSet", "name": owner}]},
            "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False"}]}}


DEPLOYMENT = "/apis/apps/v1/namespaces/lab/deployments/homestead"
SCALE = DEPLOYMENT + "/scale"


class Kube:
    def __init__(self):
        self.forbidden, self.failing = set(), {}      # paths a PATCH is refused on; {path: code}
        self.lost = None        # raised for a PATCH after it landed: its answer never arrives
        self.dropped = None     # raised for a PATCH that never arrives
        self.replicas, self.pods, self.calls, self.refuse = 1, [pod("homestead-7d9f8-old"), pod("homestead-7d9f8-new")], [], None

    def __call__(self, method, path, body=None, ctype="application/json"):
        self.calls.append((method, path, body))
        if self.refuse:
            raise self.refuse
        if method == "GET" and path == "/apis/apps/v1/namespaces/lab/deployments/homestead":
            return {"spec": {"replicas": self.replicas, "selector": {"matchLabels": {"app": "homestead"}}}}
        if method == "GET" and path.startswith("/api/v1/namespaces/lab/pods?labelSelector=app%3Dhomestead"):
            return {"items": copy.deepcopy(self.pods)}
        if method == "PATCH":
            code = 403 if path in self.forbidden else self.failing.get(path)
            if code:
                raise urllib.error.HTTPError(path, code, "Forbidden", {}, None)
            assert path in (SCALE, DEPLOYMENT), path
            if self.dropped:
                raise self.dropped
            self.replicas = body["spec"]["replicas"]
            if self.lost:
                raise self.lost
            return {}
        if method == "DELETE":
            self.pods = [p for p in self.pods if p["metadata"]["name"] != path.rsplit("/", 1)[1]]
            return {}
        raise AssertionError((method, path))


class StaleAttachTests(unittest.TestCase):
    """After a restart without a drain Longhorn kept Homestead's volume
    attached with no running engine (k3s, 18 November 2026): the watchdog
    stops Homestead until the volume detaches, then starts it again."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "conf.json").write_text(json.dumps(CONF))
        (self.dir / "boot_id").write_text("boot-1\n")
        self.lh, self.kube, self.now = Longhorn(), Kube(), 1000.0
        self.lh.volumes = [attached()]
        self.dog = self.make("node1")

    def make(self, me):
        return W.Watchdog(me, get=self.lh.get, clock=lambda: self.now, kube=self.kube,
                          conf=str(self.dir / "conf.json"), state=str(self.dir / "state.json"), boot_id=str(self.dir / "boot_id"))

    def record(self):
        return json.loads((self.dir / "state.json").read_text())["reset"]

    def scaled(self):
        """The copies asked for, in order (a refused request and its other way count once)."""
        return [body["spec"]["replicas"] for method, path, body in self.kube.calls
                if method == "PATCH" and path not in self.kube.forbidden]

    def asked(self):
        return [path for method, path, _ in self.kube.calls if method == "PATCH"]

    def detach(self):
        self.lh.volumes = [dict(attached(), state="detached", controllers=[])]

    def stop_homestead(self):
        self.assertEqual("waiting", self.dog.step(), "Longhorn gets its own chance first")
        self.now += W.STALE_PATIENCE
        self.assertEqual("waiting", self.dog.step())
        self.assertEqual([0], self.scaled())

    def test_it_stops_homestead_waits_for_the_detach_and_starts_it_again(self):
        self.kube.replicas = 2
        self.stop_homestead()
        self.assertEqual(("stopped", 2), (self.record()[0]["phase"], self.record()[0]["replicas"]))
        self.detach()
        self.now += 20
        self.assertEqual("reset", self.dog.step())
        self.assertEqual([0, 2], self.scaled(), "back to the copies it had")
        self.assertEqual(("done", "accepted"), (self.record()[0]["phase"], self.record()[0]["result"]))
        self.assertEqual([], self.lh.posts, "Longhorn's own API is only read")

    def test_pods_still_there_after_a_minute_are_removed_but_only_homesteads(self):
        self.kube.pods.append(pod("web-1", owner="web-5f6"))
        self.stop_homestead()
        self.now += W.POD_GRACE
        self.dog.step()
        deleted = [path.rsplit("/", 1)[1] for method, path, _ in self.kube.calls if method == "DELETE"]
        self.assertEqual(["homestead-7d9f8-old", "homestead-7d9f8-new"], deleted)
        self.assertEqual({"gracePeriodSeconds": 0}, next(b for m, _, b in self.kube.calls if m == "DELETE"))
        self.now += 10
        self.dog.step()
        self.assertEqual(2, len([c for c in self.kube.calls if c[0] == "DELETE"]), "removed once")

    def test_homestead_is_started_again_even_if_the_volume_never_detaches(self):
        self.stop_homestead()
        self.now += W.GIVE_UP
        self.assertEqual("failed", self.dog.step())
        self.assertEqual([0, 1], self.scaled())
        self.assertIn("did not detach within 10 minutes", self.record()[0]["result"])

    def test_a_probe_restarted_mid_way_finishes_the_job(self):
        self.stop_homestead()
        self.detach()
        self.assertEqual("reset", self.make("node1").step(), "a fresh watchdog reads the record and starts Homestead")
        self.assertEqual([0, 1], self.scaled())

    def test_a_host_restarted_mid_way_starts_homestead_at_once(self):
        self.stop_homestead()
        (self.dir / "boot_id").write_text("boot-2\n")
        self.make("node1").step()
        self.assertEqual([0, 1], self.scaled())
        self.assertEqual("started again after the host restarted", self.record()[0]["result"])

    def test_once_per_boot(self):
        self.stop_homestead()
        self.detach()
        self.dog.step()
        self.lh.volumes = [attached()]
        self.now += W.STALE_PATIENCE * 3
        self.dog.step()
        self.assertEqual("done", self.dog.step())
        self.assertEqual([0, 1], self.scaled(), "not stopped a second time")

    def test_left_alone_when_it_is_not_stuck(self):
        cases = {"a running engine": [attached(running=True)],
                 "a detached volume": [dict(attached(), state="detached")],
                 "another user": [attached(users=[{"podName": "copy-1", "podStatus": "Pending",
                                                   "workloadName": "data-move", "workloadType": "Job"}])]}
        for why, volumes in cases.items():
            with self.subTest(why):
                self.lh.volumes, self.kube.calls = volumes, []
                dog = self.make("node1")
                dog.step()
                self.now += W.STALE_PATIENCE
                self.assertEqual("watching", dog.step())
                self.assertEqual([], self.scaled())
        self.lh.volumes = [attached()]
        self.kube.pods = [pod("homestead-7d9f8-ok", ready=True)]
        self.dog.step()
        self.now += W.STALE_PATIENCE
        self.assertEqual("watching", self.dog.step(), "a Ready Homestead is not stopped")
        self.assertEqual([], self.scaled())

    def test_only_the_probe_on_the_attached_host_acts(self):
        other = self.make("node2")
        self.assertEqual("watching", other.step())
        self.now += W.STALE_PATIENCE
        self.assertEqual("watching", other.step())
        self.assertEqual([], self.scaled())

    def test_a_refused_scale_down_is_recorded_and_not_tried_again_this_boot(self):
        self.dog.step()
        self.now += W.STALE_PATIENCE
        real = self.kube.__call__

        def no_patch(method, path, body=None, ctype="application/json"):
            if method == "PATCH":
                raise urllib.error.HTTPError(path, 403, "forbidden", {}, None)
            return real(method, path, body, ctype)
        self.dog.kube = no_patch
        self.assertEqual("failed", self.dog.step())
        self.assertEqual("done", self.record()[0]["phase"])
        self.assertIn("refused", self.record()[0]["result"])
        self.assertEqual("done", self.dog.step())

    def test_homesteads_copies_are_changed_through_the_scale_only(self):
        self.stop_homestead()
        self.detach()
        self.dog.step()
        self.assertEqual([SCALE, SCALE], self.asked())

    def test_a_role_from_an_earlier_release_still_lets_the_watchdog_finish(self):
        """That Role allows patch on the Deployment and nothing on its scale."""
        self.kube.forbidden = {SCALE}
        self.stop_homestead()
        self.detach()
        self.assertEqual("reset", self.dog.step())
        self.assertEqual([SCALE, DEPLOYMENT] * 2, self.asked())
        self.assertEqual([0, 1], self.scaled())

    def test_only_a_refusal_is_asked_the_other_way(self):
        self.kube.failing = {SCALE: 500}
        self.dog.step()
        self.now += W.STALE_PATIENCE
        self.assertEqual("waiting", self.dog.step())
        self.assertEqual([SCALE], self.asked(), "a request that may have landed is not sent again")

    def stop_unanswered(self, error, attribute="lost"):
        self.dog.step()
        self.now += W.STALE_PATIENCE
        setattr(self.kube, attribute, error)
        state = self.dog.step()
        setattr(self.kube, attribute, None)
        return state

    def test_a_stop_whose_answer_is_lost_still_ends_with_homestead_started(self):
        for error in (TimeoutError("timed out"), urllib.error.URLError("reset"),
                      urllib.error.HTTPError(SCALE, 504, "Gateway Timeout", {}, None),
                      urllib.error.HTTPError(SCALE, 408, "Request Timeout", {}, None)):
            with self.subTest(error=str(error)):
                self.setUp()
                self.kube.replicas = 2
                self.assertEqual("waiting", self.stop_unanswered(error))
                self.assertEqual(0, self.kube.replicas)
                self.now += 30
                self.assertEqual("waiting", self.dog.step(), "still attached: a reset under way like any other")
                self.assertEqual("stopped", self.record()[-1]["phase"])
                self.detach()
                self.assertEqual("reset", self.dog.step())
                self.assertEqual(2, self.kube.replicas)

    def test_a_stop_whose_answer_is_lost_is_finished_by_a_restarted_probe_or_host(self):
        self.stop_unanswered(TimeoutError("timed out"))
        (self.dir / "boot_id").write_text("boot-2\n")
        self.make("node1").step()
        self.assertEqual(1, self.kube.replicas)

    def test_a_stop_that_never_arrived_is_seen_from_homesteads_copies(self):
        self.assertEqual("waiting", self.stop_unanswered(TimeoutError("timed out"), "dropped"))
        self.now += 30
        self.assertEqual("waiting", self.dog.step(), "it may still arrive")
        self.now += W.LANDS
        self.assertEqual("failed", self.dog.step())
        self.assertEqual(("done", 1), (self.record()[-1]["phase"], self.kube.replicas))
        self.assertIn("not stopped", self.record()[-1]["result"])
        self.assertEqual([0], self.scaled(), "nothing to start again")

    def test_a_stop_that_arrives_late_still_ends_with_homestead_started(self):
        self.stop_unanswered(TimeoutError("timed out"), "dropped")
        self.now += 30
        self.dog.step()
        self.kube.replicas = 0
        self.now += W.LANDS
        self.detach()
        self.assertEqual("reset", self.dog.step())
        self.assertEqual(1, self.kube.replicas)

    def test_a_homestead_stopped_on_purpose_stays_stopped(self):
        self.kube.replicas, self.kube.pods = 0, []
        for _ in range(5):
            self.assertEqual("watching", self.dog.step())
            self.now += W.STALE_PATIENCE
        self.assertEqual(([], 0), (self.asked(), self.kube.replicas))
        self.assertFalse((self.dir / "state.json").exists(), "and nothing is recorded")

    def test_a_homestead_stopped_while_the_watchdog_waits_stays_stopped(self):
        self.dog.step()
        self.kube.replicas = 0
        self.now += W.STALE_PATIENCE
        self.assertEqual("watching", self.dog.step())
        self.kube.replicas = 1
        self.assertEqual("waiting", self.dog.step(), "started again: Longhorn gets its own chance first, as before")
        self.assertEqual([], self.asked())

    def test_an_unread_state_decides_nothing(self):
        self.stop_unanswered(TimeoutError("timed out"))
        self.kube.refuse = TimeoutError("timed out")
        self.now += W.LANDS
        self.assertEqual(("waiting", "stopping"), (self.dog.step(), self.record()[-1]["phase"]))
        self.kube.refuse, self.now = TimeoutError("timed out"), self.now + W.GIVE_UP
        self.assertEqual("failed", self.dog.step(), "starting Homestead is tried all the same")
        self.assertEqual("stopping", self.record()[-1]["phase"])
        self.kube.refuse = None
        self.dog.step()
        self.assertEqual(1, self.kube.replicas)

    def test_an_earlier_watchdogs_refusal_under_this_role_does_not_use_up_the_boot(self):
        """This release's Role reached the cluster before Homestead updated the
        probe: the earlier watchdog's patch of the Deployment was refused, and
        nothing was stopped."""
        entry = {"boot_id": "boot-1", "at": 900.0, "node": "node1", "volume": "pvc-data", "claim": "lab/homestead-data",
                 "replicas": 1, "phase": "done", "result": "refused (HTTP Error 403: Forbidden)"}
        (self.dir / "state.json").write_text(json.dumps({"reset": [entry]}))
        self.kube.forbidden = {DEPLOYMENT}
        self.stop_homestead()
        self.detach()
        self.assertEqual("reset", self.dog.step())
        self.assertEqual("accepted", self.record()[-1]["result"])

    def test_a_reset_an_earlier_watchdog_began_is_finished_under_either_role(self):
        for forbidden in ({SCALE}, {DEPLOYMENT}):
            with self.subTest(forbidden=forbidden):
                entry = {"boot_id": "boot-1", "at": 900.0, "stopped_at": 900.0, "node": "node1", "volume": "pvc-data",
                         "claim": "lab/homestead-data", "replicas": 2, "phase": "stopped", "result": "under way"}
                (self.dir / "state.json").write_text(json.dumps({"reset": [entry]}))
                self.kube.forbidden, self.kube.replicas = forbidden, 0
                self.detach()
                self.assertEqual("reset", self.make("node1").step())
                self.assertEqual(2, self.kube.replicas)

    def test_kubernetes_not_answering_only_waits(self):
        self.dog.step()
        self.now += W.STALE_PATIENCE
        self.kube.refuse = urllib.error.HTTPError("/deploy", 403, "forbidden", {}, None)
        self.assertEqual("waiting", self.dog.step())
        self.assertFalse((self.dir / "state.json").exists(), "nothing recorded, nothing done")


class ResetAlertTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ROOT / "server"))
        import homestead_probe
        self.probe = homestead_probe
        self.entry = {"boot_id": "b", "at": 1_800_000_000.0, "node": "node1", "volume": "pvc-data", "claim": "lab/homestead-data",
                      "replicas": 1, "phase": "done", "result": "accepted"}

    def facts(self, entry, now=1_800_000_600.0):
        return self.probe.watchdog_alert_facts({"node1": {"watchdog": {"salvaged": [], "reset": [entry]}}}, now)

    def test_a_reset_is_said_with_why_and_how_to_avoid_it(self):
        (fact,) = self.facts(self.entry)
        self.assertEqual("Homestead was stopped and started again to free its data volume after a restart", fact["title"])
        self.assertTrue(fact["body"].startswith("After node1 restarted without a drain, Longhorn kept Homestead's data volume "
                                                "pvc-data attached without running it, so Homestead could not start."))
        self.assertIn("Restart host", fact["body"])
        self.assertEqual(("watchdog-reset:pvc-data:1800000000", "degraded"), (fact["key"], fact["severity"]))

    def test_an_unfinished_reset_says_so_and_one_under_way_or_a_week_old_is_not_shown(self):
        (fact,) = self.facts(dict(self.entry, result="started again: pvc-data did not detach within 10 minutes"))
        self.assertIn("did not finish", fact["title"])
        self.assertIn("did not detach within 10 minutes", fact["body"])
        self.assertEqual([], self.facts(dict(self.entry, phase="stopped")))
        for result in ("refused (HTTP Error 403: Forbidden)", "not stopped: Kubernetes did not confirm the request"):
            (fact,) = self.facts(dict(self.entry, result=result))
            self.assertIn(f"was {result}. It is not tried again", fact["body"])
            self.assertNotIn("stopped Homestead", fact["body"])
        self.assertEqual([], self.facts(self.entry, now=self.entry["at"] + 8 * 86400))


class HelmInstallTests(unittest.TestCase):
    """The chart's defaults: Homestead in the release's namespace and the
    probe in the apps' (#1897). Homestead starts, the watchdog reads what it
    was told, and each request of both is checked against the chart's roles."""
    CM = "/api/v1/namespaces/lab/configmaps/homestead-nodeprobe"
    DS = "/apis/apps/v1/namespaces/lab/daemonsets/homestead-nodeprobe"
    POD = "/api/v1/namespaces/homestead/pods/homestead-7d9f8-new"

    def setUp(self):
        for folder in ("server", "scripts", "tests"):
            sys.path.insert(0, str(ROOT / folder))
        import homestead_kube as K
        import homestead_probe
        import homestead_self
        from fakes.kube import Kube as Cluster
        from rebind import keep, keep_bound, rebind
        self.K, self.probe, self.SELF = K, homestead_probe, homestead_self
        self.kube = self.enterContext(Cluster())
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "boot_id").write_text("boot-1\n")
        (self.dir / "namespace").write_text("homestead")
        keep_bound(self, homestead_probe, homestead_probe.NAMES)
        keep(self, homestead_probe, ("LAST", "ACCOUNT", "WATCHDOG", "WATCHDOG_READ", "POD_UNREAD", "IN_CLUSTER"))
        homestead_probe.LAST, homestead_probe.ACCOUNT, homestead_probe.WATCHDOG = {}, [None], [""]
        homestead_probe.WATCHDOG_READ, homestead_probe.POD_UNREAD = [0.0], [""]
        homestead_probe.IN_CLUSTER = str(self.dir / "namespace")
        homestead_probe.bind(K.kget, K.ksend, "lab", lambda: b"k" * 32)
        rebind(self, homestead_self, K.kget, K.ksend, "homestead", "2.8.49", str(self.dir))
        self.enterContext(mock.patch.dict(os.environ, {"HOSTNAME": "homestead-7d9f8-new"}))
        self.kube.add({"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": "homestead-nodeprobe", "namespace": "lab"}})
        self.kube.add({"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "homestead", "namespace": "homestead"},
                       "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "homestead"}}, "template": {"metadata": {}, "spec": {}}}})
        for name, app in (("homestead-7d9f8", "homestead"), ("web-5f6", "web")):
            self.kube.add({"apiVersion": "apps/v1", "kind": "ReplicaSet", "metadata": {"name": name, "namespace": "homestead", "uid": "rs-" + app}})
        for name, app in (("homestead-7d9f8-old", "homestead"), ("homestead-7d9f8-new", "homestead"), ("web-5f6-1", "web")):
            self.kube.add(self.pod(name, app))
        self.installed_by_the_chart()

    @staticmethod
    def pod(name, app, claim="homestead-data"):
        return {"apiVersion": "v1", "kind": "Pod",
                "metadata": {"name": name, "namespace": "homestead", "labels": {"app": app},
                             "ownerReferences": [{"apiVersion": "apps/v1", "kind": "ReplicaSet", "uid": "rs-" + app, "controller": True,
                                                  "name": name.rsplit("-", 1)[0]}]},
                "spec": {"volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": claim}} if claim
                                     else {"name": "data", "emptyDir": {}}]},
                "status": {"conditions": [{"type": "Ready", "status": "False"}]}}

    def installed_by_the_chart(self):
        """The probe at this release, as Helm puts it there: told nothing."""
        self.probe.ensure_helper_key()
        configmap, daemonset = self.probe.manifest("2.8.49")
        spec = daemonset["spec"]["template"]["spec"]
        spec["serviceAccountName"] = "homestead-nodeprobe"
        spec["volumes"][-1]["secret"]["secretName"] = self.probe.NAMES.object_name("smart-key")
        self.kube.add(configmap)
        self.kube.add(daemonset)

    def start(self):
        """One start of Homestead: the writes it made."""
        before = len(self.kube.writes)
        self.probe.reconcile("2.8.49")
        return [(method, path) for method, path, *_ in self.kube.writes[before:]]

    def told(self):
        return json.loads(self.kube.object(self.CM)["data"].get("homestead.json", "{}"))

    def allowed(self, account, namespace, method, path):
        """Whether the chart, installed with its defaults, lets the account do this."""
        import render_chart
        text = render_chart.rbac().replace(render_chart.APPS, "lab").replace(render_chart.SELF, "homestead")
        text = "\n".join(line for line in text.splitlines() if not line.startswith("{{"))      # the if and the end round it all
        docs = [self.SELF.YAML.loads(doc) for doc in text.split("\n---\n")]
        bound = {(doc["roleRef"]["kind"], doc["roleRef"]["name"], doc["metadata"].get("namespace")) for doc in docs if "roleRef" in doc
                 and {"kind": "ServiceAccount", "name": account, "namespace": namespace} in doc["subjects"]}
        parts = path.split("?")[0].strip("/").split("/")
        group, rest = ("", parts[2:]) if parts[0] == "api" else (parts[1], parts[3:])
        where, resource, name = rest[1], "/".join(rest[2:3] + rest[4:5]), (rest[3:] or [None])[0]
        verb = {"GET": "get" if name else "list", "POST": "create", "PUT": "update", "PATCH": "patch", "DELETE": "delete"}[method]
        return any(self.SELF._covers(rule, (group, resource, verb, name)) for doc in docs if doc["kind"] in ("Role", "ClusterRole")
                   and (doc["kind"], doc["metadata"]["name"], doc["metadata"].get("namespace")) in bound
                   and doc["metadata"].get("namespace") in (None, where) for rule in doc["rules"])

    def test_the_next_start_names_homesteads_data_in_its_own_namespace_and_restarts_nothing(self):
        self.kube.reads.clear()
        self.assertEqual([("PUT", self.CM)], self.start(), "a write to the DaemonSet would restart the probe on every host")
        self.assertEqual({"namespace": "homestead", "deployment": "homestead", "claims": ["homestead-data"]}, self.told())
        self.assertNotIn("nothing to look after", self.probe.status()["detail"])
        for method, path in [("GET", path) for path, *_ in self.kube.reads] + [("PUT", self.CM)]:
            self.assertTrue(self.allowed("homestead", "homestead", method, path), f"{method} {path}")
        self.assertEqual([], self.start(), "told once")

    def test_the_watchdog_frees_homesteads_volume_with_the_rights_the_chart_gives(self):
        self.start()
        (self.dir / "conf.json").write_text(self.kube.object(self.CM)["data"].get("homestead.json", "{}"))
        stuck = attached()
        stuck["kubernetesStatus"]["namespace"] = "homestead"
        longhorn, now, asked = Longhorn(), [1000.0], []
        longhorn.volumes = [stuck]

        def kube(method, path, body=None, ctype="application/json"):
            asked.append((method, path))
            self.assertTrue(self.allowed("homestead-nodeprobe", "lab", method, path), f"refused: {method} {path}")
            return self.kube(method, path, body, ctype)
        dog = W.Watchdog("node1", get=longhorn.get, clock=lambda: now[0], kube=kube, conf=str(self.dir / "conf.json"),
                         state=str(self.dir / "state.json"), boot_id=str(self.dir / "boot_id"))

        def replicas():
            return self.kube.object("/apis/apps/v1/namespaces/homestead/deployments/homestead")["spec"]["replicas"]
        self.assertEqual("waiting", dog.step())
        now[0] += W.STALE_PATIENCE
        dog.step()
        self.assertEqual(0, replicas(), dog.snapshot())
        now[0] += W.POD_GRACE
        dog.step()
        self.assertEqual(["homestead-7d9f8-new", "homestead-7d9f8-old"], sorted(p.rsplit("/", 1)[1] for m, p in asked if m == "DELETE"))
        self.assertIsNotNone(self.kube.object("/api/v1/namespaces/homestead/pods/web-5f6-1"), "another app's pod beside it stays")
        longhorn.volumes = [dict(stuck, state="detached", controllers=[])]
        self.assertEqual("reset", dog.step())
        self.assertEqual(1, replicas())
        (entry,) = dog.snapshot()["reset"]
        self.assertEqual(("homestead/homestead-data", "accepted"), (entry["claim"], entry["result"]))
        self.assertEqual(1, len(self.probe.watchdog_alert_facts({"node1": {"watchdog": dog.snapshot()}}, now[0] + 60)))

    def test_status_says_when_the_watchdog_has_nothing_to_look_after(self):
        def refused():
            self.kube.fail(self.POD, 403)

        def no_claim():
            self.kube.add(self.pod("homestead-7d9f8-new", "homestead", claim=None))

        def no_deployment():
            pod = self.pod("homestead-7d9f8-new", "homestead")
            pod["metadata"]["ownerReferences"][0]["controller"] = False
            self.kube.add(pod)
        for change, why in ((no_deployment, "Homestead's pod has no volume claim, or no Deployment runs it."),
                            (refused, "Homestead's own pod could not be read (HTTP 403)."), (no_claim, "Homestead's pod has no volume claim")):
            with self.subTest(why):
                change()
                self.assertEqual([], self.start())
                detail = self.probe.status()["detail"]
                self.assertIn("has nothing to look after. " + why, detail)
                self.assertTrue(detail.startswith("homestead-nodeprobe is running this release's scripts. The watchdog"), detail)
        self.kube.add(self.pod("homestead-7d9f8-new", "homestead"))
        self.start()
        self.assertNotIn("nothing to look after", self.probe.status()["detail"], "gone once it is told")
        refused()
        self.assertEqual([], self.start())
        self.assertNotIn("nothing to look after", self.probe.status()["detail"], "it still has what it was told before")

    def test_outside_the_cluster_or_without_a_probe_status_raises_no_alarm(self):
        self.kube.discard(self.POD)
        self.start()
        self.assertIn("could not be read (HTTP 404)", self.probe.status()["detail"], "in the cluster it is said")
        (self.dir / "namespace").unlink()
        self.start()
        self.assertEqual("homestead-nodeprobe is running this release's scripts", self.probe.status()["detail"])
        (self.dir / "namespace").write_text("homestead")
        self.kube.discard(self.DS)
        self.start()
        self.assertEqual("the node probe is not installed", self.probe.status()["detail"])

    def test_a_probe_installed_while_homestead_runs_is_told_at_once(self):
        import homestead_baseline as BASELINE
        from rebind import rebind

        def from_settings():
            BASELINE.ROUTES["POST", "/api/node/probe/install"][1](SimpleNamespace(body={}))
        for how, install in (("automatic", BASELINE.probe_tick), ("Settings", from_settings)):
            for own in ("homestead", "lab"):
                with self.subTest(how, own=own):
                    self.probe.remove()
                    data = self.dir / f"{how}-{own}"
                    data.mkdir()
                    rebind(self, BASELINE, self.K.kget, None, lambda: {}, "lab", str(data), None, self.probe, "2.8.49")
                    self.SELF.NS = own
                    for name in ("homestead-7d9f8", "homestead-7d9f8-new"):
                        kind = "pods" if name.endswith("new") else "replicasets"
                        base = f"/{'api' if kind == 'pods' else 'apis/apps'}/v1/namespaces"
                        obj = self.kube.object(f"{base}/homestead/{kind}/{name}")
                        obj["metadata"].update(namespace=own)
                        self.kube.add(obj)
                    before = len(self.kube.writes)
                    install()
                    self.assertEqual({"namespace": own, "deployment": "homestead", "claims": ["homestead-data"]}, self.told())
                    self.assertEqual("homestead-nodeprobe installed. Each host reports once its pod is ready.", self.probe.status()["detail"])
                    self.assertEqual([("POST", self.CM.rsplit("/", 1)[0]), ("POST", self.DS.rsplit("/", 1)[0])],
                                     [(m, p) for m, p, *_ in self.kube.writes[before:]], "rolled out once")
                    self.assertEqual([], self.start(), "nothing is left for the next start")

    def test_an_install_that_cannot_read_homesteads_pod_succeeds_and_says_so(self):
        self.probe.remove()
        self.assertEqual("the node probe was removed", self.probe.status()["detail"])
        self.kube.fail(self.POD, 403)
        self.assertEqual("installed", self.probe.install("2.8.49")["state"], "the read does not stop the install")
        with self.assertRaisesRegex(ValueError, "already installed"):
            self.probe.install("2.8.49")
        self.assertIn("ready. The watchdog", self.probe.status()["detail"])
        self.assertIn("has nothing to look after. Homestead's own pod could not be read (HTTP 403).", self.probe.status()["detail"])
        self.assertEqual([("PUT", self.CM)], self.start(), "told at the next start, without a rollout")
        self.assertNotIn("nothing to look after", self.probe.status()["detail"])

    def test_an_install_over_a_configmap_left_from_before_says_what_that_one_tells_the_watchdog(self):
        self.kube.discard(self.DS)
        self.probe.install("2.8.49")
        self.assertIn("has nothing to look after. Homestead names its data volume when it next starts.", self.probe.status()["detail"])
        for change, why in ((lambda: self.kube.fail(self.POD, 403), "could not be read (HTTP 403)"),
                            (lambda: self.kube.add(self.pod("homestead-7d9f8-new", "homestead", claim=None)), "has no volume claim")):
            self.kube.discard(self.DS)
            change()
            self.probe.install("2.8.49")
            self.assertIn(why, self.probe.status()["detail"], "the reason at hand, not a promise")
        self.kube.discard(self.DS)
        self.kube.fail(self.CM, 500, method="GET", times=9)
        self.probe.install("2.8.49")
        self.assertNotIn("nothing to look after", self.probe.status()["detail"], "unread: nothing is claimed of it")
        self.kube.stop_failing()
        self.kube.add(self.pod("homestead-7d9f8-new", "homestead"))
        self.start()
        self.kube.discard(self.DS)
        self.probe.install("2.8.49")
        self.assertNotIn("nothing to look after", self.probe.status()["detail"])

    def untold(self):
        """A start that could not read Homestead's pod, for good."""
        self.kube.fail(self.POD, 403)
        self.start()
        self.assertIn("nothing to look after", self.probe.status()["detail"])

    def test_the_status_forgets_it_once_the_probe_is_removed_or_installed_again(self):
        self.untold()
        self.probe.remove()
        self.assertEqual("the node probe was removed", self.probe.status()["detail"])
        self.probe.install("2.8.49")
        configmap = self.kube.object(self.CM)
        configmap["data"].pop("homestead.json")
        self.kube.add(configmap)
        self.untold()
        for path in (self.DS, self.CM):      # with kubectl
            self.kube.discard(path)
        self.probe.install("2.8.49")
        self.assertEqual("homestead-nodeprobe installed. Each host reports once its pod is ready.", self.probe.status()["detail"])

    def test_the_status_follows_what_another_copy_of_homestead_told_the_probe(self):
        now = [5000.0]
        self.enterContext(mock.patch.object(self.probe.time, "monotonic", lambda: now[0]))
        self.untold()
        configmap = self.kube.object(self.CM)
        configmap["data"]["homestead.json"] = json.dumps(dict(CONF, namespace="homestead"))
        self.kube.add(configmap)
        self.kube.reads.clear()
        self.probe.status()
        self.assertEqual([], self.kube.reads, "not read again at each call")
        now[0] += self.probe.WATCHDOG_STANDS
        self.kube.fail(self.CM, 500, method="GET", times=9)
        self.assertIn("nothing to look after", self.probe.status()["detail"], "unread: it stands")
        self.kube.stop_failing()
        self.kube.reads.clear()
        self.assertIn("nothing to look after", self.probe.status()["detail"])
        self.assertEqual([], self.kube.reads, "a failed look waits its turn too")
        now[0] += self.probe.WATCHDOG_STANDS
        self.assertNotIn("nothing to look after", self.probe.status()["detail"])
        self.probe.status()
        self.assertEqual([self.CM], [path for path, *_ in self.kube.reads], "read once, then no more")

    def at_start(self):
        """Homestead's start-up thread: how long it waited between its looks."""
        import homestead_cluster_server as CLUSTER
        waits = []
        with mock.patch.object(CLUSTER, "self_data_activity", contextlib.nullcontext, create=True), \
                mock.patch.object(CLUSTER, "HOMESTEAD_VERSION", "2.8.49", create=True), \
                mock.patch.object(CLUSTER.NODES, "start_probes"), \
                mock.patch.object(CLUSTER.ALLOCATION_PROBE, "reconcile", return_value={"state": "current", "detail": ""}) as helper, \
                mock.patch.object(CLUSTER.SETTLE.time, "sleep", waits.append), contextlib.redirect_stdout(io.StringIO()):
            CLUSTER._upgrade_node_probe()
        helper.assert_called_once()
        return waits

    def test_a_start_asks_again_for_a_pod_it_could_not_read(self):
        self.kube.fail(self.POD, 500, times=1)
        self.assertEqual([30], self.at_start())
        self.assertEqual("homestead", self.told()["namespace"])
        self.assertNotIn("nothing to look after", self.probe.status()["detail"])

    def test_a_start_stops_asking_for_a_pod_it_never_reads(self):
        for code, waits in ((500, [30, 60, 120]), (403, []), (404, [])):
            with self.subTest(code):
                self.kube.fail(self.POD, code, times=99)
                self.assertEqual(waits, self.at_start(), "a refusal is an answer, and the rest of the start goes on")
                self.assertIn(f"could not be read (HTTP {code})", self.probe.status()["detail"])
                self.kube.stop_failing()

    def test_what_helm_wrote_on_the_configmap_stays(self):
        configmap = self.kube.object(self.CM)
        helm = {"meta.helm.sh/release-name": "homestead", "meta.helm.sh/release-namespace": "homestead"}
        configmap["metadata"].update(labels={"app.kubernetes.io/managed-by": "Helm"}, annotations=dict(helm))
        self.kube.add(configmap)
        self.assertEqual([("PUT", self.CM)], self.start())
        meta = self.kube.object(self.CM)["metadata"]
        self.assertEqual({"app.kubernetes.io/managed-by": "Helm"}, meta.get("labels"))
        self.assertEqual({**helm, "homestead.io/probe-scripts": "2.8.49"}, meta["annotations"])


if __name__ == "__main__":
    unittest.main()
