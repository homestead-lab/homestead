/* Physical storage, by Longhorn disk. Live files aren't an extra layer:
   some or all may be read from snapshots. Never add them to allocated bytes. */
function storageDriveFor(d, inventory) {
  const matches = [];
  const path = d.path?.replace(/\/+$/, "");
  for (const disk of inventory?.nodes?.[d.node] || []) {
    for (const mount of disk.longhorn || []) {
      if (!path || path !== mount.path?.replace(/\/+$/, "")) continue;
      matches.push({disk, mount});
    }
  }
  if (matches.length !== 1 || matches[0].mount.missing) return {};
  const {disk, mount} = matches[0];
  if (!disk.device) return {};
  const kind = ["HDD","SSD","NVMe"].find(k=>k.toLowerCase()===String(disk.kind).toLowerCase());
  return {device:disk.device, kind, filesystem:mount.filesystem_key};
}

function storageDiskRows(storage, volumes, inventory) {
  const gib = 1024 ** 3;
  const min = storage.minimum_free_pct;
  const ids = new Set(), paths = new Set();
  let duplicates = false;
  const filesystems = new Map();
  const disks = [];
  for (const d of storage.disks || []) {
    const path = JSON.stringify([d.node,d.path || d.disk_id]);
    if ((d.disk_id && ids.has(d.disk_id)) || paths.has(path)) {
      duplicates = true;
      continue;
    }
    ids.add(d.disk_id);
    paths.add(path);
    const drive = storageDriveFor(d, inventory);
    const fs = drive.filesystem && JSON.stringify([d.node,drive.device,drive.filesystem]);
    // Multiple Longhorn folders can report the same underlying filesystem.
    // Count its space once, retaining every folder for replica attribution.
    const prior = fs && filesystems.get(fs);
    if (prior) {
      prior.locations.push(d);
      prior.pressure ||= d.pressure;
      prior.risk ||= !!d.pressure;
      if (prior.capacity_bytes !== d.capacity_bytes || prior.free_bytes !== d.free_bytes ||
          prior.cap_gb !== d.cap_gb || prior.avail_gb !== d.avail_gb) {
        prior.known = prior.short = false;
        prior.capacity = prior.free = prior.used = prior.floor = null;
        duplicates = true;
      }
      continue;
    }
    const capacity = d.capacity_bytes === undefined ? d.cap_gb : d.capacity_bytes / gib;
    const free = d.free_bytes === undefined ? d.avail_gb : d.free_bytes / gib;
    const known = d.free_bytes !== null && capacity > 0 && Number.isFinite(free) && free >= 0 && free <= capacity;
    const floor = known && Number.isFinite(min) && min >= 0 && min <= 100 ? capacity * min / 100 : null;
    const short = floor !== null && free <= floor;
    const row = {...d, ...drive, locations:[d], key:JSON.stringify([d.node, d.disk_id || d.path]),
      rows:[], capacity, free, known, floor, short, used:known ? capacity - free : null, risk:short || !!d.pressure};
    disks.push(row);
    if (fs) filesystems.set(fs,row);
  }
  let missing = 0;
  const byHost = new Map();
  for (const disk of disks) {
    if (!byHost.has(disk.node)) byHost.set(disk.node, []);
    byHost.get(disk.node).push(disk);
  }
  for (const v of volumes) {
    if (!v.copies) missing++;
    for (const c of v.copies || []) {
      const host = byHost.get(c.node) || [];
      const matches = host.filter(d => d.locations.some(x => c.disk_id && x.disk_id ? c.disk_id === x.disk_id :
        c.path && x.path ? c.path.replace(/\/+$/,"") === x.path.replace(/\/+$/,"") : host.length === 1 && !x.path));
      if (matches.length !== 1) { missing++; continue; }
      const good = (c.whole ?? c.healthy) && !c.rebuilding && v.robustness !== "faulted";
      const layers = good && v.space_bytes;
      const split = layers && Number.isFinite(layers.head) && layers.head >= 0 &&
        Number.isFinite(layers.snapshots) && layers.snapshots >= 0;
      const amount = split ? (layers.head + layers.snapshots) / gib :
        good && v.actual_gb > 0 ? v.actual_gb : null;
      // Files can live in any layer. Compare current filesystem use with
      // each measured copy, never with an old or partial reading.
      const files = v.filesystem?.used_gb;
      const comparable = Number.isFinite(amount) && Number.isFinite(files) && files>=0 && files<=amount;
      matches[0].rows.push({id:v.name, key:volumeKey(v), name:v.pvc_name || v.name, ns:v.namespace, amount,
        fileEstimate:comparable ? files : null, extra:comparable ? amount-files : null,
        node:c.node, path:c.path || matches[0].path, scheduled:split ? layers.scheduled / gib : null,
        restart:split ? layers.restart / gib : null,
        blocked:v.recovery_block?.disks?.some(x=>x.host===c.node && matches[0].locations.some(y=>x.path?.replace(/\/$/,"")===y.path)),
        snapshots:split ? layers.snapshots / gib : null, system:split ? layers.system / gib : null,
        pending:split ? layers.merging / gib : null,
        state:v.robustness === "faulted" ? "Offline" : c.rebuilding ? "Rebuilding" : !good ? "Unconfirmed copy" : "",
        files:v.filesystem?.used_gb ?? v.last_filesystem?.used_gb,
        capacity:(v.filesystem ?? v.last_filesystem)?.capacity_gb, previous:!v.filesystem});
    }
  }
  for (const d of disks) {
    d.rows.sort((a,b) => (b.amount ?? -1) - (a.amount ?? -1) || a.name.localeCompare(b.name));
    d.total = d.rows.reduce((n,r) => n + (r.amount || 0), 0);
    d.snapshots = d.rows.reduce((n,r) => n + (r.snapshots || 0), 0);
    d.fileEstimate = d.rows.reduce((n,r) => n + (r.fileEstimate || 0), 0);
    d.extra = d.rows.reduce((n,r) => n + (r.extra || 0), 0);
    d.unsplit = d.rows.reduce((n,r) => n + (r.extra===null ? r.amount || 0 : 0), 0);
    d.other = d.known && d.total <= d.used ? d.used - d.total : null;
  }
  disks.sort((a,b) => Number(b.risk)-Number(a.risk) ||
    ((a.known ? a.free/a.capacity : 2)-(b.known ? b.free/b.capacity : 2)) || a.key.localeCompare(b.key));
  const groups = new Map();
  for (const disk of disks) {
    for (const row of disk.rows) {
      const key = row.key || JSON.stringify([row.ns,row.name]);
      if (!groups.has(key)) groups.set(key, {...row, copies:[]});
      groups.get(key).copies.push(row);
    }
  }
  const rows = Array.from(groups.values(), row => {
    for (const key of ["amount","snapshots","scheduled","system","pending","restart","fileEstimate","extra"]) {
      const items = row.copies.map(r=>r[key]).filter(Number.isFinite);
      row[key] = items.length ? items.reduce((n,x)=>n+x,0) : null;
    }
    row.partial = row.amount !== null && row.copies.some(r=>r.amount===null);
    row.state = [...new Set(row.copies.map(c=>c.state).filter(Boolean))].join(" · ");
    row.blocked = row.copies.some(c=>c.blocked);
    return row;
  }).sort((a,b)=>(b.amount ?? -1)-(a.amount ?? -1) || a.name.localeCompare(b.name));
  const cluster = {key:"cluster",cluster:true,rows,known:disks.every(d=>d.known),floor:null,
    risks:disks.filter(d=>d.risk)};
  for (const key of ["capacity","free","used","fileEstimate","extra","snapshots","unsplit","other","total"]) {
    cluster[key] = disks.every(d=>Number.isFinite(d[key])) ? disks.reduce((n,d)=>n+d[key],0) : null;
  }
  // Report cluster-wide space using cluster totals. A small discrepancy on
  // one disk shouldn't invalidate the breakdown on every other disk.
  if (cluster.known && cluster.total<=cluster.used) cluster.other=cluster.used-cluster.total;
  return {disks, cluster, missing, duplicates};
}

function storageSize(n) {
  if (!Number.isFinite(n)) return "Unknown";
  if (n > 0 && n < 0.1) return "<0.1 GiB";
  return new Intl.NumberFormat("en-US",{maximumFractionDigits:1}).format(n) + " GiB";
}

function storageMeter(d, compact = false) {
  if (!d.known) return "";
  const values = d.other === null || compact ? [["used",d.used]] :
    [["current",d.fileEstimate],["snap",d.extra],["combined",d.unsplit],["other",d.other]];
  return `<div class="space-meter${compact ? " mini" : ""}" aria-hidden="true">${values.map(([key,n]) =>
    n ? `<span class="space-${key}" style="width:${n / d.capacity * 100}%"></span>` : "").join("")}
    ${d.floor === null ? "" : `<i style="right:${100*d.floor/d.capacity}%"></i>`}</div>`;
}

function storageDriveIcon(kind) {
  const shapes = {
    HDD:'<rect x="4" y="2" width="16" height="20" rx="3"/><circle cx="12" cy="10" r="5"/><circle cx="12" cy="10" r="1"/><path d="m17 18-4-5M7 19h2"/>',
    SSD:'<rect x="2" y="4" width="20" height="16" rx="3"/><rect x="8" y="8" width="8" height="8" rx="1"/><path d="M10 6v2m4-2v2m-4 8v2m4-2v2M6 10h2m-2 4h2m8-4h2m-2 4h2"/>',
    NVMe:'<path d="M2 7h20v10H2v-3a2 2 0 0 0 0-4zM19 7v10m0-5h3"/><rect x="7" y="10" width="3" height="4" rx=".5"/><rect x="13" y="10" width="3" height="4" rx=".5"/>'
  };
  return `<svg class="space-icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round">${shapes[kind] || '<use href="#i-disk"/>'}</svg>`;
}

function storageDriveLabel(d) {
  return `<span class="space-drive">${storageDriveIcon(d.kind)}<b>${esc(d.kind || "Drive")}</b>${d.device ? `<span>${esc(d.device)}</span>` : ""}</span>`;
}

function storagePaths(d) {
  return (d.locations || [d]).map(x=>esc(x.path || "Storage")).join(" · ");
}

function storageDriveList(disks, selected) {
  const hosts = new Map();
  disks.forEach((d,index)=>{
    if (!hosts.has(d.node)) hosts.set(d.node,new Map());
    const drives = hosts.get(d.node);
    const key = d.device || d.key;
    if (!drives.has(key)) drives.set(key,[]);
    drives.get(key).push({d,index});
  });
  function location({d,index}, multiple) {
    const usage = d.risk ? "Low space" : d.known ? Math.round(100*d.used/d.capacity)+"% used" : "";
    return `<button type="button" class="space-choice${d.risk?" pressure":""}" aria-pressed="${d===selected}" onclick="selectStorageDisk(${Number(index)})">
      <span class="space-pair">${multiple ? `<b>${storagePaths(d)}</b>` : storageDriveLabel(d)}
        <strong>${d.known ? esc(storageSize(d.free)+" free") : "Unknown"}</strong></span>
      ${storageMeter(d,true)}
      <span class="space-pair space-sub"><span>${multiple ? (d.known ? esc(storageSize(d.capacity)+" total") : "") : storagePaths(d)}</span><span>${usage}</span></span>
    </button>`;
  }
  return [...hosts].sort(([a],[b])=>a.localeCompare(b,undefined,{numeric:true})).map(([host,drives])=>
    `<section class="space-host"><h3>${esc(host)}</h3>${[...drives.values()].map(parts=>
      parts.length===1 ? location(parts[0],false) :
        `<div class="space-partitions">${storageDriveLabel(parts[0].d)}${parts.map(p=>location(p,true)).join("")}</div>`
    ).join("")}</section>`
  ).join("");
}

function storageSpacePanel(d) {
  const size = storageSize;
  const shortBy = d.short ? Math.floor((d.floor - d.free)*10 + 1)/10 : null;
  const risk = d.risks?.[0];
  const blocked = d.rows.filter(r=>r.blocked);
  const reason = blocked.length ? "Recovery blocked for "+blocked.map(r=>esc(r.name)).join(", ")+". " : "";
  const explain = risk ? UI.callout("warn", d.risks.length===1 ? `${risk.node} is low on space` : `${d.risks.length} disks need attention`,
    `${reason}Each disk needs its own free space for recovery. <button class="space-link" type="button" onclick="selectStorageDisk(0)">Review ${esc(risk.node)} ${esc(risk.path || "disk")} →</button>`) :
    d.short ? UI.callout("warn", `Free at least ${size(shortBy)} on this disk`,
    reason || "A failed copy may be unable to restart until this disk is above the minimum.") :
    d.pressure ? UI.callout("warn","Longhorn has stopped placing copies here", "Review disk limits and allocated capacity in Hardware and storage.") : "";
  const groups = d.other === null ? [["used","Used",d.used]] : [
    ["current",d.cluster ? "Files across copies" : "Files",d.fileEstimate],["snap","Other volume data",d.extra],
    ["combined","Total only",d.unsplit],["other","Other or unmeasured",d.other]];
  const legend = [...groups,["free","Free",d.free]].filter(([key,,n])=> n>0 || key==="free").map(([key,label,n]) =>
    `<div><span><i class="space-${key}"></i>${label}</span><b>${esc(size(n))}</b></div>`).join("");
  const lines = d.rows.map(r=>{
    // The filesystem is shared by all copies. Only its reported capacity
    // determines fullness, independently of replication and snapshot costs.
    const measured = Number.isFinite(r.files) && Number.isFinite(r.capacity) &&
      r.capacity>0 && r.files>=0 && r.files<=r.capacity;
    const pct = measured ? 100*r.files/r.capacity : null;
    const usage = (r.previous && Number.isFinite(r.files) ? "Last seen · " : "") + (measured ?
      `${pct.toFixed(1)}% full · ${size(r.files)} of ${size(r.capacity)}` :
      Number.isFinite(r.files) ? `Files ${size(r.files)}` : "File usage unavailable");
    const cost = r.amount===null ? "Disk use unknown" : `${r.partial?"At least ":""}${size(r.amount)} on disk`;
    const hints = [r.ns && esc(r.ns),r.copies ? r.copies.length+" "+(r.copies.length===1?"copy":"copies") : "", r.state && esc(r.state),
      r.extra>0 ? esc(`${size(r.extra)} other volume data`) : "",
      r.snapshots === null && r.amount>0 ? 'Snapshot breakdown unavailable' : ""].filter(Boolean);
    const snapshots = r.snapshots || 0;
    return `<div class="space-line">
      <button type="button" class="space-open" aria-label="Open ${esc(r.name)} details · ${esc(usage)} · ${esc(cost)}" onclick="openDetails('volume',${jsq(r.key)},'overview')">
        <span class="space-pair"><span class="space-link">${esc(r.name)} ›</span>
          <strong>${esc(cost)}</strong></span>
        <span class="space-usage">${measured ? `<span class="space-meter mini" aria-hidden="true"><span class="space-current" style="width:${pct.toFixed(2)}%"></span></span>` : ""}
          <span>${esc(usage)}</span></span>
      </button>
      <div class="space-meta"><div class="space-sub">${hints.join(" · ")}</div>
        <button type="button" class="space-link" aria-label="Snapshots for ${esc(r.name)}" onclick="openDetails('volume',${jsq(r.key)},'snapshots')">Snapshots</button>
      ${r.copies || snapshots>0 ? `<details data-space-key="${esc(JSON.stringify([d.key,r.key,r.node,r.path]))}"><summary>${r.copies ? "Where space is used" : "Layer details"}</summary>
        <div class="space-breakdown">
        ${(r.copies || []).map(c=>`<div class="space-pair"><span>${esc(c.node)} · ${esc(c.path || "Storage")}</span><b>${esc(size(c.amount))}</b></div>`).join("")}
        ${snapshots>0 ? `<p>Snapshot layers include current files. ${esc(size(r.amount-snapshots))} written since the newest snapshot.
          ${r.scheduled>0 ? `Scheduled snapshots hold ${esc(size(r.scheduled))}.` : ""}
          ${r.restart>0 ? `Restart preparation snapshots hold ${esc(size(r.restart))}.` : ""}
          ${r.system>0 ? `Longhorn’s internal snapshots hold ${esc(size(r.system))}.` : ""}
          ${r.pending>0 ? `Of the snapshot data, ${esc(size(r.pending))} is marked for removal and may still be in use.` : ""}</p>` : ""}
        </div></details>` : ""}</div>
      </div>`;
  }).join("");
  return `<section class="card flat space-panel" id="storageDisk" tabindex="-1">
    <div class="space-pair"><h2>${d.cluster ? "Whole cluster" : esc(d.node)+" · "+storagePaths(d)}</h2>${d.known ? `<strong>${(100*d.used/d.capacity).toFixed(1)}% used</strong>` : ""}</div>
    ${d.known ? `<div class="space-sub">${esc(size(d.used))} used of ${esc(size(d.capacity))}${d.cluster ? " across all storage disks" : " · "+(d.floor === null ? "Minimum unknown" : esc(size(d.floor))+" minimum free")}</div>
      ${storageMeter(d)}<div class="space-legend">${legend}</div>` : "<p>Disk usage unavailable.</p>"}
    ${explain}
    ${d.known && d.other===null ? UI.callout("info","Usage readings differ",`Copy estimates exceed measured usage by ${esc(size(d.total-d.used))}. The free space shown comes from the disks.`) : ""}
    ${d.extra>0 || d.unsplit>0 ? `<p class="space-sub space-note">${d.extra>0 ? "Other volume data includes snapshot history, filesystem overhead and space awaiting trim. Only some can be freed. " : ""}${d.unsplit>0 ? "Stripes show the total when file usage can’t be compared." : ""}</p>` : ""}
    <div class="space-pair space-section"><h3>${d.cluster?"Volumes":"Volume copies"}</h3><span>${d.cluster?"Estimated across copies":"Estimated per copy"}</span></div>
    ${lines || '<p class="space-sub">No volume copies identified on this disk.</p>'}
    ${d.other>0 ? `<div class="space-line"><div class="space-pair"><b>Other or unmeasured</b><strong>${esc(size(d.other))}</strong></div><div class="space-sub">Includes host files, temporary recovery data and copies without a reported size. Check before removing anything.</div></div>` : ""}
    </section>`;
}

function selectStorageDisk(index) {
  const data = STATE.data.diskUsage;
  if (!data || (index!==-1 && !data.disks[index]) || STATE.view!=="space") return;
  STATE.spaceKey = index===-1 ? "cluster" : data.disks[index].key;
  data.pickerOpen = false;
  paintStorageOverview(data);
  const panel = document.getElementById("storageDisk");
  if (panel && window.matchMedia("(max-width: 850px)").matches) {
    panel.focus({preventScroll:true});
    panel.parentElement.scrollIntoView({block:"start"});
  }
}

function paintStorageOverview(data) {
  const {disks,missing,minimum,cluster,duplicates} = data;
  const selected = disks.find(d=>d.key===STATE.spaceKey) || cluster;
  const local = window.FLEET?.view?.members?.find(m=>m.self)?.name;
  const count = disks.filter(d=>d.risk).length;
  const hosts = new Set(disks.map(d=>d.node)).size;
  const headingHtml = [local ? esc(local) : "This cluster", `${Number(hosts)} host${hosts===1?"":"s"}`,
    count ? `${Number(count)} low on space` : "",Number.isFinite(minimum) ? `${Number(minimum)}% minimum free per disk` : ""].filter(Boolean).join(" · ");
  const list = storageDriveList(disks,selected);
  const expanded = new Set(Array.from(document.querySelectorAll("#storageDisk details[open]"), el=>el.dataset.spaceKey));
  paint(`${UI.pageHeader("Storage overview",headingHtml,UI.button("Volumes","go('storage')",{kind:"sm"}))}
    ${data.recoveryActive ? UI.callout("warn","Storage recovery in progress","New copies and Homestead snapshots may wait while Longhorn retries a failed copy.") : ""}
    ${data.inventoryUnread ? UI.callout("info","Drive types unavailable","Storage is listed by host and folder until the hardware inventory is available.") : ""}
    ${missing ? UI.callout("warn","Some copies could not be located","Disk totals include their space. The breakdown is incomplete.") : ""}
    ${duplicates ? UI.callout("warn","Duplicate disk readings","Repeated disks were counted once. Check disk assignments before using these estimates.") : ""}
    ${disks.length ? `<div class="space-layout">
      <button type="button" class="space-mobile" aria-expanded="${!!data.pickerOpen}" aria-controls="storageChoices" onclick="toggleStorageDrives(this)">
        ${selected.cluster ? "Whole cluster" : `<span>${esc(selected.node)}</span>${storageDriveLabel(selected)}`}
        <span>Choose drive</span>
      </button>
      <section class="card flat space-list" id="storageChoices">
      <button type="button" class="space-choice space-all" aria-pressed="${selected===cluster}" onclick="selectStorageDisk(-1)"><span class="space-pair"><b>Whole cluster</b><strong>${cluster.known ? esc(storageSize(cluster.free)+" free") : ""}</strong></span></button>
      ${list}
      <div class="space-sub">Each bar shows a storage location. The marker shows how much space to keep free.</div></section>
      ${storageSpacePanel(selected)}</div>` : '<div class="empty">No Longhorn disk readings are available.</div>'}`);
  for (const el of document.querySelectorAll("#storageDisk details")) el.open = expanded.has(el.dataset.spaceKey);
}

function toggleStorageDrives(button) {
  const open = button.getAttribute("aria-expanded")!=="true";
  STATE.data.diskUsage.pickerOpen = open;
  button.setAttribute("aria-expanded",String(open));
}

async function viewStorageOverview() {
  if (platformLacks("longhorn","Storage overview")) return;
  const token = window.NAV_TOKEN;
  const [storage,volumes,inventory] = await Promise.all([api("/api/storage"),api("/api/volumes"),
    api("/api/disks").catch(error=>({unread:error.message || "Drive inventory unavailable"}))]);
  if (token !== window.NAV_TOKEN) return;
  const data = {...storageDiskRows(storage,volumes,inventory),minimum:storage.minimum_free_pct,recoveryActive:storage.recovery_active};
  data.inventoryUnread = !!inventory?.unread;
  data.pickerOpen = document.getElementById("storageChoices") && STATE.data.diskUsage?.pickerOpen;
  STATE.data.diskUsage = data;
  STATE.data.vols = volumes;
  paintStorageOverview(data);
}

if (typeof module === "object" && module.exports) module.exports = {
  storageDriveFor, storageDiskRows, storageSize, storageMeter, storageDriveIcon, storageDriveLabel,
  storagePaths, storageDriveList, storageSpacePanel, selectStorageDisk, paintStorageOverview,
  toggleStorageDrives, viewStorageOverview
};
