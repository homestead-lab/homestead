"""Install and verify one platform candidate inside the disposable Ubuntu guest."""
import base64
import gzip
import json
import pathlib
import re
import shlex
import subprocess
import sys

import validation_checks as checks

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "server"))
import homestead_macvtap as MACVTAP
import homestead_validation_parts as PARTS

ENV_PIN = re.compile(r"(?:HS_DIST=(?:k3s|rke2) )?HS_[A-Z0-9_]+_VERSION")
# Names of the workload checks actually run by the VM harness. A candidate
# without one of these needs its own probe before it can be validated.
# A passing VM or storage test is evidence for the component it exercises.
# Merely reusing a generic readiness check cannot validate a new component.
WORKLOAD_CHECKS = {"homestead": ("k3s", "rke2"), "vm": ("kubevirt",), "console": ("kubevirt",),
                   "volumes": ("longhorn",), "backup-restore": ("longhorn",), "cdi-import": ("cdi",),
                   "unclean-restart": ("k3s", "rke2", "longhorn"), "disk-pressure-restart": ("k3s", "rke2", "longhorn")}


def check_registration(part, spec):
    source = spec.release
    if isinstance(source, tuple):
        if len(source) != 2 or not re.fullmatch(r"https://[^ ]+/index\.yaml", source[0]) or not source[1]:
            raise ValueError(f"{part}: supply the upstream Helm index and chart name")
    elif not isinstance(source, str) or not re.fullmatch(r"[\w.-]+/[\w.-]+", source):
        raise ValueError(f"{part}: supply the upstream release repository")
    if not ENV_PIN.fullmatch(spec.pin) and not callable(INSTALLERS.get(spec.pin)):
        raise ValueError(f"{part}: implement an installer that pins the candidate version")
    if not callable(OBSERVERS.get(spec.observe)):
        raise ValueError(f"{part}: implement a running-version observer")
    if not spec.checks:
        raise ValueError(f"{part}: register a functional workload check")
    for check in spec.checks:
        if check == "platform-network":
            if not callable(NETWORK_PROBES.get(part)):
                raise ValueError(f"{part}: implement its functional network probe")
        elif part not in WORKLOAD_CHECKS.get(check, ()):
            raise ValueError(f"{part}: no functional rehearsal exercises this component for {check!r}")


def selection(value):
    part, sep, version = value.partition("=")
    if not sep or part not in PARTS.REGISTRY or not PARTS.REGISTRY[part].accepts(version):
        raise ValueError("expected a supported platform component and stable release as part=version")
    check_registration(part, PARTS.REGISTRY[part])
    return part, version


def pin(value):
    part, version = selection(value)
    # macvtap is an optional Add-on installed after KubeVirt and Multus.
    option = PARTS.REGISTRY[part].pin
    pins = [] if option in INSTALLERS else [f"{option}={version}"]
    if part in PARTS.NETWORK_PREREQUISITES:
        provider, release = PARTS.NETWORK_PREREQUISITES[part]
        pins.append(f"{PARTS.REGISTRY[provider].pin}={release}")
    return " ".join(pins)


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


def _kubelet_version(guest, part):
    nodes = json.loads(guest.kubectl("get nodes -o json"))["items"]
    versions = {n["status"]["nodeInfo"]["kubeletVersion"] for n in nodes}
    return versions.pop() if len(versions) == 1 else ""


def _macvtap_version(guest, part):
    ds = json.loads(guest.kubectl("-n kube-system get ds macvtap-cni -o json"))
    if not ds["status"].get("numberReady") or ds["status"]["numberReady"] != ds["status"].get("desiredNumberScheduled"):
        return ""
    image = next(c["image"] for c in ds["spec"]["template"]["spec"]["containers"] if c["name"] == "macvtap-cni")
    prefix = MACVTAP.IMAGE + ":"
    return image[len(prefix):] if image.startswith(prefix) else ""


def _longhorn_version(guest, part):
    return json.loads(guest.kubectl("-n longhorn-system get settings.longhorn.io current-longhorn-version -o json"))["value"]


def _operator_version(guest, part):
    kind, field = {"kubevirt": ("kubevirts.kubevirt.io", "observedKubeVirtVersion"),
                   "cdi": ("cdis.cdi.kubevirt.io", "observedVersion")}[part]
    cr, = json.loads(guest.kubectl(f"get {kind} -A -o json"))["items"]
    return cr.get("status", {}).get(field, "") if cr.get("status", {}).get("phase") == "Deployed" else ""


OBSERVERS = {"helm": _helm_version, "kubelet": _kubelet_version, "longhorn": _longhorn_version,
             "macvtap": _macvtap_version, "kubevirt": _operator_version, "cdi": _operator_version}


def observed(guest, part):
    return OBSERVERS[PARTS.REGISTRY[part].observe](guest, part)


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


def pressure_inventory(guest, expected):
    """The pressure guest skips the ordinary workloads, so its add-ons can still be starting."""
    latest = None

    def ready():
        nonlocal latest
        latest = inventory(guest)
        # Only wait for missing observations. A conflicting version or extra
        # component is evidence of a different stack and must reach the caller.
        if not (latest.items() < expected.items()):
            return True
        return "waiting for " + ", ".join(sorted(expected.keys() - latest.keys()))

    try:
        guest.wait("the pressure guest's platform inventory", ready, 300)
    except RuntimeError:
        # Preserve the partial inventory for the comparison and still run the
        # pressure test. Never fill gaps from the ordinary guest.
        if latest is None or not (latest.items() < expected.items()):
            raise
    return latest


def environment(guest, sysctls):
    """Read the running guest, including any workaround the trial asked it to apply."""
    kernel, architecture, os_name = guest.ssh(
        'uname -r && uname -m && . /etc/os-release && printf "%s\\n" "$PRETTY_NAME"').strip().splitlines()
    values = {}
    for setting in sysctls:
        key, _, wanted = setting.partition("=")
        actual = guest.ssh("sysctl -n " + shlex.quote(key)).strip()
        if actual != wanted:
            raise ValueError(f"guest setting {key} differs from the requested workaround")
        values[key] = actual
    return {"kernel": kernel, "architecture": architecture, "os": os_name, "sysctls": values}


def _install_macvtap(guest, version):
    guest.ssh("sudo modprobe macvtap")
    guest.kubectl("apply -f - <<'MANIFEST'\n" + MACVTAP.manifests("k3s", version) + "\nMANIFEST")


INSTALLERS = {"macvtap-manifest": _install_macvtap}


def identify(guest, selection_value):
    part, wanted = selection(selection_value)
    installer = INSTALLERS.get(PARTS.REGISTRY[part].pin)
    if installer:
        installer(guest, wanted)
    def current():
        try:
            got = observed(guest, part)
        except (KeyError, TypeError, ValueError, StopIteration) as error:
            return f"{part} not ready: {error}"
        return True if got == wanted else f"{part}: observed {got or 'not ready'}, expected {wanted}"
    guest.wait(f"{part} running at {wanted}", current, 900)
    return {"part": part, "observed_version": wanted}


def _pod(guest, name, command, network=None, resource=None, node=None):
    container = {"name": "check", "image": "busybox:1.36", "command": ["sh", "-ec", command]}
    if resource:
        container["resources"] = {"limits": {resource: "1"}}
    metadata = {"name": name, "labels": {"app": name, "homestead.io/validation": "platform-network"}}
    if network:
        metadata["annotations"] = {"k8s.v1.cni.cncf.io/networks": network}
    spec = {"restartPolicy": "Never", "containers": [container]}
    if node:
        spec["nodeName"] = node
    checks.resource(guest, {"apiVersion": "v1", "kind": "Pod", "metadata": metadata, "spec": spec})


def _network(guest, name, config, resource=None):
    metadata = {"name": name}
    if resource:
        metadata["annotations"] = {"k8s.v1.cni.cncf.io/resourceName": resource}
    checks.resource(guest, {"apiVersion": "k8s.cni.cncf.io/v1", "kind": "NetworkAttachmentDefinition",
                            "metadata": metadata, "spec": {"config": json.dumps(config)}})


def _networks(guest, pod):
    data = json.loads(guest.kubectl(f"get pod/{pod} -o json"))
    raw = data["metadata"].get("annotations", {}).get("k8s.v1.cni.cncf.io/network-status", "[]")
    return json.loads(raw)


def _wait_multus(guest):
    # A deployed chart can precede the node agent and containerd reloading
    # the CNI configuration. Existing sandboxes never gain an attachment.
    def agent_ready():
        guest.kubectl("-n kube-system wait --for=create ds/multus --timeout=300s", timeout=315)
        guest.kubectl("-n kube-system rollout status ds/multus --timeout=300s", timeout=315)
        return True

    checks.wait_ready_api(guest, "the Multus daemon set", agent_ready, seconds=360)
    pod = "multus-startup-probe"

    def new_sandbox():
        _pod(guest, pod, "sleep 600")
        guest.kubectl(f"wait pod/{pod} --for=condition=Ready --timeout=60s", timeout=75)
        networks = _networks(guest, pod)
        guest.kubectl(f"delete pod/{pod} --grace-period=0 --wait=true --timeout=45s", timeout=60)
        if any(net.get("default") is True and net.get("ips") for net in networks):
            return True
        return "no Multus default network on the new pod"

    guest.wait("Multus handling a new pod sandbox", new_sandbox, 300)


def _multus(guest):
    _wait_multus(guest)
    name = "smoke-secondary"
    _network(guest, name, {"cniVersion": "0.3.1", "type": "bridge", "bridge": "br-validation",
                           "ipam": {"type": "host-local", "subnet": "198.18.0.0/24"}})
    _pod(guest, "smoke-net-one", "sleep 1800", name + "@net1")
    guest.kubectl("wait pod/smoke-net-one --for=condition=Ready --timeout=300s")
    networks = _networks(guest, "smoke-net-one")
    if not any(net.get("name") in (name, "default/" + name) and net.get("interface") == "net1" for net in networks):
        raise ValueError(f"Multus did not report the requested secondary attachment on smoke-net-one: {networks}")
    target = guest.kubectl("exec smoke-net-one -- ip -4 -o addr show dev net1").strip()
    address = re.search(r"\binet (198\.18\.0\.\d+)/24\b", target)
    if not address:
        raise ValueError("secondary interface did not get a validation subnet address")
    # A host-local bridge connects pods on the same node.
    node = guest.kubectl("get pod/smoke-net-one -o jsonpath='{.spec.nodeName}'").strip()
    _pod(guest, "smoke-net-two", "ping -I net1 -c 3 -W 5 " + address[1], name + "@net1", node=node)
    checks.wait_for(guest, "pod/smoke-net-two", "status.phase", "Succeeded")


def _kube_vip(guest):
    vip = "192.168.86.240" if guest.address.startswith("192.168.86.") else "10.0.2.240"
    _pod(guest, "vip-echo", "echo candidate-vip > /tmp/index.html; httpd -f -p 8080 -h /tmp")
    checks.resource(guest, {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "candidate-vip",
                    "annotations": {"kube-vip.io/loadbalancerIPs": vip}},
                    "spec": {"type": "LoadBalancer", "loadBalancerClass": "kube-vip.io/kube-vip-class",
                             "selector": {"app": "vip-echo"}, "ports": [{"port": 8080, "targetPort": 8080}]}})
    def reachable():
        output = guest.ssh(f"curl --max-time 5 -fsS http://{vip}:8080", check=False)
        return output.strip() == "candidate-vip"
    guest.wait("kube-vip advertising and serving the guest's test address", reachable, 300)


def _macvtap(guest):
    nic = guest.ssh("ip -j route show default").strip()
    resource = MACVTAP.resource(json.loads(nic)[0]["dev"])
    _network(guest, "smoke-macvtap", MACVTAP.nad_config("smoke-macvtap"), resource)
    _pod(guest, "macvtap-client", "test -c /dev/tap$(cat /sys/class/net/net1/ifindex)", "smoke-macvtap@net1", resource)
    checks.wait_for(guest, "pod/macvtap-client", "status.phase", "Succeeded")


NETWORK_PROBES = {"multus": _multus, "kube-vip": _kube_vip, "macvtap": _macvtap}


def network_check(guest, part):
    try:
        NETWORK_PROBES[part](guest)
    except (RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        # The recovery phase reboots this guest. Capture attachment failures
        # before kubelet replaces the sandbox or its original events expire.
        report = []
        try:
            pods = json.loads(guest.kubectl("get pods -l homestead.io/validation=platform-network -o json", timeout=30))
            for pod in pods["items"]:
                name = pod["metadata"]["name"]
                status = pod["metadata"].get("annotations", {}).get("k8s.v1.cni.cncf.io/network-status", "absent")
                events = guest.kubectl(f"get events --field-selector involvedObject.name={name},type=Warning "
                                       "-o jsonpath='{.items[-1:].message}'", check=False, timeout=20)
                report.append(f"{name} {pod['status']['phase']}, network-status {status}, {events}"[:500])
        except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as diagnostic_error:
            report.append(f"pod diagnostics unavailable: {diagnostic_error}")
        raise RuntimeError(f"{error}; " + "; ".join(report)) from error
