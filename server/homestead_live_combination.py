"""Observed cluster identity for a signed platform upgrade, separate from discovery's best-effort display."""
import urllib.parse
import re
import os

import homestead_combinations as COMBINATIONS
import homestead_helm as HELM
import homestead_host_os as HOST_OS
import homestead_kube as KUBE
import homestead_macvtap as MACVTAP
import homestead_validation_parts as PARTS
import homestead_version as VERSION


APPARMOR = "kernel.apparmor_restrict_unprivileged_unconfined"
HOST_IDENTITY = r"""set -eu
. /etc/os-release
printf '%s\n' "$ID" "$VERSION_ID" "$(uname -m)" "$(uname -r)" "$(cat /proc/sys/kernel/random/boot_id)"
if command -v dpkg-query >/dev/null; then
  printf 'KPKG %s\n' "$(dpkg-query -W -f='${Version}' "linux-image-$(uname -r)" 2>/dev/null)"
fi
if [ -e /run/homestead-kernel-restart ] || systemctl is-active --quiet homestead-os-upgrade ||
   grep -Eq '^linux-(image|modules)-' /run/reboot-required.pkgs 2>/dev/null; then
  echo KERNEL_CHANGE_PENDING
fi
"""


def sysctl_script(document):
    names = {APPARMOR}
    for row in COMBINATIONS.rows(document):
        names.update(row.get("host", {}).get("sysctls", {}))
    lines = []
    for name in sorted(names):
        if not re.fullmatch(r"[a-z0-9_]+(?:\.[a-z0-9_]+)+", name):
            raise ValueError("The test catalogue contains an invalid kernel setting name.")
        path = "/proc/sys/" + name.replace(".", "/")
        lines.append(f'if [ -r {path} ]; then printf "SYSCTL %s=%s\\n" {name} "$(cat {path})"; fi')
    return "\n".join(lines) + "\n"


def host_reader(live=False, document=None):
    saved = {} if live else HOST_OS.facts_by_host()

    def observe(name, info):
        if live:
            out, _ = HOST_OS.hostrun.run(name, HOST_IDENTITY + sysctl_script(document or {}), timeout=30)
            os_id, release, arch, kernel, boot, *lines = out.strip().splitlines()
            facts = HOST_OS.parse("\n".join(lines))
            sysctls = facts["sysctl"]
            pending = "KERNEL_CHANGE_PENDING" in lines
        else:
            facts = saved.get(name) or {}
            os_id, release, arch, kernel, boot = (facts.get(k) for k in ("id", "version", "arch", "kernel", "boot_id"))
            sysctls = facts.get("sysctl") or {}
            pending = bool(facts.get("upgrading") or facts.get("kernel_pending") or
                           re.search(r"\blinux-(?:image|modules)-", facts.get("reboot_for", "")))
        arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(arch, arch)
        if (not all([os_id, release, arch, kernel, boot]) or boot != info.get("bootID")
                or kernel != info.get("kernelVersion") or arch != info.get("architecture")
                or os_id == "ubuntu" and sysctls.get(APPARMOR) not in ("0", "1")):
            raise ValueError(f"Refresh Host OS for {name} to identify its current boot, kernel and settings.")
        if pending:
            raise ValueError(f"Finish the host update and restart {name} before changing the kernel or platform.")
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
    selector = urllib.parse.quote(f"owner=helm,name={name}", safe="")
    releases = KUBE.items(f"/api/v1/namespaces/{namespace}/secrets?labelSelector={selector}", read=read)
    latest = max(releases, key=lambda s: int(s["metadata"]["labels"]["version"]), default=None)
    if latest is not None:
        release = HELM.decode(latest)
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
                return version
    raise ValueError(f"Waiting for a deployed {registered.label} chart and its running agents.")


def current(read, network_parts, host_facts, *, kernel_hosts=None):
    if os.environ.get("HOMESTEAD_VERSION", VERSION.VERSION) != VERSION.VERSION:
        raise ValueError("This Homestead build reports a different release than its source.")
    nodes = KUBE.items("/api/v1/nodes", read=read)
    components = {}
    host = None
    revisions = set()
    for node in nodes:
        name = node["metadata"]["name"]
        status = node["status"]
        info = status["nodeInfo"]
        if not any(c.get("type") == "Ready" and c.get("status") == "True" for c in status.get("conditions", [])):
            raise ValueError(f"{name} must be Ready to verify its running versions.")
        observed_host = dict(host_facts(name, info))
        revision = observed_host.pop("kernel_package_version", "")
        revisions.add(revision)
        if kernel_hosts is not None:
            # Keep each actual kernel for the rolling-edge check. Every other
            # attribute and the entire platform must still agree across nodes.
            kernel_hosts[name] = (observed_host["kernel"], revision)
            observed_host["kernel"] = ""
        if not host:
            host = observed_host
        elif observed_host != host:
            raise ValueError("Hosts run different operating systems, kernels, architectures or kernel settings.")
    distribution_version = _one((node["status"]["nodeInfo"].get("kubeletVersion") for node in nodes), "Kubernetes distribution version")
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
            version = _helm(read, part, [ds_by_path[path] for path in paths if path in ds_by_path], chart)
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
            version = _one((i["status"].get(field) if i["status"].get("phase") == "Deployed" else "" for i in items), registration.label)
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
    if kernel_hosts is None and len(revisions) != 1:
        raise ValueError("Hosts run different kernel package revisions.")
    return {"parts": components, "host": host, "topology": topology, "homestead": VERSION.VERSION,
            "kernel_package_version": revisions.pop() if len(revisions) == 1 else ""}
