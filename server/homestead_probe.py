"""The node probe: what it is, and keeping the installed one in step.

The probe is a DaemonSet running two scripts from a ConfigMap. Those scripts
ship inside the Homestead image, so a release that reads a new field can carry
the script that produces it instead of asking anyone to re-apply a manifest.

The objects are described here in Python and deploy/nodeprobe.yaml is rendered
from that description, so the file someone applies by hand and the objects
Homestead installs itself cannot drift apart. A test regenerates the file and
compares it.
"""
import os
import base64
import json
import time
import urllib.error

import homestead_names as NAMES

kget = ksend = None
NS = "lab"
SCRIPTS = os.environ.get("NODEPROBE_SCRIPTS",
                         os.path.join(os.path.dirname(os.path.abspath(__file__)), "probe"))
NAME = "homestead-nodeprobe"
PROBE_PORT = 9099
SMART_PORT = 9100
# Homestead's data claims, for the watchdog (probe/homestead_watchdog.py).
CONF = "homestead.json"
# The watchdog's record on each host: what it salvaged, and in which boot.
STATE_DIR = "/var/lib/homestead-nodeprobe"
# Where Kubernetes mounts the account's token, and the watchdog reads it.
TOKEN_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
LAST = {"state": "pending", "detail": "the node probe has not been checked yet"}
_helper_key = None
# In a pod only: what tells a Homestead in the cluster from one run outside it.
IN_CLUSTER = "/var/run/secrets/kubernetes.io/serviceaccount/namespace"
WATCHDOG = [""]    # why the installed probe's watchdog has nothing to look after, "" when it has or that is unknown
WATCHDOG_READ = [0.0]     # when that was last looked up (monotonic), and for how long it then stands
WATCHDOG_STANDS = 60
POD_UNREAD = [""]  # the error of the last read of Homestead's own pod when it may pass, else ""


def bind(_kget, _ksend, namespace, helper_key=None):
    global kget, ksend, NS, _helper_key
    kget, ksend, NS = _kget, _ksend, namespace
    _helper_key = helper_key
    NAMES.bind(_kget)


def shipped_scripts(directory=None):
    """The probe scripts carried in this image."""
    found = {}
    for name in ("probe.py", "smart.py", "homestead_watchdog.py"):
        try:
            with open(os.path.join(directory or SCRIPTS, name), encoding="utf-8") as handle:
                found[name] = handle.read()
        except OSError:
            return {}
    try:
        with open(os.path.join(os.path.dirname(directory or SCRIPTS), "homestead_http.py"), encoding="utf-8") as handle:
            found["homestead_http.py"] = handle.read()
    except OSError:
        return {}
    return found


def _mount(name, path, read_only=True):
    row = {"name": name, "mountPath": path}
    if read_only:
        row["readOnly"] = True
    return row


def account_ready():
    """Whether the probe's own account is there (deploy/deploy.yaml and
    deploy/rbac.yaml ship it, with its Role). Homestead never creates it: an
    install from before it gets it by applying rbac.yaml once. Until then the
    probe keeps the namespace's default account, and the watchdog's second
    case (probe/homestead_watchdog.py) cannot act."""
    try:
        kget(f"/api/v1/namespaces/{NS}/serviceaccounts/{NAME}")
    except Exception:
        return False        # unread or absent: the probe keeps the account it has
    return True


def _with_account(spec, ready):
    """The pod spec with the probe's own account when it is there."""
    if ready:
        spec["serviceAccountName"] = NAME
    return spec


def manifest(version="dev", namespace=None, scripts=None):
    """The ConfigMap and DaemonSet that together are the probe. Its own
    account (account_ready) is added where it is known to exist."""
    namespace = namespace or NS
    node_name = {"name": "NODE_NAME",
                 "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}}}
    configmap = {
        "apiVersion": "v1", "kind": "ConfigMap",
        "metadata": {"name": NAME, "namespace": namespace},
        "data": shipped_scripts() if scripts is None else scripts,
    }
    # Homestead's own image, as the SMART sidecar's: one image Homestead
    # builds, upgrades and scans, rather than a stock one that can lag
    # Alpine's security fixes (November 2026, krb5-libs).
    telemetry = {
        "name": "probe", "image": NAMES.IMAGE + ":" + version,
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "/srv/probe.py"],
        "ports": [{"containerPort": PROBE_PORT, "name": "http"}],
        "env": [node_name],
        "resources": {"requests": {"cpu": "5m", "memory": "24Mi"},
                      "limits": {"memory": "64Mi"}},
        # Reads sensors and counters and nothing else: no capabilities, no
        # writable filesystem, and no privilege available to escalate to. Root,
        # as the stock image ran it: Homestead's image defaults to its own user.
        "securityContext": {"runAsUser": 0, "runAsGroup": 0, "runAsNonRoot": False,
                            "allowPrivilegeEscalation": False,
                            "readOnlyRootFilesystem": True,
                            "capabilities": {"drop": ["ALL"]}},
        "volumeMounts": [_mount("code", "/srv"), _mount("sys", "/host/sys"),
                         _mount("dev", "/host/dev"), _mount("proc", "/host/proc"),
                         # The watchdog's once-per-boot record, the only thing it writes.
                         _mount("state", "/state", read_only=False)],
    }
    smart = {
        "name": "smart", "image": NAMES.IMAGE + ":" + version,
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "/srv/smart.py"],
        "ports": [{"containerPort": SMART_PORT, "name": "smart"}],
        "env": [node_name],
        "readinessProbe": {"httpGet": {"path": "/healthz", "port": "smart"},
                           "initialDelaySeconds": 5, "periodSeconds": 30,
                           "timeoutSeconds": 20},
        "resources": {"requests": {"cpu": "5m", "memory": "24Mi"},
                      "limits": {"cpu": "250m", "memory": "96Mi"}},
        # smartctl talks to block devices directly, which nothing short of
        # privileged allows for an unknown and changing set of drives. It still
        # has no host PID, IPC or network namespace, a read-only root, and it
        # answers only requests carrying a short-lived signature from Homestead.
        "securityContext": {"privileged": True, "runAsUser": 0,
                            "readOnlyRootFilesystem": True},
        "volumeMounts": [_mount("code", "/srv"), _mount("sys", "/host/sys"),
                         _mount("dev", "/host/dev", read_only=False),
                         _mount("auth", "/auth"),
                         # Only the watchdog, in the probe container, asks
                         # Kubernetes. An empty folder here keeps the account's
                         # token out, as for the VM placement helper. The pod's
                         # automatic token stays on: a Homestead gone back to an
                         # earlier release writes its own containers and volumes
                         # but would leave that field as it is, off.
                         _mount("no-token", TOKEN_DIR)],
    }
    daemonset = {
        "apiVersion": "apps/v1", "kind": "DaemonSet",
        "metadata": {"name": NAME, "namespace": namespace, "labels": {"app": NAME}},
        "spec": {
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {"labels": {"app": NAME}},
                "spec": {
                    "terminationGracePeriodSeconds": 2,
                    # Telemetry is wanted from every node, including cordoned
                    # and unwell ones - those are the interesting ones.
                    "tolerations": [{"operator": "Exists"}],
                    "containers": [telemetry, smart],
                    "volumes": [
                        {"name": "code", "configMap": {"name": NAME}},
                        {"name": "sys", "hostPath": {"path": "/sys", "type": "Directory"}},
                        {"name": "dev", "hostPath": {"path": "/dev", "type": "Directory"}},
                        {"name": "proc", "hostPath": {"path": "/proc", "type": "Directory"}},
                        {"name": "state", "hostPath": {"path": STATE_DIR, "type": "DirectoryOrCreate"}},
                        {"name": "no-token", "emptyDir": {"medium": "Memory", "sizeLimit": "64Ki"}},
                        {"name": "auth",
                         "secret": {"secretName": "homestead-smart-key"}},
                    ],
                },
            },
        },
    }
    return [configmap, daemonset]


def _note(result):
    LAST.clear()
    LAST.update(result)
    return result


ACCOUNT = [None]   # whether the probe's own account was there at the last reconcile, None unread


def status():
    """What the last reconcile did, so an automatic action is not invisible;
    and, while the probe's own account is missing on an installed probe, the
    one command that adds it (deploy/rbac.yaml of this release)."""
    result = dict(LAST, account=ACCOUNT[0])
    if WATCHDOG[0] and time.monotonic() - WATCHDOG_READ[0] >= WATCHDOG_STANDS:
        WATCHDOG_READ[0] = time.monotonic()
        if _told():
            WATCHDOG[0] = ""      # another copy of Homestead has told it since
    if WATCHDOG[0]:
        result["detail"] = f"{result['detail'].rstrip('.')}. {WATCHDOG[0]}"
    if ACCOUNT[0] is False and LAST.get("state") not in ("absent", "unknown", "pending"):
        import homestead_self as SELF
        import homestead_version as RELEASE
        fix = SELF.permissions_fix(version=RELEASE.VERSION, ref="v" + RELEASE.VERSION)
        result["account_command"] = fix.get("command", "")
        if fix.get("note"):
            result["account_note"] = fix["note"]
    return result


UNREAD = [""]    # why installed() last answered None, "" after an answer


WAY_OUT = "Check Homestead's permissions and try again."


def unread_why():
    """The error of the last failed read of the probe, "no answer" if none was kept."""
    return UNREAD[0] or "no answer"


def unread_reason():
    """For a person: the cause, then the error, then the way out."""
    return f"The node probe could not be checked ({unread_why()}). {WAY_OUT}"


def installed():
    """The probe's name if it is installed, "" only on the API's own 404, None if it could not be read
    (unread_reason() then says why)."""
    UNREAD[0] = ""
    for name in (NAMES.NODEPROBE,):
        try:
            found = kget("/apis/apps/v1/namespaces/" + NS + "/daemonsets/" + name)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                continue
            UNREAD[0] = f"HTTP {error.code}"
            return None
        except Exception as error:
            UNREAD[0] = (str(error) or type(error).__name__)[:80]
            return None
        if (found.get("metadata", {}) or {}).get("name"):
            return name
    return ""


def presence():
    """Whether the probe is there: True, False only on the API's own 404, None if unknown."""
    try:
        found = kget("/apis/apps/v1/namespaces/" + NS + "/daemonsets/" + NAMES.NODEPROBE)
    except urllib.error.HTTPError as error:
        return False if error.code == 404 else None
    except Exception:
        return None
    return bool((found.get("metadata", {}) or {}).get("name"))


def install(version="dev"):
    """Create the probe for automatic installation or an administrator's retry."""
    there = installed()
    if there is None:
        raise ValueError(unread_reason())
    if there:
        raise ValueError("the node probe is already installed")
    if not shipped_scripts():
        raise ValueError("this image carries no probe scripts")
    ensure_helper_key()
    conf, why = _own_data_or_why()
    configmap, daemonset = manifest(version)
    if conf:
        configmap["data"][CONF] = json.dumps(conf, sort_keys=True)
    _with_account(daemonset["spec"]["template"]["spec"], account_ready())
    # The helper receives its own key, separate from the account store.
    daemonset["spec"]["template"]["spec"]["volumes"][-1]["secret"]["secretName"] = NAMES.object_name("smart-key", NS, kind="secrets")
    for body, path in ((configmap, "/api/v1/namespaces/" + NS + "/configmaps"),
                       (daemonset, "/apis/apps/v1/namespaces/" + NS + "/daemonsets")):
        try:
            ksend("POST", path, body)
        except urllib.error.HTTPError as error:
            if error.code != 409:
                raise
            # One was there already and stays as it is until the next start.
            conf, why = _told() != "", why or "Homestead names its data volume when it next starts."
    WATCHDOG[0] = ""
    if not conf:
        _nothing_to_watch(why)
    return _note({"state": "installed",
                  "detail": NAME + " installed. Each host reports once its pod is ready."})


def remove():
    """Take the probe away again, including one installed before the rename."""
    removed = []
    WATCHDOG[0] = ""
    for name in (NAMES.NODEPROBE,):
        for path in ("/apis/apps/v1/namespaces/" + NS + "/daemonsets/" + name,
                     "/api/v1/namespaces/" + NS + "/configmaps/" + name):
            try:
                ksend("DELETE", path + "?propagationPolicy=Background")
                removed.append(name)
            except urllib.error.HTTPError as error:
                if error.code != 404:
                    raise
    return _note({"state": "absent", "detail": "the node probe was removed",
                  "removed": sorted(set(removed))})


def own_data():
    """What the watchdog looks after: the claims Homestead's own pod mounts,
    and its Deployment, so that it can tell Homestead's pods from a data
    move's or a restore's. {} when this is not Homestead's pod. It runs in
    Homestead's own namespace, which need not be the probe's (NS): the chart
    installs them apart."""
    import homestead_self as SELF
    pod_name = os.environ.get("HOSTNAME", "")
    if not pod_name:
        return {}
    pod = kget(f"/api/v1/namespaces/{SELF.NS}/pods/{pod_name}")
    owner = next((row.get("name", "") for row in (pod.get("metadata") or {}).get("ownerReferences") or []
                  if row.get("kind") == "ReplicaSet" and row.get("controller")), "")
    claims = sorted(v["persistentVolumeClaim"]["claimName"] for v in (pod.get("spec") or {}).get("volumes") or []
                    if (v.get("persistentVolumeClaim") or {}).get("claimName"))
    if not owner or "-" not in owner or not claims:
        return {}
    return {"namespace": SELF.NS, "deployment": owner.rsplit("-", 1)[0], "claims": claims}


def _own_data_or_why():
    """(own_data(), "") or, with nothing to name, (None or {}, the reason for a
    person): None is unread, {} is a pod without a volume to look after."""
    POD_UNREAD[0] = ""
    try:
        conf = own_data()
    except Exception as error:
        code = getattr(error, "code", None)
        why = f"HTTP {code}" if code else (str(error) or type(error).__name__)[:80]
        if code not in (403, 404):      # refused, or not a pod here: asking again changes nothing
            POD_UNREAD[0] = why
        return None, f"Homestead's own pod could not be read ({why}). Homestead tries again, at the latest when it next starts."
    return conf, "" if conf else "Homestead's pod has no volume claim, or no Deployment runs it."


def _told():
    """What the probe's ConfigMap names to the watchdog, "" for nothing, None unread."""
    try:
        return (kget(f"/api/v1/namespaces/{NS}/configmaps/{NAME}").get("data") or {}).get(CONF) or ""
    except Exception:
        return None


def _nothing_to_watch(why):
    """Keep, for status(), that the watchdog has nothing to look after. Not
    when Homestead runs outside the cluster: it has no pod to name there."""
    WATCHDOG_READ[0] = time.monotonic()
    if os.path.exists(IN_CLUSTER):
        WATCHDOG[0] = ("The watchdog, which frees Homestead's data volume when it is stuck after a restart, "
                       f"has nothing to look after. {why}")


def _within(want, have):
    """Whether everything in want is in have as well. Kubernetes adds its
    defaults to what it stores, so an exact comparison would never match."""
    if isinstance(want, dict):
        return isinstance(have, dict) and all(_within(value, have.get(key)) for key, value in want.items())
    if isinstance(want, list):
        return isinstance(have, list) and len(want) == len(have) and all(map(_within, want, have))
    return want == have


# Images an installed probe may run that are still Homestead's to replace:
# its own, and the stock one it ran before 2.8.336.
MANAGED_IMAGES = ("python:3.12-alpine",)
# Homestead's own image under the name it had before the repository moved to
# homestead-lab (2.8.303): a probe installed before then still runs it, and is
# Homestead's to update, not a custom image someone chose.
EARLIER_IMAGES = ("ghcr.io/wjcloudy/homestead:",)


# No release has renamed or dropped a container or volume of the probe so far.
# One that does has to take the old name away here, or it stays for good.
def _kept(want, have):
    """The pod spec to write: this release's, with what the installed one has
    besides it - a node selector, a priority, and containers and volumes of
    other names, such as the VM placement helper's (homestead_allocation_probe)."""
    spec = {**have, **want}
    for field in ("containers", "volumes"):
        ours = {row["name"] for row in want[field]}
        spec[field] = want[field] + [row for row in have.get(field) or [] if row.get("name") not in ours]
    return spec


def _template(name, version):
    """Bring the installed DaemonSet's pod spec up to this release: its
    images, the watchdog's record folder, and whatever comes next. A probe
    someone runs a custom image in is left as it is. Returns a note, or ""
    when nothing changed."""
    path = "/apis/apps/v1/namespaces/" + NS + "/daemonsets/" + name
    ds = kget(path)
    have = ((ds.get("spec") or {}).get("template") or {}).get("spec") or {}
    for row in have.get("containers") or []:
        image = str(row.get("image") or "")
        if not image.startswith((NAMES.IMAGE + ":", *EARLIER_IMAGES)) and image not in MANAGED_IMAGES:
            return "custom image kept, so its pod spec was not updated"
    ACCOUNT[0] = account_ready()
    want = _with_account(manifest(version)[1]["spec"]["template"]["spec"], ACCOUNT[0])
    for volume in want["volumes"]:
        if volume["name"] == "auth":
            volume["secret"]["secretName"] = NAMES.object_name("smart-key")
    want = _kept(want, have)
    if _within(want, have):
        return ""
    ksend("PATCH", path, [
        {"op": "test", "path": "/metadata/resourceVersion", "value": (ds.get("metadata") or {}).get("resourceVersion")},
        {"op": "replace", "path": "/spec/template/spec", "value": want}],
        ctype="application/json-patch+json")
    return "pod spec updated to this release"


def reconcile(version=""):
    """Bring the installed probe up to this release: its scripts, what the
    watchdog looks after, and its pod spec."""
    WATCHDOG[0] = POD_UNREAD[0] = ""
    scripts = shipped_scripts()
    if not scripts:
        return _note({"state": "unknown", "detail": "this image carries no probe scripts"})
    name = installed()
    if name is None:
        return _note({"state": "unknown", "detail": unread_reason()})
    if not name:
        # Not installed, and not Homestead's to install unasked: the SMART
        # sidecar is privileged, which is the operator's decision to make.
        return _note({"state": "absent", "detail": "the node probe is not installed"})
    ensure_helper_key()
    conf, why = _own_data_or_why()      # unread: whatever the probe was told before stays
    if _helper_key:
        ds_path = "/apis/apps/v1/namespaces/" + NS + "/daemonsets/" + name
        ds = kget(ds_path)
        volumes = ds.get("spec", {}).get("template", {}).get("spec", {}).get("volumes", [])
        if any(v.get("name") == "auth" and v.get("secret", {}).get("secretName") != NAMES.object_name("smart-key") for v in volumes):
            ksend("PATCH", ds_path, {"spec": {"template": {"spec": {"volumes": [{"name": "auth", "secret": {"secretName": NAMES.object_name("smart-key"), "optional": False}}]}}}}, ctype="application/strategic-merge-patch+json")
    try:
        current = kget("/api/v1/namespaces/" + NS + "/configmaps/" + name)
    except Exception as error:
        return _note({"state": "error", "detail": str(error)[:180]})
    data = current.get("data", {}) or {}
    stale = not all(data.get(key) == value for key, value in scripts.items())
    told = json.dumps(conf, sort_keys=True) if conf else data.get(CONF)
    if not told:
        _nothing_to_watch(why)
    try:
        spec_note = _template(name, version or "dev")
    except Exception as error:
        spec_note = f"pod spec not updated ({str(error)[:100]})"
    if not stale and data.get(CONF) == told:
        if spec_note:
            return _note({"state": "updated" if spec_note.startswith("pod spec updated") else "current",
                          "detail": f"{name} is running this release's scripts; {spec_note}"})
        return _note({"state": "current", "detail": name + " is running this release's scripts"})
    wanted = dict(data, **scripts)
    if told:
        wanted[CONF] = told
    meta = current.get("metadata") or {}      # its labels and annotations stay: Helm knows its own objects by them
    ksend("PUT", "/api/v1/namespaces/" + NS + "/configmaps/" + name,
          {"apiVersion": "v1", "kind": "ConfigMap",
           "metadata": {"name": name, "namespace": NS, "labels": meta.get("labels") or {},
                        "annotations": {**(meta.get("annotations") or {}), NAMES.key("probe-scripts"): version or "unknown"}},
           "data": wanted})
    if not stale:
        # Only what the watchdog looks after changed: the probe reads it at
        # each look, and Kubernetes updates the mounted file within a minute.
        return _note({"state": "updated", "detail": f"{name} now looks after {', '.join(conf['claims'])}"
                      + (f"; {spec_note}" if spec_note else "")})
    # A ConfigMap change restarts nothing by itself, and the probe reads its
    # script once at start, so the pods have to be replaced.
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    ksend("PATCH", "/apis/apps/v1/namespaces/" + NS + "/daemonsets/" + name,
          {"spec": {"template": {"metadata": {"annotations": {
              NAMES.key("restartedAt"): stamp}}}}},
          ctype="application/strategic-merge-patch+json")
    return _note({"state": "updated", "detail": name + " updated to this release's scripts",
                  "restarted_at": stamp})


# How long a salvage stays raised after it happened, unless acknowledged.
SALVAGE_SHOWN = 7 * 86400


def watchdog_alert_facts(temps, now=None):
    """An alert for each salvage the watchdog made in the last week, once
    Homestead is back to read it from the probe (homestead_watchdog.py):
    what it did, why Longhorn could not, and how to keep the next restart
    from needing it. temps: each host's probe reading (NODES.node_temps)."""
    now = time.time() if now is None else now
    facts = []
    for host, reading in sorted((temps or {}).items()):
        for entry in ((reading or {}).get("watchdog") or {}).get("salvaged") or []:
            try:
                at = float(entry.get("at"))
            except (AttributeError, TypeError, ValueError):
                continue
            if not 0 <= now - at <= SALVAGE_SHOWN:
                continue
            node, path, result = entry.get("node") or host, entry.get("path") or "its disk", str(entry.get("result") or "")
            when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at))
            available, maximum, minimal = int(entry.get("available") or 0), int(entry.get("maximum") or 0), entry.get("minimal")
            if maximum and isinstance(minimal, int) and available * 100 < maximum * minimal:
                why = (f"Disk {path} on {node} is below Longhorn's free space threshold: {available / 1024 ** 3:.1f} GiB free "
                       f"of {maximum / 1024 ** 3:.1f} GiB, and Longhorn keeps {minimal}% free")
            else:
                why = f"Longhorn does not place copies on disk {path} on {node}"
            fix = ("Free space on that disk, or move the copy with Move copies on Volumes, "
                   "so that the next unclean restart does not need a salvage.")
            if result == "accepted":
                title = "Homestead's data volume was salvaged after a restart"
                body = (f"{why}, so Longhorn could not bring the volume back by itself. "
                        f"The node probe on {host} salvaged it at {when}. {fix}")
            else:
                title = "Homestead's data volume needed a salvage after a restart, and it was not confirmed"
                body = (f"{why}, so Longhorn could not bring the volume back by itself. The node probe on {host} asked "
                        f"Longhorn to salvage it at {when}, and the request was {result or 'not answered'}. "
                        f"It is not tried again until that host restarts. {fix}")
            facts.append({"signals": {"salvaged": 1}, "key": f"watchdog-salvage:{entry.get('volume')}:{int(at)}",
                          "category": "degraded", "severity": "degraded", "title": title,
                          "resolved": f"The salvage of Homestead's data volume at {when} is over a week old",
                          "body": body, "href": "/volumes"})
        facts += _reset_facts(host, ((reading or {}).get("watchdog") or {}).get("reset") or [], now)
    return facts


def _reset_facts(host, entries, now):
    """An alert for each time the watchdog stopped and started Homestead to
    free its data volume after a restart, in the last week."""
    facts = []
    for entry in entries:
        try:
            at = float(entry.get("at"))
        except (AttributeError, TypeError, ValueError):
            continue
        if not 0 <= now - at <= SALVAGE_SHOWN or entry.get("phase") != "done":
            continue
        node, result = entry.get("node") or host, str(entry.get("result") or "")
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at))
        why = (f"After {node} restarted without a drain, Longhorn kept Homestead's data volume {entry.get('volume')} attached "
               "without running it, so Homestead could not start.")
        avoid = "Restart hosts with Restart host on the host's page, which drains it first, so that Longhorn lets go of its volumes."
        if result == "accepted":
            title = "Homestead was stopped and started again to free its data volume after a restart"
            body = (f"{why} At {when} the node probe on {host} stopped Homestead, waited for the volume to detach, "
                    f"and started Homestead again. {avoid}")
        else:
            title = "Homestead's data volume was stuck after a restart, and freeing it did not finish"
            did = (f"asked Kubernetes to stop Homestead to free the volume, and the request was {result}"
                   if result.startswith("refused") else
                   f"tried to stop Homestead to free the volume, and Homestead was {result}" if result.startswith("not stopped")
                   else f"stopped Homestead to free the volume, and Homestead was {result or 'started again without confirmation'}")
            body = f"{why} At {when} the node probe on {host} {did}. It is not tried again until that host restarts. {avoid}"
        facts.append({"signals": {"reset": 1}, "key": f"watchdog-reset:{entry.get('volume')}:{int(at)}",
                      "category": "degraded", "severity": "degraded", "title": title,
                      "resolved": f"Freeing Homestead's data volume at {when} is over a week old", "body": body, "href": "/volumes"})
    return facts


def ensure_helper_key():
    if _helper_key is None:
        return
    data = {"key": base64.b64encode(_helper_key()).decode()}
    path = f"/api/v1/namespaces/{NS}/secrets/{NAMES.object_name('smart-key')}"
    try:
        current = kget(path)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        current = {}
    if current.get("data") == data:
        return
    meta = {"name": NAMES.object_name("smart-key"), "namespace": NS}
    if current.get("metadata", {}).get("resourceVersion"):
        meta["resourceVersion"] = current["metadata"]["resourceVersion"]
    body = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque", "metadata": meta, "data": data}
    ksend("PUT" if current else "POST", path if current else path.rsplit("/", 1)[0], body)
