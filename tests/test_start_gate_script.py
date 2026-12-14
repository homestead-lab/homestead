"""#746: the start gate's script, run under /bin/sh against ports on this
machine. A fake nc stands in for busybox's (`nc -z -w 2 host port`)."""
import os
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_start_order as START

# The fakes rely on /bin/sh finding sleep and date on PATH (the script's own calls), not on busybox applets.
# nc, date and sleep stand in for the real ones. With a clock file in the folder, time is that
# file's number: sleep adds to it and date reads it, so the script's 2 s waits cost nothing and
# its whole-second counting stays exact. With an up_at file, nc connects once the clock reaches it
# (the dependency "comes up" then); without one, nc connects for real.
FAKES = {
    "nc": """
import socket, sys
from pathlib import Path
here = Path(__file__).parent
up_at, clock = here / "up_at", here / "clock"
if up_at.exists() and clock.exists():
    sys.exit(0 if int(clock.read_text()) >= int(up_at.read_text()) else 1)
host, port = sys.argv[-2], int(sys.argv[-1])
try:
    socket.create_connection((host, port), timeout=2).close(); sys.exit(0)
except OSError:
    sys.exit(1)
""",
    "date": """
import sys, time
from pathlib import Path
clock = Path(__file__).parent / "clock"
print(int(clock.read_text()) if clock.exists() else int(time.time()))
""",
    "sleep": """
import sys, time
from pathlib import Path
clock = Path(__file__).parent / "clock"
if clock.exists():
    clock.write_text(str(int(clock.read_text()) + int(sys.argv[1])))
else:
    time.sleep(float(sys.argv[1]))
""",
}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class GateScriptTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name, body in FAKES.items():
            fake = Path(self.dir.name, name)
            fake.write_text(f"#!{sys.executable}\n{body}")
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        self.message = Path(self.dir.name, "message")

    def listen(self, port):
        server = socket.socket()
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", port))
        server.listen(8)
        self.addCleanup(server.close)
        return server

    def clock(self, up_at=None):
        """Time starts at 1000 and moves only when the script sleeps."""
        Path(self.dir.name, "clock").write_text("1000")
        if up_at is not None:
            Path(self.dir.name, "up_at").write_text(str(1000 + up_at))

    def run_gate(self, port, timeout, on_timeout):
        env = {"PATH": f"{self.dir.name}:{os.environ.get('PATH', '/usr/bin:/bin')}",
               "HS_AFTER": f"127.0.0.1:{port}", "HS_TIMEOUT": str(timeout), "HS_ON_TIMEOUT": on_timeout,
               "HS_MESSAGE": str(self.message)}
        started = time.monotonic()
        done = subprocess.run(["/bin/sh", "-c", START.SCRIPT], env=env, capture_output=True, text=True, timeout=20)
        return done, time.monotonic() - started

    def test_ready_dependency_exits_at_once(self):
        port = free_port()
        self.listen(port)
        done, took = self.run_gate(port, 300, "start")
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertLess(took, 2)
        self.assertRegex(done.stdout.strip(), r"\Aready after [01] s\Z", "whole seconds: it may cross one")
        self.assertFalse(self.message.exists())

    def test_start_anyway_after_timeout(self):
        port = free_port()
        self.clock()
        done, took = self.run_gate(port, 3, "start")
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual(f"timeout 127.0.0.1:{port}", self.message.read_text().strip())
        self.assertIn(f"waiting for 127.0.0.1:{port} (0 s of 3 s)", done.stdout)
        self.assertIn("not ready after 4 s: starting anyway", done.stdout, "polls every 2 s: 0, 2, then 4 is past 3")
        self.assertLess(took, 2, "no real waiting")

    def test_keep_waiting_until_it_comes_up(self):
        port = free_port()
        self.clock(up_at=5)
        done, took = self.run_gate(port, 3, "wait")
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertIn("ready after 6 s", done.stdout, "past the 3 s timeout, and seen at the first poll after 5 s")
        self.assertNotIn("starting anyway", done.stdout)
        self.assertFalse(self.message.exists())
        self.assertLess(took, 2, "no real waiting")


if __name__ == "__main__":
    unittest.main()
