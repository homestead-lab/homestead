"use strict";

/* An action stays with the cluster it was started on (#1909). Between its
   requests, its question and what it opens, the page can be left or something
   else clicked: another cluster is then acted on, which must not get the rest.
   The app's own scripts and navigation run here, over two clusters. */
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs");
const between = require("./helpers/between");
const { at, onHost, settle, PAGE } = require("./helpers/linked-app");

/* An action of several requests, with another page opened while the first is
   answered: another cluster is acted on from then. */
const leaving = async (t, act, path, to = "workloads") => {
  const real = t.ctx.fetch;
  let answer;
  const wait = new Promise(resolve => { answer = resolve; });
  t.ctx.fetch = async (url, opts) => { const reply = await real(url, opts); if (url.split("?")[0] === path) await wait; return reply; };
  const running = act();
  await settle();
  t.run(`go("${to}")`);
  await settle();
  t.sent.length = 0;
  t.shown();
  answer();
  await running;
  await settle();
};
const later = t => t.sent.filter(s => s.method === "POST" || s.bare === "/api/node/power/plan").map(s => `${s.cluster} ${s.bare}`);

test("Drain host left between its two requests drains the host it cordoned", async () => {
  const t = await onHost();
  t.answers.branch["/api/node/drain"] = { evicted: [] };
  await leaving(t, () => t.ctx.doEvacuate("node-a"), "/api/node/cordon");
  assert.deepEqual(later(t), ["branch /api/node/drain"]);
});

test("a review that would open after its page was left does not", async () => {
  const t = await onHost();
  t.run("ask = async () => true");
  await leaving(t, () => t.ctx.hostOsBootValidated("node-a", "6.1", "any"), "/api/node/kernel/boot-validated");
  assert.deepEqual(later(t), []);
  const o = await onHost();
  o.run("window.__nodePowerPlan = { node: 'node-a', action: 'reboot', drain_blockers: [{ id: 'a', can_remove: true, records: [] }] }");
  o.answers.branch["/api/node/orphans/remove"] = { removed: [] };
  await leaving(o, () => o.ctx.nodePowerRemoveOrphansConfirm(0, ""), "/api/node/orphans/remove");
  assert.deepEqual(later(o), []);
});

test("Monitoring left between its two requests saves both to its app's cluster", async () => {
  const t = at("/nodes");
  await t.load();
  t.run("go('workloads'); STATE.data.wl = [{ ns: 'lab', name: 'web', site: { id: 'home', self: true } }, { ns: 'lab', name: 'web', site: { id: 'branch', self: false } }]");
  await settle();
  t.clickRow("branch");
  t.els["#ans_go"] = { dataset: { ns: "lab", name: "web" } };
  t.run("outageFromForm = () => ({ restart: { after_min: 5, max: 3 } }); STATE.data.wl = [{ ns: 'lab', name: 'web', site: { id: 'home', self: true } }, { ns: 'lab', name: 'web', site: { id: 'branch', self: false } }]");
  await leaving(t, () => t.ctx.answerSave(), "/api/uptime/setting", "nodes");
  assert.deepEqual(later(t), ["branch /api/monitoring/actions"]);
});

test("a snapshot copy asked for as its page was left is removed on its own cluster", async () => {
  const t = await onHost();
  t.run("snapshotFilesReview = { namespace: 'lab', volume: 'v', snapshot: 's', review_token: 'r' }");
  await leaving(t, () => t.ctx.snapshotFilesStart(), "/api/snapshot-files/start");
  assert.deepEqual([...new Set(later(t))], ["branch /api/snapshot-files/close"]);
});

test("an upload left between two pieces sends the rest to the same cluster", async () => {
  const t = await onHost();
  t.ctx.FileReader = class { readAsDataURL(piece) { this.result = `data:,${piece.size}`; this.onload(); } };
  t.run("FM.open = true; FM.active = 0; FM.panes = [0, 1].map(() => ({ namespace: 'lab', pvc: 'media', path: '', listing: { entries: [] }, selected: new Set() }))");
  t.answers.branch["/api/files/upload"] = { token: "t", received: 3 * 1024 * 1024 };
  const file = { name: "a", size: 4 * 1024 * 1024, slice: (from, to) => ({ size: Math.min(to, 4 * 1024 * 1024) - from }) };
  await leaving(t, async () => { t.ctx.fmUpload(0, { files: [file], value: "" }); await settle(); t.answers.branch["/api/files/upload"] = { token: "t", received: 4 * 1024 * 1024 }; }, "/api/files/upload");
  const uploads = later(t).filter(x => x.endsWith("/upload"));
  assert.ok(uploads.length, "the rest was sent");
  assert.deepEqual([...new Set(uploads)], ["branch /api/files/upload"]);
});

test("what an action does next, without keeping its cluster, is refused once another is acted on", async () => {
  const t = await onHost();
  t.run("window.__opened = []; { const real = modal; modal = (...a) => { const r = real(...a); __opened.push(a[0]); return r; }; }");
  await leaving(t, () => t.ctx.lhSnapNow("vol-a", "media"), "/api/lh/snapshot");
  assert.deepEqual([...t.run("__opened")], [], "the snapshots of this cluster's volume of that name do not open");
  assert.deepEqual(t.where("/api/lh/snapshots"), []);
  assert.equal(await t.cordon(), "home", "and what a person does next is not refused");
  // A question asked then is answered with Cancel, and what does not leave its page goes on.
  const q = await onHost();
  let asked;
  await leaving(q, () => q.ctx.api("/api/longhorn/retry-plan", { method: "POST" }).then(async () => { asked = await q.ctx.ask("Sure?"); }), "/api/longhorn/retry-plan");
  assert.equal(asked, false);
  const s = await onHost();
  await s.ctx.lhSnapNow("vol-a", "media");
  assert.deepEqual([...new Set(s.where("/api/lh/snapshots"))], ["branch"]);
});

test("an action started here stays here when a linked host's page is opened meanwhile", async () => {
  const t = at("/nodes");
  await t.load();
  const send = t.ctx.fleetAction();
  t.clickRow("branch");
  t.ctx.nodeDetail("node-a");
  await settle();
  t.sent.length = 0;
  await send("/api/setup/hide", { method: "POST" });
  assert.deepEqual(t.sent.map(s => s.cluster), ["home"]);
  assert.equal(send.left(), true);
});

/* What the page's own toast() shows: its words and whether they are in red. */
const says = t => {
  const said = [], make = t.ctx.document.createElement;
  t.ctx.document.createElement = tag => { const el = make(tag); el.appendChild = child => { el.textContent += child.textContent === "×" ? "" : child.textContent; }; return el; };
  t.els["#toast"].appendChild = el => said.push([el.textContent, /\bbad\b/.test(el.className) ? "bad" : ""]);
  return said;
};
const DONE = /was sent and answered[^]*next step was not started/;

test("after a write that succeeded, the page says so, and not in red", async () => {
  // One action shows the refusal as its own error, the other leaves it to the page.
  for (const act of [t => t.ctx.lhSnapNow("vol-a", "media"), t => t.ctx.api("/api/lh/snapshot", { method: "POST" }).then(() => t.ctx.modal("Next", ""), () => {}).catch(() => {})]) {
    const t = await onHost(), said = says(t);
    await leaving(t, () => act(t), "/api/lh/snapshot");
    const about = said.filter(([m]) => /meanwhile/.test(m));
    assert.ok(about.length, "it is said");
    for (const [m, kind] of about) { assert.match(m, DONE); assert.equal(kind, ""); }
  }
  // A request that was refused is not said to have succeeded.
  const t = await onHost(), said = says(t), real = t.ctx.fetch;
  t.ctx.fetch = async (path, opts) => ({ ...await real(path, opts), ...(path === "/api/lh/snapshot" ? { ok: false, status: 409, json: async () => ({ error: "busy" }) } : {}) });
  await leaving(t, () => t.ctx.api("/api/lh/snapshot", { method: "POST" }).catch(() => t.ctx.modal("Why", "")).catch(() => {}), "/api/lh/snapshot");
  assert.deepEqual(said.map(([m, kind]) => [/^The request failed\./.test(m), kind]), [[true, "bad"]]);
});

test("a question that is not asked any more is said", async () => {
  const t = await onHost(), said = says(t);
  let answer;
  await leaving(t, () => t.ctx.api("/api/longhorn/retry-plan", { method: "POST" }).then(async () => { answer = await t.ctx.ask("Resume?"); }), "/api/longhorn/retry-plan");
  assert.equal(answer, false);
  assert.match(said.map(([m]) => m).join(), DONE);
});

test("the open page's own refresh after such an action is not refused", async () => {
  const t = await onHost(), said = says(t);
  let read;
  await leaving(t, () => t.ctx.api("/api/node/cordon", { method: "POST" }).then(() => { read = t.ctx.fleetOwnPage(() => t.ctx.api("/api/node?name=node-a")); return read; }), "/api/node/cordon");
  assert.equal((await read).os, "os-home", "the page now open reads its own");
  assert.deepEqual(said, []);
});

/* R8: a row's dialog that reads before it opens. */
test("a click elsewhere while a row's dialog is read: it does not open on another cluster", async () => {
  for (const slow of ["/api/quorum", "/api/node/impact", "/api/node/maintenance"]) for (const click of [PAGE, "home", "branch", null]) {
    const t = at("/nodes");
    await t.load();
    const said = says(t), real = t.ctx.fetch;
    let answer;
    const wait = new Promise(resolve => { answer = resolve; });
    t.ctx.fetch = async (path, opts) => { const reply = await real(path, opts); if (path.split("?")[0] === slow) await wait; return reply; };
    t.run("window.__opened = []; { const real = modal; modal = (...a) => { const r = real(...a); __opened.push(a[0] + ' ' + fleetHeld()); return r; }; }");
    t.clickRow("branch");
    const running = Promise.resolve(t.ctx.nodeActions("node-a")).catch(() => {});
    await settle();
    if (click === PAGE) t.click(PAGE); else if (click) t.clickRow(click);
    answer();
    await running;
    await settle();
    const opened = [...t.run("__opened")], name = `${slow}, then a click on ${click === PAGE ? "the title" : click || "nothing"}`;
    if (click === "branch" || !click) {
      assert.deepEqual(opened, ["Host actions · node-a branch"], name);
      assert.deepEqual(said, [], name);
    } else {
      assert.deepEqual(opened, [], name);
      // A row chosen instead opens its own dialog: nothing more is said.
      assert.deepEqual(said, click === PAGE ? [["The earlier choice was not opened, because something else was clicked before it was read.", ""]] : [], name);
      assert.deepEqual([...new Set(t.sent.filter(s => /^\/api\/(quorum|node\/)/.test(s.bare)).map(s => s.cluster))], ["branch"], name);
    }
  }
});

/* Two rows chosen quickly: the second answer comes before the browser has ended the first refusal (its timer). */
test("a row chosen after another opens its dialog, however close together the two are answered", async () => {
  for (const [first, second] of [["branch", "home"], ["home", "branch"]]) for (const order of [[first, second], [second, first]]) {
    const t = at("/nodes");
    await t.load();
    const said = says(t), real = t.ctx.fetch, later = t.ctx.setTimeout, held = [], answer = {}, wait = {};
    for (const id of [first, second]) wait[id] = new Promise(resolve => { answer[id] = resolve; });
    t.ctx.fetch = async (path, opts) => { const reply = await real(path, opts); if (path === "/api/quorum") await wait[opts?.headers?.["X-Homestead-Cluster"] || "home"]; return reply; };
    t.run("window.__opened = []; { const real = modal; modal = (...a) => { const r = real(...a); __opened.push(fleetHeld() || 'home'); return r; }; }");
    const running = [first, second].map(id => { t.clickRow(id); return Promise.resolve(t.ctx.nodeActions("node-a")).catch(() => {}); });
    await settle();
    t.ctx.setTimeout = (fn, ms) => (ms ? later(fn, ms) : held.push(fn));
    for (const id of order) { answer[id](); await settle(); }
    held.splice(0).forEach(fn => fn());
    await Promise.all(running);
    assert.deepEqual([...t.run("__opened")], [second], `${first}, then ${second}; answered ${order.join(", ")}`);
    assert.deepEqual(said, []);
  }
});

test("a tapped notification answers an open question with Cancel before it opens its job", () => {
  const t = at("/nodes"), order = [], handlers = {};
  Object.assign(t.ctx, { askCancel: () => order.push("cancel"), openOperation: href => order.push(href), navigator: { serviceWorker: { addEventListener: (kind, fn) => { handlers[kind] = fn; } } } });
  t.run('if ("serviceWorker" in navigator) {' + between(fs.readFileSync("web/js/pwa.js", "utf8"), 'if ("serviceWorker" in navigator) {', "/* The number on the app icon").slice('if ("serviceWorker" in navigator) {'.length));
  handlers.message({ data: { type: "homestead-open", href: "/?job=1" } });
  assert.deepEqual(order, ["cancel", "/?job=1"]);
});

test("Monitoring saves the restart settings that were in its form, whatever is open by then", async () => {
  for (const [save, path, button, rows] of [["answerSave", "/api/uptime/setting", "#ans_go", "wl"], ["vmMonitorSave", "/api/vms/monitoring", "#vm_mon_go", "vms"]]) {
    const t = at("/nodes"), real = t.ctx.fetch;
    await t.load();
    t.run(`STATE.data.${rows} = [{ ns: 'lab', name: 'web' }]`);
    t.els[button] = { dataset: { ns: "lab", name: "web" } };
    Object.assign(t.els, { "#oa_restart": { checked: true }, "#oa_after": { value: "5" }, "#oa_max": { value: "3" } });
    t.ctx.fetch = async (url, opts) => { if (url === path) ["#oa_restart", "#oa_after", "#oa_max"].forEach(id => { delete t.els[id]; }); return real(url, opts); };
    await t.ctx[save]();
    assert.deepEqual(t.sent.filter(s => s.bare === "/api/monitoring/actions").map(s => s.body.actions), [{ restart: { after_min: 5, max: 3 } }], save);
  }
});

test("Back twice from an unsaved dashboard: the address is the page shown, or the dashboard's", async () => {
  for (const discard of [true, false]) {
    const t = at("/nodes");
    await t.load();
    t.run("go('workloads')"); t.run("go('dash')");
    await settle();
    t.run(`window.__answers = []; Object.assign(Dashboard, { editing: () => STATE.view === "dash", leave: () => new Promise(done => __answers.push(done)) });
      window.askCancel = () => __answers.splice(0).forEach(done => done(false));`);
    await t.back();
    await t.back();
    t.run(`__answers.splice(0).forEach(done => done(${discard}))`);
    await settle();
    assert.deepEqual([t.run("STATE.view"), t.location.pathname], discard ? ["nodes", "/nodes"] : ["dash", "/"]);
  }
});

/* One await per request, so the page can change between any two of them. */
test("an action of several writes says whose they all are", () => {
  const KNOWN = {
    Dashboard: "a whole module: its layout is saved with one write",
    Timeline: "a whole module: each of its actions sends one write",
    dismissCompletedOperations: "Jobs are this cluster's: each request is marked home",
    volumeRetryControl: "a plan, a question and one write: the question is not asked once the cluster changed",
  };
  const found = [];
  for (const file of fs.readdirSync("web/js").filter(f => f.endsWith(".js") && !f.startsWith("demo"))) {
    const lines = fs.readFileSync(`web/js/${file}`, "utf8").split("\n");
    const starts = lines.flatMap((line, i) => (/^(window\.\w+ ?= |(async )?function |(const|let|var) \w+ ?= )/.test(line) ? [i] : [])).concat(lines.length);
    starts.slice(0, -1).forEach((from, i) => {
      const code = lines.slice(from, starts[i + 1]).join("\n");
      const calls = code.split(/(?=await (?:api|fmPost)\()/).slice(1).filter(c => /^await fmPost/.test(c) || /method: ?["'](POST|PUT|DELETE)/.test(c.slice(0, 260)));
      const looped = calls.length && /\n( +)(?:for|while) \([^\n]*\{\n(?:\1 [^\n]*\n)*?\1 [^\n]*await (?:api|fmPost)\([^\n]*(?:\n[^\n]*)?POST/.test(code);
      // A shared review's preview and its send are two clicks (UI.reviewFlow).
      if ((calls.length > 1 || looped) && !/UI\.reviewFlow\(/.test(code) && !/fleetAction|headers = fmHeaders/.test(code)) found.push(lines[from].match(/(\w+) ?=|function (\w+)/).slice(1).find(Boolean));
    });
  }
  assert.deepEqual(found.sort(), Object.keys(KNOWN).sort(), "start it with fleetAction() (docs/multi-cluster.md), or say here why it needs none");
});
