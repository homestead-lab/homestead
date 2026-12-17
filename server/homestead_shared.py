"""What lets more than one Homestead share a data volume.

Homestead can run as several replicas, so one survives a node dying. They
share the RWX data volume, and the files on it - job records, alert history,
push subscriptions, moves - are read, changed and written back. Two copies
doing that at once would lose one's change, so each such file is changed
under a lock both hold: a thread lock inside one process, and an flock on a
file beside the data, which Longhorn's RWX share (NFS) carries between pods.

Writes go to a temporary name of their own before replacing the file, so two
copies never write into the same half-finished file.
"""
import copy
import json
import os
import threading
import errno
import time
import sys
from contextlib import nullcontext, contextmanager

try:
    import fcntl
except ImportError:          # Windows uses msvcrt for strict cross-process locks.
    fcntl = None

try:
    import msvcrt
except ImportError:
    msvcrt = None

DIR = os.environ.get("DATA_DIR", "/data")
WRITE_GUARD = None
WRITE_SCOPE = None


def write_scope(path):
    """Hold the self-data activity barrier through the complete write, if bound."""
    return WRITE_SCOPE(path) if WRITE_SCOPE is not None else nullcontext()


def bind(data_dir):
    global DIR
    DIR = data_dir


# Non-strict stores whose lock file could not be locked lately: name ->
# (when last, the error). A store that locks again comes off; one not used
# again for UNLOCKED_FOR seconds goes off by age.
_UNLOCKED = {}
UNLOCKED_FOR = 3600
_unlocked_guard = threading.Lock()


def _not_locked(name, error):
    with _unlocked_guard:
        first = name not in _UNLOCKED
        _UNLOCKED[name] = (time.time(), str(error)[:160])
    if first:
        print(f"shared: the {name} store could not lock its file, so other copies of Homestead are not held "
              f"off its changes: {str(error)[:160]}", flush=True)


def _locked(name):
    if name in _UNLOCKED:
        with _unlocked_guard:
            if _UNLOCKED.pop(name, None):
                print(f"shared: the {name} store locks its file again", flush=True)


def alert_facts(now=None):
    """One alert while any store could not lock its file lately (#1734)."""
    now = time.time() if now is None else now
    with _unlocked_guard:
        for name in [name for name, (at, _) in _UNLOCKED.items() if now - at > UNLOCKED_FOR]:
            del _UNLOCKED[name]
        names, errors = sorted(_UNLOCKED), [error for _, error in _UNLOCKED.values()]
    if not names:
        return []
    return [{"key": "shared-locks", "category": "degraded", "severity": "degraded",
             "title": "Homestead's copies cannot lock their shared files",
             "resolved": "Homestead's copies can lock their shared files again",
             "body": (f"With more than one copy of Homestead running, a change made on one may be lost. "
                      f"Stores affected: {', '.join(names)}. The data volume's share may be restarting. "
                      f"Error: {errors[0]}"),
             "href": "/settings?tab=health"}]


class SharedLock:
    """Re-entrant within a thread, exclusive across threads and replicas."""

    BUSY = "The shared job store is busy, so no job was started"

    def __init__(self, name, *, strict=False, directory=None, timeout=10, bounded=False, busy=None, busy_retried=None):
        """bounded (strict locks): another thread of this copy holding it is waited
        for only timeout seconds too, as another copy is (the job store, #1734; the
        platform policy, #1743); otherwise without limit. waiting() lifts the bound
        for work Homestead retries by itself. busy: what the timeout says (the
        lock's own words); busy_retried: the same inside waiting(), with no
        instruction to a person."""
        self.name = name
        self.strict, self.directory, self.timeout = strict, directory, timeout
        self.bounded = bounded
        self.busy = busy or self.BUSY
        self.busy_retried = busy_retried or self.busy
        self._waits = threading.local()
        self._thread = threading.RLock()
        self._depth = 0
        self._handle = None
        self._scope = None

    @contextmanager
    def waiting(self):
        """The lock for work Homestead retries by itself (not a person's request):
        on this replica it waits for the holder, however long, as an unbounded lock
        does; across replicas the timeout stays."""
        before = getattr(self._waits, "on", False)
        self._waits.on = True
        try:
            with self:
                yield self
        finally:
            self._waits.on = before

    def _path(self):
        folder = os.path.join(self.directory() if self.directory else DIR, ".locks")
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, f"{self.name}.lock")

    def __enter__(self):
        if not (self.strict and self.bounded) or getattr(self._waits, "on", False):
            self._thread.acquire()
        elif not self._thread.acquire(timeout=max(0, self.timeout)):
            # Another thread of this copy holds it, so the same wait, and the same
            # answer, as for another copy (#1734). It was a wait with no limit, so a
            # request on the leader stalled while one on another copy failed.
            raise TimeoutError(self.busy)
        if self._depth == 0:
            try:
                directory = self.directory() if self.directory else DIR
                self._scope = write_scope(os.path.join(directory, ".locks", f"{self.name}.lock"))
                self._scope.__enter__()
            except BaseException:
                self._scope = None
                self._thread.release()
                raise
        self._depth += 1
        if self._depth == 1 and self.strict:
            try:
                self._strict_acquire()
            except BaseException:
                try:
                    if self._handle is not None:
                        self._handle.close()
                finally:
                    self._handle = None
                    self._depth -= 1
                    try:
                        self._scope.__exit__(*sys.exc_info())
                    finally:
                        self._scope = None
                        self._thread.release()
                raise
            return self
        if self._depth == 1 and fcntl is not None:
            present = os.path.isdir(self.directory() if self.directory else DIR)
            try:
                self._handle = open(self._path(), "a+")
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX)
            except OSError as error:
                # The thread lock still holds within this process, so the write
                # goes ahead. With no data directory at all (a test tree, the
                # demo) that is all there is; on a real data volume the other
                # copies are not held off, which is said (#1734).
                if self._handle is not None:
                    self._handle.close()
                self._handle = None
                if present:
                    _not_locked(self.name, error)
            else:
                _locked(self.name)
        return self

    def _strict_acquire(self):
        """Never downgrade a safety journal to a process-local mutex."""
        if fcntl is None and msvcrt is None:
            raise OSError("Shared job locking is unavailable, so no job was started")
        self._handle = open(self._path(), "a+b", buffering=0)
        if fcntl is None and os.fstat(self._handle.fileno()).st_size == 0:
            self._handle.write(b"\0")
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                if fcntl is not None:
                    fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    self._handle.seek(0)
                    msvcrt.locking(self._handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError(self.busy_retried if getattr(self._waits, "on", False) else self.busy) from error
                time.sleep(.05)

    def __exit__(self, *exc):
        self._depth -= 1
        try:
            if self._depth == 0 and self._handle is not None:
                try:
                    if fcntl is not None:
                        fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
                    else:
                        self._handle.seek(0)
                        msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
                finally:
                    self._handle.close()
                    self._handle = None
        finally:
            try:
                if self._depth == 0 and self._scope is not None:
                    self._scope.__exit__(*exc)
                    self._scope = None
            finally:
                self._thread.release()
        return False

    # threading.Lock's spelling, for code that calls these directly
    def acquire(self):
        self.__enter__()
        return True

    def release(self):
        self.__exit__(None, None, None)


def temporary(path):
    """A temporary name no other thread or replica is writing."""
    return f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"


class Unreadable(ValueError):
    """A store on the data volume that is there but could not be read."""


def _parse(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def load_json(path):
    """The JSON in path, opened once more if the volume answered ESTALE.

    Writers replace a file whole (write_json renames a complete one over it),
    so a reader on the RWX share (NFS) on another node can still hold the file
    that was just replaced: its open or read answers ESTALE while the new file
    is already there. Once, never more: a mount that keeps answering ESTALE
    is stale itself (homestead_stale_mount), and the error is raised."""
    try:
        return _parse(path)
    except OSError as error:
        if error.errno != errno.ESTALE:
            raise
    return _parse(path)


def read_json(path, default):
    """A JSON store on the data volume. A missing file is a fresh copy of
    default; a file that is there but cannot be read, is not JSON or holds
    another kind of value raises Unreadable, so nothing is saved over it."""
    # Opened once more if the volume answered ESTALE on open or read, as
    # load_json does: never twice (see load_json).
    for again in (True, False):
        try:
            with open(path, encoding="utf-8") as handle:
                return parse_json(handle, path, default)
        except FileNotFoundError:
            return copy.deepcopy(default)
        except OSError as error:
            if again and error.errno == errno.ESTALE:
                continue
            raise _unreadable(path, error) from error
        except Unreadable as error:
            # parse_json raises Unreadable for a read that failed; its cause
            # is the OSError.
            if again and getattr(error.__cause__, "errno", None) == errno.ESTALE:
                continue
            raise


def _unreadable(path, error):
    reason = getattr(error, "strerror", None) or "it is not valid JSON"
    return Unreadable(f"Homestead could not read {os.path.basename(path)} on its data volume ({reason}), "
                      "so it changed nothing; the saved data is kept")


def parse_json(handle, path, default):
    """read_json for a file already open, as read_json judges it."""
    name = os.path.basename(path)
    try:
        value = json.load(handle)
    except (OSError, ValueError) as error:
        raise _unreadable(path, error) from error
    if not isinstance(value, type(default)):
        raise Unreadable(f"{name} on Homestead's data volume does not hold what Homestead saved there, "
                         "so it changed nothing; the saved data is kept")
    return _known_format(name, value)


# The stores whose files say which format they are in, by file name, and the
# newest format this release reads (#1788). write_json adds the number as a
# top-level FORMAT_KEY; read_json and parse_json take it off again and refuse
# a file with a higher number, so a release that was rolled back does not
# misread, or save over, a file a newer release wrote. A file with no number
# was written before its store was listed here and reads as before. Raise a
# store's number when a release changes the store in a way an older release
# would misread. Only object stores whose top-level keys are fixed field names
# are listed: no record can be called "format", and older releases, which
# read the fields they know, pass over the number. A listed store is read
# through read_json or parse_json only: load_json leaves the number in, and its
# callers start afresh from a file they cannot use, which would save over it.
# A refused file stops what reads it until the newer release is back: for
# os-rollout.json that is the OS updates loop's whole round, whose one try in
# homestead_cluster_server also holds kernel holds and the validated-versions
# refresh. Releases from before this list do not check the number.
FORMAT_KEY = "format"
FORMATS = {
    "os-rollout.json": 1,
}


def _known_format(name, value):
    """value without its format number; Unreadable for a format this release does not read."""
    newest = FORMATS.get(name)
    if newest is None or not isinstance(value, dict) or FORMAT_KEY not in value:
        return value
    found = value.pop(FORMAT_KEY)
    if type(found) is not int or found < 1:
        raise Unreadable(f"{name} on Homestead's data volume does not hold what Homestead saved there, "
                         "so it changed nothing; the saved data is kept")
    if found > newest:
        raise Unreadable(f"{name} on Homestead's data volume was saved by a newer Homestead release. "
                         "This release cannot read it, so it changed nothing and kept the file. "
                         "Install the newer release again.")
    return value


class Unchanged:
    """What fn returns from update_file when it changed nothing: the value is
    handed back as the answer and the store is not serialised or written."""
    def __init__(self, result=None):
        self.result = result


def update_file(path, fn, lock, default, **dump):
    """Read, change and save one JSON store on the data volume as one step:
    under lock (a SharedLock, which every copy of Homestead takes), read it
    strictly, let fn change the value in place and return fn's answer. If fn
    raises, nothing is saved."""
    with lock:
        value = read_json(path, default)
        result = fn(value)
        if isinstance(result, Unchanged):
            return result.result
        write_json(path, value, **dump)
        return result


def write_json(path, value, *, durable=False, mode=None, **dump):
    """Save value at path, replacing the file. Returns the inode of the file
    it wrote, so a caller can tell it from one another writer put there
    after; None when the file already held exactly this and was left."""
    with write_scope(path):
        return _write_json(path, value, durable=durable, mode=mode, **dump)


def _same(path, text):
    """Whether path already holds exactly text. Never follows a link."""
    data = text.encode("utf-8")
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return False
    with os.fdopen(descriptor, "rb") as handle:
        if os.fstat(handle.fileno()).st_size != len(data):
            return False
        return handle.read(len(data) + 1) == data


def _write_json(path, value, *, durable=False, mode=None, **dump):
    if WRITE_GUARD is not None:
        WRITE_GUARD(path)
    newest = FORMATS.get(os.path.basename(path))
    if newest is not None and isinstance(value, dict):
        value = {**value, FORMAT_KEY: newest}
    text = json.dumps(value, **dump)
    if not durable and mode is None and _same(path, text):
        return None                  # loops save each round; what has not changed is not written again
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = temporary(path)
    descriptor = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), mode if mode is not None else 0o666)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            if mode is not None:
                os.chmod(tmp, mode)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
            inode = os.fstat(handle.fileno()).st_ino
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)               # a failed save must not leave a full copy of the store behind
        except OSError:
            pass
        raise
    if durable and os.name == "posix":
        # fsync(file) alone does not make the replacement directory entry
        # durable across a host crash. Failure must prevent the next mutation.
        descriptor = os.open(folder or ".", os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    return inode
