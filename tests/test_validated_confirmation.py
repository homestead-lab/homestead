"""New updates wait for a tested-versions list Homestead has confirmed this
month: the newer of the list's own date and the last download that returned it
(or a newer one). The list is republished only when it changes, so its date alone
would hold every update after a quiet month. Past STALE_DAYS, new moves, kernel
updates and tested installs wait with the reason, unless an admin allows going
on; anything already running carries on, and automatic updates wait."""
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_validated as VALIDATED
from test_validated_versions import Store, T, newer, signed

DAY = 86400


def at(stamp):
    return VALIDATED._when(stamp)


def tested_sets(case, document):
    """The list in use names tested sets, as the published list does (the lists
    these tests sign name none)."""
    case.enterContext(mock.patch.object(VALIDATED, "combination_catalog", return_value=document))


class ConfirmationTests(Store):
    """The list in these tests is dated 1 December 2026; T is mid-January 2027."""

    def setUp(self):
        super().setUp()
        self.answer = signed(newer(generated="2026-12-01T00:00:00Z"))

    def clock(self, when):
        self.enterContext(mock.patch.object(VALIDATED, "clock", lambda: when, create=True))

    def test_an_old_list_date_with_a_recent_download_lets_new_updates_start(self):
        VALIDATED.tick(now=T)
        self.assertGreater(T - at(self.answer["generated"]), 40 * DAY, "the list's own date is weeks old")
        self.clock(T + 29 * DAY)
        found = VALIDATED.confirmation()
        self.assertEqual((True, T, 29, ""), (found["ok"], found["confirmed"], found["age_days"], found["reason"]))
        VALIDATED.require_confirmed()
        VALIDATED.require_confirmed(automatic=True)

    def test_a_list_not_confirmed_for_thirty_days_holds_new_updates_with_the_reason(self):
        VALIDATED.tick(now=T)
        self.answer = OSError("no route to host")
        VALIDATED.tick(now=T + 20 * DAY)     # downloads fail from here on
        self.clock(T + 31 * DAY)
        found = VALIDATED.confirmation()
        self.assertFalse(found["ok"])
        self.assertEqual(31, found["age_days"])
        for words in ("31 days ago", time.strftime("%Y-%m-%d", time.gmtime(T)), "github.com", "every hour"):
            self.assertIn(words, found["reason"])
        self.assertLess(len(found["reason"].split(". ")[0]), 90, "the first sentence fits a notice")
        for automatic in (False, True):
            with self.subTest(automatic=automatic), self.assertRaisesRegex(ValueError, "last confirmed its tested-versions list"):
                VALIDATED.require_confirmed(automatic=automatic)
        self.assertEqual(found, VALIDATED.summary()["confirmation"], "Settings shows the same")

    def test_the_list_date_counts_when_no_download_ever_confirmed_it(self):
        generated = at(self.answer["generated"])
        self.enterContext(mock.patch.object(VALIDATED, "current", return_value=(self.answer, "built-in")))
        tested_sets(self, self.answer)
        self.clock(generated + 29 * DAY)
        self.assertTrue(VALIDATED.confirmation()["ok"], "an offline install keeps its built-in list until the limit")
        self.clock(generated + 31 * DAY)
        with self.assertRaisesRegex(ValueError, "31 days ago"):
            VALIDATED.require_confirmed()

    def test_a_download_older_than_the_list_in_use_does_not_confirm_it(self):
        VALIDATED.tick(now=T)
        self.answer = signed(newer(generated="2026-11-25T00:00:00Z"))
        VALIDATED.tick(now=T + 25 * DAY)
        self.assertEqual("2026-12-01T00:00:00Z", VALIDATED.current()[0]["generated"])
        self.clock(T + 31 * DAY)
        self.assertFalse(VALIDATED.confirmation()["ok"], "only the list in use, or a newer one, confirms it")
        self.answer = signed(newer(generated="2026-12-01T00:00:00Z"))
        VALIDATED.tick(now=T + 26 * DAY)
        self.assertEqual(T + 26 * DAY, VALIDATED.confirmation()["confirmed"], "the same list again confirms it")

    def test_a_newer_list_that_could_not_be_saved_confirms_nothing(self):
        write = VALIDATED.SHARED.write_json
        def full(path, *args, **kwargs):
            if path == VALIDATED._cache_path():
                raise OSError("No space left on device")
            return write(path, *args, **kwargs)
        with mock.patch.object(VALIDATED.SHARED, "write_json", side_effect=full):
            self.assertIn("No space left", VALIDATED.tick(now=T))
        self.assertEqual("built-in", VALIDATED.current()[1])
        self.clock(T)
        with self.assertRaisesRegex(ValueError, "wait until Homestead has downloaded its tested-versions list"):
            VALIDATED.require_confirmed()

    def test_a_first_download_older_than_the_built_in_list_confirms_nothing(self):
        self.answer = signed(newer(generated="2026-01-01T00:00:00Z"))
        VALIDATED.tick(now=T)
        self.clock(T)
        with self.assertRaisesRegex(ValueError, "wait until Homestead has downloaded its tested-versions list"):
            VALIDATED.require_confirmed()

    def test_a_download_recorded_by_an_older_release_counts(self):
        VALIDATED.SHARED.write_json(VALIDATED._state_path(), {"fetched": T, "tried": T, "error": ""})
        self.clock(T + 29 * DAY)
        self.assertEqual(T, VALIDATED.require_confirmed()["confirmed"])

    def test_a_clock_set_wrongly_never_passes_or_blocks_without_saying_why(self):
        VALIDATED.tick(now=T)
        self.clock(T - 3 * DAY)
        found = VALIDATED.confirmation()
        self.assertFalse(found["ok"], "a clock running behind is named")
        self.assertIn("clock", found["reason"])
        self.assertIn(time.strftime("%Y-%m-%d", time.gmtime(T - 3 * DAY)), found["reason"])
        self.clock(T + 400 * DAY)
        found = VALIDATED.confirmation()
        self.assertFalse(found["ok"])
        self.assertIn("The clock here reads " + time.strftime("%Y-%m-%d", time.gmtime(T + 400 * DAY)), found["reason"],
                      "a clock running ahead shows its reading next to the confirmation date")
        self.clock(T - 3600)
        self.assertTrue(VALIDATED.confirmation()["ok"], "a few hours between replicas' clocks is not a wrong clock")

    def test_a_corrected_clock_downloads_at_once_and_confirms_the_list(self):
        VALIDATED.tick(now=T + 400 * DAY)       # the clock ran ahead for this download
        self.clock(T)
        self.assertFalse(VALIDATED.confirmation()["ok"])
        self.assertEqual(1, len(self.fetched))
        VALIDATED.tick(now=T)                   # corrected: the next look, 20 seconds later
        self.assertEqual(2, len(self.fetched))
        self.assertEqual((True, T), (VALIDATED.confirmation()["ok"], VALIDATED.confirmation()["confirmed"]))
        VALIDATED.require_confirmed(automatic=True)

    def test_a_time_ahead_of_a_good_download_is_not_kept_as_a_confirmation(self):
        VALIDATED.tick(now=T)
        for state in ({"fetched": T + 400 * DAY}, {"confirmed": T + 400 * DAY, "fetched": T + 400 * DAY}):
            with self.subTest(state=state):
                VALIDATED.SHARED.write_json(VALIDATED._state_path(), {**state, "tried": T + 400 * DAY, "error": ""})
                # An older list is served, so this download confirms nothing itself.
                self.answer = signed(newer(generated="2026-11-25T00:00:00Z"))
                VALIDATED.tick(now=T)
                self.clock(at("2026-12-01T00:00:00Z") + 5 * DAY)
                found = VALIDATED.confirmation()
                self.assertEqual((True, at("2026-12-01T00:00:00Z")), (found["ok"], found["confirmed"]), "the list's date counts")

    def test_an_unconfirmed_list_is_tried_every_hour_and_a_confirmed_one_twice_a_day(self):
        VALIDATED.tick(now=T)
        self.answer = OSError("no route to host")
        VALIDATED.tick(now=T + 31 * DAY)
        self.assertEqual(2, len(self.fetched))
        VALIDATED.tick(now=T + 31 * DAY + 3599)
        self.assertEqual(2, len(self.fetched))
        self.answer = signed(newer(generated="2026-12-01T00:00:00Z"))
        VALIDATED.tick(now=T + 31 * DAY + 3600)
        self.assertEqual(3, len(self.fetched), "back online, it is confirmed within the hour")
        VALIDATED.tick(now=T + 31 * DAY + 3600 + 6 * 3600)
        self.assertEqual(3, len(self.fetched), "confirmed again: twice a day")

    def test_before_the_first_download_the_reason_says_so_and_no_permission_is_offered(self):
        self.answer = OSError("no route to host")
        VALIDATED.tick(now=T)
        self.clock(T)
        self.assertEqual(("built-in", {}), (VALIDATED.current()[1], VALIDATED.combination_catalog()))
        found = VALIDATED.confirmation()
        self.assertEqual((False, False, None), (found["ok"], found["can_allow"], found["allowed"]))
        self.assertTrue(found["reason"].startswith("Tested updates wait until Homestead has downloaded its tested-versions list."))
        self.assertIn("github.com", found["reason"])
        self.assertIn("Custom versions", found["reason"], "what an offline cluster can do")
        with self.assertRaises(ValueError) as refused:
            VALIDATED.require_confirmed()
        self.assertEqual(found["reason"], str(refused.exception), "no permission is offered: it would start nothing")
        with self.assertRaisesRegex(ValueError, "downloaded its tested-versions list"):
            VALIDATED.go_on({"go_on": True, "confirmed": found["confirmed"]}, "ada")
        self.answer = signed(newer(generated="2026-12-01T00:00:00Z"))
        VALIDATED.tick(now=T + 3600)
        self.clock(T + 3600)
        VALIDATED.require_confirmed()

    def test_an_admin_can_allow_going_on_with_a_built_in_list_that_names_tested_sets(self):
        built_in = signed(newer(generated="2026-12-01T00:00:00Z"))
        self.enterContext(mock.patch.object(VALIDATED, "current", return_value=(built_in, "built-in")))
        tested_sets(self, built_in)
        self.clock(at(built_in["generated"]) + 31 * DAY)
        found = VALIDATED.confirmation()
        self.assertEqual((False, True), (found["ok"], found["can_allow"]))
        VALIDATED.go_on({"go_on": True, "confirmed": found["confirmed"]}, "ada")
        VALIDATED.require_confirmed()

    def test_the_audit_line_says_whether_the_permission_was_given_or_withdrawn(self):
        import homestead_audit as AUDIT_LOG
        import homestead_routes as ROUTES
        VALIDATED.tick(now=T)
        self.clock(T + 31 * DAY)
        path = "/api/updates/validated/settings"
        route = VALIDATED.ROUTES[("POST", path)][1]
        self.addCleanup(ROUTES._clear_notes)
        for body, outcome in (({"go_on": True, "confirmed": T}, "old-list-allowed"),
                              ({"go_on": False, "confirmed": T}, "old-list-withdrawn"),
                              ({"policy": "validated"}, None)):
            with self.subTest(body=body):
                ROUTES._clear_notes()
                request = SimpleNamespace(method="POST", path=path, body=body, user="ada", role="admin", addr="192.0.2.10", conn=None)
                route(request)
                self.assertEqual(outcome, AUDIT_LOG.line(request, 200, 1, ROUTES._take_notes()).get("outcome"))

    def test_an_admin_can_allow_new_updates_for_thirty_days_and_automatic_updates_still_wait(self):
        VALIDATED.tick(now=T)
        self.clock(T + 31 * DAY)
        shown = VALIDATED.summary()["confirmation"]
        role, route = VALIDATED.ROUTES[("POST", "/api/updates/validated/settings")]
        self.assertEqual("admin", role)
        answer = route(SimpleNamespace(body={"go_on": True, "confirmed": shown["confirmed"]}, user="ada", role="admin"))
        allowed = answer["confirmation"]["allowed"]
        self.assertEqual(("ada", T + 31 * DAY, T + 61 * DAY), (allowed["by"], allowed["at"], allowed["until"]))
        self.assertEqual("validated", answer["settings"]["platform"], "the update policy is untouched")
        VALIDATED.require_confirmed()
        with self.assertRaisesRegex(ValueError, "Automatic updates wait"):
            VALIDATED.require_confirmed(automatic=True)
        self.clock(T + 61 * DAY + 1)
        with self.assertRaisesRegex(ValueError, "An admin can allow"):
            VALIDATED.require_confirmed()

    def test_allowing_holds_only_for_the_list_state_that_was_shown(self):
        VALIDATED.tick(now=T)
        self.clock(T + 10 * DAY)
        with self.assertRaisesRegex(ValueError, "nothing needs allowing"):
            VALIDATED.go_on({"go_on": True, "confirmed": T}, "ada")
        self.clock(T + 31 * DAY)
        with self.assertRaisesRegex(ValueError, "changed since"):
            VALIDATED.go_on({"go_on": True, "confirmed": T - DAY}, "ada")
        for body in ({"go_on": "yes", "confirmed": T}, {"go_on": True}, None, {"go_on": True, "confirmed": T, "x": 1}):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "Choose whether"):
                VALIDATED.go_on(body, "ada")
        VALIDATED.go_on({"go_on": True, "confirmed": T}, "ada")
        VALIDATED.require_confirmed()
        # Confirmed again, then unconfirmed for another month: a new decision.
        VALIDATED.tick(now=T + 32 * DAY)
        self.clock(T + 70 * DAY)
        with self.assertRaisesRegex(ValueError, "An admin can allow"):
            VALIDATED.require_confirmed()
        self.assertIsNone(VALIDATED.confirmation()["allowed"])

    def test_an_admin_can_take_the_permission_back(self):
        VALIDATED.tick(now=T)
        self.clock(T + 31 * DAY)
        VALIDATED.go_on({"go_on": True, "confirmed": T}, "ada")
        answer = VALIDATED.go_on({"go_on": False, "confirmed": T}, "ada")
        self.assertIsNone(answer["confirmation"]["allowed"])
        with self.assertRaisesRegex(ValueError, "An admin can allow"):
            VALIDATED.require_confirmed()
        VALIDATED.go_on({"go_on": False, "confirmed": T}, "ada")   # twice is fine

    def test_the_update_policy_route_still_saves_the_policy(self):
        role, route = VALIDATED.ROUTES[("POST", "/api/updates/validated/settings")]
        answer = route(SimpleNamespace(body={"policy": "custom"}, user="ada", role="admin"))
        self.assertEqual({"platform": "custom", "host": "any"}, answer["settings"])


class StartPointTests(Store):
    """Each place a person or the automatic updater starts something the list
    authorizes asks require_confirmed(); work already running does not."""

    def setUp(self):
        super().setUp()
        self.answer = signed(newer(generated="2026-12-01T00:00:00Z"))
        VALIDATED.tick(now=T)

    def stale(self):
        self.enterContext(mock.patch.object(VALIDATED, "clock", lambda: T + 31 * DAY, create=True))

    def test_a_validated_component_upgrade_waits_and_a_custom_one_does_not(self):
        import homestead_components as COMPONENTS
        started = self.enterContext(mock.patch.object(COMPONENTS, "upgrade", return_value={"ok": True}))
        self.enterContext(mock.patch.object(COMPONENTS.OPS, "stored", return_value=[]))
        request = SimpleNamespace(body={"component": "multus", "to": "v4.3.118"})
        self.stale()
        with self.assertRaisesRegex(ValueError, "last confirmed its tested-versions list"):
            COMPONENTS._upgrade_route(request)
        started.assert_not_called()
        VALIDATED.save_settings({"policy": "custom"})
        self.assertEqual({"ok": True}, COMPONENTS._upgrade_route(request), "custom versions do not use the tested sets")

    def test_an_os_update_run_with_a_reviewed_kernel_waits(self):
        import homestead_os_rollout as ROLLOUT
        kernel = {"kernel": "7.0.0-45-generic", "source_id": "a" * 64, "target_id": "b" * 64}
        review = {"blocked": "", "review_token": "t", "kernel_policy": "validated",
                  "hosts": [{"node": "node-1", "kernel_update": kernel}, {"node": "node-2", "kernel_update": {}}],
                  "first_host": {"choices": ["node-1", "node-2"]}}
        self.enterContext(mock.patch.object(ROLLOUT, "preview", return_value=review))
        started = self.enterContext(mock.patch.object(ROLLOUT, "start", return_value={"nodes": ["node-1", "node-2"]}))
        self.stale()
        with self.assertRaisesRegex(ValueError, "last confirmed its tested-versions list"):
            ROLLOUT.start_asked({"nodes": ["node-1", "node-2"], "review_token": "t"})
        started.assert_not_called()
        review["hosts"][0]["kernel_update"] = {}
        self.assertTrue(ROLLOUT.start_asked({"nodes": ["node-1", "node-2"], "review_token": "t"})["ok"])

    def test_a_kernel_nobody_reviewed_waits_for_a_confirmed_list_even_when_an_admin_allowed_going_on(self):
        import homestead_host_os as HOST_OS
        offer = {"kernel": "7.0.0-45-generic", "version": "7.0.0-45.45", "source_id": "a" * 64, "target_id": "b" * 64}
        self.enterContext(mock.patch.object(HOST_OS.KERNEL_COMBINATION, "updates", return_value={"node-1": offer}))
        self.enterContext(mock.patch.object(HOST_OS.KERNEL_HOLD, "applies", return_value=True))
        self.enterContext(mock.patch.object(HOST_OS.KERNEL_HOLD, "install_command", return_value="install-kernel"))
        launched = self.enterContext(mock.patch.object(HOST_OS, "_launch_command", return_value="apt"))
        self.enterContext(mock.patch.object(HOST_OS.OPS, "stored", return_value=[]))
        facts = {"package_manager": "apt"}
        HOST_OS._launch_upgrade("node-1", facts, {"node": "node-1"})
        self.assertIn("install-kernel", launched.call_args[0][2], "confirmed: the weekly run installs the tested kernel")
        self.stale()
        VALIDATED.go_on({"go_on": True, "confirmed": T}, "ada")
        ref = {"node": "node-1"}
        HOST_OS._launch_upgrade("node-1", facts, ref)
        self.assertNotIn("install-kernel", launched.call_args[0][2], "the other packages go ahead, the kernel waits")
        self.assertNotIn("staged_kernel", ref)
        self.assertIn("last confirmed its tested-versions list", ref["kernel_waits"])
        # A run decides once, when it starts: what it decided holds on every host.
        HOST_OS._launch_upgrade("node-1", facts, {"node": "node-1", "kernel_rule": ""})
        self.assertIn("install-kernel", launched.call_args[0][2], "a run started on a confirmed list")
        self.enterContext(mock.patch.object(VALIDATED, "clock", lambda: T))
        ref = {"node": "node-1", "kernel_rule": "The list is old."}
        HOST_OS._launch_upgrade("node-1", facts, ref)
        self.assertNotIn("install-kernel", launched.call_args[0][2])
        self.assertEqual("The list is old.", ref["kernel_waits"])
        # A kernel a person reviewed when the run started carries on.
        reviewed = {"node": "node-1", "reviewed_kernel": {"source_id": "a" * 64, "target_id": "b" * 64}}
        HOST_OS._launch_upgrade("node-1", facts, reviewed)
        self.assertIn("install-kernel", launched.call_args[0][2])

    def test_a_new_vm_cluster_on_a_tested_set_waits_and_a_custom_one_does_not(self):
        import homestead_k3scluster as K3SC
        self.stale()
        with self.assertRaisesRegex(ValueError, "last confirmed its tested-versions list"):
            K3SC._installation({"version_policy": "tested"}, "homestead", False, 1, "")
        self.assertEqual("custom", K3SC._installation({"version_policy": "custom"}, "homestead", False, 1, "")["version_policy"])
        VALIDATED.go_on({"go_on": True, "confirmed": T}, "ada")
        try:
            K3SC._installation({"version_policy": "tested"}, "homestead", False, 1, "")
        except ValueError as error:
            self.assertNotIn("confirmed", str(error), "allowed: it goes on to look for a tested set")


if __name__ == "__main__":
    unittest.main()
