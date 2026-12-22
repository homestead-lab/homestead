/* Unified storage picker shared by the deployment wizard and the container editor.

   A picker host is any element tagged with data-volume-host and given a context
   through createVolumePicker(). The context supplies the live namespace
   inventory (PVCs, storage classes) and the pod volumes that can be reused, so
   the same rows work while creating a workload and while editing one. */

const VOLUME_KIND_LABELS = {
  "new-rwo": "New single-host volume · RWO",
  "new-rwx": "New shared volume · RWX",
  planned: "A new volume from this form",
  existing: "Existing volume · keeps its data",
  ephemeral: "Temporary storage · emptyDir",
  memory: "Scratch space in memory · RAM",
  shm: "Shared memory · /dev/shm",
  host: "Host folder · advanced",
};
const VOLUME_KINDS = ["new-rwo", "new-rwx", "planned", "existing", "pod", "ephemeral", "memory", "shm", "host"];
const SHM_PATH = "/dev/shm";

const VOLUME_PICKER_DEFAULTS = {
  pvcs: () => [],
  storageClasses: () => [],
  sharedStorageClasses: null,
  classFacts: () => ({}),
  podVolumes: () => [],
  allowPod: () => false,
  kinds: VOLUME_KINDS,
  podLabel: "A volume this app already uses",
  podEmpty: "Choose a volume this app already uses…",
  podUnavailable: "This app has no volumes to share",
  podHelp: "Gives this container a volume that the app already uses.",
  pathLabel: "Path in the container",
  pathPlaceholder: "/config",
  newSourceHelp: "",
  removable: true,
  readOnlyToggle: true,
  // A second "folder in volume" field, for pickers whose path is not
  // already a folder inside the volume.
  folders: true,
  onChange: () => { },
};

function volumeKind(v) {
  if (v.reuse_new) return "planned";
  // A memory volume already mounted at /dev/shm is shared memory, whoever
  // described it: the server reads one back as plain "memory".
  const atShm = String(v.path || "").replace(/\/+$/, "") === SHM_PATH;
  if (v.kind) return v.kind === "memory" && atShm ? "shm" : v.kind;
  if (v.type === "host") return "host";
  if (v.type === "emptyDir") {
    if (String(v.medium || "").toLowerCase() !== "memory") return "ephemeral";
    // /dev/shm is the one RAM mount with a fixed home and a reason of its own.
    return atShm ? "shm" : "memory";
  }
  if (v.type === "pod") return "pod";
  if (v.create === false) return "existing";
  return v.access_mode === "ReadWriteMany" ? "new-rwx" : "new-rwo";
}

function volumeType(kind) {
  return kind === "host" ? "host" : kind === "pod" ? "pod"
    : kind === "ephemeral" || kind === "memory" || kind === "shm" ? "emptyDir" : "pvc";
}

/* Validation runs on plain objects so it can be reused before a save without a
   picker being on screen. */
function volumeRowIssue(v) {
  const path = String((v && v.path) || "").trim();
  if (!path) return "every storage mapping needs a container mount path";
  if (!path.startsWith("/")) return `mount path "${path}" must start with /`;
  // Resolved references carry the creator's ordinary PVC kind for the server;
  // reuse_new only remembers the picker's choice when the form is drawn again.
  const kind = v?.reuse_new && ["new-rwo", "new-rwx"].includes(v.kind) ? v.kind : volumeKind(v || {});
  if (kind === "planned") return `${path} needs a new volume defined in another mapping in this form`;
  if (!["ephemeral", "memory", "shm"].includes(kind) && !String((v && v.source) || "").trim()) {
    return `${path} needs a storage source`;
  }
  if ((kind === "new-rwo" || kind === "new-rwx") &&
      !/^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/.test(String(v.source || "").trim())) {
    return `new volume name for ${path} must use lowercase letters, numbers and dashes`;
  }
  const folder = String((v && v.sub_path) || "").trim();
  if (folder && (folder.startsWith("/") || folder.split("/").includes(".."))) {
    return `the folder for ${path} must be a folder inside its volume, like "config"`;
  }
  return "";
}

/* Where this row's data was before the edit, when the row now points
   somewhere else that data could be copied to: another volume, or another
   folder of the same one. */
function volumeMove(row) {
  const claim = row.dataset.originClaim;
  if (!claim) return "";
  const kind = $(".vk", row).value;
  if (!["existing", "new-rwo", "new-rwx", "planned"].includes(kind)) return "";
  const folder = row.dataset.originFolder || "", now = $(".vsub", row).value.trim().replace(/^\/+|\/+$/g, "");
  if (volumeSourceValue(row) === claim && now === folder) return "";
  return folder ? `${claim}/${folder}` : claim;
}

/* Kinds whose storage can hold several of the app's paths, each in a folder. */
function volumeHasFolders(kind) { return !["ephemeral", "memory", "shm", "host"].includes(kind); }

/* The earlier row that creates the same new volume, if any: this row is then
   another folder in it rather than a volume of its own. */
function sharedVolumeRow(row) {
  const kind = $(".vk", row).value;
  if (!kind.startsWith("new-") && kind !== "planned") return null;
  const name = volumeSourceValue(row);
  if (!name) return null;
  for (const other of $$(".deploy-volume", row.parentNode)) {
    if (other === row) { if (kind === "planned") continue; return null; }
    if ($(".vk", other).value.startsWith("new-") && $(".vs", other).value.trim() === name) return other;
  }
  return null;
}

function volumeListIssue(rows) {
  const seen = new Set();
  for (const row of rows || []) {
    const issue = volumeRowIssue(row);
    if (issue) return issue;
    const path = String(row.path || "").trim().replace(/\/+$/, "") || "/";
    if (seen.has(path)) return `${path} is mounted twice in the same container`;
    seen.add(path);
  }
  return "";
}

/* A class's name with what matters when choosing it: its replica count and
   Longhorn engine. An <option> cannot hold a pill, so the text says it. */
function storageClassLabel(name, facts) {
  const f = facts && facts[name];
  if (!f) return name;
  const bits = [];
  if (f.replicas) bits.push(`${f.replicas}×`);
  if (f.engine) bits.push(`Longhorn ${f.engine.toUpperCase()}`);
  if (f.migratable) bits.push("VM disks");
  return bits.length ? `${name} · ${bits.join(" · ")}` : name;
}
window.storageClassLabel = storageClassLabel;

/* The class a new pod volume starts on: the one asked for, else the first
   that isn't migratable (a migratable class mounts on one host at a time,
   fine for one pod but not for a volume several hosts mount), else the
   cluster's default, else "" - the cluster's own default, when it has no
   classes to list. */
function defaultStorageClass(classes, requested = "", facts = {}) {
  const list = classes || [];
  if (requested && list.includes(requested)) return requested;
  return list.find(name => !(facts || {})[name]?.migratable) || list.find(name => (facts || {})[name]?.default) || list[0] || "";
}
window.defaultStorageClass = defaultStorageClass;

function storageClassOptions(classes, selected, facts) {
  if (!(classes || []).length) return '<option value="" selected>Cluster default</option>';
  return classes.map(sc => `<option value="${esc(sc)}" ${sc === selected ? "selected" : ""}>${esc(storageClassLabel(sc, facts))}</option>`).join("");
}
window.storageClassOptions = storageClassOptions;

function storageClassBadges(facts) {
  if (!facts) return "";
  const badges = [];
  if (facts.replicas) badges.push(UI.chip(`${facts.replicas} cop${facts.replicas === "1" ? "y" : "ies"}`, "neutral"));
  if (facts.engine) badges.push(UI.chip(`Longhorn ${facts.engine.toUpperCase()}`, facts.engine === "v2" ? "info" : "neutral", { tip: facts.engine === "v2"
    ? "Longhorn's V2 data engine (SPDK). It is faster, and needs hugepages and a V2 disk on each host." : "Longhorn's V1 data engine, the default." }));
  badges.push(facts.encrypted ? UI.chip("encrypted", "info") : UI.chip("not encrypted", "neutral"));
  badges.push(facts.expandable ? UI.chip("can grow", "ok") : UI.chip("fixed size", "neutral"));
  if (facts.reclaim === "Retain") badges.push(UI.chip("keeps data on delete", "info"));
  if (facts.migratable) badges.push(UI.chip("VM disk class", "neutral", { tip: "Made for VMs that move while running. Suitable for one app on one host, but not for a volume used on several hosts (RWX)." }));
  if (facts.default) badges.push(UI.chip("default", "ok"));
  return badges.join("");
}
window.storageClassBadges = storageClassBadges;

function claimRisk(claim, ctx) {
  const target = ctx.targetNode ? ctx.targetNode() : "";
  if (!claim.node || (target && claim.node === target)) return "";
  const rwo = !(claim.access_modes || []).includes("ReadWriteMany");
  if (claim.migratable) {
    return ` It is attached on ${claim.node} and its class is made for VMs, so Longhorn tries to move it instead of attaching it here, and that usually fails.`;
  }
  if (rwo) {
    return ` It is a single-host volume attached on ${claim.node}, so it cannot be used here at the same time.`;
  }
  return "";
}
window.claimRisk = claimRisk;

function volumePickerHost(node) { return node.closest("[data-volume-host]"); }

function volumePickerContext(node) {
  const host = volumePickerHost(node);
  return (host && host.__volumeContext) || VOLUME_PICKER_DEFAULTS;
}

function volumeSourceValue(row) {
  const choice = $(".vselect", row);
  return String(choice && choice.style.display !== "none" ? choice.value : $(".vs", row).value).trim();
}

function claimSummary(claim) {
  const parts = [(claim.access_modes || []).map(m => m === "ReadWriteMany" ? "RWX" : m === "ReadWriteOnce" ? "RWO" : m).join("/") || "mode unknown",
    claim.size || "size unknown", claim.status];
  // Bound says nothing about whether a second pod elsewhere can mount it.
  if (claim.robustness && claim.robustness !== "healthy") parts.push(claim.robustness);
  if (claim.node) parts.push(`on ${claim.node}`);
  else if (claim.status === "Bound") parts.push("detached");
  return parts.filter(Boolean).join(" · ");
}
window.claimSummary = claimSummary;

function volumeSourceList(row, kind) {
  const ctx = volumePickerContext(row);
  let values = [];
  if (kind === "existing") values = (ctx.pvcs() || []).map(v => ({ value: v.name,
    label: claimSummary(v) }));
  if (kind === "pod") values = (ctx.podVolumes() || []).map(v => ({ value: v.name,
    label: `${v.kind}${v.source ? ` · ${v.source}` : ""}` }));
  if (kind === "planned") {
    const seen = new Set();
    values = $$(".deploy-volume", row.parentNode).filter(other => other !== row && $(".vk", other).value.startsWith("new-"))
      .flatMap(other => {
        const name = $(".vs", other).value.trim();
        if (!name || seen.has(name)) return [];
        seen.add(name);
        return [{ value: name, label: `${$(".vk", other).value === "new-rwx" ? "RWX" : "RWO"} · created with this app` }];
      });
  }
  const choice = $(".vselect", row), requested = String(choice.value || $(".vs", row).value).trim();
  // A source that is already mounted but missing from the inventory stays
  // selectable, so opening the editor can never silently drop it.
  if (requested && !values.some(v => v.value === requested)) {
    values = [{ value: requested, label: kind === "planned" ? "not defined in this form" : "currently mounted" }, ...values];
  }
  const emptyLabel = kind === "planned" ? "Choose a new volume from another storage row…" : kind === "pod" ? ctx.podEmpty : "Choose an existing volume…";
  const unavailable = kind === "planned" ? "Add a new volume in another storage row first" : kind === "pod" ? ctx.podUnavailable : "No existing volumes in this namespace";
  choice.innerHTML = values.length
    ? `<option value="">${emptyLabel}</option>` + values.map(v => `<option value="${esc(v.value)}">${esc(v.value)} · ${esc(v.label)}</option>`).join("")
    : `<option value="">${unavailable}</option>`;
  choice.disabled = !values.length;
  choice.value = values.some(v => v.value === requested) ? requested : "";
}

function volumeClassList(row, kind) {
  const ctx = volumePickerContext(row), select = $(".vsc", row);
  const all = ctx.storageClasses() || [];
  // Only a non-migratable class can serve ReadWriteMany to a pod.
  const shared = ctx.sharedStorageClasses ? (ctx.sharedStorageClasses() || []) : all;
  const usable = kind === "new-rwx" ? shared : all;
  const wanted = select.value || row.dataset.storageClass || defaultStorageClass(usable, "", ctx.classFacts());
  select.innerHTML = usable.length ? usable.map(name =>
    `<option ${name === wanted ? "selected" : ""}>${esc(name)}</option>`).join("") : '<option value="" selected>Cluster default</option>';
  if (usable.includes(wanted)) select.value = wanted;
  row.dataset.storageClass = select.value;
  return all.length - usable.length;
}

function syncVolumeRow(row) {
  const ctx = volumePickerContext(row), kind = $(".vk", row).value, allowPod = !!ctx.allowPod();
  const podOption = [...$(".vk", row).options].find(o => o.value === "pod");
  if (podOption) podOption.disabled = !allowPod;
  if (kind === "pod" && !allowPod) $(".vk", row).value = (ctx.kinds || VOLUME_KINDS).find(k => k !== "pod") || "existing";
  const actual = $(".vk", row).value, isNew = actual.startsWith("new-");
  const shm = actual === "shm", ram = actual === "memory" || shm;
  // Shared memory only means anything at /dev/shm, so the row fills that in
  // and stops it being typed somewhere it would do nothing.
  const pathInput = $(".vp", row);
  if (shm) pathInput.value = SHM_PATH;
  pathInput.disabled = shm;
  volumeSourceList(row, actual);
  const first = sharedVolumeRow(row);
  const moved = volumeMove(row);
  $(".vcopy", row).style.display = moved ? "flex" : "none";
  if (moved) $(".vcopy-text", row).textContent = `Copy the data from ${moved} (the container stops during the copy, and the original files are kept)`;
  $(".vnew", row).style.display = (isNew && !first) || ram ? "grid" : "none";
  $(".vfolder", row).style.display = ctx.folders !== false && volumeHasFolders(actual) ? "block" : "none";
  $(".vnew", row).classList.toggle("ram", ram);
  const sizeLabel = $(".vsize-label", row);
  if (sizeLabel) sizeLabel.textContent = ram ? "Size MiB" : "Size GiB";
  if (ram && !row.dataset.ramSized) { $(".vz", row).value = shm ? 2048 : 1024; row.dataset.ramSized = "1"; }
  if (!ram && row.dataset.ramSized) { $(".vz", row).value = 5; delete row.dataset.ramSized; }
  const hidden = volumeClassList(row, actual);
  const badges = $(".vclass-badges", row);
  if (badges) {
    const facts = (ctx.classFacts() || {})[$(".vsc", row).value];
    badges.innerHTML = isNew ? storageClassBadges(facts) : "";
    badges.style.display = isNew && badges.innerHTML ? "flex" : "none";
  }
  const source = $(".vs", row), choice = $(".vselect", row), selectable = ["existing", "pod", "planned"].includes(actual);
  $(".vsource", row).style.display = actual === "ephemeral" || ram ? "none" : "block";
  source.style.display = selectable ? "none" : "block";
  choice.style.display = selectable ? "block" : "none";
  source.disabled = actual === "ephemeral" || ram;
  source.placeholder = actual === "host" ? "/mnt/storage or /dev/…" : "new PVC name";
  $(".vsource-label", row).textContent = actual === "host" ? "Host folder" : actual === "pod" ? "App volume" : actual === "planned" ? "New volume in this form" : actual === "existing" ? "Existing volume" : "New volume name";
  const selectedSource = volumeSourceValue(row);
  const selectedPvc = actual === "existing" ? (ctx.pvcs() || []).find(v => v.name === selectedSource) : null;
  const selectedPodVolume = actual === "pod" ? (ctx.podVolumes() || []).find(v => v.name === selectedSource) : null;
  $(".vhelp", row).textContent = first ? `Shares ${selectedSource}, created once with the size and storage class of its first row. Choose a folder here, or leave blank to use the whole volume.`
    : actual === "planned" ? "Choose a new volume added in another storage row. It does not need to exist yet."
    : actual === "new-rwo" ? (ctx.newSourceHelp || "Creates a Longhorn volume for this app, attached to one host at a time.")
    : actual === "new-rwx" ? (ctx.newSourceHelp || "Creates a shared Longhorn volume that several apps can use at once.") +
        (hidden ? ` ${hidden} storage class${hidden === 1 ? " is" : "es are"} hidden, because they create volumes for VMs, which Longhorn cannot give to an app.` : "")
    : actual === "existing" ? selectedPvc ? `${selectedPvc.name}: ${claimSummary(selectedPvc)}. The volume and its data are kept.${claimRisk(selectedPvc, ctx)}` : "Uses an existing volume without creating or deleting it."
    : actual === "pod" ? selectedPodVolume ? `${selectedPodVolume.name}: ${selectedPodVolume.kind}${selectedPodVolume.source ? ` (${selectedPodVolume.source})` : ""}. The same storage is shared with the other container.` : ctx.podHelp
    : shm ? "Kubernetes gives every app 64 MiB of /dev/shm and no way to ask for more, so this mounts a RAM disk over it. Apps that pass frames or buffers between processes, such as Frigate, Chromium and Postgres, need far more than the default. It counts against the host's memory."
    : ram ? "Creates a RAM disk of this size inside the app. It starts empty every time and counts against the host's memory. This is what a tmpfs mount becomes."
    : actual === "ephemeral" ? "Creates temporary storage. Its contents are deleted when the app restarts, which suits a cache or transcoding."
    : "Uses this exact folder on the host. The container can run only on hosts where that folder exists.";
}

function addVolumeRow(host, v = {}) {
  if (!host) return null;
  const ctx = volumePickerContext(host);
  const kinds = ctx.kinds || VOLUME_KINDS;
  const requested = volumeKind(v), kind = kinds.includes(requested) ? requested : kinds[0];
  const d = document.createElement("div"); d.className = "deploy-volume";
  d.dataset.label = v.label || ""; d.dataset.description = v.description || "";
  d.dataset.required = String(!!v.required); d.dataset.templateSource = v.template_source || "";
  d.dataset.role = v.role || ""; d.dataset.volumeName = v.volume_name || "";
  d.dataset.templateOrigin = v.template_origin || "";
  d.dataset.storageClass = v.storage_class || "";
  // Where an existing mount's data lives now, so moving it can bring the data.
  d.dataset.originClaim = (v.origin && v.origin.claim) || "";
  d.dataset.originFolder = (v.origin && v.origin.sub_path) || "";
  const classes = ctx.storageClasses() || [];
  d.innerHTML = `<div class="volume-title"><div><b>${esc(v.label || "Storage")}</b>${v.role ? UI.chip(v.role, "neutral") : ""}${v.required ? ` ${UI.chip("required", "warn")}` : ""}</div>
      ${ctx.removable ? '<button class="iconbtn row-remove" type="button" title="Remove storage" onclick="removeVolumeRow(this)">×</button>' : ""}</div>
    ${v.description ? `<div class="dim small volume-desc">${esc(v.description)}</div>` : ""}
    <div class="deploy-volume-grid">
      <div><label>${esc(ctx.pathLabel)}</label><input class="vp" type="text" value="${esc(v.path || "")}" placeholder="${esc(ctx.pathPlaceholder)}"></div>
      <div><label>Storage type</label><select class="vk">${kinds.map(k =>
        `<option value="${k}" ${k === kind ? "selected" : ""}>${esc(k === "pod" ? ctx.podLabel : VOLUME_KIND_LABELS[k])}</option>`).join("")}</select></div>
      <div class="vsource"><label class="vsource-label">Volume or folder</label><input class="vs" type="text" value="${esc(v.source || "")}"><select class="vselect" aria-label="Volume" style="display:none"></select></div>
      <div class="vfolder"><label title="Use one folder of the volume here, so that several paths can share one volume">Folder in volume</label><input class="vsub" type="text" value="${esc(v.sub_path || "")}" placeholder="whole volume"></div>
      <div class="vnew"><div><label class="vsize-label">Size GiB</label><input class="vz" type="number" min="1" value="${esc(v.size_gb || 5)}"></div>
        <div><label>Storage class</label><select class="vsc">${storageClassOptions(classes, defaultStorageClass(classes, v.storage_class, ctx.classFacts()), ctx.classFacts())}</select></div></div>
    </div>
    <div class="vclass-badges" style="display:none"></div>
    <label class="switch vcopy" style="display:none"><input class="vcopy-on" type="checkbox" checked><span class="vcopy-text"></span></label>
    <div class="volume-foot"><span class="dim small vhelp"></span><label class="switch" ${ctx.readOnlyToggle ? "" : 'style="display:none"'}><input class="vro" type="checkbox" ${v.read_only ? "checked" : ""}>Read-only</label></div>
    ${v.template_source && v.template_source !== v.source ? `<div class="template-source">${esc(v.template_origin || "Unraid")} source: <span class="mono">${esc(v.template_source)}</span> · Choose where it is stored above.</div>` : ""}`;
  d.dataset.newSource = kind.startsWith("new-") ? String(v.source || "").trim() : "";
  host.appendChild(d); syncVolumeRows(host);
  // A row's name decides whether later rows are folders in its volume.
  const sync = event => {
    if (event.target.matches(".vselect")) $(".vs", d).value = event.target.value;
    const name = $(".vs", d).value.trim(), previous = d.dataset.newSource;
    if ($(".vk", d).value.startsWith("new-") && name) {
      if (previous && previous !== name) $$(".deploy-volume", host).forEach(other => {
        if ($(".vk", other).value === "planned" && volumeSourceValue(other) === previous) {
          $(".vs", other).value = name; $(".vselect", other).value = "";
        }
      });
      d.dataset.newSource = name;
    } else if (!$(".vk", d).value.startsWith("new-")) d.dataset.newSource = "";
    syncVolumeRows(host);
  };
  d.addEventListener("input", event => { if (event.target.matches(".vs,.vselect,.vsub,.vz")) sync(event); ctx.onChange(); });
  d.addEventListener("change", event => { if (event.target.matches(".vk,.vs,.vselect,.vsc")) sync(event); ctx.onChange(); });
  return d;
}

function readVolumeRow(row) {
  const chosen = $(".vk", row).value, first = sharedVolumeRow(row), settings = first || row;
  const kind = first ? $(".vk", first).value : chosen, inRam = kind === "memory" || kind === "shm";
  const size = +$(".vz", settings).value || (inRam ? 1024 : 5);
  return { path: kind === "shm" ? SHM_PATH : $(".vp", row).value.trim(), source: volumeSourceValue(row), kind,
    ...(chosen === "planned" ? { reuse_new: true } : {}),
    type: volumeType(kind),
    medium: inRam ? "memory" : "",
    size_limit: inRam ? `${size}Mi` : "",
    create: kind === "new-rwo" || kind === "new-rwx", size_gb: +$(".vz", settings).value || 5,
    storage_class: $(".vsc", settings).value, access_mode: kind === "new-rwx" ? "ReadWriteMany" : "ReadWriteOnce",
    sub_path: volumeHasFolders(kind) ? $(".vsub", row).value.trim().replace(/^\/+|\/+$/g, "") : "",
    read_only: $(".vro", row).checked, label: row.dataset.label || "", description: row.dataset.description || "",
    required: row.dataset.required === "true", template_source: row.dataset.templateSource || "",
    template_origin: row.dataset.templateOrigin || "",
    role: row.dataset.role || "", volume_name: row.dataset.volumeName || "",
    // Unticked, a new volume still says where the path was: it starts empty,
    // but owned as the old location was, or an app that runs as its own user
    // cannot write to it.
    ...(volumeMove(row) && ($(".vcopy-on", row).checked || kind.startsWith("new-"))
      ? { copy_from: { claim: row.dataset.originClaim, sub_path: row.dataset.originFolder || "",
          ...($(".vcopy-on", row).checked ? {} : { data: false }) } } : {}) };
}

function readVolumeRows(host) { return host ? $$(".deploy-volume", host).map(readVolumeRow) : []; }

function renderVolumeRows(host, rows) {
  if (!host) return;
  host.innerHTML = "";
  (rows || []).forEach(v => addVolumeRow(host, v));
}

function syncVolumeRows(host) { if (host) $$(".deploy-volume", host).forEach(syncVolumeRow); }

function createVolumePicker(host, ctx = {}) {
  if (!host) return null;
  host.dataset.volumeHost = "";
  host.__volumeContext = { ...VOLUME_PICKER_DEFAULTS, ...ctx };
  return host;
}

window.removeVolumeRow = button => {
  const row = button.closest(".deploy-volume"), ctx = volumePickerContext(row), host = row.parentNode;
  row.remove(); syncVolumeRows(host); ctx.onChange();
};
window.createVolumePicker = createVolumePicker;
window.addVolumeRow = addVolumeRow;
window.renderVolumeRows = renderVolumeRows;
window.readVolumeRows = readVolumeRows;
window.syncVolumeRows = syncVolumeRows;
window.volumeKind = volumeKind;
window.volumeRowIssue = volumeRowIssue;
window.volumeListIssue = volumeListIssue;
