"""Bonds on a k3s or RKE2 host: two or more NICs that carry its network as
one, so a cable, port or NIC can fail without the host going quiet.

On Harvester the network controller makes bonds (homestead_uplinks). On k3s
and RKE2 the host's own netplan does, so Homestead edits netplan - the way the
host bridge does (homestead_host_bridge), with the same care, one host at a
time:

1. look (read-only): the interface the default route leaves by and what it
   stands on - a plain NIC, a bridge over one NIC, or a bond already - every
   NIC with its link, and netplan's files. Only netplan rendering through
   systemd-networkd (Ubuntu Server's way) is changed;
2. review: what the change writes, and what is refused before anything is
   sent - a NIC in use elsewhere, one without link, the last member with link
   taken out, 802.3ad without the switch confirmed, another host mid-change,
   the other servers not all Ready;
3. change: netplan's files are copied aside and the new ones written; they
   must pass `netplan generate`. A rollback is armed, as a systemd timer on
   the host (put the copies back, apply), before the new files are applied,
   detached, a few seconds later. Any failure before that puts the copies
   back at once;
4. check, from Homestead: the address on the interface that carries it, the
   default route by it, the gateway answering, every member in the bond with
   link, and for 802.3ad the switch answering LACP. Only then is the rollback
   disarmed. A check that fails puts the old network back at once; a host
   that never answers puts itself back when its timer runs out.

The bond takes the MAC address of the NIC that carried the host, and asks
DHCP as that MAC, so the router hands out the same address. When the
interface the host's address is on changes name (a NIC becomes bond0),
kube-vip's pod there restarts, and on a cluster of several hosts k3s or RKE2
restarts so flannel follows - as after a bridge conversion. Under a bridge,
or changing a bond, the name does not change and nothing restarts.
"""
import contextlib
import datetime
import hashlib
import json
import re
import secrets
import threading
import time
import urllib.error

import homestead_host_network_job as NETWORK_JOB
import homestead_hostrun as HOSTRUN
import homestead_kube as KUBE
import homestead_names as NAMES
import homestead_nic_riders as RIDERS
import homestead_operations as OPS
import homestead_pod_exec as POD_EXEC
import homestead_routes as ROUTER

hostrun = kget = ksend = None
platform = lambda force=False: {}
BOND = "bond0"
ROLLBACK_SECONDS = 240
LACP_WAIT = 60
# How long the host has to be Ready again after k3s or RKE2 restarts on the
# new interface. A host the new network cut off from the cluster never is, so
# the job fails then, naming the host, instead of running (and holding every
# other host's network change back) for ever.
RESTART_SECONDS = 600
# How long a change holds its host (homestead_hostrun.hold) if its job never
# ends: past the rollback, the LACP wait and a k3s restart. The job lets go
# when it ends (#597).
HOLD_SECONDS = ROLLBACK_SECONDS + LACP_WAIT + RESTART_SECONDS
BACKUP_ROOT = "/var/lib/homestead"
KIND = "host-bond"
UNIT = "homestead-bond-rollback"
LACP_UNIT = "homestead-bond-lacp"
# Left by the host when it put its network back because the switch did not
# answer LACP: an 802.3ad bond with no partner can carry nothing, so Homestead
# may not reach the host to see it - the host checks for itself.
LACP_FAILED = "/run/homestead-bond-lacp-failed"
# Left by the rollback when it runs: after a confirm whose answer was lost,
# the check tells a host that kept the change from one that put it back.
ROLLED_BACK = "/run/homestead-bond-rolled-back"
NAME = re.compile(r"[A-Za-z0-9_.:-]{1,15}")
MODES = ("active-backup", "802.3ad", "balance-alb", "balance-tlb")

INSPECT_SCRIPT = r"""IF=$(ip -4 route show default | awk '{for(i=1;i<=NF;i++) if($i=="dev"){print $(i+1); exit}}')
command -v netplan >/dev/null && N=1 || N=0
systemctl is-active -q systemd-networkd && W=1 || W=0
systemctl is-active -q NetworkManager && M=1 || M=0
command -v systemd-run >/dev/null && R=1 || R=0
A=0; for u in homestead-bond-rollback homestead-bridge-rollback; do systemctl is-active -q $u.timer && A=1; done
S=""; for s in k3s k3s-agent rke2-server rke2-agent; do systemctl is-active -q $s && S="$S $s"; done
grep -qs '^flannel-iface:' /etc/rancher/k3s/config.yaml /etc/rancher/rke2/config.yaml && F=1 || F=0
GW=$(ip -4 route show default | awk '{print $3; exit}')
python3 - "$IF" "$N" "$W" "$M" "$R" "$A" "$S" "$F" "$GW" <<'PY'
import glob, json, os, subprocess, sys
iface, netplan, networkd, nm, run, armed, services, flannel, gw = sys.argv[1:10]
def read(path):
    try:
        return open(path).read().strip()
    except OSError:
        return None
nics = []
for name in sorted(os.listdir("/sys/class/net")):
    base = "/sys/class/net/" + name
    if not os.path.exists(base + "/device") or os.path.isdir(base + "/wireless"):
        continue
    master = os.path.basename(os.path.realpath(base + "/master")) if os.path.exists(base + "/master") else ""
    speed = read(base + "/speed")
    # A NIC nothing has turned on (a spare netplan does not name) cannot say
    # whether it has link: None, not False.
    flags = read(base + "/flags") or "0x0"
    up = int(flags, 16) & 1 if flags.startswith("0x") else 0
    carrier = read(base + "/carrier") if up else None
    nics.append({"name": name, "mac": (read(base + "/address") or "").lower(), "carrier": None if carrier is None else carrier == "1",
                 "speed": int(speed) if speed and speed.lstrip("-").isdigit() and int(speed) > 0 else None, "master": master})
kind = "bridge" if os.path.isdir(f"/sys/class/net/{iface}/bridge") else "bond" if os.path.isdir(f"/sys/class/net/{iface}/bonding") \
    else "nic" if os.path.exists(f"/sys/class/net/{iface}/device") else "other"
addr = subprocess.run(["ip", "-4", "-o", "addr", "show", "dev", iface], capture_output=True, text=True).stdout if iface else ""
address, dhcp = "", False
for line in addr.splitlines():
    parts = line.split()
    cidr = parts[3] if len(parts) > 3 else ""
    if cidr and not cidr.endswith("/32"):
        address, dhcp = address or cidr, dhcp or " dynamic " in line
files, pyyaml = {}, True
try:
    import yaml
except ImportError:
    pyyaml = False
if pyyaml:
    for path in sorted(glob.glob("/etc/netplan/*.yaml")):
        try:
            net = (yaml.safe_load(open(path)) or {}).get("network") or {}
        except Exception:
            files[path] = {"bad": True}
            continue
        files[path] = {"renderer": net.get("renderer") or "",
                       "ethernets": {k: {"match": (v or {}).get("match") or {}, "set-name": (v or {}).get("set-name") or "",
                                         "addressed": any(x in (v or {}) for x in ("addresses", "dhcp4", "dhcp6")) and
                                         bool((v or {}).get("addresses") or (v or {}).get("dhcp4") or (v or {}).get("dhcp6"))}
                                     for k, v in (net.get("ethernets") or {}).items()},
                       "bonds": {k: {"interfaces": (v or {}).get("interfaces") or [], "parameters": (v or {}).get("parameters") or {}}
                                 for k, v in (net.get("bonds") or {}).items()},
                       "bridges": {k: {"interfaces": (v or {}).get("interfaces") or []} for k, v in (net.get("bridges") or {}).items()},
                       "cloud_init": "cloud-init" in open(path).read()}
bond = {}
if kind == "bond":
    b = f"/sys/class/net/{iface}/bonding"
    bond = {"mode": (read(b + "/mode") or "").split(" ")[0], "slaves": (read(b + "/slaves") or "").split(),
            "active": read(b + "/active_slave") or ""}
under, under_kinds = [], {}
if kind == "bridge":
    under = sorted(os.listdir(f"/sys/class/net/{iface}/brif")) if os.path.isdir(f"/sys/class/net/{iface}/brif") else []
    # A VM's or pod's veth or tap sits on the bridge too: only a bond or a NIC carries the host.
    under_kinds = {p: "bond" if os.path.isdir(f"/sys/class/net/{p}/bonding") else
                      "nic" if os.path.exists(f"/sys/class/net/{p}/device") else "other" for p in under}
print("FACTS " + json.dumps({"iface": iface, "kind": kind, "address": address, "dhcp": dhcp, "gateway": gw,
                             "netplan": netplan == "1", "networkd": networkd == "1", "nm": nm == "1", "systemd_run": run == "1",
                             "pyyaml": pyyaml, "armed": armed == "1", "services": services.split(), "flannel_iface": flannel == "1",
                             "nics": nics, "files": files, "bond": bond, "bridge_ports": under, "bridge_port_kinds": under_kinds,
                             "bond_exists": os.path.exists("/sys/class/net/__BOND__"),
                             # Left behind, empty, when netplan stopped naming it.
                             "bond_empty": os.path.exists("/sys/class/net/__BOND__") and
                                           not (read("/sys/class/net/__BOND__/bonding/slaves") or "").strip()}))
PY
echo END""".replace("__BOND__", BOND)


# What bind() puts back for an argument it is not given: the module's own default,
# not the last bind's (a test's fake must not outlive the test).
_UNBOUND = {"platform": platform}


def bind(_hostrun, _kget, _ksend, _platform=None):
    """The host runner and cluster; for the routes, the platform: Harvester
    makes its bonds itself."""
    global hostrun, kget, ksend, platform
    hostrun, kget, ksend = _hostrun, _kget, _ksend
    platform = _platform if _platform is not None else _UNBOUND["platform"]


def parse(out):
    line = next((l for l in out.splitlines() if l.startswith("FACTS ")), "")
    try:
        facts = json.loads(line[6:]) if line else {}
    except ValueError:
        facts = {}
    facts["complete"] = bool(facts) and "END" in out.split()
    return facts


def _where(facts, iface):
    """The netplan file and section that define an interface, if any."""
    for path, f in (facts.get("files") or {}).items():
        for section in ("bonds", "bridges"):
            if iface in (f.get(section) or {}):
                return path, section
        for key, eth in (f.get("ethernets") or {}).items():
            if iface in (key, eth.get("set-name"), (eth.get("match") or {}).get("name")):
                return path, "ethernets"
    return "", ""


def _eth_key(facts, path, nic):
    for key, eth in ((facts.get("files") or {}).get(path, {}).get("ethernets") or {}).items():
        if nic in (key, eth.get("set-name"), (eth.get("match") or {}).get("name")):
            return key
    return ""


def describe(facts):
    """What carries the host now: shape (nic | bridge | bridge-bond | bond),
    the bond's name and members if there is one, and the netplan file."""
    iface, kind = facts.get("iface", ""), facts.get("kind", "")
    nics = {n["name"]: n for n in facts.get("nics") or []}
    out = {"iface": iface, "shape": "", "bond": "", "members": [], "mode": "", "carrier_nic": "", "bridge": "", "file": ""}
    if kind == "nic":
        out.update(shape="nic", carrier_nic=iface, file=_where(facts, iface)[0])
    elif kind == "bridge":
        ports, kinds = facts.get("bridge_ports") or [], facts.get("bridge_port_kinds") or {}

        def port_kind(port):
            # A VM's or pod's veth or tap on the bridge carries nothing of the host's (#1703).
            return kinds.get(port) or ("nic" if port in nics else "bond" if _where(facts, port)[1] == "bonds" else "other")

        bonds = [p for p in ports if port_kind(p) == "bond"]
        carriers = [p for p in ports if port_kind(p) == "nic"]
        out.update(bridge=iface, file=_where(facts, iface)[0])
        if len(bonds) == 1 and not carriers:
            bond = bonds[0]
            path, section = _where(facts, bond)
            spec = ((facts.get("files") or {}).get(path, {}).get("bonds") or {}).get(bond) or {}
            out.update(shape="bridge-bond", bond=bond, members=list(spec.get("interfaces") or []),
                       mode=str((spec.get("parameters") or {}).get("mode") or "active-backup"))
        elif len(carriers) == 1 and not bonds:
            out.update(shape="bridge", carrier_nic=carriers[0])
        else:
            out.update(shape="other")
    elif kind == "bond":
        path, _ = _where(facts, iface)
        spec = ((facts.get("files") or {}).get(path, {}).get("bonds") or {}).get(iface) or {}
        out.update(shape="bond", bond=iface, file=path, members=list(spec.get("interfaces") or (facts.get("bond") or {}).get("slaves") or []),
                   mode=str((spec.get("parameters") or {}).get("mode") or (facts.get("bond") or {}).get("mode") or "active-backup"))
    else:
        out["shape"] = "other"
    return out


def _host_problem(facts, shape):
    if not facts.get("complete"):
        return "the host did not finish describing its network"
    if not facts.get("iface"):
        return "the host has no IPv4 default route to follow"
    if not facts.get("netplan") or not facts.get("networkd") or facts.get("nm") or any(
            f.get("renderer") not in ("", "networkd") for f in (facts.get("files") or {}).values()):
        return "Homestead changes only hosts whose network netplan sets up through systemd-networkd, as Ubuntu Server does. This host is set up differently."
    if not facts.get("pyyaml") or not facts.get("systemd_run"):
        return "the host lacks python3-yaml or systemd-run, which the change needs"
    if any(f.get("bad") for f in (facts.get("files") or {}).values()):
        return "a file in /etc/netplan could not be read as YAML"
    if facts.get("armed"):
        return "a network change on this host is still waiting to be checked"
    if shape["shape"] == "other":
        return f"{facts['iface']} is not a NIC, a bridge over one NIC, or a bond, so Homestead does not change it"
    if not shape["file"]:
        return f"{facts['iface']} is not set up in /etc/netplan"
    if not facts.get("address") or not facts.get("gateway"):
        return f"{facts['iface']} has no IPv4 address or gateway to keep"
    return ""


def _params(mode, primary):
    params = {"mode": mode, "mii-monitor-interval": 100}
    if mode == "active-backup" and primary:
        params["primary"] = primary
    if mode == "802.3ad":
        params.update({"lacp-rate": "fast", "transmit-hash-policy": "layer3+4"})
    return params


def plan(node, req, facts, busy=None, servers_ready=None, riding=None):
    """What a change writes, and what stands in its way. Writes nothing.

    req: {action: create | change | remove, members, mode, primary, allow_down, lacp_confirmed}
    busy: another host's network change in progress (its title), or "".
    servers_ready: (ready, total[, down by their clock]) of the cluster's other servers, or None.
    riding: riding(interfaces, into) -> refusals for the VMs and apps whose LAN
    networks use them (homestead_nic_riders.refusals, bound to the host), or None.
    """
    shape = describe(facts)
    action = str(req.get("action") or ("change" if shape["bond"] else "create"))
    refusals, warnings = [], []
    reason = _host_problem(facts, shape)
    if reason:
        refusals.append(reason)
    refusals += NETWORK_JOB.guard_refusals(node, busy, servers_ready)
    nics = {n["name"]: n for n in facts.get("nics") or []}
    bond = shape["bond"] or BOND
    current = list(shape["members"])
    if action == "create":
        if shape["bond"]:
            refusals.append(f"{node} is on {shape['bond']} already: change it instead")
        elif shape["shape"] not in ("nic", "bridge"):
            pass
        elif facts.get("bond_exists") and not facts.get("bond_empty"):
            refusals.append(f"{node} already has a {BOND} that does not carry its address. Homestead does not reuse it.")
    elif action in ("change", "remove") and not shape["bond"]:
        refusals.append(f"{node} has no bond to {action}")
    members = [str(m) for m in dict.fromkeys(req.get("members") or ([] if action != "remove" else current))]
    if action == "create" and shape["carrier_nic"] and shape["carrier_nic"] not in members:
        members.insert(0, shape["carrier_nic"])
    mode = str(req.get("mode") or shape["mode"] or "active-backup")
    if mode not in MODES:
        refusals.append(f"{mode} is not a bond mode that Homestead sets up. Choose active-backup or 802.3ad.")
    keep = ""
    if action == "remove":
        up = [m for m in current if (nics.get(m) or {}).get("carrier")]
        keep = str(req.get("keep") or (facts.get("bond") or {}).get("active") or (up[0] if up else ""))
        if keep not in current:
            refusals.append("choose the NIC that keeps the host's network")
        elif not (nics.get(keep) or {}).get("carrier"):
            refusals.append(f"{keep} has no link: keep a NIC that does")
        members = [keep] if keep else []
    else:
        if len(members) < 2:
            refusals.append("a bond needs two or more NICs")
        for m in members:
            nic = nics.get(m)
            if not nic:
                refusals.append(f"{node} has no NIC {m}")
                continue
            if nic["master"] and nic["master"] not in (bond, shape["bridge"]) and m != shape["carrier_nic"]:
                refusals.append(f"{m} is in {nic['master']} already")
            path, section = _where(facts, m)
            if path and section == "ethernets" and m not in current and m != shape["carrier_nic"]:
                key = _eth_key(facts, path, m)
                if ((facts.get("files") or {}).get(path, {}).get("ethernets") or {}).get(key, {}).get("addressed"):
                    refusals.append(f"{m} has an address of its own in {path}: it carries something else")
            if nic["carrier"] is None and m not in current:
                warnings.append(f"{m} is switched off, so its link cannot be seen yet. The bond turns it on, "
                                "and the checks afterwards say whether it has link")
            elif not nic["carrier"] and m not in current:
                if req.get("allow_down"):
                    warnings.append(f"{m} has no link. The bond starts without it.")
                else:
                    refusals.append(f"{m} has no link. Plug it in, or confirm that it belongs in the bond anyway.")
        if not any((nics.get(m) or {}).get("carrier") for m in members):
            refusals.append("none of these NICs has link: the host would go quiet")
        dropped = [m for m in current if m not in members]
        active = (facts.get("bond") or {}).get("active", "")
        if active and active in dropped:
            refusals.append(f"{active} is the member carrying traffic now. Take it out on its own after another becomes active.")
        if mode == "802.3ad" and not req.get("lacp_confirmed"):
            refusals.append("802.3ad needs the switch ports to be one LACP group: confirm they are, or choose active-backup, "
                            "which works on any switch")
        speeds = {nics[m]["speed"] for m in members if m in nics and nics[m]["carrier"] and nics[m]["speed"]}
        if len(speeds) > 1:
            warnings.append(f"The NICs run at different speeds ({', '.join(f'{s} Mb/s' for s in sorted(speeds))}). "
                            "The bond is as fast as the one carrying traffic.")
    recreate = (action == "remove" or action == "change" and mode != (shape["mode"] or mode)
                or action == "create" and bool(facts.get("bond_empty")))
    if riding:
        # A NIC carrying a VM's macvtap or an app's macvlan cannot be enslaved,
        # and a bond deleted takes the devices on it away (#1703).
        refusals += riding([m for m in members if m not in current] if action != "remove" else [], "a bond")
        if recreate and action != "create":
            refusals += riding([shape["bond"]], None)
    primary = str(req.get("primary") or (shape["carrier_nic"] if action == "create" else "") or
                  (members[0] if members else ""))
    if mode == "active-backup" and primary and primary not in members:
        refusals.append(f"{primary} is not one of the members")
    renamed = action == "create" and shape["shape"] == "nic" or action == "remove" and shape["shape"] == "bond"
    if renamed and facts.get("flannel_iface"):
        refusals.append(f"k3s or RKE2 is set to a flannel interface by name. The host's interface becomes "
                        f"{bond if action == 'create' else keep}, so change flannel-iface manually first.")
    if renamed and len(facts.get("services") or []):
        warnings.append(f"the host's address moves to {bond if action == 'create' else keep}. kube-vip restarts there, "
                        f"and on a cluster of several hosts {facts['services'][0]} restarts so flannel follows. Containers keep running")
    if any(f.get("cloud_init") for f in (facts.get("files") or {}).values()):
        warnings.append("cloud-init wrote this host's netplan. It is told not to write it again at start-up.")
    carrier_mac = (nics.get(shape["carrier_nic"] or primary) or {}).get("mac", "")
    spec = {"action": action, "shape": shape["shape"], "file": shape["file"], "bond": bond, "members": members,
            "params": _params(mode, primary if mode == "active-backup" else ""), "mac": carrier_mac,
            "carrier_key": _eth_key(facts, shape["file"], shape["carrier_nic"]) if shape["carrier_nic"] else "",
            "bridge": shape["bridge"], "keep": keep, "dhcp": bool(facts.get("dhcp")),
            # networkd cannot change a live bond's mode: the bond is deleted
            # just before netplan makes it again, in the same detached step.
            # Going back to one NIC deletes it too: netplan leaves a bond it no
            # longer names in place, empty, and the next bond would be refused.
            "recreate": recreate}
    after = (shape["bridge"] or (keep if action == "remove" else bond))
    out = {"node": node, "action": action, "shape": shape, "bond": bond, "members": members, "mode": mode, "primary": primary,
           "keep": keep, "address": facts.get("address", ""), "carries_on": after, "renamed": renamed,
           "nics": facts.get("nics") or [], "refusals": list(dict.fromkeys(refusals)), "warnings": list(dict.fromkeys(warnings)),
           "spec": spec, "rollback_seconds": ROLLBACK_SECONDS}
    out["digest"] = hashlib.sha256(json.dumps({k: out[k] for k in ("node", "action", "members", "mode", "primary", "keep", "spec")},
                                              sort_keys=True).encode()).hexdigest()[:16]
    return out


EDIT = r'''
import json, os, sys, yaml
spec = json.loads(sys.argv[1])
MOVE = ("addresses", "dhcp4", "dhcp6", "dhcp4-overrides", "dhcp6-overrides", "gateway4", "gateway6", "routes",
        "routing-policy", "nameservers", "accept-ra", "ipv6-privacy", "link-local", "dhcp-identifier", "critical",
        "ipv6-address-generation", "ipv6-address-token", "ipv6-mtu", "macaddress")
path = spec["file"]
data = yaml.safe_load(open(path)) or {}
net = data["network"]
eths, bonds, bridges = net.setdefault("ethernets", {}), net.setdefault("bonds", {}), net.get("bridges") or {}
bond, members, action = spec["bond"], spec["members"], spec["action"]
def quiet(name):
    entry = eths.setdefault(name, {})
    for key in ("dhcp4", "dhcp6"):
        entry[key] = False
if action == "create":
    cfg = {"interfaces": members, "parameters": spec["params"]}
    if spec["mac"]:
        cfg["macaddress"] = spec["mac"]
    # The NIC's addressing moves to the bond before the members are quietened,
    # or the bond would take DHCP off with it.
    moved = {}
    if spec["shape"] == "nic":
        eth = eths[spec["carrier_key"]]
        moved = {k: eth.pop(k) for k in list(eth) if k in MOVE and k != "macaddress"}
    for m in members:
        quiet(m)
    if spec["shape"] == "nic":
        quiet(spec["carrier_key"])
        cfg.update(moved)
        if cfg.get("dhcp4") or cfg.get("dhcp6"):
            cfg["dhcp-identifier"] = "mac"
    else:
        cfg.update({"dhcp4": False, "dhcp6": False})
        br = bridges[spec["bridge"]]
        br["interfaces"] = [bond if i == spec["carrier_key"] or i in members else i for i in br.get("interfaces") or []]
        br["interfaces"] = list(dict.fromkeys(br["interfaces"]))
    bonds[bond] = cfg
elif action == "change":
    for m in members:
        quiet(m)
    bonds[bond]["interfaces"] = members
    bonds[bond]["parameters"] = spec["params"]
elif action == "remove":
    keep = spec["keep"]
    cfg = bonds.pop(bond)
    quiet(keep)
    if spec["shape"] == "bond":
        moved = {k: v for k, v in cfg.items() if k in MOVE and k != "macaddress"}
        eths[keep].update(moved)
    else:
        br = bridges[spec["bridge"]]
        br["interfaces"] = [keep if i == bond else i for i in br.get("interfaces") or []]
if not bonds:
    net.pop("bonds", None)
with open(path + ".homestead", "w") as out:
    yaml.safe_dump(data, out, default_flow_style=False, sort_keys=False)
os.chmod(path + ".homestead", 0o600)
os.replace(path + ".homestead", path)
'''


def change_script(spec, stamp):
    backup = f"{BACKUP_ROOT}/netplan-{stamp}"
    # 802.3ad: the host itself checks for a partner a minute after the change
    # and, with none, puts its old network back at once and says why.
    lacp_watch = "" if (spec.get("params") or {}).get("mode") != "802.3ad" else (
        'WHY="the LACP check could not be set up"\n'
        f"systemd-run --collect --unit={LACP_UNIT} --on-active={3 + LACP_WAIT} /bin/sh -c '"
        f"P=$(cat /sys/class/net/{spec['bond']}/bonding/ad_partner_mac 2>/dev/null); "
        f"if [ -z \"$P\" ] || [ \"$P\" = 00:00:00:00:00:00 ]; then touch {LACP_FAILED}; systemctl start {UNIT}.service; fi' >/dev/null\n")
    arg = json.dumps(spec).replace("'", "'\"'\"'")
    cloud = "/etc/cloud/cloud.cfg.d/99-homestead-bond.cfg"
    # Until the OK line, any failure - the edit, netplan generate, a unit that
    # cannot be made - stops what was armed and puts the old files back, so a
    # host the job calls "not changed" is not changed, even at its next boot (#1703).
    # The apply comes last: once it is scheduled, the rollback and the LACP
    # watch already are.
    return f"""set -e
DONE=
mkdir -p {backup}
cp -a /etc/netplan/. {backup}/
WHY="the new configuration could not be written"
trap 'if [ -z "$DONE" ]; then set +e; systemctl stop {UNIT}.timer {LACP_UNIT}.timer 2>/dev/null; rm -f /etc/netplan/*.yaml; if cp -a {backup}/. /etc/netplan/; then BACK="the old configuration is back"; else BACK="the old configuration could not be put back, so copy it back from {backup} by hand"; fi; rm -f {cloud}; echo "ERR $WHY; $BACK"; fi' EXIT
python3 - '{arg}' <<'PY'
{EDIT}
PY
if grep -qs cloud-init /etc/netplan/*.yaml {backup}/*.yaml; then
  mkdir -p /etc/cloud/cloud.cfg.d
  echo "network: {{config: disabled}}" > {cloud}
fi
if ! netplan generate 2>/tmp/homestead-netplan.err; then
  WHY="netplan did not accept the new configuration ($(head -c 200 /tmp/homestead-netplan.err))"
  exit 1
fi
rm -f {LACP_FAILED} {ROLLED_BACK}
# A unit of the same name left failed would refuse the new one.
systemctl reset-failed {UNIT}.service {UNIT}.timer {LACP_UNIT}.service {LACP_UNIT}.timer homestead-bond-apply.service homestead-bond-apply.timer 2>/dev/null || true
WHY="the rollback could not be set up"
systemd-run --collect --unit={UNIT} --on-active={ROLLBACK_SECONDS} /bin/sh -c 'touch {ROLLED_BACK}; systemctl stop {UNIT}.timer {LACP_UNIT}.timer 2>/dev/null; rm -f /etc/netplan/*.yaml; cp -a {backup}/. /etc/netplan/; rm -f {cloud}; ip link delete {spec["bond"]} 2>/dev/null; netplan apply' >/dev/null
{lacp_watch}WHY="the change could not be scheduled"
systemd-run --collect --unit=homestead-bond-apply --on-active=3 /bin/sh -c '{f"ip link delete {spec['bond']} 2>/dev/null; " if spec.get("recreate") else ""}netplan apply' >/dev/null
DONE=1
echo "OK {backup}"
"""


def check_script(carries_on, address, bond, members, mode):
    ip = address.split("/")[0]
    member_checks = "\n".join(
        f'[ "$(basename "$(readlink /sys/class/net/{m}/master 2>/dev/null)")" = "{bond}" ] && echo "IN {m}"\n'
        f'[ "$(cat /sys/class/net/{m}/bonding_slave/mii_status 2>/dev/null)" = "up" ] && echo "UP {m}"' for m in members)
    lacp = (f'P=$(cat /sys/class/net/{bond}/bonding/ad_partner_mac 2>/dev/null); '
            f'[ -n "$P" ] && [ "$P" != "00:00:00:00:00:00" ] && echo "PARTNER"') if mode == "802.3ad" else ""
    return f"""T={carries_on}
ip -4 -o addr show dev $T 2>/dev/null | grep -q " {ip}/" && echo "ADDR"
ip -4 route show default | grep -q "dev $T" && echo "ROUTE"
GW=$(ip -4 route show default | awk '{{print $3; exit}}')
[ -n "$GW" ] && ping -c 1 -W 2 "$GW" >/dev/null 2>&1 && echo "GATEWAY"
{member_checks}
{lacp}
systemctl is-active -q {UNIT}.timer && echo "ARMED"
[ -f {LACP_FAILED} ] && echo "LACPFAILED"
[ -f {ROLLED_BACK} ] && echo "ROLLEDBACK"
echo END"""


CONFIRM_SCRIPT = f"systemctl stop {UNIT}.timer && {{ systemctl stop {LACP_UNIT}.timer 2>/dev/null; true; }} && echo CONFIRMED"
ROLLBACK_NOW = f"systemctl start {UNIT}.service >/dev/null 2>&1 & echo STARTED"


def inspect(node):
    out, err = hostrun.run(node, INSPECT_SCRIPT, timeout=60)
    facts = parse(out)
    if not facts.get("complete"):
        facts["error"] = (err or out or "the host did not answer")[-300:]
    return facts


def summary(node, facts):
    """What the dialog shows before anything is chosen."""
    shape = describe(facts)
    return {"node": node, "shape": shape, "address": facts.get("address", ""), "dhcp": facts.get("dhcp", False),
            "nics": facts.get("nics") or [], "problem": _host_problem(facts, shape) or facts.get("error", ""),
            "modes": list(MODES), "rollback_seconds": ROLLBACK_SECONDS}


def riding_on(node, facts=None):
    """plan()'s riding, for node: from Homestead's own LAN networks and pods.
    facts (inspect's) say the default route's interface, which a macvlan
    with no master sits on."""
    default = (facts or {}).get("iface", "")
    return lambda interfaces, into: RIDERS.refusals(kget, node, interfaces, into, default)


def start(node, req, ops, busy=None, servers_ready=None):
    """Look again, review again, change, and hand the rest to a job. Admin only."""
    facts = inspect(node)
    p = plan(node, req, facts, busy, servers_ready, riding_on(node, facts))
    if p["refusals"]:
        raise ValueError(f"{node}: {p['refusals'][0]}")
    if req.get("digest") and req["digest"] != p["digest"]:
        raise ValueError(f"{node}'s network changed since this was reviewed: review it again")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    what = {"create": f"Bond {' + '.join(p['members'])} on {node}", "change": f"Change {p['bond']} on {node}",
            "remove": f"Remove {p['bond']} on {node}, back to {p['keep']}"}[p["action"]]
    # The host is held until the job ends, not just for this run: netplan
    # applies after it, and the network may yet roll back.
    lease = hostrun.hold(node, what, seconds=HOLD_SECONDS)
    try:
        out, err = hostrun.run(node, change_script(p["spec"], stamp), timeout=120, change=what, holder=lease)
    except POD_EXEC.ExecTimeout as error:
        ref = NETWORK_JOB.unconfirmed_ref(node, what, lease, error, time.time())
        return {**ops.start(KIND, what, {"kind": "Node", "name": node}, f"/nodes?node={node}&section=network", ref,
                            NETWORK_JOB.unconfirmed(_SPEC, ref)), "unconfirmed": True}
    except Exception:
        hostrun.let_go(node, lease)
        raise
    done = next((line for line in out.splitlines() if line.startswith("OK ")), "")
    if not done:
        hostrun.let_go(node, lease)
        reason = next((line[4:] for line in out.splitlines() if line.startswith("ERR ")), "") or (err or out)[-300:]
        raise ValueError(f"{node} was not changed: {reason}")
    ref = {"node": node, "action": p["action"], "bond": p["bond"], "members": p["members"], "mode": p["mode"],
           "carries_on": p["carries_on"], "address": p["address"], "renamed": p["renamed"], "backup": done[3:],
           "services": facts.get("services") or [], "stage": "applied", "since": time.time(),
           "change": what, "lease": lease}
    return ops.start(KIND, what, {"kind": "Node", "name": node}, f"/nodes?node={node}&section=network", ref,
                     f"Applied. Checking {node}, which restores its old network in {ROLLBACK_SECONDS // 60} minutes unless the change is confirmed.")


class _Spec(NETWORK_JOB.Spec):
    """A bond change, for homestead_host_network_job: its members, and the
    switch's answer on 802.3ad."""
    rollback_seconds, restart_seconds, hold_seconds = ROLLBACK_SECONDS, RESTART_SECONDS, HOLD_SECONDS
    confirm_script = CONFIRM_SCRIPT
    confirming_at, confirmed_at, restarting_at, waiting_at = 50, 70, 85, 92

    @staticmethod
    def bound():
        return hostrun, kget, ksend

    def unnamed(self, ref):
        return f"Network change on {ref['node']}"

    def check(self, ref):
        return check_script(ref["carries_on"], ref["address"], ref["bond"],
                            ref["members"] if ref["action"] != "remove" else [], ref["mode"])

    def needs(self, ref):
        return {"ADDR": f"{ref['address']} on {ref['carries_on']}", "ROUTE": f"the default route by {ref['carries_on']}",
                "GATEWAY": "the gateway answering"}

    def also_waiting(self, ref, lines):
        missing = [] if ref["action"] == "remove" else [m for m in ref["members"] if f"IN {m}" not in lines]
        if "ADDR" in lines:
            # Up on the bond without them: said if the host then puts itself back.
            ref["not_joined"] = missing
        return ["every member in " + ref["bond"]] if missing else []

    def host_gave_up(self, ref, words):
        if "LACPFAILED" not in words:
            return None
        ref.update(stage="done")
        return ("failed", 100, f"The switch did not answer LACP on {ref['bond']} within {LACP_WAIT} seconds, so {ref['node']} "
                "put its old network back by itself. Group the switch ports as one LACP (802.3ad) group, or choose active-backup")

    def before_confirm(self, ref, words, elapsed, now):
        node = ref["node"]
        if ref["action"] == "remove" or ref["mode"] != "802.3ad" or "PARTNER" in words:
            return None
        if elapsed < LACP_WAIT + 15:
            return "running", 40, f"{node} is up on {ref['bond']}. Waiting for the switch to answer LACP."
        hostrun.run(node, ROLLBACK_NOW, timeout=30, **NETWORK_JOB.held(self, ref))
        ref.update(stage="rolled-back", since=now)
        return ("running", 60, f"The switch did not answer LACP on {ref['bond']} in {LACP_WAIT} seconds, so {node} "
                "is putting its old network back now")

    def carries_on(self, ref):
        return ref["carries_on"]

    def never_up(self, ref):
        kept = f"The configuration tried is kept in {ref['backup']} beside the old one"
        if ref.get("not_joined"):
            # The kernel refuses a NIC that carries macvtap or macvlan devices (#1703).
            return (f"{ref['node']} came up with {ref['address']} on {ref['carries_on']}, but {', '.join(ref['not_joined'])} "
                    f"never joined {ref['bond']}, so {ref['node']} put its old network back by itself. One possible cause: a VM's "
                    f"or app's LAN network uses {'them' if len(ref['not_joined']) > 1 else 'it'}, and the kernel does not put such a NIC in a bond. {kept}")
        return (f"{ref['node']} did not come up with {ref['address']} on {ref['carries_on']}, so it put its old "
                f"network back by itself. {kept}")

    def confirming(self, ref):
        return f"{ref['node']} is up; confirming"

    def confirmed(self, ref, lines):
        down = [m for m in ref["members"] if f"UP {m}" not in lines] if ref["action"] != "remove" else []
        note = f". {', '.join(down)} has no link yet" if down else ""
        return f"{ref['node']} carries {ref['address']} on {ref['carries_on']}. The rollback is turned off{note}."

    def restarts(self, ref):
        return bool(ref.get("renamed"))

    def done(self, ref):
        return f"{ref['node']} carries its network on {ref['carries_on']}"

    def other_stage(self, ref, elapsed):
        if ref["stage"] != "rolled-back":
            return super().other_stage(ref, elapsed)
        if elapsed < 30:
            return "running", 80, f"{ref['node']} is putting its old network back"
        return ("failed", 100, f"The switch did not answer LACP, so {ref['node']} put its old network back. Group the switch ports "
                "as one LACP (802.3ad) group, or choose active-backup")


_SPEC = _Spec()


def status(item, now=None):
    """The job's next step: (status, progress, message)."""
    return NETWORK_JOB.status(_SPEC, item, time.time() if now is None else now)


# The one Lease a host network change (bond or bridge) holds while it starts:
# from before network_guard reads the job store until its job row is written,
# which is only after netplan is applied. Replicas share it, so two changes
# sent at once to two hosts cannot both pass the guard. One left by a replica
# that stopped runs out after CLAIM_SECONDS and is taken over.
#
# Its age is counted from when this replica first saw it as it is now (holder,
# renewTime, resourceVersion), on this replica's monotonic clock, as client-go's
# leader election does (#1318). Its stamps are on the writer's clock, so a
# replica whose clock ran ahead would take over a fresh claim. A replica that
# restarts, or first sees a claim late, waits CLAIM_SECONDS from then: later,
# never sooner. A start holds it for about 5 minutes at most (the look and the
# change script, each with its own time limit), well inside CLAIM_SECONDS, so
# it is not renewed.
CLAIM = "homestead-network-change"
CLAIM_SECONDS = 600
claim_clock = time.monotonic
_SEEN = {"claim": None, "since": 0.0}
_SEEN_LOCK = threading.Lock()
STARTING = "another host's network change is starting: try again in a moment"


def _claim_path(name=""):
    base = f"/apis/coordination.k8s.io/v1/namespaces/{HOSTRUN.NS}/leases"
    return f"{base}/{name}" if name else base


def _seen_for(lease):
    """How long this replica has seen lease as it is now, in seconds."""
    meta, spec = lease.get("metadata") or {}, lease.get("spec") or {}
    key = (spec.get("holderIdentity"), spec.get("renewTime"), meta.get("resourceVersion"))
    now = claim_clock()
    with _SEEN_LOCK:
        if _SEEN["claim"] != key:
            _SEEN.update(claim=key, since=now)
        return now - _SEEN["since"]


def claim_network(node, what):
    """Take the cluster's network-change Lease for a change on node. Returns
    the holder; raises ValueError while another change holds it and it has
    not run out. A write that loses a race (409) is refused the same way."""
    holder = f"{HOSTRUN.IDENTITY}/{secrets.token_hex(4)}"
    now = datetime.datetime.now(datetime.timezone.utc)    # stamps only: never compared with another's
    stamp = now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    lease = KUBE.get_optional(_claim_path(CLAIM), read=kget)
    try:
        if lease is None:
            ksend("POST", _claim_path(), {
                "apiVersion": "coordination.k8s.io/v1", "kind": "Lease",
                "metadata": {"name": CLAIM, "namespace": HOSTRUN.NS, "labels": NAMES.labels("network-change"),
                             "annotations": {NAMES.key("change"): what}},
                "spec": {"holderIdentity": holder, "leaseDurationSeconds": CLAIM_SECONDS,
                         "acquireTime": stamp, "renewTime": stamp, "leaseTransitions": 0}})
            return holder
        spec = lease.get("spec") or {}
        if spec.get("holderIdentity") and _seen_for(lease) <= int(spec.get("leaseDurationSeconds") or CLAIM_SECONDS):
            raise ValueError(f"{node}: {STARTING}")
        spec.update(holderIdentity=holder, leaseDurationSeconds=CLAIM_SECONDS, acquireTime=stamp, renewTime=stamp,
                    leaseTransitions=int(spec.get("leaseTransitions") or 0) + 1)
        lease["spec"] = spec
        lease.setdefault("metadata", {}).setdefault("annotations", {})[NAMES.key("change")] = what
        # resourceVersion is kept: of two taking it at once, one gets a 409.
        ksend("PUT", _claim_path(CLAIM), lease)
        return holder
    except urllib.error.HTTPError as error:
        if error.code == 409:
            raise ValueError(f"{node}: {STARTING}") from None
        raise


def release_network(holder):
    """Give the Lease back if holder still has it. Never raises: one not
    given back runs out by itself."""
    try:
        lease = KUBE.get_optional(_claim_path(CLAIM), read=kget)
        if lease and (lease.get("spec") or {}).get("holderIdentity") == holder:
            lease["spec"]["holderIdentity"] = ""
            ksend("PUT", _claim_path(CLAIM), lease)
    except Exception:
        pass


@contextlib.contextmanager
def network_change(node, what):
    """Hold the Lease, and give network_guard's answer for node. Leave the
    block once the job row is written (ops.start), or by a refusal or error:
    the Lease is given back either way, and the job row blocks the rest."""
    holder = claim_network(node, what)
    try:
        yield network_guard(node)
    finally:
        release_network(holder)


def network_guard(node):
    """What a host network change waits for: another host's change still
    being checked, and the other servers' readiness (ready, total, those down
    because their clock disagrees with Homestead's)."""
    busy = next((op.get("title", "") for op in OPS.snapshot()
                 if op.get("kind") in (KIND, "host-bridge") and op.get("status") not in OPS.TERMINAL), "")
    servers, down, clocks = NETWORK_JOB.other_servers(kget("/api/v1/nodes").get("items", []), node, kget, time.time())
    return busy, (len(servers) - len(down), len(servers), len(clocks))


def _host(body):
    if (platform() or {}).get("harvester"):
        raise ValueError("on Harvester, bonds are cluster network uplinks: Networking > Ports and uplinks")
    node = str(body.get("node") or "")
    if not node:
        raise ValueError("which host?")
    return node


def review(body):
    """What a bond change would write, and what refuses it, before anything is sent."""
    node = _host(body)
    busy, servers = network_guard(node)
    facts = inspect(node)
    found = plan(node, body, facts, busy, servers, riding_on(node, facts))
    found.pop("spec", None)
    return found


def change(body):
    """The bond change, confirmed by the host's name, as a job."""
    node = _host(body)
    if str(body.get("confirm") or "").strip() != node:
        raise ValueError(f"type the host's name, {node}, to confirm")
    with network_change(node, f"Bond change on {node}") as (busy, servers):
        op = start(node, body, OPS, busy, servers)
    ROUTER.forget("ports", "network")
    if op.get("unconfirmed"):
        return {"ok": False, "operation": op, "detail": f"{node}'s network change needs attention. See its job under Jobs."}
    return {"ok": True, "operation": op, "detail": f"{body.get('node')}'s network is changing. Follow it under Jobs."}


ROUTES = {
    ("POST", "/api/node/bond/inspect"): ("admin", lambda request: summary(str(request.body.get("node") or ""),
                                                                          inspect(str(request.body.get("node") or "")))),
    ("POST", "/api/node/bond/preview"): ("admin", lambda request: review(request.body)),
    ("POST", "/api/node/bond"): ("admin", lambda request: change(request.body)),
}


def cancel_plan(item):
    """Stopping tracking it also lets go of the host, so other changes there
    need not wait for the hold to run out (#597)."""
    node = item["ref"]["node"]
    if item["ref"].get("stage") == "unconfirmed":
        # Its script ran past its limit and its helper was removed: how far it
        # got, and whether a rollback was armed, is not known.
        return {"mode": "forget", "needs": "admin",
                "keeps": [f"Homestead cannot tell how far the change got on {node}. Check its network first.",
                          f"Other changes on {node} can start again at once"]}
    if item["ref"].get("stage") in NETWORK_JOB.DISARMED:
        # Its rollback is disarmed; the job alone was going to do what is left.
        return {"mode": "forget", "needs": "admin", "keeps": NETWORK_JOB.confirmed_keeps(node)}
    return {"mode": "forget", "needs": "admin",
            "keeps": [f"The change carries on on {node}: unless it was confirmed, {node} puts its old network back by itself",
                      f"Other changes on {node} can start again at once"]}


def cancel_run(item, options):
    NETWORK_JOB.let_go(hostrun, item["ref"])
    return f"Stopped tracking it. Other changes on {item['ref']['node']} can start again."




def register(ops):
    """The job store's entry for a host's bond (#622)."""
    ops.RESOLVERS[KIND] = status
    ops.CANCELLERS[KIND] = (cancel_plan, cancel_run)
