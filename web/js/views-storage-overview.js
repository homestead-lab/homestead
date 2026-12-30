/* Physical storage, by Longhorn disk. Live files aren't an extra layer:
   some or all may be read from snapshots. Never add them to allocated bytes. */
function storageDiskRows(storage, volumes) {
  const gib = 1024 ** 3;
  const min = storage.minimum_free_pct;
  const ids = new Set(), paths = new Set();
  let duplicates = false;
  const disks = (storage.disks || []).filter(d => {
    const path = JSON.stringify([d.node,d.path || d.disk_id]);
    if ((d.disk_id && ids.has(d.disk_id)) || paths.has(path)) {
      duplicates = true;
      return false;
    }
    ids.add(d.disk_id);
    paths.add(path);
    return true;
  }).map(d => {
    const capacity = d.capacity_bytes === undefined ? d.cap_gb : d.capacity_bytes / gib;
    const free = d.free_bytes === undefined ? d.avail_gb : d.free_bytes / gib;
    const known = d.free_bytes !== null && capacity > 0 && Number.isFinite(free) && free >= 0 && free <= capacity;
    const floor = known && Number.isFinite(min) && min >= 0 && min <= 100 ? capacity * min / 100 : null;
    const short = floor !== null && free <= floor;
    return {...d, key:JSON.stringify([d.node, d.disk_id || d.path]), rows:[], capacity, free,
      known, floor, short, used:known ? capacity - free : null, risk:short || !!d.pressure};
  });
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
      const matches = host.filter(d => c.disk_id && d.disk_id ? c.disk_id === d.disk_id :
        c.path && d.path ? c.path === d.path : host.length === 1 && !d.path);
      if (matches.length !== 1) { missing++; continue; }
      const good = (c.whole ?? c.healthy) && !c.rebuilding && v.robustness !== "faulted";
      const layers = good && v.space_bytes;
      const split = layers && Number.isFinite(layers.head) && layers.head >= 0 &&
        Number.isFinite(layers.snapshots) && layers.snapshots >= 0;
      const amount = split ? (layers.head + layers.snapshots) / gib :
        good && v.actual_gb > 0 ? v.actual_gb : null;
      matches[0].rows.push({id:v.name, name:v.pvc_name || v.name, ns:v.namespace, amount,
        node:c.node, path:matches[0].path, scheduled:split ? layers.scheduled / gib : null,
        restart:split ? layers.restart / gib : null,
        blocked:v.recovery_block?.disks?.some(x=>x.host===c.node && x.path?.replace(/\/$/,"")===matches[0].path),
        snapshots:split ? layers.snapshots / gib : null, system:split ? layers.system / gib : null,
        pending:split ? layers.merging / gib : null,
        state:v.robustness === "faulted" ? "Offline" : c.rebuilding ? "Rebuilding" : !good ? "Unconfirmed copy" : "",
        files:v.filesystem?.used_gb ?? v.last_filesystem?.used_gb, previous:!v.filesystem});
    }
  }
  for (const d of disks) {
    d.rows.sort((a,b) => (b.amount ?? -1) - (a.amount ?? -1) || a.name.localeCompare(b.name));
    d.total = d.rows.reduce((n,r) => n + (r.amount || 0), 0);
    d.snapshots = d.rows.reduce((n,r) => n + (r.snapshots || 0), 0);
    d.normal = d.rows.reduce((n,r) => n + (r.snapshots === null ? 0 : r.amount - r.snapshots), 0);
    d.unsplit = Math.max(0, d.total - d.normal - d.snapshots);
    d.other = d.known && d.total <= d.used ? d.used - d.total : null;
  }
  disks.sort((a,b) => Number(b.risk)-Number(a.risk) ||
    ((a.known ? a.free/a.capacity : 2)-(b.known ? b.free/b.capacity : 2)) || a.key.localeCompare(b.key));
  const groups = new Map();
  for (const disk of disks) {
    for (const row of disk.rows) {
      const key = row.id || JSON.stringify([row.ns,row.name]);
      if (!groups.has(key)) groups.set(key, {...row, copies:[]});
      groups.get(key).copies.push(row);
    }
  }
  const rows = Array.from(groups.values(), row => {
    for (const key of ["amount","snapshots","scheduled","system","pending","restart"]) {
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
  for (const key of ["capacity","free","used","normal","snapshots","unsplit","other"]) {
    cluster[key] = disks.every(d=>Number.isFinite(d[key])) ? disks.reduce((n,d)=>n+d[key],0) : null;
  }
  return {disks, cluster, missing, duplicates};
}

function storageSize(n) {
  if (!Number.isFinite(n)) return "Unknown";
  if (n > 0 && n < 0.1) return "&lt;0.1 GiB";
  return new Intl.NumberFormat("en-US",{maximumFractionDigits:1}).format(n) + " GiB";
}

function storageMeter(d, compact = false) {
  if (!d.known) return "";
  const values = d.other === null || compact ? [["used",d.used]] :
    [["current",d.normal],["snap",d.snapshots],["combined",d.unsplit],["other",d.other]];
  return `<div class="space-meter${compact ? " mini" : ""}" aria-hidden="true">${values.map(([key,n]) =>
    n ? `<span class="space-${key}" style="width:${n / d.capacity * 100}%"></span>` : "").join("")}
    ${d.floor === null ? "" : `<i style="right:${100*d.floor/d.capacity}%"></i>`}</div>`;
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
  const groups = d.other === null ? [["other","Used",d.used]] : [
    ["current","Current writes",d.normal],["snap","Snapshots",d.snapshots],
    ["combined","Volumes without a split",d.unsplit],["other","Other or unmeasured",d.other]];
  const legend = [...groups,["free","Free",d.free]].filter(([key,,n])=> n>0 || key==="free").map(([key,label,n]) =>
    `<div><span><i class="space-${key}"></i>${label}</span><b>${size(n)}</b></div>`).join("");
  const max = Math.max(1,...d.rows.map(r=>r.amount || 0));
  const lines = d.rows.map(r=>{
    const hints = [r.ns && esc(r.ns),r.copies ? r.copies.length+" "+(r.copies.length===1?"copy":"copies") : "", r.state, Number.isFinite(r.files) ? `${r.previous ? "Last seen" : "Files"} ${size(r.files)}` : "",
      r.snapshots > 0 ? `${size(r.snapshots)} in snapshots` : ""].filter(Boolean);
    const snapshots = r.snapshots || 0;
    const role = r.snapshots === null ? "combined" : "current";
    return `<div class="space-line"><div class="space-pair">
      <button type="button" class="space-link" onclick="openOperation(${jsq("/volumes?find="+encodeURIComponent(r.name))})">${esc(r.name)} →</button>
      <strong>${r.partial?"At least ":""}${size(r.amount)}</strong></div>
      ${r.amount > 0 ? `<div class="space-meter mini" aria-hidden="true"><span class="space-${role}" style="width:${100*(r.amount-snapshots)/max}%"></span><span class="space-snap" style="width:${100*snapshots/max}%"></span></div>` : ""}
      <div class="space-sub">${hints.join(" · ")}</div>
      ${r.copies || snapshots>0 ? `<details data-space-key="${esc(JSON.stringify([d.key,r.id,r.node,r.path]))}"><summary>${r.copies ? "Where space is used" : "Snapshot details"}</summary>
        ${(r.copies || []).map(c=>`<div class="space-pair"><span>${esc(c.node)} · ${esc(c.path || "Storage")}</span><b>${size(c.amount)}</b></div>`).join("")}
        ${snapshots>0 ? `<p>${size(r.amount-snapshots)} written since the newest snapshot.
          ${r.scheduled>0 ? `Scheduled snapshots hold ${size(r.scheduled)}.` : ""}
          ${r.restart>0 ? `Restart preparation snapshots hold ${size(r.restart)}.` : ""}
          ${r.system>0 ? `Longhorn’s internal snapshots hold ${size(r.system)}.` : ""}
          ${r.pending>0 ? `Of the snapshot data, ${size(r.pending)} is marked for removal and may still be in use.` : ""}</p>` : ""}
        </details>` : ""}
      </div>`;
  }).join("");
  return `<section class="card space-panel" id="storageDisk" tabindex="-1">
    <div class="space-pair"><h2>${d.cluster ? "Whole cluster" : esc(d.node)+" · "+esc(d.path || "Storage")}</h2>${d.known ? `<strong>${(100*d.used/d.capacity).toFixed(1)}% used</strong>` : ""}</div>
    ${d.known ? `<div class="space-sub">${size(d.used)} used of ${size(d.capacity)}${d.cluster ? " across all storage disks" : " · "+(d.floor === null ? "Minimum unknown" : size(d.floor)+" minimum free")}</div>
      ${storageMeter(d)}<div class="space-legend">${legend}</div>` : "<p>Disk usage unavailable.</p>"}
    ${explain}
    ${d.known && d.other===null ? UI.callout("info","Usage readings differ","Volume estimates exceed disk usage. Check again after storage operations finish.") : ""}
    <div class="space-pair space-section"><h3>${d.cluster?"Volumes":"Volume copies"}</h3><span>${d.cluster?"Estimated across copies":"Estimated per copy"}</span></div>
    <p class="space-sub space-note">Snapshots can hold live files. Deleting them may free only a fraction of the space shown.</p>
    ${lines || '<p class="space-sub">No volume copies identified on this disk.</p>'}
    ${d.other>0 ? `<div class="space-line"><div class="space-pair"><b>Other or unmeasured</b><strong>${size(d.other)}</strong></div><div class="space-sub">Includes host files, temporary recovery data and copies without a reported size. Check before removing anything.</div></div>` : ""}
    </section>`;
}

function selectStorageDisk(index) {
  const data = STATE.data.diskUsage;
  if (!data || (index!==-1 && !data.disks[index]) || STATE.view!=="space") return;
  STATE.spaceKey = index===-1 ? "cluster" : data.disks[index].key;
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
  const heading = [local ? esc(local) : "This cluster", `${disks.length} storage disk${disks.length===1?"":"s"}`,
    count ? `${count} low on space` : "",Number.isFinite(minimum) ? `${minimum}% minimum free per disk` : ""].filter(Boolean).join(" · ");
  const list = disks.map((d,i)=>`<button type="button" class="space-choice${d.risk?" pressure":""}" aria-pressed="${d===selected}" onclick="selectStorageDisk(${i})">
    <span class="space-pair"><b>${esc(d.node)}</b><strong>${d.known ? storageSize(d.free)+" free" : "Unknown"}</strong></span>
    ${storageMeter(d,true)}
    <span class="space-pair space-sub"><span>${esc(d.path || "Storage")}</span><span>${d.risk?"Low space":d.known?Math.round(100*d.used/d.capacity)+"% used":""}</span></span>
    </button>`).join("");
  const expanded = new Set(Array.from(document.querySelectorAll("#storageDisk details[open]"), el=>el.dataset.spaceKey));
  const options = disks.map((d,i)=>`<option value="${i}" ${d===selected?"selected":""}>${esc(d.node)} · ${esc(d.path || "Storage")}${d.risk?" · Low space":""}</option>`).join("");
  paint(`${UI.pageHeader("Storage overview",heading,UI.button("Volumes","go('storage')",{kind:"sm"}))}
    ${data.recoveryActive ? UI.callout("warn","Storage recovery in progress","New copies and Homestead snapshots may wait while Longhorn retries a failed copy.") : ""}
    ${missing ? UI.callout("warn","Some copies could not be located","Disk totals include their space. The breakdown is incomplete.") : ""}
    ${duplicates ? UI.callout("warn","Duplicate disk readings","Repeated disks were counted once. Check disk assignments before using these estimates.") : ""}
    ${disks.length ? `<div class="space-layout"><select aria-label="Storage location" class="space-mobile" onchange="selectStorageDisk(Number(this.value))"><option value="-1">Whole cluster</option>${options}</select><section class="card space-list">
      <button type="button" class="space-choice space-all" aria-pressed="${selected===cluster}" onclick="selectStorageDisk(-1)"><span class="space-pair"><b>Whole cluster</b><strong>${cluster.known ? storageSize(cluster.free)+" free" : ""}</strong></span></button>
      <h2>Disks</h2>${list}
      <div class="space-sub">The marker shows the minimum free space. Each bar represents one disk available to Longhorn.</div></section>
      ${storageSpacePanel(selected)}</div>` : '<div class="empty">No Longhorn disk readings are available.</div>'}`);
  for (const el of document.querySelectorAll("#storageDisk details")) el.open = expanded.has(el.dataset.spaceKey);
}

async function viewStorageOverview() {
  if (platformLacks("longhorn","Storage overview")) return;
  const token = window.NAV_TOKEN;
  const [storage,volumes] = await Promise.all([api("/api/storage"),api("/api/volumes")]);
  if (token !== window.NAV_TOKEN) return;
  const data = {...storageDiskRows(storage,volumes),minimum:storage.minimum_free_pct,recoveryActive:storage.recovery_active};
  STATE.data.diskUsage = data;
  paintStorageOverview(data);
}

if (typeof module === "object" && module.exports) module.exports = {
  storageDiskRows, storageSize, storageMeter, storageSpacePanel, selectStorageDisk, paintStorageOverview, viewStorageOverview
};
