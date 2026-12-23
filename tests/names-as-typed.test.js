"use strict";
/* A name or label shows as it was typed, whatever characters it holds: once in
   the text a person reads, and once in what a screen reader or a hover says. */
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

const NAMES = ["Tom & Jerry", "a<b>c", "o'brien", 'the "big" one', "&amp; as typed", "R&D's <\"lab\">"];
const decode = s => s.replace(/&(amp|lt|gt|quot|#39);/g, (_, e) => ({ amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'" }[e]));
// The text a browser shows for the page's HTML, and the values of one attribute.
const shown = html => decode(html.replace(/<[a-zA-Z/!][^>]*>/g, "\n"));
const attribute = (html, name) => [...html.matchAll(new RegExp(`\\s${name}="([^"]*)"`, "g"))].map(m => decode(m[1]));
const shows = (html, words, why) => assert.ok(shown(html).split("\n").some(line => line.includes(words)), `${why}: ${words} in ${shown(html)}`);

function page(files, extra = {}) {
  const nodes = {};
  const c = { console, Date, Map, Set, Promise, JSON, URL, setTimeout, setInterval() {}, clearInterval() {}, document: { addEventListener() {}, querySelector: s => nodes[s] || null, querySelectorAll: () => [] }, location: { href: "" }, STATE: { data: {} }, HOVER_CARDS: {}, nodes,
    icon: () => "", tip: () => "", can: () => true, toast: said => assert.fail(said), clusterAttr: () => "", remoteRow: () => false,
    plural: (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`, fleetAll: () => true, go() {}, ...extra };
  c.window = c;
  vm.createContext(c);
  const core = require("./helpers/core-source")();
  vm.runInContext(between(core, null, "/* Put text on the clipboard."), c);
  for (const f of ["ui.js", ...files]) vm.runInContext(fs.readFileSync(`web/js/${f}`, "utf8"), c);
  return c;
}

test("an app's update notice names its image as typed", () => {
  const c = page(["views-workloads-list.js", "views-workloads-details.js"]);
  Object.assign(c, { workloadProblem: () => null, workloadPull: () => null, updateOwner: () => "" });
  for (const name of NAMES) {
    const html = c.workloadDetailNotice({ ns: "lab", name: "web", images: [`registry.example.com/team/${name}:1`] }, { available: true });
    shows(html, `${vm.runInContext("imageShortLabel", c)(`registry.example.com/team/${name}:1`)} has a newer build.`, "the notice");
  }
});

test("a diagram shows and reads out a host's name as typed", () => {
  const c = page(["diagrams.js"]);
  for (const name of NAMES) {
    const html = c.Diagram.ports({ uplink: name, conditions: [], ports: [{ name, kind: "nic", link: "up", speed_mbps: 1000, carries: ["host address"], uplink: true }] });
    assert.ok(attribute(html, "aria-label").some(l => l.includes(name)), name);
    assert.ok(!/'/.test(html.replace(/<[^>]*>/g, "")), "a label can stand in either kind of quotes");
  }
});

test("the Architecture page shows each cluster's name as typed, and its figures as text", async () => {
  for (const name of NAMES) {
    const site = { id: "c1", name };
    let html = "";
    const c = page(["views-storage-flow.js"], {
      paint: h => { html = h; }, loadHardwareFeatures: async () => {}, metricsNotice: () => "", appAvatar: () => "", workloadCpuPercent: () => "1%",
      scheduledJobs: () => "", addEventListener() {},
      api: async () => ({ clusters: [{ site, nodes: [], jobs: [],
        vips: [{ id: "a:1", ip: "192.0.2.50", ports: [{ port: name, app: "web" }] }],
        workloads: [{ id: "w:lab/web", name: "web", ns: "lab", mem_mb: name, ports: [], claims: [{ vid: "v:data" }] }],
        volumes: [{ id: "v:data", name: "data", size_gb: name, replicas: name, robustness: "healthy" }] }] }) });
    await c.viewFlow();
    assert.ok(html, "the page was drawn");
    shows(between(html, "architecture-cluster", null), name, "the cluster's heading");
    const titles = attribute(html, "title");
    assert.ok(titles.some(t => t.includes(`${name} MiB`)), "the app's memory");
    assert.ok(titles.some(t => t.includes(`${name} GiB · ${name} replicas`)), "the volume's size and copies");
    assert.ok(titles.some(t => t.endsWith(`192.0.2.50:${name}`)), "the port");
    shows(html, `${name}G · ${name}×`, "the volume's line");
  }
});

test("a network card's light keeps an unknown link state inside its class", () => {
  const c = page(["host-ports.js"]);
  for (const name of NAMES) {
    const html = c.portsAcrossHostsBody({ hosts: { a: { available: true, node: "node-a", uplink: "eth0", conditions: [], ports: [{ name: "eth0", kind: "nic", link: name }] } } });
    assert.ok(attribute(html, "class").includes(`port-led ${name}`), html);
  }
});

test("a network review lists a port by its name as typed", async () => {
  for (const name of NAMES) {
    const review = { innerHTML: "" }, cfg = { namespace: "lab", workload: "web" };
    const c = page([]);
    Object.assign(c.nodes, { "#net_editor": {}, "#net_review": review, "#mbody .ui-actions": {} });
    Object.assign(c, { NETWORK_REVIEW: null, networkConfig: () => cfg,
      api: async () => ({ vip: "192.0.2.50", path: { vip: "192.0.2.50" }, warnings: [], ports: [{ port: 80, protocol: "TCP", targetPort: name }] }) });
    vm.runInContext(between(fs.readFileSync("web/js/views-network.js", "utf8"), "window.networkReview = async", "\n};") + "\n};", c);
    await c.networkReview();
    shows(review.innerHTML, `80/TCP → ${name}`, "the ports line");
  }
});

test("an import shows the folder it copies as typed", () => {
  const c = page([]);
  vm.runInContext(between(fs.readFileSync("web/js/views-lifecycle-import.js", "utf8"), "function importProgressCell", "\n}") + "\n}", c);
  for (const name of NAMES) {
    shows(c.importProgressCell({ state: "running", percent: 5, folder: name }), name, "one folder");
    shows(c.importProgressCell({ state: "running", percent: 5, folder: name, step: 1, steps: 2 }), `folder 1 of 2 · ${name}`, "one of several");
  }
});

test("the backup storage dialog names the other cluster as typed", () => {
  for (const name of NAMES) for (const shared of ["", "192.0.2.60"]) {
    let html = "";
    const c = page([], { childModal: (_, h) => { html = h; }, __clusterReady: { [name]: { shared_vip: shared } } });
    const source = fs.readFileSync("web/js/views-lifecycle-import.js", "utf8");
    vm.runInContext(between(source, "window.clusterStorage = (name", "window.clusterStorageGo = "), c);
    c.clusterStorage(name);
    const help = shared ? `${name}'s apps share this address` : `${name} gives apps the addresses of its hosts`;
    shows(html, help, "the address field's help");
  }
});

test("a share's access names its user and its NFS path as typed", () => {
  const c = page(["views-storage-shares-details.js"], { shareNfsPath: s => s.nfs_clients });
  for (const name of NAMES) {
    const rows = c.shareAccessRows({ name: "media", user: name, public: false, nfs_clients: name, recycle: true, recycle_days: 30 });
    const html = c.UI ? c.UI.facts(rows) : vm.runInContext("UI", c).facts(rows);
    shows(html, `${name} users`, "the user");
    shows(html, name, "the NFS path");
    shows(html, "Deleted files kept 30 days", "the bin");
  }
});

/* A figure can come from another cluster's Homestead, a host's probe or an app,
   so one that arrives as text shows as that text; one that is missing leaves its
   place empty or a dash, never NaN or a made-up 0. */
const TEXT = '7<i class="odd">\'&"';
const asText = (html, places, why) => {
  assert.ok(!html.includes('<i class="odd">'), `${why}: the figure stays text`);
  assert.equal(html.split(/7&lt;i class=&quot;odd&quot;&gt;(?:&#39;|')&amp;&quot;/).length - 1, places, `${why}: every figure is shown: ${html}`);
};
const noMadeUpFigure = (html, why) => assert.doesNotMatch(shown(html), /NaN|undefined|null/, why);
const part = (file, from, to) => between(fs.readFileSync(`web/js/${file}`, "utf8"), from, to) + to;

test("another cluster's list of apps and volumes shows each size as text", () => {
  let html = "";
  const c = page([], { modal: (_, h) => { html = h; }, HOMESTEAD_VERSION: "1.0", actionBar: () => "" });
  vm.runInContext(part("views-lifecycle-import.js", "window.clusterInventory = report", "</tbody></table></div>`;\n}"), c);
  const report = (size, loose) => ({ cluster: "lab", workloads: size === null ? [] : [{ name: "web", namespace: "lab", image: "web:1", volumes: [{ claim: "data", size_gb: size }], movable: true }],
    volumes: loose === null ? [] : [{ name: "media", namespace: "lab", size_gb: loose, used_by: [], movable: true }] });
  c.clusterInventory(report(TEXT, null));
  asText(html, 1, "an app's volume");
  c.clusterInventory(report(null, TEXT));
  asText(html, 1, "a volume on its own");
  c.clusterInventory(report(5, 8.5));
  shows(html, "data · 5 GiB", "an app's volume");
  shows(html, "8.5 GiB", "a volume on its own");
  c.clusterInventory(report(undefined, undefined));
  noMadeUpFigure(html, "a size nobody sent");
});

test("the migration dialog shows another cluster's backup storage size as text", async () => {
  for (const [size, words] of [[TEXT, null], [100, "100 GiB"], [undefined, "—"]]) {
    const body = { innerHTML: "" }, m = { id: "c1", name: "lab", handle: "lab", self: true, reachable: true };
    const c = page([], { FLEET: { view: { members: [m] }, transfers: {} }, modal() {}, applyRole() {},
      fleetTransferCall: async () => ({ allowed: true, deployed: true, configured: true, endpoint: "http://192.0.2.50:9000", reachable_off_cluster: true, size_gb: size }) });
    c.nodes["#mbody"] = body;
    vm.runInContext(part("fleet.js", "window.fleetMigration = async id", "\n};"), c);
    await c.fleetMigration("c1");
    if (words) shows(body.innerHTML, words, "the size"); else asText(body.innerHTML, 1, "the size");
    noMadeUpFigure(body.innerHTML, "the size");
  }
});

test("a host's temperatures show as text, whatever its probe answers", () => {
  const c = page([], { tempCls: () => "t-warm", tempSource: () => "", probeAge: () => "" });
  vm.runInContext(part("views-hosts.js", "function hostProbeLines", "\n}"), c);
  asText(c.hostProbeLines({ temps: { cpu_c: TEXT } }), 1, "the processor");
  const both = c.hostProbeLines({ temps: { cpu_c: 71, max_c: 84 } });
  shows(both, "71°C", "the processor"); shows(both, "max 84°", "the hottest");
  noMadeUpFigure(c.hostProbeLines({ temps: { cpu_c: 71 } }), "one sensor only");
});

test("a host's card shows the figures of a linked cluster's host as text", () => {
  const stub = () => "", extra = Object.fromEntries(["nodeUptimeStrip", "nodeDiskLines", "hostProbeLines", "clusterTag", "nodeUpFor", "nodeCordonWords", "sizePair", "meter", "hostRestartWords"].map(k => [k, stub]));
  const c = page([], extra);
  vm.runInContext(part("views-hosts.js", "function hostCard", '<span class="badgecap">WORKLOADS</span>') + "</div></div>`; }", c);
  const node = figure => ({ name: "node-a", status: "Ready", cpu_pct: figure, cpu_cap: figure, mem_pct: figure });
  asText(c.hostCard(node(TEXT)), 3, "processor and memory");
  shows(c.hostCard(node(12)), "12%", "the processor");
  noMadeUpFigure(c.hostCard(node(undefined)), "figures nobody sent");
});

test("an app's ports, copies and restarts show as text, and its port opens as a number", () => {
  const c = page([], { svcUrl: (ip, p) => `http://${ip}:${p}`, updateOwner: () => "", workloadProblem: () => null, treePodName: () => "" });
  vm.runInContext(part("views-workloads-list.js", "function accessPorts", "\n}") + part("views-workloads-list.js", "function workloadStatusWords", "\n}"), c);
  vm.runInContext(part("views-workloads.js", "function workloadHierarchy", "\n}"), c);
  asText(c.accessPorts([{ port: TEXT }]), 1, "a port without an address");
  const link = c.accessPorts([{ ip: "192.0.2.50", port: TEXT }]);
  asText(link, 3, "a port with an address");
  assert.deepEqual(attribute(link, "onclick"), ['openSvc("192.0.2.50",NaN)'], "never as text");
  assert.deepEqual(attribute(c.accessPorts([{ ip: "192.0.2.50", port: 8080 }]), "onclick"), ['openSvc("192.0.2.50",8080)']);
  asText(c.workloadHierarchy({ pod_count: TEXT, container_count: TEXT, pods: [{ node: "node-a", ready: true, restarts: TEXT, containers: [] }] }), 3, "pods, containers and restarts");
  shows(c.workloadStatusWords({ desired: 3 }, null), "Running, 3 copies", "the copies");
});

/* A count of a list: the answer can hold something else than a list there. */
const COUNT = { length: TEXT };

test("removing a host shows the number of its VMs as text", async () => {
  const c = page([], { childModal() {}, nodeRemovalMode() {}, removalLosses: () => "" });
  c.nodes["#mbody"] = { innerHTML: "" };
  vm.runInContext(part("onboard.js", "window.nodeRemoval = async name", "\n};"), c);
  const show = async vms => {
    c.api = async () => ({ ok: true, blockers: [], warnings: [], lost_volumes: [], steps: [], stuck: { pods: 2, vms, attachments: 0, replicas: 0 } });
    await c.nodeRemoval("node-a");
    return c.nodes["#mbody"].innerHTML;
  };
  asText(await show(COUNT), 1, "the VMs");
  shows(await show(["one", "two"]), "2 VMs", "the VMs");
  shows(await show([]), "0 VMs", "no VMs");
});

test("a host's restart review shows the number of its VMs as text", async () => {
  let html = "";
  const c = page(["views-lifecycle-node-power.js"], { childModal: (_, h) => { html += h; }, modal: (_, h) => { html += h; }, applyRole() {}, URLSearchParams, STATE: { data: {}, platform: {} } });
  c.nodes["#mbody"] = { set innerHTML(h) { html += h; }, get innerHTML() { return html; } };
  const show = async vms => {
    html = "";
    c.api = async () => ({ node: "node-a", action: "reboot", review_token: "t", ready: true, hold: [], pods: 3, vms });
    await c.nodePowerReview("node-a", "reboot");
    return html;
  };
  asText(await show(COUNT), 1, "the VMs");
  shows(await show(["one"]), "3 app copies · 1 VM", "the VMs");
  shows(await show(undefined), "3 app copies · 0 VMs", "no VMs");
});

test("a host's actions show the number of voting hosts that are ready as text", async () => {
  let html = "";
  const c = page(["views-lifecycle-node-power.js"], { childModal: (_, h) => { html = h; }, modal: (_, h) => { html = h; }, applyRole() {}, STATE: { data: {}, platform: {} } });
  const show = async ready => {
    c.api = async path => path === "/api/quorum" ? { members: ["node-a"], total: 3, ready, quorum_needs: 2, can_lose: 1 } : {};
    await c.nodeActions("node-a");
    return html;
  };
  asText(await show(COUNT), 1, "the ready hosts");
  shows(await show(["node-a", "node-b"]), "3 · 2 ready", "the ready hosts");
  shows(await show(undefined), "3 · 0 ready", "none said");
});

test("the hosts' OS updates show their number as text", () => {
  const c = page([], { hostOsAge: () => "", hostOsNext: () => "", hostOsAuto: () => "" });
  vm.runInContext(part("host-os.js", "function osUpdatesHostsHtml", "\n}"), c);
  asText(c.osUpdatesHostsHtml({ hosts: { "node-a": { updates: COUNT } } }), 1, "the updates");
  shows(c.osUpdatesHostsHtml({ hosts: { "node-a": { updates: ["one", "two"] } } }), "2", "the updates");
  shows(c.osUpdatesHostsHtml({ hosts: { "node-a": {} } }), "up to date", "none");
});

test("the free virtual IPs and the V2 processor cores show as text", () => {
  const c = page(["views-workloads-vip.js"], { nodeAddressesOnly: () => false, nodeAddressBeside: () => false, nodeAddressChoice: () => "" });
  const none = { free: [], used: [], own: [], labels: {}, blocked: {} };
  asText(c.addressStepHtml("e", {}, { freeCount: TEXT, ...none }, ""), 1, "the free addresses");
  shows(c.addressStepHtml("e", {}, { freeCount: 4, ...none }, ""), "4 free", "the free addresses");
  let html = "";
  const v2 = page(["longhorn-v2-setup.js"], { childModal: (_, h) => { html = h; }, lhV2ReturnToSetup() {} });
  const show = n => { vm.runInContext("lhV2Plan = plan", Object.assign(v2, { plan: { can_enable: true, cpu_mask_fix: { cores: n, was: n, host_cpus: n } } })); v2.lhV2ReviewEnable(); return html; };
  asText(show(TEXT), 3, "the cores");
  shows(show(2), "V2 uses 2 CPU cores on each host instead of Longhorn's 2, because the smallest host has 2", "the cores");
});

test("a log alert's trial shows its threshold, its lines and its minutes as text", async () => {
  const c = page(["logalerts.js"]);
  c.nodes["#la_preview"] = { innerHTML: "" };
  const show = async (threshold, lines, over) => {
    vm.runInContext("logAlertForm = () => form", Object.assign(c, { form: { apps: ["lab/web"], threshold, window: 1 } }));
    c.api = async () => ({ counts: [[1, lines]], over_minutes: over });
    await c.logAlertPreview();
    return c.nodes["#la_preview"].innerHTML;
  };
  asText(await show(TEXT, 3, 2), 2, "the threshold");
  asText(await show(10, TEXT, 2), 1, "the lines");
  asText(await show(10, 3, TEXT), 1, "the minutes");
  const html = await show(10, 30, 2);
  shows(html, "Threshold 10", "the threshold");
  shows(html, "30 matching lines", "the lines");
  shows(html, "in 2 of 60 minutes", "the minutes");
});

test("a disk that already holds data shows its counts as text", async () => {
  const c = page([], { childModal() {}, diskDialogGone: () => false, diskV2Read: async () => ({ on: false }), diskV2Unread: () => "", diskSetupChanged() {} });
  c.nodes["#mbody"] = { innerHTML: "" };
  vm.runInContext(part("views-storage-disks.js", "window.diskSetup = async", "\n};"), c);
  const show = async facts => {
    c.api = async () => ({ size_gb: 100, choices: [], partitions: [], mounts: [], ...facts });
    await c.diskSetup("node-a", "/dev/sdb");
    return c.nodes["#mbody"].innerHTML;
  };
  asText(await show({ state: "longhorn", replicas: TEXT }), 1, "the volume copies");
  asText(await show({ state: "data", fstype: "ext4", entries: TEXT }), 1, "the items");
  shows(await show({ state: "longhorn", replicas: 2 }), "with 2 volume copies.", "the volume copies");
  shows(await show({ state: "data", fstype: "ext4", entries: 1 }), "with 1 item at the top level.", "the items");
});

test("a plan to balance containers and a group's tier show their figures as text", () => {
  const c = page(["views-workloads-balance.js"]);
  const load = (cpu_before, cpu_after) => c.balanceContainersHtml({ on: true, plan: { moves: [], apps: [], skipped: [],
    hosts: [{ name: "node-a", takes: true, cpu_before, cpu_after, mem_before: 10, mem_after: 10 }] } });
  assert.ok(shown(load(TEXT, 50)).includes(`${TEXT}%`) && !load(TEXT, 50).includes("<i class=\"odd\">"), "before");
  assert.ok(shown(load(80, TEXT)).includes(`→ ${TEXT}%`) && !load(80, TEXT).includes("<i class=\"odd\">"), "after");
  shows(load(80, 50), "CPU 80% → 50%", "the load");
  const tiers = apps => c.priorityHtml({ apps: [], max: 50, skipped: [], groups: [{ name: "Home", tier: "critical", apps }] });
  asText(tiers(TEXT), 1, "the apps");
  shows(tiers(4), "critical · 4 apps", "the apps");
});

/* Words made in one place and shown as HTML in another: escaped where they are made. */
test("words handed on as HTML carry their figures as text", async () => {
  const c = page([], { fleetAll: () => false, FLEET: {}, fmtNextHtml: () => "", TASK_WORDS: {}, updateWindowText: () => "", combinationLabel: p => p,
    bytesText: () => "", fmtAgo: () => "", actionBar: () => "", serviceRow: (...parts) => parts.join(" "), nodeAddress: () => "" });
  const load = (file, from, to = "\n}") => vm.runInContext(part(file, from, to), c);
  load("views-overview.js", "function dashboardScope");
  asText(c.dashboardScope({ nodes_total: TEXT }), 1, "the dashboard's hosts");
  shows(c.dashboardScope({ nodes_total: 3 }), "across 3 hosts", "the dashboard's hosts");

  load("views-settings.js", "function placeModeText");
  load("views-settings.js", "function rebalanceAutoText");
  asText(c.placeModeText("spread", { unreserved: TEXT }), 1, "the apps that reserve nothing");
  shows(c.placeModeText("spread", { unreserved: 2 }), " 2 apps reserve nothing", "the apps that reserve nothing");
  shows(c.rebalanceAutoText({}, { mode: "spread", unreserved: 4 }), " 4 apps reserve nothing", "the apps that reserve nothing");

  load("views-storage-shares-details.js", "const shareCount", ";\n");
  load("views-storage-shares-details.js", "function sharesServers");
  const servers = ready => c.sharesServers([], { installed: true, enabled: true, in_sync: true, ready, desired: 3 }, { installed: true, enabled: true, ready, desired: 3 }, null);
  asText(servers(TEXT), 2, "the servers that are ready");
  shows(servers(1), "1 of 3 ready", "the servers that are ready");

  load("views-lifecycle-images.js", "function imageCleanupRow");
  c.imageUnused = () => [];
  const clean = (after_days, removed) => c.imageCleanupRow({}, { auto: true, after_days, last: { at: 1, removed, freed_mb: 1 } });
  asText(clean(14, TEXT), 1, "the images removed");
  shows(clean(14, 2), "removed 2 (", "the images removed");

  load("fs-freeze.js", "function fsFreezeSummary");
  asText(c.fsFreezeSummary({ enabled: true, counts: { freezing: TEXT, total: TEXT } }), 2, "the volumes frozen");
  asText(c.fsFreezeSummary({ enabled: false, counts: { freezing: TEXT, total: 3 } }), 1, "the volumes frozen");

  load("views-lifecycle-edit-pod.js", "const FAILOVER_WORDS", "};");
  load("views-lifecycle-edit-pod.js", "const failoverAfter", ";\n");
  load("views-lifecycle-edit-pod.js", "function failoverSelect");
  asText(c.failoverSelect("e", "custom", "", "If its host fails", TEXT), 1, "the seconds");
  shows(c.failoverSelect("e", "custom", "", "If its host fails", 45), "Moves after 45 seconds", "the seconds");
});

test("the setup guide shows the cluster's figures as text", () => {
  const c = page(["welcome.js"], { URLSearchParams });
  const lead = (id, facts) => vm.runInContext("SETUP_STEPS", c)[id].lead(facts);
  asText(lead("placement", { mode: "spread", unreserved: TEXT }), 1, "the apps that reserve nothing");
  asText(lead("storage", { default: "fast", provisioner: "driver.longhorn.io", copies: TEXT, nodes: TEXT, target: TEXT }), 3, "the copies, hosts and target");
  shows(lead("quorum", { servers: 3 }), "The cluster has 3 servers", "the servers");
  shows(lead("storage", { default: "fast", provisioner: "driver.longhorn.io", copies: 1, nodes: 3, target: 2 }), "keeps 1 copy, and 3 hosts are ready.", "the copies");
});

test("a move's plan and an upgrade's step show their figures as text", () => {
  const c = page([], { moveLoading() {}, MOVE_TRANSFER_MODE: "move", moveVolumesTable: () => "", moveDevicesTable: () => "", moveChoiceLocked: () => false, moveRecoveryButton: () => "" });
  vm.runInContext("UI.reviewFlow = flow => ({ ...flow, ready() {} }); var MOVE_LIVE;", c);
  vm.runInContext(part("views-lifecycle-import.js", "const MOVE_PLAN = ", "\n});") + "window.MOVE_PLAN = MOVE_PLAN;", c);
  const plan = (kind, total_gb) => {
    const host = { innerHTML: "" };
    c.MOVE_PLAN.render({ ok: true, total_gb, claims: kind === "volume" ? [] : [{ claim: "data" }] }, { cluster: "lab", kind, name: "data", host });
    return host.innerHTML;
  };
  asText(plan("volume", TEXT), 1, "one volume's size");
  asText(plan("container", TEXT), 1, "the volumes' size");
  shows(plan("container", 12), "One volume (12 GiB) is transferred", "the volumes' size");
  vm.runInContext(part("views-cluster.js", "function combinationMoveStatus", "\n}"), c);
  const step = completed => c.combinationMoveStatus({}, { id: "1", message: "", move: { phase: "running", review_recovery: true, completed, steps: [{}, {}] } });
  asText(step(TEXT), 1, "the steps done");
  shows(step(1), "1 of 2 steps complete", "the steps done");
});

test("the review of a start and a schedule's clash show their figures as text", () => {
  const c = page([], { capacityHostTable: () => "", capacityNotes: () => ({ concerns: [], caveats: [] }), noRoomLine: () => "", startProblems: () => [], startCaveats: () => [], reviewAck: () => "Start it anyway",
    TASK_WORDS: {}, fmtNextHtml: () => "" });
  vm.runInContext(part("views-workloads-list.js", "function startReview(", "\n}"), c);
  asText(c.startReview({}, { what: `Starts ${TEXT} copies of`, name: "web" }), 1, "the copies");
  shows(c.startReview({}, { what: "Starts 2 copies of", name: "web" }), "Starts 2 copies of it.", "the copies");
  vm.runInContext(part("schedule-week.js", "  function clashLine", "\n  }"), c);
  const clash = gap_min => c.clashLine({ severity: "close", gap_min, count: 1, jobs: [], volumes: [], times: [] }, v => v);
  asText(clash(TEXT), 1, "the minutes");
  shows(clash(4), "start 4 minutes apart", "the minutes");
});
