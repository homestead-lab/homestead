"""A write's pop and a check made just before a write (#1734).

A plain _cache.pop(key) after a save used to leave the read already running
for that key free to keep the answer it read before the save, so the page
showed the old state for one cache lifetime. And a fresh() read - the check
made just before a host restart or a move - answered the last kept copy,
up to an hour old, whenever the live read failed."""
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

import homestead_cache as CACHE
import homestead_read_deadline as DEADLINE


def _clear():
    for store in (CACHE._cache, CACHE._running, CACHE._epoch, CACHE._forgot, CACHE._used, CACHE._ttl):
        dict.clear(store)
    CACHE._swept[0] = 0.0


class PopDuringReadTests(unittest.TestCase):
    def setUp(self):
        _clear()
        self.addCleanup(_clear)

    def _read_while(self, write):
        """A read of "settings" that sees the old value, while write() runs."""
        started, release = threading.Event(), threading.Event()

        def slow_read():
            started.set()
            release.wait(5)
            return "before the save"

        reader = threading.Thread(target=lambda: CACHE.cached("settings", 15, slow_read))
        reader.start()
        self.assertTrue(started.wait(5))
        write()
        release.set()
        reader.join(5)

    def test_a_read_running_when_its_key_is_popped_is_not_kept(self):
        self._read_while(lambda: CACHE._cache.pop("settings", None))
        self.assertEqual("after the save", CACHE.cached("settings", 15, lambda: "after the save"))

    def test_a_read_running_when_its_key_is_deleted_is_not_kept(self):
        def delete():
            dict.__setitem__(CACHE._cache, "settings", (0.0, "older"))
            del CACHE._cache["settings"]
        self._read_while(delete)
        self.assertEqual("after the save", CACHE.cached("settings", 15, lambda: "after the save"))

    def test_a_pop_under_the_lock_it_shares_with_its_caller_does_not_hang(self):
        """Some loops pop while holding the cache's own lock (server.py hands it out)."""
        done = threading.Event()

        def pop_under_lock():
            with CACHE._lock:
                CACHE._cache.pop("classes", None)
            done.set()

        threading.Thread(target=pop_under_lock, daemon=True).start()
        self.assertTrue(done.wait(5))

    def test_a_pop_still_tells_the_other_copies(self):
        heard = []
        CACHE._pop_listeners.append(lambda key, when: key == "pop-test" and heard.append(key))
        self.addCleanup(CACHE._pop_listeners.pop)
        CACHE._cache.pop("pop-test", None)
        self.assertEqual(["pop-test"], heard)


class FreshReadTests(unittest.TestCase):
    def setUp(self):
        _clear()
        self.addCleanup(_clear)

    @staticmethod
    def failing():
        raise OSError("the API server did not answer")

    def test_a_fresh_read_that_fails_raises_rather_than_answer_the_kept_copy(self):
        CACHE.cached("vol", 0, lambda: ["volume with three copies"])
        with self.assertRaises(OSError):
            CACHE.fresh(lambda: CACHE.cached("vol", 0, self.failing))()

    def test_a_fresh_read_that_finds_another_read_running_too_long_raises(self):
        CACHE.cached("vol", 0, lambda: ["old"])
        flight = CACHE._Flight(CACHE._epoch.get("vol", 0))
        flight.owner = -1
        CACHE._running["vol"] = flight
        with mock.patch.object(CACHE, "WAIT_SECONDS", 0.05):
            with self.assertRaises(TimeoutError):
                CACHE.fresh(lambda: CACHE.cached("vol", 0, lambda: ["new"]))()

    def in_a_request(self):
        """A GET request's deadline: its reads run on background threads (#984)."""
        DEADLINE.begin(15)
        self.addCleanup(DEADLINE.end)

    def test_a_fresh_read_in_a_request_that_fails_raises_rather_than_answer_the_kept_copy(self):
        """The Restart host review is a GET: its read runs on another thread."""
        CACHE.cached("vol", 0, lambda: ["volume with three copies"])
        self.in_a_request()
        with self.assertRaises(OSError):
            CACHE.fresh(lambda: CACHE.cached("vol", 0, self.failing))()

    def test_a_fresh_read_in_a_request_that_works_answers_it(self):
        CACHE.cached("vol", 0, lambda: ["old"])
        self.in_a_request()
        self.assertEqual(["new"], CACHE.fresh(lambda: CACHE.cached("vol", 0, lambda: ["new"]))())

    def test_a_fresh_caller_joining_a_page_read_that_failed_raises(self):
        """A page's read of the same key, already running, falls back to the
        kept copy when it fails: a fresh caller waiting on it raises instead.
        A key of its own: the pages' keys can be served from the snapshot."""
        CACHE.cached("impact-test", 0, lambda: ["old"])
        started, release, page = threading.Event(), threading.Event(), []

        def failing_slowly():
            started.set()
            release.wait(5)
            raise OSError("the API server did not answer")

        reader = threading.Thread(target=lambda: page.append(CACHE.cached("impact-test", 0, failing_slowly)))
        reader.start()
        self.assertTrue(started.wait(5))
        outcome = []

        def fresh_caller():
            DEADLINE.begin(15)
            try:
                outcome.append(CACHE.fresh(lambda: CACHE.cached("impact-test", 0, lambda: ["new"]))())
            except OSError as error:
                outcome.append(error)
            finally:
                DEADLINE.end()
        joiner = threading.Thread(target=fresh_caller)
        joiner.start()
        for _ in range(500):            # the fresh caller is waiting on the page's read
            if CACHE._running["impact-test"].waiting:
                break
            threading.Event().wait(0.01)
        release.set()
        reader.join(5)
        joiner.join(5)
        self.assertEqual([["old"]], page, "the page still falls back to its last copy")
        self.assertEqual(1, len(outcome))
        self.assertIsInstance(outcome[0], OSError)

    def test_a_page_read_that_fails_still_answers_the_last_copy(self):
        """Outside a check before a write, the last copy stays the page's fallback."""
        CACHE.cached("vol", 0, lambda: ["old"])
        self.assertEqual(["old"], CACHE.cached("vol", 0, self.failing))

    def test_a_fresh_read_that_works_is_kept_for_the_pages(self):
        self.assertEqual(["new"], CACHE.fresh(lambda: CACHE.cached("vol", 0, lambda: ["new"]))())
        self.assertEqual(["new"], CACHE.kept("vol")[1])


if __name__ == "__main__":
    unittest.main()
