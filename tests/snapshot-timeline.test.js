"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const context = { window: {}, console, document: {addEventListener() {}}, esc: x => String(x).replaceAll("<", "&lt;"), icon: () => "<svg></svg>" };
vm.createContext(context);
require("./helpers/load-time")(context);
context.jsArg = s => JSON.stringify(String(s ?? "")); context.jsq = s => (context.esc || String)(context.jsArg(s));
vm.runInContext(fs.readFileSync("web/js/ui.js", "utf8"), context);
context.inFlight = (key, run) => run();   // core-api.js's double-click guard (write-once.test.js)
vm.runInContext(fs.readFileSync("web/js/metrics-utils.js", "utf8"), context);
context.bytesText = context.window.bytesText;   // sizes are scaled (#TBD-backup-delete-checks)
vm.runInContext(fs.readFileSync("web/js/views-protect.js", "utf8"), context);

test("cleanup shows live volume-wide percentage and never invents completion", () => {
  const html = context.snapshotCleanupHtml({known: true, active: true, percent: 51, errors: []});
  assert.match(html, /Current merge 51%/);
  assert.match(html, /aria-valuenow="51"/);
  assert.match(html, /this merge on the slowest copy/);
  assert.match(context.snapshotCleanupHtml({error: "<offline>"}), /&lt;offline>/);
  assert.doesNotMatch(context.snapshotCleanupHtml({known: false, active: false}), /100%|complete/);
  assert.match(context.snapshotCleanupHtml({known: true, active: true, percent: null}), /in progress/);
});

test("the queue survives a pause and an external purge only lists requested snapshots", () => {
  const queue = {paused: true, items: [{name: "first", state: "Complete"}, {name: "second", state: "Queued"}], keep: "latest"};
  const html = context.snapshotCleanupHtml({active: false, queue});
  assert.match(html, /Queue paused · 1 of 2 complete/);
  assert.match(html, /second[\s\S]*Paused[\s\S]*Keep · latest/);
  const external = context.snapshotCleanupHtml({active: true, percent: 46}, [{name: "old", deleting: true}, {name: "other"}]);
  assert.match(external, /Current merge 46%[\s\S]*Removal requested for 1 snapshot/);
  assert.doesNotMatch(external, /other|of 2/);
});

test("timeline distinguishes system and user points and protects live head", () => {
  const html = context.snapshotTimeline([
    {name: "manual", source: "user", ready: true, created: "2026-09-26T12:00:00Z", size_mb: 10},
    {name: "expand", source: "system", ready: true, created: "2026-09-25T12:00:00Z", size_mb: 20, children: ["volume-head"]}
  ], "vol", "Media");
  assert.ok(html.indexOf("expand") < html.indexOf("manual"));
  assert.match(html, />System</);
  assert.match(html, />User</);
  assert.match(html, /Current volume[\s\S]*Uses #1/);
  assert.doesNotMatch(html, /newest snapshot/);
  assert.match(html, /<time datetime=/);
  assert.equal((html.match(/lhRevert\(/g) || []).length, 1);
  assert.match(html, /1 restore point/);
  assert.doesNotMatch(html, /lhSnapDel\('volume-head'/);
});
test("a rollback can leave a branch outside the live path and a restart gets its own origin",()=>{
  const html=context.snapshotTimeline([
    {name:"first",source:"scheduled",schedule:"nightly",created:"2026-01-01",ready:true,children:["last","second"]},
    {name:"second",source:"user",restart_preparation:true,created:"2026-01-02",parent:"first",children:["volume-head"],ready:true},
    {name:"last",source:"system",created:"2026-01-03",parent:"first",children:[],ready:true}
  ],"vol","Media");
  assert.match(html,/Uses #2/);
  assert.match(html,/Used by #2, #3/);
  assert.match(html,/Created by schedule nightly/);
  assert.match(html,/Restart preparation/);
  assert.match(html,/Based on<\/dt><dd>#1/);
  assert.equal((html.match(/Used by live volume/g)||[]).length,1);
});
test("the current line passes behind a separate branch and ends at the volume",()=>{
  const graph=context.snapshotGraph([
    {name:"root",children:["side","current"]},
    {name:"side",created:"2026-01-02"},
    {name:"current",created:"2026-01-03",children:["volume-head"]}
  ]);
  assert.equal(graph.incomplete,false);
  assert.match(graph.rail(0),/snap-edge fork"/);
  assert.match(graph.rail(0),/snap-edge out live/);
  assert.match(graph.rail(1),/snap-edge through live/);
  assert.match(graph.rail(1),/snap-dot"/);
  assert.match(graph.rail(2),/snap-dot live/);
  assert.match(graph.rail(3),/snap-edge in live/);
  assert.doesNotMatch(graph.rail(3),/snap-edge out/);
});
test("equal or missing timestamps keep parents first and the text matches the line",()=>{
  const html=context.snapshotTimeline([
    {name:"a",children:["volume-head"]},
    {name:"z",children:["a"]}
  ],"vol","Media");
  assert.match(html,/Based on<\/dt><dd>#1/);
  assert.match(html,/Used by #2/);
  assert.match(html,/Uses #2/);
  assert.doesNotMatch(html,/missing or inconsistent/);
});
test("conflicting parents and cycles cannot draw a false branch",()=>{
  const graph=context.snapshotGraph([
    {name:"a",parent:"b",children:["c"]},{name:"b",parent:"a"},
    {name:"c",parent:"b",children:["volume-head"]}
  ]);
  assert.equal(graph.incomplete,true);
  for (const i of [0,1]) assert.doesNotMatch(graph.rail(i),/snap-edge|snap-dot live/);
  assert.doesNotMatch(graph.rail(2),/snap-edge in/);
});
test("conflicting head links, missing parents and untrusted metadata stay explicit",()=>{
  const html=context.snapshotTimeline([
    {name:"a",source:"scheduled",schedule:"<job>",parent:"gone",children:["volume-head"]},
    {name:"b",source:"system",children:["volume-head"]},
    {name:"volume-head",source:"user",ready:true}
  ],"vol","Media");
  assert.match(html,/link to the current volume is unconfirmed/);
  assert.match(html,/Snapshot missing from this list/);
  assert.doesNotMatch(html,/Used by live volume|<job>|lhSnapDel\("volume-head"/);
});
test("children can be identified from their parent even when the child list is missing",()=>{
  const html=context.snapshotTimeline([{name:"a",source:"system"},{name:"b",parent:"a",source:"scheduled"}],"vol","Media");
  assert.match(html,/Used by #2/);
  assert.match(html,/Dependencies unconfirmed/);
  assert.match(html,/Size unknown/);
});
test("space management offers cleanup review before other actions and leaves deletion to the confirmation",()=>{
  const html=context.snapshotTimeline([{name:"daily",source:"scheduled",ready:true}], "vol", "Media", true);
  assert.match(html,/lhSnapDel\(/);
  assert.ok(html.indexOf("lhSnapDel(") < html.indexOf("lhRevert("));
  assert.doesNotMatch(html,/lhSnapDeleteGo|\/api\/lh\/snapshot\/delete/);
});
test("unknown timestamps and sources do not pretend to be scheduled", () => {
  const html = context.snapshotTimeline([{name: "<unsafe>", ready: false, created: "bad"}], "vol", "Media");
  assert.match(html, /Snapshot time unavailable/);
  assert.match(html, /Unknown source/);
  assert.doesNotMatch(html, /Scheduled|<unsafe>|Invalid Date/);
  assert.match(html, /disabled/);
});
test("removed recovery points cannot be rolled back from the timeline", () => {
  const html = context.snapshotTimeline([{name: "old", source: "user", ready: true, removed: true, deleting: true}], "vol", "Media");
  assert.match(html, /cleanup pending/);
  assert.match(html, /Track cleanup/);
  assert.match(html, /lhSnaps\(/);
  assert.doesNotMatch(html, /lhSnapDel\(/);
  assert.doesNotMatch(html, /lhRevert\(/);
});

test("a rollback sends back what the person reviewed", async () => {
  const body = {innerHTML: ""};
  const sent = [];
  const plan = {consumers: [], blockers: [], ready: true, created: "", review_token: "seen-this"};
  context.childModal = () => {};
  context.closeModal = () => {};
  context.toast = () => {};
  context.$ = () => body;
  context.api = async (url, options) => {
    if (!options) return plan;
    sent.push(JSON.parse(options.body));
    return {detail: "started", operation: {}};
  };
  await context.window.lhRevert("vol", "snap", "Media");
  const call = /lhRevertGo\((.*?)\)">/.exec(body.innerHTML);
  assert.ok(call, body.innerHTML);
  const args = JSON.parse(`[${call[1]}]`);
  await context.window.lhRevertGo(...args);
  assert.deepEqual(sent, [{volume: "vol", snapshot: "snap", review_token: "seen-this"}]);
});
