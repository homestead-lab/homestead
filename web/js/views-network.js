/* Services, virtual IPs, listeners, endpoints and ingress */

const networkPill = health => health === "healthy" ? "ok" : health === "pending" ? "warn" : health === "stopped" ? "neutral" : "bad";
const networkPortText = row => (row.ports || []).map(p => `${p.port}/${p.protocol}`).join(", ");

function networkVipCard(v, data) {
  const isDefault = v.ip === data.shared_vip?.ip;
  const blocked = v.blocked || ((data.node_ips || []).includes(v.ip) ? "This is a host address, not a virtual IP." : "");
  const canUse = !blocked && !nodeAddressesOnly();
  return `<article class="vip-card${isDefault ? " is-default" : ""}">
    <div class="vip-card-heading"><b class="mono">${esc(v.ip)}</b>${UI.chip(blocked ? "Unavailable" : v.free ? "Not assigned" : "In use", blocked ? "bad" : v.free ? "neutral" : "info")}</div>
    <div class="vip-card-label">${esc(v.label || "No label")}</div>
    ${isDefault ? `<div class="vip-card-default">${UI.chip("Default VIP", "ok")}<span class="dim xs">Suggested for new apps. Existing apps keep their addresses.</span></div>` : ""}
    ${blocked || (v.used_by || []).length ? `<div class="vip-card-usage small">${blocked ? esc(blocked) : `<span class="dim">Used by</span> ${(v.used_by || []).map(n => `<span class="mono">${esc(n)}</span>`).join("")}`}</div>` : ""}
    <div class="vip-card-actions">${actionBar([
      canUse ? { label: "Use this virtual IP", run: `networkExpose('','','Deployment',${jsq(v.ip)})`, need: "operator" } : null,
      canUse && !isDefault ? { label: "Make default", run: `vipDefault(${jsq(v.ip)})`, need: "admin" } : null,
      { label: "Edit label", icon: "edit", run: `vipLabel(${jsq(v.ip)})`, need: "admin" },
      !blocked ? { label: "Change address", icon: "move", run: `vipChange(${jsq(v.ip)})`, need: "admin", tip: "A new address for this virtual IP, with everything on it" } : null,
      !isDefault && (v.free || blocked) ? { label: "Remove", icon: "trash", run: `vipRemove(${jsq(v.ip)})`, need: "admin", danger: true } : null],
      { label: `More actions for ${v.ip}` })}</div></article>`;
}

/* What needs attention on this page, item by item (#305): an address no
   connection reaches, two Services claiming one address and port, an app
   Service that is not healthy. A conflicted Service is counted once, as its
   conflict. Each item says why and where its row is. */
function networkAttention(data) {
  const items = [];
  for (const row of data.addresses?.addresses || []) {
    if (!["unrouted", "unannounced"].includes(row.state)) continue;
    items.push({kind: "address", section: "addresses", what: `${row.ip} not reachable`, why: row.reason || "", where: `.addr-row[data-ip="${CSS.escape(row.ip)}"]`});
  }
  for (const c of data.conflicts || []) {
    const owners = (c.owners || []).map(o => `${o.namespace}/${o.service}`);
    items.push({kind: "conflict", section: "services", what: `${c.ip}:${c.port}/${c.protocol} · ${owners.join(" and ")}`,
      why: "Two services use this address and port, so only one responds. Give one of them another port or address.",
      where: owners[0] ? `tr[data-svc="${CSS.escape(owners[0])}"]` : ""});
  }
  for (const row of data.services || []) {
    // A stopped app's Service has nothing to answer with, on purpose.
    if (row.system || ["healthy", "conflict", "stopped"].includes(row.health)) continue;
    items.push({kind: "service", section: "services", what: `${row.namespace}/${row.name} · ${row.health}`, why: row.reason || "",
      where: `tr[data-svc="${CSS.escape(row.namespace + "/" + row.name)}"]`});
  }
  return items;
}
/* Opens a section and shows one row in it (an Overview item's Show). */
window.networkShow = async (section, selector) => {
  if (section && section !== networkTab()) {
    networkTab(section);
    for (let i = 0; i < 30 && !(selector && document.querySelector(selector)); i++) await new Promise(r => setTimeout(r, 100));
  }
  const el = selector && document.querySelector(selector);
  if (!el) return selector ? toast("Its row is hidden by the search or filter. Clear the search, or show system services.", "bad") : undefined;
  el.closest("details")?.setAttribute("open", "");
  el.scrollIntoView({ block: "center", behavior: "smooth" });
  el.classList.add("flash-find");
  setTimeout(() => el.classList.remove("flash-find"), 2600);
};

/* Nodes & addresses: each node with its own address and the virtual IPs it answers
   for, and on every address the ports, the Services behind them and what
   they run. An address works only when a node answers for it and its
   Services carry it; each state says in words which half is missing. */
const ADDRESS_STATE = {
  ok: ["ok", "working"], unrouted: ["bad", "not reachable"], unannounced: ["bad", "no host answers"],
  idle: ["neutral", "nothing running"], pending: ["warn", "port taken"],
};

function addressListeners(row) {
  if (!row.listeners.length) return '<div class="dim xs addr-none">Nothing uses this address</div>';
  return `<div class="addr-listeners">${row.listeners.map(l => {
    const [href, browser] = networkOpenUrl(row.ip, l.port);
    return `<div class="addr-listener"><span class="addr-port mono">${l.port}<span class="dim">/${esc(l.protocol)}</span></span>
      <span class="addr-arrow" aria-hidden="true">→</span>
      <span class="addr-svc"><b>${esc(l.workloads.length ? l.workloads.map(w => w.replace(/^VirtualMachine\//, "VM ")).join(", ") : l.service)}</b>
        <span class="dim xs mono">${esc(l.namespace)}/${esc(l.service)}${l.ready ? "" : " · not running"}</span></span>
      ${browser && row.state === "ok" ? `<a class="tag info addr-open" href="${safeHref(href)}" target="_blank" rel="noopener">Open ${icon("ext")}</a>` : ""}</div>`;
  }).join("")}</div>`;
}

function networkOpenUrl(ip, port) {
  const secure = [443, 8443, 9443].includes(+port);
  const web = secure || [80, 3000, 5000, 8000, 8080, 8088, 8096, 8123, 9001, 32400].includes(+port);
  return [`${secure ? "https" : "http"}://${ip}:${port}`, web];
}

function addressRow(row, data) {
  const [tone, words] = ADDRESS_STATE[row.state] || ["neutral", row.state];
  const label = (data.vip_labels || {})[row.ip];
  const kind = row.kind === "node" ? "Host address" : "Virtual IP";
  const tip = row.kind === "node"
    ? "The host's own address. k3s's ServiceLB publishes Services here; it does not move if the host goes down."
    : "A virtual address one host answers for at a time; it moves to another host if that one goes down.";
  return `<div class="addr-row ${row.state === "ok" ? "" : "addr-" + esc(row.state)}" data-ip="${esc(row.ip)}">
    <div class="addr-head"><b class="mono">${esc(row.ip)}</b>
      ${UI.chip(kind, row.kind === "node" ? "neutral" : "info", { tip })}
      ${label ? `<span class="dim xs">${esc(label)}</span>` : ""}
      ${row.listeners.length || row.kind === "vip" ? UI.chip(words, tone) : ""}</div>
    ${row.reason ? `<div class="addr-reason small">${esc(row.reason)}</div>` : ""}
    ${addressListeners(row)}</div>`;
}

function networkAddressesHtml(data) {
  const map = data.addresses || { nodes: [], addresses: [] };
  const byIp = Object.fromEntries(map.addresses.map(row => [row.ip, row]));
  const placed = new Set();
  const nodes = map.nodes.map(n => {
    const rows = [...n.ips, ...n.vips].map(ip => byIp[ip]).filter(Boolean);
    rows.forEach(row => placed.add(row.ip));
    return `<article class="addr-node" data-node="${esc(n.name)}">
      <div class="addr-node-head"><div><b>${esc(n.name)}</b><span class="dim xs">${n.control_plane ? "control plane" : "worker"}</span></div>
        ${UI.chip(n.ready ? "Ready" : "Not ready", n.ready ? "neutral" : "bad")}</div>
      ${rows.map(row => addressRow(row, data)).join("")}
      ${n.vips.length ? "" : '<div class="dim xs addr-none">Holds no virtual IP at the moment</div>'}</article>`;
  });
  const loose = map.addresses.filter(row => !placed.has(row.ip) && row.kind === "vip");
  if (loose.length) nodes.push(`<article class="addr-node addr-loose">
      <div class="addr-node-head"><div><b>No host</b><span class="dim xs">addresses nothing answers for</span></div></div>
      ${loose.map(row => addressRow(row, data)).join("")}</article>`);
  const kept = (map.kept || []).slice(-3);
  return `    ${kept.length ? `<div class="note small addr-kept">${kept.map(k => `<span class="mono">${esc(k.namespace)}/${esc(k.name)}</span> was no longer listed at <span class="mono">${esc(k.ips.join(", "))}</span> while ${esc(k.node)} answered for that address, so new connections could fail. Homestead added it back ${esc(fmtAgo(Math.max(1, Math.round(Date.now() / 1000 - k.at))))}.`).join("<br>")}</div>` : ""}
    <div class="addr-nodes">${nodes.join("") || '<div class="card flat empty">No hosts</div>'}</div>`;
}

/* Networking, in sections as Settings and a host's page have them: a list on
   the left, grouped by what you came to find out, and one section at a time.
   On a phone the list comes first and a section opens on its own. Overview
   opens by default and says what needs attention, each item opening its
   section; alerts and links name a section with ?tab=. */
const NETWORK_SECTIONS = [
  // [key, label, group, icon from index.html's sprite, what the header says]
  ["overview", "Overview", "", "dash", "What needs attention, and how connections reach the apps"],
  ["services", "Services", "Apps", "route", "Every app service on the LAN, with its address, ports, the apps behind it and their health"],
  ["vips", "Virtual IPs", "Addresses", "vip", "Virtual IPs (VIPs): fixed LAN addresses for apps and VMs, separate from the hosts' own addresses"],
  ["addresses", "Address map", "Addresses", "addrmap", "Each host's own address and the virtual IPs it holds, with what uses each one"],
  ["ip", "IP addresses", "Addresses", "ipam", "Every address on the subnets: static, reserved, DHCP, and those the cluster uses"],
  ["lan", "LAN networks", "Network", "network", "Networks that put a VM or app on the LAN like any other machine"],
  ["ports", "Ports and uplinks", "Network", "port", "Each host's network ports, bonds and uplinks, with link, speed and errors"],
  ["reach", "Who can reach what", "Protection", "users", "Which apps the LAN and the internet can reach, and how Homestead knows"],
  ["firewall", "Firewall", "Protection", "shield", "Rules for the network traffic between apps"],
  ["expiry", "Certificates and keys", "Protection", "clock", "Certificates and keys that expire, and when"],
];
const networkSectionRow = key => NETWORK_SECTIONS.find(row => row[0] === key) || NETWORK_SECTIONS[0];
const networkSectionLabel = key => networkSectionRow(key)[1];

/* What each section's line in the list says: a count that is true now, from
   whatever this page last read, and in amber what needs attention there. */
function networkSectionLine(key) {
  const data = STATE.data.network, ports = window.PORTS_VIEW?.report;
  const due = networkAttentionAll().filter(item => key === "overview" || item.section === key).length;
  const said = {
    overview: () => networkAttentionAll().length ? "" : data ? "Nothing needs attention" : "Status and attention",
    services: () => data && plural(data.summary.app_services, "app Service"),
    vips: () => data && (data.registered_vips === null ? "The virtual IPs could not be read"
      : `${plural(data.registered_vips.length, "virtual IP")}${data.shared_vip?.ip ? ` · default ${data.shared_vip.ip}` : ""}`),
    addresses: () => data && `${plural((data.addresses?.nodes || []).length, "host")} · ${data.summary.listeners} listening`,
    ip: () => STATE.data.ipam ? plural((STATE.data.ipam.subnets || []).length, "subnet") : "Subnets, DHCP and reservations",
    lan: () => (window.__vmCreateOptions?.network_details || []).length || (window.__vmCreateOptions && !window.__vmCreateOptions.vm_network_options?.unread) ? plural((window.__vmCreateOptions.network_details || []).length, "network") : "VLANs and bridges",
    ports: () => ports && `${plural(ports.counts?.ports || 0, "port")} on ${plural(ports.counts?.hosts || 0, "host")}`,
    reach: () => STATE.data.exposure ? reachLine(STATE.data.exposure) : "Paths into each app",
    firewall: () => STATE.data.firewall ? plural(STATE.data.firewall.policies.length, "policy", "policies") : "Workload policies",
    expiry: () => STATE.data.expiry ? expiryLine(STATE.data.expiry) : "What expires, and when",
  }[key]?.() || "";
  const attention = due ? `<span class="net-nav-due">${due} need${due === 1 ? "s" : ""} attention</span>` : "";
  return [esc(said), attention].filter(Boolean).join(" · ");
}

/* Everything the Overview lists, each with the section it is in and the row
   to show there. */
function networkAttentionAll() {
  const items = STATE.data.network ? networkAttention(STATE.data.network) : [];
  for (const c of window.PORTS_VIEW?.report?.conditions || []) {
    if (c.severity === "info") continue;
    items.push({ kind: "port", section: "ports", what: c.title, why: c.body, where: "" });
  }
  items.push(...(window.reachAttention?.(STATE.data.exposure) || []));
  return items;
}

function networkOpen() {
  // A section asked for by name opens, on a phone too; Networking from the
  // sidebar shows the list there first, and the Overview beside it elsewhere.
  const params = new URLSearchParams(location.search);
  return !!(params.get("tab") || params.get("section"));
}

/* The page: header, the section list, and the one section's body. */
function networkPage(key, bodyHtml, { actions = "", actionsClass = "", summary = "" } = {}) {
  const items = NETWORK_SECTIONS.map(([id, , group, icon]) => ({ key: id, label: networkSectionLabel(id), group, icon,
    descriptionHtml: networkSectionLine(id) }));
  // Overview says how the network stands (networkSummary); a section says what it holds.
  paint(`${UI.pageHeader("Networking", summary || esc(networkSectionRow(key)[4]), actions, { mobileSummary: "omit", actionsClass })}
    ${UI.workspace(UI.workspaceNav(items, { label: "Networking sections", selected: key, onSelect: id => `networkTab(${jsArg(id)})` }),
      `<div class="network-pane" data-pane="${esc(key)}">${bodyHtml}</div>`,
      { open: networkOpen(), backLabel: "All sections", currentLabel: networkSectionLabel(key), back: "networkBack()" })}`);
}
window.networkPage = networkPage;

window.networkBack = () => {
  const url = new URL(location.href); url.searchParams.delete("tab");
  history.replaceState(history.state, "", url.pathname + url.search);
  UI.selectWorkspace($(".settings-layout"), "");
};

async function viewNetworking() {
  const key = networkTab();
  if (key === "ip") return viewIpam();
  if (key === "firewall") return viewFirewall();
  if (key === "reach") return viewReach();
  if (key === "expiry") return viewExpiry();
  const [data, baseline, , exposure] = await Promise.all([api("/api/network"),
    key === "overview" ? api("/api/platform/baseline").catch(e => ({ unread: e.message })) : null,
    key === "overview" || key === "ports" || !window.PORTS_VIEW?.report ? window.portsAcrossHostsPaint?.(true) : null,
    key === "overview" ? api("/api/network/exposure").catch(e => ({ error: e.message })) : null]);
  STATE.data.network = data;
  if (key === "overview") STATE.data.exposure = exposure;
  const body = {
    overview: () => networkOverviewHtml(data, baseline),
    services: () => networkServicesHtml(data),
    vips: () => networkVipsHtml(data),
    addresses: () => networkAddressesHtml(data),
    lan: () => networkLanHtml(),
    ports: () => networkPortsHtml(),
  }[key] || (() => networkOverviewHtml(data, baseline));
  // Each section's own create action is in the header (#504); Expose workload
  // belongs where workloads are connected: Overview, Services and virtual IPs.
  const expose = (kind = "pri") => `<button class="btn ${kind}" data-need="operator" onclick="networkExpose()">＋ Connect an app</button>`;
  const actions = {
    overview: expose(),
    services: `${moreMenu([{ label: `${STATE.networkSystem ? "Hide" : "Show"} system services`, icon: "layers", run: "networkToggleSystem()" }])}${expose()}`,
    vips: `${expose("")}<button class="btn pri" data-need="admin" onclick="vipAdd()">＋ Add virtual IP</button>`,
    lan: `<button class="btn pri" data-need="admin" onclick="vmNetworkAdd()">＋ LAN network</button>`,
  }[key] || "";
  networkPage(key, body(), { actions, summary: key === "overview" ? networkSummary(data) : "" });
  if (key === "overview" || key === "vips") selfAddressPaint();
  if (key === "lan") await networkVmNetsPaint();
  if (key === "ports" && window.uplinksPaint && STATE.platform?.harvester) uplinksPaint();
}

/* Overview's one line (Nov 2026 mockup), in place of the three figure cards:
   how many things need attention, then what works, and the load balancer
   when it is short of agents. */
function networkSummary(data) {
  const attention = networkAttentionAll(), controller = data.controller || {}, s = data.summary || {};
  const head = attention.length ? `${attention.length} item${attention.length === 1 ? " needs" : "s need"} attention on the network.` : "Nothing needs attention on the network.";
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  return UI.summary({ head: `<b>${head}</b>`, parts: [
    controller.healthy === false ? { text: `${controller.name || "The load balancer"} has ${controller.ready} of ${controller.desired} agents ready`, tone: "bad", run: "networkTab('vips')" }
      : { text: `${plural(s.vips || 0, "virtual IP")} and ${plural(s.app_services || 0, "service")} ${(s.vips || 0) + (s.app_services || 0) === 1 ? "is" : "are"} working.`, note: true }] });
}

function networkOverviewHtml(data, baseline) {
  const controller = data.controller, attention = networkAttentionAll();
  const go = (key, words) => `<button type="button" class="net-path-step" onclick="networkTab(${jsq(key)})">${words}</button>`;
  const ports = window.PORTS_VIEW?.report;
  return `${baselineHtml(baseline, "network")}
    ${networkProblemsHtml(data)}
    <div class="card flat">${UI.moduleHeader("What needs attention", attention.length ? `${attention.length} item${attention.length === 1 ? "" : "s"}, each shown in its section` : "Every address responds, every service is healthy and every port has a link")}
      ${attention.length ? `<ul class="net-attention">${attention.map(item => `<li>
        <div><b>${esc(item.what)}</b>${item.why ? `<div class="dim xs">${esc(item.why)}</div>` : ""}</div>
        <button class="btn sm" onclick="networkShow(${jsq(item.section)},${jsq(item.where || "")})">${esc(networkSectionLabel(item.section))} ›</button></li>`).join("")}</ul>` : ""}</div>
    <div class="card flat">${UI.moduleHeader("How connections reach the apps", "From the LAN to each app. Each step opens its section.")}
      <div class="net-path">${go("ports", `<b>Ports and uplinks</b><small>${ports ? `${ports.counts?.ports || 0} ports` : "links and bonds"}</small>`)}<i aria-hidden="true">→</i>
        ${go("vips", `<b>Virtual IPs</b><small>${data.summary.vips} virtual IP${data.summary.vips === 1 ? "" : "s"}</small>`)}<i aria-hidden="true">→</i>
        ${go("addresses", `<b>Address map</b><small>${data.summary.listeners} listening</small>`)}<i aria-hidden="true">→</i>
        ${go("services", `<b>Services</b><small>${data.summary.app_services} on the LAN</small>`)}</div></div>
    <div id="selfAddress">${STATE.data.selfAddress ? selfAddressHtml(STATE.data.selfAddress, data) : ""}</div>
    ${UI.guide("How addresses work here", `
      <p><b>${esc(controller.name)}</b> manages the virtual IPs (VIPs). Multus adds separate LAN network cards, but does not move addresses between hosts.
      ${STATE.platform?.servicelb ? "ServiceLB also makes other services available on the hosts' own addresses, which do not move between hosts." : ""}</p>
      <p><b>Default virtual IP:</b> ${esc(networkDefaultVip(data))}. Choose a default under Virtual IPs, then choose <b>Default virtual IP</b> or <b>Specific virtual IP</b> when deploying.
      VMs on the cluster network can be reached through a virtual IP. VMs on a bridged network use their own DHCP or static address.</p>
      <p>A virtual IP (VIP) that moves between hosts is only part of high availability. It also needs several suitable hosts, a majority of servers still running, volumes with healthy copies on other hosts, and apps set to move.
      ${Object.keys(data.node_names || {}).length < 2 ? "This cluster has one host, so there is no other host to take over." : "Test a host failure before relying on recovery."}</p>`)}`;
}

/* Things wrong with the cluster's own addresses, said where they matter. */
function networkProblemsHtml(data) {
  return `${(data.platform_clashes || []).length ? `${UI.callout("bad", { html: `${data.platform_clashes.length === 1 ? "An app is" : `${data.platform_clashes.length} apps are`} on the cluster's own address.` }, `${esc(data.platform_clashes.map(c => `${c.namespace}/${c.service}`).join(", "))} ${data.platform_clashes.length === 1 ? "uses" : "use"}
      <span class="mono">${esc(data.platform_clashes[0].ip)}</span>, which ${esc(data.platform_clashes[0].owner)} holds. The dashboard and new hosts use
      this address, so sharing it can stop hosts joining. Give ${data.platform_clashes.length === 1 ? "it an address" : "each an address"} of its own under Edit → Network.`)}` : ""}
    ${(data.shared_vip || {}).problem ? `${UI.callout("bad", { html: `Homestead's shared address is the cluster's own.` }, `${esc(data.shared_vip.problem)}.
      Choose a separate default virtual IP under Virtual IPs. Do not use the cluster's own address.`)}` : ""}`;
}

function networkServicesHtml(data) {
  const q = STATE.q.toLowerCase();
  const showSystem = !!STATE.networkSystem;
  const services = data.services.filter(row => (showSystem || !row.system) && (!q ||
    [row.namespace, row.name, row.cluster_ip, ...row.external_ips, networkPortText(row), ...row.targets]
      .join(" ").toLowerCase().includes(q)));
  const orphans = services.filter(row => row.orphaned).length;
  const due = networkAttention(data).filter(item => item.section === "services");
  return `${due.length ? UI.callout("warn", `${due.length} need${due.length === 1 ? "s" : ""} attention`,
      `<ul class="net-attention">${due.map(item => `<li><div><b>${esc(item.what)}</b>${item.why ? `<div class="dim xs">${esc(item.why)}</div>` : ""}</div>
        ${item.where ? `<button class="btn sm" onclick="networkShow('',${jsq(item.where)})">Show</button>` : ""}</li>`).join("")}</ul>`) : ""}
    ${orphans ? `<div class="note">${orphans === 1
      ? "<b>1 service no longer connects to an app.</b> It still holds its address and port, so the port stays in use until the service is removed."
      : `<b>${orphans} services no longer connect to an app.</b> They still hold their addresses and ports, so the ports stay in use until the services are removed.`}</div>` : ""}
    <div class="card flat pad0"><div class="tblwrap"><table data-sort="services" class="tbl stack dense"><thead><tr><th>Service</th><th>Listeners</th><th>Traffic path</th><th>Health</th><th></th></tr></thead>
      <tbody>${services.map(row => `<tr data-svc="${esc(row.namespace + "/" + row.name)}"><td class="netsvc"><b>${esc(row.name)}</b>${row.orphaned ? UI.chip("no app", "warn", { tip: "No app matches this service, so nothing responds on it. Its address and port stay reserved until it is removed." }) : ""}<div class="dim xs mono">${esc(row.namespace)} · ${esc(row.type)}</div><div class="dim xs mono" title="Address inside the cluster">Cluster address ${esc(row.cluster_ip || "—")}</div></td>
        <td>${row.ports.map(p => UI.chip(`${p.port}/${p.protocol} → ${p.target_port}`, "neutral")).join(" ")}</td>
        <td class="netpathcell"><div class="netpath"><span title="${esc(row.external_ips.join(", ") || "cluster only")}">${esc(row.external_ips[0] || row.cluster_ip || "pending")}${row.external_ips.length > 1 ? ` +${row.external_ips.length - 1}` : ""}</span><i>→</i><span>${esc(row.name)}</span><i>→</i><span>${row.ready_endpoints} endpoint${row.ready_endpoints === 1 ? "" : "s"}</span></div>
          <div class="dim xs">${row.endpoints.ready.map(e => `${esc(e.target || e.addresses[0] || "endpoint")} @ ${esc(e.node || "unknown host")}`).join(" · ") || "No app is ready"}</div></td>
        <td>${UI.chip(row.health, networkPill(row.health))}<div class="dim xs" style="margin-top:5px">${esc(row.reason)}</div></td>
        <td data-actions>${row.system ? "" : actionBar([{ label: row.orphaned ? "Release" : "Remove", icon: "trash", run: `networkServiceDelete(${jsq(row.namespace)},${jsq(row.name)})`,
      need: "admin", danger: true, tip: row.orphaned ? "Release this address and port." : "Remove this service. Its app is then no longer reachable from the LAN." }], { shown: 0, label: `Actions for ${row.name}` })}</td></tr>`).join("") || '<tr><td colspan="5" class="empty">No matching services.</td></tr>'}</tbody></table></div></div>
    ${data.ingresses.length ? UI.section("Ingress routes", `<div class="card flat pad0"><div class="tblwrap"><table data-sort="ingresses" class="tbl stack dense"><thead><tr><th>Ingress</th><th>Address</th><th>Route</th><th>Backend</th></tr></thead><tbody>${data.ingresses.filter(x => showSystem || !x.system).flatMap(row => row.rules.map(rule => `<tr><td>${esc(row.namespace)}/${esc(row.name)}</td><td class="mono">${esc(row.addresses.join(", ") || "pending")}</td><td>${esc(rule.host)}${esc(rule.path)}</td><td>${esc(rule.service)}:${esc(rule.port)}</td></tr>`)).join("")}</tbody></table></div></div>`) : ""}`;
}

/* The default workload virtual IP in words. Your virtual IPs unread (registered_vips
   null) is not "not configured": the default is not known. */
function networkDefaultVip(data) {
  return data.registered_vips === null ? "unknown, because the virtual IPs could not be read" : data.shared_vip?.ip || "not configured";
}

function networkVipsHtml(data) {
  if (data.registered_vips === null) return `${networkProblemsHtml(data)}
    <section class="vip-section" aria-label="Virtual IPs">
    ${UI.callout("warn", "The virtual IPs could not be read", `${esc(data.vips_unread || "")} The saved addresses and the default are not known, so no address is offered as free until they can be read.`)}
    </section>
    <div id="selfAddress">${STATE.data.selfAddress ? selfAddressHtml(STATE.data.selfAddress, data) : ""}</div>`;
  return `${networkProblemsHtml(data)}
    <section class="vip-section" aria-label="Virtual IPs">
    <div class="vip-section-heading"><p class="dim small">A saved virtual IP becomes active when an app uses it. ${tip("A virtual IP (VIP) is a LAN address that moves to another host if its host fails.")} <b>Default:</b> <span class="mono">${esc(networkDefaultVip(data))}</span>. Several apps can share it on different ports. Changing the default does not move existing apps.</p>
</div>
    ${(data.registered_vips || []).length ? "" : `<ol class="vip-steps"><li><b>1 · Add an address</b><span>Reserve an unused address outside DHCP, then save it here.</span></li>
      <li><b>2 · Choose a default</b><span>Use <b>Make default</b> on the address to suggest for new apps.</span></li>
      <li><b>3 · Connect an app</b><span>Use a card below, or choose <b>Default virtual IP</b> or <b>Specific virtual IP</b> in Deploy → Networking.</span></li></ol>`}
    ${(data.registered_vips || []).length ? `<div class="vip-cards">${data.registered_vips.map(v => networkVipCard(v, data)).join("")}</div>`
      : '<div class="card flat empty small">No saved virtual IPs. Start with <b>Add virtual IP</b> above. Adding a virtual IP does not change the router or start an app.</div>'}
    </section>
    <div id="selfAddress">${STATE.data.selfAddress ? selfAddressHtml(STATE.data.selfAddress, data) : ""}</div>`;
}

function networkLanHtml() {
  return `<div id="lanNetworks"><p class="dim small">${esc("Harvester calls them VM networks. A VM, or an app with its own address, joins one to be on the LAN like any other machine.")}</p></div>
    <div id="netVmNets">${window.__vmCreateOptions ? networkVmNetsHtml(window.__vmCreateOptions) : '<div class="dim small">Reading the LAN networks…</div>'}</div>`;
}

function networkPortsHtml() {
  return `<div class="card flat" id="netPorts">${window.portsAcrossHostsCard ? portsAcrossHostsCard() : ""}</div>
    <div class="dim xs">Open a host to see each port's link and speed, its bond and what it carries.</div>
    <div id="netUplinks"></div>`;
}

/* ---------------- Homestead itself ----------------
   Its web page, backup storage and shares: where each answers, and one
   step to put them all on a virtual IP beside the nodes' addresses. */
async function selfAddressPaint() {
  const host = $("#selfAddress");
  if (!host) return;
  let r;
  // A failed read keeps what was read before, rather than the card vanishing,
  // and says it is from before; with nothing read before, it says so (#620).
  try { r = await api("/api/self/address"); }
  catch (e) {
    const kept = STATE.data.selfAddress;
    const next = document.createElement("div");
    next.innerHTML = kept ? `${selfAddressHtml(kept, STATE.data.network || {})}${UI.callout("warn", "Could not read where Homestead answers just now", `${esc(e.message)} · this is what was read before`)}`
      : UI.callout("warn", "Could not read where Homestead answers", esc(e.message));
    morph(host, next);
    if (window.applyRole) applyRole();
    return;
  }
  STATE.data.selfAddress = r;
  const next = document.createElement("div");
  next.innerHTML = selfAddressHtml(r, STATE.data.network || {});
  morph(host, next);
  if (window.applyRole) applyRole();
}
/* Drawn from the last answer on every refresh of the page too, so the card
   stays put while the next answer loads rather than vanishing and coming
   back - which moved everything below it. */
function selfAddressHtml(r, network) {
  const rows = r.components.filter(c => c.present).map(c => [
    `<b>${esc(c.label)}</b>`,
    c.vip ? `<span class="mono">${esc(c.vip)}</span> ${UI.chip("VIP", "ok")}` : "",
    c.node_addresses.length ? `<span class="dim xs mono">${esc(c.node_addresses.join(", "))}</span>` : '<span class="dim xs">—</span>',
    `<span class="mono xs">${esc(c.ports.map(p => p.port).join(", "))}</span>`]);
  const vips = (network.registered_vips || []).filter(v => !v.blocked);
  return `<div class="card flat self-address">
    <div class="between"><div><div class="ctitle">Homestead itself</div>
      <div class="csub">${r.on_vip ? `On <span class="mono">${esc(r.components.find(c => c.id === "web").vip)}</span>: <a class="linkish" href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.url)}</a>`
        : "On the hosts' own addresses, which stop responding when their host is down. Move Homestead to a virtual IP."}</div></div>
      ${!r.on_vip && vips.length && !nodeAddressesOnly() ? UI.button("Move Homestead to a virtual IP", "selfAddressMove()", { kind: "pri", attrs: 'data-need="admin"' }) : ""}</div>
    ${UI.table([{ label: "Service" }, { label: "VIP" }, { label: "Host addresses" }, { label: "Ports" }], rows)}</div>`;
}
window.selfAddressPaint = selfAddressPaint;

window.selfAddressMove = async (preset = "") => {
  const net = STATE.data.network?.registered_vips ? STATE.data.network : (STATE.data.network = await api("/api/network"));
  const shared = net.shared_vip?.ip || "";
  // The default virtual IP may come from Homestead's own setting rather than the list.
  const vips = [...(shared && !(net.registered_vips || []).some(v => v.ip === shared) ? [{ ip: shared, label: "default for apps" }] : []),
    ...(net.registered_vips || []).filter(v => !v.blocked)];
  const first = preset || shared || vips[0]?.ip || "";
  childModal("Move Homestead to a virtual IP", `<div class="ui-stack">
    ${UI.lead("Homestead's page, its backup storage and its network shares become reachable on this address too, with the same ports. Their host addresses keep working, and nothing is restarted.")}
    <div class="f"><label>Virtual IP</label><select id="sa_vip" onchange="selfAddressPlan()">${vips.map(v => `<option value="${esc(v.ip)}" ${v.ip === first ? "selected" : ""}>${esc(v.ip)}${v.label ? ` · ${esc(v.label)}` : ""}</option>`).join("")}</select></div>
    <label class="check"><input type="checkbox" id="sa_default" ${shared ? "" : "checked"}> Also make it the default for new apps</label>
    <div id="sa_plan" class="small"><span class="spin2"></span> Checking</div>
    ${UI.actions(UI.button("Back", "modalBack()", { attrs: 'data-dialog-dismiss="true"' }) + UI.button("Move Homestead here", "selfAddressGo()", { kind: "pri", id: "sa_go", attrs: 'data-need="admin"' }))}</div>`);
  selfAddressPlan();
};
window.selfAddressPlan = async () => {
  const out = $("#sa_plan");
  try {
    const r = await api("/api/self/address/plan", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ vip: $("#sa_vip").value }) });
    out.innerHTML = `<ul class="osu-results">${r.steps.map(s => `<li><b>${esc(s.label)}</b> · ${s.action === "add" ? "" : `${UI.chip(s.action, s.action === "refused" ? "bad" : "")} `}${esc(s.detail)}</li>`).join("")}</ul>`;
    $("#sa_go").disabled = !r.steps.some(s => s.action === "add");
  } catch (e) { out.innerHTML = UI.callout("bad", "Homestead cannot use this address.", esc(e.message)); $("#sa_go").disabled = true; }
};
window.selfAddressGo = async () => {
  const vip = $("#sa_vip").value, go = $("#sa_go");
  go.disabled = true; go.textContent = "Moving Homestead…";
  try {
    const r = await api("/api/self/address", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ vip, default: $("#sa_default").checked }) });
    const added = r.steps.filter(s => s.action === "added").length, refused = r.steps.filter(s => s.action === "refused");
    toast(`${added} connection${added === 1 ? "" : "s"} on ${vip}${refused.length ? `; not moved: ${refused.map(s => s.label).join(", ")}` : ""}${r.default_error ? `; default not changed: ${r.default_error}` : ""}`, refused.length ? "warn" : "ok");
    modalBack(); if (HomesteadRouter.resolve(window.location.pathname).view === "network") viewNetworking();
  } catch (e) { toast(e.message, "bad"); go.disabled = false; go.textContent = "Move Homestead here"; }
};

/* A virtual IP's new address, and everything on it moved with it. */
window.vipChange = ip => {
  modal(`Change address · ${ip}`, `<div class="ui-stack">
    ${UI.lead("Choose a new address for this virtual IP. Everything on it moves too, and open connections drop for a moment.")}
    ${window.Diagram ? Diagram.vip(ip, vipRoutes(ip), { caption: "What moves with it" }) : ""}
    <div class="f"><label for="vc_new">New address</label><input id="vc_new" class="mono" placeholder="e.g. 192.0.2.210" autocomplete="off" data-ipam oninput="vipChangeReset()"></div>
    <label class="check"><input type="checkbox" id="vc_confirm"> The new address is reserved outside DHCP, and no other device uses it</label>
    <div id="vc_plan" class="small"></div>
    ${UI.actions(UI.button("Cancel", "closeModal()", { attrs: 'data-dialog-dismiss="true"' }) + UI.button("Review the move", `vipChangeReview(${jsArg(ip)})`, { kind: "pri", id: "vc_go", attrs: 'data-need="admin"' }))}</div>`);
};
/* What a virtual IP carries now: each port, the app behind it, and that app's node. */
function vipRoutes(ip) {
  const vip = (STATE.data.network?.vips || []).find(v => v.ip === ip);
  return (vip?.listeners || []).map(l => {
    const w = fleetRow(STATE.data.wl, l.service, l.namespace || null);
    return { port: l.port, app: l.service, node: (w?.nodes || [])[0] || "" };
  });
}
window.vipRoutes = vipRoutes;
window.vipChangeReset = () => { $("#vc_plan").innerHTML = ""; const go = $("#vc_go"); go.textContent = "Review the move"; go.dataset.ready = ""; };
window.vipChangeReview = async old => {
  const go = $("#vc_go"), fresh = $("#vc_new").value.trim();
  if (!$("#vc_confirm").checked) return toast("First confirm that the new address is reserved and unused", "bad");
  const apply = go.dataset.ready === fresh;
  go.disabled = true;
  try {
    const r = await api("/api/network/vips/change", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ old, new: fresh, apply }) });
    if (apply) { toast(r.detail, "ok"); closeModal(); viewNetworking(); return; }
    $("#vc_plan").innerHTML = r.services.length
      ? `<b>Moves to ${esc(fresh)}:</b><ul class="osu-results">${r.services.map(s => `<li><span class="mono">${esc(s.namespace)}/${esc(s.name)}</span> · ${esc(s.ports.join(", "))}</li>`).join("")}</ul>`
      : `Nothing uses ${esc(old)} yet, so only the reserved address changes.`;
    go.dataset.ready = fresh; go.textContent = `Move to ${fresh}`;
  } catch (e) { $("#vc_plan").innerHTML = UI.callout("bad", "The address cannot be moved there.", esc(e.message)); }
  go.disabled = false;
};

window.networkToggleSystem = () => { STATE.networkSystem = !STATE.networkSystem; viewNetworking(); };

window.networkServiceDelete = async (namespace, name) => {
  const row = (STATE.data.network?.services || []).find(item => item.namespace === namespace && item.name === name);
  const listeners = (row?.external_ips || []).flatMap(ip => (row?.ports || []).map(p => `${ip}:${p.port}/${p.protocol}`));
  const serving = row?.targets?.length
    ? `\n\n${name} still connects to ${row.targets.join(", ")}, which will lose its LAN address.` : "";
  const frees = listeners.length ? `This frees ${listeners.join(", ")}.` : "It uses no LAN address or port.";
  if (!(await ask(`Remove the service ${namespace}/${name}?${serving}\n\n${frees}`, { title: "Remove service", ok: "Remove service", danger: true }))) return;
  try {
    const result = await api("/api/network/service/delete", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ namespace, name, force: !!row?.targets?.length }) });
    toast(result.message || `${name} removed`, "ok"); resetPaint(); viewNetworking();
  } catch (e) { toast(e.message, "bad"); }
};

function networkModalPort(port = {}, first = false) {
  return `<div class="f4 net-port" data-port-name="${esc(port.name || "")}"><div><label>Port on the LAN</label><input class="np-port" type="number" min="1" max="65535" value="${esc(port.port || port.container || "")}"></div>
    <div><label>Port inside the app or VM</label><input class="np-target" type="text" value="${esc(port.target_port || port.port || port.container || "")}"></div>
    <div><label>Protocol</label><select class="np-protocol"><option>TCP</option><option ${port.protocol === "UDP" ? "selected" : ""}>UDP</option></select></div>
    <div><label>&nbsp;</label><button class="btn sm" type="button" onclick="this.closest('.net-port').remove();networkInvalidateReview()" ${first ? "disabled" : ""}>Remove</button></div></div>`;
}

function networkIsNodeAccess(row, data) {
  const ips = row?.external_ips || [];
  return row?.type === "LoadBalancer" && !row.lb_class && ips.length > 0 && ips.every(ip => (data.node_ips || []).includes(ip));
}
function networkAdditionalName(data, ns, workload) {
  const base = workload.slice(0, 55) + "-vip";
  let name = base, suffix = 2;
  while (data.services.some(s => s.namespace === ns && s.name === name)) name = `${base}-${suffix++}`;
  return name;
}
function networkVipCards(current, choices) {
  if (choices.blocked?.[current]) current = "";
  const addresses = [...new Set([...(choices.own || []).map(v => v.ip), ...choices.free, ...choices.used.map(v => v.ip)])];
  const typed = !!current && !addresses.includes(current);
  return `<input id="net_lb_ip" type="hidden" value="${esc(current)}"><div class="net-address-list" role="group" aria-label="Available virtual IPs">${addresses.map(ip => {
    const used = choices.used.find(v => v.ip === ip);
    const label = choices.labels[ip] || choices.own.find(v => v.ip === ip)?.label || "";
    return `<label class="net-address-choice"><input type="radio" name="net_address" value="${esc(ip)}" ${current === ip ? "checked" : ""} onchange="networkAddressPicked(this.value)"><span><b class="mono">${esc(ip)}</b>${label ? `<span>${esc(label)}</span>` : ""}<small>${used ? `In use · ${esc(plural(used.services, "service"))} · ports ${esc(used.listeners.map(p => `${p.port}/${p.protocol || "TCP"}`).slice(0, 6).join(", "))}` : "Not used by any app"}</small></span>${ip === choices.shared ? UI.chip("Default", "ok") : ""}</label>`;
  }).join("") || '<p class="small">No saved virtual IPs yet. Add reserved addresses in Networking → Virtual IPs.</p>'}</div>
  <details class="net-custom-address" ${typed ? "open" : ""}><summary>Use another reserved address</summary><p class="small">Use only an unused LAN address that is reserved outside DHCP. Host addresses and the cluster's own address cannot be used.</p><label for="net_custom_ip">Reserved IPv4 address</label><input id="net_custom_ip" value="${typed ? esc(current) : ""}" placeholder="e.g. 192.0.2.230" oninput="networkAddressPicked(this.value,true)" data-ipam></details>`;
}
window.networkAddressPicked = (ip, typed = false) => {
  $("#net_lb_ip").value = ip.trim();
  if (typed) $$("input[name=net_address]").forEach(e => {e.checked = false;});
  else if ($("#net_custom_ip")) $("#net_custom_ip").value = "";
  networkInvalidateReview(); networkModeChanged();
};
window.networkAccessPicked = mode => {
  $("#net_mode").value = mode;
  networkModeChanged(); networkInvalidateReview();
};
function networkAccessChoices(data, choices) {
  const option = (mode, title, detail, disabled = false) => `<label class="net-access-choice${disabled ? " disabled" : ""}"><input type="radio" name="net_access" value="${mode}" ${disabled ? "disabled" : ""} onchange="networkAccessPicked(this.value)"><span><b>${title}</b><small>${detail}</small></span></label>`;
  return `<fieldset class="net-access-options"><legend>How should this app be reached?</legend>
    ${option("shared", "Use the default virtual IP", choices.shared ? `<span class="mono">${esc(choices.shared)}</span>. Apps share this address on different ports.` : "No default is set. Choose one in Networking → Virtual IPs.", !choices.shared || nodeAddressesOnly())}
    ${option("manual", "Choose a virtual IP", "Choose a reserved address below. Host addresses are not offered.", nodeAddressesOnly())}
    ${STATE.platform?.servicelb ? option("nodes", "Use host addresses", "Keep access through the hosts' own addresses. These are not virtual IPs, so they do not move to another host.") : ""}
    <label class="net-access-choice net-auto-choice"><input type="radio" name="net_access" value="automatic" onchange="networkAccessPicked(this.value)" ${nodeAddressesOnly() ? "disabled" : ""}><span><b>Choose an unused virtual IP automatically</b><small>The review shows the address before anything changes.</small></span></label>
    </fieldset>`;
}

window.networkExpose = async (namespace = "", name = "", kind = "Deployment", selectedVip = "", editing = false) => {
  const data = STATE.data.network = await api("/api/network");
  if (!data?.workloads?.length) return toast("No apps or VMs on the cluster network can be made reachable", "bad");
  if (name && !data.workloads.some(row => row.namespace === namespace && row.name === name && (row.kind || "Deployment") === kind)) return toast(kind === "VirtualMachine" ? "This VM cannot be given a virtual IP yet. It needs a network card on the cluster network. VMs on a bridged network use their own LAN address. Try Edit → Network after saving." : "This app cannot be given a virtual IP yet. Save it first, then try again.", "bad");
  if (name) data.workloads.sort((a, b) => Number(b.namespace === namespace && b.name === name && (b.kind || "Deployment") === kind) - Number(a.namespace === namespace && a.name === name && (a.kind || "Deployment") === kind));
  // Opened without an app - from a virtual IP's Use this virtual IP, or Expose workload -
  // nothing is picked for you: the first app in the list (often Homestead
  // itself) is not a guess worth making about someone's address.
  const choose = !name;
  window.__netSelectedVip = selectedVip;
  const options = (choose ? '<option value="" selected>Choose an app or VM…</option>' : "")
    + data.workloads.map(row => `<option value="${esc(row.namespace + "/" + row.name + "/" + (row.kind || "Deployment"))}">${esc(row.kind || "Deployment")} · ${esc(row.namespace)}/${esc(row.name)}${row.name === "homestead" ? " (Homestead itself)" : ""}</option>`).join("");
  const first = choose ? { name: "", ports: [] } : data.workloads[0];
  const choices = await vipChoices(data);
  window.__networkChoices = choices;
  const open = editing && modalIsOpen() ? childModal : modal;
  open(editing ? `Network access · ${name}` : selectedVip ? `Use ${selectedVip}` : "Connect an app to the network", `<div id="net_editor" data-nested="${editing ? "1" : "0"}">
    <p class="net-intro">${selectedVip && choose ? `Choose the app or VM that devices on the LAN will reach at <b class="mono">${esc(selectedVip)}</b>, then its ports.`
      : "Choose the address and ports that devices on the LAN use to reach this app."} Nothing changes until the changes are reviewed and applied.</p>
    <div class="f" ${editing ? "hidden" : ""}><label for="net_workload">Which app or VM?</label><select id="net_workload" onchange="networkWorkloadChanged()">${options}</select></div>
    <div id="net_rest" ${choose ? "hidden" : ""}>
    <div id="net_current_access" class="net-current-access"></div>
    <div id="net_mode_wrap">${networkAccessChoices(data, choices)}</div>
    <select id="net_mode" hidden><option value="shared">Default virtual IP</option><option value="manual">Selected virtual IP</option><option value="nodes">Host addresses</option><option value="automatic">Unused virtual IP</option></select>
    <div class="f hidden" id="net_vip_wrap">${networkVipCards(selectedVip, choices)}</div>
    <div id="net_change_note" class="net-change-note" role="status"></div>
    <div class="sec">Ports</div><p class="net-help">Devices connect to the LAN port, and the traffic is forwarded to the port inside the app or VM.
      <span id="net_ports_from"></span></p>
    <div id="net_ports">${networkModalPort(first.ports[0] || {}, true)}</div>
    <button class="btn sm" type="button" onclick="$('#net_ports').insertAdjacentHTML('beforeend',networkModalPort());networkInvalidateReview()">＋ Add port</button>
    <details class="net-advanced"><summary>Advanced: Kubernetes Service</summary>
      <p class="net-help">A Service is the Kubernetes object that holds this connection. Its name is not an IP address.</p>
      <div class="f"><label for="net_existing">Connection to edit</label><select id="net_existing" onchange="networkServicePicked()"></select></div>
      <div class="f2"><div class="f"><label for="net_name">Kubernetes Service name</label><input id="net_name" type="text" value="${esc(first.name)}"></div>
      <div class="f"><label for="net_type">Reachability</label><select id="net_type" onchange="networkModeChanged()"><option value="LoadBalancer">LAN access</option><option value="ClusterIP">Cluster only</option></select></div></div></details>
    <div id="net_review"></div>${UI.actions(`<button data-dialog-dismiss="true" class="btn" onclick="modalBack()">Cancel</button><button class="btn pri" onclick="networkReview()">Review changes</button>`)}</div></div>`, true);
  $("#net_workload").disabled = editing;
  if (!choose) {
    networkServiceOptions(editing);
    networkUseSelectedVip();
    networkModeChanged();
  }
  // A changed form always requires a fresh review.
  $("#net_editor").addEventListener("input", networkInvalidateReview);
  $("#net_editor").addEventListener("change", networkInvalidateReview);
  $(".modalbox").scrollTop = 0;
};

window.networkManage = (ns, name, kind = "Deployment") => {
  if ($("#e_containers") && editPortSignature() !== window.__editPortBaseline) return toast("Save the changed container ports first, then set its virtual IP. Other unsaved changes can stay.", "bad");
  return networkExpose(ns, name, kind, "", true);
};
function networkServiceOptions(selectExisting = false) {
  const [ns, name, kind] = $("#net_workload").value.split("/");
  const target = kind === "VirtualMachine" ? `VirtualMachine/${name}` : name;
  const rows = (STATE.data.network.services || []).filter(s => s.namespace === ns && (s.targets || []).includes(target) && !s.system)
    .sort((a, b) => Number(networkIsNodeAccess(a, STATE.data.network)) - Number(networkIsNodeAccess(b, STATE.data.network)));
  $("#net_existing").innerHTML = '<option value="">Create another connection</option>' + rows.map(s => `<option value="${esc(s.name)}" data-uid="${esc(s.uid || "")}" data-rv="${esc(s.resource_version || "")}">${esc(s.name)} · ${networkIsNodeAccess(s, STATE.data.network) ? "Host access" : s.type === "ClusterIP" ? "Cluster only" : "Virtual IP"}</option>`).join("");
  if (selectExisting && rows.length) { $("#net_existing").value = rows[0].name; networkServicePicked(); }
  else networkServicePicked();
}
window.networkServicePicked = () => {
  const [ns, name] = $("#net_workload").value.split("/");
  const existing = $("#net_existing").value;
  const row = STATE.data.network.services.find(s => s.namespace === ns && s.name === existing);
  $("#net_name").value = row ? row.name : networkAdditionalName(STATE.data.network, ns, name);
  $("#net_name").disabled = !!row;
  $("#net_type").disabled = !!row;
  if (row) {
    $("#net_type").value = row.type;
    $("#net_ports").innerHTML = row.ports.map((p, i) => networkModalPort(p, i === 0)).join("");
    $("#net_ports_from").textContent = "";
    const ip = networkIsNodeAccess(row, STATE.data.network) ? "" : row.requested_ips?.[0] || row.external_ips?.[0] || "";
    // Preserve the selected address on open, even if today's default has changed.
    $("#net_mode").value = ip && !nodeAddressesOnly() ? (row.vip_mode === "shared" && ip === STATE.data.network.shared_vip?.ip ? "shared" : "manual") : "nodes";
    $("#net_vip_wrap").innerHTML = networkVipCards(ip, window.__networkChoices);
  } else {
    $("#net_type").value = "LoadBalancer";
    $("#net_mode").value = window.__networkChoices.shared ? "shared" : nodeAddressesOnly() ? "nodes" : "automatic";
    $("#net_vip_wrap").innerHTML = networkVipCards("", window.__networkChoices);
    // Another connection starts with the ports the app is already reached
    // on - Homestead's 8088, say - not the port it listens on inside.
    const target = STATE.data.network.services.find(s => s.namespace === ns && s.type === "LoadBalancer" && !s.system
      && (s.targets || []).includes(name) && (s.ports || []).length);
    const workload = STATE.data.network.workloads.find(w => w.namespace === ns && w.name === name);
    $("#net_ports").innerHTML = target ? target.ports.map((p, i) => networkModalPort(p, i === 0)).join("")
      : networkModalPort(workload?.ports?.[0] || {}, true);
    $("#net_ports_from").textContent = target
      ? `The same ports as its current connection, ${target.name}: ${target.ports.map(p => `${p.port} → ${p.target_port || p.port}`).join(", ")}.`
      : "";
  }
  const node = networkIsNodeAccess(row, STATE.data.network);
  $("#net_current_access").innerHTML = row ? `<span class="net-eyebrow">Current connection</span><b>${node ? "Host address, not a virtual IP" : row.type === "ClusterIP" ? "Cluster only" : "Virtual IP"}</b><span class="mono">${esc((row.external_ips || []).map(ip => row.ports.map(p => `${ip}:${p.port} (${p.protocol})`).join(" · ")).join(" · ") || "No LAN address")}</span>${node ? '<small>k3s makes these ports available on the host itself. This address does not move to another host if the host goes offline.</small>' : ""}` : `<span class="net-eyebrow">New connection</span><b>How devices on the LAN reach ${esc(name)}${name === "homestead" ? " (Homestead itself)" : ""}</b>`;
  networkModeChanged(); networkInvalidateReview();
};
let NETWORK_REVIEW = null;
function networkInvalidateReview() {
  NETWORK_REVIEW = null;
  if ($("#net_review")) $("#net_review").innerHTML = "";
  const actions = $("#net_editor .ui-actions");
  if (actions) actions.outerHTML = UI.actions(UI.button("Review changes", "networkReview()", {kind:"pri"}), UI.button("Cancel", "modalBack()", { attrs: 'data-dialog-dismiss="true"' }));
}

/* The virtual IP the dialog was opened for, on a new connection. */
function networkUseSelectedVip() {
  const vip = window.__netSelectedVip;
  if (!vip || nodeAddressesOnly() || $("#net_existing").value) return;
  $("#net_mode").value = "manual";
  $("#net_vip_wrap").innerHTML = networkVipCards(vip, window.__networkChoices);
}

window.networkWorkloadChanged = () => {
  const picked = !!$("#net_workload").value;
  $("#net_rest").hidden = !picked;
  if (!picked) return;
  const [namespace, name, kind] = $("#net_workload").value.split("/");
  $("#net_name").value = name;
  const workload = STATE.data.network.workloads.find(row => row.namespace === namespace && row.name === name && (row.kind || "Deployment") === kind);
  $("#net_ports").innerHTML = networkModalPort(workload?.ports?.[0] || {}, true);
  $("#net_name").disabled = false; $("#net_type").disabled = false;
  networkServiceOptions();
  networkUseSelectedVip();
  networkModeChanged();
};

window.networkModeChanged = () => {
  const external = $("#net_type").value === "LoadBalancer";
  $("#net_mode_wrap").classList.toggle("hidden", !external);
  $("#net_vip_wrap").classList.toggle("hidden", !external || $("#net_mode").value !== "manual");
  const mode = $("#net_mode").value;
  $$("input[name=net_access]").forEach(e => {e.checked = e.value === mode;});
  const [ns] = $("#net_workload").value.split("/");
  const row = STATE.data.network.services.find(s => s.namespace === ns && s.name === $("#net_existing").value);
  const adding = external && networkIsNodeAccess(row, STATE.data.network) && mode !== "nodes";
  $("#net_change_note").textContent = !external ? "Only reachable inside the cluster." : adding
    ? "Adds a virtual IP next to the current host connection. The host address keeps working, and nothing is removed."
    : mode === "shared" ? `Uses ${window.__networkChoices.shared || "the default virtual IP"}. Apps can share this address if their LAN ports are different.`
    : mode === "nodes" ? "Uses the host address, not a virtual IP, so it does not move to another host. A cluster with one host cannot move it anyway."
    : "Check the address and ports below before applying. Changing an existing virtual IP may interrupt open connections.";
};

function networkConfig() {
  const [namespace, workload, workload_kind] = $("#net_workload").value.split("/");
  const existing = STATE.data.network.services.find(s => s.namespace === namespace && s.name === $("#net_existing").value);
  const additional = $("#net_type").value === "LoadBalancer" && networkIsNodeAccess(existing, STATE.data.network) && $("#net_mode").value !== "nodes";
  return { namespace, workload, workload_kind, name: additional ? networkAdditionalName(STATE.data.network, namespace, workload) : $("#net_name").value.trim(), type: $("#net_type").value,
    vip_mode: $("#net_type").value === "ClusterIP" ? "cluster" : $("#net_mode").value,
    update: !!existing && !additional, uid: additional ? "" : $("#net_existing").selectedOptions[0]?.dataset.uid || "",
    resource_version: additional ? "" : $("#net_existing").selectedOptions[0]?.dataset.rv || "",
    vip: $("#net_lb_ip").value.trim(), ports: $$(".net-port").map((row, index) => ({
      name: row.dataset.portName || `port-${index + 1}`, port: $(".np-port", row).value, target_port: $(".np-target", row).value,
      protocol: $(".np-protocol", row).value })) };
}

window.networkReview = async () => {
  NETWORK_REVIEW = null;
  try {
    const cfg = networkConfig();
    const plan = await api("/api/network/plan", {method: "POST", headers: {"Content-Type": "application/json", "X-Homestead-Auth": "1"}, body: JSON.stringify(cfg)});
    if (!$("#net_editor") || JSON.stringify(networkConfig()) !== JSON.stringify(cfg)) return;
    NETWORK_REVIEW = { ...cfg, reviewed_vip: plan.vip || "" };
    $("#net_review").innerHTML = `<div class="reviewbox"><b>After applying</b><div class="netpath big"><span>${esc(plan.path.vip)}</span><i>→</i><span>${esc(cfg.workload)}</span></div>
      <div class="dim xs">${plan.ports.map(p => esc(`${p.port}/${p.protocol} → ${p.targetPort}`)).join(" · ")}</div>${plan.warnings.map(w => `<div class="tag warn" style="margin-top:8px">${esc(w)}</div>`).join("")}</div>`;
    const actions = $("#mbody .ui-actions");
    actions.outerHTML = UI.actions(UI.button("Apply changes", "networkCreate()", {kind:"pri"}), UI.button("Cancel", "modalBack()", { attrs: 'data-dialog-dismiss="true"' }));
  } catch (error) { toast(error.message, "bad"); }
};

window.networkCreate = async () => {
  if (!NETWORK_REVIEW) return toast("Review the current address and ports before saving", "bad");
  const cfg = NETWORK_REVIEW; NETWORK_REVIEW = null;
  try {
    const result = await api("/api/network/services", {method: "POST", headers: {"Content-Type": "application/json", "X-Homestead-Auth": "1"}, body: JSON.stringify(cfg)});
    const nested = $("#net_editor")?.dataset.nested === "1";
    if (nested) modalBack(); else closeModal();
    if (nested && cfg.workload_kind === "Deployment" && $("#e_containers")) {
      // Reflect separately saved listeners so a later workload save cannot restore stale ports.
      $$("#e_containers .edit-port-row").forEach(row => {
        const port = cfg.ports.find(p => p.protocol === $(".ep-protocol", row).value &&
          (String(p.target_port) === $(".ep-number", row).value || String(p.target_port) === $(".ep-name", row).value));
        $(".ep-expose", row).checked = !!port;
        if (port) $(".ep-host", row).value = port.port;
      });
      window.__editHadService = true;
      editPortsChanged(); window.__editPortBaseline = editPortSignature();
    }
    toast(result.message, "ok");
    if (STATE.view === "network") await viewNetworking();
  } catch (error) { toast(error.message, "bad"); networkInvalidateReview(); }
};

/* ---------------- your virtual IPs ----------------
   Addresses kept for Homestead to hand to Services, one or a range. */
window.vipDefault = async ip => {
  if (!(await ask(`Use ${ip} as the default virtual IP for new apps? Existing apps and Homestead's own address do not change. Each port on a shared virtual IP must be unique.`, { title: "Default virtual IP", ok: "Make default" }))) return;
  try {
    const r = await api("/api/network/vips/default", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ip }) });
    if (STATE.data.ov) STATE.data.ov.lb_ip = ip;
    toast(r.detail, "ok"); viewNetworking();
  } catch (e) { toast(e.message, "bad"); }
};
window.vipAdd = () => {
  const provider = STATE.platform?.load_balancer;
  const supported = ["kube-vip", "metallb"].includes(provider);
  modal("Add virtual IP", `<div class="vip-add-form">
    ${UI.lead("A stable LAN address for apps: one address shared by port, or a range so apps can have their own.")}
    <div id="va_picture"></div>

    <div class="f"><label for="va_kind">Virtual IPs to add</label><select id="va_kind" onchange="vipAddKindChanged()"><option value="single">One virtual IP</option><option value="range">A range of virtual IPs</option></select></div>
    <div class="f2"><div class="f"><label for="va_start" id="va_start_label">Virtual IP address ${tip("An unused IPv4 address on the LAN your load balancer serves, outside your router's DHCP range - not a host, router or cluster-management address.")}</label><input id="va_start" class="mono" placeholder="e.g. 192.0.2.230" autocomplete="off" data-ipam oninput="vipAddPicture()"></div>
      <div class="f hidden" id="va_end_wrap"><label for="va_end">Last address (inclusive)</label><input id="va_end" class="mono" placeholder="e.g. 192.0.2.239" autocomplete="off" data-ipam><span class="dim xs">Up to 64 addresses per range.</span></div></div>
    <div class="f"><label for="va_label">Label (optional) ${tip("Shown in the list of virtual IPs and when choosing a virtual IP for an app.")}</label><input id="va_label" maxlength="60" placeholder="e.g. Shared apps or Media"></div>
    <label class="vip-check"><input id="va_default" type="checkbox" ${supported ? "" : "disabled"} ${supported && !STATE.data.network?.shared_vip?.ip ? "checked" : ""}><span><b>Make this the default virtual IP</b><span class="dim small" id="va_default_hint">New apps can share this address on different ports. Existing apps do not move.</span></span></label>
    ${supported && STATE.data.selfAddress && !STATE.data.selfAddress.on_vip ? `<label class="vip-check"><input id="va_self" type="checkbox" ${STATE.data.network?.shared_vip?.ip ? "" : "checked"}><span><b>Also move Homestead here</b><span class="dim small">Its page (port 8088), backup storage and network shares also become reachable on this virtual IP, and Longhorn backs up to it. Their host addresses keep working.</span></span></label>` : ""}

    ${UI.more("Choosing an address", `<p>Choose an unused IPv4 address on the LAN, outside the router's DHCP range. Do not use a host address, the router's address or the cluster's own address. Homestead checks for clashes it knows about in the cluster, but cannot tell whether another device on the LAN uses the address.</p>
      <p>${provider === "kube-vip" ? "kube-vip makes the virtual IP active when an app uses it. Saving it here does not make it respond." : provider === "metallb" ? "MetalLB must also have these addresses in one of its address pools. Saving them here does not change MetalLB's pools." : "Addresses can be saved now. Install kube-vip or MetalLB in Settings → Hardware and storage → Add-ons before using them. ServiceLB uses the hosts' own addresses."}</p>`)}
    <label class="vip-check"><input id="va_confirm" type="checkbox"><span>These addresses are reserved outside DHCP and are not used by another device.</span></label>
    <div id="va_result" class="small" role="status" aria-live="polite"></div>
    ${UI.actions(`<button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button><button class="btn pri" id="va_save" onclick="vipAddGo()">Add virtual IP</button>`)}</div>`);
  vipAddPicture();
};
/* The new virtual IP, drawn: the LAN, the address as typed, and the apps it will carry. */
window.vipAddPicture = () => {
  const host = $("#va_picture");
  if (!host || !window.Diagram) return;
  const ip = ($("#va_start")?.value || "").trim();
  host.innerHTML = Diagram.vip(/^\d{1,3}(\.\d{1,3}){3}$/.test(ip) ? ip : "", [], { empty: $("#va_default")?.checked ? "new apps share it, a port each" : "apps placed here, a port each" });
};
window.vipAddKindChanged = () => {
  const range = $("#va_kind").value === "range";
  $("#va_end_wrap").classList.toggle("hidden", !range);
  $("#va_start_label").textContent = range ? "First address" : "Virtual IP address";
  $("#va_save").textContent = range ? "Add virtual IP range" : "Add virtual IP";
  $("#va_default_hint").textContent = `${range ? "The first address in the range becomes the default. " : ""}New apps can share this address on different ports. Existing apps do not move.`;
};
window.vipAddGo = async () => {
  const result = $("#va_result"), save = $("#va_save");
  if (save.disabled) return;
  if (!$("#va_confirm").checked) { result.textContent = "Check your DHCP settings and confirm the addresses are unused before adding them."; return; }
  const body = { start: $("#va_start").value.trim(), end: $("#va_kind").value === "range" ? $("#va_end").value.trim() : "", label: $("#va_label").value };
  if (!body.start || ($("#va_kind").value === "range" && !body.end)) { result.textContent = "Enter the virtual IP address (and last address for a range)."; return; }
  const makeDefault = $("#va_default").checked;
  const fleetSend = window.fleetAction?.() || api;
  save.disabled = true;
  result.textContent = "Saving addresses…";
  try {
    const r = await fleetSend("/api/network/vips/add", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    // A range may partially succeed. Never silently default to a different address,
    // and ask for the default only when the start address was really added.
    const startAdded = (r.added || []).includes(body.start);
    const defaultSkipped = makeDefault && !startAdded ? `. The default was not changed, because ${body.start} was not added.` : "";
    if (makeDefault && startAdded) {
      try {
        await fleetSend("/api/network/vips/default", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ip: body.start }) });
        if (STATE.data.ov) STATE.data.ov.lb_ip = body.start;
      } catch (e) {
        // A failed default stops the dialog here, so the Homestead move is skipped too: say so.
        const selfSkipped = $("#va_self")?.checked ? " Homestead was not moved either." : "";
        result.textContent = `${r.detail}. The default was not changed: ${e.message}.${selfSkipped} The saved addresses are still available, and Make default on their cards sets the default.`;
        await viewNetworking(); return;
      }
    }
    let self = "";
    if ($("#va_self")?.checked && startAdded) {
      try {
        const moved = await fleetSend("/api/self/address", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ vip: body.start }) });
        const refused = moved.steps.filter(s => s.action === "refused");
        self = refused.length ? `. Homestead was not moved for ${refused.map(s => s.label).join(", ")}: ${refused[0].detail}` : `. Homestead is also on ${body.start}.`;
      } catch (e) { self = `. Homestead was not moved: ${e.message}`; }
    }
    if ((r.skipped || []).length || !r.added.length) {
      result.textContent = `${r.detail}${makeDefault && startAdded ? ` · Default virtual IP: ${body.start}` : defaultSkipped}${self}`;
      await viewNetworking(); return;
    }
    closeModal(); toast((makeDefault && startAdded ? `${r.detail} · ${body.start} is the default virtual IP` : `${r.detail}${defaultSkipped || " · Choose Use this virtual IP to connect a workload"}`) + self, "ok");
    await viewNetworking();
  } catch (e) { result.textContent = e.message; }
  finally { save.disabled = false; }
};
window.vipRemove = async ip => {
  if (!(await ask(`Stop keeping ${ip} as a virtual IP?`, { title: "Stop keeping the virtual IP", ok: "Stop keeping virtual IP", danger: true }))) return;
  try {
    const r = await api("/api/network/vips/remove", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ip }) });
    toast(r.detail, "ok"); viewNetworking();
  } catch (e) { toast(e.message, "bad"); }
};
window.vipLabel = async ip => {
  const current = (STATE.data.network?.vip_labels || {})[ip] || "";
  const label = (await askText(`Label for ${ip}`, current));
  if (label === null) return;
  try {
    await api("/api/network/vips/label", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ip, label }) });
    viewNetworking();
  } catch (e) { toast(e.message, "bad"); }
};


/* The VM networks there are, from the same list the VM and container forms
   choose from. The page repaints on its own every few seconds, so it draws the last list
   it had at once and swaps in the new one when it comes, rather than going
   back to "reading" each time. */
async function networkVmNetsPaint() {
  let unread = "";
  const opts = await api("/api/vm/create-options").catch(e => { unread = e.message; return null; });
  // Unread is not "no LAN networks yet": the list read whole before stays, said to be from before (#620).
  // A list is whole when it has rows, or nothing said it could not be read.
  const whole = o => o && ((o.network_details || []).length || !o.vm_network_options?.unread);
  if (opts && !whole(opts)) unread = opts.vm_network_options.unread;
  if (opts && (whole(opts) || !whole(window.__vmCreateOptions))) window.__vmCreateOptions = opts;
  const host = $("#netVmNets");
  if (!host) return;
  const kept = whole(window.__vmCreateOptions) ? window.__vmCreateOptions : null;
  const html = !unread ? networkVmNetsHtml(kept || {})
    : kept ? `${networkVmNetsHtml(kept)}${UI.callout("warn", "The LAN networks could not be read", `${esc(unread)} This is the last list read.`)}`
    : UI.callout("warn", "The LAN networks could not be read", esc(unread));
  if (host.innerHTML !== html) host.innerHTML = html;
  if (window.applyRole) applyRole();
}

function networkVmNetsHtml(opts) {
  return networkVmNetsList(opts) + networkHostBridgesHtml(opts);
}

/* Off Harvester: hosts whose LAN is a plain NIC, which a bridge would let
   VMs and containers share with the host itself (homestead_host_bridge). */
function networkHostBridgesHtml(opts) {
  const o = opts.vm_network_options || {};
  if (o.harvester || !o.interfaces) return "";
  const bridged = n => o.interfaces.some(i => i.kind === "bridge" && !["cni0", "docker0", "virbr0"].includes(i.name) && i.nodes.includes(n));
  const plain = (opts.nodes || []).filter(n => !bridged(n));
  if (!plain.length) return "";
  return `<div class="dim xs" style="margin-top:10px">No host bridge on ${plain.map(n => `<b class="mono">${esc(n)}</b>
      <button class="btn sm" data-need="admin" onclick="nodeBridge(${jsq(n)})">Move into a bridge…</button>`).join(" ")}
    ${tip("Without a bridge, VMs reach the LAN through macvtap, but their own host cannot reach them. A bridge (br0) carries VMs, apps and the host together, like vmbr0 on Proxmox.")}</div>`;
}

window.nodeBridge = async node => {
  modal(`Host bridge · ${node}`, '<div class="empty"><span class="spin2"></span> Reading the host\'s network…</div>');
  let f;
  try {
    f = await api("/api/node/bridge/inspect", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ node }) });
  } catch (e) { $("#mbody").innerHTML = UI.callout("bad", "The host's network could not be read.", esc(e.message)) + UI.actions(UI.cancel("Close")); return; }
  const facts = f.interface ? UI.facts([["Interface", `<span class="mono">${esc(f.interface)}</span> · ${esc(f.mac)}`],
    ["Address", `${esc(f.address)} · ${f.dhcp ? "from DHCP" : "static"}`], ["Gateway", esc(f.gateway)],
    ["Set up in", `<span class="mono">${esc(f.file || "?")}</span>`]]) : "";
  $("#mbody").innerHTML = `<div class="ui-stack">${facts}
    ${f.problem ? UI.callout("warn", "The network was not changed", `${esc(f.problem[0].toUpperCase() + f.problem.slice(1))}.`) + UI.actions(UI.cancel("Close")) : `
      <p class="small"><span class="mono">${esc(f.interface)}</span>'s address, routes and DNS move to a new bridge, <span class="mono">${esc(f.bridge)}</span>,
        which takes ${esc(f.interface)}'s MAC address${f.dhcp ? ", so the router\'s DHCP gives it the same address" : ""}.</p>
      ${f.replaces_empty_bridge ? `<p class="small">The empty <span class="mono">${esc(f.bridge)}</span> on this host, which netplan does not set up, is deleted first.</p>` : ""}
      ${UI.callout("warn", `${node} drops off the network for a few seconds`,
        `The network settings are backed up first. If Homestead does not see ${esc(f.address)} on ${esc(f.bridge)}
         with the gateway responding, the host restores its old network automatically after ${Math.round(f.rollback_seconds / 60)} minutes.
         kube-vip then restarts on ${esc(f.bridge)}${(f.services || []).length ? `. On a cluster of several hosts, ${esc(f.services[0])} also restarts so that the cluster network follows` : ""}. Apps keep running.`)}
      ${UI.typedConfirm({ id: "nb_confirm", expect: node, button: "nb_go" })}
      ${UI.actions(UI.cancel() + UI.button(`Move into ${f.bridge}`, `nodeBridgeGo(${jsArg(node)})`, { kind: "danger", id: "nb_go", disabled: true, attrs: 'data-need="admin"' }))}`}</div>`;
  if (window.applyRole) applyRole();
};
window.nodeBridgeGo = async node => {
  if (!typedConfirmMatches("nb_confirm")) return;
  const go = $("#nb_go");
  if (go) { go.disabled = true; go.textContent = "Moving…"; }
  try {
    const r = await api("/api/node/bridge", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ node, confirm: $("#nb_confirm").value.trim() }) });
    // ok: false is a change that needs attention (its job holds the host).
    toast(r.detail, r.ok === false ? "bad" : "ok"); closeModal();
  } catch (e) {
    toast(e.message, "bad");
    if (go) { go.disabled = false; go.textContent = "Move into br0"; }
  }
};

function networkVmNetsList(opts) {
  const rows = opts.network_details || [];
  const unread = opts.vm_network_options?.unread;
  if (!rows.length && unread) return UI.callout("warn", "The LAN networks could not be read", esc(unread));
  return rows.length ? `<div class="vip-own">${rows.map(n => `<div class="vip-chip ${n.lan ? "free" : "used"}">
      <div class="vip-name"><b class="mono">${esc(n.name)}</b><span class="dim xs">${n.vlan ? `VLAN ${esc(n.vlan)}` : n.lan ? "untagged" : esc(n.type || "network")}${n.bridge ? ` · ${esc(n.bridge)}` : ""}</span></div>
      ${UI.chip(n.lan ? (n.type === "macvlan" ? "LAN · containers" : n.type === "macvtap" ? "LAN · VMs" : "LAN") : "not bridged", n.lan ? "ok" : "neutral",
        { tip: n.type === "macvlan" ? "macvlan: containers only - a VM needs a macvtap network or one on a host bridge" : n.type === "macvtap" ? "macvtap: VMs only, each with its own address on the LAN; a VM cannot be reached from its own host this way" : "" })}</div>`).join("")}</div>`
    : `<div class="card flat empty small">There are no LAN networks yet. <b>＋ LAN network</b> creates one on the LAN, either untagged like the hosts or on a VLAN.</div>`;
}
