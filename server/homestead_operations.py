"""Persistent, user-visible operation tracking.

The durable record lives on Homestead's Longhorn volume, while live progress is
derived from Kubernetes resources. This means a browser refresh or Homestead pod
restart cannot lose an in-flight image pull, rollout, import, migration, or
backup. Only identifiers and status are stored; request bodies and credentials
are deliberately excluded.
"""
import homestead_job_cadence as CADENCE
import homestead_job_errors as ERRORS
import homestead_image_queue as IMAGE_QUEUE
import homestead_kube as KUBE
import homestead_leader as LEADER
import homestead_shared as SHARED
import homestead_vm_power_receipts as POWER_RECEIPTS
import homestead_storage_conflicts as STORAGE_CONFLICTS
import homestead_cancel_rerun as CANCEL_RERUN
import homestead_cdi_cleanup as CDI_CLEANUP
import homestead_counters as COUNTERS
import homestead_storage_journal as STORAGE_JOURNAL
import homestead_job_steps as STEPS
import homestead_log_view as LOG_VIEW
import homestead_value_masks as MASKS
import json
import re
import contextlib
import copy
import functools
import os
import pickle
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import zlib


kget = None
cdi_send = None
deployment_progress = None
smart_progress = None
DATA_DIR = "/data"
STORE = "operations-v2.json"
STORE_MARKER = ".operations-v2-initialized.json"
LEGACY_STORE = "operations.json"
LEGACY_MARKER = ".operations-initialized.json"
MAX_OPERATIONS = 100
TERMINAL = {"succeeded", "failed", "cancelled"}
WRITE_GUARD = None  # installed by the server; checked before dispatch and persistence


def require_write():
    if WRITE_GUARD is not None:
        WRITE_GUARD()
# A cancel that has begun and not yet finished. The poll leaves such a job
# alone, so a step cannot move it on while it is being put back.
CANCELLING = "cancelling"
# A cancel that stops part-way - Homestead restarted during it - may be asked
# again after this long; every canceller's steps are safe to repeat.
CANCEL_RETRY_AFTER = 120
# How many times the leader runs one cancel again before it is left for a person:
# a canceller that takes Homestead down with it must not do so for ever.
MAX_CANCEL_RERUNS = 2
# How long what a person reviewed still stands for a run without them. A restart takes
# minutes; after an outage longer than this the cluster may be another one altogether.
CANCEL_REVIEW_KEEPS = 3600
# A cancel running this long says so on the job, and what ends it if it never does:
# only a restart lets go of a canceller that has hung, and nothing else can stop it.
# So too how long a lock that can't be opened is waited for, as a passing error on the
# data volume, before the job goes back to what it was.
CANCEL_SLOW_AFTER = 600
# Shared with any other Homestead replica on the same data volume.
_lock = SHARED.SharedLock("operations", strict=True, directory=lambda: DATA_DIR, bounded=True)


def bind(_kget, data_dir, _deployment_progress, _smart_progress=None):
    global kget, DATA_DIR, deployment_progress, smart_progress
    kget, DATA_DIR, deployment_progress = _kget, data_dir, _deployment_progress
    smart_progress = _smart_progress


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _store_path():
    return os.path.join(DATA_DIR, STORE)


def _initialized(marker=STORE_MARKER):
    try:
        with open(os.path.join(DATA_DIR, marker), encoding="utf-8") as handle:
            value = json.load(handle)
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as error:
        raise ValueError("Homestead could not confirm that the job history started. Restore access to the store before changing jobs.") from error
    if value != {"version": 1}:
        raise ValueError("The job history start-up marker is invalid. Recover the store before changing jobs.")
    return True


# The last good parse of each store, for the exact bytes it was parsed from
# (#986): GET /api/operations is polled by every tab every 3 s while a job
# runs, and about twenty modules read the store. Every read still reads the
# file - the data volume is NFS, whose attribute cache can answer stat() from
# before another copy's write, so no file metadata is trusted - and only the
# parse and the checks are skipped when the bytes are those of the last read.
# Kept pickled: each read gets its own copy, as a parse did, and unpickling
# costs a third of one.
_memo = {}


def _read_store(store, marker):
    initialized = _initialized(marker)
    path = os.path.join(DATA_DIR, store)
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except FileNotFoundError:
        if not initialized:
            return []
        raise ValueError("The job history that existed before is missing. Recover the store before changing jobs. Missing history is not treated as an empty list.")
    except OSError as error:
        raise ValueError("Homestead could not read the job history safely. Restore access or recover the store before starting or changing jobs. Existing records were not replaced.") from error
    held = _memo.get(path)
    if held and held[0] == raw:
        value = pickle.loads(held[1])
        _statuses[path] = {item["id"]: item["status"] for item in value}
        return value
    try:
        value = json.loads(raw.decode("utf-8"))
    except (ValueError, TypeError) as error:
        raise ValueError("Homestead could not read the job history safely. Restore access or recover the store before starting or changing jobs. Existing records were not replaced.") from error
    if (not isinstance(value, list) or any(not isinstance(item, dict) or not isinstance(item.get("id"), str)
            or not item["id"] or not isinstance(item.get("ref"), dict) or not isinstance(item.get("status"), str)
            for item in value) or len({item["id"] for item in value}) != len(value)):
        raise ValueError("The job history has invalid records. Recover the store before starting or changing jobs. Existing records were not replaced.")
    _memo[path] = (raw, pickle.dumps(value, pickle.HIGHEST_PROTOCOL))
    _statuses[path] = {item["id"]: item["status"] for item in value}
    return value


# Each job's status as this copy last read or wrote it, per store file: a
# write that is the first to record a job as failed counts it (homestead_counters),
# once, on the copy that wrote it. Only a write whose jobs were read under the
# same hold of the lock counts (read=True): one that was handed a list it did
# not read, or a store this copy never read, would compare with an old
# reading and count another copy's failures as its own, so it counts nothing.
_statuses = {}


def _count_failed(path, rows, read):
    before = _statuses.get(path)
    if read and before is not None:
        for item in rows:
            if item.get("status") == "failed" and before.get(item.get("id")) != "failed":
                COUNTERS.job_failed(item.get("kind"))
    _statuses[path] = {item.get("id"): item.get("status") for item in rows}
    COUNTERS.known(COUNTERS.FAILED_JOBS, {item.get("kind") for item in rows})   # at 0 before a first failure


def _read():
    # Never migrate active jobs out from under an older worker. Existing jobs
    # remain in their original store; new jobs never enter the legacy store.
    legacy = _read_store(LEGACY_STORE, LEGACY_MARKER)
    current = _read_store(STORE, STORE_MARKER)
    if any("_legacy_store" in item for item in current):
        raise ValueError("The job history has an invalid store owner. Recover the store before changing jobs.")
    if {item["id"] for item in legacy} & {item["id"] for item in current}:
        raise ValueError("The job history has the same job in more than one store. Recover the stores before changing jobs.")
    return [{**item, "_legacy_store": True} for item in legacy] + current


def _pending_move_updates(items):
    """Keep each component result until its move records the health check or ends.

    A component job can finish before the move even saves its child ID. Match
    the same durable step identity used by the move's restart recovery.
    """
    active = {(j["id"], j["ref"]["idx"]) for j in items if j.get("kind") == "combination-move"
              and j.get("status") not in TERMINAL and j.get("ref", {}).get("approved")}
    # Recovery needs the completed first restart as proof throughout monitoring,
    # including while an administrator reviews an alert.
    active.update((j["id"], 0) for j in items if (j["id"], 1) in active
                  and j["ref"].get("stage") in ("observing", "paused") and j["ref"].get("observation"))
    return {j["id"] for j in items if j.get("kind") in ("platform-upgrade", "os-rollout", "restart-prep")
            and (j.get("ref", {}).get("move_id"), j.get("ref", {}).get("move_step")) in active}


def _write(items, read=True):
    require_write()
    initialized = _initialized()
    # Record consumption before writing/pruning visible history. A clock jump,
    # history clear or restart must never resurrect an already-used approval.
    POWER_RECEIPTS.remember(DATA_DIR, items)
    os.makedirs(DATA_DIR, exist_ok=True)
    path = _store_path()
    # A busy history must not evict an in-flight dispatch intent or a failed
    # batch's recovery record. Bound ordinary terminal history, not active work.
    pending = _pending_move_updates(items)
    protected = {i for i, item in enumerate(items) if item.get("status") not in TERMINAL or
                 item.get("id") in pending or _recovery_needed(item) or _receipt_needed(item)}
    recent = [i for i in range(len(items)) if i not in protected][-MAX_OPERATIONS:] if MAX_OPERATIONS > 0 else []
    kept = protected | set(recent)
    current = [item for i, item in enumerate(items) if i in kept and not item.get("_legacy_store")]
    legacy = [{key: value for key, value in item.items() if key != "_legacy_store"}
              for i, item in enumerate(items) if i in kept and item.get("_legacy_store")]
    SHARED.write_json(path, current, durable=True, separators=(",", ":"))
    _count_failed(path, current, read)
    # A later missing file is not a new installation. Publish the marker before
    # returning permission to perform the mutation the journal precedes.
    if not initialized:
        SHARED.write_json(os.path.join(DATA_DIR, STORE_MARKER), {"version": 1}, durable=True)
    # Avoid rewriting old history merely because a new job progressed. This is
    # not a cross-file transaction: each store contains disjoint job identities.
    if legacy != _read_store(LEGACY_STORE, LEGACY_MARKER):
        SHARED.write_json(os.path.join(DATA_DIR, LEGACY_STORE), legacy, durable=True, separators=(",", ":"))
        _count_failed(os.path.join(DATA_DIR, LEGACY_STORE), legacy, read)
        if not _initialized(LEGACY_MARKER):
            SHARED.write_json(os.path.join(DATA_DIR, LEGACY_MARKER), {"version": 1}, durable=True)


def stored():
    """The jobs as stored now, with every field: a strict read. A failed or
    damaged store raises; it is never an empty list. It takes no lock - writes
    replace the file whole, so a read sees one version or the next - as reads
    outside a transaction always have. It always reads the file, so inside a
    transaction it does not see that transaction's unsaved changes. (snapshot(),
    further down, is what the page shows.)"""
    return _read()


class Transaction:
    """The jobs, read on first use, while the lock is held; written only by save()."""
    def __init__(self):
        self._items = None
        self._read = False

    @property
    def items(self):
        if self._items is None:
            self._items = _read()
            self._read = True
        return self._items

    def save(self, items=None):
        if items is not None:
            self._items = items
        # Handed jobs it never read, it cannot tell which failed now (_count_failed).
        _write(self.items, read=self._read)


@contextlib.contextmanager
def transaction():
    """Check the store and act on it atomically, across replicas: the lock is
    held for the whole block, re-entrantly. Nothing is written unless the
    block calls save(); if the block raises, nothing is written and the lock
    is released."""
    with _lock:
        yield Transaction()


# A job's message and the steps of its Log are shown in the job tray, the
# API and alerts. Text from outside Homestead in them (a disk import's status,
# a status check's error) is shown as /api/vm-disks shows a disk import's
# status (homestead_log_view's rule, here for every role) and as alerts show an
# error (homestead_alerts' rules for values named like a password, key or token);
# names, addresses and the reason stay. Both are best effort. Whitespace is
# squeezed first, as the rules read words; only the first MESSAGE_READ
# characters are read, so a long text costs no more than a short one, and a
# text read again is looked up, not read again.
MESSAGE_CUT = 500
MESSAGE_READ = 4 * MESSAGE_CUT


@functools.lru_cache(maxsize=1024)
def _plain(text):
    import homestead_alerts as ALERTS
    # A private key first: its first line is not read as the value of a name before it.
    return LOG_VIEW.outside(ALERTS._hidden_more(MASKS.strip_url_secrets(LOG_VIEW.blocks(text)), shared=True))


def plain_message(message):
    """message as a job may say it: made plain (above) and cut to MESSAGE_CUT.
    Making the result plain again never shows more of it."""
    return _plain(MASKS.cut(MASKS.squeeze(message), MESSAGE_READ))[:MESSAGE_CUT]


# A line that ends with a name and its separator (password:, TOKEN=, key: |):
# its value is on the next line, so the two are one step and are made plain together.
_NAME_ENDS = re.compile(r"[:=](?:\s*[|>][-+]?)?$")


def output_lines(lines, keep=None):
    """What a host or pod printed, as the lines a job's Log shows: each on one
    line, blank ones left out, a line ending in a name and its separator joined
    to the next; the last keep of them. The inside of a private key is hidden
    here, while its lines are together."""
    out, carry = [], ""
    for line in LOG_VIEW.blocks("\n".join(str(given or "") for given in lines or ())).splitlines():
        line = " ".join(line.split())
        if not line:
            continue
        line = f"{carry} {line}" if carry else line
        carry = line if _NAME_ENDS.search(line) else ""
        if not carry:
            out.append(line)
    if carry:
        out.append(carry)
    return out[-keep:] if keep else out


class HostOutput(ValueError):
    """An error of Homestead's own words (str) that came with what a host
    printed (output: its lines). A job notes the output in its Log
    (said_with_output); whole is the old single text, for an answer to the
    person who asked, outside the job list."""
    def __init__(self, sentence, output=""):
        super().__init__(sentence)
        self.output = output_lines(output if isinstance(output, (list, tuple)) else [output], keep=8)
        self.whole = sentence + (": " + " ".join(self.output) if self.output else "")


def with_output(sentence, error):
    """A job's message that quotes error: sentence (which may hold str(error),
    Homestead's words), carrying the output error came with, if any, for the
    write points to put in the job's Log."""
    lines, sentence = getattr(error, "output", None), str(sentence).rstrip(". ")
    return HostOutput(sentence, lines) if lines else sentence + "."


def _said(item, message):
    """A message as a job's write points take it: an error that came with a
    host's output (HostOutput) is its sentence, and the output goes to the Log."""
    return said_with_output(item, message) if isinstance(message, HostOutput) else message


def said_with_output(item, error):
    """str(error), and where it came with a host's output, that output noted in
    item's Log and the message saying so."""
    lines = getattr(error, "output", None)
    if not lines:
        return str(error)
    note_output(item, lines)
    return f"{error}. The host's output is in the job's Log."


def start(kind, title, resource, href, ref, message="Waiting for Kubernetes", unless=()):
    """Persist a newly started operation and return its public representation.
    unless: kinds of job that, while one is not finished, refuse this one -
    checked under the same lock as the start, so two loops starting in the
    same minute cannot both pass the check."""
    now = _now()
    message = plain_message(message)
    item = {
        "id": secrets.token_hex(12), "kind": kind, "title": str(title)[:180],
        "resource": {
            "kind": str((resource or {}).get("kind", ""))[:60],
            "name": str((resource or {}).get("name", ""))[:253],
            "namespace": str((resource or {}).get("namespace", ""))[:253],
        },
        "href": str(href or "/")[:500], "ref": dict(ref or {}),
        "status": "queued", "progress": 0, "message": message,
        "started_at": now, "updated_at": now, "finished_at": "",
        "history": [{"t": now, "s": "queued", "p": 0, "m": message[:240]}],
    }
    with _lock:
        items = _read()
        busy = next((i for i in items if i.get("kind") in set(unless or ()) and i.get("status") not in TERMINAL), None)
        if busy:
            raise ValueError(f"{busy.get('title') or busy.get('kind')} is running")
        import_targets = _cdi_targets(kind, ref)
        if import_targets and any(import_targets & _cdi_targets(i.get("kind"), i.get("ref") or {}) and
                                  (i.get("status") not in TERMINAL or i.get("ref", {}).get("retain_resources"))
                                  for i in items):
            raise ValueError("An import for this disk is still running or cleaning up. Check its job before trying again.")
        if POWER_RECEIPTS.protected(kind, ref):
            consumed = POWER_RECEIPTS.find(DATA_DIR, ref.get("review_digest"))
            if consumed:
                raise ValueError(f"This approval already has job {consumed}. Check the history instead of repeating it. The job may have been cleared from the list.")
            for existing in items:
                if existing.get("kind") not in POWER_RECEIPTS.KINDS | {"k3s-cluster", "reclass"}:
                    continue
                previous = existing.get("ref") or {}
                if previous.get("review_digest") == ref.get("review_digest"):
                    raise ValueError(f"This approval already has job {existing['id']}. Check it instead of repeating the request.")
                same_batch = kind == existing.get("kind") == "k3s-cluster" and (
                    previous.get("namespace"), previous.get("name")) == (ref.get("namespace"), ref.get("name"))
                if (same_batch or _vm_targets(kind, ref) & _vm_targets(existing.get("kind"), previous)) and (
                        existing.get("status") not in TERMINAL or previous.get("retain_resources")):
                    if existing.get("tracking_stopped") and existing.get("status") in TERMINAL:
                        continue
                    raise ValueError(f"App job {existing['id']} is still running or needs recovery. Check it first.")
        rule = CONFLICTS.get(kind)
        why = rule(items, kind, ref, resource) if rule else ""
        if why:
            raise ValueError(why)
        STORAGE_CONFLICTS.require_clear(items, kind, ref, resource)
        import homestead_disk_host_lock as HOST_LOCK   # it imports this module
        HOST_LOCK.require_free(kind, ref)
        items.append(item)
        _write(items)
    advance_soon()  # its first step runs within a tick on the leader, not after the idle wait
    return _public(item)


def cdi_holds(namespace, name):
    """The jobs holding this disk now, by the rule start() refuses a new import with."""
    return [item for item in _read() if (namespace, name) in _cdi_targets(item.get("kind"), item.get("ref") or {}) and
            (item.get("status") not in TERMINAL or item.get("ref", {}).get("retain_resources"))]


def _cdi_targets(kind, ref):
    if kind in ("vm-disk-import", "vm-disk-remove"):
        names = [ref.get("name")]
    elif kind == "unraid-vm-import":
        names = [row.get("dv") for row in ref.get("disks") or []]
    else:
        return set()
    return {(ref.get("namespace"), name) for name in names if name}


def _vm_targets(kind, ref):
    if kind == "reclass":
        ns = ref.get("namespace")
        targets = {(ns, "pvc/" + ref["claim"])} if ref.get("claim") else set()
        targets |= {(ns, ("deployment/" if c.get("kind") == "Deployment" else "") + c["name"])
                    for c in ref.get("consumers", []) if c.get("name") and c.get("kind") in ("Deployment", "VirtualMachine")}
        return targets
    if kind in ("workload-rename", "workload-copy", "import-create"):
        targets = {(ref.get("namespace"), "deployment/" + name) for name in (ref.get("name"), ref.get("new_name")) if name}
        if kind == "workload-copy":
            targets |= {(ref.get("namespace"), "pvc/" + move[key]) for move in ref.get("moves", [])
                        for key in ("from", "to") if move.get(key)}
        if kind == "import-create":
            targets |= {(ref.get("namespace"), "pvc/" + name) for name in ref.get("claims", {})}
        return targets
    names = [row.get("name") for row in ref.get("nodes", [])] if kind == "k3s-cluster" else [ref.get("name")]
    return {(ref.get("namespace"), name) for name in names if name}


def _conflict_node_power(items, kind, ref, resource):
    if any(i.get("kind") == kind and i.get("status") not in TERMINAL and
           i.get("ref", {}).get("node") == ref.get("node") for i in items):
        return "Host maintenance is already running. Check its job before trying again."
    return ""


def _conflict_set_restart(items, kind, ref, resource):
    if any(i.get("kind") == kind and i.get("status") not in TERMINAL and
           (i.get("ref", {}).get("ns"), i.get("ref", {}).get("name")) ==
           (ref.get("ns"), ref.get("name")) for i in items):
        return "A restart of this StatefulSet is already running. Check its job before trying again."
    return ""


def _conflict_k3s_cluster(items, kind, ref, resource):
    if any(i.get("kind") == kind and i.get("status") not in TERMINAL and
           (i.get("ref", {}).get("namespace"), i.get("ref", {}).get("name")) ==
           (ref.get("namespace"), ref.get("name")) for i in items):
        return "This batch of k3s VMs is already running. Check its job before trying again."
    return ""


def _conflict_snapshot(items, kind, ref, resource):
    def volumes(saved):
        return {saved.get("volume"), *(r["volume"] for r in saved.get("pending", []))}
    wanted = volumes(ref)
    if any(i.get("kind") in ("snapshot-delete", "snapshot-revert", "restart-prep") and i.get("status") not in TERMINAL
           and volumes(i.get("ref", {})) & wanted for i in items):
        return "A snapshot task is already running on this volume. Check its job first."
    return ""


def _conflict_reclass(items, kind, ref, resource):
    if any(i.get("kind") == "reclass" and
           i.get("resource", {}).get("name") == resource.get("name") and
           i.get("resource", {}).get("namespace") == resource.get("namespace") and
           (i.get("status") not in TERMINAL or (i.get("status") == "failed" and not RESUMABLE["reclass"](i)))
           for i in items):
        return "This volume is already moving to another storage class. Check its job first."
    if any(_vm_targets(kind, ref) & _vm_targets(i.get("kind"), i.get("ref") or {}) and
           (i.get("status") not in TERMINAL or i.get("ref", {}).get("retain_resources"))
           for i in items if i.get("kind") in POWER_RECEIPTS.KINDS | {"k3s-cluster"}):
        return "An affected app or volume has another job or recovery hold. Check it before moving storage."
    return ""


# Which running jobs refuse a new one of a kind: kind -> function(items, kind,
# ref, resource) returning the reason, or "" when it may start. start() checks it
# under its lock, after `unless`, an import's disks and approval receipts, and
# before the storage conflicts; those belong to no one kind and stay in start().
# These were branches of start(); they move to the modules that own each kind
# later (#622).
CONFLICTS = {
    "node-power": _conflict_node_power,
    "set-restart": _conflict_set_restart,
    "k3s-cluster": _conflict_k3s_cluster,
    "snapshot-delete": _conflict_snapshot,
    "restart-prep": _conflict_snapshot,
    "snapshot-revert": _conflict_snapshot,
    "reclass": _conflict_reclass,
}


class Superseded(ValueError):
    """Another replica has taken this job over; this one must stop quietly."""


class CancelAsked(ValueError):
    """A person cancelled this job: its worker goes no further (STOP_ON_CANCEL)."""


# Kinds whose work runs on a thread of its own, which a cancel stops at its
# next recorded step: the canceller waits for it (answer_cancel), then puts back.
STOP_ON_CANCEL = set()


def record_phase(operation_id, phase, progress, message, owner=None, expect_worker=None, expect_phase=None, **ref_updates):
    """Persist synchronous maintenance progress before irreversible steps.

    owner: the replica writing. A job that names another worker has been
    carried on elsewhere, so this replica's progress - and the send that
    follows it - is refused rather than run twice. expect_worker and
    expect_phase guard a replica taking a job over: only while it still names
    the worker that went, and is still in one of the phases expect_phase."""
    with _lock:
        items = _read()
        item = next(i for i in items if i["id"] == operation_id)
        worker = (item.get("ref") or {}).get("worker")
        if owner and worker and worker != owner:
            raise Superseded(f"{worker} carries this job on now")
        if expect_worker is not None and worker != expect_worker:
            raise Superseded(f"{worker} carries this job on now")
        if expect_phase is not None and (item.get("ref") or {}).get("phase") not in expect_phase:
            raise Superseded("this job has gone past the step it was taken over at")
        if item.get("status") in TERMINAL or (POWER_RECEIPTS.protected(item.get("kind"), item.get("ref") or {}) and item.get("status") == CANCELLING):
            raise ValueError("This maintenance job has ended, so no further actions are taken")
        if item.get("status") == CANCELLING and item.get("kind") in STOP_ON_CANCEL:
            raise CancelAsked("This job is being cancelled, so it takes no further step")
        item["ref"].update(ref_updates, phase=phase, phase_at=time.time())
        _finish(item, "failed" if phase == "failed" else "running", progress, message)
        _write(items)
        return _public(item)


def answer_cancel(operation_id, **ref_updates):
    """A job's worker, stopped by its cancel (CancelAsked): what it did is kept
    on the job, and the canceller waiting for it goes on. False when the job is
    no longer being cancelled."""
    with _lock:
        items = _read()
        item = next(i for i in items if i["id"] == operation_id)
        if item.get("status") != CANCELLING:
            return False
        item["ref"].update(ref_updates, worker_stopped=time.time())
        _write(items)
        return True


def dispatch_guard():
    """Serialize journaled synchronous dispatch with resolvers and cancellation."""
    return _lock


# Kinds whose failed job a person may check again and so settle or carry on
# (a disk allocation's recheck and finish, Longhorn runtime maintenance's
# check of its saved state): their requests save with checkpoint(item, recovery).
RECOVERABLE = set()


def ended_refusal(stored, recovery=None):
    """Why a save of the job stored now is refused, or "": an ended job takes
    no further actions, except a person's recovery of a failed job of a
    RECOVERABLE kind that still has something to settle (#1748)."""
    if stored["status"] not in TERMINAL and stored["status"] != CANCELLING:
        return ""
    if recovery and stored["status"] == "failed" and stored.get("kind") in RECOVERABLE \
            and not STORAGE_CONFLICTS.settled(stored) and not stored.get("cancel_request"):
        return ""
    return "This job has ended, so no further actions are taken"


def _recovered(item, stored, recovery):
    """item, a failed job a person has checked again: who did it and the
    outcome are noted in its Log, and it is open again unless the outcome ended it."""
    note = f"{recovery.get('why') or 'Checked again'} by {recovery.get('by') or 'an administrator'}"
    _note(item, stored["status"], stored.get("progress", 0), note)
    _note(item, item["status"], item.get("progress", 0), item.get("message"))
    item.update(updated_at=_now(), finished_at=_now() if item["status"] in TERMINAL else "")


def checkpoint(item, recovery=None):
    """Durably save a resolver's intent before its single upstream write.

    Resolvers run under the shared operations lock. Re-read disk so earlier
    checkpoints survive even if a later resolver or final history write fails.
    recovery ({"by", "why"}): a person's request recovering a failed job of a
    RECOVERABLE kind, which may save it although it has ended (ended_refusal).
    """
    with _lock:
        items = _read()
        index = next(i for i, row in enumerate(items) if row["id"] == item["id"])
        refused = ended_refusal(items[index], recovery)
        if refused:
            raise ValueError(refused)
        if items[index]["status"] in TERMINAL:
            _recovered(item, items[index], recovery)
        # A resolver outside the store lock (list_operations): refuse, before its
        # upstream write, if someone else changed the job since its step began;
        # its own earlier checkpoints are its own change, not someone else's.
        bases = getattr(_resolving, "bases", {})
        if item["id"] in bases and not _same(items[index], bases[item["id"]]):
            raise Superseded("This job changed while its step ran. The step runs again in the next round.")
        saved = _keep_request(json.loads(json.dumps(item)), items[index])
        items[index] = saved
        _write(items)
    if item["id"] in bases:
        bases[item["id"]] = json.loads(json.dumps(saved))


def _public(item):
    out = {key: value for key, value in item.items()
           if key not in ("ref", "cancel_started", "previous_status", "history", "_legacy_store", "cancel_request", "cancel_record",
                          CADENCE.KEY, ERRORS.KEY)}
    if "message" in out:            # one saved before messages were made plain, or written directly
        out["message"] = plain_message(out["message"])
    # Every job still going can be cancelled unless its kind refuses (the same
    # refusals _plan_for gives; they read only the job). What cancelling does
    # is asked for separately, as it reads Kubernetes and the tray is polled often.
    out["cancellable"] = item.get("status") not in TERMINAL and (
        item.get("status") != CANCELLING or _cancel_stale(item))
    if item.get("ref", {}).get("cdi_cleanup") and item.get("kind") not in CDI_CANCELLABLE:
        out["cancellable"] = False
    block = CANCEL_BLOCKS.get(item.get("kind"))
    if block and block(item):
        out["cancellable"] = False
    if item.get("cancel_request"):
        out.update(cancellable=False, message="Cancel requested. It takes effect when the current step ends.")
    out["cleanable"] = _cleanable(item)
    out["dismissible"] = _dismissible(item)
    check = RESUMABLE.get(item.get("kind"))
    if item.get("status") == "failed" and check:
        try:
            out["resumable"] = not check(item)
        except Exception:
            out["resumable"] = False
    fields = VIEWS.get(item.get("kind"))
    if fields:
        fields(item, out)
    if item.get("kind") in STORAGE_CONFLICTS.HOST_GONE_KINDS:
        # Its host may have been removed: a person can review ending it (homestead_host_gone).
        out["host_gone_endable"] = STORAGE_CONFLICTS.unresolved(item)
    return out


def _view_disk_v2(item, out):
    out["disk_v2_preparation"] = True
    out["cancellable"] = out["cancellable"] and item.get("ref", {}).get("phase") in ("evacuating", "awaiting-erase", "cancelled")
    out["cleanable"] = False


def _view_k3s_cluster(item, out):
    out["tracking_only"] = True
    if item.get("ref", {}).get("dispatch_protocol") == 2:
        out["cancellable"] = out["cleanable"] = False
        out["mutation_recovery"] = bool(item.get("ref", {}).get("retain_resources"))
        out["batch_name"] = item["ref"]["name"]
    if item.get("ref", {}).get("retain_resources") and item["ref"].get("phase") == "provisioning":
        out["cancellable"] = False  # synchronous dispatch may still be in flight


def _view_auto_update(item, out):
    ref = item.get("ref") or {}
    out["auto_update"] = {"namespace": ref.get("namespace", ""), "name": ref.get("name", ""),
                          "phase": ref.get("phase", ""), "snapshots": ref.get("snapshots") or [],
                          # What it was to install and when its window closes: a cancelled one is not
                          # started again in that window (homestead_autoupdate.pick, #1716).
                          "offered": ref.get("offered") or [], "window_closes": ref.get("window_closes") or 0}
    if ref.get("refused"):
        out["auto_update"]["refused"] = True


def _view_node_power(item, out):
    ref = item.get("ref") or {}
    out["power"] = {"phase": ref.get("phase", ""), "action": ref.get("action", ""), "node": ref.get("node", ""),
                    "direct": bool(ref.get("planned_outage") or ref.get("forced")),
                    "planned_outage": bool(ref.get("planned_outage")),
                    "handoff": bool(ref.get("handoff") and ref.get("helper_uid")),
                    "failed_phase": ref.get("failed_phase", ""),
                    # Apps and VMs stopped to wait for the host, or VMs moved first.
                    "holds": bool(ref.get("held")) or any(
                        choice == "wait" or (choice == "move" and key.startswith("VirtualMachine/"))
                        for key, choice in (ref.get("choices") or {}).items()),
                    "held": len(ref.get("held") or []),
                    "waiting": bool(ref.get("held")) and ref.get("restored") is None,
                    "restored": ref.get("restored")}


def _view_set_restart(item, out):
    ref = item.get("ref") or {}
    out["cancellable"] = False  # the delete is done when the job starts
    out["set_restart"] = {"node": ref.get("node", ""), "set": ref.get("name", ""),
                          "started_by": ref.get("started_by", ""), "stage": ref.get("stage", "")}


def _view_vm_power(item, out):
    out["cancellable"] = out["cancellable"] and item.get("ref", {}).get("phase") in ("prepared", "accepted")
    out["power_recovery"] = item.get("status") not in TERMINAL and item.get("ref", {}).get("phase") in ("uncertain", "dispatching")


def _view_mutation(item, out):
    out["cancellable"] = False  # a configuration write cannot be undone by forgetting its job
    out["mutation_recovery"] = bool(item.get("ref", {}).get("retain_resources"))


def _view_not_cancellable(item, out):
    out["cancellable"] = out["cleanable"] = False


def _view_self_data_prepare(item, out):
    from homestead_self_data_prepare import can_archive
    out["cancellable"] = out["cleanable"] = False
    out["preparation_archivable"] = can_archive(item)


def _view_rename(item, out):
    out["tracking_only"] = True
    out["rename_recovery"] = True


def _view_copy(item, out):
    out["tracking_only"] = True
    out["copy_recovery"] = True


def _view_reclass(item, out):
    if "storage_protocol" in item.get("ref", {}):
        ref = item["ref"]
        supported = ref["storage_protocol"] == 1 or (ref["storage_protocol"] == 2 and bool(ref.get("recovery_targets")))
        out.update(cancellable=False, cleanable=False, resumable=False,
                   storage_recovery=supported and ref.get("handoff_phase") not in ("done", "rolled-back"))


# What each kind adds to the shared part of the tray's view: kind ->
# function(item, out), run last, after "resumable" is set. These were branches
# of _public; they move to the modules that own each kind later (#622).
VIEWS = {
    "image-queue": IMAGE_QUEUE.view,
    "disk-v2-convert": _view_disk_v2,
    "k3s-cluster": _view_k3s_cluster,
    "auto-update": _view_auto_update,
    "node-power": _view_node_power,
    "set-restart": _view_set_restart,
    "vm-power": _view_vm_power,
    "vm-create": _view_mutation,
    "vm-edit": _view_mutation,
    "import-create": _view_mutation,
    "self-data-prepare": _view_self_data_prepare,
    "host-console": _view_not_cancellable,
    "cluster-shutdown": _view_not_cancellable,
    "longhorn-v2-prepare": _view_not_cancellable,
    "volume-rename": _view_not_cancellable,
    "workload-rename": _view_rename,
    "workload-copy": _view_copy,
    "restructure": _view_copy,
    "reclass": _view_reclass,
}


def _receipt_needed(item):
    if item.get("kind") == "self-data-handoff":
        return True  # Keep the source dispatch identity even after completion.
    if item.get("kind") == "self-data-prepare" and item.get("ref", {}).get("prepared"):
        return True  # The final move and later cleanup still need these exact identities.
    if not POWER_RECEIPTS.protected(item.get("kind"), item.get("ref") or {}):
        return False
    ref = item.get("ref") or {}
    if item.get("kind") == "import-create" and item.get("status") == "succeeded" and ref.get("job_uid") and not ref.get("helper_removed"):
        return True  # completed helper cleanup still needs its exact receipt
    return bool(ref.get("retain_resources") or float(ref.get("review_expires") or 0) >= time.time())


def _recovery_needed(item):
    if STORAGE_CONFLICTS.cancelled_and_put_back(item):
        return False
    if item.get("status") in TERMINAL and STORAGE_CONFLICTS.unresolved(item):
        return True
    if item.get("tracking_stopped"):
        return False
    if item.get("cleaned") and not item.get("ref", {}).get("retain_resources"):
        return False  # completed cleanup recorded by a previous release
    return item.get("status") in ("failed", "cancelled") and bool(
        item.get("ref", {}).get("retain_resources") or item.get("kind") == "k3s-cluster")


# Each step a job has said, kept with it: what the Log view shows for any job,
# whatever it is, and all a job that runs no pod of its own has to show.
HISTORY_KEEP = 40


def _note(item, status, progress, message, limit=240):
    message = plain_message(_said(item, message))
    history = item.setdefault("history", [])
    said = next((step for step in reversed(history) if not step.get("output")), None)   # output noted since is no new step
    if said and (said.get("m"), said.get("s")) == (message, status):
        return
    history.append({"t": _now(), "s": status, "p": progress, "m": str(message or "")[:limit]})
    del history[:-HISTORY_KEEP]


def note_output(item, lines):
    """Lines the work of a job printed (a pod's or a host's), as steps of its
    Log marked "output", each made plain and noted once. Its message stays a
    sentence of Homestead's own that says where they are: what a host or pod
    printed goes to the Log, not to the message. Returns whether any line was new."""
    history = item.setdefault("history", [])
    seen = {step.get("m") for step in history if isinstance(step, dict)}
    added = False
    for line in output_lines(lines):
        text = plain_message(line)[:240]
        if text and text not in seen:
            history.append({"t": _now(), "s": item.get("status") or "running", "p": item.get("progress", 0),
                            "m": text, "output": True})
            seen.add(text)
            added = True
    del history[:-HISTORY_KEEP]
    return added


def _finish(item, status, progress, message):
    message = plain_message(_said(item, message))
    changed = (item.get("status"), item.get("progress"), item.get("message")) != (
        status, progress, message)
    item.update(status=status, progress=max(0, min(100, int(progress or 0))), message=message)
    _note(item, item["status"], item["progress"], item["message"])
    if status in TERMINAL and not item.get("finished_at"):
        item["finished_at"] = _now()
        changed = True
    if changed:
        item["updated_at"] = _now()
    return changed


def _mb(size):
    size = int(size or 0)
    return f"{size / 1024 ** 3:.1f} GiB" if size >= 1024 ** 3 else f"{max(1, round(size / 1024 ** 2))} MiB"


def _elapsed(seconds):
    seconds = max(0, int(seconds or 0))
    return f"{seconds}s" if seconds < 60 else f"{seconds // 60}m {seconds % 60:02d}s"


def _deployment(item):
    ref = item["ref"]
    state = deployment_progress(ref["namespace"], ref["name"])
    return rollout_status(state)


def rollout_status(state):
    desired = max(0, int(state.get("desired", 0) or 0))
    ready = max(0, int(state.get("ready", 0) or 0))
    progress = 100 if state.get("phase") == "ready" else (
        min(95, round(ready / desired * 90)) if desired else 10)
    if state.get("phase") == "failed":
        return "failed", progress, "; ".join(state.get("problems") or []) or "Rollout failed"
    if state.get("phase") == "ready":
        return "succeeded", 100, f"{ready}/{desired} replicas ready"
    # "0/1 replicas ready" for four minutes says nothing; a big image being
    # fetched says everything. Kubernetes reports no percentage for a pull, so
    # this reports what it does know: the image, the node and how long.
    pull = state.get("pull") or {}
    if pull.get("state") == "pulling":
        where = f" on {pull['node']}" if pull.get("node") else ""
        if pull.get("total_bytes"):
            # containerd's own count of what it has fetched, against the
            # registry's sizes: the pull is most of a first start.
            pct = int(pull.get("percent") or 0)
            return "running", max(progress, min(90, 5 + pct * 85 // 100)), (
                f"Pulling image{where} · {pct}% of {_mb(pull['total_bytes'])} · {_elapsed(pull.get('seconds'))} so far")
        return "running", progress, f"Pulling image{where} · {_elapsed(pull.get('seconds'))} so far"
    if pull.get("state") == "pulled" and ready < desired:
        took = f" in {pull['took']}" if pull.get("took") else ""
        return "running", progress, f"Image downloaded{took}. Starting the container."
    # "1/1 replicas ready" read as done while that ready pod was the old one
    # and the new one could not attach its volume: say what the new one waits for.
    waiting = next((pod for pod in state.get("pods") or [] if pod.get("blocked")), None)
    if waiting:
        where = f" on {waiting['node']}" if waiting.get("node") else ""
        return "running", min(progress, 90), f"New pod waiting{where}: {waiting['blocked']}"[:400]
    return "running", progress, f"{ready}/{desired} replicas ready"


def _prepull(item):
    import homestead_image_cache as IMAGES  # imports this module, by way of homestead_imports
    return IMAGES.pull_progress(kget, item["ref"])


def _job(item):
    ref = item["ref"]
    job = kget(f"/apis/batch/v1/namespaces/{ref['namespace']}/jobs/{ref['name']}")
    status = job.get("status", {}) or {}
    failed = int(status.get("failed", 0) or 0)
    succeeded = int(status.get("succeeded", 0) or 0)
    active = int(status.get("active", 0) or 0)
    for condition in status.get("conditions", []) or []:
        if condition.get("type") == "Failed" and condition.get("status") == "True":
            return "failed", 100, condition.get("message") or condition.get("reason") or "Job failed"
    if succeeded:
        return "succeeded", 100, "Transfer complete"
    if failed and not active:
        return "failed", 100, "Transfer failed"
    return "running", 20 if active else 5, "Copying data" if active else "Waiting for transfer pod"


def _migration(item):
    ref = item["ref"]
    obj = kget(f"/apis/kubevirt.io/v1/namespaces/{ref['namespace']}/virtualmachineinstancemigrations/{ref['name']}")
    phase = (obj.get("status", {}) or {}).get("phase", "")
    if phase == "Succeeded":
        return "succeeded", 100, "Virtual machine migration complete"
    if phase in ("Failed", "Cancelled"):
        return "failed" if phase == "Failed" else "cancelled", 100, f"Migration {phase.lower()}"
    progress = 60 if phase in ("Running", "TargetReady") else 10
    return "running", progress, f"Migration {phase.lower() or 'pending'}"


def _vm_disk_import(item):
    ref = item["ref"]
    work = ref.get("cdi_cleanup")
    if work:
        if ref.get("phase") == "creating":
            ref.update(phase="cleanup", cleanup_outcome="failed",
                       cleanup_detail="Import setup was interrupted")
        if ref.get("phase") == "cleanup":
            return CDI_CLEANUP.finish(item, kget, cdi_send, checkpoint)
        hold = CDI_CLEANUP.track(item, kget, checkpoint)
        if hold:
            return hold
    path = f"/apis/cdi.kubevirt.io/v1beta1/namespaces/{ref['namespace']}/datavolumes/{ref['name']}"
    obj = CDI_CLEANUP.RESOURCES.optional(kget, path) if work else kget(path)
    if obj is None:
        ref.update(phase="cleanup", cleanup_outcome="failed", cleanup_detail="Import disk was removed before completion")
        return CDI_CLEANUP.finish(item, kget, cdi_send, checkpoint)
    status = obj.get("status", {}) or {}
    phase = str(status.get("phase", "Pending") or "Pending")
    raw_progress = str(status.get("progress", "") or "").rstrip("%")
    try:
        progress = max(0, min(99, round(float(raw_progress))))
    except ValueError:
        progress = 5 if phase in ("Pending", "ImportScheduled") else 15
    failed_phases = {"Failed", "Error", "Unknown"}
    conditions = status.get("conditions", []) or []
    detail = next((condition.get("message") or condition.get("reason")
                   for condition in reversed(conditions)
                   if condition.get("status") == "False" and
                   (condition.get("message") or condition.get("reason"))), "")
    if phase == "Succeeded":
        if work:
            ref.update(phase="cleanup", cleanup_outcome="succeeded",
                       cleanup_detail="Disk image imported and PVC is ready")
            return CDI_CLEANUP.finish(item, kget, cdi_send, checkpoint)
        return "succeeded", 100, "Disk image imported and PVC is ready"
    if phase in failed_phases:
        if work:
            ref.update(phase="cleanup", cleanup_outcome="failed", cleanup_detail=detail or f"CDI import {phase.lower()}")
            return CDI_CLEANUP.finish(item, kget, cdi_send, checkpoint)
        return "failed", progress, detail or f"CDI import {phase.lower()}"
    if phase == "WaitForFirstConsumer":
        return "running", progress, "Waiting for a VM to request this disk"
    message = {
        "Pending": "Preparing the CDI import",
        "ImportScheduled": "Importer pod scheduled",
        "ImportInProgress": "Downloading and converting the disk image",
        "Paused": "CDI import paused",
    }.get(phase, f"CDI import {phase.lower()}")
    return "running", progress, message


# A backup Longhorn has not started (no state yet, Pending, or in progress at
# 0 %) is marked as needing attention after this long with no progress: a
# queue behind Longhorn's concurrent-backup limit fits, and a stuck one is seen
# the same day. It keeps running, and so its guards and its Cancel.
BACKUP_START_LIMIT = 12 * 3600
_NOT_STARTED = ("", "pending", "inprogress")
# What Longhorn's Backup status shows of an upload in motion. progress is a
# whole percent, so a large first backup can sit at 0 for a long time; the
# sizes are counted too in case Longhorn fills them in as it goes.
_MOVING = ("progress", "newlyUploadDataSize", "reUploadedDataSize")
_clock = time.time   # a seam for the tests


def _backup_waited(ref, seen):
    """How long this backup has waited with no sign of movement, counting only
    the time the jobs loop was looking. A gap in looking (Homestead down, the
    clock stepped) pauses the wait: it says nothing about Longhorn, and a
    Homestead that restarts often must still reach the limit. The look is
    folded in at most once per LAST_EVERY, so the job is not written every round."""
    now = _clock()
    wait = ref.get("backup_wait") if isinstance(ref.get("backup_wait"), dict) else {}
    watched, last = wait.get("watched"), wait.get("last")
    if wait.get("seen") != seen or not isinstance(watched, (int, float)) or not isinstance(last, (int, float)):
        watched, last = 0, now
    elif last > now or now - last > ERRORS.GAP:
        last = now
    elif now - last >= ERRORS.LAST_EVERY:
        watched, last = watched + now - last, now
    ref["backup_wait"] = {"watched": watched, "last": last, "seen": seen}
    return watched + (now - last)


def _backup_not_started(ref, state, progress, status):
    """The needs-attention answer for a backup that has not moved in time, or
    None. It stays running: a backup may still be reading its snapshot, and
    Cancel (homestead_cancel.backup_cancel) is the reviewed way to remove the
    waiting Backup and its snapshot. Nothing is written to Longhorn here."""
    if state not in _NOT_STARTED or (state == "inprogress" and progress > 0):
        ref.pop("backup_wait", None)
        return None
    seen = [state, *(str(status.get(key, "") or "") for key in _MOVING)]
    if _backup_waited(ref, seen) < BACKUP_START_LIMIT:
        return None
    messages = status.get("messages") if isinstance(status.get("messages"), dict) else {}
    said = ". ".join(" ".join(str(text).split()).rstrip(".") for text in messages.values() if str(text).strip())[:240]
    cause = (f"Longhorn says: {said.rstrip('.')}." if said else
             "Longhorn gives no reason. This happens when the volume cannot be attached for the backup.")
    return ("running", progress,
            f"Needs attention: the backup has made no progress for {BACKUP_START_LIMIT // 3600} hours. {cause} "
            "The job stays open because Longhorn may still start the backup and read its snapshot. "
            "Cancel removes the waiting backup and its snapshot. Back up again once the cause has cleared.")


def _backup(item):
    ref = item["ref"]
    obj = kget(f"/apis/longhorn.io/v1beta2/namespaces/{ref['namespace']}/backups/{ref['name']}")
    status = obj.get("status", {}) or {}
    state = str(status.get("state", "") or "").lower()
    progress = int(status.get("progress", 0) or 0)
    # "Back up now"'s local snapshot is not needed once the backup is on the
    # target, nor once it failed (no restore point either), and keeps its
    # delta on every replica: the leader's helper sweep removes it once no
    # job uses it or its volume. A job from before names none.
    ended = state in ("completed", "error", "failed", "unknown")
    if ended and ref.get("snapshot") and ref.get("snapshot_uid") and "snapshot_pending" not in ref:
        ref["snapshot_pending"] = True
    if state == "completed":
        return "succeeded", 100, "Backup complete"
    if state in ("error", "failed", "unknown"):
        return "failed", progress, status.get("error") or f"Longhorn reports this backup as {state} and gave no detail"
    return _backup_not_started(ref, state, progress, status) or ("running", progress, f"Backup {state or 'pending'}")


def _volume_restore(item):
    ref = item["ref"]
    namespace, name = ref["namespace"], ref["name"]
    pvc = KUBE.get_optional(f"/api/v1/namespaces/{namespace}/persistentvolumeclaims/{name}", read=kget)
    if pvc is None:
        return "failed", 0, "The destination PVC no longer exists"
    pvc_status = pvc.get("status", {}) or {}
    phase = str(pvc_status.get("phase", "Pending") or "Pending")
    if phase == "Lost":
        return "failed", 10, "Kubernetes reports the restored PVC as lost"
    pv_name = (pvc.get("spec", {}) or {}).get("volumeName", "")
    if not pv_name:
        return "running", 8, "Provisioning the destination PVC"
    pv = KUBE.get_optional(f"/api/v1/persistentvolumes/{pv_name}", read=kget)
    if pv is None:
        return "running", 12, "Waiting for the restored persistent volume"
    csi = (pv.get("spec", {}) or {}).get("csi", {}) or {}
    volume_name = csi.get("volumeHandle", "")
    if not volume_name:
        return "failed", 12, "The provisioned PV is not a Longhorn CSI volume"
    volume = KUBE.get_optional(
        f"/apis/longhorn.io/v1beta2/namespaces/longhorn-system/volumes/{volume_name}", read=kget)
    if volume is None:
        return "running", 16, "Waiting for Longhorn to create the volume"
    status = volume.get("status", {}) or {}
    # Longhorn restores onto the copies it could place and adds the rest later:
    # not every copy placed fails the job only when no copy was placed at all.
    unplaced = next(((c.get("message") or c.get("reason") or "Longhorn cannot schedule the restored volume")
                     for c in status.get("conditions", []) or []
                     if c.get("type") == "Scheduled" and c.get("status") == "False"), "")
    robustness = str(status.get("robustness", "") or "").lower()
    if robustness == "faulted":
        return "failed", 20, "The restored Longhorn volume is faulted"

    selector = urllib.parse.quote(f"longhornvolume={volume_name}", safe="")
    engines = kget(
        "/apis/longhorn.io/v1beta2/namespaces/longhorn-system/engines"
        f"?labelSelector={selector}").get("items", [])
    restore_rows = []
    restored_backups = []
    for engine in engines:
        engine_status = engine.get("status", {}) or {}
        restored_backups.append(str(engine_status.get("lastRestoredBackup", "") or ""))
        restore_rows.extend((engine_status.get("restoreStatus", {}) or {}).values())
    errors = [str(row.get("error")) for row in restore_rows if row.get("error")]
    if errors:
        return "failed", min([int(row.get("progress", 0) or 0) for row in restore_rows] or [20]), errors[0]
    # Read once, and only when a decision below needs them; None: not read.
    replicas = (_volume_replicas(volume_name)
                if (unplaced and not restore_rows) or robustness == "degraded" else None)
    # Longhorn sets restoreInitiated before it works out Scheduled, so only the
    # copies tell "none placed" (fail now) from "some placed" (follow the
    # restore). Unread, the job waits rather than fail on a guess.
    if unplaced and not restore_rows and replicas is not None and not any(
            (r.get("spec") or {}).get("nodeID") and not (r.get("spec") or {}).get("failedAt") for r in replicas):
        return "failed", 18, unplaced
    restoring = any(bool(row.get("isRestoring")) for row in restore_rows)
    progresses = [int(row.get("progress", 0) or 0) for row in restore_rows]
    restore_progress = min(progresses) if progresses else 0
    operation_progress = min(92, 20 + (restore_progress * 70 + 50) // 100)
    restored = bool(restore_rows) and all(
        not row.get("isRestoring") and (
            int(row.get("progress", 0) or 0) >= 100 or row.get("lastRestored") or
            str(row.get("state", "")).lower() in ("complete", "completed"))
        for row in restore_rows)
    restored = restored or (
        bool(status.get("restoreInitiated")) and not bool(status.get("restoreRequired")) and
        any(restored_backups))
    # Longhorn clears transient engine restore details after detachment, and a
    # later attach does not bring them back. Its volume controller clears
    # restoreRequired only after finishing the restore of spec.fromBackup.
    source_backup = urllib.parse.parse_qs(urllib.parse.urlsplit(
        str((volume.get("spec", {}) or {}).get("fromBackup", "") or "")).query).get("backup", [])
    completed = (
        status.get("restoreInitiated") is True and status.get("restoreRequired") is False and
        bool(ref.get("backup")) and source_backup == [ref["backup"]] and not restoring)
    restored = restored or completed
    if (completed and phase == "Bound" and status.get("state") == "detached" and
            robustness == "unknown"):
        return "succeeded", 100, f"Restored PVC {namespace}/{name} is bound. Longhorn completed the restore"
    if restored and phase == "Bound" and robustness == "healthy":
        return "succeeded", 100, f"Restored PVC {namespace}/{name} is bound and healthy"
    if completed and phase == "Bound" and robustness == "degraded":
        # Finished is what Longhorn says: the missing copies are Longhorn's to add,
        # and the volume shows as degraded until it has.
        return "succeeded", 100, f"Restored PVC {namespace}/{name} is bound.{_copies_so_far(volume, replicas)}"
    why = f". Longhorn has not placed all volume copies yet: {unplaced[:200]}" if unplaced else ""
    if restoring or restore_progress:
        return "running", operation_progress, f"Restoring backup data · {restore_progress}%{why}"
    if restored:
        return "running", 96, f"Data restored. Waiting for {robustness or 'healthy'} volume copies{why or '.'}"
    if status.get("restoreInitiated"):
        return "running", 20, f"Longhorn initialized the backup restore{why}"
    return "running", 18, f"Waiting for Longhorn restore engines{why}"


def _volume_replicas(volume_name):
    """Longhorn's replicas (copies) of a volume, or None when they cannot be read."""
    selector = urllib.parse.quote(f"longhornvolume={volume_name}", safe="")
    try:
        return kget("/apis/longhorn.io/v1beta2/namespaces/longhorn-system/replicas"
                    f"?labelSelector={selector}").get("items", [])
    except Exception:
        return None


def _copies_so_far(volume, replicas):
    """What a restore that ended degraded says about its copies, from the same
    read of the replicas the job decided on."""
    rest = " Longhorn adds the rest when a host can take them."
    wanted = int((volume.get("spec") or {}).get("numberOfReplicas") or 0)
    if replicas is None or not wanted:
        return " Not every volume copy is placed yet." + rest
    healthy = sum(1 for r in replicas if (r.get("spec") or {}).get("healthyAt")
                  and not (r.get("spec") or {}).get("failedAt")
                  and (r.get("status") or {}).get("currentState") == "running")
    if healthy >= wanted:
        return ""   # Longhorn finished the last copy since the volume was read
    if not healthy:
        return " Not every volume copy is placed yet." + rest
    return f" {healthy} of {wanted} volume copies {'is' if healthy == 1 else 'are'} ready so far." + rest


def _image_cleanup(item):
    ref = item["ref"]
    pods = [kget(f"/api/v1/namespaces/{ref['namespace']}/pods/{name}")
            for name in ref.get("pods", [])]
    complete = 0
    for pod in pods:
        status = pod.get("status", {}) or {}
        phase = status.get("phase", "Pending")
        states = [row.get("state", {}) for row in status.get("containerStatuses", []) or []]
        failed = next((state.get("terminated") for state in states
                       if (state.get("terminated") or {}).get("exitCode", 0) != 0), None)
        if status.get("reason") == "DeadlineExceeded":
            # Killed at its deadline: its own last words are not why it stopped.
            limit = int((pod.get("spec") or {}).get("activeDeadlineSeconds") or 0)
            return "failed", round(complete / max(1, len(pods)) * 100), (
                f"The removal took longer than {max(1, limit // 60)} minutes and was stopped")
        if phase == "Failed" or failed:
            detail = (failed or {}).get("message") or (failed or {}).get("reason") or status.get("message")
            return "failed", round(complete / max(1, len(pods)) * 100), detail or "Image cleanup failed"
        if phase == "Succeeded":
            complete += 1
    if pods and complete == len(pods):
        return "succeeded", 100, f"Image removed from {complete}/{len(pods)} nodes"
    progress = round(complete / max(1, len(pods)) * 90)
    return "running", progress, f"Image removed from {complete}/{len(pods)} nodes"


def _volume_delete(item):
    ref = item["ref"]
    pvc = None if ref.get("orphan") else KUBE.get_optional(
        f"/api/v1/namespaces/{ref['namespace']}/persistentvolumeclaims/{ref['name']}", read=kget)
    if pvc is not None:
        deleting = bool((pvc.get("metadata", {}) or {}).get("deletionTimestamp"))
        return "running", 35 if deleting else 15, (
            "Waiting for workloads to release the claim" if deleting else "Waiting for PVC deletion")
    if ref.get("action") == "delete_claim":
        return "succeeded", 100, "Volume claim deleted. The data behind it is kept."

    pv = KUBE.get_optional(f"/api/v1/persistentvolumes/{ref['pv']}", read=kget) if ref.get("pv") else None
    if pv is not None:
        return "running", 70, "Volume claim deleted. Removing the persistent volume behind it."
    volume = (KUBE.get_optional(
        f"/apis/longhorn.io/v1beta2/namespaces/longhorn-system/volumes/{ref['volume']}", read=kget)
              if ref.get("volume") else None)
    if volume is not None:
        return "running", 90, "Persistent volume deleted. Longhorn is removing the volume copies."
    return "succeeded", 100, "Claim and backing volume data deleted"


def _smart_test(item):
    if smart_progress is None:
        raise RuntimeError("SMART progress provider is not configured")
    # A self-test runs for hours: smartctl is asked every CADENCE interval (#975).
    return CADENCE.look(item, "smart-test", lambda: smart_progress(item["ref"]))


def _network_service(item):
    ref = item["ref"]
    namespace, name = ref["namespace"], ref["name"]
    service = kget(f"/api/v1/namespaces/{namespace}/services/{name}")
    spec, status = service.get("spec", {}) or {}, service.get("status", {}) or {}
    selector = urllib.parse.quote(f"kubernetes.io/service-name={name}", safe="")
    slices = kget(
        f"/apis/discovery.k8s.io/v1/namespaces/{namespace}/endpointslices"
        f"?labelSelector={selector}").get("items", [])
    ready = sum(1 for row in slices for endpoint in endpoint_rows(row)
                if endpoint.get("conditions", {}).get("ready") is not False and
                not endpoint.get("conditions", {}).get("terminating", False))
    if spec.get("type") == "LoadBalancer":
        addresses = (status.get("loadBalancer", {}) or {}).get("ingress", []) or []
        if not addresses:
            return "running", 55 if ready else 25, f"{ready} ready endpoint{'' if ready == 1 else 's'}. Waiting for kube-vip."
    address = spec.get("clusterIP") or "Service"
    return "succeeded", 100, f"{address} active · {ready} ready endpoint(s)"


def endpoint_rows(endpoint_slice):
    return endpoint_slice.get("endpoints", []) or []


RESOLVERS = {
    "image-queue": IMAGE_QUEUE.resolve,
    "deployment": _deployment,
    "image-update": _deployment,
    "image-rollback": _deployment,
    "image-pull": _prepull,
    "image-cleanup": _image_cleanup,
    "volume-delete": _volume_delete,
    "smart-test": _smart_test,
    "network-service": _network_service,
    "import": _job,
    "vm-disk-import": _vm_disk_import,
    "vm-migration": _migration,
    "backup": _backup,
    "volume-restore": _volume_restore,
}


def _refresh(item):
    if item.get("status") in TERMINAL or item.get("status") == CANCELLING:
        return False
    require_write()  # outside resolver error handling: a hold is not job progress
    resolver = RESOLVERS.get(item.get("kind"))
    if not resolver:
        return _finish(item, "failed", item.get("progress", 0), "Unknown operation type")
    if ERRORS.resting(item):
        return False  # it needs attention: asked again once a minute, not every round
    # A step can move on without its message changing - a new job's name, the
    # next phase - and that has to be written too, or a restart repeats it.
    before = json.dumps(item, sort_keys=True, default=str)
    try:
        # _finish inside: an answer of the wrong shape is this job's error,
        # not one that stops every other job's round.
        changed = _finish(item, *resolver(item))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            # Which object, so a job that stops here says what went missing.
            path = urllib.parse.urlparse(getattr(error, "url", "") or "").path
            parts = [part for part in path.split("/") if part][-2:]
            what = " ".join(parts) if len(parts) == 2 else "the resource it follows"
            return _finish(item, "failed", item.get("progress", 0),
                           f"Kubernetes no longer has {what}")
        return _resolver_failed(item, f"HTTP {error.code}", f"Status temporarily unavailable (HTTP {error.code})",
                                before)
    except Exception as error:
        return _resolver_failed(item, error, f"Status temporarily unavailable: {_said(item, error)}", before)
    ERRORS.clear(item)
    return changed or json.dumps(item, sort_keys=True, default=str) != before


def _resolver_failed(item, error, unavailable, before):
    """Monitoring failures are not operation failures at first: the job stays
    active and the next poll recovers once Kubernetes or the host answers. Past
    its kind's limit (homestead_job_errors) it fails with the last error, or,
    for a kind that moves data or holds a host or an app, keeps its guards and
    says it needs attention."""
    given_up = ERRORS.failed(item, error)
    progress = item.get("progress", 0)
    if given_up is None:
        changed = _finish(item, "running", progress, unavailable)
    elif given_up[0] == "failed":
        changed = _finish(item, "failed", progress, given_up[1])
    else:
        changed = _finish(item, "running", progress, f"{given_up[1]} {_attention_action(item)}")
    return changed or json.dumps(item, sort_keys=True, default=str) != before


def _attention_action(item):
    """What a person can do about a job that needs attention, from its kind's cancel
    refusal (the one _public gives, which reads no Kubernetes; see CANCEL_BLOCKS)."""
    block = CANCEL_BLOCKS.get(item.get("kind"))
    why_not = block(item) if block else ""
    if why_not:
        return f"Fix what the error names. {why_not}"
    if item.get("kind") in CANCELLERS:
        return "Fix what the error names, or cancel it: the cancel review says what cancelling does."
    # _plan_for's default for a kind with no canceller (FOLLOW_ONLY).
    return ("Fix what the error names, or stop following it with Cancel. What it has already started "
            "carries on, and steps Homestead had still to take are not taken.")


def _archived_preparation(item):
    ref = item.get("ref") or {}
    return (item.get("kind") == "self-data-prepare" and item.get("status") == "succeeded" and
            ref.get("preparation_archived") is True and bool(ref.get("prepared")) and ref.get("retain_resources") is False)


def _settled_data_move(item):
    # The completion reconciler releases this hold only after verified startup
    # or recovery. A terminal status alone is not permission to hide the job.
    return (item.get("kind") == "self-data-handoff" and
            item.get("status") in ("succeeded", "cancelled") and
            item.get("ref", {}).get("retain_resources") is False)


def _history_hidden(item):
    # A saved, unapproved preview is only a draft. It can expire without ever starting a job.
    if item.get("kind") == "combination-move" and not item.get("ref", {}).get("approved"):
        return True
    return _archived_preparation(item) or (
        _settled_data_move(item) and bool(item.get("history_dismissed_at")))


def _dismissible(item):
    return (_settled_data_move(item) or
            (item.get("status") in TERMINAL and not _receipt_needed(item) and not _recovery_needed(item)))


def _hide_data_move(item):
    # Keep the full dispatch identity, log and audit in their original store.
    # Receipt protection still prevents pruning; clearing never releases holds.
    item.setdefault("history_dismissed_at", _now())


def _visible_jobs(items):
    pending = _pending_move_updates(items)
    listed = [_public(item) for item in items if not _history_hidden(item)]
    for job in listed:
        if job.get("id") in pending:
            job["dismissible"] = False
    return listed


def snapshot():
    """Inspect atomic saved files without creating locks or advancing jobs,
    newest first. GET /api/operations and every request read this (#622).

    This is a display snapshot, not a mutation authorization. The two journals
    are not a transaction; inconsistent/unavailable reads remain an error.
    """
    items = sorted(_read(), key=lambda item: item.get("started_at", ""), reverse=True)
    return _visible_jobs(items)


# Only the leader advances jobs, in one loop (#622): every ACTIVE_SECONDS while a
# job is active, every IDLE_SECONDS otherwise, or at once when something asks.
ACTIVE_SECONDS, IDLE_SECONDS = 3, 20
# Its heartbeat's interval: health calls the loop late after three of these.
# Longer than IDLE_SECONDS because one host OS step can take 60-90 s.
JOBS_BEAT_EVERY = 60
_wake = threading.Event()


def advance_soon():
    """Ask the jobs loop to run now rather than at its next tick (a job just
    started or changed that should not wait)."""
    _wake.set()


def tick(is_leader, beat=None):
    """One round of the jobs loop: on the leader, run every active job's
    resolver (or start its step, for the kinds resolved outside the store's
    lock), and once a day tidy the locks of jobs that are gone. beat(error=None)
    is told how the round went, so health shows a stalled or failing loop, a
    step that failed, or one that may be hung. Returns how long to wait before
    the next round."""
    if not is_leader():
        return IDLE_SECONDS
    try:
        jobs = list_operations(wait=False)
    except Exception as error:
        print(f"jobs not advanced: {str(error)[:160]}", flush=True)
        if beat:
            beat(error)
        return IDLE_SECONDS
    # Steps run on their own threads (#933): one that raised, or one running
    # so long it may be hung, is told to health here, round by round.
    problem = None
    for _, label, error in STEPS.take_errors():
        print(f"job {label} not advanced: {str(error)[:160]}", flush=True)
        problem = problem or error
    late = STEPS.overdue()
    if late and not problem:
        label, seconds = late[0]
        problem = TimeoutError(f"{label}: its step has run for {seconds // 60} min {seconds % 60} s")
    if beat:
        beat(problem)
    if time.time() - _tidied["at"] >= LOCK_TIDY_EVERY:
        # After the jobs, so a new leader's first round moves them on first.
        try:
            done = tidy_job_locks() is not None
        except Exception as error:
            print(f"job locks not tidied: {str(error)[:160]}", flush=True)
            done = False
        # One that could not run (the volume held, the store busy) is tried
        # again within the hour rather than the next day.
        _tidied["at"] = time.time() - (0 if done else LOCK_TIDY_EVERY - LOCK_TIDY_RETRY)
    return ACTIVE_SECONDS if any(job.get("status") not in TERMINAL for job in jobs) else IDLE_SECONDS


# However often something asks (every disk-page poll from every tab does), a
# round starts at most this often.
MIN_ROUND_SECONDS = 1


def run_jobs(is_leader, stop=None, beat=None):
    """The jobs loop: one thread per process; only the leader's does anything."""
    while not (stop and stop.is_set()):
        began = time.monotonic()
        wait = tick(is_leader, beat)
        _wake.wait(wait)
        rest = MIN_ROUND_SECONDS - (time.monotonic() - began)
        if rest > 0 and stop:
            stop.wait(rest)
        elif rest > 0:
            time.sleep(rest)
        # Cleared after the pause: asks that came during it are answered by
        # the round about to start, not by another one straight after it.
        _wake.clear()
    # A stop waits for the steps in flight, as it waited for its round (#933),
    # but not for ever on one that hung: its job's lock still keeps it its own.
    STEPS.wait(STEPS.OVERDUE_SECONDS)


# A lock file per job that ran outside the store's lock (_job_lock) stays on the
# data volume after its job has gone; once a day the leader removes those over a
# day old whose job is in neither store. This is safe only because everything that
# opens a job's lock (the loop's _resolve_outside and _resume_cancel, and cancel())
# first finds the job in the store and gives up if it is not: a later caller must
# never take _job_lock for a job that is gone, or it could hold a lock file this has
# removed while another replica makes a new one.
LOCK_KEEP_SECONDS = LOCK_TIDY_EVERY = 86400
LOCK_TIDY_RETRY = 3600
_tidied = {"at": 0}


def tidy_job_locks(now=None):
    """Remove the lock files of jobs no longer kept, over LOCK_KEEP_SECONDS old.
    Holds the store's lock, so no job is added or removed meanwhile, and takes
    each file's own lock first (only tries), so a lock in use is never removed.
    Returns how many went, or None if the data volume is held (nothing more is
    removed then; try again later)."""
    try:
        require_write()
    except STORAGE_JOURNAL.Held:
        return None
    try:
        return _tidy_job_locks(time.time() if now is None else now)
    except STORAGE_JOURNAL.Held:
        return None  # the volume became held part-way


def _tidy_job_locks(now):
    folder = os.path.join(DATA_DIR, ".locks")
    removed = 0
    with _lock:
        kept = {f"operations-job-{_job_lock_name(item.get('id'))}" for item in _read()}
        try:
            names = os.listdir(folder)
        except FileNotFoundError:
            return 0
        for file in names:
            name = file[:-len(".lock")]
            if not (name.startswith("operations-job-") and file.endswith(".lock")) or name in kept:
                continue
            path = os.path.join(folder, file)
            try:
                if now - os.path.getmtime(path) < LOCK_KEEP_SECONDS:
                    continue
                with SHARED.SharedLock(name, strict=True, directory=lambda: DATA_DIR, timeout=0):
                    os.remove(path)
                removed += 1
            except (TimeoutError, FileNotFoundError):
                continue
    return removed


# Kinds whose resolvers run outside the job store's lock (#622 step 5): a slow
# host or copy step no longer holds up every start, cancel and save. A resolver
# works on a copy while holding only its own job's lock, and its result is kept
# only if nobody changed the job meanwhile. Every other kind is resolved under
# the store's lock, as before; more kinds move here once their requests that
# change a running job are checked.
# The weekly trim (homestead_weekly_trim) waits up to 60 s on Longhorn per step,
# or up to 260 s for a section of a shared volume's trim on its host.
# A host console job (homestead_host_console) runs a script on its host for up
# to 240 s. It has no canceller or resume: a cancel only stops tracking it, once
# its step has ended. A step whose result is dropped runs the script again,
# which is safe: installing or removing the console twice ends the same way.
# A V2 disk conversion's evacuation look, Longhorn runtime maintenance, a disk
# allocation's inspection and a V2 clean-up's host look each run a host script
# for up to 60-120 s (#1734). Their requests that run a host script on a job
# (prepare, recheck, finish, retirement review, retire) hold only the job's own
# lock across it (job_held) and save with checkpoint(), so a request never runs
# beside the job's step and the store's lock is not held across the script.
# A host-gone end (homestead_host_gone) runs no script and uses job_transaction.
OUTSIDE_LOCK = {"host-os", "host-bond", "host-bridge", "workload-copy", "weekly-trim", "host-console", "restart-prep", "image-queue",
                "disk-v2-convert", "longhorn-runtime", "disk-allocation", "longhorn-v2-cleanup"}
# How long such a request waits for the job's step to end before it says so.
REQUEST_WAIT = 10
STEPPING = "This job is taking a step right now. Try again in a moment."
# Of those, the kinds whose cancel runs at once, as it did while they were
# resolved under the store's lock (it waits for a step in flight, as their
# other requests do), rather than being recorded for the loop to apply.
STEP_THEN_REQUEST = {"disk-v2-convert", "longhorn-runtime", "disk-allocation", "longhorn-v2-cleanup", "image-queue"}
_resolving = threading.local()


def _job_lock_name(operation_id):
    """The part of a job's lock file name that names the job (ids are 24 hex
    digits; anything else is hashed)."""
    return str(operation_id) if re.fullmatch(r"[0-9a-f]{8,64}", str(operation_id)) else \
        f"crc{zlib.crc32(str(operation_id).encode()):08x}"


def _job_lock(operation_id, wait=0):
    """The lock one job's resolver and its cancel share, on every replica. One
    per job, so a slow step holds up only its own job."""
    # The loop and cancel() take it, and only try. A job busy elsewhere (an old leader's
    # step, or a cancel running on any replica) is left for the next round, or refused.
    # A request on a job of STEP_THEN_REQUEST waits up to wait seconds for its step.
    return SHARED.SharedLock(f"operations-job-{_job_lock_name(operation_id)}", strict=True,
                             directory=lambda: DATA_DIR, timeout=wait)


@contextlib.contextmanager
def job_held(operation_id):
    """The job's own lock, and not the store's: for a request that runs a host
    script on a job resolved outside the store's lock (STEP_THEN_REQUEST). It
    never runs beside that job's step or another such request, on any copy,
    and starting or cancelling other jobs does not wait for its host script
    (#1734). It reads the job with stored() and saves it with checkpoint(),
    which takes the store's lock for that write only."""
    lock = _job_lock(operation_id, REQUEST_WAIT)
    try:
        lock.__enter__()
    except TimeoutError:
        raise ValueError(STEPPING) from None
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


@contextlib.contextmanager
def job_transaction(operation_id):
    """transaction(), holding the job's own lock first (in the order its step
    takes them): for a request that changes a job resolved outside the store's
    lock, which must not run beside that job's step on any copy, and that runs
    no host script (job_held is for those)."""
    with job_held(operation_id):
        with transaction() as tx:
            yield tx


def _same(a, b):
    """The same job, apart from a cancel recorded meanwhile: a cancel waits for
    the step in flight rather than dropping its result."""
    a, b = ({k: v for k, v in row.items() if k != "cancel_request"} for row in (a, b))
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


def _keep_request(new, stored):
    """new, carrying the cancel recorded on the stored job (if any)."""
    new.pop("cancel_request", None)
    if stored.get("cancel_request"):
        new["cancel_request"] = stored["cancel_request"]
    return new


def _resolve_outside(operation_id):
    """With only this job's lock held: apply a cancel recorded for it, or run
    its resolver on a copy and save the result before letting go of the lock.
    The result is kept only if nobody changed the job meanwhile (a cancel
    recorded meanwhile is kept with it and applied next round). A job whose
    lock is busy is left for the next round."""
    try:
        with _job_lock(operation_id):
            stored = next((row for row in _read() if row.get("id") == operation_id), None)
            if stored and stored.get("cancel_request"):
                return _apply_cancel(operation_id)
            if not stored or stored.get("status") in TERMINAL or stored.get("status") == CANCELLING:
                return False
            work = copy.deepcopy(stored)
            # The job this step started from, so its checkpoints can tell its own
            # earlier saves from someone else's change. Per thread: a checkpoint
            # made from a helper thread the resolver started finds no base, so
            # the step's own save then looks like someone else's change and its
            # result is dropped (safe; the step runs again next round), so
            # checkpoint only from the resolver's own thread.
            bases = _resolving.__dict__.setdefault("bases", {})
            bases[operation_id] = copy.deepcopy(stored)
            try:
                changed = _refresh(work)
            finally:
                base = bases.pop(operation_id)
            if not changed:
                return False
            with _lock:
                items = _read()
                index = next((i for i, row in enumerate(items) if row.get("id") == operation_id), None)
                if index is None or not _same(items[index], base):
                    return False
                items[index] = _keep_request(work, items[index])
                _write(items)
            # Only after the successful result is durable, outside the jobs
            # store lock. A notification failure must never retry an upgrade.
            if (work["status"] == "succeeded" and work["kind"] in ("combination-move", "platform-upgrade")
                    and not work.get("ref", {}).get("move_id")):
                import homestead_alerts as alerts
                try:
                    alerts.retire_cluster_update()
                except Exception as error:
                    print(f"Could not retire the cluster update notice: {str(error)[:160]}", flush=True)
            return True
    except TimeoutError:
        print(f"job {operation_id} is busy elsewhere; left for the next round", flush=True)
        return False


_HOST_KINDS = {"host-os", "host-bond", "host-bridge", "host-console"}
# Storage jobs on one host's disks; a V2 clean-up spans hosts, so it steps alone.
_ONE_HOST_STORAGE = {"disk-v2-convert", "longhorn-runtime", "disk-allocation"}


def step_claims(item):
    """What a step of this job works on (homestead_job_steps): two jobs whose
    claims meet never step at the same time. A host job claims its host; a
    data move its workload and volumes; the weekly trim every volume. A kind
    not named here claims everything, so it steps alone, as every job did."""
    kind, ref = item.get("kind"), item.get("ref") or {}
    if kind in _HOST_KINDS or kind in _ONE_HOST_STORAGE:
        node = ref.get("node") or (item.get("resource") or {}).get("name")
        return {("host", node)} if node else {("all",)}
    if kind == "workload-copy":
        return {("object", ns, name) for ns, name in _vm_targets(kind, ref)} or {("all",)}
    if kind == "image-queue":
        return {("object", row["ns"], row["name"]) for row in ref.get("items", [])} or {("object", "*")}
    if kind == "longhorn-v2-cleanup":
        # Each host it releases memory on, and Longhorn's V2 setting it may turn off.
        rows = ref.get("nodes") if isinstance(ref.get("nodes"), list) else []
        return {("cluster", "longhorn-v2")} | {("host", row.get("node")) for row in rows if isinstance(row, dict) and row.get("node")}
    if kind in ("weekly-trim", "restart-prep"):
        return {("object", "*")}
    if kind in ("combination-move", "platform-upgrade"):
        return {("cluster", "platform-updates")}
    return {("all",)}


def _cancel_left_behind(item):
    """A job marked cancelling with no recorded cancel to apply, that is not
    waiting for a person: its step looks at whether its canceller still runs."""
    return (item.get("status") == CANCELLING and not item.get("cancel_request")
            and not (item.get("cancel_record") or {}).get("parked"))


def _outside_resolver(item):
    # Platform resolution must take the update-policy lock before the journal
    # lock. Keep its synchronous cancellation under the same per-job lock.
    return item.get("kind") == "platform-upgrade" or item.get("kind") in OUTSIDE_LOCK


def _steppable(item):
    return _cancel_left_behind(item) or (_outside_resolver(item) and bool(item.get("cancel_request") or (
        item.get("status") not in TERMINAL and item.get("status") != CANCELLING)))


def list_operations(wait=True):
    """Advance every active job by running its resolver, and save. Only the
    leader's jobs loop calls this (tick); requests read snapshot().

    The kinds resolved outside the store's lock step on their own threads,
    a few at a time (homestead_job_steps, #933). The loop passes wait=False:
    it starts the steps there is room for and goes on, so one slow step holds
    up no other job; a job still stepping is left until its step ends. With
    wait (the default), every active job takes one step before this returns,
    as before, and a step's error is raised."""
    try:
        require_write()
    except STORAGE_JOURNAL.Held:
        return snapshot()  # inspection stays available without advancing old jobs
    pending = {item["id"]: item for item in _read() if _steppable(item)}
    mine = []   # the steps this call started (wait: their errors are its own)

    def start_steps(prune):
        reserved = set()   # what the jobs waiting this round claim: no later job overtakes them
        for job_id in STEPS.fair(list(pending), prune=prune):
            item = pending[job_id]
            # A cancel run again claims only what its kind's steps do: it ran on a
            # request's thread, beside the other jobs, the first time.
            claims = step_claims(item) if _outside_resolver(item) else set()
            work = _resume_cancel if _cancel_left_behind(item) else _resolve_outside
            step = lambda job_id=job_id, work=work: work(job_id)
            started = STEPS.submit(job_id, claims, step, label=item.get("title") or item.get("kind"),
                                   reserved=reserved)
            if started == "started":
                mine.append(step)
            elif started == "running" and _cancel_left_behind(item):
                # Its re-run is in flight on this very loop, so it takes no look of its own.
                _say_once_long(job_id, "said_slow", lambda match: f"Still cancelling: {_still_running(match)}")
            elif started == "waiting":
                reserved |= claims
            # With wait, a job still in flight from the loop gets its own step after.
            if started == "started" or not wait:
                pending.pop(job_id)
    start_steps(prune=True)
    with _lock:
        items = _read()
        changed = False
        for item in items:
            if not _outside_resolver(item):
                changed = _refresh(item) or changed
        if changed:
            _write(items)
        items.sort(key=lambda item: item.get("started_at", ""), reverse=True)
        listed = _visible_jobs(items)
    if not wait:
        return listed
    while pending:
        STEPS.wait_change()
        start_steps(prune=False)
    STEPS.wait()
    failed = STEPS.take_errors(mine)
    if failed:
        raise failed[0][2]
    return snapshot()


def dismiss_finished():
    """Clear every job that has finished, leaving anything still running.

    One at a time is fine for a stray failure and tedious after a batch of
    twenty. Active jobs are kept regardless: the tray is how you watch them.
    """
    with _lock:
        items = _read()
        keep, removed = [], 0
        pending = _pending_move_updates(items)
        for item in items:
            if item.get("id") in pending or _history_hidden(item) or not _dismissible(item):
                keep.append(item)
                continue
            removed += 1
            if _settled_data_move(item):
                _hide_data_move(item)
                keep.append(item)
        if removed:
            _write(keep)
        visible = [item for item in keep if not _history_hidden(item)]
        protected = sum(item.get("status") in TERMINAL for item in visible)
    return {"ok": True, "dismissed": removed, "remaining": len(visible),
            "detail": (f"Cleared {removed} finished job" + ("" if removed == 1 else "s")
                       if removed else "Nothing finished to clear")
                      + (f". {len(visible) - protected} still running" if len(visible) > protected else "")
                      + (f". {protected} recovery or approval record{' is' if protected == 1 else 's are'} kept" if protected else "")
                      + "."}


# Kinds whose steps are each safe to run again, and which say whether a
# stopped job of theirs can carry on: kind -> function(item) -> reason or "".
RESUMABLE = {}
# Kinds with more to check, or to note, when a job really carries on. Unlike
# RESUMABLE, which the job list asks on every read and so must take no lock, this
# runs only in resume(), under the store's lock: kind -> function(item), which may
# change the item and raises ValueError to refuse.
RESUMING = {}


def resume(operation_id):
    """Carry a failed job on from the step it stopped at."""
    with _lock:
        items = _read()
        match = next((item for item in items if item.get("id") == operation_id), None)
        if not match:
            raise ValueError("operation not found")
        if match.get("kind") == "reclass" and "storage_protocol" in match.get("ref", {}):
            raise ValueError("Review this storage move's retained resources and capacity before continuing")
        check = RESUMABLE.get(match.get("kind"))
        if match.get("status") != "failed" or not check:
            raise ValueError("only a failed job that can carry on can be resumed")
        why_not = check(match)
        if why_not:
            raise ValueError(why_not)
        resuming = RESUMING.get(match.get("kind"))
        if resuming:
            resuming(match)
        match.update(status="running", finished_at="", updated_at=_now(),
                     message="Carrying on from where it stopped")
        _note(match, "running", match.get("progress", 0), match["message"])
        _write(items)
    advance_soon()
    return {"ok": True, "id": operation_id}


def dismiss(operation_id):
    with _lock:
        items = _read()
        match = next((item for item in items if item.get("id") == operation_id), None)
        if not match:
            raise ValueError("operation not found")
        if match.get("status") not in TERMINAL:
            raise ValueError("an active operation cannot be dismissed")
        if operation_id in _pending_move_updates(items):
            raise ValueError("The move to a tested set still needs this update result. Check the move in Jobs.")
        if _settled_data_move(match):
            _hide_data_move(match)
            _write(items)
            return {"ok": True, "id": operation_id}
        if _receipt_needed(match):
            raise ValueError("This power record is still needed for recovery or to stop a repeat. Check its job and wait for the approval to expire.")
        if _recovery_needed(match):
            raise ValueError("This job keeps recovery details for resources it left. Choose Review kept resources before clearing it.")
        items = [item for item in items if item.get("id") != operation_id]
        _write(items)
    return {"ok": True, "id": operation_id}


# What cancelling each kind of job does: kind -> (plan, run).
#
#   plan(item) -> dict saying what a cancel would do, read before anything
#     changes, so the person sees the cost first. Keys, all optional:
#       mode      "rollback" puts things back as they were; "stop" halts it,
#                 keeping what is already done; "forget" cannot stop it and
#                 only stops tracking it here.
#       can       False when it cannot be cancelled at this step (why_not says
#                 why), as in the seconds a volume swap takes.
#       undo      what is put back or removed
#       keeps     what stays as it is, and anything that cannot be undone
#       severity  "high" when the cancel deletes or restarts something
#       confirm   a name that must be typed, when data is deleted
#       needs     the role cancelling needs: "operator" or "admin"
#       options   [{"id", "label", "detail", "default"}] choices for the person
#   run(item, options) -> the message the cancelled job is left with. It may
#     change item["ref"], which is kept. Each step must be safe to run again:
#     a cancel interrupted part-way is asked again from the start.
CANCELLERS = {}
# Kinds with a CDI receipt that may still be cancelled: their canceller
# removes only what carries the receipt's stamp, so a cleanup stopped by a
# safety check is not left with no way out.
CDI_CANCELLABLE = set()
# Kinds whose cancel also tidies up after the job has failed: what a failed
# k3s build made - VMs, disks, addresses - stays until something removes it.
CLEANUPS = set()


def _cleanable(item):
    return (item.get("status") == "failed" and item.get("kind") in CLEANUPS and not item.get("cleaned")
            and not item.get("tracking_stopped")
            # A disk already being taken out of Longhorn cannot be put back.
            and not (item.get("kind") == "disk-retire" and item.get("ref", {}).get("phase") in ("remove", "cleanup"))
            and (item.get("kind") in ("k3s-cluster", "workload-rename", "workload-copy", "restructure") or not item.get("ref", {}).get("retain_resources")))
MODES = {"rollback": "Cancel and put back", "stop": "Cancel it", "forget": "Stop tracking it"}


def _cancel_stale(item):
    try:
        started = float(item.get("cancel_started") or 0)
    except (TypeError, ValueError):
        started = 0
    return time.time() - started > CANCEL_RETRY_AFTER


def _block_self_data_handoff(item):
    return "A data move cannot be safely cancelled after handoff. Both volumes and its progress record are retained."


def _block_reclass(item):
    if "storage_protocol" in item.get("ref", {}):
        return "Use the storage move review to pause safely. Cancelling must not roll back or delete kept data."
    return ""


def _block_longhorn_v2_prepare(item):
    return "Stopping tracking does not undo host package and memory changes. Check the preparation log."


def _block_snapshot_delete(item):
    return "Longhorn snapshot removal cannot be undone or safely cancelled"


OS_UPDATE_STOP = ("A running OS update is not cancelled from the job list. Its job ends when the update ends. "
                  "To end an update of several hosts sooner, an admin uses Stop in OS updates on the Hosts page. "
                  "The host being updated finishes first.")


def _block_os_rollout(item):
    """While its run goes on, an OS update ends only through Stop, which finishes
    the host it is on first. Its run's saved record says whether it goes on: one
    that has ended, or whose record is gone, is cleared as any other job. A
    record that cannot be read counts as a run going on."""
    if item.get("status") in TERMINAL:
        return ""
    import homestead_os_rollout as OS_ROLLOUT  # it imports this module
    try:
        live = OS_ROLLOUT.status(item)[0] == "running"
    except Exception:
        live = True
    return OS_UPDATE_STOP if live else ""


# Why a kind's job cannot be cancelled where it is: kind -> function(item)
# returning the reason, or "" when it can be. Checked after the import's CDI
# receipt and before the kind's own canceller plans anything. _public asks them
# too, on every poll of the job tray, so a refusal must not read Kubernetes and
# must not raise: each reads only the job, but os-rollout's, which reads its
# run's saved file. These were branches of _plan_for; they move to the modules
# that own each kind later (#622).
CANCEL_BLOCKS = {
    "volume-rename": lambda item: "This claim handover owns the retained disk and workload restarts until it finishes.",
    "self-data-handoff": _block_self_data_handoff,
    "reclass": _block_reclass,
    "longhorn-v2-prepare": _block_longhorn_v2_prepare,
    "snapshot-delete": _block_snapshot_delete,
    "os-rollout": _block_os_rollout,
}


# What cancelling a kind with no canceller does. True of every such kind: one
# that only follows Kubernetes, and one whose resolver takes steps of its own
# (a weekly trim, restart preparation), which a cancel ends (#1716).
FOLLOW_ONLY = ("Homestead stops following this job. What it has already started carries on in Kubernetes, "
               "and steps Homestead had still to take are not taken.")


# Extra lines a kind adds to what a cancel keeps, from function(item) -> line or "".
# Restart preparation that a reviewed upgrade started: cancelling it pauses that upgrade.
def _note_restart_prep(item):
    if (item.get("ref") or {}).get("move_id"):
        return "Cancelling this pauses the whole upgrade. No host is updated until you cancel its remaining steps and review it again."
    return ""


CANCEL_NOTES = {"restart-prep": _note_restart_prep}


def _plan_for(item):
    plan = {"mode": "forget", "can": True, "why_not": "", "undo": [], "severity": "low",
            "keeps": [FOLLOW_ONLY],
            "confirm": "", "needs": "operator", "options": []}
    entry = CANCELLERS.get(item.get("kind"))
    if item.get("ref", {}).get("cdi_cleanup") and item.get("kind") not in CDI_CANCELLABLE:
        plan.update(can=False, why_not="The import must finish reclaiming its temporary storage before its job can be dismissed.")
        return plan
    block = CANCEL_BLOCKS.get(item.get("kind"))
    why_not = block(item) if block else ""
    if why_not:
        plan.update(can=False, why_not=why_not)
        return plan
    if entry:
        plan.update(entry[0](item) or {})
    plan["mode"] = plan["mode"] if plan["mode"] in MODES else "stop"
    plan.setdefault("action", MODES[plan["mode"]])
    plan["undo"] = [str(line) for line in plan.get("undo") or []]
    plan["keeps"] = [str(line) for line in plan.get("keeps") or []]
    note = CANCEL_NOTES.get(item.get("kind"))
    line = note(item) if note else ""
    if line:
        plan["keeps"].append(line)
    return plan


def _active(operation_id):
    match = next((item for item in _read() if item.get("id") == operation_id), None)
    if not match:
        raise ValueError("operation not found")
    if match.get("status") in TERMINAL and not _cleanable(match):
        raise ValueError(f"it has {match['status']} already, so there is nothing left to cancel")
    return match


def cancel_plan(operation_id):
    """What cancelling a job would do, before anything is changed."""
    with _lock:
        item = _active(operation_id)
    plan = _plan_for(item)
    return {"id": item["id"], "kind": item.get("kind", ""), "title": item.get("title", ""),
            "status": item.get("status", ""), "progress": item.get("progress", 0),
            "message": plain_message(item.get("message", "")), "resource": item.get("resource") or {},
            "cleanup": item.get("status") == "failed", **plan}


def cancel(operation_id, options=None, confirm="", allowed=None, by=""):
    """Cancel a job: stop it, and put back what it changed where that can be.

    The job is marked as being cancelled first, under the lock the poll takes,
    so no step of it runs while it is put back. The work itself runs outside
    the lock - some of it waits for pods to go - and the job is left
    cancelled, or, if putting it back failed, running again as it was, with
    the reason, so nothing is left pretending to be finished.

    A kind resolved outside the store lock (OUTSIDE_LOCK) is only checked and
    recorded here: the jobs loop applies the cancel within a tick, once the
    job's step in flight has ended (_apply_cancel), so the canceller sees what
    that step created, never runs beside it, and the request never waits for a
    slow host.

    Any other kind runs here, on this request's thread and possibly on a replica
    that is not the leader, holding the job's own lock from before it is marked:
    so a job marked cancelling whose lock is free has lost its canceller, and
    the leader runs it again (_resume_cancel)."""
    with _lock:
        match = next((item for item in _read() if item.get("id") == operation_id), None)
        if not match:
            raise ValueError("operation not found")
        # A first cancel of a kind the loop applies is only recorded. Asking again
        # after one was cut off takes the lock, to tell one still running from one gone.
        deferred = (match.get("kind") in OUTSIDE_LOCK and match.get("kind") not in STEP_THEN_REQUEST
                    and match.get("status") != CANCELLING)
        waits = match.get("kind") in STEP_THEN_REQUEST and match.get("status") != CANCELLING
    if deferred:
        return _cancel_marked(operation_id, options, confirm, allowed, by)
    lock = _job_lock(operation_id, REQUEST_WAIT if waits else 0)
    try:
        lock.__enter__()
    except TimeoutError:
        if waits:
            raise ValueError(STEPPING) from None
        raise ValueError(f"it is being cancelled already: {_still_running(match)}") from None
    try:
        return _cancel_marked(operation_id, options, confirm, allowed, by)
    finally:
        lock.__exit__(None, None, None)


def _still_running(match):
    """Where a cancel holding its job's lock runs, and the one thing that ends it."""
    pod = (match.get("cancel_record") or {}).get("on") or "another Homestead pod"
    minutes = int(max(0, time.time() - float(match.get("cancel_started") or time.time())) // 60)
    return f"running for {minutes} min on {pod}. If it never ends, restart that pod, and {_after_restart(match)}."


def _after_restart(match):
    return ("the job then waits for Cancel to be pressed again" if _would_park(match, match.get("cancel_record"))
            else "the leader runs the cancel again")


def _lock_holder(match):
    """What frees a job's worker lock held for ever: only the process holding it ending."""
    return f"If that never ends, restart the Homestead pod running it, and {_after_restart(match)}."


def _waits_for_lock(match, plan):
    """Whether a job marked cancelling keeps waiting on a worker lock: for ever while it is
    busy, and for CANCEL_SLOW_AFTER from the first error when it can't be opened, or
    a lock that never opens would hold the job cancelling for good."""
    if plan.get("try_again") == "busy":
        return True
    if plan.get("try_again") != "error":
        return False
    since = (match.get("cancel_record") or {}).get("lock_error_since")
    return not since or time.time() - float(since) <= CANCEL_SLOW_AFTER


def _hold_for_lock(operation_id, plan):
    """The leader's look at a job whose plan is waiting on its worker lock."""
    why = str(plan["why_not"]).rstrip(".")
    if plan.get("try_again") == "busy":
        _say_once_long(operation_id, "said_plan",
                       lambda match: f"This cancel has not run again yet: {why}. {_lock_holder(match)}")
        return True
    with _lock:
        items = _read()
        match = next((row for row in items if row.get("id") == operation_id), None)
        record = (match or {}).get("cancel_record")
        if record and not record.get("lock_error_since"):
            record["lock_error_since"] = time.time()
            _write(items)
        return bool(match) and _waits_for_lock(match, plan)


def _cancel_marked(operation_id, options, confirm, allowed, by):
    with _lock:
        items = _read()
        match = next((item for item in items if item.get("id") == operation_id), None)
        if not match:
            raise ValueError("operation not found")
        deferred = match.get("kind") in OUTSIDE_LOCK and match.get("kind") not in STEP_THEN_REQUEST
        if deferred and match.get("cancel_request"):
            raise ValueError("a cancel is waiting for this job's current step already")
        try:
            plan, chosen = _cancel_checks(match, options, confirm, allowed)
        except _CannotNow as error:
            # Left marked, this job could never leave cancelling: pressing Cancel is
            # refused for as long as its plan refuses, and resolvers skip it.
            if match.get("status") == CANCELLING:
                _give_back(match, error)
                _write(items)
                advance_soon()
            raise
        if deferred:
            match["cancel_request"] = {"options": chosen, "confirm": str(confirm or "").strip()[:253],
                                       "mode": plan["mode"], "needs": plan["needs"], "by": str(by or "")[:120]}
        else:
            before = _mark_cancelling(match, plan, chosen, by)
        _write(items)
        work = json.loads(json.dumps(match))
    if deferred:
        advance_soon()
        return {"ok": True, "accepted": True, "id": operation_id, "operation": _public(work),
                "detail": "Cancel requested: it takes effect when the job's current step ends"}
    return _run_cancel(operation_id, work, plan, chosen, before, by)


class _CannotNow(ValueError):
    """Its plan refuses at this step."""


def _forget_cancel_saved(match):
    """What fences a run of one cancel, which a new review or a failed run ends."""
    for key in ("cancel_uids", "v2_pause_sent"):
        (match.get("ref") or {}).pop(key, None)


def _give_back(match, why):
    """A cancel that did not finish: the job is what it was again, with the reason.
    What it saved of what it saw goes too: the next cancel is a new review."""
    _forget_cancel_saved(match)
    match.pop("cancel_started", None)
    match.pop("cancel_record", None)
    match.update(status=match.pop("previous_status", "running"), updated_at=_now(),
                 message=f"Cancelling did not finish: {why}"[:500])
    _note(match, match["status"], match.get("progress", 0), match["message"])


def _cancel_checks(match, options, confirm, allowed):
    """Whether this job can be cancelled now, by whom, and with which options."""
    status = match.get("status")
    if status in TERMINAL and not _cleanable(match):
        raise ValueError(f"it has {status} already, so there is nothing left to cancel")
    if status == CANCELLING and not _cancel_stale(match):
        raise ValueError("it is being cancelled already")
    plan = _plan_for(match)
    if not plan["can"]:
        why = plan["why_not"] or "it cannot be cancelled at this step"
        if plan.get("try_again") == "busy" and status == CANCELLING:
            why = f"{str(why).rstrip('.')}. {_lock_holder(match)}"
        raise (ValueError if _waits_for_lock(match, plan) else _CannotNow)(why)
    if allowed and not allowed(plan["needs"]):
        raise PermissionError(f"cancelling this job needs the {plan['needs']} role")
    if plan["confirm"] and str(confirm or "").strip() != plan["confirm"]:
        raise ValueError(f"type {plan['confirm']} to confirm")
    chosen = {row["id"]: bool((options or {}).get(row["id"], row.get("default", False)))
              for row in plan["options"]}
    return plan, chosen


def _mark_cancelling(match, plan, chosen, by):
    """Mark a job cancelling, keeping what the person reviewed: a restart loses
    the request it came in, and a run after it must do what they chose."""
    before = match.get("previous_status") or match.get("status")
    # Marked again, this is a new review of what is there.
    _forget_cancel_saved(match)
    match.update(status=CANCELLING, previous_status=before, cancel_started=time.time(),
                 updated_at=_now(), message=f"Cancelling: {plan['action'].lower()}",
                 cancel_record={"mode": plan["mode"], "options": chosen, "by": str(by or "")[:120], "reruns": 0,
                                "at": time.time(), "on": LEADER.IDENTITY, "target": plan.get("reviewed_target")})
    _note(match, CANCELLING, match.get("progress", 0), match["message"])
    return before


def _apply_cancel(operation_id):
    """The jobs loop applying a recorded cancel, with the job's own lock held.
    The job is checked again first: if its step has moved it somewhere the
    cancel would now be refused, or do something other than what was reviewed,
    it is not applied and the job says why."""
    with _lock:
        items = _read()
        match = next((item for item in items if item.get("id") == operation_id), None)
        request = match.pop("cancel_request", None) if match else None
        if not request:
            return False
        try:
            plan, chosen = _cancel_checks(match, request.get("options"), request.get("confirm"),
                                          lambda need: need == request.get("needs"))
            if plan["mode"] != request.get("mode"):
                raise ValueError("What cancelling does changed with its last step. Review the cancel again.")
        except (ValueError, PermissionError) as error:
            if isinstance(error, _CannotNow) and match.get("status") == CANCELLING:
                _give_back(match, error)
                _write(items)
                advance_soon()
                return True
            refused = f"Cancel not applied: {error}"[:500]
            if match.get("status") in TERMINAL:
                # The step it waited for ended the job: its message is the job's
                # result and stays. The refusal goes in the job's log.
                # Whole, as the message would have had it: the log is the only place it is said.
                _note(match, match["status"], match.get("progress", 0), refused, limit=500)
                match["updated_at"] = _now()
            else:
                match.update(updated_at=_now(), message=refused)
            _write(items)
            return True
        before = _mark_cancelling(match, plan, chosen, request.get("by", ""))
        _write(items)
        work = json.loads(json.dumps(match))
    _run_for_them(operation_id, work, plan, chosen, before, request.get("by", ""))
    return True


def _run_for_them(operation_id, work, plan, chosen, before, by, lead=""):
    """The jobs loop running a canceller."""
    # The canceller's writes are for whoever cancelled, not the loop (#621).
    import homestead_changes as CHANGES
    was = getattr(CHANGES.REQUEST, "user", None)
    CHANGES.REQUEST.user = by or None
    try:
        _run_cancel(operation_id, work, plan, chosen, before, by, lead)
    except ValueError as error:   # the job is running again and says why
        print(f"job {operation_id} not cancelled: {str(error)[:160]}", flush=True)
    finally:
        CHANGES.REQUEST.user = was


def keep_cancel_ref(item):
    """A canceller saving what it must not lose before a step that destroys it.
    Its other changes to item["ref"] are saved only when it ends, so a restart
    before then starts the next run from the job as it was marked."""
    if not item.get("id"):
        return
    with _lock:
        items = _read()
        match = next((row for row in items if row.get("id") == item.get("id")), None)
        if match and match.get("status") == CANCELLING:
            match["ref"] = json.loads(json.dumps(item.get("ref")))
            _write(items)


def _resume_cancel(operation_id):
    """The leader's look at a job marked cancelling. If its lock is busy its
    canceller is still running, on some replica, and is left to finish. If not,
    the process running it went away: run it again with what the person chose,
    or, for a cancel that must not run again by itself, say why and leave it for
    a person. Cancellers are run twice like this: homestead_cancel_rerun. What
    cancelling does is asked again first, outside the store's lock, as it reads
    Kubernetes: if that is not what the person reviewed, a person looks again."""
    try:
        with _job_lock(operation_id):
            seen = next((row for row in _read() if row.get("id") == operation_id), None)
            if not seen or not _cancel_left_behind(seen):
                return False
            try:
                plan = _plan_for(seen) if seen.get("cancel_record") else None
            except Exception as error:    # it cannot be told yet: next round, at no cost to its tries
                print(f"job {operation_id}: its cancel not checked: {str(error)[:160]}", flush=True)
                _say_once_long(operation_id, "said_plan", (
                    f"Homestead cannot tell what cancelling would do now ({str(error)[:160]}), so this cancel has "
                    "not run again. It keeps trying; press Cancel to look at it yourself."))
                return False
            if plan and not plan["can"] and plan.get("try_again") and _hold_for_lock(operation_id, plan):
                return False
            with _lock:
                items = _read()
                match = next((row for row in items if row.get("id") == operation_id), None)
                if not match or not _cancel_left_behind(match):
                    return False
                record = match.get("cancel_record")
                if not record and not _cancel_stale(match):
                    return False    # an older replica's, which keeps no lock, may still be running it
                if plan and not plan["can"]:
                    _give_back(match, plan["why_not"] or "it cannot be cancelled at this step")
                    _write(items)
                    advance_soon()
                    return True
                why = _rerun_refusal(match, record, plan)
                if why:
                    match["cancel_record"] = {**(record or {}), "parked": True}
                    # Open to a person at once: nothing is running it.
                    match.update(cancel_started=0, updated_at=_now(), message=(
                        f"Homestead restarted during this cancel, and it was not run again. {why.rstrip('.')}. "
                        "Review it, then press Cancel again.")[:500])
                    _note(match, CANCELLING, match.get("progress", 0), match["message"])
                    _write(items)
                    return True
                record["reruns"] = record.get("reruns", 0) + 1
                # This run's own: where it runs, and what it has still to say.
                record["on"] = LEADER.IDENTITY
                record.pop("said_slow", None)
                record.pop("said_plan", None)
                record.pop("lock_error_since", None)
                match.update(cancel_started=time.time(), updated_at=_now(),
                             message="Homestead restarted during this cancel. Running it again.")
                _note(match, CANCELLING, match.get("progress", 0), match["message"])
                _write(items)
                work = json.loads(json.dumps(match))
            _run_for_them(operation_id, work, {"mode": record.get("mode")}, record.get("options") or {},
                          match.get("previous_status"), record.get("by") or "",
                          lead="Homestead restarted during this cancel and ran it again. ")
            return True
    except TimeoutError:
        # Busy: its canceller is running somewhere. The canceller's own end replaces this.
        _say_once_long(operation_id, "said_slow", lambda match: f"Still cancelling: {_still_running(match)}")
        return False


def _say_once_long(operation_id, flag, words):
    """Once a cancel has gone on long, the job says why, once."""
    try:
        with _lock:
            items = _read()
            match = next((row for row in items if row.get("id") == operation_id), None)
            record = (match or {}).get("cancel_record")
            if (not record or record.get(flag) or not _cancel_left_behind(match)
                    or time.time() - float(match.get("cancel_started") or time.time()) <= CANCEL_SLOW_AFTER):
                return
            record[flag] = True
            match.update(updated_at=_now(), message=(words(match) if callable(words) else words)[:500])
            _note(match, CANCELLING, match.get("progress", 0), match["message"])
            _write(items)
    except TimeoutError:
        pass    # the store is busy: next round


def _would_park(match, record):
    """Why this cancel will not run again by itself, whatever its plan says, or ""."""
    if not record:
        return "It started before Homestead recorded the choice, and the choice is not guessed."
    if record.get("reruns", 0) >= MAX_CANCEL_RERUNS:
        return f"It has been run again {record['reruns']} times, and Homestead stopped during each."
    why = CANCEL_RERUN.why_not(match.get("kind"), CANCELLERS)
    if why:
        return why
    if time.time() - float(record.get("at") or 0) > CANCEL_REVIEW_KEEPS:
        return f"It was reviewed over {CANCEL_REVIEW_KEEPS // 3600} hour ago, and that review is not acted on so long after."
    return ""


def _rerun_refusal(match, record, plan):
    why = _would_park(match, record)
    if why:
        return why
    if plan["mode"] != record.get("mode"):
        return "What cancelling does has changed since it was reviewed."
    if plan.get("reviewed_target") != record.get("target"):
        return "What it would act on has changed since it was reviewed."
    if {row["id"] for row in plan["options"]} - set(record.get("options") or {}):
        return "It now offers a choice that was not there when it was reviewed."
    return ""


def _run_cancel(operation_id, work, plan, chosen, before, by, lead=""):
    """Run a marked job's canceller and leave it cancelled, or running again
    with the reason when putting it back failed."""
    entry = CANCELLERS.get(work.get("kind"))
    try:
        message = entry[1](work, chosen) if entry else ""
    except Exception as error:
        with _lock:
            items = _read()
            match = next((item for item in items if item.get("id") == operation_id), None)
            if match:
                match["ref"] = work.get("ref", match.get("ref"))
                _give_back(match, error)
                _write(items)
        advance_soon()  # the job is running again
        raise ValueError(f"cancelling did not finish: {error}") from error
    message = message or ("Stopped tracking it here. It continues in Kubernetes."
                          if plan["mode"] == "forget" else "Cancelled")
    message = (lead + message)[:500]
    with _lock:
        items = _read()
        match = next((item for item in items if item.get("id") == operation_id), None)
        if match:
            match["ref"] = work.get("ref", match.get("ref"))
            match.pop("cancel_started", None)
            match.pop("cancel_record", None)
            match.pop("previous_status", None)
            if by:
                match["cancelled_by"] = str(by)[:120]
            if plan["mode"] == "forget":
                match.update(tracking_stopped=True, tracking_stopped_at=_now())
            if before == "failed":
                # Tracking-only acknowledgement must not claim data was removed.
                if plan["mode"] != "forget":
                    match["cleaned"] = True
                lead = "Tracking stopped after failure" if plan["mode"] == "forget" else "Cleaned up after failing"
                match.update(status="failed", updated_at=_now(), message=f"{lead}: {message}"[:500])
                _note(match, "failed", match.get("progress", 0), match["message"])
            else:
                _finish(match, "cancelled", match.get("progress", 0), message)
            _write(items)
    advance_soon()
    return {"ok": True, "id": operation_id, "detail": plain_message(message),
            "operation": _public(match) if match else None}


# Where a kind of job has output of its own - a pod's log, a VM's console -
# kind -> function(item) -> [{"title", "text", "note"}]. Read only when asked.
LOGGERS = {}


def diagnostic_summaries(operation_ids):
    """Read saved job evidence without polling resolvers or opening consoles."""
    with _lock:
        return [{key: copy.deepcopy(row.get(key)) for key in ("id", "kind", "title", "status")}
                | {"message": None if row.get("message") is None else plain_message(row["message"]),
                   "history": None if row.get("history") is None else _plain_steps(row)}
                for row in _read() if row.get("id") in operation_ids][:10]


def _plain_steps(item):
    """The steps of a job's log, each message plain (one saved before they were made so)."""
    return [{**step, "m": plain_message(step["m"])} if isinstance(step, dict) and "m" in step else copy.deepcopy(step)
            for step in item.get("history") or []]


def log(operation_id, see_values=True):
    """A job's steps so far and, where it has one, its own output. A Helm
    pod can print the chart's values: unless see_values (the role that may
    reveal a Secret), its text is left out and a note says why. Read as
    snapshot() reads, without the operations lock: the dialog asks every 3 s
    and the saved files are replaced whole (#985)."""
    item = next((row for row in _read() if row.get("id") == operation_id), None)
    if not item:
        raise ValueError("operation not found")
    sources, reader = [], LOGGERS.get(item.get("kind"))
    if reader:
        try:
            sources = reader(item) or []
        except Exception as error:
            sources = [{"title": "Output", "text": "", "note": f"could not be read: {plain_message(str(error))}"[:300]}]
    for source in sources:
        if (source.pop("helm_values", False) or item.get("kind") == "helm") and not see_values and source.get("text"):
            source.update(text="", note=f"Helm's output can show the chart's values, so it needs the "
                                        f"{MASKS.reveal_role()} role.")
    return {**_public(item), "history": _plain_steps(item), "sources": sources}


# The recovery reviews of a stopped job, asked from the job tray: server.py's
# reader, and the storage admissions it holds (bind_recovery).
_recovery = {"read": None, "helper": None, "restart": None, "runtime": None}


def bind_recovery(read, helper_admission, restart_admission, runtime_check):
    _recovery.update(read=read, helper=helper_admission, restart=restart_admission, runtime=runtime_check)


def _recover(kind, step):
    """A recovery route: preview takes the job's id, the rest the whole body."""
    def route(request):
        import homestead_storage_recovery as STORAGE_RECOVERY
        import homestead_vm_mutation_recovery as VM_MUTATION_RECOVERY
        import homestead_vm_power_recovery as VM_POWER_RECOVERY
        ops = sys.modules[__name__]
        what = request.body.get("id", "") if step in ("preview", "removal_preview") else request.body
        if kind == "storage":
            return getattr(STORAGE_RECOVERY, step)(what, ops, _recovery["read"], request.user, _recovery["helper"],
                                                   _recovery["restart"], runtime_check=_recovery["runtime"])
        module = VM_POWER_RECOVERY if kind == "power" else VM_MUTATION_RECOVERY
        return getattr(module, step)(what, ops, _recovery["read"], request.user)
    return route


# Its routes and who may use them (homestead_routes.py).
def _cancel_route(request):
    """Cancel a job. The route lets any operator in; what the job's own cancel
    does - delete VMs, stop a volume move - may need more, checked here."""
    import homestead_auth as AUTH
    import homestead_routes as ROUTER
    b = request.body
    try:
        result = cancel(b.get("id", ""), b.get("options") or {}, b.get("confirm", ""),
                        allowed=lambda need: AUTH.allows(request.role, need), by=request.user)
    except PermissionError as error:
        return ROUTER.Reply(403, {"error": str(error), "role": request.role})
    ROUTER.forget("wl", "ov", "network", "vms", "vol", "helm", "disks", "lhcap", "flow2")
    return ROUTER.Reply(202, result) if result.get("accepted") else result


ROUTES = {
    ("POST", "/api/operations/cancel"): ("operator", _cancel_route),
    ("POST", "/api/operations/dismiss"): ("operator", lambda request: dismiss_finished() if request.body.get("all")
                                          else dismiss(request.body["id"])),
    ("POST", "/api/operations/power-recovery/preview"): ("admin", _recover("power", "preview")),
    ("POST", "/api/operations/power-recovery/resolve"): ("admin", _recover("power", "resolve")),
    ("POST", "/api/operations/vm-recovery/preview"): ("admin", _recover("vm", "preview")),
    ("POST", "/api/operations/vm-recovery/resolve"): ("admin", _recover("vm", "resolve")),
    ("POST", "/api/operations/vm-recovery/removal-preview"): ("admin", _recover("vm", "removal_preview")),
    ("POST", "/api/operations/vm-recovery/remove"): ("admin", _recover("vm", "remove")),
    ("POST", "/api/operations/storage-recovery/preview"): ("admin", _recover("storage", "preview")),
    ("POST", "/api/operations/storage-recovery/act"): ("admin", _recover("storage", "act")),
    ("GET", "/api/operations"): ("viewer", lambda request: snapshot()),
    ("GET", "/api/operations/log"): ("viewer", lambda request: LOG_VIEW.for_role(request.role, log(
        (request.query.get("id") or [""])[0], see_values=MASKS.sees_values(request.role)))),
    ("POST", "/api/operations/resume"): ("admin", lambda request: resume(request.body.get("id", ""))),
    ("POST", "/api/operations/cancel-plan"): ("operator", lambda request: cancel_plan(request.body.get("id", ""))),
}
