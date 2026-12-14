"""Moving a volume to another storage class.

Kubernetes cannot change a claim's class, so the data moves instead, and the
claim keeps its name - so nothing that mounts it by name has to change:

  1. every workload and VM using the claim is stopped, and how each was
     running is recorded;
  2. a new volume the same size is made on the new class;
  3. a Job copies the data across and checks it: files with rsync, owners,
     permissions, ACLs and extended attributes kept, then compared by
     checksum; a raw disk (a VM's) block for block, skipping what is empty,
     then compared byte for byte;
  4. the new volume takes the claim's name: both volumes are set to keep
     their data, the temporary claim and the original are deleted, and a
     claim of the original name is bound to the new volume;
  5. everything is started again the way it was.

Before the swap, a failure puts everything back as it was - the new volume
removed, the workloads started on their untouched original. After it, the
swap only goes forward. The original volume is kept, released, until it is
removed from Volumes, so the old data is there if the new copy disappoints.

Each step is recorded on the operation and advanced by the operations poll,
so a Homestead restart part-way picks up where it stopped.
"""
import copy
import json
import re
import secrets
import time
import urllib.error
import urllib.parse

import homestead_kube as KUBE
import homestead_lhcapacity as LHCAP
import homestead_longhorn_volumes as LHVOL
import homestead_names as NAMES
import homestead_operations as OPS
import homestead_routes
import homestead_capacity_review as REVIEW
import homestead_storage_journal as JOURNAL
import homestead_storage_conflicts as CONFLICTS
import homestead_volume_recovery as RECOVER

kget = ksend = ktext = None
storage_classes = lambda: []
capacity = None                      # Longhorn's per-node room, when there is Longhorn
OWN_NS = ""
IMAGE = NAMES.HELPER_IMAGE
OLD_COPY = NAMES.key("reclass-old")  # on a released original: namespace/claim it was
TEMP_SUFFIX = "-reclass"
# A copy that has not begun by then never will: the new volume could not be
# made or attached. Everything is put back rather than left stopped.
START_LIMIT = 600
# A rollback that cannot start an app again keeps the volume locked and tries
# again. After NEEDS_ATTENTION seconds it says the move needs attention and
# tries only once every RETRY_EVERY seconds (#1311): a refusal that lasts would
# otherwise send a write every round for as long as it lasts.
NEEDS_ATTENTION = 30 * 60
RETRY_EVERY = 60
_clock = time.time   # a seam for the tests
GiB = 1024 ** 3
STEPS = [("stop", "Stop what uses it"), ("create", "Make the new volume"), ("copy", "Copy the data"),
         ("verify", "Check the copy"), ("swap", "Swap the new volume in"), ("start", "Start everything again")]
RSYNC = re.compile(r"([\d,]+)B?\s+(\d+)%\s+(\S+/s)")
DD = re.compile(r"(\d+) bytes .*? copied, [\d.]+ s, ([\d.,]+ \S+/s)")


def bind(_kget, _ksend, _ktext, _storage_classes, _capacity=None, own_ns=""):
    global kget, ksend, ktext, storage_classes, capacity, OWN_NS
    kget, ksend, ktext, storage_classes, capacity, OWN_NS = _kget, _ksend, _ktext, _storage_classes, _capacity, own_ns


def _items(path, optional_group=None):
    try:
        return KUBE.items(path, optional_group, read=kget)
    except KUBE.Incomplete as error:
        raise ValueError("The volume list is incomplete. Refresh before moving data.") from error


def _vm_strategy(spec):
    return spec.get("runStrategy") or ("Always" if spec.get("running") else "Halted")


def _pin(fences, path, obj):
    if fences is None:
        return
    meta = (obj or {}).get("metadata") or {}
    if not meta.get("uid") or not meta.get("resourceVersion") or meta.get("deletionTimestamp"):
        raise ValueError("A reviewed resource could not be confirmed or is being deleted. Refresh before moving data.")
    fences[path] = {"uid": meta["uid"], "resourceVersion": meta["resourceVersion"]}


def _bytes(quantity):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(Ki|Mi|Gi|Ti|K|M|G|T)?", str(quantity or "").strip())
    if not match:
        return 0
    scale = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "K": 10**3, "M": 10**6, "G": 10**9, "T": 10**12}
    return int(float(match.group(1)) * scale.get(match.group(2) or "", 1))


def _gb(value):
    return round((value or 0) / GiB, 1)


# ---- a stop that deletes volumes ---------------------------------------------------

def deletes_volumes_when_stopped(spec):
    """Whether scaling this StatefulSet to none makes Kubernetes delete its
    claims: whenScaled: Delete (#1222). Every stop that sends replicas 0 asks
    this - a storage move, a snapshot rollback, a host power job - so they stay
    in step."""
    policy = (spec or {}).get("persistentVolumeClaimRetentionPolicy") or {}
    return policy.get("whenScaled", "Retain") != "Retain"


def stop_blocker(name, before):
    """What stops the stop, in one set of words: `before` is what it was for."""
    return (f"StatefulSet {name} can delete its volumes when stopped. Change its scale-down "
            f"retention policy (whenScaled) to Retain before {before}.")


# ---- who uses the claim ----------------------------------------------------------

def _claims_in(podspec):
    if not isinstance(podspec, dict) or not isinstance(podspec.get("volumes", []), list):
        raise ValueError("Pod storage inventory is incomplete")
    return {(v.get("persistentVolumeClaim") or {}).get("claimName") for v in (podspec or {}).get("volumes") or []}


def consumers(ns, claim, fences=None):
    """Everything in the namespace that mounts the claim, and how it runs now."""
    out = []
    for kind, path, spec_of in (
            ("Deployment", f"/apis/apps/v1/namespaces/{ns}/deployments", lambda o: o["spec"]["template"]["spec"]),
            ("StatefulSet", f"/apis/apps/v1/namespaces/{ns}/statefulsets", lambda o: o["spec"]["template"]["spec"]),
            ("DaemonSet", f"/apis/apps/v1/namespaces/{ns}/daemonsets", lambda o: o["spec"]["template"]["spec"]),
            ("CronJob", f"/apis/batch/v1/namespaces/{ns}/cronjobs",
             lambda o: o["spec"]["jobTemplate"]["spec"]["template"]["spec"])):
        for obj in _items(path):
            try:
                # StatefulSet-generated claims are absent from its Pod template.
                # Include retained ordinal claims too, even outside current scale.
                templated = kind == "StatefulSet" and any(re.fullmatch(
                    re.escape(t["metadata"]["name"] + "-" + obj["metadata"]["name"]) + r"-\d+", claim)
                    for t in obj["spec"].get("volumeClaimTemplates", []))
                if claim not in _claims_in(spec_of(obj)) and not templated:
                    continue
            except (KeyError, TypeError):
                raise ValueError("The app list is incomplete, so what uses the volume cannot be checked") from None
            row = {"kind": kind, "name": obj["metadata"]["name"]}
            _pin(fences, path + "/" + row["name"], obj)
            if kind in ("Deployment", "StatefulSet"):
                row["replicas"] = int(obj["spec"].get("replicas", 1) if obj["spec"].get("replicas") is not None else 1)
                row["running"] = int((obj.get("status") or {}).get("readyReplicas", 0) or 0) > 0
                if kind == "StatefulSet" and deletes_volumes_when_stopped(obj["spec"]):
                    row["deletes_claims_on_scale_down"] = True
            elif kind == "CronJob":
                row["suspend"] = bool(obj["spec"].get("suspend"))
                row["running"] = False
            else:
                row["running"] = True
            out.append(row)
    for vm in _items(f"/apis/kubevirt.io/v1/namespaces/{ns}/virtualmachines", optional_group="kubevirt.io"):
        tspec = ((vm.get("spec") or {}).get("template") or {}).get("spec")
        if not isinstance(tspec, dict):
            raise ValueError("The VM list is incomplete, so what uses the volume cannot be checked")
        vols = tspec.get("volumes") or []
        via = next(("pvc" if (v.get("persistentVolumeClaim") or {}).get("claimName") == claim else "dv"
                    for v in vols if (v.get("persistentVolumeClaim") or {}).get("claimName") == claim
                    or (v.get("dataVolume") or {}).get("name") == claim), None)
        if not via:
            continue
        _pin(fences, f"/apis/kubevirt.io/v1/namespaces/{ns}/virtualmachines/{vm['metadata']['name']}", vm)
        spec = vm.get("spec") or {}
        strategy = _vm_strategy(spec)
        out.append({"kind": "VirtualMachine", "name": vm["metadata"]["name"], "run_strategy": strategy,
                    "running": (vm.get("status") or {}).get("printableStatus") == "Running", "via": via})
    return out


def _helper(pod):
    """Homestead's own file-browser pod: it holds the claim for up to half an
    hour after Volumes > Files was opened, and is Homestead's to close."""
    labels = (pod.get("metadata") or {}).get("labels") or {}
    return labels.get(NAMES.key("task")) == "files"


FINISHED = ("Succeeded", "Failed")


def _finished_holders(ns, claim):
    """Finished pods that still name the claim.

    Kubernetes will not finish deleting a claim while any scheduled pod names
    it - finished ones included. The file browser ends itself after half an
    hour and stays behind as a Failed pod nothing removes, and a finished
    Job's pod stays until the Job is cleaned up; either held the original
    claim at the swap indefinitely, invisible to a check for running pods.
    """
    return [p for p in _items(f"/api/v1/namespaces/{ns}/pods")
            if claim in _claims_in(p.get("spec")) and (p.get("status") or {}).get("phase") in FINISHED
            and (p.get("spec") or {}).get("nodeName")]


def _clear_finished(ns, claim):
    """Removes finished pods naming the claim that are safe to remove - the
    file browser's, and a finished Job's - and names any other."""
    cleared, others = [], []
    for pod in _finished_holders(ns, claim):
        owners = [o.get("kind") for o in (pod["metadata"].get("ownerReferences") or [])]
        if _helper(pod) or "Job" in owners:
            try:
                ksend("DELETE", f"/api/v1/namespaces/{ns}/pods/{pod['metadata']['name']}?gracePeriodSeconds=0")
                cleared.append(pod["metadata"]["name"])
            except urllib.error.HTTPError as error:
                if error.code != 404:
                    raise
        else:
            others.append(pod["metadata"]["name"])
    return cleared, others


def _close_helpers(ns, claim):
    closed = []
    for pod in _using_pods(ns, claim, helpers=True):
        if not _helper(pod):
            continue
        try:
            ksend("DELETE", f"/api/v1/namespaces/{ns}/pods/{pod['metadata']['name']}?gracePeriodSeconds=0")
            closed.append(pod["metadata"]["name"])
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
    return closed


def _using_pods(ns, claim, helpers=True):
    return [p for p in _items(f"/api/v1/namespaces/{ns}/pods")
            if claim in _claims_in(p.get("spec")) and (p.get("status") or {}).get("phase") not in ("Succeeded", "Failed")
            and (helpers or not _helper(p))]


def _longhorn_used(ns, claim):
    for v in _items("/apis/longhorn.io/v1beta2/namespaces/longhorn-system/volumes", optional_group="longhorn.io"):
        k8s = (v.get("status") or {}).get("kubernetesStatus") or {}
        if k8s.get("pvcName") == claim and k8s.get("namespace") == ns:
            return int((v.get("status") or {}).get("actualSize") or 0)
    return None


# ---- the review ------------------------------------------------------------------

LIVE_SAME = {"dataEngine": "v1", "fsType": "ext4", "migratable": "false", "encrypted": "false", "numberOfReplicas": "3",
             "dataLocality": "disabled", "backingImage": "", "accessMode": ""}


def live_move(source, target):
    """The disk and host tags to move to when two Longhorn classes differ only
    in which disks and hosts hold the copies: then the copies can move while
    the volume is in use (homestead_copy_move.py), instead of being copied
    with its apps stopped. The claim keeps its class; None otherwise."""
    if not source or not target or {source.get("provisioner"), target.get("provisioner")} != {"driver.longhorn.io"}:
        return None
    def rest(row):
        # What the volume is, with Longhorn's defaults; timeouts, backup
        # targets and the like are how a class runs, not what it makes.
        parameters = row.get("parameters") or {}
        return {k: str(parameters.get(k) or default).lower() for k, default in LIVE_SAME.items()}
    def tags(row, key):
        return sorted({t.strip() for t in str((row.get("parameters") or {}).get(key) or "").split(",") if t.strip()})
    disk_tags, node_tags = tags(target, "diskSelector"), tags(target, "nodeSelector")
    if rest(source) != rest(target) or not (disk_tags or node_tags) or \
            (disk_tags, node_tags) == (tags(source, "diskSelector"), tags(source, "nodeSelector")):
        return None
    return {"disk_tags": disk_tags, "node_tags": node_tags}


def plan(ns, claim, target, *, capture=False, recovery=False, seeded=False):
    """Everything that would stop the move or surprise someone, and the room it takes."""
    pvc = KUBE.get_optional(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{claim}", read=kget)
    if not pvc:
        raise ValueError(f"volume {claim} does not exist in {ns}")
    fences = {} if capture else None
    source_binding = {}
    _pin(fences, f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{claim}", pvc)
    spec = pvc.get("spec") or {}
    current = spec.get("storageClassName") or ""
    classes = {row["name"]: row for row in storage_classes()}
    row = classes.get(target)
    if not row:
        raise ValueError(f"storage class {target} does not exist")
    if target == current and not recovery:
        raise ValueError(f"{claim} is already on {target}")
    if capture:
        target_obj = kget(f"/apis/storage.k8s.io/v1/storageclasses/{target}")
        _pin(fences, f"/apis/storage.k8s.io/v1/storageclasses/{target}", target_obj)
        if (target_obj.get("provisioner") != row.get("provisioner") or
                target_obj.get("parameters", {}) != row.get("parameters", {})):
            raise ValueError("The destination storage class changed during the review. Refresh it.")
        if spec.get("volumeName"):
            pv_path = f"/api/v1/persistentvolumes/{spec['volumeName']}"
            pv = kget(pv_path)
            _pin(fences, pv_path, pv)
            owner = pv.get("spec", {}).get("claimRef", {})
            if (owner.get("uid"), owner.get("name"), owner.get("namespace")) != (pvc["metadata"]["uid"], claim, ns):
                raise ValueError("The backing volume does not match this claim's identity")
            csi = pv.get("spec", {}).get("csi", {})
            source_binding = {"uid": pvc["metadata"]["uid"], "pv": spec["volumeName"],
                              "pv_uid": pv["metadata"]["uid"], "csi_driver": csi.get("driver"),
                              "csi_handle": csi.get("volumeHandle")}
    blockers, warnings = [], []
    if row.get("internal"):
        blockers.append(f"{target} is reserved by Harvester")
    if (pvc.get("status") or {}).get("phase") != "Bound" or not spec.get("volumeName"):
        blockers.append(f"{claim} is not bound to a volume yet, so there is nothing to copy")
    modes, mode = spec.get("accessModes") or ["ReadWriteOnce"], spec.get("volumeMode") or "Filesystem"
    size = _bytes(((pvc.get("status") or {}).get("capacity") or {}).get("storage")
                  or ((spec.get("resources") or {}).get("requests") or {}).get("storage"))
    if size <= 0:
        blockers.append("The volume's logical capacity is unknown")
    if "ReadWriteMany" in modes and mode == "Filesystem" and row.get("migratable"):
        blockers.append(f"{target} makes live-migratable VM disks, which Longhorn cannot mount as a shared "
                        "volume. A ReadWriteMany volume needs a class without migratable=true.")
    if mode == "Block" and row.get("provisioner") == "rancher.io/local-path":
        blockers.append(f"{target} (local-path) cannot hold a raw disk")
    used = consumers(ns, claim, fences)
    for c in used:
        if c["kind"] == "DaemonSet":
            blockers.append(f"DaemonSet {c['name']} runs on every node and cannot be stopped for the copy")
        if c["kind"] == "Deployment" and ns == OWN_NS and c["name"] == NAMES.BRAND:
            blockers.append("This is Homestead's own data. Move it from Settings › Redundancy instead.")
        if c.get("deletes_claims_on_scale_down"):
            blockers.append(stop_blocker(c["name"], "moving storage"))
    known = {(c["kind"], c["name"]) for c in used}
    claim_pods = [p for p in _items(f"/api/v1/namespaces/{ns}/pods") if claim in _claims_in(p.get("spec"))]
    for pod in claim_pods:
        _pin(fences, f"/api/v1/namespaces/{ns}/pods/{pod['metadata']['name']}", pod)
    active_pods = [p for p in claim_pods if p.get("status", {}).get("phase") not in FINISHED]
    if any(_helper(pod) for pod in active_pods):
        warnings.append("the file browser open on it (Volumes > Files) is closed")
    for pod in (p for p in active_pods if not _helper(p)):
        owners = pod["metadata"].get("ownerReferences") or []
        if not owners:
            blockers.append(f"pod {pod['metadata']['name']} uses it and belongs to nothing Homestead can stop")
        elif owners[0].get("kind") == "Job" and not any(k == "CronJob" for k, _ in known):
            blockers.append(f"Job {owners[0].get('name')} is using it. Let it finish first.")
    for c in used:
        if c["kind"] == "StatefulSet" and re.fullmatch(rf".+-{re.escape(c['name'])}-\d+", claim):
            blockers.append(f"{claim} was made by StatefulSet {c['name']}'s template, which would make it again")
    annotations = (pvc.get("metadata") or {}).get("annotations") or {}
    if annotations.get("harvesterhci.io/imageId"):
        warnings.append(f"it was made from the image {annotations['harvesterhci.io/imageId']}; the copy is "
                        "a separate disk that is no longer tied to that image")
    if any(c.get("via") == "dv" for c in used):
        warnings.append("the VM's DataVolume is turned into a plain volume, as a moved VM's is")
        if capture:
            path = f"/apis/cdi.kubevirt.io/v1beta1/namespaces/{ns}/datavolumes/{claim}"
            dv = kget(path)
            _pin(fences, path, dv)
            owners = [o for o in pvc.get("metadata", {}).get("ownerReferences", []) if o.get("kind") == "DataVolume"]
            if any(o.get("uid") != dv["metadata"]["uid"] or o.get("name") != claim or
                   o.get("apiVersion", "").split("/")[0] != "cdi.kubevirt.io" for o in owners):
                raise ValueError("The claim's DataVolume ownership does not match the reviewed disk")

    actual = _longhorn_used(ns, claim)
    replicas = int((row.get("replicas") or "1") or 1) if row.get("provisioner") == "driver.longhorn.io" else 1
    space = {"size_gb": _gb(size), "used_gb": _gb(actual) if actual is not None else None,
             "replicas": replicas, "allocated_gb": _gb(size * replicas),
             "written_gb": _gb((actual if actual is not None else size) * replicas),
             "longhorn": row.get("provisioner") == "driver.longhorn.io", "room_gb": None}
    if space["longhorn"] and capacity:
        try:
            cap = capacity()
            # Only the disks and hosts the class's tags allow, one host per copy (#16-4).
            room = LHCAP.class_room(cap, replicas, row.get("disk_tags"), row.get("node_tags"), row.get("engine"))
            space["room_gb"] = room
            if not seeded and room is not None and room < space["size_gb"]:
                blockers.append(f"{target} has room for a {room} GiB volume, and this one is {space['size_gb']} GiB. "
                                f"That is with {replicas} cop{'y' if replicas == 1 else 'ies'}. Free some space or add a disk first.")
        except Exception:
            warnings.append("The destination storage capacity could not be checked, so the free space is unknown")
        if space["room_gb"] is None and not any("free space is unknown" in w for w in warnings):
            warnings.append("The destination storage capacity is unavailable, so the free space is unknown")
    elif space["longhorn"]:
        warnings.append("The destination storage capacity is unavailable, so the free space is unknown")
    elif not space["longhorn"]:
        warnings.append(f"{target} is not Longhorn, so Homestead cannot check it has room for {space['size_gb']} GiB")
    recovery_plan = {}
    if recovery:
        if not capture or mode != "Filesystem" or "ReadWriteMany" not in modes:
            blockers.append("Online file recovery requires a shared filesystem volume")
        if not capture or target_obj.get("volumeBindingMode", "Immediate") != "Immediate":
            blockers.append("Choose an immediate-binding class so replica placement can be checked before copying")
        if not seeded and space["room_gb"] is None:
            blockers.append("Destination capacity is unknown. Check the destination disks before starting recovery.")
        disks, targets = RECOVER.review(kget, source_binding, row, blockers,
                                     size=size, required_bytes=0 if seeded else min(size, actual or size))
        recovery_plan = {"recovery": True, "source_disks": disks, "eligible_disks": targets}
    moving = space["used_gb"] if space["used_gb"] is not None else space["size_gb"]
    return {**recovery_plan, **({"_fences": fences, "_source_binding": source_binding} if capture else {}), "ok": not blockers, "blockers": blockers, "warnings": warnings, "namespace": ns, "claim": claim,
            "from_class": current, "to_class": target, "volume_mode": mode, "access_modes": modes,
            "consumers": used, "space": space, "live": live_move(classes.get(current), row),
            # Roughly: a LAN-speed disk copy, and as long again to check it.
            "minutes": max(1, round(moving * 1024 / 100 / 60 * 2)),
            "downtime": any(c.get("running") for c in used)}


def _longhorn_volume(pv_name):
    pv = KUBE.get_optional(f"/api/v1/persistentvolumes/{pv_name}", read=kget) if pv_name else None
    csi = ((pv or {}).get("spec") or {}).get("csi") or {}
    return csi.get("volumeHandle", "") if csi.get("driver") == "driver.longhorn.io" else ""


def carry_schedules(ns, claim, old_pv, new_pv):
    """The volume keeps its backup schedules (#09-5): the new volume is put in
    exactly the groups and jobs of the old copy, which keeps its own. What the
    job's result says about it; "" when either is not a Longhorn volume. A
    failure is said, and the move goes on."""
    try:
        said = LHVOL.carry_schedules(_longhorn_volume(old_pv), _longhorn_volume(new_pv), kget, ksend, claim=(ns, claim))
    except Exception as error:
        return (f"The backup schedules of the old copy could not be copied to the new volume ({error}). "
                f"Put {claim} in them on the Data protection page.")
    return f"{claim} keeps its backup schedules: {', '.join(said)}." if said else ""


def stopped_attempt(ns, claim, ops):
    """An earlier move of this claim that stopped part-way, which can carry on."""
    for other in ops.snapshot():
        res = other.get("resource") or {}
        if other.get("kind") == "reclass" and other.get("status") == "failed" and other.get("resumable")                 and res.get("name") == claim and res.get("namespace") == ns:
            return other
    return None


def portable_metadata(pvc):
    metadata = pvc.get("metadata") or {}
    annotations = {k: v for k, v in (metadata.get("annotations") or {}).items()
                   if not k.startswith(("pv.kubernetes.io/", "volume.beta.kubernetes.io/",
                                        "volume.kubernetes.io/", "kubectl.kubernetes.io/"))}
    return {"labels": metadata.get("labels") or {}, "annotations": annotations}


def start(ns, claim, target, ops, *, expected=None, handoff_review=None):
    recovery = bool((expected or {}).get("recovery"))
    review = plan(ns, claim, target, capture=expected is not None, **({"recovery": True} if recovery else {}))
    if not review["ok"]:
        raise ValueError("; ".join(review["blockers"]))
    if expected is not None and _binding(review) != _binding(expected):
        raise ValueError("The volume or app changed. Review the move again.")
    for other in ops.snapshot():
        ref_claim = (other.get("resource") or {}).get("name")
        if other.get("kind") == "reclass" and (other.get("status") in ("running", "cancelling") or other.get("resumable")) and ref_claim == claim \
                and (other.get("resource") or {}).get("namespace") == ns:
            raise ValueError(f"{claim} is already being moved")
    pvc = kget(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{claim}")
    if expected is not None:
        current = {}
        _pin(current, f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{claim}", pvc)
        if any(expected["_fences"].get(path) != value for path, value in current.items()):
            raise ValueError("The volume changed while the move was being prepared. Review it again.")
    ref = {"namespace": ns, "claim": claim, "target": target, "phase": "stop",
           "consumers": review["consumers"], "mode": review["volume_mode"],
           "old_pv": pvc["spec"]["volumeName"], "from_class": review["from_class"],
           "size": str(((pvc.get("status") or {}).get("capacity") or {}).get("storage")
                       or pvc["spec"]["resources"]["requests"]["storage"]),
           "temp": (claim[:63 - len(TEMP_SUFFIX)].rstrip("-") + TEMP_SUFFIX),
           "job_name": f"{claim[:34].rstrip('-')}-reclass-{secrets.token_hex(3)}",
           "claim_spec": {"accessModes": pvc["spec"].get("accessModes") or ["ReadWriteOnce"],
                          "volumeMode": review["volume_mode"]},
           **portable_metadata(pvc),
           "started": time.time()}
    if expected is not None:
        ref["review_fences"] = expected["_fences"]
        ref["copy_claims"] = {claim: expected["_source_binding"]}
    if handoff_review is not None:
        if expected is None or not re.fullmatch(r"[0-9a-f]{64}", str(handoff_review.get("digest", ""))):
            raise ValueError("A durable storage move requires a verified initial review")
        # An older resolver must never interpret this as its legacy 'stop'
        # phase. Protocol-tagged records cannot be adopted by that engine.
        ref.update(storage_protocol=1, storage_approval_protocol=1, handoff_phase="stop", phase="handoff",
                   retain_resources=True, review_digest=handoff_review["digest"],
                   review_expires=handoff_review["expires"])
    if recovery:
        if not handoff_review:
            raise ValueError("File recovery requires a reviewed durable operation")
        ref.update(storage_protocol=2, recovery_disks=review["source_disks"],
                   recovery_copies=review["space"]["replicas"], recovery_targets=review["eligible_disks"], handoff_phase="seed")
    title = f"Recover {claim}" if recovery else f"Move {claim} to {target}"
    return ops.start("reclass", title,
                     {"kind": "PersistentVolumeClaim", "name": claim, "namespace": ns},
                     "/volumes?" + urllib.parse.urlencode({"find": claim}), ref,
                     f"Making an online recovery copy of {claim}" if recovery else f"Stopping what uses {claim}")


def _config(body):
    config = {key: str(body.get(key) or "") for key in ("namespace", "claim", "target")}
    for key, value in config.items():
        maximum = 63 if key == "namespace" else 253
        pattern = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?" if key == "namespace" else r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?"
        if len(value) > maximum or not re.fullmatch(pattern, value):
            raise ValueError(f"Choose a valid {key}")
    if body.get("recovery") is True:
        config["recovery"] = True
    return config


def _review(body, actor, ops):
    cfg = _config(body)
    result = plan(cfg["namespace"], cfg["claim"], cfg["target"], capture=True, **({"recovery": True} if cfg.get("recovery") else {}))
    with ops.transaction():
        conflicts = CONFLICTS.conflicts(ops.stored(), "reclass", {
            "namespace": cfg["namespace"], "claim": cfg["claim"],
            "temp": cfg["claim"][:63 - len(TEMP_SUFFIX)].rstrip("-") + TEMP_SUFFIX,
            "copy_claims": {cfg["claim"]: result["_source_binding"]}})
    if conflicts:
        result["blockers"].append("Another storage job is active or needs recovery. Review it before moving this volume.")
        result["ok"] = False
    stopped = stopped_attempt(cfg["namespace"], cfg["claim"], ops)
    if stopped:
        result["blockers"].insert(0, "An earlier move needs inspection before another move can start")
        result["ok"] = False
        result["stopped"] = stopped
    context = {"action": "reclass-start", "actor": actor, "review": _binding(result)}
    return cfg, result, context


def _binding(result):
    """Bind decisions, not a live snapshot-footprint counter or time estimate."""
    stable = copy.deepcopy(result)
    stable.pop("minutes", None)
    for key in ("used_gb", "written_gb", "room_gb"):
        stable.get("space", {}).pop(key, None)
    return stable


def preview(body, actor, ops):
    cfg, result, context = _review(body, actor, ops)
    return {key: value for key, value in result.items() if not key.startswith("_")} | {"capacity_token": REVIEW.issue(cfg, context)}


def start_reviewed(body, actor, ops):
    with ops.transaction():
        cfg, result, context = _review(body, actor, ops)
        if not result["ok"] or body.get("confirm_capacity") is not True or not REVIEW.valid({**cfg, "capacity_token":body.get("capacity_token")}, context):
            raise ValueError("Review the current volume, affected workloads and warnings before starting the move")
        return start(cfg["namespace"], cfg["claim"], cfg["target"], ops, expected=result)


# ---- the steps -------------------------------------------------------------------

def _steps(item, phase, copy=None):
    steps = STEPS
    if "recovery_disks" in item.get("ref", {}):
        steps = [("seed", "Copy readable files online"), ("review", "Review the write pause"), ("stop", "Pause writers"),
                 ("copy", "Sync final changes"), ("verify", "Verify file checksums"), ("swap", "Switch the volume"), ("start", "Restart apps")]
        if phase == "create":
            phase = "copy"
    order = [s for s, _ in steps]
    at = order.index(phase) if phase in order else len(order)
    item["steps"] = [{"id": s, "label": label, "state": "done" if i < at else "active" if i == at else "todo"}
                     for i, (s, label) in enumerate(steps)]
    if copy is not None:
        item["copy"] = copy


def _stop(ns, ref, send=None, *, cleanup=True):
    send = send or ksend
    if cleanup:
        _close_helpers(ns, ref["claim"])
        _clear_finished(ns, ref["claim"])
    for c in ref["consumers"]:
        if c.get("stopped"):
            continue
        name = c["name"]
        if c["kind"] in ("Deployment", "StatefulSet"):
            plural = "deployments" if c["kind"] == "Deployment" else "statefulsets"
            send("PATCH", f"/apis/apps/v1/namespaces/{ns}/{plural}/{name}", {"spec": {"replicas": 0}},
                  ctype="application/merge-patch+json")
        elif c["kind"] == "CronJob":
            send("PATCH", f"/apis/batch/v1/namespaces/{ns}/cronjobs/{name}", {"spec": {"suspend": True}},
                  ctype="application/merge-patch+json")
        elif c["kind"] == "VirtualMachine":
            vm = kget(f"/apis/kubevirt.io/v1/namespaces/{ns}/virtualmachines/{name}")
            vm["spec"]["runStrategy"] = "Halted"
            vm["spec"].pop("running", None)
            annotations = vm["metadata"].setdefault("annotations", {})
            # Harvester makes a VM's claims from this list; one missing for a
            # moment during the swap must not be made again, empty.
            key = "harvesterhci.io/volumeClaimTemplates"
            if annotations.get(key):
                try:
                    templates = [t for t in json.loads(annotations[key])
                                 if (t.get("metadata") or {}).get("name") != ref["claim"]]
                    annotations[key] = json.dumps(templates)
                except ValueError:
                    pass
            if c.get("via") == "dv":
                # A DataVolume owns its claim and would make it again: the VM
                # mounts the claim itself from now on, as a moved VM does.
                for v in vm["spec"]["template"]["spec"].get("volumes") or []:
                    if (v.get("dataVolume") or {}).get("name") == ref["claim"]:
                        v.pop("dataVolume")
                        v["persistentVolumeClaim"] = {"claimName": ref["claim"]}
                vm["spec"]["dataVolumeTemplates"] = [t for t in vm["spec"].get("dataVolumeTemplates") or []
                                                     if (t.get("metadata") or {}).get("name") != ref["claim"]]
                if not vm["spec"]["dataVolumeTemplates"]:
                    vm["spec"].pop("dataVolumeTemplates")
            vm["metadata"].pop("managedFields", None)
            send("PUT", f"/apis/kubevirt.io/v1/namespaces/{ns}/virtualmachines/{name}", vm)
            if c.get("via") == "dv":
                pvc = KUBE.get_optional(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{ref['claim']}", read=kget) or {}
                owners = [o for o in (pvc.get("metadata") or {}).get("ownerReferences") or [] if o.get("kind") != "DataVolume"]
                send("PATCH", f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{ref['claim']}",
                      {"metadata": {"ownerReferences": owners or None}}, ctype="application/merge-patch+json")
                try:
                    send("DELETE", f"/apis/cdi.kubevirt.io/v1beta1/namespaces/{ns}/datavolumes/{ref['claim']}",
                          {"kind": "DeleteOptions", "apiVersion": "v1", "propagationPolicy": "Orphan"})
                except urllib.error.HTTPError as error:
                    if error.code != 404:
                        raise
        c["stopped"] = True


def journaled_stop(item, checkpoint, *, journal_factory=JOURNAL.Journal):
    """New handoff's stop stage; not enabled until its later stages are wired.

    Re-entering a confirmed step only verifies its receipt. An interrupted write
    blocks every later step. Never trust the legacy in-memory `stopped` flags as
    evidence that a particular Kubernetes object was changed.
    """
    ref = item["ref"]
    writer = journal_factory(item, kget, ksend, checkpoint)
    writer.check()
    # Check every retention policy before even closing a helper. A policy change
    # must not first be discovered after another workload has already stopped.
    for consumer in ref["consumers"]:
        if consumer["kind"] == "StatefulSet":
            obj = kget(f"/apis/apps/v1/namespaces/{ref['namespace']}/statefulsets/{consumer['name']}")
            if deletes_volumes_when_stopped(obj["spec"]):
                raise JOURNAL.Held("A StatefulSet can delete its volumes when stopped. Change its retention policy and review again.")
    def send(method, path, body=None, **kw):
        expected = ref.get("review_fences", {}).get(path)
        if not expected:
            raise JOURNAL.Held("Something that must stop first was not in the review, so no request was sent")
        if method in ("PATCH", "PUT") and any(part in path for part in ("/deployments/", "/statefulsets/", "/virtualmachines/")):
            body = copy.deepcopy(body)
            annotations = body.setdefault("metadata", {}).setdefault("annotations", {})
            key = "homestead.io/storage-copy-job"
            existing = kget(path).get("metadata", {}).get("annotations", {}).get(key)
            if existing and existing != item["id"]:
                raise JOURNAL.Held("Another storage-copy hold exists on this workload")
            annotations[key] = item["id"]
        return writer.write("stop:" + method + ":" + path, method, path, body, expected=expected, **kw)
    # Replay only the control flow, never the API writes. The journal decides
    # which previously accepted objects may be observed under their exact UID.
    for consumer in ref["consumers"]:
        consumer.pop("stopped", None)
    # Unlike legacy cleanup, never force-delete a helper by its name alone.
    for pod in _items(f"/api/v1/namespaces/{ref['namespace']}/pods"):
        if ref["claim"] not in _claims_in(pod.get("spec")):
            continue
        finished_job = pod.get("status", {}).get("phase") in FINISHED and any(
            owner.get("kind") == "Job" for owner in pod["metadata"].get("ownerReferences", []))
        if _helper(pod) or finished_job:
            send("DELETE", f"/api/v1/namespaces/{ref['namespace']}/pods/{pod['metadata']['name']}")
    _stop(ref["namespace"], ref, send=send, cleanup=False)
    checkpoint(item)


def _start(ns, ref):
    for c in ref["consumers"]:
        name = c["name"]
        try:
            if c["kind"] in ("Deployment", "StatefulSet"):
                plural = "deployments" if c["kind"] == "Deployment" else "statefulsets"
                ksend("PATCH", f"/apis/apps/v1/namespaces/{ns}/{plural}/{name}", {"spec": {"replicas": c["replicas"]}},
                      ctype="application/merge-patch+json")
            elif c["kind"] == "CronJob":
                ksend("PATCH", f"/apis/batch/v1/namespaces/{ns}/cronjobs/{name}", {"spec": {"suspend": c.get("suspend", False)}},
                      ctype="application/merge-patch+json")
            elif c["kind"] == "VirtualMachine":
                ksend("PATCH", f"/apis/kubevirt.io/v1/namespaces/{ns}/virtualmachines/{name}",
                      {"spec": {"runStrategy": c["run_strategy"], "running": None}}, ctype="application/merge-patch+json")
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise


def _started(ns, ref):
    waiting = []
    for c in ref["consumers"]:
        if c["kind"] in ("Deployment", "StatefulSet") and c.get("replicas"):
            plural = "deployments" if c["kind"] == "Deployment" else "statefulsets"
            obj = KUBE.get_optional(f"/apis/apps/v1/namespaces/{ns}/{plural}/{c['name']}", read=kget) or {}
            if int((obj.get("status") or {}).get("readyReplicas", 0) or 0) < c["replicas"]:
                waiting.append(c["name"])
        elif c["kind"] == "VirtualMachine" and c.get("running"):
            vm = KUBE.get_optional(f"/apis/kubevirt.io/v1/namespaces/{ns}/virtualmachines/{c['name']}", read=kget) or {}
            if (vm.get("status") or {}).get("printableStatus") != "Running":
                waiting.append(c["name"])
    return waiting


def job_body(ns, ref, *, online=False):
    """The copy, then the check. Both claims are mounted with nothing else
    using them: the originals were stopped first."""
    block = ref["mode"] == "Block"
    if block:
        script = "\n".join([
            # pipefail: the progress filter must not hide a copy that failed.
            "set -e -o pipefail", "apk add --no-cache coreutils >/dev/null",
            "echo '==> copying'",
            # The new volume starts empty, so skipping blocks of zeros keeps
            # it as thin as the original.
            "dd if=/dev/src of=/dev/dst bs=4M conv=sparse,fsync status=progress 2>&1 | tr '\\r' '\\n'",
            "echo '==> verifying'",
            "cmp /dev/src /dev/dst && echo '==> verified'"])
        mounts = {"volumeDevices": [{"name": "src", "devicePath": "/dev/src"}, {"name": "dst", "devicePath": "/dev/dst"}]}
    else:
        script = "\n".join([
            "set -e -o pipefail", "apk add --no-cache rsync >/dev/null",
            "echo '==> copying'",
            "rsync -aHAX --numeric-ids --info=progress2 --no-inc-recursive /src/ /dst/ | tr '\\r' '\\n'",
            "echo '==> verifying'",
            # Every file compared by checksum; anything listed differs.
            "diff=$(rsync -aHAXn --checksum --numeric-ids --delete --out-format='%n' /src/ /dst/ | head -20)",
            'if [ -n "$diff" ]; then echo "==> differs: $diff"; exit 3; fi',
            "sync; echo '==> verified'"])
        if "recovery_disks" in ref:
            script = RECOVER.file_script(online)
        mounts = {"volumeMounts": [{"name": "src", "mountPath": "/src", "readOnly": True},
                                   {"name": "dst", "mountPath": "/dst"}]}
    # Each attempt its own: an earlier attempt's finished job lingers for a
    # day, and sharing its name read that job's result as this one's.
    name = ref.get("job_name") or f"{ref['claim'][:40].rstrip('-')}-reclass-copy"
    if online:
        name += "-seed"
    return name, {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": name, "namespace": ns, "labels": NAMES.labels("reclass", ref["claim"])},
        "spec": {"backoffLimit": 0, "ttlSecondsAfterFinished": 86400,
                 "template": {"metadata": {"labels": NAMES.labels("reclass", ref["claim"])},
                              "spec": {"restartPolicy": "Never",
                                       "containers": [{"name": "copy", "image": IMAGE, "command": ["sh", "-c", script],
                                                       "securityContext": {"runAsUser": 0}, **mounts}],
                                       "volumes": [{"name": "src", "persistentVolumeClaim": {"claimName": ref["claim"], "readOnly": not block}},
                                                   {"name": "dst", "persistentVolumeClaim": {"claimName": ref["temp"]}}]}}},
    }


def _log(ns, job):
    try:
        pods = _items(f"/api/v1/namespaces/{ns}/pods?labelSelector=" + urllib.parse.quote(f"job-name={job}", safe=""))
        if not pods:
            return ""
        return str(ktext(f"/api/v1/namespaces/{ns}/pods/{pods[0]['metadata']['name']}/log?tailLines=40") or "")
    except Exception:
        return ""


def copy_progress(log, size_bytes):
    """Where the copy is, from its own output: a percentage, the speed, and
    whether it has moved on to checking."""
    verifying = "==> verifying" in log
    pct, speed = 0, ""
    for line in log.splitlines():
        m = RSYNC.search(line)
        if m:
            pct, speed = int(m.group(2)), m.group(3)
        m = DD.search(line)
        if m and size_bytes:
            pct, speed = min(100, int(int(m.group(1)) * 100 / size_bytes)), m.group(2)
    return {"percent": 100 if verifying else pct, "speed": speed, "verifying": verifying,
            "verified": "==> verified" in log}


# The job's id on the temporary claim it creates (#1314): labels are the same
# for every move of a claim, so they alone cannot tell this move's claim from a
# leftover of an earlier one.
TEMP_STAMP = NAMES.key("reclass-job")


def _ours(found, ref):
    """Whether a claim of the temporary name is this move's. With the uid it
    kept, that uid; without, this job's stamp, on the class and size this move
    asks for. Either way with the move's labels. A claim an older Homestead
    created carries no stamp, so a move that lost its uid treats it as not its own."""
    meta = found.get("metadata") or {}
    labels = meta.get("labels") or {}
    if any(labels.get(key) != value for key, value in NAMES.labels("reclass", ref["claim"]).items()):
        return False
    if ref.get("temp_uid"):
        return meta.get("uid") == ref["temp_uid"]
    spec = found.get("spec") or {}
    return (bool(ref.get("temp_stamp")) and (meta.get("annotations") or {}).get(TEMP_STAMP) == ref["temp_stamp"]
            and spec.get("storageClassName") == ref.get("target")
            and ((spec.get("resources") or {}).get("requests") or {}).get("storage") == ref.get("size"))


def _not_ours(ref):
    return f"A volume named {ref['temp']} is there that this move did not create"


def _remove_temp(ns, ref):
    """Remove the temporary claim if it is this move's (_ours). False if one of that name stays."""
    path = f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{ref['temp']}"
    found = KUBE.get_optional(path, read=kget)
    if not found:
        return True
    meta = found.get("metadata") or {}
    if not _ours(found, ref):
        return False
    try:
        ksend("DELETE", path, {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": meta.get("uid")}})
    except urllib.error.HTTPError as error:
        if error.code == 409:
            return False
        if error.code != 404:
            raise
    return True


def _made_nothing(ref):
    """Rolling back from here, this move has no claim or copy job of its own yet."""
    return ref.get("temp_taken") or ref.get("rollback_from", ref.get("phase", "stop")) in ("stop", "stopping")


def _put_apps_back(ns, ref):
    """Start each app this rollback hasn't yet, one at a time, so one that can't be
    read or started keeps no other down. Those started are noted, so a retry leaves
    them as they are by then. Returns ({(kind, name): the job holding it}, {name: why it's down})."""
    started = ref.setdefault("rollback_started", [])
    held, down = {}, {}
    for c in ref["consumers"]:
        key = f"{c['kind']}/{c['name']}"
        # Off at the review and not stopped by this move: anything on now is someone's
        # choice since, and the cancel review never said this would turn it off.
        if key in started or (_off_at_review(c) and not c.get("stopped")):
            continue
        try:
            job = _other_job(_live(ns, c) or {})
            if job:
                held[(c["kind"], c["name"])] = job
                continue
            _start(ns, {"consumers": [c]})
            started.append(key)
        except Exception as error:
            down[c["name"]] = error
    return held, down


def _rollback(ns, ref, why, item=None):
    """Put everything back. item is the resolver's job: Cancel passes none, as its
    job is marked as being cancelled, so no round runs beside it and a save is refused."""
    # From here a retry can only carry on putting things back: if starting an app
    # fails, the next round must not take this move on to the copy. Saved before
    # the first write, so a restart finds it too. If it can't be saved this raises,
    # and nothing is written.
    if ref.get("phase") != "rolling-back":
        ref.update(rollback_from=ref.get("phase", "stop"), rollback_why=why, phase="rolling-back")
        if item is not None:
            OPS.checkpoint(item)
    if item is not None and _clock() < ref.get("rollback_next", 0):
        return "running", item.get("progress", 0), item.get("message", "")
    notes, removed = [], not _made_nothing(ref)
    if not _made_nothing(ref):
        job = ref.get("job") or ref.get("job_name")
        if job:
            try:
                ksend("DELETE", f"/apis/batch/v1/namespaces/{ns}/jobs/{job}?propagationPolicy=Background")
            except Exception as error:
                code = getattr(error, "code", None)
                if code != 404:
                    # A blip is tried again, for its time; a lasting fault can't keep the
                    # apps down. The start stays saved: no retry or Cancel gets new time.
                    if code is None or code == 429 or code >= 500:
                        now = _clock()
                        if now - ref.setdefault("job_delete_since", now) < START_LIMIT:
                            raise
                    removed = False
                    notes.append(f"The copy job {job} could not be stopped ({error}), so it may still be using the volumes.")
        # A claim that can't be deleted is no reason to leave the apps down.
        try:
            if not _remove_temp(ns, ref):
                removed = False
                notes.append(f"{_not_ours(ref)}, so it was left.")
        except Exception as error:
            removed = False
            notes.append(f"The new volume {ref['temp']} could not be confirmed removed ({error}), so it may still be there.")
    held, down = _put_apps_back(ns, ref)
    if down:
        said = (f"Putting things back: {', '.join(down)} still down ({next(iter(down.values()))}), and trying again. "
                "What could be started has been.")
        if item is None:
            raise ValueError(said)
        now = _clock()
        if now - ref.setdefault("rollback_since", now) >= NEEDS_ATTENTION:
            names, one = ", ".join(down), len(down) == 1
            it = "it" if one else "them"
            said = (f"This move needs attention. {names} {'is' if one else 'are'} still down ({next(iter(down.values()))}). "
                    f"Homestead tries to start {it} again once a minute, and the volume stays locked until then. "
                    f"Fix what stops {names} from starting, and the move ends.")
            ref["rollback_next"] = now + RETRY_EVERY
        return "running", item.get("progress", 0), said
    ref["phase"] = "rolled-back"
    # Put back: nothing of this move is left to hold, or the volume stays locked for good.
    ref.pop("retain_resources", None)
    why = ref.get("rollback_why", why)
    apps = ("everything else started again on the original" if held
            else "everything started again on the original")
    notes += [_stays_stopped(c, held[(c["kind"], c["name"])]) for c in ref["consumers"] if (c["kind"], c["name"]) in held]
    if notes:
        said = f"{apps[0].upper()}{apps[1:]}.{' The new volume was removed.' if removed else ''} {' '.join(notes)}"
    else:
        said = f"Nothing changed: {'the new volume was removed and ' if removed else ''}{apps}."
    # With no reason of its own this is a Cancel that took more than one try.
    return ("failed", 0, f"{why} {said}") if why else ("cancelled", 0, f"Cancelled. {said}")


# Kubernetes answering "not found" part-way: once is a race (a claim being
# replaced, a job cleaned up), so the step is tried again; this many in a row
# is not, and the job stops saying what was missing.
MISS_LIMIT = 12
BEFORE_SWAP = ("stop", "stopping", "create", "copy", "rolling-back")


def _missing(error):
    path = urllib.parse.urlparse(getattr(error, "url", "") or getattr(error, "filename", "") or "").path
    parts = [part for part in path.split("/") if part]
    return " ".join(parts[-2:]) if len(parts) >= 2 else "something it needed"


def resolve(item):
    """One step, and a "not found" from Kubernetes taken in its stride.

    The operations poll marks a job failed on any 404 it sees, which left a
    move stopped half-way through its swap. Every step here is safe to run
    again, so a 404 is retried; only a persistent one stops the job - before
    the swap by putting everything back, after it by saying what is left.
    """
    ref = item["ref"]
    try:
        result = _resolve(item)
        ref.pop("misses", None)
        return result
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        what = _missing(error)
        ref["misses"] = int(ref.get("misses", 0) or 0) + 1
        if ref["misses"] < MISS_LIMIT:
            return "running", item.get("progress", 0), f"Kubernetes did not find {what}. Trying again."
        ref.pop("misses", None)
        if ref.get("phase", "stop") in BEFORE_SWAP:
            return _rollback(ref["namespace"], ref, f"Kubernetes kept answering that {what} does not exist.", item)
        return "failed", item.get("progress", 0), (
            f"Stopped at '{ref.get('phase')}': Kubernetes kept answering that {what} does not exist. "
            "Nothing is lost, because the original is kept as an old copy, and Resume job continues from this step.")


def resumable(item):
    """Why a stopped move cannot carry on, or "" when it can."""
    phase = (item.get("ref") or {}).get("phase", "stop")
    if phase == "stop" and item.get("ref", {}).get("review_fences") and not item["ref"].get("stop_attempted"):
        return "the first review expired or changed, so start a new review instead"
    if phase in ("rolled-back", "done"):
        return "it finished: everything was put back or completed"
    return ""


def _waited_out(ref, key):
    """Has this wait lasted START_LIMIT? When it has, its start is dropped, so a
    Carry on gets the time again."""
    now = _clock()
    if now - ref.setdefault(key, now) < START_LIMIT:
        return False
    ref.pop(key)
    return True


COPY_MARK = "homestead.io/storage-copy-job"
# A review on hold is asked again this often, not every round: it reads a lot.
RECHECK = 60


def _live(ns, c):
    """A workload this move would stop, as it is now; None if gone or not one it stops."""
    path = {"Deployment": f"/apis/apps/v1/namespaces/{ns}/deployments/{c['name']}",
            "StatefulSet": f"/apis/apps/v1/namespaces/{ns}/statefulsets/{c['name']}",
            "CronJob": f"/apis/batch/v1/namespaces/{ns}/cronjobs/{c['name']}",
            "VirtualMachine": f"/apis/kubevirt.io/v1/namespaces/{ns}/virtualmachines/{c['name']}"}.get(c["kind"])
    return KUBE.get_optional(path, read=kget) if path else None


def _job_named(ident):
    try:
        return next((job.get("title") for job in OPS.stored() if job.get("id") == ident), "") or ident
    except Exception:
        return ident


def _other_job(obj):
    """The job holding this workload. This engine never writes the mark, so it is
    always another job's."""
    mark = ((obj.get("metadata") or {}).get("annotations") or {}).get(COPY_MARK)
    return _job_named(mark) if mark else ""


def _held_elsewhere(ns, ref):
    """{(kind, name): the job holding it}: the apps a rollback must not start."""
    held = {}
    for c in ref["consumers"]:
        job = _other_job(_live(ns, c) or {})
        if job:
            held[(c["kind"], c["name"])] = job
    return held


def _named(held):
    return ", ".join(f"{name} ({job})" for (_, name), job in held.items())


def _was(c):
    """How an app was at its review, for one left for a person to start."""
    if "replicas" in c:
        return f"it was at {c['replicas']} replica{'' if c['replicas'] == 1 else 's'}"
    if c["kind"] == "CronJob":
        return "it was suspended" if c.get("suspend") else "it was not suspended"
    return f"its run strategy was {c.get('run_strategy')}"


def _stays_stopped(c, job):
    return f"{c['name']} ({job}) stays stopped because another job holds it. {_was(c)[:1].upper() + _was(c)[1:]}."


def _off_at_review(c):
    return (c.get("replicas") == 0 or (c["kind"] == "CronJob" and c.get("suspend"))
            or (c["kind"] == "VirtualMachine" and c.get("run_strategy") == "Halted"))


def cancel_starts(ref):
    """What Cancel says about the apps: the count it starts each at, and any it leaves."""
    try:
        held = _held_elsewhere(ref["namespace"], ref)
    except Exception:
        held = {}
        words = ["Leaves stopped any app that another job holds. That could not be read just now."]
    else:
        words = [f"Leaves {c['name']} stopped: another job holds it ({held[(c['kind'], c['name'])]}). {_was(c)[:1].upper() + _was(c)[1:]}"
                 for c in ref.get("consumers") or [] if (c["kind"], c["name"]) in held]
    starts = []
    for c in ref.get("consumers") or []:
        if (c["kind"], c["name"]) in held or _off_at_review(c):
            continue
        if "replicas" in c:
            starts.append(f"{c['name']} at {c['replicas']} replica{'' if c['replicas'] == 1 else 's'}")
        else:
            starts.append(f"{c['name']} as it was")
    if starts:
        words.insert(0, f"Starts {', '.join(starts)}, on the original {ref['claim']}")
    return words


def _looks_stopped(ns, ref):
    """The apps this move would stop that are not as its review recorded them, those
    another job holds, and those gone: (names, {(kind, name): job}, names)."""
    found, held, gone = [], {}, []
    for c in ref["consumers"]:
        if c["kind"] not in ("Deployment", "StatefulSet", "CronJob", "VirtualMachine"):
            continue
        obj = _live(ns, c)
        if obj is None:
            gone.append(c["name"])
            continue
        spec = obj.get("spec") or {}
        job = _other_job(obj)
        if job:
            held[(c["kind"], c["name"])] = job
        elif (c.get("stopped")
                or (c["kind"] in ("Deployment", "StatefulSet") and c.get("replicas") and not int(spec.get("replicas") or 0))
                or (c["kind"] == "CronJob" and spec.get("suspend") and not c.get("suspend"))
                or (c["kind"] == "VirtualMachine" and _vm_strategy(spec) == "Halted" and c.get("run_strategy") != "Halted")):
            found.append(c["name"])
    return found, held, gone


def _review_lost(item, ns, ref, why):
    """The review no longer holds, before this step stopped anything. That alone
    is no proof nothing stopped: a restart after the first stop write can lose the
    note that it was tried. So this ends only with every app seen as reviewed; any
    other answer stays with a person, whose Cancel starts them again. A job on hold
    is still running, which is all that keeps its guards."""
    ref["review_recheck"] = _clock() + RECHECK
    progress = item.get("progress", 0)
    try:
        stopped, held, gone = _looks_stopped(ns, ref)
    except Exception:
        return "running", progress, (f"{why} Whether its apps were stopped could not be checked, so this move is waiting to "
                                     "check. Nothing was started or retried. Cancel starts them again on the original.")
    if held or stopped:
        said = [why]
        if stopped:
            said.append(f"An app looks stopped ({', '.join(stopped)}), perhaps by an earlier try of this move.")
        if held:
            said.append(f"Another job holds {_named(held)}.")
        said.append("This move is waiting for a decision. Nothing was started or retried.")
        if stopped:
            said.append("Cancel starts it again on the original." if not held else
                        f"Cancel starts {', '.join(stopped)} again on the original.")
        if held:
            said.append("Cancel leaves what another job holds stopped.")
        return "running", progress, " ".join(said)
    ref["phase"] = "rolled-back"
    seen = f"{', '.join(gone)} has been removed. Every other app is as reviewed" if gone else "Every app is as reviewed"
    return "failed", 0, f"{why} {seen}. Review again."


def _resolve(item):
    ref = item["ref"]
    ns, claim = ref["namespace"], ref["claim"]
    phase = ref.get("phase", "stop")
    size = _bytes(ref.get("size"))

    if phase == "rolling-back":
        return _rollback(ns, ref, ref.get("rollback_why", ""), item)
    if phase == "stop":
        if ref.get("review_fences"):
            if ref.get("stop_attempted"):
                raise ValueError("Stopping the apps was interrupted. Check them and this job before recovering. Nothing was retried.")
            if _clock() < ref.get("review_recheck", 0):
                return "running", item.get("progress", 0), item.get("message", "")
            try:
                current = plan(ns, claim, ref["target"], capture=True)
            except Exception as error:
                # Preflight has made no writes. In particular, a 404 must not
                # enter the older copy-phase rollback/restart handler. A read can
                # pass, so this gets its time.
                # Once its time is up it stays up: it has seen too much to go back to waiting.
                now = _clock()
                if now - ref.setdefault("review_since", now) >= START_LIMIT:
                    return _review_lost(item, ns, ref, f"The initial review could not be verified for {START_LIMIT // 60} minutes.")
                raise ValueError("The first review could not be confirmed. Waiting to check. Nothing was started or retried.") from error
            if not current["ok"] or current["_fences"] != ref["review_fences"]:
                return _review_lost(item, ns, ref, "Volume use or identity changed before stopping workloads.")
        _steps(item, "stop")
        if ref.get("review_fences"):
            ref["stop_attempted"] = True
            # Saved before the first write, or a restart forgets it tried. If this
            # can't be saved it raises, and nothing is stopped, so this is no attempt.
            try:
                OPS.checkpoint(item)
            except Exception:
                ref.pop("stop_attempted")
                raise
        try:
            _stop(ns, ref)
        except Exception as error:
            if ref.get("review_fences"):
                ref["retain_resources"] = True
                raise ValueError("Stopping the apps was interrupted. Check this job and the apps before recovering. Nothing was restarted automatically.") from error
            raise
        ref["phase"] = "stopping"
        return "running", 5, "Stopping " + ", ".join(c["name"] for c in ref["consumers"]) if ref["consumers"] else "Nothing uses it"
    if phase == "stopping":
        _steps(item, "stop")
        _close_helpers(ns, claim)
        left = _using_pods(ns, claim)
        if left:
            pods = f"{len(left)} pod{'s' if len(left) != 1 else ''}"
            if _waited_out(ref, "stopping_since"):
                return _rollback(ns, ref, f"{pods} did not let go of {claim} within {START_LIMIT // 60} minutes, "
                                 "perhaps because of a long shutdown grace period.", item)
            return "running", 8, f"Waiting for {pods} to let go of {claim}"
        ref["phase"] = "create"
        return "running", 10, f"{claim} is free"
    if phase == "create":
        _steps(item, "create")
        ref["temp_stamp"] = item["id"]
        body = {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
                "metadata": {"name": ref["temp"], "namespace": ns, "labels": NAMES.labels("reclass", claim),
                             "annotations": {TEMP_STAMP: item["id"]}},
                "spec": {**ref["claim_spec"], "storageClassName": ref["target"],
                         "resources": {"requests": {"storage": ref["size"]}}}}
        try:
            made = ksend("POST", f"/api/v1/namespaces/{ns}/persistentvolumeclaims", body)
            ref["temp_uid"] = ((made or {}).get("metadata") or {}).get("uid", "")
        except urllib.error.HTTPError as error:
            if error.code != 409:
                return _rollback(ns, ref, f"The new volume could not be made (HTTP {error.code}).", item)
            # Its name is taken: carry on only with this move's own claim, made
            # by an earlier try whose reply was lost (#1314).
            found = KUBE.get_optional(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{ref['temp']}", read=kget)
            if not found:
                return "running", 10, f"{claim} is free"
            if not _ours(found, ref):
                # Nothing of this move's was made, so nothing is deleted.
                ref["temp_taken"] = True
                return _rollback(ns, ref, f"{_not_ours(ref)}, so the move stopped. Delete {ref['temp']} if nothing "
                                 "needs it, then move the volume again.", item)
            ref.setdefault("temp_uid", (found.get("metadata") or {}).get("uid", ""))
        name, job = job_body(ns, ref)
        try:
            ksend("POST", f"/apis/batch/v1/namespaces/{ns}/jobs", job)
        except urllib.error.HTTPError as error:
            if error.code != 409:
                return _rollback(ns, ref, f"The copy could not start (HTTP {error.code}).", item)
        ref.update(phase="copy", job=name, copy_since=time.time())
        return "running", 12, f"Making the new volume on {ref['target']}"
    if phase == "copy":
        job = KUBE.get_optional(f"/apis/batch/v1/namespaces/{ns}/jobs/{ref['job']}", read=kget)
        if not job:
            return _rollback(ns, ref, "The copy job went missing.", item)
        status = job.get("status") or {}
        log = _log(ns, ref["job"])
        progress = copy_progress(log, size)
        _steps(item, "verify" if progress["verifying"] else "copy", progress)
        if status.get("succeeded") and progress["verified"]:
            ref["phase"] = "swap"
            return "running", 80, "Copy checked: every byte matches"
        if status.get("failed"):
            why = next((line[4:] for line in reversed(log.splitlines()) if line.startswith("==> differs")), "")
            tail = " ".join(log.split()[-30:])
            return _rollback(ns, ref, (f"The copy did not match the original ({why})." if why
                                       else f"The copy failed. Last output: {tail[-240:]}"), item)
        if progress["verifying"]:
            return "running", 70, "Checking the copy against the original"
        # A job counts a pod that cannot start - its new volume never made -
        # as active, so what matters is whether the pod itself got going.
        pods = _items(f"/api/v1/namespaces/{ns}/pods?labelSelector="
                      + urllib.parse.quote(f"job-name={ref['job']}", safe=""))
        started = any((pod.get("status") or {}).get("phase") in ("Running", "Succeeded", "Failed") for pod in pods)
        if not started:
            waited = time.time() - ref.get("copy_since", time.time())
            if waited > START_LIMIT:
                tmp = KUBE.get_optional(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{ref['temp']}", read=kget) or {}
                phase = (tmp.get("status") or {}).get("phase", "missing")
                return _rollback(ns, ref, f"The copy never started: after {int(waited // 60)} min {int(waited % 60)} s the new volume on "
                                 f"{ref['target']} is still {phase}.", item)
            return "running", 13, "Waiting for the new volume to attach"
        return "running", 15 + int(progress["percent"] * 0.5), (
            f"Copying {progress['percent']}%" + (f" at {progress['speed']}" if progress["speed"] else ""))
    if phase == "swap":
        _steps(item, "swap")
        result = _swap(item, ns, ref)
        if ref["phase"] == "swap" and _waited_out(ref, "swap_since"):
            # With no new volume yet nothing has been swapped, so it can all go back.
            if not ref.get("new_pv"):
                return _rollback(ns, ref, f"The new volume was not bound within {START_LIMIT // 60} minutes.", item)
            return "failed", item.get("progress", 0), (
                f"Stopped at 'swap' after {START_LIMIT // 60} minutes: {result[2]}. Nothing is lost, because the original is "
                "kept as an old copy, and Resume job continues from this step.")
        return result
    if phase == "start":
        _steps(item, "start")
        _start(ns, ref)
        ref.update(phase="starting", started_at=time.time())
        return "running", 92, "Starting everything again"
    if phase == "starting":
        _steps(item, "start")
        waiting = _started(ns, ref)
        if waiting and time.time() - ref.get("started_at", 0) < 600:
            return "running", 95, "Waiting for " + ", ".join(waiting) + " to be ready"
        _steps(item, "done")
        ref["phase"] = "done"
        item["old_pv"] = ref["old_pv"]
        tail = (f" {', '.join(waiting)} has not started yet. See its page." if waiting else "")
        return ("succeeded", 100, f"{claim} is on {ref['target']} now. The old copy is kept as {ref['old_pv']} "
                "until it is removed on the Volumes page." + tail + (f" {ref['schedules']}" if ref.get("schedules") else ""))
    return item.get("status", "succeeded"), item.get("progress", 100), item.get("message", "")


def _swap(item, ns, ref):
    """The temporary claim's volume takes the original's name. Each part is
    safe to run again, so a restart part-way carries on."""
    claim, temp = ref["claim"], ref["temp"]
    if not ref.get("new_pv"):
        tmp = KUBE.get_optional(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{temp}", read=kget) or {}
        if tmp and not _ours(tmp, ref):
            # Its volume is not this move's copy: never recorded as the new volume.
            return _swap_stopped(item, ref)
        if not (tmp.get("spec") or {}).get("volumeName"):
            return "running", 82, "Waiting for the new volume to be bound"
        ref["new_pv"] = tmp["spec"]["volumeName"]
        # Saved before the first write, or a restart after the temporary claim goes
        # no longer knows which volume holds the copy.
        OPS.checkpoint(item)
    old_pv, new_pv = ref["old_pv"], ref["new_pv"]
    # 1. Both volumes keep their data whatever happens to their claims.
    for pv in (old_pv, new_pv):
        ksend("PATCH", f"/api/v1/persistentvolumes/{pv}", {"spec": {"persistentVolumeReclaimPolicy": "Retain"}},
              ctype="application/merge-patch+json")
    ksend("PATCH", f"/api/v1/persistentvolumes/{old_pv}",
          {"metadata": {"annotations": {OLD_COPY: f"{ns}/{claim}"}}}, ctype="application/merge-patch+json")
    try:
        ksend("DELETE", f"/apis/batch/v1/namespaces/{ns}/jobs/{ref['job']}?propagationPolicy=Background")
    except urllib.error.HTTPError:
        pass
    # 2. The temporary claim goes, and its volume is freed to be claimed again.
    # Only this move's own, and only by its uid: one of that name made by
    # anyone else is left, and the move stops there (#1314).
    found = KUBE.get_optional(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{temp}", read=kget)
    if found:
        if not _ours(found, ref):
            return _swap_stopped(item, ref)
        try:
            ksend("DELETE", f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{temp}",
                  {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": (found.get("metadata") or {}).get("uid")}})
        except urllib.error.HTTPError as error:
            if error.code not in (404, 409):    # gone, or replaced since: the next round looks again
                raise
        return "running", 84, "Releasing the new volume from its temporary name"
    pv = KUBE.get_optional(f"/api/v1/persistentvolumes/{new_pv}", read=kget) or {}
    ref_claim = (pv.get("spec") or {}).get("claimRef") or {}
    if ref_claim.get("name") == temp:
        ksend("PATCH", f"/api/v1/persistentvolumes/{new_pv}", {"spec": {"claimRef": None}},
              ctype="application/merge-patch+json")
    # 3. The original claim goes; its volume stays, released, as the old copy.
    current = KUBE.get_optional(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{claim}", read=kget)
    if current and (current.get("spec") or {}).get("volumeName") == old_pv:
        if not (current.get("metadata") or {}).get("deletionTimestamp"):
            ksend("DELETE", f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{claim}")
            return "running", 86, f"Letting go of the original {claim}"
        return "running", 86, _held(ns, ref, current)
    # 4. A claim of the original name, bound to the new volume.
    if not current:
        body = {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
                "metadata": {"name": claim, "namespace": ns, "labels": ref.get("labels") or {},
                             "annotations": ref.get("annotations") or {}},
                "spec": {**ref["claim_spec"], "storageClassName": ref["target"], "volumeName": new_pv,
                         "resources": {"requests": {"storage": ref["size"]}}}}
        ksend("POST", f"/api/v1/namespaces/{ns}/persistentvolumeclaims", body)
        return "running", 88, f"{claim} now points at the new volume"
    if (current.get("status") or {}).get("phase") != "Bound":
        return "running", 89, f"Waiting for {claim} to bind to the new volume"
    # 5. The new volume is deleted with its claim again, as the class says.
    policy = next((r.get("reclaim", "Delete") for r in storage_classes() if r["name"] == ref["target"]), "Delete")
    ksend("PATCH", f"/api/v1/persistentvolumes/{new_pv}", {"spec": {"persistentVolumeReclaimPolicy": policy}},
          ctype="application/merge-patch+json")
    if "schedules" not in ref:
        ref["schedules"] = carry_schedules(ns, claim, old_pv, new_pv)
    ref["phase"] = "start"
    return "running", 90, f"{claim} is on {ref['target']}"


def _swap_stopped(item, ref):
    return "failed", item.get("progress", 0), (
        f"{_not_ours(ref)}, so the move stopped at 'swap'. The apps stay stopped, and the original volume is kept. "
        f"Delete {ref['temp']} if nothing needs it. Resume the job to carry on from this step.")


def _held(ns, ref, claim_obj):
    """Why a deleted claim is still there, and anything done about it.

    Kubernetes keeps a claim that any pod still mounts. What was stopped for
    the move can have been started again meanwhile - by hand, or by whatever
    manages it - so that is stopped again; anything else is named.
    """
    claim = ref["claim"]
    again = []
    for c in ref["consumers"]:
        if c["kind"] not in ("Deployment", "StatefulSet"):
            continue
        plural = "deployments" if c["kind"] == "Deployment" else "statefulsets"
        obj = KUBE.get_optional(f"/apis/apps/v1/namespaces/{ns}/{plural}/{c['name']}", read=kget)
        if obj and int((obj.get("spec") or {}).get("replicas") or 0) > 0:
            c["stopped"] = False
            again.append(c["name"])
    if again:
        _stop(ns, ref)
        return (f"{', '.join(again)} had started again and was holding the original {claim}, "
                "so it was stopped again")
    closed = _close_helpers(ns, claim)
    if closed:
        return f"Closed the file browser that was holding the original {claim}"
    cleared, others = _clear_finished(ns, claim)
    if cleared:
        return (f"Removed {len(cleared)} finished pod{'' if len(cleared) == 1 else 's'} still naming the original "
                f"{claim} ({', '.join(cleared[:2])}): Kubernetes keeps a claim any pod names, finished or not")
    if others:
        return (f"Waiting for the finished pod{'' if len(others) == 1 else 's'} {', '.join(others[:3])} to be removed: "
                f"Kubernetes keeps {claim} while any pod names it, finished or not. Delete "
                f"{'it' if len(others) == 1 else 'them'} (kubectl -n {ns} delete pod {others[0]}) and this carries on")
    pods = [p["metadata"]["name"] for p in _using_pods(ns, claim)]
    if pods:
        return (f"Waiting for {', '.join(pods[:3])}{' and more' if len(pods) > 3 else ''} to stop using "
                f"{claim}: Kubernetes keeps a claim while a pod mounts it. Stop "
                f"{'it' if len(pods) == 1 else 'them'} and this carries on")
    others = [f for f in (claim_obj.get("metadata") or {}).get("finalizers") or []
              if f != "kubernetes.io/pvc-protection"]
    if others:
        return f"Waiting for {', '.join(others)} to release the original {claim}"
    return f"Letting go of the original {claim}"


# ---- the old copies --------------------------------------------------------------

def old_copies():
    """Originals kept after a move, until someone removes them."""
    out = []
    for pv in _items("/api/v1/persistentvolumes"):
        meta = pv.get("metadata") or {}
        was = (meta.get("annotations") or {}).get(OLD_COPY)
        if not was or (pv.get("status") or {}).get("phase") != "Released":
            continue
        csi = pv.get("spec", {}).get("csi") or {}
        out.append({"pv": meta["name"], "was": was, **({"volume":csi["volumeHandle"]} if csi.get("driver") == "driver.longhorn.io" and csi.get("volumeHandle") else {}), "storage_class": (pv.get("spec") or {}).get("storageClassName", ""),
                    "size": ((pv.get("spec") or {}).get("capacity") or {}).get("storage", ""),
                    "since": meta.get("creationTimestamp", "")})
    return out


def remove_old_copy(pv, ops):
    if not isinstance(pv, str) or len(pv) > 253 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", pv):
        raise ValueError("Choose a valid backing volume")
    # Serialize with handoff progression and job creation. A failed/cancelled
    # move still needs its original until recovery explicitly completes; hiding
    # its job is not permission to destroy that recovery copy.
    with ops.transaction():
        for item in ops.stored():
            ref = item.get("ref", {})
            if (item.get("kind") == "reclass" and pv in (ref.get("old_pv"), ref.get("cutover", {}).get("old_pv")) and
                    (item.get("status") != "succeeded" or ref.get("retain_resources"))):
                raise ValueError("This original volume is protected by a storage move. Finish its recovery before removing the old copy.")
        return _remove_old_copy(pv)


def _remove_old_copy(pv):
    obj = KUBE.get_optional(f"/api/v1/persistentvolumes/{pv}", read=kget)
    if not obj or not ((obj.get("metadata") or {}).get("annotations") or {}).get(OLD_COPY):
        raise ValueError(f"{pv} is not an old copy Homestead kept")
    if (obj.get("status") or {}).get("phase") != "Released":
        raise ValueError(f"{pv} is in use again, so it is not removed")
    if obj.get("metadata", {}).get("deletionTimestamp"):
        raise ValueError(f"{pv} is already being deleted. Check its progress.")
    # Deleted the way its class deletes volumes: the provisioner removes the
    # data along with it.
    ksend("PATCH", f"/api/v1/persistentvolumes/{pv}", {"metadata": JOURNAL.identity(obj), "spec": {"persistentVolumeReclaimPolicy": "Delete"}},
          ctype="application/merge-patch+json")
    return {"ok": True, "detail": f"removing the old copy {pv}"}


def _remove_old_copy_route(pv):
    homestead_routes.forget("vol")
    return remove_old_copy(pv, OPS)


# The Volumes page asks for them on every refresh: kept as long as its main
# reads, and dropped by a write to a backing volume or a claim (homestead_kube)
# and by a move that ends (#978).
OLD_COPIES_KEY = "oldcopies"

# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("GET", "/api/volumes/old-copies"): ("viewer", lambda request: homestead_routes.cached(
        OLD_COPIES_KEY, homestead_routes.PAGE_SECONDS, old_copies)),
    ("POST", "/api/volumes/old-copies/remove"): ("admin", lambda request: _remove_old_copy_route(request.body.get("pv", ""))),
}
