"""The Dashboard storage card (#TBD-backup-delete-checks): Longhorn detaches a
volume once every copy has failed, so a faulted volume is usually detached. It
counted faulted volumes only while attached and showed "all healthy"."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_storage as STORAGE


def volume(name, state, robustness, reason=""):
    return {"name": name, "pvc_name": name, "state": state, "robustness": robustness,
            "health_reason": reason, "size_gb": 1, "actual_gb": 0.5}


class StorageCardTests(unittest.TestCase):
    def card(self, vols):
        with mock.patch.object(STORAGE, "kget", lambda path, **_: {"items": []}):
            return STORAGE.get_storage(vols)

    def test_a_detached_faulted_volume_counts_as_faulted_not_resting(self):
        st = self.card([volume("ok", "attached", "healthy"), volume("lost", "detached", "faulted", "No whole copy"),
                        volume("stopped", "detached", "unknown")])
        self.assertEqual(1, st["faulted"])
        self.assertEqual(1, st["detached"])
        self.assertEqual(["lost"], [r["name"] for r in st["reasons"]])

    def test_a_detached_degraded_or_unknown_volume_is_still_resting(self):
        st = self.card([volume("a", "detached", "degraded", "one copy"), volume("b", "detached", "unknown")])
        self.assertEqual((0, 0, 2), (st["degraded"], st["faulted"], st["detached"]))
        self.assertEqual([], st["reasons"])


if __name__ == "__main__":
    unittest.main()
