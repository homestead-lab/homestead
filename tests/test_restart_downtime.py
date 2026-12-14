"""Reviewed downtime, using a fake Longhorn API. No live host operations."""
import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_power_jobs as JOBS
import homestead_restart_downtime as D


class DowntimeTests(unittest.TestCase):
    def setUp(self):
        self.setting = {"metadata": {"uid": "policy", "resourceVersion": "7"}, "value": D.STRICT}
        self.rep = {"metadata": {"uid": "rid"}, "spec": {"volumeName": "disk", "nodeID": "host", "diskID": "device",
                    "healthyAt": "yesterday"}, "status": {"currentState": "stopped"}}
        self.disk = {"metadata": {"uid": "vid"}, "status": {"state": "detached", "robustness": "unknown"},
                     "spec": {"numberOfReplicas": 1}}
        self.pvc = {"metadata": {"uid": "claim"}, "spec": {"volumeName": "disk"}, "status": {"phase": "Bound"}}
        self.v = {"name": "disk", "claim": "lab/win", "copies_wanted": 1, "state": "detached",
                  "detached": True, "last_copy_here": True, "risk": "unavailable"}
        self.plan = {"node": "host", "node_uid": "hid", "volumes": [self.v], "hold": [], "ready": False,
                     "requires_data_ack": True, "blockers": ["lab/win keeps one copy, on this host."]}
        self.pods = []
        self.writes = []
        self.accepted = D.review(self.read, self.plan, self.v)
        self.plan["downtime"] = {"disk": self.accepted}

    def read(self, path):
        if path == D.SETTING:
            return copy.deepcopy(self.setting)
        if path == D.LH + "/replicas":
            return {"items": [self.rep]}
        if path == D.LH + "/volumes/disk":
            return self.disk
        if "/persistentvolumeclaims/" in path:
            return self.pvc
        if path.endswith("/pods"):
            return {"items": self.pods}
        if "/deployments/" in path:
            return self.store
        raise AssertionError(path)

    def send(self, method, path, body, ctype):
        self.assertEqual((method, path, ctype), ("PATCH", D.SETTING, "application/merge-patch+json"))
        self.assertEqual(body["metadata"]["resourceVersion"], self.setting["metadata"]["resourceVersion"])
        self.assertEqual(body["metadata"]["uid"], "policy")
        self.writes.append(body["value"])
        self.setting.update(copy.deepcopy(body))
        self.setting["metadata"]["resourceVersion"] = str(7 + len(self.writes))

    def test_detached_needs_review_and_cannot_hide_another_stop(self):
        with patch.object(JOBS.POWER, "plan", side_effect=lambda *_: copy.deepcopy(self.plan)), patch.object(JOBS, "kget", self.read):
            _, _, reasons = JOBS.rollout_check("host")
            self.assertEqual(self.accepted, reasons[0]["downtime"])
            with self.assertRaises(ValueError):
                JOBS._unattended_plan("host", True)
            ok = JOBS._unattended_plan("host", False, reviewed_downtime={"disk": self.accepted})
            self.assertTrue(ok["ready"])
            self.assertFalse(ok.get("force"))
            self.plan["blockers"].append("quorum lost")
            with self.assertRaisesRegex(ValueError, "quorum"):
                JOBS._unattended_plan("host", True, reviewed_downtime={"disk": self.accepted})
        self.assertFalse(self.writes)

    def test_restart_rechecks_copy_and_restores_before_send_even_on_worker_handoff(self):
        D.allow_stopped(self.read, self.send, self.plan, "job")
        D.allow_stopped(self.read, self.send, self.plan, "job")
        with self.assertRaises(ValueError):
            D.allow_stopped(self.read, self.send, self.plan, "another")
        D.restore(self.read, self.send, self.plan, "another")
        self.assertEqual(self.writes, [D.STOPPED])
        D.restore(self.read, self.send, self.plan, "job", before_send=True)
        D.restore(self.read, self.send, self.plan, "job")
        self.assertEqual(self.writes, [D.STOPPED, D.STRICT])

    def test_policy_cannot_change_when_copy_replaced_failed_or_in_use(self):
        for target, key, changed in [(self.rep["metadata"], "uid", "other"), (self.rep["spec"], "failedAt", "now"),
                                    (self.rep["status"], "currentState", "running"), (self.disk["spec"], "nodeID", "host"),
                                    (self.setting, "value", "always-allow")]:
            with patch.dict(target, {key: changed}), self.assertRaises(ValueError):
                D.allow_stopped(self.read, self.send, self.plan, "job")
        self.pods.append({"spec": {"volumes": [{"persistentVolumeClaim": {"claimName": "win"}}]}})
        with self.assertRaises(ValueError):
            D.allow_stopped(self.read, self.send, self.plan, "job")
        self.assertFalse(self.writes)

    def test_new_consumer_after_drain_stops_restart_with_policy_already_restored(self):
        D.allow_stopped(self.read, self.send, self.plan, "job")
        self.rep["status"]["currentState"] = "running"
        with self.assertRaises(ValueError):
            D.restore(self.read, self.send, self.plan, "job", before_send=True)
        self.assertEqual(self.setting["value"], D.STRICT)

    def test_power_drain_changes_policy_only_between_detach_and_final_checks(self):
        self.plan.update(action="reboot", drain_pods=[], choices={})

        def power(node, action, drain, **options):
            self.assertFalse(options["force"])
            self.assertEqual(self.setting["value"], D.STRICT)
            options["hold"]()
            self.assertEqual(self.setting["value"], D.STOPPED)
            options["before_send"]()
            self.assertEqual(self.setting["value"], D.STRICT)
            return {}

        with patch.object(JOBS, "kget", self.read), patch.object(JOBS, "ksend", self.send), \
                patch.object(JOBS.OPS, "record_phase"), patch.object(JOBS, "_cordon_found", return_value={}), \
                patch.object(JOBS.NODE_ACTIONS, "node_power", side_effect=power), \
                patch.object(JOBS.POWER, "recheck_after_drain") as recheck:
            JOBS._run_power_job("job", self.plan)
            recheck.assert_called_once_with(self.plan)
        self.assertEqual(self.writes, [D.STOPPED, D.STRICT])

    def test_failed_restore_is_retried_by_leader_without_resending_power(self):
        D.allow_stopped(self.read, self.send, self.plan, "job")
        item = {"id": "job", "ref": {"plan": self.plan, "phase": "restoring-policy"}}
        with patch.object(JOBS, "kget", self.read), patch.object(JOBS.LEADER, "is_leader", return_value=True), \
                patch.object(JOBS, "_after_stop", return_value=("Policy restored", {})), \
                patch.object(JOBS.POWER, "_close_maintenance"), patch.object(JOBS.NODE_ACTIONS, "node_power") as power:
            with patch.object(JOBS, "ksend", side_effect=OSError("API unavailable")):
                self.assertEqual("running", JOBS.POWER.status(item)[0])
            with patch.object(JOBS, "ksend", self.send):
                self.assertEqual("failed", JOBS.POWER.status(item)[0])
            power.assert_not_called()
        self.assertEqual(self.writes, [D.STOPPED, D.STRICT])

    def test_replacement_worker_never_stops_or_restarts_a_changed_store(self):
        item = {"kind": "Deployment", "ns": "lab", "name": "store",
                "downtime": {"deployment_uid": "store", "generation": 2}}
        store = {"metadata": {"uid": "store", "generation": 3, "resourceVersion": "5",
                              "annotations": {D.HOLD.HELD_BY: "job", D.HOLD.HELD_AS: "1"}},
                 "spec": {"replicas": 0}}
        with patch.object(D.HOLD, "kget", return_value=store), patch.object(D.HOLD, "ksend") as send:
            self.assertEqual(D.HOLD.stop(item, "job")["was"], "1")
            for replicas in (1, 0):
                store["metadata"]["generation"] += 1
                store["spec"]["replicas"] = replicas
                with self.assertRaisesRegex(ValueError, "changed"):
                    D.HOLD.stop(item, "job")
                self.assertEqual(D.HOLD.restore([item], "job")[0], [])
            send.assert_not_called()

    def test_managed_store_must_be_idle_and_wait_then_detach(self):
        name, ns = D.STORE.NAME, D.STORE.NS
        key = f"Deployment/{ns}/{name}"
        self.plan["hold"] = [{"id": key, "options": ["move", "wait"], "default": "move", "kind": "Deployment",
                              "ns": ns, "name": name, "here": 1}]
        self.v.update(claim=f"{ns}/{name}", state="attached", detached=False)
        self.plan["blockers"] = [f"{ns}/{name} keeps one copy, on this host."]
        self.store = {"metadata": {"uid": "store", "generation": 2, "labels": {D.STORE.NAMES.key("managed"): "true"}},
                      "spec": {"replicas": 1, "template": {"spec": {"volumes": [{"persistentVolumeClaim": {"claimName": name}}]}}},
                      "status": {"readyReplicas": 1}}
        self.disk["status"].update(state="attached", robustness="healthy", currentNodeID="host")
        self.rep["status"]["currentState"] = "running"
        with patch.object(D.STORE, "_store_busy", return_value=True), self.assertRaisesRegex(ValueError, "backups"):
            D.review(self.read, self.plan, self.v)
        with patch.object(D.STORE, "_store_busy", return_value=False), patch.object(JOBS, "kget", self.read), \
                patch.object(JOBS.POWER, "plan", return_value=self.plan):
            consent = D.review(self.read, self.plan, self.v)
            ok = JOBS._unattended_plan("host", False, reviewed_downtime={"disk":consent})
        self.assertEqual(ok["choices"][key], "wait")
        self.assertEqual(ok["hold"][0]["downtime"]["deployment_uid"], "store")
        with self.assertRaises(ValueError):
            D.check_stopped(self.read, ok, "job")
        self.store["metadata"]["annotations"] = {D.HOLD.HELD_BY: "job", D.HOLD.HELD_AS: "1"}
        self.store["metadata"]["generation"] += 1
        self.store["spec"]["replicas"] = 0
        self.disk["status"].update(state="detached", currentNodeID="")
        self.rep["status"]["currentState"] = "stopped"
        D.allow_stopped(self.read, self.send, ok, "job")
        D.restore(self.read, self.send, ok, "job", before_send=True)
        self.assertEqual(self.writes, [D.STOPPED, D.STRICT])
