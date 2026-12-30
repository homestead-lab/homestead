/* Longhorn preparation is independent of the host power confirmation. */
(() => {
  const size = n => n >= 2 ** 30 ? (n / 2 ** 30).toFixed(1) + " GiB"
    : n ? Math.ceil(n / 2 ** 20) + " MiB" : "0 B";
  const label = v => (v.namespace ? v.namespace + "/" : "") + v.claim;
  const has = (v, action) => v.actions.includes(action) && !(action === "snapshot" && v.saved?.length);
  const issue = v => v.reason || v.warning;
  const forPrep = (rows, take) => rows.flatMap(v => {
    const action = take && has(v,"snapshot") ? "snapshot" : has(v,"check") ? "check" : "";
    return action ? [{v,action}] : [];
  });
  const back = () => UI.button("Back", "modalBack()", { attrs: 'data-dialog-dismiss="true"' });

  function volume(v, i) {
    const buttons = [];
    if (has(v, "check")) buttons.push(UI.button("Check existing snapshots", `reviewPrep(${i},'check')`));
    if (has(v, "snapshot")) buttons.push(UI.button("Include recent changes", `reviewPrep(${i},'snapshot')`));
    const tag = issue(v) ? UI.chip("Review", "warn") : v.actions.length ? UI.chip("Can prepare", "info")
      : v.total ? UI.chip("Already checked", "ok") : UI.chip("Small changes", "neutral");
    const lines = [];
    if (!v.reason) {
      if (v.unchecked) lines.push(`${size(v.unchecked)} to check in existing snapshots.`);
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
    const checks = forPrep(rows, false), full = forPrep(rows, true);
    const snapshots = full.filter(r => r.action === "snapshot").length;
    const options = (Array.isArray(plan.node) || full.length > 1) && (checks.length || snapshots) ? `<div class="prep-options">
      ${checks.length ? UI.button(`Check existing snapshots · ${checks.length} volume${checks.length === 1 ? "" : "s"}`, "reviewPrepQueue(false)") : ""}
      ${snapshots ? UI.button(`Include recent changes · ${snapshots} new snapshot${snapshots === 1 ? "" : "s"}`, "reviewPrepQueue(true)") : ""}</div>` : "";
    return '<div class="prep-intro"><strong>Reduce copying after restart</strong><p>Checking now helps the host skip copying unchanged data when it comes back.</p>'
      + '<p>A snapshot captures data at one moment so copies can be compared while apps run.</p><strong>This check won’t restart any hosts.</strong></div>'
      + options
      + (rows.length ? `<div class="prep-list">${primary.join("")}</div>` : UI.lead("No volume copies found on this host."))
      + (rest.length ? UI.more(`Other volumes · ${rest.length}`, `<div class="prep-list">${rest.join("")}</div>`) : "")
      + UI.more("What still needs to sync?", "Longhorn can skip unchanged snapshots when both copies match. New writes, merged snapshots and replacement copies can still take time. Keep any one-time snapshot until all hosts and copies have recovered, then review cleanup here.")
      + UI.actions(back() + UI.button("Refresh", "refreshPrep()"));
  }

  window.reviewMoveCleanup = async id => {
    const job = STATE.data.operations?.find(j => j.id === id && j.status === "succeeded");
    const cleanup = job?.move?.cleanup;
    if (!cleanup) return;
    childModal("Review restart snapshots", '<div id="prep_cleanup" role="status">Checking storage…</div>');
    const root = $("#prep_cleanup");
    try {
      const plan = await api("/api/lh/restart-prep?" + cleanup.hosts.map(n => "node=" + encodeURIComponent(n)).join("&"));
      if (!root || root !== $("#prep_cleanup")) return;
      const rows = plan.volumes.flatMap(v => (v.saved || []).filter(name => cleanup.names.includes(name)).map(name =>
        `<article class="prep-volume"><header><strong>${esc(label(v))}</strong>${v.reason || plan.active
          ? UI.chip("Wait for storage","warn") : UI.button("Review removal", `lhSnapDel(${jsArg(name)},${jsArg(v.volume)},${jsArg(label(v))})`)}
        </header><p>${esc(v.reason || name)}</p></article>`));
      root.innerHTML = UI.lead(rows.length ? "Only snapshots from this upgrade are listed. Review each removal separately."
        : "No matching snapshots are available for removal. If storage is recovering, check again later.")
        + `<div class="prep-list">${rows.join("")}</div>` + UI.actions(back());
    } catch (error) {
      if (root && root === $("#prep_cleanup")) root.innerHTML = UI.error(error, {dialog:true}) + UI.actions(back());
    }
  };

  window.restartPrep = async node => {
    if (Array.isArray(node) && node.length === 1) node = node[0];
    childModal(`Prepare for restart · ${Array.isArray(node) ? node.length + " hosts" : node}`, '<div id="prep_list" role="region" aria-label="Storage preparation"></div>');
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
      const plan = await api("/api/lh/restart-prep?node=" + [node].flat().map(encodeURIComponent).join("&node="));
      if (root !== $("#prep_list") || root.ticket !== ticket) return;
      if (JSON.stringify(plan?.node) !== JSON.stringify(node) || !Array.isArray(plan.volumes)) throw new Error("Refresh to check these hosts again.");
      root.plan = plan;
      root.innerHTML = list(plan);
    } catch (e) {
      if (root === $("#prep_list") && root.ticket === ticket)
        root.innerHTML = UI.error(e, {retry:"refreshPrep()", dialog:true}) + UI.actions(back());
    }
  };

  window.reviewPrepQueue = take => {
    const plan = $("#prep_list")?.plan;
    if (!plan || plan.active) return;
    const rows = forPrep(plan.volumes, take);
    if (!rows.length) return;
    const count = rows.filter(r => r.action === "snapshot").length;
    const bytes = rows.reduce((sum,{v,action}) => sum + (v.unchecked || 0) + (action === "snapshot" ? v.head : 0), 0);
    const items = rows.map(({v,action}) => ({node:v.node || plan.node, volume:v.volume, token:v.token, action}));
    const list = rows.map(({v,action}) => `<li><strong>${esc(label(v))}</strong><span>${action === "snapshot" ? "New snapshot" : "Check existing"}</span></li>`).join("");
    pushModal(() => refreshPrep());
    modal("Review storage preparation", `<div id="prep_review">
      ${UI.facts([["Hosts",esc([plan.node].flat().join(", "))],["Volumes",String(rows.length)],["Data to read per copy",size(bytes)]], {rows:true})}
      <ul class="prep-queue">${list}</ul>
      ${UI.lead("Checks run one at a time and can slow apps for several hours. No updates or restarts will start.")}
      ${count ? UI.callout("warn", "Space used by new snapshots", "New snapshots let Longhorn check recent changes too. They start small. Each copy keeps the old data as apps overwrite it. Once all hosts and copies recover, return here and choose Review cleanup for each snapshot.")
        + UI.ack("prep_allow", `Create and keep ${count} one-time snapshot${count === 1 ? "" : "s"}`, {onchange:"prepReady()"})
        : UI.lead("No new snapshots will be taken.")}
      ${UI.actions(back() + UI.button("Start preparation", "submitPrep()", {id:"prep_start",kind:"pri",disabled:!!count}))}</div>`);
    $("#prep_review").request = {items};
  };

  window.reviewPrep = (i, action) => {
    const plan = $("#prep_list")?.plan, v = !plan?.active && plan?.volumes[i];
    if (!v || !has(v, action)) return;
    const take = action === "snapshot";
    const details = UI.facts([
      ["Volume", esc(label(v))], ["Host", esc(v.node || plan.node)],
      ["Data to read per copy", size((v.unchecked || 0) + (take ? v.head : 0))],
      ...(take ? [["Recent changes included", size(v.head)]] : []),
      ["Free above reserve", size(v.margin)],
    ], {rows:true});
    pushModal(() => refreshPrep());
    modal(take ? "Include recent changes" : "Check existing snapshots",
      `<div id="prep_review">${details}<p>Checks can slow apps for hours. <strong>The host stays online.</strong> Restart it separately when checks finish.</p>
      ${take ? '<p>To check recent changes, Homestead takes a one-time snapshot. It starts small and grows as apps overwrite files. After all copies recover, return to Prepare for restart → Review cleanup.</p>'
        + UI.ack("prep_allow", "Create and keep this snapshot until I remove it", {onchange:"prepReady()"})
        : UI.lead("No new snapshot will be taken.")}
      ${UI.actions(back() + UI.button(take ? "Create and check" : "Start checks", "submitPrep()", {id:"prep_start", kind:"pri", disabled:take}))}</div>`);
    $("#prep_review").request = {node:v.node || plan.node, volume:v.volume, action, token:v.token};
  };

  window.prepReady = () => {
    const start = $("#prep_start");
    if (start) start.disabled = !$("#prep_allow")?.checked || !!$("#prep_review")?.busy;
  };

  window.submitPrep = async () => {
    const root = $("#prep_review"), req = root?.request;
    const take = req?.action === "snapshot" || !!req?.items?.some(i => i.action === "snapshot");
    if (!req || root.busy || (take && !$("#prep_allow")?.checked)) return;
    root.busy = true;
    $("#prep_start").disabled = true;
    try {
      const r = await api("/api/lh/restart-prep", {method:"POST", body:JSON.stringify({...req, create_snapshot:take})});
      if (root !== $("#prep_review")) return;
      if (!r?.operation?.id) throw new Error("Check Jobs before trying again.");
      root.innerHTML = UI.lead(r.demo ? "Demo only. No changes were made." : "Preparation started. Follow progress in Jobs. The host will stay online.")
        + UI.actions(back() + (r.demo ? "" : UI.button("View job", `openJob(${jsArg(r.operation.id)})`, {kind:"pri"})));
    } catch (e) {
      if (root === $("#prep_review")) root.innerHTML = UI.error(e, {dialog:true}) + UI.actions(back());
    }
  };
})();
