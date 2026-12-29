"""Inspect only managed Samba pods. Never return open filenames or raw command output."""
import hashlib
import ipaddress
import re

import homestead_hostrun as HOST
import homestead_ipam as IPAM
import homestead_pod_exec as EXEC

REPORT = """export LC_ALL=C
report() {
    smbstatus -p && echo ===LOCKS=== && smbstatus -L && echo ===END===
}
"""
# Re-read both complete tables in the same exec immediately before close-share.
# Even unrelated activity can veto a release. Never use a client-supplied PID.
CLOSE = REPORT + """
set -eu
test "$(cat /proc/"$1"/comm)" = smbd
actual=$(report | sha256sum)
test "${actual%% *}" = "$3" || exit 75
smbcontrol "$1" close-share "$2"
"""
LOCK = re.compile(
    r"(\d+)\s+\S+\s+(\S+)\s+(0x[\da-fA-F]+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(.+?)\s+"
    r"([A-Za-z]{3} [A-Za-z]{3} +\d{1,2} \d\d:\d\d:\d\d \d{4})")
CLIENT = re.compile(r"(\d+)\s+.*?\(ipv4:([\d.]+):(\d+)\)\s+.*")
SHARE = re.compile(r"[a-z0-9][a-z0-9-]{0,28}[a-z0-9]")
UNKNOWN = "Device unknown"


def _digest(value):
    return hashlib.sha256(value).hexdigest()


def parse(raw, identity, names):
    processes, marker, locks = raw.decode("utf8").partition("===LOCKS===\n")
    if not marker or not locks.endswith("===END===\n") or "PID" not in processes:
        raise ValueError("Incomplete Samba status")
    clients, handles = {}, {}
    for line in processes.splitlines():
        if line.strip()[:1].isdigit():
            pid = line.split()[0]
            clients.setdefault(pid, []).append(line.strip())
    for line in locks.splitlines():
        line = line.strip()
        if not line or line.startswith(("Locked files:", "Pid ", "No locked files", "===END===")) or set(line) == {"-"}:
            continue
        match = LOCK.fullmatch(line)
        if not match:
            raise ValueError("Unrecognized Samba handle")
        pid, deny, mask, mode, lease, path, file, stamp = match.groups()
        handles.setdefault(pid, []).append((deny, mask, mode, lease, path, file, stamp))
    result = []
    for pid, rows in handles.items():
        sessions = clients.get(pid, [])
        client = CLIENT.fullmatch(sessions[0]) if len(sessions) == 1 else None
        # No writes, leases, files or unknown access flags anywhere on this connection.
        safe = bool(client and int(pid) > 1 and str(int(pid)) == pid and all(
            d in ("DENY_ALL", "DENY_NONE") and m in ("0x100080", "0x100081")
            and mode == "RDONLY" and lease == "NONE" and file == "."
            for d, m, mode, lease, _, file, _ in rows))
        for row in rows:
            deny, mask, mode, lease, path, file, stamp = row
            name = path.removeprefix("/shares/")
            if (deny != "DENY_ALL" or file != "." or name not in names or not SHARE.fullmatch(name)
                    or path != "/shares/" + name):
                continue
            key = _digest(repr((identity, pid, sessions, row)).encode())
            result.append({"id": key, "share": name, "pid": pid, "safe": safe and mask == "0x100080",
                           "peer": client.groups()[1:] if client else None})
    return result


def _run(namespace, pod, container, *args):
    out = EXEC.run(namespace, pod, list(args), timeout=10, container=container, cap=512 * 1024)
    if out.exit_code != 0 or out.cut or out.stderr.strip():
        raise ValueError("Could not confirm Samba status")
    return out.stdout


def snapshot(get, ns, name):
    # Reject overlaps during a rollout. Bind a review to a single pod and container.
    pods = get(f"/api/v1/namespaces/{ns}/pods?labelSelector=app%3D{name}")["items"]
    pod, = pods
    meta, status = pod["metadata"], pod["status"]
    container, = [c for c in status["containerStatuses"] if c["name"] == name and c["ready"]]
    if meta.get("deletionTimestamp") or status["phase"] != "Running":
        raise ValueError("SMB is restarting")
    target = (ns, meta["name"], name)
    identity = (meta["uid"], container["containerID"])
    raw = _run(*target, "sh", "-c", REPORT + "report")
    mounts = next(c for c in pod["spec"]["containers"] if c["name"] == name)["volumeMounts"]
    names = {m["mountPath"].removeprefix("/shares/") for m in mounts if m["mountPath"].startswith("/shares/")}
    return parse(raw, identity, names), (target, _digest(raw)), status["podIP"]


def release(target, row):
    args, checksum = target
    if not row["safe"] or not SHARE.fullmatch(row["share"]) or not row["pid"].isdecimal() or int(row["pid"]) <= 1:
        raise ValueError("Unsafe SMB release")
    _run(*args, "sh", "-c", CLOSE, "guard", row["pid"], row["share"], checksum)


def _origin(lines, pod_ip, peer, port, vip):
    # Match both halves of the connection, including the translated client port.
    matches = set()
    for line in lines.splitlines():
        if "ESTABLISHED" not in line:
            continue
        pairs = re.findall(r"src=([\d.]+) dst=([\d.]+) sport=(\d+) dport=(\d+)\b", line)
        if len(pairs) == 2 and pairs[0][1] == vip and pairs[0][3] == "445" and pairs[1] == (pod_ip, peer, "445", port):
            matches.add(str(ipaddress.IPv4Address(pairs[0][0])))
    return matches.pop() if len(matches) == 1 else ""


def devices(get, ns, name, pod_ip, rows):
    """One bounded, read-only host lookup for new incidents behind kube-vip."""
    if not rows:
        return
    try:
        nodes = get("/api/v1/nodes")["items"]
        internal = {a["address"] for n in nodes for a in n["status"]["addresses"] if a["type"] == "InternalIP"}
        networks = [ipaddress.ip_network(cidr) for n in nodes for cidr in
                    (n["spec"].get("podCIDRs") or [n["spec"].get("podCIDR")]) if cidr]
        service = get(f"/api/v1/namespaces/{ns}/services/{name}")
        node = service["metadata"].get("annotations", {}).get("kube-vip.io/vipHost")
        vip = service.get("status", {}).get("loadBalancer", {}).get("ingress", [{}])[0].get("ip", "")
        lines = ""
        if node in {n["metadata"]["name"] for n in nodes} and vip:
            address = ipaddress.IPv4Address(pod_ip)
            command = ('ct=$(command -v conntrack || echo /var/lib/rancher/k3s/data/current/bin/conntrack); '
                       f'"$ct" -L -p tcp --reply-src {address} --reply-port-src 445')
            out = HOST.run(node, command, wait=12, timeout=5)
            if out.exit_code == 0 and not out.cut:
                lines = out.stdout
        for row in rows:
            if not row["peer"]:
                continue
            peer, port = row["peer"]
            ip = _origin(lines, pod_ip, peer, port, vip)
            if not ip and networks and peer not in internal and not any(ipaddress.ip_address(peer) in net for net in networks):
                ip = str(ipaddress.IPv4Address(peer))
            if ip and ip not in internal:
                row["device"] = ip
                record = IPAM.records({"ip": [ip]})
                label = record.get("name") or record.get("unifi_name") or record.get("hostname")
                if label:
                    row["device"] = f"{label[:64]} ({ip})"
    except Exception:
        # An unverified client is never labelled with the storage or gateway host's IP.
        return
