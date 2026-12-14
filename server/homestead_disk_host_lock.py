"""One disk change at a time on a host, across Homestead's copies.

Setting up, erasing or giving space to a disk runs scripts on its host for
tens of seconds, up to minutes. Every disk change used to hold the job store's
lock for all of that, so no job started, cancelled or saved anywhere, and
another copy gave up after 10 s with "The shared job store is busy". The job
store's lock is now held only while the saved jobs are checked; this lock,
one per host, holds the host for the whole change instead. A disk change takes
it first, and so does starting a V2 preparation, a storage allocation or
Longhorn runtime maintenance there, before the job store's lock (always in that
order). It is never waited for: a second change, or such a job, on the same
host is refused at once and told what is running. A copy that stops while
holding it lets go with its file lock.
"""
import contextlib
import json
import os
import re
import threading
import time
import zlib

import homestead_operations as OPS
import homestead_shared as SHARED

BUSY = "{what} is running on {node}. Start this when it has finished."
_locks = {}
_guard = threading.Lock()


def _name(node):
    node = str(node or "")
    return node if re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", node) else f"crc{zlib.crc32(node.encode()):08x}"


def _lock(node):
    name = _name(node)
    with _guard:
        lock = _locks.get(name)
        if lock is None:
            # bounded with no wait: another thread of this copy holding it is
            # refused at once too, as another copy is.
            lock = _locks[name] = SHARED.SharedLock(f"disk-host-{name}", strict=True, bounded=True, timeout=0,
                                                    directory=lambda: OPS.DATA_DIR)
        return lock


def _note(node):
    return os.path.join(OPS.DATA_DIR, ".locks", f"disk-host-{_name(node)}.json")


def _running(node):
    """What the holder said it is doing, or a plain word when that cannot be read."""
    try:
        with open(_note(node), encoding="utf-8") as handle:
            what = str(json.load(handle).get("what") or "")
    except (OSError, ValueError, AttributeError):
        what = ""
    return what or "A disk change"


@contextlib.contextmanager
def held(node, what):
    """Hold node's disks for the block, or refuse at once if something else
    does. what says what this is, for whoever is refused meanwhile."""
    lock = _lock(node)
    try:
        lock.__enter__()
    except TimeoutError:
        raise ValueError(BUSY.format(what=_running(node), node=node)) from None
    try:
        try:
            with open(_note(node), "w", encoding="utf-8") as handle:
                json.dump({"what": what, "at": time.time()}, handle)
        except OSError:
            pass                      # only the wording for someone refused depends on it
        yield
    finally:
        lock.__exit__(None, None, None)
