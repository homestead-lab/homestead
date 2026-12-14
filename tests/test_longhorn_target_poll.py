"""On Harvester the backup target's poll interval is saved in seconds
(#TBD-backup-delete-checks). The form is filled from Longhorn's pollInterval,
a Go duration such as 1h0m0s, which used to be read as 300 seconds."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_longhorn as LH  # noqa: F401  (imports the parts in order)
import homestead_longhorn_target as TARGET

NFS = "nfs://192.0.2.10:/backups"


def seconds(poll):
    return TARGET.harvester_target_value(NFS, {}, poll)["refreshIntervalInSeconds"]


class PollIntervalTests(unittest.TestCase):
    def test_go_durations_keep_their_value(self):
        for poll, want in (("1h0m0s", 3600), ("5m0s", 300), ("30m0s", 1800), ("1h30m", 5400), ("90s", 90),
                           ("2m30s", 150), ("300", 300), ("5m", 300), ("1h", 3600), (" 10 m ", 600)):
            with self.subTest(poll=poll):
                self.assertEqual(want, seconds(poll))

    def test_an_interval_that_cannot_be_read_is_refused_not_saved_as_five_minutes(self):
        for poll in ("soon", "1d", "5x", "1h0m0s0", "-5m", "0s"):
            with self.subTest(poll=poll):
                with self.assertRaisesRegex(ValueError, "poll interval"):
                    seconds(poll)

    def test_no_interval_given_is_five_minutes(self):
        self.assertEqual(300, seconds(""))


if __name__ == "__main__":
    unittest.main()
