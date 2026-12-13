"""Daily three-host validation. Only the catalogue workflow can approve updates."""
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
               f"Testing with Homestead {target['homestead']}. Catalogue approval is separate."))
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


if __name__ == "__main__":
    if sys.argv[1] == "discover":
        discover()
    else:
        check(sys.argv[1], pathlib.Path(sys.argv[2]))
