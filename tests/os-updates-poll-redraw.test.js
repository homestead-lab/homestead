"use strict";
const test = require("node:test"), assert = require("node:assert/strict");
const world = require("./helpers/dialog-poll-world");

/* The OS updates dialog follows a run every 3 s. A part whose markup did not change is not written again
   (so a button someone is on keeps focus and a screen reader says nothing); a part that changed is. The
   world's paintPart writes a host only when the markup differs, as the real one does. */
function paintWorld() { return { w: world("host-os.js") }; }
const rollout = message => ({ status: "running", nodes: ["node-a", "node-b"], index: 0, message, results: [] });
const report = message => ({ applies: true, hosts: {}, checking: {}, rollout: rollout(message) });

test("OS updates dialog: a read that changes nothing leaves the status and host list alone", async () => {
  const { w } = paintWorld();
  w.ctx.modal("OS updates", '<div id="osu_status"></div><div id="osu_hosts"></div><div id="osu_run"></div>');
  const status = w.fields["#osu_status"], hosts = w.fields["#osu_hosts"];
  const sets = () => ({ status: status.writes || 0, hosts: hosts.writes || 0 });   // writes to innerHTML
  w.run(`osUpdatesFollow(${JSON.stringify(rollout("Updating node-a"))})`);
  const reads = () => w.reads.filter(r => r.path === "/api/os-updates");
  await w.clock.advance(3000);
  reads()[0].answer(report("Updating node-a")); await w.clock.settle();
  assert.equal(sets().status, 1, "the first answer draws the status");
  const afterFirst = sets();
  await w.clock.advance(3000);
  reads()[1].answer(report("Updating node-a")); await w.clock.settle();
  await w.clock.advance(3000);
  reads()[2].answer(report("Updating node-a")); await w.clock.settle();
  assert.deepEqual(sets(), afterFirst, "the same answer is not written again");
  await w.clock.advance(3000);
  reads()[3].answer(report("Updating node-b")); await w.clock.settle();
  assert.equal(sets().status, afterFirst.status + 1, "a changed status is written");
  assert.match(w.fields["#osu_status"].innerHTML, /node-b/);
});

/* The Settings card's check poll (every 4 s while hosts are read again) follows the same rule. */
test("Host updates card: a check read that changes nothing does not write the card again", async () => {
  const w = world("host-os.js", { NAV_TOKEN: 0, STATE: { view: "settings", data: {} }, fmtAgo: s => `${s} s` });
  let content = "", writes = 0;
  w.fields["#settingsHostUpdates"] = { get innerHTML() { return content; }, set innerHTML(v) { writes++; content = v; } };
  const report = done => ({ applies: true, every_s: 21600, hosts: {}, rollout: null, last: null, settings: {},
    checking: { running: true, hosts: ["node-a", "node-b"], done, failed: {} } });
  const checks = () => w.reads.filter(r => r.path === "/api/os-updates");
  w.ctx.osUpdatesCardPaint(); await w.clock.settle();
  checks()[0].answer(report(["node-a"])); await w.clock.settle();
  assert.equal(writes, 1, "the first answer draws the card");
  await w.clock.advance(4000);
  checks()[1].answer(report(["node-a"])); await w.clock.settle();
  await w.clock.advance(4000);
  checks()[2].answer(report(["node-a"])); await w.clock.settle();
  assert.equal(writes, 1, "the same answer is not written again");
  await w.clock.advance(4000);
  checks()[3].answer(report(["node-a", "node-b"])); await w.clock.settle();
  assert.equal(writes, 2, "a changed answer is written");
});
