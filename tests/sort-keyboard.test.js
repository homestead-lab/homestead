"use strict";
/* A sortable heading works from the keyboard at every width (deep sweep
   13-5): it takes focus, and Enter or Space sorts by it as a click does.
   The Sort by menu is shown only on phones. */
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");

function world() {
  const listeners = {};
  const heading = (text, index) => {
    const th = { textContent: text, dataset: {}, attrs: {}, classes: new Set(),
      classList: { add: c => th.classes.add(c), contains: c => th.classes.has(c) },
      hasAttribute: k => k in th.attrs, setAttribute(k, v) { th.attrs[k] = String(v); }, getAttribute: k => th.attrs[k] ?? null,
      closest: sel => sel === "table" ? table : sel === "table[data-sort] th.sortable" && th.classes.has("sortable") ? th : null,
      click() { for (const f of listeners.click || []) f({ target: th }); } };
    return th;
  };
  const heads = [heading("Name", 0), heading("Size", 1)];
  const table = { dataset: { sort: "volumes" }, tBodies: [], classList: { contains: () => false } };
  const ctx = { localStorage: { getItem: () => null }, CSS: { escape: String },
    document: { addEventListener: (t, f) => { (listeners[t] ||= []).push(f); } },
    window: { addEventListener() {} }, performance: { now: () => 0 },
    $$: (sel, root) => sel === "thead th" ? heads : [] };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync("web/js/core-tooltips-sort.js", "utf8"), ctx);
  const saved = [];
  ctx.saveSort = (name, state) => saved.push([name, { ...state }]);
  ctx.firstDataRow = () => null;
  const key = (key, target) => {
    const event = { key, target, prevented: false, preventDefault() { this.prevented = true; } };
    for (const f of listeners.keydown || []) f(event);
    return event;
  };
  return { ctx, heads, table, saved, key };
}

test("a sortable heading takes focus", () => {
  const w = world();
  w.ctx.sortRows(w.table);
  assert.deepEqual(w.heads.map(th => th.getAttribute("tabindex")), ["0", "0"]);
});

test("Enter or Space on a sortable heading sorts by it", () => {
  const w = world();
  w.ctx.sortRows(w.table);
  const enter = w.key("Enter", w.heads[1]);
  assert.equal(enter.prevented, true);
  assert.deepEqual(w.saved, [["volumes", { col: 1, dir: 1 }]]);
  const space = w.key(" ", w.heads[0]);
  assert.equal(space.prevented, true, "Space does not scroll the page");
  assert.deepEqual(w.saved[1], ["volumes", { col: 0, dir: 1 }]);
  w.key("a", w.heads[0]);
  assert.equal(w.saved.length, 2, "other keys do nothing");
});
