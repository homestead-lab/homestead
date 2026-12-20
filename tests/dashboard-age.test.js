"use strict";

/* The Dashboard says how old its numbers are (#705 step 8), from the age the
   overview carries: when the leader's snapshot or the last read was taken. */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

const source = fs.readFileSync("web/js/views-overview.js", "utf8");

function age(o) {
  const ctx = { esc: s => String(s), fmtAgo: sec => `${Math.floor(sec / 60)}m ago`, document: {} };
  ctx.window = ctx; vm.createContext(ctx); require("./helpers/load-ui")(ctx);
  vm.runInContext(`${between(source, "/* How old the overview's", "/* Whether metrics-server's")}; this.dashboardAge = dashboardAge;`, ctx);
  return ctx.dashboardAge(o);
}

test("an overview without an age says nothing about it", () => {
  assert.equal(age({}), "");
});

test("numbers read moments ago are 'updated just now'", () => {
  assert.match(age({ age_s: 4 }), /updated just now/);
  assert.doesNotMatch(age({ age_s: 4 }), /ui-chip/);
});

test("numbers read within the minute say how many seconds ago", () => {
  assert.match(age({ age_s: 20 }), /updated 20s ago/);
  assert.doesNotMatch(age({ age_s: 20 }), /warn/);
});

test("numbers a minute or more old are flagged, and say why", () => {
  const html = age({ age_s: 300 });
  assert.match(html, /ui-chip warn/);
  assert.match(html, /updated 5m ago/);
  assert.match(html, /last figures Homestead read/);
});

test("the Dashboard's subtitle carries the age", () => {
  assert.match(between(source, "async function viewDash", "historyPaint();"), /dashboardSummary\(o\)\s*\+\s*dashboardAge\(o, STATE\.data\.ovReadAt\)/);
  // The summary names what needs attention, and says it shows this cluster only when All clusters is picked.
  assert.match(between(source, "function dashboardSummary", "\n}\n"), /if \(fleetAll\(\)\) return dashboardScope\(o\);/);
});

/* While Homestead gives no answer, the line goes on counting by the browser's clock. */
function world(clock) {
  const ctx = { esc: s => String(s), fmtAgo: sec => `${Math.floor(sec / 60)}m ago`, STATE: { data: {} }, Date: { now: () => clock.now },
    writes: [], paintPart: (host, html) => { ctx.writes.push(html); host.innerHTML = html; } };
  ctx.slot = { innerHTML: "" };
  ctx.document = { querySelector: sel => sel === "[data-dash-age]" ? ctx.slot : null };
  ctx.window = ctx; vm.createContext(ctx); require("./helpers/load-ui")(ctx);
  vm.runInContext(`${between(source, "/* How old the overview's", "/* Whether metrics-server's")};
    this.dashboardAge = dashboardAge; this.paintDashboardAge = typeof paintDashboardAge === "function" ? paintDashboardAge : undefined;`, ctx);
  return ctx;
}

test("an answer read 20 s ago and not renewed reads as 80 s old, a chip", () => {
  const clock = { now: 1_000_000 }, ctx = world(clock);
  assert.match(ctx.dashboardAge({ age_s: 3 }, clock.now), /updated just now/);
  clock.now += 77_000;
  const html = ctx.dashboardAge({ age_s: 3 }, 1_000_000);
  assert.match(html, /ui-chip warn/);
  assert.match(html, /updated 1m ago/);
});

test("each tick moves only the age line on, from the time the answer was read", () => {
  const clock = { now: 5_000_000 }, ctx = world(clock);
  assert.equal(typeof ctx.paintDashboardAge, "function");
  ctx.STATE.data.ov = { age_s: 2 }; ctx.STATE.data.ovReadAt = clock.now;
  ctx.slot.innerHTML = ctx.dashboardAge(ctx.STATE.data.ov, clock.now).replace(/^<span[^>]*>|<\/span>$/g, "");
  clock.now += 30_000; ctx.paintDashboardAge();
  assert.match(ctx.slot.innerHTML, /updated 32s ago/);
  clock.now += 200_000; ctx.paintDashboardAge();
  assert.match(ctx.slot.innerHTML, /updated 3m ago/);
});

test("a page that is not the Dashboard, or has no answer yet, is left alone", () => {
  const ctx = world({ now: 1 });
  assert.equal(typeof ctx.paintDashboardAge, "function");
  ctx.paintDashboardAge();
  ctx.slot = null; ctx.STATE.data.ov = { age_s: 1 };
  ctx.paintDashboardAge();
  assert.equal(ctx.writes.length, 0);
});

test("every refresh tick, a failed one too, moves the Dashboard's age on; a read records when it arrived", () => {
  const app = fs.readFileSync("web/js/app.js", "utf8");
  assert.match(between(app, "function noteRefresh(", "\n}\n"), /STATE\.view === "dash"\) window\.paintDashboardAge\?\.\(\)/);
  assert.match(between(source, "async function viewDash", "historyPaint();"), /STATE\.data\.ovReadAt = Date\.now\(\)/);
  assert.match(between(source, "async function viewDash", "historyPaint();"), /dashboardAge\(o, STATE\.data\.ovReadAt\)/);
});
