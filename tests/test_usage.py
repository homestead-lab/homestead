"""App usage history: what each container uses, and the reservation Edit offers from it."""
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_usage as usage
import server
import homestead_workload_edit as WORKLOAD_EDIT
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster
from rebind import keep_bound

DAY = 86400
NOW = 1_760_000_000


def setUpModule():
    # No cluster here: a read on the way to what a test checks fails at once, as on CI,
    # instead of looking the API server's name up (tests/fakes/kube.py no_cluster).
    unittest.enterModuleContext(no_cluster())


def pod(name, ns="lab", phase="Running", owner=("ReplicaSet", "web-5c6b7"), labels=None):
    meta = {"name": name, "namespace": ns, "labels": labels or {"app": "web", "pod-template-hash": "5c6b7"}}
    if owner:
        meta["ownerReferences"] = [{"kind": owner[0], "name": owner[1], "controller": True}]
    return {"metadata": meta, "status": {"phase": phase}}


def metric(name, ns="lab", **containers):
    return {"metadata": {"name": name, "namespace": ns},
            "containers": [{"name": c, "usage": {"cpu": cpu, "memory": mem}} for c, (cpu, mem) in containers.items()]}


class UsageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        keep_bound(self, usage)
        usage.bind(folder.name, server.KUBE_HELPERS.parse_cpu, server.KUBE_HELPERS.parse_mem)

    def test_a_changed_file_is_read_again_without_a_stat_of_its_path(self):
        """stat() of a path is answered from the attribute cache on NFS (#1320)."""
        usage.record([("lab", "web", "web", 100, 400)], now=NOW)
        with mock.patch.object(usage.os, "stat", side_effect=OSError("answered from the attribute cache")):
            first = dict(usage._snapshot()["series"])
        usage.record([("lab", "api", "api", 100, 400)], now=NOW + usage.STEP)
        with mock.patch.object(usage.os, "stat", side_effect=OSError("answered from the attribute cache")):
            second = usage._snapshot()["series"]
        self.assertEqual((1, 2), (len(first), len(second)))

    def week(self, cpu_m=100, mem_mi=400, days=7, spikes=0, container="web"):
        """A reading every five minutes for days, the last few of them spikes.
        Each round goes through record(); between rounds the series is handed
        back from memory instead of the file (2,016 rewrites took 1.3-1.6 s per
        test on CI, #1749), and the last round's save is then written for real."""
        per_day = DAY // usage.STEP
        saved = []

        def load():
            return saved[-1][1] if saved else real_load()

        def save(path, value, **dump):
            saved[:] = [(path, value, dump)]

        real_load = usage._load
        with mock.patch.object(usage, "_load", load), mock.patch.object(usage.SHARED, "write_json", save):
            for i in range(days * per_day):
                spike = i >= days * per_day - spikes
                usage.record([("lab", "web", container, cpu_m * (8 if spike else 1), mem_mi * (2 if spike else 1))],
                             now=NOW - days * DAY + i * usage.STEP)
        if saved:
            path, value, dump = saved[0]
            usage.SHARED.write_json(path, value, **dump)

    def test_a_reading_is_kept_to_within_a_twentieth_either_way(self):
        for value in (1, 7.5, 100, 412, 4096):
            mid = usage._mid(usage._bucket(value))
            self.assertTrue(value / 1.05 - 1e-9 <= mid <= value * 1.05 + 1e-9, (value, mid))

    def test_steady_use_reads_as_itself_and_never_above_its_peak(self):
        self.week()
        found = usage.summary("lab", "web", "web", now=NOW)
        self.assertLessEqual(found["cpu_p95_m"], found["cpu_max_m"])
        self.assertTrue(95 <= found["cpu_p95_m"] <= 100, found["cpu_p95_m"])

    def test_a_day_of_readings_is_enough_for_a_suggestion(self):
        self.week(days=1, spikes=0)
        self.assertIn("suggest", usage.summary("lab", "web", "web", now=NOW - 1))

    def test_one_reading_says_how_long_until_a_suggestion(self):
        usage.record([("lab", "web", "web", 100, 400)], now=NOW)
        early = usage.summary("lab", "web", "web", now=NOW)
        self.assertNotIn("suggest", early)
        self.assertIn("0 hours so far", early["why"])

    def test_three_hours_across_midnight_are_three_hours_not_two_days(self):
        midnight = NOW - NOW % DAY
        for i in range(36):
            usage.record([("lab", "web", "web", 100, 400)], now=midnight - 18 * usage.STEP + i * usage.STEP)
        found = usage.summary("lab", "web", "web", now=midnight + DAY // 2)
        self.assertEqual((2, 3), (found["days"], found["hours"]))

    def test_each_resource_is_raised_or_lowered_on_its_own(self):
        self.week()
        found = usage.summary("lab", "web", "web", {"cpu": "300m", "memory": "128Mi"}, now=NOW)["suggest"]
        self.assertEqual(("lower", "raise", True), (found["cpu_change"], found["memory_change"], found["lowers"]))

    def test_a_resource_within_a_tenth_of_its_suggestion_is_kept(self):
        self.week()
        first = usage.summary("lab", "web", "web", now=NOW)["suggest"]
        cpu_near = f"{int(int(first['cpu'][:-1]) * 1.05)}m"
        found = usage.summary("lab", "web", "web", {"cpu": cpu_near, "memory": "128Mi"}, now=NOW)["suggest"]
        self.assertEqual(("keep", "raise", False), (found["cpu_change"], found["memory_change"], found["lowers"]))

    def test_a_cpu_limit_alone_holds_only_the_cpu(self):
        self.week()
        found = usage.summary("lab", "web", "web", {}, {"cpu": "100m"}, now=NOW)["suggest"]
        self.assertEqual(("100m", ["cpu"]), (found["cpu"], found["capped"]))

    def test_three_copies_still_need_a_whole_day(self):
        for i in range(100):
            usage.record([("lab", "web", "web", 100, 400)] * 3, now=NOW - 100 * usage.STEP + i * usage.STEP)
        found = usage.summary("lab", "web", "web", now=NOW)
        self.assertEqual((300, 100), (found["samples"], found["rounds"]))
        self.assertNotIn("suggest", found)

    def test_a_limit_without_a_request_counts_as_the_reservation(self):
        self.week()
        found = usage.summary("lab", "web", "web", {}, {"cpu": "2", "memory": "2Gi"}, now=NOW)["suggest"]
        self.assertEqual((2000, 2048, True), (found["cpu_now_m"], found["memory_now_mi"], found["lowers"]))

    def test_a_reservation_close_to_the_suggestion_is_left_alone(self):
        self.week()
        first = usage.summary("lab", "web", "web", now=NOW)["suggest"]
        near = {"cpu": f"{int(int(first['cpu'][:-1]) * 1.05)}m", "memory": f"{int(int(first['memory'][:-2]) * 0.95)}Mi"}
        self.assertFalse(usage.summary("lab", "web", "web", near, now=NOW)["suggest"]["differs"])

    def test_a_container_never_seen_says_so(self):
        self.assertEqual(0, usage.summary("lab", "web", "web", now=NOW)["samples"])
        self.assertIn("No readings yet", usage.summary("lab", "web", "web", now=NOW)["why"])

    def test_a_week_of_use_suggests_its_usual_use_with_headroom(self):
        self.week()
        found = usage.summary("lab", "web", "web", {"cpu": "50m", "memory": "128Mi"}, now=NOW)
        cpu, mem = int(found["suggest"]["cpu"][:-1]), int(found["suggest"]["memory"][:-2])
        self.assertTrue(145 <= cpu <= 160, cpu)        # 100m x 1.5, within half a bucket
        self.assertTrue(480 <= mem <= 528, mem)        # 400Mi x 1.25, within half a bucket
        self.assertEqual(0, cpu % usage.CPU_STEP_M)
        self.assertEqual(0, mem % usage.MEM_STEP_MI)
        self.assertTrue(found["suggest"]["differs"])
        self.assertEqual(7, found["days"])

    def test_a_nightly_spike_shows_as_the_peak_and_not_as_the_reservation(self):
        self.week(spikes=12)
        found = usage.summary("lab", "web", "web", now=NOW)
        self.assertEqual((800, 800), (found["cpu_max_m"], found["mem_max_mi"]))
        self.assertLess(int(found["suggest"]["cpu"][:-1]), 200)

    def test_a_suggestion_never_passes_the_limit(self):
        self.week()
        found = usage.summary("lab", "web", "web", {"memory": "128Mi"}, {"memory": "448Mi", "cpu": "120m"}, now=NOW)
        self.assertEqual(("120m", "448Mi"), (found["suggest"]["cpu"], found["suggest"]["memory"]))
        self.assertEqual(["cpu", "memory"], found["suggest"]["capped"])

    def test_a_reservation_that_matches_its_use_is_not_offered_again(self):
        self.week()
        first = usage.summary("lab", "web", "web", now=NOW)["suggest"]
        again = usage.summary("lab", "web", "web", {"cpu": first["cpu"], "memory": first["memory"]}, now=NOW)
        self.assertFalse(again["suggest"]["differs"])

    def test_days_older_than_two_weeks_are_forgotten(self):
        usage.record([("lab", "web", "web", 100, 400)], now=NOW - 20 * DAY)
        usage.record([("lab", "old", "old", 100, 400)], now=NOW - 20 * DAY)
        usage.record([("lab", "web", "web", 100, 400)], now=NOW)
        series = json.loads((self.folder / usage.FILE).read_text())["series"]
        self.assertEqual(["lab/web/web"], list(series))
        self.assertEqual(1, len(series["lab/web/web"]["days"]))

    def test_each_container_of_each_running_app_pod_is_one_reading(self):
        pods = [pod("web-5c6b7-a"), pod("web-5c6b7-b"),
                pod("backup-web-1-x", owner=("Job", "backup-web-1"), labels={}),
                pod("web-5c6b7-done", phase="Succeeded"),
                pod("coredns-1", ns="kube-system", owner=("ReplicaSet", "coredns-1"), labels={})]
        metrics = [metric("web-5c6b7-a", web=("250000000n", "512Mi"), sidecar=("5m", "32Mi")),
                   metric("web-5c6b7-b", web=("100m", "1Gi")),
                   metric("backup-web-1-x", backup=("900m", "64Mi")),
                   metric("coredns-1", ns="kube-system", coredns=("3m", "20Mi"))]
        rows = usage.readings(pods, metrics, server.FLOW._flow_owner, server.SYS_NS)
        self.assertEqual([("lab", "web", "web", 250.0, 512.0), ("lab", "web", "sidecar", 5.0, 32.0),
                          ("lab", "web", "web", 100.0, 1024.0)], rows)

    def test_a_round_reads_metrics_and_pods_and_leaves_out_helpers(self):
        listed = {"/apis/metrics.k8s.io/v1beta1/pods": {"items": [metric("web-5c6b7-a", web=("100m", "256Mi")),
                                                                   metric("files-1", files=("500m", "1Gi"))]},
                  "/api/v1/pods": {"items": [pod("web-5c6b7-a"), pod("files-1", labels={"task": "files"})]}}
        usage.sample(lambda path, **_: listed[path], server.FLOW._flow_owner, server.SYS_NS,
                     skip=lambda p: (p["metadata"].get("labels") or {}).get("task"))
        series = json.loads((self.folder / usage.FILE).read_text())["series"]
        self.assertEqual(["lab/web/web"], sorted(series))

    def test_the_edit_dialog_gets_each_containers_use(self):
        self.week(container="app")
        deployment = {"metadata": {"name": "web", "namespace": "lab"},
                      "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "web"}},
                               "template": {"metadata": {"labels": {"app": "web"}},
                                            "spec": {"containers": [{"name": "app", "image": "nginx",
                                                                     "resources": {"requests": {"cpu": "50m"}}}]}}}}
        with mock.patch.object(WORKLOAD_EDIT, "seed_configs", return_value=[]), \
                mock.patch.object(usage.time, "time", return_value=NOW):
            payload = server.WORKLOADS.workload_edit_payload("lab", "web", deployment, hardware_definitions=[], services=[])
        self.assertIn("suggest", payload["containers"][0]["usage"])

    def edit_payload(self, for_app, uid="u1", limits=None, advice="mocked"):
        self.week(container="app")
        deployment = {"metadata": {"name": "web", "namespace": "lab", **({"uid": uid} if uid else {})},
                      "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "web"}},
                               "template": {"metadata": {"labels": {"app": "web"}},
                                            "spec": {"containers": [{"name": "app", "image": "nginx",
                                                                     "resources": {"requests": {"cpu": "50m"},
                                                                                   "limits": {"memory": "512Mi"} if limits is None else limits}}]}}}}
        seen = []

        def mocked(found, limits, kills, tier="", **more):
            seen.append((found, limits, kills, more))
            return {"kills": kills, **more}
        with mock.patch.object(WORKLOAD_EDIT, "seed_configs", return_value=[]), \
                mock.patch.object(usage.time, "time", return_value=NOW), \
                mock.patch("homestead_restarts.for_app", for_app), \
                mock.patch.object(usage, "limit_advice", mocked if advice == "mocked" else usage.limit_advice):
            payload = server.WORKLOADS.workload_edit_payload("lab", "web", deployment, hardware_definitions=[], services=[])
        return payload["containers"][0], seen

    def stop(self, ago=3600, detail="limit 512 MiB", count=1):
        import homestead_restarts as RESTARTS
        return {"at": RESTARTS._iso(NOW - ago), "kind": "restart", "reason": "Ran out of memory", "container": "app",
                "detail": detail, "count": count}

    def test_the_edit_dialog_gets_memory_limit_advice_with_stops_at_this_limit(self):
        records = [self.stop(), self.stop(), self.stop(ago=8 * DAY)]
        calls = []
        container, seen = self.edit_payload(lambda ns, name, kind, uid: calls.append((ns, name, kind, uid)) or {"records": records})
        self.assertEqual([("lab", "web", "Deployment", "u1")], calls)
        found, limits, kills, more = seen[0]
        self.assertEqual(({"memory": "512Mi"}, 2, {"at_least": False, "outside": ""}), (limits, kills, more))
        self.assertIs(container["usage"], found, "the use already worked out, not read twice")
        self.assertEqual({"kills": 2, "at_least": False, "outside": ""}, container["limit_advice"])

    def test_the_whole_advice_is_worked_out_from_the_records_and_the_week(self):
        # A steady 400 MiB under a 512 MiB maximum, stopped twice at it (one record of
        # three restarts): 512 x 1.5 = 768, and the count is a lower bound.
        records = [self.stop(), self.stop(count=3)]
        advice = self.edit_payload(lambda *a: {"records": records}, advice="real")[0]["limit_advice"]
        self.assertEqual({"memory": "768Mi", "memory_mi": 768, "limit_mi": 512, "peak_mi": 400, "kills": 2,
                          "at_least": True, "days": 7}, advice)

    def test_stops_at_a_limit_the_form_does_not_set_are_named(self):
        records = [self.stop(detail="limit 256 MiB"), self.stop(ago=7200, detail="limit 256 MiB")]
        advice = self.edit_payload(lambda *a: {"records": records}, limits={}, advice="real")[0]["limit_advice"]
        self.assertEqual({"kills": 2, "at_least": False, "days": 7, "outside": "256 MiB"}, advice)

    def test_an_unreadable_restart_record_passes_no_count(self):
        import homestead_shared as SHARED

        def broken(*a):
            raise SHARED.Unreadable("restarts.json could not be read")
        self.assertIsNone(self.edit_payload(broken)[0]["limit_advice"]["kills"])

    def test_an_app_without_a_uid_has_no_record_to_read(self):
        def never(*a):
            raise AssertionError("read without a uid")
        self.assertEqual(0, self.edit_payload(never, uid="")[0]["limit_advice"]["kills"])

    # Memory max advice: a higher limit for a container near it or stopped by it.
    def week_found(self, peak, p95=400, rounds=2016):
        return {"rounds": rounds, "hours": rounds * 300 // 3600, "samples": rounds, "mem_p95_mi": p95, "mem_max_mi": peak}

    def advice(self, memory_mi, limit_mi, peak_mi, kills, at_least=False):
        return {"memory": f"{memory_mi}Mi", "memory_mi": memory_mi, "limit_mi": limit_mi, "peak_mi": peak_mi,
                "kills": kills, "at_least": at_least, "days": 7}

    def test_a_peak_near_the_memory_max_suggests_a_higher_one(self):
        # 590 is past 90% of 640; 590 x 1.25 = 737.5, rounded up to 16 MiB.
        self.assertEqual(self.advice(752, 640, 590, 0), usage.limit_advice(self.week_found(590), {"memory": "640Mi"}, 0))

    def test_a_peak_well_under_the_memory_max_gives_no_advice(self):
        self.assertIsNone(usage.limit_advice(self.week_found(500), {"memory": "640Mi"}, 0))

    def test_running_out_of_memory_asks_for_half_as_much_again(self):
        self.assertEqual(self.advice(768, 512, 300, 2, at_least=True),
                         usage.limit_advice(self.week_found(300, p95=250), {"memory": "512Mi"}, 2, at_least=True))

    def test_a_critical_apps_limit_is_never_below_its_suggested_reservation(self):
        # 580 x 1.5 = 870 -> 880, above 590 x 1.25 = 737.5
        self.assertEqual(880, usage.limit_advice(self.week_found(590, p95=580), {"memory": "640Mi"}, 0, tier="critical")["memory_mi"])

    def test_limits_in_gibibytes_and_in_decimal_megabytes(self):
        # 1Gi is 1024 MiB: a 950 MiB peak is near it, 950 x 1.25 = 1187.5 -> 1200.
        self.assertEqual(self.advice(1200, 1024, 950, 0), usage.limit_advice(self.week_found(950), {"memory": "1Gi"}, 0))
        # 500M is 476.8 MiB: one stop asks for 715.3 -> 720.
        self.assertEqual(self.advice(720, 477, 300, 1), usage.limit_advice(self.week_found(300, p95=250), {"memory": "500M"}, 1))

    def test_no_memory_limit_no_advice(self):
        self.assertIsNone(usage.limit_advice(self.week_found(590), {}, 3))
        self.assertIsNone(usage.limit_advice(self.week_found(590), None, 3))

    def test_stops_at_a_limit_set_elsewhere_are_said_without_a_value(self):
        self.assertEqual({"kills": 3, "at_least": True, "days": 7, "outside": "512 MiB"},
                         usage.limit_advice(self.week_found(590), {}, 3, at_least=True, outside="512 MiB"))
        self.assertIsNone(usage.limit_advice(self.week_found(590), {}, 0, outside="512 MiB"))

    def test_stops_with_no_readings_still_ask_for_half_as_much_again(self):
        # No metrics-server, or not sampled yet: the stops need no readings.
        self.assertEqual(self.advice(768, 512, None, 3), usage.limit_advice({"rounds": 0, "hours": 0, "samples": 0}, {"memory": "512Mi"}, 3))
        self.assertIsNone(usage.limit_advice({"rounds": 0, "hours": 0, "samples": 0}, {"memory": "512Mi"}, 0))
        self.assertIsNone(usage.limit_advice({"rounds": 0, "hours": 0, "samples": 0}, {"memory": "512Mi"}, None))

    def test_with_less_than_a_day_a_stop_asks_for_half_as_much_again_and_a_peak_alone_waits(self):
        self.assertEqual(self.advice(768, 512, 300, 1), usage.limit_advice(self.week_found(300, rounds=96), {"memory": "512Mi"}, 1))
        self.assertIsNone(usage.limit_advice(self.week_found(500, rounds=96), {"memory": "512Mi"}, 0))

    def test_an_unread_restart_record_still_gives_advice_from_the_peak(self):
        self.assertIsNone(usage.limit_advice(self.week_found(590), {"memory": "640Mi"}, None)["kills"])
        self.assertIsNone(usage.limit_advice(self.week_found(400), {"memory": "640Mi"}, None))



class LoopTests(unittest.TestCase):
    def run_rounds(self, read, rounds=3):
        beats, now = [], [1000.0]
        keep_bound(self, usage)
        usage.bind("/data", server.KUBE_HELPERS.parse_cpu, server.KUBE_HELPERS.parse_mem, read, server.FLOW._flow_owner, (), lambda: True,
                   lambda *args, **kwargs: beats.append(args))

        class Stop(Exception):
            pass
        ticks = iter(range(rounds))

        def sleep(_):
            now[0] += 30
            if next(ticks, None) is None:
                raise Stop
        with mock.patch.object(usage.time, "time", side_effect=lambda: now[0]), \
                mock.patch.object(usage, "record"), self.assertRaises(Stop):
            usage.run(sleep=sleep)
        return beats

    def test_a_failed_round_waits_a_whole_step_before_the_next(self):
        calls = []

        def read(path, **_):
            calls.append(path)
            raise RuntimeError("API down")
        beats = self.run_rounds(read, rounds=5)
        self.assertEqual(1, len(calls))
        self.assertEqual("usage", beats[0][0])

    def test_a_cluster_without_metrics_server_is_told_so_plainly(self):
        def read(path, **_):
            raise urllib.error.HTTPError(path, 404, "not found", {}, io.BytesIO())
        beats = self.run_rounds(read, rounds=1)
        self.assertIn("metrics-server is not installed", str(beats[0][2]))

if __name__ == "__main__":
    unittest.main()
