"""Version identifiers used by the daily VM rehearsals and the signed catalog."""
import re
from typing import NamedTuple

VERSION_TRIPLE = r"[0-9]+\.[0-9]+\.[0-9]+"


class Part(NamedTuple):
    """Production Updates identity and its required VM rehearsal."""
    label: str
    row: str                    # Cluster is a single row for either distribution
    release: str | tuple        # GitHub repo, or Helm index URL and chart name
    pin: str                    # Installer option, or named custom installer
    observe: str                # Running-version observer in validation_platform.py
    checks: tuple               # Functional evidence required from the workload
    helm_release: str = ""
    tag_pattern: str = "v?" + VERSION_TRIPLE

    def accepts(self, version):
        return isinstance(version, str) and re.fullmatch(self.tag_pattern, version) is not None


REGISTRY = {
    "k3s": Part("k3s", "cluster", "k3s-io/k3s", "HS_DIST=k3s HS_K8S_VERSION", "kubelet",
                ("homestead", "unclean-restart", "disk-pressure-restart"), tag_pattern="v" + VERSION_TRIPLE + r"\+k3s[0-9]+"),
    "rke2": Part("RKE2", "cluster", "rancher/rke2", "HS_DIST=rke2 HS_K8S_VERSION", "kubelet",
                 ("homestead", "unclean-restart", "disk-pressure-restart"), tag_pattern="v" + VERSION_TRIPLE + r"\+rke2r[0-9]+"),
    "longhorn": Part("Longhorn", "longhorn", "longhorn/longhorn", "HS_LONGHORN_VERSION", "longhorn",
                     ("volumes", "backup-restore", "unclean-restart", "disk-pressure-restart"), "longhorn", tag_pattern="v" + VERSION_TRIPLE),
    "kubevirt": Part("KubeVirt", "kubevirt", "kubevirt/kubevirt", "HS_KUBEVIRT_VERSION", "kubevirt",
                     ("vm", "console"), "homestead-kubevirt", tag_pattern="v" + VERSION_TRIPLE),
    "cdi": Part("CDI", "cdi", "kubevirt/containerized-data-importer", "HS_CDI_VERSION", "cdi",
                ("cdi-import",), "homestead-cdi", tag_pattern="v" + VERSION_TRIPLE),
    "multus": Part("Multus", "multus", ("https://rke2-charts.rancher.io/index.yaml", "rke2-multus"),
                   "HS_MULTUS_VERSION", "helm", ("platform-network",), "multus"),
    "kube-vip": Part("kube-vip", "kube-vip", ("https://kube-vip.github.io/helm-charts/index.yaml", "kube-vip"),
                     "HS_KUBEVIP_VERSION", "helm", ("platform-network",), "kube-vip"),
    "macvtap": Part("macvtap", "macvtap", "kubevirt/macvtap-cni", "macvtap-manifest", "macvtap",
                    ("platform-network",), "homestead-macvtap", tag_pattern="v" + VERSION_TRIPLE),
}
# Test fixture for macvtap's actual attachment provider. Its deployed version
# and secondary-network traffic must both be proven before testing the device.
NETWORK_PREREQUISITES = {"macvtap": ("multus", "v4.3.118")}

NAMES = {key: spec.label for key, spec in REGISTRY.items()}
DISTRIBUTIONS = {key: spec.release for key, spec in REGISTRY.items() if spec.row == "cluster"}
RELEASE_REPOS = {key: spec.release for key, spec in REGISTRY.items() if isinstance(spec.release, str)}
CHART_INDEX = {key: spec.release for key, spec in REGISTRY.items() if isinstance(spec.release, tuple)}
MANAGED = ("helmchart", "suc", "manifests")


def is_managed(how, can_manage=False):
    if how in MANAGED:
        return True
    if how in ("manual", "harvester"):
        return bool(can_manage)
    raise ValueError(f"Identify {how!r} as a managed or external Updates method in homestead_validation_parts.")


def require_managed(row, part):
    if part not in REGISTRY or REGISTRY[part].row != row:
        raise ValueError(f"Updates manages {row!r} ({part!r}). Register its release source, installer, "
                         "running-version observer and functional rehearsal in homestead_validation_parts.REGISTRY.")
    return REGISTRY[part]


def section(part):
    # These are the only keys pre-extension clients permit in "platform".
    # Future additions go in the extension so signed lists work on older clients.
    return "platform" if part in ("k3s", "rke2", "longhorn", "kubevirt", "cdi") else "platform_addons"


def chart_index(text, chart):
    """[(chart version, app version)] for one chart in a Helm repository's
    index.yaml, as the index lists them. Read without a YAML library: an
    index maps each chart's name, two spaces in, to a list of entries."""
    lines = text.splitlines()
    try:
        start = lines.index(f"  {chart}:") + 1
    except ValueError:
        return []
    entries, item, indent = [], None, None
    for line in lines[start:]:
        if not line.strip():
            continue
        depth = len(line) - len(line.lstrip(" "))
        value = line[depth:]
        if depth <= 2 and not value.startswith("- "):
            break
        if value.startswith("- ") and (indent is None or depth == indent):
            indent, item = depth, {}
            entries.append(item)
            value = value[2:]
        elif indent is None or depth != indent + 2:
            continue
        key, _, raw = value.partition(":")
        if key in ("version", "appVersion"):
            item[key] = raw.strip().strip("'\"")
    return [(entry["version"], entry.get("appVersion", "")) for entry in entries if entry.get("version")]
