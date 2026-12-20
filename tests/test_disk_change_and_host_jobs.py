"""A disk change and the jobs that restart its host never run together.

While a drive is formatted, the job store's lock used to keep every job from
starting. It no longer does (#1765), so the jobs that would disturb the drive are
refused by the host's own disk lock instead, and a change that writes a drive is
refused while such a job is under way. The job store and the lock are the real
ones, in a temporary data folder; the other request is another thread.
"""
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_disk_allocation as ALLOC
import homestead_disk_host_lock as HOST_LOCK
import homestead_disk_v2 as V2
import homestead_disks as DISKS
import homestead_drain_blockers as BLOCKERS
import homestead_host_os as HOST_OS
import homestead_lhcapacity as CAPACITY
import homestead_longhorn_runtime as RUNTIME
import homestead_operations as OPS
import homestead_power_jobs as POWER_JOBS
from fakes import disk_change
from rebind import keep_bound

BUSY = "^Setting up /dev/sdb is running on node-1. Start this when it has finished.$"


class Reached(Exception):
    """The change got past its checks and asked the cluster for something."""


# set_up reads the hosts' disks first, whose reader says in its own words that a read failed.
REACHED = (Reached, RuntimeError)


def start(kind, node="node-1", **ref):
    return OPS.start(kind, f"{kind} {node}", {"kind": "Node", "name": node}, "/nodes", {"node": node, **ref})


class Base(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(OPS, "DATA_DIR", self.enterContext(tempfile.TemporaryDirectory())))


class StartsDuringADiskChangeTests(Base):
    def test_a_job_that_restarts_or_prepares_the_host_is_refused_and_not_saved(self):
        with disk_change.running():
            for kind in ("node-power", "host-os", "host-promote", "longhorn-v2-prepare"):
                with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, BUSY):
                    start(kind, action="reboot")
            self.assertEqual([], OPS.stored())
        start("node-power", action="reboot")      # once the change has ended
        self.assertEqual(["node-power"], [job["kind"] for job in OPS.stored()])

    def test_the_same_job_starts_on_another_host_and_so_does_any_other_job(self):
        with disk_change.running():
            start("node-power", "node-2", action="reboot")
            start("smart-test")
            start("platform-upgrade", "", component="kube-vip")
        self.assertEqual(3, len(OPS.stored()))

    def test_an_upgrade_of_longhorn_or_kubernetes_and_a_v2_clean_up_wait_for_a_change_on_any_host(self):
        with disk_change.running():
            for kind, ref in (("platform-upgrade", {"component": "longhorn"}), ("platform-upgrade", {"component": "cluster"}),
                              ("longhorn-v2-cleanup", {"nodes": []}), ("harvester-upgrade", {"upgrade": "hvst-1"})):
                with self.subTest(kind=kind, ref=ref), self.assertRaisesRegex(ValueError, BUSY):
                    start(kind, "", **ref)
        self.assertEqual([], OPS.stored())

    def test_a_harvester_upgrade_is_refused_before_harvester_is_asked_for_it(self):
        import homestead_upgrades as UPGRADES
        asked = []
        with mock.patch.object(UPGRADES, "offered", lambda: [{"version": "v1.6.0"}]), \
                mock.patch.object(UPGRADES.COMPONENTS, "start_harvester", lambda *a: asked.append(a) or "hvst-1"), \
                disk_change.running(), self.assertRaisesRegex(ValueError, BUSY):
            UPGRADES._start_route(types.SimpleNamespace(body={"version": "v1.6.0"}))
        self.assertEqual(([], []), (asked, OPS.stored()))

    def test_v2_is_not_turned_off_while_a_disk_is_set_up(self):
        with mock.patch.object(V2, "ops", OPS), mock.patch.object(CAPACITY, "save", return_value={"ok": True}) as save:
            with disk_change.running(), self.assertRaisesRegex(ValueError, BUSY):
                CAPACITY.save_checked({"v2": False})
            save.assert_not_called()
            CAPACITY.save_checked({"v2": False})
            save.assert_called_once()

    def test_an_os_update_is_refused_before_anything_is_launched_on_the_host(self):
        with mock.patch.object(HOST_OS, "upgrade_start") as launch, \
                mock.patch.object(HOST_OS, "_host", lambda body: body["node"]), \
                disk_change.running(), self.assertRaisesRegex(ValueError, BUSY):
            HOST_OS.upgrade_now({"node": "node-1", "reviewed_kernel": {}})
        launch.assert_not_called()

    def test_no_disk_change_starts_between_an_os_updates_launch_and_its_saved_job(self):
        def launch(node, ops, reviewed):
            refused = []
            def change():
                try:
                    with HOST_LOCK.held(node, "Setting up /dev/sdb"):
                        pass
                except ValueError as error:
                    refused.append(str(error))
            thread = threading.Thread(target=change)
            thread.start()
            thread.join(10)
            self.assertEqual(["The start of an OS update is running on node-1. Start this when it has finished."], refused)
            self.assertEqual(("", ""), (HOST_LOCK.change("node-1"), HOST_LOCK.change()), "no disk change: never waited out")
            return start("host-os", node)
        with mock.patch.object(HOST_OS, "upgrade_start", launch), mock.patch.object(HOST_OS, "_host", lambda body: body["node"]):
            HOST_OS.upgrade_now({"node": "node-1", "reviewed_kernel": {}})
        self.assertEqual(["host-os"], [job["kind"] for job in OPS.stored()])

    def test_an_os_updates_restart_waits_for_the_disk_change_rather_than_leaving_the_host_to_a_person(self):
        plan = {"node": "node-1", "action": "reboot", "node_uid": "u", "boot_id": "b", "volumes": []}
        with mock.patch.object(POWER_JOBS, "_unattended_plan", return_value=plan), \
                mock.patch.object(POWER_JOBS, "remove_leftovers"), \
                mock.patch.object(POWER_JOBS, "own_restarts", return_value=None), \
                mock.patch.object(POWER_JOBS, "run_power_job") as run:
            with disk_change.running(), self.assertRaisesRegex(BLOCKERS.MayClear, BUSY):
                POWER_JOBS.rollout_reboot("node-1")
            run.assert_not_called()
            self.assertEqual([], OPS.stored())
            run.return_value = {}
            self.assertTrue(POWER_JOBS.rollout_reboot("node-1"))


class DiskChangesDuringAHostJobTests(Base):
    def setUp(self):
        super().setUp()
        keep_bound(self, DISKS)
        self.enterContext(mock.patch.object(DISKS, "setup_module", DISKS.setup_module))
        self.enterContext(mock.patch.object(DISKS, "v2_tasks", DISKS.v2_tasks))
        self.enterContext(mock.patch.dict(DISKS.GUARDS))
        for module in (V2, ALLOC, RUNTIME):
            self.enterContext(mock.patch.object(module, "ops", OPS))
            module.protect_mutations(DISKS)
        def reached(*args, **kwargs):
            raise Reached()
        DISKS.bind(reached, reached, lambda: {})
        DISKS.setup_module = types.SimpleNamespace(inspect=reached, use_os_space=reached)
        self.writes = {"set_up": lambda: DISKS.set_up({"node": "node-1", "device": "/dev/sdb"}),
                       "use_os_space": lambda: DISKS.use_os_space({"node": "node-1"}),
                       "add": lambda: DISKS.add({"node": "node-1", "path": "/mnt/data"})}

    def end_all(self):
        with OPS.transaction() as tx:
            for job in tx.items:
                job["status"] = "failed"
            tx.save()

    def test_no_drive_is_written_while_its_host_restarts_updates_or_becomes_a_server(self):
        for kind in ("node-power", "host-os", "host-promote", "cluster-shutdown"):
            start(kind, action="reboot")
            for name, change in self.writes.items():
                with self.subTest(job=kind, change=name), \
                        self.assertRaisesRegex(ValueError, f"^{kind} node-1 is running. Change this host's disks when it has finished.$"):
                    change()
            self.end_all()
            for name, change in self.writes.items():
                with self.subTest(ended=kind, change=name), self.assertRaises(REACHED):
                    change()

    def test_no_drive_is_written_while_longhorn_or_kubernetes_is_upgraded_or_v2_is_cleaned_up(self):
        for kind, ref in (("platform-upgrade", {"component": "longhorn"}), ("platform-upgrade", {"component": "cluster"}),
                          ("longhorn-v2-cleanup", {"nodes": []}), ("harvester-upgrade", {"upgrade": "hvst-1"})):
            start(kind, "", **ref)
            for name, change in self.writes.items():
                with self.subTest(job=kind, ref=ref, change=name), \
                        self.assertRaisesRegex(ValueError, f"^{kind}  is running. Change this host's disks when it has finished.$"):
                    change()
            self.end_all()
            with self.subTest(ended=kind), self.assertRaises(REACHED):
                self.writes["add"]()

    def test_an_upgrade_that_disturbs_no_drive_refuses_nothing(self):
        start("platform-upgrade", "", component="kube-vip")
        for change in self.writes.values():
            with self.assertRaises(REACHED):
                change()

    def test_another_hosts_restart_refuses_nothing_here(self):
        start("node-power", "node-2", action="reboot")
        for change in self.writes.values():
            with self.assertRaises(REACHED):
                change()

    def test_a_setting_of_a_longhorn_disk_still_changes_while_the_host_restarts(self):
        start("node-power", action="reboot")
        for change in (lambda: DISKS.set_scheduling("node-1", "data", False), lambda: DISKS.evict("node-1", "data", True),
                       lambda: DISKS.set_disk_tags("node-1", "data", ["fast"])):
            with self.assertRaises(REACHED):
                change()

    def test_a_failed_storage_allocation_waiting_for_its_recovery_holds_the_hosts_disks(self):
        job = start(ALLOC.KIND, phase="growing")
        self.end_all()
        for change in self.writes.values():
            with self.assertRaisesRegex(ValueError, "storage allocation job"):
                change()
        with OPS.transaction() as tx:
            next(row for row in tx.items if row["id"] == job["id"])["ref"]["phase"] = "complete"
            tx.save()
        with self.assertRaises(REACHED):
            self.writes["set_up"]()


class HoldTests(Base):
    def test_a_hold_taken_again_by_the_same_request_keeps_saying_what_the_first_is(self):
        started, go_on, said = threading.Event(), threading.Event(), []
        def change():
            with HOST_LOCK.held("node-1", "Setting up /dev/sdb"):
                with HOST_LOCK.held("node-1", "A check"):
                    pass
                started.set()
                go_on.wait(10)
        thread = threading.Thread(target=change)
        thread.start()
        self.assertTrue(started.wait(10))
        said.append(HOST_LOCK.running("node-1"))
        go_on.set()
        thread.join(10)
        self.assertRegex(said[0], BUSY)
        self.assertEqual("", HOST_LOCK.running("node-1"))
        self.assertEqual("", HOST_LOCK.running())

    def test_a_change_that_failed_lets_go_of_the_host(self):
        with self.assertRaises(Reached), HOST_LOCK.held("node-1", "Setting up /dev/sdb"):
            raise Reached()
        self.assertEqual("", HOST_LOCK.running("node-1"))

    def test_two_looks_at_a_free_host_never_see_a_disk_change(self):
        seen = []
        def look():
            for _ in range(1500):
                seen.append(HOST_LOCK.running("node-1") or HOST_LOCK.running())
        threads = [threading.Thread(target=look) for _ in range(2)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(60)
        self.assertEqual(3000, len(seen))
        self.assertEqual([], [s for s in seen if s])

    def test_a_look_at_the_host_never_refuses_a_disk_change(self):
        done, refused = threading.Event(), []
        def look():
            while not done.is_set():
                HOST_LOCK.running("node-1")
        thread = threading.Thread(target=look)
        thread.start()
        try:
            for _ in range(1500):
                try:
                    with HOST_LOCK.held("node-1", "Setting up /dev/sdb"):
                        pass
                except HOST_LOCK.Busy as error:
                    refused.append(str(error))
        finally:
            done.set()
            thread.join(10)
        self.assertEqual([], refused[:3])

    def test_a_lock_that_cannot_be_read_is_not_taken_as_free(self):
        with mock.patch.object(HOST_LOCK.SHARED.SharedLock, "_strict_acquire", side_effect=OSError("stale handle")), \
                self.assertRaises(OSError):
            HOST_LOCK.require_free("node-power", {"node": "node-1"})


if __name__ == "__main__":
    unittest.main()
