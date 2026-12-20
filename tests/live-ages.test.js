"use strict";

/* An age on a page that gets no answer goes on counting (the Dashboard's
   "updated ... ago", the probe's "last reading", metrics-server's "CPU and
   memory from ..."): the span carries the server's age and when it was read,
   and each refresh tick, a failed one too, moves only those spans on. */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

const overview = fs.readFileSync("web/js/views-overview.js", "utf8");
const hosts = fs.readFileSync("web/js/views-hosts.js", "utf8");
const app = fs.readFileSync("web/js/app.js", "utf8");

function world(clock) {
  const els = [], ctx = { esc: s => String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])), fmtAgo: sec => `${Math.floor(sec / 60)}m ago`, els,
    paintPart: (host, html) => { host.writes.push(html); host.innerHTML = html; } };
  ctx.document = { querySelectorAll: sel => (ctx.selector = sel, els) };
  ctx.Date = class extends Date { static now() { return clock.now; } };
  ctx.window = ctx; vm.createContext(ctx); require("./helpers/load-ui")(ctx); require("./helpers/live-age")(ctx);
  vm.runInContext(`${between(overview, "function probeAge(", "\n}\n", { through: true })}
    ${between(overview, "function dashboardAge(", "\n}\n", { through: true })}
    ${between(overview, "function metricsNotice(", "\n}\n", { through: true })}
    this.dashboardAge = dashboardAge; this.metricsNotice = metricsNotice;`, ctx);
  // The page: html as painted becomes one element per span, as the browser would hold it.
  ctx.page = html => {
    els.length = 0;
    for (const m of html.matchAll(/<span data-live-age="([^"]+)" data-age-s="([^"]+)" data-read-at="([^"]+)" data-age-arg="([^"]*)">([\s\S]*)<\/span>$/g)) {
      const un = t => t.replace(/&quot;/g, '"').replace(/&amp;/g, "&");
      els.push({ dataset: { liveAge: m[1], ageS: m[2], readAt: m[3], ageArg: un(m[4]) }, innerHTML: m[5], writes: [] });
    }
    return els;
  };
  return ctx;
}

test("the Dashboard's age counts on from when the answer was read", () => {
  const clock = { now: 1_000_000 }, ctx = world(clock);
  assert.equal(typeof ctx.paintLiveAges, "function");
  const [el] = ctx.page(ctx.dashboardAge({ age_s: 3, readAt: clock.now }));
  assert.match(el.innerHTML, /updated just now/);
  clock.now += 77_000; ctx.paintLiveAges();
  assert.match(el.innerHTML, /ui-chip warn/);
  assert.match(el.innerHTML, /updated 1m ago/);
});

test("metrics-server's figures say how old they are as time passes, in the chip and in the tip", () => {
  const clock = { now: 2_000_000 }, ctx = world(clock);
  assert.equal(typeof ctx.paintLiveAges, "function");
  const [stale] = ctx.page(ctx.metricsNotice([{ metrics: { state: "stale", age_s: 70, detail: "timeout" } }]));
  assert.match(stale.innerHTML, /CPU and memory from 1m ago/);
  clock.now += 180_000; ctx.paintLiveAges();
  assert.match(stale.innerHTML, /CPU and memory from 4m ago/);
  assert.match(stale.innerHTML, /\(timeout\)/);
  const [gone] = ctx.page(ctx.metricsNotice([{ metrics: { state: "unavailable", age_s: 120 } }]));
  clock.now += 60_000; ctx.paintLiveAges();
  assert.match(gone.innerHTML, /it last answered 3m ago/);
});

test("a host's probe says how long ago it last read, counting on", () => {
  const clock = { now: 3_000_000 }, ctx = world(clock);
  assert.equal(typeof ctx.liveAge, "function");
  const [el] = ctx.page(ctx.liveAge("probe", { age_s: 30, readAt: clock.now }));
  assert.equal(el.innerHTML, "last reading 30 s ago");
  clock.now += 90_000; ctx.paintLiveAges();
  assert.equal(el.innerHTML, "last reading 2 min ago");
});

test("only the age spans are looked at, and one with no known age is left as plain text", () => {
  const clock = { now: 4_000_000 }, ctx = world(clock);
  assert.equal(typeof ctx.paintLiveAges, "function");
  ctx.paintLiveAges();
  assert.equal(ctx.selector, "[data-live-age]");
  assert.doesNotMatch(ctx.liveAge("probe", { age_s: null }), /data-live-age/);
  assert.equal(ctx.metricsNotice([{ metrics: { state: "ok", age_s: 1 } }]), "");
});

test("a refresh tick moves the ages on, a failed one too, once per tick", () => {
  const app = fs.readFileSync("web/js/app.js", "utf8");
  const calls = [], ctx = { staleRefresh: null, STATE: {}, $: () => null, UI: {}, esc: s => s, fmtClock: () => "", window: { NAV_TOKEN: 7, paintLiveAges: () => calls.push("tick") } };
  vm.createContext(ctx);
  vm.runInContext(`${between(app, "const STALE_AFTER", "/* The main refresh loop")}; this.noteRefresh = noteRefresh;`, ctx);
  ctx.noteRefresh(7, true, false);
  ctx.noteRefresh(7, false, true);
  ctx.noteRefresh(7, false, true);
  assert.equal(calls.length, 3);
  ctx.noteRefresh(8, false, true);     // a page since left does not count
  assert.equal(calls.length, 3);
});

test("a tick writes each age span once, with the new words; with no time passed the words are the ones already there", () => {
  const clock = { now: 6_000_000 }, ctx = world(clock);
  assert.equal(typeof ctx.paintLiveAges, "function");
  const [el] = ctx.page(ctx.liveAge("probe", { age_s: 30, readAt: clock.now }));
  ctx.paintLiveAges();
  assert.deepEqual(el.writes, [el.innerHTML]);          // same words: the real paintPart skips this write
  clock.now += 60_000; ctx.paintLiveAges();
  assert.equal(el.writes.length, 2);
  assert.equal(el.writes[1], "last reading 2 min ago");
});
