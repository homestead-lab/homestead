"""Where a VM's disk image may be downloaded from, for anyone but an admin.

The cluster downloads the image itself - CDI's importer, in a pod in the VM's
namespace, or Harvester's download - and what it fetches becomes a disk the
person can read through the VM. So an image address given by anyone but an
admin must lead to the internet or the home LAN (people keep images on a NAS),
never into the cluster:
- not this host, a link-local, multicast, unspecified, reserved or cloud
  metadata address (the rules webhooks follow, homestead_outage);
- not the cluster's Service or pod ranges, the API server's addresses or the
  nodes' own addresses, all read from the cluster;
- not a name under .svc or the cluster's DNS domain, nor a name the VM's own
  namespace would turn into one of its Services (CDI's importer runs in that
  namespace, and its DNS search path starts there; Harvester's download runs
  in Harvester's own namespace).
When a range cannot be found, an address on a private network is refused, and
when the cluster cannot be read at all, every address is: Homestead does not
guess. Admins, catalogue images and Harvester's own images are not checked.

The name is resolved here, once, with a short time limit. Not covered: CDI's
importer and Harvester's download follow HTTP redirects, so an image server
can send them elsewhere, and the name may point elsewhere by the time they
fetch it.
"""
import ipaddress
import json
import threading
import urllib.error
import urllib.parse

import homestead_host_access as HOSTACCESS
import homestead_kube as KUBE
import homestead_outage as OUTAGE

TIMEOUT = 3.0           # seconds for each name lookup
RESOLV = "/etc/resolv.conf"
NODE_ARGS = ("k3s.io/node-args", "rke2.io/node-args")
SERVICE_CIDRS = "/apis/networking.k8s.io/v1/servicecidrs"


def require(url, namespace):
    """Refuse an image address anyone but an admin may not give a VM in namespace.
    A malformed address is left to the caller, which says what one looks like."""
    url = str(url or "").strip()
    parsed = urllib.parse.urlparse(url)
    if HOSTACCESS.role() in (None, "admin") or parsed.scheme not in ("http", "https") or not parsed.hostname:
        return
    host = parsed.hostname.rstrip(".").lower()
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        raise ValueError(f"the image address for {host} has a port that is not a number") from None
    domain = _cluster_domain()
    if host.endswith(".svc") or ".svc." in host or (domain and (host == domain or host.endswith("." + domain))):
        raise _inside(host, "a name inside the cluster")
    literal = _address(host)
    if literal is not None:
        found = [str(literal)]
    else:
        if not domain:
            raise HOSTACCESS.Refused(f"Homestead could not read the cluster's DNS domain, so it cannot tell where {host} "
                                     "leads from inside the cluster: give the image server's IP address, or ask an admin")
        if _lookup(f"{host}.{namespace}.svc.{domain}", port, missing_ok=True):
            raise _inside(host, f"a Service in {namespace}")
        found = _lookup(host, port)
    kinds = {OUTAGE._kind(ip) for ip in found}
    if "never" in kinds:
        raise HOSTACCESS.Refused(f"{host} is this host, a link-local or a cloud metadata address: "
                                 "only an admin can give a VM an image address like that")
    known = _cluster_addresses()
    for ip in map(_address, found):
        if str(ip) in known["hosts"]:
            raise _inside(host, "a node's or the API server's address")
        if any(ip in net for net in known["networks"] if net.version == ip.version):
            raise _inside(host, "in the cluster's Service or pod addresses")
    if known["unknown"] and any(not _address(ip).is_global for ip in found):
        raise HOSTACCESS.Refused(f"Homestead could not find the cluster's {' or '.join(known['unknown'])}, so it cannot "
                                 f"tell whether {host} is inside the cluster: only an admin can give that image address")


def _inside(host, what):
    return HOSTACCESS.Refused(f"{host} is {what}: only an admin can give a VM an image address inside the cluster")


def _address(value):
    """The IP address value is, or None. An IPv4 address written as IPv6 -
    IPv4-mapped, 6to4 or NAT64, as homestead_outage._kind reads them - is its
    IPv4 address, so the range and node checks see what it leads to."""
    try:
        ip = ipaddress.ip_address(str(value).split("%")[0])
    except ValueError:
        return None
    if ip.version == 6:
        if ip.ipv4_mapped:
            return ip.ipv4_mapped
        if ip.sixtofour:
            return ip.sixtofour
        if ip in OUTAGE.NAT64:
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip


def _lookup(name, port, missing_ok=False):
    """Every address name has, within TIMEOUT. A name not found is a clear
    ValueError, or [] when missing_ok."""
    box = {}

    def run():
        try:
            box["found"] = OUTAGE._resolve(name, port)
        except (OSError, UnicodeError) as error:
            box["error"] = error

    worker = threading.Thread(target=run, name="image-address-lookup", daemon=True)
    worker.start()
    worker.join(TIMEOUT)
    if worker.is_alive():
        raise ValueError(f"looking up {name} took longer than {TIMEOUT:g} s. Check the image address, "
                         "or give the image server's IP address")
    if box.get("found"):
        return list(box["found"])
    if missing_ok:
        return []
    raise ValueError(f"{name} could not be found. Check the image address, or give the image server's IP address")


def _cluster_domain():
    """The cluster's DNS domain, from this pod's search path (<ns>.svc.<domain>), or None."""
    try:
        with open(RESOLV, encoding="utf-8") as file:
            lines = file.read().splitlines()
    except OSError:
        return None
    for line in lines:
        parts = line.split()
        if parts[:1] == ["search"]:
            for entry in parts[1:]:
                if entry.startswith("svc.") and len(entry) > 4:
                    return entry[4:].rstrip(".").lower()
    return None


def _flag(nodes, flag):
    """The networks a k3s or RKE2 server was started with for flag, from its node-args annotation."""
    networks = []
    for node in nodes:
        annotations = (node.get("metadata") or {}).get("annotations") or {}
        for key in NODE_ARGS:
            try:
                args = json.loads(annotations.get(key) or "[]")
            except ValueError:
                continue
            for i, arg in enumerate(args if isinstance(args, list) else []):
                arg = str(arg)
                value = arg.split("=", 1)[1] if arg.startswith(flag + "=") else (
                    str(args[i + 1]) if arg == flag and i + 1 < len(args) else None)
                for cidr in (value or "").split(","):
                    if cidr.strip():
                        networks.append(ipaddress.ip_network(cidr.strip(), strict=False))
    return networks


def _cluster_addresses():
    """{"networks", "hosts", "unknown"}: the cluster's Service and pod ranges,
    the nodes' and the API server's addresses, and which ranges could not be
    found. Refused when the cluster cannot be read."""
    try:
        nodes = KUBE.kget("/api/v1/nodes").get("items") or []
        try:
            services = [ipaddress.ip_network(cidr, strict=False)
                        for item in KUBE.kget(SERVICE_CIDRS).get("items") or []
                        for cidr in (item.get("spec") or {}).get("cidrs") or []]
        except urllib.error.HTTPError as error:
            if error.code not in (403, 404):
                raise
            services = []       # no ServiceCIDR objects on this version: the server's flag, if any
        services = services or _flag(nodes, "--service-cidr")
        pods = [ipaddress.ip_network(cidr, strict=False) for node in nodes
                for cidr in (node.get("spec") or {}).get("podCIDRs") or []] + _flag(nodes, "--cluster-cidr")
        hosts = {str(_address(a.get("address"))) for node in nodes
                 for a in (node.get("status") or {}).get("addresses") or [] if _address(a.get("address"))}
        endpoints = KUBE.get_optional("/api/v1/namespaces/default/endpoints/kubernetes") or {}
        hosts |= {str(_address(a.get("ip"))) for subset in endpoints.get("subsets") or []
                  for a in subset.get("addresses") or [] if _address(a.get("ip"))}
        service = KUBE.get_optional("/api/v1/namespaces/default/services/kubernetes") or {}
        hosts |= {str(_address(ip)) for ip in (service.get("spec") or {}).get("clusterIPs") or [] if _address(ip)}
    except Exception:
        raise HOSTACCESS.Refused("Homestead could not read the cluster's own addresses to check this image address: "
                                 "only an admin can give it now") from None
    unknown = [what for what, found in (("Service range", services), ("pod range", pods)) if not found]
    return {"networks": services + pods, "hosts": hosts, "unknown": unknown}
