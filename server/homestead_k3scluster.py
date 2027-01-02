"""A k3s cluster made of VMs on this one - to try k3s, an app, or Homestead
itself on a cluster of its own, without spare machines.

Each VM gets an address of its own on a VM network bridged to the LAN, so
the cluster is reached - and joins - the way one built from real machines
would be. The first VM is the server; the rest join it with a token made
here, before anything starts, so no step has to read it back off a VM. What
each runs comes from cloud-init: Homestead's bootstrap script, as a green-
field install would use, or k3s's own installer for a bare cluster. Asked for
KubeVirt, the nodes get the host's CPU as it is, so VMs can run inside them
where the host allows nested virtualisation, and emulated where it does not.

The reviewed build is a job with identity-bound guest-agent probes. Local TLS
checks verify bootstrap topology/components and ongoing server API readiness;
an open network port alone cannot complete it. Older jobs retain their original
monitoring contract without invented verification receipts.
"""
import copy
import hashlib
import ipaddress
import json
import re
import secrets
import socket
import time
import homestead_vm_power_job as VM_POWER
import homestead_vm_write as VM_WRITE
import homestead_k3s_health as HEALTH
import homestead_combinations as COMBINATIONS
import homestead_validated as VALIDATED
from homestead_version import VERSION
import urllib.parse

# Generated flags and installer behaviour must come from the same release.
BOOTSTRAP = f"https://raw.githubusercontent.com/homestead-lab/homestead/v{VERSION}/scripts/bootstrap-k3s.sh"
INSTALL = f"https://raw.githubusercontent.com/homestead-lab/homestead/v{VERSION}/scripts/install.sh"
K3S = "https://get.k3s.io"
# Pin the released 26.04.1 minimal build; later point releases must be chosen explicitly.
UBUNTU = "https://cloud-images.ubuntu.com/minimal/releases/resolute/release-20260827/ubuntu-26.04-minimal-cloudimg-amd64.img"
LABEL = "homestead.io/k3s-cluster"
ROLE = "homestead.io/k3s-role"
LOG = "/var/log/homestead-k3s.log"
SETUPS = {
    "homestead": "k3s, Longhorn and Homestead, the same as a new install",
    "local": "k3s and Homestead, on k3s's own local-path storage",
    "k3s": "k3s alone",
}
START_LIMIT = 45 * 60

kget = None
check = None        # why an address cannot be a VM's, or ""


def bind(_kget, _check):
    global kget, check
    kget, check = _kget, _check


def review(cfg):
    """The plan, with anything already at each address named - before a
    single VM is made."""
    built = plan(cfg)
    for node in built["nodes"]:
        node["problem"] = check(node["address"]) if check else ""
    built["ok"] = not any(node["problem"] for node in built["nodes"])
    return built


def _installation(cfg, setup, kubevirt, count, version):
    if setup == "k3s":
        return {"version_policy": "distribution", "k3s_version": version}
    mode = cfg.get("version_policy", "tested")
    if mode not in ("tested", "custom"):
        raise ValueError("Choose Tested combinations or Custom versions for the new Homestead cluster.")
    if mode == "custom":
        if count > 1 and not version:
            raise ValueError("Enter the exact k3s version so every VM in this custom cluster joins on the same release.")
        return {"version_policy": mode, "k3s_version": version}
    topology = COMBINATIONS.layout(count, int(cfg.get("servers") or 1))
    parts = {"k3s", "kube-vip", "multus"}
    if setup == "homestead":
        parts.add("longhorn")
    if kubevirt:
        parts.update(("kubevirt", "cdi", "macvtap"))
    VALIDATED.require_confirmed()
    document = VALIDATED.combination_catalog()
    default_image = not cfg.get("image_id") and (cfg.get("image_url") or UBUNTU) == UBUNTU
    for row in reversed(COMBINATIONS.rows(document)):
        host = row["host"]
        if set(row["parts"]) != parts or row["topology"] != topology:
            continue
        if default_image and (host["os"], host["release"], host["arch"]) != ("ubuntu", "26.04", "amd64"):
            continue
        if version and row["parts"]["k3s"] != version:
            continue
        # Each guest verifies this exact record and its own package before installing.
        if COMBINATIONS.latest_install(document, parts, host, topology, VERSION,
                                       kernel_package_version=row.get("kernel_package_version")) != row:
            continue
        return {"version_policy": mode, "k3s_version": row["parts"]["k3s"], "combination": {
            "id": row["id"], "install_run": row["install_run"], "parts": row["parts"], "host": host,
            "topology": topology, "tested": row["tested"]}}
    hosts = "one host" if count == 1 else f"{count} hosts with {int(cfg.get('servers') or 1)} control-plane servers"
    raise ValueError(f"No tested combination matches this setup. Homestead {VERSION} needs a signed test for "
                     f"these components on {hosts}. Choose another setup or select Custom versions.")


def _answers(ip, port, timeout=2.0):
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def plan(cfg):
    """The VMs this makes, each with its role and address, or why it cannot."""
    prefix = str(cfg.get("name") or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,26}[a-z0-9])?", prefix):
        raise ValueError("the cluster's name is lowercase letters, numbers and dashes, up to 28")
    servers, agents = int(cfg.get("servers") or 1), int(cfg.get("agents") or 0)
    if servers not in (1, 3):
        raise ValueError("a k3s cluster has one server, or three so it survives one failing")
    if not 0 <= agents <= 6:
        raise ValueError("up to six workers")
    network = str(cfg.get("network") or "")
    if not network or network == "pod":
        raise ValueError("choose a LAN network (bridged): the nodes need addresses of their own")
    addresses = [str(a).strip() for a in cfg.get("addresses") or [] if str(a).strip()]
    count = servers + agents
    if len(addresses) != count:
        raise ValueError(f"{count} node{'s' if count != 1 else ''} need{'' if count != 1 else 's'} "
                         f"{count} address{'es' if count != 1 else ''}, but {len(addresses)} {'was' if len(addresses) == 1 else 'were'} given")
    if len(set(addresses)) != count:
        raise ValueError("each node needs an address of its own")
    for address in addresses:
        try:
            if ipaddress.ip_address(address).version != 4:
                raise ValueError()
        except ValueError:
            raise ValueError("each node needs a valid IPv4 address") from None
    version = str(cfg.get("k3s_version") or "")
    if version and not re.fullmatch(r"v\d+\.\d+\.\d+\+k3s\d+", version):
        raise ValueError("k3s version must be a published version such as v1.34.1+k3s1")
    if not 1 <= int(cfg.get("cores", 2)) <= 128:
        raise ValueError("between 1 and 128 cores per VM")
    memory = str(cfg.get("memory") or "4Gi")
    if not re.fullmatch(r"\d+(\.\d+)?(Mi|Gi)", memory) or float(memory[:-2]) <= 0:
        raise ValueError("memory per VM is like 4Gi or 512Mi")
    if not 1 <= int(cfg.get("disk_gb", 40)) <= 16384:
        raise ValueError("disk size per VM must be between 1 and 16384 GiB")
    if len(str(cfg.get("password") or "")) < 10:
        raise ValueError("the login password must be at least 10 characters")
    setup = str(cfg.get("setup") or "homestead")
    if setup not in SETUPS:
        raise ValueError("what it runs is one of: " + ", ".join(SETUPS))
    kubevirt = bool(cfg.get("kubevirt"))
    if kubevirt and setup == "k3s":
        raise ValueError("KubeVirt comes with the setups that install Homestead. k3s alone installs nothing more.")
    nodes = [{"name": f"{prefix}-server-{i + 1}", "role": "server", "address": addresses[i]} for i in range(servers)]
    nodes += [{"name": f"{prefix}-agent-{i + 1}", "role": "agent", "address": addresses[servers + i]}
              for i in range(agents)]
    return {"name": prefix, "nodes": nodes, "setup": setup, "first": nodes[0]["address"], "kubevirt": kubevirt,
            **_installation(cfg, setup, kubevirt, count, version),
            "url": f"http://{nodes[0]['address']}:8088" if setup != "k3s" else ""}


def user_data(node, first, token, password, setup, k3s_version="", kubevirt=False, health=None, *,
              version_policy="tested", combination=None):
    """cloud-init for one node: a login, the guest agent (so its address shows
    here), and the line that makes it a server or joins it to the first."""
    version = f" --k3s-version {k3s_version}" if k3s_version else ""
    if setup == "k3s":
        env = 'K3S_TOKEN="$join_token"' + (f" INSTALL_K3S_VERSION={k3s_version}" if k3s_version else "")
        if node["address"] == first:
            line = f"curl -sfL {K3S} | {env} sh -s - server --cluster-init"
        elif node["role"] == "server":
            line = f"curl -sfL {K3S} | {env} sh -s - server --server https://{first}:6443"
        else:
            line = f"curl -sfL {K3S} | {env} K3S_URL=https://{first}:6443 sh -s - agent"
    else:
        tested = version_policy == "tested"
        if version_policy not in ("custom", "tested") or (tested and not combination):
            raise ValueError("Review a tested combination or explicitly choose Custom versions before creating VMs.")
        join_kind = "join" if node["role"] == "server" else "agent"
        if tested:
            env = (f"HS_DIST=k3s HS_VERSION={VERSION} HS_TOPOLOGY={combination['topology']} "
                   f"HS_COMBINATION_ID={combination['id']} HS_K8S_VERSION={k3s_version} "
                   f"HS_LONGHORN={'yes' if setup == 'homestead' else 'no'} HS_KUBEVIRT={'yes' if kubevirt else 'no'} "
                   "HS_KUBEVIP=yes HS_MULTUS=yes HS_VERSION_POLICY=tested")
            if node["address"] == first:
                line = (f"curl -fsSL {INSTALL} -o /run/homestead-install.sh && "
                        f"{env} HS_ROLE=new HS_NODE_IP={first} HS_YES=1 HS_CONSOLE=no HS_LONGHORN_VOLUME=0 HS_HIDE_SETUP_CODE=yes "
                        'K3S_TOKEN="$join_token" sh /run/homestead-install.sh')
            else:
                line = (f"curl -fsSL {INSTALL} -o /run/homestead-install.sh && "
                        f"{env} sh /run/homestead-install.sh --check-combination && "
                        f"curl -fsSL {BOOTSTRAP} -o /run/homestead-join.sh && "
                        f'sh /run/homestead-join.sh {join_kind} https://{first}:6443 "$join_token"{version} --longhorn-data-path /mnt/longhorn-os')
        elif node["address"] == first:
            storage = " --no-longhorn" if setup == "local" else ""
            vms = " --kubevirt" if kubevirt else ""
            line = f'curl -sfL {BOOTSTRAP} | HS_VERSION_POLICY=custom K3S_TOKEN="$join_token" sh -s - server{storage}{vms}{version}'
        else:
            line = (f'curl -sfL {BOOTSTRAP} | sh -s - {join_kind} https://{first}:6443 "$join_token"{version} '
                    "--longhorn-data-path /mnt/longhorn-os")
    token_path = "/run/homestead-cluster-token"
    files = HEALTH.cloud_files(health) if health else []
    files.append({"path": token_path, "owner": "root:root", "permissions": "0600", "content": token})
    command = f'join_token=$(cat {token_path}) && {{ {line}; }} 2>&1 | tee {LOG}'
    return "\n".join([
        "#cloud-config",
        f"hostname: {node['name']}",
        "ssh_pwauth: true",
        # Not ASCII-escaped: PyYAML reads a surrogate pair as two characters.
        f"password: {json.dumps(password, ensure_ascii=False)}",
        "chpasswd: {expire: false}",
        "package_update: true",
        "packages: [qemu-guest-agent, curl, python3]" if health else "packages: [qemu-guest-agent, curl]",
        "write_files: " + json.dumps(files),
        "runcmd:",
        "  - [systemctl, enable, --now, qemu-guest-agent]",
        # Printed to the serial console as well as kept in LOG, so the job's
        # log in Homestead shows the install as it happens.
        f"  - [bash, -o, pipefail, -c, {json.dumps(command)}]",
        ""])


def prepare(cfg, token=None, guest_checks=False):
    """Build the entire batch without creating anything or persisting secrets.

    A supplied token lets an admission layer reproduce the exact reviewed
    cloud-init. Generated MACs/other reviewed values can be supplied per node.
    """
    cfg = copy.deepcopy(cfg)
    built = review(cfg)
    taken = [f"{n['name']}: {n['problem']}" for n in built["nodes"] if n["problem"]]
    if taken:
        raise ValueError("; ".join(taken))
    token = token or secrets.token_hex(24)
    if not re.fullmatch(r"[a-zA-Z0-9_-]{16,128}", token):
        raise ValueError("invalid internal cluster join token")
    ns = str(cfg.get("namespace") or "lab")
    health = HEALTH.prepare(ns, built, cfg.get("review_id")) if guest_checks else None
    static = {"prefix": int(cfg.get("prefix") or 24), "gateway": str(cfg.get("gateway") or ""),
              "dns": [d for d in (cfg.get("dns") or []) if d]}
    configs = []
    for node in built["nodes"]:
        vm = {"name": node["name"], "namespace": ns, "cores": int(cfg.get("cores") or 2),
              "memory": str(cfg.get("memory") or "4Gi"), "disk_gb": int(cfg.get("disk_gb") or 40),
              "storage_class": cfg.get("storage_class") or "", "network": cfg["network"],
              "image_id": cfg.get("image_id") or "", "image_url": "" if cfg.get("image_id") else (cfg.get("image_url") or UBUNTU),
              "static_ip": dict(static, address=node["address"]),
              "cloud_init": user_data(node, built["first"], token, str(cfg["password"]), built["setup"],
                                      built["k3s_version"], built["kubevirt"],
                                      next(row for row in health["nodes"] if row["name"] == node["name"]) if health else None,
                                      version_policy=built["version_policy"], combination=built.get("combination")),
              # VMs inside these VMs need the host's CPU as it is, virtualisation
              # included - where the host allows nesting. Without it KubeVirt in
              # the cluster emulates.
              **({"cpu_model": "host-passthrough"} if built["kubevirt"] else {}),
              "labels": {LABEL: built["name"], ROLE: node["role"]},
              # Its console kept as a log, so the job's Log shows the install.
              "log_console": True,
              "ipam_note": f"k3s cluster {built['name']}, {node['role']}"}
        # Resolute minimal disks are UEFI/GPT images, unlike the old BIOS default.
        if vm["image_url"] == UBUNTU:
            vm["hardware"] = {"firmware": "uefi", "secure_boot": False}
        if (cfg.get("macs") or {}).get(node["name"]):
            vm["mac"] = cfg["macs"][node["name"]]
        configs.append(vm)
    return {"namespace": ns, "plan": built, "configs": configs, **({"guest_health": health} if health else {})}


def commit(prepared, ops, *, create_one, review, send, before_node=None):
    """Journal before writes; stop on uncertainty and retain every partial VM.

    Only reviewed dispatch builds a batch: every write goes through the job's
    resource writer, so a refused create's clean-up is on record too.
    Only public resource identities/phase information enter the operation.
    Request bodies, login passwords and join tokens remain in memory only.
    before_node is the fresh batch-admission hook, not an automatic retry.
    """
    ns, built = prepared["namespace"], prepared["plan"]
    if (not built["nodes"] or len(built["nodes"]) != len(prepared["configs"]) or
            any(node["name"] != cfg.get("name") or cfg.get("namespace") != ns
                for node, cfg in zip(built["nodes"], prepared["configs"]))):
        raise ValueError("The prepared batch of VMs is incomplete or inconsistent, so nothing was created")
    token = review.get("capacity_token") if isinstance(review, dict) else None
    if not isinstance(token, str) or not token or not callable(send) or not callable(create_one):
        raise ValueError("Reviewed VM batch requires its approval and resource writer")
    journal = {"dispatch_protocol": 2, "writes": [], "review_digest": hashlib.sha256(token.encode()).hexdigest(),
               "review_expires": int(token.split(".", 1)[0])}
    operation = ops.start("k3s-cluster", f"k3s cluster {built['name']}",
                          {"kind": "VirtualMachine", "name": built["nodes"][0]["name"], "namespace": ns}, "/vms",
                          {"namespace": ns, "name": built["name"], "nodes": copy.deepcopy(built["nodes"]),
                           "first": built["first"], "setup": built["setup"], "started": time.time(),
                           "phase": "provisioning", "phase_at": time.time(), "retain_resources": True,
                           "created": [], "attempted": "", **journal,
                           **({"guest_health": copy.deepcopy(prepared["guest_health"])} if prepared.get("guest_health") else {})},
                          "Checking batch before creating VMs")
    with VM_POWER.worker_lock(operation["id"], ops):
        writer = VM_WRITE.ResourceWriter(send, VM_WRITE.operation_recorder(ops, operation["id"]))
        return _commit_nodes(prepared, ops, operation, create_one, before_node, writer)


def _commit_nodes(prepared, ops, operation, create_one, before_node, writer):
    ns, built = prepared["namespace"], prepared["plan"]
    made = []
    for node, vm in zip(built["nodes"], prepared["configs"]):
        try:
            ops.record_phase(operation["id"], "provisioning", int(10 * len(made) / len(built["nodes"])),
                             f"Checking {node['name']} before creation", created=copy.deepcopy(made), attempted="")
            if before_node:
                before_node(vm, copy.deepcopy(made))
            # Persist the possible target before dispatch. A lost response is
            # not proof that this VM, its claims or its Secret were not made.
            ops.record_phase(operation["id"], "provisioning", int(10 * len(made) / len(built["nodes"])),
                             f"Creating {node['name']}. Waiting for Kubernetes to confirm it.", attempted=node["name"])
            result = create_one(copy.deepcopy(vm), send=writer)
            writer.check()  # ownership warnings cannot hide uncertain writes
            identity = (result or {}).get("vm_identity") or {}
            if (identity.get("namespace") != ns or identity.get("name") != node["name"] or
                    not identity.get("uid") or not identity.get("resourceVersion")):
                raise ValueError("VM creation identity was not returned")
            with ops.transaction() as t:
                current = next(row for row in t.items if row["id"] == operation["id"])
                receipts = [entry for entry in current["ref"]["writes"] if entry["resource"] == {
                    "apiVersion": "kubevirt.io/v1", "kind": "VirtualMachine", "namespace": ns, "name": node["name"]}]
                if (not receipts or receipts[-1]["phase"] != "accepted" or receipts[-1]["identity"] != {
                        key: identity[key] for key in ("uid", "resourceVersion")}):
                    raise ValueError("VM result does not match its verified creation receipt")
            made.append({"name": node["name"], "identity": identity})
            ops.record_phase(operation["id"], "provisioning", int(10 * len(made) / len(built["nodes"])),
                             f"Created {node['name']}. Its resources are kept.", created=copy.deepcopy(made), attempted="")
        except Exception as error:
            # Exception bodies can include a rejected Secret or cloud-init.
            # Persist safe diagnostics only, never the raw request/error body.
            message = (f"Stopped at {node['name']}. {len(made)} creation record{'' if len(made) == 1 else 's'} saved. "
                       "The resources are kept, including any that may not have been created. Check the job and VMs before trying again.")
            try:
                ops.record_phase(operation["id"], "failed", int(10 * len(made) / len(built["nodes"])),
                                 message, created=copy.deepcopy(made), failure_type=type(error).__name__)
            except Exception:
                # The preceding durable intent still names the possible write.
                pass
            raise ValueError(f"{message} Job {operation['id']}.") from None
    return ops.record_phase(operation["id"], "awaiting-ready", 10,
                            f"Created {len(made)} VMs. Waiting for them to start.", created=made, attempted="")


def status(item):
    """Reviewed guest verification, with compatibility for older stored jobs."""
    ref = item["ref"]
    waited = time.time() - float(ref.get("started") or time.time())
    names = [n["name"] for n in ref["nodes"]]
    if ref.get("phase") == "provisioning":
        if waited > START_LIMIT:
            return "failed", item.get("progress", 0), "Creating the VMs was not confirmed as finished. Any VMs, disks and Secrets already created are kept. Check them before a new review. Nothing was repeated."
        return "running", item.get("progress", 0), item.get("message") or "The VMs are being created. Anything already created is kept."
    if ref.get("phase") == "failed":
        return "failed", item.get("progress", 0), item.get("message") or "Creating the VMs stopped. Check the kept resources."
    if ref.get("dispatch_protocol") == 2 and ref.get("guest_health"):
        return HEALTH.status(item, kget, limit=START_LIMIT)
    running = 0
    for name in names:
        try:
            if ref.get("retain_resources"):
                receipt = next((row for row in ref.get("created") or [] if row["name"] == name), None)
                if not receipt:
                    return "failed", item.get("progress", 0), f"There is no creation record for {name}. Check the kept resources."
                vm = kget(f"/apis/kubevirt.io/v1/namespaces/{ref['namespace']}/virtualmachines/{urllib.parse.quote(name)}")
                if (vm.get("metadata") or {}).get("uid") != receipt["identity"]["uid"]:
                    return "failed", item.get("progress", 0), f"{name} was replaced, so the original batch is not confirmed ready"
            vmi = kget(f"/apis/kubevirt.io/v1/namespaces/{ref['namespace']}/virtualmachineinstances/"
                       f"{urllib.parse.quote(name)}")
            if ref.get("retain_resources"):
                owners = (vmi.get("metadata") or {}).get("ownerReferences") or []
                if not any(owner.get("controller") is True and owner.get("kind") == "VirtualMachine" and
                           owner.get("apiVersion") == "kubevirt.io/v1" and owner.get("name") == name and
                           owner.get("uid") == receipt["identity"]["uid"] for owner in owners):
                    continue
            running += (vmi.get("status") or {}).get("phase") == "Running"
        except Exception:
            pass
    first = ref["first"]
    if waited > START_LIMIT:
        return "failed", item.get("progress", 0), (
            f"After {int(waited // 60)} minutes the cluster is not up. Open {names[0]}'s console and read {LOG}. "
            "The usual causes are that the VMs cannot reach the internet from the LAN network, or that an address is already in use.")
    if running < len(names):
        return "running", 10 + int(40 * running / len(names)), f"{running} of {len(names)} VMs running"
    if not _answers(first, 6443):
        return "running", 60, f"VMs running. Installing k3s on {names[0]} ({first}), which takes a few minutes."
    if ref.get("dispatch_protocol") == 2:
        # A listener is not authenticated guest-cluster readiness. Retain the
        # journal for explicit inspection until authenticated checks exist.
        return "running", 80, "The VMs are running and the API port answers. The new cluster's identity, readiness and quorum are not checked. Check the batch outcome. Nothing is repeated."
    if ref.get("setup") == "k3s":
        return "succeeded", 100, (f"k3s answers at https://{first}:6443. The kubeconfig is "
                                  f"/etc/rancher/k3s/k3s.yaml on {names[0]}. The login is ubuntu with the password set when the cluster was created.")
    if not _answers(first, 8088):
        return "running", 80, f"k3s is up. Installing {'Longhorn and ' if ref.get('setup') == 'homestead' else ''}Homestead inside it."
    return "succeeded", 100, (f"The cluster is up, and its Homestead answers at http://{first}:8088. Open it and "
                              "create the first account there. The VMs' login is ubuntu with the password set when the cluster was created.")


def register(ops):
    """The job store's entry for a k3s cluster made from VMs (#622)."""
    ops.RESOLVERS["k3s-cluster"] = status
