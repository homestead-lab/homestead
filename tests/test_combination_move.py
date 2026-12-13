"""A managed move must authorize exactly one chain and survive a lost HTTP/dispatch reply."""
import copy
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_combination_move as M
import homestead_components as COMPONENTS
import homestead_operations as OPS
import homestead_validated as POLICY
from test_combinations import entry
from test_validated_versions import Store, T, newer, signed


class MoveTests(Store):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(OPS, "DATA_DIR", POLICY.DATA_DIR))
        self.enterContext(patch.dict(OPS.RESOLVERS, {M.KIND: M.resolve}))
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

    def test_reviewed_exception_is_private_and_each_change_has_its_own_durable_job_and_health_gate(self):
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

    def test_managed_move_does_not_accept_the_storage_modes_native_confirmation(self):
        self.live["parts"]["longhorn"] = "v1.12.0"
        self.target["parts"] = dict(self.live["parts"], longhorn="v1.13.0")
        self.target["id"] = M.COMBINATIONS.identity(self.target)
        with patch.object(POLICY, "current", return_value=(signed(newer(static_combinations=[self.target])), "downloaded")):
            with self.assertRaisesRegex(ValueError, "Longhorn update separately"):
                self.review()
        self.assertFalse(OPS.stored())

    def test_unapproved_draft_expires_without_blocking_the_cluster(self):
        draft = self.review()
        POLICY.require_idle_platform(OPS.stored(), OPS.TERMINAL)
        with patch.object(M.time, "time", return_value=draft["expires"]):
            result = self.next(draft["id"])
        self.assertEqual(("cancelled", "expired"), (result["status"], result["phase"]))
        self.assertIsNone(self.call("status")["operation"])
