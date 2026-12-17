"""Finished helpers Homestead made, removed once their result has been read.

Image clean-up, host power, cluster shutdown and an import's source probe
each start a bare pod, and a storage copy starts a Job; nothing removed them once they ended, so one more
was left behind for every image, host action, shutdown and copy. The leader
removes them here a while after they end: long enough that Recent jobs still
shows their log (a day for an image clean-up, a week for anything that is
evidence of a host action or a copy), and never while a job still follows
one, or one kept for inspection names it. Pull watchers that finished go
too (homestead_pullwatch.sweep, which used to run only while a pull was being
watched), and an import whose Job finished a week ago is removed the way its
Remove button does it, so the workload keeps its proof of completion.

"Back up now"'s local snapshot goes here too, once its backup completed or
failed and no unfinished job names the snapshot or its volume; so does the
snapshot pair a plain restore made, once its job ended and no claim of its
name restores from it (a restore that lost the race for its claim name).

Only Homestead's own objects: the task label and the name both have to be
Homestead's, and each delete names the uid that was read."""
import calendar
import re
import time
import urllib.error
import urllib.parse

import homestead_csi_restore as CSI_RESTORE
import homestead_import_job as IMPORT_JOB
import homestead_kube as KUBE
import homestead_longhorn_backups as BACKUPS
import homestead_names as NAMES
import homestead_operations as OPS
import homestead_pullwatch as PULLWATCH
import homestead_self as SELF
import homestead_storage_conflicts as STORAGE_CONFLICTS
import homestead_vm_mutation_job as MUTATION

NS = "lab"              # where Homestead starts its bare helper pods
HOUR, DAY = 3600, 86400

# task: (how long a finished one is kept, what Homestead calls it)
PODS = {
    "image-cleanup": (DAY, re.compile(r"homestead-image-clean-[0-9a-f]{10}-[0-9a-f]{1,6}")),
    "node-power": (7 * DAY, re.compile(r"homestead-(reboot|poweroff|handoff-reboot|handoff-poweroff)-[a-z0-9.-]*")),
    "cluster-shutdown": (7 * DAY, re.compile(r"homestead-shutdown-[0-9a-f]{16}-(coordinator|[0-9]+)")),
    "pull-watch": (HOUR, re.compile(r"homestead-pull-watch-[0-9a-f]{14}")),
    # An import's source probe (homestead_imports.run_probe) removes its own
    # pod; one left by a restart mid-probe ends at its deadline and stays.
    "probe": (HOUR, re.compile(r"homestead-probe-[a-z0-9-]{1,30}-[0-9a-f]{10}")),
}
JOBS = {
    "restructure": (7 * DAY, re.compile(r"[a-z0-9.-]*-restructure-[0-9a-f]{6}")),
}
IMPORT_KEPT = 7 * DAY
MAX_PER_ROUND = 50      # a backlog (the first round after an upgrade) goes over a few minutes
IMPORT_NAME = re.compile(r"homestead-import-[a-z0-9][a-z0-9-]{0,60}")


def tick(now=None):
    """The leader's minute: finished pull watchers, a refused VM create's
    clean-up that was cut off, then the other helpers."""
    now = time.time() if now is None else now
    try:
        PULLWATCH.sweep(now)
    except Exception as error:
        print(f"finished pull watchers not removed: {str(error)[:160]}", flush=True)
    try:
        MUTATION.resume_cleanups(OPS, KUBE.ksend)
    except Exception as error:
        print(f"refused VM creates not cleaned up: {str(error)[:160]}", flush=True)
    sweep(now=now)


def _pod_namespaces(task):
    """Host power helpers run where Homestead runs (homestead_node_actions,
    homestead_power_jobs); older releases made the direct one in lab."""
    return list(dict.fromkeys((NS, SELF.NS))) if task == "node-power" else [NS]


def sweep(now=None):
    """Remove finished helpers older than their bound; the names removed.
    When the jobs cannot be read, nothing is removed: what a job follows
    is not known."""
    now = time.time() if now is None else now
    try:
        items = OPS.stored()
    except Exception as error:
        print(f"finished helpers not removed, the jobs could not be read: {str(error)[:160]}", flush=True)
        return []
    followed = _followed(items)
    removed = []
    for task, (kept, name) in PODS.items():
        for ns in _pod_namespaces(task):
            for pod in _listed(f"/api/v1/namespaces/{ns}/pods", task):
                meta = pod.get("metadata") or {}
                if len(removed) >= MAX_PER_ROUND:
                    return removed
                if (name.fullmatch(meta.get("name", "")) and (pod.get("status") or {}).get("phase") in ("Succeeded", "Failed")
                        and now - _pod_ended(pod, now) > kept and not _is_followed(meta, followed)
                        and _delete(f"/api/v1/namespaces/{ns}/pods/{meta['name']}", meta)):
                    removed.append(meta["name"])
    for task, (kept, name) in JOBS.items():
        for job in _listed("/apis/batch/v1/jobs", task):
            meta = job.get("metadata") or {}
            if len(removed) >= MAX_PER_ROUND:
                return removed
            ended = _job_ended(job, now)
            if (name.fullmatch(meta.get("name", "")) and ended is not None and now - ended > kept
                    and not _is_followed(meta, followed)
                    and _delete(f"/apis/batch/v1/namespaces/{meta['namespace']}/jobs/{meta['name']}", meta,
                                propagationPolicy="Background")):
                removed.append(meta["name"])
    removed += _old_imports(items, now, MAX_PER_ROUND - len(removed))
    removed += _backup_snapshots(items, MAX_PER_ROUND - len(removed))
    removed += _restore_pairs(items, MAX_PER_ROUND - len(removed))
    return removed


def _backup_snapshots(items, budget):
    """"Back up now"'s local snapshot, once its backup completed (the backup
    is the restore point) or failed (there is none), and nothing uses the
    snapshot or its volume: no unfinished or unresolved job names either (a
    revert, a restore, a failed revert awaiting recovery), and no
    file-browser session reads a clone of the snapshot. Both are read again just before each delete; when either
    cannot be read, nothing goes this round. One in use waits for a later
    round. Asked once: a delete that fails is said and the snapshot stays."""
    removed = []
    for item in items:
        if len(removed) >= budget:
            break
        ref = item.get("ref") if isinstance(item, dict) else None
        if (not isinstance(ref, dict) or item.get("kind") != "backup" or item.get("status") not in ("succeeded", "failed")
                or ref.get("snapshot_pending") is not True):
            continue
        found = _in_use()
        if found is None:
            return removed
        held, browsed = found
        volume = (item.get("resource") or {}).get("name")
        if ref.get("snapshot") in held or ref.get("snapshot") in browsed or (volume and volume in held):
            continue
        if BACKUPS.drop_snapshot(ref["snapshot"], ref.get("snapshot_uid")):
            removed.append(ref["snapshot"])
        _released(item["id"])
    return removed


def _restore_pairs(items, budget):
    """The snapshot pair (VolumeSnapshot and its Retain content) a plain
    restore made, once its job failed or was cancelled: cleanup() removes one
    only once a claim restoring from it binds, and a restore that lost the
    race for its claim name never gets one. Only a pair stamped with that
    job's restore id, and kept while a live claim of its name restores from
    it. Each delete runs under the jobs' lock, with the job read again
    there, so a restore resumed since keeps its pair: a resume reuses it. Looked for until none of the job's is left, then not again
    until the job ends again (a resumed restore makes its pair again)."""
    if budget <= 0:
        return []
    try:
        ended = {item["ref"]["restore_config"]["restore_id"]: (item["id"], item.get("finished_at"))
                 for item in OPS.stored()
                 if isinstance(item, dict) and item.get("kind") == "volume-restore"
                 and item.get("status") in ("failed", "cancelled") and isinstance(item.get("ref"), dict)
                 and item["ref"].get("pair_checked") != item.get("finished_at")
                 and isinstance(item["ref"].get("restore_config"), dict)
                 and item["ref"]["restore_config"].get("restore_id")}
    except Exception as error:
        print(f"restore snapshots not removed, the jobs could not be read: {str(error)[:160]}", flush=True)
        return []
    if not ended:
        return []
    try:
        found = CSI_RESTORE.discard_ended(set(ended), budget, _while_ended(ended))
    except Exception as error:
        print(f"restore snapshots not removed: {str(error)[:160]}", flush=True)
        return []
    if found is None:
        return []
    removed, left = found
    for restore_id, (ident, finished) in ended.items():
        if restore_id not in left:
            _marked([ident], "pair_checked", finished)
    return removed


def _while_ended(ended):
    """guard for discard_ended: remove() under the jobs' lock, only while the
    job is still failed or cancelled with the end time read before. A resume
    takes the same lock, so it cannot slip in between."""
    def guard(restore_id, remove):
        ident, finished = ended[restore_id]
        with OPS.transaction() as t:
            item = next((row for row in t.items if isinstance(row, dict) and row.get("id") == ident), None)
            if not item or item.get("status") not in ("failed", "cancelled") or item.get("finished_at") != finished:
                return None
            return remove()
    return guard


BROWSE = "/apis/snapshot.storage.k8s.io/v1/volumesnapshotcontents?labelSelector=" + urllib.parse.quote(
    "homestead.io/snapshot-files=true")


def _in_use():
    """Every name an unfinished or unresolved job holds, and the snapshot of
    every file-browser session (homestead_snapshot_files: a
    VolumeSnapshotContent whose handle is snap://<volume>/<snapshot>). None
    when either cannot be read."""
    try:
        jobs = OPS.stored()
        sessions = KUBE.items(BROWSE, optional_group="snapshot.storage.k8s.io")
    except Exception as error:
        print(f"backup snapshots not removed, what uses them could not be read: {str(error)[:160]}", flush=True)
        return None
    held, browsed = set(), set()
    for job in jobs:
        if isinstance(job, dict) and (job.get("status") not in OPS.TERMINAL or STORAGE_CONFLICTS.unresolved(job)):
            held |= _words(job.get("ref")) | _words(job.get("resource"))
    for session in sessions:
        handle = (((session.get("spec") or {}).get("source") or {}).get("snapshotHandle") or "") if isinstance(session, dict) else ""
        if handle.startswith("snap://"):
            browsed.add(handle.rsplit("/", 1)[-1])
    return held, browsed


def _released(ident):
    """The backup job's snapshot is no longer waited on, gone or not."""
    _marked([ident], "snapshot_pending", False)


def _marked(idents, key, value=True):
    """Sets ref[key] on each of these jobs."""
    try:
        with OPS.transaction() as t:
            items = t.items
            changed = False
            for item in items:
                if isinstance(item, dict) and item.get("id") in idents and isinstance(item.get("ref"), dict):
                    item["ref"][key] = value
                    changed = True
            if changed:
                t.save(items)
    except Exception as error:
        print(f"backup or restore jobs {', '.join(idents)} not updated: {str(error)[:160]}", flush=True)


def _words(value):
    found = set()
    if isinstance(value, str):
        found.add(value)
    elif isinstance(value, dict):
        for inner in value.values():
            found |= _words(inner)
    elif isinstance(value, (list, tuple)):
        for inner in value:
            found |= _words(inner)
    return found


def removed_note(item, task, now=None):
    """What a job's log says of a helper this sweep has removed: None while
    the job is not finished or ended less than its task's bound ago (then a
    helper that is missing is news, and the log says so its own way)."""
    kept = (PODS.get(task) or JOBS.get(task) or (None,))[0]
    ended = _epoch((item or {}).get("finished_at"))
    now = time.time() if now is None else now
    if not kept or (item or {}).get("status") not in OPS.TERMINAL or ended is None or now - ended <= kept:
        return None
    return f"removed automatically {_span(kept)} after it finished. The steps above are the record"


def _span(seconds):
    count, unit = (seconds // DAY, "day") if seconds >= DAY else (seconds // HOUR, "hour")
    return f"{count} {unit}{'' if count == 1 else 's'}"


def _old_imports(items, now, budget):
    """Imports whose Job completed a week ago, with a receipt of a verified
    success not yet removed: removed as the import page's Remove does it."""
    receipts = {(i["ref"].get("namespace"), i["ref"].get("job")): i["ref"].get("job_uid")
                for i in items if i.get("kind") == IMPORT_JOB.KIND and i.get("status") == "succeeded"
                and isinstance(i.get("ref"), dict) and i["ref"].get("job_uid")
                and not i["ref"].get("helper_removed") and not i["ref"].get("retain_resources")}
    removed = []
    for job in _listed("/apis/batch/v1/jobs", "import"):
        if len(removed) >= budget:
            break
        meta = job.get("metadata") or {}
        ns, name = meta.get("namespace", ""), meta.get("name", "")
        if not IMPORT_NAME.fullmatch(name) or receipts.get((ns, name)) != meta.get("uid") or not meta.get("uid"):
            continue
        if not _complete(job) or now - (_job_ended(job, now) or now) <= IMPORT_KEPT:
            continue
        try:
            IMPORT_JOB.remove_completed_job(ns, name, job, KUBE.kget, KUBE.ksend, OPS)
        except Exception as error:
            print(f"finished import {ns}/{name} not removed: {str(error)[:160]}", flush=True)
            continue
        removed.append(name)
    return removed


def _followed(items):
    """Every name and uid a job still follows, or one kept for inspection.
    Every string in such a job's ref counts, whatever its kind: a kind that
    names its helper under a new key (helper_pod, job, run, ...) is covered
    without being listed here. A kind that refers to its helper in some other
    way (not by name, uid or a run id in the name) is not, and has to keep its
    helper some other way, as an import does with its receipt."""
    words = set()

    def walk(value):
        if isinstance(value, str):
            words.add(value)
        elif isinstance(value, dict):
            for inner in value.values():
                walk(inner)
        elif isinstance(value, (list, tuple)):
            for inner in value:
                walk(inner)
    for item in items:
        if not isinstance(item, dict):
            continue
        ref = item.get("ref")
        if item.get("status") not in OPS.TERMINAL or (isinstance(ref, dict) and ref.get("retain_resources")):
            walk(ref)
    return words


def _is_followed(meta, followed):
    """Named by a job: by its name or uid, or by a run id in its name (a
    shutdown names its helpers after the run)."""
    name, uid = meta.get("name", ""), meta.get("uid", "")
    return (name in followed or (uid and uid in followed)
            or any(len(word) >= 12 and word in name for word in followed))


def _listed(path, task):
    try:
        listed = KUBE.kget(f"{path}?labelSelector={urllib.parse.quote(NAMES.key('task') + '=' + task)}")
    except Exception as error:
        print(f"finished {task} helpers not listed: {str(error)[:160]}", flush=True)
        return []
    return [row for row in listed.get("items") or [] if isinstance(row, dict)]


def _delete(path, meta, **options):
    if not meta.get("uid"):
        return False
    body = {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": meta["uid"]}, **options}
    try:
        KUBE.ksend("DELETE", path, body)
    except urllib.error.HTTPError as error:
        error.close()
        if error.code not in (404, 409):    # not gone already, nor replaced since it was read
            print(f"finished helper {meta.get('name')} not removed: HTTP {error.code}", flush=True)
        return False
    except Exception as error:
        print(f"finished helper {meta.get('name')} not removed: {str(error)[:160]}", flush=True)
        return False
    return True


def _epoch(stamp):
    try:
        return float(calendar.timegm(time.strptime(str(stamp), "%Y-%m-%dT%H:%M:%SZ")))
    except (TypeError, ValueError, OverflowError):
        return None


def _pod_ended(pod, now):
    """When a finished pod ended: its last container's end, else when it
    started or was made. Unknown is now (this round's), so an unreadable one is kept."""
    status = pod.get("status") or {}
    ends = [_epoch(((c.get("state") or {}).get("terminated") or {}).get("finishedAt"))
            for c in (status.get("containerStatuses") or []) + (status.get("initContainerStatuses") or [])
            if isinstance(c, dict)]
    ends = [t for t in ends if t is not None]
    if ends:
        return max(ends)
    for stamp in (status.get("startTime"), (pod.get("metadata") or {}).get("creationTimestamp")):
        if _epoch(stamp) is not None:
            return _epoch(stamp)
    return now


def _complete(job):
    return any(c.get("type") == "Complete" and c.get("status") == "True"
               for c in (job.get("status") or {}).get("conditions") or [] if isinstance(c, dict))


def _job_ended(job, now):
    """When a Job ended, Complete or Failed with no pod still running; None
    while it has not."""
    status = job.get("status") or {}
    if status.get("active"):
        return None
    ended = [c for c in status.get("conditions") or [] if isinstance(c, dict)
             and c.get("type") in ("Complete", "Failed") and c.get("status") == "True"]
    if not ended:
        return None
    for stamp in [status.get("completionTime")] + [c.get("lastTransitionTime") for c in ended]:
        if _epoch(stamp) is not None:
            return _epoch(stamp)
    return now
