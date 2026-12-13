"""Diagnostic exports preserve evidence without sharing private originals."""
import io
import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_diagnostics as D
import homestead_route_policy as POLICY
from fakes.job_store import put
from rebind import keep_bound


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        keep_bound(self, D)
        self.reads = []
        self.jobs = Mock()
        self.jobs.diagnostic_summaries.return_value = [{"id": "job-1", "kind": "restart", "title": "Restart photos", "status": "failed", "message": "password=job-secret"}]
        D.bind(self.temp.name, self.read, self.jobs, "2.8.293", "lab", "homestead-abc")
        self.report_id = D.create("alice")["id"]
        # One copy unless a test says otherwise; Homestead's own health as Settings shows it.
        self.holder = "homestead-abc"
        patcher = patch.object(D.LEADER, "status", side_effect=lambda: {"holder": self.holder})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.health = {"identity": "homestead-abc", "leader": True,
                       "replicas": {"leader": "homestead-abc", "pods": [{"name": "homestead-abc", "node": "private-node"},
                                                                          {"name": "homestead-def", "node": "other-node"}]},
                       "loops": [{"name": "jobs", "label": "Jobs", "state": "failing", "error": "password=loop-secret"}],
                       "permissions": {"state": "current"}}
        patcher = patch.object(D.SELF_HEALTH, "report", side_effect=lambda: self.health)
        patcher.start()
        self.addCleanup(patcher.stop)

    def read(self, path, timeout=5):
        self.reads.append(path)
        if "/nodes?" in path:
            return {"items": [{"metadata": {"name": "private-node"}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}]}
        if "previous=true" in path:
            raise OSError("no previous pod")
        if "/pods/homestead-lead/log?" in path:
            return "leader-line homestead-lead alerts: boom on private-node\n"
        if "/log?" in path:
            return "node=private-node password=secret-value Authorization: Bearer original-token\naddress=192.0.2.10 alice@example.com\n"
        if "/events?" in path:
            return {"items": [{"message": "private-node could not start photos", "involvedObject": {"name": "photos", "namespace": "lab", "kind": "Pod"}}]}
        raise AssertionError(path)

    def ready(self):
        D.append(self.report_id, "alice", 1, [{"kind": "click", "at": 100, "action": "restart", "operation": "job-1", "value": "never-collect"}])
        D.stop(self.report_id, "alice")
        D.prepare(self.report_id, "alice", "private-node failed", "password=comment-secret on private-node", ["service", "cluster", "jobs"])

    def test_anonymised_and_full_packages_preserve_same_timeline(self):
        self.ready()
        name, mime, raw = D.export(self.report_id, "alice", "full", True)
        self.assertTrue(name.endswith("-full.zip"))
        self.assertEqual("application/zip", mime)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            full = archive.read("report.log").decode()
            self.assertIn("secret-value", full)
            self.assertIn("private-node", full)
            self.assertNotIn("never-collect", full)
            self.assertNotIn("not-collected", full)
        _, _, raw = D.export(self.report_id, "alice", "anonymised", True)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            all_text = "\n".join(archive.read(name).decode() for name in archive.namelist())
            for secret in ("secret-value", "original-token", "private-node", "192.0.2.10", "alice@example.com", "comment-secret", "job-secret"):
                self.assertNotIn(secret, all_text)
            self.assertIn('"action": "restart"', all_text)
            for name in archive.namelist():
                if name.endswith(".json"):
                    json.loads(archive.read(name))
        self.assertTrue(all("secrets" not in path for path in self.reads))

    def test_the_package_holds_homestead_s_own_health_anonymised(self):
        # #1733: the tasks, copies, probe and permissions Settings shows.
        self.ready()
        full = D.snapshot(self.report_id, "alice", "full")
        self.assertIn({"source": "self-health.json", "state": "included"}, full["manifest"])
        self.assertEqual("failing", json.loads(full["sources"]["self-health.json"])["loops"][0]["state"])
        anonymised = D.snapshot(self.report_id, "alice")["sources"]["self-health.json"]
        for private in ("homestead-def", "other-node", "private-node", "loop-secret"):
            self.assertNotIn(private, anonymised)
        self.assertIn('"name": "jobs"', anonymised, "a task's name is a plain word, kept")

    def test_a_package_built_on_another_copy_holds_the_leader_s_log_too(self):
        self.holder = "homestead-lead"
        self.ready()
        full = D.snapshot(self.report_id, "alice", "full")
        self.assertIn("leader-line", full["sources"]["homestead-leader.log"])
        log = D.snapshot(self.report_id, "alice")["sources"]["homestead-leader.log"]
        self.assertTrue(log.startswith("leader-line <identifier-"), log)
        self.assertNotIn("homestead-lead", log)

    def test_on_the_leader_its_own_log_is_not_taken_twice(self):
        self.ready()
        self.assertNotIn("homestead-leader.log", D.snapshot(self.report_id, "alice", "full")["sources"])

    def test_every_route_is_admin_only(self):
        for (method, path), role in POLICY.POLICY.items():
            if path.startswith("/api/diagnostics"):
                self.assertEqual("admin", role, (method, path))

    def test_reports_cannot_be_read_changed_or_deleted_by_another_admin(self):
        self.assertEqual([], D.listing("bob"))
        for call in (lambda: D.snapshot(self.report_id, "bob"), lambda: D.append(self.report_id, "bob", 1, []),
                     lambda: D.stop(self.report_id, "bob"), lambda: D.delete(self.report_id, "bob"), lambda: D.issue(self.report_id, "bob")):
            with self.assertRaises(PermissionError):
                call()

    def test_expiry_removes_originals_and_disallows_download(self):
        with patch.object(D.time, "time", return_value=time.time() + D.TTL + 1):
            with self.assertRaises(ValueError):
                D.export(self.report_id, "alice", "full")
            D.cleanup()
        self.assertFalse(Path(D._path(self.report_id)).exists())

    def test_retrying_an_acknowledged_batch_does_not_duplicate_events(self):
        event = {"kind": "click", "at": 10}
        D.append(self.report_id, "alice", 1, [event])
        D.append(self.report_id, "alice", 1, [event])
        self.assertEqual(1, len(D.snapshot(self.report_id, "alice")["events"]))
        with self.assertRaises(ValueError):
            D.append(self.report_id, "alice", 3, [])

    def test_event_limit_is_reported_and_stop_still_works(self):
        with patch.object(D, "MAX_EVENTS", 1):
            D.append(self.report_id, "alice", 1, [{"kind": "click"}, {"kind": "click"}])
        row = D.stop(self.report_id, "alice")
        self.assertTrue(row["truncated"])
        self.assertEqual(1, row["events"])

    def test_query_and_unrecognised_fields_are_never_stored(self):
        D.append(self.report_id, "alice", 1, [{"kind": "request", "path": "/api/nodes?token=secret#extra", "body": "secret", "headers": {"password": "secret"}}])
        text = json.dumps(D.snapshot(self.report_id, "alice", "full"))
        self.assertNotIn("secret", text)
        self.assertIn("/api/nodes", text)

    def test_cleanup_and_listing_parse_an_unchanged_report_once(self):
        # #986: cleanup runs every 5 minutes on every copy and before every
        # listing; a report can hold megabytes of events and logs.
        D.create("alice")
        D.listing("alice")
        with patch.object(D.json, "load", wraps=json.load) as load:
            D.cleanup()
            rows = D.listing("alice")
        self.assertEqual(0, load.call_count)
        self.assertEqual(2, len(rows))
        D.append(self.report_id, "alice", 1, [{"kind": "click", "at": 10}])
        with patch.object(D.json, "load", wraps=json.load) as load:
            rows = D.listing("alice")
        self.assertEqual(1, load.call_count)
        self.assertEqual(1, next(r for r in rows if r["id"] == self.report_id)["events"])

    def test_a_report_rewritten_in_place_is_read_again(self):
        # An in-place rewrite of the same size can keep the inode and, with
        # utime, the mtime; its change time still moves.
        D.listing("alice")
        path = D._path(self.report_id)
        before = os.stat(path)
        text = Path(path).read_text()
        changed = text.replace('"Bug report"', '"Bug Report"')
        time.sleep(0.02)
        with open(path, "r+", encoding="utf-8") as handle:
            handle.write(changed)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual("Bug Report", D.listing("alice")[0]["title"])

    def test_interrupted_recording_is_recoverable_after_server_restart(self):
        with patch.object(D.time, "time", return_value=time.time() + 120):
            self.assertEqual("interrupted", D.listing("alice")[0]["status"])
        self.assertEqual("draft", D.stop(self.report_id, "alice")["status"])

    def test_late_delivery_saves_already_captured_events_without_extending_limit(self):
        with patch.object(D.time, "time", return_value=time.time() + 900):
            D.append(self.report_id, "alice", 1, [{"kind": "click", "at": 100}, {"kind": "click", "at": 700000}])
            row = D.stop(self.report_id, "alice")
        self.assertEqual(1, row["events"])

    def test_collection_failure_is_listed_without_discarding_the_recording(self):
        self.ready()
        row = D.snapshot(self.report_id, "alice")
        self.assertIn({"source": "homestead-previous.log", "state": "unavailable"}, row["manifest"])
        self.assertEqual(1, len(row["events"]))

    def test_anonymiser_failure_cannot_fall_back_to_full_export_or_issue(self):
        self.ready()
        with patch.object(D.Anonymiser, "value", side_effect=ValueError("cannot sanitise")):
            with self.assertRaises(ValueError):
                D.export(self.report_id, "alice", "anonymised")
            with self.assertRaises(ValueError):
                D.issue(self.report_id, "alice")
            self.assertIn(b"secret-value", D.export(self.report_id, "alice", "full")[2])

    def test_issue_is_independently_anonymised_and_contains_exact_preview(self):
        self.ready()
        issue = D.issue(self.report_id, "alice")
        self.assertNotIn("private-node", json.dumps(issue))
        self.assertNotIn("comment-secret", json.dumps(issue))
        parsed = D.urllib.parse.parse_qs(D.urllib.parse.urlparse(issue["url"]).query)
        self.assertEqual(issue["title"], parsed["title"][0])
        self.assertEqual(issue["body"], parsed["body"][0])
        self.assertLess(len(issue["url"]), 1801)

    def test_draft_survives_without_collecting_logs(self):
        D.stop(self.report_id, "alice")
        D.draft(self.report_id, "alice", "UI freezes", "Expected the dialog to close")
        self.assertEqual("UI freezes", D.snapshot(self.report_id, "alice")["title"])
        self.assertEqual([], self.reads)

    def test_traversal_and_unsupported_formats_are_rejected(self):
        for report in ("../other", "", None):
            with self.assertRaises(ValueError):
                D.snapshot(report, "alice")
        with self.assertRaises(ValueError):
            D.export(self.report_id, "alice", "raw")

    def test_storage_has_a_global_limit(self):
        with patch.object(D, "MAX_RECORDS", 1):
            with self.assertRaises(ValueError):
                D.create("bob")

    def test_addresses_are_anonymised_without_losing_log_timestamps(self):
        text = D.Anonymiser([]).text("2026-10-02T12:30:40Z 2001:db8::1 192.0.2.10 aa:bb:cc:dd:ee:ff")
        self.assertIn("2026-10-02T12:30:40Z", text)
        for address in ("2001:db8::1", "192.0.2.10", "aa:bb:cc:dd:ee:ff"):
            self.assertNotIn(address, text)

    def test_job_evidence_never_refreshes_jobs_or_reads_console_output(self):
        import homestead_operations as OPS
        row = {"id": "job-1", "status": "running", "history": [{"message": "Started"}], "ref": {"password": "never-copy"}, "execution": "never-copy"}
        with patch.object(OPS, "DATA_DIR", self.temp.name):
            put(OPS, [row])
            with patch.object(OPS, "_refresh", side_effect=AssertionError("must not refresh")):
                result = OPS.diagnostic_summaries({"job-1"})
        self.assertEqual([{"message": "Started"}], result[0]["history"])
        self.assertNotIn("never-copy", json.dumps(result))

    def request(self, path, method="GET", body=None, role="admin", owner="alice", csrf=True):
        import server
        D.bind(self.temp.name, self.read, self.jobs, "2.8.293", "lab", "homestead-abc")
        handler = object.__new__(server.H)
        handler.path, handler.command = path, method
        handler.headers = {"X-Homestead-Auth": "1"} if csrf else {}
        handler._who = Mock(return_value={"user": owner, "role": role})
        handler._fleet_target = Mock(return_value="")
        handler._body = Mock(return_value=body or {})
        handler._client_ip = Mock(return_value="127.0.0.1")
        handler._send = Mock()
        with patch.object(server.CFACCESS, "enabled", return_value=False), patch.object(server, "require_self_data_write"):
            (handler.do_POST if method == "POST" else handler.do_GET)()
        return handler._send.call_args.args, handler

    def test_http_routes_enforce_role_csrf_and_ownership(self):
        for role in ("viewer", "operator"):
            self.assertEqual(403, self.request("/api/diagnostics", role=role)[0][0])
            self.assertEqual(403, self.request("/api/diagnostics/start", "POST", role=role)[0][0])
        self.assertEqual(403, self.request("/api/diagnostics/start", "POST", csrf=False)[0][0])
        self.assertEqual(403, self.request(f"/api/diagnostics/report?id={self.report_id}", owner="bob")[0][0])
        self.assertEqual(403, self.request(f"/api/diagnostics/download?id={self.report_id}&format=full", owner="bob")[0][0])

    def test_http_download_returns_an_attachment_and_real_zip(self):
        self.ready()
        response, handler = self.request(f"/api/diagnostics/download?id={self.report_id}&format=full&package=1")
        self.assertEqual((200, "application/zip"), (response[0], response[2]))
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(response[1])))
        self.assertTrue(any(key == "Content-Disposition" and "-full.zip" in value for key, value in handler._extra_headers))

    def test_invalid_format_and_id_are_client_errors(self):
        self.assertEqual(400, self.request(f"/api/diagnostics/download?id={self.report_id}&format=unsafe")[0][0])
        self.assertEqual(400, self.request("/api/diagnostics/report?id=../bad")[0][0])

    def test_batches_and_server_observations_are_exported_in_time_order(self):
        D.server_event(self.report_id, "alice", {"kind": "server", "request": "request-1", "status": 200})
        D.append(self.report_id, "alice", 1, [{"kind": "click", "at": 0}, {"kind": "request", "at": 1000, "request": "request-1"}])
        events = D.snapshot(self.report_id, "alice")["events"]
        self.assertEqual(sorted(event["at"] for event in events), [event["at"] for event in events])

    def test_malformed_event_times_cannot_poison_saved_reports(self):
        for event in ({"kind": []}, {"kind": "click", "at": "secret"}, {"kind": "click", "at": float("nan")}):
            with self.assertRaises(ValueError):
                D.append(self.report_id, "alice", 1, [event])


if __name__ == "__main__":
    unittest.main()
