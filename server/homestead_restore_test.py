"""Restore tests: does an app's backup actually bring it back?

A backup that has never been restored is a hope. A restore test restores the
newest completed Longhorn backup of each of an app's volumes into new volumes,
starts a copy of the app on them, and checks that the copy becomes ready and
answers on its ports. Then everything it made is removed, whatever happened,
and the result is recorded on the app (homestead.io/restore-tested).

The copy must not touch anything real:

* it runs beside the app, in its namespace, so the app's ConfigMaps and
  Secrets resolve - but under labels of its own, so no Service sends it
  traffic, with no host network, LAN attachment, host ports or passthrough
  devices, and without the app's service account token;
* a NetworkPolicy lets in only Homestead's check and lets out only DNS;
* every volume that is not one of the restored ones - an NFS share, a host
  path, a claim with no backup - is replaced by an empty one, so the copy
  cannot write to live data.

Restore tests run one at a time, outside the maintenance window, only when
Longhorn has room for the restored volumes. Monthly, for every app with
backups, when switched on (Data Protection); Test now runs one at any time.

The test is a job. Its steps run in the job's resolver under the operations
lock every replica shares, each checkpointed before it writes, so a restart
carries it on rather than repeating it.
"""
import copy
import json
import time
import urllib.error

import homestead_cancel_rerun as RERUN
import homestead_cache as CACHE
import homestead_kube as KUBE
import homestead_lhcapacity as LHCAP
import homestead_log_view as LOG_VIEW
import homestead_operations as OPS

KIND = "restore-test"
EVERY = 30 * 86400
READY_WAIT = 600            # the copy has this long to become ready
ANSWER_WAIT = 180           # then this long to answer on a port
RESULT = "restore-tested"   # annotation suffix on the app
LABEL = "restore-test"      # label suffix on everything a test makes
# What the Data protection list would restore for each app, kept a little longer
# than the page's 15 s refresh. The key starts with "lhbackups", so a backup
# made or deleted here forgets it (homestead_longhorn._bust); a test starting or
# finishing forgets it too.
PLANS = "lhbackups-restore-test-plans"
PLANS_SECONDS = 30
KEEP_VOLUMES = ("configMap", "secret", "downwardAPI", "projected", "emptyDir", "serviceAccountToken")

# Bound by server.py.
kget = ksend = None
names = None
backups = lambda volume=None, strict=False: []   # Longhorn backups of a volume (None: every one), newest first
restore = lambda cfg: {}                    # homestead_longhorn.restore_backup
restore_status = lambda item: ("running", 0, "")   # homestead_operations' volume-restore resolver
csi_cleanup = lambda: []
capacity = lambda: {}
ask = lambda target: {"ok": False}          # homestead_uptime.ask_ports
self_namespace = "lab"
workloads = lambda: []                      # server.py's workload list, as cached
app_settings = lambda: {}                   # server.py's settings, where switching tests on is kept
save_app_settings = dns_name = None


# What bind() puts back for an argument it is not given: the module's own default,
# not the last bind's (a test's fake must not outlive the test).
_UNBOUND = {"workloads": workloads, "app_settings": app_settings, "save_app_settings": save_app_settings, "dns_name": dns_name}


def bind(_kget, _ksend, _names, _backups, _restore, _restore_status, _csi_cleanup, _capacity, _ask, _self_namespace,
         _workloads=None, _settings=None, _save_settings=None, _dns_name=None):
    global kget, ksend, names, backups, restore, restore_status, csi_cleanup, capacity, ask, self_namespace
    global workloads, app_settings, save_app_settings, dns_name
    kget, ksend, names, backups, restore, restore_status = _kget, _ksend, _names, _backups, _restore, _restore_status
    csi_cleanup, capacity, ask, self_namespace = _csi_cleanup, _capacity, _ask, _self_namespace
    if _workloads is not None:
        workloads, app_settings, save_app_settings, dns_name = _workloads, _settings, _save_settings, _dns_name
    else:
        workloads, app_settings, save_app_settings, dns_name = (
            _UNBOUND[n] for n in ("workloads", "app_settings", "save_app_settings", "dns_name"))


def _send(method, path, body=None):
    """A write that is done if Kubernetes says it already was."""
    try:
        return ksend(method, path, body) if body is not None else ksend(method, path)
    except urllib.error.HTTPError as error:
        if (method == "POST" and error.code == 409) or (method == "DELETE" and error.code == 404):
            return None
        raise


def last_result(annotations):
    try:
        kept = json.loads((annotations or {}).get(names.key(RESULT)) or "null")
    except ValueError:
        return None
    if isinstance(kept, dict) and kept.get("message"):      # one an earlier version kept
        kept["message"] = _shown(kept["message"])
    return kept


def plan(ns, dep, backups_of=None):
    """What a test of this app restores: [{claim, volume, backup, ...}], and what it cannot.
    backups_of(volume) gives a volume's backups, newest first (default: backups)."""
    backups_of = backups_of or backups
    claims = sorted({(v.get("persistentVolumeClaim") or {}).get("claimName")
                     for v in dep["spec"]["template"]["spec"].get("volumes") or []} - {None, ""})
    rows, without = [], []
    for claim in claims:
        pvc = KUBE.get_optional(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{claim}", read=kget) or {}
        pv_name = (pvc.get("spec") or {}).get("volumeName")
        pv = KUBE.get_optional(f"/api/v1/persistentvolumes/{pv_name}", read=kget) if pv_name else None
        csi = ((pv or {}).get("spec") or {}).get("csi") or {}
        if csi.get("driver") != "driver.longhorn.io":
            without.append({"claim": claim, "why": "not a Longhorn volume"})
            continue
        klass = (pvc.get("spec") or {}).get("storageClassName")
        sc = KUBE.get_optional(f"/apis/storage.k8s.io/v1/storageclasses/{klass}", read=kget) if klass else None
        if (sc or {}).get("volumeBindingMode") == "WaitForFirstConsumer":
            # A restore waits for its claim to bind, which this class does only once something mounts it.
            without.append({"claim": claim, "why": "its storage class makes a volume only once an app mounts it"})
            continue
        found = [b for b in backups_of(csi.get("volumeHandle") or pv_name) if b.get("restorable")]
        if not found:
            without.append({"claim": claim, "why": "no completed backup"})
            continue
        newest = found[0]
        rows.append({"claim": claim, "volume": csi.get("volumeHandle") or pv_name, "backup": newest["name"],
                     "created": newest.get("created", ""), "size_gb": newest.get("volume_size_gb", 1),
                     "storage_class": (pvc.get("spec") or {}).get("storageClassName") or ""})
    return rows, without


def deployment_identity(ns, name, dep):
    """The Deployment and generation an approved restore test may use.

    Kubernetes changes resourceVersion for status and metadata writes too. A
    missing generation must not make an older, persisted approval valid.
    """
    meta = (dep or {}).get("metadata") or {}
    if ((meta.get("namespace"), meta.get("name")) != (ns, name)
            or not isinstance(meta.get("uid"), str) or not meta["uid"]
            or type(meta.get("generation")) is not int or meta["generation"] < 1):
        raise ValueError("The app's Kubernetes identity/version could not be verified")
    return {key: meta[key] for key in ("namespace", "name", "uid", "generation")}


def approval_plan(ns, name, dep):
    """A fresh restore plan bound to the Deployment revision that supplied it."""
    identity = deployment_identity(ns, name, dep)
    rows, without = plan(ns, dep)
    return {"deployment": identity, "rows": rows, "without": without}


def _approved_deployment(ref, dep):
    if "approved_plan" not in ref:
        return True
    approved = ref["approved_plan"]
    if not isinstance(approved, dict):
        return False
    try:
        current = deployment_identity(ref["namespace"], ref["name"], dep)
    except ValueError:
        return False
    return current == approved.get("deployment")


def _tags(text):
    return [t.strip() for t in str(text or "").split(",") if t.strip()]


def room_for(rows, cap, classes):
    """Whether Longhorn has room for every restored volume at its class's
    copies, on the disks and hosts its class's tags allow (#16-4)."""
    for row in rows:
        params = classes.get(row["storage_class"]) or {}
        copies = str(params.get("numberOfReplicas") or "3")
        room = LHCAP.class_room(cap, int(copies) if copies.isdigit() else 3, _tags(params.get("diskSelector")),
                                _tags(params.get("nodeSelector")), params.get("dataEngine") or "v1")
        if float(room or 0) < float(row["size_gb"]) * 1.2:
            return False
    total = sum(float(r["size_gb"]) for r in rows)
    return float(LHCAP.class_room(cap, 1) or 0) >= total * 1.2


def due(workload, now):
    last = workload.get("restore_tested") or {}
    return not last or now - float(last.get("at") or 0) >= EVERY


def pick(workloads, operations, enabled, window_open, now, classes):
    """The next app to test, with its plan, or None: one at a time, never in
    the maintenance window, and only with room for its restored volumes."""
    if not enabled or window_open:
        return None
    if any(o.get("kind") == KIND and o.get("status") in ("queued", "running") for o in operations or []):
        return None
    cap = None
    for w in sorted(workloads or [], key=lambda w: float((w.get("restore_tested") or {}).get("at") or 0)):
        if not w.get("claims") or w.get("platform") or w.get("self") or w.get("homestead") \
                or w.get("managed_smb") or w.get("managed_nfs") or w.get("site") or not due(w, now):
            continue
        dep = KUBE.get_optional(f"/apis/apps/v1/namespaces/{w['ns']}/deployments/{w['name']}", read=kget)
        if not dep:
            continue
        rows, _ = plan(w["ns"], dep)
        if not rows:
            continue
        cap = cap if cap is not None else capacity()
        if room_for(rows, cap, classes):
            return w
    return None


def _copy_name(item):
    return f"restore-test-{item['id'][:10]}"


def _restored_name(item, index):
    return f"restore-test-{item['id'][:10]}-{index}"


def copy_of(dep, item, rows):
    """The app's Deployment as an isolated copy on the restored volumes."""
    test = item["id"]
    spec = copy.deepcopy(dep["spec"]["template"]["spec"])
    restored = {r["claim"]: r["restored"] for r in rows}
    volumes = []
    for v in spec.get("volumes") or []:
        claim = (v.get("persistentVolumeClaim") or {}).get("claimName")
        if claim in restored:
            volumes.append({"name": v["name"], "persistentVolumeClaim": {"claimName": restored[claim]}})
        elif v.get("projected"):
            # Without any service-account token it projects: the copy gets none.
            sources = [s for s in v["projected"].get("sources") or [] if "serviceAccountToken" not in s]
            volumes.append({**v, "projected": {**v["projected"], "sources": sources}} if sources
                           else {"name": v["name"], "emptyDir": {}})
        elif any(k in v for k in KEEP_VOLUMES):
            volumes.append(v)
        else:                                       # a share, a host path, a claim with no backup
            volumes.append({"name": v["name"], "emptyDir": {}})
    spec["volumes"] = volumes
    for key in ("hostNetwork", "hostPID", "hostIPC", "nodeName", "affinity", "nodeSelector", "topologySpreadConstraints"):
        spec.pop(key, None)
    if spec.get("dnsPolicy") == "ClusterFirstWithHostNet":
        spec["dnsPolicy"] = "ClusterFirst"
    spec["automountServiceAccountToken"] = False
    spec["restartPolicy"] = "Always"
    for container in (spec.get("containers") or []) + (spec.get("initContainers") or []):
        for port in container.get("ports") or []:
            port.pop("hostPort", None)
            port.pop("hostIP", None)
        resources = container.get("resources") or {}
        for part in ("requests", "limits"):       # passthrough devices stay with the real app
            if part in resources:
                resources[part] = {k: v for k, v in resources[part].items() if k in ("cpu", "memory", "ephemeral-storage")}
    label = {names.key(LABEL): test}
    return {"apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": _copy_name(item), "namespace": dep["metadata"]["namespace"],
                         "labels": {**label, names.key("managed"): "true"},
                         "annotations": {names.key("restore-test-of"): dep["metadata"]["name"]}},
            "spec": {"replicas": 1, "strategy": {"type": "Recreate"}, "selector": {"matchLabels": label},
                     "template": {"metadata": {"labels": label}, "spec": spec}}}


def fence(item, ns):
    """In: only Homestead's check. Out: only DNS."""
    label = {names.key(LABEL): item["id"]}
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
            "metadata": {"name": _copy_name(item), "namespace": ns, "labels": {**label, names.key("managed"): "true"}},
            "spec": {"podSelector": {"matchLabels": label}, "policyTypes": ["Ingress", "Egress"],
                     "ingress": [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": self_namespace() if callable(self_namespace) else self_namespace}},
                                            "podSelector": {"matchLabels": {"app": "homestead"}}}]}],
                     "egress": [{"ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]}]}}


def _ports(dep):
    return sorted({int(p["containerPort"]) for c in dep["spec"]["template"]["spec"].get("containers") or []
                   for p in c.get("ports") or [] if p.get("containerPort") and (p.get("protocol") or "TCP") == "TCP"})


def privileged(dep):
    """Whether the app runs a privileged container - so its copy does too."""
    spec = dep["spec"]["template"]["spec"]
    return any((c.get("securityContext") or {}).get("privileged")
               for c in (spec.get("containers") or []) + (spec.get("initContainers") or []))


def _pod(ns, item):
    selector = f"{names.key(LABEL)}%3D{item['id']}"
    pods = (KUBE.get_optional(f"/api/v1/namespaces/{ns}/pods?labelSelector={selector}", read=kget) or {}).get("items") or []
    return pods[0] if pods else None


def _waiting(pod):
    for status in ((pod or {}).get("status") or {}).get("containerStatuses") or []:
        waiting = (status.get("state") or {}).get("waiting") or {}
        if waiting.get("reason") in ("CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "CreateContainerConfigError",
                                     "CreateContainerError"):
            return f"{status.get('name')}: {waiting['reason']}" + (f" - {LOG_VIEW.outside(waiting['message'], 140)}" if waiting.get("message") else "")
    for condition in ((pod or {}).get("status") or {}).get("conditions") or []:
        if condition.get("type") == "PodScheduled" and condition.get("status") == "False":
            return condition.get("message") or "it could not be scheduled"
    return ""


def resolve(item, checkpoint, now=None):
    """Move one restore test on a step: (status, progress, message)."""
    status, progress, message = _resolve(item, checkpoint, now)
    return status, progress, _shown(message)


def _shown(text):
    """A message as it is shown and kept. It quotes Kubernetes, Longhorn and
    the copy's own answers, so the passwords and tokens in it are hidden, for
    every role, as in other job messages. Hiding twice changes nothing."""
    return LOG_VIEW.outside(text)


def _resolve(item, checkpoint, now=None):
    now = now or time.time()
    ref = item["ref"]
    ns, name = ref["namespace"], ref["name"]
    phase = ref.get("phase", "plan")

    def to(next_phase, **changes):
        ref.update(changes, phase=next_phase, phase_at=now)
        checkpoint(item)

    if ref.get("cancelled"):
        left = _remove_made(item)
        forget_plans()
        if left:
            return "running", item.get("progress", 0), "Cancelling: could not remove " + ", ".join(left) + " yet; trying again"
        return "cancelled", 100, "Cancelled. The test's copy and its restored volumes were removed."

    if phase == "plan":
        dep = KUBE.get_optional(f"/apis/apps/v1/namespaces/{ns}/deployments/{name}", read=kget)
        if not dep:
            return "failed", 0, f"{name} no longer exists"
        approved = ref.get("approved_plan")
        if not _approved_deployment(ref, dep):
            return "failed", 0, f"{name} changed after its restore test was approved; nothing was restored"
        if approved:
            rows, without = copy.deepcopy(approved["rows"]), copy.deepcopy(approved["without"])
        else:
            rows, without = plan(ns, dep)
        if not rows:
            why = "; ".join(f"{w['claim']}: {w['why']}" for w in without) or "it has no volumes"
            return "succeeded", 100, f"Nothing to test on {name} ({why})"
        for i, row in enumerate(rows):
            row["restored"] = _restored_name(item, i)
        size = sum(r["size_gb"] for r in rows)
        to("restoring", rows=rows, without=without, deadline=now + 1800 + 120 * size, started=now)
        phase = "restoring"
    if phase == "restoring":
        for row in ref["rows"]:
            if row.get("requested"):
                continue
            row["requested"] = True
            checkpoint(item)
            try:
                made = restore({"backup": row["backup"], "namespace": ns, "name": row["restored"],
                                "storage_class": row["storage_class"] or None,
                                "annotations": {names.key(LABEL): item["id"]}}) or {}
                if made.get("created") is False:
                    return _finish(item, to, False, f"the backup of {row['claim']} could not be restored: {made.get('message') or 'restores are not supported here'}")
            except ValueError as error:
                if "already exists" not in str(error):
                    return _finish(item, to, False, f"the backup of {row['claim']} could not be restored: {LOG_VIEW.outside(error, 160)}")
        # The backup too: a restore Longhorn finished on fewer copies ends only for its own backup.
        states = [restore_status({"ref": {"namespace": ns, "name": r["restored"], "backup": r["backup"]}})
                  for r in ref["rows"]]
        failed = next(((r, s) for r, s in zip(ref["rows"], states) if s[0] == "failed"), None)
        if failed:
            return _finish(item, to, False, f"the backup of {failed[0]['claim']} did not restore: {failed[1][2]}")
        if all(s[0] == "succeeded" for s in states):
            try:
                csi_cleanup()
            except Exception:
                pass
            to("starting", restored_at=now)
            return "running", 60, "Backups restored. Starting a copy of the app on them."
        if now > ref["deadline"]:
            return _finish(item, to, False, "the backups did not finish restoring in time")
        progress = min(s[1] for s in states) if states else 0
        return "running", 5 + int(progress * 0.5), "Restoring " + "; ".join(f"{r['claim']}: {s[2]}" for r, s in zip(ref["rows"], states))
    if phase == "starting":
        dep = KUBE.get_optional(f"/apis/apps/v1/namespaces/{ns}/deployments/{name}", read=kget)
        if not dep:
            return _finish(item, to, False, f"{name} was removed during the test")
        if not _approved_deployment(ref, dep):
            return _approval_changed(item)
        to("checking", copy_at=now, ports=_ports(dep), privileged=privileged(dep))
        why, final = _make_copy(item, ns, dep)
        if why:
            return _not_made(item, to, why, final, now)
        return "running", 70, "Copy started without network access. Waiting for it to be ready."
    if phase == "checking":
        if not KUBE.get_optional(f"/apis/apps/v1/namespaces/{ns}/deployments/{_copy_name(item)}", read=kget):
            # Saved as checking, then stopped before the copy was made: make it now.
            dep = KUBE.get_optional(f"/apis/apps/v1/namespaces/{ns}/deployments/{name}", read=kget)
            if not dep:
                return _finish(item, to, False, f"{name} was removed during the test")
            if not _approved_deployment(ref, dep):
                return _approval_changed(item)
            why, final = _make_copy(item, ns, dep)
            if why:
                return _not_made(item, to, why, final, now)
        pod = _pod(ns, item)
        ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in ((pod or {}).get("status") or {}).get("conditions") or [])
        if not ready:
            why = _waiting(pod)
            if now - ref["copy_at"] > READY_WAIT or (why and "Back" in why and now - ref["copy_at"] > 180):
                return _finish(item, to, False, f"the copy on the restored data did not become ready{f' ({why})' if why else ''}")
            return "running", 80, "Waiting for the copy to be ready" + (f": {why}" if why else "")
        if not ref.get("ready_at"):
            to("checking", ready_at=now)
        ip = (pod.get("status") or {}).get("podIP", "")
        if not ref.get("ports"):
            return _finish(item, to, True, "the copy on the restored data became ready (it publishes no port to ask)")
        result = ask({"kind": "http", "host": ip, "port": ref["ports"][0], "scheme": "http", "path": "/", "strict": False,
                      "asks": [{"host": ip, "port": p, "scheme": "https" if p in (443, 8443, 9443) else "http"} for p in ref["ports"][:4]]})
        if result.get("ok"):
            return _finish(item, to, True, f"the copy on the restored data became ready and answered on port {result.get('port')}")
        if now - ref["ready_at"] > ANSWER_WAIT:
            return _finish(item, to, False, f"the copy became ready but did not answer on {', '.join(str(p) for p in ref['ports'][:4])}"
                                           f" ({result.get('error') or 'no answer'})")
        return "running", 90, "Ready. Waiting for it to answer."
    if phase == "cleanup":
        return _finish(item, to, ref.get("ok"), ref.get("why", ""))
    return "failed", item.get("progress", 0), f"Unknown step {phase}"


def _make_copy(item, ns, dep):
    """Put up the fence, then the copy: ("", False) once both are there, else
    why not and whether that is final. Kubernetes refusing one (an admission
    policy, a quota, a bad field: a 4xx other than a conflict or too many
    requests) will refuse it again; anything else may pass on a later round."""
    for what, path, body in (("network fence", f"/apis/networking.k8s.io/v1/namespaces/{ns}/networkpolicies", lambda: fence(item, ns)),
                             ("copy of the app", f"/apis/apps/v1/namespaces/{ns}/deployments",
                              lambda: copy_of(dep, item, item["ref"]["rows"]))):
        try:
            _send("POST", path, body())
        except urllib.error.HTTPError as error:
            # 401: Homestead's own token was refused, not the object - try again.
            if 400 <= error.code < 500 and error.code not in (401, 408, 429):
                return f"Kubernetes refused the test's {what}: {_said(error)}", True
            return f"the test's {what} could not be made yet: {_said(error)}", False
        except (KeyError, TypeError) as error:      # the app's spec is not what a copy can be built from
            return LOG_VIEW.outside(f"the test's {what} could not be built from the app ({type(error).__name__}: {error})", 200), True
        except (OSError, ValueError) as error:      # no answer, a timeout, a reply that was not JSON
            return f"the test's {what} could not be made yet: {LOG_VIEW.outside(error, 160) or type(error).__name__}", False
    return "", False


def _said(error):
    """Kubernetes' own reason for refusing a write, or the HTTP status. An
    admission policy's or webhook's message can quote the copy's fields, so
    the passwords and tokens in it are hidden before it is shown or kept."""
    try:
        said = json.loads(error.read() or b"{}").get("message") or str(error)
    except Exception:
        said = str(error)
    return LOG_VIEW.outside(said, 200)


def _not_made(item, to, why, final, now):
    """The copy could not be made: a refusal ends the test at once, freeing its
    restored volumes for the next one; anything else is tried again until the
    copy's READY_WAIT is up."""
    if final or now - item["ref"]["copy_at"] > READY_WAIT:
        return _finish(item, to, False, why)
    return "running", 70, f"{why[:1].upper()}{why[1:]}; trying again"


def _remove_made(item, saved=False):
    """Delete the copy, its fence and the restored claims; what could not be removed.
    saved: for a cancel, which may be run again: only the objects its first run saw."""
    ref = item["ref"]
    ns, left = ref["namespace"], []
    paths = (f"/apis/apps/v1/namespaces/{ns}/deployments/{_copy_name(item)}",
             f"/apis/networking.k8s.io/v1/namespaces/{ns}/networkpolicies/{_copy_name(item)}",
             *[f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{r['restored']}" for r in ref.get("rows") or []])
    for path in paths:
        try:
            if saved:   # all saved before any goes
                RERUN.remember(item, kget, *paths)
                RERUN.delete_saved(item, kget, ksend, path)
            else:
                _send("DELETE", path)
        except Exception as error:
            left.append(_shown(f"{path.rsplit('/', 1)[-1]} ({LOG_VIEW.outside(error, 60)})"))
    return left


def _approval_changed(item):
    """Reject an approved job without writing a result onto a changed app."""
    left = _remove_made(item)
    forget_plans()
    message = "The app changed after its restore test was approved, so its copy was not started"
    if left:
        message += ". Homestead could not remove " + ", ".join(left) + ". Remove them manually"
    return "failed", 100, message


def cancel_plan(item):
    return {"mode": "stop", "action": "Stop the restore test",
            "undo": ["The test's copy of the app, its network fence and its restored volumes are removed"],
            "keeps": ["The app itself is not touched, and no result is recorded on it"], "needs": "admin"}


def cancel_run(item, chosen):
    # Marked first: if something can't be removed the job store puts the job
    # back to running, and the next round only finishes removing - the test
    # is not carried on and records nothing on the app.
    item["ref"]["cancelled"] = True
    left = _remove_made(item, saved=True)
    forget_plans()
    if left:
        raise ValueError("Homestead could not remove " + ", ".join(left) + ". Try again, or remove them manually.")
    return "Cancelled. The test's copy and its restored volumes were removed."


def _finish(item, to, ok, why):
    """Remove everything the test made, then record the result on the app."""
    ref = item["ref"]
    ns, name, now = ref["namespace"], ref["name"], time.time()
    if ref.get("phase") != "cleanup":
        to("cleanup", ok=ok, why=why)
    left = _remove_made(item)
    forget_plans()
    took = int(now - ref.get("started", now))
    said = ", ".join(f"{r['claim']} from {r['backup']}" for r in ref.get("rows") or [])
    skipped = ref.get("without") or []
    message = _shown(("Restore test passed: " if ok else "Restore test failed: ") + why
                     + (f". Restored {said}." if said else ".")
                     + (" Not tested: " + "; ".join(f"{w['claim']} ({w['why']})" for w in skipped) + "." if skipped else "")
                     + (" The copy ran privileged, as the app does, so it could reach the host's devices. It had no network"
                        " and none of the app's shares or host folders." if ref.get("privileged") else "")
                     + (" Homestead could not remove " + ", ".join(left) + ". Remove them manually." if left else ""))
    try:
        ksend("PATCH", f"/apis/apps/v1/namespaces/{ns}/deployments/{name}",
              {"metadata": {"annotations": {names.key(RESULT): json.dumps(
                  {"at": round(now), "ok": bool(ok), "message": message[:400], "seconds": took}, separators=(",", ":"))}}},
              ctype="application/merge-patch+json")
    except Exception:
        pass                    # the job keeps the result even if the app is gone
    return ("succeeded" if ok and not left else "failed"), 100, message


def forget_plans():
    CACHE.forget_where(lambda key: key == PLANS)


def start_test(ns, name, why="Test now", unless=(), approved_plan=None):
    """Start one restore test as a job. unless: OPS.start's, checked under the job store's lock."""
    forget_plans()
    ref = {"namespace": ns, "name": name, "phase": "plan", "why": why}
    if approved_plan is not None:
        ref["approved_plan"] = copy.deepcopy(approved_plan)
    return OPS.start(KIND, f"Restore test of {name}",
                     {"kind": "Deployment", "name": name, "namespace": ns},
                     "/data-protection/restore-tests", ref,
                     "Finding each volume's newest backup", unless=unless)


def _listed(w):
    return w.get("claims") and not (w.get("platform") or w.get("self") or w.get("homestead") or w.get("managed_smb")
                                    or w.get("managed_nfs") or w.get("site"))


def _plans(apps):
    """{"ns/name": (rows, without)} for these apps, reading the backups list
    once for all their claims rather than once per claim."""
    by_volume = None

    def backups_of(volume):
        nonlocal by_volume
        if by_volume is None:
            by_volume = {}
            # strict: a failed read raises, so it is never kept as "no backups"; the
            # cache then serves the last good answer, or the route its error.
            for b in backups(None, strict=True):     # newest first, so each volume's stay so
                by_volume.setdefault(b.get("volume", ""), []).append(b)
        return by_volume.get(volume, [])
    out = {}
    for w in apps:
        dep = kget(f"/apis/apps/v1/namespaces/{w['ns']}/deployments/{w['name']}")
        out[f"{w['ns']}/{w['name']}"] = plan(w["ns"], dep, backups_of)
    return out


def view():
    """Every app with Longhorn volumes: what a test would restore, and its last result."""
    out = []
    running = {(o.get("resource") or {}).get("namespace", "") + "/" + (o.get("resource") or {}).get("name", "")
               for o in OPS.snapshot() if o.get("kind") == KIND and o.get("status") in ("queued", "running")}
    apps = [w for w in workloads() if _listed(w)]
    plans = CACHE.cached(PLANS, PLANS_SECONDS, lambda: _plans(apps))
    if any(f"{w['ns']}/{w['name']}" not in plans for w in apps):     # an app new since: read again
        forget_plans()
        plans = CACHE.cached(PLANS, PLANS_SECONDS, lambda: _plans(apps))
    for w in apps:
        rows, without = plans.get(f"{w['ns']}/{w['name']}", ([], []))
        if not rows and not without:
            continue
        out.append({"ns": w["ns"], "name": w["name"], "icon": w.get("icon", ""), "restores": rows, "without": without,
                    "last": w.get("restore_tested"), "running": f"{w['ns']}/{w['name']}" in running,
                    "due": due(w, time.time())})
    settings = app_settings()
    return {"enabled": settings.get("restore_tests", {}).get("enabled", False), "every_days": EVERY // 86400,
            "apps": sorted(out, key=lambda r: (not r["restores"], r["ns"], r["name"]))}


def switch(enabled):
    """Monthly tests on or off."""
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be true or false")
    settings = app_settings()
    settings["restore_tests"] = {"enabled": enabled}
    save_app_settings(settings)
    return {"ok": True, "enabled": enabled,
            "detail": "Apps with backups are restore-tested monthly" if enabled else "Monthly restore tests are off"}


def run_now(b):
    """Test one app now; one test runs at a time."""
    ns, name = dns_name(b.get("ns"), "namespace"), dns_name(b.get("name"), "workload name")
    if any(o.get("kind") == KIND and o.get("status") in ("queued", "running") for o in OPS.snapshot()):
        raise ValueError("A restore test is already running. Only one runs at a time.")
    approved = b.get("approved_plan")
    if approved is not None:
        dep = KUBE.get_optional(f"/apis/apps/v1/namespaces/{ns}/deployments/{name}", read=kget)
        if not dep or approval_plan(ns, name, dep) != approved:
            raise ValueError("The app or its restore plan changed after approval; nothing was started")
    # Again under the job store's lock as it starts: a test started since, or one still cancelling, refuses it.
    return {"ok": True, "operation": start_test(ns, name, unless=(KIND,), approved_plan=approved)}


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("GET", "/api/restore-tests"): ("viewer", lambda request: view()),
    ("POST", "/api/restore-tests/settings"): ("admin", lambda request: switch(request.body.get("enabled"))),
    ("POST", "/api/restore-tests/run"): ("admin", lambda request: run_now(request.body)),
}


def register(ops):
    """The job store's entry for a restore test (#622)."""
    ops.RESOLVERS[KIND] = lambda item: resolve(item, ops.checkpoint)
    ops.CANCELLERS[KIND] = (cancel_plan, cancel_run)
