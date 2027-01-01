"""Correlate a Longhorn v1 replica fault with the request trace and passive host counters.

Leader only. Keep no raw logs. Disk averages include other applications and
are not individual request timings. A ping reply cannot rule out packet loss.
"""
import datetime
import json
import re
import time

import homestead_disks as DISKS
import homestead_kube as KUBE
import homestead_node_probes as PROBES
import homestead_read_deadline as DEADLINE

_NS = "/api/v1/namespaces/longhorn-system"
_LH = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system"
_EVENTS = _NS + "/events?fieldSelector=involvedObject.kind%3DEngine,reason%3DFaulted"
_NAME = r"[a-z0-9][a-z0-9.-]{0,252}"
_FAULT = re.compile(r"Detected replica (" + _NAME + r") \(([\da-fA-F.:\[\]]+):(\d{1,5})\) in error")
_TRACE = re.compile(r"^(\S+) (\w{3}\s+\d+ \d\d:\d\d:\d\d\.\d+): REQ \d+ ->(\S+) ([RWP])\["
                    r"\s*\d+kB@\d+kB\]\s+(\d{1,12})us( failed)?$")
_seen = {}


def _epoch(raw):
    try:
        return datetime.datetime.fromisoformat(raw).timestamp()
    except (TypeError, ValueError, OverflowError):
        return 0


def _started(raw, at):
    # The inner timestamp has no year. The outer RFC3339 stamp is when
    # Longhorn dumped its history, not when the request started.
    year = datetime.datetime.fromtimestamp(at, datetime.timezone.utc).year
    candidates = []
    for y in (year - 1, year, year + 1):
        try:
            dt = datetime.datetime.strptime(f"{y} {raw}", "%Y %b %d %H:%M:%S.%f")
            candidates.append(dt.replace(tzinfo=datetime.timezone.utc).timestamp())
        except ValueError:
            continue
    return min(candidates, key=lambda t: abs(t - at), default=0)


def trace(log, engine, peer, at):
    """Require the named engine's timeout and the same data socket, near this event."""
    lines = [line for line in log.splitlines() if len(line) < 2048]
    anchor = next((_epoch(line.split(" ", 1)[0]) for line in lines
                   if f" [{engine}] " in line and 'msg="R/W Timeout.' in line
                   and f'peerAddr="{peer}"' in line and abs(_epoch(line.split(" ", 1)[0]) - at) <= 5), None)
    if not anchor:
        return {}
    requests = []
    for line in lines:
        m = _TRACE.fullmatch(line)
        if m and m[3] == peer and abs(_epoch(m[1]) - anchor) <= 3:
            requests.append((_started(m[2], anchor), int(m[5]), m[4], bool(m[6])))
    failed = [(us, start, op) for start, us, op, bad in requests
              if bad and op in "RW" and abs(start + us / 1e6 - anchor) < 2]
    if not failed:
        return {"timeout": True}
    us, start, op = max(failed)
    replies = [delay for t, delay, kind, bad in requests
               if kind == "P" and not bad and start <= t and t + delay / 1e6 <= start + us / 1e6]
    return {"timeout": True, "operation": "read" if op == "R" else "write",
            "failed_request_ms": round(us / 1000, 3), "probe_replies_during_request": len(replies),
            "slowest_reply_ms": max(replies) / 1000 if replies else None}


def window(samples, disk, at):
    """20 seconds before and 5 after. Ignore sampling gaps, counter resets and absent devices."""
    rows = [r for r in samples if at - 20 <= r[0] <= at + 5]
    waits = {"read": [], "write": []}
    queue = busy = seconds = longest = stalled = 0
    net = {}
    for (t, old, nic, prev), (end, new, iface, counters) in zip(rows, rows[1:]):
        span = end - t
        if not 0.5 <= span <= 2:
            stalled = 0
            continue
        if nic and nic == iface:
            for key in ("carrier_changes", "rx_missed_errors", "rx_errors", "tx_errors"):
                a, b = prev.get(key), counters.get(key)
                if type(a) is int and type(b) is int and b >= a >= 0:
                    delta = net.setdefault(nic, {})
                    delta[key] = delta.get(key, 0) + b - a
        a, b = old.get(disk), new.get(disk)
        if not all(isinstance(x, list) and len(x) == 6 and all(type(v) is int and v >= 0 for v in x)
                   for x in (a, b)) or any(b[i] < a[i] for i in (0, 1, 2, 3, 5)):
            stalled = 0
            continue
        for kind, i in (("read", 0), ("write", 2)):
            if b[i] > a[i]:
                waits[kind].append((b[i+1] - a[i+1]) / (b[i] - a[i]))
        stalled = stalled + span if a[4] and b[4] and a[0] == b[0] and a[2] == b[2] else 0
        longest = max(stalled, longest)
        busy += min(b[5] - a[5], span * 1000)
        seconds += span
        queue = max(queue, a[4], b[4])
    result = {"interface_deltas": net}
    if seconds:
        result.update(disk=disk, sampled_s=round(seconds, 1), busy_pct=round(busy / (10 * seconds), 1),
                      peak_in_flight=queue, queued_without_read_write_completion_s=round(longest, 1))
        for op, values in waits.items():
            if values:
                result[f"peak_interval_mean_{op}_ms"] = round(max(values), 1)
    return result


def _report(event, at, read):
    ref = event["involvedObject"]
    fault = _FAULT.fullmatch(event.get("message", ""))
    name = ref.get("name", "")
    if not fault or not re.fullmatch(_NAME, name):
        return
    engine = read(f"{_LH}/engines/{name}")
    if (not ref.get("uid") or engine["metadata"]["uid"] != ref["uid"]
            or engine["spec"].get("dataEngine", "v1") != "v1"):
        return
    volume = engine["spec"]["volumeName"]
    replica = read(f"{_LH}/replicas/{fault[1]}")["spec"]
    if replica.get("volumeName") != volume or not volume:
        return
    host, path = replica["nodeID"], replica["diskPath"]
    mounts, samples = PROBES.storage_io(host)
    # Do not fall back to the system disk when a data mount has gone away.
    disk = DISKS._mount_disk(path, [m for m in mounts if m.get("mountpoint") != "/"]) if path else ""
    utc = datetime.datetime.fromtimestamp(at, datetime.timezone.utc).isoformat()
    report = {"event": "longhorn_replica_fault", "at": utc, "volume": volume, "replica": fault[1],
              "replica_host": host, "replica_io": window(samples, disk, at)}
    manager = engine["status"].get("instanceManagerName", "")
    if re.fullmatch("instance-manager-[a-z0-9-]+", manager):
        # The v1 data listener follows the control port. Require explicit
        # confirmation from the timeout line before using any request timings.
        try:
            log = KUBE.raw_get(f"{_NS}/pods/{manager}/log?container=instance-manager&timestamps=true"
                               "&sinceSeconds=180&tailLines=6000&limitBytes=1048576", timeout=2, max_bytes=1048576)
            report.update(trace(log, name, f"{fault[2]}:{int(fault[3])+1}", at))
        except (OSError, ValueError):
            pass
    if report.get("timeout"):
        source = engine["spec"].get("nodeID")
        report["engine_host"] = source
        report["engine_network"] = window(PROBES.storage_io(source)[1], "", at)["interface_deltas"]
    print(json.dumps(report, separators=(",", ":")), flush=True)


def collect(read, now=None):
    """Once per new fault per leader. Wait one probe round and cap work on a busy cluster."""
    now = time.time() if now is None else now
    DEADLINE.begin(5)
    try:
        for key, stamp in list(_seen.items()):
            if stamp < now - 150:
                del _seen[key]
        remaining = 3
        for event in KUBE.items(_EVENTS, read=read):
            ref, meta = event.get("involvedObject") or {}, event.get("metadata") or {}
            if not (meta.get("uid") and ref.get("kind") == "Engine" and ref.get("namespace") == "longhorn-system"
                    and ref.get("apiVersion") == "longhorn.io/v1beta2" and event.get("reason") == "Faulted"
                    and event.get("type") == "Warning" and event.get("reportingComponent") == "longhorn-engine-controller"):
                continue
            at = _epoch((event.get("series") or {}).get("lastObservedTime") or event.get("lastTimestamp")
                        or event.get("eventTime"))
            key = meta["uid"], at
            if key in _seen or not 22 <= now - at <= 150:
                continue
            try:
                _report(event, at, read)
                _seen[key] = at
            except (OSError, KeyError, TypeError, ValueError):
                # An engine may move or disappear. A later round can retry.
                pass
            remaining -= 1
            if not remaining:
                break
    finally:
        DEADLINE.end()
