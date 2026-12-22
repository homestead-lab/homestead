"""How much more Longhorn can place on each node, and the settings that decide it.

Longhorn books a replica's full size on a disk when it places it - Allocated
in its UI - however little the volume holds. A disk takes a new replica while

    allocated + new size <= (disk size - reserved) x over-provisioning %

and while its real free space stays above the minimal-available share. Past
that, new volumes come up a copy short, rebuilds wait and expansions are
refused; nothing already placed is moved. A replicated volume needs room on
as many different nodes as it has copies, so the smallest of those is the
biggest volume that still fits - the number worth watching.

The V2 (SPDK) data engine is switched on here too. On Harvester its own
setting drives Longhorn's and prepares the hosts, so that is what changes.
"""
import json
import time
import urllib.error
from datetime import datetime
import homestead_disk_host_lock as HOST_LOCK
import homestead_disk_v2 as DISK_V2
import homestead_drain_blockers as BLOCKERS
import homestead_operations as OPS
import homestead_restart_hold as RESTART
import homestead_routes
import homestead_kube as KUBE
import homestead_log_view as LOG_VIEW
import homestead_recovery_space as RECOVERY_SPACE
import homestead_self as SELF

kget = ksend = None
v2_status = lambda: {}
LH = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system"
HARVESTER_V2 = "/apis/harvesterhci.io/v1beta1/settings/longhorn-v2-data-engine-enabled"
OVER = "storage-over-provisioning-percentage"
MINIMAL = "storage-minimal-available-percentage"
V2 = "v2-data-engine"
# What Longhorn does with the pods of a node that stops answering. Left at
# do-nothing, a pod on a dead node stays Terminating and holds its volume, so
# a container told to move to another node cannot mount it there.
NODE_DOWN = "node-down-pod-deletion-policy"
NODE_DOWN_VALUES = ("do-nothing", "delete-statefulset-pod", "delete-deployment-pod",
                    "delete-both-statefulset-and-deployment-pod")
# Longhorn's default, do-nothing, keeps a down node's pods - and with them
# every volume one node mounts at a time - until a person deletes them: an app
# set to move starts on another host and waits there for its volume for as
# long as the host is down. Homestead sets the policy once (ensure_recovery_defaults);
# the mark on the setting keeps a later choice, do-nothing included, as it is.
NODE_DOWN_RELEASE = "delete-both-statefulset-and-deployment-pod"
NODE_DOWN_MARK = "homestead.io/node-down-set"
# Network shares (SMB and NFS shares on ReadWriteMany volumes) are served by a
# share-manager pod on one host. Without fast failover, Longhorn moves a share
# whose host fails once Kubernetes marks the host NotReady (its share-manager
# controller force deletes the pod; no pod eviction, no node-down policy, no
# app toleration is waited for), about a minute after the host goes silent;
# the share is usually served again two or three minutes after it (pod start,
# attach, NFS grace). With it, Longhorn notices sooner through a lease.
RWX_FAST = "rwx-volume-fast-failover"
RWX_FAST_MARK = "homestead.io/rwx-fast-failover-set"
# How long Longhorn waits for a failed host to come back before it copies that
# host's data to another host. A host back within the wait keeps its copies and
# only the changes are copied; after it, every copy there is copied again in
# full. Longhorn's 10 minutes is shorter than many reboots or a power cut.
REPLENISH = "replica-replenishment-wait-interval"
REPLENISH_MARK = "homestead.io/replenish-wait-set"
REPLENISH_DEFAULT = 3600
REPLENISH_CHOICES = (600, 3600, 6 * 3600, 24 * 3600)
# Longhorn's defaults Homestead changes once, so a failed host's apps and
# shares come back quickly: (setting, Longhorn's default values, Homestead's, mark).
RECOVERY_DEFAULTS = (
    (NODE_DOWN, ("do-nothing",), NODE_DOWN_RELEASE, NODE_DOWN_MARK),
    (RWX_FAST, ("false",), "true", RWX_FAST_MARK),
    (REPLENISH, ("600",), str(REPLENISH_DEFAULT), REPLENISH_MARK),
)
# A down host still holding a volume this long after it stopped answering:
# past the 15 s failover and Longhorn's own clean-up, so the alert names a
# stuck volume, not one about to be let go.
HELD_GRACE = 180
# How many replicas one node rebuilds at once. More gets a failed node's
# volumes whole again sooner, at the cost of disk and network while it runs.
# Longhorn reads 0 as never rebuild, which would leave volumes a copy short
# without a word, so it is not offered.
REBUILD = "concurrent-replica-rebuild-per-node-limit"
# On, Longhorn may put a volume's copies on one host when there are too few (#16-4).
SOFT_ANTI_AFFINITY = "replica-soft-anti-affinity"
REBUILD_RANGE = (1, 10)
# How long whether Longhorn removes orphan records by itself is kept (seconds).
ORPHAN_KEEP = 300
WARN_PCT, CRIT_PCT = 80, 95
GiB = 1024 ** 3


def bind(_kget, _ksend, _v2_status):
    global kget, ksend, v2_status
    kget, ksend, v2_status = _kget, _ksend, _v2_status


def _setting(name, default):
    try:
        item = kget(f"{LH}/settings/{name}")
        return str(item.get("value") if item.get("value") not in (None, "") else item.get("default", default))
    except Exception:
        return str(default)


def node_down(read=None):
    """Longhorn's policy for the pods of a node that is down, or None when it
    couldn't be read - Longhorn not installed, say. Unlike _setting, a failed
    read is not taken for the default: the impact preview says "couldn't be
    checked" rather than guess (#440)."""
    try:
        item = (read or kget)(f"{LH}/settings/{NODE_DOWN}") or {}
    except Exception:
        return None
    value = item.get("value") if item.get("value") not in (None, "") else item.get("default")
    return str(value) if value not in (None, "") else "do-nothing"


def _share_hosts_ready(read):
    """Longhorn needs another Ready, schedulable host for fast share failover."""
    hosts = set()
    for node in read(f"{LH}/nodes")["items"]:
        meta = node["metadata"]
        conditions = node.get("status", {}).get("conditions") or []
        ready = {c["type"] for c in conditions if c.get("status") == "True"}
        if meta.get("name") and not meta.get("deletionTimestamp") and {"Ready", "Schedulable"} <= ready:
            hosts.add(meta["name"])
    return len(hosts) >= 2


def _settle_default(name, longhorns, ours, mark, read, send):
    """Once per cluster: a Longhorn setting still at Longhorn's default becomes
    Homestead's, and the setting is marked so any later choice is kept. True
    when it was changed, False when it was marked already, someone had chosen
    a value, or this Longhorn has no such setting; None when it couldn't be
    read - tried again later."""
    try:
        item = read(f"{LH}/settings/{name}") or {}
    except urllib.error.HTTPError as error:
        return False if error.code == 404 else None
    except Exception:
        return None
    if ((item.get("metadata") or {}).get("annotations") or {}).get(mark):
        return False
    value = item.get("value") if item.get("value") not in (None, "") else item.get("default")
    change = value in (None, "", *longhorns)
    if name == RWX_FAST and change:
        # Fast failover fences an expired share lease's host. A single host
        # can fence itself across a reboot with nowhere else to run the share.
        # Leave Longhorn's default alone until two hosts can serve shares.
        try:
            if not _share_hosts_ready(read):
                return None
        except Exception:
            return None
    body = {"metadata": {"annotations": {mark: "1"}}, **({"value": ours} if change else {})}
    send("PATCH", f"{LH}/settings/{name}", body, ctype="application/merge-patch+json")
    return change


def ensure_recovery_defaults(read=None, send=None):
    """Every RECOVERY_DEFAULTS setting settled once: {setting: True changed,
    False left as it was, None not read yet}."""
    return {name: _settle_default(name, longhorns, ours, mark, read or kget, send or ksend)
            for name, longhorns, ours, mark in RECOVERY_DEFAULTS}


def _ready_since(node):
    """(ready, since): whether a node is Ready, and when that last changed."""
    cond = next((c for c in (node.get("status") or {}).get("conditions") or [] if c.get("type") == "Ready"), {})
    return cond.get("status") == "True", cond.get("lastTransitionTime") or ""


def held_volumes(attachments, nodes, pvs, policy, now, parse_time):
    """The single-host Longhorn volumes each down host still holds, HELD_GRACE
    after it went down: their apps cannot start anywhere else meanwhile.
    attachments, nodes, pvs: the Kubernetes lists; policy: NODE_DOWN's value,
    or None unread; parse_time: an RFC 3339 time to seconds."""
    claims = {}
    for pv in pvs or []:
        spec = pv.get("spec") or {}
        ref = spec.get("claimRef") or {}
        if set(spec.get("accessModes") or []) & {"ReadWriteOnce", "ReadWriteOncePod"} and ref.get("name"):
            claims[pv["metadata"]["name"]] = f"{ref.get('namespace')}/{ref['name']}"
    held = {}
    for node in nodes or []:
        ready, since = _ready_since(node)
        try:
            down_for = now - parse_time(since)
        except Exception:
            continue
        if ready or down_for < HELD_GRACE:
            continue
        name = node["metadata"]["name"]
        rows = sorted(claims[a["spec"]["source"]["persistentVolumeName"]] for a in attachments or []
                      if (a.get("spec") or {}).get("nodeName") == name
                      and (a.get("spec") or {}).get("attacher") == "driver.longhorn.io"
                      and (a.get("status") or {}).get("attached")
                      and ((a.get("spec") or {}).get("source") or {}).get("persistentVolumeName") in claims)
        if rows:
            held[name] = {"claims": rows, "down_minutes": int(down_for // 60), "policy": policy}
    return held


def held_alert_facts(held):
    """One alert per down host still holding volumes, naming them: the summary
    first, then why, and the way out (design.md, Notices)."""
    facts = []
    for node, row in sorted(held.items()):
        count, names = len(row["claims"]), ", ".join(row["claims"][:6]) + (" and more" if len(row["claims"]) > 6 else "")
        releasing = row["policy"] in ("delete-deployment-pod", NODE_DOWN_RELEASE)
        why = ("Longhorn is set to release them but has not done so yet. Check the longhorn-manager logs."
               if releasing else
               f"To fix this, turn on Allow apps with storage to move off a failed host (Settings, Hardware and storage), "
               f"or bring {node} back online.")
        facts.append({"signals": {"held": count}, "key": f"held-volumes:{node}", "category": "outage", "severity": "critical",
                      "title": f"{node} is down; {count} volume{'s are' if count != 1 else ' is'} still attached to it",
                      "resolved": f"No volumes are attached to {node} any more",
                      "body": f"Apps that use these volumes cannot start on another host: {names}. {why}",
                      "href": "/settings?tab=cluster"})
    return facts


def held_status(now=None, nodes=None):
    """held_volumes from the cluster as it is now. nodes: the hosts' list,
    when the caller has just read it (the alert look shares one, #1734)."""
    parse = lambda text: datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    held = held_volumes(KUBE.items("/apis/storage.k8s.io/v1/volumeattachments", read=kget),
                        KUBE.items("/api/v1/nodes", read=kget) if nodes is None else nodes,
                        KUBE.items("/api/v1/persistentvolumes", read=kget),
                        None, now or time.time(), parse)
    # The policy only changes what the alert advises, so it is read only when
    # there is something to advise on: an unread Longhorn never empties the list.
    if held:
        policy = node_down()
        for row in held.values():
            row["policy"] = policy
    return held


def _whole(replica):
    """A copy Longhorn's auto-salvage could bring back: healthy when last
    seen, and never marked failed. (homestead_lhrebuild.whole's rule.)"""
    spec, status = replica.get("spec") or {}, replica.get("status") or {}
    return not spec.get("failedAt") and (status.get("currentState") == "running" or bool(spec.get("healthyAt")))


def salvage_blocked(volumes, replicas, lhnodes, own_claims=()):
    """Volumes whose only whole copy is on a disk Longhorn's auto-salvage
    would refuse: a disk that does not take new copies (DiskPressure, or
    scheduling turned off), or a host that does not. After an unclean restart
    Longhorn marks such a volume's copy failed and salvages it only from a
    disk that takes copies, so the volume never comes back on its own
    (November 2026: Homestead's own data, on a disk under 25% free).
    After a simultaneous outage even multiple copies may all be refused.
    Report that risk separately, only with explicit pressure on every disk.
    own_claims: "namespace/name" of the claims Homestead's own pod mounts."""
    disks = {}
    for node in lhnodes or []:
        name, spec = (node.get("metadata") or {}).get("name", ""), node.get("spec") or {}
        for disk, state in ((node.get("status") or {}).get("diskStatus") or {}).items():
            cond = next((c for c in state.get("conditions") or [] if c.get("type") == "Schedulable"), {})
            takes = (cond.get("status") == "True" and spec.get("allowScheduling", True)
                     and ((spec.get("disks") or {}).get(disk) or {}).get("allowScheduling", True))
            disks[(name, state.get("diskUUID") or "")] = {
                "pressure": cond.get("status") == "False" and cond.get("reason") == "DiskPressure",
                "takes": bool(takes), "reason": cond.get("reason") or ("" if spec.get("allowScheduling", True) else "host"),
                "path": ((spec.get("disks") or {}).get(disk) or {}).get("path") or disk,
                "available": int(state.get("storageAvailable") or 0), "maximum": int(state.get("storageMaximum") or 0)}
    copies = {}
    for replica in replicas or []:
        spec = replica.get("spec") or {}
        if spec.get("volumeName") and _whole(replica):
            copies.setdefault(spec["volumeName"], []).append(spec)
    out = []
    for volume in volumes or []:
        name = (volume.get("metadata") or {}).get("name", "")
        whole = copies.get(name) or []
        if not whole or (len(whole) > 1 and (volume.get("status") or {}).get("robustness") == "faulted"):
            continue  # Already faulted volumes have a separate recovery alert.
        k8s = (volume.get("status") or {}).get("kubernetesStatus") or {}
        claim = "/".join(x for x in (k8s.get("namespace"), k8s.get("pvcName")) if x) or name
        if len(whole) > 1:
            keys = {(s.get("nodeID"), s.get("diskID")) for s in whole}
            if all(host and uid and disks.get((host, uid), {}).get("pressure") for host, uid in keys):
                locations = [{"node": host, "path": disks[host, uid]["path"],
                              "available": disks[host, uid]["available"]} for host, uid in sorted(keys)]
                out.append({"volume": name, "claim": claim, "own": claim in set(own_claims or ()),
                            "pressured_disks": locations, "copies": len(whole)})
            continue
        disk = disks.get((whole[0].get("nodeID") or "", whole[0].get("diskID") or ""))
        if not disk or disk["takes"]:
            continue
        out.append({"volume": name, "claim": claim, "own": claim in set(own_claims or ()),
                    "node": whole[0].get("nodeID") or "", "path": whole[0].get("diskPath") or disk["path"],
                    "reason": disk["reason"], "available": disk["available"], "maximum": disk["maximum"]})
    return sorted(out, key=lambda row: (not row["own"], row["claim"]))


def restart_pressure(exposed, survivors, nodes):
    """Only the engine-confirmed copies on ready hosts outside the drain count.

    A normal two-copy volume can be healthy now and lose its only path to
    automatic recovery during a rebuild. Match disk UUIDs, never path alone.
    """
    pressured = set()
    for node in nodes:
        for disk in ((node.get("status") or {}).get("diskStatus") or {}).values():
            if disk.get("diskUUID") and any(c.get("type") == "Schedulable" and c.get("status") == "False"
                                            and c.get("reason") == "DiskPressure" for c in disk.get("conditions") or []):
                pressured.add((node["metadata"]["name"], disk["diskUUID"]))
    blocked = []
    for row in exposed:
        remaining = survivors.get(row["name"])
        if remaining and remaining <= pressured:
            host = next(iter(remaining))[0]
            blocked.append(f"{row['claim']} would rely on {host} alone. Low disk space there would prevent "
                           "automatic recovery if that copy stopped responding. Free space on that disk or "
                           "move a copy to another host in Volumes before continuing.")
    return blocked


def pressure_recovery(volumes, replicas, nodes, minimal=None):
    """Report an existing fault only when all recorded data copies are on identified pressure-blocked disks."""
    disks = {}
    for node in nodes:
        host = node["metadata"]["name"]
        status = node.get("status") or {}
        if not any(c.get("type") == "Ready" and c.get("status") == "True" for c in status.get("conditions") or []):
            continue
        for key, disk in (status.get("diskStatus") or {}).items():
            conditions = {c.get("type"): c for c in disk.get("conditions") or []}
            cond = conditions.get("Schedulable") or {}
            if (disk.get("diskUUID") and conditions.get("Ready", {}).get("status") == "True"
                    and cond.get("status") == "False" and cond.get("reason") == "DiskPressure"):
                path = (((node.get("spec") or {}).get("disks") or {}).get(key) or {}).get("path") or key
                disks[host, disk["diskUUID"]] = {"host": host, "path": path, "free": disk.get("storageAvailable"),
                                                  "size": disk.get("storageMaximum")}
    by_volume = {}
    for replica in replicas:
        spec = replica.get("spec") or {}
        by_volume.setdefault(spec.get("volumeName"), []).append(replica)
    blocked = {}
    for volume in volumes:
        status, spec = volume.get("status") or {}, volume.get("spec") or {}
        if (status.get("state") != "detached" or status.get("robustness") != "faulted" or status.get("restoreRequired")
                or status.get("isStandby") or (spec.get("dataEngine") or "v1") != "v1"):
            continue
        found = {}
        for replica in by_volume.get(volume["metadata"]["name"], []):
            r = replica.get("spec") or {}
            # Longhorn auto-salvage skips a failed rebuild without healthyAt.
            # Its target disk says nothing about the last usable source.
            if r.get("failedAt") and r.get("healthyAt") == "" and not replica.get("metadata", {}).get("deletionTimestamp"):
                continue
            disk = disks.get((r.get("nodeID"), r.get("diskID")))
            if (not disk or not r.get("failedAt") or not r.get("healthyAt") or r.get("active") is False
                    or replica.get("metadata", {}).get("deletionTimestamp")):
                break
            found[disk["host"], disk["path"]] = disk
        else:
            if found:
                locations = []
                for key in sorted(found):
                    disk = found[key]
                    text = f"{disk['path']} on {disk['host']}"
                    if isinstance(disk["free"], int) and isinstance(disk["size"], int) and disk["size"] > 0:
                        text += f" ({disk['free'] / 2**30:.1f} GiB free of {disk['size'] / 2**30:.1f} GiB"
                        if minimal is not None and disk["free"] * 100 <= disk["size"] * minimal:
                            # Longhorn requires strictly more than the minimum. Round up to tenths of a GiB.
                            needed = (disk["size"] * minimal - disk["free"] * 100) // (10 * 2**30) + 1
                            text += f", free at least {needed / 10:.1f} GiB more"
                        text += ")"
                    locations.append(text)
                threshold = f" The configured free-space minimum is {minimal}%." if minimal is not None else ""
                blocked[volume["metadata"]["name"]] = {
                    "disks": list(found.values()),
                    "detail": "Longhorn cannot recover this volume while its replica storage is under disk pressure: "
                              + ", ".join(locations) + "." + threshold + " Free space on the affected storage. "
                              "Longhorn can retry recovery when its storage can accept copies."}
    return blocked


def _own_claims():
    """The claims Homestead's own pod mounts: its data."""
    if not SELF.POD:
        return []
    pod = kget(f"/api/v1/namespaces/{SELF.NS}/pods/{SELF.POD}")
    return [f"{SELF.NS}/{v['persistentVolumeClaim']['claimName']}" for v in (pod.get("spec") or {}).get("volumes") or []
            if (v.get("persistentVolumeClaim") or {}).get("claimName")]


def salvage_status():
    """salvage_blocked from the cluster as it is now, with Longhorn's
    free-space threshold."""
    try:
        own = _own_claims()
    except Exception:
        own = []   # unread: every volume still gets its warning
    # A cluster without Longhorn has nothing to salvage: an empty answer, not a failed read (#1732).
    volumes, replicas, nodes = [KUBE.items(f"{LH}/{kind}", optional_group="longhorn.io", read=kget)
                                for kind in ("volumes", "replicas", "nodes")]
    rows = salvage_blocked(volumes, replicas, nodes, own)
    faulted = [v for v in volumes if (v.get("status") or {}).get("robustness") == "faulted"]
    minimal = _int(_setting(MINIMAL, None), None) if rows or faulted else None
    faults = pressure_recovery(faulted, replicas, nodes, minimal) if faulted else {}
    for volume in volumes:
        name = volume["metadata"]["name"]
        if name in faults:
            claim = (volume.get("status") or {}).get("kubernetesStatus") or {}
            label = "/".join(filter(None, [claim.get("namespace"), claim.get("pvcName")])) or name
            rows.append({"volume": name, "claim": label, "own": label in own, "pressure_recovery": faults[name]})
    return {"rows": rows, "minimal": minimal}


def unclean_restart_warning(rows, node):
    """For a review that restarts node: the volumes there that would not
    come back on their own if it stopped without a drain, or ""."""
    names = [("Homestead's own data" if row["own"] else row["claim"]) for row in rows or [] if row.get("node") == node]
    shared = [row["claim"] for row in rows or [] if any(d["node"] == node for d in row.get("pressured_disks", []))]
    outage = ""
    if shared:
        claims = ", ".join(shared[:4]) + (f" and {len(shared) - 4} more" if len(shared) > 4 else "")
        outage = (f"Every copy of {claims} is on a disk low on space. If all copies go offline together, "
                  "recovery may wait for free space. Keep the other hosts online.")
    if not names:
        return outage
    shown = ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
    return (f"If {node} stops without a drain, for example in a power cut, {len(names)} volume"
            f"{'s' if len(names) != 1 else ''} would not come back on {'their' if len(names) != 1 else 'its'} own: {shown}. "
            f"{'Their only copies are' if len(names) != 1 else 'Its only copy is'} on a disk here that takes no new copies. "
            "Free space on the disk, or move the copies with Move copies on Volumes, before restarting."
            + (" " + outage if outage else ""))


def salvage_alert_facts(state):
    """One alert per volume that would not come back after an unclean
    restart: critical for Homestead's own data, a warning for the rest."""
    facts = []
    minimal = state.get("minimal", 25)
    for row in state.get("rows") or []:
        if row.get("pressured_disks"):
            disks = ", ".join(f"{d['node']} {d['path']} ({d['available'] / 1024 ** 3:.1f} GiB free)"
                              for d in row["pressured_disks"])
            count = "both" if row["copies"] == 2 else f"all {row['copies']}"
            floor = f"Longhorn requires {minimal}% free. " if minimal is not None else ""
            facts.append({"signals": {"blocked": 1}, "key": f"salvage-blocked:{row['volume']}", "category": "degraded",
                          "severity": "critical" if row["own"] else "degraded",
                          "title": f"Low disk space affects all copies of {row['claim']}",
                          "body": (f"If {count} copies go offline together, recovery may stall. {floor}"
                                   f"Free space on at least one affected disk or move a copy to another disk. {disks}."),
                          "resolved": f"Disk space no longer puts every copy of {row['claim']} at risk",
                          "href": "/volumes?find=" + row["claim"].split("/")[-1]})
            continue
        if row.get("pressure_recovery"):
            facts.append({"signals": {"blocked": 1}, "key": f"salvage-blocked:{row['volume']}", "category": "degraded",
                          "severity": "critical", "title": f"Disk space is blocking recovery of {row['claim']}",
                          "resolved": f"The disk-space recovery block for {row['claim']} has cleared",
                          "body": row["pressure_recovery"]["detail"], "href": "/volumes?find=" + row["claim"].split("/")[-1]})
            continue
        free = (f"{row['available'] / 1024 ** 3:.1f} GiB free of {row['maximum'] / 1024 ** 3:.1f} GiB "
                f"({row['available'] * 100 // row['maximum']}%)") if row["maximum"] else "an unknown amount of free space"
        if row["reason"] == "host":
            why = f"Longhorn does not place copies on {row['node']}, the host that holds its only copy"
        elif row["reason"] and row["reason"] != "DiskPressure":
            why = f"Longhorn does not place copies on {row['path']} on {row['node']}, the disk that holds its only copy"
        else:
            why = (f"Its only copy is on {row['path']} on {row['node']}, which has {free}. Longhorn keeps "
                   f"{str(minimal) + '%' if minimal is not None else 'a minimum amount'} of a disk free and salvages a volume only from a disk above that")
        fix = ("Free space on that disk, move the copy to another disk with Move copies on Volumes, "
               "or lower Minimal free space in Settings, Hardware and storage")
        what = "Homestead's own data" if row["own"] else row["claim"]
        facts.append({"signals": {"blocked": 1}, "key": f"salvage-blocked:{row['volume']}", "category": "degraded",
                      "severity": "critical" if row["own"] else "degraded",
                      "title": f"After an unclean restart, {what} will not come back on its own",
                      "resolved": f"{what} can come back on its own after a restart again",
                      "body": (f"{why}. After a restart without a drain, Longhorn marks the copy failed and cannot bring "
                               f"it back by itself{', so Homestead does not start' if row['own'] else ''}. {fix}."),
                      "href": "/volumes"})
    return facts


def _int(text, default):
    try:
        return int(str(text).strip())
    except ValueError:
        return default


def orphan_auto_removal():
    """Whether Longhorn removes orphan records by itself, as the settings page
    says it: {"setting": the name read or None, "said": a sentence}. Shown
    only; Homestead does not change it (drain blockers say it per row)."""
    auto = BLOCKERS.auto_removal(kget)
    unsure = BLOCKERS.auto_unsure(auto, "orphan records")
    if unsure:
        return {"setting": auto and auto["setting"], "said": unsure}
    on = [BLOCKERS.AUTO_WORDS[kind] for kind in BLOCKERS.AUTO_KINDS if auto[kind] is True]
    off = [BLOCKERS.AUTO_WORDS[kind] for kind in BLOCKERS.AUTO_KINDS if auto[kind] is False]
    said = (f"Longhorn removes records of {' and '.join(on)} by itself"
            + (f", but not records of {' or '.join(off)}." if off else ".")
            if on else f"Longhorn does not remove records of {' or '.join(off)} by itself.")
    return {"setting": auto["setting"], "said": said}


def settings():
    try:
        normal, low, window = RECOVERY_SPACE.policy(kget(RECOVERY_SPACE.SETTING))
    except Exception:
        normal, low, window = _int(_setting(MINIMAL, 25), 25), None, None
    return {"over_provisioning": _int(_setting(OVER, 100), 100),
            "minimal_available": normal, "recovery_minimum": low, "recovery_active": bool(window),
            "node_down": _setting(NODE_DOWN, "do-nothing"),
            "rwx_fast_failover": _setting(RWX_FAST, "false").lower() == "true",
            "replenish_wait": _int(_setting(REPLENISH, 600), 600),
            "rebuild_limit": _int(_setting(REBUILD, 5), 5),
            "soft_anti_affinity": _setting(SOFT_ANTI_AFFINITY, "false").lower() == "true",
            "v2": v2_status()}


def _gb(value):
    return round((value or 0) / GiB, 1)


def capacity(cfg=None):
    """Each node's disks: what is allocated against what may be, and the
    room left; then the biggest new volume that fits for 1, 2 and 3 copies."""
    cfg = cfg or settings()
    over, minimal = cfg["over_provisioning"], cfg["minimal_available"]
    nodes = []
    # No Longhorn installed: no disks, rather than a read that fails for ever (#1732).
    for node in KUBE.items(f"{LH}/nodes", optional_group="longhorn.io", read=kget):
        spec, status = node.get("spec") or {}, node.get("status") or {}
        node_ok = spec.get("allowScheduling", True) is not False
        disks = []
        for disk_id, d in (status.get("diskStatus") or {}).items():
            disk_spec = (spec.get("disks") or {}).get(disk_id) or {}
            maximum, available = d.get("storageMaximum") or 0, d.get("storageAvailable") or 0
            scheduled, reserved = d.get("storageScheduled") or 0, disk_spec.get("storageReserved") or 0
            limit = max(0, (maximum - reserved)) * over / 100
            physical_room = max(0, available - maximum * minimal / 100)
            condition = next((c for c in d.get("conditions") or [] if c.get("type") == "Schedulable"), {})
            reason = ("" if node_ok else "scheduling is off on this node") or \
                     ("" if disk_spec.get("allowScheduling", True) is not False else "scheduling is off on this disk") or \
                     ("" if condition.get("status", "True") == "True" else (LOG_VIEW.outside(condition.get("message")) or "Longhorn marks it unschedulable")) or \
                     ("" if available > maximum * minimal / 100 else f"less than {minimal}% of it is physically free")
            disks.append({"id": disk_id, "path": disk_spec.get("path", ""), "type": disk_spec.get("diskType", "filesystem"),
                          "tags": list(disk_spec.get("tags") or []),
                          "size_gb": _gb(maximum - reserved), "allocated_gb": _gb(scheduled), "limit_gb": _gb(limit),
                          "used_gb": _gb(maximum - available), "free_gb": _gb(available),
                          "room_gb": 0.0 if reason else _gb(max(0, limit - scheduled)),
                          "physical_room_gb": 0.0 if reason else _gb(physical_room),
                          "pct": round(scheduled / limit * 100, 1) if limit else 0.0, "blocked": reason,
                          # Off by a setting on the host or disk, not refused by Longhorn.
                          "turned_off": not node_ok or disk_spec.get("allowScheduling", True) is False,
                          # Homestead's own disk jobs turn copies off this way while they move them away.
                          "evicting": disk_spec.get("evictionRequested") is True})
        usable = [d for d in disks if not d["blocked"]]
        allocated = sum(d["allocated_gb"] for d in disks)
        limit = sum(d["limit_gb"] for d in disks)
        pct = round(allocated / limit * 100, 1) if limit else 0.0
        room = max((d["room_gb"] for d in usable), default=0.0)
        physical_room = max((d["physical_room_gb"] for d in usable), default=0.0)
        nodes.append({"name": node["metadata"]["name"], "tags": list(spec.get("tags") or []), "disks": disks, "allocated_gb": round(allocated, 1),
                      "limit_gb": round(limit, 1), "size_gb": round(sum(d["size_gb"] for d in disks), 1),
                      "used_gb": round(sum(d["used_gb"] for d in disks), 1), "pct": pct, "room_gb": room,
                      "physical_room_gb": physical_room,
                      "level": "crit" if not usable or pct >= CRIT_PCT else "warn" if pct >= WARN_PCT else "ok",
                      "blocked": "" if usable else (disks[0]["blocked"] if disks else "no disks"),
                      # No copies can go there by the cluster's own choice (#16-8): no
                      # Longhorn disk at all, or every disk turned off by a setting.
                      "by_choice": "" if usable else ("no disks" if not disks else "" if not all(
                          d["turned_off"] for d in disks) else "host off" if not node_ok else
                          "disk job" if any(d["evicting"] for d in disks) else "disks off")})
    rooms = sorted((n["room_gb"] for n in nodes), reverse=True)
    largest = {str(copies): (rooms[copies - 1] if len(rooms) >= copies else 0.0) for copies in (1, 2, 3)}
    return {"over_provisioning": over, "minimal_available": minimal, "nodes": nodes, "largest": largest,
            "soft_anti_affinity": bool(cfg.get("soft_anti_affinity")),
            "warn_pct": WARN_PCT, "crit_pct": CRIT_PCT}


def class_room(cap, copies, disk_tags=(), node_tags=(), engine="v1"):
    """The biggest new volume, in GiB, a storage class can place with this
    many copies (#16-4): only disks that carry every one of the class's disk
    tags, of its data engine (V2 on block disks, V1 on filesystem ones), on
    hosts that carry every one of its host tags, as Longhorn places them. Each
    copy needs a host of its own, unless Longhorn's replica soft anti-affinity
    is on: then copies may share a host, and each needs a disk. capacity()'s
    "largest" counts every disk. None when cap lists no hosts."""
    nodes = cap.get("nodes") if isinstance(cap, dict) else None
    if nodes is None:
        return None
    want_disk, want_node = set(disk_tags or ()), set(node_tags or ())
    kind = "block" if str(engine or "v1").lower() == "v2" else "filesystem"
    fits = lambda d: (not d.get("blocked") and (d.get("type") or "filesystem") == kind
                      and want_disk <= set(d.get("tags") or ()))
    hosts = [n for n in nodes if want_node <= set(n.get("tags") or ())]
    if cap.get("soft_anti_affinity"):
        rooms = sorted((d["room_gb"] for n in hosts for d in n.get("disks") or [] if fits(d)), reverse=True)
    else:
        rooms = sorted((max((d["room_gb"] for d in n.get("disks") or [] if fits(d)), default=0.0) for n in hosts),
                       reverse=True)
    copies = max(1, int(copies or 1))
    return rooms[copies - 1] if len(rooms) >= copies else 0.0


def status():
    cfg = settings()
    out = capacity(cfg)
    out["recovery_minimum"] = cfg.get("recovery_minimum")
    out["recovery_active"] = cfg.get("recovery_active", False)
    out["v2"] = cfg["v2"]
    out["node_down"] = cfg["node_down"]
    out["rwx_fast_failover"] = cfg["rwx_fast_failover"]
    out["replenish_wait"] = cfg["replenish_wait"]
    out["replenish_choices"] = list(REPLENISH_CHOICES)
    # Only the settings card shows it, but its route serves the leader's snapshot
    # of status(); kept a while, so status()'s other callers add no read each.
    out["orphan_auto_removal"] = homestead_routes.cached("lh-orphan-auto-removal", ORPHAN_KEEP, orphan_auto_removal)
    return out


def _patch_setting(name, value):
    try:
        ksend("PATCH", f"{LH}/settings/{name}", {"value": str(value)}, ctype="application/merge-patch+json")
    except urllib.error.HTTPError as error:
        try:
            message = json.loads(error.read().decode("utf-8", "replace")).get("message", "")
        except Exception:
            message = ""
        raise ValueError(f"Longhorn refused {name} = {value}: {LOG_VIEW.outside(message) or f'HTTP {error.code}'}")


def _wait_words(seconds):
    return f"{seconds // 60} minutes" if seconds < 3600 else f"{seconds // 3600} hour{'s' if seconds != 3600 else ''}"


def _patch_marked(name, value, mark):
    """A person's choice, marked so _settle_default never changes it."""
    _patch_setting(name, value)
    try:
        ksend("PATCH", f"{LH}/settings/{name}", {"metadata": {"annotations": {mark: "1"}}},
              ctype="application/merge-patch+json")
    except Exception:
        pass        # unmarked: the next save marks it


def save(cfg, *, allow_v2_enable=False):
    """Over-provisioning, minimal available space, and the V2 engine."""
    done = []
    current = settings()
    if cfg.get("v2") and not current["v2"].get("enabled") and not allow_v2_enable:
        raise ValueError("Use Set up Longhorn V2 to turn the engine on. It prepares hosts, checks hugepage capacity "
                         "and reviews the change")
    if "over_provisioning" in cfg:
        over = _int(cfg["over_provisioning"], -1)
        if not 100 <= over <= 1000:
            raise ValueError("over-provisioning is between 100% and 1000%")
        if over != current["over_provisioning"]:
            _patch_setting(OVER, over)
            done.append(f"over-provisioning {over}%")
    if "recovery_minimum" in cfg or ("minimal_available" in cfg and cfg["minimal_available"] != current["minimal_available"]):
        RECOVERY_SPACE.configure(kget, ksend, cfg)
        done.append("disk space limits")
    if "rebuild_limit" in cfg:
        limit = _int(cfg["rebuild_limit"], -1)
        if not REBUILD_RANGE[0] <= limit <= REBUILD_RANGE[1]:
            raise ValueError(f"replicas rebuilt at once on a node is between {REBUILD_RANGE[0]} and {REBUILD_RANGE[1]}")
        if limit != current["rebuild_limit"]:
            _patch_setting(REBUILD, limit)
            done.append(f"{limit} replica rebuild{'s' if limit != 1 else ''} at once per node")
    if cfg.get("node_down") and cfg["node_down"] != current["node_down"]:
        if cfg["node_down"] not in NODE_DOWN_VALUES:
            raise ValueError("pod deletion when a node is down is one of " + ", ".join(NODE_DOWN_VALUES))
        _patch_setting(NODE_DOWN, cfg["node_down"])
        try:
            ksend("PATCH", f"{LH}/settings/{NODE_DOWN}", {"metadata": {"annotations": {NODE_DOWN_MARK: "1"}}},
                  ctype="application/merge-patch+json")
        except Exception:
            pass        # unmarked: the next save marks it; until then only a do-nothing chosen here could be changed
        done.append("pods on a failed node: " + cfg["node_down"])
    if "rwx_fast_failover" in cfg and bool(cfg["rwx_fast_failover"]) != current["rwx_fast_failover"]:
        _patch_marked(RWX_FAST, "true" if cfg["rwx_fast_failover"] else "false", RWX_FAST_MARK)
        done.append("fast restart of network shares " + ("on" if cfg["rwx_fast_failover"] else "off"))
    if "replenish_wait" in cfg and cfg["replenish_wait"] not in (None, ""):
        wait = _int(cfg["replenish_wait"], -1)
        if wait not in REPLENISH_CHOICES:
            raise ValueError("the wait for a failed host is one of " + ", ".join(_wait_words(w) for w in REPLENISH_CHOICES))
        if wait != current["replenish_wait"]:
            _patch_marked(REPLENISH, wait, REPLENISH_MARK)
            done.append(f"wait for a failed host {_wait_words(wait)}")
    if "v2" in cfg and bool(cfg["v2"]) != bool(current["v2"].get("enabled")):
        value = "true" if cfg["v2"] else "false"
        if not cfg["v2"]:
            # Off with V2 data on the cluster would stop every V2 volume and
            # disk: refused here, whatever Longhorn's own checks say.
            volumes = KUBE.items(f"{LH}/volumes", read=kget)
            nodes = KUBE.items(f"{LH}/nodes", read=kget)
            v2_volumes = [v["metadata"]["name"] for v in volumes if (v.get("spec") or {}).get("dataEngine") == "v2"]
            v2_disks = [f"{n['metadata']['name']}:{d.get('path')}" for n in nodes
                        for d in ((n.get("spec") or {}).get("disks") or {}).values() if d.get("diskType") == "block"]
            if v2_volumes or v2_disks:
                raise ValueError("the V2 engine stays on while it holds data. Move these volumes to V1 and "
                                 "remove the V2 disks first: " + ", ".join((v2_volumes + v2_disks)[:5]))
        if current["v2"].get("harvester_setting") is not None:
            # Harvester's setting drives Longhorn's and prepares each host;
            # writing Longhorn's alone would be put back.
            try:
                item = kget(HARVESTER_V2)
                item["value"] = value
                item.get("metadata", {}).pop("managedFields", None)
                ksend("PUT", HARVESTER_V2, item)
            except urllib.error.HTTPError as error:
                raise ValueError(f"Harvester refused to {'enable' if cfg['v2'] else 'disable'} the V2 engine: HTTP {error.code}")
        else:
            _patch_setting(V2, value)
        done.append("V2 data engine " + ("enabled" if cfg["v2"] else "disabled"))
    return {"ok": True, "detail": ("Saved: " + ", ".join(done)) if done else "Nothing changed", **status()}


def alert_facts(cap):
    """A node close to its allocation limit, before the next volume or
    rebuild finds it full."""
    facts = []
    for node in cap.get("nodes") or []:
        if node["level"] == "ok":
            continue
        if node.get("by_choice"):
            # Information, not a warning that never clears: nothing is wrong there.
            name, why = node["name"], node["by_choice"]
            facts.append({"signals": {"blocked": 0, "by_choice": why},
                          "key": f"capacity:{name}", "category": "degraded", "severity": "info",
                          "title": (f"{name} has no Longhorn disks" if why == "no disks" else
                                    f"New volume copies are turned off on {name}"),
                          "resolved": (f"{name} has a Longhorn disk now" if why == "no disks" else
                                       f"New volume copies are allowed on {name} again"),
                          "body": {"no disks": "Longhorn stores no volume copies on this host. "
                                               "Add a disk to it for it to hold copies.",
                                   "host off": "Scheduling is turned off for this host in Longhorn. "
                                               "Copies already there stay.",
                                   "disk job": "A disk job is moving copies off this host, so it takes no new ones. "
                                               "Copies already there stay until the job moves them.",
                                   "disks off": "Copies already there stay. To use this host again, choose Disks on "
                                                "the Volumes page, then Allow new copies."}[why],
                          "href": "/volumes"})
            continue
        facts.append({"signals": {"blocked": int(bool(node["blocked"])), "allocation_band": int(node["pct"] // 5)},
                      "key": f"capacity:{node['name']}", "category": "degraded", "severity": "degraded",
                      "title": (f"Longhorn scheduling is blocked on {node['name']}" if node["blocked"] else
                                f"Longhorn allocation limit is nearly reached on {node['name']}"),
                      "resolved": f"Longhorn capacity warning cleared on {node['name']}",
                      "body": (node["blocked"] or f"{node['allocated_gb']} of {node['limit_gb']} GiB allocated ({node['pct']}%); "
                               f"a new replica there can be at most {node['room_gb']} GiB"),
                      "href": "/volumes",
                      # Blocked is held while Homestead restarts the host (homestead_restart_hold).
                      **({"away": RESTART.on_host(node["name"])} if node["blocked"] else {})})
    return facts


def save_checked(cfg):
    """save, refused when V2 would be switched off under a saved V2 disk
    preparation; checked under the jobs' lock so none starts meanwhile."""
    homestead_routes.forget("lhcap")
    with OPS.transaction():
        if "v2" in cfg and not cfg["v2"] and DISK_V2.tasks():
            raise ValueError("Finish or stop the saved V2 disk preparation task before disabling V2")
        if "v2" in cfg and not cfg["v2"] and (why := HOST_LOCK.running()):
            raise ValueError(why)
        return save(cfg)


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("GET", "/api/longhorn/capacity"): ("viewer", lambda request: homestead_routes.page("lhcap", status, 15)),
    ("POST", "/api/longhorn/settings"): ("admin", lambda request: save_checked(request.body)),
}
