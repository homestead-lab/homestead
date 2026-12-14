"""Rehearse exact install sets and independently attest selected in-place transitions."""
import argparse
import copy
import datetime
import json
import ipaddress
import os
import pathlib
import re

import qualification_pressure
import validated_candidates as candidates

import homestead_combinations as combinations
import homestead_components as components
import homestead_validation_parts as parts
import homestead_version

DATA = candidates.DATA
RESTARTS = {"smoke": "unclean-restart", "pressure": "disk-pressure-restart"}
SMOKE = {"volumes", "node-probe", "cdi-import", "vm", "console", "backup-restore"}
CHECKOUT_PHASES = {"fresh": "fresh", "upgrade": "upgrade", "upgrade-kube-vip": "upgrade",
                   "fresh-ha3": "fresh", "rolling-kernel-ha3": "upgrade"}


def spec(row):
    return {key: row[key] for key in combinations.FIELDS}


def supported(row):
    combinations.check_spec(row)
    host = row["host"]
    distro, = row["parts"].keys() & parts.DISTRIBUTIONS.keys()
    if (distro, row["topology"]) not in PROFILES.values() or (host["os"], host["release"], host["arch"]) != ("ubuntu", "26.04", "amd64"):
        raise ValueError("unsupported rehearsal layout or host; use a supported Ubuntu 26.04 amd64 profile")
    if row["parts"].keys() != ({distro} | (parts.REGISTRY.keys() - parts.DISTRIBUTIONS.keys())):
        raise ValueError("the VM runner requires the full managed stack for its storage, VM and networking checks")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+-[0-9]+-generic", host["kernel"]):
        raise ValueError("the Ubuntu runner requires an exact generic kernel ABI")
    if host["sysctls"].get("kernel.apparmor_restrict_unprivileged_unconfined") not in ("0", "1"):
        raise ValueError("record the observed Ubuntu AppArmor setting as 0 or 1")
    if any(not re.fullmatch(r"[0-9]+", value) for value in host["sysctls"].values()):
        raise ValueError("the cloud-init runner supports numeric sysctl settings")


def parent(document, target):
    return combinations.latest_install(document, target["parts"], target["host"], target["topology"], target["homestead"])


def transition(source, target):
    supported(source)
    supported(target)
    if combinations.kernel_pair(source, target):
        return "kernel"
    if (spec(source) | {"parts": target["parts"]}) != spec(target) or source["parts"].keys() != target["parts"].keys():
        raise ValueError("in-place rehearsals require identical host, topology, Homestead and installed component names")
    changed = [key for key, old in source["parts"].items() if target["parts"][key] != old]
    if len(changed) != 1 or components.parse(target["parts"][changed[0]]) <= components.parse(source["parts"][changed[0]]):
        raise ValueError("a successor must advance exactly one component of its approved baseline")
    return changed[0]


def kernel_preview(document, request, packages):
    """Exercise an unsigned HA baseline without granting install or upgrade evidence."""
    if set(request) != {"source", "target"}:
        raise ValueError("A kernel preview needs exactly two complete sets")
    source, target = request["source"], request["target"]
    versions = []
    for item in (source, target):
        supported(item)
        if set(item) != set(combinations.FIELDS) or item["topology"] != combinations.HA:
            raise ValueError("A kernel preview requires three servers")
        previous = next((r for r in combinations.rows(document) if r["id"] == combinations.identity(item)), None)
        version = packages.get("linux-image-" + item["host"]["kernel"])
        if not combinations.available(document, previous or item) or not combinations.valid_kernel_package_version(version):
            raise ValueError("A preview requires eligible releases and available kernel packages")
        versions.append(version)
    if transition(source, target) != "kernel":
        raise ValueError("Change only the kernel in a preview")
    return dict(request, kind="kernel-preview", kernel=dict(from_version=versions[0], to_version=versions[1]))


def validate_preview(receipt, trial, phase, run, revision):
    """Check ordinary release workloads and every reboot. Never eligible for an upgrade edge."""
    if (trial.get("kind") != "kernel-preview" or receipt.get("build") != "release" or phase != "upgrade"
            or trial["target"]["topology"] != combinations.HA or transition(trial["source"], trial["target"]) != "kernel"):
        raise ValueError("Expected a three-server kernel preview")
    _receipt_identity(receipt, trial, phase, run, revision, ("smoke",))
    guest = receipt["guests"]["smoke"]
    _guest_stages(guest, trial, phase, "smoke")
    _guest_checks(guest, trial["target"], "smoke")
    kernel_package_version([receipt], ("smoke",))


def kernel_plan(document, trial):
    source, target, pin = trial["source"], trial["target"], trial["kernel"]
    before, after = pin.get("from_version"), pin.get("to_version")
    if (set(trial) != {"source", "target", "kernel"} or set(source) != set(combinations.FIELDS)
            or set(target) != set(combinations.FIELDS) or set(pin) != {"from_version", "to_version"} or transition(source, target) != "kernel"
            or not all(combinations.valid_kernel_package_version(v) for v in (before, after))):
        raise ValueError("a kernel trial requires exact source and target revisions and one newer ABI")
    entries = {row["id"]: row for row in combinations.rows(document)}
    src = entries.get(combinations.identity(source))
    dst = entries.get(combinations.identity(target))
    if (not src or not combinations.available(document, src)
            or src.get("kernel_package_version", before) != before or not combinations.available_host(document, target["host"])):
        raise ValueError("the signed kernel rehearsal source or destination is no longer eligible")
    if dst:
        if (dst.get("withdrawn") or dst.get("kernel_package_version") != after
                or any(e["id"] == src["id"] for e in dst.get("kernel_upgrades_from", []))):
            raise ValueError("destination has different kernel evidence, is withdrawn, or already has this edge")
    elif parent(document, target):
        raise ValueError("the target kernel profile requires a platform upgrade first")
    return trial


def plan(document, target):
    """Replay the original combined fresh + upgrade planning contract for outstanding receipts."""
    if set(target) != set(combinations.FIELDS):
        raise ValueError("supply exactly parts, host, topology and homestead")
    supported(target)
    if any(row["id"] == combinations.identity(target) for row in combinations.rows(document)):
        raise ValueError("this combination has already been recorded")
    # Reuse the signed catalogue's withdrawal and known-bad rules, including kernel workarounds.
    if not combinations.available(document, target):
        raise ValueError("this combination contains a known-bad platform or host version")
    source = parent(document, target)
    if source:
        transition(source, target)
    return {"source": spec(source) if source else None, "target": target}


def can_refresh_install(document, row):
    # Legacy rows without a package revision may gain one with a new real
    # install. Existing edge evidence must not acquire an untested revision.
    return (not row.get("kernel_package_version") and not row.get("upgrades_from") and not row.get("kernel_upgrades_from")
            and not any(e["id"] == row["id"] for other in combinations.rows(document)
                        for key in ("upgrades_from", "kernel_upgrades_from") for e in other.get(key, [])))


def install_plan(document, target, package):
    if set(target) != set(combinations.FIELDS) or not combinations.valid_kernel_package_version(package):
        raise ValueError("An install rehearsal requires a complete target and its exact Ubuntu kernel package revision")
    supported(target)
    existing = next((r for r in combinations.rows(document) if r["id"] == combinations.identity(target)), None)
    if not combinations.available(document, existing or target):
        raise ValueError("This install set contains a withdrawn or known-bad release")
    if existing and not can_refresh_install(document, existing):
        raise ValueError("This install set already has evidence")
    return {"kind": "install", "source": None, "target": target, "kernel_package_version": package}


def edge_plan(document, source_id, target_id):
    rows = {row["id"]: row for row in combinations.rows(document)}
    src, dst = rows.get(source_id), rows.get(target_id)
    if not src or not dst or not all(combinations.available(document, r) for r in (src, dst)):
        raise ValueError("Both transition endpoints must be eligible, previously tested install sets")
    change = transition(src, dst)
    old, new = src.get("kernel_package_version"), dst.get("kernel_package_version")
    if not all(combinations.valid_kernel_package_version(v) for v in (old, new)) or (change != "kernel" and old != new):
        raise ValueError("A transition requires exact matching source and destination kernel package evidence")
    field = "kernel_upgrades_from" if change == "kernel" else "upgrades_from"
    if any(e["id"] == source_id for e in dst.get(field, [])):
        raise ValueError("This transition already has evidence")
    legacy = [r["id"] for section in combinations.SECTIONS if section != combinations.STATIC for r in document.get(section, [])]
    if target_id in legacy and (source_id not in legacy or (change != "kernel" and legacy.index(source_id) >= legacy.index(target_id))):
        raise ValueError("This edge cannot be represented in its destination's legacy catalogue format")
    trial = {"kind": "transition", "source": spec(src), "target": spec(dst), "kernel_package_version": new}
    if change == "kernel":
        trial["kernel"] = {"from_version": old, "to_version": new}
    return trial


def trial_phases(trial):
    """The trusted plan identifies exactly which claims its run can make."""
    kind = trial.get("kind")
    if kind is None:
        if "kind" in trial or set(trial) not in ({"source", "target"}, {"source", "target", "kernel"}):
            raise ValueError("Unrecognized legacy rehearsal plan")
        if trial["source"] is None and "kernel" in trial:
            raise ValueError("A kernel transition needs a source")
        return ("fresh", "upgrade") if trial["source"] is not None else ("fresh",)
    expected = {"kind", "source", "target", "kernel_package_version"}
    if not combinations.valid_kernel_package_version(trial.get("kernel_package_version")):
        raise ValueError("Exact kernel package revision is missing from the plan")
    if kind == "install" and trial.get("source") is None and set(trial) == expected:
        return ("fresh",)
    if kind == "transition" and trial.get("source") and set(trial) == (expected | ({"kernel"} if "kernel" in trial else set())):
        change = transition(trial["source"], trial["target"])
        if ("kernel" in trial) == (change == "kernel"):
            return ("upgrade",)
    raise ValueError("Unknown rehearsal type or phases")


def proof_trial(fixture, profile=None, kernel_packages=None):
    source = json.loads(fixture.read_text(encoding="utf-8"))
    update = source.pop("update")
    if profile and profile != "auto":
        distro, source["topology"] = PROFILES[profile]
        if distro not in source["parts"]:
            raise ValueError("the explicit proof fixture must pin the selected distribution")
    source["homestead"] = homestead_version.VERSION
    target = copy.deepcopy(source)
    if kernel_packages is not None:
        choices = sorted((p for p in kernel_packages if candidates.KERNEL.fullmatch(p)), key=candidates._numbers)
        if len(choices) < 2:
            raise ValueError("the kernel proof needs two published Ubuntu ABIs")
        before, after = choices[-2:]
        source["host"]["kernel"] = before.removeprefix("linux-image-")
        target["host"]["kernel"] = after.removeprefix("linux-image-")
        return {"source": source, "target": target, "kernel": {"from_version": kernel_packages[before], "to_version": kernel_packages[after]}}
    target["parts"].update(update)
    transition(source, target)
    return {"source": source, "target": target}


def checkout_plans(fixture, kernel_packages):
    single = proof_trial(fixture)
    vip = copy.deepcopy(single["source"])
    vip["parts"]["kube-vip"] = "0.11.2"
    transition(single["source"], vip)
    return {"fresh": single, "upgrade": single, "upgrade-kube-vip": {"source": single["source"], "target": vip},
            "fresh-ha3": proof_trial(fixture, "k3s-ha3"),
            "rolling-kernel-ha3": proof_trial(fixture, "k3s-ha3", kernel_packages)}


PROFILES = {"k3s-ha3": ("k3s", combinations.HA), "k3s-single": ("k3s", "single-node"),
            "rke2-single": ("rke2", "single-node")}
APPARMOR = "kernel.apparmor_restrict_unprivileged_unconfined"


def homestead_releases(fetch, token):
    """Use published Homestead releases, never a moving source branch or a catalogue asset."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    url = "https://api.github.com/repos/homestead-lab/homestead/releases"
    listed = json.loads(fetch(url + "?per_page=100", headers))
    # A busy dev channel can push the stable release off the first page.
    listed.append(json.loads(fetch(url + "/latest", headers)))
    channels = {"stable": [], "dev": []}
    for row in listed:
        tag = row.get("tag_name", "")
        if row.get("draft") or not row.get("published_at") or not re.fullmatch(r"v\d+\.\d+\.\d+(?:-dev\.[1-9]\d*)?", tag):
            continue
        prerelease = "-dev." in tag
        if bool(row.get("prerelease")) == prerelease:
            channels["dev" if prerelease else "stable"].append(tag[1:])
    return [v for releases in channels.values() for v in sorted(set(releases), key=candidates._numbers, reverse=True)[:2]]


def environments(fetch, token, package_index=None):
    releases = homestead_releases(fetch, token)
    packages = candidates.host_packages(fetch)
    if package_index is not None:
        package_index.update(packages)
    kernels = sorted((p.removeprefix("linux-image-") for p in packages if candidates.KERNEL.fullmatch(p)),
                     key=candidates._numbers, reverse=True)[:2]
    if not releases or not kernels:
        raise ValueError("No published Homestead release or supported Ubuntu kernel is available for discovery.")
    # Use the PR fixture's QEMU-compatible setting for the first latest-stack
    # attempt. Keep the Ubuntu default as a distinct, independently tested set.
    return [(release, {"os": "ubuntu", "release": "26.04", "arch": "amd64", "kernel": kernel, "sysctls": {APPARMOR: flag}})
            for flag in ("0", "1") for kernel in kernels for release in releases]


def available_versions(document, distro, fetch, token):
    result = {}
    for part in sorted({distro} | (parts.REGISTRY.keys() - parts.DISTRIBUTIONS.keys())):
        entries = document.get(parts.section(part), {}).get(part, [])
        bad = {e["version"].removeprefix("v") for e in entries if e["status"] == "bad"}
        releases = {v for v in candidates.releases(part, fetch, token) if v.removeprefix("v") not in bad}
        registration = parts.REGISTRY[part]
        if not releases and isinstance(registration.release, str):
            # A busy prerelease train can fill the first GitHub release page.
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            latest = json.loads(fetch(f"https://api.github.com/repos/{registration.release}/releases/latest", headers))
            version = latest.get("tag_name") or ""
            if not latest.get("draft") and not latest.get("prerelease") and registration.accepts(version) and version.removeprefix("v") not in bad:
                releases.add(version)
        result[part] = sorted(releases, key=components.parse, reverse=True)
        if not result[part]:
            raise ValueError(f"No eligible published {part} release was found.")
    return result


def candidates_for_profile(document, envs, topology, versions, turn, packages):
    """Rotate bounded families of complete install sets. No transition is implied."""
    records = {r["id"]: r for r in combinations.rows(document)}
    completed = {combinations.platform_identity(r, r["kernel_package_version"])
                 for r in [*records.values(), *combinations.check_conditional(document)] if r.get("kernel_package_version")}
    eligible = [r for r in reversed(list(records.values())) if r["topology"] == topology
                and r["parts"].keys() == versions.keys() and combinations.available(document, r)]
    latest = {k: choices[0] for k, choices in versions.items()}
    earlier = {k: choices[min(1, len(choices) - 1)] for k, choices in versions.items()}
    stacks = [latest] + [latest | {k: choices[1]} for k, choices in versions.items() if len(choices) > 1] + [earlier]
    lanes = []
    seen = set()

    def eligible_trials(targets):
        lane = []
        for target in targets:
            key = combinations.identity(target)
            version = packages.get("linux-image-" + target["host"]["kernel"])
            if key in seen or not version or combinations.platform_identity(target, version) in completed:
                continue
            try:
                candidate = install_plan(document, target, version)
            except ValueError:
                continue
            seen.add(key)
            lane.append(candidate)
        return lane

    def add(targets):
        if lane := eligible_trials(targets):
            lanes.append(lane)

    # On alternate visits to this layout try the complete latest platform set.
    # Reserve one place each for the most recent eligible stable/dev Homestead
    # environment. A broken latest set cannot consume the intervening visits.
    templates = [{"host": host, "homestead": release, "topology": topology, "parts": latest} for release, host in envs]
    primary, other_latest = {}, []
    for trial in eligible_trials(templates):
        channel = "dev" if "-dev." in trial["target"]["homestead"] else "stable"
        if channel not in primary:
            primary[channel] = trial
        else:
            other_latest.append(trial)
    if other_latest:
        lanes.append(other_latest)

    # Hold every platform pin and host setting fixed while changing just the ABI.
    kernels = dict.fromkeys(host["kernel"] for _, host in envs)
    add(spec(row) | {"host": row["host"] | {"kernel": abi}} for row in eligible for abi in kernels if abi != row["host"]["kernel"])
    # Cover independently reachable neighboring versions even if the recorded
    # set was not the latest promotion or no in-place migration is available.
    add(spec(row) | {"parts": row["parts"] | {part: successor}} for row in eligible
        for part, current in sorted(row["parts"].items()) if (successor := components.next_step(current, versions[part])))
    # Try a known working platform set on each new environment, and keep old
    # no-revision installs eligible for an independent exact requalification.
    add(spec(r) for r in eligible if not r.get("kernel_package_version"))
    if eligible:
        add(base | {"parts": eligible[0]["parts"]} for base in templates)
    add(base | {"parts": variant} for base in templates for variant in stacks[1:])
    if primary:
        slot = turn // 2 if lanes else turn
        if not lanes or turn % 2 == 0:
            return list(primary.values())[slot % len(primary)]
        turn = slot
    if not lanes:
        return None
    cycle, number = divmod(turn, len(lanes))
    return lanes[number][cycle % len(lanes[number])]


def optional_transition(document, day, profile):
    """Try one missing transition between previously signed sets per separate run."""
    layouts = {PROFILES["k3s-ha3"], PROFILES["rke2-single"]} if profile == "auto" else {PROFILES[profile]}
    rows = [r for r in combinations.rows(document) if r.get("kernel_package_version") and combinations.available(document, r)
            and any(distro in r["parts"] and r["topology"] == topology for distro, topology in layouts)]
    if rows:
        offset = day % len(rows)
        window = rows[offset:] + rows[:offset]
        for target in window[:4]:
            for source in reversed(window[-12:]):
                try:
                    return edge_plan(document, source["id"], target["id"])
                except ValueError:
                    continue
    return None


def discover(document, fetch=candidates._get, token="", day=None, profile="auto"):
    day = datetime.datetime.now(datetime.timezone.utc).date().toordinal() if day is None else day
    # Both k3s slots exercise three hosts. Keep the one-host fixture available
    # explicitly, and advance each distribution's own candidate rotation.
    if profile == "auto":
        cycle, slot = divmod(day, 3)
        profiles = ["k3s-ha3", "rke2-single"]
        if slot == 2:
            profiles.reverse()
    else:
        profiles = [profile]
    packages = {}
    envs = environments(fetch, token, packages)
    for name in profiles:
        turn = day if profile != "auto" else (2 * cycle + min(slot, 1) if name == "k3s-ha3" else cycle)
        distro, topology = PROFILES[name]
        versions = available_versions(document, distro, fetch, token)
        trial = candidates_for_profile(document, envs, topology, versions, turn, packages)
        if trial:
            return trial
    return None


def warning_trial(document, turn):
    """Pair a signed low-space recovery with independent rolling evidence. Never create an upgrade edge."""
    proven = {r["id"] for r in combinations.warning_rows(document)}
    pending = [r for r in reversed(combinations.check_conditional(document)) if r["id"] not in proven
               and combinations.available(document, r) and not combinations.installed_record(document, r)]
    if not pending:
        return None
    packages = candidates.host_packages()
    kernels = sorted((k for k in packages if candidates.KERNEL.fullmatch(k)),
                     key=lambda k: tuple(map(int, re.findall(r"\d+", k))), reverse=True)
    start = turn % len(pending)
    for row in pending[start:] + pending[:start]:
        target = spec(row)
        if packages.get("linux-image-" + target["host"]["kernel"]) != row["kernel_package_version"]:
            continue
        for name in kernels:
            source = dict(target, host=dict(target["host"], kernel=name.removeprefix("linux-image-")))
            if not combinations.kernel_pair(source, target):
                continue
            try:
                trial = kernel_preview(document, dict(source=source, target=target), packages)
            except ValueError:
                continue
            return dict(trial, warning_id=row["id"])
    return None


def scheduled_trial(document, mode, today, token, profile):
    """The main-branch timer dispatches dev once a day without specifying a mode."""
    # Leave the other daily slots and the weekly transition slot available even if a roll keeps failing.
    if mode == "auto" and profile in ("auto", "k3s-ha3") and today.weekday() in (1, 4):
        trial = warning_trial(document, today.toordinal() // 7 * 2 + int(today.weekday() == 4))
        if trial:
            return trial
    if mode == "transition" or (mode == "auto" and today.weekday() == 6):
        trial = optional_transition(document, today.toordinal(), profile)
        if trial or mode == "transition":
            return trial
    return discover(document, token=token, day=today.toordinal(), profile=profile)


def markers(value):
    return isinstance(value, dict) and all(value.get(mode, {}).get("verified") is True for mode in ("rwo", "rwx"))


def kernel_package_version(receipts, prefixes=RESTARTS):
    """Return the revision observed for the running kernel on every guest, or None for legacy receipts."""
    if not any("kernel_packages" in g for r in receipts for g in r["guests"].values()):
        if any("kernel" in r["trial"] for r in receipts):
            raise ValueError("kernel trials require observed source and target package revisions")
        return None
    versions = set()
    for receipt in receipts:
        ha = receipt["trial"]["target"]["topology"] == combinations.HA
        for prefix in prefixes:
            guest = receipt["guests"][prefix]
            observed = guest.get("kernel_packages")
            stages = ("before", "after", "after_restart")
            if not isinstance(observed, dict) or observed.keys() != set(stages):
                raise ValueError("Kernel package evidence is missing for a rehearsal stage.")
            for stage in stages:
                machines = {r["address"] for r in guest["nodes_" + stage]} if ha else {"single-node"}
                packages = observed[stage]
                if (not isinstance(packages, dict) or packages.keys() != machines
                        or not all(combinations.valid_kernel_package_version(v) for v in packages.values())):
                    raise ValueError("Each rehearsal machine must report its installed kernel package revision.")
                pin = receipt["trial"].get("kernel")
                if pin:
                    before = receipt["phase"] == "upgrade" and stage == "before"
                    if set(packages.values()) != {pin["from_version" if before else "to_version"]}:
                        raise ValueError("observed kernel packages differ from the planned exact revisions")
                    if before:
                        continue
                versions.update(packages.values())
    if len(versions) != 1:
        raise ValueError("The rehearsal machines or phases ran different kernel package revisions.")
    return versions.pop()


def verify_ha(guest, initial, target, prefix):
    identities, boots = None, None
    for stage, expected in (("nodes_before", initial), ("nodes_after", target), ("nodes_after_restart", target)):
        rows = guest.get(stage)
        if not isinstance(rows, list) or len(rows) != 3:
            raise ValueError(f"{stage} must prove all three HA servers")
        if any(not isinstance(row, dict) or row.get("ready") is not True or row.get("role") != "server"
               or row.get("kubelet") != expected["parts"]["k3s"] or row.get("host") != expected["host"] for row in rows):
            raise ValueError("Every HA server must be Ready at the requested host and distribution versions")
        for key in ("name", "uid", "machine_id", "boot_id", "address"):
            values = [r.get(key) for r in rows]
            if not all(isinstance(v, str) and v.strip() for v in values) or len(set(values)) != 3:
                raise ValueError(f"All three HA servers need distinct observed {key} values")
        for row in rows:
            ipaddress.IPv4Address(row["address"])
        observed = {r["name"]: (r["uid"], r["machine_id"], r["address"]) for r in rows}
        current_boots = {r["boot_id"] for r in rows}
        if identities is not None and identities != observed:
            raise ValueError("HA node identities changed during the rehearsal")
        if stage == "nodes_after_restart" and current_boots & boots:
            raise ValueError("Each of the three HA servers must complete the unclean restart")
        identities, boots = observed, current_boots
    if prefix == "pressure" and (not isinstance(guest.get("pressure_nodes"), list)
                                 or sorted(guest["pressure_nodes"]) != sorted(identities)):
        raise ValueError("Longhorn disk pressure must be observed on all three HA servers")


def verify_roll(guest, trial):
    src, dst, pins = trial["source"], trial["target"], trial.get("kernel", {})
    ha = dst["topology"] == combinations.HA
    keys = {r["address"] for r in guest["nodes_before"]} if ha else {"single-node"}
    steps = guest.get("kernel_roll")
    if not isinstance(steps, list) or len(steps) != len(keys):
        raise ValueError("each host needs one kernel reboot")
    done, boots, previous, volume_ids = set(), set(), None, None
    for step in steps:
        node, left, right = step.get("node"), step.get("before"), step.get("after")
        if (node not in keys - done or not isinstance(left, dict) or not isinstance(right, dict)
                or set(left) != keys or set(right) != keys or (previous is not None and left != previous)):
            raise ValueError("the rolling kernel rehearsal skipped a host or lost continuity")
        for k in keys:
            old, new = left[k], right[k]
            if not all(old.get(i) and old[i] == new.get(i) for i in ("uid", "machine_id")):
                raise ValueError("a rolling kernel host changed identity")
            for state, upgraded in ((old, k in done), (new, k in done or k == node)):
                expected = dst if upgraded else src
                if (state.get("ready") is not True or not state.get("boot_id") or state.get("host") != expected["host"]
                        or state.get("package") != pins.get("to_version" if upgraded else "from_version")):
                    raise ValueError("rolling reboot observations differ from the exact running kernel or host")
            if k == node:
                if new["boot_id"] == old["boot_id"] or new["boot_id"] in boots | {v["boot_id"] for v in left.values()}:
                    raise ValueError("the selected kernel host must complete a new boot")
            elif old != new:
                raise ValueError("an untouched peer restarted or changed during the rolling upgrade")
        for field in ("uid", "machine_id", "boot_id"):
            if len({s[field] for s in right.values()}) != len(keys) or len({s[field] for s in left.values()}) != len(keys):
                raise ValueError("rolling reboot evidence repeats a host identity")
        boots.update(s["boot_id"] for group in (left, right) for s in group.values())
        if ha:
            quorum = step.get("quorum") or {}
            if ({quorum.get("writer"), quorum.get("reader")} != keys - {node} or quorum.get("offline") != node
                    or not quorum.get("uid") or not quorum.get("nonce") or quorum["nonce"] != quorum.get("read_nonce")):
                raise ValueError("both surviving HA peers must commit and read a quorum write while the selected server is down")
        if not markers(step.get("volumes")):
            raise ValueError("both original workloads must read their files before proceeding")
        for stage in ("storage_before", "storage_after"):
            storage = step.get(stage)
            if not isinstance(storage, dict) or set(storage) != {"rwo", "rwx"}:
                raise ValueError("both original volumes need verified healthy replicas")
            for data in storage.values():
                copies, desired = data.get("copies"), data.get("desired")
                names = {r["name"] for r in guest["nodes_before"]} if ha else None
                if (not data.get("uid") or not isinstance(copies, list) or type(desired) is not int
                        or len(set(copies)) != len(copies) or len(copies) != desired or desired < (2 if ha else 1)
                        or (names is not None and not set(copies) <= names)):
                    raise ValueError("both volumes need all desired independent healthy copies")
            identities = {mode: data["uid"] for mode, data in storage.items()}
            if len(set(identities.values())) != 2 or (volume_ids and identities != volume_ids):
                raise ValueError("original volumes changed between rolling kernel steps")
            volume_ids = identities
        previous = right
        done.add(node)
    if ha:
        for snapshots, stage in ((steps[0]["before"], "nodes_before"), (steps[-1]["after"], "nodes_after")):
            for r in guest[stage]:
                if any(r[k] != snapshots[r["address"]][k] for k in ("uid", "machine_id", "boot_id")):
                    raise ValueError("rolling identities differ from the observed HA installation")


def _receipt_identity(receipt, trial, phase, run, revision, prefixes=RESTARTS):
    if (receipt.get("trial") != trial or receipt.get("phase") != phase or receipt.get("run") != run
            or receipt.get("revision") != revision or set(receipt.get("guests", {})) != set(prefixes)):
        raise ValueError("receipt does not match the requested combination, phase, run and revision")


def _guest_stages(g, trial, phase, prefix):
    target, source = trial["target"], trial["source"]
    if "error" in g:
        raise ValueError(f"{prefix} {phase} guest failed: {g['error']}")
    initial = source if phase == "upgrade" else target
    if g.get("before") != initial or g.get("after") != target or g.get("after_restart") != target:
        raise ValueError("observed platform and host must match exactly before and after the operation and reboot")
    if target["topology"] == combinations.HA:
        verify_ha(g, initial, target, prefix)
    if phase == "upgrade":
        changed = transition(source, target)
        edge = g.get("operation", {})
        if changed == "kernel":
            verify_roll(g, trial)
        elif (not edge.get("id") or edge.get("status") != "succeeded" or edge.get("component") != changed
                or edge.get("from") != source["parts"][changed] or edge.get("to") != target["parts"][changed]):
            raise ValueError("the exact in-place product upgrade must succeed")
        if not all(markers(g.get(stage)) for stage in ("before_upgrade", "after_upgrade", "after_upgrade_restart")):
            raise ValueError("the exact in-place product upgrade and original volume reads must succeed")


def _guest_checks(g, target, prefix):
    reboot = RESTARTS[prefix]
    rows = g.get("checks", [])
    needed = {reboot}
    if prefix == "smoke":
        needed |= SMOKE
        for part in target["parts"]:
            for check in parts.REGISTRY[part].checks:
                if check not in {"homestead", *RESTARTS.values()}:
                    needed.add("network-" + part if check == "platform-network" else check)
    checks = {r.get("check"): r for r in rows}
    if (len(checks) != len(rows) or not needed <= checks.keys() or any(r.get("passed") is not True for r in rows)
            or not markers(checks[reboot].get("before_restart")) or not markers(checks[reboot].get("volumes"))):
        raise ValueError("all workload checks and original RWO/RWX markers must pass")


def validate_receipt(receipt, trial, phase, run, revision):
    if "control" in receipt:
        raise ValueError("PR validator controls cannot certify an installation or a transition")
    _receipt_identity(receipt, trial, phase, run, revision)
    if phase not in trial_phases(trial):
        raise ValueError("This phase was not authorized by the rehearsal plan")
    for prefix in RESTARTS:
        guest = receipt["guests"][prefix]
        _guest_stages(guest, trial, phase, prefix)
        _guest_checks(guest, trial["target"], prefix)
    package = kernel_package_version([receipt])
    if trial.get("kind") and package != trial["kernel_package_version"]:
        raise ValueError("The observed running kernel package differs from the pinned rehearsal revision")


def conditional_record(receipt, trial, run, revision):
    """A failed, trusted fresh HA run can prove normal operation and recovery only."""
    _receipt_identity(receipt, trial, "fresh", run, revision)
    target = trial["target"]
    supported(target)
    if (receipt.get("build") != "release" or "control" in receipt or target["topology"] != combinations.HA
            or trial.get("kind") != "install" or trial.get("source") is not None
            or set(trial) != {"source", "target", "kind", "kernel_package_version"}
            or not combinations.valid_kernel_package_version(trial["kernel_package_version"])
            or kernel_package_version([receipt]) != trial["kernel_package_version"]):
        raise ValueError("A conditional result needs an exact three-server release install")
    guests = receipt["guests"]
    for prefix in RESTARTS:
        _guest_stages(guests[prefix], trial, "fresh", prefix)
    _guest_checks(guests["smoke"], target, "smoke")
    checks = guests["pressure"]["checks"]
    if len(checks) != 2 or any(c.get("blocked_by") for c in checks):
        raise ValueError("The low-space restart must be the only failure")
    reboot, relief = checks
    if (reboot["check"] != "disk-pressure-restart" or reboot["passed"] is not False
            or type(reboot.get("seconds")) is not int or reboot["seconds"] < 600
            or not reboot["detail"].startswith("readers to verify their original volume markers did not happen within 10 minutes")
            or relief["check"] != "pressure-relief" or relief["passed"] is not True
            or not re.fullmatch(r"[0-9]{1,2}", str(relief.get("restored_free_space_floor")))
            or int(relief["restored_free_space_floor"]) >= 99):
        raise ValueError("Only a complete marker timeout followed by verified recovery can qualify")
    qualification_pressure._readers(reboot["before_restart"], passed=True)
    qualification_pressure._readers(reboot["volumes"], passed=False)
    qualification_pressure._readers(relief["volumes"], passed=True)
    blocked = sorted(k for k, v in reboot["volumes"].items() if not v["verified"])
    if not blocked or any("container not found" not in reboot["volumes"][k]["detail"] for k in blocked):
        raise ValueError("The original readers must be unavailable, never reporting changed data")
    row = {**target, "kernel_package_version": trial["kernel_package_version"], "install_run": run,
           "blocked_volumes": blocked, "recovery_seconds": relief["elapsed_seconds"]}
    row["id"] = combinations.conditional_id(row)
    combinations.check_conditional({combinations.CONDITIONAL: [row]})
    return row


def qualify_checkout(receipt, trial, phase, run, revision, control):
    """Check the PR validator controls. A pressure-control success is still a failed candidate."""
    prefixes = RESTARTS if control == "pressure" else ("smoke",)
    _receipt_identity(receipt, trial, phase, run, revision, prefixes)
    if (control not in ("pressure", "ordinary") or receipt.get("control") != control
            or receipt.get("build") != "checkout" or not combinations.RUN.fullmatch(run)
            or not re.fullmatch(r"[0-9a-f]{40}", revision) or phase not in ("fresh", "upgrade")):
        raise ValueError("Only an exact checkout rehearsal can qualify the PR validator")
    guests = receipt["guests"]
    target = trial["target"]
    if phase == "upgrade" and "kernel" not in trial:
        part = transition(trial["source"], target)
        upstream = parts.REGISTRY[part].release
        sources = ((upstream[0],) if isinstance(upstream, tuple) else
                   (components.GITHUB.format(upstream), f"https://github.com/{upstream}/releases?q=prerelease%3Afalse"))
        for g in guests.values():
            refusal = (g.get("operation") or {}).get("validated_only_refusal") or {}
            inventory = refusal.get("inventory") or {}
            if (refusal.get("status") != 400 or refusal.get("upgrade_started") is not False
                    or inventory.get("source") not in sources or inventory.get("target") != target["parts"][part]
                    or inventory.get("installed") != trial["source"]["parts"][part]
                    or not (refusal.get("reason") or "").startswith(("No signed tested combination matches this update on this cluster.",
                                                                     "The tested combination differs from the review."))):
                detail = ": " + g["error"] if g.get("error") else ""
                raise ValueError("Validated only must refuse the published unreviewed upgrade before the Custom rehearsal" + detail)
    if kernel_package_version([receipt], prefixes) is None:
        raise ValueError("The checkout control requires observed kernel package revisions")
    _guest_stages(guests["smoke"], trial, phase, "smoke")
    _guest_checks(guests["smoke"], target, "smoke")
    if control == "ordinary":
        return "ordinary-positive"
    if target["parts"].get("longhorn") != "v1.13.0" or phase != "fresh" or target["topology"] != "single-node":
        raise ValueError("The designated negative control requires the fresh, single-host Longhorn v1.13.0 fixture")
    pressure = guests["pressure"]
    _guest_stages(pressure, trial, phase, "pressure")
    qualification_pressure.verify(pressure)
    if (pressure.get("after_relief") != target
            or pressure.get("kernel_packages_after_relief") != pressure["kernel_packages"]["after_restart"]):
        raise ValueError("The same exact stack and kernel must be observed after the original files recover")
    control = pressure["pressure_control"]
    if len(control["blocked"]["boots"]) != 1:
        raise ValueError("A single-node control must use one guest")
    return "negative-control"


def qualification_summary(plans, files, run, revision, attempt):
    if set(plans) != CHECKOUT_PHASES.keys() or set(files) != plans.keys():
        raise ValueError("Every PR validator control requires its own receipt")
    baseline = plans["fresh"]
    vip, ha, rolling = (plans[key] for key in ("upgrade-kube-vip", "fresh-ha3", "rolling-kernel-ha3"))
    if (plans["upgrade"] != baseline or baseline["target"]["topology"] != "single-node"
            or transition(baseline["source"], baseline["target"]) != "cdi"
            or vip["source"] != baseline["source"] or transition(vip["source"], vip["target"]) != "kube-vip"
            or ha != {key: dict(value, topology=combinations.HA) for key, value in baseline.items()}
            or rolling["target"]["topology"] != combinations.HA or not rolling.get("kernel")
            or transition(rolling["source"], rolling["target"]) != "kernel"
            or rolling["source"]["parts"] != ha["source"]["parts"]):
        raise ValueError("The validator must exercise the CDI, kube-vip, and three-server rolling kernel paths")
    outcomes = {}
    for role, phase in CHECKOUT_PHASES.items():
        trial, receipt = plans[role], files[role]
        if receipt.get("attempt") != attempt:
            raise ValueError("A checkout control belongs to a different run attempt")
        outcomes[role] = qualify_checkout(receipt, trial, phase, run, revision, "pressure" if role == "fresh" else "ordinary")
    return outcomes


def record(document, trial, receipts, run, revision):
    if not combinations.RUN.fullmatch(run) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("record requires a GitHub Actions run and its checked-out revision")
    if any(r.get("build") != "release" for r in receipts):
        raise ValueError("only published releases can certify a combination")
    kind, is_kernel = trial.get("kind"), "kernel" in trial
    required = set(trial_phases(trial))
    if kind == "install":
        expected = install_plan(document, trial["target"], trial["kernel_package_version"])
    elif kind == "transition":
        expected = edge_plan(document, combinations.identity(trial["source"]), combinations.identity(trial["target"]))
    else:
        expected = kernel_plan(document, trial) if is_kernel else plan(document, trial["target"])
    if trial != expected:
        raise ValueError("the approved baseline changed; rehearse against its replacement")
    if len(receipts) != len(required) or {r.get("phase") for r in receipts} != required:
        raise ValueError("missing or duplicate rehearsal phase")
    for receipt in receipts:
        validate_receipt(receipt, trial, receipt["phase"], run, revision)
    result = copy.deepcopy(document)
    target = trial["target"]
    edge = [{"id": combinations.identity(trial["source"]), "run": run}] if trial["source"] and not is_kernel else []
    now = datetime.datetime.now(datetime.timezone.utc)
    row = {**target, "id": combinations.identity(target), "install_run": run, "tested": now.date().isoformat(),
           "upgrades_from": edge}
    version = kernel_package_version(receipts)
    if version is not None:
        row["kernel_package_version"] = version
    existing = next((r for r in combinations.rows(result) if r["id"] == row["id"]), None)
    if existing:
        if kind == "install":
            existing.update(install_run=run, tested=row["tested"], kernel_package_version=version)
        if kind == "transition" and not is_kernel:
            existing["upgrades_from"].extend(edge)
        row = existing
    elif kind == "install":
        result.setdefault(combinations.STATIC, []).append(row)
    else:
        previous = combinations.last_promotion(document, target)
        if previous:
            row["supersedes"] = previous["id"]
        result.setdefault(combinations.section(target["topology"]), []).append(row)
    if is_kernel:
        row.setdefault("kernel_upgrades_from", []).append({"id": combinations.identity(trial["source"]), "run": run, **trial["kernel"]})
    result["generated"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    result.pop("signature", None)
    return combinations.check(result, signing=True)


def rolling_evidence(row, receipt, trial, run, revision, tested):
    """A preview only proves the rolling half of a guarded compatibility verdict."""
    validate_preview(receipt, trial, "upgrade", run, revision)
    target = trial["target"]
    if ("control" in receipt or run == row["install_run"] or trial.get("warning_id", row["id"]) != row["id"]
            or combinations.platform_identity(target, trial["kernel"]["to_version"]) !=
               combinations.platform_identity(row, row["kernel_package_version"])
            or any(not str(s.get("homestead_pod", "")).startswith("pod/homestead-")
                   for s in receipt["guests"]["smoke"]["kernel_roll"])):
        raise ValueError("Rolling evidence must verify the same platform and Homestead readiness after every restart")
    return dict(id=row["id"], rolling_run=run, tested=tested, rolling_homestead=target["homestead"])


def append_warning(document, evidence):
    result = copy.deepcopy(document)
    row = next((r for r in combinations.check_conditional(result) if r["id"] == evidence["id"]), None)
    if not row or not combinations.available(result, row) or combinations.installed_record(result, row):
        raise ValueError("No eligible signed low-space result matches the rolling test")
    result.setdefault(combinations.WARNINGS, []).append(evidence)
    result["generated"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    result.pop("signature", None)
    return combinations.check(result, signing=True)


def append_conditional(document, row):
    result = copy.deepcopy(document)
    if not combinations.available(result, row) or combinations.installed_record(result, row):
        raise ValueError("This set is blocked or already fully tested.")
    rows = result.setdefault(combinations.CONDITIONAL, [])
    signature = combinations.platform_identity(row, row["kernel_package_version"])
    if any(combinations.platform_identity(r, r["kernel_package_version"]) == signature for r in rows):
        raise ValueError("This conditional platform is already recorded.")
    rows.append(row)
    result["generated"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    result.pop("signature", None)
    return combinations.check(result, signing=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["plan", "record", "record-conditional", "plan-controls", "qualify-controls"])
    parser.add_argument("--profile", choices=["auto", *PROFILES], default="auto", help="daily layout, or auto to rotate all supported layouts")
    parser.add_argument("--data", type=pathlib.Path, default=DATA)
    parser.add_argument("--receipts", type=pathlib.Path)
    parser.add_argument("--proof-fixture", type=pathlib.Path, help="read-only pull request trial, never recorded")
    parser.add_argument("--kernel-proof", action="store_true", help="rehearse two published Ubuntu ABIs with the checkout fixture")
    parser.add_argument("--mode", choices=("auto", "install", "transition", "kernel-preview"), default="install")
    args = parser.parse_args()
    document = json.loads(args.data.read_text(encoding="utf-8"))
    combinations.check(document)
    if args.command == "plan-controls":
        print(json.dumps(checkout_plans(args.proof_fixture, candidates.host_packages()), separators=(",", ":")))
    elif args.command == "qualify-controls":
        if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
            parser.error("the validator control summary is only for a pull request")
        attempt = int(os.environ["GITHUB_RUN_ATTEMPT"])
        paths = {role: args.receipts / f"pr-validator-{attempt}-{role}" / "combination-receipt.json" for role in CHECKOUT_PHASES}
        files = {role: json.loads(path.read_bytes()) for role, path in paths.items()}
        outcomes = qualification_summary(json.loads(os.environ["CHECKOUT_PLANS"]), files, os.environ["RUN_URL"],
                                         os.environ["TEST_REVISION"], attempt)
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            print("## PR validator controls\n", file=summary)
            for role, outcome in outcomes.items():
                description = ("Ordinary rehearsal passed. Longhorn pressure failure rejected and both files recovered."
                               if outcome == "negative-control" else "All ordinary workload and power-cut checks passed.")
                print(f"- **{role}** — {description}", file=summary)
            print("\nThese results qualify the checkout validator. Publishing a combination requires a separate release rehearsal.", file=summary)
    elif args.command == "plan":
        explicit = os.getenv("COMBINATION", "").strip()
        if args.proof_fixture:
            trial = proof_trial(args.proof_fixture, args.profile, candidates.host_packages() if args.kernel_proof else None)
        else:
            if args.mode == "kernel-preview":
                if not explicit:
                    parser.error("Supply source and target sets to preview a kernel upgrade")
                trial = kernel_preview(document, json.loads(explicit), candidates.host_packages())
            elif explicit:
                request = json.loads(explicit)
                if args.mode == "transition":
                    if set(request) != {"source_id", "target_id"}:
                        parser.error("an optional transition takes the two signed source_id and target_id values")
                    trial = edge_plan(document, request["source_id"], request["target_id"])
                elif "kernel" in request:
                    trial = kernel_plan(document, request)  # Existing explicit, combined kernel proof request.
                else:
                    packages = candidates.host_packages()
                    trial = install_plan(document, request, packages.get("linux-image-" + request["host"]["kernel"]))
            else:
                today = datetime.datetime.now(datetime.timezone.utc).date()
                trial = scheduled_trial(document, args.mode, today, os.getenv("GH_TOKEN", ""), args.profile)
        print(json.dumps(trial, separators=(",", ":")))
    else:
        trial = json.loads(os.environ["TRIAL"])
        receipts = [json.loads(p.read_text()) for p in args.receipts.rglob("combination-receipt.json")]
        if args.command == "record-conditional":
            if len(receipts) != 1 or receipts[0].get("attempt") != int(os.environ["GITHUB_RUN_ATTEMPT"]):
                raise ValueError("A conditional result needs the exact failed installation receipt.")
            row = conditional_record(receipts[0], trial, os.environ["RUN_URL"], os.environ["TEST_REVISION"])
            result = append_conditional(document, row)
        elif trial.get("warning_id"):
            if len(receipts) != 1 or receipts[0].get("attempt") != int(os.environ["GITHUB_RUN_ATTEMPT"]):
                raise ValueError("Expected the current rolling rehearsal")
            row = next(r for r in combinations.check_conditional(document) if r["id"] == trial["warning_id"])
            evidence = rolling_evidence(row, receipts[0], trial, os.environ["RUN_URL"], os.environ["TEST_REVISION"],
                                        datetime.datetime.now(datetime.timezone.utc).date().isoformat())
            result = append_warning(document, evidence)
        else:
            result = record(document, trial, receipts, os.environ["RUN_URL"], os.environ["TEST_REVISION"])
        args.data.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
