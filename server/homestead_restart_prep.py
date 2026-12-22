"""One reviewed volume at a time. Longhorn owns hashing, Homestead never reboots or deletes here."""
import hashlib
import json
import re
import secrets
import time
import urllib.parse

import homestead_operations as OPS
import homestead_storage_guard as GUARD

KIND = "restart-prep"
API = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system"
GIB = 1024 ** 3
TIMEOUT = 24 * 3600
OWNER = "homestead.io/restart-preparation"
EXCLUDED = "recurring-job-group.longhorn.io/no-scheduled-snapshots"
CHANGED = "Storage changed. Review the volume again before preparing it."
# In a reviewed cluster upgrade (move_id), the upgrade is reviewed again and hosts stay online.
REBUILT = "A copy of this volume was rebuilt during the check. "
UNHEALTHY = "Waiting for the volume to be healthy again. Longhorn keeps checking. "
NAME = re.compile(r"[a-z0-9][a-z0-9.-]{0,252}")
LABELLED_NAME = 40


def _items(read, kind):
    data = read(f"{API}/{kind}")
    if not isinstance(data.get("items"), list) or data.get("metadata", {}).get("continue"):
        raise ValueError("The storage inventory is incomplete. Refresh and try again.")
    return data["items"]


def _v1_setting(value):
    """Longhorn settings may be plain strings or per-engine JSON."""
    if not isinstance(value, str) or not value.lstrip().startswith("{"):
        return value
    try:
        return json.loads(value).get("v1")
    except ValueError:
        return None


def _require_integrity(sp, default):
    # Longhorn ignores on-demand hashing entirely under the disabled policy.
    policy = sp.get("snapshotDataIntegrity") or "ignored"
    if policy == "ignored":
        policy = _v1_setting(default)
    if policy == "disabled":
        raise ValueError("Snapshot integrity checks are off. Longhorn cannot prepare this volume.")
    if policy not in ("fast-check", "enabled"):
        raise ValueError("Could not verify the snapshot integrity setting. Check Longhorn before preparing this volume.")


def _spec(obj):
    return obj.get("spec") or {}


def _status(obj):
    return obj.get("status") or {}


def _identity(obj):
    m = obj["metadata"]
    if not m.get("uid") or m.get("deletionTimestamp"):
        raise ValueError(CHANGED)
    return m["name"], m["uid"]


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _disk_margin(disks, replica, floor):
    disk = disks.get((replica["nodeID"], replica.get("diskID"))) or {}
    available, maximum = int(disk.get("storageAvailable", -1)), int(disk.get("storageMaximum", 0))
    conditions = {x["type"]: x["status"] for x in disk.get("conditions") or []}
    if not maximum or conditions.get("Ready") != "True" or not 0 <= floor <= 100:
        raise ValueError("Check disk health and free space before preparing this volume.")
    return available - (maximum * floor + 99) // 100


def _inspect(row, v, replicas, engines, snapshots, disks, settings):
    sp, st = _spec(v), _status(v)
    uid = _identity(v)[1]
    if (v["metadata"].get("labels") or {}).get(EXCLUDED) == "enabled":
        raise ValueError("Excluded by the volume’s snapshot policy.")
    fast = _v1_setting(settings.get("fast-replica-rebuild-enabled"))
    if sp.get("dataEngine") != "v1" or (fast is not True and fast != "true"):
        raise ValueError("Fast rebuilding for Longhorn V1 is unavailable.")
    _require_integrity(sp, settings.get("snapshot-data-integrity"))
    count = int(sp.get("numberOfReplicas") or 0)
    if count < 2:
        raise ValueError("Only one copy. A snapshot cannot provide a second copy.")
    if st.get("state") != "attached" or st.get("robustness") != "healthy":
        raise ValueError("Wait for the volume to be attached and healthy.")
    if len(engines) != 1:
        raise ValueError("Wait for one active storage engine.")
    eng = engines[0]
    e = _status(eng)
    modes = e.get("replicaModeMap") or {}
    if (len(modes) != count or set(modes.values()) != {"RW"}
            or set(modes) != {r["metadata"]["name"] for r in replicas}
            or len({_spec(r).get("nodeID") for r in replicas}) != count
            or any(_status(r).get("currentState") != "running" or _spec(r).get("failedAt")
                   or not _spec(r).get("healthyAt") or not _spec(r).get("nodeID") for r in replicas)):
        raise ValueError("Wait for all copies to accept writes on separate hosts.")
    if (e.get("isExpanding") or e.get("snapshotsError") or sp.get("migrationNodeID")
            or any(p.get("isPurging") for p in (e.get("purgeStatus") or {}).values())
            or any(p.get("isRebuilding") for p in (e.get("rebuildStatus") or {}).values())):
        raise ValueError("Wait for storage changes to finish.")
    margin = min(_disk_margin(disks, _spec(r), int(settings.get("storage-minimal-available-percentage", -1)))
                 for r in replicas)
    if margin <= 0:
        raise ValueError("Free space is below the disk reserve.")
    tree = e.get("snapshots") or {}
    head = int(tree["volume-head"]["size"])
    if head < 0:
        raise ValueError(CHANGED)
    current = {name: snap for name, snap in tree.items() if name != "volume-head" and not snap.get("removed")}
    active, saved, missing, internal = [], [], [], 0
    for snap in snapshots:
        meta, status = snap["metadata"], _status(snap)
        name = meta["name"]
        if meta.get("deletionTimestamp"):
            raise ValueError("Wait for snapshot removal to finish.")
        if status.get("markRemoved") and name not in current:
            continue
        if name not in current or status.get("markRemoved") or status.get("error"):
            raise ValueError("Wait for the snapshot list to settle.")
        entry = current.pop(name)
        size = int(entry["size"])
        if size < 0:
            raise ValueError(CHANGED)
        if not status.get("userCreated"):
            internal += size
            continue
        if not status.get("readyToUse") or not entry.get("usercreated"):
            raise ValueError("Wait for the snapshot to become available.")
        hashed = bool(status.get("checksum") and status.get("checksumCalculatedAt"))
        active.append((_identity(snap), size, hashed))
        if not hashed:
            missing.append(size)
        if (meta.get("annotations") or {}).get(OWNER) == uid:
            saved.append(name)
    if current:
        raise ValueError("Longhorn is updating the snapshot list. Check again shortly.")
    requested = sp.get("snapshotHashingRequestedAt") or ""
    complete = st.get("lastOnDemandSnapshotHashingCompleteAt") or ""
    topology = _digest([row["node"], row["namespace"], row["claim"], _identity(v), _identity(eng), count,
                        sorted((_identity(r), _spec(r)["nodeID"], _spec(r)["diskID"], _spec(r)["healthyAt"])
                               for r in replicas)])
    row.update(head=head, margin=margin, internal=internal, checked=len(active)-len(missing), total=len(active),
               unchecked=sum(missing), saved=sorted(saved))
    if requested and requested != complete:
        raise ValueError("Longhorn is calculating checksums. Check again later.")
    if missing:
        row["actions"].append("check")
    if saved:
        row["warning"] = ("A restart snapshot is still here. After all hosts and copies recover, "
                          "review cleanup before taking another.")
    elif head >= GIB:
        max_count = int(sp.get("snapshotMaxCount") or 0)
        max_size = int(sp.get("snapshotMaxSize") or 0)
        if margin < max(2 * GIB, head):
            row["warning"] = "Too little space above the disk reserve for a new snapshot."
        elif (not max_count or len(tree) >= max_count or
              (max_size and sum(int(x["size"]) for x in tree.values()) >= max_size)):
            row["warning"] = "Check the snapshot limits before taking another snapshot."
        else:
            row["actions"].append("snapshot")
    copies = sorted([_identity(r)[1], _spec(r)["nodeID"], _spec(r)["healthyAt"]] for r in replicas)
    row.update(token=_digest([topology, sorted(active), tree["volume-head"].get("parent"), requested,
                              sorted(row["actions"])]), topology=topology, uid=uid, requested=requested, copies=copies,
               version=v["metadata"]["resourceVersion"], targets=sorted(x[0] for x in active))


def inventory(lh, node, only=None):
    selected = node if isinstance(node, list) else [node]
    if not selected or any(not isinstance(n, str) or not n for n in selected):
        raise ValueError("Choose a host.")
    read = lh.kget
    # One volume (a preparation's own steps, every 5 s while it waits): only its
    # copies, engine and snapshots, by the label Longhorn gives them, and only it.
    # Longhorn labels copies and engines with a name over 40 characters shortened
    # (AutoCorrectName), so such a volume is read from the whole lists, as before.
    labelled = bool(only) and len(only) <= LABELLED_NAME
    scope = "?" + urllib.parse.urlencode({"labelSelector": f"longhornvolume={only}"}) if labelled else ""
    if only and not NAME.fullmatch(only):
        return []
    replicas, engines, snapshots, disks = {}, {}, {}, {}
    for r in _items(read, "replicas" + scope):
        replicas.setdefault(_spec(r).get("volumeName"), []).append(r)
    for e in _items(read, "engines" + scope):
        if _status(e).get("currentState") == "running":
            engines.setdefault(_spec(e).get("volumeName"), []).append(e)
    for snap in _items(read, "snapshots" + scope):
        snapshots.setdefault(_spec(snap).get("volume"), []).append(snap)
    nodes = _items(read, "nodes")
    if not set(selected) <= {n["metadata"]["name"] for n in nodes}:
        raise ValueError("This storage host could not be found.")
    for n in nodes:
        for disk in (_status(n).get("diskStatus") or {}).values():
            if disk.get("diskUUID"):
                disks[n["metadata"]["name"], disk["diskUUID"]] = disk
    settings = {s["metadata"]["name"]: s.get("value") for s in _items(read, "settings")}
    if only:
        import homestead_kube as kube
        volume = kube.get_optional(f"{API}/volumes/{only}", read=read)
        volumes = [volume] if volume else []
    else:
        volumes = _items(read, "volumes")
    rows = []
    for v in volumes:
        name = v["metadata"]["name"]
        rs = replicas.get(name, [])
        hosts = {_spec(r).get("nodeID") for r in rs}
        anchor = min(hosts.intersection(selected), default=None)
        if (only and name != only) or not anchor:
            continue
        k = _status(v).get("kubernetesStatus") or {}
        row = dict(node=anchor, volume=name, claim=k.get("pvcName") or name,
                   namespace=k.get("namespace") or "", actions=[])
        try:
            _inspect(row, v, rs, engines.get(name, []), snapshots.get(name, []), disks, settings)
        except (KeyError, TypeError, ValueError) as error:
            row.update(actions=[], reason=str(error) if isinstance(error, ValueError) else "Incomplete disk information.")
        rows.append(row)
    return sorted(rows, key=lambda x: (not x["actions"], -max(x.get("unchecked", 0), x.get("head", 0)), x["claim"]))


def review(lh, node):
    private = {"version", "targets", "uid", "topology", "requested", "copies"}
    return {"node": node, "volumes": [{k: v for k, v in r.items() if k not in private}
                                      for r in inventory(lh, node)]}


def preview(request):
    import homestead_longhorn as lh
    nodes = request.query.get("node") or [""]
    plan = review(lh, nodes[0] if len(nodes) == 1 else nodes)
    active = next((j for j in OPS.stored() if j.get("kind") == KIND and j.get("status") not in OPS.TERMINAL), None)
    if active:
        plan["active"] = {"id": active["id"], "title": active["title"], "message": OPS.plain_message(active["message"])}
    return plan


def submit(request):
    import homestead_longhorn as lh
    return {"operation": start(lh, request.body)}


def _row(lh, cfg):
    rows = inventory(lh, cfg.get("node"), cfg["volume"])
    if len(rows) != 1 or rows[0]["volume"] != cfg["volume"]:
        raise ValueError(CHANGED)
    if rows[0].get("reason"):
        raise ValueError(rows[0]["reason"])
    return rows[0]


def start(lh, cfg):
    if "items" in cfg:
        return _batch(lh, cfg)
    row = _row(lh, cfg) if isinstance(cfg.get("volume"), str) and cfg["volume"] else {}
    ref = _approved(row, cfg, cfg.get("create_snapshot"))
    with GUARD.volume(OPS, lh.kget, cfg["volume"]):
        return OPS.start(KIND, f"Prepare {row['claim']} for restart",
                         {"kind": "Volume", "name": row["volume"]},
                         "/volumes?" + urllib.parse.urlencode({"find": row["claim"]}), ref,
                         "Checking copies and free space. This job will not restart the host.",
                         unless=(KIND, "node-power", "cluster-shutdown", "os-rollout"))


def _approved(row, cfg, consent):
    action = cfg.get("action")
    if action not in ("check", "snapshot") or not isinstance(cfg.get("volume"), str) or not cfg["volume"]:
        raise ValueError("Select a volume and a preparation method.")
    if action == "snapshot" and row.get("saved"):
        raise ValueError("Review the previous restart snapshot before taking another.")
    if action not in row.get("actions", []) or cfg.get("token") != row["token"] or cfg.get("node") != row["node"]:
        raise ValueError(CHANGED)
    if action == "snapshot" and consent is not True:
        raise ValueError("Confirm that Homestead may create a one-time snapshot.")
    ref = {k: row[k] for k in ("node", "volume", "namespace", "claim", "uid", "token", "topology", "targets", "requested")}
    if "copies" in row:    # without them, a rebuilt copy reads as "Storage changed", as before
        ref["copies"] = row["copies"]
    ref.update(since=time.time(), phase="start", action=action,
               snapshot="restart-" + secrets.token_hex(12) if action == "snapshot" else "")
    return ref


def _batch(lh, cfg, *, move_id=None):
    items = cfg["items"]
    if (not isinstance(items, list) or not 1 <= len(items) <= 256
            or any(not isinstance(i, dict) or not isinstance(i.get("volume"), str) for i in items)
            or len({i["volume"] for i in items}) != len(items)):
        raise ValueError("Choose up to 256 different volumes.")
    rows = {r["volume"]: r for r in inventory(lh, [i.get("node") for i in items])}
    queue = []
    for i in items:
        row = rows.get(i["volume"], {})
        queue.append(_approved(row, i, cfg.get("create_snapshot")))
    ref = queue.pop(0)
    ref.update(pending=queue, total=len(items), creates=any(i["action"] == "snapshot" for i in items))
    if move_id:
        ref["move_id"] = move_id
        ref["move_step"] = 0
        ref["temporary"] = [r["snapshot"] for r in [ref, *queue] if r["snapshot"]]
    title = f"Prepare storage for restart · {len(items)} volumes" if queue else f"Prepare {ref['claim']} for restart"
    return OPS.start(KIND, title,
                     {"kind": "Cluster", "name": "Storage"}, "/volumes", ref,
                     "Checking storage before the first host update." if move_id else "Checking volumes one at a time. No hosts will restart.",
                     unless=(KIND, "node-power", "cluster-shutdown", "os-rollout"))


def _snapshot(lh, ref):
    import homestead_kube as kube
    snap = kube.get_optional(f"{API}/snapshots/{ref['snapshot']}", read=lh.kget)
    if snap:
        if (_spec(snap).get("volume") != ref["volume"] or
                (snap["metadata"].get("annotations") or {}).get(OWNER) != ref["uid"]
                or _identity(snap)[1] != (ref.get("snapshot_uid") or snap["metadata"]["uid"])):
            raise ValueError(CHANGED)
    return snap


def _require_move(ref):
    if not ref.get("move_id"):
        return
    parent = next((j for j in OPS.stored() if j["id"] == ref["move_id"] and j["kind"] == "combination-move"), None)
    if (not parent or parent["status"] != "running" or parent.get("cancel_request")
            or parent["ref"].get("stage") != "preparing" or parent["ref"].get("deadline", 0) <= time.time()):
        raise ValueError("The upgrade stopped. No further storage preparation will start.")


def _request(lh, ref, row):
    if row["topology"] != ref["topology"] or row["requested"] != ref["requested"]:
        raise ValueError(CHANGED)
    targets = sorted([list(t) for t in row["targets"]])
    if not targets or targets != sorted([list(t) for t in ref["targets"]]):
        raise ValueError(CHANGED)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if stamp <= ref["requested"]:
        raise ValueError("Check the cluster clock before trying again.")
    _require_move(ref)
    lh.ksend("PATCH", f"{API}/volumes/{ref['volume']}",
             {"metadata": {"resourceVersion": row["version"], "uid": row["uid"]},
              "spec": {"snapshotHashingRequestedAt": stamp}}, "application/merge-patch+json")
    ref.update(phase="hash", stamp=stamp)
    return "running", 25, "Longhorn is checking the snapshots. This can take hours. Hosts stay online during preparation."


def _step(lh, ref):
    path = f"{API}/volumes/{ref['volume']}"
    v = lh.kget(path)
    healthy = _status(v).get("robustness") == "healthy"
    if _identity(v)[1] != ref["uid"] or (not healthy and ref["phase"] != "hash"):
        raise ValueError(CHANGED)
    if ref["phase"] == "hash":
        if _spec(v).get("snapshotHashingRequestedAt") != ref["stamp"]:
            raise ValueError(CHANGED)
        if not healthy:
            # Another host restarting, say: Longhorn keeps checking, and whether a
            # copy was rebuilt meanwhile is told once it is healthy again.
            return "running", 25, UNHEALTHY + ("Hosts stay online." if ref.get("move_id") else "The host is still running.")
        if _status(v).get("lastOnDemandSnapshotHashingCompleteAt") != ref["stamp"]:
            default = None
            if _spec(v).get("snapshotDataIntegrity") in (None, "", "ignored"):
                default = lh.kget(f"{API}/settings/snapshot-data-integrity").get("value")
            _require_integrity(_spec(v), default)
            return "running", 25, "Waiting for Longhorn to finish. The host is still running."
        row = _row(lh, ref)
        if row["topology"] != ref["topology"] and "copies" in ref and row["copies"] != ref["copies"]:
            raise ValueError(REBUILT + ("Review the upgrade again." if ref.get("move_id") else "Prepare it again."))
        if (row["topology"] != ref["topology"] or row["requested"] != ref["stamp"]
                or sorted(map(tuple, row["targets"])) != sorted(map(tuple, ref["targets"]))):
            raise ValueError(CHANGED)
        if row["checked"] != row["total"]:
            return "running", 90, f"Verifying snapshot checksums: {row['checked']} of {row['total']} available."
        return "succeeded", 100, (f"Longhorn finished. {row['checked']} snapshots have checksums. "
                                  "New writes still need syncing. Review the host before restarting."
                                  + (f" Keep {ref['snapshot']} until all hosts and copies recover." if ref["snapshot"] else ""))
    # Inventory reads must not hold the shared operations lock. Fence only
    # the two possible writes, each pinned to the approved volume.
    return _prepare(lh, ref)


def _prepare(lh, ref):
    if ref["snapshot"]:
        snap = _snapshot(lh, ref)
        if not snap:
            if ref["phase"] != "start":
                raise ValueError(CHANGED)
            row = _row(lh, ref)
            if row["token"] != ref["token"] or "snapshot" not in row["actions"]:
                raise ValueError(CHANGED)
            with GUARD.volume(OPS, lh.kget, ref["volume"]):
                latest = lh.kget(f"{API}/volumes/{ref['volume']}")
                if (_identity(latest)[1] != ref["uid"]
                        or latest["metadata"].get("resourceVersion") != row["version"]):
                    raise ValueError(CHANGED)
                _require_move(ref)
                made = lh.VOLUMES.create_snapshot(ref["volume"], ref["snapshot"], annotations={OWNER: ref["uid"]})
            ref.update(phase="wait", snapshot_uid=made["uid"], snapshot_at=time.time())
            return "running", 10, "Waiting for the one-time snapshot to become available."
        if _status(snap).get("error") or _status(snap).get("markRemoved"):
            raise ValueError("The one-time snapshot failed or is being removed. Check the volume.")
        ref.update(phase="wait", snapshot_uid=_identity(snap)[1])
        if not _status(snap).get("readyToUse"):
            return "running", 10, "Waiting for the one-time snapshot to become available."
        try:
            row = _row(lh, ref)
        except ValueError:
            # Snapshot and engine status are published independently.
            if time.time() - ref.get("snapshot_at", ref["since"]) < 90:
                return "running", 15, "Checking the new snapshot against the volume copies."
            raise
        ref["targets"] = [t for t in ref["targets"] if t[0] != ref["snapshot"]] + [_identity(snap)]
    else:
        row = _row(lh, ref)
        if row["token"] != ref["token"] or "check" not in row["actions"]:
            raise ValueError(CHANGED)
    with GUARD.volume(OPS, lh.kget, ref["volume"]):
        return _request(lh, ref, row)


def resolve(item):
    import homestead_longhorn as lh
    ref = item["ref"]
    now = time.time()
    if now - ref["since"] > TIMEOUT:
        return "failed", item["progress"], "Verification timed out. Longhorn may still be working. Check the volume."
    if now < ref.get("poll_after", 0):
        return "running", item["progress"], item["message"]
    total = ref.get("total", 1)
    index = total - len(ref.get("pending", []))
    prefix = f"{index} of {total} · {ref['claim']}. " if "pending" in ref else ""
    try:
        result = _step(lh, ref)
    except ValueError as error:
        return "failed", item["progress"], prefix + str(error) + " Any new snapshot is kept for review."
    if "pending" in ref:
        status, progress, note = result
        if status == "succeeded":
            if not ref["pending"]:
                if ref.get("move_id"):
                    return "succeeded", 100, f"{total} of {total} volumes prepared. New writes still need syncing."
                cleanup = " Review one-time snapshots after all copies recover." if ref["creates"] else ""
                return "succeeded", 100, f"{total} of {total} prepared. Review hosts before restarting. New writes still need syncing." + cleanup
            # Persist the next approved identity before making any changes to it.
            next_ref, *remaining = ref["pending"]
            item["ref"] = dict(next_ref, pending=remaining, total=total, creates=ref["creates"], since=ref["since"])
            if ref.get("move_id"):
                item["ref"].update(move_id=ref["move_id"], move_step=0, temporary=ref["temporary"])
            return "running", 100 * index // total, prefix + "Checks complete."
        result = status, (100 * (index - 1) + progress) // total, prefix + note
    ref["poll_after"] = now + (30 if ref["phase"] == "hash" else 5)
    return result
