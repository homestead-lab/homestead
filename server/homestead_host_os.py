"""Each k3s or RKE2 host's own operating system: what it runs, what it needs.

Harvester looks after its hosts' OS itself. On k3s and RKE2 the hosts are
ordinary Linux machines someone would otherwise SSH into to keep up to date,
so Homestead looks for them - through the same short-lived host helper as
disk set-up (homestead_hostrun) - and reports per host:

- the distribution and kernel, and how long since it booted;
- package updates waiting, and how many of them are security fixes, read
  from the package lists the host already keeps (Ubuntu refreshes them
  daily); "Check now" refreshes them first;
- whether it needs a restart to finish an update;
- systemd units that failed, whether its clock is synchronised, and how full
  its root filesystem is;
- its disks' partition tables - each partition's start, size, filesystem
  and mount - which the Disks card draws.

The leader reads each Ready host every six hours; alerts say what needs
someone (homestead_alerts). Installing updates is the host's own package
manager, started detached on the host (systemd-run) so a helper pod ending
cannot cut it off, and followed as a job. A kernel update then says the host
needs a restart, which Host actions does with its drain review.
"""
import os
import re
import secrets
import shlex
import threading
import time
import urllib.error

import homestead_disk_host_lock as HOST_LOCK
import homestead_host_reads as READS
import homestead_job_cadence as CADENCE
import homestead_operations as OPS
import homestead_kernel_hold as KERNEL_HOLD
import homestead_kernel_combination as KERNEL_COMBINATION
import homestead_os_package_policy as PACKAGE_POLICY
import homestead_validated as VALIDATED
import homestead_pod_exec as POD_EXEC
import homestead_shared as SHARED

kget = hostrun = platform = None
DATA_DIR = "/data"
EVERY = 6 * 3600
UNIT = "homestead-os-upgrade"
LOG = "/var/log/homestead-os-upgrade.log"
STATUS = "/var/lib/homestead/os-upgrade.status"
# An upgrade holds its host (homestead_hostrun.hold) from its start until it
# is seen to end, or this long if nobody follows it: past the two hours an
# upgrade is given, so no other change starts on the host meanwhile (#597).
UPGRADE_HOLD = 2 * 3600 + 600
_lock = SHARED.SharedLock("host-os")

# Read-only unless REFRESH is 1, which refreshes the package lists first -
# what apt's own daily timer does.
SCRIPT = r"""export LC_ALL=C
if [ -r /etc/os-release ]; then . /etc/os-release; fi
echo "OS ${PRETTY_NAME:-${ID:-Linux}}"
echo "OSID ${ID:-} ${VERSION_ID:-}"
echo "KERNEL $(uname -r)"
echo "ARCH $(uname -m)"
echo "UP $(cut -d. -f1 /proc/uptime)"
[ -f /var/run/reboot-required ] && echo "REBOOT $(tr '\n' ' ' < /var/run/reboot-required.pkgs 2>/dev/null | cut -c1-300)"
if [ -f /run/homestead-kernel-restart ] ||
   grep -Eq '^linux-(image|modules)-' /var/run/reboot-required.pkgs 2>/dev/null; then
  echo KERNEL_PENDING
  # Check the effective GRUB selection, including one-boot overrides. Only
  # report an explicit entry that is still in the generated menu.
  G=/boot/grub/grub.cfg
  if [ -r "$G" ] && ENVLIST=$(grub-editenv - list 2>/dev/null); then
    ENTRY=$(printf '%s\n' "$ENVLIST" | sed -n 's/^next_entry=//p')
    if [ -z "$ENTRY" ]; then
      ENTRY=$(sed -n 's/^[[:space:]]*set default="\(gnulinux-[^"]*\)".*/\1/p' "$G")
    fi
    if [ -n "$ENTRY" ] && [ "$(printf '%s\n' "$ENTRY" | wc -l)" -eq 1 ]; then
      ID=${ENTRY##*>}
      if grep -Fq "'$ID'" "$G"; then
        printf '%s\n' "$ID" | sed -nE 's/^gnulinux-([0-9]+\.[0-9]+\.[0-9]+-[0-9]+-[a-z0-9]+)-advanced-.+$/BOOT_KERNEL \1/p'
      fi
    fi
  fi
fi
[ -f /etc/apt/apt.conf.d/91-homestead-tested-kernel ] && echo KERNEL_FILTER
if command -v apt-get >/dev/null 2>&1; then
  echo "PKG apt"
  echo "KPKG $(dpkg-query -W -f='${db:Status-Status} ${Version}' "linux-image-$(uname -r)" 2>/dev/null | sed -n 's/^installed //p')"
  echo "KINST $(dpkg-query -W -f='${db:Status-Status} ${Package}=${Version}\n' 'linux-image-[0-9]*' 'linux-headers-[0-9]*' 'linux-modules-extra-[0-9]*' 2>/dev/null | awk '$1=="installed" {printf "%s ", $2}')"
  echo "HOLDS $(apt-mark showhold 2>/dev/null | tr '\n' ' ')"
  [ "$REFRESH" = 1 ] && DEBIAN_FRONTEND=noninteractive apt-get -qq -o DPkg::Lock::Timeout=60 update >/dev/null 2>&1 && echo "REFRESHED"
  echo "LISTS $(ls -t /var/lib/apt/lists/*_Packages 2>/dev/null | head -n 1 | xargs -r stat -c %Y 2>/dev/null)"
  apt-get -s -o Debug::NoLocking=1 upgrade --with-new-pkgs 2>/dev/null | awk '/^Inst /{s=($0 ~ /-security/) ? "security" : ""; print "UPD " $2 "|" s}' | head -n 800
elif command -v dnf >/dev/null 2>&1; then
  echo "PKG dnf"
  [ "$REFRESH" = 1 ] && dnf -q makecache >/dev/null 2>&1 && echo "REFRESHED"
  dnf -q -C updateinfo list --security 2>/dev/null | awk 'NF>=3 && $3 ~ /-[^-]+-[^-]+\.[^.]+$/ {a=$3; sub(/^.*\./,"",a); p=$3; sub(/-[^-]+-[^-]+$/,"",p); print "SEC " p "." a}' | head -n 800
  dnf -q -C check-update 2>/dev/null | awk 'NF==3 && $1 ~ /\./ {print "UPD " $1 "|"}' | head -n 800
  command -v needs-restarting >/dev/null 2>&1 && ! needs-restarting -r >/dev/null 2>&1 && echo "REBOOT"
elif command -v zypper >/dev/null 2>&1; then
  echo "PKG zypper"
  [ "$REFRESH" = 1 ] && zypper -q refresh >/dev/null 2>&1 && echo "REFRESHED"
  zypper --non-interactive --non-interactive-include-reboot-patches --no-refresh --xmlout patch --dry-run --category security 2>/dev/null |
    python3 -c 'import sys,xml.etree.ElementTree as ET
for group in ET.parse(sys.stdin).iter("install-summary"):
    for action in ("to-upgrade", "to-install"):
        for p in group.findall(action + "/solvable"):
            if p.get("type") == "package":
                print("SEC", p.get("name", ""))' 2>/dev/null | head -n 800
  zypper -q --no-refresh list-updates 2>/dev/null | awk -F'|' 'NR>2 && NF>3 {gsub(/ /, "", $3); print "UPD " $3 "|"}' | head -n 800
  zypper -q needs-rebooting >/dev/null 2>&1; [ $? = 102 ] && echo "REBOOT"
else echo "PKG none"; fi
systemctl --failed --no-legend --plain 2>/dev/null | awk 'NF {print "FAILED " $1}' | head -n 50
echo "NTP $(timedatectl show -p NTPSynchronized --value 2>/dev/null)"
df -Pk / 2>/dev/null | awk 'NR==2 {print "ROOT " $2 " " $3}'
[ -f "$STATUS" ] && echo "LAST $(cat "$STATUS" 2>/dev/null) $(stat -c %Y "$STATUS" 2>/dev/null)"
systemctl is-active --quiet __UNIT__ 2>/dev/null && echo "UPGRADING"
# Updates the host installs by itself, and whether Homestead holds them off.
if command -v unattended-upgrade >/dev/null 2>&1; then
  U=$(apt-config dump 2>/dev/null | awk -F'"' '/^APT::Periodic::Unattended-Upgrade /{v=$2} END{print v}')
  B=$(apt-config dump 2>/dev/null | awk -F'"' '/^Unattended-Upgrade::Automatic-Reboot /{v=$2} END{print v}')
  echo "AUTO unattended-upgrades ${U:-0} ${B:-false} $(systemctl is-enabled apt-daily-upgrade.timer 2>/dev/null || echo unknown)"
  if [ -f __HOLD__ ] && { [ "$U" != 0 ] || [ "$B" != false ]; }; then echo HOLD_UNCONFIRMED; fi
elif systemctl is-enabled --quiet dnf-automatic-install.timer 2>/dev/null || systemctl is-enabled --quiet dnf-automatic.timer 2>/dev/null; then
  echo "AUTO dnf-automatic 1 unknown enabled"
fi
[ -f __HOLD__ ] && echo "HELD"
lsblk -P -b -o NAME,PKNAME,TYPE,SIZE,FSTYPE,MOUNTPOINT,PTTYPE,PARTLABEL,LABEL,TRAN,VENDOR,MODEL 2>/dev/null | sed 's/^/BLK /'
for p in /sys/class/block/*/partition; do [ -e "$p" ] || continue; d=${p%/partition}; echo "START ${d##*/} $(cat "$d/start" 2>/dev/null)"; done
echo END
""".replace("$STATUS", STATUS).replace("__UNIT__", UNIT).replace("__HOLD__", "/etc/apt/apt.conf.d/99-homestead-hold")

# Ubuntu's automatic updates, held off: this file switches them off, and
# removing it gives the host back its own settings.
HOLD = "/etc/apt/apt.conf.d/99-homestead-hold"
HOLD_TEXT = ('// Homestead installs updates on this host itself (Nodes > OS updates), one host at a time.\n'
             '// Remove this file, or choose Ubuntu in those settings, to let unattended-upgrades run again.\n'
             'APT::Periodic::Unattended-Upgrade "0";\n'
             'Unattended-Upgrade::Automatic-Reboot "false";\n')

BLK = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


def updates_href(node, panel):
    """Open the relevant review with the host's OS details behind it."""
    return f"/nodes?node={node}&section=hostos&panel={panel}"


def bind(_kget, _hostrun, _platform, data_dir="/data"):
    global kget, hostrun, platform, DATA_DIR
    kget, hostrun, platform, DATA_DIR = _kget, _hostrun, _platform, data_dir


def applies(p=None):
    p = p if p is not None else (platform() or {})
    return not p.get("harvester") and p.get("distribution") in ("k3s", "rke2")


def _path():
    return os.path.join(DATA_DIR, "host-os.json")


def _load():
    return SHARED.read_json(_path(), {})


def _save(state):
    SHARED.write_json(_path(), state, indent=1, sort_keys=True)


def _unescape(value):
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), value)


def parse(out, now=None):
    """The script's lines, as facts."""
    facts = {"os": "", "id": "", "version": "", "kernel": "", "arch": "", "kernel_package_version": "",
             "kernels": [], "held": [], "sysctl": {},
             "uptime_s": None, "package_manager": "",
             "lists_at": None, "refreshed": False, "updates": [], "security": 0, "reboot": False, "reboot_for": "",
             "failed_units": [], "ntp": None, "root_total_gb": 0, "root_used_pct": 0, "upgrading": False,
             "last_upgrade": None, "disks": [], "complete": False,
             "auto": {"tool": "", "on": False, "reboots": False, "held": False}}
    blocks, starts, security_names, security_patches = [], {}, set(), 0
    for line in out.splitlines():
        key, _, value = line.partition(" ")
        value = value.strip()
        if key == "OS":
            facts["os"] = value
        elif key == "OSID":
            facts["id"], _, facts["version"] = value.partition(" ")
        elif key == "KERNEL":
            facts["kernel"] = value
        elif key == "ARCH":
            facts["arch"] = value
        elif key == "KPKG":
            facts["kernel_package_version"] = value
        elif key == "KERNEL_PENDING":
            facts.update(kernel_pending=True, reboot=True)
        elif key == "BOOT_KERNEL":
            facts["boot_kernel"] = value
        elif key == "KERNEL_FILTER":
            facts["kernel_filter"] = True
        elif key == "KINST":
            facts["kernels"] = value.split()
        elif key == "HOLDS":
            facts["held"] = value.split()
        elif key == "SYSCTL":
            name, _, setting = value.partition("=")
            if name and setting:
                facts["sysctl"][name] = setting
        elif key == "UP" and value.isdigit():
            facts["uptime_s"] = int(value)
        elif key == "REBOOT":
            facts["reboot"], facts["reboot_for"] = True, value
        elif key == "PKG":
            facts["package_manager"] = "" if value == "none" else value
        elif key == "REFRESHED":
            facts["refreshed"] = True
        elif key == "LISTS" and value.isdigit():
            facts["lists_at"] = int(value)
        elif key == "UPD":
            name, _, kind = value.partition("|")
            facts["updates"].append({"name": name, "security": kind == "security"})
        elif key == "SEC":
            security_names.add(value)
        elif key == "SECP":
            security_patches += 1
        elif key == "FAILED" and value:
            facts["failed_units"].append(value)
        elif key == "NTP":
            facts["ntp"] = {"yes": True, "no": False}.get(value)
        elif key == "ROOT":
            total, _, used = value.partition(" ")
            if total.isdigit() and used.isdigit() and int(total):
                facts["root_total_gb"] = round(int(total) / 1024 ** 2, 1)
                facts["root_used_pct"] = round(int(used) * 100 / int(total))
        elif key == "LAST":
            code, _, at = value.partition(" ")
            facts["last_upgrade"] = {"ok": code == "0", "code": code, "at": int(at) if at.isdigit() else None}
        elif key == "AUTO":
            parts = (value.split() + ["", "", "", ""])[:4]
            facts["auto"].update(tool=parts[0], on=parts[1] not in ("0", "") and parts[3] not in ("disabled", "masked"),
                                 reboots=parts[2].lower() == "true")
        elif key == "HELD":
            facts["auto"]["held"] = True
        elif key == "HOLD_UNCONFIRMED":
            facts["auto"]["unconfirmed"] = True
        elif key == "UPGRADING":
            facts["upgrading"] = True
        elif key == "BLK":
            blocks.append({k: _unescape(v) for k, v in BLK.findall(value)})
        elif key == "START":
            name, _, sector = value.partition(" ")
            if sector.isdigit():
                starts[name] = int(sector)
        elif key == "END":
            facts["complete"] = True
    for row in facts["updates"]:
        # dnf names a package with its architecture; its advisory list does too.
        row["security"] = row["security"] or row["name"] in security_names
    facts["security"] = sum(1 for row in facts["updates"] if row["security"]) or security_patches
    facts["disks"] = layout(blocks, starts)
    return facts


def layout(blocks, starts):
    """Each whole disk and its partitions, in the order they sit on it."""
    disks = {}
    for row in blocks:
        if (row.get("TRAN", "").lower() == "iscsi" or row.get("VENDOR", "").strip().upper() in ("IET", "LIO-ORG")
                or "VIRTUAL-DISK" in row.get("MODEL", "").upper()):
            continue  # workload volume attachments, not local host disks
        if row.get("TYPE") == "disk" and not row.get("NAME", "").startswith(("loop", "zram", "ram")):
            disks[row["NAME"]] = {"name": row["NAME"], "size": int(row.get("SIZE") or 0), "table": row.get("PTTYPE", ""),
                                  "fstype": row.get("FSTYPE", ""), "mount": row.get("MOUNTPOINT", ""), "partitions": []}
    for row in blocks:
        disk = disks.get(row.get("PKNAME", ""))
        if row.get("TYPE") != "part" or disk is None:
            continue
        # What sits on the partition - an LVM volume, say - is where its mount is.
        children = [c for c in blocks if c.get("PKNAME") == row["NAME"]]
        mounts = [row.get("MOUNTPOINT", "")] + [c.get("MOUNTPOINT", "") for c in children]
        disk["partitions"].append({
            "name": row["NAME"], "start": starts.get(row["NAME"], 0) * 512, "size": int(row.get("SIZE") or 0),
            "fstype": row.get("FSTYPE", ""), "label": row.get("PARTLABEL") or row.get("LABEL", ""),
            "mounts": [m for m in mounts if m][:4],
            "holds": sorted({c.get("TYPE", "") for c in children if c.get("TYPE")}),
        })
    for disk in disks.values():
        disk["partitions"].sort(key=lambda p: p["start"])
        used = sum(p["size"] for p in disk["partitions"])
        disk["free"] = max(0, disk["size"] - used) if disk["partitions"] else 0
    return sorted(disks.values(), key=lambda d: d["name"])


def read(node, refresh=False, now=None):
    """Look at node's OS now and keep what was seen."""
    import homestead_live_combination as COMBINATION
    observed = COMBINATION.sysctl_script(VALIDATED.combination_catalog())
    out, err = hostrun.run(node, f"REFRESH={1 if refresh else 0}\n" + observed + SCRIPT, timeout=240 if refresh else 90)
    facts = parse(out)
    if not facts["complete"]:
        # The facts are one per line, so the last one says how far it got.
        last = next((line.split(" ", 1)[0] for line in reversed(out.splitlines()) if line.strip()), "")
        said = f"could not read {node}'s operating system: the check stopped part-way" + (f", after {last}" if last else "")
        if (err or "").strip():
            raise OPS.HostOutput(said, err.strip()[-160:])
        raise ValueError(said + ". The host's kernel log (dmesg) says whether it ran out of memory")
    facts["at"] = int(now or time.time())
    # The boot this read saw: a later restart makes its "restart needed" old
    # news. And whether it runs VMs (KubeVirt labels the hosts it schedules
    # VMs on), for a version that breaks only VMs (homestead_validated.unused):
    # unread, it is None, which counts as running them.
    try:
        item = kget(f"/api/v1/nodes/{node}") or {}
        facts["boot_id"] = ((item.get("status") or {}).get("nodeInfo") or {}).get("bootID", "")
        facts["runs_vms"] = ((item.get("metadata") or {}).get("labels") or {}).get("kubevirt.io/schedulable") == "true"
    except Exception:
        facts["boot_id"], facts["runs_vms"] = "", None
    with _lock:
        state = _load()
        state[node] = facts
        _save(state)
    return PACKAGE_POLICY.inventory(facts, validated=VALIDATED.settings()["host"] == "validated")


def facts_by_host():
    """Every host's last read facts, for what acts on them (homestead_kernel_hold).
    Empty when the record cannot be read: nothing is done from it."""
    try:
        return _load()
    except SHARED.Unreadable:
        return {}


def stored(node):
    """What was last read of node's OS, without looking again."""
    return PACKAGE_POLICY.inventory(_load().get(node), validated=VALIDATED.settings()["host"] == "validated")


def summary(facts):
    """The one line and tone a host's OS gets in a list."""
    if not facts:
        return {"tone": "", "text": "not read yet"}
    if facts.get("upgrading"):
        return {"tone": "info", "text": "installing updates"}
    words, tone = [], "ok"
    if facts.get("security"):
        words.append(f"{facts['security']} security update{'s' if facts['security'] != 1 else ''}")
        tone = "warn"
    elif facts.get("updates"):
        words.append(f"{len(facts['updates'])} update{'s' if len(facts['updates']) != 1 else ''}")
        tone = "info"
    if facts.get("reboot"):
        words.append("restart needed")
        tone = "warn"
    if facts.get("failed_units"):
        words.append(f"{len(facts['failed_units'])} failed service{'s' if len(facts['failed_units']) != 1 else ''}")
        tone = "warn"
    if facts.get("root_used_pct", 0) >= 90:
        words.append(f"root {facts['root_used_pct']}% full")
        tone = "bad"
    return {"tone": tone, "text": ", ".join(words) or "up to date"}


def _boots():
    """Each node's current boot ID, as Kubernetes reports it."""
    try:
        return {item["metadata"]["name"]: ((item.get("status") or {}).get("nodeInfo") or {}).get("bootID", "")
                for item in (kget("/api/v1/nodes") or {}).get("items", [])}
    except Exception:
        return {}


def current(facts, boot_id):
    """facts, minus a restart the host has had since they were read: a
    manual restart otherwise left "restart needed" until the next read,
    up to six hours later. The next round reads the host again."""
    if facts and facts.get("reboot") and boot_id and facts.get("boot_id") and boot_id != facts["boot_id"]:
        return {**facts, "reboot": False, "reboot_for": "", "restarted_since_read": True}
    return facts


def report(node=None):
    """What is known of each host, or of one, with how old it is."""
    p = platform() or {}
    state, boots = _load(), _boots()
    rows = {}
    offers = KERNEL_COMBINATION.updates([node] if node else list(state))
    validated = VALIDATED.settings()["host"] == "validated"
    for name, facts in state.items():
        if node is None or name == node:
            facts = current(facts, boots.get(name, ""))
            offer = PACKAGE_POLICY.kernel_observation(facts, offers.get(name, {}))
            facts = PACKAGE_POLICY.inventory(facts, validated=validated, offer=offer)
            status = VALIDATED.kernel_status(facts)
            rows[name] = {**facts, "summary": summary(facts), "kernel_status": status,
                          "kernel_update": offer, "kernel_fallback": KERNEL_HOLD.fallback(facts, offer),
                          "custom_kernel_fallback": KERNEL_HOLD.custom_fallback(facts) if status.get("status") == "bad" else ""}
    return {"applies": applies(p), "hosts": rows, "every_s": EVERY, "checking": checking()}


# Every Ready host read again now, a few at a time, refreshing its package
# lists first (#371): what a host has had installed by hand shows without
# waiting up to EVERY for the next round. This replica's own, in a thread -
# each read can take minutes.
_CHECK = {"running": False, "hosts": [], "done": [], "failed": {}, "at": 0}
_check_lock = threading.Lock()


def checking():
    with _check_lock:
        return checking_locked()


def _ready_hosts():
    return [item["metadata"]["name"] for item in (kget("/api/v1/nodes") or {}).get("items", [])
            if any(c.get("type") == "Ready" and c.get("status") == "True"
                   for c in (item.get("status") or {}).get("conditions") or [])]


def check_all(reader=None, wait=False):
    """Start reading every Ready host again; returns what is being checked.
    One check at a time: a second request joins the one under way."""
    reader = reader or (lambda name: read(name, refresh=True))
    with _check_lock:
        if _CHECK["running"]:
            return checking_locked()
        hosts = sorted(_ready_hosts())
        # Someone asked: a host backing off after failed reads is tried
        # again from now on (#976), whatever this check finds.
        for name in hosts:
            READS.worked(_FAILED, name)
        _CHECK.update(running=bool(hosts), hosts=hosts, done=[], failed={}, at=time.time())
        started = checking_locked()

    def one(name):
        try:
            reader(name)
        except Exception as error:
            with _check_lock:
                _CHECK["failed"][name] = getattr(error, "whole", str(error))[:160]   # as before, with what the host said
        with _check_lock:
            _CHECK["done"].append(name)

    def run():
        # A few hosts at a time (#976): each read can take minutes.
        try:
            READS.each(hosts, one)
        finally:
            with _check_lock:
                _CHECK["running"] = False

    if hosts:
        thread = threading.Thread(target=run, name="host-os-check", daemon=True)
        thread.start()
        if wait:
            thread.join()
    return started


def checking_locked():
    return {**_CHECK, "hosts": list(_CHECK["hosts"]), "done": list(_CHECK["done"]), "failed": dict(_CHECK["failed"])}


# Hosts whose scheduled read failed, {node: {"count", "at"}}: after
# READS.TRIES in a row one is read at the EVERY cadence, not every round (#976).
_FAILED = {}


def tick(now=None):
    """Each Ready host whose facts are older than EVERY, read again, a few
    at a time. Returns the hosts read; one that cannot be read waits for the
    next round, and after a few failures for EVERY."""
    if not applies():
        return []
    now = now or time.time()
    try:
        state = _load()
    except SHARED.Unreadable as error:
        # Nothing done from a record that cannot be read, nor saved over it.
        print(f"host OS: {error}", flush=True)
        return []
    due = []
    for item in (kget("/api/v1/nodes") or {}).get("items", []):
        name = item["metadata"]["name"]
        ready = any(c.get("type") == "Ready" and c.get("status") == "True"
                    for c in (item.get("status") or {}).get("conditions") or [])
        known = state.get(name) or {}
        boot = ((item.get("status") or {}).get("nodeInfo") or {}).get("bootID", "")
        restarted = bool(boot and known.get("boot_id") and boot != known["boot_id"])
        if not ready or (now - known.get("at", 0) < EVERY and not restarted):
            continue
        if restarted or READS.due(_FAILED, name, now, EVERY):
            due.append(name)
    read_now = []
    for name, _, error in READS.each(due, lambda name: read(name, now=now)):
        if error is None:
            READS.worked(_FAILED, name)
            read_now.append(name)
        else:
            READS.failed(_FAILED, name, now)
            print(f"host OS: {name}: {getattr(error, 'whole', str(error))[:160]}", flush=True)   # the server log keeps what the host said
    return read_now


def set_hold(node, hold):
    """Hold Ubuntu's automatic updates off on node, or let them go again."""
    if hold:
        script = f"mkdir -p /etc/apt/apt.conf.d && printf '%s' '{HOLD_TEXT}' > {HOLD} && echo DONE"
    else:
        script = f"rm -f {HOLD} && echo DONE"
    out, err = hostrun.run(node, script, timeout=45, change=f"{'Hold' if hold else 'Release'} automatic updates on {node}")
    if "DONE" not in out:
        raise ValueError(f"could not {'hold' if hold else 'release'} {node}'s automatic updates: {(err or out)[-160:]}")
    with _lock:
        state = _load()
        if node in state:
            auto = state[node].setdefault("auto", {})
            auto["held"] = bool(hold)
            _save(state)


def _title(node, facts):
    count = len(facts.get("updates") or [])
    return f"Install {count or 'the'} update{'s' if count != 1 else ''} on {node}"


def upgrade_begin(node, facts=None, ref=None):
    """Start installing every waiting update on node, detached on the host.
    The host stays held for the upgrade; ref keeps the hold, which
    upgrade_done lets go of."""
    facts = facts or read(node)
    # A request waits at most 10 s for a platform change; work Homestead retries by
    # itself (an OS update run's step, ref["retried"]) waits for it (homestead_shared).
    with VALIDATED.POLICY_LOCK.waiting() if (ref or {}).get("retried") else VALIDATED.POLICY_LOCK:
        return _launch_upgrade(node, facts, ref)


def security_supported(name):
    probe = (". /etc/os-release && case \"$ID\" in ubuntu|debian) "
             "command -v apt-get >/dev/null && /usr/bin/python3 -c 'import apt, apt_pkg; print(1)' ;; esac")
    out, _ = hostrun.run(name, probe, timeout=15)
    return out.strip() == "1"


def start_security(name, facts, node, rollout):
    import homestead_automatic_updates as AUTO
    import homestead_os_rollout as OS
    with VALIDATED.POLICY_LOCK.waiting():
        VALIDATED.require_idle_platform(OPS.stored(), OPS.TERMINAL)
        current = OS._load().get("rollout") or {}
        if current.get("stop") or current.get("id") != rollout["id"] or current.get("phase") != "starting-security":
            raise ValueError("The security update changed. Review the waiting packages again.")
        packages = AUTO.security_packages(name, facts)
        command = PACKAGE_POLICY.security_command(packages)
        if "reviewed_security" in rollout:
            if (current.get("reviewed_security") != rollout["reviewed_security"] or current.get("restart") != "never"
                    or sorted(packages) != rollout["reviewed_security"].get(name)):
                raise ValueError("Review the security packages again before installing.")
        else:
            AUTO.require_window("security", rollout["automatic"])
        return _launch_command(name, "apt", command, f"Install security updates on {name}", node)


def _launch_upgrade(node, facts, ref):
    manager = facts.get("package_manager")
    if manager not in PACKAGE_POLICY.UPGRADE:
        raise ValueError(f"{node} has no package manager Homestead knows (apt, dnf or zypper)")
    if facts.get("upgrading"):
        raise ValueError(f"{node} is installing updates already")
    policy = VALIDATED.settings()["host"]
    if ref and ref.get("reviewed_policy", policy) != policy:
        raise ValueError("The update policy changed since review. Review the host update again.")
    validated = policy == "validated"
    command = PACKAGE_POLICY.upgrade_command(manager, validated=validated)
    offer = KERNEL_COMBINATION.updates([node], live=True).get(node, {}) if validated and KERNEL_HOLD.applies(facts) else {}
    if ref is not None and "reviewed_kernel" in ref and ref["reviewed_kernel"] != KERNEL_COMBINATION.reviewed_ids(offer):
        raise ValueError("The tested kernel upgrade changed since review. Review this host again.")
    if offer.get("kernel"):
        VALIDATED.require_idle_platform(OPS.stored(), OPS.TERMINAL)
        command += " && " + KERNEL_HOLD.install_command(facts, offer)
        if ref is not None:
            ref["staged_kernel"] = offer
    return _launch_command(node, manager, command, _title(node, facts), ref)


def stage_move_kernel(node, facts, rollout):
    """Only the durable rollout can request an exact kernel. Do not run an ordinary OS upgrade."""
    import homestead_move_kernel as MOVE
    with VALIDATED.POLICY_LOCK.waiting():    # the run's own install: it waits, a person's request is bounded
        offer = MOVE.authorize(rollout, node)
        command = KERNEL_HOLD.install_command(facts, offer, once=rollout["kernel_policy"] == "any")
        if not command or facts.get("upgrading") or facts.get("kernel_pending"):
            raise ValueError(f"Cannot stage the reviewed kernel on {node}. Check host updates.")
        ref = rollout["node"]
        ref["staged_kernel"] = offer
        return _launch_command(node, "apt", command, f"Install kernel {offer['kernel']} on {node}", ref)


def _launch_command(node, manager, command, what, ref):
    # This launch's own id goes into the result, so a result left by an
    # earlier install is never read as this one's (upgrade_state(run=)).
    run = secrets.token_hex(6)
    unit = 'trap \'rm -f -- "$0"\' EXIT\n' + f"( {command} ) > {LOG} 2>&1; echo {run} $? > {STATUS}"
    # systemd expands dollar signs in ExecStart arguments. Pass only a private
    # script path, so the host shell receives the exact package policy reviewed.
    script = (f"umask 077 && mkdir -p {os.path.dirname(STATUS)} && rm -f {STATUS} && "
              f"job=$(mktemp {STATUS}.{run}.XXXXXX) && "
              f"printf '%s\\n' {shlex.quote(unit)} > \"$job\" && "
              f"if systemd-run --unit={UNIT} --collect --quiet sh \"$job\"; then echo STARTED; else rm -f \"$job\"; fi")
    lease = hostrun.hold(node, what, seconds=UPGRADE_HOLD)
    try:
        out, err = hostrun.run(node, script, timeout=60, change=what, holder=lease)
    except POD_EXEC.ExecTimeout as error:
        if ref is None:
            hostrun.let_go(node, lease)
            raise
        # The launch may have started the install, detached: keep the host
        # held and follow it; its result, or the two-hour limit, ends it.
        ref.update(lease=lease, run=run, unconfirmed=error.timeout or 60)
        return manager
    except Exception:
        hostrun.let_go(node, lease)
        raise
    if "STARTED" not in out:
        hostrun.let_go(node, lease)
        raise OPS.HostOutput(f"The updates on {node} did not start, because the host did not confirm the launch", (err or out)[-200:])
    if ref is not None:
        ref.update(lease=lease, run=run)
    return manager


def upgrade_done(node, ref):
    """Let go of the host an upgrade held (upgrade_begin)."""
    if ref.get("lease"):
        hostrun.let_go(node, ref.pop("lease"))


def upgrade_state(node, run=None):
    """{running, code, last}: whether node is still installing, and how it ended.
    With run, only a result written by that launch counts: one with another
    id, or none (an older Homestead's), is not this launch's, so it is still
    running as far as Homestead can tell."""
    out, _ = hostrun.run(node, f"systemctl is-active --quiet {UNIT} && echo RUNNING; "
                               f"[ -f {STATUS} ] && echo \"CODE $(cat {STATUS})\"; tail -n 1 {LOG} 2>/dev/null | cut -c1-160",
                         timeout=45)
    lines = out.splitlines()
    written = next((line[5:].split() for line in lines if line.startswith("CODE ")), None)
    code = None
    if written:
        launch, code = (written[0], written[-1]) if len(written) > 1 else (None, written[0])
        if run is not None and launch != run:
            code = None
    last = next((line for line in reversed(lines) if line != "RUNNING" and not line.startswith("CODE ")), "")
    # No exit code written yet is still running, whatever systemd says: the
    # unit writes it as its last act.
    return {"running": code is None, "code": code, "last": last, "active": "RUNNING" in lines}


def upgrade_start(node, ops, reviewed_kernel=None):
    """Install every waiting update on node, detached on the host, as a job."""
    facts = read(node)
    held = {"reviewed_kernel": reviewed_kernel, "reviewed_policy": "validated"} if reviewed_kernel is not None else {}
    try:
        manager = upgrade_begin(node, facts, held)
    except OPS.HostOutput as error:
        raise ValueError(error.whole) from None   # the answer to the person who asked keeps what the host said
    ref = {"node": node, "since": time.time(), "manager": manager, **held}
    return ops.start("host-os", _title(node, facts), {"kind": "Node", "name": node}, "/nodes", ref,
                     _unconfirmed(ref) if ref.get("unconfirmed") else f"{manager} is installing updates on {node}")


def _unconfirmed(ref):
    node, manager = ref["node"], ref.get("manager") or "the package manager"
    return (f"Installing updates on {node} needs attention: the launch did not finish within {ref['unconfirmed']:g} "
            f"seconds, so Homestead cannot tell whether {manager} started. {node} stays held while Homestead looks for "
            f"its result. If there is none within two hours, the job fails and releases it. Check {LOG} on {node}, or cancel this "
            f"job to release {node}.")


def status(item, now=None):
    """The upgrade job's state, from the host: (status, progress, message).
    The host is let go of when the job ends."""
    try:
        result = _step(item, now)
    except urllib.error.HTTPError as error:
        if error.code == 404:    # the job fails on it (homestead_operations)
            upgrade_done(item["ref"]["node"], item["ref"])
        raise
    if result[0] in ("succeeded", "failed"):
        upgrade_done(item["ref"]["node"], item["ref"])
    return result


def _step(item, now=None):
    ref, now = item["ref"], now or time.time()
    node = ref["node"]
    if now - ref.get("since", now) < 20:
        return "running", 10, f"Installing updates on {node}"
    # Past the 2 h limit, look again before calling it failed (never on an old answer).
    # A launch that timed out is read only by its own id (upgrade_state).
    mine = {"run": ref.get("run", "")} if ref.get("unconfirmed") else {}
    now_state = CADENCE.look(item, "host-os", lambda: (upgrade_state(node, **mine),), now=now,
                             force=now - ref.get("since", now) > 7200)[0]
    code = now_state["code"]
    if code is None:
        if now - ref.get("since", now) > 7200:
            return "failed", 100, f"No result from {node}'s update after two hours. See {LOG} there."
        if ref.get("unconfirmed") and not now_state.get("active"):
            return "running", 50, _unconfirmed(ref)
        if now_state["last"]:
            OPS.note_output(item, [now_state["last"]])
            return "running", 50, f"Installing updates on {node}. Its latest output is in the job's Log."
        return "running", 50, f"Installing updates on {node}"
    try:
        facts = read(node)
    except Exception:
        facts = {}
    if code != "0":
        return "failed", 100, f"The package manager on {node} stopped with code {code}. Its output is in {LOG} there."
    return "succeeded", 100, (f"{node} is up to date. It needs a restart to finish, from Host actions."
                              if facts.get("reboot") else f"{node} is up to date")


def alert_facts(state=None):
    """What needs someone, per host, as alert conditions."""
    if state is None:
        boots = _boots()
        state = {node: current(facts, boots.get(node, "")) for node, facts in _load().items()}
    facts = []
    validated = VALIDATED.settings()["host"] == "validated"
    for node, host in state.items():
        host = PACKAGE_POLICY.inventory(host, validated=validated)
        if host.get("security"):
            facts.append({"key": f"hostos:{node}:security", "category": "updates", "severity": "degraded",
                          "title": f"{node} has {host['security']} security update{'s' if host['security'] != 1 else ''}",
                          "resolved": f"No security updates reported on {node}",
                          "body": "Review this host’s security fixes separately from cluster upgrades. Check whether a restart is needed.",
                          "href": updates_href(node, "package-updates"),
                          "signals": {"security_updates": host["security"]}})
        auto = host.get("auto") or {}
        if auto.get("on") and auto.get("reboots") and not auto.get("held"):
            facts.append({"key": f"hostos:{node}:autoreboot", "category": "updates", "severity": "info",
                          "title": f"{node} restarts itself for updates",
                          "resolved": f"{node} no longer restarts itself for updates",
                          "body": ("unattended-upgrades has Automatic-Reboot on, so it restarts without a drain. "
                                   "Review how host updates and restarts are scheduled across the cluster."),
                          "href": updates_href(node, "update-policy")})
        if host.get("reboot"):
            facts.append({"key": f"hostos:{node}:reboot", "category": "updates", "severity": "info",
                          "title": f"{node} needs a restart to finish an update", "resolved": f"Restart requirement cleared on {node}",
                          "body": host.get("reboot_for") or "Review the restart checks for this host.",
                          "href": updates_href(node, "restart")})
        if host.get("failed_units"):
            facts.append({"key": f"hostos:{node}:failed", "category": "degraded", "severity": "degraded",
                          "title": f"{node}: {', '.join(host['failed_units'][:3])} failed",
                          "resolved": f"No failed services reported on {node}", "body": "Review failed services on the host.", "signals": {unit: 1 for unit in host["failed_units"]},
                          "href": f"/nodes?node={node}&section=hostos"})
        bad_kernel = VALIDATED.kernel_alert(node, host, f"/nodes?node={node}&section=hostos")
        if bad_kernel:
            facts.append(bad_kernel)
        if host.get("root_used_pct", 0) >= 90:
            facts.append({"key": f"hostos:{node}:root", "category": "degraded", "severity": "degraded",
                          "title": f"{node}'s root filesystem is {host['root_used_pct']}% full",
                          "resolved": f"Root filesystem usage is below 90% on {node}", "href": f"/nodes?node={node}&section=hostos",
                          "signals": {"used_percent_band": int(host["root_used_pct"] // 5)}})
    return facts


def _host(body):
    node = str(body.get("node") or "")
    if not node:
        raise ValueError("which host?")
    return node


def check_now(body):
    """One host's OS read again now, for its card."""
    name = _host(body)
    read(name, refresh=True)
    return {"ok": True, "facts": report(name)["hosts"][name]}


def upgrade_now(body):
    node = _host(body)
    reviewed = body.get("reviewed_kernel")
    if reviewed is None and VALIDATED.settings()["host"] == "validated":
        reviewed = {}
    # Held from before the install is launched until its job is saved: refused
    # after the launch, the install would run with no job following it.
    with HOST_LOCK.held(node, "The start of an OS update"):
        operation = upgrade_start(node, OPS, reviewed)
    return {"ok": True, "operation": operation,
            "detail": f"Installing updates on {node}. Follow it under Jobs."}


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("POST", "/api/node/os/check"): ("admin", lambda request: check_now(request.body)),
    ("POST", "/api/node/os/upgrade"): ("admin", lambda request: upgrade_now(request.body)),
    ("GET", "/api/node/os"): ("viewer", lambda request: report((request.query.get("name") or [""])[0] or None)),
    # Every Ready host read again now (#371); the card follows it.
    ("POST", "/api/os-updates/check"): ("admin", lambda request: {"ok": True, "checking": check_all()}),
}


def cancel_plan(item):
    """Stopping tracking an upgrade lets go of the host at once. apt or dnf
    carries on there, and its own lock still stops a second install; holding
    the host for up to two hours more, with nothing on the page saying why,
    would block every other change there for no one to see (#597)."""
    node = item["ref"]["node"]
    if item["ref"].get("unconfirmed"):
        return {"mode": "forget", "needs": "admin",
                "keeps": [f"Homestead cannot tell whether the updates started on {node}. Check {LOG} there first.",
                          f"Other changes on {node} no longer wait. Start one there only once it is certain that no install is running."]}
    return {"mode": "forget", "needs": "admin",
            "keeps": [f"The updates keep installing on {node}. Homestead only stops following them.",
                      f"Other changes on {node} no longer wait for them: start one there only once the install has ended"]}


def cancel_run(item, options):
    upgrade_done(item["ref"]["node"], item["ref"])
    return f"Stopped following the updates on {item['ref']['node']}. They continue there."




def register(ops):
    """The job store's entry for a host's OS update (#622)."""
    ops.RESOLVERS["host-os"] = status
    ops.CANCELLERS["host-os"] = (cancel_plan, cancel_run)
