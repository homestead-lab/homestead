"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const target = {namespace: "lab", pvc_name: "prime-old-scratch", name: "pvc-retained"};
function plan(incomplete = false) {
  return {namespace: "lab", name: target.pvc_name, uid: "lh-uid", orphan: true,
    phase: "PVC already absent", inventory_complete: !incomplete, blocked: incomplete,
    blocking_reasons: incomplete ? ["Impact inventory is incomplete"] : [],
    warnings: incomplete ? ["Longhorn attachment inventory unavailable (HTTP 429)"] : [],
    consumers: [], longhorn: {name: target.name, state: "detached", attached_node: "", replicas: 2},
    pv: {name: target.name, uid: "pv-uid", reclaim_policy: "Retain"},
    actions: {detach: {complete: !incomplete}, delete_claim: {enabled: false}, delete_data: {enabled: !incomplete}}};
}
function review(api) {
  const elements = {};
  let html = "", selection = null;
  const body = {};
  Object.defineProperty(body, "innerHTML", {get: () => html, set: value => {
    html = value;
    elements["#volumeDeleteReview"] = value.includes('id="volumeDeleteReview"') ? {} : null;
    elements["#vd_confirm"] = value.includes('id="vd_confirm"') ? {value: ""} : null;
    elements["#vd_go"] = value.includes('id="vd_go"') ? {disabled: true} : null;
    selection = null;
  }});
  elements["#mbody"] = body;
  const context = {console, api, esc: String, jsArg: s => JSON.stringify(String(s ?? "")),
    jsq: JSON.stringify, $: selector => elements[selector], toast: () => {},
    document: {querySelector: () => selection}, modal: (_, content) => {body.innerHTML = content;}};
  context.window = context;
  vm.createContext(context);
  require("./helpers/load-ui")(context);
  vm.runInContext(require("./helpers/storage-source")(), context);
  return {context, elements, html: () => html, replace: value => {body.innerHTML = value;},
    confirm: () => {selection = {value: "delete_data"}; elements["#vd_confirm"].value = target.pvc_name; context.volumeDeleteGate();}};
}

test("incomplete inventory reports detached but unverified and keeps deletion blocked", async () => {
  const r = review(async () => plan(true));
  await r.context.volumeDelete(target);
  assert.match(r.html(), /Longhorn reports the volume as detached, but some checks are incomplete/);
  assert.match(r.html(), /No app or VM that uses this volume was found, but some information could not be read/);
  assert.doesNotMatch(r.html(), /Stop the apps that use it first/);
  assert.match(r.html(), /Refresh review/);
  assert.doesNotMatch(r.html(), /volumeDeleteNow|vd_confirm|vd_action/);
  await r.context.volumeDeleteNow("lab", target.pvc_name, "stale");
  assert.equal(r.elements["#vd_go"], null);
});

test("refresh reads the exact backing volume again and requires a fresh confirmation", async () => {
  const calls = [];
  let resolve;
  const r = review((path, init) => {
    calls.push({path, init});
    return calls.length === 1 ? Promise.resolve(plan()) : new Promise(done => {resolve = done;});
  });
  await r.context.volumeDelete(target);
  r.confirm();
  const pending = r.context.volumeDeleteRefresh();
  assert.equal(r.context.__volumeDeletePlan, null);
  assert.equal(r.elements["#vd_confirm"], null);
  assert.equal(calls[1].path, calls[0].path);
  assert.match(calls[1].path, /ns=lab&name=prime-old-scratch&volume=pvc-retained$/);
  assert.ok(calls.every(call => !call.init));
  resolve(plan());
  await pending;
  assert.equal(r.elements["#vd_confirm"].value, "");
  assert.equal(r.elements["#vd_go"].disabled, true);
  r.confirm();
  assert.equal(r.elements["#vd_go"].disabled, false);
});

test("a failed refresh discards the previous plan and offers another read", async () => {
  let fail = false;
  const r = review(async () => {if (fail) throw new Error("Unavailable"); return plan();});
  await r.context.volumeDelete(target);
  r.confirm();
  fail = true;
  await r.context.volumeDeleteRefresh();
  assert.equal(r.context.__volumeDeletePlan, null);
  assert.match(r.html(), /Impact check failed/);
  assert.match(r.html(), /Refresh review/);
  assert.doesNotMatch(r.html(), /volumeDeleteNow|vd_confirm/);
});

test("late success and failure cannot overwrite another dialog or a newer review", async () => {
  for (const fail of [false, true]) {
    const pendingCalls = [];
    const r = review(() => new Promise((resolve, reject) => pendingCalls.push({resolve, reject})));
    const old = r.context.volumeDelete(target);
    const newer = r.context.volumeDelete({...target, name: "another-volume"});
    if (fail) pendingCalls[0].reject(new Error("Unavailable")); else pendingCalls[0].resolve(plan());
    await old;
    assert.match(r.html(), /Checking what uses the volume/);
    assert.equal(r.context.__volumeDeletePlan, null);
    r.replace("Another dialog");
    if (fail) pendingCalls[1].reject(new Error("Unavailable")); else pendingCalls[1].resolve(plan());
    await newer;
    assert.equal(r.html(), "Another dialog");
    assert.equal(r.context.__volumeDeletePlan, null);
  }
});

test("an attached volume still asks the user to stop and unmount it", async () => {
  const p = plan(true);
  p.longhorn.state = "attached";
  p.longhorn.attached_node = "k3s-2";
  const r = review(async () => p);
  await r.context.volumeDelete(target);
  assert.match(r.html(), /Stop the apps that use it first/);
  assert.doesNotMatch(r.html(), /Longhorn reports the volume as detached/);
});

// #932 follow-up: a Released volume whose claim name an app uses again. The
// review is asked for by the PV, sets it beside the volume the app uses now,
// and is confirmed by the Released volume's own name.
const released = {namespace: "lab", pvc_name: "notes-data", name: "pvc-old", pv: "pvc-old"};
function releasedPlan(blocked = false) {
  return {namespace: "lab", name: "notes-data", uid: "lh-uid", orphan: true, released: true, confirm: "pvc-old",
    phase: "Claim name in use again", inventory_complete: true, blocked,
    blocking_reasons: blocked ? ["This is the volume the claim uses now"] : [], warnings: [], consumers: [],
    current: {claim_uid: "claim-new", phase: "Bound", pv: "pvc-new", pv_uid: "pv-new-uid", longhorn: "pvc-new",
      consumers: [{kind: "Pod", name: "notes-7d8f", namespace: "lab", active: true, mounts: []}]},
    longhorn: {name: "pvc-old", state: "detached", attached_node: "", replicas: 2},
    pv: {name: "pvc-old", uid: "pv-old-uid", phase: "Released", claim_uid: "claim-old", longhorn: "pvc-old", reclaim_policy: "Retain"},
    actions: {detach: {complete: !blocked}, delete_claim: {enabled: false}, delete_data: {enabled: !blocked}}};
}

test("a reused claim name: the review asks for that PV and sets it beside the volume the app uses now", async () => {
  const calls = [];
  const r = review(async path => {calls.push(path); return releasedPlan();});
  await r.context.volumeDelete(released);
  assert.match(calls[0], /ns=lab&name=notes-data&volume=pvc-old&pv=pvc-old$/);
  const html = r.html();
  for (const text of ["pvc-old", "pv-old-uid", "Released", "pvc-new", "pv-new-uid", "Bound", "notes-7d8f"]) assert.ok(html.includes(text), text);
  assert.match(html, /is not deleted or changed/);
  assert.match(html, /data-need="admin"/);
});

test("a reused claim name is confirmed by the Released volume's name, and the delete names that PV", async () => {
  const sent = [];
  const r = review(async (path, init) => {if (init) {sent.push(JSON.parse(init.body)); return {message: "ok"};} return releasedPlan();});
  Object.assign(r.context, {closeModal: () => {}, resetPaint: () => {}, viewStorage: () => {}});
  await r.context.volumeDelete(released);
  r.confirm();
  assert.equal(r.elements["#vd_go"].disabled, true, "the claim name does not confirm it");
  r.elements["#vd_confirm"].value = "pvc-old";
  r.context.volumeDeleteGate();
  assert.equal(r.elements["#vd_go"].disabled, false);
  await r.context.volumeDeleteNow("lab", "notes-data", "lh-uid");
  assert.equal(sent.length, 1);
  assert.equal(sent[0].pv, "pvc-old");
  assert.equal(sent[0].confirmation, "pvc-old");
  assert.equal(sent[0].volume, "pvc-old");
  assert.equal(sent[0].pv_uid, "pv-old-uid");
});

test("a reused claim name the server refuses keeps the delete off", async () => {
  const r = review(async () => releasedPlan(true));
  await r.context.volumeDelete(released);
  assert.match(r.html(), /This is the volume the claim uses now/);
  assert.match(r.html(), /Refresh review/);
  assert.doesNotMatch(r.html(), /volumeDeleteNow|vd_confirm|vd_action/);
});

test("a delete started from an app's old-volume row stays on the Containers page", async () => {
  const shown = [];
  const r = review(async (path, init) => init ? {message: "ok"} : releasedPlan());
  Object.assign(r.context, {closeModal: () => {}, resetPaint: () => {}, STATE: {view: "workloads"},
    viewWorkloads: () => shown.push("workloads"), viewStorage: () => shown.push("storage")});
  vm.runInContext("var STATE = window.STATE;", r.context);
  await r.context.volumeDelete(released);
  r.confirm();
  r.elements["#vd_confirm"].value = "pvc-old";
  r.context.volumeDeleteGate();
  await r.context.volumeDeleteNow("lab", "notes-data", "lh-uid");
  assert.deepEqual(shown, ["workloads"]);
});

// #TBD-backup-delete-checks: "N backups are kept" counted failed and unfinished
// backups; only a restorable backup keeps a copy of the data.
function backupReview(backups) {
  const r = review(async () => ({...plan(), backups}));
  vm.runInContext(fs.readFileSync(require.resolve("../web/js/core-format.js"), "utf8"), r.context);
  return r;
}
const deleteDataOption = html => html.match(/<label class="volume-delete-option danger[^"]*">[\s\S]*?<\/label>/)[0];

test("permanent delete counts only restorable backups as kept, with the newest one's day", async () => {
  const r = backupReview({count: 3, restorable: 2, newest_restorable: "2026-12-01T02:30:00Z", running: 0});
  await r.context.volumeDelete(target);
  const option = deleteDataOption(r.html());
  const day = vm.runInContext('fmtDay("2026-12-01T02:30:00Z")', r.context);
  assert.ok(option.includes(`2 restorable backups are kept, newest ${day}.`), option);
  assert.doesNotMatch(option, /3 backups/);
  assert.match(r.html(), /Backups<\/[^>]+>\s*<[^>]+>2 restorable · 1 failed or unfinished/);
});

test("with no restorable backup the review says the data cannot be recovered, and still allows the typed delete", async () => {
  const r = backupReview({count: 1, restorable: 0, newest_restorable: "", running: 0});
  await r.context.volumeDelete(target);
  const option = deleteDataOption(r.html());
  assert.match(option, /No restorable backup is kept\. The data cannot be recovered afterwards\./);
  assert.doesNotMatch(option, /disabled/);
  r.confirm();
  assert.equal(r.elements["#vd_go"].disabled, false);
});

test("a backup still running is named, as deleting the volume stops it", async () => {
  const r = backupReview({count: 2, restorable: 1, newest_restorable: "2026-12-01T02:30:00Z", running: 1});
  await r.context.volumeDelete(target);
  assert.match(deleteDataOption(r.html()), /A backup of this volume is still running\. Deleting the volume stops it\./);
});

test("a backup list that could not be read shows ? and asks for a refresh, never that no backup is kept", async () => {
  const r = review(async () => ({...plan(), backups: {unread: true}, actions: {...plan().actions, delete_data: {enabled: false}}}));
  vm.runInContext(fs.readFileSync(require.resolve("../web/js/core-format.js"), "utf8"), r.context);
  await r.context.volumeDelete(target);
  assert.match(r.html(), /Backups<\/[^>]+>\s*<[^>]+>\?</);
  const option = deleteDataOption(r.html());
  assert.match(option, /The backup list could not be read\. Refresh the review\./);
  assert.doesNotMatch(option, /No restorable backup|cannot be recovered/);
});

test("a claim shown without a volume is reviewed as one without; one with a volume or a PV is not (#1905)", async () => {
  const asked = async x => {
    const calls = [], r = review(async path => { calls.push(path); return plan(); });
    await r.context.volumeDelete(x);
    await r.context.volumeDeleteRefresh();
    return calls;
  };
  for (const path of await asked({namespace: "lab", pvc_name: "scratch", name: ""})) assert.match(path, /&volume=&unbound=1$/);
  for (const path of await asked(target)) assert.doesNotMatch(path, /unbound/);
  for (const path of await asked({...target, name: "", pv: "pvc-old"})) assert.doesNotMatch(path, /unbound/);
});
