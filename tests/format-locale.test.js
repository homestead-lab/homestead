// Dates are English whatever language the browser is set to (#1799): the words around them are English, so a
// German default gave "Sa., 13. Dez." inside an English sentence. Each case runs in a fresh Node process whose
// default locale is German, because a process reads its locale once, at start.
"use strict";
const test = require("node:test"), assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");

const CHILD = `
const vm = require("node:vm");
const between = require("./tests/helpers/between");
const core = require("./tests/helpers/core-source")();
const ctx = { Date, Intl, esc: x => String(x ?? "") };
vm.createContext(ctx);
vm.runInContext(between(core, "const fmtUp", "const upChip"), ctx);
const year = new Date().getFullYear();
const out = { locale: new Intl.DateTimeFormat().resolvedOptions().locale };
const run = s => vm.runInContext(s, ctx);
out.at = run('fmtAt("' + year + '-03-14T15:09:10Z")');
out.atWeekday = run('fmtAt("' + year + '-03-14T15:09:10Z", { weekday: true })');
out.atOtherYear = run('fmtAt("2019-12-13T15:09:10Z")');
out.zone = run('fmtAt("' + year + '-03-14T15:09:10Z", { zone: "Asia/Tokyo" })');
out.day = run('fmtDay("2019-12-13T15:09:10Z")');
out.clock = run('fmtClock("2019-12-13T15:09:10Z")');
out.logClock = run('fmtLogClock("2019-12-13T15:09:10Z")');
out.logAtOld = run('fmtLogAt("2019-12-13T15:09:10Z")');
out.logAtNow = run('fmtLogAt(new Date())') === run('fmtLogClock(new Date())');
out.dayKey = run('fmtDayKey("2026-12-13")');
out.dayKeyBad = run('fmtDayKey("soon")');
process.stdout.write(JSON.stringify(out));
`;

function inLocale(locale) {
  const r = spawnSync(process.execPath, ["-e", CHILD], {
    env: { ...process.env, TZ: "UTC", LC_ALL: locale, LANG: locale, LANGUAGE: "" }, encoding: "utf8" });
  assert.equal(r.status, 0, r.stderr);
  return JSON.parse(r.stdout);
}

test("with a German default locale the shared formatters still give English dates", () => {
  const o = inLocale("de_DE.UTF-8");
  assert.match(o.locale, /^de/, "the child really runs with a German default");
  assert.match(o.atWeekday, /^(Mon|Tue|Wed|Thu|Fri|Sat|Sun) 14 Mar, 15:09$/, "short weekday in English");
  assert.match(o.at, /^14 Mar, 15:09$/);
  assert.equal(o.atOtherYear, "13 Dec 2019, 15:09");
  assert.equal(o.zone, "15 Mar, 00:09", "a named zone keeps the 24-hour clock");
  assert.equal(o.day, "13 Dec 2019");
  assert.equal(o.dayKey, "13 Dec");
  assert.equal(o.dayKeyBad, "soon");
});

test("times keep the 24-hour clock, with seconds only where a log line needs them", () => {
  const o = inLocale("de_DE.UTF-8");
  assert.equal(o.clock, "15:09");
  assert.equal(o.logClock, "15:09:10");
  assert.equal(o.logAtOld, "13 Dec, 15:09:10");
  assert.equal(o.logAtNow, true, "a hit from today shows the time alone");
});

test("an English default locale gives the same text", () => {
  assert.deepEqual(inLocale("en_US.UTF-8"), { ...inLocale("de_DE.UTF-8"), locale: inLocale("en_US.UTF-8").locale });
});
