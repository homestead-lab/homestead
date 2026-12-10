/* A reviewed claim rename preserves the backing PV and reports its progress in Recent jobs. */
let renameVolumeSession = null;

window.volumeRename = (namespace, claim) => {
  modal("Rename volume · " + claim, '<div id="renameVolumeBody"></div>', false, "operation-review");
  const host = $("#renameVolumeBody");
  renameVolumeSession = {namespace, claim, host, busy:false};
  host.innerHTML = UI.field("New claim name", '<input id="renameVolumeName" autocomplete="off" spellcheck="false">') +
    UI.actions(UI.cancel() + UI.button("Review rename", "volumeRenamePlan()", {kind:"pri"}));
};

function currentRename(s) {
  return s && renameVolumeSession === s && $("#renameVolumeBody") === s.host && !$("#modal").classList.contains("hidden");
}

window.volumeRenamePlan = async () => {
  const s = renameVolumeSession;
  if (!currentRename(s) || s.busy) return;
  const dest = $("#renameVolumeName").value.trim();
  if (!dest || dest === s.claim) return toast("Enter a different claim name.", "warn");
  s.busy = true;
  const input = $("#renameVolumeName");
  input.disabled = true;
  const cfg = {namespace:s.namespace, claim:s.claim, new_name:dest};
  try {
    const p = await api("/api/volumes/rename-plan", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(cfg)});
    if (!currentRename(s)) return;
    if (!p.token || p.new_name !== dest || p.claim !== s.claim || p.namespace !== s.namespace) throw Error("Incomplete rename review.");
    s.plan = p;
    s.cfg = cfg;
    const target = s.namespace + "/" + dest;
    s.host.innerHTML = UI.facts([["Current claim",esc(s.namespace+"/"+s.claim)],["New claim",esc(target)],["Backing volume",esc(p.pv)]]) +
      UI.lead("Homestead reserves the new name, pauses the listed apps and binds the same disk to the new claim. External manifests that use the old name need updating.") +
      UI.facts([["Affected apps",esc(p.apps.map(a=>a.name+" ("+a.replicas+")").join(", ") || "None")],
                ["Shares using this claim",esc(p.shares.join(", ") || "None")]]) +
      (p.shares.length ? UI.callout("warn","File shares will pause","Restarting the file server briefly interrupts every share it serves.") : "") +
      UI.ack("volumeRenameAck",p.apps.some(a=>a.replicas>0) ? "Pause the listed apps and rename this claim." : "Bind the existing disk to the new claim name.",{onchange:"volumeRenameGate()"}) +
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
    if (currentRename(s)) s.host.innerHTML=UI.lead("Rename started. Follow the claim switch and app restarts in Recent jobs.")+UI.actions(UI.cancel("Close"));
  } catch(e) {
    if (currentRename(s)) s.host.innerHTML=UI.callout("warn","Check Recent jobs before trying again",esc(e.message))+UI.actions(UI.cancel("Close"));
  } finally {s.busy=false;}
};
if (typeof module === "object" && module.exports) module.exports = {renameVolumeSession, currentRename};
