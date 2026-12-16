"""Was this push to dev already tested? CI's changes job asks it (#1792).

A push that merges a pull request (a merge commit whose second parent is the pull
request's head) carries the tree the pull request's own CI run tested, when dev did
not move between that run and the merge. That run's changes job records its tree as
an artifact named PREFIX + tree. The push counts as tested only when the latest CI run
for that head was a pull request run that passed, and its changes job recorded exactly
this tree: the artifact must have been made while that job ran, since every other job,
the pull request's own code included, starts after it.

Anything else answers "not tested", so the push runs its checks as before: a commit that
is not a two-parent merge, an API error or an answer of another shape, no run, a run that
did not pass or is still going, more runs or jobs than one page, another tree, a record
made outside the changes job. A push that changes the workflows or this file never asks:
the changes job checks that before running it, so this file does not judge itself.

    python3 scripts/ci_tree_tested.py --commit "$(git rev-list --parents -n1 HEAD)" \\
        --tree "$(git rev-parse 'HEAD^{tree}')"

Prints "true" or "false" on stdout and the reason on stderr; exits 0 either way.
Reads GITHUB_API_URL, GITHUB_REPOSITORY and GITHUB_TOKEN (the token needs actions: read).
Standard library only: the changes job runs it with the runner's own python3.
"""
import argparse
import datetime
import json
import os
import re
import sys
import urllib.request

PREFIX = "tested-tree-"
WORKFLOW = ".github/workflows/ci.yml"
RECORDING_JOB = "changes"
OBJECT_ID = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
PAGE = 100


def decide(sha, parents, tree, api):
    """(tested, reason). api(path) returns the decoded JSON answer for a path under
    the repository's API URL, or raises."""
    if len(parents) != 2:
        return False, f"{sha} is not a merge of a pull request ({len(parents)} parent(s))"
    head = parents[1]
    if not (OBJECT_ID.fullmatch(head) and OBJECT_ID.fullmatch(tree)):
        return False, "the merged head or the tree is not an object id"
    try:
        return _ask(head, tree, api)
    except Exception as error:  # noqa: BLE001 - any failure means "run the checks"
        return False, f"could not read the pull request's runs: {error}"


def _ask(head, tree, api):
    answer = api(f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={head}&per_page={PAGE}")
    runs = answer["workflow_runs"]
    if not isinstance(runs, list) or answer["total_count"] != len(runs):
        return False, "the runs for the merged head do not fit one page"
    if not runs:
        return False, f"no pull request run of CI for {head}"
    latest = max(runs, key=lambda run: (run["created_at"], run["id"]))
    if (latest["head_sha"], latest["event"], latest["path"]) != (head, "pull_request", WORKFLOW):
        return False, f"run {latest['id']} is not CI's pull request run for {head}"
    if (latest["status"], latest["conclusion"]) != ("completed", "success"):
        return False, f"run {latest['id']} for {head} is {latest['status']}, {latest['conclusion']}"
    name = PREFIX + tree
    listing = api(f"actions/runs/{latest['id']}/artifacts?name={name}&per_page={PAGE}")
    records = [item for item in listing["artifacts"] if item["name"] == name]
    if not records:
        return False, f"run {latest['id']} for {head} passed on another tree, not {tree}"
    answer = api(f"actions/runs/{latest['id']}/jobs?filter=latest&per_page={PAGE}")
    jobs = answer["jobs"]
    if not isinstance(jobs, list) or answer["total_count"] != len(jobs):
        return False, f"the jobs of run {latest['id']} do not fit one page"
    recording = [job for job in jobs if job["name"] == RECORDING_JOB]
    if len(recording) != 1 or recording[0]["conclusion"] != "success":
        return False, f"run {latest['id']} has no single passed {RECORDING_JOB} job"
    start, end = _time(recording[0]["started_at"]), _time(recording[0]["completed_at"])
    if not all(start <= _time(item["created_at"]) <= end for item in records):
        return False, f"the record of {tree} in run {latest['id']} was not made by its {RECORDING_JOB} job"
    return True, f"run {latest['id']} passed on this tree {tree}"


def _time(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def github_api(path):
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    request = urllib.request.Request(
        f"{base}/repos/{os.environ['GITHUB_REPOSITORY']}/{path}",
        headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                 "Authorization": "Bearer " + os.environ["GITHUB_TOKEN"]})
    with urllib.request.urlopen(request, timeout=20) as reply:
        return json.load(reply)


def main(argv=None, api=github_api):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--commit", required=True, help="git rev-list --parents -n1 HEAD")
    parser.add_argument("--tree", required=True)
    args = parser.parse_args(argv)
    sha, *parents = args.commit.split()
    tested, reason = decide(sha=sha, parents=parents, tree=args.tree, api=api)
    print(reason, file=sys.stderr)
    print("true" if tested else "false")
    return 0


if __name__ == "__main__":
    sys.exit(main())
