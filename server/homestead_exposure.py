"""Who can reach what: every path from outside the cluster into each app that
Homestead can see, how it knows, and the firewall rules that select the app.

build() works it out from the Kubernetes objects it is given: Deployments,
StatefulSets, DaemonSets, VMs, Services, Ingresses and NetworkPolicies. A path
is only what one of those objects says; nothing is probed.

REACH (a path's kind to how far it reaches) and group_for() are the one place
reach is decided; the page shows the group it is sent. An app with no LAN or
internet path is:
- "unknown" when a source that could hold such a path was not read: Services,
  Ingresses or any app kind (UNSURE_SOURCES);
- else "tunnel" when a tunnel connector runs in the cluster (scaled to 0 or
  not, its routes read or not): no path from the LAN was found, and the
  tunnel may publish the app;
- else "cluster": no outside path found in what Homestead reads.
Every read that failed is named in the answer's "unread"; nothing is inferred
from a read that failed.
"""
import json

import homestead_dependencies as DEPS
import homestead_firewall as FIREWALL
import homestead_lan as LAN

OBJECT_KINDS = ("deployments", "statefulsets", "daemonsets", "virtualmachines", "services", "ingresses", "networkpolicies")
APP_KINDS = {"deployments": "Deployment", "statefulsets": "StatefulSet", "daemonsets": "DaemonSet",
             "virtualmachines": "VirtualMachine"}
REACH = {"tunnel": "internet", "load_balancer": "lan", "external_ip": "lan", "node_port": "lan", "host_port": "lan",
         "host_network": "lan", "lan_address": "lan", "lan_network": "lan", "ingress": "lan",
         "cluster_address": "cluster"}
GROUPS = ("internet", "lan", "unknown", "tunnel", "cluster")
REACH_ORDER = ("internet", "lan", "cluster")
# A failed read of these can hide a path in: apps with no path found are then
# "unknown", not "cluster". An app kind not read hides its own apps, their host
# ports and host network, and any tunnel connector of that kind. (VMs absent
# because KubeVirt is not installed are no failed read.)
UNSURE_SOURCES = {"services", "ingresses", "deployments", "statefulsets", "daemonsets", "virtualmachines"}
UNREAD_SOURCES = OBJECT_KINDS
# Tunnel connectors, found by the last part of their image's name (any
# registry or mirror): the name itself, or the name and "-" (a build of it),
# but not an exporter that only reports on one.
TUNNEL_NAMES = ("cloudflared", "tailscale", "ngrok", "newt")
# The app kinds whose containers are looked at for one (a VM's are not).
CONNECTOR_KINDS = ("Deployment", "StatefulSet", "DaemonSet")
CONNECTOR_STATES = ("not_read", "read", "remote", "no_config", "unread")
FIREWALL_STATES = ("limited", "allows_all", "open", "unread", "unmatched")
ORPHANS = ("", "none", "not_known", "manual")
# The API server's own Service: its endpoints are the API server, set by it.
API_SERVICE = ("default", "kubernetes")
NETWORKS = "k8s.v1.cni.cncf.io/networks"
VM_LABEL = "vm.kubevirt.io/name"
# A connector's error, as the caller of build() words it, is cut to this.
ERROR_CHARS = 160


def _path(kind, via_kind, via_name, address="", ports=(), host="", path="", network=""):
    return {"kind": kind, "reach": REACH[kind], "address": address or "", "ports": list(ports), "host": host,
            "path": path, "network": network, "signin": "", "via": {"kind": via_kind, "name": via_name}}


def _meta(obj):
    return obj.get("metadata") or {}


def _template(obj):
    return (obj.get("spec") or {}).get("template") or {}


def _stopped(obj, kind):
    """Scaled to 0, or a VM that is not set to run: nothing answers on its
    paths now, though they come back when it starts."""
    spec = obj.get("spec") or {}
    if kind in ("Deployment", "StatefulSet"):
        return spec.get("replicas") == 0
    if kind == "VirtualMachine":
        return spec.get("running") is False or spec.get("runStrategy") == "Halted"
    return False


def apps(objects, system_namespaces, own):
    """One entry per Deployment, StatefulSet, DaemonSet and VM: its kind, place,
    pod labels (a VM adds the stable label KubeVirt puts on its pod, as the
    firewall does) and the object itself, which workload_paths() reads."""
    found = []
    for source, kind in APP_KINDS.items():
        for obj in objects.get(source) or []:
            meta = _meta(obj)
            ns, name = meta.get("namespace", ""), meta.get("name", "")
            labels = dict((_template(obj).get("metadata") or {}).get("labels") or {})
            if kind == "VirtualMachine":
                labels[VM_LABEL] = name
            is_self = kind == "Deployment" and (ns, name) == tuple(own)
            found.append({"kind": kind, "namespace": ns, "name": name, "labels": labels, "object": obj,
                          "system": ns in system_namespaces and not is_self, "self": is_self, "stopped": _stopped(obj, kind)})
    return found


def _ports(spec_ports, field):
    out = []
    for port in spec_ports or []:
        number = port.get(field)
        if number:
            out.append(f"{number}/{(port.get('protocol') or 'TCP').upper()}")
    return out


def service_paths(service):
    """The paths a Service gives the apps it selects. Only a NodePort Service
    lists node ports: those a LoadBalancer Service gets on the side are not a
    path of their own. A load balancer with no address yet is still a LAN
    path, with no address. ExternalName points out of the cluster: none."""
    meta, spec, status = _meta(service), service.get("spec") or {}, service.get("status") or {}
    via = f"{meta.get('namespace', '')}/{meta.get('name', '')}"
    kind = spec.get("type") or "ClusterIP"
    ports = _ports(spec.get("ports"), "port")
    paths = []
    if kind == "ExternalName":
        return paths
    if kind == "LoadBalancer":
        addresses = [row.get("ip") or row.get("hostname") for row in
                     ((status.get("loadBalancer") or {}).get("ingress") or []) if row.get("ip") or row.get("hostname")]
        paths += [_path("load_balancer", "Service", via, address, ports) for address in (addresses or [""])]
    if kind == "NodePort":
        paths.append(_path("node_port", "Service", via, "", _ports(spec.get("ports"), "nodePort")))
    paths += [_path("external_ip", "Service", via, address, ports) for address in spec.get("externalIPs") or []]
    if not paths:
        cluster_ip = spec.get("clusterIP")
        paths.append(_path("cluster_address", "Service", via, "" if cluster_ip in (None, "None") else cluster_ip, ports))
    return paths


def _networks(value, namespace):
    """The networks a pod's Multus annotation names: the JSON list Homestead
    writes, or the short "name@interface, ns/name" form."""
    try:
        listed = json.loads(value)
    except ValueError:
        listed = None
    if isinstance(listed, list):
        return [f"{row.get('namespace') or namespace}/{row.get('name')}" for row in listed
                if isinstance(row, dict) and row.get("name")]
    names = []
    for part in str(value).split(","):
        part = part.strip().split("@", 1)[0]
        if part:
            names.append(part if "/" in part else f"{namespace}/{part}")
    return names


def workload_paths(app):
    """The paths an app's own settings give it: the host network, host ports,
    Homestead's LAN address or an extra (Multus) network card."""
    obj, via = app["object"], f"{app['namespace']}/{app['name']}"
    template = _template(obj)
    pod = template.get("spec") or {}
    paths = []
    if app["kind"] != "VirtualMachine":
        ports = sorted(DEPS.host_ports(pod), key=lambda p: (p[0], p[2], p[1]))
        if pod.get("hostNetwork"):
            paths.append(_path("host_network", "App", via, "", [f"{n}/{proto}" for _, proto, n in ports]))
        else:
            for address in dict.fromkeys(ip for ip, _, _ in ports):
                paths.append(_path("host_port", "App", via, "" if address in ("0.0.0.0", "::") else address,
                                   [f"{n}/{proto}" for ip, proto, n in ports if ip == address]))
    lan = LAN.read(obj)
    if isinstance(lan, dict) and lan.get("address"):
        paths.append(_path("lan_address", "App", via, lan.get("address", ""), network=lan.get("network") or ""))
        return paths
    networks = []
    annotation = ((template.get("metadata") or {}).get("annotations") or {}).get(NETWORKS)
    if annotation:
        networks += _networks(annotation, app["namespace"])
    vm_networks = (pod.get("networks") or []) if app["kind"] == "VirtualMachine" else []
    for network in vm_networks:
        name = (network.get("multus") or {}).get("networkName")
        if name:
            networks.append(name if "/" in name else f"{app['namespace']}/{name}")
    paths += [_path("lan_network", "App", via, network=name) for name in dict.fromkeys(networks)]
    return paths


def _image_name(image):
    """The last part of an image's name, without registry, tag or digest:
    ghcr.io/example/cloudflared:2025.1 is cloudflared."""
    return image.split("@", 1)[0].rsplit("/", 1)[-1].split(":", 1)[0].lower()


def _is_tunnel(tunnel, name):
    return name == tunnel or (name.startswith(tunnel + "-") and not name.endswith("-exporter"))


def connectors_in(objects):
    """Tunnel connectors, found by their image's name (TUNNEL_NAMES), so a
    mirror or a build of cloudflared counts too."""
    found = []
    for source, kind in APP_KINDS.items():
        if kind not in CONNECTOR_KINDS:
            continue
        for obj in objects.get(source) or []:
            pod = _template(obj).get("spec") or {}
            names = [_image_name(c.get("image") or "") for c in (pod.get("containers") or []) + (pod.get("initContainers") or [])]
            tunnel = next((t for t in TUNNEL_NAMES if any(_is_tunnel(t, name) for name in names)), "")
            if tunnel:
                meta = _meta(obj)
                found.append({"namespace": meta.get("namespace", ""), "name": meta.get("name", ""), "kind": kind,
                              "tunnel": tunnel, "state": "not_read", "routes": 0, "error": ""})
    return sorted(found, key=lambda c: (c["namespace"], c["name"], c["kind"]))


def group_for(paths, unsure, tunnel=False):
    """The app's group: its farthest path; with none beyond the cluster,
    "unknown" when a source that could hold one was not read (unsure), else
    "tunnel" when a tunnel connector runs in the cluster, else "cluster"."""
    reaches = {p["reach"] for p in paths}
    if "internet" in reaches:
        return "internet"
    if "lan" in reaches:
        return "lan"
    return "unknown" if unsure else "tunnel" if tunnel else "cluster"


def _selects(selector, namespace, app):
    return bool(selector) and app["namespace"] == namespace and all(
        app["labels"].get(key) == value for key, value in selector.items())


def _ingress_paths(ingress):
    """(service name, path) for each rule path and the default backend."""
    meta, spec, status = _meta(ingress), ingress.get("spec") or {}, ingress.get("status") or {}
    via = f"{meta.get('namespace', '')}/{meta.get('name', '')}"
    lb = (status.get("loadBalancer") or {}).get("ingress") or []
    address = next((row.get("ip") or row.get("hostname") for row in lb if row.get("ip") or row.get("hostname")), "")
    found = []
    for rule in spec.get("rules") or []:
        for item in (rule.get("http") or {}).get("paths") or []:
            service = ((item.get("backend") or {}).get("service") or {}).get("name")
            if service:
                found.append((service, _path("ingress", "Ingress", via, address, host=rule.get("host") or "*",
                                             path=item.get("path") or "")))
    default = ((spec.get("defaultBackend") or {}).get("service") or {}).get("name")
    if default:
        found.append((default, _path("ingress", "Ingress", via, address, host="*")))
    return found


_EVERY_ADDRESS = {"0.0.0.0/0", "::/0"}


def _allows_all(policy):
    """An inbound rule with no port limit whose sources are everything: no
    "from", or an address block of every address with no exceptions."""
    for rule in (policy.get("spec") or {}).get("ingress") or []:
        if rule.get("ports"):
            continue
        peers = rule.get("from") or []
        if not peers or any((peer.get("ipBlock") or {}).get("cidr") in _EVERY_ADDRESS
                            and not (peer.get("ipBlock") or {}).get("except") for peer in peers):
            return True
    return False


def _limits_inbound(policy):
    spec = policy.get("spec") or {}
    types = spec.get("policyTypes")
    return "Ingress" in types if types else "ingress" in spec


def firewall_for(app, policies, unread):
    """The NetworkPolicies in the app's namespace that select it and limit
    inbound traffic. "allows_all" when one of them lets every connection in:
    policies add up, so that one decides. "unmatched" when one may select it
    and Homestead cannot tell: a selector operator it does not know, or a
    Service row, whose pods can carry more labels than its selector names. A
    Service with no selector may have no pods at all (its endpoints are set by
    hand): policies select pods, so it is never "limited", only "unmatched"
    when its namespace has an inbound policy. "allowing" names the policies
    that let everything in. Paths on the host network or a LAN network card
    are outside every policy (as the firewall says)."""
    kinds = {p["kind"] for p in app["paths"]}
    not_covered = (["host_network"] if "host_network" in kinds else []) + (
        ["lan"] if kinds & {"lan_address", "lan_network"} else [])
    if unread:
        return {"state": "unread", "policies": [], "allowing": [], "not_covered": not_covered}
    if app.get("orphan") == "manual":
        inbound = any(_meta(p).get("namespace", "") == app["namespace"] and _limits_inbound(p) for p in policies)
        return {"state": "unmatched" if inbound else "open", "policies": [], "allowing": [], "not_covered": not_covered}
    limited, unsure, allowing = [], False, []
    for policy in policies:
        meta = _meta(policy)
        if meta.get("namespace", "") != app["namespace"] or not _limits_inbound(policy):
            continue
        selector = (policy.get("spec") or {}).get("podSelector") or {}
        try:
            selected = FIREWALL.matches(selector, app["labels"])
        except ValueError:
            unsure = True
            continue
        if app["kind"] == "Service":
            proven = selected and not any(e.get("operator") in ("NotIn", "DoesNotExist")
                                          for e in selector.get("matchExpressions") or [])
            unsure = unsure or not proven
            selected = proven
        if selected:
            name = f"{meta.get('namespace', '')}/{meta.get('name', '')}"
            limited.append(name)
            if _allows_all(policy):
                allowing.append(name)
    state = "allows_all" if allowing else "limited" if limited else "unmatched" if unsure else "open"
    return {"state": state, "policies": sorted(limited), "allowing": sorted(allowing), "not_covered": not_covered}


def _sort_paths(paths):
    return sorted(paths, key=lambda p: (REACH_ORDER.index(p["reach"]), p["kind"], p["address"], p["host"], p["path"]))


def build(objects, unread, *, tunnels=None, system_namespaces, own):
    """The answer of GET /api/network/exposure, from the lists read (objects,
    keyed by OBJECT_KINDS) and the reads that failed (unread: {"source",
    "error"}). tunnels maps a connector's (namespace, name, kind) to what was
    read of its routes ({"state", "routes", "error"}); a connector it does not
    name is not read."""
    unread = [{"source": u["source"], "error": str(u.get("error") or "")} for u in unread]
    failed = {u["source"] for u in unread}
    rows = apps(objects, set(system_namespaces), own)
    for app in rows:
        app["paths"] = workload_paths(app)
    services = {}
    orphan = "not_known" if failed & set(APP_KINDS) else "none"
    for service in objects.get("services") or []:
        meta, spec = _meta(service), service.get("spec") or {}
        if (spec.get("type") or "ClusterIP") == "ExternalName":
            continue
        ns, name = meta.get("namespace", ""), meta.get("name", "")
        targets = [app for app in rows if _selects(spec.get("selector") or {}, ns, app)]
        if not targets:
            # No selector: its endpoints are set by hand or by something else.
            targets = [{"kind": "Service", "namespace": ns, "name": name, "labels": dict(spec.get("selector") or {}),
                        "object": service, "system": ns in system_namespaces or (ns, name) == API_SERVICE,
                        "self": False, "stopped": False,
                        "orphan": orphan if spec.get("selector") else "manual", "paths": []}]
            rows.append(targets[0])
        for app in targets:
            app["paths"] += service_paths(service)
        services[(ns, name)] = targets
    for ingress in objects.get("ingresses") or []:
        ns = _meta(ingress).get("namespace", "")
        for service, path in _ingress_paths(ingress):
            for app in services.get((ns, service), []):
                app["paths"].append(dict(path))
    connectors = connectors_in(objects)
    for connector in connectors:
        given = (tunnels or {}).get((connector["namespace"], connector["name"], connector["kind"]))
        if given:
            connector.update(state=given.get("state", "not_read"), routes=len(given.get("routes") or []),
                             error=str(given.get("error") or "")[:ERROR_CHARS])
    policies = objects.get("networkpolicies") or []
    # Decided once for every app: what may hide a path, and whether a tunnel runs.
    unsure, tunnel = bool(UNSURE_SOURCES & failed), bool(connectors)
    answer = []
    for app in rows:
        paths = _sort_paths(app["paths"])
        answer.append({"kind": app["kind"], "namespace": app["namespace"], "name": app["name"],
                       "system": app["system"], "self": app["self"], "stopped": app["stopped"], "orphan": app.get("orphan", ""),
                       "group": group_for(paths, unsure, tunnel), "paths": paths,
                       "firewall": firewall_for(dict(app, paths=paths), policies, "networkpolicies" in failed)})
    answer.sort(key=lambda r: (GROUPS.index(r["group"]), r["namespace"], r["name"], r["kind"]))
    return {"apps": answer, "unread": unread, "connectors": connectors, "unmatched_routes": []}
