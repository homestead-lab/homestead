"""The validated-versions list: its shape, its signature, fetching it and
looking a version up (issue #1348, section 5)."""
import base64
import contextlib
import copy
import importlib.util
import io
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_ed25519 as ED25519
import homestead_validated as VALIDATED
import homestead_validated_bundled as BUNDLED
from rebind import keep_bound

SECRET = bytes(range(32))
T = 1_800_000_000          # a time well after the last try (0)
PUBLIC = ED25519.public_key(SECRET).hex()


def signed(document, secret=SECRET):
    document = copy.deepcopy(document)
    document["signature"] = base64.b64encode(ED25519.sign(secret, VALIDATED.canonical(document))).decode()
    return document


def newer(generated="2026-12-01T00:00:00Z", **sections):
    document = {"generated": generated, "host": {}, "platform": {}, "images": {}}
    document.update(sections)
    return document


def confirmed_now():
    """A clock reading the moment the list in use was last confirmed, for tests
    about something else that start work on the list: whatever the list's date
    and whatever day the suite runs, it counts as confirmed."""
    return VALIDATED.confirmation(now=0)["confirmed"]


class Store(unittest.TestCase):
    def setUp(self):
        keep_bound(self, VALIDATED)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        VALIDATED.DATA_DIR = folder.name
        self.enterContext(mock.patch.object(VALIDATED, "PUBLIC_KEY", PUBLIC))
        # The lists below are newer than the built-in one, whenever that was last refreshed.
        self.enterContext(mock.patch.dict(BUNDLED.LIST, generated="2026-11-19T00:00:00Z"))
        VALIDATED._VERIFIED.clear()
        self.addCleanup(VALIDATED._VERIFIED.clear)
        # A fixed clock for how long ago the list was confirmed: what a test
        # ticks at T stays fresh whatever the date the suite runs on.
        self.enterContext(mock.patch.object(VALIDATED, "clock", lambda: T, create=True))
        self.fetched = []
        self.answer = None

        def fake(url, **options):
            self.fetched.append(url)
            if isinstance(self.answer, Exception):
                raise self.answer
            return json.dumps(self.answer)
        VALIDATED.fetch = fake


class ShapeTests(unittest.TestCase):
    def test_the_built_in_list_is_well_formed_and_names_the_bad_kernel(self):
        VALIDATED.check(BUNDLED.LIST)
        entry = next(e for e in BUNDLED.LIST["host"]["ubuntu-26.04-amd64"] if e["version"] == "7.0.0-43.43")
        self.assertEqual(("bad", ["kubevirt"]), (entry["status"], entry["affects"]))
        self.assertEqual({"kernel.apparmor_restrict_unprivileged_unconfined": "0"}, entry["workaround"]["sysctl"])

    def test_what_is_refused(self):
        for document, words in ((newer(generated="yesterday"), "generated time"),
                                (newer(host={"ubuntu": []}), "distribution, release and architecture"),
                                (newer(platform={"minikube": []}), "platform part"),
                                (newer(platform={"k3s": [{"version": "v1", "status": "fine"}]}), "status"),
                                (newer(host={"ubuntu-26.04-amd64": [{"version": "1", "status": "bad"}]}), "package"),
                                ([], "JSON object")):
            with self.subTest(words=words), self.assertRaisesRegex(ValueError, words):
                VALIDATED.check(document)

    def test_the_signature_covers_everything_but_itself(self):
        document = signed(newer())
        self.assertTrue(VALIDATED.verify(document, PUBLIC))
        changed = copy.deepcopy(document)
        changed["platform"]["k3s"] = [{"version": "v1.37.1+k3s1", "status": "validated"}]
        self.assertFalse(VALIDATED.verify(changed, PUBLIC))
        self.assertFalse(VALIDATED.verify(signed(newer(), bytes(32)), PUBLIC), "another key")
        self.assertFalse(VALIDATED.verify(document, ""), "no key: nothing verifies")
        self.assertFalse(VALIDATED.verify({**document, "signature": "not base64!"}, PUBLIC))


class FetchTests(Store):
    def test_settings_browse_only_lists_eligible_combinations_with_valid_signatures(self):
        row = {"topology": "single-node", "homestead": "2.9.1", "parts":{"k3s":"v1.37.3+k3s1"},
               "host":{"os":"ubuntu", "release":"26.04","arch":"amd64","kernel":"7.0.0-44-generic",
                       "sysctls":{"kernel.apparmor_restrict_unprivileged_unconfined":"0"}},
               "tested":"2026-12-11","install_run":"https://github.com/homestead-lab/homestead/actions/runs/42",
               "upgrades_from":[]}
        row["id"] = VALIDATED.COMBINATIONS.identity(row)
        for wrapped, accepted in ((signed(newer(combinations=[row])), [row]), (newer(combinations=[row]), []),
                                  (signed(newer(combinations=[{**row,"withdrawn":True}])), [])):
            with mock.patch.object(VALIDATED, "current", return_value=(wrapped,"built-in")):
                self.assertEqual(accepted, VALIDATED.summary()["combinations"])

    def test_a_newer_signed_list_is_kept_and_used(self):
        self.answer = signed(newer(platform={"k3s": [{"version": "v1.37.1+k3s1", "status": "validated"}]}))
        self.assertIn("downloaded", VALIDATED.tick(now=T))
        self.assertEqual([VALIDATED.URL], self.fetched)
        document, source = VALIDATED.current()
        self.assertEqual(("downloaded", "2026-12-01T00:00:00Z"), (source, document["generated"]))
        self.assertEqual("validated", VALIDATED.status("platform", "k3s", "v1.37.1+k3s1")["status"])

    def test_twice_a_day_at_most(self):
        self.answer = signed(newer())
        VALIDATED.tick(now=T)
        VALIDATED.tick(now=T + VALIDATED.EVERY - 1)
        self.assertEqual(1, len(self.fetched))
        VALIDATED.tick(now=T + VALIDATED.EVERY)
        self.assertEqual(2, len(self.fetched))

    def test_an_unsigned_or_older_list_is_not_used(self):
        self.answer = newer()
        self.assertIn("signature does not match", VALIDATED.tick(now=T))
        self.assertEqual("built-in", VALIDATED.current()[1])
        self.assertIn("signature", VALIDATED.summary()["error"])
        self.answer = signed(newer(generated="2026-01-01T00:00:00Z"))
        self.assertEqual("", VALIDATED.tick(now=T + VALIDATED.EVERY))
        self.assertEqual("built-in", VALIDATED.current()[1], "older than the built-in list")
        self.assertEqual("", VALIDATED.summary()["error"])

    def test_new_addon_catalog_preserves_old_component_keys_and_signed_lookups(self):
        entries = [{"version": "4.3.214", "status": "validated"}]
        document = newer(platform={"cdi": [{"version": "v1.64.0", "status": "validated"}]},
                         platform_addons={"multus": entries})
        self.assertEqual({"cdi"}, set(document["platform"]))
        self.answer = signed(document)
        VALIDATED.tick(now=T)
        self.assertEqual("validated", VALIDATED.status("platform", "multus", "4.3.214")["status"])
        self.assertEqual("validated", VALIDATED.status("platform", "cdi", "v1.64.0")["status"])
        self.assertEqual("validated", VALIDATED.status("platform", "multus", "4.3.214")["status"])
        self.assertEqual(entries, VALIDATED.summary()["platform_results"]["Multus"])
        self.answer["platform_addons"]["multus"][0]["version"] = "4.3.215"
        self.assertFalse(VALIDATED.verify(self.answer))
        with self.assertRaises(ValueError):
            VALIDATED.check(newer(platform={"multus": entries}))

    def test_an_older_client_keeps_known_entries_when_a_new_publisher_adds_a_component(self):
        entries = [{"version": "v1.2.3", "status": "validated"}]
        self.answer = signed(newer(platform={"cdi": entries}, platform_addons={"future-component": entries}))
        self.assertIn("downloaded", VALIDATED.tick(now=T))
        self.assertEqual("validated", VALIDATED.status("platform", "cdi", "1.2.3")["status"])
        self.assertNotIn("future-component", VALIDATED.summary()["platform_results"])
        with self.assertRaisesRegex(ValueError, "future-component"):
            VALIDATED.check(self.answer, signing=True)

    def test_a_cached_copy_that_no_longer_verifies_is_dropped(self):
        self.answer = signed(newer())
        VALIDATED.tick(now=T)
        path = Path(VALIDATED.DATA_DIR, "validated-versions.json")
        tampered = json.loads(path.read_text())
        tampered["platform"]["k3s"] = [{"version": "v9", "status": "validated"}]
        path.write_text(json.dumps(tampered))
        self.assertEqual("built-in", VALIDATED.current()[1])

    def test_offline_the_built_in_list_is_used_and_no_key_means_no_fetch(self):
        self.answer = OSError("no route to host")
        self.assertIn("could not be downloaded", VALIDATED.tick(now=T))
        self.assertEqual("built-in", VALIDATED.current()[1])
        with mock.patch.object(VALIDATED, "PUBLIC_KEY", ""):
            self.fetched.clear()
            self.assertEqual("", VALIDATED.tick(now=10 ** 9))
            self.assertEqual([], self.fetched)

    def test_a_list_older_than_thirty_days_is_stale(self):
        generated = VALIDATED._when(BUNDLED.LIST["generated"])
        self.assertFalse(VALIDATED.summary(now=generated + 29 * 86400)["stale"])
        self.assertTrue(VALIDATED.summary(now=generated + 31 * 86400)["stale"])


class CheckedOnceTests(Store):
    """The list is checked against its signature once, not on every use (#1743):
    the check is pure-Python Ed25519, and every host's row, every OS updates poll
    and every Hosts page build asked for it again."""
    def setUp(self):
        super().setUp()
        self.checks = self.enterContext(mock.patch.object(ED25519, "verify", wraps=ED25519.verify))

    def test_a_downloaded_list_is_checked_once_however_often_it_is_used(self):
        self.answer = signed(newer(platform={"k3s": [{"version": "v1.37.1+k3s1", "status": "validated"}]}))
        VALIDATED.tick(now=T)
        VALIDATED._VERIFIED.clear()    # as on a new replica: the first use checks it
        self.checks.reset_mock()
        for _ in range(5):
            self.assertEqual("downloaded", VALIDATED.current()[1])
            VALIDATED.combination_catalog()
            VALIDATED.status("platform", "k3s", "v1.37.1+k3s1")
        self.assertEqual(1, self.checks.call_count)

    def test_a_list_changed_on_disk_is_checked_again_and_refused(self):
        self.answer = signed(newer(platform={"k3s": [{"version": "v1.37.1+k3s1", "status": "validated"}]}))
        VALIDATED.tick(now=T)
        self.assertEqual("downloaded", VALIDATED.current()[1])
        tampered = VALIDATED.SHARED.read_json(VALIDATED._cache_path(), {})
        tampered["platform"]["k3s"][0]["version"] = "v1.37.2+k3s1"
        VALIDATED.SHARED.write_json(VALIDATED._cache_path(), tampered)
        self.assertEqual("built-in", VALIDATED.current()[1], "its signature no longer matches")

    def test_another_key_checks_again(self):
        document = signed(newer())
        self.assertTrue(VALIDATED.verify(document))
        self.assertFalse(VALIDATED.verify(document, public_key=ED25519.public_key(bytes(32)).hex()))


class StatusTests(Store):
    def test_a_version_the_list_does_not_name_is_untested_never_validated(self):
        with mock.patch.object(VALIDATED.RELEASE_VERSION, "VERSION", "2.8.334"):
            self.assertEqual("bad", VALIDATED.status("host", "ubuntu-26.04-amd64", "7.0.0-43.43",
                                                     "linux-image-7.0.0-43-generic")["status"])
        self.assertEqual("untested", VALIDATED.status("host", "ubuntu-26.04-amd64", "7.0.0-44.44",
                                                      "linux-image-7.0.0-44-generic")["status"])
        self.assertEqual("untested", VALIDATED.status("platform", "longhorn", "v1.13.0")["status"])
        self.assertTrue(VALIDATED.validated_tier("ubuntu-26.04-amd64"))
        self.assertFalse(VALIDATED.validated_tier("debian-13-amd64"))


class SettingsTests(Store):
    def test_old_installation_history_does_not_enable_custom_updates(self):
        self.assertEqual({"platform": "validated", "host": "validated"}, VALIDATED.settings())
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        VALIDATED.DATA_DIR = folder.name
        Path(folder.name, "history.json").write_text("{}")
        self.assertEqual({"platform": "validated", "host": "validated"}, VALIDATED.settings())
        Path(folder.name, "history.json").unlink()
        self.assertEqual({"platform": "validated", "host": "validated"}, VALIDATED.settings())

    def test_saved_choices_are_checked(self):
        VALIDATED.save_settings({"policy": "custom"})
        self.assertEqual({"platform": "custom", "host": "any"}, VALIDATED.settings())
        for body in ({"platform": "custom", "host": "validated"}, {"policy": "newest"}, {"policy": []},
                     {"policy": "custom", "host": "validated"}, None):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "one update policy"):
                VALIDATED.save_settings(body)
        VALIDATED.save_settings({"policy": "validated"})
        self.assertEqual({"platform": "validated", "host": "validated"}, VALIDATED.settings())

    def test_saved_legacy_any_is_not_an_explicit_custom_opt_out(self):
        for old in ({"platform":"any","host":"any"}, {"platform":"validated","host":"any"},
                    {"platform":"custom","host":"validated"}, {"host":"any"}):
            with self.subTest(old=old):
                Path(VALIDATED.DATA_DIR, "validated-versions-settings.json").write_text(json.dumps(old))
                self.assertEqual({"platform":"validated","host":"validated"}, VALIDATED.settings())
                self.assertEqual(VALIDATED.POLICIES["validated"], json.loads(Path(VALIDATED._settings_path()).read_text()))
        Path(VALIDATED.DATA_DIR, "validated-versions-settings.json").write_text('{"platform":"custom","host":"any"}')
        self.assertEqual({"platform":"custom","host":"any"}, VALIDATED.settings())


def _parse(version):
    import homestead_components as COMPONENTS
    return COMPONENTS.parse(version)


def _next(current, available):
    import homestead_components as COMPONENTS
    return COMPONENTS.next_step(current, available)


class PlatformOfferTests(Store):
    AVAILABLE = ["v1.10.2", "v1.10.1", "v1.9.3", "v1.9.2", "v1.9.1"]

    def listing(self, **platform):
        self.answer = signed(newer(platform=platform))
        VALIDATED.tick(now=T)

    def test_individual_component_pass_without_a_signed_upgrade_is_held(self):
        self.listing(kubevirt=[{"version": "v1.9.2", "status": "validated"}])
        target, held, note = VALIDATED.platform_offer("kubevirt", "v1.9.1", self.AVAILABLE, _next, _parse)
        self.assertIsNone(target)
        self.assertIn("v1.9.2", [e["version"] for e in held])
        self.assertIn("No signed tested combination", note)

    def test_uncovered_part_is_held(self):
        self.listing(kubevirt=[])
        target, held, note = VALIDATED.platform_offer("kubevirt", "v1.9.1", self.AVAILABLE, _next, _parse)
        self.assertIsNone(target)
        self.assertTrue(held)
        self.assertIn("No signed tested combination", note)

    def test_custom_skips_a_known_bad_release_but_retains_the_minor_step_rule(self):
        self.listing(kubevirt=[{"version": "v1.9.3", "status": "bad", "reason": "VMs do not start"}])
        VALIDATED.save_settings({"platform": "custom", "host": "any"})
        target, held, _ = VALIDATED.platform_offer("kubevirt", "v1.9.1", self.AVAILABLE, _next, _parse)
        self.assertEqual("v1.9.2", target)
        self.assertEqual([{"version":"v1.9.3", "status":"bad", "reason":"VMs do not start"}], held)


class SignedListStaysTests(Store):
    """The built-in list can be as new as the downloaded one, or newer, and
    unsigned: the tested sets still come from the signed one (#1895)."""
    OLD, NEW = "2026-12-01T00:00:00Z", "2026-12-08T00:00:00Z"
    HOST = "ubuntu-26.04-amd64"

    def setUp(self):
        super().setUp()
        self.row = {"topology": "single-node", "homestead": "2.9.1", "parts": {"k3s": "v1.37.3+k3s1", "cdi": "v1.66.1"},
                    "host": {"os": "ubuntu", "release": "26.04", "arch": "amd64", "kernel": "7.0.0-44-generic",
                             "sysctls": {"kernel.apparmor_restrict_unprivileged_unconfined": "0"}},
                    "tested": "2026-11-30", "install_run": "https://github.com/homestead-lab/homestead/actions/runs/42",
                    "upgrades_from": []}
        self.row["id"] = VALIDATED.COMBINATIONS.identity(self.row)
        self.published = signed(newer(self.OLD, combinations=[self.row]))

    def built_in(self, document):
        self.enterContext(mock.patch.object(BUNDLED, "LIST", document))

    def download(self, document, now=T):
        self.answer = document
        return VALIDATED.tick(now=now)

    def settings(self):
        role, read = VALIDATED.ROUTES[("GET", "/api/updates/validated")]
        self.assertEqual("viewer", role)
        return read(None)

    def sets(self):
        """The tested sets Settings shows, which are the ones a move or an install can use."""
        shown = self.settings()["combinations"]
        catalogue = VALIDATED.combination_catalog()
        self.assertEqual(shown, [row for row in VALIDATED.COMBINATIONS.rows(catalogue)
                                 if VALIDATED.COMBINATIONS.available(catalogue, row)])
        return shown

    def test_the_downloaded_list_is_used_when_the_built_in_one_is_the_same_without_its_signature(self):
        self.download(self.published)
        self.built_in({k: v for k, v in self.published.items() if k != "signature"})
        self.assertEqual("downloaded", self.settings()["source"])
        self.assertEqual([self.row], self.sets())

    def test_the_signed_list_is_downloaded_when_the_built_in_one_is_unsigned_and_as_new_or_newer(self):
        for generated in (self.OLD, self.NEW):
            with self.subTest(generated), tempfile.TemporaryDirectory() as folder, \
                    mock.patch.object(VALIDATED, "DATA_DIR", folder), \
                    mock.patch.object(BUNDLED, "LIST", newer(generated)):
                self.assertIn("downloaded", self.download(self.published))
                self.assertEqual([self.row], self.sets())
                self.assertEqual("", self.download(self.published, now=T + VALIDATED.EVERY), "the same list again")

    def test_a_newer_unsigned_built_in_list_serves_the_rest_and_settings_names_both(self):
        self.download(self.published)
        self.built_in(newer(self.NEW, platform={"longhorn": [{"version": "v1.13.0", "status": "validated"}]}))
        shown = self.settings()
        self.assertEqual(("built-in", self.NEW, self.OLD),
                         (shown["source"], shown["generated"], shown["combinations_generated"]))
        self.assertEqual("validated", VALIDATED.status("platform", "longhorn", "v1.13.0")["status"])
        self.assertEqual([self.row], self.sets())

    def test_a_later_signed_list_replaces_the_kept_one_even_when_it_names_no_sets(self):
        self.built_in(newer(self.NEW))
        self.download(self.published)
        self.assertEqual([self.row], self.sets())
        self.assertIn("downloaded", self.download(signed(newer("2026-12-02T00:00:00Z")), now=T + VALIDATED.EVERY))
        self.assertEqual([], self.sets(), "the publisher took them out")
        self.assertEqual("", self.download(self.published, now=T + 2 * VALIDATED.EVERY), "an older list does not return")
        self.assertEqual([], self.sets())

    def test_an_unsigned_built_in_list_never_offers_its_own_tested_sets(self):
        self.built_in({k: v for k, v in self.published.items() if k != "signature"} | {"generated": self.NEW})
        self.assertEqual([], self.sets())
        self.assertIsNone(self.settings()["combinations_generated"])
        self.download(signed(newer(self.OLD)))
        self.assertEqual([], self.sets(), "the signed list names no set")
        self.download(signed(newer("2026-12-02T00:00:00Z", combinations=[{**self.row, "withdrawn": True}])),
                      now=T + VALIDATED.EVERY)
        self.assertEqual("2026-12-02T00:00:00Z", self.settings()["combinations_generated"])
        self.assertEqual([], self.sets(), "the signed list withdrew it")

    def test_a_version_the_newer_built_in_list_calls_bad_withholds_its_tested_sets(self):
        """An unsigned list can hold a tested set back. It cannot clear what the signed one calls bad."""
        kernel = {"package": "linux-image-7.0.0-44-generic", "version": "7.0.0-44.44"}
        cdi = {"version": "v1.66.1"}
        bad, good = {"status": "bad"}, {"status": "validated"}
        mitigated = {**bad, "workaround": {"sysctl": self.row["host"]["sysctls"]}}
        for name, ours, theirs, offered in (
                ("platform", {}, {"platform": {"cdi": [cdi | bad]}}, False),
                ("platform, validated before", {"platform": {"cdi": [cdi | good]}},
                 {"platform": {"cdi": [{"version": "1.66.1"} | bad]}}, False),
                ("kernel", {}, {"host": {self.HOST: [kernel | bad]}}, False),
                ("kernel, its workaround no longer enough", {"host": {self.HOST: [kernel | mitigated]}},
                 {"host": {self.HOST: [kernel | bad]}}, False),
                ("kernel with the workaround the set was tested with", {}, {"host": {self.HOST: [kernel | mitigated]}}, True),
                ("signed says bad", {"platform": {"cdi": [cdi | bad]}}, {"platform": {"cdi": [cdi | good]}}, False),
                ("another version", {}, {"platform": {"cdi": [{"version": "v1.66.0"} | bad]}}, True)):
            with self.subTest(name), tempfile.TemporaryDirectory() as folder, \
                    mock.patch.object(VALIDATED, "DATA_DIR", folder), \
                    mock.patch.object(BUNDLED, "LIST", newer(self.NEW, **theirs)):
                self.assertIn("downloaded", self.download(signed(newer(self.OLD, combinations=[self.row], **ours))))
                self.assertEqual([self.row] if offered else [], self.sets())
                for version, status in ((e["version"], e["status"]) for e in theirs.get("platform", {}).get("cdi", [])):
                    if status == "bad":
                        found = VALIDATED.platform_entry(VALIDATED.combination_catalog(), "cdi", version)
                        self.assertEqual("bad", found["status"], "a custom move refuses it too")

    def test_a_set_the_newer_built_in_list_withdraws_is_held_back(self):
        other = {**self.row, "parts": {**self.row["parts"], "cdi": "v1.66.0"}}
        other["id"] = VALIDATED.COMBINATIONS.identity(other)
        warned = {k: v for k, v in self.row.items() if k not in ("tested", "upgrades_from")} | {
            "topology": "three-server-ha", "parts": {**self.row["parts"], "longhorn": "v1.13.0"},
            "kernel_package_version": "7.0.0-44.44", "recovery_seconds": 129, "blocked_volumes": ["rwx"]}
        warned["id"] = VALIDATED.COMBINATIONS.conditional_id(warned)
        self.download(signed(newer(self.OLD, static_combinations=[
            {**row, "kernel_package_version": "7.0.0-44.44"} for row in (self.row, other)], conditional_combinations=[warned],
            validated_with_storage_warning=[{"id": warned["id"], "tested": "2026-11-30", "rolling_homestead": "2.9.1",
                                             "rolling_run": self.row["install_run"] + "3"}])))

        def shown():
            return [row["id"] for row in self.settings()["combinations"]]
        self.assertEqual([self.row["id"], other["id"], warned["id"]], shown())
        self.built_in(newer(self.NEW, combinations=[{**self.row, "withdrawn": True}]))
        self.assertEqual([other["id"], warned["id"]], shown(), "whatever section names it")
        self.built_in(newer(self.NEW, conditional_combinations=[{**warned, "withdrawn": True}]))
        self.assertEqual([self.row["id"], other["id"]], shown())

    def test_a_newer_signed_built_in_list_is_used_whole(self):
        self.download(self.published)
        self.built_in(signed(newer(self.NEW)))
        self.assertEqual("built-in", self.settings()["source"])
        self.assertEqual([], self.sets(), "the newer signed list names no set")
        self.assertEqual("", self.download(self.published, now=T + VALIDATED.EVERY))


class KernelTests(Store):
    FACTS = {"id": "ubuntu", "version": "26.04", "arch": "x86_64", "kernel": "7.0.0-43-generic",
             "kernel_package_version": "7.0.0-43.43"}

    def test_the_running_kernel_s_status_and_its_alert(self):
        found = VALIDATED.kernel_status(self.FACTS)
        self.assertEqual(("bad", "ubuntu-26.04-amd64"), (found["status"], found["key"]))
        alert = VALIDATED.kernel_alert("node-a", self.FACTS, "/nodes")
        self.assertEqual("node-a runs kernel 7.0.0-43-generic, which breaks KubeVirt VMs", alert["title"])
        self.assertEqual("degraded", alert["severity"])
        good = {**self.FACTS, "kernel": "7.0.0-44-generic", "kernel_package_version": "7.0.0-44.44"}
        self.assertEqual("untested", VALIDATED.kernel_status(good)["status"])
        self.assertIsNone(VALIDATED.kernel_alert("node-a", good, "/nodes"))

    def test_off_the_validated_tier_kernels_are_not_covered(self):
        other = {**self.FACTS, "version": "24.04"}
        self.assertEqual("not-covered", VALIDATED.kernel_status(other)["status"])
        self.assertIsNone(VALIDATED.kernel_alert("node-a", other, "/nodes"))
        self.assertEqual("unknown", VALIDATED.kernel_status({**self.FACTS, "kernel_package_version": ""})["status"])

    def test_the_host_read_carries_the_architecture_and_kernel_package(self):
        import homestead_host_os as HOST_OS
        facts = HOST_OS.parse("OSID ubuntu 26.04\nKERNEL 7.0.0-43-generic\nARCH x86_64\nPKG apt\nKPKG 7.0.0-43.43\nEND\n")
        self.assertEqual(("x86_64", "7.0.0-43.43"), (facts["arch"], facts["kernel_package_version"]))
        self.assertIn("""dpkg-query -W -f='${db:Status-Status} ${Version}' "linux-image-$(uname -r)\"""", HOST_OS.SCRIPT)
        self.assertIn("sed -n 's/^installed //p'", HOST_OS.SCRIPT)
        facts = HOST_OS.parse("SYSCTL kernel.apparmor_restrict_unprivileged_unconfined=0\nSYSCTL kernel.other=\nEND\n")
        self.assertEqual({"kernel.apparmor_restrict_unprivileged_unconfined": "0"}, facts["sysctl"], "an unread setting is left out")


class FixedInTests(Store):
    """A version the list marks bad, which a later Homestead copes with by
    applying the workaround itself (7.0.0-43: the AppArmor setting, #1419)."""
    FACTS = {"id": "ubuntu", "version": "26.04", "arch": "x86_64", "kernel": "7.0.0-43-generic",
             "kernel_package_version": "7.0.0-43.43"}
    APPLIED = {"kernel.apparmor_restrict_unprivileged_unconfined": "0"}

    def release(self, version):
        return mock.patch.object(VALIDATED.RELEASE_VERSION, "VERSION", version)

    def test_releases_compare_with_dev_before_their_release(self):
        order = ["2.8.334", "2.8.335-dev.13", "2.8.335-dev.14", "2.8.335-dev.15", "2.8.335", "2.8.336-dev.1"]
        self.assertEqual(order, sorted(order, key=VALIDATED._release_key))
        self.assertIsNone(VALIDATED._release_key("next"))

    def test_from_its_release_on_a_host_with_the_fix_in_place_runs_a_validated_kernel(self):
        with self.release("2.8.335-dev.15"):
            found = VALIDATED.kernel_status({**self.FACTS, "sysctl": self.APPLIED})
            self.assertEqual(("validated", "bad", "2.8.335-dev.14"), (found["status"], found["was"], found["fixed_in"]))
            self.assertIsNone(VALIDATED.kernel_alert("node-a", {**self.FACTS, "sysctl": self.APPLIED}, "/nodes"))

    def test_until_the_fix_is_in_place_the_host_still_runs_a_bad_kernel(self):
        with self.release("2.8.335"):
            for facts in (self.FACTS, {**self.FACTS, "sysctl": {"kernel.apparmor_restrict_unprivileged_unconfined": "1"}}):
                with self.subTest(facts=facts.get("sysctl")):
                    self.assertEqual("bad", VALIDATED.kernel_status(facts)["status"])
                    self.assertIsNotNone(VALIDATED.kernel_alert("node-a", facts, "/nodes"))

    def test_an_earlier_release_still_treats_it_as_bad(self):
        for release in ("2.8.334", "2.8.335-dev.13"):
            with self.subTest(release), self.release(release):
                self.assertEqual("bad", VALIDATED.kernel_status({**self.FACTS, "sysctl": self.APPLIED})["status"])

    def test_on_a_host_that_runs_no_vms_a_kernel_that_breaks_only_vms_is_validated(self):
        with self.release("2.8.334"):
            found = VALIDATED.kernel_status({**self.FACTS, "runs_vms": False})
            self.assertEqual(("validated", "bad", True), (found["status"], found["was"], found["unaffected"]))
            self.assertIsNone(VALIDATED.kernel_alert("node-a", {**self.FACTS, "runs_vms": False}, "/nodes"))
            for runs_vms in (True, None):
                with self.subTest(runs_vms=runs_vms):
                    self.assertEqual("bad", VALIDATED.kernel_status({**self.FACTS, "runs_vms": runs_vms})["status"],
                                     "running VMs, or not known: still bad")

    def test_a_version_that_breaks_something_else_too_still_matters(self):
        entry = {"status": "bad", "affects": ["kubevirt", "longhorn"]}
        self.assertFalse(VALIDATED.unused(entry, {"runs_vms": False}), "Longhorn is used on every host")
        self.assertFalse(VALIDATED.unused({"status": "bad", "affects": []}, {"runs_vms": False}), "breaks something unnamed")
        self.assertFalse(VALIDATED.unused({"status": "bad", "affects": ["kubevirt"]}), "no facts, no exception")

    def test_fixed_in_is_a_release_on_a_bad_version_only(self):
        entry = {"package": "linux-image-x", "version": "1", "affects": []}
        for bad_entry, words in (({**entry, "status": "validated", "fixed_in": "2.8.335"}, "fixed_in"),
                                 ({**entry, "status": "bad", "fixed_in": "soon"}, "fixed_in")):
            with self.subTest(bad_entry), self.assertRaisesRegex(ValueError, words):
                VALIDATED.check(newer(host={"ubuntu-26.04-amd64": [bad_entry]}))
        VALIDATED.check(newer(host={"ubuntu-26.04-amd64": [{**entry, "status": "bad", "fixed_in": "2.8.335-dev.14"}]}))


class ScriptTests(unittest.TestCase):
    def test_sign_then_verify_and_keygen_keeps_the_private_key_off_disk(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name, "validated-versions.json")
        path.write_text(json.dumps(newer()))
        script = str(ROOT / "scripts" / "validated_versions.py")
        env = {**os.environ, "VALIDATED_VERSIONS_KEY": SECRET.hex()}
        subprocess.run([sys.executable, script, "sign", str(path)], check=True, env=env, capture_output=True)
        done = subprocess.run([sys.executable, script, "verify", str(path), PUBLIC], capture_output=True, text=True)
        self.assertEqual(0, done.returncode, done.stderr)
        made = subprocess.run([sys.executable, script, "keygen"], capture_output=True, text=True, check=True)
        secret = made.stdout.strip()
        self.assertEqual(64, len(secret))
        self.assertIn(ED25519.public_key(bytes.fromhex(secret)).hex(), made.stderr)
        self.assertNotIn(secret, made.stderr)

    def test_a_built_in_list_that_names_tested_sets_is_signed_and_a_refresh_keeps_the_signature(self):
        def checked(document):
            VALIDATED.check(document)
            return not VALIDATED.names_sets(document) or VALIDATED.verify(document)
        self.assertTrue(checked(BUNDLED.LIST), "refresh the built-in list with scripts/validated_versions.py bundle, "
                                               "which keeps the published list's signature")
        spec = importlib.util.spec_from_file_location("validated_versions_script", ROOT / "scripts" / "validated_versions.py")
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        published, module = Path(folder.name, "list.json"), Path(folder.name, "bundled.py")
        source = (ROOT / "server" / "homestead_validated_bundled.py").read_text(encoding="utf-8")
        source = re.sub(r'"generated": "[^"]*"|\'generated\': \'[^\']*\'', '"generated": "2026-11-19T00:00:00Z"', source)
        module.write_text(source, encoding="utf-8")
        row = {"topology": "single-node", "homestead": "2.9.1", "parts": {"k3s": "v1.37.3+k3s1"},
               "host": {"os": "ubuntu", "release": "26.04", "arch": "amd64", "kernel": "7.0.0-44-generic",
                        "sysctls": {"kernel.apparmor_restrict_unprivileged_unconfined": "0"}},
               "tested": "2026-12-01", "install_run": "https://github.com/homestead-lab/homestead/actions/runs/42",
               "upgrades_from": []}
        row["id"] = VALIDATED.COMBINATIONS.identity(row)
        document = signed(newer("2100-01-01T00:00:00Z", combinations=[row], platform={"k3s": [
            {"version": "v1.37.2+k3s1", "status": "bad", "reason": "it's \"quoted\" - " + "long words " * 30}]}))
        with mock.patch.object(VALIDATED, "PUBLIC_KEY", PUBLIC):
            published.write_text(json.dumps({k: v for k, v in document.items() if k != "signature"}))
            with self.assertRaisesRegex(SystemExit, "signature does not match"):
                script.bundle(published, module)
            for text, words in (("", "is not a usable version list"), ("{}", "no generated time"),
                                (json.dumps(signed(newer("2026-11-01T00:00:00Z"))), "older than the built-in list")):
                published.write_text(text)
                with self.subTest(words), self.assertRaisesRegex(SystemExit, words), \
                        contextlib.redirect_stdout(io.StringIO()):
                    script.bundle(published, module)
            self.assertEqual(source, module.read_text(encoding="utf-8"), "a refused list changes nothing")
            published.write_text(json.dumps(document))
            with contextlib.redirect_stdout(io.StringIO()):
                script.bundle(published, module)
            refreshed = runpy.run_path(str(module))
            self.assertEqual(document, refreshed["LIST"])
            self.assertEqual(BUNDLED.FIRST_TIER, refreshed["FIRST_TIER"])
            self.assertTrue(checked(refreshed["LIST"]))
            self.assertFalse(checked({k: v for k, v in refreshed["LIST"].items() if k != "signature"}))


if __name__ == "__main__":
    unittest.main()
