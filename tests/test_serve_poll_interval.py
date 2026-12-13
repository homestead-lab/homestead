"""Every test server polls for shutdown every hundredth of a second (#1749).

socketserver's serve_forever() checks for shutdown() between selects of
poll_interval, 0.5 s by default, and shutdown() waits for that check. A test
that stops its server in a cleanup then idles up to half a second for nothing:
measured on 13 Dec, the 37 files that start one took 264 s alone, 150 s with
0.01 s. So each serve_forever a test starts, called directly or handed to a
Thread as its target, passes poll_interval.

Source text inside a string (a script another process runs) is not code here
and is not read.
"""
import ast
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import source_scan as SS

# Files an open PR of ours edits or adds with a server of the default poll, left to a
# follow-up once it merges. A listed file not in this tree yet is not read. May only shrink.
PENDING = frozenset({
    "test_after_request.py",          # from #1724, two servers
    "test_request_errors.py",         # from #1750, one server
    "test_shutdown.py",               # from #1750, one server
    "test_service_account_token.py",  # from #1751, one server
})


def bare_servers(tree):
    """(line, text) of each serve_forever started without poll_interval in tree."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        keywords = {k.arg: k.value for k in node.keywords}
        if isinstance(node.func, ast.Attribute) and node.func.attr == "serve_forever":
            if "poll_interval" not in keywords and not node.args:
                found.append((node.lineno, ast.unparse(node)))
            continue
        target = keywords.get("target")
        if isinstance(target, ast.Attribute) and target.attr == "serve_forever":
            given = keywords.get("kwargs")
            names = {k.value for k in getattr(given, "keys", []) if isinstance(k, ast.Constant)}
            if "poll_interval" not in names:
                found.append((node.lineno, ast.unparse(target)))
    return found


class ServePollIntervalTests(unittest.TestCase):
    def test_every_test_server_polls_for_shutdown_quickly(self):
        found = [f"{path.name}:{line} {text}" for path in SS.test_files() if path.name not in PENDING
                 for line, text in bare_servers(SS.tree(path))]
        self.assertEqual([], found, "pass poll_interval=0.01 (kwargs={\"poll_interval\": 0.01} for a Thread)")

    def test_a_pending_file_still_needs_its_entry(self):
        present = {path.name for path in SS.test_files()}
        done = sorted(name for name in PENDING & present if not bare_servers(SS.tree(path_of(name))))
        self.assertEqual([], done, "these pass poll_interval now: take them off PENDING")

    def test_the_finder_sees_each_shape(self):
        tree = SS.tree(SS.code(
            "threading.Thread(target=a.serve_forever, daemon=True).start()\n"
            "threading.Thread(target=b.serve_forever, kwargs={'poll_interval': 0.01}).start()\n"
            "c.serve_forever()\n"
            "d.serve_forever(poll_interval=0.01)\n"
            "e.serve_forever(0.01)\n"
            "f.serve_forever.side_effect = RuntimeError\n"
            "run('httpd.serve_forever()')\n"))
        self.assertEqual([1, 3], sorted(line for line, _ in bare_servers(tree)))


def path_of(name):
    return Path(__file__).resolve().parent / name


if __name__ == "__main__":
    unittest.main()
