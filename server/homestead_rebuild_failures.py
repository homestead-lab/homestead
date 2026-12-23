"""Keep Longhorn rebuild warnings past Kubernetes' event retention and across retries."""
import datetime
import os
import re
import time

import homestead_kube as KUBE
import homestead_log_view as LOG_VIEW
import homestead_shared as SHARED

EVENTS = "/api/v1/namespaces/longhorn-system/events?fieldSelector=involvedObject.kind%3DEngine,reason%3DFailedRebuilding"
_lock = SHARED.SharedLock("rebuild-failures")
KEEP = 30 * 86400


def _path():
    return os.path.join(SHARED.DIR, "rebuild-failures.json")


def _timestamp(value):
    try:
        return datetime.datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return 0


def safe_complete_replica(spec):
    """Match Longhorn's active/healthy check and its safeguard after autosalvage."""
    if not spec.get("active") or not spec.get("healthyAt") or spec.get("failedAt") or spec.get("evictionRequested"):
        return False
    if not spec.get("lastFailedAt"):
        return True
    return 0 < _timestamp(spec["lastFailedAt"]) < _timestamp(spec.get("lastHealthyAt"))


def collect(read, now=None):
    """The leader samples one filtered list. An aggregated event's count is cumulative."""
    now = time.time() if now is None else now
    observed = {}
    for event in KUBE.items(EVENTS, read=read):
        ref = event.get("involvedObject") or {}
        uid = (event.get("metadata") or {}).get("uid")
        if not (uid and ref.get("uid") and ref.get("kind") == "Engine" and ref.get("namespace") == "longhorn-system"
                and ref.get("apiVersion", "").startswith("longhorn.io/") and event.get("type") == "Warning"
                and event.get("reason") == "FailedRebuilding"):
            continue
        series = event.get("series") or {}
        first = _timestamp(event.get("firstTimestamp") or event.get("eventTime"))
        last = _timestamp(series.get("lastObservedTime") or event.get("lastTimestamp")) or first
        if last < now - KEEP:
            continue
        message = " ".join(str(event.get("message") or "Longhorn could not sync the replica").split())
        observed[uid] = {"engine": ref["uid"], "first": first, "last": last,
                         "count": max(1, int(series.get("count") or event.get("count") or 1)),
                         "reason": LOG_VIEW.outside(message)[-600:]}

    def update(saved):
        merged = dict(saved)
        for uid, row in observed.items():
            if uid not in merged or (row["last"], row["count"]) >= (merged[uid]["last"], merged[uid]["count"]):
                merged[uid] = row
        recent = sorted(((k, r) for k, r in merged.items() if r["last"] >= now - KEEP),
                        key=lambda item: item[1]["last"], reverse=True)[:2048]
        if dict(recent) == saved:
            return SHARED.Unchanged()
        saved.clear()
        saved.update(recent)

    SHARED.update_file(_path(), update, _lock, {})


def headline(label, count, copies, warnings, *, retries=0, interruptions=0, active=False, grouped=False):
    """Describe only what this volume's complete copies and their own drives show."""
    if active:
        targets = [c.get("node") for c in copies or [] if c.get("rebuilding")]
        where = f" on {targets[0]}" if len(targets) == 1 and targets[0] else ""
        title = f"{label} is rebuilding{where}."
    elif interruptions == count and count:
        title = f"{label} rebuild was interrupted" + ("." if count == 1 else f" {count} times.")
    elif retries and count == 1:
        title = f"{label} received {retries + 1} rebuild requests during one recovery."
    elif grouped:
        title = f"{label} had {count} rebuild issue{'s' if count != 1 else ''}."
    else:
        title = f"{label} rebuild failed {count} time{'s' if count != 1 else ''}."
    whole = [copy for copy in copies or [] if copy.get("whole")]
    if len(whole) != 1:
        return title
    node, disk = whole[0].get("node"), whole[0].get("disk")
    if not (node and disk):
        return f"{title} Only one complete copy remains."
    findings = ", ".join(dict.fromkeys(warnings.get((node, disk), [])))
    suffix = f", which reports {findings}" if findings else ""
    return f"{title} Its only complete copy is on {node}/{disk}{suffix}."


def diagnosis(label, failure, copies, warnings, rebuild, waiting):
    """Keep the live engine state separate from retained warnings on every surface."""
    retry = rebuild or {}
    active = retry.get("pct") is not None and not retry.get("error")
    count = failure["count"]
    events = failure.get("warnings", count)
    title = headline(label, count, copies, warnings, retries=failure.get("retries", 0),
                     interruptions=failure.get("interruptions", 0), active=active, grouped=events > count)
    progress = ""
    if active:
        progress = f"New attempt · {int(retry['pct'])}% complete. Keep the hosts online until the rebuild finishes."
    elif retry.get("error"):
        progress = f"Current rebuild error: {retry['error']}"
    elif waiting:
        progress = f"Waiting to retry on {', '.join(waiting)}."
    history = f"{count} rebuild issue{'s' if count != 1 else ''}"
    if events > count:
        history += f" from {events} warnings"
    when = ""
    if failure.get("last"):
        last = datetime.datetime.fromtimestamp(failure["last"], datetime.timezone.utc)
        when = last.strftime(" on %d %b at %H:%M UTC")
    history += f". Last warning{when}: {failure['reason']}"
    if not active or _storage_error(failure["reason"]):
        history += f" {failure['advice']}"
    return {**failure, "headline": title, "progress": progress, "history": history}


def _explain(reason):
    """Keep file lists and transport details available in the volume's error disclosure."""
    if re.search(r"read [^\n]{0,250}(?:input/output error|I/O error)", reason, re.I):
        return reason, "Longhorn hit a read error. Preserve the snapshot chain and copy readable files to healthy storage."
    if "replica is purging snapshots" in reason.lower():
        return ("Snapshot cleanup was running on a copy.",
                "Let snapshot cleanup finish, then check whether rebuilding resumes.")
    if "cannot set rebuilding=true from state rebuilding" in reason:
        return ("A rebuild was already in progress on this copy.",
                "Check the current attempt before starting another rebuild.")
    if reason.rstrip().endswith("error reading from server: EOF"):
        return ("The connection closed before the rebuild finished.",
                "Check the hosts and Longhorn logs if the next attempt fails.")
    if reason.endswith("cannot set rebuilding=false from state error"):
        return ("Longhorn could not finish the rebuild because the destination copy had already failed.",
                "Check the destination host’s storage logs for the first error.")
    if _timeout(reason) and not _storage_error(reason):
        return ("The copy did not respond in time.", "Check the destination host if this keeps happening.")
    return reason, "Check the engine and replica logs before restarting a copy."


def _timeout(reason):
    return "DeadlineExceeded" in reason or "context deadline exceeded" in reason.lower()


def _storage_error(reason):
    return re.search(r"input/output error|I/O error|no space left|disk full|read-only file system", reason, re.I)


def _transport(row):
    """Only join a short timeout series and its disconnect for the same replica address."""
    reason = row["reason"]
    if (not 0 < row["first"] <= row["last"] <= row["first"] + 60
            or _storage_error(reason)):
        return None
    if not _timeout(reason) and _signal(row) != "closed":
        return None
    # The proxy and engine destination in a Longhorn message may both be
    # different from the replica. Never infer its identity from those fields.
    match = re.search(r"\breplica(?: with Address)? (?:tcp://)?((?:\[[\da-f:.]+\]|[\w.-]+):\d+)\b", reason, re.I)
    return match[1] if match else None


def _transport_groups(rows):
    # A prepare timeout can be followed by many failed status polls and a
    # final EOF. Bound both the gap and the total span, even if polls continue.
    pending = None
    for row in rows:
        address = _transport(row)
        if (pending and address and _timeout(pending["reason"]) and address == _transport(pending)
                and 0 <= row["first"] - pending["last"] <= 180 and row["last"] - pending["start"] <= 360):
            pending = {**row, "start": pending["start"], "events": pending["events"] + row["count"], "count": 1}
            continue
        if pending:
            yield pending
        pending = {**row, "start": row["first"], "events": row["count"]}
        if address and _timeout(row["reason"]):
            pending["count"] = 1
    if pending:
        yield pending


def _signal(row):
    # A shared timestamp alone cannot prove a pair. Do not combine cumulative
    # series, disk errors or messages with unrelated endings.
    if row.get("events", row["count"]) != 1 or row["first"] != row["last"] or not row["last"]:
        return ""
    reason = row["reason"]
    if _storage_error(reason):
        return ""
    if reason.endswith("cannot set rebuilding=true from state rebuilding"):
        return "duplicate"
    if reason.endswith("error reading from server: EOF"):
        return "closed"
    return ""


def _incidents(rows):
    # Longhorn can reject a second start and close the in-flight stream
    # together. Pair adjacent signals on the same engine once, in either order.
    pending = None
    for row in _transport_groups(rows):
        if pending:
            if (row["last"] - pending["last"] <= 2
                    and {_signal(pending), _signal(row)} == {"duplicate", "closed"}):
                yield row, pending
                pending = None
                continue
            yield pending, None
        pending = row
    if pending:
        yield pending, None


def by_volume(engines, degraded):
    """Only an event for this engine UID during the current degradation is evidence."""
    owners = {e["metadata"]["uid"]: e["spec"]["volumeName"] for e in engines
              if (e.get("metadata") or {}).get("uid") and (e.get("spec") or {}).get("volumeName") in degraded}
    if not owners:
        return {}
    grouped = {}
    for row in sorted(SHARED.read_json(_path(), {}).values(), key=lambda r: r["last"]):
        name = owners.get(row["engine"])
        since = degraded.get(name)
        if since is None or row["last"] < since:
            continue
        if row["first"] < since:
            row = {**row, "first": 0, "count": 1}
        grouped.setdefault(row["engine"], []).append(row)
    out = {}
    for row, paired in (pair for rows in grouped.values() for pair in _incidents(rows)):
        name = owners[row["engine"]]
        entry = out.setdefault(name, {"count": 0, "last": 0, "warnings": 0})
        entry["warnings"] += row["events"] + (paired["events"] if paired else 0)
        count = row["count"]
        # Longhorn can reject the same start request many times within
        # seconds. Only collapse a short, identical already-running event.
        # Never suppress file I/O errors or independently timed failures.
        if (count > 1 and 0 < row["first"] <= row["last"] <= row["first"] + 10
                and not _storage_error(row["reason"])
                and row["reason"].endswith("cannot set rebuilding=true from state rebuilding")):
            entry["retries"] = entry.get("retries", 0) + count - 1
            count = 1
        entry["count"] += count
        if paired:
            entry["interruptions"] = entry.get("interruptions", 0) + 1
        if row["last"] >= entry["last"]:
            entry.pop("related_detail", None)
            if paired:
                entry.update(last=row["last"], reason="A rebuild was already in progress when the connection closed.",
                             advice="Wait for the copy to recover before restarting another host.",
                             technical_detail=row["reason"], related_detail=paired["reason"])
                continue
            reason, advice = _explain(row["reason"])
            entry.update(last=row["last"], reason=reason, advice=advice)
            if reason != row["reason"]:
                entry["technical_detail"] = row["reason"]
            else:
                entry.pop("technical_detail", None)
    for entry in out.values():      # told apart by what Longhorn said, some of it kept by an earlier version
        entry.update({name: LOG_VIEW.outside(entry[name]) for name in ("reason", "technical_detail", "related_detail") if name in entry})
    return out
