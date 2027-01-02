/* Data protection — Longhorn recurring jobs, groups, snapshots, backups */

const TASK_ICON = {
  "snapshot": "◷", "snapshot-force-create": "◉", "snapshot-cleanup": "⌫",
  "snapshot-delete": "✕", "backup": "☁", "backup-force-create": "☁",
  "filesystem-trim": "⇅",
};

/* Ready-made protection: the jobs a sensible policy needs, made in one go.
   A plan's jobs are ordinary jobs afterwards, edited or deleted one by one. */
const PROTECT_PLANS = [
  { id: "snapshots", title: "Snapshots", blurb: "Losing the volume also loses its snapshots.",
    jobs: [{ name: "hourly-snapshot", task: "snapshot", cron: "0 * * * *", retain: 24, concurrency: 2 },
      { name: "daily-snapshot", task: "snapshot", cron: "0 2 * * *", retain: 7, concurrency: 2 }] },
  { id: "backups", title: "Snapshots and backups", blurb: "Backups survive cluster loss if stored elsewhere.",
    needsTarget: true,
    jobs: [{ name: "daily-snapshot", task: "snapshot", cron: "0 2 * * *", retain: 7, concurrency: 2 },
      { name: "daily-backup", task: "backup", cron: "30 2 * * *", retain: 14, concurrency: 1 },
      { name: "weekly-backup", task: "backup", cron: "0 3 * * 0", retain: 8, concurrency: 1 }] },
  // No trim job (#927): Longhorn's tries every volume in its groups and fails on
  // detached ones and VM disks, and one in default switches Homestead's own off.
  { id: "tidy", title: "Housekeeping", blurb: "Removes the snapshots Longhorn takes during rebuilds. Space freed by apps is given back by Homestead's weekly trim.",
    jobs: [{ name: "weekly-cleanup", task: "snapshot-cleanup", cron: "30 4 * * 6", retain: 0, concurrency: 1 }] },
];

/* where: what says why a run failed - Longhorn's own jobs by default. */
function lastRunText(j, where = "its pod's log in longhorn-system") {
  if (j.running) return UI.chip("running", "warn", { size: "slim" });
  if (!j.last_run) return '<span class="dim">not yet</span>';
  const ago = fmtAgo(Math.max(0, (Date.now() - Date.parse(j.last_run)) / 1000));
  return j.last_failed ? `${UI.chip("failed", "bad", { size: "slim", tip: `The last run did not finish. The reason is in ${where}.` })} <span class="dim xs">${esc(ago)}</span>`
    : `<span class="small">${esc(ago)}</span>`;
}

/* A backup has to be written somewhere, and where decides what it is good for:
   a bucket inside this cluster moves workloads to another cluster, and is no
   use at all as the only copy of anything. Both facts belong on screen. */
function objectStoreCard(store, target) {
  if (!store.deployed) {
    // A backup target of your own - a NAS, S3 - is somewhere for backups and
    // moves to go: its card says whether it is reachable, and Homestead's own
    // storage is only one way to have one (#346).
    if (target?.configured) return "";
    return `<div class="note between" style="margin-bottom:18px"><span>
      <b>No backup storage.</b> Longhorn stores volume backups in an S3 bucket, and none is set up.
      Backups, and moving an app to another cluster, cannot work until there is one.</span>
      <button class="btn sm pri" data-need="admin" onclick="objectStoreSetup()">Set up backup storage</button></div>`;
  }
  const pointed = store.longhorn?.pointed === true;
  const switching = ["pending", "applying"].includes(store.longhorn?.state);
  return `<div class="card flat" style="margin-bottom:18px">
    <div class="between node-section-head"><div><div class="ctitle">Backup storage</div>
      <div class="csub">An S3 server (RustFS) on a Longhorn volume, holding every backup this cluster writes</div></div>
      <div class="row">${UI.chip(store.ready ? "serving" : "starting", store.ready ? "ok" : "warn")}
        <button class="btn sm danger" data-need="admin" onclick="objectStoreRemove()">Remove</button></div></div>
    <div class="about-grid" style="margin-top:12px">
      <div><span>Endpoint</span><b class="mono">${esc(store.endpoint || "—")}</b></div>
      <div><span>Bucket</span><b class="mono">${esc(store.bucket)}</b></div>
      <div><span>Size</span><b>${store.size_gb ? store.size_gb + " GiB" : "—"}</b></div>
      <div><span>Longhorn target</span><b>${pointed ? "pointed here" : switching ? "switching" : "not pointed here"}</b></div>
    </div>
    ${pointed ? "" : `${UI.callout("warn", { html: `Longhorn is not using this backup storage.` }, `${store.longhorn?.endpoint ? `Its current backup address is <span class="mono">${esc(store.longhorn.endpoint)}</span>. ` : ""}
      ${esc(store.longhorn?.detail || "Backups are not stored here until the backup target is changed.")}
      ${switching ? '<div class="dim xs">Homestead keeps trying for up to ten minutes, even if this page is closed.</div>' : ""}
      <div class="row"><button class="btn sm" data-need="admin" onclick="objectStorePoint()">${switching || store.longhorn?.state === "failed" ? "Retry switching the backup target" : "Use it for backups"}</button>
        <button class="btn sm" data-need="admin" onclick="objectStoreSetup()">Storage settings</button></div>`, { attrs: 'style="margin-top:12px"' })}`}
    ${store.reachable_off_cluster ? "" : `<div class="note" style="margin-top:12px">
      <b>Only this cluster can read it.</b> The backup storage has no LAN address, so another cluster cannot
      restore from these backups. Give it a LAN address to move apps to other clusters.</div>`}
    <div class="note" style="margin-top:12px"><b>This does not protect against losing the cluster.</b> The backups are stored on the same disks they protect. They protect against a lost app or VM, or a failed upgrade,
      and allow an app or VM to be rebuilt on another cluster.</div>
  </div>`;
}

window.objectStoreSetup = () => {
  const store = STATE.data.objectStore || {};
  modal(store.deployed ? "Backup storage settings" : "Set up backup storage", `
  <p>Runs an S3 server (RustFS) on a volume and stores Longhorn's backups in it. Volume backups,
    and moving apps to another cluster, both use it.</p>
  <div class="f2"><div class="f"><label>Size (GiB) ${tip("Holds every volume backup this cluster keeps. Each backup stores only what changed, so this is usually much smaller than the volumes.")}</label>
    <input id="os_size" type="number" min="5" max="16384" value="${store.size_gb || 100}" ${store.deployed ? "disabled" : ""}></div>
    <div class="f"><label>LAN address ${tip("Other clusters read backups from this address. If it is empty, the backup storage uses Homestead's address with its own port. Give it a separate address to keep its traffic apart.")}</label>
      <input id="os_ip" type="text" class="mono" value="${esc(store.reachable_off_cluster && store.endpoint ? new URL(store.endpoint).hostname : "")}" placeholder="Homestead's shared address" data-ipam></div>
    <div class="f"><label>Port ${tip("The port of the backup storage. Choose another if an app on that address already uses 9000. The next port is used for its console.")}</label>
      <input id="os_port" type="number" min="1" max="65534" value="${store.port || 9000}" class="mono"></div></div>
  <div class="note"><b>Keep another backup elsewhere.</b> This backup storage uses the cluster’s own disks. Use it for moving apps, not as the only copy.</div>
  ${UI.actions(`<button class="btn pri" data-need="admin" onclick="objectStoreDeploy()">${store.deployed ? "Save storage settings" : "Set up backup storage"}</button>
    <button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>`)}`);
};

window.objectStoreDeploy = async () => {
  const body = { size_gb: +$("#os_size").value || 100, lb_ip: $("#os_ip").value.trim(), port: +($("#os_port")?.value || 0) || undefined };
  try {
    const result = await api("/api/objectstore/deploy", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    toast(result.longhorn?.detail || `backup storage is starting at ${result.endpoint}`, "ok");
    closeModal(); resetPaint(); viewProtect();
  } catch (e) { toast(e.message, "bad"); }
};

window.objectStorePoint = async () => {
  try {
    const result = await api("/api/objectstore/longhorn", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: "{}" });
    toast(result.detail || "Backup target change requested", result.pending ? "info" : "ok");
    resetPaint(); viewProtect();
  } catch (e) { toast(e.message, "bad"); }
};

window.objectStoreRemove = async () => {
  if (!(await ask("Remove the backup storage?" + String.fromCharCode(10, 10)
      + "The volume holding the backups is kept, so this can be undone.",
      { title: "Remove backup storage", ok: "Remove backup storage", danger: true }))) return;
  try {
    const result = await api("/api/objectstore/remove", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ keep_data: true }) });
    toast(result.detail || "backup storage removed", "ok");
    resetPaint(); viewProtect();
  } catch (e) { toast(e.message, "bad"); }
};

/* The page is drawn when Longhorn's overview answers, not once every read has
   (#705). Backup storage and the list of backups fill their own places when
   their reads return, morphed in as Restore tests are. A refresh keeps their
   last answers on screen until the new ones arrive; another visit starts
   afresh; a load overtaken by a newer one fills nothing. */
let protectLoad = { id: 0, token: null, parts: {} };

/* The summary line again, once the restore tests it names are read. */
function protectLinePaint() {
  const line = document.querySelector("#views .phead > div:first-child > p");
  if (line && STATE.data.lh && protectSection() === "volumes") line.innerHTML = protectSummary(STATE.data.lh, { q: PROTECT_FILTER.q });
}

/* The page's sections (Nov 2026 mockup), each a tab in the top bar
   (router.js TABS.protect): whether each volume can be restored, the
   schedules, the restore tests, and where backups go with the groups and
   housekeeping. One loader draws whichever is open. */
const PROTECT_SECTIONS = { protect: "volumes", "protect-schedules": "schedules", "protect-tests": "tests", "protect-settings": "settings" };
const protectSection = () => PROTECT_SECTIONS[STATE.view] || "volumes";

async function viewProtect() {
  if (platformLacks("longhorn", "Data protection")) return;
  // Links from before the sections still land where they meant.
  const hash = typeof location === "object" ? location.hash || "" : "";
  if (STATE.view === "protect" && (hash === "#housekeeping" || hash === "#restore-tests")) return go(hash === "#housekeeping" ? "protect-settings" : "protect-tests");
  const section = protectSection();
  const token = window.NAV_TOKEN;
  const kept = protectLoad.token === token ? protectLoad.parts : {};
  const load = protectLoad = { id: protectLoad.id + 1, token, parts: { ...kept } };
  const current = () => protectLoad === load;
  let drawn = null;
  const fill = (id, html) => {
    const host = document.getElementById(id);
    if (!host) return;
    const next = host.cloneNode(false);
    next.innerHTML = html;
    enhanceActions(next);
    morph(host, next);
    loadAppIcons(host);
    if (window.applyRole) window.applyRole();
  };
  const part = (key, read, show) => read.then(answer => {
    load.parts[key] = answer;
    if (!current()) return;
    STATE.data[key === "objects" ? "objectStore" : "lhBackupVolumes"] = answer;
    if (drawn) show(drawn);
  });
  // Where each part is shown depends on the section: Volumes says where
  // backups go under its list and what was kept after a deletion; Settings
  // shows the backup storage and every backup on the target.
  const top = ({ d, tgt }) => section === "settings" ? protectStorage(d, load.parts.objects, tgt) : protectTop(d, load.parts.objects, tgt);
  const backupsPart = ({ tgt }) => section === "settings" ? protectBackups(load.parts.backups, tgt) : protectKept(load.parts.backups);
  const parts = [
    // Unread is not "not deployed": that would offer to set it up again (#620).
    part("objects", api("/api/objectstore").catch(e => ({ unread: e.message })), drawnNow => fill("protect-top", top(drawnNow))),
    // Unread is not "no backups on the target yet" (#620).
    part("backups", api("/api/lh/backupvolumes").catch(e => ({ unread: e.message })), drawnNow => fill("protect-backups", backupsPart(drawnNow))),
  ];
  const d = await api("/api/lh/overview");
  if (!current()) return;
  STATE.data.lh = d;
  protectFilterRead();
  const tgt = d.target || {};
  const actions = `${moreMenu([{ label: "Backup target", icon: "shield", run: "lhTarget()", need: "admin" }, { label: "Plans", icon: "clock", run: "lhPlans()", need: "operator" },
      { label: "New group", icon: "plus", run: "lhGroup()", need: "operator" }])}
    <button class="btn pri" data-need="operator" onclick="lhJob()">＋ New schedule</button>`;
  const shown = { d, tgt };
  paint(`${UI.pageHeader(`Data protection`, protectLine(section, d), actions)}${protectSectionBody(section, d, tgt, top(shown), backupsPart(shown))}`);
  drawn = shown;
  if (section === "volumes") { protectVolumesPaint(); loadRestoreTests(); loadPreviousVolumes(); }
  if (section === "tests") loadRestoreTests();
  if (section === "settings") { loadWeeklyTrim(); loadPreviousVolumes(); window.loadFsFreeze?.(); }
  // Settled when every part is on the page, as before, for whoever waits on it.
  await Promise.all(parts);
}

/* The header's line for each section. */
function protectLine(section, d) {
  if (section === "volumes") return protectSummary(d, { q: PROTECT_FILTER.q });
  if (section === "schedules") return d.jobs_unread ? "<b>The schedules could not be read.</b>" : `<b>${d.jobs.length} schedule${d.jobs.length === 1 ? "" : "s"}.</b> A volume follows the schedules of its groups.`;
  if (section === "tests") return "Each test restores an app's newest backups into a copy, checks that it starts, and removes it.";
  return "Where backups go, the groups that decide which schedules each volume follows, and housekeeping.";
}

/* Each section's body. `top` and `backups` are the parts filled in when their reads return. */
function protectSectionBody(section, d, tgt, top, backups) {
  if (section === "schedules") return `${protectClashes(d)}${protectSchedulesTable(d)}
    <p class="dim small protect-foot">A volume follows the schedules of its groups. A volume in no other group follows default. Groups are managed in Settings on this page.</p>`;
  if (section === "tests") return `<div id="restore-tests" class="restore-tests">${restoreTestsSection()}</div>`;
  if (section === "settings") return `<div id="protect-top">${top}</div>
  ${UI.section("Groups", `<div class="cardlist">${(d.group_rows || []).map(groupCard).join("")}</div>
    <p class="dim xs">Longhorn puts every volume without a group in <span class="mono">default</span>. Put volumes in a group to give them a schedule of their own.</p>`,
    '<button class="btn sm" data-need="operator" onclick="lhGroup()">＋ New group</button>')}
  <div id="housekeeping" class="housekeeping">${UI.section("Housekeeping", '<div class="empty small"><span class="spin2"></span> Reading the weekly trim settings…</div>')}</div>
  <div id="previous-volumes" class="restore-tests"></div>
  <div id="fs-freeze" class="restore-tests"></div>
  ${UI.section("Backups on the target", `<div id="protect-backups">${backups}</div>`)}`;
  return `<div id="pf_note"></div>
  <div class="card flat pad0"><div class="tblwrap"><table data-sort="protect" class="tbl stack protect-table"><thead><tr>
    <th>Volume</th><th>Protection</th><th>Last snapshot</th><th>Last backup</th><th data-nosort>Restore test</th><th data-nosort></th>
  </tr></thead><tbody id="pf_rows"></tbody></table></div></div>
  <div id="protect-backups">${backups}</div>
  <div id="protect-top">${top}</div>`;
}

/* Settings' first part: the backup target and backup storage, as cards. */
function protectStorage(d, objects, tgt) {
  const reading = objects === undefined;
  objects = objects || {};
  return `${d.jobs_unread ? UI.callout("warn", "Longhorn's snapshot and backup schedules could not be read", esc(d.jobs_unread)) : ""}
  ${UI.section("Backup target", `<div class="card flat">${tgt.configured ? `
      <div class="drow"><div class="dl">URL</div><div class="dv mono small">${esc(tgt.url)}</div></div>
      <div class="drow"><div class="dl">Status</div><div class="dv">${UI.chip(tgt.available ? "reachable" : "unavailable", tgt.available ? "ok" : "bad")}</div></div>
      ${tgt.reason ? `<div class="dim xs" style="margin-top:8px">${esc(tgt.reason)}</div>` : ""}
      ${tgt.secret_missing ? UI.callout("warn", "Its keys are missing.", `The Secret ${esc(tgt.secret)} is not in longhorn-system, so backups cannot sign in to the target.
        <button class="btn sm" data-need="admin" onclick="lhTarget()">Enter the keys</button>`) : ""}`
    : `<div class="note"><b>No backup target.</b> Snapshots work without one, because they are stored on the volume. <b>Backups need a destination</b>, such as an NFS share or an S3 bucket. Until one is set up, backup schedules fail.</div>`}</div>`,
    '<button class="btn sm" data-need="admin" onclick="lhTarget()">Change</button>')}
  ${reading ? UI.section("Backup storage", `<div class="empty small">Backup storage <span class="dim small">reading…</span></div>`)
    : objects.unread ? UI.section("Backup storage", UI.callout("warn", "Backup storage could not be read", esc(objects.unread)))
    : objectStoreCard(objects, tgt)}`;
}

/* The backups on the target. `backupVolumes` is undefined while they are still being read. */
function protectBackups(backupVolumes, tgt) {
  if (backupVolumes === undefined) return '<div class="empty small"><span class="spin2"></span> Reading the backups…</div>';
  return `${backupVolumes.unread ? UI.callout("warn", "The backups could not be read", esc(backupVolumes.unread))
  : backupVolumes.length ? `<div class="card flat pad0"><div class="tblwrap"><table data-sort="backupvols" class="tbl stack"><thead><tr>
    <th>Volume</th><th>Backups</th><th data-nosort>Last backup</th><th>Size</th><th></th></tr></thead><tbody>
    ${backupVolumes.map(b => `<tr>
      <td><b>${esc(b.pvc || b.name)}</b>${b.exists ? "" : ` ${UI.chip("volume deleted", "warn", { tip: "The volume was deleted. Its backups are the only remaining copy of its data." })}`}
        <div class="dim xs mono">${esc(b.name)}</div></td>
      <td class="mono">${b.count}</td>
      <td class="small dim">${fmtWhenHtml(b.last_backup_at)}</td>
      <td class="mono">${b.size_mb ? bytesText(b.size_mb * 1024 ** 2) : "—"}</td>
      <td data-actions>${actionBar([{ label: "Backups", run: `lhBackupList(${jsq(b.name)},${jsq(b.pvc || b.name)})` }])}</td></tr>`).join("")}
  </tbody></table></div></div>`
  : `<div class="empty">${tgt.configured ? "No backups on the target yet." : "No backup target, so no backups."}</div>`}`;
}

/* ---------------- the Volumes list, filtered (#345) ----------------
   The cards above lead here: Not covered, a group, never backed up. The
   filter is kept in the address, so a refresh, Back or a shared link keeps it. */
const PROTECT_FILTER = { show: "all", group: "", q: "" };
const PROTECT_SHOWS = [
  ["all", "All", () => true],
  // protected_by is null when the jobs could not be read (#927): neither covered nor not.
  ["uncovered", "Not covered", v => Array.isArray(v.protected_by) && !v.protected_by.length],
  ["protected", "Protected", v => (v.protected_by || []).length > 0],
  ["never", "Never backed up", v => !v.last_backup_at],
  // A detached volume reports robustness unknown while it rests; that is not unhealthy.
  ["unhealthy", "Unhealthy", v => ["degraded", "faulted"].includes(v.robustness) || (v.state === "attached" && v.robustness !== "healthy")],
  // What the summary line names: a volume whose protection needs a person (views-protect-volumes.js).
  ["attention", "Needing attention", v => !!protectProblem(v)],
];

function protectMatches(v, f = PROTECT_FILTER) {
  const show = (PROTECT_SHOWS.find(s => s[0] === f.show) || PROTECT_SHOWS[0])[2];
  const q = (f.q || "").toLowerCase();
  return show(v) && (!f.group || (v.groups || []).includes(f.group))
    && (!q || [v.pvc, v.name, v.namespace].some(x => String(x || "").toLowerCase().includes(q)));
}

function protectFilterRead() {
  try {
    const p = new URLSearchParams(location.search);
    PROTECT_FILTER.show = PROTECT_SHOWS.some(s => s[0] === p.get("show")) ? p.get("show") : "all";
    PROTECT_FILTER.group = p.get("group") || "";
  } catch (e) { /* the filter starts at All */ }
}

function protectFilterWrite() {
  try {
    const url = new URL(location.href);
    PROTECT_FILTER.show !== "all" ? url.searchParams.set("show", PROTECT_FILTER.show) : url.searchParams.delete("show");
    PROTECT_FILTER.group ? url.searchParams.set("group", PROTECT_FILTER.group) : url.searchParams.delete("group");
    history.replaceState(history.state, "", url);
  } catch (e) { /* the filter still applies */ }
}

/* A group, what is in it and what protects it. */
function groupCard(g) {
  const d = STATE.data.lh || {}, jobs = (d.jobs || []).filter(j => g.jobs.includes(j.name));
  const vols = (d.volumes || []).filter(v => g.volumes.includes(v.name));
  const guards = jobs.filter(j => /^(snapshot|backup)(-force-create)?$/.test(j.task));
  return `<div class="card flat wcard">
    <div class="between"><div style="min-width:0"><div style="font-weight:680">${esc(g.name)}
      ${g.name === "default" ? UI.chip("volumes with no other group", "info") : ""}</div>
      <div class="dim xs">${vols.length} volume${vols.length === 1 ? "" : "s"} · ${jobs.length} job${jobs.length === 1 ? "" : "s"}</div></div>
      ${UI.chip(guards.length ? "protected" : vols.length ? "no snapshots" : "empty", guards.length ? "ok" : vols.length ? "warn" : "neutral")}</div>
    <div class="small" style="margin-top:10px">${jobs.map(j => UI.chip(`${TASK_ICON[j.task] || "◷"} ${j.name}`, "neutral", { tip: CRON.describe(j.cron) })).join(" ")
      || '<span class="dim">no jobs cover it</span>'}</div>
    <div class="dim xs" style="margin-top:8px">${vols.slice(0, 8).map(v => esc(v.pvc || v.name)).join(", ")}${vols.length > 8 ? ` +${vols.length - 8}` : ""}</div>
    <div class="row wacts">
      <button class="btn sm" data-need="operator" onclick="lhGroup(${jsq(g.name)})">Edit</button>
      ${g.name === "default" ? "" : `<button class="btn sm danger" data-need="admin" onclick="lhGroupDel(${jsq(g.name)})">Delete</button>`}
    </div></div>`;
}

/* ---------------- job editor ---------------- */
/* How many volumes a group holds now, with their names on hover. */
function groupCount(name) {
  const d = STATE.data.lh || {}, row = (d.group_rows || []).find(g => g.name === name) || { volumes: [] };
  const names = row.volumes.map(n => ((d.volumes || []).find(v => v.name === n) || {}).pvc || n);
  return `<span class="dim xs" data-tip="${esc(names.join(", "))}">· ${names.length ? `${names.length} volume${names.length === 1 ? "" : "s"}` : "no volumes"}</span>`;
}
// The generation of the job the editor opened ("" for a new one): the server
// refuses to save over a job whose settings were changed, or that was deleted
// or made, since; the job running moves no generation (#621).
let LJ_GENERATION = null;
/* With the jobs unread, a new job or a plan could replace one of the same
   name unseen (#927): say so instead of opening the dialog. */
window.lhJob = (j) => {
  if (STATE.data?.lh?.jobs_unread) return toast("Longhorn's schedules could not be read, so a new schedule could replace an existing one without warning. Reload to try again.", "warn");
  const d = STATE.data.lh || { groups: ["default"], tasks: {} };
  LJ_GENERATION = !j ? "" : (j.generation ?? null);
  j = j || { name: "", task: "snapshot", cron: "0 2 * * *", retain: 7, concurrency: 1, groups: ["default"] };
  modal(j.name ? "Edit schedule · " + j.name : "New schedule", `
    <div class="f2">
      <div class="f"><label>Name</label><input type="text" id="lj_name" value="${esc(j.name)}"
        ${j.name ? "readonly" : ""} placeholder="daily-snapshot"></div>
      <div class="f"><label>Task</label><select id="lj_task" onchange="lhTaskChanged()">
        ${Object.entries(d.tasks || {}).map(([k, v]) =>
          `<option value="${esc(k)}" ${j.task === k ? "selected" : ""}>${esc(v)}</option>`).join("")}
      </select></div>
    </div>
    ${scheduleBuilder(j.cron)}
    <div class="f2">
      <div class="f" id="lj_retain_f"><label>Keep</label><input type="number" id="lj_retain" value="${esc(j.retain || 7)}" min="1" max="250">
        <div class="dim xs" style="margin-top:6px">How many to keep before the oldest is removed</div></div>
      <div class="f"><label>Volumes at a time ${tip("How many volumes this schedule works on at the same time.")}</label><input type="number" id="lj_conc" value="${esc(j.concurrency)}" min="1" max="10"></div>
    </div>
    <div class="f"><label>Groups this schedule covers</label>
      <div id="lj_groups">${(d.groups || ["default"]).map(g => `<label class="switch" style="margin:0 0 8px">
        <input type="checkbox" class="gk" value="${esc(g)}" ${j.groups.includes(g) ? "checked" : ""}>
        ${esc(g)} ${groupCount(g)}${g === "default" ? ` ${UI.chip("no other group", "info")}` : ""}</label>`).join("")}</div>
      <input type="text" id="lj_newgroup" placeholder="Or type a new group name" oninput="lhJobNewGroup()">
      <div class="dim xs" id="lj_newgroup_note" style="margin-top:6px"></div>
    </div>
    ${UI.actions(`<button class="btn pri" onclick="lhJobSave()">Save schedule</button>
      <button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>`)}
    <div class="note" style="margin-top:14px">Snapshots are stored on the volume and take
    almost no time. Backups are uploaded to the backup target, which must be set up. Without one,
    a backup schedule fails every time it runs.</div>`, true);
  scheduleChanged();
  lhTaskChanged();
};
/* A group typed in is made with the job, so nothing is in it yet. */
window.lhJobNewGroup = () => {
  const name = $("#lj_newgroup").value.trim();
  $("#lj_newgroup_note").textContent = name && !((STATE.data.lh || {}).groups || []).includes(name) ? "new · no volumes yet" : "";
};
/* Trims and cleanups keep nothing, so they have nothing to count. */
const KEEPS = task => /^(snapshot|backup)(-force-create|-delete)?$/.test(task);
window.lhTaskChanged = () => { $("#lj_retain_f").hidden = !KEEPS($("#lj_task").value); };

window.lhRun = async name => {
  try {
    await api("/api/lh/job/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }) });
    toast(`${name} started; follow it under Jobs`, "ok");
    setTimeout(() => { resetPaint(); viewProtect(); }, 1500);
  } catch (e) { toast(e.message, "bad"); }
};

/* A plan's jobs for one group. Those for default keep their plain names;
   another group's are named after it, so a plan for it never takes over the
   jobs protecting everything else. */
function planJobName(group, job) {
  return group === "default" ? job.name : `${group}-${job.name}`.slice(0, 40).replace(/-+$/, "");
}
function planList(group, chosen) {
  const d = STATE.data.lh || { jobs: [] };
  const existing = new Set((d.jobs || []).map(j => j.name));
  return PROTECT_PLANS.map(plan => `<label class="plan-card card flat"><input type="radio" name="lp_plan" value="${plan.id}" ${plan.id === chosen ? "checked" : ""}>
      <div><b>${esc(plan.title)}</b>${plan.needsTarget && !(d.target || {}).configured ? ` ${UI.chip("needs a backup target", "warn", { size: "slim" })}` : ""}
        <div class="dim small">${esc(plan.blurb)}</div>
        <div class="plan-jobs">${plan.jobs.map(j => { const name = planJobName(group, j); return UI.chip(`${name} · ${CRON.describe(j.cron)}${j.retain ? ` · keeps ${j.retain}` : ""}`, existing.has(name) ? "warn" : "neutral", { tip: existing.has(name) ? "replaces the job of this name" : "new job" }); }).join(" ")}</div></div></label>`).join("");
}
window.lhPlans = (group = "default") => {
  if (STATE.data?.lh?.jobs_unread) return toast("Longhorn's schedules could not be read, so a plan could replace an existing schedule without warning. Reload to try again.", "warn");
  const d = STATE.data.lh || { groups: ["default"], jobs: [] };
  modal("Protection plans", `${UI.lead("Choose schedules for a volume group. Schedules can change later.")}
    <div class="f"><label>Volumes it protects</label><select id="lp_group" onchange="lhPlanGroup()">${(d.groups || ["default"]).map(g =>
      `<option value="${esc(g)}" ${g === group ? "selected" : ""}>${esc(g)}${g === "default" ? " - volumes with no other group" : ""}</option>`).join("")}</select>
      <div class="dim xs" style="margin-top:6px"><a class="linkish" onclick="lhGroup()">Create a group</a></div></div>
    <div class="plan-list" id="lp_list">${planList(group, "snapshots")}</div>
    ${UI.actions(`<button class="btn pri" onclick="lhPlanApply()">Set up plan</button><button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>`)}`, true);
};
window.lhPlanGroup = () => {
  const chosen = $("input[name=lp_plan]:checked")?.value || "snapshots";
  $("#lp_list").innerHTML = planList($("#lp_group").value || "default", chosen);
};
async function planApply(plan, group) {
  const names = [], fleetSend = window.fleetAction?.() || api;
  for (const job of plan.jobs) {
    const name = planJobName(group, job);
    await fleetSend("/api/lh/job", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...job, name, groups: [group] }) });
    names.push(name);
  }
  return names;
}
window.lhPlanApply = async () => {
  const plan = PROTECT_PLANS.find(p => p.id === $("input[name=lp_plan]:checked")?.value);
  if (!plan) return;
  const group = $("#lp_group").value || "default";
  try {
    await planApply(plan, group);
    toast(`${plan.title}: ${plan.jobs.length} job${plan.jobs.length === 1 ? "" : "s"} set up for ${group}`, "ok"); closeModal(); resetPaint(); viewProtect();
  } catch (e) { toast(e.message, "bad"); }
};

/* ---------------- groups ----------------
   A group is a label on volumes and a name in jobs, so it is made, renamed
   and emptied by changing both at once. */
window.lhGroup = (name = "") => {
  const d = STATE.data.lh || { volumes: [], jobs: [], group_rows: [] };
  const row = (d.group_rows || []).find(g => g.name === name) || { name: "", volumes: [], jobs: [] };
  const isDefault = name === "default";
  modal(name ? `Group · ${name}` : "New group", `
    <div class="f"><label>Name</label><input type="text" id="lg_name" value="${esc(name)}" ${isDefault ? "readonly" : ""}
      placeholder="media" autocomplete="off"></div>
    <div class="f"><label>Volumes in it</label>
      <input type="text" id="lg_filter" placeholder="Filter by name or namespace" oninput="lhGroupFilter()" autocomplete="off">
      <div class="lg-list" id="lg_vols">${(d.volumes || []).map(v => `<label class="lg-row" data-q="${esc(`${v.pvc} ${v.namespace} ${v.name}`.toLowerCase())}">
        <input type="checkbox" value="${esc(v.name)}" ${row.volumes.includes(v.name) ? "checked" : ""}>
        <span class="lg-name"><b>${esc(v.pvc || v.name)}</b> <span class="dim xs">${esc(v.namespace || "no claim")} · ${esc(v.size_gb)} GiB</span></span>
        <span class="lg-tags">${v.groups.filter(g => g !== name).map(g => UI.chip(g, g === "default" ? "info" : "neutral")).join(" ")}</span></label>`).join("")
        || '<div class="dim xs">No volumes.</div>'}</div>
      <div class="row" style="gap:10px;margin-top:6px"><button class="linkish xs" onclick="lhGroupAll(true)">Tick all shown</button>
        <button class="linkish xs" onclick="lhGroupAll(false)">Untick all shown</button></div></div>
    ${isDefault ? `<div class="note">A volume taken out of <span class="mono">default</span> must be in another group,
        or Longhorn puts it back. Volumes with no other group are left in it.</div>`
      : `<label class="switch" style="margin:0 0 14px"><input type="checkbox" id="lg_leave" checked>
        <span>Take volumes out of default when they join this group
        ${tip("Longhorn leaves a volume in default when it joins another group, so it would get the default schedules as well as this group's. Untick this to keep both.")}</span></label>`}
    <div class="f"><label>Schedules for this group</label>${(d.jobs || []).length ? `<div class="lg-list" id="lg_jobs">${d.jobs.map(j => `<label class="lg-row">
        <input type="checkbox" value="${esc(j.name)}" ${row.jobs.includes(j.name) ? "checked" : ""}>
        <span class="lg-name"><b>${TASK_ICON[j.task] || "◷"} ${esc(j.name)}</b>
          <span class="dim xs lg-sub">${esc(j.task)} · ${esc(CRON.describe(j.cron))}</span></span></label>`).join("")}</div>`
        : '<div class="dim xs" id="lg_jobs">No schedules yet. A plan below creates them.</div>'}</div>
    <div class="f"><label>Also set up a plan for it</label><select id="lg_plan"><option value="">No plan</option>
      ${PROTECT_PLANS.map(plan => `<option value="${plan.id}">${esc(plan.title)}</option>`).join("")}</select>
      <div class="dim xs" style="margin-top:6px">Its schedules are named after the group, so they cover only these volumes.</div></div>
    ${UI.actions(`<button class="btn pri" data-original="${esc(name)}" onclick="lhGroupSave(this.dataset.original)">Save group</button>
      <button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>`)}`, true);
};
window.lhGroupFilter = () => {
  const q = ($("#lg_filter").value || "").trim().toLowerCase();
  $$("#lg_vols .lg-row").forEach(row => { row.hidden = !!q && !row.dataset.q.includes(q); });
};
window.lhGroupAll = on => $$("#lg_vols .lg-row").forEach(row => {
  if (!row.hidden) row.querySelector("input").checked = on;
});
window.lhGroupSave = async original => {
  const name = $("#lg_name").value.trim().toLowerCase();
  const body = { original, name,
    volumes: $$("#lg_vols input:checked").map(box => box.value),
    jobs: $$("#lg_jobs input:checked").map(box => box.value),
    leave_default: $("#lg_leave") ? $("#lg_leave").checked : false };
  const plan = PROTECT_PLANS.find(p => p.id === $("#lg_plan").value);
  if (!name) return fieldError("#lg_name", "Enter a name for the group.");
  try {
    if (plan) body.jobs.push(...await planApply(plan, name));
    const result = await api("/api/lh/group", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body) });
    const said = [`group ${name} saved`];
    if (result.left_default?.length) said.push(`${result.left_default.length} left default`);
    if (result.back_to_default?.length) said.push(`${result.back_to_default.length} back in default`);
    if (result.kept_in_default?.length) said.push(`${result.kept_in_default.length} kept in default: they have no other group`);
    toast(said.join(" · "), result.kept_in_default?.length ? "warn" : "ok"); closeModal(); resetPaint(); viewProtect();
  } catch (e) { toast(e.message, "bad"); }
};
window.lhGroupDel = async name => {
  const row = ((STATE.data.lh || {}).group_rows || []).find(g => g.name === name) || { volumes: [], jobs: [] };
  if (!(await ask(`Delete group "${name}"?` + String.fromCharCode(10, 10)
      + `${plural(row.volumes.length, "volume")} leave it. Any volume with no other group goes back to default and its schedules.`
      + ` ${plural(row.jobs.length, "schedule")} no longer cover it. Snapshots and backups already taken are kept.`,
      { title: "Delete group", ok: "Delete group", danger: true }))) return;
  try {
    const result = await api("/api/lh/group/delete", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }) });
    toast([`group ${name} deleted`, result.back_to_default?.length ? `${result.back_to_default.length} back in default` : "",
      result.idle_jobs?.length ? `${result.idle_jobs.join(", ")} now protect${result.idle_jobs.length === 1 ? "s" : ""} nothing` : ""]
      .filter(Boolean).join(" · "), result.idle_jobs?.length ? "warn" : "ok");
    resetPaint(); viewProtect();
  } catch (e) { toast(e.message, "bad"); }
};
window.lhJobSave = async () => {
  const groups = $$("#lj_groups .gk").filter(c => c.checked).map(c => c.value);
  const extra = $("#lj_newgroup").value.trim();
  if (extra) groups.push(extra);
  const task = $("#lj_task").value;
  const body = { name: $("#lj_name").value.trim(), task,
    cron: $("#lj_cron").value.trim(), retain: KEEPS(task) ? +$("#lj_retain").value : 0,
    concurrency: +$("#lj_conc").value, groups };
  if (LJ_GENERATION !== null) body.generation = LJ_GENERATION;
  if (!body.name) return fieldError("#lj_name", "Enter a name for the schedule.");
  if (!groups.length) return fieldError("#lj_newgroup", "Choose at least one group or type a new one. Without a group, the schedule covers nothing.");
  try {
    await api("/api/lh/job", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body) });
    toast(`Job "${body.name}" saved`, "ok"); closeModal(); resetPaint(); viewProtect();
  } catch (e) { toast(e.message, "bad"); }
};
/* The volumes a backup schedule's deletion leaves with no backup schedule at all. */
function uncoveredAfterDelete(name) {
  const d = STATE.data.lh || {}, jobs = d.jobs || [], job = jobs.find(j => j.name === name);
  if (!job || !/^backup/.test(job.task || "")) return [];
  const covered = new Set(jobs.filter(j => j !== job && /^backup/.test(j.task || "")).flatMap(j => j.volumes || []));
  const label = v => ((d.volumes || []).find(x => x.name === v) || {}).pvc || v;
  return (job.volumes || []).filter(v => !covered.has(v)).map(label);
}
window.lhJobDel = async name => {
  const left = uncoveredAfterDelete(name);
  if (!(await ask(`Delete the schedule "${name}"?\n\nExisting snapshots and backups are kept.`
      + (left.length ? `\n\nThese volumes will have no backup schedule: ${left.join(", ")}.` : ""),
      { title: "Delete schedule", ok: "Delete schedule", danger: true }))) return;
  try {
    await api("/api/lh/job/delete", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }) });
    toast("Deleted", "ok"); resetPaint(); viewProtect();
  } catch (e) { toast(e.message, "bad"); }
};
window.lhQuickStart = async () => {
  try {
    await api("/api/lh/job", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: "daily-snapshot", task: "snapshot", cron: "0 2 * * *",
        retain: 7, concurrency: 2, groups: ["default"] }) });
    toast("A daily snapshot of every volume is set up, keeping 7", "ok"); resetPaint(); viewProtect();
  } catch (e) { toast(e.message, "bad"); }
};
window.lhCovered = name => {
  const j = (STATE.data.lh.jobs || []).find(x => x.name === name);
  const vols = STATE.data.lh.volumes || [];
  modal("Covered by · " + name, j && j.volumes.length
    ? `<p class="muted small">${plural(j.volumes.length, "volume")}, via group${j.groups.length === 1 ? "" : "s"}
       ${j.groups.map(g => UI.chip(g, "neutral")).join(" ")} or a direct label.</p>
       <div style="margin-top:14px">${j.volumes.map(v => {
         const vv = vols.find(x => x.name === v) || {};
         return UI.chip(vv.pvc || v, "ok");
       }).join(" ")}</div>`
    : `<div class="empty">This schedule covers no volumes. Add it to a group, or assign volumes to it directly.</div>`);
};

/* ---------------- per-volume protection ---------------- */
window.lhAssign = (vol, label) => {
  const d = STATE.data.lh;
  const v = (d.volumes || []).find(x => x.name === vol) || { groups: [], jobs: [] };
  modal("Protect · " + label, `
    ${UI.lead("Groups and schedules are labels on the volume. A change applies the next time the schedule runs.")}
    <div class="sec">Groups</div>
    <div id="pa_groups">${(d.groups || []).map(g => `<label class="switch" style="margin:0 0 8px">
      <input type="checkbox" class="pg" value="${esc(g)}" ${v.groups.includes(g) ? "checked" : ""}>
      ${esc(g)}</label>`).join("")}</div>
    <input type="text" id="pa_newgroup" aria-label="New group" placeholder="…or a new group" autocomplete="off">
    <div class="dim xs" style="margin-top:6px">A volume in <span class="mono">default</span> and another group gets both groups' jobs.</div>
    <div class="sec">Individual jobs</div>
    <div id="pa_jobs">${(d.jobs || []).map(j => `<label class="switch" style="margin:0 0 8px">
      <input type="checkbox" class="pj" value="${esc(j.name)}" ${v.jobs.includes(j.name) ? "checked" : ""}>
      ${esc(j.name)} <span class="dim xs">${esc(j.task)}</span></label>`).join("")
      || '<div class="dim xs">no jobs defined yet</div>'}</div>
    ${UI.actions(`<button class="btn pri" onclick="lhAssignSave(${jsq(vol)})">Save</button>
      <button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>`)}`);
};
window.lhAssignSave = async vol => {
  const d = STATE.data.lh;
  const v = (d.volumes || []).find(x => x.name === vol) || { groups: [], jobs: [] };
  const wantG = $$("#pa_groups .pg").filter(c => c.checked).map(c => c.value);
  const wantJ = $$("#pa_jobs .pj").filter(c => c.checked).map(c => c.value);
  const calls = [];
  (d.groups || []).forEach(g => {
    const has = v.groups.includes(g), want = wantG.includes(g);
    if (has !== want) calls.push({ volumes: [vol], name: g, kind: "group", enabled: want });
  });
  (d.jobs || []).forEach(j => {
    const has = v.jobs.includes(j.name), want = wantJ.includes(j.name);
    if (has !== want) calls.push({ volumes: [vol], name: j.name, kind: "job", enabled: want });
  });
  const extra = ($("#pa_newgroup").value || "").trim().toLowerCase();
  if (extra && !(d.groups || []).includes(extra)) calls.push({ volumes: [vol], name: extra, kind: "group", enabled: true });
  if (!calls.length) { closeModal(); return toast("Nothing changed"); }
  const fleetSend = window.fleetAction?.() || api;
  try {
    for (const c of calls) {
      const answer = await fleetSend("/api/lh/assign", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(c) });
      // ok:false is a refusal with HTTP 200 (#1709: no volume was changed): say why, as an HTTP error is said (#1737).
      if (answer && answer.ok === false) throw new Error(answer.error || "The volume could not be changed.");
    }
    toast(`${plural(calls.length, "change")} applied`, "ok"); closeModal(); resetPaint(); viewProtect();
  } catch (e) { toast(e.message, "bad"); }
};

/* ---------------- snapshots & backups ---------------- */
function snapshotSourceLabel(s) {
  if (s.source === "system") return "System";
  if (s.source === "scheduled") return "Scheduled";
  if (s.source === "user" || (!s.source && s.user_created)) return s.restart_preparation ? "Restart preparation" : "User";
  return "Unknown source";
}

// Prefer chronological order, but keep each parent before its children even
// when timestamps are missing or identical. Never guess a link from dates.
function snapshotGraph(snaps) {
  const head="volume-head";
  const rows=snaps.filter(s=>s.name!==head).sort((a,b)=>
    (Date.parse(a.created)||0)-(Date.parse(b.created)||0) || String(a.name).localeCompare(String(b.name)));
  const byId=new Map(rows.map(s=>[s.name,s]));
  const parents=new Map(), unresolved=new Set();
  function connect(parent,child) {
    if (!byId.has(parent) || (child!==head && !byId.has(child))) {
      unresolved.add(byId.has(parent) ? parent : child);
    }
    if (parents.has(child) && parents.get(child)!==parent) {
      unresolved.add(child);
      unresolved.add(parent);
      unresolved.add(parents.get(child));
      parents.set(child,null);
    } else parents.set(child,parent);
  }
  for (const s of rows) {
    if (s.parent) connect(s.parent,s.name);
    if (Array.isArray(s.children)) for (const child of s.children) connect(s.name,child);
  }
  const sorted=[], seen=new Set();
  for (const s of rows) {
    const chain=[], visiting=new Set();
    for (let id=s.name; byId.has(id) && !seen.has(id); id=parents.get(id)) {
      if (visiting.has(id)) {
        for (const cycle of chain.slice(chain.indexOf(id))) {
          unresolved.add(cycle);
          parents.set(cycle,null);
        }
        break;
      }
      visiting.add(id);
      chain.push(id);
    }
    for (const id of chain.reverse()) {
      seen.add(id);
      sorted.push(byId.get(id));
    }
  }
  const ids=[...seen,head], index=new Map(ids.map((id,i)=>[id,i]));
  const links=new Map(sorted.map(s=>[s.name,[]]));
  for (const id of ids) links.get(parents.get(id))?.push(id);
  // Continue the current path in the same lane. Reuse a side lane only
  // after its previous branch has finished.
  const live = new Set([head]);
  for (let id=head; byId.has(parents.get(id));) {
    id=parents.get(id);
    live.add(id);
  }
  const lanes = [], layout = [];
  let width = 1;
  const vacant = () => {
    const free=lanes.indexOf(null);
    return free<0 ? lanes.length : free;
  };
  for (const [i,id] of ids.entries()) {
    const lines=[];
    let lane=lanes.indexOf(id);
    const line = (kind,at,target,end=at) => {
      lines.push({kind,at,end,live:live.has(target)});
    };
    lanes.forEach((next,n)=>{ if (next && next!==id) line("through",n,next); });
    if (lane<0) lane=vacant();
    else line("in",lane,id);
    const children = [...(links.get(id)||[])].sort((a,b)=>
      Number(live.has(b))-Number(live.has(a)) || index.get(a)-index.get(b));
    lanes[lane]=children[0] || null;
    if (children.length) line("out",lane,children[0]);
    for (const child of children.slice(1)) {
      const next=vacant();
      lanes[next]=child;
      line("fork",lane,child,next);
    }
    width=Math.max(width,lanes.length);
    layout.push({lane,lines,live:live.has(id)});
  }
  function rail(i) {
    const {lane,lines,live:active}=layout[i];
    const offset = n=>width===1 ? 0 : 100*n/(width-1);
    const segments=lines.map(l=>{
      const dir=l.kind==="fork" && l.end<l.at ? " left" : "";
      return `<i class="snap-edge ${l.kind}${dir}${l.live?" live":""}" style="left:${offset(Math.min(l.at,l.end))}%;width:${offset(Math.abs(l.end-l.at))}%"></i>`;
    }).join("");
    return `<div class="snap-rail" aria-hidden="true" style="--rail:${Math.min(84,(width-1)*20)}px"><div>${segments}<i class="snap-dot${active?" live":""}" style="left:${offset(lane)}%"></i></div></div>`;
  }
  return {rail,sorted,links,parents,unresolved,incomplete:unresolved.size>0,branched:width>1};
}

// Dates set the display order only. Use direct links, including branches, for dependencies.
function snapshotTimeline(snaps, vol, label, manageSpace = false) {
  const graph=snapshotGraph(snaps);
  const {sorted,links,parents}=graph;
  if (!sorted.length) return '<div class="empty small">No snapshots yet.</div>';
  const byName = new Map(sorted.map((s,i)=>[s.name,i+1]));
  const live = sorted.find(s=>s.name===parents.get("volume-head"));
  const time = s => {
    const d = new Date(s.created);
    return s.created && Number.isFinite(d.getTime()) ? esc(fmtAt(d)) : "Snapshot time unavailable";
  };
  const ref = name => {
    const id = byName.get(name);
    return id ? `#${id} · ${time(sorted[id-1])}` : "Snapshot missing from this list";
  };
  const liveText = live ? "Uses "+ref(live.name) : "The link to the current volume is unconfirmed.";
  const available = sorted.filter(s=>s.ready && !s.deleting && !s.removed && !s.error &&
    ["User","Scheduled","Restart preparation"].includes(snapshotSourceLabel(s))).length;
  const rows = sorted.map((s,i)=>{
    const origin = snapshotSourceLabel(s);
    const system = origin === "System", unknown = origin === "Unknown source";
    const current = live===s;
    const children = links.get(s.name).filter(n=>n!=="volume-head");
    const parent = parents.get(s.name);
    const missing = graph.unresolved.has(s.name);
    const pending = s.deleting || s.removed;
    const status = s.error ? UI.chip("Error","bad") : pending ? UI.chip("cleanup pending","warn")
      : !s.ready ? UI.chip("Not ready","warn") : "";
    const users = [current && "live volume", ...children.filter(n=>byName.has(n)).map(n=>"#"+byName.get(n))].filter(Boolean);
    const usedByHtml = users.length ? "Used by "+users.slice(0,3).map(esc).join(", ")+(users.length>3 ? " +"+(users.length-3) : "")
      : missing || s.children_known===false || !Array.isArray(s.children) ?
        "Dependencies unconfirmed" : "No direct dependents listed";
    const reason = current ? "The current volume reads from this snapshot. Cleanup may need to wait for another snapshot."
      : children.length ? "Cleanup keeps the data other snapshots still use."
      : "The space freed depends on which blocks are still needed.";
    const sourceText = system ? "Longhorn created this internal snapshot. It cannot be used for rollback."
      : unknown ? "Longhorn has not reported the source. Removal and rollback are unavailable."
      : origin === "Restart preparation" ? "Homestead created this temporary snapshot to speed up recovery after a host restart."
      : origin === "Scheduled" ? (s.schedule ? "Created by schedule "+esc(s.schedule)+"." : "Created by a recurring storage job.")
      : "Created on request. The creator’s identity is unavailable.";
    const cleanup = s.deleting ? {label:"Track cleanup",icon:"clock",run:`lhSnaps(${jsq(vol)},${jsq(label)})`}
      : {label:manageSpace || system ? "Review cleanup…" : "Delete…",icon:"trash",need:"admin",danger:true,
         disabled:unknown,run:`lhSnapDel(${jsq(s.name)},${jsq(vol)},${jsq(label)})`};
    const usable = s.ready && !pending && !s.error;
    const actions = actionBar([
      manageSpace && cleanup,
      usable && {label:"Browse files",need:"admin",run:`snapshotFiles(${jsq(vol)},${jsq(s.name)})`},
      usable && !system && !unknown && {label:"Roll back",icon:"rollback",need:"admin",run:`lhRevert(${jsq(vol)},${jsq(s.name)},${jsq(label)})`},
      !manageSpace && cleanup
    ],{shown:1,label:"More actions for snapshot "+(i+1)});
    const names = children.map(ref);
    if (current) names.unshift("Current volume");
    return `<article class="snapshot-point${system?" system":""}${current?" current":""}">
      ${graph.rail(i)}
      <div class="snapshot-content">
        <div class="snapshot-heading"><span class="snapshot-number">#${i+1}</span><time datetime="${esc(s.created || "")}" data-tip="${esc(s.created || "")}">${time(s)}</time>
          <strong>${Number.isFinite(s.size_mb) ? esc(bytesText(s.size_mb*1024**2)) : "Size unknown"}</strong></div>
        <div class="snapshot-tags">${UI.chip(origin,system?"info":"neutral")}${status}
          <span>${usedByHtml}</span></div>
        ${s.error ? `<p class="warntext small">${esc(s.error)}</p>` : ""}
        <div class="snapshot-tools">
          <details data-snapshot-key="${esc(JSON.stringify([vol,s.uid || s.name]))}">
            <summary>How it’s used</summary>
            <div class="snapshot-facts">
              <div>${sourceText}</div>
              <dl><dt>Based on</dt><dd>${parent ? ref(parent) : parent===null ? "Unconfirmed" : s.parent==="" ? "No earlier snapshot listed" : "Unknown"}</dd>
                <dt>Used by</dt><dd>${names.length ? names.join("<br>") : usedByHtml}</dd>
                <dt>Identifier</dt><dd class="mono">${esc(s.name)}</dd></dl>
              <div>${reason}</div>
            </div>
          </details>
          <div class="snapshot-actions">${actions}</div>
        </div>
      </div></article>`;
  }).join("");
  return `<div class="snapshot-timeline" aria-label="Snapshot history">
    <div class="snapshot-caption"><b>${available} restore point${available===1?"":"s"}</b> · Oldest first
      <div>Sizes include shared data. Cleanup may free less than shown.</div>
      ${live ? '<div class="snap-legend"><span>Current path</span>'+ (graph.branched ? '<span>Other branches</span>' : '')+'</div>' : ""}
      ${graph.incomplete ? "<div>Some links are missing or inconsistent. Only confirmed links are drawn.</div>" : ""}</div>
    ${rows}
    <div class="snapshot-point head">${graph.rail(sorted.length)}
      <div class="snapshot-live-card"><span>${icon("play")}</span><div><b>Current volume</b><div>${liveText}</div></div></div>
    </div></div>`;
}

function snapshotOpenKeys(root) {
  return new Set(Array.from(root.querySelectorAll("details[data-snapshot-key][open]"),el=>el.dataset.snapshotKey));
}

function snapshotRestoreKeys(root,keys) {
  for (const el of root.querySelectorAll("details[data-snapshot-key]")) el.open=keys.has(el.dataset.snapshotKey);
}
let SNAPSHOT_REFRESH = 0, SNAPSHOT_TIMER = null;
function snapshotQueueHtml(queue, snaps) {
  const items = queue?.items || snaps.filter(s => s.deleting || s.removed).map(s => ({...s, state: "Removal requested"}));
  if (!items.length) return "";
  const done = items.filter(item => item.state === "Complete").length;
  const title = queue ? `${queue.paused ? "Queue paused" : "Cleanup queue"} · ${done} of ${items.length} complete` : `Removal requested for ${items.length} snapshot${items.length === 1 ? "" : "s"}`;
  const rows = items.map(item => {
    const state = queue?.paused && item.state === "Queued" ? "Paused" : item.state;
    const date = new Date(item.created);
    const name = item.created && Number.isFinite(date.getTime()) ? fmtAt(date) : item.name;
    return `<li><span title="${esc(item.name)}">${esc(name)}</span><b>${esc(state)}</b></li>`;
  }).join("");
  return `<section class="snapshot-queue"><b>${esc(title)}</b><ol>${rows}</ol>${queue?.keep ? `<div>Keep · ${esc(queue.keep)}</div>` : ""}</section>`;
}
function snapshotCleanupHtml(p, snaps = []) {
  if (!p || p.error) return UI.callout("warn", "The cleanup progress is not available", `${p?.error ? `${esc(p.error)}. ` : ""}Homestead is trying again and does not assume the cleanup has finished.`);
  const queue = snapshotQueueHtml(p.queue, snaps) + (p.queue_unread ? UI.callout("warn", "The cleanup queue could not be read", "Homestead will check again.") : "");
  if (p.errors?.length) return UI.callout("bad", "Longhorn reported a cleanup error", p.errors.map(esc).join(" ")) + queue;
  // Nothing is being cleaned up: nothing to say (#501).
  if (!p.active) return queue;
  const pct = p.percent;
  return `<div class="note snapshot-cleanup"><div class="between"><b>Current merge ${pct == null ? "in progress" : `${+pct}%`}</b>${UI.chip("Merging / purging", "warn")}</div>
    ${pct == null ? '<span class="spin2"></span>' : `<div class="meter" role="progressbar" aria-label="Longhorn volume cleanup" aria-valuenow="${+pct}" aria-valuemin="0" aria-valuemax="100"><span style="width:${Math.max(0, Math.min(100, +pct))}%"></span></div>`}
    <p class="small">Progress for this merge on the slowest copy.</p></div>` + queue;
}
/* A poll (#983), every 4 s: none in a hidden tab, and closing the dialog cancels its reads. */
async function refreshSnapshotDialog(token, vol, label) {
  const shown = () => { const host = $("#snapshot_live"); return host && +host.dataset.token === token && !$("#modal").classList.contains("hidden") ? host : null; };
  if (!shown()) return;
  SNAPSHOT_TIMER?.stop();
  const poll = SNAPSHOT_TIMER = UI.poll(async signal => {
    const host = shown();
    if (!host) return false;
    try {
      const [snaps, progress] = await Promise.all([
        api("/api/lh/snapshots?volume=" + encodeURIComponent(vol), { signal }),
        api("/api/lh/snapshot-progress?volume=" + encodeURIComponent(vol), { signal }).catch(e => ({error: e.message})),
      ]);
      if ($("#snapshot_live") !== host || token !== SNAPSHOT_REFRESH) return false;
      const html = snapshotCleanupHtml(progress, snaps) + snapshotTimeline(snaps, vol, label);
      if (host.snapshotHtml === html && host.querySelector(".snapshot-timeline")) return;
      const open = snapshotOpenKeys(host);
      host.innerHTML = html;
      host.snapshotHtml = html;
      snapshotRestoreKeys(host, open);
      if (window.applyRole) applyRole();
    } catch (e) {
      if (UI.pollCancelled(signal)) return false;
      if ($("#snapshot_live") === host) {
        host.snapshotHtml = null;
        host.innerHTML = UI.callout("warn", "The snapshots could not be refreshed", `${esc(String(e.message).replace(/\.$/, ""))}. Homestead is trying again. An earlier cleanup may still be running.`);
      }
    }
    if ($("#snapshot_live") !== host) return false;
  }, 4000);
  await poll.first;
}
window.lhSnaps = async (vol, label) => {
  const token = ++SNAPSHOT_REFRESH;
  modal("Snapshots · " + label, `<div class="empty"><span class="spin2"></span>loading</div>`, true, 'snapshot-files');
  $(".modalbox").scrollTop = 0;
  try {
    const [snaps, bks, trim] = await Promise.all([
      api("/api/lh/snapshots?volume=" + encodeURIComponent(vol)),
      // Unread is not "no backups" (#620): the snapshots still show.
      api("/api/lh/backups?volume=" + encodeURIComponent(vol)).catch(e => ({ unread: e.message })),
      // Only for the weekly trim's leave-out action: unread, it is not offered.
      api("/api/weekly-trim").catch(e => ({ unread: e.message })),
    ]);
    const leftOut = trim.unread ? null : (trim.left_out || []).some(row => row.volume === vol);
    if (token !== SNAPSHOT_REFRESH || $("#mtitle").textContent !== "Snapshots · " + label || $("#modal").classList.contains("hidden")) return;
    // One lead, then the timeline; the volume's actions sit in the footer,
    // the main one on the right and the rest in its ⋯ (#501).
    $("#mbody").innerHTML = `<div id="snapshot_live" data-token="${token}">${snapshotTimeline(snaps, vol, label)}</div>
      ${bks.unread ? `<div class="sec">Backups</div>${UI.callout("warn", "This volume's backups could not be read", esc(bks.unread))}`
        : `<div class="sec">Backups (${bks.length})</div>
      ${backupTable(bks, vol, label)}`}
      ${UI.actions(actionBar([
        { label: "Take snapshot now", run: `lhSnapNow(${jsq(vol)},${jsq(label)})`, need: "operator", pri: true },
        { label: "Back up now", run: `lhBackupNow(${jsq(vol)},${jsq(label)})`, need: "operator" },
        { label: "Trim now", run: `lhTrimNow(${jsq(vol)})`, need: "operator", tip: "Give back to Longhorn the space that deleted files still use. Every volume is also trimmed weekly." },
        ...(leftOut === null ? [] : [leftOut
          ? { label: "Trim weekly again", run: `weeklyTrimLeaveOut(${jsq(vol)},false,${jsq(label)})`, need: "admin", tip: "Put this volume back in the weekly trim." }
          : { label: "Leave out of the weekly trim", run: `weeklyTrimLeaveOut(${jsq(vol)},true,${jsq(label)})`, need: "admin",
              tip: "For a volume an app keeps rewriting, such as camera recordings. The space is reused anyway, and a long trim on a hard disk can make a copy stop responding. Trim now still trims it." }]),
        { label: "Refresh", icon: "refresh", run: `lhSnaps(${jsq(vol)},${jsq(label)})` }], { shown: 1, label: `More for ${label}` }), UI.cancel("Close"))}`;
    if (window.applyRole) window.applyRole();
    refreshSnapshotDialog(token, vol, label);
  } catch (e) { if (token !== SNAPSHOT_REFRESH || $("#mtitle").textContent !== "Snapshots · " + label || $("#modal").classList.contains("hidden")) return;
    $("#mbody").innerHTML = UI.error(e, { retry: `lhSnaps(${jsArg(vol)},${jsArg(label || "")})`, dialog: true }); }
};
function backupTable(bks, vol, label) {
  return `<div class="card flat pad0"><div class="tblwrap"><table data-sort="backups" class="tbl stack">
    <thead><tr><th>Name</th><th>State</th><th>Size</th><th data-nosort>Created</th><th></th></tr></thead><tbody>
    ${bks.map(b => `<tr><td class="mono small">${esc(b.name.slice(0, 28))}</td>
      <td>${UI.chip(b.state || "?", b.state === "Completed" ? "ok" : b.state === "Error" ? "bad" : "warn")}
          ${b.error ? `<div class="dim xs">${esc(b.error.slice(0, 80))}</div>` : ""}</td>
      <td class="mono">${esc(bytesText((b.size_mb || 0) * 1024 ** 2))}</td>
      <td class="small dim">${fmtWhenHtml(b.created)}</td>
      <td data-actions>${b.restorable ? "" : '<span class="dim xs">not ready</span> '}${actionBar([
        b.restorable ? { label: "Restore", icon: "rollback", run: `lhRestore(${jsq(b.name)},${jsq(label)})`, need: "admin" } : null,
        b.restorable ? { label: "Restore into app", icon: "rollback", run: `lhRestoreInto(${jsq(b.name)})`, need: "admin", tip: "Restore this backup and move the app that uses this volume onto it." } : null,
        { label: "Delete", run: `lhBackupDel(${jsq(b.name)},${jsq(vol)},${jsq(label)})`, need: "admin", danger: true, tip: "Delete this backup from the backup target." }])}</td></tr>`).join("")
      || `<tr><td colspan=5 class="empty">no backups — needs a backup target</td></tr>`}
  </tbody></table></div></div>`;
}
/* The backups of a volume, whether or not the volume is still here. */
window.lhBackupList = async (vol, label) => {
  modal("Backups · " + label, `<div class="empty"><span class="spin2"></span>loading</div>`, true);
  try {
    const bks = await api("/api/lh/backups?volume=" + encodeURIComponent(vol));
    const live = ((STATE.data.lh || {}).volumes || []).some(v => v.name === vol);
    $("#mbody").innerHTML = `${UI.lead("Any of these can be restored into a new volume. The backup is kept.")}
      ${live ? "" : UI.callout("warn", "The volume was deleted", "Restoring creates a new volume from one of these. Point the app at the new volume, or restore it under the old volume's name.")}
      ${backupTable(bks, vol, label)}
      ${UI.actions("", UI.cancel("Close"))}`;
    if (window.applyRole) window.applyRole();
  } catch (e) { $("#mbody").innerHTML = UI.error(e, { retry: `lhBackupList(${jsArg(vol)},${jsArg(label || "")})`, dialog: true }); }
};
/* Deleting one backup: what is lost, the name typed, and the backup that was
   reviewed (its uid) is the one deleted. A restore still reading it says so. */
const BACKUP_DELETE = { plan: null, vol: "", label: "" };
function backupDeleteReview(p, label) {
  // Named as the list was opened (the claim); Longhorn's own name is in the tip.
  const vol = label || p.volume || "its volume";
  const last = p.last_restorable && (p.volume_exists
    ? UI.callout("bad", `This is the last restorable backup of ${vol}`, "After this, the volume's data cannot be restored from a backup.")
    : UI.callout("bad", `${vol} was deleted. This backup is the only copy of its data left.`, "After this, its data cannot be restored."));
  const back = `<button data-dialog-dismiss="true" class="btn" onclick="modalBack()">Back</button>`;
  return `${UI.lead("The backup is also removed from the backup target. It cannot be restored afterwards.")}
    ${UI.facts([["Volume", `<span${p.volume && p.volume !== vol ? ` data-tip="Longhorn volume ${esc(p.volume)}"` : ""}>${esc(vol)}</span>${p.volume_exists ? "" : " · deleted"}`],
      ["Taken", fmtWhenHtml(p.created)], ["State", esc(p.state || "unknown")], ["Restorable backups left", esc(p.restorable_left ?? 0)]])}
    ${p.blockers?.length ? UI.callout("bad", "This backup cannot be deleted now", `<ul class="ui-list">${p.blockers.map(b => `<li>${esc(b)}</li>`).join("")}</ul>`)
      : `${last || ""}${UI.typedConfirm({ id: "bd_confirm", expect: p.name, button: "bd_go" })}`}
    ${UI.actions(back + (p.blockers?.length ? ""
      : UI.button("Delete backup", "lhBackupDeleteGo()", { kind: "danger", id: "bd_go", disabled: true, attrs: 'data-need="admin"' })))}`;
}
window.lhBackupDeleteGo = async () => {
  const p = BACKUP_DELETE.plan, confirmation = ($("#bd_confirm")?.value || "").trim();
  if (!p || p.blockers?.length || confirmation !== p.name) return;
  $("#bd_go").disabled = true;
  try {
    await api("/api/lh/backup/delete", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: p.name, uid: p.uid, confirmation }) });
    toast("Backup deleted", "ok");
    modalBack(); lhBackupList(BACKUP_DELETE.vol, BACKUP_DELETE.label);
  } catch (e) { toast(e.message, "bad"); $("#bd_go").disabled = false; }
};
window.lhBackupDel = async (name, vol, label) => {
  childModal("Delete backup", '<div class="empty"><span class="spin2"></span>Checking what the backup holds</div>');
  try {
    const p = await api(`/api/lh/backup/delete-plan?name=${encodeURIComponent(name)}`);
    Object.assign(BACKUP_DELETE, { plan: p, vol, label });
    $("#mbody").innerHTML = backupDeleteReview(p, label);
    if (window.applyRole) window.applyRole();
  } catch (e) { $("#mbody").innerHTML = UI.error(e, { retry: `lhBackupDel(${jsArg(name)},${jsArg(vol)},${jsArg(label || "")})`, dialog: true }); }
};
window.lhSnapNow = (vol, label) => inFlight(`snapshot:${vol}`, async () => {
  try {
    await api("/api/lh/snapshot", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ volume: vol }) });
    toast("Snapshot taken", "ok"); await lhSnaps(vol, label);
  } catch (e) { toast(e.message, "bad"); }
});
/* Trim one volume now; the weekly job trims every volume. Longhorn trims
   only a volume that is attached, and says so otherwise. */
window.lhTrimNow = vol => inFlight(`trim:${vol}`, async () => {
  try {
    const r = await api("/api/lh/trim", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ volume: vol }) });
    toast(r.detail || "trim started", "ok");
  } catch (e) { toast(e.message, "bad"); }
});
window.lhBackupNow = (vol, label) => inFlight(`backup:${vol}`, async () => {
  const fleetSend = window.fleetAction?.() || api;
  try {
    await fleetSend("/api/lh/backup", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ volume: vol }) });
    toast("Backup started", "ok"); setTimeout(() => { if (!fleetSend.left?.()) lhSnaps(vol, label); }, 1500);
  } catch (e) { toast(e.message, "bad"); }
});
let restoreCheckTimer = 0;
window.lhRestore = async (backup, label = "") => {
  modal(`Restore backup${label ? ` · ${label}` : ""}`, `<div class="empty"><span class="spin2"></span>checking backup and namespaces</div>`, true);
  try {
    const [plan, namespaces] = await Promise.all([
      api(`/api/lh/restore/plan?backup=${encodeURIComponent(backup)}&ns=&name=`),
      api("/api/namespaces"),
    ]);
    const preferred = typeof defaultNamespace === "function" ? defaultNamespace() : "lab";
    const defaultNs = namespaces.includes(preferred) ? preferred : (namespaces[0] || "default");
    if (!label) { const title = $("#mtitle"); if (title) title.textContent = `Restore backup · ${plan.source_volume}`; }
    $("#mbody").innerHTML = `${UI.lead("This creates a new volume from the backup. The backup and the original volume are not changed. The restore continues in Jobs if this dialog is closed.")}
      ${UI.facts([["Backup", `<span class="mono small">${esc(plan.backup)}</span>`],
        ["Source volume", `<span class="mono small">${esc(plan.source_volume)}</span>`],
        ["Original capacity", `${esc(plan.minimum_size_gb)} GiB`]])}
      <div class="f2" style="margin-top:16px">
        <div class="f"><label>Namespace ${tip("The namespace the new volume is created in.")}</label>
          <select id="lr_ns" onchange="lhRestoreCheck()">${namespaces.map(ns =>
            `<option value="${esc(ns)}" ${ns === defaultNs ? "selected" : ""}>${esc(ns)}</option>`).join("")}</select></div>
        <div class="f"><label>New volume name ${tip("Must be unique in the chosen namespace. Existing volumes are never overwritten.")}</label>
          <input id="lr_name" value="${esc(plan.suggested_name)}" oninput="lhRestoreCheck()">
          <div id="lr_check" class="ui-help" aria-live="polite"><span class="spin2"></span> Checking the name…</div></div>
      </div>
      <div class="f2">
        <div class="f"><label>Capacity (GiB) ${tip("Can be larger than the backed-up volume, but not smaller.")}</label>
          <input id="lr_size" type="number" min="${esc(plan.minimum_size_gb)}" value="${esc(plan.minimum_size_gb)}"></div>
        <div class="f"><label>Access mode ${tip("RWO mounts on one node at a time. RWX is shared through Longhorn's share manager.")}</label>
          <select id="lr_mode"><option value="ReadWriteOnce">ReadWriteOnce (RWO)</option>
            <option value="ReadWriteMany">ReadWriteMany (RWX)</option></select></div>
      </div>
      <div class="f"><label>Storage class ${tip("The restored PVC uses this configured class. Replica count, disk tags and other storage settings come from it.")}</label>
        <select id="lr_sc" onchange="lhRestoreCheck()">${(plan.storage_classes || []).map(name => `<option value="${esc(name)}" ${name === plan.storage_class ? "selected" : ""}>${esc(name)}</option>`).join("")}</select>
        <div class="dim small">The restored volume uses this storage class and its settings.</div>
        ${Object.values(plan.refused_classes || {}).map(why => `<div class="dim small">${esc(why)}; ${(plan.storage_classes || []).length ? "choose another storage class" : "there is no other class to choose"}</div>`).join("")}</div>
      ${UI.actions(`<button class="btn pri" id="lr_submit" data-need="admin" data-backup="${esc(backup)}"
          onclick="lhRestoreStart(this.dataset.backup)" disabled>${icon("rollback")}Start restore</button>
        <button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>`)}`;
    if (window.applyRole) window.applyRole();
    lhRestoreCheck();
  } catch (e) { $("#mbody").innerHTML = UI.error(e, { retry: `lhRestore(${jsArg(backup)},${jsArg(label)})`, dialog: true }); }
};
window.lhRestoreCheck = () => {
  clearTimeout(restoreCheckTimer);
  restoreCheckTimer = setTimeout(async () => {
    const box = $("#lr_check"), button = $("#lr_submit");
    if (!box || !button) return;
    const backup = button.dataset.backup || "";
    const ns = $("#lr_ns").value, name = $("#lr_name").value.trim();
    button.disabled = true;
    // The answer sits under the name field: help while checking or when the
    // name is free, the field's error when it is not (#501).
    const say = (error, text) => { box.className = error ? "ui-field-error" : "ui-help"; box.textContent = text; };
    if (!name) return say(true, "Enter a PVC name.");
    if (!$("#lr_sc").value) return say(true, "Create a standard Longhorn storage class before restoring.");
    box.className = "ui-help"; box.innerHTML = '<span class="spin2"></span> Checking the name…';
    try {
      const plan = await api(`/api/lh/restore/plan?backup=${encodeURIComponent(backup)}&ns=${encodeURIComponent(ns)}&name=${encodeURIComponent(name)}`);
      if (plan.conflict) say(true, plan.conflict.message);
      else { say(false, `${ns}/${name} is free; nothing existing changes.`); button.disabled = false; }
    } catch (e) { say(true, e.message); }
  }, 250);
};
window.lhRestoreStart = async backup => {
  const body = { backup, namespace: $("#lr_ns").value, name: $("#lr_name").value.trim(),
    size_gb: +$("#lr_size").value, access_mode: $("#lr_mode").value,
    storage_class: $("#lr_sc").value };
  const button = $("#lr_submit");
  button.disabled = true; button.innerHTML = '<span class="spin2"></span> starting';
  try {
    const result = await api("/api/lh/restore", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body) });
    toast(result.message || "restore started", "ok"); closeModal();
    if (window.refreshOperations) window.refreshOperations(true);
  } catch (e) { toast(e.message, "bad"); button.disabled = false; button.innerHTML = `${icon("rollback")}Start restore`; }
};
/* Rolling a volume back to a snapshot: what uses it stops, the volume is
   reverted with the state before kept as a snapshot, and it all starts again. */
window.lhRevert = async (vol, snap, label) => {
  childModal(`Roll back · ${label}`, '<div class="empty"><span class="spin2"></span>checking what uses it</div>');
  try {
    const p = await api(`/api/lh/snapshot/revert/plan?volume=${encodeURIComponent(vol)}&snapshot=${encodeURIComponent(snap)}`);
    const when = p.created ? localTime(new Date(p.created)) : "the snapshot";
    const users = p.consumers || [];
    $("#mbody").innerHTML = `
      <p>${esc(label)} goes back to how it was at <b>${esc(when)}</b>. Everything written since then is kept
        in a separate snapshot first, so the rollback can be undone with another rollback.</p>
      ${users.length ? `<div class="note"><b>Stopped during the rollback, then started again:</b>
        ${users.map(u => UI.chip(`${u.kind === "VirtualMachine" ? "VM" : u.kind} ${u.name}`, "neutral")).join(" ")}</div>`
        : '<div class="dim small">Nothing uses it now, so nothing needs to be stopped.</div>'}
      ${p.blockers?.length ? UI.callout("bad", "This is not possible yet", `<ul class="ui-list">${p.blockers.map(b => `<li>${esc(b)}</li>`).join("")}</ul>`) : ""}
      ${UI.actions(`<button data-dialog-dismiss="true" class="btn" onclick="modalBack()">Cancel</button>
        <button class="btn pri" ${p.ready ? "" : "disabled"} onclick="lhRevertGo(${jsq(vol)},${jsq(snap)},${jsq(p.review_token)})">${icon("rollback")}Roll back</button>`)}`;
  } catch (e) { $("#mbody").innerHTML = UI.error(e, { retry: `lhRevert(${jsArg(vol)},${jsArg(snap)},${jsArg(label || "")})`, dialog: true }); }
};
window.lhRevertGo = (vol, snap, review) => inFlight(`revert:${vol}`, async () => {
  try {
    const r = await api("/api/lh/snapshot/revert", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ volume: vol, snapshot: snap, review_token: review }) });
    closeModal();
    toast(r.detail, "ok");
    if (window.noteOperation) noteOperation(r.operation);
  } catch (e) { toast(e.message, "bad"); }
});

window.lhSnapDel = async (name, vol, label) => {
  const token = +($("#snapshot_live")?.dataset.token || 0);
  if (token) pushModal(() => refreshSnapshotDialog(token, vol, label));
  const open = token ? modal : childModal;
  open("Remove snapshot", '<div class="empty"><span class="spin2"></span>Checking Longhorn checkpoint</div>');
  try {
    const p = await api(`/api/lh/snapshot/delete-plan?volume=${encodeURIComponent(vol)}&name=${encodeURIComponent(name)}`);
    window.__snapshotDeletePlan = p;
    const date = p.created && Number.isFinite(Date.parse(p.created)) ? fmtAt(new Date(p.created)) : "Date unavailable";
    const count = p.dependent_count;
    const dependents = [p.head_parent && "Current volume", count>0 && `${Number(count)} snapshot${count===1?"":"s"}`].filter(Boolean);
    $("#mbody").innerHTML = `<div class="snapshot-review">
      <b>${esc(label || vol)}</b><div class="dim small">${esc(date)} · ${snapshotSourceLabel(p)}${p.schedule ? " · "+esc(p.schedule) : ""}</div>
      <p>${p.source === "system" ? "Longhorn will try to clear this internal snapshot." : "You will lose this restore point."} Current files and backups stay intact.</p>
      <div><b>Used by</b> · ${dependents.join(" and ") || (count===0 ? "No direct dependents listed" : "Unknown")}</div>
      <p class="dim small">Longhorn keeps shared data and may also clean up other pending or internal snapshots. The space freed can be smaller than the snapshot size.</p></div>
      ${p.blockers?.length ? UI.callout("bad", "This is not possible yet", `<ul class="ui-list">${p.blockers.map(b => `<li>${esc(b)}</li>`).join("")}</ul>`)
        : p.head_parent ? UI.callout("warn", "The current volume uses this snapshot", "Cleanup may wait for the next snapshot. This action does not create one.") : ""}
      <p class="dim small">A job follows the cleanup until the snapshot is removed. Closing this dialog does not stop it. The removal cannot be undone or cancelled.</p>
      ${UI.typedConfirm({ id: "sd_confirm", expect: p.name, oninput: "lhSnapDeleteGate()" })}
      ${UI.actions(`<button data-dialog-dismiss="true" class="btn" onclick="modalBack()">Back</button><button id="sd_go" class="btn danger" data-need="admin" disabled onclick="lhSnapDeleteGo()">Start cleanup job</button>`)}`;
  } catch (e) { $("#mbody").innerHTML = UI.error(e, { retry: `lhSnapDel(${jsArg(name)},${jsArg(vol)},${jsArg(label || "")})`, dialog: true }); }
};
window.lhSnapDeleteGate = () => {
  const p = window.__snapshotDeletePlan;
  $("#sd_go").disabled = !p?.ready || !typedConfirmMatches("sd_confirm");
};
window.lhSnapDeleteGo = async () => {
  const p = window.__snapshotDeletePlan, confirmation = $("#sd_confirm").value.trim();
  if (!p?.ready || confirmation !== p.name) return;
  $("#sd_go").disabled = true;
  try {
    const r = await api("/api/lh/snapshot/delete", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name: p.name, volume: p.volume, uid: p.uid, volume_uid: p.volume_uid, confirmation})});
    closeModal(); if (window.noteOperation) noteOperation(r.operation);
    toast("Snapshot cleanup started", "ok");
    if (typeof detailsForget === "function") detailsForget("protect");
  } catch (e) { toast(e.message, "bad"); lhSnapDeleteGate(); }
};

/* ---------------- backup target ---------------- */
window.lhTarget = () => {
  const t = (STATE.data.lh || {}).target || {};
  modal("Backup target", `
    ${UI.lead("The destination Longhorn uploads backups to. Snapshots do not need it, because they are stored on the volume.")}
    <div class="f" style="margin-top:14px"><label>Target URL</label>
      <input type="text" id="bt_url" value="${esc(t.url || "")}"
        placeholder="nfs://192.0.2.177:/mnt/user/backups">
      <div class="dim xs" style="margin-top:6px">
        NFS: <span class="mono">nfs://host:/export/path</span><br>
        S3: <span class="mono">s3://bucket@region${t.harvester ? "" : "/path"}</span>. For MinIO or Garage on a NAS, any region works, such as us-east-1.</div></div>
    <div id="bt_s3">
      <div class="f2">
        <div class="f"><label>Access key</label><input type="text" id="bt_access" autocomplete="off"
          placeholder="${t.secret && !t.secret_missing ? "kept as it is" : ""}"></div>
        <div class="f"><label>Secret key</label><input type="password" id="bt_secretkey" autocomplete="new-password"
          placeholder="${t.secret && !t.secret_missing ? "kept as it is" : ""}"></div></div>
      <div class="f"><label>Endpoint ${tip("Only for S3 that is not AWS: the NAS or service's URL, such as http://192.0.2.20:9000.")}</label>
        <input type="text" id="bt_endpoint" placeholder="http://192.0.2.20:9000"></div>
      <div class="dim xs" style="margin-bottom:12px">The keys are kept in a Secret in longhorn-system${t.secret ? ` (now ${esc(t.secret)})` : ""}.
        Leave the fields empty to keep the current keys.</div></div>
    <div class="f2">
      <div class="f" ${t.harvester ? "hidden" : ""}><label>Credential secret ${tip("The Secret that holds the keys. It is filled in automatically when the keys are entered above.")}</label>
        <input type="text" id="bt_secret" value="${esc(t.secret || "")}" placeholder="homestead-backup-target"></div>
      <div class="f"><label>Poll interval</label>
        <input type="text" id="bt_poll" value="${esc(t.interval || "5m")}"></div>
    </div>
    ${UI.more("NFS exports", `<p>Every host must be able to reach the NFS export, and it must allow writes as root. Otherwise backups fail with a permission error, which shows only at the first scheduled run.</p>`)}
    ${UI.more("On Harvester", `<p>${t.harvester ? "This" : "On Harvester this"} is saved as Harvester's own <span class="mono">backup-target</span> setting, which Harvester passes to Longhorn and also uses for VM backups. Harvester accepts NFS or S3, and writes to the top level of an S3 bucket.</p>`)}
    ${UI.actions(`<button class="btn pri" onclick="lhTargetSave()">Save target</button>
      <button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>`)}`);
  const s3 = () => { $("#bt_s3").hidden = !$("#bt_url").value.trim().startsWith("s3://"); };
  $("#bt_url").addEventListener("input", s3); s3();
};
window.lhTargetSave = async () => {
  const keys = { access_key: $("#bt_access").value.trim(), secret_key: $("#bt_secretkey").value,
    endpoint: $("#bt_endpoint").value.trim() };
  try {
    await api("/api/lh/target", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: $("#bt_url").value.trim(), secret: $("#bt_secret").value.trim(),
        poll: $("#bt_poll").value.trim() || "5m", ...(keys.access_key || keys.secret_key ? { keys } : {}) }) });
    toast("Backup target saved", "ok"); closeModal(); resetPaint(); viewProtect();
  } catch (e) { toast(e.message, "bad"); }
};


/* ---------------- weekly trim (homestead_weekly_trim.py, #591) ----------------
   Homestead trims every attached volume itself each Saturday: the last run's
   result, Run now, and the switch. */
const trimName = r => r.pvc || r.volume;
const trimPlural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function trimSummary(last) {
  const whys = {};
  for (const s of last.skipped || []) whys[s.why] = (whys[s.why] || 0) + 1;
  const said = Object.entries(whys).map(([why, n]) => why === "no filesystem (VM disk)" ? trimPlural(n, "VM disk") : `${n} ${why}`).join(", ");
  return `Trimmed ${trimPlural((last.trimmed || []).length, "volume")}, skipped ${(last.skipped || []).length}${said ? ` (${said})` : ""}`;
}

/* The trim's slot (#927): weekday, Monday 0, and hour, both UTC; Saturday
   04:00 when the answer has none (homestead_weekly_trim.slot_of). */
const TRIM_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const trimHour = h => `${String(h).padStart(2, "0")}:00`;
function trimSlot(d) {
  const whole = (v, top) => Number.isInteger(v) && v >= 0 && v <= top;
  return whole(d?.weekday, 6) && whole(d?.hour, 23) ? { weekday: d.weekday, hour: d.hour } : { weekday: 5, hour: 4 };
}

function weeklyTrimCard(d) {
  const slot = trimSlot(d);
  const last = d.last, failed = last?.failed || [], unconfirmed = last?.unconfirmed || [], skipped = last?.skipped || [];
  const status = d.running ? UI.chip("trimming now", "info") : !last ? UI.chip("not run yet", "neutral")
    : failed.length ? UI.chip("failed", "bad") : UI.chip("trimmed", "ok");
  const lines = !last ? '<div class="dim small">It has not run yet.</div>'
    : `<div class="small">${esc(trimSummary(last))} <span class="dim xs">${esc(fmtAt(last.at))}</span></div>
      ${failed.length ? `<div class="small wt-line">Failed: ${failed.map(f => `<b>${esc(trimName(f))}</b>: ${esc(f.message)}`).join("; ")}</div>` : ""}
      ${unconfirmed.length ? `<div class="dim xs wt-line">Not confirmed: ${esc(unconfirmed.map(u => `${trimName(u)} (${u.why})`).join(", "))}</div>` : ""}
      ${skipped.length ? `<div class="dim xs wt-line">Skipped: ${esc(skipped.map(s => `${trimName(s)} (${s.why})`).join(", "))}</div>` : ""}`;
  const leftOut = d.left_out || [];
  return `<div id="housekeeping" class="housekeeping">${UI.section("Housekeeping", `
    <div class="card flat">
      <div class="between wt-head"><div><div class="ctitle">Weekly trim</div>
        <div class="csub">Every attached volume, ${TRIM_DAYS[slot.weekday]}s at ${trimHour(slot.hour)} UTC${d.enabled && d.next ? ` · next ${esc(fmtAt(d.next))}` : ""}</div></div>
        <div class="row" style="gap:8px">${status}${d.running ? "" : '<button class="btn sm" data-need="operator" onclick="weeklyTrimRun()">Run now</button>'}${d.theirs ? "" : '<button class="btn sm" data-need="admin" onclick="weeklyTrimTime()">Change time</button>'}</div></div>
      <div style="margin-top:10px">${lines}</div>
      ${leftOut.length ? `<div class="small wt-line">Left out: ${leftOut.map(row => `<b>${esc(trimName(row))}</b> <button class="btn xs" data-need="admin" onclick="weeklyTrimLeaveOut(${jsq(row.volume)},false,${jsq(trimName(row))})">Trim weekly again</button>`).join(" ")}</div>` : ""}
      ${d.theirs ? `<div class="dim xs wt-line">The trim job <span class="mono">${esc(d.theirs)}</span> already trims the default group, so Homestead's weekly trim does not run as well. Delete that schedule to let Homestead trim attached volumes instead, because Longhorn's trim fails on detached volumes and VM disks.</div>` : ""}
      <div class="between wt-foot"><label class="switch" data-need="admin"><input type="checkbox" id="wt_on" ${d.enabled ? "checked" : ""} onchange="weeklyTrimSwitch(this.checked)"> Trim weekly</label>
        <div class="dim xs" id="wt_off"${d.enabled ? " hidden" : ""}>Off. Run now still trims every attached volume.</div></div>
      ${UI.guide("How the weekly trim works", "<p>Files deleted inside a volume still use space in Longhorn until the file system is trimmed. Each week Homestead trims every attached volume, one at a time. A detached volume cannot be trimmed, and Longhorn cannot trim a VM disk, so both are skipped and listed. A volume that is missing a copy is also skipped, because a trim during its rebuild could overload the remaining good copy. An admin can leave out a volume from its snapshot panel, for example one that an app keeps rewriting, such as camera recordings. A volume whose trim fails is listed with Longhorn's reason.</p>")}
    </div>`)}</div>`;
}

async function loadWeeklyTrim() {
  const host = document.getElementById("housekeeping");
  if (!host) return;
  try { const d = await api("/api/weekly-trim"); STATE.data.weeklyTrim = d; host.outerHTML = weeklyTrimCard(d); }
  catch (e) { host.innerHTML = UI.section("Housekeeping", UI.callout("warn", "The weekly trim could not be read", esc(e.message))); }
}

/* Leave one volume out of the weekly trim, or put it back; Trim now still trims it. */
window.weeklyTrimLeaveOut = async (vol, leave, label) => {
  try {
    const r = await api("/api/weekly-trim/leave-out", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ volume: vol, left_out: leave }) });
    toast(r.detail, "ok");
    loadWeeklyTrim();
    if ($("#mtitle")?.textContent === "Snapshots · " + label) lhSnaps(vol, label);
  } catch (e) { toast(e.message, "bad"); }
};

window.weeklyTrimSwitch = async on => {
  try { const r = await api("/api/weekly-trim/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: on }) }); toast(r.detail, "ok"); loadWeeklyTrim(); }
  catch (e) { toast(e.message, "bad"); const box = $("#wt_on"); if (box) box.checked = !on; }
};

/* Move the trim to a weekday and hour of the cluster's choosing (#927): one
   when no backup runs, so the two don't read the same volume at once. */
window.weeklyTrimTime = () => {
  const slot = trimSlot(STATE.data.weeklyTrim);
  const days = TRIM_DAYS.map((name, i) => `<option value="${i}"${i === slot.weekday ? " selected" : ""}>${name}</option>`).join("");
  const hours = [...Array(24).keys()].map(h => `<option value="${h}"${h === slot.hour ? " selected" : ""}>${trimHour(h)}</option>`).join("");
  modal("Weekly trim time", `${UI.lead("Homestead trims every attached volume once a week, one at a time. Choose a time when no backup runs, because a trim during a backup slows both down. The time is in UTC.")}
    ${UI.fields(UI.field("Day", `<select id="wt_day">${days}</select>`), UI.field("Hour (UTC)", `<select id="wt_hour">${hours}</select>`))}
    <div class="ui-help">This week, under Schedules, shows the trim among the other jobs and marks a clash.</div>
    ${UI.actions(`<button class="btn pri" onclick="weeklyTrimTimeSave()">Save</button><button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>`)}`);
};
window.weeklyTrimTimeSave = async () => {
  const weekday = Number($("#wt_day")?.value), hour = Number($("#wt_hour")?.value);
  try {
    const r = await api("/api/weekly-trim/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ weekday, hour }) });
    toast(r.detail, "ok"); closeModal(); loadWeeklyTrim();
  } catch (e) { toast(e.message, "bad"); }
};

window.weeklyTrimRun = async () => {
  try {
    await api("/api/weekly-trim/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    toast("Weekly trim started. Its progress is shown in Jobs.", "ok");
    loadWeeklyTrim();
  } catch (e) { toast(e.message, "bad"); }
};


/* ---------------- restore tests (homestead_restore_test.py) ----------------
   Each app with Longhorn volumes: what a test restores, its last result, and
   Test now. Switched on, Homestead tests each app with backups monthly. */
const restoreWhen = at => at ? (typeof answerSince === "function" ? answerSince(at) : fmtAt(at)) : "";

async function loadRestoreTests() {
  const host = document.getElementById("restore-tests");
  const rows = document.getElementById("pf_rows");
  if (!host && !rows) return;
  // A list that cannot be read is kept as the error, so the next page paint says so too.
  try { STATE.data.restoreTests = await api("/api/restore-tests"); }
  catch (e) { STATE.data.restoreTests = { error: e.message }; }
  // Volumes: each row's restore test, and a failed one in the summary.
  if (!host) { protectVolumesPaint(); protectLinePaint(); return; }
  // Morphed in, prepared as the page paint prepares it, so rows that did not change stay put.
  const next = host.cloneNode(false);
  next.innerHTML = restoreTestsSection();
  enhanceActions(next);
  morph(host, next);
  loadAppIcons(host);
  // A box someone clicked keeps its own state through a morph: the setting decides it.
  const box = $("#rt_on");
  if (box && document.activeElement !== box) box.checked = !!STATE.data.restoreTests.enabled;
  if (window.applyRole) window.applyRole();
}

// The section as the page paints it: the last list while it is read again,
// and the placeholder only before the first (#834).
function restoreTestsSection(d = STATE.data.restoreTests) {
  if (!d) return `<div class="empty small"><span class="spin2"></span> Finding the newest backups of each app…</div>`;
  if (d.error) return `${UI.callout("warn", "Restore tests could not be listed", esc(d.error))}`;
  const row = r => {
    const last = r.last, restores = r.restores.map(x => `${x.claim} · ${x.backup}`).join(", ");
    const result = r.running ? UI.chip("testing now", "info")
      : last ? `${UI.chip(last.ok ? "passed" : "failed", last.ok ? "ok" : "bad")} <span class="dim xs">${esc(restoreWhen(last.at))}${last.seconds ? ` · ${Math.round(last.seconds / 60)} min` : ""}</span>`
      : '<span class="dim xs">never tested</span>';
    return `<tr><td class="cell-name"><div class="vm-name-cell">${appAvatar(r.name, r.icon)}<div class="vm-name-text"><b>${esc(r.name)}</b><div class="dim xs">${esc(r.ns)}</div></div></div></td>
      <td data-label="Restores" class="small">${r.restores.length ? esc(restores) : '<span class="dim">nothing: ' + esc(r.without.map(w => `${w.claim} has ${w.why}`).join("; ")) + "</span>"}
        ${r.restores.length && r.without.length ? `<div class="dim xs">Not tested: ${esc(r.without.map(w => `${w.claim} (${w.why})`).join("; "))}</div>` : ""}</td>
      <td data-label="Last test">${result}${last && !last.ok ? `<div class="dim xs restore-why">${esc(last.message || "")}</div>` : ""}</td>
      <td data-actions>${r.restores.length && !r.running ? actionBar([{ label: "Test now", icon: "play", run: `restoreTestRun(${jsq(r.ns)},${jsq(r.name)})`, need: "admin" }], { label: `Restore test for ${r.name}` }) : ""}</td></tr>`;
  };
  // The section is its own tab now: its header says what it is, so no heading of its own.
  return `<div class="between restore-head"><div class="dim xs" id="rt_off"${d.enabled ? " hidden" : ""}>Off · tests run only when Test now is chosen</div>
      <label class="switch" data-need="admin"><input type="checkbox" id="rt_on" ${d.enabled ? "checked" : ""} onchange="restoreTestsSwitch(this.checked)"> Test each app every ${d.every_days} days</label></div>
    ${UI.guide("How restore tests work", `<p>A test restores an app's newest backups into new volumes and starts a copy of the app on them. The copy has no network access, and its other volumes are empty, so it cannot change real data. The test checks that the copy starts and responds, then removes everything it created. One test runs at a time, outside the maintenance window, when Longhorn has room.</p>`)}
    ${d.apps.length ? `<div class="card flat pad0"><div class="tblwrap"><table class="tbl stack compact restore-table"><thead><tr><th>App</th><th>Restores</th><th>Last test</th><th data-nosort></th></tr></thead>
      <tbody>${d.apps.map(row).join("")}</tbody></table></div></div>` : '<div class="empty small">No app has volumes to test.</div>'}`;
}

window.restoreTestsSwitch = async on => {
  try { const r = await api("/api/restore-tests/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: on }) }); toast(r.detail, "ok"); const off = $("#rt_off"); if (off) off.hidden = on;
    if (STATE.data.restoreTests) STATE.data.restoreTests.enabled = on; }
  catch (e) { toast(e.message, "bad"); const box = $("#rt_on"); if (box) box.checked = !on; }
};

window.restoreTestRun = async (ns, name) => {
  try {
    await api("/api/restore-tests/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ns, name }) });
    toast(`Restore test of ${name} started. Its progress is shown in Jobs.`, "ok");
    loadRestoreTests();
  } catch (e) { toast(e.message, "bad"); }
};

/* ---------------- restore into an app (homestead_restore_swap.py, #743) ----------------
   The backup goes into a new volume and the app is moved onto it; if it does
   not come up it is swapped back on its own. The volume it left is kept as
   its previous volume until it expires (Keep stops that). */
const RESTORE_INTO = { plan: null, chosen: "" };
const keptFor = days => days ? `kept ${days} days, then deleted with a day's notice` : "kept until you delete it";
window.lhRestoreInto = async (backup, storageClass = "") => {
  modal("Restore into app", '<div class="empty"><span class="spin2"></span> Checking the app and its volume</div>', true);
  let p;
  try { p = await api(`/api/restore-swap/plan?backup=${encodeURIComponent(backup)}${storageClass ? `&storage_class=${encodeURIComponent(storageClass)}` : ""}`); }
  catch (e) { return void ($("#mbody").innerHTML = UI.error(e, { retry: `lhRestoreInto(${jsArg(backup)},${jsArg(storageClass)})`, dialog: true })); }
  RESTORE_INTO.plan = p; RESTORE_INTO.chosen = storageClass;
  // Not on the list, so the review blocks on it and asks for another (refused, or on neither list).
  const offCatalogue = !p.storage_classes.includes(p.storage_class);
  const app = p.app.name || "the app", title = $("#mtitle");
  if (title && p.app.name) { setModalTitle(`Restore into · ${p.app.name}`); syncDialogHead(); }
  const managed = p.managed && p.managed.by;
  $("#mbody").innerHTML = `${UI.lead(`The backup is restored into a new volume, and ${esc(app)} is moved onto it. If the app does not start, Homestead moves it back automatically.`)}
    ${UI.facts([["App", `${esc(p.app.namespace)}/${esc(app)}`], ["Volume", `<span class="mono small">${esc(p.claim)}</span>`],
      ["Backup", `<span class="mono small">${esc(p.backup)}</span>`], ["Taken", fmtWhenHtml(p.created)]])}
    ${UI.steps([{ title: `Restore into ${p.new_claim}`, detailHtml: `${esc(app)} keeps running meanwhile` },
      { title: `Stop ${app}` }, { title: `Point ${p.mount.volume || "its volume"} at ${p.new_claim}` }, { title: `Start ${app}` },
      { title: p.check === "uptime" ? "Wait until it is ready and responds" : "Wait until it is ready and stays ready" }])}
    ${UI.notices([...p.blockers.map(b => ["bad", b]), ...(managed ? [["warn", p.notices[0] || `Applied by ${managed}`]] : []),
      ["info", `${p.claim} is ${keptFor(p.keep_days)}.`]], p.blockers.length ? "This cannot start" : managed ? `Applied by ${managed}` : "")}
    ${(offCatalogue || storageClass) && p.storage_classes.length ? `<div class="f"><label>Storage class ${tip("Replica count, disk tags and other storage settings come from the class the restored volume goes on.")}</label>
      <select id="ri_sc" onchange="lhRestoreInto(${jsq(backup)},this.value)">${offCatalogue ? '<option value="" selected disabled>Choose a class</option>' : ""}${p.storage_classes.map(name =>
        `<option value="${esc(name)}" ${name === p.storage_class ? "selected" : ""}>${esc(name)}</option>`).join("")}</select></div>` : ""}
    ${managed ? UI.ack("ri_gitops", "Restore it anyway", { onchange: "restoreIntoReady()" }) : ""}
    ${UI.actions(UI.cancel() + UI.button("Restore into app", "restoreIntoStart()", { kind: "pri", id: "ri_go", icon: "rollback", attrs: 'data-need="admin"', disabled: !p.ready || !!managed }))}`;
  if (window.applyRole) window.applyRole();
};
window.restoreIntoReady = () => {
  const p = RESTORE_INTO.plan, button = $("#ri_go");
  if (p && button) button.disabled = !p.ready || (!!(p.managed && p.managed.by) && !$("#ri_gitops")?.checked);
};
window.restoreIntoStart = async () => {
  const p = RESTORE_INTO.plan, button = $("#ri_go");
  if (!p || !button) return;
  button.disabled = true;
  try {
    const r = await api("/api/restore-swap", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ backup: p.backup, namespace: p.app.namespace, app: p.app.name, claim: p.claim,
        new_name: p.new_claim, digest: p.digest, accept_gitops: !!$("#ri_gitops")?.checked,
        ...(RESTORE_INTO.chosen ? { storage_class: RESTORE_INTO.chosen } : {}) }) });
    toast(r.detail || "Restoring", "ok"); closeModal();
    if (window.refreshOperations) window.refreshOperations(true);
  } catch (e) { toast(e.message, "bad"); lhRestoreInto(p.backup, RESTORE_INTO.chosen); }
};

/* Previous volumes: what each app was moved off, and when it goes. */
const KEEP_CHOICES = [0, 3, 7, 14, 30, 90];
async function loadPreviousVolumes() {
  const host = document.getElementById("previous-volumes");
  const kept = document.getElementById("protect-backups");
  if (!host && !kept) return;
  let d;
  try { d = await api("/api/volumes/previous"); }
  catch (e) { if (host) host.innerHTML = UI.section("Previous volumes", UI.callout("warn", "Previous volumes could not be listed", esc(e.message))); return; }
  STATE.data.previousVolumes = d;
  // Volumes: the line of what is kept counts them.
  if (!host) { if (STATE.data.lhBackupVolumes !== undefined && protectSection() === "volumes") kept.innerHTML = protectKept(STATE.data.lhBackupVolumes, d); return; }
  const choices = KEEP_CHOICES.includes(d.keep_days) ? KEEP_CHOICES : [...KEEP_CHOICES, d.keep_days].sort((a, b) => a - b);
  const choice = `<label class="small" data-need="admin">Keep for <select id="pv_days" onchange="previousKeepDays(this.value)">${choices.map(n =>
    `<option value="${n}" ${n === d.keep_days ? "selected" : ""}>${n ? `${n} days` : "until deleted"}</option>`).join("")}</select></label>`;
  const when = v => v.kept ? UI.chip("kept", "info")
    : v.expires_at ? UI.chip(`deleted ${fmtAt(v.expires_at)}`, v.reminded_at ? "warn" : "") : '<span class="dim xs">kept until deleted</span>';
  const why = { "restored": "replaced by a restore", "not-started": "the app did not start on it", "not-used": "restore not used", "swapped-back": "left by a swap back" };
  const row = v => `<tr><td><b class="mono small">${esc(v.name)}</b><div class="dim xs">${esc(v.namespace)} · ${esc(v.size)}</div></td>
      <td data-label="App">${esc(v.app)}<div class="dim xs">runs on ${esc(v.replaced_by)}</div></td>
      <td data-label="Why" class="small">${esc(why[v.reason] || v.reason)}<div class="dim xs">${esc(fmtAt(v.replaced_at))}</div></td>
      <td data-label="Goes">${when(v)}${v.in_use ? " " + UI.chip("in use", "info") : ""}</td>
      <td data-actions>${actionBar([
        v.can_swap_back && !v.in_use ? { label: "Swap back", icon: "rollback", run: `previousSwapBack(${jsq(v.namespace)},${jsq(v.name)})`, need: "admin" } : null,
        v.kept ? { label: "Let it expire", run: `previousKeep(${jsq(v.namespace)},${jsq(v.name)},false)`, need: "admin" }
          : { label: "Keep", run: `previousKeep(${jsq(v.namespace)},${jsq(v.name)},true)`, need: "operator", tip: "Keep it until it is deleted." },
        { label: "Delete", run: `volumeDelete({name:${jsq(v.volume)},pvc_name:${jsq(v.name)},namespace:${jsq(v.namespace)}})`, need: "admin", danger: true }], { label: `Previous volume ${v.name}` })}</td></tr>`;
  host.innerHTML = UI.section("Previous volumes", d.volumes.length
    ? `<div class="card flat pad0"><div class="tblwrap"><table class="tbl stack compact"><thead><tr><th>Volume</th><th>App</th><th>Why</th><th>Goes</th><th data-nosort></th></tr></thead>
      <tbody>${d.volumes.map(row).join("")}</tbody></table></div></div>`
    : UI.empty("None. When an app is restored from a backup, the volume it moved off is kept here."), choice);
  if (window.applyRole) window.applyRole();
}
window.previousKeepDays = async value => {
  // A shorter time, or a time after "until deleted", brings deletions forward: ask first.
  const d = STATE.data.previousVolumes || {}, days = +value, before = d.keep_days;
  if (days && (!before || days < before)) {
    const due = (d.volumes || []).filter(v => !v.kept && v.replaced_at && v.replaced_at + days * 86400 <= Date.now() / 1000 + 86400).length;
    const said = due ? `${due} previous volume${due === 1 ? " is" : "s are"} then due; each still gets a day's notice first.`
      : "Each previous volume still gets a day's notice before it is deleted.";
    if (!(await ask(`Keep previous volumes ${days} days?` + String.fromCharCode(10, 10) + said,
        { title: "Keep previous volumes", ok: `Keep ${days} days`, danger: !!due }))) return loadPreviousVolumes();
  }
  try {
    const r = await api("/api/volumes/previous/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ keep_days: +value }) });
    toast(r.detail, "ok"); loadPreviousVolumes();
  } catch (e) { toast(e.message, "bad"); loadPreviousVolumes(); }
};
window.previousKeep = async (namespace, name, keep) => {
  if (!keep && !(await ask(`Let ${name} expire?` + String.fromCharCode(10, 10) + "It is deleted when its time is up, after a day's notice.",
      { title: "Let the volume expire", ok: "Let it expire", danger: true }))) return;
  try {
    const r = await api("/api/volumes/previous/keep", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ namespace, name, keep }) });
    toast(r.detail, "ok"); loadPreviousVolumes();
  } catch (e) { toast(e.message, "bad"); }
};
window.previousSwapBack = (namespace, name) => {
  const v = ((STATE.data.previousVolumes || {}).volumes || []).find(x => x.namespace === namespace && x.name === name);
  if (!v) return toast("That volume is no longer listed; refresh the page", "bad");
  modal(`Swap back · ${v.app}`, `${UI.lead(`${esc(v.app)} is stopped, pointed back at ${esc(v.name)} and started again. If it does not come up, it is moved back to ${esc(v.replaced_by)} on its own.`)}
    ${UI.facts([["App", `${esc(v.namespace)}/${esc(v.app)}`], ["Runs on now", `<span class="mono small">${esc(v.replaced_by)}</span>`],
      ["Moves to", `<span class="mono small">${esc(v.name)}</span>`]])}
    ${UI.notices([...(v.managed ? [["warn", `${v.app} is applied by ${v.managed}: its next sync puts ${v.replaced_by} back.`]] : []),
      ["info", `${v.replaced_by} becomes its previous volume, ${keptFor((STATE.data.previousVolumes || {}).keep_days)}.`]], v.managed ? `Applied by ${v.managed}` : "")}
    ${v.managed ? UI.ack("pv_gitops", "Swap it back anyway", { onchange: "$('#pv_go').disabled=!this.checked" }) : ""}
    ${UI.actions(UI.cancel() + UI.button("Swap back", `previousSwapBackGo(${jsArg(namespace)},${jsArg(name)})`, { kind: "pri", id: "pv_go", icon: "rollback", attrs: 'data-need="admin"', disabled: !!v.managed }))}`, true);
  if (window.applyRole) window.applyRole();
};
window.previousSwapBackGo = async (namespace, name) => {
  const v = ((STATE.data.previousVolumes || {}).volumes || []).find(x => x.namespace === namespace && x.name === name), button = $("#pv_go");
  if (!v || !button) return;
  button.disabled = true;
  try {
    const r = await api("/api/volumes/previous/swap-back", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ namespace, name, digest: v.digest, accept_gitops: !!$("#pv_gitops")?.checked }) });
    toast(r.detail || "Swapping back", "ok"); closeModal();
    if (window.refreshOperations) window.refreshOperations(true);
    loadPreviousVolumes();
  } catch (e) { toast(e.message, "bad"); closeModal(); loadPreviousVolumes(); }
};
