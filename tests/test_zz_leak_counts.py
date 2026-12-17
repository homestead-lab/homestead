"""Near the end of a run: what the tests leave behind may only go down (#1782).

Every CI run used to print three things nobody failed on: bound names a test left
changed (tests/test_zz_bound_state_clean.py: reported, not failed), threads a test left
running (the "network-wait" line of tests/network_guard.py) and cluster reads that
no_cluster() turned away (tests/fakes/kube.py: those tests ran the read-failed path,
which may not be what they mean to test). tests/leak_counts.json holds today's count
of each. Here, at the end of every run:
- a count above the file fails: fix the leak, do not raise the file;
- a count below the file is a note on stderr, not a failure, in a run of the whole suite in one
  process (the order the file was measured in): lower the file to the new number. The file holds
  the counts with our open PRs merged, so on dev alone it can sit above until their leaks are fixed.
A share of CI's split sees a part of the suite, so it can only fail by going above the file. The thread
count is never noted: it reads a few lower in some runs by chance (VARIES_DOWN).

Fix a leak at its source: put the changed name back (tests/rebind.py), join or stop the
thread the test starts (addCleanup), or give the test a Kube() fake that answers what it
reads (tests/fakes/kube.py). LEAK_COUNTS_RECORD=<file> writes this run's counts there.
"""
import json
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bound_guard as GUARD
import network_guard as NETWORK

GUARD.install()
COUNTS_FILE = HERE / "leak_counts.json"
RECORD = os.environ.get("LEAK_COUNTS_RECORD")
# Counts that only ever read lower by chance: a thread that ends by itself before the final check
# is not counted, so across a dozen whole-suite runs this one read 36 to 39 (never above 39). It is
# held to its ceiling but never asked to be lowered; the others read the same in every run.
VARIES_DOWN = {"threads_left_running"}
# What each key counts, in the words of the failure message.
KEYS = {"bound_changes_reported": "bound names a test left changed that bound_leaks.txt does not list",
        "threads_left_running": "threads tests left running when the final check began",
        "cluster_reads_turned_away": "different cluster reads (per test and path) no_cluster() turned away",
        "tests_turned_away": "tests whose cluster reads no_cluster() turned away"}


def measure():
    """This process's four counts. A read is counted once per test and path: a test whose loop reads
    the same path again and again (test_expiry's alert loop read it 1 to 4 times) would move a raw count."""
    listed = GUARD.allowed()
    fakes = sys.modules.get("fakes.kube")
    reads = fakes.no_cluster_reads() if fakes else []
    return {"bound_changes_reported": len({pair for pair in GUARD.others if (*pair, "other") not in listed}),
            "threads_left_running": NETWORK.threads_left(),
            "cluster_reads_turned_away": len(set(reads)),
            "tests_turned_away": len({test for test, _, _ in reads})}


def judge(counts, ceilings, whole_suite):
    """(problems, notes), one line each. Above the file is a problem, in any run. Below it is
    only a note (printed, not failed), and only when this run saw the whole suite in one
    process, the one place a count can be compared exactly: the file's numbers may sit above
    dev's own while open PRs that leak wait to merge, so a failure there would stop dev."""
    problems, notes = [], []
    for key, what in KEYS.items():
        found, ceiling = counts[key], ceilings[key]
        if found > ceiling:
            problems.append(f"{key}: {found} {what}, the file allows {ceiling}: fix the leak, do not raise tests/leak_counts.json")
        elif found < ceiling and whole_suite and key not in VARIES_DOWN:
            notes.append(f"{key}: {found} {what}, the file has {ceiling}: lower it to {found} once no open PR reads more")
    return problems, notes


def whole_suite_ran(ran=None):
    """Every test file before the zz guards ran in this process (the bound guard's own cutoff:
    run_tests.py puts this file before it, so the guards are not part of "the whole suite")."""
    everything = GUARD.files_before((p.stem for p in HERE.glob("test_*.py")), "test_zz_bound_state_clean")
    return GUARD.full_run(GUARD.ran if ran is None else ran, everything)


class LeakCounts(unittest.TestCase):
    def test_what_the_tests_left_has_not_grown(self):
        counts = measure()
        if RECORD:
            Path(RECORD).write_text(json.dumps(counts, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            self.skipTest(f"recorded {counts} to {RECORD}")
        ceilings = json.loads(COUNTS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(sorted(KEYS), sorted(ceilings), "tests/leak_counts.json has the four keys, no more")
        self.assertTrue(all(type(value) is int and value >= 0 for value in ceilings.values()),
                        "tests/leak_counts.json holds whole numbers")
        whole = whole_suite_ran()
        print(f"leak counts: {counts} against the file's {ceilings} ({'whole suite' if whole else 'part of the suite'})",
              file=sys.stderr)
        problems, notes = judge(counts, ceilings, whole)
        for note in notes:
            print(f"leak counts: {note} (a note, not a failure)", file=sys.stderr)
        self.assertEqual([], problems)


class Judging(unittest.TestCase):
    def test_a_run_of_every_file_before_the_guards_is_the_whole_suite(self):
        every = {p.stem for p in HERE.glob("test_*.py") if p.stem < "test_zz_bound_state_clean"}
        self.assertTrue(whole_suite_ran(every))
        self.assertFalse(whole_suite_ran(set(every) - {sorted(every)[0]}))
        self.assertFalse(whole_suite_ran(set()))

    CEILINGS = {"bound_changes_reported": 5, "threads_left_running": 3,
                "cluster_reads_turned_away": 100, "tests_turned_away": 10}

    def counts(self, **changed):
        return {**self.CEILINGS, **changed}

    def test_equal_counts_pass_in_any_run(self):
        for whole in (False, True):
            self.assertEqual(([], []), judge(self.counts(), self.CEILINGS, whole))

    def test_a_count_above_the_file_fails_in_any_run(self):
        for key in KEYS:
            for whole in (False, True):
                problems, notes = judge(self.counts(**{key: self.CEILINGS[key] + 1}), self.CEILINGS, whole)
                self.assertEqual([], notes)
                self.assertEqual(1, len(problems), (key, whole))
                self.assertIn(key, problems[0])
                self.assertIn("do not raise", problems[0])

    def test_a_count_below_the_file_is_a_note_in_a_whole_run_only_never_a_failure(self):
        for key in set(KEYS) - VARIES_DOWN:
            lower = self.counts(**{key: self.CEILINGS[key] - 1})
            self.assertEqual(([], []), judge(lower, self.CEILINGS, False), key)
            problems, notes = judge(lower, self.CEILINGS, True)
            self.assertEqual([], problems, key)
            self.assertEqual(1, len(notes), key)
            self.assertIn(f"lower it to {self.CEILINGS[key] - 1} once no open PR reads more", notes[0])

    def test_the_thread_count_is_held_to_its_ceiling_but_never_asked_to_be_lowered(self):
        lower = self.counts(threads_left_running=self.CEILINGS["threads_left_running"] - 2)
        self.assertEqual(([], []), judge(lower, self.CEILINGS, True))
        higher = self.counts(threads_left_running=self.CEILINGS["threads_left_running"] + 1)
        self.assertEqual(1, len(judge(higher, self.CEILINGS, False)[0]))

    def test_every_count_is_judged_on_its_own(self):
        counts = self.counts(bound_changes_reported=6, threads_left_running=4)
        self.assertEqual(["bound_changes_reported", "threads_left_running"],
                         [line.split(":")[0] for line in judge(counts, self.CEILINGS, True)[0]])
