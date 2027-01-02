/* The demo's answers for hosts and the cluster: /api/node*, /api/cluster/*, OS updates, the host
   console, hardware, uptime, power schedules, passthrough, the platform. Loaded after demo.js (see
   there). */
(function (D) {
  if (!D) return;
  const { scenario, DEMO_RELEASE, nodes, demoUptime, demoPlatform, demoVms, DEMO_ICON_OK, workloads, hardware,
    responses } = D;
  // The hosts' waiting OS updates, for /api/os-updates and its preview.
  const demoOsPackage = (name, security = false) => ({ name, security });
  const DEMO_OS_WAITING = {
    "harvester-node1": [demoOsPackage("linux-image-6.8.0-90-generic", true), demoOsPackage("openssl", true), demoOsPackage("curl")],
    "harvester-node2": [],
    "harvester-node3": [demoOsPackage("openssl", true), demoOsPackage("vim")],
  };
  // Why an update would leave Homestead's own host unrestarted: the one sentence
  // (restart_refusal) and the same reasons as parts (restart_reasons, #1494).
  const DEMO_OS_REFUSAL = "some workloads have no other host to run on; a volume has its only healthy copy on this host: "
    + "lab/nextcloud-data, lab/paperless-data (the settings do not accept that)";
  const DEMO_OS_SETTING = '"Restart a host even when a volume has its only healthy copy there" in the Host updates settings';
  const DEMO_OS_REASONS = [
    { kind: "stranded", text: "1 workload has no other host to run on.", count: 1, names: ["lab/paperless"],
      clears: "Only a person can accept stopping it, in this host's Restart host… review." },
    { kind: "single-copy", text: "2 volumes have their only healthy copy on this host.", count: 2, names: ["lab/nextcloud-data", "lab/paperless-data"],
      clears: `Turn on ${DEMO_OS_SETTING}, or wait until Longhorn has rebuilt copies on two other hosts.` },
  ];
  // What would keep a host from draining (homestead_drain_blockers' rows), one of each kind.
  const demoDrainBlockers = node => {
    const there = "harvester-node2", row = (id, kind, what, why, fix, extra = {}) =>
      ({ id, kind, what, why, fix, can_remove: false, records: [], ...extra });
    return [
      ...(window.__demoOrphansRemoved ? [] : [row(`engine-orphans:${node}`, "engine-orphans",
        `2 Longhorn orphan records on ${node} for volumes pvc-demo-frigate, pvc-demo-ha, now running on ${there}`,
        `Each record keeps a leftover engine process on ${node}'s instance-manager. Longhorn keeps the instance-manager, and its disruption budget at 0, while it still runs engines, so the drain cannot evict it. Longhorn does not remove records of leftover processes by itself on this cluster (its orphan-resource-auto-deletion setting does not include instance).`,
        `Remove these orphan records in the restart review: Longhorn then stops the leftover processes. The volumes keep running on ${there}.`,
        { can_remove: true, records: ["pvc-demo-frigate", "pvc-demo-ha"].map((volume, i) => ({ name: `orphan-demo-${i + 1}`,
          uid: `demo-orphan-uid-${i + 1}`, resourceVersion: String(6001 + i), engine: `${volume}-e-0`, engine_node: there })) })]),
      row(`other-orphans:${node}`, "other-orphans", `1 other Longhorn orphan record on ${node}: replica-data pvc-demo-paperless-a1b2c3d4`,
        `Longhorn keeps what an orphan record names on ${node} until the record is removed. An instance record can keep ${node}'s instance-manager from stopping. Longhorn does not remove records of leftover volume data by itself on this cluster (its orphan-resource-auto-deletion setting does not include replica-data).`,
        "Check each in Longhorn before removing it. An instance record whose volume runs elsewhere and is healthy can go; removing a replica-data record deletes an on-disk copy of the volume's data, which may be its last copy, so remove one only once the volume is healthy on other hosts."),
      row(`engines-elsewhere:${node}`, "engines-elsewhere",
        `${node}'s Longhorn instance-manager still lists engine pvc-demo-paperless-e-0 (now on ${there}), which no longer runs on ${node}`,
        `Longhorn keeps ${node}'s instance-manager, and its disruption budget at 0, while it lists engines, so the drain cannot evict it.`,
        "Longhorn normally records these as orphans within minutes; review the restart again then. If they stay, check the instance-manager in Longhorn."),
      row("stuck-pod:lab/paperless-5c9d", "stuck-pod",
        `Pod lab/paperless-5c9d on ${node} has been terminating for 17 min past its grace period and still holds volume pvc-demo-paperless attached there`,
        `Its phase is Running. While it exists its volumes stay attached to ${node}, so their storage cannot leave the host.`,
        "Find out why it does not stop (its events, the host's kubelet) before force-deleting it: a force delete of a pod whose containers still run can leave two writers on one volume."),
      row("stuck-attachment:csi-demo-old", "stuck-attachment",
        `Volume pvc-demo-old is still attached to ${node} (attachment csi-demo-old), but no pod on ${node} uses it`,
        `While it is attached its storage stays on ${node}, so Longhorn keeps its engine there and the drain cannot finish.`,
        "Check why it was not detached: a pod that was force-deleted, or the host still has it mounted. Homestead does not detach it."),
      row("unread:attachments", "unread", "Homestead couldn't check the volume attachments: HTTP 403",
        "What it would show was not checked, so something there may still hold this host.",
        "Review the restart again; if this stays, check Homestead's access to the cluster."),
    ];
  };
  function demoPorts() {
    const nic = (name, extra = {}) => ({ name, kind: "nic", link: "up", speed_mbps: 2500, duplex: "full", mtu: 1500, driver: "igc",
      master: "", carries: [], uplink: false, errors: 0, flaps: 0, drops: 0, window_s: 3600, crc: 0, was_mbps: null, bond: null, bond_member: null, ...extra });
    const up = ["host address"], lan = ["host address", "lab/iot"];
    const hosts = {
      "harvester-node1": { node: "harvester-node1", available: true, uplink: "mgmt-br", conditions: [], ports: [
        nic("eno1", { master: "mgmt-br", carries: up, uplink: true }),
        nic("enp1s0", { link: "down", speed_mbps: null, duplex: null, driver: "r8169" }),
        { name: "mgmt-br", kind: "bridge", link: "up", carries: up, uplink: true, mtu: 1500 }] },
      "harvester-node2": { node: "harvester-node2", available: true, uplink: "mgmt-br", ports: [
        nic("enp1s0", { master: "mgmt-bo", carries: lan, uplink: true, bond_member: { state: "active", mii_status: "up", link_failure_count: 0 } }),
        nic("enp2s0", { master: "mgmt-bo", carries: lan, uplink: true, speed_mbps: 1000, was_mbps: 2500, errors: 142, crc: 139,
          bond_member: { state: "backup", mii_status: "up", link_failure_count: 2 } }),
        nic("enp3s0", { link: "down", speed_mbps: null, duplex: null, driver: "r8169" }),
        { name: "mgmt-bo", kind: "bond", link: "up", master: "mgmt-br", carries: lan, uplink: true, mtu: 1500,
          bond: { mode: "active-backup", slaves: ["enp1s0", "enp2s0"], active_slave: "enp1s0", mii_status: "up" } },
        { name: "mgmt-br", kind: "bridge", link: "up", carries: lan, uplink: true, mtu: 1500 }],
        conditions: [
          { key: "harvester-node2:enp2s0:slower", node: "harvester-node2", iface: "enp2s0", kind: "slower", severity: "degraded",
            title: "enp2s0 on harvester-node2 runs slower than the rest of mgmt-bo", body: "It negotiated 1 Gb/s; its bond peers run at 2.5 Gb/s. Usually a cable or a switch port." },
          { key: "harvester-node2:enp2s0:errors", node: "harvester-node2", iface: "enp2s0", kind: "errors", severity: "degraded",
            title: "enp2s0 on harvester-node2 is seeing errors", body: "142 errors in the last 60 minutes, 139 of them CRC errors. Usually a cable, a switch port or a failing NIC." }] },
      "harvester-node3": { node: "harvester-node3", available: true, uplink: "mgmt-br", ports: [
        nic("ens5", { master: "mgmt-bo", carries: up, uplink: true, bond_member: { state: "active", mii_status: "up" } }),
        nic("ens6", { master: "mgmt-bo", carries: up, uplink: true, bond_member: { state: "active", mii_status: "up" } }),
        { name: "mgmt-bo", kind: "bond", link: "up", master: "mgmt-br", carries: up, uplink: true, mtu: 1500,
          bond: { mode: "802.3ad", slaves: ["ens5", "ens6"], mii_status: "up", ad_partner_mac: "00:00:00:00:00:00" } },
        { name: "mgmt-br", kind: "bridge", link: "up", carries: up, uplink: true, mtu: 1500 }],
        conditions: [{ key: "harvester-node3:mgmt-bo:lacp", node: "harvester-node3", iface: "mgmt-bo", kind: "lacp", severity: "degraded",
          title: "The switch is not aggregating mgmt-bo on harvester-node3",
          body: "This 802.3ad bond has had no LACP partner for over two minutes: the switch ports are not one LACP group, so the bond uses one member at a time. Group the ports on the switch, or change the bond to active-backup." }] },
    };
    return { hosts, conditions: Object.values(hosts).flatMap(h => h.conditions), counts: { hosts: 3, ports: 7 } };
  }
  // What a declared maintenance adds to a host's record (host-maintenance.js).
  const demoWithDeclared = () => {
    const declared = window.__demoDeclared || {}, now = Math.floor(Date.now() / 1000);
    const nodes = Object.fromEntries(Object.entries(demoUptime.nodes).map(([name, u]) => [name, !declared[name] ? u : { ...u, maintenance: [...(u.maintenance || []),
      { start: declared[name].start, end: declared[name].until > now ? null : declared[name].until, reason: declared[name].reason, job: "demo-declared",
        ongoing: declared[name].until > now, declared: true, until: declared[name].until, released: false }] }]));
    return { ...demoUptime, nodes };
  };
  Object.assign(responses, {
    "/api/node/probe/install": { state: "installed",
      detail: "homestead-nodeprobe installed. Each host reports once its pod is ready." },
    "/api/node/probe/remove": { state: "absent", detail: "the node probe was removed" },
    "/api/node/probe/allocation": {installed: true, enabled: false, managed: false, directory: "",
      uid: "demo-probe", resource_version: "1", detail: "Placement checks are off (demo, so no host changes)",
      capacity: {blocked:false, blockers:[], warnings:[], nodes:[], fingerprint:"demo"}},
    "/api/nodes": nodes, "/api/nodes/uptime": () => demoWithDeclared(),
    // After the last host restart (#1290): everything it moved runs again.
    "/api/nodes/restart-ready": { node: "harvester-node2", finished_at: "2026-11-10T08:12:00Z", ready: true, not_running: [], short_of_copies: [] },
    "/api/lh/restart-prep": (url, init) => {
      if (init?.method === "POST") return { operation: { id: "demo-restart-prep" }, demo: true };
      const nodes = url.searchParams.getAll("node"), node = nodes.length === 1 ? nodes[0] : nodes, gb = 2 ** 30;
      return { node, volumes: [
        { claim: "media-library", actions: ["check"], total: 3, checked: 2, head: 0.2*gb, unchecked: 574*gb },
        { claim: "backup", actions: ["snapshot"], total: 0, checked: 0, head: 86*gb },
        { claim: "homeassistant-config", actions: [], total: 2, checked: 2, head: 0.4*gb },
        { claim: "frigate-media", actions: [], reason: "Excluded by the volume’s snapshot policy." },
      ].map(r => ({ ...r, node:nodes[0], namespace: "lab", volume: r.claim, token: "demo", margin: 920*gb })) };
    },
    // Each host's ports (host-ports.js): one plain uplink with a spare, one
    // bond running on a slow member with CRC errors, one LACP bond the switch
    // is not answering.
    // Harvester uplinks (host-ports.js): mgmt shown only, a data network
    // bonded on two hosts and missing on the third.
    // Bonding a k3s host's NICs (host-ports.js): a host on enp1s0 with a spare
    // enp2s0 at the same speed and enp3s0 without a cable.
    "/api/node/bond/inspect": (url, init) => ({ node: JSON.parse(init.body).node, address: "192.0.2.12/24", dhcp: true, problem: "",
      modes: ["active-backup", "802.3ad", "balance-alb", "balance-tlb"], rollback_seconds: 240,
      shape: { iface: "enp1s0", shape: "nic", bond: "", members: [], mode: "", carrier_nic: "enp1s0", bridge: "", file: "/etc/netplan/50-cloud-init.yaml" },
      nics: [{ name: "enp1s0", mac: "52:54:00:0a:00:01", carrier: true, speed: 2500, master: "" },
             { name: "enp2s0", mac: "52:54:00:0a:00:02", carrier: true, speed: 2500, master: "" },
             { name: "enp3s0", mac: "52:54:00:0a:00:03", carrier: false, speed: null, master: "" }] }),
    "/api/node/bond/preview": (url, init) => {
      const req = JSON.parse(init.body), members = req.members || [];
      const refusals = [];
      if (members.length < 2) refusals.push("a bond needs two or more NICs");
      if (members.includes("enp3s0") && !req.allow_down) refusals.push("enp3s0 has no link. Plug it in, or confirm that it belongs in the bond anyway.");
      if (req.mode === "802.3ad" && !req.lacp_confirmed) refusals.push("802.3ad needs the switch ports to be one LACP group: confirm they are, or choose active-backup, which works on any switch");
      return { node: req.node, action: req.action, bond: "bond0", members, mode: req.mode || "active-backup", primary: req.primary, keep: "",
        address: "192.0.2.12/24", carries_on: "bond0", renamed: true, refusals, digest: "demo", rollback_seconds: 240,
        shape: { iface: "enp1s0", shape: "nic", bridge: "", carrier_nic: "enp1s0" },
        warnings: ["the host's address moves to bond0. kube-vip restarts there, and on a cluster of several hosts k3s restarts so flannel follows. Containers keep running"] };
    },
    "/api/node/bond": (url, init) => ({ ok: true, detail: `${JSON.parse(init.body).node}'s network is changing; follow it under Jobs` }),
    "/api/nodes/ports": url => {
      const report = demoPorts();
      const node = url.searchParams.get("node");
      return node ? report.hosts[node] || { node, available: false, ports: [], conditions: [], reason: "No node probe answers on this host." } : report;
    }, "/api/node/hp-power": () => ({saved: false}),
    "/api/node": (url, init) => {
      // The DR site is off (demo-move.js): as the server answers for a cluster it cannot reach.
      if (init?.headers?.["X-Homestead-Cluster"] === "c3beef") return new Response(JSON.stringify({ error: "DR site did not answer: timed out", cluster: "DR site", unreachable: true }),
        { status: 502, headers: { "Content-Type": "application/json" } });
      const name = url.searchParams.get("name") || "";
      // The linked cluster's hosts (demo-move.js) are this one's under their own names.
      const twin = nodes[Number(name.match(/^branch-node(\d)$/)?.[1]) - 1];
      const host = nodes.find(n => n.name === name) || (twin ? { ...twin, name } : {});
      // A host an ended cluster upgrade left cordoned (scripts/audit_pages.mjs, node-page-cordoned-by-job).
      const by = window.__demoCordonedByJob;
      return by && by.node === host.name ? { ...host, schedulable: false, cordoned_by: by.holder } : host;
    },
    // A host's devices for VMs (passthrough.js): a GPU handed over, a NIC the host needs.
    "/api/passthrough/inspect": { node: "harvester-node1", harvester: false, iommu: true, cmdline_iommu: true, cpu: "intel", complete: true, kubevirt: true,
      pci: [
        { address: "0000:01:00.0", vendor: "10de", device: "1e87", class: "0300", class_name: "VGA compatible controller", name: "NVIDIA Corporation TU104 [GeForce RTX 2080]",
          driver: "vfio-pci", group: "12", boot_vga: false, nets: [], vfio: true, listed: true, permitted: true, problems: [], group_members: ["0000:01:00.1"], offered: true, resource: "homestead.io/pci-10de-1e87" },
        { address: "0000:01:00.1", vendor: "10de", device: "10f8", class: "0403", class_name: "Audio device", name: "NVIDIA Corporation TU104 HD Audio",
          driver: "vfio-pci", group: "12", boot_vga: false, nets: [], vfio: true, listed: true, permitted: true, problems: [], group_members: ["0000:01:00.0"], offered: true, resource: "homestead.io/pci-10de-10f8" },
        { address: "0000:03:00.0", vendor: "8086", device: "1533", class: "0200", class_name: "Ethernet controller", name: "Intel Corporation I210 Gigabit",
          driver: "igb", group: "15", boot_vga: false, nets: ["enp3s0"], vfio: false, listed: false, permitted: false, problems: ["it carries this host's network"], group_members: [], offered: true, resource: "homestead.io/pci-8086-1533" },
        { address: "0000:00:00.0", vendor: "8086", device: "3e30", class: "0600", class_name: "Host bridge", name: "Intel Corporation 8th Gen Core Host Bridge",
          driver: "skl_uncore", group: "0", boot_vga: false, nets: [], vfio: false, listed: false, permitted: false, problems: [], group_members: [], offered: false, resource: "" }],
      usb: [{ vendor: "1a6e", product: "089a", name: "Google Coral TPU (unflashed)", port: "1-4", resource: "homestead.io/usb-1a6e-089a", permitted: true },
        { vendor: "1cf1", product: "0030", name: "dresden elektronik ConBee II", port: "1-2", resource: "homestead.io/usb-1cf1-0030", permitted: false }], listed: [] },
    "/api/passthrough/resources": { sidecar: true, resources: [
      { resource: "homestead.io/pci-10de-1e87", kind: "pci", label: "NVIDIA Corporation TU104 [GeForce RTX 2080]", selector: "10DE:1E87", devices: [{node: "harvester-node1", address: "0000:01:00.0", group: "12"}], nodes: ["harvester-node1"] },
      { resource: "homestead.io/usb-1a6e-089a", kind: "usb", label: "Google Coral TPU (unflashed)", selector: "1a6e:089a", nodes: ["harvester-node1", "harvester-node3"] }] },
    // Hosts' OS (host-os.js): idle, with a kernel update on one host, a restart
    // waiting on another and a security fix on the third. window.__demoOsRun is
    // a run under way: POST /start makes one, and it ends after 40 s; the dialog
    // audit sets one with a time ahead, so that it stays running for its shot.
    "/api/os-updates/automatic": (url, init) => {
      const {security, cluster, soak_h} = JSON.parse(init.body);
      window.__demoAutomatic = {security, cluster, soak_h, revision:"demo"};
      return {ok:true, automatic:window.__demoAutomatic};
    },
    "/api/os-updates": () => {
      const run = window.__demoOsRun, now = Math.floor(Date.now() / 1000);
      const ended = run && Date.now() - run.at > 40000;
      const host = name => {
        const updates = ended && run.nodes.includes(name) ? [] : DEMO_OS_WAITING[name];
        return { os: "Ubuntu 24.04.3 LTS", updates, security: updates.filter(u => u.security).length,
          reboot: name === "harvester-node2", reboot_for: name === "harvester-node2" ? "linux-image-6.8.0-90-generic" : "",
          auto: { tool: "unattended-upgrades", on: true, reboots: name === "harvester-node3", held: !!run && !ended }, at: now - 15660 };
      };
      const lastRun = { id: "os-1", status: "succeeded", reason: "asked", finished: now - 396000, nodes: Object.keys(DEMO_OS_WAITING),
        message: "3 hosts done; 0 restarted; needing a restart: harvester-node2 (harvester-node2: some workloads have no other host to run on)",
        results: [{ node: "harvester-node2", ok: true, note: "updates installed, but the restart was not done: some workloads have no other host to run on", restart_needed: true }] };
      const every = run && run.nodes.length === 3;
      const monitoring = run && run.nodes.length > 1 && !run.skipped && Date.now() - run.at > 10000;
      return { applies: true, every_s: 21600, checking: { running: false, hosts: [], done: [], failed: {} },
        hosts: Object.fromEntries(Object.keys(DEMO_OS_WAITING).map(name => [name, host(name)])),
        automatic: window.__demoAutomatic || {security:false, cluster:false, revision:""},
        settings: { schedule: { enabled: false, days: ["sun"], hour: 3, tz: "Europe/London", offset_min: 60 }, reboot: "when-needed", one_copy: false, host_data: false, manage: "ubuntu",
          canary: "", soak_h: window.__demoAutomatic?.soak_h || 24 },
        // The hosts the first-host setting offers: not the leader's (harvester-node1).
        canary_choices: ["harvester-node2", "harvester-node3"],
        rollout: !run ? lastRun : ended
          ? { id: "os-2", status: "succeeded", reason: every ? "asked" : "asked-hosts", finished: now, nodes: run.nodes, results: [],
              message: `${run.nodes.length} host${run.nodes.length === 1 ? "" : "s"} done; 0 restarted` }
          : monitoring ? { id:"os-2", status:"running", nodes:run.nodes, index:1, results:[],
              message:`Monitoring ${run.nodes[0]} before updating the other hosts.`,
              os_monitoring:{id:"os-2", first:run.nodes[0], next:run.nodes[1], until:run.at / 1000 + 40, token:"demo"} }
          : { id: "os-2", status: "running", reason: every ? "asked" : "asked-hosts", nodes: run.nodes, index: run.skipped ? 1 : 0, node: { name: run.nodes[run.skipped ? 1 : 0] },
              message: run.skipped ? `Updating ${run.nodes[1]}` :
                `${run.nodes[0]}: installing ${DEMO_OS_WAITING[run.nodes[0]].length} updates`, results: [] },
        last: null };
    },
    "/api/os-updates/preview": url => {
      const DEMO_ONE_COPY = { node: "harvester-node2",
        refusal: "restarting leaves a volume with one healthy copy until the host is back: media/library, apps/uploads",
        reasons: [{ kind: "one-copy-left", text: "2 volumes would have one healthy copy left, on another host, until this host is back.",
          count: 2, names: ["media/library", "apps/uploads"],
          clears: 'They stay available. Allow this time, or turn on "Restart a host when every volume keeps a healthy copy on another host" under Settings on the OS updates card.' }] };
      const own = "harvester-node1", names = url.searchParams.getAll("node").sort((a, b) => (a === own) - (b === own) || a.localeCompare(b));
      // The first host (#1652): automatic, the one with the fewest apps that is not the leader's.
      const choices = names.length > 1 ? names.filter(n => n !== own) : [];
      if (url.searchParams.get("scope") === "security") return {
        security_only:true, restart_policy:"never", review_token:"demo-security", soak_s:86400,
        blocked:window.__demoOsRun ? "An OS update is running." : "",
        hosts:names.map(node => ({node, updates:(DEMO_OS_WAITING[node] || []).filter(u=>u.security && !u.name.startsWith("linux-image-"))}))
      };
      return { restart_policy: "when-needed", one_copy: false, blocked: window.__demoOsRun ? "An OS update is already running. It must end first." : "", review_token: "demo",
        first_host: { name: choices[0] || "", chosen: "", auto: choices[0] || "", fallback: "", choices }, soak_s: 86400,
        hosts: names.map(node => { const updates = DEMO_OS_WAITING[node] || []; return { node, ready: true, updates, security: updates.filter(u => u.security).length,
          reboot: node === "harvester-node2", reboot_for: node === "harvester-node2" ? "linux-image-6.8.0-90-generic" : "", at: Math.floor(Date.now() / 1000) - 15660,
          homestead_here: node === own, restart_refusal: node === own ? DEMO_OS_REFUSAL : node === DEMO_ONE_COPY.node ? DEMO_ONE_COPY.refusal : "",
          restart_reasons: node === own ? DEMO_OS_REASONS : node === DEMO_ONE_COPY.node ? DEMO_ONE_COPY.reasons : [],
          // Held only by the one-copy question (#1696): its review asks it.
          one_copy_ask: node === DEMO_ONE_COPY.node, restart_unread: "", busy: "" }; }) };
    },
    "/api/os-updates/skip-wait": () => {
      if (window.__demoOsRun) window.__demoOsRun.skipped = true;
      return {ok:true, detail:"Checking the first host before continuing the OS update."};
    },
    "/api/os-updates/start": (url, init) => {
      const nodes = JSON.parse(init?.body || "{}").nodes || ["harvester-node2", "harvester-node3", "harvester-node1"];
      window.__demoOsRun = { nodes, at: Date.now() };
      return { ok: true, rollout: {}, detail: `Updating ${nodes.length === 1 ? nodes[0] : `${nodes.length} hosts`}; follow it under Jobs` };
    },
    // Continue a run stopped after its first host (host-os.js osUpdatesContinue):
    // node2 still waits for its restart, held by a workload with nowhere to go.
    "/api/os-updates/continue": (url, init) => {
      if ((init?.method || "GET") === "POST") {
        window.__demoOsRun = { nodes: ["harvester-node2", "harvester-node3", "harvester-node1"], at: Date.now() };
        return { ok: true, rollout: {}, detail: "Continuing the update with harvester-node2. Follow it under Jobs." };
      }
      const host = (node, reboot) => ({ node, ready: true, updates: [], security: 0, reboot, reboot_for: reboot ? "linux-image-6.8.0-90-generic" : "",
        at: Math.floor(Date.now() / 1000) - 15660, homestead_here: node === "harvester-node1", restart_refusal: reboot ? DEMO_OS_REFUSAL : "",
        restart_reasons: reboot ? DEMO_OS_REASONS : [], restart_may_clear: false, restart_unread: "", busy: "" });
      return { restart_policy: "when-needed", one_copy: false, blocked: window.__demoOsRun ? "An OS update is already running. It must end first." : "",
        review_token: "demo", continues: "os-1", canary: "harvester-node2", credit_s: 0, soak_s: 86400,
        stopped: "harvester-node2 was updated first but not restarted, so the update stopped there and the other hosts were left as they are. "
          + "They follow only once harvester-node2 has run its updates for a day; needing a restart: harvester-node2 (some workloads have no other host to run on).",
        hosts: [host("harvester-node2", true), { ...host("harvester-node3", false), updates: DEMO_OS_WAITING["harvester-node3"] },
          { ...host("harvester-node1", false), updates: DEMO_OS_WAITING["harvester-node1"] }] };
    },
    "/api/os-updates/check": () => ({ ok: true, checking: { running: false, hosts: ["harvester-node1", "harvester-node2", "harvester-node3"], done: [], failed: {} } }),
    "/api/node/os": url => {
      const name = url.searchParams.get("name") || "harvester-node1", at = Math.floor(Date.now() / 1000) - 5400, gb = 1024 ** 3;
      const updates = [["libc6", true], ["openssl", true], ["linux-image-6.8.0-86-generic", true], ["tzdata", false], ["curl", false], ["python3.12", false]]
        .map(([pkg, security]) => ({ name: pkg, security }));
      // On k3s, Ubuntu 26.04: one host on a validated kernel, one on 7.0.0-43 (known to break VMs), one not yet validated.
      const k3s = demoPlatform !== "harvester", n = name.slice(-1);
      const kernel = !k3s ? "6.8.0-85-generic" : n === "1" ? "7.0.0-38-generic" : n === "2" ? "7.0.0-43-generic" : "7.0.0-44-generic";
      const kernelStatus = !k3s ? { status: "not-covered", kernel, key: "ubuntu-24.04-amd64" }
        : n === "1" ? { status: "validated", kernel, key: "ubuntu-26.04-amd64", tested: "2026-11-02" }
        : n === "2" ? { status: "bad", kernel, key: "ubuntu-26.04-amd64", affects: ["kubevirt"],
            reason: "AppArmor stacks unprivileged profile changes, so QEMU in KubeVirt cannot signal its own threads and every VM exits at start" }
        : { status: "untested", kernel, key: "ubuntu-26.04-amd64" };
      const facts = { os: k3s ? "Ubuntu 26.04.1 LTS" : "Ubuntu 24.04.3 LTS", id: "ubuntu", version: k3s ? "26.04" : "24.04", kernel, uptime_s: 1728000,
        kernel_status: {...kernelStatus, mode:window.__demoValidated?.host || "validated"},
        kernel_fallback: k3s && n === "2" && window.__demoValidated?.host === "any" ? "7.0.0-38-generic" : "",
        custom_kernel_fallback: k3s && n === "2" ? "7.0.0-38-generic" : "",
        package_manager: "apt", lists_at: at - 30000, updates, security: 3, reboot: name === "harvester-node2",
        reboot_for: name === "harvester-node2" ? "linux-image-6.8.0-85-generic" : "", failed_units: [], ntp: true,
        root_total_gb: 97.9, root_used_pct: 41, upgrading: false,
        auto: { tool: "unattended-upgrades", on: true, reboots: name === "harvester-node2", held: false }, last_upgrade: { ok: true, code: "0", at: at - 86400 * 9 }, at,
        disks: [{ name: "nvme0n1", size: 512 * gb, table: "gpt", fstype: "", mount: "", free: 0, partitions: [
            { name: "nvme0n1p1", start: 1024 ** 2, size: 1.05 * gb, fstype: "vfat", label: "", mounts: ["/boot/efi"], holds: [] },
            { name: "nvme0n1p2", start: 1.05 * gb, size: 2 * gb, fstype: "ext4", label: "", mounts: ["/boot"], holds: [] },
            { name: "nvme0n1p3", start: 3.05 * gb, size: 508.9 * gb, fstype: "LVM2_member", label: "", mounts: ["/"], holds: ["lvm"] }] },
          { name: "sda", size: 4000 * gb, table: "gpt", fstype: "", mount: "", free: 0, partitions: [
            { name: "sda1", start: 1024 ** 2, size: 3999 * gb, fstype: "ext4", label: "", mounts: ["/var/lib/longhorn"], holds: [] }] },
          { name: "sdb", size: 2000 * gb, table: "", fstype: "", mount: "", free: 0, partitions: [] }] };
      return { applies: true, every_s: 21600, hosts: { [name]: { ...facts,
        summary: { tone: "warn", text: `3 security updates${facts.reboot ? ", restart needed" : ""}` } } } };
    },
    "/api/node/smart": url => {
      const node = nodes.find(n => n.name === url.searchParams.get("node"));
      const disk = node?.temps?.disks?.find(d => d.name === url.searchParams.get("disk"));
      if (!disk?.smart) return { error: "Demo disk not found" };
      return { ...disk.smart, health_assessment: disk.health };
    },
    "/api/hardware/features": hardware,
    "/api/node/bridge/inspect": (url, init) => ({ node: JSON.parse(init.body).node, interface: "eth0", mac: "18:60:24:f5:e5:09",
      address: "192.0.2.109/24", dhcp: true, gateway: "192.0.2.1", file: "/etc/netplan/00-installer-config.yaml", netplan_id: "eth0",
      services: ["k3s"], bridge: "br0", problem: "", rollback_seconds: 240 }),
    "/api/node/bridge": (url, init) => ({ ok: true, detail: `${JSON.parse(init.body).node} is moving to br0. Follow it under Jobs.` }),
    "/api/host-console": { version: DEMO_RELEASE, enabled: true, hosts: 2, installed: 2, current: 1, settled: false, harvester: false, nodes: [
      { name: "node-1", ready: true, enabled: true, version: "2.8.243", current: false, detail: "Installed 2.8.243. Update available." },
      { name: "node-2", ready: true, enabled: true, current: true, version: DEMO_RELEASE, detail: `Installed ${DEMO_RELEASE}, which matches this release` },
      { name: "node-3", ready: true, native: true, detail: "Native Harvester console" }] },
    "/api/cluster/cleanup": {
      dead_nodes: [{ name: "harvester-node5", roles: [], since: "2026-09-21T02:14:00Z" }],
      stale_machines: [{ name: "custom-5f2c81a9e0d4", node: "harvester-node4", phase: "Deleting", stuck: true, created: "2026-08-01T10:00:00Z" }],
      stale_longhorn: [{ name: "harvester-node4", replicas: 0, only_copies: [] },
        { name: "harvester-node6", replicas: 1, only_copies: ["pvc-9a02"],
          why: "pvc-9a02: The copy on harvester-node5 is on a host that is also down." }],
      passwords: [{ name: "harvester-node4.node-password.rke2", node: "harvester-node4" }],
      pinned_volumes: [], pinned_workloads: [{ kind: "Deployment", namespace: "lab", name: "zigbee2mqtt", node: "harvester-node4" }],
      attachments: [] },
    "/api/cluster/cleanup/run": { ok: true, message: "Deleted" },
    "/api/cluster/removal": url => url.searchParams.get("node") === "harvester-node5" ? {
      node: "harvester-node5", ready: false, roles: [], since: "2026-09-21T02:14:00Z", ok: true,
      blockers: [], warnings: ["1 volume with no healthy copy on another host: pvc-3f1e. Removing the node gives up on that data.",
        "1 volume has a copy that is still being rebuilt. It does not hold all the data, and can finish only from a host with a healthy copy.",
        "2 volumes will rebuild the copy harvester-node5 held, on the remaining nodes."],
      lost_volumes: ["pvc-3f1e"], rebuilt_volumes: ["frigate-config", "paperless-data"], distribution: "harvester",
      lost_detail: [{ volume: "pvc-3f1e", namespace: "lab", claim: "scratch-cache", users: ["tdarr"],
        why: "The copy on harvester-node2 is still being rebuilt." }],
      pinned_volumes: [], pinned_workloads: [{ kind: "Deployment", namespace: "lab", name: "zigbee2mqtt" }],
      stuck: { pods: 7, vms: ["home-assistant-os"], attachments: 2, replicas: 2 },
      steps: ["Stop Longhorn scheduling new replicas to harvester-node5",
        "Delete the Kubernetes node harvester-node5 (RKE2 removes its etcd membership)",
        "Delete its Cluster API machine custom-8a1b2c3d", "Delete Longhorn's record of harvester-node5 once it holds no replicas"],
      gone_steps: ["Force-delete the 7 pods still bound to it, so their workloads start elsewhere",
        "Force-stop the 1 VM it was running (home-assistant-os), so each restarts on another host",
        "Release 2 volume attachments, so those volumes can attach on another node",
        "Delete the 1 replica record Longhorn keeps for it, so it rebuilds those volumes from their remaining copies; keep the records of 1 volume with no healthy copy on another host, so Longhorn still knows where that data is",
        "Finish its Cluster API machine's deletion if finalizers hold it",
        "Let 1 app pinned to it run on any host", "No volumes were kept on the host itself"],
      machine: { name: "custom-8a1b2c3d", namespace: "fleet-local" }, disk_jobs: [], disk_jobs_stay: "" } : ({ node: url.searchParams.get("node"), ready: true, roles: ["control-plane", "etcd"],
      since: "", ok: false, lost_volumes: [], rebuilt_volumes: ["frigate-config"],
      blockers: [`${url.searchParams.get("node")} is Ready. A running node re-registers itself, so it is not removed from here: put it in maintenance mode in Harvester, run /opt/rke2/bin/rke2-uninstall.sh on it, power it off, and come back when it shows Not ready.`],
      warnings: ["1 volume will rebuild the copy it held, on the remaining nodes."],
      steps: ["Stop Longhorn scheduling new replicas to it", "Delete the Kubernetes node (RKE2 removes its etcd membership)",
        "Delete its Cluster API machine", "Delete Longhorn's record of it once it holds no replicas"],
      gone_steps: [], stuck: { pods: 0, vms: [], attachments: 0, replicas: 0 },
      machine: { name: "custom-1", namespace: "fleet-local" }, disk_jobs: [], disk_jobs_stay: "" }),
    "/api/cluster/remove-node": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      return { ok: true, node: body.node, log: [
        `Longhorn stopped scheduling to ${body.node}`,
        ...(body.gone ? ["Force-stopped the 1 VM it was running", `Force-deleted 7 pods bound to ${body.node}`, "Released 2 volume attachments"] : []),
        `Deleted node ${body.node}`, "Deleted Cluster API machine custom-8a1b2c3d",
        ...(body.gone ? ["Cleared the finalizers holding machine custom-8a1b2c3d", "Deleted 1 volume copy record. Longhorn rebuilds those volumes from their remaining copies.",
          `Kept the copy records of 1 volume with no healthy copy on another host (pvc-3f1e), so Longhorn still knows where that data is. Longhorn keeps its record of ${body.node} until that volume has a healthy copy on another host, or is restored from a backup or deleted.`]
          : [`Deleted Longhorn's record of ${body.node}`])] };
    },
    "/api/cluster/shutdown/plan": () => ({ready: !window.__demoShutdownBlocked, blockers: window.__demoShutdownBlocked ? ['Gracefully stop these VMs first: default/home-assistant-os', 'lab/paperless: disruption budget permits no verified eviction'] : [],
      confirm:'SHUT DOWN CLUSTER', review_token:'demo-shutdown', nodes: nodes.map(n => ({name:n.name, cordoned:false})), pods:12, volumes:8, homestead_node:nodes[0].name, local_storage:[]}),
    "/api/cluster/shutdown": (url, init) => {
      if (init?.method === 'POST') window.__demoShutdown = {run:'demo-shutdown', phase:'draining', progress:55, deadline:Date.now()/1000+1800,
        hosts:nodes.map(n=>({name:n.name,state:'Helper ready'})),
        drain:{done:9, total:12, pods:[{pod:'lab/paperless', node:nodes[0].name, state:'stopping'},
          {pod:'lab/frigate', node:nodes[1 % nodes.length].name, state:'evicting'},
          {pod:'kubevirt/virt-controller-7d66d7487-sbqc4', node:nodes[2 % nodes.length].name, state:'budget'}]},
        message:'Stopping applications: 9 of 12 pods stopped. Evicting: lab/frigate; stopping: lab/paperless; held by a disruption budget, stopped directly within 30 s: kubevirt/virt-controller-7d66d7487-sbqc4. Homestead stays online',
        plan:{own:['lab','homestead','demo'], own_node:nodes[0].name, nodes:nodes.map(n=>({name:n.name}))}};
      return {state:window.__demoShutdown || null};
    },
    "/api/cluster/shutdown/cancel": () => {
      if (window.__demoShutdown) Object.assign(window.__demoShutdown, {phase:'failed', message:'Shutdown cancelled. The hosts are uncordoned as before. Check the apps.'});
      return {ok:true};
    },
    "/api/cluster/shutdown/recover": () => { window.__demoShutdown = null; return {ok:true}; },
    // One UPS, on mains; window.__demoUps = "battery", "unreachable", "no-status" or "none" (not set up).
    "/api/ups": (url, init) => {
      if (init?.method === 'POST') return {ok:true};
      const state = window.__demoUps || 'mains', now = Math.floor(Date.now() / 1000);
      if (state === 'none') return {host:'', port:3493, ups:'ups', configured:false, status:{state:'off', fails:0, flags:[], read_at:0, battery_since:0, error:''}};
      const battery = state === 'battery', silent = state === 'unreachable' || state === 'no-status';
      return {host:'192.0.2.10', port:3493, ups:'ups', configured:true,
        status:{state, fails:silent ? 3 : 0, flags:battery ? ['DISCHRG', 'OB'] : ['CHRG', 'OL'], charge:battery ? 71 : 100,
          runtime:battery ? 720 : 2400, load:20, model:'Example UPS 1500', driver:'usbhid-ups', read_at:silent ? now - 45 : now - 4,
          battery_since:battery ? now - 180 : 0,
          // The rule's view: with window.__demoUpsRule on, a countdown on battery.
          rule:{phase:battery && window.__demoUpsRule?.on ? 'counting' : 'idle', reason:'', hold:'', left:battery ? 240 : null,
            seconds:battery ? 60 : 0, countdown:!!(battery && window.__demoUpsRule?.on), blocker_count:0, on:!!window.__demoUpsRule?.on},
          error:state === 'unreachable' ? '192.0.2.10:3493 did not finish its answer within 5 seconds.'
            : state === 'no-status' ? 'The UPS reports no power state.' : ''}};
    },
    "/api/ups/test": () => ({ok:true, detail:'192.0.2.10:3493 answered. The UPS is on mains power, at 100% charge.'}),
    // The shutdown rule: off; window.__demoUpsRule = {on:true, ...} turns it on.
    "/api/ups/rule": (url, init) => {
      const rule = window.__demoUpsRule || {on:false, after_minutes:5, runtime_below_minutes:0};
      if (init?.method === 'POST') {
        const body = JSON.parse(init.body || '{}');
        window.__demoUpsRule = {on:!!body.on, after_minutes:body.after_minutes ?? rule.after_minutes,
          runtime_below_minutes:body.runtime_below_minutes ?? rule.runtime_below_minutes};
        // The demo UPS reports 40 minutes on mains: a time limit at or above it is saved with a warning.
        const warning = window.__demoUpsRule.on && (window.__demoUps || 'mains') === 'mains' && window.__demoUpsRule.after_minutes * 60 >= 2400
          ? `The battery may run out before the time limit. The UPS reports about 40 minutes of runtime on mains, and the limit is ${window.__demoUpsRule.after_minutes} minutes on battery.` : '';
        return {ok:true, rule:window.__demoUpsRule, ...(warning ? {warning} : {})};
      }
      return rule;
    },
    "/api/ups/cancel": () => ({ok:true}),
    // Practise UPS shutdown: would start, or (window.__demoShutdownBlocked) would be blocked, or
    // (window.__demoUpsNotLeading, shown once) reached a copy that does not lead.
    "/api/ups/practice": () => {
      if (window.__demoUpsNotLeading) {
        window.__demoUpsNotLeading = false;
        return new Response(JSON.stringify({retry:true,
          error:'This copy of Homestead does not lead the cluster, so it cannot run a practice. Try again in a moment.'}),
          {status:503, headers:{'Content-Type':'application/json', 'Retry-After':'2'}});
      }
      const reading = {state:'mains', runtime:2400, charge:100, flags:['CHRG', 'OL'], driver:'usbhid-ups'};
      return window.__demoShutdownBlocked
        ? {ok:true, trigger:'time', outcome:'blocked', words:'The shutdown would be blocked by 2 checks.',
          reason:'On battery for 5 minutes', after:300, readings:31, plan:null, reading,
          blockers:['Finish or recover job: Move app', 'Every host must be Ready with a verified identity and boot ID']}
        : {ok:true, trigger:'time', outcome:'start', words:'The shutdown would start now.', reason:'On battery for 5 minutes',
          after:300, readings:31, plan:{hosts:3, apps:14, volumes:6, vms:1}, blockers:[], reading};
    },
    // Rebooting a host: one app has nowhere else to go, one volume keeps a
    // single copy elsewhere while the host is down.
    // Removing Longhorn's leftover engine records from the restart review:
    // the demo removes them all, and the next review no longer lists them.
    "/api/node/orphans/remove": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      window.__demoOrphansRemoved = true;
      return { removed: (body.records || []).map(r => r.name), refused: [] };
    },
    // Maintenance a person declared (host-maintenance.js): the host's answer, Extend and End.
    "/api/node/maintenance": url => {
      const event = (window.__demoDeclared ??= {})[url.searchParams.get("node")], now = Math.floor(Date.now() / 1000);
      return { declared: event ? { reason: event.reason, until: event.until, start: event.start, state: event.until > now ? "open" : "ran_out", left_s: Math.max(0, event.until - now) } : null };
    },
    "/api/node/maintenance/extend": (url, init) => {
      const body = JSON.parse(init?.body || "{}"), event = (window.__demoDeclared ??= {})[body.node];
      event.until = Math.max(event.until, Math.floor(Date.now() / 1000) + body.hours * 3600);
      return { ok: true, until: event.until };
    },
    "/api/node/maintenance/end": (url, init) => {
      const ended = JSON.parse(init?.body || "{}").node, host = nodes.find(n => n.name === ended);
      delete (window.__demoDeclared ??= {})[ended];
      if (host) host.schedulable = true;
      return { ok: true, detail: "Scheduling is allowed on it again", started: [], left: [] };
    },
    // A reviewed reboot or shutdown: a job that walks through the real phases.
    "/api/node/power": (url, init) => {
      const body = JSON.parse(init?.body || "{}"), reboot = body.action === "reboot";
      if (body.action === "maintenance") {
        const op = { id: "demo-power-" + Date.now(), kind: "node-power", title: `maintenance ${body.node}`, status: "running",
          progress: 10, message: "Evicting workload and system pods", started_at: new Date().toISOString(), finished_at: "",
          href: "/nodes?node=" + encodeURIComponent(body.node), resource: { kind: "Node", name: body.node, namespace: "" },
          power: { phase: "draining", action: "maintenance", node: body.node, direct: false, holds: false, held: 0 } };
        (window.__demoOps ??= responses["/api/operations"]()).unshift(op);
        setTimeout(() => {
          const start = Math.floor(Date.now() / 1000);
          (window.__demoDeclared ??= {})[body.node] = { reason: body.reason, start, until: start + body.hours * 3600 };
          const cordoned = nodes.find(n => n.name === body.node);
          if (cordoned && !window.__demoSingleHostOutage) cordoned.schedulable = false;
          Object.assign(op, { status: "succeeded", progress: 100, finished_at: new Date().toISOString(), message: `In maintenance: ${body.reason}`,
            power: { ...op.power, phase: "maintained" } });
        }, 800);
        return { operation: op, steps: [], background: true };
      }
      const op = { id: "demo-power-" + Date.now(), kind: "node-power", title: `${body.action} ${body.node}`, status: "running",
        progress: 5, message: "Cordoning the host. Nothing has been sent to the host yet", started_at: new Date().toISOString(), finished_at: "",
        href: "/nodes?node=" + encodeURIComponent(body.node), resource: { kind: "Node", name: body.node, namespace: "" },
        power: { phase: "cordoning", action: body.action, node: body.node, direct: !!(body.force || window.__demoSingleHostOutage),
          holds: !body.force && Object.values(body.choices || {}).length > 0, held: Object.values(body.choices || {}).filter(c => c === "wait").length } };
      const phases = op.power.direct
        ? [["verifying", 15, "Rechecking the host"], ["sending", 20, "Starting the power helper. Its outcome is watched."], ["observing", 60, reboot ? "Waiting for the host to return" : "Waiting for the host to shut down"]]
        : [...(op.power.holds ? [["holding", 8, "Waiting to stop or move: lab/frigate, vms/win11. Nothing has been sent to the host yet"]] : []),
           ["draining", 10, "Evicting app and system pods: 9 left"], ["draining", 12, "Evicting app and system pods: 3 left"],
           ["verifying", 15, "Drain finished. Checking quorum, VMs, pods and volume copies again before the restart or shutdown"],
           ["sending", 20, "Starting the power helper. Its outcome is watched."], ["observing", 60, reboot ? "The host is ready. Waiting for 2 volumes to become available." : "The host is not ready. Waiting to confirm that it shut down or returned."]];
      (window.__demoOps ??= responses["/api/operations"]()).unshift(op);
      phases.forEach(([phase, progress, message], i) => setTimeout(() => Object.assign(op, { progress, message, power: { ...op.power, phase } }), (i + 1) * 2500));
      setTimeout(() => Object.assign(op, { status: "succeeded", progress: 100, finished_at: new Date().toISOString(),
        message: reboot ? "The host restarted and its volumes are available. The host stays cordoned." : "The host is off." }), (phases.length + 1) * 2500);
      return { operation: op, steps: [], background: true };
    },
    "/api/node/promote/plan": url => ({ node: url.searchParams.get("node"), blockers: [],
      warnings: ["3 → 4 members: an even count adds no failure margin", `${url.searchParams.get("node")} is out of service for several minutes while k3s reinstalls`],
      facts: { version: "v1.31.4+k3s1", server: "192.0.2.10", settings: ["--cluster-cidr", "10.42.0.0/16"],
        host_settings: ["--node-ip", "192.0.2.14"], members: ["harvester-node1", "harvester-node2", "harvester-node3"], replicas: 3 },
      review_token: "demo-promote" }),
    "/api/node/promote": () => ({ ok: true, operation: { id: "demo-promote", kind: "host-promote", status: "running", progress: 10,
      title: "Make a host a server", message: "Moving apps off" }, detail: "Making the host a server. Follow it under Jobs." }),
    "/api/quorum": { members: ["harvester-node1", "harvester-node2", "harvester-node3"], ready: ["harvester-node1", "harvester-node2", "harvester-node3"],
      total: 3, quorum_needs: 2, can_lose: 1, power_enabled: true },
    "/api/node/impact": url => ({ node: url.searchParams.get("node"),
      workloads: [{ ns: "lab", name: "frigate", hardware: ["coral"], eligible: [], stranded: true, blocked: [{ name: "harvester-node2", why: ["no coral"] }] },
        { ns: "lab", name: "home-assistant", hardware: [], eligible: ["harvester-node2", "harvester-node3"], stranded: false },
        { ns: "lab", name: "paperless", hardware: [], eligible: ["harvester-node2"], stranded: false, blocked: [{ name: "harvester-node3", why: ["untolerated node-role/tiebreaker taint"] }] }],
      stranded: [{ ns: "lab", name: "frigate" }],
      hosts: [{ name: "harvester-node2", cpu_m: 8000, memory: 32 * 1024 ** 3, cpu_now: 3100, memory_now: 18 * 1024 ** 3,
          cpu_after: 3900, memory_after: 22.5 * 1024 ** 3, apps: ["lab/home-assistant", "lab/paperless"], unrequested: 1, why: [], over: [] },
        { name: "harvester-node3", cpu_m: 4000, memory: 8 * 1024 ** 3, cpu_now: 900, memory_now: 2 * 1024 ** 3,
          cpu_after: 900, memory_after: 2 * 1024 ** 3, apps: [], unrequested: 0, why: ["node-role/tiebreaker taint"], over: [] }] }),
    "/api/node/power/plan": url => {
      const plannedOutage = !!window.__demoSingleHostOutage && url.searchParams.get("force") !== "1";
      const plan = { node: url.searchParams.get("node"), action: url.searchParams.get("action"), review_token: "demo-power",
      boot_id: "demo", pods: 14, vms: [], storage_unknown: false, ready: true, requires_data_ack: true, blockers: [],
      overridable: [], hard_blockers: [], force: url.searchParams.get("force") === "1",
      planned_outage: plannedOutage,
      // The incidents scenario: one of each thing that would keep the host from draining.
      drain_blockers: scenario === "incidents" && !plannedOutage && url.searchParams.get("force") !== "1"
        ? demoDrainBlockers(url.searchParams.get("node")) : [],
      workloads: [{ ns: "lab", name: "frigate", stranded: true, eligible: [] },
        { ns: "lab", name: "home-assistant", stranded: false, eligible: ["harvester-node2", "harvester-node3"] },
        { ns: "lab", name: "paperless", stranded: false, eligible: ["harvester-node2"] }],
      stranded: [{ ns: "lab", name: "frigate" }],
      // What each app and VM on the host does while it is down.
      hold: [
        { id: "Deployment/lab/frigate", kind: "Deployment", ns: "lab", name: "frigate", here: 1, hosts: [], options: ["wait"], default: "wait", why: "no other host it can run on", marked: true },
        { id: "Deployment/lab/home-assistant", kind: "Deployment", ns: "lab", name: "home-assistant", here: 1, hosts: ["harvester-node2", "harvester-node3"], options: ["move", "wait"], default: "move", why: "" },
        { id: "Deployment/lab/paperless", kind: "Deployment", ns: "lab", name: "paperless", here: 1, hosts: ["harvester-node2"], options: ["move", "wait"], default: "move", why: "" },
        { id: "VirtualMachine/vms/win11", kind: "VirtualMachine", ns: "vms", name: "win11", here: 1, hosts: ["harvester-node2", "harvester-node3"], options: ["move", "wait"], default: "move", why: "" },
        { id: "VirtualMachine/vms/gpu-desktop", kind: "VirtualMachine", ns: "vms", name: "gpu-desktop", here: 1, hosts: [], options: ["wait"], default: "wait", why: "it cannot live-migrate: a host device is passed through" }],
      volumes: [{ name: "pvc-demo-frigate", claim: "lab/frigate-config", healthy_elsewhere: 1, risk: "single-copy" },
        { name: "pvc-demo-ha", claim: "lab/homeassistant-config", healthy_elsewhere: 2, risk: "resync" }],
      maintenance: { budgets: [{ pod: "lab/paperless-5c9d", budget: "minAvailable 1", allowed: 1 }], local_storage: [] },
      warnings: ["Services tied to this host stop while it is offline. Homestead cannot fully check capacity on other hosts or external storage.",
        "1 workload(s) have no eligible failover host", "2 volume(s) lose a replica until this host returns or Longhorn rebuilds"] };
      plan.requires_blocker_ack = plan.drain_blockers.length > 0;
      if (plannedOutage) {
        plan.workloads = [{ns:"lab",name:"homestead",stranded:true,eligible:[]}];
        plan.stranded = [{ns:"lab",name:"homestead"}];
        plan.hold = plan.hold.map(h => ({ ...h, hosts: [], options: ["wait"], default: "wait", why: "the only host" }));
        plan.volumes = [{name:"pvc-demo-homestead",claim:"lab/homestead-data",healthy_elsewhere:0,risk:"unavailable"}];
        plan.maintenance.budgets[0].allowed = 0;
        plan.warnings = ["All applications, storage and Homestead are unavailable while this host is down."];
      }
      if (plan.action === "maintenance") {
          if (plannedOutage) {
            plan.warnings = ["This is the only host. Maintenance is recorded without moving apps. Restarting this host takes the cluster offline."];
            plan.hold = [];
          }
        if (window.__demoDeclared?.[plan.node]) Object.assign(plan, { ready: false, blockers: ["This host is already in maintenance"], hard_blockers: ["This host is already in maintenance"] });
      }
      return plan;
    },
    "/api/cluster": { generated_at: 1789891200, state: "attention",
      summary: "The platform is online, with resilience or warning items to review.",
      versions: { harvester: "1.6.0", kubernetes: "1.34.1+rke2r1" },
      control_plane: { total: 2, ready: 2, etcd_total: 2, etcd_ready: 2, quorum_needed: 2, quorum_margin: 0, state: "attention",
        members: [{ name: "harvester-node1", ready: true, role: "server" }, { name: "harvester-node2", ready: true, role: "server" }] },
      nodes: nodes.map(n => ({ name: n.name, ready: true, status: "Ready", roles: n.roles,
        schedulable: n.schedulable, pressure: [], cpu_pct: n.cpu_pct, memory_pct: n.mem_pct,
        disk_pct: n.fs_pct, pods: n.pods, version: "v1.34.1+rke2r1", os: "Harvester v1.6.0" })),
      capacity: { pressure: [], unready: [], cordoned: [] },
      services: [
        { id: "api", name: "Kubernetes API", pods: 2, ready: 2, state: "healthy", required: true },
        { id: "etcd", name: "etcd", pods: 2, ready: 2, state: "healthy", required: true },
        { id: "controller", name: "Controller manager", pods: 2, ready: 2, state: "healthy", required: true },
        { id: "scheduler", name: "Scheduler", pods: 2, ready: 2, state: "healthy", required: true },
        { id: "dns", name: "Cluster DNS", pods: 2, ready: 2, state: "healthy", required: true },
        { id: "harvester", name: "Harvester", pods: 3, ready: 3, state: "healthy", required: true },
        { id: "longhorn", name: "Longhorn", pods: 3, ready: 3, state: "healthy", required: true },
        { id: "kubevirt", name: "KubeVirt", pods: 5, ready: 5, state: "healthy", required: false }],
      certificates: { state: "healthy", total: 4, pending: 0, failed: 0, expiring: 0,
        entries: [{ name: "csr-node-3", signer: "kubernetes.io/kube-apiserver-client-kubelet", state: "approved", age_seconds: 8120 }],
        note: "Issued certificate lifetime is estimated from each CSR request. Private keys and certificate bodies are never returned." },
      warnings: [{ namespace: "longhorn-system", object: "longhorn-manager", kind: "Pod", reason: "Unhealthy",
        message: "Readiness probe recovered after one retry", count: 1, age_seconds: 820 }], unavailable: [],
      onboarding: { recommended_role: "Control plane + etcd",
        reason: "The cluster has 2 etcd members. An odd three-member control plane provides a useful one-node failure margin.",
        checks: ["Reserve a unique hostname and management-network address.", "Verify DNS, gateway, and time synchronization from the new host.",
          "Match the running Harvester release before joining it.", "Confirm the install disk is empty and data disks are intentionally assigned.",
          "Review hardware features after join so workloads can use the new host.", "Run drain and failover preflight before relying on the node for resilience."],
        pxe: { enabled: false, status: "Not configured", reason: "PXE can affect DHCP and boot traffic, so it remains a separately designed managed add-on." }} },
    // Each upgrade's check and the pairs running now are what
    // homestead_upgrade_check says for these versions. window.__demoUpgradeCheck
    // shows a newer k3s cluster whose next step KubeVirt does not test.
    "/api/updates/validated": () => ({ generated: "2026-11-18T00:00:00Z", source: "built-in", stale: false, age_days: 0, signed: false,
      confirmation: { ok: true, confirmed: 1763424000, age_days: 0, reason: "", can_allow: true, allowed: null },
      fetched: null, error: "", first_tier: ["ubuntu-26.04-amd64", "ubuntu-26.04-arm64"],
      platform_results: {"k3s": [], "RKE2": [], "Longhorn": [], "KubeVirt": [], "CDI": [], "Multus": [], "kube-vip": [], "macvtap": []},
      strategy:window.__demoStrategy, settings: { platform: "validated", host: "validated", ...(window.__demoValidated || {}) } }),
    "/api/updates/validated/settings": (url, init) => {
      if ("go_on" in JSON.parse(init.body)) throw Error("The tested-versions list is confirmed, so nothing needs allowing. Refresh Settings.");
      const strategy = window.__demoStrategy = JSON.parse(init.body).policy;
      window.__demoValidated = strategy === "custom" || strategy === "latest"
        ? {platform:"custom", host:"any"} : {platform:"validated", host:"validated"};
      return {settings:window.__demoValidated, strategy};
    },
    "/api/node/kernel/boot-validated": (url, init) => {
      const {node,kernel,mode} = JSON.parse(init.body);
      if (mode !== "custom" || window.__demoValidated?.host !== "any" || kernel !== "7.0.0-38-generic") throw Error("Review the boot choice again.");
      return {ok:true,node,kernel,detail:`${node} boots on ${kernel} at its next restart.`};
    },
    "/api/cluster/components": () => {
      const matrix = "https://github.com/kubevirt/sig-release/blob/f3d8a41eb14bc3f7ee8b29e8fcf5b940523af7a4/releases/k8s-support-matrix.md";
      const lh = "https://github.com/longhorn/longhorn/tree/v1.12.1/chart", checked = "2026-10-23";
      const eol = v => ({ id: "kubevirt-kubernetes", status: "eol", title: `KubeVirt ${v} on Kubernetes 1.31`, source: matrix, checked,
        detail: `KubeVirt ${v} is supported on Kubernetes 1.31, but Kubernetes 1.31 no longer gets updates. None of the Kubernetes versions KubeVirt ${v} is supported on still gets updates.` });
      const now = Math.floor(Date.now() / 1000), suc = "Upgraded by Rancher's system-upgrade-controller: servers one at a time, then agents.";
      if (window.__demoUpgradeCheck) return { distribution: "k3s", harvester: false, checked: now, components: [
        { id: "cluster", name: "k3s", installed: "v1.36.4+k3s1", newest: "v1.37.1+k3s1", next: "v1.37.1+k3s1", behind: true, how: "suc", note: suc,
          notes_url: "https://github.com/k3s-io/k3s/releases/tag/v1.37.1+k3s1", nodes: { "node-1": "v1.36.4+k3s1" },
          check: { to: "v1.37.1+k3s1", verdict: "blocked", checked, findings: [{ level: "block", title: "KubeVirt 1.9 is not tested on Kubernetes 1.37", source: matrix,
            detail: "KubeVirt 1.9 is supported on Kubernetes 1.34, 1.35 and 1.36, and this cluster runs Kubernetes 1.37. Virtual machines may still work, but the KubeVirt project does not test KubeVirt 1.9 on 1.37. No KubeVirt release is supported on Kubernetes 1.37 yet, according to KubeVirt's compatibility table, as Homestead last read it on 23 October 2026." }] } },
        { id: "longhorn", name: "Longhorn", installed: "v1.12.0", newest: "v1.13.0", next: "v1.12.1", behind: true, how: "helmchart", steps_left: true, note: "",
          notes_url: "https://github.com/longhorn/longhorn/releases/tag/v1.12.1",
          check: { to: "v1.12.1", verdict: "check", checked, findings: [
            { level: "info", title: "Kubernetes 1.36 meets Longhorn v1.12.1's minimum (1.25)", detail: "Longhorn publishes a minimum Kubernetes version only.", source: lh },
            { level: "warn", title: "Longhorn fences its manager in with NetworkPolicies", source: lh,
              detail: "Longhorn v1.12.1's chart turns networkPolicies.restrictInternalTraffic on by default: only Longhorn's own pods may reach longhorn-backend:9500. Homestead keeps its own narrow policy beside Longhorn's (#794), so Trim now and snapshot rollback keep working. Anything else that calls that port, such as a metrics scraper, is cut off unless the chart values set it to false or allow it." }] } },
        { id: "kubevirt", name: "KubeVirt", installed: "v1.9.1", newest: "v1.10.0", next: "", behind: true, how: "helmchart", phase: "Deployed", note: "",
          held: [{ version: "v1.10.0", status: "untested", reason: "" }], versions_note: "1 newer version not yet validated" }],
        pairs: [{ id: "kubevirt-kubernetes", status: "supported", title: "KubeVirt 1.9 on Kubernetes 1.36", source: matrix, checked,
          detail: "KubeVirt 1.9 is supported on Kubernetes 1.34, 1.35 and 1.36, according to KubeVirt's compatibility table, as Homestead last read it on 23 October 2026." }] };
      if (demoPlatform === "harvester") return { distribution: "harvester", harvester: true, checked: now, pairs: [eol("1.4")], components: [
          { id: "cluster", name: "Harvester", how: "harvester", installed: "" },
          { id: "longhorn", name: "Longhorn", installed: "v1.8.1", newest: "v1.9.1", next: "", behind: true, how: "harvester",
            note: "Comes with Harvester, and is upgraded with it.", notes_url: "https://github.com/longhorn/longhorn/releases/tag/v1.9.1" },
          { id: "kubevirt", name: "KubeVirt", installed: "v1.4.0", newest: "v1.6.0", next: "", behind: true, how: "harvester", phase: "Deployed",
            note: "Comes with Harvester, and is upgraded with it.", notes_url: "https://github.com/kubevirt/kubevirt/releases/tag/v1.6.0" },
          { id: "cdi", name: "CDI", installed: "v1.61.0", newest: "v1.62.0", next: "", behind: true, how: "harvester", phase: "Deployed",
            note: "Comes with Harvester, and is upgraded with it." }] };
      const kubevirt = demoPlatform === "kubevirt";
      return { distribution: "k3s", harvester: false, checked: now, pairs: kubevirt ? [eol("1.6")] : [], components: [
          { id: "cluster", name: "k3s", installed: "v1.31.4+k3s1", newest: "v1.33.4+k3s1", next: "v1.31.12+k3s1", behind: true, how: "suc",
            steps_left: true, note: suc, notes_url: "https://github.com/k3s-io/k3s/releases/tag/v1.31.12+k3s1", nodes: { "node-1": "v1.31.4+k3s1" },
            check: kubevirt ? { to: "v1.31.12+k3s1", verdict: "unchanged", checked, findings: [{ level: "already", title: "Kubernetes 1.31 is past its end of life", detail: eol("1.6").detail, source: matrix }] }
              : { to: "v1.31.12+k3s1", verdict: "unchecked", checked, findings: [] } },
          { id: "longhorn", name: "Longhorn", installed: "v1.12.1", newest: "v1.13.0", next: "v1.12.2", behind: true, how: "helmchart", note: "",
            notes_url: "https://github.com/longhorn/longhorn/releases/tag/v1.12.2", steps_left: true,
            held: [{ version: "v1.13.0", status: "untested", reason: "" }], versions_note: "1 newer version not yet validated" },
          ...(kubevirt ? [{ id: "kubevirt", name: "KubeVirt", installed: "v1.6.0", newest: "v1.6.1", next: "", behind: true,
            how: "helmchart", phase: "Deployed", note: "",
            held: [{ version: "v1.6.1", status: "bad", reason: "VMs with a TPM do not start" }], versions_note: "1 newer version not yet validated" }] : [])] };
    },
    "/api/cluster/components/path": {status:"unavailable", reason:"This demo cluster has no matching tested combination.", steps:[], target_id:null},
    "/api/cluster/components/move/preview": (url, init) => {
      const request = JSON.parse(init.body);
      const current = ["7.0.0-38-generic","7.0.0-38.38"], installed = {k3s:"v1.31.4+k3s1"};
      const latest = {kernel:current,parts:{k3s:"v1.31.12+k3s1"},tested_id:""};
      if (request.latest || request.choices) return {latest,installed,current,kernels:[],versions:{k3s:[latest.parts.k3s]}};
      if (request.custom) return {id:"demo",checksum:"demo",strategy:window.__demoStrategy,target_pin:{untested:true},
        steps:[{part:"k3s",from:installed.k3s,to:latest.parts.k3s,combination:null}]};
      throw Error("Select a tested destination before reviewing a move.");
    },
    "/api/cluster/components/move/start": () => { throw Error("A reviewed move is required."); },
    "/api/cluster/components/manage-operator": {ok:true, detail:"Homestead operator upgrades enabled"},
    "/api/cluster/components/upgrade": { ok: true, component: "cluster", name: "k3s", from: "v1.31.4+k3s1", to: "v1.31.12+k3s1",
      detail: "Installing Rancher's system-upgrade-controller first; then the servers move to v1.31.12+k3s1 one at a time, and the agents after them" },
    "/api/cluster/upgrades/start": { ok: true, upgrade: "hvst-upgrade-demo", detail: "Harvester is upgrading to v1.9.0" },
    "/api/cluster/upgrades": { current: "1.8.2", error: "", offered: [{ version: "v1.9.0", released: "20260812", tags: [] }],
      stable: { tag: "v1.9.0", name: "Harvester v1.9.0", channel: "stable", published: "2026-08-12T09:00:00Z", url: "https://github.com/harvester/harvester/releases", offered: true },
      test: { tag: "v1.9.1-rc2", name: "Harvester v1.9.1-rc2", channel: "rc", published: "2026-09-18T09:00:00Z", url: "https://github.com/harvester/harvester/releases", offered: false },
      active: null, history: [], recent: [], unread: "",
      last: { name: "hvst-upgrade-demo", version: "v1.8.2", previous: "v1.8.1", started: "2026-06-02T08:00:00Z", latest: true,
        state: "succeeded", message: "", progress: 100, nodes: [],
        steps: [["ImageReady", "Upgrade image"], ["RepoReady", "Package repository"], ["NodesPrepared", "Nodes prepared"],
          ["SystemServicesUpgraded", "System services"], ["NodesUpgraded", "Nodes upgraded"]].map(([key, label]) => ({ key, label, state: "done", message: "" })) } },
    // ?platform=k3s is a bare k3s; ?platform=kubevirt is k3s with KubeVirt but no CDI.
    "/api/platform": demoPlatform === "k3s" || demoPlatform === "kubevirt"
      ? { distribution: "k3s", version: "1.31.4+k3s1", harvester: false, longhorn: false, kubevirt: demoPlatform === "kubevirt", cdi: false,
          helm_controller: true, metrics: true, load_balancer: "servicelb", control_plane: ["192.0.2.50"], arch: ["amd64"] }
      : { distribution: "harvester", version: "1.31.4+rke2r1", harvester: true, longhorn: true, kubevirt: true, cdi: true, helm_controller: true,
          metrics: true, load_balancer: "kube-vip", control_plane: ["192.0.2.207", "192.0.2.208"], arch: ["amd64"] },
    // Each host as if it failed; harvester-node2 is the issue's own example.
    "/api/capacity/forecast": { unreserved: 4, pending: 0, hosts: [
      { node: "harvester-node1", verdict: "fits", moving: 5, unreserved: 1, waiting_for_deletion: 0, waits: [], evicted: [],
        sentence: "If harvester-node1 fails, harvester-node3 would have 9.2 of 15 GiB of memory reserved. It fits.",
        hosts: [{ name: "harvester-node2", mem_gib: 8.1, mem_before_gib: 6.4, mem_alloc_gib: 15, cpu_m: 2100, cpu_alloc_m: 8000, full: 0.54, received: true },
          { name: "harvester-node3", mem_gib: 9.2, mem_before_gib: 5.9, mem_alloc_gib: 15, cpu_m: 2600, cpu_alloc_m: 8000, full: 0.613, received: true }] },
      { node: "harvester-node2", verdict: "waits", moving: 9, unreserved: 2, waiting_for_deletion: 1,
        sentence: "If harvester-node2 fails, harvester-node1 would have 13.7 of 15 GiB of memory reserved; 3 low-tier apps would wait for room or be evicted. 1 app waits until its pod is deleted; If this host goes down says why.",
        waits: [{ id: "ci/actions-runner", tier: "low", why: "low tier: it waits for room and evicts nothing", mem_gib: 2 },
          { id: "media/tdarr", tier: "low", why: "low tier: it waits for room and evicts nothing", mem_gib: 1.5 }],
        evicted: [{ id: "lab/paperless-consumer", tier: "low", why: "evicted from harvester-node1 to make room for lab/home-assistant", on: "harvester-node1", mem_gib: 0.75 }],
        hosts: [{ name: "harvester-node1", mem_gib: 13.7, mem_before_gib: 7.9, mem_alloc_gib: 15, cpu_m: 5200, cpu_alloc_m: 8000, full: 0.913, received: true },
          { name: "harvester-node3", mem_gib: 12.9, mem_before_gib: 8.8, mem_alloc_gib: 15, cpu_m: 4100, cpu_alloc_m: 8000, full: 0.86, received: true }] },
      { node: "harvester-node3", verdict: "tight", moving: 4, unreserved: 1, waiting_for_deletion: 0, waits: [], evicted: [],
        sentence: "If harvester-node3 fails, harvester-node1 would have 13.6 of 15 GiB of memory reserved. Tight, but it fits.",
        hosts: [{ name: "harvester-node1", mem_gib: 13.6, mem_before_gib: 7.9, mem_alloc_gib: 15, cpu_m: 4300, cpu_alloc_m: 8000, full: 0.907, received: true },
          { name: "harvester-node2", mem_gib: 11.2, mem_before_gib: 8.1, mem_alloc_gib: 15, cpu_m: 3800, cpu_alloc_m: 8000, full: 0.747, received: true }] }] },
    "/api/recovery": { mode: "off", hosts: [], waiting: [], later: 0, left_out: 0, paused: null, undone: null, job: "" },
    "/api/recovery/resume": { mode: "off", hosts: [], waiting: [], later: 0, left_out: 0, paused: null, undone: null, job: "" },
    "/api/placement": { mode: "standby", unreserved: 4, notes: [], applies: true, hosts: [{ name: "harvester-node1", standby: false, tainted: false, takes_work: true }, { name: "harvester-node2", standby: false, tainted: false, takes_work: true }, { name: "harvester-node3", standby: true, tainted: true, takes_work: true }] },
    "/api/platform/join": { distribution: "k3s", server: "192.0.2.50", version: "1.31.4+k3s1", token_file: "/var/lib/rancher/k3s/server/node-token",
      storage_path: "/mnt/longhorn-os", storage_supported: true,
      agent: 'curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION="v1.31.4+k3s1" K3S_URL=https://192.0.2.50:6443 K3S_TOKEN=<token> sh -',
      server_join: 'curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION="v1.31.4+k3s1" K3S_TOKEN=<token> sh -s - server --server https://192.0.2.50:6443 --disable traefik --default-local-storage-path /var/lib/rancher/k3s/storage',
      tiebreaker: 'curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION="v1.31.4+k3s1" K3S_TOKEN=<token> sh -s - server --server https://192.0.2.50:6443 --disable traefik --default-local-storage-path /var/lib/rancher/k3s/storage --node-taint node-role/tiebreaker=true:NoSchedule --node-label node-role/tiebreaker=true',
      check: "curl -sfL https://raw.githubusercontent.com/homestead-lab/homestead/main/scripts/install.sh | sudo HS_ROLE=tiebreaker sh -s -- --check",
      shared_settings: ["--disable", "traefik", "--default-local-storage-path", "/var/lib/rancher/k3s/storage"], settings_known: true,
      shared_flags: ["--cluster-cidr", "--service-cidr", "--cluster-dns", "--cluster-domain", "--flannel-backend", "--disable", "--egress-selector-mode", "--default-local-storage-path", "--disable-network-policy", "--disable-kube-proxy", "--disable-cloud-controller", "--disable-helm-controller", "--secrets-encryption", "--embedded-registry"],
      longhorn: "sudo apt-get install -y open-iscsi nfs-common   # or: sudo dnf install -y iscsi-initiator-utils nfs-utils" },
    // Answering (uptime.js): frigate healthy, home-assistant slow this hour,
    // paperless down since a quarter of an hour ago, the last one not checked.
    "/api/uptime": () => {
      const now = Date.now() / 1000, day = (bad = []) => Array.from({ length: 24 }, (_, i) => bad.includes(i) ? "down" : i < 3 ? null : "up");
      const apps = {};
      workloads.forEach((w, i) => {
        const key = `${w.ns}/${w.name}`, ip = (w.ports || [])[0]?.ip || "192.0.2.10", port = (w.ports || [])[0]?.port || 80;
        const target = `http://${ip}:${port}/`;
        apps[key] = [
          { state: "up", since: now - 86400 * 4, target, last: { ok: true, ms: 38, code: 200, error: "" }, strip: day(), uptime_24h: 100, uptime_30d: 99.98 },
          { state: "slow", since: now - 900, target, last: { ok: true, ms: 2840, code: 200, error: "" }, strip: [...day([9]).slice(0, 23), "slow"], uptime_24h: 99.4, uptime_30d: 99.71 },
          { state: "down", since: (window.__demoDownSince ??= now - 960), target, last: { ok: false, ms: null, code: 502, error: "HTTP 502" }, strip: [...day([14]).slice(0, 23), "down"], uptime_24h: 96.5, uptime_30d: 99.2 },
        ][i] || { state: "off", why: "checks are off for this app", target: "", last: {}, strip: [], uptime_24h: null, uptime_30d: null };
      });
      const month = (bad = [], dips = []) => Array.from({ length: 30 }, (_, i) => i < 4 ? null : bad.includes(i) ? "down" : dips.includes(i) ? "dip" : "up");
      // VMs: Home Assistant OS learned on 8123, the k3s nodes on SSH, stopped ones not asked.
      demoVms.forEach((v, i) => {
        const ip = (v.ips || [])[0] || v.ip || "";
        apps[`vm:${v.ns}/${v.name}`] = v.status !== "Running" ? { state: "off", why: "stopped", target: "", last: {}, strip: [], days: [], uptime_24h: null, uptime_30d: null }
          : { state: "up", since: now - 86400 * 3, port: /home-assistant/.test(v.name) ? 8123 : 22, target: `tcp ${ip}:${/home-assistant/.test(v.name) ? 8123 : 22}`,
              last: { ok: true, ms: 2 + i, code: null, error: "" }, strip: day(i === 1 ? [16] : []), uptime_24h: i === 1 ? 99.3 : 100, uptime_30d: i === 1 ? 99.86 : 100 };
      });
      Object.values(apps).forEach((a, i) => { a.days = a.state === "off" ? [] : month(i === 2 ? [29] : [], i === 1 ? [12, 25] : i === 2 ? [18] : []); });
      return { apps, every: 60, down_after: 3, slow_ms: 2000 };
    },
    // Schedules (schedules.js): paperless overnight, the k3s test VMs out of
    // working hours - one of whose last starts was refused for room.
    "/api/power-schedules": () => {
      const t = Date.now() / 1000, day = 86400;
      const words = "Stops 19:00, starts 08:00, weekdays";
      return { grace: 1800, items: [
        // Stops during its own volume's nightly backup on Sundays: Schedules › This week calls it close.
        { kind: "app", ns: "lab", name: "frigate", running: true, words: "Stops 02:01, Sunday",
          schedule: { stop: "02:01", days: [6], tz: "UTC" }, next: [], last: null },
        { kind: "app", ns: "lab", name: "paperless", running: true, words: "Stops 01:00, starts 07:00, weekdays",
          schedule: { stop: "01:00", start: "07:00", days: [0, 1, 2, 3, 4], tz: "UTC" },
          next: [{ at: t + 5 * 3600, action: "stop" }, { at: t + 11 * 3600, action: "start" }],
          last: { at: t - 13 * 3600, action: "start", ok: true, detail: "started paperless" } },
        { kind: "vm", ns: "lab", name: "k3s-demo-agent-1", running: true, words,
          schedule: { stop: "19:00", start: "08:00", days: [0, 1, 2, 3, 4], tz: "UTC" },
          next: [{ at: t + 2 * 3600, action: "stop" }], last: { at: t - 9 * 3600, action: "start", ok: true, detail: "starting k3s-demo-agent-1" } },
        { kind: "vm", ns: "lab", name: "k3s-demo-server-1", running: true, words,
          schedule: { stop: "19:00", start: "08:00", days: [0, 1, 2, 3, 4], tz: "UTC" },
          next: [{ at: t + 2 * 3600, action: "stop" }],
          last: { at: t - day + 600, action: "start", ok: false, detail: "it cannot start: harvester-node2 has 0.6 GiB of memory free and it needs 1 GiB" } }] };
    },
    "/api/power-schedules/set": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      return { ok: true, schedule: body.schedule ? { ...body.schedule, since: Math.round(Date.now() / 1000) } : null,
        detail: body.schedule ? `${body.name}: on its new schedule` : `${body.name} is no longer on a schedule` };
    },
    "/api/uptime/setting": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      const port = body.mode !== "off" && body.port ? `:${body.port}` : "", path = body.path || "/";
      const value = body.mode === "off" ? "off" : port ? `${body.mode}${port}${body.mode === "http" ? path : ""}` : body.mode === "auto" ? "" : body.mode === "tcp" ? "tcp" : path;
      const on = port ? ` on port ${body.port}` : "";
      return { ok: true, value, detail: `${body.name} is ${({ auto: `checked automatically${on}`, off: "not monitored", tcp: `checked by a connection${on || " to its port"}` })[body.mode] || `checked at ${path}${on}`}` };
    },
    // If this host goes down (impact.js): one of each outcome, and a StatefulSet that waits (#440).
    "/api/nodes/impact": url => {
      const node = url.searchParams.get("node") || "harvester-node2";
      const others = ["harvester-node1", "harvester-node2", "harvester-node3"].filter(n => n !== node);
      // Only frigate's host has the Coral USB, so only its restart stops an app.
      if (node === "harvester-node1") return { node, others_ready: others, unread: [], counts: { stops: 0, waits: 0, unknown: 0, moves: 3, at_risk: 0, fewer_copies: 0, addresses: 1 },
        apps: ["home-assistant", "mosquitto", "homestead-smb"].map(name => ({ kind: "app", ns: "lab", name, outcome: "moves", to: others, why: "about 15 seconds after the host is marked not ready", notes: [] })),
        at_risk: [], fewer_copies: [], addresses: [{ ip: "192.0.2.210", kind: "management", services: [] }] };
      const answer = { node, others_ready: ["harvester-node1", "harvester-node3"].filter(n => n !== node),
        unread: [],
        counts: { stops: 1, waits: 2, unknown: 0, moves: 2, at_risk: 1, fewer_copies: 1, addresses: 1 },
        apps: [
          // Its logo, as homestead_impact.py carries each app's from the apps list (#1211).
          { kind: "app", ns: "lab", name: "frigate", icon: DEMO_ICON_OK, outcome: "stops", why: "no other host can run it: lacks the Google Coral USB", notes: [] },
          { kind: "app", ns: "lab", name: "paperless", outcome: "waits", why: "set to wait for its host to come back", notes: [] },
          { kind: "set", ns: "data", name: "postgres", icon: "", here: 1, copies: 1, keeps_answering: false, outcome: "waits", setting: "node_down",
            why: "waits until its pod is deleted: Kubernetes doesn't start a StatefulSet's pod elsewhere while the old one might still run. To have Longhorn do this, turn on Settings → Hardware and storage → Allow apps with storage to move off a failed host.", notes: [] },
          { kind: "app", ns: "lab", name: "home-assistant", outcome: "moves", to: ["harvester-node1", "harvester-node3"], why: "about 15 seconds after the host is marked not ready", notes: [] },
          { kind: "vm", ns: "lab", name: "k3s-demo-server-1", os_logo: "ubuntu", outcome: "moves", to: ["harvester-node1"], migratable: true,
            why: "restarts on another host once this one is declared down; on a drain it moves live, without stopping", notes: [] }],
        at_risk: [{ name: "scratch-test", namespace: "lab", volume: "pvc-demo-scratch", left: 0, wanted: 1 }],
        fewer_copies: [{ name: "frigate-config", namespace: "lab", volume: "pvc-demo-frigate", left: 1, wanted: 2 }],
        addresses: [{ ip: "192.0.2.214", kind: "vip", services: ["lab/frigate"] }] };
      // harvester-node3 does not run frigate, so its restart stops nothing; its StatefulSet still waits.
      if (node === "harvester-node3") return { ...answer, apps: answer.apps.filter(a => a.name !== "frigate"), counts: { ...answer.counts, stops: 0 } };
      return answer;
    },
    // The demo is a Harvester cluster: kube-vip and Multus come with it.
    "/api/platform/baseline": { applies: false, parts: [], missing: [], distribution: "harvester", harvester: true, done: {} },
  });
  const passthroughExample = responses["/api/passthrough/inspect"];
  const inspectedDevices = {};
  responses["/api/passthrough/inventory"] = url => ({facts: inspectedDevices[url.searchParams.get("node")] || null});
  responses["/api/passthrough/inspect"] = (url, init) => {
    const node = JSON.parse(init?.body || "{}").node || "harvester-node1";
    return inspectedDevices[node] = {...passthroughExample, node, inspected_at: Math.floor(Date.now() / 1000)};
  };
  responses["/api/passthrough/vbios/capture"] = () => {
    const rom = new Uint8Array(512);
    rom.set([0x55, 0xaa]); rom[24] = 32;
    rom.set([0x50, 0x43, 0x49, 0x52, 0xde, 0x10, 0x87, 0x1e], 32);
    rom[48] = 1; rom[53] = 128;
    return {ok: true, data: btoa(String.fromCharCode(...rom)), size: rom.length, filename: "demo-gpu-vbios.rom"};
  };
})(window.__homesteadDemo);
