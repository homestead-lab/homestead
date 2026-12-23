/* Homestead core: the configurable hardware list. A classic script, loaded right after core.js (#911). */
/* ---------------- configurable hardware ---------------- */
/* Each cluster has its own list (#1905): this one's, and that of a linked
   cluster once a dialog or a host's page of it has read it. `site` is a row's
   own cluster; without one it is the held row's, or this one. */
const hardwareCluster = site => (site ? (site.self ? "" : site.id) : window.fleetHeld?.() || "");
const hardwareKept = cluster => (cluster ? STATE.data.linkedHardware?.[cluster] : STATE.data.hardwareFeatures);
function hardwareKeep(cluster, list) {
  if (cluster) (STATE.data.linkedHardware ||= {})[cluster] = list; else STATE.data.hardwareFeatures = list;
}
async function loadHardwareFeatures(force = false, opts = {}) {
  const cluster = opts.home ? "" : hardwareCluster();
  if (!force && Array.isArray(hardwareKept(cluster))) return hardwareKept(cluster);
  const list = await api("/api/hardware/features", opts);
  hardwareKeep(cluster, list);
  return list;
}
// A page's rows are drawn before a linked cluster's list was read: this one's then.
const hardwareFeatures = site => hardwareKept(hardwareCluster(site)) || STATE.data.hardwareFeatures || [];
function hardwareDef(id, site) {
  return hardwareFeatures(site).find(x => x.id === id) ||
    { id, name: id.replace(/[_-]+/g, " "), host_path: "" };
}
const hardwareName = id => hardwareDef(id).name;
const hardwareTags = (ids, site) => (ids || []).map(id => {
  const f = hardwareDef(id, site);
  return UI.chip(f.name, "hw", { tip: f.host_path || "Configured hardware feature" });
}).join(" "); // a space, as .tag's margin gave, where the row has no gap
function hardwareChoices(cls, selected = []) {
  const chosen = new Set(selected || []);
  const nodes = window.fleetHosts?.() || STATE.data.nodes || STATE.data.ov?.nodes || [];
  const choices = hardwareFeatures().map(f => {
    const hosts = nodes.filter(n => (n.hardware || {})[f.id]).map(n => n.name);
    return `<label class="switch hwchoice">
    <input type="checkbox" class="${esc(cls)}" data-hwid="${esc(f.id)}" ${chosen.has(f.id) ? "checked" : ""}>
    <span><b>${esc(f.name)}</b>${f.builtin ? ` ${UI.chip("built in", "neutral")}` : ""}
    ${UI.chip(`${f.host_path} → ${f.container_path || f.host_path}`, "hw")}
    ${f.usb_ids?.length ? `<span class="dim xs"> USB ${esc(f.usb_ids.join(", "))}</span>` : ""}
    <span class="dim xs hw-hosts">${hosts.length ? `${hosts.length} host${hosts.length === 1 ? "" : "s"}: ${esc(hosts.map(x => x.replace("harvester-", "")).join(", "))}` : "no eligible host detected"}</span></span></label>`;
  }).join("");
  return choices + `<button class="btn sm hw-manage" type="button" onclick="openHardwareManager(${jsq(cls)})">Browse host devices / add mapping</button>`;
}
const selectedHardware = cls => $$(`.${cls}:checked`).map(x => x.dataset.hwid);
window.openHardwareManager = cls => {
  if ($("#mtitle").textContent !== "Hardware features") {
    // Coming back, the editor's choices are redrawn: a feature may have been added.
    const selected = selectedHardware(cls);
    pushModal(() => {
      const host = $("#mbody .hwchoices");
      if (host) host.innerHTML = hardwareChoices(cls, selected);
    });
  }
  hardwareFeatureSettings();
};

// Node only (tests): the same names, for require(). The browser has no `module`.
if (typeof module === "object" && module.exports) module.exports = {
  hardwareCluster, hardwareKept, hardwareKeep, loadHardwareFeatures, hardwareFeatures, hardwareDef, hardwareName, hardwareTags, hardwareChoices, selectedHardware
};
