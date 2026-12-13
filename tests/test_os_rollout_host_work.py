"""What a running OS update costs its hosts and the people using it (#1743).

While a host installs, the run looks at it at most every 30 seconds, as a lone
host update job does (#975), not four times on every 20-second turn: each look
is a privileged helper pod on that host. And the host work of a step runs
outside the OS update lock, so Stop, Save settings and Start answer at once
instead of waiting for a package-list refresh or a look at the install."""
import sys
import tempfile
import threading
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_os_rollout as ROLLOUT
from rebind import keep_bound
from test_os_rollout import Hosts, facts, node

_PICK = []


def setUpModule():
    import homestead_os_canary as _CANARY
    _PICK.append(_CANARY.pick)
    _CANARY.pick = lambda names, own: None


def tearDownModule():
    import homestead_os_canary as _CANARY
    _CANARY.pick = _PICK.pop()


class HostWork(unittest.TestCase):
    def setUp(self):
        keep_bound(self, ROLLOUT)
        self.data = tempfile.mkdtemp()
        self.nodes = {"node-1": node("node-1"), "node-2": node("node-2")}
        self.hosts = Hosts({"node-1": facts(), "node-2": facts(["curl"])})
        self.looks = []
        real = self.hosts.upgrade_state

        def upgrade_state(name, run=None):
            self.looks.append(name)
            return real(name, run)
        self.hosts.upgrade_state = upgrade_state
        ROLLOUT.bind(lambda path: {"items": list(self.nodes.values())},
                     lambda force=False: {"distribution": "k3s"}, self.hosts, lambda name, single: "op",
                     lambda op: None, lambda name, on: None, lambda: "node-1", self.data)

    def installing(self):
        self.hosts.codes["node-2"] = None    # still installing
        ROLLOUT.start("asked-hosts", only=["node-2"], now=1000)
        ROLLOUT.tick(now=1000)
        rollout = ROLLOUT._load()["rollout"]
        self.assertEqual("installing", rollout["phase"])
        return rollout

    def test_an_installing_host_is_looked_at_once_a_turn_at_most(self):
        self.installing()
        self.assertEqual(1, len(self.looks), "one look in the turn that started the install")
        ROLLOUT.tick(now=1020)
        self.assertEqual(1, len(self.looks), "not again within 30 seconds")
        ROLLOUT.tick(now=1040)
        self.assertEqual(2, len(self.looks), "once 30 seconds have passed, one look, not four")

    def test_an_install_that_ends_is_still_seen_and_the_run_goes_on(self):
        self.installing()
        self.hosts.codes["node-2"] = "0"
        ROLLOUT.tick(now=1020)
        self.assertEqual("running", ROLLOUT._load()["rollout"]["status"], "not looked at yet")
        ROLLOUT.tick(now=1040)
        done = ROLLOUT._load()["rollout"]
        self.assertEqual("succeeded", done["status"])
        self.assertEqual("updates installed", done["results"][0]["note"])

    def test_the_two_hour_limit_is_still_kept(self):
        self.installing()
        ROLLOUT.tick(now=1000 + ROLLOUT.INSTALL_LIMIT + 1)
        rollout = ROLLOUT._load()["rollout"]
        self.assertTrue(rollout.get("failed"))
        self.assertIn("did not finish within two hours", rollout["results"][0]["note"])

    def stop_during(self, method):
        """Stop, asked from another thread while the host does method's work."""
        answered = {}
        real = getattr(self.hosts, method)

        def slow(*args, **kwargs):
            asker = threading.Thread(target=lambda: answered.setdefault("stop", ROLLOUT.stop()), daemon=True)
            asker.start()
            asker.join(timeout=3)
            answered["while_the_host_worked"] = not asker.is_alive()
            return real(*args, **kwargs)
        setattr(self.hosts, method, slow)
        return answered

    def test_stop_answers_while_a_host_refreshes_its_package_lists(self):
        ROLLOUT.start("asked-hosts", only=["node-2"], now=1000)
        self.hosts.codes["node-2"] = None
        answered = self.stop_during("read")
        ROLLOUT.tick(now=1000)
        self.assertTrue(answered.get("while_the_host_worked"), "Stop waited for the host work")
        rollout = ROLLOUT._load()["rollout"]
        self.assertTrue(rollout.get("stop"), "the Stop is kept")
        self.assertEqual("installing", rollout["phase"], "and so is what the step did")
        self.assertEqual(["node-2"], self.hosts.began)

    def test_stop_answers_while_an_install_is_looked_at_and_the_run_ends_after_it(self):
        self.installing()
        answered = self.stop_during("upgrade_state")
        self.hosts.codes["node-2"] = "0"
        ROLLOUT.tick(now=1040)
        self.assertTrue(answered.get("while_the_host_worked"), "Stop waited for the host work")
        done = ROLLOUT._load()["rollout"]
        self.assertTrue(done.get("stop"))
        self.assertNotEqual("running", done["status"])
        self.assertEqual("updates installed", done["results"][0]["note"], "the host in hand is finished")

    def test_settings_saved_during_a_step_are_kept(self):
        ROLLOUT.start("asked-hosts", only=["node-2"], now=1000)
        real = self.hosts.read

        def read(*args, **kwargs):
            saver = threading.Thread(target=lambda: ROLLOUT.save_settings({"reboot": "never"}), daemon=True)
            saver.start()
            saver.join(timeout=3)
            return real(*args, **kwargs)
        self.hosts.read = read
        ROLLOUT.tick(now=1000)
        self.assertEqual("never", ROLLOUT.settings(ROLLOUT._load())["reboot"])

    def test_a_step_from_a_run_that_was_replaced_meanwhile_is_not_written(self):
        ROLLOUT.start("asked-hosts", only=["node-2"], now=1000)
        real = self.hosts.read

        def read(*args, **kwargs):
            # Another leader ended this run and wrote its own state meanwhile.
            def other():
                with ROLLOUT._lock:
                    state = ROLLOUT._load()
                    state["rollout"] = {**state["rollout"], "id": "another", "phase": "next"}
                    ROLLOUT._save(state)
            worker = threading.Thread(target=other, daemon=True)
            worker.start()
            worker.join(timeout=3)
            return real(*args, **kwargs)
        self.hosts.read = read
        ROLLOUT.tick(now=1000)
        rollout = ROLLOUT._load()["rollout"]
        self.assertEqual(("another", "next"), (rollout["id"], rollout["phase"]))

    def test_a_slow_step_does_not_overwrite_another_leaders_steps_that_came_back_to_the_same_phase(self):
        # Two leaders for a moment (a lease lost without the process dying): while one
        # waits on a restart's review, the other restarts the host, finds nothing was
        # sent, and comes back to "restart". The slow one's answer is stale.
        self.hosts.facts["node-2"] = facts(["linux-image-6.8"])
        ROLLOUT.start("asked-hosts", only=["node-2"], now=1000)
        ROLLOUT.tick(now=1000)
        self.assertEqual("restart", ROLLOUT._load()["rollout"]["phase"])
        calls = []

        def reboot(name, single_copy):
            calls.append(name)
            if len(calls) == 1:
                other = threading.Thread(target=lambda: ROLLOUT.tick(now=1020), daemon=True)
                other.start()
                other.join(timeout=10)
                return "op-slow"
            if len(calls) == 2:
                return "op-other"
            raise ConnectionError("the API server is busy")
        ROLLOUT.reboot = reboot
        # The write-back guard alone: #1773's check before a restart holds the
        # platform lock across the reboot call, which these two threads would
        # meet in one process; two replicas meet it on the file lock instead.
        self.enterContext(mock.patch.object(ROLLOUT, "_ordinary_restart",
                                            lambda rollout, node, name, config: ROLLOUT.reboot(name, False)))
        ROLLOUT.operation = lambda op: {"id": op, "status": "failed", "message": "Nothing was sent to the host"}
        ROLLOUT.tick(now=1020)
        rollout = ROLLOUT._load()["rollout"]
        self.assertEqual("restart", rollout["phase"], "the other leader's state stands")
        self.assertNotEqual("op-slow", rollout["node"].get("op"))
        self.assertTrue(rollout["node"].get("waiting"))

    def test_an_os_update_step_asks_to_wait_for_a_platform_change(self):
        # Homestead retries its own step: it waits rather than meet a request's bound
        # (homestead_host_os.upgrade_begin, tests/test_policy_lock_busy.py).
        asked = []
        real = self.hosts.upgrade_begin

        def upgrade_begin(name, facts=None, ref=None):
            asked.append(bool((ref or {}).get("retried")))
            return real(name, facts, ref)
        self.hosts.upgrade_begin = upgrade_begin
        self.hosts.codes["node-2"] = None
        ROLLOUT.start("asked-hosts", only=["node-2"], now=1000)
        ROLLOUT.tick(now=1000)
        self.assertEqual([True], asked)
        self.assertNotIn("retried", ROLLOUT._load()["rollout"]["node"], "a mark for the call only")

    def test_start_compares_the_review_with_a_fresh_kernel_offer(self):
        # The Hosts page and the dialog may show an offer up to a minute old; Start
        # must not agree to it when the fresh one differs (409, review again).
        self.enterContext(mock.patch.object(ROLLOUT.LHCAP, "salvage_status", return_value={"rows": []}))
        self.hosts.facts["node-2"] = {**facts(["linux-image-7.0.0-55-generic"]), "package_manager": "apt"}
        kept = {"kernel": "7.0.0-49-generic", "version": "7.0.0-49.49", "source_id": "a", "target_id": "b"}
        now = {**kept, "target_id": "c"}

        def updates(names, live=False, fresh=False):
            return {name: dict(now if (live or fresh) else kept) for name in names}
        self.enterContext(mock.patch.object(ROLLOUT.KERNEL_COMBINATION, "updates", side_effect=updates))
        token = ROLLOUT.preview(["node-2"])["review_token"]
        answer = ROLLOUT.start_asked({"nodes": ["node-2"], "review_token": token})
        self.assertEqual(409, getattr(answer, "code", None))
        self.assertNotIn("rollout", ROLLOUT._load(), "nothing started")


if __name__ == "__main__":
    unittest.main()
