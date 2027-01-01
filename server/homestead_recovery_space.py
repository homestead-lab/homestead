"""A bounded, opt-in window for Longhorn's own auto-salvage.

Longhorn 1.13 checks the disk condition for salvage. Placement ALSO checks
node.spec.allowScheduling. Stop new placements before changing the condition.
Journal on the setting itself, so a new leader can restore the original value
even when a previous PATCH timed out. Never change replica flags or data.
"""
import hashlib
import json
import secrets
import time
import urllib.parse

import homestead_kube as KUBE

BASE = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system"
SETTING = BASE + "/settings/storage-minimal-available-percentage"
LIMIT = "homestead.io/recovery-minimum"
WINDOW = "homestead.io/recovery-window"
LAST = "homestead.io/recovery-attempt"
OWNED = "homestead.io/paused-for-recovery"
TIMEOUT = 120


def annotations(item):
    return (item.get("metadata") or {}).get("annotations") or {}


def policy(item):
    marks = annotations(item)
    active = json.loads(marks[WINDOW]) if WINDOW in marks else None
    normal = int(active["normal"] if active else item["value"])
    low = int(marks.get(LIMIT, 0))
    return normal, low, active


def patch(send, path, item, marks, **changes):
    meta = item["metadata"]
    if not meta.get("resourceVersion"):
        raise ValueError("Read the current storage settings before continuing.")
    return send("PATCH", path, {"metadata": {"resourceVersion": meta["resourceVersion"],
                                              "annotations": marks}, **changes},
                ctype="application/merge-patch+json")


def configure(read, send, cfg):
    item = read(SETTING)
    normal, low, active = policy(item)
    if active:
        raise ValueError("Wait for the recovery check to restore normal disk settings.")
    target = cfg.get("minimal_available", normal)
    requested = cfg.get("recovery_minimum", low)
    if type(target) is not int or not 0 <= target <= 100:
        raise ValueError("Minimum free space must be between 0 and 100%.")
    if type(requested) is not int or (requested != 0 and not 5 <= requested < target):
        raise ValueError("Use 0 to turn recovery mode off, or at least 5% and less than the normal minimum.")
    if requested and read(BASE + "/settings/auto-salvage").get("value") != "true":
        raise ValueError("Enable automatic recovery in Longhorn first.")
    patch(send, SETTING, item, {LIMIT: str(requested) if requested else None}, value=str(target))


def _candidate(read, nodes, normal, low, pressure):
    if not 5 <= low < normal or read(BASE + "/settings/auto-salvage").get("value") != "true":
        return None
    faults = [v for v in KUBE.items(BASE + "/volumes", read=read)
              if (v.get("status") or {}).get("robustness") == "faulted"]
    if len(faults) != 1 or faults[0]["metadata"].get("deletionTimestamp"):
        return None
    volume = faults[0]
    name = volume["metadata"]["name"]
    replicas = [r for r in KUBE.items(BASE + "/replicas", read=read)
                if r.get("spec", {}).get("volumeName") == name]
    blocked = pressure(faults, replicas, nodes, normal).get(name)
    if not blocked or not blocked["disks"]:
        return None
    for disk in blocked["disks"]:
        size, free = disk["size"], disk["free"]
        if not (isinstance(size, int) and size > 0 and isinstance(free, int)
                and size * low < free * 100 <= size * normal):
            return None
    # Don't cycle the cluster-wide setting for an unsuccessful attempt.
    failures = sorted((r["metadata"]["uid"], r["spec"]["failedAt"]) for r in replicas if r["spec"].get("healthyAt"))
    return hashlib.sha256(json.dumps([volume["metadata"]["uid"], failures]).encode()).hexdigest(), volume["metadata"]["uid"]


def _nodes(read):
    return KUBE.items(BASE + "/nodes", read=read)


def _ids(nodes):
    return sorted(n["metadata"]["uid"] for n in nodes)


def _paused(nodes, state):
    return _ids(nodes) == state["nodes"] and all(
        n["spec"].get("allowScheduling") is False and not n["spec"].get("evictionRequested")
        and not n["metadata"].get("deletionTimestamp")
        and annotations(n).get(OWNED) == state["id"] for n in nodes)


def _journal(send, item, state, **changes):
    patch(send, SETTING, item, {WINDOW: json.dumps(state, separators=(",", ":")) if state else None}, **changes)


def _restore(read, send, item, state):
    # Restore the floor first. Leave scheduling paused for a full pass so
    # Longhorn can observe it. An external edit always wins.
    if state["phase"] != "resume":
        changes = {}
        if state["phase"] == "open" and item["value"] == str(state["low"]):
            changes["value"] = str(state["normal"])
        _journal(send, item, dict(state, phase="resume"), **changes)
        return
    for node in _nodes(read):
        if annotations(node).get(OWNED) != state["id"] or node["metadata"]["uid"] not in state["nodes"]:
            continue
        spec = node["spec"]
        change = {} if spec.get("evictionRequested") else {"spec": {"allowScheduling": True}}
        patch(send, BASE + "/nodes/" + node["metadata"]["name"], node, {OWNED: None}, **change)
    _journal(send, item, None)


def tick(read, send, pressure, now=None):
    """Leader loop. Each tick advances at most one phase. Disabled by default."""
    now = time.time() if now is None else now
    item = read(SETTING)
    normal, low, state = policy(item)
    if not state:
        if not low:
            return
        # No pause on an incomplete read. Defer until installation has settled.
        if item.get("status", {}).get("applied") is False:
            return
        nodes = _nodes(read)
        # Never take ownership of an administrator's scheduling pause.
        if not nodes or any(n["spec"].get("allowScheduling") is not True or n["spec"].get("evictionRequested")
                            or n["metadata"].get("deletionTimestamp") or OWNED in annotations(n) for n in nodes):
            return
        candidate = _candidate(read, nodes, normal, low, pressure)
        if not candidate or candidate[0] == annotations(item).get(LAST):
            return
        state = dict(phase="pending", id=secrets.token_hex(12), nodes=_ids(nodes), normal=normal,
                     low=low, attempt=candidate[0], volume=candidate[1], since=now)
        patch(send, SETTING, item, {WINDOW: json.dumps(state), LAST: state["attempt"]})
        return
    phase = state["phase"]
    if (phase == "resume" or not 0 <= now - state["since"] < TIMEOUT or state["low"] != low
            or item["value"] != str(low if phase == "open" else normal)):
        return _restore(read, send, item, state)
    try:
        nodes = _nodes(read)
        if phase == "open":
            faults = [v for v in KUBE.items(BASE + "/volumes", read=read)
                      if (v.get("status") or {}).get("robustness") == "faulted"]
            if (len(faults) == 1 and faults[0]["metadata"]["uid"] == state["volume"]
                    and _paused(nodes, state)):
                return
        elif (_ids(nodes) == state["nodes"] and
              _candidate(read, nodes, normal, low, pressure) == (state["attempt"], state["volume"])):
            if phase == "pending":
                for n in nodes:
                    if annotations(n).get(OWNED) == state["id"] and not n["spec"].get("allowScheduling"):
                        continue
                    if (n["spec"].get("allowScheduling") is not True or n["spec"].get("evictionRequested")
                            or n["metadata"].get("deletionTimestamp") or OWNED in annotations(n)):
                        return _restore(read, send, item, state)
                    patch(send, BASE + "/nodes/" + n["metadata"]["name"], n,
                          {OWNED: state["id"]}, spec={"allowScheduling": False})
                _journal(send, item, dict(state, phase="paused"))
                return
            if phase == "paused" and _paused(nodes, state):
                patch(send, SETTING, item, {WINDOW: json.dumps(dict(state, phase="open")), LAST: state["attempt"]},
                      value=str(low))
                return
    except Exception:
        # A write may have committed without a response. The same resource
        # version cannot be used twice. The next leader reads the actual phase.
        _restore(read, send, item, state)
        raise
    _restore(read, send, item, state)


class NoSpace(ValueError):
    """A snapshot refused for the volume's own disks: asking again soon gets the same answer."""


def guard_snapshot(read, volume):
    normal, _, state = policy(read(SETTING))
    if state:
        raise ValueError("Snapshot paused while storage recovers. Try again after recovery.")
    disks = {(n["metadata"]["name"], d.get("diskUUID")): d for n in _nodes(read)
             for d in (n.get("status", {}).get("diskStatus") or {}).values() if d.get("diskUUID")}
    # Longhorn shortens longer labels. Match the full volume name in memory.
    scope = "?" + urllib.parse.urlencode({"labelSelector": "longhornvolume=" + volume}) if len(volume) <= 40 else ""
    replicas = [r["spec"] for r in KUBE.items(BASE + "/replicas" + scope, read=read)
                if r.get("spec", {}).get("volumeName") == volume and not r["spec"].get("failedAt")]
    if not replicas:
        raise NoSpace("Cannot check the volume copies before taking a snapshot.")
    for r in replicas:
        disk = disks.get((r.get("nodeID"), r.get("diskID"))) or {}
        size, free = disk.get("storageMaximum"), disk.get("storageAvailable")
        if not size or free is None:
            raise NoSpace("Cannot confirm disk space for this snapshot. Check Storage overview.")
        if free * 100 <= size * normal:
            raise NoSpace(f"Snapshot paused. Free space on {r['nodeID']} must be above {normal}%. Check Storage overview.")
