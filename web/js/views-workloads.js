/* Homestead Containers: the list's entry, the update badges and the Image updates center (#911). One of the scripts views-workloads.js was split into; they share the page's globals and load in the order index.html lists them. */
/* Containers, Deploy, App Store */

async function viewWorkloads() {
  const data = STATE.data, now = Date.now();
  const check = !STATE.refreshRead?.quiet || data.workloadVisit !== window.NAV_TOKEN ||
    !data.workloadChecked || now - data.workloadChecked >= 60000;
  const visit = window.NAV_TOKEN;
  if (check) { data.workloadVisit = visit; data.workloadChecked = now; }
  // Update badges, GitOps and leftovers start beside the list but never hold
  // it: the list is drawn when it answers, and drawn again once they settle.
  // The paint skip makes that second draw free when nothing changed.
  let sideDone = false;
  const side = Promise.allSettled([check && loadImageUpdates(false, true), check && gitopsLoad(),
    typeof releasedVolumesLoad === "function" && releasedVolumesLoad(STATE.refreshRead?.signal)])
    .then(() => { sideDone = true; });
  [data.wl] = await Promise.all([api("/api/workloads", { home: true }), loadUptime()]);
  renderWorkloads();
  if (!sideDone) side.then(() => {
    if (STATE.view === "workloads" && window.NAV_TOKEN === visit && $("#modal").classList.contains("hidden")) renderWorkloads();
  });
}

/* An app's old Released volumes and the space they hold (storage-leftovers.js). */
const workloadReleasedRow = (w, detail = false) => !remoteRow(w) && typeof appReleasedRow === "function" ? appReleasedRow(w, detail) : "";

const updateKey = (ns, name) => `${ns}/${name}`;
const workloadUpdate = (ns, name) => (STATE.data.imageUpdateMap || {})[updateKey(ns, name)];

/* An app something else updates - Flux, Argo CD, or as an administrator
   marked it (#296). Its update stays a notice; the action is not offered,
   because a change made here would be undone at the owner's next sync. */
const updateOwner = update => update?.managed?.by ? update.managed : null;
function updateOwnerTip(owner) {
  return owner.detected
    ? `Updated by ${owner.by}${owner.source ? ` (${owner.source})` : ""}. Homestead shows when a newer image exists. Change it in ${owner.by}.`
    : `Marked as updated elsewhere: ${owner.by}. Homestead shows when a newer image exists. Clear the mark under Image updates to update it here.`;
}
function updateOwnerPill(update, slim = false) {
  const owner = updateOwner(update);
  if (!owner) return "";
  return UI.chip(`${update.available ? "update in " : "updated by "}${owner.by}`, "info", { size: slim ? "slim" : "", tip: updateOwnerTip(owner) });
}
window.markUpdatesElsewhere = async (ns, name) => {
  const by = await askText(`What updates ${name}, for example Renovate, CI or git? Homestead then shows its updates as a notice and does not offer to update it here.`,
    "", {title:"Updated elsewhere", placeholder:"Renovate", ok:"Mark"});
  if (by === null) return;
  if (!by.trim()) return toast("Say who updates it", "bad");
  await setUpdateOwner(ns, name, by.trim());
};
window.clearUpdatesElsewhere = (ns, name) => setUpdateOwner(ns, name, "");
/* An admin's override of a wrong Flux or Argo CD detection (#1796): marks
   left behind after a move away from GitOps, or a label another tool sets.
   Homestead then updates the app; the tool's marks stay as they are. */
window.overrideMarks = async (ns, name, by) => {
  if (!(await ask(`Homestead then offers updates, tiers, reservations and start order, and ignores the ${by} marks on the app.\n\nIf ${by} still applies the app, ${by} puts back its own version at its next sync.`,
    {title:`Override marks · ${name}`, ok:"Override marks"}))) return;
  await setUpdateOwner(ns, name, null, true);
};
window.handBackUpdates = (ns, name) => setUpdateOwner(ns, name, null, false);
async function setUpdateOwner(ns, name, by, here) {
  const body = here === undefined ? {ns, name, by} : {ns, name, here};
  try {
    const result = await api("/api/image-updates/managed", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
    const row = (STATE.data.imageUpdates?.workloads || []).find(w => w.ns === ns && w.name === name);
    if (row) { row.managed = result.managed || {}; if ("overridden" in result) row.overridden = result.overridden || {}; }
    toast(here === true ? `Homestead updates ${name}` : here === false ? `${name} is updated by ${result.managed?.by || "its owner"} again`
      : by ? `${name} is marked as updated elsewhere` : `${name} can be updated here again`, "ok");
    if ($("#mtitle")?.textContent === "Image updates") imageUpdateCenter();
    if (STATE.view === "workloads") renderWorkloads();
  } catch (error) { toast(error.message, "bad"); }
}

function paintUpdateBadge(count) {
  const badge = $("#updateBadge");
  if (badge) {
    badge.textContent = count;
    badge.classList.toggle("hidden", !count);
  }
  window.BELL = { ...(window.BELL || {}), images: count };
  if (window.paintBell) paintBell();
}

/* An image being fetched: containerd's count of the bytes so far. */
function pullBar(pull) {
  const pct = Math.min(100, pull.percent || 0);
  return `<div class="pullbar" title="Fetching ${esc(pull.image || "the image")}${pull.node ? ` on ${esc(pull.node)}` : ""}">
    <span class="dim xs">Pulling image · ${pct}% of ${pullSize(pull.total_bytes)}</span>
    <div class="meter"><span style="width:${pct}%"></span></div></div>`;
}
const workloadPull = w => (w.pods || []).map(p => p.pull).find(pull => pull?.total_bytes);
/* Why a workload that should run does not: the scheduler's reason, said plainly,
   or a volume its host cannot attach because of a stale session (#932). */
const workloadBlocked = w => {
  const pod = (w.pods || []).find(p => p.unplaced);
  return pod ? `Cannot start: ${pod.unplaced}` : (w.pods || []).find(p => p.stale_session)?.stale_session || "";
};
const STALE_SESSION_TIP = "Cluster Health calls this old connection a stale iSCSI session: the host is still logged in to a Longhorn instance-manager address that is gone.";

/* What tells one pod of an app from another: the part Kubernetes adds after
   the ReplicaSet hash (#873). A name of 20 characters or fewer, such as most
   StatefulSet pods', is shown whole; the title and the wide layout carry the full one. */
function podShortName(name) {
  const text = String(name || "");
  const last = text.split("-").pop();
  return text.length <= 20 || !last || last === text ? text : `…-${last}`;
}
/* An image as the path a narrow card may cut and the name that keeps its tag,
   a digest shortened in the middle (#873). The full reference goes in a title. */
function imageParts(ref) {
  const text = String(ref || "").replace(/@sha256:([0-9a-f]{4})[0-9a-f]{4,}([0-9a-f]{3})$/, "@sha256:$1…$2");
  const at = text.lastIndexOf("/", text.includes("@") ? text.indexOf("@") : text.length);
  return [text.slice(0, at + 1), text.slice(at + 1)];
}
function treeImage(image) {
  if (!image) return `<div class="dim xs tree-image">Image unavailable</div>`;
  const [path, name] = imageParts(image);
  return `<div class="mono dim tree-image" title="${esc(image)}">${path ? `<span class="tree-image-path">${esc(path)}</span>` : ""}<span class="tree-image-name">${esc(name)}</span></div>`;
}
/* The pod's name: the part that tells it apart, or, in the wide rows layout,
   the whole name where the screen has room for it. */
function treePodName(p, wide) {
  const short = p.hostname || podShortName(p.name);
  const title = p.hostname ? `${p.name} (pod hostname ${p.hostname})` : p.name;
  return wide && short !== p.name
    ? `<span class="mono dim tree-podname wide" title="${esc(title)}"><span class="tree-podname-short">${esc(short)}</span><span class="tree-podname-full">${esc(p.name)}</span></span>`
    : `<span class="mono dim tree-podname" title="${esc(title)}">${esc(short)}</span>`;
}

/* An app's Deployment → pods → containers. Each pod row leads with its host,
   which is never cut (#873); the pod name and image give way instead. */
function workloadHierarchy(w, { wide = false } = {}) {
  const pods = w.pods || [];
  const podCount = w.pod_count ?? pods.length;
  const containerCount = w.container_count ?? pods.reduce((n, p) => n + (p.container_count || p.containers?.filter(c => c.kind !== "init").length || 0), 0);
  const podLabel = `${podCount} pod${podCount === 1 ? "" : "s"}`;
  const containerLabel = `${containerCount} container${containerCount === 1 ? "" : "s"}`;
  return `<details class="workloadtree">
    <summary title="Show ${esc(w.kind || "Deployment")} runtime objects"><span class="tree-kind">${esc(w.kind || "Deployment")}</span><span class="tree-arrow">→</span>
      <span>${esc(podLabel)}</span><span class="tree-arrow">→</span><span>${esc(containerLabel)}</span>
      <span class="tree-hint">show runtime objects</span></summary>
    <div class="tree-body">${pods.map(p => `<div class="tree-pod">
      <div class="tree-pod-head"><span class="tree-branch">Pod</span><b class="tree-node">${esc(p.node || "unscheduled")}</b>
        ${UI.chip(p.terminating ? "stopping" : p.ready ? "ready" : p.phase || "pending", p.terminating ? "neutral" : p.ready ? "ok" : p.phase === "Pending" ? "warn" : "bad",
          { tip: p.terminating ? "Told to stop and not gone yet. One that never started is cleared when the container is stopped or started again" : "" })}
        ${p.restarts ? `<span class="dim xs tree-restarts">${esc(p.restarts)} restart${p.restarts === 1 ? "" : "s"}</span>` : ""}
        ${treePodName(p, wide)}</div>
      ${p.pull?.total_bytes ? `<div class="tree-pull">${pullBar(p.pull)}</div>` : ""}
      ${p.unplaced ? `<div class="tree-why unplaced" title="${esc(p.unplaced)}">Cannot be placed: ${esc(p.unplaced)}</div>` : ""}
      ${p.stale_session ? `<div class="tree-why unplaced" title="${esc(`${p.stale_session} ${STALE_SESSION_TIP}`)}">${esc(p.stale_session)}</div>
        <div class="tree-why unplaced"><button type="button" class="linkish xs" onclick="event.stopPropagation(); staleSessionsReview(${jsq(p.node)})">Show how to end the connection</button></div>` : ""}
      <div class="tree-containers">${(p.containers || []).map(c => `<div class="tree-container">
        <span class="tree-branch ${c.kind === "init" ? "init" : ""}">${c.kind === "init" ? "Init" : "Container"}</span>
        <b title="${esc(c.name)}">${esc(c.name)}</b>${UI.chip(c.state || "pending", c.ready || (c.kind === "init" && c.state === "Completed") ? "ok" : "neutral")}
        ${c.restarts ? UI.chip(`${c.restarts} restart${c.restarts === 1 ? "" : "s"}`, "warn") : ""}
      </div>${treeImage(c.image)}${c.message && !c.ready ? `<div class="tree-why" title="${esc(c.detail || c.message)}">${esc(c.message)}${c.detail && c.detail !== c.message
        ? ` <a class="linkish xs" onclick="event.stopPropagation(); modal(${jsq(`Why ${c.name} is not running`)}, '<pre class=&quot;mono small wrap-pre&quot;>' + esc(this.dataset.detail) + '</pre>')" data-detail="${esc(c.detail)}">full message</a>` : ""}</div>` : ""}`).join("") || `<div class="dim xs">Container details are unavailable for this copy.</div>`}</div>
    </div>`).join("") || `<div class="dim xs">No pods exist yet. Kubernetes creates them once the instance count is above zero.</div>`}</div>
  </details>`;
}

/* When the registries were last asked, so a stale answer is not mistaken for
   a fresh one. */
function checkedAgo() {
  const at = STATE.data.imageUpdates?.checked_at;
  if (!at) return "";
  const secs = Math.max(0, (Date.now() - Date.parse(at)) / 1000);
  return "checked " + (secs < 90 ? "just now" : fmtAgo(secs));
}

async function loadImageUpdates(force = false, quiet = false, only = "", failed = () => {}) {
  try {
    // A forced check outlives the page it started on: its answer is for the
    // whole app, not just the view that asked. only="homestead" checks
    // Homestead's own parts and leaves every app's answer as it was.
    const query = force ? `?force=1${only ? `&only=${encodeURIComponent(only)}` : ""}` : "";
    let report = await api(`/api/image-updates${query}`, { home: true, ...(force ? { keep: true } : {}) });
    const selectedChannel = STATE.data.appSettings?.updates?.channel;
    if (selectedChannel && report.channel && report.channel !== selectedChannel) return STATE.data.imageUpdates;
    // The page's quiet refresh asks every few seconds and can land before or
    // after a forced check. Which report is newer is the server's to say, by
    // when it was checked - never by which request happened to be sent last.
    const existing = STATE.data.imageUpdates;
    if (report.partial && existing?.workloads) {
      // Homestead's parts alone, the server having no full report yet: laid
      // over the apps' answers this page already has.
      report = { ...existing, channel: report.channel, homestead: report.homestead, policy: report.policy || existing.policy,
        workloads: [...existing.workloads.filter(w => !w.homestead), ...(report.workloads || [])] };
    }
    if (HomesteadUpdateState.isStale(existing, report)) {
      existing.policy = report.policy || existing.policy;
      return existing;
    }
    STATE.data.imageUpdates = report;
    STATE.data.imageUpdateMap = Object.fromEntries((report.workloads || [])
      .map(x => [updateKey(x.ns, x.name), x]));
    paintUpdateBadge(report.updates || 0);
    if (window.paintHomesteadNotice) paintHomesteadNotice();
    // Without storage, compared with what this page last saw: no failed check,
    // and no repeat of the same toast every quarter of an hour.
    let previous = existing?.updates || 0, previousErrors = existing?.errors || 0;
    try {
      previous = +(localStorage.getItem("homestead.update-count") || 0);
      previousErrors = +(localStorage.getItem("homestead.update-errors") || 0);
    } catch (e) { /* this page's counts */ }
    const preferences = STATE.data.appSettings?.updates || {};
    // A manual scan already gives one combined summary in checkImageUpdates.
    if (!quiet && !force && preferences.notify_available !== false && report.updates > previous)
      toast(`${report.updates} container image update${report.updates === 1 ? "" : "s"} available`, "ok");
    if (!quiet && !force && preferences.notify_failures !== false && report.errors > previousErrors)
      toast(`${report.errors} image${report.errors === 1 ? "" : "s"} could not be checked. See Image updates for details.`, "warn");
    try {
      localStorage.setItem("homestead.update-count", report.updates || 0);
      localStorage.setItem("homestead.update-errors", report.errors || 0);
    } catch (e) { /* this visit only */ }
    return report;
  } catch (e) {
    if (!quiet && force) toast("Could not check for image updates. " + e.message, "warn");
    failed(e.message);
    return null;
  }
}
window.loadImageUpdates = loadImageUpdates;
window.startUpdateChecks = () => {
  window.__imageUpdateLoop?.stop?.();
  clearTimeout(window.__imageUpdateStart);
  window.__imageUpdateStart = setTimeout(() => loadImageUpdates(false, false), 3500);
  // Every 15 minutes; a tab coming back is no reason to ask the registries again.
  window.__imageUpdateLoop = UI.poll(async () => { await loadImageUpdates(false, false); },
    15 * 60 * 1000, { later: true, dialog: false, readOnShow: false });
};

/* The release an update moves to: 2.8.215 → 2.8.217, or a new build of
   the same tag. */
function updateVersions(w) {
  const moving = (w.images || []).filter(i => i.available);
  return moving.map(i => {
    const from = imageVersion(i.source || i.deployed).tag, to = i.candidate_tag || "";
    const text = from && to && from !== to ? `${from} → ${to}` : `${to || from || "latest"} · new build`;
    return (moving.length > 1 ? `${i.container} ` : "") + text;
  }).join(" · ");
}

window.imageUpdateCenter = async (force = false) => {
  // A closed rollout stops its monitor. Ask for the current server report
  // each time this dialog opens, even when this page already has a report.
  const opening = {};
  const previous = force && $("#imageInlineReview") ? new Set($$("#mbody .update-select:checked")
    .map(box => updateKey(box.dataset.ns, box.dataset.name))) : null;
  window.__imageUpdateCenterOpening = opening;
  modal("Image updates", `<div id="imageUpdatesLoading" class="empty"><span class="spin2"></span>${force ? "Checking registries…" : "Reading image updates…"}</div>`, true);
  let why = "";
  const report = await loadImageUpdates(force, true, "", message => { why = message; });
  if (window.__imageUpdateCenterOpening !== opening || !$("#imageUpdatesLoading") || $("#modal").classList.contains("hidden")) return;
  if (!report) {
    // A quiet load says nothing when it fails, so this dialog has to, in the
    // server's own words: a registry that fails is a note on its app's row.
    $("#mbody").innerHTML = UI.callout("warn", force ? "The check did not finish" : "Image updates could not be read",
      esc(why || "Homestead did not answer. Try again in a moment."))
      + UI.actions(UI.cancel("Close") + UI.button("Try again", "imageUpdateCenter(true)"));
    return;
  }
  // Updates first: a failed check beside them is a note, not the headline.
  // An app an admin has taken from Flux or Argo CD stays listed, so it can be handed back.
  const affected = (report.workloads || []).filter(w => !w.homestead && (w.available || w.overridden?.by || w.images?.some(image => image.error)))
    .sort((a, b) => Number(!!b.available) - Number(!!a.available));
  const available = HomesteadUpdateState.availableWorkloads(report);
  const policy = report.policy || {};
  const selectable = available.length && policy.allows_install !== false && (!window.can || window.can("operator"));
  // What Homestead updates first; what Flux, Argo CD or a mark says is updated elsewhere after, apart (#296).
  const here = affected.filter(w => !updateOwner(w)), elsewhere = affected.filter(w => updateOwner(w));
  const list = rows => rows.length ? `<div class="settings-list">${rows.map(w => {
      const failures = (w.images || []).filter(image => image.error);
      const owner = updateOwner(w), pick = selectable && w.available && !owner;
      const checked = !previous || previous.has(updateKey(w.ns, w.name));
      return `<div class="settings-list-row update-center-row">${pick ? `<label class="update-pick" title="Select ${esc(w.name)}"><input class="update-select" type="checkbox" aria-label="Select ${esc(w.name)}" ${checked ? "checked" : ""} data-ns="${esc(w.ns)}" data-name="${esc(w.name)}" onchange="syncImageUpdateSelection()"><span></span></label>` : '<span class="update-pick-spacer"></span>'}<div><b>${esc(w.name)}</b> <span class="dim xs mono">${esc(w.ns)}</span>
        <div class="dim small update-candidate">${esc(updateVersions(w))}</div><div class="update-exact"></div>
        ${owner ? `<div class="dim xs">${esc(updateOwnerTip(owner))}</div>` : w.overridden?.by ? `<div class="dim xs" data-update-override>${esc(`The ${w.overridden.by} marks on it are ignored. Homestead updates it.`)}</div>` : ""}
        ${failures.map(image => `<div class="image-check-warning">${esc(image.container)} · ${esc(image.error)}</div>`).join("")}</div>
        ${pick && !w.overridden?.by ? moreMenu([
          {label:"Open app", run:`openUpdateWorkload(${jsq(w.name)})`},
          {label:"Updated elsewhere…", need:"operator", run:`markUpdatesElsewhere(${jsq(w.ns)},${jsq(w.name)})`},
        ], `Actions for ${w.name}`) : `<div class="row">${owner ? updateOwnerPill(w) : !pick && w.available ? UI.chip("update available", "warn") : ""}
        ${failures.length ? UI.chip("Check unavailable", "warn") : ""}
        ${owner && !owner.detected ? `<button class="btn sm" data-need="operator" onclick="clearUpdatesElsewhere(${jsq(w.ns)},${jsq(w.name)})">Update here</button>`
          : !owner && w.available ? `<button class="btn sm" data-need="operator" onclick="markUpdatesElsewhere(${jsq(w.ns)},${jsq(w.name)})">Updated elsewhere…</button>` : ""}
        ${owner?.detected ? `<button class="btn sm" data-need="admin" onclick="overrideMarks(${jsq(w.ns)},${jsq(w.name)},${jsq(owner.by)})">Override marks…</button>`
          : w.overridden?.by ? `<button class="btn sm" data-need="admin" onclick="handBackUpdates(${jsq(w.ns)},${jsq(w.name)})">${esc(`Hand back to ${w.overridden.by}`)}</button>` : ""}
        ${owner && w.yaml ? gitopsCopyButton(w.yaml) : ""}
        <button class="btn sm" onclick="openUpdateWorkload(${jsq(w.name)})">Open</button></div>`}</div>`;
    }).join("")}</div>` : "";
  const other = here.filter(w => !w.available);
  const failed = other.filter(w => w.images?.some(i => i.error)).length;
  const policyText = esc(policy.reason || "Updates need approval before any app restarts.");
  modal("Image updates", `<div class="update-center">
    ${selectable && available.length > 1 ? `<div class="update-selectbar">
      <label class="switch"><input type="checkbox" id="updateSelectAll" checked onchange="toggleImageUpdateSelection(this.checked)"> Select all</label>
      <span id="updateSelectedCount">${available.length} of ${available.length} selected</span>
    </div>` : ""}
    ${available.length && !selectable ? UI.callout("info", "Updates are view only", policy.allows_install === false
      ? policyText : "An operator or admin can update these apps.") : ""}
    ${list(available)}
    ${other.length ? UI.more(`Other apps · ${other.length}${failed ? ` · ${failed} could not be checked` : ""}`, list(other), !available.length) : ""}
    ${elsewhere.length ? UI.more(`Updated elsewhere · ${elsewhere.length}`, list(elsewhere), !available.length, "image-elsewhere") : ""}
    ${affected.length ? "" : '<div class="empty small">Images are current and registry checks succeeded.</div>'}
    ${selectable ? `<div id="imageInlineReview" class="update-review" data-policy="${policyText}"></div>` : imageCenterActions()}</div>`, true);
  if (window.applyRole) window.applyRole();
  if ($("#imageInlineReview")) return window.syncImageUpdateSelection(true);
};
function imageCenterActions(primary = "") {
  return UI.actions(primary, UI.cancel("Close") + UI.button("Check now", "imageUpdateCenter(true)"));
}
window.syncImageUpdateSelection = (immediate = false) => {
  const center = $("#imageInlineReview");
  if (!center || $("#modal").classList.contains("hidden")) return;
  const boxes = [...document.querySelectorAll("#mbody .update-select")];
  const items = boxes.filter(box => box.checked).map(box => ({ns: box.dataset.ns, name: box.dataset.name}));
  const selected = items.length;
  const all = document.getElementById("updateSelectAll");
  if (all) {
    all.checked = !!boxes.length && selected === boxes.length;
    all.indeterminate = selected > 0 && selected < boxes.length;
  }
  const count = document.getElementById("updateSelectedCount");
  if (count) count.textContent = `${selected} of ${boxes.length} selected`;
  // The selection stays mounted. Only the review and its approval are replaced.
  for (const box of boxes) {
    const row = box.closest(".update-center-row");
    row.querySelector(".update-candidate").hidden = false;
    row.querySelector(".update-exact").replaceChildren();
  }
  if (!selected) {
    IMAGE_REVIEW.back();
    center.innerHTML = UI.lead("Select an app to see what will change.") + imageCenterActions();
    return;
  }
  return IMAGE_REVIEW.open({items, action:"update", center, immediate});
};
window.toggleImageUpdateSelection = checked => {
  document.querySelectorAll("#mbody .update-select").forEach(box => { box.checked = checked; });
  return syncImageUpdateSelection();
};
window.openUpdateWorkload = (name, cluster = "") => {
  closeModal();
  go("workloads");
  // Not said whose, it is this cluster's: a search from another page, or Image updates.
  highlightInPage(name, 8, cluster || (window.fleetAll?.() && FLEET.view.self) || "");
};

// Node only (tests): the same names, for require(). The browser has no `module`.
if (typeof module === "object" && module.exports) module.exports = {
  viewWorkloads, workloadReleasedRow, updateKey, workloadUpdate, updateOwner, updateOwnerTip, updateOwnerPill, setUpdateOwner, paintUpdateBadge, pullBar, workloadPull, workloadBlocked, STALE_SESSION_TIP, podShortName, imageParts, treeImage, treePodName, workloadHierarchy, checkedAgo, loadImageUpdates, updateVersions, imageCenterActions
};
