"use strict";
/* The update dialog asks for a tick only for a real concern. The page tells
   one from a routine note by the server's own sentences, so a rewording on the
   server once turned four routine notes, and the stopped-app and Recreate
   notes, into warnings on every update. This reads every sentence the
   rollout review can say, as the server writes it now, and checks that each
   one lands where it belongs: in Details, or in the warning. A sentence added
   or reworded on the server has to be placed here too. */
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

function load() {
  const source = require("./helpers/workloads-source")();
  const ctx = { window: {}, plural: (n, one, many) => `${n} ${Number(n) === 1 ? one : many || one + "s"}` };
  vm.createContext(ctx);
  vm.runInContext(between(source, "const CAPACITY_ROUTINE", "window.capacityNotes = capacityNotes;")
    + between(source, "const UNCHANGED_BY_UPDATE", "function groupedConcerns")
    + "\nwindow.updateConcerns = updateConcerns;", ctx);
  return ctx.window.updateConcerns;
}

// Every sentence warnings.append() is given, with each {value} as 1.
function sentences(file) {
  const text = fs.readFileSync(`server/${file}`, "utf8");
  return [...text.matchAll(/warnings"?\]?\.append\(f?"((?:[^"\\]|\\.)*)"\)/g)].map(m => m[1].replace(/\{[^}]*\}/g, "1"));
}
const SAID = [...sentences("homestead_rollout_capacity.py"), ...sentences("homestead_cluster_server.py")];

// The ones that are a reason to look before updating.
const CONCERNS = [
  /^What owns the Deployment's pods is not confirmed/,
  /^The Deployment is paused/,
  /^rollout cannot start now/,
  /^A new pod cannot fit next to the old pods now/,
  /^Only the paused template is being saved/,
];

test("the server's rollout sentences are all read here", () => {
  assert.ok(SAID.length >= 13, `found ${SAID.length}`);
});

test("routine rollout notes go to Details, so an ordinary update asks for no tick", () => {
  const concerns = load();
  for (const text of SAID.filter(s => !CONCERNS.some(re => re.test(s)))) {
    assert.deepEqual([...concerns({ rollout: {}, warnings: [text] })], [], text);
  }
});

test("a real concern still asks for a tick", () => {
  const concerns = load();
  const real = SAID.filter(s => CONCERNS.some(re => re.test(s)));
  assert.equal(real.length, CONCERNS.length, "each concern is still said by the server");
  for (const text of real) assert.equal(concerns({ rollout: {}, warnings: [text] }).length, 1, text);
});

test("the sentences older releases say are still read the same way", () => {
  const concerns = load();
  for (const text of [
    "post-stop capacity assumes old pods have fully terminated and released ports and volumes; termination and storage detach are not guaranteed",
    "live RAM still includes old pods; it is not subtracted from the conservative projection",
    "Recreate stops all old pods before replacements start; all containers in this workload will be unavailable during the restart",
    "this workload is stopped; the template changes but no pods are started",
  ]) assert.deepEqual([...concerns({ rollout: {}, warnings: [text] })], [], text);
});

test("an image update does not warn about host networking, which it does not change", () => {
  const server = fs.readFileSync("server/homestead_dependencies.py", "utf8");
  const said = server.match(/hostNetwork"\):\n\s*warnings\.append\("([^"]+)"\)/)[1];
  const concerns = load();
  for (const text of [said, "host networking may use undeclared host listeners; only declared ports can be checked"]) {
    assert.deepEqual([...concerns({ rollout: {}, warnings: [text] })], [], text);
  }
  // A deploy, edit or move reads the notes without the update's filter.
  const source = require("./helpers/workloads-source")();
  const ctx = { window: {}, plural: n => String(n) };
  vm.createContext(ctx);
  vm.runInContext(between(source, "const CAPACITY_ROUTINE", "window.capacityNotes = capacityNotes;")
    + "\nwindow.capacityNotes = capacityNotes;", ctx);
  assert.deepEqual([...ctx.window.capacityNotes({ warnings: [said] }).concerns], [said]);
});

test("the uptime cell stays hidden for an app Homestead does not check", () => {
  const server = fs.readFileSync("server/homestead_uptime.py", "utf8");
  const page = fs.readFileSync("web/js/uptime.js", "utf8");
  const why = server.match(/w\.get\("platform"\)[^\n]*\n\s*return None, "([^"]+)"/)[1];
  assert.ok(page.includes(JSON.stringify(why)), `uptime.js hides the cell for "${why}"`);
});
