"""Reading the host list never changes a host.

The Hosts page, the Dashboard and the previews that need the hosts all start
the same computation (homestead_nodes.get_nodes). It used to bring each host's
automatic hardware labels up to date itself, so a read could PATCH a node.
Only the leader's hardware loop and Rescan hosts do that now."""
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

import server
import homestead_cluster_server as CLUSTER
from fakes.kube import Kube

HW = server.HW
NODES = server.NODES
PROBES = NODES.PROBES
AUTO = HW.AUTO_ANNOTATION
LABEL = "hardware/coral-usb"
MAP = f"/api/v1/namespaces/{HW.NS}/configmaps/{HW._hardware_map()}"

CORAL = {"id": "coral_usb", "name": "Google Coral USB", "label": LABEL,
         "host_path": "/dev/bus/usb", "container_path": "/dev/bus/usb", "path_type": "Directory",
         "usb_ids": ["1a6e:089a"]}
PLUGGED = {"devices": {"usb": [{"vid": "1a6e", "pid": "089a"}]}}
UNPLUGGED = {"devices": {"usb": []}}


def node(name, labels=None, annotations=None):
    return {"apiVersion": "v1", "kind": "Node",
            "metadata": {"name": name, "labels": labels or {}, "annotations": annotations or {}}, "spec": {},
            "status": {"capacity": {"cpu": "4", "memory": "8Gi"}, "allocatable": {},
                       "conditions": [{"type": "Ready", "status": "True"}], "nodeInfo": {}, "addresses": []}}


def labelled(name):
    return node(name, {LABEL: "true"}, {AUTO: "coral_usb"})


class Stopped(Exception):
    """Ends a background loop after the rounds a test wants."""


class Base(unittest.TestCase):
    def setUp(self):
        server._cache.clear()
        self.addCleanup(server._cache.clear)
        self.temps = {}
        # What the probes last said; asked for with unreachable=True, also
        # what a host whose probe stopped answering said last.
        self.old = {}
        self.enterContext(mock.patch.object(
            NODES, "node_temps",
            lambda wait=True, unreachable=False: {**(self.old if unreachable else {}), **self.temps}))

    def cluster(self, *objects):
        features = {"apiVersion": "v1", "kind": "ConfigMap",
                    "metadata": {"name": HW._hardware_map(), "namespace": HW.NS},
                    "data": {"features.json": json.dumps([CORAL])}}
        return self.enterContext(Kube(features, *objects))

    def labels(self, kube, name):
        return kube.object(f"/api/v1/nodes/{name}")["metadata"].get("labels") or {}


class ReadingNeverWrites(Base):
    def rows(self):
        answer = NODES.ROUTES[("GET", "/api/nodes")][1](mock.Mock(query={}, body={}))
        return {row["name"]: row for row in answer}

    def test_a_device_plugged_in_shows_but_the_read_labels_nothing(self):
        kube = self.cluster(node("node-a"))
        self.temps = {"node-a": PLUGGED}
        row = self.rows()["node-a"]
        self.assertEqual([], kube.writes)
        self.assertTrue(row["hardware"]["coral_usb"], "the page still shows what the probe found")
        coral = next(x for x in row["hardware_inventory"] if x["id"] == "coral_usb")
        self.assertEqual((True, None), (coral["detected"], coral["explicit"]))

    def test_a_device_taken_out_shows_but_the_read_labels_nothing(self):
        kube = self.cluster(labelled("node-a"))
        self.temps = {"node-a": UNPLUGGED}
        row = self.rows()["node-a"]
        self.assertEqual([], kube.writes)
        self.assertFalse(row["hardware"]["coral_usb"])

    def test_a_host_whose_probe_was_not_read_keeps_its_label_and_its_feature(self):
        # The read took "no reading yet" for "no device" and removed the label.
        kube = self.cluster(labelled("node-a"))
        row = self.rows()["node-a"]
        self.assertEqual([], kube.writes)
        self.assertEqual("true", self.labels(kube, "node-a").get(LABEL))
        self.assertTrue(row["hardware"]["coral_usb"], "its label is what the scheduler goes by")
        coral = next(x for x in row["hardware_inventory"] if x["id"] == "coral_usb")
        self.assertEqual((False, None), (coral["detected"], coral["explicit"]))

    def test_the_last_reading_of_a_probe_that_stopped_answering_changes_no_label(self):
        kube = self.cluster(labelled("node-a"))
        self.old = {"node-a": UNPLUGGED}
        self.rows()
        self.assertEqual([], kube.writes)

    def test_the_impact_preview_labels_nothing(self):
        kube = self.cluster(node("node-a"), node("node-b"))
        self.temps = {"node-a": PLUGGED}
        NODES.node_impact("node-a")
        self.assertEqual([], kube.writes)


class InventoryWithoutAReading(unittest.TestCase):
    def coral(self, value, auto):
        return HW.inventory({LABEL: value} if value else {}, None, auto, [CORAL])[0]

    def test_a_persons_no_stays_a_no(self):
        row = self.coral("false", set())
        self.assertEqual((False, False), (row["explicit"], row["available"]))

    def test_no_label_is_not_available(self):
        row = self.coral(None, set())
        self.assertEqual((None, False), (row["explicit"], row["available"]))


class RescanHosts(Base):
    def test_one_host_that_refuses_its_label_is_said_after_the_others_are_done(self):
        kube = self.cluster(node("node-a"), node("node-b"))
        kube.fail("/api/v1/nodes/node-a", 500, times=9, method="PATCH")
        self.temps = {"node-a": PLUGGED, "node-b": PLUGGED}
        with mock.patch.object(PROBES, "run_round", lambda: None), self.assertRaises(urllib.error.HTTPError):
            NODES.ROUTES[("POST", "/api/hardware/rescan")][1](mock.Mock(query={}, body={}))
        self.assertEqual("true", self.labels(kube, "node-b").get(LABEL))


class TheLeadersLoopLabels(Base):
    def run_loop(self, rounds=1, leader=True):
        """rounds of the hardware loop, as its thread runs it; the waits between them."""
        waits = []

        def sleep(seconds):
            waits.append(seconds)
            if len(waits) >= rounds:
                raise Stopped
        self.beats, self.ports = [], []
        with mock.patch.object(CLUSTER.LEADER, "is_leader", lambda: leader), \
                mock.patch.object(CLUSTER.PORTS, "observe", self.ports.append), \
                mock.patch.object(CLUSTER, "beat", lambda name, every, error=None, **k: self.beats.append(error)), \
                mock.patch.object(CLUSTER.time, "sleep", sleep), self.assertRaises(Stopped):
            CLUSTER._hardware_loop()
        return waits

    def test_a_new_host_is_labelled_without_anyone_opening_a_page(self):
        kube = self.cluster(node("node-a"))
        self.temps = {"node-a": PLUGGED}
        self.run_loop()
        self.assertEqual("true", self.labels(kube, "node-a").get(LABEL))
        self.assertEqual("coral_usb", kube.object("/api/v1/nodes/node-a")["metadata"]["annotations"][AUTO])

    def test_another_replica_labels_nothing(self):
        kube = self.cluster(node("node-a"))
        self.temps = {"node-a": PLUGGED}
        self.run_loop(leader=False)
        self.assertEqual([], kube.writes)

    def test_it_runs_as_often_as_the_host_list_was_read(self):
        # The leader reads the host list every PAGE_SECONDS for the pages, and
        # labelled as it did: the loop must not be slower.
        self.cluster(node("node-a"))
        self.assertLessEqual(max(self.run_loop(rounds=2)), NODES.ROUTER.PAGE_SECONDS)

    def test_one_host_that_refuses_its_label_does_not_hold_up_the_others(self):
        kube = self.cluster(node("node-a"), node("node-b"))
        kube.fail("/api/v1/nodes/node-a", 500, times=9, method="PATCH")
        self.temps = {"node-a": PLUGGED, "node-b": PLUGGED}
        self.run_loop()
        self.assertEqual("true", self.labels(kube, "node-b").get(LABEL))
        self.assertIsNotNone(self.beats[-1], "the loop still says that a host was not labelled")
        self.assertEqual([self.temps], self.ports, "every host's ports are still watched")

    def unreadable(self, kube):
        """Two hosts with a Coral, the first serving NFS: what one round writes."""
        self.temps = {"node-a": {**PLUGGED, "nfs": {"server": True}}, "node-b": PLUGGED}
        self.run_loop()
        self.assertIsNotNone(self.beats[-1], "the task says the list could not be read")
        self.assertEqual({NODES.NFS.HOST_LABEL: "true"}, self.labels(kube, "node-a"),
                         "the NFS mark does not depend on the list")
        self.assertEqual({}, self.labels(kube, "node-b"))

    def test_definitions_that_could_not_be_read_label_nothing(self):
        # A timeout is not "no definitions saved": the built-in ones could
        # label a host for a feature an admin removed, and nothing would
        # take that label off again.
        kube = self.cluster(node("node-a"), node("node-b"))
        kube.fail(MAP, TimeoutError("timed out"), times=99)
        self.unreadable(kube)
        self.assertEqual(1, sum(path == MAP for path, _ in kube.reads), "not asked again for every host")

    def test_definitions_that_are_not_valid_label_nothing(self):
        for text in ("[,]", "{}", '[{"id": "Not valid"}]'):
            with self.subTest(text):
                kube = self.cluster(node("node-a"), node("node-b"))
                kube.add({"apiVersion": "v1", "kind": "ConfigMap",
                          "metadata": {"name": HW._hardware_map(), "namespace": HW.NS}, "data": {"features.json": text}})
                self.unreadable(kube)
                self.assertIn("hardware features", str(self.beats[-1]))

    def test_with_no_saved_list_the_built_in_definitions_label(self):
        kube = self.cluster(node("node-a"))
        kube.discard(MAP)
        self.temps = {"node-a": PLUGGED}
        self.run_loop()
        self.assertEqual("true", self.labels(kube, "node-a").get(LABEL))
        self.assertIsNone(self.beats[-1])


if __name__ == "__main__":
    unittest.main()
