"use strict";
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");

const ctx = {document:{addEventListener() {}, getElementById() {}}};
ctx.window = ctx;
vm.runInNewContext(fs.readFileSync("web/js/host-os.js", "utf8"), ctx);
const maintenance = {days:[0,1,2,3,4,5,6], start:"02:00", duration_minutes:120};
const now = Date.parse("2026-12-20T01:00Z"); // Sunday UTC
const options = {maintenance, security:true, cluster:true, hosts:3, hours:24, now};
const minute = 60000, day = 1440 * minute;

test("Sunday's overnight window is still open on Monday, up to its exclusive end", () => {
  const weekly = {...maintenance, days:[6], start:"23:30"};
  const open = Date.parse("2026-12-20T23:30Z");
  assert.equal(ctx.scheduleWindows(weekly, open + 119 * minute)[0].open, open);
  assert.equal(ctx.scheduleWindows(weekly, open + 120 * minute)[0].open, open + 7 * day);
  assert.equal(ctx.scheduleWindows({...weekly, days:[0]}, now)[0].open, open + day);
  assert.equal(ctx.scheduleWindows({...weekly, days:[]}, now).length, 0);
  assert.equal(ctx.scheduleWindows({...weekly, start:"25:00"}, now).length, 0);
});

test("separate first-host observation for each rolling change, security first", () => {
  const {slots, events, more} = ctx.scheduleExample(options, 20);
  assert.equal(slots.length, 3);
  assert.equal(more, false);
  assert.deepEqual(Array.from(events, e => e.kind), ["security","monitor","security","security","cluster","monitor","cluster","cluster"]);
  assert.deepEqual(Array.from(events.filter(e => e.step), e => e.start - slots[0].open),
    [0, day + 20*minute, day + 40*minute, day + 60*minute, 2*day + 80*minute, 2*day + 100*minute]);
  assert.ok(events.every((e,i) => !i || events[i-1].end <= e.start));
});

test("a step may finish late but no new step starts outside the window", () => {
  const {events, slots} = ctx.scheduleExample({...options, now:now + 170*minute, hours:48}, 45);
  assert.ok(events[0].end > slots[0].close);
  assert.equal(events[2].start, slots[3].open);
  assert.ok(events.filter(e => e.step).every(e => slots.some(w => w.open <= e.start && e.start < w.close)));
  const weekly = ctx.scheduleExample({...options, maintenance:{...maintenance,days:[6]}}, 20);
  assert.equal(weekly.events[2].start, weekly.slots[0].open + 7*day);
});

test("single host, each update type alone, schedules off and long schedules", () => {
  for (const kind of ["security","cluster"]) {
    const {events} = ctx.scheduleExample({...options, security:false, cluster:false, [kind]:true, hosts:1}, 10);
    assert.deepEqual(Array.from(events, e => e.kind), [kind]);
  }
  const off = ctx.scheduleExample({...options, security:false, cluster:false}, 20);
  assert.equal(off.events.length, 0);
  assert.equal(off.slots.length, 3);
  const long = ctx.scheduleExample({...options, hosts:80}, 60);
  assert.equal(long.more, true);
  assert.equal(long.slots.length, 12);
});
