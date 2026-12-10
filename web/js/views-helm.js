/* Helm: every release in the cluster, and charts installed through the
   cluster's Helm controller (k3s's or RKE2's). Releases made some other way
   are shown, not changed. */

const HELM_MANAGED = { homestead: ["installed here", "neutral", "Installed from Homestead as a HelmChart: it can be upgraded and uninstalled here"],
  helmchart: ["HelmChart", "neutral", "Managed by a HelmChart object, which Homestead can change"] };

// Helm's states in words; the raw state stays in the tooltip.
const HELM_WORDS = { deployed: "Deployed", "pending-install": "Installing…", "pending-upgrade": "Upgrading…", "pending-rollback": "Rolling back…",
  uninstalling: "Uninstalling…", superseded: "Superseded", failed: "Failed", uninstalled: "Uninstalled", unknown: "Unknown" };
function helmStatus(status) {
  const tone = status === "deployed" ? "ok" : /pending/.test(status) ? "warn" : status === "superseded" ? "neutral" : "bad";
  return UI.chip(HELM_WORDS[status || "unknown"] || status, tone, { size: "slim", tip: status || "unknown" });
}

async function viewHelm() {
  STATE.data.helm = await api("/api/helm");
  renderHelm();
}
window.viewHelm = viewHelm;
/* What the list shows (#383): yours, the platform's or all, and by status -
   chips with their counts, in view, as the Apps tab has, and a search box. */
const HELM_VIEW = { show: "mine", status: "", q: "" };
const HELM_STATUS = [["", "Any status"], ["deployed", "Deployed"], ["pending", "Pending"], ["failed", "Failed"]];
const helmStatusOf = r => r.status === "deployed" ? "deployed" : /pending/.test(r.status || "") ? "pending" : r.status === "superseded" ? "deployed" : "failed";
window.helmShow = (key, value) => { HELM_VIEW[key] = value; renderHelm(); };
window.helmFilter = input => {
  HELM_VIEW.q = input.value;
  const at = input.selectionStart;
  renderHelm();
  const again = $("#helm_q");
  if (again) { again.focus(); again.setSelectionRange(at, at); }
};
window.helmToggleSystem = () => helmShow("show", HELM_VIEW.show === "mine" ? "all" : "mine");

function renderHelm() {
  const all = STATE.data.helm || [], q = `${STATE.q} ${HELM_VIEW.q}`.trim().toLowerCase();
  const owned = r => HELM_VIEW.show === "all" || (HELM_VIEW.show === "platform" ? r.system : !r.system);
  const found = r => !q || q.split(/\s+/).every(word => [r.name, r.namespace, r.chart, r.chart_version, r.app_version].join(" ").toLowerCase().includes(word));
  const statused = r => !HELM_VIEW.status || helmStatusOf(r) === HELM_VIEW.status;
  const rows = all.filter(r => owned(r) && statused(r) && found(r));
  const chip = (key, value, label, count) => `<button type="button" class="${HELM_VIEW[key] === value ? "on" : ""}" aria-pressed="${HELM_VIEW[key] === value}"
    onclick="helmShow(${jsq(key)},${jsq(value)})">${esc(label)} <span class="dim">${count}</span></button>`;
  const inShow = all.filter(owned);
  const statuses = HELM_STATUS.filter(([v]) => !v || inShow.some(r => helmStatusOf(r) === v));
  const controls = `<div class="helm-controls">
      <div class="seg wgroup-chips" role="group" aria-label="Whose releases">${chip("show", "mine", "Yours", all.filter(r => !r.system).length)}${chip("show", "platform", "Platform", all.filter(r => r.system).length)}${chip("show", "all", "All", all.length)}</div>
      ${statuses.length > 2 ? `<div class="seg wgroup-chips" role="group" aria-label="Status">${statuses.map(([v, label]) => chip("status", v, label, inShow.filter(r => !v || helmStatusOf(r) === v).length)).join("")}</div>` : ""}
      <input id="helm_q" type="search" placeholder="Find a release or chart" aria-label="Find a release or chart" value="${esc(HELM_VIEW.q)}" oninput="helmFilter(this)"></div>`;
  paint(`${UI.pageHeader(`Helm`, `${rows.length} release${rows.length === 1 ? "" : "s"} · charts from here install through ${esc(typeof platformName === "function" && STATE.platform?.distribution !== "harvester" ? platformName(STATE.platform) : "RKE2")}'s Helm controller`, `
      <button class="btn pri" data-need="admin" onclick="helmInstall()">＋ Install chart</button>`)}
    ${controls}
    ${rows.length ? `<div class="card flat pad0"><div class="tblwrap"><table class="tbl dense stack" data-sort="helm"><thead><tr>
      <th>Release</th><th>Chart</th><th>App</th><th>Status</th><th>Revision</th><th data-nosort>Updated</th><th data-nosort></th></tr></thead><tbody>
      ${rows.map(r => `<tr>
        <td><div class="row nowrap" style="gap:9px">${appAvatar(r.name, r.icon && /^https:/.test(r.icon) ? r.icon : "", "", { remote: true })}<div><b>${esc(r.name)}</b>
          ${HELM_MANAGED[r.managed] ? UI.chip(HELM_MANAGED[r.managed][0], HELM_MANAGED[r.managed][1], { tip: HELM_MANAGED[r.managed][2] }) : ""}
          <div class="dim xs mono">${esc(r.namespace)}</div></div></div></td>
        <td data-label="Chart" class="mono small">${esc(r.chart)}${r.chart_version ? `-${esc(r.chart_version)}` : ""}</td>
        <td data-label="App" class="mono small">${esc(r.app_version || "—")}</td>
        <td data-label="Status" data-sort="${esc(r.status)}">${helmStatus(r.status)}</td>
        <td data-label="Revision" class="mono">${r.revision || "—"}</td>
        <td data-label="Updated" class="small dim">${r.updated ? esc(fmtAgo(Math.max(0, (Date.now() - Date.parse(r.updated)) / 1000))) : "—"}</td>
        <td data-actions>${helmActions(r)}</td></tr>`).join("")}
      </tbody></table></div></div>`
      : `<div class="empty">${q ? "Nothing matches that search." : `No Helm releases${HELM_VIEW.show === "mine" && all.some(r => r.system) ? " outside the platform's own" : ""} yet. <a style="cursor:pointer;text-decoration:underline" onclick="helmInstall()">Install a chart</a> from Artifact Hub.`}</div>`}`);
  loadAppIcons(V());
}

/* A release row's buttons (#506). Only a release installed through a
   HelmChart can be changed here; the others open read-only. */
function helmActions(r) {
  const ns = jsq(r.namespace), name = jsq(r.name), editable = !!HELM_MANAGED[r.managed];
  return actionBar([
    { label: "Open", icon: "list", run: `helmRelease(${ns},${name})`, tip: "Values, notes, history and objects" },
    editable && r.platform_part ? { label: "Review updates", icon: "refresh", run: "openOperation('/settings?tab=updates#settingsComponents')", need: "admin" }
      : editable ? { label: "Upgrade", icon: "refresh", run: `helmRelease(${ns},${name})`, need: "admin", tip: "Change its chart version or values" } : null,
    editable ? { label: "Uninstall", icon: "trash", run: `helmUninstall(${ns},${name})`, need: "admin", danger: true } : null,
  ], { label: `Actions for ${r.name}` });
}

window.helmRelease = async (ns, name) => {
  modal(`Helm · ${name}`, `<div class="empty"><span class="spin2"></span>loading</div>`, true);
  try {
    const r = await api(`/api/helm/release?ns=${encodeURIComponent(ns)}&name=${encodeURIComponent(name)}`);
    const editable = !!r.source;
    // Its parts are the shared section tabs, as a VM's details are (#559).
    const values = editable ? `<div class="f2"><div class="f"><label>Chart version</label><input id="hr_version" class="mono" ${r.platform_part ? "readonly" : ""} value="${esc(r.source.version || "")}" placeholder="latest"></div><div></div></div>
          <label>Values ${tip("Only what differs from the chart's defaults. Saved as the HelmChart's valuesContent.")}</label>
          <textarea id="hr_values" class="mono helm-values" rows="16" spellcheck="false">${esc(r.source.values || "")}</textarea>`
        : `<pre class="mono helm-values">${esc(r.values || "# installed with the chart's defaults")}</pre>`;
    const history = `<table class="tbl dense stack"><thead><tr><th>Revision</th><th>Status</th><th>Chart</th><th>Updated</th><th>Description</th></tr></thead><tbody>
        ${r.history.map(h => `<tr><td class="mono">${h.revision}</td><td>${helmStatus(h.status)}</td><td class="mono small">${esc(h.chart_version)}</td>
          <td class="small dim">${fmtWhen(h.updated)}</td><td class="small">${esc(h.description)}</td></tr>`).join("")}</tbody></table>`;
    const objects = `<table class="tbl dense stack"><thead><tr><th>Kind</th><th>Name</th><th>Namespace</th></tr></thead><tbody>
        ${r.objects.map(o => `<tr><td>${esc(o.kind)}</td><td class="mono small">${esc(o.name)}</td><td class="mono small dim">${esc(o.namespace || r.namespace)}</td></tr>`).join("")}</tbody></table>`;
    $("#mbody").innerHTML = `<div class="between"><div><b>${esc(r.chart)} ${esc(r.chart_version)}</b> <span class="dim small">app ${esc(r.app_version || "—")}</span>
        <div class="dim xs">${esc(r.description || "")}</div></div><div class="row">${helmStatus(r.status)} ${UI.chip(`revision ${r.revision}`, "neutral", { size: "slim" })}
        ${editable ? `<span data-need="admin">${actionBar([{ label: "Uninstall", icon: "trash", run: `helmUninstall(${jsq(ns)},${jsq(name)})`, need: "admin", danger: true }], { shown: 0, label: `More actions for ${name}` })}</span>` : ""}</div></div>
      ${editable && r.platform_part ? `<div class="note">Change scheduling, resources and supported chart settings here. Open platform updates to review version changes.
        ${UI.button("Review platform updates", "closeModal();openOperation('/settings?tab=updates#settingsComponents')", {size:"sm"})}</div>`
        : editable ? `<div class="note" style="margin-top:10px">From <span class="mono">${esc(r.source.repo || r.source.chart)}</span> through a HelmChart: change the version or values and the Helm controller upgrades it.</div>`
        : `<div class="note" style="margin-top:10px">Installed another way${r.system ? " as part of the platform" : ""}. Homestead shows it but does not change it, because whatever installed it would undo the change.</div>`}
      ${UI.sectionForm("helm_release", [
        { key: "values", title: "Values", html: values },
        { key: "notes", title: "Notes", html: `<pre class="helm-values">${esc(r.notes || "The chart left no notes.")}</pre>` },
        { key: "history", title: "History", html: history },
        { key: "objects", title: `Objects · ${r.objects.length}`, html: objects }],
        editable ? `<button class="btn pri" data-need="admin" onclick="helmUpgrade(${jsq(ns)},${jsq(name)},${jsq(String(r.source.generation ?? ""))})">${r.platform_part ? "Save settings" : "Upgrade"}</button>` : "",
        { always: true, cancelHtml: UI.cancel("Close") })}`;
    if (window.applyRole) applyRole();
  } catch (e) { $("#mbody").innerHTML = UI.error(e, { retry: `helmRelease(${jsArg(ns)},${jsArg(name)})`, dialog: true }); }
};
const helmPost = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
// generation: the HelmChart's, as the dialog read it; a chart changed since is refused, not reverted.
window.helmUpgrade = async (namespace, name, generation) => {
  try { const r = await helmPost("/api/helm/upgrade", { namespace, name, generation, version: $("#hr_version").value.trim(), values: $("#hr_values").value });
    toast(r.detail, "ok"); closeModal(); setTimeout(viewHelm, 1500); } catch (e) { toast(e.message, "bad"); }
};
window.helmUninstall = async (namespace, name) => {
  if (!(await ask(`Uninstall ${name} from ${namespace}?\n\nThe Helm controller removes what the chart made. Volumes the chart marked to keep are left.`, { title: "Uninstall release", ok: "Uninstall", danger: true }))) return;
  try { const r = await helmPost("/api/helm/uninstall", { namespace, name }); toast(r.detail, "ok"); closeModal(); setTimeout(viewHelm, 1500); }
  catch (e) { toast(e.message, "bad"); }
};

/* ---------------- install ---------------- */
window.helmInstall = async () => {
  let namespaces = [], unread = "";
  try { namespaces = await api("/api/namespaces"); } catch (e) { unread = e.message; }
  modal("Install a chart", `<div class="f"><label>Find a chart ${tip("Searches Artifact Hub, the public index of Helm charts.")}</label>
      <input id="hi_q" placeholder="e.g. grafana, cert-manager, immich" oninput="helmSearchSoon()"></div>
    <div id="hi_results" class="helm-results"></div>
    <div id="hi_form" hidden>
      <div class="f2"><div class="f"><label>Repository</label><input id="hi_repo" class="mono" placeholder="https://charts.example.com"></div>
        <div class="f"><label>Chart</label><input id="hi_chart" class="mono"></div></div>
      <div class="f2"><div class="f"><label>Version</label><select id="hi_version"></select></div>
        <div class="f"><label>Release name</label><input id="hi_name" class="mono"></div></div>
      <div class="f"><label>Namespace</label><input id="hi_ns" class="mono" list="hi_ns_list" value="${esc(unread ? "" : namespaces.includes("lab") ? "lab" : namespaces[0] || "default")}"${unread ? ' placeholder="e.g. lab"' : ""}>
        <datalist id="hi_ns_list">${namespaces.map(n => `<option value="${esc(n)}">`).join("")}</datalist>
        ${unread ? `<div class="ui-help badtext">The namespaces could not be read (${esc(unread)}). Enter the one to install into.</div>` : ""}</div>
      <div class="f"><label>Values ${tip("Only the values that differ from the chart's defaults. The defaults are shown on the right to copy from.")}</label>
        <div class="helm-values-pair"><textarea id="hi_values" class="mono helm-values" rows="14" spellcheck="false" placeholder="# e.g.\n# persistence:\n#   enabled: true"></textarea>
        <pre id="hi_defaults" class="mono helm-values dim" title="The chart's defaults"></pre></div></div>
      ${UI.actions(`<button class="btn pri" data-need="admin" onclick="helmInstallGo()">Install</button><button data-dialog-dismiss="true" class="btn" onclick="closeModal()">Cancel</button>
        <a class="btn" id="hi_readme" target="_blank" rel="noopener noreferrer" hidden>${icon("ext")}Chart page</a>`)}</div>
    <div class="dim xs" style="margin-top:8px"><a style="cursor:pointer;text-decoration:underline" onclick="helmManual()">Or enter a repository and chart by hand</a></div>`, true);
  setTimeout(() => $("#hi_q")?.focus(), 30);
};
let helmSearchTimer = 0;
window.helmSearchSoon = () => { clearTimeout(helmSearchTimer); helmSearchTimer = setTimeout(helmSearch, 350); };
async function helmSearch() {
  const q = $("#hi_q").value.trim(), host = $("#hi_results");
  if (q.length < 2) { host.innerHTML = ""; return; }
  host.innerHTML = '<div class="dim small"><span class="spin2"></span> searching Artifact Hub</div>';
  try {
    const rows = STATE.data.helmResults = await api(`/api/helm/search?q=${encodeURIComponent(q)}`);
    host.innerHTML = rows.map((r, i) => `<button type="button" class="helm-hit card flat" onclick="helmPick(${i})">
        ${r.logo ? `<img src="${esc(r.logo)}" alt="" loading="lazy">` : `<span class="helm-hit-blank">${esc(r.name.slice(0, 2).toUpperCase())}</span>`}
        <span><b>${esc(r.name)}</b> <span class="dim xs">${esc(r.version)}</span> ${r.official ? UI.chip("official", "neutral") : r.verified ? UI.chip("verified", "neutral") : ""}
          <span class="dim xs"> · ${esc(r.publisher || r.repo_name)}</span><div class="dim xs">${esc(r.description)}</div></span></button>`).join("")
      || '<div class="dim small">No charts found.</div>';
  } catch (e) { host.innerHTML = `${UI.callout("bad", "", `${esc(e.message)}`)}`; }
}
window.helmPick = async i => {
  const r = STATE.data.helmResults[i];
  $("#hi_results").innerHTML = "";
  $("#hi_form").hidden = false;
  $("#hi_repo").value = r.repo; $("#hi_chart").value = r.name; $("#hi_name").value = r.name.toLowerCase().replace(/[^a-z0-9-]/g, "-").slice(0, 53);
  $("#hi_version").innerHTML = `<option value="${esc(r.version)}">${esc(r.version)}</option>`;
  $("#hi_defaults").textContent = "loading the chart's defaults…";
  try {
    const c = await api(`/api/helm/chart?repo=${encodeURIComponent(r.repo_name)}&name=${encodeURIComponent(r.name)}`);
    $("#hi_version").innerHTML = c.versions.map(v => `<option ${v === c.version ? "selected" : ""}>${esc(v)}</option>`).join("");
    $("#hi_defaults").textContent = c.values || "# the chart publishes no default values";
    $("#hi_readme").href = c.readme_url; $("#hi_readme").hidden = false;
  } catch (e) { $("#hi_defaults").textContent = "# defaults unavailable: " + e.message; }
};
window.helmManual = () => {
  $("#hi_form").hidden = false;
  $("#hi_version").outerHTML = '<input id="hi_version" class="mono" placeholder="latest">';
  $("#hi_defaults").textContent = "# Enter the repository and chart. Defaults are shown for charts found by search.";
};
window.helmInstallGo = async () => {
  const body = { repo: $("#hi_repo").value.trim(), chart: $("#hi_chart").value.trim(), version: $("#hi_version").value.trim(),
    name: $("#hi_name").value.trim(), namespace: $("#hi_ns").value.trim(), values: $("#hi_values").value };
  try { const r = await helmPost("/api/helm/install", body); toast(r.detail, "ok"); closeModal(); setTimeout(viewHelm, 1500); }
  catch (e) { toast(e.message, "bad"); }
};
