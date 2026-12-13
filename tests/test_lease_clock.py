"""A lease another copy holds runs out by this copy's own clock (#1734):
only once it has been seen unchanged for its whole length, whatever the
holder's clock stamped on it."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_lease_clock as LEASE_CLOCK


def spec(renewed="2026-12-13T12:00:00.000000Z", holder="homestead-a"):
    return {"holderIdentity": holder, "renewTime": renewed, "acquireTime": "2026-12-13T11:00:00.000000Z",
            "leaseDurationSeconds": 15}


class LeaseClockTests(unittest.TestCase):
    def setUp(self):
        LEASE_CLOCK.forget()
        self.addCleanup(LEASE_CLOCK.forget)
        self.now = [1000.0]
        patcher = mock.patch.object(LEASE_CLOCK, "_clock", lambda: self.now[0])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_lease_stamped_long_ago_is_live_at_first_sight(self):
        self.assertFalse(LEASE_CLOCK.expired("leader", spec("2020-01-01T00:00:00.000000Z"), 15))

    def test_a_lease_unchanged_for_its_whole_length_has_run_out(self):
        LEASE_CLOCK.expired("leader", spec(), 15)
        self.now[0] += 15
        self.assertFalse(LEASE_CLOCK.expired("leader", spec(), 15))
        self.now[0] += 1
        self.assertTrue(LEASE_CLOCK.expired("leader", spec(), 15))

    def test_a_renewal_starts_its_time_again_whatever_its_stamp(self):
        """A holder whose clock runs behind still keeps its lease by renewing."""
        LEASE_CLOCK.expired("leader", spec("2026-12-13T11:59:00.000000Z"), 15)
        self.now[0] += 10
        LEASE_CLOCK.expired("leader", spec("2026-12-13T11:59:02.000000Z"), 15)
        self.now[0] += 10
        self.assertFalse(LEASE_CLOCK.expired("leader", spec("2026-12-13T11:59:02.000000Z"), 15))

    def test_a_lease_with_no_holder_has_run_out(self):
        self.assertTrue(LEASE_CLOCK.expired("leader", spec(holder=""), 15))

    def test_leases_are_timed_apart(self):
        LEASE_CLOCK.expired("host-a", spec(), 60)
        self.now[0] += 61
        LEASE_CLOCK.expired("host-b", spec(), 60)
        self.assertTrue(LEASE_CLOCK.expired("host-a", spec(), 60))
        self.assertFalse(LEASE_CLOCK.expired("host-b", spec(), 60))

    def test_the_views_kept_are_bounded(self):
        with mock.patch.object(LEASE_CLOCK, "KEPT", 16):
            for number in range(100):
                self.now[0] += 1
                LEASE_CLOCK.expired(f"host-{number}", spec(), 60)
            self.assertLessEqual(len(LEASE_CLOCK._seen), 16)


if __name__ == "__main__":
    unittest.main()
