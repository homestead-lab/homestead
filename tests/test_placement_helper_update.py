"""An update of Homestead brings the VM placement helper along in the same
start, however long the probe's own restart takes (#1898).

Kubernetes restarts the probe one host at a time. Here a fake clock moves that
restart on, so no test waits."""
import contextlib
import io
import sys
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_allocation_probe as HELPER
import homestead_cluster_server as CLUSTER_SERVER
import homestead_kube as K
import homestead_probe as PROBE
from fakes.kube import Kube
from rebind import keep, keep_bound

DS = "/apis/apps/v1/namespaces/lab/daemonsets/homestead-nodeprobe"
IMAGE = "ghcr.io/homestead-lab/homestead:"
PER_HOST = 35       # seconds a host's probe pod took to be replaced on a real cluster


class HelperUpdate(unittest.TestCase):
    def setUp(self):
        self.kube = self.enterContext(Kube())
        self.log = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        keep_bound(self, PROBE, HELPER, PROBE.NAMES)
        keep(self, PROBE, ("LAST", "ACCOUNT"))
        PROBE.LAST, PROBE.ACCOUNT = {}, [None]
        PROBE.bind(K.kget, K.ksend, "lab", lambda: b"k" * 32)
        self.now, self.waits, self.events = 0.0, [], []
        self.hosts, self.stuck, self.lagging, self.unseen = 4, False, False, False
        self.starting = 0           # seconds from the last pod's replacement until it is ready
        self.unanswered = 0         # how many of the helper's next reads get no answer
        self.asked = 0              # how often the capacity was checked
        self.leads, self.busy = True, False
        self.capacity = {"blocked": False, "blockers": [], "warnings": [], "fingerprint": "capacity-1"}
        self.rolling = None         # (the generation being rolled out, when it began)
        self.enterContext(mock.patch("time.sleep", self.sleep))
        self.enterContext(mock.patch("time.monotonic", lambda: self.now))
        self.enterContext(mock.patch.object(CLUSTER_SERVER.LEADER, "is_leader", lambda: self.leads))
        self.enterContext(mock.patch.object(CLUSTER_SERVER.NODES, "start_probes"))
        self.enterContext(mock.patch.object(CLUSTER_SERVER, "self_data_activity", self.activity, create=True))
        self.enterContext(mock.patch.object(CLUSTER_SERVER, "HOMESTEAD_VERSION", "2.8.50", create=True))
        # 2.8.49 is installed, with the checks on and every pod ready.
        self.bind("2.8.49")
        PROBE.install("2.8.49")
        self.settle()
        self.save(True)
        self.settle()
        self.bind("2.8.50")
        self.kube.writes.clear()

    # The cluster and the clock ------------------------------------------------

    def bind(self, version):
        HELPER.bind(self.read, K.ksend, "lab", lambda obj, template: self.capacity_check(obj), version=version)

    def capacity_check(self, obj):
        """As the real one, it blocks while the probe restarts."""
        self.asked += 1
        state = obj["status"]
        if state["numberReady"] != state["desiredNumberScheduled"] or state["observedGeneration"] != obj["metadata"]["generation"]:
            return {**self.capacity, "blocked": True, "blockers": ["Wait for the current node probe rollout to finish"]}
        return dict(self.capacity)

    @contextlib.contextmanager
    def activity(self):
        self.busy = True
        try:
            yield
        finally:
            self.busy = False

    def sleep(self, seconds):
        self.assertFalse(self.busy, "the wait holds the lock a data move needs")
        self.waits.append(seconds)
        self.assertLess(len(self.waits), 5000, "it never stops waiting")
        self.now += seconds
        for event in [event for event in self.events if event[0] <= self.now]:
            self.events.remove(event)
            event[1]()

    def at(self, seconds, change):
        """change() happens this many seconds into the start."""
        self.events.append((seconds, change))

    def read(self, path):
        if self.unanswered:
            self.unanswered -= 1
            raise urllib.error.HTTPError(path, 503, "the API is starting", {}, None)
        if path == DS and self.kube.object(DS):
            self.roll()
        return K.kget(path)

    def roll(self):
        """The DaemonSet's status as its controller reports it now."""
        ds = self.kube.object(DS)
        generation = ds["metadata"].setdefault("generation", 1)
        if not self.rolling or self.rolling[0] != generation:
            self.rolling = (generation, self.now)
        if self.unseen and self.now == self.rolling[1]:
            return                  # the controller has not seen the change: the status is the last rollout's
        done = min(self.hosts, int((self.now - self.rolling[1]) // PER_HOST))
        if self.stuck:
            done = min(done, self.hosts - 1)
        ended = self.now - self.rolling[1] >= self.hosts * PER_HOST + self.starting
        ready = self.hosts if done == self.hosts and ended else self.hosts - 1
        if self.lagging and self.now == self.rolling[1]:
            ready = self.hosts      # seen, but no pod replaced yet: all the old ones are still ready
        status = {"observedGeneration": generation, "numberReady": ready, "desiredNumberScheduled": self.hosts}
        if done:                    # left out while 0, as the API server does
            status["updatedNumberScheduled"] = done
        if ds.get("status") != status:
            ds["status"] = status
            self.kube.add(ds)

    def settle(self):
        """Let a rollout finish before the test begins."""
        self.roll()
        self.now += self.hosts * PER_HOST
        self.roll()

    def save(self, enabled):
        shown = self.settings()
        HELPER.ROUTES["POST", "/api/node/probe/allocation"][1](SimpleNamespace(body={
            "enabled": enabled, "uid": shown["uid"], "resource_version": shown["resource_version"],
            "directory": "/var/lib/kubelet/pod-resources", "acknowledge_host_access": True}))

    def settings(self):
        return HELPER.ROUTES["GET", "/api/node/probe/allocation"][1](SimpleNamespace())

    # What a start did ----------------------------------------------------------

    def start(self):
        """Homestead 2.8.50 starts; the clock counts from here."""
        self.now, self.rolling = 0.0, None
        self.waits.clear()
        self.asked = 0
        CLUSTER_SERVER._upgrade_node_probe()

    def helper_writes(self):
        """The writes sent to the DaemonSet for the helper's image alone."""
        return [body for method, path, body, _ in self.kube.writes
                if method == "PATCH" and path == DS and isinstance(body, list) and body[-1]["path"].endswith("/image")]

    def helper_image(self):
        return next(row["image"] for row in self.kube.object(DS)["spec"]["template"]["spec"]["containers"]
                    if row["name"] == HELPER.CONTAINER)

    def assert_updated_after(self, seconds):
        self.assertEqual(IMAGE + "2.8.50", self.helper_image())
        self.assertEqual(1, len(self.helper_writes()))
        self.assertGreaterEqual(self.now, seconds)
        self.assertLessEqual(self.now, seconds + 30, "it goes on soon after")
        self.assertNotIn("pending", self.settings()["detail"])

    def assert_still_pending(self):
        self.assertEqual(IMAGE + "2.8.49", self.helper_image())
        self.assertEqual([], self.helper_writes())
        self.assertIn("Helper update pending", self.settings()["detail"])

    # The tests -----------------------------------------------------------------

    def test_a_restart_of_the_probe_longer_than_a_minute_still_gets_the_new_helper(self):
        self.start()
        self.assert_updated_after(self.hosts * PER_HOST)

    def test_pods_that_are_ready_but_not_replaced_yet_are_not_a_finished_restart(self):
        self.lagging = True
        self.start()
        self.assert_updated_after(self.hosts * PER_HOST)

    def test_a_last_pod_that_is_replaced_but_not_ready_yet_is_waited_for(self):
        self.starting = 45
        self.start()
        self.assert_updated_after(self.hosts * PER_HOST + 45)

    def test_a_status_from_before_the_update_is_not_a_finished_restart(self):
        self.unseen = True
        self.start()
        self.assert_updated_after(self.hosts * PER_HOST)

    def test_a_restart_that_never_finishes_ends_the_wait_with_nothing_written(self):
        self.stuck = True
        self.start()
        self.assertGreater(self.now, 2 * self.hosts * PER_HOST - 30, "room for hosts slower than the measured ones")
        self.assertLess(self.now, 15 * 60)
        self.assert_still_pending()
        self.assertIn("Not every node monitoring pod had restarted", self.log.getvalue())

    def test_with_a_host_down_the_wait_grows_with_the_hosts_up_to_a_limit(self):
        self.stuck = True
        waited = {}
        for hosts in (4, 20, 1000):
            self.hosts = hosts
            self.start()
            waited[hosts] = self.now
        self.assertGreater(waited[20], 20 * PER_HOST)
        self.assertLess(waited[4], waited[20])
        self.assertLess(waited[20], waited[1000])
        self.assertLessEqual(waited[1000], 3600)
        self.assert_still_pending()

    def test_a_copy_that_stops_being_the_leader_writes_nothing_and_goes_on_if_it_leads_again(self):
        self.at(60, lambda: setattr(self, "leads", False))
        self.at(200, lambda: self.assertEqual([], self.helper_writes()))
        self.at(200, lambda: setattr(self, "leads", True))
        self.start()
        self.assert_updated_after(200)

    def test_a_copy_that_never_leads_leaves_the_helper_to_the_leader(self):
        self.leads, self.hosts = False, 1

        def leader_updates():
            ds = self.kube.object(DS)
            ds["spec"]["template"]["spec"]["containers"][-1]["image"] = IMAGE + "2.8.50"
            self.kube.add(ds)
        self.at(150, leader_updates)
        self.start()
        self.assertEqual([], self.helper_writes())
        self.assertEqual(0, self.asked, "the capacity check reads the whole cluster, and is the leader's")
        self.assertLessEqual(self.now, 160, "it has nothing left to wait for")

    def test_a_leader_role_lost_during_the_capacity_check_stops_the_write(self):
        self.hosts = 1
        def lost(obj):
            self.leads = False
            return dict(self.capacity)
        with mock.patch.object(self, "capacity_check", lost):
            self.start()
        self.assert_still_pending()

    def held_for_review(self):
        self.start()
        self.assertGreaterEqual(self.now, self.hosts * PER_HOST)
        self.assertLessEqual(self.now, self.hosts * PER_HOST + 30, "waiting longer would not help")
        self.assert_still_pending()
        self.assertIn("node capacity needs attention", self.log.getvalue())

    def test_a_capacity_warning_ends_the_wait_until_a_person_reviews_it(self):
        self.capacity["warnings"] = ["RAM high"]
        self.held_for_review()

    def test_a_capacity_blocker_ends_the_wait_until_a_person_reviews_it(self):
        self.capacity.update(blocked=True, blockers=["Host request capacity exceeded"])
        self.held_for_review()

    def test_an_update_without_an_answer_is_never_sent_again(self):
        def check(obj):
            self.kube.fail(DS, TimeoutError("timed out"), method="PATCH")
            return dict(self.capacity)
        with mock.patch.object(self, "capacity_check", check):
            self.start()
        self.assertEqual(1, len(self.helper_writes()))
        self.assertLessEqual(self.now, self.hosts * PER_HOST + 30)
        self.assertIn("The helper's update was not confirmed", self.log.getvalue())
        self.assertNotIn("not updated", self.log.getvalue(), "it may have been")

    def test_a_look_the_api_does_not_answer_does_not_end_the_wait(self):
        self.at(50, lambda: setattr(self, "unanswered", 1))
        self.start()
        self.assert_updated_after(self.hosts * PER_HOST)

    def test_a_first_look_the_api_does_not_answer_is_tried_again(self):
        self.unanswered = 1
        self.start()
        self.assert_updated_after(self.hosts * PER_HOST)

    def test_a_probe_that_stays_unread_ends_the_wait_and_says_so(self):
        self.at(50, lambda: setattr(self, "unanswered", 10000))
        self.start()
        self.unanswered = 0
        self.assertLess(self.now, 15 * 60)
        self.assert_still_pending()
        self.assertIn("The node probe could not be checked", self.log.getvalue())
        self.assertIn("the API is starting", self.log.getvalue())
        self.assertNotIn("had restarted", self.log.getvalue())

    def test_a_probe_removed_during_the_wait_ends_it(self):
        self.at(50, lambda: self.kube.discard(DS))
        self.start()
        self.assertLessEqual(self.now, 60)
        self.assertIn("The node probe is not installed", self.log.getvalue())
        self.assertNotIn("had restarted", self.log.getvalue())

    def test_without_the_probe_there_is_no_wait_and_nothing_is_logged(self):
        self.kube.discard(DS)
        self.start()
        self.assertEqual(([], ""), (self.waits, self.log.getvalue()))

    def failing_capacity(self, times):
        def check(obj):
            answer = self.capacity_check(obj)
            if self.asked <= times:
                raise OSError("the list of apps timed out")
            return answer
        return mock.patch.object(HELPER, "capacity_check", lambda obj, template: check(obj))

    def test_a_capacity_check_that_fails_once_is_tried_again(self):
        with self.failing_capacity(1):
            self.start()
        self.assertEqual(2, self.asked)
        self.assertEqual(IMAGE + "2.8.50", self.helper_image())
        self.assertEqual(1, len(self.helper_writes()))

    def test_a_capacity_check_that_fails_at_the_end_of_the_wait_is_still_tried_again(self):
        self.hosts, self.starting = 1, 130 - PER_HOST
        with self.failing_capacity(1):
            self.start()
        self.assertEqual(2, self.asked)
        self.assertEqual(IMAGE + "2.8.50", self.helper_image())
        self.assertEqual(1, len(self.helper_writes()))

    def test_a_capacity_check_that_keeps_failing_is_given_up_soon_and_said(self):
        with self.failing_capacity(10000):
            self.start()
        self.assertEqual(3, self.asked, "each one reads the whole cluster")
        self.assert_still_pending()
        self.assertIn("The hosts' capacity could not be checked", self.log.getvalue())
        self.assertIn("the list of apps timed out", self.log.getvalue())
        self.assertNotIn("had restarted", self.log.getvalue())

    def test_with_the_checks_off_there_is_one_look_and_no_wait(self):
        self.save(False)
        self.settle()
        looks = []
        for leads in (True, False):
            self.leads = leads
            with mock.patch.object(HELPER, "read", side_effect=lambda path: looks.append(path) or self.read(path)):
                self.start()
        self.assertEqual(([DS, DS], []), (looks, self.waits))


if __name__ == "__main__":
    unittest.main()
