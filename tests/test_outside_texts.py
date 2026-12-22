"""What Kubernetes, Longhorn, a host or a pod said, where Homestead repeats it.

A job's message and Log, an alert and what is sent for it, a restore test's
last words and Longhorn's errors read by the rule the logs are read by
(homestead_log_view), for every role: the value of a password or a token is
hidden, the words around it stay. A text an earlier version kept reads the
same way, and an alert is not raised again because its words changed."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_alert_webhook as WEBHOOK
import homestead_alerts as ALERTS
import homestead_api_v1 as API_V1
import homestead_baseline as BASELINE
import homestead_cache as CACHE
import homestead_combination_move as COMBINATION
import homestead_cronjob_health as CRONJOBS
import homestead_fetch as FETCH
import homestead_job_errors as JOB_ERRORS
import homestead_lhcapacity as CAPACITY
import homestead_log_view as LOG_VIEW
import homestead_logalerts as LOGALERTS
import homestead_move_recovery as MOVE_RECOVERY
import homestead_move_state as MOVES
import homestead_operations as OPS
import homestead_os_rollout as ROLLOUT
import homestead_quiet_hours as QUIET
import homestead_rebuild_failures as REBUILDS
import homestead_recovery as RECOVERY
import homestead_restore_test as RT
import homestead_routes as ROUTER
import homestead_schedules as SCHEDULES
import homestead_self_data_prepare as PREPARE
import homestead_self_health as SELF_HEALTH
import homestead_shared as SHARED
import homestead_storage as STORAGE
import homestead_upgrades as UPGRADES
import homestead_uptime as UPTIME
import homestead_weekly_trim as TRIM
import server  # noqa: F401  (binds the modules and the route table)
from fakes.kube import Kube
from rebind import keep_bound
from test_viewer_log_lines import FORMS

PW = "".join(("pw-", "disk-7"))
SAID = "cannot reach the target: mount --db-password " + PW + " (code 32)"
LH = "longhorn.io/v1beta2"


def request(path, role="viewer", **query):
    return ROUTER.Request("GET", path, {key: [value] for key, value in query.items()}, {}, "someone", role)


class Kept(unittest.TestCase):
    """Homestead's files in a temporary folder."""

    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        keep_bound(self, OPS)
        self.enterContext(mock.patch.object(ALERTS, "DATA_DIR", self.tmp))
        self.enterContext(mock.patch.object(SHARED, "DIR", self.tmp))
        OPS.bind(lambda path: {}, self.tmp, lambda namespace, name: {})

    def alerts_file(self):
        return (Path(self.tmp) / "alerts.json").read_text(encoding="utf-8")


def words(said):
    """Every text in an answer. Times and an alert's version (a hash) are left
    out: a short PIN can stand in their digits."""
    if isinstance(said, dict):
        for name, value in said.items():
            if name != "version":
                yield from words(value)
    elif isinstance(said, (list, tuple)):
        for value in said:
            yield from words(value)
    elif isinstance(said, str):
        yield said


class EveryForm(Kept):
    def hides(self, value, *said):
        for one in said:
            texts = list(words(one))
            self.assertTrue(any(texts))
            for text in texts:
                self.assertNotIn(value, text)

    def test_a_job(self):
        for form, value in FORMS:
            said = "Import failed: " + form.format(value)
            with self.subTest(form=form):
                item = {"id": "a", "status": "running", "progress": 1, "ref": {}}
                OPS._finish(item, "failed", 100, said)
                OPS.note_output(item, [said])
                self.hides(value, item["message"], item["history"])
                self.assertIn("Import failed", item["message"])
                older = {"id": "b", "status": "failed", "progress": 1, "ref": {}, "message": said, "history": [{"m": said}]}
                self.hides(value, OPS._public(older)["message"], OPS._plain_steps(older))
                again = dict(item)
                self.assertFalse(OPS._finish(again, "failed", 100, said))        # the same words are no change

    def test_an_alert_and_what_is_sent_for_it(self):
        for number, (form, value) in enumerate(FORMS):
            said = "It said " + form.format(value)
            fact = {"key": f"k{number}", "category": "outage", "severity": "critical", "title": f"App is down: {said}",
                    "body": said, "more": said, "resolved": f"Cleared: {said}", "signals": {"error": said}, "urgent": True}
            with self.subTest(form=form):
                sent = ALERTS.observe({"test": [fact]}, now=1000)
                self.assertEqual(1, len([e for e in sent if e["key"] == fact["key"]]))
                self.hides(value, sent, [WEBHOOK.body(e) for e in sent], [WEBHOOK.notice(e) for e in sent],
                           ALERTS.active(), ALERTS.log(), ALERTS.plain_error(said), json.loads(self.alerts_file()))
                self.assertIn("App is down", sent[-1]["title"])
                self.hides(value, ALERTS.note({**fact, "key": "n"}))
                ended = ALERTS.withdraw(fact["key"], said, said)
                self.hides(value, ended)

    def test_a_jobs_last_look_that_raised(self):
        for form, value in FORMS:
            with self.subTest(form=form):
                item = {"kind": "volume-restore"}
                self.assertIsNone(JOB_ERRORS.failed(item, ValueError("It said " + form.format(value)), now=1000))
                self.hides(value, item)

    def test_a_restore_test(self):
        for form, value in FORMS:
            said = form.format(value)
            with self.subTest(form=form):
                kept = {RT.names.key(RT.RESULT): json.dumps({"at": 1, "ok": False, "message": said})}
                pod = {"status": {"containerStatuses": [{"name": "app", "state": {"waiting": {
                    "reason": "CrashLoopBackOff", "message": said}}}]}}
                self.hides(value, RT._shown(said), RT.last_result(kept)["message"], RT._waiting(pod))
        self.assertIsNone(RT.last_result({RT.names.key(RT.RESULT): "{"}))
        self.assertIsNone(RT.last_result({}))


NAMES = [form.format(name) for name in ("auth", "token", "secret", "key") for form in ("{}", "web-{}", "forward-{}", "{}-0", "app.{}")]
LEADS = ("web-auth: ", "lab/app-secret: ", "my-token: ", "x-api-key: ", "web-auth: my-token: ", "web-auth=", '"token": ', "--db-password ")


class AfterANameLikeAPassword(EveryForm):
    """An app can be named web-auth. A text that starts with its name hides
    what it would hide without it."""

    test_an_alert_and_what_is_sent_for_it = test_a_jobs_last_look_that_raised = test_a_restore_test = None

    def test_a_job(self):
        for lead in LEADS:
            for form, value in FORMS:
                with self.subTest(lead=lead, form=form):
                    self.hides(value, OPS.plain_message(lead + form.format(value)))

    def test_an_alert(self):
        for lead in LEADS:
            for form, value in FORMS:
                said = lead + form.format(value)
                with self.subTest(lead=lead, form=form):
                    self.hides(value, ALERTS.plain_error(said, limit=2000),
                               ALERTS._plain_fact({"key": "outage:app:lab/web-auth", "title": said, "body": said}))

    def test_a_log_line(self):
        for lead in LEADS:
            for form, value in FORMS:
                with self.subTest(lead=lead, form=form):
                    self.hides(value, LOG_VIEW.outside(lead + form.format(value)))

    def test_a_value_that_runs_on_after_the_first_word(self):
        for said in ('web-auth: --db-password x"{}" failed', 'web-auth: "token": "a {}"', 'web-auth: password="a {}"',
                     "web-auth: secret={{\"a\": \"{}\"}}", 'web-auth: key: token: password: {}'):
            with self.subTest(said=said):
                self.hides(PW, LOG_VIEW.outside(said.format(PW)), OPS.plain_message(said.format(PW)))


class APrivateKey(Kept):
    """Its inside is hidden whole, whatever stands before it and wherever the text ends."""

    BEGIN, END = ("-----" + word + " PRIVATE " + "KEY-----" for word in ("BEGIN", "END"))
    BODY = ["MIIE" + "vQIBADANBgkq" * 5, "Zq7" + "x+/Yw9" * 10 + "a", "kT3wLm=="]
    NAMES = ("private_key: ", "private_key=", "password=", "password: ", "secret: ", "token: ", "web-auth: ", "tls.key: ", "client-key: ",
             "--db-password ", '"token": "', "private_key: |\n", "It failed: ", "")

    def shapes(self):
        for lead in self.NAMES:
            for name, gap in (("one line", " "), ("lines", "\n"), ("escaped", "\\n")):
                whole = gap.join([lead + self.BEGIN, *self.BODY, self.END, "then it stopped"])
                yield lead, name, whole
                yield lead, name + ", cut before its end", whole[:whole.index(self.END) - 2]
                yield lead, name + ", cut in its end", whole[:whole.index(self.END) + 12]

    def clean(self, *said):
        for text in words(said):
            for part in self.BODY:
                for piece in (part[:12], part[-6:]):
                    self.assertNotIn(piece, text)

    def test_in_a_jobs_message_and_log(self):
        for lead, name, said in self.shapes():
            with self.subTest(lead=lead, shape=name):
                item = {"id": "a", "status": "running", "progress": 1, "ref": {}}
                OPS._finish(item, "failed", 100, "Import failed: " + said)
                self.clean(item["message"], [step["m"] for step in item["history"]])
                self.assertIn("Import failed", item["message"])
                for lines in ([said], said.splitlines()):
                    item = {"id": "a", "status": "running", "progress": 1, "ref": {}}
                    OPS.note_output(item, ["copying", *lines])
                    self.clean([step["m"] for step in item["history"]])
                    self.assertEqual("copying", item["history"][0]["m"])
                    error = OPS.HostOutput("The host refused", lines)
                    item["history"] = []
                    self.clean(OPS.said_with_output(item, error), [step["m"] for step in item["history"]])

    def test_in_a_job_an_earlier_version_kept(self):
        for lead, name, said in self.shapes():
            with self.subTest(lead=lead, shape=name):
                old = {"id": "b", "status": "failed", "progress": 1, "ref": {}, "message": said,
                       "history": [{"m": said, "output": True}, {"m": "Put back"}]}
                steps = OPS._plain_steps(old)
                self.clean(OPS._public(old)["message"], [step["m"] for step in steps])
                self.assertEqual("Put back", steps[-1]["m"])

    def test_in_alerts_and_errors(self):
        for lead, name, said in self.shapes():
            with self.subTest(lead=lead, shape=name):
                self.clean(ALERTS.plain_error(said, limit=5000), ALERTS.plain_error("x " * 900 + said, limit=5000), LOG_VIEW.outside(said),
                           ALERTS._plain_fact({"key": "outage:app:lab/web", "title": said, "body": said}))

    def test_what_follows_it_stays(self):
        for lead in (name for name in self.NAMES if not set(name) & set('"|')):     # an open quote or a block hides to the end
            said = " ".join([lead.strip() + " " + self.BEGIN, *self.BODY, self.END, "then it stopped"])
            for shown in (OPS.plain_message(said), ALERTS.plain_error(said, limit=5000)):
                self.assertTrue(shown.endswith("then it stopped"), shown)


class AnAppNamedLikeAPassword(Kept):
    """An everyday alert about it says all it said."""

    def everyday(self, name):
        for error in ("HTTP 500", "no answer in time", "connection refused", "[Errno 113] No route to host",
                      "no HTTP answer (no answer in time)", "[Errno -2] Name or service not known"):
            for target in (f"http://{name}:8080/health", f"https://{name}.lab.svc:8443/", f"tcp {name}:5432", f"3 ports at {name}", ""):
                yield from UPTIME.alert_facts({f"lab/{name}": {"state": "down", "target": target, "last": {"error": error}},
                                               f"vm:lab/{name}": {"state": "down", "target": target, "last": {"error": error}}})
        yield from ALERTS.health_facts({"nodes": [], "health_issues": [
            {"severity": "degraded", "kind": "Workload", "name": f"lab/{name}", "reason": reason} for reason in (
                "0/1 replicas ready", f"{name.replace('.', '-')}-0: CrashLoopBackOff - back-off 5m0s restarting failed container",
                f"{name.replace('.', '-')}-0 cannot be placed: no host has enough memory")]})
        yield from ALERTS.update_facts({"workloads": [{"ns": "lab", "name": name, "available": True, "images": [
            {"available": True, "candidate_tag": "1.3", "remote_digest": "sha256:" + "ab" * 32}]}]})
        yield LOGALERTS.fact({"id": "r1", "name": f"Errors in {name}", "apps": [f"lab/{name}"], "threshold": 5,
                              "window": 10, "severity": "degraded"}, 20)
        yield LOGALERTS.fact({"id": "r2", "name": name, "apps": [f"lab/{name}"], "threshold": 5,
                              "window": 10, "severity": "degraded"}, 20)
        yield from CRONJOBS.alert_facts([{"ns": "lab", "name": name, "result": "failed", "missed": True}], 1000)
        yield from CAPACITY.held_alert_facts({"node-a": {"claims": [f"lab/{name}"], "policy": "", "down_minutes": 9}})
        yield from RECOVERY._auto_facts({"auto": {"waiting": {"hosts": [], "later": 0, "kept": [
            {"id": f"lab/{name}", "why": "a copy of its volume is still being rebuilt"},
            {"id": f"lab/{name}", "why": "it starts a new copy before stopping the old"}]}, "paused": None}, "suggestion": {}, "returned": {"node-a": 1}}, None)

    def test_every_word_stays(self):
        for name in NAMES:
            for number, fact in enumerate(self.everyday(name)):
                if "title" not in fact:
                    continue
                with self.subTest(name=name, key=fact["key"], body=fact["body"]):
                    plain = ALERTS._plain_fact(fact)
                    self.assertEqual(plain, ALERTS._plain_fact(plain), "reading it again after a restart changes nothing")
                    for field in ("title", "body", "resolved"):
                        self.assertEqual(fact.get(field), plain.get(field))
                    entry, = ALERTS.observe({"test": [{**fact, "urgent": True, "key": fact["key"] + f"~{name}{number}"}]}, now=1000)
                    self.assertEqual((fact["title"], fact["body"]), (entry["title"], entry["body"]))

    def test_what_the_error_quotes_is_hidden(self):
        for name in NAMES:
            said = UPTIME.alert_facts({f"lab/{name}": {"state": "down", "target": f"http://bob:{PW}@{name}:80/?token={PW}",
                                                       "last": {"error": f"refused --db-password {PW}"}}})[0]
            text = json.dumps(ALERTS._plain_fact(said))
            self.assertNotIn(PW, text)
            self.assertIn(f"{name}:80/", text)


    def test_why_a_pod_stopped_or_waits(self):
        for name in NAMES:
            for why in ("OOMKilled", "CrashLoopBackOff", "InvalidImageName", "RunContainerError"):
                said = f"lab/{name}: {why}"
                self.assertEqual([said] * 2, [ALERTS._plain_text(said), LOG_VIEW.outside(said)])

    def test_values_that_touch_are_one(self):
        said = LOG_VIEW.outside('password= Invalid value: password={"a": "%s"}' % PW)
        self.assertEqual(("password= Invalid value: •••", said), (said, LOG_VIEW.outside(said)))

    def test_a_name_a_person_typed_is_read_as_any_text(self):
        for name in (f"password: {PW}", f"--db-password {PW}", f"token={PW}"):
            fact = LOGALERTS.fact({"id": "r", "name": name, "apps": ["lab/web"], "threshold": 5, "window": 10, "severity": "degraded"}, 20)
            plain = ALERTS._plain_fact(fact)
            self.assertNotIn(PW, json.dumps(plain))
            self.assertIn("20 matching lines in 10 minutes", plain["title"])

    def test_an_address_keeps_its_host_and_port(self):
        for name in ("auth", "app-secret", "my-token", "api-key.lab.svc"):
            for said in (f"GET http://{name}:8080/health failed", f"http://{name}:8080 is taken"):
                with self.subTest(said=said):
                    self.assertEqual(said, LOG_VIEW.outside(said))
                    self.assertEqual(said, OPS.plain_message(said))
            for said in (f"http://{name}:{PW}@web:80/", f"http://{name}={PW}", f"https://{name}:8080/ password={PW}"):
                with self.subTest(said=said):
                    self.assertNotIn(PW, LOG_VIEW.outside(said) + OPS.plain_message(said))


class TheSameTextOnOtherPages(Kept):
    """A job's or an alert's words that a page shows from its own file."""

    def clean(self, answer):
        text = json.dumps(answer, default=str)
        self.assertNotIn(PW, text)
        self.assertIn("cannot reach the target", text)

    def test_moves(self):
        move = {"id": "m", "status": "failed", "phase": "copy", "message": SAID, "cleanup_message": SAID, "flags": {}, "claims": []}
        shown = MOVES._public(move)
        for name in ("message", "cleanup_message"):
            self.clean(shown[name])
        self.assertEqual(SAID, move["message"])
        self.assertIsNone(MOVES._public({"id": "m"})["message"])

    def test_os_updates(self):
        run = {"id": "r", "status": "stopped", "message": SAID, "canary_failed": SAID, "output": [SAID],
               "hosts": [{"node": "node-a", "note": SAID}]}
        state = {"rollout": run, "last_rollout": run, "automatic": {"message": SAID}, "window_skip": {"why": SAID}}
        with mock.patch.object(ROLLOUT, "_load", return_value=state), mock.patch.object(ROLLOUT, "platform", return_value={}), \
                mock.patch.object(ROLLOUT.host_os, "report", return_value={"hosts": {}}), \
                mock.patch.object(ROLLOUT, "_monitoring", return_value=None):
            answer = ROLLOUT.report()
        for name in ("rollout", "last", "automatic"):
            self.clean(answer[name])
        self.assertNotIn(PW, json.dumps(answer))
        self.assertEqual(SAID, run["message"])
        with mock.patch.object(ROLLOUT, "stop", return_value=run):
            self.clean(ROLLOUT.stop_asked())

    def test_a_job_from_before_on_the_pages_that_read_it(self):
        old = {"id": "old", "kind": "combination-move", "title": "Update", "status": "running", "progress": 5, "message": SAID,
               "started_at": "2026-12-20T10:00:00Z", "updated_at": "2026-12-20T10:00:09Z", "finished_at": "", "href": "/", "resource": {},
               "history": [], "ref": {"stage": "waiting", "idx": 0, "plan": {"steps": [], "expires": 0}}}
        OPS._write([old])
        self.clean(COMBINATION._public(old))
        self.clean(OPS.cancel_plan("old"))
        self.clean(PREPARE.blocking_jobs(OPS))

    def test_homesteads_own_tasks(self):
        beat = {"error": SAID, "error_at": 5, "last_ok": 1, "every": 60, "leader_only": False}
        rows = SELF_HEALTH.loop_states({"alerts": beat}, {}, True, 9)
        row = next(row for row in rows if row["name"] == "alerts")
        self.clean(row["error"])
        self.assertEqual("failing", row["state"])
        self.assertEqual(SAID, beat["error"])

    def test_schedules(self):
        with mock.patch.object(SCHEDULES, "results", return_value={"app:lab/web": {"ok": False, "at": 1, "action": "stop", "detail": SAID}}):
            self.clean(SCHEDULES.report([{"kind": "app", "ns": "lab", "name": "web",
                                          "schedule": {"stop": "01:00", "start": "", "days": [0], "tz": "UTC"}}]))

    def test_the_weekly_trim(self):
        failed = {"volume": "v1", "pvc": "data", "message": "Longhorn could not trim it: " + SAID}
        self.enterContext(mock.patch.object(TRIM, "DATA_DIR", self.tmp))
        SHARED.write_json(TRIM._path(), {"last": {"slot": 1, "failed": [failed], "unconfirmed": [{"volume": "v2", "why": SAID}]}})
        with mock.patch.object(TRIM, "theirs", return_value=""), mock.patch.object(TRIM.LH, "kget", return_value={"items": []}), \
               mock.patch.object(TRIM, "_running", return_value=False):
            self.clean(TRIM.view())
        self.clean(TRIM.issues({"last": {"failed": [failed]}}))

    def test_an_upgrade(self):
        row = UPGRADES._upgrade_row({"metadata": {"name": "u"}, "status": {
            "conditions": [{"type": kind, "status": "False", "reason": "Failed", "message": SAID} for kind in ("Completed", UPGRADES.STEPS[0][0])],
            "nodeStatuses": {"node-a": {"state": "failed", "message": SAID}}}})
        for shown in (row["message"], row["steps"][0]["message"], row["nodes"][0]["message"]):
            self.clean(shown)

    def test_the_basics_that_could_not_be_installed(self):
        with mock.patch.object(BASELINE, "platform", return_value={"distribution": "k3s"}), mock.patch.object(BASELINE, "applies", return_value=True), \
                mock.patch.object(BASELINE, "parts", return_value=[]), mock.patch.object(BASELINE, "addons"), \
                mock.patch.object(BASELINE, "requested", return_value=[]), \
                mock.patch.object(BASELINE, "_load", return_value={"done": {"multus": {"error": SAID}}}):
            self.clean(BASELINE.report())

    def test_the_webhooks_queue_and_last_call(self):
        kept = {"alert-webhook": {"at": 1, "ok": False, "error": SAID}, WEBHOOK.FAILING: {"since": 1, "error": SAID},
                WEBHOOK.OUTBOX: [{"entry": {"key": "k", "title": SAID, "body": SAID}, "at": 1}]}
        with mock.patch.dict(WEBHOOK._last, clear=True), \
                mock.patch.object(WEBHOOK.LEADER_STATE, "get", side_effect=lambda name: (kept.get(name), None)):
            waiting, = WEBHOOK._waiting()
            self.clean(waiting["entry"]["body"])
            self.clean(waiting["entry"]["title"])
            self.clean(WEBHOOK._last_call())
            self.clean(WEBHOOK._failing())
        self.assertEqual(1, waiting["at"])

    def test_what_quiet_hours_held(self):
        held = {"id": 1, "key": "k", "category": "outage", "severity": "critical", "phase": "raised", "title": SAID, "at": 1,
                "event": False, "first": 1, "ends": 2}
        self.clean(QUIET._row({"on": False, "held": [held]})["held"][0]["title"])


class WhatAnEarlierVersionKept(Kept):
    RAW = f"HTTP 500: --db-password {PW}"

    def fact(self, error=RAW, **more):
        return {"key": "app:lab/web", "category": "outage", "severity": "critical", "title": "web is down",
                "body": f"It answered {error}", "signals": {"error": error}, "href": "/", **more}

    def keep(self):
        """alerts.json as an earlier version wrote it: raised, and acknowledged by one person."""
        row = {**self.fact(), "source": "uptime", "since": 100, "announced": 1, "missing": 0}
        row["notice"] = {"severity": 2, "signals": {"error": self.RAW}}
        entry = {"id": 1, "at": 100, "phase": "raised", "key": row["key"], "category": "outage", "severity": "critical",
                 "title": row["title"], "body": row["body"], "href": "/", "incident": 100, "signals": row["signals"], "event": False}
        SHARED.write_json(ALERTS._path(), {
            "seq": 1, "active": {row["key"]: row}, "log": [entry], "sources": ["uptime"], "acknowledgements": {
                "ada": {row["key"]: {"baseline": {"severity": 2, "signals": {"error": self.RAW}}, "incident": 100, "at": 120}}}})

    def test_the_same_alert_is_not_raised_again_and_stays_acknowledged(self):
        self.keep()
        for now in range(200, 200 + 10 * ALERTS.HOLD, ALERTS.HOLD):
            self.assertEqual([], ALERTS.observe({"uptime": [self.fact()]}, now=now))
        row, = ALERTS.active(user="ada")
        self.assertTrue(row["acknowledged"])
        self.assertNotIn(PW, self.alerts_file())

    def test_it_is_read_hidden_before_anything_is_written(self):
        self.keep()
        for read in (ALERTS.active(user="ada"), ALERTS.log(), ALERTS.log(strict=True)):
            self.assertNotIn(PW, json.dumps(read))
            self.assertIn("HTTP 500", json.dumps(read))

    def test_another_error_still_worsens_it(self):
        self.keep()
        other = self.fact("HTTP 503: no answer")
        ALERTS.observe({"uptime": [other]}, now=200)
        entry, = ALERTS.observe({"uptime": [other]}, now=200 + ALERTS.HOLD)
        self.assertEqual("worsened", entry["phase"])

    def test_an_acknowledgement_made_from_the_page_is_taken(self):
        self.keep()
        row, = ALERTS.active(user="bo")
        self.assertEqual({"ok": True}, ALERTS.acknowledge("bo", row["key"], row["version"]))

    def test_a_job_in_the_list_its_log_the_timeline_and_the_api(self):
        self.store_job()
        jobs = OPS.snapshot()
        for said in (jobs, OPS.log("old"), OPS.diagnostic_summaries(["old"]), ALERTS.job_facts(jobs), [API_V1._job(j) for j in jobs]):
            text = json.dumps(said)
            self.assertNotIn(PW, text)
            self.assertIn("cannot reach the target", text)

    def store_job(self):
        OPS._write([{"id": "old", "kind": "vm-disk-import", "title": "Import", "status": "failed", "progress": 5, "message": SAID,
                     "started_at": "2026-12-20T10:00:00Z", "updated_at": "2026-12-20T10:00:09Z",
                     "finished_at": "2026-12-20T10:00:09Z", "ref": {}, "resource": {}, "href": "/",
                     "history": [{"t": "2026-12-20T10:00:09Z", "s": "failed", "p": 5, "m": SAID}]}])

    def test_a_rebuild_failure_is_told_apart_as_before_and_read_hidden(self):
        reason = f"--db-password {PW} rpc error: cannot set rebuilding=false from state error"
        SHARED.write_json(REBUILDS._path(), {"e1": {"engine": "u1", "first": 50, "last": 60, "count": 1, "reason": reason}})
        found = REBUILDS.by_volume([{"metadata": {"uid": "u1"}, "spec": {"volumeName": "v1"}}], {"v1": 10})["v1"]
        self.assertIn("destination copy had already failed", found["reason"])
        self.assertIn("cannot set rebuilding=false", found["technical_detail"])
        self.assertNotIn(PW, json.dumps(found))

    def test_why_moving_back_stopped(self):
        self.assertEqual("mount --db-password ••• failed",
                         RECOVERY._paused({"paused": {"why": f"mount --db-password {PW} failed", "at": 1}})["why"])
        self.assertIsNone(RECOVERY._paused({}))


class WordsThatStay(unittest.TestCase):
    def test_sentences_homestead_compares_later(self):
        """A move that stopped is told apart by its exact message (homestead_move_recovery)."""
        controller = {"ref": {"idx": 0, "plan": {"steps": [{"part": sorted(MOVE_RECOVERY.PARTS.DISTRIBUTIONS)[0]}]}},
                      "message": OPS.plain_message(
                          "Move paused. Review the Kubernetes controller separately. Homestead cannot confirm who manages it. "
                          "Cancel the remaining steps to start a new review.")}
        self.assertTrue(MOVE_RECOVERY.controller_stop(controller))
        probe = {"ref": {"observation": {"name": "node-a"}}, "message": OPS.plain_message(
            "Move paused. the canary failed its checks: the node probe on node-a is not Ready. "
            "The other hosts were left as they are Cancel the remaining steps to start a new review.")}
        self.assertTrue(MOVE_RECOVERY._probe_stop(probe))

    def test_a_pod_named_like_a_password_keeps_what_it_waits_for(self):
        for reason in sorted(ALERTS.FATAL_WAITS):
            for text in (f"auth-token: {reason}", f"web-auth: {reason} - back-off 5m0s"):
                self.assertEqual(text, LOG_VIEW.outside(text))

    def test_what_kubernetes_says_of_a_field_stays_without_the_value_it_repeats(self):
        for said in ("spec.tokenSecret: Forbidden: may not be changed", "spec.password: Required value"):
            self.assertEqual(said, LOG_VIEW.outside(said))
        self.assertEqual('spec.password: Invalid value: "•••": must be shorter',
                         LOG_VIEW.outside(f'spec.password: Invalid value: "{PW}": must be shorter'))


def longhorn(kind, name, spec=None, status=None, **meta):
    return {"apiVersion": LH, "kind": kind, "metadata": {"name": name, "namespace": "longhorn-system", "uid": f"uid-{name}",
                                                         "creationTimestamp": "2026-12-20T10:00:00Z", **meta},
            "spec": spec or {}, "status": status or {}}


def failing(*types):
    return [{"type": kind, "status": "False", "reason": "Failed", "message": f"{kind}: {SAID}"} for kind in types]


class LonghornsErrors(Kept):
    """Every read of the storage pages, with each error Longhorn can give holding a value."""

    PAGES = ("/api/lh/", "/api/longhorn/", "/api/volumes", "/api/storage", "/api/disks", "/api/nodes", "/api/overview",
             "/api/cluster", "/api/fleet/all/volumes", "/api/snapshot-files", "/api/flow", "/api/restore-tests")

    def cluster(self):
        old = "2026-12-20T10:00:00Z"
        return Kube(
            {"apiVersion": "v1", "kind": "Node", "metadata": {"name": "node-a"}, "status": {
                "conditions": [{"type": "Ready", "status": "True"}], "capacity": {"cpu": "4", "memory": "8Gi"},
                "allocatable": {"cpu": "4", "memory": "8Gi"}}},
            {"apiVersion": "v1", "kind": "PersistentVolume", "metadata": {"name": "v1"}, "spec": {
                "capacity": {"storage": "1Gi"}, "csi": {"driver": "driver.longhorn.io", "volumeHandle": "v1"},
                "claimRef": {"namespace": "lab", "name": "data"}}, "status": {"phase": "Bound"}},
            {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": "data", "namespace": "lab"},
             "spec": {"volumeName": "v1", "storageClassName": "longhorn", "resources": {"requests": {"storage": "1Gi"}}},
             "status": {"phase": "Bound", "capacity": {"storage": "1Gi"}}},
            longhorn("Volume", "v1", {"size": "1073741824", "numberOfReplicas": 2, "nodeID": "node-a"}, {
                "state": "attached", "robustness": "degraded", "lastDegradedAt": old, "conditions": failing("Scheduled"),
                "kubernetesStatus": {"pvName": "v1", "pvcName": "data", "namespace": "lab"}},
                annotations={"longhorn.io/volume-scheduling-error": SAID}),
            longhorn("Engine", "v1-e-0", {"volumeName": "v1", "nodeID": "node-a"}, {
                "currentState": "running", "rebuildStatus": {"tcp://192.0.2.1:1": {"error": SAID, "progress": 3}},
                "restoreStatus": {"tcp://192.0.2.1:1": {"error": SAID, "progress": 3}},
                "purgeStatus": {"tcp://192.0.2.1:1": {"error": SAID, "isPurging": True, "progress": 3}}},
                labels={"longhornvolume": "v1"}),
            longhorn("Backup", "b1", {"snapshotName": "s1"}, {"state": "Error", "error": SAID, "volumeName": "v1",
                                                              "backupCreatedAt": old}, labels={"backup-volume": "v1"}),
            longhorn("Snapshot", "s1", {"volume": "v1"}, {"error": SAID, "creationTime": old, "readyToUse": False}),
            longhorn("BackupVolume", "bv1", {"volumeName": "v1"}, {"messages": {"error": SAID}, "lastBackupName": "b1"}),
            longhorn("BackupTarget", "default", {"backupTargetURL": "nfs://192.0.2.9:/b"}, {
                "available": False, "conditions": [{"type": "Unavailable", "status": "True", "reason": "Unavailable", "message": SAID}]}),
            longhorn("Node", "node-a", {"allowScheduling": True, "disks": {"d1": {"path": "/var/lib/longhorn", "allowScheduling": True}}}, {
                "conditions": failing("Ready", "Schedulable"), "diskStatus": {"d1": {
                    "storageMaximum": 1 << 40, "storageAvailable": 1 << 39, "conditions": failing("Ready", "Schedulable")}}}),
            groups=(LH, "apiextensions.k8s.io/v1"))

    def test_no_page_shows_the_value(self):
        self.enterContext(mock.patch.object(FETCH, "get", side_effect=OSError("no network in a test")))
        CACHE._cache.clear()
        self.addCleanup(CACHE._cache.clear)
        told, failed = set(), {}
        with self.cluster():
            for (method, path), route in sorted(ROUTER.table().items()):
                if method != "GET" or "*" in path or not path.startswith(self.PAGES):
                    continue
                with self.subTest(path=path):
                    try:
                        answer = route.handler(request(path, "admin", volume="v1", name="s1", ns="lab", node="node-a", disk="d1"))
                    except Exception as error:      # needs more than this cluster has: its error is an answer too
                        answer = failed[path] = f"{type(error).__name__}: {error}"
                    said = json.dumps(answer.body if isinstance(answer, ROUTER.Reply) else answer, default=str)
                    self.assertNotIn(PW, said)
                    if "cannot reach the target" in said:
                        told.add(path)
        self.assertLessEqual({"/api/disks", "/api/fleet/all/volumes", "/api/lh/backups", "/api/lh/overview", "/api/lh/snapshot-progress",
                              "/api/lh/snapshots", "/api/longhorn/capacity", "/api/overview", "/api/storage", "/api/volumes"}, told, failed)

    def test_a_failed_rebuilds_error(self):
        engine = longhorn("Engine", "e", {"volumeName": "v1"}, {"rebuildStatus": {"r": {"error": SAID}}})
        self.assertIn("cannot reach the target", STORAGE._engine_progress([engine])["v1"]["rebuild"]["error"])
        self.assertNotIn(PW, json.dumps(STORAGE._engine_progress([engine])))


class Time(unittest.TestCase):
    def test_many_and_long_texts(self):
        texts = [f"step {n}: copied a file, password=x{n} " + "word " * 400 for n in range(500)]
        start = time.perf_counter()
        for text in texts:
            OPS.plain_message(text)
        self.assertLess(time.perf_counter() - start, 5)
        start = time.perf_counter()
        for text in texts:
            OPS.plain_message(text)
        self.assertLess(time.perf_counter() - start, 1)

    def test_a_full_alert_log(self):
        words = "HTTP 500 from https://app.example.com/health: password=x{} was refused " + "word " * 40
        state = {"active": {}, "acknowledgements": {}, "log": [
            {"title": f"app {n} is down", "body": words.format(n), "signals": {"error": words.format(n)}} for n in range(ALERTS.LOG_SIZE)]}
        for allowed in (5, 1):                           # the first reading, and every one after it
            start = time.perf_counter()
            shown = ALERTS._plain_state({**state, "log": list(state["log"])})
            self.assertLess(time.perf_counter() - start, allowed)
        self.assertIn("password=•••", shown["log"][0]["body"])


if __name__ == "__main__":
    unittest.main()
