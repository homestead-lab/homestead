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

test("a newer search cancels the old catalogue read and requests only five matches", async () => {
  const pending = [], out = {classList:{remove(){}},setAttribute(){}};
  const {ctx,load} = page({can:()=>false, $:()=>out, $$:()=>[], esc:String,
    HomesteadRouter:{ROUTES:{}}, HomesteadSearch:{hits:()=>[]},
    api:(url,options)=>new Promise(resolve=>pending.push({url,signal:options.signal,resolve}))});
  ctx.STATE.data = {wl:[],nodes:[],vols:[],vms:[]};
  load("app","let searchTimer =", '$("#globalSearch").addEventListener("input"');
  const old = ctx.globalSearch(ctx.STATE.q="a");
  const fresh = ctx.globalSearch(ctx.STATE.q="ab");
  assert.equal(pending.length,2);
  assert.ok(pending[0].signal.aborted);
  assert.equal(pending[1].url,"/api/appstore?q=ab&limit=5");
  pending[1].resolve({apps:[]}); await fresh;
  pending[0].resolve({apps:[]}); await old;
  assert.match(out.innerHTML,/Nothing matches “ab”/);
});

test("rapid networking filters make one page read after 200 ms", () => {
  let input, calls=0;
  const timers = new Map();
  const {ctx,load} = page({FILTERABLE_VIEWS:new Set(), viewNetworking:async()=>{calls++;},
    $:()=>({addEventListener:(_,fn)=>{input=fn;}}),
    setTimeout:(fn,ms)=>{timers.set(fn,ms);return fn;},clearTimeout:id=>timers.delete(id)});
  load("app","let searchTimer =", '$("#globalSearch").addEventListener("keydown"');
  ctx.STATE.view="network";
  for (const value of ["a","ap","app"]) input({target:{value}});
  assert.equal(calls,0);
  for (const [fn,ms] of timers) if (ms===200) fn();
  assert.equal(calls,1);
});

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
    $:()=>({classList:{contains:()=>true}}), pageLoading:()=>false, noteRefresh:()=>{}});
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
