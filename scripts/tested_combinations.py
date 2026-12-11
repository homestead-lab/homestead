"""Discover one-component successors to approved profiles and verify combination receipts."""
import argparse
import copy
import datetime
import json
import ipaddress
import os
import pathlib
import re

import validated_candidates as candidates

import homestead_combinations as combinations
import homestead_components as components
import homestead_validation_parts as parts
import homestead_version

DATA = candidates.DATA
RESTARTS = {"smoke": "unclean-restart", "pressure": "disk-pressure-restart"}
SMOKE = {"volumes", "node-probe", "cdi-import", "vm", "console", "backup-restore"}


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
    if (spec(source) | {"parts": target["parts"]}) != spec(target) or source["parts"].keys() != target["parts"].keys():
        raise ValueError("in-place rehearsals require identical host, topology, Homestead and installed component names")
    changed = [key for key, old in source["parts"].items() if target["parts"][key] != old]
    if len(changed) != 1 or components.parse(target["parts"][changed[0]]) <= components.parse(source["parts"][changed[0]]):
        raise ValueError("a successor must advance exactly one component of its approved baseline")
    return changed[0]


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


def proof_trial(fixture, profile=None):
    source = json.loads(fixture.read_text(encoding="utf-8"))
    update = source.pop("update")
    if profile and profile != "auto":
        distro, source["topology"] = PROFILES[profile]
        if distro not in source["parts"]:
            raise ValueError("the explicit proof fixture must pin the selected distribution")
    source["homestead"] = homestead_version.VERSION
    target = copy.deepcopy(source)
    target["parts"].update(update)
    transition(source, target)
    return {"source": source, "target": target}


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


def environments(fetch, token):
    releases = homestead_releases(fetch, token)
    packages = candidates.host_packages(fetch)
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


def candidates_for_profile(document, envs, topology, versions, turn):
    """Try real successor edges and fresh environments in alternating slots; preserve the last good stack."""
    records = combinations.rows(document)
    recorded = {r["id"] for r in records}
    approved = []
    for row in reversed(records):
        if row["topology"] != topology or row["parts"].keys() != versions.keys() or parent(document, row) != row:
            continue
        try:
            supported(row)
        except ValueError:
            continue
        approved.append(row)
    upgrades = []
    for src in approved:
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
        options = [base | {"parts": pins} for pins in seeds if combinations.identity(base | {"parts": pins}) not in recorded]
        if options:
            fresh.append(options)
    if upgrades and (not fresh or turn % 2 == 0):
        slot = turn // 2 if fresh else turn
        target = upgrades[slot % len(upgrades)]
        return plan(document, target)
    if fresh:
        slot = turn // 2 if upgrades else turn
        # Alternate environment and pin variations; don't let a failed newest stack occupy every slot.
        options = fresh[slot % len(fresh)]
        return plan(document, options[(slot // len(fresh) + slot % len(fresh)) % len(options)])
    return None


def discover(document, fetch=candidates._get, token="", day=None, profile="auto"):
    day = datetime.datetime.now(datetime.timezone.utc).date().toordinal() if day is None else day
    profiles = list(PROFILES) if profile == "auto" else [profile]
    turn, offset = divmod(day, len(profiles))
    envs = environments(fetch, token)
    for name in profiles[offset:] + profiles[:offset]:
        distro, topology = PROFILES[name]
        versions = available_versions(document, distro, fetch, token)
        trial = candidates_for_profile(document, envs, topology, versions, turn)
        if trial:
            return trial
    return None


def markers(value):
    return isinstance(value, dict) and all(value.get(mode, {}).get("verified") is True for mode in ("rwo", "rwx"))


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


def validate_receipt(receipt, trial, phase, run, revision):
    target, source = trial["target"], trial["source"]
    if (receipt.get("trial") != trial or receipt.get("phase") != phase or receipt.get("run") != run
            or receipt.get("revision") != revision or set(receipt.get("guests", {})) != RESTARTS.keys()):
        raise ValueError("receipt does not match the requested combination, phase, run and revision")
    for prefix, reboot in RESTARTS.items():
        g = receipt["guests"][prefix]
        if "error" in g:
            raise ValueError(f"{prefix} {phase} guest failed: {g['error']}")
        if g.get("before") != (source if phase == "upgrade" else target) or g.get("after") != target or g.get("after_restart") != target:
            raise ValueError("observed platform and host must match exactly before and after the operation and reboot")
        if target["topology"] == combinations.HA:
            verify_ha(g, source if phase == "upgrade" else target, target, prefix)
        if phase == "upgrade":
            changed, = [p for p in source["parts"] if source["parts"][p] != target["parts"][p]]
            edge = g.get("operation", {})
            if (not edge.get("id") or edge.get("status") != "succeeded" or edge.get("component") != changed
                    or edge.get("from") != source["parts"][changed] or edge.get("to") != target["parts"][changed]
                    or not all(markers(g.get(stage)) for stage in ("before_upgrade", "after_upgrade", "after_upgrade_restart"))):
                raise ValueError("the exact in-place product upgrade and original volume reads must succeed")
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


def record(document, trial, receipts, run, revision):
    if not combinations.RUN.fullmatch(run) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("record requires a GitHub Actions run and its checked-out revision")
    if any(r.get("build") != "release" for r in receipts):
        raise ValueError("only published releases can certify a combination")
    if trial != plan(document, trial["target"]):
        raise ValueError("the approved baseline changed; rehearse against its replacement")
    required = {"fresh", "upgrade"} if trial["source"] else {"fresh"}
    if len(receipts) != len(required) or {r.get("phase") for r in receipts} != required:
        raise ValueError("missing or duplicate rehearsal phase")
    for receipt in receipts:
        validate_receipt(receipt, trial, receipt["phase"], run, revision)
    result = copy.deepcopy(document)
    target = trial["target"]
    edge = [{"id": combinations.identity(trial["source"]), "run": run}] if trial["source"] else []
    now = datetime.datetime.now(datetime.timezone.utc)
    row = {**target, "id": combinations.identity(target), "install_run": run, "tested": now.date().isoformat(),
           "upgrades_from": edge}
    previous = combinations.last_promotion(document, target)
    if previous:
        row["supersedes"] = previous["id"]
    result.setdefault(combinations.section(target["topology"]), []).append(row)
    result["generated"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    result.pop("signature", None)
    return combinations.check(result, signing=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["plan", "record"])
    parser.add_argument("--profile", choices=["auto", *PROFILES], default="auto", help="daily layout, or auto to rotate all supported layouts")
    parser.add_argument("--data", type=pathlib.Path, default=DATA)
    parser.add_argument("--receipts", type=pathlib.Path)
    parser.add_argument("--proof-fixture", type=pathlib.Path, help="read-only pull request trial, never recorded")
    args = parser.parse_args()
    document = json.loads(args.data.read_text(encoding="utf-8"))
    combinations.check(document)
    if args.command == "plan":
        explicit = os.getenv("COMBINATION", "").strip()
        if args.proof_fixture:
            trial = proof_trial(args.proof_fixture, args.profile)
        else:
            trial = plan(document, json.loads(explicit)) if explicit else discover(document, token=os.getenv("GH_TOKEN", ""), profile=args.profile)
        print(json.dumps(trial, separators=(",", ":")))
    else:
        trial = json.loads(os.environ["TRIAL"])
        receipts = [json.loads(p.read_text()) for p in args.receipts.rglob("combination-receipt.json")]
        result = record(document, trial, receipts, os.environ["RUN_URL"], os.environ["TEST_REVISION"])
        args.data.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
