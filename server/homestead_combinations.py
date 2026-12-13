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
STATIC = "static_combinations"
CONDITIONAL = "conditional_combinations"  # Deliberately outside SECTIONS, including for older clients.
WARNINGS = "validated_with_storage_warning"
HA = "three-server-ha"
LAYOUTS = {"combinations": ("single-node", "multi-node"), "ha_combinations": (HA,), STATIC: ("single-node", HA)}
SECTIONS = tuple(LAYOUTS)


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
    return _digest(body)


def observed_identity(spec):
    """Bind a review to the inventory actually observed, including the installed kernel build."""
    return _digest({k: spec[k] for k in (*FIELDS, "kernel_package_version")})


def _digest(body):
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def platform_identity(spec, package):
    """A workload test covers one exact platform. Keep the signed record ID
    and reviewed inventory ID separate, including which app produced each."""
    return _digest([spec["parts"], spec["host"], spec["topology"], package])


def covers_release(row, release, package):
    """Only evidence with the exact Ubuntu package can span app releases."""
    return row["homestead"] == release or bool(
        _match(r"\d+\.\d+\.\d+(?:-dev\.\d+)?", release)
        and valid_kernel_package_version(package) and row.get("kernel_package_version") == package)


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


def parse_version(version):
    """The major, minor, patch and distribution build of a supported platform release."""
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:\+(?:k3s|rke2r)(\d+))?", str(version or "").strip())
    return tuple(int(part or 0) for part in match.groups()) if match else None


def supported_step(current, target):
    here, there = parse_version(current), parse_version(target)
    return bool(here and there and here < there and here[0] == there[0] and there[1] <= here[1] + 1)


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
               and covers_release(r, current_spec.get("homestead"), source_version) and r["topology"] == current_spec.get("topology")
               and r.get("kernel_package_version", source_version) == source_version and host_matches(r["host"], current_spec.get("host"))
               and available(document, r)}
    return next((r for r in reversed(rows(document)) if r["host"]["kernel"] == target_abi
                 and r.get("kernel_package_version") == target_version and available(document, r)
                 and any(e["id"] in sources and e["from_version"] == source_version and e["to_version"] == target_version
                         for e in r.get("kernel_upgrades_from", []))), None)


def conditional_id(spec):
    return _digest([CONDITIONAL, identity(spec), spec["kernel_package_version"]])


def check_conditional(document):
    records = document.get(CONDITIONAL, [])
    if not isinstance(records, list):
        raise ValueError("Invalid list of conditional platform results")
    seen = set()
    for row in records:
        required = {*FIELDS, "id", "install_run", "kernel_package_version", "recovery_seconds", "blocked_volumes"}
        if not isinstance(row, dict) or set(row) - {"withdrawn"} != required:
            raise ValueError("A conditional result requires the exact platform and recovery evidence")
        check_spec(row)
        if (row["topology"] != HA or "k3s" not in row["parts"] or "longhorn" not in row["parts"]
                or not valid_kernel_package_version(row["kernel_package_version"])
                or not RUN.fullmatch(str(row["install_run"])) or row["id"] != conditional_id(row) or row["id"] in seen
                or type(row.get("withdrawn", False)) is not bool
                or type(row["recovery_seconds"]) is not int or not 0 <= row["recovery_seconds"] <= 600
                or row["blocked_volumes"] not in (["rwo"], ["rwx"], ["rwo", "rwx"])):
            raise ValueError("Invalid or duplicate conditional platform result")
        seen.add(row["id"])
    return records


def warning_rows(document):
    """Join signed rolling evidence to the preserved failure for display and guarded moves only."""
    failures = {r["id"]: r for r in check_conditional(document)}
    proofs = document.get(WARNINGS, [])
    if not isinstance(proofs, list):
        raise ValueError("Expected a list of validated sets with storage warnings")
    seen, results = set(), []
    for proof in proofs:
        if not isinstance(proof, dict) or set(proof) != {"id", "rolling_run", "tested", "rolling_homestead"}:
            raise ValueError("Missing rolling restart evidence")
        key = proof["id"]
        if (not isinstance(key, str) or key not in failures or key in seen
                or not isinstance(proof["rolling_run"], str) or not RUN.fullmatch(proof["rolling_run"])
                or proof["rolling_run"] == failures[key]["install_run"]
                or not _match(r"\d{4}-\d\d-\d\d", proof["tested"])):
            raise ValueError("Invalid or duplicate rolling restart evidence")
        datetime.date.fromisoformat(proof["tested"])
        check_spec(dict(failures[key], homestead=proof["rolling_homestead"]))
        seen.add(key)
        results.append({**failures[key], **proof, "upgrades_from": []})
    return results


def check(document, *, signing=False):
    """Preserve historical promotion order and validate independent full-set records and optional paths."""
    warning_rows(document)
    for key in SECTIONS:
        records = document.get(key, [])
        if (not isinstance(records, list) or any(not isinstance(r, dict) or r.get("topology") not in LAYOUTS[key]
                                                for r in records)):
            raise ValueError(f"{key} must contain only records for its supported cluster layouts")
    records = rows(document)
    static = {r["id"] for r in document.get(STATIC, []) if isinstance(r.get("id"), str)}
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
        if key in static and (not valid_kernel_package_version(row.get("kernel_package_version")) or "supersedes" in row):
            raise ValueError("an independent tested combination needs an exact kernel revision and no predecessor")
        if not _match(r"\d{4}-\d{2}-\d{2}", row.get("tested")):
            raise ValueError("combination needs a UTC test date")
        datetime.date.fromisoformat(row["tested"])
        if not isinstance(row.get("withdrawn", False), bool):
            raise ValueError("withdrawn must be true or false")
        seen[key] = row
    historical = {}
    for key, row in seen.items():
        independent = key in static
        sources = seen if independent else historical
        edges = row.get("upgrades_from")
        if not isinstance(edges, list):
            raise ValueError("combination needs its list of tested upgrade paths")
        parents = set()
        for edge in edges:
            parent = edge.get("id") if isinstance(edge, dict) else None
            if not isinstance(parent, str) or parent not in sources or parent in parents:
                raise ValueError("unknown or duplicate combination upgrade source")
            if not _one_change(seen[parent], row) or not RUN.fullmatch(str(edge.get("run", ""))):
                raise ValueError("an upgrade path must prove exactly one changed component in an actual run")
            if independent and not any(supported_step(seen[parent]["parts"][part], version) for part, version in row["parts"].items()):
                raise ValueError("a platform upgrade must take a supported forward version step")
            if ((independent or "kernel_package_version" in seen[parent])
                    and seen[parent].get("kernel_package_version") != row.get("kernel_package_version")):
                raise ValueError("a platform upgrade must preserve its tested kernel package revision")
            parents.add(parent)
        if independent:
            continue
        previous = next((r for r in reversed(historical.values()) if _profile(r) == _profile(row)), None)
        if row.get("supersedes") != (previous["id"] if previous else None):
            raise ValueError("the recommended combination changed; rehearse against the new recommendation")
        if previous and available(document, previous) and previous["id"] not in parents:
            raise ValueError("the recommended combination changed; rehearse the upgrade from the new recommendation")
        historical[key] = row
    for row in seen.values():
        edges = row.get("kernel_upgrades_from", [])
        if not isinstance(edges, list):
            raise ValueError("invalid kernel upgrade paths")
        sources = set()
        for edge in edges:
            candidates = seen if row["id"] in static else historical
            source = candidates.get(edge.get("id")) if isinstance(edge, dict) and isinstance(edge.get("id"), str) else None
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
    requested = frozenset(parts)
    def release_matches(row):
        if homestead is not None:
            return covers_release(row, homestead, kernel_package_version)
        return channel == ("dev" if "-dev." in row["homestead"] else "stable")

    matches = [row for row in reversed(rows(document))
               if row["parts"].keys() == requested and row["topology"] == topology and release_matches(row)
               and host_matches(row["host"], host) and available(document, row)
               and (kernel_package_version is None or row.get("kernel_package_version", kernel_package_version) == kernel_package_version)]
    if not matches:
        return None
    if homestead is None:
        # A later test of an older Homestead release cannot roll back the channel.
        newest = max(matches, key=lambda row: tuple(int(v) for v in re.findall(r"\d+", row["homestead"])))["homestead"]
        matches = [row for row in matches if row["homestead"] == newest]
    # Preserve the whole row. Prefer the most recently tested of incomparable sets, never one
    # whose components are all met or exceeded by another signed, eligible set.
    matches.sort(key=lambda r: r["tested"], reverse=True)
    names = sorted(requested)
    vectors = [tuple(parse_version(r["parts"][part]) for part in names) for r in matches]
    for row, versions in zip(matches, vectors):
        if not any(other != versions and all(a >= b for a, b in zip(other, versions)) for other in vectors):
            return row


def host_matches(tested, actual):
    """Unrelated sysctls can be present, but every setting required by the proof must be observed."""
    return (isinstance(actual, dict) and all(actual.get(key) == tested[key] for key in ("os", "release", "arch", "kernel"))
            and isinstance(actual.get("sysctls"), dict)
            and all(actual["sysctls"].get(k) == v for k, v in tested["sysctls"].items()))


def installed_record(document, spec):
    return next((r for r in reversed(rows(document)) if matches_installed(document, r, spec)), None)


def matches_installed(document, row, spec):
    return bool(spec and row["parts"] == spec.get("parts") and row["topology"] == spec.get("topology")
                and covers_release(row, spec.get("homestead"), spec.get("kernel_package_version"))
                and host_matches(row["host"], spec.get("host"))
                and ("kernel_package_version" not in row or row["kernel_package_version"] == spec.get("kernel_package_version"))
                and available(document, row))


def transition(document, current_spec, part, target):
    """Match the complete resulting stack after one supported component step on this observed host."""
    if not current_spec:
        return None
    parts = current_spec.get("parts") or {}
    revision = current_spec.get("kernel_package_version")
    registered = PARTS.REGISTRY.get(part)
    if (not registered or not registered.accepts(parts.get(part)) or not valid_kernel_package_version(revision)
            or not supported_step(parts[part], target)):
        return None
    wanted = {**current_spec, "parts": {**parts, part: target}}
    return next((r for r in reversed(rows(document)) if r.get("kernel_package_version") == revision
                 and matches_installed(document, r, wanted)), None)


def platform_proof(document, current_spec, destination):
    proof = {"source_id": observed_identity(current_spec), "combination": destination["id"],
             "install_run": destination["install_run"], "tested": destination["tested"]}
    sources = {r["id"] for r in rows(document) if matches_installed(document, r, current_spec)}
    for edge in destination["upgrades_from"]:
        if edge["id"] in sources:
            proof.update(upgrade_source=edge["id"], run=edge["run"])
            break
    return proof
