"""An app that may stop while its host restarts (homestead.io/host-restart: stop).

Some apps can only run on one host: a recorder with a USB accelerator, a
printer controller. Unmarked, an OS update installs on their host and leaves
the restart to a person. Marked, the update stops the app, restarts the host
and starts it again, and says so: in its review, its job's log and the
Timeline. The mark never covers a VM, a volume's only copy, a volume that
keeps one copy, data kept on the host, a drain blocker or an app that could
move: those stay as they are.

Reads go through the real review (homestead_power.plan) over the shared fake
API server (tests/fakes/kube.py), as tests/test_os_rollout_hosts.py does."""
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import server  # noqa: F401  (binds the modules as the app does)
import homestead_history as HISTORY
import homestead_kube as K
import homestead_lifecycle as LC
import homestead_power as power
import homestead_power_hold as HOLD
import homestead_power_jobs as POWER_JOBS
import homestead_routes as ROUTER
from rebind import keep_bound
import test_os_rollout_hosts as HOSTS

MARK = "homestead.io/host-restart"
_PICK = []


def setUpModule():
    # The account store and change authors a write here reads are put back
    # as they were (tests/bound_restore.py CACHES).
    import homestead_auth as _AUTH
    import homestead_changes as _CHANGES
    unittest.enterModuleContext(mock.patch.dict(_AUTH._store_cache, {"at": 0, "data": None}))
    unittest.enterModuleContext(mock.patch.dict(_CHANGES._known, {}, clear=True))
    # As test_os_rollout_hosts: no host is picked as a canary here.
    import homestead_os_canary as _CANARY
    _PICK.append(_CANARY.pick)
    _CANARY.pick = lambda names, own: None


def tearDownModule():
    import homestead_os_canary as _CANARY
    _CANARY.pick = _PICK.pop()


def deployment(ns, name, marked=False, labels=None):
    return {"apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"namespace": ns, "name": name, "labels": labels or {},
                         "annotations": {MARK: marked if isinstance(marked, str) else "stop"} if marked else {}},
            "spec": {"replicas": 1, "selector": {"matchLabels": {"app": name}},
                     "template": {"metadata": {"labels": {"app": name}},
                                  "spec": {"containers": [{"name": name, "image": "example.com/app:1"}]}}}}


def statefulset(ns, name, marked=False):
    return {"apiVersion": "apps/v1", "kind": "StatefulSet",
            "metadata": {"namespace": ns, "name": name, "annotations": {MARK: "stop"} if marked else {}},
            "spec": {"replicas": 1, "selector": {"matchLabels": {"app": name}},
                     "template": {"metadata": {"labels": {"app": name}}, "spec": {"containers": []}}}}


def replicaset(ns, name):
    return {"apiVersion": "apps/v1", "kind": "ReplicaSet",
            "metadata": {"namespace": ns, "name": f"{name}-5d8f",
                         "ownerReferences": [{"kind": "Deployment", "name": name, "controller": True}]}}


def app_pod(ns, name, node="node-a", kind="ReplicaSet", copy="x1"):
    owner = f"{name}-5d8f" if kind == "ReplicaSet" else name
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"namespace": ns, "name": f"{name}-5d8f-{copy}", "labels": {"app": name},
                         "ownerReferences": [{"kind": kind, "name": owner, "controller": True}]},
            "spec": {"nodeName": node, "containers": [{"name": name, "image": "example.com/app:1"}]},
            "status": {"phase": "Running"}}


def vmi(ns, name, node="node-a"):
    return {"apiVersion": "kubevirt.io/v1", "kind": "VirtualMachineInstance",
            "metadata": {"namespace": ns, "name": name,
                         "ownerReferences": [{"kind": "VirtualMachine", "name": name, "controller": True}]},
            "status": {"nodeName": node, "phase": "Running",
                       "conditions": [{"type": "LiveMigratable", "status": "False", "message": "a host device"}]}}


class OneHostApps(HOSTS.FakeCluster):
    """node-a runs apps the impact check says can run nowhere else (or, for
    one test, on node-b too). What would be sent is kept whole."""
    def setUp(self):
        super().setUp()
        self.place = {"workloads": [], "stranded": []}
        power.bind(K.kget, lambda node: self.place,
                   lambda: {"members": ["node-a", "node-b", "node-c"], "can_lose": 1}, lambda: True)
        self.plans = []

        def send(plan, *args, **kwargs):
            self.plans.append(plan)
            self.sent.append(plan["node"])
            return {"operation": {"id": f"op-{plan['node']}"}}
        patcher = mock.patch.object(POWER_JOBS, "send_reviewed_power", side_effect=send)
        patcher.start()
        self.addCleanup(patcher.stop)

    def app(self, ns, name, marked=False, elsewhere=(), labels=None):
        self.add(deployment(ns, name, marked, labels), replicaset(ns, name), app_pod(ns, name))
        row = {"ns": ns, "name": name, "eligible": list(elsewhere), "stranded": not elsewhere}
        self.place["workloads"].append(row)
        if not elsewhere:
            self.place["stranded"].append(row)

    def stateful_app(self, ns, name, marked=False):
        self.add(statefulset(ns, name, marked), app_pod(ns, name, kind="StatefulSet"))


class UnattendedTests(OneHostApps):
    def test_a_marked_app_with_no_other_host_lets_an_os_update_restart_its_host(self):
        self.app("home", "recorder", marked=True)
        self.assertEqual("op-node-a", POWER_JOBS.rollout_reboot("node-a"))
        self.assertEqual(["node-a"], self.sent)
        self.assertEqual({"Deployment/home/recorder": "wait"}, self.plans[0]["choices"], "it stops and waits for the host")

    def test_an_unmarked_one_still_waits_for_a_person(self):
        self.app("home", "recorder")
        with self.assertRaises(ValueError) as refused:
            POWER_JOBS.rollout_reboot("node-a")
        self.assertIn("home/recorder", str(refused.exception))
        self.assertIn("would-wait", [r["kind"] for r in refused.exception.reasons])
        self.assertEqual([], self.sent)

    def test_one_unmarked_app_keeps_the_host_waiting_and_only_it_is_named(self):
        self.app("home", "recorder", marked=True)
        self.app("printing", "printer")
        with self.assertRaises(ValueError) as refused:
            POWER_JOBS.rollout_reboot("node-a")
        named = [n for r in refused.exception.reasons for n in r.get("names") or []]
        self.assertIn("printing/printer", named)
        self.assertNotIn("home/recorder", named, "the marked one is not what holds the host")
        self.assertEqual([], self.sent)

    def test_a_marked_statefulset_is_not_held_back_by_its_mark(self):
        # The review lets a StatefulSet move whenever another host is Ready
        # (homestead_power_hold.candidates), so the mark changes nothing for it.
        self.stateful_app("home", "panel", marked=True)
        self.assertEqual("op-node-a", POWER_JOBS.rollout_reboot("node-a"))
        self.assertEqual({"StatefulSet/home/panel": "move"}, self.plans[0]["choices"])

    def test_stop_in_any_case_counts(self):
        self.app("home", "recorder", marked="Stop")
        self.assertEqual("op-node-a", POWER_JOBS.rollout_reboot("node-a"))

    def test_a_marked_app_with_a_copy_on_another_host_still_refuses(self):
        # Waiting stops every copy, so it is offered only when all are here.
        self.app("home", "recorder", marked=True)
        self.add(app_pod("home", "recorder", node="node-b", copy="x2"))
        with self.assertRaises(ValueError) as refused:
            POWER_JOBS.rollout_reboot("node-a")
        self.assertIn("home/recorder", [n for r in refused.exception.reasons if r["kind"] == "stranded" for n in r["names"]])
        self.assertEqual([], self.sent)

    def test_a_refused_check_still_says_which_apps_would_stop(self):
        self.app("home", "recorder", marked=True)
        self.add(vmi("vms", "win"))
        text, _, reasons = POWER_JOBS.rollout_check("node-a")
        self.assertIn("Running VMs", text)
        self.assertNotIn("home/recorder", text, "not a reason")
        self.assertEqual("will-stop", reasons[-1]["kind"])
        self.assertEqual(["home/recorder"], reasons[-1]["names"])

    def test_a_marked_app_that_can_move_still_moves(self):
        self.app("home", "web", marked=True, elsewhere=["node-b"])
        self.assertEqual("op-node-a", POWER_JOBS.rollout_reboot("node-a"))
        self.assertEqual({"Deployment/home/web": "move"}, self.plans[0]["choices"])
        self.assertEqual(("", False, []), POWER_JOBS.rollout_check("node-a"), "nothing is said to stop")

    def test_a_vm_on_the_host_still_refuses_it(self):
        self.app("home", "recorder", marked=True)
        self.add(vmi("vms", "win"))
        with self.assertRaises(ValueError) as refused:
            POWER_JOBS.rollout_reboot("node-a")
        self.assertIn("vms", [r["kind"] for r in refused.exception.reasons])
        self.assertEqual([], self.sent)

    def test_a_drain_blocker_still_refuses_it(self):
        self.app("home", "recorder", marked=True)
        self.add(*HOSTS.stuck_pod_on_node_a())
        with self.assertRaises(ValueError):
            POWER_JOBS.rollout_reboot("node-a")
        self.assertEqual([], self.sent)

    def test_a_volume_that_keeps_one_copy_still_refuses_it(self):
        self.app("home", "recorder", marked=True)
        one = {"claim": "home/recorder-data", "risk": "single-copy", "copies_wanted": 1, "healthy_elsewhere": 1,
               "healthy_here": False}
        plan = {**power.plan("node-a", "reboot"), "requires_data_ack": True, "maintenance": {}, "volumes": [one]}
        with mock.patch.object(POWER_JOBS.POWER, "plan", return_value=plan):
            text, _, reasons = POWER_JOBS.rollout_check("node-a", True, True)
        self.assertEqual("a volume keeps only one copy: home/recorder-data", text)
        self.assertEqual(["one-copy-wanted", "will-stop"], [r["kind"] for r in reasons], "named, and still refused")

    def test_a_volume_s_only_copy_still_refuses_it(self):
        self.app("home", "recorder", marked=True)
        only = {"claim": "home/recorder-data", "risk": "unavailable", "copies_wanted": 2, "healthy_elsewhere": 0,
                "last_copy_here": True, "healthy_here": True}
        plan = {**power.plan("node-a", "reboot"), "requires_data_ack": True, "maintenance": {}, "volumes": [only]}
        with mock.patch.object(POWER_JOBS.POWER, "plan", return_value=plan):
            with self.assertRaises(ValueError):
                POWER_JOBS.rollout_reboot("node-a", allow_one_copy=True, allow_host_data=True)
        self.assertEqual([], self.sent)

    def test_the_check_says_which_apps_will_stop(self):
        self.app("home", "recorder", marked=True)
        self.app("home", "panel", marked=True)
        text, may_clear, reasons = POWER_JOBS.rollout_check("node-a")
        self.assertEqual(("", False), (text, may_clear), "nothing refuses it")
        self.assertEqual(["will-stop"], [r["kind"] for r in reasons])
        self.assertEqual(["home/panel", "home/recorder"], sorted(reasons[0]["names"]))
        self.assertEqual("These apps stop while the host restarts: home/panel, home/recorder.", reasons[0]["text"])


class ManualReviewTests(OneHostApps):
    def item(self, plan, name):
        return next(i for i in plan["hold"] if i["name"] == name)

    def test_a_marked_app_is_set_to_stop_and_wait_and_says_why(self):
        self.app("home", "recorder", marked=True)
        self.app("printing", "printer")
        plan = power.plan("node-a", "reboot")
        marked, unmarked = self.item(plan, "recorder"), self.item(plan, "printer")
        self.assertEqual(("wait", True), (marked["default"], marked.get("marked")))
        self.assertFalse(unmarked.get("marked"))

    def test_a_marked_app_that_can_move_is_not_marked_here(self):
        self.app("home", "web", marked=True, elsewhere=["node-b"])
        item = self.item(power.plan("node-a", "reboot"), "web")
        self.assertEqual("move", item["default"])
        self.assertFalse(item.get("marked"), "the mark covers only an app with nowhere else to run")

    def test_a_statefulset_s_mark_is_read_from_the_list_the_review_has(self):
        # With no other Ready host a StatefulSet can only wait. Its list items
        # carry no kind, and the review asks for no StatefulSet on its own.
        self.add(HOSTS.host("node-b", ready=False), HOSTS.host("node-c", ready=False))
        self.stateful_app("home", "panel", marked=True)
        before = len(self.kube.reads)
        item = self.item(power.plan("node-a", "reboot"), "panel")
        self.assertEqual((["wait"], True), (item["options"], item.get("marked")))
        self.assertEqual([], [p for p, _ in self.kube.reads[before:] if "/statefulsets/" in p])

    def test_marking_an_app_changes_the_review(self):
        self.app("home", "recorder")
        before = power.plan("node-a", "reboot")["review_token"]
        self.kube.add(deployment("home", "recorder", marked=True))
        self.assertNotEqual(before, power.plan("node-a", "reboot")["review_token"])


class JobLogTests(OneHostApps):
    def test_the_job_names_the_apps_it_stops(self):
        self.app("home", "recorder", marked=True)
        POWER_JOBS.rollout_reboot("node-a")
        plan, said = self.plans[0], []
        keep_bound(self, HOLD)
        HOLD.bind(K.kget, K.ksend)

        def progress(phase, percent, message, **details):
            said.append(message)
            if message.startswith("Waiting for them to stop"):
                self.kube.discard("/api/v1/namespaces/home/pods/recorder-5d8f-x1")
        with mock.patch.object(POWER_JOBS, "_held_by", return_value=[]):
            self.assertTrue(POWER_JOBS.hold_for_power("op-node-a", plan, progress))
        self.assertIn("home/recorder", said[0])
        self.assertEqual(0, self.kube.object("/apis/apps/v1/namespaces/home/deployments/recorder")["spec"]["replicas"])

    def test_the_restart_s_maintenance_record_names_the_apps_it_stops(self):
        self.app("home", "recorder", marked=True)
        POWER_JOBS.rollout_reboot("node-a")
        opened = []

        def node_power(node, action, reviewed, progress=None, **kwargs):
            progress("sending", 15, "Sending the restart")
            return {}
        with mock.patch.object(POWER_JOBS.NODE_ACTIONS, "node_power", node_power), \
                mock.patch.object(POWER_JOBS.OPS, "record_phase", return_value={}), \
                mock.patch.object(HISTORY, "maintenance_open", side_effect=lambda *a, **k: opened.append((a, k))):
            POWER_JOBS._run_power_job("op-node-a", self.plans[0])
        self.assertEqual([(("node-a", "OS update", "op-node-a"), {"apps": ["home/recorder"]})], opened)

    def test_the_maintenance_record_keeps_the_apps_stopped(self):
        with tempfile.TemporaryDirectory() as data, mock.patch.object(HISTORY, "DATA_DIR", data):
            HISTORY.maintenance_open("node-a", "OS update", "op-1", now=1000, apps=["home/recorder", "home/panel"])
            events = HISTORY.maintenance_since(0, now=2000)
        self.assertEqual(["home/recorder", "home/panel"], events[0]["stopped"])


class SwitchTests(unittest.TestCase):
    """The app's page writes and clears the same annotation; an app Flux or
    Argo CD applies is set in git, as the update-mode switch says."""
    FLUX = {"kustomize.toolkit.fluxcd.io/name": "apps", "kustomize.toolkit.fluxcd.io/namespace": "flux-system"}

    def setUp(self):
        from fakes.kube import Kube
        self.kube = Kube(deployment("home", "recorder"), deployment("home", "synced", labels=self.FLUX))
        self.kube.__enter__()
        self.addCleanup(self.kube.__exit__, None, None, None)
        for name, value in (("kget", K.kget), ("ksend", K.ksend)):
            patcher = mock.patch.object(LC, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def post(self, **body):
        import homestead_host_restart as HOST_RESTART
        self.assertIn("homestead_host_restart", ROUTER.MODULES)
        route = HOST_RESTART.ROUTES[("POST", "/api/workloads/host-restart")]
        self.assertEqual("admin", route[0], "as Restart host and the OS update settings")
        return route[1](types.SimpleNamespace(body=body, query={}, path="/api/workloads/host-restart"))

    def annotations(self, name):
        return self.kube.object(f"/apis/apps/v1/namespaces/home/deployments/{name}")["metadata"].get("annotations") or {}

    def test_turning_it_on_writes_the_annotation_and_off_removes_it(self):
        answer = self.post(ns="home", name="recorder", stop=True)
        self.assertEqual("stop", self.annotations("recorder").get(MARK))
        self.assertTrue(answer["stop"])
        self.post(ns="home", name="recorder", stop=False)
        self.assertNotIn(MARK, self.annotations("recorder"))

    def test_the_write_is_fenced_on_what_was_read(self):
        self.post(ns="home", name="recorder", stop=True)
        patch = [w for w in self.kube.writes if w[0] == "PATCH"][-1]
        self.assertIn("resourceVersion", patch[2]["metadata"])

    def test_an_app_flux_applies_is_set_in_git(self):
        with self.assertRaises(ValueError) as refused:
            self.post(ns="home", name="synced", stop=True)
        self.assertIn("git", str(refused.exception))
        self.assertIn(MARK, str(refused.exception))
        self.assertNotIn(MARK, self.annotations("synced"))
        self.post(ns="home", name="synced", stop=False)   # turning it off, as update-mode allows

    def test_homestead_itself_is_never_marked(self):
        import homestead_workloads as WORKLOADS
        with mock.patch.object(WORKLOADS, "is_self", lambda ns, name: name == "recorder"):
            with self.assertRaises(ValueError):
                self.post(ns="home", name="recorder", stop=True)
        self.assertNotIn(MARK, self.annotations("recorder"))


class AppListTests(unittest.TestCase):
    def setUp(self):
        import homestead_priority as PRIORITY
        # As test_balance_preference: Edit's priority ladder is not left for other modules.
        self.enterContext(mock.patch.dict(PRIORITY._LADDER, at=0.0, value=None))

    def test_the_app_list_says_whether_it_is_marked_and_the_case_does_not_matter(self):
        from fakes.kube import Kube
        with Kube(deployment("lab", "recorder", marked=True), deployment("lab", "panel", marked="Stop"),
                  deployment("lab", "printer", marked="no"), deployment("lab", "web")):
            rows = {row["name"]: row["host_restart"] for row in server.WORKLOADS.get_workloads()}
        self.assertEqual({"recorder": "stop", "panel": "stop", "printer": "", "web": ""}, rows)


class PreviewTests(HOSTS.Runs):
    def test_the_os_update_review_lists_the_apps_that_will_stop(self):
        part = {"kind": "will-stop", "text": "These apps stop while the host restarts: home/recorder.", "count": 1,
                "names": ["home/recorder"], "clears": ""}
        with mock.patch.object(HOSTS.ROLLOUT, "restart_check", return_value=("", False, [part])):
            answer = HOSTS.ROLLOUT.preview(["node-a"])
            token = answer["review_token"]
        row = answer["hosts"][0]
        self.assertEqual(["home/recorder"], row["will_stop"])
        self.assertEqual([], row["restart_reasons"], "it is no reason to wait")
        self.assertEqual("", row["restart_refusal"])
        with mock.patch.object(HOSTS.ROLLOUT, "restart_check", return_value=("", False, [])):
            self.assertNotEqual(token, HOSTS.ROLLOUT.preview(["node-a"])["review_token"], "what stops is agreed to")


class OneCopyAskTests(OneHostApps, HOSTS.Runs):
    """A host held only by the one-copy question that also runs a marked app:
    a person who allows the restart agrees to stopping the app too."""
    def test_the_review_names_the_app_and_its_token_covers_it(self):
        self.app("home", "recorder", marked=True)
        plan = {**power.plan("node-a", "reboot"), "requires_data_ack": True, "maintenance": {},
                "volumes": [HOSTS.two_copies("home/uploads")]}
        real = HOSTS.ROLLOUT.restart_check
        with mock.patch.object(POWER_JOBS.POWER, "plan", return_value=plan):
            answer = HOSTS.ROLLOUT.preview(["node-a"])
            unnamed = mock.patch.object(HOSTS.ROLLOUT, "restart_check", lambda *a: (lambda t, c, r: (
                t, c, [x for x in r if x["kind"] != "will-stop"]))(*real(*a)))
            with unnamed:
                without = HOSTS.ROLLOUT.preview(["node-a"])
        row = answer["hosts"][0]
        self.assertTrue(row["one_copy_ask"], "still only the one-copy question")
        self.assertEqual(["one-copy-left"], [r["kind"] for r in row["restart_reasons"]])
        self.assertEqual(["home/recorder"], row["will_stop"])
        self.assertNotEqual(without["review_token"], answer["review_token"], "what stops is agreed to")


class KernelMoveTests(unittest.TestCase):
    def test_a_kernel_move_takes_the_apps_that_stop_as_no_reason(self):
        import homestead_move_kernel as MOVE_KERNEL
        ask = {"kind": "one-copy-left", "text": "1 volume would have one healthy copy left.", "count": 1,
               "names": ["home/uploads"], "clears": "", "remaining": {"pvc-1": "home/uploads"}}
        stop = {"kind": "will-stop", "text": "These apps stop while the host restarts: home/recorder.", "count": 1,
                "names": ["home/recorder"], "clears": ""}
        with mock.patch.object(HOSTS.ROLLOUT, "restart_check", return_value=("one copy left", False, [ask, stop])):
            blocked, remaining = MOVE_KERNEL.preflight([{"part": "kernel", "node": "node-a"}])
        self.assertEqual(([], {"node-a": {"pvc-1": "home/uploads"}}), (blocked, remaining))


if __name__ == "__main__":
    unittest.main()
