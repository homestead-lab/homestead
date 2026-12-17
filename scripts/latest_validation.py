"""Daily three-host validation and review proposals. Only the catalogue workflow signs."""
import hashlib
import json
import os
import pathlib
import sys
from urllib.parse import urlencode

import tested_combinations as ci
import validated_candidates as candidates

DAILY = "Latest versions on three hosts"
PHASES = ("fresh", "upgrade")


def plan(document, fetch, token):
    archive = {}
    envs = ci.environments(fetch, token, archive)
    release, host = envs[0]
    previous = next((h for r, h in envs if r == release and h["kernel"] != host["kernel"]
                     and h["sysctls"] == host["sysctls"]), None)
    if not previous:
        raise ValueError("Need two available Ubuntu kernels for a rolling check")
    versions = ci.available_versions(document, "k3s", fetch, token)
    target = dict(homestead=release, host=host, topology=ci.combinations.HA,
                  parts={k: choices[0] for k, choices in versions.items()})
    rolling = ci.kernel_preview(document, dict(source=target | {"host": previous}, target=target), archive)
    fresh = dict(kind="install", source=None, target=target, kernel_package_version=rolling["kernel"]["to_version"])
    return dict(fresh=fresh, upgrade=rolling, packages={k: archive[k] for k in candidates.HOST_PACKAGES})


def fingerprint(trials):
    # The app release is recorded in the receipts. It isn't a platform pin.
    roll = trials["upgrade"]
    if trials["fresh"] != dict(kind="install", source=None, target=roll["target"],
                               kernel_package_version=roll["kernel"]["to_version"]):
        raise ValueError("Both jobs must test the same final set")
    key = [1, trials["packages"]]
    for side, version in (("source", "from_version"), ("target", "to_version")):
        key.append(ci.combinations.platform_identity(roll[side], roll["kernel"][version]))
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()


def last_success(get, repo, branch, number, key):
    """Only reuse the last actual trial. Never cross branches, failures or rerun attempts."""
    params = urlencode(dict(branch=branch, event="workflow_dispatch", per_page=50))
    runs = get("workflows/validated-candidates.yml/runs?" + params)["workflow_runs"]
    for run in sorted(runs, key=lambda r: r["run_number"], reverse=True):
        if (run["run_number"] >= number or run["display_title"] != DAILY or run["head_branch"] != branch
                or (run.get("head_repository") or {}).get("full_name") != repo
                or run["path"] != ".github/workflows/validated-candidates.yml"):
            continue
        if run["conclusion"] != "success":
            return None
        jobs = get(f"runs/{run['id']}/attempts/{run['run_attempt']}/jobs")["jobs"]
        results = {j["name"]: j["conclusion"] for j in jobs if j["name"].startswith("Three hosts / ")}
        if any(s["name"] == "Reuse previous three-host checks" and s["conclusion"] == "success"
               for job in jobs if job["name"] == "latest" for s in job.get("steps", [])):
            continue
        if results == {f"Three hosts / {phase} / {key}": "success" for phase in PHASES}:
            return run["html_url"]
        return None


def summary(message):
    print(message)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
        print(message, file=stream)


def discover():
    token, repo = os.environ["GH_TOKEN"], os.environ["GITHUB_REPOSITORY"]
    trials = plan(json.loads(ci.DATA.read_text()), candidates._get, token)
    key = fingerprint(trials)

    def get(path):
        url = f"https://api.github.com/repos/{repo}/actions/{path}"
        return json.loads(candidates._get(url, {"Authorization": "Bearer " + token}))

    previous = None
    if os.environ.get("FORCE") != "true" and os.environ["GITHUB_RUN_ATTEMPT"] == "1":
        previous = last_success(get, repo, os.environ["GITHUB_REF_NAME"], int(os.environ["GITHUB_RUN_NUMBER"]), key)
    roll = trials["upgrade"]
    target = roll["target"]
    summary(f"### {DAILY}\n\nUbuntu 26.04 amd64 · {roll['kernel']['from_version']} → {roll['kernel']['to_version']}\n\n"
            + f"Test setting · `{ci.APPARMOR}={target['host']['sysctls'][ci.APPARMOR]}`\n\n"
            + " · ".join(f"{p} `{v}`" for p, v in (target["parts"] | trials["packages"]).items()) + "\n\n"
            + (f"Unchanged since [the last successful checks]({previous}). Skipping both clusters." if previous else
               f"Testing with Homestead {target['homestead']}. New results require catalogue review."))
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        print("trials=" + json.dumps(trials), file=stream)
        print("key=" + key, file=stream)
        print("skip=" + str(bool(previous)).lower(), file=stream)


def check(phase, work):
    sys.path.insert(0, str(candidates.ROOT / "tests" / "integration"))
    import validation_combination as runner
    trials = json.loads(os.environ["TRIALS"])
    if phase not in PHASES or fingerprint(trials) != os.environ["PLAN_KEY"]:
        raise ValueError("Unexpected daily plan")
    warning = runner.run(trials[phase], phase, work, host_packages=trials["packages"])
    if warning:
        message = (f"Low-space restart timed out. Both original files verified {warning['recovery_seconds']} seconds "
                   "after restoring the free-space reserve. This is a conditional result.")
        print("::warning::" + message)
        summary(message)
    else:
        summary("Three rolling kernel restarts and workload checks passed." if phase == "upgrade" else
                "Fresh installation, workload checks and both restart tests passed.")


def verify_pair(trials, receipts, run, revision, attempt):
    """Replay both independent release jobs. A timeout can only earn a recovery record."""
    fresh, roll, packages = trials["fresh"], trials["upgrade"], trials["packages"]
    fingerprint(trials)  # same complete target and kernel revision in both jobs
    ci.supported(fresh["target"])
    if (set(receipts) != set(PHASES) or set(packages) != set(candidates.HOST_PACKAGES)
            or not all(isinstance(v, str) and v for v in packages.values())
            or set(roll) != {"kind", "source", "target", "kernel"}
            or set(roll["kernel"]) != {"from_version", "to_version"}
            or not all(ci.combinations.valid_kernel_package_version(v) for v in roll["kernel"].values())):
        raise ValueError("Expected an exact daily kernel pair and host package pins")
    for proof in receipts.values():
        if proof.get("attempt") != attempt or proof.get("build") != "release" or "control" in proof:
            raise ValueError("Daily evidence must use the current release attempt")
        for guest in proof["guests"].values():
            addresses = {node["address"] for node in guest["nodes_before"]}
            if len(addresses) != 3 or guest.get("host_packages") != dict.fromkeys(addresses, packages):
                raise ValueError("Every daily guest must verify all host packages on three hosts")
    pressure = receipts["fresh"]["guests"]["pressure"]
    boots = {row["name"]: row["boot_id"] for row in pressure["nodes_after"]}
    ci.qualification_pressure.verify_baseline(pressure.get("pressure_baseline") or {}, boots, pressure["checks"])
    ci.validate_preview(receipts["upgrade"], roll, "upgrade", run, revision)
    if any(not str(s.get("homestead_pod", "")).startswith("pod/homestead-")
           for s in receipts["upgrade"]["guests"]["smoke"]["kernel_roll"]):
        raise ValueError("Homestead readiness is required after each rolling restart")
    try:
        ci.validate_receipt(receipts["fresh"], fresh, "fresh", run, revision)
    except ValueError:
        return ci.conditional_record(receipts["fresh"], fresh, run, revision)
    return None


def proposal(document, trials, receipts, run, revision, attempt):
    warning = verify_pair(trials, receipts, run, revision, attempt)
    fresh = trials["fresh"]
    target = dict(fresh["target"], kernel_package_version=fresh["kernel_package_version"])
    existing = ci.combinations.installed_record(document, target)
    if existing and existing.get("kernel_package_version"):
        return document
    if warning:
        key = ci.combinations.platform_identity(target, target["kernel_package_version"])
        for row in ci.combinations.check_conditional(document):
            if ci.combinations.platform_identity(row, row["kernel_package_version"]) == key:
                return document
        # Never use the same run for both sides of a storage warning.
        return ci.append_conditional(document, warning)
    return ci.record(document, fresh, [receipts["fresh"]], run, revision)


def propose(work, data):
    attempt = int(os.environ["GITHUB_RUN_ATTEMPT"])
    trials = json.loads(os.environ["TRIALS"])
    receipts = {phase: json.loads((work / f"daily-receipt-{attempt}-{phase}" / "combination-receipt.json").read_bytes())
                for phase in PHASES}
    document = json.loads(data.read_bytes())
    result = proposal(document, trials, receipts, os.environ["RUN_URL"], os.environ["GITHUB_SHA"], attempt)
    if result == document:
        summary("The catalogue already records this platform. No proposal needed.")
        return
    if result.get(ci.combinations.CONDITIONAL) != document.get(ci.combinations.CONDITIONAL):
        summary("Storage recovery only. Keep the failed low-space test on record. "
                "Offering this set requires a separate successful rolling run.")
    else:
        summary("The complete install and rolling tests passed. Review the exact installation set.")
    data.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1] == "discover":
        discover()
    elif sys.argv[1] == "propose":
        propose(pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]))
    else:
        check(sys.argv[1], pathlib.Path(sys.argv[2]))
