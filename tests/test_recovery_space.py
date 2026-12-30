"""Recovery may change placement temporarily. Never select a replica or edit data."""
import copy
import unittest

import homestead_lhcapacity as CAP
import homestead_recovery_space as SPACE


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.setting = {"metadata": {"resourceVersion": "1", "annotations": {}}, "value": "20"}
        self.auto = {"value": "true"}
        ready = {"type": "Ready", "status": "True"}
        self.disk = {"diskUUID": "drive", "storageAvailable": 12, "storageMaximum": 100,
                     "conditions": [ready, {"type": "Schedulable", "status": "False", "reason": "DiskPressure"}]}
        self.nodes = [{"metadata": {"name": name, "uid": name, "resourceVersion": "1"},
                       "spec": {"allowScheduling": True},
                       "status": {"conditions": [ready], "diskStatus": {"x": self.disk}}} for name in ("one", "two")]
        self.fault = {"metadata": {"name": "plex", "uid": "vid"},
                      "status": {"state": "detached", "robustness": "faulted"}}
        self.volumes = [self.fault]
        self.replicas = [{"metadata": {"uid": "rid"}, "spec": {"volumeName": "plex", "nodeID": "one", "diskID": "drive",
                          "failedAt": "now", "healthyAt": "before"}}]
        self.pages = {SPACE.SETTING: self.setting, SPACE.BASE + "/settings/auto-salvage": self.auto,
                      SPACE.BASE + "/volumes": {"items": self.volumes},
                      SPACE.BASE + "/nodes": {"items": self.nodes}, SPACE.BASE + "/replicas": {"items": self.replicas}}
        for node in self.nodes:
            self.pages[SPACE.BASE + "/nodes/" + node["metadata"]["name"]] = node

    def read(self, path):
        return copy.deepcopy(self.pages[path.split("?")[0]])

    def send(self, method, path, body, ctype):
        self.assertEqual(method, "PATCH")
        self.assertEqual(ctype, "application/merge-patch+json")
        target = self.pages[path]
        meta = target["metadata"]
        self.assertEqual(meta["resourceVersion"], body["metadata"]["resourceVersion"])
        meta["resourceVersion"] = str(int(meta["resourceVersion"]) + 1)
        for key, value in body["metadata"]["annotations"].items():
            if value is None:
                meta.setdefault("annotations", {}).pop(key, None)
            else:
                meta.setdefault("annotations", {})[key] = value
        if path == SPACE.SETTING:
            if "value" in body:
                if body["value"] == "5":
                    self.assertTrue(all(not n["spec"]["allowScheduling"] for n in self.nodes))
                target["value"] = body["value"]
        else:
            self.assertIn(target, self.nodes)
            self.assertEqual(self.setting["value"], "20")
            target["spec"].update(body.get("spec", {}))
        self.events.append(path)

    def tick(self, *times):
        for t in times:
            SPACE.tick(self.read, self.send, CAP.pressure_recovery, t)

    def enable(self):
        SPACE.configure(self.read, self.send, {"recovery_minimum": 5})

    def test_off_by_default_and_invalid_settings(self):
        self.tick(0)
        self.assertEqual(self.events, [])
        for limit in [-1, 1, 4, 20, 99, True, None, "5"]:
            with self.assertRaises(ValueError):
                SPACE.configure(self.read, self.send, {"recovery_minimum": limit})
        self.auto["value"] = "false"
        with self.assertRaises(ValueError):
            self.enable()
        self.assertEqual(self.events, [])

    def test_wait_for_normal_limit_before_allowing_placements(self):
        self.enable()
        self.tick(0, 20)
        self.assertEqual(self.setting["value"], "20")
        self.assertTrue(all(not n["spec"]["allowScheduling"] for n in self.nodes))
        self.tick(40)
        self.assertEqual(self.setting["value"], "5")
        self.assertEqual(SPACE.policy(self.setting)[0], 20)
        with self.assertRaises(ValueError):
            SPACE.configure(self.read, self.send, {"minimal_available": 10})
        self.volumes.clear()
        self.tick(60)
        self.assertEqual(self.setting["value"], "20")
        self.assertTrue(all(not n["spec"]["allowScheduling"] for n in self.nodes))
        self.tick(80)
        self.assertTrue(all(n["spec"]["allowScheduling"] for n in self.nodes))
        self.assertNotIn(SPACE.WINDOW, SPACE.annotations(self.setting))

    def test_crash_timeout_and_no_retry_loop(self):
        self.enable()
        self.tick(0, 20, 40, 80)
        self.assertEqual(self.setting["value"], "5")
        self.tick(600, 620, 640)
        self.assertEqual(self.setting["value"], "20")
        self.assertTrue(all(n["spec"]["allowScheduling"] for n in self.nodes))
        self.assertNotIn(SPACE.WINDOW, SPACE.annotations(self.setting))

    def test_partial_pause_releases_only_our_own_pause(self):
        self.enable()
        self.tick(0)

        def fail_second(method, path, body, **kwargs):
            if path.endswith("/two"):
                raise TimeoutError()
            return self.send(method, path, body, **kwargs)

        with self.assertRaises(TimeoutError):
            SPACE.tick(self.read, fail_second, CAP.pressure_recovery, 20)
        self.assertEqual(self.setting["value"], "20")
        self.assertFalse(self.nodes[0]["spec"]["allowScheduling"])
        self.nodes[1]["spec"]["allowScheduling"] = False
        self.tick(40)
        self.assertTrue(self.nodes[0]["spec"]["allowScheduling"])
        self.assertFalse(self.nodes[1]["spec"]["allowScheduling"])
        self.assertNotIn(SPACE.WINDOW, SPACE.annotations(self.setting))

    def test_no_snapshot_while_open_even_on_a_roomy_disk(self):
        self.enable()
        self.tick(0, 20, 40)
        self.replicas[0]["spec"]["failedAt"] = ""
        self.disk["storageAvailable"] = 60
        with self.assertRaisesRegex(ValueError, "while storage recovers"):
            SPACE.guard_snapshot(self.read, "plex")
        self.volumes.clear()
        self.tick(60, 80)
        SPACE.guard_snapshot(self.read, "plex")

    def test_ambiguous_or_unsafe_fails_closed(self):
        self.enable()
        for free in [0, 5, 21, None]:
            self.disk["storageAvailable"] = free
            self.tick(0)
        self.disk["storageAvailable"] = 12
        self.nodes[1]["spec"]["allowScheduling"] = False
        self.tick(10)
        self.nodes[1]["spec"]["allowScheduling"] = True
        self.volumes.append(self.fault)
        self.tick(20)
        self.volumes.pop()
        self.replicas[0]["spec"]["healthyAt"] = ""
        self.tick(30)
        self.assertEqual(self.events, [SPACE.SETTING])

    def test_pressure_changes_while_waiting(self):
        self.enable()
        self.tick(0, 20)
        self.disk["storageAvailable"] = 4
        self.tick(40, 60)
        self.assertEqual(self.setting["value"], "20")
        self.assertTrue(all(n["spec"]["allowScheduling"] for n in self.nodes))

    def test_manual_edit_survives(self):
        self.enable()
        self.tick(0, 20, 40)
        self.setting["value"] = "25"
        self.tick(60)
        self.assertEqual(self.setting["value"], "25")

    def test_snapshot_checks_copy_disks_and_the_strict_boundary(self):
        self.replicas[0]["spec"]["failedAt"] = ""
        for free in [0, 10, 20, None]:
            self.disk["storageAvailable"] = free
            with self.assertRaises(ValueError):
                SPACE.guard_snapshot(self.read, "plex")
        self.disk["storageAvailable"] = 21
        SPACE.guard_snapshot(self.read, "plex")
        self.replicas[0]["spec"]["diskID"] = "missing"
        with self.assertRaises(ValueError):
            SPACE.guard_snapshot(self.read, "plex")
