/* Linked clusters: the switch in the top bar, the view of every cluster at
   once, and linking. docs/multi-cluster.md says how it works.

   Picking one cluster reloads the app from it, relayed by the Homestead this
   browser signed in to - its own pages, so a different release still works.
   "All clusters" keeps this Homestead's app and asks every linked cluster for
   its containers, VMs, nodes and volumes; each row carries its cluster, and
   an action on a row goes to that cluster. */

// Each collection/graph, and its combined-cluster page. Elsewhere - a
// deploy placing pods, say - a list means this cluster's own.
const FLEET_LISTS = { "/api/workloads": "workloads", "/api/vms": "vms", "/api/nodes": "nodes", "/api/volumes": "storage", "/api/flow": "flow" };
window.FLEET = { view: null, target: "", missingSaid: new Set(), platforms: {} };

/* Linking sends the admin password there, then the clusters' shared key, to
   the address typed; a key change sends the new key to every member. Over
   plain http:// anyone on that network path can read them, so until linking
   stops sending either (#602), a plain address is said and agreed to. */
const fleetPlain = url => /^http:\/\//i.test(String(url || "").trim());

function fleetMode() {
  try { return localStorage.getItem("homestead.fleet.mode") === "all" ? "all" : "one"; }
  catch (e) { return "one"; }
}
function setFleetMode(mode) {
  try { localStorage.setItem("homestead.fleet.mode", mode); } catch (e) { /* this visit only */ }
}
/* Whether the page shows every linked cluster together. */
const fleetAll = () => fleetMode() === "all" && !!FLEET.view?.linked;
window.fleetAll = fleetAll;

/* A member this Homestead is still asking for its summary and has never heard
   from is neither up nor down: a neutral dot and "still checking" (#1083).
   The last answer wins: one that answered before, up or failed, keeps that
   while it is asked again. A server without "answered" is taken as answered. */
const fleetStillChecking = m => !m.self && !m.reachable && !!m.checking && m.answered === false;
const fleetDot = (m, warn = true) => m.self || m.reachable ? (warn && m.compatible === false ? "warn" : "ok")
  : fleetStillChecking(m) ? "checking" : "bad";
const fleetAnswer = m => m.self || m.reachable ? `v${m.version}` : fleetStillChecking(m) ? "still checking" : "not responding";

/* A host's page, the only one a row opens within the same view, names its
   cluster in its address: ?node=node-a&cluster=<id>, none for this cluster.
   So a reload, Back, Forward and a copied link give the same host (#1909).
   cluster: "" this one, a linked one's id, or null for one not known here.
   Null is never taken as this cluster's: a host here can have the same name. */
const fleetPage = () => {
  if (STATE.view !== "nodes") return null;
  const query = new URLSearchParams(FLEET.leaving ?? location.search), node = query.get("node");
  if (!node) return null;
  const asked = query.getAll("cluster"), cluster = !asked.length ? "" : asked.length === 1 ? fleetLinked(asked[0]) : null;
  return cluster ? { node, cluster, name: fleetMember(cluster).name } : { node, cluster };
};
window.fleetPage = fleetPage;
// Back and Forward change the address before the page is left: what closing its
// dialog still sends is the old page's (popstate in app.js).
window.fleetArrived = () => { FLEET.arrived = location.search; };
window.fleetLeaving = run => { FLEET.leaving = FLEET.arrived; try { return run(); } finally { delete FLEET.leaving; } };
// An address's cluster: "" this one, a linked one's id, null for any other value.
window.fleetLinked = id => (id && id === FLEET.view?.self ? "" : fleetMember(id)?.id ?? null);
const fleetMember = id => (id && FLEET.view?.members?.find(m => m.id === id && !m.self)) || null;
// What an address says for an item of this cluster (the held row's by default). A page
// relayed from the cluster switched to names it, or its copied link would mean the one signed in to.
window.fleetAddress = (id = fleetHeld()) => (id && id !== FLEET.view?.self ? id : FLEET.view?.via_id ? FLEET.view.self : "");
window.fleetPageTag = () => { const name = fleetPage()?.name; return name ? clusterChip({ name }) : ""; };

/* Whose cluster is acted on: the open host page's, by its address, or on a
   list that of the row last clicked, until another click or page (go). */
function fleetTarget() {
  if (FLEET.aside) return "";
  const page = fleetPage();
  return page ? page.cluster || "" : FLEET.target;
}

/* The linked cluster whose row is held, or "" for this one. */
window.fleetHeld = () => { const target = fleetTarget(); return target && target !== FLEET.view?.self ? target : ""; };
// A page whose cluster is not known asks nobody, rather than this cluster.
const fleetKnown = (unknown = !FLEET.aside && fleetPage()?.cluster === null) => { if (unknown) throw new Error("The cluster in this page's address is not linked, so nothing was sent."); };
/* An action of several requests keeps the cluster it was started on, whatever
   page is opened or row clicked before its next one:
     const fleetSend = window.fleetAction?.() || api;   // first, before any wait
   fleetSend() is api() for that cluster. fleetSend.left() says the page was changed
   since: what would open next, such as a review, is then not opened. */
window.fleetAction = () => {
  const cluster = fleetHeld(), page = window.NAV_TOKEN, unknown = !FLEET.aside && fleetPage()?.cluster === null;
  const fleetSend = async (path, opts = {}) => {
    if (unknown) fleetKnown(true);
    return api(path, cluster ? { ...opts, headers: { ...(opts.headers || {}), "X-Homestead-Cluster": cluster } } : { ...opts, home: true });
  };
  fleetSend.left = () => page !== window.NAV_TOKEN || fleetHeld() !== cluster;
  return fleetSend;
};
/* Behind an action that does not say so, api() reports each request as it is
   answered. When another cluster is acted on by then - the page was left, or
   something else was clicked - what the answer leads to (a dialog, a question,
   another request that names no cluster) is refused until the browser has run
   it, not turned to that one. What a page reads for itself is never refused. */
window.fleetAsked = opts => (FLEET.own || opts?.home || opts?.headers?.["X-Homestead-Cluster"] ? null
  : { cluster: fleetHeld(), write: String(opts?.method || "GET").toUpperCase() !== "GET" });
const FLEET_MOVED = {
  read: "The earlier choice was not opened, because something else was clicked before it was read.",
  done: "The request was sent and answered. Something else was opened or clicked meanwhile, so the next step was not started.",
  failed: "The request failed. Something else was opened or clicked meanwhile, so the details were not opened.",
};
window.fleetAnswered = (asked, ok = false) => {
  if (!asked) return;
  // An answer for the cluster now acted on is what the person chose last: the one refused before it is over.
  if (fleetHeld() === asked.cluster) { FLEET.answered = null; return; }
  const state = !asked.write ? "read" : ok ? "done" : "failed", words = FLEET_MOVED[state];
  // A row chosen after another: its own dialog says enough.
  const quiet = state === "read" && FLEET.onRow;
  FLEET.answered = Object.assign(asked, { words });
  setTimeout(() => {
    if (FLEET.answered === asked) FLEET.answered = null;
    if (asked.refused && !quiet && ![...document.querySelectorAll("#toast .tst")].some(t => t.textContent.includes(words))) toast(words, state === "failed" ? "bad" : "");
  }, 0);
};
// Whether what is about to open or be asked follows such an answer; the page then says so.
window.fleetMoved = () => { const a = FLEET.answered; return !!a && !FLEET.own && fleetHeld() !== a.cluster && (a.refused = true); };
window.fleetStay = () => { if (fleetMoved()) throw Object.assign(new Error(FLEET.answered.words), { fleetMoved: true }); };
// The page has said it, so an action that leaves it to the page is not a fault of the app.
window.addEventListener?.("unhandledrejection", event => { if (event.reason?.fleetMoved) event.preventDefault(); });
/* An action shows the refusal as its own error, in red. After a request that succeeded
   that would read as a failure, and it would be sent again: toast() leaves it to the above. */
window.fleetRefusal = message => [FLEET_MOVED.read, FLEET_MOVED.done].some(words => String(message).includes(words));
/* Where api() sends a request: the caller says whose it is (#1905).
   { home: true } marks what the page itself reads - its load, its refresh, the
   checks that run behind it: this cluster's, whatever row is held. Only such a
   read of a page's list comes from every cluster in the view of all of them.
   Anything else belongs to the row it came from while one is held, with or
   without a dialog, so a dialog's or a card's read needs no mark.
   tests/fleet-whose-request.test.js finds a mark that is missing. */
window.fleetRoute = (path, asked = {}) => {
  const { home, ...opts } = asked;
  if (path.startsWith("/api/diagnostics")) return { path, opts };
  // A request that names its cluster itself - updating every linked
  // Homestead from one dialog - goes where it says.
  if (opts.headers?.["X-Homestead-Cluster"]) return { path, opts };
  const method = String(opts.method || "GET").toUpperCase();
  if (home && method === "GET" && FLEET_LISTS[path] === STATE.view && fleetAll()) return { path: `/api/fleet/all/${path.slice(5)}`, opts };
  const target = home ? "" : fleetHeld();
  if (path.startsWith("/api/fleet") || path.startsWith("/api/auth/")) return { path, opts };
  if (!home) { fleetKnown(); fleetStay(); }
  if (!target) return { path, opts };
  return { path, opts: { ...opts, headers: { ...(opts.headers || {}), "X-Homestead-Cluster": target } } };
};

/* An answer kept for reuse is one cluster's. api() notes which linked cluster
   an answer came from; fleetKept gives a kept one back only while its own
   cluster is the one asked, so another's is read afresh. */
FLEET.from = new WeakMap();
window.fleetNote = (answer, opts) => {
  const cluster = opts?.headers?.["X-Homestead-Cluster"];
  if (cluster && cluster !== FLEET.view?.self && answer && typeof answer === "object") FLEET.from.set(answer, cluster);
};
window.fleetKept = answer => (answer && typeof answer === "object" && (FLEET.from.get(answer) || "") !== fleetHeld() ? null : answer);
// What dialogs and a host's page keep under one name for the next one, which
// reads its own when there is none.
const fleetKeeps = (on, key) => {
  let kept = on[key];
  Object.defineProperty(on, key, { configurable: true, enumerable: true, get: () => fleetKept(kept), set: answer => { kept = answer; } });
};
if (typeof STATE !== "undefined" && STATE.data) ["disks", "network", "storageClasses", "v2"].forEach(key => fleetKeeps(STATE.data, key));
fleetKeeps(window, "__vmCreateOptions");

/* A console cannot send a header, so it names the cluster in its address. */
window.fleetSocketUrl = url => {
  fleetKnown();
  fleetStay();
  const target = fleetHeld();
  if (!target) return url;
  return `${url}${url.includes("?") ? "&" : "?"}hs_cluster=${encodeURIComponent(target)}`;
};

/* A cluster missing from the view of all of them is said once per state (#705):
   one that has not answered yet fills in on a later refresh; one that keeps
   missing, or failed, is said so, with how old the rows still shown are.
   what names them: "rows" on a list, "graph" on the Architecture page. */
const fleetAge = s => (s < 60 ? `${s} s` : `${Math.floor(s / 60)} min`);
window.fleetMissingSentence = (row, what = "rows") => {
  const state = row.state || "not answering";
  const shown = row.age_s == null ? ""
    : `its ${what} shown ${what === "rows" ? "are" : "is"} from ${fleetAge(row.age_s)} ago`;
  if (state === "waiting") return shown ? `${row.name} is slow to respond, so ${shown}.` : `${row.name} has not responded yet. Its ${what} ${what === "rows" ? "appear" : "appears"} when it does.`;
  const why = state === "error" ? `${row.name} could not respond (${row.error || "unknown error"})` : `${row.name} is not responding`;
  return shown ? `${why}, so ${shown}.` : `${why}, so it is missing here.`;
};
window.fleetNoteMissing = header => {
  let rows = [];
  try { rows = JSON.parse(decodeURIComponent(header)); } catch (e) { return; }
  rows.forEach(row => {
    const state = row.state || "not answering";
    const said = `${row.id}:${state}`;
    if (FLEET.missingSaid.has(said)) return;
    FLEET.missingSaid.add(said);
    toast(fleetMissingSentence(row), state === "waiting" ? "" : "warn");
  });
};

// Which cluster a click is about: the row it was made in. What opens from a
// row - a dialog, its confirmation, the row's "…" menu (moved out of the row),
// a suggestion list, the list of free addresses, a download it starts (a link
// clicked by script) - stays with that row's cluster; on a list, a click
// anywhere else (sidebar, phone bar, search, the breadcrumb, the list page's own buttons) is about this cluster again (#598).
const FLEET_FLOATING = "#modal, .askdlg, .actionmenu-portal, .actionmenu-pop, .suggest-pop, #searchResults, .ipam-pop, a[download], #uiTooltip, #toast";
// This cluster's own, on a host's page too: the bell, the job tray, the sidebar
// and what leads to other pages. The next click in the page is its host's again.
const FLEET_ASIDE = "#bell, #jobTray, .side, #bottombar, #crumb, .fleet-menu";
// The hold without a click on a row: a search result's, or a dialog's that the address names. False
// for a cluster that is not known here.
window.fleetHold = id => {
  if (id !== FLEET.view?.self && !fleetMember(id)) return false;
  FLEET.aside = false; FLEET.target = id;
  return true;
};
window.fleetLetGo = () => { FLEET.aside = false; FLEET.target = ""; };
// What follows is about this cluster, with no click on the page to say so: a tapped notification (pwa.js).
window.fleetHere = () => { fleetLetGo(); FLEET.aside = !!fleetPage(); };
// What the open page reads and draws for itself is its own cluster's, also while the hold is set
// aside: `read` says whose it is at once, before it waits for anything.
window.fleetOwnPage = read => { const { aside, own } = FLEET; FLEET.aside = false; FLEET.own = true; try { return read(); } finally { Object.assign(FLEET, { aside, own }); } };
document.addEventListener("click", event => {
  const el = event.target;
  FLEET.answered = null;  // what a person does next is their own
  const owner = el.closest?.(".actionmenu-portal")?.owner;
  const row = el.closest?.("[data-cluster]") || owner?.closest?.("[data-cluster]");
  if (row || !el.closest?.(FLEET_FLOATING)) FLEET.onRow = !!row;
  // On a host's page a click only says whether it is about the page or about this cluster.
  if (fleetPage()) { if (!el.closest?.(FLEET_FLOATING)) FLEET.aside = !!el.closest?.(FLEET_ASIDE); return; }
  if (row) FLEET.target = row.dataset.cluster;
  else if (!el.closest?.(FLEET_FLOATING)) fleetLetGo();
}, true);

/* Rows in the view of all clusters: whose each is. */
const clusterOf = row => (row?.site && fleetAll() ? row.site : null);
window.clusterAttr = row => { const c = clusterOf(row); return c ? ` data-cluster="${esc(c.id)}"` : ""; };
/* A row kept from a cluster's last answer, while it is slow or out of reach,
   says how old it is (#705): the toast says so once, the tag for as long as it lasts. */
window.clusterTag = row => { const c = clusterOf(row); return c ? clusterChip(c) : ""; };
const clusterChip = c => {
  const age = c.age_s == null ? "" : fleetAge(c.age_s);
  const title = `On ${esc(c.name)}${age ? `. This is its last response, from ${age} ago. It has not responded since.` : ""}`;
  return `<span class="tag cluster-tag" title="${title}">${esc(c.name)}${age ? `<span class="cluster-age">· ${age} ago</span>` : ""}</span>`;
};
/* A row that lives on another cluster: this one's own records - image
   updates, say - do not describe it. */
window.remoteRow = row => !!(row?.site && !row.site.self);

async function fleetLoad() {
  try { FLEET.view = await api("/api/fleet", { keep: true }); }
  catch (e) { FLEET.view = null; }
  if (window.renderBreadcrumb) renderBreadcrumb(STATE.view, STATE.modalDetail);
  return FLEET.view;
}
window.fleetLoad = fleetLoad;

/* ---------------------------------------------------------------- switch */
window.fleetCrumb = () => {
  const view = FLEET.view;
  if (!view?.linked) return "";
  const me = view.members.find(m => m.self);
  const label = fleetAll() ? "All clusters" : me?.name || "This cluster";
  return `<button type="button" class="fleet-switch" onclick="fleetMenu(this)" aria-haspopup="menu" aria-label="Switch cluster">
    ${icon("layers")}<span class="fleet-name">${esc(label)}</span><span class="fleet-caret" aria-hidden="true">▾</span></button>
    <span class="crumbsep" aria-hidden="true">/</span>`;
};

function fleetMenuHtml() {
  const view = FLEET.view || { members: [] };
  // A refresh that failed is said; the clusters shown are the ones last read (#620).
  const unread = FLEET.menuUnread ? `<div class="fleet-via badtext">${FLEET.view ? "The clusters could not be read just now" : "The clusters could not be read"}. ${esc(FLEET.menuUnread)}${FLEET.view ? " · Shown as last read" : ""}</div>` : "";
  const all = fleetAll();
  const item = (checked, onclick, iconName, title, sub, extra = "") => `<button type="button" role="menuitemradio"
    aria-checked="${checked}" class="${checked ? "on" : ""}" onclick="${onclick}">${iconName}
    <span class="fleet-item"><b>${esc(title)}</b><span>${sub}</span></span>${extra}</button>`;
  const dot = m => `<span class="fleet-dot ${fleetDot(m)}" aria-hidden="true"></span>`;
  return `${unread}${view.via ? `<div class="fleet-via">Through ${esc(view.via)}</div>` : ""}
    ${item(all, "fleetShowAll()", `<span class="fleet-dot all" aria-hidden="true"></span>`, "All clusters",
      FLEET.view ? `${view.members.length} together` : FLEET.menuUnread ? "Not read" : "Reading…")}
    <div class="fleet-sep"></div>
    ${view.members.map(m => item(!all && m.self, `fleetSwitch(${jsq(m.id)})`, dot(m), m.name,
      esc(m.self ? `This cluster · v${m.version}` : fleetAnswer(m)))).join("")}
    <div class="fleet-sep"></div>
    <button type="button" data-need="admin" onclick="fleetMenuClose();fleetLink()">${icon("plus")}<span class="fleet-item"><b>Link a cluster</b></span></button>
    <button type="button" onclick="fleetOpenSettings()">${icon("gear")}<span class="fleet-item"><b>Manage clusters</b></span></button>`;
}

window.fleetMenuClose = () => {
  $$(".fleet-menu").forEach(menu => menu.remove());
  document.removeEventListener("click", fleetMenuOutside, true);
  document.removeEventListener("keydown", fleetMenuKey, true);
};
function fleetMenuOutside(event) {
  if (!event.target.closest(".fleet-menu, .fleet-switch")) fleetMenuClose();
}
function fleetMenuKey(event) { if (event.key === "Escape") fleetMenuClose(); }

window.fleetMenu = button => {
  if ($(".fleet-menu")) return fleetMenuClose();
  const menu = document.createElement("div");
  menu.className = "fleet-menu";
  menu.setAttribute("role", "menu");
  document.body.appendChild(menu);
  FLEET.menuUnread = "";   // an earlier failure is not said while this read is on its way
  const paint = () => {
    menu.innerHTML = fleetMenuHtml();
    const box = button.getBoundingClientRect();
    menu.style.top = `${Math.round(box.bottom + 6)}px`;
    menu.style.left = `${Math.round(Math.max(8, Math.min(box.left, window.innerWidth - menu.offsetWidth - 8)))}px`;
  };
  paint();
  // What each cluster says now, painted in when it arrives.
  api("/api/fleet", { keep: true }).then(view => { FLEET.view = view; FLEET.menuUnread = ""; if (menu.isConnected) paint(); })
    .catch(e => { FLEET.menuUnread = e.message; if (menu.isConnected) paint(); });
  setTimeout(() => {
    document.addEventListener("click", fleetMenuOutside, true);
    document.addEventListener("keydown", fleetMenuKey, true);
  });
};

window.fleetSwitch = async id => {
  fleetMenuClose();
  setFleetMode("one");
  try {
    await api("/api/fleet/switch", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }) });
    window.location.reload();
  } catch (e) { toast(e.message, "bad"); }
};

window.fleetShowAll = () => {
  fleetMenuClose();
  setFleetMode("all");
  window.location.reload();
};

/* ---------------------------------------------------------------- manage */
/* Linked clusters live in Settings: the switch's "Manage clusters" and the
   Import page both lead there. */
window.fleetOpenSettings = () => {
  fleetMenuClose();
  closeModal();
  // On Settings already, the section is shown without its own load and
  // painted here, so the clusters are read once; it then counts as loaded.
  if (STATE.view === "settings") {
    settingsTab("fleet", false);
    (STATE.settingsLoaded || (STATE.settingsLoaded = new Set())).add("fleet");
    fleetSettingsPaint();
  }
  else { settingsTab("fleet"); go("settings"); }
};

// One line each: the cluster, where it is and what it runs, and its button.
function fleetMembersHtml(view) {
  return view.members.map(m => `<li>
    <span class="fleet-dot ${fleetDot(m)}" aria-hidden="true"></span>
    <div class="fleet-row"><b>${esc(m.name)}</b>${m.self ? ` ${UI.chip("this cluster")}` : ""}${m.compatible === false ? ` ${UI.chip("update needed", "warn")}` : ""}${fleetPlain(m.url) ? ` <span title="Linking, and every key change, sends the clusters' key unencrypted to this address">${UI.chip("plain HTTP", "warn")}</span>` : ""}
      <span class="fleet-sub"${m.self || m.reachable ? "" : ` title="${esc(m.error || "")}"`}><span class="mono">${esc(m.url || "No address")}</span>
        · ${esc(fleetAnswer(m))}</span></div>
    <div class="row nowrap fleet-row-acts"><span class="fleet-out" id="fout_${esc(m.id)}"></span>
    ${m.self ? (view.linked ? UI.button("Leave linked clusters", "fleetLeave()", { attrs: 'data-need="admin"' }) : "")
      : UI.button("Unlink cluster", `fleetUnlink(${jsArg(m.id)},${jsArg(m.name)})`, { attrs: 'data-need="admin"' })}</div></li>`).join("");
}

/* Migration from each cluster: workloads can move from it to another linked
   cluster while its backup storage runs - a move backs their volumes up
   there and restores them where they go. Each cluster's row has one button
   saying whether it is on, which opens everything about it. */
FLEET.transfers = {};
function fleetTransferCall(m, body = null) {
  if (m.self) return api("/api/objectstore/transfers", body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  return api("/api/move/clusters/transfers", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: m.handle, ...(body || {}) }) });
}

function fleetMigrationButton(m, state, unread = "") {
  const on = !!state?.allowed;
  const label = !state ? "Migration" : on ? "Migration on" : "Migration off";
  // Unread is neither on nor off: the button says so rather than "cannot move yet" (#620).
  return `<button type="button" class="btn sm fleet-mig${on ? " on" : ""}" onclick="fleetMigration(${jsq(m.id)})"
    title="${esc(unread ? `Homestead could not read whether apps can move from ${m.name}. ${unread}` : on ? `Apps can move from ${m.name} to another cluster` : `Apps cannot move from ${m.name} yet`)}">
    <span class="fleet-dot ${on ? "ok" : ""}" aria-hidden="true"></span>${esc(label)}</button>`;
}

window.fleetTransfersPaint = () => {
  (FLEET.view?.members || []).forEach(async m => {
    const host = document.getElementById(`fout_${m.id}`);
    if (!host) return;
    if (!m.self && !m.reachable) { host.innerHTML = ""; return; }
    let state = null, unread = "";
    try { state = await fleetTransferCall(m); } catch (e) { state = null; unread = e.message; }
    FLEET.transfers[m.id] = state;
    const now = document.getElementById(`fout_${m.id}`);
    if (now) now.innerHTML = fleetMigrationButton(m, state, unread);
    if (window.applyRole) applyRole();
  });
};

/* Everything about migration from one cluster: on or off, its backup
   storage, and what, if anything, needs fixing. */
window.fleetMigration = async id => {
  const m = (FLEET.view?.members || []).find(x => x.id === id);
  if (!m) return;
  modal(`Migration · ${m.name}`, '<div class="empty"><span class="spin2"></span> Checking its backup storage…</div>', true);
  let state, ready = null;
  try { state = await fleetTransferCall(m); FLEET.transfers[id] = state; }
  catch (e) {
    $("#mbody").innerHTML = UI.callout("bad", `${m.name} could not be reached.`, esc(e.message)) + UI.actions(UI.cancel("Close"));
    return;
  }
  let readyUnread = "";
  if (!m.self) {
    ready = await api("/api/move/clusters/readiness", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: m.handle }) }).catch(e => { readyUnread = e.message; return null; });
    if (ready) (window.__clusterReady ||= {})[m.handle] = ready;
  }
  // An unread check is said, not left out as if there were nothing to check (#620).
  const readyNote = readyUnread ? UI.callout("warn", "Homestead could not check whether this cluster can reach it", esc(readyUnread)) : "";
  if (!$("#mbody")) return;
  const lead = UI.lead(`Apps move from ${esc(m.name)} to linked clusters. Their volumes are backed up to its S3 store and restored at the destination.`);
  const target = ready?.target || {};
  let body;
  if (state.allowed) {
    const problems = [];
    const retryTarget = UI.button("Retry backup target change", `fleetTargetRetry(${jsArg(id)})`, { attrs: 'data-need="admin"' });
    const same = (a, b) => String(a || "").replace(/\/+$/, "") === String(b || "").replace(/\/+$/, "");
    if (["pending", "applying"].includes(state.longhorn?.state)) problems.push(["info", "Longhorn's backup target is changing.",
      `${state.longhorn.detail}. Homestead retries automatically for up to ten minutes, even with this dialog closed.`, retryTarget]);
    else if (state.longhorn?.state === "failed") problems.push(["warn", "Longhorn's backup target needs attention.", state.longhorn.detail, retryTarget]);
    else if (!state.ready && state.volume_problem) problems.push(["bad", "Its backup storage cannot start, because Longhorn has no room for its volume.",
      `Longhorn reports: ${state.volume_problem}. Turn off migration, remove the backup storage under ${m.name}'s Data protection, and turn on migration again with a smaller size.`, ""]);
    else if (!state.ready) problems.push(["warn", "Its backup storage is starting.", "The first start downloads the S3 server, which takes a minute or two.", ""]);
    else if (!state.reachable_off_cluster) problems.push(["warn", "It has no LAN address, so no other cluster can read it.", "",
      m.self ? "" : UI.button("Assign address", `clusterStorage(${jsArg(m.handle)},true,()=>fleetMigration(${jsArg(id)}))`)]);
    else if (ready && target.configured && target.endpoint && state.endpoint && !same(target.endpoint, state.endpoint))
      problems.push(["warn", `${m.name}'s Longhorn backs up to ${target.endpoint}, not to its backup storage at ${state.endpoint}.`,
        "Pointing Longhorn at the store sends the backups for moves where this cluster can read them.",
        retryTarget]);
    else if (state.longhorn?.pointed === false) problems.push(["warn", "Longhorn is not writing to this backup storage.",
      state.longhorn.endpoint ? `Current address: ${state.longhorn.endpoint}` : "", retryTarget]);
    else if (ready && target.configured && !target.answers) problems.push(["warn", `This cluster cannot reach it at ${target.endpoint}.`,
      "It may still be starting. Otherwise, the address is in use or blocked by a firewall.",
      UI.button("Assign another address", `clusterStorage(${jsArg(m.handle)},true,()=>fleetMigration(${jsArg(id)}))`)]);
    else if (ready && !target.configured) problems.push(["warn", `${m.name}'s Longhorn is not pointed at it yet.`, "",
      retryTarget]);
    body = `${lead}
      ${UI.facts([["Migration", "On"], ["Backup storage", `<span class="mono">${esc((state.endpoint || "—").replace(/^https?:\/\//, ""))}</span>`],
        ...(m.self ? [] : [["Reachable from this cluster", ready ? (target.answers ? "Yes" : "No") : readyUnread ? "Not checked" : "—"]]), ["Size", state.size_gb ? `${esc(state.size_gb)} GiB` : "—"]])}
      ${readyNote}
      ${problems.map(([tone, title, detail, fix]) => UI.callout(tone, title, `${detail ? `<p>${esc(detail)}</p>` : ""}${fix}`)).join("")}
      ${state.backups_here ? UI.callout("info", `${m.name}'s Longhorn also backs up to this store.`, "Turning off migration pauses those backups until migration is turned on again.") : ""}
      ${UI.actions(UI.cancel("Close") + UI.button("Turn off migration", `fleetMigrationSet(${jsArg(id)}, false)`, { id: "fm_go", attrs: 'data-need="admin"' }))}`;
  } else if (state.deployed) {
    body = `${lead}
      ${UI.callout("info", "Its backup storage is stopped.", "Turning on migration starts it again unchanged, with its backups.")}
      ${UI.actions(UI.cancel() + UI.button("Turn on migration", `fleetMigrationSet(${jsArg(id)}, true)`, { kind: "pri", id: "fm_go", attrs: 'data-need="admin"' }))}`;
  } else {
    const shared = ready?.shared_vip;
    body = `${lead}
      ${readyNote}
      ${UI.fields(
        UI.field("Size (GiB)", '<input id="fm_size" type="number" min="5" value="100">', { help: "Stores the backups made for moves. Only changes are backed up after the first." }),
        UI.field("Address", `<select id="fm_pick" onchange="$('#fm_ip').hidden = this.value !== '__typed'">
            <option value="__shared">${shared ? `Default virtual IP · ${esc(shared)}` : readyUnread ? "Default virtual IP (not read)" : "Default virtual IP"}</option>
            <option value="__typed">Its own address…</option></select>
          <input id="fm_ip" class="mono" placeholder="192.0.2.243" hidden data-ipam>`,
          { help: "Shared with the cluster's apps, on its own port. Choose its own address only to keep its traffic separate." }),
        UI.field("Port", '<input id="fm_port" type="number" min="1" max="65534" placeholder="9000" class="mono">',
          { help: "The port the store listens on. Choose another if an app already uses 9000. The next port up is its console." }))}
      ${UI.actions(UI.cancel() + UI.button("Turn on migration", `fleetMigrationSet(${jsArg(id)}, true)`, { kind: "pri", id: "fm_go", attrs: 'data-need="admin"' }))}`;
  }
  $("#mbody").innerHTML = `<div class="ui-stack">${body}</div>`;
  if (window.applyRole) applyRole();
};

window.fleetTargetRetry = async id => {
  const m = (FLEET.view?.members || []).find(x => x.id === id);
  if (!m) return;
  if (!m.self) return clusterPointTarget(m.handle, () => fleetMigration(id));
  try {
    const r = await api("/api/objectstore/longhorn", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    toast(r.detail, "ok"); fleetMigration(id);
  } catch (e) { toast(e.message, "bad"); }
};

window.fleetMigrationSet = async (id, allow) => {
  const m = (FLEET.view?.members || []).find(x => x.id === id);
  const state = FLEET.transfers[id] || {};
  if (!allow && !(await ask(`Turn off migration from ${m.name}?${String.fromCharCode(10, 10)}Its backup storage stops. Its volume and the backups on it are kept.`
      + (state.backups_here ? ` Longhorn on ${m.name} also backs up there, so those backups pause until migration is turned on again.` : ""), { title: "Turn off migration", ok: "Turn off migration", danger: true }))) return;
  const pick = $("#fm_pick")?.value || "__shared";
  const address = pick === "__typed" ? ($("#fm_ip")?.value || "").trim() : "";
  if (pick === "__typed" && !address) return toast("Enter the address for its backup storage", "bad");
  const go = $("#fm_go");
  if (go) { go.disabled = true; go.textContent = allow ? "Turning on…" : "Turning off…"; }
  try {
    const r = await fleetTransferCall(m, { allow, size_gb: +($("#fm_size")?.value || 100), lb_ip: address,
      vip_mode: pick === "__shared" ? "shared" : "", port: +($("#fm_port")?.value || 0) || undefined });
    toast(`${m.name}: ${r.detail}`, "ok");
    fleetTransfersPaint();
    if (window.fleetMovesPaint) fleetMovesPaint();
    fleetMigration(id);
  } catch (e) {
    toast(e.message, "bad");
    if (go) { go.disabled = false; go.textContent = allow ? "Turn on migration" : "Turn off migration"; }
  }
};

/* A cluster a move can come from, on one line: whether a move can come
   from it now, and its workloads. */
function moveSourceRow(c) {
  return `<li><span class="fleet-dot" id="msd_${esc(c.name)}" aria-hidden="true"></span>
    <div class="fleet-row"><b>${esc(c.label || c.name)}</b><span class="fleet-sub" id="mss_${esc(c.name)}">Checking…</span></div>
    ${UI.button("Browse apps", `clusterBrowse(${jsArg(c.name)})`)}</li>`;
}

async function moveSourceCheck(c) {
  const dot = document.getElementById(`msd_${c.name}`), text = document.getElementById(`mss_${c.name}`);
  let r = null, error = "";
  try {
    r = await api("/api/move/clusters/readiness", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: c.name }) });
  } catch (e) { error = e.message; }
  if (!text) return;
  (window.__clusterReady ||= {})[c.name] = r;
  const member = (FLEET.view?.members || []).find(m => m.handle === c.name);
  const fix = member ? ` · <a class="linkish" onclick="fleetMigration(${jsq(member.id)})">Migration…</a>`
    : ` · <a class="linkish" data-need="admin" onclick="clusterStorage(${jsq(c.name)})">Set up</a>`;
  const [tone, words] = error ? ["bad", esc(error)]
    : r.version?.compatible === false ? ["warn", esc(r.version.message || "Its release is too far from this one")]
    : r.version?.state === "unreachable" ? ["bad", "Not responding"]
    : r.ready ? ["ok", "Ready for moves"]
    : r.storage?.stopped || !r.storage?.deployed ? ["", `Migration from it is off${fix}`]
    : ["warn", `Its backup storage needs attention${fix}`];
  if (dot) dot.className = `fleet-dot ${tone}`;
  text.innerHTML = words;
  if (window.applyRole) applyRole();
}

// Clusters added for moves with a stored account, before linking existed.
function fleetLegacyHtml(rows) {
  return rows.map(r => `<li>
    <span class="fleet-dot" aria-hidden="true"></span>
    <div class="fleet-row"><b>${esc(r.name)}</b>
      ${!r.linked_as && fleetPlain(r.url) ? ` <span title="Each new session signs in there with the stored admin password, over plain HTTP">${UI.chip("password sent unencrypted", "warn")}</span>` : ""}
      <span class="fleet-sub">${r.linked_as ? `Linked as ${esc(r.linked_as.name)}` : `<span class="mono">${esc(r.user)}@${esc(r.url)}</span>`}</span></div>
    <div class="row nowrap">${UI.button("Forget cluster", `fleetForgetLegacy(${jsArg(r.name)})`, { attrs: 'data-need="admin"' })}
      ${UI.button(r.linked_as ? "Use link" : "Link cluster", `fleetLinkLegacy(${jsArg(r.name)})`, { kind: "pri", attrs: 'data-need="admin"' })}</div></li>`).join("");
}

window.fleetSettingsPaint = async () => {
  const host = $("#fleetCard");
  if (!host) return;
  fleetMovesPaint();
  // Each read that failed is said with its error; nothing is offered for saving over what was not read (#620).
  const [read, legacyRead] = await Promise.all([api("/api/fleet").catch(e => ({ unread: e.message })),
    api("/api/fleet/legacy").catch(e => ({ unread: e.message }))]);
  const view = read.unread ? null : read, legacy = legacyRead.unread ? [] : legacyRead;
  FLEET.legacy = legacy;
  if (!$("#fleetCard")) return;
  if (view) FLEET.view = view;
  const all = fleetMode() === "all";
  const mode = (value, label) => `<button type="button" class="${(value === "all") === all ? "on" : ""}" aria-pressed="${(value === "all") === all}"
    onclick="fleetSetMode(${jsq(value)})">${label}</button>`;
  host.innerHTML = `${UI.moduleHeader(`Linked clusters`, `Other Homesteads managed from this one, even when only this one can be reached from outside.`, `${UI.button("Link a cluster", "fleetLink()", { kind: "pri", attrs: 'data-need="admin"' })}`)}
    ${view?.notice ? UI.callout("warn", view.notice.title, `<p>${esc(view.notice.detail)}</p>`) : ""}
    ${view ? `<ul class="fleet-list">${fleetMembersHtml(view)}</ul>` : UI.callout("bad", "The linked clusters could not be read", esc(read.unread))
      + UI.button("Try again", "fleetSettingsPaint()")}
    ${view?.linked ? UI.section("Display", `<div class="seg fleet-mode" role="group" aria-label="How linked clusters are shown">
        ${mode("one", "One cluster at a time")}${mode("all", "All clusters together")}</div>
      <p class="ui-help">${all
        ? "Containers, Virtual machines, Hosts and Volumes list every cluster, and each row is tagged with its cluster. The switch at the start of the top bar still opens a single cluster."
        : "The switch at the start of the top bar opens any cluster listed here, with the same account and role. Its All clusters option shows them together."}</p>`) : ""}
    ${legacyRead.unread ? UI.section("Added before linking", UI.callout("bad", "The clusters added before linking could not be read", esc(legacyRead.unread))) : ""}
    ${legacy.length ? UI.section("Added before linking", `<p class="ui-help">Added on the Import page for moves, with an account stored here.
      Link each one to manage it from here too. Its password is then deleted, and moves already made keep working.</p>
      <ul class="fleet-list">${fleetLegacyHtml(legacy)}</ul>`) : ""}
    ${!view ? "" : UI.section("Address for other clusters", UI.field("Address",
      `<div class="fleet-address"><input id="fleetAddress" value="${esc(view?.address || view?.suggested_address || "")}" placeholder="http://192.0.2.242:8088">
      ${UI.button("Save address", "fleetSaveAddress()", { attrs: 'data-need="admin"' })}</div>`,
      { help: "This Homestead's LAN address and port. Linked clusters use it to relay pages and consoles to this one." }))}
    ${UI.more("How linking works", `<p>Linked Homesteads share a key that signs every request between them. No password is
      stored. The admin account requested when linking is used only once. A person signed in to one cluster keeps
      the same role on the others, and each cluster applies its own rules to that role.</p>
      <p>Unlinking a cluster gives the rest a new key, so the one that left can no longer act for them.</p>`)}`;
  fleetTransfersPaint();
};

/* Moving workloads here from another cluster: the moves under way, and for
   each cluster whether a move can come from it - its release, and backup
   storage over there that this cluster can reach - and its workloads. */
window.fleetMovesPaint = async () => {
  const host = $("#fleetMovesCard");
  if (!host) return;
  let unread = "", clustersUnread = "";
  const [moves, clusters, holds] = await Promise.all([api("/api/move/moves").catch(e => { unread = e.message; return []; }),
    api("/api/move/clusters").catch(e => { clustersUnread = e.message; return []; }),
    // Admin's only; anyone else is simply not shown them.
    window.can?.("admin") ? api("/api/move/holds").catch(e => ({ error: e.message })) : null]);
  if (!$("#fleetMovesCard")) return;
  const held = holds && (holds.error || holds.holds?.length || holds.leftovers?.length);
  host.hidden = !unread && !clustersUnread && !moves.length && !clusters.length && !held;
  host.innerHTML = `${UI.moduleHeader(`Moving apps and VMs`, `Move containers and VMs to this cluster from another cluster. A cluster's <b>Migration</b> button above allows apps to move from it.`, `${moves.some(m => ["succeeded", "cancelled"].includes(m.status)) ? UI.button("Clear finished", "moveDismiss()", { attrs: 'data-need="admin"' }) : ""}`)}
    <div id="movesList">${unread ? movesUnreadHtml(unread) : moves.length ? movesHtml(moves) : ""}</div>
    ${clustersUnread ? UI.callout("bad", "The clusters that apps can move from could not be read", esc(clustersUnread)) + UI.button("Try again", "fleetMovesPaint()") : ""}
    ${clusters.length ? `<ul class="fleet-list move-sources">${clusters.map(moveSourceRow).join("")}</ul>` : ""}
    ${held ? `<div id="moveHolds">${moveHoldsHtml(holds)}</div>` : ""}`;
  if (window.applyRole) applyRole();
  // Each check waits on the other Homestead answering, so after the card is up.
  clusters.forEach(moveSourceCheck);
  // A move running is followed from 4 s on, by the moves' page poll (views-lifecycle-import.js).
  movesFollow(moves.some(m => m.status === "running"));
  fleetPendingMove();
};

window.fleetSetMode = mode => {
  setFleetMode(mode);
  STATE.data.wl = STATE.data.vms = STATE.data.nodes = STATE.data.vols = null;
  if (window.renderBreadcrumb) renderBreadcrumb(STATE.view, STATE.modalDetail);
  fleetSettingsPaint();
};

async function fleetRefreshAfter() {
  await fleetLoad();
  if ($("#fleetCard")) fleetSettingsPaint();
}

window.fleetLinkLegacy = async name => {
  const row = (FLEET.legacy || []).find(r => r.name === name);
  // Using a link already made sends no password; only a new link does.
  if (row && !row.linked_as && fleetPlain(row.url) && !(await ask(`${name} uses a plain http:// address.${String.fromCharCode(10, 10)}Linking sends its admin password and then the clusters' shared key there unencrypted, so anyone on that network path could read them. Link it at an https:// address if it has one.`,
    { title: "Link over plain HTTP", ok: "Send them unencrypted", danger: true }))) return;
  try {
    const result = await api("/api/fleet/link-legacy", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, own_url: FLEET.view?.address || "", plain_ok: !!(row && fleetPlain(row.url)) }) });
    toast(`${name} is linked as ${result.member?.name || name}`, "ok");
    await fleetRefreshAfter();
  } catch (e) { toast(e.message, "bad"); }
};

window.fleetForgetLegacy = async name => {
  if (!(await ask(`Forget ${name}?${String.fromCharCode(10, 10)}Its stored account is deleted. Nothing on that cluster changes.`, { title: "Forget cluster", ok: "Forget cluster", danger: true }))) return;
  try {
    await api("/api/move/clusters/remove", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }) });
    toast(`${name} forgotten`, "ok");
    await fleetRefreshAfter();
  } catch (e) { toast(e.message, "bad"); }
};

window.fleetLink = () => {
  const suggested = FLEET.view?.address || FLEET.view?.suggested_address || "";
  const open = $("#modal") && !$("#modal").classList.contains("hidden");
  (open ? childModal : modal)("Link a cluster", `<div class="ui-stack">
    ${UI.lead("Links another Homestead to this one and to every cluster already linked here. It must not be linked to other clusters yet.")}
    ${UI.fields(
      UI.field("Its address", '<input id="fl_url" placeholder="http://192.0.2.250:8088" autocomplete="off" oninput="fleetPlainShow()">', { wide: true,
        help: "The address used to open it in a browser on the LAN, including the port." }),
      UI.field("Admin username there", '<input id="fl_user" placeholder="admin" autocomplete="off">'),
      UI.field("Password there", '<input id="fl_pass" type="password" autocomplete="new-password">'),
      UI.field("This Homestead's address", `<input id="fl_own" value="${esc(suggested)}" autocomplete="off" oninput="fleetPlainShow()">`, { wide: true,
        help: "How that cluster reaches this one." }))}
    <label class="switch" id="fl_plain_row" hidden><input type="checkbox" id="fl_plain"> <span>Send the admin password and the cluster key unencrypted. An address here is plain http://, so anyone on that network path could read them.</span></label>
    ${UI.more("What is stored", "<p>The password is used once to sign in and exchange a shared key, and is not stored. After that, the clusters sign their requests to each other with that key.</p>")}
    ${UI.actions((open ? UI.button("Back", "modalBack()", { attrs: 'data-dialog-dismiss="true"' }) : UI.cancel()) + UI.button("Link cluster", "fleetLinkSave()", { kind: "pri", id: "fl_go" }))}
  </div>`);
  setTimeout(() => { fleetPlainShow(); $("#fl_url")?.focus(); }, 30);
};

// Either way the key crosses unencrypted: there to that cluster, and back here from it.
const fleetLinkPlain = () => fleetPlain($("#fl_url")?.value) || fleetPlain($("#fl_own")?.value);
window.fleetPlainShow = () => { const row = $("#fl_plain_row"); if (row) row.hidden = !fleetLinkPlain(); };

window.fleetLinkSave = async () => {
  const body = { url: $("#fl_url").value.trim(), username: $("#fl_user").value.trim(),
    password: $("#fl_pass").value, own_url: $("#fl_own").value.trim(), plain_ok: false };
  if (!body.url || !body.username || !body.password) return toast("Enter its address, and an admin username and password for it", "bad");
  if (fleetLinkPlain() && !$("#fl_plain")?.checked) {
    fleetPlainShow();
    return toast("An address uses plain http://. Tick the box to send the password and key unencrypted, or use https://.", "bad");
  }
  body.plain_ok = fleetLinkPlain();
  const go = $("#fl_go");
  if (go) { go.disabled = true; go.textContent = "Linking…"; }
  try {
    const result = await api("/api/fleet/join", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body) });
    toast(`${result.member?.name || "The cluster"} is linked${result.missed?.length ? `. ${plural(result.missed.length, "other cluster")} are updated when they respond.` : ""}`, "ok");
    closeModal();
    await fleetRefreshAfter();
  } catch (e) {
    toast(e.message, "bad");
    if (go) { go.disabled = false; go.textContent = "Link cluster"; }
  }
};

// Who gets a new key at a plain http:// address, said before Unlink or Leave sends it.
function fleetPlainKeyNote(leaving) {
  const plain = (FLEET.view?.members || []).filter(m => !m.self && m.id !== leaving && fleetPlain(m.url));
  return plain.length ? `${String.fromCharCode(10, 10)}The new key is sent unencrypted to ${plain.map(m => `${m.name} (${m.url})`).join(", ")}, which uses plain http://, so anyone on that network path could read it.` : "";
}

window.fleetUnlink = async (id, name) => {
  const plain = fleetPlainKeyNote(id);
  if (!(await ask(`Unlink ${name}?${String.fromCharCode(10, 10)}It keeps running as it is. The linked clusters get a new key, so ${name} can no longer act for them.${plain}`, { title: "Unlink cluster", ok: "Unlink cluster", danger: true }))) return;
  try {
    const result = await api("/api/fleet/remove", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id, plain_ok: !!plain }) });
    toast(result.told ? `${name} is unlinked` : `${name} is unlinked here. It did not respond, so it still lists the other clusters until it does.`, result.told ? "ok" : "warn");
    await fleetRefreshAfter();
  } catch (e) { toast(e.message, "bad"); }
};

window.fleetLeave = async () => {
  const plain = fleetPlainKeyNote("");
  if (!(await ask("Stop linking this Homestead to the others?" + String.fromCharCode(10, 10) + "The others stay linked to each other, under a new key." + plain, { title: "Leave linked clusters", ok: "Stop linking", danger: true }))) return;
  try {
    await api("/api/fleet/leave", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ plain_ok: !!plain }) });
    setFleetMode("one");
    toast("This Homestead is no longer linked", "ok");
    await fleetRefreshAfter();
  } catch (e) { toast(e.message, "bad"); }
};

window.fleetSaveAddress = async () => {
  try {
    const result = await api("/api/fleet/address", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: $("#fleetAddress").value.trim() }) });
    toast(result.missed?.length ? `Saved. ${plural(result.missed.length, "cluster")} are updated when they respond.` : "Saved", "ok");
  } catch (e) { toast(e.message, "bad"); }
};

/* ---------------------------------------------------------------- moving */
/* Moves are started by the cluster a workload goes to, so "move to" opens
   that cluster at its review of this workload. */
window.moveToCluster = (kind, name, sourceHandle = "", transferMode = "move", sourceNamespace = "") => {
  const view = FLEET.view;
  const me = view?.members.find(m => m.self);
  const from = sourceHandle || me?.handle || "";
  const choices = (view?.members || []).filter(m => m.handle !== from);
  if (!choices.length) return fleetLink();
  const verb = transferMode === "copy" ? "Copy" : "Move";
  modal(`${verb} to cluster · ${name}`, `<div class="ui-stack">
    ${UI.lead(`Choose the destination, then review the ${verb.toLowerCase()} there. Nothing stops until it is confirmed.`)}
    <div class="fleet-pick">${choices.map(m => `<button type="button" class="btn" ${m.reachable ? "" : "disabled"}
      onclick="moveToClusterGo(${jsq(m.id)},${jsq(from)},${jsq(kind)},${jsq(name)},${jsq(transferMode)},${jsq(sourceNamespace)})">
      <span class="fleet-dot ${fleetDot(m, false)}"></span><b>${esc(m.name)}</b>
      <span class="dim xs">${esc(fleetAnswer(m))}</span></button>`).join("")}</div>
    ${UI.actions(UI.cancel())}</div>`, false, "operation-review");
};

window.moveToClusterGo = async (id, from, kind, name, transferMode = "move", sourceNamespace = "") => {
  try {
    if (transferMode === "copy") {
      const hello = await api("/api/move/hello", { headers: { "X-Homestead-Cluster": id } });
      if (!hello.capabilities?.includes("copy-destination")) {
        return toast("Update Homestead on the destination before copying. Its version supports only moves.", "bad");
      }
    }
    setFleetMode("one");
    await api("/api/fleet/switch", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }) });
    try { localStorage.setItem("homestead.settings.tab", "fleet"); } catch (e) { /* the page still opens */ }
    window.location.href = HomesteadRouter.urlFor("settings", { move: `${from}:${kind}:${name}`, transfer_mode: transferMode,
      source_namespace: sourceNamespace });
  } catch (e) { toast(e.message, "bad"); }
};

/* Arriving from "move to": open the review the other cluster asked for. */
window.fleetPendingMove = () => {
  const query = new URLSearchParams(window.location.search);
  const wanted = query.get("move");
  if (!wanted) return;
  window.history.replaceState(window.history.state, "", window.location.pathname);
  const [cluster, kind, ...rest] = wanted.split(":");
  const name = rest.join(":");
  // With no dialog open, the review opens on its own and Cancel closes it.
  if (cluster && kind && name && window.moveReview) moveReview(cluster, kind, name,
    query.get("transfer_mode") === "copy" ? "copy" : "move", query.get("source_namespace") || "");
};
