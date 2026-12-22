"""Explicit, identity-fenced configuration of the optional allocation sidecar."""
import base64
import copy
import re
import secrets
import time
import urllib.error

import homestead_allocation_auth as AUTH
import homestead_names as NAMES

KEY_NAME = "homestead-allocation-auth"
CONTAINER = "allocation"
VOLUMES = ("allocation-socket", "allocation-auth", "allocation-boot", "allocation-no-token")
ANNOTATION = "homestead.io/allocation-socket"
MANAGED = "homestead.io/allocation-probe"
read = write = None
capacity_check = None
NS = "lab"
VERSION = ""
hosts = evidence = None
# How long an update waits for the probe's rollout. Kubernetes restarts the
# probe one host at a time: about 35 s each on a real cluster, more where the
# image takes long to pull. MOST ends it on a large cluster with a host down.
LOOK_EVERY = 10
WAIT_BASE, WAIT_PER_HOST, WAIT_MOST = 120, 60, 3600
CAPACITY_EVERY, CAPACITY_TRIES = 60, 3
WAITS = ("waiting", "standby", "unread", "uncounted")


def bind(kget, ksend, namespace, capacity=None, version="", current_hosts=None, inspect=None):
    """The cluster and the capacity review; for the routes, the release the
    helper should run, the current hosts and how one is checked."""
    global read, write, NS, capacity_check, VERSION, hosts, evidence
    read, write, NS = kget, ksend, namespace
    capacity_check = capacity
    VERSION, hosts, evidence = version, current_hosts, inspect


def socket_directory(value):
    # Only a dedicated leaf directory: no broad kubelet/host tree or traversal.
    if not isinstance(value, str) or len(value) > 240 or not re.fullmatch(r"/(?:[A-Za-z0-9_.-]+/)+pod-resources", value):
        raise ValueError("Choose the absolute kubelet pod-resources directory, without a trailing slash")
    if any(part in (".", "..") for part in value.split("/")):
        raise ValueError("The allocation socket directory cannot contain traversal")
    return value


def _path():
    return f"/apis/apps/v1/namespaces/{NS}/daemonsets/{NAMES.NODEPROBE}"


def status():
    try:
        obj = read(_path())
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return {"installed": False, "enabled": False, "detail": "Install the node probe first"}
        raise ValueError("Node probe configuration is unavailable") from None
    except Exception:
        raise ValueError("Node probe configuration is unavailable") from None
    meta = obj.get("metadata") or {}
    if not meta.get("uid") or not meta.get("resourceVersion") or meta.get("deletionTimestamp"):
        raise ValueError("Node probe identity is unavailable or being removed")
    pod = (obj.get("spec") or {}).get("template") or {}
    directory = (pod.get("metadata", {}).get("annotations") or {}).get(ANNOTATION, "")
    containers = (pod.get("spec") or {}).get("containers") or []
    enabled = any(row.get("name") == CONTAINER for row in containers)
    return {"installed": True, "enabled": enabled, "managed": bool(directory), "directory": directory,
            "image": next((row.get("image", "") for row in containers if row.get("name") == CONTAINER), ""),
            "uid": meta["uid"], "resource_version": meta["resourceVersion"],
            "detail": "Collector set up. Ready probe pods and a checked policy are still needed." if enabled else "Allocation collector is disabled"}


def _key(obj):
    path = f"/api/v1/namespaces/{NS}/secrets/{KEY_NAME}"
    meta = obj["metadata"]
    try:
        secret = read(path)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise ValueError("Allocation authentication could not be read") from None
        body = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
                "metadata": {"name": KEY_NAME, "namespace": NS, "labels": {MANAGED: "true"},
                             "ownerReferences": [{"apiVersion": "apps/v1", "kind": "DaemonSet",
                                                  "name": meta["name"], "uid": meta["uid"]}]},
                "data": {"key": base64.b64encode(secrets.token_hex(32).encode()).decode()}}
        try:
            write("POST", f"/api/v1/namespaces/{NS}/secrets", body)
        except urllib.error.HTTPError as conflict:
            if conflict.code != 409:
                raise ValueError("Creating the allocation credentials was not confirmed. Reload before trying again.") from None
        except Exception:
            raise ValueError("Creating the allocation credentials was not confirmed. Reload before trying again.") from None
        try:
            secret = read(path)
        except Exception:
            raise ValueError("Allocation authentication could not be verified after creation") from None
    except Exception:
        raise ValueError("Allocation authentication could not be read") from None
    sm = secret.get("metadata") or {}
    owners = sm.get("ownerReferences") or []
    if sm.get("deletionTimestamp") or not sm.get("uid") or sm.get("labels", {}).get(MANAGED) != "true" or not any(
            row.get("uid") == meta["uid"] and row.get("name") == meta["name"] and row.get("kind") == "DaemonSet" and row.get("apiVersion") == "apps/v1" for row in owners):
        raise ValueError("The allocation credentials belong to another probe, so they were not replaced")
    try:
        key = base64.b64decode(secret["data"]["key"], validate=True).decode("ascii")
        AUTH.key_bytes(key)
    except Exception:
        raise ValueError("The allocation credentials are invalid, so they were not replaced") from None
    return sm["uid"]


def configure(body, version, *, preview=False):
    if type(body.get("enabled")) is not bool:
        raise ValueError("Choose whether to enable the allocation collector")
    enabled = body["enabled"]
    directory = socket_directory(body.get("directory")) if enabled else ""
    if enabled and not preview and body.get("acknowledge_host_access") is not True:
        raise ValueError("Confirm the read-only kubelet socket access and probe restart")
    try:
        obj = read(_path())
    except Exception:
        raise ValueError("The host probe settings could not be read, so nothing was changed") from None
    meta = obj.get("metadata") or {}
    if meta.get("name") != NAMES.NODEPROBE or meta.get("namespace") != NS or not meta.get("uid") or not meta.get("resourceVersion") or meta.get("deletionTimestamp") or (
            body.get("uid"), body.get("resource_version")) != (meta["uid"], meta["resourceVersion"]):
        raise ValueError("The host probe changed. Reload its settings before saving.")
    template = copy.deepcopy(obj["spec"]["template"])
    spec = template["spec"]
    annotations = template.setdefault("metadata", {}).setdefault("annotations", {})
    old = [row for row in spec.get("containers", []) if row.get("name") == CONTAINER]
    occupied = [row for row in spec.get("volumes", []) if row.get("name") in VOLUMES]
    if (old or occupied) and not annotations.get(ANNOTATION):
        raise ValueError("Allocation resources that Homestead does not manage already exist, so nothing was replaced")
    for row in spec.get("containers", []) + spec.get("initContainers", []) + spec.get("ephemeralContainers", []):
        if row.get("name") != CONTAINER and any(mount.get("name") in VOLUMES for mount in row.get("volumeMounts", [])):
            raise ValueError("Another container uses the allocation mounts, so nothing was changed")
    # Copy only this optional sidecar and its uniquely named volumes. Preserve
    # every other container, scheduling constraint, volume and annotation.
    spec["containers"] = [row for row in spec["containers"] if row.get("name") != CONTAINER]
    spec["volumes"] = [row for row in spec.get("volumes", []) if row.get("name") not in VOLUMES]
    annotations.pop(ANNOTATION, None)
    annotations.pop("homestead.io/allocation-key-uid", None)
    if enabled:
        annotations[ANNOTATION] = directory
        spec["containers"].append({"name": CONTAINER, "image": NAMES.IMAGE + ":" + version,
            "imagePullPolicy": "IfNotPresent", "command": ["python3", "/srv/probe/allocation_http.py"],
            "env": [{"name": name, "valueFrom": {"fieldRef": {"fieldPath": field}}}
                    for name, field in (("NODE_NAME", "spec.nodeName"), ("POD_UID", "metadata.uid"))],
            "ports": [{"name": "allocation", "containerPort": 9101}],
            "resources": {"requests": {"cpu": "5m", "memory": "32Mi"}, "limits": {"cpu": "250m", "memory": "96Mi"}},
            "securityContext": {"runAsUser": 0, "allowPrivilegeEscalation": False,
                                "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
            "readinessProbe": {"httpGet": {"path": "/healthz", "port": "allocation"}, "timeoutSeconds": 2, "periodSeconds": 15},
            "volumeMounts": [{"name": name, "mountPath": path, "readOnly": True}
                             for name, path in zip(VOLUMES, ("/pod-resources", "/allocation-auth", "/host/boot-id",
                                                            "/var/run/secrets/kubernetes.io/serviceaccount"))]})
        spec["volumes"].extend([
            {"name": VOLUMES[0], "hostPath": {"path": directory, "type": "Directory"}},
            {"name": VOLUMES[1], "secret": {"secretName": KEY_NAME, "defaultMode": 256, "items": [{"key": "key", "path": "key"}]}},
            {"name": VOLUMES[2], "hostPath": {"path": "/proc/sys/kernel/random/boot_id", "type": "File"}},
            # Kubernetes' service-account admission skips a container that
            # already mounts this path. Do not change other containers' token
            # policy, and never pass the helper an API credential.
            {"name": VOLUMES[3], "emptyDir": {"medium": "Memory", "sizeLimit": "64Ki"}}])
        if capacity_check is None:
            raise ValueError("Host capacity checks are unavailable, so nothing was changed")
        check = capacity_check(obj, template)
        if preview:
            return check
        if check["blocked"]:
            raise ValueError("; ".join(check["blockers"]))
        if check["warnings"] and (body.get("confirm_capacity") is not True or body.get("capacity_review") != check["fingerprint"]):
            raise ValueError("The capacity warnings need a new review. Open the VM placement checks again.")
        annotations["homestead.io/allocation-key-uid"] = _key(obj)
    patch = [{"op": "test", "path": "/metadata/uid", "value": meta["uid"]},
             {"op": "test", "path": "/metadata/resourceVersion", "value": meta["resourceVersion"]},
             {"op": "replace", "path": "/spec/template", "value": template}]
    try:
        write("PATCH", _path(), patch, ctype="application/json-patch+json")
    except Exception:
        raise ValueError("The probe update was not confirmed. Reload the settings before another change. Nothing was retried or cleaned up automatically.") from None
    return {"enabled": enabled, "detail": "Allocation collector settings saved. The probe pods are restarting. Apps were not changed."}


def _rolled_out(obj):
    """Whether every probe pod is the current one and ready. Just after a
    change the old pods are all still ready, so ready alone is not enough."""
    state = obj.get("status") or {}
    wanted = state.get("desiredNumberScheduled", 0)
    return (state.get("observedGeneration") == obj["metadata"].get("generation")
            and state.get("numberReady", 0) == wanted and state.get("updatedNumberScheduled", 0) == wanted)


def reconcile(version, leads=lambda: True):
    """Only update an already opted-in helper; no new host access or mounts.
    Only the copy of Homestead that leads (leads()) writes."""
    try:
        obj = read(_path())
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        return {"state": "removed", "detail": "The node probe is not installed, so there is no helper to update"}
    template = obj["spec"]["template"]
    annotations = template.get("metadata", {}).get("annotations") or {}
    rows = template["spec"]["containers"]
    indices = [i for i, row in enumerate(rows) if row.get("name") == CONTAINER]
    if not annotations.get(ANNOTATION) or len(indices) != 1:
        return {"state": "absent", "detail": "Optional VM placement checks are not enabled"}
    index = indices[0]
    desired = NAMES.IMAGE + ":" + version
    if rows[index].get("image") == desired:
        return {"state": "current", "detail": "VM placement helper is current"}
    if not rows[index].get("image", "").startswith(NAMES.IMAGE + ":"):
        return {"state": "unmanaged", "detail": "Custom VM placement helper image was preserved"}
    meta = obj["metadata"]
    if not meta.get("uid") or not meta.get("resourceVersion") or meta.get("deletionTimestamp"):
        raise ValueError("The probe changed, so the helper was not updated")
    count = (obj.get("status") or {}).get("desiredNumberScheduled", 0)
    if not _rolled_out(obj):
        return {"state": "waiting", "hosts": count, "detail": "Not every node monitoring pod had restarted in time, "
                "so the helper was not updated. Homestead tries again when it next starts."}
    standby = {"state": "standby", "hosts": count,
               "detail": "This copy of Homestead does not lead, so it did not update the helper."}
    if not leads():
        return standby
    try:
        check = capacity_check(obj, template) if capacity_check else {"blocked": True}
    except Exception as error:
        return {"state": "uncounted", "hosts": count, "detail": "The hosts' capacity could not be checked, so the helper was not updated. "
                f"Homestead tries again when it next starts. ({str(error)[:160] or type(error).__name__})"}
    if check["blocked"] or check.get("warnings"):
        return {"state": "review", "detail": "Review VM placement checks to update the helper: node capacity needs attention"}
    if not leads():             # the check reads the whole cluster, which takes a while
        return standby
    try:
        write("PATCH", _path(), [
            {"op": "test", "path": "/metadata/uid", "value": meta["uid"]},
            {"op": "test", "path": "/metadata/resourceVersion", "value": meta["resourceVersion"]},
            {"op": "replace", "path": f"/spec/template/spec/containers/{index}/image", "value": desired}],
            ctype="application/json-patch+json")
    except Exception as error:
        return {"state": "unconfirmed", "detail": "The helper's update was not confirmed, and it is not sent again. "
                f"Open VM placement checks to see which release it runs. ({str(error)[:160] or type(error).__name__})"}
    return {"state": "updated", "detail": "VM placement helper image updated. The probe pods are restarting."}


def follow_rollout(version, leads, activity):
    """reconcile() once the probe's rollout has finished, within a time that
    grows with the hosts. Until then a look reads one object, every LOOK_EVERY
    seconds; no lock is held between looks (activity() is entered for each).
    A copy that does not lead waits too, as it may be the leader by the time
    the rollout ends. A look the API does not answer is one more to wait. The
    capacity check reads the whole cluster, so one that fails is tried
    CAPACITY_TRIES times in all, CAPACITY_EVERY seconds apart, also when that
    takes longer than the limit. A write is only ever sent once. The answer
    says why the wait ended; "removed" only for a probe seen during it."""
    began, hosts, tries, seen = time.monotonic(), 0, 0, False
    while True:
        try:
            with activity():
                result = reconcile(version, leads)
        except Exception as error:
            result = {"state": "unread", "detail": "The node probe could not be checked, so the helper was not updated. "
                      f"Homestead tries again when it next starts. ({str(error)[:160] or type(error).__name__})"}
        if result["state"] == "removed" and not seen:
            return {**result, "state": "absent"}
        seen = seen or result["state"] != "unread"
        uncounted = result["state"] == "uncounted"
        tries += uncounted
        if result["state"] not in WAITS or tries == CAPACITY_TRIES:
            return result
        hosts = result.get("hosts", hosts)
        pause = CAPACITY_EVERY if uncounted else LOOK_EVERY
        limit = min(WAIT_BASE + WAIT_PER_HOST * hosts, WAIT_MOST)
        if tries:
            limit += (CAPACITY_TRIES - 1) * CAPACITY_EVERY
        if time.monotonic() - began + pause > limit:
            return result
        time.sleep(pause)


def overview():
    """The helper as it is, and what enabling it would cost, for Settings."""
    current = status()
    if current["enabled"] and current.get("image") != NAMES.IMAGE + ":" + VERSION:
        current["detail"] = "Helper update pending. Review capacity and save settings to use this release."
    if current["installed"]:
        try:
            current["capacity"] = configure({**current, "enabled": True,
                "directory": current.get("directory") or "/var/lib/kubelet/pod-resources"}, VERSION, preview=True)
        except Exception:
            current["capacity"] = {"blocked": True, "blockers": ["Capacity could not be checked. Refresh before enabling."], "warnings": []}
    return current


def check(node):
    """Whether one host's allocation evidence can be trusted."""
    host = next((row for row in hosts() if row["name"] == node), None)
    if host is None:
        raise ValueError("Choose a current host")
    found = evidence(host, read)
    return {"name": node, "verified": found["verified"], "detail": found["reason"]}


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("GET", "/api/node/probe/allocation"): ("admin", lambda request: overview()),
    ("POST", "/api/node/probe/allocation"): ("admin", lambda request: configure(request.body, VERSION)),
    ("GET", "/api/node/probe/allocation/check"): ("admin", lambda request: check((request.query.get("node") or [""])[0])),
}
