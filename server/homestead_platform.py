"""What this cluster is, so pages offer what it can actually do.

Homestead grew up on Harvester, which brings Longhorn, KubeVirt, kube-vip and
RKE2's Helm controller with it. A plain k3s or RKE2 cluster may have some of
those or none. The API server says which groups it serves and the nodes say
which distribution runs them, so each page can check before it relies on one:
the VM pages need KubeVirt, the volume pages Longhorn, and so on. What is
missing is said, with how to add it, rather than failing.
"""
import json
import re
import shlex
import threading
import time
import urllib.error
import homestead_forced as FORCED
import homestead_kube as KUBE
import homestead_multus as MULTUS
import homestead_read_deadline as DEADLINE
import homestead_roles as ROLES
from homestead_version import VERSION

kget = None
_cached = {"at": 0.0, "value": None, "failed_at": 0.0, "multus_misses": 0}
_reading = threading.Lock()
_began = 0.0        # when the read now holding _reading began (DEADLINE.clock)
TTL = 300
RECENT = 30         # what a page that shows what the cluster has takes (detect(RECENT))
RETRY = 15          # after a failed read, the last good answer is used this long before asking again


class Unread(ValueError):
    """The cluster could not be read and nothing is known of it yet: asking
    again later can succeed."""


def bind(_kget):
    global kget
    kget = _kget


def _groups():
    groups = kget("/apis").get("groups")
    if not isinstance(groups, list):
        raise ValueError("Kubernetes did not say which APIs it serves")
    return {g.get("name") for g in groups if isinstance(g, dict)}


def _listed(path):
    """Every row of a list detect() decides from, or an error: an empty list
    because the read failed would say a feature is not there."""
    try:
        return KUBE.items(path, read=kget)
    except KUBE.Incomplete as error:
        raise ValueError(f"Kubernetes returned an incomplete list for {path}") from error


def _items(path):
    try:
        return kget(path).get("items", [])
    except Exception:
        return []


# Where kube-vip runs outside Harvester: its own manifests' name, and the
# name its Helm chart - Homestead's add-on - gives it.
def _servicelb_running():
    """ServiceLB's svclb- DaemonSets, which it makes for each LoadBalancer
    Service it serves."""
    return any((d.get("metadata") or {}).get("name", "").startswith("svclb-")
               for d in _listed("/apis/apps/v1/namespaces/kube-system/daemonsets"))


KUBE_VIP_DAEMONSETS = ("/apis/apps/v1/namespaces/kube-system/daemonsets/kube-vip-ds",
                       "/apis/apps/v1/namespaces/kube-system/daemonsets/kube-vip")
VIP_CLASS = "kube-vip.io/kube-vip-class"


def _vip_class(daemonset):
    """The load balancer class a Service needs for kube-vip to take it: set
    when kube-vip takes only Services of its class, as it does beside k3s's
    ServiceLB. Empty when it takes every Service, as on Harvester."""
    if not daemonset:
        return ""
    containers = (((daemonset.get("spec") or {}).get("template") or {}).get("spec") or {}).get("containers") or []
    env = {e.get("name"): str(e.get("value") or "") for c in containers for e in c.get("env") or []}
    if env.get("lb_class_only", "").lower() != "true":
        return ""
    return env.get("lb_class_name") or VIP_CLASS


def _vip_service_election(daemonset):
    if not daemonset:
        return None
    containers = (((daemonset.get("spec") or {}).get("template") or {}).get("spec") or {}).get("containers") or []
    env = {e.get("name"): str(e.get("value") or "") for c in containers for e in c.get("env") or []}
    if "svc_election" in env:
        return env["svc_election"].lower() == "true"
    return None


def _vip_shared_lease(daemonset):
    """Conservatively enable the shared-lease API on verified newer kube-vip releases."""
    containers = (((daemonset or {}).get("spec") or {}).get("template") or {}).get("spec", {}).get("containers", [])
    for c in containers:
        version = re.search(r":v?(\d+)\.(\d+)\.(\d+)(?:@|$)", c.get("image", ""))
        if version and tuple(map(int, version.groups())) >= (1, 2, 3):
            return True
    return False


def _may_read(known, force):
    """Take _reading, or False when the read under way outlasts this caller.
    Background work waits for it. A request waits at most what is left of its
    time (homestead_read_deadline). With an answer already known it stops
    once that read has had the time one read of its own would be given, so
    the rest of its page can still be read; a forced look waits on."""
    global _began
    left = DEADLINE.remaining()
    patient = known and force is not True
    if left is None and not (patient and DEADLINE.is_for_a_request()):
        _reading.acquire()
    else:
        if patient:
            # A computation a request started (homestead_cache) has no deadline of its own: it stops here too.
            bound = _began + KUBE.OBJECT_TIMEOUT - DEADLINE.clock()
            left = bound if left is None else min(left, bound)
        if not _reading.acquire(timeout=max(0, left)):
            return False
    _began = DEADLINE.clock()
    return True


def detect(force=False):
    """What this cluster is and has, read at most every five minutes. A read
    that fails is never kept as the answer: the last good one is used, and
    the cluster is asked again after RETRY seconds. With no good answer yet
    it raises, rather than guess that KubeVirt, Longhorn or a load balancer
    is not there. Only Multus may be unread in an answer that is served: it
    then keeps what was last known of it (None: nothing yet), and the cluster
    is asked again after RETRY seconds as well.

    force=True reads again: only for a step about to change the cluster from
    what it has (tests/test_platform_forced.py keeps the list). A number is
    the oldest answer the caller takes, for a page that should show a change
    soon (RECENT). Callers that miss together share one read (#985); a
    request does not wait for another's past its own time (_may_read): it
    takes the last known answer then, or is out of time without one."""
    asked = time.time()
    if force is True:
        oldest = 0.0
    else:
        oldest = TTL if isinstance(force, bool) or not force else min(float(force), TTL)
    good = _cached["value"]
    if force is not True and good is not None and (asked - _cached["at"] < oldest or asked - _cached["failed_at"] < RETRY):
        return good
    if not _may_read(good is not None, force):
        good = _cached["value"]
        if good is not None:
            DEADLINE.note_old()     # the page says its answer is from before
            return good
        raise DEADLINE.spent()
    try:
        good = _cached["value"]
        if good is not None and _cached["at"] >= asked:
            return good             # a read that began after this call asked has just finished
        if force is not True and good is not None and (time.time() - _cached["at"] < oldest
                                                      or time.time() - _cached["failed_at"] < RETRY):
            return good
        now = time.time()
        try:
            value = _read()
        except Exception as error:
            _cached["failed_at"] = time.time()      # when it failed: a read can hang for a while first
            if good is not None:
                return good
            raise Unread(f"Homestead could not read what this cluster runs ({str(error)[:160]}); "
                         "try again in a moment") from error
        if "multus" in value and value["multus"] is None:
            value["multus"] = (good or {}).get("multus")
            # Asked again after RETRY, then less and less often up to TTL, so a
            # lasting refusal (a 403) does not read the whole platform every 15 s.
            misses = _cached.get("multus_misses", 0) + 1
            wait = min(TTL, RETRY * 2 ** (misses - 1))
            _cached.update(at=now - TTL, value=value, failed_at=time.time() + wait - RETRY, multus_misses=misses)
        else:
            _cached.update(at=now, value=value, failed_at=0.0, multus_misses=0)
        return value
    finally:
        _reading.release()


def _multus_ready():
    """Whether Multus is ready, or None when that could not be read. The rest
    of the platform does not hang on it, so it fails no detection: detect()
    keeps what it knew."""
    state = MULTUS.inspect(kget)
    return None if state["unread"] else state["ready"]


def _read():
    groups = _groups()
    nodes = _listed("/api/v1/nodes")
    kubelets = [((n.get("status") or {}).get("nodeInfo") or {}).get("kubeletVersion", "") for n in nodes]
    harvester = "harvesterhci.io" in groups
    distribution = ("harvester" if harvester else "k3s" if any("+k3s" in k for k in kubelets)
                    else "rke2" if any("+rke2" in k for k in kubelets) else "kubernetes")
    control = []
    for node in nodes:
        labels = (node.get("metadata") or {}).get("labels") or {}
        if any(k in labels for k in ("node-role.kubernetes.io/control-plane", "node-role.kubernetes.io/master")):
            ip = next((a["address"] for a in (node.get("status") or {}).get("addresses") or []
                       if a.get("type") == "InternalIP"), "")
            if ip:
                control.append(ip)
    kube_vip_ds = None
    for path in KUBE_VIP_DAEMONSETS:
        try:
            kube_vip_ds = kget(path)
            break
        except urllib.error.HTTPError as error:
            if error.code != 404:         # absent is a 404; anything else is not knowing
                raise
            error.close()
    kube_vip = harvester or kube_vip_ds is not None
    metallb = "metallb.io" in groups
    # k3s's own load balancer, unless something else is doing the job. Its
    # svclb- DaemonSets only appear with the first LoadBalancer Service, so
    # a k3s cluster with none yet still has it. RKE2 has the same ServiceLB,
    # off unless asked for - Homestead's installer asks - and there its
    # DaemonSets are the evidence. Missing it there put kube-vip on every
    # Service ServiceLB also served: it announced the nodes' own addresses
    # as VIPs, and taking one away took the node's address with it.
    servicelb = not metallb and (distribution == "k3s" or (distribution == "rke2" and _servicelb_running()))
    load_balancer = "kube-vip" if kube_vip else "metallb" if metallb else "servicelb" if servicelb else ""
    value = {
        "distribution": distribution,
        "version": next((re.sub(r"^v", "", k) for k in kubelets if k), ""),
        "harvester": harvester,
        "longhorn": "longhorn.io" in groups,
        "kubevirt": "kubevirt.io" in groups,
        # CDI fills VM disks from images; without it a VM starts from a blank one.
        "cdi": "cdi.kubevirt.io" in groups,
        "helm_controller": "helm.cattle.io" in groups,
        # Second networks for pods, which LAN networks need.
        "multus": harvester or ("k8s.cni.cncf.io" in groups and _multus_ready()),
        "metrics": "metrics.k8s.io" in groups,
        "load_balancer": load_balancer,
        # k3s's own node-address load balancer, which stays beside kube-vip
        # when kube-vip only takes the Services that ask for it by class.
        "servicelb": servicelb,
        "vip_class": "" if harvester else _vip_class(kube_vip_ds),
        "vip_service_election": _vip_service_election(kube_vip_ds),
        "vip_shared_lease": _vip_shared_lease(kube_vip_ds),
        "control_plane": sorted(control),
        "arch": sorted({((n.get("status") or {}).get("nodeInfo") or {}).get("architecture", "") for n in nodes} - {""}),
    }
    return value


# The settings a joining server must share with the ones there (k3s refuses
# or misbehaves otherwise), and the local-path folder, which a server joining
# without it would point existing local-path volumes elsewhere (#364). Flags
# that take a value, then ones that do not. Nothing else is copied: the token,
# the agent token and a datastore address with its password never are.
SHARED_VALUE_FLAGS = ("--cluster-cidr", "--service-cidr", "--cluster-dns", "--cluster-domain", "--flannel-backend",
                      "--disable", "--egress-selector-mode", "--default-local-storage-path")
SHARED_SWITCHES = ("--disable-network-policy", "--disable-kube-proxy", "--disable-cloud-controller",
                   "--disable-helm-controller", "--secrets-encryption", "--embedded-registry")
SHARED_FLAGS = SHARED_VALUE_FLAGS + SHARED_SWITCHES


def shared_server_args(nodes):
    """The cluster-wide settings a server runs with, from the first Ready
    server's k3s.io/node-args (k3s records its arguments there, the token
    hidden), shell-quoted for a command line. ([], False) when none can be
    read - the guide then names the flags to copy by hand."""
    for node in nodes:
        meta = node.get("metadata") or {}
        labels = meta.get("labels") or {}
        ready = any(c.get("type") == "Ready" and c.get("status") == "True"
                    for c in (node.get("status") or {}).get("conditions") or [])
        if not ready or not any(k in labels for k in ("node-role.kubernetes.io/control-plane", "node-role.kubernetes.io/master")):
            continue
        try:
            args = json.loads((meta.get("annotations") or {}).get("k3s.io/node-args") or "")
        except ValueError:
            continue
        if not isinstance(args, list):
            continue
        out, i = [], 0
        while i < len(args):
            flag, value = str(args[i]), None
            if "=" in flag:
                flag, value = flag.split("=", 1)
            if flag in SHARED_SWITCHES:
                # config.yaml's "x: false" arrives as --x=false: off, not on.
                if str(value).lower() not in ("false", "0", "no"):
                    out.append(flag)
            elif flag in SHARED_VALUE_FLAGS:
                if value is None and i + 1 < len(args):
                    i += 1
                    value = str(args[i])
                if value is not None:
                    out += [flag, shlex.quote(value)]
            i += 1
        return out, True
    return [], False


def join_storage():
    """Read the current setting; a failed read must never pick a layout."""
    try:
        value = kget("/apis/longhorn.io/v1beta2/namespaces/longhorn-system/settings/default-data-path").get("value")
    except Exception:
        value = None
    return {"storage_path": value if isinstance(value, str) else None,
            "storage_supported": value in ("/mnt/longhorn-os", "/var/lib/longhorn"),
            "installer_url": f"https://raw.githubusercontent.com/homestead-lab/homestead/v{VERSION}/scripts/install.sh"}


def join_guide():
    """How to add a machine to a k3s or RKE2 cluster: the command, the server
    address, and where the token is - Homestead cannot read it."""
    p = detect()
    server = p["control_plane"][0] if p["control_plane"] else ""
    if p["distribution"] == "k3s":
        shared, known = shared_server_args(_items("/api/v1/nodes"))
        server_join = (f"curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=\"v{p['version']}\" "
                       f"K3S_TOKEN=<token> sh -s - server --server https://{server or '<server>'}:6443"
                       + "".join(f" {a}" for a in shared))
        return {**join_storage(), "distribution": "k3s", "server": server, "token_file": "/var/lib/rancher/k3s/server/node-token",
                "version": p["version"],
                "agent": (f"curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=\"v{p['version']}\" "
                          f"K3S_URL=https://{server or '<server>'}:6443 K3S_TOKEN=<token> sh -"),
                "server_join": server_join,
                # A server holding an etcd vote and nothing else (homestead_roles).
                "tiebreaker": server_join + f" --node-taint {ROLES.KEY}=true:NoSchedule --node-label {ROLES.KEY}=true",
                "shared_settings": shared, "settings_known": known, "shared_flags": list(SHARED_FLAGS),
                # The installer's checks for a small server, run before it joins.
                "check": ("curl -sfL https://raw.githubusercontent.com/homestead-lab/homestead/main/scripts/install.sh"
                          " | sudo HS_ROLE=tiebreaker sh -s -- --check"),
                "longhorn": "sudo apt-get install -y open-iscsi nfs-common   # or: sudo dnf install -y iscsi-initiator-utils nfs-utils"}
    if p["distribution"] == "rke2":
        return {**join_storage(), "distribution": "rke2", "server": server, "token_file": "/var/lib/rancher/rke2/server/node-token",
                "version": p["version"],
                "config": f"server: https://{server or '<server>'}:9345\ntoken: <token>",
                "agent": f"curl -sfL https://get.rke2.io | INSTALL_RKE2_TYPE=agent INSTALL_RKE2_VERSION=\"v{p['version']}\" sh -\n"
                         "sudo mkdir -p /etc/rancher/rke2 && sudo nano /etc/rancher/rke2/config.yaml\n"
                         "sudo systemctl enable --now rke2-agent",
                "longhorn": "sudo apt-get install -y open-iscsi nfs-common   # or: sudo dnf install -y iscsi-initiator-utils nfs-utils"}
    return {"distribution": p["distribution"], "server": server}


# How a Service asks for its address. kube-vip - Harvester's load balancer -
# reads kube-vip.io/loadbalancerIPs, and that is all a Service gets unless
# MetalLB is what this cluster actually runs: then MetalLB's own annotations,
# with the sharing key it needs before two Services may share an address.
# Never both kinds on one cluster: two controllers claiming the same Services
# is how a cluster loses its addresses.
# Not guessed when the cluster could not be read: detect() then raises, and
# the Service is not written for a load balancer that may not be there.
def vip_annotations(vip):
    if not vip:
        return {}
    p = detect()
    if p.get("load_balancer") == "metallb":
        return {"metallb.universe.tf/loadBalancerIPs": vip, "metallb.universe.tf/allow-shared-ip": "homestead"}
    annotations = {"kube-vip.io/loadbalancerIPs": vip}
    if p.get("vip_shared_lease"):
        annotations["kube-vip.io/leaseName"] = "homestead-vip-" + vip.replace(".", "-").replace(":", "-")
    return annotations


def vip_spec(vip):
    """What a Service's spec needs for its VIP: kube-vip's class, where
    kube-vip takes only that class. k3s's ServiceLB leaves a Service with a
    class alone, so the two never claim the same one - which is why a class
    that could not be read is an error here, not "no class"."""
    if not vip:
        return {}
    cls = detect().get("vip_class") or ""
    return {"loadBalancerClass": cls} if cls else {}


def metallb_pools():
    """MetalLB's address pools, in the shape Harvester's IP pools are read in."""
    pools = []
    for item in _items("/apis/metallb.io/v1beta1/ipaddresspools"):
        ranges = []
        for entry in (item.get("spec") or {}).get("addresses") or []:
            entry = str(entry)
            if "-" in entry:
                start, end = [part.strip() for part in entry.split("-", 1)]
                ranges.append({"rangeStart": start, "rangeEnd": end})
            else:
                ranges.append({"subnet": entry})
        pools.append({"metadata": {"name": item["metadata"]["name"], "labels": {}},
                      "spec": {"description": "MetalLB address pool", "ranges": ranges},
                      "status": {"conditions": [{"type": "Ready", "status": "True"}]}})
    return pools


class _NotChecked(Exception):
    """Check now gave up on a read another caller holds: what it was given is
    from before, and is not kept as a check (homestead_forced keeps no error)."""
    def __init__(self, value):
        super().__init__("the platform was not read in time")
        self.value = value


def _checked(olds, value):
    """value, from a check that read the cluster; _NotChecked when the check
    gave up and was given what was known before (olds: DEADLINE.olds() before)."""
    if DEADLINE.olds() > olds:
        raise _NotChecked(value)
    return value


def _platform_route(request):
    if (request.query.get("force") or [""])[0] == "1":
        olds = DEADLINE.olds()
        try:
            # The count is read before detect() runs: arguments go left to right.
            return FORCED.run("platform", lambda: _checked(DEADLINE.olds(), detect(force=True)))
        except _NotChecked as old:
            if DEADLINE.olds() == olds:
                DEADLINE.note_old()     # a caller that shared the check that gave up
            return old.value
    return detect()


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("GET", "/api/platform/join"): ("viewer", lambda request: join_guide()),
    ("GET", "/api/platform"): ("viewer", lambda request: _platform_route(request)),
}
