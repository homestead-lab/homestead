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

renewing() asks the same of a Lease another component renews: a host's node
Lease (its kubelet) and kube-vip's (#1747).
"""
import datetime
import threading
import time

_clock = time.monotonic     # a seam for the tests
_wall = time.time
_lock = threading.Lock()
# lease key -> (what was seen of it, this copy's clock when that was first
# seen, this copy's clock at the last look). expired() keeps Homestead's own
# leases here; renewing() keeps other components' (every Lease in the cluster,
# from the VIP loop) in a map of their own, so they never push one out.
_seen = {}
_renewed = {}
# Leases are few (Homestead's: one per host, per volume restored, and the
# leader's; a homelab cluster's: a few dozen); past this many in a map the
# views looked at least lately are dropped, as a look that comes back after
# that is a first look once more.
KEPT = 512
# A first look cannot time a lease, so renewing() trusts its stamp then, give
# or take this many seconds for a holder whose clock is off: a host a few
# minutes off is not called down as Homestead starts, while a lease left from
# before a shutdown still reads as stale.
FIRST_LOOK_SKEW = 300


def _mark(spec):
    """What changes whenever the holder renews, or another takes it."""
    return (spec.get("holderIdentity") or "", str(spec.get("renewTime") or ""),
            str(spec.get("acquireTime") or ""), str(spec.get("leaseTransitions") or ""))


def _look(views, key, spec, first_age=0.0, gap=None):
    """Record a look at the lease under key in views; the seconds it has been
    seen unchanged on this copy's clock. One never seen before counts as
    first_age seconds old. One changed since the last look starts its time
    again from now, unless that look was more than gap seconds ago: then it
    may have changed long before now, so it counts as first_age old again."""
    mark, now = _mark(spec), _clock()
    with _lock:
        seen = views.get(key)
        if seen is None or seen[0] != mark:
            if seen is None and len(views) >= KEPT:
                for old in sorted(views, key=lambda name: views[name][2])[:KEPT // 8]:
                    del views[old]
            fresh = seen is not None and (gap is None or now - seen[2] <= gap)
            since = now if fresh else now - first_age
        else:
            since = seen[1]
        views[key] = (mark, since, now)
        return now - since


def expired(key, spec, duration):
    """Whether the lease under key (its spec as read now) has run out: no
    holder, or unchanged on this copy's clock for longer than duration
    seconds. Each call is a look."""
    spec = spec or {}
    if not spec.get("holderIdentity"):
        return True
    return _look(_seen, key, spec) > duration


def _seconds(stamp):
    """A Kubernetes Time or MicroTime as seconds since the epoch; None if unreadable."""
    try:
        moment = datetime.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.timestamp() if moment.tzinfo else None


def renewing(key, spec, within, now=None):
    """Whether another component still renews the lease under key: it has a
    holder and a stamp, and it changed within the last `within` seconds on
    this copy's clock, whatever time the holder's clock stamped on it. Each
    call is a look. The first look cannot time it (nor a change seen after
    more than `within` seconds without a look), so then it is taken to be
    as old as its stamp says by now (this host's time, a seam for the
    tests), less FIRST_LOOK_SKEW; an unreadable stamp never counts."""
    spec = spec or {}
    stamp = spec.get("renewTime") or spec.get("acquireTime")
    if not spec.get("holderIdentity") or not stamp:
        return False
    stamped = _seconds(stamp)
    now = _wall() if now is None else now
    first_age = float("inf") if stamped is None else max(0.0, now - stamped - FIRST_LOOK_SKEW)
    return _look(_renewed, key, spec, first_age, gap=within) <= within


def forget():
    """Drop every view (a test's fresh copy of Homestead)."""
    with _lock:
        _seen.clear()
        _renewed.clear()
