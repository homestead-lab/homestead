"use strict";
/* Motion (deep sweep 13-4): Auto, the default, follows the system's
   reduce-motion setting; with motion off every looping decoration stops,
   and spinners, which say something is working, keep turning. */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

const SPINNERS = new Set(["rot", "refreshspin", "bellspin"]);

function settingsWorld(saved, reduce) {
  const store = { "homestead.settings": saved === undefined ? null : JSON.stringify(saved) };
  const root = { dataset: {}, style: { setProperty() {} } };
  const ctx = { localStorage: { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; } },
    document: { documentElement: root }, navigator: {},
    matchMedia: q => ({ matches: q.includes("reduced-motion") ? reduce : false }) };
  ctx.window = ctx;
  vm.createContext(ctx);
  return { ctx, root, store };
}
/* The page's first script (index.html), which sets the motion before any paint. */
function early(saved, reduce) {
  const w = settingsWorld(saved, reduce);
  const html = fs.readFileSync("web/index.html", "utf8");
  const script = between(html, "<script>", "</script>").slice("<script>".length);
  assert.match(script, /var r = document\.documentElement;/, "the early settings script");
  vm.runInContext(script, w.ctx);
  return w.root.dataset.motion;
}
/* core.js's settings, applied the way the page does once it has loaded. */
function core(saved, reduce) {
  const w = settingsWorld(saved, reduce);
  const src = fs.readFileSync("web/js/core.js", "utf8");
  vm.runInContext(between(src, "/* ---------------- settings ---------------- */", "// Node only (tests)"), w.ctx);
  return { motion: w.root.dataset.motion, set: vm.runInContext("SET", w.ctx), stored: JSON.parse(w.store["homestead.settings"]) };
}

for (const [label, saved, reduce, want] of [
  ["nothing saved, system reduces motion", undefined, true, "off"],
  ["nothing saved, system does not", undefined, false, "on"],
  ["Auto, system reduces motion", { motion: "auto" }, true, "off"],
  ["On saved before Auto existed (the old default), system reduces motion", { motion: "on" }, true, "off"],
  ["On chosen since Auto exists", { motion: "on", motionV: 2 }, true, "on"],
  ["Reduced chosen", { motion: "off", motionV: 2 }, false, "off"],
]) test(`motion: ${label}`, () => {
  assert.equal(early(saved, reduce), want, "index.html");
  assert.equal(core(saved, reduce).motion, want, "core.js");
});

test("Auto is the default, and the old saved On becomes Auto once", () => {
  assert.equal(core(undefined, false).set.motion, "auto");
  const migrated = core({ motion: "on" }, false).stored;
  assert.equal(migrated.motion, "auto");
  assert.equal(migrated.motionV, 2);
});

test("Settings offers Auto beside On and Reduced", () => {
  const settings = fs.readFileSync("web/js/views-settings.js", "utf8");
  const row = settings.match(/id="optMotion">([\s\S]*?)<\/div>/);
  assert.ok(row);
  assert.deepEqual([...row[1].matchAll(/data-v="(\w+)">(\w+)</g)].map(m => [m[1], m[2]]), [["auto", "Auto"], ["on", "On"], ["off", "Reduced"]]);
});

test("with motion off, every looping animation stops except the spinners", () => {
  const css = fs.readFileSync("web/style.css", "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(m => ({ selectors: m[1].trim().split(",").map(s => s.trim()), body: m[2] }));
  const looping = rules.filter(r => /animation:\s*([\w-]+)[^;]*\binfinite\b/.test(r.body) && !SPINNERS.has(r.body.match(/animation:\s*([\w-]+)/)[1]));
  assert.ok(looping.length >= 8, "found the looping rules");
  const stopped = new Set(rules.filter(r => /animation:\s*none/.test(r.body)).flatMap(r => r.selectors)
    .filter(s => s.startsWith('html[data-motion="off"] ')).map(s => s.slice('html[data-motion="off"] '.length)));
  const missing = looping.flatMap(r => r.selectors).filter(s => !stopped.has(s));
  assert.deepEqual(missing, []);
});

test("Motion Auto follows a change of the device's setting without a reload, as Theme Auto does", () => {
  const listeners = {}, applied = [];
  const ctx = { SET: { motion: "auto", theme: "dark" }, STATE: { view: "flow" }, drawArch: () => applied.push("drawn"),
    applySettings: () => applied.push("applied") };
  ctx.window = { matchMedia: q => ({ addEventListener: (t, f) => { listeners[q] = f; } }), addEventListener() {} };
  vm.createContext(ctx);
  vm.runInContext(between(fs.readFileSync("web/js/app.js", "utf8"), 'window.matchMedia("(prefers-color-scheme: light)")', 'window.addEventListener("resize"'), ctx);
  listeners["(prefers-reduced-motion: reduce)"]();
  assert.deepEqual(applied, ["applied", "drawn"]);
  ctx.SET.motion = "on";
  listeners["(prefers-reduced-motion: reduce)"]();
  assert.equal(applied.length, 2, "a person's own choice stays");
});
