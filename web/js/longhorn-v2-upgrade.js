/* Longhorn owns the rolling upgrade. This view reviews eligibility and
   observes its node records; pausing lets the current node finish. */
let LH_V2_UPGRADE_TIMER = null, LH_V2_REVIEWING = false, LH_V2_STARTING = false;
// The status request being waited for, or null once the settings review has taken over the dialog: its late reply is dropped and the poll stops, but the view stays.
let LH_V2_OPEN = null;
const LH_V2_STAGES = {
  pending:'Waiting', 'in-progress':'Upgrading', 'relocating-engines':'Moving engines temporarily',
  'waiting-for-source-im':'Updating instance manager', 'restoring-engines':'Returning engines',
  'waiting-for-healthy-volumes':'Waiting for healthy volumes', completed:'Complete', failed:'Failed'
};

/* The upgrade dialog (#909), on the shared review flow, which keeps the sequence: a late report never replaces a
   newer dialog. Its "review" is the view being shown: the Longhorn report, the target and the method chosen. With no
   target it is only the status of an upgrade under way, which is polled. Start is not one-shot: a refused start
   leaves the view to try again, so it keeps its own busy flag. Settings have their own review below. */
const LH_V2_UPGRADE = UI.reviewFlow({
  loading: input => {
    const { target } = input;
    LH_V2_OPEN = input;
    LH_V2_UPGRADE_TIMER?.stop(); LH_V2_UPGRADE_TIMER = null;
    LH_V2_SETTINGS.back();
    modal(target ? `Upgrade to ${target} · Longhorn` : 'Live upgrade · Longhorn V2', '<div id="lhV2UpgradeBody">Checking volumes and hosts…</div>', true);
  },
  live: input => LH_V2_OPEN === input && !!$('#lhV2UpgradeBody'),
  preview: async input => {
    const { target } = input;
    const report = await api('/api/longhorn/v2/upgrade' + (target ? `?to=${encodeURIComponent(target)}` : ''));
    return {target, report, mode:report.live_ready ? 'live' : 'offline', input};
  },
  render: view => {
    lhV2UpgradePaint();
    if (!view.target) lhV2UpgradePoll(view);
  },
  failed: e => { $('#lhV2UpgradeBody').innerHTML = UI.callout('bad','The upgrade could not be checked',esc(e.message)); },
});
// A send under way, or a settings review being read, holds the others back.
const lhV2Busy = () => LH_V2_STARTING || LH_V2_SETTINGS.busy || LH_V2_REVIEWING;
window.lhV2Upgrade = (target = '', reviewed = {}, details = '') => LH_V2_UPGRADE.open({ target, reviewed, details });

/* A poll (#983), 5 s after the dialog's own read. It reads on in a hidden tab (background: an
   upgrade is followed as it happens); closing the dialog ends it and cancels its read (the body
   stays in the closed dialog, so the checks below never did). */
function lhV2UpgradePoll(view) {
  LH_V2_UPGRADE_TIMER?.stop();
  const shown = () => LH_V2_UPGRADE.review === view && LH_V2_OPEN === view.input && !!$('#lhV2UpgradeBody');
  LH_V2_UPGRADE_TIMER = UI.poll(async signal => {
    if (!shown()) return false;
    try {
      const report = await api('/api/longhorn/v2/upgrade', { signal });
      if (!shown()) return false;
      view.report = report;
      lhV2UpgradePaint();
    } catch (e) {
      if (UI.pollCancelled(signal)) return false;
      if ($('#lhV2UpgradeError')) $('#lhV2UpgradeError').textContent = `Status could not be refreshed: ${e.message}`;
    }
    if (!shown()) return false;
  }, 5000, { later: true, background: true });
}

function lhV2UpgradePaint() {
  const view = LH_V2_UPGRADE.review, host = $('#lhV2UpgradeBody');
  if (!view || !host) return;
  const r = view.report, u = r.upgrade, admin = can('admin');
  const rows = (u.nodes || []).map(n => [esc(n.node), UI.chip(LH_V2_STAGES[n.stage] || n.stage, n.state === 'completed' ? 'ok' : n.state === 'failed' ? 'bad' : '')
    + (n.error ? `<div class="small">${esc(n.error)}</div>` : '') + (n.retries ? `<div class="dim small">${esc(n.retries)} retries</div>` : '')]);
  const blockers = r[`${view.mode}_blockers`] || [];
  const check = view.target && lhV2UpgradeCheck(view.target);
  const supported = /^v?1\.(1[3-9]|[2-9]\d)\./.test(r.installed) && !r.harvester;
  host.innerHTML = UI.lead(view.target
    ? (r.v2_volumes === 0 ? 'This cluster has no V2 volumes to detach. Check your backups before updating Longhorn.'
      : 'Choose how to upgrade V2 storage. Homestead checks the cluster again when the upgrade starts.')
    : 'Longhorn upgrades V2 storage one host at a time. Volumes stay attached while engines move temporarily.')
    + UI.facts([['Installed',esc(r.installed)], ...(view.target ? [['Target',esc(r.target)]] : []), ['V2 volumes',r.v2_volumes],
      ...(!view.target ? [['Live upgrades',supported ? UI.chip(u.enabled ? 'Enabled' : 'Paused',u.enabled ? 'ok' : '') : 'Requires Longhorn 1.13+']] : []),
      ...(u.current_node ? [['Current host',esc(u.current_node)]] : [])])
    + (view.target ? UI.fields(UI.field('Upgrade method', `<select id="lhV2UpgradeMode" onchange="lhV2UpgradeMode(this.value)"><option value="live" ${view.mode === 'live' ? 'selected' : ''}>Live · volumes stay attached</option><option value="offline" ${view.mode === 'offline' ? 'selected' : ''}>Offline · detach V2 volumes</option></select>`))
      + (blockers.length ? UI.notices(blockers.map(b => ['bad', b]), view.mode === 'live' ? 'Live upgrade unavailable' : 'Offline upgrade unavailable', {blocked:true})
        : UI.checklist([{state:'ok',title: r.v2_volumes === 0 ? 'The selected method meets the storage requirements.'
          : view.mode === 'live' ? 'Hosts and V2 copies meet the live upgrade requirements.' : 'V2 volumes are detached and their copies are stopped.'}]))
      + (view.mode === 'live' && !blockers.length ? UI.ack('lhV2UpgradeBackup',r.v2_volumes === 0
        ? 'My backups are current for this storage update.' : 'I have backed up the V2 volumes before this upgrade.',
        {onchange:"lhV2UpgradeReady()"}) : '')
      + view.input.details + (check ? componentCheckSection(check, {allowConfirmation:!blockers.length, onchange:"lhV2UpgradeReady()"}) : '')
      + (view.input.reviewed.storage_review && !blockers.length ? UI.ack('lhStorageAck',
        'Continue despite the risk of delayed recovery if disk space runs low.', {onchange:"lhV2UpgradeReady()"}) : '')
      + (LH_V2_STARTING ? '<div class="note" id="lhV2UpgradeStarting" role="status"><span class="spin2" aria-hidden="true"></span> Checking the cluster and starting the upgrade. This can take up to a minute.</div>' : '')
      + UI.actions([UI.cancel(),UI.button(LH_V2_STARTING ? 'Starting…' : `Upgrade to ${r.target}`,'lhV2UpgradeStart()', {kind:'pri',id:'lhV2UpgradeGo',disabled:!!blockers.length || LH_V2_STARTING || view.mode === 'live' || !!view.input.reviewed.storage_review || check?.verdict === 'blocked'})].join(''))
      : (rows.length ? UI.section('Host progress',UI.table(['Host','Stage'],rows)) : UI.lead('No V2 host upgrade is recorded.')))
    + (!view.target && supported && admin ? UI.actions([
      UI.button(u.enabled ? 'Pause before next host' : 'Enable / resume live upgrades',`lhV2UpgradeSettings(${!u.enabled})`),
      UI.button('Change timeout',`lhV2UpgradeSettings(${u.enabled},true)`)
    ].join('')) : '')
    + UI.more('Requirements and recovery', UI.lead('Live upgrade requires Longhorn 1.12.2 or later as the source, Kubernetes 1.34+, and healthy RW replicas on at least two eligible hosts. Single-host, ublk and sharded configurations use offline upgrade.')
      + UI.lead('Back up the V2 volumes and leave disk space for rebuilding volume copies. Do not expand volumes or move running VMs until all host upgrades finish and the volumes are healthy.')
      + UI.lead(`The host timeout is ${u.timeout} minutes. It does not apply while waiting for healthy volumes. Pausing lets the current host finish, and does not roll back the manager or storage version.`)
      + UI.lead('Longhorn retries failed hosts up to five times. Resolve the reported error first. Pausing and resuming does not reset the retries. Resetting the controller is a manual recovery step in Longhorn.')
      + `<a href="https://longhorn.io/docs/1.13.0/deploy/upgrade/v2-instance-upgrade/" target="_blank" rel="noopener noreferrer">Longhorn upgrade documentation</a>`)
    + '<div id="lhV2UpgradeError" class="small" role="status"></div>';
  if (window.applyRole) applyRole();
}
window.lhV2UpgradeReady = () => {
  const go = $('#lhV2UpgradeGo'), view = LH_V2_UPGRADE.review;
  const ack = $('#cmp_check_ack');
  if (go && view) go.disabled = lhV2Busy() || !!view.report[`${view.mode}_blockers`]?.length
    || (!!view.input.reviewed.storage_review && !$('#lhStorageAck')?.checked)
    || (view.mode === 'live' && !$('#lhV2UpgradeBackup')?.checked) || (!!ack && !ack.checked);
};
// What Homestead's table knows about this target (views-cluster.js,
// homestead_upgrade_check), from the Platform versions report the dialog was opened from.
function lhV2UpgradeCheck(target) {
  // STATE is core.js's const: a global name, not a property of window.
  const parts = typeof STATE === 'undefined' ? [] : STATE.data?.components?.components || [];
  const row = parts.find(c => c.id === 'longhorn' && c.next === target);
  return row?.check;
}
window.lhV2UpgradeMode = mode => {
  if (!LH_V2_UPGRADE.review || !['live','offline'].includes(mode)) return;
  LH_V2_UPGRADE.review.mode = mode;
  lhV2UpgradePaint();
};
window.lhV2UpgradeStart = async () => {
  const view = LH_V2_UPGRADE.review;
  if (!view?.target || lhV2Busy() || view.report[`${view.mode}_blockers`]?.length) return;
  if (view.mode === 'live' && !$('#lhV2UpgradeBackup')?.checked) return toast(view.report.v2_volumes === 0
    ? 'Confirm that your backups are current first.' : 'Confirm that the V2 volumes are backed up first.','bad');
  const storage = view.input.reviewed.storage_review;
  if (storage && !$('#lhStorageAck')?.checked) return toast('Review and confirm the storage warning first.','bad');
  const ack = $('#cmp_check_ack');
  if (ack && !ack.checked) return toast('Confirm that you accept the compatibility risk first.','bad');
  LH_V2_STARTING = true;
  lhV2UpgradePaint();
  try {
    const result = await api('/api/cluster/components/upgrade',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({component:'longhorn',to:view.target,...view.input.reviewed,v2_mode:view.mode,confirm_backup:view.mode === 'live',
        ...(storage ? {accept_storage_warning:true} : {}),...(ack ? {accept_check:true} : {})})});
    if (LH_V2_UPGRADE.review === view && $('#lhV2UpgradeBody')) closeModal();
    toast(result.detail,'ok');
    if (window.noteOperation) noteOperation(result.operation);
    clusterComponentsPaint();
  } catch (e) { toast(e.message,'bad'); }
  finally { LH_V2_STARTING = false; if (LH_V2_UPGRADE.review === view && $('#lhV2UpgradeBody')) lhV2UpgradePaint(); }
};

window.lhV2UpgradeSettings = (enabled, timeoutOnly = false) => {
  const view = LH_V2_UPGRADE.review;
  if (!view || lhV2Busy()) return;
  LH_V2_UPGRADE_TIMER?.stop(); LH_V2_UPGRADE_TIMER = null;
  childModal(timeoutOnly ? 'V2 host upgrade timeout' : enabled ? 'Enable V2 live upgrades' : 'Pause V2 live upgrades',
    UI.lead(enabled ? 'Longhorn can upgrade V2 instance managers automatically after future manager upgrades. Check volume backups and replica health before each upgrade.' : 'The current host upgrade can finish. Longhorn will wait before upgrading another host.')
    + UI.fields(UI.field('Host timeout (minutes)',`<input id="lhV2UpgradeTimeout" type="number" min="1" max="1440" value="${view.report.upgrade.timeout}">`,{help:'Changes also affect the current upgrade. Waiting for healthy volumes has no timeout.'}))
    + UI.actions([UI.button('Back','lhV2Upgrade()', { attrs: 'data-dialog-dismiss="true"' }),UI.button('Review settings',`lhV2UpgradeSettingsReview(${enabled})`,{kind:'pri'})].join('')));
};
/* The settings review: pause, resume or the timeout. Read, then ticked, then applied once. */
const LH_V2_SETTINGS = UI.reviewFlow({
  live: () => !!$('#lhV2UpgradeTimeout'),
  preview: async cfg => {
    const review = await api('/api/longhorn/v2/upgrade/review',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(cfg)});
    return {...cfg,capacity_token:review.capacity_token};
  },
  render: (review, { enabled, timeout }) => {
    childModal('Apply V2 upgrade settings',UI.facts([['Live upgrades',enabled ? 'Enabled' : 'Paused'],['Host timeout',`${timeout} minutes`]])
      + UI.ack('lhV2SettingsAck',enabled ? 'Turn on automatic V2 upgrades. The backups are checked.' : 'Pause them. The host being upgraded still finishes.')
      + UI.actions([UI.button('Back','lhV2Upgrade()', { attrs: 'data-dialog-dismiss="true"' }),UI.button('Apply settings','lhV2UpgradeSettingsApply()',{kind:'pri'})].join('')));
  },
  failed: e => toast(e.message,'bad'),
  ack: 'lhV2SettingsAck',
  apply: async review => {
    const cfg = {...review,confirm_capacity:true};
    try {
      const result = await api('/api/longhorn/v2/upgrade/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(cfg)});
      toast(result.detail,'ok');
      if ($('#lhV2SettingsAck')) lhV2Upgrade();
    } catch (e) { toast(e.message,'bad'); }
  },
});
window.lhV2UpgradeSettingsReview = async enabled => {
  if (lhV2Busy()) return;
  const timeout = Number($('#lhV2UpgradeTimeout')?.value);
  // Reading the settings review stops the status poll and drops a status reply still on its way; the view itself stays.
  LH_V2_OPEN = null;
  LH_V2_REVIEWING = true;
  try { await LH_V2_SETTINGS.open({enabled,timeout}); }
  finally { LH_V2_REVIEWING = false; }
};
window.lhV2UpgradeSettingsApply = async () => {
  if (!LH_V2_SETTINGS.review || !$('#lhV2SettingsAck')?.checked || lhV2Busy()) return;
  await LH_V2_SETTINGS.apply();
};
