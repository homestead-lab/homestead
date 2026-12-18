/* Whether an app may stop while its host restarts (homestead_host_restart.py):
   the annotation homestead.io/host-restart: stop on its Deployment. It covers
   only an app with no other host it can run on. An OS update then stops it,
   restarts the host and starts it again, rather than leaving the restart to a
   person. An app Flux or Argo CD applies is set in git, as its updates are. */
const HOST_RESTART_LINE = "homestead.io/host-restart: stop";

window.wlHostRestart = (ns, name) => {
  const w = (STATE.data.wl || []).find(x => x.ns === ns && x.name === name) || { ns, name };
  const owner = (STATE.data.imageUpdateMap || {})[`${ns}/${name}`]?.managed;
  const now = w.host_restart === "stop" ? "stop" : "ask";
  const option = (value, label, help) => `<label class="answer-mode"><input type="radio" name="hr_mode" value="${value}" ${now === value ? "checked" : ""}${owner?.by ? " disabled" : ""}>
    <span><b>${esc(label)}</b><span class="dim small">${esc(help)}</span></span></label>`;
  modal(`Host restarts · ${name}`, `<div class="ui-stack">
    ${UI.lead(esc(`What happens to ${name} when an OS update restarts its host and no other host can run it.`))}
    <div class="answer-modes">
      ${option("ask", "Wait for a person", "The host is not restarted until someone reviews Restart host.")}
      ${option("stop", "Stop while its host restarts", "The update stops it, restarts the host and starts it again. VMs and volume checks still apply.")}
    </div>
    ${owner?.by ? UI.callout("info", "Set it in git", `${esc(owner.by)} applies this app. Add the annotation <span class="mono">${esc(HOST_RESTART_LINE)}</span> to it in git.`) : ""}
    ${UI.actions(owner?.by ? UI.cancel("Close") : UI.cancel() + UI.button("Save", "hostRestartSave()", { kind: "pri", id: "hr_go", attrs: `data-need="operator" data-ns="${esc(ns)}" data-name="${esc(name)}"` }))}</div>`);
};

window.hostRestartSave = async () => {
  const go = $("#hr_go"), stop = ($("#mbody input[name=hr_mode]:checked")?.value || "ask") === "stop";
  go.disabled = true;
  try {
    const result = await api("/api/workloads/host-restart", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ns: go.dataset.ns, name: go.dataset.name, stop }) });
    toast(result.detail, "ok");
    const w = (STATE.data.wl || []).find(x => x.ns === go.dataset.ns && x.name === go.dataset.name);
    if (w) w.host_restart = result.stop ? "stop" : "";
    closeModal();
    if (STATE.view === "workloads" && typeof renderWorkloads === "function") renderWorkloads();
  } catch (e) { toast(e.message, "bad"); go.disabled = false; }
};
