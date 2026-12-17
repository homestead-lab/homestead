"""Copies, moves and restores between volumes, as every copy of Homestead sees them.

A copy between two volumes (homestead_files.transfer) or a restore from a
snapshot (homestead_snapshot_restore) runs in the copy of Homestead that
started it. With two or more copies, the browser's progress polls, its Close
and the leader's clean-ups reach any of them. So each job is also kept in one
small file on the shared data volume: its progress, what it uses (the claims
whose helpers it writes through, the snapshot session it reads from) and a
heartbeat its own copy writes every BEAT_EVERY seconds while it runs.

Any copy can then answer a poll, and none stops a helper or a snapshot
session a running job uses. A job whose heartbeat is older than
STOPPED_AFTER seconds ran in a copy that stopped: it is shown as failed, and
what it used is free again. The file is a view for the other copies; the
copy running a job keeps its own record too, and carries on when the data
volume cannot be written (nothing here raises into a copy, except Unknown
from busy_claims and busy_sessions).

A file that cannot be read is not an empty list: what it holds is Unknown,
so nothing is stopped or closed until it reads again. Once it has stayed
unreadable for STOPPED_AFTER seconds it holds nothing, as a job that could
not save its heartbeat for that long counts as stopped anyway.
"""
import os
import threading
import time

import homestead_shared as SHARED

FORMAT = 1
BEAT_EVERY = 5
STOPPED_AFTER = 60          # as the restore Lease (homestead_snapshot_restore.CLAIM_SECONDS)
KEEP_FINISHED = 3600
STOPPED = ("The copy of Homestead running this stopped part-way, so it did not finish. "
           "Check the files on both volumes.")
_lock = SHARED.SharedLock("transfer-jobs")
_EMPTY = {"format": FORMAT, "jobs": {}}
# What a poll shows: the job's own fields, never what it uses.
SHOWN = ("id", "status", "bytes", "error", "move", "from", "to", "names", "started", "finished", "title")


def _path():
    return os.path.join(SHARED.DIR, "transfer-jobs.json")


def uses(claims=(), sessions=()):
    """What a job holds: claims as (namespace, pvc), snapshot sessions as
    (namespace, session)."""
    return {"claims": [list(c) for c in claims], "sessions": [list(s) for s in sessions]}


class Unknown(Exception):
    """The job file cannot be read just now: which helpers and snapshot
    sessions running jobs use is not known."""


def _jobs(saved):
    jobs = saved.get("jobs") if saved.get("format") == FORMAT else None
    return jobs if isinstance(jobs, dict) else {}


def _read():
    """The jobs for a poll: a file that cannot be read shows none."""
    try:
        return _jobs(SHARED.read_json(_path(), _EMPTY))
    except Exception:
        return {}


# When this copy first found the job file unreadable, since its last good read.
_unreadable = {"since": None}


def _read_for_cleanup(now):
    """The jobs, or Unknown while the file has been unreadable for up to
    STOPPED_AFTER seconds (then none: any job in it counts as stopped)."""
    try:
        jobs = _jobs(SHARED.read_json(_path(), _EMPTY))
    except Exception as error:
        since = _unreadable["since"]
        if since is None or since > now:
            _unreadable["since"] = since = now
        if now - since <= STOPPED_AFTER:
            raise Unknown(str(error)) from error
        _say_once("unknown", f"{error}. Homestead counts copies between volumes it saved there as stopped.")
        return {}
    _unreadable["since"] = None
    return jobs


_said = set()


def _say_once(kind, text):
    if kind not in _said:
        _said.add(kind)
        print(f"files: {text}", flush=True)


def put(job, now=None):
    """Save job as it is now, with a fresh heartbeat, and drop jobs that
    finished more than KEEP_FINISHED ago. False when it could not be saved.

    A file another format of Homestead wrote (a rolling update) is left as it
    is: this copy then keeps its jobs to itself until the update is done. A
    file that cannot be read is started again, since it holds only jobs of
    the last hour and each running one saves itself again within seconds."""
    now = time.time() if now is None else now
    record = {key: job[key] for key in SHOWN + ("uses",) if key in job}
    record["beat"] = now

    def update(saved):
        if isinstance(saved.get("format"), int) and saved["format"] != FORMAT:
            return SHARED.Unchanged(False)
        if saved.get("format") != FORMAT or not isinstance(saved.get("jobs"), dict):
            saved.clear()
            saved.update(format=FORMAT, jobs={})
        jobs = saved["jobs"]
        for key in [k for k, v in jobs.items()
                    if now - float(v.get("finished") or v.get("beat") or 0) > KEEP_FINISHED]:
            del jobs[key]
        jobs[record["id"]] = record
        return True

    try:
        try:
            saved = SHARED.update_file(_path(), update, _lock, dict(_EMPTY))
        except SHARED.Unreadable as error:
            saved = _start_again(record)
            if saved is None:
                _say_once("unread", f"{error}. This copy's progress is saved there again once it reads.")
                return False
            _say_once("unreadable", f"{error}. Homestead starts its list of copies between volumes again.")
        if not saved:
            _say_once("format", "the list of copies between volumes on the data volume is in another format "
                                "(a rolling update), so this copy keeps its own until the update is done")
        return bool(saved)
    except Exception as error:
        print(f"files: a copy's progress could not be saved for other copies of Homestead: {error}", flush=True)
        return False


def _start_again(record):
    """Replace a file that cannot be read with one holding only record,
    unless another copy has already done so (then it is updated as usual).
    A read that failed on the volume (an I/O error, not what the file holds)
    replaces nothing and answers None: the other copies' jobs in it are kept,
    and record is saved at its next heartbeat."""
    with _lock:
        try:
            saved = SHARED.read_json(_path(), _EMPTY)
        except SHARED.Unreadable as error:
            if isinstance(error.__cause__, OSError):
                return None
            SHARED.write_json(_path(), {"format": FORMAT, "jobs": {record["id"]: record}})
            return True
        if isinstance(saved.get("format"), int) and saved["format"] != FORMAT:
            return False
        jobs = saved.get("jobs") if saved.get("format") == FORMAT and isinstance(saved.get("jobs"), dict) else {}
        jobs[record["id"]] = record
        SHARED.write_json(_path(), {"format": FORMAT, "jobs": jobs})
        return True


def _live(record, now):
    return record.get("status") == "running" and now - float(record.get("beat") or 0) <= STOPPED_AFTER


def get(job_id, now=None):
    """The job as the copy running it last saved it, or None. One still
    running whose copy stopped beating is shown as failed."""
    now = time.time() if now is None else now
    record = _read().get(str(job_id or ""))
    if not isinstance(record, dict):
        return None
    shown = {key: record[key] for key in SHOWN if key in record}
    if record.get("status") == "running" and not _live(record, now):
        shown.update(status="failed", error=STOPPED, finished=float(record.get("beat") or now))
    return shown


def _held(field, now):
    now = time.time() if now is None else now
    return {tuple(item) for record in _read_for_cleanup(now).values() if isinstance(record, dict) and _live(record, now)
            for item in (record.get("uses") or {}).get(field, []) if isinstance(item, list) and len(item) == 2}


def busy_claims(now=None):
    """Claims a running job in any copy of Homestead writes or reads through.
    Unknown when the job file cannot be read just now."""
    return _held("claims", now)


def busy_sessions(now=None):
    """Snapshot sessions a running restore in any copy of Homestead reads from.
    Unknown when the job file cannot be read just now."""
    return _held("sessions", now)


class running:
    """While a job runs: its heartbeat (and progress) saved every BEAT_EVERY
    seconds, then its end saved once it has finished."""

    def __init__(self, job):
        self.job, self.stop = job, threading.Event()
        self.thread = threading.Thread(target=self._beat, name="transfer-beat", daemon=True)

    def _beat(self):
        while not self.stop.wait(BEAT_EVERY):
            put(self.job)

    def __enter__(self):
        self.thread.start()
        return self.job

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(BEAT_EVERY)
        put(self.job)
        return False
