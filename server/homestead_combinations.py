"""Exact install profiles and the in-place transitions attested by a signed catalogue."""
import datetime
import hashlib
import json
import re

import homestead_validation_parts as PARTS

RUN = re.compile(r"https://github\.com/homestead-lab/homestead/actions/runs/[1-9][0-9]*")
FIELDS = ("parts", "host", "topology", "homestead")
# Existing clients only understand single-node and the old count-unspecified multi-node label.
# Keep exact HA tests in their own signed section, which those clients safely ignore.
SECTIONS = ("combinations", "ha_combinations")
HA = "three-server-ha"


def section(topology):
    return "ha_combinations" if topology == HA else "combinations"


def rows(document):
    return [row for key in SECTIONS for row in document.get(key, [])]


def layout(total, etcd_servers):
    if total == 1:
        return "single-node"
    return HA if total == etcd_servers == 3 else None


def identity(spec):
    """A content address. Promotion, withdrawal and additional evidence do not change it."""
    body = {key: spec[key] for key in FIELDS}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _match(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def check_spec(spec):
    parts = spec.get("parts")
    if not isinstance(parts, dict) or len(set(parts) & PARTS.DISTRIBUTIONS.keys()) != 1:
        raise ValueError("a combination must pin exactly one Kubernetes distribution")
    for key, value in parts.items():
        if key not in PARTS.REGISTRY or not PARTS.REGISTRY[key].accepts(value):
            raise ValueError(f"invalid combination version for {key}")
    host = spec.get("host")
    if not isinstance(host, dict) or set(host) != {"os", "release", "arch", "kernel", "sysctls"}:
        raise ValueError("a combination needs the observed host OS, release, architecture, kernel and settings")
    for key in ("os", "release", "arch", "kernel"):
        if not _match(r"[a-zA-Z0-9][a-zA-Z0-9._+-]{0,100}", host[key]):
            raise ValueError(f"invalid combination host {key}")
    if (not isinstance(host["sysctls"], dict)
            or any(not _match(r"[a-z0-9_]+(?:\.[a-z0-9_]+)+", k) or not _match(r"[A-Za-z0-9_. +\-]{1,100}", v)
                   for k, v in host["sysctls"].items())):
        raise ValueError("invalid combination host settings")
    if host["os"] == "ubuntu" and host["sysctls"].get("kernel.apparmor_restrict_unprivileged_unconfined") not in ("0", "1"):
        raise ValueError("an Ubuntu combination must record the observed AppArmor restriction")
    if spec.get("topology") not in ("single-node", "multi-node", HA):
        raise ValueError("a combination needs its tested cluster topology")
    if not _match(r"\d+\.\d+\.\d+(?:-dev\.\d+)?", spec.get("homestead")):
        raise ValueError("a combination must pin a Homestead release")


def _profile(spec):
    return (frozenset(spec["parts"]), spec["host"], spec["topology"], spec["homestead"])


def _one_change(source, dest):
    if _profile(source) != _profile(dest):
        return False
    return sum(value != dest["parts"][name] for name, value in source["parts"].items()) == 1


def last_promotion(document, spec):
    """Chronological predecessor, even if an earlier recommendation has since been withdrawn."""
    return next((row for row in reversed(rows(document))
                 if _profile(row) == _profile(spec)), None)


def valid_kernel_package_version(value):
    return _match(r"[0-9][0-9A-Za-z.+~:-]{0,99}", value)


def kernel_pair(source, target):
    """One newer generic Ubuntu ABI with all components, host settings and topology unchanged."""
    old, new = source["host"]["kernel"], target["host"]["kernel"]
    pattern = r"(\d+)\.(\d+)\.(\d+)-(\d+)-generic"
    left, right = re.fullmatch(pattern, old), re.fullmatch(pattern, new)
    return bool(left and right and tuple(map(int, left.groups())) < tuple(map(int, right.groups()))
                and all(source[k] == target[k] for k in ("parts", "topology", "homestead"))
                and source["host"] | {"kernel": new} == target["host"])


def kernel_transition(document, current_spec, source_version, target_abi, target_version):
    """Find the exact tested rolling path from the running kernel package and stack."""
    if (not valid_kernel_package_version(source_version) or not valid_kernel_package_version(target_version)
            or current_spec.get("kernel_package_version", source_version) != source_version):
        return None
    sources = {r["id"] for r in rows(document) if r["parts"] == current_spec.get("parts")
               and r["homestead"] == current_spec.get("homestead") and r["topology"] == current_spec.get("topology")
               and r.get("kernel_package_version", source_version) == source_version and host_matches(r["host"], current_spec.get("host"))
               and available(document, r)}
    return next((r for r in reversed(rows(document)) if r["host"]["kernel"] == target_abi
                 and r.get("kernel_package_version") == target_version and available(document, r)
                 and any(e["id"] in sources and e["from_version"] == source_version and e["to_version"] == target_version
                         for e in r.get("kernel_upgrades_from", []))), None)


def check(document, *, signing=False):
    """Entries are in promotion order. Two candidate PRs cannot promote siblings as successors."""
    for key in SECTIONS:
        records = document.get(key, [])
        if not isinstance(records, list) or any(not isinstance(r, dict) or section(r.get("topology")) != key for r in records):
            raise ValueError(f"{key} must contain only records for its supported cluster layouts")
    records = rows(document)
    seen = {}
    for row in records:
        if not isinstance(row, dict):
            raise ValueError("invalid combination")
        # Old clients can inspect the rest of a newer catalogue. They never select a profile with an unknown part.
        if not signing and isinstance(row.get("parts"), dict) and row["parts"].keys() - PARTS.REGISTRY.keys():
            continue
        check_spec(row)
        if "kernel_package_version" in row and not valid_kernel_package_version(row["kernel_package_version"]):
            raise ValueError("invalid tested kernel package version")
        key = identity(row)
        if row.get("id") != key or key in seen or not RUN.fullmatch(str(row.get("install_run", ""))):
            raise ValueError("combination needs a unique content ID and fresh-install run")
        if not _match(r"\d{4}-\d{2}-\d{2}", row.get("tested")):
            raise ValueError("combination needs a UTC test date")
        datetime.date.fromisoformat(row["tested"])
        if not isinstance(row.get("withdrawn", False), bool):
            raise ValueError("withdrawn must be true or false")
        edges = row.get("upgrades_from")
        if not isinstance(edges, list):
            raise ValueError("combination needs its list of tested upgrade paths")
        parents = set()
        for edge in edges:
            parent = edge.get("id") if isinstance(edge, dict) else None
            if not isinstance(parent, str) or parent not in seen or parent in parents:
                raise ValueError("unknown or duplicate combination upgrade source")
            if not _one_change(seen[parent], row) or not RUN.fullmatch(str(edge.get("run", ""))):
                raise ValueError("an upgrade path must prove exactly one changed component in an actual run")
            if ("kernel_package_version" in seen[parent]
                    and seen[parent]["kernel_package_version"] != row.get("kernel_package_version")):
                raise ValueError("a platform upgrade must preserve its tested kernel package revision")
            parents.add(parent)
        previous = next((r for r in reversed(seen.values()) if _profile(r) == _profile(row)), None)
        if row.get("supersedes") != (previous["id"] if previous else None):
            raise ValueError("the recommended combination changed; rehearse against the new recommendation")
        if previous and available(document, previous) and previous["id"] not in parents:
            raise ValueError("the recommended combination changed; rehearse the upgrade from the new recommendation")
        seen[key] = row
    for row in seen.values():
        edges = row.get("kernel_upgrades_from", [])
        if not isinstance(edges, list):
            raise ValueError("invalid kernel upgrade paths")
        sources = set()
        for edge in edges:
            source = seen.get(edge.get("id")) if isinstance(edge, dict) and isinstance(edge.get("id"), str) else None
            if (not source or set(edge) != {"id", "from_version", "to_version", "run"} or source["id"] in sources or not kernel_pair(source, row)
                    or not valid_kernel_package_version(edge.get("from_version"))
                    or edge["from_version"] != source.get("kernel_package_version", edge["from_version"])
                    or not valid_kernel_package_version(edge.get("to_version"))
                    or edge["to_version"] != row.get("kernel_package_version") or not RUN.fullmatch(str(edge.get("run", "")))):
                raise ValueError("kernel upgrade evidence must name the exact source and destination packages and rehearsal")
            sources.add(source["id"])
    return document


def available(document, row):
    if row.get("withdrawn") or row["topology"] not in ("single-node", HA) or row["parts"].keys() - PARTS.REGISTRY.keys():
        return False
    for part, version in row["parts"].items():
        entries = document.get(PARTS.section(part), {}).get(part, [])
        if any(e["status"] == "bad" and e["version"].removeprefix("v") == version.removeprefix("v") for e in entries):
            return False
    return available_host(document, row["host"])


def available_host(document, host):
    host_key = "-".join(host[k] for k in ("os", "release", "arch"))
    for entry in document.get("host", {}).get(host_key, []):
        if entry["status"] == "bad" and entry["package"] == "linux-image-" + host["kernel"]:
            mitigation = (entry.get("workaround") or {}).get("sysctl") or {}
            if not mitigation or any(host["sysctls"].get(k) != str(v) for k, v in mitigation.items()):
                return False
    return True


def latest_install(document, parts, host, topology, homestead, *, channel=None, kernel_package_version=None):
    """An installer supplies its observed revision (empty if unknown). Profile planners omit it."""
    def release_matches(version):
        if homestead is not None:
            return version == homestead
        return channel == ("dev" if "-dev." in version else "stable")

    matches = (row for row in reversed(rows(document))
               if set(row["parts"]) == set(parts) and row["topology"] == topology and release_matches(row["homestead"])
               and host_matches(row["host"], host) and available(document, row)
               and (kernel_package_version is None or row.get("kernel_package_version", kernel_package_version) == kernel_package_version))
    if homestead is not None:
        return next(matches, None)
    # Older releases are rehearsed too. A later test of an older release cannot roll back the channel.
    return max(matches, key=lambda row: tuple(int(v) for v in re.findall(r"\d+", row["homestead"])), default=None)


def host_matches(tested, actual):
    """Unrelated sysctls can be present, but every setting required by the proof must be observed."""
    return (isinstance(actual, dict) and all(actual.get(key) == tested[key] for key in ("os", "release", "arch", "kernel"))
            and isinstance(actual.get("sysctls"), dict)
            and all(actual["sysctls"].get(k) == v for k, v in tested["sysctls"].items()))


def installed_record(document, spec):
    return next((r for r in reversed(rows(document)) if matches_installed(document, r, spec)), None)


def matches_installed(document, row, spec):
    return bool(spec and row["parts"] == spec.get("parts") and row["topology"] == spec.get("topology")
                and row["homestead"] == spec.get("homestead") and host_matches(row["host"], spec.get("host"))
                and ("kernel_package_version" not in row or row["kernel_package_version"] == spec.get("kernel_package_version"))
                and available(document, row))


def transition(document, current_spec, part, target):
    """Return the attested destination for this exact one-component update, or None."""
    parts = current_spec.get("parts") or {}
    if part not in parts or parts[part] == target:
        return None
    source_ids = {r["id"] for r in rows(document) if matches_installed(document, r, current_spec)}
    wanted = {**parts, part: target}
    return next((r for r in reversed(rows(document)) if r["parts"] == wanted
                 and ("kernel_package_version" not in r or r["kernel_package_version"] == current_spec.get("kernel_package_version"))
                 and available(document, r) and any(edge["id"] in source_ids for edge in r["upgrades_from"])), None)
