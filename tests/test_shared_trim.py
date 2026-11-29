"""A shared (ReadWriteMany) volume's trim on its host (homestead_shared_trim):
Longhorn stops a shared volume's trim after a minute, so Homestead runs it in
sections over as many steps as it takes."""
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_pod_exec as POD_EXEC
import homestead_shared_trim as T

GIB = 1 << 30


def volume(name="pvc-s", node="node-a", access="rwx", migratable=False):
    return {"metadata": {"name": name}, "spec": {"accessMode": access, "migratable": migratable},
            "status": {"state": "attached", "currentNodeID": node}}


class Host:
    """The host runner's stand-in: the script's last line, or an error."""
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, node, script, timeout=None):
        self.calls.append((node, script, timeout))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer + "\n", ""


class SharedTests(unittest.TestCase):
    def test_only_a_shared_filesystem_volume_counts(self):
        self.assertTrue(T.shared(volume()))
        self.assertFalse(T.shared(volume(access="rwo")))
        self.assertFalse(T.shared(volume(migratable=True)), "a VM's shared disk has no share-manager")
        self.assertFalse(T.shared({"metadata": {"name": "pvc-x"}}))


class ScriptTests(unittest.TestCase):
    def test_the_script_names_the_volume_offset_and_section(self):
        script = T.script("pvc-ec8ea68e-a50f-455c-ba90-a67d7e8bd3e1", 8 * GIB, 2 * GIB)
        self.assertIn("V=pvc-ec8ea68e-a50f-455c-ba90-a67d7e8bd3e1; FROM=8589934592; STEP=2147483648;", script)
        self.assertIn(f"BUDGET={T.BUDGET}; EACH={T.EACH}", script)

    def test_fstrim_runs_in_the_pods_mount_namespace_with_a_length(self):
        # Through /proc/PID/root, fstrim reads the host's mounts and the wrong
        # disk's size: it trimmed nothing, or said 1001.8 GiB of a 2 GiB disk.
        script = T.script("pvc-s")
        self.assertIn('nsenter -t "$P" -m fstrim -v "$@" "/export/$V"', script)
        self.assertIn('set -- -o "$OFF" -l "$LEN"', script)
        self.assertIn("/sys/dev/block/$DEV/size", script)
        self.assertNotIn("/root/export", script)

    def test_a_name_that_is_not_a_volumes_is_refused(self):
        for bad in ("pvc-x; reboot", "../etc", "", "PVC-X", "a" * 64):
            with self.assertRaises(ValueError, msg=bad):
                T.script(bad)

    @unittest.skipUnless(shutil.which("sh"), "no POSIX shell")
    def test_the_script_is_valid_shell(self):
        result = subprocess.run(["sh", "-n"], input=T.script("pvc-s", 4 * GIB).encode(), capture_output=True)
        self.assertEqual(0, result.returncode, result.stderr.decode())


class StepTests(unittest.TestCase):
    def test_a_finished_trim_is_trimmed(self):
        host = Host("DONE 2039824384")
        self.assertEqual(("trimmed", "", {}), T.step(volume(), {"offset": 8 * GIB, "trimmed": 5}, run=host))
        node, script, timeout = host.calls[0]
        self.assertEqual(("node-a", T.RUN_TIMEOUT), (node, timeout))
        self.assertIn("FROM=8589934592; STEP=4294967296;", script)

    def test_a_trim_with_more_to_do_says_where_to_carry_on(self):
        outcome, why, at = T.step(volume(), {"offset": 4 * GIB, "section": 2 * GIB, "trimmed": 100},
                                  run=Host(f"AT {12 * GIB} {500 * GIB} 900"))
        self.assertEqual(("running", ""), (outcome, why))
        self.assertEqual({"offset": 12 * GIB, "size": 500 * GIB, "section": 2 * GIB, "trimmed": 1000}, at)
        self.assertEqual("2% done", T.progress(at))

    def test_a_section_that_runs_too_long_is_halved_then_fails(self):
        outcome, _, at = T.step(volume(), {"offset": 4 * GIB}, run=Host("FAIL 124 "))
        self.assertEqual(("running", 4 * GIB, 2 * GIB), (outcome, at["offset"], at["section"]))
        outcome, why, _ = T.step(volume(), {"offset": 0, "section": T.SMALLEST}, run=Host("FAIL 124 "))
        self.assertEqual(("failed", f"a 256 MiB section did not finish within {T.EACH} s"), (outcome, why))

    def test_what_fstrim_says_is_kept_when_it_fails(self):
        outcome, why, _ = T.step(volume(), {}, run=Host("FAIL 1 fstrim: /export/pvc-s: the discard operation is not supported"))
        self.assertEqual("failed", outcome)
        self.assertEqual("fstrim on node-a said: fstrim: /export/pvc-s: the discard operation is not supported", why)

    def test_a_host_without_the_mount_or_the_tools_fails_with_why(self):
        self.assertEqual("its share-manager on node-a has no mount of it, so it could not be trimmed",
                         T.step(volume(), {}, run=Host("NOMOUNT"))[1])
        self.assertEqual("node-a has no nsenter or timeout command, which a shared volume's trim needs",
                         T.step(volume(), {}, run=Host("NOTOOLS"))[1])
        self.assertEqual("the size of its device on node-a could not be read, so it could not be trimmed",
                         T.step(volume(), {}, run=Host("NOSIZE"))[1])
        self.assertEqual(("failed", "the trim on node-a gave no result: no output"),
                         T.step(volume(), {}, run=Host(""))[:2])

    def test_a_host_run_that_ran_out_of_time_is_unconfirmed(self):
        outcome, why, at = T.step(volume(), {"offset": 4}, run=Host(POD_EXEC.ExecTimeout("late")))
        self.assertEqual(("unconfirmed", f"its trim on node-a did not finish within {T.RUN_TIMEOUT} s", {"offset": 4}),
                         (outcome, why, at))

    def test_a_host_that_cannot_run_it_fails_with_why(self):
        outcome, why, _ = T.step(volume(), {}, run=Host(ValueError("node-a cannot pull alpine:3.24: no network")))
        self.assertEqual(("failed", "Homestead could not trim it on node-a: node-a cannot pull alpine:3.24: no network"),
                         (outcome, why))

    def test_a_volume_on_no_host_is_skipped(self):
        host = Host("DONE 0")
        self.assertEqual(("skipped", "detached", {}), T.step(volume(node=""), {}, run=host))
        self.assertEqual([], host.calls)


if __name__ == "__main__":
    unittest.main()
