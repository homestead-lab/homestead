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
