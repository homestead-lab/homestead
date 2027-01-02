"use strict";
// Remove for a failed or cancelled import (#1301): the review lists what the import made, the volumes apart and unticked,
// and the request names a volume only when it was ticked.
const test = require("node:test"), assert = require("node:assert/strict");
const vm = require("node:vm");
const settle = () => new Promise(r => setImmediate(r));

function world(plan) {
  const log = [], boxes = [];
  const ctx = { console, URLSearchParams, Map, Set, Date, Promise, encodeURIComponent, icon: name => `<i data-icon="${name}"></i>`,
    document: { addEventListener() {}, getElementById: () => null }, STATE: { data: {} },
    $: key => key === "#imr_workload" ? null : null, $$: sel => sel === ".imr-volume" ? boxes : [],
    esc: value => String(value).replaceAll("<", "&lt;"), defaultNamespace: () => "lab", tip: t => t,
    modal: (title, html) => log.push(["modal", title, html]), closeModal: () => log.push(["closeModal"]),
    toast: (text, tone) => log.push(["toast", text, tone]), resetPaint() {}, viewImport() {},
    ask: async (q, o) => { log.push(["ask", q, o]); return true; },
    api: async (path, opts) => { const body = JSON.parse(opts.body); log.push(["api", path, body]); return path.endsWith("cleanup-plan") ? plan : { message: "Import removed." }; } };
  ctx.window = ctx; vm.createContext(ctx); require("./helpers/load-ui")(ctx);
  ctx.jsArg = s => JSON.stringify(String(s ?? "")); ctx.jsq = s => ctx.esc(ctx.jsArg(s));
  vm.runInContext(require("./helpers/lifecycle-source")(), ctx);
  ctx.viewImport = () => {};
  return { ctx, log, boxes };
}
const PLAN = { journalled: true, removable: true, known: true, workload: "notes", services: ["notes"], copy_job: true,
  volumes: [{ name: "notes-appdata", created: true }, { name: "notes-extra", created: true }] };

test("the review of a failed import lists what it made, and each volume apart and unticked", async () => {
  const w = world(PLAN); await w.ctx.importRemove("homestead-import-notes", "failed", "lab");
  const html = w.log.find(e => e[0] === "modal")[2];
  assert.match(html, /The app · notes/); assert.match(html, /The copy job/);
  assert.equal((html.match(/class="imr-volume"/g) || []).length, 2);
  assert.doesNotMatch(html, /imr-volume"[^>]*checked/, "kept unless ticked");
  assert.match(html, /Remove import<\/button>/);
});

test("Remove sends no volume unless it was ticked, and asks before deleting one", async () => {
  const w = world(PLAN);
  await w.ctx.importRemoveNow("homestead-import-notes", null, "lab");
  assert.deepEqual(w.log.find(e => e[0] === "api").slice(2)[0].remove_volumes, []);
  assert.ok(!w.log.some(e => e[0] === "ask"), "nothing to confirm");
  w.log.length = 0; w.boxes.push({ checked: true, value: "notes-appdata" }, { checked: false, value: "notes-extra" });
  await w.ctx.importRemoveNow("homestead-import-notes", null, "lab");
  assert.deepEqual(w.log.find(e => e[0] === "api")[2].remove_volumes, ["notes-appdata"]);
  assert.ok(w.log.some(e => e[0] === "ask" && /cannot be undone/.test(e[1])));
});

test("the copy job is listed only when it exists, and an app without the stamp is said to be kept", async () => {
  const w = world({ ...PLAN, copy_job: false, workload: "", kept_app: "notes" }); await w.ctx.importRemove("homestead-import-notes", "failed", "lab");
  const html = w.log.find(e => e[0] === "modal")[2];
  assert.doesNotMatch(html, /The copy job/);
  assert.match(html, /The app · notes is kept, since it does not carry this import's stamp/);
});

test("a plan that could not be read says so and offers Try again, never a review", async () => {
  const w = world(PLAN);
  w.ctx.api = async (path, opts) => { w.log.push(["api", path]); throw new Error("The cluster did not answer in time"); };
  await w.ctx.importRemove("homestead-import-notes", "failed", "lab");
  const html = w.log.find(e => e[0] === "modal")[2];
  assert.match(html, /could not read what this import created/);
  assert.match(html, /The cluster did not answer in time/);
  assert.match(html, /Try again/);
  assert.doesNotMatch(html, /Remove import<\/button>|imr-volume/, "nothing to remove is offered without a plan");
  const retry = /onclick="(importRemove\(.*?\))"[^>]*data-dialog-retry/.exec(html);
  assert.ok(retry, "Try again reads the plan again");
  w.log.length = 0; w.ctx.api = async (path) => { w.log.push(["api", path]); return PLAN; };
  vm.runInContext(retry[1].replaceAll("&quot;", '"'), w.ctx); await settle();
  assert.ok(w.log.some(e => e[0] === "modal" && /The app · notes/.test(e[2])), "the second read shows the review");
});
