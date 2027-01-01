"""Reviewed cluster shutdown, coordinated independently of Homestead's data disk.

The Secret is both a singleton lock and a durable journal. Power helpers only
act on a short-lived commit for their own boot, after every consumer has left.
Neither a missing API nor an expired worker is evidence that a host is off.

Coming back needs no console: just before power is committed a small
recovery Deployment is made - Homestead's image and account, no volumes,
tolerating cordoned hosts. It starts again with the hosts, and once every
one is Ready on a new boot it recovers as the dialog would - scheduling as it
was, the VMs and Homestead's copies started again - and removes itself.
Homestead then starts on the uncordoned hosts.
"""
import base64
import contextlib
import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

import homestead_kube as KUBE
import homestead_maintenance as M
import homestead_names as NAMES

NAME = "homestead-cluster-shutdown"
JOURNAL_TYPE = "homestead.io/cluster-shutdown"
LEGACY_RECHECK = 600
legacy_clock = time.monotonic
ANNOTATION = "homestead.io/cluster-shutdown"
KIND = "cluster-shutdown"
CONFIRM = "SHUT DOWN CLUSTER"
# What may start a shutdown when no person does, and how its job names it.
ORIGINS = {"ups": "the UPS rule"}
LH = "/apis/longhorn.io/v1beta2/volumes"
INFRA = {"kube-system", "longhorn-system"}
LIFETIME = 1800
ADMISSION = "/apis/admissionregistration.k8s.io/v1/"
HELD_BY = "homestead.io/held-for-power"
HELD_AS = "homestead.io/held-as"
VMI = "/apis/kubevirt.io/v1/virtualmachineinstances"
SUBRESOURCES = "/apis/subresources.kubevirt.io/v1"
VM_API = "/apis/kubevirt.io/v1"


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def inventory(get, path, optional_api=False):
    value = KUBE.get_optional(path, read=get) if optional_api else get(path)
    if value is None:
        return []
    if not isinstance(value.get("items"), list) or value.get("metadata", {}).get("continue"):
        raise ValueError("Incomplete shutdown inventory: " + path)
    return value["items"]


LH_ATTACHMENTS = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system/volumeattachments"
# Attachments that only rebuild a replica, with no frontend: Longhorn's offline
# rebuilding, and Homestead's stand-in for it. Nothing writes to the volume.
REBUILD_TICKETS = ("volume-rebuilding-controller",)
REBUILD_IDS = ("homestead-rebuild",)


def rebuild_only(attachments):
    """Volumes attached only so a copy can be rebuilt."""
    out = set()
    for attachment in attachments:
        tickets = (attachment.get("spec") or {}).get("attachmentTickets") or {}
        if tickets and all(t.get("type") in REBUILD_TICKETS or key in REBUILD_IDS for key, t in tickets.items()):
            out.add(attachment["metadata"]["name"])
    return out


def identity(obj):
    m = obj.get("metadata", {})
    return [m.get("namespace", ""), m["name"], m["uid"]]


def node_row(node):
    return {"name": node["metadata"]["name"], "uid": node["metadata"]["uid"],
            "boot_id": node.get("status", {}).get("nodeInfo", {}).get("bootID", ""),
            "cordoned": node.get("spec", {}).get("unschedulable", False),
            "ready": any(c.get("type") == "Ready" and c.get("status") == "True"
                         for c in node.get("status", {}).get("conditions", []))}


def helper(pod, uid):
    return bool(uid) and any(o.get("kind") == "Secret" and o.get("uid") == uid
                            for o in pod.get("metadata", {}).get("ownerReferences", []))


def disk_change_of(pod, namespace):
    """The disk change whose script this pod runs, as homestead_hostrun marked it
    ("" for any other pod). It holds no volume and is never drained: the review
    asks about it instead, and a shutdown that goes ahead leaves it to finish."""
    if not M.drainable(pod) or not M.own_host_command(pod) or pod["metadata"].get("namespace") != namespace:
        return ""
    return str(NAMES.annotation_of(pod["metadata"], "disk-change") or "")[:200]


def consumer(pod, namespace=None):
    return (M.drainable(pod) and pod.get("metadata", {}).get("namespace") not in INFRA
            and not disk_change_of(pod, namespace))


# How long a disruption budget may refuse an eviction, once every host is
# cordoned, before its pod is stopped with a graceful delete: long enough for
# a budget waiting on a pod that is already stopping, nothing more.
BUDGET_WAIT = 30
DRAIN_STATES = {"evicting": "evicting", "stopping": "stopping",
                "budget": f"held by a disruption budget, stopped directly within {BUDGET_WAIT} s"}


def drain_message(rows, done, total, own=False):
    """One line on where a drain has got to: how many of the reviewed pods
    have stopped, and what the rest are waiting for."""
    if own:
        head = "Stopping Homestead"
    else:
        head = f"Stopping applications: {done} of {total} pod{'s' if total != 1 else ''} stopped"
    parts = []
    for state, words in DRAIN_STATES.items():
        names = [row["pod"] for row in rows if row["state"] == state]
        if names:
            more = f" and {len(names) - 4} more" if len(names) > 4 else ""
            parts.append(f"{words}: {', '.join(names[:4])}{more}")
    if parts:
        parts[0] = parts[0][:1].upper() + parts[0][1:]
    return head + (". " + "; ".join(parts) if parts else "") + ". Homestead stays online" * (not own)


def admission_pods(get, pods):
    """Keep webhook backends alive so eviction and recovery can still be admitted."""
    services = set()
    for kind in ("mutatingwebhookconfigurations", "validatingwebhookconfigurations"):
        for config in inventory(get, ADMISSION + kind):
            for webhook in config.get("webhooks", []):
                service = webhook.get("clientConfig", {}).get("service")
                if service:
                    services.add((service["namespace"], service["name"]))
    keep = []
    for ns, name in sorted(services):
        service = get(f"/api/v1/namespaces/{ns}/services/{name}")
        selector = service.get("spec", {}).get("selector")
        if not selector:
            raise ValueError(f"Admission service {ns}/{name} has no pod selector. Its part in the shutdown cannot be checked.")
        keep.extend(p for p in pods if p["metadata"].get("namespace") == ns and
                    all(p["metadata"].get("labels", {}).get(k) == v for k, v in selector.items()) and M.drainable(p))
    return {p["metadata"]["uid"]: p for p in keep}


DISK_CHANGE_FIRST = ". Start this when it has finished."


def with_disk_change(state, message):
    """The job's message, with the disk change the shutdown did not wait for."""
    what = state.get("disk_change")
    return f"{message} It started while a disk change was still running: {what}." if what else message


@contextlib.contextmanager
def _job_store(ops):
    """The job store held for the block. Busy or unreadable is a refusal, before
    anything is written: the UPS rule tries again after one."""
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(ops.transaction())
        except OSError as error:        # TimeoutError is one
            raise ValueError("The saved jobs could not be read or are in use. Try again.") from error
        yield


class Shutdown:
    def __init__(self, get, send, namespace, pod, image, enabled=True, busy=lambda: [], disk_change=lambda: "",
                 helpers=None, clock=time.time, sleep=time.sleep):
        self.get, self.send, self.ns, self.pod = get, send, namespace, pod
        # Where Homestead's host helpers run (homestead_hostrun): the apps'
        # namespace, which on a Helm install is not Homestead's own.
        self.helpers = helpers or namespace
        self.image, self.enabled, self.busy, self.disk_change = image, enabled, busy, disk_change
        self.clock, self.sleep = clock, sleep
        self.path = f"/api/v1/namespaces/{namespace}/secrets/{NAME}"

    # namespace -> when its legacy ConfigMap was last seen absent (#985): the
    # write fence reads the journal before writes, and asking for a ConfigMap
    # no current Homestead creates doubled that. It is asked again after
    # LEGACY_RECHECK seconds.
    _legacy_absent = {}

    def read(self):
        journal = KUBE.get_optional(self.path, read=self.get)
        if journal is None:
            # Never migrate power authority from the old, lower-trust journal.
            # An unfinished preview installation needs manual inspection first.
            seen = self._legacy_absent.get(self.ns)
            if seen is not None and 0 <= legacy_clock() - seen < LEGACY_RECHECK:
                return None
            legacy = KUBE.get_optional(f"/api/v1/namespaces/{self.ns}/configmaps/{NAME}", read=self.get)
            if legacy is not None:
                self._legacy_absent.pop(self.ns, None)
                raise ValueError("An older shutdown ConfigMap was found. Check and remove its helpers and record from a cluster console before starting another shutdown.")
            self._legacy_absent[self.ns] = legacy_clock()
            return None
        if journal.get("kind") != "Secret" or journal.get("type") != JOURNAL_TYPE:
            raise ValueError("The shutdown record has an unexpected type, so no host was shut down")
        journal["data"] = {key: base64.b64decode(value, validate=True).decode("utf-8")
                           for key, value in journal["data"].items()}
        return journal

    def write(self, method, path, journal):
        # Keep the entire authority (plan, phase, readiness, cancellation and
        # power commit) behind Secret RBAC, never ConfigMap write permission.
        body = {**journal, "data": {key: base64.b64encode(value.encode("utf-8")).decode("ascii")
                                   for key, value in journal["data"].items()}}
        return self.send(method, path, body)

    def state(self):
        journal = self.read()
        return json.loads(journal["data"]["state"]) if journal else None

    def change(self, fn, uid=None):
        # Compare-and-swap also serializes cancellation against final commit.
        for _ in range(8):
            journal = self.read()
            if not journal or (uid and journal["metadata"]["uid"] != uid):
                raise ValueError("The shutdown record changed, so no host was shut down")
            fn(journal["data"])
            try:
                return self.write("PUT", self.path, journal)
            except urllib.error.HTTPError as error:
                if error.code != 409:
                    raise
        raise ValueError("The shutdown record is busy. Check its progress.")

    def disk_changes(self, pods=()):
        """The disk changes running now, each once: the one that holds its host's
        disks, and any whose script still runs in its pod after the copy of
        Homestead that started it stopped."""
        try:
            held = self.disk_change()
        except Exception:       # no proof that none runs
            held = "Whether a disk change is running could not be read"
        return list(dict.fromkeys(w for w in [held, *(disk_change_of(p, self.helpers) for p in pods)] if w))

    def review(self, journal_uid=None):
        nodes = sorted((node_row(n) for n in inventory(self.get, "/api/v1/nodes")), key=lambda n: n["name"])
        pods = inventory(self.get, "/api/v1/pods")
        own = self.get(f"/api/v1/namespaces/{self.ns}/pods/{self.pod}")
        admission = admission_pods(self.get, pods)
        targets = [p for p in pods if consumer(p, self.helpers) and not helper(p, journal_uid) and p["metadata"]["uid"] not in admission]
        problems = []
        if any(v.get("persistentVolumeClaim") for p in admission.values() for v in p.get("spec", {}).get("volumes", [])):
            problems.append("An admission webhook uses a persistent volume, so it needs its own shutdown plan")
        if not self.enabled:
            problems.append("Host power control is disabled on this installation")
        if not nodes or any(not n["ready"] or not n["boot_id"] or not n["uid"] for n in nodes):
            problems.append("Every host must be Ready with a verified identity and boot ID")
        own_node = own.get("spec", {}).get("nodeName")
        if own_node not in {n["name"] for n in nodes} or not any(identity(p) == identity(own) for p in targets):
            problems.append("Homestead's running pod and host could not be verified")
        deployment = self.get(f"/apis/apps/v1/namespaces/{self.ns}/deployments/homestead")
        selector = deployment.get("spec", {}).get("selector")
        siblings = [p for p in pods if p.get("metadata", {}).get("namespace") == self.ns
                    and M.selected(selector, p.get("metadata", {}).get("labels", {}))
                    and p.get("status", {}).get("phase") not in ("Succeeded", "Failed")]
        # Several copies run as one while the cluster shuts down - the one
        # this review ran on - and go back to their number on recovery.
        copies = int(deployment.get("spec", {}).get("replicas", 1) or 1)
        if not any(identity(p) == identity(own) for p in siblings):
            problems.append("Homestead's running pod does not belong to its Deployment. Refresh and review again.")
        vmis = [v for v in inventory(self.get, VMI, True) if v.get("status", {}).get("phase") not in ("Succeeded", "Failed")]
        managed = [v for v in vmis if any(o.get("kind") == "VirtualMachine" and o.get("controller")
                                          for o in v.get("metadata", {}).get("ownerReferences") or [])]
        loose = ["/".join(identity(v)[:2]) for v in vmis if v not in managed]
        if loose:
            problems.append("Stop these by hand first. No VirtualMachine manages them, so they could not be started again: "
                            + ", ".join(loose[:12]))
        live_vms = ["/".join(identity(v)[:2]) for v in vmis]
        maintenance = M.inventory(self.get, targets, namespace=self.ns)
        problems.extend(maintenance["blockers"])
        problems.extend(str(v) for v in self.busy())
        # Not for the coordinator's own review: none starts once the shutdown's job
        # is saved, and one still running then was waited for long enough.
        changes = [] if journal_uid else self.disk_changes(pods)
        disk_blockers = [w + DISK_CHANGE_FIRST for w in changes]
        problems.extend(disk_blockers)
        volumes = inventory(self.get, LH, True)
        pvs = inventory(self.get, "/api/v1/persistentvolumes")
        handles = {v["metadata"]["name"] for v in volumes}
        if any(p.get("spec", {}).get("csi", {}).get("driver") == "driver.longhorn.io" and
               p["spec"]["csi"].get("volumeHandle") not in handles for p in pvs):
            problems.append("A Longhorn persistent volume is missing from the volume inventory")
        # Longhorn has no live health for a detached volume and says unknown.
        if any(v.get("status", {}).get("robustness") == "faulted" or
               (v.get("status", {}).get("robustness") == "unknown" and v.get("status", {}).get("state") != "detached")
               for v in volumes):
            problems.append("Repair faulted or unknown Longhorn volumes before shutting down")
        old = self.state()
        if old and old["phase"] != "released" and not journal_uid:
            problems.append("An earlier shutdown needs attention. Open its progress.")
        snapshot = {"nodes": nodes, "pods": M.pod_snapshot(targets), "own": identity(own),
                    "own_node": own_node, "image": self.image,
                    "service_account": own.get("spec", {}).get("serviceAccountName"),
                    "pull_secrets": own.get("spec", {}).get("imagePullSecrets", []),
                    "admission": M.pod_snapshot(list(admission.values())),
                    "volumes": sorted(identity(v) for v in volumes), "budgets": maintenance["budgets"],
                    "copies": copies, "vms": sorted(identity(v) for v in managed), "helpers": self.helpers}
        if not snapshot["service_account"] or not re.search(r"@sha256:[a-f0-9]{64}$", self.image):
            problems.append("A verified Homestead image digest and service account are required")
        if len(encode(snapshot)) > 400000:
            problems.append("This cluster exceeds the shutdown journal size limit")
        return {"ready": not problems, "blockers": problems, "disk_blockers": disk_blockers, "review_token": hashlib.sha256(encode(snapshot).encode()).hexdigest(),
                "confirm": CONFIRM, "nodes": nodes, "homestead_node": own_node, "pods": len(targets) - 1,
                "vms": live_vms, "volumes": len(volumes), "local_storage": maintenance["local_storage"],
                "homestead_copies": copies,
                "warnings": maintenance.get("waiting", []),
                "snapshot": snapshot}

    def pod_body(self, state, uid, mode, node, index=None):
        suffix = "coordinator" if index is None else str(index)
        args = ["python3", "/srv/homestead_cluster_shutdown.py", mode, self.ns, uid, state["run"]]
        if index is not None:
            args.append(str(index))
        spec = {"nodeName": node, "restartPolicy": "Never", "activeDeadlineSeconds": LIFETIME + 120,
                "serviceAccountName": state["plan"]["service_account"],
                "imagePullSecrets": state["plan"]["pull_secrets"], "tolerations": [{"operator": "Exists"}],
                "containers": [{"name": "shutdown", "image": self.image, "command": args,
                                "resources": {"requests": {"cpu": "10m", "memory": "32Mi"}, "limits": {"memory": "128Mi"}}}]}
        if mode == "agent":
            spec.update(hostPID=True, hostNetwork=True)
            spec["containers"][0]["securityContext"] = {"privileged": True, "runAsUser": 0, "runAsGroup": 0}
        return {"apiVersion": "v1", "kind": "Pod",
                "metadata": {"name": f"homestead-shutdown-{state['run']}-{suffix}", "namespace": self.ns,
                             "labels": {"homestead.io/task": KIND},
                             "ownerReferences": [{"apiVersion": "v1", "kind": "Secret", "name": NAME, "uid": uid}]},
                "spec": spec}

    def recovery_name(self, run):
        return f"homestead-shutdown-{run}-recovery"

    def recovery_body(self, state, uid):
        """The Deployment that brings the cluster back after power-on."""
        run = state["run"]
        labels = {"homestead.io/task": KIND, "homestead.io/shutdown-recovery": run}
        args = ["python3", "/srv/homestead_cluster_shutdown.py", "recover", self.ns, uid, run]
        return {"apiVersion": "apps/v1", "kind": "Deployment",
                "metadata": {"name": self.recovery_name(run), "namespace": self.ns, "labels": labels,
                             "ownerReferences": [{"apiVersion": "v1", "kind": "Secret", "name": NAME, "uid": uid}]},
                "spec": {"replicas": 1, "selector": {"matchLabels": {"homestead.io/shutdown-recovery": run}},
                         "template": {"metadata": {"labels": labels},
                                      "spec": {"serviceAccountName": state["plan"]["service_account"],
                                               "imagePullSecrets": state["plan"]["pull_secrets"],
                                               # Every host is cordoned until it recovers them.
                                               "tolerations": [{"operator": "Exists"}],
                                               "terminationGracePeriodSeconds": 1,
                                               "containers": [{"name": "recover", "image": self.image, "command": args,
                                                               "resources": {"requests": {"cpu": "10m", "memory": "32Mi"},
                                                                             "limits": {"memory": "128Mi"}}}]}}}}

    def remove_recovery(self, run):
        try:
            self.send("DELETE", f"/apis/apps/v1/namespaces/{self.ns}/deployments/{self.recovery_name(run)}",
                      {"apiVersion": "v1", "kind": "DeleteOptions", "propagationPolicy": "Background"})
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise

    def start(self, body, ops, origin=None):
        """origin: what started it when no person did ({"by": "ups", ...}),
        kept in the journal and named in the job; everything else is the
        same review, token and start as the button's. Its "past_disk_change"
        says the UPS rule waited for a disk change long enough: one still
        running no longer stops the shutdown, and the record names it."""
        if origin is not None and (not isinstance(origin, dict) or origin.get("by") not in ORIGINS):
            raise ValueError("The shutdown was asked for by something Homestead does not know.")
        if body.get("confirm") != CONFIRM:
            raise ValueError("Type " + CONFIRM + " to confirm the entire cluster outage")
        past = bool(origin) and origin.get("past_disk_change") is True
        plan = self.review()
        blockers = [b for b in plan["blockers"] if not (past and b in plan["disk_blockers"])]
        if blockers:
            raise ValueError("; ".join(blockers))
        if body.get("review_token") != plan["review_token"]:
            raise ValueError("The effect on the cluster changed. Review the shutdown again.")
        state = {"run": uuid.uuid4().hex[:16], "phase": "preparing", "progress": 0,
                 "message": "Preparing the shutdown helpers. No host has been shut down.",
                 "deadline": self.clock() + LIFETIME, "plan": plan["snapshot"], "review_token": plan["review_token"]}
        if origin is not None:
            state["origin"] = {k: v for k, v in origin.items() if k != "past_disk_change"}
        previous = self.read()
        journal = {"apiVersion": "v1", "kind": "Secret", "type": JOURNAL_TYPE,
              "metadata": {"name": NAME, "namespace": self.ns},
              "data": {"state": encode(state)}}
        if previous:
            if json.loads(previous["data"]["state"])["phase"] != "released":
                raise ValueError("A shutdown already exists. Check it before trying again.")
            journal["metadata"]["resourceVersion"] = previous["metadata"]["resourceVersion"]
        title = "Shut down cluster" + (f" · started by {ORIGINS[origin['by']]}" if origin else "")
        ref = {"run": state["run"], "namespace": self.ns, **({"started_by": origin["by"]} if origin else {})}
        with _job_store(ops):
            # Asked again with the store held until the job is saved: a job cannot
            # start meanwhile, and a disk change reads the saved jobs before it
            # writes a drive. Refused here, nothing has been written.
            changes = [b.removesuffix(DISK_CHANGE_FIRST) for b in plan["disk_blockers"]]
            late = [w for w in self.disk_changes() if w not in changes]
            if past:
                changes += late
            elif late:
                raise ValueError("; ".join(w + DISK_CHANGE_FIRST for w in late))
            if jobs := [str(v) for v in self.busy()]:
                raise ValueError("; ".join(jobs))
            if changes:
                state["disk_change"] = "; ".join(changes)
                journal["data"]["state"] = encode(state)
            journal = self.write("PUT" if previous else "POST", self.path if previous else self.path.rsplit("/", 1)[0], journal)
            uid = journal["metadata"]["uid"]
            op = ops.start(KIND, title, {"kind": "Cluster", "name": "cluster"}, "/cluster", ref,
                           with_disk_change(state, state["message"]))
        # The singleton journal is retained even if submission/its reply is lost.
        self.send("POST", f"/api/v1/namespaces/{self.ns}/pods",
                  self.pod_body(state, uid, "coordinator", plan["homestead_node"]))
        return {"operation": op, "state": state}

    def cancel(self):
        def update(data):
            state = json.loads(data["state"])
            if "commit" in data or state["phase"] in ("handoff", "released"):
                raise ValueError("The final power handoff cannot be cancelled")
            data["cancel"] = "true"
        self.change(update)
        return {"ok": True}

    def volumes_detached(self):
        volumes = inventory(self.get, LH, not bool(self.state()["plan"]["volumes"]))
        expected = self.state()["plan"]["volumes"]
        if sorted(identity(v) for v in volumes) != expected:
            raise ValueError("The list of Longhorn volumes changed, so no host was shut down")
        try:
            rebuilding = rebuild_only(inventory(self.get, LH_ATTACHMENTS, True))
        except Exception:
            rebuilding = set()      # unreadable: every attached volume is waited for
        attached = [v["metadata"]["name"] for v in volumes
                    if (v.get("status", {}).get("state") != "detached" or v.get("spec", {}).get("nodeID"))
                    and v["metadata"]["name"] not in rebuilding]
        attached.extend("CSI attachment " + a["metadata"]["name"] for a in
                        inventory(self.get, "/apis/storage.k8s.io/v1/volumeattachments")
                        if a.get("status", {}).get("attached") is not False)
        return attached

    def restore(self, plan, run, attempts=3):
        for n in plan["nodes"]:
            for attempt in range(attempts):
                obj = self.get("/api/v1/nodes/" + n["name"])
                current = node_row(obj)
                if current["uid"] != n["uid"]:
                    raise ValueError("The host changed. Check whether it is cordoned: " + n["name"])
                if obj["metadata"].get("annotations", {}).get(ANNOTATION) != run:
                    break
                changes = [{"op": "test", "path": "/metadata/resourceVersion", "value": obj["metadata"]["resourceVersion"]},
                           {"op": "remove", "path": "/metadata/annotations/homestead.io~1cluster-shutdown"}]
                if not n["cordoned"]:
                    changes.append({"op": "add", "path": "/spec/unschedulable", "value": False})
                try:
                    self.send("PATCH", "/api/v1/nodes/" + n["name"], changes, ctype="application/json-patch+json")
                    break
                except urllib.error.HTTPError as error:
                    # A node moves every minute or so (kubelet status, leases):
                    # one that moved since the read fails the resourceVersion
                    # test (422; 409 on a conflict). Read it again: the uid and
                    # run checks above run again on what is there now.
                    if error.code not in (409, 422) or attempt == attempts - 1:
                        raise
                    error.close()

    def recover(self, run):
        journal = self.read()
        state = json.loads(journal["data"]["state"])
        if run != state["run"] or state["phase"] == "released":
            raise ValueError("The shutdown changed. Refresh its progress.")
        live = [node_row(self.get("/api/v1/nodes/" + n["name"])) for n in state["plan"]["nodes"]]
        # Every host on a new boot: no helper of the old one can act any more.
        rebooted = "commit" in journal["data"] and all(n["boot_id"] != old["boot_id"] for n, old in zip(live, state["plan"]["nodes"]))
        # Otherwise a timed-out helper can never consume an old commit after recovery.
        if state["phase"] != "failed" and not rebooted and self.clock() <= state["deadline"] + 180:
            raise ValueError("Wait for the shutdown helper deadline before recovering scheduling")
        if any(not n["ready"] for n in live):
            raise ValueError("Every original host must be Ready before recovering scheduling")
        if "commit" in journal["data"] and any(n["boot_id"] == old["boot_id"] for n, old in zip(live, state["plan"]["nodes"])):
            raise ValueError("A committed shutdown requires every host to return with a new boot ID. Inspect hosts that stayed on before recovery")
        pods = inventory(self.get, "/api/v1/pods")
        if any(helper(p, journal["metadata"]["uid"]) and self.run_pod(p, run)
               and p.get("status", {}).get("phase") not in ("Succeeded", "Failed") for p in pods):
            raise ValueError("Not every shutdown helper has ended. Check them before uncordoning the hosts.")
        self.restore(state["plan"], run)
        self.release_holds(state["plan"], run)
        def release(data):
            current = json.loads(data["state"])
            if current["run"] != run:
                raise ValueError("Shutdown identity changed")
            current.update(phase="released", message="The hosts are uncordoned. Check the health of the apps and storage.", progress=100)
            data["state"] = encode(current)
        self.change(release, journal["metadata"]["uid"])
        _maintenance(lambda HISTORY: [HISTORY.maintenance_close(f"cs:{run}:{n['name']}", outcome="returned")
                                      for n in state["plan"]["nodes"]])
        return {"ok": True}

    def release_holds(self, plan, run):
        """Start again the VMs this run shut down, and give Homestead back its
        copies - only where the run's mark is still there, so anything
        someone changed since is left as it is."""
        for ns, name, _ in plan.get("vms") or []:
            path = f"{VM_API}/namespaces/{ns}/virtualmachines/{name}"
            vm = KUBE.get_optional(path, read=self.get)
            notes = (vm or {}).get("metadata", {}).get("annotations") or {}
            if not vm or notes.get(HELD_BY) != run:
                continue
            was = notes.get(HELD_AS, "")
            spec = ({"running": True} if was == "running" else
                    {"runStrategy": was} if was and was not in ("Halted", "Manual") else {})
            self.send("PATCH", path, {"metadata": {"annotations": {HELD_BY: None, HELD_AS: None}}, **({"spec": spec} if spec else {})},
                      ctype="application/merge-patch+json")
            # Only Always (and running: true) start a VM by themselves. The
            # others leave a VM that was stopped cleanly where it is - the
            # shutdown stopped it - so it is started as it was before.
            if was in ("Manual", "RerunOnFailure", "Once"):
                try:
                    self.send("PUT", f"{SUBRESOURCES}/namespaces/{ns}/virtualmachines/{name}/start", {})
                except urllib.error.HTTPError as error:
                    if error.code != 409:   # already running
                        raise
        if int(plan.get("copies") or 1) > 1:
            path = f"/apis/apps/v1/namespaces/{self.ns}/deployments/homestead"
            deployment = self.get(path)
            notes = deployment.get("metadata", {}).get("annotations") or {}
            if notes.get(HELD_BY) == run:
                self.send("PATCH", path, {"metadata": {"annotations": {HELD_BY: None, HELD_AS: None}},
                                          "spec": {"replicas": int(notes.get(HELD_AS) or plan["copies"])}},
                          ctype="application/merge-patch+json")

    @staticmethod
    def run_pod(pod, run):
        return pod["metadata"]["name"].startswith("homestead-shutdown-" + run + "-")

    def public_state(self):
        journal = self.read()
        if not journal:
            return None
        state = json.loads(journal["data"]["state"])
        state["hosts"] = [{"name": n["name"], "state": "Power timer accepted" if journal["data"].get("sent-" + str(i)) else
                           "Helper ready" if journal["data"].get("ready-" + str(i)) == n["boot_id"] else "Waiting for helper"}
                          for i, n in enumerate(state["plan"]["nodes"])]
        return state

    def record_maintenance(self, state):
        """The hosts' maintenance entries, written by Homestead itself once it is
        running again (#535): the coordinator and the recovery are helper pods
        without Homestead's data. Each opens at the commit; a host back on a new
        boot closes now, and every one closes when the run is released."""
        journal = self.read()
        if not journal or "commit" not in journal["data"]:
            return
        commit = json.loads(journal["data"]["commit"])
        if commit.get("run") != state["run"]:
            return
        at = int(commit.get("at") or commit["until"] - 30)
        def write(HISTORY):
            for n in state["plan"]["nodes"]:
                job = f"cs:{state['run']}:{n['name']}"
                HISTORY.maintenance_open(n["name"], "cluster shutdown", job, now=at)
                live = node_row(self.get("/api/v1/nodes/" + n["name"])) if state["phase"] != "released" else None
                if live is None or (live["ready"] and live["boot_id"] and live["boot_id"] != n["boot_id"]):
                    HISTORY.maintenance_close(job, now=self.clock(), outcome="returned")
        _maintenance(write)

    def progress(self, item):
        state = self.state()
        if not state or state["run"] != item["ref"]["run"]:
            return "failed", 0, "The shutdown record changed. Check the cluster and whether the hosts are on."
        self.record_maintenance(state)
        phase = state["phase"]
        status = "succeeded" if phase == "released" else "failed" if phase == "failed" or self.clock() > state["deadline"] else "running"
        message = state["message"]
        if self.clock() > state["deadline"] and phase not in ("released", "failed"):
            message = "Homestead stopped watching the shutdown. Check whether the hosts are off, and open Cluster → Shut down cluster to recover."
        return status, state["progress"], with_disk_change(state, message)


def _maintenance(write):
    """The hosts' maintenance entries in Homestead's history (#535): only
    where Homestead's own modules are present, and never what decides the
    shutdown - the helpers on the hosts run without them."""
    try:
        import homestead_history as HISTORY
        write(HISTORY)
    except Exception:
        pass


class Coordinator:
    def __init__(self, shutdown, uid, run):
        self.s, self.uid, self.run = shutdown, uid, run
        self.plan = None

    def current(self):
        journal = self.s.read()
        if not journal or journal["metadata"]["uid"] != self.uid:
            raise ValueError("Shutdown journal was replaced")
        state = json.loads(journal["data"]["state"])
        if state["run"] != self.run or self.s.clock() >= state["deadline"]:
            raise ValueError("The shutdown expired, so no host was shut down")
        if journal["data"].get("cancel"):
            raise ValueError("Shutdown cancelled before final power handoff")
        return journal, state

    def report(self, phase, percent, message, commit=False, drain=None):
        def update(data):
            state = json.loads(data["state"])
            if state["run"] != self.run or data.get("cancel") or self.s.clock() >= state["deadline"]:
                raise ValueError("Shutdown cancelled or expired before power handoff")
            state.update(phase=phase, progress=percent, message=message)
            # Where the drain has got to; gone once it is over.
            if drain is None:
                state.pop("drain", None)
            else:
                state["drain"] = drain
            data["state"] = encode(state)
            if commit:
                data["commit"] = encode({"run": self.run, "until": min(state["deadline"], self.s.clock() + 30),
                                         "at": int(self.s.clock())})
        self.s.change(update, self.uid)

    def nodes_unchanged(self):
        live = sorted((node_row(n) for n in inventory(self.s.get, "/api/v1/nodes")), key=lambda n: n["name"])
        if [(n["name"], n["uid"], n["boot_id"], n["ready"]) for n in live] != [
                (n["name"], n["uid"], n["boot_id"], True) for n in self.plan["nodes"]]:
            raise ValueError("The hosts, their readiness or their start-up changed, so nothing was sent")

    def consumers(self, pods):
        admission = admission_pods(self.s.get, pods)
        if M.pod_snapshot(list(admission.values())) != [tuple(row) for row in self.plan["admission"]]:
            raise ValueError("Admission webhook dependencies changed during shutdown")
        return [p for p in pods if consumer(p, self.s.helpers) and not helper(p, self.uid) and p["metadata"]["uid"] not in admission]

    def hold(self):
        """Shut the VMs down from inside and run Homestead as one copy -
        each marked with this run and what it was, for recovery."""
        vms = self.plan.get("vms") or []
        if vms:
            self.report("stopping-vms", 5, f"Shutting down {len(vms)} VM{'' if len(vms) == 1 else 's'} from inside. No host has been shut down.")
            for ns, name, _ in vms:
                path = f"{VM_API}/namespaces/{ns}/virtualmachines/{name}"
                vm = self.s.get(path)
                spec = vm.get("spec") or {}
                was = spec.get("runStrategy") or ("running" if spec.get("running") else "Halted")
                self.s.send("PATCH", path, {"metadata": {"annotations": {HELD_BY: self.run, HELD_AS: was}}},
                            ctype="application/merge-patch+json")
                if was != "Halted":
                    self.s.send("PUT", f"{SUBRESOURCES}/namespaces/{ns}/virtualmachines/{name}/stop", {})
            names = {(ns, name) for ns, name, _ in vms}
            until = self.s.clock() + 600
            while True:
                self.current()
                running = sorted("/".join(identity(v)[:2]) for v in inventory(self.s.get, VMI, True)
                                 if tuple(identity(v)[:2]) in names)
                if not running:
                    break
                if self.s.clock() > until:
                    raise ValueError("These VMs did not shut down within 10 minutes: " + ", ".join(running[:6])
                                     + ". No host was powered off")
                self.report("stopping-vms", 5, "Waiting for VMs to shut down: " + ", ".join(running[:6]))
                self.s.sleep(3)
        if int(self.plan.get("copies") or 1) > 1:
            ns, own = self.plan["own"][0], self.plan["own"][1]
            self.report("one-copy", 8, f"Running Homestead as one copy for the shutdown. It returns to {self.plan['copies']} on recovery.")
            # The copy kept is the one the review ran on.
            self.s.send("PATCH", f"/api/v1/namespaces/{ns}/pods/{own}",
                        {"metadata": {"annotations": {"controller.kubernetes.io/pod-deletion-cost": "100000"}}},
                        ctype="application/merge-patch+json")
            path = f"/apis/apps/v1/namespaces/{ns}/deployments/homestead"
            self.s.send("PATCH", path, {"metadata": {"annotations": {HELD_BY: self.run, HELD_AS: str(self.plan["copies"])}},
                                        "spec": {"replicas": 1}}, ctype="application/merge-patch+json")
            selector = self.s.get(path).get("spec", {}).get("selector")
            until = self.s.clock() + 300
            while True:
                self.current()
                others = [p for p in inventory(self.s.get, f"/api/v1/namespaces/{ns}/pods")
                          if M.selected(selector, p.get("metadata", {}).get("labels", {})) and identity(p) != self.plan["own"]]
                if not others:
                    break
                if self.s.clock() > until:
                    raise ValueError("Homestead's other copies did not stop within 5 minutes, so no host was shut down")
                self.s.sleep(2)

    def drain(self, own=False):
        """Evict every reviewed pod, and say how far it has got. Every host is
        cordoned by now, so a pod a disruption budget holds can never be
        replaced anywhere and the budget can never be met again: after
        BUDGET_WAIT it is stopped with an ordinary graceful delete instead,
        as kubectl drain --disable-eviction does. The outage was confirmed."""
        deadline = min(self.s.clock() + 600, self.current()[1]["deadline"])
        reviewed = {row[2] for row in self.plan["pods"]}
        sent, deleted, budget = set(), set(), {}
        total = None
        base, span = (70, 0) if own else (25, 40)
        while True:
            self.current()
            self.nodes_unchanged()
            pods = inventory(self.s.get, "/api/v1/pods")
            targets = [p for p in self.consumers(pods)
                       if bool(identity(p) == self.plan["own"]) == own
                       and p.get("spec", {}).get("nodeName")]
            total = len(targets) if total is None else total
            if not targets:
                return
            if any(p["metadata"]["uid"] not in reviewed for p in targets):
                raise ValueError("A new app pod started during the shutdown. Review it again.")
            rows = []
            for pod in targets:
                ns, name, uid = identity(pod)
                node = pod["spec"]["nodeName"]
                if pod["metadata"].get("deletionTimestamp"):
                    rows.append({"pod": ns + "/" + name, "node": node, "state": "stopping"})
                    continue
                if uid in deleted:
                    rows.append({"pod": ns + "/" + name, "node": node, "state": "stopping"})
                    continue
                if uid in sent:
                    rows.append({"pod": ns + "/" + name, "node": node, "state": "evicting"})
                    continue
                try:
                    self.s.send("POST", f"/api/v1/namespaces/{ns}/pods/{name}/eviction",
                                {"apiVersion": "policy/v1", "kind": "Eviction", "metadata": {"name": name, "namespace": ns},
                                 "deleteOptions": {"preconditions": {"uid": uid}}})
                    sent.add(uid)
                    budget.pop(uid, None)
                    rows.append({"pod": ns + "/" + name, "node": node, "state": "evicting"})
                    continue
                except urllib.error.HTTPError as error:
                    if error.code == 404:
                        continue
                    if error.code != 429:
                        raise
                since = budget.setdefault(uid, self.s.clock())
                if self.s.clock() - since < BUDGET_WAIT:
                    rows.append({"pod": ns + "/" + name, "node": node, "state": "budget"})
                    continue
                try:
                    self.s.send("DELETE", f"/api/v1/namespaces/{ns}/pods/{name}",
                                {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": uid}})
                except urllib.error.HTTPError as error:
                    if error.code not in (404, 409):
                        raise
                deleted.add(uid)
                rows.append({"pod": ns + "/" + name, "node": node, "state": "stopping"})
            done = max(0, total - len(rows))
            self.report("stopping-homestead" if own else "draining", base + (span * done // total if total else 0),
                        drain_message(rows, done, total, own), drain={"done": done, "total": total, "pods": rows[:40]})
            if self.s.clock() >= deadline:
                raise ValueError("Drain timed out: " + ", ".join(row["pod"] for row in rows[:6]) + ". No power sent")
            self.s.sleep(2)

    def execute(self):
        journal = self.s.read()
        if not journal or journal["metadata"]["uid"] != self.uid:
            raise ValueError("Shutdown journal was replaced")
        state = json.loads(journal["data"]["state"])
        if state["run"] != self.run:
            raise ValueError("Shutdown identity changed")
        self.plan = state["plan"]
        # The helper pod knows Homestead's namespace only; the review saved the helpers'.
        self.s.helpers = self.plan.get("helpers") or self.s.ns
        try:
            self.current()
            review = self.s.review(self.uid)
            if not review["ready"] or review["review_token"] != state["review_token"]:
                raise ValueError("Cluster changed before drain: " + "; ".join(review["blockers"]))
            self.hold()
            for i, node in enumerate(self.plan["nodes"]):
                self.current()
                self.s.send("POST", f"/api/v1/namespaces/{self.s.ns}/pods",
                            self.s.pod_body(state, self.uid, "agent", node["name"], i))
            until = self.s.clock() + 180
            while True:
                journal, _ = self.current()
                waiting = [n["name"] for i, n in enumerate(self.plan["nodes"]) if journal["data"].get("ready-" + str(i)) != n["boot_id"]]
                if not waiting:
                    break
                self.report("preparing", 10, "Checking independent power helper on " + ", ".join(waiting))
                if self.s.clock() > until:
                    raise ValueError("The power helpers did not become ready, so no host was drained or shut down")
                self.s.sleep(2)
            for n in self.plan["nodes"]:
                self.current()
                self.nodes_unchanged()
                obj = self.s.get("/api/v1/nodes/" + n["name"])
                if bool(obj.get("spec", {}).get("unschedulable")) != n["cordoned"]:
                    raise ValueError("Host scheduling changed after review")
                self.s.send("PATCH", "/api/v1/nodes/" + n["name"],
                            [{"op": "test", "path": "/metadata/uid", "value": n["uid"]},
                             {"op": "test", "path": "/metadata/resourceVersion", "value": obj["metadata"]["resourceVersion"]},
                             {"op": "add", "path": "/metadata/annotations", "value": {**obj["metadata"].get("annotations", {}), ANNOTATION: self.run}},
                             {"op": "add", "path": "/spec/unschedulable", "value": True}], ctype="application/json-patch+json")
            self.report("draining", 25, "All hosts are cordoned. Draining app pods. Homestead stays online.")
            self.drain()
            self.report("stopping-homestead", 65, "Apps drained. A separate coordinator stops Homestead next, so this page disconnects.")
            self.s.sleep(10)  # Give connected browsers a chance to display the handoff.
            self.drain(own=True)
            until = self.s.clock() + 300
            while True:
                self.current()
                self.nodes_unchanged()
                attached = self.s.volumes_detached()
                if not attached:
                    break
                self.report("detaching", 80, "Waiting for Longhorn volumes to detach: " + ", ".join(attached[:6]))
                if self.s.clock() > until:
                    raise ValueError("Longhorn volumes were not released, so no host was shut down")
                self.s.sleep(2)
            # Check again immediately before publishing the one-way handoff.
            self.drain()
            self.drain(own=True)
            self.nodes_unchanged()
            if self.s.volumes_detached():
                raise ValueError("A Longhorn volume reattached before power handoff")
            # What brings the cluster back after power-on, without a console.
            try:
                self.s.send("POST", f"/apis/apps/v1/namespaces/{self.s.ns}/deployments", self.s.recovery_body(state, self.uid))
            except urllib.error.HTTPError as error:
                if error.code != 409:
                    raise
            self.report("handoff", 90, "Shutdown handed over. The hosts shut down in 30 seconds, and Homestead's host in 90 seconds. Whether they turn off is not confirmed.", commit=True)
        except Exception as error:
            journal = self.s.read()
            if not journal or journal["metadata"]["uid"] != self.uid or "commit" in journal["data"]:
                raise  # A lost commit response must never trigger recovery.
            message = str(error)
            try:
                self.s.restore(self.plan, self.run)
                self.s.release_holds(self.plan, self.run)
                message += ". The hosts are uncordoned as before, and what was stopped started again. Check the apps before trying again."
            except Exception as recovery:
                message += ". Scheduling recovery needs attention: " + str(recovery)
            def failed(data):
                current = json.loads(data["state"])
                if current["run"] != self.run or "commit" in data:
                    raise ValueError("The shutdown handover changed, so recovery stopped")
                current.update(phase="failed", message=message[:1500])
                data["state"] = encode(current)
            self.s.change(failed, self.uid)


def recovery(shutdown, uid, run, every=10):
    """After power-on: once every host is Ready on a new boot, recover - as
    the dialog would - then remove this Deployment. Before the power-off, and
    while hosts are still starting, it waits; a run that failed or was
    recovered by hand needs nothing more."""
    said = ""
    while True:
        try:
            journal = shutdown.read()
            state = json.loads(journal["data"]["state"]) if journal else {}
            if (not journal or journal["metadata"]["uid"] != uid or state.get("run") != run
                    or state.get("phase") in ("failed", "released")):
                shutdown.remove_recovery(run)
                return
            if "commit" in journal["data"]:
                try:
                    shutdown.recover(run)
                    print("Every host is back: scheduling restored, Homestead starting", flush=True)
                    shutdown.remove_recovery(run)
                    return
                except ValueError as waiting:
                    if str(waiting) != said:
                        said = str(waiting)
                        print("Waiting: " + said, flush=True)
        except (OSError, urllib.error.URLError, ValueError, KeyError) as error:
            # The API starting with the hosts, or a write that raced another.
            if str(error) != said:
                said = str(error)
                print("Waiting: " + said[:300], flush=True)
        shutdown.sleep(every)


HOST = ["nsenter", "-t", "1", "-m", "-u", "-i", "-n", "-p", "--", "sh", "-c"]


def agent(shutdown, uid, run, index, execute=subprocess.check_output):
    coordinator = Coordinator(shutdown, uid, run)
    _, state = coordinator.current()
    node = state["plan"]["nodes"][index]
    boot = execute(HOST + ["set -e; command -v systemctl >/dev/null; command -v systemd-run >/dev/null; cat /proc/sys/kernel/random/boot_id"], timeout=15).decode().strip()
    if boot != node["boot_id"]:
        raise ValueError("The host restarted, so the power helper was turned off")
    def ready(data):
        if json.loads(data["state"])["run"] != run or "commit" in data or data.get("cancel"):
            raise ValueError("The shutdown already changed, so the helper was turned off")
        data["ready-" + str(index)] = boot
    shutdown.change(ready, uid)
    while True:
        try:
            journal, state = coordinator.current()
        except (OSError, urllib.error.URLError):
            if shutdown.clock() >= state["deadline"]:
                return
            shutdown.sleep(2)
            continue
        if state["phase"] in ("failed", "released"):
            return
        commit = json.loads(journal["data"].get("commit", "null"))
        if commit:
            if commit["run"] != run or shutdown.clock() >= commit["until"]:
                return
            delay = 90 if node["name"] == state["plan"]["own_node"] else 30
            if not re.fullmatch(r"[a-f0-9]{16}", run):
                raise ValueError("Invalid shutdown identity")
            # systemd owns this timer after the pod/API stops. No shell input
            # comes from the request; the run ID and delay are checked here.
            execute(HOST + [f'systemd-run --unit=homestead-shutdown-{run} --on-active={delay}s --timer-property=AccuracySec=1s "$(command -v systemctl)" poweroff'], timeout=15)
            print(f"Power timer accepted on {node['name']}. Shutdown in {delay} seconds. Whether it turns off is not confirmed.", flush=True)
            def sent(data):
                if json.loads(data["state"])["run"] != run:
                    raise ValueError("Shutdown journal changed after power timer was accepted")
                data["sent-" + str(index)] = "true"
            shutdown.change(sent, uid)
            return
        shutdown.sleep(1)


def main():
    mode, namespace, uid, run = sys.argv[1:5]
    host = os.environ["KUBERNETES_SERVICE_HOST"]
    root = "https://" + ("[" + host + "]" if ":" in host else host) + ":" + os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    sa = "/var/run/secrets/kubernetes.io/serviceaccount/"
    context = ssl.create_default_context(cafile=sa + "ca.crt")
    def request(method, path, body=None, ctype="application/json"):
        with open(sa + "token", encoding="utf-8") as handle:
            token = handle.read().strip()
        req = urllib.request.Request(root + path, method=method, data=encode(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + token, "Content-Type": ctype})
        with urllib.request.urlopen(req, context=context, timeout=15) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    s = Shutdown(lambda path: request("GET", path), request, namespace, "", "")
    state = s.state()
    s.pod, s.image = state["plan"]["own"][1], state["plan"]["image"]
    if mode == "agent":
        agent(s, uid, run, int(sys.argv[5]))
    elif mode == "coordinator":
        Coordinator(s, uid, run).execute()
    elif mode == "recover":
        recovery(s, uid, run)
    else:
        raise ValueError("Unknown shutdown helper mode")


# server.py's: a Shutdown wired to its cluster client and jobs; review=True
# also finds the image the helpers run.
shutdown = None


def bind(_shutdown):
    global shutdown
    shutdown = _shutdown


# Its routes and who may use them (homestead_routes.py). Starting a shutdown
# stays in server.py: it answers 202.
ROUTES = {
    ("GET", "/api/cluster/shutdown/plan"): ("admin", lambda request: shutdown(review=True).review()),
    ("GET", "/api/cluster/shutdown"): ("admin", lambda request: {"state": shutdown().public_state()}),
    ("POST", "/api/cluster/shutdown/cancel"): ("admin", lambda request: shutdown().cancel()),
    ("POST", "/api/cluster/shutdown/recover"): ("admin", lambda request: shutdown().recover(request.body.get("run"))),
}


if __name__ == "__main__":
    main()
