"use strict";
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");

async function render(report, harvester = false, admin = false, platform = {}) {
  const calls = [];
  let html;
  const ctx = {
    STATE: { platform: { harvester, distribution: harvester ? "harvester" : "k3s", ...platform }, data: {} },
    api: path => { calls.push(path); return path === "/api/cluster" ? Promise.resolve(report) : new Promise(() => {}); },
    paint: page => { html = page; }, can: () => admin, icon: () => "", moreMenu: () => "",
    esc: v => String(v ?? "").replaceAll("<", "&lt;"), platformName: () => "k3s",
    HealthInsights: { fullBody: () => "", load() {} }, clusterGitopsPaint() {}, upsClusterPaint() {},
    clusterCleanupPaint() {}, fmtAgo: String, $: () => null, document: { addEventListener() {} }
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  require("./helpers/load-ui")(ctx);
  vm.runInContext(fs.readFileSync("web/js/views-cluster.js", "utf8"), ctx);
  await ctx.viewCluster();
  return {html, calls};
}

test("unread sections do not claim a clean result from empty fallback data", async () => {
  const {html} = await render({nodes: [], services: [], warnings: [], certificates: {state:"healthy"},
    unavailable: ["System services", "Nodes", "Cluster warnings", "Certificate requests"].map(section => ({section}))});
  assert.equal((html.match(/Unknown<\/span>/g) || []).length, 5);
  assert.doesNotMatch(html, /0 of 0|No pending|All listed services are ready|>Clear<|>None</);
});

test("the closed checks name problem hosts and services, separate readiness from scheduling and escape data", async () => {
  const {html} = await render({state:"critical", nodes:[{name:"host-a",ready:true,schedulable:false}],
    services:[{name:"<api>",required:true,state:"critical",ready:0,pods:2},{name:"etcd",required:true,pods:0}],
    control_plane:{etcd_total:3,etcd_ready:1,quorum_margin:-1}, warnings:[{object:"<thing>",message:"<script>"}]});
  assert.match(html, /host-a · New apps and VMs paused.*1 of 1 ready/s);
  assert.match(html, /&lt;api> · 0 of 2 ready, etcd · No pods found/);
  assert.match(html, /Too few hosts to save changes/);
  assert.doesNotMatch(html, /<api>|<thing>|<script>|-1 can fail|clusterCleanup/);
  assert.match(html, /Wait before restarting hosts/);
});

test("k3s skips embedded services even with cached inventory, but reports an observed failure", async () => {
  const services = ["api","controller","etcd","scheduler","harvester"].map(id => ({id,name:id,required:true,pods:0}));
  services.push({id:"dns",name:"Cluster DNS",pods:1,ready:1,state:"healthy"});
  const {html} = await render({services});
  assert.match(html, /1 of 1 healthy/);
  assert.match(html, /k3s runs the control plane/);
  assert.doesNotMatch(html, /No pods found/);
  Object.assign(services[0], {pods:1,ready:0,state:"critical"});
  assert.match((await render({services})).html, /api · 0 of 1 ready/);
  assert.match((await render({services},true)).html, /harvester · No pods found/);
});

test("a fresh k3s install skips absent add-ons but flags installed services with no pods", async () => {
  const services = ["longhorn","kubevirt","cdi","kubevip","multus","macvtap"].map(id => ({id,name:id,pods:0}));
  services.push({id:"dns",name:"Cluster DNS",pods:1,ready:1,state:"healthy"});
  const fresh = await render({services});
  assert.match(fresh.html, /1 of 1 healthy/);
  assert.match(fresh.html, /All listed services are ready/);
  assert.doesNotMatch(fresh.html, /No pods found/);
  const configured = await render({services},false,true,{longhorn:true,kubevirt:true,cdi:true,load_balancer:"kube-vip"});
  assert.match(configured.html, /1 of 5 healthy/);
  assert.match(configured.html, /longhorn · No pods found/);
});

test("use the Settings update strategy on k3s and keep Harvester release controls and admin cleanup", async () => {
  const {html,calls} = await render({});
  assert.match(html, /settingsTab.*updates/);
  assert.deepEqual(calls, ["/api/cluster"]);
  const other = await render({}, true, true);
  assert.ok(other.calls.includes("/api/cluster/upgrades"));
  assert.ok(other.calls.includes("/api/cluster/components"));
  assert.match(other.html, /id="clusterCleanup"/);
});
