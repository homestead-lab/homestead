"""The bell follows the chosen cluster destination without approving a move."""
from contextlib import nullcontext
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_cluster_offers as OFFERS


class ClusterOffers(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(OFFERS.ALERTS, "DATA_DIR", directory))
        self.platform = self.enterContext(patch.object(OFFERS.COMPONENTS, "platform", return_value={"distribution":"k3s"}))
        self.strategy = self.enterContext(patch.object(OFFERS.POLICY, "strategy", return_value="validated"))
        self.jobs = self.enterContext(patch.object(OFFERS.OPS, "snapshot", return_value=[]))
        self.installed = {"spec": {"parts": {}}, "move":{"steps":2,"status":"needs-tests","target_id":"A","untested":1}}
        self.report = {"strategy":"validated", "installed_combination":self.installed, "components":[]}
        self.read = self.enterContext(patch.object(OFFERS.COMPONENTS, "report", return_value=self.report))
        self.latest = self.enterContext(patch.object(OFFERS.CUSTOM, "options", return_value={"latest":None}))
        self.hosts = {"a":{"kernel_update":{}}}
        self.enterContext(patch.object(OFFERS.HOST, "report", return_value={"hosts":self.hosts}))
        self.sent = []

    def scan(self, leader=lambda: True):
        OFFERS.check(leader, self.sent.extend, nullcontext)

    def test_guarded_longhorn_uses_its_own_review_even_when_the_move_wizard_cannot_upgrade_storage(self):
        self.installed.update(move={"status":"unavailable"},
                              conditional=[{"target":{"id":"storage","rolling_run":"verified"}, "reason":"Review separately."}])
        storage = {"id":"longhorn", "name":"Longhorn", "next":"v1.13.1",
                   "tested_upgrade":{"combination":"storage", "storage_review":"disks"}}
        self.report["components"] = [storage]
        notice, = OFFERS.offer("validated")
        self.assertIn("Longhorn v1.13.1", notice["body"])
        storage["next"] = ""
        self.assertEqual([], OFFERS.offer("validated"))

    def test_first_offer_reaches_the_bell_once_and_routes_to_review(self):
        self.scan()
        self.scan()
        event, = self.sent
        self.assertTrue(event["event"])
        self.assertEqual("updates", event["category"])
        self.assertIn("approval", event["body"])
        self.assertEqual("/settings?tab=updates#settingsComponents", event["href"])
        self.assertEqual("Tested cluster update available", event["title"])
        self.latest.assert_not_called()
        self.installed["move"]["target_id"] = "B"
        self.scan()
        self.assertEqual(2, len(self.sent))

    def test_bell_hides_old_offers_without_losing_the_history_or_notifying_twice(self):
        self.scan()
        bell = OFFERS.ALERTS.cluster_update()
        self.assertEqual("Tested cluster update available", bell["title"])
        self.assertFalse(OFFERS.ALERTS.active())
        self.strategy.return_value = "custom"
        self.assertIsNone(OFFERS.ALERTS.cluster_update())
        self.strategy.return_value = "validated"
        with patch.object(OFFERS.time, "time", return_value=bell["checked"] + 43201):
            self.assertIsNone(OFFERS.ALERTS.cluster_update())
            self.scan()
            self.assertEqual(bell["title"], OFFERS.ALERTS.cluster_update()["title"])
        self.assertEqual(1, len(self.sent))

    def test_no_newer_set_retires_a_previously_saved_offer_but_an_incomplete_read_does_not(self):
        self.scan()
        self.installed.pop("move")
        self.installed["waiting_for"] = "host"
        self.scan()
        self.assertIsNotNone(OFFERS.ALERTS.cluster_update())
        self.installed.pop("waiting_for")
        self.scan()
        self.assertIsNone(OFFERS.ALERTS.cluster_update())
        self.assertEqual(1, len(self.sent))
        self.assertEqual(self.sent, OFFERS.ALERTS._load()["log"])

    def test_upgrade_during_slow_scan_cannot_resurrect_the_old_offer_after_jobs_clear(self):
        self.scan()
        def finish(**_):
            OFFERS.ALERTS.retire_cluster_update()
            return self.report
        self.read.side_effect = finish
        self.scan()
        self.assertIsNone(OFFERS.ALERTS.cluster_update())
        self.read.side_effect = None
        self.installed["move"]["target_id"] = "B"
        self.scan()
        self.assertIsNotNone(OFFERS.ALERTS.cluster_update())
        self.assertEqual(2, len(self.sent))

    def test_success_retires_only_cluster_offer_after_job_save(self):
        self.strategy.return_value = "latest"
        self.latest.return_value = {"latest":{"parts":{"k3s":"v2"}, "kernel":["kernel","revision"]}}
        self.scan()
        alerts, ops = OFFERS.ALERTS, OFFERS.OPS
        alerts.observe({"other":[dict(key="other:notice", category="updates", title="Another notice", urgent=True)]})
        job = dict(id="upgrade", kind="platform-upgrade", ref={}, status="running", message="Updating", progress=50)
        def save(items):
            self.assertIsNotNone(alerts.cluster_update())
            self.assertEqual("succeeded", items[0]["status"])
        def advance(item):
            item["status"] = "succeeded"
            return True
        with (patch.object(ops, "_job_lock", return_value=nullcontext()), patch.object(ops, "_lock", nullcontext()),
              patch.object(ops, "_read", side_effect=lambda:[job.copy()]), patch.object(ops, "_refresh", side_effect=advance),
              patch.object(ops, "_write", side_effect=save)):
            self.assertTrue(ops._resolve_outside(job["id"]))
        self.assertIsNone(alerts.cluster_update())
        self.assertIn("other:notice", alerts._load()["active"])
        self.assertEqual(2, len(alerts._load()["log"]))

    def test_security_is_separate_even_without_a_destination_and_does_not_repeat(self):
        self.assertEqual(6 * 3600, OFFERS.HOST.EVERY)
        self.installed.pop("move")
        packages = [{"name": name, "security": True} for name in ("openssl", "linux-image-7.0.0-48-generic")]
        state = {"alpha": {"security": 2, "package_manager": "apt", "updates": packages}}
        def observe(at):
            facts = OFFERS.HOST.alert_facts(state)
            self.sent.extend(OFFERS.ALERTS.observe({"hostos": facts}, now=at))

        with patch.object(OFFERS.POLICY, "settings", return_value={"host": "validated"}):
            observe(100)
            self.scan()
            observe(200)
            security, = self.sent
            self.assertEqual("alpha has 1 security update", security["title"])
            self.assertEqual("updates", security["category"])
            self.assertIn("node=alpha&section=hostos&panel=package-updates", security["href"])
            self.strategy.return_value = "latest"
            self.latest.return_value = {"latest":{"parts":{"k3s":"v2"}, "kernel":["kernel","revision"]}}
            self.scan()
            self.scan()
            observe(50000)
            self.assertEqual(["alpha has 1 security update", "Stable cluster upgrade available"],
                             [e["title"] for e in self.sent])

    def test_latest_uses_whole_destination_and_respects_the_strategy(self):
        self.strategy.return_value = "latest"
        self.scan()
        self.assertFalse(self.sent)
        self.latest.return_value = {"latest":{"parts":{"k3s":"v2","cdi":"v1"}, "kernel":["kernel","revision"]}}
        self.scan()
        self.latest.return_value["latest"]["parts"] = {"cdi":"v1","k3s":"v2"}
        self.scan()
        self.assertEqual(1, len(self.sent))
        self.assertIn("Stable", self.sent[0]["title"])
        self.latest.return_value["latest"]["parts"]["cdi"] = "v2"
        self.scan()
        self.assertEqual(2, len(self.sent))
        self.latest.assert_called_with(latest_only=True)
        self.read.assert_not_called()

    def test_disabled_incomplete_and_busy_do_not_offer_a_target(self):
        self.scan(lambda:False)
        self.strategy.return_value = "custom"
        self.scan()
        self.strategy.return_value = "validated"
        self.jobs.return_value = [{"kind":"combination-move","status":"running"}]
        self.scan()
        self.jobs.return_value = []
        self.platform.return_value["harvester"] = True
        self.scan()
        self.read.assert_not_called()
        self.platform.return_value.clear()
        self.platform.return_value["distribution"] = "k3s"
        for field in ("restart_node","waiting_for","no_catalogue"):
            with patch.dict(self.installed, {field:True}):
                self.scan()
        self.installed.pop("move")
        self.report["components"] = [{"next":"unverified","behind":True}]
        self.scan()
        self.assertFalse(self.sent)

    def test_a_move_or_strategy_change_during_a_check_discards_its_answer(self):
        self.jobs.side_effect = [[], [{"kind":"platform-upgrade","status":"running"}]]
        self.scan()
        self.jobs.side_effect = None
        self.strategy.side_effect = ["validated","latest"]
        self.scan()
        self.assertFalse(self.sent)

    def test_a_conditional_destination_needs_disk_clearance(self):
        self.installed.pop("move")
        item = {"target":{"id":"id"},"disk_check":{"state":"low"}}
        self.installed["conditional"] = [item]
        self.scan()
        self.assertFalse(self.sent)
        item["disk_check"]["state"] = "ready"
        self.scan()
        self.assertIn("Conditional", self.sent[0]["title"])
        self.assertIn("disk space", self.sent[0]["body"])

    def test_kernel_and_mixed_host_routes_follow_signed_offers(self):
        self.installed.pop("move")
        self.hosts["a"]["kernel_update"] = {"source_id":"source","kernel":"new","target_id":"next"}
        self.scan()
        self.assertIn("Kernel new", self.sent[0]["body"])
        self.hosts["a"] = {"kernel":"old","kernel_update":{"no_match":True}}
        self.installed["host_differences"] = {"kernel":{"a":"old","b":"new"}}
        self.installed["newer_set"] = {"id":"combined","kernel":"newer","requires_disk_check":True}
        self.scan()
        self.hosts["b"] = {"kernel":"new","kernel_update":{"no_match":True}}
        with patch.object(OFFERS.CONDITIONAL, "disk_check", return_value={"state":"low"}):
            self.scan()
        self.assertEqual(1, len(self.sent))
        with patch.object(OFFERS.CONDITIONAL, "disk_check", return_value={"state":"ready"}):
            self.scan()
        self.assertIn("newer", self.sent[1]["body"])

    def test_scan_interval_and_retry_after_unavailable_read(self):
        class Done(Exception):
            pass
        with (patch.object(OFFERS, "check", side_effect=[ValueError("offline"),None]) as check,
              patch.object(OFFERS.time, "monotonic", side_effect=[0,0,60,43199,43200,43200])):
            with self.assertRaises(Done):
                OFFERS.run(lambda:True, self.sent.extend, nullcontext, unittest.mock.Mock(side_effect=[None,None,None,Done]))
        self.assertEqual(2, check.call_count)
