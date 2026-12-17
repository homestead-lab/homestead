"""A push to dev that only merges a pull request whose own CI run passed on the
very same tree skips the heavy jobs (scripts/ci_tree_tested.py, #1792).

The GitHub API answers are the ones the API gave for real pull request runs
(tests/fixtures/ci_tree_tested/, trimmed to the fields read). Anything the decision
cannot confirm (an API error, no run, a run that did not pass, another tree, a record
not made by the changes job) answers "not tested", and a push that changes the workflows
or the script is never asked about, so the push runs its checks as before."""
import copy
import io
import json
import shutil
import subprocess
import sys
import threading
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_tree_tested as T
from test_ci_change_filter import clean_env, paths_script

FIXTURES = ROOT / "tests" / "fixtures" / "ci_tree_tested"
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"

HEAD = "a" * 40
BEFORE = "b" * 40
TREE = "c" * 40
OTHER_TREE = "d" * 40
PR_HEAD = "389bad35e05ecb58ad025a1b4e100ce14d77d251"   # the head of the recorded passed run
FAILED_HEAD = "fcc0fd9848c2c714f7074fdc8dc562293f06a994"  # the head of the recorded failed run
RUN_ID = 49376457080


def answer(name):
    return json.loads((FIXTURES / name).read_text())


CHANGES_RAN = "2026-12-14T19:45:44Z"     # inside the recorded changes job (19:45:40-19:45:46)
AFTER_CHANGES = "2026-12-14T19:48:06Z"   # when the recorded dialogs-2 job uploaded its artifact


def with_tree_artifact(tree, created_at=CHANGES_RAN):
    """The recorded artifact list of the passed run, plus the tree record its
    changes job now uploads, in the shape of the recorded artifacts."""
    listing = answer("artifacts-passed.json")
    record = copy.deepcopy(listing["artifacts"][0])
    record.update(id=record["id"] + 1, name=T.PREFIX + tree, size_in_bytes=41, created_at=created_at)
    return {"total_count": 1, "artifacts": [record]}


class FakeApi:
    """The API as the decision reads it: path -> recorded answer."""

    def __init__(self, answers):
        self.answers = answers
        self.asked = []

    def __call__(self, path):
        self.asked.append(path)
        for prefix, reply in self.answers.items():
            if path.startswith(prefix):
                if isinstance(reply, Exception):
                    raise reply
                return reply
        raise AssertionError("not recorded: " + path)


def runs_path(head):
    return "actions/workflows/ci.yml/runs?event=pull_request&head_sha=" + head


def artifacts_path(run_id, tree):
    return f"actions/runs/{run_id}/artifacts?name={T.PREFIX}{tree}"


def jobs_path(run_id):
    return f"actions/runs/{run_id}/jobs?filter=latest"


def passed_api(tree=TREE, created_at=CHANGES_RAN, jobs=None):
    return FakeApi({runs_path(PR_HEAD): answer("runs-passed.json"),
                    artifacts_path(RUN_ID, tree): with_tree_artifact(tree, created_at),
                    jobs_path(RUN_ID): jobs if jobs is not None else answer("jobs-passed.json")})


class Decision(unittest.TestCase):
    def decide(self, api, parents=(BEFORE, PR_HEAD), tree=TREE):
        return T.decide(sha=HEAD, parents=list(parents), tree=tree, api=api)

    def test_a_merge_whose_pull_request_run_passed_on_this_tree_is_tested(self):
        tested, reason = self.decide(passed_api())
        self.assertTrue(tested, reason)
        self.assertIn(str(RUN_ID), reason)

    def test_another_tree_is_not_tested(self):
        api = FakeApi({runs_path(PR_HEAD): answer("runs-passed.json"),
                       artifacts_path(RUN_ID, OTHER_TREE): answer("artifacts-none.json")})
        tested, reason = self.decide(api, tree=OTHER_TREE)
        self.assertFalse(tested)
        self.assertIn("another tree", reason)

    def test_a_record_for_another_tree_in_the_answer_does_not_count(self):
        """Only the exact name counts, whatever the API's name filter returns."""
        api = FakeApi({runs_path(PR_HEAD): answer("runs-passed.json"),
                       artifacts_path(RUN_ID, OTHER_TREE): with_tree_artifact(TREE)})
        self.assertFalse(self.decide(api, tree=OTHER_TREE)[0])

    def test_a_record_made_after_the_changes_job_is_not_tested(self):
        """The pull request's own code runs in later jobs of the same run: a record
        they made does not count."""
        for created_at in (AFTER_CHANGES, "2026-12-14T19:45:39Z"):
            with self.subTest(created_at=created_at):
                tested, reason = self.decide(passed_api(created_at=created_at))
                self.assertFalse(tested)
                self.assertIn("not made by its changes job", reason)

    def test_a_record_made_at_the_changes_jobs_last_second_counts(self):
        self.assertTrue(self.decide(passed_api(created_at="2026-12-14T19:45:46Z"))[0])

    def test_without_one_passed_changes_job_it_is_not_tested(self):
        for change in ("missing", "failed", "twice", "more than a page"):
            with self.subTest(change=change):
                jobs = answer("jobs-passed.json")
                changes = next(job for job in jobs["jobs"] if job["name"] == "changes")
                if change == "missing":
                    jobs["jobs"].remove(changes)
                    jobs["total_count"] -= 1
                elif change == "failed":
                    changes["conclusion"] = "failure"
                elif change == "twice":
                    jobs["jobs"].append(dict(changes, id=changes["id"] + 1))
                    jobs["total_count"] += 1
                else:
                    jobs["total_count"] = 101
                self.assertFalse(self.decide(passed_api(jobs=jobs))[0])

    def test_a_failed_pull_request_run_is_not_tested(self):
        api = FakeApi({runs_path(FAILED_HEAD): answer("runs-failed.json"),
                       artifacts_path(49303524832, TREE): with_tree_artifact(TREE)})
        tested, reason = self.decide(api, parents=(BEFORE, FAILED_HEAD))
        self.assertFalse(tested)
        self.assertIn("failure", reason)

    def test_a_run_still_going_is_not_tested(self):
        runs = answer("runs-passed.json")
        runs["workflow_runs"][0].update(status="in_progress", conclusion=None)
        api = FakeApi({runs_path(PR_HEAD): runs, artifacts_path(RUN_ID, TREE): with_tree_artifact(TREE)})
        self.assertFalse(self.decide(api)[0])

    def test_only_the_latest_run_for_the_head_counts(self):
        """An older pass does not cover a newer run that failed on the same head."""
        runs = answer("runs-passed.json")
        newer = dict(runs["workflow_runs"][0], id=RUN_ID + 5, run_number=3507, conclusion="failure",
                     created_at="2026-12-14T20:45:38Z")
        runs["workflow_runs"].insert(0, newer)
        runs["total_count"] = 2
        api = FakeApi({runs_path(PR_HEAD): runs, artifacts_path(RUN_ID, TREE): with_tree_artifact(TREE),
                       artifacts_path(RUN_ID + 5, TREE): with_tree_artifact(TREE)})
        self.assertFalse(self.decide(api)[0])

    def test_no_pull_request_run_is_not_tested(self):
        api = FakeApi({runs_path(PR_HEAD): answer("runs-none.json")})
        tested, reason = self.decide(api)
        self.assertFalse(tested)
        self.assertIn("no pull request run", reason)

    def test_a_run_of_another_head_or_event_does_not_count(self):
        for change in ({"head_sha": "e" * 40}, {"event": "push"}, {"path": ".github/workflows/demo.yml"}):
            with self.subTest(change=change):
                runs = answer("runs-passed.json")
                runs["workflow_runs"][0].update(change)
                api = FakeApi({runs_path(PR_HEAD): runs, artifacts_path(RUN_ID, TREE): with_tree_artifact(TREE)})
                self.assertFalse(self.decide(api)[0])

    def test_more_runs_than_one_page_is_not_tested(self):
        runs = answer("runs-passed.json")
        runs["total_count"] = 101
        self.assertFalse(self.decide(FakeApi({runs_path(PR_HEAD): runs}))[0])

    def test_an_api_error_is_not_tested(self):
        for error in (OSError("HTTP Error 403: rate limit"), ValueError("not JSON")):
            with self.subTest(error=error):
                tested, reason = self.decide(FakeApi({runs_path(PR_HEAD): error}))
                self.assertFalse(tested)
                self.assertIn(str(error), reason)

    def test_an_answer_of_another_shape_is_not_tested(self):
        for reply in ({}, {"total_count": 1, "workflow_runs": [{}]}, [], {"total_count": 1, "workflow_runs": None}):
            with self.subTest(reply=reply):
                self.assertFalse(self.decide(FakeApi({runs_path(PR_HEAD): reply}))[0])

    def test_a_commit_that_is_not_a_merge_is_not_tested_and_asks_nothing(self):
        for parents in ((BEFORE,), (BEFORE, PR_HEAD, "f" * 40)):
            with self.subTest(parents=parents):
                api = passed_api()
                self.assertFalse(self.decide(api, parents=parents)[0])
                self.assertEqual([], api.asked)

    def test_a_malformed_id_is_not_tested_and_asks_nothing(self):
        for field in ("tree", "head"):
            with self.subTest(field=field):
                api = passed_api()
                if field == "tree":
                    tested, _ = self.decide(api, tree="c" * 39 + "&x=1")
                else:
                    tested, _ = self.decide(api, parents=(BEFORE, "../" + "a" * 37))
                self.assertFalse(tested)
                self.assertEqual([], api.asked)


class CommandLine(unittest.TestCase):
    """What the changes job reads: "true" or "false" on stdout, the reason on stderr."""

    def run_main(self, api, parents=(BEFORE, PR_HEAD)):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = T.main(["--commit", " ".join((HEAD, *parents)), "--tree", TREE], api=api)
        return code, out.getvalue().strip(), err.getvalue()

    def test_tested_prints_true(self):
        code, out, err = self.run_main(passed_api())
        self.assertEqual((0, "true"), (code, out))
        self.assertIn(str(RUN_ID), err)

    def test_not_tested_prints_false(self):
        code, out, err = self.run_main(FakeApi({runs_path(PR_HEAD): answer("runs-none.json")}))
        self.assertEqual((0, "false"), (code, out))
        self.assertIn("no pull request run", err)

    def test_an_unexpected_failure_prints_false(self):
        code, out, _ = self.run_main(FakeApi({runs_path(PR_HEAD): RuntimeError("boom")}))
        self.assertEqual((0, "false"), (code, out))

    def test_a_commit_that_is_not_a_merge_prints_false(self):
        code, out, _ = self.run_main(passed_api(), parents=(BEFORE,))
        self.assertEqual((0, "false"), (code, out))


class Workflow(unittest.TestCase):
    """The pull request side records the tree under the name the decision looks for,
    and the changes job, alone, may read workflow runs."""

    def test_pull_request_runs_record_their_tree_under_the_decisions_name(self):
        text = WORKFLOW.read_text()
        self.assertIn("name=" + T.PREFIX + "$tree", text.replace('"', ""))

    def test_the_push_side_runs_the_script_isolated_on_every_changed_name(self):
        """-I: a scripts/json.py the push brings is not imported in its place.
        --no-renames: a file moved out of .github/workflows/ still counts there."""
        script = paths_script()
        self.assertIn("python3 -I scripts/ci_tree_tested.py", script)
        self.assertNotRegex(script, r"python3 (?!-I )\S*ci_tree_tested")
        self.assertIn("git diff --name-only --no-renames", script)

    def test_only_the_changes_job_reads_workflow_runs(self):
        text = WORKFLOW.read_text()
        granted = lambda block: [line.strip() for line in block.splitlines() if line.startswith("      ")
                                 and line.strip() in ("actions: read", "contents: read")]
        changes = text.split("\n  changes:\n", 1)[1].split("\n  self-data-k3s:\n", 1)[0]
        self.assertEqual(["contents: read", "actions: read"], granted(changes))
        self.assertNotIn("actions: read", [line.strip() for line in text.replace(changes, "").splitlines()])


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "needs git and bash")
class ChangesJob(unittest.TestCase):
    """The changes job's own script, run as CI runs it on a push, against a local
    server that answers as the recorded API does."""

    def setUp(self):
        self.asked = []
        self.answers = {}
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                test.asked.append((self.path, self.headers.get("Authorization")))
                path = self.path.split("/repos/example/homestead/", 1)[-1]
                reply = next((body for prefix, body in test.answers.items() if path.startswith(prefix)), None)
                body = json.dumps(reply).encode()
                self.send_response(200 if reply is not None else 404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git("init", "-q", "-b", "dev")
        self.git("config", "user.email", "ci@example.com")
        self.git("config", "user.name", "CI")
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")
        self.git("remote", "add", "origin", str(self.repo))
        for source in (Path(".github/workflows/ci.yml"), Path("scripts/ci_tree_tested.py")):
            (self.repo / source).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / source, self.repo / source)
        (self.repo / "server").mkdir()
        (self.repo / "server" / "homestead_jobs.py").write_text("before\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.before = self.git("rev-parse", "HEAD")
        self.git("checkout", "-qb", "topic")
        (self.repo / "server" / "homestead_jobs.py").write_text("after\n")
        self.git("commit", "-qam", "change")
        self.pr_head = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "dev")
        self.git("merge", "-q", "--no-ff", "-m", "Merge pull request #1 from example/topic", "topic")
        self.tree = self.git("rev-parse", "HEAD^{tree}")

    def git(self, *args):
        done = subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True,
                              text=True, env=clean_env())
        return done.stdout.strip()

    def record(self, run_conclusion="success", tree=None):
        runs = answer("runs-passed.json")
        runs["workflow_runs"][0].update(head_sha=self.pr_head, conclusion=run_conclusion)
        self.answers[runs_path(self.pr_head)] = runs
        self.answers[f"actions/runs/{RUN_ID}/artifacts"] = with_tree_artifact(tree or self.tree)
        self.answers[f"actions/runs/{RUN_ID}/jobs"] = answer("jobs-passed.json")

    def merge_touching(self, name):
        """A second pull request merged into dev that also changes this file."""
        self.before = self.git("rev-parse", "HEAD")
        branch = "topic-" + name.replace("/", "-")
        self.git("checkout", "-qb", branch)
        (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
        with open(self.repo / name, "a") as changed:
            changed.write("# changed\n")
        (self.repo / "server" / "homestead_jobs.py").write_text("again\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "change again")
        self.pr_head = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "dev")
        self.git("merge", "-q", "--no-ff", "-m", "Merge pull request #2 from example/" + branch, branch)
        self.tree = self.git("rev-parse", "HEAD^{tree}")

    def outputs(self, event="push", ref="refs/heads/dev"):
        out = self.repo / "github-output"
        env = clean_env(EVENT=event, REF=ref, BEFORE=self.before, GITHUB_OUTPUT=str(out),
                        GITHUB_API_URL=f"http://127.0.0.1:{self.server.server_address[1]}",
                        GITHUB_REPOSITORY="example/homestead", GITHUB_TOKEN="test-token")
        done = subprocess.run(["bash", "-e", "-c", paths_script()], cwd=self.repo, env=env,
                              capture_output=True, text=True)
        self.assertEqual(0, done.returncode, done.stderr)
        return dict(line.split("=", 1) for line in out.read_text().split())

    def test_a_merge_tested_on_its_tree_runs_no_heavy_job(self):
        self.record()
        self.assertEqual({"ui": "false", "installer": "false", "self_data": "false", "code": "false"},
                         self.outputs())
        self.assertTrue(all(auth == "Bearer test-token" for _, auth in self.asked), self.asked)

    def test_a_merge_tested_on_another_tree_runs_as_before(self):
        self.record(tree=OTHER_TREE)
        self.assertEqual("true", self.outputs()["code"])

    def test_a_merge_whose_run_failed_runs_as_before(self):
        self.record(run_conclusion="failure")
        self.assertEqual("true", self.outputs()["code"])

    def test_an_api_that_does_not_answer_runs_as_before(self):
        self.assertEqual("true", self.outputs()["code"])

    def test_a_merge_that_changes_the_workflows_or_the_script_does_not_ask(self):
        """Checked in the workflow, before the script runs: the script never judges a
        push that changes it."""
        for name in (".github/workflows/release.yml", "scripts/ci_tree_tested.py"):
            with self.subTest(name=name):
                self.merge_touching(name)
                self.record()
                self.asked.clear()
                self.assertEqual("true", self.outputs()["code"])
                self.assertEqual([], self.asked)

    def test_main_and_pull_requests_do_not_ask(self):
        self.record()
        for event, ref in (("push", "refs/heads/main"), ("pull_request", "refs/pull/1/merge")):
            with self.subTest(event=event):
                self.assertEqual("true", self.outputs(event, ref)["code"])
        self.assertEqual([], self.asked)


if __name__ == "__main__":
    unittest.main()
