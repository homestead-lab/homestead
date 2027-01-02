/* A k3s or RKE2 host's own operating system, on its node page.

   Harvester looks after its hosts itself; on k3s and RKE2 Homestead reads
   each host every six hours through the host helper (homestead_host_os.py):
   the distribution and kernel, updates waiting and which are security fixes,
   whether a restart is needed, failed services, the clock and the root
   filesystem, and each disk's partition table, which the Disks card draws
   to scale. Installing updates is the host's own package manager, run as a
   job; a restart afterwards is Host actions, with its drain review. */

const HOST_OS = { cache: {} };

// Two clusters can have a host of the same name.
const hostOsKey = node => { const held = window.fleetHeld?.(); return held ? `${held}/${node}` : node; };

// What the host's page draws once a read has answered is still its own cluster's (fleet.js).
const hostOsOwn = read => (window.fleetOwnPage ? fleetOwnPage(read) : read());

async function hostOsLoad(node, force = false) {
  const key = hostOsKey(node);
  if (!force && HOST_OS.cache[key]) return HOST_OS.cache[key];
  const r = await api("/api/node/os?name=" + encodeURIComponent(node));
  return HOST_OS.cache[key] = { applies: r.applies, facts: (r.hosts || {})[node] || null };
}

function hostOsAge(at) {
  if (!at) return "never";
  const seconds = Math.max(0, Date.now() / 1000 - at);
  return seconds < 90 ? "just now" : fmtAgo(seconds);
}

/* The running kernel on the validated-versions list (homestead_validated). */
function hostOsKernelStatus(k) {
  if (!k) return "";
  const names = { kubevirt: "KubeVirt", longhorn: "Longhorn", homestead: "Homestead" };
  // Known to break something, until Homestead's own workaround, which is in place on this host.
  if (k.status === "validated" && k.unaffected) return UI.chip("validated: no VMs here", "ok", { tip:
    `This kernel breaks ${(k.affects || []).map(a => names[a] || a).join(", ") || "something"} (${k.reason || "see the validated-versions list"}), and this host runs no VMs.` });
  if (k.status === "validated" && k.was === "bad") return UI.chip("validated with Homestead's fix", "ok", { tip:
    `Without the fix this kernel breaks ${(k.affects || []).map(a => names[a] || a).join(", ") || "something"}: ${k.reason || ""}. `
    + `Homestead applies the fix by itself from ${k.fixed_in}, and it is in place on this host.` });
  if (k.status === "validated") return UI.chip("validated", "ok");
  if (k.status === "bad") return UI.chip(`breaks ${(k.affects || []).map(a => names[a] || a).join(", ") || "something"}`, "bad", { tip: k.reason || "" });
  if (k.status === "untested") return UI.chip("not yet validated", "neutral");
  if (k.status === "not-covered") return '<span class="dim xs">Kernels are not validated on this system</span>';
  return "";
}

/* Boot the last validated kernel: GRUB is pointed at it here, and the
   restart is the host's normal restart review. */
window.hostOsBootValidated = async (node, kernel, mode) => {
  const evidence = mode === "custom" ? "Individual kernel results allow this version on this host. There is no signed recovery test for this combination."
    : "A signed upgrade test covers the change from the running kernel to this installed kernel.";
  if (!(await ask(`Select ${kernel} for ${node}’s next boot? ${evidence} The restart review opens next.`,
    { title: "Select kernel for next boot", ok: `Select ${kernel}` }))) return;
  const fleetSend = window.fleetAction?.() || api;
  try {
    const r = await fleetSend("/api/node/kernel/boot-validated", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({node, kernel, mode}) });
    toast(r.detail, "ok");
    if (fleetSend.left?.()) return toast("The page was changed, so the restart review was not opened", "warn");
    window.nodePowerReview(node, "reboot");
  } catch (e) { toast(e.message, "bad"); }
};

function hostKernelRecovery(node, facts) {
  if (facts.kernel_status?.status !== "bad") return "";
  const mode = facts.kernel_status.mode === "any" ? "custom" : facts.kernel_status.mode;
  const target = facts.kernel_fallback, custom = facts.custom_kernel_fallback;
  const bootMenu = "For manual recovery, open the host console during restart and select a previously working kernel from the boot menu.";
  if (target && (mode === "custom" || (mode === "validated" && target === facts.kernel_update?.kernel))) {
    const message = mode === "custom" ? `Custom mode permits selecting ${esc(target)} based on individual kernel results.`
      : `A signed upgrade test covers ${esc(facts.kernel)} → ${esc(target)}.`;
    return UI.section("Kernel recovery", UI.lead(message) + UI.button(`Select ${target} for next boot…`,
      `hostOsBootValidated(${jsArg(node)}, ${jsArg(target)}, ${jsArg(mode)})`, {kind:"pri", attrs:'data-need="admin"'}));
  }
  const manual = mode === "validated" && custom ? `${esc(custom)} is installed. Individual kernel results allow it on this host. To select it, choose Custom in Settings › Updates, then return to this host. Custom changes the cluster’s kernel and platform update policy.` : "";
  return UI.callout("warn", "Kernel recovery", `${mode === "validated" ? "There is no signed recovery path to an installed kernel for this combination. " : ""}${manual}
    ${bootMenu}${manual ? UI.actions(UI.button("Review update policy", "closeModal();openOperation('/settings?tab=updates#validatedVersionsCard')", {attrs:'data-need="admin"'})) : ""}`);
}

function hostOsBody(node, f) {
  if (!f) return `${UI.lead("Not read yet. The leading Homestead reads each host within ten minutes of starting, then every six hours.")}
    ${UI.actions(UI.button("Check now", `hostOsCheck(${jsArg(node)})`, { id: "hosCheck", attrs: 'data-need="admin"' }))}`;
  const updates = f.updates || [], sec = f.security || 0;
  const updateText = f.upgrading ? UI.chip("installing now", "info")
    : updates.length ? `${updates.length} waiting ${sec ? UI.chip(`${sec} security`, "warn") : ""}`
    : f.package_manager ? "Up to date" : "No supported package manager";
  const failed = f.failed_units || [];
  const facts = UI.facts([
    ["System", esc(f.os || "—")],
    ["Kernel", `<span class="mono">${esc(f.kernel || "—")}</span> ${hostOsKernelStatus(f.kernel_status)}`],
    ["Updates", updateText],
    ["Restart", f.reboot ? `${UI.chip("needed", "warn")} <span class="dim xs">${esc(f.reboot_for || "to finish an update")}</span>` : "Not needed"],
    ["Services", failed.length ? `${UI.chip(`${failed.length} failed`, "bad")} <span class="mono xs">${esc(failed.join(", "))}</span>` : "All running"],
    ["Clock", f.ntp === false ? UI.chip("not synchronised", "warn") : f.ntp ? "Synchronised" : "—"],
    ["Automatic updates", hostOsAuto(f.auto)],
    ["Root filesystem", `${UI.meter({ now: f.root_used_pct || 0, warnAt: 90 })}<span class="dim xs">${esc(f.root_used_pct || 0)}% of ${sizeText(f.root_total_gb || 0)}</span>`],
  ]);
  const list = updates.length ? UI.more(`The ${updates.length} update${updates.length === 1 ? "" : "s"}`,
    `<div class="hos-updates">${updates.slice(0, 300).map(u => UI.chip(u.name, u.security ? "warn" : "neutral")).join("")}
      ${updates.length > 300 ? `<span class="dim xs">and ${updates.length - 300} more</span>` : ""}</div>`) : "";
  const lists = f.lists_at ? ` · package lists from ${hostOsAge(f.lists_at)}` : "";
  const last = f.last_upgrade?.at ? ` · last update ${f.last_upgrade.ok ? "installed" : "failed"} ${hostOsAge(f.last_upgrade.at)}` : "";
  return `${facts}${list}${hostKernelRecovery(node, f)}
    <div class="dim xs" style="margin-top:8px">Read ${hostOsAge(f.at)}${lists}${last}</div>
    ${UI.actions([
      f.reboot ? UI.button("Restart host…", `nodeActions(${jsArg(node)})`, { attrs: 'data-need="admin"' }) : "",
      UI.button("Check now", `hostOsCheck(${jsArg(node)})`, { id: "hosCheck", attrs: 'data-need="admin"' }),
      // The OS updates review: it holds automatic updates and refuses while a run is on.
      updates.length && !f.upgrading ? UI.button(`Install ${updates.length} update${updates.length === 1 ? "" : "s"}…`,
        `osUpdatesReview([${jsArg(node)}])`, { kind: "pri", attrs: 'data-need="admin"' }) : "",
    ].join(""))}
    <div class="dim xs" style="margin-top:8px">To update every host one at a time, or in a weekly window, open
      <a class="linkish" onclick="osUpdates()">OS updates</a>.</div>`;
}

/* What the host installs by itself: Ubuntu's unattended-upgrades, and
   whether Homestead holds it off. */
function hostOsAuto(auto) {
  auto = auto || {};
  if (!auto.tool) return "none";
  if (auto.held) return `${esc(auto.tool)} · ${UI.chip("held off by Homestead", "info")}`;
  if (!auto.on) return `${esc(auto.tool)} · off`;
  return `${esc(auto.tool)} · on${auto.reboots ? ` ${UI.chip("restarts the host by itself", "warn")}` : ""}`;
}

window.nodeHostOsPaint = async (node, force = false) => {
  const card = $("#nodeHostOs");
  if (!card) return;
  try {
    const r = await hostOsLoad(node, force);
    // Harvester's hosts are Harvester's to update.
    if (!r.applies) { card.remove(); return; }
    card.querySelector(".hos-body").innerHTML = hostOsBody(node, r.facts);
    if (window.applyRole) applyRole();
    if ($("#nodeDisks") && r.facts) hostOsOwn(() => nodePartitionsPaint(node));
  } catch (e) { card.querySelector(".hos-body").innerHTML = `<div class="dim small">${esc(e.message)}</div>`; }
};

window.hostOsCheck = async node => {
  const button = $("#hosCheck"), key = hostOsKey(node);
  if (button) { button.disabled = true; button.textContent = "Checking…"; }
  try {
    const r = await api("/api/node/os/check", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ node }) });
    HOST_OS.cache[key] = { applies: true, facts: r.facts };
    toast(`${node}: ${r.facts.summary?.text || "read"}`, "ok");
  } catch (e) { toast(e.message, "bad"); }
  hostOsOwn(() => nodeHostOsPaint(node));
};

/* ---------- partition tables, to scale ---------- */
const HOS_SYSTEM = /^\/(boot(\/efi)?|usr|var|home)?$/;
const HOS_KERNEL = /^linux-(image|modules)|^kernel/;
function hostOsRole(p) {
  if (!p.name) return "free";
  const mounts = p.mounts || [];
  if (mounts.some(m => HOS_SYSTEM.test(m))) return "sys";
  if (mounts.some(m => /longhorn|^\/mnt\//.test(m))) return "data";
  if ((p.holds || []).includes("lvm") || /LVM|raid|crypto/i.test(p.fstype || "")) return "lvm";
  return p.fstype ? "other" : "free";
}
function hostOsBytes(bytes) { return sizeText((Number(bytes) || 0) / 1024 ** 3); }
function hostOsFilesystem(type) { return type === "LVM2_member" ? "LVM physical volume" : type; }

function hostPhysicalLayouts(node, facts) {
  // Cached OS reports predate transport metadata; use live hardware when known.
  const hardware = new Set((STATE.data.disks?.nodes?.[node] || []).map(d => d.device).filter(Boolean));
  return (facts?.disks || []).filter(d => d.size > 0 && (!hardware.size || hardware.has(d.name)));
}

function partitionMap(d) {
  const size = d.size || 1, segs = [];
  let at = 0;
  for (const p of d.partitions || []) {
    if (p.start - at > size * 0.004) segs.push({ size: p.start - at });
    segs.push(p);
    at = Math.max(at, p.start + p.size);
  }
  if (!(d.partitions || []).length) segs.push(d.fstype ? { name: d.name, size, fstype: d.fstype, mounts: d.mount ? [d.mount] : [] } : { size });
  else if (size - at > size * 0.004) segs.push({ size: size - at });
  const label = s => s.name ? `${s.name} · ${hostOsBytes(s.size)}${s.fstype ? ` · ${hostOsFilesystem(s.fstype)}` : ""}${(s.mounts || []).length ? ` · ${s.mounts.join(", ")}` : (s.holds || []).length ? ` · holds ${s.holds.join(", ")}` : ""}`
    : `Unallocated · ${hostOsBytes(s.size)}`;
  return `<div class="pmap-disk"><div class="between"><span class="small"><b class="mono">${esc(d.name)}</b>
      <span class="dim xs">${hostOsBytes(d.size)} · ${d.table ? esc(d.table.toUpperCase()) : (d.partitions || []).length ? "partitioned" : d.fstype ? `whole-disk ${esc(hostOsFilesystem(d.fstype))} filesystem` : "blank"}</span></span></div>
    <div class="pmap" role="img" aria-label="${esc(`${d.name}: ${segs.map(label).join("; ")}`)}">${segs.map(s =>
      `<span class="pmap-seg ${hostOsRole(s)}" style="flex:${Math.max(s.size / size, 0.012)} 1 0" data-tip="${esc(label(s))}">
        ${s.size / size >= 0.08 ? `<span>${esc(s.name ? (s.mounts?.[0] || hostOsFilesystem(s.fstype) || s.name) : "free")}</span>` : ""}</span>`).join("")}</div>
    ${segs.length > 1 ? `<div class="dim xs mono pmap-list">${segs.map(s => esc(label(s))).join("<br>")}</div>` : ""}</div>`;
}

window.nodePartitionsPaint = async node => {
  const host = $("#nodeDisks");
  if (!host) return;
  const f = HOST_OS.cache[hostOsKey(node)]?.facts;
  const disks = hostPhysicalLayouts(node, f);
  host.querySelector(".pmaps")?.remove();
  if (!disks.length) return;
  host.insertAdjacentHTML("beforeend", `<div class="pmaps">${UI.more(`Partition tables · ${disks.length} disk${disks.length === 1 ? "" : "s"}`,
    `${disks.map(partitionMap).join("")}
     <div class="pmap-key dim xs"><span class="pmap-seg sys"></span>system <span class="pmap-seg data"></span>Longhorn and data
       <span class="pmap-seg lvm"></span>LVM or RAID <span class="pmap-seg other"></span>other <span class="pmap-seg free"></span>unallocated
       · as read ${hostOsAge(f.at)}</div>`, true)}</div>`);
};

/* ---------- the hosts: one at a time, now or in a weekly window ----------
   homestead_os_rollout.py: each Ready host in turn, or the ones chosen here -
   the one Homestead's leader runs on last - gets its updates, and a restart
   through the same review, drain and wait as Host actions when an update asks
   for one. */
const OSU_DAYS = [["mon", "Mon"], ["tue", "Tue"], ["wed", "Wed"], ["thu", "Thu"], ["fri", "Fri"], ["sat", "Sat"], ["sun", "Sun"]];

/* When a host is next read by itself (#371): the leader reads each every
   every_s, so a reading's age says how soon it moves on. */
function hostOsNext(at, every) {
  if (!at || !every) return "";
  const left = at + every - Date.now() / 1000;
  return left <= 60 ? " · next check due now" : ` · next check in ~${fmtUp(left)}`;
}
/* What a row of the dialog offers (actions: the Settings card's table has none).
   A host with updates: its own reviewed run. One that only waits for a restart:
   the Host actions review. While any run goes, no row starts another. */
function osUpdatesRowAction(name, f, r) {
  const run = osUpdatesRunning(r);
  if (run) return (run.node?.name || run.nodes[run.index]) === name ? UI.chip("updating now", "info")
    : !run.stop && run.nodes.indexOf(name) > run.index ? UI.chip("next", "neutral") : "";
  if (f.upgrading) return UI.chip("installing now", "info");
  // Both when both wait: a host the checks refused may have new updates by now.
  return [(f.updates || []).length ? UI.button("Update…", `osUpdatesReview([${jsArg(name)}])`, { attrs: 'data-need="admin"' }) : "",
    f.reboot ? UI.button("Restart host…", `nodePowerReview(${jsArg(name)},"reboot")`, { attrs: 'data-need="admin"' }) : ""].join(" ").trim();
}
const osUpdatesRowPick = (name, f, r) => osUpdatesRunning(r) || f.upgrading || !(f.updates || []).length ? "" :
  `<label class="osu-pick" data-need="admin"><input type="checkbox" data-osu-pick="${esc(name)}" aria-label="${esc(`Select ${name}`)}" onchange="osUpdatesPicked()"></label>`;
// Why the last run did not restart this host, while it still waits for that.
function osUpdatesRowWaiting(name, f, r) {
  const waiting = f.reboot && !osUpdatesRunning(r) && (r.rollout?.results || []).find(x => x.node === name && x.restart_needed);
  return waiting ? `<div class="dim xs">${esc(waiting.note.split("restart not done: ").pop())}</div>` : "";
}
function osUpdatesHostsHtml(r, actions = false) {
  const check = r.checking || {}, busy = check.running ? check.hosts.filter(h => !check.done.includes(h)) : [];
  const rows = Object.entries(r.hosts || {}).sort(([a], [b]) => a.localeCompare(b)).map(([name, f]) => [
    `${actions ? `${osUpdatesRowPick(name, f, r)}<button type="button" class="linkish" onclick="closeModal();nodeDetail(${jsq(name)})"><b>${esc(name)}</b></button>` : `<b>${esc(name)}</b>`}<div class="dim xs">${esc(f.os || "")}${busy.includes(name) ? " · checking now…"
      : f.at ? ` · read ${esc(hostOsAge(f.at))}${actions ? "" : esc(hostOsNext(f.at, r.every_s))}` : ""}${check.failed?.[name] ? ` · <span class="bad">${esc(check.failed[name])}</span>` : ""}</div>${actions ? osUpdatesRowWaiting(name, f, r) : ""}`,
    (f.updates || []).length ? `${esc(f.updates.length)}${f.security ? ` ${UI.chip(`${f.security} security`, "warn")}` : ""}` : f.reboot ? "Installed" : "up to date",
    f.reboot ? UI.chip("needed", "warn") : "—",
    hostOsAuto(f.auto),
    ...(actions ? [osUpdatesRowAction(name, f, r)] : []),
  ]);
  // Right under the table: the ticks are here, and the dialog's own buttons a long way down.
  const picked = actions && !osUpdatesRunning(r) ? `<div class="osu-picked">${UI.button("Update selected hosts…", "osUpdatesReviewPicked()", { id: "osu_picked", attrs: 'data-need="admin" hidden' })}</div>` : "";
  return rows.length ? UI.table([{ label: "Host" }, { label: "Updates" }, { label: "Restart" }, { label: "Automatic updates" }, ...(actions ? [{ label: "" }] : [])], rows) + picked
    : UI.lead("No host has been read yet. The leading Homestead reads each host within ten minutes of starting.");
}
function osUpdatesUnavailableHtml() {
  return STATE.platform?.harvester
    ? UI.callout("info", "Harvester updates its own hosts.", `The hosts' operating system is part of Harvester. ${UI.actions(UI.button("Open Cluster", "go('cluster')"))}`)
    : UI.callout("info", "Host updates are managed here only on k3s and RKE2.", "Use the platform's own tools to update this cluster's operating systems.");
}
/* While checking or updating hosts, the card reads again 4 s after each
   answer: a page poll, so nothing is read in a hidden tab, once when it is
   shown, and it stops when Settings is left. One poll whatever paints the
   card; a failed read ends it, as before, since the card then offers Try again. */
let osUpdatesCheckPoll = null, osCardRead = 0;
function osUpdatesCheckFollow(running) {
  if (!running) { osUpdatesCheckPoll?.stop(); osUpdatesCheckPoll = null; }
  else if (!osUpdatesCheckPoll || osUpdatesCheckPoll.stopped) {
    osUpdatesCheckPoll = UI.poll(signal => {
      if (typeof settingsTab === "function" && settingsTab() !== "updates") return;
      return osUpdatesCardPaint(signal);
    }, 4000, { later: true, page: true });
  }
}
// Illustrate a rolling update in each selected category. No jobs, offers or approvals are created.
function scheduleWindows(m, now) {
  if (!m?.days?.length || !/^([01]\d|2[0-3]):[0-5]\d$/.test(m.start) ||
      !(m.duration_minutes >= 15 && m.duration_minutes <= 1440)) return [];
  const [h, min] = m.start.split(":").map(Number), slots = [];
  const start = new Date(now);
  start.setUTCHours(h, min, 0, 0);
  for (let offset = -1; offset <= 7 * 12 && slots.length < 12; offset++) {
    const open = +start + offset * 86400000, close = open + m.duration_minutes * 60000;
    if (close > now && m.days.includes((new Date(open).getUTCDay() + 6) % 7)) slots.push({open, close});
  }
  return slots;
}

function scheduleExample({maintenance, security, cluster, hours, hosts, now}, minutes) {
  const slots = scheduleWindows(maintenance, now), events = [];
  const phases = [security && "security", cluster && "cluster"].filter(Boolean);
  let cursor = Math.ceil(now / 60000) * 60000, step = 0;
  for (const kind of phases) {
    for (let host = 1; host <= hosts; host++) {
      const slot = slots.find(w => cursor < w.close);
      if (!slot) return {slots, events, more:true};
      const start = Math.max(slot.open, cursor);
      cursor = start + minutes * 60000;
      events.push({kind, host, step:++step, start, end:cursor});
      if (host === 1 && hosts > 1) {
        const end = cursor + hours * 3600000;
        events.push({kind:"monitor", start:cursor, end, after:start});
        cursor = end;
      }
    }
  }
  return {slots:slots.slice(0, phases.length ? slots.findLastIndex(w => w.open < cursor) + 1 : 3), events, more:false};
}

function scheduleGraph(options, minutes) {
  const {slots, events, more} = scheduleExample(options, minutes);
  if (!slots.length) return "<p>Choose the days and times for the maintenance window first.</p>";
  const day = t => esc(displayDay(new Date(t), {weekday:true, zone:"UTC"}));
  const clock = t => esc(displayClock(new Date(t), false, "UTC"));
  const dateTime = t => day(t) + " " + clock(t);
  const label = {security:"Security", cluster:"Cluster", monitor:"Monitoring"};
  const colors = Object.keys(label).filter(k => events.some(e => e.kind === k));
  const key = colors.map(k => `<span class="sc-${k}"><i></i>${label[k]}</span>`).join("");
  const rows = slots.map(({open, close}, index) => {
    const relativeTime = t => {
      const days = Math.floor(t / 86400000) - Math.floor(open / 86400000);
      return clock(t) + (days ? ` (+${days} day${days > 1 ? "s" : ""})` : "");
    };
    const pct = t => Math.max(0, Math.min(100, 100 * (t - open) / (close - open)));
    const visible = events.filter(e => e.end > open && e.start < close);
    const bars = visible.map(e => {
      const width = pct(e.end) - pct(e.start);
      const text = e.kind === "monitor" ? (width >= 45 ? "Monitoring" : "") : width >= 9 ? e.step : "";
      return `<span class="sc-bar sc-${e.kind}" style="left:${pct(e.start)}%;width:${width}%">${text}</span>`;
    }).join("");
    const entries = events.filter(e => e.kind === "monitor"
      ? (e.after >= open && e.after < close) || (e.start < close && e.end > open)
      : e.end > open && e.start < close);
    const lines = entries.map(e => {
      if (e.kind === "monitor") return `<li class="sc-monitor"><i></i><span>${e.start < open ? "Monitoring continues" : "Monitor host 1 for " + options.hours + (options.hours === 1 ? " hour" : " hours")} · until ${dateTime(e.end)}</span></li>`;
      const continued = e.start < open, start = Math.max(e.start, open);
      return `<li class="sc-${e.kind}"><b>${e.step}</b><span>${label[e.kind]} · Host ${e.host}${continued ? " continues" : ""}</span><time>${clock(start)}–${relativeTime(e.end)}</time>${e.end > close ? "<small>Finishes after the window closes</small>" : ""}</li>`;
    }).join("");
    const range = clock(open) + "–" + relativeTime(close);
    const gap = index ? (open - slots[index-1].open) / 86400000 : 0;
    return `<section class="sc-row">
      <div class="sc-date"><strong>${day(open)}</strong><span>${range}</span>${open <= options.now ? "<em>Open now</em>" : gap > 1 ? `<em>${gap} days later</em>` : ""}</div>
      <div class="sc-lane"><div class="sc-track" aria-hidden="true">${bars}</div><ol>${lines || "<li>No update scheduled</li>"}</ol></div>
    </section>`;
  }).join("");
  return `<div class="sc-key"><strong>Maintenance windows · UTC</strong>${key}</div><div class="sc-days">${rows}</div>` +
    (more ? "<p>Showing the first 12 windows. Remaining hosts follow in order.</p>" : "");
}

function schedulePreviewHtml(options) {
  const {security, cluster, hosts, hours} = options;
  const title = security && cluster ? "Security → Cluster" : security ? "Security updates" : cluster ? "Cluster updates" : "Automatic updates are off";
  const duration = `<label>Time per host <select class="sc-duration">${[10,20,30,45,60].map(n => `<option value="${n}" ${n === 20 ? "selected" : ""}>${n} min</option>`).join("")}</select></label>`;
  return `<div class="sc-preview">
    <div class="sc-heading"><div><strong>${title}</strong><div>${security || cluster ? `Example · ${hosts} host${hosts === 1 ? "" : "s"}${hosts > 1 ? ` · ${hours} h monitoring` : ""}` : "Choose an update type to see the order."}</div></div>${security || cluster ? duration : ""}</div>
    ${options.caution ? `<p class="sc-warning">${esc(options.caution)}</p>` : ""}
    <div class="sc-graph" aria-live="polite">${scheduleGraph(options, 20)}</div>
    ${security || cluster ? `<p>Each step includes any restart and health checks. ${hosts > 1 ? "Monitoring continues between windows. " : ""}Actual times depend on available updates and recovery.</p>` : ""}
  </div>`;
}

function bindSchedulePreview(root, options) {
  root.querySelector(".sc-duration")?.addEventListener("change", event => {
    root.querySelector(".sc-graph").innerHTML = scheduleGraph(options, Number(event.target.value));
  });
}

window.previewAutomaticSchedule = () => {
  const card = $("#automaticUpdates");
  const options = {security:$("#automatic_security").checked, cluster:$("#automatic_cluster").checked,
    hours:+$("#automaticHours").value, hosts:card.previewHosts, now:Date.now(),
    maintenance:STATE.data.appSettings?.updates?.maintenance,
    caution:card.previewWarning || (card.dataset.editing ? "Previewing unsaved changes." : "")};
  modal("Schedule preview", UI.dialog({shape:"info", body:schedulePreviewHtml(options)}), true);
  window.__modalGuard = () => ""; // Time per host is an illustration only. No edits to save here.
  bindSchedulePreview($("#mbody"), options);
};

function automaticWindow(m, now = new Date()) {
  const first = scheduleWindows(m, +now)[0];
  if (!first) return "Check the maintenance window.";
  return first.open <= now ? "Window open · Updates can start now." :
    "Next window · " + fmtDayKey(new Date(first.open).toISOString().slice(0, 10)) + " at " + m.start + " UTC";
}

function automaticUpdatesPaint(report) {
  const card = $("#automaticUpdates");
  if (!card) return;
  if (report?.hosts) card.previewHosts = Object.keys(report.hosts).length;
  card.previewHosts ||= 3;
  if (card.dataset.editing && report?.automatic) {
    card.osConfig = report.settings;
    automaticUpdatesSummary();
    return;
  }
  card.hidden = !report?.applies || !report?.automatic;
  if (card.hidden) return;
  const saved = report.automatic, hours = report.settings.soak_h || 24;
  const admin = can("admin"), flag = key => `<label class="toggle"><input type="checkbox" role="switch" id="automatic_${key}" ${saved[key] ? "checked" : ""} ${admin ? "" : "disabled"} onchange="automaticUpdatesSummary()"><span></span></label>`;
  card.savedSchedule = saved;
  card.osConfig = report.settings;
  card.innerHTML = UI.moduleHeader("Automatic updates", "Choose what Homestead can install without asking each time.",
    UI.button("Preview schedule", "previewAutomaticSchedule()", {id:"previewAutomatic"})) +
    `<div class="srows">
      ${settingRow("Security updates", "Install security fixes on Ubuntu and Debian. Kernel changes follow the cluster update setting.", flag("security"))}
      ${settingRow("Cluster updates", "Install tested kernel and platform updates. Changes that need an exception wait for review.", flag("cluster"))}
      ${settingRow("Maintenance window", '<span id="automaticWindow"></span>', admin ? UI.button("Change", "updateWindowEdit()") : "")}
      ${settingRow("Monitor first host", "Restart one host at a time when needed. Check health after each step.",
        `<select id="automaticHours" onchange="automaticUpdatesSummary()" ${admin ? "" : "disabled"}>${[1,6,12,24,48].map(n => `<option value="${n}" ${n === hours ? "selected" : ""}>${n} hour${n === 1 ? "" : "s"}</option>`).join("")}</select>`)}
    </div><div id="automaticPlan" role="status" class="ui-stack"></div>
    <div id="automaticSave" hidden>${UI.actions(UI.button("Discard", "discardAutomaticUpdates()") + UI.button("Save schedule", "saveAutomaticUpdates(this)", {kind:"pri", id:"saveAutomatic"}))}</div>`;
  automaticUpdatesSummary();
}

window.automaticUpdatesSummary = () => {
  const card = $("#automaticUpdates");
  if (!card?.savedSchedule || !$("#automaticPlan")) return;
  const saved = card.savedSchedule, config = card.osConfig;
  const security = $("#automatic_security").checked, cluster = $("#automatic_cluster").checked, active = security || cluster;
  const hours = +$("#automaticHours").value, m = STATE.data.appSettings?.updates?.maintenance;
  const changed = security !== saved.security || cluster !== saved.cluster || (active && hours !== (config.soak_h || 24));
  if (changed) card.dataset.editing = "1";
  else delete card.dataset.editing;
  $("#automaticHours").disabled = !active || !can("admin");
  $("#automaticWindow").textContent = updateWindowText(m);
  const title = security && cluster ? "Security first, then cluster updates" : security ? "Security updates only" : cluster ? "Tested cluster updates only" : "Automatic updates are off";
  const detail = !active ? "Existing app and host schedules stay the same." :
    `<div>${esc(automaticWindow(m))}</div><div>${m?.days?.length === 1 && hours * 60 >= m.duration_minutes
      ? "The next host may wait a week. Choose a daily window to finish sooner."
      : "When the window closes, Homestead finishes the current step and waits for the next window."}</div>`;
  const blocked = active && (config.schedule?.enabled || config.reboot === "never");
  const strategy = cluster && STATE.data.validated?.settings?.platform === "custom";
  const reason = config.schedule?.enabled ? "Turn off the weekly OS schedule first so the two schedules cannot overlap." : "Allow restarts when needed in Host updates first.";
  card.previewWarning = strategy ? "Choose Validated only before scheduling cluster updates." : blocked ? reason : "";
  $("#automaticPlan").innerHTML = (strategy ? UI.callout("warn", "Automatic cluster updates need Validated only",
    "Change the cluster upgrade strategy or turn off automatic cluster updates.") + UI.button("Review strategy", "document.getElementById('validatedVersionsCard').scrollIntoView({block:'center'})") :
    blocked ? UI.callout("warn", "Check host settings", reason) + UI.button("Manage host updates", "osUpdates()") :
    UI.callout("info", title, detail)) +
    (!changed && active && saved.message ? UI.callout(saved.attention ? "warn" : "info", saved.attention ? "Review updates" : "Last check", esc(saved.message)) : "");
  $("#automaticSave").hidden = !can("admin") || !changed;
  if ($("#saveAutomatic")) $("#saveAutomatic").disabled = !!(blocked || strategy);
};

window.discardAutomaticUpdates = () => {
  const card = $("#automaticUpdates");
  delete card.dataset.editing;
  automaticUpdatesPaint({applies:true, automatic:card.savedSchedule, settings:card.osConfig});
};

window.saveAutomaticUpdates = async button => {
  const card = $("#automaticUpdates"), s = card.savedSchedule;
  const body = {security:$("#automatic_security").checked, cluster:$("#automatic_cluster").checked, soak_h:+$("#automaticHours").value,
    revision:s.revision, maintenance:STATE.data.appSettings?.updates?.maintenance || null, confirm:true};
  const choices = [body.security && "security fixes", body.cluster && "tested cluster updates"].filter(Boolean);
  const note = body.security ? "Homestead will manage security fixes and pause each host’s automatic installer." :
    (s.security ? "The previous host update policy will apply again." : "");
  const title = choices.length ? `Schedule ${choices.join(" and ")}?` : "Turn off automatic updates?";
  const detail = choices.length ? `${updateWindowText(body.maintenance)}\n\nHosts can restart one at a time. Homestead monitors the first host for ${body.soak_h} hour${body.soak_h === 1 ? "" : "s"}, including during manual host updates.\n\nIf a check fails or an app must stop, review the update in Jobs.` :
    "A step already in progress can finish. No new automatic updates will start.";
  if (!await ask([detail, note].filter(Boolean).join("\n\n"), {title:title, ok:"Save schedule"})) return;
  button.disabled = true;
  try {
    const result = await api("/api/os-updates/automatic", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
    delete card.dataset.editing;
    automaticUpdatesPaint({applies:true, automatic:result.automatic, settings:{...card.osConfig, soak_h:choices.length ? body.soak_h : card.osConfig.soak_h}});
    toast("Automatic updates saved", "ok");
    osUpdatesCardPaint();
  } catch (error) { button.disabled = false; toast(error.message, "bad"); }
};

// A replaced card drops an in-flight response and leaves polling to its successor.
window.osUpdatesCardPaint = async signal => {
  const card = $("#settingsHostUpdates");
  if (!card) return false;
  const read = ++osCardRead;
  const header = actions => `${UI.moduleHeader(`Host updates`, `Operating system packages, security updates and restarts`, `${actions}`)}`;
  try {
    const r = await api("/api/os-updates", signal ? { signal } : undefined);
    if (UI.pollCancelled(signal) || $("#settingsHostUpdates") !== card) return UI.pollCancelled(signal) || !$("#settingsHostUpdates") ? false : undefined;
    if (read !== osCardRead) return;
    const run = osUpdatesRunning(r);
    const following = !!(r.applies && (r.checking?.running || run));
    // Leave unrelated controls alone during long runs, including first-host monitoring.
    const progressOnly = signal && run && !r.checking?.running;
    if (typeof componentsCard === "function") {
      STATE.data.kernelUpdates = r;
      STATE.data.kernelUpdateError = false;
      if (!progressOnly && STATE.data.components && $("#settingsComponents")) $("#settingsComponents").outerHTML = componentsCard(STATE.data.components, true);
    }
    if (!signal) osUpdatesCheckFollow(following);
    if (!progressOnly) automaticUpdatesPaint(r);
    if (!r.applies) { card.innerHTML = header("") + osUpdatesUnavailableHtml(); return false; }
    const s = r.settings || {}, schedule = s.schedule || {};
    const last = run ? null : r.rollout || r.last;
    const days = OSU_DAYS.filter(([id]) => (schedule.days || []).includes(id)).map(([, label]) => label).join(", ");
    const windowText = schedule.enabled ? `${days} at ${String(schedule.hour ?? 0).padStart(2, "0")}:00 ${schedule.tz || ""}` : "Weekly window off";
    const check = r.checking || {};
    const manual = !r.automatic?.security && s.manage === "homestead" && schedule.enabled === false;
    const waiting = !run && !check.running ? securityHosts(r) : [];
    const moving = waiting.length && typeof currentCombinationMove === "function" && currentCombinationMove();
    const securityAction = !waiting.length ? "" : !can("admin")
      ? "Ask an administrator to review security updates."
      : moving ? "Wait for the cluster upgrade to finish."
      : UI.button("Review security updates", "reviewSecurityUpdates()", {kind:"pri", attrs:'data-need="admin"'});
    // Written only when the markup changed, so a button someone is on keeps focus while a check runs.
    paintPart(card, header(`${can("admin")
      ? UI.button(check.running ? "Checking hosts…" : "Check now", "osUpdatesCheckAll()", { icon: check.running ? "" : "refresh", id: "osuCheckAll", attrs: `data-need="admin"${check.running ? " disabled" : ""}` })
      : UI.button("Reload", "osUpdatesCardPaint()")}${can("admin")
      ? UI.button("All updates & settings", "osUpdates()", { attrs: 'data-need="admin"' }) : UI.chip("admin managed")}`) +
      `<div class="ui-stack">
        ${waiting.length ? `<div class="osu-security"><div><b>Security updates on ${osuHosts(waiting.length)}</b>
          <div class="small dim">${r.automatic?.security ? "Scheduled for the maintenance window." : "Install security fixes separately from other updates."}</div></div>
          <div>${securityAction}</div></div>` : ""}
        ${run ? UI.progress(Math.round((run.index || 0) * 100 / Math.max(1, (run.nodes || []).length)),
          {label: "Updating hosts one at a time", detail: run.message || ""}) : ""}
        ${last ? UI.callout(osLastTone(last), osUpdatesLastRun(last), `${esc(last.message || "")}${osUpdatesSkipLine(r, "<br>")}`)
          : !run && r.window_skip ? UI.callout("warn", "", osUpdatesSkipLine(r)) : ""}
        ${check.running ? UI.progress(Math.round(check.done.length * 100 / Math.max(1, check.hosts.length)),
          { label: "Reading every host again", detail: `${check.done.length} of ${check.hosts.length} · Each host refreshes its package lists first.` }) : ""}
        ${osUpdatesHostsHtml(r)}
        <p class="dim small">${r.automatic?.security ? "Homestead installs security fixes in the maintenance window." : manual ? "Homestead installs packages only when you start a host update."
          : (s.manage === "homestead" ? "Managed by Homestead" : "Each host controls its own automatic updates") + " · " + esc(windowText) + "."}
          ${(run?.restart || s.reboot) === "never" ? "Homestead leaves restarts to you." : "Homestead restarts a host only if required and safety checks pass."}</p>
      </div>`);
    if (window.applyRole) applyRole();
    return following ? undefined : false;
  } catch (e) {
    if (UI.pollCancelled(signal) || $("#settingsHostUpdates") !== card) return UI.pollCancelled(signal) || !$("#settingsHostUpdates") ? false : undefined;
    if (read !== osCardRead) return;
    automaticUpdatesPaint(null);
    osUpdatesCheckFollow(false);
    if (typeof componentsCard === "function") {
      STATE.data.kernelUpdates = null;
      STATE.data.kernelUpdateError = true;
      if (STATE.data.components && $("#settingsComponents")) $("#settingsComponents").outerHTML = componentsCard(STATE.data.components, true);
    }
    card.innerHTML = header(UI.button("Try again", "osUpdatesCardPaint()")) + UI.callout("bad", "The host update status could not be read.", esc(e.message));
    return false;
  }
};

// Every Ready host read again, package lists first (#371); the card
// repaints as each one finishes.
window.osUpdatesCheckAll = async () => {
  const button = $("#osuCheckAll");
  if (button) { button.disabled = true; button.textContent = "Checking hosts…"; }
  try {
    const r = await api("/api/os-updates/check", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    toast(r.checking?.hosts?.length ? `Reading ${r.checking.hosts.length} host${r.checking.hosts.length === 1 ? "" : "s"} again` : "No host is ready to read", r.checking?.hosts?.length ? "ok" : "warn");
  } catch (e) { toast(e.message, "bad"); }
  osUpdatesCardPaint();
};

window.osUpdates = async (child = false) => {
  (child ? childModal : modal)("OS updates", '<div class="empty"><span class="spin2"></span> reading every host</div>', true);
  let r;
  // With the hosts the first-host setting may name: read here only, not by the polls (#1652).
  try { r = await api("/api/os-updates?choices=1"); }
  catch (e) { $("#mbody").innerHTML = UI.callout("bad", "The OS update settings could not be read.", esc(e.message)); return; }
  if (!r.applies) {
    $("#mbody").innerHTML = osUpdatesUnavailableHtml();
    return;
  }
  const s = r.settings, run = osUpdatesRunning(r);
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "this browser's time";
  $("#mbody").innerHTML = `<div class="ui-stack">
    <div id="osu_status">${osUpdatesStatusHtml(r)}</div>
    <div id="osu_hosts">${osUpdatesHostsHtml(r, true)}</div>
    ${UI.section("Settings", `
      ${r.automatic?.security ? UI.callout("info", "Security updates are scheduled", "Homestead pauses automatic updates on each host. The installer setting below applies again when the security schedule is off.") : ""}
      <div class="f"><label>Who installs updates ${tip("Ubuntu's unattended-upgrades installs security updates on each host automatically, and with Automatic-Reboot it restarts the host without draining it. Homestead pauses it only while it updates hosts itself. If Homestead is chosen, it turns unattended-upgrades off on every host and installs updates itself, one host at a time, with its review and drain before each restart.")}</label>
        <select id="osu_manage">
          <option value="ubuntu" ${s.manage === "ubuntu" ? "selected" : ""}>Each host automatically (Ubuntu's automatic updates)</option>
          <option value="homestead" ${s.manage === "homestead" ? "selected" : ""}>Homestead, one host at a time</option></select></div>
      <label class="switch"><input type="checkbox" id="osu_on" ${s.schedule.enabled ? "checked" : ""} ${r.automatic?.cluster || r.automatic?.security ? "disabled" : ""} onchange="osUpdatesWindow()"> <span>Weekly schedule for all OS updates</span></label>
      <div id="osu_window" ${s.schedule.enabled ? "" : "hidden"}>
        <div class="osu-days">${OSU_DAYS.map(([id, label]) => `<label class="check"><input type="checkbox" value="${id}" ${s.schedule.days.includes(id) ? "checked" : ""}> ${label}</label>`).join("")}</div>
        <div class="f"><label>Starting at (${esc(tz)})</label><select id="osu_hour">${Array.from({ length: 24 }, (_, h) =>
          `<option value="${h}" ${s.schedule.hour === h ? "selected" : ""}>${String(h).padStart(2, "0")}:00</option>`).join("")}</select></div>
        <div class="dim xs">Kernel updates install in the window too, with no review of each run. Under Validated only, only tested kernels install.</div></div>
      <div class="f"><label>Restarts</label><select id="osu_reboot">
        <option value="when-needed" ${s.reboot === "when-needed" ? "selected" : ""}>When an update needs one, drained first</option>
        <option value="never" ${s.reboot === "never" ? "selected" : ""}>Never (hosts are restarted manually)</option></select></div>
      <label class="check"><input type="checkbox" id="osu_one_copy" ${s.one_copy ? "checked" : ""}> Restart a host when every volume keeps a healthy copy on another host ${tip("Its volumes stay available on that copy until the host is back and Longhorn rebuilds theirs. An update never restarts a host that holds a volume's only healthy copy.")}</label>
      <label class="check"><input type="checkbox" id="osu_host_data" ${s.host_data ? "checked" : ""}> Restart hosts with apps that keep data on the host ${tip("Such an app is away while its host restarts. Off, an update skips that host and says so.")}</label>
      ${osUpdatesFirstHostFields(s, r.canary_choices || [])}
      ${UI.actions(UI.button("Save settings", "osUpdatesSave()", { id: "osu_save", attrs: 'data-need="admin"' }))}`)}
    ${UI.more("What an update does", `<p class="small">Updates run one host at a time, on every host or on the chosen ones, with the host running the leading Homestead last. Restarts use the Host actions checks. Running VMs, a single voting host, a volume's only healthy copy, or anything that would stop the drain can prevent a restart, and that host then waits for an admin. A restart that leaves volumes on one healthy copy is asked first, unless the setting above allows it. A host with apps that keep data on the host also waits for an admin, unless its setting allows it. Hosts are drained within their disruption budgets, and uncordoned once ready with healthy storage. A failed installation stops the queue. Ubuntu's automatic updates pause on every host during the run.</p>`)}
    <div id="osu_run">${osUpdatesRunActions(run, r)}</div></div>`;
  if (window.applyRole) applyRole();
  osUpdatesFollow(run);
};

/* The first host of an update of several hosts and how long the others wait
   for it (#1652). The host running Homestead's leader is never offered; a saved
   host that cannot go first now stays shown, so saving does not drop it unseen. */
const OSU_WAITS = [0, 1, 6, 12, 24, 48];
// A run's wait in seconds: its own (0 is no wait), or a day for one saved before #1652.
const osuWait = s => (typeof s === "number" && s >= 0 ? s : 24 * 3600);
function osUpdatesFirstHostFields(s, choices) {
  const saved = s.canary || "", wait = s.soak_h ?? 24;
  const hosts = choices.map(name => `<option value="${esc(name)}"${name === saved ? " selected" : ""}>${esc(name)}</option>`).join("")
    + (saved && !choices.includes(saved) ? `<option value="${esc(saved)}" selected>${esc(saved)} (cannot go first now)</option>` : "");
  return `<div class="f"><label for="osu_canary">First host ${tip("In an update of several hosts, this host is updated first. The other hosts follow once it has passed its checks, after the wait below. The host running Homestead's leader never goes first, and Automatic takes the host with the fewest apps.")}</label>
      <select id="osu_canary"><option value=""${saved ? "" : " selected"}>Automatic (fewest apps)</option>${hosts}</select></div>
    <div class="f"><label for="osu_soak">Wait before the other hosts</label><select id="osu_soak">${OSU_WAITS.map(h =>
      `<option value="${h}"${h === wait ? " selected" : ""}>${h ? `${h} h` : "No wait"}</option>`).join("")}</select></div>`;
}
const osUpdatesRunning = r => r.rollout && r.rollout.status === "running" ? r.rollout : null;
const osuHosts = n => `${n} host${n === 1 ? "" : "s"}`;
function osUpdatesStatusHtml(r) {
  const run = osUpdatesRunning(r), last = r.rollout && !run ? r.rollout : null;
  const results = rollout => (rollout.results || []).map(x => `<li><b>${esc(x.node)}</b> · ${esc(x.note)}</li>`).join("");
  if (run) return `${UI.progress(Math.round((run.index || 0) * 100 / Math.max(1, run.nodes.length)),
      { label: run.nodes.length === 1 ? `Updating ${run.nodes[0]}` : `Updating ${osuHosts(run.nodes.length)}, one at a time`, detail: run.message || "" })}
    ${run.os_monitoring ? osMonitoringAction(run.os_monitoring) : ""}
    ${results(run) ? `<ul class="osu-results small">${results(run)}</ul>` : ""}
    ${osUpdatesHoldsHtml(run)}`;
  // The last run as a notice: a failed one is an error, the rest information (UI.callout).
  return last ? UI.callout(osLastTone(last),
      { html: `${esc(osUpdatesLastRun(last))}${last.finished ? ` · ${esc(hostOsAge(last.finished))}` : ""}` },
      `${esc(last.message || "")}${osUpdatesSkipLine(r, last.message ? "<br>" : "")}`, { className: "small" })
    : r.window_skip ? `<div class="note small">${osUpdatesSkipLine(r)}</div>` : "";
}
// The weekly window something was in the way of, until a window or every host runs.
const osUpdatesSkipLine = (r, before = "") => !r.window_skip ? "" : r.window_skip.blip
  ? `${before}<b>The window has not started yet, because ${esc(r.window_skip.why)}.</b> It checks again every few minutes during its hour.`
  : `${before}<b>The window was skipped because ${esc(r.window_skip.why)}</b> · ${esc(hostOsAge(r.window_skip.last_try))}`;
// A hold that has kept failing during the run: that host could restart itself.
function osUpdatesHoldsHtml(run) {
  const failing = Object.entries(run.hold_failed || {}).filter(([, row]) => row.noted);
  return failing.length ? UI.callout("bad", `Automatic updates could not be held on ${failing.map(([name]) => name).join(", ")}`,
    `Homestead will only restart the next host once automatic updates are paused. ${esc(failing[0][1].error || "")}`, { className: "small" }) : "";
}
// A run of the hosts someone chose, not of every host.
const osuSmaller = run => run.reason === "asked-hosts" && (run.nodes || []).length;
const osRestartDeferred = last => last.status === "succeeded" && last.results?.some(row => row.restart_needed);
const osLastTone = last => last.status === "failed" ? "bad" : osRestartDeferred(last) ? "warn" : "info";
const osUpdatesLastRun = last => osRestartDeferred(last) ? "Last update left a restart pending"
  : osuSmaller(last) ? `Last run: ${last.nodes.join(", ")}, ${last.status || "finished"}` : `Last run ${last.status || "finished"}`;
// A run that stopped after its first host (homestead_os_rollout.stopped_after_first), which Continue finishes.
const osUpdatesContinuable = r => {
  const last = r?.rollout;
  return last && last.status === "stopped" && !last.reviewed_security && !last.automatic && last.canary && (last.canary_failed || last.canary_unrestarted) ? last : null;
};
// The hosts the last run left for the one-copy question (#1696): its two answers open their review.
const osuOneCopyLeft = r => r?.rollout && r.rollout.status !== "running"
  ? (r.rollout.results || []).filter(x => x.one_copy && x.restart_needed).map(x => x.node) : [];
const osuOneCopyButtons = nodes => {
  const list = `[${nodes.map(jsArg).join(",")}]`;
  return UI.button("Allow this time…", `osUpdatesAllowOneCopy("once",${list})`, { attrs: 'data-need="admin"' })
    + UI.button("Always allow…", `osUpdatesAllowOneCopy("always",${list})`, { attrs: 'data-need="admin"' });
};
// A run of one host has nothing to stop after, unless it is waiting for its restart.
const osUpdatesRunActions = (run, r) => run
  ? (run.node?.waiting ? UI.actions(UI.button("Stop and leave this host", "osUpdatesStop()", { attrs: 'data-need="admin"' }))
    : run.nodes.length === 1 ? "" : UI.actions(UI.button("Stop after this host", "osUpdatesStop()", { attrs: 'data-need="admin"' })))
  : !osUpdatesContinuable(r) && osuOneCopyLeft(r).length
    ? UI.actions(osuOneCopyButtons(osuOneCopyLeft(r))
      + UI.button("Update every host now", "osUpdatesStart()", { kind: "pri", attrs: 'data-need="admin"' }))
  : osUpdatesContinuable(r)
    ? UI.actions(UI.button("Update every host now", "osUpdatesStart()", { attrs: 'data-need="admin"' })
      + UI.button("Continue the update…", "osUpdatesContinue()", { kind: "pri", attrs: 'data-need="admin"' }))
  : UI.actions(UI.button("Update every host now", "osUpdatesStart()", { kind: "pri", attrs: 'data-need="admin"' }));

/* Continue a run that stopped after its first host: that host again, restarted
   if it still needs it, with the time it has already run its updates counted,
   then the hosts it left alone. What holds each host is read now. */
const osuSpan = seconds => seconds >= 3600 ? `${Math.floor(seconds / 3600)} h` : `${Math.max(1, Math.floor(seconds / 60))} min`;
function osUpdatesContinueHtml(review) {
  const first = review.hosts.find(h => h.node === review.canary) || review.hosts[0];
  const rest = review.hosts.filter(h => h !== first).map(h => h.node);
  // The stopped run's own wait; a day for one saved before it could be chosen (#1652).
  const wait = osuWait(review.soak_s), left = Math.max(0, wait - (review.credit_s || 0));
  const span = wait === 24 * 3600 ? "a day" : osuSpan(wait);
  // With restarts set to never, the run restarts nothing: neither said nor held.
  const restarts = first.reboot && review.restart_policy !== "never";
  const restart = restarts ? "restarts it first, then " : "";
  const watch = !wait ? "checks it once more,"
    : !left ? `checks it once more, as it has already run its updates for ${span},`
    : review.credit_s ? `watches it for ${osuSpan(left)} more, as it has already run its updates for ${osuSpan(review.credit_s)},`
    : `watches it for ${span},`;
  const others = review.hosts.filter(h => h !== first);
  // A restart an update cannot do (one only a person can accept) would stop the run again at once.
  // The one-copy question is answered here instead (#1696).
  const held = !review.blocked && restarts && first.restart_refusal && !first.restart_may_clear && !first.restart_unread && !first.one_copy_ask;
  const asked = restarts && first.one_copy_ask && osuOneCopyHosts(review).length > 0;
  return `<div class="ui-stack">
    ${review.blocked ? UI.callout("bad", "This cannot continue now.", esc(review.blocked)) : ""}
    ${held ? UI.callout("warn", `An update cannot restart ${first.node} yet, so continuing now would stop again.`,
      "Restart it with Restart host…, which can accept what an update cannot, then continue.",
      { actions: UI.button("Restart host…", `nodePowerReview(${jsArg(first.node)},"reboot")`, { attrs: 'data-need="admin"' }) }) : ""}
    ${UI.lead(`The update stopped after <b>${esc(first.node)}</b>. Continuing ${restart}${watch} and then updates ${rest.length
      ? rest.map(n => `<b>${esc(n)}</b>`).join(", then ") : "no other host"}, one at a time.`)}
    ${UI.section(first.node, osUpdatesReviewHost(first, true, true))}
    ${others.length ? UI.more(`The other ${osuHosts(others.length)}`, others.map(h => UI.section(h.node, osUpdatesReviewHost(h, true, true))).join(""), false, "osu-continue-others") : ""}
    ${restarts ? osUpdatesOneCopyField(review, null, !first.one_copy_ask) : ""}
    ${review.stopped ? UI.more("Why it stopped", `<p class="small">${esc(review.stopped)}</p>`) : ""}
    ${UI.actions(UI.button("Cancel", "modalBack()", { attrs: 'data-dialog-dismiss="true"' })
      + UI.button("Continue the update", "osUpdatesContinueApply()", { kind: "pri", id: "osu_continue_go", attrs: 'data-need="admin"', disabled: !!review.blocked || held || asked }))}
  </div>`;
}
let osuContinueReview = null;
// Continue's one-copy question has no answer until one is picked (#1696).
window.osuOneCopyPicked = select => { const go = $("#osu_continue_go"); if (go) go.disabled = !select.value || !!osuContinueReview?.blocked; };
window.osUpdatesContinue = async () => {
  if ($("#osu_continue_go")) $("#mbody").innerHTML = OSU_REVIEW_LOADING;
  else childModal("Continue the OS update", OSU_REVIEW_LOADING, true);
  try { osuContinueReview = await api("/api/os-updates/continue"); }
  catch (e) { $("#mbody").innerHTML = UI.callout("bad", "The stopped update could not be checked.", esc(e.message)); return; }
  $("#mbody").innerHTML = osUpdatesContinueHtml(osuContinueReview);
  if (window.applyRole) applyRole();
};
window.osUpdatesContinueApply = async () => {
  const review = osuContinueReview, button = $("#osu_continue_go");
  if (!review || !button) return;
  button.disabled = true;
  button.textContent = "Continuing…";
  try {
    const r = await api("/api/os-updates/continue", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ review_token: review.review_token, continues: review.continues, ...osuOneCopyAnswer() }) });
    if (r.operation && window.noteOperation) noteOperation(r.operation);
    toast(r.detail, "ok");
    closeModal(false);
    osUpdates();
    osUpdatesCardPaint();
  } catch (e) {
    // Something changed, or the answer was lost: the review is used up, so read it again.
    toast(e.message, "bad");
    osUpdatesContinue();
  }
};

/* The ticked hosts, and the button that takes them to their review. */
const osUpdatesTicked = () => [...$$("input[data-osu-pick]")].filter(box => box.checked).map(box => box.dataset.osuPick);
window.osUpdatesPicked = () => {
  const button = $("#osu_picked"), count = osUpdatesTicked().length;
  if (!button) return;
  button.hidden = !count;
  button.textContent = `Update ${count} selected host${count === 1 ? "" : "s"}…`;
};
window.osUpdatesReviewPicked = () => osUpdatesReview(osUpdatesTicked());

/* The review before a run of chosen hosts: what installs, whether a restart is
   likely, and what the restart checks say today, before anything starts. A
   restart they would refuse is not offered here: that host would restart before
   it has installed. It installs, it waits, and its row then offers Restart…. */
const OSU_REVIEW_TITLE = nodes => nodes === null ? "Review every host" : nodes.length === 1 ? `Update ${nodes[0]}` : `Update ${osuHosts(nodes.length)}`;
const OSU_REVIEW_LOADING = '<div id="osuReviewLoading" class="osu-loading" role="status"><span class="spin2"></span> Checking host updates…</div>';
/* One notice per dialog: a lone host's verdict is the notice, while several
   hosts', or one under "can't start", are plain lines. The verdict answers
   "After installing" (#1494). A restart refused is a line per reason: its
   count first, what clears it and the names once opened, and the next step
   as a line of its own. Several hosts' say the title, the rest behind More. */
const OSU_NEXT = "After the updates install, press Restart host… on this host's row to review and restart it.";
const OSU_NEXT_IF = "If it does not, press Restart host… on this host's row after the updates install.";
/* The one-copy question (#1696): a host whose only hold is that its restart leaves
   volumes on one healthy copy, on another host, until it is back. Both answers
   say where the setting is: the verdict's next step and the field's tip. Continuing a stopped run offers no "leave": that
   would stop it again at once. Nor a preselected answer: Continue waits until one is picked. */
const OSU_ONE_COPY_WHERE = "The setting is under Settings on the OS updates card.";
// The answer as sent: none when it was not asked, or this run restarts nothing.
const osuOneCopyAnswer = () => {
  const answer = $("#osu_review_restart")?.value === "never" ? "" : $("#osu_review_one_copy")?.value || "";
  return answer ? { one_copy: answer } : {};
};
const osuOneCopyHosts = review => review.one_copy ? [] : review.hosts.filter(h => h.one_copy_ask).map(h => h.node);
function osUpdatesOneCopyField(review, chosen, leave = true) {
  const hosts = osuOneCopyHosts(review);
  if (!hosts.length) return "";
  const one = hosts.length === 1, pick = chosen ?? "";
  const answers = [leave ? ["", `Leave ${one ? "it" : "them"} unrestarted`] : ["", "Choose…", true], ["once", "Allow this time"], ["always", "Always allow"]];
  return `<div class="f osu-one-copy"><label for="osu_review_one_copy">One-copy restarts ${tip(`Restarting ${one ? hosts[0] : hosts.join(", ")} leaves volumes on one healthy copy, on another host, until ${one ? "it is" : "they are"} back. They stay available. Always allow turns on the setting "Restart a host when every volume keeps a healthy copy on another host". ${OSU_ONE_COPY_WHERE}`)}</label>
    <select id="osu_review_one_copy"${leave ? "" : ' onchange="osuOneCopyPicked(this)"'}>${answers.map(([value, label, none]) =>
      `<option value="${value}"${value === pick ? " selected" : ""}${none ? " disabled" : ""}>${label}</option>`).join("")}</select></div>`;
}
// A drain blocker's names are its rows, each a sentence; the others' are names.
function osUpdatesReasonNames(r) {
  const names = r.names || [], count = r.count ?? null;
  if (!names.length) return "";
  if (String(r.kind || "").startsWith("drain-") || count === null) return names.map(n => /[.!?]$/.test(n) ? n : `${n}.`).join(" ");
  return `${names.length < count ? `The first ${names.length}: ` : ""}${names.join(", ")}.`;
}
function osUpdatesVerdict(h, plain) {
  const pending = h.restart_reasons?.some(r => r?.kind === "pending-kernel");
  if (h.restart_refusal && (!h.restart_unread || pending)) {
    const reasons = (h.restart_reasons || []).filter(r => r && r.text);
    const rebuilding = reasons.some(r => r.kind === "rebuilding");
    const title = pending ? `Automatic restart paused on ${h.node}.`
      : h.one_copy_ask ? `Restarting ${h.node} leaves volumes on one healthy copy until it is back.`
      : h.restart_may_clear && rebuilding ? `A restart on ${h.node} waits for copies to finish rebuilding.`
      : h.restart_may_clear ? `A restart on ${h.node} may wait up to 15 minutes.`
      : `Manual restart required if prompted on ${h.node}.`;
    // Plain text: UI.notices and the lines below escape it.
    const lines = reasons.length ? reasons.map(r => ({ short: r.text, more: [r.clears, osUpdatesReasonNames(r)].filter(Boolean).join(" ") }))
      : [{ short: `${h.restart_refusal.replace(/^./, c => c.toUpperCase()).replace(/\.$/, "")}.`, whole: true }];
    if (pending && h.restart_unread) lines.push({ short: "Other restart checks could not be read.", more: h.restart_unread });
    const next = pending ? "Other updates can still install. Review the pending kernel in Host updates before restarting."
      : h.one_copy_ask ? `Allow it below. ${OSU_ONE_COPY_WHERE}`
      : h.restart_may_clear ? `This can clear by itself. ${OSU_NEXT_IF}` : OSU_NEXT;
    // The next step stays under the bar, read before it is opened. An older
    // server's one sentence: the notice cuts its short line itself.
    if (!plain) return UI.notices(lines.map(line => [h.restart_may_clear || h.one_copy_ask ? "info" : "warn", line.whole ? line.short : line]), title,
      { actions: `<p class="small osu-next">${esc(next)}</p>` });
    const what = reasons.length ? `The ${reasons.length} reason${reasons.length === 1 ? "" : "s"}, and what to do` : "Why, and what to do";
    return `<p class="small"><b>${esc(title)}</b></p>${UI.more(what, `<ul class="small osu-reasons">${lines.map(line =>
      `<li class="osu-reason">${esc(line.short)}${line.more ? ` ${esc(line.more)}` : ""}</li>`).join("")}</ul><p class="small osu-next">${esc(next)}</p>`,
      false, `osu-why-${h.node}`)}`;
  }
  const [kind, title, body] = h.restart_unread ? ["warn", "The restart checks could not be read.", `${esc(h.restart_unread)} The updates still install, and a restart is checked when it is due.`]
    : ["info", "Restart checks passed.", plain ? "" : "It is drained, restarted, and uncordoned once it is ready with healthy volumes."];
  return plain ? `<p class="small"><b>${esc(title)}</b>${body ? ` ${body}` : ""}</p>` : UI.callout(kind, title, body);
}
function osUpdatesReviewHost(h, several, plain) {
  const count = h.updates.length;
  const restart = h.reboot ? `${UI.chip("needed", "warn")} <span class="dim xs">${esc(h.reboot_for || "to finish an update")}</span>`
    : h.kernel_update?.kernel ? `${UI.chip("needed", "warn")} <span class="dim xs">to start the tested kernel</span>`
    : h.updates.some(u => HOS_KERNEL.test(u.name)) ? `${UI.chip("likely", "warn")} <span class="dim xs">a kernel update is in the list</span>`
    : "Only if needed";
  return `${UI.facts([["Updates", count ? `${count} waiting ${h.security ? UI.chip(`${h.security} security`, "warn") : ""}` : h.kernel_update?.kernel ? "Tested kernel update" : h.reboot ? "Installed" : "Up to date"], ["Restart", restart],
      h.homestead_here ? ["Homestead's leader", `${UI.chip("runs on this host", "info")} <span class="dim xs">This page may go offline briefly during restart. Updates continue.${several ? " It is updated last." : ""}</span>`] : null])}
    ${h.kernel_update?.reason && h.kernel_update.pending_package ? UI.callout("warn", "Kernel held",
      `${esc(h.kernel_update.pending_package)} requires a tested update for this cluster. Other OS fixes can proceed.`) : ""}
    ${count ? UI.more(`The ${count} update${count === 1 ? "" : "s"}`, `<div class="hos-updates">${h.updates.slice(0, 300).map(u => UI.chip(u.name, u.security ? "warn" : "neutral")).join("")}</div>`, false, `osu-${h.node}`) : ""}
    ${several ? `<div class="osu-verdict">${osUpdatesVerdict(h, plain)}</div>` : ""}
    ${h.will_stop?.length ? `<p class="small">${esc(`These apps stop while the host restarts: ${h.will_stop.join(", ")}.`)}</p>` : ""}
    ${h.unclean_restart ? `<p class="small dim">${esc(h.unclean_restart)}</p>` : ""}`;
}
function kernelUpdateReview(update) {
  return rollingKernelReview(update.source_id, update.target_id, update.run);
}
/* This run's first host (#1652): the setting's, or automatic when it cannot go
   first (the review says why). Changing it changes the order said above it. */
const osuOrder = (review, first) => {
  const names = review.hosts.map(h => h.node), lead = first || review.first_host?.auto;
  return (names.includes(lead) ? [lead, ...names.filter(n => n !== lead)] : names).map(n => `<b>${esc(n)}</b>`).join(", then ");
};
function osUpdatesReviewFirstHtml(review, picked) {
  const first = review.first_host || {}, choices = first.choices || [];
  if (review.hosts.length < 2 || !choices.length) return "";
  const wait = osuWait(review.soak_s);
  return `<div class="f"><label for="osu_review_first">First host ${tip(`The other hosts follow once it has passed its checks${!wait ? "" : ` for ${wait === 24 * 3600 ? "a day" : osuSpan(wait)}`}. This choice is for this update only.`)}</label>
      <select id="osu_review_first" onchange="osUpdatesReviewFirst()"><option value=""${picked ? "" : " selected"}>Automatic (fewest apps): ${esc(first.auto || "")}</option>${
      choices.map(n => `<option value="${esc(n)}"${n === picked ? " selected" : ""}>${esc(n)}</option>`).join("")}</select>
      ${first.fallback ? `<p class="small dim">${esc(first.fallback)}</p>` : ""}</div>`;
}
const securityHosts = report => Object.entries(report.hosts || {}).filter(([,h]) => h.security > 0 && !h.upgrading).map(([name]) => name);
window.reviewSecurityUpdates = (host = "") => {
  if (!can("admin")) return;
  osuOneCopyChosen = null;
  return OSU_REVIEW().open({security:true, host});
};
function securityReviewHtml(review) {
  const hosts = review.hosts, wait = hosts.length > 1 && osuWait(review.soak_s);
  return `<div class="ui-stack osu-security-review">
    ${review.blocked ? UI.callout("warn", "Cannot start yet", esc(review.blocked)) : ""}
    <div><b>Security fixes only</b><div class="small dim">No kernel upgrades. If a restart is needed, the job stops and leaves the host running.</div></div>
    <div class="osu-steps">${hosts.map((h,i) => `<div class="osu-step">
      <span class="osu-num">${i+1}</span><div><b>${esc(h.node)}</b>
      ${UI.more(`${h.updates.length} security update${h.updates.length === 1 ? "" : "s"}`, `<div class="hos-updates">${h.updates.map(u=>UI.chip(u.name)).join("")}</div>`, false, `osu-${h.node}`)}
      </div></div>${!i && wait ? `<div class="osu-watch">Monitor ${esc(h.node)} for ${esc(osuSpan(wait))}</div>` : ""}`).join("")}</div>
    <div class="small dim">${hosts.length > 1 ? "Homestead checks each host before moving to the next. " : ""}Follow progress in Jobs.</div>
    ${UI.actions(UI.button("Cancel", "closeModal()", {attrs:'data-dialog-dismiss="true"'}) +
      UI.button("Install security updates", "osUpdatesReviewedApply()", {kind:"pri", id:"osu_review_go", attrs:'data-need="admin"', disabled:!!review.blocked}))}
    </div>`;
}
function changedReview(before, after) {
  const differences = [];
  for (const host of after.hosts) {
    const old = before.hosts.find(h => h.node === host.node);
    const packages = h => JSON.stringify(h.updates.map(u => [u.name,u.version,!!u.security]).sort());
    if (!old || packages(old) !== packages(host) || old.security !== host.security) differences.push(`Packages changed on ${host.node}.`);
    else if (old.restart_refusal !== host.restart_refusal || old.reboot !== host.reboot || !!old.restart_unread !== !!host.restart_unread)
      differences.push(`Restart checks changed on ${host.node}.`);
    else if (old.kernel_update?.target_id !== host.kernel_update?.target_id) differences.push(`Kernel update changed on ${host.node}.`);
  }
  if (before.soak_s !== after.soak_s || before.first_host?.name !== after.first_host?.name) differences.push("The first host or monitoring time changed.");
  return UI.callout("warn","Review updated · nothing started",esc((differences.join(" ") || "The previous approval is out of date.") + " Check the new plan before installing."));
}
function osUpdatesReviewHtml(review, restart, chosen, oneCopy) {
  const names = review.hosts.map(h => h.node), several = names.length > 1;
  const saved = review.first_host || {}, first = chosen ?? ((saved.choices || []).includes(saved.chosen) ? saved.chosen : "");
  const others = "The other hosts' automatic updates wait until this finishes.";
  const kernels = [...new Map(review.hosts.filter(h => h.kernel_update?.kernel).map(h =>
    [JSON.stringify([h.kernel_update.source_id,h.kernel_update.target_id]), h.kernel_update])).values()];
  return `<div class="ui-stack">
    ${review.blocked ? UI.callout("bad", "This cannot start now.", esc(review.blocked)) : ""}
    ${UI.lead(several
      ? `Update <span id="osu_review_order">${osuOrder(review, first)}</span>, one at a time. A failure stops the run. Other hosts pause automatic updates.`
      : `Update <b>${esc(names[0])}</b>. ${others}`)}
    ${several && osuWait(review.soak_s) ? `<p class="small">Monitor the first host for ${esc(osuSpan(osuWait(review.soak_s)))}.</p>` : ""}
    ${kernels.map(kernelUpdateReview).join("")}

    ${review.hosts.map(h => several ? UI.section(h.node, osUpdatesReviewHost(h, true, true)) : osUpdatesReviewHost(h, false, !!review.blocked)).join("")}
    <div class="f"><label for="osu_review_restart">After installing</label><select id="osu_review_restart" onchange="osUpdatesReviewRestart()">
      <option value="when-needed"${restart === "when-needed" ? " selected" : ""}>Restart ${several ? "a host" : "it"} if an update needs one, drained first</option>
      <option value="never"${restart === "never" ? " selected" : ""}>Do not restart (restart manually)</option></select></div>
    ${osUpdatesOneCopyField(review, oneCopy)}
    ${several ? UI.more("First host and storage preparation", osUpdatesReviewFirstHtml(review, first) +
      `<div class="osu-prep">${UI.button("Prepare storage for faster restarts", `restartPrep(${JSON.stringify(names)})`, {attrs:'data-need="admin"'})}</div>`) : ""}
    ${several ? "" : `<div class="osu-verdict">${osUpdatesVerdict(review.hosts[0], !!review.blocked)}</div>`}
    ${UI.actions(UI.button("Cancel", "modalBack()", { attrs: 'data-dialog-dismiss="true"' })
      + UI.button(OSU_REVIEW_TITLE(names), "osUpdatesReviewedApply()", { kind: "pri", id: "osu_review_go", attrs: 'data-need="admin"', disabled: !!review.blocked }))}
  </div>`;
}
let osuReviewFlow = null;
// What the person chose for this run, kept across a redraw of the same review.
let osuRestartChosen = null, osuFirstChosen = null, osuOneCopyChosen = null;
const OSU_REVIEW = () => osuReviewFlow ||= UI.reviewFlow({
  // Reading again from the review itself redraws it, not another dialog on top.
  loading: nodes => {
    if (nodes?.previous) {
      osuOneCopyChosen = null;
      return;
    }
    if (nodes?.security) {
      osuFirstChosen = osuRestartChosen = null;
      modal(nodes.host ? `Security updates · ${nodes.host}` : "Security updates", OSU_REVIEW_LOADING);
      return;
    }
    osuRestartChosen = $("#osu_review_go") ? $("#osu_review_restart")?.value || null : null;
    osuFirstChosen = $("#osu_review_go") ? $("#osu_review_first")?.value ?? null : null;
    if ($("#osu_review_go")) {
      osuOneCopyChosen = $("#osu_review_one_copy")?.value ?? osuOneCopyChosen;
      $("#osu_review_go").disabled = true;
      $("#mbody").innerHTML = OSU_REVIEW_LOADING;
    } else childModal(OSU_REVIEW_TITLE(nodes), OSU_REVIEW_LOADING, true);
  },
  live: () => !!$("#osuReviewLoading") || !!$("#osu_review_go"),
  preview: async requested => {
    let nodes = requested?.previous ? requested.previous.hosts.map(h => h.node) : requested;
    if (requested?.security && !requested.previous) {
      const report = await api("/api/os-updates");
      if (osUpdatesRunning(report) || report.checking?.running) throw Error("An update or check is running. Wait for it to finish, then try again.");
      nodes = securityHosts(report).filter(name => !requested.host || name === requested.host);
      if (!nodes.length) throw Error("No hosts have security updates waiting. Check Host updates for current status.");
    }
    if (requested === null) {
      const inventory = await api("/api/nodes");
      if (!Array.isArray(inventory) || !inventory.length || inventory.some(h => !h?.name)) throw Error("The full host list could not be read. Refresh Hosts and try again.");
      nodes = inventory.map(h => h.name);
    }
    const query = new URLSearchParams(nodes.map(node => ["node", node]));
    if (requested?.security) query.set("scope","security");
    const review = requested?.fresh || await api(`/api/os-updates/preview?${query}`);
    if (requested?.security && (review.restart_policy !== "never" || review.hosts.some(h =>
        h.kernel_update?.kernel || h.updates.some(u => !u.security) || (!review.blocked && !h.updates.length)))) {
      throw Error("Cannot confirm a security-only update. Check host updates again.");
    }
    if (!!requested?.security !== !!review.security_only || !review.review_token || review.hosts.length !== nodes.length ||
        !nodes.every(n => review.hosts.some(h=>h.node===n))) throw Error("The update review is incomplete. Reload Homestead and check again.");
    if (requested === null && review.hosts.some(h => !h.at)) {
      throw Error("Package information is missing for one or more hosts. Use Check now under Host updates, then review every host again.");
    }
    if (review.hosts.some(h => h.kernel_update?.kernel && !kernelUpdateReview(h.kernel_update))) {
      STATE.data.validated = await api("/api/updates/validated");
      if (review.hosts.some(h => h.kernel_update?.kernel && !kernelUpdateReview(h.kernel_update))) {
        throw Error("The signed kernel upgrade has changed. Check host updates again.");
      }
    }
    return review;
  },
  render: (review, input) => {
    const notice = input?.previous ? changedReview(input.previous, review) : "";
    $("#mbody").innerHTML = notice + (review.security_only ? securityReviewHtml(review) : osUpdatesReviewHtml(review, osuRestartChosen || review.restart_policy,
      osuFirstChosen !== null && (osuFirstChosen === "" || (review.first_host?.choices || []).includes(osuFirstChosen)) ? osuFirstChosen : undefined,
      osuOneCopyChosen));
    if (notice) {
      $("#mbody").scrollTop = 0;
      $("#mbody").querySelector?.(".ui-callout")?.scrollIntoView?.({block:"nearest"});
    }
    if (window.applyRole) applyRole();
    osUpdatesReviewRestart();
    OSU_REVIEW().ready();
  },
  failed: error => { $("#mbody").innerHTML = UI.callout("bad", "These hosts could not be checked.", esc(error.message)); },
  blocked: review => !!review.blocked,
  button: "osu_review_go",
  apply: async review => {
    const button = $("#osu_review_go");
    button.disabled = true;
    button.textContent = "Starting…";
    const r = await api("/api/os-updates/start", { method: "POST", headers: { "Content-Type": "application/json" },
      // No first host on a run of one: the server then has none to choose.
      body: JSON.stringify(review.security_only ?
        { nodes: review.hosts.map(h => h.node), scope:"security", restart:"never", review_token:review.review_token } :
        { nodes: review.hosts.map(h => h.node), restart: $("#osu_review_restart").value, review_token: review.review_token,
        canary: $("#osu_review_first")?.value, ...osuOneCopyAnswer() }) });
    if (r.operation && window.noteOperation) noteOperation(r.operation);
    toast(r.detail, "ok");
    closeModal(false);
    if (review.security_only) {
      if (r.operation?.id && window.openJob) openJob(r.operation.id);
    } else osUpdates();
    osUpdatesCardPaint();
  },
  conflict: (error, review) => {
    // Use the fresh review in the refusal. Never retry a write or reuse a one-copy approval.
    const next = error.body?.preview;
    osuRestartChosen = $("#osu_review_restart")?.value;
    osuFirstChosen = $("#osu_review_first")?.value;
    return OSU_REVIEW().open({previous:review, security:review.security_only, fresh:next?.review_token ? next : null});
  },
});
window.osUpdatesReview = nodes => { osuOneCopyChosen = null; return OSU_REVIEW().open(nodes); };
// Allow this time or Always allow, for the hosts a run left (#1696): their review, with that answer chosen.
window.osUpdatesAllowOneCopy = (answer, nodes) => { osuOneCopyChosen = answer; return OSU_REVIEW().open(nodes); };
// With "do not restart", what the restart checks say is not this run's question.
window.osUpdatesReviewRestart = () => {
  const never = $("#osu_review_restart")?.value === "never";
  [...$$(".osu-verdict"), ...$$(".osu-one-copy"), ...$$(".osu-prep")].forEach(box => { box.hidden = never; });
};
window.osUpdatesReviewFirst = () => {
  const review = OSU_REVIEW().review, order = $("#osu_review_order");
  if (review && order) order.innerHTML = osuOrder(review, $("#osu_review_first")?.value || "");
};
window.osUpdatesReviewedApply = async () => {
  const previous = OSU_REVIEW().review;
  try { await OSU_REVIEW().apply(); }
  catch (e) {
    // Refused, or the answer was lost: the review is used up, so show a fresh one.
    if (!previous?.security_only) toast(e.message, "bad");
    if (previous && $("#osu_review_go")) {
      if (previous.security_only) {
        $("#mbody").innerHTML = UI.callout("warn", "Check Jobs before trying again", esc(e.message)) +
          UI.actions(UI.button("Close", "closeModal()"));
      } else await OSU_REVIEW().open(previous.hosts.map(h => h.node));
    }
  }
};

/* While an update runs, its progress, the hosts and the buttons follow it -
   without redrawing the settings someone may be editing. */
let osUpdatesTimer = null;
// A poll (#983), every 3 s from the dialog's own read. It reads on in a hidden tab (background: an update
// run is followed as it happens); closing the dialog stops it (its body stays in the closed dialog, so the
// check below alone never did).
function osUpdatesFollow(run) {
  osUpdatesTimer?.stop(); osUpdatesTimer = null;
  if (!run) return;
  osUpdatesTimer = UI.poll(async signal => {
    if (!$("#osu_status")) return false;                 // the dialog was replaced
    let r;
    try { r = await api("/api/os-updates", { keep: true, signal }); } catch (e) { return UI.pollCancelled(signal) ? false : undefined; }
    if (UI.pollCancelled(signal) || !$("#osu_status")) return false;
    const now = osUpdatesRunning(r);
    // Only a part whose markup changed is written, so a button someone is on keeps focus.
    paintPart($("#osu_status"), osUpdatesStatusHtml(r));
    paintPart($("#osu_hosts"), osUpdatesHostsHtml(r, true));
    if (window.applyRole) applyRole();
    if (!now !== !run || !now?.node?.waiting !== !run?.node?.waiting) { $("#osu_run").innerHTML = osUpdatesRunActions(now, r); if (window.applyRole) applyRole(); }
    if (!now) { osUpdatesCardPaint(); return false; }
    run = now;
  }, 3000, { later: true, background: true });
}
window.osUpdatesWindow = () => { $("#osu_window").hidden = !$("#osu_on").checked; };
window.osUpdatesSave = async () => {
  const body = { manage: $("#osu_manage").value, reboot: $("#osu_reboot").value, one_copy: $("#osu_one_copy").checked,
    host_data: $("#osu_host_data").checked,
    canary: $("#osu_canary")?.value || "", soak_h: +($("#osu_soak")?.value ?? 24),
    schedule: { enabled: $("#osu_on").checked, hour: +$("#osu_hour").value,
      days: [...document.querySelectorAll(".osu-days input:checked")].map(x => x.value),
      tz: Intl.DateTimeFormat().resolvedOptions().timeZone || "", offset_min: -new Date().getTimezoneOffset() } };
  try {
    await api("/api/os-updates/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    toast("OS update settings saved", "ok");
    osUpdatesCardPaint();
  } catch (e) { toast(e.message, "bad"); }
};
window.osUpdatesStart = () => osUpdatesReview(null);
window.osUpdatesStop = async () => {
  try {
    const r = await api("/api/os-updates/stop", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    toast(r.detail, "ok");
  } catch (e) {
    // It finished between the last look and the click: show how it ended.
    if (/No OS update is running/.test(e.message)) toast("The update had already finished", "ok");
    else toast(e.message, "bad");
  }
  osUpdates();
  osUpdatesCardPaint();
};
