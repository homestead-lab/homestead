"""Registry update discovery and deterministic Kubernetes rollouts: the bound
state, the "updated by something else" marks, and the routes. The work lives
by feature in homestead_update_registry, homestead_update_checks and
homestead_update_rollouts (#623): read and replace their names there.


Only the Python standard library is used. Registry credentials are read from
the workload's Kubernetes imagePullSecrets and are never returned by the API or
written to the update history. Applied images are pinned by manifest digest so
rollback cannot accidentally re-pull a broken mutable tag.
"""
import homestead_names as NAMES
import json
import time
import urllib.error
import urllib.parse
import homestead_operations as OPS
import homestead_image_queue as IMAGE_QUEUE
import homestead_routes as ROUTER
import homestead_forced as FORCED
import homestead_read_deadline as DEADLINE

# The forced checks' answers (homestead_forced): forgotten when an image or the channel changes.
FORCED_KEYS = ("image-updates", "image-updates:homestead")


kget = ksend = None
DEFAULT_NS = "lab"
DATA_DIR = "/data"
SYSTEM_NAMESPACES = set()
SMB_NAMESPACE = "lab"
TRACKED = NAMES.key("update-sources")
PREVIOUS = NAMES.key("update-previous")
LAST_ACTION = NAMES.key("update-action")
# The digest each container last ran on, so a stopped workload can still be
# compared with the registry: without a pod there is nothing else to ask.
RAN = NAMES.key("ran-digests")
ROLLOUT_AT = NAMES.key("update-rollout-at")
# An administrator's mark that something else updates this app - plain CI,
# Renovate - where no GitOps tool leaves a marker of its own (#296).
MANAGED = NAMES.key("updates-managed")
# An admin's word that Homestead updates this app although Flux or Argo CD
# marks it (#1796): marks left behind after a move away from GitOps, or a
# label another tool also sets. The updated-elsewhere mark still wins.
HERE = NAMES.key("updates-here")


def bind(_kget, _ksend, default_ns="lab", data_dir="/data", system_namespaces=None, smb_namespace="lab", channel=None):
    global kget, ksend, DEFAULT_NS, DATA_DIR, SYSTEM_NAMESPACES, SMB_NAMESPACE, CHANNEL
    kget, ksend, DEFAULT_NS, DATA_DIR = _kget, _ksend, default_ns, data_dir
    SYSTEM_NAMESPACES = set(system_namespaces or ())
    SMB_NAMESPACE = smb_namespace
    CHANNEL = channel or (lambda: "prod")


# Which part of Homestead a Deployment is ("self", "nfs", ...), or "" for an
# app: set by the server. Homestead's own updates are counted apart from
# apps' - they have their own place on the top bar and under Settings › About.
PART = lambda ns, name: ""
CHANNEL = lambda: "prod"
VERSION = lambda: ""


def _managed_smb(ns, name):
    return ns == SMB_NAMESPACE and name in (NAMES.object_name("smb"), "samba")


def _suffix(key):
    return key.split("/", 1)[-1]


def _annotation(dep, key, default=""):
    return NAMES.annotation_of(dep.get("metadata", {}), _suffix(key), default)


def _write(annotations, key, value):
    annotations[key] = value


def managed_by(dep):
    """Who updates this app instead of Homestead, if anyone (#296): Flux and
    Argo CD by the marks they leave on what they apply, or an administrator's
    mark. {} when Homestead does, also when an admin has said so over
    Flux's or Argo CD's marks (HERE). An update made here would be undone at
    the owner's next sync, so Homestead keeps the notice and not the action."""
    own = str(_annotation(dep, MANAGED) or "").strip()
    if own:
        return {"by": own, "source": "", "detected": False}
    return {} if _here(dep) else _detected(dep)


def overridden(dep):
    """The Flux or Argo CD owner an admin's override sets aside, or {}."""
    if str(_annotation(dep, MANAGED) or "").strip() or not _here(dep):
        return {}
    return _detected(dep)


def _here(dep):
    return str(_annotation(dep, HERE) or "").strip().lower() == "true"


def _detected(dep):
    """Flux or Argo CD, by the marks they leave on what they apply, or {}."""
    meta = dep.get("metadata") or {}
    labels, annotations = meta.get("labels") or {}, meta.get("annotations") or {}
    for kind, group in (("Kustomization", "kustomize.toolkit.fluxcd.io"), ("HelmRelease", "helm.toolkit.fluxcd.io")):
        if labels.get(f"{group}/name"):
            where = "/".join(x for x in (labels.get(f"{group}/namespace", ""), labels[f"{group}/name"]) if x)
            return {"by": "Flux", "source": f"{kind} {where}", "detected": True}
    # Argo CD: its tracking annotation (<app>:<group>/<kind>:<ns>/<name>), or
    # the label it sets when told to track by label.
    tracking = str(annotations.get("argocd.argoproj.io/tracking-id") or "")
    app = tracking.split(":", 1)[0] if tracking else str(labels.get("argocd.argoproj.io/instance") or "")
    if app:
        return {"by": "Argo CD", "source": f"Application {app}", "detected": True}
    return {}


def managed_message(ns, name, managed):
    where = f" ({managed['source']})" if managed.get("source") else ""
    if managed.get("detected"):
        return (f"{ns}/{name} is updated by {managed['by']}{where}: a change made here would be undone at its next "
                f"sync. Change its image where {managed['by']} reads it")
    return (f"{ns}/{name} is marked as updated elsewhere ({managed['by']}): change its image there, or clear "
            "the mark under Image updates to update it here")


def set_managed(ns, name, by):
    """Mark an app as updated elsewhere (by: who, in a few words), or clear
    the mark with an empty by. A GitOps tool's own marks are not changed."""
    by = str(by or "").strip()
    if len(by) > 60 or any(ord(ch) < 32 for ch in by):
        raise ValueError("say who updates it in 60 characters or fewer")
    dep = kget(f"/apis/apps/v1/namespaces/{ns}/deployments/{name}")
    if not by and managed_by(dep).get("detected") and not str(_annotation(dep, MANAGED) or "").strip():
        raise ValueError(f"{ns}/{name} is managed by {managed_by(dep)['by']}, which Homestead detects. There is no mark to clear.")
    ksend("PATCH", f"/apis/apps/v1/namespaces/{ns}/deployments/{name}",
          {"metadata": {"annotations": {MANAGED: by or None}}}, ctype="application/merge-patch+json")
    CHECKS.invalidate()
    return {"ok": True, "ns": ns, "name": name,
            "managed": managed_by(kget(f"/apis/apps/v1/namespaces/{ns}/deployments/{name}"))}


def set_override(ns, name, here):
    """An admin's word that Homestead updates this app although Flux or Argo
    CD marks it (here True), or taking it back (False). The marks themselves
    are not changed: the tool that set them would put them back."""
    if not isinstance(here, bool):
        raise ValueError("here is true or false")
    path = f"/apis/apps/v1/namespaces/{ns}/deployments/{name}"
    dep = kget(path)
    if here and not _detected(dep):
        raise ValueError(f"{ns}/{name} has no Flux or Argo CD marks, so there is nothing to override.")
    # Written against what was read: marks changed since are seen again first.
    try:
        ksend("PATCH", path, {"metadata": {"resourceVersion": (dep.get("metadata") or {}).get("resourceVersion"),
                                           "annotations": {HERE: "true" if here else None}}},
              ctype="application/merge-patch+json")
    except urllib.error.HTTPError as error:
        if error.code == 409:
            raise ValueError(f"{name} changed while this was saved. Nothing was changed. Try again.") from error
        raise
    CHECKS.invalidate()
    dep = kget(path)
    return {"ok": True, "ns": ns, "name": name, "managed": managed_by(dep), "overridden": overridden(dep)}


def _annotation_json(dep, key):
    try:
        parsed = json.loads(_annotation(dep, key, "{}") or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


# node, image -> {"percent", "done_bytes", "total_bytes"}; bound by server.
pull_progress = None


# server.py's helpers the routes below call, bound by name (bind_routes):
# the update policy and the capacity review live there still.
ROUTE_NEEDS = ("guard_managed_smb", "_dns_name", "get_app_settings", "save_app_settings", "set_update_mode",
               "update_policy_status", "enforce_update_policy", "preview_image_update", "reviewed_image_update")


def bind_routes(helpers):
    missing = set(ROUTE_NEEDS) - set(helpers)
    if missing:
        raise TypeError("homestead_updates needs " + ", ".join(sorted(missing)))
    globals().update({name: helpers[name] for name in ROUTE_NEEDS})


def _report(request):
    force = (request.query.get("force") or ["0"])[0].lower() in ("1", "true", "yes")
    # Settings › Homestead checks Homestead's own parts, not every app.
    only = (request.query.get("only") or [""])[0] == "homestead"
    # The policy first, in the request's 15 s, so a cluster that does not
    # answer still ends it in time. Then no deadline: a scan asks every
    # registry, which takes longer than that with a few dozen apps, and the
    # cluster reads around it were refused with the report in hand (#1954).
    policy = update_policy_status()
    DEADLINE.lift()
    if not force:
        answer = CHECKS.report(False)
    elif only:
        answer = FORCED.run(FORCED_KEYS[1], CHECKS.homestead_report)
    else:
        answer = FORCED.run(FORCED_KEYS[0], lambda: CHECKS.report(True))
    answer = json.loads(json.dumps(answer))      # a copy: the forced answer is shared
    answer["policy"] = policy
    return answer


def _set_channel(request):
    settings = get_app_settings()
    settings["updates"]["channel"] = request.body.get("channel")
    saved = save_app_settings(settings)
    FORCED.forget(*FORCED_KEYS)
    return saved


def _set_managed(request):
    b = request.body
    # "here": the override (#1796). Setting an app aside from Flux or Argo CD
    # is an admin's call; the mark stays an operator's.
    if "here" in b and request.role != "admin":
        return ROUTER.Reply(403, {"error": "Only an admin can set Flux's or Argo CD's marks aside on an app.",
                                  "role": "admin"})
    ns, name = _dns_name(b.get("ns"), "namespace"), _dns_name(b.get("name"), "workload name")
    guard_managed_smb(ns, name)
    result = set_override(ns, name, b["here"]) if "here" in b else set_managed(ns, name, b.get("by"))
    ROUTER.forget("wl")
    return result


def _check_failed(error):
    return ROUTER.Reply(400, {"error": str(error), "image_check_failed": True})


def _preview(request):
    try:
        return preview_image_update(request.body)
    except ROLLOUTS.ImageCheckFailed as error:
        return _check_failed(error)


def _apply(request, action):
    """An update or a rollback, after its capacity review, followed as a job."""
    b = request.body
    guard_managed_smb(b.get("ns"), b.get("name"))
    if action == "update":
        enforce_update_policy(b)
    try:
        result = reviewed_image_update(b, action)
    except ROLLOUTS.ImageCheckFailed as error:
        return _check_failed(error)
    result["operation"] = OPS.start(
        "image-" + action, ("Update " if action == "update" else "Roll back ") + b["name"],
        {"kind": "Deployment", "name": b["name"], "namespace": b["ns"]},
        "/containers?" + urllib.parse.urlencode({"find": b["name"]}),
        {"namespace": b["ns"], "name": b["name"]})
    ROUTER.forget("wl", "ov"); CHECKS.refresh_soon(b["ns"], b["name"])
    FORCED.forget(*FORCED_KEYS)
    return result


# Its routes and who may use them (homestead_routes.py). server.py checks the
# target is an app before apply, rollback and preview get here.
ROUTES = {
    ("GET", "/api/image-updates"): ("viewer", _report),
    ("GET", "/api/image-updates/progress"): ("viewer", lambda request: ROLLOUTS.progress(request.query["ns"][0], request.query["name"][0])),
    # Read while a scan is in flight, so it needs no session cache
    # and must not be served from one.
    ("GET", "/api/image-updates/scan-progress"): ("viewer", lambda request: CHECKS.scan_progress()),
    ("POST", "/api/image-updates/mode"): ("operator", lambda request: set_update_mode(request.body)),
    ("POST", "/api/image-updates/channel"): ("admin", _set_channel),
    ("POST", "/api/image-updates/preview"): ("operator", _preview),
    ("POST", "/api/image-updates/queue"): ("operator", IMAGE_QUEUE.start),
    ("POST", "/api/image-updates/managed"): ("operator", _set_managed),
    ("POST", "/api/image-updates/apply"): ("operator", lambda request: _apply(request, "update")),
    ("POST", "/api/image-updates/rollback"): ("operator", lambda request: _apply(request, "rollback")),
}


# The parts (#623), imported last: each imports this module for what bind() sets.
import homestead_update_checks as CHECKS  # noqa: E402
import homestead_update_rollouts as ROLLOUTS  # noqa: E402
# What automatic updates reads through this module, which server.py hands it in
# bind() (its tests hand in a fake). Everything else is read, and replaced in
# tests, where it is defined.
from homestead_update_rollouts import _pod_containers, commit_prepared, prepare_rollback, prepare_update  # noqa: E402,F401
from homestead_update_checks import refresh_soon  # noqa: E402,F401
