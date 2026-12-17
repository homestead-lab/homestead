"""The Architecture page's picture: which nodes hold each volume's copies,
which workloads and VMs use those volumes, and the ports and VIPs that reach
them - read from the cluster as it is now."""
import homestead_app_links as APP_LINKS
import homestead_kube_metrics as KUBE_METRICS
import homestead_hardware as HW
import homestead_longhorn_jobs as JOBS
import homestead_names as NAMES
import homestead_network_inventory as INV
import homestead_cache as CACHE
import homestead_routes
import homestead_start_order as START_ORDER
import homestead_vms as VMS
import homestead_vm_edit as VM_EDIT

# server.py's: the Kubernetes read, the namespaces that are the platform's
# own, a workload's logo, the copy count of a volume part-way through a move,
# and its readers of quantities and timestamps.
kget = None
SYS_NS = set()
display_icon = lambda annotations: ""
moving_copy = lambda volume: 0
parse_cpu = parse_mem = lambda value: 0
age_secs = lambda timestamp: 0


def bind(_kget, sys_ns, _display_icon, _moving_copy, _parse_cpu, _parse_mem, _age_secs):
    global kget, SYS_NS, display_icon, moving_copy, parse_cpu, parse_mem, age_secs
    kget, SYS_NS = _kget, sys_ns
    display_icon, moving_copy = _display_icon, _moving_copy
    parse_cpu, parse_mem, age_secs = _parse_cpu, _parse_mem, _age_secs


def _flow_owner(pod):
    """The name of what a pod runs for, or None for a pod a Job made.

    A Deployment's pods belong to a ReplicaSet named after it plus the pod
    template's hash, so the Deployment is found without reading ReplicaSets.
    Only a pod no controller owns - a bare pod, or a static one its node
    mirrors - falls back to its app label or its own name: guessing from the
    name made shared-postgres-0 into "shared" and gave every CronJob a card
    of its own."""
    meta = pod.get("metadata") or {}
    labels = meta.get("labels") or {}
    owner = next((o for o in meta.get("ownerReferences") or [] if o.get("controller")),
                 None) or next(iter(meta.get("ownerReferences") or []), None)
    if owner:
        kind, name = owner.get("kind"), owner.get("name") or ""
        if kind == "Job":
            return None
        if kind == "ReplicaSet":
            # Argo Rollouts names its ReplicaSets the same way, with its own label.
            suffix = "-" + (labels.get("pod-template-hash") or labels.get("rollouts-pod-template-hash") or "")
            return name[:-len(suffix)] if suffix != "-" and name.endswith(suffix) else name
        if name and kind != "Node":
            return name
    return labels.get("app") or meta.get("name", "")


def _flow_jobs(vol_by_pvc=None):
    """Scheduled jobs outside the system namespaces, for their own lane on the
    architecture page: a run is brief, so as cards among the apps they crowded
    them out and a failed run looked like a healthy one. Each keeps the
    volumes it mounts, so a volume only a backup job uses is not taken for
    one nothing uses."""
    try:
        crons = kget("/apis/batch/v1/cronjobs").get("items", [])
    except Exception:
        return []
    out = []
    for cron in crons:
        meta, spec, status = cron.get("metadata") or {}, cron.get("spec") or {}, cron.get("status") or {}
        if meta.get("namespace") in SYS_NS or NAMES.label_of(meta, "task"):
            continue
        pod_spec = (((spec.get("jobTemplate") or {}).get("spec") or {}).get("template") or {}).get("spec") or {}
        claims = sorted({(v.get("persistentVolumeClaim") or {}).get("claimName")
                         for v in pod_spec.get("volumes") or []} - {None, ""})
        out.append({
            "id": f"j:{meta['namespace']}/{meta['name']}", "name": meta["name"], "ns": meta["namespace"],
            "schedule": spec.get("schedule", ""), "time_zone": spec.get("timeZone") or "",
            "suspended": bool(spec.get("suspend")), **JOBS.cron_run_state(status),
            "claims": [{"pvc": c, "vid": ((vol_by_pvc or {}).get(c) or {}).get("id", "")} for c in claims],
        })
    return sorted(out, key=lambda j: (j["ns"], j["name"]))


def get_flow2():
    """Architecture view: node(replica copies) -> volume -> workload(+ports) -> VIP."""
    pods = [p for p in kget("/api/v1/pods").get("items", [])
            if p["metadata"]["namespace"] not in SYS_NS
            # File browsers, import/copy jobs and the other short-lived pods
            # Homestead creates are implementation details, not architecture.
            # The task label is shared by all of those helpers and survives a
            # rename, unlike matching one current name such as
            # homestead-files-*.
            and not NAMES.label_of(p.get("metadata") or {}, "task")]
    svcs = [s for s in kget("/api/v1/services").get("items", [])
            if s["metadata"]["namespace"] not in SYS_NS]
    try:
        lhvols = kget("/apis/longhorn.io/v1beta2/volumes").get("items", [])
    except Exception:
        lhvols = []
    try:
        lhreps = kget("/apis/longhorn.io/v1beta2/replicas").get("items", [])
    except Exception:
        lhreps = []
    try:
        vmis = kget("/apis/kubevirt.io/v1/virtualmachineinstances").get("items", [])
    except Exception:
        vmis = []
    try:
        vms = kget("/apis/kubevirt.io/v1/virtualmachines").get("items", [])
    except Exception:
        vms = []
    try:
        deps = {(d["metadata"]["namespace"], d["metadata"]["name"]): d
                for d in kget("/apis/apps/v1/deployments").get("items", [])}
    except Exception:
        deps = {}
    dep_meta = {key: d["metadata"].get("annotations", {}) or {} for key, d in deps.items()}
    # Which app uses which, from names found in settings and ConfigMaps (no values).
    links = APP_LINKS.cached_links(kget)

    # --- volumes, keyed by their PVC name where possible
    vols, vol_by_pvc = [], {}
    for v in lhvols:
        st = v.get("status", {}) or {}
        ks = st.get("kubernetesStatus", {}) or {}
        pvc = ks.get("pvcName") or ""
        vid = v["metadata"]["name"]
        entry = {
            "id": "v:" + vid, "name": pvc or vid[:18], "raw": vid, "pvc": pvc,
            "replicas": moving_copy(v) or v.get("spec", {}).get("numberOfReplicas", 0),
            "robustness": "healthy" if moving_copy(v) else st.get("robustness", "unknown"),
            "state": st.get("state", ""),
            "size_gb": round(int(v.get("spec", {}).get("size", 0) or 0) / 1024**3, 1),
            "attached": st.get("currentNodeID", ""),
        }
        vols.append(entry)
        if pvc:
            vol_by_pvc[pvc] = entry

    # --- replica copies grouped by node
    nodes = {}
    for r in lhreps:
        sp = r.get("spec", {}) or {}
        nid, vn = sp.get("nodeID"), sp.get("volumeName")
        if not nid or not vn:
            continue
        v = next((x for x in vols if x["raw"] == vn), None)
        nodes.setdefault(nid, []).append({
            "vol": v["name"] if v else vn[:16], "vid": "v:" + vn,
            "running": (r.get("status", {}) or {}).get("currentState") == "running",
        })
    if not nodes:  # fallback when replica CRs are unreadable
        for v in vols:
            if v["attached"]:
                nodes.setdefault(v["attached"], []).append(
                    {"vol": v["name"], "vid": v["id"], "running": True})

    # --- ports & VIPs per app. The address a Service asks for, not only the
    # one it carries: a VIP kube-vip answers for but the Service lost is where
    # the app is meant to be, and the page says why it is not reachable there.
    try:
        network = homestead_routes.cached("network", 5, INV.inventory)
    except Exception:
        network = {}
    places = network.get("addresses") or {"nodes": [], "addresses": []}
    wanted = {(row["namespace"], row["name"]): (row.get("requested_ips") or row.get("assigned_ips") or [None])[0]
              for row in network.get("services") or [] if row.get("type") == "LoadBalancer"}

    def address_of(s):
        ing = s.get("status", {}).get("loadBalancer", {}).get("ingress", []) or []
        return wanted.get((s["metadata"]["namespace"], s["metadata"]["name"])) or (ing[0].get("ip") if ing else None)

    app_services, vips = [], {}
    for s in svcs:
        app = (s["spec"].get("selector") or {}).get("app")
        if not app:
            continue
        vip = address_of(s)
        app_services.append((s, [{"port": prt.get("port"), "name": prt.get("name") or "tcp", "vip": vip}
                                 for prt in s["spec"].get("ports", []) or []]))
        for prt in s["spec"].get("ports", []) or []:
            if vip:
                vips.setdefault(vip, []).append({"port": prt.get("port"), "app": app})

    def app_ports(ns, labels):
        """An app's ports: each Service in its namespace whose whole selector
        its pods match. Two controllers can share an app label - a web part
        and a worker - and only the one the Service selects is reached."""
        return [rec for s, recs in app_services if s["metadata"]["namespace"] == ns
                and all(labels.get(k) == v for k, v in (s["spec"].get("selector") or {}).items())
                for rec in recs]

    def vm_ports(ns, name, labels):
        """A VM's ports: those of each Service in its namespace that selects
        it - by the labels on its pods, such as Harvester's vmName - and not
        by app, which is how a container's are found."""
        out = []
        for s in svcs:
            selector = s["spec"].get("selector") or {}
            if (s["metadata"]["namespace"] != ns or not selector or "app" in selector
                    or any(labels.get(k) != v for k, v in selector.items())):
                continue
            vip = address_of(s)
            for prt in s["spec"].get("ports", []) or []:
                out.append({"port": prt.get("port"), "name": prt.get("name") or "tcp", "vip": vip})
                if vip:
                    vips.setdefault(vip, []).append({"port": prt.get("port"), "app": name})
        return out

    # --- per-pod live metrics for the architecture cards: the background
    # reading, with its state, never metrics-server itself (#906, #928)
    metric_items, metrics_state = KUBE_METRICS.read("pods", kget)
    try:
        pmet = {}
        for m in metric_items:
            c = sum(parse_cpu(x.get("usage", {}).get("cpu")) for x in m.get("containers", []))
            mm = sum(parse_mem(x.get("usage", {}).get("memory")) for x in m.get("containers", []))
            pmet[(m["metadata"]["namespace"], m["metadata"]["name"])] = (c, mm)
    except Exception:
        pmet = {}

    # --- workloads: one card per controller, from the pods running for it.
    # A pod that has finished - a CronJob's last run, a completed Job - is no
    # longer part of what the cluster runs; scheduled jobs are listed apart.
    # Running pods come first so a card shows where its app runs now.
    seen, wls, launchers = set(), [], {}
    hardware_definitions = HW.features()    # one read for every pod, not one each (#977)
    for p in sorted(pods, key=lambda p: p["status"].get("phase") != "Running"):
        labels = p["metadata"].get("labels", {}) or {}
        # A VM runs in a virt-launcher pod; it is shown as the VM, below, not
        # as a container - and every VM's launcher is not one app.
        if labels.get("kubevirt.io") or labels.get("vm.kubevirt.io/name"):
            if labels.get("kubevirt.io") == "virt-launcher" and p["status"].get("phase") == "Running":
                launchers[(p["metadata"]["namespace"], labels.get("vm.kubevirt.io/name")
                           or labels.get("kubevirt.io/domain", ""))] = p
            continue
        if p["status"].get("phase") in ("Succeeded", "Failed"):
            continue
        name = _flow_owner(p)
        if not name:
            continue
        ns = p["metadata"]["namespace"]
        if (ns, name) in seen:
            continue
        seen.add((ns, name))
        claims = []
        for vol in p["spec"].get("volumes", []) or []:
            cn = (vol.get("persistentVolumeClaim") or {}).get("claimName")
            if cn:
                claims.append({"pvc": cn, "vid": vol_by_pvc[cn]["id"] if cn in vol_by_pvc else ""})
        cu, mu = pmet.get((ns, p["metadata"]["name"]), (0, 0))
        wls.append({
            "id": f"w:{ns}/{name}", "name": name, "kind": "container",
            "node": p["spec"].get("nodeName", ""),
            "phase": p["status"].get("phase", ""),
            "uptime": age_secs(p["status"].get("startTime")),
            "cpu": round(cu, 3), "mem_mb": round(mu / 1048576, 1),
            "ns": ns,
            "image": (p["spec"].get("containers") or [{}])[0].get("image", ""),
            "icon": display_icon(dep_meta.get((ns, name), {})),
            "hardware": HW.workload_features(p["spec"], dep_meta.get((ns, name), {}), hardware_definitions),
            "gpu": any("dri" in (m.get("mountPath") or "")
                       for c in p["spec"].get("containers", []) for m in (c.get("volumeMounts") or [])),
            "claims": claims, "ports": app_ports(ns, labels),
            # Starts after (#746): the apps it starts after, drawn as arrows.
            "after": START_ORDER.flow_after(deps.get((ns, name))),
            "uses": APP_LINKS.flow_uses(links, ns, name),
        })
    # --- virtual machines, running or not: a stopped VM's disks are still here
    vmi_by = {(v["metadata"]["namespace"], v["metadata"]["name"]): v for v in vmis}
    known = [(v, vmi_by.get((v["metadata"]["namespace"], v["metadata"]["name"]), {})) for v in vms]
    named = {(v["metadata"]["namespace"], v["metadata"]["name"]) for v in vms}
    # An instance made without a VirtualMachine is shown by itself.
    known += [({"metadata": v["metadata"], "spec": {"template": {"metadata": {"labels": (v["metadata"].get("labels") or {})},
                                                                "spec": v.get("spec") or {}}}}, v)
              for key, v in vmi_by.items() if key not in named]
    for vm, vmi in known:
        ns, nm = vm["metadata"]["namespace"], vm["metadata"]["name"]
        if ns in SYS_NS:
            continue
        # Its disks as it runs now (hot-plugged ones too), else as defined.
        volumes = ((vmi.get("spec") or {}).get("volumes")
                   or (((vm.get("spec") or {}).get("template") or {}).get("spec") or {}).get("volumes") or [])
        addresses = [a for i in (vmi.get("status") or {}).get("interfaces") or []
                     for a in (i.get("ipAddresses") or [i.get("ipAddress")]) if a and ":" not in a]
        row = {"disks": [{"claim": VM_EDIT._volume_claim(v)} for v in volumes], "ip": addresses[0] if addresses else "",
               "status": VMS._status(vm, vmi), "node": (vmi.get("status") or {}).get("nodeName", ""),
               "running": (vmi.get("status") or {}).get("phase") == "Running"}
        launcher = launchers.get((ns, nm))
        cu, mu = pmet.get((ns, launcher["metadata"]["name"]), (0, 0)) if launcher else (0, 0)
        pod_labels = dict((launcher or {}).get("metadata", {}).get("labels") or {})
        pod_labels.update(((vm.get("spec") or {}).get("template") or {}).get("metadata", {}).get("labels") or {})
        wls.append({
            "id": "w:vm-" + nm, "name": nm, "kind": "vm", "ns": ns,
            "node": row.get("node") or (vmi.get("status") or {}).get("nodeName", ""),
            "phase": (vmi.get("status") or {}).get("phase", "") or "Stopped",
            "state": str(row.get("status") or ""),
            "running": bool(row.get("running")), "ip": row.get("ip", ""),
            "uptime": age_secs((launcher or {}).get("status", {}).get("startTime")) if launcher else 0,
            "cpu": round(cu, 3), "mem_mb": round(mu / 1048576, 1),
            "image": "", "icon": "", "gpu": False, "hardware": [],
            "claims": [{"pvc": d["claim"], "vid": vol_by_pvc[d["claim"]]["id"] if d["claim"] in vol_by_pvc else ""}
                       for d in row.get("disks") or [] if d.get("claim")],
            "ports": vm_ports(ns, nm, pod_labels), "uses": [],
        })

    # Every node, with its own addresses and the VIPs it answers for - a node
    # holding no replica still holds addresses.
    place = {row["ip"]: row for row in places["addresses"]}
    hosts = {row["name"]: row for row in places["nodes"]}
    names = sorted(set(nodes) | set(hosts))
    return {
        "nodes": [{"id": "n:" + k, "name": k, "copies": sorted(nodes.get(k, []), key=lambda x: x["vol"]),
                   "ips": (hosts.get(k) or {}).get("ips", []), "vips": (hosts.get(k) or {}).get("vips", [])}
                  for k in names],
        "volumes": sorted(vols, key=lambda x: x["name"]),
        "workloads": sorted(wls, key=lambda x: x["name"]),
        "jobs": _flow_jobs(vol_by_pvc),
        "vips": [{"id": "i:" + ip, "ip": ip, "ports": sorted(p, key=lambda x: x["port"]),
                  "kind": (place.get(ip) or {}).get("kind", "vip"), "node": (place.get(ip) or {}).get("node", ""),
                  "state": (place.get(ip) or {}).get("state", "ok"), "reason": (place.get(ip) or {}).get("reason", "")}
                 for ip, p in sorted(vips.items(), key=lambda item: (
                     (place.get(item[0]) or {}).get("kind") != "node",
                     tuple(int(x) if x.isdigit() else 999 for x in item[0].split("."))))],
        "metrics": metrics_state,
        "uses_state": APP_LINKS.uses_state(links),
    }


def _network_forgotten(keys):
    if "network" in keys:
        CACHE.forget_where(lambda key: key == "flow2")


def _network_popped(key, when):
    # On the popping thread, maybe under the cache's lock (the VIP loop):
    # the pop takes that lock again, which is safe: it is re-entrant and
    # this is the thread that holds it (#1734).
    if key == "network":
        CACHE._cache.pop("flow2", None)


# The picture is built from the addresses' reading (above): a change that
# drops that reading drops the picture too, or a refresh between the two
# would keep the old addresses for PAGE_SECONDS (#978).
CACHE.on_forget(_network_forgotten)
CACHE.on_pop(_network_popped)


def view():
    """The picture, kept as long as the main pages under server.py's key
    "flow2": a write to an app, a Service or a volume drops it
    (homestead_kube.SHOWN_KEYS), as does a VIP's change (#978)."""
    return homestead_routes.cached("flow2", homestead_routes.PAGE_SECONDS, get_flow2)


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("GET", "/api/flow"): ("viewer", lambda request: view()),
}
