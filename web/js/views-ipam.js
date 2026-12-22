/* IP addresses: the Networking page's second tab.

   Per subnet: every address something is known about - documented by hand,
   used by the cluster, found by a scan, or known to UniFi - with what kind of
   assignment it is and anything that clashes with the DHCP range. */

const IPAM_KIND_LABELS = { static: "Static", reservation: "DHCP reservation", dhcp: "DHCP", reserved: "Held",
  infrastructure: "Network gear" };
/* What the thing is, with the glyph the Portal uses for it. */
const IPAM_CATEGORIES = { router: ["Router / firewall", "router"], switch: ["Switch", "switch"],
  "access-point": ["Access point", "wifi"], server: ["Server", "server"], nas: ["NAS", "nas"], iot: ["IoT", "iot"],
  cctv: ["CCTV", "camera"], printer: ["Printer", "printer"], computer: ["Computer", "pc"], phone: ["Phone / tablet", "phone"],
  media: ["TV / media", "tv"], other: ["Other", "globe"] };
const ipamCategoryIcon = category => IPAM_CATEGORIES[category]
  ? `<span class="ipam-cat" data-tip="${esc(IPAM_CATEGORIES[category][0])}"><svg><use href="#d-${IPAM_CATEGORIES[category][1]}"/></svg></span>` : "";
const ipamCategoryOptions = (selected, blank = "not set") => `<option value="">${esc(blank)}</option>` +
  Object.entries(IPAM_CATEGORIES).map(([k, [label]]) => `<option value="${k}" ${selected === k ? "selected" : ""}>${esc(label)}</option>`).join("");

const NETWORK_TABS = ["overview", "services", "vips", "addresses", "ip", "lan", "ports", "reach", "firewall", "expiry"];
/* The Networking page's section: in the address (/networking?tab=ip), so
   Back, Forward, a reload and a shared link all show the section that was
   open. Without one the Overview shows (beside the list; on a phone, the list
   first). Choosing one is a step in the history and opens it on a phone. */
function networkTab(pick) {
  if (pick) {
    if (!NETWORK_TABS.includes(pick)) pick = "overview";
    const url = new URL(window.location.href);
    url.searchParams.delete("section");
    if (url.searchParams.get("tab") !== pick) {
      url.searchParams.set("tab", pick);
      window.history.pushState({ view: "network" }, "", url.pathname + url.search);
    }
    // What the last section was still loading is for one nobody is looking at.
    window.NAV_TOKEN++;
    window.abortPageReads?.();
    STATE.busy = false;
    refresh(true);
    if (window.scrollPageTop) window.scrollPageTop();
    return pick;
  }
  const params = typeof location !== "undefined" ? new URLSearchParams(location.search) : new URLSearchParams();
  const asked = params.get("tab") || params.get("section");
  return NETWORK_TABS.includes(asked) ? asked : "overview";
}
window.networkTab = networkTab;


function ipamSubnetPick(subnets) {
  let saved = "";
  try { saved = localStorage.getItem("homestead.ipam.subnet") || ""; } catch (e) { /* default */ }
  return subnets.find(s => s.id === saved) || subnets[0];
}
window.ipamPickSubnet = id => { try { localStorage.setItem("homestead.ipam.subnet", id); } catch (e) { /* this visit only */ } ipamPicks().clear(); renderIpam(); };
window.ipamFilter = value => { STATE.ipamFilter = value; ipamPicks().clear(); renderIpam(); };

/* The addresses ticked for a bulk change. Kept here rather than read off the
   checkboxes: the page refreshes itself every few seconds, and a redraw used
   to untick them all and hide the bar mid-choice. */
const ipamPicks = () => (STATE.ipamPicked = STATE.ipamPicked || new Set());

async function viewIpam({ signal } = {}) {
  const data = await api("/api/ipam", { signal });
  // Someone part-way through a bulk change - typing a tag, choosing a
  // category - keeps the page as it is; the next refresh catches up.
  if (document.activeElement?.closest?.("#ipamBulk")) return;
  STATE.data.ipam = data; STATE.data.ipamUnread = "";
  const known = new Set(data.subnets.flatMap(s => s.rows.map(r => r.ip)));
  [...ipamPicks()].forEach(ip => { if (!known.has(ip)) ipamPicks().delete(ip); });
  // What was chosen in the bar survives the redraw with the ticks.
  const kept = Object.fromEntries(["ipamBulkCategory", "ipamBulkKind", "ipamBulkTag", "ipamBulkOwner"]
    .map(id => [id, document.getElementById(id)?.value || ""]));
  renderIpam();
  Object.entries(kept).forEach(([id, value]) => { const el = document.getElementById(id); if (el && value) el.value = value; });
}
window.viewIpam = viewIpam;

function ipamSeen(row) {
  const bits = [];
  if (row.scan && row.scan.up) bits.push(UI.chip("up", "ok", { size: "slim", tip: `Responded to the last scan${row.scan.ports?.length ? ` on ${row.scan.ports.join(", ")}` : ""}` }));
  if (row.unifi?.reserved) bits.push(UI.chip("DHCP reservation", "info", { size: "slim", tip: "UniFi reserves this address for this device" }));
  if (row.unifi) bits.push(UI.chip("UniFi", row.unifi.online === false ? "neutral" : "info", { size: "slim",
    tip: row.unifi.type === "device" ? `UniFi device${row.unifi.model ? ` · ${row.unifi.model}` : ""}` : row.unifi.online === false ? "UniFi reservation. The client is offline." : `UniFi ${row.unifi.type || "client"}` }));
  return bits.join(" ") || '<span class="dim">—</span>';
}

function ipamKind(row) {
  if (row.cluster === "node") return UI.chip("cluster host", "info");
  if (row.cluster === "vip") return UI.chip("cluster virtual IP", "info", { tip: (row.services || []).join(", ") });
  if (row.gateway) return UI.chip("gateway", "neutral");
  if (!row.kind) return row.pool ? UI.chip("Virtual IP pool", "neutral", { tip: `Inside Harvester's ${row.pool} virtual IP pool` }) : '<span class="dim">Undocumented</span>';
  return UI.chip(IPAM_KIND_LABELS[row.kind] || row.kind, row.kind === "static" ? "ok" : row.kind === "reservation" ? "info" : "neutral");
}

/* Without UniFi connected, the page is plain IPAM: rows carry nothing of it,
   even from a sync made before it was disconnected. */
function ipamUnifiOn() { return !!((STATE.data.ipam || {}).unifi || {}).configured; }
function ipamRows(subnet) { return ipamUnifiOn() ? subnet.rows : subnet.rows.map(row => ({ ...row, unifi: null })); }

function ipamFiltered(rows) {
  const f = STATE.ipamFilter || "", q = STATE.q.toLowerCase();
  return rows.filter(row => {
    if (q && ![row.ip, row.name, row.mac, row.note, row.owner, ...(row.tags || []), row.scan?.rdns || "",
      row.unifi?.name || "", row.unifi?.hostname || ""].join(" ").toLowerCase().includes(q)) return false;
    if (!f) return true;
    if (f === "cluster") return !!row.cluster;
    if (f === "flagged") return row.flags.length > 0;
    if (f === "undocumented") return !row.kind && !row.cluster && !row.name;
    if (f.startsWith("cat:")) return row.category === f.slice(4);
    return row.kind === f;
  });
}

function renderIpam() {
  const data = STATE.data.ipam || { subnets: [], suggested: [], unifi: {} };
  const subnet = data.subnets.length ? ipamSubnetPick(data.subnets) : null;
  const scanning = subnet?.scan.state === "running";
  const u = data.unifi || {};
  // Scanning and syncing act on the whole page, so they sit in its header
  // rather than inside a figure (#506). On a phone Sync UniFi joins ⋯.
  const actions = `<button class="btn" data-need="operator" onclick="ipamSubnets()">Subnets</button>
      ${subnet ? `<button class="btn" data-need="operator" onclick="ipamScan(${jsq(subnet.id)})" ${scanning ? "disabled" : ""}>${scanning ? "Scanning…" : "Scan now"}</button>
      ${u.configured ? `<button class="btn ipam-wide" data-need="operator" onclick="ipamSync()">Sync UniFi</button>` : ""}
      <button class="btn ipam-wide" data-need="operator" onclick="ipamImport()">Import CSV</button>
      <button class="btn ipam-wide" onclick="ipamExport()">Export CSV</button>
      <details class="actionmenu ipam-narrow"><summary class="btn" title="More actions" aria-label="More actions">⋯</summary><div class="actionmenu-pop">
        ${u.configured ? `<button data-need="operator" onclick="this.closest('details').open=false;ipamSync()">${icon("refresh")}Sync UniFi</button>` : ""}
        <button data-need="operator" onclick="this.closest('details').open=false;ipamImport()">${icon("import")}Import CSV</button>
        <button onclick="this.closest('details').open=false;ipamExport()">${icon("ext")}Export CSV</button></div></details>
      <button class="btn pri" data-need="operator" onclick="ipamEdit()">＋ Address</button>` : ""}`;
  if (!data.subnets.length) {
    return networkPage("ip", `<div class="empty ipam-empty"><b>No subnets yet.</b> Add the cluster's LAN, with its DHCP range, and Homestead fills in what the cluster uses.
      <div class="row" style="justify-content:center;margin-top:12px">${(data.suggested || []).map(cidr =>
        `<button class="btn pri" data-need="operator" onclick="ipamSubnets(${jsq(cidr)})">Add ${esc(cidr)}</button>`).join("")}
        <button class="btn" data-need="operator" onclick="ipamSubnets()">Add a subnet</button></div></div>`, { actions, actionsClass: "ipam-head-acts" });
  }
  const rows = ipamFiltered(ipamRows(subnet));
  const flagged = subnet.rows.filter(r => r.flags.length).length;
  networkPage("ip", `
    ${data.subnets.length > 1 ? `<div class="seg ipam-subnets">${data.subnets.map(s => `<button class="${s.id === subnet.id ? "on" : ""}" onclick="ipamPickSubnet(${jsq(s.id)})">${esc(s.name || s.cidr)} <span class="dim">${s.used}</span></button>`).join("")}</div>` : ""}
    <div class="ipam-stats">${UI.stats([
      { title: subnet.name || "Subnet", value: subnet.used, unit: `/${subnet.usable}`,
        bodyHtml: `<div class="csub mono">${esc(subnet.cidr)}${subnet.vlan ? ` · VLAN ${subnet.vlan}` : ""}${subnet.gateway ? ` · gw ${esc(subnet.gateway)}` : ""}</div>` },
      { title: "DHCP range", value: subnet.dhcp_size || "—",
        bodyHtml: `<div class="csub mono">${subnet.dhcp_start ? `${esc(subnet.dhcp_start)} – ${esc(subnet.dhcp_end)}` : "not set: add it under Subnets"}</div>` },
      { title: "Free for static use", value: subnet.free_static,
        bodyHtml: `<div class="csub">${subnet.next_free.length ? `next: ${subnet.next_free.slice(0, 3).map(ip => `<button type="button" class="linkish mono" onclick="ipamCopy(${jsq(ip)})" title="Copy">${esc(ip)}</button>`).join(", ")}` : "None outside DHCP and the virtual IP pools"}</div>` },
      { title: "Last scan", value: scanning ? `${subnet.scan.progress}%` : subnet.scan.at ? fmtAgo(Date.now() / 1000 - subnet.scan.at) : "never",
        sub: u.configured && u.last_sync ? `UniFi synced ${fmtAgo(Date.now() / 1000 - u.last_sync)}` : "" },
    ])}</div>
    ${(subnet.pool_clash || []).length ? `${UI.callout("bad", { html: `Harvester's ${esc(subnet.pool_clash.join(", "))} virtual IP pool overlaps the DHCP range.` }, `A virtual IP it assigns may already be leased to a device. Move the pool or shrink the DHCP range.`)}` : ""}
    ${u.configured && u.last_error ? `<div class="note">UniFi: ${esc(u.last_error)}</div>` : ""}
    <div class="between ipam-tools"><div class="row">
      <select aria-label="Show" onchange="ipamFilter(this.value)">${[["", "Every address"], ["static", "Static"], ["reservation", "DHCP reservations"], ["dhcp", "DHCP"],
        ["reserved", "Held"], ["infrastructure", "Network gear"], ["cluster", "Cluster"], ["undocumented", "Undocumented"], ["flagged", `Needs attention (${flagged})`]]
        .map(([v, l]) => `<option value="${v}" ${STATE.ipamFilter === v || (!STATE.ipamFilter && !v) ? "selected" : ""}>${esc(l)}</option>`).join("")}
        <optgroup label="Category">${Object.entries(IPAM_CATEGORIES).map(([k, [label]]) =>
          `<option value="cat:${k}" ${STATE.ipamFilter === `cat:${k}` ? "selected" : ""}>${esc(label)}</option>`).join("")}</optgroup></select>
      <span class="dim xs">${rows.length} shown</span></div></div>
      <div class="row ipam-bulk" id="ipamBulk" ${ipamPicks().size ? "" : "hidden"}><b class="small" id="ipamBulkCount">${Number(ipamPicks().size)} selected</b>
        <button class="btn sm" type="button" onclick="ipamSelectAll(false)" title="Untick every address">Clear</button>
        <select id="ipamBulkCategory" aria-label="Category for the selected addresses">${ipamCategoryOptions("", "category…")}</select>
        <select id="ipamBulkKind" aria-label="Kind for the selected addresses"><option value="">kind…</option>${Object.entries(IPAM_KIND_LABELS).map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join("")}</select>
        <input id="ipamBulkTag" placeholder="add tag" style="width:110px">
        <input id="ipamBulkOwner" placeholder="owner" style="width:110px">
        <button class="btn sm pri" onclick="ipamBulk()">Apply</button>
        <button class="btn sm danger" onclick="ipamBulk(true)" data-tip="Remove these addresses and everything written about them">Remove</button></div>
    <div class="ipam-box"><label class="ipam-all-cards small"><input type="checkbox" id="ipamAllCards" aria-label="Select every address shown" onchange="ipamSelectAll(this.checked)"
        ${rows.some(r => !r.cluster) && rows.filter(r => !r.cluster).every(r => ipamPicks().has(r.ip)) ? "checked" : ""}> Select all shown</label>
    <div class="card flat pad0"><div class="tblwrap"><table class="tbl dense stack ipam-table" data-sort="ipam"><thead><tr>
      <th data-nosort><input type="checkbox" id="ipamAll" aria-label="Select every address shown" onchange="ipamSelectAll(this.checked)"
        ${rows.some(r => !r.cluster) && rows.filter(r => !r.cluster).every(r => ipamPicks().has(r.ip)) ? "checked" : ""}></th>
      <th>Address</th><th>Name</th><th>MAC</th><th>Kind</th><th data-nosort>Seen</th><th data-nosort>Notes</th></tr></thead>
      ${rows.length ? ipamBodies(rows, subnet, !STATE.ipamFilter && !STATE.q)
        : `<tbody><tr><td colspan="7" class="empty">There are no addresses yet. Scan the subnet${u.configured ? ", sync UniFi," : ""} or add an address.</td></tr></tbody>`}
      </table></div></div></div>`, { actions, actionsClass: "ipam-head-acts" });
  ipamScanFollow(scanning);
}
/* While the subnet shown is being scanned, the page is read again every 3 s
   until the scan ends. A page poll (#1406): nothing is read in a hidden tab, a
   read with no answer is given up and tried again, and leaving the page or
   this section (networkTab moves NAV_TOKEN) stops it. Every draw calls this;
   one poll follows the visit, however often the page is drawn. */
let ipamScanPoll = null;
function ipamScanFollow(scanning) {
  const live = ipamScanPoll && !ipamScanPoll.stopped && ipamScanPoll.visit === window.NAV_TOKEN;
  if (!scanning) { ipamScanPoll?.stop(); ipamScanPoll = null; return; }
  if (live) return;
  ipamScanPoll?.stop();
  ipamScanPoll = UI.poll(signal => viewIpam({ signal }), 3000, { later: true, page: true });
  ipamScanPoll.visit = window.NAV_TOKEN;
}

/* ---------------- the table ---------------- */
const ipNum = ip => ip.split(".").reduce((n, o) => n * 256 + +o, 0);
const ipStr = n => [n >>> 24, (n >>> 16) & 255, (n >>> 8) & 255, n & 255].join(".");

/* A row in two short lines: the name, then one line of what else it is
   called - UniFi's hostname, reverse DNS, or the Services on a virtual IP. */
function ipamRow(row) {
  const second = row.cluster === "vip" ? (row.services || []).join(", ")
    : [row.name && row.unifi?.name && row.unifi.name !== row.name ? row.unifi.name : "", row.unifi?.hostname, row.scan?.rdns && row.scan.rdns !== row.name ? row.scan.rdns : ""]
      .filter(Boolean).join(" · ");
  const name = row.name ? `<b>${esc(row.name)}</b>`
    : row.unifi?.name ? `<span class="ipam-unifi-name" data-tip="The name from UniFi. Enter another name to replace it here.">${esc(row.unifi.name)}</span>` : "";
  const note = [row.note, row.owner ? `owner: ${row.owner}` : ""].filter(Boolean).join(" · ");
  const notes = row.flags.map(f => `<span class="ipam-flag ${f.level}" role="img" tabindex="0" aria-label="${esc(`${f.level === "warn" ? "Warning" : "Note"}: ${f.text}`)}" data-tip="${esc(f.text)}">${f.level === "warn" ? "⚠" : "ℹ"}</span>`).join("")
    + (row.tags || []).map(t => UI.chip(t, "neutral")).join("") + (note ? `<span class="ipam-note" data-tip="${esc(note)}">${esc(note)}</span>` : "");
  // Cells with nothing in them are left empty, so on a phone - where each
  // row is a short card - they take no room.
  return `<tr class="ipam-row ${row.flags.some(f => f.level === "warn") ? "ipam-warn" : ""}">
    <td class="ip-pick">${row.cluster ? "" : `<input type="checkbox" class="ipam-pick" value="${esc(row.ip)}" aria-label="Select ${esc(row.ip)}" onchange="ipamPicked(this)" ${ipamPicks().has(row.ip) ? "checked" : ""}>`}</td>
    <td class="ip-addr mono nowrap" data-sort="${ipNum(row.ip)}"><a style="cursor:pointer" onclick="ipamEdit(${jsq(row.ip)})">${esc(row.ip)}</a>${row.in_dhcp ? ' <span class="dim xs" data-tip="Inside the DHCP range">dhcp</span>' : ""}</td>
    <td data-label="Name" class="ip-name ipam-name">${name || row.category || second ? `<div class="ipam-line">${ipamCategoryIcon(row.category)}${name}</div>
      ${second ? `<div class="ipam-line dim xs mono" title="${esc(second)}">${esc(second)}</div>` : ""}` : ""}</td>
    <td data-label="MAC" class="ip-mac mono xs nowrap">${esc(row.mac || "")}</td>
    <td data-label="Kind" class="ip-kind nowrap">${ipamKind(row)}</td>
    <td data-label="Seen" class="ip-seen nowrap">${ipamSeen(row)}</td>
    <td data-label="Notes" class="ip-notes ipam-notes">${notes ? `<div class="ipam-line">${notes}</div>` : ""}</td></tr>`;
}

/* Rows in address order, with the free runs between them as dividers that
   open to list each free address. Only in address order and unfiltered:
   anywhere else a gap means nothing. */
function ipamBodies(rows, subnet, gaps) {
  const sort = sortState("ipam");
  if (!gaps || (sort && !(sort.col === 1 && sort.dir > 0))) return `<tbody>${rows.map(ipamRow).join("")}</tbody>`;
  const [base, bits] = subnet.cidr.split("/");
  // >>> 0: JavaScript's & is signed, and 192.x is past 2^31.
  const first = ((ipNum(base) & (~0 << (32 - +bits))) >>> 0) + 1, last = first + 2 ** (32 - +bits) - 3;
  const sorted = [...rows].sort((a, b) => ipNum(a.ip) - ipNum(b.ip));
  const out = [];
  let cursor = first, chunk = [];
  const flush = () => { if (chunk.length) out.push(`<tbody>${chunk.map(ipamRow).join("")}</tbody>`); chunk = []; };
  sorted.forEach(row => {
    const n = ipNum(row.ip);
    if (n > cursor) { flush(); out.push(ipamGap(cursor, n - 1, subnet)); }
    chunk.push(row);
    cursor = Math.max(cursor, n + 1);
  });
  flush();
  if (cursor <= last) out.push(ipamGap(cursor, last, subnet));
  return out.join("");
}

function ipamGap(from, to, subnet) {
  const key = `${subnet.id}:${from}`, open = (STATE.ipamOpenGaps || new Set()).has(key);
  const count = to - from + 1;
  const d1 = subnet.dhcp_start ? ipNum(subnet.dhcp_start) : 0, d2 = subnet.dhcp_end ? ipNum(subnet.dhcp_end) : -1;
  const inDhcp = Math.max(0, Math.min(to, d2) - Math.max(from, d1) + 1);
  const range = count === 1 ? ipStr(from) : `${ipStr(from)} – ${ipStr(to)}`;
  const addresses = open ? Array.from({ length: count }, (_, i) => from + i).map(n => {
    const ip = ipStr(n), dhcp = n >= d1 && n <= d2, gw = subnet.gateway === ip;
    return `<tr class="ipam-free"><td></td><td class="mono nowrap">${ip}</td>
      <td colspan="4" class="dim xs">${gw ? "the gateway" : dhcp ? "free · inside the DHCP range, so the DHCP server may lease it" : "free"}</td>
      <td class="nowrap">${gw ? "" : `<a class="ipam-doc" data-need="operator" onclick="ipamEdit(${jsq(ip)})">＋ Document</a>`}</td></tr>`;
  }).join("") : "";
  return `<tbody class="grouphead ipam-gap"><tr><td colspan="7"><button type="button" class="ipam-gap-head" aria-expanded="${open}" onclick="ipamToggleGap(${jsq(key)})">
      <span class="wgroup-chevron">›</span><span class="mono">${esc(range)}</span>
      <span class="dim xs">${count} free${inDhcp ? ` · ${inDhcp === count ? "all" : inDhcp} in the DHCP range` : ""}</span></button></td></tr>${addresses}</tbody>`;
}
window.ipamToggleGap = key => {
  STATE.ipamOpenGaps = STATE.ipamOpenGaps || new Set();
  STATE.ipamOpenGaps.has(key) ? STATE.ipamOpenGaps.delete(key) : STATE.ipamOpenGaps.add(key);
  renderIpam();
};

window.ipamCopy = ip => { navigator.clipboard?.writeText(ip); toast(`${ip} copied`, "ok"); };
window.ipamPicked = box => {
  if (box) box.checked ? ipamPicks().add(box.value) : ipamPicks().delete(box.value);
  const n = ipamPicks().size, boxes = $$(".ipam-pick");
  $("#ipamBulk").hidden = !n;
  $("#ipamBulkCount").textContent = `${n} selected`;
  const all = boxes.length > 0 && boxes.every(b => b.checked);
  ["#ipamAll", "#ipamAllCards"].forEach(id => { if ($(id)) $(id).checked = all; });
};
window.ipamSelectAll = on => {
  $$(".ipam-pick").forEach(box => { box.checked = on; on ? ipamPicks().add(box.value) : ipamPicks().delete(box.value); });
  if (!on) ipamPicks().clear();
  ipamPicked();
};

const ipamPost = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

/* What removing addresses does: the list forgets them - name, notes and the
   last scan's answer - and anything still on the network is found again. */
const ipamRemoveQuestion = count => `Remove ${count === 1 ? "this address" : `${count} addresses`} from the list? ` +
  `Its name, notes and tags are deleted. A device still using ${count === 1 ? "it" : "one"} appears again after the next scan${ipamUnifiOn() ? " or UniFi sync" : ""}.`;
window.ipamBulk = async (forget = false) => {
  const ips = [...ipamPicks()];
  if (forget && !(await ask(ipamRemoveQuestion(ips.length), { title: "Remove addresses", ok: "Remove addresses", danger: true }))) return;
  const changes = forget ? { forget: true } : {};
  if (!forget) {
    if ($("#ipamBulkKind").value) changes.kind = $("#ipamBulkKind").value;
    if ($("#ipamBulkCategory").value) changes.category = $("#ipamBulkCategory").value;
    if ($("#ipamBulkTag").value.trim()) changes.tags_add = [$("#ipamBulkTag").value.trim()];
    if ($("#ipamBulkOwner").value.trim()) changes.owner = $("#ipamBulkOwner").value.trim();
    if (!Object.keys(changes).length) return toast("Choose a category, kind, tag or owner to set", "bad");
  }
  try {
    const r = await ipamPost("/api/ipam/bulk", { ips, changes }); toast(r.detail, "ok");
    ipamPicks().clear();
    ["ipamBulkCategory", "ipamBulkKind", "ipamBulkTag", "ipamBulkOwner"].forEach(id => { const el = document.getElementById(id); if (el) el.value = ""; });
    document.activeElement?.blur?.();
    viewIpam();
  }
  catch (e) { toast(e.message, "bad"); }
};

window.ipamEdit = (ip = "") => {
  const data = STATE.data.ipam, subnet = ipamSubnetPick(data.subnets);
  const row = ipamRows(subnet).find(r => r.ip === ip) || { ip: ip || subnet.next_free[0] || "", tags: [] };
  if (row.cluster) {
    return modal(ip, `<p class="muted small">${row.cluster === "node" ? "A cluster host's address, read from Kubernetes." : `A cluster virtual IP, used by ${esc((row.services || []).join(", "))}.`} It is shown here so nothing else is given it, and is changed where it is set, not here.</p>`);
  }
  modal(ip ? `Address · ${ip}` : "Document an address", `
    <div class="f2"><div class="f"><label>Address</label><input id="ia_ip" class="mono" value="${esc(row.ip)}" ${ip ? "readonly" : "data-ipam"}></div>
      <div class="f"><label>Kind</label><select id="ia_kind"><option value="">not set</option>${Object.entries(IPAM_KIND_LABELS).map(([k, l]) =>
        `<option value="${k}" ${row.kind === k ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></div></div>
    <div class="f2"><div class="f"><label>Name</label><input id="ia_name" value="${esc(row.name || "")}" maxlength="60" placeholder="${esc(row.unifi?.name || "e.g. Office printer")}"></div>
      <div class="f"><label>MAC</label><input id="ia_mac" class="mono" value="${esc(row.mac || "")}" placeholder="aa:bb:cc:dd:ee:ff"></div></div>
    <div class="f2"><div class="f"><label>Category</label><select id="ia_category">${ipamCategoryOptions(row.category || "")}</select></div>
      <div class="f"><label>Owner</label><input id="ia_owner" value="${esc(row.owner || "")}" maxlength="60"></div></div>
    <div class="f"><label>Tags</label><input id="ia_tags" value="${esc((row.tags || []).join(", "))}" placeholder="iot, office"></div>
    ${row.unifi && (row.unifi.name || row.unifi.hostname) ? `<div class="dim xs" style="margin:-4px 0 10px">UniFi calls it ${esc([row.unifi.name, row.unifi.hostname].filter(Boolean).join(" · "))}. The name entered here is stored separately, and a sync never changes it.</div>` : ""}
    <div class="f"><label>Notes</label><textarea id="ia_note" rows="3" maxlength="300">${esc(row.note || "")}</textarea></div>
    ${UI.notices((row.flags || []).map(f => [f.level === "warn" ? "bad" : "info", f.text]))}
    ${row.scan?.up ? `<div class="dim xs">Last scan: responding${row.scan.ports?.length ? ` on ${row.scan.ports.join(", ")}` : ""}${row.scan.rdns ? ` · ${esc(row.scan.rdns)}` : ""}</div>` : ""}
    ${UI.actions(`<button class="btn pri" onclick="ipamSave()">Save</button><button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>
      ${ip && ipamRows(subnet).some(r => r.ip === ip) ? `<button class="btn danger" style="margin-left:auto" data-need="operator" onclick="ipamRemove(${jsq(ip)})">Remove</button>` : ""}`)}`);
};
window.ipamRemove = async ip => {
  if (!(await ask(ipamRemoveQuestion(1), { title: "Remove address", ok: "Remove address", danger: true }))) return;
  try { const r = await ipamPost("/api/ipam/bulk", { ips: [ip], changes: { forget: true } }); toast(r.detail, "ok"); ipamPicks().delete(ip); closeModal(); viewIpam(); }
  catch (e) { toast(e.message, "bad"); }
};
window.ipamSave = async () => {
  const body = { ip: $("#ia_ip").value.trim(), kind: $("#ia_kind").value, category: $("#ia_category").value, name: $("#ia_name").value, mac: $("#ia_mac").value,
    owner: $("#ia_owner").value, note: $("#ia_note").value, tags: $("#ia_tags").value.split(",").map(t => t.trim()).filter(Boolean) };
  try { await ipamPost("/api/ipam/record", body); toast(`${body.ip} saved`, "ok"); closeModal(); viewIpam(); }
  catch (e) { toast(e.message, "bad"); }
};

window.ipamScan = async id => {
  try { const r = await ipamPost("/api/ipam/scan", { subnet: id }); toast(r.detail, "ok"); setTimeout(viewIpam, 800); }
  catch (e) { toast(e.message, "bad"); }
};
window.ipamSync = async () => {
  try { const r = await ipamPost("/api/ipam/unifi/sync", {}); toast(r.detail, "ok"); }
  catch (e) { toast(e.message, "bad"); }
  await ipamAfterUnifi();
};

/* ---------------- subnets ---------------- */
function ipamSubnetRow(s = {}) {
  return `<div class="ipam-subnet card flat">
    <div class="f2"><div class="f"><label>Subnet</label><input class="is-cidr mono" value="${esc(s.cidr || "")}" placeholder="192.0.2.0/24"></div>
      <div class="f"><label>Name</label><input class="is-name" value="${esc(s.name || "")}" placeholder="LAN" maxlength="40"></div></div>
    <div class="ipam-subnet-grid"><div class="f"><label>Gateway</label><input class="is-gw mono" value="${esc(s.gateway || "")}"></div>
      <div class="f"><label>DHCP from</label><input class="is-d1 mono" value="${esc(s.dhcp_start || "")}"></div>
      <div class="f"><label>DHCP to</label><input class="is-d2 mono" value="${esc(s.dhcp_end || "")}"></div>
      <div class="f"><label>VLAN</label><input class="is-vlan" type="number" min="1" max="4094" value="${s.vlan || ""}"></div></div>
    <div class="row"><input class="is-note" aria-label="Notes" value="${esc(s.note || "")}" placeholder="Notes" style="flex:1">
      <button class="btn sm danger" type="button" onclick="this.closest('.ipam-subnet').remove()">Remove</button></div></div>`;
}
window.ipamSubnets = (add = "") => {
  const data = STATE.data.ipam || { subnets: [] };
  modal("Subnets", `<p class="muted small">Track subnets up to /22. Add DHCP ranges to flag address conflicts and suggest free addresses outside those ranges.</p>
    <div id="is_rows">${data.subnets.map(ipamSubnetRow).join("")}${add ? ipamSubnetRow({ cidr: add, name: "LAN", gateway: add.replace(/\.0\/24$/, ".1") }) : ""}</div>
    <div class="row" style="margin-top:10px"><button class="btn" onclick="$('#is_rows').insertAdjacentHTML('beforeend', ipamSubnetRow())">＋ Subnet</button>
      ${(data.suggested || []).map(c => `<button class="btn" onclick="$('#is_rows').insertAdjacentHTML('beforeend', ipamSubnetRow({cidr:${jsq(c)}}))">＋ ${esc(c)} <span class="dim">(cluster hosts)</span></button>`).join("")}
      ${(ipamUnifiOn() ? data.unifi_networks || [] : []).map((n, i) => `<button class="btn" onclick="$('#is_rows').insertAdjacentHTML('beforeend', ipamSubnetRow(STATE.data.ipam.unifi_networks[${i}]))">＋ ${esc(n.name || n.cidr)} <span class="dim">(UniFi${n.vlan ? ` · VLAN ${n.vlan}` : ""})</span></button>`).join("")}</div>
    ${UI.actions(`<button class="btn pri" onclick="ipamSubnetsSave()">Save subnets</button><button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>`)}`, true);
};
window.ipamSubnetRow = ipamSubnetRow;
window.ipamSubnetsSave = async () => {
  const subnets = $$("#is_rows .ipam-subnet").map(el => ({ cidr: $(".is-cidr", el).value.trim(), name: $(".is-name", el).value,
    gateway: $(".is-gw", el).value.trim(), dhcp_start: $(".is-d1", el).value.trim(), dhcp_end: $(".is-d2", el).value.trim(),
    vlan: $(".is-vlan", el).value, note: $(".is-note", el).value })).filter(s => s.cidr);
  try { await ipamPost("/api/ipam/subnets", { subnets }); toast("Subnets saved", "ok"); closeModal(); viewIpam(); }
  catch (e) { toast(e.message, "bad"); }
};

/* ---------------- UniFi ---------------- */
/* The IPAM record, for UniFi: read, or why it could not be (#620). A failed
   read keeps what was read before and says so; it never makes up an empty one. */
async function ipamUnifiRead() {
  try { STATE.data.ipam = await api("/api/ipam"); STATE.data.ipamUnread = ""; }
  catch (e) { STATE.data.ipamUnread = e.message; }
}
/* Settings › Connections: read the UniFi card's record, then paint the card. */
async function unifiCardLoad() {
  await ipamUnifiRead();
  const host = $("#unifiCard");
  if (host) host.outerHTML = ipamUnifiCard();
}
window.unifiCardLoad = unifiCardLoad;
window.ipamUnifi = async () => {
  // Saving sends every field, so the dialog starts only from a connection that was read.
  if (!STATE.data.ipam || STATE.data.ipamUnread) {
    modal("UniFi", '<div class="empty"><span class="spin2"></span> Reading the UniFi connection…</div>');
    await ipamUnifiRead();
    if (!$("#mbody .spin2")) return;            // closed while it was read
    if (STATE.data.ipamUnread) {
      if ($("#mbody")) $("#mbody").innerHTML = UI.callout("bad", "The UniFi connection could not be read", `${esc(STATE.data.ipamUnread)} · Nothing can be saved over it until it is read.`)
        + UI.actions(UI.cancel("Close") + UI.button("Try again", "ipamUnifi()", { kind: "pri" }));
      return;
    }
  }
  const u = (STATE.data.ipam || {}).unifi || {};
  modal("UniFi", `<p class="muted small">Import UniFi devices, clients and DHCP reservations without changing the controller. Create an API key under <b>Settings → Control Plane → Integrations</b>.</p>
    <div class="f"><label>Console address</label><input id="uf_url" value="${esc(u.url || "")}" placeholder="https://192.0.2.1"></div>
    <div class="f2"><div class="f"><label>API key</label><input id="uf_key" type="password" autocomplete="off" placeholder="${u.has_key ? "saved · leave blank to keep" : "paste the key"}"></div>
      <div class="f"><label>Site</label><input id="uf_site" value="${esc(u.site || "default")}"></div></div>
    <label class="switch"><input type="checkbox" id="uf_tls" ${u.verify_tls ? "checked" : ""}> Check the console's certificate ${tip("Consoles come with a self-signed certificate, so this is off unless the console has a trusted certificate.")}</label>
    ${u.last_sync ? `<div class="dim xs">Last synced ${esc(fmtAgo(Date.now() / 1000 - u.last_sync))}${u.site_name ? ` from ${esc(u.site_name)}` : ""}${u.note ? ` · ${esc(u.note)}` : ""}</div>` : ""}
    ${u.last_error ? `${UI.callout("bad", "", `${esc(u.last_error)}`)}` : ""}
    ${UI.actions(`<button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>
      <button class="btn" data-need="admin" onclick="ipamUnifiSave(false)">Save</button>
      <button class="btn pri" data-need="admin" onclick="ipamUnifiSave(true)">Save and sync</button>`,
      // Disconnecting is not the result of this dialog: it sits on the left, away from Save.
      u.configured ? '<button class="btn danger" data-need="admin" onclick="ipamUnifiForget()">Disconnect</button>' : "")}`);
};
window.ipamUnifiSave = async sync => {
  try {
    await ipamPost("/api/ipam/unifi", { url: $("#uf_url").value.trim(), api_key: $("#uf_key").value, site: $("#uf_site").value.trim(), verify_tls: $("#uf_tls").checked });
    closeModal();
    if (sync) await ipamSync(); else toast("UniFi settings saved", "ok");
    ipamAfterUnifi();
  } catch (e) { toast(e.message, "bad"); }
};
window.ipamUnifiForget = async () => {
  if (!(await ask("Disconnect UniFi? Its key is deleted, and the IP addresses page stops showing information from UniFi. Nothing on the controller changes.", { title: "Disconnect UniFi", ok: "Disconnect UniFi", danger: true }))) return;
  try { await ipamPost("/api/ipam/unifi", { forget: true }); toast("UniFi disconnected", "ok"); closeModal(); ipamAfterUnifi(); }
  catch (e) { toast(e.message, "bad"); }
};
/* Whichever page the dialog was opened from shows the change. */
async function ipamAfterUnifi() {
  await ipamUnifiRead();
  if (STATE.view === "settings") { const host = $("#unifiCard"); if (host) host.outerHTML = ipamUnifiCard(); }
  else if (STATE.view === "network") renderIpam();
}

/* Settings > Connections: where UniFi is connected. */
/* The controller, and how fresh what came from it is: synced hourly while
   connected, so a sync more than a day old means something is wrong (#351). */
const UNIFI_STALE = 24 * 3600;
function ipamUnifiCard(now = Date.now() / 1000) {
  // Not read yet, or not read at all: never "not connected" on a guess (#620).
  const unread = STATE.data.ipamUnread;
  if (!STATE.data.ipam) return UI.settingsCard(`${UI.moduleHeader(`UniFi Network`, `Shows its clients, devices, reserved addresses, networks and names on the IP addresses page`, ``)}
    ${unread ? UI.callout("bad", "The UniFi connection could not be read", esc(unread)) + UI.button("Try again", "unifiCardLoad()")
      : '<div class="empty small"><span class="spin2"></span> Reading the UniFi connection…</div>'}`, {tab:`connections`, id:`unifiCard`});
  const u = ((STATE.data.ipam || {}).unifi) || {};
  const age = u.last_sync ? now - u.last_sync : null;
  const stale = u.configured && (age === null || age > UNIFI_STALE);
  const state = !u.configured ? UI.chip("not connected", "neutral") : u.last_error ? UI.chip("sync failing", "bad")
    : stale ? UI.chip("out of date", "warn") : UI.chip("connected", "ok");
  const when = t => fmtAt(t, { weekday: true });
  const facts = u.configured ? UI.facts([
    ["Controller", `<span class="mono">${esc(u.url)}</span>${u.site_name ? ` <span class="dim xs">· ${esc(u.site_name)}</span>` : ""}`],
    ["Last sync", u.last_sync ? `<span data-tip="${esc(when(u.last_sync))}">${esc(fmtAgo(age))}</span> <span class="dim xs">· every hour while connected</span>` : "Not yet"],
    ...(u.last_error && u.last_attempt ? [["Last attempt", `${esc(fmtAgo(now - u.last_attempt))} <span class="dim xs">· failed</span>`]] : [])]) : "";
  return `${UI.settingsCard(`
    ${UI.moduleHeader(`UniFi Network`, `Shows its clients, devices, reserved addresses, networks and names on the IP addresses page`, ``)}
    ${serviceRow(u.configured ? "UniFi controller" : "No controller", state,
      u.configured ? "" : "Optional. Without it, the IP addresses page uses scans and the details entered there.",
      actionBar([u.configured ? { label: "Sync now", run: "ipamSync()", need: "operator", pri: true } : null,
        { label: u.configured ? "Edit" : "Connect UniFi", run: "ipamUnifi()", need: "admin", pri: !u.configured }]))}
    ${facts}
    ${unread ? UI.callout("warn", "The UniFi connection could not be read just now", `${esc(unread)} · This is the connection as last read.`) : ""}
    ${u.configured && u.last_error ? UI.callout("bad", "The last sync failed", esc(u.last_error)) : ""}
    ${u.configured && !u.last_error && stale ? UI.callout("warn", u.last_sync ? `Last synced ${fmtAgo(age)}` : "Not synced yet",
      "Addresses and names may have changed since then. Sync to refresh them.") : ""}`, {tab:`connections`, id:`unifiCard`})}`;
}
window.ipamUnifiCard = ipamUnifiCard;

/* ---------------- export ---------------- */
window.ipamExport = () => {
  const subnet = ipamSubnetPick(STATE.data.ipam.subnets);
  const cell = value => `"${String(value ?? "").replace(/"/g, '""')}"`;
  const unifi = ipamUnifiOn();
  const head = ["address", "name", ...(unifi ? ["unifi_name", "hostname"] : []), "mac", "kind", "category", "cluster", "owner", "tags", "note", "answering", ...(unifi ? ["unifi"] : [])];
  const lines = [head.join(",")].concat(ipamRows(subnet).map(r => [r.ip, r.name, ...(unifi ? [r.unifi?.name, r.unifi?.hostname] : []),
    r.mac, r.kind, r.category, r.cluster, r.owner, (r.tags || []).join(" "), r.note, r.scan?.up ? "yes" : "",
    ...(unifi ? [r.unifi ? r.unifi.type || "yes" : ""] : [])].map(cell).join(",")));
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/csv" }));
  link.download = `${subnet.cidr.replace(/[./]/g, "-")}-addresses.csv`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
};

/* ---------------- import ---------------- */
const IPAM_TEMPLATE = [
  "address,name,mac,kind,category,owner,tags,note",
  "192.0.2.10,NAS-01,aa:bb:cc:dd:ee:10,static,nas,,storage backup,Unraid - admin on port 80",
  "192.0.2.2,Core switch,aa:bb:cc:dd:ee:02,infrastructure,switch,,network,Rack top",
].join("\n") + "\n";
function ipamDownload(name, text) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
window.ipamTemplate = () => ipamDownload("homestead-addresses-template.csv", IPAM_TEMPLATE);
window.ipamImport = () => {
  modal("Import addresses", `<p class="muted small">Import a CSV with an <span class="mono">address</span> column. Blank cells preserve existing values; unknown columns are ignored. ${tip("Optional columns: name, mac, kind, category, owner, tags and note. Use the template below.")}</p>
    <p class="dim xs">kind: ${Object.keys(IPAM_KIND_LABELS).join(", ")} · category: ${Object.keys(IPAM_CATEGORIES).join(", ")} · tags separated by spaces</p>
    <div class="row" style="margin:12px 0"><button class="btn" onclick="ipamTemplate()">Download template</button>
      <label class="btn pri" style="cursor:pointer">Choose CSV…<input type="file" accept=".csv,text/csv" hidden onchange="ipamImportFile(this.files[0])"></label></div>
    <div id="ipamImportResult"></div>`);
};
window.ipamImportFile = async file => {
  if (!file) return;
  const host = $("#ipamImportResult");
  host.innerHTML = '<div class="dim small"><span class="spin2"></span> importing</div>';
  try {
    const r = await ipamPost("/api/ipam/import", { csv: await file.text() });
    toast(r.detail, "ok"); closeModal(); viewIpam();
  } catch (e) { host.innerHTML = `${UI.callout("bad", "", `${esc(e.message)}`)}`; }
};
