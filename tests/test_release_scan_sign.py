"""The release scans the image it publishes and signs it (#1783).

The scan script is run here with a stand-in `docker` that records each call,
so what it would build, pull and scan is read from its own commands. The
release workflow cannot run outside GitHub, so its publish job is read for
the order of its steps: push by digest, scan that digest, sign it, and only
then put the release's tags on it."""
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "security_scan.sh"
RELEASE = ROOT / ".github" / "workflows" / "release.yml"
DIGEST_REF = "ghcr.io/example/homestead@sha256:" + "ab" * 32

FAKE_DOCKER = """#!/bin/sh
printf '%s\\n' "$*" >> "$DOCKER_LOG"
case "$*" in *"$FAIL_ON"*) [ -n "$FAIL_ON" ] && exit 1 ;; esac
exit 0
"""


class ScanScriptTests(unittest.TestCase):
    def scan(self, **env):
        """Run the scan script; return (exit code, docker calls)."""
        with tempfile.TemporaryDirectory() as work:
            bin_dir = Path(work) / "bin"
            bin_dir.mkdir()
            docker = bin_dir / "docker"
            docker.write_text(FAKE_DOCKER)
            docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
            log = Path(work) / "docker.log"
            run_env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "DOCKER_LOG": str(log),
                       "FAIL_ON": "", "REVISION": "0" * 40, **env}
            done = subprocess.run(["sh", str(SCRIPT)], cwd=work, env=run_env, capture_output=True, text=True)
            calls = log.read_text().splitlines() if log.exists() else []
            return done.returncode, calls

    def test_a_pushed_image_is_scanned_by_its_digest_for_each_architecture(self):
        code, calls = self.scan(SCAN_IMAGE=DIGEST_REF)
        self.assertEqual(0, code)
        self.assertFalse([c for c in calls if "build" in c.split()[:2]], "nothing is built: the pushed image is scanned")
        for arch in ("amd64", "arm64"):
            scans = [c for c in calls if f"--platform linux/{arch}" in c]
            self.assertEqual(1, len(scans), calls)
            self.assertTrue(scans[0].endswith(" " + DIGEST_REF), scans[0])
            self.assertIn(f"/reports/{arch}.json", scans[0])

    def test_a_finding_in_the_pushed_image_fails_the_scan(self):
        code, calls = self.scan(SCAN_IMAGE=DIGEST_REF, FAIL_ON="linux/arm64")
        self.assertEqual(1, code)
        self.assertEqual(2, len(calls), "the other architecture is still scanned and reported")

    def test_an_image_named_by_tag_is_refused(self):
        code, calls = self.scan(SCAN_IMAGE="ghcr.io/example/homestead:2.9.1")
        self.assertEqual(2, code)
        self.assertEqual([], calls)

    def test_without_an_image_the_candidate_is_still_built_and_scanned(self):
        # The weekly security workflow scans a fresh build of the source.
        code, calls = self.scan()
        self.assertEqual(0, code)
        builds = [c for c in calls if c.startswith("buildx build --pull")]
        self.assertEqual(["linux/amd64", "linux/arm64"], [re.search(r"--platform (\S+)", b).group(1) for b in builds])


class ReleaseWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.safe_load(RELEASE.read_text())
        cls.steps = cls.workflow["jobs"]["publish"]["steps"]

    def index(self, predicate, what):
        found = [i for i, step in enumerate(self.steps) if predicate(step)]
        self.assertEqual(1, len(found), what)
        return found[0]

    def test_the_image_is_pushed_untagged_then_scanned_signed_and_tagged_in_that_order(self):
        push = self.index(lambda s: s.get("id") == "build", "the push step")
        pushed = self.steps[push]["with"]
        self.assertNotIn("tags", pushed, "the push puts no release tag on the image")
        self.assertIn("push-by-digest=true", pushed["outputs"])
        scan = self.index(lambda s: "security_scan.sh" in s.get("run", ""), "the scan step")
        self.assertIn("steps.build.outputs.digest", self.steps[scan]["env"]["SCAN_IMAGE"])
        sign = self.index(lambda s: "cosign sign" in s.get("run", ""), "the signing step")
        self.assertIn("steps.build.outputs.digest", str(self.steps[sign].get("env", "")) + self.steps[sign]["run"])
        tag = self.index(lambda s: "steps.meta.outputs.tags" in str(s.get("env", "")) + s.get("run", ""), "the tagging step")
        chart = self.index(lambda s: s.get("name") == "Publish Helm chart", "the chart step")
        self.assertLess(push, scan)
        self.assertLess(scan, sign)
        self.assertLess(sign, tag)
        self.assertLess(tag, chart)

    def test_no_other_build_step_pushes_or_tags(self):
        builds = [s for s in self.steps if s.get("uses", "").startswith("docker/build-push-action@")]
        self.assertGreater(len(builds), 1)
        for step in builds:
            if step.get("id") == "build":
                continue
            self.assertIs(False, step["with"].get("push", False), step.get("name"))
            self.assertNotIn("tags", step["with"], step.get("name"))
            self.assertNotIn("push=true", str(step["with"].get("outputs", "")), step.get("name"))

    def test_the_tags_go_on_the_pushed_digest_and_are_read_back(self):
        tag = next(s for s in self.steps if "steps.meta.outputs.tags" in str(s.get("env", "")))
        self.assertEqual("${{ steps.build.outputs.digest }}", tag["env"]["DIGEST"])
        self.assertIn('imagetools create "${args[@]}" "$IMAGE@$DIGEST"', tag["run"])
        self.assertIn("imagetools inspect", tag["run"])
        self.assertIn('[ "$tagged" = "$DIGEST" ]', tag["run"])

    def test_signing_is_keyless_from_the_workflow_and_checked(self):
        sign = next(s for s in self.steps if "cosign sign" in s.get("run", ""))
        self.assertEqual("${{ steps.build.outputs.digest }}", sign["env"]["DIGEST"])
        self.assertNotRegex(sign["run"], r"--key\b")
        self.assertIn("cosign verify", sign["run"])
        verify = sign["run"][sign["run"].index("cosign verify"):]
        self.assertIn("--certificate-oidc-issuer https://token.actions.githubusercontent.com", verify)
        self.assertIn("--certificate-identity", verify)

    def test_only_the_publish_job_can_sign_or_push(self):
        def granted(job):
            # A job's own permissions replace the workflow's; without them it has the workflow's.
            own = self.workflow["jobs"][job].get("permissions")
            return self.workflow.get("permissions", {}) if own is None else own
        self.assertEqual("read", self.workflow["permissions"].get("contents"))
        for job in self.workflow["jobs"]:
            perms = granted(job)
            wanted = "write" if job == "publish" else None
            self.assertEqual(wanted, perms.get("id-token"), job)
            self.assertEqual(wanted, perms.get("packages"), job)

    def test_every_action_is_pinned_by_commit(self):
        uses = re.findall(r"^\s*(?:- )?uses:\s*(\S+)", RELEASE.read_text(), re.M)
        self.assertTrue(uses)
        for ref in uses:
            self.assertRegex(ref, r"@[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
