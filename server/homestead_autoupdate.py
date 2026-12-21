"""Safe automatic updates: snapshot first, update, and roll back if it breaks.

An app can be set to update itself (homestead.io/update-mode: auto). Inside
the cluster's maintenance window - and never when the cluster policy is
notify only - the leading replica takes one such app at a time that has an
update waiting and starts an auto-update job for it. The job:

1. snapshots each of the app's Longhorn volumes, so its data can be put back,
   and waits until Longhorn holds every one of them, ready to use. If one fails
   or is not ready in time, the job stops there and nothing is updated. So it
   does, without counting as failed, if someone stopped, removed or changed the
   app meanwhile;
2. installs the update the way Update does: pinned to the new digest, with the
   old one kept for Rollback;
3. waits for the rollout, then for the app to answer its uptime check again;
4. succeeds, or - if the rollout stalls or the app stops answering - rolls the
   image back and fails, which raises an alert and a push like any failed job.
   The snapshots stay, and the job says which, since an update can change data
   that rolling the image back does not change back. An app that someone stops,
   removes or gives another image meanwhile is left as it is.

Only an update that keeps the app's tag is taken: a newer digest of :latest or
:1.2, not 1.2 to 2.0. A new version always waits for someone to choose it.
An app that is not answering, or not fully running, is not updated: there would
be nothing to compare with afterwards.

The job's steps run in its resolver, under the operations lock every replica
shares, and each step is checkpointed before it writes, so a restart carries
it on rather than repeating it.
"""
import copy
import hashlib
import json
import re
import time

import homestead_job_errors as ERRORS
import homestead_kube as KUBE
import homestead_longhorn as LH
import homestead_recovery_space as RECOVERY_SPACE
import homestead_schedules as SCHEDULES
import homestead_share_health as SHARE_HEALTH
import homestead_start_order as START_ORDER

KIND = "auto-update"
MODE = "update-mode"            # annotation suffix, homestead.io/update-mode
# From asking for the snapshots until every one is ready. Restart preparation, which
# waits for the same thing, allows 24 h for its whole job, most of it for checksums;
# an update must not install that long after its window. A snapshot takes seconds, or
# a minute or two when Longhorn has to attach the volume first.
SNAPSHOT_WAIT = 600
ROLLOUT_WAIT = 600              # the new pods have this long to become ready
ANSWER_WAIT = 300               # then the app this long to answer again
STEADY = 120                    # an app with no check: ready this long is enough
KEEP_SNAPSHOTS = 2              # before-update snapshots kept per volume
HOLD_WAIT = 6 * 3600           # an app Homestead stopped for its host is waited for this long
CALLED_OFF = "called-off"       # the phase of a job that ended because a person changed the app
CHECKED_OFF = ("checks are off for this app", "no address to ask")
_tidied = set()                 # jobs whose snapshots have been tidied since start

# Bound by server.py.
kget = ksend = None
updates = None                  # homestead_updates
uptime_report = lambda: {}
longhorn_snapshot = None        # (volume, name, annotations) -> dict
snapshot_list = None            # (volume) -> [snapshot rows]
snapshot_prune = None           # (volume, name) -> None; best effort
names = None                    # homestead_names


def bind(_kget, _ksend, _updates, _uptime_report, _snapshot, _snapshots, _prune, _names):
    global kget, ksend, updates, uptime_report, longhorn_snapshot, snapshot_list, snapshot_prune, names
    kget, ksend, updates, uptime_report = _kget, _ksend, _updates, _uptime_report
    longhorn_snapshot, snapshot_list, snapshot_prune, names = _snapshot, _snapshots, _prune, _names


def mode(annotations):
    return "auto" if (annotations or {}).get(names.key(MODE)) == "auto" else "manual"


def same_tag_only(entry):
    """Whether every waiting update keeps its image's tag: a newer build of
    the same tag, never a newer version."""
    waiting = [i for i in (entry or {}).get("images") or [] if i.get("available")]
    if not waiting or any(i.get("error") for i in (entry or {}).get("images") or []):
        return False
    # A pinned image (tag@digest) follows its tag: the pin is not the tag (#874).
    return all(_tagged(i.get("candidate")) == _tagged(i.get("source")) for i in waiting)


def answering(state):
    """Whether an app is in a state to compare with after an update."""
    if not state:
        return True                      # never seen by the checks yet: readiness decides
    if state.get("state") in ("up", "slow"):
        return True
    return state.get("state") == "off" and state.get("why") in CHECKED_OFF


def candidates(workloads, report, answers):
    """Apps set to update themselves that have a same-tag update waiting and
    are well enough to compare with afterwards, in name order."""
    waiting = {(e.get("ns"), e.get("name")): e for e in (report or {}).get("workloads") or []}
    out = []
    for w in workloads or []:
        if w.get("update_mode") != "auto" or w.get("platform") or w.get("self") or w.get("homestead") \
                or w.get("managed_smb") or w.get("managed_nfs") or w.get("site"):
            continue
        entry = waiting.get((w.get("ns"), w.get("name")))
        if not entry or entry.get("managed") or not same_tag_only(entry):
            continue
        if not w.get("desired") or w.get("ready") != w.get("desired"):
            continue
        if not answering(answers.get(f"{w['ns']}/{w['name']}")):
            continue
        out.append(w)
    return sorted(out, key=lambda w: (w["ns"], w["name"]))


def offered(report, ns, name):
    """What an app's waiting update is, so a cancelled one is known again:
    [container, candidate, remote digest] for each image that has one."""
    entry = next((e for e in (report or {}).get("workloads") or [] if (e.get("ns"), e.get("name")) == (ns, name)), {})
    return sorted([str(i.get("container", "")), str(i.get("candidate", "")), str(i.get("remote_digest", ""))]
                  for i in entry.get("images") or [] if i.get("available"))


def _failed_for_this_window(status, phase, rows, refused=False):
    """Whether a job failed in a way that trying the same update again soon would
    only repeat: it was rolled back, stopped on a snapshot Longhorn had already
    taken on (each try leaves another snapshot behind), or Homestead's own check
    refused the snapshot, such as for a full disk or a share that is stuck."""
    return status == "failed" and (phase in ("rolling-back", "rolled-back") or refused
                                   or phase == "snapshotting" and any(row.get("asked") for row in rows or []))


def _held_said(ref, now):
    """That a job which just failed holds its update off, for its message, or ""."""
    return _until_said(ref, now) if _failed_for_this_window("failed", ref.get("phase"), ref.get("snapshots"), ref.get("refused")) else ""


def _until_said(ref, now):
    if (ref.get("window_closes") or 0) <= now:
        return ""
    return ("While this job stays in the job list, it is not tried again for this app until the update window "
            "closes, unless a newer update appears.")


def _held_here(operations, report, w, now):
    """Whether a person cancelled this app's update in this opening of the
    window (#1716), or it stopped because a snapshot was refused or did
    not become ready or it was rolled back (#1861), and the same update still waits: it is not
    started again until the window closes or a newer update appears. A person can
    install it at any time."""
    said = offered(report, w["ns"], w["name"])
    for o in operations or []:
        view = o.get("auto_update") or {}
        if (o.get("kind") == KIND and (o.get("status") == "cancelled" and view.get("phase") != CALLED_OFF or _failed_for_this_window(
                    o.get("status"), view.get("phase"), view.get("snapshots"), view.get("refused")))
                and (view.get("namespace"), view.get("name")) == (w["ns"], w["name"])
                and (view.get("window_closes") or 0) > now and view.get("offered") == said):
            return True
    return False


def pick(workloads, report, answers, operations, window_open, policy, waits_for=(), now=None):
    """The one app to update now, or None. Nothing while a job of this kind
    runs, or one of waits_for - a rebalance that may be moving the app."""
    if not window_open or policy == "notify_only":
        return None
    # Not finished is any state but these - a job being cancelled is still
    # moving things, as the rebalance's own wait counts it.
    if any(o.get("kind") in (KIND, *waits_for) and o.get("status") not in ("succeeded", "failed", "cancelled")
           for o in operations or []):
        return None
    now = time.time() if now is None else now
    found = [w for w in candidates(workloads, report, answers) if not _held_here(operations, report, w, now)]
    return found[0] if found else None


def _claims_volumes(ns, claims):
    """The Longhorn volumes behind a workload's claims: [(claim, volume)]."""
    out = []
    for claim in claims or []:
        pvc = kget(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{claim}")
        pv_name = (pvc.get("spec") or {}).get("volumeName")
        if not pv_name:
            continue
        pv = kget(f"/api/v1/persistentvolumes/{pv_name}")
        if ((pv.get("spec") or {}).get("csi") or {}).get("driver") == "driver.longhorn.io":
            handle = pv["spec"]["csi"].get("volumeHandle") or pv_name
            if "ReadWriteMany" in pvc["spec"].get("accessModes", []):
                SHARE_HEALTH.check_claim(handle, kget)
            out.append((claim, handle))
    return out


def _snapshot_name(item, index):
    return f"before-update-{item['id'][:12]}-{index}"


def _snapshot_state(row):
    """What Longhorn says of one before-update snapshot: ("ready", ""),
    ("waiting", why) or ("failed", why). A read that fails raises."""
    snap = KUBE.get_optional(f"{LH.API}/namespaces/{LH.LHNS}/snapshots/{row['snapshot']}", read=kget)
    if not snap:
        return "failed", "it is no longer there"
    if (snap.get("spec") or {}).get("volume") != row["volume"]:
        return "failed", "a snapshot of another volume has its name"
    return snapshot_usable(snap.get("status") or {}, bool((snap.get("metadata") or {}).get("deletionTimestamp")))


# Errors Longhorn (v1.13.0, controller/snapshot_controller.go) writes before it
# takes a snapshot, and retries on its own: a wait, not a failure.
_SNAPSHOT_WAITS = (
    (re.compile(r"failed to take snapshot because the volume engine \S+ is not running\. "
                r"Waiting for the volume to be attached"), "Longhorn was still attaching the volume"),
    (re.compile(r"snapshot creation delayed: volume engine \S+ is upgrading from image .* to .*"),
     "Longhorn is upgrading the volume's engine"))


def snapshot_usable(status, deleting=False):
    """("ready", ""), ("waiting", why) or ("failed", why) for a Longhorn
    snapshot's status. Longhorn sets readyToUse and clears error in the same
    step, once the engine holds the snapshot; an error written after that, such
    as "snapshot deletion delayed", leaves it ready. One marked removed, or
    being deleted, never counts. Any other error before it is ready is taken as
    final, though Longhorn may retry a failed create: the update waits for the
    next window rather than for a guess."""
    if status.get("markRemoved") or deleting:
        return "failed", "it was removed"
    if status.get("readyToUse") is True:
        return "ready", ""
    error = str(status.get("error") or "")
    if not error:
        return "waiting", ""
    if not status.get("creationTime"):
        for pattern, why in _SNAPSHOT_WAITS:
            if pattern.fullmatch(error):
                return "waiting", why
    return "failed", error


def _not_updated(ref, now, why):
    """Stop before the install, saying when the update is tried again."""
    held = _held_said(ref, now)
    return "failed", 10, f"Nothing was updated: {why}" + (f". {held}" if held else "")


def _take_snapshots(ref, to, now):
    """Ask for each snapshot once, then look at them all: None once every one is
    ready, else this round's answer. Between rounds nothing is held: what was
    asked for is saved, so a restart goes on waiting."""
    rows = ref.get("snapshots") or []
    asking = [row for row in rows if not row.get("asked")]
    for row in asking:
        try:
            longhorn_snapshot(row["volume"], row["snapshot"],
                              {names.key("before-update"): f"{ref['namespace']}/{ref['name']}"})
        except Exception as error:
            # One that is there already was asked for before a restart; it is looked at like any other.
            if "409" not in str(error) and "already exists" not in str(error).lower():
                # A full disk stays full for a while. Anything else, such as a request that failed
                # or a storage recovery that is running, is tried again soon.
                ref["refused"] = isinstance(error, RECOVERY_SPACE.NoSpace)
                return _not_updated(ref, now, f"the snapshot of {row['claim']} could not be made ({str(error)[:160].rstrip('.')})")
        row["asked"] = True
    if asking:
        to("snapshotting")          # the wait counts from here
    late = now - ref.get("phase_at", now) > SNAPSHOT_WAIT
    waiting = []
    for row in rows:
        try:
            state, why = _snapshot_state(row)
        except Exception as error:
            if not late:
                raise               # asked again next round, as any failed read
            return _not_updated(ref, now, f"the snapshot of {row['claim']} could not be checked ({str(error)[:160]})")
        if state == "failed":
            return _not_updated(ref, now, f"the snapshot of {row['claim']} failed ({why[:160]})")
        if state == "waiting":
            waiting.append((row["claim"], why))
    if not waiting:
        for row in rows:
            row["ready"] = True
        return None
    claims = ", ".join(claim for claim, _ in waiting)
    noun, was = ("snapshot", "was") if len(waiting) == 1 else ("snapshots", "were")
    if late:
        why = next((why for _, why in waiting if why), "")
        return _not_updated(ref, now, f"the {noun} of {claims} {was} not ready after {SNAPSHOT_WAIT // 60} minutes"
                            + (f" ({why})" if why else ""))
    return "running", 10, f"Waiting for the {noun} of {claims} to be ready"


def _images(dep):
    return {c["name"]: c.get("image", "") for c in updates._pod_containers(dep)}


def _runs(dep, wanted):
    """Whether the app's containers have these images. A pinned one goes by its
    digest: an admission webhook may put another registry in front of it."""
    build = lambda image: str(image or "").rsplit("@", 1)[-1]
    images = _images(dep)
    return all(build(images.get(name)) == build(image) for name, image in wanted.items())


def _gone(ref, dep):
    """That the app the job began with is no longer there, or ""."""
    if not dep or dep["metadata"].get("deletionTimestamp"):
        return f"{ref['name']} was removed"
    if ref.get("uid") and dep["metadata"].get("uid") != ref["uid"]:
        return f"{ref['name']} was removed and made again"
    return ""


def _called_off(ref, dep):
    """Why the app should no longer be updated although its update still waits, or
    "": a person changed it since the job began. dep is the Deployment as it is
    now, None when it is gone."""
    app = ref["name"]
    gone = _gone(ref, dep)
    if gone:
        return gone
    if int(dep["spec"].get("replicas", 1) or 0) == 0:
        return f"{app} is stopped"
    if mode(dep["metadata"].get("annotations")) != "auto":
        return f"automatic updates were switched off for {app}"
    # Not known in a job saved by an earlier version.
    if ref.get("images") and _images(dep) != ref["images"]:
        return f"the image of {app} was changed"
    return ""


def _call_off(ref, why):
    """End without installing. Not a failure, so no alert, and not a cancel of the
    update, so pick does not hold it off: the app is updated as usual once it can be."""
    ref["phase"] = CALLED_OFF
    return "cancelled", 100, f"Nothing was updated: {why}"


# Restart marks, and the one each update and roll-back writes: none changes what a person set.
_RESTARTS = ("kubectl.kubernetes.io/restartedAt",)


def _settings(dep):
    """The Deployment's spec as a person sets it, less what the job looks at
    on its own: replicas (stopped), images (another image) and restart marks."""
    spec = copy.deepcopy(dep.get("spec") or {})
    spec.pop("replicas", None)
    template = spec.get("template") or {}
    meta = template.get("metadata") or {}
    notes = meta.get("annotations") or {}
    for mark in (names.key("restartedAt"), names.key("update-rollout-at"), *_RESTARTS):
        notes.pop(mark, None)
    if not notes:
        meta.pop("annotations", None)       # none, or only marks: the same
    for container in (template.get("spec") or {}).get("containers") or []:
        container.pop("image", None)
    for container in (template.get("spec") or {}).get("initContainers") or []:
        container.pop("image", None)
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:32]


def _moved_at(dep):
    """When Homestead last moved the app to a host, from the mark a move writes."""
    template = (dep.get("spec") or {}).get("template") or {}
    return ((template.get("metadata") or {}).get("annotations") or {}).get(names.key("movedAt"))


def _hold_mark(dep):
    return ((dep.get("metadata") or {}).get("annotations") or {}).get(names.key("held-for-power")) or ""


def _held_for_host(ref, dep):
    """Stopped by Homestead for a host restart or a UPS hold (homestead_power_hold,
    homestead_app_hold): marked so, in the same write that stops it. A person's
    Start leaves the mark on, so a mark the app was seen running with, or had
    before the update, names no hold now: a stop with it is a person's."""
    mark = _hold_mark(dep)
    return bool(mark) and mark not in (ref.get("stale_marks") or ()) and int(dep["spec"].get("replicas", 1) or 0) == 0


def _stopped_by_schedule(ref, dep):
    """Whether the app's own schedule stopped it after the update was installed."""
    meta = dep.get("metadata") or {}
    last = SCHEDULES.results().get(f"app:{meta.get('namespace')}/{meta.get('name')}") or {}
    return last.get("action") == "stop" and last.get("ok") and (last.get("at") or 0) >= (ref.get("updated_at") or 0) - 60


def _left_alone(ref, dep, now):
    """The job's answer when a person changed the app after the update was
    installed, or None: their change stands, so nothing is rolled back over it,
    and it is no failed update, so no alert. dep is the Deployment as it is now,
    None when it is gone.

    Stopped is replicas 0 in its spec, which somebody set: an app that fails
    still asks for its replicas and has no ready pod. The job ends at once, so
    an app started again later is not watched; one started again before the job
    looks is watched on as if nothing had happened. A stop by a schedule is one
    someone set up, so it is the same. Homestead's own stop for a host restart
    is not a change: None, and the watch waits for it (_held_answer)."""
    app, held = ref["name"], ""
    why = _gone(ref, dep)
    if why:
        why += "."
    elif _held_for_host(ref, dep):
        return None
    elif int(dep["spec"].get("replicas", 1) or 0) == 0:
        by, start = (" by its schedule", "the schedule starts it") if _stopped_by_schedule(ref, dep) \
            else ("", "you start it")
        why = f"{app} was stopped{by}. It is left stopped, on the new version, and is not rolled back if it fails once {start}."
    elif not _runs(dep, ref.get("installed") or {}):     # unknown in a job saved by an earlier version
        why = f"the image of {app} was changed. It keeps the image it was given."
        held = _until_said(ref, now)       # put back to the old one, the same update waits again
    elif ref.get("settings") and _settings(dep) != ref["settings"]:
        moved = _moved_at(dep) != ref.get("moved_at")
        why = (f"{app} was moved to another host" if moved else f"{app} was changed") + \
            " after the update was installed. It is left as it was changed, and is not rolled back."
    else:
        return None
    if not held:
        ref["phase"] = CALLED_OFF
    said = [f"The new version of {app} was never checked, because {why}", _snapshots_said(ref), held]
    return "cancelled", 100, " ".join(part for part in said if part)


def _held_answer(ref, dep, to, now):
    """While Homestead holds the app for its host, the job waits; the held time
    does not count. Once Homestead starts it, the new version gets its whole
    watch again, roll-back and alert included. Held past the update window or
    HOLD_WAIT, the job ends without a roll-back: nothing was checked."""
    app = ref["name"]
    mark = _hold_mark(dep or {})
    if mark and mark not in (ref.get("stale_marks") or ()) and int(dep["spec"].get("replicas", 1) or 0) > 0:
        ref["stale_marks"] = [*(ref.get("stale_marks") or ()), mark]      # started by a person
    if dep and not _gone(ref, dep) and _held_for_host(ref, dep):
        since = ref.get("held_since")
        if not since:
            to("watch", held_since=now)
            since = now
        closes = ref.get("window_closes") or 0
        if now - since > HOLD_WAIT or (closes and now > closes):
            ref["phase"] = CALLED_OFF
            said = [f"The new version of {app} was not checked, because its host was restarted and Homestead "
                    f"stopped {app} for it. It is not rolled back, and is not watched when Homestead starts it again.",
                    _snapshots_said(ref)]
            return "cancelled", 100, " ".join(part for part in said if part)
        return "running", 60, f"{app} is stopped while its host restarts. The new version is checked once it runs again."
    if ref.get("held_since"):
        to("watch", held_since=None, updated_at=now, rolled_at=None, generation=None)
    return None


def _rolled_out(dep):
    spec, st = dep.get("spec") or {}, dep.get("status") or {}
    want = int(spec.get("replicas", 1) or 0)
    return (want > 0 and int(st.get("observedGeneration") or 0) >= int((dep.get("metadata") or {}).get("generation") or 0)
            and int(st.get("updatedReplicas") or 0) == want and int(st.get("readyReplicas") or 0) == want
            and int(st.get("availableReplicas") or 0) == want and int(st.get("replicas") or 0) == want)


def resolve(item, checkpoint, now=None):
    """Move one auto-update job on a step: (status, progress, message)."""
    now = now or time.time()
    ref = item["ref"]
    ns, name = ref["namespace"], ref["name"]
    path = f"/apis/apps/v1/namespaces/{ns}/deployments/{name}"
    phase = ref.get("phase", "snapshot")

    def to(next_phase, **changes):
        ref.update(changes, phase=next_phase, phase_at=now)
        checkpoint(item)

    if phase == "snapshot":
        dep = KUBE.get_optional(path, read=kget)
        why = _called_off(ref, dep)
        if why:
            return _call_off(ref, why)
        claims = sorted({(v.get("persistentVolumeClaim") or {}).get("claimName")
                         for v in dep["spec"]["template"]["spec"].get("volumes") or []} - {None, ""})
        try:
            volumes = _claims_volumes(ns, claims)
        except SHARE_HEALTH.Blocked as error:
            ref["refused"] = True
            return _not_updated(ref, now, str(error).rstrip("."))
        planned = [{"claim": c, "volume": v, "snapshot": _snapshot_name(item, i)} for i, (c, v) in enumerate(volumes)]
        to("snapshotting", snapshots=planned, skipped=[c for c in claims if c not in {p["claim"] for p in planned}],
           images=_images(dep), uid=dep["metadata"].get("uid", ""))
        phase = "snapshotting"
    if phase == "snapshotting":
        answer = _take_snapshots(ref, to, now)
        if answer and answer[0] == "failed":
            # Stopping or removing the app can be what failed its snapshot.
            try:
                why = _called_off(ref, KUBE.get_optional(path, read=kget))
            except Exception:
                why = ""            # cannot tell: the failure is what is known
            if why:
                return _call_off(ref, why)
        if answer:
            return answer
        to("update")
        return "running", 25, "Snapshots taken. Installing the update."
    if phase == "update":
        to("updating")
        phase = "updating"
    if phase == "updating":
        try:
            prepared = updates.prepare_update(ns, name)
        except Exception as error:
            if "no image update" in str(error) and ref.get("before"):
                to("watch", updated_at=ref.get("updated_at") or now)   # committed before a restart
                return "running", 50, "Update installed. Waiting for the new pods."
            if "no image update" in str(error):
                return "succeeded", 100, f"{name} is already up to date, so nothing was changed"
            dep = KUBE.get_optional(path, read=kget)
            # With before saved, the install may have been sent: only an app still on its old image was not updated.
            if not ref.get("before") or dep and _images(dep) == ref.get("images"):
                why = _called_off(ref, dep)
                if why:
                    return _call_off(ref, why)
            if not isinstance(error, ValueError):
                raise
            if isinstance(error, SHARE_HEALTH.Blocked):
                ref["refused"] = True       # each try would leave its snapshots behind
                return "failed", 25, _not_updated(ref, now, str(error)[:200].rstrip("."))[2]
            return "failed", 25, f"Nothing was updated: {str(error)[:200]}"
        # The app as it is now. The install below is refused if it changes after this
        # read (its resourceVersion), and the next round looks again.
        why = _called_off(ref, prepared["current"])
        if why:
            return _call_off(ref, why)
        if any(i.get("candidate") != i.get("source") for i in _waiting(prepared)):
            return "failed", 25, "Nothing was updated: the waiting update is a new version, which waits for someone to choose it"
        if any(not row.get("ready") for row in ref.get("snapshots") or []):
            # Saved by a version that did not look at its snapshots (#1861), and not installed yet.
            to("snapshotting")
            return "running", 10, "Checking the snapshots before installing the update"
        to("updating", before=prepared["before"], installed=_images(prepared["proposed"]),
           stale_marks=[mark for mark in [_hold_mark(prepared["current"])] if mark])
        updates.commit_prepared(prepared)
        _refresh(ns, name)
        to("watch", updated_at=now)
        return "running", 50, "Update installed. Waiting for the new pods."
    if phase == "watch":
        dep = KUBE.get_optional(path, read=kget)
        held = _held_answer(ref, dep, to, now)
        if held:
            return held
        if dep and not _gone(ref, dep) and not ref.get("settings"):
            # As the API server stored it, with what admission webhooks add: the first look after the
            # install. What changes after this is a person's (or a schedule's, or a move's).
            to("watch", settings=_settings(dep), moved_at=_moved_at(dep))
        left = _left_alone(ref, dep, now)
        if left:
            return left
        if not ref.get("rolled_at"):
            if _rolled_out(dep):
                to("watch", rolled_at=now, generation=dep["metadata"].get("generation"))
                return "running", 70, "The new pods are ready. Waiting for it to answer."
            if now - ref.get("updated_at", now) > ROLLOUT_WAIT:
                # Starts after (#746): new pods waiting in their start gate are
                # waiting for an app they need, not broken by the update; the
                # old image would wait just the same. They get the gate's own
                # timeout on top, then the job fails without rolling back.
                gate = START_ORDER.waiting_in_gate(dep, kget)
                if gate:
                    apps = ", ".join(gate[0])
                    if now - ref.get("updated_at", now) <= ROLLOUT_WAIT + gate[1]:
                        return "running", 55, f"The new pods are waiting for {apps} (Starts after)"
                    return ("failed", 100, f"Not rolled back: its new pods are still waiting for {apps} (Starts after), "
                            f"which the previous image would wait for too. They start once {apps} is ready. "
                            f"{_snapshots_said(ref)}")
                return _roll_back(item, to, now, f"its new pods were not ready after {ROLLOUT_WAIT // 60} minutes")
            return "running", 55, "Waiting for the new pods to be ready"
        if not _rolled_out(dep):
            # Restarted by hand, or stopped and started between two looks: not a failure, so its
            # pods get their time again. A few times only, as a program may keep changing it.
            again = ref.get("again") or 0
            if again < 3 and ref.get("generation") not in (None, dep["metadata"].get("generation")):
                to("watch", rolled_at=None, updated_at=now, again=again + 1)
                return "running", 55, "The app was restarted or changed. Waiting for its pods to be ready."
            return _roll_back(item, to, now, "its new pods stopped being ready")
        state = uptime_report().get(f"{ns}/{name}") or {}
        last = state.get("last") or {}
        fresh = (last.get("at") or 0) > ref["rolled_at"]
        if state.get("state") == "off" or not state:
            if now - ref["rolled_at"] >= STEADY:
                return _done(item, "it has stayed ready (it has no answer check)")
            return "running", 80, "Ready. Making sure it stays up."
        if fresh and state.get("state") in ("up", "slow"):
            return _done(item, "it is answering again")
        if fresh and state.get("state") == "down":
            return _roll_back(item, to, now, f"it stopped answering ({last.get('error') or 'no answer'})")
        if now - ref["rolled_at"] > ANSWER_WAIT:
            return _roll_back(item, to, now, f"it did not answer within {ANSWER_WAIT // 60} minutes of starting")
        return "running", 85, "Waiting for it to answer"
    if phase in ("rolling-back", "rolled-back"):     # the second: stopped before its result was saved
        return _roll_back(item, to, now, ref.get("why") or "it failed after the update")
    return "failed", item.get("progress", 0), f"Unknown step {phase}"


def _refresh(ns, name):
    """Containers shows the new image, not a waiting update."""
    refresh = getattr(updates, "refresh_soon", None)
    if refresh:
        refresh(ns, name)


def _waiting(prepared):
    """What prepare_update will install: [{candidate, source}] per changed container."""
    current = {c["name"]: c.get("image", "") for c in updates._pod_containers(prepared["current"])}
    tracked_before = updates._annotation_json(prepared["current"], updates.TRACKED)
    tracked_after = updates._annotation_json(prepared["proposed"], updates.TRACKED)
    out = []
    for c in updates._pod_containers(prepared["proposed"]):
        if c.get("image") == current.get(c["name"]):
            continue
        # sources: what it followed, also when no record said so yet (#1867).
        source = (prepared.get("sources") or tracked_before).get(c["name"]) or current.get(c["name"], "")
        candidate = tracked_after.get(c["name"], "")
        out.append({"candidate": _tagged(candidate), "source": _tagged(source)})
    return out


def _tagged(ref):
    """An image reference without its digest: what tag it follows."""
    return re.sub(r"@sha256:[0-9a-f]{64}$", "", str(ref or ""))


def _snapshots_said(ref):
    snaps = ref.get("snapshots") or []
    if not snaps:
        return "It has no Longhorn volumes to snapshot." if not ref.get("skipped") else \
            f"{', '.join(ref['skipped'])} {'is' if len(ref['skipped']) == 1 else 'are'} not on Longhorn, so not snapshotted."
    for row in snaps:
        if not row.get("ready"):      # installed by a version that did not look (#1861)
            try:
                row["ready"] = _snapshot_state(row)[0] == "ready"
            except Exception:
                pass                  # said as not confirmed
    ready = [f"{s['claim']} ({s['snapshot']})" for s in snaps if s.get("ready")]
    unsure = [s["claim"] for s in snaps if not s.get("ready")]
    return " ".join(
        (["Snapshots from before the update: " + ", ".join(ready) + "."] if ready else [])
        + ([f"No usable snapshot from before the update could be confirmed for {', '.join(unsure)}."] if unsure else []))


def _rolled_back(ref, dep):
    """Whether the job's own roll-back is in place: every container has the image saved for it."""
    return bool(ref.get("before")) and not _gone(ref, dep) and _runs(dep, ref["before"])


def _roll_back(item, to, now, why):
    ref = item["ref"]
    if ref.get("phase") != "rolled-back":
        if ref.get("phase") != "rolling-back":
            to("rolling-back", why=why)
        path = f"/apis/apps/v1/namespaces/{ref['namespace']}/deployments/{ref['name']}"
        dep = KUBE.get_optional(path, read=kget)
        # Sent before a restart, or its reply was lost: the app has its old image. Rolling
        # back once more would put the new one back, as each roll-back can be undone.
        if not dep or not _rolled_back(ref, dep):
            left = _left_alone(ref, dep, now)
            if left:
                return left
            try:
                prepared = updates.prepare_rollback(ref["namespace"], ref["name"])
                # Read again for the write, which is refused if the app changes after this read.
                left = _left_alone(ref, prepared["current"], now)
                if left:
                    return left
                updates.commit_prepared(prepared)
                _refresh(ref["namespace"], ref["name"])
            except ValueError as error:
                if "does not change" not in str(error):
                    return ("failed", 100, f"The update failed ({why}), and rolling back did not work either: "
                            f"{str(error)[:160]}. Roll it back from Containers. {_snapshots_said(ref)}")
        to("rolled-back")
    said = _snapshots_said(ref)
    if any(row.get("ready") for row in ref.get("snapshots") or []):
        said += " Restore them from Data Protection if the update changed its data."
    held = _held_said(ref, now)
    if held:
        said += f" {held} You can still install it from Containers."
    return "failed", 100, f"Rolled back: after the update {why}. The previous image is running again. {said}"


def _done(item, how):
    return "succeeded", 100, f"Updated; {how}. {_snapshots_said(item['ref'])}"


def tidy(operations):
    """After updates that worked, keep only the newest before-update snapshots
    of their volumes. The leader runs it outside any job, as removing a
    snapshot is a job of its own. Each job once: the list keeps finished jobs
    for a while, and asking Longhorn about them every minute is waste. After
    a restart each is tidied once more, which finds nothing to do."""
    for op in operations or []:
        summary = op.get("auto_update") or {}
        if op.get("kind") != KIND or op.get("status") != "succeeded" or op.get("id") in _tidied:
            continue
        if op.get("id"):
            _tidied.add(op["id"])
        for row in summary.get("snapshots") or []:
            try:
                _prune(row["volume"], row["snapshot"])
            except Exception:
                pass      # tidying never fails anything


def _prune(volume, keep_name):
    """Keep the newest KEEP_SNAPSHOTS before-update snapshots of a volume. One
    that failed or never became ready takes no place from one that can be used."""
    rows = [s for s in snapshot_list(volume) or [] if str(s.get("name", "")).startswith("before-update-")
            and not s.get("removed") and not s.get("deleting")]
    rows.sort(key=lambda s: (snapshot_usable({"readyToUse": s.get("ready", True), "error": s.get("error")})[0] == "ready",
                             s.get("created") or ""), reverse=True)
    for old in rows[KEEP_SNAPSHOTS:]:
        if old["name"] != keep_name:
            snapshot_prune(volume, old["name"])


# The steps before anything is installed: a cancel then only ends the job (#1716).
BEFORE_INSTALL = ("snapshot", "snapshotting")


def _stuck(item):
    """It needs attention (homestead_job_errors): its steps get no status, so
    it may never end by itself, and a person must be able to let it go."""
    return bool((item.get(ERRORS.KEY) or {}).get("attention"))


def cancel_block(item):
    """From installing until the app answers or is rolled back, the job is what
    rolls a failed update back: a cancel would end that, so none is offered,
    unless the job is stuck."""
    if (item.get("ref") or {}).get("phase", "snapshot") in BEFORE_INSTALL or _stuck(item):
        return ""
    return ("The update is being installed and checked, and Homestead rolls the app back if the new version fails. "
            "Cancelling would stop that, so this job ends by itself once the app answers or has been rolled back.")


def cancel_plan(item):
    if (item.get("ref") or {}).get("phase", "snapshot") not in BEFORE_INSTALL:
        # Only a stuck job gets here (cancel_block).
        return {"mode": "forget", "keeps": [
            "Homestead stops watching the update and does not roll the app back. The update may or may not be "
            "installed, and a roll-back already sent may have landed. Check which version runs and that the app "
            "works. Its snapshots from before the update are under Data Protection."]}
    return {"mode": "stop", "action": "Stop the update",
            "undo": ["The update is not installed. While this job stays in the job list, it is not tried again for "
                     "this app until the update window closes, unless a newer update appears."],
            "keeps": ["Snapshots already taken stay, under Data Protection"]}


def register(ops):
    """The job store's entry for an automatic update (#622)."""
    ops.RESOLVERS[KIND] = lambda item: resolve(item, ops.checkpoint)
    ops.CANCEL_BLOCKS[KIND] = cancel_block
    # Before install the job has written nothing; ending it is all a cancel does.
    ops.CANCELLERS[KIND] = (cancel_plan, lambda item, options: (
        "Stopped before the update was installed" if (item.get("ref") or {}).get("phase", "snapshot") in BEFORE_INSTALL
        else "Homestead stopped watching this update. It does not roll the app back"))
