"""Host kernels on validated versions only (issue #1348, section 5.3)."""
import base64
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_ed25519 as ED25519
import homestead_host_os as HOST_OS
import homestead_kernel_hold as KERNEL
import homestead_validated as VALIDATED
from rebind import keep_bound
from test_combinations import entry
from test_validated_versions import confirmed_now
import homestead_kernel_combination as EDGES

SECRET = bytes(range(32))
T = 1_800_000_000
FACTS = {"id": "ubuntu", "version": "26.04", "arch": "x86_64", "package_manager": "apt", "at": T,
         "kernel": "7.0.0-43-generic", "kernel_package_version": "7.0.0-43.43",
         "kernels": ["linux-image-7.0.0-38-generic=7.0.0-38.38", "linux-image-7.0.0-43-generic=7.0.0-43.43",
                     "linux-headers-7.0.0-43-generic=7.0.0-43.43"],
         "held": []}
VALIDATED_38 = {"package": "linux-image-7.0.0-38-generic", "version": "7.0.0-38.38", "status": "validated"}
VALIDATED_45 = {"package": "linux-image-7.0.0-45-generic", "version": "7.0.0-45.45", "status": "validated"}


class Host:
    def __init__(self, answer="HELD linux-generic linux-image-generic apparmor"):
        self.answer, self.scripts = answer, []

    def run(self, node, script, timeout=60, change=""):
        self.scripts.append(script)
        return self.answer, ""


class Base(unittest.TestCase):
    def setUp(self):
        keep_bound(self, VALIDATED)
        keep_bound(self, KERNEL)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        VALIDATED.DATA_DIR = KERNEL.DATA_DIR = folder.name
        public = ED25519.public_key(SECRET).hex()
        self.enterContext(mock.patch.object(VALIDATED, "PUBLIC_KEY", public))
        # listing() is newer than the built-in list, whenever that was last refreshed.
        self.enterContext(mock.patch.dict(VALIDATED.BUNDLED.LIST, generated="2026-11-19T00:00:00Z"))
        self.host = Host()
        KERNEL.hostrun = self.host
        self.enterContext(mock.patch.object(VALIDATED, "clock", confirmed_now, create=True))
        # The cluster's nodes, as the kernel hold reads them: every host these tests name, Ready.
        self.nodes = {name: True for name in ("node-a", "node-b", "node-c", "a", "b")}
        self.enterContext(mock.patch.object(HOST_OS, "kget", lambda path: {"items": [
            {"metadata": {"name": name}, "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False"}]}}
            for name, ready in self.nodes.items()]}))
        self.addCleanup(KERNEL._FAILED.clear)

    def listing(self, *entries):
        document = {"generated": "2030-01-01T00:00:00Z", "platform": {}, "images": {},
                    "host": {"ubuntu-26.04-amd64": list(entries)}}
        document["signature"] = base64.b64encode(ED25519.sign(SECRET, VALIDATED.canonical(document))).decode()
        VALIDATED.fetch = lambda url, **options: json.dumps(document)
        VALIDATED.tick(now=T)


class InstallTests(Base):
    def setUp(self):
        super().setUp()
        self.source = entry(topology="three-server-ha")
        self.dest = entry(topology="three-server-ha", host={**self.source["host"], "kernel": "7.0.0-45-generic"})
        self.dest["kernel_package_version"] = "7.0.0-45.45"
        self.edge = {"id": self.source["id"], "from_version": "7.0.0-44.44", "to_version": "7.0.0-45.45",
                     "run": self.dest["install_run"]}
        self.dest["kernel_upgrades_from"] = [self.edge]
        self.doc = {"ha_combinations": [self.source, self.dest]}
        self.hosts = dict.fromkeys(("one", "two", "three"), ("7.0.0-44-generic", "7.0.0-44.44"))

    def offer(self, **changed):
        return EDGES.offer(self.doc, self.source | changed, self.hosts, "one")

    def test_signed_rolling_edge_covers_exact_versions_during_the_rollout(self):
        for others in ((), ("two",), ("two", "three")):
            for name in others:
                self.hosts[name] = ("7.0.0-45-generic", "7.0.0-45.45")
            self.assertEqual(self.dest["id"], self.offer()["target_id"])
        self.hosts["three"] = ("7.0.0-45-generic", "7.0.0-45.99")
        self.assertIn("reason", self.offer())

    def test_no_offer_for_standalone_result_fresh_only_or_changed_cluster(self):
        self.assertIn("reason", self.offer(parts=self.source["parts"] | {"cdi": "v1.67.0"}))
        self.assertIn("reason", self.offer(topology="single-node"))
        self.assertIn("reason", self.offer(homestead="2.9.1-dev.99"))
        self.assertIn("reason", self.offer(host=self.source["host"] | {"sysctls": {}}))
        self.dest["withdrawn"] = True
        self.assertIn("reason", self.offer())
        del self.dest["withdrawn"], self.dest["kernel_upgrades_from"]
        self.assertIn("reason", self.offer())
        self.listing(VALIDATED_45)
        held = EDGES.updates(["one"], live=True)["one"]
        self.assertIn("reason", held)
        self.assertTrue(held["no_match"])
        self.assertTrue(self.offer()["no_match"])
        self.hosts["one"] = ("7.0.0-44-generic", "")
        self.assertNotIn("no_match", self.offer())
        self.assertEqual("", KERNEL.fallback(FACTS))

    def test_stages_only_the_pinned_kernel_and_selects_its_boot_entry(self):
        command = KERNEL.install_command(FACTS, self.offer())
        self.assertIn("install linux-image-7.0.0-45-generic=7.0.0-45.45 linux-modules-7.0.0-45-generic=7.0.0-45.45", command)
        self.assertIn("linux-headers-7.0.0-45-generic=7.0.0-45.45", command)
        self.assertIn("update-grub", command)
        self.assertIn("homestead-kernel-restart", command)
        self.assertEqual(0, subprocess.run(["sh", "-n"], input=command, text=True).returncode)
        self.assertEqual("", KERNEL.install_command(FACTS, {}))

    def test_custom_kernel_move_selects_one_boot_without_overwriting_a_pin(self):
        command = KERNEL.install_command(FACTS, self.offer(), once=True)
        self.assertIn('grub-reboot "$SUB>$ENT"', command)
        self.assertNotIn("GRUB_DEFAULT=", command)
        self.assertLess(command.index("test ! -e " + KERNEL.GRUB_FILE), command.index("apt-get"))
        self.assertEqual(0, subprocess.run(["sh", "-n"], input=command, text=True).returncode)


class UpgradeLaunchTests(Base):
    def test_the_host_s_update_installs_the_kernel_after_refreshing_and_after_the_filtered_upgrade(self):
        self.listing(VALIDATED_45)
        sent = []

        class Runner:
            def hold(self, node, what, seconds):
                return "lease"

            def let_go(self, node, lease):
                pass

            def run(self, node, script, **options):
                sent.append(script)
                return "STARTED", ""
        keep_bound(self, HOST_OS)
        HOST_OS.hostrun = Runner()
        offer = {"kernel": "7.0.0-45-generic", "version": "7.0.0-45.45", "source_id": "s", "target_id": "t"}
        with mock.patch.object(EDGES, "updates", return_value={"node-a": offer}) as observe, mock.patch.object(HOST_OS.OPS, "stored", return_value=[]):
            HOST_OS.upgrade_begin("node-a", facts={**FACTS, "updates": [{"name": "curl"}]})
            observe.assert_called_with(["node-a"], live=True)
            with self.assertRaisesRegex(ValueError, "changed since review"):
                HOST_OS.upgrade_begin("node-a", FACTS, {"reviewed_kernel": {"target_id": "old"}})
            VALIDATED.save_settings({"policy": "custom"})
            with self.assertRaisesRegex(ValueError, "policy changed"):
                HOST_OS.upgrade_begin("node-a", FACTS, {"reviewed_policy": "validated", "reviewed_kernel": {}})
            self.assertEqual(1, len(sent))
        launched = sent[-1]
        refresh, kernel, upgrade = (launched.index(part) for part in
                                    ("apt-get -o DPkg::Lock::Timeout=300 update", "linux-image-7.0.0-45-generic=7.0.0-45.45",
                                     "upgrade --with-new-pkgs"))
        self.assertLess(refresh, kernel)
        self.assertLess(upgrade, kernel)


class OfferCacheTests(Base):
    """The kernel offer, from the stored host facts, is worked out at most once a
    minute for the same list and the same facts (#1743): the OS updates dialog
    polls every 3 s and every Hosts page build asks, and each time is 8 to 14
    cluster reads once the list has kernel upgrades. The install itself still
    asks live, every time."""
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(HOST_OS, "DATA_DIR", VALIDATED.DATA_DIR))
        HOST_OS._save({"one": FACTS})
        document = {"generated": "2030-01-01T00:00:00Z", "ha_combinations": [{"kernel_upgrades_from": [{}]}]}
        self.enterContext(mock.patch.object(VALIDATED, "combination_catalog", return_value=document))
        import homestead_live_combination as LIVE
        self.reads = self.enterContext(mock.patch.object(LIVE, "current", side_effect=ValueError("no cluster here")))
        self.clock = 1000.0
        self.enterContext(mock.patch.object(EDGES, "time", SimpleNamespace(monotonic=lambda: self.clock), create=True))
        self.addCleanup(lambda: getattr(EDGES, "_OFFERS", {}).clear())

    def test_the_offer_is_worked_out_once_a_minute(self):
        first = EDGES.updates(["one"])
        self.assertIn("Cannot verify the installed combination", first["one"]["reason"])
        self.clock += 59
        self.assertEqual(first, EDGES.updates(["one"]))
        self.assertEqual(1, self.reads.call_count)
        self.clock += 2
        EDGES.updates(["one"])
        self.assertEqual(2, self.reads.call_count)

    def test_new_host_facts_or_other_hosts_are_worked_out_again(self):
        EDGES.updates(["one"])
        EDGES.updates(["one", "two"])
        self.assertEqual(2, self.reads.call_count)
        HOST_OS._save({"one": {**FACTS, "at": T + 99}})
        EDGES.updates(["one"])
        self.assertEqual(3, self.reads.call_count)

    def test_a_fresh_offer_is_what_the_next_look_shows(self):
        # After Start's fresh look found the review stale (409), the dialog asks again
        # with a plain look: it must show the fresh offer, not the minute-old one.
        self.reads.side_effect = [ValueError("first answer"), ValueError("fresh answer")]
        self.assertIn("first answer", EDGES.updates(["one"])["one"]["reason"])
        self.assertIn("fresh answer", EDGES.updates(["one"], fresh=True)["one"]["reason"])
        self.assertIn("fresh answer", EDGES.updates(["one"])["one"]["reason"])
        self.assertEqual(2, self.reads.call_count)

    def test_a_live_or_fresh_look_always_reads_and_a_live_one_is_not_remembered(self):
        EDGES.updates(["one"])
        EDGES.updates(["one"], live=True)
        EDGES.updates(["one"], live=True)
        EDGES.updates(["one"], fresh=True)
        EDGES.updates(["one"], fresh=True)
        self.assertEqual(5, self.reads.call_count)


class HoldTests(Base):
    def test_held_once_then_left_until_a_newer_read_shows_a_hold_missing(self):
        self.listing(VALIDATED_38)
        self.assertEqual({"node-a": "held linux-generic, linux-image-generic, apparmor"},
                         KERNEL.tick({"node-a": FACTS}, now=T + 10))
        self.assertIn("apt-mark hold", self.host.scripts[-1])
        KERNEL.tick({"node-a": FACTS}, now=T + 20)
        self.assertEqual(1, len(self.host.scripts), "no newer read: no command")
        read = {**FACTS, "kernel_filter": True, "at": T + 30, "held": ["linux-generic", "linux-image-generic", "apparmor"]}
        KERNEL.tick({"node-a": read}, now=T + 40)
        self.assertEqual(1, len(self.host.scripts), "all still held")
        read = {**FACTS, "at": T + 50, "held": ["apparmor"]}
        KERNEL.tick({"node-a": read}, now=T + 60)
        self.assertEqual(2, len(self.host.scripts), "a hold went missing: held again")

    def test_kernel_is_held_even_before_the_first_signed_combination(self):
        self.listing()
        self.assertIn("node-a", KERNEL.tick({"node-a": FACTS}, now=T + 10))
        self.assertIn("Package-Blacklist", self.host.scripts[-1])

    def test_any_version_lets_go_of_only_homestead_s_holds(self):
        self.listing(VALIDATED_38)
        before = {**FACTS, "held": ["linux-firmware"]}       # a person's own hold
        self.host.answer = "HELD linux-generic linux-firmware"
        KERNEL.tick({"node-a": before}, now=T + 10)
        VALIDATED.save_settings({"policy": "custom"})
        self.host.answer = "RELEASED"
        self.assertEqual({"node-a": "released linux-generic"}, KERNEL.tick({"node-a": before}, now=T + 20))
        self.assertIn("apt-mark unhold linux-generic", self.host.scripts[-1])
        self.assertNotIn("linux-firmware", self.host.scripts[-1])

    def test_older_homestead_hold_releases_only_owned_non_kernel_packages(self):
        self.listing()
        KERNEL.SHARED.write_json(KERNEL._path(), {"node-a": {"packages": ["linux-generic", "apparmor"], "at": T}})
        self.host.answer = "HELD linux-generic"
        KERNEL.tick({"node-a": {**FACTS, "held": ["linux-generic", "apparmor", "linux-firmware"]}}, now=T + 10)
        self.assertIn("unhold apparmor", self.host.scripts[-1])
        self.assertNotIn("linux-firmware", self.host.scripts[-1])
        self.assertEqual(["linux-generic"], KERNEL._load()["node-a"]["packages"])

    def test_custom_cleanup_uses_dispatch_lock_and_ignores_stale_host_reads(self):
        VALIDATED.save_settings({"policy": "custom"})
        facts = {**FACTS, "kernel_filter": True}
        def release(*args):
            self.assertGreater(VALIDATED.POLICY_LOCK._depth, 0)
            return "RELEASED", ""
        with mock.patch.object(KERNEL, "_run", side_effect=release) as host:
            self.assertIn("node-a", KERNEL.tick({"node-a": facts}, now=T + 1))
            self.assertEqual({}, KERNEL.tick({"node-a": facts}, now=T + 20))
            self.assertEqual(1, host.call_count)

    def test_a_host_not_ready_or_gone_gets_no_command_and_the_others_are_held(self):
        # A down host's helper never starts: a minute of waiting, then an error (#1743).
        self.listing(VALIDATED_38)
        self.nodes["node-a"] = False
        del self.nodes["node-b"]
        done = KERNEL.tick({"node-a": FACTS, "node-b": FACTS, "node-c": FACTS}, now=T + 10)
        self.assertEqual(["node-c"], list(done))
        self.assertEqual(1, len(self.host.scripts))

    def test_a_host_that_fails_does_not_stop_the_hosts_after_it_and_waits_before_its_next_try(self):
        self.listing(VALIDATED_38)
        tried = []

        def run(node, script, timeout=60, change=""):
            tried.append(node)
            if node == "node-a":
                raise ValueError("the host helper on node-a did not start within 60 seconds")
            return self.host.answer, ""
        self.host.run = run
        hosts = {"node-a": FACTS, "node-b": FACTS}
        self.assertEqual(["node-b"], list(KERNEL.tick(hosts, now=T + 10)), "node-b is still held")
        self.assertEqual(["node-a", "node-b"], tried)
        KERNEL.tick(hosts, now=T + 30)
        self.assertEqual(["node-a", "node-b"], tried, "node-a waits a minute before its next try")
        KERNEL.tick(hosts, now=T + 70)
        self.assertEqual(["node-a", "node-b", "node-a"], tried)
        KERNEL.tick(hosts, now=T + 140)
        self.assertEqual(3, len(tried), "and twice as long after each failure")
        KERNEL.tick(hosts, now=T + 190)
        self.assertEqual(4, len(tried))

    def test_no_command_when_the_node_list_cannot_be_read(self):
        self.listing(VALIDATED_38)
        with mock.patch.object(HOST_OS, "kget", side_effect=OSError("connection refused")):
            self.assertEqual({}, KERNEL.tick({"node-a": FACTS}, now=T + 10))
        self.assertEqual([], self.host.scripts)

    def test_unsupported_ubuntu_holds_kernel_and_other_managers_skip_apt(self):
        self.listing(VALIDATED_38)
        KERNEL.tick({"a": {**FACTS, "version": "24.04"}, "b": {**FACTS, "package_manager": "dnf"}}, now=T + 10)
        self.assertEqual(1, len(self.host.scripts))

    def test_the_scripts_are_valid_shell(self):
        for script in (KERNEL._hold_script(), KERNEL._release_script(["linux-generic"]),
                       KERNEL.boot_script("7.0.0-38-generic")):
            with self.subTest(script=script[:30]):
                done = subprocess.run(["sh", "-n"], input=script, text=True, capture_output=True)
                self.assertEqual(0, done.returncode, done.stderr)
        with self.assertRaises(ValueError):
            KERNEL.boot_script("7.0.0-38-generic; reboot")


class BootTests(Base):
    def test_boot_points_grub_at_the_fallback_and_says_what_failed(self):
        self.listing(VALIDATED_38)
        VALIDATED.save_settings({"policy": "custom"})
        with mock.patch.object(HOST_OS, "read", lambda node: FACTS):
            self.host.answer = "SET gnulinux-7.0.0-38-generic-advanced-1234"
            choice = {"node": "node-a", "mode": "custom", "kernel": "7.0.0-38-generic"}
            self.assertEqual("7.0.0-38-generic", KERNEL.boot_validated(choice)["kernel"])
            self.assertIn("gnulinux-7.0.0-38-generic-advanced-", self.host.scripts[-1])
            for answer, words in (("NOGRUB", "does not boot with GRUB"), ("NOENTRY", "no entry"), ("", "could not set")):
                self.host.answer = answer
                with self.subTest(answer=answer), self.assertRaisesRegex(ValueError, words):
                    KERNEL.boot_validated(choice)
        with mock.patch.object(HOST_OS, "read", lambda node: {**FACTS, "kernel": "7.0.0-38-generic"}):
            with self.assertRaisesRegex(ValueError, "no eligible alternative"):
                KERNEL.boot_validated(choice)

    def test_the_host_read_lists_installed_kernels_and_holds(self):
        facts = HOST_OS.parse("KINST linux-image-7.0.0-38-generic=7.0.0-38.38 linux-headers-7.0.0-38-generic=7.0.0-38.38 \n"
                              "HOLDS linux-generic apparmor \nEND\n")
        self.assertEqual(["linux-image-7.0.0-38-generic=7.0.0-38.38", "linux-headers-7.0.0-38-generic=7.0.0-38.38"], facts["kernels"])
        self.assertEqual(["linux-generic", "apparmor"], facts["held"])


if __name__ == "__main__":
    unittest.main()
