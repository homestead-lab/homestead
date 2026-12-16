"""Homestead's own permissions, kept in step with its release.

The in-app update replaces Homestead's image and nothing else, so a release
that needed a new permission used to need someone to re-apply the manifest by
hand. The manifest now travels inside the image, like the node probe's
scripts, and on start Homestead makes the ClusterRole it is bound to match the
one this release describes - adding what a new feature needs and dropping what
an old one no longer does - and keeps its binding pointed at itself alone.
That takes the right to edit its own role (escalate included), granted once by
deploy/rbac.yaml; without it, Settings shows the one command that grants it.
"""
import copy
import json
import os
import re
import shlex
import time
import urllib.error

import homestead_kube as KUBE
import homestead_names as NAMES
import homestead_yaml as YAML
import homestead_shared as SHARED

kget = ksend = None
NS = "lab"                # Homestead's own namespace
DATA_DIR = "/data"
VERSION = ""
POD = os.environ.get("HOSTNAME", "")
BRAND = NAMES.BRAND
HERE = os.path.dirname(os.path.abspath(__file__))
MANIFESTS = (os.path.join(HERE, "deploy.yaml"), os.path.join(HERE, "..", "deploy", "deploy.yaml"))
RBAC_URL = "https://raw.githubusercontent.com/homestead-lab/homestead/{ref}/deploy/rbac.yaml"
RBAC_NS = "lab"           # the namespace deploy/rbac.yaml names
CHART = "oci://ghcr.io/homestead-lab/charts/homestead"
# The Helm release Homestead was installed as: the chart sets it, so it is
# known even when Homestead can read nothing of its own.
HELM_RELEASE_ENV = "HOMESTEAD_HELM_RELEASE"
# What may go into a command a person copies into a shell.
NAME = re.compile(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?")      # a DNS-1123 label
RELEASE_MAX, NAMESPACE_MAX = 53, 63
CHART_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z]+(\.[0-9A-Za-z]+)*)?", re.ASCII)
LAST = {"state": "pending", "detail": "Homestead has not checked its permissions yet"}


def bind(_kget, _ksend, namespace, version="", data_dir="/data"):
    global kget, ksend, NS, VERSION, DATA_DIR
    kget, ksend, NS, VERSION, DATA_DIR = _kget, _ksend, namespace, version, data_dir


def _note(result):
    LAST.clear()
    LAST.update(result, checked_at=int(time.time()))
    return status()


def status():
    fix = permissions_fix()
    result = dict(LAST, command=fix.get("command", ""))
    if fix.get("note"):
        result["command_note"] = fix["note"]
    return result


def command():
    """The one command that lets Homestead look after its own permissions, or ""."""
    return permissions_fix().get("command", "")


def plain_name(value, limit):
    return isinstance(value, str) and len(value) <= limit and bool(NAME.fullmatch(value))


def helm_upgrade(release, namespace, version):
    """Upgrade the release to this version's chart, keeping the values set at install.

    Not --reuse-values: that renders the new chart with the old chart's
    values.yaml, so a value the chart gained since is missing (2.8.301's samba
    fails the template) and the old default repository comes back. The tag is
    set empty: the documented upgrade stored a pinned one, and an empty tag is
    the chart's own appVersion (_helpers.tpl), so the pin is cleared and later
    upgrades follow the chart."""
    return shlex.join(["helm", "upgrade", release, CHART, "-n", namespace, "--version", version,
                       "--reset-then-reuse-values", "--set-string", "image.tag=", "--wait", "--timeout", "5m"])


def permissions_fix(version=None, ref=None):
    """What grants Homestead its permissions on this install: {"command", "note"}.

    deploy/rbac.yaml names lab/homestead. Applied to an install elsewhere it
    rebinds Homestead's role to an account Homestead does not run as, and
    Homestead cannot undo that, because the right to do so came from the role.
    A Helm install gets its permissions from the chart; any other install
    outside lab has to change the file's namespaces first."""
    version = VERSION if version is None else version
    release = os.environ.get(HELM_RELEASE_ENV, "")
    if release:
        note = ("Homestead was installed with Helm, and its permissions come with the chart. "
                "Upgrade the release to this version's chart; run once, wherever you use Helm. Needs Helm 3.14 or later.")
        if not plain_name(release, RELEASE_MAX) or not plain_name(NS, NAMESPACE_MAX) \
                or not CHART_VERSION.fullmatch(version or ""):
            return {"note": "Homestead was installed with Helm, and its permissions come with the chart: "
                            "upgrade the Helm release to this version's chart. "
                            "The command cannot be given, because the release, its namespace or this version is not a plain name."}
        return {"command": helm_upgrade(release, NS, version), "note": note}
    if ref is None:
        ref = f"v{version}" if re.fullmatch(r"\d+\.\d+\.\d+", version or "") else "main"
    url = RBAC_URL.format(ref=ref)
    if NS == RBAC_NS:
        return {"command": f"kubectl apply -f {url}"}
    where = NS if plain_name(NS, NAMESPACE_MAX) else "another namespace"
    return {"note": f"Homestead runs in {where}, and deploy/rbac.yaml names {RBAC_NS}: "
                    f"applied as it is, it would take Homestead's permissions away. Download {url}, "
                    "change its namespaces to the ones Homestead and your apps use, then apply it with kubectl. "
                    "If Homestead was installed with Helm, upgrade the release to this version's chart instead."}


def _get(path):
    return KUBE.get_optional(path, read=kget)


# ------------------------------------------------------------ the manifest
def manifest_documents(path=None):
    for candidate in ([path] if path else MANIFESTS):
        try:
            with open(candidate, encoding="utf-8") as handle:
                text = handle.read()
        except OSError:
            continue
        return [YAML.loads(doc) for doc in re.split(r"(?m)^---\s*$", text) if doc.strip()]
    return []


def desired_rules(path=None):
    for doc in manifest_documents(path):
        if doc.get("kind") == "ClusterRole":
            return json.loads(json.dumps(doc.get("rules") or []))
    return []


def _grants(rule):
    names = rule.get("resourceNames") or [None]
    for group in rule.get("apiGroups") or [""]:
        for resource in rule.get("resources") or []:
            for verb in rule.get("verbs") or []:
                for name in names:
                    yield group, resource, verb, name


def _covers(rule, grant):
    group, resource, verb, name = grant

    def has(values, value):
        return "*" in (values or []) or value in (values or [])
    if not (has(rule.get("apiGroups") or [""], group) and has(rule.get("resources"), resource)
            and has(rule.get("verbs"), verb)):
        return False
    names = rule.get("resourceNames") or []
    return not names or (name is not None and name in names)


def _written(rule):
    """A rule as a comparable value: its lists sorted, empty fields dropped."""
    return tuple(sorted((key, tuple(sorted(value)) if isinstance(value, list) else value)
                        for key, value in rule.items() if value))


def missing(live, wanted):
    """What `wanted` grants that `live` does not."""
    return [grant for rule in wanted for grant in _grants(rule)
            if not any(_covers(have, grant) for have in live)]


# ------------------------------------------------------------ who am I
def identity():
    """This pod's service account."""
    if not POD:
        raise ValueError("Homestead is not running in a pod")
    pod = kget(f"/api/v1/namespaces/{NS}/pods/{POD}")
    return {"account": (pod.get("spec") or {}).get("serviceAccountName") or "default"}


def _binding_path():
    return f"/apis/rbac.authorization.k8s.io/v1/clusterrolebindings/{BRAND}"


def _role_path(name):
    return f"/apis/rbac.authorization.k8s.io/v1/clusterroles/{name}"


def _subject(account):
    return {"kind": "ServiceAccount", "name": account, "namespace": NS}


def bound_role(account):
    """The ClusterRole Homestead's binding gives this account, if it does.
    Only a refusal (403) or no binding (404) is an answer; any other error is
    raised, so it is not mistaken for missing permissions (#1733)."""
    try:
        binding = _get(_binding_path())
    except urllib.error.HTTPError as error:     # _get already answers None for a 404
        if error.code != 403:
            raise
        return ""
    if not binding or (binding.get("roleRef") or {}).get("kind") != "ClusterRole":
        return ""
    if any(s.get("kind") == "ServiceAccount" and s.get("name") == account and s.get("namespace", NS) == NS
           for s in binding.get("subjects") or []):
        return binding["roleRef"]["name"]
    return ""


def _own_binding(account):
    """Homestead's binding names Homestead and nothing else."""
    try:
        binding = _get(_binding_path())
        subjects = [{k: s.get(k) for k in ("kind", "name", "namespace")} for s in (binding or {}).get("subjects") or []]
        if not binding or subjects == [_subject(account)]:
            return ""
        body = copy.deepcopy(binding)
        body["subjects"] = [_subject(account)]
        ksend("PUT", _binding_path(), body)
        dropped = [s["name"] for s in subjects if s.get("name") != account]
        return f"its binding no longer names {', '.join(dropped)}" if dropped else ""
    except Exception:
        return ""


# ------------------------------------------------------------ permissions
def _plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def reconcile():
    """Make Homestead's ClusterRole this release's, if it is allowed to."""
    wanted = desired_rules()
    if not wanted:
        return _note({"state": "unknown", "detail": "this image carries no permission list"})
    try:
        me = identity()
    except Exception as error:
        return _note({"state": "unknown", "detail": f"Homestead could not tell what it runs as: {str(error)[:120]}"})
    try:
        role = bound_role(me["account"])
    except Exception as error:
        return _note({"state": "unknown", "detail": f"Homestead could not read its role binding: {str(error)[:120]}"})
    if not role:
        return _note({"state": "manual", "account": me["account"],
                      "detail": "Homestead cannot see its own permissions. Run the command once."})
    why = "it is not there"
    try:
        live = _get(_role_path(role))       # None: the role is not there
    except urllib.error.HTTPError as error:
        if error.code != 403:               # only a refusal is an answer (#1733)
            return _note({"state": "unknown", "detail": f"Homestead could not read its role {role}: {str(error)[:120]}"})
        live, why = None, str(error)[:100]
    except Exception as error:
        return _note({"state": "unknown", "detail": f"Homestead could not read its role {role}: {str(error)[:120]}"})
    if live is None:
        return _note({"state": "manual", "account": me["account"], "role": role,
                      "detail": f"Homestead cannot read its role {role}: {why}"})
    rules = live.get("rules") or []
    gaps, surplus = missing(rules, wanted), missing(wanted, rules)
    # Rules the manifest does not list, even ones a broader rule already
    # covers: the role is kept exactly as written, so it reads the same.
    written = [_written(rule) for rule in wanted]
    extra = [rule for rule in rules if _written(rule) not in written]
    tidied = _own_binding(me["account"])
    if not gaps and not surplus and not extra:
        return _note({"state": "current", "account": me["account"], "role": role,
                      "detail": f"{role} matches this release" + (f"; {tidied}" if tidied else "")})
    body = {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRole",
            "metadata": {k: v for k, v in (live.get("metadata") or {}).items()
                         if k in ("name", "labels", "annotations", "resourceVersion")},
            "rules": wanted}
    try:
        ksend("PUT", _role_path(role), body)
    except urllib.error.HTTPError as error:
        return _note({"state": "manual", "account": me["account"], "role": role, "missing": len(gaps),
                      "detail": f"this release needs {_plural(len(gaps), 'permission')} {role} does not have, "
                                f"and Homestead may not change its role itself (HTTP {error.code}); run the command once"})
    changes = [f"added {_plural(len(gaps), 'permission')}"] if gaps else []
    removed = len(surplus) or len(extra)
    changes += [f"removed {_plural(removed, 'permission')} it no longer uses"] if removed else []
    return _note({"state": "updated", "account": me["account"], "role": role, "added": len(gaps),
                  "removed": removed, "detail": f"{role} updated: {' and '.join(changes)}"})


# ------------------------------------------------- the old annotation domain
# Homestead was once called harvUI and wrote harvui.io/* keys. This moves any
# still on an object's own metadata to homestead.io/*, once, and can go in a
# later release. Only metadata is touched - never a pod template or a selector -
# so nothing restarts; a harvui.io key left inside a pod template is inert.
OLD_DOMAIN = "harvui.io/"
ADOPT = (("", "v1", "nodes", False), ("", "v1", "services", True), ("", "v1", "persistentvolumeclaims", True),
         ("", "v1", "configmaps", True), ("", "v1", "secrets", True),
         ("apps", "v1", "deployments", True), ("apps", "v1", "statefulsets", True),
         ("apps", "v1", "daemonsets", True), ("kubevirt.io", "v1", "virtualmachines", True))


def old_label(meta, suffix):
    """A label still under the old domain, for kinds ADOPT does not cover:
    the CronJobs Schedules made before the rename keep harvui.io/managed."""
    return ((meta or {}).get("labels") or {}).get(OLD_DOMAIN + suffix)


def _renamed(values):
    """The patch that moves each old key to its new name, keeping a newer value that is already there."""
    change = {}
    for key, value in (values or {}).items():
        if key.startswith(OLD_DOMAIN):
            new = NAMES.DOMAIN + "/" + key[len(OLD_DOMAIN):]
            if new not in values:
                change[new] = value
            change[key] = None
    return change


def adopt_old_keys():
    """Rewrites harvui.io/* labels and annotations as homestead.io/*, once."""
    marker = os.path.join(DATA_DIR, "old-keys-adopted")
    if os.path.exists(marker):
        return {"done": True, "changed": 0}
    changed, failed = 0, 0
    for group, version, plural, namespaced in ADOPT:
        base = f"/apis/{group}/{version}" if group else f"/api/{version}"
        try:
            items = kget(f"{base}/{plural}").get("items", [])
        except Exception:
            if group == "kubevirt.io":
                continue
            failed += 1
            continue
        for item in items:
            meta = item.get("metadata") or {}
            annotations = _renamed(meta.get("annotations"))
            labels = _renamed(meta.get("labels"))
            if not annotations and not labels:
                continue
            path = (f"{base}/namespaces/{meta.get('namespace')}/{plural}/{meta['name']}" if namespaced
                    else f"{base}/{plural}/{meta['name']}")
            try:
                if plural == "secrets":
                    # Homestead may update Secrets but not patch them.
                    body = copy.deepcopy(item)
                    for field, change in (("annotations", annotations), ("labels", labels)):
                        values = body["metadata"].setdefault(field, {})
                        for key, value in change.items():
                            if value is None:
                                values.pop(key, None)
                            else:
                                values[key] = value
                    ksend("PUT", path, body)
                else:
                    patch = {"metadata": {k: v for k, v in (("annotations", annotations), ("labels", labels)) if v}}
                    ksend("PATCH", path, patch, ctype="application/merge-patch+json")
                changed += 1
            except Exception:
                failed += 1
    if not failed:
        try:
            with SHARED.write_scope(marker):
                os.makedirs(DATA_DIR, exist_ok=True)
                with open(marker, "w", encoding="utf-8") as handle:
                    handle.write(str(int(time.time())))
        except OSError:
            pass
    return {"done": not failed, "changed": changed, "failed": failed}


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("POST", "/api/self/permissions"): ("admin", lambda request: reconcile()),
}
