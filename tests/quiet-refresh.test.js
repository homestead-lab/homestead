"use strict";
const test = require("node:test"), assert = require("node:assert/strict");
const vm = require("node:vm"), fs = require("node:fs"), between = require("./helpers/between");
function page(extra = {}) {
  let now = 100000;
  const reads = [], ctx = {STATE:{data:{}}, NAV_TOKEN:1, Date:{now:()=>now},
    URLSearchParams, AbortController, AbortSignal, api:async path => { reads.push(path); return {}; }, ...extra};
  ctx.window = ctx;
  vm.createContext(ctx);
  function load(file, start = null, end = null) {
    vm.runInContext(between(fs.readFileSync("web/js/" + file + ".js", "utf8"), start, end), ctx);
  }
  return {ctx, reads, load, minute:()=>{now += 60000;}};
}

test("identical job markup leaves the dialog and its focus alone", () => {
  const {ctx, load} = page();
  load("operations","const jobMarkup =", "function renderOperations()");
  let writes = 0;
  const host = {set innerHTML(value) { writes++; }};
  ctx.writeJobMarkup(host, "Running");
  ctx.writeJobMarkup(host, "Running");
  assert.equal(writes,1);
  ctx.writeJobMarkup(host, "Finished");
  assert.equal(writes,2);
});

test("a late page read is aborted and cannot hold the next refresh", async () => {
  let signal, count = 0;
  const {ctx, load} = page({fetch:(_url,opts) => {signal = opts.signal;return new Promise(()=>{});},
    $:()=>({classList:{contains:()=>true}}), pageLoading:()=>false});
  load("core-api");
  load("app", "async function refresh(force,", "window.refresh = refresh;");
  ctx.STATE.view = "nodes";
  ctx.VIEWS = {nodes:["",()=>++count === 1 ? ctx.api("/api/nodes") : Promise.resolve(),true]};
  const tick = new AbortController();
  const pending = ctx.refresh(false, tick.signal);
  tick.abort();
  assert.equal(await pending, false);
  assert.ok(signal.aborted);
  assert.equal(await ctx.refresh(false), true);
  assert.equal(count,2);
});

test("host restart previews share a read and expire on a job change or after one minute", async () => {
  const {ctx, reads, load, minute} = page();
  load("views-hosts");
  ctx.STATE.view = "nodes";
  const hosts = ctx.STATE.data.nodes = [{name:"one"},{name:"two"}];
  await Promise.all([ctx.hostsReadImpact(hosts),ctx.hostsReadImpact(hosts)]);
  await ctx.hostsReadImpact(hosts);
  assert.equal(reads.length, 2);
  ctx.STATE.data.jobRevision = 1;
  await ctx.hostsReadImpact(hosts);
  assert.equal(reads.length, 4);
  minute();
  await ctx.hostsReadImpact(hosts);
  assert.equal(reads.length, 6);
});

test("timeline page and card skip quiet reads but a range change or navigation reads immediately", async () => {
  const {ctx, reads, load, minute} = page();
  load("timeline");
  for (const isPage of [true,false]) {
    reads.length = 0;
    const read = (range="last") => ctx.Timeline.load(range,{page:isPage,quiet:true});
    await read(); await read();
    assert.equal(reads.length, 1);
    await read("from");
    ctx.NAV_TOKEN++;
    await read("from");
    minute();
    await read("from");
    assert.equal(reads.length, 4);
  }
});

test("resource quiet reads respect kind, namespace and manual refreshes", async () => {
  const {ctx, reads, load, minute} = page({renderResources(){}});
  load("views-resources", "const RES =", "function renderResources()");
  ctx.STATE.data.namespacesAll = [];
  vm.runInContext('RES.kinds=[]; RES.pick={resource:"pods",group:"",version:"v1",namespaced:true}',ctx);
  await ctx.viewResources();
  ctx.STATE.refreshRead = {quiet:true};
  await ctx.viewResources();
  assert.equal(reads.length,1);
  vm.runInContext('RES.ns="lab"',ctx);
  await ctx.viewResources();
  vm.runInContext('RES.pick.resource="services"',ctx);
  await ctx.viewResources();
  minute(); await ctx.viewResources();
  delete ctx.STATE.refreshRead; await ctx.viewResources();
  assert.equal(reads.length,5);
});

test("Containers renders once per refresh and reuses update and GitOps results for a minute", async () => {
  let draws=0, updates=0, git=0;
  const {ctx, load, minute} = page({renderWorkloads(){draws++;},loadUptime(){},
    loadImageUpdates(){updates++;},gitopsLoad(){git++;},releasedVolumesLoad(){return [{}];}});
  load("views-workloads","async function viewWorkloads()", "const workloadReleasedRow");
  await ctx.viewWorkloads();
  ctx.STATE.refreshRead = {quiet:true};
  await ctx.viewWorkloads();
  assert.deepEqual([draws,updates,git],[2,1,1]);
  minute(); await ctx.viewWorkloads();
  assert.deepEqual([draws,updates,git],[3,2,2]);
});
