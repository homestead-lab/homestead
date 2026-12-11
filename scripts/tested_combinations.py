"""Discover one-component successors to approved profiles and verify combination receipts."""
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
    if set(target) != set(combinations.FIELDS):
        raise ValueError("supply exactly parts, host, topology and homestead")
    supported(target)
    if any(row["id"] == combinations.identity(target) for row in combinations.rows(document)):
        raise ValueError("this combination has already been recorded")
    # Reuse the signed catalogue's withdrawal and known-bad rules, including kernel workarounds.
    candidate = dict(target, id=combinations.identity(target))
    if not parent({**document, combinations.section(target["topology"]): [candidate]}, target):
        raise ValueError("this combination contains a known-bad platform or host version")
    source = parent(document, target)
    if source:
        transition(source, target)
    return {"source": spec(source) if source else None, "target": target}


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
    return [(release, {"os": "ubuntu", "release": "26.04", "arch": "amd64", "kernel": kernel, "sysctls": {APPARMOR: flag}})
            for flag in ("1", "0") for kernel in kernels for release in releases]


def available_versions(document, distro, fetch, token):
    result = {}
    for part in sorted({distro} | (parts.REGISTRY.keys() - parts.DISTRIBUTIONS.keys())):
        entries = document.get(parts.section(part), {}).get(part, [])
        bad = {e["version"].removeprefix("v") for e in entries if e["status"] == "bad"}
        releases = {v for v in candidates.releases(part, fetch, token) if v.removeprefix("v") not in bad}
        result[part] = sorted(releases, key=components.parse, reverse=True)
        if not result[part]:
            raise ValueError(f"No eligible published {part} release was found.")
    return result


def kernel_neighbors(document, envs, baselines, recorded, packages):
    """Boot each approved stack on a published neighboring ABI, keeping every other pin and setting."""
    # The release feed repeats each ABI for different Homestead releases and AppArmor settings.
    hosts = dict.fromkeys((h["os"], h["release"], h["arch"], h["kernel"]) for _, h in envs)
    neighbors = {}
    for src in baselines:
        host = src["host"]
        for os_name, release, arch, kernel in hosts:
            if (os_name, release, arch) != (host["os"], host["release"], host["arch"]) or kernel == host["kernel"]:
                continue
            target = spec(src) | {"host": host | {"kernel": kernel}}
            key = combinations.identity(target)
            if not combinations.available_host(document, target["host"]):
                continue
            before = packages.get("linux-image-" + host["kernel"])
            after = packages.get("linux-image-" + kernel)
            if before and after and combinations.kernel_pair(src, target):
                trial = {"source": spec(src), "target": target, "kernel": {"from_version": before, "to_version": after}}
                try:
                    kernel_plan(document, trial)
                except ValueError:
                    continue
                neighbors.setdefault(key, []).append(trial)
            elif key not in recorded and key not in neighbors and not parent(document, target):
                neighbors[key] = [plan(document, target)]
    return neighbors


def candidates_for_profile(document, envs, topology, versions, turn, packages=None):
    """Give kernel neighbors, platform successors and new environments separate daily slots."""
    records = combinations.rows(document)
    recorded = {r["id"] for r in records}
    baselines = []
    for row in reversed(records):
        if (row["topology"] != topology or row["parts"].keys() != versions.keys() or row.get("withdrawn")
                or not combinations.installed_record(document, row)):
            continue
        try:
            supported(row)
        except ValueError:
            continue
        baselines.append(row)
    neighbors = kernel_neighbors(document, envs, baselines, recorded, packages or {})
    upgrades = []
    for src in baselines:
        if parent(document, src) != src:
            continue
        for key, current in sorted(src["parts"].items()):
            upcoming = components.next_step(current, versions[key])
            if upcoming:
                target = spec(src) | {"parts": src["parts"] | {key: upcoming}}
                if combinations.identity(target) not in recorded:
                    upgrades.append(target)
    newest = {k: values[0] for k, values in versions.items()}
    # A passing stack on another host profile is useful seed material, but it still needs a fresh full trial.
    compatible = next((r["parts"] for r in reversed(records) if r["parts"].keys() == versions.keys()
                       and parent(document, r) == r and all(v in versions[p] for p, v in r["parts"].items())), None)
    # Even with no prior approvals, a broken latest release must not monopolise the daily slot.
    # Try the prior eligible release of each part individually, plus a conservative all-previous seed.
    seeds = [newest]
    if compatible and compatible != newest:
        seeds.insert(0, compatible)
    for part, choices in versions.items():
        if len(choices) > 1:
            seeds.append(newest | {part: choices[1]})
    earlier = {k: values[min(1, len(values)-1)] for k, values in versions.items()}
    if earlier not in seeds:
        seeds.append(earlier)
    fresh = []
    for release, host in envs:
        base = {"host": host, "homestead": release, "topology": topology, "parts": newest}
        if parent(document, base):
            continue
        # The signed bad-kernel entry can allow the exact workaround in the later host variant.
        if not combinations.available_host(document, host):
            continue
        options = []
        for pins in seeds:
            target = base | {"parts": pins}
            key = combinations.identity(target)
            if key not in recorded and key not in neighbors:
                options.append(target)
        if options:
            fresh.append(options)
    lanes = [lane for lane in (list(neighbors.values()), [[t] for t in upgrades], fresh) if lane]
    if not lanes:
        return None
    slot, lane_number = divmod(turn, len(lanes))
    lane = lanes[lane_number]
    cycle, index = divmod(slot, len(lane))
    options = lane[index]
    pick = options[(cycle + index) % len(options)]
    return pick if "target" in pick else plan(document, pick)


def discover(document, fetch=candidates._get, token="", day=None, profile="auto"):
    day = datetime.datetime.now(datetime.timezone.utc).date().toordinal() if day is None else day
    profiles = list(PROFILES) if profile == "auto" else [profile]
    turn, offset = divmod(day, len(profiles))
    packages = {}
    envs = environments(fetch, token, packages)
    for name in profiles[offset:] + profiles[:offset]:
        distro, topology = PROFILES[name]
        versions = available_versions(document, distro, fetch, token)
        trial = candidates_for_profile(document, envs, topology, versions, turn, packages)
        if trial:
            return trial
    return None


def markers(value):
    return isinstance(value, dict) and all(value.get(mode, {}).get("verified") is True for mode in ("rwo", "rwx"))


def kernel_package_version(receipts):
    """Return the revision observed for the running kernel on every guest, or None for legacy receipts."""
    if not any("kernel_packages" in g for r in receipts for g in r["guests"].values()):
        if any("kernel" in r["trial"] for r in receipts):
            raise ValueError("kernel trials require observed source and target package revisions")
        return None
    versions = set()
    for receipt in receipts:
        ha = receipt["trial"]["target"]["topology"] == combinations.HA
        for prefix in RESTARTS:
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


def _receipt_identity(receipt, trial, phase, run, revision):
    if (receipt.get("trial") != trial or receipt.get("phase") != phase or receipt.get("run") != run
            or receipt.get("revision") != revision or set(receipt.get("guests", {})) != RESTARTS.keys()):
        raise ValueError("receipt does not match the requested combination, phase, run and revision")


def _guest_stages(g, trial, phase, prefix, *, last_edge_read="after_upgrade_restart"):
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
        if not all(markers(g.get(stage)) for stage in ("before_upgrade", "after_upgrade", last_edge_read)):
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
    _receipt_identity(receipt, trial, phase, run, revision)
    for prefix in RESTARTS:
        guest = receipt["guests"][prefix]
        _guest_stages(guest, trial, phase, prefix)
        _guest_checks(guest, trial["target"], prefix)
    kernel_package_version([receipt])


def qualify_checkout(receipt, trial, phase, run, revision):
    """Check the PR validator controls. A pressure-control success is still a failed candidate."""
    _receipt_identity(receipt, trial, phase, run, revision)
    if (receipt.get("build") != "checkout" or not combinations.RUN.fullmatch(run)
            or not re.fullmatch(r"[0-9a-f]{40}", revision) or phase not in ("fresh", "upgrade")):
        raise ValueError("Only an exact checkout rehearsal can qualify the PR validator")
    guests = receipt["guests"]
    target = trial["target"]
    if phase == "upgrade" and "kernel" not in trial:
        for g in guests.values():
            refusal = (g.get("operation") or {}).get("validated_only_refusal") or {}
            if (refusal.get("status") != 400 or refusal.get("upgrade_started") is not False
                    or not (refusal.get("reason") or "").startswith(("No tested upgrade path matches this cluster.",
                                                                     "The tested combination differs from the review."))):
                raise ValueError("Validated only must refuse the unreviewed upgrade before the Custom rehearsal")
    if kernel_package_version([receipt]) is None:
        raise ValueError("The checkout control requires observed kernel package revisions")
    pressure = guests["pressure"]
    if not any(row.get("check") == RESTARTS["pressure"] and row.get("passed") is False for row in pressure.get("checks", [])):
        validate_receipt(receipt, trial, phase, run, revision)
        return "qualified-positive"
    if target["parts"].get("longhorn") != "v1.13.0":
        raise ValueError("This negative control only applies to the pinned Longhorn v1.13.0 failure")
    _guest_stages(guests["smoke"], trial, phase, "smoke")
    _guest_checks(guests["smoke"], target, "smoke")
    _guest_stages(pressure, trial, phase, "pressure", last_edge_read="after_upgrade_relief")
    qualification_pressure.verify(pressure)
    if (pressure.get("after_relief") != target
            or pressure.get("kernel_packages_after_relief") != pressure["kernel_packages"]["after_restart"]):
        raise ValueError("The same exact stack and kernel must be observed after the original files recover")
    control = pressure["pressure_control"]
    if target["topology"] == combinations.HA:
        nodes = {r["name"]: r for r in pressure["nodes_after_restart"]}
        if ({r["name"]: r["boot_id"] for r in pressure["nodes_after"]} != control["before"]["boots"]
                or {k: r["boot_id"] for k, r in nodes.items()} != control["blocked"]["boots"]
                or {r["name"]: r for r in pressure.get("nodes_after_relief", [])} != nodes):
            raise ValueError("The recovered hosts must be the same HA servers used by the rehearsal")
    elif len(control["blocked"]["boots"]) != 1:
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
        outcomes[role] = qualify_checkout(receipt, trial, phase, run, revision)
    if "negative-control" not in outcomes.values():
        raise ValueError("No guest demonstrated rejection of the pinned pressure failure and independent recovery")
    return outcomes


def record(document, trial, receipts, run, revision):
    if not combinations.RUN.fullmatch(run) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("record requires a GitHub Actions run and its checked-out revision")
    if any(r.get("build") != "release" for r in receipts):
        raise ValueError("only published releases can certify a combination")
    is_kernel = "kernel" in trial
    if trial != (kernel_plan(document, trial) if is_kernel else plan(document, trial["target"])):
        raise ValueError("the approved baseline changed; rehearse against its replacement")
    required = {"fresh", "upgrade"} if trial["source"] else {"fresh"}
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
        row = existing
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["plan", "record", "plan-controls", "qualify-controls"])
    parser.add_argument("--profile", choices=["auto", *PROFILES], default="auto", help="daily layout, or auto to rotate all supported layouts")
    parser.add_argument("--data", type=pathlib.Path, default=DATA)
    parser.add_argument("--receipts", type=pathlib.Path)
    parser.add_argument("--proof-fixture", type=pathlib.Path, help="read-only pull request trial, never recorded")
    parser.add_argument("--kernel-proof", action="store_true", help="rehearse two published Ubuntu ABIs with the checkout fixture")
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
                               if outcome == "negative-control" else "All rehearsal checks passed, including the pressure restart.")
                print(f"- **{role}** — {description}", file=summary)
            print("\nThese results qualify the checkout validator. Publishing a combination requires a separate release rehearsal.", file=summary)
    elif args.command == "plan":
        explicit = os.getenv("COMBINATION", "").strip()
        if args.proof_fixture:
            trial = proof_trial(args.proof_fixture, args.profile, candidates.host_packages() if args.kernel_proof else None)
        else:
            if explicit:
                request = json.loads(explicit)
                trial = kernel_plan(document, request) if "kernel" in request else plan(document, request)
            else:
                trial = discover(document, token=os.getenv("GH_TOKEN", ""), profile=args.profile)
        print(json.dumps(trial, separators=(",", ":")))
    else:
        trial = json.loads(os.environ["TRIAL"])
        receipts = [json.loads(p.read_text()) for p in args.receipts.rglob("combination-receipt.json")]
        result = record(document, trial, receipts, os.environ["RUN_URL"], os.environ["TEST_REVISION"])
        args.data.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
