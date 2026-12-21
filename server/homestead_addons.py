"""Longhorn and KubeVirt for a cluster that has not got them.

Harvester brings both. On k3s or RKE2 they are an install away, and both
distributions run the Helm controller, so each is installed the way any chart
here is: a HelmChart object the controller acts on, with cluster-admin rights
Homestead itself does not hold, and that anyone can see with kubectl.

Longhorn publishes a chart. KubeVirt and CDI (which fills VM disks from
images) publish plain manifests with each release instead, so those are
wrapped in a chart of their own, sent inside the HelmChart: the release's
CustomResourceDefinitions in its crds folder, which Helm applies first, and
everything else, with the one custom resource that switches it on, as its
templates. A machine without hardware virtualisation (/dev/kvm) gets
KubeVirt's emulation instead - slow, but it runs.
"""
import base64
import io
import json
import re
import tarfile
import time
import calendar
import urllib.error

import homestead_addon_removal as REMOVAL
import homestead_fetch as FETCH
import homestead_kube as KUBE
import homestead_names as NAMES
import homestead_routes
import homestead_multus as MULTUS
import homestead_pod_resources as RESOURCES
import homestead_roles as ROLES
import homestead_validated as VALIDATED

kget = ksend = None
platform = None          # what the cluster has, from homestead_platform
probes = None            # each node's probe payload, for /dev/kvm
fetch = None             # url -> (text, final url)
CONTROLLER_NS = "kube-system"
KUBEVIRT_STABLE = "https://storage.googleapis.com/kubevirt-prow/release/kubevirt/kubevirt/stable.txt"
KUBEVIRT = "https://github.com/kubevirt/kubevirt/releases"
CDI = "https://github.com/kubevirt/containerized-data-importer/releases"
CDI_API = "https://api.github.com/repos/kubevirt/containerized-data-importer/releases/latest"
LONGHORN_REPO = "https://charts.longhorn.io"
RKE2_CHARTS = "https://rke2-charts.rancher.io"
CHARTS = {"longhorn": "longhorn", "kubevirt": "homestead-kubevirt", "cdi": "homestead-cdi", "multus": "multus",
          "kube-vip": "kube-vip"}
KUBE_VIP_REPO = "https://kube-vip.github.io/helm-charts"
VIP_CLASS = "kube-vip.io/kube-vip-class"
MULTUS_VERSION = "v4.3.102"
# The kube-vip chart Homestead installs and has tested: 0.11.1 is kube-vip
# v1.2.3. Newer ones are offered under System > Cluster > Platform versions.
KUBE_VIP_CHART = "0.11.1"
VERSION_WORD = re.compile(r"v?\d+\.\d+\.\d+")
MULTUS_CRD_VERSION = "4.3.102"
KUBEVIRT_CR = "/apis/kubevirt.io/v1/namespaces/kubevirt/kubevirts/kubevirt"


# Release manifests and chart indexes (the rke2-charts index was 1.7 MB in Nov 2026).
FETCH_MAX_BYTES = 8 << 20
FETCH_DEADLINE = 60


def _fetch(url):
    answer = FETCH.get(url, headers={"User-Agent": "Homestead"}, limit=FETCH_MAX_BYTES, seconds=FETCH_DEADLINE,
                       timeout=30, what=f"the download from {url.split('/')[2]}")
    return answer.body.decode("utf-8"), answer.url


def bind(_kget, _ksend, _platform, _probes, _fetch_fn=None):
    global kget, ksend, platform, probes, fetch
    kget, ksend, platform, probes = _kget, _ksend, _platform, _probes
    fetch = _fetch_fn or _fetch
    # Removing an add-on (#1336) reads and writes through the same client.
    REMOVAL.kget = _kget
    REMOVAL.ksend = _ksend
    REMOVAL.platform = _platform
    REMOVAL.snapshot = lambda: __import__("homestead_operations").snapshot()


def _helmcharts():
    try:
        return {c["metadata"]["name"]: c for c in
                kget(f"/apis/helm.cattle.io/v1/namespaces/{CONTROLLER_NS}/helmcharts").get("items", [])}
    except Exception:
        return {}


def _kvm():
    """Which nodes have hardware virtualisation, by their probe; None where
    no probe has said."""
    try:
        found = probes() or {}
    except Exception:
        found = {}
    return {node: data.get("kvm") for node, data in found.items() if "kvm" in data}


def _multus():
    state = MULTUS.inspect(kget)
    if state["unread"]:
        raise Unread("Homestead could not read whether Multus is installed already, so nothing was installed. "
                   "Try again in a moment.")
    return state.get("agents_present", False)


def _kubevirt_emulation():
    """Whether this installation lets VMs fall back to QEMU emulation.

    None means the KubeVirt CR is not present/readable.  Keeping that distinct
    from False matters: an unknown cluster must not be presented as having
    deliberately required /dev/kvm.
    """
    try:
        kv = kget(KUBEVIRT_CR)
    except Exception:
        return None
    developer = ((((kv.get("spec") or {}).get("configuration") or {})
                  .get("developerConfiguration") or {}))
    return bool(developer.get("useEmulation"))


def diagnostic_command(distribution, chart="multus"):
    """A pasteable, read-only command for a Helm-controller install.

    k3s and RKE2 put kubectl and its kubeconfig in different places.  These
    commands deliberately keep going when one object is absent, so the user
    still gets the chart, pod and job evidence that does exist.
    """
    if distribution == "k3s":
        kubectl = "sudo k3s kubectl"
    elif distribution == "rke2":
        kubectl = ("sudo env KUBECONFIG=/etc/rancher/rke2/rke2.yaml "
                   "/var/lib/rancher/rke2/bin/kubectl")
    else:
        kubectl = "sudo kubectl"
    job = f"helm-install-{chart}"
    command = (f"{kubectl} -n {CONTROLLER_NS} get helmchart {chart} -o yaml; "
            f"{kubectl} -n {CONTROLLER_NS} get pods -l job-name={job} -o wide; "
            f"{kubectl} -n {CONTROLLER_NS} logs job/{job} --all-containers --tail=200")
    if chart == "multus":
        command += (f"; {kubectl} -n kube-system get ds multus -o yaml"
                    f"; {kubectl} get crd network-attachment-definitions.k8s.cni.cncf.io"
                    f"; {kubectl} -n kube-system logs job/helm-install-multus-crd --all-containers --tail=100"
                    f"; {kubectl} -n kube-system get pods -l app=rke2-multus -o wide"
                    f"; {kubectl} -n kube-system describe pods -l app=rke2-multus"
                    f"; {kubectl} -n kube-system logs -l app=rke2-multus --all-containers --tail=100 --prefix"
                    f"; {kubectl} -n kube-system logs -l app=rke2-multus --all-containers --previous --tail=100 --prefix")
    return command


def status():
    p = platform(30)
    charts = _helmcharts()
    kvm = _kvm()
    multus = MULTUS.inspect(kget)
    chart = charts.get(CHARTS["multus"])
    multus["installing"] = bool(chart) and not multus["ready"]
    try:
        multus["repairable"] = _repairable_multus(chart, p)
    except Exception:
        multus["repairable"] = False
    if multus["repairable"]:
        multus.update(state="configuration-error", installing=False,
                      detail="Multus needs its network-attachment API and the correct CNI folder. Repair the installation.")
    multus["diagnostic_command"] = diagnostic_command(p.get("distribution", ""), CHARTS["multus"])
    return {
        "distribution": p.get("distribution", ""),
        "harvester": bool(p.get("harvester")),
        "helm_controller": bool(p.get("helm_controller")),
        "longhorn": {"installed": bool(p.get("longhorn")), "installing": CHARTS["longhorn"] in charts
                     and not p.get("longhorn")},
        "kubevirt": {"installed": bool(p.get("kubevirt")), "installing": CHARTS["kubevirt"] in charts
                     and not p.get("kubevirt"), "cdi": bool(p.get("cdi")),
                     "emulation": _kubevirt_emulation() if p.get("kubevirt") and not p.get("harvester") else None},
        "multus": multus,
        "kube_vip": {"installed": p.get("load_balancer") == "kube-vip",
                     "installing": CHARTS["kube-vip"] in charts and p.get("load_balancer") != "kube-vip",
                     "interface": vip_interface(), "beside_servicelb": bool(p.get("servicelb"))},
        # Each node's /dev/kvm, where its probe reports it.
        "kvm": kvm,
        "kvm_known": bool(kvm),
        "kvm_everywhere": bool(kvm) and all(kvm.values()),
        "kvm_nowhere": bool(kvm) and not any(kvm.values()),
    }


def _can_install(what):
    p = platform(True)
    if p.get("harvester"):
        raise ValueError(f"Harvester includes {what} already")
    if not p.get("helm_controller"):
        raise ValueError(f"this cluster has no Helm controller, so Homestead cannot install {what}. "
                         "k3s and RKE2 have one. Elsewhere, install it with its own instructions.")
    return p


class Held(ValueError):
    """Not now, and nothing was changed: asking again later can succeed."""


class Unread(Held):
    """Held because what is there could not be read: said to be unchecked,
    not waiting (homestead_baseline)."""


# The Helm controller runs each chart's install Job at system-cluster-critical,
# and a chart's own DaemonSet pods often run as high. Where Longhorn's
# instance managers rank lower and a node has no CPU to spare, the scheduler
# makes room by preempting the instance manager there, and every volume
# attached on that node loses its disk mid-write. CHART_HEADROOM is the CPU,
# in millicores, a node keeps unrequested for a chart's pods to fit beside it.
CHART_JOB_PRIORITY = 2000000000
CHART_HEADROOM = 250


def preemption_risk():
    """The nodes where installing a chart now could preempt the Longhorn
    instance manager serving attached volumes: (node, free millicores,
    volumes attached there), with the least room first. [] when there is no
    Longhorn, nothing attached, or nothing it runs ranks below a chart."""
    try:
        volumes = (kget("/apis/longhorn.io/v1beta2/namespaces/longhorn-system/volumes") or {}).get("items") or []
    except Exception:
        return []
    attached = {}
    for volume in volumes:
        status = volume.get("status") or {}
        if status.get("state") == "attached" and status.get("currentNodeID"):
            attached[status["currentNodeID"]] = attached.get(status["currentNodeID"], 0) + 1
    if not attached:
        return []
    pods = (kget("/api/v1/pods") or {}).get("items") or []
    running = [p for p in pods if (p.get("spec") or {}).get("nodeName")
               and (p.get("status") or {}).get("phase") not in ("Succeeded", "Failed")]
    exposed = set()
    for pod in running:
        meta, spec = pod.get("metadata") or {}, pod.get("spec") or {}
        # The pod's own resolved priority: whatever class Longhorn was given.
        if (meta.get("namespace") == "longhorn-system"
                and (meta.get("labels") or {}).get("longhorn.io/component") == "instance-manager"
                and spec["nodeName"] in attached and int(spec.get("priority") or 0) < CHART_JOB_PRIORITY):
            exposed.add(spec["nodeName"])
    if not exposed:
        return []
    requested = {}
    for pod in running:
        node = pod["spec"]["nodeName"]
        requested[node] = requested.get(node, 0) + RESOURCES.pod_request(pod["spec"], "cpu")
    risky = []
    for node in (kget("/api/v1/nodes") or {}).get("items") or []:
        name = (node.get("metadata") or {}).get("name")
        if name not in exposed:
            continue
        allocatable = RESOURCES.quantity(((node.get("status") or {}).get("allocatable") or {}).get("cpu"), "cpu")
        free = allocatable - requested.get(name, 0)
        if free < CHART_HEADROOM:
            risky.append((name, free, attached[name]))
    return sorted(risky, key=lambda row: row[1])


def preemption_hold(what):
    """Refuse to start `what` while a chart's pods could preempt a Longhorn
    instance manager serving attached volumes."""
    risky = preemption_risk()
    if not risky:
        return
    name, free, count = risky[0]
    raise Held(f"{what} is waiting: {name} has {max(0, free)}m CPU unrequested, and installing a chart there now "
               f"could stop the Longhorn instance manager serving its {count} attached volume{'s' if count != 1 else ''}, "
               "which ranks below the chart's install job. Free some CPU on that host, or give Longhorn the "
               f"{LONGHORN_PRIORITY} priority class (Longhorn's Priority Class setting, applied with every volume detached).")


def _post_chart(name, spec):
    body = {"apiVersion": "helm.cattle.io/v1", "kind": "HelmChart",
            "metadata": {"name": name, "namespace": CONTROLLER_NS, "labels": {NAMES.key("managed"): "true"}},
            "spec": spec}
    if name in _helmcharts():
        raise ValueError(f"{name} is already being installed. Follow it under Jobs or on the Helm page.")
    preemption_hold(name)
    ksend("POST", f"/apis/helm.cattle.io/v1/namespaces/{CONTROLLER_NS}/helmcharts", body)


# ------------------------------------------------------------------ Longhorn
# Longhorn's instance managers run the engine of every volume attached on
# their node. At Longhorn's own default priority (longhorn-critical,
# 1000000000) the Job that installs any HelmChart - k3s and RKE2 run it at
# system-cluster-critical - can preempt one on a node with no CPU to spare,
# and each volume attached there loses its disk mid-write: Homestead's own
# data among them. At system-node-critical nothing a chart starts outranks it.
LONGHORN_PRIORITY = "system-node-critical"
# Leave disk bandwidth for live volumes when a storage host comes back.
LONGHORN_REBUILD_LIMIT = 2


def longhorn_values(copies):
    """Fresh installation defaults shared with bootstrap-k3s.sh."""
    lines = ["persistence:", f"  defaultClassReplicaCount: {copies}",
             "defaultSettings:", f"  defaultReplicaCount: {copies}",
             f"  priorityClass: {LONGHORN_PRIORITY}",
             f"  concurrentReplicaRebuildPerNodeLimit: {LONGHORN_REBUILD_LIMIT}"]
    return "\n".join(lines + [""])


def install_longhorn(cfg=None):
    """Longhorn from its chart, keeping as many copies as there are nodes, up
    to three - one node can hold only one."""
    p = _can_install("Longhorn")
    if p.get("longhorn"):
        raise ValueError("Longhorn is already installed")
    try:
        nodes = len(kget("/api/v1/nodes").get("items", []))
    except Exception:
        nodes = 1
    copies = max(1, min(3, nodes))
    values = longhorn_values(copies)
    _post_chart(CHARTS["longhorn"], {"repo": LONGHORN_REPO, "chart": "longhorn", "targetNamespace": "longhorn-system",
                                     "createNamespace": True, "valuesContent": values})
    return {"ok": True, "name": CHARTS["longhorn"], "job": f"helm-install-{CHARTS['longhorn']}", "copies": copies,
            "detail": f"Longhorn is being installed, keeping {copies} cop{'y' if copies == 1 else 'ies'} of each volume. "
                      "Each node needs open-iscsi and an NFS client for it to mount volumes."}


# ------------------------------------------------------------------ Multus
# Where k3s keeps its CNI configuration and plugins, as its documentation
# gives them for Multus. RKE2 keeps them where the chart looks by default.
K3S_MULTUS_VALUES = "\n".join([
    "config:",
    "  fullnameOverride: multus",
    "  cni_conf:",
    "    confDir: /var/lib/rancher/k3s/agent/etc/cni/net.d",
    "    binDir: /var/lib/rancher/k3s/data/cni/",
    "    kubeconfig: /var/lib/rancher/k3s/agent/etc/cni/net.d/multus.d/multus.kubeconfig",
    "    multusAutoconfigDir: /var/lib/rancher/k3s/agent/etc/cni/net.d",
    ""])
RKE2_MULTUS_VALUES = "\n".join(["config:", "  fullnameOverride: multus", ""])


def _repairable_multus(chart, p):
    """Only touch the exact old Homestead values, never someone else's CNI configuration."""
    if not chart or p.get("distribution") != "k3s" or p.get("harvester"):
        return False
    spec = chart.get("spec") or {}
    old = K3S_MULTUS_VALUES.replace("    multusAutoconfigDir: /var/lib/rancher/k3s/agent/etc/cni/net.d\n", "")
    return (NAMES.label_of(chart.get("metadata"), "managed") == "true" and
            spec.get("repo") == RKE2_CHARTS and spec.get("chart") == "rke2-multus" and
            spec.get("targetNamespace") == CONTROLLER_NS and
            (str(spec.get("valuesContent") or "").strip() == old.strip() or
             (str(spec.get("valuesContent") or "").strip() == K3S_MULTUS_VALUES.strip() and
              "multus-crd" not in _helmcharts() and _nad_missing())))


def _nad_missing():
    try:
        kget(MULTUS.NAD_LIST)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return True
        raise
    return False


def _ensure_multus_crd():
    """Recent RKE2 charts ship the NAD API separately. Never replace an existing CRD."""
    if not _nad_missing():
        return
    if "multus-crd" not in _helmcharts():
        _post_chart("multus-crd", {"repo": RKE2_CHARTS, "chart": "rke2-multus-crd",
                                 "version": MULTUS_CRD_VERSION, "targetNamespace": CONTROLLER_NS})


def repair_multus(cfg=None):
    p = _can_install("Multus")
    chart = _helmcharts().get(CHARTS["multus"])
    refusal = "Only the original Homestead k3s Multus settings can be repaired here. Review custom values on the Helm page."
    if not _repairable_multus(chart, p):
        raise ValueError(refusal)
    def still_ours(found):
        # At the same generation the spec is the one checked above, so only the label
        # can have moved. Not that whole check again: _ensure_multus_crd below can make
        # the chart it asks about, and this repair would then refuse itself.
        if NAMES.label_of(found.get("metadata"), "managed") != "true":
            raise ValueError(refusal)
    # Keep all fields, including the version and resourceVersion concurrency check.
    if not chart["spec"].get("version"):
        ds = kget(f"{MULTUS.DAEMONSETS}/multus")
        volumes = ds.get("spec", {}).get("template", {}).get("spec", {}).get("volumes", [])
        versions = [m.group(1) for v in volumes
                    if (m := re.fullmatch(r"multus-(v?\d+\.\d+\.\d+)-config", v.get("configMap", {}).get("name", "")))]
        if len(set(versions)) != 1:
            raise ValueError("The installed Multus chart version cannot be identified safely. Pin it on the Helm page before repairing.")
        chart["spec"]["version"] = versions[0]
    _ensure_multus_crd()
    chart["spec"]["valuesContent"] = K3S_MULTUS_VALUES
    chart.get("metadata", {}).pop("managedFields", None)
    KUBE.put_past_status(f"/apis/helm.cattle.io/v1/namespaces/{CONTROLLER_NS}/helmcharts/multus", chart, kget, ksend, still_ours)
    return {"ok": True, "name": "multus", "job": "helm-install-multus",
            "detail": "Multus CNI folder corrected. Waiting for its agents on the hosts to become available."}


def multus_progress(item):
    s = status()["multus"]
    if s["ready"]:
        return "succeeded", 100, s["detail"]
    if s.get("repairable"):
        return "failed", 100, s["detail"]
    try:
        for name in ("multus", "multus-crd"):
            job = kget(f"/apis/batch/v1/namespaces/{CONTROLLER_NS}/jobs/helm-install-{name}")
            conditions = (job.get("status") or {}).get("conditions") or []
            if any(c.get("type") == "Failed" and c.get("status") == "True" for c in conditions):
                return "failed", 100, f"{name} Helm job failed. Open Settings > Cluster > Add-ons for diagnostics."
    except Exception:
        pass
    try:
        age = time.time() - calendar.timegm(time.strptime(item["started_at"], "%Y-%m-%dT%H:%M:%SZ"))
    except (KeyError, ValueError):
        age = 0
    if s.get("unread"):
        # One read that failed is not "did not become ready": asked again on the next look, up to 30 minutes.
        if age > 1800:
            return "failed", 100, "Homestead could not read whether Multus became ready: " + s["detail"]
        return "running", 60 if s["installed"] else 15, s["detail"]
    if age > 1200:
        return "failed", 100, "Multus did not become ready within 20 minutes: " + s["detail"]
    if s["issues"]:
        return "running", 65, s["detail"] + "; " + "; ".join(s["issues"][:3])
    return "running", 60 if s["installed"] else 15, s["detail"]


def install_multus(cfg=None):
    """Multus, which lets a pod join a second network - what a LAN network
    needs - from the chart RKE2 uses for it, set up for this distribution."""
    p = _can_install("Multus")
    if _multus():
        raise ValueError("Multus is already installed. Use Repair configuration, or check its diagnostics on the hosts.")
    distribution = p.get("distribution", "")
    if distribution not in ("k3s", "rke2"):
        raise ValueError("Homestead installs Multus on k3s and RKE2. Elsewhere, install it with its own instructions.")
    version = str((cfg or {}).get("version") or MULTUS_VERSION)
    if not VERSION_WORD.fullmatch(version):
        raise ValueError(f"{version} is not a Multus chart version")
    _ensure_multus_crd()
    _post_chart(CHARTS["multus"], {"repo": RKE2_CHARTS, "chart": "rke2-multus", "targetNamespace": CONTROLLER_NS,
                                   "version": version,
                                   "valuesContent": K3S_MULTUS_VALUES if distribution == "k3s" else RKE2_MULTUS_VALUES})
    return {"ok": True, "name": CHARTS["multus"], "job": f"helm-install-{CHARTS['multus']}",
            "detail": "Multus is being installed on every host. Pods already running are left as they are. "
                      "LAN networks can be created once it is running."}


# ------------------------------------------------------------------ kube-vip
def vip_interface():
    """The interface every node's default route leaves by, where kube-vip
    announces VIPs; empty when the probes do not agree or have not said,
    and kube-vip then finds it itself."""
    try:
        # A tiebreaker never runs kube-vip, so its interface has no say.
        try:
            skip = ROLES.tiebreakers((kget("/api/v1/nodes") or {}).get("items") or [])
        except Exception:
            skip = set()
        found = {data.get("default_interface") for name, data in (probes() or {}).items() if name not in skip}
    except Exception:
        return ""
    found.discard(None)
    return found.pop() if len(found) == 1 and "" not in found else ""


# ARP on a pinned interface needs both to put an address on it and answer for it.
KUBE_VIP_SECURITY = "securityContext:\n  capabilities:\n    add:\n    - NET_ADMIN\n    - NET_RAW\n"
# Never on a tiebreaker (homestead_roles): a host kept for an etcd vote must not
# answer for every app's VIP over its one small link. The chart's own default
# is no affinity, so this replaces nothing; it also takes kube-vip off a host
# marked a tiebreaker after kube-vip started there, which a NoSchedule taint
# alone would not.
KUBE_VIP_AFFINITY = ("affinity:\n  nodeAffinity:\n    requiredDuringSchedulingIgnoredDuringExecution:\n"
                     "      nodeSelectorTerms:\n      - matchExpressions:\n        - key: node-role/tiebreaker\n"
                     "          operator: DoesNotExist\n")


def kube_vip_values(interface, class_only, election="global"):
    """kube-vip for apps' Services only - not the Kubernetes API - with ARP.

    One leader holds every VIP (the plndr-svcs-lock lease): after a reboot it
    takes the lock and puts each VIP on its interface. Per-Service election -
    each Service's own lease - left a VIP two Services asked for unassigned
    and <pending> after a reboot; it is kept only where a Service with Local
    traffic (an NFS share) needs its VIP to follow its own pod. Beside k3s's
    ServiceLB it takes only Services of its class, so the two never claim the
    same one."""
    per_service = election == "service"
    env = {"vip_arp": "true", "cp_enable": "false", "lb_enable": "false", "svc_enable": "true",
           "svc_election": "true" if per_service else "false",
           "vip_leaderelection": "false" if per_service else "true"}
    if interface:
        env["vip_interface"] = interface
    if class_only:
        env.update(lb_class_only="true", lb_class_name=VIP_CLASS)
    return ("env:\n" + "".join(f"  {key}: {json.dumps(value)}\n" for key, value in env.items())
            + KUBE_VIP_SECURITY + KUBE_VIP_AFFINITY)


def install_kube_vip(cfg=None):
    """VIPs for apps on k3s or RKE2, as Harvester gives them: kube-vip, from
    its own chart, announcing the addresses Homestead hands out."""
    cfg = cfg or {}
    p = _can_install("kube-vip")
    if p.get("load_balancer") in ("kube-vip", "metallb"):
        raise ValueError(f"this cluster has {'kube-vip' if p['load_balancer'] == 'kube-vip' else 'MetalLB'} already")
    if p.get("distribution") not in ("k3s", "rke2"):
        raise ValueError("Homestead installs kube-vip on k3s and RKE2. Elsewhere, install it with its own instructions.")
    interface = str(cfg.get("interface") or vip_interface() or "").strip()
    if interface and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,15}", interface):
        raise ValueError(f"{interface} is not a network interface name")
    class_only = bool(p.get("servicelb"))
    version = str(cfg.get("version") or KUBE_VIP_CHART).lstrip("v")
    if not VERSION_WORD.fullmatch(version):
        raise ValueError(f"{version} is not a kube-vip chart version")
    _post_chart(CHARTS["kube-vip"], {"repo": KUBE_VIP_REPO, "chart": "kube-vip", "targetNamespace": CONTROLLER_NS,
                                     "version": version,
                                     "valuesContent": kube_vip_values(interface, class_only)})
    return {"ok": True, "name": CHARTS["kube-vip"], "job": f"helm-install-{CHARTS['kube-vip']}",
            "interface": interface, "class_only": class_only,
            "detail": (f"kube-vip is being installed{f', announcing on {interface}' if interface else ''}. "
                       "Add the addresses it may assign under Networking > Virtual IPs.")}


# ------------------------------------------------------------------ KubeVirt
def _documents(text):
    return [doc for doc in re.split(r"(?m)^---\s*$", text) if doc.strip() and re.search(r"(?m)^kind:", doc)]


def _kind(doc):
    match = re.search(r"(?m)^kind:\s*(\S+)", doc)
    return match.group(1) if match else ""


def _escape(text):
    """Plain YAML as a Helm template: only "{{" means anything to Helm."""
    return text.replace("{{", '{{ "{{" }}')


def chart_archive(name, version, manifests, extra):
    """A chart, as the base64 tarball a HelmChart carries: every
    CustomResourceDefinition in crds, the rest - and extra - as templates."""
    crds, rest = [], []
    for doc in _documents(manifests):
        (crds if _kind(doc) == "CustomResourceDefinition" else rest).append(doc.strip())
    files = {
        f"{name}/Chart.yaml": "\n".join(["apiVersion: v2", f"name: {name}", f"version: {version.lstrip('v')}",
                                         f"appVersion: {json.dumps(version)}",
                                         "description: Made by Homestead from the project's release manifests", ""]),
        f"{name}/templates/release.yaml": _escape("\n---\n".join(rest)) + "\n",
    }
    # Helm refuses a CRD file with nothing in it: macvtap brings no CRDs,
    # nor a switch-on resource.
    if crds:
        files[f"{name}/crds/crds.yaml"] = "\n---\n".join(crds) + "\n"
    if extra.strip():
        files[f"{name}/templates/switch-on.yaml"] = _escape(extra)
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        for path, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(path)
            info.size, info.mtime, info.mode = len(data), int(time.time()), 0o644
            tar.addfile(info, io.BytesIO(data))
    return base64.b64encode(raw.getvalue()).decode()


def kubevirt_cr(emulation, network=None, disabled=None):
    """The KubeVirt resource the chart carries. network - its network
    bindings, macvtap's among them - and the feature gates switched off (the
    one macvtap needs off: homestead_macvtap.nad_lookup) are carried over on
    an upgrade."""
    developer = {"featureGates": []}
    if disabled:
        developer["disabledFeatureGates"] = list(disabled)
    if emulation:
        developer["useEmulation"] = True
    configuration = {"developerConfiguration": developer}
    if network:
        configuration["network"] = network
    return json.dumps({"apiVersion": "kubevirt.io/v1", "kind": "KubeVirt",
                       "metadata": {"name": "kubevirt", "namespace": "kubevirt"},
                       "spec": {"certificateRotateStrategy": {}, "customizeComponents": {},
                                "imagePullPolicy": "IfNotPresent", "workloadUpdateStrategy": {},
                                "configuration": configuration}}, indent=1) + "\n"


def cdi_cr():
    return json.dumps({"apiVersion": "cdi.kubevirt.io/v1beta1", "kind": "CDI", "metadata": {"name": "cdi"},
                       "spec": {"imagePullPolicy": "IfNotPresent", "workload": {"nodeSelector": {"kubernetes.io/os": "linux"}},
                                "config": {"featureGates": ["HonorWaitForFirstConsumer"]}}}, indent=1) + "\n"


def latest_versions():
    kubevirt = fetch(KUBEVIRT_STABLE)[0].strip()
    # GitHub sends .../releases/latest on to the newest release's page; its
    # API says the same, for when the page is not reachable.
    try:
        _, where = fetch(f"{CDI}/latest")
        cdi = where.rstrip("/").rsplit("/", 1)[-1]
    except Exception:
        cdi = ""
    if not re.fullmatch(r"v\d+\.\d+\.\d+", cdi):
        cdi = str(json.loads(fetch(CDI_API)[0]).get("tag_name") or "")
    for label, version in (("KubeVirt", kubevirt), ("CDI", cdi)):
        if not re.fullmatch(r"v\d+\.\d+\.\d+", version):
            raise ValueError(f"could not tell {label}'s newest release (got {version!r})")
    return kubevirt, cdi


def install_kubevirt(cfg=None):
    """KubeVirt and CDI, from their newest releases, through the Helm controller."""
    cfg = cfg or {}
    p = _can_install("KubeVirt")
    if p.get("kubevirt"):
        raise ValueError("KubeVirt is already installed")
    known = status()
    # A missing probe is uncertainty, not proof that every node exposes KVM.
    # Software fallback removes KubeVirt's hard KVM scheduling resource while
    # still allowing hardware acceleration where it is available.  Requiring
    # KVM is therefore safe only when every probed node has it, or when the
    # administrator explicitly chooses it.
    emulation = bool(cfg.get("emulation")) if "emulation" in cfg else not known["kvm_everywhere"]
    kubevirt, cdi = latest_versions()
    operator = fetch(f"{KUBEVIRT}/download/{kubevirt}/kubevirt-operator.yaml")[0]
    cdi_operator = fetch(f"{CDI}/download/{cdi}/cdi-operator.yaml")[0]
    # The release's own objects name their namespaces, so the Helm release
    # itself is kept in kube-system beside the controller's others.
    _post_chart(CHARTS["kubevirt"], {"chartContent": chart_archive("kubevirt", kubevirt, operator, kubevirt_cr(emulation)),
                                     "targetNamespace": CONTROLLER_NS})
    if not p.get("cdi"):
        _post_chart(CHARTS["cdi"], {"chartContent": chart_archive("cdi", cdi, cdi_operator, cdi_cr()),
                                    "targetNamespace": CONTROLLER_NS})
    return {"ok": True, "name": CHARTS["kubevirt"], "job": f"helm-install-{CHARTS['kubevirt']}",
            "kubevirt": kubevirt, "cdi": cdi, "emulation": emulation,
            "detail": f"KubeVirt {kubevirt} and CDI {cdi} are being installed"
                      + (". Software virtualisation is allowed where /dev/kvm is unavailable" if emulation else "")}


def set_kubevirt_emulation(on):
    """Allow or require KVM on an existing non-Harvester installation."""
    p = platform(True)
    if p.get("harvester"):
        raise ValueError("Harvester manages KubeVirt's virtualisation mode")
    if not p.get("kubevirt"):
        raise ValueError("KubeVirt is not installed")
    enabled = bool(on)
    ksend("PATCH", KUBEVIRT_CR,
          {"spec": {"configuration": {"developerConfiguration": {"useEmulation": enabled}}}},
          ctype="application/merge-patch+json")
    return {"ok": True, "emulation": enabled,
            "detail": ("Software virtualisation is turned on as a fallback, so VMs can run on hosts without /dev/kvm."
                       if enabled else "KVM is now required, so VMs run only on hosts with hardware virtualisation.")}


def _install(what, repair=False):
    """Install an add-on (or repair Multus) and follow it in the job tray."""
    def route(request):
        import homestead_operations as OPS
        with VALIDATED.addon_change(OPS, repair=repair):
            result = {"longhorn": install_longhorn, "kubevirt": install_kubevirt,
                      "multus": repair_multus if repair else install_multus,
                      "kube-vip": install_kube_vip}[what](request.body)
            homestead_routes.forget("helm", "platform")
            title = {"longhorn": "Longhorn", "kubevirt": "KubeVirt", "kube-vip": "kube-vip"}.get(what, "Multus")
            result["operation"] = OPS.start("multus" if what == "multus" else "helm", f"{'Repair' if repair else 'Install'} {title}",
                                            {"kind": "HelmChart", "name": result["name"], "namespace": CONTROLLER_NS},
                                            "/settings", {"namespace": CONTROLLER_NS, "name": result["job"],
                                                          "action": "install", "platform_addon": what},
                                            "Waiting for the Helm controller")
        return result
    return route


def _emulation(request):
    homestead_routes.forget("platform")
    return set_kubevirt_emulation(bool(request.body.get("enabled")))


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("POST", "/api/addons/longhorn"): ("admin", _install("longhorn")),
    ("POST", "/api/addons/kubevirt"): ("admin", _install("kubevirt")),
    ("POST", "/api/addons/multus"): ("admin", _install("multus")),
    ("POST", "/api/addons/multus/repair"): ("admin", _install("multus", repair=True)),
    ("POST", "/api/addons/kube-vip"): ("admin", _install("kube-vip")),
    ("POST", "/api/addons/kubevirt/emulation"): ("admin", _emulation),
    ("GET", "/api/addons"): ("viewer", lambda request: {**status(), "install_blocked": VALIDATED.addon_install_blocked()}),
    # Removing virtual machines (#1336): its review and its job.
    **REMOVAL.REMOVAL_ROUTES,
}


def register(ops):
    """The job store's entries for installing Multus (#622) and removing an add-on (#1336)."""
    ops.RESOLVERS["multus"] = homestead_routes.drops_when_ended(multus_progress, "helm")
    REMOVAL.register(ops)
