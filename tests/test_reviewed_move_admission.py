"""The private managed-move dispatcher can spend only the next durable, exact approval."""
import copy
import threading
import time
import unittest
import urllib.error
from unittest.mock import patch

from test_combinations import C, entry
import homestead_addons as ADDONS
import homestead_combination_move as MOVE
import homestead_components as COMPONENTS
import homestead_helm as HELM
import test_combination_health as fixtures


class ReviewedAdmissionTests(unittest.TestCase):
    def stub(self, obj, name, **kwargs):
        return self.enterContext(patch.object(obj, name, **kwargs))

    def setup_route(self, first="cdi"):
        distro_version = "v1.31.5+k3s1"
        initial = {"k3s": distro_version, "cdi": "v1.65.0", "multus": "v4.3.117"}
        if first == "longhorn":
            initial[first] = "v1.8.0"
        target = {"k3s": "v1.31.6+k3s1", "cdi": "v1.66.0", "longhorn": "v1.9.0"}[first]
        row = entry(initial)
        revision = {"kernel_package_version": "7.0.0-44.44"}
        self.source = {key: row[key] for key in ("parts", "host", "topology", "homestead")} | revision
        self.mid = self.source | {"parts": initial | {first: target}}
        self.final = self.source | {"parts": self.mid["parts"] | {"multus": "v4.3.118"}}
        dest = entry(self.final["parts"]) | revision
        self.doc = {C.STATIC: [dest]}
        self.steps = [{"part": first, "from": initial[first], "to": target, "combination": None, "spec": self.mid},
                      {"part": "multus", "from": initial["multus"], "to": self.final["parts"]["multus"],
                       "combination": dest["id"], "spec": self.final}]
        plan = {"source": self.source, "steps": self.steps, "target_id": dest["id"],
                "target_pin": copy.deepcopy(dest), "untested": True}
        self.ref = {"plan": plan, "idx": 0, "checksum": MOVE._digest(plan), "deadline": time.time() + 3600,
                    "stage": "dispatching", "platform_part": MOVE.KIND, "approved": True, "accept_untested": True}
        self.jobs = [{"kind": MOVE.KIND, "id": "parent", "ref": self.ref, "status": "running"}]
        self.row = {"id": COMPONENTS.PARTS.REGISTRY[first].row, "name": first, "validation_part": first,
                    "how": "suc" if first == "k3s" else "helmchart", "installed": initial[first]}
        self.live = {"installed_combination": {"spec": copy.deepcopy(self.source)},
                     "distribution": "k3s", "components": [self.row]}
        self.stub(COMPONENTS.VALIDATED, "POLICY_LOCK", new=threading.RLock())
        self.stub(COMPONENTS.OPS, "dispatch_guard", return_value=threading.RLock())
        self.stub(COMPONENTS.OPS, "stored", return_value=self.jobs)
        self.settings = self.stub(COMPONENTS.VALIDATED, "settings", return_value=COMPONENTS.VALIDATED.POLICIES["validated"])
        self.stub(COMPONENTS.VALIDATED, "combination_catalog", return_value=self.doc)
        self.report = self.stub(COMPONENTS, "report", return_value=self.live)
        self.chart = self.stub(COMPONENTS, "_helmchart", return_value=None)
        self.releases = self.stub(COMPONENTS, "releases", return_value=([target], ""))
        self.finding = self.stub(COMPONENTS.UPGRADE_CHECK, "check", return_value={"verdict": "unchecked"})
        self.events = []
        def start(kind, title, resource, href, ref, message, unless):
            self.events.append(("reserved", kind, ref))
            self.jobs.append({"kind": kind, "id": "child", "status": "queued", "ref": ref})
            return {"id": "child"}
        self.stub(COMPONENTS.OPS, "start", side_effect=start)
        def submit(found, result):
            self.events.append(("submitted", result["to"]))
            return result
        self.submit = self.stub(COMPONENTS, "_submit_upgrade", side_effect=submit)

    def test_only_the_persisted_step_is_dispatched_once(self):
        self.setup_route()
        result = COMPONENTS.dispatch_reviewed_step("parent")
        self.assertEqual(["reserved", "submitted"], [e[0] for e in self.events])
        self.assertEqual(("parent", 0), (self.events[0][2]["move_id"], self.events[0][2]["move_step"]))
        self.assertEqual(("child", "v1.66.0"), (result["operation"]["id"], result["to"]))
        self.finding.assert_called_once_with("cdi", "v1.65.0", "v1.66.0", {(1, 31)},
                                             {"cluster": "v1.31.5+k3s1", "cdi": "v1.65.0", "multus": "v4.3.117"})
        self.report.assert_called_once_with(force=True, live=True)
        with self.assertRaises(ValueError):
            COMPONENTS.dispatch_reviewed_step("parent")
        self.assertEqual(2, len(self.events))

    def test_network_chart_identity_from_the_installer_is_rechecked_on_every_helm_retry(self):
        self.stub(ADDONS, "_helmcharts", return_value={})
        self.stub(ADDONS, "preemption_hold")
        install = self.stub(ADDONS, "ksend")
        charts = self.stub(HELM, "helmcharts")
        self.stub(HELM, "_earlier_job", return_value={})
        read = self.stub(HELM, "kget")
        write = self.stub(HELM, "ksend")
        for part, repo, chart_name in (("multus", ADDONS.RKE2_CHARTS, "rke2-multus"),
                                       ("kube-vip", ADDONS.KUBE_VIP_REPO, "kube-vip")):
            ADDONS._post_chart(part, {"repo": repo, "chart": chart_name, "targetNamespace": ADDONS.CONTROLLER_NS,
                                      "version": "1.2.1"})
            chart = install.call_args.args[-1]
            chart["metadata"].update(uid=part + "-uid", generation=3)
            identity = HELM.managed_network_identity(part, chart)
            for change in ("replacement", "owner", "generation", "source"):
                with self.subTest(part=part, change=change):
                    charts.return_value = [copy.deepcopy(chart)]
                    changed = copy.deepcopy(chart)
                    if change == "replacement":
                        changed["metadata"]["uid"] += "-new"
                    elif change == "generation":
                        changed["metadata"]["generation"] += 1
                    elif change == "owner":
                        changed["metadata"]["ownerReferences"] = [{"uid": "external-operator"}]
                    else:
                        changed["spec"]["repo"] = "https://example.org/other-charts"
                    read.return_value = changed
                    write.reset_mock()
                    write.side_effect = urllib.error.HTTPError("https://kubernetes.invalid", 409, "Conflict", {}, None)
                    with self.assertRaisesRegex(ValueError, "changed|managed|nothing was written"):
                        HELM.upgrade({"namespace": ADDONS.CONTROLLER_NS, "name": part,
                                      "version": "1.2.2", "reviewed_chart": identity}, reviewed_platform=True)
                    self.assertEqual(1, write.call_count, "the first PUT conflicted and the changed chart received no PUT")

    def test_catalogue_health_ownership_inventory_and_consent_each_fail_closed(self):
        def add_withdrawal():
            withdrawn = entry(self.mid["parts"]) | {"withdrawn": True}
            self.doc[C.STATIC].append(withdrawn)
        def change_plan():
            self.mid["parts"]["multus"] = "v4.3.118"
            self.ref["checksum"] = MOVE._digest(self.ref["plan"])
        def bad_intermediate():
            self.doc[COMPONENTS.PARTS.section("multus")] = {"multus": [{"version": "v4.3.117", "status": "bad"}]}
        changes = {
            "unsigned consent": lambda: self.ref.update(accept_untested=False),
            "unapproved": lambda: self.ref.update(approved=False),
            "expired": lambda: self.ref.update(deadline=time.time() - 1),
            "catalogue destination withdrawn": lambda: self.doc[C.STATIC][0].update(withdrawn=True),
            "destination evidence replaced": lambda: self.doc[C.STATIC][0].update(tested="2026-12-11"),
            "withdrawn exact intermediate": add_withdrawal, "known-bad unrelated part": bad_intermediate,
            "new package revision": lambda: self.live["installed_combination"]["spec"].update(kernel_package_version="7.0.0-44.45"),
            "other component drift": lambda: self.live["installed_combination"]["spec"]["parts"].update(multus="v4.3.119"),
            "two components in one reviewed step": change_plan,
            "externally managed": lambda: self.row.update(how="manual"),
            "new job": lambda: self.jobs.append({"kind": "platform-upgrade", "id": "other", "status": "queued", "ref": {}}),
            "release gone": lambda: setattr(self.releases, "return_value", ([], "")),
            "stale upstream answer": lambda: setattr(self.releases, "return_value", (["v1.66.0"], "timed out")),
            "compatibility blocker": lambda: setattr(self.finding, "return_value", {"verdict": "blocked"}),
            "policy changed": lambda: setattr(self.settings, "return_value", COMPONENTS.VALIDATED.POLICIES["custom"]),
        }
        for name, change in changes.items():
            with self.subTest(name=name):
                self.setup_route()
                change()
                with self.assertRaises(ValueError):
                    COMPONENTS.dispatch_reviewed_step("parent")
                self.assertFalse(self.events)
                self.doCleanups()

    def test_normal_upgrade_cannot_spend_even_an_active_approval_via_request_options(self):
        self.setup_route()
        self.row.update(next="", versions_note="No tested resulting set matches this cluster.")
        with self.assertRaisesRegex(ValueError, "No tested"):
            COMPONENTS.upgrade("cdi", "v1.66.0", {"move_id": "parent", "accept_untested": True},
                               reserve=COMPONENTS._reserve_upgrade)
        self.assertFalse(self.events)

    def test_expiry_during_the_upstream_read_cannot_leave_a_child_or_write(self):
        self.setup_route()
        def releases(_part):
            self.ref.update(deadline=time.time() - 1)
            return ["v1.66.0"], ""
        self.releases.side_effect = releases
        with self.assertRaisesRegex(ValueError, "no longer authorizes"):
            COMPONENTS.dispatch_reviewed_step("parent")
        self.assertFalse(self.events)

    def test_longhorn_cannot_infer_its_review_or_backup_confirmation(self):
        for options in ({}, {"v2_mode": "live"}):
            with self.subTest(options=options):
                self.setup_route("longhorn")
                self.steps[0]["options"] = options
                self.ref["checksum"] = MOVE._digest(self.ref["plan"])
                with self.assertRaisesRegex(ValueError, "Longhorn upgrade mode"):
                    COMPONENTS.dispatch_reviewed_step("parent")
                self.assertFalse(self.events)
                self.doCleanups()

    def prepare_hosts(self, phase="host-check"):
        self.setup_route("k3s")
        self.ref["stage"] = "waiting"
        self.api = fixtures.cluster()
        self.nodes = self.api["/api/v1/nodes"]
        for node in self.nodes:
            node["metadata"]["labels"]["kubernetes.io/hostname"] = "dns-" + node["metadata"]["name"]
            node["status"]["nodeInfo"] = {"kubeletVersion": self.steps[0]["from"]}
        self.ref["plan"]["health"] = fixtures.observe(self.api)
        self.ref["checksum"] = MOVE._digest(self.ref["plan"])
        self.child = {"id": "child", "kind": "platform-upgrade", "status": "running",
                      "ref": {"component": "cluster", "to": self.steps[0]["to"], "from": self.steps[0]["from"],
                              "phase": phase, "move_id": "parent", "move_step": 0}}
        self.jobs.append(self.child)
        self.plans = {}
        def read(path):
            if path.startswith(COMPONENTS.PLANS + "/"):
                return copy.deepcopy(self.plans.get(path))
            return {"items": self.api[path]}
        def send(method, path, body):
            name = body["metadata"]["name"]
            key = COMPONENTS.PLANS + "/" + name
            self.assertEqual(method, "PUT" if key in self.plans else "POST")
            self.plans[key] = copy.deepcopy(body)
        self.stub(COMPONENTS, "kget", side_effect=read)
        self.send = self.stub(COMPONENTS, "ksend", side_effect=send)
        self.stub(COMPONENTS, "platform", return_value={"distribution": "k3s"})
        self.chart.return_value = {"metadata": {"labels": {COMPONENTS.NAMES.key("managed"): "true"}}}
        self.stub(COMPONENTS, "_controller_ready", return_value=True)
        self.work = self.stub(COMPONENTS, "_upgrade_work", return_value={})
        self.stub(COMPONENTS, "_failed_upgrade_job", return_value=("", []))
        self.stub(COMPONENTS, "_end", side_effect=lambda item, outcome: outcome)
        self.stub(COMPONENTS.OPS, "checkpoint")
        self.stub(COMPONENTS.LIVE_COMBINATION, "host_reader")
        self.inventory = self.stub(COMPONENTS.LIVE_COMBINATION, "current", return_value=self.source)
        self.stub(MOVE, "_health", side_effect=lambda spec, baseline: fixtures.observe(self.api, baseline=baseline))

    def test_delayed_plans_need_the_same_unexpired_approval_and_fresh_health_at_write(self):
        for change in ("cancel", "health", "drift", "ok"):
            with self.subTest(change=change):
                self.prepare_hosts("controller")
                write = self.stub(COMPONENTS, "_write_plans")
                self.stub(COMPONENTS, "node_versions", return_value={})
                self.stub(COMPONENTS, "_newest_upgrade_pod", return_value=0)
                health = self.stub(MOVE, "recheck_current")
                if change == "cancel":
                    health.side_effect = lambda _ref: self.jobs[0].update(cancel_request={"by": "admin"})
                elif change == "health":
                    health.side_effect = ValueError("Volume unavailable")
                elif change == "drift":
                    self.live["installed_combination"]["spec"]["parts"]["multus"] = "v4.3.119"
                state = COMPONENTS.status(self.child)[0]
                if change == "ok":
                    self.assertEqual("running", state)
                    health.assert_called_once_with(self.ref)
                    write.assert_called_once_with(self.steps[0]["to"], reviewed=True, operation="child", controller_identity=None,
                                                  host=self.child["ref"]["host_order"][0])
                else:
                    self.assertEqual("failed", state)
                    write.assert_not_called()
                self.doCleanups()

    def test_delayed_plans_refuse_an_external_or_unmarked_upgrade_controller(self):
        for labels in ({}, {"kustomize.toolkit.fluxcd.io/name": "platform", "homestead.io/managed": "true"}):
            with self.subTest(labels=labels):
                self.setup_route("k3s")
                self.chart.return_value = {"metadata": {"name": COMPONENTS.SUC_CHART, "labels": labels}}
                with self.assertRaisesRegex(ValueError, "who manages it"):
                    COMPONENTS.dispatch_reviewed_step("parent")
                self.assertFalse(self.events)
                self.doCleanups()

    def test_reviewed_controller_does_not_replace_a_plan_taken_over_by_another_manager(self):
        owned = {"labels": {"homestead.io/managed": "true"}}
        self.stub(COMPONENTS, "_helmchart", return_value={"metadata": owned})
        self.stub(COMPONENTS, "platform", return_value={"distribution": "k3s"})
        self.stub(COMPONENTS, "kget", side_effect=[None, {"metadata": owned | {"ownerReferences": [{"uid": "other"}]}}])
        write = self.stub(COMPONENTS, "ksend")
        with self.assertRaisesRegex(ValueError, "not owned"):
            COMPONENTS._write_plans("v1.31.6+k3s1", reviewed=True)
        write.assert_not_called()

    def test_replaced_controller_gets_no_further_hosts_after_recovery(self):
        self.prepare_hosts()
        self.stub(MOVE, "recheck_current")
        meta = self.chart.return_value["metadata"]
        meta.update(name=COMPONENTS.SUC_CHART, namespace=COMPONENTS.HELM_NS, uid="original", generation=1)
        self.ref["controller_identity"] = ["original", 1]
        self.assertEqual("running", COMPONENTS.status(self.child)[0])
        self.nodes[0]["status"]["nodeInfo"]["kubeletVersion"] = self.steps[0]["to"]
        meta["uid"] = "replacement"
        state, _, message = COMPONENTS.status(self.child)
        self.assertEqual("failed", state)
        self.assertIn("controller changed", message)
        self.assertEqual(1, self.send.call_count)

    def test_controller_only_receives_the_next_host_after_recovery(self):
        self.prepare_hosts()
        self.stub(MOVE, "recheck_current")
        def tick():
            return COMPONENTS.status(self.child)
        for index, node in enumerate(self.nodes):
            self.assertEqual("running", tick()[0])
            self.assertEqual(index + 1, self.send.call_count)
            self.assertEqual(1, len(self.plans))
            body = next(iter(self.plans.values()))
            self.assertEqual({"kubernetes.io/hostname": f"dns-host-{index}"}, body["spec"]["nodeSelector"]["matchLabels"])
            self.assertEqual("homestead-server", body["metadata"]["name"])
            self.assertIn(f"host-{index}", tick()[2])
            node["status"]["nodeInfo"]["kubeletVersion"] = self.steps[0]["to"]
            if index == 0:
                self.work.return_value = {"host-0": True}
                self.assertIn("finish updating", tick()[2])
                self.work.return_value = {}
                self.child = copy.deepcopy(self.child)  # new worker, same durable state
                self.jobs[-1] = self.child
                engine = self.api[fixtures.health.LH + "engines"][0]["status"]
                engine["rebuildStatus"] = {"one": {"isRebuilding": True, "progress": 37}}
                self.assertIn("lab/nas-data · copy rebuild (37%)", tick()[2])
                self.assertIn("host-1 starts when checks pass", self.child["ref"]["health_wait"])
                engine.pop("rebuildStatus")
                self.assertIn("37%", tick()[2])
                self.child["ref"]["checked_at"] = 0
            elif index == 1:
                node["status"]["conditions"][0] = {"type": "Ready", "status": "False"}
                self.assertIn("host-1 is still coming back online", tick()[2])
                self.child["ref"]["checked_at"] = 0
                node["status"]["conditions"][0] = {"type": "Ready", "status": "True"}
                node["spec"]["unschedulable"] = True
                self.assertIn("Host host-1", tick()[2])
                node["spec"].clear()
                self.child["ref"]["checked_at"] = 0
            self.assertEqual(index + 1, self.send.call_count)
        self.assertEqual("succeeded", tick()[0])
        self.assertEqual(3, self.send.call_count)

    def test_uncertain_submission_does_not_reissue_or_broaden_the_plan(self):
        self.prepare_hosts()
        self.stub(MOVE, "recheck_current")
        self.send.side_effect = TimeoutError("lost reply")
        with self.assertRaises(TimeoutError):
            COMPONENTS.status(self.child)
        COMPONENTS.OPS.checkpoint.assert_called_once_with(self.child)
        self.assertEqual(1, self.child["ref"]["hosts_sent"])
        self.assertIn("host-0", COMPONENTS.status(self.child)[2])
        self.child["ref"]["sent_at"] -= COMPONENTS.NODE_WAIT
        self.assertEqual("failed", COMPONENTS.status(self.child)[0])
        self.send.assert_called_once()

    def test_controller_ready_at_submission_never_receives_a_role_wide_plan(self):
        for distribution in ("rke2", "k3s"):
            with self.subTest(distribution=distribution):
                self.stub(COMPONENTS, "_plans_ready", return_value=True)
                self.stub(COMPONENTS, "_helmchart", return_value={"metadata": {}})
                self.stub(COMPONENTS, "cordoned", return_value=[])
                write = self.stub(COMPONENTS, "_write_plans")
                found = {"name": distribution, "reviewed_controller": True, "installed": "old"}
                result = COMPONENTS._dispatch_component("cluster", found, "new", {}, None)
                self.assertEqual("host-check", result["phase"])
                write.assert_not_called()
                self.doCleanups()

    def test_unrelated_plan_is_never_removed_when_a_review_stops(self):
        self.prepare_hosts()
        self.child["ref"]["host_order"] = ["host-0"]
        self.plans[COMPONENTS.PLANS + "/homestead-server"] = {"metadata": {
            "uid": "elsewhere", "labels": {"homestead.io/managed": "true"},
            "annotations": {COMPONENTS.PLAN_OWNER: "another-job"}}}
        self.plans[COMPONENTS.PLANS + "/homestead-agent"] = {"metadata": {
            "uid": "ours", "labels": {"homestead.io/managed": "true"},
            "annotations": {COMPONENTS.PLAN_OWNER: "child"}}}
        self.send.side_effect = None
        COMPONENTS.remove_plans(self.child)
        self.send.assert_called_once()
        self.assertEqual({"uid": "ours"}, self.send.call_args.args[2]["preconditions"])

    def test_stop_before_next_host_on_cancellation_drift_lost_approval_or_fault(self):
        for problem in ("cancelled", "expired", "duplicate", "changed", "disk", "app", "other version", "withdrawn"):
            with self.subTest(problem=problem):
                self.prepare_hosts()
                self.stub(MOVE, "recheck_current")
                self.assertEqual("running", COMPONENTS.status(self.child)[0])
                self.nodes[0]["status"]["nodeInfo"]["kubeletVersion"] = self.steps[0]["to"]
                if problem == "cancelled":
                    self.jobs[0]["cancel_request"] = {"by": "admin"}
                elif problem == "expired":
                    self.ref["deadline"] = 0
                elif problem == "duplicate":
                    self.nodes[1]["metadata"]["labels"]["kubernetes.io/hostname"] = "dns-host-0"
                elif problem == "changed":
                    self.nodes[1]["metadata"]["uid"] = "new"
                elif problem == "disk":
                    self.api[fixtures.health.LH+"volumes"][0]["status"]["robustness"] = "faulted"
                elif problem == "app":
                    self.api[fixtures.health.APPS+"deployments"][0]["status"]["readyReplicas"] = 0
                elif problem == "other version":
                    self.nodes[2]["status"]["nodeInfo"]["kubeletVersion"] = self.steps[0]["to"]
                else:
                    self.doc[C.STATIC].clear()
                status, _, message = COMPONENTS.status(self.child)
                self.assertEqual("running" if problem == "app" else "failed", status, message)
                if problem == "app":
                    self.assertIn("lab/radarr", message)
                self.assertEqual(1, self.send.call_count)
                self.doCleanups()
