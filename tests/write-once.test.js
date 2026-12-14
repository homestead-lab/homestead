"use strict";
/* A double click on a write button sends it once (deep sweep 13-3): Back up
   now made two backups, Take snapshot now two snapshots, Create volume an
   "already exists" error after its success. The pressed button shows it is
   working until the answer. */
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

function world(fails = false) {
  const posted = [], waiting = [];
  const button = { disabled: false, attrs: {}, closest: () => button,
    setAttribute(k, v) { this.attrs[k] = v; }, removeAttribute(k) { delete this.attrs[k]; } };
  const field = value => ({ value });
  const fields = { "#vc_name": field("media"), "#vc_ns": field("lab"), "#vc_size": field("10"), "#vc_mode": field("ReadWriteOnce"), "#vc_sc": field("longhorn") };
  const ctx = { setTimeout: () => 0, Promise, JSON, encodeURIComponent, event: { target: button },
    $: sel => fields[sel] || null, toast() {}, closeModal() {}, resetPaint() {}, viewStorage() {}, lhSnaps() {}, noteOperation() {},
    api: (path, init) => { posted.push(path); return new Promise((done, fail) => waiting.push(() => fails ? fail(new Error("the cluster said no")) : done({ detail: "ok" }))); } };
  ctx.window = ctx; ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync("web/js/core-api.js", "utf8").replace(/^async function api\(/m, "async function realApi("), ctx);
  const protect = fs.readFileSync("web/js/views-protect.js", "utf8");
  vm.runInContext(between(protect, "window.lhSnapNow =", "let restoreCheckTimer"), ctx);
  vm.runInContext(between(protect, "window.lhRevertGo =", "window.lhSnapDel ="), ctx);
  const volumes = require("./helpers/storage-source")();
  vm.runInContext(between(volumes, "window.volumeCreateNow =", "window.volumeEdit ="), ctx);
  const answer = async () => { while (waiting.length) waiting.shift()(); await new Promise(r => setImmediate(r)); };
  return { ctx, posted, button, answer };
}

async function sentOnce(call, path) {
  const w = world();
  const first = vm.runInContext(call, w.ctx), second = vm.runInContext(call, w.ctx);
  assert.deepEqual(w.posted, [path]);
  assert.equal(w.button.disabled, true);
  assert.equal(w.button.attrs["aria-busy"], "true");
  await w.answer(); await first; await second;
  assert.equal(w.button.disabled, false);
  assert.equal(w.button.attrs["aria-busy"], undefined);
  vm.runInContext(call, w.ctx);
  assert.equal(w.posted.length, 2, "once answered, it can be sent again");
}

test("a double click on Take snapshot now sends it once, and the button is busy until the answer",
  () => sentOnce("lhSnapNow('data-1','data')", "/api/lh/snapshot"));
test("a double click on Back up now sends it once", () => sentOnce("lhBackupNow('data-1','data')", "/api/lh/backup"));
test("a double click on Trim now sends it once", () => sentOnce("lhTrimNow('data-1')", "/api/lh/trim"));
test("a double click on Roll back sends it once", () => sentOnce("lhRevertGo('data-1','snap-1','token')", "/api/lh/snapshot/revert"));
test("a double click on Create volume sends it once", () => sentOnce("volumeCreateNow()", "/api/volumes/create"));

test("the same action on two volumes runs both", async () => {
  const w = world();
  vm.runInContext("lhBackupNow('data-1','a'); lhBackupNow('data-2','b')", w.ctx);
  assert.deepEqual(w.posted, ["/api/lh/backup", "/api/lh/backup"]);
});

test("a refused write releases the button, so it can be tried again", async () => {
  const w = world(true);
  const first = vm.runInContext("lhBackupNow('data-1','data')", w.ctx);
  assert.equal(w.button.disabled, true);
  await w.answer(); await first.catch(() => {});
  assert.equal(w.button.disabled, false);
  assert.equal(w.button.attrs["aria-busy"], undefined);
  vm.runInContext("lhBackupNow('data-1','data')", w.ctx);
  assert.equal(w.posted.length, 2, "the key is released too");
});
