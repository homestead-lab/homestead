/* What this cluster is - Harvester, or plain k3s / RKE2 / Kubernetes - and
   what it has, so pages that need Longhorn or KubeVirt say so instead of
   failing, and the sidebar only offers what can work. */

const PLATFORM_NEEDS = {
  longhorn: { name: "Longhorn", why: "Longhorn provides volumes, snapshots and backups",
    fix: "Homestead can install it here or under Settings → Hardware and storage. Each host needs open-iscsi and an NFS client (nfs-common) first." },
  kubevirt: { name: "KubeVirt", why: "KubeVirt runs virtual machines",
    fix: "Homestead can install it here or under Settings → Hardware and storage, together with CDI, which fills VM disks from images. The hosts need hardware virtualisation to run VMs at full speed." },
};

async function loadPlatform(force = false) {
  try { STATE.platform = await api(`/api/platform${force ? "?force=1" : ""}`, { keep: true, home: true }); } catch (e) { STATE.platform = null; return; }
  const p = STATE.platform;
  // The sidebar offers what this cluster can do.
  const hide = { vms: !p.kubevirt, protect: !p.longhorn };
  Object.entries(hide).forEach(([view, off]) => { const a = $(`#nav a[data-view="${view}"]`); if (a) a.hidden = off; });
}
window.loadPlatform = loadPlatform;

/* k3s's ServiceLB puts every Service on every node's own address: there is
   no virtual IP to choose, so the forms offer that one choice and say so. */
const nodeAddressesOnly = () => STATE.platform?.load_balancer === "servicelb";
const NODE_ADDRESS_TIP = "k3s's ServiceLB makes every service available on every host's own address, at the chosen LAN port. Each service therefore needs a port that no other service uses. Traefik uses 80 and 443.";
function nodeAddressOption() {
  return `<option value="shared" selected>Every host's own address · k3s ServiceLB</option>`;
}
/* With kube-vip beside it, ServiceLB still puts a Service on the nodes' own
   addresses: offered as well as a virtual IP of its own. */
const nodeAddressBeside = () => !!STATE.platform?.servicelb && STATE.platform?.load_balancer === "kube-vip";
function nodeAddressChoice(selected = false) {
  return nodeAddressBeside() ? `<option value="nodes" ${selected ? "selected" : ""}>Every host's own address · ServiceLB</option>` : "";
}
window.nodeAddressBeside = nodeAddressBeside;
window.nodeAddressesOnly = nodeAddressesOnly;

/* true (and the page says why) when this cluster lacks what a page needs. */
function platformLacks(need, title) {
  const p = STATE.platform;
  if (!p || p[need] !== false) return false;
  const info = PLATFORM_NEEDS[need];
  paint(`${UI.pageHeader(`${esc(title)}`, `${esc(platformName(p))} · ${esc(info.name)} is not installed`, ``)}
    <div class="empty platform-missing"><b>This page needs ${esc(info.name)}</b>, because ${esc(info.why)}.
      <p class="dim small" style="max-width:560px;margin:10px auto 0">${esc(info.fix)}</p>
      ${can("admin") && p.helm_controller ? `<div class="row" style="justify-content:center;margin-top:12px">
        <button class="btn pri" onclick="addonInstall(${jsq(need)})">Install ${esc(info.name)}</button></div>` : ""}</div>`);
  return true;
}
window.platformLacks = platformLacks;

function platformName(p) {
  return { harvester: "Harvester", k3s: "k3s", rke2: "RKE2", kubernetes: "Kubernetes" }[p?.distribution] || "Kubernetes";
}
window.platformName = platformName;

/* ---------- add-ons: Longhorn and KubeVirt where the cluster lacks them ----------
   Installed through the Helm controller k3s and RKE2 run, so they are
   ordinary HelmCharts afterwards. Harvester brings both. */
const ADDONS = {
  longhorn: { name: "Longhorn", what: "Volumes with copies on several hosts, snapshots and backups. Needed for the Volumes and Data protection pages.",
    needs: "Each host needs open-iscsi and an NFS client (nfs-common) installed, and iscsid running. The k3s install script sets these up. Volumes keep one copy per host, up to three." },
  "kube-vip": { name: "kube-vip", what: "Virtual IPs for apps. An app can have its own LAN address, chosen from the addresses under Networking > Virtual IPs, as on Harvester.",
    needs: "It announces each virtual IP from one host using ARP. Alongside k3s's ServiceLB, it handles only the services that have a virtual IP. The other services stay on the hosts' own addresses." },
  multus: { name: "Multus", what: "Second networks for apps and VMs. LAN networks need it, so that an app or VM can have its own address on the LAN.",
    needs: "It is installed on every host from the chart that RKE2 uses. Running apps are not changed." },
  kubevirt: { name: "KubeVirt", what: "Virtual machines, with CDI to fill their disks from images.",
    needs: "The newest KubeVirt and CDI releases are installed. VMs run at full speed on hosts with hardware virtualisation (/dev/kvm). Without it, KubeVirt emulates the hardware, which is many times slower." },
};

/* What Homestead needs under it on k3s and RKE2 - kube-vip for virtual IPs, Multus
   for a VM's or container's own LAN address - and one button for whatever is
   missing. A new installation gets them by itself; an older one is asked
   here, on Add-ons and on Networking. Empty when nothing is missing. */
function addonPolicyHtml(reason) {
  const action = can("admin") ? UI.button("Review version policy", "closeModal(); openOperation('/settings?tab=updates#validatedVersionsCard')", { size: "sm" }) : "";
  return UI.callout("warn", "Adding a platform component needs Custom versions", esc(reason) + (action ? `<div class="row" style="margin-top:8px">${action}</div>` : ""));
}

function baselineHtml(r, where = "addons", harvester = STATE.platform?.harvester) {
  // Unread is said, not taken as "nothing missing"; Harvester needs none of them (#620).
  if (r?.unread) return harvester ? "" : `<div class="baseline-note" style="margin-bottom:12px">${UI.callout("warn", "The required components could not be checked", esc(r.unread))}</div>`;
  // A part that could not be read is not missing; Add-ons says so on its own row.
  const part = where === "network" && r?.applies && (r.parts || []).find(p => p.unread);
  const unread = part ? `<div class="baseline-note" style="margin-bottom:12px">${UI.callout("warn", "The required components could not be checked", esc(part.unread))}</div>` : "";
  if (!r?.applies || !(r.missing || []).length) return unread;
  const missing = r.parts.filter(p => p.missing);
  return `${unread}${UI.callout("warn", { html: `Required components are not installed` }, `<ul class="baseline-list">${missing.map(p => `<li><b>${esc(p.name)}</b> · ${esc(p.why)}</li>`).join("")}</ul>
    <div class="dim xs">The ${esc(platformName({ distribution: r.distribution }))} Helm controller installs these components.
      ${where === "network" ? "Until they are installed, apps are available on the hosts' own addresses only." : ""}</div>
    ${r.install_blocked ? (where === "addons" ? "" : addonPolicyHtml(r.install_blocked)) : can("admin") ? `<div class="row" style="margin-top:8px"><button class="btn sm pri" onclick="baselineInstall()">Install components</button></div>` : '<div class="dim xs">Installation requires the admin role.</div>'}`, { className: "baseline-note", attrs: 'style="margin-bottom:12px"' })}`;
}
window.baselineHtml = baselineHtml;

const BASELINE_WORDS = {
  multus: "Added to the network configuration on every host. Running apps are not affected.",
  macvtap: "Runs on every host and lets VMs join the LAN through the host's network interface. The hosts' own network is not changed.",
  "kube-vip": "Runs on every host and announces each virtual IP from one host. Existing services are not changed.",
};

/* In Homestead's own dialog, not the browser's: a browser can silence its
   confirm boxes, and then the button did nothing at all. */
window.baselineInstall = async () => {
  const open = window.childModal && !$("#modal").classList.contains("hidden") ? childModal : modal;
  open("Install required components", '<div class="empty"><span class="spin2"></span> Checking what is missing…</div>');
  const r = await api("/api/platform/baseline").catch(e => ({ error: e.message }));
  const missing = (r?.parts || []).filter(p => p.missing);
  const unread = r?.error || (!missing.length && (r?.parts || []).find(p => p.unread)?.unread);
  if (unread || !missing.length) {
    $("#mbody").innerHTML = (unread ? UI.callout("bad", "The components could not be checked.", esc(unread)) : UI.callout("ok", "All required components are installed.", ""))
      + UI.actions(UI.cancel("Close"));
    return;
  }
  if (r.install_blocked) {
    $("#mbody").innerHTML = addonPolicyHtml(r.install_blocked) + UI.actions(UI.cancel("Close"));
    return;
  }
  $("#mbody").innerHTML = `<div class="ui-stack">
    <ul class="ui-list">${missing.map(p => `<li><b>${esc(p.name)}</b> - ${esc(BASELINE_WORDS[p.id] || p.why)}</li>`).join("")}</ul>
    <p class="dim xs">Progress appears in Jobs as the Helm controller installs each component.</p>
    <div id="bl_result"></div>
    ${UI.actions(UI.cancel() + UI.button("Install", "baselineInstallGo()", { kind: "pri", id: "bl_go", attrs: 'data-need="admin"' }))}</div>`;
  window.__baselineMissing = missing.map(p => p.id);
};
window.baselineInstallGo = async () => {
  const go = $("#bl_go");
  if (go) { go.disabled = true; go.textContent = "Installing…"; }
  try {
    const out = await api("/api/platform/baseline/install", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ parts: window.__baselineMissing || [] }) });
    $("#bl_result").innerHTML = (out.results || []).map(row => UI.callout(row.ok ? "ok" : row.held ? "warn" : "bad",
      `${esc(row.id)}: ${row.ok ? "installing" : row.held ? (row.unread ? "not checked" : "waiting") : "not installed"}`, esc(row.detail || ""))).join("") || UI.callout("ok", esc(out.detail || "Done"), "");
    if (go) { go.textContent = out.ok ? "Started" : "Try again"; go.disabled = out.ok; }
    toast(out.detail, out.ok ? "ok" : "bad");
    if (window.refreshOperations) refreshOperations(true);
    if ($("#addonsCard")) addonsPaint();
  } catch (e) {
    $("#bl_result").innerHTML = UI.callout("bad", "The install request failed.", esc(e.message));
    if (go) { go.disabled = false; go.textContent = "Try again"; }
  }
};

// The recovery state in one line, and how the server works in UI.more, as the
// SMB card does. `lead` opens the explanation, where a page has more to say.
// The chip says lock recovery is off when the state line doesn't already.
window.nfsRecovery = (state, expanded = false, lead = "") => {
  const recovery = state?.recovery;
  if (!recovery) return `<div class="dim xs" style="margin-top:8px">Recovery from a host failure has not been checked.</div>${lead ? UI.more("How the NFS server works", lead) : ""}`;
  const issues = [...(recovery.blockers || []), ...(recovery.warnings || [])];
  return `<div class="row small" style="margin-top:8px;gap:6px;flex-wrap:wrap"><span>Recovery: ${esc(recovery.detail || "not checked")}</span>${recovery.lock_recovery === false && !/lock recovery/i.test(recovery.detail || "") ? UI.chip("No lock recovery", "warn") : ""}</div>
    ${UI.more("How the NFS server works", `${lead}<p>${(recovery.eligible_hosts || []).length} eligible NFS hosts${recovery.eligible_hosts?.length ? ` · ${esc(recovery.eligible_hosts.join(", "))}` : ". Turn on NFS server support on the hosts and update the node probe."}. Access pauses while the server, virtual IP and storage recover.</p>
    ${issues.length ? `<ul>${issues.map(issue => `<li>${esc(issue)}</li>`).join("")}</ul>` : ""}`, expanded)}`;
};

window.addonsPaint = async () => {
  const card = $("#addonsCard");
  if (!card) return;
  let s, health, nfs, baseline, consoles;
  try { [s, health, nfs, baseline, consoles] = await Promise.all([api("/api/addons"), api("/api/self/health").catch(e => ({ unread: e.message })),
    api("/api/shares/nfs/server").catch(error => ({ error: error.message })), api("/api/platform/baseline").catch(e => ({ unread: e.message })),
    can("admin") ? api("/api/host-console").catch(e => ({ unread: e.message })) : null]); }
  catch (e) {
    // Unread add-ons are said, not a card that disappears (#620).
    card.hidden = false;
    card.innerHTML = `${UI.moduleHeader("Add-ons", "")}${UI.callout("warn", "The add-ons could not be read", esc(e.message))}
      <div class="row" style="margin-top:8px"><button class="btn sm" onclick="addonsPaint()">Try again</button></div>`;
    return;
  }
  card.hidden = false;
  // An unread health report is said, and nothing is installed or switched on a guess (#620).
  const probe = health.probe || {}, smb = health.samba || {}, unknown = UI.chip("status unavailable", "bad");
  if (!health.unread) STATE.data.sambaInstalled = !!smb.installed;
  const kvmLine = !s.kvm_known ? '<span class="dim">The node probe has not yet reported whether the hosts have hardware virtualisation.</span>'
    : s.kvm_everywhere ? "Every host has hardware virtualisation."
    : s.kvm_nowhere ? '<b>No host has hardware virtualisation.</b> KubeVirt emulates the hardware, so VMs run slowly.'
    : `Only ${Object.entries(s.kvm).filter(([, on]) => on).map(([n]) => esc(n)).join(", ")} ha${Object.values(s.kvm).filter(Boolean).length === 1 ? "s" : "ve"} hardware virtualisation, so VMs run there.`;
  const row = (key, state) => {
    const a = ADDONS[key];
    // Unread is not "not installed": no Install on a guess, but a way to read it again.
    const unread = state.unread && !state.repairable;
    const runtime = key === "multus" && state.state;
    const pill = unread ? unknown : runtime ? UI.chip(state.state, state.ready ? "ok" : "warn") : state.installed ? UI.chip("installed", "ok")
      : state.installing ? UI.chip("installing", "neutral") : UI.chip("not installed", "neutral");
    const button = state.repairable ? '<button class="btn sm pri" data-need="admin" onclick="multusRepair()">Repair configuration</button>'
      : unread ? '<button class="btn sm" onclick="addonsPaint()">Try again</button>' : state.installed || state.installing ? ""
      : s.helm_controller && s.install_blocked ? "" : s.helm_controller ? `<button class="btn sm pri" data-need="admin" onclick="addonInstall(${jsq(key)})">Install ${esc(a.name)}</button>`
      : '<span class="dim xs">Needs the Helm controller that k3s and RKE2 provide</span>';
    const diagnostic = key === "multus" && !state.ready && state.diagnostic_command
      ? `${UI.callout("warn", { html: `${esc(state.detail || "Multus is not ready")}` }, `${esc((state.issues || []).join("; "))} To collect the Helm status, the agent status and the logs, run this on a server host over SSH:`, { className: "addon-diagnostic" })}
         ${guideCopy(state.diagnostic_command)}` : "";
    const emulation = key === "kubevirt" && state.installed && state.emulation != null
      ? `<div class="dim xs" style="margin-top:4px">${state.emulation
          ? "VMs can use software emulation on hosts without /dev/kvm."
          : "Hardware virtualisation (/dev/kvm) is required."}</div>` : "";
    const emulationButton = key === "kubevirt" && state.installed && !state.emulation && !s.kvm_everywhere && can("admin")
      ? '<button class="btn sm" onclick="kubevirtEmulation(true)">Allow software emulation</button>' : "";
    // Removing what Homestead installed (#1336): the review says what goes and what refuses it.
    const removeButton = key === "kubevirt" && state.installed && can("admin")
      ? '<button class="btn sm" onclick="kubevirtRemoveReview()">Remove virtual machines</button>' : "";
    return `<div class="addon-row"><div><b>${esc(a.name)}</b> ${pill}<div class="dim small">${esc(a.what)}</div>
        ${state.installed ? "" : `<div class="dim xs" style="margin-top:4px">${esc(a.needs)}</div>`}
        ${key === "kubevirt" ? `<div class="xs" style="margin-top:4px">${kvmLine}</div>${emulation}` : ""}
        ${key === "multus" && state.ready ? `<div class="dim xs">${esc(state.detail)}</div>` : ""}
        ${diagnostic}</div>
      <div class="row">${button}${emulationButton}${removeButton}</div></div>`;
  };
  const probePill = health.unread ? unknown : !probe.installed ? UI.chip("not installed", "neutral")
    : probe.ready < probe.desired || probe.reporting < probe.desired ? UI.chip(`${probe.ready || 0}/${probe.desired || 0} ready`, "neutral")
    : UI.chip("installed", "ok");
  const probeButton = !can("admin") || health.unread ? "" : !probe.installed
    ? '<button class="btn sm pri" onclick="probeInstallConfirm()">Install node probe</button>'
    : '<button class="btn sm" onclick="allocationProbeSettings()">VM placement checks</button><button class="btn sm" onclick="probeRemove()">Remove</button>';
  const probeRow = `<div class="addon-row"><div><b>Node probe</b> ${probePill}
      <div class="dim small">Reports host hardware, /dev/kvm, temperatures, physical disks, SMART health and the throughput of each disk.</div>
      <div class="dim xs" style="margin-top:4px">A small read-only probe runs on every host. SMART tests use a separate privileged container next to it.</div></div>
    <div class="row">${probeButton}</div></div>`;
  const smbPill = health.unread ? unknown : !smb.installed ? UI.chip("not installed", "neutral")
    : !smb.enabled ? UI.chip("off", "warn")
    : smb.ready < smb.desired ? UI.chip("starting", "neutral")
    : smb.partial ? UI.chip("partly serving", "warn") : UI.chip("serving", "ok");
  const smbRow = `<div class="addon-row"><div><b>SMB network shares</b> ${smbPill}
      <div class="dim small">File shares for Windows, macOS and Linux, from the list on the Network shares page.</div>
      <div class="dim xs" style="margin-top:4px">${health.unread ? "Shares and address not read" : `${smb.shares || 0} configured · ${smb.address ? esc(smb.address) : "no address assigned"}`} · Stopping or removing the SMB server keeps all volumes and share settings.</div></div>
    <div class="row"><button class="btn sm" onclick="go('shares')">Shares</button>
      ${can("admin") && !health.unread ? actionBar([{ label: smb.enabled ? "Disable" : "Enable", run: `sambaSet(${!smb.enabled})` },
        smb.installed && { label: "Remove server", run: "sambaRemove()", danger: true }].filter(Boolean), { shown: 1, label: "SMB server" }) : ""}</div></div>`;
  STATE.data.nfs = nfs;
  const nfsPill = nfs.error ? UI.chip("status unavailable", "bad") : !nfs.installed ? UI.chip("not installed", "neutral")
    : !nfs.enabled ? UI.chip("off", "warn")
    : nfs.ready < nfs.desired ? UI.chip("starting", "neutral") : UI.chip("serving", "ok");
  const nfsRow = `<div class="addon-row"><div><b>NFSv4 network shares</b> ${nfsPill}
      <div class="dim small">An optional, separate NFS server. It serves chosen shared volumes to the allowed client networks.</div>
      <div class="dim xs" style="margin-top:4px">${(nfs.exports || []).length} exports · ${nfs.address ? esc(nfs.address) : "no address assigned"} · Removing the server keeps the shares and volumes.</div>${nfsRecovery(nfs)}</div>
    <div class="row"><button class="btn sm" onclick="go('shares')">Exports</button>
      ${can("admin") && !nfs.error ? actionBar([{ label: nfs.enabled ? "Disable" : "Enable", run: `nfsSet(${!nfs.enabled})` },
        nfs.installed && { label: "Remove server", run: "nfsRemove()", danger: true }].filter(Boolean), { shown: 1, label: "NFS server" }) : ""}</div></div>`;
  const missingManaged = (baseline?.missing || []).length || [s.longhorn, s.kubevirt, s.multus, s.kube_vip].some(part => part && !part.installed && !part.installing && !part.repairable && !part.unread);
  const policyNote = !s.harvester && s.helm_controller && missingManaged && s.install_blocked ? addonPolicyHtml(s.install_blocked) : "";
  const clusterRows = s.harvester ? "" : `${hostConsoleRow(consoles)}${row("longhorn", s.longhorn)}${row("kubevirt", s.kubevirt)}${s.multus ? row("multus", s.multus) : ""}${s.kube_vip ? row("kube-vip", s.kube_vip) : ""}`;
  card.innerHTML = `${UI.moduleHeader(`Add-ons`, `${s.harvester ? "Optional Homestead services. Harvester already provides the storage, VM and network add-ons."
        : `What this ${esc(platformName(STATE.platform || { distribution: s.distribution }))} cluster can add`}`, ``)}
    ${baselineHtml(baseline, "addons", s.harvester)}${policyNote}${health.unread ? UI.callout("warn", "The node probe and the SMB server could not be read", esc(health.unread)) : ""}${probeRow}${smbRow}${nfsRow}${clusterRows}`;
  if (window.applyRole) applyRole();
};

/* The host console: each host's local status screen, on or off for the
   whole cluster. Homestead installs it where it is missing - hosts that join
   later too - updates it when Homestead carries a newer one, and removes it
   when turned off, a couple of hosts every ten minutes. */
function hostConsoleRow(c) {
  if (!c || c.harvester) return "";
  // Unread is said, not a row left out; nothing is switched on a guess (#620).
  if (c.unread) return `<div class="addon-row"><div><b>Host console</b> ${UI.chip("status unavailable", "bad")}
      ${UI.callout("warn", "The host console could not be read", esc(c.unread))}</div></div>`;
  const hosts = c.nodes.filter(n => !n.native);
  const pill = c.enabled === null ? UI.chip("not checked yet", "neutral")
    : !c.enabled ? (c.installed ? UI.chip(`removing · ${c.installed} left`, "neutral") : UI.chip("off", "neutral"))
    : c.settled ? UI.chip("installed", "ok")
    : UI.chip(`${c.current} of ${c.hosts} up to date`, "neutral");
  // A host behind this release, or one that failed, can be done now rather
  // than on the next pass (failed hosts wait an hour between tries).
  const behind = n => c.enabled && n.ready && (!n.enabled || n.current === false || /failed/.test(n.detail || ""));
  const lines = hosts.map(n => `<div class="xs between" style="gap:8px"><span><b>${esc(n.name)}</b> <span class="dim">${esc(n.detail || (n.ready ? "not checked yet" : "not Ready"))}</span></span>
    ${behind(n) && can("admin") ? `<button class="btn sm" onclick="hostConsoleNow(${jsq(n.name)},this)">Update now</button>` : ""}</div>`).join("");
  return `<div class="addon-row"><div><b>Host console</b> ${pill}
      <div class="dim small">Each host's local screen shows CPU, memory, disks, addresses and the cluster's health above the login prompt.</div>
      <div class="dim xs" style="margin-top:4px">Included with Homestead v${esc(c.version)}. It is installed on new hosts and updated with Homestead, two hosts every ten minutes.
        A host shows the new version at once, or after sign-out if someone is signed in on its screen. Harvester keeps its own console.</div>
      <details class="small" style="margin-top:6px"><summary>${hosts.length} host${hosts.length === 1 ? "" : "s"}</summary>${lines}</details></div>
    <div class="row">${can("admin") ? actionBar([{ label: c.enabled ? "Disable" : "Enable", run: `hostConsoleSet(${!c.enabled})` }], { label: "Host console" }) : ""}</div></div>`;
}

window.hostConsoleNow = async (node, button) => {
  button.disabled = true; button.textContent = "Updating…";
  try {
    await api("/api/host-console", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ node, action: "enable" }) });
    toast(`Updating the console on ${node}. Progress is shown under the bell.`, "ok");
  } catch (e) { toast(e.message, "bad"); button.disabled = false; button.textContent = "Update now"; }
};

window.hostConsoleSet = async on => {
  if (!on && !(await ask("Remove the host console from every host? Each host shows the plain login prompt again after its console signs out or the host restarts.", { title: "Remove the host console", ok: "Remove", danger: true }))) return;
  try {
    const r = await api("/api/host-console", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: on }) });
    toast(r.detail, "ok");
    addonsPaint();
  } catch (e) { toast(e.message, "bad"); }
};

/* Remove virtual machines (#1336): a review first. It lists what goes and
   what stays, and refuses while a VM, a VM disk or a VM job is there. */
window.kubevirtRemoveReview = async () => {
  let found;
  try {
    found = await api("/api/addons/kubevirt/remove/review", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
  } catch (e) {
    return modal("Remove virtual machines", UI.error(e, { title: "The removal could not be reviewed", retry: "kubevirtRemoveReview()", dialog: true }));
  }
  const list = rows => `<ul class="ui-list">${(rows || []).map(row => `<li>${esc(row)}</li>`).join("")}</ul>`;
  UI.openDialog("Remove virtual machines", { shape: "review",
    subject: { kind: "Add-on", name: "KubeVirt and CDI" },
    lead: found.can ? "Virtual machines are removed from the cluster, and their pages leave the menu." : "",
    issues: (found.blockers || []).map(said => ["bad", said]),
    issuesTitle: found.can ? "" : "Virtual machines cannot be removed yet",
    body: found.can ? `${UI.section("What is removed", list(found.removes))}
      ${UI.typedConfirm({ id: "kubevirt_remove_confirm", expect: "kubevirt", button: "kubevirt_remove_go" })}` : "",
    // What stays is the reassurance, folded away so the review stays short.
    details: found.can ? [{ summary: "What stays", html: list(found.keeps) }] : null,
    actions: { primary: { label: "Remove virtual machines", onclick: "kubevirtRemoveGo()", danger: true,
                          id: "kubevirt_remove_go", disabled: true } } });
};
window.kubevirtRemoveGo = async () => {
  if (!typedConfirmMatches("kubevirt_remove_confirm")) return;
  try {
    const result = await api("/api/addons/kubevirt/remove", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm: $("#kubevirt_remove_confirm").value.trim() }) });
    closeModal(); toast(result.detail, "ok");
    if (window.refreshOperations) refreshOperations(true);
    addonsPaint();
  } catch (e) { toast(e.message, "bad"); }
};

window.kubevirtEmulation = async enabled => {
  if (enabled && !(await ask("Allow KubeVirt to use software emulation? VMs can then start on hosts without /dev/kvm, but they run much more slowly there. Running VMs are not restarted.", { title: "Allow software emulation", ok: "Allow" }))) return;
  try {
    const result = await api("/api/addons/kubevirt/emulation", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }) });
    toast(result.detail, "ok");
    addonsPaint();
  } catch (e) { toast(e.message, "bad"); }
};

window.multusRepair = async () => {
  if (!(await ask("Correct the k3s network configuration folder that Multus uses? Its agent restarts on each host. Running apps and VMs are not restarted, but networking for newly started apps may pause briefly.", { title: "Correct the Multus configuration", ok: "Correct configuration" }))) return;
  try {
    const r = await api("/api/addons/multus/repair", { method: "POST", body: "{}", headers: { "Content-Type": "application/json" } });
    toast(r.detail, "ok");
    refreshOperations(true); addonsPaint();
  } catch (e) { toast(e.message, "bad"); }
};

window.addonInstall = async key => {
  const a = ADDONS[key];
  const s = await api("/api/addons").catch(e => ({ unread: e.message }));
  if (s.install_blocked) {
    modal(`Install ${a.name}`, addonPolicyHtml(s.install_blocked) + UI.actions(UI.cancel("Close")));
    return;
  }
  const body = {};
  if (key === "kubevirt") {
    // An unread host check is asked about, not taken as "every host has KVM" (#620).
    if (s.unread && !(await ask(`Homestead could not check whether the hosts have hardware virtualisation (/dev/kvm). ${s.unread}. Without it, KubeVirt emulates the hardware. VMs work, but many times slower. Install anyway?`, { title: "Install KubeVirt", ok: "Install anyway" }))) return;
    if (s.kvm_nowhere && !(await ask("No host has hardware virtualisation (/dev/kvm), so KubeVirt emulates the hardware. VMs work, but many times slower. Install anyway?", { title: "Install KubeVirt without KVM", ok: "Install anyway" }))) return;
  } else if (key === "kube-vip") {
    const where = s.unread ? `Homestead could not read which network interface the hosts use (${s.unread}), so kube-vip detects it.`
      : s.kube_vip?.interface ? `It announces virtual IPs on ${s.kube_vip.interface}, the interface each host's default route uses.`
      : "The hosts do not all use the same network interface, or the node probe has not reported it, so kube-vip detects it.";
    if (!(await ask(`Install kube-vip? ${a.needs} ${where}`, { title: "Install kube-vip", ok: "Install" }))) return;
  } else if (!(await ask(`Install ${a.name}? ${a.needs}`, { title: `Install ${a.name}`, ok: "Install" }))) return;
  try {
    const r = await api(`/api/addons/${key}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    toast(r.detail || `${a.name} is being installed`, "ok");
    if (window.refreshOperations) refreshOperations(true);
    addonsPaint();
    // The pages that need it appear once it is there.
    // A poll (#983): no read beside a slow one, none in a hidden tab. Not
    // the dialog's: it outlives closing it.
    const watch = UI.poll(async () => {
      await loadPlatform(true);
      if (key === "kube-vip" ? STATE.platform?.load_balancer === "kube-vip" : STATE.platform?.[key]) {
        toast(key === "multus" ? "Multus is ready. LAN networks can now be created."
          : key === "kube-vip" ? "kube-vip is ready. Apps can now be given virtual IPs." : `${a.name} is ready. Its pages are in the sidebar.`, "ok");
        addonsPaint();
        return false;
      }
    }, 20000, { later: true, dialog: false });
    setTimeout(() => watch.stop(), 20 * 60000);
  } catch (e) { toast(e.message, "bad"); }
};

/* Adding a host to a k3s or RKE2 cluster: the distribution's own installer,
   this cluster's address, and where the token lives - which Homestead
   cannot read, since it is a file on the server, not in the API. */
/* What each role does, and its command (homestead_platform.join_guide). */
const JOIN_ROLES = [
  ["app", "App host", "Runs apps and stores data."],
  ["control-plane", "App host + control plane", "Also votes. Three voters tolerate one failure."],
  ["tiebreaker", "Tiebreaker (votes only)", "No apps or storage."],
];
const INSTALLER = "https://raw.githubusercontent.com/homestead-lab/homestead/main/scripts/install.sh";
function joinCommandHtml(g, role) {
  const k3s = g.distribution === "k3s";
  // RKE2's guide installs an agent; a server holding a vote joins through the
  // installer, which writes the role's config and checks the machine first.
  if (!k3s && role !== "app") {
    const storage = role !== "tiebreaker" && g.storage_supported
      && ["/mnt/longhorn-os", "/var/lib/longhorn"].includes(g.storage_path)
      ? ` HS_LONGHORN_DATA_PATH=${g.storage_path}` : "";
    return `<p class="dim xs">On RKE2 the installer joins a ${role === "tiebreaker" ? "tiebreaker" : "server"}. It asks for this cluster's address and token, checks the machine, and writes the settings for the role.</p>`
      + guideCopy(`curl -sfL ${g.installer_url || INSTALLER} | sudo HS_DIST=rke2 HS_ROLE=${role === "tiebreaker" ? "tiebreaker" : "server"}${storage} sh`);
  }
  const cmd = k3s && role === "tiebreaker" ? g.tiebreaker : k3s && role === "control-plane" ? g.server_join : g.agent;
  const shared = role !== "app" && k3s && !g.settings_known
    ? `<p class="dim xs">Homestead could not read the other servers' settings. If the first server sets them, copy these from its <span class="mono">/etc/rancher/k3s/config.yaml</span> or its service file: <span class="mono">${esc((g.shared_flags || []).join(" "))}</span>.</p>` : "";
  const check = role !== "app" && g.check
    ? `<p class="dim xs">First check that the machine can vote:</p>${guideCopy(role === "tiebreaker" ? g.check : g.check.replace("HS_ROLE=tiebreaker", "HS_ROLE=server"))}` : "";
  return check + guideCopy(cmd) + (k3s ? "" : `<p class="dim xs">Then create <span class="mono">/etc/rancher/rke2/config.yaml</span> with:</p>${guideCopy(g.config || "")}`) + shared;
}
window.joinCommandHtml = joinCommandHtml;
/* Longhorn attaches a volume over iSCSI on the host running the app, so every
   host that runs apps needs its packages; a tiebreaker runs none (#833). */
function joinLonghornHtml(g, role) {
  if (role === "tiebreaker") return `<p class="dim small">Not needed. A tiebreaker runs no apps and stores no data.</p>`;
  const wiki = `https://github.com/homestead-lab/homestead/wiki/Installing-on-${g.distribution === "rke2" ? "RKE2" : "k3s"}#if-something-is-stuck`;
  const storage = `<details><summary>Storage setting for the installer</summary>`
    + (g.storage_path ? `<p class="dim small">Enter exactly this one if asked.</p>${guideCopy(g.storage_path)}`
      + (g.storage_supported ? "" : `<p class="dim small">The installer cannot prepare a custom folder, so set it up manually.</p>`)
      : `<p class="dim small">The storage folder could not be read. If the installer asks for it, check it on an existing server rather than guessing.</p>`)
    + `</details>`;
  return guideCopy(g.longhorn)
    + `<p class="dim xs">Every host that runs apps needs these. If Longhorn's pods keep restarting, see the wiki's <a class="linkish" href="${wiki}" target="_blank" rel="noopener">If something is stuck</a>.</p>` + storage;
}
window.joinLonghornHtml = joinLonghornHtml;
window.platformJoinRole = role => {
  const g = STATE.data.joinGuide;
  if (g && $("#joinLonghorn")) $("#joinLonghorn").innerHTML = joinLonghornHtml(g, role);
  if (g && $("#joinCmd")) $("#joinCmd").innerHTML = joinCommandHtml(g, role);
};
window.platformJoinGuide = async (role = "app") => {
  modal("Add a host", '<div class="empty"><span class="spin2"></span>Reading the cluster</div>', true);
  // The role radios choose what the guide shows; nothing here is saved, so
  // closing it never asks about unsaved changes.
  window.__modalGuard = () => "";
  const revision = window.dialogRevision;
  let g;
  try { g = await api("/api/platform/join"); }
  catch (e) {
    if (revision === window.dialogRevision) $("#mbody").innerHTML = UI.callout("bad", "Join steps unavailable", esc(e.message));
    return;
  }
  if (revision !== window.dialogRevision) return;
  STATE.data.joinGuide = g;
  const k3s = g.distribution === "k3s";
  if (!["k3s", "rke2"].includes(g.distribution)) {
    $("#mbody").innerHTML = `<p class="muted small">Homestead could not identify this cluster's distribution from its hosts, so it cannot show the steps to join. Use the installer that set up the cluster.</p>`;
    return;
  }
  $("#mbody").innerHTML = `<p class="muted small">Join with <b>${k3s ? "k3s" : "RKE2"} v${esc(g.version)}</b>.</p>
    <section class="guide-step"><h4><span>1</span>Read the join token</h4>
      <p>Run on ${g.server ? `<span class="mono">${esc(g.server)}</span>` : "an existing server"}.</p>
      ${guideCopy(`sudo cat ${g.token_file}`)}
      <p class="dim xs">Keep this token private. Anyone with it can join.</p></section>
    <section class="guide-step"><h4><span>2</span>Role</h4><p>Run the remaining commands as root on the new host.</p>
      <div class="answer-modes">${JOIN_ROLES.map(([value, label, help]) => `<label class="answer-mode"><input type="radio" name="joinRole" value="${value}"${value === role ? " checked" : ""}
        onchange="platformJoinRole(this.value)"><span><b>${esc(label)}</b><span class="dim small">${esc(help)}</span></span></label>`).join("")}</div></section>
    <section class="guide-step"><h4><span>3</span>Install Longhorn's host packages</h4><div id="joinLonghorn">${joinLonghornHtml(g, role)}</div></section>
    <section class="guide-step"><h4><span>4</span>Join the cluster</h4><div id="joinCmd">${joinCommandHtml(g, role)}</div></section>
    <section class="guide-step"><h4><span>5</span>Check that it joined</h4><p class="dim small">Look for Ready under Hosts within two minutes.</p>
      <div>${UI.button("View hosts", "closeModal();go('nodes')", { kind: "pri" })}</div></section>`;
};
