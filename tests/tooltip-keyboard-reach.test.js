"use strict";
/* Every tooltip is reachable from the keyboard (deep sweep 13-7): an element with a data-tip or a
   title that cannot take focus gets a tab stop and a label from the shared tooltip code, so the
   existing ones and new ones alike reach a keyboard or screen-reader user. Run on a small DOM
   (tests/helpers/mini-dom.js) with a stand-in MutationObserver. The stand-in cannot say whether the code's
   own writes would queue records in a browser, so it counts the writes instead; scripts/check_tooltip_reach.mjs
   (group pages-live) watches a real page for them. */
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");
const { el, text, mount, Element_, DOC } = require("./helpers/mini-dom.js");

// The helper has no textContent; the label reads it.
if (!Object.getOwnPropertyDescriptor(Element_.prototype, "textContent")) {
  Object.defineProperty(Element_.prototype, "textContent", { get() {
    return this.childNodes.map(k => k.nodeType === 3 ? k.nodeValue : k.textContent).join("");
  } });
}

function world(body) {
  const listeners = {}, observers = [], frames = [];
  const ctx = { console, performance, setTimeout, clearTimeout, Element: Element_,
    document: { body, addEventListener: (t, f) => { (listeners[t] ||= []).push(f); } },
    window: { addEventListener() {} }, $: () => null, $$: () => [], CSS: { escape: String }, localStorage: { getItem: () => null },
    MutationObserver: class { constructor(fn) { this.fn = fn; observers.push(this); } observe(node, options) { this.options = options; } },
    requestAnimationFrame: fn => frames.push(fn) };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync("web/js/core-tooltips-sort.js", "utf8"), ctx);
  const shown = [];
  ctx.showTooltip = owner => shown.push(owner);
  // mini-dom's closest() takes one simple selector; the real one takes the pair "[data-tip],[title]".
  ctx.tooltipTarget = node => node.closest("[data-tip]") || node.closest("[title]");
  const focus = target => (listeners.focusin || []).forEach(f => f({ target }));
  // What a browser does after a paint: tell the observer what changed, then run the frame.
  const changed = records => { observers.forEach(o => o.fn(records)); frames.splice(0).forEach(f => f()); };
  return { ctx, shown, focus, changed, observers };
}
const added = node => ({ type: "childList", addedNodes: [node], target: node.parentNode });
// Every write the code makes: in a browser each one queues a mutation record, even to the same value.
function countWrites() {
  const writes = [], { setAttribute, removeAttribute } = Element_.prototype;
  Element_.prototype.setAttribute = function (n, v) { writes.push(["set", n]); return setAttribute.call(this, n, v); };
  Element_.prototype.removeAttribute = function (n) { writes.push(["remove", n]); return removeAttribute.call(this, n); };
  return { writes, stop() { Element_.prototype.setAttribute = setAttribute; Element_.prototype.removeAttribute = removeAttribute; } };
}

test("a name and a time get a tab stop and nothing else; a day of uptime gets the tip as its label", () => {
  const name = el("span", { "data-tip": "paperless-ngx-webserver-1" }, "paperless-ngx-we…");
  const when = el("time", { title: "2026-12-14 09:12:03" }, "3 h ago");
  const bar = el("i", { "data-tip": "13 Dec: 100 %" });
  const body = mount(el("body", {}, el("div", {}, name, when, bar)));
  world(body).ctx.reachTooltips(body);
  for (const node of [name, when, bar]) assert.equal(node.getAttribute("tabindex"), "0");
  for (const node of [name, when]) {
    assert.equal(node.hasAttribute("aria-label"), false, "the words are read, then the tip as the description: not twice");
    assert.equal(node.hasAttribute("role"), false);
  }
  assert.equal(bar.getAttribute("aria-label"), "13 Dec: 100 %");
  assert.equal(bar.getAttribute("role"), "img");
});

test("focus on such an element shows its tooltip", () => {
  const name = el("span", { "data-tip": "full name" }, "full…");
  const body = mount(el("body", {}, name));
  const w = world(body);
  w.ctx.reachTooltips(body);
  w.focus(name);
  assert.deepEqual(w.shown, [name]);
});

test("something that is a control, sits in one, or holds one gets no second tab stop", () => {
  const inner = el("span", { "data-tip": "inside a button" }, "x");
  const button = el("button", { "data-tip": "Restart" }, inner);
  const link = el("a", { href: "#x", title: "Open" }, "open");
  const roleButton = el("span", { role: "button", title: "Act" }, "act");
  const clicker = el("span", { onclick: "go()", "data-tip": "Go" }, "go");
  const heading = el("th", { tabindex: "0", title: "Sort by name" }, el("span", { title: "inside a heading" }, "Name"));
  const holder = el("div", { "data-tip": "a row" }, el("button", {}, "Go"));
  const insideLink = el("span", { title: "inside a link" }, "y");
  const wrapper = el("a", { href: "#y" }, insideLink);
  const body = mount(el("body", {}, button, link, roleButton, clicker, heading, holder, wrapper));
  world(body).ctx.reachTooltips(body);
  for (const node of [inner, insideLink, button, link, roleButton, holder, heading.childNodes[0]]) assert.equal(node.hasAttribute("tabindex"), false);
  assert.equal(clicker.hasAttribute("tabindex"), false, "an onclick is a control");
  assert.equal(heading.getAttribute("tabindex"), "0");
  assert.equal(heading.hasAttribute("aria-label"), false, "an existing stop keeps its own label");
});

test("one stop per row: a strip gets it, not each of its days, whichever is reached first", () => {
  const days = [1, 2, 3].map(n => el("i", { "data-tip": `Day ${n}: up` }));
  const strip = el("div", { "data-tip": "Ready 99.9 % of the last 30 days" }, ...days);
  const body = mount(el("body", {}, strip));
  const w = world(body);
  w.ctx.reachTooltips(body);
  assert.equal(strip.getAttribute("tabindex"), "0");
  assert.equal(strip.getAttribute("aria-label"), "Ready 99.9 % of the last 30 days");
  for (const day of days) assert.equal(day.hasAttribute("tabindex"), false);
  // Days reached first (a later paint adds the strip's tip): the strip then takes over.
  const later = el("div", {}, ...[1, 2].map(n => el("i", { "data-tip": `Day ${n}` })));
  body.appendChild(later);
  w.ctx.reachTooltips(later);
  assert.deepEqual(later.childNodes.map(d => d.getAttribute("tabindex")), ["0", "0"]);
  later.setAttribute("data-tip", "The strip");
  w.ctx.reachTooltips(body);
  assert.equal(later.getAttribute("tabindex"), "0");
  assert.deepEqual(later.childNodes.map(d => d.hasAttribute("tabindex") || d.hasAttribute("role") || d.hasAttribute("aria-label")), [false, false]);
  // And when the strip loses its tip, the days are reachable again.
  later.removeAttribute("data-tip");
  w.ctx.reachTooltips(body);
  assert.equal(later.hasAttribute("tabindex"), false);
  assert.deepEqual(later.childNodes.map(d => d.getAttribute("tabindex")), ["0", "0"]);
});

test("an element that already has a label keeps it", () => {
  const named = el("i", { "data-tip": "tip", "aria-label": "Disk usage" });
  const body = mount(el("body", {}, named));
  world(body).ctx.reachTooltips(body);
  assert.equal(named.getAttribute("tabindex"), "0");
  assert.equal(named.getAttribute("aria-label"), "Disk usage");
});

test("a second run writes nothing: a write of the same value would queue a record in a browser", () => {
  const body = mount(el("body", {}, el("span", { "data-tip": "one" }, "o…"), el("i", { "data-tip": "bar" }),
    el("div", { title: "strip" }, el("i", { title: "day" }))));
  const w = world(body);
  w.ctx.reachTooltips(body);
  const spy = countWrites();
  try { w.ctx.reachTooltips(body); w.ctx.reachTooltips(body); } finally { spy.stop(); }
  assert.deepEqual(spy.writes, []);
});

test("a changed tip changes a wordless label; words arriving take the label and role away", () => {
  const bar = el("i", { "data-tip": "one" });
  const body = mount(el("body", {}, bar));
  const w = world(body);
  w.ctx.reachTooltips(body);
  bar.setAttribute("data-tip", "two");
  w.ctx.reachTooltips(body);
  assert.equal(bar.getAttribute("aria-label"), "two");
  bar.appendChild(text("12"));
  w.ctx.reachTooltips(body);
  assert.equal(bar.hasAttribute("aria-label"), false);
  assert.equal(bar.hasAttribute("role"), false);
  assert.equal(bar.getAttribute("tabindex"), "0");
});

test("what a paint or a dialog adds is reached on the next frame, and a stripped stop is put back", () => {
  const body = mount(el("body", {}, el("div", { id: "page" })));
  const w = world(body);
  const late = el("span", { title: "Added by a paint" }, "late");
  body.childNodes[0].appendChild(late);
  assert.equal(late.hasAttribute("tabindex"), false, "nothing happens before the observer reports");
  w.changed([added(late)]);
  assert.equal(late.getAttribute("tabindex"), "0");
  late.removeAttribute("tabindex");
  w.changed([{ type: "attributes", target: late, attributeName: "tabindex" }]);
  assert.equal(late.getAttribute("tabindex"), "0");
});

test("the observer watches the tip and the marks that a morph can strip", () => {
  const w = world(mount(el("body", {})));
  const options = w.observers[0].options;
  assert.equal(options.subtree, true);
  assert.equal(options.childList, true);
  assert.deepEqual([...options.attributeFilter].sort(), ["aria-hidden", "aria-label", "data-tip", "hidden", "tabindex", "title"]);
});

test("a morph that adds words, or hides an element, is noticed by the observer", () => {
  const bar = el("i", { "data-tip": "tip" });
  const shown = el("span", { "data-tip": "shown" }, "s");
  const body = mount(el("body", {}, bar, shown));
  const w = world(body);
  w.ctx.reachTooltips(body);
  assert.equal(bar.getAttribute("role"), "img");
  const words = text("12");
  bar.appendChild(words);
  w.changed([{ type: "childList", addedNodes: [words], target: bar }]);
  assert.equal(bar.hasAttribute("role"), false, "words arrived: the image role and the label go");
  assert.equal(bar.hasAttribute("aria-label"), false);
  shown.setAttribute("aria-hidden", "true");
  w.changed([{ type: "attributes", target: shown, attributeName: "aria-hidden" }]);
  assert.equal(shown.hasAttribute("tabindex"), false, "hidden from readers: no stop");
});

test("the page's own tabindex is respected, and marks the page dropped are not kept", () => {
  const rolled = el("span", { "data-tip": "tip", tabindex: "-1" }, "x");
  const body = mount(el("body", {}, rolled));
  const w = world(body);
  w.ctx.reachTooltips(body);
  assert.equal(rolled.getAttribute("tabindex"), "-1", "never rewritten to 0");
  // It was reached while it had none; the page then set -1.
  const later = el("span", { "data-tip": "tip" }, "y");
  body.appendChild(later);
  w.ctx.reachTooltips(body);
  later.setAttribute("tabindex", "-1");
  w.ctx.reachTooltips(body);
  assert.equal(later.getAttribute("tabindex"), "-1");
  assert.equal(later.hasAttribute("data-tip-reach"), false, "no longer ours");
  const { syncAttrs } = paintWorld();
  const app = el("i", { "data-tip": "t", "data-tip-reach": "t", tabindex: "0", role: "img", "aria-label": "App" });
  syncAttrs(app, el("i", { "data-tip": "t" }));
  assert.equal(app.hasAttribute("aria-label"), false, "a label that is not the one reach wrote goes with the markup");
  assert.equal(app.getAttribute("role"), "img");
  assert.equal(app.getAttribute("tabindex"), "0");
});

test("a hidden element, one under a hidden parent, an empty tip and the tooltip itself are left alone", () => {
  const hidden = el("span", { "data-tip": "x", "aria-hidden": "true" }, "h");
  const under = el("span", { "data-tip": "y" }, "u");
  const parent = el("div", { hidden: "" }, under);
  const empty = el("span", { "data-tip": "  " }, "e");
  const bubble = el("div", { id: "uiTooltip", title: "t" }, "bubble");
  const body = mount(el("body", {}, hidden, parent, empty, bubble));
  world(body).ctx.reachTooltips(body);
  for (const node of [hidden, under, empty, bubble]) assert.equal(node.hasAttribute("tabindex"), false);
});

// core-paint.js: a repaint keeps the marks, and an unchanged part is still skipped.
const paintSrc = require("./helpers/core-source")();
function paintWorld(extra = {}) {
  const ctx = { console, Map, JSON, Math, Date, Array, Object, document: DOC, updateSparkPath() {}, ...extra };
  ctx.window = ctx; vm.createContext(ctx);
  vm.runInContext(between(paintSrc, "const mkeyOf", "function resetPaint()"), ctx);
  return ctx;
}
test("a repaint keeps the keyboard stop and the label, and drops them with the tip", () => {
  const { syncAttrs } = paintWorld();
  const reached = el("i", { "data-tip": "old", tabindex: "0", role: "img", "aria-label": "old", "data-tip-reach": "old" });
  syncAttrs(reached, el("i", { "data-tip": "new" }));
  assert.equal(reached.getAttribute("data-tip"), "new");
  for (const name of ["tabindex", "role", "aria-label", "data-tip-reach"]) assert.ok(reached.hasAttribute(name), `${name} kept`);
  const gone = el("i", { "data-tip": "old", tabindex: "0", "data-tip-reach": "" });
  syncAttrs(gone, el("i", {}));
  assert.equal(gone.hasAttribute("tabindex"), false, "no tip any more: no stop");
  const plain = el("i", { tabindex: "0" });
  syncAttrs(plain, el("i", { title: "t" }));
  assert.equal(plain.hasAttribute("tabindex"), false, "a stop the page did not mark is the page's to remove");
});
test("a part whose markup is unchanged is skipped, though the marks changed its innerHTML", () => {
  let morphs = 0, reaches = 0;
  const ctx = paintWorld({ reachTooltips() { reaches++; } });
  ctx.morph = (host, next) => { morphs++; host.html = next.html.replace("<i ", '<i tabindex="0" '); };
  const host = { html: "", get innerHTML() { return this.html; }, cloneNode() { return { html: "", set innerHTML(v) { this.html = v; } }; } };
  const plain = '<i data-tip="a"></i>';
  ctx.paintPart(host, plain);
  assert.equal(morphs, 1);
  ctx.paintPart(host, plain);
  ctx.paintPart(host, plain);
  assert.equal(morphs, 1, "same markup: no morph, though the host now carries marks");
  ctx.paintPart(host, '<i data-tip="b"></i>');
  assert.equal(morphs, 2, "changed markup still morphs");
  host.html = "<p>changed by something else</p>";
  ctx.paintPart(host, '<i data-tip="b"></i>');
  assert.equal(morphs, 3, "a host changed from outside is repainted");
});
