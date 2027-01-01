"""Through the MCP and admin request handlers, with a simulated host."""
import copy
from unittest import mock

import test_mcp as M
import homestead_managed_restart as GUARD
import homestead_power_jobs as POWER
from rebind import keep_bound


class RestartTests(M.Base):
    def setUp(self):
        super().setUp()
        keep_bound(self, POWER)
        POWER.kget = self.kget
        self.plan = dict(node="h1", node_uid="uid", boot_id="boot", action="reboot", ready=True, review_token="bound",
                         planned_outage=False, force=False, storage_unknown=False, requires_data_ack=True,
                         requires_blocker_ack=False, drain_blockers=[], maintenance={"local_storage": []}, cordoned=False,
                         blockers=[], warnings=["Check storage"], stranded=[], hold=[
                             dict(id="Deployment/lab/app", ns="lab", name="app", hosts=["h2"], options=["move", "wait"], default="move")],
                         volumes=[dict(name="pv", claim="lab/data", healthy_elsewhere=1, healthy_here=True,
                                       risk="single-copy", copies_wanted=2)])
        self.objects["/api/v1/nodes"] = {"items": [
            {"metadata": {"name": n}, "spec": {}, "status": {"conditions": [{"type":"Ready", "status":"True"}]}}
            for n in ["h1", "h2", "h3"]]}
        self.objects[GUARD.SHARES.LH + "volumes"] = {"items": [
            {"metadata": {"name": "pv"}, "spec": {}, "status": {"state": "attached", "robustness": "healthy"}}]}
        self.objects[GUARD.SHARES.LH + "engines"] = {"items": []}
        self.enterContext(mock.patch.object(POWER, "active_power_job", return_value=None))
        self.enterContext(mock.patch.object(POWER.POWER, "plan", side_effect=lambda *a, **kw: copy.deepcopy(self.plan)))
        self.jobs = self.enterContext(mock.patch.object(GUARD.OPS, "stored", return_value=[]))
        self.enterContext(mock.patch.object(GUARD.PORTS, "recent_stall", return_value=""))
        self.send = self.enterContext(mock.patch.object(POWER, "send_reviewed_power", return_value={
            "operation": {"id": "op1", "status": "queued", "ref": {"private": "internal"}}}))
        self.key = M.key(["read", "cluster:manage"], role="operator")

    def test_read_network_counters_for_one_host(self):
        import homestead_nodes as nodes
        row = {"node": "h1", "available": True, "ports": [{"name": "eth0", "tx_timeouts": 0}]}
        with mock.patch.object(nodes, "cached", return_value={"hosts": {"h1": row}}):
            answer = self.call("get_host_network", {"node": "h1"}, M.key(["read"]))
            self.assertEqual(answer["structuredContent"], row)
            other = self.call("get_host_network", {"node": "missing"}, M.key(["read"]))
            self.assertFalse(other["structuredContent"]["available"])

    def preview(self):
        return self.call("preview_host_restart", {"node": "h1"}, self.key)["structuredContent"]

    def args(self):
        row = self.preview()
        self.assertEqual(["lab/data"], row["one_copy_remaining"])
        self.assertEqual(["Deployment/lab/app"], row["move"])
        return {"node": "h1", "confirm": "h1", "review_token": row["review_token"], "accept_reduced_redundancy": True}

    def test_held_and_then_rechecked(self):
        row = self.call("restart_host", self.args(), self.key)["structuredContent"]
        self.assertEqual(row["status"], "pending_approval")
        self.send.assert_not_called()
        self.plan["review_token"] = "changed boot"
        result = M.REQUESTS.approve(row["request"], "operator1", "admin")
        self.assertNotEqual(result["status"], "done")
        self.send.assert_not_called()

    def test_unattended_admin_gets_the_existing_job_only(self):
        self.key.update(unattended=True, owner_role="admin")
        result = self.call("restart_host", self.args(), self.key)["structuredContent"]
        self.assertEqual(result["job"]["id"], "op1")
        self.assertNotIn("ref", result["job"])
        self.send.assert_called_once()
        plan, force = self.send.call_args.args
        self.assertFalse(force)
        self.assertTrue(plan["managed_restart"])
        self.assertTrue(self.send.call_args.kwargs["background"])
        self.assertEqual(plan["choices"], {"Deployment/lab/app": "move"})

    def store_on_other_host(self):
        d = POWER.DOWNTIME
        ns, name = d.STORE.NS, d.STORE.NAME
        claim = f"{ns}/{name}"
        self.plan.update(ready=False, blockers=[POWER.POWER.single_copy_blocker(claim)])
        self.plan["volumes"].append(dict(name="store", claim=claim, risk="unavailable", healthy_elsewhere=0,
            healthy_here=True, last_copy_here=True, copies_wanted=1, detached=False))
        self.objects[d.SETTING] = {"metadata":{"uid":"policy"}, "value":d.STRICT}
        self.objects[d.LH + "/replicas"] = {"items":[{"metadata":{"uid":"replica"},
            "spec":{"volumeName":"store", "nodeID":"h1", "diskID":"disk", "healthyAt":"yesterday"},
            "status":{"currentState":"running"}}]}
        disk = {"metadata":{"uid":"volume", "name":"store"}, "spec":{"numberOfReplicas":1},
                "status":{"state":"attached", "robustness":"healthy", "currentNodeID":"h3"}}
        self.objects[d.LH + "/volumes/store"] = disk
        self.objects[d.LH + "/volumes"]["items"].append(disk)
        base = f"/api/v1/namespaces/{ns}"
        self.objects[base + "/persistentvolumeclaims/" + name] = {"metadata":{"uid":"pvc"},
            "spec":{"volumeName":"store"}, "status":{"phase":"Bound"}}
        def owner(kind, uid, obj):
            return [dict(kind=kind, uid=uid, name=obj, controller=True, apiVersion="apps/v1")]
        volumes = [{"persistentVolumeClaim":{"claimName":name}}]
        pod = {"metadata":{"uid":"pod", "ownerReferences":owner("ReplicaSet","rs","store-rs")},
               "spec":{"nodeName":"h3", "volumes":volumes}, "status":{"phase":"Running",
               "conditions":[dict(type="Ready",status="True")]}}
        self.objects[base + "/pods"] = {"items":[pod]}
        apps = f"/apis/apps/v1/namespaces/{ns}"
        self.objects[apps + "/replicasets/store-rs"] = {"metadata":{"uid":"rs",
            "ownerReferences":owner("Deployment","dep",name)}}
        self.objects[apps + "/deployments/" + name] = {"metadata":{"uid":"dep","generation":2,
            "labels":{d.STORE.NAMES.key("managed"):"true"}}, "spec":{"replicas":1,
            "template":{"spec":{"volumes":volumes}}}, "status":{"readyReplicas":1}}
        self.busy = self.enterContext(mock.patch.object(d.STORE, "_store_busy", return_value=False))
        self.permission = self.enterContext(mock.patch.object(d, "require_permission"))
        self.key.update(unattended=True, owner_role="admin")
        return self.objects[base + "/pods"]["items"]

    def test_only_the_backup_service_waits_and_requires_separate_consent(self):
        pods = self.store_on_other_host()
        review = self.preview()
        self.assertTrue(review["ready"], review)
        self.assertEqual(review["store_pause"]["host"], "h3")
        args = self.args()
        self.assertTrue(self.call("restart_host", args, self.key)["isError"])
        args["accept_store_pause"] = True
        pods[0]["metadata"]["uid"] = "replacement"
        self.assertTrue(self.call("restart_host", args, self.key)["isError"])
        self.send.assert_not_called()
        result = self.call("restart_host", dict(self.args(), accept_store_pause=True), self.key)
        self.assertIn("job", result.get("structuredContent", {}), result)
        self.permission.assert_called_once()
        plan, force = self.send.call_args.args
        self.assertFalse(force)
        self.assertTrue(plan["managed_restart"])
        self.assertEqual(plan["choices"][review["store_pause"]["workload"]], "wait")
        self.assertEqual(plan["choices"]["Deployment/lab/app"], "move")
        self.assertEqual(plan["downtime"]["store"]["pod_uid"], "replacement")
        d = POWER.DOWNTIME
        store = self.objects[f"/apis/apps/v1/namespaces/{d.STORE.NS}/deployments/{d.STORE.NAME}"]
        store["metadata"]["generation"] += 2
        store["status"]["observedGeneration"] = store["metadata"]["generation"]
        self.assertFalse(d.store_returned(self.kget, plan))
        pods[0]["metadata"]["uid"] = "resumed"
        self.assertTrue(d.store_returned(self.kget, plan))
        self.objects[d.LH + "/volumes/store"]["status"]["state"] = "detached"
        self.assertFalse(d.store_returned(self.kget, plan))

    def test_pause_never_overrides_a_second_consumer_busy_job_or_other_blocker(self):
        pods = self.store_on_other_host()
        self.jobs.return_value = [{"kind":"os-rollout", "status":"running"}]
        self.assertFalse(self.preview()["ready"])
        self.jobs.return_value = []
        self.busy.return_value = True
        self.assertFalse(self.preview()["ready"])
        self.busy.return_value = False
        self.plan["blockers"].append("Another volume is unsafe")
        self.assertFalse(self.preview()["ready"])
        self.plan["blockers"].pop()
        pods.append(copy.deepcopy(pods[0]))
        self.assertFalse(self.preview()["ready"])
        pods.pop()
        pods[0]["metadata"]["ownerReferences"][0]["uid"] = "different"
        self.assertFalse(self.preview()["ready"])
        self.send.assert_not_called()

    def test_idle_disk_needs_its_own_consent_and_recheck(self):
        pods = self.store_on_other_host()
        pods.clear()
        d = POWER.DOWNTIME
        ns, name = d.STORE.NS, d.STORE.NAME
        self.objects[f"/api/v1/namespaces/{ns}/persistentvolumeclaims/unused"] = self.objects[
            f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{name}"]
        self.plan["volumes"][-1].update(claim=f"{ns}/unused", detached=True)
        self.plan["blockers"] = [POWER.POWER.single_copy_blocker(f"{ns}/unused")]
        self.objects[d.LH + "/volumes/store"]["status"].update(state="detached", robustness="unknown", currentNodeID="")
        self.objects[d.LH + "/replicas"]["items"][0]["status"]["currentState"] = "stopped"
        self.assertEqual(self.preview()["idle_disk"], f"{ns}/unused")
        args = self.args()
        self.assertTrue(self.call("restart_host", args, self.key)["isError"])
        args["accept_idle_disk"] = True
        pods.append({"spec":{"volumes":[{"persistentVolumeClaim":{"claimName":"unused"}}]}})
        self.assertTrue(self.call("restart_host", args, self.key)["isError"])
        pods.clear()
        self.send.assert_not_called()
        self.assertIn("job", self.call("restart_host", args, self.key)["structuredContent"])
        plan, force = self.send.call_args.args
        self.assertFalse(force)
        self.assertEqual(plan["choices"], {"Deployment/lab/app":"move"})
        self.assertNotIn("store_pause", plan)
        self.assertEqual(plan["downtime"]["store"]["claim"], f"{ns}/unused")

    def test_cannot_force_shutdown_or_hide_copy_risk(self):
        args = self.args()
        for override in ({"confirm": "h2"}, {"force": True}, {"action": "poweroff"}, {"accept_reduced_redundancy": False}):
            answer = self.call("restart_host", {**args, **override}, self.key)
            self.assertTrue(answer.get("isError"), answer)
        self.assertTrue(self.call("restart_host", args, M.key())["isError"])
        self.assertEqual(M.REQUESTS.pending_count(), 0)
        self.send.assert_not_called()

    def test_no_approval_on_expired_or_changed_reviews(self):
        args = self.args()
        with mock.patch.object(GUARD, "time") as clock:
            clock.time.return_value = int(args["review_token"].split(".")[0]) + GUARD.TTL + 1
            self.assertTrue(self.call("restart_host", args, self.key)["isError"])
        self.plan["volumes"][0]["claim"] = "lab/other"
        self.assertTrue(self.call("restart_host", args, self.key)["isError"])
        self.send.assert_not_called()

    def test_separate_local_consent_bound_to_review_and_checked_at_execution(self):
        self.key.update(unattended=True, owner_role="admin")
        rows = self.plan["maintenance"]["local_storage"]
        rows.extend([dict(pod="lab/app", kind="emptyDir (deleted by drain)", source="scratch"),
                     dict(pod="lab/app", kind="host-local path (not moved)", source="/dev/dri"),
                     dict(pod="longhorn-system/im", kind="host-local path (not moved)", source="/", instance_manager=True)])
        self.assertEqual(3, len(self.preview()["local_effects"]))
        args = self.args()
        self.assertTrue(self.call("restart_host", args, self.key)["isError"])
        args["accept_local_effects"] = True
        self.assertTrue(self.call("restart_host", dict(args, accept_reduced_redundancy=False), self.key)["isError"])
        rows[1]["source"] = "/dev/bus/usb"
        self.assertTrue(self.call("restart_host", args, self.key)["isError"])
        self.send.assert_not_called()
        fresh = {**self.args(), "accept_local_effects": True}
        self.assertEqual("op1", self.call("restart_host", fresh, self.key)["structuredContent"]["job"]["id"])
        self.send.assert_called_once()

    def test_persistent_storage_and_unknown_drivers_never_get_a_token(self):
        for kind, path in [("host-local path (not moved)", "/"), ("host-local path (not moved)", "/dev/dri/../sda"),
                           ("host-local PVC", "data"), ("external PVC (availability unverified)", "other")]:
            self.plan["maintenance"]["local_storage"] = [{"pod": "lab/app", "source": path, "kind":kind}]
            result = self.preview()
            self.assertNotIn("review_token", result)
            self.assertIn("lab/app", result["blockers"][0])

    def test_drain_blocker_is_named(self):
        self.plan["drain_blockers"] = [{"what":"One orphan record for lab/media"}]
        result = self.preview()
        self.assertNotIn("review_token", result)
        self.assertIn("One orphan record for lab/media", result["blockers"])

    def test_fail_closed(self):
        engines = self.objects[GUARD.SHARES.LH + "engines"]["items"]
        engines.append({"status": {"purgeStatus": {"a": {"isPurging": True}}}})
        self.assertFalse(self.preview()["ready"])
        engines.clear()
        for changes in ({"planned_outage": True}, {"storage_unknown": True}, {"drain_blockers": [{"id": "a"}]},
                        {"hold": [{"id":"a", "options":["wait"]}]}, {"maintenance": {"local_storage":[{}]}},
                        {"stranded": ["app"]}, {"boot_id": ""}, {"volumes":[dict(self.plan["volumes"][0], healthy_elsewhere=0)]}):
            with self.subTest(changes=changes), mock.patch.dict(self.plan, changes):
                self.assertNotIn("review_token", self.preview())
        self.jobs.return_value = [{"kind":"node-power", "status":"running"}]
        self.assertFalse(self.preview()["ready"])
        self.jobs.return_value = []
        self.objects[GUARD.SHARES.LH + "volumes"]["items"][0]["status"]["robustness"] = "degraded"
        self.assertFalse(self.preview()["ready"])
        self.objects.clear()
        self.assertFalse(self.preview()["ready"])
        self.send.assert_not_called()
