"""One approved kernel restart. Never bypass drain or permit an attached last replica."""
import time

import homestead_objectstore as STORE
import homestead_power_hold as HOLD

LH = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system"
SETTING = LH + "/settings/node-drain-policy"
STRICT = "block-if-contains-last-replica"
STOPPED = "allow-if-replica-is-stopped"
OWNER = "homestead.io/stopped-replica-restart"


def require_permission(send):
    """Verify the single named permission before accepting an upgrade or stopping the store."""
    try:
        result = send("POST", "/apis/authorization.k8s.io/v1/selfsubjectaccessreviews", {
            "apiVersion": "authorization.k8s.io/v1", "kind": "SelfSubjectAccessReview",
            "spec": {"resourceAttributes": {"group": "longhorn.io", "version": "v1beta2",
                     "namespace": "longhorn-system", "resource": "settings",
                     "name": "node-drain-policy", "verb": "patch"}}})
        allowed = result["status"]["allowed"] is True
    except Exception:
        allowed = False
    if not allowed:
        raise ValueError("Homestead cannot verify permission to change Longhorn’s restart policy. "
                         "Check Permissions in Settings > Homestead, then review again.")


def _require(ok, why):
    if not ok:
        raise ValueError(why)


def _uid(obj):
    meta = obj["metadata"]
    _require(meta.get("uid") and not meta.get("deletionTimestamp"), "A reviewed object changed. Review again.")
    return meta["uid"]


def _owner(obj):
    return (obj["metadata"].get("annotations") or {}).get(OWNER)


def _store(read, ns, name):
    obj = read(f"/apis/apps/v1/namespaces/{ns}/deployments/{name}")
    mounts = obj["spec"]["template"]["spec"].get("volumes") or []
    _require(STORE.NAMES.label_of(obj["metadata"], "managed") == "true"
             and any((v.get("persistentVolumeClaim") or {}).get("claimName") == name for v in mounts),
             "Backup storage is not managed by Homestead.")
    return obj


def _items(read, path):
    data = read(path)
    _require(not (data.get("metadata") or {}).get("continue") and isinstance(data.get("items"), list),
             "The storage list is incomplete.")
    return data["items"]


def _unused(read, ns, claim):
    for pod in _items(read, f"/api/v1/namespaces/{ns}/pods"):
        if (pod.get("status") or {}).get("phase") in ("Succeeded", "Failed"):
            continue
        if any((v.get("persistentVolumeClaim") or {}).get("claimName") == claim
               for v in pod["spec"].get("volumes", [])):
            raise ValueError(f"{ns}/{claim} is in use. Review the restart again.")


def _identity(read, node, name, claim):
    ns, pvc = claim.split("/")
    bound = read(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{pvc}")
    disk = read(f"{LH}/volumes/{name}")
    _require(bound["spec"]["volumeName"] == name and bound["status"]["phase"] == "Bound"
             and disk["spec"]["numberOfReplicas"] == 1 and not disk["spec"].get("restoreRequired")
             and not disk["spec"].get("restoreInitiated"), "The disk or its recovery status changed.")
    copies = [r for r in _items(read, LH + "/replicas") if r["spec"].get("volumeName") == name]
    _require(len(copies) == 1, "The number of copies changed.")
    replica = copies[0]
    spec = replica["spec"]
    _require(spec["nodeID"] == node and spec.get("healthyAt") and not spec.get("failedAt")
             and spec.get("diskID"), f"{claim} needs a complete copy on {node}.")
    return ({"claim": claim, "claim_uid": _uid(bound), "volume_uid": _uid(disk), "replica_uid": _uid(replica),
             "disk": spec["diskID"]}, disk, replica)


def _detached(disk, replica):
    return (disk["status"].get("state") == "detached" and not disk["status"].get("currentNodeID")
            and not disk["spec"].get("nodeID") and disk["status"].get("robustness") in ("healthy", "unknown")
            and replica["status"].get("currentState") == "stopped")


def review(read, plan, volume):
    """Only an idle detached claim or the local managed store can wait for the host."""
    _require(volume["copies_wanted"] == 1 and volume["last_copy_here"] and volume["risk"] == "unavailable"
             and "rebuilding_pct" not in volume, "Only one complete, healthy copy can be reviewed.")
    setting = read(SETTING)
    _require(setting["value"] == STRICT and not _owner(setting), "Check Longhorn’s current restart policy.")
    claim = volume["claim"]
    ns, pvc = claim.split("/")
    identity, disk, replica = _identity(read, plan["node"], volume["name"], claim)
    if volume["detached"] and _detached(disk, replica):
        _unused(read, ns, pvc)
    else:
        key = f"Deployment/{ns}/{pvc}"
        _require((ns, pvc) == (STORE.NS, STORE.NAME) and disk["status"]["state"] == "attached"
                 and disk["status"]["robustness"] == "healthy" and disk["status"]["currentNodeID"] == plan["node"]
                 and replica["status"]["currentState"] == "running"
                 and any(h["id"] == key and "wait" in h["options"] and h["here"] == 1 for h in plan["hold"]),
                 "This app cannot be paused automatically.")
        store = _store(read, ns, pvc)
        _require(store["spec"].get("replicas") == 1 and store["status"].get("readyReplicas") == 1
                 and not STORE._store_busy(), "Wait for backups, restores and transfers to finish.")
        identity.update(workload=key, deployment_uid=_uid(store), generation=store["metadata"]["generation"])
    return dict(identity, policy_uid=_uid(setting), node_uid=plan["node_uid"])


def check_stopped(read, plan, job, *, wait=False):
    deadline = time.monotonic() + (180 if wait else 0)
    for name, accepted in plan["downtime"].items():
        claim = accepted["claim"]
        ns, pvc = claim.split("/")
        while True:
            facts, disk, replica = _identity(read, plan["node"], name, claim)
            _require(all(accepted[k] == v for k, v in facts.items()), f"{claim} changed since the review.")
            if _detached(disk, replica):
                break
            if not accepted.get("workload") or time.monotonic() >= deadline:
                raise ValueError(f"{claim} must be detached with its copy stopped. No restart was sent.")
            time.sleep(3)
        _unused(read, ns, pvc)
        if accepted.get("workload"):
            store = _store(read, ns, pvc)
            _require(_uid(store) == accepted["deployment_uid"] and store["spec"]["replicas"] == 0
                     and store["metadata"]["annotations"].get(HOLD.HELD_BY) == job, "The backup store hold changed.")


def _write(send, setting, value, owner):
    meta = setting["metadata"]
    _require(meta.get("resourceVersion") and _uid(setting), "Cannot verify the Longhorn policy.")
    send("PATCH", SETTING, {"metadata": {"resourceVersion": meta["resourceVersion"], "uid": meta["uid"],
         "annotations": {OWNER: owner}}, "value": value}, ctype="application/merge-patch+json")


def allow_stopped(read, send, plan, job):
    check_stopped(read, plan, job, wait=True)
    current = read(SETTING)
    _require(all(_uid(current) == d["policy_uid"] for d in plan["downtime"].values()),
             "Longhorn’s policy was replaced. Review again.")
    if _owner(current) == job and current["value"] == STOPPED:
        return  # Another Homestead copy is continuing this power job.
    _require(current["value"] == STRICT and not _owner(current), "Longhorn’s restart policy changed. Review again.")
    _write(send, current, STOPPED, job)
    now = read(SETTING)
    _require(_uid(now) == _uid(current) and _owner(now) == job and now["value"] == STOPPED,
             "Longhorn did not confirm the temporary restart policy.")


def restore(read, send, plan, job, *, before_send=False):
    current = read(SETTING)
    owned = _owner(current) == job
    if before_send:
        _require(owned and current["value"] == STOPPED, "Longhorn’s temporary rule changed. Check the host before retrying.")
    if owned:
        _require(all(_uid(current) == d["policy_uid"] for d in plan["downtime"].values())
                 and current["value"] in (STRICT, STOPPED), "Longhorn’s policy changed externally. Check it manually.")
        _write(send, current, STRICT, None)
        current = read(SETTING)
        _require(current["value"] == STRICT and not _owner(current), "Could not verify the original Longhorn restart policy.")
    if before_send:
        check_stopped(read, plan, job)
