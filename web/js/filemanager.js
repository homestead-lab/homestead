/* A volume's files, as a file manager: two panes, each on a volume, with
   what a file manager does - folders, upload, download (a folder as a zip),
   rename, delete, permissions and owners - and copy or move to the other
   pane, between volumes too. On a phone the panes are two tabs.

   Each volume is read through a short-lived helper pod that mounts it
   (homestead_files.py). It goes a minute after it was last used: working
   here keeps it, and the next action after a pause starts it again. Closing
   stops every helper this opened and waits until each has gone. */

const FM = { panes: [], active: 0, open: false, volumes: [], volumesUnread: "", lastSeen: 0, editing: null, busy: "" };
const FM_CHUNK = 3 * 1024 * 1024;

function fmHeaders() {
  const headers = { "Content-Type": "application/json" };
  const cluster = window.fleetHeld?.() || window.FLEET?.view?.self;
  if (cluster) headers["X-Homestead-Cluster"] = cluster;
  return headers;
}
// Work of several requests reads its headers once, before the first: it stays on its
// cluster when the page is left meanwhile.
const fmPost = (path, body, headers = fmHeaders()) => api(path, { method: "POST", headers, body: JSON.stringify(body) });
const fmGet = (path, headers = fmHeaders()) => api(path, { keep: true, headers });
const fmQuery = (pane, extra = {}) => new URLSearchParams({ namespace: pane.namespace, pvc: pane.pvc, ...extra }).toString();
const fmJoin = (folder, name) => (folder ? `${folder}/${name}` : name);
const fmOther = () => FM.panes[1 - FM.active];

/* rwxr-xr-x from 755. */
function fmMode(octal) {
  const digits = String(octal || "").padStart(3, "0").slice(-3);
  return [...digits].map(d => ["r", "w", "x"].map((c, i) => (+d & (4 >> i) ? c : "-")).join("")).join("");
}
function fmWhen(seconds) {
  if (!seconds) return "";
  return fmtAt(seconds);
}

// An earlier year's full timestamp overflows the Modified column. Keep
// the exact local time on hover and in the side-by-side restore review.
function fmModified(seconds) {
  if (!seconds) return "";
  const short = fmtAt(seconds, {compact:true}), full = fmWhen(seconds);
  return short === full ? full : `<time title="${esc(full)}">${esc(short)}</time>`;
}

/* The helper opens a volume on the node it is attached to, beside the app
   using it; a shared (ReadWriteMany) one opens anywhere. Only a
   ReadWriteOncePod claim, which one pod alone may mount, needs the app
   stopped first. */
function filesInUseQuestion(pvc, attached, modes = []) {
  if (!attached || modes.includes("ReadWriteMany")) return null;
  if (modes.includes("ReadWriteOncePod")) return { title: "Browse files in use", ok: "Try anyway",
    message: `${pvc} can be used by only one app copy at a time, and an app is using it.\n\nStop the app first, or the file browser cannot start.` };
  return { title: "Browse files in use", ok: "Open files",
    message: `An app is using ${pvc}. It can be browsed while the app runs, and changes affect its live files.` };
}
window.fileManager = async (namespace, pvc, attached, modes = []) => {
  await fileManagerDismiss();
  modal(`Files · ${pvc}`, `<div class="empty"><span class="spin2"></span>Opening ${esc(pvc)}</div>`, true, "volume-files");
  const question = filesInUseQuestion(pvc, attached, modes);
  if (question && !(await ask(question.message, { title: question.title, ok: question.ok }))) {
    closeModal();
    return;
  }
  await fmStart([fmPane(namespace, pvc), fmPane(namespace, pvc)]);
};

/* A snapshot, opened from Data protection: its read-only copy on the left
   (snapshot-files.js prepared it; closing here ends that session), the live
   volume it was taken from on the right, to restore into. */
window.fileManagerSnapshot = async state => {
  await fileManagerDismiss();
  const source = state.source || {};
  modal(`Files · ${source.claim} · snapshot`, `<div class="empty"><span class="spin2"></span>Opening ${esc(source.snapshot)}</div>`, true, "volume-files");
  const snapshot = { session: state.session, namespace: state.namespace, name: source.snapshot, taken: source.created, endsAt: state.expires };
  await fmStart([fmPane(state.namespace, source.claim, { snapshot }), fmPane(state.namespace, source.claim)]);
};

const fmPane = (namespace, pvc, extra = {}) => ({ namespace, pvc, path: "", listing: null, selected: new Set(), state: "starting", ...extra });

async function fmStart(panes) {
  // Closing goes to the cluster this opened on, even if the selection changes.
  // The volumes offered are this opening's, read below; none from an earlier one.
  // Each opening reads its own: an earlier one's slow answer is dropped.
  const opening = (FM.opening || 0) + 1;
  Object.assign(FM, { open: true, opening, active: 0, editing: null, busy: "", lastSeen: Date.now(), headers: fmHeaders(), panes, volumes: [], volumesUnread: "" });
  $("#mbody").innerHTML = `<div class="fm" id="fm">${fmShellHtml()}</div>`;
  fmBindActivity();
  fmGet("/api/volumes").then(rows => {
    if (FM.opening !== opening) return;
    FM.volumes = (rows || []).filter(v => v.pvc_name || v.name).map(v => ({ namespace: v.namespace || "lab", pvc: v.pvc_name || v.name, attached: v.state === "attached" }));
    FM.volumesUnread = "";
    fmPaint();
  }).catch(e => {
    if (FM.opening !== opening) return;
    // Unread volumes are said in the picker, not an older list (#620).
    FM.volumes = []; FM.volumesUnread = e.message;
    fmPaint();
  });
  await Promise.all([fmLoad(0), fmLoad(1)]);
}

function fmShellHtml() {
  return `<div class="fm-tabs" role="tablist">${[0, 1].map(i => `<button type="button" role="tab" id="fm_tab${i}" onclick="fmFocus(${i})"></button>`).join("")}</div>
    <div class="fm-panes">${[0, 1].map(i => `<section class="fm-pane" id="fm_pane${i}" onpointerdown="fmFocus(${i}, true)"></section>`).join("")}</div>
    <div class="fm-panel" id="fm_panel" hidden></div>
    <div class="fm-actions" id="fm_actions"></div>
    <div class="fm-foot"><span class="dim xs" id="fm_status">A small helper opens each volume, and stops a minute after the last action.</span>
      <button class="btn" data-dialog-dismiss="true" onclick="fmClose()">Close</button></div>`;
}

async function fmLoad(index, path) {
  const pane = FM.panes[index];
  if (!pane) return;
  if (path !== undefined) pane.path = path;
  pane.state = pane.listing ? "loading" : "starting";
  fmPaintPane(index);
  try {
    const listing = await (pane.snapshot
      ? fmGet(`/api/snapshot-files/list?${new URLSearchParams({ namespace: pane.snapshot.namespace, session: pane.snapshot.session, path: pane.path })}`)
      : fmGet(`/api/files/entries?${fmQuery(pane, { path: pane.path })}`));
    if (!FM.open || FM.panes[index] !== pane) return;
    Object.assign(pane, { listing, path: listing.path || "", state: "ready", error: "" });
    pane.selected = new Set([...pane.selected].filter(name => listing.entries.some(e => e.name === name)));
  } catch (e) {
    if (!FM.open || FM.panes[index] !== pane) return;
    Object.assign(pane, { state: "error", error: e.message });
  }
  fmPaint();
}

function fmPaint() {
  if (!$("#fm")) return;
  [0, 1].forEach(fmPaintPane);
  fmPaintActions();
  if (window.applyRole) applyRole();
}

function fmVolumeOptions(pane) {
  const known = FM.volumes.some(v => v.namespace === pane.namespace && v.pvc === pane.pvc)
    ? FM.volumes : [{ namespace: pane.namespace, pvc: pane.pvc }, ...FM.volumes];
  const unread = FM.volumesUnread ? `<option disabled>The other volumes could not be read. ${esc(FM.volumesUnread)}</option>` : "";
  return unread + known.map(v => `<option value="${esc(v.namespace + "/" + v.pvc)}" ${v.namespace === pane.namespace && v.pvc === pane.pvc ? "selected" : ""}>${esc(v.pvc)}${v.namespace !== "lab" ? ` · ${esc(v.namespace)}` : ""}${v.attached ? " · in use" : ""}</option>`).join("");
}

function fmPaintPane(index) {
  const pane = FM.panes[index], host = $(`#fm_pane${index}`), tab = $(`#fm_tab${index}`);
  if (!pane || !host) return;
  host.classList.toggle("active", FM.active === index);
  if (tab) {
    tab.classList.toggle("on", FM.active === index);
    tab.setAttribute("aria-selected", String(FM.active === index));
    tab.textContent = `${index ? "Right" : "Left"} · ${pane.snapshot ? `snapshot ${pane.snapshot.name}` : pane.pvc}`;
  }
  const parts = (pane.path || "").split("/").filter(Boolean);
  const crumbs = [`<button type="button" class="linkish" onclick="fmLoad(${index}, '')">${esc(pane.snapshot ? pane.snapshot.name : pane.pvc)}</button>`,
    ...parts.map((part, i) => `<span class="dim">/</span><button type="button" class="linkish" onclick="fmLoad(${index}, ${jsq(parts.slice(0, i + 1).join("/"))})">${esc(part)}</button>`)].join("");
  const entries = pane.listing?.entries || [];
  const all = entries.length && entries.every(e => pane.selected.has(e.name));
  const body = pane.state === "error"
    ? `<div class="fm-empty"><b>${esc(pane.error)}</b><br>${UI.button("Try again", `fmLoad(${index})`)}</div>`
    : !pane.listing
    ? `<div class="fm-empty"><span class="spin2"></span> opening ${esc(pane.pvc)}…</div>`
    : `<div class="fm-list" role="grid" aria-label="Files in ${esc(pane.pvc)}">
        <div class="fm-row fm-headrow"><label class="fm-check"><input type="checkbox" ${all ? "checked" : ""} aria-label="Select all" onchange="fmSelectAll(${index}, this.checked)"></label>
          <span>Name</span><span class="fm-size">Size</span><span class="fm-perm">Permissions</span><span class="fm-own">Owner</span><span class="fm-when">Modified</span></div>
        ${pane.path ? `<div class="fm-row fm-up" onclick="fmLoad(${index}, ${jsq(parts.slice(0, -1).join("/"))})"><span></span><span class="fm-name">↩ ..</span><span class="dim xs">up one level</span></div>` : ""}
        ${entries.map(e => `<div class="fm-row ${pane.selected.has(e.name) ? "on" : ""}" data-name="${esc(e.name)}"
            onclick="fmClick(event, ${index}, ${jsq(e.name)})" ondblclick="fmOpen(${index}, ${jsq(e.name)})">
          <label class="fm-check" onclick="event.stopPropagation()"><input type="checkbox" ${pane.selected.has(e.name) ? "checked" : ""} aria-label="Select ${esc(e.name)}" onchange="fmToggle(${index}, ${jsq(e.name)}, this.checked)"></label>
          <span class="fm-name"><span class="fm-icon">${e.kind === "dir" ? "▸" : e.kind === "link" ? "↪" : "·"}</span>${e.kind === "dir"
            ? `<button type="button" class="linkish" onclick="event.stopPropagation();fmOpen(${index}, ${jsq(e.name)})">${esc(e.name)}</button>` : `<span>${esc(e.name)}</span>`}</span>
          <span class="fm-size dim xs">${e.kind === "dir" ? "folder" : fileSize(e.size)}</span>
          <span class="fm-perm mono xs" title="${esc(e.mode)}">${fmMode(e.mode)}</span>
          <span class="fm-own xs">${esc(e.user ?? e.uid)}:${esc(e.group ?? e.gid)}</span>
          <span class="fm-when dim xs">${fmModified(e.modified)}</span></div>`).join("") || '<div class="fm-empty dim">This folder is empty.</div>'}
      </div>${pane.listing.truncated ? '<div class="dim xs">Only the first 500 entries are listed.</div>' : ""}`;
  // A snapshot pane names its snapshot instead of offering other volumes, and
  // has no way to change anything: its write tools are not drawn at all.
  const snap = pane.snapshot;
  host.innerHTML = `<div class="fm-panehead">
      ${snap
        ? `<span class="fm-snaptitle"><b>${esc(fmSnapshotTitle(snap))}</b> <span class="dim xs">read-only${snap.endsAt ? ` · open until ${esc(fmtAt(snap.endsAt))}` : ""}</span></span>`
        : `<select aria-label="Volume in this pane" onchange="fmVolume(${index}, this.value)">${fmVolumeOptions(pane)}</select>`}
      <span class="fm-state ${pane.state}">${pane.state === "ready" ? "" : pane.state === "error" ? "" : pane.state === "stopped" ? "helper stopped · it starts again at the next action" : "working…"}</span>
      <div class="fm-tools">
        ${snap ? "" : `<button type="button" class="iconbtn" title="New folder" aria-label="New folder" data-need="admin" onclick="fmNewFolder(${index})">${icon("plus")}</button>
        <label class="iconbtn" title="Upload files" aria-label="Upload files" data-need="admin">${icon("import")}<input type="file" multiple hidden onchange="fmUpload(${index}, this)"></label>`}
        <button type="button" class="iconbtn" title="Refresh" aria-label="Refresh this folder" onclick="fmLoad(${index})">${icon("refresh")}</button>
      </div></div>
    <div class="filecrumbs">${crumbs}</div>${body}`;
}

function fmSnapshotTitle(snap) {
  return `Snapshot · ${snap.name} · ${snap.taken ? fmtAt(snap.taken) : "Time unknown"}`;
}

function fmSelected(index = FM.active) {
  const pane = FM.panes[index];
  return (pane.listing?.entries || []).filter(e => pane.selected.has(e.name));
}

function fmPaintActions() {
  const host = $("#fm_actions");
  if (!host) return;
  const pane = FM.panes[FM.active], picked = fmSelected(), other = fmOther();
  const one = picked.length === 1 ? picked[0] : null;
  const across = other && !other.snapshot && (other.namespace !== pane.namespace || other.pvc !== pane.pvc || other.path !== pane.path);
  const to = other ? `${other.pvc}/${other.path}`.replace(/\/$/, "") : "";
  if (pane.snapshot) {
    host.innerHTML = picked.length ? `<span class="fm-count">${picked.length} selected</span>
        ${UI.button(picked.length === 1 && one.kind === "file" ? "Download" : "Download zip", "fmDownload()")}
        ${other && !other.snapshot ? UI.button(`Restore to ${to}`, "fmRestoreReview()", { kind: "pri", attrs: 'data-need="admin"' }) : ""}
        <button type="button" class="btn quiet" onclick="fmSelectAll(${FM.active}, false)">Clear</button>`
      : `<span class="dim xs">${FM.busy ? esc(FM.busy) : "Read-only. Select files to download, or to restore into the folder on the other side."}</span>`;
    return;
  }
  host.innerHTML = picked.length ? `<span class="fm-count">${picked.length} selected</span>
      ${UI.button(picked.length === 1 && one.kind === "file" ? "Download" : "Download zip", "fmDownload()")}
      ${one && one.editable ? UI.button("Edit", `fmEdit(${FM.active}, ${jsArg(one.name)})`, { attrs: 'data-need="admin"' }) : ""}
      ${one ? UI.button("Rename", "fmRename()", { attrs: 'data-need="admin"' }) : ""}
      ${UI.button("Permissions", "fmPermissions()", { attrs: 'data-need="admin"' })}
      ${across ? UI.button(`Copy → ${to}`, "fmTransfer(false)", { attrs: 'data-need="admin"' }) : ""}
      ${across ? UI.button(`Move → ${to}`, "fmTransfer(true)", { attrs: 'data-need="admin"' }) : ""}
      ${UI.button("Delete", "fmDelete()", { kind: "danger", attrs: 'data-need="admin"' })}
      <button type="button" class="btn quiet" onclick="fmSelectAll(${FM.active}, false)">Clear</button>`
    : `<span class="dim xs">${FM.busy ? esc(FM.busy) : "Select files to download, change or copy across. Double-click a folder or text file to open it."}</span>`;
}

window.fmFocus = (index, quiet = false) => {
  if (FM.active === index) return;
  FM.active = index;
  [0, 1].forEach(i => { $(`#fm_pane${i}`)?.classList.toggle("active", i === index); $(`#fm_tab${i}`)?.classList.toggle("on", i === index); });
  if (!quiet) fmPaint(); else fmPaintActions();
};
window.fmVolume = (index, value) => {
  const [namespace, ...rest] = String(value).split("/");
  Object.assign(FM.panes[index], { namespace, pvc: rest.join("/"), path: "", listing: null, selected: new Set() });
  fmLoad(index);
};
window.fmToggle = (index, name, on) => {
  const pane = FM.panes[index];
  on ? pane.selected.add(name) : pane.selected.delete(name);
  fmFocus(index, true);
  fmPaintPane(index); fmPaintActions();
};
window.fmSelectAll = (index, on) => {
  const pane = FM.panes[index];
  pane.selected = new Set(on ? (pane.listing?.entries || []).map(e => e.name) : []);
  fmFocus(index, true);
  fmPaintPane(index); fmPaintActions();
};
window.fmClick = (event, index, name) => {
  const pane = FM.panes[index];
  if (event.ctrlKey || event.metaKey) return fmToggle(index, name, !pane.selected.has(name));
  pane.selected = new Set([name]);
  fmFocus(index, true);
  fmPaintPane(index); fmPaintActions();
};
window.fmOpen = (index, name) => {
  const pane = FM.panes[index], entry = (pane.listing?.entries || []).find(e => e.name === name);
  if (!entry) return;
  if (entry.kind === "dir") { pane.selected = new Set(); return fmLoad(index, fmJoin(pane.path, name)); }
  if (entry.editable) return fmEdit(index, name);
};

/* ---- the operations */
async function fmDo(label, work, refresh = [FM.active]) {
  FM.busy = label; fmPaintActions();
  try { await work(); }
  catch (e) { toast(e.message, "bad"); }
  finally {
    FM.busy = "";
    if (FM.open) await Promise.all([...new Set(refresh)].map(i => fmLoad(i)));
  }
}
const fmTarget = () => { const pane = FM.panes[FM.active]; return { namespace: pane.namespace, pvc: pane.pvc }; };
const fmPaths = () => { const pane = FM.panes[FM.active]; return fmSelected().map(e => fmJoin(pane.path, e.name)); };
const fmSameVolume = (a, b) => !a.snapshot && !b.snapshot && a.namespace === b.namespace && a.pvc === b.pvc;
const fmBoth = () => [FM.active, ...(fmSameVolume(FM.panes[0], FM.panes[1]) ? [1 - FM.active] : [])];

window.fmNewFolder = async index => {
  fmFocus(index, true);
  const pane = FM.panes[index];
  fmPanel(`<div class="f"><label>New folder in ${esc(pane.pvc)}/${esc(pane.path)}</label><input id="fm_name" placeholder="Folder name" autocomplete="off"></div>
    ${UI.actions(`${UI.button("Create", "fmPanelGo()", { kind: "pri" })}${UI.button("Cancel", "fmPanel()", { attrs: 'data-dialog-dismiss="true"' })}`)}`, async () => {
    const name = $("#fm_name").value.trim();
    await fmPost("/api/files/folder", { ...fmTarget(), path: pane.path, name });
  });
};
window.fmRename = () => {
  const [entry] = fmSelected(), pane = FM.panes[FM.active];
  fmPanel(`<div class="f"><label>Rename ${esc(entry.name)}</label><input id="fm_name" value="${esc(entry.name)}" autocomplete="off"></div>
    ${UI.actions(`${UI.button("Rename", "fmPanelGo()", { kind: "pri" })}${UI.button("Cancel", "fmPanel()", { attrs: 'data-dialog-dismiss="true"' })}`)}`, async () => {
    await fmPost("/api/files/rename", { ...fmTarget(), path: fmJoin(pane.path, entry.name), name: $("#fm_name").value.trim() });
    pane.selected = new Set([$("#fm_name").value.trim()]);
  }, fmBoth());
  const input = $("#fm_name"); input?.setSelectionRange(0, entry.name.lastIndexOf(".") > 0 ? entry.name.lastIndexOf(".") : entry.name.length);
};
window.fmDelete = async () => {
  const picked = fmSelected();
  const what = picked.length === 1 ? picked[0].name : `${picked.length} entries`;
  const folders = picked.filter(e => e.kind === "dir").length;
  if (!(await ask(`Delete ${what}${folders ? `, with everything in ${folders === 1 ? "that folder" : "those folders"}` : ""}? This cannot be undone.`, { title: "Delete files", ok: "Delete files", danger: true }))) return;
  const paths = fmPaths();
  fmDo(`Deleting ${what}…`, async () => {
    await fmPost("/api/files/delete", { ...fmTarget(), paths });
    FM.panes[FM.active].selected = new Set();
  }, fmBoth());
};

/* Permissions: octal and the nine boxes kept in step, and an owner. */
window.fmPermissions = () => {
  const picked = fmSelected(), first = picked[0];
  const mode = String(first.mode || "644").padStart(3, "0").slice(-3);
  const boxes = ["Owner", "Group", "Others"].map((who, i) => `<div class="fm-permrow"><span>${who}</span>${["read", "write", "run"].map((what, j) =>
    `<label class="fm-bit"><input type="checkbox" data-bit="${i}${j}" ${+mode[i] & (4 >> j) ? "checked" : ""} onchange="fmModeFromBoxes()"> ${what}</label>`).join("")}</div>`).join("");
  const folders = picked.some(e => e.kind === "dir");
  fmPanel(`<div class="fm-perms">
      ${UI.section(`Permissions${picked.length > 1 ? ` · ${picked.length} entries` : ` · ${esc(first.name)}`}`, `${boxes}
        <div class="f"><label>As a number</label><input id="fm_mode" class="mono" value="${esc(mode)}" inputmode="numeric" maxlength="4" oninput="fmBoxesFromMode()"></div>`)}
      ${UI.section("Owner", `<div class="f2"><div class="f"><label>User (UID)</label><input id="fm_uid" type="number" min="0" value="${esc(first.uid ?? "")}"></div>
          <div class="f"><label>Group (GID)</label><input id="fm_gid" type="number" min="0" value="${esc(first.gid ?? "")}"></div></div>
        <div class="dim xs">Now ${esc(first.user)}:${esc(first.group)}. Containers usually run as a numbered user. Fix ownership, on the volume, finds the user its app runs as.</div>`)}</div>
    ${folders ? `<label class="switch"><input type="checkbox" id="fm_recursive"> <span>Also everything inside the folders</span></label>` : ""}
    ${UI.actions(`${UI.button("Apply", "fmPanelGo()", { kind: "pri" })}${UI.button("Cancel", "fmPanel()", { attrs: 'data-dialog-dismiss="true"' })}`)}`, async () => {
    const recursive = !!$("#fm_recursive")?.checked, paths = fmPaths(), target = fmTarget(), headers = fmHeaders();
    const newMode = $("#fm_mode").value.trim(), uid = $("#fm_uid").value.trim(), gid = $("#fm_gid").value.trim();
    if (newMode !== mode || recursive) await fmPost("/api/files/mode", { ...target, paths, mode: newMode, recursive }, headers);
    if (uid !== String(first.uid ?? "") || gid !== String(first.gid ?? "") || (recursive && uid)) {
      await fmPost("/api/files/owner", { ...target, paths, uid, gid, recursive }, headers);
    }
  }, fmBoth());
};
window.fmModeFromBoxes = () => {
  const digits = [0, 1, 2].map(i => [0, 1, 2].reduce((sum, j) => sum + ($(`#fm_panel [data-bit="${i}${j}"]`)?.checked ? 4 >> j : 0), 0));
  const input = $("#fm_mode"), special = input.value.length === 4 ? input.value[0] : "";
  input.value = special + digits.join("");
};
window.fmBoxesFromMode = () => {
  const value = $("#fm_mode").value.trim();
  if (!/^[0-7]{3,4}$/.test(value)) return;
  const mode = value.slice(-3);
  [0, 1, 2].forEach(i => [0, 1, 2].forEach(j => { const box = $(`#fm_panel [data-bit="${i}${j}"]`); if (box) box.checked = !!(+mode[i] & (4 >> j)); }));
};

/* A small form under the panes, for the operations that ask something. */
let FM_PANEL = null;
window.fmPanel = (html, go, refresh) => {
  const host = $("#fm_panel");
  if (!host) return;
  FM_PANEL = html ? { go, refresh } : null;
  host.hidden = !html;
  host.innerHTML = html || "";
  host.querySelector("input")?.focus();
  host.onkeydown = event => { if (event.key === "Enter" && event.target.tagName === "INPUT") { event.preventDefault(); fmPanelGo(); } };
};
window.fmPanelGo = () => {
  const panel = FM_PANEL;
  if (!panel) return;
  fmDo("Working…", async () => { await panel.go(); fmPanel(); }, panel.refresh || [FM.active]);
};

/* Download: a file as it is, a folder or several as a zip, through the
   browser's own download so a large one never sits in this page. */
window.fmDownload = () => {
  const pane = FM.panes[FM.active], snap = pane.snapshot;
  const query = new URLSearchParams(snap ? { namespace: snap.namespace, session: snap.session } : { namespace: pane.namespace, pvc: pane.pvc });
  fmPaths().forEach(path => query.append("path", path));
  const cluster = window.fleetHeld?.() || window.FLEET?.view?.self;
  if (cluster) query.set("hs_cluster", cluster);
  const link = Object.assign(document.createElement("a"), { href: `${snap ? "/api/snapshot-files/download" : "/api/files/download"}?${query}`, download: "" });
  document.body.appendChild(link); link.click(); link.remove();
  toast("Download started. A folder is zipped as it downloads.", "ok");
};

/* Upload: each file in pieces, in order; it appears only once whole. */
window.fmUpload = async (index, input) => {
  const files = [...(input.files || [])];
  input.value = "";
  if (!files.length) return;
  fmFocus(index, true);
  const pane = FM.panes[index], target = { namespace: pane.namespace, pvc: pane.pvc }, folder = pane.path;
  const taken = new Set((pane.listing?.entries || []).map(e => e.name));
  const clashes = files.filter(f => taken.has(f.name)).map(f => f.name);
  if (clashes.length && !(await ask(`${clashes.join(", ")} ${clashes.length === 1 ? "is" : "are"} already here. Replace ${clashes.length === 1 ? "it" : "them"}?`, { title: "Replace files", ok: "Replace files" }))) return;
  const total = files.reduce((sum, f) => sum + f.size, 0);
  let sent = 0;
  const headers = fmHeaders();
  fmDo("Uploading…", async () => {
    for (const file of files) {
      let token = "", offset = 0;
      do {
        const piece = file.slice(offset, offset + FM_CHUNK);
        const data = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
          reader.onerror = () => reject(new Error(`${file.name} could not be read`));
          reader.readAsDataURL(piece);
        });
        const final = offset + piece.size >= file.size;
        const answer = await fmPost("/api/files/upload", { ...target, path: folder, name: file.name, data, offset, final, token }, headers);
        token = answer.token; offset = answer.received; sent += piece.size;
        FM.busy = `Uploading ${file.name} · ${Math.round(sent * 100 / Math.max(1, total))}%`; fmPaintActions();
        fmTouch(true);
      } while (offset < file.size);
    }
    toast(`Uploaded ${files.length === 1 ? files[0].name : files.length + " files"}`, "ok");
  }, [index, ...(fmSameVolume(FM.panes[0], FM.panes[1]) ? [1 - index] : [])]);
};

/* Copy or move to the other pane's folder, between volumes too. */
window.fmTransfer = async move => {
  const from = { ...fmTarget(), path: FM.panes[FM.active].path }, other = fmOther();
  const to = { namespace: other.namespace, pvc: other.pvc, path: other.path };
  const paths = fmPaths(), what = paths.length === 1 ? paths[0].split("/").pop() : `${paths.length} entries`;
  if (move && !(await ask(`Move ${what} to ${to.pvc}/${to.path}? ${fmSameVolume(from, to) ? "" : "It is copied there first, and the originals are removed only once the copy is complete."}`, { title: "Move files", ok: "Move files" }))) return;
  const headers = fmHeaders();
  fmDo(`${move ? "Moving" : "Copying"} ${what}…`, async () => {
    const answer = await fmPost("/api/files/transfer", { from, to, paths, move }, headers);
    if (answer.done) return;
    let job = answer.job;
    // Closing now asks first: the server keeps both helpers until it ends.
    FM.copying = move ? "move" : "copy";
    try {
      while (job.status === "running") {
        await new Promise(resolve => setTimeout(resolve, 1500));
        if (!FM.open) return;
        job = await fmGet(`/api/files/transfer?id=${encodeURIComponent(job.id)}`, headers);
        FM.busy = `${move ? "Moving" : "Copying"} ${what} to ${to.pvc} · ${fileSize(job.bytes)}`; fmPaintActions();
        fmTouch(true);
      }
    } finally { FM.copying = ""; }
    if (job.status === "failed") throw new Error(job.error || "the copy did not finish");
    toast(`${move ? "Moved" : "Copied"} ${what} to ${to.pvc}`, "ok");
    FM.panes[FM.active].selected = new Set();
  }, [0, 1]);
};

/* Restore: from the snapshot pane into the folder open on the other side,
   after a review of what it adds and which live files it replaces. The run
   sends the review's token; if anything reviewed changed it answers with a
   fresh review instead of running. Nothing is deleted: folders merge. */
function fmRestoreBody() {
  const pane = FM.panes[FM.active], other = fmOther();
  return { namespace: pane.snapshot.namespace, session: pane.snapshot.session, folder: pane.path, paths: fmPaths(),
           target: { namespace: other.namespace, pvc: other.pvc, folder: other.path } };
}
function fmRestoreList(title, rows, line) {
  if (!rows.length) return "";
  const shown = rows.slice(0, 50).map(row => `<li>${line(row)}</li>`).join("");
  return `<div class="fm-restore-list"><b>${esc(title)}</b><ul>${shown}${rows.length > 50 ? `<li class="dim">and ${rows.length - 50} more</li>` : ""}</ul></div>`;
}
function fmRestoreHtml(plan, body, notice = "") {
  const to = `${body.target.pvc}/${body.target.folder}`.replace(/\/$/, "");
  const count = plan.adds.length + plan.replaces.length;
  const blockers = plan.blockers.length
    ? UI.callout("bad", "This restore cannot run yet", `<ul class="ui-list">${plan.blockers.map(b => `<li>${esc(b)}</li>`).join("")}</ul>`) : "";
  const lists = fmRestoreList("Replaces", plan.replaces, r => `<span class="mono">${esc(r.path)}</span> <span class="dim xs">now ${esc(fileSize(r.live.size))}, ${esc(fmWhen(r.live.modified))} → snapshot ${esc(fileSize(r.snapshot.size))}, ${esc(fmWhen(r.snapshot.modified))}</span>`)
    + fmRestoreList("Adds", plan.adds, path => `<span class="mono">${esc(path)}</span>`)
    + fmRestoreList("Skipped", plan.skipped, s => `<span class="mono">${esc(s.path)}</span> <span class="dim xs">${esc(s.why)}</span>`);
  const run = notice
    ? UI.button("Review again", "fmRestoreReview()", { kind: "pri", attrs: 'data-need="admin"' })
    : plan.ready ? UI.button(`Restore ${count} ${count === 1 ? "entry" : "entries"}`, "fmRestoreRun()", { kind: "pri", attrs: 'data-need="admin"' }) : "";
  return `${notice ? UI.callout("warn", notice) : ""}${UI.section(`Restore to ${to}`, `${UI.facts([
      ["Adds", esc(plan.adds.length)], ["Replaces", esc(plan.replaces.length)], ["Skipped", esc(plan.skipped.length)],
      ["Snapshot open until", esc(fmtAt(plan.session_ends_at))]])}
    ${plan.warning ? UI.callout("warn", "In use", `<p>${esc(plan.warning)}</p>`) : ""}${blockers}${lists}
    <p class="dim xs">Nothing in ${esc(to)} is deleted. Folders are merged, and files that are not in the snapshot are not changed.</p>`)}
    ${UI.actions(`${UI.button("Cancel", "fmPanel()", { attrs: 'data-dialog-dismiss="true"' })}${run}`)}`;
}
window.fmRestoreReview = async () => {
  const body = fmRestoreBody();
  FM.restore = { body, plan: null };
  fmPanel(`<div class="empty"><span class="spin2"></span>Checking what the restore would change…</div>`);
  try {
    const plan = await fmPost("/api/snapshot-files/restore/plan", body);
    if (FM.restore?.body !== body) return;
    FM.restore.plan = plan;
    fmPanel(fmRestoreHtml(plan, body));
  } catch (e) {
    fmPanel(`${UI.callout("bad", "The restore could not be reviewed", `<p>${esc(e.message)}</p>`)}${UI.actions(UI.button("Close", "fmPanel()", { attrs: 'data-dialog-dismiss="true"' }))}`);
  }
  if (window.applyRole) applyRole();
};
window.fmRestoreRun = async () => {
  const restore = FM.restore;
  if (!restore?.plan) return;
  const { body, plan } = restore, count = plan.adds.length + plan.replaces.length, what = `${count} ${count === 1 ? "entry" : "entries"}`;
  FM.restore = null;
  fmPanel();
  const headers = fmHeaders();
  let answer;
  try {
    answer = await fmPost("/api/snapshot-files/restore", { ...body, review_token: plan.review_token }, headers);
  } catch (e) {
    if (e.status === 409 && e.body?.plan) {
      FM.restore = { body, plan: e.body.plan };
      fmPanel(fmRestoreHtml(e.body.plan, body, e.body.error || e.message));
      if (window.applyRole) applyRole();
      return;
    }
    return toast(e.message, "bad");
  }
  FM.restoring = true;
  await fmDo(`Restoring ${what} from the snapshot…`, async () => {
    let job = answer.job;
    while (job.status === "running") {
      await new Promise(resolve => setTimeout(resolve, 1500));
      if (!FM.open) return;
      job = await fmGet(`/api/files/transfer?id=${encodeURIComponent(job.id)}`, headers);
      FM.busy = `${job.title || "Restoring"} · ${fileSize(job.bytes)}`; fmPaintActions();
      fmTouch(true);
    }
    if (job.status === "failed") throw new Error(job.error || "the restore did not finish");
    toast(`Restored ${what} into ${body.target.pvc}`, "ok");
  }, [0, 1]);
  FM.restoring = false;
};

/* Edit a text file in place, in the manager; Back returns to the panes. */
window.fmEdit = async (index, name) => {
  const pane = FM.panes[index], path = fmJoin(pane.path, name);
  let file;
  try { file = await fmGet(`/api/files/read?${fmQuery(pane, { path })}`); }
  catch (e) { return toast(e.message, "bad"); }
  FM.editing = { index, path, revision: file.revision, dirty: false, editor: null };
  $("#fm").innerHTML = `<div class="filecrumbs"><b>${esc(pane.pvc)}/${esc(path)}</b></div>
    <div class="between fileeditbar"><span class="dim xs">${fileSize(file.size)} · saving keeps the previous contents as <span class="mono">${esc(name)}.homestead-bak</span></span><span class="dim xs" id="fm_editstate"></span></div>
    <div id="fm_editor" class="fileeditor"></div>
    ${UI.actions(`<button class="btn pri" id="fm_save" data-need="admin" onclick="fmSave()">Save</button><button class="btn" data-dialog-dismiss="true" onclick="fmEditDone()">Back to files</button>`)}`;
  try {
    FM.editing.editor = await mountEditor($("#fm_editor"), file.content, path, {
      onChange: () => { FM.editing.dirty = true; const s = $("#fm_editstate"); if (s) s.textContent = "unsaved changes"; },
      onSave: () => fmSave(),
    });
  } catch (_) {
    $("#fm_editor").innerHTML = `<textarea id="fm_plain" class="mono fileeditor-plain" spellcheck="false"></textarea>`;
    $("#fm_plain").value = file.content;
    $("#fm_plain").oninput = () => { FM.editing.dirty = true; };
  }
  if (window.applyRole) applyRole();
};
window.fmSave = async (ignoreSyntax = false, headers = fmHeaders()) => {
  const editing = FM.editing, pane = FM.panes[editing.index];
  const content = editing.editor ? editing.editor.getValue() : $("#fm_plain").value;
  try {
    const result = await fmPost("/api/files/write", { namespace: pane.namespace, pvc: pane.pvc, path: editing.path, content, revision: editing.revision, ignore_syntax: ignoreSyntax }, headers);
    Object.assign(editing, { revision: result.revision, dirty: false });
    const state = $("#fm_editstate"); if (state) state.textContent = `saved ${fmtClock(Date.now())}`;
    toast(result.message || "Saved", "ok");
  } catch (e) {
    if (FM.open && /^(JSON is invalid|YAML cannot)/.test(e.message) && (await ask(`${e.message}\n\nSave it anyway?`, { title: "Save anyway?", ok: "Save anyway" }))) return fmSave(true, headers);
    toast(e.message, "bad");
  }
};
window.fmEditDone = async () => {
  if (FM.editing?.dirty && !(await ask("Discard unsaved changes?", { title: "Unsaved changes", ok: "Discard changes", danger: true }))) return;
  try { FM.editing?.editor?.getModel()?.dispose(); FM.editing?.editor?.dispose(); } catch (_) { /* already gone */ }
  const index = FM.editing?.index ?? 0;
  FM.editing = null;
  $("#fm").innerHTML = fmShellHtml();
  fmLoad(index);
  fmPaint();
};

/* Working here keeps the helpers; a minute without it lets them go. */
function fmTouch(force = false) {
  if (!FM.open) return;
  const now = Date.now();
  if (!force && now - FM.lastSeen < 15000) return;
  FM.lastSeen = now;
  const seen = new Set();
  FM.panes.forEach((pane, index) => {
    const key = `${pane.namespace}/${pane.pvc}`;
    if (pane.snapshot || seen.has(key) || pane.state === "error") return;
    seen.add(key);
    fmPost("/api/files/keepalive", { namespace: pane.namespace, pvc: pane.pvc }).then(answer => {
      if (!answer.running && pane.state === "ready") { pane.state = "stopped"; fmPaintPane(index); }
    }).catch(() => {});
  });
}
function fmBindActivity() {
  const host = $("#fm");
  if (!host || host.dataset.bound) return;
  host.dataset.bound = "1";
  ["pointerdown", "keydown", "wheel", "scroll", "touchstart"].forEach(kind => host.addEventListener(kind, () => fmTouch(), { passive: true, capture: true }));
}

/* Closing stops every helper this opened, and says when they have gone. A
   snapshot pane's session is ended too: its temporary copy is removed. */
async function fmRelease(keepalive = false) {
  if (!FM.open) return;
  FM.open = false;
  const seen = new Map();
  FM.panes.filter(pane => !pane.snapshot).forEach(pane => seen.set(`${pane.namespace}/${pane.pvc}`, pane));
  FM.panes.filter(pane => pane.snapshot).forEach(pane =>
    api("/api/snapshot-files/close", { method: "POST", headers: FM.headers || fmHeaders(), keepalive,
      body: JSON.stringify({ namespace: pane.snapshot.namespace, session: pane.snapshot.session }) })
      .catch(e => { if (!keepalive) toast(`The snapshot copy is removed when it expires. ${e.message}`, "warn"); }));
  const unasked = [];
  const answers = await Promise.all([...seen.values()].map(pane =>
    api("/api/files/close", { method: "POST", headers: FM.headers || fmHeaders(), keepalive, body: JSON.stringify({ namespace: pane.namespace, pvc: pane.pvc }) })
      .catch(e => { unasked.push(e.message); return { stopped: false, unasked: true }; })));
  const kept = answers.filter(answer => answer.busy).length;
  if (!keepalive && kept && !unasked.length) {
    // A copy, move or restore still runs through them: they stop on their own after it ends.
    toast(`Files closed. ${kept === 1 ? "A helper stays" : `${kept} helpers stay`} until the running copy or restore ends, and then ${kept === 1 ? "it stops" : "they stop"} on ${kept === 1 ? "its" : "their"} own.`, "ok");
    return;
  }
  const results = answers.map(answer => answer.stopped);
  if (!keepalive) {
    const left = results.filter(stopped => !stopped).length - unasked.length;
    // One that could not be asked is said as such: it stops on its own a minute after its last use.
    toast(unasked.length ? `Files closed. ${unasked.length === 1 ? "A helper" : `${unasked.length} helpers`} could not be told to stop (${unasked[0]}), and ${unasked.length === 1 ? "it stops" : "they stop"} automatically within a minute.`
      : left ? `Files closed. ${left === 1 ? "A helper is" : `${left} helpers are`} still stopping, and ${left === 1 ? "it is" : "they are"} removed within a minute.` : "Files closed. The volume is free for its app or VM.", left || unasked.length ? "warn" : "ok");
  }
}
window.fmClose = async () => {
  // The server keeps the snapshot and the helper until a restore ends.
  if (FM.restoring && !(await ask("A restore is still running. It finishes automatically, and the snapshot closes when it is done, but this page does not show when that happens.", { title: "Restore running", ok: "Close anyway" }))) return;
  if (FM.copying && !(await ask(`A ${FM.copying} is still running. It finishes automatically, but this page does not show when that happens.`, { title: FM.copying === "move" ? "Move running" : "Copy running", ok: "Close anyway" }))) return;
  if (FM.editing?.dirty && !(await ask("Discard unsaved changes?", { title: "Unsaved changes", ok: "Discard changes", danger: true }))) return;
  const closing = fmRelease();
  closeModal();
  await closing;
};
// Every way out of the dialog - the ×, Escape, another page - closes it too
// (core-modal.js calls this from modal, modalBack and closeModal).
window.fileManagerDismiss = (keepalive = false) => fmRelease(keepalive);
window.addEventListener?.("pagehide", () => { if (FM.open) fmRelease(true); });
