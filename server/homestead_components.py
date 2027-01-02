"""What the platform runs, what is newer, and moving it on.

The platform under the apps: the cluster itself (Harvester, k3s or RKE2),
Longhorn, KubeVirt and CDI beside it, and on k3s and RKE2 the two network
parts Homestead installs - kube-vip for VIPs, Multus for a VM's or
container's own LAN address. The last two are Helm charts, so their versions
are the charts', read from each chart repository's index. For each this reads the
version running and the releases published, and works out the next version
to go to - one minor version at a time, as each project supports: the newest
patch of the minor it is on, else the newest of the next minor. Going
further means doing that again.

How each moves on depends on who put it there:

* Harvester brings its own Longhorn and KubeVirt and upgrades them with
  itself; they are shown, never upgraded apart from it. Harvester itself is
  upgraded by an Upgrade object for a version Harvester offers - what its own
  dashboard's Upgrade button makes.
* k3s and RKE2 are upgraded by Rancher's system-upgrade-controller: Plans say
  the version, and it upgrades the servers one at a time, then the agents.
  Homestead installs the controller (a chart through the Helm controller, as
  its add-ons are) the first time.
* Helm-managed components move on by changing their HelmChart. KubeVirt and
  CDI installed from upstream manifests use that same method after explicit
  management is enabled (the host installer marks new installs). External
  managers retain control of their installations.
"""
import calendar
import functools
import re
import time
import urllib.error
import urllib.parse

import homestead_cache as CACHE
import homestead_cordon as CORDON
import homestead_fetch as FETCH
import homestead_forced as FORCED
import homestead_read_deadline as DEADLINE
import homestead_helm as HELM
import homestead_job_kinds as JOB_KINDS
import homestead_cancel_rerun as RERUN
import homestead_kube as KUBE
import homestead_live_combination as LIVE_COMBINATION
from homestead_combinations import parse_version as parse
import homestead_operations as OPS
import homestead_storage_conflicts as STORAGE_CONFLICTS
import homestead_upgrade_check as UPGRADE_CHECK
import homestead_routes
import homestead_operator_manifests as OPERATOR_MANIFESTS
import homestead_names as NAMES
import homestead_validated as VALIDATED
import homestead_validation_parts as PARTS
from homestead_validation_parts import CHART_INDEX, chart_index

kget = ksend = None
ktext = None            # path -> plain text: a pod's log
platform = None        # force -> what the cluster has, from homestead_platform
helm_upgrade = None    # HELM.upgrade
addons = None          # homestead_addons: chart_archive, kubevirt_cr, cdi_cr, fetch
fetch_json = None      # url -> parsed JSON

RELEASES_TTL = 12 * 3600
_releases = {}
GITHUB = "https://api.github.com/repos/{}/releases?per_page=60"
REPOS = {**PARTS.RELEASE_REPOS, "harvester": "harvester/harvester"}
CHANNELS = {"k3s": "https://update.k3s.io/v1-release/channels", "rke2": "https://update.rke2.io/v1-release/channels"}
CHANNEL_REPOS = PARTS.DISTRIBUTIONS
NOTES = {key: f"https://github.com/{repo}/releases/tag/{{}}" for key, repo in PARTS.RELEASE_REPOS.items()}
HELM_NS = "kube-system"
CHARTS = {key: spec.helm_release for key, spec in PARTS.REGISTRY.items() if spec.helm_release}
NOTES.update({"kube-vip": "https://github.com/kube-vip/helm-charts/releases/tag/kube-vip-{}",
              # rke2-charts keeps its sources on main-source; its main branch has no packages.
              "multus": "https://github.com/rancher/rke2-charts/tree/main-source/packages/rke2-multus"})
SUC_CHART = "homestead-system-upgrade"
SUC_NS = "system-upgrade"
SUC = "https://github.com/rancher/system-upgrade-controller/releases"
PLANS = "/apis/upgrade.cattle.io/v1/namespaces/system-upgrade/plans"
PLAN_NAMES = ("homestead-server", "homestead-agent")
CONTROL_PLANE = "node-role.kubernetes.io/control-plane"
CONTROLLER_WAIT = 15 * 60
JOB_FINISH_WAIT = 10 * 60
# No further node on the new version for this long: the upgrade has stalled.
NODE_WAIT = 45 * 60
# How long an ended upgrade waits for a host its job cordoned to be safe to uncordon.
RELEASE_WAIT = 15 * 60
# On a node: the cordon an upgrade job of this Homestead job made, so its end
# uncordons that and nothing someone else cordoned. The value is the job's id.
CORDON_MARK = NAMES.key("upgrade-cordon")
# Jobs that work on a host (or on every host): a host one of them is on keeps its cordon.
# The kinds of job that cordon a host live in homestead_job_kinds.
HOST_CORDON_KINDS = JOB_KINDS.HOST_CORDON_KINDS
# Of those, the ones that work across hosts in turn: every host counts as theirs.
EVERY_HOST = ("os-rollout", "cluster-shutdown", "longhorn-v2-cleanup")
UNSCHEDULABLE_TAINT = "node.kubernetes.io/unschedulable"
# A cordon taint's time comes from the control plane's clock, an upgrade pod's
# cordon step start from its host's kubelet: allow this much between the two.
CORDON_CLOCK_SKEW = 5
WRITE_ATTEMPTS = 4


def bind(_kget, _ksend, _platform, _helm_upgrade, _addons, _fetch_json=None, _ktext=None):
    global kget, ksend, platform, helm_upgrade, addons, fetch_json, ktext
    kget, ksend, platform, helm_upgrade, addons = _kget, _ksend, _platform, _helm_upgrade, _addons
    ktext = _ktext
    fetch_json = _fetch_json or _get_json
    import homestead_lhv2_upgrade as V2
    V2.bind(_kget, _ksend, _platform, longhorn_version, parse)


# GitHub's release lists (rke2's 60 were 7.4 MB in Nov 2026) and the channel servers.
RELEASES_MAX_BYTES = 32 << 20
RELEASES_DEADLINE = 60


def _get_json(url):
    return FETCH.get_json(url, headers={"Accept": "application/json", "User-Agent": "Homestead"},
                          limit=RELEASES_MAX_BYTES, seconds=RELEASES_DEADLINE, timeout=12,
                          what=f"the release list from {url.split('/')[2]}")


# ------------------------------------------------------------------ versions
def next_step(current, available):
    """The version to go to next: the newest patch of this minor, else the
    newest of the next minor. None when this is the newest there is."""
    here = parse(current)
    if not here:
        return None
    newer = [v for v in available if parse(v) and parse(v) > here]
    same = [v for v in newer if parse(v)[:2] == here[:2]]
    if same:
        return max(same, key=parse)
    following = [v for v in newer if parse(v)[:2] == (here[0], here[1] + 1)]
    return max(following, key=parse) if following else None


@DEADLINE.outside()
def releases(kind, force=False):
    """Published releases, stable only, cached for half a day: ([versions], error)."""
    cached = _releases.get(kind)
    if cached and not force and time.time() - cached["at"] < RELEASES_TTL:
        return cached["value"], cached["error"]
    value, error, source = [], "", ""
    try:
        if kind in CHART_INDEX:
            url, chart = CHART_INDEX[kind]
            pairs = chart_index(addons.fetch(url)[0], chart)
            _apps[kind] = dict(pairs)
            value = [version for version, _ in pairs]
        elif kind in CHANNELS:
            value = channel_releases(kind)
        else:
            repo = REPOS[kind]
            try:
                value = [row.get("tag_name", "") for row in fetch_json(GITHUB.format(repo))
                         if not row.get("prerelease") and not row.get("draft")]
                source = GITHUB.format(repo)
            except urllib.error.URLError as failure:
                # A shared runner can be rate-limited or refused a connection
                # to the API. Verify the same repository's public stable history.
                # Never turn certificate failures or other HTTP errors into a fallback.
                if isinstance(failure, urllib.error.HTTPError):
                    if failure.code not in (403, 429):
                        raise
                elif not isinstance(failure.reason, ConnectionRefusedError):
                    raise
                base = f"https://github.com/{repo}/releases"
                value = _public_release_history(repo, base)
                source = base + "?q=prerelease%3Afalse"
        spec = PARTS.REGISTRY.get(kind)
        accepts = spec.accepts if spec else parse
        value = sorted({v for v in value if accepts(v)}, key=parse, reverse=True)
    except Exception as err:
        error = str(err)[:160]
        value = (cached or {}).get("value") or []
    _releases[kind] = {"at": time.time(), "value": value, "error": error, "source": source}
    return value, error


def _public_release_history(repo, base):
    """The public release search, up to the same 60 results as the REST request."""
    tags = set()
    deadline = time.monotonic() + RELEASES_DEADLINE
    for page in range(1, 7):
        if time.monotonic() >= deadline:
            raise TimeoutError("GitHub's public release search took too long")
        payload = fetch_json(f"{base}?expanded=false&page={page}&q=prerelease%3Afalse")["payload"]
        route = payload["releasesIndexRoute"]
        markup = payload["releasesIndexRoute.Results"]["value"]
        upstream = route["repository"]
        if (f"{upstream['ownerLogin']}/{upstream['name']}".lower() != repo.lower() or route["selectedPage"] != "releases"
                or route["filterPhrase"] != "prerelease:false" or route["page"] != page or route["expanded"] is not False
                or not isinstance(route["toc"], list) or not isinstance(markup, str)):
            raise ValueError("GitHub did not return the requested stable release history")
        for entry in route["toc"]:
            anchor = entry["anchorId"]
            tag = anchor.removeprefix("release-")
            if (tag == anchor or not tag or tag in tags or
                    f'href="/{repo}/releases/tag/{urllib.parse.quote(tag, safe="")}"' not in markup):
                raise ValueError("GitHub returned an unverifiable release entry")
            tags.add(tag)
        if len(route["toc"]) < 10 and 'rel="next"' not in markup:
            break
    if not tags:
        raise ValueError("GitHub did not return any published stable releases")
    return list(tags)


def channel_releases(kind):
    """The newest release of each minor of k3s or RKE2: from Rancher's
    channel server, or - when it does not answer, as it stopped doing in
    October 2026 - from the project's own GitHub releases."""
    try:
        data = fetch_json(CHANNELS[kind]).get("data") or []
        # One channel per minor (v1.31, v1.32 ...), each naming its newest.
        value = [row.get("latest", "") for row in data
                 if re.fullmatch(r"v\d+\.\d+", str(row.get("name") or row.get("id") or ""))]
        if value:
            return value
    except Exception:
        pass
    newest = {}
    for row in fetch_json(GITHUB.format(CHANNEL_REPOS[kind])):
        tag, version = row.get("tag_name", ""), parse(row.get("tag_name", ""))
        # A release of the distribution itself (v1.33.5+k3s1), never a test build.
        if row.get("prerelease") or row.get("draft") or not PARTS.REGISTRY[kind].accepts(tag):
            continue
        if version > (parse(newest.get(version[:2], "")) or ()):
            newest[version[:2]] = tag
    return list(newest.values())


_apps = {}


def app_version(kind, chart_version):
    """What a chart version installs: kube-vip chart 0.11.1 is kube-vip v1.2.3."""
    return _apps.get(kind, {}).get(chart_version, "")


# ------------------------------------------------------------------ installed
def _get(path):
    try:
        return kget(path)
    except Exception:
        return None


def _items(path):
    found = _get(path)
    return (found or {}).get("items", []) if isinstance(found, dict) else []


def _tag(image):
    return image.rsplit(":", 1)[-1] if ":" in str(image or "").rsplit("/", 1)[-1] else ""


def longhorn_version():
    setting = _get("/apis/longhorn.io/v1beta2/namespaces/longhorn-system/settings/current-longhorn-version")
    value = str((setting or {}).get("value") or "")
    if parse(value):
        return value if value.startswith("v") else f"v{value}"
    manager = _get("/apis/apps/v1/namespaces/longhorn-system/daemonsets/longhorn-manager") or {}
    containers = (((manager.get("spec") or {}).get("template") or {}).get("spec") or {}).get("containers") or []
    tag = _tag(containers[0].get("image")) if containers else ""
    return tag if parse(tag) else ""


def _operator_version(path, field):
    rows = _items(path)
    if not rows:
        return "", ""
    status = rows[0].get("status") or {}
    return str(status.get(field) or ""), str(status.get("phase") or "")


def kubevirt_version():
    return _operator_version("/apis/kubevirt.io/v1/kubevirts", "observedKubeVirtVersion")


def cdi_version():
    return _operator_version("/apis/cdi.kubevirt.io/v1beta1/cdis", "observedVersion")


def node_versions():
    """Each node's kubelet version, which is the k3s or RKE2 version it runs."""
    out = {}
    for node in _items("/api/v1/nodes"):
        out[node["metadata"]["name"]] = ((node.get("status") or {}).get("nodeInfo") or {}).get("kubeletVersion", "")
    return out


def _helmchart(name):
    return _get(f"/apis/helm.cattle.io/v1/namespaces/{HELM_NS}/helmcharts/{name}")


def _operator_chart_owner(chart):
    owner = OPERATOR_MANIFESTS.external(chart)
    if owner:
        return owner
    if (chart.get("metadata", {}).get("labels") or {}).get(NAMES.key("managed")) != "true":
        return "an unrecognized HelmChart installation"
    return ""


class ControllerOwnership(ValueError):
    """A reviewed Kubernetes step stopped before any child job was reserved."""


def _controller_identity(chart):
    meta = chart.get("metadata") or {}
    if (meta.get("name") != SUC_CHART or meta.get("namespace") != HELM_NS
            or not meta.get("uid") or not meta.get("generation") or meta.get("deletionTimestamp")):
        raise ValueError("The Kubernetes upgrade controller changed. Check its installation and review again.")
    return [meta["uid"], meta["generation"]]


def review_controller(*, recovery=False):
    """Only confirmed absence of both chart and API permits a first installation."""
    missing = object()
    try:
        chart = KUBE.get_optional(f"/apis/helm.cattle.io/v1/namespaces/{HELM_NS}/helmcharts/{SUC_CHART}",
                                  read=kget, missing=missing)
        if chart is missing:
            if KUBE.get_optional("/apis/upgrade.cattle.io/v1", read=kget, missing=missing) is not missing:
                raise ValueError("Another tool manages Kubernetes upgrades. Use that tool to update Kubernetes first.")
            if recovery:
                raise ValueError("The upgrade controller was removed. Start a new upgrade review.")
            return None
        if not chart:
            raise ValueError("Cannot confirm the Kubernetes upgrade controller installation. Check again.")
        if OPERATOR_MANIFESTS.external(chart):
            raise ValueError("Another tool manages the upgrade controller. Use that tool to update Kubernetes first.")
        if _operator_chart_owner(chart):
            raise ControllerOwnership(
                f"Ask an administrator to verify who installed {SUC_CHART} in {HELM_NS}. "
                "Only a verified Homestead installation should have the homestead.io/managed=true label.")
        identity = _controller_identity(chart)
        if not _controller_ready():
            raise ValueError("The Kubernetes upgrade controller is not ready. Wait for it to recover and check again.")
        for name in PLAN_NAMES:
            if KUBE.get_optional(f"{PLANS}/{name}", read=kget, missing=missing) is not missing:
                raise ValueError(f"An earlier Kubernetes upgrade plan ({name}) still exists. Check Jobs before continuing.")
        if any(_upgrade_work().values()):
            raise ValueError("Wait for the current Kubernetes upgrade jobs to finish, then check again.")
        return identity
    except ValueError:
        raise
    except Exception as error:
        raise ValueError("Could not check the Kubernetes upgrade controller. Check cluster access and try again.") from error


def _image_tag(path):
    ds = _get(path) or {}
    containers = (((ds.get("spec") or {}).get("template") or {}).get("spec") or {}).get("containers") or []
    return _tag(containers[0].get("image")) if containers else ""


NETWORK_PARTS = (
    ("kube-vip", "kube-vip", ("/apis/apps/v1/namespaces/kube-system/daemonsets/kube-vip",
                              "/apis/apps/v1/namespaces/kube-system/daemonsets/kube-vip-ds",
                              "/apis/apps/v1/namespaces/harvester-system/daemonsets/kube-vip")),
    ("multus", "Multus", ("/apis/apps/v1/namespaces/kube-system/daemonsets/multus",
                          "/apis/apps/v1/namespaces/kube-system/daemonsets/rke2-multus",
                          "/apis/apps/v1/namespaces/kube-system/daemonsets/kube-multus-ds")),
)


def network_rows(p):
    """kube-vip and Multus: on k3s and RKE2 the charts Homestead installed,
    at their chart versions; on Harvester, its own."""
    rows = []
    harvester = bool(p.get("harvester"))
    present = {"kube-vip": p.get("load_balancer") == "kube-vip", "multus": bool(p.get("multus"))}
    for component, name, daemonsets in NETWORK_PARTS:
        chart = None if harvester else _helmchart(CHARTS[component])
        if not present[component] and not chart:
            continue
        running = next((tag for tag in (_image_tag(path) for path in daemonsets) if tag), "")
        if harvester:
            rows.append({"id": component, "name": name, "how": "harvester", "installed": running,
                         "note": "Comes with Harvester, and is upgraded with it."})
            continue
        spec = (chart or {}).get("spec") or {}
        if not chart or spec.get("chart") not in ("kube-vip", "rke2-multus"):
            rows.append({"id": component, "name": name, "how": "manual", "installed": running,
                         "note": "Installed outside Homestead: upgrade it the way it was installed."})
            continue
        installed = str(spec.get("version") or "")
        available, _ = releases(component)
        if not installed:
            # Installed before Homestead pinned a version: the chart whose
            # app is the image running now.
            bare = running.lstrip("v").split("-")[0]
            installed = next((v for v in available if app_version(component, v).lstrip("v") == bare), "")
        app = app_version(component, installed) or running
        rows.append(_row(component, name, installed, component, "helmchart",
                         f"{name} {app} · chart {installed}" if app and installed else "",
                         {"app": app, "chart": True}))
    return rows


# ------------------------------------------------------------------ the report
def _row(component, name, installed, kind, how, note="", extra=None):
    if PARTS.is_managed(how, (extra or {}).get("can_manage")):
        name = PARTS.require_managed(component, kind).label
    available, error = releases(kind) if kind else ([], "")
    target = next_step(installed, available) if how in PARTS.MANAGED else None
    held, versions_note = [], ""
    newest = available[0] if available else ""
    ahead = bool(newest and parse(installed) and parse(newest) > parse(installed))
    row = {"id": component, "name": name, "installed": installed, "newest": newest,
           "next": target or "", "behind": ahead, "how": how, "note": note, "error": error,
           "release_source": (_releases.get(kind) or {}).get("source") or (CHART_INDEX[kind][0] if kind in CHART_INDEX else ""),
           "notes_url": NOTES[kind].format(target or newest) if kind in NOTES and (target or newest) else "",
           # More than one step to the newest: say so, as each is its own upgrade.
           "steps_left": bool(target and newest and target != newest),
           "held": held, "versions_note": versions_note}
    row.update(extra or {})
    return row


def _newer_kernel_set(document, observed, kernels):
    """Select a destination for review. Only a fresh server-side plan permits changes."""
    import homestead_conditional as guarded
    catalogue = VALIDATED.COMBINATIONS
    if not observed or observed["topology"] != catalogue.HA or observed["host"]["os"] != "ubuntu":
        return None
    candidates = []
    for row in [*catalogue.rows(document), *guarded.validated(document)]:
        revision = row.get("kernel_package_version")
        if (row["topology"] != observed["topology"] or row["parts"].keys() != observed["parts"].keys()
                or not catalogue.valid_kernel_package_version(revision) or not catalogue.available(document, row)
                or not catalogue.covers_release(row, observed["homestead"], revision)):
            continue
        kernel = row["host"]["kernel"]
        host = {**observed["host"], "kernel": kernel}
        if not catalogue.host_matches(row["host"], host):
            continue
        target = {**observed, "host": host}
        if not any(old != kernel for old in kernels) or not all(
                old == kernel or catalogue.kernel_pair({**observed, "host": {**host, "kernel": old}}, target)
                for old in kernels):
            continue
        changes = {key: version for key, version in row["parts"].items() if version != observed["parts"][key]}
        if any(not parse(v) or not parse(observed["parts"][key]) or parse(v) <= parse(observed["parts"][key])
               for key, v in changes.items()):
            continue
        candidates.append(row)
    if candidates:
        latest = max(candidates, key=lambda row: row["tested"])
        return {"id": latest["id"], "kernel": latest["host"]["kernel"], "requires_disk_check": "rolling_run" in latest,
                "changes": {k: v for k, v in latest["parts"].items() if v != observed["parts"][k]}}


def report(force=False, *, live=False, for_move=False):
    p = platform(30) or {}
    if force:
        _releases.clear()
    distribution = p.get("distribution", "")
    rows, versions = [], {}
    if p.get("harvester"):
        rows.append({"id": "cluster", "name": "Harvester", "how": "harvester", "installed": "",
                     "note": "Harvester's own releases and upgrades are below."})
    elif distribution in PARTS.DISTRIBUTIONS:
        versions = node_versions()
        oldest = min((v for v in versions.values() if parse(v)), key=parse, default=p.get("version", ""))
        installed = oldest if str(oldest).startswith("v") else f"v{oldest}" if oldest else ""
        mixed = len({v for v in versions.values() if v}) > 1
        rows.append(_row("cluster", "k3s" if distribution == "k3s" else "RKE2", installed, distribution, "suc",
                         "Upgraded by Rancher's system-upgrade-controller: servers one at a time, then agents.",
                         {"nodes": versions, "mixed": mixed}))
    else:
        rows.append({"id": "cluster", "name": "Kubernetes", "how": "manual", "installed": p.get("version", ""),
                     "note": "Upgraded with the tools this cluster was built with."})
    harvester_note = "Comes with Harvester, and is upgraded with it."
    if p.get("longhorn"):
        installed = longhorn_version()
        chart = None if p.get("harvester") else _helmchart(CHARTS["longhorn"])
        managed = bool(chart and (chart.get("spec") or {}).get("chart") == "longhorn")
        rows.append(_row("longhorn", "Longhorn", installed, "longhorn",
                         "harvester" if p.get("harvester") else "helmchart" if managed else "manual",
                         harvester_note if p.get("harvester") else
                         "" if managed else "Installed outside Homestead: upgrade it the way it was installed."))
    for component, label, version in (("kubevirt", "KubeVirt", kubevirt_version), ("cdi", "CDI", cdi_version)):
        if not p.get(component):
            continue
        installed, phase = version()
        chart = None if p.get("harvester") else _helmchart(CHARTS[component])
        external = _operator_chart_owner(chart) if chart else ""
        managed = bool(chart and not external)
        state = ({"how": "harvester", "note": harvester_note} if p.get("harvester") else
                 {"how": "manual", "note": f"Managed by {external}. Upgrade it through that manager."} if external else
                 {"how": "helmchart", "note": ""} if managed else OPERATOR_MANIFESTS.state(component, kget, p))
        rows.append(_row(component, label, installed, component, state["how"], state["note"],
                         {"phase": phase, "can_manage": state.get("can_manage", False)}))
    rows.extend(network_rows(p))
    if p.get("kubevirt") and not p.get("harvester"):
        import homestead_macvtap as MACVTAP
        state = MACVTAP.inspect()
        if state["installed"]:
            managed = bool(_helmchart(CHARTS["macvtap"]))
            rows.append(_row("macvtap", "macvtap", state["version"], "macvtap", "helmchart" if managed else "manual",
                             "" if managed else "Installed outside Homestead: upgrade it the way it was installed."))
    # Every host's Kubernetes minor (the API server's where hosts aren't read):
    # what each upgrade, and the pairs running now, are checked against.
    kube = {parse(v)[:2] for v in (list(versions.values()) or [p.get("version", "")]) if parse(v)}
    catalog, _ = VALIDATED.current()
    mode = VALIDATED.settings()["platform"]
    combinations = VALIDATED.combination_catalog() if for_move or not live or mode != "custom" else {}
    spec, unavailable, restart_node, waiting_for = None, "", None, None
    host_differences = None
    newer_set = None
    if for_move or combinations and (VALIDATED.COMBINATIONS.rows(combinations) or combinations.get(VALIDATED.COMBINATIONS.CONDITIONAL)):
        try:
            spec = LIVE_COMBINATION.current(kget, NETWORK_PARTS, LIVE_COMBINATION.host_reader(live, combinations))
        except LIVE_COMBINATION.HostUpdatePending as error:
            unavailable, restart_node = str(error), error.restart_node
        except LIVE_COMBINATION.HostNotReady as error:
            unavailable, waiting_for = str(error), error.node
        except LIVE_COMBINATION.HostDifferences as error:
            unavailable, host_differences = str(error), error.differences
            if not live and mode == "validated" and error.platform:
                newer_set = _newer_kernel_set(combinations, error.platform, error.differences["kernel"].values())
        except Exception as error:
            unavailable = f"Cannot identify the cluster's complete installed combination. {str(error)[:220]}"
    import homestead_conditional as guarded
    move_versions = {}
    storage_check = None
    for row in rows:
        if PARTS.is_managed(row["how"], row.get("can_manage")):
            key = distribution if row["id"] == "cluster" else row["id"]
            PARTS.require_managed(row["id"], key)
            row["validation_part"] = key
            if row.get("installed"):
                entry = VALIDATED.platform_entry(catalog, key, row["installed"])
                row["installed_validation"] = {**entry, "workaround_available": VALIDATED.fixed(entry)}
                if row["how"] in PARTS.MANAGED:
                    available, release_error = releases(key)
                    if not release_error:
                        move_versions[key] = available
                    matching = spec if spec and spec["parts"].get(key) == row["installed"] else None
                    target, row["held"], row["versions_note"] = VALIDATED.platform_offer(
                        key, row["installed"], available, next_step, parse, document=catalog,
                        combinations=combinations, spec=matching, mode=mode, unavailable=unavailable)
                    if target and mode != "custom":
                        destination = VALIDATED.COMBINATIONS.transition(combinations, matching, key, target)
                        row["tested_upgrade"] = VALIDATED.COMBINATIONS.platform_proof(combinations, matching, destination)
                    elif not target and key == "longhorn" and matching and mode == "validated" and not release_error:
                        target, storage_check = guarded.review_longhorn(combinations, matching, available, next_step, kget, row)
                    row["next"] = target or ""
                    row["steps_left"] = bool(target and row["newest"] and target != row["newest"])
                    if key in NOTES and (target or row["newest"]):
                        row["notes_url"] = NOTES[key].format(target or row["newest"])
    pairs = UPGRADE_CHECK.annotate(rows, kube)
    match = VALIDATED.COMBINATIONS.installed_record(combinations, spec)
    single = spec and spec["topology"] == "single-node" and "k3s" in spec["parts"]
    if not match and spec and (single or combinations.get(VALIDATED.COMBINATIONS.WARNINGS)):
        candidates = guarded.shared_platforms(combinations) if single else guarded.validated(combinations)
        match = next((r for r in candidates
                      if VALIDATED.COMBINATIONS.matches_installed(combinations, r, spec)), None)
    kernel_changed = spec and any(r["parts"] == spec["parts"] and r["topology"] == spec["topology"]
                                  and r["host"]["kernel"] != spec["host"]["kernel"]
                                  and VALIDATED.COMBINATIONS.host_matches({**r["host"], "kernel": spec["host"]["kernel"]}, spec["host"])
                                  for r in VALIDATED.COMBINATIONS.rows(combinations))
    no_match = (f"This platform combination has no signed test on kernel {spec['host']['kernel']}." if kernel_changed else
                "No signed test matches this installed combination." if combinations else
                "No signed combination has been published for this cluster.")
    installation = ({"tested": match["tested"], "run": match["install_run"], "id": match["id"],
                     "tested_with": match["homestead"]} if match else
                    {"reason": unavailable or no_match})
    if waiting_for:
        installation["waiting_for"] = waiting_for
    if host_differences:
        installation["host_differences"] = host_differences
    if newer_set:
        installation["newer_set"] = newer_set
    if not combinations and mode == "validated":
        installation["no_catalogue"] = True
    if restart_node:
        installation["restart_node"] = restart_node
    if storage_check and not live:
        installation["disk_check"] = storage_check
    if match and ("rolling_run" in match or "tested_topology" in match):
        installation["storage_warning"] = match
        if not live and not storage_check:
            installation["disk_check"] = guarded.disk_check(kget, spec["topology"])
    if spec:
        installation["spec"] = spec
        if not live and mode == "validated":
            candidate = _newer_kernel_set(combinations, spec, [spec["host"]["kernel"]])
            if candidate:
                installation["newer_set"] = candidate
            route = _move_path(combinations, spec, move_versions)
            if single or combinations.get(VALIDATED.COMBINATIONS.CONDITIONAL):
                import homestead_combination_move as move
                installation["conditional"] = guarded.offers(combinations, spec, move_versions, kget, _move_path,
                                                           move.review_blocker, checked=installation.get("disk_check"))
            installation["move"] = {"status": route["status"], "reason": route["reason"],
                                    "target_id": route["target_id"], "steps": len(route["steps"]),
                                    "untested": sum(s["combination"] is None for s in route["steps"])}
    return {"distribution": distribution, "harvester": bool(p.get("harvester")), "components": rows, "pairs": pairs,
            "installed_combination": installation, "strategy": VALIDATED.strategy(),
            "checked": max((entry["at"] for entry in _releases.values()), default=0)}


# ------------------------------------------------------------------ upgrading
def _component(component):
    found = next((row for row in report(live=True)["components"] if row["id"] == component), None)
    if not found:
        raise ValueError(f"this cluster has no {component} to upgrade")
    if found["how"] == "harvester":
        raise ValueError(f"{found['name']} comes with Harvester and is upgraded with it")
    if found["how"] not in PARTS.MANAGED:
        raise ValueError(f"{found['name']} was installed outside Homestead. Upgrade it the way it was installed.")
    if not found["next"]:
        if found.get("versions_note"):
            raise ValueError(found["versions_note"])
        if found.get("error") or not found.get("newest"):
            raise ValueError(f"Cannot check published releases for {found['name']}. " + (found.get("error") or "Refresh the version list and try again."))
        raise ValueError(f"{found['name']} {found['installed']} is the newest there is")
    return found


def _check_combination_review(found, options):
    proof = found.get("tested_upgrade") or {}
    options = options or {}
    if proof.get("storage_review") or "storage_review" in options or "accept_storage_warning" in options:
        if (found["id"] != "longhorn" or not proof.get("storage_review")
                or options.get("storage_review") != proof["storage_review"]):
            raise ValueError("The disks or tested storage update changed. Review the update again.")
        if options.get("accept_storage_warning") is not True or options.get("v2_mode") not in ("live", "offline"):
            raise ValueError("Review the storage warning and confirm the Longhorn upgrade method.")
    if proof or any(k in options for k in ("source_id", "target_id")):
        if (not proof or options.get("source_id") != proof["source_id"]
                or options.get("target_id") != proof["combination"]):
            raise ValueError("The tested combination differs from the review. Review the upgrade again.")


def upgrade(component, target, options=None, reserve=None):
    """Start moving a component on to its next version. Only that version:
    skipping a minor is what these projects warn against."""
    found = _component(component)
    _check_combination_review(found, options)
    if target != found["next"]:
        raise ValueError(f"{found['name']} goes from {found['installed']} to {found['next']} next, so "
                         f"{target} would skip a step")
    return _dispatch_component(component, found, target, options, reserve)


def _dispatch_component(component, found, target, options, reserve):
    # Outside what the project supports, or a known break: the review shows
    # why, and goes ahead only with its tick (the table can be out of date).
    if (found.get("check") or {}).get("verdict") == "blocked" and (options or {}).get("accept_check") is not True:
        first = next(f for f in found["check"]["findings"] if f["level"] == "block")
        raise ValueError(f"{first['title']}. Review the upgrade and confirm that what it breaks has been read")
    result = {"ok": True, "component": component, "name": found["name"], "from": found["installed"], "to": target}
    if found.get("how") == "manifests":
        result["how"] = "manifests"
    if component == "cluster":
        result["held"] = cordoned()
        plans_ready = _plans_ready()
        if plans_ready and not _helmchart(SUC_CHART):
            raise ValueError("system-upgrade-controller is managed outside Homestead. Use what manages it to upgrade "
                             "k3s or RKE2, so that the upgrade Plans do not compete.")
        # A reviewed move authorizes each host separately from its durable child.
        result["phase"] = ("host-check" if found.get("reviewed_controller") else "nodes") if plans_ready else "controller"
        if not plans_ready and found.get("tested_upgrade"):
            result["combination_review"] = {k: options[k] for k in ("source_id", "target_id")}
    elif component == "longhorn":
        import homestead_lhv2_upgrade as V2
        STORAGE_CONFLICTS.require_clear(OPS.stored(), "platform-upgrade", {"component": "longhorn"})
        mode = (options or {}).get("v2_mode", "offline")
        V2.require_upgrade(target, mode)
        if mode == "live" and (options or {}).get("confirm_backup") is not True:
            raise ValueError("Confirm that V2 volumes have been backed up before starting a live upgrade")
        result["v2_mode"] = mode
    if reserve:
        with OPS.dispatch_guard():
            result["operation"] = reserve(result)
            try:
                return _submit_upgrade(found, result)
            except Exception as error:
                message = f"Check the {found['name']} upgrade in Jobs. Its request could not be confirmed: {error}"
                OPS.record_phase(result["operation"]["id"], result.get("phase", ""), 0, message)
                raise ValueError(message) from error
    return _submit_upgrade(found, result)


def _check_move_destination(document, observed, ref, step):
    idx, plan = ref["idx"], ref["plan"]
    expected = plan["steps"][idx - 1]["spec"] if idx else plan["source"]
    if not observed or observed != expected:
        raise ValueError("Live platform, host settings or kernel revision differ from the reviewed step.")
    part, target = step["part"], step["to"]
    current = observed["parts"].get(part)
    combined = VALIDATED.COMBINATIONS
    if current != step["from"] or not combined.supported_step(current, target):
        raise ValueError("The reviewed step is no longer a supported forward update.")
    after = observed | {"parts": observed["parts"] | {part: target}}
    if step["spec"] != after:
        raise ValueError("The reviewed intermediate must change exactly one installed component.")
    rows = combined.rows(document)
    final = plan["steps"][-1]
    destination = next((r for r in rows if r["id"] == plan["target_id"]), None)
    revision = observed.get("kernel_package_version")
    if (not destination or destination != plan["target_pin"] or not combined.valid_kernel_package_version(revision)
            or destination.get("kernel_package_version") != revision or final.get("combination") != plan["target_id"]
            or final["spec"] != (observed | {"parts": destination["parts"]})
            or not combined.matches_installed(document, destination, final["spec"])):
        raise ValueError("The final destination no longer matches an eligible signed set on this host.")
    if not combined.available(document, after) or any(r.get("withdrawn") and combined.matches_installed(document, r | {"withdrawn": False}, after)
                                                      for r in rows):
        raise ValueError("The reviewed intermediate is withdrawn or includes a known-bad version.")
    tested = combined.transition(document, observed, part, target)
    import homestead_conditional as guarded
    if not tested and any(combined.matches_installed(document, r | {"withdrawn": False}, after)
                          for r in guarded.guarded_steps(document, observed["topology"])):
        raise ValueError("This set needs a separate disk review and confirmation.")
    if step.get("combination") != (tested and tested["id"]) or (not tested and ref.get("accept_untested") is not True):
        raise ValueError("The signed evidence or authorization for the exact intermediate has changed.")


def _reviewed_move_step(move_id, child_id=None):
    """Read the durable authority, signed destination and complete live installation under POLICY_LOCK."""
    import homestead_combination_move as MOVE
    ref, step = MOVE.authorized_step(move_id, pending_child_id=child_id)
    custom = "custom" in ref["plan"]
    if VALIDATED.settings() != VALIDATED.POLICIES["custom" if custom else "validated"]:
        raise ValueError("The reviewed move requires Validated only.")
    VALIDATED.require_idle_platform([j for j in OPS.stored() if j["id"] not in (move_id, child_id)], OPS.TERMINAL)
    if custom:
        # Rebuild the exact remaining path from live inventory, including delayed child writes.
        report_now = MOVE.recheck_current(ref)
        observed = report_now["installed_combination"]["spec"]
        document = MOVE.CUSTOM.catalogue()
        if step["part"] == "kernel" or not step.get("combination") and not ref.get("accept_untested"):
            raise ValueError("Review the exact platform step again.")
    else:
        report_now = report(force=True, live=True)
        observed = report_now["installed_combination"].get("spec")
        document = VALIDATED.combination_catalog()
        if "disks" in ref["plan"]:
            layout = ref["plan"]["source"]["topology"]
            document = MOVE.CONDITIONAL.scoped(document, ref["plan"]["target_id"], layout)
            MOVE.CONDITIONAL.headroom(kget, ref["plan"]["disks"], topology=layout)
        _check_move_destination(document, observed, ref, step)
    part, target, current = step["part"], step["to"], step["from"]
    found = next((r for r in report_now["components"] if r.get("validation_part") == part), {})
    if (found.get("how") not in PARTS.MANAGED or found.get("installed") != current
            or not PARTS.REGISTRY.get(part) or found.get("id") != PARTS.REGISTRY[part].row):
        raise ValueError("The reviewed component must still be installed and managed by Homestead.")
    if part in CHART_INDEX:
        chart = _helmchart(CHARTS[part])
        identity = HELM.managed_network_identity(part, chart)
        if (chart["spec"].get("version") or current) != current:
            raise ValueError("The network chart changed since its installed version was observed.")
        found = found | {"reviewed_chart": identity}
    elif found["id"] == "cluster":
        controller = _helmchart(SUC_CHART)
        if controller and _operator_chart_owner(controller):
            raise ControllerOwnership("Review the Kubernetes controller separately. Homestead cannot confirm who manages it.")
        if ref.get("controller_identity") and (not controller or _controller_identity(controller) != ref["controller_identity"]):
            raise ValueError("The upgrade controller changed after review. Start a new upgrade review.")
        found = found | {"reviewed_controller": True}
    upstream, error = releases(part)
    allowed = [v for v in upstream if v == target or
               (not custom and VALIDATED.COMBINATIONS.transition(document, observed, part, v))]
    if error or target not in upstream or next_step(current, allowed) != target:
        raise ValueError("The upstream releases or supported next step changed. Review the move again.")
    distribution = report_now["distribution"]
    kube = {parse(observed["parts"][distribution])[:2]}
    others = {PARTS.REGISTRY[name].row: version for name, version in observed["parts"].items()}
    finding = UPGRADE_CHECK.check(found["id"], current, target, kube, others)
    if finding["verdict"] == "blocked":
        raise ValueError("The component compatibility check blocks this reviewed step.")
    # No handler confirmation may be inferred from accepting an untested intermediate.
    options = {}
    if part == "longhorn":
        selected = step.get("options") or {}
        if selected.get("v2_mode") not in ("offline", "live") or (selected["v2_mode"] == "live" and selected.get("confirm_backup") is not True):
            raise ValueError("Review the Longhorn upgrade mode and its required backup confirmation separately.")
        options = {key: selected[key] for key in ("v2_mode", "confirm_backup") if key in selected}
    return ref, step, found | {"next": target, "check": finding, "tested_upgrade": None}, options


def dispatch_reviewed_step(operation_id):
    """Internal resolver entry. Only the active stored approval identifies the component and target."""
    import homestead_combination_move as MOVE
    with VALIDATED.POLICY_LOCK:
        ref, step, found, options = _reviewed_move_step(operation_id)
        def reserve(result):
            # Recheck cancellation and expiry under the operations dispatch guard after all host/network reads.
            latest, pending = MOVE.authorized_step(operation_id)
            if latest["idx"] != ref["idx"] or latest["checksum"] != ref["checksum"] or pending != step:
                raise ValueError("The reviewed move changed before dispatch.")
            return _reserve_upgrade(result, move_id=operation_id, move_step=ref["idx"])
        try:
            return _dispatch_component(found["id"], found, step["to"], options, reserve)
        finally:
            homestead_routes.forget("components", "helm", "platform")


def _submit_upgrade(found, result):
    component, target = result["component"], result["to"]
    if component == "cluster":
        if result["phase"] == "host-check":
            detail = "Checking cluster health before updating the first host."
        else:
            detail = _start_cluster(target, result["phase"] == "nodes")
    elif component == "longhorn":
        import homestead_lhv2_upgrade as V2
        mode = result["v2_mode"]
        if mode == "offline" and parse(found["installed"])[:3] >= (1, 13, 0):
            V2._set(V2.AUTO, "false")
        helm_upgrade({"namespace": "longhorn-system", "name": CHARTS["longhorn"], "version": target.lstrip("v")})
        detail = f"Upgrading the Longhorn managers to {target}. The V2 instance managers use the {mode} upgrade method."
    elif component == "macvtap":
        import homestead_macvtap as MACVTAP
        detail = MACVTAP.upgrade(target)
    elif component in CHART_INDEX:
        # The chart's own version, its values kept: kube-vip's settings and
        # Multus's CNI paths stay as Homestead set them.
        cfg = {"namespace": HELM_NS, "name": CHARTS[component], "version": target}
        if "reviewed_chart" in found:
            cfg["reviewed_chart"] = found["reviewed_chart"]
        helm_upgrade(cfg)
        app = app_version(component, target)
        detail = f"Upgrading {found['name']} to chart {target}{f' ({app})' if app else ''}"
    elif found["how"] == "manifests":
        detail = OPERATOR_MANIFESTS.upgrade(component, target, kget, platform(True), addons)
    else:
        detail = _start_operator(component, target)
    result["detail"] = detail
    return result


def _start_operator(component, target):
    """KubeVirt or CDI: the release's manifests, wrapped again at the new
    version, in place of the old ones. Its operator does the rest."""
    chart = _helmchart(CHARTS[component])
    if not chart:
        raise ValueError(f"Homestead did not install {component}")
    def still_ours(found):
        owner = _operator_chart_owner(found)
        if owner:
            raise ValueError(f"{component} is managed by {owner}. Upgrade it through that manager.")
    still_ours(chart)
    base = addons.KUBEVIRT if component == "kubevirt" else addons.CDI
    manifest = addons.fetch(f"{base}/download/{target}/{'kubevirt' if component == 'kubevirt' else 'cdi'}-operator.yaml")[0]
    switch_on = OPERATOR_MANIFESTS.configuration(component, kget)
    chart.setdefault("spec", {})["chartContent"] = addons.chart_archive(component, target, manifest, switch_on)
    chart["metadata"].pop("managedFields", None)
    KUBE.put_past_status(f"/apis/helm.cattle.io/v1/namespaces/{HELM_NS}/helmcharts/{CHARTS[component]}", chart, kget, ksend,
                         still_ours)
    label = "KubeVirt" if component == "kubevirt" else "CDI"
    return f"{label} is moving to {target}. Running VMs continue while its operator rolls out the update."


def _plans_ready():
    try:
        kget("/apis/upgrade.cattle.io/v1")
        return True
    except Exception:
        return False


def _controller_ready():
    """The controller can act on Plans: its API answers and its Deployment has
    rolled out with every replica ready. The API answers about 0.2 s before the
    Deployment exists, which then stays unready while its image downloads
    (seconds on a first install), and a reviewed move's health check fails the
    step on an unready Deployment."""
    if not _plans_ready():
        return False
    try:
        found = kget(f"/apis/apps/v1/namespaces/{SUC_NS}/deployments/system-upgrade-controller")
    except Exception:
        return False
    meta, status = found.get("metadata") or {}, found.get("status") or {}
    wanted = (found.get("spec") or {}).get("replicas", 1)
    return (not meta.get("deletionTimestamp") and type(wanted) is int and wanted > 0
            and status.get("observedGeneration") == meta.get("generation")
            and all(status.get(key) == wanted for key in ("readyReplicas", "availableReplicas", "updatedReplicas")))


def _start_cluster(target, plans_ready):
    if not plans_ready:
        _install_controller()
        return (f"Installing Rancher's system-upgrade-controller first. Then the servers move to {target} "
                "one at a time, and the agents after them.")
    _write_plans(target)
    return f"The servers move to {target} one at a time, then the agents"


def _install_controller():
    if _helmchart(SUC_CHART):
        return
    try:
        _, where = addons.fetch(f"{SUC}/latest")
        version = where.rstrip("/").rsplit("/", 1)[-1]
    except Exception:
        version = ""
    if not re.fullmatch(r"v\d+\.\d+\.\d+", version):
        raise ValueError("could not tell the system-upgrade-controller's newest release")
    manifests = "\n---\n".join(addons.fetch(f"{SUC}/download/{version}/{name}")[0]
                               for name in ("crd.yaml", "system-upgrade-controller.yaml"))
    body = {"apiVersion": "helm.cattle.io/v1", "kind": "HelmChart",
            "metadata": {"name": SUC_CHART, "namespace": HELM_NS, "labels": {NAMES.key("managed"): "true"}},
            "spec": {"chartContent": addons.chart_archive("system-upgrade-controller", version, manifests, ""),
                     "targetNamespace": HELM_NS}}
    ksend("POST", f"/apis/helm.cattle.io/v1/namespaces/{HELM_NS}/helmcharts", body)


def plan_bodies(distribution, target):
    """The two Plans k3s and RKE2 document: servers one at a time, then agents,
    which wait for the servers' Plan first."""
    image = "rancher/k3s-upgrade" if distribution == "k3s" else "rancher/rke2-upgrade"
    # cordon, never drain: _cordon_step looks for the controller's "cordon" init container.
    common = {"concurrency": 1, "cordon": True, "serviceAccountName": "system-upgrade",
              "upgrade": {"image": image}, "version": target}
    server = dict(common, nodeSelector={"matchExpressions": [
        {"key": CONTROL_PLANE, "operator": "In", "values": ["true"]}]})
    agent = dict(common, nodeSelector={"matchExpressions": [{"key": CONTROL_PLANE, "operator": "DoesNotExist"}]},
                 prepare={"image": image, "args": ["prepare", PLAN_NAMES[0]]})
    return [{"apiVersion": "upgrade.cattle.io/v1", "kind": "Plan",
             "metadata": {"name": name, "namespace": SUC_NS, "labels": {"homestead.io/managed": "true"}},
             "spec": spec} for name, spec in zip(PLAN_NAMES, (server, agent))]


def _write_plans(target, *, reviewed=False, host=None, operation=None, controller_identity=None):
    controller = _helmchart(SUC_CHART)
    if not controller or OPERATOR_MANIFESTS.external(controller) or (reviewed and _operator_chart_owner(controller)):
        raise ValueError("Homestead no longer manages system-upgrade-controller. No upgrade Plans were changed.")
    if controller_identity and _controller_identity(controller) != controller_identity:
        raise ValueError("The upgrade controller changed after review. No upgrade Plans were changed.")
    distribution = (platform(False) or {}).get("distribution", "")
    bodies = plan_bodies(distribution, target)
    current_plans = {name: KUBE.get_optional(f"{PLANS}/{name}", read=kget) for name in PLAN_NAMES}
    for name, current in current_plans.items():
        if current:
            if ((current.get("metadata") or {}).get("labels") or {}).get("homestead.io/managed") != "true" or OPERATOR_MANIFESTS.external(current):
                raise ValueError(f"upgrade Plan {name} exists but is not owned by Homestead")
            if reviewed and (current["metadata"].get("annotations") or {}).get(PLAN_OWNER) != operation:
                raise ValueError("An earlier Kubernetes upgrade still has a plan. Check Jobs before continuing.")
    if reviewed:
        if not host or not operation or distribution != host["distribution"]:
            raise ValueError("Cannot confirm the selected host and Kubernetes distribution.")
        body = bodies[0 if host["server"] else 1]
        body["spec"]["nodeSelector"]["matchLabels"] = {"kubernetes.io/hostname": host["hostname"]}
        body["metadata"]["annotations"] = {PLAN_OWNER: operation}
        bodies = [body]
    for body in bodies:
        current = current_plans[body["metadata"]["name"]]
        if current:
            current["spec"] = body["spec"]
            current["metadata"].pop("managedFields", None)
            ksend("PUT", f"{PLANS}/{body['metadata']['name']}", current)
        else:
            ksend("POST", PLANS, body)


PLAN_OWNER = NAMES.key("upgrade-operation")


def _our_plan(current, item):
    meta = current.get("metadata") or {}
    if (meta.get("labels") or {}).get("homestead.io/managed") != "true":
        return False
    return not item or not item["ref"].get("host_order") or (
        (meta.get("annotations") or {}).get(PLAN_OWNER) == item["id"] and not OPERATOR_MANIFESTS.external(current))


def remove_plans(item=None):
    for name in PLAN_NAMES:
        try:
            current = kget(f"{PLANS}/{name}")
            if _our_plan(current, item):
                if item and item["ref"].get("host_order"):
                    RERUN._delete_same(f"{PLANS}/{name}", current["metadata"]["uid"], ksend)
                else:
                    ksend("DELETE", f"{PLANS}/{name}")
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise


def _failed_upgrade_job(*, strict=False):
    """An upgrade job Kubernetes has given up on: what the job says, and the
    last lines its newest pod wrote, for the job's Log.

    Only the Job's Failed condition counts. k3s's and RKE2's upgrade replaces
    the binary and then stops the server - its own pod with it - so the first
    pod of a server's job routinely ends failed and the Job runs another,
    which finds the binary in place and completes. That retry is the plan."""
    for job in (_strict_items if strict else _items)(f"/apis/batch/v1/namespaces/{SUC_NS}/jobs"):
        meta = job.get("metadata") or {}
        labels = meta.get("labels") or {}
        conditions = (job.get("status") or {}).get("conditions") or []
        if labels.get("upgrade.cattle.io/plan") not in PLAN_NAMES:
            continue
        if not any(c.get("type") == "Failed" and c.get("status") == "True" for c in conditions):
            continue
        node = labels.get("upgrade.cattle.io/node") or meta.get("name", "")
        why = next((c.get("message") or c.get("reason") or "" for c in conditions if c.get("type") == "Failed"), "")
        tail = _job_log_tail(meta.get("name", ""))
        return (f"The upgrade job on {node} failed" + (f" ({why})" if why else "")
                + (". Its last output is in the job's Log." if tail
                   else f". kubectl -n {SUC_NS} logs job/{meta.get('name', '')} shows why")), tail
    return "", []


def _job_log_tail(job, lines=8):
    """The last lines its newest pod wrote - what to read first."""
    if not ktext or not job:
        return []
    try:
        pods = _items(f"/api/v1/namespaces/{SUC_NS}/pods?labelSelector=" + urllib.parse.quote(f"job-name={job}", safe=""))
        pods.sort(key=lambda p: (p.get("metadata") or {}).get("creationTimestamp") or "")
        if not pods:
            return []
        text = str(ktext(f"/api/v1/namespaces/{SUC_NS}/pods/{pods[-1]['metadata']['name']}/log?tailLines={lines * 3}") or "")
    except Exception:
        return []
    # The upgrade script traces every command (set -x); what it says is the rest.
    said = [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("+")]
    return OPS.output_lines(said, keep=lines)


def cordoned():
    """Hosts someone had already cordoned: an upgrade leaves them so."""
    return sorted(n["metadata"]["name"] for n in _items("/api/v1/nodes") if (n.get("spec") or {}).get("unschedulable"))


def _upgrade_jobs_running():
    """Nodes whose upgrade job has not finished. A node reports its new
    version when k3s or RKE2 restarts, before its job ends - and it is the
    job's end that has the controller uncordon it."""
    out = []
    for job in _items(f"/apis/batch/v1/namespaces/{SUC_NS}/jobs"):
        labels = (job.get("metadata") or {}).get("labels") or {}
        status = job.get("status") or {}
        if labels.get("upgrade.cattle.io/plan") in PLAN_NAMES and not status.get("succeeded") and not status.get("failed"):
            out.append(labels.get("upgrade.cattle.io/node") or job["metadata"]["name"])
    return sorted(out)


def _strict_items(path):
    """A list that must be read: a failed read raises instead of reading as empty."""
    return KUBE.items(path, read=kget)


def _when(stamp):
    """An API timestamp in epoch seconds, or None."""
    try:
        return calendar.timegm(time.strptime(str(stamp or ""), "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        return None


def _upgrade_runs():
    """node -> [(started, ended or None, still running, cordon step done,
    when the cordon step started)] for each upgrade job and pod of our Plans
    there (for a job the last two are always False and None: only its pod
    shows its steps). Read strictly - an unread list proves nothing."""
    out = {}
    for job in _strict_items(f"/apis/batch/v1/namespaces/{SUC_NS}/jobs"):
        labels = (job.get("metadata") or {}).get("labels") or {}
        name = labels.get("upgrade.cattle.io/node")
        if labels.get("upgrade.cattle.io/plan") not in PLAN_NAMES or not name:
            continue
        status = job.get("status") or {}
        ends = [c for c in status.get("conditions") or [] if c.get("type") in ("Failed", "Complete") and c.get("status") == "True"]
        ended = bool(status.get("succeeded") or ends)
        end = _when(status.get("completionTime")) or (_when(ends[0].get("lastTransitionTime")) if ends else None)
        out.setdefault(name, []).append((_when(status.get("startTime")), end if ended else None,
                                         bool(status.get("active")) or not ended, False, None))
    for pod in _strict_items(f"/api/v1/namespaces/{SUC_NS}/pods"):
        labels = (pod.get("metadata") or {}).get("labels") or {}
        name = (pod.get("spec") or {}).get("nodeName") or labels.get("upgrade.cattle.io/node")
        if labels.get("upgrade.cattle.io/plan") not in PLAN_NAMES or not name:
            continue
        status = pod.get("status") or {}
        running = status.get("phase") not in ("Succeeded", "Failed")
        out.setdefault(name, []).append((_when(status.get("startTime")), None, running, _cordon_step(status),
                                         _cordon_started(status)))
    return out


def _cordon_started(status):
    """When an upgrade pod's own cordon step started (epoch seconds, from the
    kubelet's container status - no log read); infinity while it waits its
    turn (the agent Plan's prepare step runs first, for minutes at times);
    None when the pod does not say, or has succeeded (its job's end undid
    that cordon, as in _cordon_step). A restarted step counts from its first start."""
    if status.get("phase") == "Succeeded":
        return None
    for container in status.get("initContainerStatuses") or []:
        if container.get("name") != "cordon":
            continue
        states = (container.get("state") or {}, container.get("lastState") or {})
        started = [_when((state.get("running") or state.get("terminated") or {}).get("startedAt")) for state in states]
        started = [when for when in started if when is not None]
        if started:
            return min(started)
        return float("inf") if "waiting" in states[0] else None
    return None


def _cordon_step(status):
    """Whether an upgrade pod's own cordon step - the init container "cordon"
    the controller adds for a Plan with cordon: true and no drain (as ours
    are: with drain it is named "drain"), running kubectl cordon on the host
    - finished successfully, in a pod that has not succeeded. Once its job
    completes the controller uncordons the host itself, so a cordon there
    after that is not this step's; a failed one's cordon is left in place."""
    if status.get("phase") == "Succeeded":
        return False
    return any(container.get("name") == "cordon"
               and ((container.get("state") or {}).get("terminated") or {}).get("exitCode") == 0
               for container in status.get("initContainerStatuses") or [])


def _upgrade_work(runs=None):
    """node -> whether an upgrade job or pod of our Plans is still going there."""
    runs = _upgrade_runs() if runs is None else runs
    return {name: any(r[2] for r in rows) for name, rows in runs.items()}


def _cordoned_by_upgrade(node, rows):
    """Whether Kubernetes' own evidence ties this cordon to one of our
    upgrade jobs or pods. The node lifecycle controller stamps the cordon's
    taint with when it added it (timeAdded), and that must fall inside a run
    there - after it started and, for a finished one, before it ended. A
    taint with no time (added by hand, or by the kubelet for a node that
    registered cordoned) - or no unschedulable taint at all yet, in the
    moment before the controller adds it - is ours only when an upgrade pod
    of ours on the host, not succeeded, shows its own cordon step done. A
    cordon from before, or with neither to go by, is someone else's.
    Where an upgrade pod there shows when its cordon step started, the
    window is not enough: the job runs for minutes before that step (the
    prepare step first), and a cordon made by hand then would be taken for
    the job's own - so the time must also fall at or after that start
    (less CORDON_CLOCK_SKEW). A pod whose cordon step has not started yet
    cordoned nothing."""
    added = next((_when(t.get("timeAdded")) for t in (node.get("spec") or {}).get("taints") or []
                  if t.get("key") == UNSCHEDULABLE_TAINT), None)
    if added is None:
        return any(step for _start, _end, _running, step, _at in rows)
    steps = [at for *_row, at in rows if at is not None]
    if steps and not any(added >= at - CORDON_CLOCK_SKEW for at in steps):
        return False
    return any(start is not None and start <= added and (running or (end is not None and added <= end))
               for start, end, running, _step, _at in rows)


def _cordoned_by_person(node):
    """Whether a person pressed Cordon host on this host at or after its
    cordon began (CORDON.PERSON_CORDON against the taint's time, less
    CORDON_CLOCK_SKEW): they made this cordon, or took it over. A taint with
    no time leaves nothing to tell an old record from: it counts."""
    taken = _when(((node.get("metadata") or {}).get("annotations") or {}).get(CORDON.PERSON_CORDON))
    if taken is None:
        return False
    added = next((_when(t.get("timeAdded")) for t in (node.get("spec") or {}).get("taints") or []
                  if t.get("key") == UNSCHEDULABLE_TAINT), None)
    return added is None or taken >= added - CORDON_CLOCK_SKEW


def _newest_upgrade_pod():
    """When the newest pod of our Plans was made (epoch seconds), or 0."""
    newest = 0
    for pod in _items(f"/api/v1/namespaces/{SUC_NS}/pods"):
        meta = pod.get("metadata") or {}
        if (meta.get("labels") or {}).get("upgrade.cattle.io/plan") not in PLAN_NAMES:
            continue
        try:
            newest = max(newest, calendar.timegm(time.strptime(meta.get("creationTimestamp") or "", "%Y-%m-%dT%H:%M:%SZ")))
        except ValueError:
            continue
    return newest


def _mid_upgrade():
    """Which hosts were mid-upgrade, in words, for a stalled upgrade's message."""
    try:
        going = sorted(name for name, running in _upgrade_work().items() if running)
    except Exception:
        return "and Homestead could not read which host was mid-upgrade"
    if not going:
        return "and no host was mid-upgrade"
    return f"{', '.join(going[:3])} {'was' if len(going) == 1 else 'were'} mid-upgrade"


def _node(name):
    """A fresh read of a node, or None once it no longer exists."""
    try:
        return kget(f"/api/v1/nodes/{name}")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def _ready(node):
    return any(c.get("type") == "Ready" and c.get("status") == "True"
               for c in (node.get("status") or {}).get("conditions") or [])


def _busy_with(name, own):
    """Another job working on this host, by its title, or "". Fails closed:
    a job list that cannot be read says the host may be busy."""
    try:
        jobs = OPS.stored()
    except Exception:
        return "a job Homestead could not read"
    for item in jobs:
        kind, ref = item.get("kind"), item.get("ref") or {}
        if item.get("id") == own or kind not in HOST_CORDON_KINDS or item.get("status") in OPS.TERMINAL:
            continue
        if kind == "platform-upgrade" and ref.get("component") != "cluster":
            continue
        nodes = [n.get("node") if isinstance(n, dict) else n for n in ref.get("nodes") or []]
        if kind in EVERY_HOST or name in (ref.get("node"), (item.get("resource") or {}).get("name"), *nodes):
            return item.get("title") or kind
    return ""


def _live_jobs():
    """Ids of the jobs not yet ended, or None when the job list cannot be read."""
    try:
        return {item.get("id") for item in OPS.stored() if item.get("status") not in OPS.TERMINAL}
    except Exception:
        return None


def _save(item):
    """Save the job before a write it must not lose track of."""
    OPS.checkpoint(item)


def _mark_path():
    return "/metadata/annotations/" + CORDON_MARK.replace("~", "~0").replace("/", "~1")


def _guarded(node):
    meta = node["metadata"]
    return [{"op": "test", "path": "/metadata/uid", "value": meta.get("uid")},
            {"op": "test", "path": "/metadata/resourceVersion", "value": meta.get("resourceVersion")}]


def _patch_node(name, ops):
    ksend("PATCH", f"/api/v1/nodes/{name}", ops, ctype="application/json-patch+json")


def _retry(error):
    # 409: changed under us; 422: a test op failed, so it changed since the read.
    return isinstance(error, urllib.error.HTTPError) and error.code in (409, 422)


def _claim(item, save, runs=None):
    """Before the Plans (and with them their jobs) go: mark each host one of
    their jobs cordoned, so the job's end can tell that cordon from anyone
    else's. Each is recorded in the job before its mark is written, and
    marked only while a fresh read still shows it cordoned, unmarked (or
    marked by a job that has ended) and with no other job on it. Safe to
    run again: a host already marked as ours is only recorded.
    -> {host: why it was not taken}."""
    ref, own = item["ref"], str(item.get("id") or "")
    if not own:
        return {}
    held, skipped = set(ref.get("held") or []), {}
    claimed = ref.setdefault("cordoned", {})
    runs = _upgrade_runs() if runs is None else runs
    for name in sorted(runs):
        if name in held:
            continue
        for _ in range(WRITE_ATTEMPTS):
            node = _node(name)
            if node is None or not (node.get("spec") or {}).get("unschedulable"):
                break
            if _cordoned_by_person(node):
                # Theirs now, even if this job marked it in an earlier round.
                claimed.pop(name, None)
                skipped[name] = "a person cordoned it on the Hosts page"
                break
            if _left_for_person(node):
                # A job that ended left it for a person to check: no job takes it over.
                claimed.pop(name, None)
                skipped[name] = LEFT_FOR_PERSON
                break
            meta = node["metadata"]
            mark = (meta.get("annotations") or {}).get(CORDON_MARK)
            if mark == own:
                claimed[name] = meta.get("uid")
                break
            if not _cordoned_by_upgrade(node, runs[name]):
                skipped[name] = "it was not cordoned by this upgrade's own job"
                break
            live = _live_jobs() if mark else set()
            if mark and (live is None or mark in live):
                # Stale only when its job is known to have ended (or is gone).
                skipped[name] = f"job {mark} marked its cordon"
                break
            busy = _busy_with(name, own)
            if busy:
                skipped[name] = f"{busy} is working on it"
                break
            claimed[name] = meta.get("uid")
            save(item)
            add = ([{"op": "test", "path": _mark_path(), "value": mark}, {"op": "replace", "path": _mark_path(), "value": own}]
                   if mark else [{"op": "add", "path": _mark_path(), "value": own}] if meta.get("annotations") is not None
                   else [{"op": "add", "path": "/metadata/annotations", "value": {CORDON_MARK: own}}])
            try:
                _patch_node(name, _guarded(node) + [{"op": "test", "path": "/spec/unschedulable", "value": True}] + add)
                break
            except Exception as error:
                if not _retry(error):
                    raise
        else:
            skipped[name] = "it kept changing while Homestead marked it"
    for name in claimed:
        skipped.pop(name, None)
    return skipped


def _release(item):
    """Uncordon the hosts this job marked, each only from a fresh read that
    shows the mark still ours on the same Node, cordoned, Ready, with no
    upgrade still running there and no other job on it - in one patch that
    tests all of that. A Node gone, or replaced, is released.
    -> (uncordoned, {host: why it stays cordoned})."""
    ref, own = item["ref"], str(item.get("id") or "")
    claimed = dict(ref.get("cordoned") or {})
    if not own:
        return [], {}
    freed, left = [], {}
    try:
        names = set(claimed) | {n["metadata"]["name"] for n in _strict_items("/api/v1/nodes")
                                if ((n["metadata"].get("annotations") or {}).get(CORDON_MARK)) == own}
        work = _upgrade_work()
    except Exception as error:
        return [], {name: f"Homestead could not read the cluster ({str(error)[:80]})" for name in claimed}
    for name in sorted(names):
        for _ in range(WRITE_ATTEMPTS):
            try:
                node = _node(name)
            except Exception as error:
                left[name] = f"Homestead could not read it ({str(error)[:80]})"
                break
            if node is None or (claimed.get(name) and node["metadata"].get("uid") != claimed[name]):
                break  # gone, or a new Node by that name: nothing of ours to undo
            if _left_for_person(node):
                # A job - this one in a round run again, or another holding it
                # too - left it for a person to check: only a person gives it back.
                left[name] = LEFT_FOR_PERSON
                break
            meta = node["metadata"]
            if (meta.get("annotations") or {}).get(CORDON_MARK) != own:
                break  # someone has taken it over since
            mark = [{"op": "test", "path": _mark_path(), "value": own}, {"op": "remove", "path": _mark_path()}]
            cordoned = bool((node.get("spec") or {}).get("unschedulable"))
            why = ("" if not cordoned else "its upgrade is still running" if work.get(name)
                   else "it is not Ready yet" if not _ready(node) else "")
            busy = cordoned and not why and _busy_with(name, own)
            if why or busy:
                left[name] = why or f"{busy} is working on it"
                break
            ops = _guarded(node) + mark
            if cordoned:
                ops = _guarded(node) + [{"op": "test", "path": "/spec/unschedulable", "value": True}] + mark + [
                    {"op": "replace", "path": "/spec/unschedulable", "value": False}]
            try:
                _patch_node(name, ops)
                if cordoned:
                    freed.append(name)
                break
            except Exception as error:
                if not _retry(error):
                    left[name] = f"uncordoning it failed ({str(error)[:80]})"
                    break
        else:
            left[name] = "it kept changing while Homestead uncordoned it"
    return freed, left


# Why a host stays cordoned at an upgrade's end that is the host's own state:
# the job leaves its cordon to a person (homestead_cordon.leave_for_person), as
# its words say ("Inspect each, and use Uncordon"), so no later job's release
# takes it off. Another job working on it, or a read or write that failed, is not.
FOR_PERSON_WHY = ("it is not Ready yet", "its upgrade is still running", "its upgrade job or pod was still running")
LEFT_FOR_PERSON = "a job left it cordoned for a person to check"


def _left_for_person(node):
    return any(holder.startswith(CORDON.PERSON_KIND + ":") for holder in CORDON.holders(node))


def _leave_for_person(item, left):
    """At the upgrade's end: each host its job cordoned that stays cordoned for
    one of FOR_PERSON_WHY is left for a person. Only while the mark is still
    this job's (homestead_cordon checks, in one fenced patch)."""
    own, claimed = str(item.get("id") or ""), item["ref"].get("cordoned") or {}
    for name, why in sorted(left.items()):
        if own and name in claimed and why in FOR_PERSON_WHY:
            CORDON.leave_for_person(name, "platform-upgrade", own)


def _said(freed, left):
    out = f"; uncordoned {', '.join(freed)}" if freed else ""
    if left:
        out += ". " + "; ".join(f"{name} stays cordoned: {why}" for name, why in sorted(left.items()))
    return out


def _left_word(left):
    return (". Inspect each, and use Uncordon on the Hosts page once it is safe" if left else "")


def _end(item, outcome):
    """End a cluster upgrade - succeeded, failed or out of time: mark the hosts
    its jobs cordoned, remove the Plans so nothing resumes it with no job
    following, then uncordon those hosts. A host not yet safe is waited for,
    up to RELEASE_WAIT; then the job ends, naming it and what to do."""
    ref = item["ref"]
    first = ref.get("phase") != "releasing"
    # Every round while an upgrade job or pod of ours is still there: the
    # controller can cordon a host (its pod's first step) after the last claim.
    try:
        runs = _upgrade_runs()
        work = _upgrade_work(runs)
        skipped = _claim(item, _save, runs)
    except Exception as error:
        if first:
            raise  # nothing removed yet: the next round tries again
        work, skipped = None, {}
        unread = f"Homestead could not read the upgrade's jobs and pods ({str(error)[:80]})"
    ref["skipped"] = {name: why for name, why in {**(ref.get("skipped") or {}), **skipped}.items()
                      if name not in (ref.get("cordoned") or {})}
    if first:
        ref.update(phase="releasing", outcome=list(outcome), released_at=time.time())
        _save(item)
    remove_plans(item)  # every round: a restart may have come between the record and the removal
    freed, left = _release(item)
    ref["freed"] = sorted(set(ref.get("freed") or []) | set(freed))
    status, progress, message = ref["outcome"]
    try:
        waited = time.time() - float(ref.get("released_at") or 0)
    except (TypeError, ValueError):
        waited = RELEASE_WAIT
    if work is not None:
        try:
            work = _upgrade_work()  # after the Plans went: what still runs now
        except Exception as error:
            work, unread = None, f"Homestead could not read the upgrade's jobs and pods ({str(error)[:80]})"
    going = ["(unread)"] if work is None else sorted(name for name, running in work.items() if running)
    if (left or going) and waited < RELEASE_WAIT:
        why = "; ".join(f"{name} ({why})" for name, why in sorted(left.items()))
        if work is None:
            why = "; ".join(filter(None, (why, unread)))
        elif going and not left:
            why = f"the upgrade's jobs to end on {', '.join(going[:3])}"
        return "running", progress, (f"{message}. Waiting for {why}" if not left else
                                     f"{message}. Waiting to uncordon {why}")[:500]
    if work is None:
        left = {**left, **{name: unread for name in (ref.get("cordoned") or {}) if name not in ref["freed"] and name not in left}}
    elif going:
        left = {**left, **{name: "its upgrade job or pod was still running" for name in going if name not in left}}
    _leave_for_person(item, left)
    left = {**(ref.get("skipped") or {}), **left}
    return status, progress, (message + _said(ref["freed"], left) + _left_word(left))[:500]


def _elapsed(item):
    try:
        return time.time() - float(item["ref"].get("started") or 0)
    except (TypeError, ValueError):
        return 0


# A clock gap between Homestead and the API server, when telling an earlier attempt's
# Job from this upgrade's.
JOB_CLOCK_SKEW = 10


def _upgrade_job(item, job):
    """Whether this Job is this upgrade's: made at or after the upgrade started. A
    Failed Job from an earlier attempt stays until the controller replaces it, and
    must not fail this one in the seconds before (#1307). With no time to compare,
    a Job read after 120 s counts, as before."""
    try:
        made = calendar.timegm(time.strptime((job.get("metadata") or {}).get("creationTimestamp"), "%Y-%m-%dT%H:%M:%SZ"))
        started = float(item["ref"]["started"])
    except (KeyError, TypeError, ValueError):
        return _elapsed(item) > 120
    return made >= started - JOB_CLOCK_SKEW


def _helm_failed(item, job):
    """This upgrade's Helm Job has ended failed. Not its failed count: a lost pod is
    counted there until its replacement starts (#1256, #1307)."""
    return HELM.job_failed(job) and _upgrade_job(item, job)


def _helm_waiting(item, job, job_name, words):
    """The words while it runs: the Helm job's own when its chart keeps failing."""
    if (job.get("status") or {}).get("active") and _upgrade_job(item, job):
        tries = HELM.restarts(HELM_NS, job_name, job, read=kget)
        if tries >= HELM.FAILING_RESTARTS:
            return HELM.failing_words(tries, job_name, HELM_NS)
    return words


def _network_upgrade_status(item):
    ref = item["ref"]
    component, target = ref["component"], ref.get("to", "")
    name = ref.get("name") or next(label for key, label, _ in NETWORK_PARTS if key == component)
    chart = _helmchart(CHARTS[component])
    if not chart:
        return "running", 20, f"Waiting to read {name}'s HelmChart"
    namespace = (chart.get("spec") or {}).get("targetNamespace") or HELM_NS
    # spec.version is desired state. Only the newest Helm release proves
    # which chart was applied, including chart revisions with the same app.
    path = (f"/api/v1/namespaces/{namespace}/secrets?labelSelector="
            + urllib.parse.quote(f"owner=helm,name={CHARTS[component]}", safe=""))
    try:
        secrets = kget(path).get("items", [])
        latest = max(secrets, key=lambda secret: int((secret.get("metadata", {}).get("labels") or {}).get("version", 0)), default=None)
        release = HELM.decode(latest) if latest else None
        if release and (release.get("name") != CHARTS[component] or release.get("namespace") != namespace):
            raise ValueError("release identity mismatch")
        release_chart = ((release or {}).get("chart") or {}).get("metadata") or {}
        if release and release_chart.get("name") != (chart.get("spec") or {}).get("chart"):
            raise ValueError("release chart mismatch")
    except Exception:
        return "running", 20, f"Homestead cannot confirm {name}'s deployed Helm release. Check the release and API access."
    metadata = ((release or {}).get("chart") or {}).get("metadata") or {}
    now = metadata.get("version") or "unknown"
    state = ((release or {}).get("info") or {}).get("status", "")
    if now.lstrip("v") != target.lstrip("v") or state != "deployed":
        job_name = (chart.get("status") or {}).get("jobName") or f"helm-install-{CHARTS[component]}"
        job = _get(f"/apis/batch/v1/namespaces/{HELM_NS}/jobs/{job_name}") or {}
        job_status = job.get("status") or {}
        if now.lstrip("v") == target.lstrip("v") and state == "failed" and not job_status.get("active"):
            return "failed", 50, f"Helm could not deploy {name} chart {target}. Check its Helm release and install job."
        if _helm_failed(item, job):
            return "failed", 50, f"Helm could not apply {name} chart {target}. Check {job_name} in {HELM_NS}."
        return "running", 50 if job_status.get("active") else 20, _helm_waiting(
            item, job, job_name, f"{name} chart {now} → {target}. Waiting for Helm to deploy it.")
    paths = next(paths for key, _, paths in NETWORK_PARTS if key == component)
    agents = []
    try:
        for path in paths:
            # Network charts installed by Homestead target kube-system.
            # Keep their recognised agent names when a target namespace was set.
            if f"/namespaces/{HELM_NS}/" not in path:
                continue
            try:
                agents.append(kget(path.replace(f"/namespaces/{HELM_NS}/", f"/namespaces/{namespace}/")))
            except urllib.error.HTTPError as error:
                if error.code != 404:
                    raise
        if component == "multus":
            kget("/apis/k8s.cni.cncf.io/v1/network-attachment-definitions")
    except Exception:
        return "running", 70, f"{name} chart {target} deployed. Waiting to check the network agents and APIs."
    desired = sum((ds.get("status") or {}).get("desiredNumberScheduled", 0) for ds in agents)
    available = sum((ds.get("status") or {}).get("numberAvailable", 0) for ds in agents)
    ready = bool(agents) and desired > 0 and all(
        not (ds.get("metadata") or {}).get("deletionTimestamp")
        and (ds.get("status") or {}).get("observedGeneration", 0) >= (ds.get("metadata") or {}).get("generation", 1)
        and (ds.get("status") or {}).get("updatedNumberScheduled", 0) == (ds.get("status") or {}).get("desiredNumberScheduled", 0)
        and (ds.get("status") or {}).get("numberAvailable", 0) == (ds.get("status") or {}).get("desiredNumberScheduled", 0)
        for ds in agents)
    app = metadata.get("appVersion") or ""
    version = f"{name} chart {target}" + (f" ({app})" if app else "")
    if ready:
        return "succeeded", 100, f"{version} deployed. It is available on all {desired} hosts."
    return "running", 75, f"{version} deployed. Agents are available on {available} of {desired} hosts. The rollout is pending."


def status(item):
    """The job tray's view of an upgrade: (status, progress, message)."""
    ref = item["ref"]
    component, target = ref.get("component"), ref.get("to", "")
    if component == "cluster":
        if ref.get("phase") == "releasing":
            return _end(item, tuple(ref.get("outcome") or ("failed", 0, "The upgrade ended")))
        if ref.get("phase") == "controller":
            if not _controller_ready():
                if _elapsed(item) > CONTROLLER_WAIT:
                    return "failed", 5, "The system-upgrade-controller did not start. Its Helm job in kube-system says why."
                return "running", 3, "Installing the system-upgrade-controller"
            if ref.get("move_id"):
                ref["phase"] = "host-check"
            else:
                try:
                    with VALIDATED.POLICY_LOCK:
                        current = _component("cluster")
                        if current["next"] != target:
                            raise ValueError("The available upgrade changed while the upgrade controller was starting. Review Updates again.")
                        _check_combination_review(current, ref.get("combination_review"))
                        _write_plans(target)
                except ValueError as error:
                    return "failed", 5, str(error)
                ref["phase"] = "nodes"
        if ref.get("phase") == "host-check":
            import homestead_move_distribution as DISTRIBUTION
            return DISTRIBUTION.advance(item)
        versions = node_versions()
        done = sum(1 for v in versions.values() if v == target)
        # A deadline on the node wait: one more node done restarts it.
        if done > int(ref.get("done") or 0) or "done_at" not in ref:
            ref.update(done=max(done, int(ref.get("done") or 0)), done_at=time.time())
        # So is an upgrade pod the controller started since: a node being worked on.
        started = _newest_upgrade_pod()
        if started > float(ref.get("done_at") or 0):
            ref["done_at"] = started
        stalled = time.time() - float(ref.get("done_at") or time.time()) > NODE_WAIT
        if not versions:
            if stalled:
                return _end(item, ("failed", item.get("progress") or 5,
                                   f"The cluster's API listed no nodes for {NODE_WAIT // 60} minutes"))
            # A server restarting on its new version: the API answers with
            # no nodes, or not at all, for a moment. Not a step of its own.
            return "running", item.get("progress") or 5, item.get("message") or "Waiting for the cluster's API while a server restarts"
        if versions and done == len(versions):
            finishing = _upgrade_jobs_running()
            since = time.time() - ref.setdefault("versions_at", time.time())
            if finishing and since < JOB_FINISH_WAIT:
                return "running", 98, f"Every host runs {target}. Waiting for the upgrade job on {', '.join(finishing[:3])} to finish."
            return _end(item, ("succeeded", 100, f"Every node runs {target}"))
        failed, output = _failed_upgrade_job()
        if failed:
            OPS.note_output(item, output)
            return _end(item, ("failed", int(100 * done / max(1, len(versions))), failed))
        waiting = sorted(name for name, v in versions.items() if v != target)
        if stalled:
            return _end(item, ("failed", 5 + int(90 * done / max(1, len(versions))),
                               f"No further host reached {target} in {NODE_WAIT // 60} minutes. "
                               f"{', '.join(waiting[:3])} did not, {_mid_upgrade()}. "
                               f"kubectl -n {SUC_NS} get jobs,pods shows where it stopped"))
        return ("running", 5 + int(90 * done / max(1, len(versions))),
                f"{done} of {len(versions)} hosts on {target}. Next: {', '.join(waiting[:3])}")
    if component in CHART_INDEX:
        return _network_upgrade_status(item)
    if component == "longhorn":
        if ref.get("v2_mode"):
            job = _get(f"/apis/batch/v1/namespaces/{HELM_NS}/jobs/helm-install-longhorn") or {}
            if _helm_failed(item, job):
                return "failed", 20, "Helm could not apply Longhorn. Check its install job in kube-system."
            import homestead_lhv2_upgrade as V2
            return V2.progress(item)
        now = longhorn_version()
    elif component == "kubevirt":
        now, phase = kubevirt_version()
    elif component == "macvtap":
        import homestead_macvtap as MACVTAP
        state = MACVTAP.inspect()
        now = state["version"] if state["ready"] else ""
    elif component == "cdi":
        now, phase = cdi_version()
    else:
        return "failed", 100, "Unknown platform component. Check this upgrade before trying again."
    if ref.get("how") == "manifests":
        if now == target and phase == "Deployed":
            return "succeeded", 100, f"{ref.get('name', component)} runs {target}"
        if phase in ("Failed", "Error"):
            return "failed", 50, f"{ref.get('name', component)} reports {phase}. Check its operator before trying again."
        if _elapsed(item) > 30 * 60:
            return "failed", 50, f"Timed out waiting for {ref.get('name', component)} {target}. Its operator may still be updating."
        return "running", 50, f"{ref.get('name', component)} {now or '…'} → {target}; {phase or 'waiting for operator status'}"
    if now == target:
        return "succeeded", 100, f"{ref.get('name', component)} runs {target}"
    job = _get(f"/apis/batch/v1/namespaces/{HELM_NS}/jobs/helm-install-{CHARTS.get(component, component)}") or {}
    job_status = job.get("status") or {}
    if _helm_failed(item, job):
        return "failed", 50, f"Helm could not apply it. The log of the helm-install-{CHARTS.get(component)} job in kube-system says why."
    return "running", 50 if job_status.get("active") else 20, _helm_waiting(
        item, job, f"helm-install-{CHARTS.get(component, component)}", f"{ref.get('name', component)} {now or '…'} → {target}")


def cancel_plan(item):
    if item["ref"].get("component") == "longhorn" and item["ref"].get("v2_mode") == "live":
        return {"mode": "stop", "undo": ["Pause V2 live upgrades before the next host"],
                "keeps": ["The manager upgrade and current host upgrade continue. No version is rolled back."],
                "severity": "low", "needs": "admin"}
    if item["ref"].get("component") == "cluster":
        return {"mode": "stop", "undo": ["The upgrade Plans are removed, so no further node is upgraded",
                                         "Hosts this upgrade cordoned are uncordoned once they are Ready"],
                "keeps": ["Hosts already upgraded stay on the new version, and a host part-way through finishes",
                          "A host still restarting, or that another job is working on, stays cordoned. "
                          "The job says which."],
                "severity": "low", "needs": "admin"}
    return {"mode": "forget", "keeps": ["The new version is already being rolled out by its operator or Helm. "
                                        "It continues and only stops showing here."]}


def _remove_saved_plans(item, plans):
    """remove_plans for a cancel: only ours, and only those it first saw."""
    uids = item["ref"].get("cancel_uids") or {}
    for path in plans:
        current = KUBE.get_optional(path, read=kget)
        if current and uids.get(path) and _our_plan(current, item):
            RERUN._delete_same(path, uids[path], ksend)


def cancel_run(item, _options):
    if item["ref"].get("component") == "longhorn" and item["ref"].get("v2_mode") == "live":
        import homestead_lhv2_upgrade as V2
        if parse(longhorn_version()) and parse(longhorn_version())[:3] >= (1, 13, 0):
            if item["ref"].get("v2_pause_sent"):
                # A run cut off after it asked: on now, it never landed or someone turned it back on,
                # and nothing tells which. Theirs is not undone.
                if V2._setting(V2.AUTO)[1].get("v2") != "false":
                    return ("V2 live upgrades read as on. Homestead asked to pause them before it restarted, and does "
                            "not ask again in case someone turned them back on: check that setting")
            else:
                item["ref"]["v2_pause_sent"] = True
                OPS.keep_cancel_ref(item)
                V2._set(V2.AUTO, "false")
        return "Paused before the next V2 host. The manager and the current host's upgrade can still finish."
    if item["ref"].get("component") == "cluster":
        # Before anything goes: run again, a Plan made since is a later upgrade's.
        if item["ref"].get("move_id") and item["ref"].get("phase") in ("controller", "host-check") and not item["ref"].get("hosts_sent"):
            return "Stopped before the first host was updated."
        plans = [f"{PLANS}/{name}" for name in PLAN_NAMES]
        RERUN.remember(item, kget, *plans)
        # Marks first: removing the Plans removes the jobs that say which cordons are ours.
        skipped = _claim(item, lambda _item: None) if item["ref"].get("phase") != "releasing" else {}
        # Saved too: with the Plans gone, a run cut off here could not say why these stay cordoned.
        item["ref"]["skipped"] = {**(item["ref"].get("skipped") or {}), **skipped}
        OPS.keep_cancel_ref(item)
        _remove_saved_plans(item, plans)
        freed, left = _release(item)
        _leave_for_person(item, left)
        freed = sorted(set(item["ref"].get("freed") or []) | set(freed))
        left = {**(item["ref"].get("skipped") or {}), **skipped, **left}
        return ("Stopped: no further node is upgraded" + _said(freed, left) + _left_word(left))[:500]
    return ""


# ------------------------------------------------------------------ Harvester
def start_harvester(version, offered):
    """An Upgrade for a version Harvester offers - what its dashboard's
    Upgrade button makes. Harvester checks it before it begins."""
    names = {row["version"] for row in offered}
    if version not in names:
        raise ValueError(f"Harvester does not offer {version}. It offers {', '.join(sorted(names)) or 'nothing now'}.")
    body = {"apiVersion": "harvesterhci.io/v1beta1", "kind": "Upgrade",
            "metadata": {"generateName": "hvst-upgrade-", "namespace": "harvester-system"},
            "spec": {"version": version}}
    made = ksend("POST", "/apis/harvesterhci.io/v1beta1/namespaces/harvester-system/upgrades", body) or {}
    return (made.get("metadata") or {}).get("name", "")


def _report_route(request):
    if (request.query.get("force") or [""])[0] == "1":
        return FORCED.run("components", _forced_report)
    return homestead_routes.cached("components", 60, report)


def _forced_report():
    """A report with the releases fetched again, kept as the answer quiet
    reads get too (unless an upgrade forgot it meanwhile)."""
    epoch = CACHE.epoch("components")
    value = report(force=True)
    CACHE.keep("components", value, epoch)
    return value


def _upgrade_route(request):
    with VALIDATED.POLICY_LOCK:
        VALIDATED.require_idle_platform(OPS.stored(), OPS.TERMINAL)
        if VALIDATED.settings()["platform"] == "validated":
            VALIDATED.require_confirmed()
        b = request.body
        try:
            return upgrade(str(b.get("component") or ""), str(b.get("to") or ""), b, reserve=_reserve_upgrade)
        finally:
            homestead_routes.forget("components", "helm", "platform")


def _move_path(document, spec, versions, target=None):
    import homestead_combination_paths as PATHS
    import homestead_combination_move as MOVE
    result = PATHS.plan(document, spec, versions, next_step, target_id=target)
    steps = result["steps"]
    if len(steps) > 1:
        reason = MOVE.review_blocker(steps)
        if reason:
            if not target:
                # A storage update needs separate choices. It must not hide an available managed move.
                managed = {key: values for key, values in versions.items() if key in MOVE.SUPPORTED}
                alternative = PATHS.plan(document, spec, managed, next_step)
                if alternative["steps"] and not MOVE.review_blocker(alternative["steps"]):
                    return alternative
            result.update(status="separate-review", reason=reason)
    return result


def _path_route(request):
    """Preview moves using the current cluster and the versions its update handlers support."""
    if VALIDATED.settings()["platform"] != "validated":
        raise ValueError("Select Validated only to find a move to a tested set.")
    snapshot = report(live=True)
    installation = snapshot["installed_combination"]
    if not installation.get("spec"):
        return {"status": "unavailable", "reason": installation.get("reason") or "Refresh the cluster versions first.",
                "steps": [], "target_id": None}
    versions = {}
    for row in snapshot["components"]:
        key = row.get("validation_part")
        if key and row["how"] in PARTS.MANAGED:
            available, error = releases(key)
            if not error:
                versions[key] = available
    target = (request.query.get("target") or [None])[0] or None
    document = VALIDATED.combination_catalog()
    result = _move_path(document, installation["spec"], versions, target)
    result["destination"] = next((r for r in VALIDATED.COMBINATIONS.rows(document) if r["id"] == result["target_id"]), None)
    if result["status"] in ("direct", "tested-steps") and result["steps"]:
        step = result["steps"][0]
        first = next((r for r in snapshot["components"] if r.get("validation_part") == step["part"]), {})
        offer = first.get("tested_upgrade") or {}
        if first.get("next") == step["to"] and offer.get("combination") == step["combination"]:
            result["next_component"] = first["id"]
            result["next_source_id"] = offer["source_id"]
    return result


def _reserve_upgrade(result, *, move_id=None, move_step=None):
    # Store the intent first. If a worker loses its reply, the resolver observes the existing job.
    return OPS.start(
        "platform-upgrade", f"Upgrade {result['name']} to {result['to']}",
        {"kind": "Cluster" if result["component"] == "cluster" else
                 result["name"] if result.get("how") == "manifests" else "HelmChart", "name": result["name"],
         "namespace": ""}, "/system/cluster",
        {"component": result["component"], "name": result["name"], "from": result["from"],
         "to": result["to"], "started": time.time(),
         **({"how": result["how"]} if result.get("how") else {}),
         "phase": result.get("phase", ""),
         **({"move_id": move_id, "move_step": move_step} if move_id else {}),
         **({"combination_review": result["combination_review"]} if "combination_review" in result else {}),
         **({"held": result["held"]} if "held" in result else {}),
         **({"v2_mode": result["v2_mode"]} if result.get("v2_mode") else {})},
        "Starting the upgrade. Follow this job to see which version is running.", unless=("platform-upgrade",))


def _manage_operator_route(request):
    component = str(request.body.get("component") or "")
    if component not in OPERATOR_MANIFESTS.PARTS or request.body.get("confirm") is not True:
        raise ValueError("Review and confirm enabling Homestead operator upgrades")
    p = platform(True) or {}
    if _helmchart(CHARTS[component]):
        raise ValueError("This operator already has a HelmChart. Manage its existing release.")
    version, _ = kubevirt_version() if component == "kubevirt" else cdi_version()
    OPERATOR_MANIFESTS.enable(component, version, kget, ksend, p, addons)
    homestead_routes.forget("components")
    return {"ok": True, "detail": f"Homestead upgrades enabled for {OPERATOR_MANIFESTS.PARTS[component][0]}"}


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("GET", "/api/cluster/components"): ("viewer", _report_route),
    ("GET", "/api/cluster/components/path"): ("viewer", _path_route),
    ("POST", "/api/cluster/components/upgrade"): ("admin", _upgrade_route),
    ("POST", "/api/cluster/components/manage-operator"): ("admin", _manage_operator_route),
}


@functools.wraps(status)
def _job_status(item):
    # Acquire locks in the same order as a new dispatch. A worker may have
    # observed the reserved job while its submitting request was still running.
    # The job's own resolver: it waits, a person's request is bounded.
    with VALIDATED.POLICY_LOCK.waiting():
        with OPS.dispatch_guard():
            current = next((j for j in OPS.stored() if j["id"] == item["id"]), None)
            if current != item or item.get("cancel_request"):
                return item["status"], item["progress"], item["message"]
        return status(item)


def register(ops):
    """The job store's entry for a platform upgrade (#622)."""
    # Longhorn's version, which the V2 engine on Volumes names, as well (#978).
    ops.RESOLVERS["platform-upgrade"] = homestead_routes.drops_when_ended(_job_status, "helm", "lhv2", "components", "platform")
    ops.CANCELLERS["platform-upgrade"] = (cancel_plan, cancel_run)
