"""What rides a host's interface through Homestead's own LAN networks: the
VMs (macvtap) and apps (macvlan) whose second network card sits
directly on it (#1703).

The kernel will not put an interface that carries macvtap or macvlan devices
into a bond or a bridge ("Device or resource busy"). networkd then leaves
the host's address off it, so a bond or bridge change over it cuts the host,
or the VMs and containers, off the LAN until the change rolls back. Those
devices live in the pods' own network namespaces, where the host's /sys does
not show them, so the bond and bridge reviews ask Homestead's own records
instead: the LAN networks naming the interface, and the pods on the host -
a VM's launcher pod among them - that join one.
"""
import json
import urllib.error

import homestead_exposure as EXPOSURE
import homestead_macvtap as MACVTAP

NADS = "/apis/k8s.cni.cncf.io/v1/network-attachment-definitions"
NETWORKS = "k8s.v1.cni.cncf.io/networks"
VM_LABELS = ("vm.kubevirt.io/name", "kubevirt.io/domain")
SHOWN = 5


# What carrier() says of a macvlan with no master: the plug-in puts it on the
# interface of the host's default route.
DEFAULT_ROUTE = "<default route>"


def carrier(nad):
    """The host interface a LAN network's devices sit on directly, "" for
    none, or DEFAULT_ROUTE. A conflist (made outside Homestead) counts by its
    first plug-in that makes such devices."""
    meta, spec = nad.get("metadata") or {}, nad.get("spec") or {}
    try:
        config = json.loads(spec.get("config") or "{}")
    except ValueError:
        return ""
    if not isinstance(config, dict):
        return ""
    plugins = config.get("plugins") if isinstance(config.get("plugins"), list) else [config]
    for plugin in plugins:
        if not isinstance(plugin, dict):
            continue
        if plugin.get("type") == "macvlan":
            return str(plugin.get("master") or DEFAULT_ROUTE)
        if plugin.get("type") == "bridge":
            # A veth of each pod on it: they keep a bridge netplan does not set up in use.
            return str(plugin.get("bridge") or "")
        if plugin.get("type") == "macvtap":
            resource = str((meta.get("annotations") or {}).get("k8s.v1.cni.cncf.io/resourceName") or "")
            return resource[len(MACVTAP.RESOURCE_PREFIX):] if resource.startswith(MACVTAP.RESOURCE_PREFIX) else ""
    return ""


def _name(pod):
    meta = pod.get("metadata") or {}
    vm = next((meta.get("labels", {}).get(label) for label in VM_LABELS if (meta.get("labels") or {}).get(label)), "")
    return f"VM {meta.get('namespace', '')}/{vm}" if vm else f"app {meta.get('namespace', '')}/{meta.get('name', '')}"


def riders(kget, node, interfaces, default=""):
    """{interface: [what rides it on node]} for each of interfaces that
    carries anything. default: the interface of node's default route, which
    a macvlan with no master sits on ("" when not known). Raises when
    Homestead's records cannot be read; a cluster without LAN networks at all
    (no Multus) has nothing riding."""
    wanted = set(interfaces)
    try:
        nads = kget(NADS).get("items") or []
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return {}
        raise
    on = {}
    for nad in nads:
        iface = carrier(nad)
        iface = (default or "") if iface == DEFAULT_ROUTE else iface
        if iface and iface in wanted:
            meta = nad.get("metadata") or {}
            on[f"{meta.get('namespace', '')}/{meta.get('name', '')}"] = iface
    if not on:
        return {}
    pods = kget(f"/api/v1/pods?fieldSelector=spec.nodeName%3D{node}").get("items") or []
    found = {}
    for pod in pods:
        meta = pod.get("metadata") or {}
        if (pod.get("status") or {}).get("phase") in ("Succeeded", "Failed"):
            continue
        annotation = (meta.get("annotations") or {}).get(NETWORKS)
        if not annotation:
            continue
        for network in EXPOSURE._networks(annotation, meta.get("namespace", "")):
            if network in on:
                names = found.setdefault(on[network], [])
                if _name(pod) not in names:
                    names.append(_name(pod))
    return {iface: sorted(names) for iface, names in found.items()}


def listed(names):
    shown = ", ".join(names[:SHOWN])
    return shown + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else "")


def refusals(kget, node, interfaces, into=None, default=""):
    """Why these interfaces on node cannot go into `into` (the words for it:
    "a bond", "br0"), or, with into None, be deleted and created again; one
    line each, [] when nothing rides them. Records that cannot be read refuse
    too, as the change could cut the host off. default: as riders()."""
    interfaces = [i for i in dict.fromkeys(interfaces) if i]
    if not interfaces:
        return []
    try:
        found = riders(kget, node, interfaces, default)
    except Exception as error:
        return [f"Homestead could not check which VMs and apps on {node} use {', '.join(interfaces)} through a LAN "
                f"network, so it does not change {'them' if len(interfaces) > 1 else 'it'}. The cluster said: {str(error)[:300]}"]
    why = ("The kernel cannot put {iface} in " + into + " while they use it, so they and the host would lose the "
           "network until the change is rolled back." if into else
           "The change deletes {iface} and creates it again, so they would lose their LAN network until they restart.")
    return [f"{iface} carries the LAN network of {listed(found[iface])} on {node}. {why.format(iface=iface)} "
            "Move them to another host or stop them first"
            for iface in interfaces if found.get(iface)]
