"""Replacement reclass stages under construction; not yet a registered resolver.

Reuse reclass manifests and the shared operation store. Do not enable this engine
until cutover, restart admission, cancellation and reviewed recovery are wired.
"""
import copy
import re
import time

import homestead_kube as KUBE
import homestead_reclass as RC
import homestead_storage_journal as JOURNAL
import homestead_rollout_capacity as ROLLOUT

CLOCK = time.time
# How long each wait may last before the move is held for review, naming what
# it waited for. A hold keeps everything as it is; nothing waits for ever.
MINUTE = 60
WAITS = {
    "quiesce": (10 * MINUTE, "workload controllers to finish stopping"),
    "source-pods": (10 * MINUTE, "pods using the volume to end"),
    # As the legacy engine's START_LIMIT: a copy pod that has not started by then
    # never will (its new volume could not be made or attached).
    "copy-start": (10 * MINUTE, "the copy pod to start"),
    "copy-run": (None, "the copy to finish"),   # 1 h + 2 min per GiB, see _limit
    "helper-removal": (10 * MINUTE, "the copy helper and its pods to be removed"),
    "temporary-finalizers": (10 * MINUTE, "the temporary claim's finalizers"),
    "source-finalizers": (10 * MINUTE, "the original claim's finalizers"),
    "binding": (10 * MINUTE, "the replacement claim to bind to the copied volume"),
    "readiness": (15 * MINUTE, "workloads to become ready"),
    "rollback-readiness": (30 * MINUTE, "the workloads, already started again on the original volume, to report ready"),
}


def _limit(item, what):
    limit = WAITS[what][0]
    if limit is None:
        limit = 60 * MINUTE + 2 * MINUTE * -(-RC._bytes(item["ref"]["size"]) // RC.GiB)
    return limit


def _wait(item, what, progress, message):
    """A bounded wait; storage_workflow.step holds the move once it is overdue.

    The clock starts on the first poll that sees this wait, and starts again
    when the move makes progress or a person retries the step."""
    ref = item["ref"]
    if (ref.get("storage_wait") or {}).get("what") != what:
        ref["storage_wait"] = {"what": what, "since": CLOCK(), "limit": _limit(item, what)}
    item["_waited"] = message
    return "running", progress, message


def overdue(item, message):
    """The hold message for a wait past its deadline, else None."""
    wait = item["ref"].get("storage_wait") or {}
    if wait.get("what") not in WAITS or CLOCK() - wait.get("since", CLOCK()) <= wait.get("limit", 0):
        return None
    return (f"Stopped waiting after {int(wait['limit'] // MINUTE)} min for {WAITS[wait['what']][1]} ({message}). "
            "The move is held for review. Nothing was deleted, and the original data is kept.")


def _receipt(item, step):
    return next((e for e in item["ref"].get("storage_writes", []) if e["step"] == step), None)


def _path(ns, kind, name):
    groups = {"Deployment": "apps/v1", "StatefulSet": "apps/v1", "CronJob": "batch/v1", "VirtualMachine": "kubevirt.io/v1"}
    plurals = {"Deployment": "deployments", "StatefulSet": "statefulsets", "CronJob": "cronjobs", "VirtualMachine": "virtualmachines"}
    return f"/apis/{groups[kind]}/namespaces/{ns}/{plurals[kind]}/{name}"


def stopped(item, writer):
    """Verify every confirmed stop, including the workload's copy hold."""
    ref = item["ref"]
    known = set()
    for consumer in ref["consumers"]:
        path = _path(ref["namespace"], consumer["kind"], consumer["name"])
        entry = _receipt(item, "stop:" + ("PUT" if consumer["kind"] == "VirtualMachine" else "PATCH") + ":" + path)
        if not entry:
            raise JOURNAL.Held("A workload stop has no confirmed receipt")
        obj = writer.observe(entry)
        spec = obj["spec"]
        if consumer["kind"] in ("Deployment", "StatefulSet"):
            if spec.get("replicas") != 0:
                raise JOURNAL.Held("A workload restarted during the storage move")
        elif consumer["kind"] == "CronJob":
            if spec.get("suspend") is not True:
                raise JOURNAL.Held("A scheduled workload was resumed during the storage move")
        elif spec.get("runStrategy") != "Halted":
            raise JOURNAL.Held("A VM restarted during the storage move")
        if consumer["kind"] != "CronJob" and obj["metadata"].get("annotations", {}).get("homestead.io/storage-copy-job") != item["id"]:
            raise JOURNAL.Held("A workload's storage-copy hold was changed")
        known.add((consumer["kind"], consumer["name"]))
    observed = {(c["kind"], c["name"]) for c in RC.consumers(ref["namespace"], ref["claim"])}
    if observed != known:
        raise JOURNAL.Held("The set of workloads using the source changed during the move")


def quiescent(item, writer):
    """No pod right now is not proof that a controller finished stopping.

    Wait for observed scale-down, including child ReplicaSets, active CronJob
    executions and VM instances. Never delete those controllers to force a stop.
    Pod/claim checks remain separate and are repeated immediately before writes.
    """
    stopped(item, writer)
    ns = item["ref"]["namespace"]
    def zero_observed(obj):
        meta, status = obj.get("metadata", {}), obj.get("status", {})
        generation, observed = meta.get("generation"), status.get("observedGeneration")
        return (type(generation) is int and generation > 0 and type(observed) is int and observed >= generation and
                all(status.get(key, 0) == 0 for key in ("replicas", "readyReplicas", "availableReplicas")))
    for consumer in item["ref"]["consumers"]:
        kind, name = consumer["kind"], consumer["name"]
        path = _path(ns, kind, name)
        obj = writer.observe(_receipt(item, "stop:" + ("PUT" if kind == "VirtualMachine" else "PATCH") + ":" + path))
        uid = JOURNAL.identity(obj)["uid"]
        if kind in ("Deployment", "StatefulSet"):
            if not zero_observed(obj):
                return False
            if kind == "Deployment":
                sets = RC._items(f"/apis/apps/v1/namespaces/{ns}/replicasets")
                for child in sets:
                    owner = ROLLOUT.controller(child)
                    if owner.get("kind") == "Deployment" and owner.get("uid") == uid:
                        if child.get("spec", {}).get("replicas", 1) != 0 or not zero_observed(child):
                            return False
        elif kind == "CronJob":
            for job in RC._items(f"/apis/batch/v1/namespaces/{ns}/jobs"):
                owner = ROLLOUT.controller(job)
                if owner.get("kind") == "CronJob" and owner.get("uid") == uid and not any(
                        c.get("type") in ("Complete", "Failed") and c.get("status") == "True"
                        for c in job.get("status", {}).get("conditions", [])):
                    return False
        elif KUBE.get_optional(f"/apis/kubevirt.io/v1/namespaces/{ns}/virtualmachineinstances/{name}", read=RC.kget) is not None:
            return False
    return True


def claim(item, name, writer, *, source=False):
    """Pin dynamic binding once, but never accept a replaced/rebound PVC or PV."""
    ref = item["ref"]
    path = f"/api/v1/namespaces/{ref['namespace']}/persistentvolumeclaims/{name}"
    obj = RC.kget(path)
    dest = JOURNAL.target("PUT", path, obj, ref["namespace"])
    writer._check_target(obj, dest)
    meta = JOURNAL.identity(obj)
    if source:
        expected = ref["review_fences"].get(path, {})
    else:
        entry = _receipt(item, "copy-volume")
        if not entry or entry.get("state") != "accepted":
            raise JOURNAL.Held("The new volume has no verified creation receipt")
        expected = entry["after"]
    if meta["uid"] != expected.get("uid") or obj["metadata"].get("deletionTimestamp"):
        raise JOURNAL.Held("A copy volume was replaced or is deleting")
    spec = obj.get("spec", {})
    expected_class = ref["from_class"] if source else ref["target"]
    if (spec.get("storageClassName") != expected_class or spec.get("volumeMode", "Filesystem") != ref["mode"] or
            spec.get("accessModes") != ref["claim_spec"]["accessModes"] or
            RC._bytes(spec.get("resources", {}).get("requests", {}).get("storage")) != RC._bytes(ref["size"])):
        raise JOURNAL.Held("A copy volume's requested storage configuration changed")
    volume = spec.get("volumeName")
    pinned = ref.setdefault("copy_claims", {}).get(name)
    if pinned and pinned.get("pv") and volume != pinned["pv"]:
        raise JOURNAL.Held("A copy volume was rebound to different storage")
    if source and volume != ref["old_pv"]:
        raise JOURNAL.Held("The source no longer uses its reviewed backing volume")
    if volume:
        pv_path = f"/api/v1/persistentvolumes/{volume}"
        pv = RC.kget(pv_path)
        writer._check_target(pv, JOURNAL.target("PUT", pv_path, pv, ref["namespace"]))
        pv_meta = JOURNAL.identity(pv)
        pv_expected = ref["review_fences"].get(pv_path, {}) if source else (pinned or {})
        if source and not pv_expected.get("uid"):
            raise JOURNAL.Held("The source backing volume was not identity-checked in the review")
        owner = pv.get("spec", {}).get("claimRef", {})
        if (pv["metadata"].get("deletionTimestamp") or
                (pv_expected.get("uid" if source else "pv_uid") and pv_meta["uid"] != pv_expected["uid" if source else "pv_uid"]) or
                (owner.get("uid"), owner.get("name"), owner.get("namespace")) != (meta["uid"], name, ref["namespace"])):
            raise JOURNAL.Held("A backing volume identity or ownership changed")
        csi = pv.get("spec", {}).get("csi", {})
        ref["copy_claims"][name] = {"uid": meta["uid"], "pv": volume, "pv_uid": pv_meta["uid"],
                                   "csi_driver": csi.get("driver"), "csi_handle": csi.get("volumeHandle")}
    elif source:
        raise JOURNAL.Held("The source backing volume is unavailable")
    else:
        ref["copy_claims"][name] = {"uid": meta["uid"], "pv": None, "pv_uid": None}
    return obj


def pods(item):
    ref = item["ref"]
    names = {ref["claim"], ref["temp"]}
    return [p for p in RC._items(f"/api/v1/namespaces/{ref['namespace']}/pods")
            if names & RC._claims_in(p.get("spec"))]


def _owned(pod, uid):
    return any(o.get("kind") == "Job" and o.get("uid") == uid and o.get("controller") is True
               for o in pod.get("metadata", {}).get("ownerReferences", []))


def _copy_progress(item, job_uid, copy_pods):
    """Best-effort progress from an exact Job-owned pod, never a label match."""
    for pod in copy_pods:
        if pod.get("status", {}).get("phase") not in ("Running", "Succeeded"):
            continue
        identity = JOURNAL.identity(pod)
        path = f"/api/v1/namespaces/{item['ref']['namespace']}/pods/{pod['metadata']['name']}"
        try:
            output = str(RC.ktext(path + "/log?container=copy&tailLines=40") or "")
            current = RC.kget(path)
        except Exception:
            continue  # inaccessible logs are not a fabricated percentage
        if JOURNAL.identity(current)["uid"] != identity["uid"] or not _owned(current, job_uid):
            raise JOURNAL.Held("The copy progress pod was replaced. Check its Job before continuing.")
        progress = RC.copy_progress(output, RC._bytes(item["ref"]["size"]))
        item["copy"] = progress
        if progress["verifying"]:
            return 70, "Checking the copied data against the original"
        if progress["percent"]:
            return 15 + int(progress["percent"] * .5), f"Copying {progress['percent']}%" + (f" at {progress['speed']}" if progress["speed"] else "")
    item["copy"] = {"percent": None, "speed": "", "verifying": False, "verified": False, "unavailable": True}
    return 35, ("Copy running. Waiting for progress and the checksum check." if any(
        p.get("status", {}).get("phase") == "Running" for p in copy_pods) else
        "Waiting for the copy pod and its volumes. Progress is not available yet.")


def copy_stage(item, checkpoint, admission, *, journal_factory=JOURNAL.Journal, online=False):
    """Make and observe the copy; never stop, roll back or restart on failure.

    Called only after journaled_stop. The caller owns the operations lock and
    turns Held into an inspectable recovery hold, not an automatic retry.
    """
    ref = item["ref"]
    writer = journal_factory(item, RC.kget, RC.ksend, checkpoint)
    writer.check()
    if not online and not quiescent(item, writer):
        return _wait(item, "quiesce", 8, "Waiting for workload controllers to finish stopping before copying")
    claim(item, ref["claim"], writer, source=True)
    job_step = "seed-job" if online else "copy-job"
    known_job = _receipt(item, job_step)
    job_uid = known_job.get("after", {}).get("uid") if known_job else None
    using = pods(item)
    if online:
        using = [pod for pod in using if ref["temp"] in RC._claims_in(pod.get("spec"))]
    foreign = [p for p in using if p.get("status", {}).get("phase") not in RC.FINISHED and not (job_uid and _owned(p, job_uid))]
    if foreign:
        if known_job:
            raise JOURNAL.Held("Another pod is using the copy's data. Check the apps and the copy before continuing.")
        return _wait(item, "source-pods", 8, "Waiting for all source pods to terminate before copying")
    created = _receipt(item, "copy-volume")
    if not created:
        body = {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
                "metadata": {"name": ref["temp"], "namespace": ref["namespace"], "labels": RC.NAMES.labels("reclass", ref["claim"])},
                "spec": {**ref["claim_spec"], "storageClassName": ref["target"],
                         "resources": {"requests": {"storage": ref["size"]}}}}
        writer.write("copy-volume", "POST", f"/api/v1/namespaces/{ref['namespace']}/persistentvolumeclaims", body)
        return "running", 12, "New copy volume created. The original is kept."
    claim(item, ref["temp"], writer)
    if "recovery_disks" in ref and not RC.RECOVER.check_destination(RC.kget, ref):
        return _wait(item, "copy-start", 12, "Waiting for independent replacement replicas to be scheduled")
    if not known_job:
        name, body = RC.job_body(ref["namespace"], ref, **({"online": True} if online else {}))
        body["metadata"].setdefault("annotations", {})["homestead.io/storage-copy-job"] = item["id"]
        # Keep evidence until explicit cleanup. TTL deletion would remove the
        # only verified copy Job before an interrupted handoff is inspected.
        body["spec"].pop("ttlSecondsAfterFinished", None)
        helper = {"metadata": {"namespace": ref["namespace"], "name": name},
                  "spec": {"replicas": 1, "template": body["spec"]["template"]}}
        if admission(helper).get("blocked") is not False:
            raise JOURNAL.Held("The copy helper cannot fit current placement or storage constraints")
        # Admission can take time. Recheck the stopped workloads and both claims
        # afterwards, immediately before the durable create intent.
        if not online and not quiescent(item, writer):
            return _wait(item, "quiesce", 8, "Waiting for workload controllers to finish stopping before copying")
        claim(item, ref["claim"], writer, source=True)
        claim(item, ref["temp"], writer)
        if any(p.get("status", {}).get("phase") not in RC.FINISHED and
               (not online or ref["temp"] in RC._claims_in(p.get("spec"))) for p in pods(item)):
            raise JOURNAL.Held("A workload began using the copy data during admission")
        writer.write(job_step, "POST", f"/apis/batch/v1/namespaces/{ref['namespace']}/jobs", body)
        return "running", 20, "Copy Job created. Waiting for the copy and the checksum check."
    job = writer.observe(known_job)
    state = job.get("status", {})
    failed = any(c.get("type") == "Failed" and c.get("status") == "True" for c in state.get("conditions", []))
    complete = any(c.get("type") == "Complete" and c.get("status") == "True" for c in state.get("conditions", []))
    if failed and "recovery_disks" in ref:
        stage = "Online copy failed. Workloads remain on the original." if online else "Final sync or checksum verification failed. The switch is paused."
        raise JOURNAL.Held(f"{stage} See the {job['metadata']['name']} Job log for file or disk errors. Both volumes are kept.")
    if failed:
        raise JOURNAL.Held("The copy Job failed. Both volumes and the holds on the apps are kept.")
    copy_pods = [p for p in using if _owned(p, job_uid)]
    if not complete or any(p.get("status", {}).get("phase") not in RC.FINISHED for p in copy_pods):
        progress, message = _copy_progress(item, job_uid, copy_pods)
        started = any(p.get("status", {}).get("phase") in ("Running", "Succeeded", "Failed") for p in copy_pods)
        return _wait(item, "copy-run" if started else "copy-start", progress, message)
    if not copy_pods or not all(ref["copy_claims"][n].get("pv") for n in (ref["claim"], ref["temp"])):
        raise JOURNAL.Held("Copy verification evidence or bound volume identity is unavailable")
    verified = False
    for pod in copy_pods:
        if pod.get("status", {}).get("phase") != "Succeeded":
            continue
        path = f"/api/v1/namespaces/{ref['namespace']}/pods/{pod['metadata']['name']}"
        before = JOURNAL.identity(pod)
        log = str(RC.ktext(path + "/log?container=copy&tailLines=40") or "")
        after = RC.kget(path)
        if JOURNAL.identity(after)["uid"] != before["uid"] or not _owned(after, job_uid):
            raise JOURNAL.Held("The copy log's pod identity changed during verification")
        if ("==> seeded" if online else "==> verified") in log.splitlines():
            verified = True
    if not verified:
        raise JOURNAL.Held("The copy Job completed without a verified checksum result")
    if "recovery_disks" in ref and not RC.RECOVER.check_destination(RC.kget, ref, complete=True):
        return _wait(item, "copy-start", 72, "Waiting for all replacement replicas to be healthy")
    ref["online_seed" if online else "copy_verified"] = {"job_uid": job_uid, "claims": copy.deepcopy(ref["copy_claims"])}
    checkpoint(item)
    return "running", 75, "Copy checked. Both volumes are kept for the switch-over."


def _stop_receipt(item, consumer):
    path = _path(item["ref"]["namespace"], consumer["kind"], consumer["name"])
    return _receipt(item, "stop:" + ("PUT" if consumer["kind"] == "VirtualMachine" else "PATCH") + ":" + path)


def restart_proposals(item, writer, *, remaining=False, prefix="restart:", stopped_only=False):
    """Build request-local proposed objects; never put workload secrets in history.

    stopped_only (rollback): a workload this move never stopped is left alone."""
    out = []
    for consumer in item["ref"]["consumers"]:
        path = _path(item["ref"]["namespace"], consumer["kind"], consumer["name"])
        if remaining and _receipt(item, prefix + path):
            _restored(consumer, writer.observe(_receipt(item, prefix + path)))
            continue
        entry = _stop_receipt(item, consumer)
        if not entry and stopped_only:
            continue
        if not entry:
            raise JOURNAL.Held("A restart has no verified stop receipt")
        obj = copy.deepcopy(writer.observe(entry))
        # What the restart is built from, but for its status (#826).
        settled = JOURNAL.settled(obj)
        kind = consumer["kind"]
        if kind in ("Deployment", "StatefulSet"):
            obj["spec"]["replicas"] = consumer["replicas"]
        elif kind == "CronJob":
            obj["spec"]["suspend"] = consumer.get("suspend", False)
        else:
            obj["spec"]["runStrategy"] = consumer["run_strategy"]
        obj["metadata"].get("annotations", {}).pop("homestead.io/storage-copy-job", None)
        obj.pop("status", None)
        obj["metadata"].pop("managedFields", None)
        out.append({"kind": kind, "path": path, "object": obj, "settled": settled})
    return out


def _restored(consumer, obj):
    spec, kind = obj["spec"], consumer["kind"]
    if (obj["metadata"].get("annotations", {}).get("homestead.io/storage-copy-job") or
            (kind in ("Deployment", "StatefulSet") and spec.get("replicas") != consumer["replicas"]) or
            (kind == "CronJob" and spec.get("suspend", False) != consumer.get("suspend", False)) or
            (kind == "VirtualMachine" and spec.get("runStrategy") != consumer["run_strategy"])):
        raise JOURNAL.Held("A restored workload does not match its reviewed restart settings")


def _pv_shape(obj):
    """Binding/reclaim state is checked separately; backing storage must not change."""
    spec = copy.deepcopy(obj.get("spec", {}))
    spec.pop("claimRef", None)
    spec.pop("persistentVolumeReclaimPolicy", None)
    return JOURNAL.digest(spec)


def _checked_pv(writer, name, uid, shape):
    path = f"/api/v1/persistentvolumes/{name}"
    obj = RC.kget(path)
    writer._check_target(obj, JOURNAL.target("PUT", path, obj, writer.ref["namespace"]))
    if (JOURNAL.identity(obj)["uid"] != uid or obj["metadata"].get("deletionTimestamp") or _pv_shape(obj) != shape):
        raise JOURNAL.Held("A volume behind the claim changed during the switch-over, so neither copy is restarted")
    return obj


def _claim_for_cutover(item, writer, name, original_uid, delete_step, create_step=None):
    """Absence is allowed only after our exact delete has an acceptance receipt."""
    path = f"/api/v1/namespaces/{item['ref']['namespace']}/persistentvolumeclaims/{name}"
    obj = writer._get(path)
    deleted, created = _receipt(item, delete_step), _receipt(item, create_step) if create_step else None
    if obj is None:
        if not deleted or created:
            raise JOURNAL.Held("A cutover claim disappeared without the expected receipt")
        return None
    writer._check_target(obj, JOURNAL.target("PUT", path, obj, item["ref"]["namespace"]))
    expected_uid = created["after"]["uid"] if created else original_uid
    if JOURNAL.identity(obj)["uid"] != expected_uid:
        raise JOURNAL.Held("A cutover claim name now belongs to another object")
    if obj["metadata"].get("deletionTimestamp") and (not deleted or created):
        raise JOURNAL.Held("A claim was deleted outside this cutover")
    return obj


def _release_seed_job(item, writer):
    job = _receipt(item, "seed-job")
    if not job:
        return False
    removed = _receipt(item, "delete-seed-job")
    if removed or writer._get(job["target"]["path"]) is None:
        if removed and writer.observe(removed) is not None:
            return True
        return any(_owned(p, job["after"]["uid"]) and p.get("status", {}).get("phase") not in RC.FINISHED
                   for p in pods(item))
    current = writer.observe(job)
    writer.write("delete-seed-job", "DELETE", job["target"]["path"], {"propagationPolicy": "Foreground"},
                 expected=JOURNAL.identity(current), own=True)
    return True


def cutover_stage(item, checkpoint, admission, *, journal_factory=JOURNAL.Journal):
    """One fenced cutover write per poll. Retain both PVs before removing claims.

    A replacement claim is explicitly prebound; the copied PV is never made
    generally available to unrelated claims. An uncertain write stops the entire
    journal. No finalizer removal, rollback, cleanup of data, or restart occurs.
    admission reviews all proposed restarts before the destructive phase begins;
    restart admission must run again after binding and immediately before launch.
    """
    ref = item["ref"]
    writer = journal_factory(item, RC.kget, RC.ksend, checkpoint)
    writer.check()
    if not quiescent(item, writer):
        return _wait(item, "quiesce", 75, "Waiting for workload controllers to finish stopping before cutover")
    proof = ref.get("copy_verified")
    if not proof or proof.get("claims") != ref.get("copy_claims"):
        raise JOURNAL.Held("Cutover needs verified copy and volume-identity evidence")
    if "recovery_disks" in ref and not RC.RECOVER.check_destination(RC.kget, ref, complete=True):
        raise JOURNAL.Held("The replacement no longer has all verified copies. Review its disks before switching.")
    state = ref.get("cutover")
    if not state:
        result = copy_stage(item, checkpoint, lambda _: {"blocked": True})
        if result[1] != 75:
            return result
        if admission(restart_proposals(item, writer)).get("blocked") is not False:
            raise JOURNAL.Held("Post-copy workload placement needs review before cutover")
        # Recheck after slow admission: no writes may rely on the earlier read.
        if not quiescent(item, writer):
            return _wait(item, "quiesce", 75, "Waiting for workload controllers to finish stopping before cutover")
        source = claim(item, ref["claim"], writer, source=True)
        copied = claim(item, ref["temp"], writer)
        if any(p.get("status", {}).get("phase") not in RC.FINISHED for p in pods(item)):
            raise JOURNAL.Held("A pod began using the data before cutover")
        sc_path = f"/apis/storage.k8s.io/v1/storageclasses/{ref['target']}"
        sc = RC.kget(sc_path)
        if JOURNAL.identity(sc) != ref["review_fences"].get(sc_path) or sc["metadata"].get("deletionTimestamp"):
            raise JOURNAL.Held("The destination storage class changed after review")
        old_pv = RC.kget(f"/api/v1/persistentvolumes/{ref['old_pv']}")
        new_pv = RC.kget(f"/api/v1/persistentvolumes/{copied['spec']['volumeName']}")
        if "recovery_disks" in ref:
            # Use the metadata of the same source whose shape fences the release below.
            ref.update(RC.portable_metadata(source))
        state = {"source_uid": JOURNAL.identity(source)["uid"], "temp_uid": JOURNAL.identity(copied)["uid"],
                 "old_pv": ref["old_pv"], "new_pv": copied["spec"]["volumeName"],
                 "old_uid": JOURNAL.identity(old_pv)["uid"], "new_uid": JOURNAL.identity(new_pv)["uid"],
                 "old_shape": _pv_shape(old_pv), "new_shape": _pv_shape(new_pv),
                 "source_shape": JOURNAL.shape(source), "temp_shape": JOURNAL.shape(copied),
                 "reclaim": sc.get("reclaimPolicy", "Delete")}
        if (state["old_uid"], state["new_uid"]) != (proof["claims"][ref["claim"]]["pv_uid"], proof["claims"][ref["temp"]]["pv_uid"]):
            raise JOURNAL.Held("Backing volume identities changed while preparing cutover")
        if state["old_uid"] == state["new_uid"] or state["reclaim"] not in ("Delete", "Retain"):
            raise JOURNAL.Held("The destination is not a distinct volume with a supported reclaim policy")
        ref["cutover"] = state
        checkpoint(item)
    old = _checked_pv(writer, state["old_pv"], state["old_uid"], state["old_shape"])
    new = _checked_pv(writer, state["new_pv"], state["new_uid"], state["new_shape"])
    source = _claim_for_cutover(item, writer, ref["claim"], state["source_uid"], "delete-source", "replacement")
    temporary = _claim_for_cutover(item, writer, ref["temp"], state["temp_uid"], "delete-temporary")
    if ((source is not None and not _receipt(item, "replacement") and JOURNAL.shape(source) != state["source_shape"]) or
            (temporary is not None and JOURNAL.shape(temporary) != state["temp_shape"])):
        raise JOURNAL.Held("A claim's configuration changed during cutover")
    owner = old.get("spec", {}).get("claimRef", {})
    if (owner.get("uid"), owner.get("name"), owner.get("namespace")) != (state["source_uid"], ref["claim"], ref["namespace"]):
        raise JOURNAL.Held("The original backing volume was claimed by something else")
    owner = new.get("spec", {}).get("claimRef", {})
    replacement = _receipt(item, "replacement")
    if not _receipt(item, "reserve-new"):
        valid_owner = (owner.get("uid"), owner.get("name"), owner.get("namespace")) == (state["temp_uid"], ref["temp"], ref["namespace"])
    else:
        valid_owner = ((owner.get("name"), owner.get("namespace")) == (ref["claim"], ref["namespace"]) and
                       owner.get("uid") in ((None, "") if not replacement else (None, "", replacement["after"]["uid"])))
    if not valid_owner:
        raise JOURNAL.Held("The copied backing volume has unexpected claim ownership")
    for step, obj in (("retain-original", old), ("retain-copy", new)):
        if _receipt(item, step) and obj["spec"].get("persistentVolumeReclaimPolicy") != "Retain" and not (step == "retain-copy" and _receipt(item, "restore-policy")):
            raise JOURNAL.Held("A backing volume's Retain protection was changed")
    using = pods(item)
    if any(p.get("status", {}).get("phase") not in RC.FINISHED for p in using):
        raise JOURNAL.Held("A pod is using data from the switch-over. The apps stay held so they can be checked.")
    def patch(step, obj, body):
        path = f"/api/v1/persistentvolumes/{obj['metadata']['name']}"
        # pv-controller writes the volume's status while claims bind and
        # release; settled lets that pass, and nothing else (#826).
        writer.write(step, "PATCH", path, body, expected={**JOURNAL.identity(obj), "settled": JOURNAL.settled(obj)},
                     ctype="application/merge-patch+json")
    if not _receipt(item, "retain-original"):
        # The policy in the very read this PATCH is pinned to (its settled()
        # digest refuses any later change), saved with the write's durable
        # intent: what a rollback may put back. "Retain" means no change.
        state["reclaim_before_retain"] = old["spec"].get("persistentVolumeReclaimPolicy")
        patch("retain-original", old, {"spec": {"persistentVolumeReclaimPolicy": "Retain"}})
        return "running", 77, "Original volume protected with Retain"
    if not _receipt(item, "retain-copy"):
        patch("retain-copy", new, {"spec": {"persistentVolumeReclaimPolicy": "Retain"}})
        return "running", 78, "Copied volume protected with Retain"
    if not _receipt(item, "mark-original"):
        patch("mark-original", old, {"metadata": {"annotations": {RC.OLD_COPY: f"{ref['namespace']}/{ref['claim']}"}}})
        return "running", 79, "Original recorded as the retained recovery copy"
    if old["metadata"].get("annotations", {}).get(RC.OLD_COPY) != f"{ref['namespace']}/{ref['claim']}":
        raise JOURNAL.Held("The original recovery-copy marker changed")
    job_entry = _receipt(item, "copy-job")
    if not job_entry or job_entry["after"]["uid"] != proof["job_uid"]:
        raise JOURNAL.Held("Cutover's copy Job receipt does not match its proof")
    if not _receipt(item, "delete-copy-job"):
        job = writer.observe(job_entry)
        writer.write("delete-copy-job", "DELETE", job_entry["target"]["path"], {"propagationPolicy": "Foreground"}, expected=JOURNAL.identity(job), own=True)
        return "running", 80, "Removing the copy helper. Waiting for its pods to stop."
    if _release_seed_job(item, writer) or writer.observe(_receipt(item, "delete-copy-job")) is not None or using:
        return _wait(item, "helper-removal", 81, "Waiting for the copy helper and all pods naming these claims to be removed")
    if not _receipt(item, "delete-temporary"):
        # This journal created the temporary claim (copy-volume); pv-controller
        # may still update it, so only its uid is pinned (#824). The user's
        # claim (delete-source) keeps uid + resourceVersion.
        writer.write("delete-temporary", "DELETE", f"/api/v1/namespaces/{ref['namespace']}/persistentvolumeclaims/{ref['temp']}", expected=JOURNAL.identity(temporary), own=True)
        return "running", 83, "Releasing the temporary volume claim. Its copied data stays protected."
    if temporary is not None:
        return _wait(item, "temporary-finalizers", 84, "Waiting for the temporary volume claim's finalizers. It is not force-removed")
    if not _receipt(item, "delete-source"):
        writer.write("delete-source", "DELETE", f"/api/v1/namespaces/{ref['namespace']}/persistentvolumeclaims/{ref['claim']}", expected=JOURNAL.identity(source))
        return "running", 85, "Releasing the original volume claim. The original data is kept."
    if source is not None and not replacement:
        return _wait(item, "source-finalizers", 86, "Waiting for the original volume claim's finalizers. It is not force-removed")
    if not _receipt(item, "reserve-new"):
        patch("reserve-new", new, {"spec": {"claimRef": {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
              "namespace": ref["namespace"], "name": ref["claim"], "uid": None, "resourceVersion": None}}})
        return "running", 87, "Copied volume reserved for the original claim name"
    if not replacement:
        body = {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
                "metadata": {"name": ref["claim"], "namespace": ref["namespace"], "labels": ref.get("labels") or {}, "annotations": ref.get("annotations") or {}},
                "spec": {**ref["claim_spec"], "storageClassName": ref["target"], "volumeName": state["new_pv"],
                         "resources": {"requests": {"storage": ref["size"]}}}}
        writer.write("replacement", "POST", f"/api/v1/namespaces/{ref['namespace']}/persistentvolumeclaims", body)
        return "running", 88, "Replacement claim created for the verified copied volume"
    spec = source.get("spec", {})
    if (spec.get("volumeName") != state["new_pv"] or spec.get("storageClassName") != ref["target"] or
            spec.get("accessModes") != ref["claim_spec"]["accessModes"] or spec.get("volumeMode", "Filesystem") != ref["mode"] or
            RC._bytes(spec.get("resources", {}).get("requests", {}).get("storage")) != RC._bytes(ref["size"])):
        raise JOURNAL.Held("The replacement claim does not point at the copied volume")
    if source.get("status", {}).get("phase") != "Bound" or owner.get("uid") != replacement["after"]["uid"]:
        return _wait(item, "binding", 89, "Waiting for exact replacement claim and backing volume binding")
    if not _receipt(item, "restore-policy"):
        patch("restore-policy", new, {"spec": {"persistentVolumeReclaimPolicy": state["reclaim"]}})
        return "running", 90, "New volume bound. The destination's reclaim policy is restored."
    if new["spec"].get("persistentVolumeReclaimPolicy") != state["reclaim"]:
        raise JOURNAL.Held("Destination reclaim policy changed after cutover")
    ref["cutover_complete"] = True
    checkpoint(item)
    return "running", 91, "Storage switch-over finished. The apps stay stopped until a new check allows them to restart."


def bound_destination(item, writer):
    """Storage checks repeated before every restart, including after slow admission."""
    ref, state = item["ref"], item["ref"].get("cutover")
    if not ref.get("cutover_complete") or not state or not _receipt(item, "restore-policy"):
        raise JOURNAL.Held("The storage switch-over is not finished, so the apps must stay held")
    old = _checked_pv(writer, state["old_pv"], state["old_uid"], state["old_shape"])
    new = _checked_pv(writer, state["new_pv"], state["new_uid"], state["new_shape"])
    receipt = _receipt(item, "replacement")
    if not receipt or receipt.get("state") != "accepted":
        raise JOURNAL.Held("Replacement claim creation is not confirmed")
    current = _claim_for_cutover(item, writer, ref["claim"], state["source_uid"], "delete-source", "replacement")
    spec = current.get("spec", {})
    if (current.get("status", {}).get("phase") != "Bound" or spec.get("volumeName") != state["new_pv"] or
            spec.get("storageClassName") != ref["target"] or spec.get("accessModes") != ref["claim_spec"]["accessModes"] or
            spec.get("volumeMode", "Filesystem") != ref["mode"] or
            RC._bytes(spec.get("resources", {}).get("requests", {}).get("storage")) != RC._bytes(ref["size"])):
        raise JOURNAL.Held("Replacement storage binding or configuration is no longer ready")
    for obj, uid, name in ((old, state["source_uid"], ref["claim"]), (new, receipt["after"]["uid"], ref["claim"])):
        owner = obj["spec"].get("claimRef", {})
        if (owner.get("uid"), owner.get("name"), owner.get("namespace")) != (uid, name, ref["namespace"]):
            raise JOURNAL.Held("Backing storage ownership changed before restart")
    if (old["spec"].get("persistentVolumeReclaimPolicy") != "Retain" or
            old["metadata"].get("annotations", {}).get(RC.OLD_COPY) != f"{ref['namespace']}/{ref['claim']}" or
            new["spec"].get("persistentVolumeReclaimPolicy") != state["reclaim"]):
        raise JOURNAL.Held("Storage protection changed before restart")
    if "recovery_disks" in ref and not RC.RECOVER.check_destination(RC.kget, ref, complete=True):
        raise JOURNAL.Held("The replacement needs all of its verified copies before restarting workloads.")


def _started_owner(pod, item):
    """Follow exact controller UIDs, not app labels, for already restarted pods."""
    ns = item["ref"]["namespace"]
    accepted = {e["after"]["uid"] for e in item["ref"].get("storage_writes", [])
                if e["step"].startswith("restart:") and e.get("state") == "accepted"}
    versions = {"ReplicaSet": ("apps/v1", "replicasets"), "Job": ("batch/v1", "jobs"),
                "VirtualMachineInstance": ("kubevirt.io/v1", "virtualmachineinstances")}
    obj = pod
    for _ in range(4):
        owners = [o for o in obj.get("metadata", {}).get("ownerReferences", []) if o.get("controller") is True]
        if len(owners) != 1 or not owners[0].get("uid"):
            return False
        owner = owners[0]
        if owner["uid"] in accepted:
            return True
        if owner.get("kind") not in versions:
            return False
        version, plural = versions[owner["kind"]]
        name = owner.get("name", "")
        if not isinstance(name, str) or not re.fullmatch(JOURNAL.NAME, name):
            return False
        obj = RC.kget(f"/apis/{version}/namespaces/{ns}/{plural}/{name}")
        if JOURNAL.identity(obj)["uid"] != owner["uid"] or obj["metadata"].get("namespace") != ns:
            return False
    return False


def restart_stage(item, checkpoint, admission, *, journal_factory=JOURNAL.Journal):
    """Restore one controller per poll, with batch admission and no rollback.

    The admission callback must account for all remaining proposed workloads and
    already-running pods. A partial restart is not undone if a later one blocks:
    the first application may already have written to the new copy.
    """
    ref = item["ref"]
    writer = journal_factory(item, RC.kget, RC.ksend, checkpoint)
    writer.check()
    bound_destination(item, writer)
    expected = {(c["kind"], c["name"]) for c in ref["consumers"]}
    if {(c["kind"], c["name"]) for c in RC.consumers(ref["namespace"], ref["claim"])} != expected:
        raise JOURNAL.Held("Volume consumers changed before restart")
    proposals = restart_proposals(item, writer, remaining=True)
    for pod in pods(item):
        if pod.get("status", {}).get("phase") not in RC.FINISHED and not _started_owner(pod, item):
            raise JOURNAL.Held("An unreviewed pod is using the replacement data")
    if proposals:
        if admission(proposals).get("blocked") is not False:
            raise JOURNAL.Held("The remaining apps need a new placement review. Apps already restarted were not rolled back.")
        bound_destination(item, writer)
        fresh = restart_proposals(item, writer, remaining=True)
        # Admission may take a while, and the workload's controller writes its
        # status meanwhile (#826): compare everything else, version aside.
        reviewed = lambda found: [(p["kind"], p["path"], p["settled"], JOURNAL.settled(p["object"])) for p in found]
        if reviewed(proposals) != reviewed(fresh):
            raise JOURNAL.Held("Workload configuration changed during restart admission")
        for pod in pods(item):
            if pod.get("status", {}).get("phase") not in RC.FINISHED and not _started_owner(pod, item):
                raise JOURNAL.Held("An unreviewed pod appeared during restart admission")
        selected = fresh[0]
        saved = writer.write("restart:" + selected["path"], "PUT", selected["path"], selected["object"],
                             expected={**JOURNAL.identity(selected["object"]), "settled": selected["settled"]})
        consumer = next(c for c in ref["consumers"] if _path(ref["namespace"], c["kind"], c["name"]) == selected["path"])
        _restored(consumer, saved)
        return "running", 93, "One app restored on the copied volume. Checking the rest before they write again."
    waiting = _not_ready(item, writer, ref["consumers"], "restart:")
    if waiting:
        return _wait(item, "readiness", 96, "Waiting for workload readiness: " + ", ".join(waiting))
    if "schedules" not in ref:
        state = ref.get("cutover") or {}
        ref["schedules"] = RC.carry_schedules(ref["namespace"], ref["claim"], state.get("old_pv"), state.get("new_pv"))
    ref.update(handoff_phase="done", retain_resources=False)
    checkpoint(item)
    return "succeeded", 100, ("Storage moved and the apps are ready. The original data is kept. Check the app data separately."
                              + (f" {ref['schedules']}" if ref.get("schedules") else ""))


def _not_ready(item, writer, consumers, prefix):
    waiting = []
    for consumer in consumers:
        path = _path(item["ref"]["namespace"], consumer["kind"], consumer["name"])
        obj = writer.observe(_receipt(item, prefix + path))
        status = obj.get("status", {})
        kind = consumer["kind"]
        if kind in ("Deployment", "StatefulSet"):
            replicas = consumer["replicas"]
            ready = (status.get("observedGeneration", -1) >= obj["metadata"].get("generation", 0) and
                     status.get("replicas", 0) == replicas and status.get("readyReplicas", 0) == replicas)
            if kind == "Deployment":
                ready = ready and status.get("availableReplicas", 0) == replicas and status.get("updatedReplicas", 0) == replicas
            if not ready:
                waiting.append(consumer["name"])
        elif kind == "VirtualMachine" and consumer["run_strategy"] != "Halted":
            if status.get("printableStatus") != "Running" or not any(c.get("type") == "Ready" and c.get("status") == "True" for c in status.get("conditions", [])):
                waiting.append(consumer["name"])
    return waiting


# Any of these means the original claim was released or marked as the old copy:
# from then on only finishing forward is safe.
RELEASED = ("mark-original", "delete-temporary", "delete-source", "reserve-new", "replacement", "restore-policy")


def can_roll_back(item):
    """By the journal, the original claim is still the app's, untouched."""
    ref = item["ref"]
    return (ref.get("handoff_phase") in ("seed", "stop", "copy", "cutover") and not ref.get("cutover_complete")
            and not any(_receipt(item, step) for step in RELEASED))


def rollback_stage(item, checkpoint, admission, *, journal_factory=JOURNAL.Journal):
    """Put the app back on its original volume, one checked write per poll.

    Only workloads this move stopped are restarted, each from its stop receipt,
    so an edit made since holds instead of being overwritten. The copy Job (ours)
    is deleted and its pods gone first; a Job already removed by hand counts once
    none of its pods run, and that observation is recorded. Once the app is up,
    the copy claim is released and its volume kept (Retain, marked) as an old
    copy: removing that data is a separate, confirmed action under Volumes.
    """
    ref = item["ref"]
    writer = journal_factory(item, RC.kget, RC.ksend, checkpoint)
    writer.check()
    if any(_receipt(item, step) for step in RELEASED):
        raise JOURNAL.Held("The original volume claim was already released, so the move can only finish on the copy")
    if _release_seed_job(item, writer):
        return _wait(item, "helper-removal", 10, "Waiting for the online copy helper to stop")
    job = _receipt(item, "copy-job")
    using = pods(item)
    if job:
        running = any(_owned(p, job["after"]["uid"]) and p.get("status", {}).get("phase") not in RC.FINISHED for p in using)
        deleted = _receipt(item, "delete-copy-job")
        if not deleted and not ref.get("copy_job_gone"):
            if writer._get(job["target"]["path"]) is not None:
                current = writer.observe(job)
                writer.write("delete-copy-job", "DELETE", job["target"]["path"], {"propagationPolicy": "Foreground"},
                             expected=JOURNAL.identity(current), own=True)
                return "running", 10, "Stopping the copy helper before restarting on the original volume"
            if not running:
                # Removed outside Homestead: nothing of ours is left to stop.
                ref["copy_job_gone"] = {"uid": job["after"]["uid"], "seen": CLOCK()}
                checkpoint(item)
        if running or (deleted and writer.observe(deleted) is not None):
            return _wait(item, "helper-removal", 10, "Waiting for the copy helper and its pods to be removed")
    if any(ref.get("temp") in RC._claims_in(p.get("spec")) and p.get("status", {}).get("phase") not in RC.FINISHED for p in using):
        raise JOURNAL.Held("A pod is using the copy volume. Check it before restarting on the original.")
    claim(item, ref["claim"], writer, source=True)
    stopped = [c for c in ref["consumers"] if _stop_receipt(item, c)]
    proposals = restart_proposals(item, writer, remaining=True, prefix="rollback-restart:", stopped_only=True)
    if proposals:
        if admission(proposals).get("blocked") is not False:
            raise JOURNAL.Held("Restarting on the original volume needs a fresh placement review")
        claim(item, ref["claim"], writer, source=True)
        fresh = restart_proposals(item, writer, remaining=True, prefix="rollback-restart:", stopped_only=True)
        reviewed = lambda found: [(p["kind"], p["path"], p["settled"], JOURNAL.settled(p["object"])) for p in found]
        if reviewed(proposals) != reviewed(fresh):
            raise JOURNAL.Held("Workload configuration changed during restart admission")
        selected = fresh[0]
        saved = writer.write("rollback-restart:" + selected["path"], "PUT", selected["path"], selected["object"],
                             expected={**JOURNAL.identity(selected["object"]), "settled": selected["settled"]})
        consumer = next(c for c in ref["consumers"] if _path(ref["namespace"], c["kind"], c["name"]) == selected["path"])
        _restored(consumer, saved)
        return "running", 93, "One app restarted on the original volume. Checking the rest."
    waiting = _not_ready(item, writer, stopped, "rollback-restart:")
    if waiting:
        return _wait(item, "rollback-readiness", 96, "Started again on the original volume. Waiting for them to report ready: " + ", ".join(waiting))
    restored = _restore_original_policy(item, writer)
    if restored:
        return restored
    released = _release_copy(item, writer)
    if released:
        return released
    ref.update(handoff_phase="rolled-back", phase="rolled-back", retain_resources=False)
    ref.pop("storage_wait", None)
    checkpoint(item)
    message = (f"Move rolled back: workloads run on the original volume {ref['claim']} "
               f"({ref.get('from_class') or 'its original class'}) again.")
    if _receipt(item, "rollback-restore-original-policy"):
        message += f" Its backing volume {ref['old_pv']} has its earlier {_earlier_policy(item)} reclaim policy again."
    elif _receipt(item, "retain-original") and _earlier_policy(item) != "Retain":
        message += (f" Its backing volume {ref['old_pv']} keeps the Retain reclaim policy the move set "
                    "(the earlier policy was not recorded), so deleting the claim later keeps that volume.")
    copied = (ref.get("copy_claims") or {}).get(ref["temp"]) or {}
    if _receipt(item, "rollback-release-copy") and copied.get("pv"):
        message += (f" The copy claim {ref['temp']} was released, so that name is free for a later move. Its volume "
                    f"{copied['pv']} is kept with the Retain reclaim policy as an old copy: remove it under Volumes "
                    "when it is no longer needed.")
    elif _receipt(item, "rollback-release-copy"):
        message += f" The copy claim {ref['temp']} had no volume yet and was removed, so that name is free for a later move."
    return "cancelled", 100, message


def _earlier_policy(item):
    """The original volume's reclaim policy before the move, when journalled."""
    value = (item["ref"].get("cutover") or {}).get("reclaim_before_retain")
    return value if value in ("Delete", "Retain", "Recycle") else None


def _restore_original_policy(item, writer):
    """Undo retain-original with exactly the journalled value, else keep Retain."""
    ref, earlier = item["ref"], _earlier_policy(item)
    if not _receipt(item, "retain-original") or earlier in (None, "Retain") or _receipt(item, "rollback-restore-original-policy"):
        return None
    state = ref["cutover"]
    old = _checked_pv(writer, state["old_pv"], state["old_uid"], state["old_shape"])
    owner = old.get("spec", {}).get("claimRef", {})
    if (owner.get("uid"), owner.get("name"), owner.get("namespace")) != (state["source_uid"], ref["claim"], ref["namespace"]):
        raise JOURNAL.Held("The original volume no longer belongs to the app's claim, so its reclaim policy is left as Retain")
    if old["spec"].get("persistentVolumeReclaimPolicy") != "Retain":
        raise JOURNAL.Held("The original volume's Retain protection was changed")
    writer.write("rollback-restore-original-policy", "PATCH", f"/api/v1/persistentvolumes/{state['old_pv']}",
                 {"spec": {"persistentVolumeReclaimPolicy": earlier}},
                 expected={**JOURNAL.identity(old), "settled": JOURNAL.settled(old)}, ctype="application/merge-patch+json")
    return "running", 97, f"Original volume's earlier {earlier} reclaim policy restored"


def _release_copy(item, writer):
    """Free the copy claim's fixed name without deleting its data.

    The copied volume is set to Retain and marked as an old copy first, so it
    is listed for a separate, confirmed removal (homestead_reclass old copies).
    A claim that never got a volume holds no data and is simply released."""
    ref = item["ref"]
    if not _receipt(item, "copy-volume") or ref.get("copy_claim_gone"):
        return None
    path = f"/api/v1/namespaces/{ref['namespace']}/persistentvolumeclaims/{ref['temp']}"
    done = _receipt(item, "rollback-release-copy")
    if done:
        if writer.observe(done) is not None:
            return _wait(item, "temporary-finalizers", 99, "Waiting for the copy volume claim's finalizers. Its volume is kept")
        return None
    if writer._get(path) is None:
        ref["copy_claim_gone"] = {"seen": CLOCK()}   # removed outside Homestead
        return None
    temporary = claim(item, ref["temp"], writer)
    pv_name = ref["copy_claims"][ref["temp"]].get("pv")
    if pv_name:
        pv_path = f"/api/v1/persistentvolumes/{pv_name}"
        pv = RC.kget(pv_path)
        def patch(step, body):
            writer.write(step, "PATCH", pv_path, body, expected={**JOURNAL.identity(pv), "settled": JOURNAL.settled(pv)},
                         ctype="application/merge-patch+json")
        if pv["spec"].get("persistentVolumeReclaimPolicy") != "Retain":
            if _receipt(item, "rollback-retain-copy") or _receipt(item, "retain-copy"):
                raise JOURNAL.Held("The copy volume's Retain protection was changed")
            patch("rollback-retain-copy", {"spec": {"persistentVolumeReclaimPolicy": "Retain"}})
            return "running", 97, "Copy volume protected with Retain before its claim is released"
        marker = f"{ref['namespace']}/{ref['temp']}"
        if pv["metadata"].get("annotations", {}).get(RC.OLD_COPY) != marker:
            if _receipt(item, "rollback-mark-copy"):
                raise JOURNAL.Held("The copy volume's old-copy marker changed")
            patch("rollback-mark-copy", {"metadata": {"annotations": {RC.OLD_COPY: marker}}})
            return "running", 98, "Copy volume recorded as an old copy"
    writer.write("rollback-release-copy", "DELETE", path, expected=JOURNAL.identity(temporary), own=True)
    return "running", 99, "Releasing the copy's volume claim. Its volume is kept as an old copy."
