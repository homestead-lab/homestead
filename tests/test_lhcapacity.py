import sys
import unittest
import urllib.error
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_kube as K
import homestead_lhcapacity as LHCAP
from fakes.kube import Kube

GiB = 1024 ** 3
LH_VERSION = "longhorn.io/v1beta2"


def node(name, size, scheduled, available, allow=True):
    return {"apiVersion": LH_VERSION, "kind": "Node", "metadata": {"namespace": "longhorn-system", "name": name},
            "spec": {"allowScheduling": allow, "disks": {"d": {"path": "/var/lib/harvester/defaultdisk"}}},
            "status": {"diskStatus": {"d": {"storageMaximum": size * GiB, "storageScheduled": scheduled * GiB,
                                            "storageAvailable": available * GiB}}}}


def setting(name, value):
    return {"apiVersion": LH_VERSION, "kind": "Setting", "metadata": {"namespace": "longhorn-system", "name": name},
            "value": value}


class Cluster:
    """Longhorn's settings and nodes on the shared fake API (tests/fakes/kube.py).
    Every Longhorn setting exists, as after an install; one never set has an
    empty value."""
    def __init__(self, test, over="100", harvester=False, nodes=None):
        self.kube = test.enterContext(Kube(
            setting(LHCAP.OVER, over), setting(LHCAP.MINIMAL, "25"), setting(LHCAP.V2, "false"),
            setting(LHCAP.REBUILD, ""),
            {"apiVersion": "harvesterhci.io/v1beta1", "kind": "Setting",
             "metadata": {"name": "longhorn-v2-data-engine-enabled"}, "value": "false"},
            *(nodes or (node("node1", 117, 99, 90), node("node2", 396, 160, 380)))))
        test.addCleanup(LHCAP.bind, *(getattr(LHCAP, name, None) for name in ("kget", "ksend", "v2_status")))
        LHCAP.bind(K.kget, K.ksend, lambda: {"enabled": False, "harvester_setting": False if harvester else None})

    @property
    def sent(self):
        return [(method, path, body) for method, path, body, _ in self.kube.writes]


class CapacityTests(unittest.TestCase):
    def test_room_and_the_largest_volume_that_fits(self):
        Cluster(self)
        cap = LHCAP.status()
        one, two = cap["nodes"]
        self.assertEqual((99.0, 117.0, 18.0, "warn"), (one["allocated_gb"], one["limit_gb"], one["room_gb"], one["level"]))
        self.assertEqual((236.0, "ok"), (two["room_gb"], two["level"]))
        self.assertIn("allocation limit", LHCAP.alert_facts(cap)[0]["title"])
        # Two copies need two nodes with room: node1's is the limit.
        self.assertEqual({"1": 236.0, "2": 18.0, "3": 0.0}, cap["largest"])

    def test_over_provisioning_raises_the_limit(self):
        Cluster(self, over="200")
        one = LHCAP.status()["nodes"][0]
        self.assertEqual((234.0, 135.0), (one["limit_gb"], one["room_gb"]))

    def test_physical_rebuild_budget_is_not_logical_overprovisioning(self):
        Cluster(self, over="200", nodes=[node("node1", 458, 193, 219)])
        n = LHCAP.status()["nodes"][0]
        self.assertEqual(723, n["room_gb"])
        self.assertEqual(104.5, n["physical_room_gb"])
        self.assertLess(n["physical_room_gb"], 191)  # existing replica footprint cannot rebuild here

    def test_rebuild_budget_is_best_eligible_disk_not_sum_of_disks(self):
        n = node("node1", 100, 10, 80)
        n["spec"]["disks"]["other"] = {}
        n["status"]["diskStatus"]["other"] = node("other", 100, 10, 90)["status"]["diskStatus"]["d"]
        c = Cluster(self, nodes=[n])
        self.assertEqual(65, LHCAP.status()["nodes"][0]["physical_room_gb"])
        n["spec"]["disks"]["other"]["allowScheduling"] = False
        c.kube.add(n)
        self.assertEqual(55, LHCAP.status()["nodes"][0]["physical_room_gb"])
        n["spec"]["allowScheduling"] = False
        c.kube.add(n)
        self.assertEqual(0, LHCAP.status()["nodes"][0]["physical_room_gb"])

    def test_a_disk_short_of_free_space_or_switched_off_takes_nothing(self):
        Cluster(self, nodes=[node("node1", 100, 10, 20), node("node2", 100, 10, 90, allow=False)])
        one, two = LHCAP.status()["nodes"]
        self.assertIn("physically free", one["blocked"])
        self.assertEqual((0.0, "crit"), (one["room_gb"], one["level"]))
        self.assertIn("scheduling is off", two["blocked"])
        facts = LHCAP.alert_facts(LHCAP.status())
        self.assertEqual(["capacity:node1", "capacity:node2"], [f["key"] for f in facts])
        # Longhorn's own refusal is a warning; a setting a person chose is information.
        self.assertEqual(("degraded", "Longhorn scheduling is blocked on node1"),
                         (facts[0]["severity"], facts[0]["title"]))
        self.assertEqual(("info", "New volume copies are turned off on node2"),
                         (facts[1]["severity"], facts[1]["title"]))

    def test_a_host_with_no_longhorn_disks_is_information_not_blocked_scheduling(self):
        bare = node("agent1", 100, 0, 100)
        bare["spec"]["disks"], bare["status"]["diskStatus"] = {}, {}
        Cluster(self, nodes=[node("node1", 100, 10, 90), bare])
        facts = LHCAP.alert_facts(LHCAP.status())
        self.assertEqual(1, len(facts))
        fact = facts[0]
        self.assertEqual(("capacity:agent1", "info", "agent1 has no Longhorn disks"),
                         (fact["key"], fact["severity"], fact["title"]))
        self.assertNotIn("blocked", fact["body"])
        self.assertEqual("agent1 has a Longhorn disk now", fact["resolved"])

    def test_a_disk_job_or_a_host_setting_is_not_told_to_allow_new_copies(self):
        # Homestead's own disk jobs turn copies off with an eviction; a host-level setting is
        # not on the Disks dialog. Neither entry advises Allow new copies.
        moving = node("node1", 100, 10, 90)
        moving["spec"]["disks"]["d"].update(allowScheduling=False, evictionRequested=True)
        Cluster(self, nodes=[moving, node("node2", 100, 10, 90, allow=False)])
        facts = {f["key"]: f for f in LHCAP.alert_facts(LHCAP.status())}
        self.assertIn("A disk job is moving copies off this host", facts["capacity:node1"]["body"])
        self.assertIn("turned off for this host in Longhorn", facts["capacity:node2"]["body"])
        self.assertTrue(all("Allow new copies" not in f["body"] and f["severity"] == "info" for f in facts.values()))

    def test_every_disk_turned_off_is_information_and_a_longhorn_refusal_still_warns(self):
        off = node("node1", 100, 10, 90)
        off["spec"]["disks"]["d"]["allowScheduling"] = False
        refused = node("node2", 100, 10, 90)
        refused["status"]["diskStatus"]["d"]["conditions"] = [
            {"type": "Schedulable", "status": "False", "message": "the disk is not ready"}]
        Cluster(self, nodes=[off, refused, node("node3", 100, 10, 90)])
        facts = {f["key"]: f for f in LHCAP.alert_facts(LHCAP.status())}
        self.assertEqual(["capacity:node1", "capacity:node2"], sorted(facts))
        self.assertEqual(("info", "New volume copies are turned off on node1"),
                         (facts["capacity:node1"]["severity"], facts["capacity:node1"]["title"]))
        self.assertIn("choose Disks on the Volumes page, then Allow new copies", facts["capacity:node1"]["body"])
        self.assertEqual("New volume copies are allowed on node1 again", facts["capacity:node1"]["resolved"])
        self.assertEqual(("degraded", "Longhorn scheduling is blocked on node2", "the disk is not ready"),
                         (facts["capacity:node2"]["severity"], facts["capacity:node2"]["title"],
                          facts["capacity:node2"]["body"]))

    def test_saving_settings(self):
        c = Cluster(self)
        result = LHCAP.save({"over_provisioning": 150, "minimal_available": 25, "v2": True}, allow_v2_enable=True)
        self.assertIn(("PATCH", f"{LHCAP.LH}/settings/{LHCAP.OVER}", {"value": "150"}), c.sent)
        self.assertIn(("PATCH", f"{LHCAP.LH}/settings/{LHCAP.V2}", {"value": "true"}), c.sent)
        self.assertFalse([p for m, p, b in c.sent if p.endswith(LHCAP.MINIMAL)])      # unchanged
        self.assertIn("over-provisioning 150%", result["detail"])
        self.assertEqual("150", c.kube.object(f"{LHCAP.LH}/settings/{LHCAP.OVER}")["value"])
        for bad in ({"over_provisioning": 50}, {"minimal_available": 101}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                LHCAP.save(bad)

    def test_direct_enable_is_refused_before_any_settings_are_written(self):
        c = Cluster(self)
        with self.assertRaisesRegex(ValueError, "Set up Longhorn V2"):
            LHCAP.save({"v2": True, "over_provisioning": 150, "allow_v2_enable": True})
        self.assertEqual([], c.sent)

    def test_replicas_rebuilt_at_once_per_node(self):
        c = Cluster(self)
        self.assertEqual(5, LHCAP.settings()["rebuild_limit"], "Longhorn's default when unset")
        result = LHCAP.save({"rebuild_limit": 2})
        self.assertIn(("PATCH", f"{LHCAP.LH}/settings/{LHCAP.REBUILD}", {"value": "2"}), c.sent)
        self.assertIn("2 replica rebuilds at once per node", result["detail"])
        for bad in (0, 11, "x"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                LHCAP.save({"rebuild_limit": bad})

    def test_on_harvester_v2_goes_through_harvesters_setting(self):
        c = Cluster(self, harvester=True)
        LHCAP.save({"v2": True}, allow_v2_enable=True)
        method, path, body = c.sent[-1]
        self.assertEqual(("PUT", LHCAP.HARVESTER_V2, "true"), (method, path, body["value"]))
        self.assertEqual("true", c.kube.object(LHCAP.HARVESTER_V2)["value"])


def tagged(name, size, scheduled, available, disk_tags=(), node_tags=(), disk_type="filesystem"):
    n = node(name, size, scheduled, available)
    n["spec"]["tags"] = list(node_tags)
    n["spec"]["disks"]["d"].update(tags=list(disk_tags), diskType=disk_type)
    return n


class ClassRoomTests(unittest.TestCase):
    """#16-4: the room a storage class has is on the disks and hosts its tags
    allow, of its data engine, as Longhorn places its copies."""
    def setUp(self):
        # Three hosts: big untagged disks, one small ssd disk, one ssd host with a block disk.
        Cluster(self, nodes=[tagged("node1", 2000, 0, 2000), tagged("node2", 2000, 0, 2000),
                             tagged("node3", 40, 0, 40, disk_tags=["ssd"], node_tags=["fast"]),
                             tagged("node4", 500, 0, 500, disk_tags=["ssd"], node_tags=["fast"], disk_type="block")])
        self.cap = LHCAP.status()

    def test_an_untagged_class_uses_every_filesystem_disk(self):
        self.assertEqual(2000.0, LHCAP.class_room(self.cap, 1))
        self.assertEqual(2000.0, LHCAP.class_room(self.cap, 2))
        self.assertEqual(40.0, LHCAP.class_room(self.cap, 3))

    def test_a_disk_tag_counts_only_the_disks_that_carry_it(self):
        self.assertEqual(40.0, LHCAP.class_room(self.cap, 1, disk_tags=["ssd"]))
        self.assertEqual(0.0, LHCAP.class_room(self.cap, 2, disk_tags=["ssd"]), "one V1 ssd disk only")
        self.assertEqual(0.0, LHCAP.class_room(self.cap, 1, disk_tags=["ssd", "nvme"]), "every tag must match")

    def test_a_host_tag_counts_only_the_hosts_that_carry_it(self):
        self.assertEqual(40.0, LHCAP.class_room(self.cap, 1, node_tags=["fast"]))

    def test_a_v2_class_uses_block_disks_only(self):
        self.assertEqual(500.0, LHCAP.class_room(self.cap, 1, engine="v2"))
        self.assertEqual(0.0, LHCAP.class_room(self.cap, 2, engine="v2"))

    def test_with_soft_anti_affinity_copies_may_share_a_host(self):
        # Longhorn's replica-soft-anti-affinity on: two copies fit on one host's two disks.
        two = tagged("node1", 300, 0, 300)
        two["spec"]["disks"]["e"] = {"path": "/mnt/e", "tags": [], "diskType": "filesystem"}
        two["status"]["diskStatus"]["e"] = tagged("x", 200, 0, 200)["status"]["diskStatus"]["d"]
        c = Cluster(self, nodes=[two])
        self.assertEqual(0.0, LHCAP.class_room(LHCAP.status(), 2), "hard anti-affinity: one host, one copy")
        c.kube.add(setting(LHCAP.SOFT_ANTI_AFFINITY, "true"))
        cap = LHCAP.status()
        self.assertEqual(200.0, LHCAP.class_room(cap, 2))
        self.assertEqual(0.0, LHCAP.class_room(cap, 3), "each copy still needs a disk")

    def test_more_than_three_copies_need_as_many_hosts(self):
        self.assertEqual(0.0, LHCAP.class_room(self.cap, 4))
        self.assertIsNone(LHCAP.class_room({"largest": {"1": 10}}, 1), "no hosts listed: unknown")


class NodeDownTests(unittest.TestCase):
    """#440: the impact preview needs to know when the policy couldn't be
    read, which _setting hides behind its default."""
    PATH = f"{LHCAP.LH}/settings/{LHCAP.NODE_DOWN}"

    def test_the_policy_is_read(self):
        self.assertEqual("delete-statefulset-pod",
                         LHCAP.node_down(lambda p: {"value": "delete-statefulset-pod"} if p == self.PATH else {}))
        self.assertEqual("do-nothing", LHCAP.node_down(lambda p: {"value": "", "default": "do-nothing"}))

    def test_a_failed_read_is_none_not_the_default(self):
        def missing(path):
            raise urllib.error.HTTPError(path, 404, "missing", None, None)
        self.assertIsNone(LHCAP.node_down(missing))


class OrphanAutoRemovalTests(unittest.TestCase):
    """Settings > Hardware and storage shows whether Longhorn removes orphan
    records by itself. Shown only: Homestead does not change the setting."""

    def said(self, *settings, fail=None):
        c = Cluster(self)
        for obj in settings:
            c.kube.add(obj)
        if fail:
            c.kube.fail(f"{LHCAP.LH}/settings/{fail}", 500)
        shown = LHCAP.orphan_auto_removal()
        self.assertEqual([], c.sent, "shown only, never written")
        return shown

    def test_the_new_list_setting(self):
        cases = {"": "Longhorn does not remove records of leftover processes or leftover volume data by itself.",
                 "instance": "Longhorn removes records of leftover processes by itself, but not records of "
                             "leftover volume data.",
                 "replica-data;instance": "Longhorn removes records of leftover processes and leftover volume data "
                                          "by itself."}
        for value, said in cases.items():
            with self.subTest(value=value):
                shown = self.said(setting("orphan-resource-auto-deletion", value))
                self.assertEqual(said, shown["said"])
                self.assertEqual("orphan-resource-auto-deletion", shown["setting"])

    def test_the_old_on_or_off_setting(self):
        shown = self.said(setting("orphan-auto-deletion", "false"))
        self.assertEqual("Longhorn does not remove records of leftover volume data by itself.", shown["said"])
        self.assertEqual("orphan-auto-deletion", shown["setting"])
        self.assertEqual("Longhorn removes records of leftover volume data by itself.",
                         self.said(setting("orphan-auto-deletion", "true"))["said"])

    def test_missing_or_unreadable_cannot_tell(self):
        cannot = ("Homestead cannot tell whether Longhorn removes orphan records by itself. "
                  "It could not read Longhorn's orphan-resource-auto-deletion setting.")
        self.assertEqual(cannot, self.said()["said"])
        # A leftover old setting that is on does not answer for a failed read of the new one.
        self.assertEqual(cannot, self.said(setting("orphan-resource-auto-deletion", ""),
                                           setting("orphan-auto-deletion", "true"),
                                           fail="orphan-resource-auto-deletion")["said"])

    def test_a_value_homestead_does_not_know_is_said_as_such(self):
        self.assertEqual("Homestead cannot tell whether Longhorn removes orphan records by itself. Longhorn's "
                         "orphan-resource-auto-deletion setting holds a value Homestead does not know: instance;all.",
                         self.said(setting("orphan-resource-auto-deletion", "instance;all"))["said"])

    def test_status_carries_it_kept_for_a_while(self):
        # The settings card's route serves the leader's snapshot of status(),
        # which the overview, the forecast and storage classes call too.
        c = Cluster(self)
        c.kube.add(setting("orphan-resource-auto-deletion", ""))
        kept = {}

        def cached(key, seconds, fn):
            if (key, seconds) not in kept:
                kept[(key, seconds)] = fn()
            return kept[(key, seconds)]
        with mock.patch.object(LHCAP.homestead_routes, "cached", cached):
            first, second = LHCAP.status(), LHCAP.status()
        self.assertEqual([("lh-orphan-auto-removal", LHCAP.ORPHAN_KEEP)], list(kept))
        self.assertEqual("orphan-resource-auto-deletion", first["orphan_auto_removal"]["setting"])
        self.assertIs(first["orphan_auto_removal"], second["orphan_auto_removal"])
        self.assertEqual(1, len([p for p, _ in c.kube.reads if "orphan-resource" in p]))


if __name__ == "__main__":
    unittest.main()
