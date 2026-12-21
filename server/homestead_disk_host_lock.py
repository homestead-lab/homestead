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

The job store's lock also kept every other job from starting during a disk
change. The ones that matter to a drive being written still may not: a restart,
OS update or promotion of that host, its removal, a cluster shutdown, and a
Longhorn or Kubernetes upgrade or V2 clean-up (require_free, running). The
other way round, a change that writes a drive is refused while one of the
host's own, or one of those upgrades, is under way (host_job).

A cluster shutdown asks what runs in its review. The UPS rule's waits a short
while only (homestead_ups_rule.DISK_WAIT) for a disk change (change): a hold
taken with disk=True. Anything else that holds a host (others), such as an OS
update's launch, blocks it as before.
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

CHANGE = "{what} is running on {node}"
BUSY = "{change}. Start this when it has finished."
# Jobs that restart their host or stop what runs on it: never started while a
# disk change runs there, and no drive there is written while one is under way.
HOST_JOBS = ("node-power", "host-os", "host-promote")
# Started only while no disk change runs on their host, as before.
_FREE_HOST = HOST_JOBS + ("longhorn-v2-prepare",)
# Upgrades that restart what a disk change on any host is using.
_UPGRADES = ("longhorn", "cluster")
_locks = {}
_guard = threading.Lock()
# A look at a host takes its lock for a moment (_held_elsewhere). This copy's
# looks and takes wait for each other here, so none refuses another; one by
# another copy is looked at again once after LOOK_AGAIN.
_looks = threading.Lock()
LOOK_AGAIN = 0.05
_mine = threading.local()       # .changes: what this thread's own disk changes are, by host


def _name(node):
    node = str(node or "")
    return node if re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", node) else f"crc{zlib.crc32(node.encode()):08x}"


class Busy(ValueError):
    """A disk change holds the host. It clears by itself when that ends."""


def _lock(node):
    return _named(_name(node))


def _named(name):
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


def _said(node):
    """What the holder said it is doing, and whether it is a disk change. Plain
    words, and not a disk change, when that cannot be read."""
    try:
        with open(_note(node), encoding="utf-8") as handle:
            note = json.load(handle)
        what, host, disk = str(note.get("what") or ""), str(note.get("node") or ""), note.get("disk") is True
    except (OSError, ValueError, AttributeError):
        what, host, disk = "", "", False
    return CHANGE.format(what=what or "A disk change", node=host or node), disk


def _change(node):
    return _said(node)[0]


def mine(node):
    """The disk change this thread makes on node, for the helper its script runs
    in to carry (homestead_hostrun): the lock goes with a copy that stops, the
    script it started may not. "" outside one."""
    return getattr(_mine, "changes", {}).get(_name(node), "")


@contextlib.contextmanager
def held(node, what, disk=False):
    """Hold node's disks for the block, or refuse at once if something else
    does. what says what this is, for whoever is refused meanwhile. disk: it
    changes a disk itself (homestead_disks), which a cluster shutdown on UPS
    power may stop waiting for; other holds it never passes over."""
    lock = _lock(node)
    if not _enter(lock):
        raise Busy(BUSY.format(change=_change(node)))
    outermost = lock._depth == 1       # a hold inside this thread's own keeps the outer one's note
    try:
        # Only the wording for someone refused depends on the note.
        if outermost:
            if disk:
                _mine.changes = {**getattr(_mine, "changes", {}), _name(node): CHANGE.format(what=what, node=node)}
            with contextlib.suppress(OSError), open(_note(node), "w", encoding="utf-8") as handle:
                json.dump({"what": what, "node": node, "at": time.time(), "disk": disk}, handle)
        yield
    finally:
        if outermost:
            _mine.changes = {k: v for k, v in getattr(_mine, "changes", {}).items() if k != _name(node)}
            with contextlib.suppress(OSError):
                os.unlink(_note(node))
        lock.__exit__(None, None, None)


def _enter(lock):
    """Take lock, or False when something else holds it: once more after a
    short pause, in case that was another copy's look at it."""
    for pause in (0, LOOK_AGAIN):
        time.sleep(pause)
        with _looks:
            try:
                lock.__enter__()
                return True
            except TimeoutError:
                pass
    return False


def _held_elsewhere(name):
    """Whether another thread or copy holds this host's lock now. The look takes
    it and lets go again, both inside _looks: no other look or take in this
    copy finds it held meanwhile."""
    lock = _named(name)
    for pause in (0, LOOK_AGAIN):
        time.sleep(pause)
        with _looks:
            try:
                lock.__enter__()
            except TimeoutError:
                continue
            lock.__exit__(None, None, None)
            return False
    return True


def _holders(node=None):
    """Each hold of node, or with none given of any host, as (words, disk). A
    lock that cannot be read raises: it is no proof that nothing runs. Asked
    inside the job store's lock, the answer holds until the asker's job is
    saved: a disk change takes the host, then reads the saved jobs under that lock."""
    if node:
        if _held_elsewhere(_name(node)):
            yield _said(node)
        return
    try:
        files = sorted(os.listdir(os.path.join(OPS.DATA_DIR, ".locks")))
    except FileNotFoundError:
        return
    for file in files:
        found = re.fullmatch(r"disk-host-(.+)\.lock", file)
        if found and _held_elsewhere(found[1]):
            yield _said(found[1])


def change(node=None):
    """The disk change running on node, or with none given on any host, as
    "Setting up /dev/sdb is running on node-1"; "" when there is none."""
    return next((words for words, disk in _holders(node) if disk), "")


def others():
    """Every other hold of a host, such as an OS update's launch, in the words a
    refused request gets."""
    return [BUSY.format(change=words) for words, disk in _holders() if not disk]


def running(node=None):
    """What holds node, or with none given any host, in the words a refused
    request gets; "" when nothing does."""
    what = next((words for words, _ in _holders(node)), "")
    return BUSY.format(change=what) if what else ""


def _upgrades(kind, ref):
    """Whether a job restarts what a disk change on any host is using. A
    Harvester upgrade restarts every host in turn."""
    return (kind in ("longhorn-v2-cleanup", "harvester-upgrade")
            or kind == "platform-upgrade" and (ref or {}).get("component") in _UPGRADES)


def require_free(kind, ref):
    """Refuse to start a job of kind while a disk change it would disturb runs.
    homestead_operations.start asks this under the job store's lock."""
    ref = ref or {}
    if kind in _FREE_HOST:
        why = running(ref.get("node"))
    elif _upgrades(kind, ref):
        why = running()
    else:
        return
    if why:
        raise Busy(why)


def host_job(items, node):
    """Why no drive on node may be written now: a job under way that restarts the
    host, shuts the cluster down, upgrades Longhorn or Kubernetes or cleans up
    V2, or upgrades Harvester. "" when none."""
    for item in items:
        if item.get("status") in OPS.TERMINAL:
            continue
        if item.get("kind") == "cluster-shutdown" or _upgrades(item.get("kind"), item.get("ref")) or (
                item.get("kind") in HOST_JOBS and (item.get("ref") or {}).get("node") == node):
            return f"{item.get('title') or item.get('kind')} is running. Change this host's disks when it has finished."
    return ""
