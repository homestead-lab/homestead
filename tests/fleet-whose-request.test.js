"use strict";

/* Whose a request is (#1905). While a linked cluster's row is held, what opens
   from the row asks that cluster, and what the page reads for itself asks the
   cluster signed in to. The page's own reads say so with { home: true }; one
   that does not is found here, by running every page such a row can be on. */
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs");
const { linkedWorld, settle, PAGES } = require("./helpers/linked-world");

const LISTS = { "/api/workloads": [{ ns: "lab", name: "web", pods: [], nodes: [], hardware: ["radio"] }], "/api/vms": [], "/api/nodes": [{ name: "node-a", status: "Ready", roles: [] }],
  "/api/volumes": [{ name: "pv-1", pvc_name: "web-data", namespace: "lab", state: "attached", size_gb: 1, replicas: [], rebuild: { progress: 40 } }], "/api/flow": { workloads: [], volumes: [], nodes: [], vips: [], jobs: [] }, "/api/volumes/old-copies": [], "/api/volumes/other": [], "/api/hardware/features": [] };
const world = (view, extra = {}) => linkedWorld(view, {
  home: { ...LISTS, "/api/uptime": { apps: { "lab/web": { state: "up" } } }, "/api/alerts": { active: [], health: { state: "ok" } }, "/api/operations": [{ id: "home-job" }] },
  branch: { ...LISTS, "/api/uptime": { apps: { "lab/web": { state: "down" } } }, "/api/alerts": { active: [], health: { state: "bad" } }, "/api/operations": [{ id: "branch-job" }] }, ...extra });
const HINT = "a page's own read needs { home: true } (docs/multi-cluster.md, \"In the browser\")";
const toBranch = t => [...new Set(t.sent.filter(s => s.cluster === "branch" && !s.byCaller).map(s => `${s.method} ${s.path}`))];

for (const view of Object.keys(PAGES)) for (const open of [false, true]) {
  test(`${view}: its refresh asks this cluster while a linked row is held${open ? ", with a dialog open" : ""}`, async () => {
    const t = world(view);
    t.clickRow();
    if (open) t.openDialog();
    await t.run("refresh(true)");
    await settle();
    // What the page then follows, such as a volume being rebuilt.
    t.tick();
    await settle();
    if (view === "storage") assert.equal(t.where("/api/fleet/all/volumes").length, 2, "the volume's progress was read again");
    assert.deepEqual(toBranch(t), [], HINT);
    assert.ok(t.sent.length >= 2, "the page read something");
    assert.ok(t.sent.some(s => s.bare.startsWith("/api/fleet/all/")), "its list still comes from every cluster");
  });
}

test("the tab coming back with a linked row's dialog open updates the page from this cluster", async () => {
  const t = world("workloads");
  t.run("startLoop()");
  t.clickRow();
  t.openDialog();
  t.sent.length = 0;
  t.shown.forEach(fn => fn());
  await settle();
  assert.ok(t.where("/api/uptime").length, "the page read its monitoring");
  assert.deepEqual(toBranch(t), [], HINT);
  assert.equal(t.run("STATE.data.uptime.apps['lab/web'].state"), "up", "an app here is not shown down because one there is");
});

test("the checks that run behind every page ask this cluster while a linked row is held", async () => {
  for (const open of [false, true]) {
    const t = world("workloads");
    t.clickRow();
    if (open) t.openDialog();
    for (const check of ["refreshOperations()", "refreshPwaAlerts(true)", "Timeline.markSeen(Date.now() + 1e9)", "loadPlatform(true)", "loadHealthSettings(true)", "loadImageUpdates(true)", "refreshAfterRollout()"]) {
      const before = t.sent.length;
      t.run(check);
      await settle();
      assert.ok(t.sent.length > before, `${check} asked something`);
    }
    assert.deepEqual(toBranch(t), [], HINT);
    assert.deepEqual(t.run("STATE.data.operations.map(o => o.id)").join(), "home-job");
  }
});

/* What opens from a linked row, or is part of a linked host's own page. */
const QUORUM = { members: ["node-b", "node-c", "node-d"], ready: ["node-b", "node-c", "node-d"], total: 3, quorum_needs: 2, can_lose: 1, power_enabled: true };
const feature = id => ({ id, name: `${id} device`, label: id, host_path: `/dev/${id}`, container_path: `/dev/${id}` });
const events = msg => ({ events: [{ ns: "lab", obj: "web", reason: "BackOff", msg, type: "Warning", time: 1 }] });
const disk = model => ({ device: "sdb", path: "/dev/sdb", model, size_gb: 1000, role: "unused", longhorn: [], mounts: [] });
const TWO = {
  home: { "/api/quorum": { ...QUORUM, members: ["node-a"], ready: ["node-a"], total: 1, power_enabled: false }, "/api/node/impact": { workloads: [], stranded: [] },
    "/api/hardware/features": [feature("radio")], "/api/events": events("here"), "/api/nodes/uptime": { nodes: {} },
    "/api/disks": { nodes: { "node-a": [disk("HERE")] }, node_tags: {}, disk_tags: ["here"], all_node_tags: ["here"] } },
  branch: { "/api/quorum": QUORUM, "/api/node/impact": { workloads: [], stranded: [] }, "/api/hardware/features": [feature("radio"), feature("camera")], "/api/events": events("there"),
    "/api/nodes/uptime": { nodes: { "node-a": { windows: { day: 99.9 }, days: [], outages: [], reboots: [] } } },
    "/api/disks": { nodes: { "node-a": [disk("THERE")] }, node_tags: {}, disk_tags: ["there"], all_node_tags: ["there"] } } };
const hostPage = () => {
  const t = linkedWorld("nodes", { home: { ...TWO.home }, branch: { ...TWO.branch } }, { ids: ["nodeDisks", "nodeUptime", "tg_text", "tg_save"] });
  t.clickRow();
  t.location.href = "https://homestead.example.com/nodes?node=node-a&cluster=branch";
  t.location.search = "?node=node-a&cluster=branch";
  return t;
};
const only = (t, bare) => assert.deepEqual([...new Set(t.where(bare))], ["branch"], bare);

test("Host actions on a linked host shows that cluster's votes and power control", async () => {
  const t = hostPage();
  await t.ctx.nodeActions("node-a");
  await settle();
  only(t, "/api/quorum");
  assert.match(t.text(), /Restart host…/);
  assert.doesNotMatch(t.text(), /Power control is off|This is the only host/);
});

test("a linked host's page reads its disks, tags and uptime from its own cluster", async () => {
  const t = hostPage();
  await t.ctx.nodeDisksPaint("node-a");
  await t.ctx.nodeUptimePaint({ name: "node-a", status: "Ready" });
  await t.ctx.nodeTags("node-a", []);
  only(t, "/api/disks");
  only(t, "/api/nodes/uptime");
  assert.match(t.text("nodeDisks"), /THERE/);
  assert.doesNotMatch(t.text("nodeUptime"), /No measurements yet/);
  assert.match(t.text(), /there/);
});

test("Hardware on a linked host offers that cluster's features, and this cluster keeps its own list", async () => {
  const t = hostPage();
  await t.run("loadHardwareFeatures(false, { home: true })");
  await t.run("loadHardwareFeatures()");
  t.ctx.hardwareEdit({ name: "node-a", hardware: { radio: true, camera: true } });
  assert.match(t.text(), /radio device/);
  assert.match(t.text(), /camera device/, "a feature only that cluster has is shown, so saving does not turn it off unseen");
  assert.deepEqual(t.where("/api/hardware/features"), ["home", "branch"]);
  assert.equal(t.run("STATE.data.hardwareFeatures.length"), 1);
  // Held or not, a row is drawn with its own cluster's names.
  assert.equal(t.run('hardwareFeatures({ id: "home", self: true }).length'), 1);
  assert.equal(t.run('hardwareFeatures({ id: "branch", self: false }).length'), 2);
});

test("a linked app's Activity tab reads its own cluster's events", async () => {
  const t = linkedWorld("workloads", TWO);
  t.clickRow();
  assert.equal((await t.run("clusterEventsRead()")).events[0].msg, "there");
});

test("a job opened from a linked row is that cluster's; from the job tray it is this one's", async () => {
  const jobs = id => ({ "/api/operations": [{ id, title: id, status: "running", kind: "x", history: [] }], "/api/operations/log": { id, status: "running", message: `says ${id}`, history: [], sources: [] } });
  const t = linkedWorld("nodes", { home: jobs("home-job"), branch: jobs("branch-job") }, { ids: ["oplogState", "oplogFollow", "oplogBody"] });
  await t.run("refreshOperations()");
  t.clickRow();
  t.openDialog();
  await t.ctx.openJob("branch-job");
  await settle();
  only(t, "/api/operations/log");
  assert.ok(t.sent.some(s => s.path === "/api/operations/log?id=branch-job"));
  // Jobs, with Cancel and Dismiss, lists this cluster's: it is not what a linked row opens.
  assert.match(t.els["#mtitle"].textContent + t.text("mtitle"), /^Log/);
  t.click({ closest: s => (s.includes("#jobTray") ? {} : null) });
  t.sent.length = 0;
  await t.ctx.openJob("home-job");
  await t.run('api("/api/operations/dismiss", { method: "POST", body: JSON.stringify({ id: "home-job" }) })');
  assert.match(t.els["#mtitle"].textContent + t.text("mtitle"), /^Jobs/);
  assert.deepEqual(toBranch(t), []);
});

test("the bell and the job tray act here on a linked host's page, and the page keeps its cluster", async () => {
  for (const place of ["#bell", "#jobTray"]) {
    const t = hostPage(), on = where => ({ closest: s => (s.split(", ").includes(where) ? {} : null) });
    t.click(on(place));
    assert.equal(t.run("fleetHeld()"), "", `${place} is this cluster's`);
    t.click(on("#modal"));
    assert.equal(t.run("fleetHeld()"), "", "and so is the dialog it opened");
    t.sent.length = 0;
    await t.run("refresh(true)").catch(() => {});
    assert.deepEqual([...new Set(t.where("/api/node"))], ["branch"], "the page refreshes from its own cluster meanwhile");
    assert.equal(t.run("fleetHeld()"), "");
    t.click(on(".main"));
    assert.equal(t.run("fleetHeld()"), "branch", "the page's own buttons act on its cluster");
    // What leads from there to a page is this cluster's page.
    t.click(on(place));
    t.run("fleetLetGo()");
    t.location.search = "";
    t.click(on(".main"));
    assert.equal(t.run("fleetHeld()"), "");
  }
});

const bell = { closest: s => (s.split(", ").includes("#bell") ? {} : null) }, inPage = { closest: s => (s.split(", ").includes(".main") ? {} : null) };
test("what a linked host's page draws later is its own cluster's, with the bell open over it", async () => {
  const t = hostPage();
  t.click(bell);
  t.run(`disksRepaint("node-a")`);
  await settle();
  assert.match(t.text("nodeDisks"), /THERE/);
  assert.deepEqual([...new Set(t.where("/api/disks"))], ["branch"]);
  assert.equal(t.run("fleetHeld()"), "", "and the bell is still this cluster's");
  // The whole page, with the bell opened while its first read is on the way.
  const late = hostPage();
  late.run("nodePageDraw = (n, name) => { window.__drawn = fleetHeld(); nodeDisksPaint(name); nodeUptimePaint(n); nodeDevicesPaint(name); }");
  late.ctx.document.getElementById("nodeDisks");
  const page = late.ctx.nodePage("node-a");
  late.click(bell);
  await page;
  await settle();
  assert.equal(late.run("window.__drawn"), "branch");
  for (const path of ["/api/node", "/api/disks", "/api/nodes/uptime"]) only(late, path);
  assert.equal(late.run("fleetHeld()"), "");
});

test("the devices read with the bell open are kept as this cluster's, not the linked host's", () => {
  const t = hostPage();
  assert.equal(t.run('ptKey("node-a")'), '["branch","node-a"]');
  t.click(bell);
  assert.equal(t.run('ptKey("node-a")'), '["","node-a"]');
});

/* A job's action of several requests, with a click in the linked host's page between two of them. */
const between2 = (t, path) => { const real = t.ctx.fetch; let done = false;
  t.ctx.fetch = async (url, opts) => { const answer = await real(url, opts); if (!done && url === path) { done = true; t.click(inPage); assert.equal(t.run("fleetHeld()"), "branch"); } return answer; }; };
const PLAN = { id: "j", title: "job", can: true, mode: "stop", undo: [], keeps: [], options: [], action: "Cancel", progress: 0 };
const jobPage = (extra = {}) => { const t = hostPage(); Object.assign(t.answers.home, { "/api/operations/cancel-plan": PLAN, ...extra }); Object.assign(t.answers.branch, { "/api/operations/cancel-plan": PLAN, ...extra }); return t; };
const posts = t => t.sent.filter(s => s.method === "POST").map(s => `${s.cluster} ${s.path}`);

test("a job cancelled from the bell is cancelled here, also when the page is clicked before the plan answers", async () => {
  const t = jobPage();
  t.click(bell);
  between2(t, "/api/operations/cancel-plan");
  await t.ctx.cancelOperation("j");
  await t.ctx.cancelOperationGo("j");
  assert.deepEqual(posts(t), ["home /api/operations/cancel-plan", "home /api/operations/cancel"]);
});

test("a linked host's own job is cancelled on its cluster", async () => {
  const t = jobPage();
  await t.ctx.cancelOperation("j");
  t.click(bell);
  await t.ctx.cancelOperationGo("j");
  assert.deepEqual(posts(t), ["branch /api/operations/cancel-plan", "branch /api/operations/cancel"]);
});

test("a cancel that is an image rollback opens only while the cluster is still the job's", async () => {
  for (const moved of [false, true]) {
    const t = jobPage({ "/api/operations/cancel-plan": { ...PLAN, image_review: { ns: "lab", name: "web" } } });
    t.run("window.__rolled = 0; imageRollback = () => { window.__rolled++; }");
    t.click(bell);
    if (moved) between2(t, "/api/operations/cancel-plan");
    await t.ctx.cancelOperation("j");
    assert.equal(t.run("window.__rolled"), moved ? 0 : 1);
  }
});

test("Clear finished dismisses every job here, also when the page is clicked between two", async () => {
  const t = jobPage();
  t.run("STATE.data.operations = ['a', 'b', 'c'].map(id => ({ id, status: 'succeeded' }))");
  t.click(bell);
  between2(t, "/api/operations/dismiss");
  await t.ctx.dismissCompletedOperations();
  assert.deepEqual(posts(t), Array(3).fill("home /api/operations/dismiss"));
});

test("Clear in the job tray, and Dismiss on one job, are this cluster's while a linked host's page is open", async () => {
  const t = jobPage();
  assert.equal(t.run("fleetHeld()"), "branch");
  await t.ctx.dismissFinishedOperations();
  await t.ctx.dismissOperation("a");
  assert.deepEqual(posts(t), Array(2).fill("home /api/operations/dismiss"));
});

test("disks read while the hold ends are still shown", async () => {
  const t = hostPage(), painting = t.ctx.nodeDisksPaint("node-a");
  t.click({ closest: () => null });
  await painting;
  assert.match(t.text("nodeDisks"), /THERE/);
});

test("a list a dialog reads is one cluster's: the row's, or this one's without a row", async () => {
  const lists = { home: { "/api/workloads": [{ ns: "lab", name: "here" }], "/api/volumes": [{ name: "v1", pvc_name: "here" }] },
    branch: { "/api/workloads": [{ ns: "lab", name: "there" }], "/api/volumes": [{ name: "v2", pvc_name: "there" }] } };
  const t = linkedWorld("workloads", lists);
  await t.ctx.wlFailover();
  await settle();
  assert.match(t.text(), /here/);
  assert.doesNotMatch(t.text(), /there/, "If a host fails saves to this cluster, so it lists this one's apps");
  const u = linkedWorld("storage", lists);
  u.clickRow();
  u.openDialog();
  assert.deepEqual((await u.run('fmGet("/api/volumes")')).map(v => v.pvc_name).join(), "there");
});

test("an answer kept for reuse is not used for another cluster", async () => {
  const t = linkedWorld("nodes", TWO);
  await t.run("loadDisks()");
  t.clickRow();
  assert.equal(t.run("STATE.data.disks"), null, "this cluster's disks are not the row's");
  assert.match(JSON.stringify(await t.run("loadDisks()")), /THERE/);
  await t.run("loadDisks()");
  assert.deepEqual(t.where("/api/disks"), ["home", "branch"], "within one cluster it is reused");
  t.clickRow("home");
  assert.match(JSON.stringify(await t.run("loadDisks()")), /HERE/);
  t.clickRow();
  await t.run('api("/api/vm/create-options").then(o => { window.__vmCreateOptions = o; })');
  assert.ok(t.run("window.__vmCreateOptions"));
  t.clickRow("home");
  assert.equal(t.run("window.__vmCreateOptions"), null);
});

test("with one cluster, or in the view of one, no request names a cluster and none carries the mark", async () => {
  for (const mode of [{ linked: false }, { all: false }]) {
    const t = linkedWorld("workloads", { home: LISTS }, mode);
    await t.run("refresh(true)");
    await t.run('api("/api/quorum")');
    await settle();
    assert.ok(t.sent.length >= 3);
    for (const s of t.sent) {
      assert.equal(s.named, "", s.path);
      assert.equal("home" in s.opts, false, s.path);
      assert.doesNotMatch(s.path, /^\/api\/fleet\/all/);
    }
  }
});

test("a request that names its cluster goes there, marked or not", () => {
  const t = linkedWorld("nodes");
  t.clickRow();
  const route = opts => { t.ctx.__opts = opts; return t.run('JSON.stringify(fleetRoute("/api/nodes/uptime", __opts))'); };
  const named = { path: "/api/nodes/uptime", opts: { headers: { "X-Homestead-Cluster": "third" } } };
  assert.deepEqual(JSON.parse(route({ headers: { "X-Homestead-Cluster": "third" } })), named);
  assert.deepEqual(JSON.parse(route({ home: true, headers: { "X-Homestead-Cluster": "third" } })), named);
});

/* The other mistake: a row's read marked as the page's. Every marked read is
   listed, so a new one is a choice made here. */
const MARKED = [
  // The five pages' lists, and what they draw beside them. Volumes and the search pass the path on.
  "/api/workloads", "/api/vms", "/api/nodes", "/api/volumes", "/api/flow", "views-storage-volumes.js: path", "app.js: path",
  "/api/uptime", "/api/image-updates", "/api/gitops", "/api/storage/leftovers", "/api/nodes/restart-ready", "/api/nodes/uptime",
  // What runs behind every page, and what is kept for the whole app.
  "/api/alerts", "/api/operations", "/api/operations/log", "/api/operations/dismiss", "/api/timeline/seen", "/api/platform", "/api/settings", "/api/image-updates/scan-progress", "/api/appstore",
  // An action of several requests, started on this cluster (fleetAction).
  "fleet.js: path",
];
test("only what a page, or a check behind it, reads for itself carries the mark", () => {
  const marked = new Set();
  for (const file of fs.readdirSync("web/js").filter(f => f.endsWith(".js") && !f.startsWith("demo"))) {
    const code = fs.readFileSync(`web/js/${file}`, "utf8");
    // From each mark back to the api( it is in: the last one before it.
    for (const before of code.split(/home: ?true/).slice(0, -1)) {
      const call = before.split(/\b(?:api|mustRead)\(/).pop();
      const path = call.match(/^["'`](\/api\/[^"'`?$]*)/)?.[1] || (/^path,/.test(call) ? `${file}: path` : "");
      if (path) marked.add(path);
    }
  }
  assert.deepEqual([...marked].sort(), [...MARKED].sort(),
    "a path with { home: true } belongs in MARKED if the page reads it for itself; a read about a row has no mark (docs/multi-cluster.md)");
});
