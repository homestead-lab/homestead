"""A copy or move between two volumes in the file manager (homestead_files
transfer) counts as done only once both ends have said so: the helper that
sends the tar and the one that unpacks it each end with Kubernetes' Success
status. A stream that just stops (the API server went away, nothing arrived
for five minutes, a close with no status) is a failure, and a Move then keeps
its originals. A download that is cut off fails instead of ending short.

The exec websocket is faked at the socket: the frames are the bytes the API
server sends (v4.channel.k8s.io), read by the real read_frame."""
import io
import socket
import sys
import tarfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_files as files
import homestead_pod_exec as POD_EXEC


def server_frame(channel, data, opcode=0x2):
    """One frame as the API server sends it: unmasked, channel first."""
    payload = bytes([channel]) + data
    n = len(payload)
    if n < 126:
        head = bytes([0x80 | opcode, n])
    elif n < 65536:
        head = bytes([0x80 | opcode, 126]) + n.to_bytes(2, "big")
    else:
        head = bytes([0x80 | opcode, 127]) + n.to_bytes(8, "big")
    return head + payload


SUCCESS = server_frame(3, b'{"metadata":{},"status":"Success"}')
CLOSE = bytes([0x88, 0])


class FakeExec:
    """An exec websocket: what the API server sends, then how it ends
    ("eof": the connection closes, "timeout": nothing more arrives)."""

    def __init__(self, wire=b"", end="eof"):
        self.buffer, self.end, self.sent, self.closed = bytearray(wire), end, [], False

    def settimeout(self, seconds):
        pass

    def recv(self, n):
        if not self.buffer:
            if self.end == "timeout":
                raise socket.timeout("timed out")
            return b""
        part = bytes(self.buffer[:n])
        del self.buffer[:n]
        return part

    def sendall(self, data):
        self.sent.append(data)

    def close(self):
        self.closed = True


def tar_of(entries):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


TWO_FILES = [("a", b"x" * 1000), ("b", b"y" * 1000)]
# The first file whole (its header and two data blocks), then nothing: a cut on a
# member boundary, which tar can take for a short archive.
FIRST_ONLY = tar_of(TWO_FILES)[:1536]


def stdout_frames(data, piece=700):
    return b"".join(server_frame(1, data[i:i + piece]) for i in range(0, len(data), piece))


class Transfers(unittest.TestCase):
    """transfer() between two volumes, its job run in the same thread."""

    def setUp(self):
        self.scripts, self.counts, self.socks = [], {}, []
        patches = [
            mock.patch.object(files, "open_session", side_effect=lambda ns, pvc: {"namespace": ns, "pod": files.pod_name(pvc)}),
            mock.patch.object(files, "_touch", return_value=True),
            mock.patch.object(files, "_sh", side_effect=self.sh),
            mock.patch.object(files, "_exec", side_effect=self.exec),
            mock.patch.object(files.POD_EXEC, "connect", side_effect=lambda *a, **k: self.socks.pop(0)),
            mock.patch.object(files.threading, "Thread", side_effect=self.thread),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def thread(target, args=(), name="", daemon=True):
        return mock.Mock(start=lambda: target(*args))

    def sh(self, namespace, pod, script, stdin=b"", timeout=30):
        self.scripts.append((pod, script))
        if "for n in" in script:
            return b"", ""
        if script.startswith("[ -d"):
            return b"yes", ""
        if script.startswith("rm -rf"):
            return b"removed", ""
        raise AssertionError(f"unexpected script {script}")

    def exec(self, namespace, pod, argv, stdin=b"", timeout=30):
        """The count of what is there, on each side (_tally's helper run)."""
        self.scripts.append((pod, "count"))
        answer = self.counts.get(pod, '{"files": 2, "dirs": 0, "links": 0, "bytes": 2000}')
        return POD_EXEC.Output(answer.encode(), "", 0)

    def run_transfer(self, reader, writer, move=True):
        self.socks = [reader, writer]
        answer = files.transfer({"namespace": "lab", "pvc": "data-a", "path": ""},
                                {"namespace": "lab", "pvc": "data-b", "path": ""}, ["a", "b"], move=move)
        return files.transfer_status(answer["job"]["id"])

    def removed(self):
        return [s for _, s in self.scripts if s.startswith("rm -rf")]

    def test_a_move_whose_both_ends_said_success_removes_the_originals(self):
        job = self.run_transfer(FakeExec(stdout_frames(tar_of(TWO_FILES)) + SUCCESS), FakeExec(SUCCESS))
        self.assertEqual(("done", ""), (job["status"], job["error"]))
        self.assertEqual(["rm -rf -- '/data/a' '/data/b' && printf removed"], self.removed())

    def test_a_move_whose_source_stream_just_ends_keeps_the_originals(self):
        job = self.run_transfer(FakeExec(stdout_frames(FIRST_ONLY), end="eof"), FakeExec(SUCCESS))
        self.assertEqual("failed", job["status"])
        self.assertEqual([], self.removed())
        self.assertIn("ended before it finished", job["error"])
        self.assertIn("The originals were kept", job["error"])
        self.assertIn("What was copied is on data-b", job["error"])

    def test_a_move_whose_source_stalls_for_five_minutes_keeps_the_originals(self):
        job = self.run_transfer(FakeExec(stdout_frames(FIRST_ONLY), end="timeout"), FakeExec(SUCCESS))
        self.assertEqual("failed", job["status"])
        self.assertEqual([], self.removed())
        self.assertIn("Nothing arrived", job["error"])
        self.assertIn("The originals were kept", job["error"])

    def test_a_move_whose_source_closes_without_a_status_keeps_the_originals(self):
        job = self.run_transfer(FakeExec(stdout_frames(FIRST_ONLY) + CLOSE), FakeExec(SUCCESS))
        self.assertEqual("failed", job["status"])
        self.assertEqual([], self.removed())

    def test_a_move_whose_receiving_end_never_said_how_it_went_keeps_the_originals(self):
        job = self.run_transfer(FakeExec(stdout_frames(tar_of(TWO_FILES)) + SUCCESS), FakeExec(b"", end="eof"))
        self.assertEqual("failed", job["status"])
        self.assertEqual([], self.removed())
        self.assertIn("The originals were kept", job["error"])

    def test_a_move_whose_receiving_tar_failed_keeps_the_originals(self):
        refused = server_frame(3, b'{"status":"Failure","reason":"NonZeroExitCode"}')
        job = self.run_transfer(FakeExec(stdout_frames(tar_of(TWO_FILES)) + SUCCESS),
                                FakeExec(server_frame(2, b"tar: short read\n") + refused))
        self.assertEqual("failed", job["status"])
        self.assertEqual([], self.removed())
        self.assertIn("tar: short read", job["error"])

    def test_a_copy_whose_source_stream_just_ends_is_failed(self):
        job = self.run_transfer(FakeExec(stdout_frames(FIRST_ONLY), end="eof"), FakeExec(SUCCESS), move=False)
        self.assertEqual("failed", job["status"])
        self.assertIn("ended before it finished", job["error"])
        self.assertIn("Check what arrived on data-b", job["error"])

    def test_a_restore_whose_snapshot_reader_just_ends_is_failed(self):
        # homestead_snapshot_restore._launch runs the same copy with the
        # snapshot's reader in place of the source helper's tar.
        self.socks = [FakeExec(stdout_frames(FIRST_ONLY), end="eof"), FakeExec(SUCCESS)]
        job = {"id": "r1", "status": "running", "bytes": 0, "error": "", "move": False, "to": "data-b"}
        files._transfer(job, "lab", "homestead-snapshot-files-x", [], "lab", files.pod_name("data-b"), "",
                        reader_argv=["python3", "-c", "reader"], touch_source=False)
        self.assertEqual(("failed", files.ENDED), (job["status"], job["error"]))


class Downloads(unittest.TestCase):
    """A download is the same reader: a cut one fails rather than ending short."""

    def setUp(self):
        patches = [mock.patch.object(files, "_session", return_value=("lab", "homestead-files-data")),
                   mock.patch.object(files, "_touch", return_value=True)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_folder_download_cut_between_files_fails(self):
        sock = FakeExec(stdout_frames(FIRST_ONLY), end="eof")
        with mock.patch.object(files.POD_EXEC, "connect", return_value=sock):
            stream = files.download("lab", "data", ["a", "b"])
            with self.assertRaisesRegex(ValueError, "ended before"):
                b"".join(stream.chunks)

    def test_a_whole_folder_download_ends_normally(self):
        sock = FakeExec(stdout_frames(tar_of(TWO_FILES)) + SUCCESS)
        with mock.patch.object(files.POD_EXEC, "connect", return_value=sock):
            body = b"".join(files.download("lab", "data", ["a", "b"]).chunks)
        import zipfile
        with zipfile.ZipFile(io.BytesIO(body)) as zipped:
            self.assertEqual(["a", "b"], zipped.namelist())

    def test_a_file_download_cut_part_way_fails(self):
        answers = iter([(b"regular file\n", ""), (b"5000\n", "")])
        sock = FakeExec(server_frame(1, b"z" * 1000), end="eof")
        with mock.patch.object(files, "_sh", side_effect=lambda *a, **k: next(answers)), \
                mock.patch.object(files.POD_EXEC, "connect", return_value=sock):
            stream = files.download("lab", "data", ["a"])
            with self.assertRaisesRegex(ValueError, "ended before"):
                b"".join(stream.chunks)


if __name__ == "__main__":
    unittest.main()
