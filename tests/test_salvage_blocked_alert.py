"""A volume whose only copy is on a disk Longhorn's auto-salvage refuses is
named before a restart finds it (November 2026: Homestead's own data, on a disk
under DiskPressure, did not come back after an undrained reboot)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_lhcapacity as LHCAP

GiB = 1024 ** 3


def lhnode(name, disks, allow=True):
    """disks: {disk name: (uuid, schedulable, reason, available GiB, maximum GiB)}"""
    return {"metadata": {"name": name},
            "spec": {"allowScheduling": allow, "disks": {d: {"path": f"/mnt/{d}", "allowScheduling": True} for d in disks}},
            "status": {"diskStatus": {d: {"diskUUID": uuid, "storageAvailable": free * GiB, "storageMaximum": size * GiB,
                                          "conditions": [{"type": "Schedulable", "status": "True" if ok else "False", "reason": reason}]}
                                      for d, (uuid, ok, reason, free, size) in disks.items()}}}


def replica(volume, node, disk, healthy=True, failed=False):
    return {"spec": {"volumeName": volume, "nodeID": node, "diskID": disk, "diskPath": f"/mnt/{disk}-path",
                     "healthyAt": "2026-11-10T00:00:00Z" if healthy else "", "failedAt": "2026-11-10T01:00:00Z" if failed else ""},
            "status": {"currentState": "stopped"}}


def volume(name, ns, claim):
    return {"metadata": {"name": name}, "status": {"kubernetesStatus": {"namespace": ns, "pvcName": claim}}}


class SalvageBlockedTests(unittest.TestCase):
    def setUp(self):
        self.nodes = [lhnode("node1", {"sata": ("u-sata", False, "DiskPressure", 20, 100), "nvme": ("u-nvme", True, "", 300, 400)}),
                      lhnode("node2", {"d": ("u-d", True, "", 50, 100)}, allow=False)]
        self.volumes = [volume("pvc-data", "lab", "homestead-data"), volume("pvc-app", "apps", "jellyfin-config"),
                        volume("pvc-two", "apps", "two-copies"), volume("pvc-fine", "apps", "on-nvme"),
                        volume("pvc-host", "apps", "host-off")]
        self.replicas = [replica("pvc-data", "node1", "u-sata"),
                         replica("pvc-data", "node1", "u-nvme", failed=True),   # a failed copy cannot be salvaged from
                         replica("pvc-app", "node1", "u-sata"),
                         replica("pvc-two", "node1", "u-sata"), replica("pvc-two", "node1", "u-nvme"),
                         replica("pvc-fine", "node1", "u-nvme"),
                         replica("pvc-host", "node2", "u-d")]

    def rows(self):
        return LHCAP.salvage_blocked(self.volumes, self.replicas, self.nodes, ["lab/homestead-data"])

    def test_only_a_lone_copy_on_a_refusing_disk_or_host_is_named_and_homesteads_own_first(self):
        rows = self.rows()
        self.assertEqual(["lab/homestead-data", "apps/host-off", "apps/jellyfin-config"], [row["claim"] for row in rows])
        self.assertEqual([True, False, False], [row["own"] for row in rows])
        self.assertEqual(("node1", "/mnt/u-sata-path", "DiskPressure", 20 * GiB, 100 * GiB),
                         tuple(rows[0][key] for key in ("node", "path", "reason", "available", "maximum")))
        self.assertEqual("host", rows[1]["reason"])

    def test_alerts_lead_with_the_outcome_then_the_disk_space_and_the_fixes(self):
        facts = LHCAP.salvage_alert_facts({"rows": self.rows(), "minimal": 25})
        own, host, app = facts
        self.assertEqual(("salvage-blocked:pvc-data", "critical"), (own["key"], own["severity"]))
        self.assertEqual("After an unclean restart, Homestead's own data will not come back on its own", own["title"])
        self.assertIn("/mnt/u-sata-path on node1, which has 20.0 GiB free of 100.0 GiB (20%)", own["body"])
        self.assertIn("Longhorn keeps 25% of a disk free", own["body"])
        self.assertIn("so Homestead does not start", own["body"])
        for word in ("Free space on that disk", "Move copies", "Minimal free space in Settings, Hardware and storage"):
            self.assertIn(word, own["body"])
        self.assertEqual(("degraded", "After an unclean restart, apps/jellyfin-config will not come back on its own"),
                         (app["severity"], app["title"]))
        self.assertNotIn("Homestead does not start", app["body"])
        self.assertIn("does not place copies on node2", host["body"])
        for fact in facts:
            self.assertEqual("/volumes", fact["href"])
            self.assertTrue(fact["body"].endswith("."))

    def test_faulted_original_copy_reports_pressure_until_the_disk_can_schedule(self):
        item = volume("pvc-app", "apps", "app")
        item["status"].update(state="detached", robustness="faulted")
        self.nodes[0]["status"]["conditions"] = [{"type": "Ready", "status": "True"}]
        self.nodes[0]["status"]["diskStatus"]["sata"]["conditions"].append({"type": "Ready", "status": "True"})
        rep = replica("pvc-app", "node1", "u-sata", failed=True)
        def check(replicas):
            return LHCAP.pressure_recovery([item], replicas, self.nodes, 25)
        blocked = check([rep])["pvc-app"]
        self.assertIn("20.0 GiB free of 100.0 GiB", blocked["detail"])
        self.assertIn("/mnt/sata", blocked["detail"])
        self.assertIn("25%", blocked["detail"])
        self.assertIn("5.1 GiB more", blocked["detail"])
        row = {"volume": "pvc-app", "claim": "apps/app", "own": False, "pressure_recovery": blocked}
        fact, = LHCAP.salvage_alert_facts({"rows": [row]})
        self.assertEqual(("critical", "/volumes?find=app"), (fact["severity"], fact["href"]))
        # A failed rebuild on a roomy disk cannot rescue the earlier complete copy.
        incomplete = replica("pvc-app", "node1", "u-nvme", healthy=False, failed=True)
        incomplete["spec"]["lastHealthyAt"] = "2026-11-01T00:00:00Z"
        self.assertEqual(blocked, check([incomplete, rep])["pvc-app"])
        self.assertEqual({}, check([incomplete]))
        del incomplete["spec"]["healthyAt"]
        self.assertEqual({}, check([rep, incomplete]))
        self.assertEqual({}, check([rep, replica("pvc-app", "node1", "u-nvme", failed=True)]))
        self.assertEqual({}, check([rep, replica("pvc-app", "node1", "unread", failed=True)]))
        self.assertEqual({}, check([replica("pvc-app", "node1", "u-sata", healthy=False, failed=True)]))
        self.nodes[0]["status"]["diskStatus"]["sata"]["conditions"][0].update(status="True", reason="")
        self.assertEqual({}, check([rep]))

    def test_two_whole_copies_can_both_be_blocked_after_a_power_cut(self):
        self.nodes.append(lhnode("node3", {"hdd": ("u-hdd", False, "DiskPressure", 12, 100)}))
        self.replicas = [replica("pvc-two", "node1", "u-sata"), replica("pvc-two", "node3", "u-hdd")]
        rows = self.rows()
        fact, = LHCAP.salvage_alert_facts({"rows": rows, "minimal": 25})
        self.assertEqual("/volumes?find=two-copies", fact["href"])
        self.assertIn("Low disk space", fact["title"])
        self.assertIn("both copies", fact["body"])
        for word in ("25%", "node1 /mnt/sata", "node3 /mnt/hdd", "12.0 GiB free"):
            self.assertIn(word, fact["body"])
        for host in ("node1", "node3"):
            warning = LHCAP.unclean_restart_warning(rows, host)
            self.assertIn("all copies go offline together", warning)
            self.assertNotIn("only copy", warning)
        self.assertFalse(LHCAP.unclean_restart_warning(rows, "node2"))
        self.volumes[2]["status"]["robustness"] = "faulted"
        self.assertEqual([], self.rows(), "do not duplicate the recovery alert")
        del self.volumes[2]["status"]["robustness"]
        for node, disk in (("node1", "u-nvme"), ("node2", "u-d"), ("node3", "unknown"), ("node3", "")):
            self.replicas[-1] = replica("pvc-two", node, disk)
            self.assertEqual([], self.rows(), "a healthy, disabled or unread disk is not proof of pressure")

    def test_room_again_clears_it(self):
        self.nodes[0]["status"]["diskStatus"]["sata"]["conditions"][0].update(status="True", reason="")
        self.nodes[1]["spec"]["allowScheduling"] = True
        self.assertEqual([], self.rows())
        self.assertEqual([], LHCAP.salvage_alert_facts({"rows": [], "minimal": 25}))

    def test_a_restart_review_names_the_volumes_on_that_host_only(self):
        rows = self.rows()
        text = LHCAP.unclean_restart_warning(rows, "node1")
        self.assertTrue(text.startswith("If node1 stops without a drain, for example in a power cut, 2 volumes would not "
                                        "come back on their own: Homestead's own data, apps/jellyfin-config. "))
        self.assertIn("Move copies on Volumes", text)
        self.assertIn("1 volume would not come back on its own: apps/host-off. Its only copy is",
                      LHCAP.unclean_restart_warning(rows, "node2"))
        self.assertEqual("", LHCAP.unclean_restart_warning(rows, "node3"))


if __name__ == "__main__":
    unittest.main()
