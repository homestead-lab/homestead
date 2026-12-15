"""A lease another copy holds runs out by this copy's own clock (#1734):
only once it has been seen unchanged for its whole length, whatever the
holder's clock stamped on it."""
import datetime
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


class RenewingTests(unittest.TestCase):
    """Another component's Lease (a host's kubelet, kube-vip) counts while it
    changes, timed on this copy's clock, whatever its holder's clock says (#1747)."""

    WALL = 1_800_000_000.0

    def setUp(self):
        LEASE_CLOCK.forget()
        self.addCleanup(LEASE_CLOCK.forget)
        self.now = [1000.0]
        patcher = mock.patch.object(LEASE_CLOCK, "_clock", lambda: self.now[0])
        patcher.start()
        self.addCleanup(patcher.stop)

    def stamped(self, offset):
        """A spec its holder stamped offset seconds from this host's time."""
        moment = datetime.datetime.fromtimestamp(self.WALL + offset, datetime.timezone.utc)
        return spec(moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), holder="host-a")

    def renewing(self, lease, within=40):
        return LEASE_CLOCK.renewing("node-a", lease, within, now=self.WALL)

    def test_at_first_look_a_holder_minutes_off_still_counts(self):
        for offset in (-299, 3600):
            with self.subTest(offset=offset):
                LEASE_CLOCK.forget()
                self.assertTrue(self.renewing(self.stamped(offset)))

    def test_at_first_look_a_lease_left_from_before_a_shutdown_is_stale(self):
        self.assertFalse(self.renewing(self.stamped(-341)))
        LEASE_CLOCK.forget()
        self.assertFalse(self.renewing(spec("not a time")))

    def test_a_lease_stale_at_first_look_stays_stale_until_it_changes(self):
        old = self.stamped(-341)
        self.assertFalse(self.renewing(old))
        self.now[0] += 1
        self.assertFalse(self.renewing(old))
        self.assertTrue(self.renewing(self.stamped(-340)))

    def test_a_first_look_within_the_skew_ages_from_then(self):
        lease = self.stamped(-320)      # 20 s past the skew allowed
        self.assertTrue(self.renewing(lease))
        self.now[0] += 20
        self.assertTrue(self.renewing(lease))
        self.now[0] += 1
        self.assertFalse(self.renewing(lease))

    def test_after_the_first_look_only_a_change_counts(self):
        ahead = self.stamped(120)       # its holder's clock is two minutes ahead
        self.assertTrue(self.renewing(ahead))
        self.now[0] += 40
        self.assertTrue(self.renewing(ahead))
        self.now[0] += 1
        self.assertFalse(self.renewing(ahead), "unchanged for longer than within, though stamped in the future")
        self.assertTrue(self.renewing(self.stamped(-3600)), "a renewal counts, though stamped an hour behind")

    def test_a_change_seen_after_a_long_gap_is_timed_by_its_stamp(self):
        """Renewed once after a look ten minutes ago, then stopped: the change
        is not a renewal just now."""
        self.assertTrue(self.renewing(self.stamped(0)))
        self.now[0] += 600
        self.assertFalse(self.renewing(self.stamped(-840)), "its holder stopped 540 s ago")
        self.now[0] += 1
        self.assertFalse(self.renewing(self.stamped(-840)))
        self.assertTrue(self.renewing(self.stamped(-10)), "a change seen a second after the last look counts")

    def test_no_holder_or_no_stamp_is_not_renewing(self):
        self.assertFalse(self.renewing(spec(holder="")))
        self.assertFalse(self.renewing({"holderIdentity": "host-a"}))


if __name__ == "__main__":
    unittest.main()
