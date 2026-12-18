"""Alerts whose cause is a host Homestead is restarting: held, not raised.

A restart or shutdown job, an OS update or a cluster shutdown puts its host
in maintenance (homestead_history.JOB_REASONS, #535). While it lasts, the host's "not ready" alert
waits; what only follows from the host being away waits too: its Longhorn
disks not ready, scheduling blocked on it, a volume short of a copy that is
on it, a pod that may only run on hosts that include it. Such an alert is
held: not raised, not sent, listed on one line per host in the Alerts dialog.

A source says what would explain its alert with an "away" attribution
(on_host, copies, workload_away); the alert loop (homestead_alerts.observe)
asks hold() each look. When the cause cannot be shown from what was read,
a source gives no attribution, and the alert is raised as before.

Once the host's maintenance is over, a held alert gets RESTART_GRACE to clear
by itself; one still there then is raised, with the time it started. A
maintenance that ran out (its job's limit) raises them at once."""
import re

# How long a held alert may take to clear after its host's maintenance is over.
RESTART_GRACE = 15 * 60


def on_host(node):
    """Explained by node being away: its own disks, its own scheduling."""
    return {"hosts": [node], "need": 1}


def copies(hosts, whole, wanted):
    """A volume with a copy on each of hosts, a whole one on each of whole,
    asking for wanted: explained when the hosts away hold copies that, with
    the whole copies elsewhere, make up what it asks for. None when nothing
    is known about its copies."""
    hosts = sorted({h for h in hosts or () if h})
    wanted = int(wanted or 0)
    if not hosts or wanted <= 0:
        return None
    return {"hosts": hosts, "whole": sorted({h for h in whole or () if h}), "need": wanted}


def volume_away(volume):
    """copies() for a volume row as the Volumes reader gives it; None when its
    copies were not read."""
    rows = volume.get("copies")
    if not rows:
        return None
    return copies([c.get("node") for c in rows], [c.get("node") for c in rows if c.get("whole")],
                  volume.get("replicas"))


# What the scheduler may say about a host that cannot take a pod while one
# of its hosts is away: the others are not among its hosts, or are full,
# and the one away is cordoned or not ready. Any other reason is a cause of
# its own.
_AWAY_REASONS = re.compile(
    r"node\(s\) didn't match Pod's node affinity/selector"
    r"|node\(s\) had (?:untolerated )?taint \{node\.kubernetes\.io/(?:unreachable|unschedulable|not-ready)\b"
    r"|node\(s\) were unschedulable"
    r"|Insufficient (?:cpu|memory)$")
_COUNTED = re.compile(r"^\s*\d+/\d+ nodes are available: (.*)$")


def placement(pod_spec, message):
    """The rules that limit where a pod that cannot be placed may run, when
    the scheduler's message names only reasons a host being away explains;
    None when it may run anywhere, or names another reason."""
    selector = (pod_spec or {}).get("nodeSelector") or {}
    required = ((((pod_spec or {}).get("affinity") or {}).get("nodeAffinity") or {})
                .get("requiredDuringSchedulingIgnoredDuringExecution"))
    if not selector and not required:
        return None
    text = " ".join(str(message or "").split()).split(" preemption:")[0].rstrip(".")
    counted = _COUNTED.match(text)
    if not counted:
        return None
    reasons = [re.sub(r"^\d+ ", "", part) for part in re.split(r", (?=\d+ )", counted.group(1))]
    if not reasons or not all(_AWAY_REASONS.match(reason) for reason in reasons):
        return None
    rules = {"nodeSelector": selector}
    if required:
        rules["affinity"] = {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": required}}
    return rules


def workload_away(workload, nodes):
    """Explained by a host being away when every problem of the workload is a
    pod that cannot be placed, each limited to hosts that include it (the
    hosts every such pod may run on). None otherwise."""
    rules = workload.get("unplaced_rules") or []
    problems = workload.get("problems") or []
    if not rules or len(rules) != len(problems) or not all(rules):
        return None
    import homestead_place as PLACE    # here: alerts load this module, and placement need not load with them
    hosts = None
    for rule in rules:
        mine = {n.get("name") for n in nodes or () if n.get("name") and PLACE.may_run_on(
            rule, {"metadata": {"name": n["name"], "labels": n.get("labels") or {}}})}
        hosts = mine if hosts is None else hosts & mine
    # Rules that allow every host limit nothing: a host away does not explain it.
    if not hosts or hosts >= {n.get("name") for n in nodes or () if n.get("name")}:
        return None
    return {"hosts": sorted(hosts), "need": 1}


def explained(away, restarting):
    """The hosts in restarting that explain this attribution, or []."""
    if not away:
        return []
    here = set(away.get("hosts") or ()) & set(restarting)
    elsewhere = set(away.get("whole") or ()) - set(restarting)
    if here and len(here) + len(elsewhere) >= int(away.get("need") or 1):
        return sorted(here)
    return []


def view(history, now):
    """(hosts in maintenance a Homestead job opened, hosts whose maintenance
    just ran out), or None when the history cannot be read: then nothing is
    held. Maintenance a person declared, and Harvester's maintenance mode,
    hold nothing: their alerts are raised as before."""
    try:
        restarting, ran_out = history.job_maintenance_view(now)
    except Exception:
        return None
    return set(restarting), set(ran_out)


def _release(row):
    row.pop("restart_hold", None)
    row.pop("restart_grace", None)


def hold(row, now, look):
    """Whether an alert row not raised yet waits for its host. look() gives
    view()'s answer, read once per look and only when a row needs it. The
    row keeps the hosts it waits for (restart_hold) and, once they are back,
    when its grace began (restart_grace)."""
    away, before = row.get("away"), row.get("restart_hold")
    if not away and not before:
        return False
    seen = look()
    if seen is None:
        _release(row)
        return False
    restarting, ran_out = seen
    hosts = explained(away, restarting)
    if hosts:
        row["restart_hold"] = hosts
        row.pop("restart_grace", None)
        return True
    if not before:
        return False
    # Its cause changed, or the maintenance ran out: raised now.
    if ran_out & set(before) or not explained(away, before):
        _release(row)
        return False
    row.setdefault("restart_grace", now)
    if now - row["restart_grace"] < RESTART_GRACE:
        return True
    _release(row)
    return False


def expected(rows):
    """The held alerts by the host they wait for, for the Alerts dialog's
    "Expected while <host> restarts" line."""
    groups = {}
    for row in rows:
        if row.get("announced") or row.get("event") or row.get("missing") or not row.get("restart_hold"):
            continue
        groups.setdefault(" and ".join(row["restart_hold"]), []).append(
            {k: row.get(k) for k in ("key", "title", "body", "severity", "category", "href", "since")})
    return [{"host": host, "alerts": sorted(alerts, key=lambda a: a.get("since") or 0)}
            for host, alerts in sorted(groups.items())]
