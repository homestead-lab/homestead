"""Homestead's own configuration, part by part, for its backup and restore
(homestead_config_backup). Linked clusters are not a part: restoring an old
shared key cuts the links.

Most parts are ConfigMaps and Secrets. The settings a module keeps itself
are pieces (export, check, apply): only the settings, never the state kept
beside them (a rollout's progress, a trim's results, held alerts), each
read, checked and written through its own module, under its own lock.
NOT_CONFIGURATION names what Homestead keeps that is deliberately in no
part, so a new store has to be placed (tests/test_config_parts_cover.py)."""
import base64
import time
import urllib.error

import homestead_alert_webhook as WEBHOOK
import homestead_alerts as ALERTS
import homestead_auth as AUTH
import homestead_group_tiers as GROUPS
import homestead_hardware as HW
import homestead_host_console as HOST_CONSOLE
import homestead_imports as IMP
import homestead_ipam as IPAM
import homestead_isos as ISOS
import homestead_kube as KUBE
import homestead_logalerts as LOGALERTS
import homestead_longhorn as LH
import homestead_longhorn_target as TARGET
import homestead_mqtt as MQTT
import homestead_names as NAMES
import homestead_os_rollout as OSR
import homestead_portal as PORTAL
import homestead_quiet_hours as QUIET
import homestead_self_data_cookie as DATA_COOKIE
import homestead_shared as SHARED
import homestead_shares as SHARES
import homestead_ups as UPS
import homestead_ups_rule as UPS_RULE
import homestead_validated as VALIDATED
import homestead_vip_registry as VIP_REGISTRY
import homestead_vmstore as VMSTORE
import homestead_weekly_trim as TRIM


def parts(default_ns, smb_ns, settings_map):
    """The parts, as homestead_config_backup.bind takes them."""
    DEFAULT_NS, SMB_NAMESPACE = default_ns, smb_ns
    return [
        {"id": "settings", "label": "Settings", "detail": "Site name, health thresholds, update policy, App Store feed",
         "objects": [("configmaps", DEFAULT_NS, settings_map)]},
        {"id": "users", "label": "Users and roles", "detail": "Every account, its role and password",
         "caution": "Replaces every account and password with the backup's, and signs everyone out. Sign in again with an account from the backup.",
         "default": False, "objects": [("secrets", DEFAULT_NS, AUTH.SECRET_NAME())]},
        {"id": "hardware", "label": "Hardware features", "detail": "Device mappings: iGPU, Coral, USB and the rest",
         "objects": [("configmaps", DEFAULT_NS, HW._hardware_map())]},
        {"id": "vips", "label": "Virtual IPs", "detail": "The saved virtual IPs, their labels and the default app virtual IP",
         "objects": [("configmaps", DEFAULT_NS, VIP_REGISTRY.VIP_MAP)]},
        {"id": "ipam", "label": "IP addresses", "detail": "Subnets, documented addresses, and the UniFi connection",
         "objects": [("configmaps", DEFAULT_NS, IPAM._map()), ("secrets", DEFAULT_NS, IPAM._secret())]},
        {"id": "mqtt", "label": "MQTT", "detail": "The broker, its credentials and what is published",
         "objects": [("configmaps", DEFAULT_NS, MQTT._map()), ("secrets", DEFAULT_NS, MQTT._secret())]},
        {"id": "portal", "label": "Portal", "detail": "Its sections and tiles",
         "objects": [("configmaps", DEFAULT_NS, PORTAL._map())]},
        {"id": "group-tiers", "label": "Group tiers", "detail": "The priority tier each Containers group gives the apps that follow it",
         "objects": [("configmaps", DEFAULT_NS, GROUPS._map())]},
        {"id": "shares", "label": "Network shares", "detail": "Shares, their options, and SMB users",
         "caution": "Restores the share settings and SMB users. The volumes they point at must still exist.",
         "objects": [("configmaps", SMB_NAMESPACE, SHARES.CONFIGMAP()), ("secrets", SMB_NAMESPACE, SHARES.SECRET())]},
        {"id": "sources", "label": "Import sources", "detail": "Unraid and Docker hosts to import from",
         "objects": [("configmaps", DEFAULT_NS, IMP._sources_map())]},
        {"id": "vmstore", "label": "VM image store", "detail": "The cloud images kept, and whether they refresh",
         "objects": [("configmaps", DEFAULT_NS, VMSTORE.CONFIGMAP)]},
        {"id": "ups", "label": "UPS", "detail": "The NUT server and the shutdown rule's timings",
         "caution": "The shutdown rule comes back turned off. Turn it on again under UPS.",
         "pieces": [_piece("ups", _ups_export, _ups_check, _ups_apply, _ups_clear, prepare=_ups_prepare)]},
        {"id": "alerts", "label": "Alerts", "detail": "The alert webhook, log alerts and each person's quiet hours",
         "pieces": [_piece("webhook", _webhook_export, _webhook_check, WEBHOOK.save, lambda: WEBHOOK.save({"webhook": ""})),
                    _piece("log-alerts", _rules_export, _rules_check, _rules_apply, lambda: _rules_apply([])),
                    _piece("quiet-hours", _quiet_export, _quiet_check, _quiet_apply,
                           prepare=_quiet_prepare, put_back=_quiet_put_back)]},
        {"id": "os-updates", "label": "OS updates",
         "detail": "The update window, restarts, who manages host updates, and the first host and the wait",
         "pieces": [_piece("os-updates", _os_export, _os_check, _os_apply,
                           lambda: OSR.save_settings(OSR.DEFAULTS))]},
        {"id": "weekly-trim", "label": "Weekly trim", "detail": "On or off, its day and hour, and the volumes left out",
         "pieces": [_piece("weekly-trim", _trim_export, _trim_check, _trim_apply, prepare=_trim_prepare)]},
        {"id": "iso-library", "label": "ISO library", "detail": "The share folders ISO images are read from, and how long unused copies are kept",
         "caution": "The shares the folders are in come back with Network shares.",
         "pieces": [_piece("iso-library", _iso_export, _iso_check, _iso_apply)]},
        {"id": "host-console", "label": "Host console", "detail": "Whether hosts have the console on their own screen",
         "caution": "Hosts are brought to the restored setting a couple at a time, every ten minutes.",
         "pieces": [_piece("host-console", _console_export, _console_check, _console_apply, _console_clear)]},
        {"id": "platform-policy", "label": "Platform version policy", "detail": "Validated versions only, latest stable, or custom versions",
         "pieces": [_piece("platform-policy", _policy_export, _policy_check,
                           lambda name: VALIDATED.save_settings({"policy": name}))]},
        {"id": "backup-target", "label": "Backup target", "detail": "Where volume backups go, with its access keys",
         "caution": "Holds the backup target's access keys. Restoring it points volume backups at that target.",
         "default": False, "backup_default": False,
         "pieces": [_piece("backup-target", _target_export, _target_check, _target_apply, _target_clear,
                            put_back=_target_put_back)]},
    ]


# The stores the pieces above read and write: object_name() keys and
# data-volume files.
PIECE_STORES = {"objects": {"ups": "UPS"},
                "literals": {"homestead-iso-library": "ISO library", "homestead-backup-target": "Backup target"},
                "files": {"host-consoles.json": "Host console", "alert-webhook.json": "Alerts", "logalerts.json": "Alerts", "quiet-hours.json": "Alerts",
                          "os-rollout.json": "OS updates", "weekly-trim.json": "Weekly trim",
                          "validated-versions-settings.json": "Platform version policy",
                          "cluster-upgrade-strategy.json": "Platform version policy"}}

# What Homestead keeps that is in no part, and why: a ConfigMap or Secret by
# its object_name() key, or by its name where a module names it outright
# ("literals": any constant "homestead-…", and configmaps/… or secrets/…
# paths written out), a data-volume file (or a key inside an object) by its name. A new store goes in a part or here (tests/test_config_parts_cover.py).
RECORD = "a record of what happened: history, audit, jobs, alerts, sign-ins"
READING = "a reading or cache, made again from the cluster and the hosts"
STATE = "work in progress, or the state a loop keeps between rounds"
INSTALL = "made by and for this install: keys, setup codes, push subscriptions"
KEY = "a key inside an object that a part holds, or that is listed here"
LINKED = "linked clusters: restoring an old shared key cuts the links"
WORKLOAD = "the name of a workload or class Homestead runs, not a setting"
NAMED = "a name for something that is not a stored object: a unit, ticket, bucket, cookie, alias or file format"
NOT_CONFIGURATION = {
    "objects": {
        "smb": WORKLOAD, "nfs": WORKLOAD, "isos": WORKLOAD, "smart-key": INSTALL,
        "shell-sessions": STATE, "outage-carry": STATE,
        "share-logins": "the SMB server's copy of the share passwords, written again from the Network shares part",
    },
    "literals": {
        "homestead-fleet": LINKED, "homestead-fleet-key": LINKED,
        "homestead-move-credentials": "a move's own credentials, made for that move and removed after it",
        "homestead-objectstore-keys": INSTALL, "homestead-backup-credentials": INSTALL,
        "homestead-setup": INSTALL, "homestead-install": INSTALL, "homestead-allocation-auth": INSTALL,
        "homestead-cluster-shutdown": STATE, "homestead-network-change": STATE, "homestead-leader": STATE,
        "homestead-clusters": LINKED,
        "homestead-snapshot-controller": WORKLOAD, "homestead-system-upgrade": WORKLOAD, "homestead-macvtap": WORKLOAD,
        "homestead-objectstore": WORKLOAD, "homestead-single-copy": WORKLOAD, "homestead-weekly-trim": WORKLOAD,
        "homestead-recycle-cleanup": WORKLOAD, "homestead-smb": WORKLOAD, "homestead-nodeprobe": WORKLOAD,
        "homestead-owner": WORKLOAD,
        "homestead-config-backup": NAMED, "homestead-bond-rollback": NAMED, "homestead-bond-lacp": NAMED,
        "homestead-os-upgrade": NAMED, "homestead-promote": NAMED, "homestead-backups": NAMED,
        "homestead-revert": NAMED, "homestead-import-source": NAMED, DATA_COOKIE.NAME: NAMED,
        "homestead-rebuild": NAMED, "homestead-bridge-rollback": NAMED,
    },
    "files": {
        # keys inside objects
        "settings.json": KEY, "settings.unreadable.json": KEY, "store.json": KEY, "features.json": KEY,
        "ipam.json": KEY, "mqtt.json": KEY, "links.json": KEY, "group-tiers.json": KEY, "shares.json": KEY,
        "credentials.json": KEY, "sources.json": KEY, "vips.json": KEY, "ups.json": KEY, "rule.json": KEY,
        "countdown.json": STATE, "state.json": STATE, "fleet.json": LINKED, "clusters.json": LINKED,
        # records
        "agent-audit.jsonl": RECORD, "agent-requests.json": RECORD, "alerts.json": RECORD, "audit.jsonl": RECORD,
        "change-history.json": RECORD, "cluster-events.json": RECORD, "console-audit.jsonl": RECORD,
        "events.json": RECORD, "history.json": RECORD, "history-live.json": RECORD,
        "image-update-history.jsonl": RECORD, "operations.json": RECORD, "operations-v2.json": RECORD,
        "related-jobs.json": RECORD, "restarts.json": RECORD, "signins.jsonl": RECORD, "uptime.json": RECORD,
        "usage.json": RECORD, "api-key-usage.json": RECORD, "rebuild-failures.json": RECORD,
        "vm-power-approvals.json": RECORD, "timeline-seen.json": RECORD, "timeline-summary.json": RECORD,
        "page-forgets.json": RECORD, "page-snapshot.json": RECORD,
        # readings and caches
        "baseline.json": READING, "host-os.json": READING, "host-ports.json": READING, "image-scans.json": READING,
        "image-unused-since.json": READING, "icon-addresses.json": READING, "manifest.json": READING,
        "manifests-skipped.json": READING, "node-parity.json": READING, "platform.json": READING,
        "smart-readings.json": READING, "storage-forecast.json": READING, "validated-versions.json": READING,
        "validated-versions-state.json": READING, "combination-rehearsal-status.json": READING,
        "validated-versions-go-on.json": "an admin's 30-day permission for the list state this cluster had then",
        "expiry.json": READING, "self-health.json": READING,  # only in a bug report package
        # state
        ".operations-initialized.json": STATE, ".operations-v2-initialized.json": STATE,
        ".self-data-completed-v1.json": STATE, ".self-data-handoff-v1.json": STATE,
        ".vm-power-approvals-initialized.json": STATE, "apparmor-fix.json": STATE,
        "disk-autotags.json": STATE, "host-limits.json": STATE,
        "kernel-holds.json": STATE, "lan-carry.json": STATE, "leader-state.json": STATE,
        "move-backup-target.json": STATE, "moves.json": STATE, "outage-actions.json": STATE, "plan.json": STATE,
        "practice.json": STATE, "previous-volumes.json": STATE, "pull-watch-asked.json": STATE,
        "recovery.json": STATE, "root-guard.json": STATE, "schedules.json": STATE, "self-data-grow.json": STATE,
        "storage-runtime-v1.json": STATE, "transfer-jobs.json": STATE,
        # this install's own
        "smb-locks.json": "live SMB sessions and local permission to disconnect them must never be imported",
        "homestead.json": INSTALL, "push.json": INSTALL, "vapid.json": INSTALL, "setup.json": INSTALL,
        "setup-code.json": INSTALL, "welcome.json": INSTALL,
        "default-class.json": "a hint: the chosen default class is the cluster's own annotation, which stays on its StorageClass",
    },
}

# Names above that an open pull request adds, by that request: they may be
# listed before it merges, whichever merges first. Drop each once it has.
ARRIVING = {"transfer-jobs.json": "#1713", "homestead-bridge-rollback": "#1726"}


def _piece(name, export, check, apply, clear=None, prepare=None, put_back=None):
    out = {"name": name, "export": export, "check": check, "apply": apply}
    for key, value in (("clear", clear), ("prepare", prepare), ("put_back", put_back)):
        if value:
            out[key] = value
    return out


# ---------------------------------------------------------------- UPS
def _ups_export():
    cm = KUBE.get_optional(UPS._store())
    if not cm:
        return None
    connection = UPS._record(cm)
    if not connection["host"]:
        return None
    return {"connection": connection, "rule": UPS_RULE._rule_of(cm)}


def _ups_check(saved):
    return {"connection": UPS.clean((saved or {}).get("connection")),
            "rule": UPS_RULE.clean_rule((saved or {}).get("rule") or UPS_RULE.RULE_DEFAULTS)}


def _ups_prepare(value):
    # A rule that runs the cluster shutdown by itself is turned on only with
    # the tick its dialog asks for, never by a restore. A failed restore puts
    # back the rule as it was, on or off.
    return {**value, "rule": {**value["rule"], "on": False}}


def _ups_apply(value):
    try:
        UPS._write(value["connection"])
    except ValueError:
        # A restore repairs a record that is not settings, as Remove does on
        # the page; never one that only came back garbled once.
        if not UPS._record_broken():
            raise

        def overwrite(_):
            if not UPS._record_broken():
                raise ValueError("The UPS settings changed meanwhile. Nothing was changed.")
            return dict(value["connection"])
        KUBE.update_json(UPS._store(), "ups.json", overwrite, replace=True, indent=1)
    UPS_RULE._write_rule(value["rule"])
    UPS._wake.set()


def _ups_clear():
    _ups_apply({"connection": dict(UPS.DEFAULTS), "rule": dict(UPS_RULE.RULE_DEFAULTS)})


# ---------------------------------------------------------------- alerts
def _webhook_export():
    return WEBHOOK.load()


def _webhook_check(saved):
    cfg = WEBHOOK.clean(saved)
    if not cfg:
        raise ValueError("the alert webhook has no address")
    try:
        WEBHOOK.OUTAGE.destination(cfg["webhook"], bool(cfg.get("lan")))
    except WEBHOOK.OUTAGE.Refused as error:
        raise ValueError(str(error)) from None
    except OSError:
        pass        # not found now: checked again at each call, as a save does
    return cfg


RULE_FIELDS = ("id", "name", "apps", "query", "regex", "case", "threshold", "window", "severity")


def _rules_export():
    rules = LOGALERTS.listing()["rules"]
    return [{**{k: r[k] for k in RULE_FIELDS if k in r}, "paused": bool(r.get("paused")),
             **({"paused_note": r["paused_note"]} if r.get("paused_note") else {})} for r in rules] or None


def _rules_check(saved):
    if not isinstance(saved, list) or len(saved) > LOGALERTS.MAX_RULES:
        raise ValueError(f"log alerts are a list of at most {LOGALERTS.MAX_RULES}")
    ids = [r.get("id") for r in saved if isinstance(r, dict)]
    if len(set(ids)) != len(saved):
        raise ValueError("two log alerts have the same id")
    out = []
    for rule in saved:
        # Apps are not checked against what runs here: after a restore onto a
        # new install they come back later.
        checked = LOGALERTS.validate(rule, None, set(ids))
        if not isinstance(rule.get("paused", False), bool):
            raise ValueError("a log alert is paused or not")
        checked["paused"] = rule.get("paused", False)
        if rule.get("paused_note"):
            checked["paused_note"] = str(rule["paused_note"])[:200]
        out.append(checked)
    return out


def _rules_apply(rules):
    gone = []
    with LOGALERTS._lock:
        state = LOGALERTS._load()
        old = {r["id"]: r for r in state["rules"]}
        minute = int(time.time() // 60)
        kept = []
        for rule in rules:
            before = old.get(rule["id"])
            rule = {k: v for k, v in rule.items() if k != "paused" or v}
            if rule.get("paused"):
                rule["paused_at"] = (before or {}).get("paused_at", minute)
            if not before or any(before.get(k) != rule.get(k) for k in LOGALERTS._COUNTED):
                state["counts"].pop(rule["id"], None)
                state["status"].pop(rule["id"], None)
            kept.append(rule)
        new_ids = {r["id"] for r in kept}
        for rule_id, rule in old.items():
            if rule_id not in new_ids:
                state["counts"].pop(rule_id, None)
                state["status"].pop(rule_id, None)
                gone.append(rule)
        state["rules"] = kept
        LOGALERTS._save(state)
    for rule in gone:
        LOGALERTS._withdraw(f"logs:{rule['id']}", f"{rule.get('name', 'A log alert')}: removed",
                            "This log alert was replaced by a configuration restore.")


def _quiet_export():
    users = QUIET._users(SHARED.read_json(QUIET._path(), {}))
    out = {}
    for user, raw in users.items():
        row = QUIET._row(raw)
        if row and row["on"]:
            out[user] = {k: row[k] for k in ("start", "end", "days", "tz")}
    return out or None


def _quiet_check(saved):
    if not isinstance(saved, dict):
        raise ValueError("quiet hours are kept per person")
    out = {}
    for user, rule in saved.items():
        if not isinstance(user, str) or not user:
            raise ValueError("quiet hours belong to a named account")
        out[user] = QUIET.clean({**(rule if isinstance(rule, dict) else {}), "on": True})
    return out


def _quiet_prepare(rules):
    # Quiet hours count from the alert log: a restore that could not save them is refused first.
    try:
        ALERTS.log(limit=0, strict=True)
    except Exception:
        raise ValueError("quiet hours cannot be restored while the alert log cannot be read") from None
    return rules


def _quiet_apply(rules):
    now = time.time()
    for user, rule in rules.items():
        QUIET.save(user, {**rule, "on": True}, now)


def _quiet_put_back(before, applied):
    """Each person the restore wrote, as they were: their quiet hours, or off."""
    before, now = before or {}, time.time()
    for user in applied:
        QUIET.save(user, {**before[user], "on": True} if user in before else {"on": False}, now)


# ---------------------------------------------------------------- hosts
def _os_check(saved):
    # The first host is kept even when it is not a host here (a restore onto a
    # rebuilt cluster) or is the leader's host: a saved first host never blocks,
    # and an update falls back for it (homestead_os_rollout.start).
    return OSR.clean_settings(saved, check_host=False)


def _os_apply(value):
    OSR.save_settings(value, check_host=False)


def _os_export():
    state = OSR._load()
    return OSR.settings(state) if state.get("settings") else None


def _trim_export():
    state = SHARED.read_json(TRIM._path(), {})
    if not any(k in state for k in ("enabled", "weekday", "hour", "left_out")):
        return None
    weekday, hour = TRIM.slot_of(state)
    rows = state.get("left_out") if isinstance(state.get("left_out"), dict) else {}
    return {"enabled": state.get("enabled", True) is not False, "weekday": weekday, "hour": hour,
            "left_out": rows}


def _trim_check(saved):
    saved = saved if isinstance(saved, dict) else {}
    if not isinstance(saved.get("enabled"), bool):
        raise ValueError("the weekly trim is on or off")
    if not (TRIM._whole(saved.get("weekday"), 6) and TRIM._whole(saved.get("hour"), 23)):
        raise ValueError("the weekly trim's weekday is 0 (Monday) to 6 (Sunday) and its hour 0 to 23")
    rows = saved.get("left_out") or {}
    if not isinstance(rows, dict) or not all(isinstance(k, str) and isinstance(v, dict) for k, v in rows.items()):
        raise ValueError("the volumes left out of the weekly trim are not a list of volumes")
    return {"enabled": saved["enabled"], "weekday": saved["weekday"], "hour": saved["hour"], "left_out": rows}


def _trim_prepare(value):
    rows = value["left_out"]
    if rows:
        # A volume Longhorn does not have would sit in the list for ever.
        try:
            have = {v["metadata"]["name"] for v in LH.kget(f"{LH.API}/namespaces/{LH.LHNS}/volumes").get("items", [])}
        except Exception:
            raise ValueError("Longhorn's volumes could not be read. "
                             "The volumes left out of the weekly trim are matched to them.") from None
        rows = {name: row for name, row in rows.items() if name in have}
    return {**value, "left_out": rows}


def _trim_apply(value):
    TRIM.settings({k: value[k] for k in ("enabled", "weekday", "hour")})
    TRIM._update(lambda state: state.update(left_out=dict(value["left_out"])))


# ---------------------------------------------------------------- host console
def _console_export():
    # Only the one setting: each host's own record (its uid, what is installed)
    # belongs to the host and is made again by the next pass.
    setting = HOST_CONSOLE._read().get(HOST_CONSOLE.CLUSTER)
    return {"enabled": bool(setting["enabled"])} if isinstance(setting, dict) and "enabled" in setting else None


def _console_check(saved):
    if not isinstance(saved, dict) or not isinstance(saved.get("enabled"), bool):
        raise ValueError("the host console is on or off")
    return {"enabled": saved["enabled"]}


def _console_apply(value):
    HOST_CONSOLE.set_cluster(value["enabled"], "a configuration restore")


def _console_clear():
    # A restore that failed later puts a setting nobody had chosen back to unchosen:
    # the hosts' own records stay.
    with HOST_CONSOLE._lock:
        state = HOST_CONSOLE._read()
        if HOST_CONSOLE.CLUSTER in state:
            del state[HOST_CONSOLE.CLUSTER]
            SHARED.write_json(HOST_CONSOLE._path(), state, durable=True)


# ---------------------------------------------------------------- platform
def _policy_export():
    saved = SHARED.read_json(VALIDATED._settings_path(), {})
    name = next((name for name, pair in VALIDATED.POLICIES.items() if pair == saved), None)
    # Latest stable is Custom with its own strategy file (#1767): kept by its own name.
    return "latest" if name == "custom" and VALIDATED.strategy(saved) == "latest" else name


def _policy_check(saved):
    if saved not in VALIDATED.POLICIES and saved != "latest":
        raise ValueError("the platform version policy is validated, latest or custom")
    return saved


def _iso_export():
    kept = ISOS._settings()
    if "folders" not in kept and "keep_days" not in kept:
        return None
    return {"folders": ISOS.folders(), "keep_days": ISOS.keep_days()}


def _iso_check(saved):
    saved = saved if isinstance(saved, dict) else {}
    rows = saved.get("folders") or []
    if not isinstance(rows, list) or len(rows) > 20:
        raise ValueError("the ISO library reads at most 20 folders")
    folders = []
    for row in rows:
        # The shares are not checked here: they come back with Network shares.
        if not isinstance(row, dict) or not isinstance(row.get("share"), str) or not row["share"]:
            raise ValueError("an ISO folder names its share")
        folders.append({"share": row["share"], "path": ISOS._clean(row.get("path"))})
    days = saved.get("keep_days", ISOS.KEEP_DAYS)
    if isinstance(days, bool) or not isinstance(days, int) or not 0 <= days <= 365:
        raise ValueError("unused ISO copies are kept 0 (always) to 365 days")
    return {"folders": folders, "keep_days": days}


def _iso_apply(value):
    ISOS._save_settings(folders=value["folders"], keep_days=value["keep_days"])


# Harvester keeps the keys in its own setting; Longhorn in a Secret.
HARVESTER_KEYS = {"accessKeyId": "AWS_ACCESS_KEY_ID", "secretAccessKey": "AWS_SECRET_ACCESS_KEY",
                  "endpoint": "AWS_ENDPOINTS"}


def _encoded(text):
    return base64.b64encode(str(text).encode()).decode()


def _text(data):
    """The keys of Secret-style data as text, for the checks that read them."""
    return {key: base64.b64decode(value).decode("utf-8", "replace") for key, value in data.items()}


def _target_export():
    """The target, its poll interval and its credentials whole, as a
    Secret's data (base64, so a binary value such as a DER CA bundle comes
    back as it was): every key of its Secret (S3, CIFS, Azure Blob, a CA
    certificate), or the keys in Harvester's setting."""
    state = TARGET.backup_target_state()
    value = state["value"]
    if state["harvester"]:
        if not isinstance(value, dict) or not value.get("type"):
            return None
        poll = f"{int(value.get('refreshIntervalInSeconds') or 300)}s"
        if value["type"] == "nfs":
            return {"url": value.get("endpoint", ""), "poll": poll, "secret": "", "data": {}}
        data = {env: _encoded(value[key]) for key, env in HARVESTER_KEYS.items() if value.get(key)}
        data["VIRTUAL_HOSTED_STYLE"] = _encoded("true" if value.get("virtualHostedStyle") else "false")
        return {"url": f"s3://{value.get('bucketName', '')}@{value.get('bucketRegion', '')}/", "poll": poll,
                "secret": "", "data": data}
    if not value.get("backupTargetURL"):
        return None
    secret = value.get("credentialSecret") or ""
    data = (_secret_data(secret) or {}) if secret else {}
    return {"url": value["backupTargetURL"], "poll": value.get("pollInterval") or "5m", "secret": secret, "data": data}


def _target_check(saved, keys_needed=True):
    """keys_needed is False when putting back what was kept here: a target
    whose Secret was missing is put back as it was, without one."""
    saved = saved if isinstance(saved, dict) else {}
    url, poll = str(saved.get("url") or "").strip(), str(saved.get("poll") or "5m")
    secret = str(saved.get("secret") or "")
    data = saved.get("data") or {}
    if not url.startswith(TARGET.SCHEMES):
        raise ValueError("a backup target starts with s3://, nfs://, cifs:// or azblob://")
    if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
        raise ValueError("the backup target's credentials are not a list of keys")
    try:
        for value in data.values():
            base64.b64decode(value, validate=True)
    except ValueError:
        raise ValueError("the backup target's credentials are not stored as a Secret holds them") from None
    text = _text(data)
    if secret and not TARGET.RESTORE._valid_k8s_name(secret):
        raise ValueError("the backup target's Secret name is not one Kubernetes accepts")
    if keys_needed and url.startswith("s3://") and not (text.get("AWS_ACCESS_KEY_ID") and text.get("AWS_SECRET_ACCESS_KEY")):
        raise ValueError("an S3 target needs its access key and secret key")
    if TARGET.on_harvester() and keys_needed:
        TARGET.harvester_target_value(url, _harvester_keys(text), poll)    # its own shapes only
    return {"url": url, "poll": poll, "secret": secret, "data": dict(data)}


def _harvester_keys(text):
    keys = {"access_key": text.get("AWS_ACCESS_KEY_ID", ""), "secret_key": text.get("AWS_SECRET_ACCESS_KEY", "")}
    if text.get("AWS_ENDPOINTS"):
        keys["endpoint"] = text["AWS_ENDPOINTS"]
    return keys


# A webhook may echo the keys it was sent (Harvester's does): its answer is
# never shown, only this.
TARGET_REFUSED = "Homestead could not set the backup target. Check backup storage and try again."
_created = set()        # target Secrets this restore made, so putting back removes them
_written = {}           # the Secret this restore wrote, and what it held before ("name", "kept")


def _target_state(value, harvester):
    """The backup target setting value stands for, as Longhorn or Harvester keeps it."""
    if harvester:
        text = _text(value["data"])
        style = {"virtualHostedStyle": text.get("VIRTUAL_HOSTED_STYLE", "false").lower() == "true"}
        return {"harvester": True, "value": TARGET.harvester_target_value(
            value["url"], _harvester_keys(text), value["poll"], style)}
    secret = value["secret"] or (TARGET.TARGET_SECRET if value["data"] else "")
    return {"harvester": False, "value": {"backupTargetURL": value["url"], "credentialSecret": secret,
                                          "pollInterval": value["poll"]}}


def _replace_target(expected, replacement):
    try:
        return TARGET.replace_backup_target_state(expected, replacement)
    except Exception:
        raise ValueError(TARGET_REFUSED) from None


def _target_apply(value):
    """Write the credentials whole, then point the target at them, fenced:
    refused if the target changed between the read and the write, and then
    the Secret is put back as it was. A target already set as the backup
    has it still gets its Secret written when the Secret holds anything
    else (deleted, damaged or its keys changed): a restore repairs it."""
    _created.clear()
    _written.clear()
    current = TARGET.backup_target_state()
    replacement = _target_state(value, current["harvester"])
    name = "" if current["harvester"] or not value["data"] else replacement["value"]["credentialSecret"]
    kept = _secret_data(name) if name else None
    if name and kept != value["data"]:
        _write_secret(name, value["data"])
    elif current == replacement:
        return
    try:
        if _replace_target(current, replacement):
            if name and kept != value["data"]:
                _written.update(name=name, kept=kept)
            return
        error = ValueError("the backup target changed while it was being restored")
    except ValueError as refused:
        error = refused
    if name and kept != value["data"]:
        _undo_secret(name, kept, value["data"])
    raise error


def _target_put_back(before, applied):
    """Put back the target and the Secret the restore wrote as they were
    (an empty Secret stays empty, one the restore made is removed), only
    while both still hold what the restore wrote: a change made since is
    never written over."""
    current = TARGET.backup_target_state()
    if current != _target_state(applied, current["harvester"]):
        raise ValueError("the backup target changed after the restore wrote it, so it was left as it is")
    written, made = dict(_written), set(_created)
    name = written.get("name")
    if name and _secret_data(name) != applied["data"]:
        raise ValueError("the backup target's Secret changed after the restore wrote it, so it was left as it is")
    if before is None:
        _target_clear()
    else:
        _target_apply(_target_check(before, keys_needed=False))
    if name:
        if written["kept"] is None:
            if name in made:
                _delete_secret(name)
        elif _secret_data(name) != written["kept"]:
            _write_secret(name, written["kept"])
    _created.clear()
    _written.clear()


def _secret_data(name):
    """A Secret's data as kept now; None when there is none."""
    found = KUBE.get_optional(f"/api/v1/namespaces/{LH.LHNS}/secrets/{name}", read=LH.kget)
    return None if found is None else dict(found.get("data") or {})


def _undo_secret(name, kept, wrote):
    """Put the Secret back as it was, only while it holds what the restore
    wrote: keys an admin saved meanwhile stay."""
    try:
        if _secret_data(name) != wrote:
            return
        if kept is None:
            _delete_secret(name)
        else:
            _write_secret(name, kept)
    except Exception:
        pass        # the fence already refused; the restore says the part failed


def _delete_secret(name):
    try:
        LH.ksend("DELETE", f"/api/v1/namespaces/{LH.LHNS}/secrets/{name}")
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        error.close()
    _created.discard(name)


def _write_secret(name, data):
    """Write a Secret's data whole; a Secret this makes is counted as the
    restore's only once the create went through."""
    made = []

    def change(secret):
        made.clear()
        secret["data"] = dict(data)
        secret.pop("stringData", None)
        return secret

    def create():
        made.append(name)
        return {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
                "metadata": {"name": name, "namespace": LH.LHNS, "labels": {NAMES.key("managed"): "true"}},
                "data": dict(data)}
    try:
        LH._update(f"/api/v1/namespaces/{LH.LHNS}/secrets/{name}", change, create)
    except Exception:
        raise ValueError(TARGET_REFUSED) from None
    _created.update(made)


def _target_clear():
    current = TARGET.backup_target_state()
    replacement = ({"harvester": True, "value": {}} if current["harvester"] else
                   {"harvester": False, "value": {"backupTargetURL": "", "credentialSecret": "", "pollInterval": "5m"}})
    if not _replace_target(current, replacement):
        raise ValueError("the backup target changed while it was being put back")
