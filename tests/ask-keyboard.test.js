"use strict";
/* The confirmation's keyboard (ask(), askText()): Enter does what the focused
   button says, Tab stays inside, and a typed confirmation answers only once the
   name matches. A small stand-in for the browser: the layer's markup is read
   for its buttons and fields; the browser groups check the real thing. */
const test = require("node:test"), assert = require("node:assert/strict"), vm = require("node:vm");
const between = require("./helpers/between");

function world() {
  const listeners = {}, body = { children: [], appendChild(el) { this.children.push(el); el.parent = body; } };
  const document = { body, activeElement: null, listeners,
    addEventListener: (t, f) => { (listeners[t] ||= []).push(f); },
    removeEventListener: (t, f) => { listeners[t] = (listeners[t] || []).filter(g => g !== f); } };
  const node = (tag, props = {}) => ({ tag, attrs: {}, dataset: {}, disabled: false, value: "", placeholder: "", parent: null, kids: [],
    ...props,
    setAttribute(k, v) { this.attrs[k] = String(v); if (k.startsWith("data-")) this.dataset[k.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase())] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    focus() { document.activeElement = this; },
    matches(sel) {
      return sel.split(",").some(one => {
        one = one.trim();
        if (one === "button") return this.tag === "button";
        if (one === "input") return this.tag === "input";
        if (one === "[data-a]") return this.dataset.a !== undefined;
        if (one === ".askdlg") return (this.className || "").split(" ").includes("askdlg");
        return false;
      });
    },
    closest(sel) { for (let n = this; n && n.matches; n = n.parent) if (n.matches(sel)) return n; return null; },
    contains(other) { for (let n = other; n; n = n.parent) if (n === this) return true; return false; } });
  const layer = node("div", {
    className: "", handlers: {},
    addEventListener(t, f) { this.handlers[t] = f; },
    remove() { body.children = body.children.filter(c => c !== this); },
    querySelector(sel) {
      if (sel === ".askmsg") return this.msg;
      if (sel === ".askin") return this.field || null;
      if (sel === "input[data-typed-expect]") return this.typed || null;
      const a = sel.match(/^\[data-a="(\w+)"\]$/);
      return a ? this.kids.find(k => k.dataset.a === a[1]) || null : null;
    },
    querySelectorAll() { return this.kids.filter(k => !k.disabled); },
  });
  Object.defineProperty(layer, "innerHTML", { get() { return this.html; }, set(html) {
    this.html = html; this.kids = []; this.msg = node("div"); this.msg.parent = this;
    const add = el => { el.parent = this; this.kids.push(el); return el; };
    if (html.includes("askin")) this.field = add(node("input"));
    const typed = html.match(/data-typed-expect="([^"]*)"[^>]*data-typed-button="([^"]*)"/);
    if (typed) { this.typed = add(node("input")); this.typed.setAttribute("data-typed-expect", typed[1]); this.typed.setAttribute("data-typed-button", typed[2]); }
    const no = add(node("button")); no.setAttribute("data-a", "no");
    const yes = add(node("button")); yes.setAttribute("data-a", "yes");
    const id = html.match(/id="([^"]+)" class="btn[^"]*" data-a="yes"|data-a="yes"[^>]*id="([^"]+)"/);
    if (id) yes.id = id[1] || id[2];
    if (/data-a="yes"[^>]*disabled|disabled[^>]*data-a="yes"/.test(html)) yes.disabled = true;
  } });
  document.createElement = () => layer;
  document.getElementById = id => layer.kids.find(k => k.id === id) || null;
  const ctx = { document, window: {}, esc: s => String(s), $: sel => document.getElementById(sel.replace(/^#/, "")) };
  vm.createContext(ctx); require("./helpers/load-ui")(ctx);
  const source = require("./helpers/core-source")();
  vm.runInContext(between(source, "function askDialog(", "/* The X and Escape"), ctx);
  const key = (k, target, extra = {}) => {
    const event = { key: k, target, shiftKey: false, prevented: false, stopped: false, ...extra,
      preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; } };
    for (const f of [...(listeners.keydown || [])]) f(event);
    return event;
  };
  return { ctx, layer, document, key, open: () => body.children.length > 0 };
}
const settled = async promise => Promise.race([promise, new Promise(r => setTimeout(() => r("pending"), 20))]);

test("Enter on a focused Cancel does not run the action: the button does what it says", async () => {
  const w = world();
  const pending = w.ctx.window.ask("Erase the disk?", { title: "Erase disk", ok: "Erase disk", danger: true });
  const cancel = w.layer.querySelector('[data-a="no"]');
  const event = w.key("Enter", cancel);
  assert.equal(event.prevented, false, "the browser is left to press the focused button");
  assert.equal(await settled(pending), "pending", "Enter on Cancel does not answer yes");
  w.layer.handlers.click({ target: cancel });   // the button's own activation
  assert.equal(await pending, false);
});

test("Enter on the focused main button answers yes once, through the button", async () => {
  const w = world();
  const pending = w.ctx.window.ask("Remove it?", { ok: "Remove" });
  const yes = w.layer.querySelector('[data-a="yes"]');
  assert.equal(w.document.activeElement, yes, "focus opens on the main button");
  assert.equal(w.key("Enter", yes).prevented, false);
  w.layer.handlers.click({ target: yes });
  assert.equal(await pending, true);
});

test("Enter in the text field answers with the text", async () => {
  const w = world();
  const pending = w.ctx.window.askText("Label", "old");
  w.layer.field.value = "new";
  const event = w.key("Enter", w.layer.field);
  assert.equal(event.prevented, true);
  assert.equal(await pending, "new");
});

test("Tab and Shift+Tab stay inside the confirmation", async () => {
  const w = world();
  w.ctx.window.ask("Remove it?", { ok: "Remove" });
  const [no, yes] = w.layer.kids;
  let event = w.key("Tab", yes);
  assert.equal(event.prevented, true, "Tab from the last button wraps");
  assert.equal(w.document.activeElement, no);
  event = w.key("Tab", no, { shiftKey: true });
  assert.equal(event.prevented, true, "Shift+Tab from the first button wraps");
  assert.equal(w.document.activeElement, yes);
  w.document.activeElement = { tag: "a", parent: null };
  event = w.key("Tab", w.document.activeElement);
  assert.equal(event.prevented, true, "focus outside is brought back in");
  assert.equal(w.document.activeElement, no);
});

test("a typed confirmation answers only once the name is typed", async () => {
  const w = world();
  const pending = w.ctx.window.ask("Remove the old copy pv-old? Its data is deleted.", { title: "Remove old copy", ok: "Remove old copy", danger: true, typed: "pv-old" });
  assert.match(w.layer.html, /Type <b class="mono">pv-old<\/b> to confirm/);
  const yes = w.layer.querySelector('[data-a="yes"]');
  assert.equal(yes.disabled, true, "the main button starts off");
  assert.equal(w.document.activeElement, w.layer.typed, "focus opens in the name field");
  w.layer.typed.value = "pv-ol";
  w.key("Enter", w.layer.typed);
  assert.equal(await settled(pending), "pending", "Enter with the wrong name does nothing");
  w.layer.handlers.click({ target: yes });
  assert.equal(await settled(pending), "pending", "a click that reached a disabled button does nothing");
  w.layer.typed.value = "pv-old";
  w.key("Enter", w.layer.typed);
  assert.equal(await pending, true, "a boolean, not the text");
});

/* CONTRIBUTING: deleting data asks for the name to be typed. These three were
   one click (deep sweep 13-2); deleting a backup has its own review. */
test("Remove old copy, deleting an import's volumes and Erase on Add disk ask for the name", () => {
  const fs = require("node:fs"), path = require("node:path");
  const read = name => fs.readFileSync(path.join(__dirname, "..", "web", "js", name), "utf8");
  assert.match(between(read("views-storage-reclass.js"), "window.reclassRemoveOld", "  try {"), /typed: pv\b/);
  assert.match(between(read("views-lifecycle-import.js"), "window.importRemoveNow", "  if (button)"), /typed: volumes\.length === 1 \? volumes\[0\] : name/);
  assert.match(between(read("views-storage-disks.js"), "window.diskAddGo", "} else body.path"), /typed: device \|\| blockdevice/);
  assert.match(read("views-storage-disks.js"), /diskAddGo\(\$\{jsq\(node\)\},\$\{jsq\(blockdevice\)\},\$\{jsq\(path\)\}\)/, "the dialog passes the device it shows");
});

test("Enter that picks an input-method candidate in the text field does not answer", async () => {
  const w = world();
  const pending = w.ctx.window.askText("Label", "old");
  w.layer.field.value = "ねこ";
  assert.equal(w.key("Enter", w.layer.field, { isComposing: true }).prevented, false);
  assert.equal(w.key("Enter", w.layer.field, { keyCode: 229 }).prevented, false);
  assert.equal(await settled(pending), "pending");
  w.key("Enter", w.layer.field);
  assert.equal(await pending, "ねこ");
});
