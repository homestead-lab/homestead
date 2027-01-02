/* Homestead views: Longhorn allocation and its settings. Split from views-storage.js (#911); a classic script. */
/* ---------------- Longhorn allocation ----------------
   Longhorn books each replica's full size on a disk when it places it, and a
   disk takes no new replica past its size x over-provisioning. New volumes
   then come up a copy short and rebuilds wait - so each node's allocation is
   shown against that limit, with the biggest volume that still fits. */
const lhLevel = level => level === "crit" ? "b" : level === "warn" ? "w" : "";
const lhShort = name => name.replace("harvester-", "");

function lhNodeRows(cap) {
  return (cap.nodes || []).map(n => `<div class="lh-node">
    <div class="between"><b>${esc(lhShort(n.name))}</b>
      <span class="mono xs ${n.level === "ok" ? "dim" : n.level === "warn" ? "warntext" : "badtext"}">${esc(sizePair(n.allocated_gb, n.limit_gb))} allocated</span></div>
    <div class="meter ${lhLevel(n.level)}" data-tip="${esc(`${n.pct}% of what Longhorn may place here (${n.size_gb} GiB × ${cap.over_provisioning}%)`)}"><span style="width:${Math.min(100, n.pct)}%"></span></div>
    <div class="dim xs">${n.blocked ? `<span class="badtext">${esc(n.blocked)}</span>` : `${esc(sizeText(n.room_gb))} allocation headroom`} · ${esc(sizeText(n.used_gb))} physically used</div>
    <div class="dim xs" data-tip="Free space above Longhorn's minimum free space reserve on the best suitable disk. A rebuild must fit its data and snapshots within this space, as well as its allocated size. Tags, spread rules and other placement rules still apply.">Space for rebuilds: ${Number.isFinite(n.physical_room_gb) ? `${esc(n.physical_room_gb)} GiB` : "unknown"}</div></div>`).join("");
}

function lhLargest(cap) {
  const count = (cap.nodes || []).length;
  return [1, 2, 3].filter(c => c <= count).map(c => UI.chip(`${c} cop${c === 1 ? "y" : "ies"} · ${sizeText(cap.largest[c])}`, cap.largest[c] < 10 ? "bad" : cap.largest[c] < 50 ? "warn" : "neutral",
    { tip: `The largest allocation for ${c} empty cop${c === 1 ? "y" : "ies"} on different hosts. This is not space for rebuilds and does not guarantee placement, because existing data and snapshots also need physical space.` })).join("");
}

/* Settings > Hardware and storage: over-provisioning, minimal free space, the V2 engine. */
async function lhSettingsPaint() {
  const host = $("#lhSettingsCard");
  if (!host) return;
  if (STATE.platform && STATE.platform.longhorn === false) {
    host.innerHTML = `<div class="ctitle">Longhorn storage</div><div class="empty small">Longhorn is not installed on this cluster.</div>`;
    return;
  }
  let cap, offline = null, offlineUnread = "";
  try { [cap, offline] = await Promise.all([api("/api/longhorn/capacity"), api("/api/longhorn/offline-rebuilding").catch(e => ({ unread: e.message }))]); }
  catch (e) { host.innerHTML = `<div class="ctitle">Longhorn storage</div>${UI.error(e, { retry: "lhSettingsPaint()" })}`; return; }
  // Unread, the setting is named rather than left out, and offers no toggle to save a guess (#620).
  if (offline?.unread) { offlineUnread = offline.unread; offline = null; }
  if ($("#lhSettingsCard") !== host) return;
  STATE.data.lhcap = cap;
  const admin = can("admin"), v2 = cap.v2 || {};
  const number = (id, label, value, min, max, help, unit = "") =>
    `<div class="lh-limit"><label for="${id}">${label} ${tip(help)}</label>
      <div><input id="${id}" type="number" inputmode="numeric" min="${min}" max="${max}" required value="${esc(value)}"
        ${admin ? "" : "disabled"} ${id === "lh_over" ? 'oninput="lhPreview()"' : ""}>${unit}</div></div>`;
  const capacity = `<div id="lh_nodes" class="lh-nodes">${lhNodeRows(cap)}</div>
    <div class="dim small">Largest new volume ${tip("A larger volume may start with a missing copy. Existing volumes stay where they are.")}</div>
    <div class="row lh-largest" id="lh_largest">${lhLargest(cap)}</div>
    <p class="dim small">${esc(sizeText((cap.nodes || []).reduce((s,n) => s + n.used_gb, 0)))} in use across all hosts now.</p>`;
  const failoverRisk = `<p>If a host loses its network connection but keeps running, the same app could run twice.
    Changes made on the disconnected host can be lost. Leave this off for apps that must never run twice.</p>
    <p>A volume with its only copy on the failed host stays unavailable until that host returns.</p>`;
  const engine = `<div class="lh-engine">
    <p>V2 volumes use a separate storage class and require a dedicated block device on each host. Setup checks memory and driver requirements.</p>
    ${v2.harvester_setting != null ? "<p>Harvester prepares the hosts and may restart them.</p>" : ""}
    <p>Move or remove all V2 volumes before disabling V2. <button type="button" class="linkish" onclick="v2Details(true)">Host requirements</button></p>
    ${(v2.nodes || []).length ? `<div class="lh-v2-nodes">${v2.nodes.map(n => UI.chip(`${lhShort(n.name)} · ${n.ready ? "ready" : "not ready"}`, n.ready ? "ok" : "neutral", {tip:n.missing.length ? `Needs ${n.missing.join(" and ")}` : ""})).join("")}</div>` : ""}
    ${admin ? actionBar([
      {label:v2.enabled ? "V2 setup and status" : "Set up Longhorn V2",run:"lhV2Setup()"},
      ...(v2.enabled || v2.harvester_setting == null ? [{label:v2.enabled ? "Turn off V2" : "Review V2 resource cleanup",run:"lhV2Disable()",danger:!!v2.enabled}] : [])
    ],{shown:1}) : ""}</div>`;
  host.innerHTML = `${UI.moduleHeader("Longhorn storage", "Settings for all storage hosts", UI.button("Disks","lhDisks()",{kind:"sm"})
      + (admin ? "" : UI.chip("Admin managed","neutral")))}
    <div class="lh-group">
      <h3>Disk space</h3>
      <div class="lh-limits">
        ${number("lh_over","Over-provisioning",cap.over_provisioning,100,1000,"At 100%, Longhorn can allocate the size of the disk. Higher values risk running out of space if volumes fill up.","%")}
        ${number("lh_min","Minimum free space",cap.minimal_available,0,100,"Below this limit Longhorn stops placing copies and Homestead pauses new snapshots on that disk.","%")}
      </div>
      ${cap.recovery_minimum != null ? settingRow("Allow recovery below the normal limit",
        "Temporarily pause new copies across the cluster so Longhorn can restart an existing copy. Normal limits return after the attempt. If Homestead stops, restoration waits for it to return.",
        `<select aria-label="Recovery minimum free space" id="lh_recovery" ${admin && !cap.recovery_active ? "" : "disabled"}>
          <option value="0">Off</option>${[...new Set([5,8,10,15,cap.recovery_minimum])].filter(v=>v>=5 && (v<cap.minimal_available || v===cap.recovery_minimum)).sort((a,b)=>a-b)
            .map(v=>`<option value="${Number(v)}" ${cap.recovery_minimum===v?"selected":""}>Above ${Number(v)}% free</option>`).join("")}</select>`) : ""}
      ${cap.recovery_active ? UI.callout("warn","Storage recovery in progress","Wait for normal settings to return before making changes.") : ""}
      ${UI.more("Capacity by host",capacity,false,"lh-capacity")}
    </div>
    <div class="lh-group">
      <h3>Rebuilds and cleanup</h3>
      ${number("lh_rebuild","Simultaneous rebuilds per host",cap.rebuild_limit ?? 2,1,10,"New Homestead installations start at 2. A lower limit reduces disk and network load but can leave copies waiting longer.")}
      ${cap.replenish_choices ? settingRow("Wait before replacing a copy",
        "A longer wait avoids unnecessary copying during short restarts. A failed host leaves fewer copies for longer.",
        `<select id="lh_replenish" ${admin ? "" : "disabled"}>${[...new Set([...cap.replenish_choices, cap.replenish_wait])].sort((a,b) => a-b)
          .map(w => `<option value="${w}" ${w === cap.replenish_wait ? "selected" : ""}>${esc(lhWaitWords(w))}</option>`).join("")}</select>`) : ""}
      ${offline ? settingRow("Rebuild copies of detached volumes",
        "Repair missing copies even when no app is using the volume." + ((offline.short || []).length ? ` ${offline.short.length} detached volume${offline.short.length === 1 ? " is" : "s are"} short of copies now.` : ""),
        `<label class="toggle"><input type="checkbox" id="lh_offline" ${offline.enabled ? "checked" : ""} ${admin ? "" : "disabled"}><span></span></label>`)
        : offlineUnread ? `<div class="dim small">Homestead could not read whether Longhorn rebuilds copies of detached volumes. ${esc(offlineUnread)}</div>` : ""}
      ${typeof offline?.cleanup_verified_replicas === "boolean" ? settingRow("Automatically clean up unused copies",
        "Permanently delete leftover data only after all requested copies are healthy on separate hosts. At least two copies must remain.",
        `<label class="toggle"><input type="checkbox" id="lh_cleanup" ${offline.cleanup_verified_replicas ? "checked" : ""} ${admin ? "" : "disabled"}><span></span></label>`) : ""}
      ${offline?.cleanup_verified_replicas != null || cap.orphan_auto_removal ? UI.more("How cleanup works", (typeof offline?.cleanup_verified_replicas === "boolean"
        ? "<p>Homestead waits one hour after discovery, then checks healthy copies for 15 minutes. Detached volumes are skipped.</p>" : "")
        + (cap.orphan_auto_removal ? `<p id="lh_orphan_auto"><b>Longhorn’s separate policy</b><br>${esc(cap.orphan_auto_removal.said)} Changing Homestead cleanup leaves this policy unchanged.</p>` : ""), false, "lh-cleanup") : ""}
    </div>
    <div class="lh-group">
      <h3>Host failure</h3>
      ${settingRow("Move apps with storage off a failed host",
        (["do-nothing","delete-both-statefulset-and-deployment-pod"].includes(cap.node_down) ? "" : `Current policy: ${esc(cap.node_down)}. `) +
        "Restart eligible apps elsewhere. A network outage can leave two instances running and cause data loss.",
        `<label class="toggle"><input type="checkbox" id="lh_nodedown" data-was="${esc(cap.node_down)}" ${cap.node_down === "delete-both-statefulset-and-deployment-pod" ? "checked" : ""} ${admin ? "" : "disabled"}><span></span></label>`)}
      ${"rwx_fast_failover" in cap ? settingRow(`Restart network shares quickly after a host failure ${tip("On a cluster with multiple hosts, Longhorn moves shares within about a minute of a failure. With this off, recovery starts once Kubernetes marks the host as not ready, about a minute after the host stops answering. Shares usually return two or three minutes after the host stops answering.")}`, cap.nodes?.length === 1
        ? "Leave this off on a single host so shares can restart after a power cut."
        : "Move SMB and NFS shares to another host sooner.",
        `<label class="toggle"><input type="checkbox" id="lh_rwxfast" ${cap.rwx_fast_failover ? "checked" : ""} ${admin ? "" : "disabled"}><span></span></label>`) : ""}
      ${UI.more("Effects and risks",failoverRisk,false,"lh-nodedown-why")}
    </div>
    <div class="lh-group">${UI.more(`V2 data engine · ${v2.enabled ? "On" : "Off"}`,engine,false,"lh-v2")}</div>`;
  for (const el of host.querySelectorAll("input, select")) el.dataset.saved = lhInputValue(el);
}
window.lhSettingsPaint = lhSettingsPaint;

/* What the limits become at the over-provisioning being typed. */
window.lhPreview = () => {
  const cap = STATE.data.lhcap, over = +$("#lh_over").value;
  if (!cap || !(over >= 100)) return;
  const nodes = cap.nodes.map(n => {
    const limit = Math.round(n.size_gb * over) / 100, pct = limit ? Math.round(n.allocated_gb / limit * 1000) / 10 : 0;
    const room = n.blocked ? 0 : Math.max(0, Math.round((Math.max(...n.disks.filter(d => !d.blocked).map(d => d.size_gb * over / 100 - d.allocated_gb), 0)) * 10) / 10);
    return { ...n, limit_gb: limit, pct, room_gb: room, level: n.blocked || pct >= cap.crit_pct ? "crit" : pct >= cap.warn_pct ? "warn" : "ok" };
  });
  const rooms = nodes.map(n => n.room_gb).sort((a, b) => b - a);
  const preview = { ...cap, over_provisioning: over, nodes, largest: { 1: rooms[0] || 0, 2: rooms[1] || 0, 3: rooms[2] || 0 } };
  $("#lh_nodes").innerHTML = lhNodeRows(preview);
  $("#lh_largest").innerHTML = lhLargest(preview);
};

/* 600 -> "10 minutes", 3600 -> "1 hour", 21600 -> "6 hours". */
function lhWaitWords(seconds) {
  return seconds < 3600 ? `${Math.round(seconds / 60)} minutes` : `${Math.round(seconds / 3600)} hour${seconds === 3600 ? "" : "s"}`;
}
/* The switch's answer: a policy to save only when it was turned on or off. */
function lhNodeDownChoice() {
  const box = $("#lh_nodedown");
  if (!box) return "";
  const was = box.dataset.was === "delete-both-statefulset-and-deployment-pod";
  return box.checked === was ? "" : box.checked ? "delete-both-statefulset-and-deployment-pod" : "do-nothing";
}
const lhInputValue = el => String(el.type === "checkbox" ? el.checked : el.value);

window.lhSettingsSave = async () => {
  const host = $("#lhSettingsCard");
  if (!host) throw new Error("Reopen storage settings before saving.");
  const edits = [...host.querySelectorAll("input, select")].filter(el =>
    !el.disabled && el.dataset.saved !== undefined && el.dataset.saved !== lhInputValue(el));
  for (const el of edits) {
    if (el.validity && !el.validity.valid) window.hardwarePanel?.("lhSettingsCard");
    if (!el.reportValidity()) throw new Error("Check the highlighted storage setting.");
  }
  const keys = {lh_over:"over_provisioning",lh_min:"minimal_available",lh_recovery:"recovery_minimum",lh_rebuild:"rebuild_limit",
    lh_replenish:"replenish_wait",lh_rwxfast:"rwx_fast_failover",lh_nodedown:"node_down"};
  const values = {};
  for (const el of edits) {
    if (keys[el.id]) values[keys[el.id]] = el.id === "lh_nodedown" ? lhNodeDownChoice()
      : el.type === "checkbox" ? el.checked : Number(el.value);
  }
  const writes = [];
  if (Object.keys(values).length) writes.push(["settings",values,edits.filter(el => keys[el.id])]);
  for (const [id,endpoint] of [["lh_offline","offline-rebuilding"],["lh_cleanup","replica-cleanup/setting"]]) {
    const field = edits.find(el => el.id === id);
    if (field) writes.push([endpoint,{enabled:field.checked},[field]]);
  }
  let saved = 0;
  const fleetSend = window.fleetAction?.() || api;
  const controls = [...host.querySelectorAll("input:enabled,select:enabled")];
  controls.forEach(el => { el.disabled = true; });
  try {
    for (const [endpoint,body,fields] of writes) {
      const result = await fleetSend("/api/longhorn/" + endpoint,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
      if (!result || result.ok === false || ("enabled" in body ? result.enabled !== body.enabled : result.ok !== true))
        throw new Error("Storage could not confirm the change. Check the setting and try again.");
      for (const el of fields) {
        el.dataset.saved = lhInputValue(el);
        if (el.id === "lh_nodedown") el.dataset.was = body.node_down;
        STATE.settingsDirty?.delete("lh:" + el.id);
        saved++;
      }
    }
  } catch (error) {
    if (saved) {
      settingsDirtyPaint();
      throw new Error(`${saved} storage ${saved === 1 ? "change saved" : "changes saved"}. Check the remaining settings. ${error.message}`);
    }
    throw error;
  } finally {
    controls.forEach(el => { el.disabled = false; });
  }
  if (edits.length === 1 && edits[0].id === "lh_cleanup")
    return edits[0].checked ? "Automatic cleanup enabled" : "Automatic cleanup disabled";
  return "Storage settings saved";
};

// Node only (tests): the same names, for require(). The browser has no `module`.
if (typeof module === "object" && module.exports) module.exports = {
  lhLevel, lhShort, lhNodeRows, lhLargest, lhSettingsPaint, lhWaitWords, lhNodeDownChoice, lhInputValue
};
