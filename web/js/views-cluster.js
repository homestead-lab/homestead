/* Platform health: Harvester/Kubernetes control plane, quorum and onboarding. */

function clusterPill(state, text) {
  const tone = state === "healthy" ? "neutral" : state === "critical" ? "bad" : state === "unknown" ? "neutral" : "warn";
  return UI.chip(text || state || "unknown", tone);
}

// A single line per check. The summary carries the problem even when closed.
// Use native disclosures so keyboard and touch users get the same detail.
function clusterHealthCheckRow(id, glyph, title, note, tone, status, body) {
  return `<details id="cluster-${id}" class="cluster-check">
    <summary><span class="cluster-symbol">${icon(glyph)}</span><b>${esc(title)}</b>
      <span class="cluster-note">${esc(note)}</span>
      <span class="cluster-result">${UI.statusDot(tone)}${esc(status)}</span></summary>
    <div class="cluster-detail">${body}</div></details>`;
}

function clusterCheckList(rows) {
  return `<ul class="cluster-readings">${rows.map(([label, value, tone]) =>
    `<li><span>${tone ? UI.statusDot(tone) : ""}${esc(label)}</span><span>${esc(value)}</span></li>`).join("")}</ul>`;
}

function clusterHostsCheck(report, missing) {
  const nodes = report.nodes || [], ready = nodes.filter(n => n.ready).length;
  const paused = nodes.filter(n => n.ready && n.schedulable === false);
  const problems = nodes.filter(n => !n.ready || n.pressure?.length);
  const status = n => !n.ready ? "Not ready" : n.pressure?.length
    ? n.pressure.join(", ").replace(/Pressure/g, " pressure") : n.schedulable === false ? "New apps and VMs paused" : "Ready";
  const issues = [...new Set([...problems, ...paused])];
  const unknown = missing.has("Hosts") || !nodes.length;
  return clusterHealthCheckRow("hosts", "node", "Hosts", unknown ? "Host status unavailable" :
    issues.length ? issues.map(n => `${n.name} · ${status(n)}`).join(", ") : "Accepting apps and VMs",
    unknown ? "neutral" : ready < nodes.length ? "bad" : issues.length ? "warn" : "ok",
    unknown ? "Unknown" : `${ready} of ${nodes.length} ready`,
    (unknown ? "" : clusterCheckList(nodes.map(n => [n.name, status(n), !n.ready ? "bad" : issues.includes(n) ? "warn" : "ok"])))
    + UI.button("View hosts", "go('nodes')"));
}

function clusterServicesCheck(report, missing) {
  const platform = STATE.platform || {};
  const k3s = platform.distribution === "k3s" && !platform.harvester;
  const services = (report.services || []).filter(s => {
    if (s.pods) return true;
    if (k3s && ["api", "controller", "scheduler", "etcd"].includes(s.id)) return false;
    if (s.id === "harvester" && platform.harvester === false) return false;
    // Installed APIs still need a warning if all their service pods disappear.
    if (s.id === "kubevip" && platform.load_balancer === "kube-vip") return true;
    return s.required || (["harvester","longhorn","kubevirt","cdi"].includes(s.id) && platform[s.id] === true);
  });
  const unknown = missing.has("System services") || !services.length;
  const healthy = services.filter(s => s.state === "healthy").length;
  const issues = services.filter(s => s.state !== "healthy");
  const tone = s => !s.pods ? "neutral" : s.state === "healthy" ? "ok" : s.state === "critical" ? "bad" : "warn";
  const detail = s => s.pods ? `${s.ready} of ${s.pods} ready` : "No pods found";
  const note = unknown ? "Service status unavailable" : issues.length
    ? issues.map(s => `${s.name} · ${detail(s)}`).join(", ") : "All listed services are ready";
  return clusterHealthCheckRow("services", "layers", "Platform services", note,
    unknown ? "neutral" : issues.some(s => tone(s) === "bad") ? "bad" : issues.length ? "warn" : "ok",
    unknown ? "Unknown" : `${healthy} of ${services.length} healthy`,
    unknown ? "Refresh the page to check again." :
      clusterCheckList(services.map(s => [s.name, detail(s), tone(s)]))
      + (k3s ? "<p>k3s runs the control plane internally. Only services that run separately appear here.</p>" : "")
      + (issues.some(s => !s.pods) ? "<p>Check the service deployment and recent events. A missing pod alone does not confirm a failure.</p>" : ""));
}

function clusterVotesCheck(report, missing) {
  const cp = report.control_plane || {}, margin = cp.quorum_margin;
  const unknown = missing.has("Hosts") || !cp.etcd_total || margin == null;
  const note = unknown ? "Voting information unavailable" : margin < 0 ? "Too few hosts to save changes"
    : margin === 0 ? "All online votes are needed" : `${cp.quorum_needed} votes needed to save changes`;
  const role = report.onboarding;
  return clusterHealthCheckRow("votes", "shield", "Voting hosts", note,
    unknown ? "neutral" : margin < 0 ? "bad" : margin === 0 ? "warn" : "ok",
    unknown ? "Unknown" : `${cp.etcd_ready} of ${cp.etcd_total} online`,
    `<p>Voting hosts store cluster settings in etcd. A majority must be online to make changes.</p>
     ${unknown ? "" : etcdMembersHtml(cp, can("admin"))}
     ${cp.total ? `<p>Control plane · ${esc(cp.ready)} of ${esc(cp.total)} hosts ready</p>` : ""}
     ${report.versions?.kubernetes ? `<p>Kubernetes v${esc(String(report.versions.kubernetes).replace(/^v/, ""))}</p>` : ""}
     ${role?.recommended_role && can("admin") ? `<p>Suggested role for a new host · <b>${esc(role.recommended_role)}</b></p>` : ""}`);
}

function clusterOtherChecks(report, missing) {
  const certs = report.certificates, warnings = report.warnings;
  const noCerts = missing.has("Certificate requests") || !certs;
  const noEvents = missing.has("Cluster warnings") || !warnings;
  const counts = noCerts ? [] : [[certs.failed, "denied or failed"], [certs.pending, "pending"], [certs.expiring, "near expiry"]]
    .filter(([n]) => n).map(([n, label]) => `${n} ${label}`);
  const requests = certs?.entries || [];
  return clusterHealthCheckRow("certificates", "guide", "Certificate requests",
    noCerts ? "Request status unavailable" : counts.join(" · ") || "No pending or failed requests",
    noCerts ? "neutral" : certs.failed ? "bad" : counts.length ? "warn" : "ok",
    noCerts ? "Unknown" : counts.length ? "Review" : "Clear",
    noCerts ? "Refresh the page to check again." : (requests.length ?
      clusterCheckList(requests.map(r => [r.name, [r.signer, r.state].filter(Boolean).join(" · ")])) : "No requests on record.")
      + (certs.note ? `<p>${esc(certs.note)}</p>` : ""))
    + clusterHealthCheckRow("warnings", "clock", "Recent warnings", "Last 24 hours",
      noEvents ? "neutral" : warnings.length ? "warn" : "ok",
      noEvents ? "Unknown" : warnings.length ? `${warnings.length} warning${warnings.length === 1 ? "" : "s"}` : "None",
      (!noEvents && warnings.length ? `<ul class="cluster-events">${warnings.slice(0,8).map(w =>
        `<li><b>${esc(w.reason)} · ${esc(w.object)}</b> ${esc(fmtAgo(w.age_seconds))}<p>${esc(w.namespace)} · ${esc(w.message)}</p></li>`).join("")}</ul>` : "")
      + UI.button("View events", "go('events')"));
}

/* The etcd members, a tiebreaker told apart (homestead_roles): with two there
   is no failure margin, and a small machine can be the third vote. */
function etcdMembersHtml(cp, admin) {
  const members = (cp.members || []).map(m => `${esc(m.name)}${m.role === "tiebreaker" ? ` ${UI.chip("tiebreaker", "neutral", { size: "slim" })} <span class="dim xs">Votes only</span>` : ""}${m.ready ? "" : ` ${UI.chip("down", "bad", { size: "slim" })}`}`);
  // The join guide is for k3s and RKE2; Harvester adds hosts its own way.
  const joinable = ["k3s", "rke2"].includes(STATE.platform?.distribution) && !STATE.platform?.harvester;
  const add = cp.etcd_total === 2 && admin && joinable ? ` ${UI.button("Add a tiebreaker", "platformJoinGuide('tiebreaker')")}` : "";
  // On k3s an app host can be the third vote too (#364).
  const promote = cp.etcd_total === 2 && admin && STATE.platform?.distribution === "k3s" && !STATE.platform?.harvester
    ? ' <span class="dim xs">or make an app host a server under its Host actions</span>' : "";
  return members.length ? `<small class="etcd-members">${members.join(" · ")}${add}${promote}</small>` : "";
}
window.etcdMembersHtml = etcdMembersHtml;

window.clusterReviewVotes = () => {
  const votes = document.getElementById("cluster-votes");
  if (!votes) return;
  votes.open = true;
  votes.querySelector("summary").focus({preventScroll:true});
  votes.scrollIntoView({block:"center"});
};

async function viewCluster() {
  const report = await api("/api/cluster");
  STATE.data.cluster = report;
  HealthInsights.seed?.("cluster", report);
  const missing = new Set((report.unavailable || []).map(r => r.section === "Nodes" ? "Hosts" : r.section));
  const harvester = !STATE.platform || STATE.platform.harvester;
  const name = harvester ? "Harvester" : platformName(STATE.platform);
  const version = harvester ? report.versions?.harvester : STATE.platform.version;
  const platform = version ? `${name} v${String(version).replace(/^v/, "")}` : name;
  const actions = moreMenu([
    { label: "Shut down cluster…", icon: "power", run: "clusterShutdown()", need: "admin", danger: true },
    { label: "Remove a host", icon: "trash", run: "clusterRemovePick()", need: "admin", danger: true }
  ]) + `<button class="btn pri" data-need="admin" onclick="clusterOnboarding()">${icon("plus")}Add a host</button>`;
  paint(`${UI.pageHeader("Cluster", esc(platform), actions, {descriptionAttrs:'class="cluster-phone-version"'})}
  <div class="cluster-overview">
    ${report.state === "critical" ? UI.callout("bad", "Wait before restarting hosts", "Resolve critical issues before maintenance.") : ""}
    ${missing.size ? `<div id="cluster-missing" tabindex="-1">${UI.callout("warn", "Some checks are unavailable", esc([...missing].join(", ")))}</div>` : ""}
    <section class="card flat" id="clusterHealth"><div data-insight="full">${HealthInsights.fullBody()}</div></section>
    <section class="card flat cluster-checks">
      <div class="cluster-checks-title"><h3>System checks</h3>
        <div><span class="cluster-wide-version">${esc(platform)}</span>${!harvester ? UI.button("Updates", "settingsTab('updates');go('settings')") : ""}</div>
      </div>
      ${clusterHostsCheck(report, missing)}
      ${clusterServicesCheck(report, missing)}
      ${clusterVotesCheck(report, missing)}
      ${clusterOtherChecks(report, missing)}
    </section>
    <div id="clusterGitops"></div>
    <div id="clusterUps">${STATE.data.upsHtml || ""}</div>
    ${harvester ? `<div id="clusterUpgrades">${STATE.data.upgradeHtml || ""}</div>
      <div id="clusterComponents">${STATE.data.componentsHtml || ""}</div>` : ""}
    ${can("admin") ? `<div id="clusterCleanup">${STATE.data.cleanupHtml || ""}</div>` : ""}
  </div>`);
  if (window.can && can("admin")) clusterCleanupPaint();
  // k3s and RKE2 have a single strategy-aware upgrade path in Settings.
  if (harvester) {
    clusterUpgradesPaint();
    clusterComponentsPaint();
  }
  clusterGitopsPaint();
  upsClusterPaint();
  HealthInsights.load();
}

/* ---------------- what the platform runs ----------------
   The cluster, Longhorn, KubeVirt and CDI: the version each runs, the newest
   published, and - where Homestead can - an upgrade to the next version,
   one minor at a time, as each project supports. */
async function clusterComponentsPaint(force = false) {
  try {
    const report = await api("/api/cluster/components" + (force ? "?force=1" : ""));
    STATE.data.components = report;
    STATE.data.componentsHtml = componentsCard(report);
    const host = $("#clusterComponents");
    if (host) host.innerHTML = STATE.data.componentsHtml;
    const settingsHost = $("#settingsComponents");
    if (settingsHost) settingsHost.outerHTML = componentsCard(report, true);
    if (settingsHost) checkStableUpgrade();
    if (window.applyRole) applyRole();
    if (force) toast("Releases checked", "ok");
  } catch (e) {
    const host = $("#settingsComponents");
    if (host && host.querySelector(".spin2")) host.innerHTML = `${UI.moduleHeader(`Platform versions`, ``, `<button class="btn sm" onclick="clusterComponentsPaint(true)">${icon("refresh")}Check now</button>`)}
      <div class="empty small">The platform versions could not be loaded. ${esc(e.message)}</div>`;
    if (force) toast(e.message, "bad");
  }
}
window.clusterComponentsPaint = clusterComponentsPaint;

const COMPONENT_HOW = {
  harvester: "comes with Harvester", helmchart: "installed by Homestead", suc: "system-upgrade-controller",
  manual: "installed outside Homestead",
  manifests: "managed by Homestead",
};

function componentRow(c) {
  const running = (STATE.data.operations || []).find(op => op.kind === "platform-upgrade" && !["succeeded", "failed", "cancelled"].includes(op.status)
    && op.title.startsWith(`Upgrade ${c.name} `));
  const harvester = c.id === "cluster" && c.how === "harvester";
  // One line: the version it runs, the one offered next, and one reason.
  const version = !c.installed ? UI.chip("not reported", "neutral", { size: "slim" })
    : `<b class="mono">${esc(c.installed)}</b>${c.next ? ` → <b class="mono">${esc(c.next)}</b>`
      : harvester || c.behind || c.error ? "" : ` ${UI.chip("up to date", "ok", { size: "slim" })}`}`;
  const reason = componentReason(c);
  const nodes = c.mixed && c.nodes ? `<div class="dim xs">${Object.entries(c.nodes).map(([n, v]) => `${esc(n)} ${esc(v)}`).join(" · ")}</div>` : "";
  const action = running ? UI.chip("upgrading", "info", { size: "slim" })
    : c.next ? `<button class="btn sm pri" data-need="admin" onclick="componentUpgrade(${jsq(c.id)})">Review update</button>`
    : c.can_manage ? `<button class="btn sm" data-need="admin" onclick="componentManageOperator(${jsq(c.id)})">Enable upgrades</button>` : "";
  return `<div class="release-row component-row"><div>
      <span class="cluster-kicker" title="${esc(c.note || COMPONENT_HOW[c.how] || "")}">${esc(c.name.toUpperCase())}</span>
      <div>${version}${c.phase && c.phase !== "Deployed" ? ` ${UI.chip(c.phase, "warn", { size: "slim" })}` : ""}${reason ? ` <span class="dim xs">· ${reason}</span>` : ""}</div>
      ${c.error ? UI.chip("Check incomplete", "neutral", {size:"slim"}) : ""}
      ${installedPlatformResult(c.installed_validation)}${nodes}${running ? "" : componentCheckLine(c)}</div>
    <div class="row">${c.id === "longhorn" ? actionBar([
      !running && c.next && {label:`Upgrade to ${c.next}`,run:`componentUpgrade(${jsq(c.id)})`,need:'admin'},
      {label:'V2 upgrade status',run:'lhV2Upgrade()'},
      c.notes_url && {label:'Release notes',run:`window.open(${jsq(safeUrl(c.notes_url))},'_blank','noopener,noreferrer')`}
    ]) : `${c.notes_url ? `<a class="btn sm" href="${safeHref(c.notes_url)}" target="_blank" rel="noopener noreferrer">${icon("ext")}Release notes</a>` : ""}${action}`}</div></div>`;
}

/* The one reason after the versions: the steps still to come, the newer
   versions held back by the validated-versions list, or who upgrades it. */
function componentReason(c) {
  const held = c.held || [];
  const bad = held.find(h => h.status === "bad");
  const untested = held.filter(h => h.status !== "bad");
  const parts = [];
  if (c.steps_left && c.next && !held.some(h => h.version === c.newest)) parts.push(`then on to ${esc(c.newest)}, one minor version at a time`);
  if (bad) parts.push(`<span title="${esc(bad.reason || "")}">${esc(bad.version)} held back: ${esc(bad.reason && bad.reason.length <= 60 ? bad.reason : "known to break something")}</span>`);
  if (c.versions_note) parts.push(esc(c.versions_note));
  else if (untested.length) parts.push(`${esc(untested[0].version)}${untested.length > 1 ? ` and ${untested.length - 1} more` : ""} held until the resulting combination passes testing`);
  if (c.tested_upgrade?.install_run) {
    parts.push(platformRunLink(c.tested_upgrade.install_run, "Tested together"));
    parts.push(c.tested_upgrade.run ? platformRunLink(c.tested_upgrade.run, "Upgrade tested") : "No passing upgrade test published");
  }
  if (!parts.length && c.behind && !c.next) {
    const how = c.note || COMPONENT_HOW[c.how] || "upgraded elsewhere";
    parts.push(`${esc(c.newest)} is out, ${esc(how.charAt(0).toLowerCase() + how.slice(1))}`);
  }
  return parts.join(" · ");
}

/* Only Homestead's own test runs may appear as evidence links. */
function platformRunLink(evidence, label = "Test run") {
  return /^https:\/\/github\.com\/homestead-lab\/homestead\/actions\/runs\/\d+(?:\/attempts\/\d+)?\/?$/.test(evidence)
    ? `<a class="linkish" target="_blank" rel="noopener" href="${esc(evidence)}">${esc(label)}</a>` : "";
}

function installedPlatformResult(entry) {
  if (!entry) return "";
  const verdict = entry.status === "validated" ? "Passed Homestead tests"
    : entry.status === "bad" ? (entry.workaround_available ? "Known issue · workaround available" : "Known issue")
    : entry.inconclusive ? "Test inconclusive" : "No test result yet";
  const reason = (entry.status === "bad" || entry.inconclusive) && entry.reason ? ` · ${esc(entry.reason)}` : "";
  const run = platformRunLink(entry.evidence);
  return `<div class="dim xs">Installed version · ${verdict}${reason}${run ? ` · ${run}` : ""}</div>`;
}

function platformTestVerdict(e) {
  const [label, tone] = e.inconclusive ? ["Inconclusive", "warn"]
    : ({validated:["Passed", "ok"], bad:["Failed", "bad"]}[e.status] || ["Untested", "neutral"]);
  return UI.chip(label, tone, {size:"slim"});
}

function platformTestComparison(entry, report, hosts) {
  const current = new Map((report?.components || []).map(c => [c.validation_part || (c.id === "cluster" ? report.distribution || c.name : c.id), c]));
  const stack = entry.installed_with || {}, rows = [];
  const add = (name, tested, installed, normalize = value => value) => {
    const values = [...new Set(installed.map(v => v || "Not reported"))];
    const differs = tested && installed.some(value => value && normalize(value) !== normalize(tested));
    rows.push([esc(name), esc(tested || "Not recorded"), esc(values.join(", ") || "Not reported")
      + (differs ? ` ${UI.chip("Different", "warn", {size:"slim"})}` : "")]);
  };
  for (const part of new Set([...Object.keys(stack), ...current.keys()])) {
    const c = current.get(part);
    const versions = c?.nodes && Object.keys(c.nodes).length ? Object.values(c.nodes) : [c?.installed];
    add(c?.name || part, stack[part], versions, value => value.replace(/^v(?=\d)/, ""));
  }
  const columns = ["Component", "In the test", "On this cluster"].map(label => ({label}));
  let html = Object.keys(stack).length ? UI.table(columns, rows) : '<p class="dim small">This result has no recorded platform inventory.</p>';
  const env = entry.test_environment || {};
  rows.length = 0;
  add("Host kernel", env.kernel, hosts.map(h => h.kernel));
  add("Operating system", env.os, hosts.map(h => h.os));
  add("Architecture", env.architecture, hosts.map(h => h.info?.architecture), value => ({x86_64:"amd64", aarch64:"arm64"}[value] || value));
  for (const [name, value] of Object.entries(env.sysctls || {})) add(name, String(value), []);
  html += UI.section("Test environment", UI.table([ {label:"Setting"}, ...columns.slice(1)], rows));
  return html;
}

window.platformTestDetails = async (part, version) => {
  const entry = STATE.data.validated?.platform_results?.[part]?.find(e => e.version === version);
  if (!entry) return;
  const evidence = platformRunLink(entry.evidence);
  const summary = [platformTestVerdict(entry), esc(entry.tested || ""), evidence].filter(Boolean).join(" · ");
  modal(`Test details · ${part} ${version}`, `<div class="row">${summary}</div>
    ${entry.reason ? `<p class="small">${esc(entry.reason)}</p>` : ""}
    <div id="platformTestComparison" class="small">Reading installed versions…</div>
    ${UI.actions('<button class="btn" data-dialog-dismiss="true" onclick="closeModal()">Close</button>')}`, true);
  const target = $("#platformTestComparison");
  const [components, hosts] = await Promise.allSettled([api("/api/cluster/components"), api("/api/nodes")]);
  if (!target.isConnected) return;
  const missing = [];
  if (components.status === "rejected") missing.push("installed platform versions");
  if (hosts.status === "rejected") missing.push("host details");
  const note = missing.length ? `<p class="note">Could not read ${missing.join(" or ")} from this cluster.</p>` : "";
  target.innerHTML = note + platformTestComparison(entry, components.value, hosts.value || []);
};

function platformTestResults(results) {
  const rows = Object.entries(results || {}).flatMap(([part, entries]) => entries.slice().reverse()
    .filter(e => e.status === "validated" && !e.inconclusive).map(e => {
      const details = `<button class="btn sm" onclick="platformTestDetails(${jsq(part)},${jsq(e.version)})">Compare versions</button>`;
      return [esc(part), esc(e.version), esc(e.tested || "—"), details];
    }));
  return rows.length ? UI.more("Individually tested versions", UI.table(["Component", "Version", "Tested", "Details"].map(label => ({label})), rows)) : "";
}

const combinationLabel = part => ({kernel:"Host kernel", kernel_package:"Kernel package", longhorn:"Longhorn", kubevirt:"KubeVirt", cdi:"CDI", rke2:"RKE2", multus:"Multus"}[part] || part);

function combinationDescription(spec) {
  if (!spec) return "";
  const distro = "k3s" in spec.parts ? "k3s" : "RKE2";
  const layout = spec.tested_topology === "three-server-ha" ? "Tested on three k3s hosts" : spec.topology === "three-server-ha" ? `Three ${distro} servers`
    : spec.topology === "multi-node" ? `Multiple ${distro} hosts` : `Single ${distro} host`;
  return [layout, `${spec.host.os === "ubuntu" ? "Ubuntu" : spec.host.os} ${spec.host.release} ${spec.host.arch}`, `Homestead ${spec.homestead}`].map(esc).join(" · ");
}

function combinationVersions(spec, after, observed = false) {
  if (!spec) return "";
  const pinned = row => ({kernel:row.host.kernel, ...(row.kernel_package_version ? {kernel_package:row.kernel_package_version} : {}), ...row.parts});
  const versions = pinned(spec), next = after && pinned(after);
  const pairs = Object.entries(versions);
  const pins = after ? UI.table(["Component", "Installed", "After update"].map(label => ({label})),
    pairs.map(([part, version]) => [esc(combinationLabel(part)), esc(version),
      !next[part] ? "Not recorded" : next[part] === version ? esc(version) : `<strong class="combination-change">${esc(next[part])}</strong>`]))
    : UI.facts(pairs.map(([part, version]) => [combinationLabel(part), `<span class="mono">${esc(version)}</span>`]), {icons:false});
  const settings = Object.entries((after || spec).host.sysctls || {}).map(([key, value]) => `<code>${esc(key)} = ${esc(value)}</code>`).join(" · ");
  return `<div class="combo-versions"><div class="combo-profile">${combinationDescription(after || spec)}</div>${pins}
    ${settings ? UI.more(observed ? "Current host settings" : "Required host settings", `<div class="combination-settings">${settings}</div>`) : ""}</div>`;
}

function combinationEligibility(row, installed) {
  const spec = installed?.spec;
  if (!spec) return esc(installed?.reason || "Check your installed versions before planning a move.");
  if (row.id === installed.id) return "You are running this set.";
  if (row.topology !== spec.topology) return "This test used a different host layout.";
  if (!row.kernel_package_version) return "This older test did not record the exact kernel package required for a move.";
  if (row.kernel_package_version !== spec.kernel_package_version || ["os","release","arch","kernel"].some(k => row.host[k] !== spec.host[k])
      || Object.entries(row.host.sysctls || {}).some(([key,value]) => spec.host.sysctls?.[key] !== value))
    return "This test requires a different host configuration or kernel package.";
  if (Object.keys(row.parts).sort().join() !== Object.keys(spec.parts).sort().join())
    return "This test used a different selection of platform components.";
  const older = Object.keys(row.parts).filter(k => upgradeNewer(spec.parts[k], row.parts[k]));
  if (older.length) return `This set would downgrade ${older.map(k => esc(combinationLabel(k))).join(", ")}. Only forward updates are supported.`;
  return "";
}

function combinationCatalogue(rows, sourceId, all = false) {
  const installed = STATE.data.components?.installed_combination;
  const current = installed?.storage_warning;
  if (current?.evidence_id && current.id === sourceId) sourceId = current.evidence_id;
  const source = rows.find(r => r.id === sourceId);
  const relevant = source && !all ? rows.filter(r => r.topology === source.topology
    && ["os","release","arch"].every(k => r.host[k] === source.host[k]) && ("k3s" in r.parts) === ("k3s" in source.parts)) : rows;
  const selected = relevant.find(r => r.id === sourceId) || relevant.find(r => r.id === installed?.move?.target_id) || relevant.at(-1);
  if (!selected) return UI.lead("No signed combinations are available for installation.");
  const offer = installed?.conditional?.find(item => (item.target.evidence_id || item.target.id) === selected.id);
  const subject = current?.evidence_id === selected.id ? current : offer?.target || selected;
  const check = installed?.disk_check || offer?.disk_check;
  const hold = combinationEligibility(subject, installed) || (offer?.disk_check ? "" : offer?.reason);
  const links = rows.flatMap(row => [...row.upgrades_from, ...(row.kernel_upgrades_from || [])]
    .filter(e => e.id === selected.id).map(e => {
      const changed = row.host.kernel !== selected.host.kernel ? "kernel" : Object.keys(row.parts).find(k => row.parts[k] !== selected.parts[k]);
      return [esc(combinationLabel(changed)), esc(changed === "kernel" ? selected.host.kernel : selected.parts[changed]),
        esc(changed === "kernel" ? row.host.kernel : row.parts[changed]), platformRunLink(e.run, changed === "kernel" ? "Rolling upgrade tested" : "Upgrade tested")];
    }));
  const select = relevant.length > 1 ? `<label class="f">Tested combination<select onchange="browseTestedCombinations(this.value, ${all})">${[...relevant].reverse().map(r =>
    `<option value="${esc(r.id)}" ${r.id === selected.id ? "selected" : ""}>${combinationDescription(r)} · ${esc(r.host.kernel)} · ${esc(r.tested)} · ${esc(r.id.slice(0,8))}</option>`).join("")}</select></label>` : "";
  const warning = !!(subject.rolling_run || subject.tested_topology);
  const action = hold ? `<div class="combo-safety">${icon("info")}<div>${esc(hold)}</div></div>`
    : STATE.data.validated?.settings?.platform === "validated" ? warning
      ? (!check || check.state === "ready" ? UI.button("Review update and disk space", `reviewCombinationMove(${jsArg(subject.id)})`, {kind:"pri",attrs:'data-need="admin"'}) : "")
      : UI.button("Plan a move to this set", `showCombinationPath(${jsArg(selected.id)})`, {kind:"pri"}) : "";
  if (warning) return select + UI.section("Compatibility", localDiskStatus(check) + action + storageEvidence(subject) + combinationVersions(subject),
    UI.chip("Validated", "ok")) + (relevant.length < rows.length ? UI.button("Show all tested combinations", `browseTestedCombinations(${jsArg(selected.id)}, true)`) : "");
  return select + UI.section("Installation and app tests", action + combinationVersions(selected)
      + `<div class="combo-line combo-hint"><span>${icon("check")}Passed ${esc(selected.tested)}</span>${platformRunLink(selected.install_run, "View install and app tests")}</div>`,
    UI.chip("Tested together", "ok")) + UI.more(`Tested upgrades from this set · ${links.length}`, links.length
    ? UI.table(["Component", "Installed", "After update", "Evidence"].map(label => ({label})), links)
    : UI.lead("No passing upgrade test has been published from this combination."))
    + (relevant.length < rows.length ? UI.button("Show all tested combinations", `browseTestedCombinations(${jsArg(selected.id)}, true)`) : "");
}

function combinationPlanSteps(steps, conditional = false, validated = false) {
  return `<div class="combo-timeline">${UI.steps(steps.map((step, i) => {
    const key = ["k3s", "rke2"].includes(step.part) ? "cluster" : step.part;
    const impact = COMPONENT_EFFECT[key]?.({}, step.to);
    return {
      title: step.part === "kernel" ? `Restart ${step.node}` : combinationLabel(step.part),
      asideHtml: step.part === "kernel" ? UI.chip("Untested upgrade", "warn")
        : conditional && i === steps.length - 1 ? UI.chip(validated ? "Validated" : "Conditional", validated ? "ok" : "warn")
        : step.combination ? UI.chip("Tested together", "ok") : UI.chip("Untested combination", "warn"),
      detailHtml: `<div class="combo-delta"><span>${esc(step.from)}</span> → <strong>${esc(step.to)}</strong></div>`
        + (impact ? `<div class="combo-impact">${esc(impact)}</div>` : "")
        + (step.part === "kernel" ? "" : step.spec ? UI.more("Versions after this step", combinationVersions(step.spec), false, `step-${i}`) : "")
    };
  }))}</div>`;
}

window.showCombinationPath = async (target = "") => {
  modal("Move to a tested set", '<p id="comboPathLoading">Reading installed versions…</p>');
  const loading = $("#comboPathLoading");
  try {
    const path = await api("/api/cluster/components/path?target=" + encodeURIComponent(target));
    if (!loading || $("#comboPathLoading") !== loading || !modalIsOpen()) return;
    const first = path.steps?.[0];
    const review = ["tested-steps", "needs-tests"].includes(path.status) && path.steps?.length > 1 && path.target_id
      ? UI.button("Review this plan", `reviewCombinationMove(${jsArg(path.target_id)})`, {kind:"pri", attrs:'data-need="admin"'})
      : path.next_component && first ? UI.button("Review update", `reviewCombinationStep(${jsArg(path.next_component)},${jsArg(path.next_source_id)},${jsArg(first.combination)})`, {kind:"pri", attrs:'data-need="admin"'}) : "";
    const destination = path.destination && !first ? UI.section("Destination", combinationVersions(path.destination)) : "";
    const intro = path.status === "separate-review" || path.status === "unavailable"
      ? UI.callout("info", "Move unavailable", esc(path.reason)) : UI.lead(esc(path.reason));
    modal("Move to a tested set", intro + (first ? combinationPlanSteps(path.steps) : destination)
      + platformRunLink(path.destination?.install_run, "View destination test") + UI.actions(UI.cancel("Close") + review));
  } catch (error) {
    if (loading && $("#comboPathLoading") === loading) loading.textContent = error.message;
  }
};

function currentCombinationMove() {
  return (STATE.data.operations || []).find(op => op.kind === "combination-move" && op.move
    && !["succeeded", "cancelled", "failed"].includes(op.status));
}

function storageEvidence(row) {
  return UI.more("Storage requirements", UI.lead("Keep free space on every storage disk. If a disk runs low, volumes may stay offline after a restart.")
    + `<div class="combo-line">${platformRunLink(row.install_run, "Installation checks")}${platformRunLink(row.rolling_run, "Rolling restart test")}</div>`,
    false, "test-" + row.id);
}

function localDiskStatus(check) {
  if (!check) return "";
  if (check.state === "low") return UI.callout("warn", "This cluster needs more disk space",
    esc(check.reason) + " Volumes could stay offline after a restart.", {className:"combo-notice"});
  if (check.state !== "ready") return UI.callout("info", "Could not verify storage on this cluster",
    esc(check.reason || "Check storage before updating."), {className:"combo-notice"});
  return `<div class="combo-line"><span>This cluster · ${esc(check.count)} ${check.count === 1 ? "disk" : "disks"}</span>${UI.chip("Enough space", "ok")}</div>`;
}

function conditionalOffer(installed) {
  const item = installed?.conditional?.[0];
  if (!item) return "";
  const row = item.target;
  const validated = row.rolling_run || row.tested_topology;
  const check = item.disk_check || (item.disk_count ? {state:"ready", count:item.disk_count} : null);
  const action = check?.state === "ready" && !item.reason ? UI.button(validated ? "Review update" : "Review conditional update",
    `reviewCombinationMove(${jsArg(row.id)})`, {attrs:'data-need="admin"'}) : "";
  return UI.section(validated ? "Validated update" : "Conditional set",
    (row.tested_topology ? UI.lead("These versions were tested on three hosts.") : "")
    + (installed.disk_check ? "" : localDiskStatus(check)) + (!check && item.reason ? UI.lead(esc(item.reason)) : "")
    + UI.more("Versions", combinationVersions(row)) + storageEvidence(row) + action);
}

function combinationMoveStatus(installed, job) {
  if (job) {
    const {phase, completed, steps} = job.move;
    const live = window.moveStepStatus?.(job);
    const step = steps[completed];
    const title = phase === "paused" ? "Move paused" : job.move.custom ? "Upgrading cluster" : job.move.validated_with_warning ? "Applying validated update" : job.move.conditional ? "Conditional update" : "Moving to a tested set";
    const progress = job.move.review_recovery ? `${esc(completed)} of ${steps.length} steps complete` : phase === "preparing" ? "Preparing storage" : phase === "observing" ? "Checking the first host" : step ? `Step ${esc(completed + 1)} of ${steps.length} · ${esc(step.name)} ${esc(step.from)} → ${esc(step.to)}` : "";
    return UI.callout(phase === "paused" ? "warn" : "info", title,
      `<div class="combo-current">${progress}</div>${live?.stage && phase !== "paused" ? UI.chip(live.stage + (live.pct !== null ? ` · ${live.pct}%` : ""), "info") : ""}<div class="combo-wait">${esc(live?.message ?? job.message?.replace(/^Move paused\. /, ""))}</div>`,
      {className:"combo-notice", actions:(job.move.review_recovery ? moveRecoveryButton(job.id) : "")
        + UI.button("View move in Jobs", `openJob(${jsArg(job.id)})`, {size:"sm"})});
  }
  const route = installed.move;
  if (installed.restart_node) {
    const review = window.can?.("admin") ? UI.button("Review restart", `nodePowerReview(${jsArg(installed.restart_node)},"reboot")`, {attrs:'data-need="admin"'}) : "";
    return UI.callout("warn", "Version check paused", esc(installed.reason), {actions:review});
  }
  if (route?.status === "unavailable" && installed.conditional?.length) return "";
  if (route?.status === "separate-review" || (!installed.run && route?.status === "unavailable"))
    return UI.callout("info", route.status === "separate-review" ? "Separate review needed" : "Why platform updates are on hold",
      esc(route.reason), {className:"combo-notice"});
  const reason = !installed.run ? UI.lead(esc(installed.reason || "Installed combination evidence is unavailable.")) : "";
  if (!route?.steps || !route.target_id || (installed.run && route.steps === 1)) return reason;
  const count = route.untested ? ` · ${route.untested} untested` : "";
  const action = route.steps > 1 && window.can?.("admin") ? "reviewCombinationMove" : "showCombinationPath";
  return reason + UI.button(`Review move · ${route.steps} update${route.steps === 1 ? "" : "s"}${count}`,
    `${action}(${jsArg(route.target_id)})`);
}

window.refreshCombinationMove = () => {
  const host = $("#combinationMoveStatus");
  if (!host || !STATE.data.components?.installed_combination) return;
  if (host.hasAttribute("data-validated")) {
    const card = $("#settingsComponents");
    if (card) card.outerHTML = componentsCard(STATE.data.components, true);
    checkStableUpgrade();
    window.applyRole?.();
    return;
  }
  const installed = STATE.data.components.installed_combination, move = currentCombinationMove();
  host.innerHTML = combinationMoveStatus(installed, move) + (move ? "" : conditionalOffer(installed));
};

function combinationMoveRequest(action, body) {
  return api("/api/cluster/components/move/" + action, {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
}

function moveRecoveryButton(id) {
  return window.can?.("admin") ? UI.button("Review and continue", `reviewMoveRecovery(${jsArg(id)})`,
    {size:"sm",kind:"pri",attrs:'data-need="admin"'}) : "";
}

function moveRecoveryDetails(review, skipWait) {
  const {host, recovered, security = [], steps, until, downtime, release} = review;
  const waiting = until * 1000 > Date.now();
  const next = waiting ? `Monitoring of ${esc(host)} continues until ${fmtNextHtml(until * 1000)}.`
    : "The monitoring period has ended. Homestead will check the first host again.";
  const summary = review.controller_review
    ? UI.callout("ok","Upgrade controller verified",
      "Homestead manages Kubernetes upgrades and the cluster passed its health checks."
      + (review.finished.length ? `<div>Already complete · ${review.finished.map(esc).join(" · ")}. These steps won’t run again.</div>` : ""))
      + UI.lead(`Continue to update ${esc(steps[0].name)} one host at a time. Homestead checks health before moving to the next host.`)
    : review.release_review
    ? UI.callout("ok","Cluster health checks passed",
      `Homestead ${esc(release)} verified the original plan. Completed steps won’t run again.<div class="dim small">${review.finished.map(esc).join(" · ")}</div>`)
      + UI.lead(review.monitor ? "First host monitoring will start before any further changes."
        : steps.length ? `After one more health check, the next step can start immediately — ${esc(steps[0].name)}.`
        : "One final health check remains. No more updates will start.")
    : skipWait
    ? UI.callout("warn", `${review.next_host} may restart immediately`,
      `Waiting until ${fmtNextHtml(until * 1000)} gives problems on ${esc(host)} more time to appear before other hosts update.`)
      + UI.lead("Health checks passed. Homestead will check again before continuing. Future upgrades keep their usual wait.")
    : UI.callout("ok", review.probe_ready ? `Node probe ready on ${host}` : recovered.length ? "Storage has recovered" : "Cluster health checks passed",
      recovered.length ? `All required copies are healthy for ${recovered.map(esc).join(", ")}. Host, app and VM checks passed.`
        : `${esc(host)} has updated. No other host has restarted as part of this upgrade.`)
      + UI.lead(next + " If checks pass, the remaining steps start automatically.");
  return `<div class="combo-review">
    ${summary}
    ${steps.length ? UI.more(`${steps.length} ${steps.length === 1 ? "step" : "steps"} remaining · ${steps[0].name} next`,
      UI.facts(steps.map(s => [s.name, `${esc(s.from)} → ${esc(s.to)}`]), {rows:true})
        + (release && !review.release_review ? UI.lead(`Homestead ${esc(release)} verified the same versions and remaining steps.`) : "")) : ""}
    ${downtime.length ? UI.callout("warn","During restarts",downtime.map(d =>
      `<div>${esc(d.claim)} on ${esc(d.host)} · ${d.paused ? "Backups and transfers will pause." : "Already offline. Leave this disk unused until the host returns."}</div>`).join("")) : ""}
    ${security.length ? UI.more("Security updates remain separate", UI.lead(security.map(esc).join(" · ") + ". Review these in Host updates after the upgrade.")) : ""}
    <p class="dim small">${review.controller_review ? "The original approval deadline still applies." : "The original restart and storage approvals still apply."}</p></div>`;
}

window.reviewMoveRecovery = async (id, skipWait = false) => {
  childModal(skipWait ? "Skip the remaining monitoring time?" : "Review paused upgrade",
    '<div id="moveRecovery" role="status">Checking hosts, storage, alerts and the remaining steps…</div>');
  const root = $("#moveRecovery");
  const retry = error => {
    if (!root || $("#moveRecovery") !== root) return;
    root.innerHTML = UI.callout("warn", skipWait ? "Could not confirm the skip" : "Upgrade still paused", esc(error.message))
      + UI.actions(UI.cancel("Close") + UI.button("Check again", `reviewMoveRecovery(${jsArg(id)}, ${skipWait})`));
  };
  try {
    const review = await combinationMoveRequest(skipWait ? "skip-wait/review" : "recovery", {id});
    if (!root || $("#moveRecovery") !== root) return;
    root.innerHTML = moveRecoveryDetails(review, skipWait) + UI.actions(UI.cancel(skipWait ? "Keep monitoring" : "Close")
      + UI.button(skipWait ? "Skip wait and continue" : "Continue upgrade", "", {kind:"pri",id:"moveRecoveryConfirm",attrs:'data-need="admin"'}));
    const button = $("#moveRecoveryConfirm");
    button.onclick = async () => {
      if (button.disabled || $("#moveRecovery") !== root) return;
      button.disabled = true;
      button.textContent = "Checking again…";
      try {
        const result = await combinationMoveRequest(skipWait ? "skip-wait" : "resume", {id, expires:review.expires, token:review.token, confirm:true});
        if ($("#moveRecovery") === root) closeModal();
        toast(result.message, "ok");
        refreshOperations(true);
      } catch (error) { retry(error); }
    };
  } catch (error) { retry(error); }
};

window.moveConsentChanged = () => {
  const button = $("#comboMoveStart");
  const mode = $("#comboPreparation")?.value;
  if (button) button.disabled = ["#comboDiskConsent","#comboMoveConsent","#comboRestarts","#comboOneCopy","#comboDestination","#comboDowntime"].some(id => $(id) && !$(id).checked)
    || mode === "" || (mode === "snapshot" && !$("#comboSnapshotConsent")?.checked);
};

let clusterUpgradeOptions, clusterSelection;

window.openClusterUpgrade = async () => {
  modal("Upgrade cluster", '<p id="clusterUpgradeLoading">Checking host packages and component releases…</p>');
  const loading = $("#clusterUpgradeLoading");
  try {
    const choices = await combinationMoveRequest("preview", {choices:true});
    if (!loading || $("#clusterUpgradeLoading") !== loading || !modalIsOpen()) return;
    clusterUpgradeOptions = choices;
    const choice = (id, label, detail, disabled = false) =>
      `<label class="cluster-upgrade-choice"><input type="radio" name="clusterUpgrade" value="${id}" onchange="clusterUpgradeChanged()"${disabled ? " disabled" : ""}${id === "latest" ? " checked" : ""}>
        <span><b>${label}</b><span class="combo-hint">${detail}</span></span></label>`;
    modal("Upgrade cluster", `<div class="combo-review">
      <div class="cluster-upgrade-choices">
        ${choice("latest","Latest stable versions","Use available releases for managed components.")}
        ${choice("tested","Latest tested combination",choices.tested ? "Use the newest matching set tested together." : "No newer matching set is available.",!choices.tested)}
        ${choice("select","Choose individual versions","Keep or change each component.")}
      </div>
      <div id="clusterUpgradeFields"></div>
      <div id="clusterUpgradeSummary" aria-live="polite"></div>
      ${choices.installed.longhorn ? UI.lead("Longhorn stays on its current version. Storage upgrades have a separate review.") : ""}
      </div>` + UI.actions(UI.cancel("Cancel") + UI.button("Review upgrade", "reviewClusterUpgrade()",
        {kind:"pri",attrs:'id="clusterUpgradeReview" data-need="admin"'})));
    clusterUpgradeChanged();
  } catch (error) {
    if (loading && $("#clusterUpgradeLoading") === loading) loading.textContent = error.message;
  }
};

function clusterUpgradeFields(choices) {
  const field = (key, values) => `<label><span>${esc(combinationLabel(key))}</span>
    <select data-upgrade-part="${esc(key)}" onchange="clusterUpgradeChanged(true)">
    ${values.map((value, i) => `<option value="${i}">${esc(value)}</option>`).join("")}</select></label>`;
  const fields = [];
  if (choices.kernels.length) fields.push(field("kernel", [
    choices.current ? `Keep ${choices.current[0]}` : "Choose a shared kernel", ...choices.kernels.map(pair => pair[0])]));
  for (const [part, versions] of Object.entries(choices.versions)) {
    if (versions.length) fields.push(field(part, [`Keep ${choices.installed[part]}`, ...versions]));
  }
  return fields.length ? `<div class="cluster-upgrade-fields">${fields.join("")}</div>` : "";
}

window.clusterUpgradeChanged = (editing = false) => {
  const choices = clusterUpgradeOptions;
  const mode = $('input[name="clusterUpgrade"]:checked').value;
  if (!editing) $("#clusterUpgradeFields").innerHTML = mode === "select" ? clusterUpgradeFields(choices) : "";
  const selected = mode === "select" ? {kernel:choices.current,parts:{...choices.installed},tested_id:""} : choices[mode];
  if (mode === "select") {
    for (const el of $$("#clusterUpgradeFields select")) {
      const key = el.dataset.upgradePart, i = Number(el.value) - 1;
      if (i < 0) continue;
      if (key === "kernel") selected.kernel = choices.kernels[i];
      else selected.parts[key] = choices.versions[key][i];
    }
  }
  const changes = Object.entries(selected.parts).filter(([key,v]) => choices.installed[key] !== v)
    .map(([key,v]) => [combinationLabel(key), `${esc(choices.installed[key])} → <b>${esc(v)}</b>`]);
  if (selected.kernel && selected.kernel[0] !== choices.current?.[0]) {
    const before = [...new Set(Object.values(choices.hosts).map(p => p[0]))].join(", ");
    changes.unshift(["Host kernel", `${esc(before)} → <b>${esc(selected.kernel[0])}</b>`]);
  }
  const message = !selected.kernel ? (choices.kernels.length ? "Choose a shared kernel before updating the platform."
    : "No common kernel package is available. Refresh Host updates and check again.")
    : !changes.length ? "No version changes selected." : "";
  $("#clusterUpgradeSummary").innerHTML = message ? UI.lead(message)
    : mode === "select" ? "" : UI.facts(changes, {rows:true,icons:false});
  $("#clusterUpgradeReview").disabled = !!message;
  clusterSelection = message ? null : selected;
};

window.reviewClusterUpgrade = () => clusterSelection && reviewCombinationMove("", clusterSelection);

function replicaCleanupRows(rows) {
  return rows.map((r,i) => {
    const name = r.claim || "Unknown volume";
    const detail = UI.more("Record details", esc(r.name), false, "cleanup-" + i);
    return r.why ? `<section class="combo-copy-block"><strong>${esc(name)}</strong>
      <p>${esc(r.why)}</p>${detail}</section>` :
      `<section class="combo-copy-block">${UI.ack("copyReview" + i, name,
        {onchange:"updateReplicaCleanupCount()"})}<p>${esc(r.copies)} healthy copies on separate hosts will remain.</p>${detail}</section>`;
  }).join("");
}

let replicaCleanupReview;
window.updateReplicaCleanupCount = () => {
  const button = $("#cleanupSubmit");
  if (!button || !replicaCleanupReview) return;
  const count = replicaCleanupReview.rows.filter((r,i) => !r.why && $("#copyReview" + i)?.checked).length;
  button.textContent = count ? `Delete ${count} ${count === 1 ? "directory" : "directories"}` : "Delete selected";
  button.disabled = !count || !$("#cleanupConfirm")?.checked;
};

const replicaCleanupRequest = body => api("/api/longhorn/replica-cleanup", {
  method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)
});

window.reviewReplicaCleanup = async (node, targetId) => {
  const back = targetId ? `reviewCombinationMove(${jsArg(targetId)})` : "reviewClusterUpgrade()";
  replicaCleanupReview = null;
  modal("Review storage cleanup", '<p id="cleanupLoading">Checking every copy…</p>');
  const loading = $("#cleanupLoading");
  try {
    const {rows} = await replicaCleanupRequest({node});
    if (!loading || $("#cleanupLoading") !== loading || !modalIsOpen()) return;
    const eligible = rows.some(r => !r.why);
    replicaCleanupReview = {node,rows,back};
    modal("Review storage cleanup", `<div class="combo-review">
      ${UI.lead(esc(node) + " · " + (eligible ? "Select unused directories to delete. Each selection removes one old copy."
        : rows.length ? "Keep these directories until their copies can be verified." : "No leftover replica data found."))}
      ${replicaCleanupRows(rows)}
      ${eligible ? UI.ack("cleanupConfirm","Permanently delete the selected copies.",{onchange:"updateReplicaCleanupCount()"}) : ""}
      </div>` + UI.actions(UI.button("Back to review",back) + (eligible ?
        UI.button("Delete selected","submitReplicaCleanup()", {kind:"danger",attrs:'id="cleanupSubmit" disabled data-need="admin"'}) : "")));
  } catch (e) {
    if (loading && $("#cleanupLoading") === loading && modalIsOpen())
      modal("Cleanup unavailable", UI.lead(esc(e.message)) + UI.actions(UI.button("Back to review",back)));
  }
};

window.submitReplicaCleanup = async () => {
  const button = $("#cleanupSubmit");
  if (!replicaCleanupReview || !button || button.disabled || !$("#cleanupConfirm")?.checked) return;
  const {node,rows,back} = replicaCleanupReview;
  const records = rows.filter((r,i) => !r.why && $("#copyReview" + i)?.checked)
    .map(({name,uid,resourceVersion,token}) => ({name,uid,resourceVersion,token}));
  if (!records.length) return;
  button.disabled = true;
  replicaCleanupReview = null;
  let title, message;
  try {
    const result = await replicaCleanupRequest({node,records,confirm:true});
    title = "Cleanup requested";
    message = `Longhorn is removing ${result.requested} selected ${result.requested === 1 ? "directory" : "directories"}. Check again when cleanup finishes.`;
  } catch (e) {
    title = "Review cleanup again";
    message = `${e.message} Some deletions may already have started. Check the current list before retrying.`;
  }
  if ($("#cleanupSubmit") === button && modalIsOpen())
    modal(title, UI.lead(esc(message)) + UI.actions(UI.button("Check again", back, {kind:"pri"})));
};

function combinationBlockedSteps(steps) {
  return steps.map((s,i) => `<div class="combo-planned-step"><b>${i+1}. ${esc(s.part === "kernel" ? "Restart " + s.node : combinationLabel(s.part))}</b>
    <span>${esc(s.from)} → ${esc(s.to)}</span></div>`).join("");
}

function combinationRestartIssues(blocked, targetId = "", plan = {}) {
  const rows = [], later = [];
  const remaining = {...plan.remaining};
  const outage = (disk, host) => later.push(`<p><b>${esc(disk.claim)} · ${esc(host)}</b><br>${
    disk.workload ? "Backup storage will pause during the restart." : "Leave this disk offline during the restart."}
    Once the checks pass, approve temporary downtime to continue.</p>`);
  for (const [host,disks] of Object.entries(plan.downtime || {}))
    for (const disk of Object.values(disks)) outage(disk,host);
  let protectedDisks = false;
  for (const b of blocked) {
    for (const check of b.checks?.length ? b.checks : [{text:b.reason}]) {
      const disk = check.storage;
      if (check.downtime && disk) {
        outage(check.downtime.workload ? check.downtime : disk,b.node);
      } else if (check.kind === "drain-replica-data") {
        rows.push(`<section class="combo-copy-block"><strong>${esc(b.node)} · Leftover replica data</strong>
          <p>${esc(check.text)} Homestead checks that healthy copies will remain before allowing deletion.</p>
          ${UI.button("Review cleanup",`reviewReplicaCleanup(${jsArg(b.node)},${jsArg(targetId)})`,{kind:"sm",attrs:'data-need="admin"'})}</section>`);
      } else if (b.kind === "disk-space") {
        rows.push(`<section class="combo-copy-block"><strong>Disk space</strong>
          <p>${esc(b.reason)}</p>${UI.button("Open Volumes","go('storage')",{kind:"sm"})}</section>`);
      } else if (disk?.copies_wanted === 1 && disk.rebuilding_pct == null) {
        protectedDisks = true;
        const [ns, volume, extra] = disk.claim.split("/");
        const idle = disk.detached && disk.state === "detached";
        const action = ns && volume && extra == null
          ? UI.button("Review copies", `go('storage',{params:{panel:'edit',ns:${jsArg(ns)},volume:${jsArg(volume)}}})`, {kind:"sm"})
          : UI.button("Open Volumes", "go('storage')", {kind:"sm"});
        const impact = idle ? "This disk is detached. No running app needs to stop."
          : disk.state === "attached" ? "Restarting this host would interrupt access to the volume."
          : "Homestead could not confirm that this volume is offline.";
        const next = idle ? "Set Copies to 2, then start the VM or app that uses the disk so Longhorn can build the second copy."
          : "Set Copies to 2 and wait for the second copy to finish.";
        rows.push(`<section class="combo-copy-block"><div><strong>${esc(disk.claim)}</strong>
          <span class="dim small">${esc(b.node)} · ${idle ? "Detached" : disk.state === "attached" ? "In use" : "Check volume"}</span></div>
          <p>${impact} ${esc(check.downtime_error || "")} ${next}</p>${action}</section>`);
      } else if (check.kind === "one-copy-left") {
        if (check.remaining) remaining[b.node] = check.remaining;
        else later.push(`<p>${esc(check.text)}</p>`);
      } else {
        const names = check.names?.length ? `<div>${check.names.map(esc).join(", ")}</div>` : "";
        rows.push(UI.callout("warn", esc(b.node), esc(check.text || b.reason) + names
          + (check.clears ? `<div>${esc(check.clears)}</div>` : "")));
      }
    }
  }
  const intro = protectedDisks
    ? UI.callout("warn", "Upgrade paused before any changes", "Longhorn prevents a restart when the host has the only copy of a volume, even if the disk is detached. Accepting downtime alone cannot override this rule.")
      + UI.lead("An extra copy uses storage on another host. Review each volume, then return here and check again.")
    : UI.lead(`Upgrade paused · ${rows.length} ${rows.length === 1 ? "issue" : "issues"} to resolve. No updates have started.`);
  const count = new Set(Object.values(remaining).flatMap(v => Object.keys(v))).size;
  if (count) later.push(`<p>${Number(count)} ${count === 1 ? "volume will" : "volumes will"} temporarily have one healthy copy during a restart. A second failure could cause data loss.</p>`);
  return intro + rows.join("") + (later.length ? UI.more("Approval needed later",later.join("")) : "");
}

function combinationDowntimeReview(downtime) {
  const rows = Object.entries(downtime || {}).flatMap(([node, disks]) => Object.values(disks).map(disk =>
    `<div class="combo-outage-row"><div><b>${esc(disk.claim)}</b> · ${esc(node)}</div>
    <span class="dim">${disk.workload ? "Backup storage pauses. Backups and transfers wait until the host returns."
      : "Disk already detached. Leave it unused until the host returns."}</span></div>`));
  if (!rows.length) return "";
  return `<section class="combo-copy-block">
    <strong>Temporary downtime · ${rows.length} ${rows.length === 1 ? "volume" : "volumes"}</strong>
    ${rows.join("")}
    <p>Each disk has one copy. If its host fails to return, the data may be lost.</p>
    <p>While preparing each affected host, Homestead temporarily allows stopped copies across the cluster. It restores Longhorn’s original rule before restarting the host. Avoid other maintenance during this time.</p>
    ${UI.ack("comboDowntime", "Allow this downtime and temporary rule change for this upgrade only.", {onchange:"moveConsentChanged()"})}
    </section>`;
}

function moveStorageReview(prep) {
  if (!prep) return "";
  if (prep.unavailable) return UI.callout("warn", "Could not check how much data needs copying",
    'Close and review again, or skip this optional check. Storage may take longer to recover after each restart.'
    + '<select id="comboPreparation" aria-label="Storage preparation" onchange="moveConsentChanged()"><option value="">Choose an option</option><option value="skip">Skip preparation</option></select>');
  const rows = prep.volumes;
  if (!rows.length) return UI.lead("No extra storage checks are available for these restarts. Homestead will still wait for storage to recover.");
  const checks = rows.filter(v => v.check), snapshots = rows.filter(v => v.snapshot);
  const option = (value, text) => `<option value="${value}">${text}</option>`;
  const details = (list, take) => {
    const bytes = v => v.unchecked + (take && v.snapshot ? v.head : 0);
    const size = n => n >= 2**30 ? (n / 2**30).toFixed(1) + " GiB" : Math.ceil(n / 2**20) + " MiB";
    const amount = size(list.reduce((total, v) => total + bytes(v), 0));
    const count = snapshots.length;
    return `<div data-prep-mode="${take ? "snapshot" : "check"}"${take && checks.length ? " hidden" : ""}>
      ${UI.more(`${list.length} ${list.length === 1 ? "volume" : "volumes"} · about ${amount} to read per copy`,
        UI.facts(list.map(v => [[v.namespace,v.claim].filter(Boolean).join("/"),
          "Read " + size(bytes(v)) + " per copy" + (take && v.snapshot ? " including " + size(v.head) + " of recent changes" : "")]), {rows:true})
          + (prep.excluded ? UI.lead(`${prep.excluded} other volumes need no preparation or are ineligible.`) : ""))}
      ${take ? '<p>New snapshots start small. As apps overwrite files, each copy keeps the old blocks and uses more space.</p>'
        + UI.more("How to remove snapshots", UI.lead("After the final health checks pass, open Jobs → completed upgrade → Review snapshot cleanup. Approve each removal separately. Longhorn may take time to free space."))
        + UI.ack("comboSnapshotConsent", `Create and keep ${count} one-time ${count === 1 ? "snapshot until I remove it" : "snapshots until I remove them"}.`, {onchange:"moveConsentChanged()"})
        : '<p>Later changes still need to sync. No cleanup is needed.</p>'}
      </div>`;
  };
  return `<section class="combo-copy-block combo-prep">
    <label for="comboPreparation"><strong>Reduce copying after restarts?</strong> ${UI.chip("Optional","neutral")}</label>
    <p>Apps can change files during a restart. Checking now helps the returning host skip copying unchanged data.</p>
    <select id="comboPreparation" onchange="movePreparationChanged(this)">
      ${checks.length ? option("check","Check up to the last snapshot") : ""}
      ${snapshots.length ? option("snapshot","Include recent changes") : ""}
      ${option("skip", "Skip this check")}</select>
    <p data-prep-mode="prepare">A snapshot captures data at one moment so copies can be compared while apps run.</p>
    ${checks.length ? details(checks,false) : ""}${snapshots.length ? details(rows,true) : ""}
    <p data-prep-mode="prepare"><strong>Checks can slow apps for hours.</strong> The upgrade starts automatically after checks pass.</p>
    <p data-prep-mode="skip" hidden>Storage may take longer to recover. Homestead still waits for healthy copies before restarting the next host.</p>
  </section>`;
}

window.movePreparationChanged = select => {
  select.closest(".combo-prep").querySelectorAll("[data-prep-mode]").forEach(el => {
    el.hidden = el.dataset.prepMode === "prepare" ? select.value === "skip" : el.dataset.prepMode !== select.value;
  });
  const consent = $("#comboSnapshotConsent");
  if (consent) consent.checked = false;
  moveConsentChanged();
};

window.reviewCombinationMove = async (targetId, custom = null) => {
  modal("Review update", '<p id="comboMoveLoading">Checking the plan and cluster health…</p>');
  const loading = $("#comboMoveLoading");
  try {
    const plan = await combinationMoveRequest("preview", custom ? {custom} : {target_id:targetId});
    if (!loading || $("#comboMoveLoading") !== loading || !modalIsOpen()) return;
    const restarts = plan.steps.filter(step => step.part === "kernel");
    const rolling = restarts.length > 0;
    if (plan.blocked?.length) {
      modal(custom ? "Before upgrading the cluster" : "Before moving to a tested set", `<div class="combo-review">
        ${combinationRestartIssues(plan.blocked, targetId, plan)}
        ${UI.more(`Planned updates (${plan.steps.length})`, combinationBlockedSteps(plan.steps))}</div>`
        + UI.actions(UI.cancel("Close") + UI.button("Check again", custom ? "reviewClusterUpgrade()" : `reviewCombinationMove(${jsArg(targetId)})`, {kind:"pri"})));
      return;
    }
    const untestedDestination = !!plan.target_pin?.untested;
    const untested = plan.steps.filter(step => !step.combination).length;
    const hasUntested = untested > 0 && !untestedDestination;
    const conditional = !!plan.disks?.length;
    const gib = n => (n / 2 ** 30).toFixed(1) + " GiB";
    const shared = !!plan.target_pin?.tested_topology;
    const validated = !!plan.target_pin?.rolling_run || shared;
    const diskReview = conditional ? (shared ? UI.lead("Homestead tested these versions on three hosts. Restarting the only host interrupts its services.") : "")
      + localDiskStatus({state:"ready",count:plan.disks.length})
      + UI.more("Disk space on this cluster", UI.facts(plan.disks.map(d => [d.name, esc(gib(d.free) + " free · " + gib(d.minimum) + " required")]), {rows:true})
        + UI.lead("Each disk needs at least 10 GiB or 5% of its size above its reserve, whichever is greater. Homestead rechecks before each step."))
      + storageEvidence(plan.target_pin) : "";
    const diskConsent = conditional ? UI.ack("comboDiskConsent", "Accept the risk of volumes staying offline if disk space runs low.", {onchange:"moveConsentChanged()"}) : "";
    const consent = hasUntested ? UI.ack("comboMoveConsent",
      `Allow ${untested === 1 ? "this untested step" : "these untested steps"} for this move only.`,
      {onchange:"moveConsentChanged()"}) : "";
    const restartConsent = rolling ? UI.ack("comboRestarts", "Install the listed kernels and restart these hosts one at a time.", {onchange:"moveConsentChanged()"}) : "";
    const copies = Object.entries(plan.remaining || {});
    const affected = new Set(copies.flatMap(([, volumes]) => Object.keys(volumes))).size;
    const copyReview = affected ? UI.more(`Volumes with one copy during restarts (${affected})`,
      UI.facts(copies.map(([node, volumes]) => [node, esc(Object.values(volumes).sort().join(", "))]), {rows:true}))
      + UI.lead("A second failure during a restart could cause data loss.")
      + UI.ack("comboOneCopy", "Allow one healthy copy on another host during each restart.", {onchange:"moveConsentChanged()"}) : "";
    // Apps marked to stop while their host restarts (homestead_host_restart): the server's own words per host.
    const stopping = Object.entries(plan.will_stop || {});
    const stopReview = stopping.length ? UI.facts(stopping.map(([node, s]) => [node, esc(s.text)]), {rows:true}) : "";
    const destinationConsent = untestedDestination ? UI.ack("comboDestination",
      "Accept the untested steps and final combination for this upgrade.", {onchange:"moveConsentChanged()"}) : "";
    const downtime = combinationDowntimeReview(plan.downtime);
    const preparation = !!(plan.storage_prep?.unavailable || plan.storage_prep?.volumes.length);
    const button = UI.button(custom || preparation ? "Start upgrade" : "Start this move", `startCombinationMove(this,${jsArg(plan.id)},${jsArg(plan.checksum)},${hasUntested},${conditional},${rolling},${!!affected},${untestedDestination},${!!downtime},${preparation})`,
      {kind:"pri",attrs:`id="comboMoveStart" data-need="admin"${hasUntested || untestedDestination || conditional || rolling ? " disabled" : ""}`});
    const expires = plan.expires ? `<span>${icon("clock")}Review expires at ${esc(fmtClock(plan.expires * 1000))}</span>` : "";
    const notice = untestedDestination ? UI.callout("warn", "Untested destination",
      "Homestead has not tested these final versions together. Services could stop working.", {className:"combo-notice"})
      : hasUntested ? UI.callout("warn", `${untested} untested ${untested === 1 ? "step" : "steps"}`,
      "An untested step could interrupt services.", {className:"combo-notice"}) : "";
    const evidence = conditional ? "" : platformRunLink(plan.target_pin?.install_run, "View final test");
    const first = plan.first_host;
    const hours = first?.wait / 3600;
    const pause = first ? `Homestead checks ${esc(first.name)}${hours ? ` for ${hours} ${hours === 1 ? "hour" : "hours"}` : ""} before updating the next host.` : "";
    const intro = rolling ? UI.lead((untestedDestination ? "" : "The final versions passed testing. ")
      + "Hosts will temporarily run different kernels. " + pause) + (first?.fallback ? UI.lead(esc(first.fallback)) : "") : "";
    modal(custom ? "Review cluster upgrade" : rolling ? "Move to a tested set" : validated ? "Review validated update" : conditional ? "Review conditional update" : "Review move to a tested set", `<div class="combo-review">${intro}${diskReview}${notice}
      ${moveStorageReview(plan.storage_prep)}
      <div class="combo-line"><strong>Update order · ${plan.steps.length} ${plan.steps.length === 1 ? "step" : "steps"}</strong>${evidence}</div>
      ${combinationPlanSteps(plan.steps, conditional, validated)}
      <div class="combo-safety">${icon("shield")}<div>Homestead checks hosts, apps, VMs and storage after each update.
        If a check fails, the move pauses. Completed updates stay in place.</div></div>
      <p class="dim small">Other operating system packages, including security fixes, are separate. Review them in Settings → Updates → Host updates.</p>
      ${downtime}${copyReview}${stopReview}${restartConsent}${diskConsent}${consent}${destinationConsent}
      <div class="combo-line combo-hint"><span>${plan.strategy === "latest" ? "Latest stable stays on." : custom ? "Custom stays on." : "Validated only stays on."}</span>${expires}</div>
      <div id="comboMoveResult" role="status"></div></div>`
      + UI.actions(UI.cancel("Close") + button));
  } catch (error) {
    if (loading && $("#comboMoveLoading") === loading) loading.textContent = error.message;
  }
};

window.startCombinationMove = async (button, id, checksum, hasUntested, conditional = false, rolling = false, oneCopy = false, untestedDestination = false, downtime = false, preparation = false) => {
  const result = $("#comboMoveResult");
  const selector = preparation && $("#comboPreparation");
  const mode = selector?.value;
  const snapshots = mode === "snapshot" && $("#comboSnapshotConsent");
  if (preparation && (!mode || (mode === "snapshot" && !snapshots?.checked))) {
    if (result) result.textContent = "Confirm the new snapshots or choose another storage option.";
    return;
  }
  const consent = hasUntested && $("#comboMoveConsent");
  const disk = conditional && $("#comboDiskConsent");
  const restarts = rolling && $("#comboRestarts");
  const copies = oneCopy && $("#comboOneCopy");
  const destination = untestedDestination && $("#comboDestination");
  const outage = downtime && $("#comboDowntime");
  if (downtime && !outage?.checked) {
    if (result) result.textContent = "Confirm the listed downtime and temporary Longhorn rule change.";
    return;
  }
  if (untestedDestination && !destination?.checked) {
    if (result) result.textContent = "Confirm the untested destination before starting.";
    return;
  }
  if (oneCopy && !copies?.checked) {
    if (result) result.textContent = "Confirm the temporary storage risk before starting.";
    return;
  }
  if (rolling && !restarts?.checked) {
    if (result) result.textContent = "Confirm the host restarts before starting.";
    return;
  }
  if (conditional && !disk?.checked) {
    if (result) result.textContent = "Confirm the low-space restart risk before starting.";
    return;
  }
  if (hasUntested && !consent?.checked) {
    if (result) result.textContent = "Confirm the untested steps before starting.";
    return;
  }
  if (button.disabled) return;
  button.disabled = true;
  if (selector) selector.disabled = true;
  if (snapshots) snapshots.disabled = true;
  if (consent) consent.disabled = true;
  try {
    if (disk) disk.disabled = true;
    if (restarts) restarts.disabled = true;
    if (copies) copies.disabled = true;
    if (destination) destination.disabled = true;
    if (outage) outage.disabled = true;
    const started = await combinationMoveRequest("start", {id,checksum,confirm:true,accept_untested:hasUntested || untestedDestination,
      ...(mode ? {preparation:mode} : {}), ...(snapshots ? {create_snapshot:true} : {}),
      ...(conditional ? {accept_disk_risk:true} : {}), ...(rolling ? {accept_restarts:true} : {}),
      ...(oneCopy ? {accept_one_remaining:true} : {}), ...(untestedDestination ? {accept_destination:true} : {}),
      ...(downtime ? {accept_downtime:true} : {})});
    if (result && $("#comboMoveResult") === result) {
      closeModal();
      if (started.operation && window.openJob) openJob(started.operation);
    }
    toast(started.message || "Move started. Follow each step in Jobs.", started.phase === "paused" ? "warn" : "ok");
    clusterComponentsPaint();
  } catch (error) {
    if (result) result.textContent = error.message;
    if (selector) selector.disabled = false;
    if (snapshots) snapshots.disabled = false;
    if (consent) consent.disabled = false;
    if (disk) disk.disabled = false;
    if (restarts) restarts.disabled = false;
    if (copies) copies.disabled = false;
    if (destination) destination.disabled = false;
    if (outage) outage.disabled = false;
    button.disabled = false;
  }
};

window.reviewCombinationStep = async (id, sourceId, targetId) => {
  modal("Review first update", '<p id="comboStepLoading">Checking the cluster…</p>');
  const loading = $("#comboStepLoading");
  try {
    const latest = await api("/api/cluster/components?force=1");
    if (!loading || $("#comboStepLoading") !== loading || !modalIsOpen()) return;
    const offer = latest.components?.find(c => c.id === id)?.tested_upgrade;
    if (!offer || offer.source_id !== sourceId || offer.combination !== targetId)
      throw Error("The cluster or its test results changed. Review the move again.");
    STATE.data.components = latest;
    return componentUpgrade(id);
  } catch (error) {
    if (loading && $("#comboStepLoading") === loading) loading.textContent = error.message;
  }
};

window.browseTestedCombinations = (id, all = false) => {
  const validated = STATE.data.validated;
  modal("Tested combinations", combinationCatalogue(validated?.combinations || [], id || STATE.data.components?.installed_combination?.id, all)
    + platformTestResults(validated?.platform_results) + UI.actions(UI.cancel("Close")));
};

function rollingKernelReview(sourceId, targetId, run) {
  const catalogue = STATE.data.validated?.combinations || [];
  const from = catalogue.find(r => r.id === sourceId), to = catalogue.find(r => r.id === targetId);
  const edge = to?.kernel_upgrades_from?.find(e => e.id === sourceId && e.run && e.run === run);
  if (!from || !edge) return "";
  const baseline = edge.from_version ? {...from, kernel_package_version:edge.from_version} : from;
  return UI.section("Kernel test", `<div class="combo-proof">
      <div class="combo-delta"><span>${esc(baseline.kernel_package_version || from.host.kernel)}</span> → <strong>${esc(edge.to_version || to.kernel_package_version || to.host.kernel)}</strong></div>
      <div>Homestead tested this update one host at a time. Changes to versions or required settings need a new review.</div>
      <div class="combo-line">${platformRunLink(run, "View rolling kernel upgrade test")}${platformRunLink(to.install_run, "View install and app tests")}</div>
      ${UI.more("Compare all versions", combinationVersions(baseline, to))}</div>`, UI.chip("Rolling upgrade tested", "ok"));
}

function platformCombinationReview(offer, installed) {
  const target = STATE.data.validated?.combinations?.find(row => row.id === offer.combination);
  if (!installed || !target || !offer.install_run || target.install_run !== offer.install_run) return "";
  if (offer.storage_review) {
    if (!target.rolling_run || offer.rolling_run !== target.rolling_run) return "";
    return UI.section("Storage during restarts", UI.callout("warn", "Keep free space on every disk",
      `In a low-space test, some files were unavailable until space was restored. Both test files were verified ${esc(target.recovery_seconds)} seconds later.`)
      + UI.lead(`All ${esc(offer.disk_count)} disks have enough free space now. Homestead checks them again before starting.`)
      + UI.more("What was tested", UI.lead("The new versions ran together through rolling restarts. This Longhorn upgrade itself was not tested.")
        + platformRunLink(target.install_run, "Storage recovery") + " · " + platformRunLink(target.rolling_run, "Rolling restarts")
        + combinationVersions(installed, target)));
  }
  if (offer.run && !target.upgrades_from.some(e => e.id === offer.upgrade_source && e.run === offer.run)) return "";
  const route = offer.run ? platformRunLink(offer.run, "Upgrade tested")
    : "No passing upgrade test covers the move from the installed versions.";
  return UI.section("After this update", `<div class="combo-proof">
      <div>This set passed a fresh install and tests of VMs, networking and storage.</div>
      <div>${route}</div>${platformRunLink(target.install_run, "View install and app tests")}
      ${UI.more("Compare all versions", combinationVersions(installed, target))}</div>`, UI.chip("Tested together", "ok"));
}

// New moves, kernel updates and tested installs wait for a version list Homestead
// confirmed in the last 30 days. An admin can allow them for 30 days more, unless
// the list names nothing to start. With Custom versions, updates do not wait: only
// a new VM cluster on a tested set does, so it is said without a warning.
function validatedConfirmationNote(r) {
  const c = r.confirmation;
  if (!c || c.ok) return "";
  const allowed = c.allowed, day = stamp => new Date(stamp * 1000).toISOString().slice(0, 10);
  const why = esc(c.reason) + (allowed ? ` Allowed by ${esc(allowed.by || "an admin")} until ${esc(day(allowed.until))}.` : "");
  const tick = c.can_allow === false ? "" : UI.ack("validatedGoOn", "Allow new updates with this list for 30 days",
    {onchange: `validatedGoOn(this.checked, ${jsArg(c.confirmed)})`, attrs: `${allowed ? "checked " : ""}data-need="admin"`});
  if (r.settings?.platform === "custom") return UI.more(allowed ? "New tested VM clusters are allowed with an unconfirmed version list"
    : "New tested VM clusters wait for a confirmed version list", UI.lead(why) + tick);
  return UI.callout("warn", allowed ? "New updates are allowed with an unconfirmed version list" : "New updates wait for a confirmed version list", why) + tick;
}

async function validatedVersionsPaint() {
  const host = $("#validatedVersionsCard");
  if (!host) return;
  let r;
  try { r = await api("/api/updates/validated"); }
  catch (e) { host.innerHTML = `${UI.moduleHeader("Kernel &amp; platform updates", "", "")}${UI.callout("bad", "Homestead could not read its list of tested versions.", esc(e.message))}`; return; }
  if ($("#validatedVersionsCard") !== host) return;
  STATE.data.validated = r;
  window.automaticUpdatesSummary?.();
  const custom = r.settings.platform === "custom" && r.settings.host === "any";
  const latest = custom && r.strategy === "latest";
  const choose = (value, active, label) => UI.button(label, `chooseVersionPolicy(${jsArg(value)})`,
    {kind:active ? "pri" : "", attrs:`aria-pressed="${active}" data-need="admin"`, disabled:active});
  const from = r.source === "downloaded" ? "downloaded" : "built into this release";
  // The tested sets come from a signed list, so not always from the version list.
  const sets = r.combinations_generated && r.combinations_generated !== r.generated
    ? `<br>Tested combinations · ${esc(r.combinations_generated.slice(0, 10))} · downloaded` : "";
  host.innerHTML = `<div class="combo-policy">
      <div class="combo-line"><strong>Cluster upgrade strategy</strong><div class="combo-switch" role="group" aria-label="Cluster upgrade strategy">${choose("validated", !custom, "Validated only")}${choose("latest", latest, "Latest stable")}${choose("custom", custom && !latest, "Custom")}</div></div>
      <div class="combo-safety">${icon(custom ? "info" : "shield")}<div>${latest ? "Show one upgrade to the latest stable versions. They may not have been tested together." : custom ? "Choose individual versions or plan a cluster upgrade. Untested combinations are allowed." : "Only offer kernel and platform versions tested together."}
        ${!custom || latest ? "Cluster upgrades are checked every 12 hours." : ""}
        Host security updates are checked separately every 6 hours and appear in the bell.</div></div>
    </div>
    ${UI.more("Tested versions", `<div class="combo-line combo-catalogue">${UI.button("Browse tested combinations", "browseTestedCombinations()")}
      <span class="combo-hint">Version list · ${esc(r.generated.slice(0, 10))} · ${from}${sets}</span></div>
      <p class="combo-hint">Kernel updates also require a test that restarts one host at a time.</p>`)}
    ${validatedConfirmationNote(r) || (r.stale || r.error ? UI.lead("The latest version list may be unavailable. Using the list from " + esc(r.generated.slice(0, 10)) + ".") : "")}`;
  // The policy, host inventory and platform report can arrive in any order.
  const components = $("#settingsComponents");
  if (components && STATE.data.components && !components.querySelector(".spin2")) components.outerHTML = componentsCard(STATE.data.components, true);
  checkStableUpgrade();
  if (window.applyRole) applyRole();
}
window.validatedVersionsPaint = validatedVersionsPaint;

window.chooseVersionPolicy = policy => {
  if (policy === "validated") return validatedVersionsSave(policy);
  const latest = policy === "latest";
  modal(latest ? "Use latest stable versions?" : "Allow custom versions?", UI.callout("warn", "This changes future updates too",
    "An untested combination can interrupt apps, VMs or storage.", {className:"combo-notice"})
    + UI.section("Platform updates", '<div class="combo-impact">Updates can proceed without a matching test. Homestead still blocks releases with known issues.</div>')
    + UI.section("Kernel updates", '<div class="combo-impact">Each host’s package manager chooses its kernels, including for automatic updates.</div>')
    + UI.actions(UI.cancel(STATE.data.validated?.settings?.platform === "custom" ? "Cancel" : "Keep validated only")
      + UI.button(latest ? "Use latest stable" : "Allow custom versions", latest ? "validatedVersionsSave('latest')" : "validatedVersionsSave('custom')", {kind:"pri", attrs:'data-need="admin"'})));
};
window.validatedGoOn = async (on, confirmed) => {
  try {
    STATE.data.validated = await api("/api/updates/validated/settings", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({go_on: on, confirmed}) });
    toast(on ? "New updates allowed with this list" : "New updates wait for a confirmed list", "ok");
    clusterComponentsPaint(true);
  } catch (e) { toast(e.message, "bad"); }
  validatedVersionsPaint();
};
window.validatedVersionsSave = async policy => {
  try {
    const saved = await api("/api/updates/validated/settings", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({policy}) });
    STATE.data.validated = saved;
    if (typeof HOST_OS !== "undefined") HOST_OS.cache = {};
    if (policy !== "validated") closeModal();
    toast("Update policy saved", "ok");
    clusterComponentsPaint(true);
    window.osUpdatesCardPaint?.();
  } catch (e) { toast(e.message, "bad"); }
  validatedVersionsPaint();
};

// The signed list describes possible destinations. Only the live planner can
// offer one here, including the checks for intermediate steps and disk space.
function hostDifferenceDetails(differences) {
  const labels = {kernel:"Kernel", kernel_package_version:"Kernel package", os:"Operating system",
    release:"OS version", arch:"CPU architecture"};
  return Object.entries(differences).map(([field, values]) => {
    const groups = new Map();
    for (const name of Object.keys(values).sort()) {
      const value = values[name];
      if (!groups.has(value)) groups.set(value, []);
      groups.get(value).push(name);
    }
    return `<div class="combo-hosts">${[...groups].map(([value, names]) =>
      `<span><b>${esc(names.join(", "))}</b> ${esc(labels[field] || field)} ${esc(value || "Unknown")}</span>`).join("")}</div>`;
  }).join("");
}

// The alert and Settings reads can arrive in either order. Only a completed
// check for this very report can supersede an older bell offer.
function clusterCurrent(report, strategy) {
  if (!report?.checked || report !== STATE.data.components || report.strategy !== strategy) return;
  STATE.data.clusterCurrent = {report, strategy};
  window.paintBell?.();
}

function nextValidatedUpdate(installed, rows, kernels, move, report) {
  if (move || installed.restart_node) return combinationMoveStatus(installed, move);
  const route = installed.move;
  const guarded = installed.conditional?.[0];
  const target = STATE.data.validated.combinations?.find(r => r.id === route?.target_id);
  const offer = (title, detail, action, review = "Review update") =>
    `<div class="combo-next"><div><strong>${esc(title)}</strong>${detail ? `<div class="combo-hint">${detail}</div>` : ""}</div>
      ${action ? UI.button(review, action, {kind:"pri", attrs:'data-need="admin"'}) : ""}</div>`;
  if (installed.waiting_for) return offer("Update check paused", `Check again when ${esc(installed.waiting_for)} is back online.`);
  const running = STATE.data.operations?.find(op => op.kind === "platform-upgrade" && !["succeeded", "failed", "cancelled"].includes(op.status));
  if (running) return UI.callout("info", "Update in progress", esc(running.title),
    {actions:UI.button("View job", `openJob(${jsArg(running.id)})`, {size:"sm"})});
  const changes = row => Object.entries(row?.parts || {})
    .filter(([part, version]) => installed.spec?.parts?.[part] !== version)
    .map(([part, version]) => `${esc(combinationLabel(part))} ${esc(version)}`).join(" · ");
  if (route?.steps && route.target_id && ["direct","tested-steps","needs-tests"].includes(route.status)) {
    const direct = rows.find(c => c.next && c.tested_upgrade?.combination === route.target_id);
    const warning = route.untested ? `<div class="combo-impact">${route.untested} untested ${route.untested === 1 ? "step needs" : "steps need"} approval.</div>` : "";
    const review = route.steps > 1 ? `reviewCombinationMove(${jsArg(route.target_id)})`
      : direct ? `componentUpgrade(${jsArg(direct.id)})` : `showCombinationPath(${jsArg(route.target_id)})`;
    return offer("Tested update available", (changes(target) || `${esc(route.steps)} ${route.steps === 1 ? "update" : "updates"}`) + warning, review);
  }
  if (guarded?.disk_check?.state === "ready" && !guarded.reason) {
    const row = guarded.target;
    if (!row.rolling_run && !row.tested_topology) return conditionalOffer(installed);
    return offer("Tested update available", changes(row),
      `reviewCombinationMove(${jsArg(row.id)})`, "Review update and disk space");
  }
  const differences = installed.host_differences;
  const kernelVersions = differences?.kernel || differences?.kernel_package_version;
  if (differences && (!kernelVersions || Object.keys(differences).length > 1)) {
    return offer("Update check paused", "These host settings must match before Homestead can check platform updates."
      + hostDifferenceDetails(differences));
  }
  const kernel = kernels.find(({update:k}) => k.kernel && k.source_id && k.target_id && !k.reason);
  if (kernel) return offer("Tested kernel update available",
    `${esc(kernel.update.from)} → ${esc(kernel.update.kernel)} · ${esc(kernel.names.join(", "))}`,
    `osUpdatesReview(${JSON.stringify(kernel.names)})`, "Review kernel update");
  const component = rows.find(c => c.next && c.tested_upgrade?.combination);
  if (component?.id === "longhorn" && component.tested_upgrade.storage_review)
    return offer("Longhorn update available", `${esc(component.installed)} → ${esc(component.next)} · Review disk space and backup options before updating.`,
      "componentUpgrade('longhorn')", "Review Longhorn");
  if (component) return offer("Tested update available", `${esc(component.name)} ${esc(component.installed)} → ${esc(component.next)}`,
    `componentUpgrade(${jsArg(component.id)})`);
  if (route?.status === "separate-review") return combinationMoveStatus(installed);
  if (guarded?.disk_check && !installed.disk_check) return localDiskStatus(guarded.disk_check);
  const moveOffer = (destination, details) => {
    const versions = [`Kernel ${esc(destination.kernel)}`, ...Object.entries(destination.changes)
      .map(([key, value]) => `${esc(combinationLabel(key))} ${esc(value)}`)];
    return offer("Newer tested set", versions.join(" · ") + details +
      `<div class="combo-guidance">Review host restarts and untested steps before starting.</div>`,
      `reviewCombinationMove(${jsArg(destination.id)})`, "Move to tested set");
  };
  if (kernelVersions) {
    const details = hostDifferenceDetails(differences);
    const updates = STATE.data.kernelUpdates;
    const requirement = differences.kernel ? "Platform updates need the same kernel on every host."
      : "Platform updates need the same kernel package version on every host.";
    if (STATE.data.kernelUpdateError || rows.some(c => c.error)) return offer("Update check incomplete", "Try checking again." + details);
    if (!updates || updates.checking?.running) return offer("Checking for tested updates…", details);
    const noMatch = Object.entries(kernelVersions).every(([name, version]) => {
      const host = updates.hosts?.[name];
      return host?.kernel_update?.no_match && (differences.kernel ? host.kernel : host.kernel_package_version) === version;
    });
    if (!noMatch) return offer("Update check paused", requirement + details);
    if (installed.newer_set?.id) return moveOffer(installed.newer_set, details);
    clusterCurrent(report, "validated");
    return offer("No newer tested update", requirement + details +
      `<div class="combo-guidance">Keep the current versions. Choose <b>Review kernel update</b> when a tested update is available.</div>`);
  }
  if (!installed.spec && installed.reason && !installed.no_catalogue) return offer("Update check paused", esc(installed.reason));
  if (STATE.data.kernelUpdateError || rows.some(c => c.error)) return offer("Update check incomplete", "Try checking again.");
  if (!STATE.data.kernelUpdates || STATE.data.kernelUpdates.checking?.running) return offer("Checking for tested updates…");
  if (installed.disk_check && installed.disk_check.state !== "ready") return "";
  if (installed.spec && installed.newer_set?.id) return moveOffer(installed.newer_set, "");
  if (installed.spec && !installed.no_catalogue) clusterCurrent(report, "validated");
  return offer("No newer tested update");
}

// Keep the answer with its inventory. Repainting Jobs or host facts must
// not launch another set of package checks or revive a previous selection.
const stableOffers = new WeakMap();
function clusterStrategy(report) {
  const policy = STATE.data.validated;
  if (policy?.settings?.platform === "validated") return "validated";
  return policy?.strategy || report.strategy || policy?.settings?.platform;
}

async function checkStableUpgrade() {
  const report = STATE.data.components;
  if (!report || clusterStrategy(report) !== "latest" || !$("#stableUpgradeOffer")
      || !window.can?.("admin") || currentCombinationMove() || stableOffers.has(report)) return;
  stableOffers.set(report, {pending:true});
  try {
    const offer = await combinationMoveRequest("preview", {latest:true});
    stableOffers.set(report, offer);
  } catch (error) {
    stableOffers.set(report, {error:error.message});
  }
  if (STATE.data.components !== report || clusterStrategy(report) !== "latest" || currentCombinationMove()) return;
  const host = $("#stableUpgradeOffer");
  if (host) host.innerHTML = stableUpgradeStatus(report);
  window.applyRole?.();
}

function stableUpgradeStatus(report) {
  if (!window.can?.("admin")) return UI.lead("An administrator can check the latest stable versions.");
  const result = stableOffers.get(report);
  if (!result || result.pending) return UI.lead("Checking for a stable cluster upgrade…");
  if (result.error) return UI.callout("warn", "Upgrade check paused", esc(result.error));
  const {latest, installed, current} = result;
  if (!latest) {
    clusterCurrent(report, "latest");
    return UI.lead("No newer stable cluster upgrade available.");
  }
  const changes = Object.entries(latest.parts).filter(([k,v]) => installed[k] !== v)
    .map(([k,v]) => `${esc(combinationLabel(k))} ${esc(v)}`);
  if (latest.kernel[0] !== current?.[0]) changes.unshift("Kernel " + esc(latest.kernel[0]));
  return `<div class="combo-next"><div><strong>Stable cluster upgrade available</strong>
    <div class="combo-hint">${changes.join(" · ")}</div></div>
    ${UI.button("Review upgrade", "reviewStableUpgrade()", {kind:"pri",attrs:'data-need="admin"'})}</div>`;
}

window.reviewStableUpgrade = () => {
  const report = STATE.data.components;
  const latest = stableOffers.get(report)?.latest;
  if (latest && clusterStrategy(report) === "latest") {
    clusterSelection = latest;
    return reviewClusterUpgrade();
  }
};

function componentsCard(r, settings = false) {
  const rows = (r.components || []).filter(c => !(r.harvester && c.id === "cluster"));
  // A shared release service can fail for the entire platform. Report it
  // once, while keeping the details and the affected components together.
  const failures = new Map();
  for (const c of rows.filter(c => c.error)) {
    if (!failures.has(c.error)) failures.set(c.error, []);
    failures.get(c.error).push(c.name);
  }
  const failedChecks = failures.size ? UI.notices([...failures].map(([message, names]) => ["warn", {
    short: `Check again for ${names.join(", ")}. Newer versions may be missing.`, more:message
  }]), "Some versions could not be checked") : "";
  // Counted: what can be upgraded here. Parts that are behind but move with
  // Harvester, or were installed outside Homestead, say who upgrades them.
  const behind = rows.filter(c => c.next).length;
  const waiting = rows.filter(c => c.behind && !c.next && (c.versions_note || c.held?.length));
  const elsewhere = rows.filter(c => c.behind && !c.next && !waiting.includes(c));
  const incomplete = rows.some(c => c.error);
  const by = elsewhere.every(c => c.how === "harvester") ? "upgraded with Harvester"
    : elsewhere.every(c => c.how === "manual") ? "upgraded outside Homestead" : "upgraded elsewhere";
  const pill = behind ? clusterPill("attention", `${behind} update${behind === 1 ? "" : "s"}`)
    : waiting.length ? clusterPill("unknown", `${waiting.length} update${waiting.length === 1 ? "" : "s"} held`)
    : elsewhere.length ? clusterPill("unknown", `${elsewhere.length} newer, ${by}`)
    : incomplete ? clusterPill("unknown", "Check incomplete") : clusterPill("healthy", "up to date");
  const strategy = clusterStrategy(r);
  if (!settings && !r.harvester && (strategy === "latest" || strategy === "validated")) {
    return `<section class="card flat cluster-wide">${UI.moduleHeader("Platform versions", "",
      UI.button("Review updates", "settingsTab('updates');go('settings')"))}
      ${UI.facts(rows.map(c => [c.name, esc(c.installed || "Unknown")]), {icons:false})}</section>`;
  }
  if (settings && !r.harvester) {
    const installed = r.installed_combination || {};
    const move = currentCombinationMove();
    const spec = installed.spec || STATE.data.validated?.combinations?.find(entry => entry.id === installed.id);
    const updates = rows.filter(c => c.next || c.behind || c.error);
    const hostUpdates = STATE.data.kernelUpdates;
    const kernelRows = Object.entries(hostUpdates?.hosts || {}).filter(([, h]) => h.kernel_update?.kernel || h.kernel_update?.reason);
    const kernelGroups = new Map();
    for (const [name, {kernel_update:update}] of kernelRows) {
      const key = JSON.stringify([update.from, update.kernel, update.version, update.reason, update.pending_package, update.source_id, update.target_id]);
      if (!kernelGroups.has(key)) kernelGroups.set(key, {update, names:[]});
      kernelGroups.get(key).names.push(name);
    }
    if (strategy === "latest" || strategy === "validated" && r.installed_combination) {
      const latest = strategy === "latest";
      if (STATE.data.clusterCurrent?.report === r) delete STATE.data.clusterCurrent;
      const status = latest ? (move || installed.restart_node ? combinationMoveStatus(installed, move)
        : `<div id="stableUpgradeOffer">${stableUpgradeStatus(r)}</div>`)
        : nextValidatedUpdate(installed, rows, [...kernelGroups.values()], move, r);
      const disk = installed.disk_check && installed.disk_check.state !== "ready" ? localDiskStatus(installed.disk_check) : "";
      const versions = spec ? combinationVersions(spec, null, true)
        : UI.facts(rows.map(c => [c.name, esc(c.installed || "Unknown")]), {icons:false});
      const manage = rows.filter(c => c.can_manage || c.installed_validation?.status === "bad")
        .map(c => latest ? {...c, next:"",behind:false,newest:"",check:null} : c);
      const storage = rows.find(c => c.id === "longhorn" && !manage.includes(c));
      const storageLinks = storage ? `<div class="row combo-storage-links">
        ${UI.button("Longhorn V2 upgrade status", "lhV2Upgrade()", {size:"sm"})}
        ${storage.notes_url ? `<a class="btn sm" href="${safeHref(storage.notes_url)}" target="_blank" rel="noopener noreferrer">${icon("ext")}Longhorn release notes</a>` : ""}</div>` : "";
      const warnings = (r.pairs || []).filter(p => p.status !== "unchecked" && p.status !== "supported");
      return UI.settingsCard(UI.moduleHeader("Kernel &amp; platform updates", "",
        UI.button("Check now", "clusterComponentsPaint(true);osUpdatesCardPaint();validatedVersionsPaint()", {size:"sm"}))
        + `<div id="combinationMoveStatus" data-validated>${status}</div>` + disk + failedChecks
        + (latest && !move && storage?.next ? `<div class="combo-next"><div><strong>Separate storage upgrade</strong>
          <div class="combo-hint">Longhorn ${esc(storage.installed)} → ${esc(storage.next)}</div></div>
          ${UI.button("Review Longhorn", "componentUpgrade('longhorn')", {attrs:'data-need="admin"'})}</div>` : "")
        + UI.more("Installed versions", versions + manage.map(componentRow).join("") + componentPairsLine(warnings) + storageLinks),
        {tab:"updates", id:"settingsComponents"});
    }
    const kernels = [...kernelGroups.values()].map(({update, names}) => `<div class="release-row"><div><b>Host kernel</b>
      ${update.from && (update.kernel || update.pending_kernel) ? `<span class="mono">${esc(update.from)} → ${esc(update.kernel || update.pending_kernel)}</span>`
        : update.pending_package ? `<span class="mono">${esc(update.pending_package)}</span>` : ""}
      <div class="dim small">${esc(names.join(", "))} · ${update.reason ? `${esc(update.reason)} Other OS fixes can proceed.` : "Roll one host at a time."}</div></div>
      ${update.reason ? (update.pending_package ? UI.chip("Kernel held", "warn") : UI.chip("No tested upgrade available", "neutral"))
        : UI.button("Review kernel update", `osUpdatesReview(${JSON.stringify(names)})`, {attrs:'data-need="admin"'})}</div>`).join("");
    const details = rows.filter(c => !updates.includes(c));
    const status = installed.run ? UI.chip(installed.storage_warning ? "Validated" : "Tested together", "ok")
      : UI.chip(spec ? "No matching test" : "Check incomplete", "neutral");
    const updateRows = updates.map(c => c.versions_note && c.versions_note === installed.reason && !c.next
      ? componentRow({...c, versions_note: c.newest ? `${c.newest} held` : "Update held"}) : componentRow(c));
    return UI.settingsCard(UI.moduleHeader("Installed combination", "", status)
      + (!move && STATE.data.validated?.settings?.platform === "custom" ? `<div class="combo-next"><div><strong>Upgrade cluster</strong>
        <div class="combo-hint">Choose stable, tested or individual versions. Review each restart and update.</div></div>
        ${UI.button("Upgrade cluster", "openClusterUpgrade()", {kind:"pri",attrs:'data-need="admin"'})}</div>` : "")
      + (installed.storage_warning ? (installed.storage_warning.tested_topology ? UI.lead("These versions were tested on three hosts.") : "")
        + localDiskStatus(installed.disk_check) + storageEvidence(installed.storage_warning) : "")
      + `<div id="combinationMoveStatus">${combinationMoveStatus(installed, move)}${move ? "" : conditionalOffer(installed)}</div>`
      + combinationVersions(spec, null, true)
      + (installed.run && !installed.storage_warning ? platformRunLink(installed.run, "View install and app tests") : "")
      + UI.section("Available updates", (updates.length || kernels ? `<div class="release-list">${updateRows.join("")}${kernels}</div>`
        : UI.lead(hostUpdates ? "No kernel or platform updates reported." : "No platform updates reported."))
        + failedChecks + (STATE.data.kernelUpdateError ? UI.lead("Host update status could not be read.") : ""),
        UI.button("Check now", "clusterComponentsPaint(true);osUpdatesCardPaint()"))
      + (details.length ? UI.more("All other platform versions", details.map(componentRow).join("")) : "") + componentPairsLine(r.pairs),
      {tab:"updates", id:"settingsComponents"});
  }
  const body = `
    ${UI.moduleHeader(`Platform versions`, `The software the apps run on, and whether newer versions are available. ${r.harvester
        ? "Harvester upgrades its own Longhorn and KubeVirt."
        : "Upgrades go one minor version at a time, as each project supports."}`, `${pill}
        <button class="btn sm" onclick="clusterComponentsPaint(true)">${icon("refresh")}Check now</button>`)}
    ${!r.harvester && r.installed_combination ? `<p class="small">${r.installed_combination.run
      ? `Tested together on ${esc(r.installed_combination.tested)}${r.installed_combination.tested_with ? " using Homestead " + esc(r.installed_combination.tested_with) : ""}. ${platformRunLink(r.installed_combination.run, "View install and app tests")}`
      : esc(r.installed_combination.reason)}</p>` : ""}
    ${failedChecks}<div class="release-list">${rows.map(componentRow).join("") || '<div class="dim small">Nothing to report.</div>'}</div>
    ${componentPairsLine(r.pairs)}
  `;
  return settings ? UI.settingsCard(body, {tab:"updates",id:"settingsComponents"})
    : `<section class="card flat cluster-wide" style="margin-top:14px">${body}</section>`;
}

const COMPONENT_EFFECT = {
  cluster: () => "Hosts restart one at a time, servers first. Apps move or wait. On a single host, all services including Homestead go offline for 1–2 minutes.",
  longhorn: (c, to) => `Upgrade Longhorn to ${to} after checking its V2 volumes and host requirements.`,
  kubevirt: (c, to) => `Running VMs use KubeVirt ${to} when they next restart or move.`,
  cdi: () => "Disk imports in progress may restart.",
  "kube-vip": () => "Virtual IPs may be unreachable for a few seconds.",
  macvtap: () => "New VM network connections may take longer to start.",
  multus: () => "New apps may start a few seconds late.",
};

window.componentUpgrade = async id => {
  const c = (STATE.data.components?.components || []).find(row => row.id === id);
  if (!c?.next) return;
  const offer = c.tested_upgrade, installed = STATE.data.components.installed_combination?.spec;
  const reviewed = offer ? {source_id:offer.source_id, target_id:offer.combination} : {};
  if (offer?.storage_review) reviewed.storage_review = offer.storage_review;
  let details = offer ? platformCombinationReview(offer, installed) : "";
  if (offer && !details) {
    modal(`Review ${c.name} update`, '<p id="combinationReviewLoading">Reading test results for this combination…</p>');
    const loading = $("#combinationReviewLoading");
    try {
      const report = await api("/api/updates/validated");
      if (!loading || $("#combinationReviewLoading") !== loading || !modalIsOpen()) return;
      STATE.data.validated = report;
      details = platformCombinationReview(offer, installed);
      if (!details) throw Error("This upgrade has changed. Check for updates again.");
    } catch (error) {
      if (loading && $("#combinationReviewLoading") === loading && modalIsOpen()) loading.textContent = error.message;
      return;
    }
  }
  if (id === 'longhorn') return lhV2Upgrade(c.next, reviewed, details);
  modal(`Review ${c.name} update`, `
    <div class="combo-delta"><span>${esc(c.installed)}</span> → <strong>${esc(c.next)}</strong></div>
    ${c.steps_left ? `<div class="combo-hint">Reaching ${esc(c.newest)} requires another update.</div>` : ""}
    <div class="combo-safety">${icon("info")}<div>${esc(COMPONENT_EFFECT[id]?.(c, c.next) || `Apply the new ${c.name} version to this cluster.`)}</div></div>
    ${details || UI.callout("warn", "Custom update", "This upgrade has no matching signed test.")}
    ${componentCheckSection(c.check)}
    ${c.notes_url ? `<p class="small"><a href="${safeHref(c.notes_url)}" target="_blank" rel="noopener noreferrer">Read ${esc(c.next)}'s release notes ${icon("ext")}</a> first.</p>` : ""}
    <div id="cmp_upgrade_status" role="status" aria-live="polite"></div>
    ${UI.actions(`<button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>
      <button id="cmp_upgrade_go" class="btn pri" ${c.check?.verdict === "blocked" ? "disabled" : ""} onclick="componentUpgradeGo(${jsq(id)}, ${jsq(c.next)}, ${esc(JSON.stringify(reviewed))})">Apply ${esc(c.name)} update</button>`)}`, true);
};

/* Starting an upgrade reads every component again and fetches the release
   before it answers, which can take a while: the dialog says so meanwhile.
   The id keeps foldDialogNotes from moving it into "How this works". */
const COMPONENT_STARTING = `<div class="note" id="cmp_upgrade_starting"><span class="spin2" aria-hidden="true"></span>
  Checking the cluster and starting the upgrade. This can take up to a minute.</div>`;
let componentUpgradeSending = false;

window.componentUpgradeGo = async (id, to, reviewed = {}) => {
  if (componentUpgradeSending) return;
  const ack = $("#cmp_check_ack");
  if (ack && !ack.checked) return toast("Confirm that you accept the compatibility risk first.", "bad");
  const button = $("#cmp_upgrade_go"), status = $("#cmp_upgrade_status"), label = button?.textContent;
  const open = () => !!button && $("#cmp_upgrade_go") === button;
  componentUpgradeSending = true;
  if (button) { button.disabled = true; button.textContent = "Starting…"; }
  if (ack) ack.disabled = true;
  if (status) status.innerHTML = COMPONENT_STARTING;
  try {
    const r = await api("/api/cluster/components/upgrade", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ component: id, to, ...reviewed, ...(ack ? { accept_check: true } : {}) }) });
    if (open()) closeModal();
    toast(r.detail, "ok");
    if (window.noteOperation) noteOperation(r.operation);
    clusterComponentsPaint();
  } catch (e) {
    if (open() && status) status.innerHTML = UI.callout("bad", "The upgrade did not start", `<p>${esc(e.message)}</p>`);
    else toast(e.message, "bad");
  } finally {
    componentUpgradeSending = false;
    if (open()) { button.disabled = false; button.textContent = label; if (ack) ack.disabled = false; }
  }
};

const componentManagePending = new Set();
window.componentManageOperator = id => {
  if (componentManagePending.has(id)) return toast('This installation is still being checked. Please wait.');
  const c = (STATE.data.components?.components || []).find(row => row.id === id);
  if (!c?.can_manage) return;
  modal(`Manage upgrades · ${c.name}`, `
    <p>Allow Homestead to upgrade this ${esc(c.name)} installation with the project's release manifests.</p>
    <div id="cmp_manage_status" role="status" aria-live="polite"><div class="note">This allows future upgrades. It does not change the installed version, VM disks or settings.</div></div>
    ${UI.more('Before turning this on', '<p>Use this for an installation made by the Homestead installer or from plain manifests. If Helm, GitOps or another operator manages this component, keep using it. Homestead checks for those and for active installer files before allowing upgrades.</p>')}
    ${UI.ack('cmp_manage_ack', 'I confirm no other system manages these upgrades.', {onchange:"$('#cmp_manage_go').disabled=!this.checked"})}
    ${UI.actions(UI.cancel('Close') + UI.button('Enable upgrades', `componentManageOperatorGo(${jsArg(id)})`,
      {kind:'pri', id:'cmp_manage_go', disabled:true, attrs:'data-need="admin"'}))}`);
};

window.componentManageOperatorGo = async id => {
  if (componentManagePending.has(id)) return;
  if (!$('#cmp_manage_ack')?.checked) return toast('Confirm who manages this installation first', 'bad');
  const button = $('#cmp_manage_go'), ack = $('#cmp_manage_ack'), status = $('#cmp_manage_status');
  if (!button || !status) return;
  componentManagePending.add(id);
  button.disabled = true; button.textContent = 'Checking installation…'; ack.disabled = true;
  status.innerHTML = '<div class="note"><span class="spin2" aria-hidden="true"></span> Checking the installation and host configuration. This can take a few minutes.</div>';
  try {
    const result = await api('/api/cluster/components/manage-operator', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({component:id, confirm:true})});
    if ($('#cmp_manage_go') === button) closeModal();
    toast(result.detail, 'ok');
    clusterComponentsPaint(true);
  } catch (error) {
    if ($('#cmp_manage_go') === button) {
      status.innerHTML = UI.callout('bad', 'Upgrades could not be turned on', esc(error.message));
    } else toast(error.message, 'bad');
  } finally {
    componentManagePending.delete(id);
    if ($('#cmp_manage_go') === button) {
      ack.disabled = false; button.disabled = !ack.checked; button.textContent = 'Enable upgrades';
    }
  }
};

window.harvesterUpgradeStart = version => {
  modal(`Upgrade to ${version} · Harvester`, `
    <p>Harvester checks the cluster first, then downloads the release, prepares each host, and upgrades its own services and then each host in turn.
      VMs are moved off a host before it restarts. This takes an hour or more, and cannot be undone from Homestead.</p>
    <div class="note">Before starting, check that every host is ready, no volume is degraded, and important data is backed up. VMs that cannot move while running
      (with a passed-through device, or on a single host) are shut down while their host restarts.</div>
    <div class="f"><label>Type <b class="mono">${esc(version)}</b> to start</label><input id="hv_up_confirm" class="mono" autocomplete="off"></div>
    ${UI.actions(`<button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>
      <button class="btn pri" onclick="harvesterUpgradeGo(${jsq(version)})">Start upgrade</button>`)}`);
};

window.harvesterUpgradeGo = async version => {
  if ($("#hv_up_confirm").value.trim() !== version) return toast(`Type ${version} to start it`, "bad");
  try {
    const r = await api("/api/cluster/upgrades/start", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version }) });
    closeModal();
    toast(r.detail, "ok");
    if (window.noteOperation) noteOperation(r.operation);
    clusterUpgradesPaint(true);
  } catch (e) { toast(e.message, "bad"); }
};

/* ---------------- Harvester releases and upgrades ----------------
   Shown and followed, never started: an upgrade rewrites every host, so it
   is begun from Harvester's own dashboard. */
async function clusterUpgradesPaint(force = false) {
  if (STATE.platform && !STATE.platform.harvester) return;   // Harvester's releases only mean something on Harvester
  try {
    const report = await api("/api/cluster/upgrades" + (force ? "?force=1" : ""));
    STATE.data.upgrades = report;
    STATE.data.upgradeHtml = upgradesCard(report);
    const host = $("#clusterUpgrades");
    if (host) host.innerHTML = STATE.data.upgradeHtml;
    if (force) toast("Releases checked", "ok");
  } catch (e) { if (force) toast(e.message, "bad"); }
}
window.clusterUpgradesPaint = clusterUpgradesPaint;

function releaseDate(value) {
  if (!value) return "";
  return fmtDay(value);
}

function releaseRow(label, row, kind) {
  if (!row) return "";
  return `<div class="release-row"><div><span class="cluster-kicker">${esc(label)}</span>
      <div><b>${esc(row.tag)}</b> ${UI.chip(row.channel === "stable" ? "stable" : row.channel, kind === "stable" ? "ok" : "warn", { size: "slim" })}
        ${row.offered ? UI.chip("offered by Harvester", "info", { size: "slim", tip: "Harvester lists this version, so its dashboard shows an Upgrade button for it." }) : ""}</div>
      <div class="dim xs">${esc(releaseDate(row.published))}${row.channel !== "stable" ? " · a test build: for a lab cluster, not one you depend on" : ""}</div></div>
    ${row.url ? `<a class="btn sm" href="${safeHref(row.url)}" target="_blank" rel="noopener noreferrer">${icon("ext")}Release notes</a>` : ""}</div>`;
}

function upgradeProgress(up) {
  const stateText = up.state === "succeeded" ? "finished" : up.state === "failed" ? "failed" : "in progress";
  return `<div class="upgrade-live ${esc(up.state)}">
    <div class="between"><div><span class="cluster-kicker">${up.state === "running" ? "UPGRADE UNDER WAY" : "LAST UPGRADE"}</span>
      <div><b>${esc(up.previous ? `v${up.previous.replace(/^v/, "")} → ` : "")}${esc(up.version)}</b> · ${esc(stateText)}
        <span class="dim xs">${up.started ? `started ${esc(fmtAgo(Math.max(0, (Date.now() - Date.parse(up.started)) / 1000)))}` : ""}</span></div></div>
      ${clusterPill(up.state === "succeeded" ? "healthy" : up.state === "failed" ? "critical" : "attention", `${up.progress}%`)}</div>
    <div class="upgrade-bar ${esc(up.state)}"><span style="width:${Math.max(0, Math.min(100, +up.progress || 0))}%"></span></div>
    ${up.message ? `${UI.callout(up.state === "failed" ? "bad" : "", "", `${esc(up.message)}`)}` : ""}
    <div class="upgrade-steps">${up.steps.map(step => `<span class="upgrade-step ${esc(step.state)}" ${step.message ? `data-tip="${esc(step.message)}"` : ""}>${esc(step.label)}</span>`).join("")}</div>
    ${up.nodes.length ? `<table class="tbl dense stack upgrade-nodes"><thead><tr><th>Host</th><th>State</th><th data-nosort>Detail</th></tr></thead><tbody>
      ${up.nodes.map(node => `<tr><td><b>${esc(node.name)}</b></td>
        <td data-label="State">${UI.chip(node.state || "waiting", /succeed/i.test(node.state) ? "ok" : /fail/i.test(node.state) ? "bad" : "warn", { size: "slim" })}</td>
        <td data-label="Detail" class="dim xs">${esc(node.message || node.reason || "")}</td></tr>`).join("")}</tbody></table>` : ""}</div>`;
}

/* Whether a Harvester version is newer than the one running: v1.5.1 > 1.5.0. */
function upgradeNewer(version, current) {
  // The distribution build is significant, as in homestead_combinations.parse_version.
  const parts = v => String(v).trim().replace(/^v/, "").replace(/\+(?:k3s|rke2r)(\d+)$/, ".$1")
    .split(/[.-]/).map(x => parseInt(x, 10) || 0);
  const a = parts(version), b = parts(current);
  for (let i = 0; i < Math.max(a.length, b.length); i++) if ((a[i] || 0) !== (b[i] || 0)) return (a[i] || 0) > (b[i] || 0);
  return false;
}

function upgradesCard(r) {
  const behind = r.stable && r.current;
  // What Harvester could not be asked is unknown: never "up to date" then.
  const unknown = [r.history === null && "whether an upgrade is under way", r.offered === null && "what Harvester offers"].filter(Boolean);
  const status = !r.current ? "Harvester did not report its version"
    : behind ? `${r.stable.tag} is out; this cluster runs v${r.current}` : `v${r.current} is the newest stable release`;
  return `<section class="card flat cluster-wide upgrades-card" style="margin-top:14px">
    ${UI.moduleHeader(`Harvester releases`, `${esc(status)}. An upgrade that Harvester offers can be started here or from its dashboard, and its progress is shown here either way.`, `${clusterPill(r.active || behind ? "attention" : unknown.length ? "unknown" : "healthy", r.active ? "upgrading" : behind ? "update available" : unknown.length ? "not read" : "up to date")}
        <button class="btn sm" onclick="clusterUpgradesPaint(true)">${icon("refresh")}Check now</button>`)}
    ${r.last ? upgradeProgress(r.last) : ""}
    ${r.unread ? UI.callout("warn", "Upgrades could not be read", `${esc(r.unread)}, so ${esc(unknown.join(" and ") || "this")} is not known. Check now tries again.`) : ""}
    <div class="release-list">
      ${releaseRow("NEWEST STABLE", r.stable, "stable")}
      ${releaseRow("NEWEST TEST BUILD", r.test, "test")}
      ${!r.stable && !r.test ? `<div class="dim small">${r.error ? `GitHub could not be reached for Harvester's releases. ${esc(r.error)}` : "Nothing newer than this cluster's version has been published."}</div>` : ""}
    </div>
    ${(r.offered || []).length ? `<div class="row" style="margin-top:8px;flex-wrap:wrap;gap:6px"><span class="dim xs">Harvester offers:</span>
      ${r.offered.filter(o => !r.current || upgradeNewer(o.version, r.current)).map(o => `${UI.chip(o.version, "neutral")}${r.active ? "" :
        `<button class="btn sm pri" data-need="admin" onclick="harvesterUpgradeStart(${jsq(o.version)})">Upgrade to ${esc(o.version)}</button>`}`).join("")
        || r.offered.map(o => UI.chip(o.version, "neutral")).join("")}</div>` : ""}
    ${r.stable && r.stable.offered === false ? `<div class="note" style="margin-top:10px">Harvester shows an Upgrade button once it lists a version. Its upgrade checker lists supported upgrade paths, sometimes a few days after release. A test build is never offered. Installing one means creating its Version manually, as Harvester's upgrade guide describes.</div>` : ""}
  </section>`;
}


/* ---------------- before an upgrade: what Homestead's table knows ----------------
   Each part Homestead upgrades carries a check (homestead_upgrade_check):
   what its next version is known to break here, from a dated table with a
   source per row. Unknown is "Not checked", never a pass (#620). The pairs
   are what runs now: KubeVirt against the hosts' Kubernetes. */
const CHECK_VERDICT = { blocked: ["Confirmation required", "warn"], check: ["Review recommended", "warn"],
  clear: ["No known breaks", "ok"], unchanged: ["No new problems", "ok"], unchecked: ["Not checked", "neutral"] };
const CHECK_LEVEL = { block: ["Risk", "warn"], warn: ["Read first", "warn"], already: ["Already true", "neutral"], info: ["Checked", "ok"], unknown: ["Not checked", "neutral"] };
const PAIR_STATUS = { supported: ["Supported", "ok"], eol: ["Kubernetes past end of life", "warn"],
  outside: ["Not tested together", "warn"], unchecked: ["Not checked", "neutral"] };

const checkSource = url => url ? `<a class="btn sm" href="${safeHref(url)}" target="_blank" rel="noopener noreferrer">${icon("ext")}Source</a>` : "";

function componentCheckList(r, summarized = new Set()) {
  const rank = {block:0, warn:1, unknown:2};
  const rows = [...(r.findings || [])].sort((a,b) => (rank[a.level] ?? 3) - (rank[b.level] ?? 3)).map(f => { const [label, tone] = CHECK_LEVEL[f.level] || CHECK_LEVEL.unknown;
    return { tone, label, title: summarized.has(f) ? f.detail || label : f.title,
      detail: summarized.has(f) ? "" : f.detail, actionsHtml: checkSource(f.source) }; });
  return `${rows.length ? UI.insightList(rows) : `<p class="dim small">Homestead's table says nothing about ${esc(r.to)}.</p>`}
    <p class="dim xs">Compatibility guidance reviewed on ${esc(r.checked)}.
      ${UI.button("Homestead test results", "openOperation('/settings?tab=updates#validatedVersionsCard')", {size:"sm"})}</p>`;
}

/* The verdict and its top finding, in one line. */
function componentVerdict(r) {
  const [label, tone] = CHECK_VERDICT[r.verdict] || CHECK_VERDICT.unchecked;
  const top = ["block", "warn", "unknown"].map(level => (r.findings || []).find(f => f.level === level)).find(Boolean);
  const said = top ? top.title : r.verdict === "clear" ? `Nothing in Homestead's table breaks ${r.to} here`
    : r.verdict === "unchanged" ? `Nothing in Homestead's table gets worse with ${String(r.to).split("+")[0]}.` : `Homestead's table says nothing about ${r.to}`;
  return `<div class="component-check">${UI.chip(label, tone, { size: "slim" })}<span class="dim xs">${esc(said)}</span></div>`;
}

/* On the row, the verdict only when it asks for attention; the details are
   one click away, and the upgrade review always shows the verdict. */
function componentCheckLine(c) {
  const r = c.check;
  if (!r) return "";
  return `${["blocked", "check"].includes(r.verdict) ? componentVerdict(r) : ""}
    ${(r.findings || []).length ? UI.more(`What ${r.to} changes`, componentCheckList(r), false, `component-check-${c.id}`) : ""}`;
}

/* The upgrade review's part: the verdict, every finding, and a tick when one blocks. */
function componentCheckSection(r, {allowConfirmation = true, onchange = "$('#cmp_upgrade_go').disabled=!this.checked"} = {}) {
  if (!r) return "";
  const risk = r.verdict === "blocked";
  const summary = r.findings?.length && (risk || r.verdict === "check") ? "" : componentVerdict(r);
  const urgent = (r.findings || []).filter(f => ["block","warn","unknown"].includes(f.level));
  const visible = urgent.sort((a,b) => Number(b.level === "block") - Number(a.level === "block"))
    .map(f => `<li>${esc(f.title)}</li>`).join("");
  return UI.section(risk ? "Compatibility risk" : "Compatibility", summary
    + (visible ? `<ul class="compatibility-summary">${visible}</ul>` : "")
    + UI.more("Test results and sources", componentCheckList(r, new Set(urgent))))
    + (risk && allowConfirmation ? UI.ack("cmp_check_ack", "Continue with this update despite the compatibility risk.", {onchange}) : "");
}

function componentPairsLine(pairs) {
  if (!pairs?.length) return "";
  return `<div class="component-pairs"><span class="cluster-kicker">COMPATIBILITY</span>${pairs.map(p => {
    const [label, tone] = PAIR_STATUS[p.status] || PAIR_STATUS.unchecked;
    return `<div class="component-check">${UI.chip(label, tone, { size: "slim" })}<span class="xs"><b>${esc(p.title)}</b>
      <span class="dim">${esc(p.detail)}</span></span>${checkSource(p.source)}</div>`; }).join("")}</div>`;
}
