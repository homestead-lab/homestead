import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_rebuild_failures as FAILURES
import homestead_shared as SHARED

STAMP = "2026-12-01T10:04:00Z"
NOW = 1796119500
ENGINE = {"metadata": {"uid": "engine-uid"}, "spec": {"volumeName": "example"}}


def event(uid, count=1, stamp=STAMP):
    return {"metadata": {"uid": uid}, "involvedObject": {"kind": "Engine", "namespace": "longhorn-system",
            "apiVersion": "longhorn.io/v1beta2", "uid": "engine-uid"}, "type": "Warning",
            "reason": "FailedRebuilding", "count": count, "firstTimestamp": stamp, "lastTimestamp": stamp,
            "message": "failed to sync files: read volume-snap-example.img: input/output error"}


class RebuildFailures(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(SHARED, "DIR", self.enterContext(tempfile.TemporaryDirectory())))

    def record(self, *events):
        FAILURES.collect(lambda _: {"items": list(events)}, now=NOW)

    def test_retry_survives_event_expiry_and_repeated_polls(self):
        self.record(event("a"))
        self.record(event("a", 2), event("b"))
        self.record()
        report = FAILURES.by_volume([ENGINE], {"example": NOW - 600})["example"]
        self.assertEqual(3, report["count"])
        self.assertIn("input/output error", report["reason"])
        self.assertIn("snapshot", report["advice"].lower())
        self.assertEqual({}, FAILURES.by_volume([ENGINE], {"example": NOW}))
        self.assertEqual({}, FAILURES.by_volume([ENGINE], {}))
        other = dict(ENGINE, metadata={"uid": "replacement"})
        self.assertEqual({}, FAILURES.by_volume([other], {"example": NOW - 600}))

    def test_long_rebuild_messages_explain_the_cause_and_keep_the_evidence(self):
        for i, (message, phrase) in enumerate([
                ("replica is purging snapshots", "Snapshot cleanup"),
                ("cannot set rebuilding=true from state rebuilding", "already in progress"),
                ("error reading from server: EOF", "connection closed")]):
            raw = "volume-snap-many.img.meta ActualSize:0}] rpc error: " + message
            self.record(dict(event(str(i), stamp=f"2026-12-01T10:04:0{i}Z"), message=raw))
            report = FAILURES.by_volume([ENGINE], {"example": NOW - 600})["example"]
            self.assertIn(phrase, report["reason"])
            self.assertEqual(raw, report["technical_detail"])
            self.assertNotIn("volume-snap", report["reason"])
        self.record(event("later", stamp="2026-12-01T10:04:05Z"))
        report = FAILURES.by_volume([ENGINE], {"example": NOW - 600})["example"]
        self.assertNotIn("technical_detail", report)
        self.assertIn("input/output error", report["reason"])

    def test_disk_diagnosis_requires_one_known_whole_copy_and_its_own_warning(self):
        copy = {"whole": True, "node": "host", "disk": "sdb"}
        other = {("host", "sdc"): ["1 pending sector"], ("another", "sdb"): ["2 pending sectors"]}
        title = "archive rebuild failed 1 time."
        for copies in (None, [], [copy, {**copy, "node": "another"}]):
            self.assertEqual(title, FAILURES.headline("archive", 1, copies, other))
        self.assertEqual(title + " Its only complete copy is on host/sdb.", FAILURES.headline("archive", 1, [copy], other))

    def test_only_verified_longhorn_engine_events_count(self):
        unrelated = event("c", 20)
        unrelated["involvedObject"]["kind"] = "Pod"
        self.record(unrelated)
        self.assertFalse(FAILURES.by_volume([ENGINE], {"example": NOW - 600}))

    def test_duplicate_start_burst_is_one_incident_and_retains_its_evidence(self):
        raw = "rpc error: cannot set rebuilding=true from state rebuilding"
        row = dict(event("a", 25), lastTimestamp="2026-12-01T10:04:03Z", message=raw)
        self.record(row)
        def report():
            return FAILURES.by_volume([ENGINE], {"example": NOW - 600})["example"]
        result = report()
        self.assertEqual((1, 24, raw), (result["count"], result["retries"], result["technical_detail"]))
        self.assertIn("25 rebuild requests during one recovery", FAILURES.headline("data", 1, [], {}, retries=24))
        self.record(dict(row, count=26, lastTimestamp="2026-12-01T10:05:00Z"))
        self.assertEqual(26, report()["count"])
        self.record(event("b", 25))
        self.assertEqual(51, report()["count"])

    def test_interrupted_rebuild_preserves_both_messages_and_counts_separate_attempts(self):
        duplicate = "cannot set rebuilding=true from state rebuilding"
        closed = "error reading from server: EOF"
        self.record(dict(event("a"), message=duplicate),
                    dict(event("b", stamp="2026-12-01T10:04:01Z"), message=closed))
        def report():
            return FAILURES.by_volume([ENGINE], {"example": NOW - 600})["example"]
        result = report()
        self.assertEqual((1, 1), (result["count"], result["interruptions"]))
        self.assertIn(duplicate, result["related_detail"])
        self.assertIn(closed, result["technical_detail"])
        self.assertIn("interrupted", FAILURES.headline("data", 1, [], {}, interruptions=1))
        self.record(dict(event("c", stamp="2026-12-01T10:04:08Z"), message=closed),
                    dict(event("d", stamp="2026-12-01T10:04:08Z"), message=duplicate))
        self.assertEqual((2, 2), (report()["count"], report()["interruptions"]))
        self.record(event("e", stamp="2026-12-01T10:04:09Z"))
        self.assertEqual(3, report()["count"])
        self.assertIn("input/output error", report()["reason"])

    def test_do_not_pair_unrelated_stream_errors(self):
        duplicate = dict(event("a"), message="cannot set rebuilding=true from state rebuilding")
        closed = dict(event("b"), message="error reading from server: EOF")
        other = dict(ENGINE, metadata={"uid": "other"})
        for row, count in [(dict(closed, count=2), 3),
                           (dict(closed, involvedObject=dict(closed["involvedObject"], uid="other")), 2),
                           (dict(closed, message="input/output error " + closed["message"]), 2),
                           (dict(closed, firstTimestamp="2026-12-01T10:04:08Z", lastTimestamp="2026-12-01T10:04:08Z"), 2)]:
            with patch.object(SHARED, "DIR", self.enterContext(tempfile.TemporaryDirectory())):
                self.record(duplicate, row)
                result = FAILURES.by_volume([ENGINE, other], {"example": NOW - 600})["example"]
                self.assertEqual(count, result["count"])
                self.assertNotIn("interruptions", result)

    def test_aggregated_event_spanning_healthy_interval_counts_only_proven_failure(self):
        row = event("a", 9)
        row["firstTimestamp"] = "2026-11-28T10:04:00Z"
        self.record(row)
        self.assertEqual(1, FAILURES.by_volume([ENGINE], {"example": NOW - 600})["example"]["count"])

    def test_timeout_polls_and_disconnect_are_one_issue_then_three_new_targets_fail(self):
        def warning(port, message, first, last=None, count=1):
            address = f"192.0.2.1:{port}"
            raw = f"Failed rebuilding replica with Address {address}: proxyServer=192.0.2.1:8501 " \
                  f"destination=192.0.2.1:10000: failed to add replica tcp://{address}: {message}"
            return dict(event(first, count, f"2026-12-01T{first}Z"), message=raw,
                        lastTimestamp=f"2026-12-01T{last or first}Z")

        def report():
            return FAILURES.by_volume([ENGINE], {"example": NOW - 1200})["example"]

        timeout = "rpc error: code = DeadlineExceeded desc = context deadline exceeded"
        start = warning(10001, "failed to prepare rebuilding replica: " + timeout, "09:50:00")
        polls = warning(10001, "failed to get replica: " + timeout, "09:53:00", "09:53:40", 24)
        closed = warning(10001, "error reading from server: EOF", "09:55:09")
        self.record(start, polls, closed)
        self.record(polls)
        self.assertEqual((1, 26), (report()["count"], report()["warnings"]))
        failed = "cannot set rebuilding=false from state error"
        self.record(*(warning(10002 + i, failed, f"10:04:0{i}") for i in range(3)))
        result = report()
        self.assertEqual((4, 29), (result["count"], result["warnings"]))
        self.assertIn("destination copy had already failed", result["reason"])
        self.assertIn(failed, result["technical_detail"])
        active = FAILURES.diagnosis("data", result, [{"node": "target", "rebuilding": True}], {},
                                    {"pct": 0}, [])
        self.assertEqual("data is rebuilding on target.", active["headline"])
        self.assertIn("0% complete", active["progress"])
        self.assertIn("4 rebuild issues from 29 warnings. Last warning on 01 Dec at 10:04 UTC", active["history"])
        stopped = FAILURES.diagnosis("data", result, [], {}, {"pct": 90, "error": "disk full"}, [])
        self.assertNotIn("is rebuilding", stopped["headline"])
        self.assertEqual("Current rebuild error: disk full", stopped["progress"])

    def test_transport_groups_do_not_hide_separate_failures(self):
        raw = "failed to get replica tcp://192.0.2.1:1234: context deadline exceeded"
        first = dict(event("a"), message=raw)
        later = dict(event("b", stamp="2026-12-01T10:04:10Z"), message=raw)
        other = dict(ENGINE, metadata={"uid": "other"})
        for change, count in [
                ({"message": raw.replace("1234", "1235")}, 2),
                ({"message": raw.replace("192.0.2.1", "192.0.2.2")}, 2),
                ({"involvedObject": dict(later["involvedObject"], uid="other")}, 2),
                ({"count": 4, "message": "input/output error " + raw}, 5),
                ({"count": 4, "message": "no space left " + raw}, 5),
                ({"count": 4, "message": "context deadline exceeded"}, 5),
                ({"count": 4, "lastTimestamp": "2026-12-01T10:05:11Z"}, 5),
                ({"firstTimestamp": "2026-12-01T10:07:01Z", "lastTimestamp": "2026-12-01T10:07:01Z"}, 2)]:
            with self.subTest(change=change), patch.object(SHARED, "DIR", self.enterContext(tempfile.TemporaryDirectory())):
                self.record(first, dict(later, **change))
                result = FAILURES.by_volume([ENGINE, other], {"example": NOW - 600})["example"]
                self.assertEqual(count, result["count"])
                self.assertEqual(count, result["warnings"])

    def test_address_includes_the_entire_ipv6_host_and_port(self):
        for address in ("[2001:db8:1::2]:1234", "[2001:db8:1::3]:1234", "[2001:db8:1::2]:1235"):
            row = {"reason": f"Failed rebuilding replica with Address {address}: context deadline exceeded",
                   "first": NOW, "last": NOW, "count": 1}
            self.assertEqual(address, FAILURES._transport(row))
