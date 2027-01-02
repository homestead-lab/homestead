"""A request that needs the platform while another caller is reading it waits no
longer than its own time (homestead_read_deadline). Real threads and the real
lock; the slow API server is a read held on an event."""
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_cache as CACHE
import homestead_forced as FORCED
import homestead_kube as KUBE
import homestead_platform as PLATFORM
import homestead_read_deadline as DEADLINE
import homestead_routes as ROUTES
from test_platform import fake, isolate

OLD = {"distribution": "k3s", "load_balancer": "kube-vip", "multus": True}
LONG = 20       # a wait that reaches this has no bound: no test comes near it


class Caller(threading.Thread):
    """One caller on its own thread, with seconds for its reads (None: background work)."""
    def __init__(self, call, seconds):
        super().__init__(daemon=True)
        self.call, self.seconds = call, seconds
        self.answer = self.took = self.cuts = None
        self.start()

    def run(self):
        if self.seconds is not None:
            DEADLINE.begin(self.seconds)
        began = time.monotonic()
        try:
            self.answer = self.call()
        except Exception as error:      # the answer, whatever it is
            self.answer = error
        finally:
            self.took, self.cuts = time.monotonic() - began, DEADLINE.cuts()
            DEADLINE.end()


class SlowPlatformRead(unittest.TestCase):
    def setUp(self):
        isolate(self)
        self.held, self.release, self.reads = threading.Event(), threading.Event(), []
        cluster = fake({"helm.cattle.io"}, "v1.31.4+k3s1")

        def get(path):
            self.reads.append(path)
            self.held.set()
            self.release.wait(LONG)
            return cluster(path)
        PLATFORM.bind(get)
        self.addCleanup(self.finish)

    def finish(self):
        self.release.set()
        self.background.join(LONG)

    def slow_read(self):
        """Background work in the middle of a platform read that hangs."""
        self.background = Caller(PLATFORM.detect, None)
        self.assertTrue(self.held.wait(LONG))

    def known(self):
        """An answer from before, past its five minutes."""
        PLATFORM._cached.update(at=time.time() - PLATFORM.TTL - 1, value=OLD, failed_at=0.0)

    def request(self, call=PLATFORM.detect, seconds=0.4):
        caller = Caller(call, seconds)
        caller.join(LONG / 2)
        self.assertFalse(caller.is_alive(), "the request still waits for the background read")
        return caller


class SlowPlatformReadTests(SlowPlatformRead):
    def test_with_no_answer_yet_the_request_runs_out_of_its_own_time(self):
        self.slow_read()
        asked = self.request()
        self.assertIsInstance(asked.answer, DEADLINE.Spent)
        self.assertEqual(1, asked.cuts)
        self.assertGreaterEqual(asked.took, 0.3, "it waits while it has time")

    def test_the_page_then_answers_try_again(self):
        self.slow_read()
        route = mock.Mock(handler=lambda request: PLATFORM.detect())
        answer = self.request(lambda: ROUTES.call(route, None)).answer
        self.assertEqual((503, DEADLINE.MESSAGE), (answer.code, answer.body["error"]))

    def test_a_known_answer_is_served_and_leaves_time_for_the_rest_of_the_page(self):
        self.known()
        self.slow_read()
        with mock.patch.object(KUBE, "OBJECT_TIMEOUT", 0.3):
            asked = self.request(lambda: [PLATFORM.detect() for _ in range(5)], seconds=15)
        self.assertEqual([OLD] * 5, asked.answer)
        self.assertEqual(0, asked.cuts, "the answer is whole, so the page is not refused")
        self.assertLess(asked.took, 1.2, "it waited again for a read it had given up on")

    def test_a_known_answer_is_served_when_the_request_has_less_time_than_that(self):
        self.known()
        self.slow_read()
        asked = self.request(seconds=0.2)
        self.assertEqual((OLD, 0), (asked.answer, asked.cuts))

    def test_a_forced_look_waits_its_whole_time_for_the_new_answer(self):
        self.known()
        self.slow_read()
        with mock.patch.object(KUBE, "OBJECT_TIMEOUT", 0.1):
            asked = self.request(lambda: PLATFORM.detect(True), seconds=0.6)
        self.assertEqual(OLD, asked.answer)
        self.assertGreaterEqual(asked.took, 0.5)

    def test_a_read_that_ends_in_time_is_shared(self):
        self.slow_read()
        asked = Caller(PLATFORM.detect, 15)
        time.sleep(0.1)
        self.release.set()
        asked.join(LONG / 2)
        self.assertEqual("k3s", asked.answer["distribution"])
        self.assertEqual(1, self.reads.count("/apis"), "one read for both")

    def test_background_work_still_waits_for_the_answer(self):
        self.known()
        self.slow_read()
        with mock.patch.object(KUBE, "OBJECT_TIMEOUT", 0.05):
            other = Caller(PLATFORM.detect, None)
            other.join(0.4)
            self.assertTrue(other.is_alive(), "background work has no deadline")
            self.release.set()
            other.join(LONG / 2)
        self.assertNotEqual(OLD, other.answer)

    def test_the_next_read_is_not_held_up_by_one_that_was_given_up_on(self):
        self.slow_read()
        self.request(seconds=0.1)
        self.finish()
        self.assertEqual("k3s", self.request(seconds=15).answer["distribution"])


class SlowPlatformReadThroughPagesTests(SlowPlatformRead):
    """Pages whose answer Homestead computes for them (homestead_cache), "Check
    now", and what a page served a known answer says."""

    def setUp(self):
        super().setUp()
        FORCED.forget("platform")
        self.addCleanup(FORCED.forget, "platform")
        self.addCleanup(CACHE.forget_where, lambda key: key == "platform-deadline-test")

    def page(self, request=None):
        route = mock.Mock(handler=lambda _: PLATFORM._platform_route(request or mock.Mock(query={})))
        return lambda: ROUTES.call(route, None)

    def test_a_page_computed_for_a_request_takes_the_known_answer_too(self):
        self.known()
        self.slow_read()
        with mock.patch.object(KUBE, "OBJECT_TIMEOUT", 0.3):
            asked = self.request(lambda: CACHE.cached("platform-deadline-test", 10, PLATFORM.detect), seconds=2)
        self.assertEqual((OLD, 0), (asked.answer, asked.cuts))
        self.assertLess(asked.took, 1.2, "it waited its whole time although the answer was known")

    def test_a_check_now_that_gave_up_is_not_kept_as_checked(self):
        self.known()
        self.slow_read()
        forced = self.page(mock.Mock(query={"force": ["1"]}))
        with mock.patch.object(KUBE, "OBJECT_TIMEOUT", 0.1):
            self.assertEqual(OLD, self.request(forced, seconds=0.3).answer.body)
        self.finish()
        again = self.request(forced, seconds=15).answer
        self.assertEqual("k3s", again["distribution"], "the next Check now reads the cluster")
        self.assertNotEqual(OLD, again)

    def test_a_known_answer_served_in_place_of_a_new_one_says_it_is_old(self):
        self.known()
        self.slow_read()
        with mock.patch.object(KUBE, "OBJECT_TIMEOUT", 0.1):
            answer = self.request(self.page(), seconds=15).answer
        self.assertEqual((200, OLD), (answer.code, answer.body))
        self.assertIn(("X-Homestead-Old", "1"), answer.headers)
        self.finish()
        self.assertIsInstance(self.request(self.page(), seconds=15).answer, dict, "a new answer is not marked")


if __name__ == "__main__":
    unittest.main()
