"""Scheduling and security boundaries, with no access to a host or package manager."""
import datetime
import json
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_automatic_updates as AUTO
import homestead_os_package_policy as PACKAGES
import homestead_os_rollout as OS

WINDOW = {"days": [0], "start": "23:30", "duration_minutes": 120}
NOW = datetime.datetime(2026, 12, 15, 0, 15, tzinfo=datetime.timezone.utc).timestamp()


class Schedule(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(OS, "DATA_DIR", self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(patch.object(AUTO, "window_settings", return_value=WINDOW))
        self.enterContext(patch.object(OS.VALIDATED, "strategy", return_value="validated"))
        self.enterContext(patch.object(OS.OPS, "stored", return_value=[]))
        self.enterContext(patch.object(OS, "_alert"))
        self.enterContext(patch.object(AUTO.time, "time", return_value=NOW))
        self.enterContext(patch.object(OS, "_busy_cluster", return_value=""))
        self.security = self.enterContext(patch.object(AUTO, "security_hosts", return_value=[]))
        self.cluster = self.enterContext(patch.object(AUTO, "start_cluster", return_value="Tested"))
        self.body = dict(security=True, cluster=True, maintenance=WINDOW, confirm=True, soak_h=24, revision="")

    def test_disabled_by_default_and_approval_is_strict(self):
        AUTO.tick()
        self.security.assert_not_called()
        self.cluster.assert_not_called()
        for change in (dict(confirm=False), dict(cluster="true"), dict(soak_h=0), dict(maintenance={}), dict(downtime=True)):
            with self.assertRaises(ValueError):
                AUTO.save(self.body | change)
        self.assertEqual("admin", OS.ROUTES[("POST", "/api/os-updates/automatic")][0])
        AUTO.save(self.body)
        with self.assertRaisesRegex(ValueError, "Refresh"):
            AUTO.save(self.body)
        with self.assertRaisesRegex(ValueError, "weekly"):
            OS.save_settings(dict(schedule=dict(enabled=True, days=["sun"])))

    def test_shared_cross_midnight_window_once_and_in_order(self):
        AUTO.save(self.body)
        AUTO.tick(NOW - 3600)
        self.security.assert_not_called()
        AUTO.tick()
        self.security.assert_called_once()
        self.cluster.assert_not_called()
        AUTO.tick()
        AUTO.tick()
        AUTO.tick(NOW + 4500)
        self.cluster.assert_called_once()
        self.security.assert_called_once()
        AUTO.tick(NOW + 7 * AUTO.DAY)
        self.assertEqual(2, self.security.call_count)

    def test_choose_either_and_never_overlap_an_active_job(self):
        schedule = AUTO.save(self.body | dict(security=False))
        with patch.object(OS.OPS, "stored", return_value=[dict(kind="os-rollout", status="running")]):
            AUTO.tick()
        self.cluster.assert_not_called()
        AUTO.tick()
        self.cluster.assert_called_once()
        self.security.assert_not_called()
        AUTO.save(self.body | dict(cluster=False, revision=schedule["revision"]))
        AUTO.tick()
        self.security.assert_called_once()
        self.cluster.assert_called_once()

    def test_stopped_or_reconfigured_before_dispatch(self):
        saved = AUTO.save(self.body)
        self.security.return_value = ["one"]
        with patch.object(OS, "start") as start:
            AUTO.tick()
            start.assert_called_once_with("security", only=["one"], restart="when-needed", automatic=saved["revision"])
        AUTO.save(self.body | dict(security=False, cluster=False, revision=saved["revision"]))
        with self.assertRaisesRegex(ValueError, "settings changed"):
            AUTO.require_window("security", saved["revision"])

    def test_closed_window_does_not_interrupt_monitoring_or_start_another_install(self):
        saved = AUTO.save(self.body)
        run = dict(automatic=saved["revision"], phase="canary", index=1, status="running", canary="one",
                   nodes=["one", "two"], results=[dict(node="one", ok=True)], soak={"name":"one", "since":NOW})
        state = OS._load() | {"rollout": run}
        with patch.object(OS.CANARY, "watch", return_value=("go", "ok")):
            self.assertTrue(OS.step(state, NOW + 6000))
        self.assertFalse(OS.step(state, NOW + 6000))
        self.assertEqual(AUTO.WAIT, run["message"])
        self.assertEqual("next", run["phase"])

    def test_checks_required_after_each_host(self):
        saved = AUTO.save(self.body)
        run = dict(automatic=saved["revision"], phase="installing", index=0, status="running",
                   nodes=["one", "two"], results=[], node={"name":"one", "updates":2})
        state = OS._load() | {"rollout": run}
        OS._result(run, True, "installed")
        with patch.object(OS.CANARY, "watch", return_value=("wait", "repairing")):
            self.assertFalse(OS.step(state, NOW))
        self.assertEqual("repairing", run["message"])
        with patch.object(OS.CANARY, "watch", return_value=("stop", "unhealthy")):
            OS.step(state, NOW)
        self.assertEqual("failed", run["status"])
        self.assertIn("unhealthy", run["message"])

    def test_failure_cannot_grant_unattended_consent(self):
        AUTO.save(self.body)
        self.security.side_effect = ValueError("Check the pending restart.")
        AUTO.tick()
        self.assertTrue(AUTO.view(OS._load())["attention"])
        OS._alert.assert_called_once()
        AUTO.tick(NOW + 1000)
        self.cluster.assert_not_called()

    def test_conditional_downtime_and_untested_combinations_require_review(self):
        plan = {"steps":[{"part":"multus", "combination":"signed"}], "target_pin":{}}
        AUTO.eligible(plan, {})
        for update in ({"disks":{}}, {"remaining":{"one":["v"]}}, {"downtime":{"one":"v"}},
                       {"steps":[{"part":"multus","combination":None}]}, {"custom":{}}):
            with self.assertRaises(ValueError):
                AUTO.eligible(plan | update, {})


class Security(unittest.TestCase):
    def test_security_subset_and_unsupported_states(self):
        facts = dict(package_manager="apt", id="ubuntu", refreshed=True,
                     updates=[dict(name=name, security=security) for name, security in
                              (("linux-image-7", True), ("k3s", True), ("curl", True), ("bash", False))])
        self.assertEqual(["curl"], AUTO.security_packages("one", facts))
        for change in (dict(id="other"), dict(reboot=True), dict(refreshed=False), dict(upgrading=True), dict(kernel_pending=True)):
            with self.assertRaises(ValueError):
                AUTO.security_packages("one", facts | change)
        for names in ([], ["--all"], ["curl;whoami"], ["linux-image-7"], ["k3s"]):
            with self.assertRaises(ValueError):
                PACKAGES.security_command(names)

    def test_apt_refuses_untrusted_ordinary_held_and_extra_changes(self):
        command = shlex.split(PACKAGES.security_command(["curl"]))
        self.assertEqual(["curl"], json.loads(command[-1]))
        origin = Obj(origin="Ubuntu", archive="resolute-security", trusted=True)
        package = Obj(is_installed=True, is_upgradable=True, _pkg=Obj(selected_state=0), fullname="curl:amd64",
                      candidate=Obj(origins=[origin]), mark_install=lambda **kw: None, marked_upgrade=True)
        changes = [package]
        commits = []
        class Cache:
            broken_count = 0
            def __getitem__(self, name):
                return package
            def get_changes(self):
                return changes
            def commit(self, *, allow_unauthenticated):
                assert not allow_unauthenticated
                commits.append(True)
                return True
        apt_pkg = Obj(config=Obj(set=lambda *args: None), SELSTATE_HOLD=2)
        with patch.dict(sys.modules, apt=Obj(Cache=Cache), apt_pkg=apt_pkg), patch.object(sys, "argv", command[-2:]):
            exec(command[-2], {})
            for target, key, value in [(origin, "trusted", False), (origin, "archive", "resolute-updates"),
                                       (package._pkg, "selected_state", 2), (Cache, "broken_count", 1)]:
                with patch.object(target, key, value), self.assertRaises(SystemExit):
                    exec(command[-2], {})
            changes.append(Obj(fullname="other:amd64"))
            with self.assertRaises(SystemExit):
                exec(command[-2], {})
        self.assertEqual([True], commits)
