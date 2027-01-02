"""A managed move must authorize exactly one chain and survive a lost HTTP/dispatch reply."""
import copy
import sys
from urllib.error import HTTPError
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_combination_move as M
import homestead_alerts as ALERTS
import homestead_components as COMPONENTS
import homestead_operations as OPS
import homestead_validated as POLICY
import homestead_os_rollout as ROLL
from test_combinations import entry
from test_validated_versions import Store, T, newer, signed


class MoveTests(Store):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(OPS, "DATA_DIR", POLICY.DATA_DIR))
        self.enterContext(patch.object(ALERTS, "DATA_DIR", POLICY.DATA_DIR))
        self.enterContext(patch.dict(OPS.RESOLVERS, {M.KIND: M.resolve}))
        self.storage = self.enterContext(patch.object(M.STORAGE.PREP, "review", return_value={"volumes":[]}))
        self.source = entry(parts={"k3s": "v1.37.1+k3s1", "multus": "v4.3.117", "kube-vip": "0.11.1"})
        self.source = {k: self.source[k] for k in M.COMBINATIONS.FIELDS} | {"kernel_package_version": "7.0.0-44.44"}
        self.target = entry(parts=self.source["parts"] | {"multus": "v4.3.118", "kube-vip": "0.11.2"})
        self.target["kernel_package_version"] = self.source["kernel_package_version"]
        self.answer = signed(newer(static_combinations=[self.target]))
        POLICY.tick(now=T)
        self.live = copy.deepcopy(self.source)
        self.submitted = []
        def report(**_):
            rows = [{"id": "cluster" if part == "k3s" else part, "validation_part": part, "name": part,
                     "installed": v, "how": "helmchart", "next": ""} for part, v in self.live["parts"].items()]
            return {"distribution": "k3s", "installed_combination": {"spec": copy.deepcopy(self.live)}, "components": rows}
        self.enterContext(patch.object(COMPONENTS, "report", side_effect=report))
        def network_chart(part):
            index, name = COMPONENTS.CHART_INDEX[part]
            return {"metadata": {"name": part, "namespace": "kube-system", "uid": part + "-uid", "generation": 1,
                                 "labels": {"homestead.io/managed": "true"}},
                    "spec": {"chart": name, "repo": index.removesuffix("/index.yaml"),
                             "version": self.live["parts"][part], "targetNamespace": "kube-system"}}
        self.enterContext(patch.object(COMPONENTS, "_helmchart", side_effect=network_chart))
        self.enterContext(patch.object(COMPONENTS, "releases", side_effect=lambda part: ([self.target["parts"][part]], "")))
        self.enterContext(patch.object(COMPONENTS, "helm_upgrade", side_effect=lambda obj: self.submitted.append(dict(obj))))
        self.enterContext(patch.object(COMPONENTS, "app_version", return_value=""))
        self.health = self.enterContext(patch.object(M, "_health", return_value={"hosts": {"one": "observed"}}))

    def call(self, path, body=None):
        method = "GET" if path == "status" else "POST"
        role, handler = M.ROUTES[(method, "/api/cluster/components/move/" + path)]
        self.assertEqual("viewer" if method == "GET" else "admin", role)
        return handler(SimpleNamespace(query={}, body=body or {}))

    def review(self):
        return self.call("preview", {"target_id": self.target["id"]})

    def accept(self, draft):
        return self.call("start", {"id": draft["id"], "checksum": draft["checksum"], "confirm": True, "accept_untested": True})

    def next(self, ident):
        OPS._resolve_outside(ident)  # Normal per-job lock, journal/checkpoint, copy and compare-and-swap.
        return M.status(ident)

    def settle(self, child, step):
        self.live["parts"][step["part"]] = step["to"]
        with OPS.transaction() as txn:
            found = next(r for r in txn.items if r["id"] == child)
            OPS._finish(found, "succeeded", 100, "Observed the installed version")
            txn.save()

    def test_scheduled_move_uses_signed_step_and_waits_for_the_window(self):
        window = self.enterContext(patch.object(M.AUTO, "open_now", return_value=True))
        self.enterContext(patch.object(ROLL, "DATA_DIR", POLICY.DATA_DIR))
        body = {"target_id": self.target["id"]}
        with self.assertRaisesRegex(ValueError, "intermediate"):
            M.preview(body, automatic="policy")
        self.assertFalse(OPS.stored())
        self.live["parts"]["kube-vip"] = self.target["parts"]["kube-vip"]
        plan = M.preview(body, automatic="policy")
        self.assertFalse(plan["untested"])
        ident = plan["id"]
        M.start(dict(id=ident, checksum=plan["checksum"], confirm=True))
        window.return_value = False
        self.assertEqual(M.AUTO.WAIT, self.next(ident)["message"])
        self.assertFalse(self.submitted)
        window.return_value = True
        active = self.next(ident)
        self.assertEqual("waiting", active["phase"], active)
        window.return_value = False
        self.settle(active["child"], plan["steps"][0])
        self.assertEqual("succeeded", self.next(ident)["status"])
        self.assertEqual(1, len(self.submitted))

    def test_new_moves_wait_for_a_confirmed_list_and_a_running_move_carries_on(self):
        draft = self.review()
        self.enterContext(patch.object(POLICY, "clock", lambda: T + 31 * 86400, create=True))
        for call in (self.review, lambda: self.accept(draft),
                     lambda: M.preview({"target_id": self.target["id"]}, automatic="policy")):
            with self.assertRaisesRegex(ValueError, "last confirmed its tested-versions list"):
                call()
        self.assertEqual([], [j for j in OPS.stored() if j["ref"].get("approved")], "nothing started")
        POLICY.go_on({"go_on": True, "confirmed": T}, "ada")
        with self.assertRaisesRegex(ValueError, "Automatic updates wait"):
            M.preview({"target_id": self.target["id"]}, automatic="policy")
        self.accept(draft)
        POLICY.go_on({"go_on": False, "confirmed": T}, "ada")
        for step in draft["steps"]:
            state = self.next(draft["id"])
            self.assertEqual("waiting", state["phase"], state["message"])
            self.settle(state["child"], step)
            state = self.next(draft["id"])
        self.assertEqual("succeeded", state["status"], "a move already running is not held")

    def test_reviewed_exception_is_private_and_each_change_has_its_own_durable_job_and_health_gate(self):
        retire = self.enterContext(patch.object(ALERTS, "retire_cluster_update"))
        draft = self.review()
        self.assertTrue(draft["untested"])
        self.assertIsNone(draft["steps"][0]["combination"])
        self.assertEqual(draft["id"], self.review()["id"])
        self.assertIsNone(self.call("status")["operation"])
        with self.assertRaisesRegex(ValueError, "explicitly accept"):
            self.call("start", {"id": draft["id"], "checksum": draft["checksum"], "confirm": True})
        with self.assertRaisesRegex(ValueError, "exact move"):
            self.accept(draft | {"checksum": "tampered"})
        with self.assertRaisesRegex(ValueError, "stored review"):
            self.call("start", {"id": draft["id"], "checksum": draft["checksum"], "confirm": True,
                                "accept_untested": True, "target_id": "different"})
        self.accept(draft)
        self.assertEqual(draft["id"], self.call("status")["operation"])
        for index, step in enumerate(draft["steps"]):
            with self.assertRaisesRegex(ValueError, "current platform upgrade"):
                COMPONENTS._upgrade_route(SimpleNamespace(body={"component": step["part"], "to": step["to"],
                                                                 "move_id": draft["id"], "accept_untested": True}))
            state = self.next(draft["id"])
            self.assertEqual("waiting", state["phase"], state["message"])
            self.assertEqual(index + 1, len(self.submitted))
            self.assertEqual(state["child"], self.next(draft["id"])["child"])
            self.assertEqual(state["child"], self.accept(draft)["child"])
            self.settle(state["child"], step)
            state = self.next(draft["id"])
            self.assertEqual(index + 1, state["step"])
        self.assertEqual("succeeded", state["status"])
        retire.assert_called_once_with()
        self.assertEqual(self.target["parts"], self.live["parts"])
        self.assertEqual(2, len(self.submitted))
        self.assertEqual(POLICY.POLICIES["validated"], POLICY.settings())
        self.assertGreaterEqual(len([c for c in self.health.call_args_list if len(c.args) == 2]), 5)

    def test_only_approved_moves_appear_in_jobs_with_public_progress_and_no_private_review(self):
        self.enterContext(patch.dict(OPS.VIEWS, {M.KIND: M.job_view}))
        draft = self.review()
        self.assertEqual([], OPS.snapshot())
        self.accept(draft)
        child = self.next(draft["id"])["child"]
        job = next(j for j in OPS.snapshot() if j["id"] == draft["id"])
        self.assertNotIn("ref", job)
        move = job["move"]
        self.assertEqual({"phase", "completed", "child", "steps"}, set(move))
        self.assertEqual(("waiting", 0, child), (move["phase"], move["completed"], move["child"]))
        self.assertEqual([False, True], [s["tested"] for s in move["steps"]])
        self.settle(child, draft["steps"][0])
        self.health.side_effect = ValueError("Volume still rebuilding.")
        self.next(draft["id"])
        paused = next(j for j in OPS.snapshot() if j["id"] == draft["id"])
        self.assertEqual("paused", paused["move"]["phase"])
        self.assertIn("Volume still rebuilding", paused["message"])
        self.assertEqual(1, len(self.submitted))

    def test_move_shows_child_status_without_copying_process_output(self):
        draft = self.review()
        self.accept(draft)
        ident = draft["id"]
        child = self.next(ident)["child"]
        with OPS.transaction() as txn:
            item = next(j for j in txn.items if j["id"] == child)
            OPS._finish(item, "running", 55, "Waiting for agents on 2 of 3 hosts.")
            OPS.note_output(item, ["step output only"])
            txn.save()
        state = self.next(ident)
        self.assertEqual("Waiting for agents on 2 of 3 hosts.", state["message"])
        self.assertNotIn("step output only", str(OPS.log(ident)))
        self.assertIn("step output only", str(OPS.log(child)))
        self.assertEqual(1, len(self.submitted))

    def test_active_host_health_reason_reaches_the_move_without_the_private_review(self):
        self.enterContext(patch.dict(OPS.VIEWS, {M.KIND: M.job_view}))
        draft = self.review()
        self.accept(draft)
        child = self.next(draft["id"])["child"]
        reason = "Waiting for lab/nas-media · copy rebuild (35%)."
        with OPS.transaction() as txn:
            next(j for j in txn.items if j["id"] == child)["ref"]["health_wait"] = reason
            txn.save()
        self.next(draft["id"])
        job = next(j for j in OPS.snapshot() if j["id"] == draft["id"])
        self.assertTrue(job["move"]["checking"])
        self.assertEqual(reason, job["message"])
        self.assertNotIn("ref", job)

    def settling_move(self):
        import homestead_combination_health as HEALTH
        clock = [M.time.time()]
        self.enterContext(patch.object(M.time, "time", side_effect=lambda: clock[0]))
        draft = self.review()
        self.accept(draft)
        child = self.next(draft["id"])["child"]
        self.settle(child, draft["steps"][0])
        self.health.side_effect = HEALTH.NotSettled("Wait for pod lab/app-1 and its containers to become Ready.")
        return draft, clock

    def health_checks(self):
        return len([c for c in self.health.call_args_list if len(c.args) == 2])

    def test_a_step_waits_for_the_cluster_to_settle_then_carries_on(self):
        draft, clock = self.settling_move()
        state = self.next(draft["id"])
        self.assertEqual(("running", "waiting", 0), (state["status"], state["phase"], state["step"]), state["message"])
        self.assertIn("Checking every 15 seconds for up to 20 minutes", state["message"])
        self.assertIn("lab/app-1", state["message"])
        checks, inventories, releases = self.health_checks(), COMPONENTS.report.call_count, COMPONENTS.releases.call_count
        clock[0] += 10  # inside the 15 s between checks: the cluster is not read again
        self.assertEqual("waiting", self.next(draft["id"])["phase"])
        self.assertEqual(checks, self.health_checks())
        for _ in range(3):
            clock[0] += 15
            self.assertEqual("waiting", self.next(draft["id"])["phase"])
        # While it waits only the health is read: no inventory, and no release lists from GitHub.
        self.assertEqual((checks + 3, inventories, releases),
                         (self.health_checks(), COMPONENTS.report.call_count, COMPONENTS.releases.call_count))
        clock[0] += 15 * 60
        self.health.side_effect = None
        state = self.next(draft["id"])
        self.assertEqual(inventories + 1, COMPONENTS.report.call_count)  # the full check again once it passes
        self.assertEqual((1, "ready"), (state["step"], state["phase"]), state["message"])
        self.assertNotIn("settle", state["message"])
        self.assertEqual("waiting", self.next(draft["id"])["phase"])
        self.assertEqual(2, len(self.submitted))

    def test_a_step_that_never_settles_pauses_after_20_minutes_with_the_reason(self):
        draft, clock = self.settling_move()
        self.assertEqual("waiting", self.next(draft["id"])["phase"])
        clock[0] += 19 * 60
        self.assertEqual("waiting", self.next(draft["id"])["phase"])
        clock[0] += 60
        state = self.next(draft["id"])
        self.assertEqual(("running", "paused"), (state["status"], state["phase"]))
        self.assertIn("did not settle within 20 minutes", state["message"])
        self.assertIn("lab/app-1", state["message"])
        self.assertEqual(1, len(self.submitted))

    def test_a_boundary_waits_at_most_20_minutes_even_when_its_result_flips(self):
        import homestead_combination_health as HEALTH
        draft, clock = self.settling_move()
        self.assertEqual("waiting", self.next(draft["id"])["phase"])
        clock[0] += 15
        self.health.side_effect = None  # passes once after the step ...
        self.assertEqual(("ready", 1), (lambda s: (s["phase"], s["step"]))(self.next(draft["id"])))
        self.health.side_effect = HEALTH.NotSettled("Wait for pod lab/app-2 and its containers to become Ready.")
        clock[0] += 1  # ... then is unsettled again before the next step: the same window goes on
        self.assertEqual("ready", self.next(draft["id"])["phase"])
        clock[0] += 20 * 60 - 16  # 20 minutes after the first unsettled result, not after the latest
        state = self.next(draft["id"])
        self.assertEqual("paused", state["phase"])
        self.assertIn("did not settle within 20 minutes", state["message"])
        self.assertEqual(1, len(self.submitted))

    def test_a_real_change_after_a_step_pauses_at_once(self):
        draft, _ = self.settling_move()
        self.health.side_effect = ValueError("Deployment/lab/app changed or has not recovered since review. Check it before continuing.")
        state = self.next(draft["id"])
        self.assertEqual("paused", state["phase"])
        self.assertIn("changed", state["message"])
        self.assertEqual(1, len(self.submitted))

    def test_clearing_or_pruning_history_cannot_lose_the_step_awaiting_health_checks(self):
        draft = self.review()
        self.accept(draft)
        child = self.next(draft["id"])["child"]
        self.settle(child, draft["steps"][0])
        self.assertFalse(next(j for j in OPS.snapshot() if j["id"] == child)["dismissible"])
        with self.assertRaisesRegex(ValueError, "move"):
            OPS.dismiss(child)
        self.assertEqual(0, OPS.dismiss_finished()["dismissed"])
        with patch.object(OPS, "MAX_OPERATIONS", 0), OPS.transaction() as txn:
            txn.save()
        self.assertEqual(1, self.next(draft["id"])["step"])
        self.assertTrue(OPS.dismiss(child)["ok"])
        self.assertEqual("waiting", self.next(draft["id"])["phase"])
        self.assertEqual(2, len(self.submitted))

    def test_unknown_dispatch_intent_stops_after_process_restart(self):
        draft = self.review()
        self.accept(draft)
        with OPS.transaction() as txn:
            M._job(txn.items, draft["id"])["ref"]["stage"] = "dispatching"
            txn.save()
        result = self.next(draft["id"])
        self.assertEqual("paused", result["phase"])
        self.assertIn("Cannot confirm", result["message"])
        self.assertFalse(self.submitted)

    def test_durable_child_with_a_lost_reply_is_observed_and_never_resubmitted(self):
        draft = self.review()
        self.accept(draft)
        state = self.next(draft["id"])
        with OPS.transaction() as txn:
            ref = M._job(txn.items, draft["id"])["ref"]
            ref.update(stage="dispatching")
            del ref["child"]
            txn.save()
        self.assertEqual(state["child"], self.next(draft["id"])["child"])
        self.assertEqual(1, len(self.submitted))

    def test_cancel_during_the_first_child_revokes_all_remaining_authority(self):
        draft = self.review()
        self.accept(draft)
        first = self.next(draft["id"])
        self.assertEqual("cancelled", self.call("cancel", {"id": draft["id"]})["status"])
        with self.assertRaisesRegex(ValueError, "no longer authorizes"):
            M.authorized_step(draft["id"], pending_child_id=first["child"])
        self.settle(first["child"], draft["steps"][0])
        self.assertEqual("cancelled", self.next(draft["id"])["status"])
        self.assertEqual(1, len(self.submitted))

    def test_generic_jobs_cancel_and_simultaneous_start_use_the_same_approval(self):
        draft = self.review()
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual([draft["id"], draft["id"]], [r["operation"] for r in pool.map(self.accept, [draft, draft])])
        first = self.next(draft["id"])
        self.enterContext(patch.dict(OPS.CANCELLERS, {M.KIND: (M.cancel_plan, M.cancel_run)}))
        self.enterContext(patch.object(OPS, "OUTSIDE_LOCK", OPS.OUTSIDE_LOCK | {M.KIND}))
        self.assertEqual("admin", OPS.cancel_plan(draft["id"])["needs"])
        OPS.cancel(draft["id"], by="admin")
        with self.assertRaisesRegex(ValueError, "no longer authorizes"):
            M.authorized_step(draft["id"], pending_child_id=first["child"])
        self.next(draft["id"])
        self.assertEqual("cancelled", M.status(draft["id"])["status"])
        self.assertEqual("queued", next(j["status"] for j in OPS.stored() if j["id"] == first["child"]))
        self.assertEqual(1, len(self.submitted))

    def test_expiry_drift_health_and_signed_destination_are_rechecked(self):
        draft = self.review()
        with patch.object(M.time, "time", return_value=draft["expires"]):
            with self.assertRaisesRegex(ValueError, "ended"):
                self.accept(draft)
        self.accept(draft)
        first = self.next(draft["id"])
        self.settle(first["child"], draft["steps"][0])
        self.health.side_effect = ValueError("A previously running VM has stopped.")
        self.assertEqual("paused", self.next(draft["id"])["phase"])
        self.assertEqual(1, len(self.submitted))
        with patch.object(M.time, "time", return_value=M.status(draft["id"])["expires"]):
            self.assertEqual("expired", self.next(draft["id"])["phase"])

    def test_cluster_change_before_start_and_catalogue_withdrawal_before_dispatch_hold(self):
        draft = self.review()
        self.live["kernel_package_version"] += ".1"
        with self.assertRaisesRegex(ValueError, "differ"):
            self.accept(draft)
        self.live["kernel_package_version"] = self.source["kernel_package_version"]
        self.accept(draft)
        with patch.object(POLICY, "current", return_value=(signed(newer(static_combinations=[self.target | {"withdrawn": True}])), "downloaded")):
            self.assertEqual("paused", self.next(draft["id"])["phase"])
        self.assertFalse(self.submitted)

    def conditional_plan(self, validated=False, single=False):
        from test_conditional_combinations import inventory
        data = inventory()
        self.enterContext(patch.object(COMPONENTS, "kget", side_effect=data.__getitem__))
        for spec in (self.live, self.target):
            spec["topology"] = M.COMBINATIONS.HA
            spec["parts"]["longhorn"] = "v1.13.0"
        self.target.pop("upgrades_from")
        self.target.pop("tested")
        self.target.update(blocked_volumes=["rwx"], recovery_seconds=121)
        self.target["id"] = M.COMBINATIONS.conditional_id(self.target)
        extra = {}
        if validated:
            extra["validated_with_storage_warning"] = [dict(id=self.target["id"], tested="2026-12-13",
                rolling_run=self.target["install_run"] + "1", rolling_homestead=self.target["homestead"])]
        document = signed(newer(conditional_combinations=[self.target], **extra))
        if single:
            self.live["topology"] = "single-node"
            for key in ("/api/v1/nodes", M.CONDITIONAL.LH+"nodes"):
                data[key]["items"] = data[key]["items"][:1]
            self.target, = M.CONDITIONAL.shared_platforms(document)
        self.enterContext(patch.object(POLICY, "current", return_value=(document, "downloaded")))
        draft = self.review()
        self.assertEqual(validated, bool(draft["target_pin"].get("rolling_run")))
        self.assertEqual(len(draft["disks"]), 1 if single else 3)
        return data, dict(id=draft["id"], checksum=draft["checksum"], confirm=True, accept_untested=True)

    def rolling_plan(self):
        self.conditional_plan(validated=True)
        self.live["host"]["kernel"] = "7.0.0-38-generic"
        self.live["kernel_package_version"] = "7.0.0-38.38"
        self.hosts = {"one": ["7.0.0-43-generic", "7.0.0-43.43"],
                      "two": ["7.0.0-38-generic", "7.0.0-38.38"],
                      "three": ["7.0.0-38-generic", "7.0.0-38.38"]}
        def inventory(*args, **kwargs):
            return {**self.live, "host": self.live["host"] | {"kernel": ""}, "kernel_package_version": "",
                    "kernels": copy.deepcopy(self.hosts)}
        self.enterContext(patch.object(M.KERNEL, "inventory", side_effect=inventory))
        self.check = self.enterContext(patch.object(ROLL, "restart_check", return_value=("", False, [])))
        self.enterContext(patch.object(ROLL, "DATA_DIR", POLICY.DATA_DIR))
        self.enterContext(patch.object(ROLL, "platform", return_value={"distribution":"k3s"}))
        self.enterContext(patch.object(ROLL, "own_node", return_value="two"))
        self.enterContext(patch.object(ROLL.CANARY, "pick", side_effect=lambda names, own: names[0]))
        self.watch = self.enterContext(patch.object(ROLL.CANARY, "watch", return_value=("go", "passed")))
        self.enterContext(patch.object(ROLL, "_nodes", return_value={
            n: {"status":{"conditions":[{"type":"Ready","status":"True"}]}} for n in self.hosts}))
        self.enterContext(patch.object(ROLL, "_rebalancing", return_value=False))
        # The rollout now reads live Longhorn volumes before it starts a host.
        self.enterContext(patch.object(ROLL, "kget", side_effect={
            ROLL.SHARE_HEALTH.LH + "volumes": {"items": []},
        }.__getitem__))
        def announce(run):
            return OPS.start("os-rollout", ROLL.title(run), {"kind":"Node", "name":run["nodes"][0]},
                             "/nodes", dict(rollout=run["id"], **run["move"]))
        self.enterContext(patch.object(ROLL, "announce", side_effect=announce))
        draft = self.review()
        body = dict(id=draft["id"], checksum=draft["checksum"], confirm=True, accept_restarts=True,
                    accept_disk_risk=True, accept_untested=True)
        return draft, body

    def storage_move(self):
        rows = [dict(node="one", volume="disk", namespace="lab", claim="library", token="pinned",
                     head=5, unchecked=4, actions=["snapshot", "check"])]
        self.storage.return_value = {"volumes":rows}
        draft, body = self.rolling_plan()
        self.assertEqual(["one","three","two"], draft["storage_prep"]["hosts"])
        self.prep = self.enterContext(patch.object(M.STORAGE.PREP, "inventory", return_value=[
            rows[0] | dict(actions=["snapshot", "check"], uid="uid", targets=[], topology="stable", requested="")]))
        self.enterContext(patch.dict(OPS.VIEWS, {M.KIND: M.job_view}))
        return body

    def test_preparation_precedes_all_writes_and_requires_fresh_health(self):
        body = self.storage_move()
        for options in ({}, {"preparation":"snapshot"}, {"preparation":"check","create_snapshot":True}):
            with self.assertRaises(ValueError):
                self.call("start", body | options)
        body.update(preparation="snapshot", create_snapshot=True)
        self.assertEqual("preparing", self.call("start", body)["phase"])
        child = self.next(body["id"])["child"]
        self.assertTrue(child)
        self.assertEqual(child, self.next(body["id"])["child"])
        self.assertEqual(child, self.call("start", body)["child"])
        self.assertEqual(1, self.prep.call_count)
        with OPS.transaction() as txn:
            job = next(j for j in txn.items if j["id"] == child)
            self.assertEqual("restart-prep", job["kind"])
            name = job["ref"]["snapshot"]
            self.assertTrue(name.startswith("restart-"))
            OPS._finish(job, "succeeded", 100, "Prepared")
            txn.save()
        with self.assertRaises(ValueError):
            OPS.dismiss(child)
        self.assertEqual("ready", self.next(body["id"])["phase"])
        self.health.side_effect = ValueError("A host changed.")
        self.assertEqual("paused", self.next(body["id"])["phase"])
        self.assertFalse(any(j["kind"] == "os-rollout" for j in OPS.stored()))
        parent = M._job(OPS.stored(), body["id"])
        view = {}
        M.job_view(parent, view)
        self.assertNotIn("cleanup", view["move"])
        M.job_view(dict(parent, status="succeeded"), view)
        self.assertEqual([name], view["move"]["cleanup"]["names"])

    def test_skip_is_explicit_and_cannot_be_changed_after_start(self):
        body = self.storage_move()
        self.assertEqual("ready", self.call("start", body | {"preparation":"skip"})["phase"])
        self.prep.assert_not_called()
        with self.assertRaises(ValueError):
            self.call("start", body | {"preparation":"check"})

    def test_changed_storage_cannot_start_the_reviewed_queue(self):
        body = self.storage_move()
        self.call("start", body | {"preparation":"check"})
        self.prep.return_value[0]["token"] = "changed"
        self.assertEqual("paused", self.next(body["id"])["phase"])
        self.assertFalse(any(j["kind"] in ("os-rollout","restart-prep") for j in OPS.stored()))

    def test_failed_checksum_holds_the_first_host(self):
        body = self.storage_move()
        self.call("start", body | {"preparation":"check"})
        child = self.next(body["id"])["child"]
        with OPS.transaction() as txn:
            job = next(j for j in txn.items if j["id"] == child)
            self.assertFalse(job["ref"]["snapshot"])
            OPS._finish(job, "failed", 10, "Checksum failed")
            txn.save()
        state = self.next(body["id"])
        self.assertEqual("paused", state["phase"])
        self.assertIn("Checksum failed", state["message"])
        self.assertFalse(any(j["kind"] == "os-rollout" for j in OPS.stored()))

    def test_roll_mixed_kernels_then_complete_the_reviewed_platform_move(self):
        draft, body = self.rolling_plan()
        self.assertEqual(["one", "three", "two"], [step["node"] for step in draft["steps"][:3]])
        for key in ("accept_restarts", "accept_disk_risk", "accept_untested"):
            with self.assertRaises(ValueError):
                self.call("start", {**body, key:False})
        self.call("start", body)
        self.finish_rolling_plan(draft, body)

    def test_custom_untested_kernel_then_platform_rechecks_every_step(self):
        self.rolling_plan()
        self.custom_mode()
        self.enterContext(patch.object(M.CUSTOM, "packages", return_value={("7.0.0-48-generic","7.0.0-48.48")}))
        choice = self.call("preview", {"choices":True})["latest"]
        draft = self.call("preview", {"custom":choice})
        self.assertTrue(draft["target_pin"]["untested"])
        body = dict(id=draft["id"], checksum=draft["checksum"], confirm=True, accept_restarts=True,
                    accept_destination=True, accept_untested=True)
        self.call("start", body)
        self.finish_rolling_plan(draft, body)

    def finish_rolling_plan(self, draft, body):
        for index, step in enumerate(draft["steps"]):
            pending = self.next(body["id"])
            self.assertEqual("waiting", pending["phase"], pending["message"])
            child = pending["child"]
            if step["part"] == "kernel":
                self.assertFalse(self.submitted)
                state = ROLL._load()
                run = state["rollout"]
                self.assertEqual([step["node"]], run["nodes"])
                self.assertEqual(step["to"], M.KERNEL.authorize(run, step["node"])["kernel"])
                with self.assertRaises(ValueError):
                    M.KERNEL.authorize(run, "wrong")
                self.assertEqual(step["to"], M.KERNEL.authorize(run, step["node"], restarting=True)["kernel"])
                self.hosts[step["node"]] = [step["to"], step["version"]]
                run["status"] = "succeeded"
                ROLL._save(state)
                if index == 2:
                    self.live = copy.deepcopy(step["spec"])
                with OPS.transaction() as txn:
                    OPS._finish(next(j for j in txn.items if j["id"] == child), "succeeded", 100, "Restarted")
                    txn.save()
                if index == 0:
                    self.health.side_effect = ValueError("Wait for all copies.")
                    self.assertIn("Waiting for recovery", self.next(body["id"])["message"])
                    self.health.side_effect = None
            else:
                self.settle(child, step)
            status = self.next(body["id"])
            if index == 0:
                self.assertEqual("observing", status["phase"], status)
                self.assertEqual(24 * 3600, draft["first_host"]["wait"])
                self.assertEqual(M.RUN_SECONDS + 24 * 3600, draft["run_seconds"])
                self.watch.return_value = ("wait", "Checking the first host")
                self.assertEqual("observing", self.next(body["id"])["phase"])
                self.watch.return_value = ("go", "passed")
                self.assertEqual("ready", self.next(body["id"])["phase"])
                # After the kernel wait, the check before the next dispatch still gets its own bounded window.
                import homestead_combination_health as HEALTH
                self.health.side_effect = HEALTH.NotSettled("Wait for pod lab/app-1 and its containers to become Ready.")
                with patch.object(M.time, "time", return_value=M.time.time() - 2 * M.SETTLE_RECHECK):
                    held = self.next(body["id"])
                self.assertEqual(("ready", 1), (held["phase"], held["step"]), held["message"])
                self.assertIn("up to 20 minutes", held["message"])
                self.health.side_effect = None
            self.assertEqual(index+1, status["step"], status["message"])
        self.assertEqual("succeeded", status["status"])
        self.assertEqual(self.target["parts"], self.live["parts"])
        self.assertEqual(2, len(self.submitted))

    def test_storage_and_restart_problems_are_reviewed_together_without_approval(self):
        self.rolling_plan()
        self.check.side_effect = lambda name, _: {
            "one": ("held", False, [{"kind": "drain-replica-data", "count": 13}]),
            "two": ("restart", True, [{"kind": "one-copy-left", "remaining": {"vol": "lab/disk"}}]),
            "three": ("held", False, [{"kind": "not-ready", "storage": {"name": "disk"},
                                       "downtime": {"claim": "lab/store"}}])}[name]
        with patch.object(M.CONDITIONAL, "headroom", side_effect=ValueError("Free 80 GiB on host three")):
            held = self.review()
        self.assertNotIn("id", held)
        self.assertEqual(["one", "Storage"], [b["node"] for b in held["blocked"]])
        self.assertIn("80 GiB", held["blocked"][1]["reason"])
        self.assertEqual({"vol": "lab/disk"}, held["remaining"]["two"])
        self.assertEqual("lab/store", held["downtime"]["three"]["disk"]["claim"])
        self.assertFalse(self.submitted)

    def test_restart_blockers_and_cancelled_move_cannot_install_or_reboot(self):
        draft, body = self.rolling_plan()
        self.check.return_value = ("Only healthy copy of media", False, [])
        held = self.review()
        self.assertNotIn("id", held)
        self.assertEqual(3, len(held["blocked"]))
        with self.assertRaisesRegex(ValueError, "healthy copy"):
            self.call("start", body)
        self.check.return_value = ("", False, [])
        self.call("start", body)
        self.next(body["id"])
        run = ROLL._load()["rollout"]
        self.call("cancel", {"id":draft["id"]})
        for restarting in (True, False):
            with self.assertRaises(ValueError):
                M.KERNEL.authorize(run, "one", restarting=restarting)

    def test_stopped_volume_blocker_keeps_its_identity_and_does_not_issue_a_restart_plan(self):
        self.rolling_plan()
        checks = [{"kind": "not-ready", "storage": {"claim": "lab/test", "name": "pvc-1",
                   "copies_wanted": 1, "detached": True, "state": "detached"}}]
        self.check.return_value = ("Longhorn blocks the restart", False, checks)
        held = self.review()
        self.assertNotIn("id", held)
        self.assertEqual(checks, held["blocked"][0]["checks"])

    def test_downtime_is_bound_to_the_exact_host_and_disk_in_addition_to_other_copies(self):
        self.rolling_plan()
        entry = {"claim": "lab/stopped", "replica_uid": "old"}
        self.check.return_value = ("Restart", False, [
            {"kind": "not-ready", "storage": {"name": "vol"}, "downtime": entry},
            {"kind": "one-copy-left", "remaining": {"other": "lab/media"}}])
        draft = self.review()
        body = dict(id=draft["id"], checksum=draft["checksum"], confirm=True, accept_untested=True,
                    accept_disk_risk=True, accept_restarts=True, accept_one_remaining=True)
        with self.assertRaisesRegex(ValueError, "downtime"):
            self.call("start", body)
        body["accept_downtime"] = True
        entry["replica_uid"] = "new"
        with self.assertRaisesRegex(ValueError, "downtime changed"):
            self.call("start", body)
        entry["replica_uid"] = "old"
        with patch.object(M.COMPONENTS, "ksend", return_value={"status":{"allowed":False}}):
            with self.assertRaisesRegex(ValueError, "permission"):
                self.call("start", body)
        with patch.object(M.COMPONENTS, "ksend", return_value={"status":{"allowed":True}}) as permission:
            self.call("start", body)
            self.assertEqual("node-drain-policy", permission.call_args.args[2]["spec"]["resourceAttributes"]["name"])
        self.next(body["id"])
        run = ROLL._load()["rollout"]
        self.assertEqual({"vol":entry}, M.KERNEL.authorize(run, "one")["reviewed_downtime"])

    def test_apps_that_stop_while_a_host_restarts_are_named_and_bound_to_the_review(self):
        # homestead_host_restart: what a kernel restart stops is agreed to, never a reason to refuse.
        self.rolling_plan()
        said = "These apps stop while the host restarts: lab/recorder."
        stop = {"kind": "will-stop", "text": said, "count": 1, "names": ["lab/recorder"], "clears": ""}
        plain = self.review()
        self.assertNotIn("will_stop", plain)
        self.check.side_effect = lambda name, _: ("", False, [stop] if name == "two" else [])
        draft = self.review()
        self.assertIn("id", draft, "no reason to refuse")
        self.assertEqual({"two": {"names": ["lab/recorder"], "text": said}}, draft["will_stop"])
        self.assertNotEqual(plain["checksum"], draft["checksum"])
        body = dict(id=draft["id"], checksum=draft["checksum"], confirm=True, accept_untested=True,
                    accept_disk_risk=True, accept_restarts=True)
        self.check.side_effect = lambda name, _: ("", False, [])
        with self.assertRaisesRegex(ValueError, "apps that stop while a host restarts changed"):
            self.call("start", body)

    def test_one_remaining_copy_consent_is_bound_to_the_affected_volumes(self):
        self.rolling_plan()
        remaining = {"pvc-1": "lab/media"}
        self.check.return_value = ("One copy left", True, [{"kind":"one-copy-left","remaining":remaining}])
        draft = self.review()
        body = dict(id=draft["id"], checksum=draft["checksum"], confirm=True, accept_untested=True,
                    accept_disk_risk=True, accept_restarts=True)
        with self.assertRaisesRegex(ValueError, "second copy"):
            self.call("start", body)
        body["accept_one_remaining"] = True
        remaining["pvc-2"] = "lab/other"
        with self.assertRaisesRegex(ValueError, "volumes affected"):
            self.call("start", body)
        remaining.pop("pvc-2")
        self.call("start", body)
        self.next(body["id"])
        run = ROLL._load()["rollout"]
        self.assertEqual(remaining, M.KERNEL.authorize(run, "one")["reviewed_copies"])
        self.check.return_value = ("Last copy", False, [{"kind":"single-copy"}])
        with self.assertRaisesRegex(ValueError, "Last copy"):
            M.KERNEL.authorize(run, "one")

    def test_saved_first_host_and_alert_stop_survive_separate_restart_jobs(self):
        _, body = self.rolling_plan()
        ROLL._save({"settings":{"canary":"three","soak_h":0}})
        with self.assertRaisesRegex(ValueError, "observation period"):
            self.call("start", body)
        draft = self.review()
        first = draft["steps"][0]
        self.assertEqual("three", first["node"])
        self.assertEqual(0, draft["first_host"]["wait"])
        self.call("start", dict(body,id=draft["id"],checksum=draft["checksum"]))
        pending = self.next(draft["id"])
        self.assertEqual("waiting", pending["phase"], pending["message"])
        state = ROLL._load()
        run = state["rollout"]
        self.assertEqual(first["to"], M.KERNEL.authorize(run,"three",restarting=True)["kernel"])
        self.hosts["three"] = [first["to"], first["version"]]
        run["status"] = "succeeded"
        ROLL._save(state)
        with OPS.transaction() as txn:
            OPS._finish(next(j for j in txn.items if j["id"] == pending["child"]), "succeeded", 100, "Restarted")
            txn.save()
        self.assertEqual("observing", self.next(draft["id"])["phase"])
        self.assertTrue(ROLL._move_holds(M.time.time()))
        self.watch.return_value = ("stop", "A new critical storage alert")
        result = self.next(draft["id"])
        self.assertEqual("paused", result["phase"])
        self.assertIn("critical storage alert", result["message"])
        self.assertFalse(ROLL._move_holds(M.time.time()))
        self.assertEqual(1, sum(j["kind"] == "os-rollout" for j in OPS.stored()))

    def monitoring(self, *, real_probe=False):
        watch = ROLL.CANARY.watch
        draft, body = self.rolling_plan()
        self.watch.side_effect = watch
        if real_probe:
            from test_os_canary import ready, probe
            self.probes = [probe("first", int(M.time.time()) - 180, True)]
            self.enterContext(patch.object(ROLL.CANARY, "kget", side_effect=lambda path:
                ready("one") if "/nodes/" in path else {"items":self.probes}))
        else:
            self.enterContext(patch.object(ROLL.CANARY, "checks", return_value=""))
        self.call("start", body)
        ident = draft["id"]
        child = self.next(ident)["child"]
        step = draft["steps"][0]
        self.hosts[step["node"]] = [step["to"], step["version"]]
        state = ROLL._load()
        state["rollout"]["status"] = "succeeded"
        ROLL._save(state)
        with OPS.transaction() as txn:
            OPS._finish(next(j for j in txn.items if j["id"] == child), "succeeded", 100, "Restarted")
            txn.save()
        self.assertEqual("observing", self.next(ident)["phase"])
        now = int(M.time.time())
        self.events = [dict(id=10, at=now-5, phase="resolved", key="other")]
        self.alerts = []
        self.enterContext(patch.object(ROLL.CANARY, "_log", return_value=self.events))
        self.enterContext(patch.object(ROLL.CANARY, "_active", return_value=self.alerts))
        self.assertEqual("observing", self.next(ident)["phase"])
        return {"id": ident}

    def paused_monitoring(self, legacy=False):
        ident = self.monitoring()["id"]
        now = int(M.time.time())
        issue = dict(id=11, at=now, phase="worsened", severity="critical", key="health:Volume:nas-data",
                     title="Worsened: nas-data rebuild failed 25 times.")
        self.events.append(issue)
        self.alerts.append(issue)
        self.assertEqual("paused", self.next(ident)["phase"])
        if legacy:
            with OPS.transaction() as txn:
                job = M._job(txn.items, ident)
                job["ref"]["observation"].pop("alert_stop")
                job["message"] = "Move paused. an alert got worse while the canary soaked: nas-data rebuild failed 25 times."
                txn.save()
        self.events.append(dict(issue, id=12, phase="resolved"))
        self.alerts.clear()
        return {"id": ident}

    def recovery_confirmation(self, request):
        result = self.call("recovery", request)
        return dict(request, token=result["token"], expires=result["expires"], confirm=True)

    def controller_plan(self):
        self.live["parts"]["cdi"] = "v1.66.1"
        self.target["parts"].update({"cdi": "v1.67.0", "k3s": "v1.37.3+k3s1",
                                     "kube-vip": self.live["parts"]["kube-vip"]})
        with patch.object(COMPONENTS, "review_controller"):
            data, body = self.conditional_plan(validated=True)
        self.chart = {"metadata": {"namespace": "kube-system", "name": COMPONENTS.SUC_CHART, "generation": 1,
                                   "uid": "verified", "labels": {"homestead.io/managed": "true"}}}
        self.chart_path = "/apis/helm.cattle.io/v1/namespaces/kube-system/helmcharts/" + COMPONENTS.SUC_CHART
        self.deploy = {"metadata": {"generation": 1}, "status": {"observedGeneration": 1, "updatedReplicas": 1,
                                                               "availableReplicas": 1, "readyReplicas": 1}}
        data[self.chart_path] = self.chart
        data["/apis/upgrade.cattle.io/v1"] = {}
        data["/apis/batch/v1/namespaces/system-upgrade/jobs"] = {"items": []}
        data["/api/v1/namespaces/system-upgrade/pods"] = {"items": []}
        data["/apis/apps/v1/namespaces/system-upgrade/deployments/system-upgrade-controller"] = self.deploy
        def read(path):
            if path not in data:
                raise HTTPError(path, 404, "Missing", {}, None)
            return data[path]
        COMPONENTS.kget.side_effect = read
        self.enterContext(patch.object(COMPONENTS, "cordoned", return_value=[]))
        self.enterContext(patch.object(COMPONENTS, "_submit_upgrade", return_value="submitted"))
        return data, body | {"accept_disk_risk": True}

    def controller_pause(self, legacy=True):
        data, body = self.controller_plan()
        ident = body["id"]
        draft = self.review()
        self.assertEqual(["cdi", "k3s", "multus"], [s["part"] for s in draft["steps"]])
        self.call("start", body)
        started = self.next(ident)
        self.assertEqual("waiting", started["phase"], started["message"])
        self.settle(started["child"], draft["steps"][0])
        self.assertEqual("ready", self.next(ident)["phase"])
        self.chart["metadata"]["labels"].clear()
        COMPONENTS._helmchart.side_effect = lambda name: data[self.chart_path] if name == COMPONENTS.SUC_CHART else None
        stopped = self.next(ident)
        self.assertEqual("paused", stopped["phase"], stopped["message"])
        self.assertTrue(M._job(OPS.stored(), ident)["ref"].get("controller_stop"), stopped["message"])
        if legacy:
            with OPS.transaction() as txn:
                item = M._job(txn.items, ident)
                item["ref"].pop("controller_stop")
                item["message"] = ("Move paused. Review the Kubernetes controller separately. Homestead cannot confirm "
                                   "who manages it. Cancel the remaining steps to start a new review.")
                txn.save()
        self.chart["metadata"]["labels"]["homestead.io/managed"] = "true"
        return data, {"id": ident}

    def test_a_kubernetes_step_waits_for_a_disk_change_and_then_starts_by_itself(self):
        from fakes import disk_change
        data, body = self.controller_plan()
        draft = self.review()
        self.call("start", body)
        COMPONENTS._helmchart.side_effect = lambda name: data[self.chart_path] if name == COMPONENTS.SUC_CHART else None
        with disk_change.running():
            started = self.next(body["id"])
            self.assertEqual("waiting", started["phase"], "the CDI step disturbs no drive")
            self.settle(started["child"], draft["steps"][0])
            self.next(body["id"])
            held = self.next(body["id"])
            self.assertEqual(("ready", "Setting up /dev/sdb is running on node-1. Start this when it has finished."),
                             (held["phase"], held["message"]))
        state = self.next(body["id"])
        self.assertEqual("waiting", state["phase"], state["message"])

    def test_dev46_controller_review_continues_after_cdi_on_a_new_release(self):
        _, request = self.controller_pause()
        ident = request["id"]
        before = M._job(OPS.stored(), ident)
        view = {}
        M.job_view(before, view)
        self.assertTrue(view["move"]["controller_review"])
        self.assertNotIn("Cancel", view["message"])
        self.live["homestead"] = "2.9.1-dev.47"
        review = self.call("recovery", request)
        self.assertEqual(["CDI"], review["finished"])
        self.assertEqual(["k3s", "Multus"], [s["name"] for s in review["steps"]])
        confirmation = self.recovery_confirmation(request)
        self.assertEqual(before, M._job(OPS.stored(), ident))
        resumed = self.call("resume", confirmation)
        self.assertEqual(("ready", 1, None, before["ref"]["deadline"]),
                         (resumed["phase"], resumed["step"], resumed["child"], resumed["expires"]))
        with self.assertRaises(ValueError):
            self.call("resume", confirmation)
        state = self.next(ident)
        self.assertEqual("waiting", state["phase"], state["message"])
        jobs = [j["ref"] for j in OPS.stored() if j["kind"] == "platform-upgrade"]
        self.assertCountEqual(["cdi", "cluster"], [j["component"] for j in jobs])
        self.assertEqual("host-check", next(j for j in jobs if j["component"] == "cluster")["phase"])

    def test_controller_stop_requires_exact_refusal_no_child_and_live_approval(self):
        _, request = self.controller_pause()
        item = M._job(OPS.stored(), request["id"])
        self.assertFalse(M.RECOVERY.eligible(item | {"message": item["message"] + " Other failure."}))
        self.assertFalse(M.RECOVERY.eligible(item | {"ref": item["ref"] | {"child": "uncertain"}}))
        self.assertFalse(M.RECOVERY.eligible(item | {"ref": item["ref"] | {"idx": 2}}))
        self.assertFalse(M.RECOVERY.eligible(item | {"cancel_request": True}))
        confirmation = self.recovery_confirmation(request)
        with patch.object(M.time, "time", return_value=item["ref"]["deadline"]):
            with self.assertRaisesRegex(ValueError, "no longer authorizes"):
                self.call("resume", confirmation)

    def test_controller_preflight_stops_before_cdi_and_distinguishes_first_install(self):
        data, body = self.controller_plan()
        self.chart["metadata"]["labels"].clear()
        draft = self.review()
        self.assertNotIn("id", draft)
        self.assertIn("verify who installed", draft["blocked"][0]["reason"])
        with self.assertRaisesRegex(ValueError, "verify who installed"):
            self.call("start", body)
        self.assertFalse(any(j["kind"] == "platform-upgrade" for j in OPS.stored()))
        del data[self.chart_path]
        self.assertIn("Another tool", self.review()["blocked"][0]["reason"])
        del data["/apis/upgrade.cattle.io/v1"]
        self.assertIn("id", self.review())
        with self.assertRaisesRegex(ValueError, "removed"):
            COMPONENTS.review_controller(recovery=True)
        with patch.object(COMPONENTS, "kget", side_effect=HTTPError("", 403, "Forbidden", {}, None)):
            with self.assertRaisesRegex(ValueError, "cluster access"):
                COMPONENTS.review_controller()

    def test_controller_confirmation_rechecks_identity_health_plans_and_prior_jobs(self):
        data, request = self.controller_pause(legacy=False)
        confirmation = self.recovery_confirmation(request)
        with patch.dict(self.chart["metadata"], uid="changed"):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.call("resume", confirmation)
        with patch.dict(self.chart["metadata"]["labels"], {"app.kubernetes.io/managed-by": "Helm"}):
            with self.assertRaisesRegex(ValueError, "Another tool"):
                self.call("resume", confirmation)
        with patch.dict(self.deploy["status"], readyReplicas=0):
            with self.assertRaisesRegex(ValueError, "not ready"):
                self.call("resume", confirmation)
        with patch.dict(data, {COMPONENTS.PLANS + "/homestead-agent": {"metadata": {}}}):
            with self.assertRaisesRegex(ValueError, "earlier Kubernetes"):
                self.call("resume", confirmation)
        job = {"metadata": {"labels": {"upgrade.cattle.io/node": "one", "upgrade.cattle.io/plan": "homestead-server"}}}
        with patch.dict(data, {"/apis/batch/v1/namespaces/system-upgrade/jobs": {"items": [job]}}):
            with self.assertRaisesRegex(ValueError, "current Kubernetes"):
                self.call("resume", confirmation)
        with patch.dict(self.live["parts"], cdi="v1.66.1"):
            with self.assertRaises(ValueError):
                self.call("resume", confirmation)
        with OPS.transaction() as txn:
            child = next(j for j in txn.items if j["kind"] == "platform-upgrade")
            child["ref"]["move_step"] = 1
            txn.save()
        with self.assertRaisesRegex(ValueError, "confirm the completed"):
            self.call("resume", confirmation)
        self.assertEqual("paused", M.status(request["id"])["phase"])

    def test_dev40_probe_pause_recovers_after_release_without_repeating_first_restart(self):
        from test_os_canary import probe
        request = self.monitoring(real_probe=True)
        ident = request["id"]
        with OPS.transaction() as txn:
            item = M._job(txn.items, ident)
            item["ref"]["stage"] = "paused"
            obs = item["ref"]["observation"]
            obs.pop("probe_required")
            obs.pop("probe_ready_uid")
            item["message"] = ("Move paused. the canary failed its checks: the node probe on one is not Ready. "
                               "The other hosts were left as they are Cancel the remaining steps to start a new review.")
            txn.save()
        self.live["homestead"] = "2.9.1-dev.41"
        view = {}
        M.job_view(item, view)
        self.assertTrue(view["move"]["review_recovery"])
        self.assertIn("node probe on one", view["message"])
        for message in [item["message"].replace("one is", "two is"), item["message"]+" other",
                        item["message"].replace("node probe", "host")]:
            self.assertFalse(M.RECOVERY.eligible(dict(item, message=message)))
        self.probes.clear()
        with self.assertRaisesRegex(ValueError, "not Ready"):
            self.call("recovery", request)
        self.probes.append(probe("new", int(M.time.time()), True))
        self.assertTrue(self.call("recovery", request)["probe_ready"])
        confirmation = self.recovery_confirmation(request)
        self.probes[:] = [probe("replacement", int(M.time.time()), True)]
        with self.assertRaisesRegex(ValueError, "changed"):
            self.call("resume", confirmation)
        confirmation = self.recovery_confirmation(request)
        self.alerts.append(dict(key="disk", severity="critical", since=M.time.time(), title="disk problem"))
        with self.assertRaisesRegex(ValueError, "warning"):
            self.call("resume", confirmation)
        self.alerts.clear()
        self.assertEqual("observing", self.call("resume", confirmation)["phase"])
        self.assertEqual("observing", self.next(ident)["phase"])
        after = M._job(OPS.stored(), ident)["ref"]
        self.assertEqual(obs["since"], after["observation"]["since"])
        self.assertEqual(item["ref"]["deadline"], after["deadline"])
        self.assertEqual(1, sum(j["kind"] == "os-rollout" for j in OPS.stored()))
        self.assertEqual("three", self.call("skip-wait/review", request)["next_host"])

    def test_new_probe_stop_does_not_bypass_a_critical_alert(self):
        request = self.monitoring(real_probe=True)
        self.probes[0]["status"]["conditions"][0]["status"] = "False"
        self.assertEqual("paused", self.next(request["id"])["phase"])
        self.probes[0]["status"]["conditions"][0]["status"] = "True"
        self.assertTrue(self.call("recovery", request)["probe_ready"])
        self.events.append(dict(id=11, at=int(M.time.time()), phase="raised", severity="critical",
                                key="host:one", title="host fault"))
        with self.assertRaisesRegex(ValueError, "host fault"):
            self.call("recovery", request)

    def test_skip_reviews_the_running_wait_after_an_app_update_and_dispatches_only_once(self):
        request = self.monitoring()
        ident = request["id"]
        self.live["homestead"] = "2.9.1-dev.39"
        before = M._job(OPS.stored(), ident)
        view = {}
        M.job_view(before, view)
        review = self.call("skip-wait/review", request)
        self.assertEqual(view["move"]["monitoring_until"], review["until"])
        self.assertEqual("Restart three", review["steps"][0]["name"])
        self.assertEqual(before, M._job(OPS.stored(), ident))
        self.assertEqual("observing", self.next(ident)["phase"])
        confirmation = dict(request, token=review["token"], expires=review["expires"], confirm=True)
        for bad in [dict(confirm=False), dict(token="stale"), dict(expires=1), dict(idx=2)]:
            with self.assertRaises(ValueError):
                self.call("skip-wait", confirmation | bad)
        with self.assertRaises(ValueError):
            self.call("resume", confirmation)
        self.assertEqual("ready", self.call("skip-wait", confirmation)["phase"])
        after = M._job(OPS.stored(), ident)
        self.assertEqual(1, after["ref"]["idx"])
        self.assertIn("skipped", after["message"])
        for key in ["deadline", "observation"]:
            self.assertEqual(before["ref"][key], after["ref"][key])
        with self.assertRaises(ValueError):
            self.call("skip-wait", confirmation)
        self.assertEqual(1, sum(j["kind"] == "os-rollout" for j in OPS.stored()))
        self.assertEqual("waiting", self.next(ident)["phase"])
        self.assertEqual("three", ROLL._load()["rollout"]["nodes"][0])
        self.assertEqual(2, sum(j["kind"] == "os-rollout" for j in OPS.stored()))

    def test_skip_rechecks_pending_alerts_repairs_and_host_health_at_confirmation(self):
        request = self.monitoring()
        review = self.call("skip-wait/review", request)
        confirmation = dict(request, token=review["token"], expires=review["expires"], confirm=True)
        self.health.side_effect = ValueError("Storage is still recovering")
        with self.assertRaisesRegex(ValueError, "still recovering"):
            self.call("skip-wait", confirmation)
        self.health.side_effect = None
        with patch.object(ROLL.CANARY, "checks", return_value="Not ready"):
            with self.assertRaisesRegex(ValueError, "Not ready"):
                self.call("skip-wait", confirmation)
        alert = dict(id=11, at=int(M.time.time()), since=M.time.time(), phase="raised",
                     severity="degraded", key="health:Volume:nas-data", title="nas-data")
        self.alerts.append(alert)
        with self.assertRaisesRegex(ValueError, "still checking"):
            self.call("skip-wait", confirmation)
        self.events.append(alert)
        with self.assertRaisesRegex(ValueError, "repairing"):
            self.call("skip-wait", confirmation)
        self.alerts.clear()
        with self.assertRaisesRegex(ValueError, "history changed"):
            self.call("skip-wait", confirmation)
        self.events.append(dict(alert, severity="critical", id=12))
        with self.assertRaisesRegex(ValueError, "nas-data"):
            self.call("skip-wait", confirmation)
        self.assertEqual("paused", self.next(request["id"])["phase"])
        with self.assertRaises(ValueError):
            self.call("skip-wait/review", request)

    def test_skip_rejects_an_expired_wait_and_a_cancelled_move(self):
        request = self.monitoring()
        review = self.call("skip-wait/review", request)
        with patch.object(M.time, "time", return_value=review["until"]):
            with self.assertRaises(ValueError):
                self.call("skip-wait/review", request)
        self.call("cancel", request)
        with self.assertRaises(ValueError):
            self.call("skip-wait", dict(request, token=review["token"], expires=review["expires"], confirm=True))

    def test_recovered_monitoring_requires_separate_skip_and_preserves_the_alert_cursor(self):
        request = self.paused_monitoring(legacy=True)
        self.live["homestead"] = "2.9.1-dev.38"
        recovery = self.recovery_confirmation(request)
        self.call("resume", recovery)
        self.live["homestead"] = "2.9.1-dev.39"
        with self.assertRaises(ValueError):
            self.call("skip-wait", recovery)
        review = self.call("skip-wait/review", request)
        self.assertEqual("three", review["next_host"])
        confirmation = dict(request, token=review["token"], expires=review["expires"], confirm=True)
        with patch.object(ROLL, "settings", return_value=ROLL.settings() | {"soak_h":0}):
            with self.assertRaisesRegex(ValueError, "observation period"):
                self.call("skip-wait", confirmation)
        cursor = M._job(OPS.stored(), request["id"])["ref"]["observation"]["log_read"]
        self.assertEqual("ready", self.call("skip-wait", confirmation)["phase"])
        ref = M._job(OPS.stored(), request["id"])["ref"]
        self.assertEqual(cursor, ref["observation"]["log_read"])
        self.assertEqual("2.9.1-dev.39", ref["plan"]["steps"][0]["spec"]["homestead"])

    def test_recovery_after_leader_handoff_and_a_busy_store_poll(self):
        request = self.paused_monitoring(legacy=True)
        ident = request["id"]
        self.live["homestead"] = "2.9.1-dev.38"
        with OPS.transaction() as txn:
            item = M._job(txn.items, ident)
            original = copy.deepcopy(item["ref"])
            OPS._note(item, "running", item["progress"], item["message"])
            OPS._finish(item, "running", item["progress"],
                        "Status temporarily unavailable: The shared job store is busy, so no job was started")
            txn.save()
        saved = M._job(OPS.stored(), ident)
        view = {}
        M.job_view(saved, view)
        self.assertTrue(view["move"]["review_recovery"])
        self.assertNotIn("store is busy", view["message"])
        for bad in ({"p": 0}, {"s": "cancelled"}, {"output": True}, {"m": "Uncertain dispatch"}):
            other = copy.deepcopy(saved)
            other["history"][-2].update(bad)
            self.assertFalse(M.RECOVERY.eligible(other))
        with patch.object(ROLL, "own_node", return_value=original["observation"]["name"]):
            confirmation = self.recovery_confirmation(request)
            self.assertEqual("observing", self.call("resume", confirmation)["phase"])
        result = M._job(OPS.stored(), ident)["ref"]
        self.assertEqual(original["observation"]["since"], result["observation"]["since"])
        self.assertEqual(original["deadline"], result["deadline"])
        self.assertEqual(1, sum(j["kind"] == "os-rollout" for j in OPS.stored()))

    def test_paused_poll_never_waits_on_recovery_lock_but_expires_as_before(self):
        request = self.paused_monitoring(legacy=True)
        item = M._job(OPS.stored(), request["id"])
        with patch.object(POLICY, "POLICY_LOCK") as lock:
            lock.__enter__.side_effect = TimeoutError("shared job store is busy")
            self.assertEqual(("running", item["progress"], item["message"]), M.resolve(item))
            with patch.object(M.time, "time", return_value=item["ref"]["deadline"]):
                self.assertEqual("cancelled", M.resolve(item)[0])
            lock.__enter__.assert_not_called()

    def test_leader_before_first_restart_and_changed_monitoring_settings_still_block(self):
        draft, body = self.rolling_plan()
        with patch.object(ROLL, "own_node", return_value=draft["first_host"]["name"]):
            with self.assertRaisesRegex(ValueError, "coordinates updates"):
                self.call("start", body)
        self.assertFalse(any(j["kind"] == "os-rollout" for j in OPS.stored()))

    def test_recovery_requires_the_approved_first_host_preference_and_wait(self):
        request = self.paused_monitoring()
        confirmation = self.recovery_confirmation(request)
        for settings, reason in [({"canary":"three"}, "first host setting"), ({"soak_h":0}, "observation period")]:
            with patch.object(ROLL, "settings", return_value=ROLL.settings() | settings):
                with self.assertRaisesRegex(ValueError, reason):
                    self.call("resume", confirmation)
        self.assertEqual("paused", self.next(request["id"])["phase"])

    def release_pause(self, index=1):
        draft, body = self.rolling_plan()
        self.call("start", body)
        ident = draft["id"]
        for i, step in enumerate(draft["steps"][:index + 1]):
            child = self.next(ident)["child"]
            self.hosts[step["node"]] = [step["to"], step["version"]]
            state = ROLL._load()
            state["rollout"]["status"] = "succeeded"
            ROLL._save(state)
            with OPS.transaction() as txn:
                OPS._finish(next(j for j in txn.items if j["id"] == child), "succeeded", 100, "Restarted")
                txn.save()
            if i < index:
                self.assertEqual("observing", self.next(ident)["phase"])
                self.assertEqual("ready", self.next(ident)["phase"])
        self.health.side_effect = ValueError("Wait for all copies.")
        self.assertEqual("waiting", self.next(ident)["phase"])
        self.live["homestead"] = "2.9.1-dev.44"
        paused = self.next(ident)
        self.assertEqual("paused", paused["phase"], paused["message"])
        self.assertEqual(child, paused["child"])
        return {"id": ident}

    def test_release_during_second_restart_keeps_child_and_resumes_at_third_host(self):
        request = self.release_pause()
        ident = request["id"]
        before = M._job(OPS.stored(), ident)
        view = {}
        M.job_view(before, view)
        self.assertTrue(view["move"]["release_review"])
        with self.assertRaisesRegex(ValueError, "Wait for all copies"):
            self.call("recovery", request)
        self.health.side_effect = None
        review = self.call("recovery", request)
        self.assertEqual(["Restart one", "Restart three"], review["finished"])
        self.assertEqual("Restart two", review["steps"][0]["name"])
        self.assertFalse(review["monitor"])
        self.assertEqual(before, M._job(OPS.stored(), ident))
        confirmation = self.recovery_confirmation(request)
        self.live["homestead"] = "2.9.1-dev.45"
        with self.assertRaises(ValueError):
            self.call("resume", confirmation)
        self.live["homestead"] = review["release"]
        self.health.side_effect = ValueError("Wait for all copies.")
        with self.assertRaisesRegex(ValueError, "Wait for all copies"):
            self.call("resume", confirmation)
        self.health.side_effect = None
        resumed = self.call("resume", confirmation)
        self.assertEqual(("waiting", before["ref"]["child"], before["ref"]["deadline"]),
                         (resumed["phase"], resumed["child"], resumed["expires"]))
        with self.assertRaises(ValueError):
            self.call("resume", confirmation)
        self.assertEqual("ready", self.next(ident)["phase"])
        self.assertEqual("waiting", self.next(ident)["phase"])
        self.assertEqual(["two"], ROLL._load()["rollout"]["nodes"])
        self.assertEqual(3, sum(j["kind"] == "os-rollout" for j in OPS.stored()))

    def test_release_review_rechecks_child_and_inventory(self):
        request = self.release_pause()
        self.health.side_effect = None
        confirmation = self.recovery_confirmation(request)
        with patch.dict(self.hosts, two=["7.0.0-39-generic", "7.0.0-39.39"]):
            with self.assertRaises(ValueError):
                self.call("resume", confirmation)
        with OPS.transaction() as txn:
            M._job(txn.items, request["id"])["ref"]["child"] = "different"
            txn.save()
        with self.assertRaisesRegex(ValueError, "confirm the completed update"):
            self.call("resume", confirmation)

    def test_release_after_first_restart_still_requires_monitoring(self):
        request = self.release_pause(0)
        self.health.side_effect = None
        self.assertTrue(self.call("recovery", request)["monitor"])
        self.call("resume", self.recovery_confirmation(request))
        self.assertEqual("observing", self.next(request["id"])["phase"])

    def test_existing_move_after_app_update_reviews_recovery_and_keeps_the_original_wait(self):
        request = self.paused_monitoring(legacy=True)
        ident = request["id"]
        with patch.object(OPS, "MAX_OPERATIONS", 0), OPS.transaction() as txn:
            txn.save()
        before = M._job(OPS.stored(), ident)
        self.live["homestead"] = "2.9.1-dev.37"
        security = dict(id=13, at=int(M.time.time()), phase="raised", severity="degraded",
                        key="hostos:two:security", title="two has 10 security updates")
        self.events.append(security)
        self.alerts.append(security)
        view = {}
        M.job_view(before, view)
        self.assertTrue(view["move"]["review_recovery"])
        self.assertNotIn("25 times", view["message"])
        result = self.call("recovery", request)
        self.assertEqual(["nas-data"], result["recovered"])
        self.assertEqual([security["title"]], result["security"])
        self.assertEqual(self.live["homestead"], result["release"])
        self.assertEqual(before, M._job(OPS.stored(), ident))
        confirmation = self.recovery_confirmation(request)
        self.assertEqual("observing", self.call("resume", confirmation)["phase"])
        with self.assertRaises(ValueError):
            self.call("resume", confirmation)
        self.assertEqual("observing", self.next(ident)["phase"])
        after = M._job(OPS.stored(), ident)
        M._check_live(after["ref"], 1)
        self.assertEqual(before["ref"]["deadline"], after["ref"]["deadline"])
        self.assertEqual(before["ref"]["observation"]["since"], after["ref"]["observation"]["since"])
        self.assertEqual(1, sum(j["kind"] == "os-rollout" for j in OPS.stored()))
        self.events.append(dict(self.events[1], id=14))
        self.assertEqual("paused", self.next(ident)["phase"])

    def test_resume_checks_again_and_never_advances_an_unverified_host(self):
        request = self.paused_monitoring()
        confirmation = self.recovery_confirmation(request)
        for bad in [dict(confirm=False),dict(expires=1),dict(token="wrong"),dict(idx=2)]:
            with self.assertRaises(ValueError):
                self.call("resume", confirmation | bad)
        self.health.side_effect = ValueError("Storage is still recovering")
        with self.assertRaisesRegex(ValueError, "still recovering"):
            self.call("resume", confirmation)
        self.health.side_effect = None
        self.alerts.append(self.events[1])
        with self.assertRaisesRegex(ValueError, "nas-data"):
            self.call("resume", confirmation)
        self.alerts.clear()
        self.events.append(dict(self.events[1], id=13, key="health:Host:two", title="Offline"))
        with self.assertRaisesRegex(ValueError, "Offline"):
            self.call("resume", confirmation)
        self.events.pop()
        self.events.pop()
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            self.call("resume", confirmation)
        self.assertEqual("paused", self.next(request["id"])["phase"])
        self.assertEqual(1, sum(j["kind"] == "os-rollout" for j in OPS.stored()))

    def test_resume_after_the_original_wait_dispatches_only_the_second_host(self):
        request = self.paused_monitoring()
        ident = request["id"]
        self.live["homestead"] = "2.9.1-dev.37"
        with patch.object(M.time, "time", return_value=M.time.time() + 86500):
            self.call("resume", self.recovery_confirmation(request))
            self.assertEqual("ready", self.next(ident)["phase"])
            self.assertEqual("waiting", self.next(ident)["phase"])
            run = ROLL._load()["rollout"]
            self.assertEqual(["three"], run["nodes"])
            M.KERNEL.authorize(run, "three", restarting=True)
            self.assertEqual(2, sum(j["kind"] == "os-rollout" for j in OPS.stored()))

    def test_recovery_rejects_inventory_changes_expired_approvals_and_unconfirmed_dispatch(self):
        request = self.paused_monitoring()
        confirmation = self.recovery_confirmation(request)
        self.events.append(dict(self.events[-1], id=13))
        with self.assertRaisesRegex(ValueError, "changed"):
            self.call("resume", confirmation)
        with patch.dict(self.hosts, {"three": ["7.0.0-39-generic", "7.0.0-39.39"]}):
            with self.assertRaisesRegex(ValueError, "installed versions"):
                self.call("recovery", request)
        with patch.object(M.time, "time", return_value=M.time.time() + 2 * 86400):
            with self.assertRaisesRegex(ValueError, "authorizes"):
                self.call("recovery", request)
        with OPS.transaction() as txn:
            ref = M._job(txn.items, request["id"])["ref"]
            ref["observation"].pop("alert_stop")
            txn.save()
        with self.assertRaisesRegex(ValueError, "no longer"):
            self.call("recovery", request)

    def test_rolling_move_rejects_downgrades_wrong_revisions_and_a_changed_peer(self):
        draft, body = self.rolling_plan()
        self.hosts["two"] = ["7.0.0-45-generic", "7.0.0-45.45"]
        with self.assertRaises(ValueError):
            self.review()
        self.hosts["two"] = ["7.0.0-44-generic", "7.0.0-44.99"]
        with self.assertRaises(ValueError):
            self.review()
        self.hosts["two"] = ["7.0.0-44-generic", "7.0.0-44.44"]
        with self.assertRaisesRegex(ValueError, "differ"):
            self.call("start", body)
        self.assertEqual(2, len([s for s in self.review()["steps"] if s["part"] == "kernel"]))

    def test_single_host_reuses_ha_platform_only_through_the_reviewed_disk_gate(self):
        data, body = self.conditional_plan(validated=True, single=True)
        with self.assertRaisesRegex(ValueError, "low disk space"):
            self.call("start", body)
        self.call("start", dict(body, accept_disk_risk=True))
        first = self.next(body["id"])
        self.assertEqual("waiting", first["phase"], first["message"])
        self.settle(first["child"], next(j["ref"]["plan"]["steps"][0] for j in OPS.stored() if j["id"] == body["id"]))
        data[M.CONDITIONAL.LH+"nodes"]["items"][0]["status"]["diskStatus"]["data"]["storageAvailable"] = 0
        self.assertEqual("paused", self.next(body["id"])["phase"])

    def test_conditional_consent_and_disk_checks_survive_until_dispatch(self):
        data, body = self.conditional_plan(validated=True)
        with self.assertRaisesRegex(ValueError, "low disk space"):
            self.call("start", body)
        body["accept_disk_risk"] = True
        disk = data[M.CONDITIONAL.LH+"nodes"]["items"][1]["status"]["diskStatus"]["data"]
        available = disk["storageAvailable"]
        disk["storageAvailable"] = 0
        with self.assertRaisesRegex(ValueError, "free space"):
            self.call("start", body)
        disk["storageAvailable"] = available
        self.call("start", body)
        disk["storageAvailable"] = 0
        self.assertEqual("paused", self.next(body["id"])["phase"])
        self.assertFalse(self.submitted)

    def test_conditional_signed_move_is_scoped_to_one_approved_plan(self):
        data, body = self.conditional_plan()
        with self.assertRaisesRegex(ValueError, "untested"):
            self.call("start", dict(body, accept_untested=False, accept_disk_risk=True))
        self.call("start", dict(body, accept_disk_risk=True))
        steps = next(j["ref"]["plan"]["steps"] for j in OPS.stored() if j["id"] == body["id"])
        for step in steps:
            result = self.next(body["id"])
            self.assertEqual("waiting", result["phase"], result["message"])
            self.settle(result["child"], step)
            state = self.next(body["id"])
        self.assertEqual("complete", state["phase"])
        self.assertIn("Conditional", state["message"])
        self.assertEqual(POLICY.POLICIES["validated"], POLICY.settings())
        self.assertFalse(M.COMBINATIONS.rows(POLICY.combination_catalog()))

    def test_a_move_is_reviewed_from_the_signed_list_when_the_built_in_one_is_newer_or_the_same(self):
        unsigned = {k: v for k, v in self.answer.items() if k != "signature"}
        for name, built_in in (("same", unsigned), ("newer", newer("2026-12-08T00:00:00Z"))):
            with self.subTest(name), patch.object(POLICY.BUNDLED, "LIST", built_in):
                self.assertEqual(self.target, self.review()["target_pin"])
        with patch.object(POLICY.BUNDLED, "LIST", newer("2026-12-08T00:00:00Z", platform_addons={
                "multus": [{"version": self.target["parts"]["multus"], "status": "bad"}]})):
            with self.assertRaises(ValueError):
                self.review()

    def test_managed_move_does_not_accept_the_storage_modes_native_confirmation(self):
        self.live["parts"]["longhorn"] = "v1.12.0"
        self.target["parts"] = dict(self.live["parts"], longhorn="v1.13.0")
        self.target["id"] = M.COMBINATIONS.identity(self.target)
        with patch.object(POLICY, "current", return_value=(signed(newer(static_combinations=[self.target])), "downloaded")):
            with self.assertRaisesRegex(ValueError, "Longhorn update separately"):
                self.review()
        self.assertFalse(OPS.stored())

    def custom_mode(self):
        return self.enterContext(patch.object(POLICY, "settings", return_value=POLICY.POLICIES["custom"]))

    def test_latest_strategy_offers_only_a_complete_forward_route_and_pins_approval(self):
        POLICY.save_settings({"policy": "latest"})
        self.assertEqual("latest", POLICY.preferences()["strategy"])
        with self.assertRaisesRegex(ValueError, "strategy changed"):
            self.call("preview", {"choices": True})
        selected = self.call("preview", {"latest": True})["latest"]
        partial = copy.deepcopy(selected)
        partial["parts"]["multus"] = self.live["parts"]["multus"]
        with self.assertRaisesRegex(ValueError, "latest stable"):
            self.call("preview", {"custom":partial})
        draft = self.call("preview", {"custom":selected})
        self.assertEqual("latest", draft["strategy"])
        POLICY.save_settings({"policy":"custom"})
        self.assertEqual("custom", POLICY.preferences()["strategy"])
        with self.assertRaisesRegex(ValueError, "strategy changed"):
            self.accept(draft)
        POLICY.save_settings({"policy":"latest"})
        self.live["parts"] = selected["parts"]
        self.assertIsNone(self.call("preview", {"latest":True})["latest"])
        POLICY.save_settings({"policy":"validated"})
        self.assertEqual("validated", POLICY.preferences()["strategy"])
        self.assertFalse(self.submitted)

    def test_custom_latest_and_individual_versions_never_masquerade_as_signed(self):
        with self.assertRaisesRegex(ValueError, "Custom updates are off"):
            self.call("preview", {"choices":True})
        self.custom_mode()
        def releases(key):
            choices = [self.target["parts"][key]]
            if key == "multus":
                choices.extend(["v4.3.120", "v4.3.119", "v4.3.122-rc1", "v5.0.1"])
            return choices, ""
        self.enterContext(patch.object(COMPONENTS, "releases", side_effect=releases))
        choices = self.call("preview", {"choices":True})
        self.assertEqual(self.target["id"], choices["tested"]["tested_id"])
        self.assertEqual("v4.3.120", choices["latest"]["parts"]["multus"])
        tested = self.call("preview", {"custom":choices["tested"]})
        self.assertNotIn("untested", tested["target_pin"])
        self.assertEqual(self.target["id"], tested["target_id"])
        picked = copy.deepcopy(choices["latest"])
        picked["parts"]["multus"] = "v4.3.119"
        draft = self.call("preview", {"custom":picked})
        self.assertTrue(draft["target_pin"]["untested"])
        self.assertIsNone(draft["steps"][-1]["combination"])
        with self.assertRaisesRegex(ValueError, "final versions"):
            self.accept(draft)
        self.call("start", dict(id=draft["id"], checksum=draft["checksum"], confirm=True,
                                accept_untested=True, accept_destination=True))
        for step in draft["steps"]:
            pending = self.next(draft["id"])
            self.assertEqual("waiting", pending["phase"], pending["message"])
            self.settle(pending["child"], step)
            state = self.next(draft["id"])
        self.assertEqual("succeeded", state["status"], state)
        self.assertEqual(picked["parts"], self.live["parts"])
        self.assertEqual("custom", POLICY.settings()["platform"])

    def test_custom_rejects_invented_releases_downgrades_and_policy_changes(self):
        mode = self.custom_mode()
        choice = self.call("preview", {"choices":True})["latest"]
        for changed in ({"parts":{}}, {"parts":dict(choice["parts"], multus="v4.3.999")},
                        {"parts":dict(choice["parts"], multus="v4.3.100")},
                        {"tested_id":"forged"}, {"kernel":["bogus","1"]}, {"steps":[]}):
            with self.subTest(change=changed), self.assertRaises(ValueError):
                self.call("preview", {"custom": choice | changed})
        draft = self.call("preview", {"custom":choice})
        mode.return_value = POLICY.POLICIES["validated"]
        with self.assertRaisesRegex(ValueError, "Custom updates are off"):
            self.accept(draft)
        self.assertFalse(self.submitted)

    def test_custom_rolling_uses_common_kernel_and_retains_guarded_destination(self):
        self.rolling_plan()
        self.custom_mode()
        packages = {("7.0.0-44-generic","7.0.0-44.44")}
        def available(name):
            return packages if name == "two" else packages | {("7.0.0-48-generic","7.0.0-48.48")}
        self.enterContext(patch.object(M.CUSTOM, "packages", side_effect=available))
        choices = self.call("preview", {"choices":True})
        self.assertIsNone(choices["current"])
        self.assertEqual([["7.0.0-44-generic","7.0.0-44.44"]], choices["kernels"])
        draft = self.call("preview", {"custom":choices["tested"]})
        self.assertEqual(3, len(draft["disks"]))
        self.assertEqual("kernel", draft["steps"][0]["part"])
        with self.assertRaisesRegex(ValueError, "low disk space"):
            self.accept(draft)
        self.call("start", dict(id=draft["id"],checksum=draft["checksum"],confirm=True,
                                accept_untested=True,accept_disk_risk=True,accept_restarts=True))
        self.assertEqual("waiting", self.next(draft["id"])["phase"])
        run = ROLL._load()["rollout"]
        self.assertEqual("any", run["kernel_policy"])
        self.assertEqual("7.0.0-44-generic", M.KERNEL.authorize(run,"one",restarting=True)["kernel"])
        packages.clear()
        with self.assertRaisesRegex(ValueError, "unavailable"):
            M.KERNEL.authorize(run,"one")

    def test_custom_kernel_requires_the_exact_package_family_on_each_host(self):
        records = "need linux-headers-generic\nneed linux-modules-extra-7.0.0-38-generic\n"
        records += "".join(f"linux-{kind}-7.0.0-44-generic 7.0.0-44.44\n"
                           for kind in ("image","modules","headers","modules-extra"))
        runner = SimpleNamespace(run=lambda *a, **kw:(records, ""))
        with patch.object(M.CUSTOM.HOST, "hostrun", runner):
            self.assertEqual({("7.0.0-44-generic","7.0.0-44.44")}, M.CUSTOM.packages("one"))
            records = records.rsplit(".",1)[0] + ".99\n"
            self.assertFalse(M.CUSTOM.packages("one"))

    def test_unapproved_draft_expires_without_blocking_the_cluster(self):
        draft = self.review()
        POLICY.require_idle_platform(OPS.stored(), OPS.TERMINAL)
        with patch.object(M.time, "time", return_value=draft["expires"]):
            result = self.next(draft["id"])
        self.assertEqual(("cancelled", "expired"), (result["status"], result["phase"]))
        self.assertIsNone(self.call("status")["operation"])
