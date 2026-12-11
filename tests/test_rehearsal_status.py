"""Settings keeps candidate diagnostics separate from the signed recommendations."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import homestead_rehearsal_status as status


class StatusTests(unittest.TestCase):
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
            self.assertIn("disk-pressure restart", last["reasons"][0])
            def offline(path):
                raise OSError("offline")
            status.tick(directory, now=190000, fetch=offline)
            self.assertEqual(last, status.summary(directory)["latest"])
            self.assertTrue(status.summary(directory)["unavailable"])
