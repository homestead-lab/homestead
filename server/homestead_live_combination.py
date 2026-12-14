"""Observed cluster identity for a signed platform upgrade, separate from discovery's best-effort display."""
import urllib.parse
import json
import re
import os

import homestead_combinations as COMBINATIONS
import homestead_helm as HELM
import homestead_host_os as HOST_OS
import homestead_kube as KUBE
import homestead_macvtap as MACVTAP
import homestead_operator_manifests as OPERATORS
import homestead_update_registry as REGISTRY
import homestead_validation_parts as PARTS
import homestead_version as VERSION
import homestead_yaml as YAML


APPARMOR = "kernel.apparmor_restrict_unprivileged_unconfined"
HOST_IDENTITY = r"""set -eu
. /etc/os-release
printf '%s\n' "$ID" "$VERSION_ID" "$(uname -m)" "$(uname -r)" "$(cat /proc/sys/kernel/random/boot_id)"
if command -v dpkg-query >/dev/null; then
  printf 'KPKG %s\n' "$(dpkg-query -W -f='${db:Status-Status} ${Version}' "linux-image-$(uname -r)" 2>/dev/null | sed -n 's/^installed //p')"
fi
if systemctl is-active --quiet homestead-os-upgrade; then
  echo HOST_UPDATING
elif [ -e /run/homestead-kernel-restart ] ||
   grep -Eq '^linux-(image|modules)-' /run/reboot-required.pkgs 2>/dev/null; then
  echo KERNEL_CHANGE_PENDING
fi
"""


def sysctl_script(document):
    names = {APPARMOR}
    for row in [*COMBINATIONS.rows(document), *document.get(COMBINATIONS.CONDITIONAL, [])]:
        names.update(row.get("host", {}).get("sysctls", {}))
    lines = []
    for name in sorted(names):
        if not re.fullmatch(r"[a-z0-9_]+(?:\.[a-z0-9_]+)+", name):
            raise ValueError("The test catalogue contains an invalid kernel setting name.")
        path = "/proc/sys/" + name.replace(".", "/")
        lines.append(f'if [ -r {path} ]; then printf "SYSCTL %s=%s\\n" {name} "$(cat {path})"; fi')
    return "\n".join(lines) + "\n"


class HostNotReady(ValueError):
    def __init__(self, node):
        self.node = node
        super().__init__(f"{node} must be Ready to verify its running versions.")


class HostDifferences(ValueError):
    """Only report differences after every host has supplied current facts."""
    def __init__(self, observations):
        self.differences = {}
        self.platform = None

        def compare(field, values):
            if len(set(values.values())) > 1:
                self.differences[field] = values

        for field in ("kernel", "os", "release", "arch"):
            compare(field, {name: h.get(field) for name, h in observations.items()})
        if "kernel" not in self.differences:
            compare("kernel_package_version", {name: h.get("kernel_package_version") for name, h in observations.items()})
        settings = sorted({key for h in observations.values() for key in h.get("sysctls", {})})
        for key in settings:
            compare(key, {name: h.get("sysctls", {}).get(key) for name, h in observations.items()})
        labels = {"kernel": "kernel version", "os": "operating system", "release": "OS version",
                  "arch": "CPU architecture", "kernel_package_version": "kernel package version"}
        fields = ", ".join(labels.get(key, key) for key in self.differences)
        super().__init__(f"Hosts differ in {fields}." if fields else "Host settings differ.")


class HostUpdatePending(ValueError):
    def __init__(self, node, updating, packages=""):
        self.restart_node = None if updating else node
        images = set(re.findall(r"\blinux-image-(?:unsigned-)?(\d+\.\d+\.\d+-\d+-[a-z0-9-]+)", packages or ""))
        change = f"Kernel {next(iter(images))}" if len(images) == 1 else "A kernel change"
        super().__init__(f"Wait for the update on {node} to finish." if updating else
                         f"{change} is pending on {node}. Compatibility after restart is unconfirmed.")


def host_reader(live=False, document=None, *, restarting=None):
    saved = {} if live else HOST_OS.facts_by_host()

    def observe(name, info):
        if live:
            out, _ = HOST_OS.hostrun.run(name, HOST_IDENTITY + sysctl_script(document or {}), timeout=30)
            os_id, release, arch, kernel, boot, *lines = out.strip().splitlines()
            facts = HOST_OS.parse("\n".join(lines))
            sysctls = facts["sysctl"]
            updating = "HOST_UPDATING" in lines
            pending = "KERNEL_CHANGE_PENDING" in lines
        else:
            facts = saved.get(name) or {}
            os_id, release, arch, kernel, boot = (facts.get(k) for k in ("id", "version", "arch", "kernel", "boot_id"))
            sysctls = facts.get("sysctl") or {}
            updating = facts.get("upgrading")
            pending = bool(facts.get("kernel_pending") or
                           re.search(r"\blinux-(?:image|modules)-", facts.get("reboot_for", "")))
        arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(arch, arch)
        if (not all([os_id, release, arch, kernel, boot]) or boot != info.get("bootID")
                or kernel != info.get("kernelVersion") or arch != info.get("architecture")
                or os_id == "ubuntu" and sysctls.get(APPARMOR) not in ("0", "1")):
            raise ValueError(f"Refresh Host OS for {name} to identify its current boot, kernel and settings.")
        if updating or (pending and not (live and name == restarting)):
            raise HostUpdatePending(name, updating, facts.get("reboot_for"))
        if name == restarting and not pending:
            raise ValueError(f"{name} no longer reports the reviewed restart.")
        return {"os": os_id, "release": release, "arch": arch, "kernel": kernel, "sysctls": sysctls,
                "kernel_package_version": facts.get("kernel_package_version", "")}
    return observe


def _one(values, description):
    values = set(values)
    if len(values) != 1 or not all(values):
        raise ValueError(f"Cannot verify a single {description} across the cluster.")
    return values.pop()


def _ready_ds(ds):
    st = ds.get("status") or {}
    desired = st.get("desiredNumberScheduled", 0)
    return (desired and st.get("observedGeneration", 0) >= ds["metadata"]["generation"]
            and desired == st.get("numberReady") == st.get("updatedNumberScheduled")
            and not ds["metadata"].get("deletionTimestamp"))


def _image_override(values, defaults, image_setting=False):
    if isinstance(values, dict):
        defaults = defaults if isinstance(defaults, dict) else {}
        return any(_image_override(value, defaults.get(key),
                    image_setting or (key not in {"imagePullPolicy", "imagePullSecrets"}
                                      and re.search(r"image|registry|repository|tag$|digest$", key, re.I)))
                   for key, value in values.items())
    return bool(image_setting and values not in (None, "") and values != defaults)


def _container_images(workload):
    pod = workload["spec"]["template"]["spec"]
    images = {}
    for kind in ("containers", "initContainers"):
        for container in pod.get(kind, []):
            key = (kind, container.get("name"))
            if not key[1] or not container.get("image") or key in images:
                raise ValueError("missing or ambiguous workload container image")
            image = REGISTRY.parse_image(container["image"])
            images[key] = (image["base"], image["tag"], image["digest"])
    if not pod.get("containers"):
        raise ValueError("missing workload software containers")
    return images


def _verify_chart_images(release, agents, namespace, kind="DaemonSet"):
    """The Helm Secret records the rendered pod templates. A Ready agent may have been edited since."""
    rendered = {}
    for text in re.split(r"^---[ \t]*(?:#[^\n]*)?\r?$", release.get("manifest") or "", flags=re.M):
        # CRDs may contain arbitrary embedded schemas. Only parse pod templates here.
        kinds = re.findall(r"^kind:[ \t]*([A-Za-z0-9]+)[ \t]*(?:#[^\n]*)?\r?$", text, flags=re.M)
        if len(kinds) == 1 and kinds[0] not in (kind, "List"):
            continue
        content = re.sub(r"(?m)^\s*#[^\n]*$", "", text).lstrip()
        root = json.loads(content) if content.startswith("{") else YAML.loads(text)
        if not root:
            continue
        for resource in root["items"] if root["kind"] == "List" else [root]:
            if resource.get("kind") != kind:
                continue
            meta = resource["metadata"]
            key = (meta.get("namespace") or namespace, meta["name"])
            if key in rendered:
                raise ValueError("the chart records multiple workloads with the same name")
            rendered[key] = _container_images(resource)
    live = {(ds["metadata"]["namespace"], ds["metadata"]["name"]): _container_images(ds) for ds in agents}
    if not live or rendered != live:
        raise ValueError("the deployed workloads or their container images differ from the Helm release")


def _release(read, namespace, name):
    selector = urllib.parse.quote(f"owner=helm,name={name}", safe="")
    revisions = KUBE.items(f"/api/v1/namespaces/{namespace}/secrets?labelSelector={selector}", read=read)
    latest = max(revisions, key=lambda s: int(s["metadata"]["labels"]["version"]), default=None)
    return HELM.decode(latest) if latest is not None else None


def _operator(read, part, cr, version, chart):
    label, _, namespace, name = OPERATORS.PARTS[part]
    if cr["metadata"].get("name") != part or (part == "kubevirt" and cr["metadata"].get("namespace") != namespace):
        raise ValueError(f"Cannot verify a standard {label} installation.")
    dep = read(f"/apis/apps/v1/namespaces/{namespace}/deployments/{name}")
    meta, status = dep["metadata"], dep["status"]
    desired = dep["spec"].get("replicas", 1)
    if (meta.get("namespace") != namespace or meta.get("name") != name or meta.get("deletionTimestamp") or not desired
            or status.get("observedGeneration", 0) != meta.get("generation")
            or any(status.get(key) != desired for key in ("replicas", "updatedReplicas", "readyReplicas", "availableReplicas"))):
        raise ValueError(f"Waiting for the current {label} operator deployment to be ready.")
    if (_container_images(dep).get(("containers", name)) != (f"quay.io/kubevirt/{name}", version, "")
            or any(cr["spec"].get(k) for k in ("imageTag", "imageRegistry"))):
        raise ValueError(f"The {label} operator image does not match its observed upstream release {version}.")
    owners = [OPERATORS.external(obj) for obj in (dep, cr)]
    managers = {(obj["metadata"].get("labels") or {}).get("app.kubernetes.io/managed-by") for obj in (dep, cr)}
    if chart is None and not any(owners) and managers <= {None, "", name}:
        return
    release_name = PARTS.REGISTRY[part].helm_release
    if not chart or not chart["spec"].get("chartContent") or owners != ["Helm", "Helm"]:
        raise ValueError(f"Cannot verify the owner of the {label} operator.")
    release_ns = chart["spec"].get("targetNamespace") or "kube-system"
    for obj in (dep, cr):
        annotations = obj["metadata"].get("annotations") or {}
        if (annotations.get("meta.helm.sh/release-name"), annotations.get("meta.helm.sh/release-namespace")) != (release_name, release_ns):
            raise ValueError(f"Cannot verify the Helm owner of the {label} operator.")
    release = _release(read, release_ns, release_name)
    metadata = (release or {}).get("chart", {}).get("metadata", {})
    if (not release or release.get("name") != release_name or release.get("namespace") != release_ns
            or release.get("info", {}).get("status") != "deployed" or metadata.get("name") != part
            or metadata.get("version") != version.removeprefix("v") or metadata.get("appVersion") != version):
        raise ValueError(f"Waiting for the deployed {label} Helm release to match {version}.")
    try:
        _verify_chart_images(release, [dep], release_ns, "Deployment")
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Cannot verify the running {label} operator images against its deployed chart.") from error


def _helm(read, part, agents, chart):
    registered = PARTS.REGISTRY[part]
    name = registered.helm_release
    if chart is None:
        if agents:
            raise ValueError(f"Cannot verify the installed {registered.label} chart version.")
        return None
    spec = chart["spec"]
    if part == "longhorn":
        repository, chart_name = "https://charts.longhorn.io", "longhorn"
    else:
        index, chart_name = PARTS.CHART_INDEX[part]
        repository = index.rsplit("/", 1)[0]
    if spec.get("repo", "").rstrip("/") != repository or spec.get("chartContent"):
        raise ValueError(f"Cannot verify the upstream repository for the installed {registered.label} chart.")
    namespace = spec.get("targetNamespace") or "kube-system"
    release = _release(read, namespace, name)
    if release is not None:
        metadata = release["chart"]["metadata"]
        if _image_override(release.get("config") or {}, release["chart"].get("values") or {}):
            raise ValueError(f"The deployed {registered.label} chart overrides a software image or registry.")
        if (release["name"] == name and release["namespace"] == namespace and release["info"]["status"] == "deployed"
                and spec.get("chart") == metadata["name"] == chart_name
                and agents and all(_ready_ds(ds) and
                    (ds["metadata"].get("annotations") or {}).get("meta.helm.sh/release-name") == name and
                    (ds["metadata"].get("annotations") or {}).get("meta.helm.sh/release-namespace") == namespace
                    for ds in agents)):
            version = metadata["version"]
            if not spec.get("version") or spec["version"].removeprefix("v") == version.removeprefix("v"):
                if part in ("kube-vip", "multus"):
                    try:
                        _verify_chart_images(release, agents, namespace)
                    except (AttributeError, KeyError, TypeError, ValueError) as error:
                        raise ValueError(f"Cannot match {registered.label} container images to the deployed chart.") from error
                return version
    raise ValueError(f"Waiting for a deployed {registered.label} chart and its running agents.")


def current(read, network_parts, host_facts, *, kernel_hosts=None, rolling=None):
    if os.environ.get("HOMESTEAD_VERSION", VERSION.VERSION) != VERSION.VERSION:
        raise ValueError("This Homestead build reports a different release than its source.")
    nodes = KUBE.items("/api/v1/nodes", read=read)
    components = {}
    observations = {}
    revisions = set()
    for node in nodes:
        name = node["metadata"]["name"]
        status = node["status"]
        info = status["nodeInfo"]
        if not any(c.get("type") == "Ready" and c.get("status") == "True" for c in status.get("conditions", [])):
            raise HostNotReady(name)
        observed_host = dict(host_facts(name, info))
        revision = observed_host.get("kernel_package_version", "")
        revisions.add(revision)
        if kernel_hosts is not None:
            # Keep each actual kernel for the rolling-edge check. Every other
            # attribute and the entire platform must still agree across nodes.
            kernel_hosts[name] = (observed_host["kernel"], revision)
            observed_host["kernel"] = ""
            observed_host.pop("kernel_package_version", None)
        if name in observations:
            raise ValueError("The cluster reported the same host twice.")
        observations[name] = observed_host
    host = next(iter(observations.values()), {})
    mismatch = None
    if any(observed != host for observed in observations.values()):
        mismatch = HostDifferences(observations)
        if mismatch.differences.keys() != {"kernel"}:
            raise mismatch
    host.pop("kernel_package_version", None)
    versions = {node["metadata"]["name"]: node["status"]["nodeInfo"].get("kubeletVersion") for node in nodes}
    if rolling is None:
        distribution_version = _one(versions.values(), "Kubernetes distribution version")
    else:
        # Private comparison against the pre-step inventory only. A partially
        # updated cluster must never appear as a signed combination in discovery.
        expected, distribution_version = rolling
        if versions != expected or distribution_version not in versions.values():
            raise ValueError("The hosts no longer match the reviewed Kubernetes update order.")
    distribution = _one((p for p in PARTS.DISTRIBUTIONS if PARTS.REGISTRY[p].accepts(distribution_version)), "supported Kubernetes distribution")
    components[distribution] = distribution_version
    groups = read("/apis")["groups"]
    if not groups:
        raise ValueError("Kubernetes did not report its installed APIs.")
    groups = {g["name"] for g in groups}
    if "harvesterhci.io" in groups:
        raise ValueError("Harvester manages this platform.")
    ds_by_path = {f"/apis/apps/v1/namespaces/{d['metadata']['namespace']}/daemonsets/{d['metadata']['name']}": d
                  for d in KUBE.items("/apis/apps/v1/daemonsets", read=read)}
    charts = {c["metadata"]["name"]: c for c in KUBE.items("/apis/helm.cattle.io/v1/namespaces/kube-system/helmcharts",
                                                          optional_group="helm.cattle.io", read=read)}
    networks = {part: paths for part, _, paths in network_parts}
    for part, registration in PARTS.REGISTRY.items():
        observer = registration.observe
        if observer == "kubelet":
            continue
        chart = charts.get(registration.helm_release)
        if observer == "helm":
            namespace = ((chart or {}).get("spec") or {}).get("targetNamespace") or "kube-system"
            paths = [p.replace("/namespaces/kube-system/", f"/namespaces/{namespace}/") for p in networks[part]]
            agents = [ds for path, ds in ds_by_path.items() if path in paths or
                      ((ds["metadata"].get("annotations") or {}).get("meta.helm.sh/release-name") == registration.helm_release
                       and (ds["metadata"].get("annotations") or {}).get("meta.helm.sh/release-namespace") == namespace)]
            version = _helm(read, part, agents, chart)
        elif observer == "macvtap":
            ds = ds_by_path.get("/apis/apps/v1/namespaces/kube-system/daemonsets/macvtap-cni")
            if ds is None:
                if chart is not None:
                    raise ValueError("Waiting for the macvtap agents to start.")
                continue
            image = _one((c["image"] for c in ds["spec"]["template"]["spec"]["containers"] if c["name"] == "macvtap-cni"), "macvtap image")
            prefix = MACVTAP.IMAGE + ":"
            version = image[len(prefix):] if image.startswith(prefix) and _ready_ds(ds) else ""
        elif observer in ("cdi", "kubevirt"):
            group, path, field = (("cdi.kubevirt.io", "v1beta1/cdis", "observedVersion") if part == "cdi"
                                  else ("kubevirt.io", "v1/kubevirts", "observedKubeVirtVersion"))
            if group not in groups:
                if chart is not None:
                    raise ValueError(f"Waiting for the installed {registration.label} controller to report its version.")
                continue
            items = KUBE.items(f"/apis/{group}/{path}", read=read)
            if len(items) != 1 or items[0]["metadata"].get("deletionTimestamp"):
                raise ValueError(f"Waiting for a single live {registration.label} installation.")
            version = _one((i["status"].get(field) if i["status"].get("phase") == "Deployed" else "" for i in items), registration.label)
            _operator(read, part, items[0], version, chart)
        elif observer == "longhorn":
            if "longhorn.io" not in groups:
                if chart is not None or "/apis/apps/v1/namespaces/longhorn-system/daemonsets/longhorn-manager" in ds_by_path:
                    raise ValueError("Waiting for the installed Longhorn managers to report their version.")
                continue
            version = read("/apis/longhorn.io/v1beta2/namespaces/longhorn-system/settings/current-longhorn-version")["value"]
            managers = ds_by_path.get("/apis/apps/v1/namespaces/longhorn-system/daemonsets/longhorn-manager")
            if not managers or not _ready_ds(managers):
                raise ValueError("Waiting for the Longhorn manager rollout to finish.")
            image = _one((c["image"] for c in managers["spec"]["template"]["spec"]["containers"]
                          if c["name"] == "longhorn-manager"), "Longhorn manager image")
            if image not in {f"longhornio/longhorn-manager:{version}", f"docker.io/longhornio/longhorn-manager:{version}"}:
                raise ValueError("The running Longhorn managers do not match their reported release.")
            if chart is not None and _helm(read, part, [managers], chart).removeprefix("v") != version.removeprefix("v"):
                raise ValueError("Waiting for the Longhorn managers to reach their deployed chart version.")
        else:
            raise ValueError(f"Cannot verify the installed version of {registration.label}.")
        if version is None:
            continue
        if not registration.accepts(version):
            raise ValueError(f"Cannot verify the running {registration.label} version.")
        components[part] = version
    server_keys = {"node-role.kubernetes.io/control-plane", "node-role.kubernetes.io/etcd"}
    topology = COMBINATIONS.layout(len(nodes), sum(server_keys <= n["metadata"].get("labels", {}).keys() for n in nodes))
    if not topology:
        raise ValueError("No tests cover this number of hosts and control-plane roles.")
    if mismatch:
        # Finish observing the platform for a read-only destination comparison.
        # Never return an installed spec using the first host's kernel.
        mismatch.platform = {"parts": components, "host": {**host, "kernel": ""},
                             "topology": topology, "homestead": VERSION.VERSION}
        raise mismatch
    return {"parts": components, "host": host, "topology": topology, "homestead": VERSION.VERSION,
            "kernel_package_version": revisions.pop() if len(revisions) == 1 else ""}
