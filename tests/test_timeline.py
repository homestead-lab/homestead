"""The "since you were last here" timeline (#748)."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_shared as SHARED
import homestead_timeline as T
import homestead_alerts as _ALERTS
import homestead_history as _HISTORY

REAL_READERS = {"alerts": (_ALERTS, "log", _ALERTS.log), "hosts": (_HISTORY, "maintenance_since", _HISTORY.maintenance_since)}

T0 = 1_790_000_000

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster


def setUpModule():
    # A read on the way to what these tests check fails at once, as on CI (tests/fakes/kube.py no_cluster).
    unittest.enterModuleContext(no_cluster())


class DataDir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(SHARED, "DIR", self.tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def seen_file(self):
        return os.path.join(self.tmp.name, T.SEEN_FILE)

    def seen(self):
        with open(self.seen_file(), encoding="utf-8") as handle:
            return json.load(handle)


class LastHereTests(DataDir):
    def test_first_visit_looks_back_one_day(self):
        self.assertEqual(T0 - T.FIRST_LOOK, T.last_here("alice", T0))
        self.assertEqual(T0 - T.FIRST_LOOK, T.mark_seen("alice", T0))
        self.assertEqual(T0 - T.FIRST_LOOK, T.last_here("alice", T0 + 60))

    def test_refresh_within_a_visit_keeps_since(self):
        T.mark_seen("alice", T0)
        T.mark_seen("alice", T0 + 600)
        # Still the same visit: the card does not empty on a refresh.
        self.assertEqual(T0 - T.FIRST_LOOK, T.last_here("alice", T0 + 900))
        self.assertEqual(T0 - T.FIRST_LOOK, T.mark_seen("alice", T0 + 1200))

    def test_new_visit_starts_where_the_last_ended(self):
        T.mark_seen("alice", T0)
        T.mark_seen("alice", T0 + 600)
        back = T0 + 600 + T.VISIT_GAP + 1
        self.assertEqual(T0 + 600, T.last_here("alice", back))
        self.assertEqual(T0 + 600, T.mark_seen("alice", back))
        self.assertEqual(T0 + 600, T.last_here("alice", back + 60))

    def test_rows_are_bounded_and_expire(self):
        T.mark_seen("old", T0)
        for i in range(T.SEEN_USERS + 5):
            T.mark_seen(f"user{i}", T0 + T.SEEN_KEEP + 10 + i)
        rows = self.seen()["users"]
        self.assertNotIn("old", rows)
        self.assertEqual(T.SEEN_USERS, len(rows))
        self.assertNotIn("user0", rows)          # the least recently here goes first
        self.assertIn(f"user{T.SEEN_USERS + 4}", rows)

    def test_each_person_has_their_own_marker(self):
        T.mark_seen("alice", T0)
        T.mark_seen("alice", T0 + T.VISIT_GAP + 100)
        self.assertEqual(T0, T.last_here("alice", T0 + T.VISIT_GAP + 200))
        self.assertEqual(T0 + T.VISIT_GAP + 200 - T.FIRST_LOOK, T.last_here("bob", T0 + T.VISIT_GAP + 200))

    def test_no_user_has_no_marker(self):
        self.assertEqual(T0 - T.FIRST_LOOK, T.last_here("", T0))
        self.assertIsNone(T.mark_seen("", T0))
        self.assertFalse(os.path.exists(self.seen_file()))

    def test_unreadable_marker_file_raises_and_is_not_overwritten(self):
        with open(self.seen_file(), "w", encoding="utf-8") as handle:
            handle.write("{half")
        with self.assertRaises(SHARED.Unreadable):
            T.last_here("alice", T0)
        with self.assertRaises(SHARED.Unreadable):
            T.mark_seen("alice", T0)
        with open(self.seen_file(), encoding="utf-8") as handle:
            self.assertEqual("{half", handle.read())


def iso(t):
    import time as _t
    return _t.strftime("%Y-%m-%dT%H:%M:%SZ", _t.gmtime(t))


class Sources:
    """Fakes for every source, patched onto the module the timeline reads."""

    def __init__(self, case, now=T0):
        self.now = now
        self.changes = [{"at": now - 3600, "namespace": "apps", "name": "game", "source": "homestead", "by": "alice",
                         "changes": [{"field": "Image", "before": "example/game:1", "after": "example/game:2"},
                                     {"field": "Environment", "before": "PASSWORD=hunter2", "after": "PASSWORD=hunter3"}]},
                        {"at": now - 7200, "namespace": "apps", "name": "wiki", "source": "outside", "by": "",
                         "changes": [{"field": "Copies", "before": "1", "after": "2"}]},
                        {"at": now - 5 * 86400, "namespace": "apps", "name": "old", "source": "outside", "by": "",
                         "changes": [{"field": "Copies", "before": "1", "after": "2"}]}]
        self.restarts = [{"ns": "apps", "name": "game", "kind": "restart", "at": iso(now - 1800), "pod": "game-x",
                          "container": "server", "reason": "Ran out of memory (limit 512 MiB)",
                          "detail": "secret-detail-text", "note": ""},
                         {"ns": "apps", "name": "wiki", "kind": "rollout", "at": iso(now - 7100), "pod": "wiki-y",
                          "reason": "Image update", "detail": ""},
                         {"ns": "apps", "name": "db", "kind": "replaced", "at": iso(now - 600), "reason": "Evicted",
                          "detail": "The node was low on resource: memory."}]
        self.cron = [{"ns": "apps", "name": "backup", "result": "failed", "result_at": iso(now - 900),
                      "result_reason": "BackoffLimitExceeded: token=abc123", "missed": False, "last": iso(now - 1000)},
                     {"ns": "apps", "name": "nightly", "result": "ok", "result_at": iso(now - 300), "result_reason": "",
                      "missed": False, "last": iso(now - 400)},
                     {"ns": "apps", "name": "weekly", "result": "ok", "result_at": iso(now - 9 * 86400),
                      "result_reason": "", "missed": True, "last": iso(now - 9 * 86400)},
                     {"ns": "apps", "name": "lost", "result": "unknown", "result_at": "", "result_reason": "",
                      "missed": None, "last": ""}]
        self.alerts = [{"id": 1, "at": now - 950, "phase": "raised", "key": "cronjob:apps/backup:failed",
                        "category": "degraded", "severity": "degraded", "title": "Scheduled job backup failed",
                        "href": "/schedules?find=apps/backup"},
                       {"id": 2, "at": now - 100, "phase": "resolved", "key": "cronjob:apps/backup:failed",
                        "category": "degraded", "severity": "degraded", "title": "Scheduled job backup ran successfully",
                        "href": "/schedules?find=apps/backup"},
                       {"id": 3, "at": now - 50, "phase": "raised", "key": "test", "category": "test",
                        "severity": "info", "title": "Test notification", "href": "/"}]
        self.hosts = [{"node": "node-2", "start": now - 4000, "end": now - 3600, "reason": "OS update",
                       "job": "j1", "outcome": "returned"}]
        self.failing = set()
        self.case = case
        def guard(name, value):
            def read(*args, **kwargs):
                if name in self.failing:
                    raise SHARED.Unreadable(f"Homestead could not read {name}.json on its data volume (Permission denied)")
                return value() if callable(value) else value
            return read
        for target, name, value in ((T.CHANGES, "history", lambda: self.changes),
                                    (T.RESTARTS, "recent", None), (T, "_cron_rows", lambda: self.cron),
                                    (T.ALERTS, "log", lambda: {"latest": 3, "alerts": self.alerts}),
                                    (T.HISTORY, "maintenance_since", None)):
            if name == "recent":
                fn = lambda since, _g=guard("restarts", lambda: self.restarts): [r for r in _g() if r["at"] > iso(since)]
            elif name == "maintenance_since":
                fn = lambda since, _g=guard("hosts", lambda: self.hosts), **kw: _g()
            else:
                key = {"history": "changes", "_cron_rows": "schedules", "log": "alerts", "_audit_lines": "audit"}[name]
                fn = guard(key, value)
            patcher = mock.patch.object(target, name, fn)
            patcher.start()
            case.addCleanup(patcher.stop)


class FeedTests(DataDir):
    def setUp(self):
        super().setUp()
        self.src = Sources(self)

    def feed(self, **kw):
        kw.setdefault("since", T0 - 86400)
        return T.timeline("alice", kw.pop("role", "viewer"), now=T0, **kw)

    def test_each_source_becomes_sentences_with_links(self):
        out = self.feed()
        texts = {e["kind"]: [] for e in out["entries"]}
        for e in out["entries"]:
            texts[e["kind"]].append(e)
        self.assertEqual({"change", "restart", "schedule", "alert", "host"}, set(texts))
        game = next(e for e in texts["change"] if e["app"] == "apps/game")
        self.assertEqual("game changed: Image, Environment, by alice", game["text"])
        self.assertEqual("/containers?find=game", game["href"])
        wiki = next(e for e in texts["change"] if e["app"] == "apps/wiki")
        self.assertEqual("wiki changed: Copies, outside Homestead", wiki["text"])
        self.assertNotIn("apps/old", [e["app"] for e in texts["change"]])
        oom = next(e for e in texts["restart"] if e["app"] == "apps/game")
        self.assertEqual(("game restarted: Ran out of memory (limit 512 MiB)", "warn"), (oom["text"], oom["tone"]))
        self.assertEqual("wiki rolled out: Image update", next(e for e in texts["restart"] if e["app"] == "apps/wiki")["text"])
        self.assertEqual("db's pod was replaced: Evicted", next(e for e in texts["restart"] if e["app"] == "apps/db")["text"])
        failed = next(e for e in texts["schedule"] if e["app"] == "apps/backup")
        self.assertEqual(("backup failed", "bad", "/schedules?find=apps/backup"), (failed["text"], failed["tone"], failed["href"]))
        self.assertEqual(("nightly ran", "ok"), next((e["text"], e["tone"]) for e in texts["schedule"] if e["app"] == "apps/nightly"))
        missed = next(e for e in texts["schedule"] if e["app"] == "apps/weekly")
        # Stamped where the window starts (its last run is older), so it does not jump to the top on each refresh.
        self.assertEqual(("weekly did not run when it was due", "warn", T0 - 86400), (missed["text"], missed["tone"], missed["at"]))
        self.assertEqual(["Scheduled job backup failed", "Scheduled job backup ran successfully"],
                         sorted(e["text"] for e in texts["alert"]))
        self.assertEqual("ok", next(e["tone"] for e in texts["alert"] if "successfully" in e["text"]))
        host = texts["host"][0]
        self.assertEqual(("node-2", "node-2 went into maintenance (OS update), back after 7 min", "/nodes?node=node-2"),
                         (host["host"], host["text"], host["href"]))
        self.assertEqual({"change": 2, "restart": 3, "schedule": 3, "alert": 2, "host": 1}, out["counts"])
        self.assertEqual(sorted((e["at"] for e in out["entries"]), reverse=True), [e["at"] for e in out["entries"]])

    def test_unknown_cronjob_runs_are_said_not_skipped(self):
        out = self.feed()
        self.assertIn({"source": "schedules", "label": "Scheduled jobs",
                       "reason": "how 1 scheduled job last ran is not known"}, out["unread"])

    def test_a_source_that_fails_is_named_not_skipped(self):
        for name, label in (("changes", "App changes"), ("restarts", "App restarts"), ("schedules", "Scheduled jobs"),
                            ("alerts", "Alerts"), ("hosts", "Host maintenance")):
            with self.subTest(name):
                self.src.failing = {name}
                out = self.feed()
                gone = [u for u in out["unread"] if u["source"] == name]
                self.assertEqual(1, len(gone), out["unread"])
                self.assertEqual(label, gone[0]["label"])
                self.assertIn("could not read", gone[0]["reason"])
                self.assertTrue(out["entries"], "the other sources still answer")

    def test_window_clamped_to_thirty_days(self):
        out = self.feed(since=T0 - 90 * 86400)
        self.assertEqual((T0 - T.MAX_WINDOW, True), (out["since"], out["clamped"]))
        self.assertIn("apps/old", [e["app"] for e in out["entries"]])
        out = self.feed(since=T0 + 500)
        self.assertEqual(T0, out["since"])

    def test_since_defaults_to_last_here(self):
        T.mark_seen("alice", T0 - 10 * 86400)
        T.mark_seen("alice", T0 - 3 * 86400)     # a new visit: since = 10 days ago
        out = T.timeline("alice", "viewer", now=T0 - 3 * 86400 + 60)
        self.assertEqual(T0 - 10 * 86400, out["since"])
        self.assertEqual(T0 - 10 * 86400, out["last_here"])

    def test_unreadable_marker_is_named_and_a_day_is_shown(self):
        with open(self.seen_file(), "w", encoding="utf-8") as handle:
            handle.write("[")
        out = T.timeline("alice", "viewer", now=T0)
        self.assertEqual(T0 - T.FIRST_LOOK, out["since"])
        self.assertEqual(["last-here"], [u["source"] for u in out["unread"] if u["source"] == "last-here"])

    def test_failures_are_counted_over_the_whole_window_not_alerts(self):
        before = self.feed()
        failed = sum(1 for e in before["entries"] if e["tone"] == "bad" and e["kind"] != "alert")
        self.assertGreater(failed, 0)
        self.assertEqual(failed, before["failed"])
        self.src.changes = [{"at": T0 - i, "namespace": "apps", "name": f"a{i}", "source": "outside", "by": "",
                             "changes": [{"field": "Copies", "before": "1", "after": "2"}]} for i in range(1, 400)]
        self.assertEqual(failed, self.feed()["failed"])     # the failures are past the cap now

    def test_entries_capped_newest_first_and_counted(self):
        self.src.changes = [{"at": T0 - i, "namespace": "apps", "name": f"a{i}", "source": "outside", "by": "",
                             "changes": [{"field": "Copies", "before": "1", "after": "2"}]} for i in range(1, 400)]
        out = self.feed()
        self.assertEqual(T.MAX_ENTRIES, len(out["entries"]))
        self.assertEqual(399 + 3 + 3 + 2 + 1 - T.MAX_ENTRIES, out["more"])
        self.assertEqual(T0 - 1, out["entries"][0]["at"])
        self.assertEqual(399, out["counts"]["change"])       # counts are of the whole window

    def test_no_values_from_change_rows_or_messages(self):
        text = json.dumps(self.feed())
        for secret in ("hunter", "example/game:2", "token=abc123", "BackoffLimitExceeded", "secret-detail-text",
                       "low on resource"):
            self.assertNotIn(secret, text)

    def test_maintenance_begun_before_the_window_shows_when_it_ended(self):
        self.src.hosts = [{"node": "node-2", "start": T0 - 2 * 86400, "end": T0 - 3600, "reason": "OS update",
                           "job": "j1", "outcome": "returned"}]
        host = [e for e in self.feed()["entries"] if e["kind"] == "host"]
        self.assertEqual([T0 - 3600], [e["at"] for e in host])

    def test_declared_maintenance_says_its_reason_and_that_it_ran_out(self):
        self.src.hosts = [{"node": "node-2", "start": T0 - 7200, "end": None, "reason": "Drive swap", "job": "j1",
                           "outcome": None, "declared": True, "until": T0 + 60},
                          {"node": "node-3", "start": T0 - 7200, "end": T0 - 3600, "reason": "New disk", "job": "j2",
                           "outcome": "limit", "declared": True, "until": T0 - 3600},
                          {"node": "node-4", "start": T0 - 7200, "end": T0 - 3600, "reason": "New disk", "job": "j3",
                           "outcome": "ended", "declared": True, "until": T0}]
        host = {e["host"]: e for e in self.feed()["entries"] if e["kind"] == "host"}
        self.assertEqual("node-2 went into maintenance (Drive swap)", host["node-2"]["text"])
        self.assertEqual(("node-3 went into maintenance (New disk), and its time ran out", "warn"),
                         (host["node-3"]["text"], host["node-3"]["tone"]))
        self.assertEqual("node-4 went into maintenance (New disk)", host["node-4"]["text"])

    def test_a_restart_names_the_apps_it_stopped(self):
        self.src.hosts = [{"node": "node-2", "start": T0 - 4000, "end": T0 - 3600, "reason": "OS update", "job": "j1",
                           "outcome": "returned", "stopped": ["home/recorder", "home/panel", "printing/printer"]}]
        host = next(e for e in self.feed()["entries"] if e["kind"] == "host")
        self.assertEqual("node-2 went into maintenance (OS update; stopped home/recorder, home/panel and printing/printer), "
                         "back after 7 min", host["text"])

    # #871: the Host filter had nothing but maintenance to offer.
    def test_restarts_carry_the_host_they_happened_on(self):
        self.src.restarts[0]["node"] = "node-1"
        self.src.restarts[2]["node"] = "node-3"
        restarts = {e["app"]: e for e in self.feed()["entries"] if e["kind"] == "restart"}
        self.assertEqual(("node-1", "node-3"), (restarts["apps/game"]["host"], restarts["apps/db"]["host"]))
        self.assertEqual("", restarts["apps/wiki"]["host"], "a record with no host (a rollout, or an older one) has none")

    def test_an_alert_about_a_host_carries_it(self):
        self.src.alerts.append({"id": 4, "at": T0 - 70, "phase": "raised", "key": "hostos:node-3:root",
                                "category": "degraded", "severity": "degraded", "title": "Root filesystem is 92% full on node-3",
                                "href": "/nodes?node=node-3&section=hostos"})
        alerts = {e["text"]: e["host"] for e in self.feed()["entries"] if e["kind"] == "alert"}
        self.assertEqual("node-3", alerts["Root filesystem is 92% full on node-3"])
        self.assertEqual("", alerts["Scheduled job backup failed"], "an alert about an app names no host")

    def test_the_alert_host_comes_from_the_hosts_page_link_only(self):
        self.assertEqual("node-3", T._alert_host("/nodes?node=node%2D3&section=storage"))
        self.assertEqual("", T._alert_host("/nodes"))
        self.assertEqual("", T._alert_host("/nodes?section=hostos"))
        self.assertEqual("", T._alert_host("/containers?node=node-3"))
        self.assertEqual("", T._alert_host(""))

    def test_an_unreadable_alerts_or_history_file_is_named_not_empty(self):
        import homestead_alerts as ALERTS
        import homestead_history as HISTORY
        for module, name, source in ((ALERTS, "alerts.json", "alerts"), (HISTORY, HISTORY.FILE, "hosts")):
            target, attr, real = REAL_READERS[source]
            with self.subTest(source), tempfile.TemporaryDirectory() as folder, mock.patch.object(module, "DATA_DIR", folder), \
                 mock.patch.object(target, attr, real):       # the real reader, not the feed's fake
                with open(os.path.join(folder, name), "w", encoding="utf-8") as handle:
                    handle.write("not json")
                out = self.feed()
                self.assertEqual([source], [u["source"] for u in out["unread"] if u["source"] in ("alerts", "hosts")])

    def test_another_failure_names_its_kind_not_its_words(self):
        def broken():
            raise RuntimeError("GET https://192.0.2.10:6443/apis/batch/v1/cronjobs refused")
        with mock.patch.object(T, "_cron_rows", broken):
            out = self.feed()
        gone = [u for u in out["unread"] if u["source"] == "schedules"]
        self.assertEqual("Homestead could not read it (RuntimeError)", gone[0]["reason"])
        self.assertNotIn("192.0.2.10", json.dumps(out))


class AuditTests(DataDir):
    def setUp(self):
        super().setUp()
        self.src = Sources(self)
        self.src.changes = self.src.restarts = self.src.cron = self.src.alerts = self.src.hosts = []

    def line(self, at, **kw):
        entry = {"v": 1, "at": iso(at).replace("Z", ".000Z"), "replica": "homestead-abc", "via": "browser",
                 "user": "alice", "role": "admin", "addr": "192.0.2.15", "access": "alice@example.com",
                 "method": "POST", "path": "/api/restart", "target": {"ns": "apps", "name": "game"}, "status": 200, "ms": 12}
        entry.update(kw)
        return json.dumps(entry)

    def write(self, lines, name=None):
        import homestead_audit as AUDIT
        with open(os.path.join(self.tmp.name, name or AUDIT.FILE), "a", encoding="utf-8") as handle:
            handle.write("".join(l + "\n" for l in lines))

    def audit(self, role="admin", since=T0 - 86400):
        out = T.timeline("alice", role, since=since, now=T0)
        return [e for e in out["entries"] if e["kind"] == "action"], [u for u in out["unread"] if u["source"] == "audit"]

    def test_audit_for_admins_only(self):
        self.write([self.line(T0 - 60)])
        for role in ("viewer", "operator"):
            entries, unread = self.audit(role)
            self.assertEqual([], entries)
            self.assertEqual([{"source": "audit", "label": "Audit log", "reason": "shown to admins only", "admin_only": True}],
                             unread)
        entries, unread = self.audit()
        self.assertEqual(([("alice POST /api/restart", "apps/game", "info", T0 - 60)], []),
                         ([(e["text"], e["app"], e["tone"], e["at"]) for e in entries], unread))

    def test_audit_line_without_address_email_or_key(self):
        self.write([self.line(T0 - 60, via="key", key="k-0123456789", owner="alice"),
                    self.line(T0 - 30, via="mcp", tool="container_restart", status=500)])
        entries, _ = self.audit()
        text = json.dumps(entries)
        for secret in ("192.0.2.15", "example.com", "k-0123456789", "homestead-abc"):
            self.assertNotIn(secret, text)
        self.assertEqual(["alice's AI agent: container_restart failed (500)", "alice POST /api/restart (API key)"],
                         [e["text"] for e in entries])
        self.assertEqual("bad", entries[0]["tone"])

    def test_refused_requests_are_one_entry(self):
        self.write([self.line(T0 - 300, status=403), self.line(T0 - 200, status=401, user=""),
                    self.line(T0 - 100, status=200, outcome="refused", via="mcp", tool="container_restart")])
        entries, _ = self.audit()
        self.assertEqual([("3 requests were refused", "warn", T0 - 100)], [(e["text"], e["tone"], e["at"]) for e in entries])

    def test_older_file_is_read_after_the_newer_one(self):
        import homestead_audit as AUDIT
        self.write([self.line(T0 - 500, path="/api/old")], AUDIT.FILE + ".1")
        self.write([self.line(T0 - 50, path="/api/new")])
        entries, _ = self.audit()
        self.assertEqual(["alice POST /api/new", "alice POST /api/old"], [e["text"] for e in entries])
        entries, _ = self.audit(since=T0 - 100)
        self.assertEqual(["alice POST /api/new"], [e["text"] for e in entries])

    def test_audit_read_is_bounded_and_says_so(self):
        with mock.patch.object(T, "AUDIT_READ", 4096):
            self.write([self.line(T0 - 10000 + i) for i in range(200)])
            entries, unread = self.audit()
        self.assertLess(len(entries), 200)
        self.assertTrue(entries)
        self.assertEqual(["the newest 4 KiB of the audit log were read, and older lines are not shown"],
                         [u["reason"] for u in unread])

    def test_cut_or_garbled_lines_are_skipped(self):
        self.write(["not json", '{"at": 5}', self.line(T0 - 60), self.line(T0 - 30)[:40]])
        entries, unread = self.audit()
        self.assertEqual(["alice POST /api/restart"], [e["text"] for e in entries])
        self.assertEqual([], unread)

    def test_no_audit_file_means_nothing_yet_not_unread(self):
        entries, unread = self.audit()
        self.assertEqual(([], []), (entries, unread))

    def test_an_unreadable_audit_file_is_named(self):
        import homestead_audit as AUDIT
        os.mkdir(os.path.join(self.tmp.name, AUDIT.FILE))      # a folder where the file should be
        entries, unread = self.audit()
        self.assertEqual(1, len(unread))
        self.assertIn("could not read", unread[0]["reason"])


def request(user="alice", role="viewer", **query):
    import types
    return types.SimpleNamespace(user=user, role=role, query={k: [v] for k, v in query.items()}, body={},
                                 method="GET", path="/api/timeline")

    def test_a_rotation_between_the_two_opens_is_not_read_twice(self):
        import homestead_audit as AUDIT
        self.write([self.line(T0 - 50, path="/api/new")])
        os.link(os.path.join(self.tmp.name, AUDIT.FILE), os.path.join(self.tmp.name, AUDIT.FILE + ".1"))
        entries, _ = self.audit()
        self.assertEqual(["alice POST /api/new"], [e["text"] for e in entries])

    def test_held_back_refusals_are_counted(self):
        import homestead_audit as AUDIT
        self.write([json.dumps({"v": 1, "at": iso(T0 - 40).replace("Z", ".000Z"), "event": "audit-suppressed",
                                "suppressed": 12, "addr": "192.0.2.15", "detail": "12 more refused requests from 192.0.2.15"}),
                    self.line(T0 - 30, status=403)])
        entries, _ = self.audit()
        self.assertEqual(["13 requests were refused"], [e["text"] for e in entries])
        self.assertNotIn("192.0.2.15", json.dumps(entries))


class RouteTests(DataDir):
    def setUp(self):
        super().setUp()
        self.src = Sources(self)
        patcher = mock.patch.object(T.time, "time", lambda: T0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_routes_declared_viewer(self):
        import homestead_routes as ROUTES
        self.assertIn("homestead_timeline", ROUTES.MODULES)
        self.assertEqual("viewer", T.ROUTES[("GET", "/api/timeline")][0])
        self.assertEqual("viewer", T.ROUTES[("POST", "/api/timeline/seen")][0])

    def test_since_query_is_validated(self):
        get = T.ROUTES[("GET", "/api/timeline")][1]
        self.assertEqual(T0 - 3600, get(request(since=str(T0 - 3600)))["since"])
        for bad in ("yesterday", "", "1e99", "-5", "nan"):
            with self.subTest(bad), self.assertRaises(ValueError):
                get(request(since=bad))

    def test_get_does_not_move_the_marker(self):
        get = T.ROUTES[("GET", "/api/timeline")][1]
        get(request())
        self.assertFalse(os.path.exists(self.seen_file()))

    def test_seen_marks_only_the_caller(self):
        seen = T.ROUTES[("POST", "/api/timeline/seen")][1]
        self.assertEqual({"ok": True, "since": T0 - T.FIRST_LOOK}, seen(request("bob")))
        self.assertEqual(["bob"], list(self.seen()["users"]))
        self.assertEqual({"ok": False, "reason": "Only a signed-in account has a last visit to remember."},
                         seen(request("")))

    def test_seen_reports_a_write_it_could_not_make(self):
        seen = T.ROUTES[("POST", "/api/timeline/seen")][1]
        with mock.patch.object(SHARED, "WRITE_GUARD", mock.Mock(side_effect=ValueError("Homestead's data is being moved"))):
            self.assertEqual({"ok": False, "reason": "Homestead's data is being moved"}, seen(request()))

    def test_the_marker_is_not_an_audited_change_nor_an_agent_tool(self):
        import homestead_audit as AUDIT
        self.assertIn(("POST", "/api/timeline/seen"), AUDIT.NOT_AUDITED)


class HostMaintenanceSinceTests(unittest.TestCase):
    def test_started_or_ended_after_since_and_bad_rows_left_out(self):
        import homestead_history as HISTORY
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(HISTORY, "DATA_DIR", folder):
            with open(os.path.join(folder, HISTORY.FILE), "w", encoding="utf-8") as handle:
                json.dump({"maintenance": [
                    {"id": "a", "job": "a", "node": "node-1", "reason": "OS update", "start": T0 - 900, "end": T0 - 100},
                    {"id": "b", "job": "b", "node": "node-2", "reason": "host reboot", "start": T0 - 5000, "end": T0 - 10},
                    {"id": "c", "job": "c", "node": "node-3", "reason": "host reboot", "start": T0 - 5000, "end": T0 - 4000},
                    {"id": "d", "job": "d", "node": "node-4", "reason": "OS update", "start": T0 - 50, "end": None},
                    {"id": "e", "node": "node-5", "start": T0}]}, handle)
            self.assertEqual(["b", "a", "d"], [e["job"] for e in HISTORY.maintenance_since(T0 - 1000)])

class ReadsOnceTests(DataDir):
    """A timeline request reads each source once (#981)."""
    def test_alerts_and_host_history_files_are_each_opened_once(self):
        import builtins
        import homestead_alerts as ALERTS
        import homestead_history as HISTORY
        with tempfile.TemporaryDirectory() as alerts_dir, tempfile.TemporaryDirectory() as history_dir, \
             mock.patch.object(ALERTS, "DATA_DIR", alerts_dir), mock.patch.object(HISTORY, "DATA_DIR", history_dir):
            with open(os.path.join(alerts_dir, "alerts.json"), "w", encoding="utf-8") as handle:
                json.dump({"seq": 1, "active": {}, "acknowledgements": {}, "log": [
                    {"id": 1, "at": T0 - 60, "phase": "raised", "key": "k", "category": "degraded",
                     "severity": "degraded", "title": "Something", "href": "/nodes?node=node-1"}]}, handle)
            with open(os.path.join(history_dir, HISTORY.FILE), "w", encoding="utf-8") as handle:
                json.dump({"maintenance": [{"node": "node-1", "start": T0 - 300, "end": T0 - 200, "reason": "OS update",
                                            "job": "j", "outcome": "returned"}]}, handle)
            opened, real_open = [], builtins.open
            def counting(path, *args, **kwargs):
                opened.append(os.path.basename(str(path)))
                return real_open(path, *args, **kwargs)
            with mock.patch("builtins.open", counting):
                out = T.timeline("alice", "viewer", since=T0 - 3600, now=T0)
        self.assertEqual(1, opened.count("alerts.json"))
        self.assertEqual(1, opened.count(HISTORY.FILE))
        self.assertEqual({"alert", "host"}, {e["kind"] for e in out["entries"] if e["kind"] in ("alert", "host")})

    def test_each_audit_line_is_parsed_once(self):
        lines = [json.dumps({"v": 1, "at": iso(T0 - 1000 + i).replace("Z", ".000Z"), "user": "alice", "role": "admin",
                             "method": "POST", "path": "/api/restart", "status": 200}).encode() for i in range(50)]
        data = b"\n".join(lines) + b"\n"
        path = os.path.join(self.tmp.name, "audit-test.jsonl")
        with open(path, "wb") as out_file:
            out_file.write(data)
        real_loads = json.loads
        calls = []
        def counting(raw, *args, **kwargs):
            calls.append(1)
            return real_loads(raw, *args, **kwargs)
        with open(path, "rb") as handle, mock.patch.object(json, "loads", counting):
            out, cut = T._read_lines([handle], T0 - 2000, T.AUDIT_READ)
        self.assertEqual(50, len(out))
        self.assertLessEqual(len(calls), 51, "one parse per line, not two")

if __name__ == "__main__":
    unittest.main()
