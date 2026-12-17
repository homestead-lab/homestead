"""Setting reservations from use for many apps: what is offered, what is left
out and why, the review, and the job that applies it one app at a time."""
import copy
import datetime
import io
import sys
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_requests as reserve
from rebind import keep_bound
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster


def setUpModule():
    # No cluster here: a read on the way to what a test checks fails at once, as on CI,
    # instead of looking the API server's name up (tests/fakes/kube.py no_cluster).
    unittest.enterModuleContext(no_cluster())


def deployment(name, ns="lab", containers=(("app", {}),), labels=None, generation=1, settled=True):
    return {"metadata": {"name": name, "namespace": ns, "labels": labels or {}, "generation": generation},
            "spec": {"replicas": 1, "template": {"spec": {"containers": [
                {"name": c, "resources": {"requests": dict(r)} if r else {}} for c, r in containers]}}},
            "status": {"observedGeneration": generation if settled else generation - 1,
                       "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1 if settled else 0}}


def statefulset(name, ns="lab", containers=(("app", {}),), replicas=1, strategy=None, partition=0, labels=None,
                ready=True, revision_pending=False, generation=1, owner=None, max_unavailable=None):
    """A StatefulSet as a list item from the API gives it: no kind. owner:
    (kind, name) of a controller that runs it, such as a database operator."""
    count = 1 if replicas is None else replicas
    strategy_spec = {}
    if strategy:
        strategy_spec["type"] = strategy
    if partition:
        strategy_spec["rollingUpdate"] = {"partition": partition}
    if max_unavailable is not None:
        strategy_spec.setdefault("rollingUpdate", {})["maxUnavailable"] = max_unavailable
    spec = {"template": {"spec": {"containers": [
        {"name": c, "resources": {"requests": dict(r)} if r else {}} for c, r in containers]}}}
    if replicas is not None:
        spec["replicas"] = replicas
    if strategy_spec:
        spec["updateStrategy"] = strategy_spec
    meta = {"name": name, "namespace": ns, "labels": labels or {}, "generation": generation, "resourceVersion": "100"}
    if owner:
        meta["ownerReferences"] = [{"apiVersion": "example.com/v1", "kind": owner[0], "name": owner[1], "controller": True}]
    return {"metadata": meta,
            "spec": spec,
            "status": {"observedGeneration": generation, "replicas": count,
                       "readyReplicas": count if ready else count - 1,
                       "updatedReplicas": 0 if revision_pending else count,
                       "currentRevision": "r1", "updateRevision": "r2" if revision_pending else "r1"}}


def copy_pod(i, node="n1", memory="400Mi", revision="r1", ready=True, unschedulable=False, name="postgres", ns="lab",
             unschedulable_for=120, nominated=None, overhead=None):
    """One copy of a StatefulSet: its pod, on a host or not yet. unschedulable_for:
    seconds since the scheduler said no host would take it."""
    conditions = [{"type": "Ready", "status": "True" if ready and node and not unschedulable else "False"}]
    if unschedulable:
        since = datetime.datetime.fromtimestamp(time.time() - unschedulable_for, datetime.timezone.utc)
        conditions.append({"type": "PodScheduled", "status": "False", "reason": "Unschedulable",
                           "lastTransitionTime": since.strftime("%Y-%m-%dT%H:%M:%SZ")})
    return {"metadata": {"namespace": ns, "name": f"{name}-{i}", "labels": {"controller-revision-hash": revision},
                         "ownerReferences": [{"kind": "StatefulSet", "name": name, "controller": True}]},
            "spec": {**({"nodeName": node} if node else {}), **({"overhead": overhead} if overhead else {}),
                     "containers": [{"name": "app", "resources": {"requests": {"memory": memory}}}]},
            "status": {"phase": "Running" if node and not unschedulable else "Pending", "conditions": conditions,
                       **({"nominatedNodeName": nominated} if nominated else {})}}


# What each container's week of use suggests: None when it has too few readings.
SUGGEST = {("lab", "paperless", "app"): ("60m", "480Mi"), ("lab", "frigate", "app"): ("180m", "528Mi"),
           ("lab", "web", "app"): ("20m", "64Mi"), ("lab", "web", "sidecar"): ("10m", "32Mi"),
           ("media", "jellyfin", "app"): ("240m", "1104Mi"), ("homestead", "homestead", "app"): ("100m", "256Mi"),
           ("lab", "unifi", "app"): None}


def usage(ns, name, container, requests=None, limits=None, tier=""):
    found = SUGGEST.get((ns, name, container))
    if not found:
        return {"samples": 96, "why": "A suggestion needs a day of readings; 96 of 288 so far."}
    cpu, memory = found
    return {"days": 7, "samples": 2016, "cpu_p95_m": 40, "mem_p95_mi": 380, "mem_max_mi": 500,
            "suggest": {"cpu": cpu, "memory": memory, "capped": [],
                        "cpu_now_m": int(reserve._quantity((requests or {}).get("cpu"), "cpu")),
                        "memory_now_mi": int(reserve._quantity((requests or {}).get("memory"), "memory") // 2 ** 20),
                        "differs": (requests or {}).get("cpu") != cpu or (requests or {}).get("memory") != memory}}


def managed(dep):
    if (dep["metadata"].get("labels") or {}).get("kustomize.toolkit.fluxcd.io/name"):
        return {"by": "Flux", "source": "Kustomization flux-system/apps", "detected": True}
    return {}


class RequestsTests(unittest.TestCase):
    def setUp(self):
        self.deps = {
            "lab/paperless": deployment("paperless"),
            "lab/frigate": deployment("frigate", containers=(("app", {"cpu": "50m", "memory": "128Mi"}),)),
            "lab/web": deployment("web", containers=(("app", {}), ("sidecar", {}))),
            "lab/settled": deployment("settled", containers=(("app", {"cpu": "20m", "memory": "64Mi"}),)),
            "lab/unifi": deployment("unifi"),
            "media/jellyfin": deployment("jellyfin", ns="media", labels={"kustomize.toolkit.fluxcd.io/name": "apps"}),
            "homestead/homestead": deployment("homestead", ns="homestead"),
            "kube-system/coredns": deployment("coredns", ns="kube-system"),
        }
        SUGGEST[("lab", "settled", "app")] = ("20m", "64Mi")
        self.sts, self.pods, self.node_list = {}, [], None
        self.sent, self.node_memory = [], "16Gi"
        keep_bound(self, reserve)   # put back what reserve.bind() sets
        reserve.bind(self.kget, self.ksend, usage, managed,
                     ("homestead", "homestead"), {"kube-system"}, lambda: True)

    def ksend(self, *a, **k):
        """Records each write. A StatefulSet patched gets a new generation and
        resourceVersion, as the API server gives them; its controller has not
        seen the new generation yet."""
        self.sent.append((a, k))
        if a[0] == "PATCH" and "/statefulsets/" in a[1]:
            ns, name = a[1].split("/namespaces/")[1].split("/statefulsets/")
            if f"{ns}/{name}" in self.sts:
                meta = self.sts[f"{ns}/{name}"]["metadata"]
                meta["generation"] += 1
                meta["resourceVersion"] = str(int(meta["resourceVersion"]) + 1)

    def kget(self, path):
        if path == "/apis/apps/v1/deployments":
            return {"items": [copy.deepcopy(d) for d in self.deps.values()]}
        if path == "/api/v1/nodes":
            if self.node_list is not None:
                return {"items": copy.deepcopy(self.node_list)}
            return {"items": [{"metadata": {"name": "n1"}, "spec": {},
                               "status": {"allocatable": {"cpu": "4", "memory": self.node_memory},
                                          "conditions": [{"type": "Ready", "status": "True"}]}}]}
        if path == "/api/v1/pods":
            return {"items": copy.deepcopy(self.pods)}
        if path.startswith("/api/v1/namespaces/") and path.endswith("/pods"):
            ns = path.split("/")[4]
            return {"items": [copy.deepcopy(p) for p in self.pods if p["metadata"]["namespace"] == ns]}
        if path == "/apis/apps/v1/statefulsets":
            return {"items": [copy.deepcopy(s) for s in self.sts.values()]}
        if "/statefulsets/" in path:
            ns, name = path.split("/namespaces/")[1].split("/statefulsets/")
            if f"{ns}/{name}" not in self.sts:
                raise urllib.error.HTTPError(path, 404, "not found", {}, io.BytesIO())
            return copy.deepcopy(self.sts[f"{ns}/{name}"])
        ns, name = path.split("/namespaces/")[1].split("/deployments/")
        if f"{ns}/{name}" not in self.deps:
            raise urllib.error.HTTPError(path, 404, "not found", {}, io.BytesIO())
        return copy.deepcopy(self.deps[f"{ns}/{name}"])

    def test_apps_reserving_nothing_are_ticked_and_others_are_offered_unticked(self):
        plan = reserve.plan()
        chosen = {a["id"]: a["chosen"] for a in plan["apps"]}
        self.assertEqual({"lab/paperless": True, "lab/web": True, "lab/frigate": False}, chosen)
        self.assertEqual(["lab/paperless", "lab/web", "lab/frigate"], [a["id"] for a in plan["apps"]])

    def test_an_app_whose_reservation_matches_its_use_is_not_offered(self):
        self.assertNotIn("lab/settled", {a["id"] for a in reserve.plan()["apps"]})

    def test_a_flux_app_gets_a_patch_to_commit_instead(self):
        skipped = {s["id"]: s for s in reserve.plan()["skipped"]}
        self.assertIn("Flux applies it", skipped["media/jellyfin"]["why"])
        patch = skipped["media/jellyfin"]["yaml"]
        self.assertTrue(patch.startswith("apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: jellyfin\n  namespace: media"))
        self.assertIn("      - name: app\n        resources:\n          requests:\n            cpu: 240m\n            memory: 1104Mi", patch)

    def test_an_app_an_admin_marked_as_updated_elsewhere_is_not_said_to_sync(self):
        with mock.patch.object(reserve, "managed_by", lambda dep: {"by": "Renovate", "source": "", "detected": False}
                               if dep["metadata"]["name"] == "paperless" else {}):
            why = {s["id"]: s for s in reserve.plan()["skipped"]}["lab/paperless"]["why"]
        self.assertNotIn("sync", why)
        self.assertIn("Renovate", why)

    def test_an_operator_is_not_offered_apps_only_an_admin_may_change(self):
        def guard(dep, ns, role):
            if role == "operator" and dep["metadata"]["name"] == "web":
                raise PermissionError("only an admin can operate management, system, service-account or host-privileged workloads")
        with mock.patch.object(reserve, "guard", guard):
            plan = reserve.plan(None, "operator")
            self.assertNotIn("lab/web", {a["id"] for a in plan["apps"]})
            self.assertIn("only an admin", {s["id"]: s for s in plan["skipped"]}["lab/web"]["why"])
            self.assertIn("lab/web", {a["id"] for a in reserve.plan(None, "admin")["apps"]})
            item = self.job(["lab/web"])
            item["ref"]["role"] = "operator"
            self.assertIn("Skipped lab/web: only an admin", reserve.status(item)[2])
        self.assertEqual([], self.sent)

    def test_the_default_never_ticks_more_than_one_run_may_change(self):
        with mock.patch.object(reserve, "MAX_APPS", 1):
            plan = reserve.plan()
        self.assertEqual(1, sum(a["chosen"] for a in plan["apps"]))

    def test_homestead_itself_and_system_namespaces_are_not_changed(self):
        plan = reserve.plan()
        ids = {a["id"] for a in plan["apps"]}
        self.assertFalse({"homestead/homestead", "kube-system/coredns"} & ids)
        self.assertIn("its manifest", {s["id"]: s for s in plan["skipped"]}["homestead/homestead"]["why"])

    def test_an_app_with_too_few_readings_says_why(self):
        self.assertIn("96 of 288", {s["id"]: s for s in reserve.plan()["skipped"]}["lab/unifi"]["why"])

    def test_the_review_token_covers_exactly_the_ticked_apps(self):
        default = reserve.plan()
        more = reserve.plan(["lab/paperless", "lab/web", "lab/frigate"])
        self.assertNotEqual(default["review_token"], more["review_token"])
        chosen = [a for a in more["apps"] if a["chosen"]]
        self.assertEqual(3, len(reserve.reviewed(chosen, more["review_token"])))
        with self.assertRaisesRegex(ValueError, "differ from the review"):
            reserve.reviewed(chosen, default["review_token"])

    def test_starting_needs_the_restarts_confirmed_and_no_other_run(self):
        started = []
        jobs = mock.Mock(TERMINAL={"succeeded", "failed", "cancelled"}, snapshot=lambda: list(self.running),
                         start=lambda *a: started.append(a) or {"id": "op1"})
        self.running = []
        plan = reserve.plan()
        apps = [{"id": a["id"], "changes": a["changes"]} for a in plan["apps"] if a["chosen"]]
        body = {"apps": apps, "review_token": plan["review_token"], "restart": True}
        with mock.patch.object(reserve, "operations", jobs):
            with self.assertRaisesRegex(ValueError, "Confirm the restarts"):
                reserve.start({**body, "restart": False}, "operator")
            self.running = [{"kind": reserve.KIND, "status": "running"}]
            with self.assertRaisesRegex(ValueError, "already being set"):
                reserve.start(body, "operator")
            self.running = []
            self.assertEqual({"operation": {"id": "op1"}}, reserve.start(body, "operator"))
        self.assertEqual("operator", started[0][4]["role"])
        self.assertEqual(["lab/paperless", "lab/web"], [a["id"] for a in started[0][4]["apps"]])

    def test_the_routes_are_declared_with_their_roles_and_plan_for_whoever_asks(self):
        import homestead_routes as ROUTES
        self.assertEqual("viewer", reserve.ROUTES[("GET", "/api/workloads/requests/plan")][0])
        self.assertEqual("operator", reserve.ROUTES[("POST", "/api/workloads/requests")][0])
        handler = reserve.ROUTES[("GET", "/api/workloads/requests/plan")][1]
        with mock.patch.object(reserve, "plan", side_effect=lambda chosen, role: (chosen, role)):
            asked = handler(ROUTES.Request("GET", "/api/workloads/requests/plan", {"chosen": ["lab/web,lab/frigate"]},
                                           None, "op", "operator"))
        self.assertEqual((["lab/web", "lab/frigate"], "operator"), asked)

    def test_a_reservation_set_by_hand_since_the_review_is_not_overwritten(self):
        plan = reserve.plan()
        self.deps["lab/paperless"] = deployment("paperless", containers=(("app", {"memory": "1Gi"}),))
        with self.assertRaisesRegex(ValueError, "changed since the review"):
            reserve.reviewed([a for a in plan["apps"] if a["chosen"]], plan["review_token"])

    def test_an_app_handed_to_flux_since_the_review_is_refused(self):
        plan = reserve.plan()
        self.deps["lab/web"]["metadata"]["labels"] = {"kustomize.toolkit.fluxcd.io/name": "apps"}
        with self.assertRaisesRegex(ValueError, "not one Homestead changes"):
            reserve.reviewed([a for a in plan["apps"] if a["chosen"]], plan["review_token"])

    def job(self, ids):
        plan = reserve.plan(ids)
        apps = reserve.reviewed([a for a in plan["apps"] if a["chosen"]], plan["review_token"])
        return {"ref": {"apps": apps, "index": 0, "done": 0, "stage": "apply"}}

    def test_each_app_restarts_once_with_all_its_containers_and_the_next_waits(self):
        item = self.job(["lab/paperless", "lab/web"])
        self.assertEqual(["lab/paperless", "lab/web"], [a["id"] for a in item["ref"]["apps"]])
        self.assertEqual("running", reserve.status(item)[0])            # paperless changed
        self.deps["lab/paperless"]["status"]["readyReplicas"] = 0      # restarting
        reserve.status(item)
        self.assertEqual(1, len(self.sent))                      # web waits for paperless
        self.deps["lab/paperless"]["status"]["readyReplicas"] = 1
        reserve.status(item)
        reserve.status(item)
        (method, path, body), kwargs = self.sent[1]
        self.assertEqual(("PATCH", "/apis/apps/v1/namespaces/lab/deployments/web"), (method, path))
        self.assertEqual(["app", "sidecar"], [c["name"] for c in body["spec"]["template"]["spec"]["containers"]])
        self.assertEqual({"cpu": "10m", "memory": "32Mi"}, body["spec"]["template"]["spec"]["containers"][1]["resources"]["requests"])
        self.assertEqual("application/strategic-merge-patch+json", kwargs["ctype"])
        reserve.status(item)
        state, progress, message = reserve.status(item)
        self.assertEqual(("succeeded", 100), (state, progress))
        self.assertIn("2 apps", message)

    def test_a_change_already_made_is_waited_for_not_skipped(self):
        item = self.job(["lab/paperless"])
        self.deps["lab/paperless"]["spec"]["template"]["spec"]["containers"][0]["resources"] = {
            "requests": {"cpu": "60m", "memory": "480Mi"}}
        state, _, message = reserve.status(item)
        self.assertEqual(("running", "rolling"), (state, item["ref"]["stage"]))
        self.assertEqual([], self.sent)
        self.assertNotIn("skipped", item["ref"])

    def test_an_app_no_host_has_room_for_is_skipped(self):
        item = self.job(["lab/paperless"])
        self.node_memory = "256Mi"
        message = reserve.status(item)[2]
        self.assertIn("no host it can run on has room for its new reservation of 480 MiB", message)
        self.assertEqual([], self.sent)

    def test_an_app_deleted_mid_job_is_skipped_and_the_rest_go_on(self):
        item = self.job(["lab/paperless", "lab/web"])
        gone = urllib.error.HTTPError("x", 404, "not found", {}, io.BytesIO())
        keep_bound(self, reserve)   # put back what reserve.bind() sets
        reserve.bind(self.kget, mock.Mock(side_effect=[gone, None]), usage, managed,
                     ("homestead", "homestead"), {"kube-system"}, lambda: True)
        self.assertIn("Skipped lab/paperless", reserve.status(item)[2])

    def test_a_refused_change_skips_that_app_and_the_rest_go_on(self):
        item = self.job(["lab/paperless", "lab/web"])
        refuse = urllib.error.HTTPError("x", 422, "request above limit", {}, io.BytesIO())
        keep_bound(self, reserve)   # put back what reserve.bind() sets
        reserve.bind(self.kget, mock.Mock(side_effect=[refuse, None]), usage, managed,
                     ("homestead", "homestead"), {"kube-system"}, lambda: True)
        state, _, message = reserve.status(item)
        self.assertEqual("running", state)
        self.assertIn("Skipped lab/paperless", message)
        self.assertEqual(1, item["ref"]["index"])

    def test_an_app_that_does_not_come_back_stops_the_job_and_says_what_it_had(self):
        item = self.job(["lab/frigate"])
        item["ref"]["apps"].append({"id": "lab/web", "ns": "lab", "name": "web", "changes": []})
        reserve.status(item)
        self.deps["lab/frigate"]["status"]["readyReplicas"] = 0
        item["ref"]["started"] -= 601
        state, _, message = reserve.status(item)
        self.assertEqual("failed", state)
        self.assertIn("The rest were not changed", message)
        self.assertIn("It reserved app: CPU 50m, memory 128Mi before", message)
        self.assertEqual(1, len(self.sent))

    def nodes(self, *nodes):
        self.node_list = list(nodes)
        get = self.kget
        self.kget = lambda path: {"items": copy.deepcopy(self.node_list)} if path == "/api/v1/nodes" else get(path)
        keep_bound(self, reserve)   # put back what reserve.bind() sets
        reserve.bind(self.kget, lambda *a, **k: self.sent.append((a, k)), usage, managed,
                     ("homestead", "homestead"), {"kube-system"}, lambda: True)

    @staticmethod
    def node(name, memory, labels=None, taints=None, cpu="4"):
        return {"metadata": {"name": name, "labels": labels or {}}, "spec": {"taints": taints or []},
                "status": {"allocatable": {"cpu": cpu, "memory": memory}, "conditions": [{"type": "Ready", "status": "True"}]}}

    def test_an_app_pinned_to_a_full_host_is_skipped_however_empty_the_others_are(self):
        self.deps["lab/paperless"]["spec"]["template"]["spec"]["nodeSelector"] = {"kubernetes.io/hostname": "small"}
        self.nodes(self.node("small", "256Mi", {"kubernetes.io/hostname": "small"}),
                   self.node("big", "64Gi", {"kubernetes.io/hostname": "big"}))
        message = reserve.status(self.job(["lab/paperless"]))[2]
        self.assertIn("no host it can run on has room", message)
        self.assertEqual([], self.sent)

    def test_a_host_whose_taint_the_app_does_not_tolerate_gives_it_no_room(self):
        self.nodes(self.node("pi", "64Gi", taints=[{"key": "homestead.io/role", "value": "tiebreaker", "effect": "NoSchedule"}]))
        message = reserve.status(self.job(["lab/paperless"]))[2]
        self.assertIn("no host it may run on takes apps now", message)
        self.assertEqual([], self.sent)

    def test_a_limit_lowered_below_the_new_reservation_is_refused_before_sending(self):
        item = self.job(["lab/paperless"])
        self.deps["lab/paperless"]["spec"]["template"]["spec"]["containers"][0]["resources"] = {"limits": {"memory": "256Mi"}}
        message = reserve.status(item)[2]
        self.assertIn("memory limit is now 256Mi, below the new reservation 480Mi", message)
        self.assertEqual([], self.sent)

    def test_a_reservation_kubernetes_could_not_read_is_refused_at_the_review(self):
        plan = reserve.plan(["lab/paperless"])
        apps = [a for a in plan["apps"] if a["chosen"]]
        apps[0]["changes"][0]["memory"] = "lots"
        with self.assertRaisesRegex(ValueError, "no readable reservation"):
            reserve.reviewed(apps, reserve.review_token(apps))

    def test_a_reservation_the_api_wrote_back_another_way_counts_as_applied(self):
        SUGGEST[("lab", "paperless", "app")] = ("1000m", "1024Mi")
        self.addCleanup(SUGGEST.__setitem__, ("lab", "paperless", "app"), ("60m", "480Mi"))
        item = self.job(["lab/paperless"])
        self.deps["lab/paperless"]["spec"]["template"]["spec"]["containers"][0]["resources"] = {"requests": {"cpu": "1", "memory": "1Gi"}}
        reserve.status(item)
        self.assertEqual(("rolling", []), (item["ref"]["stage"], self.sent))

    def test_a_paused_or_unsettled_app_is_left_alone(self):
        for change, why in ((lambda d: d["spec"].update(paused=True), "is paused"),
                            (lambda d: d["status"].update(readyReplicas=0), "not running as it should")):
            self.setUp()
            item = self.job(["lab/paperless"])
            change(self.deps["lab/paperless"])
            self.assertIn(why, reserve.status(item)[2])
            self.assertEqual([], self.sent)

    def test_a_stopped_app_needs_no_room_now(self):
        self.deps["lab/paperless"]["spec"]["replicas"] = 0
        for key in ("replicas", "updatedReplicas", "readyReplicas"):
            self.deps["lab/paperless"]["status"][key] = 0
        self.node_memory = "256Mi"
        reserve.status(self.job(["lab/paperless"]))
        self.assertEqual(1, len(self.sent))

    def test_a_run_that_skipped_every_app_says_nothing_was_changed(self):
        item = self.job(["lab/paperless"])
        self.node_memory = "256Mi"
        reserve.status(item)
        state, _, message = reserve.status(item)
        self.assertEqual("succeeded", state)
        self.assertTrue(message.startswith("Nothing was changed; left 1"), message)

    def test_a_refused_change_says_kubernetes_reason(self):
        item = self.job(["lab/paperless"])
        refuse = urllib.error.HTTPError("x", 422, "Unprocessable", {},
                                        io.BytesIO(b'{"message": "requests.memory: must be less than or equal to memory limit"}'))
        keep_bound(self, reserve)   # put back what reserve.bind() sets
        reserve.bind(self.kget, mock.Mock(side_effect=[refuse]), usage, managed,
                     ("homestead", "homestead"), {"kube-system"}, lambda: True)
        self.assertIn("Kubernetes refused it (422: requests.memory: must be less than", reserve.status(item)[2])

    def test_a_recreate_app_gets_back_only_its_own_pods_room(self):
        self.deps["lab/paperless"]["spec"]["strategy"] = {"type": "Recreate"}
        pods = [{"metadata": {"namespace": "lab", "name": f"{owner}-5d8f-x", "labels": {"pod-template-hash": "5d8f"},
                              "ownerReferences": [{"kind": "ReplicaSet", "name": f"{owner}-5d8f"}]},
                 "spec": {"nodeName": "n1", "containers": [{"name": "app", "resources": {"requests": {"memory": "200Mi"}}}]},
                 "status": {"phase": "Running"}} for owner in ("paperless", "paperless-worker")]
        get = self.kget
        self.kget = lambda path: {"items": copy.deepcopy(pods)} if path == "/api/v1/pods" else get(path)
        keep_bound(self, reserve)   # put back what reserve.bind() sets
        reserve.bind(self.kget, lambda *a, **k: self.sent.append((a, k)), usage, managed,
                     ("homestead", "homestead"), {"kube-system"}, lambda: True)
        self.node_memory = "700Mi"     # 300 free; 500 with paperless's own pod back; 700 had the worker's counted too
        reserve.status(self.job(["lab/paperless"]))
        self.assertEqual(1, len(self.sent))
        self.setUp()
        self.deps["lab/paperless"]["spec"]["strategy"] = {"type": "Recreate"}
        self.kget = lambda path: {"items": copy.deepcopy(pods)} if path == "/api/v1/pods" else RequestsTests.kget(self, path)
        reserve.bind(self.kget, lambda *a, **k: self.sent.append((a, k)), usage, managed,
                     ("homestead", "homestead"), {"kube-system"}, lambda: True)
        self.node_memory = "600Mi"     # 200 free; 400 with its own pod back - short of 480
        self.assertIn("no host it can run on has room", reserve.status(self.job(["lab/paperless"]))[2])

    def copies(self, name, replicas, strategy):
        """A settled Deployment of several copies, with its strategy."""
        dep = self.deps[f"lab/{name}"]
        dep["spec"].update(replicas=replicas, strategy=strategy)
        dep["status"].update(replicas=replicas, updatedReplicas=replicas, readyReplicas=replicas)

    def old_pods(self, name, hosts, memory="200Mi"):
        """One running pod of the Deployment's ReplicaSet on each host."""
        pods = [{"metadata": {"namespace": "lab", "name": f"{name}-5d8f-{i}", "labels": {"pod-template-hash": "5d8f"},
                              "ownerReferences": [{"kind": "ReplicaSet", "name": f"{name}-5d8f"}]},
                 "spec": {"nodeName": host, "containers": [{"name": "app", "resources": {"requests": {"memory": memory}}}]},
                 "status": {"phase": "Running"}} for i, host in enumerate(hosts)]
        get = self.kget
        self.kget = lambda path: {"items": copy.deepcopy(pods)} if path == "/api/v1/pods" else get(path)
        keep_bound(self, reserve)   # put back what reserve.bind() sets
        reserve.bind(self.kget, lambda *a, **k: self.sent.append((a, k)), usage, managed,
                     ("homestead", "homestead"), {"kube-system"}, lambda: True)

    def test_a_recreate_app_with_three_copies_fits_one_on_each_of_three_hosts(self):
        self.copies("paperless", 3, {"type": "Recreate"})
        # 600 each: 400 free, 600 with its own old pod back - one copy of 480, not two.
        self.nodes(*(self.node(f"n{i}", "600Mi") for i in (1, 2, 3)))
        self.old_pods("paperless", ["n1", "n2", "n3"])
        state, _, message = reserve.status(self.job(["lab/paperless"]))
        self.assertEqual("running", state, message)
        self.assertEqual(1, len(self.sent))

    def test_a_recreate_app_whose_copies_do_not_all_fit_is_skipped_saying_how_many_do(self):
        # The first host takes one copy, as the old check asked; the third copy has nowhere to go.
        self.copies("paperless", 3, {"type": "Recreate"})
        self.nodes(self.node("n1", "600Mi"), self.node("n2", "600Mi"), self.node("n3", "256Mi"))
        message = reserve.status(self.job(["lab/paperless"]))[2]
        self.assertIn("the hosts it can run on have room for 2 of its 3 copies", message)
        self.assertIn("It restarts all its copies at once, and each needs 480 MiB of memory.", message)
        self.assertEqual([], self.sent)

    def test_old_pods_give_their_room_back_only_on_the_host_they_run_on(self):
        self.copies("paperless", 3, {"type": "Recreate"})
        # n1: 1100 with its three old pods' 600 back - two copies of 480. n2 and n3: 400, none.
        self.nodes(self.node("n1", "1100Mi"), self.node("n2", "400Mi"), self.node("n3", "400Mi"))
        self.old_pods("paperless", ["n1", "n1", "n1"])
        message = reserve.status(self.job(["lab/paperless"]))[2]
        self.assertIn("the hosts it can run on have room for 2 of its 3 copies", message)
        self.assertEqual([], self.sent)

    def test_a_recreate_app_short_of_cpu_says_cpu(self):
        SUGGEST[("lab", "paperless", "app")] = ("1500m", "480Mi")
        self.addCleanup(SUGGEST.__setitem__, ("lab", "paperless", "app"), ("60m", "480Mi"))
        self.copies("paperless", 3, {"type": "Recreate"})
        self.nodes(self.node("n1", "64Gi"))              # 4 cores: two copies of 1.5
        message = reserve.status(self.job(["lab/paperless"]))[2]
        self.assertIn("the hosts it can run on have room for 2 of its 3 copies. It restarts all its copies at once, "
                      "and each needs 1.5 cores.", message)
        self.assertEqual([], self.sent)

    def test_an_app_no_host_has_cpu_for_says_cpu(self):
        SUGGEST[("lab", "paperless", "app")] = ("5000m", "480Mi")
        self.addCleanup(SUGGEST.__setitem__, ("lab", "paperless", "app"), ("60m", "480Mi"))
        self.nodes(self.node("n1", "64Gi"))
        message = reserve.status(self.job(["lab/paperless"]))[2]
        self.assertIn("no host it can run on has room for its new CPU reservation of 5 cores. "
                      "The most any of them has free is 4 cores.", message)
        self.assertEqual([], self.sent)

    def test_a_recreate_app_two_copies_fit_on_one_host_is_not_refused(self):
        self.copies("paperless", 2, {"type": "Recreate"})
        self.nodes(self.node("n1", "1Gi"), self.node("n2", "256Mi"))
        reserve.status(self.job(["lab/paperless"]))
        self.assertEqual(1, len(self.sent))

    def test_a_recreate_app_no_host_has_room_for_says_so_as_before(self):
        self.copies("paperless", 3, {"type": "Recreate"})
        self.nodes(*(self.node(f"n{i}", "256Mi") for i in (1, 2, 3)))
        message = reserve.status(self.job(["lab/paperless"]))[2]
        self.assertIn("no host it can run on has room for its new reservation of 480 MiB. "
                      "The most any of them has free is 256 MiB.", message)
        self.assertEqual([], self.sent)

    def test_a_rolling_app_still_needs_room_for_one_copy_at_a_time(self):
        self.copies("paperless", 3, {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0}})
        self.nodes(self.node("n1", "600Mi"))
        reserve.status(self.job(["lab/paperless"]))
        self.assertEqual(1, len(self.sent))

    def test_an_app_short_of_both_memory_and_cpu_names_both(self):
        SUGGEST[("lab", "paperless", "app")] = ("5000m", "480Mi")
        self.addCleanup(SUGGEST.__setitem__, ("lab", "paperless", "app"), ("60m", "480Mi"))
        self.nodes(self.node("n1", "256Mi"))
        message = reserve.status(self.job(["lab/paperless"]))[2]
        self.assertIn("no host it can run on has room for both its new memory and CPU reservations. "
                      "It needs 480 MiB of memory and 5 cores on one host.", message)
        self.assertEqual([], self.sent)

    def test_memory_on_one_host_and_cpu_on_another_is_no_room_and_names_both(self):
        # n1 has the memory but not the CPU, n2 the CPU but not the memory.
        SUGGEST[("lab", "paperless", "app")] = ("1500m", "480Mi")
        self.addCleanup(SUGGEST.__setitem__, ("lab", "paperless", "app"), ("60m", "480Mi"))
        self.nodes(self.node("n1", "900Mi", cpu="1"), self.node("n2", "256Mi", cpu="8"))
        message = reserve.status(self.job(["lab/paperless"]))[2]
        self.assertIn("no host it can run on has room for both its new memory and CPU reservations. "
                      "It needs 480 MiB of memory and 1.5 cores on one host.", message)
        self.assertNotIn("The most any of them has free", message)
        self.assertEqual([], self.sent)

    def test_a_recreate_app_whose_hosts_lack_one_or_the_other_names_both(self):
        # Memory alone would take 3 copies (n1, n3) and CPU alone 7 (n1, n2); only n1 has both, for 2.
        SUGGEST[("lab", "paperless", "app")] = ("1500m", "480Mi")
        self.addCleanup(SUGGEST.__setitem__, ("lab", "paperless", "app"), ("60m", "480Mi"))
        self.copies("paperless", 3, {"type": "Recreate"})
        self.nodes(self.node("n1", "64Gi", cpu="3"), self.node("n2", "256Mi", cpu="8"), self.node("n3", "600Mi", cpu="1"))
        message = reserve.status(self.job(["lab/paperless"]))[2]
        self.assertIn("the hosts it can run on have room for 2 of its 3 copies. It restarts all its copies at once, "
                      "and each needs 480 MiB of memory and 1.5 cores on one host.", message)
        self.assertEqual([], self.sent)

    def limit_for(self, replicas, strategy):
        self.setUp()
        self.copies("paperless", replicas, strategy)
        item = self.job(["lab/paperless"])
        reserve.status(item)
        self.assertEqual("rolling", item["ref"]["stage"])
        return item["ref"]["limit"]

    def test_a_deployment_may_take_ten_minutes_for_each_turn_of_its_rollout(self):
        rolling = lambda surge, unavailable: {"type": "RollingUpdate",
                                              "rollingUpdate": {"maxSurge": surge, "maxUnavailable": unavailable}}
        # One new copy at a time: ten turns.
        self.assertEqual(10 * 600, self.limit_for(10, rolling(1, 0)))
        # The default 25% each: 3 extra (rounded up) and 2 down (rounded down) - 5 at a time, two turns.
        self.assertEqual(2 * 600, self.limit_for(10, {"type": "RollingUpdate"}))
        self.assertEqual(2 * 600, self.limit_for(10, rolling("25%", "25%")))
        # 5% of 10 is one extra copy (up) and no copy down (down): ten turns.
        self.assertEqual(10 * 600, self.limit_for(10, rolling("5%", "5%")))
        # Both come to none: Kubernetes still lets one copy go at a time.
        self.assertEqual(10 * 600, self.limit_for(10, rolling("0%", "5%")))
        self.assertEqual(4 * 600, self.limit_for(10, rolling(0, 3)))
        # Recreate replaces every copy at once, and one copy is one turn.
        self.assertEqual(600, self.limit_for(10, {"type": "Recreate"}))
        self.assertEqual(600, self.limit_for(1, rolling(1, 0)))

    def test_a_container_reserving_through_its_limit_is_shown_with_it(self):
        found = {"days": 7, "hours": 168, "samples": 2016, "cpu_p95_m": 40, "mem_p95_mi": 380, "mem_max_mi": 500,
                 "suggest": {"cpu": "60m", "memory": "480Mi", "capped": [], "cpu_now_m": 2000, "memory_now_mi": 2048,
                             "lowers": True, "differs": True}}
        self.deps["lab/paperless"]["spec"]["template"]["spec"]["containers"][0]["resources"] = {"limits": {"cpu": "2", "memory": "2Gi"}}
        keep_bound(self, reserve)   # put back what reserve.bind() sets
        reserve.bind(self.kget, lambda *a, **k: None, lambda *a, **k: found, managed,
                     ("homestead", "homestead"), {"kube-system"}, lambda: True)
        app = next(a for a in reserve.plan()["apps"] if a["id"] == "lab/paperless")
        change = app["changes"][0]
        self.assertEqual((2000, 2048, ["cpu", "memory"], False), (change["cpu_now_m"], change["memory_now_mi"],
                                                                 change["from_limit"], change["missing"]))

    def suggest(self, key, value):
        SUGGEST[key] = value
        self.addCleanup(SUGGEST.pop, key)

    # ------------------------------------------------------- StatefulSets
    def test_a_statefulset_is_listed_unticked_with_its_own_id(self):
        self.sts["lab/postgres"] = statefulset("postgres")
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        row = {a["id"]: a for a in reserve.plan()["apps"]}["sts:lab/postgres"]
        self.assertEqual(("sts", "lab", "postgres", True, False, True),
                         (row["kind"], row["ns"], row["name"], row["missing"], row["chosen"], row["rolls"]))

    def test_a_statefulset_and_a_deployment_of_one_name_are_both_left_out(self):
        # Their recorded use shares one key in homestead_usage, so neither suggestion can be trusted.
        self.sts["lab/paperless"] = statefulset("paperless")
        plan = reserve.plan(["lab/paperless", "sts:lab/paperless"])
        self.assertFalse({"lab/paperless", "sts:lab/paperless"} & {a["id"] for a in plan["apps"]})
        skipped = {s["id"]: s["why"] for s in plan["skipped"]}
        for row in ("lab/paperless", "sts:lab/paperless"):
            self.assertIn("share this name", skipped[row])

    def test_a_statefulset_an_operator_runs_is_left_out_and_refused(self):
        self.sts["lab/postgres"] = statefulset("postgres", owner=("Postgres", "main"))
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        plan = reserve.plan()
        self.assertNotIn("sts:lab/postgres", {a["id"] for a in plan["apps"]})
        self.assertTrue({s["id"]: s for s in plan["skipped"]}["sts:lab/postgres"]["why"].startswith("Postgres main manages it"))
        # Handed to an operator after the review: refused before any write.
        self.sts["lab/postgres"] = statefulset("postgres")
        item = self.job(["sts:lab/postgres"])
        self.sts["lab/postgres"] = statefulset("postgres", owner=("Postgres", "main"))
        self.assertIn("Postgres main manages lab/postgres", reserve.status(item)[2])
        self.assertEqual([], self.sent)

    def test_a_deployment_with_a_controller_is_still_offered(self):
        # Left as before: a Deployment's controller owner is not checked (a gap of its own).
        self.deps["lab/paperless"]["metadata"]["ownerReferences"] = [{"kind": "Thing", "name": "x", "controller": True}]
        self.assertIn("lab/paperless", {a["id"] for a in reserve.plan()["apps"]})

    def test_a_statefulset_replacing_several_copies_at_once_is_left_out(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=4, max_unavailable="50%")
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        why = {s["id"]: s for s in reserve.plan()["skipped"]}["sts:lab/postgres"]["why"]
        self.assertIn("2 copies at once", why)
        self.sts["lab/postgres"] = statefulset("postgres", replicas=4, max_unavailable=1)
        self.assertIn("sts:lab/postgres", {a["id"] for a in reserve.plan()["apps"]})

    def test_an_id_naming_a_subresource_is_refused_at_the_review(self):
        for bad in ("sts:lab/postgres/status", "lab/web/scale", "sts:lab/../postgres", "Lab/web"):
            apps = [{"id": bad, "changes": [{"container": "app", "cpu_now": "", "memory_now": "", "cpu": "10m", "memory": "32Mi"}]}]
            with self.assertRaisesRegex(ValueError, "Review the reservations again"):
                reserve.reviewed(apps, reserve.review_token(apps))

    def test_a_flux_statefulset_gets_a_patch_naming_its_kind(self):
        self.sts["media/db"] = statefulset("db", ns="media", labels={"kustomize.toolkit.fluxcd.io/name": "apps"})
        self.suggest(("media", "db", "app"), ("100m", "512Mi"))
        patch = {s["id"]: s for s in reserve.plan()["skipped"]}["sts:media/db"]["yaml"]
        self.assertTrue(patch.startswith("apiVersion: apps/v1\nkind: StatefulSet\nmetadata:\n  name: db\n  namespace: media"), patch)

    def test_a_statefulset_in_a_system_namespace_is_not_offered(self):
        self.sts["kube-system/etcd"] = statefulset("etcd", ns="kube-system")
        self.suggest(("kube-system", "etcd", "app"), ("100m", "512Mi"))
        plan = reserve.plan()
        self.assertNotIn("sts:kube-system/etcd", {a["id"] for a in plan["apps"]} | {s["id"] for s in plan["skipped"]})

    def test_an_ondelete_statefulset_is_offered_and_marked_as_not_rolling(self):
        self.sts["lab/postgres"] = statefulset("postgres", strategy="OnDelete")
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        self.assertFalse({a["id"]: a for a in reserve.plan()["apps"]}["sts:lab/postgres"]["rolls"])

    def test_no_statefulset_api_lists_deployments_as_before(self):
        get = self.kget
        def kget(path):
            if path == "/apis/apps/v1/statefulsets":
                raise urllib.error.HTTPError(path, 404, "not found", {}, io.BytesIO())
            return get(path)
        keep_bound(self, reserve)
        reserve.bind(kget, lambda *a, **k: None, usage, managed, ("homestead", "homestead"), {"kube-system"}, lambda: True)
        self.assertEqual(["lab/paperless", "lab/web", "lab/frigate"], [a["id"] for a in reserve.plan()["apps"]])


    def test_a_statefulset_is_patched_at_its_own_path_and_may_take_ten_minutes_a_copy(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=3)
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        item = self.job(["sts:lab/postgres"])
        state, _, message = reserve.status(item)
        (method, path, body), kwargs = self.sent[0]
        self.assertEqual(("PATCH", "/apis/apps/v1/namespaces/lab/statefulsets/postgres"), (method, path))
        self.assertEqual("application/strategic-merge-patch+json", kwargs["ctype"])
        self.assertEqual(("rolling", 1800), (item["ref"]["stage"], item["ref"]["limit"]))
        self.assertEqual("Setting lab/postgres (1 of 1). It restarts one copy at a time.", message)

    def test_a_statefulset_still_on_its_old_revision_is_waited_for(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2)
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        item = self.job(["sts:lab/postgres"])
        reserve.status(item)
        postgres = self.sts["lab/postgres"]
        self.assertEqual("Waiting for lab/postgres to restart (1 of 1)", reserve.status(item)[2])   # not observed yet
        postgres["status"].update(observedGeneration=2, updateRevision="r2", updatedReplicas=0)
        self.assertEqual("Waiting for lab/postgres to restart (1 of 1)", reserve.status(item)[2])
        postgres["status"].update(updatedReplicas=2)                 # every copy updated, revision not caught up yet
        self.assertEqual("Waiting for lab/postgres to restart (1 of 1)", reserve.status(item)[2])
        postgres["status"]["currentRevision"] = "r2"
        self.assertEqual("lab/postgres is running with its new reservations", reserve.status(item)[2])
        self.assertEqual("Set reservations on 1 StatefulSet", reserve.status(item)[2])

    def test_an_ondelete_statefulset_is_written_and_not_waited_for(self):
        self.sts["lab/postgres"] = statefulset("postgres", strategy="OnDelete", revision_pending=True)
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        item = self.job(["sts:lab/postgres"])
        state, _, message = reserve.status(item)
        self.assertEqual(1, len(self.sent))
        self.assertEqual("lab/postgres takes its new reservation when its copies next start.", message)
        self.assertEqual((1, 1, 1), (item["ref"]["index"], item["ref"]["done"], item["ref"]["done_sts"]))

    def test_a_partition_at_or_above_its_copies_is_not_waited_for(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2, partition=2)
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        item = self.job(["sts:lab/postgres"])
        self.assertIn("when its copies next start", reserve.status(item)[2])
        self.assertEqual(1, len(self.sent))

    def test_a_partition_below_its_copies_is_waited_for_above_it_only(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=3, partition=1)
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        item = self.job(["sts:lab/postgres"])
        self.assertIn("one copy at a time", reserve.status(item)[2])
        self.assertEqual(1800, item["ref"]["limit"])
        # The copies at or above the partition restart; the one below keeps its revision.
        self.sts["lab/postgres"]["status"].update(observedGeneration=2, updateRevision="r2", updatedReplicas=1)
        self.assertEqual("Waiting for lab/postgres to restart (1 of 1)", reserve.status(item)[2])
        self.sts["lab/postgres"]["status"]["updatedReplicas"] = 2
        self.assertEqual("lab/postgres is running with its new reservations on 2 of its 3 copies. "
                         "The other 1 keeps the old one until it next starts.", reserve.status(item)[2])

    def test_a_statefulset_with_no_replica_count_runs_one_copy(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=None)
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        self.assertEqual(1, {a["id"]: a for a in reserve.plan()["apps"]}["sts:lab/postgres"]["replicas"])
        item = self.job(["sts:lab/postgres"])
        reserve.status(item)
        self.assertEqual(("rolling", 600), (item["ref"]["stage"], item["ref"]["limit"]))

    def test_a_stopped_statefulset_is_written_and_not_waited_for(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=0)
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        self.node_memory = "256Mi"                       # no room needed when stopped
        item = self.job(["sts:lab/postgres"])
        self.assertEqual("lab/postgres is stopped. It uses the new reservation when it next starts.", reserve.status(item)[2])
        self.assertEqual(1, len(self.sent))
        self.assertEqual((1, 1, 1), (item["ref"]["index"], item["ref"]["done"], item["ref"]["done_sts"]))

    def test_a_statefulset_that_does_not_come_back_stops_after_ten_minutes_a_copy(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2)
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        self.pods = [copy_pod(0, memory="100Mi"), copy_pod(1, memory="100Mi")]
        item = self.job(["sts:lab/postgres"])
        reserve.status(item)
        self.sts["lab/postgres"]["status"].update(observedGeneration=2, updateRevision="r2", readyReplicas=1, updatedReplicas=1)
        self.pods[1] = copy_pod(1, revision="r2", ready=False)       # placed, but not starting
        item["ref"]["started"] -= 1199
        self.assertEqual("running", reserve.status(item)[0])
        item["ref"]["started"] -= 2
        state, _, message = reserve.status(item)
        self.assertEqual("failed", state)
        self.assertTrue(message.startswith("lab/postgres did not come back within 20 minutes. The rest were not changed."), message)
        # A database may replay its log for longer than the limit: the reservation may not be the cause.
        # It reserved nothing before, and applying a manifest without a reservation keeps the new one.
        self.assertIn("Its copy postgres-1 is not running. If the new reservation is the cause, remove it from the "
                      "StatefulSet itself (applying a manifest without one leaves it in place), then delete postgres-1 "
                      "so it starts again.", message)
        self.assertNotIn("Edit", message)

    def test_the_time_limit_says_to_set_old_values_back_when_there_were_some(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2, containers=(("app", {"cpu": "50m", "memory": "256Mi"}),))
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        self.pods = [copy_pod(0, memory="100Mi"), copy_pod(1, memory="100Mi")]
        item = self.job(["sts:lab/postgres"])
        reserve.status(item)
        self.sts["lab/postgres"]["status"].update(observedGeneration=2, updateRevision="r2", readyReplicas=1, updatedReplicas=1)
        self.pods[1] = copy_pod(1, revision="r2", ready=False)
        item["ref"]["started"] -= 1201
        message = reserve.status(item)[2]
        self.assertIn("It reserved app: CPU 50m, memory 256Mi before. Its copy postgres-1 is not running. "
                      "If the new reservation is the cause, set the old one back in its manifest, then delete "
                      "postgres-1 so it starts with it.", message)

    def test_a_copy_that_no_host_can_take_stops_the_job_at_once(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2)
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        self.pods = [copy_pod(0, memory="100Mi"), copy_pod(1, memory="100Mi")]
        item = self.job(["sts:lab/postgres"])
        reserve.status(item)
        self.sts["lab/postgres"]["status"].update(observedGeneration=2, updateRevision="r2", readyReplicas=1)
        self.pods[1] = copy_pod(1, node=None, revision="r2", unschedulable=True)
        state, _, message = reserve.status(item)
        self.assertEqual("failed", state)
        self.assertTrue(message.startswith("lab/postgres cannot restart: no host would take its copy postgres-1. "
                                           "The rest were not changed."), message)
        self.assertIn("Remove the new reservation from the StatefulSet itself (applying a manifest without one leaves "
                      "it in place), then delete postgres-1 so it starts again.", message)
        # A copy still on the old revision waiting for a host is not this job's doing.
        self.setUp()
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2)
        self.pods = [copy_pod(0, memory="100Mi"), copy_pod(1, memory="100Mi")]
        item = self.job(["sts:lab/postgres"])
        reserve.status(item)
        self.sts["lab/postgres"]["status"].update(observedGeneration=2, updateRevision="r2")
        self.pods[1] = copy_pod(1, node=None, revision="r1", unschedulable=True)
        self.assertEqual("running", reserve.status(item)[0])

    def test_every_copy_on_a_host_needs_room_there_at_the_new_reservation(self):
        # Both copies on n1, 400Mi each, n1 1Gi: 224 free. A copy stays on its host (its
        # volume is often there), and each one replaced keeps the larger reservation.
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2)
        self.suggest(("lab", "postgres", "app"), ("100m", "600Mi"))
        self.pods, self.node_memory = [copy_pod(0), copy_pod(1)], "1Gi"
        message = reserve.status(self.job(["sts:lab/postgres"]))[2]   # 2 x 600 > 224 + 800
        self.assertIn("n1 has no room for its 2 copies at the new reservation of 600 MiB. "
                      "They need 1200 MiB there, and 1024 MiB is free for them.", message)
        self.assertEqual([], self.sent)
        SUGGEST[("lab", "postgres", "app")] = ("100m", "500Mi")      # 2 x 500 fits in 1024
        reserve.status(self.job(["sts:lab/postgres"]))
        self.assertEqual(1, len(self.sent))

    def test_copies_on_two_hosts_each_need_their_own_room(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2)
        self.suggest(("lab", "postgres", "app"), ("100m", "900Mi"))
        other = {"metadata": {"namespace": "lab", "name": "cache"},
                 "spec": {"nodeName": "x", "containers": [{"name": "app", "resources": {"requests": {"memory": "500Mi"}}}]},
                 "status": {"phase": "Running"}}
        self.pods = [copy_pod(0, node="x", memory="500Mi"), other, copy_pod(1, node="y", memory="500Mi")]
        self.node_list = [self.node("x", "1000Mi"), self.node("y", "1450Mi")]   # x: 0 free; y: 950 free
        message = reserve.status(self.job(["sts:lab/postgres"]))[2]
        self.assertIn("x has no room for its 1 copy at the new reservation of 900 MiB", message)
        self.assertEqual([], self.sent)
        self.pods.remove(other)                                      # x: 500 free + 500 of its own
        reserve.status(self.job(["sts:lab/postgres"]))
        self.assertEqual(1, len(self.sent))

    def test_a_copy_not_on_a_host_yet_is_refused_rather_than_guessed(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2)
        self.suggest(("lab", "postgres", "app"), ("100m", "200Mi"))
        self.pods = [copy_pod(0), copy_pod(1, node=None)]
        self.assertIn("postgres-1 is not on a host yet", reserve.status(self.job(["sts:lab/postgres"]))[2])
        self.assertEqual([], self.sent)

    def test_a_statefulset_not_running_as_it_should_is_left_alone(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2, ready=False)
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        self.assertIn("not running as it should", reserve.status(self.job(["sts:lab/postgres"]))[2])
        self.assertEqual([], self.sent)

    def test_the_job_counts_statefulsets_apart(self):
        self.sts["lab/postgres"] = statefulset("postgres")
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        started = []
        jobs = mock.Mock(TERMINAL={"succeeded", "failed", "cancelled"}, snapshot=lambda: [],
                         start=lambda *a: started.append(a) or {"id": "op1"})
        plan = reserve.plan(["lab/paperless", "sts:lab/postgres"])
        apps = [{"id": a["id"], "changes": a["changes"]} for a in plan["apps"] if a["chosen"]]
        with mock.patch.object(reserve, "operations", jobs):
            reserve.start({"apps": apps, "review_token": plan["review_token"], "restart": True}, "operator")
        self.assertEqual("Set reservations on 1 app and 1 StatefulSet", started[0][1])
        self.assertEqual(["app", "sts"], [a["kind"] for a in started[0][4]["apps"]])
        self.assertEqual("Stopped after setting 2 apps and 1 StatefulSet",
                         reserve.cancel_run({"ref": {"done": 3, "done_sts": 1}}, None))

    def test_a_job_queued_before_the_upgrade_runs_its_apps_as_deployments(self):
        item = self.job(["lab/paperless"])
        for app in item["ref"]["apps"]:
            app.pop("kind", None)
        reserve.status(item)
        self.assertEqual("/apis/apps/v1/namespaces/lab/deployments/paperless", self.sent[0][0][1])
        self.assertEqual(600, item["ref"]["limit"])
        item["ref"].pop("limit")
        self.deps["lab/paperless"]["status"]["readyReplicas"] = 0
        item["ref"]["started"] -= 601
        self.assertIn("within 10 minutes", reserve.status(item)[2])


    # ----------------------------------------- StatefulSets: where copies run
    def test_a_host_running_a_copy_must_still_take_it_back(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2)
        self.suggest(("lab", "postgres", "app"), ("100m", "200Mi"))
        self.pods = [copy_pod(0, node="a"), copy_pod(1, node="b")]
        cordoned, not_ready, tainted = self.node("b", "64Gi"), self.node("b", "64Gi"), self.node("b", "64Gi")
        cordoned["spec"]["unschedulable"] = True
        not_ready["status"]["conditions"] = [{"type": "Ready", "status": "False"}]
        tainted["spec"]["taints"] = [{"key": "node.kubernetes.io/disk-pressure", "effect": "NoSchedule"}]
        for b, why in ((cordoned, "b takes no new apps (cordoned)."), (not_ready, "b is not ready."),
                       (tainted, "b no longer takes its copies (a taint or a pin rules them out).")):
            self.node_list = [self.node("a", "64Gi"), b]
            message = reserve.status(self.job(["sts:lab/postgres"]))[2]
            self.assertIn(why, message)
            self.assertIn("A copy replaced there could not come back.", message)
        self.assertEqual([], self.sent)

    def test_a_taint_its_copies_tolerate_still_takes_them(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=1)
        self.sts["lab/postgres"]["spec"]["template"]["spec"]["tolerations"] = [
            {"key": "homestead.io/role", "operator": "Equal", "value": "db", "effect": "NoSchedule"}]
        self.suggest(("lab", "postgres", "app"), ("100m", "200Mi"))
        self.pods = [copy_pod(0, node="b")]
        self.node_list = [self.node("b", "64Gi", taints=[{"key": "homestead.io/role", "value": "db", "effect": "NoSchedule"}])]
        reserve.status(self.job(["sts:lab/postgres"]))
        self.assertEqual(1, len(self.sent))

    def test_a_copys_runtime_overhead_is_asked_for_each_copy(self):
        # n1 1Gi; two copies of 300Mi plus 100Mi overhead: 224 free, 1024 with their own back.
        # At 450Mi each copy asks 550 with its overhead: 1100 > 1024, though 900 would fit.
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2)
        self.suggest(("lab", "postgres", "app"), ("100m", "450Mi"))
        self.pods = [copy_pod(i, memory="300Mi", overhead={"memory": "100Mi"}) for i in (0, 1)]
        self.node_memory = "1Gi"
        self.assertIn("n1 has no room for its 2 copies at the new reservation of 550 MiB",
                      reserve.status(self.job(["sts:lab/postgres"]))[2])
        self.assertEqual([], self.sent)

    def stuck_job(self, pod):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2)
        self.pods = [copy_pod(0, memory="100Mi"), copy_pod(1, memory="100Mi")]
        item = self.job(["sts:lab/postgres"])
        reserve.status(item)
        self.sts["lab/postgres"]["status"].update(observedGeneration=2, updateRevision="r2", readyReplicas=1)
        self.pods[1] = pod
        return reserve.status(item)

    def test_a_copy_preempting_others_or_just_found_unplaced_is_waited_for(self):
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        self.assertEqual("running", self.stuck_job(copy_pod(1, node=None, revision="r2", unschedulable=True, nominated="n1"))[0])
        self.setUp()
        self.assertEqual("running", self.stuck_job(copy_pod(1, node=None, revision="r2", unschedulable=True, unschedulable_for=10))[0])
        self.setUp()
        self.assertEqual("failed", self.stuck_job(copy_pod(1, node=None, revision="r2", unschedulable=True,
                                                           unschedulable_for=reserve.UNPLACED_FOR + 5))[0])

    def test_the_time_limit_names_the_highest_copy_by_its_number(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=11)
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        self.pods = [copy_pod(i, memory="10Mi") for i in range(11)]
        item = self.job(["sts:lab/postgres"])
        reserve.status(item)
        self.sts["lab/postgres"]["status"].update(observedGeneration=2, updateRevision="r2", readyReplicas=9)
        self.pods[9], self.pods[10] = copy_pod(9, revision="r2", ready=False), copy_pod(10, revision="r2", ready=False)
        item["ref"]["started"] -= 11 * 600 + 1
        self.assertIn("Its copy postgres-10 is not running.", reserve.status(item)[2])

    def test_a_share_of_copies_at_once_is_rounded_up(self):
        # 50% of 3 is 1.5: Kubernetes takes 2 for a StatefulSet, so it is left out.
        self.sts["lab/postgres"] = statefulset("postgres", replicas=3, max_unavailable="50%")
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        self.assertIn("2 copies at once", {s["id"]: s for s in reserve.plan()["skipped"]}["sts:lab/postgres"]["why"])

    # ------------------------------------- StatefulSets: what the job says
    def missing_copy_job(self):
        """postgres with 2 copies, rolling: postgres-1 deleted for the update
        and not created again (a quota, a LimitRange or a webhook refused it)."""
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2)
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        self.pods = [copy_pod(0, memory="100Mi"), copy_pod(1, memory="100Mi")]
        item = self.job(["sts:lab/postgres"])
        reserve.status(item)
        self.sts["lab/postgres"]["status"].update(observedGeneration=2, updateRevision="r2", readyReplicas=1, replicas=1)
        self.pods = self.pods[:1]
        return item

    def test_a_copy_not_created_again_is_waited_for_a_while_then_named(self):
        item = self.missing_copy_job()
        self.assertEqual("running", reserve.status(item)[0])          # first seen missing
        self.assertEqual("postgres-1", item["ref"]["missing"]["copy"])
        item["ref"]["missing"]["since"] -= 10
        self.assertEqual("running", reserve.status(item)[0])          # a copy is often missing for a moment
        item["ref"]["missing"]["since"] -= 55
        state, _, message = reserve.status(item)
        self.assertEqual("failed", state)
        self.assertTrue(message.startswith("lab/postgres cannot restart: its copy postgres-1 was not created again within "
                                           "a minute, so Kubernetes may have refused it (a quota, a limit range or a "
                                           "policy). Its events in Containers say why. The rest were not changed."), message)
        # No pod to delete: once the reservation is set back, the StatefulSet makes it again.
        self.assertIn("If the new reservation is the cause, remove it from the StatefulSet itself (applying a manifest "
                      "without one leaves it in place). The StatefulSet then creates postgres-1 again.", message)
        self.assertNotIn("delete", message)

    def test_a_copy_back_before_the_minute_is_up_is_forgotten(self):
        item = self.missing_copy_job()
        reserve.status(item)
        item["ref"]["missing"]["since"] -= 30
        self.pods.append(copy_pod(1, revision="r2", ready=False))      # created again
        self.assertEqual("running", reserve.status(item)[0])
        self.assertNotIn("missing", item["ref"])

    def test_copies_that_cannot_be_read_are_not_taken_as_missing(self):
        item = self.missing_copy_job()
        get = self.kget
        def kget(path):
            if path == "/api/v1/namespaces/lab/pods":
                raise urllib.error.HTTPError(path, 403, "forbidden", {}, io.BytesIO())
            return get(path)
        keep_bound(self, reserve)
        reserve.bind(kget, self.ksend, usage, managed, ("homestead", "homestead"), {"kube-system"}, lambda: True)
        self.assertEqual("running", reserve.status(item)[0])
        self.assertNotIn("missing", item["ref"])

    def test_a_statefulset_patch_carries_the_version_the_check_read(self):
        self.sts["lab/postgres"] = statefulset("postgres")
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        reserve.status(self.job(["sts:lab/postgres"]))
        self.assertEqual("100", self.sent[0][0][2]["metadata"]["resourceVersion"])
        # A Deployment's patch is as before, with no precondition.
        reserve.status(self.job(["lab/paperless"]))
        self.assertNotIn("metadata", self.sent[1][0][2])

    def test_a_statefulset_changed_after_the_check_is_skipped_as_changed_since_the_review(self):
        self.sts["lab/postgres"] = statefulset("postgres")
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        item = self.job(["sts:lab/postgres"])
        conflict = urllib.error.HTTPError("x", 409, "Conflict", {}, io.BytesIO(
            b'{"message": "the object has been modified; please apply your changes to the latest version and try again"}'))
        keep_bound(self, reserve)
        reserve.bind(self.kget, mock.Mock(side_effect=[conflict]), usage, managed, ("homestead", "homestead"), {"kube-system"}, lambda: True)
        state, _, message = reserve.status(item)
        self.assertEqual(("running", "Skipped lab/postgres: lab/postgres changed since the review"), (state, message))
        self.assertEqual(1, item["ref"]["index"])

    def test_a_deployment_and_a_statefulset_sharing_a_name_since_the_review_are_refused(self):
        self.sts["lab/postgres"] = statefulset("postgres")
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        item = self.job(["sts:lab/postgres", "lab/paperless"])
        self.deps["lab/postgres"] = deployment("postgres")
        self.sts["lab/paperless"] = statefulset("paperless")
        for _ in range(2):
            message = reserve.status(item)[2]
            self.assertIn("A Deployment and a StatefulSet share this name", message)
        self.assertEqual([], self.sent)

    def test_stopping_says_a_statefulset_stuck_on_a_copy_stays_as_it_is(self):
        self.assertIn("An app already restarting finishes with its new reservations, or stays as it is if a copy cannot start",
                      reserve.cancel_plan({})["keeps"])

    def test_room_says_cpu_as_the_dialog_does(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=2)
        self.suggest(("lab", "postgres", "app"), ("200m", "100Mi"))
        self.pods = [copy_pod(0, memory="10Mi"), copy_pod(1, memory="10Mi")]
        self.node_list = [{"metadata": {"name": "n1"}, "spec": {},
                           "status": {"allocatable": {"cpu": "300m", "memory": "64Gi"},
                                      "conditions": [{"type": "Ready", "status": "True"}]}}]
        self.assertIn("n1 has no room for its 2 copies at the new CPU reservation of 20% of a core. "
                      "They need 40% of a core there, and 30% of a core is free for them.",
                      reserve.status(self.job(["sts:lab/postgres"]))[2])
        self.assertEqual("1.5 cores", reserve._cpu_words(1500))

    # ------------------------------------------------------------ totals
    def test_the_total_covers_exactly_the_ticked_apps_once_per_copy(self):
        self.deps["lab/web"]["spec"]["replicas"] = 2
        totals = reserve.plan(["lab/paperless", "lab/web", "lab/frigate"])["totals"]
        # paperless 60m/480Mi; web (20m/64Mi + 10m/32Mi) x2; frigate 180m/528Mi from 50m/128Mi
        self.assertEqual({"cpu_now_m": 50, "cpu_m": 300, "memory_now_mi": 128, "memory_mi": 1200}, totals)
        self.assertEqual({"cpu_now_m": 50, "cpu_m": 180, "memory_now_mi": 128, "memory_mi": 528},
                         reserve.plan(["lab/frigate"])["totals"])

    def test_a_stopped_app_adds_nothing_to_the_total(self):
        self.deps["lab/paperless"]["spec"]["replicas"] = 0
        self.assertEqual({"cpu_now_m": 0, "cpu_m": 0, "memory_now_mi": 0, "memory_mi": 0},
                         reserve.plan(["lab/paperless"])["totals"])

    def test_nothing_ticked_totals_nothing(self):
        self.assertEqual({"cpu_now_m": 0, "cpu_m": 0, "memory_now_mi": 0, "memory_mi": 0}, reserve.plan([])["totals"])

    def test_a_statefulset_with_no_replica_count_counts_one_copy(self):
        self.sts["lab/postgres"] = statefulset("postgres", replicas=None)
        self.suggest(("lab", "postgres", "app"), ("100m", "512Mi"))
        self.assertEqual({"cpu_now_m": 0, "cpu_m": 100, "memory_now_mi": 0, "memory_mi": 512},
                         reserve.plan(["sts:lab/postgres"])["totals"])

    def test_the_default_ticks_are_totalled(self):
        # paperless and web, the two reserving nothing: 60m/480Mi + 30m/96Mi
        self.assertEqual({"cpu_now_m": 0, "cpu_m": 90, "memory_now_mi": 0, "memory_mi": 576}, reserve.plan()["totals"])


if __name__ == "__main__":
    unittest.main()
