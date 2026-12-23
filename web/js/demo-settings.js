/* The demo's answers for settings: /api/settings, /api/auth/*, /api/setup*, /api/agents/*,
   /api/config/*, /api/mqtt/*, /api/addons*. Loaded after demo.js (see there). */
(function (D) {
  if (!D) return;
  const { DEMO_RELEASE, demoPlatform, responses, ago } = D;
  Object.assign(responses, {
    "/api/auth/state": { setup: false, user: "demo", role: "admin", remember: true,
      session_started: Math.floor(Date.now() / 1000) - 86400 * 3,
      session_expires: Math.floor(Date.now() / 1000) + 86400 * 27,
      session_max_days: 90 },
    "/api/settings": { thresholds: { cpu: { warning: 70, critical: 88 }, memory: { warning: 70, critical: 88 }, disk: { warning: 75, critical: 90 }, temperature: { warning: 70, critical: 85 } }, smart: { temperature: { warning: 55, critical: 65 }, reallocated_warning: 1, pending_replace: 2, uncorrectable_critical: 1, notify_failures: true }, updates: { policy: "approval_required", notify_available: true, notify_failures: true, maintenance: { days: [0, 1, 2, 3, 4, 5, 6], start: "02:00", duration_minutes: 120 } }, placement: { rebalance: "suggest", mode: "standby", standby_nodes: ["harvester-node3"] }, site_name: "Main site", mcp: { enabled: true }, metrics: { enabled: false }, restore_swap: { keep_days: 7 },
      audit: { file: true },
      info: { version: DEMO_RELEASE, namespace: "lab", storage_class: "longhorn-r2", vip: "192.0.2.242",
        kubernetes: "v1.32.4+rke2r1",
        node_probe: { state: "updated", detail: "homestead-nodeprobe updated to this release's scripts" },
        permissions: { state: "current", detail: "homestead has everything this release uses" } } },
    "/api/addons/nfs/remove": { ok: true, detail: "NFS server removed. Export settings and PVCs were kept." },
    "/api/mqtt": (url, init) => init?.method === "POST" ? { ok: true } : {
      enabled: true, host: "192.0.2.177", port: 1883, tls: false, username: "", has_password: false, base: "harvester",
      discovery: "homeassistant", interval: 60, device_name: "Harvester Cluster", model: "Harvester",
      control: true, controlled: ["vm:vms/win11", "app:lab/frigate"],
      sensors: { cluster: 15, node: 9 },
      status: { state: "publishing", detail: "publishing to 192.0.2.177:1883 every 60s", last_publish: Math.floor(Date.now() / 1000) - 20, published: 3120, error: "" } },
    "/api/mqtt/test": { ok: true, detail: "192.0.2.177:1883 accepted the connection" },
    "/api/mqtt/control": (url, init) => init?.method === "POST" ? { ok: true } : {
      control: true, controlled: ["vm:vms/win11", "app:lab/frigate"], base: "harvester", items: [
        { id: "vm:vms/win11", kind: "vm", ns: "vms", name: "win11", on: true, refused: "" },
        { id: "vm:vms/gpu-desktop", kind: "vm", ns: "vms", name: "gpu-desktop", on: false, refused: "" },
        { id: "vm:default/home-assistant-os", kind: "vm", ns: "default", name: "home-assistant-os", on: true, refused: "" },
        { id: "app:lab/frigate", kind: "app", ns: "lab", name: "frigate", on: true, refused: "" },
        { id: "app:lab/jellyfin", kind: "app", ns: "lab", name: "jellyfin", on: true, refused: "" },
        { id: "app:lab/plex", kind: "app", ns: "lab", name: "plex", on: false, refused: "" },
        { id: "app:lab/homestead", kind: "app", ns: "lab", name: "homestead", on: true, refused: "it is part of Homestead" }] },
    "/api/mqtt/preview": { states: [
      { topic: "harvester/cluster/state", payload: { nodes_ready: 3, nodes_total: 3, nodes_notready: 0, vol_total: 8, vol_degraded: 1, vol_faulted: 0,
        pods_system: 96, pods_workload: 12, pods_sys_bad: 0, pods_wl_bad: 0, vms_running: 1, health: "degraded", wl_summary: "lab:12", cpu_pct: 18.2, mem_pct: 41.7 } },
      { topic: "harvester/node/harvester_node1/state", payload: { cpu_pct: 21.3, mem_pct: 44.1, mem_gb: 27.6, rx_mbps: 12.4, tx_mbps: 3.1, pods: 41, vms: 1, wl: "home-assistant", status: "Ready" } }] },
    "/api/addons": () => demoPlatform === "harvester" ? { harvester: true }
      : { distribution: "k3s", harvester: false, helm_controller: true,
          install_blocked: window.__demoValidated?.platform === "custom" ? "" : "Homestead has no signed test for adding these components to an existing cluster. To proceed with an untested combination, choose Custom versions in Settings > Updates.",
          longhorn: { installed: false, installing: false },
          kubevirt: { installed: demoPlatform === "kubevirt", installing: false, cdi: false },
          multus: { installed: false, installing: false },
          kube_vip: { installed: false, installing: false, interface: "eth0", beside_servicelb: true },
          kvm: { "k3s-server-1": true, "k3s-agent-1": false }, kvm_known: true, kvm_everywhere: false, kvm_nowhere: false },
    "/api/addons/longhorn": { ok: true, name: "longhorn", job: "helm-install-longhorn", copies: 2,
      detail: "Longhorn is being installed, keeping 2 copies of each volume." },
    "/api/addons/kube-vip": { ok: true, name: "kube-vip", job: "helm-install-kube-vip", interface: "eth0", class_only: true,
      detail: "kube-vip is being installed, announcing on eth0. Add the addresses it may hand out under Networking > Virtual IPs" },
    "/api/addons/multus": { ok: true, name: "multus", job: "helm-install-multus",
      detail: "Multus is being installed on every host. Pods already running are left as they are. LAN networks can be created once it is running." },
    "/api/addons/kubevirt/remove/review": () => window.__demoKubevirtInUse
      ? { can: false, title: "Remove virtual machines", removes: [], keeps: [],
          blockers: ["1 virtual machine (lab/ubuntu-vm) still exists. Delete it first.",
                     "1 VM disk (lab/ubuntu-vm-disk) still exists. Delete it under Import > Disk images first."] }
      : { can: true, title: "Remove virtual machines", blockers: [],
          removes: ["The KubeVirt and CDI settings. Their operators then remove the VM services they run.",
                    "The charts homestead-macvtap, homestead-kubevirt, homestead-cdi, with their operators and the kubevirt and cdi namespaces.",
                    "Everything in those namespaces, including anything a person put there.",
                    "The settings types kubevirts.kubevirt.io and cdis.cdi.kubevirt.io, once unused."],
          keeps: ["Volumes, storage classes and everything else not listed here are not changed.",
                  "Anything Homestead did not create is kept, even under the same name.",
                  "Install under Cluster > Add-ons offers virtual machines again."] },
    "/api/addons/kubevirt/remove": { ok: true, operation: { id: "demo-addon-remove", kind: "addon-remove", status: "running",
      title: "Remove virtual machines", message: "Removing virtual machines" },
      detail: "Virtual machines are being removed. Follow it under Jobs." },
    "/api/addons/kubevirt": { ok: true, name: "homestead-kubevirt", job: "helm-install-homestead-kubevirt",
      kubevirt: "v1.9.0", cdi: "v1.62.0", emulation: false, detail: "KubeVirt v1.9.0 and CDI v1.62.0 are being installed" },
  });
  const demoConfigParts = [
    ["settings", "Settings", "Site name, health thresholds, update policy, App Store feed", true],
    ["users", "Users and roles", "Every account, its role and password", false, "Replaces every account and password with the backup's, and signs everyone out - sign in again with an account from the backup."],
    ["hardware", "Hardware features", "Device mappings: iGPU, Coral, USB and the rest", true],
    ["vips", "Virtual IPs", "The saved virtual IPs, their labels and the default app virtual IP", true],
    ["ipam", "IP addresses", "Subnets, documented addresses, and the UniFi connection", true],
    ["mqtt", "MQTT", "The broker, its credentials and what is published", true],
    ["portal", "Portal", "Its sections and tiles", true],
    ["shares", "Network shares", "Shares, their options, and SMB users", true, "Brings back share definitions and SMB users; the volumes they point at must still exist."],
    ["sources", "Import sources", "Unraid and Docker hosts to import from", true],
    ["vmstore", "VM image store", "The cloud images kept, and whether they refresh", false],
    ["ups", "UPS", "The NUT server and the shutdown rule's timings", true, "The shutdown rule comes back turned off. Turn it on again under UPS."],
    ["alerts", "Alerts", "The alert webhook, log alerts and each person's quiet hours", true],
    ["os-updates", "OS updates", "The update window, restarts, who manages host updates, and the first host and the wait", true],
    ["weekly-trim", "Weekly trim", "On or off, its day and hour, and the volumes left out", true],
    ["iso-library", "ISO library", "The share folders ISO images are read from, and how long unused copies are kept", true, "The shares the folders are in come back with Network shares."],
    ["platform-policy", "Platform version policy", "Validated versions only, or custom versions", true],
    ["backup-target", "Backup target", "Where volume backups go, with its access keys", false, "Holds the backup target's access keys. Restoring it points volume backups at that target."]];
  Object.assign(responses, {
    "/api/config/parts": demoConfigParts.map(([id, label, detail, dflt, caution]) => ({ id, label, detail, caution: caution || "",
      default: id !== "users" && id !== "backup-target", backup_default: id !== "backup-target", present: id !== "vmstore" })),
    "/api/config/backup": { format: "homestead-config-backup", version: 1, homestead: DEMO_RELEASE, site: "Main site",
      created: new Date().toISOString(), parts: [] },
    "/api/config/inspect": { homestead: "2.8.209", site: "Main site", created: "2026-09-26T21:40:00Z",
      parts: demoConfigParts.map(([id, label, detail, , caution], i) => ({ id, label, detail, caution: caution || "", default: id !== "users" && id !== "backup-target",
        state: id === "vmstore" ? "empty" : ["ipam", "vips", "portal"].includes(id) ? "differs" : "same", restorable: id !== "vmstore" })) },
    "/api/config/restore": { ok: true, restored: ["ipam", "vips", "portal"], skipped: [], detail: "restored IP addresses, virtual IPs, Portal",
      parts: [["ipam", "IP addresses"], ["vips", "Virtual IPs"], ["portal", "Portal"]].map(([id, label]) => ({ id, label, state: "restored", detail: "" })) },
  });
  const demoKeys = { scopes: { read: "Read status: the cluster, nodes, containers, VMs, alerts and jobs",
      "logs:read": "Read container and VM logs",
      "containers:control": "Start, stop and restart containers", "vms:control": "Start, stop and restart virtual machines",
      "containers:manage": "Deploy, change and delete containers (deleting waits for a person to approve)",
      "vms:manage": "Create, change and delete virtual machines (deleting waits for a person to approve)",
      "storage:manage": "Snapshot, back up, restore and move volumes (data-losing steps wait for a person to approve)",
      "network:manage": "Expose apps and keep the IP address plan (MCP)",
      "cluster:manage": "Namespaces and raw Kubernetes objects (MCP); every change waits for an admin to approve it" },
    min_ttl: 3600, max_ttl: 366 * 86400, you: { address: "192.0.2.31", node_address: false, note: "" },
    implies: { "logs:read": ["read"], "containers:control": ["read"], "containers:manage": ["containers:control", "read"],
      "vms:control": ["read"], "vms:manage": ["vms:control", "read"], "storage:manage": ["read"], "network:manage": ["read"], "cluster:manage": ["read"] },
    presets: { "Read only": ["read"], "Operate": ["read", "containers:control", "vms:control"],
      "Manage everything": ["read", "logs:read", "containers:manage", "vms:manage", "storage:manage", "network:manage"] },
    keys: [{ id: "3f9a1c0b7d2e", name: "Home Assistant", owner: "demo", scopes: ["read", "containers:control"], networks: ["192.0.2.20"],
             created: ago(60 * 24 * 12), expires: ago(-60 * 24 * 78), expired: false, last_used: ago(2), last_ip: "192.0.2.20" },
           { id: "8c41e07a9b55", name: "Ops agent", owner: "demo", scopes: ["read"], networks: [],
             created: ago(60 * 24 * 40), expires: ago(60 * 24), expired: true, last_used: ago(60 * 30), last_ip: "198.51.100.7" },
           { id: "5b72d9e0c314", name: "Claude Code", owner: "demo", scopes: ["read", "logs:read", "containers:manage", "storage:manage"], networks: ["192.0.2.31"], mcp: true,
             created: ago(60 * 24 * 3), expires: ago(-60 * 24 * 27), expired: false, last_used: ago(4), last_ip: "192.0.2.31" }] };
  // AI agents (#417): what is waiting for a person, what was answered, and the calls made.
  const demoAgent = { pending: [
    { id: "a1f03c9d52e7b814", tool: "delete_container", title: "Delete a container", status: "pending", reason: "lab/old-wiki has been stopped for 40 days and the user asked me to clean up unused apps",
      created: ago(6), expires: ago(-24), ended: null, decided_by: null, detail: "", role: "operator", escalated: false, key: "Claude Code", owner: "demo", addr: "192.0.2.31",
      action: "Delete the container lab/old-wiki", summary: { action: "Delete the container lab/old-wiki", uid: "7c1e2d44-0f3a-4a8b-9d52-6b1f0e3a9c10", replicas: 0, volumes_kept: ["old-wiki-data (20 GiB)"], network_exposure: "none" },
      args: { namespace: "lab", name: "old-wiki" }, result: null },
    { id: "b72e5a10c9d4f386", tool: "deploy_container", title: "Deploy a container", status: "pending", reason: "Set up Grafana as requested",
      created: ago(2), expires: ago(-28), ended: null, decided_by: null, detail: "", role: "admin", escalated: true, key: "Claude Code", owner: "demo", addr: "192.0.2.31",
      action: "Deploy grafana/grafana:11 into lab with a LoadBalancer on 192.0.2.60", summary: { action: "Deploy grafana/grafana:11 into lab with a LoadBalancer on 192.0.2.60", image: "docker.io/grafana/grafana:11",
        namespace: "lab", ports: [3000], load_balancer_ip: "192.0.2.60", why_admin: "It publishes a new address on the network" },
      args: { image: "grafana/grafana:11", namespace: "lab", ports: [3000] }, result: null },
    // An edit that deletes a stored value waits for a person: the request lists it, names only.
    { id: "c83f1a6e2b9d0475", tool: "edit_container", title: "Edit a container", status: "pending", reason: "it deletes 1 value stored for lab/paperless that cannot be restored",
      created: ago(1), expires: ago(-29), ended: null, decided_by: null, detail: "", role: "operator", escalated: true, key: "Claude Code", owner: "demo", addr: "192.0.2.31",
      action: "Edit a container: it deletes 1 value stored for lab/paperless that cannot be restored", summary: { action: "Edit a container: it deletes 1 value stored for lab/paperless that cannot be restored",
        app: "lab/paperless", deletes_stored_values: ["OLD_API_TOKEN (paperless)"],
        effect: "Approving deletes these values stored in the app's Secret. Homestead cannot restore them. If the list is different when it is approved, nothing is saved." },
      args: { settings: { ns: "lab", name: "paperless" } }, result: null }],
    finished: [
    { id: "c4d81f7e0a3b2956", tool: "delete_snapshot", title: "Delete a snapshot", status: "done", reason: "Free space on frigate-config", created: ago(95), expires: ago(65), ended: ago(92),
      decided_by: "demo", detail: "Deleted the snapshot snap-0412 of frigate-config", role: "operator", escalated: false, key: "Claude Code", owner: "demo", addr: "192.0.2.31",
      action: "Delete the snapshot snap-0412 of frigate-config", summary: { action: "Delete the snapshot snap-0412 of frigate-config", plan: { volume: "frigate-config", size_gb: 4.2 } }, args: { volume: "frigate-config", snapshot: "snap-0412" }, result: { ok: true } },
    { id: "d9a2b6c15e847f03", tool: "restore_backup", title: "Restore a backup", status: "failed", reason: "", created: ago(300), expires: ago(270), ended: ago(288),
      decided_by: "demo", detail: "The cluster changed since this was reviewed: the volume paperless-data is now 24 GiB, not 20 GiB. Ask the agent to try again.", role: "operator", escalated: false, key: "Ops agent", owner: "demo", addr: "198.51.100.7",
      action: "Restore the backup backup-7f3a91 as the volume lab/paperless-data", summary: { action: "Restore the backup backup-7f3a91 as the volume lab/paperless-data", plan: { size_gb: 20 } }, args: { backup: "backup-7f3a91" }, result: null },
    { id: "e0b3c7d2a9f15846", tool: "delete_vm", title: "Delete a VM", status: "denied", reason: "Not used", created: ago(1500), expires: ago(1470), ended: ago(1490),
      decided_by: "demo", detail: "denied by demo", role: "operator", escalated: false, key: "Claude Code", owner: "demo", addr: "192.0.2.31",
      action: "Delete the VM lab/test-win", summary: { action: "Delete the VM lab/test-win", disks: ["test-win-root"] }, args: { namespace: "lab", name: "test-win" }, result: null },
    { id: "f1c4d8e3b0a26957", tool: "delete_container", title: "Delete a container", status: "expired", reason: "", created: ago(2900), expires: ago(2870), ended: ago(2870),
      decided_by: null, detail: "Nobody approved it in time. The agent can ask again.", role: "operator", escalated: false, key: "Ops agent", owner: "demo", addr: "198.51.100.7",
      action: "Delete the container lab/scratch", summary: { action: "Delete the container lab/scratch", replicas: 0 }, args: { namespace: "lab", name: "scratch" }, result: null }] };
  responses["/api/agents/requests"] = () => ({ pending: demoAgent.pending.length,
    requests: [...demoAgent.pending, ...demoAgent.finished].map(r => {
      // As the server does: only a person who can decide a request is given its settings.
      if (can(r.role)) return { ...r, can_decide: true };
      const { summary, args, result, ...rest } = r;
      return { ...rest, can_decide: false, details_hidden: true, app: args?.namespace && args?.name ? `${args.namespace}/${args.name}` : "",
        action: r.title, ...(r.escalated ? { reason: `This needs the ${r.role} role.` } : {}),
        ...(r.status === "failed" ? { detail: "It failed. The reason is shown to people who can approve this request." } : {}) };
    }) });
  const demoAgentDecide = approve => (url, init) => {
    const id = JSON.parse(init?.body || "{}").id, at = demoAgent.pending.findIndex(r => r.id === id);
    if (at < 0) return { error: "it is not waiting" };
    const [r] = demoAgent.pending.splice(at, 1);
    Object.assign(r, approve ? { status: "done", detail: "Demo: " + r.action + " (nothing was changed)", result: { ok: true } } : { status: "denied", detail: "denied by demo" }, { ended: ago(0), decided_by: "demo" });
    demoAgent.finished.unshift(r);
    return r;
  };
  responses["/api/agents/requests/approve"] = demoAgentDecide(true);
  responses["/api/agents/requests/deny"] = demoAgentDecide(false);
  responses["/api/agents/audit"] = { keep_days: 30, calls: [
    { at: ago(2), key: "5b72d9e0c314", name: "Claude Code", owner: "demo", via: "mcp", action: "deploy_container", args: { image: "grafana/grafana:11" }, outcome: "pending", detail: "waiting for an admin", addr: "192.0.2.31" },
    { at: ago(6), key: "5b72d9e0c314", name: "Claude Code", owner: "demo", via: "mcp", action: "delete_container", args: { namespace: "lab", name: "old-wiki" }, outcome: "pending", detail: "waiting for a person", addr: "192.0.2.31" },
    { at: ago(9), key: "5b72d9e0c314", name: "Claude Code", owner: "demo", via: "mcp", action: "list_containers", args: {}, outcome: "ok", detail: "", addr: "192.0.2.31" },
    { at: ago(12), key: "5b72d9e0c314", name: "Claude Code", owner: "demo", via: "mcp", action: "get_logs", args: { name: "frigate" }, outcome: "ok", detail: "", addr: "192.0.2.31" },
    { at: ago(90), key: "5b72d9e0c314", name: "Claude Code", owner: "demo", via: "mcp", action: "delete_snapshot", args: { snapshot: "snap-0412" }, outcome: "approved", detail: "approved by demo", addr: "192.0.2.31", approved_by: "demo" },
    { at: ago(130), key: "3f9a1c0b7d2e", name: "Home Assistant", owner: "demo", via: "api", action: "GET /api/v1/status", args: {}, outcome: "ok", detail: "", addr: "192.0.2.20" },
    { at: ago(300), key: "8c41e07a9b55", name: "Ops agent", owner: "demo", via: "mcp", action: "restore_backup", args: { backup: "backup-7f3a91" }, outcome: "error", detail: "the cluster changed since you reviewed this", addr: "198.51.100.7" },
    { at: ago(310), key: "8c41e07a9b55", name: "Ops agent", owner: "demo", via: "mcp", action: "scale_container", args: {}, outcome: "refused", detail: "the key lacks containers:manage", addr: "198.51.100.7" }] };
  responses["/api/auth/keys"] = (url, init) => {
    if (init?.method !== "POST") return demoKeys;
    const body = JSON.parse(init.body || "{}");
    return { ok: true, token: "hsk_0123456789ab_DEMO-ONLY-not-a-real-key-it-works-nowhere-x",
      key: { id: "0123456789ab", name: body.name || "New key", owner: "demo", scopes: body.scopes || ["read"], networks: body.networks || [],
             created: ago(0), expires: ago(-(body.ttl_seconds || 86400) / 60), expired: false, last_used: null, last_ip: "" } };
  };
  responses["/api/auth/keys/revoke"] = { ok: true, name: "Home Assistant" };
  responses["/api/auth/keys/edit"] = (url, init) => {
    const body = JSON.parse(init?.body || "{}"), key = responses["/api/auth/keys"]().keys.find(k => k.id === body.id) || {};
    return { ok: true, key: { ...key, ...body }, changed: ["scopes"] };
  };
  // The setup guide, part way through, as a cluster a few weeks in would be.
  const demoSetup = { skips: [], hidden: false, opened: true, admin: true, personal: ["appearance", "phone", "notifications"], steps: {
    health: { done: false, applies: true, summary: "One workload is not ready",
      issues: [{ severity: "degraded", kind: "Workload", name: "lab/doublecommander", reason: "only 0/1 replicas ready, not ready for 12m" }] },
    placement: { done: false, applies: true, mode: "", unreserved: 4, notes: [], hosts: [{ name: "harvester-node1", standby: false, tainted: false, takes_work: true }, { name: "harvester-node2", standby: false, tainted: false, takes_work: true }, { name: "harvester-node3", standby: false, tainted: false, takes_work: true }] },
    quorum: { done: true, applies: true, servers: 3, members: ["harvester-node1", "harvester-node2", "harvester-node3"],
      ready: ["harvester-node1", "harvester-node2", "harvester-node3"], can_lose: 1, nodes: [], tiebreakers: [] },
    clocks: { done: true, applies: false },
    address: { done: true, applies: true, url: "http://192.0.2.245:8088", service_url: "http://homestead.lab.svc:8088", vips: 3, load_balancer: "kube-vip", harvester: true },
    lan: { done: demoPlatform === "harvester", applies: true,
      vms: demoPlatform === "harvester" ? ["default/vlan1"] : [], containers: demoPlatform === "harvester" ? ["default/vlan1"] : [], networks: demoPlatform === "harvester"
      ? [{ name: "default/vlan1", type: "bridge", vms: true, containers: true }] : [] },
    smb: { done: true, applies: true, installed: true, enabled: true, address: "192.0.2.245", shares: 3 },
    https: { done: false, applies: true, url: "", tunnels: [] }, hostname: { done: false, applies: true },
    disks: { done: false, applies: true, unused: [{ node: "harvester-node2", device: "sdb", size_gb: 4000, kind: "HDD" }] },
    storage: { done: true, applies: true, default: "harvester-longhorn", copies: 3, provisioner: "driver.longhorn.io", nodes: 3, target: 3, candidates: [] },
    backups: { done: true, applies: true }, config: { done: false, applies: true, at: null }, osupdates: { done: false, applies: false },
    notifications: { done: false, applies: true }, people: { done: false, applies: true, users: 3 },
    unifi: { done: true, applies: true }, unraid: { done: true, applies: true }, homeassistant: { done: true, applies: true },
    ipam: { done: true, applies: true, unifi: true, synced: Math.floor(Date.now() / 1000) - 3600,
      subnets: [{ id: "192.0.2.0/24", cidr: "192.0.2.0/24", name: "LAN", scanned: Math.floor(Date.now() / 1000) - 7200 }] },
    linked: { done: true, applies: true }, starter: { done: true, applies: true }, console: { done: false, applies: false } } };
  responses["/api/setup"] = () => ({ ...demoSetup, skips: [...demoSetup.skips] });
  responses["/api/setup/skip"] = (url, init) => {
    const body = JSON.parse(init?.body || "{}");
    demoSetup.skips = body.skip ? [...new Set([...demoSetup.skips, body.step])] : demoSetup.skips.filter(x => x !== body.step);
    return { ok: true, skips: demoSetup.skips };
  };
  responses["/api/setup/hide"] = (url, init) => { demoSetup.hidden = !!JSON.parse(init?.body || "{}").hidden; return { ok: true, hidden: demoSetup.hidden }; };
  responses["/api/setup/complete"] = (url, init) => { demoSetup.completed = !!JSON.parse(init?.body || "{}").completed; return { ok: true, completed: demoSetup.completed }; };
  responses["/api/setup/https-check"] = (url, init) => ({ ok: true, url: JSON.parse(init?.body || "{}").url || "https://homestead.example.com", at: Math.floor(Date.now() / 1000) });
  responses["/api/setup/opened"] = { ok: true };
  responses["/api/auth/users"] = [{ name: "demo", role: "admin", last_login: "2026-09-28 07:40" },
    { name: "alex", role: "operator", last_login: "2026-09-28 07:06" }, { name: "kiosk", role: "viewer", last_login: "" }];
  responses["/api/auth/role"] = { ok: true };
  responses["/api/auth/logout"] = { ok: true };
  responses["/api/auth/history"] = [
    { at: ago(4), event: "signin", user: "demo", ok: true, ip: "192.0.2.20", device: "Chrome on Windows", via: "", detail: "kept signed in" },
    { at: ago(38), event: "signin", user: "alex", ok: true, ip: "203.0.113.24", peer: "10.42.0.7", device: "Safari on iOS", via: "Cloudflare", detail: "" },
    { at: ago(41), event: "signin-failed", user: "alex", ok: false, ip: "203.0.113.24", peer: "10.42.0.7", device: "Safari on iOS", via: "Cloudflare", detail: "incorrect username or password" },
    { at: ago(180), event: "role", user: "alex", ok: true, ip: "192.0.2.20", device: "Chrome on Windows", via: "", detail: "now operator, by demo" },
    { at: ago(600), event: "signin-blocked", user: "admin", ok: false, ip: "203.0.113.7", device: "a script", via: "", detail: "too many attempts — wait a few minutes" },
    { at: ago(1440), event: "password", user: "demo", ok: true, ip: "192.0.2.20", device: "Chrome on Windows", via: "", detail: "" }];
  Object.assign(D, { demoKeys, demoSetup });
})(window.__homesteadDemo);
