/* A reviewed claim rename preserves the backing PV and reports its progress in Recent jobs. */
let renameVolumeSession = null;

window.volumeRename = (namespace, claim) => {
  modal("Rename volume · " + claim, '<div id="renameVolumeBody"></div>', false, "operation-review");
  const host = $("#renameVolumeBody");
  renameVolumeSession = {namespace, claim, host, busy:false};
  host.innerHTML = UI.field("New volume name", '<input id="renameVolumeName" autocomplete="off" spellcheck="false">') +
    UI.actions(UI.cancel() + UI.button("Review rename", "volumeRenamePlan()", {kind:"pri"}));
};

function currentRename(s) {
  return s && renameVolumeSession === s && $("#renameVolumeBody") === s.host && !$("#modal").classList.contains("hidden");
}

window.volumeRenamePlan = async () => {
  const s = renameVolumeSession;
  if (!currentRename(s) || s.busy) return;
  const dest = $("#renameVolumeName").value.trim();
  if (!dest || dest === s.claim) return toast("Enter a different volume name.", "warn");
  s.busy = true;
  const input = $("#renameVolumeName");
  input.disabled = true;
  const cfg = {namespace:s.namespace, claim:s.claim, new_name:dest};
  try {
    const p = await api("/api/volumes/rename-plan", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(cfg)});
    if (!currentRename(s)) return;
    if (!p.token || !Array.isArray(p.interrupted_shares) || p.new_name !== dest || p.claim !== s.claim || p.namespace !== s.namespace) throw Error("Incomplete rename review.");
    s.plan = p;
    s.cfg = cfg;
    const target = s.namespace + "/" + dest;
    const running = p.apps.filter(a => a.replicas > 0).map(a => a.name);
    const stopped = p.apps.filter(a => a.replicas === 0).map(a => a.name);
    const shares = p.interrupted_shares;
    const facts = [["Current name", esc(s.namespace + "/" + s.claim)], ["New name", esc(target)]];
    if (stopped.length) facts.push(["Apps that stay stopped", esc(stopped.join(", "))]);
    s.host.innerHTML = UI.facts(facts) +
      UI.lead("Your files stay on the same disk. Homestead updates the apps and file shares it manages to use the new volume name.") +
      (running.length ? UI.callout("warn", "Apps will go offline", esc(running.join(", ")) + ". Homestead restarts these apps after the rename. You can use each one again when it is ready.")
        : UI.lead("No running apps need to stop.")) +
      (shares.length ? UI.callout("warn", "File shares will go offline", esc(shares.join(", ")) + ". Finish any file transfers first. These shares will be available at their usual addresses when the file server is ready.") : "") +
      UI.lead("If you use the old name in scripts or configuration files you manage yourself, update those too.") +
      UI.ack("volumeRenameAck", running.length ? "Pause these apps and rename the volume." : "Rename this volume and keep its files.", {onchange:"volumeRenameGate()"}) +
      UI.typedConfirm({id:"volumeRenameConfirm",expect:target,oninput:"volumeRenameGate()"}) +
      UI.actions(UI.cancel() + UI.button("Rename volume","volumeRenameApply()",{kind:"pri",id:"volumeRenameGo",disabled:true}));
  } catch(e) { if (currentRename(s)) {input.disabled=false; toast(e.message,"bad");} }
  finally {s.busy=false;}
};
window.volumeRenameGate = () => {
  const s=renameVolumeSession;
  const ready=!!(currentRename(s) && s.plan && !s.busy && $("#volumeRenameAck")?.checked && typedConfirmMatches("volumeRenameConfirm"));
  if ($("#volumeRenameGo")) $("#volumeRenameGo").disabled=!ready;
  return ready;
};
window.volumeRenameApply = async () => {
  if (!volumeRenameGate()) return;
  const s=renameVolumeSession, p=s.plan;
  s.busy=true; s.plan=null;
  const request={...s.cfg,token:p.token,acknowledge:true,confirm:$("#volumeRenameConfirm").value.trim()};
  s.host.innerHTML=UI.lead("Starting the reviewed rename…");
  try {
    const op=await api("/api/volumes/rename",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(request)});
    if (!op?.id) throw Error("The job receipt was unavailable.");
    noteOperation(op);
    if (currentRename(s)) s.host.innerHTML=UI.lead("Rename started. Follow the rename in Recent jobs.")+UI.actions(UI.cancel("Close"));
  } catch(e) {
    if (currentRename(s)) s.host.innerHTML=UI.callout("warn","Check Recent jobs before trying again",esc(e.message))+UI.actions(UI.cancel("Close"));
  } finally {s.busy=false;}
};
if (typeof module === "object" && module.exports) module.exports = {renameVolumeSession, currentRename};
