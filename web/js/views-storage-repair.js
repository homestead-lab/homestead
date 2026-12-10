/* Two separate reviews for an offline original. A read error never starts a write or a rebuild. */
let offlineRepair = null;

window.volumeOfflineRepair = (volume, title, retained = null) => {
  modal("Repair offline volume · " + title, '<div id="offlineRepair"></div>', false, "operation-review");
  const host = $("#offlineRepair");
  const session = {volume, title, retained, host, review:null, busy:false};
  offlineRepair = session;
  host.innerHTML = UI.lead("Check whether a second copy of this original fits on another host. If a rebuild reported a disk read error, inspect the affected block.") +
    UI.actions(UI.cancel() + UI.button("Check rebuild space", "offlineRepairPreview('rebuild')", {kind:"pri"})) +
    UI.more("Inspect a disk read error", UI.lead("Use the base snapshot and addresses from the storage diagnosis. Inspection checks one 4 KiB block across every snapshot. Another unreadable block in the surrounding 2 MiB prevents repair.") +
      UI.fields(UI.field("Base snapshot filename", '<input id="repairSnapshot" placeholder="volume-snap-….img">'),
        UI.field("Host disk from the kernel error", '<input id="repairDevice" placeholder="sda">'),
        UI.field("Volume block (4 KiB)", '<input id="repairBlock" inputmode="numeric">'),
        UI.field("Kernel sector (512 bytes)", '<input id="repairSector" inputmode="numeric">')) +
      UI.actions(UI.button("Inspect block", "offlineRepairPreview('block')")));
};

function offlineRepairLive(session) {
  return offlineRepair === session && $("#offlineRepair") === session.host && !$("#modal").classList.contains("hidden");
}

window.offlineRepairPreview = async action => {
  const s = offlineRepair;
  if (!s || s.busy || !offlineRepairLive(s)) return;
  const cfg = {volume:s.volume, action, ...(s.retained ? {retained:s.retained} : {})};
  if (action === "block") {
    const number = id => /^\d+$/.test($(id).value.trim()) ? Number($(id).value.trim()) : null;
    Object.assign(cfg, {snapshot:$("#repairSnapshot").value.trim(), device:$("#repairDevice").value.trim(), block:number("#repairBlock"), sector:number("#repairSector")});
    if (!cfg.snapshot || !cfg.device || !Number.isSafeInteger(cfg.block) || !Number.isSafeInteger(cfg.sector)) {
      toast("Enter the snapshot, disk, block and sector from the read error.", "warn"); return;
    }
  }
  s.busy = true;
  s.host.innerHTML = UI.lead(action === "block" ? "Reading the original and checking each snapshot…" : "Checking Longhorn placement and disk space…");
  try {
    const p = await api("/api/longhorn/repair-plan", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(cfg)});
    if (!offlineRepairLive(s)) return;
    if (p.volume !== s.volume || p.action !== action || !p.claim || typeof p.allowed !== "boolean" || (p.allowed && !p.capacity_token)) throw Error("Incomplete repair review.");
    s.review = {cfg, p};
    const rebuild = action === "rebuild";
    const gib = n => (n / 2**30).toFixed(2) + " GiB";
    const facts = [["Original claim",esc(p.claim)],["Source host",esc(p.host)]];
    let details;
    if (rebuild) {
      facts.push(["Snapshot chain",gib(p.actual)],["Free-space floor",esc(p.floor) + "%"]);
      details = UI.table([{label:"Candidate disk"},{label:"Above floor"},{label:"Capacity check"}], p.disks.map(d => [
        esc(d.host + " / " + d.disk), gib(d.usable), d.fits ? "Enough space" : [d.short ? gib(d.short) + " more free space needed" : "",
          d.logical_short ? gib(d.logical_short) + " more schedulable capacity needed" : "",
          d.same_zone ? "Longhorn requires another zone" : ""].filter(Boolean).join(" · ") || "Disk is unschedulable"
      ]), {empty:"No matching disks on other ready hosts."}) +
        UI.lead("Starting sets this original to two copies on separate hosts and enables offline rebuilding for it. Longhorn chooses the destination and can retry. Other volumes keep their settings.");
    } else {
      facts.push(["Snapshot",esc(cfg.snapshot)],["Disk / sector",esc(cfg.device + " / " + cfg.sector)],
        ["4 KiB block",esc(cfg.block)],["Filesystem views checked",esc(p.views)],
        [p.readable ? "2 MiB SHA-256" : "Expected SHA-256 from this 2 MiB range with the block zeroed",esc(p.checksum)]);
      details = p.readable ? UI.lead("The block is readable. The checksum covers the full surrounding range.") :
        UI.callout("warn", "Permanent change to snapshot history",
          "The block returned a read error and is free in every checked filesystem view. Repair overwrites its 4 KiB with zeros, flushes the write and verifies the surrounding 2 MiB. A failing disk can produce further errors.");
    }
    const controls = p.allowed ? UI.ack("repairAck", rebuild ? "I have reviewed the space and want Longhorn to maintain two copies of this original." :
        "I have verified an independent recovery copy and accept permanently zeroing this 4 KiB block on the original.", {onchange:"offlineRepairReady()"}) +
      UI.typedConfirm({id:"repairClaim", expect:p.claim, oninput:"offlineRepairReady()"}) : "";
    s.host.innerHTML = UI.facts(facts) + details + controls + UI.actions(UI.cancel("Close") + UI.button("Back", "offlineRepairBack()") +
      (p.allowed ? UI.button(rebuild ? "Start offline rebuild" : "Zero one block and verify", "offlineRepairApply()", {id:"repairGo",kind:rebuild?"pri":"danger",disabled:true}) : ""));
  } catch (e) {
    if (offlineRepairLive(s)) s.host.innerHTML = UI.callout("bad","Review unavailable",esc(e.message)) + UI.actions(UI.cancel("Close") + UI.button("Back","offlineRepairBack()"));
  } finally { s.busy = false; }
};
window.offlineRepairBack = () => {
  const s = offlineRepair;
  if (s && !s.busy && offlineRepairLive(s)) volumeOfflineRepair(s.volume,s.title,s.retained);
};
window.offlineRepairReady = () => {
  const s = offlineRepair;
  const ok = !!s?.review?.p.allowed && !s.busy && offlineRepairLive(s) && $("#repairAck")?.checked && typedConfirmMatches("repairClaim");
  if ($("#repairGo")) $("#repairGo").disabled = !ok;
  return ok;
};
window.offlineRepairApply = async () => {
  if (!offlineRepairReady()) return;
  const s = offlineRepair, {cfg,p} = s.review;
  s.busy = true;
  const body = {...cfg, confirm:$("#repairClaim").value.trim(), acknowledge:true, fingerprint:p.fingerprint, capacity_token:p.capacity_token};
  s.review = null;
  s.host.innerHTML = UI.lead(cfg.action === "block" ? "Checking the original, writing the reviewed block and verifying its checksum…" : "Requesting the second copy…");
  try {
    const r = await api("/api/longhorn/repair-apply", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    if (offlineRepairLive(s)) s.host.innerHTML = UI.lead(esc(r.detail)) +
      (r.checksum ? UI.facts([["Verified 2 MiB SHA-256", esc(r.checksum)]]) : "") + UI.actions(UI.cancel("Close"));
    refresh(true);
  } catch (e) {
    if (offlineRepairLive(s)) s.host.innerHTML = UI.callout("warn","Check the original before continuing",esc(e.message) +
      " Open a fresh review to check the outcome. Homestead has not repeated the request.") + UI.actions(UI.cancel("Close"));
  } finally { s.busy = false; }
};

// Node only (tests).
if (typeof module === "object" && module.exports) module.exports = {offlineRepair, offlineRepairLive};
