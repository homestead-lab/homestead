"""Longhorn timeouts, probe counters and logging without exposing workload logs."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "server" / "probe"))
import probe
import homestead_storage_latency as latency
import homestead_node_probes as probes

STAMP = "2026-12-30T22:34:49.250000000Z"
AT = latency._epoch(STAMP)
PEER = "10.42.2.130:10141"
LOG = f"""{STAMP} [disk-e-0] time="..." level=error msg="R/W Timeout. No response received in 8s" peerAddr="{PEER}"
{STAMP} Dec 30 22:34:45.256679: REQ 464260 ->{PEER} P[  0kB@0kB]    776us
{STAMP} Dec 30 22:34:47.255942: REQ 464261 ->{PEER} P[  0kB@0kB]    373us
{STAMP} Dec 30 22:34:38.476421: REQ 464251 ->{PEER} R[124kB@373295872kB] 10770900us failed
{STAMP} Dec 30 22:34:40.146421: REQ 464255 ->{PEER} P[  0kB@0kB]    12345us failed
{STAMP} Dec 30 22:34:36.146421: REQ 464254 ->{PEER} P[  0kB@0kB]    9999us
{STAMP} Dec 30 22:34:38.146421: REQ 464253 ->10.42.2.99:10141 W[ 12kB@10kB] 11100000us failed
private data"""


def row(t, disk, rx=0):
    return [AT+t, {"sda": disk}, "eth0", {"rx_errors": rx}]


class StorageLatencyTests(unittest.TestCase):
    def test_request_not_block_time_and_only_successful_pings_during_wait(self):
        self.assertEqual(latency.trace(LOG, "disk-e-0", PEER, AT),
                         dict(timeout=True, operation="read", failed_request_ms=10770.9,
                              probe_replies_during_request=2, slowest_reply_ms=0.776))
        for args in (("other", PEER, AT), ("disk-e-0", "other", AT), ("disk-e-0", PEER, AT+60)):
            self.assertEqual({}, latency.trace(LOG, *args))
        self.assertEqual({"timeout": True}, latency.trace(LOG.splitlines()[0], "disk-e-0", PEER, AT))

    def test_year_boundary_and_no_matching_ping(self):
        log = LOG.replace("2026-12-30T22:34:49", "2027-01-01T00:00:01").replace(
            "Dec 30 22:34:38.476421", "Dec 31 23:59:50.476421").replace(" R[", " W[")
        result = latency.trace(log, "disk-e-0", PEER, latency._epoch("2027-01-01T00:00:01Z"))
        self.assertEqual("write", result["operation"])
        self.assertIsNone(result["slowest_reply_ms"])

    def test_one_sample_per_second_excludes_virtual_disks_and_missing_counters(self):
        files = {"/host/proc/diskstats": "8 0 sda 10 0 20 30 40 0 50 60 2 70 80\n"
                 "8 1 sda1 11 0 20 30 40 0 50 60 2 70 80\n8 2 sdb x 0 20 30 40 0 50 60 2 70 80",
                 "/host/sys/class/net/eth0/carrier_changes": "1"}
        with patch.object(probe, "_read", side_effect=files.get), patch.object(probe, "default_interface", return_value="eth0"):
            _, disks, nic, net = probe._io_sample(("sda", "sdb"))
        self.assertEqual(disks, {"sda": [10, 30, 40, 60, 2, 70]})
        self.assertEqual((nic, net), ("eth0", {"carrier_changes": 1}))

    def test_bounded_private_cache_handles_overlapping_polls_and_older_probe(self):
        entry = {}
        for i in range(0, 300, 15):
            payload = {"storage_io": [row(i-j, [1]*6) for j in range(23, -1, -1)]}
            probes._keep_io(entry, payload, AT+i)
            self.assertNotIn("storage_io", payload)
        self.assertEqual(180, len(entry["storage_io"]))
        probes._keep_io(entry, {"numa_source": {"pod": {"uid": "replacement"}}, "storage_io": []}, AT+295)
        self.assertEqual({}, entry["storage_io"])
        probes._keep_io(entry, {}, AT+300)
        self.assertNotIn("storage_io", entry)

    def test_queued_reads_and_average_completion_wait_exclude_reset_gaps_and_unrelated_disk(self):
        rows = [row(-50, [100]*6), row(-10, [0, 0, 0, 0, 4, 0]),
                row(-9, [0, 0, 0, 0, 5, 900], 1), row(-8, [2, 800, 1, 50, 1, 1800], 1),
                row(-7, [0]*6), row(1, [3, 5000, 0, 0, 8, 9000])]
        result = latency.window(rows, "sda", AT)
        self.assertEqual(result["queued_without_read_write_completion_s"], 1)
        self.assertEqual(result["peak_interval_mean_read_ms"], 400)
        self.assertEqual(result["peak_interval_mean_write_ms"], 50)
        self.assertEqual(result["busy_pct"], 90)
        self.assertEqual(result["peak_in_flight"], 5)
        self.assertEqual(result["interface_deltas"], {"eth0": {"rx_errors": 1}})
        self.assertNotIn("disk", latency.window(rows, "sdb", AT))
        self.assertNotIn("disk", latency.window([row(0, None), row(1, [])], "sda", AT))

    def test_collect_matches_engine_uid_once_and_only_prints_summary(self):
        event = {"metadata": {"uid": "event"}, "reason": "Faulted", "type": "Warning",
                 "reportingComponent": "longhorn-engine-controller", "lastTimestamp": STAMP,
                 "message": "Detected replica disk-r-1 (10.42.2.130:10140) in error",
                 "involvedObject": {"name": "disk-e-0", "uid": "engine", "namespace": "longhorn-system",
                                    "kind": "Engine", "apiVersion": "longhorn.io/v1beta2"}}
        engine = {"metadata": {"uid": "changed"}, "spec": {"volumeName": "disk", "nodeID": "a"},
                  "status": {"instanceManagerName": "instance-manager-test"}}
        replica = {"spec": {"volumeName": "disk", "nodeID": "b", "diskPath": "/mnt/drive"}}

        def read(path):
            return {latency._EVENTS: {"items": [event]}, latency._LH+"/engines/disk-e-0": engine,
                    latency._LH+"/replicas/disk-r-1": replica}[path]

        mounts = [{"disk": "sda", "mountpoint": "/mnt/drive"}, {"disk": "sdb", "mountpoint": "/"}]
        samples = [row(-2, [11, 15, 0, 0, 1, 0]), row(-1, [12, 45, 0, 0, 2, 750])]
        with patch.object(latency, "_seen", {}), patch.object(latency.KUBE, "raw_get", return_value=LOG) as logs, \
                patch.object(probes, "storage_io", return_value=(mounts, samples)), \
                patch("builtins.print") as output:
            latency.collect(read, AT+60)
            logs.assert_not_called()
            engine["metadata"]["uid"] = "engine"
            event["metadata"]["uid"] = "next"
            for delay in (10, 60, 120, 200):
                latency.collect(read, AT+delay)
            logs.assert_called_once()
            self.assertLessEqual(logs.call_args.kwargs["max_bytes"], 1048576)
            output.assert_called_once()
            line = output.call_args.args[0]
            self.assertNotIn("private data", line)
            self.assertNotIn(PEER, line)
            self.assertEqual(json.loads(line)["failed_request_ms"], 10770.9)
            self.assertEqual(json.loads(line)["replica_host"], "b")
            self.assertEqual(json.loads(line)["replica_io"]["disk"], "sda")
            self.assertEqual(json.loads(line)["replica_io"]["peak_interval_mean_read_ms"], 30)
            self.assertIsNone(latency.DEADLINE.remaining())
