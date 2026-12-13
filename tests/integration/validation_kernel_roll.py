"""Install one exact Ubuntu kernel at a time in disposable single-node and HA rehearsals."""
import json
import shlex
import uuid

import validation_checks as checks
import validation_vm as vm


def boot_selection(abi):
    import homestead_kernel_hold
    return "sh -c " + shlex.quote(homestead_kernel_hold.boot_script(abi)) + " | grep -q '^SET '"


def stage(machine, host, abi, revision):
    # Use the trusted rehearsal checkout's current host-update protocol, including when the
    # workload under test is a previously published Homestead image.
    import homestead_kernel_hold
    installed = machine.ssh(
        """dpkg-query -W -f='${db:Status-Status} ${Package}=${Version}\\n' 'linux-headers-*' 'linux-modules-extra-*' 'linux-image-*' """
        """2>/dev/null | awk '$1 == "installed" { print $2 }'"""
    ).splitlines()
    facts = {"id": host["os"], "version": host["release"], "arch": host["arch"],
             "package_manager": "apt", "kernel": host["kernel"], "kernels": installed}
    command = homestead_kernel_hold.install_command(facts, {"kernel": abi, "version": revision})
    if not command:
        raise ValueError("the production kernel staging command does not support this observed host")
    machine.ssh("sudo apt-get update -qq && sudo sh -ec " + shlex.quote(command), timeout=900)


def snapshot(leader, machines, expected, host_info, query):
    seen = {}
    def read():
        nodes = json.loads(leader.kubectl("get nodes -o json"))["items"]
        if len(nodes) != len(machines):
            return "waiting for the expected nodes"
        current = {}
        for node in nodes:
            meta, status = node["metadata"], node["status"]
            if not any(c["type"] == "Ready" and c["status"] == "True" for c in status["conditions"]):
                return f"{meta['name']} is not Ready"
            if len(machines) == 1:
                key = "single-node"
            else:
                if not all("node-role.kubernetes.io/" + r in meta["labels"] for r in ("control-plane", "etcd")):
                    return "waiting for an embedded-etcd server"
                key, = [a["address"] for a in status["addresses"] if a["type"] == "InternalIP" and a["address"] in machines]
            machine, (spec, pin) = machines[key], expected[key]
            info = status["nodeInfo"]
            machine_id, boot_id = machine.ssh("cat /etc/machine-id /proc/sys/kernel/random/boot_id").split()
            host = host_info(machine, spec)
            if (machine_id != info["machineID"] or boot_id != info["bootID"] or host != spec["host"]
                    or info["kernelVersion"] != host["kernel"]):
                return f"{meta['name']} has not reported its new boot and kernel"
            current[key] = dict(uid=meta["uid"], ready=True, boot_id=boot_id, machine_id=machine_id, host=host,
                                package=query(machine, pin)["single-node"])
        if current.keys() != machines.keys():
            return "waiting for all independent machines"
        seen.update(current)
        return True
    leader.wait("all expected kernels and Ready hosts", read, 1200)
    return seen


def ha_storage_class(leader):
    source = json.loads(leader.kubectl("get storageclass longhorn -o json"))
    if source["provisioner"] != "driver.longhorn.io":
        raise ValueError("the HA rehearsal requires a Longhorn storage class")
    name = "kernel-rehearsal-ha"
    checks.resource(leader, {"apiVersion": "storage.k8s.io/v1", "kind": "StorageClass", "metadata": {"name": name},
                             "provisioner": source["provisioner"], "parameters": source.get("parameters", {}) | {"numberOfReplicas": "2"}})
    return name


def volumes(leader, ha):
    result = {}
    for mode in ("rwo", "rwx"):
        ns = "-n longhorn-system get "
        def ready():
            # The first API read can race a leader election after a reboot.
            # Use the same bounded wait as the remaining storage checks.
            pv = leader.kubectl(f"get pvc edge-{mode} --request-timeout=10s -o jsonpath='{{.spec.volumeName}}'",
                                timeout=20).strip()
            if not pv:
                raise ValueError(f"edge-{mode} has no bound volume")
            volume = json.loads(leader.kubectl(ns + "volumes.longhorn.io " + shlex.quote(pv) + " -o json"))
            selector = " -l longhornvolume=" + shlex.quote(pv) + " -o json"
            engines = json.loads(leader.kubectl(ns + "engines.longhorn.io" + selector))["items"]
            replicas = json.loads(leader.kubectl(ns + "replicas.longhorn.io" + selector))["items"]
            live = [e for e in engines if e["status"].get("currentState") == "running" and e["spec"].get("active", True)]
            if len(live) != 1:
                state = volume["status"].get("state", "unknown")
                return f"{pv} is {state}, found {len(live)} active engines among {len(engines)}, expected one"
            modes = live[0]["status"].get("replicaModeMap") or {}
            nodes = sorted({r["spec"]["nodeID"] for r in replicas if modes.get(r["metadata"]["name"]) == "RW"
                            and not r["spec"].get("failedAt") and r["status"].get("currentState") == "running"})
            desired = volume["spec"]["numberOfReplicas"]
            if volume["status"].get("robustness") != "healthy" or len(nodes) != desired or desired < (2 if ha else 1):
                return f"waiting for complete independent {mode} copies ({len(nodes)}/{desired})"
            result[mode] = {"uid": volume["metadata"]["uid"], "copies": nodes, "desired": desired}
            return True
        leader.wait(f"healthy {mode} storage and complete copies", ready, 900)
    return result


def witness(machines, node):
    # k3s embeds etcd in its service. Stop one server and exercise consensus through both survivors.
    inactive = 'test "$(systemctl is-active k3s)" = inactive'
    machines[node].ssh("sudo systemctl stop k3s && " + inactive, timeout=180)
    writer, reader = [k for k in machines if k != node]
    nonce = uuid.uuid4().hex
    name = "rolling-quorum-" + nonce
    configmap = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name}, "data": {"nonce": nonce}}
    evidence = dict(offline=node, writer=writer, reader=reader, nonce=nonce)
    # Keep the same object across retries if the leader election loses the response to a committed write.
    def write():
        saved = json.loads(machines[writer].kubectl("apply --server-side -f - -o json --request-timeout=10s",
                                                    input_text=json.dumps(configmap), timeout=20))
        if not saved["metadata"].get("uid") or saved["data"]["nonce"] != nonce:
            raise ValueError("the writing API server did not confirm the quorum write")
        evidence["uid"] = saved["metadata"]["uid"]
        return True
    def read():
        observed = json.loads(machines[reader].kubectl(f"get configmap {name} -o json --request-timeout=10s", timeout=20))
        if observed["metadata"]["uid"] != evidence["uid"] or observed["data"]["nonce"] != nonce:
            raise ValueError("surviving API servers did not agree on the committed quorum write")
        evidence["read_nonce"] = observed["data"]["nonce"]
        return True
    machines[writer].wait("the surviving writer to commit the quorum marker", write, 120, every=5)
    machines[reader].wait("the other surviving server to read the quorum marker", read, 120, every=5)
    machines[node].ssh(inactive, timeout=20)
    machines[reader].kubectl(f"delete configmap {name} --request-timeout=10s", timeout=20)
    return evidence


def run(guest, members, trial, marker, steps, host_info, query):
    src, dst = trial["source"], trial["target"]
    old = "linux-image-" + src["host"]["kernel"] + "=" + trial["kernel"]["from_version"]
    abi, revision = dst["host"]["kernel"], trial["kernel"]["to_version"]
    new = "linux-image-" + abi + "=" + revision
    machines = {g.address: g for g in members} if members else {"single-node": guest}
    expected = dict.fromkeys(machines, (src, old))
    for node, machine in machines.items():
        before = snapshot(guest, machines, expected, host_info, query)
        step = {"node": node, "before": before, "storage_before": volumes(guest, bool(members))}
        steps.append(step)
        stage(machine, before[node]["host"], abi, revision)
        if members:
            step["quorum"] = witness(machines, node)
        machine.ssh("sudo systemctl reboot", check=False)
        machine.wait("host to complete its kernel reboot", lambda: vm.new_boot(machine, before[node]["boot_id"]), 900)
        if members:
            machine.wait("the rebooted server's local Kubernetes API to be ready",
                         lambda: machine.kubectl("--server=https://127.0.0.1:6443 --request-timeout=10s get --raw=/readyz",
                                                 timeout=20).strip() == "ok", 900)
        expected[node] = (dst, new)
        step["after"] = snapshot(guest, machines, expected, host_info, query)
        step["storage_after"] = volumes(guest, bool(members))
        checks.read_holders(guest, marker, "edge", step.setdefault("volumes", {}))
        if members:
            # The API and both test volumes can recover before Homestead.
            # Do not interrupt the next server while the app is unavailable.
            def app_ready():
                step["homestead_pod"] = vm.homestead_pod(guest)
                return True
            guest.wait(f"Homestead to return after rebooting {node}", app_ready, 1200)
            vm.log(f"Homestead ready on {step['homestead_pod']} after rebooting {node}")
