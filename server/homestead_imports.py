"""
Import sources and discovery, the state the server binds for importing, and
the routes of the import pipeline, the image cache, schedules and VM creation.

Import sources are remote hosts (Unraid, Proxmox, plain SSH) registered in a
ConfigMap, with credentials in a Secret. Importing a container means:
  1. create a PVC for its appdata,
  2. run a Job that rsyncs the remote path into that PVC,
  3. create the Deployment pointing at it.
Step 2 is the part that takes real time, so it runs as a Job we can poll.

Split by feature (#623): importing a container lives in
homestead_container_import, the image cache in homestead_image_cache,
schedules in homestead_scheduled_jobs and VM disks, images and creation in
homestead_vm_create: read and replace their names there. This module offers only
the few the Unraid VM import reads through it (see the end of this file).
"""
import base64
import calendar
import copy
import json
import hashlib
import os
import re
import shlex
import secrets
import time
import homestead_copy_checks as COPY_CHECKS
import homestead_self as SELF
import urllib.error
import urllib.parse

import homestead_kube as KUBE
import homestead_names as NAMES
import homestead_shared as SHARED
import homestead_hvimage as HVIMAGE
import homestead_runtime as RUNTIME
import homestead_pod_resources as RESOURCES
import homestead_import_job as IMPORT_JOB
import homestead_cache as CACHE
import homestead_operations as OPS
import homestead_source_ssh as SOURCE_SSH
import homestead_capacity_review as SOURCE_REVIEW
import homestead_passthrough as PASSTHROUGH
import homestead_vm_network as VMNETWORK
import homestead_routes
import homestead_log_view as LOG_VIEW
import homestead_value_masks as MASKS

kget = ksend = create_pvc = build_deployment = None
NS = "lab"
# An ISO volume a new VM can install from (homestead_isos.ready_volume), set
# by the server; None where ISOs are not offered.
iso_ready = None
# Where the image cache keeps each node's full image list
# (homestead_image_cache), set by the server.
SCAN_DIR = ""        # set by the server; empty keeps scans in memory only
_cache = {}
hardware_features = lambda: []


# What bind() puts back for an argument it is not given: the module's own default,
# not the last bind's (a test's fake must not outlive the test).
_UNBOUND = {"hardware_features": hardware_features}


def bind(_kget, _ksend, _create_pvc, _build_dep, _ns, _cache_ref, _hardware_features=None):
    global kget, ksend, create_pvc, build_deployment, NS, _cache, hardware_features
    kget, ksend, create_pvc, build_deployment = _kget, _ksend, _create_pvc, _build_dep
    NS, _cache = _ns, _cache_ref
    # Name lookups need the same client, and binding here means a caller never
    # has to remember to do it separately.
    NAMES.bind(_kget)
    hardware_features = _hardware_features if _hardware_features else _UNBOUND["hardware_features"]


def _bust(*keys):
    CACHE.drop_where(_cache, lambda k: not keys or k.startswith(keys))


SAFE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$")


# --------------------------------------------------------------- sources
def _sources_map():
    return NAMES.object_name("sources", NS)


SOURCE_LOCK = SHARED.SharedLock("import-sources", strict=True, directory=lambda: OPS.DATA_DIR)


def _sources_state():
    try:
        cm = kget(f"/api/v1/namespaces/{NS}/configmaps/{_sources_map()}")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None, []
        raise
    rows = json.loads(cm.get("data", {}).get("sources.json", "[]"))
    if not isinstance(rows, list) or any(not isinstance(row, dict) or not SAFE.fullmatch(str(row.get("name", ""))) for row in rows):
        raise ValueError("The source list is invalid, so it is not replaced")
    if len({row["name"] for row in rows}) != len(rows):
        raise ValueError("Source inventory has duplicate names")
    return cm, rows


def list_sources():
    return _sources_state()[1]


def save_sources(srcs, current):
    name = _sources_map()
    body = {"apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": name, "namespace": NS},
            "data": {"sources.json": json.dumps(srcs, indent=2)}}
    if current is not None:
        meta = current.get("metadata", {})
        if not meta.get("uid") or not meta.get("resourceVersion"):
            raise ValueError("Source inventory identity is unavailable")
        body["metadata"].update(uid=meta["uid"], resourceVersion=meta["resourceVersion"])
        return ksend("PUT", f"/api/v1/namespaces/{NS}/configmaps/{name}", body)
    return ksend("POST", f"/api/v1/namespaces/{NS}/configmaps", body)


def add_source(name, host, user, password, kind="unraid", base_path="/mnt/user/appdata", port=22):
    if not SAFE.fullmatch(name):
        raise ValueError("name must be lowercase letters, numbers and dashes")
    endpoint = SOURCE_SSH.connection({"host": host, "user": user, "port": port})
    if kind not in ("unraid", "proxmox", "ssh") or not str(base_path).startswith("/") or any(c in str(base_path) for c in "\r\n\0"):
        raise ValueError("Choose a source type and an absolute appdata path")
    with SOURCE_LOCK:
        cm, srcs = _sources_state()
        if any(row["name"] == name for row in srcs):
            raise ValueError("That source already exists. Check it, or use a new name for a different connection.")
        # Immutable credentials keep a partial save or later reuse of a source
        # name from changing credentials underneath an existing copy Job.
        secret = f"homestead-src-{name}-{secrets.token_hex(4)}"
        sec = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque", "immutable": True,
               "metadata": {"name": secret, "namespace": NS, "labels": {"homestead.io/import-source": name}},
               "stringData": {"password": password or ""}}
        made = ksend("POST", f"/api/v1/namespaces/{NS}/secrets", sec)
        srcs.append({"name": name, **endpoint, "kind": kind, "base_path": base_path,
                     "credential_secret": secret, "added": time.strftime("%Y-%m-%d %H:%M")})
        try:
            save_sources(srcs, cm)  # failure never adopts the new Secret
        except urllib.error.HTTPError as error:
            # Refused, so no row names it: take it back now. Any other failure
            # may have saved the row, so the sweep decides once the list is read.
            if 400 <= error.code < 500:
                _remove_secret(secret, ((made or {}).get("metadata") or {}).get("uid"))
            raise
        return srcs


def del_source(name):
    with SOURCE_LOCK:
        cm, srcs = _sources_state()
        if not any(s["name"] == name for s in srcs):
            raise ValueError("Source no longer exists")
        gone = next(s for s in srcs if s["name"] == name)
        srcs = [s for s in srcs if s["name"] != name]
        save_sources(srcs, cm)
        # Its password goes with it, unless a helper still reads it: an import
        # copy or a probe that is running keeps it, and the sweep removes it
        # once they have gone. Removing a source does not cancel its Jobs.
        secret = source_secret(name, gone)
        if secret.startswith(f"homestead-src-{name}") and secret not in {source_secret(s["name"], s) for s in srcs}:
            try:
                found = KUBE.get_optional(f"/api/v1/namespaces/{NS}/secrets/{secret}", read=kget)
                if found and secret not in _secrets_in_use():
                    _remove_secret(secret, (found.get("metadata") or {}).get("uid"))
            except Exception as error:
                print(f"import source {name}: password left for the sweep: {str(error)[:160]}", flush=True)
        return srcs


SOURCE_LABEL = "homestead.io/import-source"
# A password made in the last ten minutes may belong to an add that is still
# writing its row, so the sweep leaves it until then.
SOURCE_SECRET_GRACE = 600


def _remove_secret(name, uid=None):
    body = {"apiVersion": "v1", "kind": "DeleteOptions"}
    if uid:
        body["preconditions"] = {"uid": uid}
    try:
        ksend("DELETE", f"/api/v1/namespaces/{NS}/secrets/{name}", body)
    except urllib.error.HTTPError as error:
        if error.code not in (404, 409):   # gone, or replaced since it was read
            raise
        return False
    return True


def _spec_secrets(spec):
    """The Secrets a pod spec reads: env, envFrom and volumes."""
    spec = spec or {}
    names = set()
    for container in (spec.get("containers") or []) + (spec.get("initContainers") or []):
        for env in container.get("env") or []:
            names.add((((env.get("valueFrom") or {}).get("secretKeyRef")) or {}).get("name"))
        for source in container.get("envFrom") or []:
            names.add((source.get("secretRef") or {}).get("name"))
    for volume in spec.get("volumes") or []:
        names.add((volume.get("secret") or {}).get("secretName"))
        for projected in (volume.get("projected") or {}).get("sources") or []:
            names.add((projected.get("secret") or {}).get("name"))
    return names - {None, ""}


def _secrets_in_use():
    """Every Secret a pod or Job in Homestead's namespace reads. Copies in
    other namespaces read their own copy (homestead_import_job.source_copy).
    A list that cannot be read raises: unknown users count as users."""
    used = set()
    for pod in KUBE.items(f"/api/v1/namespaces/{NS}/pods", read=kget):
        used |= _spec_secrets(pod.get("spec"))
    for job in KUBE.items(f"/apis/batch/v1/namespaces/{NS}/jobs", read=kget):
        used |= _spec_secrets(((job.get("spec") or {}).get("template") or {}).get("spec"))
    return used


def sweep_source_secrets(now=None):
    """On the leader: remove each source password no source names any more
    and no helper reads - left by a source removed while a copy still ran,
    by an add whose row was never saved, or by an older Homestead."""
    now = time.time() if now is None else now
    removed = []
    with SOURCE_LOCK:
        cm, srcs = _sources_state()
        if cm is None:
            # No list at all is not "no sources": it may be gone or not
            # restored yet, so nothing is removed until there is one.
            return removed
        named = {source_secret(s["name"], s) for s in srcs}
        selector = urllib.parse.quote(SOURCE_LABEL)
        unnamed = []
        for row in KUBE.items(f"/api/v1/namespaces/{NS}/secrets?labelSelector={selector}", read=kget):
            meta = row.get("metadata") or {}
            name = meta.get("name") or ""
            try:
                made = calendar.timegm(time.strptime(meta["creationTimestamp"], "%Y-%m-%dT%H:%M:%SZ"))
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if (name in named or not name.startswith("homestead-src-") or not meta.get("uid")
                    or meta.get("deletionTimestamp") or now - made < SOURCE_SECRET_GRACE):
                continue
            unnamed.append((name, meta["uid"]))
        if not unnamed:
            return removed
        used = _secrets_in_use()
        for name, uid in unnamed:
            if name not in used and _remove_secret(name, uid):
                removed.append(name)
    return removed


def source_secret(name, src=None):
    """This source's password secret."""
    return (src or {}).get("credential_secret") or f"homestead-src-{name}"


def _source(name):
    s = next((x for x in list_sources() if x["name"] == name), None)
    if not s:
        raise ValueError(f"no import source named {name}")
    return s


def _trust_context(cm, src, actor):
    meta = (cm or {}).get("metadata", {})
    if not meta.get("uid") or not meta.get("resourceVersion"):
        raise ValueError("Source inventory identity is unavailable")
    return {"action": "source-trust", "actor": actor, "namespace": NS,
            "uid": meta["uid"], "version": meta["resourceVersion"], "source": src}


def scan_source(name, actor):
    cm, srcs = _sources_state()
    src = next((s for s in srcs if s["name"] == name), None)
    if src is None:
        raise ValueError("Source no longer exists")
    context = _trust_context(cm, src, actor)
    found = SOURCE_SSH.candidate(run_probe("key-" + name, SOURCE_SSH.scan_script(src), src, authenticated=False))
    config = {"name": name, "key": found["key"]}
    previous = (src.get("ssh_trust") or {}).get("fingerprint", "")
    return {**config, **found, "connection": SOURCE_SSH.connection(src), "previous": previous,
            "changed": bool(previous and previous != found["fingerprint"]),
            "capacity_token": SOURCE_REVIEW.issue(config, context)}


def trust_source(body, actor):
    with SOURCE_LOCK:
        cm, srcs = _sources_state()
        src = next((s for s in srcs if s["name"] == body.get("name")), None)
        if src is None:
            raise ValueError("Source no longer exists")
        context = _trust_context(cm, src, actor)
        found = SOURCE_SSH.key(body.get("key"))
        config = {"name": src["name"], "key": found["key"], "capacity_token": body.get("capacity_token")}
        if body.get("confirm_fingerprint") is not True or not SOURCE_REVIEW.valid(config, context):
            raise ValueError("Scan again and confirm the fingerprint from the source host's console")
        src["ssh_trust"] = {**found, "connection": SOURCE_SSH.connection(src), "by": actor,
                            "verified_at": time.strftime("%Y-%m-%d %H:%M")}
        save_sources(srcs, cm)
        return {"ok": True, "sources": srcs}


# --------------------------------------------------------------- discovery
def browse_source(name, path=None):
    """List candidate appdata directories on a source host, via a short-lived Job.

    We cannot SSH from the API server, so we run a pod that does it and read the
    result from its logs. Slower than a direct call but keeps credentials inside
    the cluster.
    """
    s = _source(name)
    p = path or s.get("base_path", "/mnt/user/appdata")
    remote_cmd = f"entries=$(ls -1 {shlex.quote(p)}) || exit $?; printf '%s\\n' \"$entries\" | head -200"
    script = _ssh_script(s, remote_cmd)
    return run_probe(f"browse-{name}", script, s)


def _ssh_script(src, remote_cmd):
    return SOURCE_SSH.command(src, remote_cmd)


def source_containers(name):
    """List Docker containers on an Unraid/generic Docker source.

    Docker's JSON line format gives us the real image reference instead of
    asking the user to remember or retype it during import.
    """
    src = _source(name)
    lines = run_probe(f"containers-{name}", _ssh_script(
        src, "entries=$(docker ps -a --format '{{json .}}') || exit $?; printf '%s\\n' \"$entries\" | head -200"), src)
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except Exception:
            continue
        nm = row.get("Names") or row.get("Name") or ""
        if nm:
            out.append({"name": nm, "image": row.get("Image", ""),
                        "state": row.get("State", ""), "status": row.get("Status", "")})
    return sorted(out, key=lambda x: x["name"].lower())


DEFAULT_SHM_MB = 64


def _shm_mb(size):
    """The /dev/shm a container was given, in MiB, if it was more than default."""
    try:
        megabytes = int(size or 0) // 1024 ** 2
    except (TypeError, ValueError):
        return 0
    return megabytes if megabytes > DEFAULT_SHM_MB else 0


def _tmpfs_mb(options):
    """The size a tmpfs mount was given, in MiB, or 0 when it was not."""
    # A percentage is of the source host's memory, so it is left unknown and
    # the form offers its default size.
    match = re.search(r"size=(\d+(?:\.\d+)?)([kmgt]?)(?=,|$)", str(options or "").lower())
    if not match:
        return 0
    amount, unit = float(match.group(1)), match.group(2)
    scale = {"": 1 / 1024 ** 2, "k": 1 / 1024, "m": 1, "g": 1024, "t": 1024 ** 2}[unit]
    return max(1, int(amount * scale))


RUN_AS_MAX = 2 ** 31 - 1


def _words(value):
    """Docker writes Entrypoint and Cmd as a list, or null when there is none."""
    # An empty word is kept: as an argument the program receives it as written.
    return [value] if isinstance(value, str) else [str(word) for word in value or []]


def _run_settings(config):
    """What the container ran, and as whom, as Docker reports it.

    Docker's inspect holds the image's own values merged with anything the
    container set (Unraid's Post Arguments are its Cmd), so carrying them is
    exact. Docker runs Cmd on its own when there is no entrypoint; Kubernetes
    would put the image's entrypoint in front of args, so Cmd becomes the
    whole command then.
    """
    entrypoint, cmd = _words(config.get("Entrypoint")), _words(config.get("Cmd"))
    if entrypoint == [""]:
        # docker run --entrypoint "" stores [""]: there is no entrypoint then.
        entrypoint = []
    command, args = (entrypoint, cmd) if entrypoint else (cmd, [])
    user = str(config.get("User") or "").strip()
    match = re.fullmatch(r"(\d+)(?::(\d+))?", user)
    # Kubernetes holds a user or group id up to 2147483647.
    if match and any(int(part) > RUN_AS_MAX for part in match.groups() if part):
        match = None
    return {"command": command, "args": args, "working_dir": str(config.get("WorkingDir") or ""),
            # Only a number carries over: a name means whatever the image's
            # own /etc/passwd says, which Kubernetes cannot look up.
            "user": user,
            "run_as_user": int(match.group(1)) if match else None,
            "run_as_group": int(match.group(2)) if match and match.group(2) else None}


def inspect_source_container(name, container):
    """Translate Docker inspect fields into Homestead's deploy/import model."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", container or ""):
        raise ValueError("invalid container name")
    src = _source(name)
    # Docker does not say whether a bind mount is a file, and a file copied
    # as a folder fails halfway through the copy. The host is asked in the
    # same connection: one FILE line per bind source that is a single file.
    quoted = shlex.quote(container)
    lines = run_probe(f"inspect-{name}", _ssh_script(
        src, f"docker inspect {quoted} 2>/dev/null || exit $?; echo; "
             "docker inspect --format '{{range .Mounts}}{{if eq .Type \"bind\"}}{{println .Source}}{{end}}{{end}}' "
             f"{quoted} 2>/dev/null | while IFS= read -r p; do [ -f \"$p\" ] && printf 'FILE %s\\n' \"$p\"; done; true"), src)
    files = {line[5:] for line in lines if line.startswith("FILE /")}
    try:
        # Kubernetes combines a probe container's stdout and stderr.  SSH can
        # therefore put a host-key notice ahead of Docker's JSON on older
        # sources.  Decode the first JSON value instead of assuming byte zero.
        text = "\n".join(lines)
        starts = [i for i in (text.find("["), text.find("{")) if i >= 0]
        if not starts:
            raise ValueError("Docker returned no JSON")
        raw, _ = json.JSONDecoder().raw_decode(text[min(starts):])
        item = raw[0] if isinstance(raw, list) else raw
    except Exception as e:
        raise ValueError(f"could not inspect {container}: {e}")
    config, host = item.get("Config", {}) or {}, item.get("HostConfig", {}) or {}
    import homestead_privileges as PRIV
    privileges = PRIV.from_docker("", host.get("Privileged"), host.get("CapAdd") or (),
                                  [d.get("PathOnHost", "") for d in host.get("Devices") or []])
    env = {}
    for pair in config.get("Env", []) or []:
        key, sep, val = pair.partition("=")
        if sep and key not in ("PATH", "HOSTNAME", "HOME", "TERM"):
            env[key] = val
    ports = []
    bindings = host.get("PortBindings", {}) or {}
    exposed = config.get("ExposedPorts", {}) or {}
    # A port the image only declares was never on the LAN: Docker publishes
    # what has a binding, or everything when the container uses the host's
    # network or was started with -P. The rest is offered, not ticked.
    publish_all = host.get("NetworkMode") == "host" or bool(host.get("PublishAllPorts"))
    for spec in sorted(set(bindings) | set(exposed)):
        num, _, proto = spec.partition("/")
        if not num.isdigit():
            continue
        vals = bindings.get(spec) or [{}]
        hp = next((x.get("HostPort") for x in vals if x.get("HostPort")), num)
        ports.append({"container": int(num), "host": int(hp),
                      "protocol": (proto or "tcp").upper(), "expose": publish_all or spec in bindings})
    mounts = [{"source": m.get("Source", ""), "path": m.get("Destination", ""),
               "type": m.get("Type", ""), "file": m.get("Type") == "bind" and m.get("Source") in files,
               "size_mb": _tmpfs_mb(m.get("Mode", "")) if m.get("Type") == "tmpfs" else 0}
              for m in item.get("Mounts", []) or [] if m.get("Destination")]
    # --tmpfs never appears in Mounts, only in HostConfig, and it is how
    # /tmp/cache is usually given to Frigate on Unraid.
    for destination, options in (host.get("Tmpfs", {}) or {}).items():
        if destination and not any(row["path"] == destination for row in mounts):
            mounts.append({"source": "", "path": destination, "type": "tmpfs",
                           "size_mb": _tmpfs_mb(options)})
    app_mount = _config_mount(mounts, src.get("base_path", "/mnt/user/appdata"))
    labels = config.get("Labels", {}) or {}
    devices = host.get("Devices", []) or []
    paths = " ".join([d.get("PathOnHost", "") for d in devices] + (host.get("Binds", []) or [])).lower()
    hardware = []
    for feature in hardware_features():
        host_path = feature.get("host_path", "").lower().rstrip("/")
        if host_path and (host_path in paths or any(
                str(d.get("PathOnHost", "")).lower().startswith(host_path + "/") for d in devices)):
            hardware.append(feature["id"])
    return {
        **privileges,
        "name": (item.get("Name") or container).lstrip("/"),
        "source_container_id": item.get("Id", ""),
        "source_running": bool((item.get("State") or {}).get("Running")),
        "image": config.get("Image", ""),
        "icon": (labels.get("net.unraid.docker.icon", "")
                 or labels.get("homestead.icon", "")),
        "webui": labels.get("net.unraid.docker.webui", ""),
        "env": env, "ports": ports, "mounts": mounts, **_run_settings(config),
        "remote_path": app_mount["source"] if app_mount else "",
        "mount_path": app_mount["path"] if app_mount else "/config",
        # Nothing on the host said where this container keeps its config, so the
        # import must not pretend: a guessed path is one rsync cannot find.
        "guessed_path": not app_mount,
        "network_mode": host.get("NetworkMode", "bridge"), "hardware": hardware,
        "memory": str(host.get("MemoryReservation")) if int(host.get("MemoryReservation") or 0) > 0 else
                  str(min(256 * 1024 ** 2, int(host.get("Memory") or 256 * 1024 ** 2))),
        "memory_limit": str(host.get("Memory")) if int(host.get("Memory") or 0) > 0 else "",
        # Docker's --shm-size has no Kubernetes equivalent: a pod gets 64 MiB of
        # /dev/shm whatever it asks for. Frigate keeps every camera's frames
        # there, so a container given more on the source has to be given it
        # again here or ffmpeg hands over frames that never fit.
        "shm_mb": _shm_mb(host.get("ShmSize")),
    }


CONFIG_MOUNTS = ("/config", "/data", "/etc/config", "/var/lib")


def _config_mount(mounts, base_path):
    """The bind mount holding this container's configuration, or None.

    Usually it lives under the source's appdata directory. Plenty of Unraid
    templates keep it elsewhere - Frigate often sits beside the recordings on
    a camera share - so a container path that conventionally means config is
    the second choice. Guessing a path that is not there is not a choice at
    all: rsync only discovers that halfway through a copy.
    """
    binds = [m for m in mounts if m.get("source", "").startswith("/") and m.get("path")]
    under_base = [m for m in binds if m["source"].startswith(base_path.rstrip("/") + "/")
                  or m["source"] == base_path.rstrip("/")]
    if under_base:
        return under_base[0]
    return next((m for m in binds if m["path"].rstrip("/") in CONFIG_MOUNTS), None)


def run_probe(tag, script, src, timeout=70, *, authenticated=True):
    """Run a one-shot pod, wait for it, return its stdout."""
    setup = SOURCE_SSH.setup(src) if authenticated else ""
    pod = f"homestead-probe-{re.sub(r'[^a-z0-9-]', '-', tag)[:30]}-{secrets.token_hex(5)}"
    body = {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": pod, "namespace": NS, "labels": NAMES.labels("probe")},
        "spec": {"restartPolicy": "Never", "terminationGracePeriodSeconds": 1,
                 "automountServiceAccountToken": False, "activeDeadlineSeconds": timeout,
                 "containers": [{
                     "name": "probe", "image": NAMES.HELPER_IMAGE, "securityContext": {"runAsUser": 0},
                     "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"memory": "256Mi"}},
                     "command": ["sh", "-c",
                                 "set -e\napk add --no-cache openssh-client sshpass >/dev/null 2>&1\n" + setup + script],
                     "env": [{"name": "SSHPASS", "valueFrom": {"secretKeyRef": {
                         "name": source_secret(src["name"], src), "key": "password"}}}] if authenticated else [],
                 }]},
    }
    receipt = ksend("POST", f"/api/v1/namespaces/{NS}/pods", body)
    uid = receipt.get("metadata", {}).get("uid")
    if not uid or receipt.get("metadata", {}).get("name") != pod:
        raise ValueError("Starting the probe was not confirmed. Nothing was retried or cleaned up by name.")
    out, deadline = "", time.time() + timeout
    try:
        while time.time() < deadline:
            time.sleep(2)
            current = kget(f"/api/v1/namespaces/{NS}/pods/{pod}")
            if current.get("metadata", {}).get("uid") != uid:
                raise ValueError("The probe changed, so its result is not trusted")
            st = current.get("status", {})
            if st.get("phase") in ("Succeeded", "Failed"):
                if st["phase"] != "Succeeded":
                    raise ValueError("The SSH check failed. Check the source key, login and SSH service. A changed key needs a new fingerprint review.")
                break
        else:
            raise ValueError("The SSH check timed out, so no result was accepted")
        import urllib.request
        out = _pod_logs(pod)
        if kget(f"/api/v1/namespaces/{NS}/pods/{pod}").get("metadata", {}).get("uid") != uid:
            raise ValueError("The probe changed while its logs were read, so its result is not trusted")
    finally:
        try:
            ksend("DELETE", f"/api/v1/namespaces/{NS}/pods/{pod}",
                  {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": uid}})
        except Exception:
            pass
    return [l.strip() for l in out.splitlines() if l.strip()]


def _pod_logs(pod, ns=None):
    import urllib.request
    from homestead_shim import raw_get  # provided by server.py
    return raw_get(f"/api/v1/namespaces/{ns or NS}/pods/{pod}/log?tailLines=400")


# The parts (#623), imported last: each imports this module for what bind() sets.
import homestead_container_import as CONTAINER_IMPORT  # noqa: E402
import homestead_image_cache as IMAGES  # noqa: E402
import homestead_scheduled_jobs as SCHEDULED_JOBS  # noqa: E402
import homestead_vm_create as VM_CREATE  # noqa: E402
# What the Unraid VM import reads through this module, which server.py hands it
# in bind() (its tests hand in a fake). Everything else is read, and replaced in
# tests, where it is defined.
from homestead_vm_create import (  # noqa: E402,F401
    VM_DISK_LABEL, _get_or_none, _recheck_vm_creation, _required_name, commit_vm, prepare_vm, vm_disk_import_plan,
)


# server.py's helpers the routes below call, bound by name (bind_routes):
# an import's capacity review lives there still.
ROUTE_NEEDS = ("guard_managed_smb", "preview_import", "reviewed_import", "workload_service_names")


def bind_routes(helpers):
    missing = set(ROUTE_NEEDS) - set(helpers)
    if missing:
        raise TypeError("homestead_imports needs " + ", ".join(sorted(missing)))
    globals().update({name: helpers[name] for name in ROUTE_NEEDS})


def _prepull(request):
    b = request.body
    result = IMAGES.prepull(b["image"], b.get("nodes"), own=True, reuse=True)
    if result.get("reused"):
        return result       # its job is the one the first click started
    result["operation"] = OPS.start(
        "image-pull", f"Pull {b['image']}",
        {"kind": "Image", "name": b["image"], "namespace": NS},
        "/image-cache", {"namespace": NS, "name": result["daemonset"]})
    return result


def _cleanup_image(request):
    b = request.body
    result = IMAGES.cleanup_image(b.get("digest"), b.get("nodes"))
    result["operation"] = OPS.start(
        "image-cleanup", f"Clean cached image {result['digest'][:19]}…",
        {"kind": "Image", "name": result["image"], "namespace": NS},
        "/image-cache", {"namespace": NS, "pods": result["pods"]})
    return result


def _delete_vm_image(request):
    homestead_routes.forget("vmimages")
    b = request.body
    return VM_CREATE.delete_vm_image(b.get("namespace", ""), b.get("name", ""), b.get("confirm", ""))


def _delete_import(request):
    """An import's record, and what it made that the request also names."""
    b = request.body
    plan = CONTAINER_IMPORT.import_cleanup_plan(b.get("name"), b.get("namespace"))
    if plan.get("journalled") and not plan.get("removable") and any(b.get(key) for key in ("remove_workload", "remove_volume", "remove_volumes")):
        raise ValueError("This import retains workloads and volumes. Manage them separately after inspecting the copy.")
    if plan.get("removable"):
        # A failed or cancelled import: its stamped objects go, and the volumes it created only when named.
        if plan["workload"]:
            guard_managed_smb(plan["namespace"], plan["workload"])
        wanted = [str(claim) for claim in (b.get("remove_volumes") or [])]
        result = CONTAINER_IMPORT.delete_import(b.get("name"), b.get("namespace"), volumes=wanted)
        homestead_routes.forget("wl", "ov", "network")
        return {**result, "releasing": []}
    made = {row["name"] for row in plan["volumes"] if row["created"]}
    # The request names claims; asking for all of them is the old
    # boolean, which an import with one volume still sends.
    wanted = [str(claim) for claim in (b.get("remove_volumes") or [])]
    if b.get("remove_volume") and not wanted:
        wanted = [row["name"] for row in plan["volumes"] if row["created"]]
    borrowed = [claim for claim in wanted if claim not in made]
    if borrowed:
        raise ValueError(f"this import copied into {', '.join(sorted(borrowed))} "
                         "without creating it, so it will not delete it")
    if b.get("remove_workload") and plan["workload"]:
        guard_managed_smb(plan["namespace"], plan["workload"])
    # The Services of the app are read before the Job or anything else is deleted.
    wants_workload = bool(b.get("remove_workload") and plan["workload"])
    ns, name = plan["namespace"], plan["workload"]
    services = set(workload_service_names(ns, name)) | {name} if wants_workload else set()
    removed, done, left = [], [], []
    state = {"pods_gone": True}

    def drop(path, label):
        """Delete it; 404 is already gone, any other answer leaves it, named."""
        try:
            ksend("DELETE", path)
        except urllib.error.HTTPError as error:
            if error.code != 404:
                left.append(label)
                return False
        except Exception:      # a timeout, a refused connection
            left.append(label)
            return False
        return True

    def remove_what_it_made():
        """Each address, then the app, then the volumes: every one tried, and the Job
        deleted only when none is left, since the Job's record is what lets the
        next try find them. The app waits for its addresses: without it they
        could not be found again."""
        for service in sorted(services):
            if drop(f"/api/v1/namespaces/{ns}/services/{service}", f"address {service}"):
                done.append(f"address {service}")
        if wants_workload:
            if left:
                left.append(f"workload {name}, not tried while an address is left")
            elif drop(f"/apis/apps/v1/namespaces/{ns}/deployments/{name}", f"workload {name}"):
                removed.append(f"workload {name}")
                # Its pod holds the same claims the caller may be deleting
                # next, so wait for it to go rather than leaving them
                # Terminating behind the pvc-protection finaliser.
                state["pods_gone"] = CONTAINER_IMPORT.wait_for_pods_gone(ns, f"app={name}")
            homestead_routes.forget("wl", "ov", "network")
        if left and wanted:
            left.extend(f"volume {claim}, not tried" for claim in wanted)
        else:
            for claim in wanted:
                if drop(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{claim}", f"volume {claim}"):
                    removed.append(f"volume {claim}")
                homestead_routes.forget("vol", "stor")
        if left:
            raise ValueError("Not everything was removed, so the import was kept and can be removed again. "
                             "Removed this time: " + (", ".join(done + removed) or "nothing")
                             + ". Still there: " + ", ".join(left) + ".")

    state["hook_done"] = False

    def hooked():
        remove_what_it_made()
        state["hook_done"] = True
    try:
        result = CONTAINER_IMPORT.delete_import(b.get("name"), b.get("namespace"), before_job=hooked)
    except Exception as error:
        if not state["hook_done"]:
            raise
        # Everything it made is gone. Whether the Job still is decides what to say.
        homestead_routes.forget("wl", "ov", "network", "vol", "stor")
        try:
            job_there = kget(f"/apis/batch/v1/namespaces/{ns}/jobs/{b.get('name')}") is not None
        except urllib.error.HTTPError as gone:
            job_there = False if gone.code == 404 else None
        except Exception:
            job_there = None
        made = "Removed this time: " + (", ".join(done + removed) or "nothing") + ". "
        if job_there is False:
            if isinstance(error, ValueError):
                raise ValueError(made + str(error)) from error     # names what is left, and what to do
            raise ValueError(made + "The copy job is gone, but a step after it failed: "
                             + str(error)[:160]) from error
        if job_there is None:
            raise ValueError("The import's copy job may still be there: Homestead could not check. " + made
                             + "Remove the import again to finish.") from error
        raise ValueError("The import's copy job could not be deleted. " + made
                         + "Still there: the copy job. Remove the import again to finish.") from error
    if result.get("journalled"):
        return {**result, "removed": [], "releasing": []}
    # A claim something still mounts only gets a deletion stamp, so
    # say it is releasing rather than reporting it gone.
    releasing, unchecked = [], []
    for claim in wanted:
        try:
            live = kget(f"/api/v1/namespaces/{plan['namespace']}/"
                        f"persistentvolumeclaims/{claim}")
        except urllib.error.HTTPError as error:
            if error.code != 404:
                unchecked.append(claim)
            continue
        except Exception:
            unchecked.append(claim)
            continue
        if (live.get("metadata", {}) or {}).get("deletionTimestamp"):
            releasing.append(claim)
    result["releasing"] = releasing
    if removed:
        result["message"] = result["message"] + " with " + " and ".join(removed)
    if result.get("releasing"):
        result["message"] += (" — " + ", ".join(result["releasing"])
                              + " will finish deleting once released")
    if unchecked:
        result["message"] += (f" — Homestead could not check whether {', '.join(unchecked)} "
                              "has finished deleting")
    if not state["pods_gone"]:
        result["message"] += " — the app's pods had not stopped yet, so its volumes can take a moment to finish deleting"
    result["removed"] = removed
    return result


# Its routes and who may use them (homestead_routes.py).
def _schedule_saved(request):
    SCHEDULED_JOBS.save_job(request.body)
    return {"ok": True}


def _schedule_run(request):
    SCHEDULED_JOBS.run_job_now(request.body["name"])
    return {"ok": True}


ROUTES = {
    ("POST", "/api/schedules"): ("operator", _schedule_saved),
    ("POST", "/api/schedules/run"): ("operator", _schedule_run),
    ("POST", "/api/images/prepull"): ("operator", _prepull),
    ("POST", "/api/images/cleanup"): ("admin", _cleanup_image),
    ("POST", "/api/images/vm/delete"): ("admin", _delete_vm_image),
    ("POST", "/api/images/forget-rollback"): ("admin", lambda request: IMAGES.forget_rollback(
        request.body.get("namespace") or NS, request.body.get("name", ""))),
    ("POST", "/api/imports/delete"): ("admin", _delete_import),
    ("POST", "/api/import/preview"): ("admin", lambda request: preview_import(request.body)),
    ("POST", "/api/import"): ("admin", lambda request: reviewed_import(request.body)),
    # A disk's or image's address can carry its login: stripped below reveal.
    # Why one failed can hold a password: hidden as in logs.
    ("GET", "/api/vm-disks"): ("viewer", lambda request: LOG_VIEW.for_role(
        request.role, MASKS.for_role(request.role, VM_CREATE.list_vm_disks()))),
    ("GET", "/api/sources"): ("admin", lambda request: list_sources()),
    ("GET", "/api/imports"): ("viewer", lambda request: CONTAINER_IMPORT.import_status(request.role)),
    ("POST", "/api/imports/cleanup-plan"): ("admin", lambda request: CONTAINER_IMPORT.import_cleanup_plan(request.body.get("name"), request.body.get("namespace"))),
    ("POST", "/api/images/prepull/stop"): ("operator", lambda request: IMAGES.stop_prepull(request.body.get("name"))),
    ("POST", "/api/images/scan"): ("admin", lambda request: IMAGES.start_image_scan()),
    ("POST", "/api/schedules/delete"): ("operator", lambda request: SCHEDULED_JOBS.del_job(request.body["name"])),
    ("POST", "/api/sources/scan"): ("admin", lambda request: scan_source(request.body.get("name"), request.user)),
    ("POST", "/api/sources/trust"): ("admin", lambda request: trust_source(request.body, request.user)),
    ("POST", "/api/sources/inspect"): ("admin", lambda request: inspect_source_container(request.body["name"], request.body["container"])),
    ("GET", "/api/images/vm"): ("viewer", lambda request: LOG_VIEW.for_role(request.role, MASKS.for_role(
        request.role, homestead_routes.cached("vmimages", 15, VM_CREATE.vm_image_cache)))),
    ("GET", "/api/images"): ("viewer", lambda request: homestead_routes.cached("imgcache", 30, IMAGES.image_cache)),
    ("GET", "/api/schedules"): ("viewer", lambda request: LOG_VIEW.for_role(
        request.role, homestead_routes.cached("cron", 8, SCHEDULED_JOBS.list_jobs))),
    ("POST", "/api/sources/measure"): ("admin", lambda request: CONTAINER_IMPORT.measure_source_paths(request.body.get("name"), request.body.get("paths") or [], request.body.get("seconds", 25))),
    ("POST", "/api/sources"): ("admin", lambda request: {"ok": True, "sources": add_source(request.body["name"], request.body["host"], request.body["user"], request.body.get("password"), request.body.get("kind", "unraid"), request.body.get("base_path", "/mnt/user/appdata"), request.body.get("port", 22))}),
    ("POST", "/api/sources/delete"): ("admin", lambda request: {"ok": True, "sources": del_source(request.body["name"])}),
    ("POST", "/api/sources/browse"): ("admin", lambda request: {"entries": browse_source(request.body["name"], request.body.get("path"))}),
    ("POST", "/api/sources/containers"): ("admin", lambda request: {"containers": source_containers(request.body["name"])}),
    ("GET", "/api/volumes/ownership"): ("viewer", lambda request: CONTAINER_IMPORT.ownership_hint(
        (request.query.get("namespace") or [NS])[0], (request.query.get("name") or [""])[0])),
    ("GET", "/api/vm-disks/import-plan"): ("viewer", lambda request: VM_CREATE.vm_disk_import_plan(
        (request.query.get("ns") or [NS])[0], (request.query.get("name") or [""])[0])),
    ("POST", "/api/volumes/chown"): ("admin", lambda request: CONTAINER_IMPORT.chown_claim(
        request.body.get("namespace") or NS, request.body.get("name"), request.body.get("uid"), request.body.get("gid"))),
    ("POST", "/api/vm-disks/import"): ("admin", lambda request: VM_CREATE.import_vm_disk(request.body, ops=OPS)),
}
