"use strict";
// A dialog that redraws its body keeps keyboard focus inside it and says what
// changed (W2 item 14). Many dialogs rewrite their body directly - a Try again,
// a Check again, a read that arrives - and the rewrite removes the focused
// button, so focus fell to the page and a screen reader heard nothing.
// The shared dialog code (core-modal.js) runs here against a small stand-in
// for the page; scripts/check_dialog_focus.mjs checks the same in a browser.
const test = require("node:test"), assert = require("node:assert/strict");
const vm = require("node:vm");
const source = require("./helpers/core-source").text("core-modal.js");

/* Just enough of a page: a tree, focus that falls to <body> when the focused
   node leaves the document (as a browser does), simple selectors. */
function page() {
  const doc = { activeElement: null, listeners: {} };
  const simple = (node, sel) => {
    const m = /^([a-z0-9]*)((?:\.[\w-]+)*)((?:\[[\w-]+(?:="[^"]*")?\])*)$/i.exec(sel.replace(/:not\([^)]*\)/g, "").trim());
    if (!m) return false;
    if (m[1] && node.tagName !== m[1].toUpperCase()) return false;
    if (m[2].split(".").filter(Boolean).some(c => !node.classes.has(c))) return false;
    return [...m[3].matchAll(/\[([\w-]+)(?:="([^"]*)")?\]/g)]
      .every(([, name, value]) => node.attrs.has(name) && (value === undefined || node.attrs.get(name) === value));
  };
  const matches = (node, sel) => sel.split(",").some(part => {
    const steps = part.trim().split(/\s+/);
    if (!simple(node, steps.at(-1))) return false;
    let i = steps.length - 2;
    for (let up = node.parent; up && i >= 0; up = up.parent) if (simple(up, steps[i])) i--;
    return i < 0;
  });
  class El {
    constructor(tag, { id = "", cls = "", attrs = {}, text = "" } = {}, kids = []) {
      this.tagName = tag.toUpperCase(); this.id = id; this.own = text; this.kids = []; this.parent = null;
      this.classes = new Set(cls.split(/\s+/).filter(Boolean)); this.attrs = new Map(Object.entries(attrs));
      this.listeners = {}; this.dataset = {}; this.style = { setProperty() {} }; this.disabled = false; this.scrollTop = 0;
      const set = this.classes;
      this.classList = { add: c => set.add(c), remove: c => set.delete(c), contains: c => set.has(c),
        toggle: (c, on) => (on ?? !set.has(c)) ? set.add(c) : set.delete(c) };
      for (const kid of kids) this.appendChild(kid);
    }
    get className() { return [...this.classes].join(" "); }
    set className(v) { this.classes = new Set(String(v).split(/\s+/).filter(Boolean)); }
    get isConnected() { let n = this; while (n.parent) n = n.parent; return n === doc.body; }
    get textContent() { return this.own + this.kids.map(k => k.textContent).join(""); }
    set textContent(v) { this.drop(); this.own = String(v); }
    // Markup becomes its words: bodies are built with el(), titles only need their text.
    set innerHTML(html) { this.drop(); this.own = String(html).replace(/<[^>]*>/g, ""); }
    get firstChild() { return this.kids[0] || null; }
    get childElementCount() { return this.kids.length; }
    drop() { for (const kid of [...this.kids]) this.removeChild(kid); }
    appendChild(kid) { kid.parent?.removeChild(kid); this.kids.push(kid); kid.parent = this; return kid; }
    removeChild(kid) {
      this.kids = this.kids.filter(k => k !== kid); kid.parent = null;
      if (doc.activeElement && kid.contains(doc.activeElement)) doc.activeElement = doc.body;
      return kid;
    }
    replaceChildren(...nodes) { this.drop(); this.own = ""; for (const n of nodes) this.appendChild(n); }
    contains(other) { for (let n = other; n; n = n.parent) if (n === this) return true; return false; }
    setAttribute(name, value) { if (name === "id") this.id = String(value); else this.attrs.set(name, String(value)); }
    getAttribute(name) { return this.attrs.has(name) ? this.attrs.get(name) : null; }
    hasAttribute(name) { return this.attrs.has(name); }
    matches(sel) { return matches(this, sel); }
    closest(sel) { for (let n = this; n && n !== doc.body.parent; n = n.parent) if (n.tagName && matches(n, sel)) return n; return null; }
    querySelectorAll(sel) {
      const out = [], walk = n => { for (const k of n.kids) { if (matches(k, sel)) out.push(k); walk(k); } };
      walk(this); return out;
    }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    getClientRects() { return this.closest("[hidden], .hidden") ? [] : [{}]; }
    get offsetParent() { return this.getClientRects().length ? this.parent : null; }
    focus() { doc.activeElement = this; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  }
  const el = (tag, options, ...kids) => new El(tag, options, kids);
  const title = el("b", { id: "mtitle", attrs: { tabindex: "-1" } }), body = el("div", { id: "mbody" });
  const box = el("div", { cls: "modalbox", attrs: { role: "dialog", "aria-modal": "true" } }, el("div", { cls: "modalhead" }, title), body);
  const modal = el("div", { id: "modal", cls: "modal hidden" }, box);
  const opener = el("button", { id: "opener", text: "Open" });
  doc.body = el("body", {}, opener, modal);
  doc.body.parent = null;
  doc.activeElement = doc.body;
  doc.createElement = tag => el(tag);
  doc.createDocumentFragment = () => el("fragment");
  doc.documentElement = el("html");
  doc.addEventListener = (type, fn) => { (doc.listeners[type] ||= []).push(fn); };
  doc.querySelector = sel => doc.body.querySelector(sel);
  doc.querySelectorAll = sel => doc.body.querySelectorAll(sel);

  const watchers = [], frames = [];
  class MutationObserver { constructor(fn) { this.fn = fn; watchers.push(this); } observe(target) { this.target = target; } }
  const c = {
    document: doc, MutationObserver, requestAnimationFrame: fn => frames.push(fn),
    location: { pathname: "/", search: "" }, history: { state: null, replaceState() {} },
    STATE: {}, esc: s => String(s), enhanceActions() {}, addEventListener() {},
  };
  c.window = c;
  const ids = root => { const out = [], w = n => { for (const k of n.kids) { if (k.id) out.push(k); w(k); } }; w(root); return out; };
  c.$ = sel => sel.startsWith("#") ? ids(doc.body).find(n => n.id === sel.slice(1)) || null : doc.body.querySelector(sel);
  vm.createContext(c);
  vm.runInContext(source, c);
  // A browser runs the dialog's watchers after each change; here the test says when.
  c.settle = () => {
    c.mutate();
    while (frames.length) frames.shift()();
  };
  c.mutate = () => { for (const w of watchers) if (w.target === body) w.fn([]); };
  // What a person's keyboard does: focus lands on the node, and the page hears focusin.
  c.press = node => { node.focus(); for (let n = node; n; n = n.parent) for (const fn of n.listeners.focusin || []) fn({ type: "focusin", target: node, isTrusted: true }); };
  c.status = () => doc.body.querySelector('[role="status"][aria-live="polite"]');
  return { c, el, doc, body, title, opener };
}

test("a Try again that redraws the dialog leaves focus on the redrawn Try again, not the page", () => {
  const { c, el, doc, body } = page();
  c.modal("Hardware · host-a", "");
  const failed = () => [el("div", { cls: "ui-callout bad", attrs: { role: "alert" }, text: "This could not be loaded" }),
    el("div", { cls: "ui-actions" }, el("button", { text: "Close" }), el("button", { cls: "btn pri", text: "Try again",
      attrs: { "data-dialog-retry": "", onclick: "retry()" } }))];
  body.replaceChildren(...failed());
  c.settle();
  const retry = body.querySelectorAll("button").find(b => b.textContent === "Try again");
  c.press(retry);
  body.replaceChildren(...failed());           // the retry failed again: the same view, drawn new
  assert.equal(doc.activeElement, doc.body, "the stand-in drops focus as a browser does");
  c.settle();
  assert.equal(doc.activeElement.textContent, "Try again", "focus is on the new Try again");
  assert.ok(body.contains(doc.activeElement), "and it is inside the dialog");
});

test("a control with an id is found again by its id, even when its words changed", () => {
  const { c, el, doc, body } = page();
  c.modal("Ports · host-a", "");
  body.replaceChildren(el("button", { id: "portsCheck", text: "Check again" }));
  c.settle();
  c.press(body.querySelector("button"));
  body.replaceChildren(el("p", { text: "Open ports" }), el("button", { id: "portsCheck", text: "Check now" }));
  c.settle();
  assert.equal(doc.activeElement.id, "portsCheck");
});

test("a removed row never transfers focus to another action with matching words or a reused id", () => {
  const { c, el, doc, body, title } = page();
  c.modal("Subnets", "");
  for (const id of ["", "row-1"]) {
    const remove = target => el("button", { id, text: "Remove", attrs: { onclick: "remove(" + target + ")" } });
    const lost = remove("b");
    body.replaceChildren(remove("a"), lost);
    c.press(lost);
    body.replaceChildren(remove("a"));
    c.settle();
    assert.equal(doc.activeElement, title);
  }
});

test("when the focused control is gone for good, focus goes to the dialog's title", () => {
  const { c, el, doc, body, title } = page();
  c.modal("Ports · host-a", "");
  body.replaceChildren(el("button", { text: "Check again" }));
  c.settle();
  c.press(body.querySelector("button"));
  body.replaceChildren(el("h3", { text: "Open ports" }), el("p", { text: "22, 443" }));
  c.settle();
  assert.equal(doc.activeElement, title);
});

test("focus a person moved elsewhere, or a closed dialog, is left alone", () => {
  const { c, el, doc, body, opener } = page();
  c.modal("Ports · host-a", "");
  body.replaceChildren(el("button", { text: "Check again" }));
  c.settle();
  c.press(body.querySelector("button"));
  opener.focus();                              // the person went somewhere else first
  body.replaceChildren(el("h3", { text: "Open ports" }));
  c.settle();
  assert.equal(doc.activeElement, opener);

  body.replaceChildren(el("button", { text: "Check again" }));
  c.settle();
  c.press(body.querySelector("button"));
  c.closeModal();
  body.replaceChildren(el("p", { text: "late read" }));
  doc.activeElement = doc.body;
  c.settle();
  assert.equal(doc.activeElement, doc.body, "a closed dialog takes nothing");
});

test("an answer arriving before the opening frame is still announced", () => {
  const { c, el, body } = page();
  c.modal("Ports", "");
  body.replaceChildren(el("p", {text:"Loading"}));
  c.mutate();
  body.replaceChildren(el("h3", {text:"Open ports"}));
  c.settle();
  assert.equal(c.status().textContent, "Open ports");
});

test("a new heading or notice in the same dialog is read out through a polite status line", () => {
  const { c, el, body } = page();
  const status = c.status();
  assert.ok(status, "the dialog has a polite status line");
  assert.ok(status.closest(".modalbox"), "inside the dialog, where a screen reader in a modal still hears it");
  assert.equal(status.closest("#mbody"), null, "outside the body, so redraws never wipe it");

  c.modal("Ports · host-a", "");
  body.replaceChildren(el("p", { text: "Reading the host's open ports…" }));
  c.settle();
  assert.equal(status.textContent, "", "opening says nothing extra: focus on the dialog reads its title");

  body.replaceChildren(el("h3", { text: "Open ports" }), el("p", { text: "22, 443" }));
  c.settle();
  assert.equal(status.textContent, "Open ports");

  body.replaceChildren(el("div", { cls: "ui-callout info", attrs: { role: "note" }, text: "No ports are open." }), el("h3", { text: "Open ports" }));
  c.settle();
  assert.equal(status.textContent, "No ports are open.", "a notice comes before a heading");
});

test("nothing is repeated, and a notice that speaks for itself is not said twice", () => {
  const { c, el, body } = page();
  const status = c.status();
  c.modal("Ports · host-a", "");
  body.replaceChildren(el("p", { text: "Reading…" }));
  c.settle();
  body.replaceChildren(el("h3", { text: "Open ports" }));
  c.settle();
  status.textContent = "";                     // the screen reader has said it
  body.replaceChildren(el("h3", { text: "Open ports" }), el("p", { text: "22, 443, 8080" }));
  c.settle();
  assert.equal(status.textContent, "", "a poll that redraws the same heading says nothing");
  body.replaceChildren(el("h3", { text: "Ready" }));
  c.settle();
  assert.equal(status.textContent, "Ready");

  body.replaceChildren(el("div", { cls: "ui-callout bad", attrs: { role: "alert" }, text: "This could not be loaded" }));
  c.settle();
  assert.equal(status.textContent, "", "an alert is announced by the browser already");
});

test("another dialog, or the same one opened again, starts quiet", () => {
  const { c, el, body } = page();
  const status = c.status();
  c.modal("Ports · host-a", "");
  body.replaceChildren(el("h3", { text: "Open ports" }));
  c.settle();
  body.replaceChildren(el("h3", { text: "Port check passed" }));
  c.settle();
  assert.equal(status.textContent, "Port check passed");
  c.childModal("Port 22 · host-a", "");
  body.replaceChildren(el("h3", { text: "Who listens" }));
  c.settle();
  assert.equal(status.textContent, "", "a new dialog's title is read when it takes focus");
  c.closeModal();
  c.modal("Ports · host-a", "");
  body.replaceChildren(el("h3", { text: "Open ports" }));
  c.settle();
  assert.equal(status.textContent, "", "reopening is a new dialog");
});

test("a notice's title and its text are read as two sentences", () => {
  const { c, el, body } = page();
  const status = c.status();
  c.modal("OS updates", "");
  body.replaceChildren(el("p", { text: "Reading…" }));
  c.settle();
  body.replaceChildren(el("div", { cls: "ui-callout ok", attrs: { role: "note" } },
    el("b", { text: "Last run succeeded · just now" }), el("div", { cls: "ui-callout-body", text: "3 hosts done; 0 restarted" })));
  c.settle();
  assert.equal(status.textContent, "Last run succeeded · just now. 3 hosts done; 0 restarted");
});

test("a text field redrawn while a person types keeps the caret where it was, or at the end when its text changed", () => {
  const { c, el, doc, body } = page();
  const field = value => {
    const input = el("input", { id: "name" });
    Object.assign(input, { value, selectionStart: value.length, selectionEnd: value.length,
      setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; } });
    return input;
  };
  c.modal("Rename · media", "");
  body.replaceChildren(field("hello"));
  c.settle();
  const typing = body.querySelector("input");
  c.press(typing);
  typing.setSelectionRange(2, 4);
  body.replaceChildren(field("hello"));
  c.settle();
  assert.equal(doc.activeElement.id, "name");
  assert.deepEqual([doc.activeElement.selectionStart, doc.activeElement.selectionEnd], [2, 4], "the same text: the same caret");

  doc.activeElement.setSelectionRange(0, 0);
  c.press(doc.activeElement);
  body.replaceChildren(field("hello world"));
  doc.activeElement = doc.body;
  body.querySelector("input").setSelectionRange(0, 0);
  c.settle();
  assert.deepEqual([doc.activeElement.selectionStart, doc.activeElement.selectionEnd], [11, 11], "new text: the caret at its end");
});
