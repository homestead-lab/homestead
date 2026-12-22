import datetime
import functools
import os
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_drain_blockers as DRAIN_BLOCKERS
import homestead_history as HISTORY
import homestead_host_os as HOST_OS
import homestead_os_rollout as ROLLOUT
from rebind import keep_bound


def node(name, ready=True, cordoned=False):
    return {"metadata": {"name": name}, "spec": {"unschedulable": cordoned},
            "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False"}]}}



# These tests are about everything in a run but its canary
# (tests/test_os_canary.py): no host is picked as one.
# Swapped by hand, not with mock.patch: a test here calls mock.patch.stopall().
_PICK = []


def setUpModule():
    import homestead_os_canary as _CANARY
    _PICK.append(_CANARY.pick)
    _CANARY.pick = lambda names, own: None


def tearDownModule():
    import homestead_os_canary as _CANARY
    _CANARY.pick = _PICK.pop()


class Hosts:
    """Each host's OS as homestead_host_os would say, and what was done to it."""
    LOG = "/var/log/homestead-os-upgrade.log"

    def __init__(self, facts):
        self.facts, self.began, self.holds, self.codes, self.held = facts, [], [], {}, set()
        # What set_hold raises per host: the real one takes the host's lease
        # through hostrun, so it can be Busy or time out.
        self.hold_errors = {}

    def read(self, name, refresh=False):
        return self.facts[name]

    def report(self, name=None):
        return {"hosts": {k: v for k, v in self.facts.items() if name is None or k == name}}

    def stored(self, name):
        return self.facts.get(name)

    def upgrade_begin(self, name, facts=None, ref=None):
        self.began.append(name)
        if ref is not None:
            ref["lease"] = f"lease-{name}"
        self.held.add(name)

    def upgrade_done(self, name, ref):
        if ref.pop("lease", "") == f"lease-{name}":
            self.held.discard(name)

    def upgrade_state(self, name, run=None):
        self.asked_run = getattr(self, "asked_run", [])
        self.asked_run.append((name, run))
        code = self.codes.get(name, "0")
        if code == "0":
            # Installed: nothing waits any more; a kernel asks for a restart.
            kernel = any(u["name"].startswith("linux-image") for u in self.facts[name]["updates"])
            self.facts[name] = {**self.facts[name], "updates": [], "security": 0, "reboot": kernel}
        return {"running": code is None, "code": code, "last": ""}

    def set_hold(self, name, hold):
        if name in self.hold_errors:
            raise self.hold_errors[name]
        self.holds.append((name, hold))
        self.facts[name]["auto"]["held"] = hold


def facts(updates=(), reboot=False, auto=True):
    return {"updates": [{"name": u, "security": False} for u in updates], "security": 0, "reboot": reboot,
            "auto": {"tool": "unattended-upgrades" if auto else "", "on": auto, "reboots": False, "held": False}}


def refusal(kind, names, may_clear=None, asks=False):
    """A restart refusal as homestead_power_jobs makes one: its sentence and its
    reasons as parts (#1494, #1696)."""
    cls = DRAIN_BLOCKERS.AsksOneCopy if asks else DRAIN_BLOCKERS.MayClear if may_clear else ValueError
    error = cls(f"{kind}: " + ", ".join(names))
    error.reasons = [{"kind": kind, "text": f"{len(names)} volume.", "count": len(names), "names": list(names), "clears": "."}]
    return error


def rebuilding(*names):
    return refusal("rebuilding", names, may_clear=True)


def one_copy_left(*names):
    return refusal("one-copy-left", names, asks=True)


def own_history(test):
    """The test's own history file, for declaring maintenance (#535)."""
    @functools.wraps(test)
    def run(self):
        with mock.patch.object(HISTORY, "DATA_DIR", self.data):
            return test(self)
    return run


class RolloutTests(unittest.TestCase):
    def setUp(self):
        keep_bound(self, ROLLOUT)
        self.data = tempfile.mkdtemp()
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED, "DATA_DIR", self.data))
        self.nodes = {"node-1": node("node-1"), "node-2": node("node-2"), "node-3": node("node-3")}
        self.hosts = Hosts({"node-1": facts(["curl", "linux-image-6.8"]), "node-2": facts(["curl"]), "node-3": facts()})
        self.restarts, self.cordons, self.ops, self.refuse, self.allowed = [], [], {}, {}, []
        self.host_data_allowed = []
        self.bind()

    def bind(self, own="node-1"):
        def reboot(name, allow_one_copy, allow_host_data=False):
            self.allowed.append((name, allow_one_copy))
            self.host_data_allowed.append((name, allow_host_data))
            refused = self.refuse.get(name)
            # As the real one: the one-copy question is the one thing allowing answers.
            if isinstance(refused, DRAIN_BLOCKERS.AsksOneCopy) and allow_one_copy:
                refused = None
            if isinstance(refused, Exception):
                raise refused
            if refused:
                raise ValueError(refused)
            self.restarts.append(name)
            self.ops[f"op-{name}-{len(self.restarts)}"] = {"id": f"op-{name}-{len(self.restarts)}", "status": "running"}
            return f"op-{name}-{len(self.restarts)}"
        ROLLOUT.bind(lambda path: {"items": list(self.nodes.values())},
                     lambda force=False: {"distribution": "k3s"}, self.hosts, reboot, lambda op: self.ops.get(op),
                     lambda name, on: self.cordons.append((name, on)), lambda: own, self.data)

    def resolve(self, item):
        """The rollout's job, as the job store asks it: through the resolver register() sets."""
        ops = SimpleNamespace(RESOLVERS={})
        ROLLOUT.register(ops)
        return ops.RESOLVERS["os-rollout"](item)

    def test_scheduled_security_run_never_calls_full_upgrade_and_monitors_first_host(self):
        health = self.enterContext(mock.patch.object(ROLLOUT.AUTO, "health", return_value={"hosts": {}}))
        self.enterContext(mock.patch.object(ROLLOUT.AUTO, "open_now", return_value=True))
        self.enterContext(mock.patch.object(ROLLOUT, "_not_in_maintenance", return_value=True))
        self.enterContext(mock.patch.object(ROLLOUT.CANARY, "checks", return_value=""))
        watch = self.enterContext(mock.patch.object(ROLLOUT.CANARY, "watch", return_value=("go", "Healthy")))
        self.enterContext(mock.patch.object(ROLLOUT.OPS, "stored", return_value=[]))
        self.hosts.start_security = mock.Mock()
        self.enterContext(mock.patch.object(ROLLOUT.CANARY, "pick", return_value="node-2"))
        for name in ("node-1", "node-2"):
            data = self.hosts.facts[name]
            data["updates"] = data["updates"][:1]
            data.update(id="ubuntu", package_manager="apt", refreshed=True)
            data["updates"][0]["security"] = True
        ROLLOUT._save({"automatic":{"security":True, "revision":"scheduled"}})
        ROLLOUT.start("security", only=["node-1","node-2"], restart="when-needed", automatic="scheduled")
        for _ in range(12):
            ROLLOUT.tick()
            if ROLLOUT._load()["rollout"]["status"] != "running":
                break
        run = ROLLOUT._load()["rollout"]
        self.assertEqual("succeeded", run["status"], run)
        self.assertEqual(2, self.hosts.start_security.call_count)
        self.assertEqual(4, health.call_count)
        self.assertFalse(self.hosts.began)
        self.assertIn(86400, [call.args[0]["wait"] for call in watch.call_args_list])
        self.assertEqual([1, 1], [result["security"] for result in run["results"]])

    def restart_state(self, policy="validated"):
        return {"rollout":{"id":"test", "reason":"schedule", "status":"running", "phase":"restart",
                           "nodes":["node-2","node-3"], "index":0, "results":[], "kernel_policy":policy,
                           "node":{"name":"node-2"}, "held_hosts":list(self.nodes)}}

    @own_history
    def test_weekly_and_requested_updates_leave_an_unverified_kernel_online(self):
        with mock.patch.object(ROLLOUT.VALIDATED, "settings", return_value={"host":"validated"}):
            for reason in ("schedule","asked-hosts"):
                for marker in ({"kernel_pending":True}, {"reboot_for":"libc6 linux-image-7.0.0-99-generic"}):
                    with self.subTest(reason=reason, marker=marker):
                        self.hosts.facts["node-2"] = dict(facts(reboot=True), **marker)
                        state = self.restart_state()
                        run = state["rollout"]
                        run["reason"] = reason
                        ROLLOUT.step(state)
                        self.assertEqual([], self.restarts)
                        self.assertTrue(run["results"][0]["restart_needed"])
                        self.assertIn("pending kernel", run["results"][0]["note"])

    @own_history
    def test_restart_rechecks_the_signed_offer_and_exact_installed_package(self):
        offer = {"kernel":"7.0.0-48-generic","version":"7.0.0-48.48","target_id":"signed","source_id":"old"}
        self.hosts.facts["node-2"].update(kernel_pending=True, reboot=True, boot_kernel=offer["kernel"],
                                         kernels=["linux-image-7.0.0-48-generic=7.0.0-48.48"])
        with mock.patch.object(ROLLOUT.VALIDATED, "settings", return_value={"host":"validated"}), \
             mock.patch.object(ROLLOUT.KERNEL_COMBINATION, "updates") as check:
            for changed, boot in ((None, offer["kernel"]), ({**offer,"target_id":"new"}, offer["kernel"]),
                                  ({**offer,"version":"7.0.0-48.99"}, offer["kernel"]),
                                  (offer, "7.0.0-99-generic"), (offer, None), (offer, offer["kernel"])):
                self.hosts.facts["node-2"]["boot_kernel"] = boot
                state = self.restart_state()
                state["rollout"]["node"]["staged_kernel"] = offer
                check.return_value = {"node-2":changed}
                ROLLOUT.step(state)
                check.assert_called_with(["node-2"],live=True,restarting="node-2")
                self.assertEqual(["node-2"] if changed == offer and boot == offer["kernel"] else [], self.restarts)

    @own_history
    def test_ordinary_restart_checks_all_peers_again_and_stops_on_a_lost_hold(self):
        for marker in ("lost", "unconfirmed", "unreadable"):
            with self.subTest(marker=marker):
                state = self.restart_state()
                ROLLOUT._save(state)
                self.hosts.facts["node-3"] = facts()
                if marker == "lost":
                    self.hosts.hold_errors["node-3"] = TimeoutError("busy")
                elif marker == "unconfirmed":
                    self.hosts.facts["node-3"]["auto"].update(held=True,unconfirmed=True)
                with mock.patch.object(ROLLOUT, "_nodes", return_value={} if marker=="unreadable" else self.nodes):
                    ROLLOUT._hold_round(1000)
                state = ROLLOUT._load()
                ROLLOUT.step(state)
                self.assertFalse(self.restarts)
                self.assertTrue(state["rollout"]["stop"])
                self.assertIn("automatic updates", state["rollout"]["results"][0]["note"])

    @own_history
    def test_a_restart_already_dispatched_is_followed_even_if_a_peer_hold_is_lost(self):
        state = self.restart_state()
        state["rollout"]["hold_failed"] = {"node-3":{"error":"busy"}}
        with mock.patch.object(ROLLOUT, "power_job", return_value="existing"):
            ROLLOUT.step(state)
        self.assertEqual("restarting", state["rollout"]["phase"])
        self.assertEqual("existing", state["rollout"]["node"]["op"])
        self.assertFalse(self.restarts)

    def test_move_refuses_a_failed_automatic_update_hold_before_install_or_restart(self):
        for phase in ("hold", "check", "restart"):
            rollout = {"status":"running","move":{"move_id":"parent"},"phase":phase,"nodes":["node-2"],
                       "node":{"name":"node-2"},"index":0,"results":[],"hold_failed":{"node-1":{"error":"busy"}}}
            ROLLOUT.step({"rollout":rollout})
            self.assertTrue(rollout["failed"])
            self.assertTrue(rollout["stop"])
            self.assertEqual("next", rollout["phase"])
            self.assertEqual([], self.restarts)

    def _move_kernel_run(self, name="node-2"):
        """A move's kernel step for name, its launch recorded in self.launched."""
        import homestead_move_kernel as move
        package = {"kernel": "7.0.0-48-generic", "version": "7.0.0-48.48"}
        self.hosts.facts[name].update(id="ubuntu", version="26.04", arch="x86_64", package_manager="apt")
        self.hosts.stage_move_kernel = HOST_OS.stage_move_kernel
        self.enterContext(mock.patch.object(move, "authorize", return_value=package))
        self.launched = []
        def launch(node, manager, command, title, ref):
            self.launched.append(node)
            ref["run"] = "reviewed"
            self.hosts.facts[name].update(updates=[{"name": "linux-image-7.0.0-48-generic"}],
                                          kernel_pending=True, boot_kernel=package["kernel"],
                                          kernels=["linux-image-7.0.0-48-generic=7.0.0-48.48"])
        self.enterContext(mock.patch.object(HOST_OS, "_launch_command", side_effect=launch))
        ROLLOUT.start("asked-hosts", only=[name], restart="when-needed", reviewed_policy="validated",
                      move={"move_id": "test", "move_step": 1}, now=1000)

    @own_history
    def test_a_moves_kernel_step_through_tick_installs_once_and_restarts(self):
        # The write ahead of the kernel launch goes through the tick's own write-back,
        # so the step's result is not dropped as another leader's (review of #1760).
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED, "DATA_DIR", self.data))
        self._move_kernel_run()
        seen = []
        for i in range(6):
            ROLLOUT.tick(now=1000 + i * 100)
            run = ROLLOUT._load()["rollout"]
            seen.append((run["phase"], run.get("status"), [r.get("note") for r in run.get("results") or []]))
        self.assertEqual(["node-2"], self.launched)
        self.assertNotIn("interrupted", repr(seen))
        self.assertEqual(["node-2"], self.restarts, seen)

    @own_history
    def test_a_moves_kernel_step_launches_nothing_when_another_leader_moved_the_run(self):
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED, "DATA_DIR", self.data))
        self._move_kernel_run()
        real = self.hosts.read
        def read(name, refresh=False):
            if not refresh:
                return real(name, refresh)
            # Another leader writes a step of its own while this one refreshes the host.
            with ROLLOUT._lock:
                state = ROLLOUT._load()
                state["rollout"]["steps_written"] = state["rollout"].get("steps_written", 0) + 1
                ROLLOUT._save(state)
            return real(name, refresh)
        self.hosts.read = read
        ROLLOUT.tick(now=1000)
        self.assertEqual([], self.launched)
        self.assertEqual("check", ROLLOUT._load()["rollout"]["phase"], "the other leader's state stands")

    def test_move_installs_only_pinned_kernel_and_checks_restart_and_actual_boot(self):
        import homestead_move_kernel as move
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED, "DATA_DIR", self.data))
        name = "node-2"
        package = {"kernel":"7.0.0-48-generic", "version":"7.0.0-48.48"}
        self.hosts.facts[name].update(id="ubuntu", version="26.04", arch="x86_64", package_manager="apt")
        self.hosts.stage_move_kernel = HOST_OS.stage_move_kernel
        self.enterContext(mock.patch.object(move, "authorize", return_value=package))
        def launch(node, manager, command, title, ref):
            self.assertIn("linux-image-7.0.0-48-generic=7.0.0-48.48", command)
            self.assertNotIn("upgrade --with-new-pkgs", command)
            self.assertNotIn("curl", command)
            ref["run"] = "reviewed"
            self.hosts.facts[name].update(updates=[{"name":"linux-image-7.0.0-48-generic"}],
                                          kernel_pending=True, boot_kernel=package["kernel"],
                                          kernels=["linux-image-7.0.0-48-generic=7.0.0-48.48"])
        self.enterContext(mock.patch.object(HOST_OS, "_launch_command", side_effect=launch))
        ROLLOUT.start("asked-hosts", only=[name], restart="when-needed", reviewed_policy="validated",
                      move={"move_id":"test","move_step":1})
        state = ROLLOUT._load()
        run = state["rollout"]
        for phase in ("next","check","installing","restart","restarting"):
            ROLLOUT.step(state)
            self.assertEqual(phase, run["phase"], run)
        self.assertEqual([(name,"reviewed")], self.hosts.asked_run)
        self.assertEqual([name], self.restarts)
        self.ops[run["node"]["op"]]["status"] = "succeeded"
        self.hosts.facts[name].update(kernel=package["kernel"],kernel_package_version="7.0.0-48.99")
        ROLLOUT.step(state)
        self.assertTrue(run["failed"])
        self.assertIn("different kernel", run["results"][0]["note"])

    def test_pending_kernel_preserves_the_other_restart_warnings(self):
        self.enterContext(mock.patch.object(ROLLOUT.LHCAP, "salvage_status", return_value={"rows": []}))
        self.hosts.facts["node-1"] = dict(facts(["curl"], reboot=True), kernel_pending=True)
        with mock.patch.object(ROLLOUT.KERNEL_COMBINATION, "updates", return_value={"node-1": {"reason": "waiting"}}), \
                mock.patch.object(ROLLOUT, "restart_check", return_value=("One copy left.", True, [])):
            host = ROLLOUT.preview(["node-1"])["hosts"][0]
        self.assertFalse(host["restart_may_clear"])
        self.assertIn("One copy left.", host["restart_refusal"])
        self.assertEqual(["pending-kernel", "restart"], [row["kind"] for row in host["restart_reasons"]])

    def test_a_moves_kernel_restart_waits_for_the_platform_lock_past_the_request_bound(self):
        # The move's own restart step, not a person's request: a platform change
        # holding the lock longer than the request bound is waited for (#1743).
        import threading
        import homestead_move_kernel as move
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED, "DATA_DIR", self.data))
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED.POLICY_LOCK, "timeout", 0.3))
        name = "node-2"
        package = {"kernel":"7.0.0-48-generic", "version":"7.0.0-48.48"}
        self.hosts.facts[name].update(id="ubuntu", version="26.04", arch="x86_64", package_manager="apt")
        self.hosts.stage_move_kernel = HOST_OS.stage_move_kernel
        self.enterContext(mock.patch.object(move, "authorize", return_value=package))
        def launch(node, manager, command, title, ref):
            ref["run"] = "reviewed"
            self.hosts.facts[name].update(updates=[{"name":"linux-image-7.0.0-48-generic"}],
                                          kernel_pending=True, boot_kernel=package["kernel"], kernels=["linux-image-7.0.0-48-generic=7.0.0-48.48"])
        self.enterContext(mock.patch.object(HOST_OS, "_launch_command", side_effect=launch))
        ROLLOUT.start("asked-hosts", only=[name], restart="when-needed", reviewed_policy="validated",
                      move={"move_id":"test","move_step":1})
        state = ROLLOUT._load()
        run = state["rollout"]
        for phase in ("next","check","installing","restart"):
            ROLLOUT.step(state)
            self.assertEqual(phase, run["phase"], run)
        taken, release = threading.Event(), threading.Event()
        def hold():
            with ROLLOUT.VALIDATED.POLICY_LOCK:
                taken.set()
                release.wait(10)
        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        self.addCleanup(holder.join, 5)
        self.addCleanup(release.set)
        self.assertTrue(taken.wait(5))
        threading.Timer(0.8, release.set).start()
        stepper = threading.Thread(target=ROLLOUT.step, args=(state,), daemon=True)
        stepper.start()
        stepper.join(5)
        self.assertFalse(stepper.is_alive())
        self.assertEqual("restarting", run["phase"], run)
        self.assertEqual([name], self.restarts)

    @own_history
    def test_an_ordinary_restart_waits_for_the_platform_lock_past_the_request_bound(self):
        # The run's own restart (#1773's check of the kernel policy), not a person's
        # request: a platform change holding the lock longer than the bound is waited for.
        import threading
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED, "DATA_DIR", self.data))
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED.POLICY_LOCK, "timeout", 0.3))
        state = self.restart_state()
        taken, release = threading.Event(), threading.Event()
        def hold():
            with ROLLOUT.VALIDATED.POLICY_LOCK:
                taken.set()
                release.wait(10)
        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        self.addCleanup(holder.join, 5)
        self.addCleanup(release.set)
        self.assertTrue(taken.wait(5))
        threading.Timer(0.8, release.set).start()
        with mock.patch.object(ROLLOUT.VALIDATED, "settings", return_value={"host": "validated"}):
            stepper = threading.Thread(target=ROLLOUT.step, args=(state,), daemon=True)
            stepper.start()
            stepper.join(5)
        self.assertFalse(stepper.is_alive())
        self.assertEqual(["node-2"], self.restarts, state["rollout"])

    @own_history
    def test_an_ordinary_restart_meeting_another_copys_platform_change_waits_and_restarts_nothing(self):
        # Another copy of Homestead holds the policy file: the restart's check times
        # out after its bound, the host waits and is tried again, and nothing restarts.
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED, "DATA_DIR", self.data))
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED.POLICY_LOCK, "timeout", 0.3))
        other = ROLLOUT.SHARED.SharedLock("platform-update-policy", strict=True, directory=ROLLOUT.VALIDATED._dir)
        state = self.restart_state()
        with other, mock.patch.object(ROLLOUT.VALIDATED, "settings", return_value={"host": "validated"}):
            ROLLOUT.step(state, now=1000)
        node = state["rollout"]["node"]
        self.assertEqual([], self.restarts)
        self.assertTrue(node.get("waiting"))
        self.assertEqual("restart", state["rollout"]["phase"])
        self.assertIn("Another platform or kernel change is running", state["rollout"]["message"])
        self.assertNotIn("Kubernetes API", state["rollout"]["message"])

    @own_history
    def test_a_stop_that_came_while_a_moves_restart_waited_is_seen_before_the_restart(self):
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED, "DATA_DIR", self.data))
        self._move_kernel_run()
        state = ROLLOUT._load()
        run = state["rollout"]
        for phase in ("next", "check", "installing", "restart"):
            ROLLOUT.step(state)
            self.assertEqual(phase, run["phase"], run)
        ROLLOUT._save(state)
        stopped = ROLLOUT._load()
        stopped["rollout"]["stop"] = True    # a Stop saved while the step waited for the lock
        ROLLOUT._save(stopped)
        ROLLOUT.step(state)
        self.assertEqual([], self.restarts)

    def test_a_pending_kernel_is_never_asked_the_one_copy_question(self):
        # Allow this time / Always allow must not be offered on a host whose
        # restart could start a kernel nobody verified (#1773 with #1696).
        self.enterContext(mock.patch.object(ROLLOUT.LHCAP, "salvage_status", return_value={"rows": []}))
        self.hosts.facts["node-1"] = dict(facts(["curl"], reboot=True), kernel_pending=True)
        ask = {"kind": "one-copy-left", "text": "1 volume.", "count": 1, "names": ["apps/uploads"], "clears": "."}
        with mock.patch.object(ROLLOUT.KERNEL_COMBINATION, "updates", return_value={"node-1": {"reason": "waiting"}}), \
                mock.patch.object(ROLLOUT, "restart_check", return_value=("One copy left.", False, [ask])):
            host = ROLLOUT.preview(["node-1"])["hosts"][0]
        self.assertIs(False, host["one_copy_ask"])
        self.assertEqual(["pending-kernel", "one-copy-left"], [row["kind"] for row in host["restart_reasons"]])

    def test_move_restart_that_would_leave_one_copy_asks_for_a_new_review_not_the_setting(self):
        # A move's review pinned no copies; by the restart a volume is down to one
        # healthy copy elsewhere. The one-copy setting does not apply to a move,
        # so neither the summary nor an alert points at it (#1696 review).
        import homestead_move_kernel as move
        name = "node-2"
        package = {"kernel":"7.0.0-48-generic", "version":"7.0.0-48.48"}
        self.hosts.facts[name].update(id="ubuntu", version="26.04", arch="x86_64", package_manager="apt")
        self.hosts.stage_move_kernel = HOST_OS.stage_move_kernel
        self.enterContext(mock.patch.object(move, "authorize", return_value=package))
        def launch(node, manager, command, title, ref):
            ref["run"] = "reviewed"
            self.hosts.facts[name].update(updates=[{"name":"linux-image-7.0.0-48-generic"}],
                                          kernel_pending=True, boot_kernel=package["kernel"],
                                          kernels=["linux-image-7.0.0-48-generic=7.0.0-48.48"])
        self.enterContext(mock.patch.object(HOST_OS, "_launch_command", side_effect=launch))
        self.refuse[name] = one_copy_left("apps/uploads")
        ROLLOUT.start("asked-hosts", only=[name], restart="when-needed", reviewed_policy="validated",
                      move={"move_id":"test","move_step":1})
        state = ROLLOUT._load()
        run = state["rollout"]
        for _ in range(8):
            if run.get("results"):
                break
            ROLLOUT.step(state)
        self.assertEqual([], self.restarts)
        self.assertEqual([(name, False)], self.allowed)
        row = run["results"][0]
        self.assertNotIn("one_copy", row)
        self.assertIn("Review the move again", row["note"])
        self.assertNotIn("Settings", row["note"])
        ROLLOUT._save(state)
        self.assertEqual([], ROLLOUT.alert_facts())

    def test_review_of_kernel_only_host_shows_the_exact_signed_package(self):
        self.enterContext(mock.patch.object(ROLLOUT.LHCAP, "salvage_status", return_value={"rows": []}))
        self.hosts.facts["node-1"] = {**facts(["linux-generic", "linux-image-7.0.0-55-generic"]), "package_manager": "apt"}
        candidate = {"kernel": "7.0.0-49-generic", "version": "7.0.0-49.49", "source_id": "a", "target_id": "b"}
        with mock.patch.object(ROLLOUT.KERNEL_COMBINATION, "updates", return_value={"node-1": candidate}):
            host = ROLLOUT.preview(["node-1"])["hosts"][0]
            self.assertEqual(["linux-image-7.0.0-49-generic"], [r["name"] for r in host["updates"]])
            self.assertEqual(candidate, host["kernel_update"])
        with mock.patch.object(ROLLOUT.KERNEL_COMBINATION, "updates", return_value={"node-1": {"reason": "waiting"}}):
            self.assertEqual([], ROLLOUT.preview(["node-1"])["hosts"][0]["updates"])

    def test_the_weekly_run_installs_the_other_packages_and_says_why_the_tested_kernel_waits(self):
        self.enterContext(mock.patch.object(ROLLOUT.OPS, "stored", return_value=[]))
        listed = ROLLOUT.VALIDATED._when(ROLLOUT.VALIDATED.current()[0]["generated"])
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED, "clock", lambda: listed + 31 * 86400, create=True))
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED, "combination_catalog", return_value={"combinations": [{}]}))
        candidate = {"kernel": "7.0.0-49-generic", "version": "7.0.0-49.49", "source_id": "a", "target_id": "b"}
        def install(name, run=None):    # the package manager leaves a held kernel where it is
            held = [u for u in self.hosts.facts[name]["updates"] if u["name"].startswith("linux-image")]
            self.hosts.facts[name] = {**self.hosts.facts[name], "updates": held}
            return {"running": False, "code": "0", "last": ""}
        self.enterContext(mock.patch.object(self.hosts, "upgrade_state", side_effect=install))
        for waiting, updates, said in ((["curl", "linux-image-7.0.0-49-generic"], 1, "updates installed. "),
                                       (["linux-image-7.0.0-49-generic"], 0, "up to date. ")):
            with self.subTest(waiting=waiting), mock.patch.object(
                    ROLLOUT.KERNEL_COMBINATION, "updates", side_effect=lambda names, **_: {n: candidate for n in names}):
                self.hosts.facts["node-2"] = {**facts(waiting), "package_manager": "apt"}
                ROLLOUT.start("scheduled", only=["node-2"])
                result = self.run_until_done()["results"][0]
                self.assertEqual((True, updates), (result["ok"], result["updates"]), result)
                self.assertTrue(result["note"].startswith(said), result["note"])
                self.assertIn("tested kernel update waits", result["note"])
                self.assertIn("31 days ago", result["note"])

    def test_a_weekly_run_that_started_on_a_confirmed_list_updates_the_kernel_on_every_host(self):
        self.enterContext(mock.patch.object(ROLLOUT.OPS, "stored", return_value=[]))
        listed = ROLLOUT.VALIDATED._when(ROLLOUT.VALIDATED.current()[0]["generated"])
        now = [listed + 29 * 86400]
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED, "clock", lambda: now[0], create=True))
        candidate = {"kernel": "7.0.0-49-generic", "version": "7.0.0-49.49", "source_id": "a", "target_id": "b"}
        rules = []
        begin = self.hosts.upgrade_begin
        def begun(name, found, node, *rest, **kw):
            rules.append((name, node.get("kernel_rule")))
            now[0] = listed + 31 * 86400        # the limit passes while the first host installs
            return begin(name, found, node, *rest, **kw)
        self.enterContext(mock.patch.object(self.hosts, "upgrade_begin", side_effect=begun))
        for name in ("node-1", "node-2"):
            self.hosts.facts[name] = {**facts(["linux-image-7.0.0-49-generic"]), "package_manager": "apt"}
        with mock.patch.object(ROLLOUT.KERNEL_COMBINATION, "updates", side_effect=lambda names, **_: {n: candidate for n in names}):
            ROLLOUT.start("scheduled", only=["node-1", "node-2"])
            done = self.run_until_done(on_step=self.finish_restarts)
        self.assertEqual({("node-1", ""), ("node-2", "")}, set(rules), done["results"])
        self.assertFalse([r for r in done["results"] if "waits" in r["note"]], done["results"])

    def test_a_run_saved_by_an_older_release_goes_on_as_it_began_with_an_unconfirmed_list(self):
        self.enterContext(mock.patch.object(ROLLOUT.OPS, "stored", return_value=[]))
        listed = ROLLOUT.VALIDATED._when(ROLLOUT.VALIDATED.current()[0]["generated"])
        self.enterContext(mock.patch.object(ROLLOUT.VALIDATED, "clock", lambda: listed + 31 * 86400, create=True))
        candidate = {"kernel": "7.0.0-49-generic", "version": "7.0.0-49.49", "source_id": "a", "target_id": "b"}
        rules, begin = {}, self.hosts.upgrade_begin
        def begun(name, found, node, *rest, **kw):
            rules[name] = node.get("kernel_rule")
            return begin(name, found, node, *rest, **kw)
        self.enterContext(mock.patch.object(self.hosts, "upgrade_begin", side_effect=begun))
        for name in ("node-1", "node-2"):
            self.hosts.facts[name] = {**facts(["linux-image-7.0.0-49-generic"]), "package_manager": "apt"}
        with mock.patch.object(ROLLOUT.KERNEL_COMBINATION, "updates", side_effect=lambda names, **_: {n: candidate for n in names}):
            ROLLOUT.start("scheduled", only=["node-1", "node-2"])
            state = ROLLOUT._load()
            self.assertTrue(state["rollout"].pop("kernel_rule"), "a run started now leaves the kernel waiting")
            ROLLOUT._save(state)        # an older release saved no decision
            done = self.run_until_done(on_step=self.finish_restarts)
        self.assertEqual({"node-1": "", "node-2": ""}, rules, "the install is told to go on, not to ask again")
        self.assertFalse([r for r in done["results"] if "waits" in r["note"]], done["results"])

    def run_until_done(self, limit=60, on_step=None):
        for _ in range(limit):
            ROLLOUT.tick(now=1000)
            if on_step:
                on_step()
            rollout = ROLLOUT._load().get("rollout") or {}
            if rollout.get("status") != "running":
                return rollout
        self.fail("the rollout did not finish")

    def finish_restarts(self):
        for op in self.ops.values():
            op["status"] = "succeeded"

    def test_a_scheduled_rollout_waits_while_containers_are_rebalanced(self):
        with mock.patch.object(ROLLOUT, "due", return_value=True), \
                mock.patch.object(ROLLOUT.OPS, "stored", return_value=[{"kind": "container-rebalance", "status": "running"}]), \
                mock.patch.object(ROLLOUT, "start") as start:
            ROLLOUT.tick()
            start.assert_not_called()
        with mock.patch.object(ROLLOUT, "due", return_value=True), \
                mock.patch.object(ROLLOUT.OPS, "stored", return_value=[{"kind": "container-rebalance", "status": "succeeded"}]), \
                mock.patch.object(ROLLOUT, "start") as start:
            ROLLOUT.tick(now=time.time() + ROLLOUT.WINDOW_RETRY)   # its next look
            start.assert_called_once()

    @own_history
    def test_rollout_leaves_a_host_in_maintenance_alone(self):
        # A person declared it: nobody wants a reboot in the middle of a drive swap (#535).
        HISTORY.maintenance_declare("node-2", "Drive swap", "op-9", 9_999_999_999, cordoned_before=False, node_uid="u")
        ROLLOUT.start(now=1000)
        done = self.run_until_done(on_step=self.finish_restarts)
        row = next(r for r in done["results"] if r["node"] == "node-2")
        self.assertEqual((False, "in maintenance, so left alone"), (row["ok"], row["note"]))
        self.assertNotIn("node-2", self.restarts)
        self.assertNotIn("node-2", [name for name, _ in self.cordons])
        self.assertTrue(any(r["node"] == "node-3" and r["ok"] for r in done["results"]), "the others carry on")

    def declared_on_node_2(self):
        self.hosts = Hosts({"node-1": facts(["curl"]), "node-2": facts(["linux-image-6.8"]), "node-3": facts()})
        self.bind()

    def declare_node_2(self):
        if not HISTORY.declared_for("node-2"):
            HISTORY.maintenance_declare("node-2", "Drive swap", "op-9", 9_999_999_999, cordoned_before=False, node_uid="u")

    @own_history
    def test_a_host_declared_before_its_restart_is_not_restarted_or_uncordoned(self):
        self.declared_on_node_2()
        ROLLOUT.start(now=1000)

        def when_it_reached_it():
            rollout = ROLLOUT._load().get("rollout") or {}
            if (rollout.get("node") or {}).get("name") == "node-2" and rollout.get("phase") == "restart":
                self.declare_node_2()
            self.finish_restarts()
        done = self.run_until_done(on_step=when_it_reached_it)
        row = next(r for r in done["results"] if r["node"] == "node-2")
        self.assertEqual([], [n for n in self.restarts if n == "node-2"])
        self.assertNotIn(("node-2", False), self.cordons)
        self.assertEqual("in maintenance, so not restarted", row["note"], "it may have installed nothing")
        self.assertTrue(row["restart_needed"])

    @own_history
    def test_a_host_declared_during_its_restart_keeps_the_cordon(self):
        self.declared_on_node_2()
        ROLLOUT.start(now=1000)

        def during():
            rollout = ROLLOUT._load().get("rollout") or {}
            if (rollout.get("node") or {}).get("name") == "node-2" and rollout.get("phase") == "restarting":
                self.declare_node_2()
                self.finish_restarts()
        done = self.run_until_done(on_step=during)
        self.assertIn("node-2", self.restarts)
        self.assertNotIn(("node-2", False), self.cordons, "the maintenance's cordon stays")
        self.assertEqual("succeeded", done["status"])

    def spoil_history(self):
        with open(HISTORY._path(), "w", encoding="utf-8") as handle:
            handle.write("{not json")

    def tick_past_the_error_limit(self, start=1000):
        for at in range(start, start + ROLLOUT.ERROR_LIMIT + 2 * ROLLOUT.ERROR_GAP, ROLLOUT.ERROR_GAP // 2):
            ROLLOUT.tick(now=at)
            if ROLLOUT._load()["rollout"].get("status") != "running":
                break
        return ROLLOUT._load()["rollout"]

    @own_history
    def test_history_that_cannot_be_read_waits_before_a_host_and_goes_on_once_it_can(self):
        self.declared_on_node_2()
        ROLLOUT.start(now=1000)
        self.spoil_history()
        for _ in range(4):
            ROLLOUT.tick(now=1000)
        rollout = ROLLOUT._load()["rollout"]
        self.assertEqual(("next", 0, []), (rollout["phase"], rollout["index"], rollout["results"]), "it doesn't assume")
        self.assertIn("could not be read", rollout["message"])
        os.remove(HISTORY._path())
        ROLLOUT.tick(now=1060)
        self.assertNotEqual("next", ROLLOUT._load()["rollout"]["phase"], "and goes on once it can")

    @own_history
    def test_history_that_stays_unreadable_ends_the_rollout_and_lets_go_of_the_holds(self):
        self.declared_on_node_2()
        ROLLOUT.start(now=1000)
        self.spoil_history()
        rollout = self.tick_past_the_error_limit()
        self.assertNotEqual("running", rollout.get("status"), "not for ever")
        self.assertTrue(rollout.get("failed"))
        self.assertIn("could not be read", rollout["results"][0]["note"])
        self.assertEqual([], self.restarts)
        held = {name for name, on in self.hosts.holds if on}
        self.assertTrue(held)
        self.assertEqual(held, {name for name, on in self.hosts.holds if not on}, "automatic updates are let go")

    def to_restart_on_node_2(self):
        self.declared_on_node_2()
        ROLLOUT.start(now=1000)
        for _ in range(30):
            ROLLOUT.tick(now=1000)
            rollout = ROLLOUT._load()["rollout"]
            if (rollout.get("node") or {}).get("name") == "node-2" and rollout.get("phase") == "restart":
                return
        self.fail("it never reached node-2's restart")

    @own_history
    def test_history_that_stays_unreadable_at_a_restart_ends_it_with_the_host_cordoned(self):
        self.to_restart_on_node_2()
        self.spoil_history()
        ROLLOUT.tick(now=1000)
        self.assertEqual("restart", ROLLOUT._load()["rollout"]["phase"], "a wait first")
        rollout = self.tick_past_the_error_limit()
        self.assertNotEqual("running", rollout.get("status"))
        self.assertEqual([], self.restarts)
        self.assertNotIn(("node-2", False), self.cordons)
        self.assertIn("left cordoned", next(r for r in rollout["results"] if r["node"] == "node-2")["note"])

    @own_history
    def test_stop_does_not_wait_longer_than_the_error_limit(self):
        self.to_restart_on_node_2()
        self.spoil_history()
        state = ROLLOUT._load()
        state["rollout"]["stop"] = True
        ROLLOUT._save(state)
        self.assertNotEqual("running", self.tick_past_the_error_limit().get("status"))

    @own_history
    def test_a_cordon_it_cannot_tell_about_stays_after_the_restart(self):
        self.declared_on_node_2()
        ROLLOUT.start(now=1000)
        for _ in range(30):
            ROLLOUT.tick(now=1000)
            rollout = ROLLOUT._load()["rollout"]
            if (rollout.get("node") or {}).get("name") == "node-2" and rollout.get("phase") == "restarting":
                break
        self.assertEqual("restarting", rollout["phase"])
        with open(HISTORY._path(), "w", encoding="utf-8") as handle:
            handle.write("{not json")
        self.finish_restarts()
        ROLLOUT.tick(now=1000)
        self.assertEqual("node-2", ROLLOUT._load()["rollout"]["results"][0]["node"], "the restart finished")
        self.assertNotIn(("node-2", False), self.cordons, "and an unread history is not a no")

    def test_hosts_are_updated_one_at_a_time_with_its_own_host_last(self):
        rollout = ROLLOUT.start(now=1000)
        self.assertEqual(["node-2", "node-3", "node-1"], rollout["nodes"], "the leader's host goes last")
        done = self.run_until_done(on_step=self.finish_restarts)
        self.assertEqual("succeeded", done["status"])
        self.assertEqual(["node-2", "node-1"], self.hosts.began, "an up-to-date host installs nothing")
        self.assertEqual(["node-1"], self.restarts, "only a host whose update asks for it restarts")
        self.assertIn(("node-1", False), self.cordons, "uncordoned once back")
        notes = {r["node"]: r["note"] for r in done["results"]}
        self.assertEqual(("updates installed", "up to date", "updates installed and restarted"),
                         (notes["node-2"], notes["node-3"], notes["node-1"]))

    def test_a_restart_a_person_cancelled_is_not_tried_again(self):
        # Cancel before power is sent (#1736) ends the job cancelled with "Nothing was sent",
        # which on its own reads as Homestead drained off its host mid-way.
        ROLLOUT.start(now=1000)
        for _ in range(30):
            ROLLOUT.tick(now=1000)
            rollout = ROLLOUT._load()["rollout"]
            if (rollout.get("node") or {}).get("name") == "node-1" and rollout.get("phase") == "restarting":
                break
        self.assertEqual("restarting", rollout["phase"])
        self.ops[rollout["node"]["op"]].update(status="cancelled", message=(
            "Cancelled. Nothing was sent. The host was uncordoned, because this job had cordoned it."))
        done = self.run_until_done()
        self.assertEqual(["node-1"], self.restarts, "not restarted again")
        result = next(r for r in done["results"] if r["node"] == "node-1")
        self.assertTrue(result["ok"])
        self.assertTrue(result["restart_needed"])
        self.assertIn("the restart was not done: Cancelled. Nothing was sent", result["note"])
        self.assertIn(("node-1", False), self.cordons, "the rollout's own cordon comes off")

    def test_a_restart_cancelled_while_the_rollout_waits_for_it_is_not_tried_again(self):
        # The usual way: the rollout's own restart runs in its tick, and a cancel during its
        # drain comes back from it as rollout_reboot's "Cancelled. Nothing was sent" (#1736).
        self.refuse["node-1"] = "Cancelled. Nothing was sent"
        ROLLOUT.start(now=1000)
        done = self.run_until_done(on_step=self.finish_restarts)
        self.assertEqual(1, [name for name, _ in self.allowed].count("node-1"), "asked to restart once, not again")
        self.assertNotIn("node-1", self.restarts)
        result = next(r for r in done["results"] if r["node"] == "node-1")
        self.assertTrue(result["ok"])
        self.assertTrue(result["restart_needed"])
        self.assertIn("the restart was not done: Cancelled. Nothing was sent", result["note"])
        self.assertIn(("node-1", False), self.cordons, "the rollout's own cordon comes off")

    def test_each_host_is_let_go_of_once_its_updates_are_installed(self):
        ROLLOUT.start(now=1000)
        done = self.run_until_done(on_step=self.finish_restarts)
        self.assertEqual("succeeded", done["status"])
        self.assertEqual(["node-2", "node-1"], self.hosts.began)
        self.assertEqual(set(), self.hosts.held, "no host is left held for another change")

    def test_a_host_the_review_will_not_restart_keeps_its_updates_and_the_rollout_goes_on(self):
        self.refuse["node-1"] = "Running VMs are on this host; migrate or stop them and review again"
        self.bind(own="node-3")
        done = self.run_until_done() if ROLLOUT.start(now=1000) else None
        self.assertEqual("succeeded", done["status"])
        self.assertIn("needing a restart: node-1", done["message"])
        self.assertIn("needing a restart: node-1 (Running VMs are on this host", done["message"], "the job says why, naming the host once")
        self.assertEqual({"node-1", "node-2"}, set(self.hosts.began))

    def test_a_host_waits_for_copies_still_rebuilding_then_restarts(self):
        self.refuse["node-1"] = rebuilding("apps/uploads (40%)")
        self.bind(own="node-3")
        ROLLOUT.start(now=1000)
        clock, waited = 1000, False
        for _ in range(80):
            clock += 30
            ROLLOUT.tick(now=clock)
            rollout = ROLLOUT._load().get("rollout") or {}
            if rollout.get("message", "").startswith("Restarting node-1 waits for copies to finish rebuilding: apps/uploads (40%). "):
                self.assertIn("of 240 minutes elapsed", rollout["message"])
                self.assertIn("stay online and need a manual restart", rollout["message"])
                waited = True
                self.refuse.pop("node-1", None)        # the copies are whole again
            self.finish_restarts()
            if rollout.get("status") != "running":
                break
        self.assertTrue(waited, "it waited for the copies")
        self.assertIn("node-1", self.restarts, "and then restarted the host")
        self.assertNotIn("needing a restart", rollout["message"])

    def test_a_rebuild_is_waited_for_past_15_minutes_up_to_its_own_limit(self):
        self.refuse["node-1"] = rebuilding("apps/uploads (10%)")
        self.bind(own="node-3")
        ROLLOUT.start(now=1000)
        clock = self.tick_for(ROLLOUT.COPIES_WAIT / 60 + 30, 1000)
        rollout = ROLLOUT._load()["rollout"]
        self.assertEqual(("running", "restart"), (rollout["status"], rollout["phase"]), "a rebuild is no 15-minute wait")
        self.assertIn("finish rebuilding", rollout["message"])
        self.tick_for(ROLLOUT.REBUILD_WAIT / 60, clock)
        done = ROLLOUT._load()["rollout"]
        self.assertIn("needing a restart: node-1", done["message"], "a rebuild that never ends is left for a person")
        self.assertNotIn("node-1", self.restarts)

    def test_the_one_copy_question_skips_the_restart_at_once_and_the_run_goes_on(self):
        # The issue's case at night: nothing rebuilding, every volume healthy on two hosts.
        self.hosts.facts["node-2"] = facts(["linux-image-6.8"])
        self.refuse["node-2"] = one_copy_left("apps/uploads", "data/db-dumps")
        messages = []
        ROLLOUT.start("schedule", now=1000)
        done = self.run_until_done(on_step=lambda: (messages.append(ROLLOUT._load()["rollout"].get("message", "")), self.finish_restarts()))
        self.assertFalse([m for m in messages if "wait" in m], "no wait: nothing can change by waiting")
        rows = {r["node"]: r for r in done["results"]}
        self.assertEqual(["apps/uploads", "data/db-dumps"], rows["node-2"]["one_copy"])
        self.assertTrue(rows["node-2"]["restart_needed"])
        self.assertEqual("updates installed, but not restarted: restarting it leaves 2 volumes on one healthy copy until it is "
                         "back (apps/uploads, data/db-dumps)", rows["node-2"]["note"])
        self.assertEqual(["node-1"], self.restarts, "the other hosts carry on, and restart")
        self.assertIn("node-3", rows)
        self.assertIn("node-2 needs a restart: allow one-copy restarts under Settings on the OS updates card, "
                      "or restart it from Host actions", done["message"])
        self.assertNotIn("only healthy copy", done["message"])

    def test_with_the_setting_on_the_restart_is_allowed(self):
        self.hosts.facts["node-2"] = facts(["linux-image-6.8"])
        self.refuse["node-2"] = one_copy_left("apps/uploads")
        ROLLOUT.save_settings({"one_copy": True})
        ROLLOUT.start("schedule", now=1000)
        done = self.run_until_done(on_step=self.finish_restarts)
        self.assertEqual(["node-2", "node-1"], self.restarts)
        self.assertEqual({("node-2", True), ("node-1", True)}, set(self.allowed))
        self.assertNotIn("needs a restart", done["message"])

    def test_allowed_this_time_is_for_the_hosts_named_and_this_run_only(self):
        self.hosts.facts["node-2"] = facts(["linux-image-6.8"])
        self.hosts.facts["node-3"] = facts(["linux-image-6.8"])
        for name in ("node-2", "node-3"):
            self.refuse[name] = one_copy_left("apps/uploads")
        ROLLOUT.start("asked-hosts", only=["node-2", "node-3"], now=1000, one_copy_once=["node-2", "node-9"])
        self.assertEqual(["node-2"], ROLLOUT._load()["rollout"]["one_copy_once"], "only hosts of this run")
        done = self.run_until_done(on_step=self.finish_restarts)
        self.assertEqual(["node-2"], self.restarts)
        self.assertEqual({"node-3"}, {r["node"] for r in done["results"] if "one_copy" in r})
        self.assertFalse(ROLLOUT.settings()["one_copy"], "the setting is left as it was")
        self.hosts.facts["node-2"] = facts(reboot=True)
        self.refuse.pop("node-3")
        again = (ROLLOUT.start("asked-hosts", only=["node-2"], now=2000), self.run_until_done(on_step=self.finish_restarts))[1]
        self.assertEqual(["node-2"], self.restarts, "a later run asks again")
        self.assertIn("node-2 needs a restart", again["message"])

    def test_an_old_saved_single_copy_reads_as_the_new_setting(self):
        # Saved before #1696, "even the only copy" on: one-copy restarts are allowed.
        ROLLOUT._save({"settings": {"single_copy": True, "reboot": "when-needed"}})
        self.assertTrue(ROLLOUT.settings()["one_copy"])
        self.assertTrue(ROLLOUT.settings()["host_data"], "it allowed data on the host too: nobody loses a restart")
        self.assertNotIn("single_copy", ROLLOUT.settings())
        self.hosts.facts["node-2"] = facts(["linux-image-6.8"])
        self.refuse["node-2"] = one_copy_left("apps/uploads")
        ROLLOUT.start(now=1000)
        self.run_until_done(on_step=self.finish_restarts)
        self.assertIn(("node-2", True), self.allowed)
        self.assertIn(("node-2", True), self.host_data_allowed)
        self.assertEqual(["node-2", "node-1"], self.restarts)
        ROLLOUT._save({"settings": {"single_copy": False}})
        self.assertFalse(ROLLOUT.settings()["one_copy"])
        self.assertFalse(ROLLOUT.settings()["host_data"])

    def test_the_host_data_setting_is_off_by_default_and_saved_on_its_own(self):
        self.assertFalse(ROLLOUT.settings()["host_data"])
        saved = ROLLOUT.save_settings({"one_copy": False, "host_data": True})
        self.assertEqual((False, True), (saved["one_copy"], saved["host_data"]))
        self.hosts.facts["node-2"] = facts(["linux-image-6.8"])
        ROLLOUT.start(now=1000)
        self.run_until_done(on_step=self.finish_restarts)
        self.assertIn(("node-2", True), self.host_data_allowed, "the run passes it to each restart")

    def test_an_older_page_saving_single_copy_saves_the_new_setting(self):
        self.assertTrue(ROLLOUT.save_settings({"single_copy": True})["one_copy"])
        self.assertTrue(ROLLOUT.settings()["host_data"], "it stood for both")
        self.assertNotIn("single_copy", ROLLOUT._load()["settings"], "kept under its new name only")
        self.assertFalse(ROLLOUT.save_settings({"one_copy": False, "single_copy": True})["one_copy"], "the new name wins")

    def test_a_busy_api_server_is_waited_out_not_taken_as_a_refusal(self):
        # Right after a host rejoins, the API server can answer 429 for a while.
        busy = urllib.error.HTTPError("/api/v1/nodes/node-1", 429, "Too Many Requests", {}, None)
        self.bind(own="node-3")
        calls = []
        original = ROLLOUT.reboot
        def reboot(name, *allow):
            calls.append(name)
            if len(calls) < 3:
                raise busy
            return original(name, *allow)
        ROLLOUT.reboot = reboot
        ROLLOUT.start(now=1000)
        clock = 1000
        for _ in range(80):
            clock += 30
            ROLLOUT.tick(now=clock)
            self.finish_restarts()
            rollout = ROLLOUT._load().get("rollout") or {}
            if rollout.get("status") != "running":
                break
        self.assertEqual(["node-1"], self.restarts, "restarted once the API server answered")
        self.assertNotIn("needing a restart", rollout["message"])

    def tick_for(self, minutes, clock, every=30):
        end = clock + minutes * 60
        while clock < end and (ROLLOUT._load().get("rollout") or {}).get("status") == "running":
            clock += every
            ROLLOUT.tick(now=clock)
            self.finish_restarts()
        return clock

    def test_a_host_that_stops_answering_ends_the_rollout_and_lets_go_of_the_holds(self):
        # node-2 (first: the leader's node-1 goes last) goes away while its
        # updates install: every look at it fails.
        original = self.hosts.upgrade_state
        self.hosts.upgrade_state = lambda name: (_ for _ in ()).throw(OSError("node-2 is not answering")) \
            if name == "node-2" else original(name)
        ROLLOUT.start(now=1000)
        # Installing, it is given its install time (INSTALL_LIMIT), as a host-os job is.
        clock = self.tick_for(ROLLOUT.INSTALL_LIMIT / 60 - 2, 1000)
        rollout = ROLLOUT._load()["rollout"]
        self.assertEqual("running", rollout["status"], "errors are waited out for a while")
        self.assertIn("not answering", rollout["message"])
        self.tick_for(4, clock)
        rollout = ROLLOUT._load()["rollout"]
        self.assertEqual("failed", rollout["status"])
        self.assertIn("node-2", rollout["message"])
        self.assertIn("not answering", rollout["message"], "the last error is kept")
        held = {name for name, on in self.hosts.holds if on}
        self.assertTrue(held)
        self.assertEqual(held - {"node-2"}, {name for name, on in self.hosts.holds if not on},
                         "every other host's automatic updates are let go of; node-2's install may still run (#1540)")
        self.assertIn("node-2", self.hosts.held, "the install may still run there: its own hold lapses by itself")
        self.assertEqual(["node-2"], self.hosts.began, "no other host was started")
        with self.assertRaisesRegex(ValueError, "node-2 may still be installing"):
            ROLLOUT.start(now=clock + 600)
        ROLLOUT.start(now=clock + 600, only=["node-1", "node-3"])   # a new rollout of the others is no longer refused

    def test_a_host_whose_check_keeps_failing_ends_the_rollout_after_30_min(self):
        original = self.hosts.read
        self.hosts.read = lambda name, refresh=False: (_ for _ in ()).throw(OSError("node-2 is not answering")) \
            if name == "node-2" else original(name, refresh)
        ROLLOUT.start(now=1000)
        clock = self.tick_for(ROLLOUT.ERROR_LIMIT / 60 - 2, 1000)
        self.assertEqual("running", ROLLOUT._load()["rollout"]["status"])
        clock = self.tick_for(4, clock)
        self.assertEqual("failed", ROLLOUT._load()["rollout"]["status"])
        self.assertEqual([], self.hosts.began)

    def test_a_gap_in_ticks_starts_the_count_again(self):
        original = self.hosts.read
        self.hosts.read = lambda name, refresh=False: (_ for _ in ()).throw(OSError("busy")) \
            if name == "node-2" else original(name, refresh)
        ROLLOUT.start(now=1000)
        clock = self.tick_for(5, 1000)
        clock = self.tick_for(ROLLOUT.ERROR_LIMIT / 60 - 2, clock + 3600)   # Homestead was down an hour
        self.assertEqual("running", ROLLOUT._load()["rollout"]["status"])

    def test_errors_that_clear_start_the_count_again(self):
        self.bind(own="node-3")
        broken = {"on": True}
        original = self.hosts.read
        self.hosts.read = lambda name, refresh=False: (_ for _ in ()).throw(OSError("busy")) \
            if broken["on"] else original(name, refresh)
        ROLLOUT.start(now=1000)
        clock = self.tick_for(ROLLOUT.ERROR_LIMIT / 60 - 5, 1000)
        broken["on"] = False
        clock = self.tick_for(0.5, clock)                     # one round: node-1 moves on
        broken["on"] = True
        clock = self.tick_for(ROLLOUT.ERROR_LIMIT / 60 - 5, clock)
        self.assertEqual("running", ROLLOUT._load()["rollout"]["status"])
        broken["on"] = False
        self.assertEqual("succeeded", self.tick_for(30, clock) and ROLLOUT._load()["rollout"]["status"])

    def test_a_restart_a_drained_leader_left_running_is_taken_up_not_asked_again(self):
        # The leader ran node-1's drain and was itself drained off; the job it
        # started carries on elsewhere. The new leader adopts it.
        self.bind(own="node-3")
        self.ops["op-left"] = {"id": "op-left", "status": "running"}
        ROLLOUT.power_job = lambda name, since: "op-left" if name == "node-1" else ""
        ROLLOUT.start(now=1000)
        done = self.run_until_done(on_step=self.finish_restarts)
        self.assertEqual([], self.restarts, "no second restart was asked for")
        self.assertIn("updates installed and restarted", {r["node"]: r["note"] for r in done["results"]}["node-1"])

    def test_a_host_still_missing_copies_after_the_wait_is_left_for_someone(self):
        self.refuse["node-1"] = refusal("copies-missing", ["apps/uploads"], may_clear=True)
        self.bind(own="node-3")
        ROLLOUT.start(now=1000)
        clock, said = 1000, []
        for _ in range(200):
            clock += 30
            ROLLOUT.tick(now=clock)
            self.finish_restarts()
            rollout = ROLLOUT._load().get("rollout") or {}
            if rollout.get("status") != "running":
                break
            said.append(rollout.get("message", ""))
        waits = [m for m in said if m.startswith("Restarting node-1 waits up to 15 minutes for Longhorn to rebuild copies of apps/uploads. ")]
        self.assertTrue(waits, said[:12])
        self.assertTrue(all(m.endswith(" minutes elapsed. If it is still held up then, node-1 will stay online and need a manual restart.")
                            for m in waits), waits[:3])
        self.assertTrue(any(" 5 of 15 minutes elapsed." in m for m in waits) or any(" 10 of 15 minutes elapsed." in m for m in waits), waits[:12])
        self.assertIn("needing a restart: node-1", rollout["message"])
        self.assertNotIn("node-1", self.restarts)

    def test_a_host_cordoned_before_stays_cordoned(self):
        self.nodes["node-1"] = node("node-1", cordoned=True)
        self.bind(own="node-3")
        ROLLOUT.start(now=1000)
        self.run_until_done(on_step=self.finish_restarts)
        self.assertEqual(["node-1"], self.restarts)
        self.assertNotIn(("node-1", False), self.cordons)

    def test_an_unconfirmed_launch_is_read_only_by_its_own_id(self):
        def begin(name, facts=None, ref=None):
            self.hosts.began.append(name)
            ref.update(lease=f"lease-{name}", run="run-1", unconfirmed=60)
            self.hosts.held.add(name)
        self.hosts.upgrade_begin = begin
        ROLLOUT.start(now=1000)
        self.run_until_done(on_step=self.finish_restarts)
        asked = {run for name, run in self.hosts.asked_run}
        self.assertEqual({"run-1"}, asked, "every unconfirmed launch's result must carry its own id")

    def test_an_unconfirmed_launch_does_not_show_an_old_log_line_as_progress(self):
        def begin(name, facts=None, ref=None):
            self.hosts.began.append(name)
            ref.update(lease=f"lease-{name}", run="run-1", unconfirmed=60)
            self.hosts.held.add(name)
        self.hosts.upgrade_begin = begin
        self.hosts.upgrade_state = lambda name, run=None: {"running": True, "code": None, "active": False,
                                                           "last": "Setting up curl (an earlier install)"}
        ROLLOUT.start(now=1000)
        for _ in range(6):
            ROLLOUT.tick(now=1000)
        message = (ROLLOUT._load().get("rollout") or {}).get("message", "")
        self.assertNotIn("an earlier install", message)
        self.assertIn("needs attention", message)
        self.assertIn("cannot tell whether", message)

    def test_managed_upgrade_reports_the_active_host_stage_without_a_fake_percentage(self):
        rollout = dict(id="run", nodes=["host"], move={"move_id":"parent"}, phase="installing",
                       message="Installing kernel updates on host.", output=["host said installing modules"])
        item = {"ref":{"rollout":"run"}}
        with mock.patch.object(ROLLOUT, "_load", return_value={"rollout":rollout}):
            self.assertEqual(("running", 0, rollout["message"]), self.resolve(item))
            self.assertEqual("Installing", item["upgrade_stage"])
            self.assertTrue(item["history"][0]["output"])
            rollout.update(phase="restarting", message="Draining and restarting host")
            self.assertEqual(("running", 0, rollout["message"]), self.resolve(item))
            self.assertEqual("Restarting", item["upgrade_stage"])

    def test_a_hosts_install_output_goes_to_the_jobs_log_not_its_message(self):
        self.hosts.upgrade_state = lambda name, run=None: {"running": True, "code": None, "active": True,
                                                           "last": "Setting up curl (8.5.0)"}
        ROLLOUT.start(now=1000)
        for _ in range(6):
            ROLLOUT.tick(now=1000)
        rollout = ROLLOUT._load().get("rollout") or {}
        item = {"ref": {"rollout": rollout["id"]}}
        for _ in range(3):
            status, _, message = self.resolve(item)
        name = rollout["node"]["name"]
        self.assertEqual(("running", f"Installing updates on {name}. Its latest output is in the job's Log, under Jobs."),
                         (status, message))
        self.assertEqual([f"{name} said Setting up curl (8.5.0)"],
                         [step["m"] for step in item["history"] if step.get("output")], "once, however often it is asked")

    def test_updates_that_did_not_start_say_so_and_the_hosts_lines_go_to_the_jobs_log(self):
        self.enterContext(mock.patch.object(HOST_OS.VALIDATED, "DATA_DIR", self.data))
        self.enterContext(mock.patch.object(HOST_OS.VALIDATED, "DATA_DIR", self.data))
        class Host:   # the host helper, as homestead_host_os runs it: the launch printed an error, not STARTED
            def hold(self, node, what, seconds=60, holder=""):
                return "lease/1"

            def let_go(self, node, holder):
                pass

            def run(self, node, script, timeout=60, change="", holder=""):
                return "", "E: Could not get lock"

        def begin(name, facts=None, ref=None):   # what the real launch raises
            keep_bound(self, HOST_OS)
            HOST_OS.bind(lambda path: {"items": []}, Host(), lambda force=False: {"distribution": "k3s"}, self.data)
            HOST_OS.upgrade_begin(name, {"package_manager": "apt", "updates": [{"name": "curl", "security": False}],
                                         "security": 0}, {})
        self.hosts.upgrade_begin = begin
        ROLLOUT.start(now=1000)
        for _ in range(6):
            ROLLOUT.tick(now=1000)
        rollout = ROLLOUT._load().get("rollout") or {}
        item = {"ref": {"rollout": rollout["id"]}}
        _, _, message = self.resolve(item)
        name = rollout["node"]["name"]
        self.assertIn(f"The updates on {name} did not start, because the host did not confirm the launch. The host's output is in the job's Log", message)
        self.assertNotIn("Could not get lock", message)
        self.assertEqual([f"{name} said E: Could not get lock"],
                         [step["m"] for step in item["history"] if step.get("output")])

    def test_a_failed_install_stops_before_the_next_host(self):
        self.hosts.codes["node-2"] = "100"
        ROLLOUT.start(now=1000)
        done = self.run_until_done()
        self.assertEqual("failed", done["status"])
        self.assertEqual(["node-2"], self.hosts.began, "nothing after the host that failed")
        self.assertIn("code 100", done["message"])

    def test_a_restart_cut_off_before_power_was_sent_is_tried_once_more(self):
        self.bind(own="node-3")
        ROLLOUT.start(now=1000)

        def interrupt_first():
            ops = list(self.ops.values())
            if len(ops) == 1:
                ops[0].update(status="failed", message="Maintenance stopped before power was sent; inspect the host")
            elif len(ops) == 2:
                ops[1]["status"] = "succeeded"
        done = self.run_until_done(on_step=interrupt_first)
        self.assertEqual(["node-1", "node-1"], self.restarts)
        self.assertEqual("succeeded", done["status"])

    def test_ubuntus_own_updates_are_held_off_while_it_runs_and_let_go_after(self):
        ROLLOUT.start(now=1000)
        self.run_until_done(on_step=self.finish_restarts)
        held = {name for name, on in self.hosts.holds if on}
        released = {name for name, on in self.hosts.holds if not on}
        self.assertEqual({"node-1", "node-2", "node-3"}, held)
        self.assertEqual({"node-1", "node-2", "node-3"}, released)

    def test_when_homestead_manages_updates_the_hold_stays(self):
        ROLLOUT.save_settings({"manage": "homestead"})
        ROLLOUT.tick(now=1000)
        self.assertEqual({("node-1", True), ("node-2", True), ("node-3", True)}, set(self.hosts.holds))
        ROLLOUT.save_settings({"manage": "ubuntu"})
        ROLLOUT.tick(now=1000)
        self.assertIn(("node-2", False), self.hosts.holds)

    def test_only_one_rollout_at_a_time_and_harvester_is_left_alone(self):
        ROLLOUT.start(now=1000)
        with self.assertRaisesRegex(ValueError, "already running"):
            ROLLOUT.start(now=1000)
        ROLLOUT.bind(lambda path: {"items": []}, lambda force=False: {"harvester": True, "distribution": "rke2"},
                     self.hosts, None, None, None, lambda: "", self.data)
        with self.assertRaisesRegex(ValueError, "Harvester"):
            ROLLOUT.start(now=1000)

    def test_stopping_finishes_the_host_in_hand_first(self):
        ROLLOUT.start(now=1000)
        ROLLOUT.tick(now=1000)          # hold, then node-2 checked and installing
        ROLLOUT.stop()
        done = self.run_until_done(on_step=self.finish_restarts)
        self.assertEqual("stopped", done["status"])
        self.assertEqual(["node-2"], [r["node"] for r in done["results"]])


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        keep_bound(self, ROLLOUT)
        self.data = tempfile.mkdtemp()
        ROLLOUT.bind(None, None, None, None, None, None, lambda: "", self.data)

    def at(self, text):
        return datetime.datetime.fromisoformat(text).replace(tzinfo=datetime.timezone.utc).timestamp()

    def test_the_window_opens_on_its_day_and_hour_in_its_own_clock_once(self):
        ROLLOUT.save_settings({"schedule": {"enabled": True, "days": ["sun"], "hour": 3, "offset_min": 60}})
        state = ROLLOUT._load()
        # 2026-10-04 is a Sunday: 02:30 UTC is 03:30 at UTC+1.
        self.assertTrue(ROLLOUT.due(state, self.at("2026-10-04T02:30:00")))
        self.assertFalse(ROLLOUT.due(state, self.at("2026-10-04T03:30:00")), "04:30 there")
        self.assertFalse(ROLLOUT.due(state, self.at("2026-10-05T02:30:00")), "a Monday")
        state["last_scheduled"] = self.at("2026-10-04T02:05:00")
        self.assertFalse(ROLLOUT.due(state, self.at("2026-10-04T02:40:00")), "once per window")

    def test_settings_are_checked(self):
        for bad, words in (({"schedule": {"enabled": True, "days": []}}, "at least one day"),
                           ({"schedule": {"hour": 24}}, "0 to 23"), ({"reboot": "always"}, "when-needed"),
                           ({"manage": "nobody"}, "homestead or ubuntu")):
            with self.subTest(words=words), self.assertRaisesRegex(ValueError, words):
                ROLLOUT.save_settings(bad)
        self.assertEqual("ubuntu", ROLLOUT.settings()["manage"], "the defaults leave Ubuntu's own updates alone")


if __name__ == "__main__":
    unittest.main()
