"""Version identifiers used by the daily VM rehearsals and the signed catalog."""
import re

DISTRIBUTIONS = {"k3s": "k3s-io/k3s", "rke2": "rancher/rke2"}
RELEASE_REPOS = {**DISTRIBUTIONS, "longhorn": "longhorn/longhorn", "kubevirt": "kubevirt/kubevirt",
                 "cdi": "kubevirt/containerized-data-importer", "macvtap": "kubevirt/macvtap-cni"}
CHART_INDEX = {"kube-vip": ("https://kube-vip.github.io/helm-charts/index.yaml", "kube-vip"),
               "multus": ("https://rke2-charts.rancher.io/index.yaml", "rke2-multus")}
NAMES = {"k3s": "k3s", "rke2": "RKE2", "longhorn": "Longhorn", "kubevirt": "KubeVirt", "cdi": "CDI",
         "multus": "Multus", "kube-vip": "kube-vip", "macvtap": "macvtap"}
ADDONS = ("multus", "kube-vip", "macvtap")


def section(part):
    # Older clients strictly validate the keys under "platform". They can
    # still verify and use this signed document, including its kernel updates.
    return "platform_addons" if part in ADDONS else "platform"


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
