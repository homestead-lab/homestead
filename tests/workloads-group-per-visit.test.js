"use strict";
// The group picked on Containers narrows that visit only, like a search: a reload or another page
// starts at All groups again. It once stayed in localStorage, so the page opened days later still filtered.
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const between = require("./helpers/between");

const JS = path.join(__dirname, "..", "web", "js");
const read = file => fs.readFileSync(path.join(JS, file), "utf8");

function groups(stored = {}) {
  const writes = [], removed = [];
  let painted = 0;
  const localStorage = {
    getItem: key => (key in stored ? stored[key] : null),
    setItem: (key, value) => { writes.push(key); stored[key] = value; },
    removeItem: key => { removed.push(key); delete stored[key]; },
  };
  const ctx = vm.createContext({ console, localStorage, STATE: {}, module: { exports: {} }, renderWorkloads: () => { painted++; } });
  ctx.window = ctx;
  vm.runInContext(read("views-workloads-groups.js"), ctx, { filename: "views-workloads-groups.js" });
  return { ctx, writes, removed, stored, painted: () => painted };
}

test("a group picked is kept in memory for the visit, and is never stored", () => {
  const page = groups();
  const prefs = () => vm.runInContext("workloadGroupPrefs()", page.ctx);
  assert.equal(prefs().pick, "");
  vm.runInContext("groupKeyIndex(''); groupKeyIndex('Home Automation')", page.ctx);
  page.ctx.pickWorkloadGroup(1);
  assert.equal(prefs().pick, "Home Automation");
  assert.equal(page.ctx.STATE.containersGroup, "Home Automation");
  assert.equal(page.painted(), 1);
  assert.ok(!page.writes.includes("homestead.containers.group"), "the pick is not written to localStorage");
  page.ctx.pickWorkloadGroup(0);
  assert.equal(prefs().pick, "", "All groups is the empty pick");
});

test("a pick stored by an earlier version is dropped, and folded groups are still remembered", () => {
  const page = groups({ "homestead.containers.group": "Home Automation", "homestead.containers.folded": '["Media"]' });
  assert.ok(page.removed.includes("homestead.containers.group"));
  const prefs = vm.runInContext("workloadGroupPrefs()", page.ctx);
  assert.equal(prefs.pick, "");
  assert.deepEqual([...prefs.folded], ["Media"]);
});

test("go() clears the pick on the way to another page, and keeps it when it stays on Containers", () => {
  // Up to where go() moves on to the new page: the reset must compare with the page being left.
  const leaving = between(read("app.js"), "function go(v, options = {})", "STATE.view = v;");
  assert.match(leaving, /if \(v !== STATE\.view\) STATE\.containersGroup = "";/);
});
