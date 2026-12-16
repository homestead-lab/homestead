import contextlib
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import run_tests as RUN
sys.path.insert(0, str(RUN.TESTS))
import network_guard as NETWORK


@contextlib.contextmanager
def own_guard():
    """A run inside this test process (RUN.run) with a network record of its own.
    run() ends with the guard's report, and the guard keeps one record for the whole
    process: without this, a thread another file's test left behind that reached the
    network failed the nested run (seen twice in a row in one shard), and the nested
    report used up the process's one wait for left-over threads before its own final
    check. Marked as waited here: the nested run's tests start no threads to wait for.
    What was refused meanwhile goes back into the process's record on the way out, so
    another thread's call in that time still reaches the final check."""
    outer, own = NETWORK.seen, {}
    try:
        with mock.patch.object(NETWORK, "seen", own), mock.patch.object(NETWORK, "_settled", [True]), \
                mock.patch.object(NETWORK, "_waited", {}):
            yield
    finally:
        with NETWORK._lock:
            for test, calls in own.items():
                outer.setdefault(test, []).extend(calls)


class ShardTests(unittest.TestCase):
    def test_every_test_file_runs_in_exactly_one_share(self):
        files = RUN.test_files()
        for count in (1, 3, 4):
            shares = [RUN.shard(files, k, count) for k in range(1, count + 1)]
            flat = [path for share in shares for path in share]
            self.assertEqual(sorted(files), sorted(flat), count)

    def test_shares_are_the_same_on_every_run(self):
        files = RUN.test_files()
        self.assertEqual(RUN.shard(files, 2, 4), RUN.shard(list(reversed(files)), 2, 4))



class NoClusterSummaryTests(unittest.TestCase):
    """A file under no_cluster() is not seen by the network guard, so the run says
    what no_cluster() turned away instead (advisory, like the guard)."""

    def test_the_run_ends_with_what_no_cluster_turned_away(self):
        import contextlib
        import io
        sys.path.insert(0, str(RUN.TESTS)); sys.path.insert(0, str(RUN.TESTS.parent / "server"))
        import homestead_kube as K
        from fakes.kube import no_cluster

        def reads_the_cluster():
            with no_cluster(), contextlib.suppress(OSError):
                K.kget("/api/v1/nodes")
        one = unittest.TestSuite([unittest.FunctionTestCase(reads_the_cluster)])
        out = io.StringIO()
        # Another file's test in this process reached the network (a thread it left
        # behind): the nested run reports its own tests, not that one.
        elsewhere = "test_elsewhere.T.test_it"
        calls = [("connect to ('192.0.2.1', 9100)", "server/elsewhere.py:1 (read)")]
        late = ("connect to ('192.0.2.2', 9100)", "server/elsewhere.py:2 (read)")
        settled = list(NETWORK._settled)
        with mock.patch.object(NETWORK, "seen", {elsewhere: list(calls)}):
            with mock.patch.object(RUN.unittest.defaultTestLoader, "loadTestsFromNames", lambda names: one), \
                    mock.patch.dict(RUN.os.environ), own_guard(), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                self.assertTrue(RUN.run([]))
                # A left-over thread refused while the nested record is in place.
                NETWORK.seen.setdefault("test_elsewhere.T.test_late", []).append(late)
            self.assertEqual({elsewhere: calls, "test_elsewhere.T.test_late": [late]}, NETWORK.seen,
                             "the process's own record keeps what it had and what was refused meanwhile")
        self.assertEqual(settled, NETWORK._settled, "the process's final wait for left-over threads is still to come")
        self.assertRegex(out.getvalue(), r"(?m)^no_cluster: \d+ requests from \d+ tests turned away \(top: ")


class PodNameTests(unittest.TestCase):
    """Homestead reads its pod name from HOSTNAME. A CI runner has none and a container has
    its own, so a run gives every test the same one: the machine does not decide whether a
    test takes the path a pod takes (#1410's read of Homestead's own pod went unseen in CI)."""

    def test_the_tests_of_a_run_see_the_run_s_pod_name_whatever_the_machine_has(self):
        import contextlib
        import io
        for machine in ({}, {"HOSTNAME": "ci-box"}):
            seen = []
            one = unittest.TestSuite([unittest.FunctionTestCase(lambda: seen.append(RUN.os.environ.get("HOSTNAME")))])
            with self.subTest(machine=machine), mock.patch.dict(RUN.os.environ, machine), \
                    mock.patch.object(RUN.unittest.defaultTestLoader, "loadTestsFromNames", lambda names: one), \
                    own_guard(), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                if not machine:
                    RUN.os.environ.pop("HOSTNAME", None)
                RUN.run([])
                self.assertEqual([RUN.POD_NAME], seen)


class DataDirTests(unittest.TestCase):
    """Homestead keeps its data under DATA_DIR (/data when unset). On CI's runner /data
    cannot be made, so a test that writes to the shared store without a folder of its own
    fails there. A run gives every machine the same: a DATA_DIR that cannot be made, so such
    a test fails everywhere and never writes into a real Homestead's data (#1749)."""

    def run_one(self, machine, test):
        import io
        one = unittest.TestSuite([unittest.FunctionTestCase(test)])
        with mock.patch.dict(RUN.os.environ, machine), \
                mock.patch.object(RUN.unittest.defaultTestLoader, "loadTestsFromNames", lambda names: one), \
                own_guard(), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            if "DATA_DIR" not in machine:
                RUN.os.environ.pop("DATA_DIR", None)
            passed = RUN.run([])
            after = RUN.os.environ.get("DATA_DIR")
        return passed, after

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root writes past folder permissions")
    def test_a_test_that_writes_to_the_data_folder_fails_whatever_the_machine_has(self):
        with tempfile.TemporaryDirectory() as real:
            pathlib.Path(real, "settings.json").write_text("{}")
            for machine in ({}, {"DATA_DIR": real}):
                seen = []
                with self.subTest(machine=machine):
                    def write():
                        folder = RUN.os.environ["DATA_DIR"]
                        seen.append(folder)
                        RUN.os.makedirs(folder, exist_ok=True)
                        pathlib.Path(folder, "leak.json").write_text("{}")
                    passed, after = self.run_one(machine, write)
                    self.assertFalse(passed, "the write fails, as it does on CI")
                    [folder] = seen
                    self.assertNotIn(folder, ("/data", real))
                    self.assertFalse(pathlib.Path(folder).parent.exists(), "the run's folder is removed at its end")
                    self.assertEqual(machine.get("DATA_DIR"), after, "the machine's own setting comes back")
            self.assertEqual(["settings.json"], RUN.os.listdir(real))

    def test_a_test_with_its_own_folder_is_unaffected(self):
        def own():
            with tempfile.TemporaryDirectory() as folder:
                pathlib.Path(folder, "usage.json").write_text("{}")
        self.assertEqual((True, None), self.run_one({}, own))


class GuardInEveryRunTests(unittest.TestCase):
    """The leak guard checks what the tests before it left bound, so every
    share runs it, last; a leak in a share without it went unseen (#1068)."""

    def planned(self, argv):
        ran = []
        with mock.patch.object(RUN, "run", lambda files: ran.append(list(files)) or True), \
                mock.patch.object(RUN, "changed_paths", lambda base: {"server/server.py"}):
            self.assertEqual(0, RUN.main(argv))
        return ran[0]

    def test_every_share_ends_with_the_guard_once(self):
        for count in (1, 4, 8):
            for k in range(1, count + 1):
                files = self.planned(["--shard", f"{k}/{count}"])
                self.assertEqual(RUN.GUARD, files[-1], (k, count))
                self.assertEqual(1, files.count(RUN.GUARD), (k, count))

    def test_shared_guards_do_not_displace_tests_from_one_share(self):
        a, b = RUN.test_files()[:2]
        times = {a.name: 1, b.name: 1, RUN.LEAK_GUARD.name: 1, RUN.BOUND_GUARD.name: 10, RUN.GUARD.name: 0}
        with mock.patch.object(RUN, "test_files", return_value=[a, b, RUN.LEAK_GUARD, RUN.BOUND_GUARD, RUN.GUARD]), \
                mock.patch.object(RUN, "load_durations", return_value=times):
            shares = [self.planned(["--shard", f"{k}/2"]) for k in (1, 2)]
        guards = [RUN.LEAK_GUARD, RUN.BOUND_GUARD, RUN.GUARD]
        self.assertEqual([[a, *guards], [b, *guards]], shares)

    def test_a_changed_run_ends_with_the_guard_once(self):
        files = self.planned(["--changed", "dev"])
        self.assertEqual(RUN.GUARD, files[-1])
        self.assertEqual(1, files.count(RUN.GUARD))

    def test_the_guard_is_a_test_file_and_stays_quick(self):
        self.assertIn(RUN.GUARD, RUN.test_files())
        self.assertLess(RUN.load_durations().get(RUN.GUARD.name, 0), 1.0)

    def test_the_bound_state_guard_runs_once_just_before_it(self):
        """test_zz_bound_state_clean checks every bound name the same way, so every run has it too."""
        self.assertIn(RUN.BOUND_GUARD, RUN.test_files())
        for argv in (["--shard", "1/4"], ["--shard", "4/4"], ["--shard", "3/8"], ["--changed", "dev"]):
            files = self.planned(argv)
            self.assertEqual([RUN.BOUND_GUARD, RUN.GUARD], files[-2:], argv)
            self.assertEqual(1, files.count(RUN.BOUND_GUARD), argv)

    def test_the_leak_count_guard_runs_once_before_the_other_two(self):
        """test_zz_leak_counts counts what the whole run left, so it comes after every other file."""
        self.assertIn(RUN.LEAK_GUARD, RUN.test_files())
        for argv in (["--shard", "1/4"], ["--shard", "4/4"], ["--shard", "3/8"], ["--changed", "dev"]):
            files = self.planned(argv)
            self.assertEqual([RUN.LEAK_GUARD, RUN.BOUND_GUARD, RUN.GUARD], files[-3:], argv)
            self.assertEqual(1, files.count(RUN.LEAK_GUARD), argv)


class TimedShardTests(unittest.TestCase):
    """Shares balanced by the seconds in tests/durations.json, with the file
    size standing in for a file that has no recorded time."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)

    def make(self, sizes):
        files = []
        for name, size in sizes.items():
            (self.root / name).write_text("x" * size)
            files.append(self.root / name)
        return files

    def shares(self, files, count, durations):
        return [[p.name for p in RUN.shard(files, k, count, durations)] for k in range(1, count + 1)]

    def test_recorded_seconds_decide_the_shares_not_the_size(self):
        # By size the big file is heavy; by time the small one is.
        files = self.make({"test_big.py": 9000, "test_slow.py": 100, "test_a.py": 500, "test_b.py": 500})
        durations = {"test_big.py": 1.0, "test_slow.py": 40.0, "test_a.py": 1.0, "test_b.py": 1.0}
        self.assertEqual([["test_slow.py"], ["test_a.py", "test_b.py", "test_big.py"]], self.shares(files, 2, durations))

    def test_a_file_with_no_recorded_time_is_weighed_by_its_size(self):
        # test_new.py has no time. At the recorded rate (30 s over 300 bytes)
        # its 150 bytes weigh 15 s, so it comes after test_a.py's 20 s; as raw
        # bytes (150) it would outweigh every recorded file and go first.
        files = self.make({"test_a.py": 100, "test_b.py": 100, "test_c.py": 100, "test_new.py": 150})
        durations = {"test_a.py": 20.0, "test_b.py": 0.0, "test_c.py": 10.0}
        self.assertEqual([["test_a.py", "test_b.py"], ["test_c.py", "test_new.py"]], self.shares(files, 2, durations))

    def test_with_no_recorded_times_the_shares_go_by_size(self):
        files = self.make({"test_a.py": 900, "test_b.py": 500, "test_c.py": 400})
        self.assertEqual([["test_a.py"], ["test_b.py", "test_c.py"]], self.shares(files, 2, {}))

    def test_files_rounded_to_zero_are_spread_across_shares(self):
        files = self.make({f"test_{n}.py": 100 for n in range(40)})
        durations = {path.name: 0.0 for path in files}
        shares = self.shares(files, 4, durations)
        self.assertEqual([10] * 4, [len(share) for share in shares])
        self.assertEqual(shares, self.shares(list(reversed(files)), 4, durations))

    def test_unknown_and_stale_names_still_land_in_exactly_one_share(self):
        files = self.make({f"test_{n}.py": 100 + n for n in range(12)})
        durations = {"test_1.py": 5.0, "test_2.py": 7.5, "test_gone.py": 99.0}
        for count in (1, 3, 5, 13):
            flat = sorted(name for share in self.shares(files, count, durations) for name in share)
            self.assertEqual(sorted(p.name for p in files), flat, count)
            self.assertEqual(self.shares(files, count, durations),
                             self.shares(list(reversed(files)), count, durations), count)

    def test_no_share_is_heavier_than_the_mean_plus_the_largest_file(self):
        seconds = [41.0, 30.0, 22.0, 9.5, 9.0, 8.0, 3.0, 2.5, 1.0, 1.0, 0.5, 0.2, 0.1, 0.0]
        files = self.make({f"test_{n}.py": 100 for n in range(len(seconds))})
        durations = {f"test_{n}.py": s for n, s in enumerate(seconds)}
        for count in (2, 4, 6):
            loads = [sum(durations[name] for name in share) for share in self.shares(files, count, durations)]
            self.assertLessEqual(max(loads), max(max(seconds), sum(seconds) / count + max(seconds)), count)
            if count >= 4:  # the largest file alone sets the floor
                self.assertEqual(max(seconds), max(loads), count)

    def test_the_committed_file_gives_seconds_by_test_file_name(self):
        durations = RUN.load_durations()
        self.assertTrue(durations)
        for name, seconds in durations.items():
            self.assertRegex(name, r"^test_\w+\.py$")
            self.assertIsInstance(seconds, (int, float))
            self.assertGreaterEqual(seconds, 0)

    def test_a_missing_file_means_no_recorded_times(self):
        self.assertEqual({}, RUN.load_durations(self.root / "durations.json"))

    def test_a_file_that_does_not_read_means_no_recorded_times(self):
        """Conflict markers or a cut-short write: shares fall back to sizes."""
        path = self.root / "durations.json"
        for text in ("<<<<<<< HEAD\n{", '["test_a.py"]', "", "{\"test_a.py\": 1"):
            with self.subTest(text=text):
                path.write_text(text)
                self.assertEqual({}, RUN.load_durations(path))

    def test_only_seconds_are_kept(self):
        path = self.root / "durations.json"
        path.write_text('{"test_a.py": 1.5, "test_b.py": null, "test_c.py": "2", "test_d.py": true, "test_e.py": -1}')
        self.assertEqual({"test_a.py": 1.5}, RUN.load_durations(path))


class RecordTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(RUN.os.environ)   # record_durations() sets the run's pod name
        patch.start()
        self.addCleanup(patch.stop)

    def test_each_file_is_timed_once_and_rounded(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = pathlib.Path(folder.name)
        ran = []
        files = []
        for name in ("test_zz_recorded_one", "test_zz_recorded_two"):
            (root / f"{name}.py").write_text(
                "import unittest\n"
                "class T(unittest.TestCase):\n"
                f"    def test_it(self): RAN.append({name!r})\n")
            files.append(root / f"{name}.py")
        sys.path.insert(0, str(root))
        self.addCleanup(sys.path.remove, str(root))
        for name in ("test_zz_recorded_one", "test_zz_recorded_two"):
            __import__(name).RAN = ran
            self.addCleanup(sys.modules.pop, name, None)
        ticks = iter([0.0, 1.234, 10.0, 10.004])
        self.assertEqual({"test_zz_recorded_one.py": 1.23, "test_zz_recorded_two.py": 0.0},
                         RUN.record_durations(files, clock=lambda: next(ticks)))
        self.assertEqual(["test_zz_recorded_one", "test_zz_recorded_two"], ran)

    def test_a_failing_file_keeps_its_last_time_or_has_none(self):
        """A file that fails is often cut short: its time would be too low."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = pathlib.Path(folder.name)
        files = []
        for name in ("test_zz_failing_one", "test_zz_failing_two", "test_zz_passing"):
            body = "self.assertTrue(True)" if name == "test_zz_passing" else "self.fail('no')"
            (root / f"{name}.py").write_text(
                "import unittest\n"
                "class T(unittest.TestCase):\n"
                f"    def test_it(self): {body}\n")
            files.append(root / f"{name}.py")
            self.addCleanup(sys.modules.pop, name, None)
        sys.path.insert(0, str(root))
        self.addCleanup(sys.path.remove, str(root))
        ticks = iter([0.0, 0.01, 1.0, 1.01, 2.0, 2.5])
        seconds = RUN.record_durations(files, clock=lambda: next(ticks),
                                       previous={"test_zz_failing_one.py": 7.5})
        self.assertEqual({"test_zz_failing_one.py": 7.5, "test_zz_passing.py": 0.5}, seconds)


class ChangedTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = pathlib.Path(folder.name)
        self.files = []
        for name, text in {"test_widgets.py": "import homestead_widgets as W\n",
                           "test_gadgets.py": "import homestead_gadgets_extra\n",
                           "test_scan.py": "for p in ROOT.rglob('*.py'): pass\n",
                           "test_page.py": "read('web/js/views-vms.js')\n"}.items():
            (root / name).write_text(text)
            self.files.append(root / name)

        (root / "test_routes.py").write_text("server.GADGET_ROUTES.handle()\n")
        self.files.append(root / "test_routes.py")

    def names(self, changed):
        picked = RUN.affected(self.files, set(changed), {"homestead_gadgets": {"GADGET_ROUTES"}})
        return None if picked is None else sorted(p.name for p in picked)

    def test_a_module_change_runs_its_tests_and_the_tree_scans_only(self):
        self.assertEqual(["test_scan.py", "test_widgets.py"], self.names(["server/homestead_widgets.py"]))

    def test_a_module_reached_through_its_server_alias_runs_those_tests(self):
        self.assertEqual(["test_routes.py", "test_scan.py"], self.names(["server/homestead_gadgets.py"]))

    def test_a_web_file_change_runs_the_tests_that_read_it(self):
        self.assertEqual(["test_page.py", "test_scan.py"], self.names(["web/js/views-vms.js"]))

    def test_a_changed_test_file_runs_itself(self):
        self.assertEqual(["test_gadgets.py", "test_scan.py"], self.names(["tests/test_gadgets.py"]))

    def test_shared_files_and_test_helpers_run_everything(self):
        for changed in (["server/server.py"], ["tests/source_scan.py"], [".gitattributes"]):
            self.assertIsNone(self.names(changed), changed)


if __name__ == "__main__":
    unittest.main()
