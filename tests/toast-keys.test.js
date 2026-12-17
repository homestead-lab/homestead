"use strict";
/* An error toast stays while the person types or moves with Tab, so a keyboard
   user can read it and reach Dismiss; it goes at a click elsewhere, Escape or
   Enter (the next action), a newer error, or Dismiss. */
const test = require("node:test"), assert = require("node:assert/strict"), vm = require("node:vm");
const between = require("./helpers/between");

function world() {
  const listeners = {};
  const el = () => ({ children: [], dataset: {}, attrs: {}, handlers: {}, parent: null, textContent: "",
    setAttribute(k, v) { this.attrs[k] = v; }, addEventListener(t, f) { this.handlers[t] = f; },
    appendChild(c) { this.children.push(c); c.parent = this; },
    remove() { if (this.parent) this.parent.children = this.parent.children.filter(c => c !== this); this.parent = null; },
    contains(o) { for (let n = o; n; n = n.parent) if (n === this) return true; return false; } });
  const box = el();
  const document = { createElement: el,
    addEventListener: (t, f) => { (listeners[t] ||= []).push(f); },
    removeEventListener: (t, f) => { listeners[t] = (listeners[t] || []).filter(g => g !== f); } };
  const ctx = { document, $: () => box, liftToasts() {}, setTimeout };
  vm.createContext(ctx);
  vm.runInContext(between(require("./helpers/core-source")(), "function toast(", "/* Toasts and the job tray"), ctx);
  const field = el();
  const fire = (type, extra) => { for (const f of [...(listeners[type] || [])]) f({ type, target: field, ...extra }); };
  return { ctx, box, fire };
}

test("typing, Tab and Shift leave an error toast where it is", () => {
  const w = world();
  w.ctx.toast("Could not save: the name is taken", "bad");
  for (const key of ["Tab", "Shift", "a", "Backspace", "ArrowLeft", "Control"]) w.fire("keydown", { key });
  assert.equal(w.box.children.length, 1);
});

test("Escape, Enter or a click elsewhere takes an error toast away", () => {
  for (const [type, extra] of [["keydown", { key: "Escape" }], ["keydown", { key: "Enter" }], ["pointerdown", {}]]) {
    const w = world();
    w.ctx.toast("Could not save", "bad");
    w.fire(type, extra);
    assert.equal(w.box.children.length, 0, `${type} ${extra.key || ""}`);
  }
});
