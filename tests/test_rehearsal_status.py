"""Settings keeps candidate diagnostics separate from the signed recommendations."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import homestead_rehearsal_status as status
sys.path.insert(0, str(ROOT / "scripts"))
import rehearsal_diagnostic as diagnostic


class StatusTests(unittest.TestCase):
    def test_normal_restart_needs_every_check_and_never_certifies_a_failed_set(self):
        from test_tested_combinations import ci, FIXTURE, PACKAGE_REVISION, RUN, REVISION, receipt, with_kernel_evidence
        trial = ci.install_plan({}, ci.proof_trial(FIXTURE)["target"], PACKAGE_REVISION)
        failed = with_kernel_evidence(receipt(trial, "fresh"))
        failed["guests"]["pressure"]["checks"][0]["passed"] = False
        profile = diagnostic.normal_result(failed)
        self.assertEqual(profile, {**trial["target"], "kernel_package_version":PACKAGE_REVISION})
        with self.assertRaises(ValueError):
            ci.validate_receipt(failed, trial, "fresh", RUN, REVISION)
        for key in ("checks", "kernel_packages", "after_restart"):
            broken = copy.deepcopy(failed)
            del broken["guests"]["smoke"][key]
            self.assertIsNone(diagnostic.normal_result(broken))
        self.assertIsNone(diagnostic.normal_result(dict(failed, control="ordinary")))
        job = dict(name="rehearse (fresh)", check_run_url=status.API + "check-runs/10")
        for report, expected in [(json.dumps(profile), [profile]), ("not json", []),
                                 (json.dumps(dict(profile, log="raw")), []),
                                 (json.dumps(dict(profile, parts={"k3s":"v1.37.3+k3s1"})), [])]:
            notes = [dict(title="Homestead rehearsal", annotation_level="failure", message="pressure/disk-pressure-restart"),
                     dict(title="Homestead workload checks", annotation_level="notice", message=report)]
            profiles = []
            self.assertIn("low disk space", status._reasons(job, lambda _: notes, profiles)[0])
            self.assertEqual(expected, profiles)

    def test_diagnostic_preview_does_not_replace_a_release_result(self):
        def fetch(path):
            if "event=schedule" in path:
                return {"workflow_runs": []}
            repo = {"full_name": status.REPO}
            run = dict(path=status.WORKFLOW, event="workflow_dispatch", head_branch="dev", status="completed",
                       run_attempt=1, head_sha="f"*40, repository=repo, head_repository=repo)
            return {"workflow_runs": [dict(run, id=43, display_title="Rolling kernel preview (diagnostic only)"),
                                      dict(run, id=42, display_title="Rehearse tested platform combinations")]}
        self.assertEqual([42], [r["id"] for r in status._runs(fetch)])

    def test_wrapper_is_skipped_and_only_known_failed_checks_reach_settings(self):
        def fetch(path):
            if "/workflows/" in path:
                scheduled = "event=schedule" in path
                repo = {"full_name": status.REPO}
                return {"workflow_runs": [dict(path=status.WORKFLOW, event="schedule" if scheduled else "workflow_dispatch",
                         head_branch="main" if scheduled else "dev", status="completed", run_attempt=1,
                         id=92 if scheduled else 91, head_sha="f"*40, repository=repo, head_repository=repo,
                         conclusion="success" if scheduled else "failure", updated_at="2026-12-10T12:00:00Z")]}
            if "/jobs?" in path:
                wrapper = "/92/" in path
                return {"total_count": 1, "jobs": [dict(run_id=92 if wrapper else 91, head_sha="f"*40,
                        name="dispatch" if wrapper else "rehearse (fresh)", conclusion="success" if wrapper else "failure",
                        check_run_url=status.API+"check-runs/10")]}
            return [{"title":"Homestead rehearsal", "annotation_level":"failure", "message":message}
                    for message in ("pressure/disk-pressure-restart", "other/untrusted-transcript")]
        with tempfile.TemporaryDirectory() as directory:
            status.tick(directory, now=90000, fetch=fetch)
            last = status.summary(directory)["latest"]
            self.assertEqual((91, 1, "failure"), (last["id"], last["attempt"], last["outcome"]))
            self.assertEqual(1, len(last["reasons"]))
            self.assertIn("restart with low disk space", last["reasons"][0])
            def offline(path):
                raise OSError("offline")
            status.tick(directory, now=190000, fetch=offline)
            self.assertEqual(last, status.summary(directory)["latest"])
            self.assertTrue(status.summary(directory)["unavailable"])

    def test_volume_recovery_time_stays_with_the_original_failure(self):
        job = {"name": "rehearse (fresh) · k3s v1.37.3+k3s1 · three-server-ha · Homestead 2.9.1-dev.26",
               "check_run_url": status.API + "check-runs/10"}
        for verified, expected in [(["rwo", "rwx"], "Both original files"), (["rwx"], "Only the shared volume"),
                                   (["rwo"], "Only the single-writer volume"), ([], "Neither original file")]:
            volumes = {mode: {"verified": mode in verified} for mode in ("rwo", "rwx")}
            receipt = {"guests": {"pressure": {"checks": [
                {"check": "disk-pressure-restart", "passed": False},
                {"check": "pressure-relief", "passed": len(verified) == 2, "volumes": volumes,
                 "restored_free_space_floor": "25", "elapsed_seconds": 82}]}}}
            notes = [{"title": "Homestead rehearsal", "annotation_level": "failure", "message": code}
                     for code in diagnostic.failed_checks(receipt)]
            notes.append({"title": "Homestead volume recovery", "annotation_level": "notice",
                          "message": diagnostic.recovery_code(receipt)})
            reason, = status._reasons(job, lambda _: notes)
            self.assertIn("three servers · Homestead 2.9.1-dev.26", reason)
            self.assertNotIn("rehearse (fresh)", reason)
            self.assertIn("restart with low disk space", reason)
            self.assertIn(expected, reason)
            self.assertIn("1m 22s", reason)
        self.assertEqual("", status.recovery_explanation("both/-1"))
        self.assertEqual("", status.recovery_explanation("both/2\nraw output"))
        self.assertIn("could not confirm", status.recovery_explanation("floor"))
