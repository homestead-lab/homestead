#!/usr/bin/env python3
"""New versions to validate, and their results recorded (issue #1348, 5.5).

    python3 scripts/validated_candidates.py find [--limit 12]
        Finds new Ubuntu 26.04 kernel, AppArmor and linux-firmware packages
        and stable releases from every registered platform component's feed.

    python3 scripts/validated_candidates.py record RESULTS.json...
        Records versions that passed all required checks or failed a check
        that exercises the candidate. Inconclusive candidates remain eligible
        for another run.
"""
import argparse
import gzip
import json
import pathlib
import re
import subprocess
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "validated-versions.json"
HOST_KEY = "ubuntu-26.04-amd64"
ARCHIVE = "https://archive.ubuntu.com/ubuntu/dists/{suite}/main/binary-amd64/Packages.gz"
SUITES = ("resolute", "resolute-updates", "resolute-security")
sys.path.insert(0, str(ROOT / "server"))
import homestead_validation_parts as PARTS

KERNEL = re.compile(r"linux-image-(\d+\.\d+\.\d+-\d+)-generic")
HOST_PACKAGES = ("apparmor", "linux-firmware")


def _get(url, headers=None):
    request = urllib.request.Request(url, headers={"User-Agent": "homestead-validation", **(headers or {})})
    with urllib.request.urlopen(request, timeout=60) as answer:
        return answer.read()


def _numbers(version):
    return tuple(int(part) for part in re.findall(r"\d+", version))


def host_packages(fetch=_get):
    """Newest version across the release, updates and security pockets."""
    found = {}
    for suite in SUITES:
        text = gzip.decompress(fetch(ARCHIVE.format(suite=suite))).decode("utf-8", "replace")
        for block in text.split("\n\n"):
            package = re.search(r"^Package: (\S+)$", block, re.M)
            version = re.search(r"^Version: (\S+)$", block, re.M)
            if package and version and (KERNEL.fullmatch(package.group(1)) or package.group(1) in HOST_PACKAGES):
                old = found.get(package.group(1))
                if not old or (version.group(1) != old and subprocess.run(
                        ["dpkg", "--compare-versions", version.group(1), "gt", old]).returncode == 0):
                    found[package.group(1)] = version.group(1)
    return found


def releases(part, fetch=_get, token=""):
    spec = PARTS.REGISTRY[part]
    source = spec.release
    if isinstance(source, tuple):
        url, chart = source
        return [version for version, _ in PARTS.chart_index(fetch(url).decode(), chart)
                if spec.accepts(version)]
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    rows = json.loads(fetch(f"https://api.github.com/repos/{source}/releases?per_page=30", headers))
    return [row["tag_name"] for row in rows if not row.get("prerelease") and not row.get("draft")
            and spec.accepts(row.get("tag_name"))]


def find(limit=None, fetch=_get, token="", document=None):
    document = document or json.loads(DATA.read_text(encoding="utf-8"))
    named = {(e.get("package"), e["version"]) for e in (document.get("host") or {}).get(HOST_KEY, [])}
    out = []
    packages = host_packages(fetch)
    host = sorted(((p, v) for p, v in packages.items() if KERNEL.fullmatch(p)),
                  key=lambda item: _numbers(item[0]), reverse=True)
    out += [{"kind": "host", "key": HOST_KEY, "package": package, "version": version, "kernel": f"{package}={version}",
             "title": f"kernel {version}"}
            for package, version in host[:2] if (package, version) not in named]
    for package in HOST_PACKAGES:
        version = packages.get(package)
        if version and (package, version) not in named:
            out.append({"kind": "host", "key": HOST_KEY, "package": package, "version": version,
                        "host_package": f"{package}={version}", "title": f"{package} {version}"})
    for part in PARTS.REGISTRY:
        listed = {e["version"] for e in (document.get(PARTS.section(part)) or {}).get(part, [])
                  if not (e.get("status") == "untested" and e.get("inconclusive"))}
        newest = sorted(releases(part, fetch, token), key=_numbers, reverse=True)[:1]
        out += [{"kind": "platform", "part": part, "version": v, "title": f"{part} {v}"} for v in newest if v not in listed]
    return out if limit is None else out[:limit]


def record(paths, now=None, expected=None, data=None):
    data = data or DATA
    document = json.loads(data.read_text(encoding="utf-8"))
    changed = []
    recorded = False
    seen = []
    for path in paths:
        result = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
        candidate = result.get("candidate") or {}
        checks = result.get("checks", [])
        if not checks or any(not isinstance(c.get("passed"), bool) for c in checks):
            raise ValueError("candidate results are missing check verdicts")
        seen.append(candidate)
        failed = [c for c in checks if not c["passed"]]
        if failed and all(c.get("inconclusive") for c in failed) and not any(c.get("blocked_by") for c in failed):
            changed.append(f"{candidate.get('title', candidate['version'])}: no verdict (validation infrastructure unavailable); retry")
            continue
        relevant = failed
        if candidate["kind"] == "platform":
            part, version = candidate["part"], candidate["version"]
            observed = {c["check"] for c in checks if c["passed"] and c.get("part") == part
                        and c.get("observed_version") == version}
            if not {"platform-version", "platform-version-pressure"} <= observed:
                if not failed:
                    raise ValueError("platform result does not verify the installed candidate version")
                changed.append(f"{part} {version}: no verdict (candidate installation unconfirmed); retry")
                continue
            if part in PARTS.NETWORK_PREREQUISITES:
                provider, release = PARTS.NETWORK_PREREQUISITES[part]
                ready = any(c["check"] == "platform-network-prerequisite" and c["passed"] and c.get("part") == provider
                            and c.get("observed_version") == release and c.get("required_by") == part for c in checks)
                if not ready and not failed:
                    raise ValueError(f"{part} requires a working {provider} {release} before its network test")
            else:
                ready = True
            inventories = {row["check"]: row for row in checks
                           if row["check"] in ("platform-inventory", "platform-inventory-pressure")}
            if not failed and len(inventories) != 2:
                raise ValueError("platform result needs the observed combination from both guests")
            if len(inventories) == 2:
                # A failed restart on a different stack cannot establish that
                # the candidate is bad, just as a pass could not validate it.
                ordinary, pressure = inventories["platform-inventory"], inventories["platform-inventory-pressure"]
                if any(not ordinary.get(key) or ordinary[key] != pressure.get(key)
                       for key in ("installed_with", "test_environment")):
                    changed.append(f"{part} {version}: no verdict (guests ran different or unrecorded combinations); retry")
                    continue
            # A failure elsewhere can block a verdict on this component without
            # demonstrating a failure in its own functional check.
            relevant = [row for row in failed if row["check"] in PARTS.REGISTRY[part].checks
                        and not row.get("inconclusive") and not row.get("blocked_by")
                        and (row["check"] != "platform-network" or (ready and row.get("part") == part))]
        if not failed and (expected is not None or candidate["kind"] == "platform"):
            required = {"install", "homestead", "volumes", "vm", "console", "node-probe", "cdi-import",
                        "backup-restore", "unclean-restart", "disk-pressure-restart"}
            for name in ("unclean-restart", "disk-pressure-restart"):
                volumes = next((c.get("volumes", {}) for c in checks if c["check"] == name), {})
                if not all(volumes.get(mode, {}).get("verified") is True for mode in ("rwo", "rwx")):
                    raise ValueError("both original markers must be verified after each restart")
            if candidate["kind"] == "platform":
                required.update(PARTS.REGISTRY[part].checks)
            if "platform-network" in required:
                if not any(c.get("check") == "platform-network" and c.get("part") == candidate["part"] for c in checks):
                    raise ValueError("network candidate has no functional network test")
            if not required.issubset(c.get("check") for c in checks):
                raise ValueError("candidate has no passing verdict for every required check")
        entry = {"version": candidate["version"], "status": "bad" if failed else "validated",
                 "tested": time.strftime("%Y-%m-%d", time.gmtime(now)), "evidence": result.get("run", ""),
                 "not_covered": ["gpu-passthrough", "real-disks"]}
        if relevant:
            entry["affects"] = sorted({feature for row in relevant for feature in row.get("affects", [])}
                                      or ({part} if candidate["kind"] == "platform" else set()))
            entry["reason"] = "; ".join(f"{c['check']} failed" for c in relevant)
        elif failed:
            if not entry["evidence"]:
                raise ValueError("inconclusive platform results need a link to the test run")
            entry.update(status="untested", inconclusive=True,
                         reason="Other checks prevented a verdict (" + ", ".join(
                             f"{c['check']} blocked by {c['blocked_by']}" if c.get("blocked_by") else c["check"]
                             for c in failed) + ").")
        if candidate["kind"] == "platform":
            inventory = next((c for c in checks if c["check"] == "platform-inventory"), {})
            stack = inventory.get("installed_with", {})
            if not failed and (not isinstance(stack, dict) or stack.get(part) != version):
                raise ValueError("platform result lacks its observed installed versions")
            if stack:
                entry["installed_with"] = {p: v for p, v in stack.items() if p in PARTS.NAMES and isinstance(v, str)}
                if inventory.get("test_environment"):
                    entry["test_environment"] = inventory["test_environment"]
        if candidate["kind"] == "host":
            entry["package"] = candidate["package"]
            rows = document.setdefault("host", {}).setdefault(candidate["key"], [])
            same = lambda e: e.get("package") == entry["package"] and e["version"] == entry["version"]
        else:
            rows = document.setdefault(PARTS.section(candidate["part"]), {}).setdefault(candidate["part"], [])
            same = lambda e: e["version"] == entry["version"]
        if entry.get("inconclusive") and any(same(e) and e["status"] == "bad" for e in rows):
            changed.append(f"{part} {version}: inconclusive ({entry['evidence']}); keeping the previous known issue")
            continue
        rows[:] = [e for e in rows if not same(e)] + [entry]
        recorded = True
        verdict = f"inconclusive; retry ({entry['evidence']})" if entry.get("inconclusive") else entry["status"]
        changed.append(f"{candidate.get('title', entry['version'])}: {verdict}")
    if expected is not None and (len(expected) != len(seen) or any(seen.count(c) != 1 for c in expected)):
        raise ValueError("candidate reports do not match the discovery matrix")
    if not recorded:
        return changed
    document["generated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    data.write_bytes((json.dumps(document, indent=1, sort_keys=True) + "\n").encode("utf-8"))
    return changed


def main(argv):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    found = sub.add_parser("find")
    found.add_argument("--limit", type=int, default=None)
    found.add_argument("--token", default="")
    recorded = sub.add_parser("record")
    recorded.add_argument("--data", type=pathlib.Path)
    recorded.add_argument("--expected", type=json.loads)
    recorded.add_argument("results", nargs="+")
    args = parser.parse_args(argv)
    if args.command == "find":
        print(json.dumps(find(args.limit, token=args.token)))
    else:
        print("\n".join(record(args.results, expected=args.expected, data=args.data)))


if __name__ == "__main__":
    main(sys.argv[1:])
