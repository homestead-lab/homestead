"""A copy Longhorn is rebuilding runs, but it is not whole yet: the engine has
it write-only (WO) until the rebuild is done. The Volumes page showed both
dots green at "Rebuilding 81%"; the copy being rebuilt is now amber."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_storage as STORAGE


def replica(name, volume, host):
    return {"metadata": {"name": name}, "status": {"currentState": "running"},
            "spec": {"volumeName": volume, "nodeID": host, "diskPath": "/mnt/sda",
                     "healthyAt": "2026-12-04T05:00:00Z"}}


def engine(volume, modes, state="running"):
    return {"metadata": {"name": f"{volume}-e-0"}, "spec": {"volumeName": volume},
            "status": {"currentState": state, "replicaModeMap": modes}}


def copies(replicas, engines=None, state="attached"):
    def kget(path):
        if path.endswith("/replicas"):
            return {"items": replicas}
        return {"items": []}
    with mock.patch.object(STORAGE, "kget", side_effect=kget):
        volumes = [{"metadata": {"name": r["spec"]["volumeName"]}, "status": {"state": state}} for r in replicas]
        return STORAGE.volume_copies(volumes=volumes, engines=engines or [])


class RebuildingCopyTests(unittest.TestCase):
    def test_a_running_copy_missing_from_the_live_engine_is_not_a_surviving_copy(self):
        replicas = [replica("old", "v", "a"), replica("good", "v", "b")]
        for mode in ({}, {"old": "ERR"}):
            rows = copies(replicas, [engine("v", {"good": "RW", **mode}), engine("other", {"old": "RW"})])["v"]
            self.assertEqual([False, True], [row["whole"] for row in rows])
            self.assertEqual([False, True], [row["healthy"] for row in rows])
            self.assertEqual("not in use by Longhorn", rows[0]["state"])
            self.assertFalse(rows[0]["rebuilding"])

    def test_an_engine_being_deleted_cannot_supply_a_missing_read_write_copy(self):
        old = engine("v", {"old": "RW"})
        old["metadata"]["deletionTimestamp"] = "2026-12-12T02:00:00Z"
        rows = copies([replica("old", "v", "a")], [old, engine("v", {"old": "WO"})])["v"]
        self.assertFalse(rows[0]["whole"])
        self.assertTrue(rows[0]["rebuilding"])

    def test_a_read_write_copy_on_either_live_engine_counts_once(self):
        for modes in (("RW", "WO"), ("WO", "RW")):
            rows = copies([replica("one", "v", "a")], [engine("v", {"one": m}) for m in modes])["v"]
            self.assertTrue(rows[0]["healthy"])
            self.assertFalse(rows[0]["rebuilding"])

    def test_a_copy_the_engine_has_write_only_is_rebuilding_not_healthy(self):
        got = copies([replica("nas-r-1", "nas", "node-a"), replica("nas-r-2", "nas", "node-b")],
                     [engine("nas", {"nas-r-1": "RW", "nas-r-2": "WO"})])
        rows = {c["node"]: c for c in got["nas"]}
        self.assertEqual((True, True, False, "running"),
                         (rows["node-a"]["healthy"], rows["node-a"]["whole"], rows["node-a"]["rebuilding"], rows["node-a"]["state"]))
        self.assertEqual((False, False, True, "rebuilding"),
                         (rows["node-b"]["healthy"], rows["node-b"]["whole"], rows["node-b"]["rebuilding"], rows["node-b"]["state"]))

    def test_copies_the_engine_has_read_write_stay_healthy(self):
        got = copies([replica("v-r-1", "v", "node-a"), replica("v-r-2", "v", "node-b")],
                     [engine("v", {"v-r-1": "RW", "v-r-2": "RW"})])
        self.assertEqual([True, True], [c["healthy"] for c in got["v"]])
        self.assertEqual([False, False], [c["rebuilding"] for c in got["v"]])

    def test_a_stopped_engines_map_is_not_read(self):
        got = copies([replica("v-r-1", "v", "node-a")], [engine("v", {"v-r-1": "WO"}, state="stopped")])
        self.assertFalse(got["v"][0]["healthy"])
        self.assertEqual("unknown", got["v"][0]["state"])
        self.assertFalse(got["v"][0]["rebuilding"])

    def test_missing_engine_evidence_never_proves_a_running_copy_is_healthy(self):
        row = replica("v-r-1", "v", "node-a")
        for stamp in ("", "2026-12-04T05:00:00Z"):
            row["spec"]["healthyAt"] = stamp
            result = copies([row])["v"][0]
            self.assertFalse(result["healthy"] or result["whole"] or result["rebuilding"])
            self.assertEqual("unknown", result["state"])

    def test_only_explicit_detachment_allows_a_stopped_copy(self):
        row = replica("v-r-1", "v", "node-a")
        row["status"]["currentState"] = "stopped"
        for state in ("attached", "attaching", "", "detached"):
            self.assertEqual(state == "detached", copies([row], state=state)["v"][0]["healthy"])


if __name__ == "__main__":
    unittest.main()
