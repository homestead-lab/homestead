"""Harvester releases, and the upgrade in progress - shown, never started.

Starting a Harvester upgrade rewrites every host and cannot be undone from
here, so Homestead leaves that to Harvester's own dashboard and does the two
things around it:

* what there is to upgrade to: the releases Harvester publishes, split into
  stable and test (release candidates and development builds), newest first,
  with which of them this cluster's Harvester itself offers - only those
  have an Upgrade button in Harvester;
* how an upgrade is going: Harvester's Upgrade object walks through images,
  repository, node preparation, system services and then each node in turn,
  and each step is shown as it lands.
"""
import re
import time
import homestead_cluster as CLUSTER
import homestead_fetch as FETCH
import homestead_components as COMPONENTS
import homestead_kube as KUBE
import homestead_log_view as LOG_VIEW
import homestead_operations as OPS
import homestead_read_deadline as DEADLINE
import homestead_routes

kget = None
HNS = "harvester-system"
API = "/apis/harvesterhci.io/v1beta1"
RELEASES_URL = "https://api.github.com/repos/harvester/harvester/releases?per_page=40"
RELEASE_TTL = 3600
RELEASES_MAX_BYTES = 5 << 20   # 40 releases were 1.0 MB in Nov 2026
RELEASES_DEADLINE = 30         # the alerts loop waits for this
_releases = {"at": 0.0, "value": [], "error": ""}
STEPS = [("ImageReady", "Upgrade image"), ("RepoReady", "Package repository"),
         ("NodesPrepared", "Nodes prepared"), ("SystemServicesUpgraded", "System services"),
         ("NodesUpgraded", "Nodes upgraded")]
fetch = None


def bind(_kget, _fetch=None):
    global kget, fetch
    kget = _kget
    fetch = _fetch or _github


def _github(url):
    return FETCH.get_json(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "homestead"},
                          limit=RELEASES_MAX_BYTES, seconds=RELEASES_DEADLINE, timeout=10,
                          what="Harvester's release list")


def version_key(tag):
    """Orders v1.4.2 above v1.4.2-rc3 above v1.4.1; unknown shapes sort last."""
    match = re.match(r"^v?(\d+)\.(\d+)(?:\.(\d+))?(?:-(.+))?$", str(tag or "").strip())
    if not match:
        return (-1, -1, -1, 0, "")
    major, minor, patch, pre = match.groups()
    return (int(major), int(minor), int(patch or 0), 0 if pre else 1, pre or "")


def channel(tag, prerelease=False):
    """stable, or the kind of test build a tag is."""
    pre = (version_key(tag)[4] or "").lower()
    if not pre and not prerelease:
        return "stable"
    for kind in ("rc", "beta", "alpha", "dev", "head"):
        if kind in pre:
            return "dev" if kind == "head" else kind
    return "test"


@DEADLINE.outside()
def releases(force=False):
    """Harvester's published releases, newest first, cached for an hour."""
    if force or time.monotonic() - _releases["at"] > RELEASE_TTL or not _releases["at"]:
        try:
            rows = []
            for item in fetch(RELEASES_URL) or []:
                if item.get("draft"):
                    continue
                tag = item.get("tag_name", "")
                rows.append({"tag": tag, "name": item.get("name") or tag,
                             "channel": channel(tag, bool(item.get("prerelease"))),
                             "published": item.get("published_at", ""), "url": item.get("html_url", "")})
            rows.sort(key=lambda row: version_key(row["tag"]), reverse=True)
            _releases.update(value=rows, error="", at=time.monotonic())
        except Exception as error:
            # Keep what was known; say why it is not fresher.
            _releases.update(error=str(error)[:160], at=time.monotonic() - RELEASE_TTL + 300)
    return _releases["value"], _releases["error"]


def _harvester(kind):
    """Every Harvester object of a kind: [] where Harvester is not installed,
    and an error for a read that failed, never "none" (#620)."""
    return KUBE.items(f"{API}/namespaces/{HNS}/{kind}", optional_group="harvesterhci.io", read=kget)


def offered():
    """The versions this cluster's Harvester has been told it can upgrade to.
    Raises when they cannot be read."""
    items = _harvester("versions")
    out = []
    for item in items:
        spec = item.get("spec", {}) or {}
        out.append({"version": item["metadata"]["name"], "released": spec.get("releaseDate", ""),
                    "min_upgradable": spec.get("minUpgradableVersion", ""), "tags": spec.get("tags") or []})
    return sorted(out, key=lambda row: version_key(row["version"]), reverse=True)


def _upgrade_row(item):
    meta, spec, status = item.get("metadata", {}), item.get("spec", {}) or {}, item.get("status", {}) or {}
    conditions = {c.get("type"): c for c in status.get("conditions", []) or []}
    completed = conditions.get("Completed", {})
    steps = []
    for key, label in STEPS:
        condition = conditions.get(key)
        state = ("done" if condition and condition.get("status") == "True"
                 else "failed" if condition and condition.get("status") == "False" and condition.get("reason")
                 else "waiting")
        steps.append({"key": key, "label": label, "state": state,
                      "message": LOG_VIEW.outside((condition or {}).get("message"), 200)})
    if completed.get("status") == "True":
        state = "succeeded"
    elif completed.get("status") == "False" and (completed.get("reason") or completed.get("message")):
        state = "failed"
    else:
        state = "running"
    # The step under way is the first one not done.
    current = next((step for step in steps if step["state"] != "done"), None)
    if state == "running" and current and current["state"] == "waiting":
        current["state"] = "running"
    nodes = [{"name": name, "state": (row or {}).get("state", ""), "reason": (row or {}).get("reason", ""),
              "message": LOG_VIEW.outside((row or {}).get("message"), 200)}
             for name, row in sorted((status.get("nodeStatuses") or {}).items())]
    done = sum(1 for step in steps if step["state"] == "done")
    return {"name": meta.get("name", ""), "version": spec.get("version", ""),
            "previous": status.get("previousVersion", ""), "started": meta.get("creationTimestamp", ""),
            "latest": (meta.get("labels") or {}).get("harvesterhci.io/latestUpgrade") == "true",
            "state": state, "message": LOG_VIEW.outside(completed.get("message"), 300), "steps": steps,
            "progress": 100 if state == "succeeded" else int(done * 100 / len(STEPS)), "nodes": nodes}


def upgrades():
    """Harvester's upgrades, newest first. Raises when they cannot be read."""
    rows = [_upgrade_row(item) for item in _harvester("upgrades")]
    return sorted(rows, key=lambda row: row["started"], reverse=True)


def report(current, force=False):
    """What the Cluster page shows: where this cluster is, what is newer, and
    any upgrade under way or just finished."""
    rows, error = releases(force)
    here = version_key(current)
    newer = [row for row in rows if version_key(row["tag"]) > here] if current else rows
    stable = next((row for row in newer if row["channel"] == "stable"), None)
    newest_stable = next((row for row in rows if row["channel"] == "stable"), None)
    test = next((row for row in newer if row["channel"] != "stable"
                 and (not newest_stable or version_key(row["tag"]) > version_key(newest_stable["tag"]))), None)
    # What Harvester could not be asked is None (unknown), not "none", and
    # unread says so; the releases from GitHub still show.
    unread = []
    try:
        offers = offered()
    except Exception as failed:
        offers = None
        unread.append(f"the versions it offers ({str(failed)[:120]})")
    try:
        history = upgrades()
    except Exception as failed:
        history = None
        unread.append(f"its upgrades ({str(failed)[:120]})")
    offer_names = {row["version"].lstrip("v") for row in offers or []}
    # Copies: the release list is cached and shared.
    stable, test = [dict(row, offered=None if offers is None else row["tag"].lstrip("v") in offer_names) if row else None
                    for row in (stable, test)]
    active = next((row for row in history if row["state"] == "running"), None) if history else None
    return {"current": current, "stable": stable, "test": test, "offered": offers,
            "recent": rows[:12], "error": error, "active": active,
            "last": active or (history[0] if history else None),
            "history": None if history is None else history[:5],
            "unread": f"Homestead could not read {' or '.join(unread)} from Harvester" if unread else ""}


def _report_route(request):
    current = homestead_routes.cached(CLUSTER.VERSION_KEY, 15, CLUSTER.harvester_version)
    return report(current, force=(request.query.get("force") or [""])[0] == "1")


def _start_route(request):
    version = str(request.body.get("version") or "")
    import homestead_disk_host_lock as HOST_LOCK
    # Harvester is asked for the upgrade only once no disk change runs, and its
    # job is saved before one can start: a disk change reads the saved jobs
    # under this lock before it writes a drive.
    offers = offered()
    with OPS.transaction():
        if why := HOST_LOCK.running():
            raise HOST_LOCK.Busy(why)
        name = COMPONENTS.start_harvester(version, offers)
        operation = _save(name, version)
    homestead_routes.forget("cluster", CLUSTER.VERSION_KEY)
    return {"ok": True, "upgrade": name, "operation": operation, "detail": f"Harvester is upgrading to {version}"}


def _save(name, version):
    return OPS.start("harvester-upgrade", f"Upgrade Harvester to {version}",
                     {"kind": "Upgrade", "name": name, "namespace": "harvester-system"},
                     "/system/cluster", {"upgrade": name, "version": version},
                     "Harvester checks the cluster, then prepares each node")


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("GET", "/api/cluster/upgrades"): ("viewer", _report_route),
    ("POST", "/api/cluster/upgrades/start"): ("admin", _start_route),
}
