/* Homestead views: the Volumes page, storage classes and the file editor (Monaco, loaded on first use). Split from views-storage.js (#911); a classic script. */
/* ---------------- volumes ---------------- */
/* What a volume is for, when nothing is using it right now. Detached alone
   said nothing about whether the data is wanted: a stopped container's
   volume keeps its data for the next start; one nothing refers to is the
   kind to think about deleting. */
function volumeUse(x) {
  if (x.state === "attached") return { kind: "in-use" };
  if (x.unclaimed) return { kind: "unclaimed" };
  if (attachedWorkloads(x).length) return { kind: "in-use" };
  // Its claim's users could not be read: not knowing is not "unused".
  if (x.used_by == null) return { kind: x.pvc_name ? "unknown" : "detached" };
  return x.used_by.length ? { kind: "stopped", by: x.used_by } : { kind: "orphaned" };
}

function volumeCopiesTip(x) {
  if (x.copies === null) return "The locations of this volume's copies could not be read from Longhorn";
  const copies = x.copies || [], want = +x.replicas || 0;
  const where = copies.map(c => `${c.node} · ${c.disk}${c.healthy ? (c.detached ? " (stopped because the volume is detached)" : "") : ` (${c.state || "not running"})`}`).join(", ");
  if (!copies.length) return `Requested ${want} ${want === 1 ? "copy" : "copies"}. Longhorn has not listed any locations yet.`;
  const hosts = new Set(copies.map(c => c.node)).size;
  if (copies.length < want) return `${copies.length} of ${want} copies are placed (${where}). The others are waiting for a suitable host or disk, and the health column gives the reason. Each copy needs its own host unless the storage class allows copies on different disks of one host.`;
  if (want === 1) return `One copy, on ${where}. If that disk or host fails, the volume is unavailable until it is back.`;
  if (hosts === 1) return `${want} copies, all on ${copies[0].node} (${copies.map(c => c.disk).join(", ")}). The volume survives a failed disk but not a failed host.`;
  return `${want} copies: ${where}`;
}

function volumeUseCell(x) {
  const use = volumeUse(x);
  if (use.kind === "in-use") return attachedWorkloads(x).length
    ? `<div class="attachlist">${attachedWorkloads(x).map(w => UI.chip(w, "info")).join("")}</div>`
    : '<span class="dim">attached</span>';
  if (use.kind === "stopped") return `<div class="attachlist">${use.by.map(w => UI.chip(`${w.split("/").pop()} · stopped`, "neutral", { tip: `${w} uses this volume and is stopped. The data is kept for when it starts.` })).join("")}</div>`;
  if (use.kind === "orphaned") return UI.chip("orphaned", "warn", { tip: "No app, VM or job uses this volume. Delete it if the data is not needed, or attach it to an app from the app's editor." });
  if (use.kind === "unclaimed") return UI.chip("no claim", "warn", { tip: "The volume was kept after its volume claim was deleted, for example the old copy from a storage class change. No app can use it in this state." });
  if (use.kind === "unknown") return UI.chip("could not check", "neutral", { tip: "Homestead could not read which apps use this volume, so it is not marked as unused. Refresh to check again." });
  return '<span class="dim">detached</span>';
}

/* A replica rebuild or a backup restore in flight, as Longhorn's engine reports
   it: the slowest replica's progress, since that is what the volume waits on. */
const volumeBusy = v => v.restore || v.rebuild || null;

// Not meter(): that colours by how full something is, and a restore at 95%
// is nearly done, not nearly out of room.
const volumeProgressBar = pct => `<div class="meter volprogress" role="progressbar" aria-valuenow="${+pct || 0}" aria-valuemin="0" aria-valuemax="100"><span style="width:${Math.min(100, +pct || 0)}%"></span></div>`;

function volumeHealthCell(x) {
  const restore = x.restore, rebuild = x.rebuild, problem = volumeProblem(x);
  if (restore && !restore.error) return `${UI.chip(`restoring ${restore.pct}%`, "info", { tip: "Longhorn is restoring this volume from a backup. It can be used when the restore finishes." })}
    ${volumeProgressBar(restore.pct)}`;
  if (problem?.headline) return volumeProblemNotice(x, problem);
  if ((x.rebuild_pause || x.rebuild_failure) && problem) return `${UI.chip(problem.chip, problem.tone, { size: "slim" })}${UI.reason(esc(problem.line), { under: true })}`;
  // Rebalancing builds the new copy before the old one goes: nothing is short.
  if (rebuild && !rebuild.error && x.rebalancing) return `${UI.chip(`moving a copy ${rebuild.pct}%`, "ok", { tip: x.health_reason || "A new copy is being built on another host before the old one is removed. All existing copies stay complete." })}
    ${volumeProgressBar(rebuild.pct)}`;
  if (rebuild && !rebuild.error) return `${UI.chip(`rebuilding ${rebuild.pct}%`, "neutral", { tip: "Longhorn is rebuilding a copy from a healthy one. The volume can be read and written during the rebuild." })}
    ${volumeProgressBar(rebuild.pct)}
    <span class="dim xs volume-reason">${rebuild.replicas === 1 ? "1 copy" : `${esc(rebuild.replicas)} copies`} being rebuilt</span>`;
  // A problem is a chip and a sentence saying why; a healthy or detached
  // volume reads in a quiet word (design.md "Resource list").
  if (problem) return `${UI.chip(problem.chip, problem.tone, { size: "slim" })}${UI.reason(esc(problem.line), { under: true })}`;
  if (x.rebalancing && x.state === "attached") return `<span class="vol-state dim">Healthy</span> ${UI.chip("moving a copy", "info", { size: "slim" })}`;
  return `<span class="vol-state dim">${x.state === "attached" ? "Healthy" : "Detached"}</span>`;
}

/* A volume's actions, in groups (#506): Rebuild copy first when a detached
   volume is short of copies. The details sidebar offers them all. */
function volumeActionItems(x) {
  const vol = esc(JSON.stringify(x)), ns = jsq(x.namespace || "lab"), pvc = jsq(x.pvc_name || x.name), title = volumeTitle(x);
  const item = (label, run, iconName, options = {}) => ({ label, run, icon: iconName, ariaLabel: `${label} ${title}`, ...options });
  return [
    !x.rebuild_pause && x.copies_short?.whole && item("Rebuild copy", `volumeRebuild(${jsq(x.name)})`, "refresh", { need: "operator", group: "Use", tip: "Rebuild the missing copies now." }),
    item("Take snapshot", `volumeProtectNow('snapshot',${jsq(x.name)})`, "snapshot", { need: "operator", group: "Use", tip: "Take a snapshot of this volume now." }),
    item("Open snapshots", `lhSnaps(${jsq(x.name)},${pvc})`, "snapshot", { group: "Use", tip: "Take, view or restore snapshots and backups of this volume." }),
    item("Browse files", `fileManager(${ns},${pvc},${x.state === "attached"},${esc(JSON.stringify(x.access_modes || []))})`, "list", { need: "admin", group: "Use", tip: "Browse and edit the files on this volume" }),
    !x.rebuild_pause && x.engine === "v1" && x.rebuild_failure?.count >= 2 && item("Pause rebuild retries…", `volumeRetryControl(${jsq(x.name)},'pause',${jsq(title)})`, "pause", { need: "admin", group: "Change" }),
    x.rebuild_pause && !x.rebuild_pause.invalid && item(x.rebuild_pause.pending ? "Cancel pending pause…" : "Resume rebuild retries…", `volumeRetryControl(${jsq(x.name)},'resume',${jsq(title)})`, "refresh", { need: "admin", group: "Change" }),
    item("Expand volume", `volumeEdit(${vol})`, "edit", { need: "operator", group: "Change", tip: "Resize the volume or change its number of copies." }),
    item("Move copies…", `volumeCopyMove(${vol})`, "move", { need: "operator", group: "Change",
      tip: "Move this volume's copies to disks with different tags, for example NVMe disks. The volume stays in use." }),
    x.engine === "v1" && x.volume_mode !== "Block" && x.access_modes?.includes("ReadWriteMany") && item("Recover volume…", `volumeReclass(${vol},true)`, "shield", { need: "admin", group: "Change", tip: "Copy readable files to independent disks, verify them and review the switch." }),
    x.engine === "v1" && x.state === "detached" && x.replicas === 1 && x.pvc_name && item("Repair offline volume…", `volumeOfflineRepair(${jsq(x.name)},${jsq(title)})`, "shield", { need: "admin", group: "Change",
      tip: "Check space for a second replica or inspect a reported disk read error." }),
    x.pvc_name && x.engine && item("Rename volume…", `volumeRename(${ns},${pvc})`, "edit", {need:"admin",group:"Change",tip:"See which apps and file shares will go offline during the rename."}),
    item("Change storage class…", `volumeReclass(${vol})`, "move", { need: "admin", group: "Change", tip: "Copy this volume to another storage class, keeping its name." }),
    item("Fix ownership…", `volumeChown(${ns},${pvc})`, "shield", { need: "admin", group: "Change", tip: "Give ownership of this volume's files to the user the app runs as." }),
    item("Delete volume…", `volumeDelete(${vol})`, "trash", { need: "admin", danger: true, group: "Remove", tip: "Review what uses this volume and what would be lost before deleting it." }),
  ].filter(Boolean);
}
/* A volume row's actions: a labelled button only when something needs doing -
   Rebuild copy when a copy is missing, Expand volume when it is filling up -
   and the rest in ⋯ under their groups. */
function volumeActions(x) {
  const items = volumeActionItems(x), soon = forecastFor(`volume:${x.name}`);
  const full = soon || x.filesystem?.used_pct >= 90;
  const main = items.find(i => i.label === "Rebuild copy") || (full && items.find(i => i.label === "Expand volume"));
  const label = `More actions for ${volumeTitle(x)}`;
  // The row's button shows its label alone (style.css .btn[data-plain]).
  return main ? actionBar([{ ...main, plain: true }, ...items.filter(i => i !== main)], { shown: 1, label }) : actionBar(items, { shown: 0, label });
}
window.volumeRetryControl = async (volume, action, name = volume) => {
  const jsonBody = body => ({ headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  try {
    const plan = await api("/api/longhorn/retry-plan", {method:"POST", ...jsonBody({volume, action})});
    const pause = action === "pause";
    const title = pause ? "Pause rebuild retries" : plan.pending ? "Cancel pending pause" : "Resume rebuild retries";
    const message = pause ? `Keep ${plan.kept} complete ${plan.kept === 1 ? "copy" : "copies"} for ${name}? ${plan.incomplete.length ? "The current rebuild can finish. If it fails, Homestead checks between retries before pausing. " : ""}Resuming restores the target of ${plan.desired} copies.` :
      plan.pending ? `Cancel the pause request for ${name} and keep the target of ${plan.desired} copies?` :
      `Restore the target of ${plan.desired} copies and let Longhorn rebuild ${name}?`;
    if (!await ask(message, {title: title, ok: title, danger: pause})) return;
    const result = await api("/api/longhorn/retry-control", {method:"POST", ...jsonBody({volume, action, capacity_token: plan.capacity_token})});
    toast(result.detail, "ok"); refresh(true);
  } catch (e) { toast(e.message, "bad"); }
};
window.volumeRebuild = async name => {
  try {
    const r = await api("/api/longhorn/rebuild", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ volume: name }) });
    toast(r.detail, "ok"); refresh(true);
  } catch (e) { toast(e.message, "bad"); }
};

/* When storage fills, from how it has grown (homestead_forecast.py). */
const forecastWhen = days => days < 1 ? "within a day" : `in about ${Math.round(days)} day${Math.round(days) === 1 ? "" : "s"}`;
const forecastDate = day => fmtDayKey(day);
const forecastTone = (days, warn = 14) => days <= 3 ? "bad" : days <= warn ? "warn" : "info";

function forecastFor(key) {
  const f = typeof STATE === "undefined" ? null : STATE.data?.forecast;
  const row = (f?.rows || []).find(r => r.key === key);
  return row && row.days_left !== null && row.days_left <= (f.show_days || 60) ? row : null;
}

function validFileUsage(fs) {
  return fs && Number.isFinite(fs.used_gb) && Number.isFinite(fs.capacity_gb)
    && Number.isFinite(fs.used_pct) && fs.used_pct >= 0 && fs.used_pct <= 100
    && fs.capacity_gb > 0 && fs.used_gb >= 0 && fs.used_gb <= fs.capacity_gb;
}

// These values never drive a live meter, an alert or an expansion suggestion.
function offlineFileUsage(x) {
  if (x.volume_mode === "Block") return { label: "Block device", size: `${x.size_gb} GiB provisioned` };
  if (x.state !== "detached" || x.filesystem || x.unclaimed) return null;
  const fs = x.last_filesystem;
  if (validFileUsage(fs)) {
    const when = fs.sample_at ? fmtAt(fs.sample_at) : fs.sample_day;
    if (when) return { measured: true, label: `Last measured ${when}`, size: `${fs.used_gb} / ${fs.capacity_gb} GiB files` };
  }
  return { label: "No usage recorded yet", size: `${x.size_gb} GiB provisioned` };
}

/* The row's Usage cell: how much of the file system the files use, and a chip
   when the forecast says it fills soon. Its hover card has the sizes. */
function volumeUsageCell(x) {
  const fs = x.filesystem, problem = volumeProblem(x), offline = offlineFileUsage(x);
  const known = validFileUsage(fs);
  return `<div class="volusage-body" data-card="volume-usage|${esc(volumeKey(x))}">${known
    ? `<div class="volusage-line">${meter(fs.used_pct)}<span class="mono">${esc(fs.used_gb)} / ${esc(fs.capacity_gb)} GiB files</span></div>`
    : offline ? `<span class="mono">${esc(offline.size)}</span><span class="dim xs">${esc(offline.label)}</span>`
    : `<span class="dim xs">Filesystem usage unavailable</span>`}${problem?.usage ? `<div class="forecast-tag">${UI.chip(problem.chip, problem.tone, { size: "slim" })}</div>` : ""}</div>`;
}

/* While anything rebuilds or restores, re-read the volumes every 4 s and
   repaint only their Copies and Usage cells, so the percentages move without
   the table jumping. A page poll (#1406): a hidden tab reads nothing (#983: a
   rebuild can last hours) and reads once when shown, a read with no answer is
   given up and tried again, and leaving the page stops it. Every paint of the
   page calls this; one poll follows the visit, whatever the number of paints. */
let volumeProgressPoll = null;
function volumeProgressWatch() {
  const live = volumeProgressPoll && !volumeProgressPoll.stopped && volumeProgressPoll.visit === window.NAV_TOKEN;
  if (!(STATE.data.vols || []).some(v => volumeBusy(v) || v.snapshot_cleanup?.active || v.pending_snapshots)) { volumeProgressPoll?.stop(); volumeProgressPoll = null; return; }
  if (live) return;
  volumeProgressPoll?.stop();
  volumeProgressPoll = UI.poll(async signal => {
    const vols = await api("/api/volumes", { signal, home: true });
    STATE.data.vols = vols;
    for (const x of vols) {
      const row = document.querySelector(`#views tr[data-vol="${CSS.escape(x.name)}"]`);
      if (!row) continue;
      const usage = row.querySelector("td.volusage"), copies = row.querySelector("td.volcopies");
      if (usage) usage.innerHTML = volumeUsageCell(x);
      if (copies) {
        const restore = document.activeElement && copies.contains(document.activeElement)
          && [".vol-snaps", ".copydots", ".vol-open"].find(s => document.activeElement.matches(s));
        copies.innerHTML = volumeCopiesCell(x);
        if (restore) copies.querySelector(restore)?.focus({ preventScroll: true });
      }
      // Rebuild copy comes and goes with the copies; an open ⋯ is left alone.
      const actions = row.querySelector("td.volactions");
      if (actions && !actions.querySelector("details[open]")) actions.innerHTML = volumeActions(x);
    }
    volumeProgressWatch();
  }, 4000, { later: true, page: true });
  volumeProgressPoll.visit = window.NAV_TOKEN;
}

/* Claims on classes that are not Longhorn - k3s's local-path, NFS - which
   Longhorn's list above leaves out, and why one is stuck. */
/* Windows refuses guest shares by default, from its side: since Windows 10
   it blocks insecure guest logons, and Windows 11 24H2 requires signing,
   which a guest session cannot do. Nothing on the server changes that; the
   PC's own settings do. */
function shareGuestWindowsNote() {
  return `<div class="note small"><b>Windows refuses guest shares until two of its settings are changed.</b>
    Run this in PowerShell as administrator on each PC:
    ${(cmd => window.guideCopy ? guideCopy(cmd) : `<pre class="mono small wrap-pre">${esc(cmd)}</pre>`)("Set-SmbClientConfiguration -EnableInsecureGuestLogons $true -RequireSecuritySignature $false -Force")}
    <span class="dim xs">The first setting allows shares without a sign-in, which Windows 10 and later turn off. The second
    stops Windows 11 24H2 requiring signed sessions, which a guest cannot sign. Both apply to every server the PC connects
    to. A share with a user name and password needs neither.</span></div>`;
}

function otherVolumesHtml(rows) {
  if (!(rows || []).length) return "";
  const stuck = rows.filter(r => r.phase !== "Bound");
  return `<div class="between" style="margin-top:22px"><div class="sec">Other volumes <span class="dim">${rows.length}</span>
      ${tip("Volumes on storage classes other than Longhorn, such as k3s's local-path. Homestead does not manage copies, snapshots or backups for them. Their data is stored wherever that storage class keeps it.")}</div></div>
    ${stuck.length ? `${UI.callout("warn", { html: `${stuck.length} volume${stuck.length === 1 ? " was" : "s were"} not created.` }, `This usually means a shared volume was requested from a storage class that serves only one host, such as local-path. Delete it and create it again on a storage class that supports sharing, or as a single-host volume.`, { className: "small", attrs: 'style="margin-bottom:10px"' })}` : ""}
    <div class="card flat pad0"><div class="tblwrap"><table class="tbl stack dense"><thead><tr><th>Volume</th><th>Class</th><th>Size</th><th>Mode</th><th>State</th><th></th></tr></thead><tbody>
    ${rows.map(r => `<tr><td><b>${esc(r.name)}</b><div class="dim xs">${esc(r.namespace)}</div></td>
      <td data-label="Class" class="mono">${esc(r.storage_class)}</td><td data-label="Size" class="mono">${esc(r.size || "—")}</td>
      <td data-label="Mode">${UI.chip(r.access_modes.map(m => m === "ReadWriteMany" ? "RWX" : m === "ReadWriteOnce" ? "RWO" : m).join(", ") || "?", "neutral")}</td>
      <td data-label="State">${UI.chip(r.phase === "Bound" ? "in use" : r.phase || "unknown", r.phase === "Bound" ? "ok" : "bad")}
        ${r.reason ? `<div class="dim xs" style="margin-top:4px">${esc(r.reason)}</div>` : ""}</td>
      <td data-actions>${actionBar([{ label: "Delete", icon: "trash", run: `volumeDelete(${esc(JSON.stringify({ name: r.volume || "", pvc_name: r.name, namespace: r.namespace }))})`,
        need: "admin", danger: true, tip: "Review what uses this volume and what would be lost before deleting it." }], { shown: 0, label: `Actions for ${r.name}` })}</td></tr>`).join("")}</tbody></table></div></div>`;
}

/* The page is drawn as its reads return, not once all of them have (#705).
   Every read starts at once; the page is drawn when the volumes answer, and
   each other part - the totals, the forecast, old copies, other volumes - fills
   in when its own read does. Until then it says it is being read. A refresh
   keeps each part's last answer on screen until the new one arrives; another
   visit to the page starts afresh. Parts that answer together are drawn in one
   paint, and a load overtaken by a newer one draws nothing. */
let storageLoad = { id: 0, token: null, parts: {}, missed: {} };
const partReading = what => `<div class="empty small"><span class="spin2"></span> Reading ${what}…</div>`;

function filterStorageRows() {
  if (storageLoad.token === window.NAV_TOKEN && storageLoad.volumes)
    storagePaint(storageLoad.volumes, storageLoad.parts, Object.values(storageLoad.missed));
}

async function viewStorage() {
  if (STATE.view === "space") return viewStorageOverview();
  if (platformLacks("longhorn", "Volumes")) return;
  const token = window.NAV_TOKEN;
  // Same visit: last answers stay until replaced. Another visit: nothing kept.
  const same = storageLoad.token === token;
  const load = storageLoad = { id: storageLoad.id + 1, token, volumes: same && storageLoad.volumes,
    parts: { ...(same ? storageLoad.parts : {}) }, missed: { ...(same ? storageLoad.missed : {}) } };
  const current = () => storageLoad === load;
  // A part of the page that could not be read is named above the page, not
  // silently left out (#620): no old copies listed is not no old copies. A
  // failure is kept like an answer, so it is still named while it is read again.
  let volumes = null, queued = null, broken = null;
  const draw = () => {
    if (queued || !current() || !volumes) return;
    queued = new Promise(resolve => setTimeout(() => {
      queued = null;
      try { if (current()) storagePaint(volumes, load.parts, Object.values(load.missed)); }
      catch (e) { broken = broken || e; }
      resolve();
    }, 0));
  };
  // A paint that throws fails the load, as before, rather than leaving it unsettled.
  const drawn = async () => { while (queued) await queued; if (broken) throw broken; };
  // The path comes first and is written out, so the API contract test reads it.
  const part = (path, key, label, fallback) => api(path, { home: true })
    .then(answer => { delete load.missed[key]; return answer; },
      e => { load.missed[key] = `${label}: ${e.message}`; return fallback; })
    .then(answer => { load.parts[key] = answer; draw(); });
  // Only what the page draws. The storage classes, the V2 engine and Longhorn's
  // capacity are read by the dialogs that use them, when they open (#1211).
  const parts = [part("/api/storage", "st", "totals", null),
    part("/api/storage/forecast", "forecast", "the forecast", null), part("/api/volumes/old-copies", "oldCopies", "old copies", []),
    part("/api/volumes/other", "others", "other volumes", [])];
  volumes = await api("/api/volumes", { home: true });
  if (!current()) return;
  load.volumes = volumes;
  draw();
  await drawn();
  // Settled when the whole page is drawn, as before, for whoever waits on it.
  await Promise.all(parts);
  await drawn();
}

function storagePaint(v, parts, missed) {
  const has = key => key in parts;
  const { st, forecast } = parts;
  const allOldCopies = parts.oldCopies || [], allOthers = parts.others || [];
  if (has("forecast")) STATE.data.forecast = forecast;
  if (has("st")) STATE.data.storageTotals = st;
  STATE.data.vols = v;
  const q = STATE.q.toLowerCase();
  // A search narrows every list on the page, not only Longhorn's.
  const matches = (...fields) => !q || fields.some(f => String(f || "").toLowerCase().includes(q));
  const oldCopies = allOldCopies.filter(o => matches(o.was, o.pv));
  const others = allOthers.filter(r => matches(r.name, r.namespace));
  const spare = v.filter(x => ["orphaned", "unclaimed"].includes(volumeUse(x).kind));
  const needs = v.filter(x => volumeProblem(x));
  // Only the unused, or only those needing attention: each a filter the summary or ⋯ turns on.
  const only = STATE.volNeeds && needs.length ? needs : STATE.volSpare && spare.length ? spare : null;
  const found = v.filter(x => !q || x.name.includes(q) || (x.node || "").includes(q) ||
    (x.pvc_name || "").includes(q) || (x.attached_to || "").toLowerCase().includes(q));
  const rows = found.filter(x => !only || only.includes(x));
  const showing = only ? `${SUM_DOT}${UI.summaryPart({ text: `Showing the ${only.length} ${only === needs ? "that need attention" : "not used by any app"}.`, note: true })} `
    + UI.summaryPart({ text: "Show all volumes", run: "STATE.volSpare=false;volumeNeedsOnly(false)" }) : "";
  paint(`${UI.pageHeader(`Volumes`, `${volumeSummary(found, has("st") ? st : null, { q, reading: !has("st") })}${showing}`, `${moreMenu([spare.length ? { label: STATE.volSpare ? "Show all volumes" : `Show the ${spare.length} unused`, icon: "list", run: "STATE.volNeeds=false;STATE.volSpare=!STATE.volSpare;viewStorage()",
          tip: "Volumes that no app, VM or job uses, and volumes kept after their claim was deleted. These are the ones to review when freeing space." } : null,
        { label: "Storage overview", icon: "layers", run: "go('space')", tip: "Space used by volumes, copies and snapshots across this cluster." },
        { label: "Rebalance copies…", icon: "layers", run: "volumeRebalance()", need: "operator", tip: "Move volume copies so that hosts hold similar amounts. Nothing restarts." },
        { label: "Disks", icon: "disk", run: "lhDisks()", need: "admin", tip: "Every disk on every host, the space Longhorn may allocate on each, and disks to add." },
        { label: "Storage classes", icon: "disk", run: "settingsTab('hardware',true,'storageClassesCard');go('settings')", tip: "The storage classes new volumes are created from, in Settings › Hardware and storage." }])}
      <button class="btn pri" data-need="operator" onclick="volumeCreate()">＋ Create volume</button>`)}
  ${UI.notices(missed.map(text => ["warn", text]), "Parts of this page could not be read")}
  <div class="card flat pad0"><div class="tblwrap voltable"><table data-sort="volumes" class="tbl dense"><thead><tr>
   <th>Volume</th><th>Attached to</th><th>Copies</th><th>Usage</th><th>Last used</th><th data-nosort>Actions</th>
   </tr></thead><tbody>${rows.map(x => { const problem = volumeProblem(x), key = esc(volumeKey(x)); return `<tr data-vol="${esc(x.name)}" class="volrow${problem ? ` vol-problem ${problem.tone}` : ""}"${clusterAttr(x)}>
     <td class="volname" data-sort="${esc(volumeTitle(x))}"><div class="volname-content"><button type="button" class="vol-open" data-card="volume|${key}" title="${esc(volumeTitle(x))}" aria-label="Open details for ${esc(volumeTitle(x))}"
       onclick="openDetails('volume',${jsq(volumeKey(x))})"><b>${esc(x.pvc_name || x.name.slice(0, 18))}</b></button> ${clusterTag(x)}
       <span class="dim xs mono">${esc(x.namespace || "")}${x.node ? ` · ${esc(x.node.replace(/^harvester-/, ""))}` : ""}</span></div></td>
     <td data-label="Attached to" class="volattach">${volumeUseCell(x)}${x.pod_status ? `<span class="dim xs vol-pod-status">${esc(x.pod_status)}</span>` : ""}</td>
     <td data-label="Copies" class="volcopies" data-sort="${problem && !problem.usage ? (problem.tone === "bad" ? 0 : 1) : 2}">${volumeCopiesCell(x)}</td>
     <td data-label="Usage" class="volusage" data-sort="${esc(x.filesystem?.used_pct ?? "")}">${volumeUsageCell(x)}</td>
     <td data-label="Last used" class="vollast small dim${x.state === "attached" ? " in-use" : ""}" data-sort="${x.state === "attached" ? 0 : esc(x.last_used_secs ?? "")}">${x.state === "attached" ? UI.chip("in use", "neutral", { size: "slim" }) : esc(fmtAgo(x.last_used_secs))}</td>
     <td class="volactions" data-actions>${volumeActions(x)}</td>
      </tr>`; }).join("") || `<tr><td colspan=6 class="empty">No volumes to show.</td></tr>`}
   </tbody></table></div></div>
  ${oldCopies.length ? `<div class="sec" id="volOldCopies">Old copies ${tip("The original of a volume that was moved to another storage class, kept in case the new copy has a problem. Remove each one once its app works with the new copy.")}</div>
    <div class="card flat pad0"><div class="tblwrap"><table class="tbl stack dense"><thead><tr><th>Was</th><th>Class</th><th>Size</th><th></th></tr></thead><tbody>
    ${oldCopies.map(o => `<tr><td><b>${esc(o.was)}</b><div class="dim xs mono">${esc(o.pv)}</div></td><td>${esc(o.storage_class)}</td><td class="mono">${esc(o.size)}</td>
      <td data-actions>${actionBar([...(o.volume ? [{label:"Review offline repair",run:`volumeOfflineRepair(${jsq(o.volume)},${jsq(o.was)},${jsq(o.pv)})`,need:"admin"}] : []), { label: "Remove old copy", run: `reclassRemoveOld(${jsq(o.pv)})`, need: "admin", danger: true }])}</td></tr>`).join("")}</tbody></table></div></div>` : ""}
  ${otherVolumesHtml(others)}`);
  volumeProgressWatch();
}
window.volumeCreate = async () => {
  const [nss, classes] = await Promise.all([api("/api/namespaces"),
    api("/api/storageclasses?facts=1").catch(e => ({ unread: e.message }))]);
  // No class list is not "pick none": the server would choose one (#620).
  if (classes.unread) {
    modal("Create volume", UI.callout("bad", "Could not read the storage classes", esc(classes.unread)) + UI.actions(UI.cancel("Close")));
    return;
  }
  const scs = classes.names || [];
  window.__volumeClasses = classes;
  modal("Create volume", `<div class="f2"><div class="f"><label>Name</label><input id="vc_name" placeholder="frigate-media"></div>
    <div class="f"><label>Namespace</label><select id="vc_ns">${nss.map(n => `<option ${n === "lab" ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></div></div>
    <div class="f2"><div class="f"><label>Size (GiB)</label><input id="vc_size" type="number" min="1" value="10"></div>
    <div class="f"><label>Access mode ${tip("One host at a time (ReadWriteOnce) suits most apps. Shared (ReadWriteMany) lets apps on several hosts use the volume at once, through Longhorn's shared volumes.")}</label><select id="vc_mode"><option value="ReadWriteOnce">One host at a time (RWO)</option><option value="ReadWriteMany">Shared by several hosts (RWX)</option></select></div></div>
    <div class="f"><label>Storage class</label><select id="vc_sc" onchange="volumeClassFacts()">${storageClassOptions(scs, defaultStorageClass(scs, "", classes.facts), classes.facts)}</select>
      <div class="vclass-badges" id="vc_badges"></div></div>
    <div class="note" id="vc_mode_note" hidden></div>
    ${UI.actions(`<button class="btn pri" onclick="volumeCreateNow()">Create volume</button><button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>`)}`);
  $("#vc_mode").addEventListener("change", volumeClassFacts);
  volumeClassFacts();
};
window.volumeCreateNow = () => inFlight("volume-create", async () => {
  const body = { name: $("#vc_name").value.trim(), namespace: $("#vc_ns").value, size_gb: +$("#vc_size").value,
    access_mode: $("#vc_mode").value, storage_class: $("#vc_sc").value };
  try { await api("/api/volumes/create", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    toast(`${body.name} created`, "ok"); closeModal(); resetPaint(); viewStorage(); } catch (e) { toast(e.message, "bad"); }
});
window.volumeEdit = async (x, fromRoute = false) => {
  if (!fromRoute && window.setModalRoute) setModalRoute({ panel: "edit", ns: x.namespace || "lab", volume: x.pvc_name || x.name }, x.pvc_name || x.name);
  const namespace = x.namespace || "lab", name = x.pvc_name || x.name;
  modal("Edit · " + name, '<div id="ve_loading" class="empty"><span class="spin2"></span> Checking whether the volume can be resized…</div>');
  const loading = $("#ve_loading");
  let options;
  try {
    options = await api(`/api/volumes/edit-options?ns=${encodeURIComponent(namespace)}&name=${encodeURIComponent(name)}`);
  } catch (e) {
    if ($("#ve_loading") === loading && !$("#modal").classList.contains("hidden"))
      modal("Edit · " + name, `<div class="note">The volume could not be checked. ${esc(e.message)}</div><button class="btn" onclick="closeModal()">Close</button>`);
    return;
  }
  if ($("#ve_loading") !== loading || $("#modal").classList.contains("hidden")) return;
  const size = options.requested_gb || Math.ceil(x.size_gb);
  modal("Edit · " + name, `
  <div class="f2"><div class="f"><label>Size (GiB) ${tip("A volume can be made larger but not smaller.")}</label><input id="ve_size" type="number" min="${esc(size)}" value="${esc(size)}" ${options.can_expand ? "" : "disabled"}></div>
  <div class="f"><label>Copies ${tip("How many copies of the volume Longhorn keeps, each on its own host. Longhorn calls them replicas.")}</label><input id="ve_reps" type="number" min="1" max="5" value="${esc(x.replicas)}"></div></div>
  ${options.can_expand ? "" : `<div class="note"><b>Size cannot be changed.</b> ${esc(options.reason)}<br>The number of copies can still be changed.
    ${options.repair_class ? `<div class="row" style="margin-top:10px"><button class="btn sm" data-need="admin" onclick="volumeClassRepairReview(${jsq(namespace)},${jsq(name)},${jsq(options.storage_class)})">Repair resize support…</button></div>` : ""}</div>`}
  <div class="note"><b>${esc((x.access_modes || []).join(", ") || "Access mode unknown")}</b> · ${esc(options.storage_class || "No StorageClass")}<br>
  The access mode and storage class cannot be changed after a volume is created. To change between one host and shared, create a new volume and move the data to it.</div>
  ${UI.actions(`<button class="btn pri" onclick="volumeEditNow(${jsq(x.namespace || "lab")},${jsq(x.pvc_name || x.name)})">Save</button><button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>`)}`);
};
window.volumeEditNow = async (namespace, name) => {
  const body = { namespace, name, replicas: +$("#ve_reps").value };
  if (!$("#ve_size").disabled) body.size_gb = +$("#ve_size").value;
  try { const r = await api("/api/volumes/edit", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    toast(r.detail || `${name} updated`, "ok"); closeModal(); resetPaint(); viewStorage(); } catch (e) { toast(e.message, "bad"); }
};

window.volumeClassRepairReview = (namespace, name, storageClass) => {
  modal("Repair resize support", `<div class="note">Homestead recreates the storage class <b>${esc(storageClass)}</b> from this volume's Longhorn settings, with resizing allowed.
    This affects every volume that uses the class. Volume sizes and data do not change, and no backup is restored.</div>
    ${UI.actions(`<button class="btn pri" data-need="admin" onclick="volumeClassRepairNow(${jsq(namespace)},${jsq(name)},${jsq(storageClass)},this)">Repair resize support</button><button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>`)}`);
};
window.volumeClassRepairNow = async (namespace, name, storageClass, button) => {
  button.disabled = true;
  try {
    const r = await api("/api/volumes/repair-class", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ namespace, name, confirm: storageClass }) });
    toast(r.detail, "ok"); closeModal(); resetPaint(); viewStorage();
  } catch (e) { toast(e.message, "bad"); button.disabled = false; }
};

function volumeDeleteConfirmationValid(name, value) {
  return String(value || "").trim() === String(name || "");
}
window.volumeDeleteConfirmationValid = volumeDeleteConfirmationValid;

/* A Released volume whose claim name is in use again (#932), beside the
   volume that claim uses now: another PV, another UID, another Longhorn
   volume. The delete is of the left column only. */
function releasedBesideCurrent(p) {
  const pv = p.pv || {}, now = p.current || {}, mono = v => `<span class="mono">${esc(v || "—")}</span>`;
  const users = (now.consumers || []).map(c => `${esc(c.kind)} · ${esc(c.name)}`).join("<br>") || '<span class="dim">nothing</span>';
  return UI.section(`${esc(p.namespace)}/${esc(p.name)} is in use again`, UI.table(
    [{ label: "" }, { label: "Released" }, { label: "In use now" }], [
      ["Persistent volume", mono(pv.name), mono(now.pv)],
      ["UID", mono(pv.uid), mono(now.pv_uid)],
      ["Phase", esc(pv.phase || "?"), esc(now.phase || "?")],
      ["Claim UID", mono(pv.claim_uid), mono(now.claim_uid)],
      ["Longhorn volume", mono(pv.longhorn), mono(now.longhorn)],
      ["Used by", p.longhorn?.state === "detached" && !p.longhorn?.attached_node ? '<span class="dim">Nothing (detached)</span>' : `Longhorn: ${esc(p.longhorn?.state || "unknown")}`, users],
    ]) + UI.more("How the deletion is limited", "<p>Only the released volume is deleted. Homestead identifies it by its name, UID and version. The volume the claim uses now is not deleted or changed.</p>"));
}

let volumeDeleteTarget = null, volumeDeleteRequest = 0;
window.volumeDeleteRefresh = () => volumeDeleteTarget && volumeDelete(volumeDeleteTarget);
window.volumeDelete = async x => {
  const request = ++volumeDeleteRequest;
  volumeDeleteTarget = {name: x.name, pvc_name: x.pvc_name, namespace: x.namespace, ...(x.pv ? {pv: x.pv} : {})};
  window.__volumeDeletePlan = null;
  const namespace = x.namespace || "lab", name = x.pvc_name || x.name;
  // A claim the page knows no volume for is asked for as one without (#1905):
  // the server refuses when it has one, as it is then not what the page showed.
  // A Released volume is asked for by its PV (#932): its claim name may be
  // another volume's now, and only the server can say which is which.
  modal(x.pv ? "Delete released volume · " + x.pv : "Delete volume · " + name,
    '<div id="volumeDeleteReview" class="empty"><span class="spin2"></span> Checking what uses the volume, its snapshots and backups…</div>', true);
  const waiting = $("#volumeDeleteReview");
  let p;
  try {
    p = await api(`/api/volumes/delete-plan?ns=${encodeURIComponent(namespace)}&name=${encodeURIComponent(name)}&volume=${encodeURIComponent(x.name || "")}${x.pv ? `&pv=${encodeURIComponent(x.pv)}` : x.name ? "" : "&unbound=1"}`);
  } catch (e) {
    if (request !== volumeDeleteRequest || $("#volumeDeleteReview") !== waiting) return;
    return void ($("#mbody").innerHTML = UI.callout("bad", "Impact check failed.", esc(e.message)) +
      UI.actions(UI.cancel("Close") + UI.button("Refresh review", "volumeDeleteRefresh()")));
  }
  if (request !== volumeDeleteRequest || $("#volumeDeleteReview") !== waiting) return;
  window.__volumeDeletePlan = p;
  const stale = new Set((p.stale_consumers || []).map(c => `${c.kind}/${c.name}`));
  const lh = p.longhorn || {}, pv = p.pv || {};
  const blocked = p.blocked;
  const permanentBlocked = !p.actions?.delete_data?.enabled;
  const detached = !!p.actions?.detach?.complete;
  const jobs = p.removable_jobs || [];
  const verifyPending = !detached && p.inventory_complete === false && lh.state === "detached" &&
    !lh.attached_node && !(p.consumers || []).length;
  const incomplete = (p.warnings || []).length
    ? `<p><b>Some checks could not be completed</b></p><ul class="ui-list">${p.warnings.map(w => `<li>${esc(w)}</li>`).join("")}</ul>` : "";
  const consumers = (p.consumers || []).map(c => [
    `${esc(c.kind)} · ${esc(c.name)}${stale.has(`${c.kind}/${c.name}`) ? ` ${UI.chip("finished")}` : c.active ? ` ${UI.chip("active", "bad")}` : ""}<span class="sub">${esc(c.namespace)} · ${esc(c.detail || (c.active ? "active" : "inactive"))}</span>`,
    `<span class="mono small">${(c.mounts || []).map(m => `${esc(m.container)}:${esc(m.path || m.container_kind)}${m.read_only ? " · read-only" : ""}`).join("<br>") || "named in its settings"}</span>`]);
  const count = (value, one, many) => `${esc(value)} ${value === 1 ? one : many}`;
  $("#mbody").innerHTML = [
    blocked
      ? UI.notices([...(p.blocking_reasons || []).map(r => ["bad", r]), ...(p.warnings || []).map(w => ["warn", w])],
          "Cannot delete this volume", {blocked:true}) || UI.callout("bad", "Cannot delete this volume", "Refresh the review to check again.")
      : incomplete ? UI.callout("warn", "Review incomplete checks before deleting", incomplete)
      : UI.callout("ok", "Checks passed.", p.released ? `This is not the volume ${esc(p.name)} uses now; that one is not changed.`
        : p.orphan ? "The volume's claim was already deleted. Deleting this volume removes its data permanently."
        : "No app or VM uses this volume. Choose what happens to its data."),
    p.released ? releasedBesideCurrent(p) : "",
    UI.facts([
      ["Disk space used", `${esc(lh.actual_gb ?? "?")} GiB`],
      ["Copies", esc(lh.replicas ?? "?")],
      ["Snapshots", esc(p.snapshots?.count ?? "?")],
      ["Backups", backupsKept(p.backups)],
    ]),
    UI.section(blocked ? "Volume usage" : "1. Detach", UI.checklist([
      { state: detached ? "ok" : verifyPending ? "warn" : "bad",
        title: detached ? "Already detached." : verifyPending ? "Longhorn reports the volume as detached, but some checks are incomplete." : "Stop the apps that use it first.",
        detailHtml: verifyPending ? "Refresh the review to run the remaining checks before deleting." :
          `${detached ? "" : "After removing the volume from app settings, refresh this review."}${(p.stale_consumers || []).length ? " Finished jobs do not keep the volume in use." : ""}` },
      jobs.length && { state: "ok", title: `Finished ${jobs.length === 1 ? "job" : "jobs"} will be removed first`,
        detailHtml: `<span class="mono">${jobs.map(esc).join(", ")}</span> has finished. It is usually an import's copy job, and would otherwise stop the volume from being deleted.` },
    ]) + (consumers.length ? UI.table([{ label: "Used by" }, { label: "Mounted at" }], consumers)
      : `<div class="ui-empty">${p.inventory_complete === false ? "No app or VM that uses this volume was found, but some information could not be read." : "No app, job or VM uses this volume."}</div>`)),
    blocked ? "" : UI.section("2. Choose what happens to the data", `<div class="volume-delete-grid">
      <label class="volume-delete-option ${blocked || p.orphan ? "disabled" : ""}"><input type="radio" name="vd_action" value="delete_claim" onchange="volumeDeleteGate()" ${blocked || p.orphan ? "disabled" : ""}>
        <span><b>Remove the volume, keep its data</b><small>Homestead removes the volume claim and keeps the data. Recovering or deleting the data later is done in Kubernetes or Longhorn.</small></span></label>
      <label class="volume-delete-option danger ${permanentBlocked ? "disabled" : ""}"><input type="radio" name="vd_action" value="delete_data" onchange="volumeDeleteGate()" ${permanentBlocked ? "disabled" : ""}>
        <span><b>Permanently delete data</b><small>${p.orphan ? "Longhorn deletes the remaining data." : "The volume and all its copies are deleted."} ${count(p.snapshots?.count || 0, "snapshot is", "snapshots are")} deleted. ${backupsAfterDelete(p.backups)}</small></span></label>
    </div>`),
    UI.more("Kubernetes objects", UI.facts([
      ["Claim", `<span class="mono">${esc(p.namespace)}/${esc(p.name)}</span> · ${esc(p.phase)} · ${esc(p.requested_storage || "size unknown")}`],
      ["Persistent volume", `<span class="mono">${esc(pv.name || "not bound")}</span> · reclaim policy ${esc(pv.reclaim_policy || "unknown")}`],
      ["Longhorn volume", `<span class="mono">${esc(lh.name || "not found")}</span> · ${esc(lh.state || "unknown")}${lh.attached_node ? ` on ${esc(lh.attached_node)}` : ""}`],
    ])),
    blocked ? "" : UI.section("3. Confirm", UI.typedConfirm({ id: "vd_confirm", expect: p.confirm || name, oninput: "volumeDeleteGate()" })),
    blocked ? UI.actions(UI.cancel("Close") + UI.button("Refresh review", "volumeDeleteRefresh()", {kind:"pri"}))
    : UI.actions(UI.cancel() + (p.inventory_complete === false ? UI.button("Refresh review", "volumeDeleteRefresh()") : "") +
      UI.button("Delete selected", `volumeDeleteNow(${jsArg(namespace)},${jsArg(name)},${jsArg(p.uid)})`,
      { kind: "danger", id: "vd_go", disabled: true, attrs: 'data-need="admin"' })),
  ].join("");
};

/* A deletion keeps only the backups that can be restored: a failed or
   unfinished one is no copy of the data, so it is counted apart. */
function backupsKept(b) {
  if (!b || b.unread) return "?";
  const other = (b.count || 0) - (b.restorable || 0);
  return `${esc(b.restorable ?? 0)} restorable${other ? ` · ${esc(other)} failed or unfinished` : ""}`;
}
function backupsAfterDelete(b = {}) {
  // Unknown is not none: an unread list never reads as "no backup is kept".
  if (b.unread) return "The backup list could not be read. Refresh the review.";
  const kept = b.restorable
    ? `${esc(b.restorable)} restorable ${b.restorable === 1 ? "backup is" : "backups are"} kept${b.newest_restorable ? `, newest ${esc(fmtDay(b.newest_restorable))}` : ""}.`
    : "No restorable backup is kept. The data cannot be recovered afterwards.";
  return kept + (b.running ? " A backup of this volume is still running. Deleting the volume stops it." : "");
}

window.volumeDeleteGate = () => {
  const p = window.__volumeDeletePlan;
  const action = document.querySelector('input[name="vd_action"]:checked')?.value || "";
  const input = $("#vd_confirm"), button = $("#vd_go");
  if (!p || !input || !button) return;
  const allowed = action && !p.blocked && p.actions?.[action]?.enabled;
  button.disabled = !allowed || !volumeDeleteConfirmationValid(p.confirm || p.name, input.value);
  button.textContent = action === "delete_claim" ? "Remove volume, keep data" : action === "delete_data" ? "Permanently delete data" : "Delete selected";
};

window.volumeDeleteNow = async (namespace, name, uid) => {
  if (window.__volumeDeletePlan?.blocked || !$("#vd_confirm")) return;
  const action = document.querySelector('input[name="vd_action"]:checked')?.value || "";
  const confirmation = $("#vd_confirm").value.trim(), plan = window.__volumeDeletePlan;
  if (!volumeDeleteConfirmationValid(plan?.confirm || name, confirmation)) return;
  if (!action) return toast("Choose whether to keep or permanently delete the data", "bad");
  const button = $("#vd_go"); button.disabled = true; button.textContent = "Requesting deletion…";
  try {
    const result = await api("/api/volumes/delete", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ namespace, name, uid, action, confirmation,
        volume: plan?.longhorn?.name || "", pv_uid: plan?.pv?.uid || "", pv: volumeDeleteTarget?.pv || "" }) });
    toast(result.message || `${name} deletion started`, "ok"); closeModal();
    if (window.noteOperation) noteOperation(result.operation);
    // From an app's old-volume row (#932), stay on the Containers page.
    resetPaint(); if (typeof STATE !== "undefined" && STATE.view === "workloads" && window.viewWorkloads) viewWorkloads(); else viewStorage();
  } catch (e) {
    button.disabled = false; volumeDeleteGate(); toast(e.message, "bad");
  }
};

/* Longhorn's V2 engine in one line: whether it is on, and how many nodes can
   hold its volumes. Shown once it is on or something already uses it. */
function v2Summary(v2, rows) {
  // Unread is not "off" (#620); it matters only where a class uses V2.
  if (v2?.unread) return rows.some(row => row.engine === "v2")
    ? `<div class="dim xs v2line">${UI.chip("Longhorn V2", "warn")} Could not read whether it is on: ${esc(v2.unread)}
      ${STATE.data.v2 && !STATE.data.v2.unread ? '<a onclick="v2Details()" style="cursor:pointer;text-decoration:underline">last reading</a>' : ""}</div>` : "";
  if (!v2 || (!v2.enabled && !rows.some(row => row.engine === "v2"))) return "";
  const text = !v2.enabled ? "is off, but a storage class uses it. Its volumes cannot start"
    : v2.ready_nodes ? `${v2.ready_nodes} of ${v2.total_nodes} host${v2.total_nodes === 1 ? "" : "s"} ready for its volumes`
    : "on, but no host has a V2 disk and hugepages yet";
  return `<div class="dim xs v2line">${UI.chip("Longhorn V2", v2.enabled && v2.ready_nodes ? "info" : "warn")} ${esc(text)}
    <a onclick="v2Details()" style="cursor:pointer;text-decoration:underline">details</a></div>`;
}
/* Longhorn's V2 engine as a checklist: what the cluster needs, then what
   each host needs, each ticked, crossed or unknown - with how to do it, for
   this distribution, under its tooltip. */
const V2_HOW = {
  longhorn: h => h ? "Harvester includes its own Longhorn and upgrades it together with Harvester. Upgrade Harvester under System → Cluster."
    : "V2 is supported from Longhorn 1.8. Earlier versions include it only as an experiment. Upgrade Longhorn under System → Cluster → Platform versions, one minor version at a time.",
  engine: h => h ? "Settings → Hardware and storage → V2 data engine switches Harvester's own longhorn-v2-data-engine-enabled setting. Harvester then reserves 2 GiB of hugepages and loads the kernel modules on every host. Each host restarts to apply them."
    : "Settings → Hardware and storage → V2 data engine. Turn it on after the hosts have hugepages and the kernel modules, because Longhorn's V2 engine cannot start without them.",
  cpu: () => "An x86 CPU with SSE4.2 (most made since about 2008) or an arm64 CPU. No action is needed unless this is marked as missing, in which case V2 cannot run on that host.",
  modules: h => h ? "Harvester loads vfio_pci, uio_pci_generic and nvme_tcp when its V2 setting is on."
    : "On the host, run: sudo modprobe vfio_pci uio_pci_generic nvme_tcp. To keep them after a reboot, run: printf 'vfio_pci\\nuio_pci_generic\\nnvme_tcp\\n' | sudo tee /etc/modules-load.d/longhorn-v2.conf",
  hugepages: (h, d) => h ? "Harvester reserves them when its V2 setting is on. The host restarts to apply them."
    : `On the host, run: echo 'vm.nr_hugepages=1024' | sudo tee /etc/sysctl.d/90-longhorn-v2.conf && sudo sysctl --system. Then restart ${d === "rke2" ? "rke2-server (or rke2-agent)" : "k3s (sudo systemctl restart k3s, or k3s-agent)"} so that Kubernetes counts them. 1024 pages of 2 MiB use 2 GiB of the host's memory.`,
  disk: h => h ? "Hosts → Edit Config → Storage → Add Disk, provisioner Longhorn V2, on a disk with no data that is needed. Homestead's Hosts → the host → Disks also does this."
    : "Hosts → the host → Disks → an unused disk → Give to Longhorn → V2. V2 uses the whole disk as a raw device, so the disk must not hold any data that is needed.",
  nvme: h => h ? "Harvester's OS includes it." : "On each host, run: sudo apt-get install -y nvme-cli (or sudo dnf install -y nvme-cli). Homestead cannot see the host's packages, so check it on each host with: nvme version.",
  cpu_core: () => "Longhorn's V2 engine keeps one CPU core busy on every host that runs it. Longhorn's v2-data-engine-cpu-mask setting chooses which core.",
};
const v2Mark = ok => ok === true ? '<span class="v2mark ok" aria-label="done">✓</span>'
  : ok === false ? '<span class="v2mark bad" aria-label="missing">✗</span>' : '<span class="v2mark unknown" aria-label="not known">?</span>';
function v2Item(ok, label, how, detail = "") {
  return `<div class="v2item">${v2Mark(ok)}<div><b>${esc(label)}</b> ${tip(how)}${detail ? `<div class="dim xs">${esc(detail)}</div>` : ""}</div></div>`;
}
window.v2Details = async (fresh = false) => {
  if (can("admin")) return lhV2Setup();
  let v2 = STATE.data.v2, unread = "";
  if (fresh || !v2?.nodes?.[0]?.checks) {
    // An unread answer is said; a reading kept from before is shown only as that (#620).
    const read = await api("/api/storage/v2").catch(e => ({ unread: e.message }));
    if (!read.unread) v2 = STATE.data.v2 = read;
    else if (v2?.nodes?.[0]?.checks) unread = read.unread;
    else return modal("Longhorn V2 data engine", UI.callout("bad", "Could not read Longhorn's V2 engine", esc(read.unread))
      + UI.actions(UI.cancel("Close") + UI.button("Try again", "v2Details(true)", { kind: "pri" })), true);
  }
  const h = v2.harvester_setting !== null && v2.harvester_setting !== undefined, d = v2.distribution;
  const nodes = v2.nodes || [];
  const count = key => nodes.filter(n => n.checks?.[key] === true).length;
  const col = (key, label) => `<th>${esc(label)} ${tip(V2_HOW[key](h, d))}</th>`;
  const cell = (n, key, label, extra = "") => `<td data-label="${esc(label)}">${v2Mark(n.checks?.[key])}${extra ? ` <span class="dim xs">${esc(extra)}</span>` : ""}</td>`;
  modal("Longhorn V2 data engine", `<p class="muted small" style="margin-top:0">V2 is Longhorn's faster engine, built on SPDK. It has lower latency and uses less CPU per operation than V1.
      A V2 volume can run only on hosts where every item below is ticked. Hover over the <b>?</b> beside an item to see how to set it up${h ? " on Harvester" : ` on ${d === "rke2" ? "RKE2" : d === "k3s" ? "k3s" : "this cluster"}`}.</p>
    ${unread ? UI.callout("warn", "Could not read it just now", `${esc(unread)} The last reading is shown.`) : ""}
    <div class="sec">The cluster</div>
    <div class="v2list">
      ${v2Item(v2.longhorn_ok ?? null, "Longhorn 1.8 or newer", V2_HOW.longhorn(h), v2.longhorn_version ? `runs ${v2.longhorn_version}` : "version not reported")}
      ${v2Item(v2.enabled, "V2 engine switched on", V2_HOW.engine(h), h ? `Harvester's setting is ${v2.harvester_setting ? "on" : "off"}` : "")}
      ${v2Item(h ? true : null, "nvme-cli on every host", V2_HOW.nvme(h), h ? "" : "check on each host: nvme version")}
      ${v2Item(true, "A CPU core for it on each V2 host", V2_HOW.cpu_core(), "for information; no setup needed")}
    </div>
    ${!v2.enabled ? `<div class="row" style="margin-top:10px"><button class="btn sm pri" data-need="admin" onclick="closeModal(); go('settings'); setTimeout(() => settingsTab('cluster'), 300)">Open the V2 switch</button>
      <span class="dim xs">${h || count("hugepages") ? "" : "No host has hugepages yet. Set them up first."}</span></div>` : ""}
    <div class="sec">Each host</div>
    <div class="card flat pad0"><div class="tblwrap"><table class="tbl stack"><thead><tr><th>Host</th>
      ${col("cpu", "CPU")}${col("modules", "Kernel modules")}${col("hugepages", "2 GiB hugepages")}${col("disk", "V2 disk")}<th>Ready</th></tr></thead><tbody>
      ${nodes.map(n => `<tr><td><b>${esc(n.name)}</b></td>${cell(n, "cpu", "CPU")}
        ${cell(n, "modules", "Kernel modules", n.missing_modules?.length ? `needs ${n.missing_modules.join(", ")}` : n.checks?.modules == null ? "not reported yet" : "")}
        ${cell(n, "hugepages", "Hugepages", `${n.hugepages_mb} MiB`)}${cell(n, "disk", "V2 disk", n.block_disks ? `${n.block_disks}` : "")}
        <td data-label="Ready">${n.ready ? UI.chip("ready", "ok") : UI.chip("not yet", "neutral")}</td></tr>`).join("")
        || '<tr><td colspan="6" class="empty">Longhorn reported no hosts</td></tr>'}</tbody></table></div></div>
    <div class="row" style="margin-top:12px"><button class="btn sm" onclick="v2Details(true)">${icon("refresh")}Check again</button>
      <span class="dim xs">${esc(v2.ready_nodes ?? 0)} of ${esc(v2.total_nodes ?? 0)} host${v2.total_nodes === 1 ? "" : "s"} ready. A volume with 2 copies needs 2 ready hosts.</span></div>`, true);
  if (window.applyRole) applyRole();
};

/* Settings › Hardware and storage: the storage classes, beside Longhorn's
   own settings - what new volumes are made from is cluster configuration,
   not a list of volumes. */
async function storageClassesPaint() {
  const host = $("#storageClassesCard");
  if (!host) return;
  const [classes, v2] = await Promise.all([api("/api/storage/classes").catch(e => ({ unread: e.message })),
    api("/api/storage/v2").catch(e => ({ unread: e.message }))]);
  if (classes.unread) {
    // The card says so, rather than vanish as if there were no classes (#620).
    host.innerHTML = UI.callout("bad", "Could not read the storage classes", esc(classes.unread));
    host.hidden = false;
    return;
  }
  STATE.data.storageClasses = classes;
  // An unread answer is shown on the card, but the last good one is kept.
  if (!v2.unread) STATE.data.v2 = v2;
  host.innerHTML = storageClassCard(classes, v2) || UI.moduleHeader("Storage classes", "No storage classes found.");
  host.hidden = false;
  if (window.applyRole) applyRole();
}
window.storageClassesPaint = storageClassesPaint;

/* Which class Homestead puts new volumes on, and why (#1125), said beside
   every Make default (this card and the setup guide's storage step): an
   install class wins over the cluster's default. "" for an answer without it. */
function homesteadClassLine(classes) {
  const ours = (classes || []).find(row => row.homestead_default);
  return !ours ? "" : `<p class="dim xs" data-homestead-class>Homestead puts new volumes on <b class="mono">${esc(ours.name)}</b>${
    ours.homestead_reason === "install" ? " (the class it was installed with). Making another class the default here does not change that."
    : ours.homestead_reason === "default" ? ", the cluster's default. Making another class the default here moves new volumes to it as well."
    : " (no class is marked as the default). Making a class the default here moves new volumes to it."}</p>`;
}
window.homesteadClassLine = homesteadClassLine;

function storageClassCard(classes, v2 = null) {
  const every = classes || [];
  if (!every.length) return "";
  // Classes made for one image or one restore are not for choosing: folded
  // away. Repair resize supportes are kept while any claim still needs them.
  const special = every.filter(row => row.made_for);
  const restores = special.filter(row => row.made_for === "restore");
  const rows = STATE.showSpecialClasses ? every : every.filter(row => !row.made_for);
  const specialLine = special.length ? `<div class="dim xs" style="margin-top:8px">${special.length} class${special.length === 1 ? "" : "es"} made for
      ${[special.length - restores.length ? `${special.length - restores.length} Harvester image${special.length - restores.length === 1 ? "" : "s"}` : "", restores.length ? `${restores.length} restore${restores.length === 1 ? "" : "s"}` : ""].filter(Boolean).join(" and ")}
      ${STATE.showSpecialClasses ? "shown" : "hidden"}, and never offered when choosing a class.
      <a class="linkish" onclick="STATE.showSpecialClasses=!STATE.showSpecialClasses;storageClassesPaint()">${STATE.showSpecialClasses ? "Hide" : "Show"} them</a>
      ${restores.length ? ` · <a class="linkish" data-need="admin" onclick="storageClassCleanup()">Remove unused restore classes</a>` : ""}</div>` : "";
  const oursLine = homesteadClassLine(every);
  // What a volume on it can do, as tags: one column, not three.
  const features = row => [
    row.migratable ? UI.chip("VM disk class", "neutral", { tip: "Made for moving running VMs between hosts. Suitable for a volume used on one host, but not for a shared volume (RWX)." })
      : UI.chip("shareable", "ok", { tip: "Volumes can be shared by apps on several hosts (RWX)." }),
    row.encrypted ? UI.chip("encrypted", "info") : "",
    row.expandable ? UI.chip("can grow", "neutral") : UI.chip("fixed size", "neutral", { tip: "Volumes cannot be resized after they are created." }),
  ].filter(Boolean).join(" ");
  const kind = row => row.made_for === "image" ? ` ${UI.chip("image", "neutral", { tip: "Harvester created this class for one image. Disks made from that image use it." })}`
    : row.made_for === "restore" ? ` ${UI.chip("restore", "neutral", { tip: "Created to restore a backup. It is kept while volumes use it, so that they can be resized." })}`
    : row.made_for === "iso" ? ` ${UI.chip("ISO copies", "neutral", { tip: "Copies of ISO files for VM CD-ROM drives. Each has one copy, because the original files are on the network shares" })}` : "";
  return `${UI.moduleHeader(`Storage classes`, `Storage classes set how new volumes are created. A class cannot be changed after it is created, so a change needs a new class.`, `<button class="btn sm pri" data-need="admin" onclick="storageClassCreate()">＋ New storage class</button>`, {extraHtml:`${v2Summary(v2, rows)}`})}${oursLine}
    <div class="tblwrap"><table data-sort="storage-classes" class="tbl stack dense"><thead><tr>
      <th>Class</th><th>Engine</th><th>Copies</th><th data-nosort>Features</th><th>In use</th><th data-nosort></th>
    </tr></thead><tbody>${rows.map(row => `<tr>
      <td><b>${esc(row.name)}</b> ${row.default ? UI.chip("default", "ok") : ""}${row.internal ? ` ${UI.chip("Harvester internal", "neutral")}` : ""}${kind(row)}
        <div class="dim xs mono">${esc(row.provisioner || "")}</div>
        ${(row.disk_tags || []).length || (row.node_tags || []).length ? `<div class="row" style="gap:4px;margin-top:4px">
          ${(row.disk_tags || []).map(t => UI.chip(`disk: ${t}`, "info", { tip: `Only on disks tagged ${t}` })).join("")}
          ${(row.node_tags || []).map(t => UI.chip(`host: ${t}`, "neutral", { tip: `Only on hosts tagged ${t}` })).join("")}</div>` : ""}</td>
      <td data-label="Engine">${row.engine === "v2" ? UI.chip("V2", "info", { tip: "Longhorn V2 (SPDK)" }) : row.engine ? UI.chip("V1", "neutral") : '<span class="dim">—</span>'}</td>
      <td class="mono" data-label="Copies">${esc(row.replicas || "—")}</td>
      <td data-label="Features">${features(row)}</td>
      <td class="mono" data-label="In use">${esc(row.in_use ?? 0)}</td>
      <td data-actions>${actionBar([
        row.default || row.internal || row.made_for ? null : { label: "Make default", run: `storageClassDefault(${jsq(row.name)})`, need: "admin", tip: "The cluster's default, for claims that name no class" },
        row.internal || row.default || row.in_use ? null : { label: "Delete", icon: "trash", run: `storageClassDelete(${jsq(row.name)})`, need: "admin", danger: true },
      ], { shown: 1 })}</td></tr>`).join("")}</tbody></table></div>${specialLine}`;
}
window.storageClassCleanup = async () => {
  try {
    const r = await api("/api/storage/classes/cleanup", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    toast(r.detail, "ok"); storageClassesPaint();
  } catch (e) { toast(e.message, "bad"); }
};
window.storageClassCreate = async (prefill = {}, onSaved = null) => {
  // Which class Homestead uses (#1125) needs the classes. Settings and Change storage class leave
  // them in STATE; opened from anywhere else, the dialog reads them itself (#1211).
  const known = STATE.data.storageClasses != null;
  modal("New storage class", `
    <p class="muted small">Set the defaults for new volumes: copies, resizing and what happens to data when a volume is deleted. A storage class cannot be edited after it is created.</p>
    <div class="f" style="margin-top:14px"><label>Name</label>
      <input type="text" id="sc_name" placeholder="longhorn-r3" autocomplete="off"></div>
    <div class="f2"><div class="f"><label>Copies ${tip("How many copies of each volume Longhorn keeps. With one copy, a failed disk or host loses access to the volume.")}</label>
      <input type="number" id="sc_reps" min="1" max="5" value="2" oninput="storageClassReach()"></div>
      <div class="f"><label>Copies go on ${tip("Different hosts puts each copy on its own host, so a failed host or disk is survived. This is Longhorn's default. Different disks allows copies on one host but never on one disk, so a failed disk is survived but a failed host is not.")}</label>
        <select id="sc_copies" onchange="storageClassReach()"><option value="hosts">Different hosts</option><option value="disks">Different disks, same host allowed</option></select></div></div>
    <div class="f2">
      <div class="f"><label>Reclaim policy ${tip("Retain keeps a volume's data when the volume is removed, for example with its app. The data is then listed on Volumes, where it can be reused or deleted. Delete removes the data together with the volume.")}</label>
        <select id="sc_reclaim"><option>Retain</option><option>Delete</option></select></div>
    <div class="f"><label>Data engine ${tip("V1 is Longhorn's standard engine. V2 (SPDK) is faster, and needs the V2 engine turned on, a V2 disk and hugepages on the hosts.")}</label>
      <select id="sc_engine" onchange="storageClassEngine()"><option value="v1">V1 · the default</option><option value="v2">V2 · SPDK</option></select></div></div>
    <div class="note" id="sc_engine_note" hidden></div>
    <div class="f"><label>Only on disks tagged ${tip("Longhorn puts copies of this class's volumes only on disks that have every chosen tag. For example, tag SSD disks ssd and choose that tag here. Disks are tagged under Hosts or Volumes → Disks.")}</label>
      <div class="row sc-tags" id="sc_disktags"><span class="dim xs">loading tags…</span></div></div>
    <div class="f"><label>Only on nodes tagged ${tip("Copies also go only on hosts that have every tag chosen here.")}</label>
      <div class="row sc-tags" id="sc_nodetags"></div>
      <div class="dim xs" id="sc_reach" style="margin-top:6px"></div></div>
    <label class="switch"><input type="checkbox" id="sc_expand" checked> Allow volumes to grow later</label>
    <label class="switch"><input type="checkbox" id="sc_migratable" onchange="storageClassHint()"> Live-migratable · for VM disks ${tip("Live-migratable is for moving running VMs between hosts. Its volumes are used on one host at a time, so it is not suitable for a shared volume (RWX).")}</label>
    <div id="sc_hint" hidden></div>
    <label class="switch"><input type="checkbox" id="sc_default"> Make this the cluster's default class ${tip("The cluster's default, for claims that name no class.")}</label>
    ${known ? homesteadClassLine(STATE.data.storageClasses) : '<p class="dim xs" id="sc_ours"><span class="spin2"></span> Reading which class Homestead puts new volumes on…</p>'}
    ${UI.actions(`<button class="btn pri" id="sc_go" data-need="admin" onclick="storageClassSave(this)">Create class</button>
      <button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>`)}`);
  for (const [id, key] of [["sc_name", "name"], ["sc_reps", "replicas"], ["sc_copies", "copies"],
    ["sc_reclaim", "reclaim_policy"], ["sc_engine", "engine"]]) {
    if (prefill[key] !== undefined) $("#" + id).value = prefill[key];
  }
  for (const [id, key] of [["sc_expand", "expandable"], ["sc_migratable", "migratable"], ["sc_default", "default"]]) {
    if (prefill[key] !== undefined) $("#" + id).checked = !!prefill[key];
  }
  storageClassHint();
  const button = $("#sc_go");
  button.__storageSaved = onSaved;
  button.disabled = true;
  await Promise.all([storageClassTags(prefill, button), known || storageClassOurs($("#sc_ours"))]);
  if ($("#sc_go") === button) button.disabled = false;
};
/* The dialog's "Homestead puts new volumes on …" line, read when it was not
   known. Unread is said, never shown as if Homestead had no class (#620). */
async function storageClassOurs(slot) {
  let classes;
  try { classes = await api("/api/storage/classes"); }
  catch (e) {
    if ($("#sc_ours") === slot) slot.outerHTML = `<p class="dim xs">Homestead could not read which class it puts new volumes on (${esc(e.message)}).</p>`;
    return;
  }
  STATE.data.storageClasses = classes;
  if ($("#sc_ours") === slot) slot.outerHTML = homesteadClassLine(classes);
}
/* The tags disks and nodes have, to choose from, and which nodes a choice
   leaves - a class needs one node per replica. */
async function storageClassTags(prefill = {}, button = $("#sc_go")) {
  let inv = null, unread = "";
  try { inv = await loadDisks(); } catch (e) { unread = e.message; }
  if ($("#sc_go") !== button) return;
  const box = (id, available, selected, empty) => {
    const host = $(id);
    if (!host) return;
    const tags = [...new Set([...available, ...selected])];
    host.innerHTML = tags.length ? tags.map(t => `<label class="daychip"><input type="checkbox" value="${esc(t)}"${selected.includes(t) ? " checked" : ""} onchange="storageClassReach()"><span>${esc(t)}${available.includes(t) ? "" : " · not reported"}</span></label>`).join("")
      : `<span class="dim xs">${empty}</span>`;
  };
  STATE.data.scInv = inv;
  // Unread disks are not disks without tags (#620): the tags it was opened
  // with stay, and the empty text says what could not be read.
  const unreadText = unread && `Could not read the disks: ${esc(unread)}`;
  box("#sc_disktags", inv?.disk_tags || [], prefill.disk_tags || [], unreadText || "No disk has a tag yet. Add tags to disks under Hosts or Volumes → Disks.");
  box("#sc_nodetags", inv?.all_node_tags || [], prefill.node_tags || [], unreadText || "No host has a tag yet.");
  // One host: only "different disks" can place a second copy.
  if (inv && prefill.copies === undefined && Object.keys(inv.nodes || {}).length === 1 && $("#sc_copies")) $("#sc_copies").value = "disks";
  storageClassReach();
}
window.storageClassReach = () => {
  const inv = STATE.data.scInv, out = $("#sc_reach");
  if (!out) return;
  if (!inv) { out.className = "xs badtext"; out.textContent = "Disk availability could not be read. Check the tags before creating this class."; return; }
  const disk = $$("#sc_disktags input:checked").map(b => b.value), node = $$("#sc_nodetags input:checked").map(b => b.value);
  const reps = +($("#sc_reps").value || 1), byDisk = $("#sc_copies")?.value === "disks";
  const fits = (name, x) => x.scheduling && x.ready !== false && !x.missing && !x.failed
    && ($("#sc_engine")?.value === "v2" ? x.type === "block" : x.type !== "block")
    && node.every(t => ((inv.node_tags || {})[name] || []).includes(t)) && disk.every(t => (x.tags || []).includes(t));
  const places = Object.entries(inv.nodes || {}).flatMap(([name, disks]) =>
    disks.flatMap(d => (d.longhorn || []).filter(x => fits(name, x)).map(x => ({ name, disk: x.id }))));
  const hosts = [...new Set(places.map(p => p.name))];
  const count = byDisk ? places.length : hosts.length, unit = byDisk ? "disk" : "host";
  out.className = count >= reps ? "dim xs" : "xs badtext";
  out.textContent = !count ? `No ${disk.length || node.length ? "tagged " : ""}disk can hold its copies, so its volumes would not schedule.`
    : `${count} ${unit}${count === 1 ? "" : "s"} can hold its copies${byDisk ? ` (on ${hosts.join(", ")})` : `: ${hosts.join(", ")}`}`
      + (count < reps ? ` - fewer than ${reps}, so volumes would have fewer copies than asked for${!byDisk && places.length >= reps ? '. Choose "Different disks" to place them on one host' : ""}.` : ".");
};
window.storageClassEngine = async () => {
  storageClassReach();
  const note = $("#sc_engine_note");
  if ($("#sc_engine").value !== "v2") { note.hidden = true; return; }
  note.hidden = false;
  note.textContent = "Checking the hosts…";
  // Unread is said, never the last answer as if current (#620); a good answer is kept.
  const v2 = await api("/api/storage/v2").catch(e => ({ unread: e.message }));
  if (v2.unread) { note.textContent = `Could not read Longhorn's V2 status: ${v2.unread}`; note.classList.add("bad"); return; }
  STATE.data.v2 = v2;
  note.classList.toggle("bad", !v2.enabled || !v2.ready_nodes);
  note.innerHTML = !v2.enabled
    ? "<b>V2 is turned off in Longhorn.</b> The class can be created now, but its volumes cannot start until V2 is on. <a onclick=\"v2Details()\" style=\"cursor:pointer;text-decoration:underline\">How to turn it on</a>"
    : v2.ready_nodes < +($("#sc_reps").value || 1)
      ? `<b>${esc(v2.ready_nodes)} host${v2.ready_nodes === 1 ? " is" : "s are"} ready for V2</b>, fewer than the copies asked for. Its volumes would have fewer copies or would not start. <a onclick="v2Details()" style="cursor:pointer;text-decoration:underline">What each host needs</a>`
      : `${esc(v2.ready_nodes)} of ${esc(v2.total_nodes)} hosts are ready for V2 volumes.`;
};
window.storageClassHint = () => {
  // Nothing to say until it is ticked; then it is the dialog's one notice (#501).
  const on = $("#sc_migratable").checked, hint = $("#sc_hint");
  hint.hidden = !on;
  hint.innerHTML = on ? UI.callout("warn", "Volumes from this class cannot be shared between hosts",
    "An app on one host can use them. A shared volume on this class never attaches on a second host.") : "";
};
window.storageClassSave = async button => {
  const name = $("#sc_name").value.trim();
  if (!/^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/.test(name)) return toast("Lowercase letters, numbers and dashes only", "bad");
  if (button) { button.disabled = true; button.textContent = "Creating…"; }
  try {
    const result = await api("/api/storage/classes", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, replicas: +$("#sc_reps").value, reclaim_policy: $("#sc_reclaim").value, copies: $("#sc_copies").value,
        expandable: $("#sc_expand").checked, migratable: $("#sc_migratable").checked,
        engine: $("#sc_engine").value, default: $("#sc_default").checked,
        disk_tags: $$("#sc_disktags input:checked").map(b => b.value),
        node_tags: $$("#sc_nodetags input:checked").map(b => b.value) }) });
    const after = button?.__storageSaved;
    toast(result.message || `storage class "${name}" created`, "ok"); closeModal();
    if (after) await after(); else await storageClassesPaint();
  } catch (e) { if (button) { button.disabled = false; button.textContent = "Create class"; } toast(e.message, "bad"); }
};
window.storageClassDefault = async name => {
  try {
    const result = await api("/api/storage/classes/default", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }) });
    toast(result.message || `${name} is now the default`, "ok"); storageClassesPaint(); return result;
  } catch (e) { toast(e.message, "bad"); }
};
window.storageClassDelete = async name => {
  if (!(await ask(`Delete storage class "${name}"?

Volumes created from it keep working and keep their data. New volumes can no longer use it.`, { title: "Delete storage class", ok: "Delete storage class", danger: true }))) return;
  try {
    const result = await api("/api/storage/classes/delete", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }) });
    toast(result.message || `storage class "${name}" deleted`, "ok"); storageClassesPaint();
  } catch (e) { toast(e.message, "bad"); }
};

window.volumeClassFacts = () => {
  const classes = window.__volumeClasses || { facts: {}, shared: [] };
  const name = $("#vc_sc")?.value, badges = $("#vc_badges"), note = $("#vc_mode_note");
  if (badges) badges.innerHTML = storageClassBadges((classes.facts || {})[name]);
  if (!note) return;
  const rwx = $("#vc_mode")?.value === "ReadWriteMany";
  const usable = (classes.shared || []).includes(name);
  note.hidden = !(rwx && !usable);
  if (!note.hidden) {
    note.innerHTML = `<b>${esc(name)} cannot be used for a shared volume.</b> Its volumes are live-migratable,
      so they are used on one host at a time, and a shared volume needs several.
      ${(classes.shared || []).length ? `Use ${(classes.shared || []).map(esc).join(" or ")} instead.` : ""}`;
  }
};

const fileSize = bytes => bytesText(bytes);

/* Monaco is several megabytes, so it is fetched the first time a file is
   opened rather than on page load, and never at all for the rest of the app.
   If it cannot load - offline, blocked, a stripped image - the editor falls
   back to the textarea that was here before, which still saves correctly. */
const monacoBase = () => `${vendorBase()}/monaco`;
let monacoLoading = null;

function monacoLanguage(name) {
  const extension = String(name || "").toLowerCase().split(".").pop();
  return { yml: "yaml", yaml: "yaml", json: "json", md: "markdown", markdown: "markdown",
    xml: "xml", conf: "ini", ini: "ini", cfg: "ini", env: "ini", toml: "ini",
    sh: "shell", bash: "shell", py: "python", js: "javascript", ts: "typescript" }[extension] || "plaintext";
}

function loadMonaco() {
  if (window.monaco?.editor) return Promise.resolve(window.monaco);
  if (monacoLoading) return monacoLoading;
  monacoLoading = new Promise((resolve, reject) => {
    const failed = message => { monacoLoading = null; reject(new Error(message)); };
    const style = document.createElement("link");
    style.rel = "stylesheet";
    style.href = `${monacoBase()}/vs/editor/editor.main.css`;
    document.head.appendChild(style);
    const script = document.createElement("script");
    script.src = `${monacoBase()}/vs/loader.js`;
    script.onerror = () => failed("The editor could not be loaded");
    script.onload = () => {
      try {
        window.require.config({ paths: { vs: `${monacoBase()}/vs` } });
        // Same origin, so the worker needs no blob shim.
        window.MonacoEnvironment = { getWorkerUrl: () => `${monacoBase()}/vs/base/worker/workerMain.js` };
        window.require(["vs/editor/editor.main"], () => resolve(window.monaco), () => failed("The editor could not start"));
      } catch (e) { failed(e.message); }
    };
    document.head.appendChild(script);
  });
  return monacoLoading;
}

function monacoTheme() {
  return document.documentElement.dataset.theme === "light" ? "vs" : "vs-dark";
}

/* The caller owns what a change and Ctrl+S mean: { onChange, onSave }. */
async function mountEditor(host, content, filename, { onChange, onSave } = {}) {
  const monaco = await loadMonaco();
  const editor = monaco.editor.create(host, {
    value: content,
    language: monacoLanguage(filename),
    theme: monacoTheme(),
    automaticLayout: true,
    minimap: { enabled: false },
    fontSize: 12.5,
    fontFamily: '"JetBrains Mono", ui-monospace, monospace',
    scrollBeyondLastLine: false,
    renderWhitespace: "selection",
    tabSize: 2,
    insertSpaces: true,
    rulers: [],
    padding: { top: 10, bottom: 10 },
  });
  if (onChange) editor.onDidChangeModelContent(() => onChange());
  if (onSave) editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => onSave());
  return editor;
}

window.volumeChown = async (namespace, name) => {
  modal(`Ownership · ${name}`, '<div class="empty"><span class="spin2"></span>Reading what uses this volume</div>');
  // The workload that mounts it already says who it runs as; asking the person
  // for a uid they have no way to know is not a question worth putting to them.
  const hint = await api(`/api/volumes/ownership?namespace=${encodeURIComponent(namespace)}&name=${encodeURIComponent(name)}`)
    .catch(e => ({ known: false, unread: e.message }));
  $("#mbody").innerHTML = `
    <p class="muted small">Set the owner of the files to the user and group the app runs as. ${tip("Imported files keep their original owner. Change it only if the app needs a different user or reports permission errors.")}</p>
    ${hint.unread ? UI.callout("warn", "Could not read what uses this volume", esc(hint.unread)) : hint.known
      ? `<div class="note"><b>${esc(hint.workload)} runs as ${esc(hint.uid ?? hint.gid)}${hint.gid != null && hint.gid !== hint.uid ? `:${esc(hint.gid)}` : ""}.</b>
          Taken from ${esc(hint.source)}${hint.image ? ` · <span class="mono">${esc(hint.image)}</span>` : ""}.</div>`
      : `${UI.callout("bad", { html: `No app here sets a user.` }, `${esc(hint.source || "")}`)}`}
    <div class="f2" style="margin-top:14px">
      <div class="f"><label>User (UID)</label><input type="number" id="vc_uid" min="0" max="65535" value="${esc(hint.uid ?? "")}" placeholder="1883"></div>
      <div class="f"><label>Group (GID)</label><input type="number" id="vc_gid" min="0" max="65535" value="${esc(hint.gid ?? "")}" placeholder="same as UID"></div></div>
    <div class="note">Stop the app or VM first, so that the ownership change can use its volume. A single-host volume cannot be used by two things at once.</div>
    ${UI.actions(`<button class="btn pri" data-need="admin" onclick="volumeChownNow(${jsq(namespace)},${jsq(name)},this)">Set ownership</button>
      <button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>`)}`;
  if (window.applyRole) window.applyRole();
};
window.volumeChownNow = async (namespace, name, button) => {
  const uid = $("#vc_uid").value.trim();
  if (!uid) return toast("A user id is required", "bad");
  if (button) { button.disabled = true; button.textContent = "Starting…"; }
  try {
    const result = await api("/api/volumes/chown", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ namespace, name, uid, gid: $("#vc_gid").value.trim() }) });
    closeModal(); toast(result.message || "ownership job started", "ok");
  } catch (e) {
    if (button) { button.disabled = false; button.textContent = "Set ownership"; }
    toast(e.message, "bad");
  }
};

const attachedWorkloads = volume => volume.attached
  || String(volume.attached_to || "").split(",").map(name => name.trim()).filter(Boolean);

// Node only (tests): the same names, for require(). The browser has no `module`.
if (typeof module === "object" && module.exports) module.exports = {
  volumeUse, volumeCopiesTip, volumeUseCell, volumeBusy, volumeProgressBar,
  volumeHealthCell, volumeActionItems, volumeActions, forecastWhen, forecastDate, forecastTone, forecastFor,
  validFileUsage, offlineFileUsage, volumeUsageCell, volumeProgressPoll, volumeProgressWatch, shareGuestWindowsNote, otherVolumesHtml,
  storageLoad, partReading, filterStorageRows, viewStorage, storagePaint, volumeDeleteConfirmationValid, releasedBesideCurrent,
  volumeDeleteTarget, backupsKept, backupsAfterDelete, v2Summary, V2_HOW, v2Mark, v2Item, storageClassesPaint, homesteadClassLine, storageClassCard,
  storageClassOurs, storageClassTags, fileSize, monacoBase, monacoLoading, monacoLanguage, loadMonaco, monacoTheme, mountEditor,
  attachedWorkloads
};
