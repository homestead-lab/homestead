"""Guarded in-place rename of a Longhorn-backed PVC. Workloads keep their PV."""

import copy
import json
import time

import homestead_app_hold as APP_HOLD

import homestead_capacity_review as REVIEW
import homestead_kube as KUBE
import homestead_names as NAMES
import homestead_reclass as RECLASS
import homestead_shares as SHARES
import homestead_storage_guard as GUARD
import homestead_storage_journal as JOURNAL
from homestead_rebuild_failures import safe_complete_replica

PHASE_TIMEOUT = 15 * 60
KIND = "volume-rename"
OWNER = NAMES.key("volume-rename")
LH = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system"


def check(ok, message):
    if not ok:
        raise ValueError(message)


def uid(obj):
    return JOURNAL.identity(obj)["uid"]


def name(obj):
    return obj["metadata"]["name"]


def mount_names(spec):
    return {v["persistentVolumeClaim"]["claimName"] for v in spec.get("volumes", []) if "persistentVolumeClaim" in v}


def owned(obj):
    meta = obj["metadata"]
    labels = meta.get("labels") or {}
    return (
        meta.get("ownerReferences")
        or meta.get("deletionTimestamp")
        or any(
            k.startswith(("meta.helm.sh/", "argocd.argoproj.io/", "kustomize.toolkit.fluxcd.io/"))
            for k in (*labels, *(meta.get("annotations") or {}))
        )
        or labels.get("app.kubernetes.io/managed-by") == "Helm"
    )


def claim_paths(ns):
    return f"/api/v1/namespaces/{ns}/persistentvolumeclaims"


def app_spec(app, old, new):
    # Keep the accepted workload private. Save only a digest, normalized for our two intended edits.
    spec = copy.deepcopy(app["spec"])
    spec.pop("replicas", None)
    for v in spec["template"]["spec"].get("volumes", []):
        ref = v.get("persistentVolumeClaim")
        if ref and ref["claimName"] == new:
            ref["claimName"] = old
    return JOURNAL.digest(spec)


def inventory(ns, old, new, read, is_self):
    """Pin every supported consumer; reject controllers that would recreate an old mount."""
    names = {old, new}
    apps = {}
    for claim in (old, new):
        for c in RECLASS.consumers(ns, claim):
            check(
                c["kind"] == "Deployment",
                f"{c['kind']}/{c['name']} uses this name. Update its owning controller first.",
            )
            n = c["name"]
            obj = read(f"/apis/apps/v1/namespaces/{ns}/deployments/{n}")
            check(
                not is_self(ns, n) and not owned(obj) and not obj["spec"].get("paused"),
                f"{n} is managed, paused, or runs Homestead. Its owner must change the claim.",
            )
            refs = mount_names(obj["spec"]["template"]["spec"])
            check(not names <= refs, f"{n} already mounts both names.")
            apps[n] = obj
    for h in KUBE.items(f"/apis/autoscaling/v2/namespaces/{ns}/horizontalpodautoscalers", read=read):
        target = h["spec"]["scaleTargetRef"]
        check(
            target["kind"] != "Deployment" or target["name"] not in apps,
            "An autoscaler could restart an affected app.",
        )
    selected_rs = set()
    for rs in KUBE.items(f"/apis/apps/v1/namespaces/{ns}/replicasets", read=read):
        if not mount_names(rs["spec"]["template"]["spec"]) & names:
            continue
        owners = rs["metadata"].get("ownerReferences") or []
        if not rs["spec"].get("replicas") and owners and owners[0]["kind"] == "Deployment":
            continue
        check(
            any(o["kind"] == "Deployment" and o["name"] in apps and uid(apps[o["name"]]) == o["uid"] for o in owners),
            "A ReplicaSet outside the reviewed apps uses this claim.",
        )
        selected_rs.add(uid(rs))
    for j in KUBE.items(f"/apis/batch/v1/namespaces/{ns}/jobs", read=read):
        if mount_names(j["spec"]["template"]["spec"]) & names:
            check(
                any(
                    c["type"] in ("Complete", "Failed") and c["status"] == "True"
                    for c in j.get("status", {}).get("conditions", [])
                ),
                f"Wait for Job/{name(j)} to finish.",
            )
    pods = []
    for p in KUBE.items(f"/api/v1/namespaces/{ns}/pods", read=read):
        if not mount_names(p["spec"]) & names:
            continue
        check(
            p["status"].get("phase") not in ("Succeeded", "Failed"),
            f"Remove the finished pod {name(p)} that still holds the claim before continuing.",
        )
        owners = p["metadata"].get("ownerReferences") or []
        # During scale-down a terminating pod may outlive its active ReplicaSet.
        if not p["metadata"].get("deletionTimestamp"):
            check(
                any(o["kind"] == "ReplicaSet" and o["uid"] in selected_rs for o in owners),
                f"Pod/{name(p)} has a separate owner. Stop it before continuing.",
            )
        pods.append(p)
    return apps, pods


def share_state(ns, old, new, read):
    if ns != SHARES.NAMESPACE:
        return None, [], []
    path = f"/api/v1/namespaces/{ns}/configmaps/{SHARES.CONFIGMAP()}"
    cm = KUBE.get_optional(path, read=read)
    rows = json.loads(cm["data"]["shares.json"]) if cm else []
    return cm, rows, sorted(r["name"] for r in rows if r.get("pvc") in (old, new))


def backing(ref, read):
    pv = read("/api/v1/persistentvolumes/" + ref["old_pv"])
    check(
        uid(pv) == ref["pv_uid"]
        and not pv["metadata"].get("deletionTimestamp")
        and pv["spec"]["csi"]["volumeHandle"] == ref["volume"]
        and pv["spec"]["csi"]["driver"] == "driver.longhorn.io",
        "The backing volume identity changed.",
    )
    return pv


def protection(volume, read):
    path = f"{LH}/volumes/{volume}"
    v = read(path)
    check(
        not v["metadata"].get("deletionTimestamp")
        and v["status"]["state"] in ("attached", "detached")
        and v["status"].get("robustness") != "faulted"
        and not v["status"].get("restoreRequired")
        and not v["spec"].get("migrationNodeID")
        and (v["status"]["state"] == "detached" or v["status"]["robustness"] == "healthy"),
        "Wait for a healthy, settled Longhorn volume.",
    )
    rs = KUBE.items(f"{LH}/replicas?labelSelector=longhornvolume%3D{volume}", read=read)
    check(
        len(rs) == v["spec"]["numberOfReplicas"] > 0
        and all(r["spec"]["volumeName"] == volume and safe_complete_replica(r["spec"]) for r in rs),
        "Wait for all requested replicas to be complete.",
    )
    return v


def claim_metadata(claim):
    meta = claim["metadata"]
    annotations = {
        k: v
        for k, v in (meta.get("annotations") or {}).items()
        if k != OWNER
        and not k.startswith(
            ("pv.kubernetes.io/", "volume.kubernetes.io/", "volume.beta.kubernetes.io/", "kubectl.kubernetes.io/")
        )
    }
    return meta.get("labels") or {}, annotations


def review(body, read, is_self):
    ns = KUBE.request_name(body.get("namespace"), "namespace", namespace=True)
    old = KUBE.request_name(body.get("claim"), "current claim")
    new = KUBE.request_name(body.get("new_name"), "new claim")
    check(old != new, "Enter a different claim name.")
    for label in new.split("."):
        KUBE.request_name(label, "new claim name component", namespace=True)
    base = claim_paths(ns)
    src = read(base + "/" + old)
    check(
        not owned(src)
        and src["status"]["phase"] == "Bound"
        and not set(src["metadata"].get("finalizers") or []) - {"kubernetes.io/pvc-protection"},
        "Choose a bound, independently managed claim.",
    )
    check(KUBE.get_optional(base + "/" + new, read=read) is None, "That claim name is already in use.")
    spec = src["spec"]
    check(
        set(spec) <= {"accessModes", "resources", "storageClassName", "volumeMode", "volumeName"}
        and spec.get("volumeName"),
        "This claim has provisioning or controller fields that need a separate handover.",
    )
    pv = read("/api/v1/persistentvolumes/" + spec["volumeName"])
    owner, csi = pv["spec"]["claimRef"], pv["spec"].get("csi") or {}
    check(
        csi.get("driver") == "driver.longhorn.io"
        and not pv["metadata"].get("deletionTimestamp")
        and (owner["namespace"], owner["name"], owner["uid"]) == (ns, old, uid(src))
        and pv["status"]["phase"] == "Bound",
        "The claim and its Longhorn volume must have a verified binding.",
    )
    volume = KUBE.request_name(csi["volumeHandle"], "Longhorn volume")
    v = protection(volume, read)
    aliases = [
        p
        for p in KUBE.items("/api/v1/persistentvolumes", read=read)
        if p["spec"].get("csi", {}).get("driver") == "driver.longhorn.io"
        and p["spec"]["csi"]["volumeHandle"] == volume
    ]
    check(len(aliases) == 1 and uid(aliases[0]) == uid(pv), "Another PV references this backing volume.")
    apps, pods = inventory(ns, old, new, read, is_self)
    check(
        all(new not in mount_names(o["spec"]["template"]["spec"]) for o in apps.values())
        and all(new not in mount_names(p["spec"]) for p in pods),
        "A workload already refers to the proposed name.",
    )
    cm, rows, shares = share_state(ns, old, new, read)
    check(not any(r.get("pvc") == new for r in rows), "A share already refers to the proposed name.")
    file_server_running = ns == SHARES.NAMESPACE and any(
        app_name in (SHARES.SAMBA_NAME, SHARES.LEGACY_NAME) and app["spec"].get("replicas", 1)
        for app_name, app in apps.items()
    )
    check(not file_server_running or (cm and rows), "Save the file share settings before renaming this volume so Homestead can list every share that will go offline.")
    interrupted_shares = sorted(row["name"] for row in rows) if file_server_running else []
    tickets = read(f"{LH}/volumeattachments/{volume}")["spec"]["attachmentTickets"]
    check(
        not tickets
        or (
            bool(pods) and all(t.get("type") in ("csi-attacher", "share-manager-controller") for t in tickets.values())
        ),
        "Wait for external attachments or storage maintenance to release this disk.",
    )
    policy = pv["spec"]["persistentVolumeReclaimPolicy"]
    check(policy in ("Delete", "Retain"), "Unsupported reclaim policy.")
    # Binding annotations belong to the old claim. Preserve user labels and ordinary annotations.
    labels, annotations = claim_metadata(src)
    ref = {
        "namespace": ns,
        "claim": old,
        "temp": new,
        "old_pv": name(pv),
        "pv_uid": uid(pv),
        "volume": volume,
        "lh_uid": uid(v),
        "src_uid": uid(src),
        "policy": policy,
        "src_shape": JOURNAL.settled(src),
        "shares": shares,
        "interrupted_shares": interrupted_shares,
        "share_uid": uid(cm) if shares else None,
        "new_shape": JOURNAL.digest([spec, labels, annotations]),
        "apps": {
            n: {"uid": uid(o), "replicas": o["spec"].get("replicas", 1), "shape": app_spec(o, old, new)}
            for n, o in apps.items()
        },
    }
    return ref


def start(body, actor, read, ops, is_self, apply=False):
    with ops.transaction():
        ref = review(body, read, is_self)
        config = {"operation": KIND, "namespace": ref["namespace"], "from": ref["claim"], "to": ref["temp"]}
        context = {"actor": actor, "review": ref}
        with GUARD.volume(ops, read, ref["volume"]):
            if not apply:
                return {
                    "namespace": ref["namespace"],
                    "claim": ref["claim"],
                    "new_name": ref["temp"],
                    "pv": ref["old_pv"],
                    "apps": [{"name": n, "replicas": r["replicas"]} for n, r in sorted(ref["apps"].items())],
                    "shares": ref["shares"],
                    "interrupted_shares": ref["interrupted_shares"],
                    "token": REVIEW.issue(config, context),
                }
            check(
                body.get("confirm") == f"{ref['namespace']}/{ref['temp']}"
                and body.get("acknowledge") is True
                and REVIEW.valid({**config, "capacity_token": body.get("token")}, context),
                "Review the current volume and type the full destination claim name.",
            )
            ref.update(phase="reserve", phase_started=time.time(), retain_resources=True)
            return ops.start(
                KIND,
                f"Rename {ref['claim']} to {ref['temp']}",
                {"kind": "volume", "namespace": ref["namespace"], "name": ref["claim"]},
                "/volumes",
                ref,
                message="Preparing the new volume name",
            )


def progress(item, read, send, checkpoint, is_self):
    """Resume using observed ownership and pinned identities. The PV never becomes Available."""
    ref = item["ref"]
    ns, old, new = ref["namespace"], ref["claim"], ref["temp"]
    base = claim_paths(ns)
    old_path, new_path = base + "/" + old, base + "/" + new
    pv = backing(ref, read)
    pv_path = "/api/v1/persistentvolumes/" + name(pv)
    claimref = pv["spec"]["claimRef"]
    src = KUBE.get_optional(old_path, read=read)
    dst = KUBE.get_optional(new_path, read=read)
    phase = ref["phase"]
    check(not src or uid(src) == ref["src_uid"], "The source name now belongs to a different claim.")
    if src and not src["metadata"].get("deletionTimestamp"):
        check(JOURNAL.settled(src) == ref["src_shape"], "The source claim changed after review.")
    if dst:
        check(
            not owned(dst)
            and JOURNAL.digest([dst["spec"], *claim_metadata(dst)]) == ref["new_shape"]
            and dst["metadata"].get("annotations", {}).get(OWNER) == item["id"]
            and not dst["metadata"].get("deletionTimestamp")
            and dst["spec"]["volumeName"] == name(pv)
            and (not ref.get("dst_uid") or uid(dst) == ref["dst_uid"]),
            "Another claim owns the destination name.",
        )
    else:
        check(phase == "reserve" and not ref.get("dst_uid"), "The reserved destination claim disappeared.")
    if phase not in ("release", "bind", "mount", "restart", "finish"):
        check(src and not src["metadata"].get("deletionTimestamp"), "The source claim disappeared before release.")
    if phase not in ("reserve", "finish"):
        check(pv["spec"]["persistentVolumeReclaimPolicy"] == "Retain", "Restore Retain protection before continuing.")
    expected_owners = {(old, ref["src_uid"])}
    if phase in ("bind", "mount", "restart", "finish") and dst:
        expected_owners = {(new, uid(dst))} if phase != "bind" else expected_owners | {(new, uid(dst))}
    check(
        claimref["namespace"] == ns and (claimref["name"], claimref["uid"]) in expected_owners,
        "The reviewed backing volume acquired another owner.",
    )

    def patch(path, obj, body):
        payload = {
            **body,
            "metadata": {
                **body.get("metadata", {}),
                "uid": uid(obj),
                "resourceVersion": obj["metadata"]["resourceVersion"],
            },
        }
        send("PATCH", path, payload, ctype="application/merge-patch+json")

    def advance(new_phase, percent, message):
        ref["phase"] = new_phase
        ref["phase_started"] = time.time()
        checkpoint(item)
        return "running", percent, message

    if phase == "reserve":
        if pv["spec"]["persistentVolumeReclaimPolicy"] != "Retain":
            check(pv["spec"]["persistentVolumeReclaimPolicy"] == ref["policy"], "The reclaim policy changed.")
            patch(pv_path, pv, {"spec": {"persistentVolumeReclaimPolicy": "Retain"}})
            return "running", 5, "Protecting the disk so your files stay in place during the rename"
        if not dst:
            labels, annotations = claim_metadata(src)
            check(
                JOURNAL.digest([src["spec"], labels, annotations]) == ref["new_shape"],
                "The reviewed claim settings changed.",
            )
            send(
                "POST",
                base,
                {
                    "apiVersion": "v1",
                    "kind": "PersistentVolumeClaim",
                    "metadata": {
                        "namespace": ns,
                        "name": new,
                        "labels": labels,
                        "annotations": {**annotations, OWNER: item["id"]},
                    },
                    "spec": src["spec"],
                },
            )
            return "running", 10, "Reserving the new volume name"
        ref["dst_uid"] = uid(dst)
        return advance("stop", 15, "Destination name reserved")
    apps, pods = inventory(ns, old, new, read, is_self)
    check(set(apps) == set(ref["apps"]), "The list of apps using these claim names changed.")
    for n, o in apps.items():
        before = ref["apps"][n]
        check(
            uid(o) == before["uid"] and app_spec(o, old, new) == before["shape"], f"{n} changed outside this rename."
        )
    cm, rows, shares = share_state(ns, old, new, read)
    check(shares == ref["shares"] and (not shares or uid(cm) == ref["share_uid"]), "The reviewed shares changed.")
    if phase in ("stop", "release", "bind"):
        check(
            all(new not in mount_names(o["spec"]["template"]["spec"]) for o in apps.values())
            and all(new not in mount_names(p["spec"]) for p in pods),
            "A client requested the destination too early.",
        )
    if phase == "stop":
        if ref["interrupted_shares"]:
            check(sorted(row["name"] for row in rows) == ref["interrupted_shares"], "The list of file shares that would go offline changed.")
        check(uid(protection(ref["volume"], read)) == ref["lh_uid"], "The reviewed Longhorn volume changed.")
        for n, o in apps.items():
            pin = ref["apps"][n]
            record = APP_HOLD.hold({**o, "kind": "Deployment"}, KIND, item["id"])
            check(record.earlier["replicas"] == pin["replicas"], f"{n} changed its replica count outside this rename.")
            if pin.get("hold") != record._asdict():
                pin["hold"] = record._asdict()
                checkpoint(item)
            APP_HOLD.stop(record, KIND, item["id"])
        return advance("release", 30, "Waiting for apps to finish using the volume")
    if phase in ("release", "bind", "mount"):
        for n, obj in apps.items():
            if ref["apps"][n]["replicas"]:
                check(
                    obj["metadata"].get("annotations", {}).get(APP_HOLD.HELD_BY) == f"{KIND}:{item['id']}",
                    f"The rename no longer holds {n} stopped.",
                )
        check(
            all(o["spec"].get("replicas", 1) == 0 for o in apps.values()),
            "An app restarted before the binding was ready.",
        )
        if pods:
            return "running", 32, "Waiting for apps to release their files"
        v = read(f"{LH}/volumes/{ref['volume']}")
        check(uid(v) == ref["lh_uid"], "The Longhorn volume was replaced.")
        if v["status"]["state"] != "detached":
            return "running", 35, "Waiting for the storage system to release the volume"
        check(uid(protection(ref["volume"], read)) == ref["lh_uid"], "The backing storage changed.")
        va = read(f"{LH}/volumeattachments/{ref['volume']}")
        check(not va["spec"]["attachmentTickets"], "Another client requested the backing volume.")
    if phase == "release":
        aliases = [
            p
            for p in KUBE.items("/api/v1/persistentvolumes", read=read)
            if p["spec"].get("csi", {}).get("driver") == "driver.longhorn.io"
            and p["spec"]["csi"]["volumeHandle"] == ref["volume"]
        ]
        check(len(aliases) == 1 and uid(aliases[0]) == ref["pv_uid"], "Another PV now references this disk.")
        if src:
            if not src["metadata"].get("deletionTimestamp"):
                send(
                    "DELETE",
                    old_path,
                    {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": JOURNAL.identity(src)},
                )
            return "running", 45, "Removing the old volume name. Your files stay on the disk."
        return advance("bind", 52, "Old volume name removed")
    if phase == "bind":
        if claimref["uid"] == ref["src_uid"]:
            if pv["status"]["phase"] != "Released":
                return "running", 55, "Waiting for the old name to be released"
            patch(
                pv_path,
                pv,
                {
                    "spec": {
                        "claimRef": {
                            "namespace": ns,
                            "name": new,
                            "uid": uid(dst),
                            "apiVersion": "v1",
                            "kind": "PersistentVolumeClaim",
                            "resourceVersion": None,
                        }
                    }
                },
            )
            return "running", 60, "Making the existing files available under the new name"
        if dst["status"]["phase"] != "Bound" or pv["status"]["phase"] != "Bound":
            return "running", 61, "Checking that the new name opens the original volume"
        return advance("mount", 65, "The new name now points to your files")
    check(
        not src and dst["status"]["phase"] == pv["status"]["phase"] == "Bound",
        "The renamed claim is not securely bound.",
    )
    if phase == "mount":
        if any(r.get("pvc") == old for r in rows):
            for row in rows:
                if row.get("pvc") == old:
                    row["pvc"] = new
            patch(
                f"/api/v1/namespaces/{ns}/configmaps/{name(cm)}",
                cm,
                {"data": {"shares.json": json.dumps(rows, indent=2)}},
            )
        for n, o in apps.items():
            spec = copy.deepcopy(o["spec"]["template"]["spec"])
            if old in mount_names(spec):
                for v in spec["volumes"]:
                    if v.get("persistentVolumeClaim", {}).get("claimName") == old:
                        v["persistentVolumeClaim"]["claimName"] = new
                patch(
                    f"/apis/apps/v1/namespaces/{ns}/deployments/{n}",
                    o,
                    {"spec": {"template": {"spec": {"volumes": spec["volumes"]}}}},
                )
        return advance("restart", 78, "Apps and file shares now use the new volume name")
    check(
        all(old not in mount_names(o["spec"]["template"]["spec"]) for o in apps.values())
        and all(r.get("pvc") != old for r in rows),
        "An old claim reference has returned.",
    )
    if phase == "restart":
        for n, pin in ref["apps"].items():
            record = APP_HOLD.Record(**pin["hold"])
            result = APP_HOLD.restart(record, KIND, item["id"], wait_seconds=0)
            if not isinstance(result, APP_HOLD.Started):
                return "running", 80, result.reason
        return advance("finish", 90, "Waiting for the apps to come back online")
    check(phase == "finish", "Unknown rename phase.")
    for n, o in apps.items():
        wanted = ref["apps"][n]["replicas"]
        check(o["spec"].get("replicas", 1) == wanted, f"{n} was rescaled externally.")
        if wanted and (
            o["status"].get("readyReplicas", 0) != wanted
            or o["status"].get("updatedReplicas", 0) != wanted
            or o["status"].get("observedGeneration") != o["metadata"]["generation"]
        ):
            return "running", 90, "Waiting for " + n + " to become Ready"
    check(uid(protection(ref["volume"], read)) == ref["lh_uid"], "The reviewed Longhorn volume changed.")
    if pv["spec"]["persistentVolumeReclaimPolicy"] != ref["policy"]:
        check(
            pv["spec"]["persistentVolumeReclaimPolicy"] == "Retain", "The reclaim policy changed outside this rename."
        )
        patch(pv_path, pv, {"spec": {"persistentVolumeReclaimPolicy": ref["policy"]}})
    ref["phase"] = "done"
    ref["retain_resources"] = False
    return "succeeded", 100, f"{ns}/{new} uses the same disk. All apps that were running are ready."


def resolve(item, read, send, ops, is_self):
    ref = item["ref"]
    if time.time() - ref["phase_started"] >= PHASE_TIMEOUT:
        return (
            "failed",
            item.get("progress", 0),
            "Rename timed out during " + ref["phase"] + ". Check the last job message and resume after resolving it.",
        )
    try:
        with GUARD.dispatching(item):
            return progress(item, read, send, ops.checkpoint, is_self)
    except ValueError as error:
        return "running", item.get("progress", 0), "Rename paused. " + str(error)
