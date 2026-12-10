"""Discover one-component successors to approved profiles and verify combination receipts."""
import argparse
import copy
import datetime
import json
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
    if row["topology"] != "single-node" or (host["os"], host["release"], host["arch"]) != ("ubuntu", "26.04", "amd64"):
        raise ValueError("the VM runner covers single-node Ubuntu 26.04 amd64 only")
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
    if any(row["id"] == combinations.identity(target) for row in document.get("combinations", [])):
        raise ValueError("this combination has already been recorded")
    # Reuse the signed catalogue's withdrawal and known-bad rules, including kernel workarounds.
    candidate = dict(target, id=combinations.identity(target))
    if not parent({**document, "combinations": [candidate]}, target):
        raise ValueError("this combination contains a known-bad platform or host version")
    source = parent(document, target)
    if source:
        transition(source, target)
    return {"source": spec(source) if source else None, "target": target}


def proof_trial(fixture):
    source = json.loads(fixture.read_text(encoding="utf-8"))
    update = source.pop("update")
    source["homestead"] = homestead_version.VERSION
    target = copy.deepcopy(source)
    target["parts"].update(update)
    transition(source, target)
    return {"source": source, "target": target}


def discover(document, fetch=candidates._get, token="", day=None):
    """One bounded proposal per night. Rotate across eligible baseline/component pairs."""
    possibilities, seen = [], set()
    for row in reversed(document.get("combinations", [])):
        source = parent(document, row)
        if not source or source["id"] in seen:
            continue
        seen.add(source["id"])
        try:
            supported(source)
        except ValueError:
            continue
        for key, current in sorted(source["parts"].items()):
            known_bad = {e["version"].removeprefix("v") for e in document.get(parts.section(key), {}).get(key, []) if e["status"] == "bad"}
            available = [v for v in candidates.releases(key, fetch, token) if v.removeprefix("v") not in known_bad]
            next_version = components.next_step(current, available)
            if next_version:
                target = copy.deepcopy(spec(source))
                target["parts"][key] = next_version
                if all(r["id"] != combinations.identity(target) for r in document.get("combinations", [])):
                    possibilities.append(plan(document, target))
    day = datetime.datetime.now(datetime.timezone.utc).date().toordinal() if day is None else day
    return possibilities[day % len(possibilities)] if possibilities else None


def markers(value):
    return isinstance(value, dict) and all(value.get(mode, {}).get("verified") is True for mode in ("rwo", "rwx"))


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
    result.setdefault("combinations", []).append(row)
    result["generated"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    result.pop("signature", None)
    return combinations.check(result, signing=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["plan", "record"])
    parser.add_argument("--data", type=pathlib.Path, default=DATA)
    parser.add_argument("--receipts", type=pathlib.Path)
    parser.add_argument("--proof-fixture", type=pathlib.Path, help="read-only pull request trial, never recorded")
    args = parser.parse_args()
    document = json.loads(args.data.read_text(encoding="utf-8"))
    combinations.check(document)
    if args.command == "plan":
        explicit = os.getenv("COMBINATION", "").strip()
        if args.proof_fixture:
            trial = proof_trial(args.proof_fixture)
        else:
            trial = plan(document, json.loads(explicit)) if explicit else discover(document, token=os.getenv("GH_TOKEN", ""))
        print(json.dumps(trial, separators=(",", ":")))
    else:
        trial = json.loads(os.environ["TRIAL"])
        receipts = [json.loads(p.read_text()) for p in args.receipts.rglob("combination-receipt.json")]
        result = record(document, trial, receipts, os.environ["RUN_URL"], os.environ["TEST_REVISION"])
        args.data.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
