"""Adding a Harvester host, and taking a dead one back out.

Adding one is Harvester's own installer, run from its ISO. An unattended
install would need the new machine's install disk and network card named in
advance - details nobody has until the machine is in front of them - so instead
of a config file Homestead gives a guide: the ISO for this cluster's version,
and each installer screen with the answer this cluster wants, read from the
cluster itself where it can be. Nothing is served to the new host, and the join
token never passes through Homestead: the guide says where to read it.

The second half removes a node that is gone - following Harvester's own order:
Longhorn stops scheduling to it, the Kubernetes node goes, then the leftover
Cluster API machine and Longhorn node - after checking it will not cost etcd
quorum or the last copy of a volume. The same works on k3s, RKE2 and plain
Kubernetes, each with what it leaves behind: k3s and RKE2 keep a node-password
Secret that stops a rebuilt host of the same name joining; volumes kept on the
host itself (k3s's local-path) die with it; apps pinned to it wait for it.
"""
import calendar
import contextlib
import json
import re
import time
import urllib.error

import homestead_api_errors as API_ERRORS
import homestead_disk_host_lock as HOST_LOCK
import homestead_kube as KUBE
import homestead_storage_conflicts as CONFLICTS
import homestead_whole_copy as WHOLE

kget = ksend = None
NS = "lab"
OPS = None

RELEASES = "https://releases.rancher.com/harvester"
TOKEN_FILE = "/etc/rancher/rancherd/config.yaml"
MANAGEMENT_ROLES = {"control-plane", "etcd", "master"}
# Saved disk jobs that pin a host's identity (its node and Longhorn uids, its
# disk, its boot): removing the host leaves them nothing to finish on, and most
# cannot be cancelled once started (a disk retire can be rolled back early), so
# they would block Longhorn upgrades, shutdowns and OS rollouts for good. The
# same set the disk guards refuse on.
BLOCKING = "Longhorn upgrades, shutdown and OS rollouts"
DISK_JOBS = {"disk-v2-convert": "V2 disk preparation", "disk-allocation": "storage allocation",
             "longhorn-runtime": "Longhorn runtime maintenance", "disk-retire": "disk retire",
             "longhorn-v2-cleanup": "V2 cleanup"}
# Until when a job left on a removed host keeps blocking, by how it can end:
# the three kinds that pin the host are ended from Jobs (homestead_host_gone);
# a disk retire fails by itself once Longhorn's record of the host is gone
# (retire_step reads it); a V2 cleanup's next round refuses on changed hosts and
# lets go of the hosts it cordoned, but a RAM release it staged on a host keeps it
# running until that host restarts, and only then does it fail. (singular, plural)
UNTIL = {"end": ("until it is ended from Jobs once the host is removed",
                 "until they are ended from Jobs once the host is removed"),
         "disk-retire": ("until it stops. It fails by itself once Longhorn's record of the host is deleted",
                         "until they stop. They fail by themselves once Longhorn's record of the host is deleted"),
         "longhorn-v2-cleanup": ("until it ends. Its next round refuses once the cluster's hosts change, and uncordons "
                                 "the hosts it cordoned. If it prepared a RAM release on another host, it waits for that "
                                 "host to restart before it fails",
                                 "until they end. Their next rounds refuse once the cluster's hosts change, and uncordon "
                                 "the hosts they cordoned. One that prepared a RAM release on another host waits for that "
                                 "host to restart before it fails")}


def _until(kind):
    return "end" if kind not in UNTIL else kind


def _listed(names):
    """'a', 'a and b', 'a, b and c'."""
    names = list(names)
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def stays(jobs):
    """What leaving these saved jobs means, naming each way they end when the kinds are mixed."""
    if not jobs:
        return ""
    groups = {}
    for job in jobs:
        groups.setdefault(_until(job["kind"]), []).append(job["kind"])
    many = len(jobs) > 1
    head = f"The saved job{'s stay' if many else ' stays'}, and keep{'' if many else 's'} blocking {BLOCKING}"
    if len(groups) == 1:
        return f"{head} {UNTIL[next(iter(groups))][many]}."
    return f"{head}. " + " ".join(
        f"The {_listed(dict.fromkeys(DISK_JOBS[kind] for kind in kinds))} job{'s do' if len(kinds) > 1 else ' does'} so "
        f"{UNTIL[group][len(kinds) > 1]}." for group, kinds in groups.items())


def bind(_kget, _ksend, namespace, operations=None):
    global kget, ksend, NS, OPS
    kget, ksend, NS, OPS = _kget, _ksend, namespace, operations


def _disk_jobs(name):
    """The saved disk jobs still going on host `name`, read strictly: a store
    that cannot be read refuses the removal rather than reading as empty."""
    if OPS is None:
        return []
    found = []
    for item in OPS.stored():
        kind, ref = item.get("kind"), item.get("ref") or {}
        if kind not in DISK_JOBS:
            continue
        here = (any(row.get("node") == name for row in ref.get("nodes") or []) if kind == "longhorn-v2-cleanup"
                else ref.get("node") == name)
        # A disk retire is done when its job is; the others by their saved phase.
        going = item.get("status") not in OPS.TERMINAL if kind == "disk-retire" else CONFLICTS.unresolved(item)
        if here and going:
            # Most cannot be cancelled once started; a disk retire can be rolled
            # back until it takes the disk out (homestead_cancel.disk_retire_plan).
            first = ("Open that job and roll it back, or let it finish, first"
                     if kind == "disk-retire" and ref.get("phase") not in ("remove", "cleanup") else "Open that job first")
            found.append({"id": item.get("id", ""), "kind": kind, "title": item.get("title", ""),
                          "text": f"{name} has a saved {DISK_JOBS[kind]} job ({item.get('title') or item.get('id')}). "
                                  f"{first}. Removing the host would leave it with nothing to finish on."})
    return found


def _require_no_disk_jobs(name, gone, accept_jobs):
    """Called under the job lock (remove_node), so a job started since the
    review still stops the removal. A host that might come back keeps its jobs'
    chance to resume; one gone for good may leave them, but only those the
    request names."""
    jobs = _disk_jobs(name)
    if not jobs:
        return []
    if not gone:
        raise ValueError(" ".join(job["text"] for job in jobs))
    unnamed = [job for job in jobs if job["id"] not in set(accept_jobs or ())]
    if unnamed:
        stay = stays(unnamed)
        raise ValueError(" ".join(job["text"] for job in unnamed) + " To remove it anyway, confirm that t" + stay[1:])
    return jobs


# ------------------------------------------------------------ the guide
def _setting(name):
    """A Harvester setting's value, which is often JSON inside a string."""
    try:
        setting = KUBE.get_optional(f"/apis/harvesterhci.io/v1beta1/settings/{name}", read=kget) or {}
    except Exception:
        return ""
    return setting.get("value") or setting.get("default") or ""


def _json(text):
    try:
        value = json.loads(text) if text else {}
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def next_hostname(names):
    """The name after the last numbered one: harvester-3 after harvester-1 and -2."""
    numbered = [re.fullmatch(r"(.*?)(\d+)", name) for name in names]
    numbered = [m for m in numbered if m]
    if not numbered:
        return ""
    prefix = max(numbered, key=lambda m: int(m.group(2))).group(1)
    width = len(numbered[0].group(2))
    taken = {int(m.group(2)) for m in numbered if m.group(1) == prefix}
    number = max(taken) + 1
    return f"{prefix}{number:0{width}d}"


def guide():
    """What the Harvester installer asks when joining this cluster, and this cluster's answers."""
    setting = KUBE.get_optional("/apis/harvesterhci.io/v1beta1/settings/server-version", read=kget) or {}
    version = str(setting.get("value") or (setting.get("status") or {}).get("value") or "").lstrip("v")
    vip = str(((KUBE.get_optional("/api/v1/namespaces/harvester-system/configmaps/vip", read=kget) or {}).get("data") or {}).get("ip") or "")
    nodes, arches = [], set()
    for node in (KUBE.get_optional("/api/v1/nodes", read=kget) or {}).get("items", []):
        info = (node.get("status") or {}).get("nodeInfo") or {}
        arches.add(info.get("architecture") or "amd64")
        if not version:
            match = re.search(r"Harvester\s+v?([0-9][^\s]*)", info.get("osImage", ""))
            version = match.group(1) if match else ""
        address = next((a["address"] for a in (node.get("status") or {}).get("addresses") or []
                        if a.get("type") == "InternalIP"), "")
        roles = _roles(node)
        nodes.append({"name": node["metadata"]["name"], "ip": address, "ready": _ready(node),
                      "management": bool(MANAGEMENT_ROLES & set(roles))})
    arch = "arm64" if arches == {"arm64"} else "amd64"
    base = f"{RELEASES}/v{version}" if version else ""
    ntp = _json(_setting("ntp-servers")).get("ntpServers") or []
    proxy = _json(_setting("http-proxy"))
    management = [n for n in nodes if n["management"]]
    return {
        "version": version, "arch": arch,
        "iso": f"{base}/harvester-v{version}-{arch}.iso" if base else "",
        "checksums": f"{base}/harvester-v{version}-{arch}.sha512" if base else "",
        "vip": vip, "ntp": [str(x) for x in ntp],
        "proxy": str(proxy.get("httpProxy") or proxy.get("httpsProxy") or ""),
        "hostname": next_hostname([n["name"] for n in nodes]),
        "nodes": sorted(nodes, key=lambda n: n["name"]),
        "management_count": len(management),
        "token_file": TOKEN_FILE,
        "token_command": f"sudo grep '^token:' {TOKEN_FILE}",
        "token_host": next((n["ip"] for n in management if n["ready"] and n["ip"]), ""),
    }


def tidy_old_plans():
    """Join plans from 2.8.68-2.8.71 kept a join token in a Secret each; they are gone now."""
    removed = 0
    try:
        secrets = kget(f"/api/v1/namespaces/{NS}/secrets").get("items", [])
        pods = kget(f"/api/v1/namespaces/{NS}/pods?labelSelector=app%3Dhomestead-pxe").get("items", [])
    except Exception:
        return 0
    for item in secrets:
        name = item["metadata"]["name"]
        if name.startswith("homestead-onboard-"):
            try:
                ksend("DELETE", f"/api/v1/namespaces/{NS}/secrets/{name}")
                removed += 1
            except Exception:
                pass
    for pod in pods:
        try:
            ksend("DELETE", f"/api/v1/namespaces/{NS}/pods/{pod['metadata']['name']}")
            removed += 1
        except Exception:
            pass
    return removed


# ============================================================ cleanup
def _ready(node):
    return any(c.get("type") == "Ready" and c.get("status") == "True"
               for c in (node.get("status") or {}).get("conditions", []))


def _not_ready_since(node):
    for c in (node.get("status") or {}).get("conditions", []):
        if c.get("type") == "Ready" and c.get("status") != "True":
            return c.get("lastTransitionTime", "")
    return ""


def _roles(node):
    labels = node["metadata"].get("labels") or {}
    return sorted(k.split("/", 1)[1] for k in labels
                  if k.startswith("node-role.kubernetes.io/") and labels[k] in ("true", ""))


COPIES_UNREAD = "Longhorn's volume copies could not be read, so what the host holds is unknown. Try again."


class _Copies:
    """Every volume copy Longhorn records, and which volumes have a healthy one
    on another host (homestead_whole_copy.why_not_counted): the one answer the
    review, the removal and the leftovers card share (#1862)."""

    def __init__(self, replicas, volumes, nodes, lh_nodes):
        states = {(v.get("metadata") or {}).get("name"): (v.get("status") or {}).get("state") for v in volumes}
        self._claims = {(v.get("metadata") or {}).get("name"): (v.get("status") or {}).get("kubernetesStatus") or {} for v in volumes}
        ready = {n["metadata"]["name"]: WHOLE.ready(n) for n in nodes}
        longhorn = {n["metadata"]["name"]: n for n in lh_nodes}
        self._on, self._of = {}, {}
        for replica in replicas:
            spec = replica.get("spec") or {}
            host, volume = spec.get("nodeID") or "", spec.get("volumeName") or ""
            at = "gone" if host not in ready else "ready" if ready[host] else "down"
            why = WHOLE.why_not_counted(replica, volume_state=states.get(volume), host=at,
                                        longhorn=WHOLE.longhorn_holds(longhorn.get(host), spec.get("diskID")))
            self._on.setdefault(host, []).append(replica)
            self._of.setdefault(volume, []).append((host, at, why, bool(spec.get("healthyAt"))))

    def claim(self, volume):
        """(namespace, claim) a person knows the volume by, as Longhorn records it."""
        k8s = self._claims.get(volume) or {}
        return k8s.get("namespace", ""), k8s.get("pvcName", "")

    def records(self, host):
        return list(self._on.get(host, ()))

    def volumes(self, host):
        return sorted({(r.get("spec") or {}).get("volumeName") or "" for r in self._on.get(host, ())})

    def _others(self, volume, host):
        return [copy for copy in self._of.get(volume, ()) if copy[0] != host]

    def only_here(self, host):
        """The volumes on host with no healthy copy on another host. An error
        when that turns on a state Longhorn does not give: never a guess."""
        found = []
        for volume in self.volumes(host):
            others = self._others(volume, host)
            if any(not why for _, _, why, _ in others):
                continue
            unknown = sorted({other for other, _, why, _ in others if why == "unknown"})
            if unknown:
                raise ValueError(f"Longhorn does not say whether {unknown[0]} and its disks are Ready. "
                                 f"{unknown[0]} holds a copy of {volume}, so what {host} alone holds is unknown. Try again.")
            found.append(volume)
        return found

    def why(self, volume, host):
        """Why no copy on another host counts, a sentence for each."""
        said = []
        for other, at, why, _ in sorted(self._others(volume, host)):
            if not why or not other:     # a copy Longhorn has not given a host holds nothing
                continue
            away = {"down": ", and that host is also down", "gone": ", and that host is no longer in the cluster"}.get(at, "")
            said.append({"deleting": f"The copy on {other} is being deleted{away}.",
                         "failed": f"The copy on {other} has failed{away}.",
                         "stale": f"The copy on {other} has not been healthy since it last failed{away}.",
                         "unfinished": f"The copy on {other} is unfinished{away}." if away
                         else f"The copy on {other} is still being rebuilt.",
                         "down": f"The copy on {other} is on a host that is also down.",
                         "gone": f"The copy on {other} is on a host that is no longer in the cluster.",
                         "longhorn": f"The copy on {other} is on a host that Longhorn does not report as Ready.",
                         "disk": f"The copy on {other} is on a disk that Longhorn does not report as Ready.",
                         "unconfirmed": f"Longhorn does not report the copy on {other} as healthy."}[why])
        return " ".join(said) or "No other copy is recorded."

    def may_return(self, volume, host, longhorn=False):
        """The hosts that are down, not removed, and hold a copy that was whole;
        with longhorn, the hosts that are up but that Longhorn does not report
        as Ready (pressure on the host, its Longhorn manager restarting)."""
        return sorted({other for other, at, why, whole in self._others(volume, host)
                       if whole and why != "deleting" and (at == "ready" and why == "longhorn" if longhorn else at == "down")})

    def rebuilding(self, volume, host):
        return any(why == "unfinished" and at == "ready" for _, at, why, _ in self._others(volume, host))


def _read_copies(nodes=None):
    """The copies as they are now. What is lost is decided from this, so a read
    that failed is an error, never "no copies"; only a cluster whose API says
    Longhorn is not installed has none."""
    lh = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system/"
    try:
        replicas = KUBE.items(lh + "replicas", optional_group="longhorn.io", read=kget)
        volumes = KUBE.items(lh + "volumes", read=kget) if replicas else []
        lh_nodes = KUBE.items(lh + "nodes", read=kget) if replicas else []
        nodes = KUBE.items("/api/v1/nodes", read=kget) if nodes is None else nodes
    except Exception as error:
        raise ValueError(COPIES_UNREAD) from error
    return _Copies(replicas, volumes, nodes, lh_nodes)


def _age(stamp):
    """Seconds since a Kubernetes timestamp, or None when there is none."""
    try:
        return time.time() - calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return None


def _list(path):
    try:
        return kget(path).get("items", [])
    except Exception:
        return []


def _plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def _stuck_on(name):
    """What a dead host still holds beside its volume copies: pods, VMs and
    volume attachments. Unread is an error, never "it holds none"."""
    try:
        pods = KUBE.items(f"/api/v1/pods?fieldSelector=spec.nodeName%3D{name}", read=kget)
        vmis = KUBE.items("/apis/kubevirt.io/v1/virtualmachineinstances", optional_group="kubevirt.io", read=kget)
        attachments = KUBE.items("/apis/storage.k8s.io/v1/volumeattachments", read=kget)
    except Exception as error:
        raise ValueError(f"What {name} still holds could not be read. Try again.") from error
    return ([p for p in pods if (p.get("spec") or {}).get("nodeName") == name],
            [v for v in vmis if (v.get("status") or {}).get("nodeName") == name],
            [a for a in attachments if (a.get("spec") or {}).get("nodeName") == name])


PASSWORD_SECRET = re.compile(r"^(.+)\.node-password\.(k3s|rke2)$")
HOSTNAME = "kubernetes.io/hostname"


def _distribution(node):
    kubelet = ((node.get("status") or {}).get("nodeInfo") or {}).get("kubeletVersion", "")
    try:
        harvester = any(g.get("name") == "harvesterhci.io" for g in (KUBE.get_optional("/apis", read=kget) or {}).get("groups", []))
    except Exception:
        harvester = False
    return ("harvester" if harvester else "k3s" if "+k3s" in kubelet
            else "rke2" if "+rke2" in kubelet else "kubernetes")


def _workloads():
    """Deployments and StatefulSets everywhere, with their pod specs."""
    out = []
    for kind, path in (("Deployment", "/apis/apps/v1/deployments"), ("StatefulSet", "/apis/apps/v1/statefulsets")):
        for item in _list(path):
            out.append((kind, item))
    return out


def _claim_users(namespace, claim, workloads):
    users = []
    for kind, item in workloads:
        if item["metadata"].get("namespace") != namespace:
            continue
        volumes = ((((item.get("spec") or {}).get("template") or {}).get("spec") or {}).get("volumes") or [])
        if any((v.get("persistentVolumeClaim") or {}).get("claimName") == claim for v in volumes):
            users.append(item["metadata"]["name"])
    return users


def _lost_detail(volumes, workloads, copies, name):
    """Longhorn volumes by the claim and apps a person knows them by, and why
    no copy on another host counts."""
    rows = []
    for volume in volumes:
        ns, claim = copies.claim(volume)
        rows.append({"volume": volume, "namespace": ns, "claim": claim,
                     "users": _claim_users(ns, claim, workloads) if claim else [],
                     "why": copies.why(volume, name)})
    return rows


def _pins_to(affinity, name):
    """A required node affinity that allows only this host."""
    terms = ((((affinity or {}).get("nodeAffinity") or {}).get("requiredDuringSchedulingIgnoredDuringExecution") or {})
             .get("nodeSelectorTerms") or [])
    if not terms:
        return False
    for term in terms:
        hosts = [e for e in term.get("matchExpressions") or [] if e.get("key") == HOSTNAME and e.get("operator") == "In"]
        if not hosts or hosts[0].get("values") != [name]:
            return False
    return True


def _pinned_volumes(name, workloads):
    """Volumes kept on the host itself - k3s's local-path, local volumes -
    whose data went with it. Unread is an error, never "none were kept"."""
    rows = []
    try:
        found = KUBE.items("/api/v1/persistentvolumes", read=kget)
    except Exception as error:
        raise ValueError(f"The volumes kept on {name} could not be read, so what it holds is unknown. Try again.") from error
    for pv in found:
        spec = pv.get("spec") or {}
        claim = spec.get("claimRef") or {}
        # A volume's affinity is "required"; a pod's is the long name.
        required = (spec.get("nodeAffinity") or {}).get("required")
        if not claim or not _pins_to({"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": required}}, name):
            continue
        rows.append({"pv": pv["metadata"]["name"], "namespace": claim.get("namespace", ""), "claim": claim.get("name", ""),
                     "class": spec.get("storageClassName", ""), "size": (spec.get("capacity") or {}).get("storage", ""),
                     "users": _claim_users(claim.get("namespace", ""), claim.get("name", ""), workloads)})
    return rows


def _pinned_workloads(name, workloads):
    """Apps that may run only on this host, so wait for it."""
    rows = []
    for kind, item in workloads:
        pod = (((item.get("spec") or {}).get("template") or {}).get("spec") or {})
        if (pod.get("nodeSelector") or {}).get(HOSTNAME) == name or _pins_to(pod.get("affinity"), name):
            rows.append({"kind": kind, "namespace": item["metadata"]["namespace"], "name": item["metadata"]["name"]})
    return rows


def _unpin(row):
    plural = "deployments" if row["kind"] == "Deployment" else "statefulsets"
    path = f"/apis/apps/v1/namespaces/{row['namespace']}/{plural}/{row['name']}"
    item = KUBE.get_optional(path, read=kget)
    if not item:
        return False
    pod = item["spec"]["template"]["spec"]
    (pod.get("nodeSelector") or {}).pop(HOSTNAME, None)
    if not pod.get("nodeSelector"):
        pod.pop("nodeSelector", None)
    node_affinity = (pod.get("affinity") or {}).get("nodeAffinity") or {}
    required = node_affinity.get("requiredDuringSchedulingIgnoredDuringExecution") or {}
    for term in required.get("nodeSelectorTerms") or []:
        term["matchExpressions"] = [e for e in term.get("matchExpressions") or [] if e.get("key") != HOSTNAME]
    if required:
        required["nodeSelectorTerms"] = [t for t in required.get("nodeSelectorTerms") or []
                                         if t.get("matchExpressions") or t.get("matchFields")]
        if not required["nodeSelectorTerms"]:
            node_affinity.pop("requiredDuringSchedulingIgnoredDuringExecution", None)
    item["metadata"].pop("managedFields", None)
    ksend("PUT", path, item)
    return True


def _recreate_empty(row):
    """A claim whose data was on a dead host, made again empty under its own
    name, so its app starts somewhere else - with no data, which was lost."""
    ns, claim = row["namespace"], row["claim"]
    path = f"/api/v1/namespaces/{ns}/persistentvolumeclaims"
    old = KUBE.get_optional(f"{path}/{claim}", read=kget)
    if old:
        _force_delete(f"{path}/{claim}")
        ksend("PATCH", f"{path}/{claim}", {"metadata": {"finalizers": None}}, "application/merge-patch+json") \
            if KUBE.get_optional(f"{path}/{claim}", read=kget) else None
    if KUBE.get_optional(f"/api/v1/persistentvolumes/{row['pv']}", read=kget):
        _force_delete(f"/api/v1/persistentvolumes/{row['pv']}")
        if KUBE.get_optional(f"/api/v1/persistentvolumes/{row['pv']}", read=kget):
            ksend("PATCH", f"/api/v1/persistentvolumes/{row['pv']}", {"metadata": {"finalizers": None}},
                  "application/merge-patch+json")
    if not old:
        return False
    for _ in range(15):
        if not KUBE.get_optional(f"{path}/{claim}", read=kget):
            break
        time.sleep(1)
    spec = {key: value for key, value in (old.get("spec") or {}).items()
            if key in ("accessModes", "resources", "storageClassName", "volumeMode")}
    annotations = {k: v for k, v in (old["metadata"].get("annotations") or {}).items()
                   if not k.startswith(("pv.kubernetes.io/", "volume.kubernetes.io/", "volume.beta.kubernetes.io/"))}
    ksend("POST", path, {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
                         "metadata": {"name": claim, "namespace": ns, "labels": old["metadata"].get("labels") or {},
                                      "annotations": annotations}, "spec": spec})
    return True


def _password_secret(name):
    for suffix in ("k3s", "rke2"):
        path = f"/api/v1/namespaces/kube-system/secrets/{name}.node-password.{suffix}"
        if KUBE.get_optional(path, read=kget):
            return path
    return ""


def _stop_steps(node):
    """How to take a node out of service on the host, for what runs it."""
    kubelet = ((node.get("status") or {}).get("nodeInfo") or {}).get("kubeletVersion", "")
    if "+k3s" in kubelet:
        return ("drain it (kubectl drain --ignore-daemonsets --delete-emptydir-data), run "
                "k3s-agent-uninstall.sh on it (k3s-uninstall.sh on a server)")
    try:
        harvester = any(g.get("name") == "harvesterhci.io" for g in (KUBE.get_optional("/apis", read=kget) or {}).get("groups", []))
    except Exception:
        harvester = True
    if "+rke2" in kubelet and not harvester:
        return "drain it (kubectl drain --ignore-daemonsets --delete-emptydir-data), run /usr/local/bin/rke2-uninstall.sh on it"
    return "put it in maintenance mode in Harvester, run /opt/rke2/bin/rke2-uninstall.sh on it"


def _of_volumes(replicas, volumes):
    """The copy records that belong to these volumes."""
    volumes = set(volumes)
    return [r for r in replicas if (r.get("spec") or {}).get("volumeName") in volumes]


def _volume_names(replicas):
    return sorted({(r.get("spec") or {}).get("volumeName", "") for r in replicas})


def _until_safe(volumes):
    """Until when Longhorn's record of a host stays for these volumes."""
    one = len(volumes) == 1
    return (f"{'that volume has' if one else 'those volumes have'} a healthy copy on another host, "
            f"or {'is' if one else 'are'} restored from a backup or deleted")


def _replica_step(replicas, lost):
    # Deep sweep 09-8: a volume with no healthy copy on another host is not rebuilt from
    # anything, and its record is what says where its data was, so it is kept.
    kept = _of_volumes(replicas, lost)
    step = (f"Delete the {_plural(len(replicas) - len(kept), 'replica record')} Longhorn keeps for it, "
            f"so it rebuilds those volumes from their remaining copies")
    if kept:
        step += (f"; keep the records of {_plural(len(_volume_names(kept)), 'volume')} with no healthy copy on another host, "
                 f"so Longhorn still knows where that data is")
    return step


def _loss_warnings(copies, name, lost):
    """What is given up, and whether waiting may bring a copy back."""
    if not lost:
        return []
    warnings = [f"{_plural(len(lost), 'volume')} with no healthy copy on another host: "
                f"{', '.join(lost[:6])}{' …' if len(lost) > 6 else ''}. "
                f"Removing the node gives up on that data."]
    for longhorn in (False, True):
        away = {v: copies.may_return(v, name, longhorn) for v in lost}
        hosts = sorted({host for found in away.values() for host in found})
        if not hosts:
            continue
        one, held = len(hosts) == 1, _plural(sum(1 for found in away.values() if found), "volume")
        rest = (f"{'It holds' if one else 'They hold'} a copy of {held} listed here and may come back. "
                f"Waiting is safer than accepting the loss.")
        if longhorn:
            warnings.append(f"Longhorn does not report {', '.join(hosts)} as Ready. {rest}")
        else:
            warnings.append(f"{', '.join(hosts)} {'is' if one else 'are'} also down. {rest}")
    unfinished = [v for v in lost if copies.rebuilding(v, name)]
    if unfinished:
        warnings.append(f"{_plural(len(unfinished), 'volume')} {'has' if len(unfinished) == 1 else 'have'} a copy that is still "
                        f"being rebuilt. It does not hold all the data, and can finish only from a host with a healthy copy.")
    return warnings


def removal_plan(name):
    """What removing a node would do, and whether it is safe - before anything changes."""
    node = KUBE.get_optional(f"/api/v1/nodes/{name}", read=kget)
    if not node:
        raise ValueError(f"there is no node called {name}")
    nodes = KUBE.items("/api/v1/nodes", read=kget)
    ready = _ready(node)
    roles = _roles(node)
    since = _not_ready_since(node)
    blockers, warnings, steps = [], [], []
    etcd = [n for n in nodes if "etcd" in _roles(n)]
    control = [n for n in nodes if {"control-plane", "master"} & set(_roles(n))]
    if ready:
        blockers.append(f"{name} is Ready. A running node re-registers itself, so it is not removed from here: "
                        f"{_stop_steps(node)}, power it off, and come back when it shows Not ready.")
    else:
        down = _age(since)
        if down is not None and down < 600:
            warnings.append(f"{name} stopped reporting {_plural(max(1, int(down // 60)), 'minute')} ago. "
                            f"It may only be restarting, so give it a few minutes.")
    distribution = _distribution(node)
    workloads = _workloads()
    if "etcd" in roles or {"control-plane", "master"} & set(roles):
        others_ready = sum(1 for n in etcd if n["metadata"]["name"] != name and _ready(n))
        remaining = len(etcd) - 1
        if len([n for n in control if n["metadata"]["name"] != name]) == 0:
            blockers.append(f"{name} is the only control-plane host, so removing it ends the cluster.")
        elif remaining and others_ready < remaining // 2 + 1:
            blockers.append(f"Only {others_ready} of the other {remaining} etcd members are ready. "
                            f"The cluster would not have quorum without {name}: bring them back first.")
        elif remaining < 3:
            warnings.append(f"The cluster keeps {_plural(remaining, 'etcd member')}, and "
                            f"one more failure would stop it. Add a host soon.")
        elif distribution == "harvester":
            warnings.append("Harvester promotes a worker to take its control-plane place, when one is available.")
        if distribution == "kubernetes" and "etcd" in roles:
            warnings.append(f"Remove {name}'s etcd member by hand afterwards. Plain Kubernetes keeps it after the node goes, "
                            f"and still counts it toward quorum: on another control-plane host, "
                            f"etcdctl member list, then etcdctl member remove <its id>.")
    copies = _read_copies(nodes)
    lost = copies.only_here(name)
    degraded = [v for v in copies.volumes(name) if v not in lost]
    warnings.extend(_loss_warnings(copies, name, lost))
    if degraded:
        warnings.append(f"{_plural(len(degraded), 'volume')} will rebuild the copy {name} held, "
                        f"on the remaining nodes.")
    pinned_volumes = _pinned_volumes(name, workloads)
    if pinned_volumes:
        warnings.append(f"{_plural(len(pinned_volumes), 'volume')} kept on {name} itself "
                        f"({', '.join(v['namespace'] + '/' + v['claim'] for v in pinned_volumes[:4])}"
                        f"{' …' if len(pinned_volumes) > 4 else ''}): their data went with the host. Gone for good makes "
                        f"each again, empty, so its app can start elsewhere.")
    pinned_workloads = _pinned_workloads(name, workloads)
    if pinned_workloads:
        warnings.append(f"{_plural(len(pinned_workloads), 'app')} may run only on {name} "
                        f"({', '.join(w['name'] for w in pinned_workloads[:4])}{' …' if len(pinned_workloads) > 4 else ''}) "
                        f"and wait for it. Gone for good lets them run anywhere.")
    pods, vmis, attachments = _stuck_on(name) if not ready else ([], [], [])
    replicas = copies.records(name) if not ready else []
    annotations = node["metadata"].get("annotations") or {}
    machine = annotations.get("cluster.x-k8s.io/machine", "")
    machine_ns = annotations.get("cluster.x-k8s.io/cluster-namespace", "fleet-local")
    steps.append(f"Stop Longhorn scheduling new replicas to {name}")
    server = "etcd" in roles or bool({"control-plane", "master"} & set(roles))
    steps.append(f"Delete the Kubernetes node {name}" + (
        " (RKE2 removes its etcd membership)" if server and distribution in ("harvester", "rke2")
        else " (k3s removes its etcd membership)" if server and distribution == "k3s" else ""))
    if distribution == "harvester":
        steps.append(f"Delete its Cluster API machine {machine}" if machine
                     else "Delete any Cluster API machine left pointing at it")
    else:
        steps.append(f"Delete its node-password Secret, so a rebuilt host called {name} can join again"
                     if distribution in ("k3s", "rke2") else f"Nothing else of {name}'s is kept outside the node")
    steps.append(f"Delete Longhorn's record of {name} once it holds no replicas")
    vm_names = sorted({(v.get("metadata") or {}).get("name", "") for v in vmis})
    gone_steps = [
        f"Force-delete the {_plural(len(pods), 'pod')} still bound to it, so their workloads start elsewhere",
        (f"Force-stop the {_plural(len(vmis), 'VM')} it was running ({', '.join(vm_names[:5])}), "
         f"so each restarts on another host" if vmis else "No VMs are recorded as running there"),
        f"Release {_plural(len(attachments), 'volume attachment')}, so those volumes can attach on another node",
        _replica_step(replicas, lost),
        "Finish its Cluster API machine's deletion if finalizers hold it" if distribution == "harvester"
        else f"Delete its node-password Secret" if distribution in ("k3s", "rke2") else "Nothing more to let go of",
        f"Let {_plural(len(pinned_workloads), 'app')} pinned to it run on any host" if pinned_workloads
        else "No apps are pinned to it",
        f"Make {_plural(len(pinned_volumes), 'volume')} kept on it again, empty, so their apps can start elsewhere"
        if pinned_volumes else "No volumes were kept on the host itself",
    ]
    jobs = _disk_jobs(name)
    return {"node": name, "ready": ready, "roles": roles, "since": since,
            "blockers": blockers, "warnings": warnings, "steps": steps, "gone_steps": gone_steps,
            "stuck": {"pods": len(pods), "vms": vm_names, "attachments": len(attachments),
                      "replicas": len(replicas)},
            "lost_volumes": lost, "rebuilt_volumes": degraded,
            "lost_detail": _lost_detail(lost, workloads, copies, name) if lost else [],
            "pinned_volumes": pinned_volumes, "pinned_workloads": pinned_workloads, "distribution": distribution,
            "machine": {"name": machine, "namespace": machine_ns}, "disk_jobs": jobs, "disk_jobs_stay": stays(jobs), "ok": not blockers}


def _force_delete(path):
    try:
        ksend("DELETE", path, {"apiVersion": "v1", "kind": "DeleteOptions", "gracePeriodSeconds": 0})
        return True
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise


def remove_node(name, accept_loss=False, gone=False, accept_jobs=(), reviewed_lost=()):
    """Removes a dead node in Harvester's documented order, reporting each step.

    `gone` is for a host that will never come back: what it still holds - pods,
    VMs, volume attachments, replica records, a machine held by finalizers - is
    let go of too, rather than left for controllers that wait on the host.
    A saved disk job on the host refuses the standard removal; gone for good
    needs each such job's id in `accept_jobs`, and leaves the jobs as they are.
    `accept_loss` covers the volumes in `reviewed_lost`, the only copies the
    person was shown: one that has lost its other copies since is refused.
    """
    plan = removal_plan(name)
    if plan["blockers"]:
        raise ValueError(plan["blockers"][0])
    if plan["lost_volumes"] and not accept_loss:
        lost = plan["lost_volumes"]
        raise ValueError(f"{_plural(len(lost), 'volume')} {'has' if len(lost) == 1 else 'have'} no healthy copy on another host. "
                         f"Accept the loss first.")
    unreviewed = sorted(set(plan["lost_volumes"]) - set(reviewed_lost or ()))
    if plan["lost_volumes"] and unreviewed:
        raise ValueError(f"{', '.join(unreviewed)} now {'has' if len(unreviewed) == 1 else 'have'} no healthy copy on another "
                         f"host, which the review did not show. Review the removal again.")
    if gone and plan["pinned_volumes"] and not accept_loss:
        raise ValueError(f"{_plural(len(plan['pinned_volumes']), 'volume')} kept on {name} would be created again empty. "
                         f"Confirm that first.")
    # The job lock is held from the recheck until the node DELETE is sent. Disk
    # jobs that check the host when they start (allocation, V2 cleanup) do so
    # under this lock, so none can be saved in between; afterwards the host is
    # gone. If Longhorn's record is deleted below, a disk retire saved later
    # fails on its first step; if the record is kept (replicas still listed), a
    # later retire can still run, which is harmless. A disk change is no saved job:
    # it holds the host's disk lock, taken first, so none runs there meanwhile.
    with HOST_LOCK.held(name, "The removal of this host") if OPS is not None else contextlib.nullcontext(), \
            OPS.transaction() if OPS is not None else contextlib.nullcontext():
        left = _require_no_disk_jobs(name, gone, accept_jobs)
        pods, vmis, attachments = _stuck_on(name) if gone else ([], [], [])     # read before anything changes
        log = []
        lh = f"/apis/longhorn.io/v1beta2/namespaces/longhorn-system/nodes/{name}"
        if KUBE.get_optional(lh, read=kget):
            ksend("PATCH", lh, {"spec": {"allowScheduling": False}}, "application/merge-patch+json")
            log.append(f"Longhorn stopped scheduling to {name}")
        if gone:
            stopped = sum(_force_delete(f"/apis/kubevirt.io/v1/namespaces/{v['metadata']['namespace']}/"
                                        f"virtualmachineinstances/{v['metadata']['name']}") for v in vmis)
            if stopped:
                log.append(f"Force-stopped the {_plural(stopped, 'VM')} it was running")
            deleted = sum(_force_delete(f"/api/v1/namespaces/{p['metadata']['namespace']}/pods/{p['metadata']['name']}")
                          for p in pods)
            if deleted:
                log.append(f"Force-deleted {_plural(deleted, 'pod')} bound to {name}")
            released = sum(_force_delete(f"/apis/storage.k8s.io/v1/volumeattachments/{a['metadata']['name']}")
                           for a in attachments)
            if released:
                log.append(f"Released {_plural(released, 'volume attachment')}")
        ksend("DELETE", f"/api/v1/nodes/{name}")
        log.append(f"Deleted node {name}")
    # The node is gone, so the host cannot be reviewed again: a step that fails
    # from here on is logged, and the rest still runs and is recorded.
    def forget_password():
        secret = _password_secret(name)
        if secret:
            _force_delete(secret)
            log.append(f"Deleted {name}'s node-password Secret, so a rebuilt {name} can join")
    _or_say(log, f"{name}'s node-password Secret could not be deleted", forget_password)
    if gone:
        unpinned = [row["name"] for row in plan["pinned_workloads"]
                    if _or_say(log, f"{row['namespace']}/{row['name']} is still tied to {name}", lambda row=row: _unpin(row))]
        if unpinned:
            log.append(f"{', '.join(unpinned)} may run on any host now")
        remade = [f"{row['namespace']}/{row['claim']}" for row in plan["pinned_volumes"]
                  if _or_say(log, f"{row['namespace']}/{row['claim']} could not be created again empty. "
                                  f"Create it by hand if it is no longer there", lambda row=row: _recreate_empty(row))]
        if remade:
            log.append(f"Made {', '.join(remade)} again, empty: {'its' if len(remade) == 1 else 'their'} data was on {name}")
    removed = _or_say(log, f"The Cluster API machine of {name} could not be deleted",
                      lambda: _delete_machines_for(name, plan["machine"])) or []
    log.extend(f"Deleted Cluster API machine {m}" for m in removed)
    if gone:
        for machine_name in removed:
            if _or_say(log, f"Machine {machine_name} is still held by its finalizers", lambda m=machine_name: _unstick_machine(m)):
                log.append(f"Cleared the finalizers holding machine {machine_name}")
        said, holds = _drop_records(name, plan["lost_volumes"])
        log.extend(said)
    else:
        holds = False
    if not holds:
        try:
            ksend("DELETE", lh)
            log.append(f"Deleted Longhorn's record of {name}")
        except Exception as error:      # the host is gone already: say what is left, never stop here
            if getattr(error, "code", None) == 404:
                pass
            elif plan["lost_volumes"]:
                # Nothing rebuilds these elsewhere, and the leftovers card has no Force for them.
                log.append(f"Longhorn kept its record of {name}. No other host has a healthy copy of "
                           f"{', '.join(plan['lost_volumes'])}. The record stays until {_until_safe(plan['lost_volumes'])}.")
            else:
                log.append(f"Longhorn kept its record of {name} for now: it still lists replicas there. "
                           f"Clean up again once they have rebuilt elsewhere, or force it if the host is gone for good.")
    log.extend(f"The saved {DISK_JOBS[job['kind']]} job {job['id']} ({job['title']}) stays, and keeps blocking "
               f"{BLOCKING} {UNTIL[_until(job['kind'])][0]}" for job in left)
    if OPS:
        OPS.start("cluster-cleanup", f"Removed {name}", {"kind": "Node", "name": name},
                  "/system/cluster", {"log": log}, "; ".join(log))
    return {"ok": True, "node": name, "log": log}


def _error_text(error):
    return API_ERRORS.message(error) if isinstance(error, urllib.error.HTTPError) else str(error) or type(error).__name__


def _or_say(log, problem, step):
    """The step's answer, or None with the problem logged when it failed."""
    try:
        return step()
    except Exception as error:
        log.append(f"{problem}. Open Host cleanup on the Cluster page to check what is left. The error was: {_error_text(error)}")
        return None


def _delete_records(replicas):
    """Delete these copy records. The ones Longhorn did not delete are returned
    with why, not raised: it refuses the last whole copy's record."""
    dropped, refused = 0, []
    for replica in replicas:
        try:
            dropped += _force_delete(f"/apis/longhorn.io/v1beta2/namespaces/longhorn-system/replicas/{replica['metadata']['name']}")
        except Exception as error:
            refused.append((replica, _error_text(error)))
    return dropped, refused


def _drop_records(name, lost):
    """Gone for good: delete the host's copy records, but for the volumes in
    lost and any that has lost its healthy copy elsewhere since the review.
    The host is already out of the cluster, so nothing here stops the removal.
    Returns what to log, and whether Longhorn still holds records of it."""
    try:
        copies = _read_copies()
        only = copies.only_here(name)
    except ValueError:
        return [f"The volume copies could not be read again, so Longhorn's copy records of {name} were kept. "
                f"Open Host cleanup on the Cluster page to finish."], True
    records, log = copies.records(name), []
    kept = _of_volumes(records, {*lost, *only})
    dropped, refused = _delete_records([r for r in records if r not in kept])
    if dropped:
        log.append(f"Deleted {_plural(dropped, 'volume copy record')}. "
                   f"Longhorn rebuilds those volumes from their remaining copies.")
    if kept:
        volumes = _volume_names(kept)
        log.append(f"Kept the copy records of {_plural(len(volumes), 'volume')} with no healthy copy on another host "
                   f"({', '.join(volumes)}), so Longhorn still knows where that data is. Longhorn keeps its record "
                   f"of {name} until {_until_safe(volumes)}.")
    if refused:
        log.append(f"Longhorn did not delete the copy records of {', '.join(_volume_names(r for r, _ in refused))}, "
                   f"so they were kept. Open Host cleanup on the Cluster page to check them. "
                   f"Longhorn said: {refused[0][1]}")
    return log, bool(kept or refused)


def _machines():
    return _list("/apis/cluster.x-k8s.io/v1beta1/namespaces/fleet-local/machines")


def _unstick_machine(machine_name):
    """A machine whose deletion waits on a host that will never answer: let it go."""
    path = f"/apis/cluster.x-k8s.io/v1beta1/namespaces/fleet-local/machines/{machine_name}"
    machine = KUBE.get_optional(path, read=kget)
    if not machine or not machine["metadata"].get("deletionTimestamp"):
        return False
    ksend("PATCH", path, {"metadata": {"finalizers": None}}, "application/merge-patch+json")
    return True


def _delete_machines_for(name, known):
    removed = []
    for machine in _machines():
        meta = machine["metadata"]
        node_ref = ((machine.get("status") or {}).get("nodeRef") or {}).get("name", "")
        if node_ref == name or meta["name"] == known.get("name"):
            try:
                ksend("DELETE", f"/apis/cluster.x-k8s.io/v1beta1/namespaces/{meta['namespace']}/machines/{meta['name']}")
                removed.append(meta["name"])
            except urllib.error.HTTPError as error:
                if error.code != 404:
                    raise
    return removed


def cleanup_report():
    """What is left over: dead nodes, machines with no node, Longhorn nodes with no node."""
    nodes = (KUBE.get_optional("/api/v1/nodes", read=kget) or {}).get("items", [])
    names = {n["metadata"]["name"] for n in nodes}
    dead = [{"name": n["metadata"]["name"], "roles": _roles(n), "since": _not_ready_since(n)}
            for n in nodes if not _ready(n)]
    stale_machines = []
    for machine in _machines():
        node_ref = ((machine.get("status") or {}).get("nodeRef") or {}).get("name", "")
        phase = (machine.get("status") or {}).get("phase", "")
        deleting = bool(machine["metadata"].get("deletionTimestamp"))
        orphaned = (node_ref and node_ref not in names) or (not node_ref and phase in ("Failed", "Deleting"))
        if orphaned or (deleting and node_ref not in names):
            stale_machines.append({"name": machine["metadata"]["name"], "node": node_ref, "phase": phase,
                                   "stuck": deleting, "created": machine["metadata"].get("creationTimestamp", "")})
    # Unread is said: it is neither "nothing is left" nor "safe to delete" (#1862).
    stale_longhorn, longhorn_unread = [], ""
    try:
        gone = [n["metadata"]["name"] for n in KUBE.items("/apis/longhorn.io/v1beta2/namespaces/longhorn-system/nodes",
                                                          optional_group="longhorn.io", read=kget)
                if n["metadata"]["name"] not in names]
        copies = _read_copies(nodes) if gone else None
        for name in gone:
            try:
                only = copies.only_here(name)
            except ValueError as error:     # this host only: the others keep their rows
                longhorn_unread = longhorn_unread or str(error)
                continue
            stale_longhorn.append({"name": name, "replicas": len(copies.volumes(name)), "only_copies": only,
                                   "why": " ".join(f"{v}: {copies.why(v, name)}" for v in only)})
    except Exception as error:
        stale_longhorn = []
        longhorn_unread = str(error) if isinstance(error, ValueError) else "Longhorn's records of removed hosts could not be read. Try again."
    passwords = []
    for secret in _list("/api/v1/namespaces/kube-system/secrets"):
        match = PASSWORD_SECRET.match(secret["metadata"]["name"])
        if match and match.group(1) not in names:
            passwords.append({"name": secret["metadata"]["name"], "node": match.group(1)})
    workloads = _workloads()
    gone_nodes = set()
    pinned_volumes, pinned_workloads = [], []
    for pv in _list("/api/v1/persistentvolumes"):
        terms = ((((pv.get("spec") or {}).get("nodeAffinity") or {}).get("required") or {}).get("nodeSelectorTerms") or [])
        for term in terms:
            for expression in term.get("matchExpressions") or []:
                if expression.get("key") == HOSTNAME and len(expression.get("values") or []) == 1 \
                        and expression["values"][0] not in names:
                    gone_nodes.add(expression["values"][0])
    for gone_node in sorted(gone_nodes):
        pinned_volumes += [dict(row, node=gone_node) for row in _pinned_volumes(gone_node, workloads)]
    for kind, item in workloads:
        pod = (((item.get("spec") or {}).get("template") or {}).get("spec") or {})
        host = (pod.get("nodeSelector") or {}).get(HOSTNAME)
        if host and host not in names:
            pinned_workloads.append({"kind": kind, "namespace": item["metadata"]["namespace"],
                                     "name": item["metadata"]["name"], "node": host})
    attachments = [{"name": a["metadata"]["name"], "node": (a.get("spec") or {}).get("nodeName", "")}
                   for a in _list("/apis/storage.k8s.io/v1/volumeattachments")
                   if (a.get("spec") or {}).get("nodeName") and a["spec"]["nodeName"] not in names]
    return {"dead_nodes": dead, "stale_machines": stale_machines, "stale_longhorn": stale_longhorn,
            "longhorn_unread": longhorn_unread,
            "passwords": passwords, "pinned_volumes": pinned_volumes, "pinned_workloads": pinned_workloads,
            "attachments": attachments}


def cleanup(kind, name, force=False):
    """Removes one leftover record the report found. `force` is for a host that is gone for good."""
    if kind in ("password", "pinned-volume", "pin", "attachment"):
        report = cleanup_report()
        if kind == "password":
            if name not in {row["name"] for row in report["passwords"]}:
                raise ValueError("that Secret belongs to a node that is still here")
            _force_delete(f"/api/v1/namespaces/kube-system/secrets/{name}")
            return {"ok": True, "message": f"Deleted {name}"}
        if kind == "attachment":
            if name not in {row["name"] for row in report["attachments"]}:
                raise ValueError("that attachment is on a node that is still here")
            _force_delete(f"/apis/storage.k8s.io/v1/volumeattachments/{name}")
            ksend("PATCH", f"/apis/storage.k8s.io/v1/volumeattachments/{name}", {"metadata": {"finalizers": None}},
                  "application/merge-patch+json") if KUBE.get_optional(f"/apis/storage.k8s.io/v1/volumeattachments/{name}", read=kget) else None
            return {"ok": True, "message": f"Released attachment {name}"}
        if kind == "pin":
            row = next((r for r in report["pinned_workloads"] if f"{r['namespace']}/{r['name']}" == name), None)
            if not row:
                raise ValueError("that app is not pinned to a host that is gone")
            _unpin(row)
            return {"ok": True, "message": f"{row['name']} may run on any host now"}
        row = next((r for r in report["pinned_volumes"] if f"{r['namespace']}/{r['claim']}" == name), None)
        if not row:
            raise ValueError("that volume is not kept on a host that is gone")
        if not force:
            raise ValueError(f"{name}'s data was on {row['node']}. Confirm creating it again empty.")
        for pod in _list(f"/api/v1/namespaces/{row['namespace']}/pods"):
            volumes = (pod.get("spec") or {}).get("volumes") or []
            if any((v.get("persistentVolumeClaim") or {}).get("claimName") == row["claim"] for v in volumes):
                _force_delete(f"/api/v1/namespaces/{row['namespace']}/pods/{pod['metadata']['name']}")
        _recreate_empty(row)
        return {"ok": True, "message": f"Created {name} again, empty. Its app can start on another host."}
    if kind == "machine":
        stale = {m["name"]: m for m in cleanup_report()["stale_machines"]}
        if name not in stale:
            raise ValueError("That machine is not left over. It is still a host in the cluster.")
        if stale[name]["stuck"]:
            if not force:
                raise ValueError(f"{name} is already being deleted and is waiting for its host. "
                                 f"If that host is gone for good, force it.")
            _unstick_machine(name)
            return {"ok": True, "message": f"Cleared the finalizers holding machine {name}"}
        ksend("DELETE", f"/apis/cluster.x-k8s.io/v1beta1/namespaces/fleet-local/machines/{name}")
        if force:
            _unstick_machine(name)
        return {"ok": True, "message": f"Deleted leftover machine {name}"}
    if kind == "longhorn":
        report = cleanup_report()
        if name not in {n["name"] for n in report["stale_longhorn"]}:
            raise ValueError(report["longhorn_unread"] or "that Longhorn node still has a Kubernetes node")
        path = f"/apis/longhorn.io/v1beta2/namespaces/longhorn-system/nodes/{name}"
        copies = _read_copies()
        only, held = copies.only_here(name), len(copies.volumes(name))
        if held:
            if not force:
                raise ValueError(f"Longhorn still lists {held} volume cop{'y' if held == 1 else 'ies'} on {name}. "
                                 f"Let them rebuild on other hosts, or force it if the host is gone for good.")
            # The record of a volume with no healthy copy elsewhere is never forced away: it is where that data is.
            records = copies.records(name)
            kept = _of_volumes(records, only)
            _, refused = _delete_records([r for r in records if r not in kept])
            if refused:
                raise ValueError(f"Longhorn did not delete every copy record on {name}, so the rest are kept. "
                                 f"Not deleted: {', '.join(_volume_names(r for r, _ in refused))}. "
                                 f"Longhorn said: {refused[0][1]}")
        if only:
            return {"ok": True, "message": f"Kept Longhorn's record of {name}: no other host has a healthy copy of "
                                           f"{', '.join(only)}. It goes once {_until_safe(only)}."}
        # Longhorn refuses to delete a node that still allows scheduling.
        ksend("PATCH", path, {"spec": {"allowScheduling": False}}, "application/merge-patch+json")
        ksend("DELETE", path)
        return {"ok": True, "message": f"Deleted Longhorn's record of {name}"}
    raise ValueError("unknown cleanup")
