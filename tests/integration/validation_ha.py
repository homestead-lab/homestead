"""Three independent disposable k3s servers on a private libvirt NAT network."""
import json
import os
import pathlib
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager

import validation_vm as vm


def command(*args):
    subprocess.run(["sudo", *args], check=True)


def stop(process):
    process.terminate()
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


@contextmanager
def cluster(work, args, prefix):
    with tempfile.TemporaryDirectory(prefix=prefix + "-", dir=work) as tmp, ExitStack() as stack:
        root = pathlib.Path(tmp)
        net = "hs-validation"
        bridge = "hsvalbr0"
        gateway = "192.168.86.1"
        xml = root / "network.xml"
        xml.write_text(f"<network><name>{net}</name><bridge name='{bridge}'/><forward mode='nat'/>"
                       f"<ip address='{gateway}' netmask='255.255.255.0'/></network>")
        command("virsh", "-c", "qemu:///system", "net-create", str(xml))
        stack.callback(command, "virsh", "-c", "qemu:///system", "net-destroy", net)
        guests = []
        for i in range(1, 4):
            tap = f"hsval{i}"
            command("ip", "tuntap", "add", "dev", tap, "mode", "tap", "user", str(os.getuid()))
            stack.callback(command, "ip", "link", "delete", tap)
            command("ip", "link", "set", tap, "master", bridge)
            command("ip", "link", "set", tap, "up")
            name = f"node-{i}"
            directory = root / name
            directory.mkdir()
            network = {"name": name, "gateway": gateway, "tap": tap, "address": f"192.168.86.{10+i}",
                       "mac": f"52:54:00:86:00:0{i}", "memory": 4608 if i == 1 else 3584}
            process, guest = vm.boot(directory, args.release, args.kernel, args.sysctl, work / f"{args.release}.img",
                                     work / f"{prefix}-{name}-console.log", network, getattr(args, "boot_selection", ""))
            stack.callback(stop, process)
            guests.append(guest)
        for guest in guests:
            guest.wait_ssh(900)
        yield guests


def storage_path(leader):
    query = "-n longhorn-system get settings.longhorn.io default-data-path -o jsonpath='{.value}'"
    leader.kubectl("-n longhorn-system wait --for=create settings.longhorn.io/default-data-path --timeout=300s",
                   timeout=320)
    path = leader.kubectl(query).strip()
    if path not in ("/mnt/longhorn-os", "/var/lib/longhorn"):
        raise ValueError("The first server did not report a storage folder supported by the join installer.")
    return path


def members(guests, desired, host_info):
    leader = guests[0]
    nodes = json.loads(leader.kubectl("get nodes -o json"))["items"]
    by_address = {g.address: g for g in guests}
    if len(nodes) != 3:
        raise RuntimeError("waiting for three control-plane nodes")
    result = []
    for node in nodes:
        meta, status = node["metadata"], node["status"]
        labels = meta["labels"]
        addresses = [r["address"] for r in status["addresses"] if r["type"] == "InternalIP"]
        addr = next((a for a in addresses if a in by_address), None)
        if (not addr or not all("node-role.kubernetes.io/" + role in labels for role in ("control-plane", "etcd"))
                or not any(c["type"] == "Ready" and c["status"] == "True" for c in status["conditions"])):
            raise RuntimeError("waiting for the three Ready embedded-etcd servers")
        guest = by_address.pop(addr)
        info = status["nodeInfo"]
        machine, boot = guest.ssh("cat /etc/machine-id /proc/sys/kernel/random/boot_id").split()
        host = host_info(guest, desired)
        if machine != info["machineID"] or boot != info["bootID"]:
            raise RuntimeError(f"{meta['name']} has not reported its current machine and boot IDs")
        if host != desired["host"]:
            changed = [f"{key} expected {desired['host'].get(key)}, observed {host.get(key)}"
                       for key in sorted(host.keys() | desired["host"].keys()) if host.get(key) != desired["host"].get(key)]
            raise RuntimeError(f"{meta['name']} host mismatch: " + ", ".join(changed))
        if info["kubeletVersion"] != desired["parts"]["k3s"]:
            raise RuntimeError(f"{meta['name']} expected kubelet {desired['parts']['k3s']}, observed {info['kubeletVersion']}")
        result.append({"name": meta["name"], "uid": meta["uid"], "address": addr, "host": host,
                       "role": "server", "ready": True, "machine_id": machine, "boot_id": boot,
                       "kubelet": info["kubeletVersion"]})
    return result


def reboot(guests):
    boots = [g.ssh("cat /proc/sys/kernel/random/boot_id").strip() for g in guests]
    if not all(boots) or len(set(boots)) != len(guests):
        raise ValueError("missing distinct pre-restart boot IDs")
    def reset(guest):
        try:
            guest.ssh("sudo sh -c 'echo 1 > /proc/sys/kernel/sysrq; echo b > /proc/sysrq-trigger'", timeout=20, check=False)
        except subprocess.TimeoutExpired:
            pass
    with ThreadPoolExecutor(max_workers=len(guests)) as pool:
        list(pool.map(reset, guests))
    for guest, previous in zip(guests, boots):
        guest.wait("a new boot after the unclean restart", lambda: vm.new_boot(guest, previous), 900)
