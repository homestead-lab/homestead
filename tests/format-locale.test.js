"use strict";
process.env.TZ = "UTC";
const test = require("node:test"), assert = require("node:assert/strict");
const vm = require("node:vm");

// Inject the browser's default locale explicitly. LANG does not switch Node's
// default on Windows. Real browser defaults are exercised in the schedule audit.
function browser(locale) {
  const ctx = { Date, navigator:{language:locale}, SET:{}, Intl:{
    DateTimeFormat: function(selected, opts) { return new Intl.DateTimeFormat(selected || locale, opts); }
  }};
  vm.createContext(ctx);
  require("./helpers/load-time")(ctx);
  return {prefs:ctx.SET, run:expr => vm.runInContext(expr, ctx)};
}

const year = new Date().getFullYear();
const sample = JSON.stringify(year + "-03-14T15:09:10Z");

test("English dates follow the browser's date order and clock independently", () => {
  const {run} = browser("de-DE");
  assert.match(run("fmtAt(" + sample + ", {weekday:true})"), /^(Mon|Tue|Wed|Thu|Fri|Sat|Sun) 14 Mar, 15:09$/);
  assert.equal(run('fmtDay("2019-12-13T00:00:00Z")'), "13 Dec 2019");
  assert.equal(run("fmtAt(" + sample + ", {zone:'Asia/Tokyo'})"), "15 Mar, 00:09");
  assert.equal(run("fmtLogAt(" + sample + ")"), run("new Date(" + sample + ").toDateString() === new Date().toDateString()") ? "15:09:10" : "14 Mar, 15:09:10");
  const us = browser("en-US");
  assert.equal(us.run("fmtAt(" + sample + ")"), "Mar 14, 03:09 PM");
  assert.equal(us.run("fmtLogClock(" + sample + ")"), "03:09:10 PM");
  assert.equal(browser("ja-JP").run("fmtDay(" + sample + ")"), year + "-03-14");
});

test("date order and clock change immediately without shifting day keys or UTC tooltips", () => {
  const {run,prefs} = browser("en-US");
  Object.assign(prefs,{dateOrder:"iso", clockFormat:"24"});
  assert.equal(run("fmtAt(" + sample + ")"), year + "-03-14, 15:09");
  assert.equal(run('fmtDayKey("2026-12-13")'), "2026-12-13");
  assert.equal(run('fmtDayKey("soon")'), "soon");
  assert.match(run("fmtNextHtml(" + sample + ")"), /03-14 15:09:10 UTC/);
  Object.assign(prefs,{dateOrder:"day",clockFormat:"12"});
  assert.equal(run("fmtAt(" + sample + ")"), "14 Mar, 03:09 PM");
  assert.equal(run('fmtDayKey("2026-12-13")'), "13 Dec");
  assert.equal(run('fmtClock("2019-12-13T00:00:00Z")'), "12:00 AM");
  Object.assign(prefs,{dateOrder:"month",clockFormat:"24"});
  assert.equal(run("fmtAt(" + sample + ")"), "Mar 14, 15:09");
  Object.assign(prefs,{dateOrder:"auto",clockFormat:"auto"});
  assert.equal(run("fmtAt(" + sample + ")"), "Mar 14, 03:09 PM");
});
