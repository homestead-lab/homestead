"""Read-only filesystem usage from fresh kubelet PVC samples, never actualSize.

Longhorn actualSize is a block/snapshot footprint, not bytes used by files.
Missing, stale, raw-block and inconsistent samples deliberately remain unknown.
"""
from collections import OrderedDict
from datetime import datetime, timezone
import math
import threading

import homestead_forecast as FORECAST
import homestead_kubelet_stats as KSTATS


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.timestamp() if parsed.tzinfo else None
    except (TypeError, ValueError, AttributeError, OverflowError, OSError):
        return None


def objects(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def fields(value):
    return value if isinstance(value, dict) else {}


_recent = OrderedDict()
_lock = threading.Lock()


def binding(volume, claim):
    meta, pvc, spec = volume["metadata"], claim.get("metadata") or {}, claim.get("spec") or {}
    if (not meta.get("uid") or not pvc.get("uid") or spec.get("volumeName") != meta["name"]
            or spec.get("volumeMode") == "Block" or fields(claim.get("status")).get("phase") != "Bound"
            or pvc.get("deletionTimestamp") or meta.get("deletionTimestamp")):
        return None
    return f"{meta['uid']}/{pvc['uid']}"


def remember(live):
    """Keep even short runs between hourly forecast samples, without additional writes."""
    key = live["binding"]
    with _lock:
        recent = _recent.get(key)
        if not recent or live["sample_at"] > recent["sample_at"]:
            _recent[key] = dict(live)
            _recent.move_to_end(key)
            if len(_recent) > 4096:
                _recent.popitem(last=False)


def last_measurement(volume, claim, key, history, now=None):
    """Display only. Never return old bytes as live filesystem telemetry."""
    meta, pvc = volume["metadata"], claim["metadata"]
    now = datetime.now(timezone.utc).timestamp() if now is None else now
    with _lock:
        recent = _recent.get(key)
    oldest = now - FORECAST.KEEP_DAYS * 86400
    if recent and not oldest <= recent["sample_at"] <= now + 5:
        recent = None
    entry = fields(history.get("volume:" + meta["name"]))
    days = fields(entry.get("days"))
    if (not days or entry.get("volume") != meta["name"] or entry.get("kind") != "volume"
            or entry.get("label") != pvc.get("name") or entry.get("namespace") != pvc.get("namespace")):
        return recent
    # Older forecast records identify the claim and volume by name. Require
    # both to predate the whole UTC sample day to exclude same-name replacements.
    day = max(days)
    start = timestamp(day + "T00:00:00Z")
    at = entry.get("sample_at")
    if not start or not oldest <= start <= now:
        return recent
    if entry.get("binding"):
        if (entry["binding"] != key or type(at) not in (int, float)
                or not max(oldest, start - 120) <= at <= min(now + 5, start + 86405)):
            return recent
    elif any(not (0 < (timestamp(m.get("creationTimestamp")) or 0) < start) for m in (meta, pvc)):
        return recent
    else:
        at = None
    if recent and recent["sample_at"] >= (at or start):
        return recent
    used, capacity = days[day], entry.get("capacity")
    if type(used) is not int or type(capacity) is not int or not 0 <= used <= capacity or not 0 < capacity < 2**64:
        return recent
    return {"used_gb": round(used / 1024**3, 2), "capacity_gb": round(capacity / 1024**3, 2),
            "used_pct": round(used / capacity * 100, 1), "sample_day": day, "sample_at": at}


def collect(get, claims, now=None):
    now = datetime.now(timezone.utc).timestamp() if now is None else now
    try:
        listing = get("/api/v1/pods")
        if not isinstance(listing.get("items"), list) or listing.get("metadata", {}).get("continue"):
            return {}
    except Exception:
        return {}
    hosts = {}
    for pod in objects(listing["items"]):
        meta, spec = fields(pod.get("metadata")), fields(pod.get("spec"))
        if not meta.get("uid") or not spec.get("nodeName") or fields(pod.get("status")).get("phase") != "Running":
            continue
        wanted = set()
        for volume in objects(spec.get("volumes")):
            key = (meta.get("namespace"), fields(volume.get("persistentVolumeClaim")).get("claimName"))
            claim = claims.get(key)
            if not claim or claim.get("spec", {}).get("volumeMode") == "Block":
                continue
            made = timestamp(claim.get("metadata", {}).get("creationTimestamp"))
            born = timestamp(meta.get("creationTimestamp"))
            if made is not None and (born is None or made > born):
                continue  # same-name claim replacement: old mount is not evidence.
            wanted.add(key)
        if wanted:
            hosts.setdefault(spec["nodeName"], {})[meta["uid"]] = wanted

    result = {}
    if not hosts:
        return result
    # The Hosts page's reading of each kubelet, not a second one of its own
    # (#976); each sample's own time still has to be recent, below. A kubelet
    # whose last read failed says nothing, as when it was read here.
    summaries = KSTATS.readings(get, hosts)
    for host in hosts:
        reading = summaries.get(host) or {}
        summary = {} if reading.get("missed") else reading.get("summary") or {}
        for pod in objects(summary.get("pods")):
            allowed = hosts[host].get(fields(pod.get("podRef")).get("uid"), set())
            for sample in objects(pod.get("volume")):
                ref = fields(sample.get("pvcRef"))
                key = (ref.get("namespace"), ref.get("name"))
                at = timestamp(sample.get("time"))
                if key not in allowed or at is None or not -5 <= now - at <= 120:
                    continue
                used, capacity = sample.get("usedBytes"), sample.get("capacityBytes")
                if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in (used, capacity)):
                    continue
                if capacity <= 0 or used < 0 or used > capacity:
                    continue
                # Shared mounts are observations of one filesystem, not
                # additive usage. Keep the newest; prefer larger on a tie.
                if key in result and (at, used) <= (result[key]["sample_at"], result[key]["used_bytes"]):
                    continue
                result[key] = {"used_bytes": used, "capacity_bytes": capacity,
                               "used_gb": round(used / 1024**3, 2), "capacity_gb": round(capacity / 1024**3, 2),
                               "used_pct": round(used / capacity * 100, 1),
                               "sample_at": at, "source": "kubelet"}
    return result
