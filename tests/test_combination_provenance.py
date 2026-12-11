"""The signing workflow must independently validate additions before trusting catalogue claims."""
import base64
import copy
import hashlib
import io
import json
import unittest
import zipfile
from unittest.mock import Mock

from test_tested_combinations import FIXTURE, PACKAGE_REVISION, REVISION, RUN, ci, promote, receipt, with_kernel_evidence

import combination_provenance as provenance
import homestead_ed25519 as ed25519

SECRET = bytes(range(32))
KEY = ed25519.public_key(SECRET).hex()


def signed(document):
    sig = ed25519.sign(SECRET, provenance.validated.canonical(document))
    return {**document, "signature": base64.b64encode(sig).decode()}


def archive(name, value):
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as out:
        out.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), json.dumps(value))
    return raw.getvalue()


class Github:
    def __init__(self, trial, tested):
        repo = {"full_name": provenance.REPO, "id": 2}
        self.run = {"id": 42, "run_attempt": 1, "workflow_id": 11, "path": provenance.WORKFLOW,
                    "created_at": tested + "T00:00:00Z", "updated_at": tested + "T20:00:00Z",
                    "repository": repo.copy(), "head_repository": repo.copy(), "head_sha": REVISION,
                    "head_branch": "dev", "event": "workflow_dispatch", "status": "completed", "conclusion": "success"}
        self.workflow = {"id": 11, "path": provenance.WORKFLOW}
        self.plan = {"trial": trial, "run": RUN, "attempt": 1, "revision": REVISION}
        self.artifacts = []
        self.entries = {}
        self.add(10, "combination-plan-1", "plan.json", self.plan)
        for number, phase in enumerate((["fresh", "upgrade"] if trial["source"] else ["fresh"]), 11):
            proof = dict(receipt(trial, phase), attempt=1)
            self.add(number, "combination-receipt-1-" + phase, "combination-receipt.json", proof)
        self.ancestry = {"status": "ahead", "merge_base_commit": {"sha": REVISION}}

    def add(self, number, name, path, body):
        self.entries[number] = (path, body)
        self.artifacts.append({"id": number, "name": name, "size_in_bytes": 8000, "expired": False,
                               "workflow_run": {"id": 42, "repository_id": 2, "head_repository_id": 2, "head_sha": REVISION}})

    def get(self, path):
        if path == "actions/runs/42":
            obj = self.run
        elif path.startswith("actions/workflows/"):
            obj = self.workflow
        elif path == "actions/runs/42/artifacts?per_page=100":
            artifacts = [dict(digest="sha256:" + hashlib.sha256(archive(*self.entries[a["id"]])).hexdigest()) | a
                         for a in self.artifacts]
            obj = {"total_count": len(artifacts), "artifacts": artifacts}
        elif path.startswith("actions/artifacts/"):
            return archive(*self.entries[int(path.split("/")[2])])
        elif path.startswith("compare/"):
            obj = self.ancestry
        else:
            raise AssertionError(path)
        return json.dumps(obj).encode()


class CombinationProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.trial = ci.proof_trial(FIXTURE)
        self.previous = {"generated": "2020-01-01T00:00:00Z"}
        self.seed = promote(self.previous, self.trial["source"])
        self.seed["generated"] = "2021-01-01T00:00:00Z"
        self.proposed = promote(self.seed, self.trial["target"])
        self.api = Github(self.trial, self.proposed["combinations"][-1]["tested"])

    def check(self, old, new, api=None):
        getter = (api or self.api).get
        provenance.check_publication(signed(old), new, key=KEY, rehearsals=provenance.Rehearsals(getter))

    def test_signed_history_survives_expiry_but_a_new_upgrade_replays_both_receipts(self):
        self.check(self.seed, self.proposed)
        self.check(self.previous, self.seed, Github({"source": None, "target": self.trial["source"]},
                                                  self.seed["combinations"][0]["tested"]))
        presentation = copy.deepcopy(self.proposed)
        presentation["generated"] = "2099-01-01T00:00:00Z"
        presentation["combinations"][-1]["withdrawn"] = True
        provenance.check_publication(signed(self.proposed), presentation, key=KEY, rehearsals=Mock(spec=[]))
        self.api.entries[12][1]["guests"]["pressure"]["checks"][0]["volumes"]["rwx"]["verified"] = False
        with self.assertRaisesRegex(ValueError, "pass|reads"):
            self.check(self.seed, self.proposed)

    def test_run_must_be_successful_release_workflow_on_trusted_ref_repository(self):
        for item, value in (("event", "pull_request"), ("head_branch", "feature"), ("workflow_id", 10),
                            ("repository", {"full_name": "external/repo", "id": 2}),
                            ("head_repository", {"full_name": "external/fork", "id": 3}),
                            ("path", ".github/workflows/other.yml"), ("conclusion", "failure"), ("status", "in_progress"),
                            ("head_sha", "b" * 40), ("run_attempt", 2)):
            github = copy.deepcopy(self.api)
            github.run[item] = value
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.check(self.seed, self.proposed, github)

    def test_kernel_package_claim_replays_original_artifacts_even_when_only_that_field_changes(self):
        proposed = copy.deepcopy(self.proposed)
        proposed["generated"] = "2099-01-01T00:00:00Z"
        proposed["combinations"][-1]["kernel_package_version"] = PACKAGE_REVISION
        with self.assertRaisesRegex(ValueError, "kernel package"):
            self.check(self.proposed, proposed)
        for number in (11, 12):
            with_kernel_evidence(self.api.entries[number][1])
        self.check(self.proposed, proposed)
        with_kernel_evidence(self.api.entries[12][1], PACKAGE_REVISION + ".2")
        with self.assertRaisesRegex(ValueError, "different kernel package"):
            self.check(self.proposed, proposed)

    def test_legacy_fresh_receipt_cannot_remove_a_previously_signed_kernel_revision(self):
        previous = copy.deepcopy(self.seed)
        previous["combinations"][0].update(kernel_package_version=PACKAGE_REVISION, install_run=RUN + "1")
        candidate = dict(self.seed, generated="2099-01-01T00:00:00Z")
        legacy = Github({"source": None, "target": self.trial["source"]}, self.seed["combinations"][0]["tested"])
        with self.assertRaisesRegex(ValueError, "remove the signed kernel package revision"):
            self.check(previous, candidate, legacy)

    def test_new_evidence_for_a_legacy_edge_must_preserve_the_observed_revision(self):
        previous = copy.deepcopy(self.proposed)
        previous["combinations"][-1]["upgrades_from"][0]["run"] = RUN + "1"
        candidate = dict(self.proposed, generated="2099-01-01T00:00:00Z")
        self.check(previous, candidate)
        for number in (11, 12):
            with_kernel_evidence(self.api.entries[number][1])
        with self.assertRaisesRegex(ValueError, "upgrade run"):
            self.check(previous, candidate)

    def test_new_install_pin_rechecks_an_unchanged_upgrade_run_for_the_same_revision(self):
        candidate = copy.deepcopy(self.proposed)
        candidate["generated"] = "2099-01-01T00:00:00Z"
        candidate["combinations"][-1].update(kernel_package_version=PACKAGE_REVISION, install_run=RUN + "1")
        old_evidence = provenance.Rehearsals(self.api.get).load(RUN)
        install = (self.trial, self.api.run, PACKAGE_REVISION)
        rehearsals = Mock()
        rehearsals.load.side_effect = {RUN: old_evidence, RUN + "1": install}.__getitem__
        with self.assertRaisesRegex(ValueError, "upgrade run"):
            provenance.check_publication(signed(self.proposed), candidate, key=KEY, rehearsals=rehearsals)

    def test_wrong_revision_checkout_attempt_missing_artifact_and_expiry_fail_closed(self):
        for mutate in (
            lambda g: g.plan.update(revision="b" * 40), lambda g: g.plan.update(attempt=0),
            lambda g: g.entries[11][1].update(build="checkout"), lambda g: g.entries[12][1].update(attempt=0),
            lambda g: g.artifacts.pop(), lambda g: g.artifacts[0].update(expired=True),
            lambda g: g.artifacts[1].update(digest="sha256:" + "0" * 64),
            lambda g: g.artifacts[2]["workflow_run"].update(id=99),
            lambda g: g.artifacts.append(g.artifacts[2].copy()),
            lambda g: g.entries[12][1].update(revision="b" * 40),
        ):
            github = copy.deepcopy(self.api)
            mutate(github)
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                self.check(self.seed, self.proposed, github)

    def test_schedule_on_main_must_use_a_dev_checkout(self):
        self.api.run.update(event="schedule", head_branch="main", head_sha="b" * 40)
        for item in self.api.artifacts:
            item["workflow_run"]["head_sha"] = "b" * 40
        self.check(self.seed, self.proposed)
        self.api.ancestry["status"] = "diverged"
        with self.assertRaisesRegex(ValueError, "dev"):
            self.check(self.seed, self.proposed)

    def test_signed_previous_list_stale_branch_and_fabricated_results(self):
        for bad in [self.seed, dict(signed(self.seed), generated="2020-01-01T00:00:00Z")]:
            with self.assertRaisesRegex(ValueError, "signed"):
                provenance.check_publication(bad, self.proposed, key=KEY)
        stale = copy.deepcopy(self.proposed)
        stale["generated"] = "2020-01-01T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "older"):
            self.check(self.seed, stale)
        stale["generated"] = "2099-01-01T00:00:00Z"
        stale.pop("combinations")
        with self.assertRaisesRegex(ValueError, "history"):
            self.check(self.seed, stale)
        stale["combinations"] = self.seed["combinations"]
        prior = dict(self.seed, platform={"cdi": [{"version": "v1.1.0", "status": "bad"}]})
        with self.assertRaisesRegex(ValueError, "per-version"):
            self.check(prior, stale)
        fake = copy.deepcopy(self.proposed)
        fake["combinations"][-1]["tested"] = "2001-01-01"
        with self.assertRaisesRegex(ValueError, "dated"):
            self.check(self.seed, fake)
        other = copy.deepcopy(self.trial)
        other["target"]["parts"]["cdi"] = "v1.68.0"
        with self.assertRaisesRegex(ValueError, "exact"):
            self.check(self.seed, self.proposed, Github(other, self.proposed["combinations"][-1]["tested"]))

    def test_restoring_withdrawal_requires_a_new_release_rehearsal(self):
        withdrawn = copy.deepcopy(self.proposed)
        withdrawn["combinations"][-1]["withdrawn"] = True
        restored = dict(self.proposed, generated="2099-01-01T00:00:00Z")
        with self.assertRaisesRegex(ValueError, "Restoring"):
            self.check(withdrawn, restored)

    def test_foreign_floating_image_cannot_be_observed_as_exact_macvtap_version(self):
        from validation_platform import MACVTAP, observed
        svc = Mock()
        for image, expected in (("v0.13.2", ""), ("other.repo/controller:v0.13.2", ""), (MACVTAP.IMAGE + ":v0.13.2", "v0.13.2")):
            ds = {"status": {"numberReady": 3, "desiredNumberScheduled": 3}, "spec": {"template": {"spec": {"containers": [{"name": "macvtap-cni", "image": image}]}}}}
            svc.kubectl.return_value = json.dumps(ds)
            self.assertEqual(expected, observed(svc, "macvtap"))
            ds["status"]["numberReady"] = 2
            svc.kubectl.return_value = json.dumps(ds)
            self.assertEqual("", observed(svc, "macvtap"))


if __name__ == "__main__":
    unittest.main()
