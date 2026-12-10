"""Install and verify one platform candidate inside the disposable Ubuntu guest."""
import base64
import gzip
import json
import pathlib
import re
import subprocess
import sys

import validation_checks as checks

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "server"))
import homestead_macvtap as MACVTAP
import homestead_validation_parts as PARTS

PINS = {"k3s": "HS_DIST=k3s HS_K8S_VERSION", "rke2": "HS_DIST=rke2 HS_K8S_VERSION",
        "kubevirt": "HS_KUBEVIRT_VERSION", "longhorn": "HS_LONGHORN_VERSION", "cdi": "HS_CDI_VERSION",
        "kube-vip": "HS_KUBEVIP_VERSION", "multus": "HS_MULTUS_VERSION"}


def selection(value):
    part, sep, version = value.partition("=")
    pattern = {"k3s": r"v\d+\.\d+\.\d+\+k3s\d+", "rke2": r"v\d+\.\d+\.\d+\+rke2r\d+"}.get(
        part, r"v?\d+\.\d+\.\d+" if part in PARTS.CHART_INDEX else r"v\d+\.\d+\.\d+")
    if not sep or part not in PARTS.NAMES or not re.fullmatch(pattern, version):
        raise ValueError("expected a supported platform component and stable release as part=version")
    return part, version


def pin(value):
    part, version = selection(value)
    # macvtap is an optional Add-on installed after KubeVirt and Multus.
    return f"{PINS[part]}={version}" if part in PINS else ""


def _helm_version(guest, part):
    items = json.loads(guest.kubectl(f"-n kube-system get secret -l owner=helm,name={part},status=deployed -o json"))["items"]
    if len(items) != 1:
        return ""
    packed = base64.b64decode(base64.b64decode(items[0]["data"]["release"]))
    release = json.loads(gzip.decompress(packed))
    chart = release["chart"]["metadata"]
    if release["name"] == part and release["info"]["status"] == "deployed" and chart["name"] == PARTS.CHART_INDEX[part][1]:
        return chart["version"]
    return ""


def observed(guest, part):
    if part in PARTS.CHART_INDEX:
        return _helm_version(guest, part)
    if part in PARTS.DISTRIBUTIONS:
        node, = json.loads(guest.kubectl("get nodes -o json"))["items"]
        return node["status"]["nodeInfo"]["kubeletVersion"]
    if part == "macvtap":
        ds = json.loads(guest.kubectl("-n kube-system get ds macvtap-cni -o json"))
        if ds["status"].get("numberReady") != 1:
            return ""
        image = next(c["image"] for c in ds["spec"]["template"]["spec"]["containers"] if c["name"] == "macvtap-cni")
        return image.removeprefix(MACVTAP.IMAGE + ":")
    if part == "longhorn":
        return json.loads(guest.kubectl("-n longhorn-system get settings.longhorn.io current-longhorn-version -o json"))["value"]
    kind, field = {"kubevirt": ("kubevirts.kubevirt.io", "observedKubeVirtVersion"),
                   "cdi": ("cdis.cdi.kubevirt.io", "observedVersion")}[part]
    cr, = json.loads(guest.kubectl(f"get {kind} -A -o json"))["items"]
    return cr.get("status", {}).get(field, "") if cr.get("status", {}).get("phase") == "Deployed" else ""


def inventory(guest):
    """Positive observations from this guest, with no inferred version for an absent add-on."""
    result = {}
    distro = "rke2" if guest.rke2 else "k3s"
    for part in PARTS.NAMES:
        if part in PARTS.DISTRIBUTIONS and part != distro:
            continue
        try:
            version = observed(guest, part)
        except (RuntimeError, ValueError, TypeError, KeyError, StopIteration, subprocess.TimeoutExpired):
            continue
        if version:
            result[part] = version
    return result


def identify(guest, selection_value):
    part, wanted = selection(selection_value)
    if part == "macvtap":
        guest.ssh("sudo modprobe macvtap")
        guest.kubectl("apply -f - <<'MANIFEST'\n" + MACVTAP.manifests("k3s", wanted) + "\nMANIFEST")
    def current():
        try:
            got = observed(guest, part)
        except (KeyError, TypeError, ValueError, StopIteration) as error:
            return f"{part} not ready: {error}"
        return True if got == wanted else f"{part}: observed {got or 'not ready'}, expected {wanted}"
    guest.wait(f"{part} running at {wanted}", current, 900)
    return {"part": part, "observed_version": wanted}


def _pod(guest, name, command, network=None, resource=None):
    container = {"name": "check", "image": "busybox:1.36", "command": ["sh", "-ec", command]}
    if resource:
        container["resources"] = {"limits": {resource: "1"}}
    metadata = {"name": name, "labels": {"app": name}}
    if network:
        metadata["annotations"] = {"k8s.v1.cni.cncf.io/networks": network}
    checks.resource(guest, {"apiVersion": "v1", "kind": "Pod", "metadata": metadata,
                            "spec": {"restartPolicy": "Never", "containers": [container]}})


def _network(guest, name, config, resource=None):
    metadata = {"name": name}
    if resource:
        metadata["annotations"] = {"k8s.v1.cni.cncf.io/resourceName": resource}
    checks.resource(guest, {"apiVersion": "k8s.cni.cncf.io/v1", "kind": "NetworkAttachmentDefinition",
                            "metadata": metadata, "spec": {"config": json.dumps(config)}})


def network_check(guest, part):
    if part == "multus":
        name = "smoke-secondary"
        _network(guest, name, {"cniVersion": "0.3.1", "type": "bridge", "bridge": "br-validation",
                               "ipam": {"type": "host-local", "subnet": "198.18.0.0/24"}})
        _pod(guest, "smoke-net-one", "sleep 1800", name)
        guest.kubectl("wait pod/smoke-net-one --for=condition=Ready --timeout=300s")
        target = guest.kubectl("exec smoke-net-one -- ip -4 -o addr show dev net1").strip()
        address = re.search(r"\binet (198\.18\.0\.\d+)/24\b", target)
        if not address:
            raise ValueError("secondary interface did not get a validation subnet address")
        _pod(guest, "smoke-net-two", "ping -I net1 -c 3 -W 5 " + address[1], name)
        checks.wait_for(guest, "pod/smoke-net-two", "status.phase", "Succeeded")
    elif part == "kube-vip":
        # A spare address in QEMU user networking's private 10.0.2.0/24 subnet.
        vip = "10.0.2.240"
        _pod(guest, "vip-echo", "echo candidate-vip > /tmp/index.html; httpd -f -p 8080 -h /tmp")
        checks.resource(guest, {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "candidate-vip",
                        "annotations": {"kube-vip.io/loadbalancerIPs": vip}},
                        "spec": {"type": "LoadBalancer", "loadBalancerClass": "kube-vip.io/kube-vip-class",
                                 "selector": {"app": "vip-echo"}, "ports": [{"port": 8080, "targetPort": 8080}]}})
        def reachable():
            output = guest.ssh("ip -4 -o addr show | grep -F ' 10.0.2.240/' >/dev/null && "
                               "curl --max-time 5 -fsS http://10.0.2.240:8080", check=False)
            return output.strip() == "candidate-vip"
        guest.wait("kube-vip advertising and serving the guest's test address", reachable, 300)
    elif part == "macvtap":
        nic = guest.ssh("ip -j route show default").strip()
        resource = MACVTAP.resource(json.loads(nic)[0]["dev"])
        _network(guest, "smoke-macvtap", MACVTAP.nad_config("smoke-macvtap"), resource)
        _pod(guest, "macvtap-client", "test -c /dev/tap$(cat /sys/class/net/net1/ifindex)", "smoke-macvtap", resource)
        checks.wait_for(guest, "pod/macvtap-client", "status.phase", "Succeeded")
    else:
        raise ValueError(f"no networking probe for {part}")
