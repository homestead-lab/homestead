"""No new test file calls a module's bind() without restoring what it set.

A static check: it reads every tests/test_*.py, whatever ran. It lived in
test_zz_bound_state_clean.py, which scripts/run_tests.py runs at the end of every
CI share, so the same read ran four times (about 5 s each, #1749); here it runs
once. Its list, UNRESTORED_FILES, stays in the zz file with the other lists; the
checks of what this run's tests left behind stay there too.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bound_guard as GUARD
from test_zz_bound_state_clean import UNRESTORED_FILES


class BindRatchet(unittest.TestCase):
    def test_no_new_test_file_binds_without_restoring(self):
        here = Path(__file__).resolve().parent
        found = {p.stem for p in here.glob("test_*.py") if GUARD.binds_without_restoring(p.read_text(encoding="utf-8"))}
        self.assertEqual(sorted(found - UNRESTORED_FILES), [], "these bind without restoring: use tests/rebind.py")
        # A listed file that is not in this tree (it comes with an open PR) is left alone.
        present = {p.stem for p in here.glob("test_*.py")}
        self.assertEqual(sorted((UNRESTORED_FILES - found) & present), [],
                         "these restore now: take them off UNRESTORED_FILES")


if __name__ == "__main__":
    unittest.main()
