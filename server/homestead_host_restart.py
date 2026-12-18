"""Apps that may stop while their host restarts (homestead.io/host-restart: stop).

Some apps can only run on one host: a recorder with a USB accelerator, a
printer controller, anything pinned to a device. When their host restarts they
stop and wait for it (homestead_power_hold). A person accepts that in the
Restart host... review; an OS update, with nobody there, leaves such a host
unrestarted.

An app marked with this annotation accepts it ahead of time. An unattended
restart then goes ahead when every app that would have to wait is marked:
it stops them, restarts the host and starts them again. The Restart host...
review shows them set to stop and wait, and a person can still change that.

The mark covers only an app that has no other host it can run on and may
wait (its review options are "wait" and not "move"). It never covers a VM,
a volume's only healthy copy, a volume that keeps one copy, data kept on the
host or a drain blocker: those checks in homestead_power_jobs stay as they are.

The mark lives on the Deployment or StatefulSet, so it can be kept in git
beside the app. The app's page sets it on a Deployment, except for an app
Flux or Argo CD applies, which is set in git, as the update-mode switch says
(homestead_cluster_server.set_update_mode).
"""
import urllib.parse

import homestead_names as NAMES

SUFFIX = "host-restart"         # homestead.io/host-restart
STOP = "stop"
KINDS = {"Deployment": "deployments", "StatefulSet": "statefulsets"}


def key():
    return NAMES.key(SUFFIX)


def marked(annotations):
    """Whether an object's annotations say it may stop while its host restarts."""
    return str((annotations or {}).get(key()) or "").strip().lower() == STOP


def _path(kind, ns, name):
    q = lambda text: urllib.parse.quote(str(text), safe="")
    return f"/apis/apps/v1/namespaces/{q(ns)}/{KINDS[kind]}/{q(name)}"


def _may_wait_only(item):
    options = item.get("options") or []
    return item.get("kind") in KINDS and "wait" in options and "move" not in options


def mark(items, read, known=()):
    """Set "marked" on each review item (homestead_power_hold.candidates) the
    mark covers. Only those that can only wait are looked at: in known (the
    objects the review has listed already) first, else read one by one. One
    that cannot be read is left unmarked, for a person to decide."""
    listed = {(o.get("kind") or kind, (o.get("metadata") or {}).get("namespace"), (o.get("metadata") or {}).get("name")): o
              for kind, objects in (known or {}).items() for o in objects or ()}
    for item in items:
        if not _may_wait_only(item):
            continue
        obj = listed.get((item["kind"], item["ns"], item["name"]))
        try:
            obj = obj if obj is not None else read(_path(item["kind"], item["ns"], item["name"]))
        except Exception:
            continue
        if marked((obj.get("metadata") or {}).get("annotations")):
            item["marked"] = True
    return items


def covered(item):
    """Whether this review item may stop and wait with nobody there."""
    return bool(item.get("marked")) and _may_wait_only(item)


def names(hold):
    """ns/name of each item the mark covers, in the review's order."""
    return [f"{i['ns']}/{i['name']}" for i in hold or () if covered(i)]


def said(stopping):
    """The one line a review shows for them."""
    return "These apps stop while the host restarts: " + ", ".join(stopping) + "."


def _managed_message(ns, name, managed):
    where = f" ({managed['source']})" if managed.get("source") else ""
    line = f"{key()}: {STOP}"
    if managed.get("detected"):
        return (f"{ns}/{name} is applied by {managed['by']}{where}. "
                f"Set {line} in git, where {managed['by']} reads it")
    return (f"{ns}/{name} is marked as changed elsewhere ({managed['by']}). "
            f"Set {line} there, beside the app")


def set_mark(body):
    """The app page's switch: on writes the annotation, off removes it. An
    annotation only, so nothing restarts. Fenced on the version read."""
    import homestead_lifecycle as LC
    import homestead_updates as UPDATES
    import homestead_workloads as WORKLOADS
    ns, name = LC.dns_label(body.get("ns"), "namespace"), LC.dns_label(body.get("name"), "app name")
    WORKLOADS.guard_managed_smb(ns, name)
    stop = body.get("stop")
    if not isinstance(stop, bool):
        raise ValueError("stop must be true or false")
    dep = LC.kget(_path("Deployment", ns, name))
    if stop and UPDATES.managed_by(dep):
        raise ValueError(_managed_message(ns, name, UPDATES.managed_by(dep)))
    if stop and WORKLOADS.is_self(ns, name):
        raise ValueError("Homestead is never stopped for a host restart: it moves to another host")
    version = (dep.get("metadata") or {}).get("resourceVersion")
    LC.ksend("PATCH", _path("Deployment", ns, name),
             {"metadata": {"annotations": {key(): STOP if stop else None},
                           **({"resourceVersion": version} if version else {})}},
             ctype="application/merge-patch+json")
    import homestead_routes as ROUTER
    ROUTER.forget("wl", "ov")
    return {"ok": True, "stop": stop,
            "detail": f"{name} may stop while its host restarts" if stop else f"{name} waits for a person before its host restarts"}


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("POST", "/api/workloads/host-restart"): ("admin", lambda request: set_mark(request.body)),
}
