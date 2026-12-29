/* The demo's answers for the network: /api/network*, /api/ipam/*, /api/firewall*. Loaded after
   demo.js (see there). */
(function (D) {
  if (!D) return;
  const { nodes, workloads, network, responses } = D;

  function demoUplinks() {
    const nic = (name, used_by = "", link = "up", speed_mbps = 2500) => ({ name, link, speed_mbps: link === "up" ? speed_mbps : null, master: "", used_by });
    const ready = (...names) => Object.fromEntries(names.map(n => [n, { ready: true, message: "" }]));
    return { applies: true, modes: ["active-backup", "802.3ad", "balance-tlb", "balance-alb", "balance-xor", "balance-rr", "broadcast"],
      networks: [
        { name: "mgmt", mgmt: true, ready: true, message: "", configs: [], uncovered: [], lan_networks: ["lab/untagged"] },
        { name: "data", mgmt: false, ready: true, message: "", uncovered: ["harvester-node3"], lan_networks: ["lab/vlan20"], configs: [
          { name: "data-harvester-node1", cluster_network: "data", nodes: ["harvester-node1"], nics: ["enp2s0", "enp3s0"], mode: "active-backup",
            miimon: 100, mtu: null, homestead: true, status: ready("harvester-node1") },
          { name: "data-uplink", cluster_network: "data", nodes: ["harvester-node2"], nics: ["enp4s0"], mode: "active-backup",
            miimon: 100, mtu: 9000, homestead: false, status: { "harvester-node2": { ready: false, message: "nic enp4s0 has no carrier" } } }] }],
      hosts: {
        "harvester-node1": [nic("eno1", "mgmt"), nic("enp2s0", "data"), nic("enp3s0", "data"), nic("enp4s0", "", "down")],
        "harvester-node2": [nic("enp1s0", "mgmt"), nic("enp2s0", "mgmt"), nic("enp4s0", "data", "down"), nic("enp5s0")],
        "harvester-node3": [nic("ens5", "mgmt"), nic("ens6", "mgmt"), nic("ens7"), nic("ens8", "", "up", 1000)] } };
  }
  // The IP addresses page with UniFi connected, until Settings disconnects it.
  let demoUnifi = new URLSearchParams(location.search).get("unifi") !== "0";
  Object.assign(responses, {
    "/api/network/uplinks": () => demoUplinks(),
    "/api/network/uplinks/preview": (url, init) => {
      const req = JSON.parse(init.body), inv = demoUplinks();
      const config = inv.networks.flatMap(n => n.configs).find(c => c.name === req.config);
      const cn = config?.cluster_network || req.cluster_network, nodes = config?.nodes || req.nodes || [];
      const nics = req.action === "remove" ? config.nics : req.nics || [];
      const refusals = [];
      if (cn === "mgmt") refusals.push("mgmt's uplink is set when Harvester installs, and Harvester does not change it afterwards.");
      if (req.action !== "remove" && !nics.length) refusals.push("choose at least one NIC");
      if (req.action === "remove") refusals.push("Harvester will not take the uplink away while these VMs on data's networks run on harvester-node1, harvester-node2: lab/nas. Stop or move them first.");
      if (req.mode === "802.3ad" && nics.length > 1 && !req.lacp_confirmed) refusals.push("802.3ad needs the switch ports to be one LACP group: confirm they are, or choose active-backup, which works on any switch");
      return { action: req.action, cluster_network: cn, config: req.config || "", nodes, nics, mode: req.mode || config?.mode || "active-backup",
        mtu: req.mtu || null, new_network: !!req.new_network, lan_networks: cn === "data" ? ["lab/vlan20"] : [], refusals,
        warnings: config && config.nodes.length > 1 && req.action === "change" ? [`${config.name} is the uplink of ${config.nodes.length} hosts (${config.nodes.join(", ")}): they all change`] : [],
        digest: "demo" };
    },
    "/api/network/uplinks/apply": () => ({ ok: true, detail: "Sent to Harvester. Follow each host under Jobs." }),
    "/api/network/vips/change": { old: "192.0.2.242", new: "192.0.2.210", default: true, label: "Main virtual IP",
      services: [{ namespace: "lab", name: "homestead-vip", ports: ["8088/TCP"], targets: ["homestead"] },
        { namespace: "lab", name: "frigate", ports: ["5000/TCP"], targets: ["frigate"] }], detail: "192.0.2.242 is now 192.0.2.210. 2 Services moved with it" },
    "/api/network/vm-networks": { ok: true, name: "default/lan", detail: "VM network default/lan created, on the untagged LAN of mgmt. VMs and containers can join it now." },
    "/api/network/service/delete": { ok: true, freed: ["192.0.2.246:8989/TCP"],
      message: "Service lab/sonarr-old deleted, releasing 192.0.2.246:8989/TCP" },
    "/api/network/vips/add": { ok: true, added: ["192.0.2.232"], skipped: [], detail: "1 address added" },
    "/api/network/vips/remove": { ok: true, detail: "192.0.2.231 is no longer reserved for Homestead" },
    "/api/network/vips/label": { ok: true },
    "/api/network": network,
    "/api/ipam": () => {
      const r = (ip, extra) => ({ ip, name: "", mac: "", kind: "", category: "", note: "", owner: "", tags: [], sources: [],
        cluster: "", scan: null, unifi: null, flags: [], in_dhcp: false, pool: "", ...extra });
      const rows = [
        r("192.0.2.1", { kind: "infrastructure", category: "router", mac: "74:ac:b9:00:00:01", gateway: true,
          unifi: { type: "device", model: "UDM-Pro", name: "UDM Pro", hostname: "" }, scan: { up: true, ports: [22, 53, 443] } }),
        r("192.0.2.2", { kind: "infrastructure", category: "switch", mac: "74:ac:b9:00:00:02", name: "Core switch",
          unifi: { type: "device", model: "USW-Pro-24", name: "USW Pro 24", hostname: "" } }),
        r("192.0.2.3", { kind: "infrastructure", category: "access-point", mac: "74:ac:b9:00:00:03",
          unifi: { type: "device", model: "U6-Lite", name: "Hallway AP", hostname: "u6-lite-hall" } }),
        r("192.0.2.10", { kind: "static", category: "nas", name: "NAS-01", mac: "d0:50:99:00:00:10", tags: ["storage"], note: "Unraid server in the rack - web UI on port 80, parity check runs Sunday nights, UPS on the second shelf",
          scan: { up: true, ports: [22, 80, 445], rdns: "nas-01.lan" } }),
        r("192.0.2.21", { cluster: "node", scan: { up: true, ports: [22, 443] } }),
        r("192.0.2.22", { cluster: "node", scan: { up: true, ports: [22, 443] } }),
        r("192.0.2.40", { kind: "reservation", category: "media", mac: "a4:83:e7:00:00:40",
          unifi: { type: "wired", online: true, reserved: true, name: "Living room TV", hostname: "LGwebOSTV" } }),
        r("192.0.2.41", { kind: "reservation", category: "cctv", mac: "9c:8e:cd:00:00:41",
          unifi: { type: "reservation", online: false, reserved: true, name: "Driveway camera", hostname: "" } }),
        r("192.0.2.60", { scan: { up: true, ports: [80] }, flags: [{ level: "info", text: "answers on the network but is not documented" }] }),
        r("192.0.2.120", { cluster: "vip", services: ["lab/plex"], in_dhcp: true,
          flags: [{ level: "warn", text: "inside the DHCP range: the DHCP server may hand this address to something else" }] }),
        r("192.0.2.131", { kind: "dhcp", category: "phone", mac: "f2:11:00:00:01:31", in_dhcp: true,
          unifi: { type: "wireless", online: true, name: "Pixel 8", hostname: "pixel-8" } }),
        r("192.0.2.242", { cluster: "vip", services: ["lab/homestead"], pool: "lan" }),
      ];
      return { kinds: ["static", "reservation", "dhcp", "reserved", "infrastructure"], suggested: [],
        unifi: demoUnifi ? { configured: true, url: "https://192.0.2.1", site: "default", has_key: true, last_sync: Math.floor(Date.now() / 1000) - 600, site_name: "Default" } : {},
        unifi_networks: [{ cidr: "198.51.100.0/24", name: "IoT", vlan: 20, gateway: "198.51.100.1", dhcp_start: "198.51.100.10", dhcp_end: "198.51.100.250" }],
        subnets: [{ id: "192.0.2.0/24", cidr: "192.0.2.0/24", name: "LAN", vlan: null, gateway: "192.0.2.1",
          dhcp_start: "192.0.2.100", dhcp_end: "192.0.2.199", note: "", rows, usable: 254, used: rows.length,
          dhcp_size: 100, free_static: 118, next_free: ["192.0.2.4", "192.0.2.5", "192.0.2.6"], pool_clash: [],
          scan: { at: Math.floor(Date.now() / 1000) - 3600, state: "done", progress: 100 } }] };
    },
    "/api/ipam/unifi": (url, init) => { demoUnifi = !JSON.parse(init?.body || "{}").forget; return { ok: true }; },
    "/api/ipam/import": { ok: true, created: 2, updated: 1, detail: "2 addresses added, 1 updated" },
    "/api/ipam/record": { ok: true },
    "/api/ipam/bulk": { ok: true, detail: "updated" },
    "/api/ipam/scan": { ok: true, detail: "scanning 254 addresses in 192.0.2.0/24" },
    "/api/ipam/unifi/sync": { ok: true, detail: "11 addresses from UniFi, 2 reserved" },
    "/api/network/plan": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      const vip = body.type === "ClusterIP" ? "" : body.vip_mode === "shared" ? "192.0.2.242" : body.vip || "192.0.2.217";
      return { ready: true, namespace: body.namespace, name: body.name, workload: body.workload,
        type: body.type, vip_mode: body.vip_mode, vip, ports: (body.ports || []).map((port, index) => ({
          name: `port-${index + 1}`, port: +port.port, targetPort: +port.target_port, protocol: port.protocol })),
        warnings: [], path: { vip: vip || "cluster only", service: `${body.namespace}/${body.name}`,
          workload: `Deployment/${body.workload}`, endpoints: 1 }, available_vips: network.available_vips };
    },
    "/api/network/services": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      return { ok: true, name: body.name, namespace: body.namespace,
        message: `Service ${body.namespace}/${body.name} created` };
    },
  });
  const firewallTargets = workloads.map(row => ({namespace:row.ns, name:row.name, kind:"Deployment",
    uid:`demo-${row.name}`, selector:{matchLabels:{app:row.name}}, labels:{app:row.name}, blocked:"", warnings:[]}));
  const firewallSpec = cfg => {
    const spec = {podSelector:{matchLabels:{app:cfg.target.name}}, policyTypes:[]};
    for (const direction of ["ingress", "egress"]) {
      if (cfg[direction] !== "restricted") continue;
      spec.policyTypes.push(direction === "ingress" ? "Ingress" : "Egress");
      spec[direction] = (cfg[direction + "_rules"] || []).map(row => {
        const rule = {};
        if (row.peer !== "any") rule[direction === "ingress" ? "from" : "to"] = [row.peer === "cidr"
          ? {ipBlock:{cidr:row.value}} : {namespaceSelector:{matchLabels:{"kubernetes.io/metadata.name":row.value}}}];
        if (row.protocol !== "Any") rule.ports = row.ports ? row.ports.split(",").map(p => ({protocol:row.protocol,port:Number(p.trim())})) : [{protocol:row.protocol}];
        return rule;
      });
    }
    if (cfg.allow_dns && spec.egress) spec.egress.push({to:[{namespaceSelector:{matchLabels:{"kubernetes.io/metadata.name":"kube-system"}},
      podSelector:{matchLabels:{"k8s-app":"kube-dns"}}}],ports:[{protocol:"UDP",port:53},{protocol:"TCP",port:53}]});
    return spec;
  };
  const firewallConfig = {namespace:firewallTargets[0].namespace, name:`homestead-fw-${firewallTargets[0].name}`,
    target:Object.fromEntries(["namespace","name","kind","uid"].map(k => [k,firewallTargets[0][k]])),
    ingress:"restricted", egress:"unchanged", ingress_rules:[{peer:"any",value:"",protocol:"TCP",ports:"80,443"}],egress_rules:[],allow_dns:false};
  const firewall = {provider:{name:"K3s",found:true,detail:"Demo cluster: network-policy enforcement is not tested."},targets:firewallTargets,
    namespaces:["lab","default","kube-system"],policies:[{namespace:firewallConfig.namespace,name:firewallConfig.name,
      uid:"demo-firewall",resource_version:"1",managed:true,config:firewallConfig,spec:firewallSpec(firewallConfig)}]};
  responses["/api/firewall"] = () => firewall;
  responses["/api/firewall/preview"] = (url, init) => {
    const cfg = JSON.parse(init?.body || "{}");
    return {review:"demo-reviewed-policy",pods:[`${cfg.target.name}-demo`],overlapping:[],update:!!cfg.uid,
      warnings:["Demo only: no cluster traffic changes.","Policies add allowed traffic together; other policies can permit additional connections.","Pod-network traffic only. Host and Multus/LAN traffic need a separate firewall."],
      manifest:{apiVersion:"networking.k8s.io/v1",kind:"NetworkPolicy",metadata:{namespace:cfg.namespace,name:cfg.name},spec:firewallSpec(cfg)}};
  };
  responses["/api/firewall/save"] = (url, init) => {
    const cfg = JSON.parse(init?.body || "{}");
    firewall.policies = firewall.policies.filter(p => p.namespace !== cfg.namespace || p.name !== cfg.name);
    firewall.policies.push({namespace:cfg.namespace,name:cfg.name,uid:cfg.uid || `demo-${Date.now()}`,resource_version:String(Date.now()),
      managed:true,config:cfg,spec:firewallSpec(cfg)});
    return {ok:true,message:"Demo firewall policy saved."};
  };
  responses["/api/firewall/delete"] = (url, init) => {
    const cfg = JSON.parse(init?.body || "{}");
    firewall.policies = firewall.policies.filter(p => p.namespace !== cfg.namespace || p.name !== cfg.name);
    return {ok:true,message:"Demo policy removed."};
  };
  responses["/api/ipam/free"] = [
    { cidr: "192.0.2.0/24", name: "Home LAN", free: ["192.0.2.231", "192.0.2.232", "192.0.2.233", "192.0.2.236",
      "192.0.2.237", "192.0.2.238", "192.0.2.241", "192.0.2.247", "192.0.2.248", "192.0.2.249", "192.0.2.251", "192.0.2.253"] },
    { cidr: "10.20.0.0/24", name: "Lab VLAN", free: ["10.20.0.10", "10.20.0.11", "10.20.0.12", "10.20.0.13"] }];
  // Who can reach what: the paths in to each app, as GET /api/network/exposure answers them.
  const reachPath = (kind, reach, via, more = {}) => ({ kind, reach, address: "", ports: [], host: "", path: "", network: "",
    signin: "", funnel: "", via, ...more });
  const reachRow = (kind, namespace, name, group, paths, firewall = {}, more = {}) => ({ kind, namespace, name, system: false,
    self: false, stopped: false, orphan: "", group, paths, firewall: { state: "open", policies: [], allowing: [], not_covered: [], ...firewall }, ...more });
  const reachService = name => ({ kind: "Service", name });
  responses["/api/network/exposure"] = () => ({
    apps: [
      reachRow("Deployment", "lab", "jellyfin", "internet", [
        reachPath("funnel", "internet", { kind: "Ingress", name: "lab/jellyfin" }, { address: "jellyfin.example.ts.net", host: "*", path: "/" }),
        reachPath("load_balancer", "lan", reachService("lab/jellyfin"), { address: "192.0.2.213", ports: ["8096/TCP"] })]),
      reachRow("Deployment", "kube-system", "traefik", "lan", [reachPath("load_balancer", "lan", reachService("kube-system/traefik"),
        { address: "192.0.2.210", ports: ["80/TCP", "443/TCP"] })], {}, { system: true }),
      reachRow("Deployment", "lab", "frigate", "lan", [reachPath("load_balancer", "lan", reachService("lab/frigate"),
        { address: "192.0.2.214", ports: ["5000/TCP"] })], { state: "limited", policies: ["lab/homestead-fw-frigate"] }),
      reachRow("Deployment", "lab", "home-assistant", "lan", [reachPath("host_network", "lan",
        { kind: "App", name: "lab/home-assistant" }, { ports: ["8123/TCP"] })], { not_covered: ["host_network"] }),
      reachRow("Deployment", "lab", "homestead", "lan", [reachPath("load_balancer", "lan", reachService("lab/homestead"),
        { address: "192.0.2.242", ports: ["8088/TCP"] })], {}, { self: true }),
      // A Tailscale load balancer that also has a port on every host; grafana's has none.
      reachRow("Deployment", "lab", "immich", "lan", [reachPath("node_port", "lan", reachService("lab/immich-tailnet"), { ports: ["31283/TCP"] }),
        reachPath("tailnet", "tailnet", reachService("lab/immich-tailnet"), { address: "immich.example.ts.net", ports: ["2283/TCP"] })]),
      reachRow("Deployment", "lab", "paperless", "lan", [
        reachPath("ingress", "lan", { kind: "Ingress", name: "lab/paperless" }, { address: "192.0.2.210", host: "docs.example.com", path: "/" }),
        reachPath("node_port", "lan", reachService("lab/paperless"), { ports: ["30800/TCP"] })]),
      reachRow("Service", "lab", "sonarr-old", "lan", [reachPath("load_balancer", "lan", reachService("lab/sonarr-old"),
        { address: "192.0.2.246", ports: ["8989/TCP"] })], { state: "unmatched" }, { orphan: "none" }),
      reachRow("Deployment", "monitoring", "grafana", "tailnet", [reachPath("tailnet", "tailnet", reachService("monitoring/grafana-tailnet"),
        { address: "grafana.example.ts.net", ports: ["3000/TCP"] })]),
      // No path from the LAN; the tunnel may publish them (the "tunnel" group).
      reachRow("Deployment", "lab", "edge-tunnel", "tunnel", []),
      reachRow("StatefulSet", "lab", "postgres", "tunnel", [reachPath("cluster_address", "cluster", reachService("lab/postgres"),
        { address: "10.43.0.15", ports: ["5432/TCP"] })])],
    unread: [],
    not_read: [],
    connectors: [{ namespace: "lab", name: "edge-tunnel", kind: "Deployment", tunnel: "cloudflared", state: "not_read",
      routes: 0, error: "" }],
    unmatched_routes: [] });
})(window.__homesteadDemo);
