"""Exercise the copy Job's generated commands with real files and local rsync."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from homestead_volume_recovery import file_script


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("rsync") and shutil.which("bash"),
                     "the recovery helper uses Linux filesystems and rsync")
class RecoveryFileCopy(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src, self.dst = self.root / "src", self.root / "dst"
        self.src.mkdir()
        self.dst.mkdir()
        (self.dst / "lost+found").mkdir()

    def run_job(self, online, *, before_verify=""):
        # Only redirect the Job's mounts, scratch files and package-install
        # step. The copy and checksum commands run as generated for the Job.
        script = file_script(online).replace("apk add --no-cache rsync >/dev/null", "command -v rsync >/dev/null")
        for path in ("/tmp/", "/src/", "/dst/"):
            directory = self.root / path.strip("/") if path != "/tmp/" else self.root
            script = script.replace(path, shlex.quote(str(directory)) + "/")
        if before_verify:
            script = script.replace("echo '==> verifying'", before_verify + "\necho '==> verifying'")
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)

    def test_frozen_copy_catches_same_timestamp_edit_and_preserves_sparse_files_and_links(self):
        data = self.src / "data"
        data.write_bytes(b"AAAA")
        os.link(data, self.src / "hard")
        (self.src / "link").symlink_to("data")
        (self.src / "removed").touch()
        with (self.src / "sparse").open("wb") as f:
            f.truncate(8 * 1024**2)
        seed = self.run_job(True)
        self.assertEqual(0, seed.returncode, seed.stderr)
        self.assertIn("==> seeded", seed.stdout)
        original = data.stat()
        data.write_bytes(b"BBBB")
        os.utime(data, ns=(original.st_atime_ns, original.st_mtime_ns))
        (self.src / "removed").unlink()
        final = self.run_job(False)
        self.assertEqual(0, final.returncode, final.stderr)
        self.assertIn("==> verified", final.stdout)
        self.assertEqual(b"BBBB", (self.dst / "data").read_bytes())
        self.assertTrue((self.dst / "data").samefile(self.dst / "hard"))
        self.assertEqual("data", os.readlink(self.dst / "link"))
        self.assertLess((self.dst / "sparse").stat().st_blocks * 512, 1024**2)
        self.assertFalse((self.dst / "removed").exists())
        self.assertTrue((self.dst / "lost+found").is_dir())

    def test_destination_changed_before_verification_cannot_emit_success(self):
        (self.src / "data").write_bytes(b"AAAA")
        final = self.run_job(False, before_verify="printf BBBB >" + shlex.quote(str(self.dst / "data")))
        self.assertNotEqual(0, final.returncode)
        self.assertNotIn("==> verified", final.stdout)
        self.assertEqual(b"AAAA", (self.src / "data").read_bytes())
