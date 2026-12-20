"""Is this Longhorn replica a whole copy of its volume? One answer (#1126).

Host power, rebalance, moving copies between disks, disk retire, the V2
conversion and the V2 upgrade each ask "does a whole copy survive elsewhere".
They used to answer by seven rules, and one of them counted a copy that was
still being rebuilt. A copy is whole when:

- it is not being deleted, has not failed (no failedAt, not in error), and
  Longhorn has had it whole (healthyAt set; a rebuild clears it until done);
- its host is Ready, when the caller says which hosts are (host_ready);
- and either a running engine of its volume has it as RW in replicaModeMap
  (missing from the map, WO or ERR is not whole), or the volume itself says
  it is detached, the copy is stopped, and the caller counts such copies
  (detached_ok): Longhorn keeps a detached volume's healthy copies stopped,
  not lost. A volume that says attached with no running engine has no whole
  copy anywhere: Longhorn is not serving it.

The differences that are on purpose are the two arguments: detached_ok is
False where an operation needs the copy running (the V2 conversion), and
host readiness is asked where the caller reads the hosts.

Remove host asks another question, whether a copy holds the data when the host
its volume ran on is gone, so it has its own answer here: why_not_counted.

Objects only: nothing here reads the cluster.
"""
import datetime


def ready(obj):
    """A Kubernetes or Longhorn node that says Ready and is not going away."""
    obj = obj or {}
    return not (obj.get("metadata") or {}).get("deletionTimestamp") and any(
        c.get("type") == "Ready" and c.get("status") == "True" for c in (obj.get("status") or {}).get("conditions") or [])


def _running(engines):
    if engines is None:
        return []
    if isinstance(engines, dict):
        engines = [engines]
    return [e for e in engines if (e.get("status") or {}).get("currentState") == "running"
            and not (e.get("metadata") or {}).get("deletionTimestamp")]


def whole_copy(replica, engine, *, detached_ok, volume_state=None, host_ready=None):
    """engine: the volume's engine, a list of its engines (two while it
    migrates), or None. volume_state: the Volume's status.state; a stopped
    copy counts only when it is "detached". host_ready: a function of the
    host's name, or None where the caller checks hosts itself."""
    meta, spec, status = replica.get("metadata") or {}, replica.get("spec") or {}, replica.get("status") or {}
    if meta.get("deletionTimestamp") or spec.get("failedAt") or status.get("currentState") == "error":
        return False
    if not spec.get("healthyAt"):
        return False
    if host_ready is not None and not host_ready(spec.get("nodeID")):
        return False
    running = _running(engine)
    if running:
        name = meta.get("name")
        return status.get("currentState") == "running" and any(
            ((e.get("status") or {}).get("replicaModeMap") or {}).get(name) == "RW" for e in running)
    return bool(detached_ok) and volume_state == "detached" and status.get("currentState") == "stopped"


def _says_ready(status):
    """"ready", "down", or "unknown" when the Ready condition is not there. It
    is a list on every Longhorn that serves v1beta2 (read 1.3 to 1.13), and
    null until Longhorn has looked at a new disk."""
    said = next((c.get("status") for c in (status or {}).get("conditions") or [] if c.get("type") == "Ready"), None)
    return "unknown" if not said else "ready" if said == "True" else "down"


def longhorn_holds(lh_node, disk_id):
    """What Longhorn says of the host and the disk a copy is on: "" when both
    are Ready, "longhorn" or "disk" when that one is not, "unknown" when it does
    not say. A host or disk that takes no new copies is still Ready: scheduling
    is not asked. A disk's diskUUID is kept when the disk fails."""
    if lh_node is None:
        return "unknown"
    host = "down" if (lh_node.get("metadata") or {}).get("deletionTimestamp") else _says_ready(lh_node.get("status"))
    if host != "ready":
        return "longhorn" if host == "down" else "unknown"
    found = [_says_ready(d) for d in ((lh_node.get("status") or {}).get("diskStatus") or {}).values()
             if disk_id and (d or {}).get("diskUUID") == disk_id]
    return "disk" if "down" in found else "unknown" if not found or "unknown" in found else ""


def why_not_counted(replica, *, volume_state, host, longhorn):
    """Why this copy, on a host other than one that failed, is not known to
    hold the volume's data ("" when it is). whole_copy cannot answer that: the
    engine may have run on the failed host, and it then reads unknown and every
    good copy not whole. So this asks the copy itself and its host (#1862).
    host: "ready", "down" (not Ready) or "gone" (not in the cluster).
    longhorn: what longhorn_holds says of the host and the disk it is on.
    Answers "deleting", "failed", "unfinished" (Longhorn has not had it whole:
    a rebuild), "stale" (not healthy since it last failed), "gone", "down",
    "longhorn", "disk", "unconfirmed" (a copy that is not running, of a volume
    that is not detached), or "unknown": only Longhorn's state of the host or
    the disk is missing, so nobody can say."""
    meta, spec, status = replica.get("metadata") or {}, replica.get("spec") or {}, replica.get("status") or {}
    state = status.get("currentState")
    if meta.get("deletionTimestamp"):
        return "deleting"
    if spec.get("failedAt") or state == "error":
        return "failed"
    if not spec.get("healthyAt"):
        return "unfinished"
    if not _healthy_since_failed(spec):
        return "stale"
    if host != "ready":
        return "gone" if host == "gone" else "down"
    if longhorn in ("longhorn", "disk"):
        return longhorn
    if not (state == "running" or (state == "stopped" and volume_state == "detached")):
        return "unconfirmed"
    return longhorn


def _healthy_since_failed(spec):
    """Longhorn's own test before it trusts a copy as the last one
    (isSafeAsLastReplica, 1.5 to 1.13): if it ever failed, it has been healthy
    since. An automatic salvage clears failedAt but keeps healthyAt, so only
    lastHealthyAt after lastFailedAt says the data is whole again. A time that
    cannot be read is not after."""
    failed = spec.get("lastFailedAt")
    if not failed:
        return True
    try:
        healthy = datetime.datetime.fromisoformat(str(spec.get("lastHealthyAt") or "").replace("Z", "+00:00"))
        return healthy > datetime.datetime.fromisoformat(str(failed).replace("Z", "+00:00"))
    except ValueError:
        return False


def judge(engines, *, detached_ok, volumes=(), nodes=None, lh_nodes=None):
    """whole_copy for many replicas over one read of the engines, the volumes
    (Volume objects; one not given is not detached) and, where given, the
    hosts (name -> Kubernetes node, name -> Longhorn node). A host missing
    from a map that is given is not Ready."""
    states = {(v.get("metadata") or {}).get("name"): (v.get("status") or {}).get("state") for v in volumes or ()}
    by_volume = {}
    for engine in engines or []:
        by_volume.setdefault((engine.get("spec") or {}).get("volumeName"), []).append(engine)
    host_ready = None
    if nodes is not None or lh_nodes is not None:
        def host_ready(host):
            return ((nodes is None or ready(nodes.get(host))) and (lh_nodes is None or ready(lh_nodes.get(host))))
    def whole(replica):
        name = (replica.get("spec") or {}).get("volumeName")
        return whole_copy(replica, by_volume.get(name, []), detached_ok=detached_ok,
                          volume_state=states.get(name), host_ready=host_ready)
    return whole


def rebuilding(engines, volume=None):
    """The volumes with a copy being rebuilt (WO in an engine's map); with
    volume, whether that one has."""
    # An engine with no volumeName came from a read of that one volume's engines (a label selector).
    found = {((e.get("spec") or {}).get("volumeName") or volume) for e in engines or []
             if "WO" in ((e.get("status") or {}).get("replicaModeMap") or {}).values()}
    return volume in found if volume is not None else found
