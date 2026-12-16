"""When a Lease another copy of Homestead holds has run out, by this copy's
own clock (#1734).

A Lease carries its holder's renewTime, stamped by the holder's clock. Taking
"now minus renewTime" as its age compares two hosts' clocks, so hosts whose
clocks differ by more than a few seconds could both hold the leader lease,
and by about 40 s two changes could run on one host at once. As Kubernetes'
own controllers do (client-go's leader election), a lease counts as run out
only once this copy has watched it stay the same for its whole length, timed
by this copy's monotonic clock. The cost: after a copy stops without giving a
lease back, the others wait that length from their first look at it.

Used by the leader lease (homestead_leader), a host's change lease
(homestead_hostrun) and a volume's restore claim (homestead_snapshot_restore).
"""
import threading
import time

_clock = time.monotonic     # a seam for the tests
_lock = threading.Lock()
# lease key -> (what was seen of it, this copy's clock when that was first seen)
_seen = {}
# Leases are few (one per host, per volume restored, and the leader's); past
# this many the oldest views are dropped, as a look that comes back after
# that only waits its lease's length once more.
KEPT = 512


def _mark(spec):
    """What changes whenever the holder renews, or another takes it."""
    return (spec.get("holderIdentity") or "", str(spec.get("renewTime") or ""),
            str(spec.get("acquireTime") or ""), str(spec.get("leaseTransitions") or ""))


def expired(key, spec, duration):
    """Whether the lease under key (its spec as read now) has run out: no
    holder, or unchanged on this copy's clock for longer than duration
    seconds. Each call is a look: a lease never seen before, or changed since
    the last look, starts its time again from now."""
    spec = spec or {}
    if not spec.get("holderIdentity"):
        return True
    mark, now = _mark(spec), _clock()
    with _lock:
        seen = _seen.get(key)
        if seen is None or seen[0] != mark:
            if key not in _seen and len(_seen) >= KEPT:
                for old in sorted(_seen, key=lambda name: _seen[name][1])[:KEPT // 8]:
                    del _seen[old]
            _seen[key] = (mark, now)
            return False
        return now - seen[1] > duration


def forget():
    """Drop every view (a test's fresh copy of Homestead)."""
    with _lock:
        _seen.clear()
