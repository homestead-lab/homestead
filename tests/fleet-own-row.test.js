"use strict";

/* Two clusters can each have an app, a VM or a host of one name (#1906). A
   dialog opened from a row shows and changes that row's, whichever of the two
   comes first in the page's list. */
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs");
const between = require("./helpers/between");
const { linkedWorld, settle, HOME, BRANCH } = require("./helpers/linked-world");

const app = (whose, extra = {}) => ({ ns: "lab", name: "web", images: ["web:1"], ports: [{ port: whose === "home" ? 8080 : 9090, name: `${whose}-port`, primary: true }], group: `${whose}-group`,
  pods: [{ name: `web-${whose}`, phase: "Running", node: "node-a", containers: [{ name: `c-${whose}`, kind: "app" }] }], nodes: ["node-a"],
  update_mode: whose === "home" ? "manual" : "auto", schedule: { stop: whose === "home" ? "01:11" : "02:22", start: "", days: [0], tz: "" }, answer_check: whose === "home" ? "" : "off",
  icon: whose === "home" ? "" : "logo", cpu: whose === "home" ? 1 : 2, mem_mb: whose === "home" ? 111 : 222, ...extra });
const machine = whose => ({ ns: "lab", name: "db", status: "Running", disks: [{ kind: "disk", claim: `db-${whose}` }], filling: [], schedule: { stop: whose === "home" ? "03:33" : "04:44", start: "", days: [1], tz: "" },
  display: whose === "home" ? "virtual" : "gpu", monitoring: whose === "home" ? "" : "off", os_logo: whose });
const host = (whose, name, extra = {}) => ({ name, status: "Ready", schedulable: true, roles: ["worker"], disks: [], ...extra });
const QUORUM = { members: ["m1"], ready: ["m1"], total: 3, quorum_needs: 2, can_lose: 1, power_enabled: true };
const of = whose => ({
  "/api/workloads": [app(whose)], "/api/vms": [machine(whose)],
  "/api/nodes": whose === "home" ? [host(whose, "node-a"), host(whose, "home-only")] : [host(whose, "node-a", { schedulable: false }), host(whose, "branch-only")],
  "/api/network": { services: [{ name: `svc-${whose}`, namespace: "lab", targets: ["web"], external_ips: [], ports: [] }] },
  "/api/volumes": [{ name: `pv-${whose}`, pvc_name: `web-${whose}-data`, namespace: "lab", attached: ["web"] }, { name: "pv-x", pvc_name: "elsewhere-data", namespace: "other", attached: ["web"] }],
  "/api/quorum": QUORUM, "/api/node/impact": { workloads: [], stranded: [] }, "/api/node/maintenance": { declared: null },
  "/api/platform": { distribution: whose === "home" ? "harvester" : "k3s", harvester: whose === "home" }, "/api/move/plan": { candidates: [] }, "/api/hardware/features": [] });

// The page's lists as the view of all clusters has them, in either order; `vols` is what the Volumes page leaves.
function world(view, first = "home", extra = {}) {
  const t = linkedWorld(view, { home: { ...of("home"), ...extra.home }, branch: { ...of("branch"), ...extra.branch } }, { ids: ["mv_unpin", "mv_pin", "sc_next", "sc_last", "ls_q", "consolePod"] });
  const both = path => { const parts = [of("home")[path].map(r => ({ ...r, site: HOME })), of("branch")[path].map(r => ({ ...r, site: BRANCH }))]; return (first === "home" ? parts : parts.reverse()).flat(); };
  t.ctx.__lists = { wl: both("/api/workloads"), vms: both("/api/vms"), nodes: both("/api/nodes"), vols: both("/api/volumes") };
  t.run("Object.assign(STATE.data, __lists); STATE.platform = { distribution: 'harvester', harvester: true, longhorn: true, kubevirt: true }");
  t.sent.length = 0;
  return t;
}
const html = t => String(t.els["#mbody"].innerHTML);

/* Each: the page, what opens the dialog, what it must show for each cluster. */
const DIALOGS = {
  "Delete app": ["workloads", t => t.ctx.wlDelete("lab", "web"), { home: [/svc-home/, /web-home-data/], branch: [/svc-branch/, /web-branch-data/] }],
  "Delete VM": ["vms", t => t.ctx.vmDelete("lab", "db"), { home: /db-home/, branch: /db-branch/ }],
  "an app's schedule": ["workloads", t => t.ctx.wlSchedule("lab", "web"), { home: /value="01:11"/, branch: /value="02:22"/ }],
  "a VM's schedule": ["vms", t => t.ctx.vmSchedule("lab", "db"), { home: /value="03:33"/, branch: /value="04:44"/ }],
  "Move a VM": ["vms", t => t.ctx.vmMove("lab", "db"), { home: /value="home-only"/, branch: /value="branch-only"/ }],
  "an app's Monitoring": ["workloads", t => t.ctx.wlMonitoring("lab", "web"), { home: /value="auto" checked/, branch: /value="off" checked/ }],
  "a VM's Monitoring": ["vms", t => t.ctx.vmMonitoring("lab", "db"), { home: /value="auto" checked/, branch: /value="off" checked/ }],
  "Updates": ["workloads", t => t.ctx.wlUpdateMode("lab", "web"), { home: /value="manual" checked/, branch: /value="auto" checked/ }],
  "Group": ["workloads", t => t.ctx.wlGroup("lab", "web"), { home: /value="home-group"/, branch: /value="branch-group"/ }],
  "Main port": ["workloads", t => t.ctx.wlPrimaryPort("lab", "web"), { home: /home-port/, branch: /branch-port/ }],
  "Console": ["workloads", t => t.ctx.wlConsole("lab", "web"), { home: /web-home/, branch: /web-branch/ }],
};
for (const [name, [view, open, shows]] of Object.entries(DIALOGS)) {
  test(`${name}: the row's own, whichever cluster is first in the list`, async () => {
    for (const first of ["home", "branch"]) for (const whose of ["home", "branch"]) {
      const t = world(view, first);
      t.clickRow(whose);
      await open(t);
      await settle();
      for (const own of [shows[whose]].flat()) assert.match(html(t), own, `${whose}'s row, ${first} first`);
      for (const other of [shows[whose === "home" ? "branch" : "home"]].flat()) assert.doesNotMatch(html(t), other, `${whose}'s row, ${first} first`);
    }
  });
}

test("Delete VM offers nothing while its disks are unread, or when the VM is gone", async () => {
  const gone = world("vms", "home", { branch: { "/api/vms": [] } });
  gone.clickRow("branch");
  await gone.ctx.vmDelete("lab", "db");
  assert.match(gone.text(), /no longer listed/);
  assert.doesNotMatch(html(gone), /vd_go|vd_disks/);
  const t = world("vms");
  t.clickRow("branch");
  const real = t.ctx.fetch;
  t.ctx.fetch = async (path, opts) => (path === "/api/vms" ? { ok: false, status: 503, statusText: "Service Unavailable", headers: { get: () => null }, json: async () => ({ error: "busy" }), text: async () => "" } : real(path, opts));
  await t.ctx.vmDelete("lab", "db");
  assert.match(t.text(), /could not read the VM(&#39;|')s disks/);
  assert.doesNotMatch(html(t), /vd_go|vd_disks/);
});

test("both delete dialogs read their lists when they open, not the page's", async () => {
  const t = world("workloads");
  t.run("STATE.data.vols = [{ name: 'stale', pvc_name: 'stale', namespace: 'lab', attached: ['web'] }]");
  await t.ctx.wlDelete("lab", "web");
  assert.doesNotMatch(html(t), /stale/);
  assert.doesNotMatch(html(t), /elsewhere-data/, "an app of the same name in another namespace keeps its volume out of this");
  await t.ctx.vmDelete("lab", "db");
  assert.deepEqual(t.sent.map(s => s.path).sort(), ["/api/network", "/api/vms", "/api/volumes"]);
});

test("Host actions shows the held host's own cordon, and the server offer by its own cluster", async () => {
  for (const first of ["home", "branch"]) {
    const t = world("nodes", first);
    t.clickRow("branch");
    await t.ctx.nodeActions("node-a");
    assert.match(t.text(), /Uncordon host/, `${first} first`);
    assert.match(t.text(), /Make this a server/, "that cluster is k3s, this one is Harvester");
    t.clickRow("home");
    await t.ctx.nodeActions("node-a");
    assert.match(t.text(), /Cordon host/);
    assert.doesNotMatch(t.text(), /Uncordon host|Make this a server/);
  }
});

test("moving apps off a linked host offers that cluster's hosts", async () => {
  for (const first of ["home", "branch"]) {
    const t = world("nodes", first, { branch: { "/api/move/plan": {} } });
    t.clickRow("branch");
    t.run("nodePick('node-a', 'lab/web', true); window.__to = null; moveSeveral = (ids, to) => { window.__to = to; }");
    t.ctx.nodeMoveSelected("node-a");
    assert.equal(t.run("window.__to"), "branch-only");
  }
  // Without the Hosts page read before, that cluster's are read beside this one's.
  const t = world("nodes");
  t.run("STATE.data.nodes = STATE.data.nodes.filter(n => n.site.self)");
  t.clickRow("branch");
  await t.ctx.moveSeveral();
  assert.deepEqual(t.run("fleetRows(STATE.data.nodes).map(n => n.name).join()"), "node-a,branch-only");
  t.clickRow("home");
  assert.deepEqual(t.run("fleetRows(STATE.data.nodes).map(n => n.name).join()"), "node-a,home-only");
});

test("hosts a linked row's dialog read are kept as that cluster's", async () => {
  const t = world("workloads");
  t.run("STATE.data.nodes = [{ name: 'home-only', hardware: { radio: true } }]; STATE.data.hardwareFeatures = [{ id: 'radio', name: 'Radio' }]");
  t.clickRow("branch");
  t.run("STATE.data.linkedHardware = { branch: [{ id: 'radio', name: 'Radio' }] }; fleetKeepNodes([{ name: 'branch-only', hardware: { radio: true } }])");
  assert.match(t.run("hardwareChoices('hw')"), /1 host: branch-only/);
  t.clickRow("home");
  assert.match(t.run("hardwareChoices('hw')"), /1 host: home-only/);
  // With only the linked cluster's read, this one's are the Dashboard's.
  const nodes = t.run("STATE.data.nodes");
  t.run("STATE.data.nodes = STATE.data.nodes.filter(n => n.site); STATE.data.ov = { nodes: [{ name: 'home-only', hardware: { radio: true } }] }");
  assert.match(t.run("hardwareChoices('hw')"), /1 host: home-only/);
  t.ctx.__nodes = nodes;
  t.run("STATE.data.nodes = __nodes");
  // The search says whose each is.
  assert.deepEqual(t.run("HomesteadSearch.hits('only', { nodes: STATE.data.nodes }).map(h => h.open.cluster || '').join()"), "branch,");
});

test("Move asks with the row's own size", async () => {
  for (const first of ["home", "branch"]) {
    const t = world("workloads", first);
    t.clickRow("branch");
    await t.ctx.moveWorkload("web", "lab");
    const asked = new URL(t.sent.find(s => s.bare === "/api/move/plan").path, "https://h").searchParams;
    assert.equal(asked.get("mem"), "222", `${first} first`);
  }
});

test("saving Updates marks the row it was opened from", async () => {
  const t = world("workloads", "home", { branch: { "/api/image-updates/mode": { mode: "manual" } } });
  t.clickRow("branch");
  t.els["#um_go"] = { dataset: { ns: "lab", name: "web" } };
  t.run("renderWorkloads = () => {}");
  await t.ctx.updateModeSave();
  assert.deepEqual(t.run("STATE.data.wl.map(w => `${w.site.id}:${w.update_mode}`).join()"), "home:manual,branch:manual");
  assert.equal(t.sent.at(-1).cluster, "branch");
});

/* The dialog's form as a browser would hold it, so that a save sends what the
   dialog showed: each control by its id, and the ticked ones by their name. */
function form(t) {
  const ticked = {};
  for (const [tag] of html(t).matchAll(/<(?:input|select|button)\b[^>]*>/g)) {
    const at = name => tag.match(new RegExp(`\\s${name}="([^"]*)"`))?.[1];
    const field = { value: at("value") ?? "", checked: /\schecked\b/.test(tag), disabled: false, dataset: { ns: at("data-ns"), name: at("data-name"), typedExpect: at("data-typed-expect") } };
    if (at("id")) t.els[`#${at("id")}`] = field;
    if (at("name") && field.checked) (ticked[at("name")] ||= []).push(field);
  }
  const doc = t.ctx.document, one = doc.querySelector;
  const named = s => { const name = s.match(/input\[name="?(\w+)"?\]:checked/)?.[1]; return name ? ticked[name] || [] : null; };
  doc.querySelector = s => (named(s) ? named(s)[0] || null : one(s));
  doc.querySelectorAll = s => named(s) || [];
  t.run("renderWorkloads = viewVMs = viewStorage = resetPaint = refresh = () => {}");
  t.sent.length = 0;
}
const writes = t => t.sent.filter(s => s.method !== "GET");
const LAB = { ns: "lab", name: "web" }, DB = { ns: "lab", name: "db" };
/* Each: the page, what opens the dialog, what saves it, then where it goes and what it says for each cluster. */
const WRITES = {
  "Delete app": ["workloads", t => t.ctx.wlDelete("lab", "web"), t => { t.els["#wd_confirm"].value = "web"; return t.ctx.wlDeleteNow("lab", "web"); }, "DELETE /api/workload/lab/web", () => ({})],
  "Delete VM with its disks": ["vms", t => t.ctx.vmDelete("lab", "db"), t => { t.els["#vd_confirm"].value = "db"; t.els["#vd_disks"].checked = true; return t.ctx.vmDeleteGo("lab", "db"); },
    "POST /api/vm/delete", () => ({ ...DB, disks: true })],
  "an app's schedule": ["workloads", t => t.ctx.wlSchedule("lab", "web"), t => t.ctx.schedSave(), "POST /api/power-schedules/set",
    whose => ({ kind: "app", ...LAB, schedule: { stop: whose === "home" ? "01:11" : "02:22", start: "", days: [0] } })],
  "a VM's schedule": ["vms", t => t.ctx.vmSchedule("lab", "db"), t => t.ctx.schedSave(), "POST /api/power-schedules/set",
    whose => ({ kind: "vm", ...DB, schedule: { stop: whose === "home" ? "03:33" : "04:44", start: "", days: [1] } })],
  "an app's Monitoring": ["workloads", t => t.ctx.wlMonitoring("lab", "web"), t => t.ctx.answerSave(), "POST /api/uptime/setting", whose => ({ ...LAB, mode: whose === "home" ? "auto" : "off" })],
  "a VM's Monitoring": ["vms", t => t.ctx.vmMonitoring("lab", "db"), t => t.ctx.vmMonitorSave(), "POST /api/vms/monitoring", whose => ({ ...DB, mode: whose === "home" ? "auto" : "off" })],
  "Updates": ["workloads", t => t.ctx.wlUpdateMode("lab", "web"), t => t.ctx.updateModeSave(), "POST /api/image-updates/mode", whose => ({ ...LAB, mode: whose === "home" ? "manual" : "auto" })],
  "Group": ["workloads", t => t.ctx.wlGroup("lab", "web"), t => t.run("saveWorkloadGroup(window.__groupTarget, $('#wg_name').value)"), "POST /api/workloads/group", whose => ({ items: [LAB], group: `${whose}-group` })],
  "Main port": ["workloads", t => t.ctx.wlPrimaryPort("lab", "web"), t => t.ctx.wlPrimaryPortSave("lab", "web"), "POST /api/workload/primary-port", whose => ({ ...LAB, port: whose === "home" ? 8080 : 9090 })],
};
for (const [name, [view, open, save, where, body]] of Object.entries(WRITES)) {
  test(`${name}: a save sends the row's own settings, to its own cluster`, async () => {
    for (const first of ["home", "branch"]) for (const whose of ["home", "branch"]) {
      const t = world(view, first), said = `${whose}'s row, ${first} first`;
      t.clickRow(whose);
      await open(t);
      await settle();
      form(t);
      t.openDialog();
      await save(t);
      assert.deepEqual(writes(t).map(s => `${s.cluster}: ${s.method} ${s.path}`), [`${whose}: ${where}`], said);
      assert.partialDeepStrictEqual(writes(t)[0].body || {}, body(whose), said);
    }
  });
}

test("End maintenance says a host is not ready by the row's own cluster, and ends it there", async () => {
  for (const first of ["home", "branch"]) for (const whose of ["home", "branch"]) {
    const t = world("nodes", first), said = `${whose}'s row, ${first} first`;
    t.run("STATE.data.nodes.forEach(n => { if (n.name === 'node-a' && !n.site.self) n.status = 'NotReady'; })");
    t.clickRow(whose);
    t.ctx.hostMaintenanceEnd("node-a");
    assert.equal(/This host is not Ready/.test(html(t)), whose === "branch", said);
    form(t);
    t.els["#mm_end_confirm"].value = "node-a";
    await t.ctx.hostMaintenanceEndGo("node-a");
    assert.deepEqual(writes(t).map(s => [s.cluster, s.path, s.body]), [[whose, "/api/node/maintenance/end", { node: "node-a" }]], said);
  }
});

test("Edit saves the row's own settings to its cluster, keeps its hosts, and warns only for the Homestead it was opened from", async () => {
  const edit = whose => ({ "/api/workload": { name: "web", ns: "lab", image: `${whose}:1`, icon: `${whose}-icon`, replicas: whose === "home" ? 3 : 1, autostart: false, containers: [], env: {} },
    "/api/deploy/options": { pvcs: [], storage_classes: [] }, "/api/workloads/starts-after": {} });
  for (const first of ["home", "branch"]) for (const whose of ["home", "branch"]) {
    const t = world("workloads", first, { home: edit("home"), branch: edit("branch") }), said = `${whose}'s row, ${first} first`;
    t.run("STATE.data.wl.forEach(w => { w.self = w.site.self; }); window.__asked = 0; ask = async () => { window.__asked++; return true; }; logoReady = async () => {}");
    t.clickRow(whose);
    await t.ctx.wlEdit("lab", "web", true);
    await settle();
    assert.match(html(t), new RegExp(`value="${whose}-icon"`), said);
    assert.deepEqual([...t.run("STATE.data.nodes.map(n => `${n.site?.id || 'home'}/${n.name}`).sort()")], [...(whose === "branch" ? ["branch/branch-only", "branch/node-a"] : []), "home/home-only", "home/node-a"], said);
    form(t);
    await t.ctx.editSave("lab", "web");
    const sent = writes(t);
    assert.equal(sent[0]?.cluster, whose, said);
    assert.partialDeepStrictEqual(sent[0].body, { ns: "lab", name: "web", icon: `${whose}-icon`, replicas: whose === "home" ? 3 : 1 }, said);
    assert.equal(t.run("window.__asked"), whose === "home" ? 1 : 0, said);
  }
});

test("Group, Updates and Main port offer nothing to save when the app is gone from its cluster", () => {
  for (const [open, go] of [["wlGroup", /saveWorkloadGroup/], ["wlUpdateMode", /updateModeSave/], ["wlPrimaryPort", /wlPrimaryPortSave/]]) {
    const t = world("workloads");
    t.run("STATE.data.wl = STATE.data.wl.filter(w => w.site.self)");
    t.clickRow("branch");
    t.ctx[open]("lab", "web");
    assert.match(t.text(), /web was not found/, open);
    assert.doesNotMatch(html(t), go, open);
  }
});

test("a volume's Edit link opens this cluster's volume, and Save sends its number of copies", async () => {
  const link = between(fs.readFileSync("web/js/app.js", "utf8"), "async function applyDeepLink(", "function go(v, options");
  for (const first of ["home", "branch"]) {
    const t = world("storage", first);
    t.run(`renderBreadcrumb = () => {}; ${link}`);
    t.run("STATE.data.vols = STATE.data.vols.filter(v => v.namespace === 'lab').map(v => ({ ...v, pvc_name: 'data', replicas: v.site.self ? 3 : 1, size_gb: v.site.self ? 30 : 10 }))");
    t.openDialog();
    await t.run('applyDeepLink("storage", { panel: "edit", ns: "lab", volume: "data" })');
    await settle();
    assert.match(html(t), /id="ve_reps"/);
    form(t);
    await t.ctx.volumeEditNow("lab", "data");
    assert.equal(writes(t)[0].cluster, "home");
    assert.partialDeepStrictEqual(writes(t)[0].body, { namespace: "lab", name: "data", replicas: 3 }, `${first} first`);
  }
});

test("apps ticked on one cluster's host are not moved from the linked host of its name", async () => {
  const t = world("nodes");
  t.run("moveSeveral = (ids, to) => api('/api/moves', { method: 'POST', body: JSON.stringify({ ids: [...ids], to }) })");
  t.clickRow("home");
  t.ctx.nodeSelect("node-a", true);
  t.ctx.nodePick("node-a", "lab/web", true);
  t.clickRow("branch");
  assert.doesNotMatch(t.run("nodeWorkloadChips({ name: 'node-a', workloads: ['web'], workload_ids: ['lab/web'] })"), /1 selected/);
  t.ctx.nodeMoveSelected("node-a");
  assert.deepEqual(writes(t), [], "nothing is ticked on the linked host");
  t.ctx.nodePick("node-a", "lab/other", true);
  t.ctx.nodeMoveSelected("node-a");
  t.clickRow("home");
  t.ctx.nodeMoveSelected("node-a");
  assert.deepEqual(writes(t).map(s => [s.cluster, s.body]), [["branch", { ids: ["lab/other"], to: "branch-only" }], ["home", { ids: ["lab/web"], to: "home-only" }]]);
});

test("a BIOS setting is read from and saved on the host the page shows, not its namesake", async () => {
  const t = world("nodes"), setting = "SATA Power Management";
  t.els["#hpSave"] = {};
  t.els["#hpConfirm"] = { value: "node-a", dataset: { typedExpect: "node-a" } };
  const host = (uid, value) => JSON.stringify({ name: "node-a", uid, boot_id: `boot-${uid}`, status: "Ready", temps: { hp_power: { editable: true, settings: { [setting]: value } } } });
  t.clickRow("home");
  t.run(`nodeRemember(${host("home-uid", "Enable")})`);
  t.clickRow("branch");
  t.run(`nodeRemember(${host("branch-uid", "Disable")})`);
  t.run("modal = window.modal = () => {}");
  for (const [whose, old, value] of [["home", "Enable", "Disable"], ["branch", "Disable", "Enable"]]) {
    t.clickRow(whose);
    t.ctx.reviewHpPower("node-a", setting);
    await t.ctx.saveHpPower();
    const sent = t.sent.filter(s => s.bare === "/api/node/hp-power").at(-1);
    assert.deepEqual([sent.cluster, sent.body.uid, sent.body.old, sent.body.value], [whose, `${whose}-uid`, old, value]);
  }
});

test("an app found from another page marks this cluster's row", async () => {
  const t = world("storage"), appjs = fs.readFileSync("web/js/app.js", "utf8");
  t.run(`var searchHits = []; var searchClose = () => {}; ${between(appjs, "async function searchOpen(", "async function globalSearch(")}`);
  t.run("go = window.go = view => { STATE.view = view; }; highlightInPage = (name, tries, cluster) => { window.__marked = `${name} ${cluster}`; }");
  // Read on that page, the apps are this cluster's own, with no cluster on them.
  t.run("searchHits = HomesteadSearch.hits('web', { workloads: [{ ns: 'lab', name: 'web' }] })");
  t.clickRow("branch");
  await t.ctx.searchOpen(0);
  assert.equal(t.run("window.__marked"), "web home");
  assert.equal(t.run("fleetHeld()"), "");
  t.ctx.openUpdateWorkload("web");
  assert.equal(t.run("window.__marked"), "web home", "and so does Open in Image updates");
});

test("a search finds this cluster's hosts when only a linked cluster's were kept by a dialog", async () => {
  for (const kept of ["branch", "both"]) {
    const t = world("workloads"), appjs = fs.readFileSync("web/js/app.js", "utf8");
    t.run(`var searchHits = [], searchActive = -1, searchRequest; ${between(appjs, "async function globalSearch(", '$("#globalSearch").addEventListener("input"')}`);
    if (kept === "branch") t.run("STATE.data.nodes = STATE.data.nodes.filter(n => !n.site.self)");
    t.run("STATE.q = 'home-only'; STATE.data.shares = []; var SEARCH_ICONS = {}");
    await t.ctx.globalSearch("home-only");
    assert.deepEqual([...t.run("searchHits.filter(h => h.kind === 'Host').map(h => h.name)")], ["home-only"], kept);
    assert.deepEqual(t.where("/api/nodes"), kept === "branch" ? ["home"] : [], "read again only when this cluster's are missing");
  }
});

test("What moves with a virtual IP shows this cluster's host", () => {
  for (const first of ["home", "branch"]) {
    const t = world("workloads", first);
    t.run("STATE.data.wl.forEach(w => { w.nodes = [`${w.site.id}-only`]; }); STATE.data.network = { vips: [{ ip: '192.0.2.9', listeners: [{ port: 80, service: 'web', namespace: 'lab' }] }] }");
    assert.equal(t.run("vipRoutes('192.0.2.9')[0].node"), "home-only", `${first} first`);
  }
});

test("a host's card shows the host it rests on", () => {
  for (const first of ["home", "branch"]) {
    const t = world("nodes", first);
    t.run("STATE.data.nodes.forEach(n => { n.disks = [{ device: `disk-${n.site.id}`, role: 'unused', size_gb: 1 }]; })");
    const on = id => ({ closest: () => ({ dataset: { cluster: id } }) });
    assert.match(t.run("HOVER_CARDS['host-disks']")("node-a", on("branch")), /disk-branch/);
    assert.match(t.run("HOVER_CARDS['host-disks']")("node-a", on("home")), /disk-home/);
  }
});

test("a search result says whose it is, and opens and acts on that cluster", async () => {
  const appjs = fs.readFileSync("web/js/app.js", "utf8");
  for (const whose of ["home", "branch"]) {
    const t = world("nodes", "home", { [whose]: { "/api/vm": { name: "db", ns: "lab" } } });
    t.run(`var searchHits = []; var searchClose = () => {}; ${between(appjs, "async function searchOpen(", "async function globalSearch(")}`);
    t.run("go = window.go = view => { STATE.view = view; }; nodeDetail = (name, fromRoute, cluster) => { window.__opened = `${name} ${fleetAddress(cluster)}`; }; vmOpen = (ns, name) => api(`/api/vm?ns=${ns}&name=${name}`)");
    t.run("searchHits = HomesteadSearch.hits('node-a', { nodes: STATE.data.nodes }).concat(HomesteadSearch.hits('db', { vms: STATE.data.vms }))");
    const pick = (kind, id) => t.run(`searchHits.findIndex(h => h.kind === '${kind}' && h.open.cluster === '${id}')`);
    assert.match(t.run(`searchHits[${pick("Host", whose)}].sub`), whose === "home" ? /cluster-a$/ : /cluster-b$/);
    // Another cluster's row was held before: the result's own takes its place.
    t.clickRow(whose === "home" ? "branch" : "home");
    await t.ctx.searchOpen(pick("Host", whose));
    assert.equal(t.run("window.__opened"), whose === "home" ? "node-a " : "node-a branch");
    await t.ctx.searchOpen(pick("VM", whose));
    assert.equal(t.sent.at(-1).cluster, whose);
  }
});

test("a click on a search result leaves the hold to the result", () => {
  const t = world("workloads");
  t.clickRow("branch");
  t.click({ closest: s => (s.includes("#searchResults") ? {} : null) });
  assert.equal(t.run("fleetHeld()"), "branch", "an open dialog closes on its own cluster first (searchOpen)");
});

test("without linked clusters a row is found by its name and namespace, as before", () => {
  const t = linkedWorld("workloads", {}, { linked: false });
  t.run("STATE.data.wl = [{ ns: 'other', name: 'web' }, { ns: 'lab', name: 'web', here: true }]");
  assert.equal(t.run("fleetRow(STATE.data.wl, 'web', 'lab').here"), true);
  assert.equal(t.run("fleetRow(STATE.data.wl, 'web', 'none')"), null);
  assert.equal(t.run("fleetRow(undefined, 'web', 'lab')"), null);
  assert.equal(t.run("fleetRows(STATE.data.wl).length"), 2);
});

/* A new dialog that looks its row up by name alone would show the other
   cluster's again. host-restart-app.js comes with #1859, written before this. */
test("a list that can hold every cluster's rows is searched by name only through fleetRow", () => {
  const found = [], byName = /STATE\.data\??\.(wl|vms|nodes|vols)\b( \|\| \[\]\))?\??\.(find|some|filter)\(\(?\w+\)? =>[^;]*\.(pvc_)?name\)? ===/;
  for (const file of fs.readdirSync("web/js").filter(f => f.endsWith(".js") && !/^demo|^host-restart-app/.test(f))) {
    // A lookup can run on to the next line.
    fs.readFileSync(`web/js/${file}`, "utf8").split("\n").forEach((line, i, all) => {
      if (byName.test(line) || (/=>\s*$/.test(line) && byName.test(line + all[i + 1]))) found.push(`${file}:${i + 1}`);
    });
  }
  assert.deepEqual(found, [], "find the row with fleetRow(list, name, ns), or search fleetRows(list), both in ui.js: two clusters can have the same name (docs/multi-cluster.md)");
});
