"""Read-only diagnostic evidence from the project's release rehearsals, separate from version selection."""
import json
import os
import re
import time

import homestead_fetch as FETCH
import homestead_combinations as COMBINATIONS
import homestead_shared as SHARED

REPO = "homestead-lab/homestead"
API = f"https://api.github.com/repos/{REPO}/"
WORKFLOW = ".github/workflows/tested-combinations.yml"
EVENTS = (("schedule", "main"), ("workflow_dispatch", "dev"))
FAILED = {"failure", "timed_out", "cancelled", "startup_failure", "action_required", "stale"}
EVERY = 3 * 3600
FILE = "combination-rehearsal-status.json"


CHECKS = {
    "volumes": "writing the original volumes",
    "node-probe": "node telemetry",
    "cdi-import": "CDI disk import",
    "vm": "starting the KubeVirt VM",
    "console": "the VM console",
    "backup-restore": "backup and restore",
    "network-macvtap": "macvtap networking",
    "network-multus": "Multus networking",
    "network-kube-vip": "kube-vip networking",
    "unclean-restart": "workload and volume recovery after an unclean restart",
    "pressure-relief": "verifying the two original volumes after restoring the free-space setting",
    "disk-pressure-restart": "workload and volume recovery after a disk-pressure restart",
}
STAGES = {
    "starting-stack": "installing the starting stack and verifying its versions",
    "original-data": "writing and reading the original workload data before the upgrade",
    "upgrade-operation": "completing the in-place Homestead upgrade",
    "upgraded-data": "reading the original workload data after the upgrade",
    "target-versions": "verifying the running target versions",
    "restart-checks": "completing the workload and restart checks"
}


def explanation(code):
    """Only reviewed check identifiers can reach Settings. Guest and action log text stays in CI."""
    guest, _, check = str(code).partition("/")
    if code == "pressure/disk-pressure-restart":
        return "After a restart with low disk space, the test could not verify both files."
    if guest in ("smoke", "pressure"):
        if check in CHECKS:
            return f"The test cluster failed the check for {CHECKS[check]}."
        if check in STAGES:
            return f"The test stopped while {STAGES[check]}."
    return ""


def recovery_explanation(code):
    if code == "floor":
        return "The test could not confirm that the original free-space setting was restored."
    match = re.fullmatch(r"(both|rwo|rwx|neither)/([0-9]{1,5})", str(code))
    if not match:
        return ""
    outcome, seconds = match[1], int(match[2])
    minutes, seconds = divmod(seconds, 60)
    duration = f"{minutes}m {seconds}s" if minutes else f"{seconds}s"
    if outcome == "both":
        return f"Both original files passed verification {duration} after the test restored the normal free-space limit."
    observed = {"rwo": "Only the single-writer volume's original file was verified",
                "rwx": "Only the shared volume's original file was verified",
                "neither": "Neither original file could be verified"}
    return f"{observed[outcome]} in the {duration} after restoring the free-space setting."


def _integer(value):
    return type(value) is int and 0 < value < 10**18


def _text(value, limit):
    return " ".join(str(value or "").split())[:limit]


def _fetch(path):
    reply = FETCH.get(API + path, limit=256 << 10, seconds=5, timeout=4,
                      headers={"User-Agent": "Homestead", "Accept": "application/vnd.github+json"},
                      what="the GitHub rehearsal status")
    if reply.url != API + path:
        raise ValueError("GitHub redirected the rehearsal status request.")
    return json.loads(reply.body)


def _runs(fetch):
    runs = []
    for event, branch in EVENTS:
        query = f"event={event}&branch={branch}&status=completed&per_page=2"
        listing = fetch(f"actions/workflows/tested-combinations.yml/runs?{query}")["workflow_runs"]
        if not isinstance(listing, list) or len(listing) > 2:
            raise ValueError("Unexpected GitHub rehearsal listing.")
        for r in listing:
            if (r["path"] != WORKFLOW or r["event"] != event or r["head_branch"] != branch
                    or r["status"] != "completed" or not _integer(r["id"]) or not _integer(r["run_attempt"])
                    or not re.fullmatch("[0-9a-f]{40}", r["head_sha"])
                    or any((r.get(k) or {}).get("full_name") != REPO for k in ("repository", "head_repository"))):
                raise ValueError("GitHub returned a different release workflow or repository.")
            if event == "workflow_dispatch" and r.get("display_title") == "Rolling kernel preview (diagnostic only)":
                continue
            runs.append(r)
    return sorted(runs, key=lambda r: r["id"], reverse=True)


def workload_profile(spec):
    """Only accept public version fields, never arbitrary guest data or instructions."""
    if not isinstance(spec, dict) or set(spec) != {*COMBINATIONS.FIELDS, "kernel_package_version"}:
        return None
    try:
        COMBINATIONS.check_spec(spec)
    except (ValueError, TypeError):
        return None
    parts = COMBINATIONS.PARTS
    if (spec["topology"] not in ("single-node", COMBINATIONS.HA)
            or not COMBINATIONS.valid_kernel_package_version(spec["kernel_package_version"])
            or spec["host"]["sysctls"].keys() != {"kernel.apparmor_restrict_unprivileged_unconfined"}
            or parts.REGISTRY.keys() - spec["parts"].keys() - parts.DISTRIBUTIONS.keys()):
        return None
    return spec


def _reasons(job, fetch, profiles=None):
    name = _text(job.get("name"), 180)
    steps = [s for s in job.get("steps", []) if s.get("conclusion") in FAILED]
    step = _text(steps[0].get("name"), 120) if steps else ""
    # Unnamed YAML steps can include shell source. Leave it in the CI logs.
    if step.startswith("Run "):
        step = ""
    reason = " — ".join(filter(None, (name, step))) or "The job ended before it recorded a failed step."
    if not name.lower().startswith("rehearse"):
        return [reason]
    check = job.get("check_run_url") or ""
    matched = re.fullmatch(re.escape(API) + r"check-runs/([1-9][0-9]{0,17})", check)
    if not matched:
        return [reason]
    # Read only structured diagnostics. Never fetch raw guest logs.
    try:
        notes = fetch(f"check-runs/{matched[1]}/annotations?per_page=32")
        codes = [n.get("message") for n in notes if n.get("annotation_level") == "failure"
                 and n.get("title") == "Homestead rehearsal"]
        reasons = [reason for code in codes if (reason := explanation(code))]
        recovery = next((detail for n in notes if n.get("annotation_level") == "notice"
                         and n.get("title") == "Homestead volume recovery"
                         and (detail := recovery_explanation(n.get("message")))), "")
        pressure = "pressure/disk-pressure-restart"
        relief = "pressure/pressure-relief"
        if profiles is not None and pressure in codes and name.lower().startswith("rehearse (fresh)"):
            reports = [n.get("message") for n in notes if n.get("annotation_level") == "notice"
                       and n.get("title") == "Homestead workload checks"]
            if len(reports) == 1 and isinstance(reports[0], str) and len(reports[0]) <= 2048:
                try:
                    if profile := workload_profile(json.loads(reports[0])):
                        profiles.append(profile)
                except (ValueError, RecursionError):
                    pass  # A bad optional annotation must not hide a failure.
        if recovery and (pressure in codes or relief in codes):
            reasons = [explanation(pressure if pressure in codes else relief) + " " + recovery] + [
                reason for code in codes if code not in (pressure, relief) and (reason := explanation(code))]
    except (OSError, ValueError, KeyError, TypeError):
        reasons = []
    profile = (name.partition(" · ")[2] or name).replace("three-server-ha", "three servers").replace("single-node", "single host")
    return [f"{profile} — {detail}" for detail in reasons[:3]] or [reason]


def latest(fetch, previous=None):
    for r in _runs(fetch):
        run_id, attempt = r["id"], r["run_attempt"]
        if previous and (previous["id"], previous["attempt"]) >= (run_id, attempt):
            return previous
        listing = fetch(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=50")
        jobs = listing["jobs"]
        if len(jobs) != listing["total_count"] or len(jobs) > 50 or any(
            j["run_id"] != run_id or j.get("run_attempt", attempt) != attempt or j["head_sha"] != r["head_sha"] for j in jobs
        ):
            raise ValueError("GitHub returned incomplete or unrelated rehearsal jobs.")
        if r["conclusion"] == "success" and not any(
            j["name"].lower().startswith("rehearse") and j["conclusion"] == "success" for j in jobs
        ):
            continue  # Discovery completed without an eligible candidate.
        reasons, profiles = [], []
        for job in [j for j in jobs if j["conclusion"] in FAILED][:3]:
            reasons.extend(_reasons(job, fetch, profiles))
        return {"id": run_id, "attempt": attempt, "run": f"https://github.com/{REPO}/actions/runs/{run_id}/attempts/{attempt}",
                **({"normal_profile": profiles[0]} if len(profiles) == 1 and r["conclusion"] == "failure" else {}),
                "date": r["updated_at"], "outcome": r["conclusion"], "reasons": reasons}
    return previous  # Keep the last candidate across nights without a new one.


def summary(directory=None):
    try:
        return SHARED.read_json(os.path.join(directory or SHARED.DIR, FILE), {})
    except SHARED.Unreadable:
        return {"unavailable": True}


def tick(directory=None, *, now=None, fetch=_fetch):
    directory = directory or SHARED.DIR
    now = time.time() if now is None else now
    state = summary(directory)
    if now - (state.get("checked") or 0) < EVERY:
        return
    state["checked"] = now
    try:
        state["latest"] = latest(fetch, state.get("latest"))
        state["unavailable"] = False
    except (OSError, ValueError, TypeError, KeyError):
        state["unavailable"] = True
    SHARED.write_json(os.path.join(directory, FILE), state)
