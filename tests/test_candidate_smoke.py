"""The post-restart probe must be unable to recreate data it is verifying."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).parent / "integration"))
import validation_checks as checks


class CandidateSmokeTests(unittest.TestCase):
    def test_reader_mounts_original_claims_read_only_and_compares_each_marker(self):
        guest = Mock()
        checks.read_markers(guest, "one", checks.CLAIMS, ["first", "second"])
        apply = guest.kubectl.call_args_list[0].args[0]
        spec = json.loads(apply.splitlines()[1])["spec"]
        self.assertEqual([v["persistentVolumeClaim"]["claimName"] for v in spec["volumes"]], checks.CLAIMS)
        self.assertTrue(all(v["persistentVolumeClaim"]["readOnly"] for v in spec["volumes"]))
        shell = spec["containers"][0]["command"][-1]
        self.assertIn('test "$(cat /mnt/0/mark)" = first', shell)
        self.assertIn('test "$(cat /mnt/1/mark)" = second', shell)

    def test_reboot_requires_longhorn_to_report_disk_pressure(self):
        guest = Mock()
        guest.wait.side_effect = lambda what, check, timeout: self.assertTrue(check())
        guest.kubectl.side_effect = ["", json.dumps({"items": [{"status": {"diskStatus": {
            "one": {"conditions": [{"type": "Schedulable", "status": "False", "reason": "DiskPressure"}]}}}}]})]
        checks.pressure(guest)
