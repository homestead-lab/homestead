/* Persistent operation tray — one place for every long-running cluster action. */
let operationTimer = null;
let operationPanelOpen = false;

const operationActive = operation => !["succeeded", "failed", "cancelled"].includes(operation.status);

function moveNeedsAttention(job) {
  return operationActive(job) && job.move?.phase === "paused";
}

function moveStepStatus(job) {
  const move = job.move;
  const component = move.child && STATE.data.operations?.find(item => item.id === move.child);
  const running = move.phase === "waiting" && operationActive(job) && !move.checking;
  let message = (job.message || "").replace(/^Move paused\. /, "");
  let stage = move.checking ? "Checking health" : "";
  if (running && component) {
    if (component.status === "succeeded") {
      stage = "Checking health";
      message = "Update finished. Checking cluster health before continuing.";
    } else {
      stage = component.status === "queued" ? "Queued" : component.upgrade_stage || "Updating";
      message = component.message || message;
    }
  }
  // A move already in progress may still have a status saved by an older release.
  if (running) message = message.replace(/\. Its latest output is in the job's Log, under Jobs\.$/, ".")
    .replace(/^Waiting for the .+ upgrade in Jobs\.$/, "Waiting for the next update from the cluster.");
  const pct = running && component?.kind === "platform-upgrade" && operationActive(component)
    && component.progress > 0 && component.progress < 100 ? Math.round(component.progress) : null;
  return {component, message, stage, pct};
}

function moveLogPanel(job, previous, finished) {
  const id = job.move.child;
  const same = previous?.dataset?.stepLog === id;
  const state = same ? previous.querySelector("small").textContent : "";
  const lines = same ? previous.querySelector("pre").textContent : "";
  return `<details class="ui-more combo-log" data-mkey="log-${esc(id)}" data-disclosure="step-log-${esc(job.id)}"
      data-step-log="${esc(id)}" data-step-parent="${esc(job.id)}" ontoggle="toggleMoveLog(this)">
    <summary>${finished ? "Step log" : "Live log"}<small class="dim">${esc(state)}</small></summary>
    <pre class="mono" tabindex="0" aria-label="Upgrade step output">${esc(lines)}</pre>
  </details>`;
}

function moveLogLines(data) {
  const lines = (data.history || []).map(row => {
    const time = new Date(row.t);
    const stamp = fmtLogClock(time);
    return [stamp, row.m].filter(Boolean).join("  ");
  });
  for (const source of data.sources || []) {
    lines.push(...[source.title, source.note, source.text].filter(Boolean));
  }
  return lines.join("\n") || data.message || "Waiting for the first log entry…";
}

window.toggleMoveLog = panel => {
  panel.stepPoll?.stop();
  if (!panel.open || !panel.isConnected) return;
  const {stepLog:id, stepParent:parent} = panel.dataset;
  const state = panel.querySelector("small"), output = panel.querySelector("pre");
  const current = () => panel.isConnected && panel.open && panel.dataset.stepLog === id && panel.dataset.stepParent === parent;
  let completed;
  state.textContent = "Loading…";
  panel.stepPoll = UI.poll(async signal => {
    if (!current()) return false;
    try {
      const read = key => api(`/api/operations/log?id=${encodeURIComponent(key)}`, {keep:true,home:true,signal});
      const data = completed || await read(id);
      if (!current() || UI.pollCancelled(signal) || data.id !== id) return false;
      let live = operationActive(data);
      let lines = moveLogLines(data);
      if (parent && data.status === "succeeded" && data.finished_at) {
        // Once the installer stops, only the parent records recovery checks.
        // Follow those until this step ends. Never mix two hosts' output.
        completed = data;
        const move = await read(parent);
        if (!current() || UI.pollCancelled(signal) || move.id !== parent) return false;
        live = operationActive(move) && move.move?.child === id && move.move.phase === "waiting";
        if (live) {
          const history = (move.history || []).filter(row => row.t >= data.finished_at && !row.output);
          if (history.length) lines += "\n" + moveLogLines({history});
        }
      }
      const selection = window.getSelection?.();
      if (selection && !selection.isCollapsed && selection.containsNode(output, true)) return;
      const follow = output.scrollHeight - output.scrollTop - output.clientHeight < 12;
      lines = lines.slice(-16000);
      if (output.textContent !== lines) {
        output.textContent = lines;
        if (follow) output.scrollTop = output.scrollHeight;
      }
      state.textContent = live ? "Every 3 seconds" : "Finished";
      return live;
    } catch (error) {
      if (!current() || UI.pollCancelled(signal)) return false;
      state.textContent = "Unavailable · Retrying";
    }
  }, 3000);
};

function moveProgress(job, previous) {
  if (job.kind !== "combination-move" || !job.move) return "";
  const {steps, completed, child, phase} = job.move;
  const paused = moveNeedsAttention(job);
  const {component, message:reason, stage, pct} = moveStepStatus(job);
  const prep = job.move.preparation;
  const preparing = prep === "check" || prep === "snapshot";
  const link = component ? UI.button(preparing ? "View storage checks" : "View component update", `openJob(${jsArg(child)})`, {size:"sm"}) : "";
  const recovery = paused && job.move.review_recovery;
  const releaseReview = recovery && job.move.release_review;
  const controllerReview = recovery && job.move.controller_review;
  const notice = paused ? UI.callout("warn", controllerReview ? "Kubernetes update paused" : releaseReview ? "Homestead updated · Review required" : recovery ? "First host monitoring paused" : preparing ? "Storage preparation stopped" : `Paused at step ${completed + 1} of ${steps.length}`,
    `<div>${esc(reason)}</div>`, {className:"combo-notice", actions:recovery ? moveRecoveryButton(job.id) : link}) : "";
  const storage = preparing && !paused && operationActive(job) ? UI.callout("info","Checking copies before the first restart",esc(reason),{actions:link})
    : prep === "done" ? UI.chip("Storage prepared","ok") : prep === "skip" ? UI.chip("Storage preparation skipped","neutral") : "";
  const cleanup = job.move.cleanup && job.status === "succeeded" ? UI.callout("ok","Final health checks passed",
    "You can now remove the snapshots created for this upgrade. Freeing the space can take time.",
    {actions:UI.button("Review snapshot cleanup",`reviewMoveCleanup(${jsArg(job.id)})`,{size:"sm",attrs:'data-need="admin"'})}) : "";
  const timeline = UI.steps(steps.map((step, index) => {
    let status = "Waiting", tone = "neutral";
    const observing = phase === "observing";
    const active = operationActive(job) && !paused && !preparing && index === completed - (observing ? 1 : 0);
    if (active && observing) {
      status = "Monitoring first host";
      tone = "info";
    } else if (releaseReview && index === completed) {
      status = "Updated · Review needed";
      tone = "warn";
    } else if (recovery && !releaseReview && !controllerReview && index === completed - 1) {
      status = "Updated · Monitoring paused";
      tone = "warn";
    } else if (index < completed) {
      status = "Health checks passed";
      tone = "ok";
    } else if (index === completed && paused && !preparing && (!recovery || controllerReview)) {
      status = "Needs attention";
      tone = "warn";
    } else if (!operationActive(job)) {
      status = index === completed && child ? "Check update job" : "Stopped";
    } else if (active) {
      const stopped = component && ["failed", "cancelled"].includes(component.status);
      status = stopped ? "Check update job" : stage || (child ? "Updating" : "Checking");
      if (pct !== null && !stopped) status += ` · ${pct}%`;
      tone = stopped ? "warn" : "info";
    }
    return {title:step.name, asideHtml:UI.chip(status,tone),
      detailHtml:`<div class="combo-delta"><span>${esc(step.from)}</span> → <strong>${esc(step.to)}</strong></div>`
        + (active && reason ? `<div class="combo-wait">${esc(reason)}</div>` : "")
        + (active && phase === "waiting" && child && previous !== false
          ? moveLogPanel(job, previous, ["failed","cancelled"].includes(component?.status)) : "")
        + (active && observing && job.status === "running" && job.move.monitoring_until
          ? `<div class="combo-monitor"><span>Monitoring until ${fmtNext(job.move.monitoring_until * 1000)}</span>${
            window.can?.("admin") ? UI.button("Skip remaining wait…", `reviewMoveRecovery(${jsArg(job.id)}, true)`,
              {size:"sm", attrs:'data-need="admin"'}) : ""}</div>` : "")
        + (step.tested ? "" : '<div class="combo-hint">Untested set · one-time approval</div>')};
  }));
  const linkedAbove = paused || (preparing && operationActive(job)) || (phase === "waiting" && previous !== false && operationActive(job));
  return `${notice}${cleanup || storage}<div class="combo-timeline">${timeline}</div>${linkedAbove ? "" : link}`;
}

// A job's chip tone (UI.chip), here and in the VM imports list.
const operationTone = status => status === "succeeded" ? "ok" : status === "failed" ? "bad" :
  status === "cancelled" ? "neutral" : "warn";

function operationAge(value) {
  if (!value) return "";
  const seconds = Math.max(0, Math.floor((Date.now() - new Date(value).getTime()) / 1000));
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h`;
  return `${Math.floor(seconds / 86400)}d`;
}

// Compare the source we rendered. The browser normalises HTML and the user
// may have opened disclosures or moved focus since the last paint.
const jobMarkup = new WeakMap();
function writeJobMarkup(host, html) {
  if (jobMarkup.get(host) === html) return false;
  if (typeof paintPart === "function") paintPart(host, html);
  else host.innerHTML = html;
  jobMarkup.set(host, html);
  return true;
}

function renderOperations() {
  const tray = $("#jobTray"), items = STATE.data.operations || [];
  // Restart impact depends on jobs starting and finishing, not progress ticks.
  const jobs = JSON.stringify(items.map(job => [job.id, operationActive(job)]));
  if (STATE.data.impactJobs !== jobs) {
    STATE.data.impactJobs = jobs;
    STATE.data.jobRevision = (STATE.data.jobRevision || 0) + 1;
  }
  window.HealthInsights?.liveJobs(items,STATE.operationsStale);
  const active = items.filter(operationActive);
  // Clearing one at a time is fine for a stray failure and tedious after a
  // batch, so the header offers the lot - and says how many, because it will
  // not touch anything still running.
  const finished = items.filter(item => !operationActive(item) && item.dismissible !== false);
  const clear = $("#jobClear");
  if (clear) {
    // Only relabel when there is something to clear, so it never reads
    // "Clear 0 finished" in the moment between clearing and hiding.
    clear.hidden = !finished.length;
    if (finished.length) clear.textContent = `Clear ${finished.length} finished`;
  }
  if (!items.length) {
    tray.classList.add("hidden");
    writeJobMarkup($("#jobList"), "");
    paintJobsDialog();
    if (window.paintBell) paintBell();
    if (window.uvmCopiesPaint) uvmCopiesPaint();
    return;
  }
  tray.classList.remove("hidden");
  tray.classList.toggle("open", operationPanelOpen);
  const latest = active[0] || items[0];
  writeJobMarkup($("#jobSummary"), `<span class="jobpulse ${active.length ? "" : "idle"}"></span>
    <span class="jobsummarycopy"><b>${active.length ? `${active.length} active job${active.length === 1 ? "" : "s"}` : "Recent jobs"}</b>
    <small>${esc(latest.title)} · ${esc(latest.message || latest.status)}</small></span>
    ${active.length ? `<span class="jobsummarypct">${Math.round(latest.progress || 0)}%</span>` : ""}
    <span class="jobchev" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M6 15l6-6 6 6"/></svg></span>`);
  $("#jobSummary").setAttribute("aria-expanded", String(operationPanelOpen));
  const list = items.slice(0, 12).map(item => operationCard(item, false)).join("");
  writeJobMarkup($("#jobList"), list);
  paintJobsDialog();
  if (window.paintBell) paintBell();
  if (window.uvmCopiesPaint) uvmCopiesPaint();
  if (window.applyRole) window.applyRole();
}

function osMonitoringAction(monitor) {
  if (!window.can?.("admin") || !monitor?.token || monitor.until * 1000 <= Date.now()) return "";
  return `<div class="combo-monitor"><span>Monitoring until ${fmtNext(monitor.until * 1000)}</span>`
    + UI.button("Skip remaining wait…", `skipOsWait(${JSON.stringify(monitor)})`, {attrs:'data-need="admin"'}) + "</div>";
}

window.skipOsWait = async monitor => {
  if (!window.can?.("admin")) return;
  const next = monitor.restart === "never" ? "Hosts will not restart automatically." : "Hosts may restart if needed.";
  const first = monitor.unrestarted ? `${monitor.first} still needs a restart. ` : "";
  if (!await ask(`${first}If health and alert checks pass, Homestead will start updating ${monitor.next}. ${next}\n\nA problem that appears later could affect more hosts. Future updates keep the usual wait.`,
    {title:`Stop monitoring ${monitor.first} early?`, ok:"Skip wait and continue", cancel:"Keep monitoring"})) return;
  try {
    const result = await api("/api/os-updates/skip-wait", {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({id:monitor.id, token:monitor.token, confirm:true})});
    toast(result.detail, "ok");
  } catch (error) {
    toast(error.message, "bad");
  }
  refreshOperations(true);
};

function imageQueueProgress(rows) {
  if (!rows?.length) return "";
  const labels = {ready:["Updated","ok"], current:["Up to date","ok"], submitted:["Updating","info"],
    memory:["Waiting for memory","warn"],
    waiting:["Waiting","neutral"], failed:["Update failed","bad"], "not started":["Not started","neutral"], "check app":["Check app","warn"]};
  return `<ol class="job-apps">${rows.map(row => {
    const [label, tone] = labels[row.phase] || ["Unknown","neutral"];
    return `<li><span><b>${esc(row.name)}</b> <small>${esc(row.ns)}</small></span>${UI.chip(label, tone)}</li>`;
  }).join("")}</ol>`;
}
window.reviewRemainingApps = id => {
  const rows = STATE.data.operations?.find(job => job.id === id)?.image_queue || [];
  const apps = rows.filter(row => row.phase === "not started").map(({ns, name}) => ({ns, name}));
  if (apps.length) return reviewImageActions(apps);
};
function operationCard(operation, previous) { return `<article class="jobitem${operation.move ? " combo-job" : ""}" data-operation="${esc(operation.id)}">
    <div class="jobitemtop"><div><b>${UI.statusDot(({succeeded:"ok",failed:"bad",cancelled:"neutral"})[operation.status] || "warn")}${esc(operation.title)}</b>
      <span>${operation.image_queue ? `${operation.image_queue.filter(row => ["ready","current"].includes(row.phase)).length} of ${operation.image_queue.length} complete${operationActive(operation) ? " · You can close this page" : ""}`
        : operation.move?.phase === "preparing" ? "Before step 1 · Storage checks" : operation.move ? `${esc(operation.move.completed)} of ${operation.move.steps.length} steps complete` : esc(operation.resource?.namespace ? operation.resource.namespace + " · " : "") + esc(operation.resource?.kind || operation.kind)}</span></div>
      ${UI.chip(moveNeedsAttention(operation) ? "Paused" : operation.status, operationTone(operation.status))}</div>
    ${moveProgress(operation, previous)}
    ${imageQueueProgress(operation.image_queue)}
    ${!operation.move && operation.progress != null && Number.isFinite(Number(operation.progress)) ? `<div class="jobmeter" role="progressbar" aria-label="Reported progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.max(0, Math.min(100, Number(operation.progress)))}"><span class="${operation.status === "failed" ? "failed" : ""}" style="width:${Math.max(0, Math.min(100, Number(operation.progress)))}%"></span></div>` : ""}
    <div class="jobfoot"><span>${operation.move && operationActive(operation) ? "" : esc(operation.message || "")}</span><span>${operationAge(operation.finished_at || operation.started_at)}</span></div>
    ${operation.kind === "os-rollout" && operation.status === "running" && operation.cancellable !== false
      ? osMonitoringAction(operation.os_monitoring) : ""}
    <div class="jobactions">
      ${operation.image_queue?.some(row => row.phase === "not started") ? `<button class="btn sm" data-need="operator" onclick="reviewRemainingApps(${jsq(operation.id)})">Review remaining apps</button>` : ""}
      <span class="jobactions-side"><button class="btn sm" data-tip="Every step the job has taken, and the output of the process doing the work" onclick="operationLog(${jsq(operation.id)})">${icon("log")}Log</button>${operationActive(operation) || operation.dismissible === false ? "" : `<button class="btn sm" data-need="operator" data-tip="Remove this finished job from the list. Volumes and the records needed for recovery are kept." onclick="dismissOperation(${jsq(operation.id)})">Dismiss</button>`}</span>
      <button class="btn sm" onclick="${operation.kind === 'cluster-shutdown' ? 'clusterShutdown()' : `openOperation(${jsq(operation.href || "/")},${jsq(operation.id || "")})`}">${operation.move ? "Updates" : "Open"}</button>
      ${operation.preparation_archivable ? `<button class="btn sm" data-need="admin" onclick="selfDataArchiveReview(${jsq(operation.id)})">Archive preparation</button>` : ""}
      ${operation.power_recovery ? `<button class="btn sm" data-need="admin" onclick="powerRecoveryReview(${jsq(operation.id)})">Check outcome</button>` : ""}
      ${operation.storage_recovery ? `<button class="btn sm" data-need="admin" onclick="storageRecoveryReview(${jsq(operation.id)})">Review storage move</button>` : ""}
      ${operation.host_gone_endable ? `<button class="btn sm" data-need="admin" data-tip="For a job whose host was removed. Review what it left behind, then end it so that it no longer holds anything back." onclick="hostGoneReview(${jsq(operation.id)})">End job for removed host</button>` : ""}
      ${operation.mutation_recovery ? `<button class="btn sm" data-need="admin" onclick="powerRecoveryReview(${jsq(operation.id)},${operation.kind === 'import-create' ? "'import'" : 'true'})">Check ${operation.kind === "k3s-cluster" ? "batch" : operation.kind === "import-create" ? "import" : "save"} outcome</button>` : ""}
      ${operation.mutation_recovery && operation.kind === "vm-create" && operation.status === "failed" ? `<button class="btn sm danger" data-need="admin" data-tip="Shows what this create made and what removing it takes away" onclick="vmCreateRemoveReview(${jsq(operation.id)})">Remove kept resources</button>` : ""}
      ${operation.resumable ? `<button class="btn sm pri" data-need="admin" data-tip="Run the remaining steps, starting from the one where it stopped" onclick="resumeOperation(${jsq(operation.id)})">Resume job</button>` : ""}
      ${operation.cleanable ? `<button class="btn sm ${operation.tracking_only || ["disk-retire", "helm"].includes(operation.kind) ? "" : "danger"}" data-need="admin" data-tip="${operation.tracking_only ? "Review the resources that were kept and the recovery choices. Nothing is deleted." : ["disk-retire", "helm"].includes(operation.kind) ? "Shows what it restores" : "Shows what it left behind and what cleaning up removes"}" onclick="cancelOperation(${jsq(operation.id)})">${operation.tracking_only ? "Review kept resources" : "Clean up"}</button>` : ""}
      ${operation.cancellable ? `<button class="btn sm danger" data-need="${operation.copy_recovery || operation.move ? "admin" : "operator"}" data-tip="Shows what can be stopped or recovered before anything changes" onclick="cancelOperation(${jsq(operation.id)})">${operation.rename_recovery || operation.copy_recovery ? "Check outcome" : operation.status === "cancelling" ? "Cancel again" : operation.move ? "Cancel remaining steps" : "Cancel job"}</button>` : ""}
    </div>
  </article>`; }

let selectedJobId = "";
const completedJobs = items => items.filter(item => !operationActive(item) && item.dismissible !== false);
window.selectJob = id => { selectedJobId = id; paintJobsDialog(); window.applyRole?.(); };
function paintJobsDialog() {
  const host = $("#jobsDialogList");
  if (!host) return;
  const items = STATE.data.operations || [];
  const attention = items.filter(item => item.status === "failed" || moveNeedsAttention(item));
  const active = items.filter(item => operationActive(item) && !moveNeedsAttention(item));
  const completed = items.filter(item => ["succeeded", "cancelled"].includes(item.status));
  const selected = items.find(item => item.id === selectedJobId) || attention[0] || active[0] || completed[0];
  selectedJobId = selected?.id || "";
  // Capture disclosure state before replacing the DOM; polling must not close it.
  const expanded = [...host.querySelectorAll("details[open][data-disclosure]")].map(el => [el.dataset.disclosure, el.closest("[data-operation]")?.dataset.operation || ""]);
  const rows = items => items.map(item => ({key:item.id, title:item.title,
    tone:({succeeded:"ok",failed:"bad",cancelled:"neutral"})[item.status] || "warn", detail:`${moveNeedsAttention(item) ? "Paused" : item.status}${item.resource?.namespace ? ` · ${item.resource.namespace}` : ""}`, attention:item.status === "failed" || moveNeedsAttention(item)}));
  const stale = STATE.operationsStale ? UI.callout("warn", "Connection lost", "The last known status is shown. Homestead keeps checking, and does not assume the jobs have finished.") : "";
  const previous = host.querySelector?.("details[data-step-log]");
  // The resolver briefly clears the child between steps. Follow the next
  // step of this same move, never another job's output.
  if (previous) host.followMove = previous.open ? previous.closest("[data-operation]")?.dataset.operation : "";
  if (selected?.id !== host.followMove) host.followMove = "";
  const html = stale + (selected ? UI.masterDetail([
    {key:"attention", title:`Needs attention · ${attention.length}`, items:rows(attention)},
    {key:"active", title:`Running · ${active.length}`, items:rows(active)},
    {key:"Completed", title:`Completed · ${completed.length}`, items:rows(completed), collapsed:true}
  ], selectedJobId, operationCard(selected, previous), {label:"Jobs", detailLabel:"Selected job", onSelect:id => `selectJob(${jsArg(id)})`}) : '<div class="empty small">No jobs.</div>');
  if (!writeJobMarkup(host, html)) return;
  if (previous && !previous.isConnected) previous.stepPoll?.stop();
  if (host.followMove) {
    const log = host.querySelector("details[data-step-log]");
    if (log) log.open = true;
  }
  if (selected) {
    // A running job is never cleared; only a finished one kept back is a record.
    if (selected.dismissible === false && !operationActive(selected)) {
      const reason = selected.kind === "platform-upgrade" ? "The move to a tested set still needs this update result."
        : "This recovery record is kept until its outcome is resolved.";
      host.querySelector(".dialog-master-content .jobfoot").insertAdjacentHTML("afterend", `<p class="ui-help">${reason}</p>`);
    }
  }
  for (const detail of host.querySelectorAll("details[data-disclosure]")) {
    if (expanded.some(([label, id]) => label === detail.dataset.disclosure && id === (detail.closest("[data-operation]")?.dataset.operation || ""))) detail.open = true;
  }
  const clear = $("#jobsClearCompleted"), count = completedJobs(items).length;
  if (clear) { clear.hidden = !count; clear.textContent = `Clear finished (${count})`; }
  window.applyRole?.();
}
// The job itself - from the bell, a notification or an alert: its own
// progress view where it has one, otherwise its card in Jobs, with its log,
// error and actions. Open on that card goes to what the job is about.
window.openJob = async id => {
  // From a linked cluster's row the job is that cluster's: its own log, as Jobs lists this one's (#1905).
  if (window.fleetHeld?.()) return operationLog(id);
  if (!(STATE.data.operations || []).some(item => item.id === id)) {
    try { STATE.data.operations = await api("/api/operations", { keep: true, home: true }); } catch (_) { /* the list says why */ }
  }
  operationPanelOpen = false;
  renderOperations();
  const operation = (STATE.data.operations || []).find(item => item.id === id);
  if (operation?.kind === "cluster-shutdown" && window.clusterShutdown) return clusterShutdown();
  if (operation?.kind === "disk-allocation" && window.diskAllocationWatch) return diskAllocationWatch(id);
  if (operation?.kind === "longhorn-runtime" && window.runtimeMoveWatch) return runtimeMoveWatch(id);
  if (operation?.kind === "longhorn-v2-cleanup" && window.lhV2CleanupWatch) return lhV2CleanupWatch(id);
  if (operation?.kind === "disk-v2-convert" && window.diskV2Watch) return diskV2Watch(id);
  jobsDialog();
  selectJob(id);
};
window.jobsDialog = () => {
  modal("Jobs", `<div id="jobsDialogList"></div>${UI.actions(UI.button("Clear finished", "dismissCompletedOperations()", {id:"jobsClearCompleted", attrs:'data-need="operator"'}), UI.cancel("Close"))}`);
  paintJobsDialog();
  window.applyRole?.();
};
window.dismissCompletedOperations = async () => {
  const button = $("#jobsClearCompleted"); if (button) button.disabled = true;
  try {
    for (const item of completedJobs(STATE.data.operations || [])) {
      await api("/api/operations/dismiss", {method:"POST", home:true, headers:{"Content-Type":"application/json"}, body:JSON.stringify({id:item.id})});
      STATE.data.operations = (STATE.data.operations || []).filter(row => row.id !== item.id);
    }
  } catch (error) { toast(error.message, "bad"); }
  finally { renderOperations(); if (button) button.disabled = false; }
};
window.operationActive = operationActive;

// How often the tray asks (#705): every 3 s while a job runs, 10 s once
// nothing in it has changed for a minute, 15 s with nothing running, and once
// a minute in a hidden tab. Anything the person does asks at once and goes
// back to 3 s (refreshOperations(true)).
const OPERATION_POLL = {active: 3000, settled: 10000, idle: 15000, hidden: 60000, settleAfter: 60000};
let operationsSeen = "", operationsChangedAt = 0;
// The minute last drawn: job ages ("2m") move on even when the jobs do not.
// Equal markup is still skipped (writeJobMarkup), so this costs at most one
// morph a minute.
let operationsMinute = -1;
const currentMinute = () => Math.floor(Date.now() / 60000);

function operationPollDelay(immediate) {
  if (document.hidden) return OPERATION_POLL.hidden;
  if (immediate) return OPERATION_POLL.active;
  if (!(STATE.data.operations || []).some(operationActive)) return OPERATION_POLL.idle;
  return Date.now() - operationsChangedAt >= OPERATION_POLL.settleAfter ? OPERATION_POLL.settled : OPERATION_POLL.active;
}

function scheduleOperations(delay) {
  clearTimeout(operationTimer);
  operationTimer = setTimeout(refreshOperations, delay);
  window.__operationTimer = operationTimer;
}

async function refreshOperations(immediate = false) {
  clearTimeout(operationTimer);
  if (!ME) return;
  if (immediate) operationsChangedAt = Date.now();
  try {
    const previousMove = window.currentCombinationMove?.();
    // keep: the tray outlives every page. A read abandoned by navigating away
    // never settles, which stopped this loop for good - the job an App Store
    // install started sat at "queued" while its container ran.
    const wasStale = STATE.operationsStale;
    const queues = new Set((STATE.data.operations || []).filter(job => job.image_queue && operationActive(job)).map(job => job.id));
    STATE.data.operations = await api("/api/operations", { keep: true, home: true, timeout:30000 });
    if (STATE.data.operations.some(job => queues.has(job.id) && !operationActive(job))) {
      if (STATE.view === "workloads" && typeof refreshAfterRollout === "function") refreshAfterRollout();
      else window.loadImageUpdates?.(false, true);
    }
    STATE.operationsStale = false;
    const currentMove = window.currentCombinationMove?.();
    if (previousMove?.id !== currentMove?.id || previousMove?.move.completed !== currentMove?.move.completed) {
      if ($("#settingsComponents")) window.clusterComponentsPaint?.();
    }
    if (previousMove?.updated_at !== currentMove?.updated_at || previousMove?.move.phase !== currentMove?.move.phase)
      window.refreshCombinationMove?.();
    const seen = JSON.stringify(STATE.data.operations);
    const changed = seen !== operationsSeen || wasStale || immediate || STATE.data.impactJobs === undefined;
    if (changed) { operationsSeen = seen; operationsChangedAt = Date.now(); }
    if (changed || currentMinute() !== operationsMinute) {
      operationsMinute = currentMinute();
      renderOperations();
    }
  } catch (_) { STATE.operationsStale = true; paintJobsDialog(); }
  if (!ME) return;
  scheduleOperations(operationPollDelay(immediate));
}

// Hidden: wait a minute for the next read. Shown again: read at once.
let operationsWatchVisibility = () => {
  operationsWatchVisibility = () => {};
  document.addEventListener("visibilitychange", () => {
    if (!ME) return;
    if (document.hidden) scheduleOperations(OPERATION_POLL.hidden);
    else refreshOperations(true);
  });
};

window.startOperationChecks = () => { operationsWatchVisibility(); return refreshOperations(true); };
window.noteOperation = operation => {
  if (!operation) return;
  const items = STATE.data.operations || [];
  STATE.data.operations = [operation, ...items.filter(item => item.id !== operation.id)];
  renderOperations();
  refreshOperations(true);
};
window.toggleOperations = () => {
  operationPanelOpen = !operationPanelOpen;
  renderOperations();
};
window.openOperation = (href, id = "", savedOperation = null) => {
  const url = new URL(href || "/", window.location.origin);
  // A failed job's notification names the job: open it in Jobs, with its error.
  if (url.searchParams.get("job") && !id) return openJob(url.searchParams.get("job"));
  const route = HomesteadRouter.resolve(url.pathname);
  const operation = savedOperation?.id === id ? savedOperation : (STATE.data.operations || []).find(item => item.id === id);
  operationPanelOpen = false;
  renderOperations();
  if(operation?.kind==='disk-allocation' && window.diskAllocationWatch) return diskAllocationWatch(id);
  if(operation?.kind==='longhorn-runtime' && window.runtimeMoveWatch) return runtimeMoveWatch(id);
  if(operation?.kind==='longhorn-v2-cleanup' && window.lhV2CleanupWatch) return lhV2CleanupWatch(id);
  if(operation?.kind==='disk-v2-convert' && window.diskV2Watch) return diskV2Watch(id);
  // Recovery jobs need their retained-resource review, not just the page
  // where the resources live. Every review still checks the saved job afresh.
  if (operation?.status === "failed" && operation.mutation_recovery) return powerRecoveryReview(id, operation.kind === "import-create" ? "import" : true);
  if (operation?.power_recovery) return powerRecoveryReview(id);
  if (operation?.status === "failed" && operation.storage_recovery) return storageRecoveryReview(id);
  if (operation?.tracking_only && operation?.cleanable) return cancelOperation(id);
  // The link names what the job is about. It used to become the site-wide
  // search, which then narrowed every page until cleared by hand; now the
  // page opens whole and the item is brought into view and marked.
  // find= in links made now; q= in the links of jobs from older releases.
  const q = (url.searchParams.get("find") || url.searchParams.get("q") || "").trim();
  url.searchParams.delete("find");
  url.searchParams.delete("q");
  // #card names the card on the page; the name is then marked inside it.
  let anchor = "";
  try { anchor = decodeURIComponent(url.hash.slice(1)); } catch (_) { /* no card */ }
  go(route.view, { params: Object.fromEntries(url.searchParams), anchor, mark: anchor ? q : "" });
  const opensItsOwn = ["reclass", "image-update", "image-rollback"].includes(operation?.kind);
  if (q && !opensItsOwn && !anchor) highlightInPage(q);
  // An image update or rollback opens its rollout, as it looked when it ran.
  const target = operation?.resource || {};
  if (operation?.kind === "vm-power" && target.name && window.vmOpen)
    setTimeout(() => vmOpen(target.namespace || "lab", target.name), 150);
  if (["image-update", "image-rollback"].includes(operation?.kind) && target.name && window.monitorImageRollout)
    setTimeout(() => monitorImageRollout(target.namespace || "lab", target.name), 150);
  if (operation?.kind === "reclass" && window.reclassWatch) setTimeout(() => reclassWatch(operation.id), 150);
  if (operation?.kind === "self-data-prepare" && window.replicasMoveData) setTimeout(() => replicasMoveData(operation.id), 150);
};
/* Bring the row or card that mentions this name into view and mark it for a
   moment, once the page has drawn. The name must match a whole word, so
   "frigate" does not land on "frigate-config". With a cluster given, another
   cluster's row of that name is passed over (#1906). */
const wholeWord = name => new RegExp(`(^|[^a-z0-9-])${name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}($|[^a-z0-9-])`, "i");
const flashFound = el => {
  el.classList.add("flash-find");
  setTimeout(() => el.classList.remove("flash-find"), 2600);
};
function highlightInPage(name, tries = 8, cluster = "") {
  const words = wholeWord(name);
  const find = () => [...document.querySelectorAll("#views tr, #views .card, #views [data-vol], #views .wlcard, #views .row-item")]
    .filter(el => el.offsetParent !== null && words.test(el.innerText || "")
      && (!cluster || (el.closest("[data-cluster]")?.dataset.cluster ?? cluster) === cluster))
    .sort((a, b) => (a.innerText || "").length - (b.innerText || "").length)[0];
  const el = find();
  if (!el) { if (tries > 0) setTimeout(() => highlightInPage(name, tries - 1, cluster), 400); return; }
  el.scrollIntoView({ block: "center", behavior: "smooth" });
  flashFound(el);
}
window.highlightInPage = highlightInPage;
/* A link can name the card to review as well as the page -
   /settings?tab=updates#settingsHostUpdates. A card that reads its own data
   draws a spinner first, and while a card above it is still loading it is not
   yet where it will end up; so this waits for the card and every visible one
   before it, then brings it under the header and marks it. A name as well
   (?find=) marks that row in the card. Six seconds at most: a card that never
   finishes loading still gets scrolled to. */
function focusInPage(id, mark = "", tries = 24) {
  const el = id ? document.getElementById(id) : null;
  const shown = !!el && el.offsetParent !== null;
  const loading = shown && [...document.querySelectorAll("#views .spin2")].some(spin => spin.offsetParent !== null
    && (el.contains(spin) || !!(spin.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)));
  if ((!shown || loading) && tries > 0) { setTimeout(() => focusInPage(id, mark, tries - 1), 250); return; }
  if (!shown) { if (mark) highlightInPage(mark); return; }
  el.classList.add("anchor-target");
  if (!el.hasAttribute("tabindex")) el.setAttribute("tabindex", "-1");
  el.focus({ preventScroll: true });
  el.scrollIntoView({ block: "start" });
  const words = mark ? wholeWord(mark) : null;
  const row = words && [...el.querySelectorAll("tr, .row-item, .wlcard")]
    .filter(item => item.offsetParent !== null && words.test(item.innerText || ""))
    .sort((a, b) => (a.innerText || "").length - (b.innerText || "").length)[0];
  flashFound(row || el);
}
window.focusInPage = focusInPage;

window.dismissFinishedOperations = async () => {
  try {
    const result = await api("/api/operations/dismiss", { method: "POST", home: true,
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ all: true }) });
    toast(result.detail || "Finished jobs cleared", "ok");
  } catch (e) { toast(e.message, "bad"); }
  refreshOperations(true);
};
// The Activity panel's Clear finished button (#906: no inline handler, so a
// click before this script runs calls nothing).
globalThis.document?.getElementById?.("jobClear")?.addEventListener?.("click", () => window.dismissFinishedOperations());

/* A job stopped part-way whose steps are safe to repeat - a storage class
   change caught mid-swap - runs the rest from the step it stopped at. */
window.resumeOperation = async id => {
  try {
    await api("/api/operations/resume", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }) });
    toast("Resuming from where it stopped", "ok");
    const op = (STATE.data.operations || []).find(o => o.id === id);
    refreshOperations(true);
    if (op?.kind === "reclass" && window.reclassWatch) reclassWatch(id);
  } catch (e) { toast(e.message, "bad"); }
};

/* Review a stopped storage move (#909): the shared review flow keeps the sequence,
   the one-shot send and the busy flag. This view keeps its words, and its two
   acknowledgements: the way forward's, and roll back's beside it. */
const STORAGE_RECOVERY = UI.reviewFlow({
  loading: () => {
    window.__reclassTimer?.stop?.(); window.__reclassWatchToken = null;
    modal("Review storage move", '<div id="storageRecoveryContent" class="ui-stack"><div class="empty"><span class="spin2"></span>Checking this move…</div></div>', true, "operation-review");
  },
  live: () => !!$("#storageRecoveryContent"),
  preview: async id => {
    const response = await api("/api/operations/storage-recovery/preview", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id})});
    const p = response.plan, tokens = response.tokens || {};
    if (!p || p.id !== id || typeof p.can_continue !== "boolean" || typeof p.can_pause !== "boolean" ||
        !Array.isArray(p.resources) || !Array.isArray(p.warnings) || !Array.isArray(p.blockers) ||
        ["continue","retry","finish","rollback","pause"].some(a => p["can_" + a] === true && !tokens[a])) throw new Error("The review is incomplete. Refresh it before taking action.");
    // Forward first (finish a verified copy, or retry the held step), then roll back.
    const forward = ["finish","retry","continue"].find(a => p["can_" + a] === true) || null;
    const action = forward || (p.can_rollback === true ? "rollback" : p.can_pause ? "pause" : null);
    return {id, action, tokens, plan: p, forward};
  },
  render: (review, id) => {
    const host = $("#storageRecoveryContent");
    review.host = host;
    const {plan: p, tokens, action, forward} = review;
    const rollback = !!forward && p.can_rollback === true;
    if (p.awaiting_cutover && $("#mtitle")) $("#mtitle").textContent = "Review the write pause";
    const phases = {seed:"Copying files online",stop:p.awaiting_cutover ? "Waiting for write-pause approval" : "Stopping apps and VMs",copy:"Copying and checking",cutover:"Switching storage",restart:"Restarting apps and VMs",done:"Complete"};
    const leads = {seed:"Continue the online copy while the original stays in use.", stop:p.awaiting_cutover ? "Pause the listed writers, sync the latest changes, and compare file checksums before switching to the replacement." : "Continue stopping the affected apps and VMs before copying their data.",
      copy:"Continue copying and checking the data. The apps and VMs stay stopped during the copy.",
      cutover:"Switch to the checked copy. Restarting the apps and VMs has its own capacity review.",
      restart:"Restart the apps and VMs on the copied volume after new capacity checks. The original data is kept."};
    const rollbackAck = "Restart on the original volume. Keep the replacement as an old copy.";
    const labels = {continue:p.awaiting_cutover ? "Pause writes and switch" : "Continue move", retry:"Retry step", finish:"Finish move", rollback:"Roll back to original", pause:"Pause move"};
    const issues = p.blockers.length ? p.blockers : p.warnings;
    const writeNames = {accepted:"Confirmed",intent:"No receipt",uncertain:"Response lost",unverified:"Unverified receipt",refused:"Rejected"};
    const lead = action === "continue" ? leads[p.phase] || "Continue from the confirmed steps after new safety checks." :
      action === "retry" ? "Recheck safety and retry the paused step. Unconfirmed actions will not repeat." :
      action === "finish" ? "Check capacity, switch to the verified copy and restart apps and VMs. The original data stays." :
      action === "rollback" ? "The move is blocked. Restart on the original volume and keep the copy." :
      action === "pause" ? "Pause the next steps without deleting data or rolling back. A copy that is already running can still finish." :
      "This move must be checked before it can continue. Its apps, VMs and data have been left in place.";
    host.innerHTML = UI.lead(lead) +
      (issues.length ? UI.callout(p.blockers.length ? "bad" : "warn", p.blockers.length ? "Needs attention" : "Check before continuing", `<ul>${issues.map(x=>`<li>${esc(x)}</li>`).join("")}</ul>`) : "") +
      UI.facts([["Volume",esc(p.claim)],["Stage",esc(phases[p.phase] || p.phase)],["Storage",`${esc(p.from_class || "—")} → ${esc(p.to_class || "—")}`],
        ...(p.status === "failed" && p.can_rollback === false && p.rollback?.blockers?.length ? [["Roll back",esc(p.rollback.blockers.join(" "))]] : [])]) +
      `<p class="ui-help">${esc(p.message || "Waiting for the next step")}</p>` +
      UI.more("Apps, VMs and kept resources", UI.table([{label:"App or VM"},{label:"Type"}], (p.workloads || []).map(c=>[esc(c.name),esc(c.kind)])) +
        UI.table([{label:"Resource"},{label:"Last request"},{label:"Now"}], p.resources.map(r=>[esc(r.resource?.name || "—"),esc(writeNames[r.receipt] || r.receipt),esc(r.relationship)]))) +
      (action ? UI.ack("storageRecoveryAck", action === "pause" ? "Pause the move. A copy that is already running still finishes." :
        action === "rollback" ? rollbackAck : p.awaiting_cutover ? "Pause writes, verify and switch" : issues.length ? "Continue despite the warnings" : "Proceed with this step", {onchange:"storageRecoveryReady()"}) : "") +
      (rollback ? UI.more("Roll back to the original volume", UI.ack("storageRecoveryRollbackAck", rollbackAck, {onchange:"storageRecoveryReady()"}) +
        UI.button(labels.rollback, "storageRecoveryApply('rollback')", {id:"storageRecoveryRollback",disabled:true})) : "") +
      UI.actions(UI.cancel("Close") + UI.button("Refresh review", `storageRecoveryReview(${jsArg(id)})`) +
        (action ? UI.button(labels[action], "storageRecoveryApply()", {kind:"pri",id:"storageRecoveryApply",disabled:true,attrs:'data-review-ack="storageRecoveryAck"'}) : ""));
  },
  failed: error => {
    const host = $("#storageRecoveryContent");
    host.innerHTML = UI.callout("bad","The review is not available",esc(error.message)) + UI.actions(UI.cancel("Close"));
  },
  // Nothing to send when no action is open; the acknowledgements and buttons are
  // set by storageRecoveryReady(), which knows roll back has its own.
  blocked: review => !review.action,
  apply: async review => {
    const pending = {...review, action: STORAGE_CHOICE || review.action};
    storageRecoveryReady();
    try {
      const result = await api("/api/operations/storage-recovery/act", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({
        id:pending.id, action:pending.action, capacity_token:pending.tokens[pending.action], confirm_capacity:true})});
      if ($("#storageRecoveryContent") !== pending.host) return;
      toast(result.detail,"ok"); closeModal();
    } catch (error) {
      if ($("#storageRecoveryContent") === pending.host)
        pending.host.innerHTML = UI.callout("warn","Check the job before trying again",`${esc(error.message)} Nothing was retried automatically.`) +
          UI.actions(UI.cancel("Close") + UI.button("Refresh review",`storageRecoveryReview(${jsArg(pending.id)})`));
    }
  },
  after: () => refreshOperations(true),
});
let STORAGE_CHOICE = null;
window.storageRecoveryReview = id => STORAGE_RECOVERY.open(id);
// Each action has its own acknowledgement: the primary one, and roll back's
// when it is offered beside a way forward.
window.storageRecoveryReady = (choice = null) => {
  const open = !!(STORAGE_RECOVERY.review?.action && !STORAGE_RECOVERY.busy);
  const primary = open && !!$("#storageRecoveryAck")?.checked;
  const rollback = open && !!$("#storageRecoveryRollbackAck")?.checked;
  if ($("#storageRecoveryApply")) $("#storageRecoveryApply").disabled = !primary;
  if ($("#storageRecoveryRollback")) $("#storageRecoveryRollback").disabled = !rollback;
  return choice && choice !== STORAGE_RECOVERY.review?.action ? rollback && choice === "rollback" : primary;
};
window.storageRecoveryApply = async choice => {
  if (!storageRecoveryReady(choice)) return;
  if (choice && !STORAGE_RECOVERY.review.tokens[choice]) return;
  STORAGE_CHOICE = choice || null;
  try { await STORAGE_RECOVERY.apply(); } finally { STORAGE_CHOICE = null; }
};

/* Inspect an outcome Homestead lost (#909): VM power, VM configuration, an import or a
   k3s batch. The shared review flow keeps the sequence, the busy flag and the
   one-shot send; this view keeps its four dialogs and the typed name. */
const POWER_RECOVERY = UI.reviewFlow({
  loading: ({mutation}) => modal(mutation === "import" ? "Check import" : mutation ? "Check VM settings outcome" : "Check VM power outcome", '<div id="powerRecoveryLoading" class="empty"><span class="spin2"></span>Checking the current resources…</div>', true, "operation-review"),
  live: () => !!$("#powerRecoveryLoading"),
  preview: async ({id, mutation}) => {
    const endpoint=mutation ? "/api/operations/vm-recovery" : "/api/operations/power-recovery";
    const review = await api(endpoint + "/preview", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id})});
    const p = review.plan;
    if (!p || typeof p.blocked !== "boolean" || (!p.blocked && !review.capacity_token)) throw new Error("The recovery review is incomplete. Nothing was resolved.");
    if (mutation && !p.blocked && (!Array.isArray(p.resources) || !p.resources.length)) throw new Error("The resource check is incomplete. Nothing was resolved.");
    return {id,...review,endpoint};
  },
  render: (review, {mutation}) => {
    const p = review.plan;
    const observed=p.observed || {}, resource=p.resource || {};
    if (mutation === "import" || p.action === "import-create") {
      review.importing = true;
      const kindName = kind => ({PersistentVolumeClaim:"Volume",Deployment:"App",Service:"Network service",Job:"Copy job"})[kind] || kind;
      const writeName = value => ({accepted:"Saved",intent:"Sent; no receipt",uncertain:"Response lost",unverified:"Receipt not verified",refused:"Rejected","not dispatched":"Not sent"})[value] || value;
      $("#mbody").innerHTML = UI.lead("Check what this import left behind. Resolving its record keeps all data and does not start or stop apps.") +
        UI.callout(p.blocked ? "bad" : "warn", p.blocked ? "Not ready to resolve" : "The import outcome is not confirmed",
          p.blocked ? (p.blockers || []).map(esc).join("<br>") : "A request that was sent may still finish later. Nothing is retried, started or deleted.") +
        UI.section("Kept resources", UI.table([{label:"Resource"},{label:"Last request"},{label:"Now"}],
          (p.resources || []).map(row=>[`${esc(kindName(row.resource.kind))} · ${esc(row.resource.name)}`,esc(writeName(row.last_write)),esc(row.relationship)]))) +
        UI.more("Identity checks and recovery limits", (p.warnings || []).map(w=>`<p>${esc(w)}</p>`).join("") +
          (p.resources || []).map(row=>`<p style="overflow-wrap:anywhere">${esc(row.resource.name)}<br>Recorded UID: ${esc(row.expected?.uid || "unverified")}<br>Current UID: ${esc(row.current?.uid || "not found")}</p>`).join("")) +
        (!p.blocked ? UI.ack("powerRecoveryAck", "The kept resources were checked, and the old request may still finish", {onchange:"powerRecoveryReady()"}) : "") +
        UI.actions(UI.cancel("Keep tracking") + UI.button("Resolve as unknown", "powerRecoveryResolve()", {kind:"pri",id:"powerRecoveryApply",disabled:true}));
      if ($(".modalbox")) $(".modalbox").scrollTop=0;
      return;
    }
    if (p.action === "k3s-cluster") {
      if ($("#mtitle")) $("#mtitle").textContent = "Review k3s batch";
      const writeName = value => ({accepted:"Saved",intent:"Sent; no receipt",uncertain:"Response lost",unverified:"Unverified",refused:"Rejected","not dispatched":"Not sent"})[value] || value;
      $("#mbody").innerHTML = UI.lead(`Review the planned VMs and kept resources for <b>${esc(p.confirm || "this batch")}</b>. Stopping tracking keeps them in the cluster, and this job no longer prevents moving Homestead's data.`) +
        UI.callout(p.blocked ? "bad" : "warn", p.blocked ? "Not ready to resolve" : "The guests' health is not confirmed",
          p.blocked ? (p.blockers || []).map(esc).join("<br>") : "The guests may still be setting up. This does not retry the batch, stop its VMs, delete data or check that k3s is ready.") +
        UI.section("Kept resources", UI.table(["Resource", "Last request", "Now"], (p.resources || []).map(row => [
          `${row.resource.kind === "VirtualMachine" ? "VM" : esc(row.resource.kind)} · ${row.resource.kind === "VirtualMachine" ? `<a onclick="vmOpen(${jsq(row.resource.namespace)},${jsq(row.resource.name)})">${esc(row.resource.name)}</a>` : esc(row.resource.name)}`,
          esc(writeName(row.last_write)), esc(row.relationship)]))) +
        UI.more("Identity checks and recovery limits", (p.warnings || []).map(w => `<p>${esc(w)}</p>`).join("") +
          (p.resources || []).map(row => `<p style="overflow-wrap:anywhere">${esc(row.resource.name)}<br>Recorded UID: ${esc(row.expected?.uid || "unverified")}<br>Current UID: ${esc(row.current?.uid || "not found")}</p>`).join("")) +
        (!p.blocked ? UI.typedConfirm({ id: "powerRecoveryName", expect: p.confirm, oninput: "powerRecoveryReady()" }) +
          UI.ack("powerRecoveryAck", "The planned VMs were checked, and an earlier request may still finish", {onchange:"powerRecoveryReady()"}) : "") +
        UI.actions(UI.cancel("Keep tracking") + UI.button("Stop tracking batch", "powerRecoveryResolve()", {kind:"pri", id:"powerRecoveryApply", disabled:true}));
      if ($(".modalbox")) $(".modalbox").scrollTop = 0;
      return;
    }
    $("#mbody").innerHTML = `<div class="update-review">
      <div class="reviewbox"><b>${mutation ? "Stop tracking and keep the resources" : "Stop tracking without changing power"}</b><p class="small">${esc(resource.namespace || "")} / ${esc(resource.name || "VM job")} · requested ${esc(p.action || "VM change")} · ${esc(p.dispatch_phase || "dispatcher busy")}</p>
        <p class="small">This does not retry, roll back or cancel anything, and it does not confirm success. It records that an admin checked, while the original outcome is still unknown.</p></div>
      ${p.blockers?.length ? `${UI.callout("bad", "", `${p.blockers.map(esc).join(" · ")}`)}` : ""}
      ${mutation && p.resources ? `<div class="reviewbox"><b>What was saved, and the current resources</b>${p.resources.map(row=>`<div class="small" style="margin-top:10px;overflow-wrap:anywhere"><b>${esc(row.resource.kind)} · ${esc(row.resource.namespace)}/${esc(row.resource.name)}</b><br>Last write: ${esc(row.last_write)} · ${esc(row.relationship)}<br>Recorded UID: ${esc(row.expected?.uid || "no verified receipt")}<br>Current UID: ${esc(row.current?.uid || "not found")}</div>`).join("")}</div>` : ""}
      ${p.observed ? `<div class="reviewbox"><b>Current state</b>
        <p class="small">VM: ${esc(observed.vm_status)} · policy: ${esc(observed.run_strategy)}</p>
        <p class="small">Instance: ${esc(observed.instance_phase)} · Ready: ${observed.ready ? "yes" : "no"} · Paused: ${observed.paused ? "yes" : "no"}</p>
        <p class="small">Queued power changes: ${esc(observed.queued_changes)} · Original VM: ${observed.same_vm ? "same identity" : "missing or replaced"}</p>
        <p class="small" style="overflow-wrap:anywhere">Reviewed VM UID: ${esc(resource.original_uid)}<br>Current VM UID: ${esc(observed.vm?.uid || "not found")}<br>Current instance UID: ${esc(observed.instance?.uid || "not found")}</p></div>` : ""}
      ${UI.notices((p.warnings || []).map(w => ["warn", w]))}
      ${!p.blocked ? `${UI.typedConfirm({ id: "powerRecoveryName", expect: p.confirm, oninput: "powerRecoveryReady()" })}
        <label class="check"><input id="powerRecoveryAck" type="checkbox" onchange="powerRecoveryReady()"> Record the outcome as unknown. The ${p.action === "k3s-cluster" ? "planned VMs were" : "VM was"} checked${mutation ? ", with what it kept" : ""}.</label>
        <p class="ui-help">The old request may still take effect later. Recording it allows a new ${mutation ? "VM change" : "power action"} to be reviewed.</p>` : ""}
      ${UI.actions(`<button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Keep tracking</button><button class="btn danger" id="powerRecoveryApply" disabled onclick="powerRecoveryResolve()">Record unknown outcome</button>`)}</div>`;
    if ($(".modalbox")) $(".modalbox").scrollTop=0;
  },
  failed: error => {
    $("#mbody").innerHTML=`${UI.callout("bad", "", `${esc(error.message)}`)}<button class="btn" onclick="closeModal()">Close</button>`;
  },
  blocked: review => review.plan.blocked, ack: "powerRecoveryAck", button: "powerRecoveryApply",
  check: review => !!(review.importing || typedConfirmMatches("powerRecoveryName")),
  apply: async review => {
    const button=$("#powerRecoveryApply");
    button.disabled=true;
    try {
      const result=await api(review.endpoint + "/resolve", {method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({id:review.id,capacity_token:review.capacity_token,confirm_capacity:true,confirm:review.plan.confirm,acknowledge_unknown:true})});
      if (result.operation) noteOperation(result.operation);
      toast(result.detail,"ok");closeModal();
    } catch(error) {
      if ($("#powerRecoveryApply")===button) {
        $("#mbody").insertAdjacentHTML("afterbegin",`${UI.callout("bad", "", `${esc(String(error.message).replace(/\.$/, ""))}. Nothing was retried. Check the job before starting a new review.`)}`);
        if ($(".modalbox")) $(".modalbox").scrollTop=0;
      }
      toast(error.message,"bad");
    }
  },
  after: () => refreshOperations(true),
});
window.powerRecoveryReview = (id, mutation = false) => POWER_RECOVERY.open({id, mutation});
window.powerRecoveryReady = () => POWER_RECOVERY.ready();
window.powerRecoveryResolve = () => POWER_RECOVERY.apply();

/* Remove what a Create VM left after an uncertain error. The review lists
   each object the job's write record made and whether it goes: only what
   this attempt provably made is removed, and a VM of that name that is not
   this attempt's keeps everything it may use. The typed VM name confirms. */
const removalKind = kind => ({VirtualMachine:"VM",PersistentVolumeClaim:"Volume"})[kind] || kind;
const VM_CREATE_REMOVAL = UI.reviewFlow({
  loading: () => modal("Remove kept resources", '<div id="vmCreateRemoveLoading" class="empty"><span class="spin2"></span>Checking the current resources…</div>', true, "operation-review"),
  live: () => !!$("#vmCreateRemoveLoading"),
  preview: async ({id}) => {
    const review = await api("/api/operations/vm-recovery/removal-preview", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id})});
    const p = review.plan;
    if (!p || typeof p.blocked !== "boolean" || (!p.blocked && !review.capacity_token)) throw new Error("The removal review is incomplete. Nothing was removed.");
    return {id, ...review};
  },
  render: review => {
    const p = review.plan;
    if ($("#mtitle")) $("#mtitle").textContent = `Remove kept resources · ${p.confirm || "VM"}`;
    $("#mbody").innerHTML = UI.lead(`Review what the failed create of <b>${esc(p.confirm || "this VM")}</b> left behind.`) +
      (p.blocked ? UI.callout("bad", "Nothing can be removed now", (p.blockers || []).map(esc).join("<br>")) : "") +
      UI.section("Kept resources", UI.table([{label:"Resource"},{label:"Now"},{label:"Outcome"}], (p.resources || []).map(row => [
        `${esc(removalKind(row.resource.kind))} · ${esc(row.resource.name)}`, esc(row.relationship), row.remove ? "Removed" : row.with_vm ? "Removed with the VM" : "Kept"]))) +
      UI.notices((p.warnings || []).map(w => ["warn", w])) +
      (!p.blocked ? UI.typedConfirm({id: "vmCreateRemoveName", expect: p.confirm, oninput: "vmCreateRemoveReady()"}) : "") +
      UI.actions(UI.cancel("Cancel") + (!p.blocked ? UI.button("Remove resources", "vmCreateRemoveApply()", {kind: "danger", id: "vmCreateRemoveApply", disabled: true}) : ""));
    if ($(".modalbox")) $(".modalbox").scrollTop = 0;
  },
  failed: error => {
    $("#mbody").innerHTML = UI.callout("bad", "", esc(error.message)) + UI.actions(UI.cancel("Close"));
  },
  blocked: review => review.plan.blocked, button: "vmCreateRemoveApply",
  check: () => typedConfirmMatches("vmCreateRemoveName"),
  apply: async review => {
    const button = $("#vmCreateRemoveApply");
    button.disabled = true;
    try {
      const result = await api("/api/operations/vm-recovery/remove", {method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({id:review.id,capacity_token:review.capacity_token,confirm:review.plan.confirm})});
      if (result.operation) noteOperation(result.operation);
      toast(result.detail, result.ok ? "ok" : result.removed ? "warn" : "bad"); closeModal();
    } catch (error) {
      if ($("#vmCreateRemoveApply") === button) {
        $("#mbody").insertAdjacentHTML("afterbegin", UI.callout("bad", "", `${esc(String(error.message).replace(/\.$/, ""))}. Review again before removing anything.`));
        if ($(".modalbox")) $(".modalbox").scrollTop = 0;
      }
      toast(error.message, "bad");
    }
  },
  after: () => refreshOperations(true),
});
window.vmCreateRemoveReview = id => VM_CREATE_REMOVAL.open({id});
window.vmCreateRemoveReady = () => VM_CREATE_REMOVAL.ready();
window.vmCreateRemoveApply = () => VM_CREATE_REMOVAL.apply();

/* A disk job whose host was removed (V2 preparation, storage allocation,
   runtime maintenance) can never finish and is never forgotten. The review
   checks the host's identity afresh and lists what the job may have left on
   the machine; ending it changes nothing there. */
let HOST_GONE = null, HOST_GONE_SEQ = 0, HOST_GONE_BUSY = false;
const hostGoneList = rows => `<ul>${(rows || []).map(row => `<li>${esc(row)}</li>`).join("")}</ul>`;
window.hostGoneReview = async id => {
  if (HOST_GONE_BUSY) return;
  HOST_GONE = null;
  const sequence = ++HOST_GONE_SEQ;
  modal("End a job for a removed host", '<div id="hostGoneLoading" class="empty"><span class="spin2"></span>Checking the host again…</div>', true, "operation-review");
  try {
    const review = await api("/api/operations/host-gone/preview", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id})});
    if (sequence !== HOST_GONE_SEQ || !$("#hostGoneLoading")) return;
    const p = review.plan;
    if (!p || typeof p.blocked !== "boolean" || (!p.blocked && !review.capacity_token)) throw new Error("The review is incomplete. Nothing was ended.");
    HOST_GONE = {id, ...review};
    $("#mbody").innerHTML = UI.lead(p.blocked
        ? `This job is tied to <b>${esc(p.node)}</b>. Homestead checks that the host has been removed before the job can be ended.`
        : `This job cannot finish because <b>${esc(p.node)}</b> was removed. Its history stays.`) +
      UI.callout(p.blocked ? "bad" : "warn", p.blocked ? "Cannot end this job" : "Effect on the host",
        p.blocked ? (p.blockers || []).map(esc).join("<br>") : (p.warnings || []).map(esc).join("<br>")) +
      UI.section("On the removed host", hostGoneList(p.left_on_host)) +
      ((p.left_in_cluster || []).length ? UI.section("Left in the cluster", hostGoneList(p.left_in_cluster)) : "") +
      UI.more("Tasks this will unblock", hostGoneList(p.released)) +
      (!p.blocked ? UI.typedConfirm({ id: "hostGoneName", expect: p.confirm, oninput: "hostGoneReady()" }) +
        UI.ack("hostGoneAck", "I checked what will remain.", {onchange:"hostGoneReady()"}) : "") +
      UI.actions(UI.cancel("Keep the job") + UI.button("End job", "hostGoneResolve()", {kind:"danger", id:"hostGoneApply", disabled:true}));
    if ($(".modalbox")) $(".modalbox").scrollTop = 0;
  } catch (error) {
    if (sequence !== HOST_GONE_SEQ || !$("#hostGoneLoading")) return;
    HOST_GONE = null;
    $("#mbody").innerHTML = UI.callout("bad", "Nothing was ended", esc(error.message)) + UI.actions(UI.cancel("Close"));
  }
};
window.hostGoneReady = () => {
  const ready = !!(HOST_GONE && !HOST_GONE_BUSY && !HOST_GONE.plan.blocked && HOST_GONE.capacity_token && $("#hostGoneAck")?.checked && typedConfirmMatches("hostGoneName"));
  if ($("#hostGoneApply")) $("#hostGoneApply").disabled = !ready;
  return ready;
};
window.hostGoneResolve = async () => {
  if (!hostGoneReady()) return;
  const review = HOST_GONE, button = $("#hostGoneApply");
  HOST_GONE = null; HOST_GONE_BUSY = true; button.disabled = true;
  try {
    const result = await api("/api/operations/host-gone/resolve", {method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({id:review.id, capacity_token:review.capacity_token, confirm_capacity:true, confirm:review.plan.confirm, acknowledge_host_gone:true})});
    if (result.operation) noteOperation(result.operation);
    toast(result.detail, "ok"); closeModal();
  } catch (error) {
    if ($("#hostGoneApply") === button) {
      $("#mbody").insertAdjacentHTML("afterbegin", UI.callout("bad", "Nothing was ended", `${esc(error.message)} Review it again before trying once more.`));
      if ($(".modalbox")) $(".modalbox").scrollTop = 0;
    }
    toast(error.message, "bad");
  } finally { HOST_GONE_BUSY = false; refreshOperations(true); }
};

/* Cancelling a job says first what it would do: what is put back, what is
   stopped with the work so far kept, and what Kubernetes cannot take back -
   for a few jobs only the tracking stops. Nothing changes until the button
   in the dialog is pressed, and a cancel that deletes data asks for the name. */
const CANCEL_LEAD = {
  rollback: "Cancelling stops this job and undoes what it changed.",
  stop: "Cancelling stops this job. What it has already done is kept.",
  forget: "This job cannot be stopped from Homestead. Cancelling only stops tracking it here.",
};
/* A cancel is several requests, and the page can be clicked between them: each
   goes to the cluster the job was on when Cancel was chosen, this one from Jobs
   or the bell, the linked one from a dialog of its own (a disk's V2 task). */
const cancelTo = cluster => ({ headers: { "Content-Type": "application/json", ...(cluster ? { "X-Homestead-Cluster": cluster } : {}) }, home: !cluster });
window.cancelOperation = async id => {
  const cluster = window.fleetHeld?.() || "";
  let plan;
  try {
    plan = await api("/api/operations/cancel-plan", { method: "POST", ...cancelTo(cluster),
      body: JSON.stringify({ id }) });
  } catch (e) {
    // Said in the dialog, with Try again while the job can still be reviewed: a toast goes, and
    // the server's words (what was and was not changed) would be missed.
    const job = (STATE.data.operations || []).find(o => o.id === id);
    const again = job && (job.cancellable || job.cleanable) ? { retry: `cancelOperation(${jsArg(id)})` } : {};
    modal(`Review · ${job?.title || "job"}`, UI.error(e, { dialog: true, title: "Homestead could not read what this would do", ...again }));
    refreshOperations(true); return;
  }
  operationPanelOpen = false;
  renderOperations();
  if (plan.image_review) {
    // The rollback finds the app by its name, which another cluster can have too.
    if ((window.fleetHeld?.() || "") !== cluster) return toast("The page was changed while this job was checked, so nothing was opened. Open Jobs and cancel it again.", "warn");
    return imageRollback(plan.image_review.ns, plan.image_review.name);
  }
  const list = rows => `<ul>${rows.map(row => `<li>${esc(row)}</li>`).join("")}</ul>`;
  const high = plan.severity === "high";
  const cleanup = plan.cleanup && plan.mode !== "forget";
  const body = !plan.can
    ? `${UI.callout("warn", { html: `${plan.copy_recovery ? "The paused copy cannot be released yet." : "It cannot be cancelled at this step."}` }, `<div>${esc(plan.why_not || "")}</div>`)}
       ${UI.actions(`<button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Close</button>`)}`
    : `<p>${esc(plan.lead || (cleanup ? "This job failed part-way. Cleaning up removes what it left behind, and the job stays in the list as failed."
        : plan.cleanup ? "This job failed. Stopping tracking keeps its failed outcome and all the resources it kept. Nothing is deleted or stopped in the cluster."
        : CANCEL_LEAD[plan.mode] || CANCEL_LEAD.stop))}</p>
      <div class="dim xs">${esc(plan.message || "")} · ${Math.round(plan.progress || 0)}% done</div>
      ${plan.undo.length ? `${UI.callout(high ? "warn" : "", { html: `${plan.cleanup_says_action ? "What it restores" : cleanup ? "What cleaning up removes" : plan.mode === "rollback" ? "What cancelling undoes" : "What cancelling does"}` }, `${list(plan.undo)}`, { attrs: 'style="margin-top:12px"' })}` : ""}
      ${plan.keeps.length ? `<div class="note" style="margin-top:10px"><b>${plan.mode === "forget" && !plan.copy_recovery ? "What continues" : "What does not change"}</b>${list(plan.keeps)}</div>` : ""}
      ${plan.options.map(option => `<label class="switch" style="margin-top:12px"><input type="checkbox" data-cancel-option="${esc(option.id)}" onchange="cancelOperationGate()" ${option.default ? "checked" : ""}> ${esc(option.label)}</label>
        ${option.detail ? `<div class="dim xs">${esc(option.detail)}</div>` : ""}`).join("")}
      ${plan.confirm ? UI.typedConfirm({ id: "oc_confirm", expect: plan.confirm, oninput: "cancelOperationGate()" }) : ""}
      ${plan.needs === "admin" && !can("admin") ? `${UI.callout("warn", "", `Cancelling this job needs an admin.`, { attrs: 'style="margin-top:12px"' })}` : ""}
      ${UI.actions(`<button class="btn ${high ? "danger" : "pri"}" id="oc_go" data-need="${esc(plan.needs || "operator")}" ${plan.confirm ? "disabled" : ""}
          onclick="cancelOperationGo(${jsq(plan.id)})">${esc(cleanup && !plan.cleanup_says_action ? "Remove what it created" : plan.action)}</button>
        <button data-dialog-dismiss="true" class="btn" onclick="closeModal()">${plan.mode === "forget" ? "Keep tracking" : plan.cleanup ? "Leave as is" : "Keep running"}</button>`)}`;
  modal(`${plan.review_title || (plan.copy_recovery ? "Check storage copy" : plan.mode === "forget" ? "Stop tracking" : cleanup ? "Clean up" : "Cancel")} · ${plan.title}`, body, false, "operation-review");
  window.__cancelPlan = { ...plan, cluster };
  if (window.applyRole) window.applyRole();
};
window.cancelOperationGate = () => {
  const plan = window.__cancelPlan || {};
  const go = $("#oc_go");
  if (go) go.disabled = (!!plan.confirm && !typedConfirmMatches("oc_confirm")) ||
    (!!plan.copy_recovery && !$("[data-cancel-option='ack']")?.checked);
};
window.cancelOperationGo = async id => {
  const plan = window.__cancelPlan || {};
  const confirm = ($("#oc_confirm")?.value || "").trim();
  if (plan.confirm && confirm !== plan.confirm) return toast(`Type ${plan.confirm} exactly to confirm`, "bad");
  const options = Object.fromEntries([...document.querySelectorAll("[data-cancel-option]")]
    .map(box => [box.dataset.cancelOption, box.checked]));
  if (plan.copy_recovery && !options.ack) return toast("First check the storage and accept that the data may be incomplete", "bad");
  const go = $("#oc_go");
  if (go) { go.disabled = true; go.textContent = plan.copy_recovery ? "Releasing…" : "Cancelling…"; }
  try {
    const result = await api("/api/operations/cancel", { method: "POST", ...cancelTo(plan.cluster),
      body: JSON.stringify({ id, options, confirm }) });
    toast(result.detail || "Cancelled", "ok");
    closeModal();
    if (result.operation) window.noteOperation(result.operation);
    if (typeof refresh === "function") refresh(true);
  } catch (e) {
    toast(e.message, "bad");
    if (go) { go.disabled = false; go.textContent = plan.action || "Cancel"; }
  }
  refreshOperations(true);
};

/* A job's log: each step it has said, with the time, then - where it has
   some - the output of what does its work: an import's copy, a rollout's
   newest pod, a k3s node's console. Follows along while the job runs. */
window.operationLog = async id => {
  window.__logTimer?.stop?.(); window.__logTimer = null;
  operationPanelOpen = false;
  renderOperations();
  const title = (STATE.data.operations || []).find(o => o.id === id)?.title || "Job";
  const sequence = window.__logSequence = (window.__logSequence || 0) + 1;
  modal(`Log · ${title}`, `<div class="logtools"><span id="oplogState"><span class="spin2"></span> Loading</span>
      <label class="switch"><input type="checkbox" id="oplogFollow" checked> Follow latest</label></div>
    <div id="oplogBody"></div>`, true);
  const stamp = t => fmtLogClock(t);
  const followLatest = () => {
    if (!$("#oplogFollow")?.checked) return;
    const steps = $("#oplogBody .oplog-steps");
    if (steps) steps.scrollTop = steps.scrollHeight;
    $$("#oplogBody pre").forEach(pre => { pre.scrollTop = pre.scrollHeight; });
  };
  $("#oplogFollow").onchange = followLatest;
  let polling = false, active = true;
  // The dialog's own read (`keep`, not the page's): closing it cancels it.
  const poll = async signal => {
    if ($("#modal").classList.contains("hidden") || !$("#oplogBody")) return false;
    if (polling || window.__logSequence !== sequence) return window.__logSequence === sequence;
    const selected = () => {
      const selection = window.getSelection?.();
      if (!selection || selection.isCollapsed || !selection.containsNode($("#oplogBody"), true)) return false;
      $("#oplogState").textContent = "Updates paused while text is selected";
      return true;
    };
    if (selected()) return;
    polling = true;
    let d;
    try { d = await api(`/api/operations/log?id=${encodeURIComponent(id)}`, signal ? { keep: true, signal } : undefined); }
    catch (e) { if (!UI.pollCancelled(signal) && window.__logSequence === sequence && $("#oplogState")) $("#oplogState").textContent = e.message; return; }
    finally { polling = false; }
    if (window.__logSequence !== sequence || $("#modal").classList.contains("hidden") || !$("#oplogBody")) return;
    if (selected()) return;
    const follow = $("#oplogFollow")?.checked;
    const box = $(".modalbox"), outerScroll = box?.scrollTop || 0;
    const stepScroll = $("#oplogBody .oplog-steps")?.scrollTop || 0;
    const kept = new Map([...$$("#oplogBody pre")].map(pre => [pre.dataset.source, pre.scrollTop]));
    const html = `<div class="between oplog-head">${UI.chip(d.status, operationTone(d.status))}
        <span class="small">${esc(d.message || "")}</span><b class="mono">${Math.round(d.progress || 0)}%</b></div>
      <div class="jobmeter"><span class="${d.status === "failed" ? "failed" : ""}" style="width:${Math.max(2, Math.min(100, d.progress || 0))}%"></span></div>
      <div class="ctitle" style="margin-top:14px">Steps</div>
      <ol class="oplog-steps">${(d.history || []).map(h => `<li class="oplog-${esc(h.s)}"><span class="mono dim xs">${esc(stamp(h.t))}</span>
        <span>${esc(h.m)}</span>${h.p ? `<span class="mono dim xs">${Math.round(h.p)}%</span>` : ""}</li>`).join("") || '<li class="dim">Nothing recorded yet.</li>'}</ol>
      ${(d.sources || []).map(src => `<div class="ctitle" style="margin-top:14px">${esc(src.title)}</div>
        ${src.note ? `<div class="dim small">${esc(src.note)}</div>` : ""}
        ${src.kind === "disk-copy" ? operationCopyProgress(src.progress, operationActive(d)) : ""}
        ${src.text ? `<pre class="logview oplog-pre${src.kind === "disk-copy" ? " oplog-copy" : ""}" data-source="${esc(JSON.stringify([src.pod || "", src.title]))}">${esc(src.text)}</pre>` : ""}`).join("")}
      ${d.sources?.length ? "" : '<p class="dim xs" style="margin-top:12px">This kind of job has no process of its own, so the steps above are its log.</p>'}`;
    if (writeJobMarkup($("#oplogBody"), html) || follow) {
      const steps = $("#oplogBody .oplog-steps");
      if (steps) steps.scrollTop = follow ? steps.scrollHeight : stepScroll;
      $$("#oplogBody pre").forEach(pre => { pre.scrollTop = follow ? pre.scrollHeight : (kept.get(pre.dataset.source) || 0); });
      if (box) box.scrollTop = outerScroll;
    }
    active = operationActive(d);
    $("#oplogState").innerHTML = active ? '<span class="ld"></span> Live · refreshes every 3 seconds' : `${esc(d.status)} · ${esc(stamp(d.finished_at || d.updated_at))}`;
    if (!active) return false;
  };
  await poll();
  if (active && window.__logSequence === sequence && $("#oplogBody")) window.__logTimer = UI.poll(poll, 3000, { later: true });
};

function operationCopyProgress(progress, active) {
  if (!progress || !Number.isFinite(progress.percent)) return '<p class="dim small">Waiting for the disk copy\'s progress…</p>';
  const percent = Math.max(0, Math.min(100, progress.percent));
  const approximate = progress.coarse && percent < 100 ? "~" : "";
  const size = Number.isFinite(progress.bytes) && progress.total_bytes > 0
    ? `${approximate}${(progress.bytes / 1024 ** 3).toFixed(1)} / ${(progress.total_bytes / 1024 ** 3).toFixed(1)} GiB` : "";
  const speed = !progress.coarse && Number.isFinite(progress.bytes_per_second) ? `${(progress.bytes_per_second / 1024 ** 2).toFixed(1)} MiB/s` : "";
  const remaining = progress.eta_seconds;
  const seconds = Math.ceil(remaining || 0), hours = Math.floor(seconds / 3600), minutes = Math.floor(seconds % 3600 / 60);
  const duration = [hours ? `${hours}h` : "", minutes ? `${minutes}m` : "", `${seconds % 60}s`].filter(Boolean).join(" ");
  const eta = !active ? percent >= 100 ? "Data transferred" : "Copy stopped" : percent >= 100 ? "Data transferred, waiting for CDI to finish"
    : progress.coarse ? "Speed and time left unavailable (progress in 1% steps)" : Number.isFinite(remaining) && remaining >= 0 ? `${duration} left` : "Estimating time left";
  return `<div class="oplog-copy-progress"><b class="mono">${approximate}${percent.toFixed(1)}%</b><span>${esc([size, speed, eta].filter(Boolean).join(" · "))}</span></div>
    <div class="jobmeter"><span style="width:${percent}%"></span></div>`;
}

window.dismissOperation = async id => {
  try {
    await api("/api/operations/dismiss", { method: "POST", home: true, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }) });
    STATE.data.operations = (STATE.data.operations || []).filter(item => item.id !== id);
    renderOperations();
  } catch (error) { toast(error.message, "bad"); }
};

$("#jobSummary").onclick = toggleOperations;
