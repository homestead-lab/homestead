"use strict";
// Two Settings page loops moved onto UI.poll (#1406, Pages): a host check running
// (the Host updates card, every 4 s) and Homestead's health (Settings > Homestead,
// every 15 s). Real ui.js (so the real UI.poll) and the view file, over
// tests/helpers/dialog-poll-world.js: a clock the test moves, a tab that can be
// hidden, and every read held until the test answers it. Leaving the page is what
// go() does: the card goes, NAV_TOKEN moves on and the page's polls stop.
// It is NOT a browser: the browser groups open Settings for real.
const test = require("node:test");
const assert = require("node:assert/strict");
const world = require("./helpers/dialog-poll-world");

const GIVE_UP = every => Math.max(5 * every, 30000);   // UI.poll's give-up

function page(file, card, extra = {}) {
  const w = world(file, { NAV_TOKEN: 0, STATE: { view: "settings", data: {} }, fmtAgo: s => `${s} s`, ...extra });
  w.fields[card] = { innerHTML: "" };
  w.leave = () => { delete w.fields[card]; w.ctx.NAV_TOKEN++; w.ctx.UI.stopPagePolls(); };
  return w;
}

/* ---------------- Host updates card: a host check running, every 4 s ---------------- */
const OS_CARD = "#settingsHostUpdates", OS_EVERY = 4000;
const osReport = running => ({ applies: true, every_s: 21600, hosts: {}, rollout: null, last: null, settings: {},
  checking: running ? { running: true, hosts: ["node-a", "node-b"], done: ["node-a"], failed: {} } : { running: false, hosts: [], done: [] } });

function osCard() {
  const w = page("host-os.js", OS_CARD);
  w.checks = () => w.reads.filter(r => r.path === "/api/os-updates");
  return w;
}
// Painted with a check running, its first read answered: the card now follows the check.
async function osFollowing() {
  const w = osCard();
  w.ctx.osUpdatesCardPaint();
  await w.clock.settle();
  w.checks()[0].answer(osReport(true)); await w.clock.settle();
  return w;
}

test("host check: while a check runs the card reads again 4 s after each answer", async () => {
  const w = await osFollowing();
  assert.match(w.fields[OS_CARD].innerHTML, /Checking hosts/);
  await w.clock.advance(OS_EVERY - 1);
  assert.equal(w.checks().length, 1);
  await w.clock.advance(1);
  assert.equal(w.checks().length, 2, "read again 4 s after the answer");
  await w.clock.advance(GIVE_UP(OS_EVERY) - 1000);
  assert.equal(w.checks().length, 2, "no second read beside one still on its way");
  w.checks()[1].answer(osReport(true)); await w.clock.settle();
  await w.clock.advance(OS_EVERY);
  assert.equal(w.checks().length, 3);
});

test("host check: the reads end when the check has finished, and none start without one", async () => {
  const w = await osFollowing();
  await w.clock.advance(OS_EVERY);
  w.checks()[1].answer(osReport(false)); await w.clock.settle();
  assert.match(w.fields[OS_CARD].innerHTML, /Check now/);
  await w.clock.advance(10 * OS_EVERY);
  assert.equal(w.checks().length, 2);
  assert.equal(w.clock.pending(), 0, "no timer is left behind");
  const idle = osCard();
  idle.ctx.osUpdatesCardPaint(); await idle.clock.settle();
  idle.checks()[0].answer(osReport(false)); await idle.clock.settle();
  await idle.clock.advance(10 * OS_EVERY);
  assert.equal(idle.checks().length, 1, "no check running, no follow-up read");
});

test("Settings follows a security rollout through monitoring and completion without a package check", async () => {
  const w = osCard();
  const run = { status: "running", nodes: ["a", "b", "c"], index: 0, message: "Installing on a",
    reviewed_security: { a: ["curl"], b: ["curl"], c: ["curl"] }, restart: "never" };
  const answer = async (changes, pending) => {
    w.checks().at(-1).answer({ ...osReport(false), rollout: { ...run, ...changes },
      hosts: { a: { os: "Ubuntu", updates: pending ? [{ name:"curl", security:true }] : [], security: pending ? 1 : 0 } } });
    await w.clock.settle();
    return w.fields[OS_CARD].innerHTML;
  };
  w.ctx.osUpdatesCardPaint(); await w.clock.settle();
  assert.match(await answer({}, true), /Installing on a/);
  w.ctx.UI.stopPolls(); // closing Jobs must not stop the Settings page
  await w.clock.advance(OS_EVERY);
  assert.equal(w.checks().length, 2);
  const monitoring = await answer({ index: 1, phase: "canary", message: "Monitoring a" }, false);
  assert.match(monitoring, /33%[\s\S]*Monitoring a/);
  assert.match(monitoring, /up to date/);
  assert.doesNotMatch(monitoring, /Installing on a|Review security updates|Homestead restarts a host/);
  await w.clock.advance(OS_EVERY);
  assert.equal(w.checks().length, 3);
  assert.match(await answer({ status: "succeeded", index: 3, message: "3 hosts done" }, false), /3 hosts done/);
  await w.clock.advance(3 * OS_EVERY);
  assert.equal(w.checks().length, 3);
  assert.equal(w.clock.pending(), 0);
});

test("Settings keeps following a rollout when a simultaneous inventory check ends", async () => {
  const w = await osFollowing();
  await w.clock.advance(OS_EVERY);
  w.checks()[1].answer({ ...osReport(false), rollout: { status:"running", nodes:["a"], message:"Updating a" } });
  await w.clock.settle();
  await w.clock.advance(OS_EVERY);
  assert.equal(w.checks().length, 3);
  w.leave();
  assert.equal(w.checks()[2].signal.aborted, true);
});

test("a late check cannot overwrite a newer rollout or stop its refresh", async () => {
  for (const fails of [false, true]) {
    const w = await osFollowing();
    await w.clock.advance(OS_EVERY);
    const old = w.checks()[1];
    w.ctx.osUpdatesCardPaint(); await w.clock.settle();
    w.checks()[2].answer({ ...osReport(false), rollout: { status:"running", nodes:["a"], message:"Installing on a" } });
    await w.clock.settle();
    if (fails) old.fail(new Error("old check failed"));
    else old.answer(osReport(false));
    await w.clock.settle();
    assert.match(w.fields[OS_CARD].innerHTML, /Installing on a/);
    w.ctx.settingsTab = () => "hardware";
    await w.clock.advance(OS_EVERY);
    assert.equal(w.checks().length, 3);
    w.ctx.settingsTab = () => "updates";
    await w.clock.advance(OS_EVERY);
    assert.equal(w.checks().length, 4);
    w.leave();
  }
});

test("host check: a hidden tab reads nothing, and reads once when shown", async () => {
  const w = await osFollowing();
  w.document.show(false);
  await w.clock.advance(20 * OS_EVERY);
  assert.equal(w.checks().length, 1, "no read while the tab is hidden");
  w.document.show(true); await w.clock.settle();
  assert.equal(w.checks().length, 2, "one read when it is shown again");
});

test("host check: leaving the page reads no more and cancels the read on its way", async () => {
  const w = await osFollowing();
  await w.clock.advance(OS_EVERY);
  const read = w.checks()[1];
  w.leave();
  assert.equal(read.signal?.aborted, true, "the read on its way is cancelled");
  read.answer(osReport(true)); await w.clock.settle();
  await w.clock.advance(20 * OS_EVERY);
  assert.equal(w.checks().length, 2, "nothing reads after the page is left");
  assert.equal(w.clock.pending(), 0, "no timer is left waiting for the page left behind");
});

// As before the move, a failed read shows the failure with Try again and the card stops following.
test("host check: a read with no answer in 30 s is given up and shown, with Try again", async () => {
  const w = await osFollowing();
  await w.clock.advance(OS_EVERY);
  await w.clock.advance(GIVE_UP(OS_EVERY) - 1);
  assert.doesNotMatch(w.fields[OS_CARD].innerHTML, /No response/, "not before its limit");
  await w.clock.advance(1);
  assert.match(w.fields[OS_CARD].innerHTML, /could not be read[\s\S]*No response in 30 s/);
  assert.match(w.fields[OS_CARD].innerHTML, /Try again/);
  await w.clock.advance(10 * OS_EVERY);
  assert.equal(w.checks().length, 2, "a failed read ends the follow, as before the move");
});

test("host check: painted again while it follows (Check now), it runs one loop", async () => {
  const w = await osFollowing();
  w.answers.auto = r => r.answer(osReport(true));
  w.ctx.osUpdatesCardPaint(); await w.clock.settle();
  w.ctx.osUpdatesCardPaint(); await w.clock.settle();
  const before = w.checks().length;
  await w.clock.advance(4 * OS_EVERY);
  assert.equal(w.checks().length - before, 4, "one read per interval, not two or three");
});

// Settings redrawn (a save, a role change, pull-to-refresh) replaces the card while the
// poll's read is on its way; the redraw's own paint answers first. The poll goes on.
test("host check: Settings redrawn while the poll reads, the poll goes on with the new card", async () => {
  const w = await osFollowing();
  await w.clock.advance(OS_EVERY);
  const late = w.checks()[1];
  w.fields[OS_CARD] = { innerHTML: "" };
  w.ctx.osUpdatesCardPaint(); await w.clock.settle();
  w.checks()[2].answer(osReport(true)); await w.clock.settle();
  late.answer(osReport(true)); await w.clock.settle();
  w.fields[OS_CARD].innerHTML = "";
  await w.clock.advance(OS_EVERY);
  assert.equal(w.checks().length, 4, "the next interval still reads");
  w.checks()[3].answer(osReport(true)); await w.clock.settle();
  assert.match(w.fields[OS_CARD].innerHTML, /Checking hosts/, "and paints the new card");
});

/* ---------------- Homestead's health (Settings > Homestead), every 15 s ---------------- */
const HEALTH_CARD = "#selfHealthCard", HEALTH_EVERY = 15000;
const HEALTH = { loops: [], api: { ok: true, ms: 20 }, version: "1.0.0", replicas: { desired: 1, pods: [] }, leader: true };

function health(section = "homestead") {
  const store = { "homestead.settings.tab": section };
  const w = page("views-settings.js", HEALTH_CARD, { localStorage: { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; } } });
  w.section = name => { store["homestead.settings.tab"] = name; };
  w.checks = () => w.reads.filter(r => r.path === "/api/self/health");
  return w;
}
async function healthShown() {
  const w = health();
  w.ctx.selfHealthPaint(); await w.clock.settle();
  w.checks()[0].answer(HEALTH); await w.clock.settle();
  return w;
}

test("health: read again 15 s after each answer while its section is shown", async () => {
  const w = await healthShown();
  assert.match(w.fields[HEALTH_CARD].innerHTML, /all well/);
  await w.clock.advance(HEALTH_EVERY - 1);
  assert.equal(w.checks().length, 1);
  await w.clock.advance(1);
  assert.equal(w.checks().length, 2);
  w.checks()[1].answer(HEALTH); await w.clock.settle();
  await w.clock.advance(HEALTH_EVERY);
  assert.equal(w.checks().length, 3);
});

test("health: one failed read is shown, and the next one 15 s later replaces it", async () => {
  const w = await healthShown();
  await w.clock.advance(HEALTH_EVERY);
  w.checks()[1].fail(new Error("timed out")); await w.clock.settle();
  assert.match(w.fields[HEALTH_CARD].innerHTML, /Status unavailable[\s\S]*timed out/);
  await w.clock.advance(HEALTH_EVERY);
  assert.equal(w.checks().length, 3);
  w.checks()[2].answer(HEALTH); await w.clock.settle();
  assert.doesNotMatch(w.fields[HEALTH_CARD].innerHTML, /Status unavailable/);
});

test("health: on another Settings section it reads nothing, and reads again at its next turn once the section is back", async () => {
  const w = await healthShown();
  w.section("updates");
  await w.clock.advance(5 * HEALTH_EVERY);
  assert.equal(w.checks().length, 1, "no health read on another section");
  w.section("homestead");
  await w.clock.advance(HEALTH_EVERY);
  assert.equal(w.checks().length, 2);
});

test("health: a hidden tab reads nothing, and reads once when shown, not on another section", async () => {
  const w = await healthShown();
  w.document.show(false);
  await w.clock.advance(20 * HEALTH_EVERY);
  assert.equal(w.checks().length, 1, "no read while the tab is hidden");
  w.document.show(true); await w.clock.settle();
  assert.equal(w.checks().length, 2, "one read when it is shown again");
  w.checks()[1].answer(HEALTH); await w.clock.settle();
  w.section("updates");
  w.document.show(false); await w.clock.advance(HEALTH_EVERY);
  w.document.show(true); await w.clock.settle();
  assert.equal(w.checks().length, 2, "shown again on another section: still no health read");
});

test("health: leaving Settings reads no more and cancels the read on its way", async () => {
  const w = await healthShown();
  await w.clock.advance(HEALTH_EVERY);
  const read = w.checks()[1];
  w.leave();
  assert.equal(read.signal?.aborted, true, "the read on its way is cancelled");
  read.answer(HEALTH); await w.clock.settle();
  await w.clock.advance(20 * HEALTH_EVERY);
  assert.equal(w.checks().length, 2, "nothing reads after Settings is left");
  assert.equal(w.clock.pending(), 0, "no timer is left waiting for the page left behind");
});

test("health: a read with no answer in 75 s is given up, shown, and the next read follows", async () => {
  const w = await healthShown();
  await w.clock.advance(HEALTH_EVERY);
  await w.clock.advance(GIVE_UP(HEALTH_EVERY) - 1);
  assert.doesNotMatch(w.fields[HEALTH_CARD].innerHTML, /No response/, "not before its limit");
  await w.clock.advance(1);
  assert.match(w.fields[HEALTH_CARD].innerHTML, /Status unavailable[\s\S]*No response in 75 s/);
  await w.clock.advance(HEALTH_EVERY);
  assert.equal(w.checks().length, 3, "the card is read again");
});

test("health: painted again (a setting switched, Settings redrawn), it runs one loop", async () => {
  const w = await healthShown();
  w.answers.auto = r => r.answer(HEALTH);
  w.ctx.selfHealthPaint(); await w.clock.settle();
  w.ctx.selfHealthPaint(); await w.clock.settle();
  const before = w.checks().length;
  await w.clock.advance(4 * HEALTH_EVERY);
  assert.equal(w.checks().length - before, 4, "one read per interval, not two or three");
});

test("health: Settings redrawn while the poll reads, the poll goes on with the new card", async () => {
  const w = await healthShown();
  await w.clock.advance(HEALTH_EVERY);
  const late = w.checks()[1];
  w.fields[HEALTH_CARD] = { innerHTML: "" };
  w.ctx.selfHealthPaint(); await w.clock.settle();
  w.checks()[2].answer(HEALTH); await w.clock.settle();
  late.answer(HEALTH); await w.clock.settle();
  w.fields[HEALTH_CARD].innerHTML = "";
  await w.clock.advance(HEALTH_EVERY);
  assert.equal(w.checks().length, 4, "the next interval still reads");
  w.checks()[3].answer(HEALTH); await w.clock.settle();
  assert.match(w.fields[HEALTH_CARD].innerHTML, /all well/, "and paints the new card");
});
