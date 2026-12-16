"""Check new catalogue evidence against trusted release rehearsals before issuing a signature."""
import argparse
import hashlib
import io
import json
import pathlib
import re
import subprocess
import zipfile

import tested_combinations as trials
import latest_validation as daily
import homestead_validated as validated

REPO = "homestead-lab/homestead"
WORKFLOW = ".github/workflows/tested-combinations.yml"
DAILY_WORKFLOW = ".github/workflows/validated-candidates.yml"
MAX_BYTES = 1 << 20
SHA = re.compile("[a-f0-9]{40}")


def api(path):
    # gh follows GitHub's signed artifact-download redirect without forwarding the token.
    return subprocess.check_output(["gh", "api", f"repos/{REPO}/{path}"])


def archive_json(raw, name, *, diagnostics=False):
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        files = [f for f in bundle.infolist() if not diagnostics or f.filename == name]
        if len(files) != 1 or files[0].filename != name or files[0].file_size > MAX_BYTES:
            raise ValueError(f"Expected a single bounded {name} in the Actions artifact.")
        return json.loads(bundle.read(files[0]))


class Rehearsals:
    def __init__(self, fetch=api):
        self.fetch = fetch
        self.workflow_ids = {}
        self.verified = {}

    def get(self, path):
        return json.loads(self.fetch(path))

    def load(self, url, *, conditional=False, warning=None):
        if warning is not None and conditional:
            raise ValueError("The rolling and low-space results must come from separate runs")
        if warning is None and (url, conditional) in self.verified:
            return self.verified[url, conditional]
        if not trials.combinations.RUN.fullmatch(url):
            raise ValueError("The evidence must be a Homestead Actions run.")
        run_id = int(url.rsplit("/", 1)[1])
        run = self.get(f"actions/runs/{run_id}")
        is_daily = run["path"] == DAILY_WORKFLOW
        path = DAILY_WORKFLOW if is_daily else WORKFLOW
        if path not in self.workflow_ids:
            workflow = self.get("actions/workflows/" + path.split("/")[-1])
            if workflow["path"] != path:
                raise ValueError("Cannot identify the release rehearsal workflow.")
            self.workflow_ids[path] = workflow["id"]
        event = (run["event"], run["head_branch"])
        if (run["id"] != run_id or run["workflow_id"] != self.workflow_ids[path] or run["path"] != path
                or any(run[k]["full_name"] != REPO for k in ("repository", "head_repository"))
                or event not in {("schedule", "main"), ("workflow_dispatch", "dev")}
                or (is_daily and (event != ("workflow_dispatch", "dev") or run.get("display_title") != daily.DAILY))
                or run["status"] != "completed" or run["conclusion"] != ("failure" if conditional and not is_daily else "success")
                or not SHA.fullmatch(run["head_sha"])):
            raise ValueError(f"{url} is not a successful release rehearsal on a trusted branch.")
        attempt = run["run_attempt"]
        listing = self.get(f"actions/runs/{run_id}/artifacts?per_page=100")
        artifacts = listing["artifacts"]
        if listing["total_count"] != len(artifacts):
            raise ValueError("Too many artifacts to identify the release evidence unambiguously.")

        def artifact(name, entry, *, diagnostics=False):
            matches = [a for a in artifacts if a["name"] == name]
            if len(matches) != 1 or matches[0]["expired"] or not 0 < matches[0]["size_in_bytes"] <= MAX_BYTES:
                raise ValueError(f"Missing, expired or ambiguous release artifact {name} in {url}.")
            item = matches[0]
            origin = item["workflow_run"]
            if (origin["id"] != run_id or origin["repository_id"] != run["repository"]["id"]
                    or origin["head_repository_id"] != run["head_repository"]["id"] or origin["head_sha"] != run["head_sha"]):
                raise ValueError("Artifact belongs to a different run or repository.")
            raw = self.fetch(f"actions/artifacts/{int(item['id'])}/zip")
            if len(raw) > MAX_BYTES or item.get("digest") != "sha256:" + hashlib.sha256(raw).hexdigest():
                raise ValueError("The downloaded evidence archive differs from the GitHub artifact digest.")
            return archive_json(raw, entry, diagnostics=diagnostics)

        prefix = "daily" if is_daily else "combination"
        plan = artifact(f"{prefix}-plan-{attempt}", "plan.json")
        revision = plan["revision"]
        if plan["run"] != url or plan["attempt"] != attempt or not SHA.fullmatch(revision):
            raise ValueError("The planning artifact names a different revision or run attempt.")
        if event[0] == "workflow_dispatch":
            if revision != run["head_sha"]:
                raise ValueError("The dispatched dev revision differs from the planned checkout.")
        else:
            ancestry = self.get(f"compare/{revision}...dev")
            if ancestry["status"] not in ("ahead", "identical") or ancestry["merge_base_commit"]["sha"] != revision:
                raise ValueError("The scheduled rehearsal checkout is not part of dev.")
        if is_daily:
            plans = plan["trials"]
            pair = {phase: artifact(f"daily-receipt-{attempt}-{phase}", "combination-receipt.json")
                    for phase in daily.PHASES}
            recovered = daily.verify_pair(plans, pair, url, revision, attempt)
            if warning is not None:
                row, date = warning
                if not run["created_at"][:10] <= date <= run["updated_at"][:10]:
                    raise ValueError("The rolling test date differs from the trusted run")
                return trials.rolling_evidence(row, pair["upgrade"], plans["upgrade"], url, revision, date)
            if conditional != (recovered is not None):
                raise ValueError("The proposed result differs from the daily low-space test")
            # The daily roll is a preview. It cannot approve an upgrade path.
            result = recovered if conditional else (plans["fresh"], run, plans["fresh"]["kernel_package_version"])
            self.verified[url, conditional] = result
            return result
        trial = plan["trial"]
        trials.supported(trial["target"])
        if warning is not None:
            row, date = warning
            proof = artifact(f"combination-diagnostics-{attempt}-upgrade", "combination-receipt.json", diagnostics=True)
            if proof.get("attempt") != attempt or not run["created_at"][:10] <= date <= run["updated_at"][:10]:
                raise ValueError("The rolling test date or attempt differs from the trusted run")
            return trials.rolling_evidence(row, proof, trial, url, revision, date)
        if conditional:
            proof = artifact(f"combination-diagnostics-{attempt}-fresh", "combination-receipt.json", diagnostics=True)
            if proof.get("attempt") != attempt:
                raise ValueError("Conditional evidence must come from the current run attempt")
            row = trials.conditional_record(proof, trial, url, revision)
            self.verified[url, conditional] = row
            return row
        phases = trials.trial_phases(trial)
        if trial["source"] is not None:
            trials.transition(trial["source"], trial["target"])
        receipts = []
        for phase in phases:
            proof = artifact(f"combination-receipt-{attempt}-{phase}", "combination-receipt.json")
            if proof.get("build") != "release" or proof.get("attempt") != attempt:
                raise ValueError("A checkout build or another run attempt cannot attest a release.")
            trials.validate_receipt(proof, trial, phase, url, revision)
            receipts.append(proof)
        result = trial, run, trials.kernel_package_version(receipts)
        self.verified[url, conditional] = result
        return result


def version_identities(document):
    return {(section, group, entry.get("package"), entry["version"])
            for section in ("host", "platform", "platform_addons", "images")
            for group, entries in document.get(section, {}).items() for entry in entries}


def check_publication(old, new, *, key=None, rehearsals=None):
    if not validated.verify(old, key):
        raise ValueError("The previously published catalogue must be available and signed by Homestead.")
    validated.check(old)
    validated.check(new, signing=True)
    if validated.canonical(old) == validated.canonical(new):
        return
    if new["generated"] <= old["generated"]:
        raise ValueError("Publishing would replace the signed catalogue with an older or conflicting revision.")
    if version_identities(old) - version_identities(new):
        raise ValueError("Publishing would drop signed per-version results. Reconcile this branch with the published list.")
    source = rehearsals or Rehearsals()
    for section in trials.combinations.SECTIONS:
        check_history(old, old.get(section, []), new.get(section, []), source)
    previous = trials.combinations.check_conditional(old)
    current = trials.combinations.check_conditional(new)
    if len(current) < len(previous):
        raise ValueError("Cannot discard conditional failure history")
    for before, after in zip(previous, current):
        if after != before and after != dict(before, withdrawn=True):
            raise ValueError("Conditional evidence can only be withdrawn")
    for row in current[len(previous):]:
        if source.load(row["install_run"], conditional=True) != row:
            raise ValueError("Conditional result does not match the failed rehearsal and recovery")
    section = trials.combinations.WARNINGS
    history, proposed = old.get(section, []), new.get(section, [])
    if proposed[:len(history)] != history:
        raise ValueError("Cannot rewrite signed rolling results or remove low-space warnings")
    for evidence in proposed[len(history):]:
        row = next(r for r in current if r["id"] == evidence["id"])
        if (not trials.combinations.available(new, row)
                or source.load(evidence["rolling_run"], warning=(row, evidence["tested"])) != evidence):
            raise ValueError("Expected a matching, successful three-host rolling test")


def check_history(old, before, after, rehearsals):
    if [r["id"] for r in after[:len(before)]] != [r["id"] for r in before]:
        raise ValueError("Publishing must retain the signed promotion history in order; withdraw an entry in place.")
    for index, row in enumerate(after):
        prev = before[index] if index < len(before) else {}
        previous_revision = prev.get("kernel_package_version")
        current_revision = row.get("kernel_package_version")
        if previous_revision is not None and current_revision is None:
            raise ValueError("Publishing would remove the signed kernel package revision.")
        restored = prev.get("withdrawn") and not row.get("withdrawn")
        if restored and prev["install_run"] == row["install_run"]:
            raise ValueError("Restoring a withdrawn recommendation requires new install evidence.")
        if any(row.get(k) != prev.get(k) for k in ("install_run", "tested", "kernel_package_version")):
            trial, run, kernel_version = rehearsals.load(row["install_run"])
            if ("fresh" not in trials.trial_phases(trial) or trial["target"] != trials.spec(row)
                    or not run["created_at"][:10] <= row["tested"] <= run["updated_at"][:10]):
                raise ValueError("The install run did not rehearse this dated, exact combination.")
            if current_revision != kernel_version:
                raise ValueError("The kernel package revision does not match the release rehearsal evidence.")
            if (prev and trial.get("kind") == "install" and not restored
                    and not trials.can_refresh_install(old, prev)):
                raise ValueError("Fresh requalification cannot overwrite a tested revision or existing transition evidence.")
            if restored and run["created_at"] < old["generated"]:
                raise ValueError("A withdrawn recommendation must be rehearsed after withdrawal.")
        old_edges = {e["id"]: e["run"] for e in prev.get("upgrades_from", [])}
        edges = {e["id"]: e["run"] for e in row.get("upgrades_from", [])}
        if old_edges.keys() - edges.keys():
            raise ValueError("Publishing would erase previously signed upgrade evidence.")
        for parent, url in edges.items():
            if old_edges.get(parent) == url and previous_revision == current_revision:
                continue
            trial, _, revision = rehearsals.load(url)
            if ("upgrade" not in trials.trial_phases(trial) or "kernel" in trial or trial["target"] != trials.spec(row) or not trial["source"]
                    or trials.combinations.identity(trial["source"]) != parent
                    or current_revision != revision):
                raise ValueError("The upgrade run did not exercise the claimed source and destination.")
        prior = {e["id"]: e for e in prev.get("kernel_upgrades_from", [])}
        kernel_edges = {e["id"]: e for e in row.get("kernel_upgrades_from", [])}
        if prior.keys() - kernel_edges.keys():
            raise ValueError("Publishing would erase a signed kernel path.")
        for source, edge in kernel_edges.items():
            if prior.get(source) == edge:
                continue
            trial, _, revision = rehearsals.load(edge["run"])
            if ("upgrade" not in trials.trial_phases(trial) or trial["target"] != trials.spec(row)
                    or not trial["source"] or trials.combinations.identity(trial["source"]) != source
                    or trial.get("kernel") != {k: edge[k] for k in ("from_version", "to_version")} or revision != edge["to_version"]):
                raise ValueError("The rehearsal did not prove the claimed rolling kernel upgrade.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=pathlib.Path)
    parser.add_argument("candidate", type=pathlib.Path)
    args = parser.parse_args()
    check_publication(json.loads(args.previous.read_bytes()), json.loads(args.candidate.read_bytes()))
