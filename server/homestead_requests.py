"""Setting what apps reserve, many at once, from what they have used.

Edit offers one container's reservation from its week of use (homestead_usage).
On a cluster where most apps reserve nothing - 28 of 48 on the one in #347 -
that is an afternoon of dialogs, so this offers them together: a plan of each
container whose use suggests a different reservation, reviewed as a list,
then applied by a job one app at a time.

What is offered is what Homestead may change: a Deployment or StatefulSet
outside the system namespaces, not Homestead itself (its manifest sets its own
on every upgrade), and not one Flux or Argo CD applies - their next sync would
undo the change, so those get the YAML to commit instead. An app with less
than a day of readings is left out with the reason. A StatefulSet's row id
starts sts:, as in the priority job (homestead_priority), whose StatefulSet
rules this uses; it is never ticked by default, since its restart is slower
and it often holds a database.

Containers with no reservation at all are ticked; ones whose reservation only
differs from their use are offered unticked, since someone may have set them
on purpose. Each app restarts once, with all its containers' changes in one
rollout, and the next waits until it is running again. One that does not
come back within ten minutes a turn - a StatefulSet restarts one copy at a
time, a rolling Deployment maxSurge + maxUnavailable copies at a time - stops
the job, so a problem is looked at before more restarts follow; so does a
StatefulSet copy that no host takes, or that is not created again, for a
minute. A StatefulSet whose copies wait to be deleted (OnDelete, or a
partition at or above its copies) or that is stopped gets its new
reservation written and is not waited for: Homestead never deletes its pods.
"""
import copy
import datetime
import hashlib
import json
import re
import time
import urllib.error

import homestead_gitops as GITOPS
import homestead_kube as KUBE
import homestead_place as PLACE
import homestead_pod_resources as RESOURCES
import homestead_priority as PRIORITY

KIND = "set-requests"
MAX_APPS = 50
PER_COPY = 600                   # seconds a restart may take a turn: a StatefulSet's copy, a Deployment's (_waves)
UNPLACED_FOR = 60                # seconds a copy is unplaceable, or not created, before the job stops for it
SYSTEM = ("kube-", "cattle-", "harvester-", "longhorn-", "fleet-")

kget = ksend = None
usage = None                     # homestead_usage.summary
managed_by = lambda dep: {}      # homestead_updates.managed_by
own = ("", "")                   # Homestead's namespace and Deployment
system_ns = frozenset()
is_leader = lambda: True
# guard(deployment, namespace, role): raises PermissionError for an app that
# role may not change - management, service-account or host-privileged ones,
# as Edit refuses them (homestead_host_access). The job runs with no request
# behind it, so it checks as the person who started it.
guard = lambda dep, ns, role: None
operations = None                # homestead_operations: the job is one of its jobs


# What bind() puts back for an argument it is not given: the module's own default,
# not the last bind's (a test's fake must not outlive the test).
_UNBOUND = {"is_leader": is_leader, "guard": guard}


def bind(_kget, _ksend, _usage, _managed_by, _own, _system_ns, _is_leader=None, _guard=None, _operations=None):
    global kget, ksend, usage, managed_by, own, system_ns, is_leader, guard, operations
    kget, ksend, usage, managed_by, own, system_ns = _kget, _ksend, _usage, _managed_by, tuple(_own), frozenset(_system_ns)
    operations = _operations
    if operations:
        # Its jobs resume and cancel through the job list like every other.
        operations.RESOLVERS[KIND] = status
        operations.CANCELLERS[KIND] = (cancel_plan, cancel_run)
    is_leader = _is_leader if _is_leader else _UNBOUND["is_leader"]
    guard = _guard if _guard else _UNBOUND["guard"]


def _workloads():
    """("app", Deployment) and ("sts", StatefulSet) outside the system
    namespaces; no StatefulSets where their API answers 404."""
    sets = KUBE.get_optional(PRIORITY.STATEFULSETS, read=kget, missing=KUBE.GONE)
    sets = [] if sets is KUBE.GONE else sets.get("items", [])
    for kind, obj in ([("app", d) for d in kget("/apis/apps/v1/deployments").get("items", [])]
                      + [("sts", s) for s in sets]):
        ns = (obj.get("metadata") or {}).get("namespace", "")
        if ns in system_ns or ns.startswith(SYSTEM):
            continue
        yield kind, obj


def _shown(row_id):
    """A row as people read it: lab/postgres for sts:lab/postgres."""
    _, ns, name = PRIORITY._split(row_id)
    return f"{ns}/{name}"


# A namespace is a DNS label and a name a DNS subdomain: nothing that could
# reach a subresource (sts:lab/postgres/status) or another path.
NAMESPACE = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")
NAME = re.compile(r"[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?")


def _controller(obj):
    """The owner that runs it, such as a database operator: it would set
    the old reservation back and roll it again. None for none."""
    return next((o for o in (obj.get("metadata") or {}).get("ownerReferences") or [] if o.get("controller")), None)


def _at_once(sts):
    """How many copies a rolling StatefulSet replaces at a time
    (rollingUpdate.maxUnavailable, a count or a share of its copies rounded
    up, as the API documents it for StatefulSets; at least 1)."""
    value = (((sts.get("spec") or {}).get("updateStrategy") or {}).get("rollingUpdate") or {}).get("maxUnavailable")
    if isinstance(value, str) and value.endswith("%"):
        try:
            return max(1, -(-PRIORITY._replicas(sts) * int(value[:-1]) // 100))
        except ValueError:
            return 1
    try:
        return max(1, int(value or 1))
    except (TypeError, ValueError):
        return 1


def _left_alone(kind, obj):
    """Why Homestead leaves a StatefulSet's reservation to someone else, or
    "": one an operator runs, or one that replaces several copies at once."""
    if kind != "sts":
        return ""
    owner = _controller(obj)
    if owner:
        return f"{owner.get('kind', 'Its owner')} {owner.get('name', '')} manages it".replace("  ", " ")
    if PRIORITY._rolls(obj) and _at_once(obj) > 1:
        return f"It may replace {_at_once(obj)} copies at once"
    return ""


def _resources(container):
    res = container.get("resources") or {}
    return res.get("requests") or {}, res.get("limits") or {}


def _yaml(dep, changes, kind="app"):
    """The change as a patch to commit where Flux or Argo CD reads the app
    from. Containers are named, so it merges into the ones there. Items of a
    list carry no kind, so it is named here."""
    dep = {**dep, "kind": "StatefulSet" if kind == "sts" else "Deployment", "apiVersion": "apps/v1"}
    return GITOPS.document(dep, {"spec": {"template": {"spec": {"containers": [
        {"name": c["container"], "resources": {"requests": {"cpu": c["cpu"], "memory": c["memory"]}}} for c in changes]}}}})


def _changes(dep):
    """Each container of a Deployment or StatefulSet whose use suggests
    another reservation, and the reason when none can be offered."""
    meta = dep.get("metadata") or {}
    ns, name = meta.get("namespace", ""), meta.get("name", "")
    out, waiting = [], []
    pod_spec = ((dep.get("spec") or {}).get("template") or {}).get("spec") or {}
    tier = PRIORITY.tier_of(pod_spec)[0]
    for container in pod_spec.get("containers") or []:
        requests, limits = _resources(container)
        found = usage(ns, name, container.get("name", ""), requests, limits, tier=tier)
        suggest = found.get("suggest")
        if not suggest:
            waiting.append(found.get("why") or "no readings yet")
            continue
        if not suggest.get("differs"):
            continue
        out.append({"container": container.get("name", ""),
                    "cpu_now": str(requests.get("cpu", "")), "memory_now": str(requests.get("memory", "")),
                    # What it reserves in effect: Kubernetes takes a limit as
                    # the request where none is set.
                    "cpu_now_m": suggest.get("cpu_now_m") or 0, "memory_now_mi": suggest.get("memory_now_mi") or 0,
                    "from_limit": [r for r in ("cpu", "memory") if not requests.get(r) and limits.get(r)],
                    "cpu": suggest["cpu"], "memory": suggest["memory"], "capped": suggest.get("capped") or [],
                    # Kubernetes takes a limit as the request where none is set.
                    "missing": not (requests.get("cpu") or limits.get("cpu")) and not (requests.get("memory") or limits.get("memory")),
                    "lowers": bool(suggest.get("lowers")),
                    "cpu_p95_m": found.get("cpu_p95_m"), "mem_p95_mi": found.get("mem_p95_mi"),
                    "mem_max_mi": found.get("mem_max_mi"), "days": found.get("days"), "hours": found.get("hours")})
    return out, waiting


def plan(chosen=None, role=None):
    """Every app whose reservations its use would change, and every one left
    out with why. chosen names the apps ticked - by default those reserving
    nothing, at most MAX_APPS - and the review token covers exactly those.
    role: who asks; apps they may not change are left out, saying why."""
    apps, skipped = [], []
    found = list(_workloads())
    # A Deployment and a StatefulSet of one name share one record of use
    # (homestead_usage keys it by namespace, name and container).
    both = {(o["metadata"].get("namespace", ""), o["metadata"].get("name", "")) for k, o in found if k == "app"} & {
        (o["metadata"].get("namespace", ""), o["metadata"].get("name", "")) for k, o in found if k == "sts"}
    for kind, dep in found:
        meta = dep.get("metadata") or {}
        ns, name = meta.get("namespace", ""), meta.get("name", "")
        app_id = PRIORITY._row_id(kind, ns, name)
        changes, waiting = _changes(dep)
        if kind == "app" and (ns, name) == own:
            if changes:
                skipped.append({"id": app_id, "why": "Homestead's own reservations come from its manifest, which every upgrade applies again"})
            continue
        if changes and (ns, name) in both:
            skipped.append({"id": app_id, "why": SHARED_NAME})
            continue
        alone = _left_alone(kind, dep) if changes else ""
        if alone:
            skipped.append({"id": app_id, "why": f"{alone}. Set its reservation there." if alone.endswith("manages it")
                            else f"{alone}. Set its reservation in its manifest."})
            continue
        owner = managed_by(dep)
        if changes and owner:
            where = f" ({owner['source']})" if owner.get("source") else ""
            why = (f"{owner['by']} applies it{where} and would undo the change at its next sync. Commit this there instead."
                   if owner.get("detected") else f"Marked as updated by {owner['by']}. Make this change there.")
            skipped.append({"id": app_id, "why": why, "yaml": _yaml(dep, changes, kind)})
            continue
        if changes:
            try:
                guard(dep, ns, role)
            except PermissionError as error:
                skipped.append({"id": app_id, "why": str(error)})
                continue
        if changes:
            # A StatefulSet's replicas default to 1; a Deployment's count as before.
            apps.append({"id": app_id, "kind": kind, "ns": ns, "name": name, "changes": changes,
                         "missing": any(c["missing"] for c in changes),
                         "rolls": kind == "app" or PRIORITY._rolls(dep),
                         "replicas": PRIORITY._replicas(dep) if kind == "sts"
                         else int((dep.get("spec") or {}).get("replicas") or 0)})
        elif waiting and len(waiting) == len(PRIORITY._pod_spec(dep).get("containers") or []):
            skipped.append({"id": app_id, "why": waiting[0]})
    apps.sort(key=lambda a: (not a["missing"], a["id"]))
    # The default never ticks more than one run may change, nor a
    # StatefulSet: its restart is slower and often a database's, so a person
    # ticks it on purpose.
    chosen = set([a["id"] for a in apps if a["missing"] and a["kind"] == "app"][:MAX_APPS] if chosen is None else chosen)
    for app in apps:
        app["chosen"] = app["id"] in chosen
    return {"apps": apps, "skipped": sorted(skipped, key=lambda s: s["id"]), "max": MAX_APPS,
            "totals": _totals(apps), "review_token": review_token([a for a in apps if a["chosen"]])}


def _totals(apps):
    """What the ticked rows reserve before and after, once per copy: only the
    containers that change, "before" being what each reserves in effect (its
    limit where no request is set). A stopped row adds nothing; one whose
    copies wait to be deleted counts as it will be once they restart. Init
    containers are not counted: Kubernetes reserves the larger of the
    largest init container and the sum of the others, and the job changes
    no init container, so a pod whose init container is the larger
    reserves more than these figures say."""
    out = {"cpu_now_m": 0, "cpu_m": 0, "memory_now_mi": 0, "memory_mi": 0}
    for app in apps:
        if not app.get("chosen"):
            continue
        copies = int(app.get("replicas") or 0)
        for c in app["changes"]:
            out["cpu_m"] += copies * int(_quantity(c["cpu"], "cpu"))
            out["cpu_now_m"] += copies * int(c.get("cpu_now_m") or 0)
            out["memory_mi"] += copies * int(_quantity(c["memory"], "memory") // 2 ** 20)
            out["memory_now_mi"] += copies * int(c.get("memory_now_mi") or 0)
    return out


def review_token(apps):
    """What was reviewed: which containers get which reservation, and what
    each had then - so a reservation changed since by hand is not overwritten."""
    rows = sorted([a["id"], c["container"], c["cpu_now"], c["memory_now"], c["cpu"], c["memory"]]
                  for a in apps for c in a["changes"])
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:20]


FIELDS = ("container", "cpu_now", "memory_now", "cpu", "memory")


def reviewed(apps, token, role=None):
    """The changes a person reviewed, checked against the cluster now."""
    if not isinstance(apps, list) or not apps:
        raise ValueError("Choose at least one app")
    if len(apps) > MAX_APPS:
        raise ValueError(f"At most {MAX_APPS} apps at a time")
    for app in apps:
        if not isinstance(app, dict) or not isinstance(app.get("id"), str) or "/" not in app["id"] \
                or not isinstance(app.get("changes"), list) or not app["changes"] \
                or any(not isinstance(c, dict) or not all(isinstance(c.get(k), str) for k in FIELDS) for c in app["changes"]):
            raise ValueError("Review the reservations again")
        _, ns, name = PRIORITY._split(app["id"])
        if not NAMESPACE.fullmatch(ns) or not NAME.fullmatch(name):
            raise ValueError("Review the reservations again")
        # The token only proves the list is the one reviewed; what is sent
        # must still be a reservation Kubernetes can read.
        for c in app["changes"]:
            if not _quantity(c["cpu"], "cpu") or not _quantity(c["memory"], "memory"):
                raise ValueError(f"{app['id']}: {c['container']} has no readable reservation. Review again.")
    if review_token(apps) != token:
        raise ValueError("The reservations differ from the review. Review them again.")
    out = []
    for app in apps:
        kind, ns, name = PRIORITY._split(app["id"])
        if kind not in ("app", "sts"):
            raise ValueError("Review the reservations again")
        changes = [{k: c[k] for k in FIELDS} for c in app["changes"]]
        # Room is weighed when its turn comes: the cluster moves meanwhile,
        # and one app without room should not hold back the rest.
        check(ns, name, changes, role, fit=False, kind=kind)
        out.append({"id": app["id"], "kind": kind, "ns": ns, "name": name, "changes": changes})
    return out


SHARED_NAME = ("A Deployment and a StatefulSet share this name, and Homestead keeps one "
               "record of use for both, so neither suggestion can be trusted")


def check(ns, name, changes, role=None, fit=True, kind="app", seen=None):
    """One app as it is now: still one Homestead - and the person who asked -
    may change, and each container still reserving what it did when reviewed,
    so a reservation set by hand since is not overwritten. Returns "applied"
    when every container already has the new reservation: a change sent
    whose answer was lost is waited for, not counted as skipped. A limit
    lowered since below the new reservation is refused here, saying so,
    rather than sent for Kubernetes to refuse. kind: "app" for a Deployment,
    "sts" for a StatefulSet. seen, a dict, gets the resourceVersion read, for
    the write to carry, and the object as read ("object")."""
    app_id = f"{ns}/{name}"
    try:
        dep = kget(PRIORITY._path(kind, ns, name))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise ValueError(f"{app_id} is gone")
        raise
    if seen is not None:
        seen["resourceVersion"] = (dep.get("metadata") or {}).get("resourceVersion")
        seen["object"] = dep
    if (kind == "app" and (ns, name) == own) or ns in system_ns or ns.startswith(SYSTEM) or managed_by(dep):
        raise ValueError(f"{app_id} is not one Homestead changes")
    # One of the other kind made under its name since the review: their use is
    # kept as one, as plan() leaves such a pair out.
    if KUBE.get_optional(PRIORITY._path("app" if kind == "sts" else "sts", ns, name), read=kget) is not None:
        raise ValueError(f"{SHARED_NAME}. It was left as it is")
    alone = _left_alone(kind, dep)
    if alone:
        raise ValueError(f"{alone.replace(' manages it', f' manages {app_id}')}, so it was left as it is"
                         if alone.endswith("manages it") else f"{app_id}: {alone[0].lower()}{alone[1:]}, so it was left as it is")
    guard(dep, ns, role)
    containers = {c.get("name"): c for c in PRIORITY._pod_spec(dep).get("containers") or []}
    now, limits = [], []
    for change in changes:
        container = containers.get(change["container"])
        if not container:
            raise ValueError(f"{app_id} has no container {change['container']} now")
        requests, limit = _resources(container)
        now.append((str(requests.get("cpu", "")), str(requests.get("memory", ""))))
        limits.append(limit)
    if all(_same(n[0], c["cpu"], "cpu") and _same(n[1], c["memory"], "memory") for n, c in zip(now, changes)):
        return "applied"
    if not all(_same(n[0], c["cpu_now"], "cpu") and _same(n[1], c["memory_now"], "memory") for n, c in zip(now, changes)):
        raise ValueError(f"{app_id}'s reservations changed since the review")
    for change, limit in zip(changes, limits):
        for r in ("cpu", "memory"):
            if limit.get(r) and _quantity(change[r], r) > _quantity(limit[r], r):
                raise ValueError(f"{app_id}: {change['container']}'s {'CPU' if r == 'cpu' else 'memory'} limit is now "
                                 f"{limit[r]}, below the new reservation {change[r]}. Review again.")
    if fit:
        spec = dep.get("spec") or {}
        copies = PRIORITY._replicas(dep) if kind == "sts" else int(spec.get("replicas") or 0)
        # One already rolling out, failing or paused would not settle, and the
        # new reservation would be blamed for it: it is left, saying why.
        if kind == "app" and spec.get("paused"):
            raise ValueError(f"{app_id} is paused. Resume it, then review again.")
        # A StatefulSet whose copies wait to be deleted, or a stopped one, may
        # stay on an older revision for good: it only has to be ready.
        if not (_settled(ns, name, kind) if kind == "app" or (copies and PRIORITY._rolls(dep)) else _ready(dep)):
            raise ValueError(f"{app_id} is not running as it should now (rolling out, or not ready). It was left as it is.")
        # A stopped app takes its new reservation when it next starts; it
        # needs no room now.
        if copies:
            room(dep, changes, kind)
    return "ready"


def _quantity(text, resource):
    try:
        return RESOURCES.quantity(text, resource) if str(text or "").strip() else 0
    except (TypeError, ValueError):
        return 0


def _same(a, b, resource):
    """Two quantities the same however written: the API gives back 1Gi for
    1024Mi, and 1 for 1000m."""
    return (not str(a or "").strip() and not str(b or "").strip()) or (
        bool(str(a or "").strip()) and bool(str(b or "").strip()) and _quantity(a, resource) == _quantity(b, resource))


def room(dep, changes, kind="app"):
    """Whether a host the app may run on can take its pod with the new
    reservation: raising one where none has the room leaves the new pod
    Pending - and a Recreate app down. Only the hosts its node name,
    nodeSelector, required affinity and their taints allow are weighed - an
    app pinned to one full host has no room, however empty the others are -
    and reservations only, as the scheduler counts them. A StatefulSet's
    copies are weighed where they run: each copy is taken to stay on its host
    (exact when its volume is local to it), and every copy replaced keeps the
    larger reservation, so each host needs room for all its copies at the new
    one. A copy not on a host yet is refused rather than guessed. A Recreate
    Deployment starts all its copies at once, so the hosts it may use need
    room for every copy between them (a rule keeping its copies on separate
    hosts is not weighed)."""
    spec = copy.deepcopy(((dep.get("spec") or {}).get("template") or {}).get("spec") or {})
    for container in spec.get("containers") or []:
        for change in changes:
            if container.get("name") == change["container"]:
                container.setdefault("resources", {})["requests"] = {
                    **((container.get("resources") or {}).get("requests") or {}), "cpu": change["cpu"], "memory": change["memory"]}
    need = {r: RESOURCES.pod_request(spec, r) for r in ("cpu", "memory")}
    meta = dep.get("metadata") or {}
    recreate = ((dep.get("spec") or {}).get("strategy") or {}).get("type") == "Recreate"
    booked, mine, copies, overhead = {}, {}, {}, {}
    for pod in kget("/api/v1/pods").get("items", []):
        node, pmeta = (pod.get("spec") or {}).get("nodeName"), pod.get("metadata") or {}
        if (pod.get("status") or {}).get("phase") in ("Succeeded", "Failed"):
            continue
        ours = kind == "sts" and pmeta.get("namespace") == meta.get("namespace") and any(
            o.get("kind") == "StatefulSet" and o.get("name") == meta.get("name") for o in pmeta.get("ownerReferences") or [])
        if ours and not node:
            raise ValueError(f"{pmeta.get('name', 'a copy')} is not on a host yet, so the room for its copies cannot be weighed")
        if not node:
            continue
        used = {r: RESOURCES.pod_request(pod.get("spec") or {}, r) for r in need}
        if ours:
            copies[node] = copies.get(node, 0) + 1
            # A RuntimeClass's overhead is set on the pod, not the template:
            # each new copy will carry it too.
            for r in need:
                overhead[r] = max(overhead.get(r, 0), RESOURCES.quantity(((pod.get("spec") or {}).get("overhead") or {}).get(r), r))
        # A Recreate rollout removes the old pod first, giving its room back:
        # a pod of this Deployment's ReplicaSet, named after it and the pod
        # template's hash - not app-worker's beside app.
        hash_ = (pmeta.get("labels") or {}).get("pod-template-hash")
        if recreate and hash_ and pmeta.get("namespace") == meta.get("namespace") and any(
                o.get("kind") == "ReplicaSet" and o.get("name") == f"{meta.get('name', '')}-{hash_}"
                for o in pmeta.get("ownerReferences") or []):
            mine[node] = {r: mine.get(node, {}).get(r, 0) + used[r] for r in need}
        elif ours:
            mine[node] = {r: mine.get(node, {}).get(r, 0) + used[r] for r in need}
        booked[node] = {r: booked.get(node, {}).get(r, 0) + used[r] for r in need}
    nodes = kget("/api/v1/nodes").get("items", [])
    if copies:
        if not spec.get("overhead"):
            need = {r: need[r] + overhead.get(r, 0) for r in need}
        _room_where_copies_run(spec, nodes, need, booked, mine, copies)
        return
    # A Recreate rollout stops every old pod, then starts all its copies at
    # once: they all need room, on one host or spread over several. A rolling
    # one replaces a few at a time while the rest run, so one has to fit.
    want = max(1, int((dep.get("spec") or {}).get("replicas") or 1)) if recreate else 1
    frees, fits = [], 0
    for node in nodes:
        name, status = node["metadata"]["name"], node.get("status") or {}
        ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in status.get("conditions") or [])
        if not ready or (node.get("spec") or {}).get("unschedulable") or not PLACE.may_run_on(spec, node):
            continue
        alloc = status.get("allocatable") or {}
        free = {r: RESOURCES.quantity(alloc.get(r), r) - booked.get(name, {}).get(r, 0) + mine.get(name, {}).get(r, 0) for r in need}
        frees.append(free)
        fits += min(_takes(free[r], need[r], want) for r in need)
        if fits >= want:
            return
    if not frees:
        raise ValueError("no host it may run on takes apps now. Its pins, selectors or the hosts' taints rule them out")
    # What runs out: memory or CPU when that one alone leaves copies without
    # a host; both when both do, or when only the two together do (hosts with
    # memory to spare lack CPU, and the other way round).
    short = [r for r in ("memory", "cpu") if sum(_takes(f[r], need[r], want) for f in frees) < want]
    mib = f"{need['memory'] // 2 ** 20} MiB"
    if len(short) != 1:
        each = f"{mib} of memory and {_cpu_words(need['cpu'])}"
        if fits:
            raise ValueError(f"the hosts it can run on have room for {fits} of its {want} copies. It restarts all its "
                             f"copies at once, and each needs {each} on one host.")
        raise ValueError(f"no host it can run on has room for both its new memory and CPU reservations. "
                         f"It needs {each} on one host.")
    r = short[0]
    say = (lambda b: f"{b // 2 ** 20} MiB") if r == "memory" else _cpu_words
    if fits:
        raise ValueError(f"the hosts it can run on have room for {fits} of its {want} copies. It restarts all its "
                         f"copies at once, and each needs {say(need[r])}{' of memory' if r == 'memory' else ''}.")
    raise ValueError(f"no host it can run on has room for its new {'' if r == 'memory' else 'CPU '}reservation of "
                     f"{say(need[r])}. The most any of them has free is {say(max(0, max(f[r] for f in frees)))}.")


def _takes(free, need, want):
    """How many copies needing need fit in free, of one resource: want when it
    needs none (it does not limit them), none when the host is already over."""
    if free < 0:
        return 0
    return free // need if need else want


def _room_where_copies_run(spec, nodes, need, booked, mine, copies):
    """Each host running copies still takes them back - ready, not cordoned,
    and allowed by its taints and the copies' pins - and has room for all of
    them at the new reservation: what is free there, plus what they hold now."""
    by_name = {n["metadata"]["name"]: n for n in nodes}
    alloc = {name: (n.get("status") or {}).get("allocatable") or {} for name, n in by_name.items()}
    for host, count in sorted(copies.items()):
        if host not in alloc:
            raise ValueError(f"{host}, where a copy runs, could not be read, so its room cannot be weighed")
        node = by_name[host]
        if not any(c.get("type") == "Ready" and c.get("status") == "True" for c in (node.get("status") or {}).get("conditions") or []):
            why = f"{host} is not ready."
        elif (node.get("spec") or {}).get("unschedulable"):
            why = f"{host} takes no new apps (cordoned)."
        elif not PLACE.may_run_on(spec, node):
            why = f"{host} no longer takes its copies (a taint or a pin rules them out)."
        else:
            why = ""
        if why:
            raise ValueError(f"{why} A copy replaced there could not come back.")
        for r in ("memory", "cpu"):
            free = RESOURCES.quantity(alloc[host].get(r), r) - booked.get(host, {}).get(r, 0) + mine.get(host, {}).get(r, 0)
            if free < count * need[r]:
                say = (lambda b: f"{b // 2 ** 20} MiB") if r == "memory" else _cpu_words
                copies_there = f"{count} cop{'y' if count == 1 else 'ies'}"
                at = f"the new {'' if r == 'memory' else 'CPU '}reservation of {say(need[r])}"
                raise ValueError(f"{host} has no room for its {copies_there} at {at}. They need "
                                 f"{say(count * need[r])} there, and {say(max(0, free))} is free for them.")


def _fence(value, replicas, round_up):
    """maxSurge or maxUnavailable as a number of copies, resolved as
    Kubernetes does: a count as it is, a share of the copies rounded up for
    maxSurge and down for maxUnavailable. One it could not read counts as
    none, which only makes the wait longer."""
    if isinstance(value, str) and value.endswith("%"):
        try:
            share = replicas * int(value[:-1])
        except ValueError:
            return 0
        return max(0, -(-share // 100) if round_up else share // 100)
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _waves(dep):
    """How many turns a Deployment's restart takes: a rolling one replaces
    maxSurge + maxUnavailable copies at a time (25% each unless set; when
    both come to none Kubernetes still lets one go), a Recreate one all at
    once."""
    spec = dep.get("spec") or {}
    replicas = max(1, int(spec.get("replicas") or 1))
    strategy = spec.get("strategy") or {}
    if strategy.get("type") == "Recreate":
        return 1
    rolling = strategy.get("rollingUpdate") or {}
    at_once = (_fence(rolling.get("maxSurge", "25%"), replicas, True)
               + _fence(rolling.get("maxUnavailable", "25%"), replicas, False))
    return -(-replicas // max(1, at_once))


def _cpu_words(m):
    """Millicores as the dialog and Edit say them: a share of a core under
    one, cores from one."""
    if m >= 1000:
        cores = round(m / 1000, 2)
        return f"{cores:g} core{'' if cores == 1 else 's'}"
    return f"{round(m / 10, 1):g}% of a core"


# --------------------------------------------------------------- the job
def _ready(obj):
    """A StatefulSet seen by its controller with every copy ready, whatever
    revision its copies run."""
    status, meta = obj.get("status") or {}, obj.get("metadata") or {}
    return (int(status.get("observedGeneration") or 0) >= int(meta.get("generation") or 0)
            and int(status.get("readyReplicas") or 0) == int(status.get("replicas") or 0) == PRIORITY._replicas(obj))


def _settled(ns, name, kind="app", dep=None):
    """Whether its restart is over: every copy updated and ready. A
    StatefulSet also on its new revision, as homestead_priority._settled
    judges it - a partitioned one only above its partition. dep: the object
    as just read, else it is read here."""
    dep = dep if dep is not None else kget(PRIORITY._path(kind, ns, name))
    status, spec, meta = dep.get("status") or {}, dep.get("spec") or {}, dep.get("metadata") or {}
    if kind == "sts":
        if int(status.get("observedGeneration") or 0) < int(meta.get("generation") or 0):
            return False
        want, partition = PRIORITY._replicas(dep), PRIORITY._partition(dep)
        if partition > 0:
            return int(status.get("updatedReplicas") or 0) >= want - partition and _ready(dep)
        return (status.get("currentRevision") == status.get("updateRevision")
                and int(status.get("updatedReplicas") or 0) == want and _ready(dep))
    want = int(spec.get("replicas") or 0)
    return (int(status.get("observedGeneration") or 0) >= int(meta.get("generation") or 0)
            and int(status.get("updatedReplicas") or 0) == want
            and int(status.get("readyReplicas") or 0) == want
            and int(status.get("replicas") or 0) == want)


def patch(app, version=None):
    """All of one app's containers in one change, so it restarts once. A
    StatefulSet's carries the resourceVersion check() read (version), so one
    changed since is refused (409) rather than overwritten. A Deployment's
    carries none, as before."""
    containers = [{"name": c["container"], "resources": {"requests": {"cpu": c["cpu"], "memory": c["memory"]}}}
                  for c in app["changes"]]
    body = {"spec": {"template": {"spec": {"containers": containers}}}}
    if app.get("kind") == "sts" and version:
        ksend("PATCH", PRIORITY._path("sts", app["ns"], app["name"]), {"metadata": {"resourceVersion": version}, **body},
              ctype="application/strategic-merge-patch+json")
        return
    ksend("PATCH", PRIORITY._path(app.get("kind", "app"), app["ns"], app["name"]), body,
          ctype="application/strategic-merge-patch+json")


def status(item):
    ref = item["ref"]
    apps, i, done, sets = ref["apps"], ref.get("index", 0), ref.get("done", 0), ref.get("done_sts", 0)
    if i >= len(apps):
        skipped = ref.get("skipped") or []
        head = f"Set reservations on {PRIORITY._named(done - sets, sets)}" if done else "Nothing was changed"
        return "succeeded", 100, head + (f"; left {len(skipped)}: " + "; ".join(skipped[:4]) if skipped else "")
    app = apps[i]
    # A job queued before StatefulSets were offered has no kind: Deployments.
    kind, shown = app.get("kind", "app"), _shown(app["id"])
    progress = int(100 * i / max(1, len(apps)))
    if not is_leader():
        return "running", progress, item.get("message") or f"Setting {shown}"
    stage, now = ref.get("stage", "apply"), time.time()
    if stage == "apply":
        try:
            seen = {}
            if check(app["ns"], app["name"], app["changes"], ref.get("role"), kind=kind, seen=seen) == "ready":
                patch(app, seen.get("resourceVersion"))
            # As it is now: a StatefulSet's pods are never deleted to apply it.
            sts = kget(PRIORITY._path(kind, app["ns"], app["name"])) if kind == "sts" else None
        except (ValueError, PermissionError, urllib.error.HTTPError) as error:
            # Refused - a limit lowered below the new reservation, no room,
            # or changed or gone since the review: this app is left, the
            # rest go on.
            if isinstance(error, urllib.error.HTTPError) and error.code not in (403, 404, 409, 422):
                raise
            if isinstance(error, urllib.error.HTTPError) and error.code == 409 and kind == "sts":
                why = f"{shown} changed since the review"     # its resourceVersion moved on since check() read it
            else:
                why = _refused(error) if isinstance(error, urllib.error.HTTPError) else str(error)
            ref.setdefault("skipped", []).append(f"{shown}: {why[:160]}")
            ref.update(index=i + 1)
            return "running", progress, f"Skipped {shown}: {why[:160]}"
        limit = PER_COPY * _waves(seen.get("object") or {}) if kind == "app" else PER_COPY
        if sts is not None:
            if PRIORITY._replicas(sts) == 0 or not PRIORITY._rolls(sts):
                # Nothing restarts now: stopped, or its copies wait to be deleted.
                ref.update(index=i + 1, done=done + 1, done_sts=sets + 1)
                return "running", int(100 * (i + 1) / len(apps)), (
                    f"{shown} is stopped. It uses the new reservation when it next starts." if PRIORITY._replicas(sts) == 0
                    else f"{shown} takes its new reservation when its copies next start.")
            limit = PER_COPY * max(1, PRIORITY._replicas(sts))   # it restarts its copies in turn
        ref.update(stage="rolling", started=now, limit=limit)
        return "running", progress, (f"Setting {shown} ({i + 1} of {len(apps)}). It restarts"
                                     + (" one copy at a time." if kind == "sts" else "."))
    if stage == "rolling":
        obj = kget(PRIORITY._path(kind, app["ns"], app["name"])) if kind == "sts" else None
        if _settled(app["ns"], app["name"], kind, obj):
            ref.update(index=i + 1, stage="apply", done=done + 1)
            if kind == "sts":
                ref["done_sts"] = sets + 1
            copies, held = PRIORITY._replicas(obj) if obj else 0, PRIORITY._partition(obj) if obj else 0
            if 0 < held < copies:
                # A partition: the copies below it keep the old reservation.
                return "running", int(100 * (i + 1) / len(apps)), (
                    f"{shown} is running with its new reservations on {copies - held} of its {copies} copies. "
                    f"The other {held} {'keeps' if held == 1 else 'keep'} the old one until "
                    f"{'it next starts' if held == 1 else 'they next start'}.")
            return "running", int(100 * (i + 1) / len(apps)), f"{shown} is running with its new reservations"
        limit = ref.get("limit", PER_COPY)
        before = f"The rest were not changed. Set {done} before it. It reserved {_before(app)} before."
        pods = []
        if kind == "sts":
            # A copy that cannot start holds the rollout: putting the old
            # reservation back is not enough, the stuck copy must go too.
            read = _copies(app["ns"], app["name"])
            pods = read or []
            stuck = next((_unplaced(p, obj, now) for p in pods if _unplaced(p, obj, now)), None)
            if stuck:
                return "failed", progress, (f"{shown} cannot restart: no host would take its copy {stuck}. "
                                            f"{before} {_put_back(app, stuck, alone=True)}")
            # A copy deleted for the update and not created again: a quota, a
            # LimitRange or a webhook refused the new pod, so nothing is
            # Pending. Pods that could not be read prove nothing either way.
            gone = _absent(obj, app["name"], pods) if read is not None else None
            if gone != (ref.get("missing") or {}).get("copy"):
                ref.pop("missing", None)
                if gone:
                    ref["missing"] = {"copy": gone, "since": now}
            elif gone and now - ref["missing"]["since"] >= UNPLACED_FOR:
                return "failed", progress, (
                    f"{shown} cannot restart: its copy {gone} was not created again within a minute, so Kubernetes "
                    f"may have refused it (a quota, a limit range or a policy). Its events in Containers say why. "
                    f"{before} If the new reservation is the cause, {_put_back(app)}. "
                    f"The StatefulSet then creates {gone} again.")
        if now - ref.get("started", now) > limit:
            # Stop rather than restart more: one that did not come back is
            # looked at first. It keeps its new reservation, so what it had
            # is said, to set back if that is the cause: in Edit, which opens
            # Deployments only, or in a StatefulSet's manifest. A database may
            # replay its log for longer than the limit, so it is not assumed.
            if kind == "sts":
                down = next((p for p in sorted(pods, key=_ordinal, reverse=True) if not _pod_ready(p)), None)
                last = (f"Its copy {down['metadata']['name']} is not running. If the new reservation is the cause, "
                        f"{_put_back(app, down['metadata']['name'])}" if down
                        else f"Check its copies in Containers. If the new reservation is the cause, {_put_back(app)}.")
                return "failed", progress, f"{shown} did not come back within {limit // 60} minutes. {before} {last}"
            return "failed", progress, (f"{shown} did not come back within {limit // 60} minutes. {before} Check its events "
                                        f"in Containers, and set that back in Edit if the new reservation is the cause.")
        return "running", progress, f"Waiting for {shown} to restart ({i + 1} of {len(apps)})"
    return "failed", progress, "Unknown step. The rest were not changed."


def _copies(ns, name):
    """A StatefulSet's pods, from its namespace's list; None when that list
    cannot be read (the wait goes on, and its limit still holds)."""
    try:
        items = kget(f"/api/v1/namespaces/{ns}/pods").get("items", [])
    except urllib.error.HTTPError:
        return None
    return [p for p in items if any(o.get("kind") == "StatefulSet" and o.get("name") == name
                                    for o in (p.get("metadata") or {}).get("ownerReferences") or [])]


def _pod_ready(pod):
    return any(c.get("type") == "Ready" and c.get("status") == "True" for c in (pod.get("status") or {}).get("conditions") or [])


def _ordinal(pod):
    """A copy's number: postgres-10 after postgres-9."""
    tail = (pod.get("metadata") or {}).get("name", "").rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else -1


def _unplaced(pod, sts, now):
    """The pod's name when it is a copy at the new revision that the
    scheduler has found no host for, for UNPLACED_FOR seconds or more, else
    None. A copy preempting others (nominatedNodeName) is about to be placed,
    and a condition without a time cannot be judged: both are waited for."""
    status = pod.get("status") or {}
    new = ((pod.get("metadata") or {}).get("labels") or {}).get("controller-revision-hash") == ((sts or {}).get("status") or {}).get("updateRevision")
    if not new or status.get("phase") != "Pending" or status.get("nominatedNodeName"):
        return None
    for c in status.get("conditions") or []:
        if c.get("type") == "PodScheduled" and c.get("status") == "False" and c.get("reason") == "Unschedulable":
            try:
                since = datetime.datetime.fromisoformat(str(c.get("lastTransitionTime"))).timestamp()
            except ValueError:
                return None
            return pod["metadata"].get("name") if now - since >= UNPLACED_FOR else None
    return None


def _absent(sts, name, pods):
    """The first copy the StatefulSet should have and has no pod for, by its
    number (spec.ordinals.start onwards), or None."""
    spec = (sts or {}).get("spec") or {}
    first = int((spec.get("ordinals") or {}).get("start") or 0)
    have = {(p.get("metadata") or {}).get("name") for p in pods}
    return next((f"{name}-{n}" for n in range(first, first + PRIORITY._replicas(sts or {})) if f"{name}-{n}" not in have), None)


def _put_back(app, pod=None, alone=False):
    """How to undo the new reservation. Setting a manifest back only helps
    where it named one: applying a manifest with no reservation leaves the
    one the job added. pod: the copy to delete so it starts again. alone: a
    sentence of its own, not one after "If the new reservation is the cause"."""
    had = [c[k] for c in app["changes"] for k in ("cpu_now", "memory_now")]
    it, old = ("the new reservation", "the old reservation") if alone else ("it", "the old one")
    if all(had):
        undo, after = f"set {old} back in its manifest", "so it starts with it"
    elif not any(had):
        undo, after = (f"remove {it} from the StatefulSet itself (applying a manifest without one leaves it in place)",
                       "so it starts again")
    else:
        undo, after = ("set the old values back in its manifest and remove the others from the StatefulSet itself "
                       "(applying a manifest without them leaves them in place)", "so it starts again")
    text = f"{undo}, then delete {pod} {after}." if pod else undo
    return text[0].upper() + text[1:] if alone else text


def _refused(error):
    """Kubernetes' own reason for refusing a change, where it gave one."""
    try:
        message = json.loads(error.read() or b"{}").get("message") or ""
    except (ValueError, OSError, AttributeError):
        message = ""
    return f"Kubernetes refused it ({error.code}{': ' + message if message else ''})"


def _before(app):
    """What each container reserved before the change, in Edit's words."""
    return "; ".join(f"{c['container']}: CPU {c['cpu_now'] or 'none'}, memory {c['memory_now'] or 'none'}"
                     for c in app["changes"])


def cancel_plan(item):
    return {"mode": "stop", "action": "Stop setting reservations",
            "undo": ["No more apps are changed"],
            "keeps": ["An app already restarting finishes with its new reservations, or stays as it is if a copy cannot start",
                      "Apps already changed keep their new reservations"], "needs": "operator"}


def cancel_run(work, chosen):
    ref = work.get("ref") or {}
    done, sets = ref.get("done", 0), ref.get("done_sts", 0)
    return f"Stopped after setting {PRIORITY._named(done - sets, sets)}"


def start(body, role=None):
    """The job for the apps a person reviewed, checked against the cluster
    now; role is theirs, and each app is checked for them again as it is
    changed. Refused while another such job runs, or without the restarts
    confirmed."""
    running = next((i for i in operations.snapshot() if i.get("kind") == KIND
                    and i.get("status") not in operations.TERMINAL), None)
    if running:
        raise ValueError("Reservations are already being set. Follow it in Jobs.")
    if (body or {}).get("restart") is not True:
        raise ValueError("A new reservation restarts each app. Confirm the restarts.")
    apps = reviewed(body.get("apps"), body.get("review_token"), role)
    sets = sum(1 for a in apps if a["kind"] == "sts")
    return {"operation": operations.start(KIND, f"Set reservations on {PRIORITY._named(len(apps) - sets, sets)}",
                                          {"kind": "Deployment", "name": "reservations"}, "/containers",
                                          {"apps": apps, "index": 0, "done": 0, "stage": "apply", "role": role},
                                          "Starting with the first app")}


ROUTES = {
    ("GET", "/api/workloads/requests/plan"): ("viewer", lambda request: plan(
        [a for a in request.query["chosen"][0].split(",") if a] if request.query.get("chosen") else None, request.role)),
    ("POST", "/api/workloads/requests"): ("operator", lambda request: start(request.body, request.role)),
}
