"""Explicit Custom destinations. Untested selections never enter the signed catalogue."""
import re

import homestead_combinations as C
import homestead_combination_paths as PATHS
import homestead_components as COMPONENTS
import homestead_conditional as GUARDED
import homestead_host_os as HOST
import homestead_move_kernel as KERNEL
import homestead_validated as POLICY
import homestead_validation_parts as PARTS


# Read package lists already configured on each host. No user input enters the command.
PACKAGES = r"""set -eu
export LC_ALL=C
apt-cache dumpavail | awk '
/^Package: / {pkg=$2}
/^Version: / && pkg ~ /^linux-(image|modules|modules-extra|headers)-[0-9]+\.[0-9]+\.[0-9]+-[0-9]+-generic$/ {print pkg, $2}'
dpkg-query -W -f='${db:Status-Status} ${Package}\n' 'linux-*' 2>/dev/null |
  awk '$1=="installed" && $2 ~ /^linux-(headers|modules-extra)-/ {print "need", $2}'
"""


def packages(node):
    out, _ = HOST.hostrun.run(node, PACKAGES, timeout=45)
    need = {"image", "modules"}
    found = {}
    for line in out.splitlines():
        if line.startswith("need linux-headers-"):
            need.add("headers")
        elif line.startswith("need linux-modules-extra-"):
            need.add("modules-extra")
        elif match := re.fullmatch(r"linux-(image|modules|modules-extra|headers)-(\d+\.\d+\.\d+-\d+-generic) (\S+)", line):
            family, kernel, revision = match.groups()
            if C.valid_kernel_package_version(revision):
                found.setdefault((kernel, revision), set()).add(family)
    return {pair for pair, available in found.items() if need <= available}


def kernel_choices(doc, observed):
    hosts = observed.get("kernels")
    host = observed["host"]
    if not hosts or not POLICY.validated_tier("-".join(host[k] for k in ("os", "release", "arch"))):
        return []
    common = None
    for name, (kernel, version) in hosts.items():
        choices = {p for p in packages(name) if KERNEL._number(p[0]) > KERNEL._number(kernel)}
        choices.add((kernel, version))
        common = choices if common is None else common & choices
    return [list(p) for p in sorted(common, key=lambda p: (KERNEL._number(p[0]), p[1]), reverse=True)
            if any(list(p) != old for old in hosts.values()) and C.available_host(doc, {**host, "kernel": p[0]})]


def catalogue():
    if POLICY.settings() != POLICY.POLICIES["custom"]:
        raise ValueError("Custom updates are off. Review the update policy in Settings.")
    doc = POLICY.combination_catalog()
    if doc:
        return doc
    current, _ = POLICY.current()
    return {k: v for k, v in current.items() if k not in (*C.SECTIONS, C.CONDITIONAL, C.WARNINGS)}


def inventory(doc, *, include_hosts):
    import homestead_combination_move as move
    report = COMPONENTS.report(force=True, live=True, for_move=True)
    installed = report["installed_combination"]
    spec = installed.get("spec")
    mixed = set(installed.get("host_differences", {})) == {"kernel"}
    if mixed or (include_hosts and spec and spec["topology"] == C.HA and spec["host"]["os"] == "ubuntu"):
        spec = KERNEL.inventory(COMPONENTS.kget, COMPONENTS.NETWORK_PARTS, doc)
    if not spec:
        raise ValueError(installed.get("reason") or "Check the installed versions on all hosts.")
    versions = {}
    for row in report["components"]:
        key = row.get("validation_part")
        if key not in move.SUPPORTED or row.get("how") not in PARTS.MANAGED or key not in spec["parts"]:
            continue
        here = spec["parts"][key]
        if row.get("installed") != here or row.get("id") != PARTS.REGISTRY[key].row:
            raise ValueError(f"Refresh {PARTS.NAMES[key]} before planning an update.")
        releases, error = COMPONENTS.releases(key)
        if error:
            raise ValueError(f"Cannot check releases for {PARTS.NAMES[key]}. Try again.")
        versions[key] = sorted({v for v in releases if PARTS.REGISTRY[key].accepts(v)
                                and C.parse_version(v) > C.parse_version(here)
                                and C.parse_version(v)[0] == C.parse_version(here)[0]
                                and POLICY.platform_entry(doc, key, v)["status"] != "bad"},
                               key=lambda v: (C.parse_version(v), v), reverse=True)
    return spec, versions, report


def uniform(observed, pair):
    spec = {**observed, "host": {**observed["host"], "kernel": pair[0]}, "kernel_package_version": pair[1]}
    spec.pop("kernels", None)
    return spec


def current_pair(observed):
    if "kernels" not in observed:
        return [observed["host"]["kernel"], observed["kernel_package_version"]]
    first = next(iter(observed["kernels"].values()))
    return first if all(pair == first for pair in observed["kernels"].values()) else None


def destination(doc, spec):
    """A matching signed set retains its disk requirements in every mode."""
    C.check_spec(spec)
    if not C.valid_kernel_package_version(spec.get("kernel_package_version")):
        raise ValueError("Refresh Host updates to identify the installed kernel package.")
    if not C.available(doc, spec):
        raise ValueError("A known issue affects these versions. Choose another set.")
    if any(r.get("withdrawn") and C.matches_installed(doc, {**r, "withdrawn": False}, spec)
           for r in [*C.rows(doc), *doc.get(C.CONDITIONAL, [])]):
        raise ValueError("This combination has been withdrawn. Choose another set.")
    target = C.installed_record(doc, spec)
    if not target:
        rows = GUARDED.shared_platforms(doc) if spec["topology"] == "single-node" else GUARDED.validated(doc)
        target = next((r for r in rows if C.matches_installed(doc, r, spec)), None)
        if target:
            doc = GUARDED.scoped(doc, target["id"], spec["topology"])
    if not target:
        if any(C.matches_installed(doc, r, spec) for r in GUARDED.guarded_steps(doc, spec["topology"])):
            raise ValueError("This set requires a separate storage review. Choose another set.")
        target = {**spec, "id": "custom-" + C.observed_identity(spec), "untested": True}
    return target, doc


def platform_steps(doc, spec, versions, target):
    if spec["parts"] == target["parts"]:
        return []
    # An explicit selection is a ceiling. Keep tested waypoints and the newest
    # patch per minor, so a long patch history cannot exhaust the search.
    bounded = {}
    for key, candidates in versions.items():
        goal = target["parts"][key]
        tested = {row["parts"].get(key) for row in C.rows(doc)}
        seen = set()
        bounded[key] = []
        for v in candidates:
            number = C.parse_version(v)
            if v != goal and number >= C.parse_version(goal):
                continue
            if number[:2] not in seen or v in tested or v == goal:
                bounded[key].append(v)
            seen.add(number[:2])
    result = PATHS.plan(doc, spec, bounded, COMPONENTS.next_step, target_id=target["id"],
                        custom_parts=target["parts"] if target.get("untested") else None)
    if not result["steps"]:
        raise ValueError(result["reason"])
    for step in result["steps"]:
        part = step["part"]
        distro = next(k for k in spec["parts"] if k in PARTS.DISTRIBUTIONS)
        other = {PARTS.REGISTRY[k].row: v for k, v in spec["parts"].items()}
        check = COMPONENTS.UPGRADE_CHECK.check(PARTS.REGISTRY[part].row, step["from"], step["to"],
                                               {C.parse_version(spec["parts"][distro])[:2]}, other)
        if check["verdict"] == "blocked":
            raise ValueError(f"Compatibility checks block {PARTS.NAMES[part]} {step['to']}. Choose another version.")
        spec = step["spec"]
    return result["steps"]


def latest_selection(observed, versions, kernels):
    latest = {k: (versions.get(k) or [v])[0] for k, v in observed["parts"].items()}
    return {"parts": latest, "kernel": kernels[0] if kernels else current_pair(observed), "tested_id": ""}


def plan(selection, *, check_latest=False):
    doc = catalogue()
    if not isinstance(selection, dict) or set(selection) != {"parts", "kernel", "tested_id"}:
        raise ValueError("Select a cluster upgrade destination.")
    parts, pair, tested_id = selection["parts"], selection["kernel"], selection["tested_id"]
    if (not isinstance(parts, dict) or not all(isinstance(v, str) for v in parts.values())
            or not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(v, str) for v in pair)
            or not isinstance(tested_id, str)):
        raise ValueError("Choose versions from the list.")
    actual, versions, report = inventory(doc, include_hosts=check_latest)
    common = kernel_choices(doc, actual) if check_latest else None
    if check_latest and selection != latest_selection(actual, versions, common):
        raise ValueError("The latest stable versions changed. Check for updates again.")
    return _route(doc, actual, versions, parts, pair, tested_id, common) + (report,)


def _route(doc, actual, versions, parts, pair, tested_id, common):
    if parts.keys() != actual["parts"].keys():
        raise ValueError("The installed components changed. Review the versions again.")
    if any(v != actual["parts"][key] and v not in versions.get(key, ()) for key, v in parts.items()):
        raise ValueError("Choose available forward updates for managed components.")
    if pair != current_pair(actual):
        if actual["topology"] != C.HA or not C.valid_kernel_package_version(pair[1]):
            raise ValueError("Choose a kernel package available on all three hosts.")
        KERNEL._number(pair[0])
        if "kernels" not in actual:
            actual = KERNEL.inventory(COMPONENTS.kget, COMPONENTS.NETWORK_PARTS, doc)
        if pair not in (common if common is not None else kernel_choices(doc, actual)):
            raise ValueError("The kernel package is unavailable on some hosts. Refresh Host updates.")
    elif "kernels" in actual:
        actual = uniform(actual, pair)
    projected = uniform(actual, pair)
    target, doc = destination(doc, {**projected, "parts": parts})
    if tested_id and (target.get("untested") or target["id"] != tested_id):
        raise ValueError("The tested set changed. Choose a destination again.")
    steps = []
    if "kernels" in actual:
        steps, projected = KERNEL.project(doc, actual, target["id"], custom=target if target.get("untested") else None)
    steps += platform_steps(doc, projected, versions, target)
    return actual, steps, target


def options(*, latest_only=False):
    doc = catalogue()
    observed, versions, _ = inventory(doc, include_hosts=True)
    current = current_pair(observed)
    kernels = kernel_choices(doc, observed)
    latest = latest_selection(observed, versions, kernels)
    if latest_only:
        if not latest["kernel"]:
            raise ValueError("No common kernel package is available. Refresh Host updates and check again.")
        if latest["kernel"] == current and latest["parts"] == observed["parts"]:
            return {"latest": None}
        _, steps, _ = _route(doc, observed, versions, latest["parts"], latest["kernel"], "", kernels)
        import homestead_combination_move as move
        if reason := move.review_blocker(steps):
            raise ValueError(reason)
        return {"latest": latest, "installed": observed["parts"], "current": current}
    tested = None
    extras = GUARDED.shared_platforms(doc) if observed["topology"] == "single-node" else GUARDED.validated(doc)
    rows = [*C.rows(doc), *extras]
    for row in sorted(rows, key=lambda r: r["tested"], reverse=True):
        pair = [row["host"]["kernel"], row.get("kernel_package_version")]
        if (pair != current and pair not in kernels or row["parts"].keys() != observed["parts"].keys()
                or not C.valid_kernel_package_version(pair[1])
                or pair == current and row["parts"] == observed["parts"]):
            continue
        spec = uniform(observed, pair)
        if not C.matches_installed(doc, row, {**spec, "parts": row["parts"]}):
            continue
        if any(v != observed["parts"][k] and v not in versions.get(k, []) for k, v in row["parts"].items()):
            continue
        try:
            target, scoped = destination(doc, {**spec, "parts": row["parts"]})
            if not target.get("untested"):
                platform_steps(scoped, spec, versions, target)
                tested = {"parts": target["parts"], "kernel": pair, "tested_id": target["id"]}
                break
        except ValueError:
            continue
    return {"installed": observed["parts"], "current": current, "hosts": observed.get("kernels", {}),
            "versions": versions, "kernels": kernels, "tested": tested,
            "latest": latest}
