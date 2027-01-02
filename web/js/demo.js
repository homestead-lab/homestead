/* Deterministic, read-only demo transport: the release screenshots (?demo=1)
   and the live demo on GitHub Pages (window.HOMESTEAD_DEMO, set by
   scripts/build_demo_site.py). It never contacts a cluster. */
(function () {
  const live = window.HOMESTEAD_DEMO === true;
  if (!live && new URLSearchParams(location.search).get("demo") !== "1") return;
  const requestedScenario = new URLSearchParams(location.search).get("demo-scenario");
  const scenario = ["incidents", "critical"].includes(requestedScenario) ? requestedScenario : "healthy";
  window.HOMESTEAD_DEMO_SCENARIO = scenario;
  // The running release (scripts/bump_version.py rewrites this line). The samples that
  // show it must equal it: one left at an older value was offered as an update to itself.
  const DEMO_RELEASE = "2.10.2-dev.3";

  /* What the counters add up to, the way the server computes it. */
  const diskHealth = smart => {
    const issues = [];
    if (smart.health === "failed") issues.push({ severity: "critical", reason: "SMART overall-health check failed" });
    if (smart.temperature_c >= 65) issues.push({ severity: "critical", reason: `drive temperature is ${smart.temperature_c}°C` });
    else if (smart.temperature_c >= 55) issues.push({ severity: "degraded", reason: `drive temperature is ${smart.temperature_c}°C` });
    if (smart.reallocated) issues.push({ severity: "degraded", reason: `${smart.reallocated} reallocated sector(s)` });
    if (smart.pending) issues.push({ severity: "critical", reason: `${smart.pending} pending sector(s)` });
    if (smart.uncorrectable) issues.push({ severity: "critical", reason: `${smart.uncorrectable} uncorrectable sector(s)` });
    if (smart.media_errors) issues.push({ severity: "critical", reason: `${smart.media_errors} NVMe media error(s)` });
    const life = smart.wear?.life_pct;
    if (life != null && life <= 10) issues.push({ severity: "critical", reason: `only ${life}% of rated life remains` });
    else if (life != null && life <= 25) issues.push({ severity: "degraded", reason: `${life}% of rated life remains` });
    const state = issues.some(i => i.severity === "critical") ? "critical" : issues.length ? "attention" : "healthy";
    return { state, issues, life_pct: life ?? null, life_basis: smart.wear?.basis || "",
      stale_probe: false,
      spare_pct: smart.wear?.spare_pct ?? null,
      summary: issues.length ? issues.map(i => i.reason).join("; ") : "passed, with no reported defects" };
  };

  const smartDisk = (name, model, serial, temperature, powerHours, wear = {}) => ({
    name, path: `/dev/${name}`, available: true, protocol: name.startsWith("nvme") ? "NVMe" : "ATA",
    model, serial, firmware: "1.0", capacity_gb: name.startsWith("nvme") ? 465.8 : 931.5,
    smart_enabled: true, health: "passed", temperature_c: temperature, power_on_hours: powerHours,
    reallocated: name.startsWith("nvme") ? null : (wear.reallocated ?? 0),
    pending: name.startsWith("nvme") ? null : (wear.pending ?? 0),
    uncorrectable: name.startsWith("nvme") ? null : (wear.uncorrectable ?? 0), error_count: 0,
    media_errors: name.startsWith("nvme") ? (wear.media_errors ?? 0) : null,
    nvme: name.startsWith("nvme")
      ? { available_spare: 100, available_spare_threshold: 10,
          percentage_used: 100 - (wear.life_pct ?? 94), unsafe_shutdowns: 12,
          data_units_written: 41_235_700, critical_warning: 0 }
      : null,
    wear: name.startsWith("nvme")
      ? { life_pct: wear.life_pct ?? 94, basis: "NVMe endurance used",
          spare_pct: wear.spare_pct ?? 100, spare_floor_pct: 10 }
      : { life_pct: wear.life_pct ?? 72, basis: "worst pre-failure attribute",
          spare_pct: null, spare_floor_pct: null },
    supported_tests: ["short", "long"],
    test: { active: false, status: "No self-test running", remaining_percent: null },
    self_tests: [{ type: "Short offline", status: "Completed without error", lifetime_hours: powerHours - 12,
      signature: `short|ok|${powerHours - 12}` }],
  });

  const withHealth = disk => Object.assign(disk, { health: diskHealth(disk.smart) });
  const nodes = [
    { name: "harvester-node1", status: "Ready", roles: ["control-plane", "etcd"], schedulable: true,
      cpu_pct: 22.4, cpu_used: 1.79, cpu_cap: 8, mem_pct: 61.7, mem_used_gb: 9.6, mem_cap_gb: 15.6,
      fs_pct: 48.3, fs_used_gb: 168, fs_cap_gb: 348, rx_mbps: 8.4, tx_mbps: 3.1,
      pods: 54, pods_sys: 46, pods_wl: 8, vms: 1, workloads: ["home-assistant", "mosquitto", "homestead-smb"], workload_ids: ["lab/home-assistant", "lab/mosquitto", "lab/homestead-smb"],
      hardware: { igpu: true }, temps: { cpu_c: 39, max_c: 51, max_source: "NVMe nvme0", cpu_model: "Intel(R) Core(TM) i5-12500T", sensors: 4, smart_helper: { available: true },
        disks: [withHealth({ name: "nvme0n1", model: "Samsung SSD 970 EVO Plus", serial: "DEMO-NVME-01", kind: "NVMe", size_gb: 465.8,
          read_mbps: 18.42, write_mbps: 6.17, smart: smartDisk("nvme0n1", "Samsung SSD 970 EVO Plus", "DEMO-NVME-01", 41, 8421) })] } },
    { name: "harvester-node2", status: "Ready", roles: ["control-plane", "etcd"], schedulable: true,
      cpu_pct: 41.8, cpu_used: 3.34, cpu_cap: 8, mem_pct: 54.1, mem_used_gb: 8.4, mem_cap_gb: 15.6,
      fs_pct: 28.4, fs_used_gb: 66, fs_cap_gb: 232, rx_mbps: 21.9, tx_mbps: 12.6,
      pods: 47, pods_sys: 42, pods_wl: 5, vms: 0, workloads: ["frigate", "homestead"], workload_ids: ["lab/frigate", "lab/homestead"],
      hardware: { igpu: true, coral_usb: true }, temps: { cpu_c: 34, max_c: 47, max_source: "CPU package", cpu_model: "Intel(R) N100", sensors: 5, smart_helper: { available: true },
        disks: [withHealth({ name: "sda", model: "WDC WD100EFAX", serial: "DEMO-SATA-02", kind: "HDD", size_gb: 931.5,
          read_mbps: 3.26, write_mbps: 12.91,
          smart: smartDisk("sda", "WDC WD100EFAX", "DEMO-SATA-02", 36, 16420,
            { reallocated: 24, life_pct: 61 }) })] } },
    { name: "harvester-node3", status: "Ready", roles: ["worker"], schedulable: true,
      cpu_pct: 16.3, cpu_used: 0.65, cpu_cap: 4, mem_pct: 46.2, mem_used_gb: 7.2, mem_cap_gb: 15.6,
      fs_pct: 41.4, fs_used_gb: 144, fs_cap_gb: 348, rx_mbps: 5.8, tx_mbps: 2.4,
      pods: 31, pods_sys: 28, pods_wl: 3, vms: 0, workloads: ["paperless"], workload_ids: ["lab/paperless"],
      hardware: {}, temps: { cpu_c: 36, max_c: 45, max_source: "Motherboard", cpu_model: "AMD Ryzen 5 5600G with Radeon Graphics", sensors: 3, smart_helper: { available: true },
        disks: [withHealth({ name: "nvme0n1", model: "Kingston NV2", serial: "DEMO-NVME-03", kind: "NVMe", size_gb: 465.8,
          read_mbps: 0.74, write_mbps: 1.15, smart: smartDisk("nvme0n1", "Kingston NV2", "DEMO-NVME-03", 38, 3912) })] } },
  ];
  // How long each has been up, and what the history says of the last 90 days.
  [[12 * 86400 + 5 * 3600], [9 * 86400 + 2 * 3600], [2 * 86400 + 7 * 3600]].forEach(([up], i) => {
    nodes[i].uptime_s = up;
    nodes[i].ready_since = new Date(Date.now() - up * 1000 + 95000).toISOString();
  });
  // What each host's node probe last said (#705): read in the background.
  nodes.forEach(n => { n.probe = { state: "ok", misses: 0, last_ok: Date.now() / 1000 - 8, age_s: 8 }; });
  const demoUptime = (() => {
    const now = Math.floor(Date.now() / 1000), today = now - now % 86400;
    const plan = {
      // Its last boot was an OS update: six minutes of maintenance, the reboot inside it (#535).
      "harvester-node1": { outages: [{ back: nodes[0].uptime_s + 240, down: 360, exact: true, maintenance: "OS update" }],
                           reboots: [{ t: now - nodes[0].uptime_s, planned: true }],
                           maintenance: [{ back: nodes[0].uptime_s + 240, length: 360, reason: "OS update" }] },
      "harvester-node2": { outages: [{ back: 9 * 86400 + 2 * 3600, down: 780, exact: true }, { back: 52 * 86400, down: 3 * 3600, exact: false }],
                           reboots: [{ t: now - nodes[1].uptime_s, planned: false }] },
      "harvester-node3": { outages: [{ back: 2 * 86400 + 7 * 3600 + 1500, down: 1500, exact: true }, { back: 23 * 86400, down: 600, exact: true }],
                           reboots: [{ t: now - nodes[2].uptime_s, planned: false }, { t: now - 23 * 86400 + 600, planned: false }] },
    };
    const out = {};
    for (const [name, p] of Object.entries(plan)) {
      const outages = p.outages.map(o => ({ start: now - o.back, end: now - o.back + o.down, down_s: o.down, exact: o.exact, ongoing: false,
        ...(o.maintenance ? { maintenance: o.maintenance } : {}) })).sort((a, b) => a.start - b.start);
      const maintenance = (p.maintenance || []).map(m => ({ start: now - m.back, end: now - m.back + m.length, reason: m.reason, job: "demo", ongoing: false }));
      const inside = (from, to) => maintenance.reduce((s, m) => s + Math.max(0, Math.min(to, m.end) - Math.max(from, m.start)), 0);
      const downIn = (from, to, plain) => outages.filter(o => !plain || !o.maintenance)
        .reduce((s, o) => s + Math.max(0, Math.min(to, o.end) - Math.max(from, o.start)), 0);
      const pct = (from, to) => Math.round(1e5 * (1 - downIn(from, to) / (to - from))) / 1e3;
      const outside = (from, to) => Math.round(1e5 * (1 - downIn(from, to, true) / (to - from - inside(from, to)))) / 1e3;
      const spans = { "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "90d": 90 * 86400 };
      const each = f => Object.fromEntries(Object.entries(spans).map(([k, span]) => [k, f(now - span, now)]));
      out[name] = {
        windows: each(pct), windows_excluding_maintenance: each(outside), maintenance_s: each(inside),
        days: Array.from({ length: 90 }, (_, i) => { const day = today - (89 - i) * 86400;
          return { day, up: pct(day, Math.min(now, day + 86400)), up_excluding_maintenance: outside(day, Math.min(now, day + 86400)),
                   maintenance: inside(day, day + 86400) > 0 }; }),
        outages, reboots: p.reboots.sort((a, b) => a.t - b.t), maintenance, since: now - 90 * 86400,
      };
    }
    return { nodes: out, step: 300 };
  })();
  // Every disk on each node: the system disk with Longhorn's default folder,
  // a second disk given to Longhorn, and one nothing uses yet.
  const lhDisk = (id, path, size, used, alloc, replicas, tags = []) => ({ id, path, type: "filesystem", scheduling: true, evicting: false,
    size_gb: size, used_gb: used, allocated_gb: alloc, free_gb: size - used, replicas, ready: true, problem: "", tags });
  const demoDisks = {
    "harvester-node1": [
      { device: "nvme0n1", path: "/dev/nvme0n1", size_gb: 465.8, model: "Samsung SSD 970 EVO Plus", kind: "NVMe", serial: "", system: true, role: "longhorn",
        mounts: ["/", "/var/lib/harvester/defaultdisk"], blockdevice: null, can_add: false, needs_wipe: false,
        longhorn: [lhDisk("default-disk-1", "/var/lib/harvester/defaultdisk", 116.8, 26.3, 99, 12, ["ssd", "nvme"])] },
      { device: "sdb", path: "/dev/sdb", size_gb: 1863, model: "Seagate IronWolf", kind: "HDD", serial: "", system: false, role: "unused",
        mounts: [], can_add: true, needs_wipe: true, longhorn: [],
        blockdevice: { name: "bd-node1-sdb", path: "/dev/sdb", provisioned: false, fstype: "ext4", state: "Active" } }],
    "harvester-node2": [
      { device: "nvme0n1", path: "/dev/nvme0n1", size_gb: 238.5, model: "WD SN570", kind: "NVMe", serial: "", system: true, role: "system",
        mounts: ["/"], blockdevice: null, can_add: false, needs_wipe: false, longhorn: [] },
      { device: "sda", path: "/dev/sda", size_gb: 931.5, model: "WDC WD100EFAX", kind: "HDD", serial: "", system: false, role: "longhorn",
        mounts: ["/var/lib/harvester/extra-disks/abc"], can_add: false, needs_wipe: false,
        blockdevice: { name: "bd-node2-sda", path: "/dev/sda", provisioned: true, fstype: "ext4", state: "Active" },
        longhorn: [lhDisk("bd-node2-sda", "/var/lib/harvester/extra-disks/abc", 396.5, 14.8, 160.2, 15, ["hdd"])] }],
    "harvester-node3": [
      { device: "nvme0n1", path: "/dev/nvme0n1", size_gb: 465.8, model: "Kingston NV2", kind: "NVMe", serial: "", system: true, role: "longhorn",
        mounts: ["/", "/var/lib/harvester/defaultdisk"], blockdevice: null, can_add: false, needs_wipe: false,
        longhorn: [lhDisk("default-disk-3", "/var/lib/harvester/defaultdisk", 116.8, 21.1, 80, 9, ["ssd"])] },
      // A drive that died: Harvester has lost it, Longhorn still lists it with
      // its replicas, and a new drive sits beside it waiting to be added.
      { device: "", path: "", size_gb: 931.5, model: "", kind: "", serial: "", system: false, role: "longhorn",
        mounts: [], can_add: false, needs_wipe: false, blockdevice: null,
        longhorn: [{ ...lhDisk("bd-node3-sdb", "/var/lib/harvester/extra-disks/7f2c", 931.5, 0, 240, 6),
          ready: false, failed: true, problem: "Disk bd-node3-sdb(/var/lib/harvester/extra-disks/7f2c) on node harvester-node3 is not ready: failed to get disk config",
          missing: "Harvester no longer finds this drive (/dev/sdb): it is missing or dead" }] },
      { device: "sdc", path: "/dev/sdc", size_gb: 1863, model: "WDC WD20EFZX", kind: "HDD", serial: "", system: false, role: "unused",
        mounts: [], can_add: true, needs_wipe: false, longhorn: [],
        blockdevice: { name: "bd-node3-sdc", path: "/dev/sdc", provisioned: false, fstype: "", state: "Active" } }],
  };
  // Which node answers for the management virtual IP and serves shared volumes.
  const demoDuties = {
    "harvester-node1": { vips: ["192.0.2.210", "192.0.2.214", "192.0.2.215", "192.0.2.216"], management_vip: ["192.0.2.210"], rwx: [], control_plane_vip: false },
    "harvester-node2": { vips: [], management_vip: [], rwx: ["share-media", "frigate-config"], control_plane_vip: false },
  };
  nodes.forEach(n => { n.duties = demoDuties[n.name] || { vips: [], management_vip: [], rwx: [], control_plane_vip: false }; });
  const demoNodeIps = { "harvester-node1": "192.0.2.207", "harvester-node2": "192.0.2.208", "harvester-node3": "192.0.2.209" };
  nodes.forEach(n => { n.addresses = { InternalIP: demoNodeIps[n.name], Hostname: n.name }; });
  // One drive named, as someone would from the node's detail.
  const demoDiskNames = { "harvester-node1": { sdb: "Media 2TB" } };
  nodes.forEach(n => { n.disks = demoDisks[n.name].map(d => ({ device: d.device, size_gb: d.size_gb, role: d.role,
    name: (demoDiskNames[n.name] || {})[d.device] || "", system: !!d.system || d.role === "system", model: d.model || "",
    lh_paths: d.longhorn.map(x => x.path || ""), lh_root_used_gb: 0, root_fs: d.mounts.includes("/"), node_fs: d.mounts.includes("/"),
    lh_filesystems: d.longhorn.map(x => ({ capacity_gb: x.size_gb, used_gb: x.used_gb,
      data_gb: x.used_gb, available_gb: x.free_gb, reserved_gb: 0, on_root: false, on_node_fs: false })),
    lh_used_gb: d.longhorn.reduce((s, x) => s + x.used_gb, 0), lh_size_gb: d.longhorn.reduce((s, x) => s + x.size_gb, 0) })); });
  const pod = (name, node, image) => ({ name: `${name}-7d8f6d4c9-demo`, node, phase: "Running",
    ready: true, restarts: 0, container_count: 1,
    containers: [{ name, image, kind: "app", state: "running", ready: true, restarts: 0 }] });
  const demoTunnelImage = "registry.example.com/network/edge-tunnel:2026.10.1@sha256:faa8e2b1c0d94f3a6b7c8d9e0f1a2b3c4d5e6f708192a3b4c5d6e7f8091a275f";
  // Harvester unless ?platform=k3s: a plain k3s cluster, for the pages that differ.
  const demoPlatform = new URLSearchParams(location.search).get("platform") || "harvester";
  const vmDisk = (claim, size, extra = {}) => ({ name: "disk-0", kind: "disk", claim, boot: 1, bus: "virtio", size, storage_class: "harvester-longhorn", ...extra });
  const demoVms = [
    { ns: "default", name: "home-assistant-os", status: "Running", run_strategy: "RerunOnFailure", running: true, node: "harvester-node1",
      cores: 2, memory: "4Gi", ip: "192.0.2.60", ips: ["192.0.2.60"], network: "default/vlan1",
      usage: { cpu: 0.46, cpu_pct: 23, mem: 2.9 * 1024 ** 3, mem_pct: 72.5, read_bps: 184320, write_bps: 1.6 * 1024 ** 2 },
      os: "Home Assistant OS 13.2", description: "HAOS with the Zigbee stick passed through",
      nics: [{ name: "default", model: "virtio", network: "default/vlan1", mac: "52:54:00:6a:11:02", ips: ["192.0.2.60"] }],
      disks: [vmDisk("haos-disk-0", "32Gi")], migratable: false, restart_required: false, problem: "", created: "2026-08-02T10:00:00Z",
      actions: ["console", "stop", "restart", "pause"] },
    // Two nodes of a k3s cluster made here: an address each, and k3s's own on the server.
    ...[["server", "192.0.2.231", ["192.0.2.231", "10.42.0.1"]], ["agent", "192.0.2.232", ["192.0.2.232"]]].map(([role, ip, ips]) => ({
      ns: "lab", name: `k3s-demo-${role}-1`, status: "Running", run_strategy: "RerunOnFailure", running: true, node: "harvester-node2",
      cores: 2, memory: "1Gi", ip, ips, network: "default/lan", os: "Ubuntu 26.04.1 LTS", description: "",
      cluster: "k3s-demo", cluster_role: role,
      schedule: { stop: "19:00", start: "08:00", days: [0, 1, 2, 3, 4], tz: "UTC", since: 0 },
      usage: role === "server" ? { cpu: 0.71, cpu_pct: 35.5, mem: 0.84 * 1024 ** 3, mem_pct: 84, read_bps: 40960, write_bps: 2.4 * 1024 ** 2 }
        : { cpu: 0.12, cpu_pct: 6, mem: 0.52 * 1024 ** 3, mem_pct: 52, read_bps: 0, write_bps: 120 * 1024 },
      nics: [{ name: "default", model: "virtio", network: "default/lan", mac: "52:54:00:12:34:" + (role === "server" ? "01" : "02"), ips }],
      disks: [vmDisk(`k3s-demo-${role}-1-disk`, "10Gi")], migratable: true, restart_required: false, problem: "",
      created: "2026-09-25T12:00:00Z", actions: ["console", "stop", "restart", "pause", "migrate"] })),
    { ns: "default", name: "win11", status: "Stopped", run_strategy: "Halted", running: false, node: "", cores: 4, memory: "8Gi", ip: "",
      os: "windows", description: "", nics: [{ name: "default", model: "e1000", network: "default/vlan1", mac: "52:54:00:aa:bb:cc", ips: [] }],
      disks: [vmDisk("win11-disk-0", "80Gi"), { name: "cdrom", kind: "cd-rom", claim: "win11-iso", boot: 2, bus: "sata", size: "6Gi", storage_class: "" }],
      migratable: false, restart_required: false, problem: "", created: "2026-09-10T10:00:00Z", actions: ["start"] },
    { ns: "lab", name: "ubuntu-test", status: "ErrorUnschedulable", run_strategy: "RerunOnFailure", running: false, node: "", cores: 16, memory: "64Gi", ip: "",
      os: "ubuntu", description: "", nics: [{ name: "default", model: "virtio", network: "pod network", mac: "", ips: [] }],
      disks: [vmDisk("ubuntu-test-disk-0", "40Gi")], migratable: false, restart_required: true,
      problem: "0/3 nodes are available: 3 Insufficient memory.", created: "2026-09-23T10:00:00Z", actions: ["stop", "force-stop"] },
  ];
  // Each VM's logo as the server works it out (homestead_logos.os_logo).
  demoVms.forEach(v => { v.os_logo = /home\s*assistant/i.test(v.os) ? "homeassistant" : /windows/i.test(v.os) ? "windows" : /ubuntu/i.test(v.os) ? "ubuntu" : ""; });
  // Switches the demo remembers while the page is open.
  const demoState = {};
  // Flux applies paperless from git (#734): its edit, move and rename reviews say so.
  const demoGitops = body => body.ns === "lab" && body.name === "paperless"
    ? { by: "Flux", source: "Kustomization flux-system/apps", detected: true } : {};
  // Two cached app icons, so the paths run in the demo: one that answers, one that is gone (404).
  const DEMO_ICON_OK = "/api/icons/" + "a".repeat(64) + ".svg", DEMO_ICON_MISSING = "/api/icons/" + "b".repeat(64) + ".png";
  const workloads = [
    { name: "frigate", ns: "lab", kind: "Deployment", icon: DEMO_ICON_OK, update_mode: "auto", host_restart: "stop", group: "Home", group_tier: "critical", failover: "wait", prefers: "harvester-node2", prefers_balance: true, desired: 1, ready: 1, uptime: 472221,
      cpu: 0.84, mem_mb: 1840, nodes: ["harvester-node2"], hardware: ["igpu", "coral_usb"],
      images: ["ghcr.io/blakeblackshear/frigate:stable"], ports: [{ port: 5000, ip: "192.0.2.214", name: "web", primary: true }, { port: 8554, ip: "192.0.2.214", name: "rtsp" }], claims: ["frigate-config"],
      pod_count: 1, container_count: 1, pods: [pod("frigate", "harvester-node2", "ghcr.io/blakeblackshear/frigate:stable")] },
    { name: "home-assistant", ns: "lab", kind: "Deployment", icon: DEMO_ICON_MISSING, failover: "move", group: "Home", group_tier: "critical", desired: 1, ready: 1, uptime: 912400,
      cpu: 0.31, mem_mb: 738, nodes: ["harvester-node1"], hardware: [],
      images: ["ghcr.io/home-assistant/home-assistant:stable"], ports: [{ port: 8123, ip: "192.0.2.215" }],
      pod_count: 1, container_count: 1, pods: [pod("home-assistant", "harvester-node1", "ghcr.io/home-assistant/home-assistant:stable")] },
    { name: "paperless", ns: "lab", kind: "Deployment", failover: "slow", desired: 1, ready: 1, uptime: 220190,
      schedule: { stop: "01:00", start: "07:00", days: [0, 1, 2, 3, 4], tz: "UTC", since: 0 },
      cpu: 0.18, mem_mb: 512, nodes: ["harvester-node3"], hardware: [],
      images: ["ghcr.io/paperless-ngx/paperless-ngx:latest"], ports: [{ port: 8000, ip: "192.0.2.216" }],
      pod_count: 1, container_count: 1, pods: [pod("paperless", "harvester-node3", "ghcr.io/paperless-ngx/paperless-ngx:latest")] },
    // One pod on each host, with a pinned image (#873): the app card's pod list
    // shows each host whole and each pod by the part of its name that differs.
    { name: "edge-tunnel", ns: "lab", kind: "Deployment", failover: "custom", failover_seconds: 45, desired: 3, ready: 3, uptime: 351200,
      cpu: 0.03, mem_mb: 96, nodes: ["harvester-node1", "harvester-node2", "harvester-node3"], hardware: [],
      images: [demoTunnelImage], ports: [], pod_count: 3, container_count: 3,
      pods: [["hwtkq", "harvester-node1", 0], ["x7k2p", "harvester-node2", 2], ["m4n9r", "harvester-node3", 0]].map(([suffix, node, restarts]) => ({
        ...pod("edge-tunnel", node, demoTunnelImage), name: `edge-tunnel-55dd45c456-${suffix}`, restarts })) },
    // A first start part-way through its image, and a pod from before still stopping.
    { name: "doublecommander", ns: "lab", kind: "Deployment", failover: "move", desired: 1, ready: 0, uptime: 0,
      cpu: 0, mem_mb: 0, nodes: ["harvester-node1"], hardware: [], images: ["lscr.io/linuxserver/doublecommander:latest"],
      ports: [{ port: 3010, ip: "192.0.2.242" }], pod_count: 2, container_count: 2,
      pods: [
        { name: "doublecommander-796b957c77-g6sps", node: "harvester-node1", phase: "Pending", ready: false, restarts: 0,
          container_count: 1, pull: { state: "pulling", image: "lscr.io/linuxserver/doublecommander:latest", node: "harvester-node1",
            seconds: 48, percent: 37, done_bytes: 311 * 1024 ** 2, total_bytes: 842 * 1024 ** 2 },
          containers: [{ name: "doublecommander", image: "lscr.io/linuxserver/doublecommander:latest", kind: "app",
            state: "ContainerCreating", ready: false, restarts: 0 }] },
        { name: "doublecommander-796b957c77-cvfnm", node: "harvester-node1", phase: "Pending", ready: false, restarts: 0,
          terminating: true, container_count: 1,
          containers: [{ name: "doublecommander", image: "lscr.io/linuxserver/doublecommander:latest", kind: "app",
            state: "ImagePullBackOff", ready: false, restarts: 0,
            message: "Back-off pulling image \"lscr.io/linuxserver/doublecommander:latest\": failed to resolve reference: dial tcp: lookup lscr.io: i/o timeout" }] }] },
    // Homestead itself: its Stop asks first, since it takes this page with it.
    { name: "homestead", ns: "lab", kind: "Deployment", group: "Homestead", self: true, platform: "Homestead", homestead: "self", desired: 1, ready: 1, uptime: 86400,
      cpu: 0.04, mem_mb: 88, nodes: ["harvester-node1"], hardware: [],
      images: [`ghcr.io/homestead-lab/homestead:${DEMO_RELEASE}`], ports: [{ port: 8088, ip: "192.0.2.242" }],
      pod_count: 1, container_count: 1, pods: [pod("homestead", "harvester-node1", `ghcr.io/homestead-lab/homestead:${DEMO_RELEASE}`)] },
    { name: "homestead-smb", ns: "lab", kind: "Deployment", group: "Homestead", managed_smb: true, platform: "Homestead", homestead: "smb",
      desired: 1, ready: 1, uptime: 86400, cpu: 0.01, mem_mb: 40, nodes: ["harvester-node2"], hardware: [],
      images: ["dperson/samba:latest"], ports: [{ port: 445, ip: "192.0.2.245" }],
      pod_count: 1, container_count: 1, pods: [pod("homestead-smb", "harvester-node2", "dperson/samba:latest")] },
  ];
  // For scripts/check_icon_retries.mjs: a browser check changes an app under an open "…" menu.
  window.__demoWorkloads = workloads;
  const storage = { cap_gb: 1392, avail_gb: 906, used_gb: 486, used_pct: 34.9,
    minimum_free_pct: 20,
    provisioned_gb: 670, actual_gb: 224, volumes: 8, healthy: 6, degraded: 1,
    faulted: 0, detached: 1, unknown: 1, attached: 7,
    disks: [{ node: "harvester-node1", cap_gb: 464, avail_gb: 312, sched_gb: 190 },
      { node: "harvester-node2", cap_gb: 464, avail_gb: 298, sched_gb: 210 },
      { node: "harvester-node3", cap_gb: 464, avail_gb: 296, sched_gb: 205 }],
    reasons: [{ name: "arr-dashboard-data", robustness: "degraded",
      reason: "no disk space to create the replicas required: 1 of 2 replicas scheduled" }] };
  const hardware = [
    { id: "igpu", name: "Intel/AMD iGPU", host_path: "/dev/dri", container_path: "/dev/dri", builtin: true },
    { id: "coral_usb", name: "Google Coral USB", host_path: "/dev/bus/usb", container_path: "/dev/bus/usb", builtin: false, usb_ids: ["18d1:9302"] },
  ];
  const volumes = [
    { name: "pvc-demo-frigate", pvc_name: "frigate-config", namespace: "lab", engine: "v1", attached_to: "frigate, homestead-smb",
      attached: ["frigate", "homestead-smb"],
      pod_status: "Running", state: "attached", robustness: "healthy", node: "harvester-node2",
      size_gb: 20, actual_gb: 27.8, used_pct: 19, replicas: 2,
      space_bytes: {head: 4080218112, snapshots: 25769803776, scheduled: 21474836480, system: 4294967296, merging: 0},
      copies: [{ node: "harvester-node2", disk: "OS disk", os: true, healthy: true, state: "running" },
        { node: "harvester-node3", disk: "nvme1n1", healthy: true, state: "running" }],
      filesystem: { used_gb: 3.8, capacity_gb: 19.6, used_pct: 19.4, source: "kubelet" },
      access_modes: ["ReadWriteOnce"], storage_class: "longhorn-r2", last_used_secs: 0 },
    { name: "pvc-demo-degraded", pvc_name: "arr-dashboard-data", namespace: "lab", attached_to: "arr-dashboard",
      attached: ["arr-dashboard"], node: "harvester-node1", state: "attached", robustness: "degraded",
      size_gb: 5, actual_gb: 3.1, used_pct: 62, replicas: 2, access_modes: ["ReadWriteOnce"],
      copies: [{ node: "harvester-node1", disk: "OS disk", os: true, healthy: true, state: "running" }],
      filesystem: { used_gb: 2.8, capacity_gb: 4.8, used_pct: 58.3, source: "kubelet" },
      storage_class: "longhorn-r2", last_used_secs: 0, created: "2026-09-19T08:00:00Z",
      health_reason: "no disk space to create the replicas required: 1 of 2 replicas scheduled",
      conditions: [{ type: "Scheduled", status: "False", reason: "ReplicaSchedulingFailure",
        message: "no disk space to create the replicas required: 1 of 2 replicas scheduled" }],
      scheduling_error: "" },
    // A replica catching up after its node came back, and a backup being
    // restored into a new volume: both show Longhorn's live percentage.
    { name: "pvc-demo-rebuild", pvc_name: "jellyfin-config", namespace: "lab", attached_to: "jellyfin",
      attached: ["jellyfin"], node: "harvester-node3", state: "attached", robustness: "degraded",
      size_gb: 10, actual_gb: 4.6, used_pct: 46, replicas: 3, access_modes: ["ReadWriteOnce"],
      copies: [{ node: "harvester-node1", disk: "OS disk", os: true, healthy: true, state: "running" },
        { node: "harvester-node2", disk: "OS disk", os: true, healthy: false, rebuilding: true, state: "rebuilding" },
        { node: "harvester-node3", disk: "OS disk", os: true, healthy: true, state: "running" }],
      filesystem: { used_gb: 4.2, capacity_gb: 9.8, used_pct: 42.9, source: "kubelet" },
      storage_class: "longhorn-r3", last_used_secs: 0, pod_status: "Running",
      health_reason: "a replica is rebuilding; the volume is readable and writable meanwhile",
      rebuild: { pct: 63, replicas: 1, error: "" } },
    { name: "pvc-demo-restore", pvc_name: "paperless-data-restored", namespace: "lab", attached_to: "",
      attached: [], node: "harvester-node1", state: "attached", robustness: "degraded",
      size_gb: 20, actual_gb: 7.4, used_pct: 37, replicas: 2, access_modes: ["ReadWriteOnce"],
      storage_class: "longhorn-r2", last_used_secs: 0, pod_status: "",
      restore: { pct: 41, error: "" } },
    { name: "pvc-demo-scratch", pvc_name: "scratch-test", namespace: "lab", engine: "v1", attached_to: "",
      pod_status: "", state: "detached", robustness: "unknown", node: "",
      // Longhorn reports this on a resting volume; it is not a fault.
      health_reason: "", size_gb: 5, actual_gb: 0.2, used_pct: 4, replicas: 2,
      access_modes: ["ReadWriteOnce"], storage_class: "longhorn-r2", last_used_secs: 2400,
      // Nothing refers to it: the kind to think about deleting.
      used_by: [] },
    // A stopped container's volume: detached, and its data waiting for it.
    { name: "pvc-demo-nextcloud", pvc_name: "nextcloud-data", namespace: "lab", attached_to: "",
      pod_status: "", state: "detached", robustness: "unknown", node: "", health_reason: "",
      size_gb: 100, actual_gb: 38.2, used_pct: 38, replicas: 2, access_modes: ["ReadWriteOnce"],
      storage_class: "longhorn-r2", last_used_secs: 86400 * 6, used_by: ["Deployment/nextcloud"],
      // Detached a copy short: Longhorn will not rebuild it until something attaches it.
      copies_short: { whole: 1, wanted: 2, offline: "ignored" } },
    // An original kept after a storage class change: its claim is the copy now.
    { name: "pvc-7f3e9c1a-2b44-4d1b-9a55-0c1f2e3d4a5b", pvc_name: "mosquitto-appdata", namespace: "lab", attached_to: "",
      pod_status: "", state: "detached", robustness: "unknown", node: "", health_reason: "",
      size_gb: 10, actual_gb: 0.3, used_pct: 3, replicas: 2, access_modes: ["ReadWriteOnce"],
      storage_class: "longhorn-r2", last_used_secs: 86400 * 2, used_by: null, unclaimed: true },
  ];
  // Only an app with a port has an address and a service; edge-tunnel has none.
  const exposed = workloads.filter(row => row.ports.length);
  const network = {
    controller: { name: "kube-vip", installed: true, desired: 3, ready: 3, healthy: true,
      mode: "ARP Service controller · explicit virtual IP allocation" },
    summary: { services: 8, app_services: 3, load_balancers: 3, vips: 3,
      listeners: 3, unhealthy: 0, ready_endpoints: 3 },
    available_vips: ["192.0.2.230", "192.0.2.231", "192.0.2.217", "192.0.2.218"], available_vip_count: 4,
    registered_vips: [{ ip: "192.0.2.214", label: "Frigate", free: false, used_by: ["lab/frigate"] },
      { ip: "192.0.2.230", label: "Shares", free: true, used_by: [] },
      { ip: "192.0.2.231", label: "Spare", free: true, used_by: [] }],
    vip_labels: { "192.0.2.214": "Frigate", "192.0.2.230": "Shares", "192.0.2.231": "Spare" },
    platform_addresses: { "192.0.2.210": "kube-system/ingress-expose" }, foreign_addresses: {},
    platform_clashes: [], shared_vip: { ip: "192.0.2.242", problem: "" },
    node_ips: ["192.0.2.207", "192.0.2.208", "192.0.2.210"], conflicts: [],
    pools: [{ name: "lab-pool", ready: true, total: 6, reported_available: 2,
      ranges: [{ start: "192.0.2.214", end: "192.0.2.219", candidate_count: 6 }] }],
    workloads: [...workloads.map(row => ({ namespace: row.ns, name: row.name, replicas: row.desired,
      ports: row.ports.map(port => ({ name: "web", port: port.port, protocol: "TCP" })) })),
      // A pod-network VM can be exposed like an app; the bridged ones use their LAN address.
      { namespace: "lab", name: "ubuntu-test", kind: "VirtualMachine", replicas: 1, ports: [] }],
    vips: exposed.map(row => ({ ip: row.ports[0].ip, shared: false, services: 1,
      listeners: [{ namespace: row.ns, service: row.name, port: row.ports[0].port,
        protocol: "TCP", access: `http://${row.ports[0].ip}:${row.ports[0].port}`,
        browser: true, health: "healthy" }] })),
    services: exposed.map(row => ({ namespace: row.ns, name: row.name, type: "LoadBalancer",
      system: false, managed: true, cluster_ip: `10.43.0.${20 + workloads.indexOf(row)}`,
      external_ips: [row.ports[0].ip], assigned_ips: [row.ports[0].ip], requested_ips: [row.ports[0].ip],
      vip_host: "harvester-node1", selector: { app: row.name }, targets: [row.name],
      ports: [{ name: "web", port: row.ports[0].port, target_port: row.ports[0].port,
        protocol: "TCP", access: `http://${row.ports[0].ip}:${row.ports[0].port}`, browser: true }],
      endpoints: { ready: [{ addresses: [`10.42.0.${30 + workloads.indexOf(row)}`],
        node: row.nodes[0], target_kind: "Pod", target: row.pods[0].name }], not_ready: [], ports: [] },
      ready_endpoints: 1, not_ready_endpoints: 0, health: "healthy", reason: "1 ready endpoint",
      orphaned: false })).concat([{ namespace: "lab", name: "sonarr-old", type: "LoadBalancer",
      system: false, managed: true, cluster_ip: "10.43.0.44", external_ips: ["192.0.2.246"],
      assigned_ips: ["192.0.2.246"], requested_ips: ["192.0.2.246"], vip_host: "harvester-node1",
      selector: { app: "sonarr-old" }, targets: [], orphaned: true,
      ports: [{ name: "web", port: 8989, target_port: 8989, protocol: "TCP",
        access: "http://192.0.2.246:8989", browser: true }],
      endpoints: { ready: [], not_ready: [], ports: [] }, ready_endpoints: 0,
      not_ready_endpoints: 0, health: "unavailable",
      reason: "No ready endpoints match the Service selector" }]),
    ingresses: [],
  };
  /* Nodes & addresses: node1 answers for the management address and the app
     virtual IPs; the file shares' address is answered for but missing from its
     Service's status, the state Homestead writes back (ServiceLB empties it on k3s and RKE2). */
  const listener = (port, service, workloads, ready = 1) => ({ port, protocol: "TCP", namespace: service === "ingress-expose" ? "kube-system" : "lab", service, workloads, ready });
  const place = (ip, node, listeners, state = "ok", reason = "") => ({ ip, kind: "vip", node, controller: "kube-vip", listeners,
    services: [], unrouted: state === "unrouted" ? [{ namespace: "lab", name: "homestead-smb" }] : [], ready: 1, announced: !!node, state, reason });
  network.addresses = {
    nodes: nodes.map(n => ({ name: n.name, ips: [demoNodeIps[n.name]], ready: n.status === "Ready", control_plane: n.roles.includes("control-plane"),
      vips: n.name === "harvester-node1" ? ["192.0.2.210", "192.0.2.214", "192.0.2.215", "192.0.2.216", "192.0.2.242", "192.0.2.245"]
        : n.name === "harvester-node3" ? ["192.0.2.217"] : [] })),
    addresses: [
      ...Object.entries(demoNodeIps).map(([node, ip]) => ({ ip, kind: "node", node, controller: "", listeners: [], services: [], unrouted: [], ready: 0, announced: false, state: "ok", reason: "" })),
      place("192.0.2.210", "harvester-node1", [listener(443, "ingress-expose", [])]),
      place("192.0.2.214", "harvester-node1", [listener(5000, "frigate", ["frigate"])]),
      place("192.0.2.215", "harvester-node1", [listener(8123, "home-assistant", ["home-assistant"])]),
      place("192.0.2.216", "harvester-node1", [listener(8000, "paperless", ["paperless"])]),
      place("192.0.2.217", "harvester-node3", [listener(22, "ubuntu-ssh", ["VirtualMachine/ubuntu"])]),
      place("192.0.2.242", "harvester-node1", [listener(3010, "doublecommander", ["doublecommander"]), listener(8088, "homestead", ["homestead"])]),
      place("192.0.2.245", "harvester-node1", [listener(445, "homestead-smb", ["homestead-smb"])], "unrouted",
        "harvester-node1 answers for 192.0.2.245, but lab/homestead-smb does not carry it, so connections to its ports are refused"),
    ],
    problems: 1,
    kept: [{ at: Math.floor(Date.now() / 1000) - 3600, namespace: "lab", name: "homestead-objectstore", ips: ["192.0.2.242"], node: "harvester-node1" }],
  };
  const deployOptions = {
    deployments: workloads.filter(w => w.ns === "lab").map(w => ({ name: w.name,
      containers: w.pods[0].containers.map(c => c.name),
      volumes: w.name === "frigate" ? [{ name: "config", kind: "pvc", source: "frigate-config" }] : [] })),
    pvcs: volumes.map(v => ({ name: v.pvc_name, size: `${v.size_gb}Gi`, status: "Bound",
      access_modes: v.access_modes, storage_class: v.storage_class,
      robustness: v.robustness, node: v.node, migratable: v.storage_class === "longhorn-r2",
      workloads: v.attached || [] })),
    storage_classes: ["harvester-longhorn", "longhorn", "longhorn-r2"],
    shared_storage_classes: ["longhorn"],
    storage_class_facts: {
      "harvester-longhorn": { replicas: "3", migratable: true, encrypted: false, expandable: true, reclaim: "Delete", default: true },
      longhorn: { replicas: "3", migratable: false, encrypted: false, expandable: true, reclaim: "Delete", default: false },
      "longhorn-r2": { replicas: "2", migratable: true, encrypted: false, expandable: true, reclaim: "Retain", default: false },
    },
  };
  // Starts after (#746): home-assistant and paperless start after postgres,
  // which these fixtures have stopped, so paperless's new pod waits for it.
  // The healthy scenario starts postgres and paperless (below). Added after
  // the network fixtures, which give every other app an address of its own.
  const demoStartsAfter = { "lab/home-assistant": ["postgres"], "lab/paperless": ["postgres"], "lab/doublecommander": ["postgres"] };
  // Flux applies doublecommander: Edit shows the lines to commit, and they aren't committed yet.
  const demoManaged = { "lab/doublecommander": "Flux" };
  // The Starts after hint: a broker found in the app's settings, with no rule for it. Frigate
  // has no setting ("No start order"); home-assistant has a rule for postgres ("Start order:
  // 1 missing"). Edit's form gets the rule; the Apps rows only the app and what it provides.
  const demoStartsHint = {
    "lab/home-assistant": [{ ns: "lab", app: "mosquitto", service: "mosquitto", port: 1883, provides: "broker" }],
    "lab/frigate": [{ ns: "lab", app: "mosquitto", service: "mosquitto", port: 1883, provides: "broker" }],
  };
  workloads.push({ name: "postgres", ns: "lab", kind: "Deployment", failover: "move", desired: 0, ready: 0, uptime: 0,
    cpu: 0, mem_mb: 0, nodes: [], hardware: [], images: ["docker.io/library/postgres:17"], ports: [], claims: ["postgres-data"],
    pod_count: 0, container_count: 1, pods: [] });
  for (const w of workloads) {
    const after = demoStartsAfter[`${w.ns}/${w.name}`] || [];
    const managed = !!demoManaged[`${w.ns}/${w.name}`];
    Object.assign(w, { starts_after: after, start_unreadable: false, start_gate: !after.length ? "none" : managed ? "missing" : "rendered", start_wait: null,
      start_setting: after.length ? { after: after.map(app => ({ ns: "lab", app, gone: false })), timeout: 300, on_timeout: "start", managed } : null,
      start_hint: (demoStartsHint[`${w.ns}/${w.name}`] || []).map(h => ({ ns: h.ns, app: h.app, provides: h.provides })) });
  }
  Object.assign(workloads.find(w => w.name === "paperless"), { ready: 0, uptime: 0, cpu: 0, mem_mb: 0,
    start_wait: { waiting_for: ["postgres"], since: Math.floor(Date.now() / 1000) - 140 },
    pods: [{ name: "paperless-5d9c7b6f4-x2k8q", node: "harvester-node3", phase: "Pending", ready: false, restarts: 0, container_count: 1,
      containers: [{ name: "paperless", image: "ghcr.io/paperless-ngx/paperless-ngx:latest", kind: "app", state: "PodInitializing", ready: false, restarts: 0 }] }] });
  // The answers, by path. The demo-<area>.js files add theirs; demo-scenarios.js, last,
  // sets the scenario on them. Their tags follow this file's in index.html.
  const responses = {};
  const original = window.fetch.bind(window);
  const ago = minutes => Math.floor(Date.now() / 1000) - minutes * 60;
  // What the demo files share while they load (demo-scenarios.js removes it).
  window.__homesteadDemo = { live, scenario, DEMO_RELEASE, withHealth, nodes, demoUptime, demoDisks, demoNodeIps, pod,
    demoPlatform, demoVms, demoState, demoGitops, DEMO_ICON_OK, workloads, storage, hardware, volumes, network, place,
    deployOptions, demoStartsAfter, demoManaged, demoStartsHint, responses, ago };
  // On the live demo, say so on every page.
  if (live) {
    const banner = () => {
      if (document.getElementById("demoBanner")) return;
      const bar = document.createElement("div");
      bar.id = "demoBanner";
      bar.className = "demobanner";
      bar.innerHTML = `Live demo · ${scenario === "healthy" ? "healthy cluster" : scenario + " scenario"}: made-up data, and nothing done here is saved. `
        + '<a href="https://github.com/homestead-lab/homestead" target="_blank" rel="noopener">Homestead on GitHub</a>';
      document.body.prepend(bar);
    };
    if (document.body) banner(); else document.addEventListener("DOMContentLoaded", banner);
  }
  window.fetch = async function (input, init) {
    const url = new URL(typeof input === "string" ? input : input.url, location.origin);
    if (!url.pathname.startsWith("/api/")) return original(input, init);
    const key = url.pathname === "/api/image-updates" ? "/api/image-updates" : url.pathname;
    if (url.pathname.startsWith("/api/icons/")) {
      (window.__iconRequests ||= []).push(url.pathname);   // for scripts/check_icon_retries.mjs: the demo answers in the page, so no network request shows
      if (url.pathname === DEMO_ICON_MISSING) return new Response("not found", { status: 404, headers: { "Content-Type": "text/plain" } });
      // A small camera, so the public demo shows a picture rather than a grey square.
      const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#2563eb"/>'
        + '<rect x="12" y="22" width="30" height="22" rx="4" fill="#fff"/><path d="M42 29l10-6v18l-10-6z" fill="#fff"/><circle cx="27" cy="33" r="6" fill="#2563eb"/></svg>';
      return new Response(svg, { status: 200, headers: { "Content-Type": "image/svg+xml" } });
    }
    if (key === "/api/auth/preferences/dashboard") {
      const storageKey = `homestead.demo.dashboard.${typeof ME === "string" ? ME : "demo"}`;
      let saved;try {saved=JSON.parse(localStorage.getItem(storageKey));}catch{}
      saved ||= {revision:null,layout:null};
      if(init?.method === "POST") {
        const body=JSON.parse(init.body);
        if(body.revision!==saved.revision)return new Response(JSON.stringify({error:"The dashboard changed in another session. Cancel and open the editor again to load the latest layout."}),{status:409,headers:{"Content-Type":"application/json"}});
        saved={revision:crypto.randomUUID(),layout:body.layout};localStorage.setItem(storageKey,JSON.stringify(saved));
      }
      return new Response(JSON.stringify(saved),{status:200,headers:{"Content-Type":"application/json"}});
    }
    if (key === "/api/diagnostics/download") return new Response("Homestead demo diagnostics; no cluster logs were collected.\n", { headers: { "Content-Type": "text/plain" } });
    // Asked of a linked cluster: the branch office runs an older Homestead, which does
    // not yet tag its own parts, with a release waiting.
    const cluster = init?.headers?.["X-Homestead-Cluster"];
    if (cluster && key === "/api/image-updates") {
      const branchReport = { checked_at: new Date().toISOString(), updates: 0, errors: 0, workloads: [
        { ns: "lab", name: "homestead", available: true, can_rollback: true, images: [{ container: "homestead",
          deployed: "ghcr.io/homestead-lab/homestead:2.8.200", candidate: "ghcr.io/homestead-lab/homestead:2.10.0", candidate_tag: "2.10.0", available: true }] },
        { ns: "lab", name: "jellyfin", available: false, can_rollback: false, images: [] }] };
      return new Response(JSON.stringify(branchReport), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    if (key === "/api/image-updates/channel" && init?.method === "POST") {
      const channel = JSON.parse(init.body).channel;
      if (!["prod", "dev"].includes(channel)) return new Response(JSON.stringify({ error: "update channel must be prod or dev" }), { status: 400 });
      responses["/api/settings"].updates.channel = channel;
      const report = responses["/api/image-updates"];
      report.channel = channel;
      const image = report.workloads.find(w => w.homestead === "self").images[0];
      // Samples ahead of any release cut so far: a version bump rewrites the
      // running version everywhere in this file, and a sample equal to it was
      // offered as an update to itself.
      image.candidate_tag = channel === "dev" ? "2.11.0-dev.1" : "2.11.0";
      image.candidate = "ghcr.io/homestead-lab/homestead:" + image.candidate_tag;
      return new Response(JSON.stringify(responses["/api/settings"]), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    // A change to the app settings is kept for the visit, so a switch stays where it was put.
    if (key === "/api/settings" && init?.method === "POST") {
      const sent = JSON.parse(init.body || "{}");
      if (sent.mcp) responses["/api/settings"].mcp = { enabled: !!sent.mcp.enabled };
      if (sent.metrics) responses["/api/settings"].metrics = { enabled: !!sent.metrics.enabled };
      if (sent.updates?.maintenance) responses["/api/settings"].updates.maintenance = sent.updates.maintenance;
      if (sent.audit) responses["/api/settings"].audit = { file: sent.audit.file !== false };
      return new Response(JSON.stringify({ ok: true, ...responses["/api/settings"] }), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    const configured = responses[key];
    let value = typeof configured === "function" ? configured(url, init) : configured;
    // An answer that is not 200 (a refusal), as the server would send it.
    if (value instanceof Response) return value;
    // The live demo: a change the demo has no answer for is taken, and kept nowhere.
    if (value === undefined && live && (init?.method || "GET") !== "GET") value = { ok: true, detail: "Demo: nothing is saved" };
    if (value === undefined) return new Response(JSON.stringify({ error: `Demo endpoint not available: ${url.pathname}` }), { status: 404, headers: { "Content-Type": "application/json" } });
    return new Response(JSON.stringify(value), { status: 200, headers: { "Content-Type": "application/json" } });
  };
})();
