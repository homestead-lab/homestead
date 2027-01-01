"""Read-only drain inventory. Eviction API remains authoritative for PDBs."""
import hashlib
import ipaddress
import json
from homestead_topology import selected
import homestead_pullwatch as PULLWATCH
import homestead_runtime as RUNTIME
import homestead_kube as KUBE
import homestead_names as NAMES


def pod_snapshot(pods):
    return sorted((p.get("metadata", {}).get("namespace", ""), p.get("metadata", {}).get("name", ""),
                   p.get("metadata", {}).get("uid", ""),
                   hashlib.sha256(json.dumps({"spec": p.get("spec"),
                       "owners": p.get("metadata", {}).get("ownerReferences"),
                       "labels": p.get("metadata", {}).get("labels")}, sort_keys=True).encode()).hexdigest())
                  for p in pods if drainable(p))


def items(get, path):
    try:
        return KUBE.items(path, read=get)
    except KUBE.Incomplete as error:
        raise ValueError("incomplete inventory: " + path) from error


def drainable(pod):
    meta = pod.get("metadata") or {}
    return ((pod.get("status") or {}).get("phase") not in ("Succeeded", "Failed") and
            not (meta.get("annotations") or {}).get("kubernetes.io/config.mirror") and
            not any(o.get("controller") is True and o.get("kind") == "DaemonSet"
                    for o in meta.get("ownerReferences") or []))


def own_host_command(pod):
    """Homestead's own one-script host helper (homestead_hostrun): pinned to
    its host past any cordon, gone as soon as its script ends. Something
    elsewhere in Homestead - reading a host's OS - can start one on a host
    being drained; it is waited out, not taken for a workload."""
    return NAMES.label_of(pod.get("metadata"), "task") == "host-run"


HOST_COMMAND_BLOCKER = "host command may still be changing this host"


def longhorn_instance_manager(pod):
    """Recognize Longhorn's per-node manager by ownership, not a name prefix."""
    meta, spec = pod.get("metadata") or {}, pod.get("spec") or {}
    labels = meta.get("labels") or {}
    return (meta.get("namespace") == "longhorn-system" and bool(meta.get("uid")) and
            labels.get("longhorn.io/component") == "instance-manager" and
            labels.get("longhorn.io/managed-by") == "longhorn-manager" and
            bool(spec.get("nodeName")) and labels.get("longhorn.io/node") == spec["nodeName"] and
            any(o.get("controller") is True and o.get("kind") == "InstanceManager" and
                o.get("apiVersion") in ("longhorn.io/v1beta1", "longhorn.io/v1beta2") and
                o.get("name") == meta.get("name") and bool(o.get("uid"))
                for o in meta.get("ownerReferences") or []))


CONTROLLER_CERTS = ("/etc/ssl", "/etc/pki", "/etc/ca-certificates")


def upgrade_certificates(pod, volume):
    """Only the upgrade controller's read-only system trust directories may stay behind."""
    path = (volume.get("hostPath") or {}).get("path")
    if path not in CONTROLLER_CERTS:
        return False
    meta, spec = pod.get("metadata") or {}, pod.get("spec") or {}
    app = "system-upgrade-controller"
    containers = spec.get("containers") or []
    if (meta.get("namespace") != "system-upgrade" or not meta.get("uid")
            or len(containers) != 1 or spec.get("initContainers") or spec.get("ephemeralContainers")
            or containers[0].get("name") != app or not volume.get("name")):
        return False
    image = containers[0].get("image", "").removeprefix("docker.io/")
    mounts = [m for m in containers[0].get("volumeMounts") or [] if m.get("name") == volume["name"]]
    return (image.startswith(("rancher/" + app + ":", "rancher/" + app + "@sha256:"))
            and len(mounts) == 1 and mounts[0].get("mountPath") == path and mounts[0].get("readOnly") is True
            and not mounts[0].get("subPath") and not mounts[0].get("subPathExpr")
            and any(o.get("controller") is True and o.get("kind") == "ReplicaSet" and o.get("uid")
                    and o.get("apiVersion") == "apps/v1" and o.get("name", "").startswith(app + "-")
                    and meta.get("name", "").startswith(o["name"] + "-") for o in meta.get("ownerReferences") or []))


def longhorn_csi_socket(pod, volume):
    """Only the Longhorn CSI controllers' socket directory, never a data path."""
    meta, spec = pod.get("metadata") or {}, pod.get("spec") or {}
    app = (meta.get("labels") or {}).get("app")
    if (meta.get("namespace") != "longhorn-system" or not meta.get("uid")
            or app not in ("csi-attacher", "csi-provisioner", "csi-resizer", "csi-snapshotter")
            or spec.get("serviceAccountName") != "longhorn-csi-service-account"
            or volume.get("name") != "socket-dir"
            or (volume.get("hostPath") or {}).get("path") != "/var/lib/kubelet/plugins/driver.longhorn.io"):
        return False
    containers = spec.get("containers") or []
    if len(containers) != 1 or spec.get("initContainers") or spec.get("ephemeralContainers"):
        return False
    image = containers[0].get("image", "").removeprefix("docker.io/")
    if not image.startswith(("longhornio/" + app + ":", "longhornio/" + app + "@sha256:")):
        return False
    mounts = [m for m in containers[0].get("volumeMounts") or [] if m.get("name") == "socket-dir"]
    return (len(mounts) == 1 and mounts[0].get("mountPath") in ("/csi", "/csi/")
            and not mounts[0].get("subPath") and not mounts[0].get("subPathExpr")
            and any(o.get("controller") is True and o.get("kind") == "ReplicaSet" and o.get("uid")
                    and o.get("apiVersion") == "apps/v1" and o.get("name", "").startswith(app + "-")
                    and meta.get("name", "").startswith(o["name"] + "-") for o in meta.get("ownerReferences") or []))


def observer(pod, namespace=None):
    namespace = namespace or PULLWATCH.NS
    if PULLWATCH.disposable(pod, namespace):
        return "image-pull progress watcher"
    if RUNTIME.readonly_observer(pod, namespace, "image-scan", r"homestead-image-scan-[0-9a-f]{10}-[0-9a-f]{1,6}",
                                 ["sh", "-c", f"{RUNTIME.CRICTL} images -o json"], 120):
        return "image-cache scan"
    return ""


def helper_blocker(pod):
    """Known mutating/session helpers need an explicit end before maintenance.

    Labels only add protection and guidance; they never authorize removal.
    This also protects controller-owned copy Jobs from an automatic restart.
    """
    labels = (pod.get("metadata") or {}).get("labels") or {}
    task = NAMES.label_of(pod.get("metadata"), "task")
    guidance = {
        "host-run": "a host command may still be changing this host. Wait for it to finish, or check its interrupted job.",
        "node-shell": "a host shell may still be running commands. Close its sessions and check the helper first.",
        "files": "a file browser session may be changing files. Close the volume browser first.",
        "probe": "a source check is running. Wait for it to finish.",
        "image-cleanup": "images are being removed. Wait for the cleanup to finish.",
        "import": "an import or copy is running. Finish or cancel its job before maintenance.",
        "chown": "volume owners are being changed. Wait for that to finish.",
        "reclass": "a volume is moving to another storage class. Finish or recover the move before maintenance.",
        "restructure": "an app's data is being reorganised. Finish or recover it before maintenance.",
        "iso-copy": "an ISO is being copied. Wait for it to finish before maintenance.",
        "vm-import": "a VM import is running. Finish or cancel its job before maintenance.",
        "node-power": "an earlier power helper is running. Check it before trying again.",
        "cluster-shutdown": "a cluster shutdown is running. Check its saved progress before another restart or shutdown.",
    }
    for key in ("self-data-copy", "data-preparation", "handoff-worker", "self-data-handoff"):
        if labels.get(NAMES.key(key)):
            return "Homestead's data handover is running. Finish or recover the data move before maintenance."
    if labels.get(NAMES.key("longhorn-v2-setup")):
        return "Longhorn host preparation is running. Wait for it to finish before maintenance."
    if labels.get(NAMES.key("snapshot-files")):
        return "a snapshot browser or clone is open. Close it and release its temporary volumes first."
    return guidance.get(task, "")


def on_host(row):
    """Whether a local_storage row is data kept on the host itself. An NFS or
    SMB share on another server keeps it there: listed, but no reason to hold
    the host. A share this host serves, a host path that is a share mounted on
    the host, and any other driver still count (#1545)."""
    return not row.get("network_share")


def _bare(name):
    """A server name as compared: lower case, no port, no IPv6 brackets, no
    trailing dot; an address in one form (::ffff:192.0.2.1 is 192.0.2.1)."""
    name = str(name or "").strip().lower()
    if name.startswith("[") and "]" in name:
        name = name[1:name.index("]")]
    elif name.count(":") == 1 and name.rsplit(":", 1)[1].isdigit():
        name = name.rsplit(":", 1)[0]
    name = name.rstrip(".")
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        return name
    return str(getattr(ip, "ipv4_mapped", None) or ip)


def _host_names(get, node):
    """The names and addresses the Node answers to, or None when it cannot be read."""
    try:
        obj = get(f"/api/v1/nodes/{node}") if node else None
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    addresses = ((obj.get("status") or {}).get("addresses")) or []
    names = {_bare(node)} | {_bare(a.get("address")) for a in addresses if isinstance(a, dict)}
    names.discard("")
    return names


def _elsewhere(server, names):
    """Whether a share's server is another machine than the host. One the Node
    reports as its own (an address, its name), a loopback or unspecified address,
    a missing server or a host that cannot be read counts as the host. Nothing is
    resolved: an alias or an address the Node does not report counts as another."""
    server = _bare(server)
    if not server or names is None or any(c.isspace() for c in server):
        return False
    if _is_ip(server):
        ip = ipaddress.ip_address(server)
        return not (ip.is_loopback or ip.is_unspecified) and server not in names
    # node-a and node-a.example.com are one host: compare the first label too.
    label = server.split(".")[0]
    return label != "localhost" and server not in names and label not in {n.split(".")[0] for n in names if not _is_ip(n)}


def _is_ip(name):
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def _smb_server(source):
    """The server of an SMB source, //server/share or \\\\server\\share."""
    return str(source or "").replace("\\", "/").lstrip("/").split("/")[0]


def inventory(get, pods, namespace=None, draining=True):
    budgets = items(get, "/apis/policy/v1/poddisruptionbudgets")
    rows, blockers, storage, waiting = [], [], [], []
    hosts = {}
    for pod in pods:
        meta, spec, status = pod.get("metadata") or {}, pod.get("spec") or {}, pod.get("status") or {}
        if not drainable(pod):
            continue
        ns, name = meta.get("namespace", "default"), meta.get("name", "?")
        identity = ns + "/" + name
        owner = next((o for o in meta.get("ownerReferences") or [] if o.get("controller") is True), {})
        temporary = observer(pod, namespace)
        busy = "" if temporary else helper_blocker(pod)
        if temporary and draining:
            waiting.append(identity + ": temporary " + temporary + " will be evicted, and only its report is lost")
        if busy:
            blockers.append(identity + ": " + busy)
        elif not owner and not temporary:
            blockers.append(identity + ": this pod has no controller to create it again. Deal with it manually first.")
        matching = [b for b in budgets if (b.get("metadata") or {}).get("namespace") == ns and
                    selected((b.get("spec") or {}).get("selector"), meta.get("labels") or {})]
        if draining and len(matching) > 1:
            blockers.append(identity + ": more than one disruption budget matches, so the eviction cannot be checked")
        for budget in matching:
            bm, bs, policy = budget.get("metadata") or {}, budget.get("status") or {}, budget.get("spec") or {}
            ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in status.get("conditions") or [])
            unhealthy_allowed = status.get("phase") == "Running" and not ready and policy.get("unhealthyPodEvictionPolicy") == "AlwaysAllow"
            fresh = bm.get("generation") is not None and bs.get("observedGeneration") == bm["generation"]
            allowed = bs.get("disruptionsAllowed")
            # Longhorn protects the manager until cordon and workload eviction
            # release its engines. Only its own fresh, single budget can wait;
            # the Eviction API still has to authorize removal during the drain.
            wait_for_drain = (draining and longhorn_instance_manager(pod) and len(matching) == 1 and
                              bm.get("name") == name and fresh and type(allowed) is int and allowed == 0)
            rows.append({"pod": identity, "budget": ns + "/" + bm.get("name", "?"),
                         "allowed": allowed if fresh else None, "unhealthy_allowed": unhealthy_allowed,
                         "wait_for_drain": wait_for_drain})
            if wait_for_drain:
                waiting.append(identity + ": Longhorn currently protects this storage pod. Homestead will cordon, "
                               "drain workloads and wait up to 5 minutes for eviction to be allowed. "
                               "If Longhorn keeps it protected, power will not be sent and the host stays cordoned")
            if draining and not unhealthy_allowed and (not fresh or not isinstance(allowed, int) or allowed < 1):
                if not wait_for_drain:
                    blockers.append(identity + ": disruption budget " + bm.get("name", "?") +
                                    (" status is stale/unknown" if not fresh else " permits no verified eviction"))
        # Only verified observers have read-only runtime-tool/socket mounts.
        # They remain in the reviewed snapshot, PDB checks and eviction targets.
        if temporary:
            continue

        def host_names(node=spec.get("nodeName")):
            # Read once per host, and only when a pod on it has a share.
            if node not in hosts:
                hosts[node] = _host_names(get, node)
            return hosts[node]

        for volume in spec.get("volumes") or []:
            kind, source, share = "", "", False
            if "emptyDir" in volume:
                kind, source = ("emptyDir (deleted by drain)" if draining else "emptyDir (temporary pod storage)"), volume.get("name", "?")
            elif "hostPath" in volume:
                kind, source = "host-local path (not moved)", (volume["hostPath"] or {}).get("path", "?")
            elif "persistentVolumeClaim" in volume:
                claim = (volume["persistentVolumeClaim"] or {}).get("claimName")
                pvc = get(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{claim}")
                pv_name = (pvc.get("spec") or {}).get("volumeName")
                if not pv_name:
                    blockers.append(identity + ": PVC " + str(claim) + " is not bound, so the effect on storage is unknown")
                    continue
                pv = get(f"/api/v1/persistentvolumes/{pv_name}")
                pv_spec = pv.get("spec") or {}
                if (pv_spec.get("csi") or {}).get("driver") == "driver.longhorn.io":
                    continue
                kind = "host-local PVC" if "local" in pv_spec or "hostPath" in pv_spec else "external PVC (availability unverified)"
                source = str(claim)
                csi = pv_spec.get("csi") or {}
                attributes = csi.get("volumeAttributes") or {}
                server = ((pv_spec["nfs"] or {}).get("server") if "nfs" in pv_spec else
                          attributes.get("server") if csi.get("driver") == "nfs.csi.k8s.io" else
                          _smb_server(attributes.get("source")) if csi.get("driver") == "smb.csi.k8s.io" else "")
                share = bool(server) and _elsewhere(server, host_names())
            elif "nfs" in volume:
                kind, source = "external NFS (availability unverified)", (volume["nfs"] or {}).get("server", "?")
                share = _elsewhere((volume["nfs"] or {}).get("server"), host_names())  # a missing server: on the host
            elif any(key not in ("name", "configMap", "secret", "projected", "downwardAPI") for key in volume):
                blockers.append(identity + ": unsupported storage source " + volume.get("name", "?"))
            if kind:
                storage.append({"pod": identity, "kind": kind, "source": source,
                                **({"network_share": True} if share else {}),
                                **({"csi_socket": True} if longhorn_csi_socket(pod, volume) else {}),
                                **({"controller_certs": True} if upgrade_certificates(pod, volume) else {}),
                                **({"instance_manager": True} if "hostPath" in volume and longhorn_instance_manager(pod) else {})})
    return {"budgets": rows, "local_storage": storage, "blockers": blockers, "waiting": waiting}
