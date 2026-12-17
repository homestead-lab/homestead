"""Choosing an OS update's first host and how long the other hosts wait for it (#1652).

Settings keep a first host ("" is automatic: the host with the fewest apps) and
the wait (1, 6, 12, 24 or 48 hours, a day by default). The review names the
first host it would use and the hosts that may be chosen, and a run can take
another first host for itself. The host Homestead's leader runs on is never the
first host: the server refuses it when asked, and a saved first host that is now
the leader's, not Ready or not part of the run falls back to automatic, saying
why. A run keeps the wait it started with; Continue keeps the stopped run's
first host and wait.

Reads go through the real kget, the real review and the real job store over the
fake API server (tests/test_os_rollout_hosts.Runs); the first host is picked by
the real homestead_os_canary.pick."""
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_os_canary as CANARY
import homestead_os_rollout as ROLLOUT
from rebind import keep_bound
from test_os_rollout import facts
from test_os_rollout_hosts import Runs, host

HOUR = 3600
T = 1_800_000_000


def app(name, node):
    return {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "namespace": "default", "uid": f"uid-{name}"},
            "spec": {"nodeName": node}, "status": {"phase": "Running"}}


class Choosing(Runs):
    """Three hosts, Homestead's leader on node-a; node-c runs the fewest apps."""
    def setUp(self):
        super().setUp()
        keep_bound(self, CANARY)
        self.add(app("web-1", "node-b"), app("web-2", "node-b"), app("db-1", "node-c"),
                 *(app(f"api-{n}", "node-a") for n in range(3)))

    def preview(self, *names):
        return ROLLOUT.ROUTES[("GET", "/api/os-updates/preview")][1](types.SimpleNamespace(query={"node": list(names)}, body={}))

    def post(self, **body):
        return ROLLOUT.ROUTES[("POST", "/api/os-updates/start")][1](types.SimpleNamespace(query={}, body=body))

    def save(self, **cfg):
        return ROLLOUT.ROUTES[("POST", "/api/os-updates/settings")][1](types.SimpleNamespace(query={}, body=cfg))["settings"]


class SettingsTests(Choosing):
    def test_by_default_the_first_host_is_automatic_and_the_others_wait_a_day(self):
        kept = ROLLOUT.settings()
        self.assertEqual(("", 24), (kept["canary"], kept["soak_h"]))

    def test_the_first_host_and_the_wait_are_kept(self):
        kept = self.save(canary="node-b", soak_h=6)
        self.assertEqual(("node-b", 6), (kept["canary"], kept["soak_h"]))
        self.assertEqual(("node-b", 6), (ROLLOUT.settings()["canary"], ROLLOUT.settings()["soak_h"]))
        self.assertEqual(("", 24), (self.save()["canary"], self.save()["soak_h"]), "left out: automatic and a day")

    def test_only_the_offered_waits_are_taken(self):
        for wait in (0, 1, 6, 12, 24, 48):
            self.assertEqual(wait, self.save(soak_h=wait)["soak_h"])
        for wait in (-1, 5, 72, "6", "0", True, False, None, 6.5):
            with self.assertRaisesRegex(ValueError, "1, 6, 12, 24 or 48"):
                self.save(soak_h=wait)

    def test_the_host_homesteads_leader_runs_on_is_refused(self):
        with self.assertRaisesRegex(ValueError, "Homestead's leader runs on node-a"):
            self.save(canary="node-a")
        self.assertEqual("", ROLLOUT.settings()["canary"], "nothing was saved")

    def test_a_first_host_that_is_not_a_name_is_refused(self):
        for bad in (5, ["node-b"], "x" * 300):
            with self.assertRaises(ValueError):
                self.save(canary=bad)

    def test_the_report_offers_every_host_but_the_leaders_when_asked(self):
        route = ROLLOUT.ROUTES[("GET", "/api/os-updates")][1]
        self.assertEqual(["node-b", "node-c"], route(types.SimpleNamespace(query={"choices": "1"}, body={}))["canary_choices"])
        self.assertNotIn("canary_choices", route(types.SimpleNamespace(query={}, body={})), "the polls do not read the leader")

    def test_with_the_leaders_host_unknown_no_host_is_offered(self):
        self.own = ""
        self.assertEqual([], ROLLOUT.report(choices=True)["canary_choices"])

    def test_a_saved_first_host_the_leader_moved_onto_does_not_block_saving(self):
        self.save(canary="node-b", soak_h=6)
        self.own = "node-b"
        kept = self.save(canary="node-b", soak_h=12, schedule={"enabled": True, "days": ["sun"], "hour": 5})
        self.assertEqual(("node-b", 12, 5), (kept["canary"], kept["soak_h"], kept["schedule"]["hour"]))
        self.save(canary="", soak_h=12)
        with self.assertRaisesRegex(ValueError, "Homestead's leader runs on node-b"):
            self.save(canary="node-b")

    def test_a_first_host_the_cluster_does_not_have_is_refused(self):
        with self.assertRaisesRegex(ValueError, "node-x is not a host of this cluster"):
            self.save(canary="node-x")
        self.assertEqual("", ROLLOUT.settings()["canary"])

    def test_a_new_first_host_is_not_saved_when_the_hosts_cannot_be_read(self):
        with mock.patch.object(ROLLOUT, "_nodes", side_effect=OSError("timed out")):
            with self.assertRaisesRegex(ValueError, "The hosts could not be read"):
                self.save(canary="node-b")


class FirstHostTests(Choosing):
    def test_automatic_takes_the_host_with_the_fewest_apps_that_is_not_the_leaders(self):
        rollout = ROLLOUT.start("asked")
        self.assertEqual(("node-c", ["node-c", "node-b", "node-a"]), (rollout["canary"], rollout["nodes"]))
        self.assertNotIn("canary_fallback", rollout)

    def test_the_saved_first_host_goes_first(self):
        self.save(canary="node-b")
        rollout = ROLLOUT.start("asked")
        self.assertEqual(("node-b", ["node-b", "node-c", "node-a"]), (rollout["canary"], rollout["nodes"]))

    def test_the_weekly_window_uses_the_saved_first_host(self):
        self.save(canary="node-b")
        ROLLOUT._open_window(ROLLOUT._load(), T)
        rollout = ROLLOUT._load()["rollout"]
        self.assertEqual(("schedule", "node-b"), (rollout["reason"], rollout["canary"]))

    def test_a_saved_first_host_that_now_runs_the_leader_falls_back_and_says_so(self):
        self.save(canary="node-b")
        self.own = "node-b"
        rollout = ROLLOUT.start("asked")
        self.assertEqual("node-c", rollout["canary"])
        self.assertEqual("node-b", rollout["nodes"][-1], "the leader's host still goes last")
        self.assertIn("node-b, the first host in the settings, runs Homestead's leader", rollout["canary_fallback"])
        state = ROLLOUT._load()
        ROLLOUT.step(state, now=1000)
        self.assertIn("node-c goes first instead", state["rollout"]["message"], "a run nobody reviewed says it too")

    def test_a_saved_first_host_that_is_not_ready_falls_back(self):
        self.save(canary="node-b")
        self.kube.discard("/api/v1/nodes/node-b")
        self.add(host("node-b", ready=False))
        rollout = ROLLOUT.start("asked")
        self.assertEqual(("node-c", ["node-c", "node-a"]), (rollout["canary"], rollout["nodes"]))
        self.assertIn("node-b, the first host in the settings, is not Ready", rollout["canary_fallback"])

    def test_a_saved_first_host_outside_the_run_falls_back(self):
        self.save(canary="node-b")
        rollout = ROLLOUT.start("asked-hosts", only=["node-a", "node-c"])
        self.assertEqual("node-c", rollout["canary"])
        self.assertIn("node-b, the first host in the settings, is not part of this update", rollout["canary_fallback"])

    def test_a_run_of_one_host_has_no_first_host_to_wait_for(self):
        self.save(canary="node-b")
        rollout = ROLLOUT.start("asked-hosts", only=["node-b"])
        self.assertEqual("", rollout["canary"])
        self.assertNotIn("canary_fallback", rollout)

    def test_a_first_host_passed_in_that_runs_the_leader_is_never_used(self):
        rollout = ROLLOUT.start("asked", canary="node-a")
        self.assertEqual("node-c", rollout["canary"])
        self.assertEqual("node-a", rollout["nodes"][-1])


class ReviewTests(Choosing):
    def test_the_review_names_the_first_host_from_the_setting_and_who_may_go_first(self):
        self.save(canary="node-b")
        review = self.preview("node-a", "node-b", "node-c")
        self.assertEqual({"name": "node-b", "chosen": "node-b", "auto": "node-c", "fallback": "", "choices": ["node-b", "node-c"]},
                         review["first_host"])
        self.assertEqual(["node-b", "node-c", "node-a"], [h["node"] for h in review["hosts"]], "in the order they would run")
        self.assertEqual(24 * HOUR, review["soak_s"])

    def test_with_no_saved_first_host_the_review_names_the_automatic_one(self):
        first = self.preview("node-a", "node-b", "node-c")["first_host"]
        self.assertEqual(("node-c", "", "node-c"), (first["name"], first["chosen"], first["auto"]))

    def test_the_review_says_why_the_saved_first_host_is_not_used(self):
        self.save(canary="node-b")
        first = self.preview("node-a", "node-c")["first_host"]
        self.assertEqual(("node-c", ["node-c"]), (first["name"], first["choices"]))
        self.assertEqual("node-b, the first host in the settings, is not part of this update. node-c goes first instead.",
                         first["fallback"])
        self.kube.discard("/api/v1/nodes/node-b")
        self.add(host("node-b", ready=False))
        self.assertIn("is not part of this update", self.preview("node-a", "node-c")["first_host"]["fallback"],
                      "outside the run and not Ready: outside the run first")
        self.assertIn("node-b, the first host in the settings, is not Ready",
                      self.preview("node-a", "node-b", "node-c")["first_host"]["fallback"])
        self.own = "node-b"
        first = self.preview("node-a", "node-b", "node-c")["first_host"]
        self.assertEqual(("node-c", ["node-a", "node-c"]), (first["name"], first["choices"]))
        self.assertIn("runs Homestead's leader", first["fallback"])

    def test_a_review_of_one_host_has_no_first_host(self):
        self.save(canary="node-b")
        first = self.preview("node-b")["first_host"]
        self.assertEqual(("", [], ""), (first["name"], first["choices"], first["fallback"]))

    def test_the_wait_is_part_of_what_is_agreed(self):
        token = self.preview("node-a", "node-b")["review_token"]
        self.save(soak_h=6)
        review = self.preview("node-a", "node-b")
        self.assertEqual(6 * HOUR, review["soak_s"])
        self.assertNotEqual(token, review["review_token"])

    def test_a_run_can_take_another_first_host_for_itself(self):
        self.save(canary="node-c")
        token = self.preview("node-a", "node-b", "node-c")["review_token"]
        rollout = self.post(nodes=["node-a", "node-b", "node-c"], canary="node-b", review_token=token)["rollout"]
        self.assertEqual(("node-b", ["node-b", "node-c", "node-a"]), (rollout["canary"], rollout["nodes"]))
        self.assertEqual("node-c", ROLLOUT.settings()["canary"], "for this run only")

    def test_automatic_for_this_run_overrides_the_setting(self):
        self.save(canary="node-b")
        token = self.preview("node-a", "node-b", "node-c")["review_token"]
        rollout = self.post(nodes=["node-a", "node-b", "node-c"], canary="", review_token=token)["rollout"]
        self.assertEqual("node-c", rollout["canary"])

    def test_with_no_answer_the_run_takes_the_setting(self):
        self.save(canary="node-b")
        token = self.preview("node-a", "node-b", "node-c")["review_token"]
        self.assertEqual("node-b", self.post(nodes=["node-a", "node-b", "node-c"], review_token=token)["rollout"]["canary"])

    def test_the_leaders_host_is_refused_as_this_runs_first_host(self):
        token = self.preview("node-a", "node-b", "node-c")["review_token"]
        with self.assertRaisesRegex(ValueError, "Homestead's leader runs on node-a, so it cannot go first"):
            self.post(nodes=["node-a", "node-b", "node-c"], canary="node-a", review_token=token)
        self.assertNotIn("rollout", ROLLOUT._load(), "nothing started")

    def test_a_first_host_outside_the_run_is_refused(self):
        token = self.preview("node-a", "node-b")["review_token"]
        for bad in ("node-c", 5):
            with self.assertRaisesRegex(ValueError, "not one of the hosts in this update"):
                self.post(nodes=["node-a", "node-b"], canary=bad, review_token=token)
        self.assertNotIn("rollout", ROLLOUT._load())


class WaitTests(Choosing):
    def monitoring(self):
        ROLLOUT.start("asked", restart="never")
        self.soak()
        self.enterContext(mock.patch.object(time, "time", return_value=T + 180))
        self.health = self.enterContext(mock.patch.object(CANARY, "checks", return_value=""))
        self.log = self.enterContext(mock.patch.object(CANARY, "_log", return_value=[]))
        self.active = self.enterContext(mock.patch.object(CANARY, "_active", return_value=[]))
        job = ROLLOUT.OPS.stored()[0]
        job["status"], _, _ = ROLLOUT.job_status(job)
        ROLLOUT.OPS._write([job])
        monitor = ROLLOUT.OPS._public(job)["os_monitoring"]
        self.assertEqual(("node-c", "node-b", "never", T + 24 * HOUR),
                         tuple(monitor[k] for k in ("first", "next", "restart", "until")))
        self.assertEqual(monitor, ROLLOUT.report()["rollout"]["os_monitoring"])
        return dict(id=monitor["id"], token=monitor["token"], confirm=True)

    def test_skip_current_wait_only_after_confirmation_and_fresh_leader_checks(self):
        body = self.monitoring()
        role, post = ROLLOUT.ROUTES["POST", "/api/os-updates/skip-wait"]
        self.assertEqual("admin", role)
        for wrong in (dict(confirm=1), dict(token="old"), dict(id="another")):
            with self.assertRaises(ValueError):
                post(types.SimpleNamespace(body=body | wrong))
        self.assertTrue(post(types.SimpleNamespace(body=body))["ok"])
        with self.assertRaises(ValueError):
            ROLLOUT.skip_wait(body)
        self.assertNotIn("os_monitoring", ROLLOUT.report()["rollout"])
        # A new leader reads the request from disk and continues the existing run.
        self.bind()
        ROLLOUT.tick(now=T + 200)
        run = ROLLOUT._load()["rollout"]
        self.assertEqual(2, self.health.call_count)
        self.assertTrue(run["canary_passed"])
        self.assertEqual(T + 200, run["wait_skipped_at"])
        self.assertEqual(body["id"], run["id"])
        self.assertEqual(24, ROLLOUT.settings()["soak_h"])
        self.assertIn("skipped", run["results"][0]["note"])
        job = ROLLOUT.OPS.stored()[0]
        ROLLOUT.job_status(job)
        self.assertNotIn("os_monitoring", job)

    def test_skip_never_bypasses_repairs_pending_alerts_or_an_unhealthy_host(self):
        body = self.monitoring()
        self.health.return_value = "node-c is not Ready"
        with self.assertRaisesRegex(ValueError, "not Ready"):
            ROLLOUT.skip_wait(body)
        self.health.return_value = ""
        self.active.return_value = [dict(severity="critical", since=T+70, title="disk issue")]
        with self.assertRaisesRegex(ValueError, "disk issue"):
            ROLLOUT.skip_wait(body)
        key = CANARY.VOLUME + "library"
        self.log.return_value = [dict(id=1, at=T+60, phase="raised", key=key, severity="degraded")]
        self.active.return_value = [dict(key=key)]
        with self.assertRaisesRegex(ValueError, "repairing library"):
            ROLLOUT.skip_wait(body)
        self.assertNotIn("skip_request", ROLLOUT._load()["rollout"])

    def test_alert_after_confirmation_stops_the_run_before_the_next_host(self):
        ROLLOUT.skip_wait(self.monitoring())
        self.log.return_value = [dict(id=1, at=T+190, phase="raised", severity="critical", title="disk fault")]
        ROLLOUT.tick(now=T+200)
        run = ROLLOUT._load()["rollout"]
        self.assertEqual(("stopped", 1), (run["status"], run["index"]))
        self.assertIn("disk fault", run["message"])

    def test_skip_lapses_during_leader_loss_and_does_not_replay(self):
        body = self.monitoring()
        ROLLOUT.skip_wait(body)
        ROLLOUT.tick(now=T + 310)
        self.assertEqual("canary", ROLLOUT._load()["rollout"]["phase"])
        with self.assertRaises(ValueError):
            ROLLOUT.skip_wait(body)

    def test_pending_condition_after_confirmation_keeps_the_existing_timer(self):
        body = self.monitoring()
        ROLLOUT.skip_wait(body)
        self.active.return_value = [dict(severity="critical", since=T+185, title="disk issue")]
        ROLLOUT.tick(now=T + 200)
        run = ROLLOUT._load()["rollout"]
        self.assertIn("disk issue", run["message"])
        self.assertNotIn("skip_request", run)
        self.active.return_value = []
        ROLLOUT.tick(now=T + 220)
        self.assertEqual("canary", ROLLOUT._load()["rollout"]["phase"])
        self.assertEqual(T + 24 * HOUR, ROLLOUT.report()["rollout"]["os_monitoring"]["until"])

    def test_skip_refuses_a_cancelled_job_or_changed_restart_permission(self):
        body = self.monitoring()
        job = ROLLOUT.OPS.stored()[0]
        ROLLOUT.OPS._write([dict(job, status="cancelled")])
        with self.assertRaisesRegex(ValueError, "no longer active"):
            ROLLOUT.skip_wait(body)
        ROLLOUT.OPS._write([job])
        state = ROLLOUT._load()
        state["rollout"]["restart"] = "when-needed"
        ROLLOUT._save(state)
        with self.assertRaisesRegex(ValueError, "changed"):
            ROLLOUT.skip_wait(body)
        self.assertNotIn("skip_request", ROLLOUT._load()["rollout"])

    def test_skip_refuses_an_ended_wait_or_a_concurrent_stop(self):
        body = self.monitoring()
        with mock.patch.object(time, "time", return_value=T + 24 * HOUR):
            with self.assertRaises(ValueError):
                ROLLOUT.skip_wait(body)
        self.health.side_effect = lambda *a, **kw: ROLLOUT.stop() and ""
        with self.assertRaises(ValueError):
            ROLLOUT.skip_wait(body)
        self.assertNotIn("skip_request", ROLLOUT._load()["rollout"])

    def soak(self, rollout_id=None):
        for _ in range(12):
            ROLLOUT.tick(now=T)
            rollout = ROLLOUT._load()["rollout"]
            if rollout.get("phase") == "canary":
                return rollout
        self.fail(f"the run did not reach its first host's wait: {rollout.get('phase')}, {rollout.get('message')}")

    def look(self, soak, after):
        with mock.patch.object(CANARY, "checks", return_value=""), mock.patch.object(CANARY, "_log", return_value=[]), \
                mock.patch.object(CANARY, "_active", return_value=[]):
            return CANARY.watch(soak, now=soak["since"] + after)

    def test_the_run_keeps_the_wait_it_started_with(self):
        self.save(soak_h=6)
        self.assertEqual(6 * HOUR, ROLLOUT.start("asked")["soak_s"])
        self.save(soak_h=48)
        rollout = self.soak()
        self.assertEqual(6 * HOUR, rollout["soak"]["wait"])
        verdict, words = self.look(rollout["soak"], HOUR)
        self.assertEqual("wait", verdict)
        self.assertIn("follow in 5 h 0 min", words)
        self.assertEqual("go", self.look(rollout["soak"], 6 * HOUR)[0])

    def test_the_run_says_how_long_the_others_wait(self):
        state = {"rollout": {"id": "os-2", "status": "running", "phase": "next", "index": 1, "nodes": ["node-c", "node-a"],
                             "canary": "node-c", "soak_s": 6 * HOUR, "node": {}, "stop": False,
                             "results": [{"node": "node-c", "ok": True, "updates": 1, "restarted": True}]}}
        ROLLOUT.step(state, now=T)
        self.assertEqual("node-c is the canary: the other hosts follow after 6 hours of it passing", state["rollout"]["message"])

    def test_no_wait_is_kept_and_snapshot_as_no_wait(self):
        self.save(soak_h=0)
        self.assertEqual(0, ROLLOUT.settings()["soak_h"], "kept as no wait, not a day")
        self.assertEqual(0, ROLLOUT.start("asked")["soak_s"])

    def test_with_no_wait_the_others_follow_once_the_first_host_passes(self):
        state = {"rollout": {"id": "os-2", "status": "running", "phase": "next", "index": 1, "nodes": ["node-c", "node-a"],
                             "canary": "node-c", "soak_s": 0, "node": {}, "stop": False,
                             "results": [{"node": "node-c", "ok": True, "updates": 1, "restarted": True}]}}
        ROLLOUT.step(state, now=T)
        self.assertEqual(0, state["rollout"]["soak"]["wait"], "not a day")
        self.assertEqual("node-c is the canary: the other hosts follow once it passes its checks", state["rollout"]["message"])
        self.assertEqual(("go", "node-c passed its checks as the canary"), self.look(state["rollout"]["soak"], 0))

    def test_no_wait_still_stops_on_a_failed_check(self):
        with mock.patch.object(CANARY, "checks", return_value="node-c is not Ready"):
            verdict, words = CANARY.watch({"name": "node-c", "since": T, "wait": 0}, now=T)
        self.assertEqual("stop", verdict)
        self.assertIn("node-c is not Ready", words)

    def test_a_run_saved_without_a_wait_keeps_a_day(self):
        self.assertEqual(CANARY.SOAK, CANARY.wait_of({"name": "node-c", "since": T}))
        self.assertEqual(0, CANARY.wait_of({"name": "node-c", "since": T, "wait": 0}))

    def test_an_hour_is_enough_when_that_is_the_wait(self):
        verdict, words = self.look({"name": "node-c", "since": T, "wait": HOUR}, HOUR)
        self.assertEqual(("go", "node-c passed an hour as the canary"), (verdict, words))

    def test_a_soak_saved_before_the_wait_could_be_chosen_keeps_a_day(self):
        self.assertEqual("wait", self.look({"name": "node-c", "since": T}, 23 * HOUR)[0])
        self.assertEqual(("go", "node-c passed a day as the canary"), self.look({"name": "node-c", "since": T}, 24 * HOUR))

    def test_volume_repairs_keep_their_six_hours_whatever_the_wait(self):
        soak = {"name": "node-c", "since": T, "wait": HOUR}
        before = {"id": 1, "phase": "raised", "severity": "info", "at": T - 100, "title": "from before"}
        repairing = {"id": 5, "key": CANARY.VOLUME + "web-data", "phase": "raised", "severity": "degraded", "at": T + 60,
                     "title": "Volume web-data is degraded"}
        with mock.patch.object(CANARY, "checks", return_value=""), mock.patch.object(CANARY, "_log", return_value=[before, repairing]), \
                mock.patch.object(CANARY, "_active", return_value=[{"key": repairing["key"]}]):
            verdict, words = CANARY.watch(soak, now=T + 2 * HOUR)
        self.assertEqual("wait", verdict)
        self.assertIn("an hour passed. Waiting for Longhorn to finish repairing web-data", words)


def stopped(**extra):
    """A run of three hosts that stopped after node-b, its first, in its wait."""
    return {"id": "os-1", "status": "stopped", "reason": "asked", "nodes": ["node-b", "node-c", "node-a"], "index": 1,
            "canary": "node-b", "canary_failed": "an alert was raised while the canary soaked: x", "phase": "done", "node": {},
            "stop": True, "results": [{"node": "node-b", "ok": True, "restarted": True, "updates": 1, "note": "updated"}],
            "message": "node-b was updated first, and restarted, then its check stopped the update.", **extra}


class ContinueTests(Choosing):
    def setUp(self):
        super().setUp()
        self.hosts.facts["node-b"] = facts()

    def keep(self, rollout):
        state = ROLLOUT._load()
        state["rollout"] = rollout
        ROLLOUT._save(state)

    def ready_since(self, name, at):
        node = host(name)
        node["status"]["conditions"][0]["lastTransitionTime"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
        self.kube.discard(f"/api/v1/nodes/{name}")
        self.add(node)

    def test_continue_keeps_the_stopped_runs_first_host_and_wait(self):
        now = time.time()
        self.ready_since("node-b", now - 10 * HOUR)
        self.keep(stopped(soak_s=6 * HOUR))
        self.save(canary="node-c", soak_h=48)
        review = ROLLOUT.continue_preview(now=now)
        self.assertEqual(("node-b", 6 * HOUR), (review["canary"], review["soak_s"]))
        self.assertEqual(6 * HOUR, review["credit_s"], "the time already run counts, up to the run's own wait")
        rollout = ROLLOUT.continue_asked({"review_token": review["review_token"], "continues": "os-1"})["rollout"]
        self.assertEqual(("node-b", 6 * HOUR, 6 * HOUR), (rollout["canary"], rollout["soak_s"], rollout["canary_credit"]))

    def test_continue_keeps_no_wait(self):
        now = time.time()
        self.ready_since("node-b", now - 10 * HOUR)
        self.keep(stopped(soak_s=0))
        review = ROLLOUT.continue_preview(now=now)
        self.assertEqual((0, 0), (review["soak_s"], review["credit_s"]), "no wait, not a day")
        rollout = ROLLOUT.continue_asked({"review_token": review["review_token"], "continues": "os-1"})["rollout"]
        self.assertEqual(0, rollout["soak_s"])
        self.assertNotIn("canary_credit", rollout)

    def test_a_run_stopped_before_the_wait_could_be_chosen_keeps_a_day(self):
        self.keep(stopped())
        self.save(soak_h=1)
        review = ROLLOUT.continue_preview()
        self.assertEqual(24 * HOUR, review["soak_s"])
        rollout = ROLLOUT.continue_asked({"review_token": review["review_token"], "continues": "os-1"})["rollout"]
        self.assertEqual(24 * HOUR, rollout["soak_s"])

    def test_a_stopped_first_host_that_now_runs_the_leader_is_not_used_again(self):
        now = time.time()
        self.ready_since("node-b", now - 10 * HOUR)
        self.keep(stopped())
        self.own = "node-b"
        review = ROLLOUT.continue_preview(now=now)
        self.assertEqual("node-c", review["canary"])
        self.assertEqual(0, review["credit_s"], "the new first host has run nothing yet")
        self.assertIn("node-b, the stopped update's first host, runs Homestead's leader", review["first_host"]["fallback"])
        rollout = ROLLOUT.continue_asked({"review_token": review["review_token"], "continues": "os-1"})["rollout"]
        self.assertEqual(("node-c", "node-b"), (rollout["canary"], rollout["nodes"][-1]))
        self.assertNotIn("canary_credit", rollout)


if __name__ == "__main__":
    unittest.main()
