"""Containers: the list, an app's edit form, its logs, and what is done to one
from its card - scale, restart, edit, move to another host.

server.py used to answer all of this in place (#363). The routes are declared
here now; the helpers they still share with server.py's other code are bound
by name (bind), so a test that replaces one in server.py replaces it here too.
"""
import copy
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import homestead_affinity as AFFINITY
import homestead_alerts as ALERTS
import homestead_auth as AUTH
import homestead_autoupdate as AUTOUPDATE
import homestead_capacity_review as CAPACITY_REVIEW
import homestead_copy_job as COPY_JOB
import homestead_env_secrets as ENVSEC
import homestead_failover as FAILOVER
import homestead_gitops as GITOPS
import homestead_host_restart as HOST_RESTART
import homestead_group_tiers as GROUPS
import homestead_hardware as HW
import homestead_kube_metrics as KUBE_METRICS
import homestead_host_access as HOSTACCESS
import homestead_icons as ICONS
import homestead_lan as LAN
import homestead_kube as KUBE
import homestead_lifecycle as LC
import homestead_workload_edit as WORKLOAD_EDIT
import homestead_logsearch as LOGSEARCH
import homestead_names as NAMES
import homestead_network_services as SVC
import homestead_network_inventory as INV
import homestead_operations as OPS
import homestead_outage as OUTAGE
import homestead_value_masks as MASKS
import homestead_log_view as LOG_VIEW
import homestead_place as PLACE
import homestead_priority as PRIORITY
import homestead_privileges as PRIV
import homestead_read_deadline as DEADLINE
import homestead_rename as RENAME
import homestead_restore_test as RESTORE_TEST
import homestead_restart_hold as RESTART
import homestead_restructure as RESTRUCTURE
import homestead_rollout_capacity as ROLLOUT_CAPACITY
import homestead_routes as ROUTER
import homestead_schedules as SCHEDULES
import homestead_shared as SHARED
import homestead_start_order as START_ORDER
import homestead_topology as TOPOLOGY
import homestead_updates as UPDATES
import homestead_update_rollouts as ROLLOUTS
import homestead_usage as USAGE

# server.py's helpers this module calls, bound by name at start.
NEEDS = ("kget", "ksend", "workload_start_plan", "scale_workload", "restart_workload",
         "guard_managed_smb", "guard_self", "_dns_name", "get_app_settings", "apply_reviewed_edit",
         "logsearch_read", "raw_get", "rollout_review_context", "hardware_device_paths", "is_self", "is_managed_smb",
         "is_managed_nfs", "homestead_part", "own_group", "pod_container_rows", "parse_cpu", "parse_mem",
         "age_secs", "display_icon", "_pull_progress", "_service_listeners")
# And its values: the API server, where apps go by default, where
# logos are kept, and which namespaces are the platform's own.
API = TOKEN = CTX = None
DEFAULT_NS = "lab"
DATA_DIR = "/data"
SYS_NS = PLATFORM_NS = frozenset()
# A pod that has ended: kept until deleted, listed, but not the app running.
DEAD_PHASES = ("Failed", "Succeeded")


def bind(helpers, *, api, token, ssl_context, default_ns, data_dir, system_namespaces, platform_namespaces):
    global API, TOKEN, CTX, DEFAULT_NS, DATA_DIR, SYS_NS, PLATFORM_NS
    missing = set(NEEDS) - set(helpers)
    if missing:
        raise TypeError("homestead_workloads needs " + ", ".join(sorted(missing)))
    globals().update({name: helpers[name] for name in NEEDS})
    API, TOKEN, CTX, DEFAULT_NS = api, token, ssl_context, default_ns
    DATA_DIR, SYS_NS, PLATFORM_NS = data_dir, system_namespaces, platform_namespaces


class WorkloadRefused(Exception):
    """A start the capacity check will not allow as asked: 409, with its plan."""
    def __init__(self, message, plan):
        super().__init__(message)
        self.plan = plan


def _arg(request, key, default=""):
    return (request.query.get(key) or [default])[0]


# A namespace, pod, job or container name as Kubernetes allows it (DNS
# subdomain characters), so it cannot add a path or query to a request.
LOG_NAME = re.compile(r"[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?")


def logs_refusal(error, pod, container):
    """What Kubernetes' refusal to give logs means, in words rather than its JSON."""
    try:
        message = json.loads(error.read().decode("utf-8", "replace")).get("message", "")
    except Exception:
        message = ""
    who = f"{container} in {pod}" if container else pod
    if "waiting to start" in message or "ContainerCreating" in message or "PodInitializing" in message:
        return f"{who} has not started yet, so there are no logs. It shows here once it is running."
    if "not found" in message and "pods" in message:
        return f"{pod} no longer exists. The app has probably replaced it. Open the logs again."
    if "terminated" in message:
        return f"{who} has stopped and Kubernetes kept no logs from it."
    return f"Kubernetes could not return the logs for {who}" + (f": {message}" if message else ".")


# The most a log read asks Kubernetes for (#986): the kubelet splits lines at
# 16 KB, so 1,000 lines can be 16 MB. Log search reads 2 MB too.
LOG_BYTES = 2 * 1024 * 1024
TAIL_RETRIES = 4      # halvings of the lines asked for when an answer reaches LOG_BYTES


def _tail(ns, pod, container, lines):
    """The pod's last lines, at most LOG_BYTES. limitBytes keeps the oldest
    of the lines asked for, so a live Logs view (Follow) would sit on old
    lines: an answer that reaches it is asked for again with half the lines,
    a few times at most, so the newest are kept. A cut says so."""
    wanted = lines
    path = f"/api/v1/namespaces/{urllib.parse.quote(ns, safe='')}/pods/{urllib.parse.quote(pod, safe='')}/log"
    for _ in range(TAIL_RETRIES + 1):
        query = f"tailLines={lines}&timestamps=true&limitBytes={LOG_BYTES}" + (
            f"&container={urllib.parse.quote(container)}" if container else "")
        # On a pooled connection (#984), like every other read, and under
        # the request's read deadline. Encoded again, the text is at least as
        # long as the bytes read, so an answer that reached LOG_BYTES counts.
        text = raw_get(f"{path}?{query}", timeout=15, max_bytes=LOG_BYTES)
        if len(text.encode("utf-8")) < LOG_BYTES:
            if lines == wanted:
                return text
            return text + f"\n(Log cut: its lines are long, so Homestead is showing the last {lines} lines.)\n"
        if lines <= 1:
            break
        lines = max(1, lines // 2)
    return text + (f"\n(Log cut at {LOG_BYTES // (1024 * 1024)} MiB of its oldest lines asked for: "
                   "the newest lines may be missing.)\n")


def logs(request):
    """A pod's last lines, as text. A job's logs are its pod's."""
    q = request.query
    ns = q["ns"][0]
    pod = _arg(request, "pod")
    job = _arg(request, "job")
    container = _arg(request, "container")
    # Each goes into an API path as it is: "kube-system/secrets?x=" as a
    # namespace would read another list as Homestead.
    if not ns or any(value and (not LOG_NAME.fullmatch(value) or ".." in value)
                     for value in (ns, pod, job, container)):
        return ROUTER.Reply(400, {"error": "That is not a valid namespace, pod, job or container name."})
    if job and not pod:
        matches = kget(f"/api/v1/namespaces/{ns}/pods?labelSelector=job-name%3D{urllib.parse.quote(job)}").get("items", [])
        pod = matches[0]["metadata"]["name"] if matches else ""
    if not pod:
        return ROUTER.Reply(404, {"error": "Logs are not available yet because no pod exists."})
    tail = max(20, min(1000, int((q.get("tail") or [300])[0])))
    try:
        found = kget(f"/api/v1/namespaces/{ns}/pods/{pod}")
    except Exception:
        found = None
    # The Helm controller's pods run helm with the chart's values, and a
    # chart can print them: those logs need the role that may reveal a
    # Secret. A pod that cannot be read cannot be told apart, so it is
    # refused too below that role.
    if not MASKS.sees_values(request.role) and (found is None or MASKS.helm_job_pod(found)):
        if found is None:
            return ROUTER.Reply(409, {"error": f"{pod} could not be read (it may have gone), so its log is not shown."})
        need = MASKS.reveal_role()
        return ROUTER.Reply(403, {"error": f"Helm's install logs can show a chart's values, so they need the {need} role.",
                                  "role": need})
    # Below the role that may edit apps: no system namespace's log, and
    # every line with its passwords and tokens hidden (homestead_log_view).
    as_written = LOG_VIEW.reads_as_written(request.role)
    if not as_written and LOG_VIEW.system(ns):
        return ROUTER.Reply(403, LOG_VIEW.refusal(ns))
    if not container:
        # A pod with more than one container has to be told which;
        # asking without a name is a 400 from Kubernetes.
        spec = (found or {}).get("spec", {}) or {}
        names = [c.get("name") for c in spec.get("containers", []) or []]
        container = names[0] if names else ""
    try:
        text = _tail(ns, pod, container, tail)
        return ROUTER.Reply(200, text if as_written else LOG_VIEW.viewed(text, (ns, pod, container)), "text/plain; charset=utf-8")
    except urllib.error.HTTPError as error:
        return ROUTER.Reply(409 if error.code in (400, 404) else error.code,
                            {"error": logs_refusal(error, pod, container)})
    except TimeoutError:
        # The API server is slow or not answering: the same answer as a page
        # whose reads ran out of time (#984), not a server error.
        return ROUTER.Reply(503, {"error": DEADLINE.MESSAGE, "unavailable": True})


def search_logs(request):
    """Matching lines across apps. Below the role that may edit apps the
    lines are matched as that role reads them (homestead_log_view), and
    system namespaces are left out."""
    apps = [a for a in _arg(request, "apps").split(",") if a]
    workloads, shown, gone = ROUTER.cached("wl", 5, get_workloads), None, []
    if not LOG_VIEW.reads_as_written(request.role):
        (workloads, gone), shown = LOG_VIEW.viewable(workloads, request.role, apps), LOG_VIEW.line
    answer = LOGSEARCH.search(
        workloads, _arg(request, "q"), logsearch_read,
        window=_arg(request, "window", "1h"), apps=apps,
        regex=_arg(request, "regex") == "1", case=_arg(request, "case") == "1", shown=shown, who=request.user)
    if gone:
        answer["errors"] = [LOG_VIEW.left_out(app) for app in gone] + answer["errors"]
    return answer


def _path_names(ns, name):
    """The namespace and workload a request names, checked before either
    goes into an API path."""
    return KUBE.request_name(ns, "namespace", namespace=True), KUBE.request_name(name, "workload name")


def workloads_page(request):
    """The Apps list, as the role asking reads it."""
    return rows_for_role(request.role if request else None, ROUTER.page("wl", get_workloads))


def rows_for_role(role, rows):
    """The Apps list, with the path each app is checked at as the Edit form
    shows it to the role."""
    if LOG_VIEW.reads_as_written(role) or not isinstance(rows, list):
        return rows
    return [{**row, "answer_check": LOG_VIEW.named("", row["answer_check"])} if row.get("answer_check") else row
            for row in rows]


def edit_form(request):
    ns, name = _path_names(request.query["ns"][0], request.query["name"][0])
    deployment = kget(f"/apis/apps/v1/namespaces/{ns}/deployments/{name}")
    payload = workload_edit_payload(ns, name, deployment)
    if not LOG_VIEW.reads_as_written(request.role):
        return LOG_VIEW.form(payload, deployment)
    return payload if may_see_secret_values(request.role, deployment, ns) else ENVSEC.read_only(payload)


def may_see_secret_values(role, deployment, ns):
    """Values the app keeps in its own Secret, and addresses with their
    logins, go only to someone who could save the form (POST /api/edit) for
    this workload, so a mask is never saved over a value. Revealing a Secret
    anywhere else is admin-only; everyone else gets the names, masked, and
    the addresses as Resources shows them; a role that may save no app's
    form also gets passwords and tokens hidden (homestead_log_view.form)."""
    if not AUTH.allows(role, ROUTES[("POST", "/api/edit")][0]):
        return False
    try:
        HOSTACCESS.require_target_as(deployment, ns, role)
    except PermissionError:
        return False
    return True


def scale(request):
    b = request.body
    try:
        scale_workload(b["ns"], b["name"], int(b["replicas"]),
                       confirm_capacity=b.get("confirm_capacity") is True,
                       confirm_self=b.get("confirm_self") is True)
    except WorkloadRefused as refused:
        return ROUTER.Reply(409, {"error": str(refused), "plan": refused.plan})
    return {"ok": True}


def set_failover(request):
    b = request.body
    for item in b.get("items") or []:
        _path_names(item.get("ns"), item.get("name"))
        guard_managed_smb(item.get("ns"), item.get("name"))
    result = FAILOVER.set_many(b.get("items") or [])
    ROUTER.forget("wl")
    return result


def set_primary_port(request):
    b = request.body
    ns = KUBE.request_name(b.get("ns") or DEFAULT_NS, "namespace", namespace=True)
    name = _dns_name(b.get("name"), "workload name")
    guard_managed_smb(ns, name)
    port = int(b.get("port") or 0)
    ksend("PATCH", f"/apis/apps/v1/namespaces/{ns}/deployments/{name}",
          {"metadata": {"annotations": {NAMES.key("primary-port"): str(port) if port else None}}},
          ctype="application/merge-patch+json")
    ROUTER.forget("wl")
    return {"ok": True, "detail": f"{name} opens on port {port} first" if port
            else f"{name} shows its ports in their own order"}


def preview_edit(request):
    b = request.body
    _path_names(b.get("ns"), b.get("name"))
    guard_managed_smb(b.get("ns", ""), b.get("name", ""))
    prepared, context, plan = edit_capacity_plan(b)
    current = kget(f"/apis/apps/v1/namespaces/{b['ns']}/deployments/{b['name']}")
    # The edit as YAML for git (#735); a rename is made in git as a rename.
    # Values kept in the app's own Secret - and any value with a credential
    # in it - are shown as references to that Secret, not as values.
    # What the save deletes from the app's Secret (every save removes values
    # the app no longer uses, even one that changes nothing else), or None
    # when the Secret could not be read: the review then says it could not check.
    change, secret, removed = {}, {}, []
    if context.get("action") != RENAME.KIND:
        proposed = copy.deepcopy(prepared["deployment"])
        data = ENVSEC.held_or_unknown(b["ns"], current, kget)
        removed = ENVSEC.removed(current, proposed, data, b.get("masked_env"))
        secret = ENVSEC.as_saved(proposed, current, b.get("masked_env"), data or {})
        change = GITOPS.patch(current, proposed)
    token = CAPACITY_REVIEW.issue(b, context)
    return {"capacity": plan, "capacity_token": token,
            "managed": GITOPS.notice(current), "yaml": GITOPS.document(current, change) if change else "",
            "secret": secret if change else {}, "secret_removed": removed,
            # What the save sends back once the person ticks deleting them (confirm_secret_removed):
            # only for a list it read that loses a value (a renamed value's old key needs no tick).
            **({"secret_removed_token": secret_removal_token(b["ns"], b["name"], removed, token)}
               if removed and any(not entry["value_kept"] for entry in removed) else {})}


# Deleting values stored in the app's Secret cannot be undone (nothing else
# holds them), so the server checks it, as it checks the exact VM name before
# initialising missing state (homestead_capacity_review.enforce): the save
# works the list out again with the function the review used (ENVSEC.removed,
# through ENVSEC.unused, which the removal itself uses) and needs the review's
# own token for exactly that list. The token is signed over the app, the key
# names, which of them lose their value (what the person ticked), and the
# review's capacity token, which binds the reviewed body and the app as it
# was: never a value.
def secret_removal_token(ns, name, entries, capacity_token):
    """entries: ENVSEC.removed()'s list, as the review answered it."""
    return CAPACITY_REVIEW.issue({}, _secret_removal_context(ns, name, entries, capacity_token))


def _secret_removal_context(ns, name, entries, capacity_token):
    return {"secret_removed": {"namespace": ns, "name": name, "keys": sorted({entry["key"] for entry in entries}),
                               "lost": sorted({entry["key"] for entry in entries if not entry["value_kept"]}),
                               "review": capacity_token or ""}}


def _stored_names(entries):
    names = [f"{entry['name']} ({entry['container']})" if entry.get("container") else entry["name"] for entry in entries]
    return ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")


def secret_removal(b, prepared, context):
    """Before anything of an Edit save is written: the keys of the app's
    Secret it may delete (put in prepared["secret_removal"], which the
    removal keeps to), or a 409 refusal ("refused": "secret_removed", with
    "reason" unread, unconfirmed or changed) when it may not."""
    current = kget(f"/apis/apps/v1/namespaces/{b['ns']}/deployments/{b['name']}")
    entries = ENVSEC.removed(current, prepared.get("deployment"),
                             ENVSEC.held_or_unknown(b["ns"], current, kget), b.get("masked_env"))

    def refused(reason, error):
        # error is what a person reads; detail names the fields, for API callers.
        return ROUTER.Reply(409, {"error": error, "refused": "secret_removed", "reason": reason,
                                  "secret_removed": entries, "detail": "Send the review's secret_removed_token as "
                                  "confirm_secret_removed, with that review's capacity_token."})
    if entries is None:
        return refused("unread", "Homestead could not read this app's Secret. Nothing was saved. Try again in a moment.")
    keys = sorted({entry["key"] for entry in entries})
    lost = [entry for entry in entries if not entry["value_kept"]]
    ack = b.get("confirm_secret_removed")
    if not lost:
        # It loses no value (nothing goes, or only a renamed variable's old
        # key): no acknowledgement is needed, and one sent anyway is ignored.
        prepared["secret_removal"] = keys
        return None
    if not (isinstance(ack, str) and ack):
        count = f"{len(lost)} value{'' if len(lost) == 1 else 's'}"
        return refused("unconfirmed", f"Saving deletes {count} stored in this app's Secret. Homestead cannot restore "
                                      f"{'it' if len(lost) == 1 else 'them'}: {_stored_names(lost)}. Nothing was saved. "
                                      "Review the changes and confirm deleting them.")
    if ack.split(".", 1)[0].isdigit() and int(ack.split(".", 1)[0]) < time.time():
        return refused("changed", f"The review is more than {CAPACITY_REVIEW.TTL // 60} minutes old. Nothing "
                                  "was saved. Review the changes again to see which stored values the save deletes.")
    # Bound to this save's body and app (its capacity token), to the keys it
    # deletes and to those of them whose value is lost (what was ticked).
    if not (CAPACITY_REVIEW.valid(b, context) and CAPACITY_REVIEW.valid(
            {"capacity_token": ack}, _secret_removal_context(b["ns"], b["name"], entries, b.get("capacity_token")))):
        return refused("changed", "The values stored in this app's Secret changed since the review. Nothing "
                                  "was saved. Review the changes again to see which values the save deletes.")
    prepared["secret_removal"] = keys
    return None


def stored_values_lost(b):
    """The values stored in the app's Secret an Edit save of b would lose
    (ENVSEC.removed()'s entries whose value is not kept), read without the
    review's role checks: for the agent tool, which must know before it
    asks an administrator to approve an edit it may not make itself. None
    when the Secret cannot be read; none for a rename, which deletes none."""
    ns, name = LC.dns_label(b.get("ns"), "namespace"), LC.dns_label(b.get("name"), "workload name")
    if b.get("workload_name") and b["workload_name"] != name:
        return []
    current = kget(f"/apis/apps/v1/namespaces/{ns}/deployments/{name}")
    prepared = WORKLOAD_EDIT.prepare_edit(dict(b), current=current)
    entries = ENVSEC.removed(current, prepared["deployment"], ENVSEC.held_or_unknown(ns, current, kget),
                             b.get("masked_env"))
    return None if entries is None else [entry for entry in entries if not entry["value_kept"]]


def edit(request):
    b = request.body
    _path_names(b.get("ns"), b.get("name"))
    guard_managed_smb(b.get("ns", ""), b.get("name", ""))
    # Homestead's manifest sets its own priority on every upgrade.
    if is_self(b.get("ns", ""), b.get("name", "")):
        b.pop("priority", None)
    # An app Flux or Argo CD applies keeps its tier where it is applied
    # (#429): a change here would be put back at their next sync.
    if "priority" in b:
        dep_now = kget(f"/apis/apps/v1/namespaces/{b['ns']}/deployments/{b['name']}")
        owner = UPDATES.managed_by(dep_now)
        if owner:
            if PRIORITY.tier_of(((dep_now.get("spec") or {}).get("template") or {}).get("spec") or {})[0] != b["priority"]:
                raise ValueError(f"{b['name']}'s tier is set where {owner['by']} applies it. Set priorityClassName there.")
            b.pop("priority", None)
    # The same for its start order (#746): Homestead shows the lines to commit.
    first_gate = None
    if "starts_after" in b:
        dep_now = kget(f"/apis/apps/v1/namespaces/{b['ns']}/deployments/{b['name']}")
        owner = UPDATES.managed_by(dep_now)
        if START_ORDER.unchanged(dep_now, b["starts_after"]):
            b.pop("starts_after")     # the form sent back as it was shown: no change, nothing checked
        elif owner:
            if START_ORDER.changes(dep_now, b["starts_after"], kget):
                raise ValueError(START_ORDER.managed_message(b["name"], owner))
            b.pop("starts_after")
        elif isinstance(b["starts_after"], dict) and b["starts_after"].get("after"):
            first_gate = START_ORDER.lists(kget)[0]   # as they are before this save
    prepared, context, plan = edit_capacity_plan(b)
    CAPACITY_REVIEW.enforce(b, plan, context)
    if context.get("action") != RENAME.KIND:
        refused = secret_removal(b, prepared, context)   # before any write
        if refused is not None:
            return refused
    # The class is made only when an app first moves into its tier:
    # every save sends the tier, and most keep it. A class someone made with
    # other values is kept, and the save says so.
    notes = []
    if b.get("priority") in ("critical", "low", "group") and context.get("action") != RENAME.KIND:
        dep_now = kget(f"/apis/apps/v1/namespaces/{b['ns']}/deployments/{b['name']}")
        try:
            wanted = GROUPS.edit_tier(dep_now, b["priority"], kget)
        except ValueError:
            if b["priority"] != "group" or not GROUPS.follows(dep_now):
                raise
            wanted = None   # an app already following keeps its class while the tiers can't be read
        if wanted in ("critical", "low") and PRIORITY.tier_of(
                ((dep_now.get("spec") or {}).get("template") or {}).get("spec") or {})[0] != wanted:
            notes = PRIORITY.ensure((wanted,), PRIORITY.ladder())
    if context.get("action") == RENAME.KIND:
        GITOPS.require_rename_ack(kget(f"/apis/apps/v1/namespaces/{b['ns']}/deployments/{b['name']}"), b)
        def admission(dep):
            return PLACE.manifest_plan(dep, b["ns"], dep["metadata"]["name"], dep["spec"]["replicas"],
                get_app_settings()["thresholds"]["memory"]["critical"], read=kget,
                nodes_snapshot=PLACE.get_nodes(), pod_snapshot=ROLLOUT_CAPACITY.items(kget, "/api/v1/pods"))
        result = RENAME.dispatch(b, context, prepared["deployment"], kget, ksend, OPS, admission)
        ROUTER.forget("wl", "ov", "network")
        return result
    moves = RESTRUCTURE.copies(b)
    guard_self(b.get("ns", ""), b.get("name", ""),
               stopping=("autostart" in b and not b["autostart"]) or
                        ("replicas" in b and int(b.get("replicas") or 0) == 0),
               confirmed=b.get("confirm_self") is True, moving=bool(moves))
    if moves:
        return COPY_JOB.start(b, context, prepared, moves, kget, OPS,
                              lambda: apply_reviewed_edit(b, prepared, hold=True))
    result = apply_reviewed_edit(b, prepared)
    if first_gate is not None and isinstance(result, dict):
        note = START_ORDER.ensure_image(first_gate, kget)
        if note:
            notes.append(note)
    if notes and isinstance(result, dict):
        result["detail"] = " ".join(filter(None, [str(result.get("detail") or ""), "; ".join(notes) + "."]))
    return result


def move_to_host(request):
    """Another host for a container, after its capacity review: its image
    pulled onto that host first, and where it landed checked
    (homestead_host_move.py)."""
    import homestead_host_move as HOST_MOVE
    b = request.body
    proposed, capacity, context = move_capacity_plan(b)
    CAPACITY_REVIEW.enforce(b, capacity, context)
    meta = proposed["metadata"]

    def apply():
        # Preserve resourceVersion: a concurrent controller edit must conflict,
        # never be silently overwritten by a second, unreviewed fetch-and-move.
        ksend("PUT", f"/apis/apps/v1/namespaces/{meta['namespace']}/deployments/{meta['name']}", proposed)
        PLACE._bust("wl", "ov", "flow", "nodes", "impact:")
    operation = HOST_MOVE.start(b, proposed, capacity, apply, settled=context.get("settled"))
    return {"ok": True, "moved": meta["name"], "to": capacity["move"]["node"] or "any node",
            "mode": capacity["move"]["mode"], "operation": operation}


def get_workloads(pods=None):
    """Every app for the Apps page; pods: the pod list, when the caller has
    read it already (the leader's page snapshot)."""
    deps = kget("/apis/apps/v1/deployments").get("items", [])
    pods = (kget("/api/v1/pods") if pods is None else pods).get("items", [])
    # The loop's last reading, with its state: never waits on metrics-server (#906).
    usage, metrics = KUBE_METRICS.read("pods", kget)
    pm = {(m["metadata"]["namespace"], m["metadata"]["name"]): m for m in usage}
    try:
        svcs = kget("/api/v1/services").get("items", [])
    except urllib.error.HTTPError as error:
        svcs = [] if error.code == 404 else None
        if svcs is None:
            print(f"Apps: could not read the Services: {str(error)[:160]}", flush=True)
    except Exception as error:
        # Unread is not "no listeners": each app's ports are then None.
        print(f"Apps: could not read the Services: {str(error)[:160]}", flush=True)
        svcs = None
    tiers = GROUPS.stored(kget)    # each group's tier (#430); None when it can't be read
    hardware_definitions = HW.features()    # one read for every app, not one each (#977)
    # Starts after hints: the links found in the apps' settings (kept a minute,
    # homestead_app_links), each checked against this cycle's own lists. A
    # reading made now takes this cycle's Deployments and Services; on a
    # request's own thread only a kept one is used.
    import homestead_app_links as APP_LINKS   # here: it imports homestead_start_order
    links = APP_LINKS.links_of(APP_LINKS.request_links(kget, deps, svcs))
    # Starts after may wait for a StatefulSet: listed only when an app has a
    # setting, or a link could become a hint. Unread, an app it names that is
    # not a Deployment is not known to be gone, its alert is held, and no app
    # gets a hint.
    targets = START_ORDER.targets(deps, [])
    if any(START_ORDER.read(d) is not None for d in deps) or START_ORDER.may_hint(links):
        try:
            targets = START_ORDER.targets(deps, KUBE.items("/apis/apps/v1/statefulsets", read=kget))
        except Exception as error:
            print(f"Apps: could not read the StatefulSets ({type(error).__name__})", flush=True)
            targets = None

    out = []
    for d in deps:
        ns, name = d["metadata"]["namespace"], d["metadata"]["name"]
        if ns in SYS_NS and ns not in PLATFORM_NS:
            continue
        # Its pods by its whole selector (matchExpressions too), and its
        # Services by what its pods carry: a selector of expressions alone
        # matched every pod in the namespace and no Service.
        selector = d["spec"].get("selector") or {}
        mine = [p for p in pods if p["metadata"]["namespace"] == ns and
                TOPOLOGY.owns(selector, p["metadata"].get("labels") or {})]
        carried = ((d["spec"].get("template") or {}).get("metadata") or {}).get("labels") or {}
        cpu = mem = 0.0
        for p in mine:
            m = pm.get((ns, p["metadata"]["name"]))
            if m:
                for c in m.get("containers", []):
                    cpu += parse_cpu(c.get("usage", {}).get("cpu"))
                    mem += parse_mem(c.get("usage", {}).get("memory"))
        ports = [] if svcs is not None else None
        for s in svcs or []:
            if s["metadata"]["namespace"] != ns: continue
            ssel = s["spec"].get("selector") or {}
            if ssel and all(carried.get(k) == v for k, v in ssel.items()):
                ip = ""
                ing = s.get("status", {}).get("loadBalancer", {}).get("ingress", [])
                if ing: ip = ing[0].get("ip", "")
                for pt in s["spec"].get("ports", []):
                    ports.append({"port": pt.get("port"), "ip": ip, "name": pt.get("name", ""),
                                  "protocol": str(pt.get("protocol") or "TCP").upper()})
        # Dead pods (evicted, failed in a host's shutdown, completed) stay until
        # deleted, and a pod being deleted is on its way out: neither says how
        # long the app has run nor where it runs. Both are still listed (#1732).
        alive = [p for p in mine if (p.get("status") or {}).get("phase") not in DEAD_PHASES]
        live = [p for p in alive if not p["metadata"].get("deletionTimestamp")]
        starts = [p["status"].get("startTime") for p in live if p["status"].get("startTime")]
        uptime = max([age_secs(x) for x in starts], default=0) if starts else 0
        st = d.get("status", {})
        pspec = d["spec"]["template"]["spec"]
        annotations = d["metadata"].get("annotations", {}) or {}
        # On its own LAN address it answers on its container ports there,
        # with no Service in between.
        lan_ip = (LAN.read(d) or {}).get("address", "")
        if lan_ip and not ports:
            ports = [{"port": cp.get("containerPort"), "ip": lan_ip, "name": cp.get("name", ""), "lan": True,
                      "protocol": str(cp.get("protocol") or "TCP").upper()}
                     for c in pspec.get("containers", []) or [] for cp in c.get("ports", []) or []
                     if cp.get("containerPort")]
        # The port chosen as the app's own - its web UI, usually - comes
        # first, so the card's first link is the one people want.
        try:
            primary = int(NAMES.read(annotations, "primary-port") or 0)
        except ValueError:
            primary = 0
        if primary and ports:
            ports.sort(key=lambda row: row.get("port") != primary)
            for row in ports:
                row["primary"] = row.get("port") == primary
        hardware = HW.workload_features(pspec, annotations, hardware_definitions)
        pod_rows = []
        transition_ages = []
        fatal_waits = []
        unplaced_rules = []     # where each pod that cannot be placed may run (homestead_restart_hold)
        fatal_reasons = ALERTS.FATAL_WAITS     # a health alert keeps these after the pod's name
        for p in mine:
            conditions = {c.get("type"): c for c in p.get("status", {}).get("conditions", []) or []}
            ready = conditions.get("Ready", {}).get("status") == "True"
            waits, stuck = [], False
            # Init containers first: one failing holds the app's containers at
            # PodInitializing, which says nothing of why (#1732).
            for init, cs in [(True, cs) for cs in p.get("status", {}).get("initContainerStatuses", []) or []] + \
                    [(False, cs) for cs in p.get("status", {}).get("containerStatuses", []) or []]:
                waiting = (cs.get("state", {}).get("waiting") or {})
                if waiting:
                    reason = waiting.get("reason", "Waiting")
                    waits.append({"container": cs.get("name", ""), "reason": reason,
                                  "message": LOG_VIEW.message(ROLLOUTS.explain_pull(waiting.get("message")) or waiting.get("message"), 400)})
                    if reason in fatal_reasons:
                        stuck = True
                        why = ROLLOUTS.explain_pull(waiting.get("message"))
                        # "{pod}: {reason}[ - {why}]", the shape the alert's pod lead reads.
                        why = (f"init container {cs.get('name', '')}" + (f": {why}" if why else "")) if init else why
                        fatal_waits.append(f"{p['metadata']['name']}: {reason}" + (f" - {why}" if why else ""))
            if not ready:
                # Not ready since its Ready condition last changed: a restart
                # in a days-old pod is seconds old, not days (#941).
                transition_ages.append(age_secs(conditions.get("Ready", {}).get("lastTransitionTime")
                                                or p["metadata"].get("creationTimestamp")))
            # Pending and unscheduled says nothing; the scheduler said why.
            unplaced = ""
            placed = conditions.get("PodScheduled") or {}
            if placed.get("status") == "False" and not p["metadata"].get("deletionTimestamp"):
                own = []
                if pspec.get("hostNetwork") and INV.servicelb_present():
                    wanted = {cp.get("containerPort") for c in pspec.get("containers", []) or []
                              for cp in c.get("ports", []) or []}
                    own = sorted({row["port"] for row in ports if row.get("port") in wanted})
                unplaced = ROLLOUTS.explain_unplaced(placed.get("message", ""), own)
                if age_secs(p["metadata"].get("creationTimestamp")) > 60:
                    fatal_waits.append(f"{p['metadata']['name']} cannot be placed: {unplaced}")
                    unplaced_rules.append(RESTART.placement(p.get("spec"), placed.get("message", "")))
            containers = pod_container_rows(p)
            # A pod still fetching its image says how far it has got: events
            # say Pulling, containerd says how many bytes.
            pull = {}
            if not ready and not stuck and not p["metadata"].get("deletionTimestamp") and any(
                    w["reason"] in ("ContainerCreating", "PodInitializing") for w in waits):
                try:
                    pull = ROLLOUTS.pull_state(ns, p["metadata"]["name"]) or {}
                    if pull.get("state") == "pulling":
                        pull.update(_pull_progress(p["spec"].get("nodeName", ""), pull.get("image", "")))
                    else:
                        pull = {}
                except Exception:
                    pull = {}
            # A volume that cannot attach because its host keeps a stale iSCSI
            # session: the reason rollouts and the job give too (#932's finding).
            stale = (ROLLOUTS.stale_session_reason(ns, p) if not ready and not p["metadata"].get("deletionTimestamp")
                     and any(w["reason"] in ("ContainerCreating", "PodInitializing") for w in waits) else "")
            pod_rows.append({"name": p["metadata"]["name"], "hostname": p["spec"].get("hostname", ""),
                             "ip": (p.get("status") or {}).get("podIP", ""),
                             "phase": p["status"].get("phase"),
                             "node": p["spec"].get("nodeName", ""), "ready": ready,
                             # Told to stop, and not stopped yet.
                             "terminating": bool(p["metadata"].get("deletionTimestamp")),
                             "unplaced": unplaced, "stale_session": stale,
                             "pull": pull,
                             "waiting": waits,
                             "uptime": age_secs(p["status"].get("startTime")),
                             "containers": containers,
                             "container_count": len([c for c in containers if c["kind"] == "app"]),
                             "restarts": sum(c.get("restartCount", 0) for c in
                                             p["status"].get("containerStatuses", []) or [])})
        progress_errors = [LOG_VIEW.text(c.get("message") or c.get("reason") or "rollout failed")
                           for c in st.get("conditions", []) or []
                           if c.get("type") == "Progressing" and c.get("status") == "False"]
        template_annotations = d["spec"].get("template", {}).get("metadata", {}).get("annotations", {}) or {}
        timed_pods = bool(transition_ages)
        # Every rollout stamp counts and the youngest wins: an old restart
        # stays on the template beside a fresh move.
        for stamp in ("update-rollout-at", "restartedAt", "movedAt"):
            rollout_at = NAMES.read(template_annotations, stamp)
            if rollout_at:
                transition_ages.append(age_secs(rollout_at))
        if not timed_pods:
            # No pod to time (a Recreate rollout between its old and new pod, or
            # an edit that left no stamp): unavailable since Available turned
            # False. Progressing stays True through a rollout, so its time says nothing.
            available = next((c for c in st.get("conditions", []) or []
                              if c.get("type") == "Available"), {})
            if available.get("status") == "False" and available.get("lastTransitionTime"):
                transition_ages.append(age_secs(available["lastTransitionTime"]))
        if not transition_ages:
            transition_ages.append(age_secs(d["metadata"].get("creationTimestamp")))
        out.append({
            "ns": ns, "name": name, "kind": "Deployment", "uptime": uptime,
            "ready": st.get("readyReplicas", 0) or 0,
            "desired": d["spec"].get("replicas", 0) or 0,
            "available": st.get("availableReplicas", 0) or 0,
            "updated": st.get("updatedReplicas", 0) or 0,
            "unavailable": st.get("unavailableReplicas", 0) or 0,
            "generation": d["metadata"].get("generation", 0) or 0,
            "observed_generation": st.get("observedGeneration", 0) or 0,
            "transition_age": min(transition_ages),
            "problems": fatal_waits + progress_errors,
            "unplaced_rules": unplaced_rules,
            "images": [c["image"] for c in pspec.get("containers", [])],
            # Its volumes, by claim, so the row can lead to them.
            "claims": sorted({(v.get("persistentVolumeClaim") or {}).get("claimName") for v in pspec.get("volumes") or []
                              if (v.get("persistentVolumeClaim") or {}).get("claimName")}),
            "nodes": sorted({p["spec"].get("nodeName", "") for p in live if p["spec"].get("nodeName")}),
            "pods": pod_rows,
            "pod_count": len(alive),
            "container_count": sum(r["container_count"] for r in pod_rows if r["phase"] not in DEAD_PHASES),
            "cpu": round(cpu, 3), "mem_mb": round(mem / 1024**2, 1), "metrics": metrics,
            "ports": ports,
            "gpu": "igpu" in hardware,
            "hardware": hardware,
            "icon": display_icon(annotations),
            # A logo whose cached copy is being fetched again still counts as one.
            "has_logo": ICONS.has_logo(NAMES.read(annotations, "icon")),
            "logo_skipped": NAMES.read(annotations, "logo-skipped") == "true",
            # The Helm release it belongs to, whose chart may name a logo.
            "helm_release": annotations.get("meta.helm.sh/release-name", ""),
            "answer_check": NAMES.read(annotations, "uptime"),
            "schedule": SCHEDULES.read(annotations, NAMES),
            "outage_actions": OUTAGE.read(annotations, NAMES),
            "update_mode": "auto" if NAMES.read(annotations, AUTOUPDATE.MODE) == "auto" else "manual",
            "host_restart": "stop" if HOST_RESTART.marked(annotations) else "",
            "restore_tested": RESTORE_TEST.last_result(annotations),
            "group": NAMES.read(annotations, "group") or own_group(ns, name),
            "group_tier": None if tiers is None else tiers.get(NAMES.read(annotations, "group"), ""),
            "self": is_self(ns, name),
            "managed_smb": is_managed_smb(ns, name),
            "managed_nfs": is_managed_nfs(ns, name),
            "platform": "Homestead" if homestead_part(ns, name) else PLATFORM_NS.get(ns, ""),
            "homestead": homestead_part(ns, name),
            "failover": FAILOVER.mode_of(pspec), "failover_seconds": FAILOVER.seconds_of(pspec),
            "prefers": PLACE.preferred_host(pspec),
            "prefers_balance": bool(PLACE.balance_preference(d)),
            "lan": (LAN.read(d) or {}).get("address", ""),
            # Starts after (#746): its setting, its gate, and whether a pod waits.
            **_start_fields(d, mine, deps, targets, links, svcs),
        })
    return sorted(out, key=lambda x: (x["ns"], x["name"]))


def _start_fields(dep, pods, deps, targets, links=None, svcs=None):
    """Starts after's row fields; a setting that breaks them marks that app
    and never the whole list. targets is None when the StatefulSet list
    could not be read: the setting and its gate are still shown as they are,
    and an app it names that is not a Deployment is not known to be gone.
    start_hint: the rules worth adding, by name and kind only; none when
    the links, the StatefulSets or the Services could not be read."""
    try:
        if targets is None:
            fields = START_ORDER.row_fields(dep, pods, deps, unread=True)
        else:
            fields = START_ORDER.row_fields(dep, pods, targets)
    except Exception as error:
        print(f"workloads: starts-after of {dep['metadata'].get('namespace')}/{dep['metadata'].get('name')} "
              f"not read: {str(error)[:160]}", flush=True)
        return START_ORDER.row_unread()
    # Its own try: a hint is advice, and a fault in it never takes the row's setting with it.
    try:
        hint = START_ORDER.row_hints(START_ORDER.hints(dep, links, targets, svcs))
    except Exception as error:
        # The type only: no value reaches here, and no error text is logged for it either.
        print(f"workloads: start hint of {dep['metadata'].get('namespace')}/{dep['metadata'].get('name')} "
              f"not worked out ({type(error).__name__})", flush=True)
        hint = []
    return {**fields, "start_hint": hint}


def set_workload_logos(b):
    """Gives workloads a logo, or takes it away with a blank one.

    Only the Deployment's own annotations change, never its pod template, so
    nothing restarts. Each logo is fetched and kept like one typed in Edit."""
    items = b.get("items") or []
    if not items:
        raise ValueError("choose at least one workload")
    if len(items) > 200:
        raise ValueError("at most 200 workloads at a time")
    plans = []
    for item in items:
        ns, name = _dns_name(item.get("ns"), "namespace"), _dns_name(item.get("name"), "workload name")
        guard_managed_smb(ns, name)
        source = str(item.get("icon") or "").strip()
        if source and not source.startswith(("https://", "http://")):
            raise ValueError("a logo is a public http:// or https:// image URL")
        plans.append((ns, name, source, item.get("skip") is True))
    done, saved, skipped, failed = 0, 0, 0, []
    for ns, name, source, skip in plans:
        try:
            if skip:      # no logo, on purpose: it is not counted as missing again
                patch = {"metadata": {"annotations": {NAMES.key("logo-skipped"): "true"}}}
            else:
                cached_ref = ICONS.persist(source, DATA_DIR) if source else ""
                patch = {"metadata": {"annotations": {NAMES.key("icon"): cached_ref or None,
                                                      NAMES.key("icon-source"): source or None,
                                                      NAMES.key("logo-skipped"): None}}}
            ksend("PATCH", f"/apis/apps/v1/namespaces/{ns}/deployments/{name}", patch,
                  ctype="application/merge-patch+json")
            done += 1
            saved += bool(source and not skip)
            skipped += skip
        except Exception as e:
            failed.append(f"{name}: {e}")
    ROUTER.forget("wl")
    detail = ", ".join(part for part in (saved and f"{saved} logo{'s' if saved != 1 else ''} saved",
                                         skipped and f"{skipped} left without one",
                                         done and not saved and not skipped and "logo removed") if part)
    return {"ok": not failed, "done": done, "failed": failed,
            "detail": detail + (f"; {len(failed)} could not be: " + "; ".join(failed[:3]) if failed else "")}


def move_capacity_plan(body):
    """Review the exact host-placement edit without stopping or writing anything."""
    ns, name = _dns_name(body.get("ns"), "namespace"), _dns_name(body.get("name"), "workload name")
    guard_managed_smb(ns, name)
    if body.get("auto"):
        raise ValueError("select an explicit suggested host and review it before moving")
    node = body.get("node") or None
    if node and (not isinstance(node, str) or len(node) > 253 or
                 not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in node.split("."))):
        raise ValueError("host must be a valid Kubernetes node name")
    if not isinstance(body.get("pin", False), bool):
        raise ValueError("pin must be true or false")
    cache = {}
    def read(path):
        if path not in cache:
            cache[path] = kget(path)
        return copy.deepcopy(cache[path])
    current = read(f"/apis/apps/v1/namespaces/{ns}/deployments/{name}")
    context = {"action": "host-move", **rollout_review_context(current)}
    if current["spec"].get("paused"):
        raise ValueError("A paused app cannot be moved. Resume it and review the placement again.")
    if current["spec"]["template"]["spec"].get("nodeName"):
        raise ValueError("This pod template sets nodeName directly. Remove it before choosing a host here.")
    # A move stops the old pods. Never interpret incomplete ownership as free
    # capacity, nor invite consent to stopping a workload on that assumption.
    pods = ROLLOUT_CAPACITY.items(read, "/api/v1/pods")
    _, known = ROLLOUT_CAPACITY.owned_pods(current, pods, read, ns)
    if not known:
        raise ValueError("Homestead cannot tell what owns the pods. No move can be reviewed until it can.")
    nodes = copy.deepcopy(PLACE.get_nodes())
    if node and not any(n["name"] == node for n in nodes):
        raise ValueError("The chosen host no longer exists. Review the placement again.")
    proposed = copy.deepcopy(current)
    mode = PLACE.apply_node_placement(proposed, node, body.get("pin", False))
    threshold = get_app_settings()["thresholds"]["memory"]["critical"]
    def planner(*args, **kwargs):
        return PLACE.manifest_plan(*args, **kwargs, read=read)
    def review(dep):
        return ROLLOUT_CAPACITY.plan(current, dep, ns, read, lambda: nodes, planner, threshold)
    capacity = review(proposed)
    # Check the chosen destination even for a soft preference, where Kubernetes
    # might otherwise hide its shortage by finding room on the current host.
    target = None
    if node:
        pinned = copy.deepcopy(proposed)
        pinned["spec"]["template"]["spec"].setdefault("nodeSelector", {})["kubernetes.io/hostname"] = node
        target = review(pinned)
        capacity["blocked"] = capacity["blocked"] or target["blocked"]
    capacity["move"] = {"node": node, "mode": mode, "target": target}
    capacity["warnings"].append("A preferred host is not guaranteed. Kubernetes may choose another suitable host, including the current one. Pinning to one host prevents failover.")
    spec = proposed["spec"]["template"]["spec"]
    if any("hostPath" in v for v in spec.get("volumes", [])):
        capacity["warnings"].append("Host paths are not copied: files and devices may differ on the destination. Verify required host-local data before moving.")
    if any("emptyDir" in v for v in spec.get("volumes", [])):
        capacity["warnings"].append("Pod-local emptyDir data is lost when old pods are replaced.")
    capacity["requires_confirmation"] = True
    return proposed, capacity, context


def preview_host_move(body):
    current, capacity, context = move_capacity_plan(body)
    return {"capacity": capacity, "capacity_token": CAPACITY_REVIEW.issue(body, context),
            "managed": GITOPS.notice(current)}


def edit_capacity_plan(config):
    """Build the exact edit before seed/PVC/icon or workload writes."""
    ns, name = LC.dns_label(config["ns"], "namespace"), LC.dns_label(config["name"], "workload name")
    current = kget(f"/apis/apps/v1/namespaces/{ns}/deployments/{name}")
    HOSTACCESS.require_target(current, ns)
    if config.get("workload_name") and config["workload_name"] != name:
        new_name = LC.dns_label(config["workload_name"], "new workload name")
        if (config["ns"], config["name"], config["workload_name"]) != (ns, name, new_name):
            raise ValueError("Use exact lowercase Kubernetes names for the rename")
        guard_self(ns, name, renaming=True)
        proposed, context = RENAME.prepare(config, current, WORKLOAD_EDIT._renamed_deployment, kget)
        post_stop = copy.deepcopy(proposed)
        post_stop["spec"]["strategy"] = {"type": "Recreate"}  # rename orchestration, not a saved strategy change
        plan = ROLLOUT_CAPACITY.plan(current, post_stop, ns, kget, PLACE.get_nodes, PLACE.manifest_plan,
                                     get_app_settings()["thresholds"]["memory"]["critical"])
        plan["requires_confirmation"] = True
        plan["rename"] = {"from": name, "to": new_name}
        plan["warnings"].append("Rename stops the old pods before starting the new workload. Volumes and service addresses are kept. Failed or uncertain steps retain resources for inspection, not automatic rollback.")
        return {"deployment": proposed, "name": new_name, "claims": [], "seeds": []}, context, plan
    if config.get("remove_containers") and is_self(ns, name):
        raise ValueError("Homestead cannot remove its own containers from this page")
    prepared = WORKLOAD_EDIT.prepare_edit(config, current=current)
    context = {"action": "edit", **rollout_review_context(current),
               "seeds": [(path, cm.get("metadata", {}).get("resourceVersion")) for path, cm in prepared["seeds"]]}
    proposed = copy.deepcopy(prepared["deployment"])
    HOSTACCESS.require_edit(current, proposed, hardware_device_paths())
    if proposed["spec"].get("paused") and proposed["spec"].get("replicas", 1) > current["spec"].get("replicas", 1):
        raise ValueError("More replicas for a paused Deployment need a separate capacity review. Resume it before editing the replicas.")
    if prepared["name"] != name:
        count = proposed["spec"].get("replicas", 1)
        proposed = WORKLOAD_EDIT._renamed_deployment(proposed, ns, prepared["name"])
        proposed["spec"].update(replicas=count, strategy={"type": "Recreate"})
    moves = RESTRUCTURE.copies(config)
    if moves:
        if prepared["name"] != name:
            raise ValueError("rename the workload and move its data in separate saves")
        if "lan" in config and (LAN.clean(config["lan"]) if config.get("lan") else None) != (LAN.read(current) or None):
            raise ValueError("Change the LAN address and move storage in separate saves")
        proposed["spec"]["strategy"] = {"type": "Recreate"}
        COPY_JOB.guards(current, kget)
        COPY_JOB.validate_sources(config, current)
    threshold = get_app_settings()["thresholds"]["memory"]["critical"]
    plan = ROLLOUT_CAPACITY.plan(current, proposed, ns, kget, PLACE.get_nodes, PLACE.manifest_plan,
                                 threshold, planned_claims={row["name"]: row for row in prepared["claims"]})
    if moves:
        helper = COPY_JOB.helper_manifest(ns, name, moves)
        helper_plan = ROLLOUT_CAPACITY.plan(current, helper, ns, kget, PLACE.get_nodes, PLACE.manifest_plan,
            threshold, planned_claims={row["name"]: row for row in prepared["claims"]})
        plan["copy_helper"] = helper_plan
        plan["blocked"] = plan["blocked"] or helper_plan["blocked"]
        plan["requires_confirmation"] = True
        plan["warnings"] += ["Copy helper: " + warning for warning in helper_plan["warnings"]]
        plan["warnings"].append("The storage copy stops all containers. Placement is checked again before copying and restarting. A failed or uncertain step keeps the data and needs to be checked. Nothing is rolled back or deleted automatically.")
        plan["warnings"].append("Destination files may be merged or overwritten. This is not a backup, and it does not guarantee free space or a consistent filesystem. Avoid other writers during the copy.")
    if moves or prepared["name"] != name or proposed["spec"].get("replicas", 1):
        import_blocker = PLACE.IMPORT_GUARD.pending(current, ns, kget)
        if import_blocker:
            plan["blocked"] = True
            plan["warnings"].append(import_blocker)
    additions = [row.get("name") for row in config.get("containers") or [] if row.get("new") is True]
    removals = config.get("remove_containers") or []
    if additions or removals:
        exposed = [port for container in config.get("containers") or []
                   for port in container.get("ports") or [] if port.get("expose")]
        if exposed and config.get("manage_ports"):
            SVC._ports({"ports": [{"name": port.get("name"), "port": port.get("host") or port.get("container"),
                                      "target_port": port.get("container"), "protocol": port.get("protocol") or "TCP"}
                                     for port in exposed]})
        plan["container_changes"] = {"added": additions, "removed": removals}
        plan["requires_confirmation"] = True
        plan["warnings"].append("Changing the containers replaces every pod in this app. Removed containers stop. Persistent volumes and their data are kept.")
    if config.get("lan"):
        plan["warnings"].append("LAN network attachment availability is not guaranteed by the memory and placement review")
    return prepared, context, plan


def workload_edit_payload(ns, name, deployment, hardware_definitions=None, services=None):
    """Return pod-level settings plus an editable record for every app container."""
    pspec = deployment["spec"]["template"]["spec"]
    if services is None:
        try:
            services = kget(f"/api/v1/namespaces/{ns}/services").get("items", [])
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise ValueError(f"{name}'s Services could not be read, so which ports it exposes is not known. "
                                 f"Try again in a moment ({str(error)[:120]}).") from error
            services = []       # a 404 listing a namespace's Services: there are none
        except Exception as error:
            # Opened with no Service, every port would show unexposed, and
            # saving would remove the Service and release its address.
            raise ValueError(f"{name}'s Services could not be read, so which ports it exposes is not known. "
                             f"Try again in a moment ({str(error)[:120]}).") from error
    listeners = _service_listeners(deployment, services)
    annotations = deployment["metadata"].get("annotations", {}) or {}
    definitions = hardware_definitions if hardware_definitions is not None else HW.features()
    # Variables kept in the workload's own Secret are edited like any other.
    kept, own_secret = ENVSEC.values(ns, deployment, kget), ENVSEC.own(deployment)
    # A Secret that could not be read is said, never shown as "no values" (#1001).
    unread, kept = kept is None, kept or {}
    volumes = {volume.get("name"): volume for volume in pspec.get("volumes", []) or []}

    def source_label(volume):
        if volume.get("persistentVolumeClaim"):
            return volume["persistentVolumeClaim"].get("claimName", "")
        for field, label in (("configMap", "ConfigMap"), ("secret", "Secret")):
            if volume.get(field):
                return f"{label} {volume[field].get('name', '')}".strip()
        if volume.get("hostPath"):
            return volume["hostPath"].get("path", "host path")
        if "emptyDir" in volume:
            return "temporary storage"
        return "Kubernetes volume"

    def storage_kind(volume):
        """Map a pod volume onto the storage picker's vocabulary.

        Only claims, host paths and emptyDir are editable as storage. ConfigMap
        and Secret volumes are Kubernetes wiring that the editor shows but does
        not offer to repoint.
        """
        if volume.get("persistentVolumeClaim"):
            return "existing", volume["persistentVolumeClaim"].get("claimName", "")
        if volume.get("hostPath"):
            return "host", volume["hostPath"].get("path", "")
        if "emptyDir" in volume:
            empty = volume.get("emptyDir") or {}
            if str(empty.get("medium", "")).lower() == "memory":
                return "memory", str(empty.get("sizeLimit", "") or "")
            return "ephemeral", ""
        for field in ("configMap", "secret"):
            if volume.get(field):
                return field, volume[field].get("name", volume[field].get("secretName", ""))
        return "other", ""

    def env_reference(item):
        ref = item.get("valueFrom", {}) or {}
        for field, label in (("secretKeyRef", "Secret"), ("configMapKeyRef", "ConfigMap")):
            if ref.get(field):
                value = ref[field]
                return f"{label} {value.get('name', '')} · {value.get('key', '')}".strip(" ·")
        if ref.get("fieldRef"):
            return f"Pod field · {ref['fieldRef'].get('fieldPath', '')}".strip(" ·")
        if ref.get("resourceFieldRef"):
            return f"Resource field · {ref['resourceFieldRef'].get('resource', '')}".strip(" ·")
        return "Managed Kubernetes reference"

    # Its out-of-memory stops, read once for every container's Memory max
    # advice; None when the record could not be read, which the advice says.
    # Imported here: homestead_restarts imports this module.
    import homestead_restarts as RESTARTS
    uid = deployment["metadata"].get("uid", "")
    try:
        kill_records = RESTARTS.for_app(ns, name, "Deployment", uid)["records"] if uid else []
    except SHARED.Unreadable:
        kill_records = None
    kills_since = time.time() - USAGE.WINDOW_DAYS * 86400
    tier = PRIORITY.tier_of(pspec)[0]

    containers = []
    for container in pspec.get("containers", []) or []:
        mounts, hardware = [], []
        for mount in container.get("volumeMounts", []) or []:
            volume = volumes.get(mount.get("name"), {})
            kind, value = storage_kind(volume)
            host_path = (volume.get("hostPath") or {}).get("path", "").rstrip("/")
            mount_path = str(mount.get("mountPath") or "").rstrip("/")
            device = False
            for feature in definitions:
                expected_host = feature["host_path"].rstrip("/")
                if (host_path == expected_host or host_path.startswith(expected_host + "/")) and mount_path == feature["container_path"].rstrip("/"):
                    device = True
                    if feature["id"] not in hardware:
                        hardware.append(feature["id"])
            mounts.append({"name": mount.get("name", ""), "path": mount.get("mountPath", ""),
                           "source": source_label(volume), "read_only": bool(mount.get("readOnly", False)),
                           "sub_path": mount.get("subPath", ""),
                           "kind": kind, "value": value,
                           "managed": device or kind in ("configMap", "secret", "other")})
        own_values = kept.get(container.get("name"), {})
        literals = {item["name"]: item.get("value", "") if "valueFrom" not in item else own_values[item["name"]]
                    for item in container.get("env", []) or []
                    if item.get("name") and ("valueFrom" not in item or item["name"] in own_values)}
        refs = [{"name": item["name"], "source": env_reference(item)}
                for item in container.get("env", []) or []
                if item.get("name") and item.get("valueFrom") and item["name"] not in own_values]
        requests = (container.get("resources", {}) or {}).get("requests", {}) or {}
        limits = (container.get("resources", {}) or {}).get("limits", {}) or {}
        used = USAGE.summary(ns, name, container.get("name", ""), requests, limits, tier=tier)
        # Stops at the limit the form sets; with none set, at any limit (a
        # namespace default, a webhook), which the advice names.
        stops = None if kill_records is None else RESTARTS.memory_stops(
            kill_records, container.get("name", ""), limits.get("memory") or RESTARTS.ANY_LIMIT, kills_since)
        containers.append({
            "original_name": container.get("name", ""), "name": container.get("name", ""),
            "image": container.get("image", ""), "cpu": requests.get("cpu", ""), "memory": requests.get("memory", ""),
            "memory_limit": limits.get("memory", ""),
            "usage": used,
            "limit_advice": USAGE.limit_advice(
                used, limits, None if stops is None else stops["kills"], tier=tier, at_least=bool(stops and stops["at_least"]),
                outside="" if stops is None or limits.get("memory") else stops["limit"]),
            "env": literals, "env_refs": refs, "secret_env": sorted(own_values),
            "ports": [{"container": port.get("containerPort"), "name": port.get("name", ""),
                       "protocol": port.get("protocol", "TCP"),
                       "host": listeners.get((str(port.get("protocol") or "TCP").upper(),
                                              port.get("containerPort")), port.get("containerPort")),
                       "expose": (str(port.get("protocol") or "TCP").upper(),
                                  port.get("containerPort")) in listeners}
                      for port in container.get("ports", []) or []],
            "hardware": hardware,
            "volumes": [m for m in mounts if m["name"] != PRIV.TUN_VOLUME],
            "privileges": PRIV.read(container, pspec),
        })
    detected = HW.workload_features(pspec, annotations, definitions)
    assigned = {feature for container in containers for feature in container["hardware"]}
    if containers:
        containers[0]["hardware"].extend(feature for feature in detected if feature not in assigned)
    first = containers[0] if containers else {"name": "", "image": "", "cpu": "", "memory": "", "memory_limit": "", "env": {}, "ports": [], "volumes": []}
    reusable = []
    device_paths = {feature["host_path"].rstrip("/") for feature in definitions}
    for volume in pspec.get("volumes", []) or []:
        kind, value = storage_kind(volume)
        if kind not in ("existing", "host", "ephemeral", "memory"):
            continue
        if kind == "host" and any(value.rstrip("/") == device or value.rstrip("/").startswith(device + "/")
                                  for device in device_paths):
            continue
        reusable.append({"name": volume.get("name", ""),
                         "kind": {"existing": "pvc", "ephemeral": "emptyDir"}.get(kind, kind),
                         "source": value})
    replicas = deployment["spec"].get("replicas", 1) or 0
    try:
        parked = int(annotations.get(LC.AUTOSTART_REPLICAS, "") or 0)
    except ValueError:
        parked = 0
    return {
        "ns": ns, "name": name, "pod_hostname": pspec.get("hostname", ""),
        "service_links": pspec.get("enableServiceLinks") is not False,
        "replicas": replicas, "autostart": replicas > 0,
        "start_replicas": replicas or parked or 1, "containers": containers,
        **({"secret_env_unread": ENVSEC.UNREAD} if unread else {}),
        "pod_volumes": reusable,
        "hardware": detected, "icon": NAMES.read(annotations, "icon-source") or NAMES.read(annotations, "icon"),
        # How it is monitored, so Edit shows it rather than Automatic - and
        # saving an edit keeps it.
        "answer_check": NAMES.read(annotations, "uptime"),
        # Its pin, or else its preference: Edit only sends this back when a person changes it.
        "node": pspec.get("nodeSelector", {}).get("kubernetes.io/hostname", "") or PLACE.preferred_host(pspec),
        "placement": AFFINITY.public(deployment),
        "failover": FAILOVER.mode_of(pspec), "failover_seconds": FAILOVER.seconds_of(pspec),
        # Homestead's own follows the apps': critical once any is (PRIORITY.protect).
        "priority": "self" if is_self(ns, name) else PRIORITY.tier_of(pspec)[0], "priority_class": PRIORITY.tier_of(pspec)[1],
        # Flux or Argo CD when they apply it: Edit then shows its tier read-only (#429).
        "priority_owner": "" if is_self(ns, name) else (UPDATES.managed_by(deployment) or {}).get("by", ""),
        # #430: "group" for an app that follows its group, its group, and that group's tier.
        **({} if is_self(ns, name) else GROUPS.edit_fields(deployment, PRIORITY.tier_of(pspec)[0], kget)),
        "lan": LAN.read(deployment),
        "network_mode": "host" if pspec.get("hostNetwork") else "",
        # Starts after (#746): the setting, and whether its gate is in the template.
        "starts_after": START_ORDER.read(deployment), "start_gate": START_ORDER.gate_state(deployment),
        "has_service": bool(listeners),
        "seed_configs": WORKLOAD_EDIT.seed_configs(ns, deployment),
        "container_name": first["name"], "image": first["image"], "cpu": first["cpu"], "memory": first["memory"],
        "memory_limit": first["memory_limit"],
        "env": first["env"], "ports": first["ports"], "volumes": first["volumes"], "gpu": "igpu" in detected,
    }


# Its routes and who may use them (homestead_routes.py). server.py checks
# /api/move's target is an app before it gets here.
ROUTES = {
    ("GET", "/api/workloads"): ("viewer", workloads_page),
    ("GET", "/api/workloads/start-plan"): ("viewer", lambda request: workload_start_plan(
        _arg(request, "ns"), _arg(request, "name"), int((request.query.get("replicas") or [1])[0]))),
    ("GET", "/api/workload"): ("viewer", edit_form),
    ("GET", "/api/logs"): ("viewer", logs),
    ("GET", "/api/logs/search"): ("viewer", search_logs),
    ("POST", "/api/workloads/logo"): ("operator", lambda request: set_workload_logos(request.body)),
    ("POST", "/api/workloads/failover"): ("operator", set_failover),
    ("POST", "/api/workload/primary-port"): ("operator", set_primary_port),
    ("POST", "/api/scale"): ("operator", scale),
    ("POST", "/api/restart"): ("operator", lambda request: restart_workload(request.body["ns"], request.body["name"])),
    ("POST", "/api/edit/preview"): ("operator", preview_edit),
    ("POST", "/api/edit"): ("operator", edit),
    ("POST", "/api/move/preview"): ("operator", lambda request: preview_host_move(request.body)),
    ("POST", "/api/move"): ("operator", move_to_host),
}
