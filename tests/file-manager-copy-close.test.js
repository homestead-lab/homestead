"use strict";

/* Closing the file manager while a copy or move between volumes runs: the
   server keeps both helpers until it ends, so Close asks first, as it does
   for a restore, and the closing toast says the helpers stay. */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");

function element() {
  return { innerHTML: "", textContent: "", hidden: false, value: "", dataset: {},
    classList: { toggle() {} }, setAttribute() {}, addEventListener() {}, querySelector: () => null };
}

async function open() {
  const calls = [], toasts = [], asked = [], nodes = new Map(), answers = { ask: false };
  const $ = key => { if (!nodes.has(key)) nodes.set(key, element()); return nodes.get(key); };
  const ctx = { console, Date, Promise, setTimeout, clearTimeout, setInterval, clearInterval, Set, Map, URLSearchParams, JSON,
    document: { addEventListener() {}, removeEventListener() {}, createElement: () => ({ click() {}, remove() {} }), body: { appendChild() {} } },
    STATE: { data: {} }, $, $$: () => [],
    esc: s => String(s ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;"),
    icon: () => "", fileSize: n => `${n} B`, fmtAt: v => `at ${v}`, fmtClock: () => "now",
    jsArg: s => JSON.stringify(String(s ?? "")), modal() {}, closeModal() {},
    toast: (message, kind) => toasts.push({ message, kind }),
    ask: async (message, options) => { asked.push({ message, options }); return answers.ask; },
    api: async (path, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      calls.push({ path, body });
      if (path === "/api/volumes") return [];
      if (path.startsWith("/api/files/entries")) return { path: "", entries: [
        { name: "photos", kind: "dir", size: 0, mode: "755", uid: 0, gid: 0, user: "root", group: "root", modified: 200, editable: false }] };
      if (path === "/api/files/transfer") return { ok: true, job: { id: "j1", status: "running", bytes: 0 } };
      if (path.startsWith("/api/files/transfer?")) return { id: "j1", status: "running", bytes: 1024 };
      if (path === "/api/files/close") return { ok: true, stopped: false, busy: true };
      return { ok: true };
    } };
  ctx.window = ctx; vm.createContext(ctx);
  ctx.jsq = s => ctx.esc(ctx.jsArg(s));
  for (const file of ["web/js/ui.js", "web/js/filemanager.js"]) vm.runInContext(fs.readFileSync(file, "utf8"), ctx);
  await ctx.fileManager("lab", "data-a");
  const FM = vm.runInContext("FM", ctx);
  FM.panes[1].pvc = "data-b";
  ctx.fmClick({}, 0, "photos");
  return { ctx, calls, toasts, asked, answers, FM };
}

async function copying(move) {
  const view = await open();
  view.answers.ask = move;            // a Move is confirmed first
  const running = view.ctx.fmTransfer(move);
  for (let i = 0; i < 50 && !view.calls.some(c => c.path === "/api/files/transfer"); i++) await new Promise(r => setTimeout(r, 1));
  await new Promise(r => setTimeout(r, 1));
  return { ...view, running };
}

const closes = calls => calls.filter(c => /\/close$/.test(c.path));

test("closing while a copy between volumes runs asks first, and closes nothing when the answer is no", async () => {
  const { ctx, calls, asked, FM } = await copying(false);
  await ctx.fmClose();
  assert.equal(asked.length, 1);
  assert.match(asked[0].message, /A copy is still running/);
  assert.equal(asked[0].options.ok, "Close anyway");
  assert.equal(closes(calls).length, 0);
  assert.equal(FM.open, true);
  FM.open = false;
});

test("a move says it is a move, and Close anyway leaves the helpers to the server", async () => {
  const { ctx, calls, asked, toasts, running } = await copying(true);
  assert.match(asked[0].message, /originals are removed only once the copy is complete/);
  await ctx.fmClose();
  assert.match(asked.at(-1).message, /A move is still running/);
  assert.equal(asked.at(-1).options.title, "Move running");
  assert.deepEqual(closes(calls).map(c => c.body.pvc).sort(), ["data-a", "data-b"]);
  assert.match(toasts.at(-1).message, /2 helpers stay until the running copy or restore ends/);
  await running;
});

test("once the copy has ended, Close does not ask", async () => {
  const { ctx, asked, FM } = await open();
  await ctx.fmClose();
  assert.equal(asked.length, 0);
  assert.equal(FM.open, false);
});
