/* A snapshot browser prepares its own copy; the live claim stays mounted. */
let snapshotFilesReview = null, snapshotFilesSession = null, snapshotFilesTimer = null, snapshotFilesSequence = 0;
const snapshotFilesStop = () => { snapshotFilesTimer?.stop(); snapshotFilesTimer = null; };
window.snapshotFiles = async (volume, snapshot) => {
  snapshotFilesDismiss();
  const sequence = ++snapshotFilesSequence;
  snapshotFilesReview = null;
  try {
    const plan = await api(`/api/snapshot-files/plan?volume=${encodeURIComponent(volume)}&snapshot=${encodeURIComponent(snapshot)}`);
    if (sequence !== snapshotFilesSequence) return;
    snapshotFilesReview = plan;
    const linked = plan.method === 'linked-clone';
    modal('Browse snapshot', UI.head({ kind: 'Snapshot', name: plan.snapshot, where: plan.claim }) + UI.lead(`Browse and download its files. The live volume stays online.`) +
      UI.facts([['Volume', esc(plan.claim)], ['Volume capacity', fileSize(Number(plan.size))], ['Method', linked ? 'V2 linked clone · no full data copy' : 'Full snapshot copy · one temporary replica'], ['Access', 'Read-only · expires after 30 minutes']]) +
      UI.callout(linked ? 'info' : 'warn', linked ? 'Uses the existing snapshot blocks' : 'A temporary copy is required', linked ? 'Keep the snapshot until the file browser is closed. Starting it can still take a while.' : 'It takes time, disk space and disk activity.' + (plan.engine === 'v2' ? ' Homestead could not confirm linked clones here.' : '')) +
      UI.more('How this works', '<p class="ui-help">A temporary copy of the snapshot, removed when it is closed or after 30 minutes without use. Symbolic links and special files are left out.</p>') +
      UI.actions(UI.cancel() + UI.button('Prepare browser', 'snapshotFilesStart()', {kind:'pri', id:'snapshotFilesStart'})), true, 'snapshot-files');
  } catch (error) { toast(error.message, 'bad'); }
};
window.snapshotFilesStart = async () => {
  const plan = snapshotFilesReview;
  if (!plan) return;
  snapshotFilesReview = null;
  const sequence = ++snapshotFilesSequence;
  const id = Array.from(crypto.getRandomValues(new Uint8Array(12)), n => n.toString(16).padStart(2, '0')).join('');
  snapshotFilesSession = {namespace:plan.namespace, session:'homestead-snapshot-files-' + id, source:plan, send:window.fleetAction?.() || api};
  const session = snapshotFilesSession;
  modal('Preparing snapshot browser', '<div id="snapshotFilesProgress"></div>' + UI.actions(UI.button('Close and clean up', 'snapshotFilesClose()')), true, 'snapshot-files');
  snapshotFilesPaint({state:'preparing', stage:'import', source:plan, message:'Requesting a temporary snapshot browser. The live volume stays online.'});
  try {
    const state = await api('/api/snapshot-files/start', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({volume:plan.volume, snapshot:plan.snapshot, review_token:plan.review_token, request_id:id})});
    if (sequence !== snapshotFilesSequence) { snapshotFilesRelease(session); return; }
    snapshotFilesPaint(state);
  } catch (error) {
    if (sequence !== snapshotFilesSequence) { snapshotFilesRelease(session); return; }
    if ($('#snapshotFilesProgress')) $('#snapshotFilesProgress').innerHTML = UI.callout('warn', 'Check the preparation progress', esc(error.message) + '. The request may have created a copy, and its saved session is checked.');
  }
  // A poll (#983): its first read at once, then every 3 s; none in a hidden tab, and closing the dialog cancels its read.
  snapshotFilesStop();
  if ($('#snapshotFilesProgress')) snapshotFilesTimer = UI.poll(snapshotFilesPoll, 3000);
};
function snapshotFilesPaint(state) {
  if (state.state === 'ready') {
    snapshotFilesStop();
    // The file manager owns the session from here: closing it ends the session.
    snapshotFilesSession = null;
    window.fileManagerSnapshot(state);
    return;
  }
  const host = $('#snapshotFilesProgress');
  if (!host) return;
  if (['failed', 'closed', 'closing'].includes(state.state)) snapshotFilesStop();
  if (snapshotFilesSession) snapshotFilesSession.state = state.state;
  const linked = state.source?.method === 'linked-clone';
  host.innerHTML = state.state === 'preparing'
    ? UI.lead('The live volume stays online while the snapshot browser prepares.') +
      UI.steps([{title:'Import snapshot'}, {title:linked ? 'Create linked clone' : 'Copy snapshot'}, {title:'Mount read-only'}], Math.max(0, ['import','clone','mount'].indexOf(state.stage))) +
      UI.progress(state.percent ?? null, {label:state.stage === 'clone' ? (linked ? 'Linked clone' : 'Snapshot copy') : 'Preparation', detail:state.message})
    : UI.callout(state.state === 'failed' ? 'bad' : 'warn', state.state === 'closed' ? 'Browser closed' : 'Browser needs attention', esc(state.message || 'The temporary session no longer exists.'));
}
// One read of the preparation poll; false ends it.
async function snapshotFilesPoll(signal) {
  if (!$('#snapshotFilesProgress') || !snapshotFilesSession) return false;
  const sequence = snapshotFilesSequence, s = snapshotFilesSession;
  try {
    const state = await api(`/api/snapshot-files/status?namespace=${encodeURIComponent(s.namespace)}&session=${encodeURIComponent(s.session)}`, {signal});
    if (sequence !== snapshotFilesSequence) return false;
    snapshotFilesPaint(state);
  } catch (error) {
    if (UI.pollCancelled(signal) || sequence !== snapshotFilesSequence) return false;
    if ($('#snapshotFilesProgress')) $('#snapshotFilesProgress').innerHTML = UI.callout('warn', 'Progress unavailable', esc(error.message) + '. Trying again. The temporary session expires automatically.');
  }
  if (!$('#snapshotFilesProgress') || ['failed','closed','closing'].includes(snapshotFilesSession?.state)) return false;
}
async function snapshotFilesRelease(session) {
  if (!session) return;
  try {
    // On the cluster it was made on, also when the page was left before it was ready.
    const fleetSend = session.send || api;
    await fleetSend('/api/snapshot-files/close', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({namespace:session.namespace, session:session.session})});
  } catch (error) { toast('The cleanup was postponed. The temporary volume expires automatically. ' + error.message, 'warn'); }
}
window.snapshotFilesDismiss = () => {
  ++snapshotFilesSequence;
  snapshotFilesStop();
  const session = snapshotFilesSession;
  snapshotFilesSession = null;
  snapshotFilesReview = null;
  return snapshotFilesRelease(session);
};
window.snapshotFilesClose = () => {
  snapshotFilesDismiss();
  closeModal();
};
