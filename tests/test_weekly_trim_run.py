"""Homestead's weekly trim (#591): every attached Longhorn volume with a
filesystem, trimmed by Homestead once a week as a job that says what it
trimmed and what it skipped."""
import calendar
import json
import os
import socket
import sys
import tempfile
import unittest
import urllib.error
from operator import itemgetter
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_kube as K
import homestead_longhorn as LH
import homestead_longhorn_jobs as LH_JOBS
import homestead_operations as OPS
import homestead_weekly_trim as WT
from fakes.kube import Kube
from rebind import keep_bound

VOLS = f"{LH.API}/namespaces/{LH.LHNS}/volumes"
JOBS = f"{LH.API}/namespaces/{LH.LHNS}/recurringjobs"
MANAGED = {"homestead.io/managed": "true"}
PVS = "/api/v1/persistentvolumes"
DETACHED = ValueError("Longhorn refused the trim: Action [trimFilesystem] not available on [&{pvc-c volume map[]")


def vol(name, state, pvc=None, robustness="healthy"):
    return {"apiVersion": "longhorn.io/v1beta2", "kind": "Volume",
            "metadata": {"namespace": LH.LHNS, "name": name, "labels": {}},
            "status": {"state": state, "robustness": robustness,
                       "kubernetesStatus": {"pvName": name, "pvcName": pvc or f"data-{name}", "namespace": "apps"}}}


SAT = calendar.timegm((2026, 10, 24, 4, 0, 0))


class PlanTests(unittest.TestCase):
    def test_the_slot_is_saturday_0400_utc(self):
        self.assertEqual(SAT, WT.last_slot(SAT))
        self.assertEqual(SAT, WT.last_slot(SAT + 3 * 86400))
        self.assertEqual(SAT - 7 * 86400, WT.last_slot(SAT - 1))

    def test_due_once_per_slot_and_not_when_off(self):
        self.assertTrue(WT.due({}, SAT + 60))
        self.assertFalse(WT.due({"last": {"slot": SAT}}, SAT + 60))
        self.assertFalse(WT.due({"enabled": False}, SAT + 60))
        self.assertTrue(WT.due({"last": {"slot": SAT - 7 * 86400}}, SAT + 2 * 86400), "a missed slot runs once, late")
        self.assertFalse(WT.due({"tried": SAT}, SAT + 600), "a run that could not finish is not retried every tick")

    def test_plan_trims_attached_filesystem_volumes_and_skips_the_rest(self):
        vols = [vol("pvc-c", "attached"), vol("pvc-b", "detached"), vol("pvc-a", "attached"), vol("pvc-d", "attaching")]
        got = WT.plan(vols, {"pvc-a": "Filesystem", "pvc-c": "Block"})
        self.assertEqual(["pvc-a"], got["trim"])
        self.assertEqual([("pvc-b", "apps/data-pvc-b", "detached"), ("pvc-c", "apps/data-pvc-c", "no filesystem (VM disk)"),
                          ("pvc-d", "apps/data-pvc-d", "attaching")],
                         [(s["volume"], s["pvc"], s["why"]) for s in got["skipped"]])

    def test_a_volume_left_out_or_short_of_a_copy_is_skipped_with_why(self):
        # Seen on a real cluster: a 500 GiB recordings volume lost a copy
        # minutes into the weekly trim, and the rebuild took a day.
        vols = [vol("pvc-a", "attached"), vol("pvc-r", "attached"), vol("pvc-d", "attached", robustness="degraded"),
                vol("pvc-f", "attached", robustness="faulted"), vol("pvc-o", "detached")]
        got = WT.plan(vols, {}, left_out={"pvc-r", "pvc-o"})
        self.assertEqual(["pvc-a"], got["trim"])
        self.assertEqual({"pvc-r": "left out", "pvc-o": "left out", "pvc-d": "degraded: a copy is missing or rebuilding",
                          "pvc-f": "faulted"}, {s["volume"]: s["why"] for s in got["skipped"]})

    def test_a_volume_with_no_claim_counts_as_a_filesystem(self):
        bare = {"metadata": {"name": "pvc-e"}, "status": {"state": "attached"}}
        self.assertEqual({"trim": ["pvc-e"], "skipped": []}, WT.plan([bare], {}))

    def test_classify_reads_longhorns_answer(self):
        self.assertEqual(("trimmed", ""), WT.classify(None))
        self.assertEqual(("skipped", "detached"), WT.classify(ValueError(
            "Longhorn refused the trim: Action [trimFilesystem] not available on [&{pvc-x volume map[]")))
        self.assertEqual(("skipped", "no filesystem (VM disk)"), WT.classify(ValueError(
            "Longhorn refused the trim: unable to trim filesystem for volume pvc-x: filesystem trim is not supported "
            "on PVC demo-os in namespace demo with Block VolumeMode")))
        self.assertEqual("unconfirmed", WT.classify(urllib.error.URLError(socket.timeout("timed out")))[0])
        self.assertEqual("unconfirmed", WT.classify(TimeoutError("timed out"))[0])
        self.assertEqual(("failed", "Longhorn refused the trim: no space left"),
                         WT.classify(ValueError("Longhorn refused the trim: no space left")))
        self.assertEqual(300, len(WT.classify(ValueError("x" * 400))[1]))

    def test_a_volume_deleted_mid_run_is_skipped(self):
        try:
            try:
                raise urllib.error.HTTPError("/volumes/pvc-x", 404, "Not Found", {}, None)
            except urllib.error.HTTPError as error:
                raise ValueError("Longhorn refused the trim: not found") from error
        except ValueError as wrapped:
            self.assertEqual(("skipped", "deleted"), WT.classify(wrapped))


def api_down(*_):
    raise OSError("api down")


class Cluster:
    """Longhorn's volumes and the PVs on the shared fake API (tests/fakes/kube.py),
    and the backend's answer to each trim: an exception per volume, or None.
    The backend is Longhorn's own HTTP API, not Kubernetes', so it stays a
    stand-in. The fake starts when a test uses the cluster."""
    def __init__(self, volumes=(), modes=None, answers=None, unreadable=False):
        self.volumes, self.modes, self.answers = list(volumes), dict(modes or {}), dict(answers or {})
        self.unreadable, self.trimmed = unreadable, []

    def start(self, test):
        pvs = [{"apiVersion": "v1", "kind": "PersistentVolume", "metadata": {"name": n}, "spec": {"volumeMode": m}}
               for n, m in self.modes.items()]
        self.kube = test.enterContext(Kube(*self.volumes, *pvs))
        if self.unreadable:
            self.kube.react("GET", VOLS, api_down)

    def backend(self, method, path, body=None):
        self.trimmed.append((method, path, body))
        name = path.split("/")[2].split("?")[0]
        if self.answers.get(name):
            raise self.answers[name]
        return {}


class StateCase(unittest.TestCase):
    """A data folder of its own for weekly-trim.json."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        keep_bound(self, WT)
        WT.bind(self.dir.name)
        self.checkpoints = []

    def use(self, cluster):
        """Start the cluster's fake API and bind Longhorn's module to it."""
        cluster.start(self)
        self.addCleanup(LH.bind, *(getattr(LH, name, None) for name in (
            "kget", "ksend", "_cache", "DEFAULT_NS")))
        LH.bind(K.kget, K.ksend, {})
        return cluster

    def state(self):
        try:
            with open(os.path.join(self.dir.name, WT.STATE), encoding="utf-8") as handle:
                return json.load(handle)
        except FileNotFoundError:
            return {}

    def save(self, state):
        with open(os.path.join(self.dir.name, WT.STATE), "w", encoding="utf-8") as handle:
            json.dump(state, handle)


class JobTests(StateCase):
    def run_job(self, cluster, ref=None):
        """Step the job to its end, as the job store would; returns the last answer."""
        self.use(cluster)
        item = {"id": "j1", "ref": dict(ref or {"phase": "plan", "why": "weekly", "slot": SAT})}
        with mock.patch.object(LH_JOBS, "_backend", cluster.backend):
            for _ in range(50):
                status, progress, message = WT.resolve(item, lambda i: self.checkpoints.append(json.loads(json.dumps(i))))
                if status != "running":
                    return status, progress, message
        self.fail("the job never ended")

    def test_a_run_trims_attached_skips_detached_and_says_so(self):
        lh = Cluster([vol("pvc-a", "attached"), vol("pvc-b", "detached"), vol("pvc-c", "attached")])
        self.assertEqual(("succeeded", 100, "Trimmed 2 volumes, skipped 1 (1 detached). Skipped: apps/data-pvc-b"),
                         self.run_job(lh))
        self.assertEqual([("POST", "/volumes/pvc-a?action=trimFilesystem", {}),
                          ("POST", "/volumes/pvc-c?action=trimFilesystem", {})], lh.trimmed)
        last = self.state()["last"]
        self.assertEqual((SAT, ["pvc-a", "pvc-c"], [], []), (last["slot"], last["trimmed"], last["failed"], last["unconfirmed"]))
        self.assertEqual([{"volume": "pvc-b", "pvc": "apps/data-pvc-b", "why": "detached"}], last["skipped"])
        self.assertTrue(self.checkpoints, "each step is checkpointed")

    def test_a_run_leaves_out_what_an_admin_left_out(self):
        self.save({"left_out": {"pvc-c": {"pvc": "apps/data-pvc-c", "by": "admin", "at": SAT}}})
        lh = Cluster([vol("pvc-a", "attached"), vol("pvc-c", "attached")])
        self.assertEqual(("succeeded", 100, "Trimmed 1 volume, skipped 1 (1 left out). Skipped: apps/data-pvc-c"),
                         self.run_job(lh))
        self.assertEqual([("POST", "/volumes/pvc-a?action=trimFilesystem", {})], lh.trimmed)

    def test_a_volume_that_detaches_mid_run_counts_as_skipped(self):
        lh = Cluster([vol("pvc-a", "attached"), vol("pvc-c", "attached")], answers={"pvc-c": DETACHED})
        status, _, message = self.run_job(lh)
        self.assertEqual("succeeded", status)
        self.assertEqual("Trimmed 1 volume, skipped 1 (1 detached). Skipped: apps/data-pvc-c", message)
        self.assertEqual([{"volume": "pvc-c", "pvc": "apps/data-pvc-c", "why": "detached"}], self.state()["last"]["skipped"])

    def test_a_failure_on_an_attached_volume_fails_the_run_and_names_it(self):
        lh = Cluster([vol("pvc-a", "attached"), vol("pvc-b", "detached"), vol("pvc-c", "attached")],
                     answers={"pvc-c": ValueError("Longhorn refused the trim: engine is not running")})
        status, _, message = self.run_job(lh)
        self.assertEqual("failed", status)
        self.assertEqual("Trimmed 1 volume, skipped 1 (1 detached). Failed: apps/data-pvc-c: Longhorn refused the trim: "
                         "engine is not running. Skipped: apps/data-pvc-b", message)
        failed = self.state()["last"]["failed"]
        self.assertEqual([("pvc-c", "apps/data-pvc-c", "Longhorn refused the trim: engine is not running")],
                         [(f["volume"], f["pvc"], f["message"]) for f in failed])

    def test_block_volumes_are_skipped_not_failed(self):
        lh = Cluster([vol("pvc-a", "attached"), vol("pvc-v", "attached")], modes={"pvc-a": "Filesystem", "pvc-v": "Block"})
        self.assertEqual(("succeeded", 100, "Trimmed 1 volume, skipped 1 (1 VM disk). Skipped: apps/data-pvc-v"), self.run_job(lh))
        self.assertEqual(["/volumes/pvc-a?action=trimFilesystem"], [path for _, path, _ in lh.trimmed])

    def test_a_timeout_is_unconfirmed_not_failed(self):
        lh = Cluster([vol("pvc-a", "attached")], answers={"pvc-a": urllib.error.URLError(socket.timeout("timed out"))})
        status, _, message = self.run_job(lh)
        self.assertEqual("succeeded", status)
        self.assertEqual("Trimmed 0 volumes, skipped 0. Not confirmed: apps/data-pvc-a (Longhorn did not answer within 60 s)",
                         message)
        self.assertEqual(["pvc-a"], [u["volume"] for u in self.state()["last"]["unconfirmed"]])

    def test_unreadable_volumes_fail_the_run_and_keep_the_last_result(self):
        before = {"enabled": True, "last": {"slot": SAT - 7 * 86400, "trimmed": ["pvc-a"], "skipped": [],
                                            "unconfirmed": [], "failed": []}}
        self.save(before)
        lh = Cluster(unreadable=True)
        status, _, message = self.run_job(lh)
        self.assertEqual("failed", status)
        self.assertEqual("Longhorn's volumes could not be read: api down", message)
        self.assertEqual(before, self.state())
        self.assertEqual([], lh.trimmed)

    def test_a_resumed_run_carries_on_from_its_checkpoint(self):
        lh = Cluster([vol("pvc-a", "attached"), vol("pvc-c", "attached")])
        ref = {"phase": "trim", "why": "weekly", "slot": SAT, "todo": ["pvc-c"],
               "done": [{"volume": "pvc-a", "outcome": "trimmed", "why": ""}],
               "skipped": [], "pvcs": {"pvc-a": "apps/data-pvc-a", "pvc-c": "apps/data-pvc-c"}}
        self.assertEqual(("succeeded", 100, "Trimmed 2 volumes, skipped 0"), self.run_job(lh, ref))
        self.assertEqual(["/volumes/pvc-c?action=trimFilesystem"], [path for _, path, _ in lh.trimmed])

    def test_the_result_keeps_the_rest_of_the_state(self):
        self.save({"created": True, "groups": ["default"], "enabled": True, "retired": True})
        self.run_job(Cluster([vol("pvc-a", "attached")]))
        state = self.state()
        self.assertEqual((True, ["default"], True, True), (state["created"], state["groups"], state["enabled"], state["retired"]))

    def test_progress_names_the_volume_being_trimmed(self):
        lh = Cluster([vol("pvc-a", "attached"), vol("pvc-c", "attached")])
        self.use(lh)
        item = {"id": "j1", "ref": {"phase": "plan", "why": "weekly", "slot": SAT}}
        with mock.patch.object(LH_JOBS, "_backend", lh.backend):
            first = WT.resolve(item, lambda i: None)
            second = WT.resolve(item, lambda i: None)
        self.assertEqual("running", first[0])
        self.assertEqual(("running", "Trimmed apps/data-pvc-a (1 of 2)"), (second[0], second[2]))

    def test_start_is_one_job_at_a_time_and_records_the_try(self):
        with mock.patch.object(OPS, "start", return_value={"id": "j1"}) as start, \
                mock.patch.object(WT.time, "time", return_value=SAT + 60):
            self.assertEqual({"id": "j1"}, WT.start("weekly"))
        args, kwargs = start.call_args
        self.assertEqual((WT.KIND, "Weekly trim"), args[:2])
        self.assertEqual({"phase": "plan", "why": "weekly", "slot": SAT}, args[4])
        self.assertEqual((WT.KIND,), kwargs["unless"])
        self.assertEqual(SAT, self.state()["tried"])

    def test_register_resolves_its_kind_with_the_stores_checkpoint(self):
        from types import SimpleNamespace
        ops = SimpleNamespace(RESOLVERS={}, checkpoint=object())
        WT.register(ops)
        with mock.patch.object(WT, "resolve") as resolve:
            ops.RESOLVERS[WT.KIND]({"id": "j1"})
        resolve.assert_called_once_with({"id": "j1"}, ops.checkpoint)


def shared_vol(name, state="attached", node="node-a", **kw):
    """A ReadWriteMany volume, which Longhorn trims through its share-manager."""
    return {**vol(name, state, **kw), "spec": {"accessMode": "rwx"},
            "status": {**vol(name, state, **kw)["status"], "currentNodeID": node}}


class SharedJobTests(StateCase):
    """A shared volume is trimmed on its host, a section at a time, because
    Longhorn stops a shared volume's trim after one minute (seen weekly on a
    500 GB share on hard disks: "context deadline exceeded")."""
    run_job = JobTests.run_job

    def host(self, *answers):
        """The host runner, answering each run in turn with a script's last line."""
        runs, replies = [], list(answers)

        def run(node, script, timeout=None):
            runs.append((node, script))
            return replies.pop(0) + "\n", ""
        self.enterContext(mock.patch.object(WT.SHARED_TRIM.HOSTRUN, "run", run))
        return runs

    def test_a_shared_volume_is_trimmed_on_its_host_over_several_steps(self):
        runs = self.host(f"AT {4 << 30} {12 << 30} 10", f"AT {8 << 30} {12 << 30} 20", "DONE 30")
        lh = Cluster([vol("pvc-a", "attached"), shared_vol("pvc-s")])
        self.assertEqual(("succeeded", 100, "Trimmed 2 volumes, skipped 0"), self.run_job(lh))
        self.assertEqual(["/volumes/pvc-a?action=trimFilesystem"], [path for _, path, _ in lh.trimmed],
                         "Longhorn is not asked to trim the shared volume")
        self.assertEqual(["node-a"] * 3, [node for node, _ in runs])
        self.assertEqual(["FROM=0;", f"FROM={4 << 30};", f"FROM={8 << 30};"],
                         [script.split()[1] for _, script in runs], "each step carries on where the last stopped")
        self.assertEqual(["pvc-a", "pvc-s"], self.state()["last"]["trimmed"])
        self.assertNotIn("at", self.checkpoints[-1]["ref"])

    def test_progress_says_how_far_the_shared_volume_has_got(self):
        self.host(f"AT {5 << 30} {10 << 30} 0")
        lh = self.use(Cluster([shared_vol("pvc-s")]))
        item = {"id": "j1", "ref": {"phase": "plan", "why": "weekly", "slot": SAT}}
        WT.resolve(item, lambda i: None)
        self.assertEqual(("running", "Trimming apps/data-pvc-s on its host, 50% done (1 of 1)"),
                         itemgetter(0, 2)(WT.resolve(item, lambda i: None)))
        self.assertEqual(["pvc-s"], item["ref"]["todo"])
        self.assertEqual([], lh.trimmed)

    def test_a_shared_volume_that_fails_on_its_host_fails_the_run(self):
        self.host("NOMOUNT")
        status, _, message = self.run_job(Cluster([shared_vol("pvc-s")]))
        self.assertEqual("failed", status)
        self.assertEqual("Trimmed 0 volumes, skipped 0. Failed: apps/data-pvc-s: its share-manager on node-a has no "
                         "mount of it, so it could not be trimmed", message)

    def test_a_shared_volume_that_detached_mid_run_is_skipped(self):
        runs = self.host()
        lh = Cluster([shared_vol("pvc-s", "detached")])
        ref = {"phase": "trim", "why": "weekly", "slot": SAT, "todo": ["pvc-s"], "done": [], "skipped": [],
               "pvcs": {"pvc-s": "apps/data-pvc-s"}, "shared": ["pvc-s"], "at": {"offset": 4 << 30}}
        self.assertEqual(("succeeded", 100, "Trimmed 0 volumes, skipped 1 (1 detached). Skipped: apps/data-pvc-s"),
                         self.run_job(lh, ref))
        self.assertEqual([], runs)

    def test_trim_now_on_a_shared_volume_clears_only_its_failure(self):
        self.host("DONE 30")
        week = {"slot": SAT, "at": SAT + 60, "why": "weekly", "trimmed": ["pvc-a"], "skipped": [], "unconfirmed": [],
                "failed": [{"volume": "pvc-s", "pvc": "apps/data-pvc-s", "message": "Longhorn could not trim it: it timed out"},
                           {"volume": "pvc-b", "pvc": "apps/data-pvc-b", "message": "engine is not running"}]}
        self.save({"enabled": True, "tried": SAT, "left_out": {"pvc-s": {"pvc": "apps/data-pvc-s"}}, "last": week})
        lh = Cluster([vol("pvc-a", "attached"), shared_vol("pvc-s", robustness="degraded")])
        self.assertEqual(("succeeded", 100, "Trimmed apps/data-pvc-s"),
                         self.run_job(lh, {"phase": "plan", "why": "Trim now", "only": ["pvc-s"]}))
        self.assertEqual([], lh.trimmed, "only the one volume, and not through Longhorn")
        last = self.state()["last"]
        self.assertEqual((SAT, ["pvc-a", "pvc-s"], ["pvc-b"]),
                         (last["slot"], last["trimmed"], [f["volume"] for f in last["failed"]]))
        self.assertEqual(SAT, self.state()["tried"])

    def test_trim_now_that_fails_replaces_that_volumes_failure(self):
        self.host("FAIL 1 fstrim: no space")
        self.save({"last": {"slot": SAT, "trimmed": [], "skipped": [], "unconfirmed": [],
                            "failed": [{"volume": "pvc-s", "pvc": "apps/data-pvc-s", "message": "old"}]}})
        status, _, message = self.run_job(Cluster([shared_vol("pvc-s")]), {"phase": "plan", "why": "Trim now", "only": ["pvc-s"]})
        self.assertEqual(("failed", "apps/data-pvc-s was not trimmed: fstrim on node-a said: fstrim: no space"), (status, message))
        self.assertEqual(["fstrim on node-a said: fstrim: no space"], [f["message"] for f in self.state()["last"]["failed"]])

    def test_trim_now_on_a_shared_volume_starts_the_job_for_it(self):
        lh = self.use(Cluster([shared_vol("pvc-s"), vol("pvc-a", "attached")]))
        with mock.patch.object(OPS, "start", return_value={"id": "j9"}) as start, \
                mock.patch.object(WT, "_running", return_value=False), \
                mock.patch.object(LH_JOBS, "_backend", lh.backend):
            answer = LH_JOBS.trim_volume("pvc-s")
        self.assertEqual({"id": "j9"}, answer["operation"])
        self.assertIn("apps/data-pvc-s is being trimmed on its host", answer["detail"])
        args, kwargs = start.call_args
        self.assertEqual((WT.KIND, "Trim apps/data-pvc-s"), args[:2])
        self.assertEqual({"phase": "plan", "why": "Trim now", "only": ["pvc-s"]}, args[4])
        self.assertEqual((WT.KIND,), kwargs["unless"])
        self.assertEqual([], lh.trimmed)
        self.assertEqual({}, self.state(), "it does not count as the week's run")

    def test_trim_now_waits_for_a_weekly_run(self):
        with mock.patch.object(WT, "_running", return_value=True), self.assertRaises(ValueError) as caught:
            WT.start_one("pvc-s", "apps/data-pvc-s")
        self.assertIn("A weekly trim is running now, and it trims this volume too.", str(caught.exception))


def recurring(name, task="filesystem-trim", cron=LH_JOBS.TRIM_CRON, groups=("default", "media"), labels=MANAGED):
    return {"apiVersion": "longhorn.io/v1beta2", "kind": "RecurringJob",
            "metadata": {"namespace": LH.LHNS, "name": name, "labels": dict(labels)},
            "spec": {"name": name, "task": task, "cron": cron, "groups": list(groups)}}


class Jobs:
    """Longhorn's RecurringJobs on the shared fake API (tests/fakes/kube.py).
    delete says how the trim job's removal goes wrong: an HTTP code, or "lost"
    for Longhorn deleting it while the answer never comes back."""
    def __init__(self, jobs=(), unreadable=False, delete=None):
        self.jobs, self.unreadable, self.delete = list(jobs), unreadable, delete

    def start(self, test):
        self.kube = test.enterContext(Kube(*self.jobs))
        if self.unreadable:
            self.kube.react("GET", JOBS, api_down)
        path = f"{JOBS}/{LH_JOBS.TRIM_JOB}"
        if isinstance(self.delete, int):
            self.kube.fail(path, self.delete, method="DELETE")
        elif self.delete == "lost":
            gone = []

            def lost(method, target, body):
                if gone:
                    return None
                gone.append(target)
                self.kube(method, target, body)       # Longhorn deleted it ...
                raise TimeoutError("timed out")       # ... the answer never came back
            self.kube.react("DELETE", path, lost)

    @property
    def sent(self):
        return [(method, path) for method, path, _, _ in self.kube.writes]


class TickTests(StateCase):
    NOW = SAT + 600

    def tick(self, lh, operations=(), now=None):
        self.use(lh)
        with mock.patch.object(WT, "start", return_value={"id": "j1"}) as start:
            said = WT.tick(now or self.NOW, list(operations))
        return said, start

    def test_an_untouched_homestead_trim_job_is_replaced_by_the_weekly_run(self):
        self.save({"created": True, "groups": ["default", "media"]})
        lh = Jobs([recurring(LH_JOBS.TRIM_JOB, groups=("media", "default"))])
        said, start = self.tick(lh)
        self.assertIn(("DELETE", f"{JOBS}/{LH_JOBS.TRIM_JOB}"), lh.sent)
        state = self.state()
        self.assertEqual((True, True), (state["enabled"], state["retired"]))
        self.assertIn("removed", said)
        start.assert_not_called()       # the first run is the next Saturday's
        self.assertEqual(SAT, state["tried"])

    def test_one_made_before_groups_were_recorded_is_replaced_too(self):
        self.save({"created": True})
        lh = Jobs([recurring(LH_JOBS.TRIM_JOB)])
        self.tick(lh)
        self.assertIn(("DELETE", f"{JOBS}/{LH_JOBS.TRIM_JOB}"), lh.sent)

    def test_a_trim_job_someone_changed_is_left_theirs(self):
        for changed in (recurring(LH_JOBS.TRIM_JOB, cron="0 2 * * 0"),
                        recurring(LH_JOBS.TRIM_JOB, groups=("default",)),
                        recurring(LH_JOBS.TRIM_JOB, labels={})):
            with self.subTest(changed=changed):
                self.save({"created": True, "groups": ["default", "media"]})
                lh = Jobs([changed])
                said, start = self.tick(lh)
                self.assertEqual([], lh.sent)
                state = self.state()
                self.assertEqual((False, True), (state["enabled"], state["retired"]))
                start.assert_not_called()
        self.save({"created": True, "groups": None})          # someone chose its groups before
        lh = Jobs([recurring(LH_JOBS.TRIM_JOB)])
        self.tick(lh)
        self.assertEqual(([], False), (lh.sent, self.state()["enabled"]))

    def test_one_someone_deleted_stays_off(self):
        self.save({"created": True, "groups": ["default"]})
        said, start = self.tick(Jobs([]))
        self.assertEqual((False, True), (self.state()["enabled"], self.state()["retired"]))
        start.assert_not_called()

    def test_a_new_install_runs_it_from_the_next_saturday(self):
        wednesday = SAT + 4 * 86400
        said, start = self.tick(Jobs([]), now=wednesday)
        self.assertEqual((True, True), (self.state()["enabled"], self.state()["retired"]))
        start.assert_not_called()       # no trim of every volume on the day of an update
        said, start = self.tick(Jobs([]), now=SAT + WT.WEEK + 60)
        start.assert_called_once_with("weekly")

    def test_a_crash_after_the_delete_still_counts_it_as_removed(self):
        self.save({"created": True, "groups": ["default", "media"]})
        lh = Jobs([recurring(LH_JOBS.TRIM_JOB)], delete="lost")     # Longhorn deleted it; the answer never came back
        said, start = self.tick(lh)
        self.assertTrue(said.startswith("weekly trim not checked"), said)
        said, start = self.tick(Jobs([]))
        state = self.state()
        self.assertEqual((True, True), (state["enabled"], state["retired"]))

    def test_a_job_already_gone_when_deleted_counts_as_removed(self):
        self.save({"created": True, "groups": ["default", "media"]})
        lh = Jobs([recurring(LH_JOBS.TRIM_JOB)], delete=404)
        said, start = self.tick(lh)
        self.assertEqual((True, True), (self.state()["enabled"], self.state()["retired"]))

    def test_an_error_while_acting_is_reported_not_raised(self):
        self.save({"created": True, "groups": ["default", "media"]})
        lh = Jobs([recurring(LH_JOBS.TRIM_JOB)], delete=403)
        said, start = self.tick(lh)
        self.assertTrue(said.startswith("weekly trim not checked: "), said)
        self.save({"retired": True, "enabled": True})
        self.use(Jobs([]))
        with mock.patch.object(WT, "start", side_effect=ValueError("Weekly trim is running")):
            self.assertEqual("weekly trim not checked: Weekly trim is running", WT.tick(self.NOW, []))

    def test_their_own_trim_of_default_keeps_ours_off(self):
        lh = Jobs([recurring("weekly-trim", cron="0 3 * * 0", labels={})])
        said, start = self.tick(lh)
        start.assert_not_called()
        self.assertEqual([], lh.sent)
        # Their trim of other groups only does not.
        said, start = self.tick(Jobs([recurring("media-trim", groups=("media",), labels={})]), now=SAT + WT.WEEK + 60)
        start.assert_called_once_with("weekly")

    def test_due_starts_one_run(self):
        self.save({"retired": True, "enabled": True, "last": {"slot": SAT - 7 * 86400}})
        said, start = self.tick(Jobs([]))
        start.assert_called_once_with("weekly")
        self.assertEqual("weekly trim started", said)
        self.save({"retired": True, "enabled": True, "last": {"slot": SAT}})
        said, start = self.tick(Jobs([]))
        start.assert_not_called()
        self.assertEqual("", said)

    def test_only_one_weekly_trim_runs_at_a_time(self):
        self.save({"retired": True, "enabled": True})
        for status in ("queued", "running"):
            said, start = self.tick(Jobs([]), [{"kind": WT.KIND, "status": status}])
            start.assert_not_called()
        said, start = self.tick(Jobs([]), [{"kind": WT.KIND, "status": "failed"}])
        start.assert_called_once_with("weekly")

    def test_nothing_is_done_when_the_jobs_cannot_be_read(self):
        self.save({"created": True, "groups": ["default"]})
        lh = Jobs(unreadable=True)
        said, start = self.tick(lh)
        self.assertEqual("weekly trim not checked: api down", said)
        self.assertEqual([], lh.sent)
        start.assert_not_called()
        self.assertEqual({"created": True, "groups": ["default"]}, self.state())


class SharedStateTests(TickTests):
    """#1734: the leader's tick saves only what it changed, under the store's
    lock, so an admin's change made meanwhile on any copy is kept."""

    def test_a_volume_left_out_while_the_tick_retires_the_old_job_stays_left_out(self):
        self.save({"created": True, "groups": ["default"]})
        lh = Jobs([recurring(LH_JOBS.TRIM_JOB, groups=("default",))])
        real = WT._retire

        def retire_while_an_admin_saves(jobs, state):
            answer = real(jobs, state)
            saved = self.state()       # another copy's request, between the tick's read and its write
            saved["left_out"] = {"pvc-a": {"pvc": "lab/media", "by": "admin", "at": 1}}
            self.save(saved)
            return answer

        with mock.patch.object(WT, "_retire", retire_while_an_admin_saves):
            self.tick(lh)
        state = self.state()
        self.assertEqual(["pvc-a"], list(state.get("left_out") or {}))
        self.assertTrue(state["retired"])

    def test_the_store_is_changed_under_its_shared_lock(self):
        held = []
        real = WT.SHARED.write_json

        def write(path, value, **kwargs):
            held.append(WT._LOCK._depth > 0)
            return real(path, value, **kwargs)

        with mock.patch.object(WT.SHARED, "write_json", write):
            WT._update(lambda state: state.update(enabled=False))
        self.assertEqual([True], held)


class LockTests(unittest.TestCase):
    def test_a_trim_step_runs_outside_the_job_stores_lock(self):
        # A step waits up to 60 s for Longhorn; under the store's lock every
        # start, cancel and save would wait with it.
        self.assertIn(WT.KIND, OPS.OUTSIDE_LOCK)


class RouteTests(StateCase):
    def view(self, operations=(), jobs=()):
        self.use(Jobs(jobs))
        with mock.patch.object(OPS, "snapshot", return_value=list(operations)), \
                mock.patch.object(WT.time, "time", return_value=SAT + 3 * 86400):
            return WT.view()

    def test_view_reports_the_last_result_and_the_next_slot(self):
        last = {"slot": SAT, "at": SAT + 120, "trimmed": ["pvc-a", "pvc-c"], "unconfirmed": [], "failed": [],
                "skipped": [{"volume": "pvc-b", "pvc": "apps/data-pvc-b", "why": "detached"}]}
        self.save({"enabled": True, "retired": True, "last": last})
        self.assertEqual({"enabled": True, "next": "2026-10-31T04:00:00Z", "last": last, "running": False, "theirs": "",
                          "weekday": 5, "hour": 4, "left_out": []},
                         self.view())
        self.assertTrue(self.view([{"kind": WT.KIND, "status": "running"}])["running"])
        self.assertEqual("weekly-trim", self.view(jobs=[recurring("weekly-trim", labels={})])["theirs"])
        self.save({"enabled": False})
        self.assertEqual({"enabled": False, "next": "", "last": None, "running": False, "theirs": "",
                          "weekday": 5, "hour": 4, "left_out": []}, self.view())

    def test_run_now_refuses_a_second_run(self):
        with mock.patch.object(OPS, "snapshot", return_value=[{"kind": WT.KIND, "status": "queued"}]), \
                self.assertRaisesRegex(ValueError, "already running"):
            WT.run_now()
        with mock.patch.object(OPS, "snapshot", return_value=[]), \
                mock.patch.object(WT, "start", return_value={"id": "j1"}) as start:
            self.assertEqual({"ok": True, "operation": {"id": "j1"}}, WT.run_now())
        start.assert_called_once_with("Run now")

    def test_settings_take_only_true_or_false(self):
        for bad in ("yes", 1, None):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "enabled must be true or false"):
                WT.switch(bad)
        self.save({"retired": True, "enabled": True, "last": {"slot": SAT}})
        self.assertEqual(False, WT.switch(False)["enabled"])
        self.assertEqual({"retired": True, "enabled": False, "last": {"slot": SAT}}, self.state())
        self.assertIn("Saturday", WT.switch(True)["detail"])

    def test_a_volume_is_left_out_and_put_back(self):
        self.save({"retired": True, "enabled": True, "last": {"slot": SAT, "failed": [
            {"volume": "pvc-r", "pvc": "apps/data-pvc-r", "message": "cannot find volume"}]}})
        self.use(Cluster([vol("pvc-r", "attached")]))
        self.assertEqual(1, len(WT.issues(self.state())), "its failed trim is raised")
        with mock.patch.object(WT.time, "time", return_value=SAT + 60):
            out = WT.leave_out({"volume": "pvc-r", "left_out": True}, "admin")
        self.assertIn("apps/data-pvc-r is left out of the weekly trim", out["detail"])
        self.assertEqual({"pvc-r": {"pvc": "apps/data-pvc-r", "by": "admin", "at": SAT + 60}}, self.state()["left_out"])
        self.assertEqual([], WT.issues(self.state()), "left out since: no longer a fault")
        self.assertEqual([{"volume": "pvc-r", "pvc": "apps/data-pvc-r"}], self.view()["left_out"])
        self.assertTrue(self.state()["enabled"], "the rest of the state is kept")
        WT.leave_out({"volume": "pvc-r", "left_out": False}, "admin")
        self.assertEqual({}, self.state()["left_out"])

    def test_leaving_out_refuses_bad_input_and_a_volume_longhorn_does_not_have(self):
        self.use(Cluster([vol("pvc-r", "attached")]))
        for body, why in (({}, "volume is required"), ({"volume": "pvc-r", "left_out": "yes"}, "true or false"),
                          ({"volume": "../x", "left_out": True}, "not a valid Kubernetes name"),
                          ({"volume": "pvc-gone", "left_out": True}, "Longhorn has no volume pvc-gone")):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, why):
                WT.leave_out(body)
        self.assertEqual({}, self.state())

    def test_a_volume_left_out_is_not_in_the_schedule(self):
        self.save({"left_out": {"pvc-r": {}}})
        self.use(Cluster([]))
        rows = [{"name": "pvc-a", "state": "attached"}, {"name": "pvc-r", "state": "attached"}]
        self.assertEqual(["pvc-a"], WT.schedule(rows, [])["volumes"])

    def test_its_routes_and_who_may_use_them(self):
        self.assertEqual({("GET", "/api/weekly-trim"): "viewer", ("POST", "/api/weekly-trim/run"): "operator",
                          ("POST", "/api/weekly-trim/settings"): "admin", ("POST", "/api/weekly-trim/leave-out"): "admin"},
                         {key: role for key, (role, _) in WT.ROUTES.items()})


if __name__ == "__main__":
    unittest.main()
