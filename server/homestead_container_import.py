"""
Importing a container: measuring the source folders, the Job that copies them
into a claim, its progress, and the imports Homestead lists and cleans up.

Split by feature from homestead_imports (#623), moved unchanged. Names that
homestead_imports owns or that server.py binds there are read through it (I.name),
so a replacement there still applies; read and replace the names defined here, here.
"""
import copy
import re
import shlex
import time
import homestead_cancel_rerun as RERUN
import homestead_copy_checks as COPY_CHECKS
import urllib.error
import urllib.parse
import homestead_kube as KUBE
import homestead_log_view as LOG_VIEW
import homestead_names as NAMES
import homestead_pod_resources as RESOURCES
import homestead_import_job as IMPORT_JOB
import homestead_operations as OPS
import homestead_source_ssh as SOURCE_SSH
import homestead_storage_classes as STORAGE_CLASSES


# --------------------------------------------------------------- import job
MEASURE_LINE = re.compile(r"^(\d+)\s+(.*)$")


def measure_source_paths(name, paths, seconds=25):
    """Ask the source host how big each folder is, and stop asking if it drags.

    du walks every inode, which on a deep appdata tree can take longer than
    anyone wants to wait at a modal. Each path is measured under its own
    timeout so one slow folder costs that folder's answer rather than the
    whole measurement, and an unmeasured folder is reported as unknown instead
    of as zero.
    """
    src = I._source(name)
    seconds = max(5, min(120, int(seconds or 25)))
    wanted = []
    for item in paths or []:
        candidate = str(item or "").strip().rstrip("/")
        if not candidate.startswith("/"):
            raise ValueError(f"path must be absolute, got {candidate or '(blank)'}")
        if candidate not in wanted:
            wanted.append(candidate)
    if not wanted:
        return {"paths": [], "total_bytes": 0, "complete": True, "suggested_gb": 1}

    # du -sk is the portable spelling: busybox and GNU both have it.
    commands = []
    for candidate in wanted:
        quoted = shlex.quote(candidate)
        commands.append(f"printf '%s\\n' {shlex.quote('### ' + candidate)}; [ -e {quoted} ] || echo MISSING; "
                        f"[ -e {quoted} ] && {{ timeout {seconds} du -sk {quoted} 2>/dev/null "
                        f"|| echo TIMEOUT; }}; true")
    lines = I.run_probe(f"measure-{name}", I._ssh_script(src, "; ".join(commands)), src,
                      timeout=min(180, seconds * len(wanted) + 40))

    rows, current = [], None
    for line in lines:
        if line.startswith("### "):
            current = line[4:].strip()
            rows.append({"path": current, "bytes": None, "measured": False, "exists": True,
                         "timed_out": False})
            continue
        if not rows:
            continue
        if line.strip() == "MISSING":
            rows[-1]["exists"] = False
            continue
        if line.strip() in ("TIMEOUT", "UNKNOWN"):
            rows[-1]["timed_out"] = True
            continue
        match = MEASURE_LINE.match(line.strip())
        if match and rows[-1]["bytes"] is None:
            rows[-1].update(bytes=int(match.group(1)) * 1024, measured=True)
    _deduct_nested(rows)
    measured = [row for row in rows if row["measured"]]
    total = sum(row["bytes"] for row in measured)
    missing = [row["path"] for row in rows if not row["exists"]]
    complete = bool(rows) and len(measured) == len(rows)
    # Room for the copy plus what the app writes next; never below 1 GiB.
    suggested = max(1, int(total / (1024 ** 3) * 1.25) + 1)
    return {"paths": rows, "total_bytes": total, "complete": complete, "missing": missing,
            "suggested_gb": suggested, "timeout_seconds": seconds}


def _deduct_nested(rows):
    """du counts a subfolder inside its parent; the copy will not.

    Anything mapped separately is excluded from its parent's rsync, so the
    parent's measured size has to lose it too - otherwise a 4 TB recordings
    folder is counted once against the appdata volume it is not going to and
    once against the volume it is.
    """
    by_path = {row["path"]: row for row in rows if row["measured"]}
    for row in rows:
        if not row["measured"]:
            continue
        inside = sum(other["bytes"] for path, other in by_path.items()
                     if path.startswith(row["path"] + "/")
                     # Only the nearest parent deducts a folder, or a tree three
                     # deep would subtract the same bytes twice.
                     and not any(path.startswith(mid + "/") and mid.startswith(row["path"] + "/")
                                 for mid in by_path))
        if inside:
            row["gross_bytes"] = row["bytes"]
            row["bytes"] = max(0, row["bytes"] - inside)


def _ownership(cfg):
    """The uid:gid imported files should end up owned by, if any.

    rsync runs as root with --no-owner, so everything it writes lands owned by
    root. A container that runs as its own user - mosquitto as 1883, a
    linuxserver image as PUID - then cannot write to its own appdata.
    """
    def _id(value):
        text = str(value if value is not None else "").strip()
        if not text:
            return None
        if not text.isdigit() or not 0 <= int(text) <= 65535:
            raise ValueError("user and group ids must be whole numbers between 0 and 65535")
        return int(text)

    env = cfg.get("env") or {}
    uid = _id(cfg.get("uid") if cfg.get("uid") not in (None, "") else env.get("PUID"))
    gid = _id(cfg.get("gid") if cfg.get("gid") not in (None, "") else env.get("PGID"))
    if uid is not None and gid is None:
        gid = uid
    return uid, gid


def _run_settings(cfg):
    """The source container's command, working folder and user, as the form sent them.

    They are copied from the source as they were, so an image update later
    keeps this command rather than taking the new image's own.
    """
    settings = {}
    for key in ("command", "args"):
        value = cfg.get(key)
        if value in (None, []):
            continue
        if not isinstance(value, list) or not all(isinstance(word, str) for word in value):
            raise ValueError(f"{key} must be a list of words")
        settings[key] = list(value)
    if cfg.get("working_dir"):
        settings["working_dir"] = str(cfg["working_dir"])
    for key in ("run_as_user", "run_as_group"):
        value = cfg.get(key)
        if value in (None, ""):
            continue
        text = str(value).strip()
        if not text.isdigit() or int(text) > I.RUN_AS_MAX:
            raise ValueError("the user and group to run as must be whole numbers between 0 and 2147483647")
        settings[key] = int(text)
    return settings


def _numeric(value):
    text = str(value if value is not None else "").strip()
    return int(text) if text.isdigit() and 0 <= int(text) <= 65535 else None


def ownership_hint(namespace, pvc):
    """Who should own this claim's files, judged from whatever mounts it.

    The answer is never guessed: it comes from the workload itself, in the
    order of how explicit each source is - the PUID/PGID convention first,
    then a securityContext, then the pod's fsGroup. When nothing says, the
    mounting workload and its image are reported so the answer can be looked
    up rather than invented.
    """
    namespace = str(namespace or I.NS)
    try:
        deployments = I.kget(f"/apis/apps/v1/namespaces/{namespace}/deployments").get("items", [])
    except Exception:
        deployments = []
    for deployment in deployments:
        spec = ((deployment.get("spec", {}) or {}).get("template", {}) or {}).get("spec", {}) or {}
        mounted = {volume.get("name") for volume in spec.get("volumes", []) or []
                   if (volume.get("persistentVolumeClaim") or {}).get("claimName") == pvc}
        if not mounted:
            continue
        workload = deployment["metadata"]["name"]
        pod_security = spec.get("securityContext", {}) or {}
        for container in spec.get("containers", []) or []:
            if not any(mount.get("name") in mounted
                       for mount in container.get("volumeMounts", []) or []):
                continue
            env = {item.get("name"): item.get("value", "")
                   for item in container.get("env", []) or [] if item.get("name")}
            security = container.get("securityContext", {}) or {}
            image = container.get("image", "")
            candidates = (
                (_numeric(env.get("PUID")), _numeric(env.get("PGID")),
                 f"PUID/PGID on {container.get('name', workload)}"),
                (_numeric(security.get("runAsUser")), _numeric(security.get("runAsGroup")),
                 f"the container's security context in {workload}"),
                (_numeric(pod_security.get("runAsUser")), _numeric(pod_security.get("fsGroup")),
                 f"the pod security context in {workload}"),
                (None, _numeric(pod_security.get("fsGroup")), f"the fsGroup already set on {workload}"),
            )
            for uid, gid, source in candidates:
                if uid is None and gid is None:
                    continue
                return {"uid": uid, "gid": gid if gid is not None else uid,
                        "source": source, "workload": workload, "image": image,
                        "known": True}
            return {"uid": None, "gid": None, "workload": workload, "image": image,
                    "known": False,
                    "source": f"{workload} does not declare a user. Check what {image or 'its image'} "
                              "runs as - mosquitto uses 1883, linuxserver images use PUID"}
    return {"uid": None, "gid": None, "known": False, "workload": "", "image": "",
            "source": "nothing mounts this volume, so its files can be owned by any user"}


def chown_claim(namespace, pvc, uid, gid):
    """Hand an existing claim to a user, for appdata already copied as root."""
    namespace = str(namespace or I.NS)
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", str(pvc or "")):
        raise ValueError("volume name must be lowercase letters, numbers and dashes")
    owner_uid, owner_gid = _ownership({"uid": uid, "gid": gid})
    if owner_uid is None:
        raise ValueError("a user id is required")
    job = NAMES.fitted(f"homestead-chown-{pvc}")
    existing = KUBE.get_optional(f"/apis/batch/v1/namespaces/{namespace}/jobs/{job}", read=I.kget)
    if existing:
        # Only this volume's last chown is replaced, never another volume's.
        if NAMES.label_of(existing.get("metadata") or {}, "app") != pvc:
            raise ValueError(f"The chown Job {job} belongs to another volume. Try again once it has been removed "
                             "(a finished one is removed within 10 minutes).")
        I.ksend("DELETE", f"/apis/batch/v1/namespaces/{namespace}/jobs/{job}"
                        "?propagationPolicy=Background")
        time.sleep(1)
    script = (f"echo '==> step 1/1 ownership :: chown -R {owner_uid}:{owner_gid} /data'\n"
              f"chown -R {owner_uid}:{owner_gid} /data\n"
              "echo '==> done'; ls -ld /data\n")
    body = {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": job, "namespace": namespace,
                     "labels": NAMES.labels("chown", app=pvc)},
        "spec": {"backoffLimit": 1, "ttlSecondsAfterFinished": 600,
                 "template": {"metadata": {"labels": NAMES.labels("chown")},
                              "spec": {"restartPolicy": "Never",
                                       "containers": [{"name": "chown", "image": NAMES.HELPER_IMAGE,
                                                       "command": ["sh", "-c", script], "securityContext": {"runAsUser": 0},
                                                       "volumeMounts": [{"name": "data", "mountPath": "/data"}]}],
                                       "volumes": [{"name": "data",
                                                    "persistentVolumeClaim": {"claimName": pvc}}]}}},
    }
    I.ksend("POST", f"/apis/batch/v1/namespaces/{namespace}/jobs", body)
    I._bust("vol", "stor")
    return {"ok": True, "job": job, "uid": owner_uid, "gid": owner_gid,
            "message": f"Setting ownership of {pvc} to {owner_uid}:{owner_gid}"}


def _folder_name(value, used):
    """A safe directory name inside the appdata volume."""
    base = re.sub(r"[^a-z0-9._-]+", "-", str(value or "").strip("/").split("/")[-1].lower())
    base = base.strip("-.")[:60] or "data"
    name, suffix = base, 2
    while name in used:
        name = f"{base}-{suffix}"
        suffix += 1
    used.add(name)
    return name


def import_volumes(cfg):
    """The claims this import writes into, in the order they were defined.

    Appdata and recordings do not belong on the same volume: one is small and
    wants replicas, the other is large and usually does not. An import may
    therefore land in several claims, and each folder says which one it goes to.
    A volume it makes with no class named goes on the one default class (#1125),
    read once and only when such a volume is asked for; a reused claim keeps
    its own class (prepare_import reads it from the claim).
    """
    rows, seen, default = [], set(), []
    requested = cfg.get("volumes") or []
    copies = [row for row in (cfg.get("mappings") or [])
              if str(row.get("medium") or "").lower() != "memory"
              and (str(row.get("remote_path") or "").strip() or row.get("copy") is False)]
    if not requested and not copies and cfg.get("mappings") is not None:
        # Plenty of containers keep nothing: a webhook relay, a bridge, a
        # snapshot helper. Inventing an appdata claim for one creates storage
        # nobody asked for and a copy job with nothing to copy.
        return []
    if not requested:
        # The original shape: one claim for the whole import.
        requested = [{"name": cfg.get("pvc_name") or f"{cfg.get('name', 'app')}-appdata",
                      "create": not cfg.get("reuse_existing"),
                      "size_gb": cfg.get("size_gb", 10),
                      "storage_class": cfg.get("storage_class"),
                      "access_mode": cfg.get("access_mode")}]
    for item in requested:
        claim = str(item.get("name") or "").strip()
        if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", claim):
            raise ValueError(f"volume name {claim or '(blank)'} must be lowercase letters, "
                             "numbers and dashes")
        if claim in seen:
            raise ValueError(f"volume {claim} is listed twice")
        seen.add(claim)
        create = bool(item.get("create", True))
        size = int(item.get("size_gb") or 10)
        if create and not 1 <= size <= 16384:
            raise ValueError("volume size must be between 1 and 16384 GiB")
        access_mode = str(item.get("access_mode") or "ReadWriteOnce")
        if access_mode not in ("ReadWriteOnce", "ReadWriteMany"):
            raise ValueError("access mode must be ReadWriteOnce or ReadWriteMany")
        storage_class = str(item.get("storage_class") or "").strip()
        if not storage_class and create:
            if not default:
                default.append(STORAGE_CLASSES.read_claim_class("the imported volumes"))
            storage_class = default[0]
        if (storage_class or create) and not re.fullmatch(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?", storage_class):
            raise ValueError("storage class must use lowercase letters, numbers, dots and dashes")
        rows.append({"name": claim, "create": create, "size_gb": size,
                     "storage_class": storage_class, "access_mode": access_mode})
    return rows


def import_mappings(cfg, volumes=None):
    """Every remote directory this import copies, and where it lands.

    An Unraid container usually maps several folders under appdata. They belong
    in one volume per container, each copied into its own subdirectory and
    mounted back at the path the container expects through subPath, rather than
    a volume per mapping.
    """
    rows, used, paths = [], set(), set()
    volumes = import_volumes(cfg) if volumes is None else volumes
    names = [volume["name"] for volume in volumes]
    requested = cfg.get("mappings")
    if requested is None:
        # The original single-folder shape, kept so older clients still work.
        requested = [{"remote_path": cfg.get("remote_path"),
                      "mount_path": cfg.get("mount_path", "/config"), "folder": ""}]
    if not requested:
        return []
    for item in requested:
        remote = str(item.get("remote_path") or "").strip().rstrip("/")
        mount = str(item.get("mount_path") or "").strip().rstrip("/") or "/config"
        if str(item.get("medium") or "").lower() == "memory":
            # A scratch mount has no source: the point of it is that it starts
            # empty and lives in RAM, exactly as tmpfs did on the source host.
            if mount in paths:
                raise ValueError(f"{mount} is mapped twice")
            paths.add(mount)
            size_mb = int(item.get("size_mb") or 1024)
            if not 1 <= size_mb <= 65536:
                raise ValueError("scratch size must be between 1 MiB and 64 GiB")
            rows.append({"remote_path": "", "mount_path": mount, "folder": "", "bytes": 0,
                         "pvc": "", "medium": "memory", "size_mb": size_mb})
            continue
        # Mounted empty: a volume the container gets without anything copied
        # into it - new recordings, say, where the old ones stay behind.
        copy = item.get("copy") is not False
        if copy and not remote.startswith("/"):
            raise ValueError(f"remote path must be absolute, got {remote or '(blank)'}")
        if copy and (any(part in (".", "..") for part in remote.split("/")) or
                     any(ord(char) < 32 for char in remote)):
            raise ValueError("remote path must not contain dot segments or control characters")
        if not mount.startswith("/"):
            raise ValueError(f"container path must be absolute, got {mount}")
        if mount in paths:
            raise ValueError(f"{mount} is mapped twice")
        paths.add(mount)
        single_file = bool(item.get("file"))
        if single_file and not copy:
            # Kubernetes makes a missing subPath a directory, so the app would
            # find a folder where its file was.
            raise ValueError(f"{mount} is a single file on the source. Copy it or leave it out.")
        target = str(item.get("pvc") or "").strip() or names[0]
        folder = str(item.get("folder") or "").strip("/")
        # One host folder at two container paths (/media and /data for an
        # arr app) is one folder: copied once, mounted at both.
        first = next((row for row in rows if copy and row.get("copy") and not row.get("same_as")
                      and row["remote_path"] == remote and row["pvc"] == target), None)
        if first:
            rows.append({**first, "mount_path": mount, "bytes": 0, "exclude": [],
                         "same_as": first["mount_path"]})
            continue
        if folder:
            if not re.fullmatch(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*", folder):
                raise ValueError(f"folder {folder} must be a plain relative path")
            if any(part in (".", "..") for part in folder.split("/")):
                raise ValueError("folder cannot climb out of the volume")
            used.add((target, folder))
        elif sum(1 for row in requested
                 if str(row.get("medium") or "").lower() != "memory"
                 and (str(row.get("pvc") or "").strip() or names[0]) == target) > 1:
            # A volume receiving one folder takes it at its root; several
            # folders sharing a volume each get their own subdirectory.
            folder = _folder_name(remote or mount, {name for claim, name in used if claim == target})
            used.add((target, folder))
        try:
            size = max(0, int(item.get("bytes") or 0))
        except (TypeError, ValueError):
            size = 0
        claim = str(item.get("pvc") or "").strip() or names[0]
        if claim not in names:
            raise ValueError(f"{mount} points at volume {claim}, which this import does not create")
        rows.append({"remote_path": remote, "mount_path": mount, "folder": folder,
                     "bytes": size if copy else 0, "pvc": claim, "medium": "", "size_mb": 0, "copy": copy,
                     "exclude": _excludes(remote, requested, item.get("exclude")) if copy and not single_file else [],
                     **({"file": True} if single_file else {})})
    destinations = [(row["pvc"], row["folder"]) for row in rows
                    if not row.get("medium") and row.get("copy", True) and not row.get("same_as")]
    for index, (claim, folder) in enumerate(destinations):
        if any(claim == other and (not folder or not target or folder == target or
               folder.startswith(target + "/") or target.startswith(folder + "/"))
               for other, target in destinations[index + 1:]):
            raise ValueError("The copy destinations overlap. Choose separate folders.")
    return rows


def _sub_path(mapping):
    """Where in the volume this mount points: its folder, or the file in it."""
    if not mapping.get("file"):
        return mapping["folder"]
    name = mapping["remote_path"].rsplit("/", 1)[-1]
    return f"{mapping['folder']}/{name}" if mapping["folder"] else name


def _excludes(remote, requested, asked):
    """Subfolders of this folder that the copy must leave alone.

    Frigate on Unraid mounts /mnt/user/cctv/Frigate as its config and
    /mnt/user/cctv/Frigate/recordings as its recordings. Copying the first
    without saying otherwise drags the second along - into the wrong volume,
    twice over, terabytes of it. Anything mapped separately is excluded from
    its parent, whether or not that mapping is being copied: the client sends
    the folders it left unticked so those stay behind too.
    """
    nested = set()
    for other in requested:
        child = str(other.get("remote_path") or "").strip().rstrip("/")
        if child.startswith(remote + "/"):
            nested.add(child[len(remote):])
    for item in asked or []:
        relative = "/" + str(item or "").strip().strip("/")
        if relative == "/" or ".." in relative.split("/"):
            continue
        nested.add(relative)
    return sorted(nested)


def _claim_capacity_gb(pvc, ns=None):
    """What an existing claim actually offers, or 0 when it cannot be read."""
    try:
        claim = I.kget(f"/api/v1/namespaces/{ns or I.NS}/persistentvolumeclaims/{pvc}")
    except Exception:
        return 0.0
    quantity = ((claim.get("status", {}) or {}).get("capacity", {}) or {}).get("storage", "")
    try:
        return RESOURCES.quantity(quantity) / 1024 ** 3
    except ValueError:
        return 0.0


def prepare_import(cfg):
    """Build an import without creating claims, jobs, services or workloads.

    cfg: {source, name, image, ports, env, volumes[], mappings[], hardware,
          network_mode, start_after_copy, uid, gid}
    """
    name = cfg["name"]
    if not I.SAFE.match(name):
        raise ValueError("name must be lowercase letters, numbers and dashes")
    # Where the app, its volumes and its copy Job go. The source's password
    # lives beside the source, so a copy elsewhere borrows it (see dispatch).
    ns = cfg.get("namespace") or I.NS
    src = I._source(cfg["source"])
    volumes = import_volumes(cfg)
    mappings = import_mappings(cfg, volumes)  # the same volumes: the classes are read once
    # What the job copies; a mapping mounted empty is only the workload's.
    copied = [row for row in mappings if not row.get("medium") and row.get("copy", True) and not row.get("same_as")]
    if copied:
        SOURCE_SSH.verified(src)
    pvc = volumes[0]["name"] if volumes else ""

    # Each volume is judged on what is going into it, not on the import total:
    # a 500 GiB recordings claim says nothing about whether appdata fits.
    if volumes:
        for volume in volumes:
            needed = sum(row.get("bytes") or 0 for row in mappings if row["pvc"] == volume["name"])
            if not needed:
                continue
            capacity_gb = float(volume["size_gb"])
            if not volume["create"]:
                capacity_gb = _claim_capacity_gb(volume["name"], ns)
                # Longhorn actualSize is physical snapshot allocation, not
                # guest filesystem usage. Free space is unknown here.
            needed_gb = needed / 1024 ** 3
            if capacity_gb and needed_gb > capacity_gb:
                raise ValueError(
                    f"{volume['name']} is too small for the source. The source measures {needed_gb:.1f} GiB "
                    f"and the volume has {capacity_gb:.1f} GiB total logical capacity"
                    + ". Grow the volume or choose a larger size, then import again.")

    for volume in volumes:
        if volume["create"]:
            continue
        existing = KUBE.get_optional(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{volume['name']}", read=I.kget)
        if existing is None:
            raise ValueError(f"existing PVC {volume['name']} was not found")
        modes = (existing.get("spec", {}) or {}).get("accessModes", []) or []
        volume["access_mode"] = modes[0] if modes else volume["access_mode"]
        volume["storage_class"] = (existing.get("spec", {}) or {}).get(
            "storageClassName", volume["storage_class"])
    storage_class = volumes[0]["storage_class"] if volumes else ""
    access_mode = volumes[0]["access_mode"] if volumes else ""

    job = f"homestead-import-{name}"
    password = I.source_secret(src["name"], src) if ns == I.NS else f"{job}-source"

    # Every interpolated value arrives from the UI, so all of it is quoted.
    # Each step announces itself on its own line before rsync's own progress,
    # which is what lets the UI say "2 of 5" instead of replaying 0-100% per
    # folder with nothing to say which folder it is on.
    steps = ["set -e",
             "apk add --no-cache rsync openssh-client sshpass >/dev/null 2>&1"]
    if copied:
        steps.append(SOURCE_SSH.setup(src))
    source_check = SOURCE_SSH.source_check(src, cfg) if copied else ""
    if source_check:
        steps.append(source_check)
    # rsync fails per folder, halfway through, after the volume exists. Asking
    # the source about all of them first turns that into one clear refusal.
    sources = [mapping["remote_path"] for mapping in copied]
    if sources:
        remote_check = "; ".join(f"[ -e {shlex.quote(source)} ] || echo {shlex.quote(source)}"
                                 for source in sources)
        steps.append("echo '==> checking the source folders exist'")
        steps.append("missing=$(" + I._ssh_script(src, remote_check) + ")")
        steps.append('if [ -n "$missing" ]; then echo "==> missing $missing"; exit 4; fi')
        # A folder copied as a file, or a file as a folder, fails halfway
        # through, after the volumes exist: check each is what was read.
        kind_check = "; ".join(f"[ {'-f' if mapping.get('file') else '-d'} {shlex.quote(mapping['remote_path'])} ] "
                               f"|| echo {shlex.quote(mapping['remote_path'])}" for mapping in copied)
        steps.append("changed=$(" + I._ssh_script(src, kind_check) + ")")
        steps.append('if [ -n "$changed" ]; then echo "==> error: A source is not the folder or file the import '
                     'expected: $changed. Read the container again."; exit 4; fi')
    total = len(copied)
    # Measured up front, the copy can report bytes rather than folder counts.
    copied_rows = copied
    measured = sum(mapping.get("bytes") or 0 for mapping in copied_rows)
    if measured and copied_rows and all(mapping.get("bytes") for mapping in copied_rows):
        steps.append("echo " + shlex.quote(f"==> total {total} folders {measured}B"))
    mount_of = {volume["name"]: (f"/mnt/{volume['name']}" if len(volumes) > 1 else "/appdata")
                for volume in volumes}
    if copied:
        steps.append(COPY_CHECKS.SHELL)
        # Check every destination before the first write. Client measurements
        # are estimates only; existing files/snapshots are not free capacity.
        for mapping in copied:
            base = mount_of[mapping["pvc"]]
            target = base + ("/" + mapping["folder"] if mapping["folder"] else "")
            steps.append(f"copy_destination {shlex.quote(target)} {shlex.quote(base)}")
        for claim in sorted({mapping["pvc"] for mapping in copied}):
            rows = [mapping for mapping in copied if mapping["pvc"] == claim]
            needed = str((sum(row["bytes"] for row in rows) + 1023) // 1024) if all(row["bytes"] for row in rows) else ""
            steps.append(f"copy_space {shlex.quote(mount_of[claim])} {shlex.quote(needed)}")
    for index, mapping in enumerate(copied, start=1):
        base = mount_of[mapping["pvc"]]
        target = (base + "/" + mapping["folder"]) if mapping["folder"] else base
        host = f"[{src['host']}]" if ":" in src["host"] else src["host"]
        # A folder's contents go into the target folder; a single file goes in
        # as itself, so the app is given the file it had.
        spec = shlex.quote(f"{src['user']}@{host}:{mapping['remote_path']}{'' if mapping.get('file') else '/'}")
        label = mapping["folder"] or (mapping["pvc"] if len(volumes) > 1 else "appdata")
        steps.append(f"mkdir -p {shlex.quote(target)}")
        weight = f" ({mapping['bytes']}B)" if mapping.get("bytes") else ""
        steps.append("echo " + shlex.quote(
            f"==> step {index}/{total} {label}{weight} :: {src['host']}:{mapping['remote_path']}"
            f" -> {mapping['mount_path']}"))
        # Said out loud, so a copy that comes back smaller than the folder looks
        # is explained by the log rather than by a support question.
        if mapping.get("exclude"):
            steps.append("echo " + shlex.quote(
                "    leaving out " + ", ".join(mapping["exclude"]) + " (mapped separately)"))
        steps.append(
            # Ownership and permissions are preserved by number, so the app
            # finds its appdata exactly as it was on the source. Dropping them
            # made every file root-owned, which is why an imported container
            # could not write to data a fresh deployment would have created
            # itself.
            "sshpass -e rsync -aH --protect-args --numeric-ids --info=progress2 "
            + "-e " + shlex.quote(SOURCE_SSH.transport(src)) + " "
            # A leading slash anchors the pattern to the folder being copied,
            # so /recordings means that one and not every directory so named.
            + "".join(f"--exclude={shlex.quote(pattern + '/')} "
                      for pattern in mapping.get("exclude") or [])
            + f"{spec} {shlex.quote(target + '/')}")
        steps.append("echo " + shlex.quote(f"==> step {index}/{total} {label} complete"))
        if source_check:
            steps.append(source_check)
    # Only when asked: the copy already keeps whatever the source had.
    owner_uid, owner_gid = _ownership(cfg)
    if owner_uid is not None:
        steps.append("echo " + shlex.quote(f"==> owner {owner_uid}:{owner_gid}"))
        for mount in sorted(set(mount_of.values())):
            steps.append(f"chown -R {owner_uid}:{owner_gid} {shlex.quote(mount)}")
    steps.append("sync; du -sh " + " ".join(
        shlex.quote(mount) for mount in sorted(set(mount_of.values()))))
    steps.append("echo '==> done'")
    script = "\n".join(steps) + "\n"

    body = {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": job, "namespace": ns,
                     "labels": NAMES.labels("import", app=name),
                     # What this import made, so cleaning it up later does not
                     # have to guess - and cannot offer to delete a volume it
                     # merely borrowed.
                     "annotations": {"homestead.io/import-workload": name if cfg.get("create_workload", True) else "",
                                     "homestead.io/import-volume": pvc,
                                     "homestead.io/import-volume-created":
                                         "true" if volumes and volumes[0]["create"] else "false",
                                     "homestead.io/import-volumes-created":
                                         ",".join(v["name"] for v in volumes if v["create"]),
                                     "homestead.io/import-volumes":
                                         ",".join(v["name"] for v in volumes)}},
        # Retain the result until deliberate cleanup: a later start review
        # must distinguish a completed copy from a failed or missing Job.
        "spec": {"backoffLimit": 0,
                 "template": {"metadata": {"labels": NAMES.labels("import")},
                              "spec": {"restartPolicy": "Never", "automountServiceAccountToken": False,
                                       "containers": [{
                                           "name": "copy", "image": NAMES.HELPER_IMAGE, "securityContext": {"runAsUser": 0},
                                           "resources": {"requests": {"cpu": "100m", "memory": "128Mi"},
                                                         "limits": {"memory": "512Mi"}},
                                           "command": ["sh", "-c", script],
                                           "env": [{"name": "SSHPASS", "valueFrom": {"secretKeyRef": {
                                               "name": password, "key": "password"}}}],
                                           "volumeMounts": [
                                               {"name": f"vol{index}", "mountPath": mount_of[volume["name"]]}
                                               for index, volume in enumerate(volumes)],
                                       }],
                                       "volumes": [
                                           {"name": f"vol{index}",
                                            "persistentVolumeClaim": {"claimName": volume["name"]}}
                                           for index, volume in enumerate(volumes)]}}},
    }
    # A container with nothing to copy needs no copy job; the workload below
    # is the whole import.
    dep = svc = None
    created = None
    if cfg.get("create_workload", True):
        dcfg = {
            "name": name, "namespace": ns, "image": cfg["image"],
            # An application must never write into a claim while rsync is
            # importing it. Starting later goes through a fresh start review.
            "replicas": 0 if copied or cfg.get("start_after_copy", True) else 1,
            "cpu": cfg.get("cpu", "50m"), "memory": cfg.get("memory", "256Mi"),
            "memory_limit": cfg.get("memory_limit", ""),
            "ports": cfg.get("ports") or [], "env": cfg.get("env") or {},
            "volumes": [
                {"path": mapping["mount_path"], "type": "emptyDir", "medium": "memory",
                 "size_limit": f"{mapping['size_mb']}Mi"}
                if mapping.get("medium") else
                {"path": mapping["mount_path"], "source": mapping["pvc"], "type": "pvc",
                 "sub_path": _sub_path(mapping)}
                for mapping in mappings],
            "fs_group": owner_gid,
            "gpu": bool(cfg.get("gpu")),
            "hardware": cfg.get("hardware") or [], "icon": cfg.get("icon", ""),
            "icon_source": cfg.get("icon_source", cfg.get("icon", "")),
            "network_mode": cfg.get("network_mode", "loadbalancer"),
            "vip_mode": cfg.get("vip_mode", "shared"), "lb_ip": cfg.get("lb_ip", ""),
            "privileged": bool(cfg.get("privileged")), "cap_add": cfg.get("cap_add") or [],
            "tun": bool(cfg.get("tun")),
            **_run_settings(cfg),
        }
        dep, svc = I.build_deployment(dcfg)
        if copied:
            dep.setdefault("metadata", {}).setdefault("annotations", {})["homestead.io/import-job"] = job
        created = name
    result = {"ok": True, "job": job if copied else "", "pvc": pvc, "deployment": created,
            "mappings": mappings, "volumes": volumes,
            "storage_class": storage_class, "access_mode": access_mode,
            "note": "Workload created stopped. After copying, review capacity again before starting."
                    if copied or cfg.get("start_after_copy", True) else ""}
    return {"job": body if copied else None, "deployment": dep, "service": svc,
            "volumes": volumes, "result": result, "namespace": ns,
            # Copied beside the Job for as long as the copy runs: it never
            # outlives the Job, and is removed once the copy has finished.
            "source_secret": {"namespace": I.NS, "name": I.source_secret(src["name"], src), "copy": password}
                             if copied and ns != I.NS else None}


def commit_import(prepared):
    """Commit a reviewed import; never replace an existing Job or Deployment.

    Partial resources are deliberately retained on failure, especially PVCs.
    The stopped workload is created before a copy can start writing data.
    """
    prepared = copy.deepcopy(prepared)
    ns = prepared.get("namespace") or I.NS
    for volume in prepared["volumes"]:
        if volume["create"]:
            I.create_pvc(ns, volume["name"], volume["size_gb"], volume["storage_class"],
                       volume["access_mode"])
    if prepared["deployment"]:
        created = I.ksend("POST", f"/apis/apps/v1/namespaces/{ns}/deployments", prepared["deployment"])
        uid = (created.get("metadata") or {}).get("uid")
        if prepared["job"] and not uid:
            raise ValueError("The new app could not be confirmed, so the copy was not started. Keep its volumes and check the app before trying again.")
        if prepared["job"] and uid:
            prepared["job"]["metadata"]["ownerReferences"] = [{"apiVersion": "apps/v1", "kind": "Deployment",
                "name": created["metadata"]["name"], "uid": uid}]
    if prepared["service"]:
        I.ksend("POST", f"/api/v1/namespaces/{ns}/services", prepared["service"])
    if prepared["job"]:
        I.ksend("POST", f"/apis/batch/v1/namespaces/{ns}/jobs", prepared["job"])
    I._bust("wl", "ov", "flow")
    return prepared["result"]


def import_container(cfg):
    """Internal compatibility wrapper; HTTP imports must use signed admission."""
    return commit_import(prepare_import(cfg))


def import_inventory(prepared, read):
    """Fail closed on collisions and active writers; return identities to sign."""
    ns = prepared.get("namespace") or I.NS
    def identified(path):
        obj = read(path)
        if not isinstance(obj, dict) or not (obj.get("metadata") or {}).get("uid"):
            raise ValueError("The import information is incomplete. Refresh before importing.")
        return obj

    def optional(path):
        return KUBE.get_optional(path, read=identified)

    for kind, resource in (("deployment", "deployments"), ("service", "services"), ("job", "jobs")):
        obj = prepared[kind]
        if obj:
            prefix = "/apis/apps/v1" if kind == "deployment" else "/apis/batch/v1" if kind == "job" else "/api/v1"
            name = obj["metadata"]["name"]
            if optional(f"{prefix}/namespaces/{ns}/{resource}/{name}") is not None:
                raise ValueError(f"{kind} {name} already exists. Review or clean up that import first. It is not replaced.")
    claims = {}
    for volume in prepared["volumes"]:
        name = volume["name"]
        obj = optional(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{name}")
        if volume["create"]:
            if obj is not None:
                raise ValueError(f"PVC {name} already exists. Explicitly select an existing volume or choose a new name.")
            claims[name] = None
        else:
            if obj is None:
                raise ValueError(f"existing PVC {name} was not found")
            if obj["metadata"].get("deletionTimestamp") or (obj.get("status") or {}).get("phase") != "Bound":
                raise ValueError(f"existing PVC {name} must be Bound and not deleting before import")
            if (obj.get("spec") or {}).get("volumeMode", "Filesystem") != "Filesystem":
                raise ValueError(f"PVC {name} is not a filesystem volume")
            claims[name] = {"uid": obj["metadata"]["uid"], "spec": obj.get("spec")}
    pods = read("/api/v1/pods")
    if not isinstance(pods.get("items"), list) or (pods.get("metadata") or {}).get("continue"):
        raise ValueError("The pod list is incomplete, so what uses the volume cannot be checked")
    if prepared["job"]:
        for pod in pods["items"]:
            if (pod.get("metadata") or {}).get("namespace") != ns or (pod.get("status") or {}).get("phase") in ("Succeeded", "Failed"):
                continue
            mounted = {(row.get("persistentVolumeClaim") or {}).get("claimName") for row in (pod.get("spec") or {}).get("volumes") or []}
            conflicts = mounted & claims.keys()
            if conflicts:
                raise ValueError("Stop volume consumers before importing: " + ", ".join(sorted(conflicts)) +
                                 f" is mounted by {pod['metadata'].get('name', '?')}. RWX does not make concurrent data replacement safe.")
    return {"claims": claims}, pods["items"]


STEP = re.compile(r"==> step (\d+)/(\d+) (\S+)(?: \((\d+)B\))?\s*(.*)$")
TOTAL = re.compile(r"==> total (\d+) folders (\d+)B")
# What went wrong, in the words the log used, so the UI need not say "failed".
TROUBLE = (
    ("No such file or directory", "a source folder does not exist on the host"),
    ("No space left on device", "ran out of space on the volume"),
    ("Permission denied", "the source refused the credentials"),
    ("Host key verification failed", "the source host key was rejected"),
    ("Connection refused", "the source host refused the connection"),
    ("Connection timed out", "the source host did not answer"),
    ("No route to host", "the source host was unreachable"),
    ("failed to resolve", "the source host name could not be resolved"),
)
# rsync --info=progress2 redraws one line with \r: "  1,234,567  57%  11.83MB/s  0:00:04"
RSYNC = re.compile(r"([\d,]+)\s+(\d+)%\s+(\S+)\s+(\d+:\d\d:\d\d)")


def import_progress(log):
    """Read the copy job's output as one overall position, not a replayed bar.

    rsync restarts its percentage for every folder it copies, which is why the
    log looks like 0-100% several times over. Each folder is announced first,
    so the step counter carries the real progress and rsync's percentage only
    fills in the step that is running.
    """
    step, total, label, detail, percent, rate = 0, 0, "", "", 0, ""
    done_steps = 0
    sizes, done_bytes, total_bytes = {}, 0, 0
    error, error_detail = "", ""
    for line in str(log or "").replace("\r", "\n").splitlines():
        line = line.strip()
        header = TOTAL.match(line)
        if header:
            total, total_bytes = int(header.group(1)), int(header.group(2))
            continue
        match = STEP.match(line)
        if match:
            step, total = int(match.group(1)), int(match.group(2))
            label, rest = match.group(3), (match.group(5) or "").strip()
            if match.group(4):
                sizes[step] = int(match.group(4))
            if rest == "complete":
                done_steps, percent, rate = step, 100, ""
                done_bytes = sum(sizes.get(index, 0) for index in range(1, step + 1))
            else:
                detail = rest[2:].strip() if rest.startswith("::") else rest
                percent, rate = 0, ""
            continue
        if line.startswith("==> missing "):
            error = "a source folder does not exist on the host"
            error_detail = line[len("==> missing "):][:220]
            continue
        if line.startswith("==> error: "):
            error = "copy preflight failed"
            error_detail = line[len("==> error: "):][:220]
            continue
        # rsync's own per-file errors share words with SSH's: a file the
        # sign-in may not read is not a refused sign-in.
        if line.startswith("rsync:") and "permission denied" in line.lower():
            error, error_detail = "some files on the source could not be read", line[:220]
            continue
        for needle, explanation in TROUBLE:
            if needle.lower() in line.lower():
                error, error_detail = explanation, line[:220]
                break
        if not error and line.startswith("rsync error:"):
            error, error_detail = "the copy failed", line[:220]
        moved = RSYNC.search(line)
        if moved:
            percent, rate = int(moved.group(2)), moved.group(3)
        elif line.startswith("==> done"):
            step = total = max(total, step)
            done_steps, percent = total, 100
    if not total:
        # A copy can fail before it announces a step - a source that is not
        # there, a host that will not answer - and that reason still matters.
        return {"error": error, "error_detail": error_detail, "percent": 0} if error else {}
    running = percent / 100 if done_steps < step else 0
    measured = total_bytes > 0
    if measured:
        # Folders differ wildly in size, so count bytes when the import knows
        # them: four folders are not four equal quarters of the copy.
        overall = (done_bytes + sizes.get(step, 0) * running) / total_bytes * 100
    else:
        overall = (done_steps + running) / total * 100
    return {"step": step, "steps": total, "folder": label, "detail": detail,
            "step_percent": percent, "percent": round(min(100.0, max(0.0, overall)), 1),
            "rate": rate, "weighted": measured, "total_bytes": total_bytes,
            "error": error, "error_detail": error_detail}


def _job_ns(ns):
    """The namespace an import job was named in: its own, or the default."""
    ns = str(ns or I.NS)
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", ns):
        raise ValueError("unknown namespace")
    return ns


def import_cleanup_plan(name, ns=None):
    """What an import job left behind, read from the job itself."""
    if not re.fullmatch(r"homestead-import-[a-z0-9][a-z0-9-]{0,60}", str(name or "")):
        raise ValueError("unknown import job")
    ns = _job_ns(ns)
    # Only a 404 is "not there". A read that failed says nothing about the Job or the app, so it
    # fails the plan: a plan that leaves out the app it would delete is a wrong review.
    job = KUBE.get_optional(f"/apis/batch/v1/namespaces/{ns}/jobs/{name}", read=I.kget)
    if job is None:
        if IMPORT_JOB.journalled(ns, name, {}, OPS):
            return IMPORT_JOB.cleanup_plan(ns, name, {}, I.kget, OPS)
        return {"job": name, "workload": "", "volume": "", "volume_created": False,
                "volumes": [], "namespace": ns, "known": False}
    if IMPORT_JOB.journalled(ns, name, job, OPS):
        return IMPORT_JOB.cleanup_plan(ns, name, job, I.kget, OPS)
    meta = job.get("metadata", {}) or {}
    annotations = meta.get("annotations", {}) or {}
    app = NAMES.label_of(meta, "app")
    workload = annotations.get("homestead.io/import-workload", app)
    volume = annotations.get("homestead.io/import-volume", "")
    created = str(annotations.get("homestead.io/import-volume-created", "")).lower() == "true"
    exists = bool(workload) and KUBE.get_optional(
        f"/apis/apps/v1/namespaces/{ns}/deployments/{workload}", read=I.kget) is not None
    return {"job": name, "namespace": ns, "workload": workload if exists else "",
            "volume": volume, "volume_created": created,
            # An import can fill several volumes - appdata on one, recordings on
            # another - and cleaning it up has to offer all of them, not just the
            # first one it happened to record.
            "volumes": _plan_volumes(annotations, volume, created),
            # An import that predates this annotation says so rather than
            # implying the volume is safe to delete.
            "known": bool(annotations)}


def _names(annotations, key):
    return [part.strip() for part in str(annotations.get(key, "") or "").split(",") if part.strip()]


def _plan_volumes(annotations, volume, created):
    """Every claim this import used, and whether it is this import's to delete."""
    made = set(_names(annotations, "homestead.io/import-volumes-created"))
    used = _names(annotations, "homestead.io/import-volumes") or sorted(made)
    if not used and volume:
        # An import from before either list, which recorded one claim only.
        return [{"name": volume, "created": created}]
    return [{"name": claim, "created": claim in made} for claim in used]


class JobGoneButLeft(ValueError):
    """The Job is deleted, and what goes with it could not all be: .items is each piece
    as (kind, words), kind "copy_pod", "source_password" or "pre_pull". A caller with more
    to remove after the Job goes on with it and says all of it."""

    def __init__(self, message, items):
        super().__init__(message)
        self.items = list(items)

    @property
    def left(self):
        return [words for _kind, words in self.items]

    @property
    def copy_pod_left(self):
        return any(kind == "copy_pod" for kind, _words in self.items)


def delete_import(name, ns=None, uid="", volumes=(), before_job=None):
    """Remove an import Job, cancelling the copy if it is still running. uid: only
    that Job, from a cancel run again, which must not take a new import of the name.

    A failed import leaves its Job behind, and while that Job exists it still
    references the appdata claim - which used to leave both the import and the
    volume it was filling unremovable from the UI.

    before_job: what the caller removes with the Job (the app, its Services, its
    volumes), run after everything is read and before the Job is deleted. It
    raises when something is left, and then the Job stays: it holds the record
    that lets the next try find what is left.
    """
    if not re.fullmatch(r"homestead-import-[a-z0-9][a-z0-9-]{0,60}", str(name or "")):
        raise ValueError("unknown import job")
    ns = _job_ns(ns)
    # Preserve successful completion before removing its proof. Failed copies
    # deliberately leave the workload interlocked, never silently startable.
    try:
        job = KUBE.get_optional(f"/apis/batch/v1/namespaces/{ns}/jobs/{name}", read=I.kget) or {}
    except ValueError:
        job = {}  # legacy client reports a missing Job this way
    if IMPORT_JOB.journalled(ns, name, job, OPS):
        if IMPORT_JOB.cleanup_plan(ns, name, job, I.kget, OPS)["removable"]:
            result = IMPORT_JOB.remove_failed(ns, name, job, I.kget, I.ksend, OPS, volumes)
            I._bust("wl", "ov")
            return result
        return IMPORT_JOB.remove_completed_job(ns, name, job, I.kget, I.ksend, OPS)
    # Everything the removal needs to know is read before the first delete: a read that fails
    # then stops it with the Job and its record still there to review again, and not halfway.
    pods = _job_pods_listed(name, ns)
    app = re.sub(r"^homestead-import-", "", name)
    pulls = [f"{prefix}{app}" for prefix in IMAGES.PREPULL_NAMES]
    stopped_pulls = [pull for pull in pulls if _daemonset_exists(pull)]
    if before_job:
        before_job()
    complete = any(c.get("type") == "Complete" and c.get("status") == "True"
                   for c in (job.get("status") or {}).get("conditions") or [])
    for owner in (job.get("metadata") or {}).get("ownerReferences") or []:
        if not complete or owner.get("kind") != "Deployment":
            continue
        path = f"/apis/apps/v1/namespaces/{ns}/deployments/{owner['name']}"
        dep = KUBE.get_optional(path, read=I.kget)
        if dep is None:
            continue
        if dep["metadata"].get("uid") != owner.get("uid"):
            raise ValueError("The imported app changed. Review the cleanup again.")
        annotations = dep["metadata"].get("annotations") or {}
        if annotations.get("homestead.io/import-job") == name:
            annotations.pop("homestead.io/import-job")
            annotations["homestead.io/import-completed-job"] = job["metadata"]["uid"]
            dep["metadata"]["annotations"] = annotations
            I.ksend("PUT", path, dep)  # resourceVersion protects concurrent edits
    if uid:
        RERUN._delete_same(f"/apis/batch/v1/namespaces/{ns}/jobs/{name}?propagationPolicy=Background", uid, I.ksend)
    else:
        KUBE.delete_if_present(f"/apis/batch/v1/namespaces/{ns}/jobs/{name}?propagationPolicy=Background",
                               send=I.ksend)
    # The Job is gone from here on: the import no longer shows on the page, so a step that fails now
    # is said by name, with what the person can do, and the others are still tried.
    left, stopped = [], []
    try:
        stopped = _stop_job_pods(name, ns=ns, pods=pods)
    except Exception:
        left.append(("copy_pod", "its copy pod (Kubernetes removes it with the Job; if it is still running, delete the pod "
                    f"{', '.join(p['metadata']['name'] for p in pods) or name} in Kubernetes)"))
    try:
        _drop_source_copy(name, ns)
    except Exception:
        left.append(("source_password", f"the borrowed source password {name}-source in {ns} (delete that Secret in Kubernetes)"))
    for pull in stopped_pulls:
        try:
            IMAGES.stop_prepull(pull)
        except Exception:
            left.append(("pre_pull", f"the image pre-pull {pull} (stop it from the image cache page)"))
    I._bust("wl", "ov")
    if left:
        raise JobGoneButLeft(f"Import {name} was removed, but not everything with it. Still there: "
                             + "; ".join(words for _kind, words in left) + ".", left)
    return {"ok": True, "name": name, "pods_removed": stopped,
            "prepulls_removed": stopped_pulls,
            "message": f"Import {name} removed"}


def _daemonset_exists(name):
    """Whether it is there: a 404 is no, any other failed read raises."""
    found = KUBE.get_optional(f"/apis/apps/v1/namespaces/{I.NS}/daemonsets/{name}", read=I.kget)
    return bool(((found or {}).get("metadata", {}) or {}).get("name"))


def _job_pods_listed(job, ns):
    """The pods of an import's copy Job. A namespace that is gone has none (404); a list
    that cannot be read otherwise raises."""
    listed = KUBE.get_optional(f"/api/v1/namespaces/{ns}/pods?labelSelector=job-name%3D{job}", read=I.kget)
    return (listed or {}).get("items", [])


def wait_for_pods_gone(namespace, selector, seconds=20):
    """Wait for pods matching a selector to disappear, and say whether they did.
    A list that cannot be read has not shown they are gone: it is asked again
    until the time is up, and then the answer is False."""
    deadline = time.time() + max(0, seconds)
    while True:
        try:
            pods = I.kget(f"/api/v1/namespaces/{namespace}/pods"
                        f"?labelSelector={urllib.parse.quote(selector)}").get("items", [])
        except Exception:
            pods = None
        if pods == []:
            return True
        if time.time() >= deadline:
            return False
        time.sleep(1)


def _stop_job_pods(job, seconds=20, ns=None, pods=None):
    """Kill the copy pod now, and wait for it to actually be gone.

    Deleting the Job in the background hands the pod to the garbage collector
    and returns at once, so an rsync that was running kept running - holding
    the claims open, which left any volume deleted alongside it stuck
    Terminating behind the pvc-protection finaliser. Cancelling a copy means
    cancelling it, so the pod goes first and the claims are free afterwards.
    """
    removed, ns = [], ns or I.NS
    if pods is None:
        pods = _job_pods_listed(job, ns)     # one that cannot be read raises: it is not "no pods"
    for pod in pods:
        pod_name = pod["metadata"]["name"]
        try:
            I.ksend("DELETE", f"/api/v1/namespaces/{ns}/pods/{pod_name}?gracePeriodSeconds=0")
            removed.append(pod_name)
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
    deadline = time.time() + max(0, seconds)
    gone = not removed
    while not gone and time.time() < deadline:
        try:
            left = _job_pods_listed(job, ns)
        except Exception:
            left = None          # not known: asked again until the time is up
        if left == []:
            gone = True
            break
        time.sleep(1)
    if not gone:
        # Not shown gone in time: the copy may still hold the claims, so this is a pod left, as when the stop fails.
        raise TimeoutError(f"the copy pod {', '.join(removed)} had not stopped after {seconds} s")
    return removed


def _drop_source_copy(job, ns):
    """The source password borrowed for a copy in another namespace, once the
    copy no longer needs it. Only ever the copy: the original stays."""
    if ns == I.NS:
        return
    KUBE.delete_if_present(f"/api/v1/namespaces/{ns}/secrets/{job}-source", send=I.ksend)


def _drop_finished_copies():
    """Each finished copy in another namespace gives back the source password
    it borrowed. The leader's, once a minute (tick): reading the imports does
    not (#622)."""
    for job in NAMES.find("/apis/batch/v1/jobs", "task"):
        meta, status = job["metadata"], job.get("status", {})
        ns = meta.get("namespace") or I.NS
        if NAMES.label_of(meta, "task") not in ("import", "chown") or ns == I.NS or status.get("active") \
                or not (status.get("succeeded") or status.get("failed")):
            continue
        try:
            _drop_source_copy(meta["name"], ns)
        except Exception as error:
            print(f"import {ns}/{meta['name']}: its source password was not removed: {str(error)[:160]}", flush=True)


def _job_pod(job, ns=None):
    try:
        pods = I.kget(f"/api/v1/namespaces/{ns or I.NS}/pods?labelSelector=job-name%3D{job}").get("items", [])
    except Exception:
        return ""
    pods.sort(key=lambda pod: pod["metadata"].get("creationTimestamp", ""), reverse=True)
    return pods[0]["metadata"]["name"] if pods else ""


def import_status(role="admin"):
    """Recent imports, a failed one's log line as role reads logs
    (homestead_log_view). Jobs that cannot be read raise: the page says it
    could not read them, never that there were none."""
    # Every namespace: an import can be put in any of them.
    jobs = [job for job in
            KUBE.items(f"/apis/batch/v1/jobs?labelSelector={urllib.parse.quote(NAMES.key('task'))}", read=I.kget)
            if NAMES.label_of(job["metadata"], "task") in ("import", "chown")]
    out = []
    for j in jobs:
        st = j.get("status", {})
        ns = j["metadata"].get("namespace") or I.NS
        state = ("running" if st.get("active") else "done" if st.get("succeeded")
                 else "failed" if st.get("failed") else "pending")
        row = {
            "name": j["metadata"]["name"], "namespace": ns,
            "kind": NAMES.label_of(j["metadata"], "task", "import"),
            "app": NAMES.label_of(j["metadata"], "app"),
            "active": st.get("active", 0), "succeeded": st.get("succeeded", 0),
            "failed": st.get("failed", 0),
            "start": st.get("startTime", ""), "end": st.get("completionTime", ""),
            "state": state,
        }
        if state in ("running", "failed"):
            pod = _job_pod(j["metadata"]["name"], ns)
            if pod:
                try:
                    log = LOG_VIEW.for_role(role, I._pod_logs(pod, ns))
                    row.update(import_progress(log) or {})
                    if state == "failed" and not row.get("error"):
                        tail = [line for line in str(log or "").splitlines() if line.strip()]
                        row["error_detail"] = tail[-1][:220] if tail else ""
                        row["error"] = "the copy failed"
                except Exception:
                    pass
        elif state == "done":
            row["percent"] = 100
        out.append(row)
    return sorted(out, key=lambda x: x["start"], reverse=True)


import homestead_imports as I  # noqa: E402  (imports at the bottom: homestead_imports imports this module)
import homestead_image_cache as IMAGES  # noqa: E402
