"""Only a fresh, healthy cluster with its reviewed workloads and data can advance."""
import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_combination_health as health
import homestead_lease_clock as LEASE_CLOCK


NOW = datetime(2026, 10, 15, tzinfo=timezone.utc)
READY = [{"type": "Ready", "status": "True"}]


def obj(name, ns="", spec=None, status=None, **meta):
    return {"metadata": dict({"name": name, "uid": ns + "-" + name, "generation": 1}, **({"namespace": ns} if ns else {}), **meta),
            "spec": spec or {}, "status": status or {}}


def cluster(count=3):
    api = {}
    for path in ("nodes", "pods", "persistentvolumes", "persistentvolumeclaims"):
        api["/api/v1/" + path] = []
    api[health.LEASES] = []
    for kind in ("deployments", "statefulsets", "daemonsets", "replicasets"):
        api[health.APPS + kind] = []
    for kind in ("virtualmachines", "virtualmachineinstances"):
        api[health.KV + kind] = []
    for kind in ("nodes", "volumes", "replicas", "engines"):
        api[health.LH + kind] = []
    for i in range(count):
        name = "host-" + str(i)
        api["/api/v1/nodes"].append(obj(name, labels={"node-role.kubernetes.io/control-plane":"true", "node-role.kubernetes.io/etcd":"true"},
                                        status={"conditions": READY + [{"type":kind, "status":"False"} for kind in
                                                                       ("DiskPressure","PIDPressure","MemoryPressure")]}))
        api[health.LEASES].append(obj(name,"kube-node-lease", spec={"holderIdentity":name,"renewTime":NOW.isoformat(),"leaseDurationSeconds":40}))
        api[health.LH+"nodes"].append(obj(name, status={"diskStatus": {"hdd": {"diskUUID":"disk-"+name,
                        "conditions": READY + [{"type":"Schedulable","status":"True"}]}}}))
    generation = {"observedGeneration":1, "readyReplicas":1, "updatedReplicas":1, "availableReplicas":1}
    api[health.APPS+"deployments"] = [obj("radarr","lab", {"replicas":1}, generation), obj("halted","lab", {"replicas":0}),
                                      obj("coredns","kube-system", {"replicas":1}, generation.copy())]
    api[health.APPS+"daemonsets"] = [obj("manager","longhorn-system",{}, {"observedGeneration":1, "numberReady":count,
                                         "numberAvailable":count,"updatedNumberScheduled":count,"desiredNumberScheduled":count})]
    api[health.APPS+"statefulsets"] = [obj("db","lab",{"replicas":1},generation.copy())]
    live = {"phase":"Running","conditions":READY,"containerStatuses":[{"ready":True}]}
    def owner(kind, uid):
        return [{"kind":kind, "uid":uid, "controller":True}]
    api[health.APPS+"replicasets"] = [obj(n+"-rs", ns,ownerReferences=owner("Deployment",ns+"-"+n))
                                      for n,ns in (("radarr","lab"),("coredns","kube-system"))]
    api["/api/v1/pods"] = [obj("radarr-1", "lab", {"nodeName":"host-0","volumes":[{"persistentVolumeClaim":{"claimName":"nas-data"}}]},
                                 live.copy(), ownerReferences=owner("ReplicaSet","lab-radarr-rs")),
                           obj("coredns-1","kube-system",{"nodeName":"host-0"},live.copy(), ownerReferences=owner("ReplicaSet","kube-system-coredns-rs")),
                           obj("db-0","lab",{"nodeName":"host-0"},live.copy(),ownerReferences=owner("StatefulSet","lab-db")),
                           obj("virt-launcher-windows","lab",{"nodeName":"host-0","restartPolicy":"Never"},live.copy(),
                               labels={"kubevirt.io":"virt-launcher", "kubevirt.io/created-by":"vmi-windows"},
                               ownerReferences=owner("VirtualMachineInstance","vmi-windows")),
                           obj("job-suspended","lab",status={"phase":"Pending"},ownerReferences=[{"kind":"Job"}])]
    api["/api/v1/pods"].extend(obj("manager-"+str(i),"longhorn-system",{"nodeName":"host-"+str(i)},live.copy(),
                                   ownerReferences=owner("DaemonSet","longhorn-system-manager")) for i in range(count))
    api["/api/v1/persistentvolumeclaims"] = [obj("nas-data", "lab", {"volumeName":"pv-1"},{"phase":"Bound"})]
    api["/api/v1/persistentvolumes"] = [obj("pv-1", spec={"claimRef":{"uid":"lab-nas-data"},
                            "csi":{"driver":"driver.longhorn.io","volumeHandle":"backend"}},status={"phase":"Bound"})]
    mode = {}
    owner = [{"uid":"-backend"}]
    for i in range(min(count,2)):
        host, name = "host-"+str(i), "copy-"+str(i)
        mode[name] = "RW"
        api[health.LH+"replicas"].append(obj(name, "longhorn-system", {"volumeName":"backend", "active":True, "healthyAt":"last",
                    "nodeID":host,"diskID":"disk-"+host}, {"currentState":"running"},ownerReferences=owner))
    api[health.LH+"engines"] = [obj("engine", "longhorn-system", {"volumeName":"backend","active":True},
                                   {"currentState":"running","replicaModeMap":mode}, ownerReferences=owner)]
    api[health.LH+"volumes"] = [obj("backend", spec={"numberOfReplicas":len(mode)}, status={"state":"attached","robustness":"healthy"}),
                                obj("unused", spec={"numberOfReplicas":2},status={"state":"detached","robustness":"unknown"})]
    api[health.KV+"virtualmachines"] = [obj("windows", "lab", {"runStrategy":"Manual"},{"ready":True}),
                                         obj("stopped", "lab", {"runStrategy":"Halted"},{"printableStatus":"Stopped"})]
    api[health.KV+"virtualmachineinstances"] = [obj("windows","lab",uid="vmi-windows",status={"phase":"Running","conditions":READY,"nodeName":"host-0"},
                                                     ownerReferences=[{"kind":"VirtualMachine","uid":"lab-windows"}])]
    return api


def observe(api, *, baseline=None, jobs=(), ready="ok", now=NOW):
    return health.observe(lambda path: {"items":api[path]}, {"k3s":"v1", "kubevirt":"v1", "longhorn":"v1"},
                          baseline=baseline, jobs=jobs, readyz=lambda path: ready if path=="/readyz" else "", now=now)


class HealthTests(unittest.TestCase):
    def setUp(self):
        LEASE_CLOCK.forget()
        self.addCleanup(LEASE_CLOCK.forget)
        self.seen_at = [5000.0]     # this copy's monotonic clock
        patcher = mock.patch.object(LEASE_CLOCK, "_clock", lambda: self.seen_at[0])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_host_whose_clock_is_off_has_a_current_heartbeat_while_it_renews(self):
        # #1747: 6 s ahead read as "no current kubelet heartbeat", and so did 200 s behind.
        for offset in (6, -200):
            with self.subTest(offset=offset):
                LEASE_CLOCK.forget()
                api = cluster()
                api[health.LEASES][1]["spec"]["renewTime"] = (NOW + timedelta(seconds=offset)).isoformat()
                observe(api)

    def test_a_host_that_stopped_renewing_has_no_current_heartbeat_whatever_its_clock(self):
        # Its clock is 30 s ahead: 41 s after its last renewal the stamp still reads 11 s old.
        api = cluster()
        api[health.LEASES][1]["spec"]["renewTime"] = (NOW + timedelta(seconds=30)).isoformat()
        observe(api)
        self.seen_at[0] += 41
        for index in (0, 2):        # the other hosts renew
            api[health.LEASES][index]["spec"]["renewTime"] = (NOW + timedelta(seconds=40)).isoformat()
        with self.assertRaisesRegex(health.NotSettled, "Host host-1 has no current kubelet heartbeat"):
            observe(api, now=NOW + timedelta(seconds=41))

    def test_fresh_read_accepts_ready_workloads_and_deliberately_stopped_jobs_apps_and_vms(self):
        for count in (1,3):
            api = cluster(count)
            with self.subTest(count=count):
                review = observe(api)
                self.assertEqual({"backend":["-backend", min(count,2)]}, review["volumes"])
                self.assertEqual({"lab/nas-data":["lab-nas-data","-pv-1","backend"]}, review["claims"])
                self.assertIn("VirtualMachine/lab/windows", review["workloads"])
                self.assertNotIn("VirtualMachine/lab/stopped", review["workloads"])
                api[health.APPS+"deployments"][2]["metadata"]["uid"] = "new-platform-controller"
                api[health.APPS+"replicasets"][1]["metadata"]["ownerReferences"][0]["uid"] = "new-platform-controller"
                self.assertEqual(review, observe(api, baseline=review))

    def test_preflight_refuses_dormant_quorum_pressure_lost_copies_and_active_storage_work(self):
        changes = [
            (lambda a:a[health.LEASES][1]["spec"].update(renewTime="2025-01-01T00:00:00Z"), "heartbeat"),
            (lambda a:a["/api/v1/nodes"][1]["status"].update(conditions=[{"type":"Ready","status":"Unknown"}]), "Host host-1"),
            (lambda a:a["/api/v1/nodes"][0]["spec"].update(unschedulable=True), "Host host-0"),
            (lambda a:a["/api/v1/nodes"][2]["metadata"].update(labels={}), "control-plane layout"),
            (lambda a:a["/api/v1/nodes"][2]["status"]["conditions"].append({"type":"MemoryPressure","status":"Unknown"}), "MemoryPressure"),
            (lambda a:a[health.LH+"volumes"][0]["status"].update(robustness="degraded"), "lab/nas-data"),
            (lambda a:a[health.LH+"volumes"][0]["metadata"].update(annotations={health.PAUSE.KEY:"broken"}), "retries are paused"),
            (lambda a:a[health.LH+"replicas"][1]["spec"].update(nodeID="host-0"), "independent"),
            (lambda a:a[health.LH+"replicas"][1]["spec"].update(failedAt="last"), "independent"),
            (lambda a:a[health.LH+"engines"][0]["status"]["replicaModeMap"].update({"copy-0":"WO"}), "independent"),
            (lambda a:a[health.LH+"engines"][0]["status"].update(rebuildStatus={"copy":{"error":"disk error"}}), "rebuild"),
            (lambda a:a[health.LH+"nodes"][0]["status"]["diskStatus"]["hdd"]["conditions"][1].update(status="False"), "disk-host-0"),
            (lambda a:a["/api/v1/persistentvolumes"][0]["spec"]["claimRef"].update(uid="other"), "bound disk"),
            (lambda a:a[health.APPS+"daemonsets"][0]["status"].update(numberAvailable=1), "DaemonSet"),
            (lambda a:a[health.APPS+"statefulsets"][0]["status"].update(observedGeneration=0), "StatefulSet"),
            (lambda a:a[health.APPS+"deployments"][0]["status"].update(readyReplicas=0), "Deployment"),
            (lambda a:a["/api/v1/pods"][0]["status"].update(conditions=[]), "radarr-1"),
            (lambda a:a["/api/v1/pods"].pop(0), "live Ready pods"),
            (lambda a:a[health.APPS+"replicasets"][0]["metadata"]["ownerReferences"][0].update(uid="other"), "live Ready pods"),
            (lambda a:a[health.KV+"virtualmachineinstances"][0]["status"].update(conditions=[]), "windows"),
            (lambda a:a[health.KV+"virtualmachineinstances"][0]["status"].update(migrationState={"completed":False}), "migration"),
            (lambda a:a["/api/v1/pods"].pop(3), "launcher pod"),
            (lambda a:a["/api/v1/pods"][3]["metadata"].update(labels={"kubevirt.io":"helper"}), "launcher pod"),
            (lambda a:a[health.KV+"virtualmachineinstances"][0]["status"].update(nodeName="host-1"), "launcher pod"),
        ]
        for change, reason in changes:
            api = copy.deepcopy(cluster())
            change(api)
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError,reason):
                observe(api)
        with self.assertRaisesRegex(ValueError,"API readiness"):
            observe(cluster(), ready="datastore unavailable")
        with self.assertRaisesRegex(ValueError,"snapshot"):
            observe(cluster(), jobs=[{"kind":"snapshot-delete","status":"running","title":"delete snapshot"}])
        observe(cluster(), jobs=[{"kind":"combination-move","status":"running"},{"kind":"platform-upgrade","status":"succeeded"}])

    def test_live_storage_wait_names_the_claim_and_progress_and_prioritizes_faults(self):
        api = cluster()
        status = api[health.LH+"engines"][0]["status"]
        status["rebuildStatus"] = {"copy": {"isRebuilding": True, "progress": 41}}
        with self.assertRaisesRegex(health.NotSettled, "lab/nas-data .*copy rebuild .*41%"):
            observe(api)
        status["purgeStatus"] = {"copy": {"isPurging": True, "progress": 12}}
        with self.assertRaisesRegex(health.NotSettled, "snapshot cleanup .*12%.*1 more"):
            observe(api)
        status["restoreStatus"] = {"copy": {"error": "raw diagnostic"}}
        with self.assertRaisesRegex(ValueError, "restore failed for lab/nas-data") as failure:
            observe(api)
        self.assertNotIsInstance(failure.exception, health.NotSettled)
        self.assertNotIn("raw diagnostic", str(failure.exception))

    def test_a_cluster_still_settling_after_a_step_is_told_apart_from_a_real_problem(self):
        # A move waits a while for these after a step; anything else pauses it at once.
        settling = [
            lambda a:a[health.LEASES][1]["spec"].update(renewTime="2025-01-01T00:00:00Z"),
            lambda a:a["/api/v1/nodes"][1]["status"].update(conditions=[{"type":"Ready","status":"Unknown"}]),
            lambda a:a["/api/v1/nodes"][0]["spec"].update(unschedulable=True),
            lambda a:a["/api/v1/nodes"][2]["status"]["conditions"].append({"type":"MemoryPressure","status":"Unknown"}),
            lambda a:a[health.LH+"volumes"][0]["status"].update(robustness="degraded"),
            lambda a:a[health.LH+"replicas"][1]["spec"].update(failedAt="last"),
            lambda a:a[health.LH+"engines"][0]["status"]["replicaModeMap"].update({"copy-0":"WO"}),
            lambda a:a[health.LH+"engines"][0]["status"].update(currentState="starting"),
            lambda a:a[health.LH+"engines"][0]["status"].update(rebuildStatus={"copy":{"isRebuilding":True,"progress":40}}),
            lambda a:a[health.LH+"engines"][0]["status"].update(restoreStatus={"copy":{"isRestoring":True,"progress":10}}),
            lambda a:a[health.LH+"engines"][0]["status"].update(backupStatus={"b":{"state":"in_progress"}}),
            lambda a:a[health.APPS+"daemonsets"][0]["status"].update(numberAvailable=1),
            lambda a:a[health.APPS+"statefulsets"][0]["status"].update(observedGeneration=0),
            lambda a:a[health.APPS+"deployments"][0]["status"].update(readyReplicas=0),
            lambda a:a["/api/v1/pods"][0]["status"].update(conditions=[]),
            lambda a:a["/api/v1/pods"].pop(0),
            lambda a:a[health.KV+"virtualmachines"][0]["status"].update(ready=False),
            lambda a:a[health.KV+"virtualmachineinstances"][0]["status"].update(conditions=[]),
            lambda a:a[health.KV+"virtualmachineinstances"][0]["status"].update(migrationState={"completed":False}),
            lambda a:a["/api/v1/pods"].pop(3),
        ]
        for index, change in enumerate(settling):
            api = cluster()
            change(api)
            with self.subTest(settling=index), self.assertRaises(health.NotSettled):
                observe(api)
        with self.assertRaises(health.NotSettled):
            observe(cluster(), ready="datastore unavailable")
        def unreadable(path):
            raise OSError("connection refused")
        with self.assertRaises(health.NotSettled):
            health.observe(unreadable, {"k3s":"v1"}, jobs=[], readyz=lambda _:"ok", now=NOW)
        problems = [
            lambda a:a["/api/v1/nodes"][2]["metadata"].update(labels={}),
            lambda a:a[health.LH+"volumes"][0]["metadata"].update(annotations={health.PAUSE.KEY:"broken"}),
            lambda a:a[health.LH+"nodes"][0]["status"]["diskStatus"]["hdd"]["conditions"][1].update(status="False"),
            lambda a:a["/api/v1/persistentvolumes"][0]["spec"]["claimRef"].update(uid="other"),
            # A faulted volume, or a rebuild or restore that reports an error, is a fault: it pauses at once.
            lambda a:a[health.LH+"volumes"][0]["status"].update(robustness="faulted"),
            lambda a:a[health.LH+"engines"][0]["status"].update(rebuildStatus={"copy":{"error":"disk error"}}),
            lambda a:a[health.LH+"engines"][0]["status"].update(restoreStatus={"copy":{"error":"backup unreadable"}}),
            lambda a:a[health.KV+"virtualmachines"][0]["spec"].update(runStrategy="Sometimes"),
        ]
        for index, change in enumerate(problems):
            api = cluster()
            change(api)
            with self.subTest(problem=index), self.assertRaises(ValueError) as caught:
                observe(api)
            self.assertNotIsInstance(caught.exception, health.NotSettled, str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            observe(cluster(), jobs=[{"kind":"snapshot-delete","status":"running","title":"delete snapshot"}])
        self.assertNotIsInstance(caught.exception, health.NotSettled)

    def test_reviewed_healthy_objects_must_not_silently_disappear_or_be_replaced(self):
        def replaced(a):
            a[health.APPS+"deployments"][0]["metadata"].update(uid="other")
            a[health.APPS+"replicasets"][0]["metadata"]["ownerReferences"][0].update(uid="other")
        for change in (replaced,
                       lambda a:a[health.APPS+"deployments"][0]["spec"].update(replicas=0),
                       lambda a:a[health.APPS+"deployments"].pop(2),
                       lambda a:a[health.KV+"virtualmachineinstances"].clear(),
                       lambda a:a["/api/v1/nodes"][1]["metadata"].update(uid="rebuilt"),
                       lambda a:a["/api/v1/persistentvolumes"][0]["metadata"].update(uid="replacement")):
            api = cluster()
            baseline = observe(api)
            change(api)
            with self.subTest(change=change), self.assertRaises(ValueError) as caught:
                observe(api, baseline=baseline)
            # A real change since the review pauses a move at once; it never counts as settling.
            self.assertNotIsInstance(caught.exception, health.NotSettled, str(caught.exception))

    def test_incomplete_or_unreadable_data_cannot_look_healthy(self):
        api = cluster()
        for path in (health.LEASES, health.LH+"engines", health.KV+"virtualmachines", "/api/v1/persistentvolumeclaims"):
            def read(address):
                if address == path:
                    return {"items":[],"metadata":{"continue":"next"}}
                return {"items":api[address]}
            with self.subTest(path=path), self.assertRaises(ValueError):
                health.observe(read, {"kubevirt":"v1","longhorn":"v1"}, jobs=[], readyz=lambda _:"ok", now=NOW)
