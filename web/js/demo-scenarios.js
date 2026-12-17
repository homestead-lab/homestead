/* The demo's answers for the scenarios: a healthy cluster (the default), or
   ?demo-scenario=incidents|critical, set on the answers the other demo files made. Loaded after
   demo.js (see there). */
// The namespace goes once this file has run, whether or not it ran to its end.
try {
(function (D) {
  if (!D) return;
  const { scenario, DEMO_RELEASE, withHealth, nodes, demoUptime, pod, demoVms, workloads, storage, volumes, network,
    responses, demoSites, demoSetup } = D;
  // Public demos start healthy. Incident fixtures remain explicit and deterministic
  // for UI audits and evaluations; action previews still enforce their constraints.
  if (scenario === "healthy") {
    Object.assign(demoVms.find(v => v.name === "ubuntu-test"), {
      status: "Stopped", run_strategy: "Halted", cores: 2, memory: "4Gi",
      restart_required: false, problem: "", actions: ["start"],
    });
    nodes[2].roles = ["control-plane", "etcd"];
    for (const node of nodes) for (const disk of node.temps.disks) {
      const nvme = disk.kind === "NVMe";
      Object.assign(disk.smart, { reallocated: nvme ? null : 0, pending: nvme ? null : 0,
        uncorrectable: nvme ? null : 0, media_errors: nvme ? 0 : null });
      withHealth(disk);
    }
    // Starts after (#746): postgres runs, so nothing waits for it.
    Object.assign(workloads.find(row => row.name === "postgres"), { desired: 1, cpu: 0.05, mem_mb: 96, nodes: ["harvester-node1"] });
    for (const workload of workloads) workload.start_wait = null;
    Object.assign(workloads.find(row => row.name === "paperless"), { cpu: 0.18, mem_mb: 512 });
    Object.assign(responses["/api/flow"].workloads.find(row => row.id === "w:lab/postgres"), { node: "harvester-node1", uptime: 3600, cpu: .05, mem_mb: 96 });
    for (const workload of workloads.filter(row => row.desired > 0 && row.ready < row.desired)) {
      workload.ready = workload.desired;
      workload.uptime = 3600;
      workload.pods = [pod(workload.name, workload.nodes[0], workload.images[0])];
      workload.pod_count = workload.container_count = 1;
    }
    const imageUpdates = responses["/api/image-updates"];
    imageUpdates.errors = 0;
    for (const workload of imageUpdates.workloads) for (const image of workload.images) {
      delete image.error;
    }
    for (const volume of volumes.filter(row => row.state === "attached")) {
      Object.assign(volume, { robustness: "healthy", health_reason: "", conditions: [], scheduling_error: "" });
      delete volume.rebuild; delete volume.restore;
      const existing = new Set((volume.copies || []).map(row => row.node));
      volume.copies = (volume.copies || []).map(row => ({ ...row, healthy: true, rebuilding: false, state: "running" }));
      for (const node of nodes) if (volume.copies.length < volume.replicas && !existing.has(node.name)) {
        volume.copies.push({ node: node.name, disk: "nvme1n1", healthy: true, state: "running" });
        existing.add(node.name);
      }
    }
    Object.assign(storage, { volumes: volumes.length, healthy: volumes.filter(row => row.robustness === "healthy").length,
      degraded: 0, faulted: 0, unknown: volumes.filter(row => row.robustness === "unknown").length,
      detached: volumes.filter(row => row.state === "detached").length,
      attached: volumes.filter(row => row.state === "attached").length, reasons: [] });
    const cluster = responses["/api/cluster"];
    Object.assign(cluster, { state: "healthy", summary: "Cluster services and all three control-plane nodes are healthy", warnings: [] });
    Object.assign(cluster.control_plane, { total: 3, ready: 3, etcd_total: 3, etcd_ready: 3, quorum_needed: 2, quorum_margin: 1, state: "healthy",
      members: ["harvester-node1", "harvester-node2", "harvester-node3"].map(name => ({ name, ready: true, role: "server" })) });
    cluster.nodes[2].roles = [...nodes[2].roles];
    cluster.onboarding.reason = "Three control-plane nodes provide a one-node failure margin.";
    demoSetup.steps.health = { done: true, applies: true, summary: cluster.summary, issues: [] };
    const capacity = responses["/api/longhorn/capacity"], first = capacity.nodes[0];
    Object.assign(first, { allocated_gb: 60, pct: 51.4, room_gb: 56.8, level: "ok" });
    Object.assign(first.disks[0], { allocated_gb: 60, pct: 51.4, room_gb: 56.8 });
    capacity.largest = { 1: 236.3, 2: 56.8, 3: 36.8 };
    network.services = network.services.filter(row => !row.orphaned);
    network.addresses.problems = 0;
    network.addresses.nodes[2].control_plane = true;
    for (const address of network.addresses.addresses.filter(row => row.state === "unrouted")) {
      Object.assign(address, { state: "ok", reason: "", unrouted: [] });
    }
    const events = responses["/api/events"];
    responses["/api/events"] = (...args) => {
      const rows = events(...args).events.filter(row => row.type !== "Warning");
      return { total: rows.length, limited: false, events: rows };
    };
    const operations = responses["/api/operations"];
    responses["/api/operations"] = (...args) => operations(...args).map(row => row.id === "op2"
      ? { ...row, status: "succeeded", progress: 100, message: "Image cached" } : row);
    const moves = responses["/api/move/moves"];
    responses["/api/move/moves"] = (...args) => moves(...args).filter(row => row.status !== "failed");
    for (const site of demoSites.filter(row => !row.reachable)) Object.assign(site, { reachable: true, version: DEMO_RELEASE, error: "", checking: false, answered: true });
    const mqtt = responses["/api/mqtt/preview"].states[0].payload;
    Object.assign(mqtt, { health: "healthy", vol_total: storage.volumes, vol_degraded: 0, vol_faulted: 0 });
  } else {
    const overview = responses["/api/overview"];
    Object.assign(overview, { health: "degraded", health_state: "degraded", health_summary: "A workload and storage replicas need attention",
      health_issues: [...demoSetup.steps.health.issues, { kind: "Volume", name: "lab/arr-dashboard-data", severity: "degraded", reason: storage.reasons[0].reason },
        { kind: "Trim", name: "lab/frigate-config", severity: "degraded",
          reason: "Weekly trim failed: engine is not running. It is tried again next Saturday; Trim now on its snapshot panel tries it now." }] });
    if (scenario === "critical") {
      nodes[2].status = "NotReady";
      // A real cluster loses a node's live readings with it (metrics-server and
      // the kubelet summary stop answering), and its uptime shows it down now.
      Object.assign(nodes[2], { cpu_pct: 0, mem_pct: 0, mem_used_gb: 0, fs_pct: undefined, fs_used_gb: undefined, fs_cap_gb: undefined,
        rx_mbps: undefined, tx_mbps: undefined, temps: { disks: [] } });
      const down = demoUptime.nodes[nodes[2].name], since = Math.floor(Date.now() / 1000) - 1800;
      down.outages.push({ start: since, end: since + 1800, down_s: 1800, exact: true, ongoing: true });
      down.windows["24h"] = Math.round(1e5 * (1 - 1800 / 86400)) / 1e3;
      Object.assign(overview, { health: "critical", health_state: "critical", nodes_ready: 2, health_summary: "One node is unavailable" });
      overview.health_issues.unshift({ kind: "Node", name: nodes[2].name, severity: "critical", reason: "Node is not ready" });
      Object.assign(responses["/api/cluster"], { state: "critical", summary: overview.health_summary });
      Object.assign(responses["/api/cluster"].nodes[2], { status: "NotReady", ready: false });
      network.addresses.nodes[2].ready = false;
      demoSetup.steps.health = { done: false, applies: true, summary: overview.health_summary, issues: overview.health_issues };
    }
  }
})(window.__homesteadDemo);
} finally {
  delete window.__homesteadDemo;
}
