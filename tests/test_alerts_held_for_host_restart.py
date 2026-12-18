"""Alerts that only say "this host is restarting" wait while Homestead restarts it.

While a host is in maintenance Homestead started (a restart or shutdown job,
an OS update), an alert whose cause is that host being away is held: not
raised, not sent, shown on one line, "Expected while node-a restarts: N".
Once the maintenance is over, each one gets a 15-minute grace to clear by
itself, then is raised with the time it started. A maintenance that runs out
raises them at once. Anything with another cause, or whose cause cannot be
shown from what Homestead read, is raised as before."""
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_alerts as ALERTS
import homestead_cluster as CLUSTER
import homestead_disks as DISKS
import homestead_history as HISTORY
import homestead_lhcapacity as LHCAP
import homestead_lhrebuild as LHREBUILD
import homestead_workloads as WORKLOADS
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import Kube
from rebind import keep_bound
import server  # noqa: F401  (binds what the Apps reader uses, as the app does)

T0 = 1_800_000_000
HOLD = ALERTS.HOLD
GRACE = 15 * 60     # the grace after the host is back, as the issue sets it
LONG_AGO = "2026-01-01T00:00:00Z"
NODES = [{"name": name, "status": "Ready", "labels": {"kubernetes.io/hostname": name, "kubernetes.io/os": "linux"}}
         for name in ("node-a", "node-b", "node-c")]
UNPLACED = ("0/3 nodes are available: 1 node(s) had untolerated taint {node.kubernetes.io/unreachable: }, "
            "2 node(s) didn't match Pod's node affinity/selector. preemption: 0/3 nodes are available: "
            "3 Preemption is not helpful for scheduling.")


def disk_facts(node="node-a"):
    """Longhorn's disk on node not ready, as the disks source reports it."""
    return DISKS.alert_facts({"nodes": {node: [{"longhorn": [
        {"ready": False, "id": "disk-1", "path": "/var/lib/longhorn", "problem": "Longhorn reports that it is not ready"}]}]}})


def capacity_facts(node="node-a"):
    """Longhorn scheduling blocked on node."""
    return LHCAP.alert_facts({"nodes": [{"name": node, "level": "bad", "blocked": "The host is not ready in Longhorn",
                                          "pct": 40, "allocated_gb": 40, "limit_gb": 100, "room_gb": 60}]})


def replica(volume, node, whole):
    spec = {"volumeName": volume, "nodeID": node}
    spec.update({"healthyAt": "2026-12-01T00:00:00Z"} if whole else {"failedAt": "2026-12-18T00:00:00Z"})
    return {"spec": spec, "status": {"currentState": "stopped"}}


def detached_facts(copies, wanted=1, volume="pvc-media"):
    """A detached volume short of copies: copies is [(host, whole)]."""
    volumes = [{"metadata": {"name": volume}, "spec": {"numberOfReplicas": wanted},
                "status": {"state": "detached", "kubernetesStatus": {"namespace": "apps", "pvcName": "app-media"}}}]
    rows = LHREBUILD.short(volumes, [replica(volume, host, whole) for host, whole in copies], 3)
    return LHREBUILD.alert_facts({"short": rows})


def volume(robustness, copies, wanted, name="app-data", **extra):
    """A volume row as the Volumes reader gives it; copies is [(host, whole)] or None (not read)."""
    return {"name": "pvc-" + name, "pvc_name": name, "robustness": robustness, "replicas": wanted,
            "copies": None if copies is None else [{"node": host, "whole": whole} for host, whole in copies], **extra}


def health_facts(volumes=(), workloads=(), nodes=NODES):
    issues = CLUSTER.classify_cluster_health(list(nodes), list(workloads), list(volumes))["health_issues"]
    return ALERTS.health_facts({"health_issues": issues})


def app_pod(pod_spec_extra, message=UNPLACED):
    """A Deployment of one replica whose one pod cannot be placed."""
    labels = {"app": "tunnel"}
    spec = {"containers": [{"name": "main", "image": "tunnel:1"}], **pod_spec_extra}
    deployment = {"apiVersion": "apps/v1", "kind": "Deployment",
                  "metadata": {"namespace": "apps", "name": "tunnel", "creationTimestamp": LONG_AGO},
                  "spec": {"replicas": 1, "selector": {"matchLabels": labels},
                           "template": {"metadata": {"labels": labels}, "spec": spec}},
                  "status": {"replicas": 1, "readyReplicas": 0, "unavailableReplicas": 1}}
    pod = {"apiVersion": "v1", "kind": "Pod",
           "metadata": {"namespace": "apps", "name": "tunnel-6c8d7f9b4-q7w2m", "labels": labels,
                        "creationTimestamp": LONG_AGO},
           "spec": spec, "status": {"phase": "Pending", "conditions": [
               {"type": "PodScheduled", "status": "False", "reason": "Unschedulable", "message": message}]}}
    with Kube(deployment, pod):
        return WORKLOADS.get_workloads()


PINNED_A = {"nodeSelector": {"kubernetes.io/hostname": "node-a"}}


class HeldForHostRestart(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        keep_bound(self, ALERTS, HISTORY)
        ALERTS.bind(temp.name)
        HISTORY.bind(temp.name)

    def restart(self, host="node-a", at=T0 - 30, job="op-1"):
        HISTORY.maintenance_open(host, "host reboot", job, now=at)

    def back(self, at, job="op-1", outcome="returned"):
        HISTORY.maintenance_close(job, now=at, outcome=outcome)

    def look(self, facts, at):
        """One alert look at time at: what it raised, worsened or resolved."""
        return ALERTS.observe({"restart-test": facts}, at)

    def looks(self, facts, start, end, every=20):
        fresh = []
        for at in range(start, end + 1, every):
            fresh += self.look(facts, at)
        return fresh

    def bell(self):
        """What the bell's /api/alerts answers; its devices, agents and health pill are not what is tested."""
        request = types.SimpleNamespace(user="ann", role="admin")
        with mock.patch.object(ALERTS, "DEVICES", [lambda user: []]), \
                mock.patch.object(ALERTS, "AGENTS", [lambda: {"enabled": False, "pending": 0}]), \
                mock.patch.object(ALERTS, "HEALTH", [lambda: None]):
            return ALERTS.ROUTES[("GET", "/api/alerts")][1](request)

    def every_kind(self):
        return (disk_facts() + capacity_facts() + detached_facts([("node-a", False)])
                + health_facts(volumes=[volume("faulted", [("node-a", False)], 1),
                                        volume("degraded", [("node-a", False), ("node-b", True), ("node-c", True)], 3,
                                               name="app-db")],
                               workloads=app_pod(PINNED_A)))

    # -- held while the host restarts ---------------------------------------------------------------

    def test_each_kind_caused_by_the_restarting_host_is_held_and_not_sent(self):
        facts = self.every_kind()
        self.assertEqual(6, len(facts), [f["key"] for f in facts])
        self.restart()
        self.assertEqual([], self.looks(facts, T0, T0 + 600), "nothing is raised, so nothing is sent")
        bell = self.bell()
        self.assertEqual([], bell["active"], "held alerts are not counted as needing attention")
        self.assertEqual([("node-a", 6)], [(g["host"], len(g["alerts"])) for g in bell["expected"]])
        titles = {a["title"] for a in bell["expected"][0]["alerts"]}
        self.assertIn("Longhorn disk is not ready on node-a", titles)
        self.assertIn("Longhorn scheduling is blocked on node-a", titles)
        self.assertIn("apps/app-media is detached with 0 of 1 copies", titles)
        self.assertIn("Volume app-data is faulted", titles)
        self.assertIn("Volume app-db is degraded", titles)
        self.assertIn("tunnel is not ready", titles)

    def test_the_grouped_line_counts_per_restarting_host(self):
        self.restart("node-a", job="op-1")
        self.restart("node-b", job="op-2")
        facts = disk_facts("node-a") + capacity_facts("node-a") + disk_facts("node-b")
        self.looks(facts, T0, T0 + 200)
        self.assertEqual([("node-a", 2), ("node-b", 1)],
                         [(g["host"], len(g["alerts"])) for g in self.bell()["expected"]])

    # -- after the host is back ------------------------------------------------------------------

    def test_an_alert_that_clears_within_the_grace_is_never_raised(self):
        facts = disk_facts() + detached_facts([("node-a", False)])
        self.restart()
        self.looks(facts, T0, T0 + 300)
        self.back(T0 + 300)
        fresh = self.looks(facts, T0 + 320, T0 + 300 + GRACE - 60)
        fresh += self.looks([], T0 + 300 + GRACE - 40, T0 + 300 + GRACE + 600)
        self.assertEqual([], fresh, "neither raised nor resolved: it was never news")
        self.assertEqual([], self.bell()["expected"])
        self.assertEqual([], ALERTS.log()["alerts"])

    def test_an_alert_still_there_after_the_grace_is_raised_with_when_it_started(self):
        facts = disk_facts() + capacity_facts()
        self.restart()
        self.look(facts, T0)
        self.looks(facts, T0 + 20, T0 + 300)
        self.back(T0 + 300)
        held = self.looks(facts, T0 + 320, T0 + 300 + GRACE - 20)
        self.assertEqual([], held, "the grace has not passed yet")
        raised = self.look(facts, T0 + 300 + GRACE + 20)
        self.assertEqual(["raised", "raised"], [e["phase"] for e in raised])
        self.assertEqual({"critical", "degraded"}, {e["severity"] for e in raised}, "with its full severity")
        self.assertEqual({T0}, {e["incident"] for e in raised}, "it started when the host went away")
        self.assertEqual(2, len(ALERTS.for_user(raised, "ann")), "held is never acknowledged")
        self.assertEqual(2, len(self.bell()["active"]))
        self.assertEqual([], self.bell()["expected"])

    def test_a_maintenance_that_runs_out_raises_them_at_once(self):
        facts = disk_facts() + capacity_facts()
        self.restart()
        self.looks(facts, T0, T0 + 300)
        self.back(T0 + 300, outcome="limit")
        raised = self.look(facts, T0 + 320)
        self.assertEqual(["raised", "raised"], [e["phase"] for e in raised])

    # -- other causes ---------------------------------------------------------------------------

    def test_a_volume_faulted_with_all_its_copies_elsewhere_is_raised_at_once(self):
        facts = health_facts(volumes=[volume("faulted", [("node-b", False), ("node-c", False)], 2)])
        self.restart()
        self.look(facts, T0)
        raised = self.look(facts, T0 + HOLD)
        self.assertEqual([("health:Volume:app-data", "raised")], [(e["key"], e["phase"]) for e in raised])

    def test_a_volume_also_short_of_a_copy_elsewhere_is_raised(self):
        facts = health_facts(volumes=[volume("degraded", [("node-a", False), ("node-b", False), ("node-c", True)], 3)])
        self.restart()
        self.look(facts, T0)
        self.assertEqual(["raised"], [e["phase"] for e in self.look(facts, T0 + HOLD)])

    def test_an_alert_whose_cause_changes_while_held_is_raised_at_once(self):
        self.restart()
        self.look(health_facts(volumes=[volume("faulted", [("node-a", False)], 1)]), T0)
        self.assertEqual([], self.look(health_facts(volumes=[volume("faulted", [("node-a", False)], 1)]), T0 + 200))
        moved = health_facts(volumes=[volume("faulted", [("node-b", False)], 1)])
        self.assertEqual(["raised"], [e["phase"] for e in self.look(moved, T0 + 220)])

    def test_an_alert_whose_cause_can_no_longer_be_shown_is_raised_at_once(self):
        self.restart()
        self.look(health_facts(volumes=[volume("faulted", [("node-a", False)], 1)]), T0)
        self.assertEqual([], self.look(health_facts(volumes=[volume("faulted", [("node-a", False)], 1)]), T0 + 200))
        unread = health_facts(volumes=[volume("faulted", None, 1)])
        self.assertEqual(["raised"], [e["phase"] for e in self.look(unread, T0 + 220)],
                         "an earlier look's attribution does not stay with the alert")

    def test_a_failed_rebuild_is_raised_even_with_a_copy_on_the_restarting_host(self):
        failed = volume("degraded", [("node-a", False), ("node-b", True), ("node-c", True)], 3,
                        rebuild={"pct": 40, "error": "replica rebuild failed: no space left on disk"})
        facts = health_facts(volumes=[failed])
        self.restart()
        self.look(facts, T0)
        self.assertEqual(["raised"], [e["phase"] for e in self.look(facts, T0 + HOLD)])

    def test_maintenance_a_person_declared_holds_nothing(self):
        HISTORY.maintenance_declare("node-a", "drive swap", "op-declared", T0 + 7200, cordoned_before=False,
                                    node_uid="uid-a", now=T0 - 30)
        facts = disk_facts() + capacity_facts()
        self.look(facts, T0)
        self.assertEqual(2, len(self.look(facts, T0 + HOLD)))
        self.assertEqual([], self.bell()["expected"])

    def test_harvester_maintenance_mode_holds_nothing(self):
        HISTORY.maintenance_open("node-a", "Harvester maintenance", "harvester:node-a:1", now=T0 - 30)
        facts = disk_facts() + capacity_facts()
        self.look(facts, T0)
        self.assertEqual(2, len(self.look(facts, T0 + HOLD)))

    def test_a_cluster_shutdown_holds_like_a_restart(self):
        HISTORY.maintenance_open("node-a", "cluster shutdown", "cs:1:node-a", now=T0 - 30)
        self.assertEqual([], self.looks(disk_facts(), T0, T0 + 300))
        self.assertEqual([("node-a", 1)], [(g["host"], len(g["alerts"])) for g in self.bell()["expected"]])

    def test_a_look_that_could_not_read_a_held_alert_keeps_when_it_started(self):
        facts = disk_facts()
        self.restart()
        self.looks(facts, T0, T0 + 200)
        self.look(None, T0 + 220)                 # its source could not be read
        self.look([{"unknown_key": facts[0]["key"]}], T0 + 240)
        self.looks(facts, T0 + 260, T0 + 300)
        self.back(T0 + 300)
        raised = self.looks(facts, T0 + 320, T0 + 300 + GRACE + 40)
        self.assertEqual([("raised", T0)], [(e["phase"], e["incident"]) for e in raised])

    def test_a_pod_whose_rules_allow_every_host_is_raised(self):
        facts = health_facts(workloads=app_pod({"nodeSelector": {"kubernetes.io/os": "linux"}}))
        self.restart()
        self.look(facts, T0)
        self.assertEqual(["raised"], [e["phase"] for e in self.look(facts, T0 + HOLD)])

    def test_another_hosts_alerts_are_raised_as_before(self):
        self.restart("node-a")
        facts = disk_facts("node-b") + capacity_facts("node-c")
        self.look(facts, T0)
        self.assertEqual(2, len(self.look(facts, T0 + HOLD)))

    def test_a_host_down_without_homestead_maintenance_is_raised_as_before(self):
        facts = disk_facts() + capacity_facts() + detached_facts([("node-a", False)])
        self.look(facts, T0)
        self.assertEqual(3, len(self.look(facts, T0 + HOLD)))
        self.assertEqual([], self.bell()["expected"])

    def test_a_cause_that_cannot_be_shown_is_raised(self):
        unread = health_facts(volumes=[volume("faulted", None, 1)])
        anywhere = health_facts(workloads=app_pod({}))
        other_reason = health_facts(workloads=app_pod(PINNED_A, "0/3 nodes are available: 3 node(s) didn't have free "
                                                                 "ports for the requested pod ports."))
        pinned_elsewhere = health_facts(workloads=app_pod({"nodeSelector": {"kubernetes.io/hostname": "node-b"}}))
        self.restart()
        for name, facts in (("copies not read", unread), ("may run anywhere", anywhere),
                            ("another scheduling reason", other_reason), ("pinned to another host", pinned_elsewhere)):
            with self.subTest(name):
                fresh = tempfile.TemporaryDirectory()
                self.addCleanup(fresh.cleanup)
                ALERTS.bind(fresh.name)     # each its own alert state; the maintenance stays
                self.assertEqual(1, len(facts))
                ALERTS.observe({name: facts}, T0)
                raised = ALERTS.observe({name: facts}, T0 + HOLD)
                self.assertEqual(["raised"], [e["phase"] for e in raised])

    def test_history_that_cannot_be_read_holds_nothing(self):
        facts = disk_facts()
        self.restart()
        with mock.patch.object(HISTORY, "_read", side_effect=OSError("disk")):
            self.look(facts, T0)
            self.assertEqual(["raised"], [e["phase"] for e in self.look(facts, T0 + HOLD)])


if __name__ == "__main__":
    unittest.main()
