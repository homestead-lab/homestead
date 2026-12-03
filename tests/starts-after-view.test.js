"use strict";
// Starts after (#746) in the web UI: Edit → Placement's block, what Edit
// sends, the review line, and what the Apps list and Start say while an app
// waits for another.
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");

function load(extra = {}) {
  const c = { window: {}, console, URLSearchParams, Map, Set, Date, document: { addEventListener() {} },
    $: () => null, $$: () => [], esc: s => String(s ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;"),
    STATE: { data: {} }, tip: t => `<span class="tip">${t}</span>`, icon: () => "",
    // core.js's fmtClock takes seconds or ms; local time, here UTC for a fixed answer.
    fmtClock: v => new Date(v < 1e12 ? v * 1000 : v).toISOString().slice(11, 16), ...extra };
  vm.createContext(c);
  c.jsArg = s => JSON.stringify(String(s ?? "")); c.jsq = s => c.esc(c.jsArg(s));
  for (const f of ["web/js/ui.js", ...require("./helpers/workloads-source").paths(), ...require("./helpers/lifecycle-source").files(), ...require("./helpers/storage-source").files()])
    vm.runInContext(fs.readFileSync(f, "utf8"), c);
  return c;
}

const candidates = [
  { ns: "lab", app: "postgres", services: [{ name: "postgres", ports: [5432] }] },
  { ns: "lab", app: "frigate", services: [{ name: "frigate", ports: [5000, 8554] }] },
  { ns: "data", app: "redis", services: [{ name: "redis", ports: [6379] }] },
  { ns: "lab", app: "worker", services: [] },
];
const form = (over = {}) => ({ after: [], timeout: 300, on_timeout: "start", unreadable: false, managed_by: null,
  gate: "none", candidates, git: "", ...over });
const ctx = { ns: "lab", name: "app-1" };

test("the block lists the stored apps, with other namespaces and a port choice where there is one", () => {
  const c = load();
  const html = c.startsAfterBlock(form({ after: [{ ns: "lab", app: "frigate", service: "frigate", port: 8554 }], gate: "rendered" }), ctx);
  assert.match(html, /Starts after/);
  assert.match(html, /<option value="lab\/frigate" selected>frigate<\/option>/);
  assert.match(html, /redis · data/);
  assert.match(html, /<option value="frigate:8554" selected>8554<\/option>/);
  assert.match(html, /value="5"/, "300 s is shown as 5 minutes");
  assert.match(html, /Start anyway/);
  assert.match(html, /Keep waiting/);
  assert.match(html, /<option value="lab\/worker" disabled>worker · has no TCP port to wait for<\/option>/);
});

test("an app that has gone stays in its row, marked", () => {
  const html = load().startsAfterBlock(form({ after: [{ ns: "lab", app: "old-db", service: "old-db", port: 5432 }] }), ctx);
  assert.match(html, /<option value="lab\/old-db" selected>old-db \(gone\)<\/option>/);
});

test("a name is escaped", () => {
  const html = load().startsAfterBlock(form({ after: [{ ns: "lab", app: "<b>x", service: "s", port: 1 }] }), ctx);
  assert.doesNotMatch(html, /<b>x/);
  assert.match(html, /&lt;b>x/);
});

test("an app Flux applies shows the lines to commit and offers to show them for a change", () => {
  const html = load().startsAfterBlock(form({ managed_by: "Flux", after: [{ ns: "lab", app: "postgres", service: "postgres", port: 5432 }],
    gate: "not-committed", git: "metadata:\n  annotations:\n    homestead.io/starts-after: x\n" }), ctx);
  assert.match(html, /<pre[^>]*id="e_starts_git"[^>]*>metadata:/);
  assert.match(html, /Commit the lines below to Flux/);
  assert.match(html, /Show the lines to commit/);
});

test("a read that failed says so and offers nothing to change", () => {
  const html = load().startsAfterBlock({ error: "the API timed out" }, ctx);
  assert.match(html, /Starts after could not be read\. the API timed out/);
  assert.match(html, /Retry/);
  assert.doesNotMatch(html, /id="e_starts_rows"/);
});

test("a setting edited by hand is said, and can be cleared", () => {
  const html = load().startsAfterBlock(form({ unreadable: true }), ctx);
  assert.match(html, /cannot be read/);
  assert.match(html, /Clear it/);
});

test("Homestead and its helpers are told they can't wait", () => {
  const html = load().startsAfterBlock(form(), { ...ctx, fixed: true });
  assert.match(html, /cannot wait for other apps/);
  assert.doesNotMatch(html, /id="e_starts_rows"/);
});

test("what Edit sends: nothing untouched, minutes as seconds when changed, an empty list when cleared", () => {
  const c = load();
  const base = form({ after: [{ ns: "lab", app: "postgres", service: "postgres", port: 5432 }] });
  const rows = [{ ns: "lab", app: "postgres", service: "postgres", port: 5432 }];
  assert.equal(c.startsAfterValue(base, { dirty: false, rows, minutes: 5, on_timeout: "start" }), undefined);
  assert.equal(c.startsAfterValue(base, { dirty: true, rows, minutes: 5, on_timeout: "start" }), undefined, "the same again is no change");
  assert.deepEqual(JSON.parse(JSON.stringify(c.startsAfterValue(base, { dirty: true, rows, minutes: 2.5, on_timeout: "wait" }))),
    { after: rows, timeout: 150, on_timeout: "wait" });
  assert.deepEqual(JSON.parse(JSON.stringify(c.startsAfterValue(base, { dirty: true, rows: [], minutes: 5, on_timeout: "start" }))),
    { after: [], timeout: 300, on_timeout: "start" });
  assert.equal(c.startsAfterValue({ error: "x" }, { dirty: true, rows, minutes: 5, on_timeout: "start" }), undefined, "never after a failed read");
  assert.equal(c.startsAfterValue(form({ managed_by: "Flux" }), { dirty: true, rows, minutes: 5, on_timeout: "start" }), undefined, "never on a managed app");
  assert.ok(c.startsAfterValue(form({ unreadable: true }), { dirty: true, rows: [], minutes: 5, on_timeout: "start" }), "clearing a hand-edited one is a change");
});

test("the review says what saving does", () => {
  const c = load();
  assert.equal(c.startsAfterReviewLine("app-1", { after: [{ app: "postgres" }, { app: "redis" }] }),
    "Saving restarts app-1 once: its pods wait for postgres and redis before starting.");
  assert.equal(c.startsAfterReviewLine("app-1", { after: [] }), "Saving restarts app-1 once: its pods no longer wait for other apps.");
  assert.equal(c.startsAfterReviewLine("app-1", undefined), "");
});

test("a refusal about Starts after is recognised; others are not", () => {
  const c = load();
  for (const text of ["a cycle: app-1 → app-2 → app-1", "app-2 has no Service with a TCP port, so nothing can tell when it is ready",
    "app-2's Service has no port 9", "app-1 does not use cluster DNS (dnsPolicy Default), so it can't find app-2; set dnsPolicy to ClusterFirst",
    "an app can't start after itself", "wait up to must be between 30 s and 60 min"])
    assert.ok(c.startsAfterRefusal(text), text);
  assert.ok(!c.startsAfterRefusal("Every container needs a name and image"));
});

test("which picked apps are stopped, so a start would wait", () => {
  const c = load();
  const others = [{ ns: "lab", name: "postgres", desired: 0 }, { ns: "lab", name: "frigate", desired: 1 }];
  assert.deepEqual([...c.startsAfterStopped([{ ns: "lab", app: "postgres" }, { ns: "lab", app: "frigate" }, { ns: "lab", app: "gone" }], others)],
    ["postgres", "gone"]);
});

test("a StatefulSet it waits for is stopped only when the form says so", () => {
  const c = load();
  const cands = [{ ns: "data", app: "pg", kind: "StatefulSet", stopped: false, services: [{ name: "pg", ports: [5432] }] },
    { ns: "data", app: "cache", kind: "StatefulSet", stopped: true, services: [{ name: "cache", ports: [6379] }] }];
  assert.deepEqual([...c.startsAfterStopped([{ ns: "data", app: "pg" }, { ns: "data", app: "cache" }], [], cands)], ["cache"]);
  assert.deepEqual([...c.startsAfterStopped([{ ns: "lab", app: "gone" }], [], cands)], ["gone"], "no candidate: today's rule");
});

const NOW = Date.parse("2026-10-23T07:10:00Z") / 1000;
test("a row waiting for an app gets the Waiting chip and how long", () => {
  const w = { name: "app-1", start_wait: { waiting_for: ["app-2"], since: NOW - 180 }, start_setting: { timeout: 300, after: [] }, start_gate: "rendered" };
  const r = load().startWaitText(w, NOW);
  assert.equal(r.chip, "Waiting");
  assert.equal(r.tone, "warn");
  assert.equal(r.line, "Waiting for app-2 (3 min of 5 min)");
});

test("a row that started without an app says when and why", () => {
  const w = { name: "app-1", start_wait: { started_without: ["app-2"], at: Date.parse("2026-10-23T07:05:00Z") / 1000 },
    start_setting: { timeout: 300, after: [] }, start_gate: "rendered" };
  const r = load().startWaitText(w, NOW);
  assert.equal(r.chip, "");
  assert.equal(r.line, "Started without app-2 at 07:05, because app-2 was not ready after 5 min");
});

test("a gate that doesn't match, one not committed, and a setting that can't be read", () => {
  const c = load();
  assert.equal(c.startWaitText({ start_gate: "differs", start_setting: { after: [], timeout: 300 } }, NOW).line,
    "Its start order does not match its setting. Restore it in Edit → Placement.");
  assert.equal(c.startWaitText({ start_gate: "missing", start_setting: { managed: true, after: [], timeout: 300 } }, NOW).line,
    "Its start order is not committed yet. Commit the lines shown in Edit.");
  assert.equal(c.startWaitText({ start_unreadable: true, start_gate: "differs", start_note: "its Starts after setting could not be read" }, NOW).line,
    "Its Starts after setting could not be read");
  assert.equal(c.startWaitText({ start_unreadable: true, start_gate: "differs" }, NOW).line,
    "Its Starts after setting cannot be read. Set it again in Edit.");
  assert.equal(c.startWaitText({ start_gate: "none" }, NOW), null);
  assert.equal(c.startWaitText({}, NOW), null);
});

test("the apps it starts after, with the gone ones marked", () => {
  const c = load();
  assert.equal(c.startsAfterNames({ start_setting: { after: [{ ns: "lab", app: "postgres", gone: false }, { ns: "lab", app: "old", gone: true }] } }),
    "postgres, old (gone)");
  assert.equal(c.startsAfterNames({ starts_after: ["postgres"] }), "postgres");
  assert.equal(c.startsAfterNames({}), "");
});

test("Start says which stopped apps it will wait for", () => {
  const c = load();
  assert.equal(c.startWaitsLine("app-1", ["app-2"], 300), " app-2 is stopped, so app-1 waits for it up to 5 min.");
  assert.equal(c.startWaitsLine("app-1", ["app-2", "app-3"], 90), " app-2 and app-3 are stopped, so app-1 waits for them up to 1.5 min.");
  assert.equal(c.startWaitsLine("app-1", ["app-2"], null), " app-2 is stopped, so app-1 waits for it before it starts.");
  assert.equal(c.startWaitsLine("app-1", [], 300), "");
});

test("the Architecture page links an app to the apps it starts after, and keeps them per cluster", () => {
  const c = load();
  const graph = c.architectureData({ clusters: [{ site: { id: "a" }, workloads: [{ id: "w:lab/x", claims: [], after: [{ id: "w:lab/y", committed: false }] }],
    volumes: [], nodes: [], vips: [], jobs: [] }] });
  assert.deepEqual(JSON.parse(JSON.stringify(graph.workloads[0].after)), [{ id: "w:a/lab/y", committed: false }]);
  const links = c.archStartLinks([{ id: "w:lab/x", after: [{ id: "w:lab/y", committed: true }, { id: "w:lab/z", committed: false }] }, { id: "w:lab/y" }]);
  assert.deepEqual(JSON.parse(JSON.stringify(links)), [["w:lab/x", "w:lab/y", "starts-after"], ["w:lab/x", "w:lab/z", "starts-after pending"]]);
});

// Review fixes.
test("picking an app rebuilds only its port choice, so the app list keeps focus", () => {
  const c = load();
  EDIT(c);
  const port = { innerHTML: "", hidden: true }, row = { removed: false, remove() { this.removed = true; }, q: s => s === ".sa-port" ? port : null };
  const select = { value: "lab/frigate", closest: () => row };
  c.$ = (sel, root) => root?.q ? root.q(sel) : null;
  c.startsAfterChanged = () => {};
  c.window.startsAfterAppPicked(select);
  assert.equal(row.removed, false);
  assert.match(port.innerHTML, /<option value="frigate:5000">5000<\/option><option value="frigate:8554">8554<\/option>/);
  assert.equal(port.hidden, false);
  select.value = "lab/postgres";
  c.window.startsAfterAppPicked(select);
  assert.equal(port.hidden, true, "one port: nothing to choose");
});

function EDIT(c, over = {}) {
  vm.runInContext(`EDIT_STARTS = ${JSON.stringify({ form: form(over), ctx, dirty: false })}`, c);
}

test("rows are labelled for screen readers", () => {
  const html = load().startsAfterBlock(form({ after: [{ ns: "lab", app: "postgres", service: "postgres", port: 5432 }] }), ctx);
  assert.match(html, /aria-label="Remove this app"/);
  assert.match(html, /role="group" aria-labelledby="e_starts_apps"/);
  assert.match(html, /id="e_starts_apps"/);
});

test("a changed Starts after on an app Flux applies is said in the review, not dropped silently", () => {
  const c = load();
  assert.equal(c.startsAfterManagedNote(form({ managed_by: "Flux" }), true),
    "Starts after is not saved here, because Flux manages this app. Commit the lines shown under Placement.");
  assert.equal(c.startsAfterManagedNote(form({ managed_by: "Flux" }), false), "");
  assert.equal(c.startsAfterManagedNote(form(), true), "");
});

test("Show the lines to commit asks for the lines only, and never saves", async () => {
  const c = load();
  EDIT(c, { managed_by: "Flux" });
  const pre = { textContent: "", hidden: true }, sent = [];
  c.$ = sel => sel === "#e_starts_git" ? pre : null;
  c.$$ = () => [];
  c.api = async (path, opts) => { sent.push([path, JSON.parse(opts.body)]); return { git: "metadata: x\n" }; };
  c.toast = () => { throw new Error("no toast: nothing was saved"); };
  await c.window.startsAfterLines();
  assert.equal(sent[0][0], "/api/workloads/starts-after");
  assert.equal(sent[0][1].lines, true);
  assert.equal(pre.textContent, "metadata: x\n");
  assert.equal(pre.hidden, false);
});

test("the time is checked only when there are apps to wait for", () => {
  const c = load();
  assert.equal(c.startsAfterProblem({ after: [], timeout: NaN, on_timeout: "start" }), "");
  assert.equal(c.startsAfterProblem({ after: [{ app: "x" }], timeout: 10, on_timeout: "start" }), "Wait up to must be between 0.5 and 60 minutes");
  assert.equal(c.startsAfterProblem({ after: [{ app: "x" }], timeout: 300, on_timeout: "start" }), "");
  assert.equal(c.startsAfterProblem(undefined), "");
});

test("a gate changed outside Homestead can be put back, which sends the setting again", () => {
  const c = load();
  const stored = [{ ns: "lab", app: "postgres", service: "postgres", port: 5432 }];
  const base = form({ after: stored, gate: "differs" });
  assert.match(c.startsAfterBlock(base, ctx), /Put the start gate back/);
  assert.doesNotMatch(c.startsAfterBlock(form({ after: stored, gate: "rendered" }), ctx), /Put the start gate back/);
  assert.doesNotMatch(c.startsAfterBlock(form({ after: stored, gate: "not-committed", managed_by: "Flux" }), ctx), /Put the start gate back/);
  assert.deepEqual(JSON.parse(JSON.stringify(c.startsAfterValue(base, { dirty: true, restore: true, rows: stored, minutes: 5, on_timeout: "start" }))),
    { after: stored, timeout: 300, on_timeout: "start", restore_gate: true });
});

// The Starts after hint: a database, cache or broker the app uses, with no rule for it.
const HINT = [{ ns: "lab", app: "mosquitto", service: "mosquitto", port: 1883, provides: "broker" }];
test("the hint names what the app uses and what can happen", () => {
  const c = load();
  assert.equal(c.startsHintText(HINT), "Uses mosquitto. After a cluster restart, this app can start before it.");
  assert.equal(c.startsHintText([...HINT, { ...HINT[0], app: "redis" }]),
    "Uses mosquitto and redis. After a cluster restart, this app can start before them.");
});

// schedules.js, autoupdate.js and fleet.js are not loaded here: their helpers as they are.
const rowHelpers = (role = "operator") => ({ scheduleTag: () => "", autoUpdateTag: () => "", remoteRow: r => !!(r?.site && !r.site.self),
  can: need => ({ viewer: 0, operator: 1, admin: 2 })[role] >= ({ viewer: 0, operator: 1, admin: 2 })[need] });
const ROW = [{ ns: "lab", app: "mosquitto", provides: "broker" }];
test("an operator's row gets a quiet button that opens Edit, named for what it does", () => {
  const c = load(rowHelpers("operator"));
  const chip = c.startHintChip({ ns: "lab", name: "frigate", start_hint: ROW });
  assert.match(chip, /^<button type="button" class="start-hint" aria-label="Add start order for mosquitto" onclick="startsHintOpen\(&quot;lab&quot;,&quot;frigate&quot;\)">/);
  assert.match(chip, /<span class="ui-chip neutral slim">No start order<\/span><\/button>$/, "styled as the chip, neutral");
  assert.doesNotMatch(chip, /data-tip|title=|tabindex/, "no tip of its own: the row's status card gives the reason");
  assert.doesNotMatch(chip, /\b(warn|bad|ok)\b/);
  assert.match(c.startHintChip({ ns: "lab", name: "frigate", start_hint: [...ROW, { ns: "data", app: "redis", provides: "cache" }] }),
    /aria-label="Add start order for mosquitto and redis"/);
  assert.equal(c.startHintChip({ start_hint: [] }), "");
  assert.equal(c.startHintChip({}), "", "an older server sends none");
  assert.equal(c.startHintChip({ ns: "lab", name: "x", start_hint: ROW, site: { id: "b" } }), "", "a linked cluster's app has its own Edit");
  assert.match(c.workloadStateTags({ ns: "lab", name: "frigate", start_hint: ROW }, null, { row: true }), /<span class="hide-sm"><button[^]*No start order/,
    "a phone row stays compact: there the details and the status card show the hint");
  assert.doesNotMatch(c.workloadStateTags({ start_hint: ROW }, null), /start order/i, "a card's head has no room for it");
  const tags = c.workloadStateTags({ start_hint: ROW, start_wait: { waiting_for: ["mosquitto"], since: NOW - 5 }, start_setting: { timeout: 300 } }, null, { row: true });
  assert.match(tags, /Waiting/);
  assert.doesNotMatch(tags, /start order/i, "one start chip per row");
});

test("the label is true whether or not the app has rules already", () => {
  const c = load(rowHelpers("operator"));
  assert.match(c.startHintChip({ ns: "lab", name: "frigate", start_hint: ROW, starts_after: [], start_setting: null }), />No start order</);
  const some = { ns: "lab", name: "home-assistant", start_hint: ROW, starts_after: ["postgres"],
    start_setting: { after: [{ ns: "lab", app: "postgres", gone: false }], timeout: 300, on_timeout: "start" } };
  assert.match(c.startHintChip(some), />Start order: 1 missing</, "it has a rule for postgres: not \"No start order\"");
  assert.doesNotMatch(c.startHintChip(some), /No start order/);
  assert.match(c.startHintChip({ ...some, start_hint: [...ROW, { ns: "data", app: "redis", provides: "cache" }] }), />Start order: 2 missing</);
});

test("a viewer's row gets the plain chip: Edit is for operators", () => {
  const c = load(rowHelpers("viewer"));
  const chip = c.startHintChip({ ns: "lab", name: "frigate", start_hint: ROW });
  assert.equal(chip, '<span class="ui-chip neutral slim">No start order</span>');
  assert.doesNotMatch(chip, /<button|onclick|startsHintOpen/);
});

const MOSQUITTO = { ns: "lab", app: "mosquitto", kind: "StatefulSet", stopped: false, services: [{ name: "mosquitto", ports: [1883] }] };
test("Edit adds no visible word for a hint: the hinted app comes first in the list, with nothing more", () => {
  const c = load();
  const hinted = form({ hint: HINT, candidates: [...candidates, MOSQUITTO] });
  const plain = c.startsAfterBlock(form({ candidates: [...candidates, MOSQUITTO] }), ctx);
  const html = c.startsAfterBlock(hinted, ctx);
  const visible = h => h.replace(/<select[^]*?<\/select>/g, "").replace(/<[^>]+>/g, " ").split(/\s+/).filter(Boolean);
  assert.deepEqual(visible(html), visible(plain), "the same words as without a hint");
  assert.match(html, /id="e_starts_add"/, "the add button the row's button focuses");
  const row = c.startsAfterRow({}, hinted, ctx);
  assert.match(row, /<option value="">Choose an app…<\/option><option value="lab\/mosquitto">mosquitto<\/option>/);
  assert.doesNotMatch(row, /<option[^>]*title=/, "no title: nothing a phone or a keyboard cannot reach");
  assert.match(c.startsAfterRow({}, form({ candidates: [...candidates, MOSQUITTO] }), ctx), /Choose an app…<\/option><option value="lab\/postgres"/, "no hint: the order is as before");
});

test("the row's button opens Edit at Placement on Starts after's add button, and writes and fills in nothing", async () => {
  const opened = [], tab = { clicked: 0, click() { this.clicked++; } }, add = { focused: 0, focus() { this.focused++; } };
  const c = load({ document: { addEventListener() {}, getElementById: id => ({ "e_steps-tab-placement": tab, e_starts_add: add })[id] || null } });
  const sent = [];
  c.api = async (path, opts) => { if (opts?.method && opts.method !== "GET") sent.push(path); return {}; };
  c.window.wlEdit = async (ns, name) => { opened.push([ns, name]); };
  await c.window.startsHintOpen("lab", "home-assistant");
  assert.deepEqual(opened, [["lab", "home-assistant"]]);
  assert.deepEqual([tab.clicked, add.focused], [1, 1]);
  assert.deepEqual(sent, [], "no write");
  assert.equal(vm.runInContext("EDIT_STARTS.dirty", c), false, "nothing filled in");
});

test("the app's details say it too, for a phone and a card", () => {
  const c = load();
  assert.match(c.startsAfterFact({ start_hint: [{ ns: "lab", app: "mosquitto", provides: "broker" }] }),
    /Starts after<\/span><b>—<\/b><div class="dim xs">Uses mosquitto\. After a cluster restart, this app can start before it\.<\/div>/);
  assert.equal(c.startsAfterFact({ start_hint: [] }), "");
});

test("Start: several apps it keeps waiting for, and a read that failed", () => {
  const c = load();
  assert.equal(c.startWaitsLine("app-1", ["app-2"], 300, "wait"), " app-2 is stopped, so app-1 waits for it until it is up.");
  assert.equal(c.startWaitsLine("app-1", ["app-2", "app-3"], 300, "wait"), " app-2 and app-3 are stopped, so app-1 waits for them until they are up.");
  assert.equal(c.startWaitsLine("app-1", [], 300, "start", "could not check which apps it starts after: API down"),
    " Could not check which apps it starts after: API down.");
});
