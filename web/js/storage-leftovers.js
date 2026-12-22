/* What storage leaves behind (#932), opened from Cluster Health.
   Released volumes: each one a Retain class kept after its claim was deleted,
   with the reviewed delete Homestead already has for it (an admin types the
   name there), or Remove old copy for the original a class change kept.
   Stale iSCSI sessions: a host's sessions to an instance-manager that is gone,
   with the commands that end them on the host. Homestead runs nothing here. */
let releasedVolumesShown = [], releasedVolumesFilter = null;

const leftoverGiB = bytes => { const g = (bytes || 0) / 1024 ** 3; return `${g >= 10 ? Math.round(g) : Math.round(g * 10) / 10} GiB`; };
const leftoverAge = at => { const t = Date.parse(at); return Number.isFinite(t) ? fmtAgo(Math.max(0, (Date.now() - t) / 1000)) : "—"; };

async function leftoverFacts(title) {
  try { return await api("/api/storage/leftovers"); }
  catch (e) { modal(title, UI.callout("bad", "The storage could not be read", esc(e.message)) + UI.actions(UI.cancel("Close"))); return null; }
}

// Of one app's claims (filter {namespace, claims}), or all of them.
const releasedOfApp = (rows, filter) => !filter ? rows
  : rows.filter(v => v.namespace === filter.namespace && (filter.claims || []).includes(v.claim));

async function releasedVolumesReview(filter = null) {
  const title = "Released volumes", facts = await leftoverFacts(title);
  if (!facts) return;
  const r = facts.released || {}, rows = releasedOfApp(r.volumes || [], filter);
  releasedVolumesShown = rows; releasedVolumesFilter = filter;
  if (r.state === "unknown") return modal(title, UI.callout("warn", "Released volumes could not be read", esc(r.error || "")) + UI.actions(UI.cancel("Close")));
  if (!rows.length) return modal(title, UI.empty("No Released volumes: every kept volume has a claim.") + UI.actions(UI.cancel("Close")));
  const n = rows.length, total = leftoverGiB(rows.reduce((sum, v) => sum + (v.allocated_bytes || 0), 0));
  // Each delete is asked for by its PV: when the claim name is in use
  // again, its review sets this volume beside the one the claim uses now.
  const action = (v, i) => v.old_copy
    ? UI.button("Remove old copy", `releasedVolumeDelete(${i})`, { kind: "danger", attrs: 'data-need="admin"' })
    : v.longhorn ? UI.button("Review delete", `releasedVolumeDelete(${i})`, { kind: "danger", attrs: 'data-need="admin"' })
    : '<span class="dim xs">Use the storage system\'s own tools</span>';
  const table = UI.table([{ label: "Volume" }, { label: "Class" }, { label: "Holds", className: "mono" }, { label: "Released" }, { label: "" }],
    rows.map((v, i) => [
      `${esc(v.namespace && v.claim ? `${v.namespace}/${v.claim}` : v.pv)}<span class="sub mono">${esc(v.pv)}${v.old_copy ? " · old copy of a class change" : ""}</span>` +
        (v.claim_reused ? '<span class="sub">Its claim name is in use again, by another volume</span>' : ""),
      esc(v.class || "—"),
      `${esc(v.size || "?")}${v.hosts?.length ? `<span class="sub">${esc(`${v.hosts.length} ${v.hosts.length === 1 ? "copy" : "copies"} · ${v.hosts.join(", ")}`)}</span>` : ""}`,
      esc(leftoverAge(v.released_at)), action(v, i)]));
  modal(title, UI.lead(esc(`${n} volume${n === 1 ? " was" : "s were"} kept after ${n === 1 ? "its claim was" : "their claims were"} deleted and hold${n === 1 ? "s" : ""} ${total}.`)) + table +
    UI.more("Why they are kept", "<p>Their class's reclaim policy is Retain, so Kubernetes keeps the data when a claim is deleted, and Longhorn keeps the whole size allocated on each host with a copy. Each delete opens its own review: it checks that nothing uses the volume and counts its snapshots and backups, and an admin types the name to confirm. External backups are kept.</p>") +
    UI.actions(UI.cancel("Close")), true);
}

async function releasedVolumeDelete(i) {
  const v = releasedVolumesShown[i];
  if (!v) return;
  // Its confirmation replaces this list; show the list again once it is done.
  if (v.old_copy) { await reclassRemoveOld(v.pv); return releasedVolumesReview(releasedVolumesFilter); }
  return volumeDelete({ name: v.longhorn, pvc_name: v.claim, namespace: v.namespace, pv: v.pv });
}

/* The per-app row (#932 follow-up): an app whose claim names old Released
   volumes still hold says so, with the space, on its card and its details.
   Read once with the Containers page; an unread list gives no row. */
let releasedVolumesKnown = [];
async function releasedVolumesLoad(signal) {
  try {
    const r = (await api("/api/storage/leftovers", { keep: true, home: true, signal, timeout:30000 }))?.released;
    releasedVolumesKnown = r?.state === "ok" ? (r.volumes || []).filter(v => v.longhorn || v.old_copy) : [];
  } catch { releasedVolumesKnown = []; }
  return releasedVolumesKnown;
}

function appReleasedRow(w, detail = false) {
  const claims = w.claims || [], rows = releasedOfApp(releasedVolumesKnown, { namespace: w.ns, claims });
  if (!rows.length) return "";
  const n = rows.length, held = leftoverGiB(rows.reduce((sum, v) => sum + (v.allocated_bytes || 0), 0));
  const run = n === 1 ? `releasedVolumeDeleteFor(${jsq(rows[0].namespace)},${jsq(rows[0].pv)})`
    : `releasedVolumesReview({namespace:${jsq(w.ns)},claims:${esc(JSON.stringify(claims))}})`;
  const text = esc(`${n} old volume${n === 1 ? "" : "s"} of ${n === 1 ? rows[0].claim : "its claims"} still hold${n === 1 ? "s" : ""} ${held}`);
  return `<${detail ? "b" : "div"} class="wreleased${detail ? "" : " dim xs"}">${detail ? text : `<span>${text}</span>`}
    <button type="button" class="linkish" onclick="${run}"${n === 1 ? ' data-need="admin"' : ""}>${n === 1 ? "Review delete" : "Review"}</button></${detail ? "b" : "div"}>`;
}

async function releasedVolumeDeleteFor(namespace, pv) {
  const v = releasedVolumesKnown.find(x => x.namespace === namespace && x.pv === pv);
  if (!v) return;
  if (v.old_copy) { await reclassRemoveOld(v.pv); await releasedVolumesLoad(); if (typeof STATE !== "undefined" && STATE.view === "workloads" && window.renderWorkloads) renderWorkloads(); return; }
  return volumeDelete({ name: v.longhorn, pvc_name: v.claim, namespace: v.namespace, pv: v.pv });
}

async function staleSessionsReview(node) {
  const title = `Stale iSCSI sessions · ${node}`, facts = await leftoverFacts(title);
  if (!facts) return;
  const sessions = (facts.iscsi?.hosts || []).find(h => h.node === node)?.sessions || [];
  if (!sessions.length) return modal(title, UI.empty(`No stale iSCSI sessions on ${node}.`) + UI.actions(UI.cancel("Close")));
  const n = sessions.length, portal = s => `${s.address}:${s.port || 3260}`;
  const table = UI.table([{ label: "Session", className: "mono" }, { label: "Volume" }, { label: "Was served from", className: "mono" }, { label: "Disks", className: "mono" }],
    sessions.map(s => [esc(s.sid), `${esc(s.claim ? `${s.namespace}/${s.claim}` : s.volume)}<span class="sub">${esc(s.state || "")}</span>`, esc(portal(s)), esc((s.disks || []).join(", ") || "—")]));
  const logout = sessions.map(s => `sudo iscsiadm -m session -r ${s.sid} -u`).join("\n");
  // The disks are found from the session as the host has it when this runs,
  // never from the names read earlier: once a session is gone, its disk name
  // can be a live volume's. One with a holder, a mount or a user is skipped.
  const force = sessions.flatMap(s => [
    `for b in /sys/class/iscsi_session/session${s.sid}/device/target*/*/block/*; do d=\${b##*/}; ` +
    `[ -e "$b" ] && [ -z "$(ls /sys/block/$d/holders)" ] && ! findmnt -S /dev/$d >/dev/null && ! sudo fuser -s /dev/$d && ` +
    `! sudo fuser -s /dev/longhorn/${s.volume} && echo 1 | sudo tee /sys/block/$d/device/delete; done`,
    `sudo iscsiadm -m node -T ${s.target} -p ${portal(s)} -o delete`]).join("\n");
  modal(title, UI.lead(esc(`${node} keeps ${n === 1 ? "a session" : `${n} sessions`} to a Longhorn instance-manager that is gone. Attaching ${n === 1 ? "this volume" : "these volumes"} on ${node} can fail in a loop until ${n === 1 ? "it ends" : "they end"}.`)) + table +
    UI.section("End them on the host", UI.steps([
      { title: `On ${node}, log ${n === 1 ? "it" : "them"} out`, detailHtml: `<pre>${esc(logout)}</pre>` },
      { title: "If that fails with exit code 32, remove the session's disks that nothing uses, then its record", detailHtml: `<pre>${esc(force)}</pre>` },
      { title: `Or restart ${node}`, detailHtml: esc("Drain it first from Hosts. The sessions end with the restart.") },
    ])) + UI.more("Why it happens", "<p>Longhorn serves a volume to the host from its instance-manager pod. When a host is lost while a volume's engine runs on it, the instance-manager is replaced, and the host keeps its session to the old address once it comes back. Only the engine that made a session logs it out, and that engine is gone.</p>") +
    UI.actions(UI.cancel("Close")), true);
}

let sharePlan = null, shareReviewNumber = 0;
async function shareRecoveryReview(volume) {
  const title = "Shared storage", serial = ++shareReviewNumber;
  sharePlan = null;
  if (!can("admin")) return modal(title, UI.lead("Ask a cluster administrator to check this volume before updating.") + UI.actions(UI.cancel("Close")));
  const again = UI.button("Check again", `shareRecoveryReview(${jsArg(volume)})`);
  const footer = (extra = "") => UI.actions(UI.cancel("Close") + again + extra);
  modal(title, UI.lead('<span id="shareReading" role="status">Checking the file server and live copies…</span>') + UI.actions(UI.cancel("Close")));
  try {
    const row = await api("/api/storage/share-recovery/review", {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({volume}), timeout:40000, keep:true});
    if (serial !== shareReviewNumber || !$("#shareReading")) return;
    const heading = UI.lead(`<b>${esc(row.label)}</b>${row.host ? " · " + esc(row.host) : ""}`);
    if (row.healthy) return modal(title, heading + UI.callout("ok", "Storage checks passed",
      "Longhorn reports a running file server and healthy copies. Check the original job before trying the update again.") + footer());
    const problem = UI.callout("warn", "New connections may fail", esc(row.reason || "Longhorn is still checking the copies."));
    if (!row.token) return modal(title, heading + problem + UI.lead(esc(row.blocked || "Wait for all copies to recover. Check Volumes for progress.")) + footer());
    sharePlan = row;
    modal(title, heading + problem +
      UI.section("Restart this file server", `<div>All ${esc(row.copies)} copies accept reads and writes. Only this volume’s file server will restart. The host stays on.</div>
        <div><b>Pause writes first.</b> Access may pause for ${esc(row.apps?.join(", ") || "apps using this volume")}. If Homestead disconnects, reopen it and check storage before retrying.</div>`) +
      UI.section("Before restarting", `<label><input type="checkbox" id="shareBackup" onchange="shareRecoveryReady()"> I verified a separate, current backup of this volume.</label>` +
        UI.typedConfirm({id:"shareConfirm", expect:row.label, oninput:"shareRecoveryReady()"})) +
      footer(UI.button("Restart file server", "shareRecoveryStart()", {kind:"danger", id:"shareStart", disabled:true})));
  } catch (error) {
    if (serial === shareReviewNumber && $("#shareReading")) modal(title, UI.callout("warn","Storage checks unavailable",esc(error.message)) + footer());
  }
}

function shareRecoveryReady() {
  const button = $("#shareStart");
  const ready = !!(sharePlan && button && $("#shareBackup")?.checked && typedConfirmMatches("shareConfirm"));
  if (button) button.disabled = !ready;
  return ready;
}

async function shareRecoveryStart() {
  if (!shareRecoveryReady()) return;
  const {volume, token, label} = sharePlan, serial = ++shareReviewNumber;
  sharePlan = null;
  $("#shareStart").disabled = true;
  modal("Shared storage", UI.lead('<span id="shareSending" role="status">Rechecking copies before restarting…</span>') + UI.actions(UI.cancel("Close")));
  let status;
  try {
    const result = await api("/api/storage/share-recovery", {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({volume, token, backup:true, confirm:label}), timeout:40000, keep:true});
    if (!result?.requested) throw new Error("No confirmation received.");
    status = UI.callout("warn", "Restart requested", "Wait for Longhorn to reconnect the volume, then check again before continuing the update.");
  } catch (error) {
    status = UI.callout("warn", "Check storage before retrying", esc(error.message) + " The restart may already be in progress.");
  }
  if (serial === shareReviewNumber && $("#shareSending")) modal("Shared storage", status + UI.actions(UI.cancel("Close") +
    UI.button("Check again", `shareRecoveryReview(${jsArg(volume)})`, {kind:"pri"})));
}

if (typeof window !== "undefined") Object.assign(window, { shareRecoveryReview, shareRecoveryReady, shareRecoveryStart,
  releasedVolumesReview, releasedVolumeDelete, staleSessionsReview,
  releasedVolumesLoad, appReleasedRow, releasedVolumeDeleteFor });
