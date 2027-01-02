"""One deadline for all of a request's Kubernetes reads (#984).

Each read is allowed its own timeout (10 s for kget), and a cold page makes
dozens to hundreds of them in turn. A slow API server made such a page take
seconds and a hung one minutes, holding a connection slot all that time.

A GET request now has SECONDS for all its reads together (begin(), from
homestead_request_scope when the request starts; end() when it ends). Each
read is given what is left of it, or its own timeout when that is shorter;
none starts once it has run out, and a 429 is not retried past it. A read
refused or cut short that way is counted (cuts()), so a page whose code
swallowed the error is not shown as complete: the route answers 503
(homestead_routes.call). A cached computation a request starts runs on
without the deadline and is kept for the next caller (homestead_cache);
the request waits only for what it has left, then answers the last
complete copy or 503.

A POST that only reads - a preview or plan a person reviews before acting,
listed in homestead_request_scope.READ_ONLY_POSTS - has it too, and so does
an agent's read or preview over /mcp (homestead_mcp, #1780).

The deadline is the request thread's own. Background loops, other POST and
DELETE requests (whose writes and waits keep their own timeouts), the console
and shell connections and a download's stream have none, and a read on a
thread with none keeps its own timeout, as before."""
import contextlib
import threading
import time

# The UI refreshes every 15 s: an answer later than that is overtaken by the
# next refresh, so waiting longer only holds a connection slot. It is well
# above a cold page against a slow API server (6.7 s for the setup page at
# 30 ms a call, #984), and a page slower still is computed on in the
# background, so its next refresh is answered.
SECONDS = 15
clock = time.monotonic   # tests put a fake clock here
MESSAGE = ("The cluster's API server did not answer in time (it is slow or not answering), "
           "so this page could not be read in full. Try again in a moment.")
_local = threading.local()


class Spent(TimeoutError):
    """The request's time for Kubernetes reads ran out. A TimeoutError, so
    every caller that already handles a read's timeout handles this too."""


def begin(seconds=None):
    """This thread's request has seconds (default SECONDS) for its reads."""
    _local.until = clock() + (SECONDS if seconds is None else seconds)
    _local.cut = _local.old = 0


def end():
    """No deadline on this thread (between requests; background work)."""
    _local.until = None
    _local.cut = _local.old = 0


def for_a_request():
    """This thread computes for a request, without its deadline
    (homestead_cache): it may take an answer known from before rather than
    wait on another caller's read (homestead_platform)."""
    _local.behalf = True


def is_for_a_request():
    return getattr(_local, "behalf", False)


def note_old():
    """Count an answer known from before, served because a new one was not
    ready in time: the route says so (homestead_routes.call)."""
    _local.old = olds() + 1


def olds():
    """How many answers from before this thread has been served in place of new ones."""
    return getattr(_local, "old", 0)


def lift():
    """No deadline from here on in this request (a download being streamed, a
    scan of the image registries), keeping the count of reads already cut."""
    _local.until = None


def remaining():
    """Seconds left for this thread's reads, or None without a deadline."""
    until = getattr(_local, "until", None)
    return None if until is None else until - clock()


def cuts():
    """How many of this request's reads the deadline refused or cut short."""
    return getattr(_local, "cut", 0)


def spent():
    """Count a read the deadline refused or cut short, and the error for it."""
    _local.cut = cuts() + 1
    return Spent(MESSAGE)


def timeout(wanted):
    """The timeout for one read that wants wanted seconds: wanted, or what is
    left of the request when that is less. Spent when nothing is left."""
    left = remaining()
    if left is None:
        return wanted
    if left <= 0:
        raise spent()
    return min(wanted, left)


def read(wanted, fn):
    """fn(timeout) for one read, given timeout(wanted). A timeout of a read
    that the deadline shortened is the deadline's, and counted."""
    allowed = timeout(wanted)
    try:
        return fn(allowed)
    except Spent:
        raise
    except TimeoutError as error:
        if allowed < wanted:
            raise spent() from error
        raise


def event_wait(event, seconds):
    return event.wait(seconds)   # tests wait on their fake clock here


def wait(event, seconds):
    """Wait for event up to seconds, or only for what is left of the
    request's time when that is less; whether it was set."""
    left = remaining()
    return event_wait(event, seconds if left is None else max(0, min(seconds, left)))


def allows(seconds):
    """Whether a pause of seconds (a 429's Retry-After) ends before the deadline."""
    left = remaining()
    return left is None or seconds < left


@contextlib.contextmanager
def outside():
    """Time spent in here waits on someone else's server (GitHub's releases, a
    chart index), not on the cluster, so it does not use up the request's time
    for its Kubernetes reads. Also a decorator: @outside() on a function that
    makes none. Such a fetch needs a limit of its own."""
    left = remaining()
    try:
        yield
    finally:
        if left is not None and remaining() is not None:    # lifted or ended meanwhile: still none
            _local.until = clock() + left
