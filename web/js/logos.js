/* Logos for apps that are already running, picked from the app store.

   wlLogo opens the picker for one app; the edit dialog's Find button shows the
   same tiles under its logo field; logoFixup lists every app with no logo and
   its best guess. A logo that matches the app's own image comes first: that is
   the same software, so nearly always the right picture. Saving changes only
   the Deployment's annotations, so nothing restarts.

   vmLogo is the same picker for a VM: the operating systems Homestead has a
   logo for come first (web/assets/os-*.svg), the one the VM reports marked,
   then the app store. A VM with no logo of its own shows its OS's. */
const LOGO = { kind: "workload", ns: "", name: "", tiles: [], chosen: -1, timer: 0, field: "", seq: 0, back: null, missing: [], os: "" };

const OS_NAMES = { ubuntu: "Ubuntu", debian: "Debian", rockylinux: "Rocky Linux", almalinux: "AlmaLinux", centos: "CentOS",
  redhat: "Red Hat", opensuse: "openSUSE", suse: "SUSE", archlinux: "Arch Linux", alpinelinux: "Alpine Linux", linuxmint: "Linux Mint",
  kalilinux: "Kali Linux", nixos: "NixOS", freebsd: "FreeBSD", openbsd: "OpenBSD", truenas: "TrueNAS", homeassistant: "Home Assistant",
  proxmox: "Proxmox", opnsense: "OPNsense", pfsense: "pfSense", gentoo: "Gentoo", manjaro: "Manjaro", popos: "Pop!_OS",
  talos: "Talos", k3s: "k3s", unraid: "Unraid", elementary: "elementary OS", zorin: "Zorin OS", kubernetes: "Kubernetes",
  android: "Android", windows: "Windows", linux: "Linux" };
const osLogoUrl = key => `/assets/os-${key}.svg`;

const logoQuery = (ns, name, q) =>
  `/api/logos?ns=${encodeURIComponent(ns)}&name=${encodeURIComponent(name)}${LOGO.kind === "vm" ? "&kind=vm" : ""}${q === null ? "" : `&q=${encodeURIComponent(q)}`}`;

// How a logo was found: label, tone, tip.
const LOGO_MATCH = {
  chart: ["its chart", "ok", "The logo its own Helm chart names"],
  image: ["image match", "ok", "This app store entry uses the same image as the app"],
  "its-os": ["its OS", "ok", "What the VM reports it runs"],
  os: ["OS", "neutral", ""],
};
const logoMatchOf = match => Object.hasOwn(LOGO_MATCH, match) ? LOGO_MATCH[match] : ["name", "neutral", ""];
// Inside a picker tile (a button) the chip takes no tip, so the tile stays one Tab stop; the tile carries it.
const logoMatchTag = (match, { tipped = true } = {}) => {
  const [label, tone, tip] = logoMatchOf(match);
  return UI.chip(label, tone, { size: "slim", tip: tipped ? tip : "" });
};

/* The OS tiles for a VM's picker: its own first, then those the search names. */
function logoOsTiles(q) {
  const term = String(q ?? "").trim().toLowerCase();
  return Object.entries(OS_NAMES)
    .filter(([key, name]) => key === LOGO.os || q === null || !term || name.toLowerCase().includes(term) || key.includes(term))
    .sort(([a], [b]) => (b === LOGO.os) - (a === LOGO.os))
    .map(([key, name]) => ({ name, icon: osLogoUrl(key), os: key, match: key === LOGO.os ? "its-os" : "os" }));
}

function logoTilesHtml(tiles, chosen, onpick) {
  if (!tiles.length) return '<div class="empty">Nothing in the app store matches. Try another name, or paste a URL.</div>';
  return `<div class="logo-tiles" role="listbox" aria-label="Logos">${tiles.map((t, i) => `<button type="button" role="option"
    class="logo-tile${i === chosen ? " on" : ""}" aria-selected="${i === chosen}"${logoMatchOf(t.match)[2] ? ` title="${esc(logoMatchOf(t.match)[2])}"` : ""} onclick="${onpick}(${i})">
    ${appAvatar(t.name, t.icon, t.os ? "av-logo os-logo" : "av-logo", { remote: true })}<span class="logo-name">${esc(t.name)}</span>${t.match === "os" ? "" : logoMatchTag(t.match, { tipped: false })}</button>`).join("")}</div>`;
}

async function logoLoad(q, paintTo, onpick) {
  const seq = ++LOGO.seq;
  $(paintTo).innerHTML = '<div class="empty"><span class="spin2"></span> Searching the app store…</div>';
  try {
    const found = await api(logoQuery(LOGO.ns, LOGO.name, q));
    if (seq !== LOGO.seq || !$(paintTo)) return;
    LOGO.tiles = [...(LOGO.kind === "vm" ? logoOsTiles(q) : []), ...(found.tiles || [])];
    LOGO.chosen = ["chart", "image", "its-os"].includes(LOGO.tiles[0]?.match) && q === null ? 0 : -1;
    $(paintTo).innerHTML = logoTilesHtml(LOGO.tiles, LOGO.chosen, onpick);
  } catch (e) {
    if (seq === LOGO.seq && $(paintTo)) $(paintTo).innerHTML = UI.callout("bad", "The app store could not be searched", esc(e.message));
  }
  logoSyncSave();
}

function logoSyncSave() {
  const go = $("#lg_go");
  if (go) go.disabled = LOGO.chosen < 0 && !($("#lg_url")?.value || "").trim();
}

/* Remove is offered for a logo that is shown or on its way: one being copied into the cache, or whose
   file is being fetched back, shows initials for now but is still set (#1211). A logo that could not be
   copied reports has_logo false and is offered under Find logos instead, where a new one replaces it. */
window.logoRemovable = w => !!(w.icon || w.has_logo);

/* One app: the picker as its own dialog. back reopens what sent you here. */
window.wlLogo = (ns, name, back = null) => {
  // Identically named apps can have different logos on linked clusters.
  const site = window.fleetAll?.() && fleetTarget();
  const w = (STATE.data.wl || []).find(x => x.ns === ns && x.name === name &&
    (!site || x.site?.id === site)) || {};
  Object.assign(LOGO, { kind: "workload", ns, name, tiles: [], chosen: -1, back, os: "" });
  logoDialog(name, "Pick a logo from the app store. Homestead keeps a copy. Nothing restarts.",
    logoRemovable(w) ? UI.button("Remove logo", "logoSave(true)", { attrs: 'data-need="operator"' }) : "");
};

/* One VM: its OS's logo, another OS's, or one from the app store. */
window.vmLogo = (ns, name, back = null) => {
  const v = (STATE.data.vms || []).find(x => x.ns === ns && x.name === name) || {};
  Object.assign(LOGO, { kind: "vm", ns, name, tiles: [], chosen: -1, back, os: v.os_logo || "" });
  logoDialog(name, "Pick its OS logo, or one from the app store. Without one, it shows the logo of the OS it reports. Nothing restarts.",
    v.has_logo || v.logo_os_set ? UI.button("Use its OS's logo", "logoSave(true)", { attrs: 'data-need="operator"' }) : "", "");
};

function logoDialog(name, lead, removeButton, search = name) {
  modal(`Logo · ${name}`, `<div class="ui-stack">
    ${UI.lead(esc(lead))}
    <div class="f"><label for="lg_q">${LOGO.kind === "vm" ? "Search" : "Search the app store"}</label><input id="lg_q" type="search" value="${esc(search)}" autocomplete="off"
      oninput="logoSearchSoon()"></div>
    <div id="lg_tiles"></div>
    ${UI.more("Use an address instead", `<div class="f"><label for="lg_url">Image or site address</label><input id="lg_url" type="url" placeholder="https://…/logo.png or https://example.com" oninput="logoSyncSave()">
      <div class="ui-help">A site's own logo is used if it is an SVG or at least 64 px.</div></div>`)}
    ${UI.actions((LOGO.back ? UI.button("Back", "logoBack()", { attrs: 'data-dialog-dismiss="true"' }) : UI.cancel()) + removeButton
      + UI.button("Use this logo", "logoSave()", { kind: "pri", id: "lg_go", disabled: true, attrs: 'data-need="operator"' }))}</div>`);
  logoLoad(null, "#lg_tiles", "logoPick");
}

window.logoSearchSoon = (field = "#lg_q", paintTo = "#lg_tiles", onpick = "logoPick") => {
  clearTimeout(LOGO.timer);
  LOGO.timer = setTimeout(() => logoLoad(($(field)?.value || "").trim(), paintTo, onpick), 300);
};

window.logoPick = i => {
  LOGO.chosen = i;
  $$("#lg_tiles .logo-tile").forEach((b, j) => { b.classList.toggle("on", j === i); b.setAttribute("aria-selected", String(j === i)); });
  logoSyncSave();
};

window.logoBack = () => { const back = LOGO.back; LOGO.back = null; back ? back() : closeModal(); };

async function logoPost(items, kind = "workload") {
  return api(kind === "vm" ? "/api/vms/logo" : "/api/workloads/logo", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ items }) });
}

window.logoSave = async (remove = false) => {
  const url = ($("#lg_url")?.value || "").trim();
  const tile = LOGO.tiles[LOGO.chosen];
  // An OS tile is a choice of OS, kept as its key; anything else is a picture to keep.
  const item = remove ? { icon: "", os: "" } : url ? { icon: url } : tile?.os ? { icon: "", os: tile.os } : { icon: tile?.icon || "" };
  if (!remove && !item.icon && !item.os) return toast("Choose a logo first", "bad");
  const go = $("#lg_go");
  if (go) go.disabled = true;
  try {
    const result = await logoPost([{ ns: LOGO.ns, name: LOGO.name, ...item }], LOGO.kind);
    toast(result.detail, result.ok ? "ok" : "bad");
    if (LOGO.kind === "vm") await refreshVmsAfterLogo(); else await refreshWorkloadsAfterLogo();
    logoBack();
  } catch (e) { toast(e.message, "bad"); if (go) go.disabled = false; }
};

async function refreshVmsAfterLogo() {
  try { await window.viewVMs?.(); } catch (e) { /* the next refresh shows it */ }
}

async function refreshWorkloadsAfterLogo() {
  try { STATE.data.wl = await api("/api/workloads", { home: true }); } catch (e) { /* the next refresh shows it */ }
  if (typeof renderWorkloads === "function" && STATE.view === "workloads") renderWorkloads();
}

/* In the edit dialog: the same tiles under its logo field, filling it in. */
window.logoFindInline = (ns, name, field) => {
  Object.assign(LOGO, { ns, name, field, tiles: [], chosen: -1 });
  const box = $(`#${field}_find`);
  if (!box) return;
  if (box.dataset.open) { box.innerHTML = ""; delete box.dataset.open; return; }
  box.dataset.open = "1";
  box.innerHTML = `<div class="logo-inline"><input id="${field}_q" type="search" aria-label="Search the app store" value="${esc(name)}"
    oninput="logoSearchSoon(${jsq(`#${field}_q`)},${jsq(`#${field}_tiles`)},${jsq("logoPickInline")})"><div id="${field}_tiles"></div></div>`;
  logoLoad(null, `#${field}_tiles`, "logoPickInline");
};

window.logoPickInline = i => {
  const t = LOGO.tiles[i], input = $(`#${LOGO.field}`);
  if (!t || !input) return;
  input.value = t.icon;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  $$(`#${LOGO.field}_tiles .logo-tile`).forEach((b, j) => { b.classList.toggle("on", j === i); b.setAttribute("aria-selected", String(j === i)); });
};

/* Every app with no logo, with a best guess beside each. Image matches are
   ticked; name matches are offered unticked; the rest are chosen one by one. */

window.logoFixup = async () => {
  modal("Apps without a logo", '<div class="empty"><span class="spin2"></span> Matching apps with the app store…</div>');
  let found;
  try { found = await api("/api/logos/missing"); }
  catch (e) {
    // Still loading (503) right after a restart: Try again shortly, as the App Store's own page offers.
    $("#mbody").innerHTML = UI.error(e, { retry: "logoFixup()", dialog: true,
      title: e.body?.loading ? "The app store is still loading" : "The app store could not be read" });
    return;
  }
  LOGO.missing = found.apps || [];
  const rows = LOGO.missing;
  if (!rows.length) { $("#mbody").innerHTML = UI.callout("ok", "Every app has a logo") + UI.actions(UI.cancel("Close")); return; }
  const sure = r => ["image", "chart"].includes(r.suggestion?.match);
  const charts = rows.filter(r => r.suggestion?.match === "chart").length, images = rows.filter(r => r.suggestion?.match === "image").length;
  const named = rows.filter(r => r.suggestion?.match === "name").length, none = rows.length - charts - images - named;
  const parts = [charts && `${charts} from their Helm chart`, images && `${images} match their image`, named && `${named} by name only`, none && `${none} not found`].filter(Boolean);
  $("#mbody").innerHTML = `<div class="ui-stack">
    ${UI.lead(esc(`${rows.length} app${rows.length === 1 ? "" : "s"} have no logo: ${parts.join(", ")}. Tick the ones to use. Matches by chart or image are already ticked.`))}
    <div class="logo-fix">${rows.map((r, i) => {
      const s = r.suggestion;
      return `<div class="logo-fix-row">
        <label class="logo-fix-pick">${s ? `<input type="checkbox" data-i="${i}" ${sure(r) ? "checked" : ""} onchange="logoFixCount()">` : '<span class="logo-fix-nobox" aria-hidden="true"></span>'}
          ${appAvatar(r.name, "")}<span class="logo-fix-name"><b>${esc(r.name)}</b><span class="dim xs mono">${esc(r.images[0] || r.ns)}</span></span></label>
        <span class="logo-fix-guess">${s ? `${appAvatar(s.name, s.icon, "", { remote: true })}<span class="logo-fix-name"><b>${esc(s.name)}</b>${logoMatchTag(s.match)}</span>` : '<span class="dim small">No match</span>'}</span>
        <span class="logo-fix-acts">${UI.button("Choose…", `wlLogo(${jsArg(r.ns)},${jsArg(r.name)},logoFixup)`, { attrs: 'data-need="operator"' })}
          ${UI.button("No logo", `logoSkip(${i})`, { attrs: `data-need="operator" title="Leave ${esc(r.name)} without a logo and stop counting it"` })}</span></div>`;
    }).join("")}</div>
    ${UI.actions(UI.cancel("Close") + UI.button("Use ticked logos", "logoFixApply()", { kind: "pri", id: "lg_fix_go", attrs: 'data-need="operator"' }))}</div>`;
  logoFixCount();
};

window.logoFixCount = () => {
  const n = $$("#mbody .logo-fix input:checked").length, go = $("#lg_fix_go");
  if (go) { go.textContent = n ? `Use ${n} logo${n === 1 ? "" : "s"}` : "Use ticked logos"; go.disabled = !n; }
};

window.logoFixApply = async () => {
  const items = $$("#mbody .logo-fix input:checked").map(box => LOGO.missing[+box.dataset.i])
    .filter(r => r?.suggestion).map(r => ({ ns: r.ns, name: r.name, icon: r.suggestion.icon }));
  if (!items.length) return;
  const go = $("#lg_fix_go");
  if (go) { go.disabled = true; go.textContent = "Saving…"; }
  try {
    const result = await logoPost(items);
    toast(result.detail, result.ok ? "ok" : "bad");
    await refreshWorkloadsAfterLogo();
    logoFixup();
  } catch (e) { toast(e.message, "bad"); logoFixCount(); }
};

window.logoSkip = async i => {
  const r = LOGO.missing[i];
  if (!r) return;
  try {
    const result = await logoPost([{ ns: r.ns, name: r.name, skip: true }]);
    toast(result.detail, result.ok ? "ok" : "bad");
    await refreshWorkloadsAfterLogo();
    logoFixup();
  } catch (e) { toast(e.message, "bad"); }
};

