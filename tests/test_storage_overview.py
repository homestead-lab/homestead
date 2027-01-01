"""Storage overview quantities are per complete replica, never logical capacity."""
import unittest
from unittest import mock

import homestead_storage as storage


def engine(rows):
    return {"spec": {"volumeName": "pvc"}, "status": {"currentState": "running", "snapshots": rows}}


class Overview(unittest.TestCase):
    def test_layers_and_subsets(self):
        e = engine({"volume-head": {"size": "12"}, "system": {"size": "30", "removed": True, "usercreated": False},
                    "daily": {"size": "55", "labels": {"RecurringJob": "daily"}},
                    "restart-" + "f" * 24: {"size": "8"}})
        self.assertEqual(storage._snapshot_space([e])["pvc"],
                         dict(head=12, snapshots=93, system=30, merging=30, scheduled=55, restart=8))
        self.assertIn("volume-head", e["status"]["snapshots"])
        self.assertIsNone(storage._snapshot_space([e, e])["pvc"])
        e["status"]["snapshotsError"] = "read failed"
        self.assertIsNone(storage._snapshot_space([e])["pvc"])

    def test_incomplete_data_does_not_mean_zero(self):
        for rows in [{}, {"volume-head": None}, {"volume-head": {"size": "0"}, "bad": None},
                     {"volume-head": {"size": "-1"}}, {"volume-head": {"size": "invalid"}}]:
            self.assertIsNone(storage._snapshot_space([engine(rows)])["pvc"])
        self.assertEqual(storage._snapshot_space([engine({"volume-head": {"size": "0"}})])["pvc"]["snapshots"], 0)

    def test_floor_and_identity(self):
        disk = {"diskUUID": "uuid", "storageMaximum": 1000, "storageAvailable": 198,
                "conditions": [{"type": "Schedulable", "status": "False", "reason": "DiskPressure"}]}
        node = {"metadata": {"name": "one"}, "spec": {"disks": {"data": {"path": "/mnt/data/"}}},
                "status": {"diskStatus": {"data": disk}}}
        for value, expected in [("20", 20), ("0", 0), ("unknown", None), (101, None)]:
            def get(path):
                if path.endswith("/settings/storage-minimal-available-percentage"):
                    return {"value": value}
                return {"items": [node]}
            with mock.patch.object(storage, "kget", get):
                st = storage.get_storage([])
            self.assertEqual(st["minimum_free_pct"], expected)
            d = st["disks"][0]
            self.assertEqual((d["path"], d["disk_id"], d["free_bytes"], d["capacity_bytes"], d["pressure"]),
                             ("/mnt/data", "uuid", 198, 1000, True))
