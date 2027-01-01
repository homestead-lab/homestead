/* Homestead's own updates: its release, and the helpers it runs beside it
   (the SMB and NFS servers, the object store moves use). They are not apps -
   the Containers page hides them with the platform - so they are updated
   from here: a button on the top bar that appears when one is waiting, the
   dialog it opens, and a card under Settings › Updates. The update itself is
   the same reviewed rollout an app gets (reviewImageActions), Homestead last. */
const HOMESTEAD_PARTS = { self: "Homestead", smb: "SMB server", nfs: "NFS server", objectstore: "Object store" };
const HOMESTEAD_RELEASES = "https://github.com/homestead-lab/homestead/releases";
let HOMESTEAD_CHANNEL_SAVING = false;

function homesteadChannelPicker() {
  const channel = STATE.data.appSettings?.updates?.channel || STATE.data.imageUpdates?.channel || "prod";
  return `<div class="srows">${settingRow("Release channel",
    "Prod has stable releases. Dev has preview releases. Changing the channel checks for a release, and installing it still needs a review.",
    `<select aria-label="Homestead release channel" data-need="admin" onchange="homesteadChannelSave(this.value)" ${HOMESTEAD_CHANNEL_SAVING || !can("admin") ? "disabled" : ""}>
      <option value="prod" ${channel === "prod" ? "selected" : ""}>Prod · stable</option>
      <option value="dev" ${channel === "dev" ? "selected" : ""}>Dev · preview</option></select>`)}</div>`;
}

window.homesteadChannelSave = async channel => {
  if (HOMESTEAD_CHANNEL_SAVING) return;
  HOMESTEAD_CHANNEL_SAVING = true;
  homesteadUpdateRepaint();
  try {
    STATE.data.appSettings = await api("/api/image-updates/channel", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ channel }) });
    STATE.data.imageUpdates = null;
    STATE.data.imageUpdateMap = {};
    homesteadUpdateRepaint();
    await loadImageUpdates(true, true, "homestead");
    toast(`${channel === "dev" ? "Dev" : "Prod"} channel saved`, "ok");
  } catch (error) { toast(error.message, "bad"); }
  finally { HOMESTEAD_CHANNEL_SAVING = false; homesteadUpdateRepaint(); }
};

const imageCheckUnavailable = part => part.images?.some(image => image.error);

function homesteadUpdates() {
  const report = STATE.data.imageUpdates;
  const parts = HomesteadUpdateState.homesteadWorkloads(report);
  const self = parts.find(w => w.homestead === "self");
  const release = (self?.images || []).find(i => i.available && i.candidate_tag)?.candidate_tag || "";
  return { report, parts, self, release, waiting: parts.filter(w => w.available),
    failed: parts.filter(imageCheckUnavailable) };
}

function paintHomesteadNotice() {
  const notice = $("#homesteadNotice");
  if (notice) {
    const { waiting, release } = homesteadUpdates();
    notice.classList.toggle("hidden", !waiting.length);
    const words = release ? `Homestead ${release} is available`
      : `${waiting.length} Homestead helper update${waiting.length === 1 ? "" : "s"}`;
    notice.title = words;
    notice.setAttribute("aria-label", words);
    const label = $("#homesteadNoticeText");
    if (label) label.textContent = release ? `v${release}` : "Helpers";
  }
  paintBell();
  homesteadUpdateCardPaint();
}

/* The bell reports available updates and failed jobs. Registry lookup
   warnings stay in Image updates, even when other apps have updates. */
function paintBell() {
  const bell = $("#bell");
  if (!bell) return;
  const { waiting, release } = homesteadUpdates();
  const images = window.BELL?.images || 0;
  const row = (run, iconName, text, cls = "") => `<button class="${cls}" onclick="closeNotifications();${run}">${icon(iconName)}${esc(text)}</button>`;
  // Background jobs: running ones at the top, with their progress; a failed
  // one stays under Needs you until it is dismissed.
  const operations = STATE.data.operations || [];
  const paused = operations.filter(op => window.moveNeedsAttention?.(op));
  const active = operations.filter(op => !paused.includes(op) && (window.operationActive ? operationActive(op) : !["succeeded", "failed", "cancelled"].includes(op.status)));
  const failedJobs = operations.filter(op => op.status === "failed");
  // A job in the bell opens the job itself, not the page it is about.
  const jobRow = op => `<button class="bell-job" onclick="closeNotifications();openJob(${jsq(op.id || "")})">
      <span class="bell-job-top"><b>${esc(op.title)}</b><span>${op.progress != null ? `${Math.round(op.progress)}%` : esc(op.status)}</span></span>
      <span class="bell-job-msg">${esc(op.message || op.status || "")}</span>
      ${op.progress != null && Number.isFinite(Number(op.progress)) ? `<span class="jobmeter"><span style="width:${Math.max(0, Math.min(100, Number(op.progress)))}%"></span></span>` : ""}</button>`;
  // AI agents' requests have a line of their own, which opens them, so
  // their alerts are not counted twice.
  const waitingAgents = window.PWA_ALERTS?.report?.agents?.pending || 0;
  const report = window.PWA_ALERTS?.report;
  const pending = (report?.active || []).filter(a=>!a.acknowledged && a.category !== "agents");
  const security = pending.filter(a=>/^hostos:[^:]+:security$/.test(a.key) && !a.stale);
  const alerts = pending.filter(a=>!security.includes(a)), alertCount=alerts.length;
  const securityLabel = security.length ? `Security updates on ${plural(security.length, "host")}` : "";
  const offer = report?.cluster_update;
  const upgrades = operations.filter(op => ["combination-move", "platform-upgrade"].includes(op.kind));
  // Dismissing a successful job before the next alert poll must not bring
  // the old offer back from the browser's cached response.
  if (offer && upgrades.some(op => op.status === "succeeded" && Date.parse(op.finished_at) >= offer.checked * 1000)) {
    report.cluster_update = null;
  }
  const current = STATE.data.clusterCurrent;
  const superseded = offer && current && current.report === STATE.data.components
    && current.strategy === offer.strategy && current.report.checked >= offer.checked;
  const cluster = report?.cluster_update && !superseded && !upgrades.some(op =>
    !["succeeded","failed","cancelled"].includes(op.status) || Date.parse(op.finished_at) >= offer.checked * 1000);
  // A waiting request needs a person but is not an error; alerts are red
  // only while one of them is critical.
  // Alerts that could not be refreshed are said: the counts are the last read, not now (#620).
  const alertsUnread = window.PWA_ALERTS?.unread || "";
  const rows = [
    ...paused.map(op => row(`openJob(${jsq(op.id)})`, "alert", op.move.review_recovery
      ? "Upgrade paused · Review recovery" : "Upgrade paused · Check Jobs", "warn")),
    alertsUnread ? row("pwaAlertsDialog()", "alert", `${window.PWA_ALERTS?.report ? "The alerts could not be read just now · These counts are from the last read." : "The alerts could not be read."} ${alertsUnread}`, "warn") : "",
    waitingAgents ? row("go('agents')", "chip", `${plural(waitingAgents, "AI agent request")} waiting for approval`, "warn") : "",
    alertCount ? row("pwaAlertsDialog()", "alert", plural(alertCount, "active alert"), alerts.some(a => a.severity === "critical") ? "danger" : "warn") : "",
    securityLabel ? row(window.reviewSecurityUpdates && can("admin") ? "reviewSecurityUpdates()" : "openOperation('/settings?tab=updates#settingsHostUpdates')", "shield", securityLabel, "warn") : "",
    cluster ? row("openOperation('/settings?tab=updates#settingsComponents')", "update", offer.title) : "",
    waiting.length ? row("homesteadUpdateDialog()", "update", release ? `Homestead ${release} is available` : plural(waiting.length, "Homestead helper update")) : "",
    images ? row("imageUpdateCenter()", "box", plural(images, "container update")) : "",
    ...failedJobs.slice(0, 3).map(op => row(`openJob(${jsq(op.id || "")})`, "alert", `${op.title} failed`, "danger")),
  ].filter(Boolean);
  const count = waitingAgents + alertCount + images + (waiting.length ? 1 : 0) + failedJobs.length + paused.length + (cluster ? 1 : 0) + (securityLabel ? 1 : 0);
  const words = [cluster ? offer.title : "", securityLabel, waitingAgents ? plural(waitingAgents, "AI agent request") : "", alertCount ? plural(alertCount,"active alert") : "", active.length ? `${plural(active.length, "job")} running` : "", waiting.length ? (release ? `Homestead ${release}` : "Homestead helpers") : "", images ? plural(images, "container update") : "",
    paused.length ? "Upgrade paused" : "", failedJobs.length ? plural(failedJobs.length, "failed job") : "", alertsUnread ? "alerts not read" : ""].filter(Boolean).join(", ") || "Nothing needs attention";
  const badge = $("#bellCount"), summary = bell.querySelector("summary");
  if (badge) { badge.textContent = count; badge.classList.toggle("hidden", !count); }
  if (summary) { summary.setAttribute("data-tip", words); summary.setAttribute("aria-label", `Notifications: ${words}`); }
  bell.classList.toggle("has-news", count > 0 || !!alertsUnread);
  bell.classList.toggle("running", active.length > 0);
  const html = (active.length ? `<div class="bell-head">Running now</div>${active.slice(0, 4).map(jobRow).join("")}` : "")
    + (rows.length ? `<div class="bell-head">Needs attention</div>${rows.join("")}` : active.length ? "" : '<div class="bell-empty">Nothing needs attention</div>')
    + `<button class="bell-all" onclick="closeNotifications();pwaAlertsDialog()">All alerts</button>`
    + (operations.length ? `<button class="bell-all" onclick="closeNotifications();jobsDialog()">All jobs · ${operations.length}</button>` : "");
  for(const host of [$("#bellPop"),$("#notificationsDialogList")])if(host){const next=host.cloneNode(false);next.innerHTML=html;morph(host,next);}
}
window.paintBell = paintBell;
window.paintHomesteadNotice = paintHomesteadNotice;

/* ---------- linked clusters ----------
   Each linked Homestead's own parts, asked through this one's relay, so one
   review can update them all. A cluster from before 2.8.220 does not tag its
   parts: its Homestead is the Deployment named homestead. Nothing is picked
   until someone ticks it. */
const FLEET_UPDATES = { rows: {}, picked: new Set(), loading: false, at: 0, local: null };
const localPicked = waiting => waiting.length > 0 && FLEET_UPDATES.local !== false;
window.homesteadLocalPick = on => { FLEET_UPDATES.local = !!on; homesteadUpdateRepaint(); };

function linkedMembers() {
  return (window.FLEET?.view?.linked ? FLEET.view.members || [] : []).filter(m => !m.self);
}

function remoteParts(report) {
  return (report?.workloads || []).map(w => ({ ...w, homestead: w.homestead || (w.name === "homestead" ? "self" : "") }))
    .filter(w => w.homestead)
    .sort((a, b) => Number(b.homestead === "self") - Number(a.homestead === "self"));
}

async function fleetUpdatesLoad(force = false) {
  const members = linkedMembers();
  if (!members.length || FLEET_UPDATES.loading || (!force && Date.now() - FLEET_UPDATES.at < 60000)) return;
  FLEET_UPDATES.loading = true;
  homesteadUpdateRepaint();
  await Promise.all(members.map(async m => {
    if (!m.reachable) { FLEET_UPDATES.rows[m.id] = { member: m, error: m.error || "not answering" }; return; }
    try {
      // Only its Homestead parts are shown, so only they are checked afresh.
      const report = await api(`/api/image-updates${force ? "?force=1&only=homestead" : ""}`, { headers: { "X-Homestead-Cluster": m.id }, keep: true });
      FLEET_UPDATES.rows[m.id] = { member: m, parts: remoteParts(report), channel: report.channel || "prod" };
    } catch (error) {
      FLEET_UPDATES.rows[m.id] = { member: m, error: error.message };
    }
  }));
  for (const id of [...FLEET_UPDATES.picked]) if (!(FLEET_UPDATES.rows[id]?.parts || []).some(w => w.available)) FLEET_UPDATES.picked.delete(id);
  FLEET_UPDATES.loading = false;
  FLEET_UPDATES.at = Date.now();
  homesteadUpdateRepaint();
}

/* One row per cluster - this one first - with its tickbox on the left and
   what it would change, the same on a phone. */
function clusterUpdateRow({ name, self = false, meta, state, pick = "", picked = false, pickable = false, detail = "" }) {
  const box = pick ? `<input type="checkbox" ${picked ? "checked" : ""} ${pickable ? "" : "disabled"} onchange="${pick}"
      aria-label="Update ${esc(name)}">` : "";
  return `<label class="hs-cluster${pick ? "" : " single"}${pickable ? "" : " fixed"}">${box}
    <span class="hs-cluster-main"><span class="hs-cluster-name"><b>${esc(name)}</b>${self ? UI.chip("This cluster", "neutral") : ""}</span>
      <span class="dim xs mono hs-cluster-meta">${meta}</span>${detail}</span>
    <span class="hs-cluster-state">${state}</span></label>`;
}

function fleetUpdateRows() {
  return linkedMembers().map(m => {
    const row = FLEET_UPDATES.rows[m.id];
    const self = row?.parts?.find(w => w.homestead === "self");
    const release = (self?.images || []).find(i => i.available && i.candidate_tag)?.candidate_tag || "";
    const waiting = (row?.parts || []).filter(w => w.available);
    const state = !row ? UI.chip("checking…", "neutral")
      : row.error ? UI.chip("not answering", "bad", { tip: row.error })
      : waiting.length ? UI.chip(release ? `${m.version || "?"} → ${release}` : `${waiting.length} helper update${waiting.length === 1 ? "" : "s"}`, "warn")
      : row.parts?.some(imageCheckUnavailable) ? UI.chip("Check unavailable", "warn")
      : UI.chip("up to date", "ok");
    return clusterUpdateRow({ name: m.name, state, pick: `fleetUpdatePick(${jsq(m.id)}, this.checked)`,
      picked: FLEET_UPDATES.picked.has(m.id), pickable: waiting.length > 0,
      meta: `${m.version ? `v${esc(m.version)}` : "version unknown"}${row?.channel ? ` · ${row.channel === "dev" ? "Dev" : "Prod"}` : ""}${m.url ? ` · ${esc(m.url)}` : ""}` });
  }).join("");
}

window.fleetUpdatePick = (id, on) => {
  if (on) FLEET_UPDATES.picked.add(id); else FLEET_UPDATES.picked.delete(id);
  homesteadUpdateRepaint();
};
window.fleetUpdatesLoad = fleetUpdatesLoad;

function pickedFleetItems() {
  return [...FLEET_UPDATES.picked].flatMap(id => {
    const row = FLEET_UPDATES.rows[id];
    return (row?.parts || []).filter(w => w.available)
      .map(w => ({ ns: w.ns, name: w.name, part: w.homestead, cluster: id, clusterName: row.member.name }));
  });
}

function homesteadUpdateRepaint() {
  const body = $("#hsUpdateBody");
  if (body) { body.innerHTML = homesteadUpdateBody(); if (window.applyRole) applyRole(); }
  homesteadUpdateCardPaint();
}

function homesteadUpdateBody(inCard = false) {
  const { report, parts, self, release, waiting, failed } = homesteadUpdates();
  const picker = homesteadChannelPicker();
  if (!report) return '<div class="empty small"><span class="spin2"></span> Asking the registries…</div>' + picker;
  const checked = checkedAgo(), linked = linkedMembers();
  // The channel's newest is older than this build: said, never offered.
  const behind = (self?.images || []).map(i => i.channel_behind).find(Boolean) || "";
  const head = release
    ? `<div class="hs-release"><span class="dim xs">NEW RELEASE</span><b>Homestead ${esc(release)}</b>
        <span class="dim small"><a href="${safeHref(`${HOMESTEAD_RELEASES}/tag/v${release}`)}" target="_blank" rel="noopener">What's new ${icon("ext")}</a></span></div>`
    : `<div class="hs-release current"><span class="dim xs">RELEASE</span><b>Homestead v${esc(HOMESTEAD_VERSION)}</b>
        <span class="dim small">${failed.length ? "Release check needs attention" : waiting.length ? "A helper has an update" : "Up to date"}${checked ? ` · ${esc(checked)}` : ""} · <a href="${safeHref(HOMESTEAD_RELEASES)}" target="_blank" rel="noopener">releases ${icon("ext")}</a></span>
        ${behind ? `<span class="dim small hs-behind">${esc(channelBehindWords(behind, report))}</span>` : ""}</div>`;
  // This cluster's row: its version, and each part that would change.
  const me = (window.FLEET?.view?.members || []).find(m => m.self);
  const channel = (STATE.data.appSettings?.updates?.channel || report.channel || "prod") === "dev" ? "Dev" : "Prod";
  const localState = waiting.length
    ? UI.chip(release ? `${HOMESTEAD_VERSION} → ${release}` : `${waiting.length} helper update${waiting.length === 1 ? "" : "s"}`, "warn")
    : failed.length ? UI.chip("Check unavailable", "warn") : UI.chip("up to date", "ok");
  const changing = parts.filter(w => w.available || imageCheckUnavailable(w));
  const detail = changing.length > (release ? 1 : 0) ? `<span class="hs-cluster-parts">${changing.map(w => {
    const failure = (w.images || []).find(i => i.error)?.error;
    return `<span class="dim xs">${esc(HOMESTEAD_PARTS[w.homestead] || w.name)} · ${esc(failure ? "check unavailable" : updateVersions(w) || "update available")}</span>`;
  }).join("")}</span>` : "";
  const picking = linked.length > 0;
  const rows = clusterUpdateRow({ name: me?.name || "This Homestead", self: picking, state: localState, detail,
      meta: `v${esc(HOMESTEAD_VERSION)} · ${channel}`, pick: picking ? "homesteadLocalPick(this.checked)" : "",
      picked: localPicked(waiting), pickable: waiting.length > 0 }) + fleetUpdateRows();
  // The button says which clusters it updates.
  const others = [...FLEET_UPDATES.picked].filter(id => FLEET_UPDATES.rows[id]).length;
  const here = localPicked(waiting) ? 1 : 0, count = here + others;
  const one = others === 1 && !here ? FLEET_UPDATES.rows[[...FLEET_UPDATES.picked][0]]?.member?.name : "";
  const label = !count ? "" : count > 1 ? `Update ${count} clusters`
    : here ? (release ? `Update to ${release}` : `Update ${waiting.length === 1 ? "helper" : "helpers"}`) : `Update ${one || "1 cluster"}`;
  return `${head}
    <div class="hs-clusters" role="group" aria-label="${picking ? "Clusters to update" : "This cluster"}">${rows}</div>
    ${label || picking ? `<p class="dim small hs-note">${picking ? "Ticked clusters update one after another, linked ones first and this one last, so every linked Homestead stays on one release. " : ""}${inCard ? "" : "Each part restarts while it changes, and this page reconnects. "}Nothing changes until it is reviewed.</p>` : ""}
    ${(() => {
      const main = label ? `<button class="btn pri" data-need="operator" onclick="homesteadUpdateReview()" ${HOMESTEAD_CHANNEL_SAVING ? "disabled" : ""}>${esc(label)}</button>` : "";
      const check = `<button class="btn" onclick="homesteadUpdateCheck(this)" ${HOMESTEAD_CHANNEL_SAVING || FLEET_UPDATES.loading ? "disabled" : ""}>${FLEET_UPDATES.loading ? "Checking…" : `${icon("refresh")}Check now`}</button>`
        + (self ? `<button class="btn" data-need="admin" onclick="homesteadReleaseAsk()">Install a release…</button>` : "");
      // In the dialog the update is the footer's main action, so it stays in reach on a phone.
      return inCard ? `<div class="row hs-actions">${main}${check}</div><div class="hs-channel">${picker}</div>`
        : `<div class="row hs-actions">${check}</div><div class="hs-channel">${picker}</div>${UI.actions(UI.cancel("Close") + main)}`;
    })()}`;
}

/* A dev build ahead of prod, or a prod release ahead of the last dev
   build: Homestead stays on it until its channel publishes a newer one. */
function channelBehindWords(behind, report) {
  const dev = (STATE.data.appSettings?.updates?.channel || report?.channel || "prod") === "dev";
  return `${dev ? "Dev" : "Prod"}'s newest is v${behind}, older than this ${/-dev\./.test(HOMESTEAD_VERSION) ? "preview" : "release"}: `
    + `Homestead stays on v${HOMESTEAD_VERSION} until ${dev ? "a newer preview" : "a newer prod release"} is published.`;
}

window.homesteadUpdateDialog = async () => {
  modal("Homestead updates", `<div class="ui-stack hs-update" id="hsUpdateBody">${homesteadUpdateBody()}</div>`);
  fleetUpdatesLoad();
  if (!STATE.data.imageUpdates) {
    await loadImageUpdates(false, true);
    homesteadUpdateRepaint();
  }
  if (window.applyRole) applyRole();
};

/* One review for everything ticked: the linked clusters first, each
   helpers-then-Homestead, and this Homestead last, since the others are
   reached through it. */
window.homesteadUpdateReview = () => {
  const { waiting } = homesteadUpdates();
  const items = [...pickedFleetItems(), ...(localPicked(waiting) ? waiting.map(w => ({ ns: w.ns, name: w.name, part: w.homestead })) : [])];
  if (!items.length) return toast("Tick a cluster to update", "bad");
  return reviewImageActions(items);
};

/* Homestead on a release you name, for when its own check cannot offer one:
   in 2.8.333 a broken registry reader failed every check, its own included,
   so it could not find its own fix (#1077). Reviewed like any update. */
window.homesteadReleaseAsk = () => {
  const { self, failed } = homesteadUpdates();
  if (!self) return toast("Homestead itself is not in the update report yet: check again", "bad");
  modal("Install a Homestead release", `<div class="ui-stack">
    <p class="ui-lead">For when Homestead cannot offer the release needed${failed.length ? ", as now, because its release check failed" : ""}. Enter a release from the <a href="${safeHref(HOMESTEAD_RELEASES)}" target="_blank" rel="noopener">releases page ${icon("ext")}</a>. It is reviewed before anything changes.</p>
    ${UI.field("Release", `<input id="hsReleaseName" placeholder="2.8.334" autocomplete="off" spellcheck="false" onkeydown="if(event.key==='Enter')homesteadReleaseReview()">`, { help: `This Homestead runs v${esc(HOMESTEAD_VERSION)}. A preview is named like 2.8.334-dev.1.` })}
    ${UI.actions(UI.button("Review", "homesteadReleaseReview()", { kind: "pri" }), UI.cancel())}</div>`);
  setTimeout(() => $("#hsReleaseName")?.focus(), 0);
};
window.homesteadReleaseReview = () => {
  const { self } = homesteadUpdates();
  const version = ($("#hsReleaseName")?.value || "").trim().replace(/^v/, "");
  if (!/^\d+\.\d+\.\d+(-dev\.\d+)?$/.test(version)) return toast("Name a release, such as 2.8.334 or 2.8.334-dev.1", "bad");
  return reviewImageActions([{ ns: self.ns, name: self.name, part: "self", version }]);
};

window.homesteadUpdateCheck = async button => {
  if (button) { button.disabled = true; button.textContent = "Checking…"; }
  // Homestead's own parts only: checking every app's registry is Containers' job.
  const report = await loadImageUpdates(true, true, "homestead");
  if (report) {
    const { release, waiting, failed } = homesteadUpdates();
    if (!waiting.length && failed.length) toast("Some Homestead images could not be checked. Try again later.", "warn");
    else toast(release ? `Homestead ${release} is available` : waiting.length ? "A Homestead helper has an update" : "Homestead is up to date", "ok");
  } else {
    toast("Could not check for Homestead updates. Try again later.", "warn");
    if (button) { button.disabled = false; button.innerHTML = `${icon("refresh")}Check now`; }
  }
  if (linkedMembers().length) await fleetUpdatesLoad(true);
  homesteadUpdateRepaint();
};

/* Settings › Updates: always there, current or not. */
function homesteadUpdateCardPaint() {
  const card = $("#homesteadUpdateCard");
  if (!card) return;
  card.innerHTML = UI.moduleHeader("Homestead updates", `Homestead and its built-in services
    ${tip("Includes the SMB and NFS servers and the object store used for moves. Installation always requires review. Container update policy is also under Settings → Updates.")}`) +
    `<div class="ui-stack">${homesteadUpdateBody(true)}</div>`;
  if (window.applyRole) applyRole();
  fleetUpdatesLoad();
}
window.homesteadUpdateCardPaint = homesteadUpdateCardPaint;

/* Where each part of Homestead is looked after, from its row on Containers. */
window.homesteadPartManage = part => {
  if (part === "objectstore") { settingsTab("fleet"); return go("settings"); }
  if (part === "smb" || part === "nfs") return go("shares");
  settingsTab("updates");
  go("settings");
};

const homesteadNoticeButton = $("#homesteadNotice");
if (homesteadNoticeButton) {
  homesteadNoticeButton.onclick = () => homesteadUpdateDialog();
  homesteadNoticeButton.onkeydown = event => {
    if (event.key === "Enter" || event.key === " ") { event.preventDefault(); homesteadUpdateDialog(); }
  };
}

// Phones use the standard dialog: a labelled surface with focus, scroll and Close.
window.closeNotifications=()=>{
  const bell=$("#bell");if(bell){bell.open=false;if(bell.shell)closeActionMenu(bell);}
  if($("#notificationsDialogList"))closeModal();
};
window.notificationsDialog=()=>{
  closeNotifications();
  modal("Notifications",`<div id="notificationsDialogList" class="notification-center"></div>${UI.actions(UI.cancel("Close"))}`,true,"notifications");
  paintBell();
};
// On a phone the bell opens Notifications as a dialog; wider, its own menu opens
// (#906: a listener, not an inline handler, so a tap before boot calls nothing).
globalThis.document?.querySelector?.("#bell > summary")?.addEventListener?.("click", event => {
  if (typeof hideTooltip === "function") hideTooltip(event.currentTarget);
  if (matchMedia("(max-width:900px)").matches) { event.preventDefault(); window.notificationsDialog(); }
});
