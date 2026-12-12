/* Longhorn preparation is independent of the host power confirmation. */
(() => {
  const size = n => n >= 2 ** 30 ? (n / 2 ** 30).toFixed(1) + " GiB"
    : n ? Math.ceil(n / 2 ** 20) + " MiB" : "0 B";
  const label = v => (v.namespace ? v.namespace + "/" : "") + v.claim;
  const has = (v, action) => v.actions.includes(action);
  const issue = v => v.reason || v.warning;
  const back = () => UI.button("Back", "modalBack()", { attrs: 'data-dialog-dismiss="true"' });

  function volume(v, i) {
    const buttons = [];
    if (has(v, "check")) buttons.push(UI.button("Use existing snapshots", `reviewPrep(${i},'check')`));
    if (has(v, "snapshot")) buttons.push(UI.button("Take one snapshot", `reviewPrep(${i},'snapshot')`));
    const tag = issue(v) ? UI.chip("Review", "warn") : v.actions.length ? UI.chip("Can prepare", "info")
      : v.total ? UI.chip("Checksums available", "ok") : UI.chip("Small changes", "neutral");
    const lines = [];
    if (!v.reason) {
      if (v.unchecked) lines.push(`Check ${size(v.unchecked)} now so unchanged data can be skipped.`);
      if (v.total && !v.unchecked) lines.push(`${v.checked} of ${v.total} snapshots checked.`);
      lines.push(`${size(v.head)} ${v.total ? "changed since the last snapshot" : "has no snapshot yet"}.`);
      if (v.internal) lines.push(`${size(v.internal)} in internal snapshots may still need syncing.`);
    }
    if (issue(v)) lines.push(issue(v));
    if (!v.reason) (v.saved || []).forEach(name =>
      buttons.push(UI.button("Review cleanup", `lhSnapDel(${jsArg(name)},${jsArg(v.volume)},${jsArg(label(v))})`,
        {attrs: `aria-label="Review cleanup of ${esc(name)}"`})));
    return `<article class="prep-volume"><header><strong>${esc(label(v))}</strong>${tag}</header>
      <p>${esc(lines.join(" "))}</p><div class="prep-controls">${buttons.join("")}</div></article>`;
  }

  function list(plan) {
    if (plan.active) {
      const job = plan.active;
      return UI.callout("info", job.title, esc(job.message))
        + UI.lead("Wait for this job to finish before preparing another volume.")
        + UI.actions(back() + UI.button("Refresh", "refreshPrep()") + UI.button("View job", `openJob(${jsArg(job.id)})`, {kind:"pri"}));
    }
    const rows = plan.volumes, primary = [], rest = [];
    rows.forEach((v, i) => (v.actions.length || v.saved?.length || v.warning ? primary : rest).push(volume(v, i)));
    return UI.lead("Reduce the time spent rebuilding copies. Prepare one volume at a time while the host stays online.")
      + (rows.length ? `<div class="prep-list">${primary.join("")}</div>` : UI.lead("No volume copies found on this host."))
      + (rest.length ? UI.more(`Other volumes · ${rest.length}`, `<div class="prep-list">${rest.join("")}</div>`) : "")
      + UI.more("What still needs to sync?", "Longhorn can skip unchanged snapshots when both copies match. New writes, merged snapshots and replacement copies can still take time. Keep any one-time snapshot until all hosts and copies have recovered, then review cleanup here.")
      + UI.actions(back() + UI.button("Refresh", "refreshPrep()"));
  }

  window.restartPrep = async node => {
    childModal(`Prepare for restart · ${node}`, '<div id="prep_list" role="region" aria-label="Storage preparation"></div>');
    const root = $("#prep_list");
    root.nodeNameForPrep = node;
    await refreshPrep();
  };

  window.refreshPrep = async () => {
    const root = $("#prep_list");
    if (!root) return;
    const node = root.nodeNameForPrep, ticket = root.ticket = {};
    root.innerHTML = '<p role="status">Checking copies and free space…</p>';
    try {
      const plan = await api("/api/lh/restart-prep?node=" + encodeURIComponent(node));
      if (root !== $("#prep_list") || root.ticket !== ticket) return;
      if (plan?.node !== node || !Array.isArray(plan.volumes)) throw new Error("Refresh to check this host again.");
      root.plan = plan;
      root.innerHTML = list(plan);
    } catch (e) {
      if (root === $("#prep_list") && root.ticket === ticket)
        root.innerHTML = UI.error(e, {retry:"refreshPrep()", dialog:true}) + UI.actions(back());
    }
  };

  window.reviewPrep = (i, action) => {
    const plan = $("#prep_list")?.plan, v = !plan?.active && plan?.volumes[i];
    if (!v || !has(v, action)) return;
    const take = action === "snapshot";
    const details = UI.facts([
      ["Volume", esc(label(v))], ["Host", esc(plan.node)],
      [take ? "Live data" : "Snapshots to check", size(take ? v.head : v.unchecked)],
      ["Free above reserve", size(v.margin)],
    ], {rows:true});
    pushModal(() => refreshPrep());
    modal(take ? "Take a one-time snapshot" : "Check existing snapshots",
      `<div id="prep_review">${details}${UI.lead("Longhorn will read the snapshots on each copy. This can slow apps for several hours. The host stays online.")}
      ${take ? UI.callout("warn", "Space used by new writes", "The snapshot keeps older data as files change. Review cleanup after all hosts and copies recover. No schedule is added.")
        + UI.ack("prep_allow", "Create and keep this snapshot until I remove it", {onchange:"prepReady()"})
        : UI.lead("No new snapshot will be taken.")}
      ${UI.actions(back() + UI.button(take ? "Create and check" : "Start checks", "submitPrep()", {id:"prep_start", kind:"pri", disabled:take}))}</div>`);
    $("#prep_review").request = {node:plan.node, volume:v.volume, action, token:v.token};
  };

  window.prepReady = () => {
    const start = $("#prep_start");
    if (start) start.disabled = !$("#prep_allow")?.checked || !!$("#prep_review")?.busy;
  };

  window.submitPrep = async () => {
    const root = $("#prep_review"), req = root?.request;
    if (!req || root.busy || (req.action === "snapshot" && !$("#prep_allow")?.checked)) return;
    root.busy = true;
    $("#prep_start").disabled = true;
    try {
      const r = await api("/api/lh/restart-prep", {method:"POST", body:JSON.stringify({...req, create_snapshot:req.action === "snapshot"})});
      if (root !== $("#prep_review")) return;
      if (!r?.operation?.id) throw new Error("Check Jobs before trying again.");
      root.innerHTML = UI.lead(r.demo ? "Demo only. No changes were made." : "Preparation started. Follow progress in Jobs. The host will stay online.")
        + UI.actions(back() + (r.demo ? "" : UI.button("View job", `openJob(${jsArg(r.operation.id)})`, {kind:"pri"})));
    } catch (e) {
      if (root === $("#prep_review")) root.innerHTML = UI.error(e, {dialog:true}) + UI.actions(back());
    }
  };
})();
