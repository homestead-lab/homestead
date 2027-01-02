"use strict";

/* The upgrade check on the page: each upgradable row's verdict, the review's
   findings and tick, the pair running now, and its Updates insight
   (homestead_upgrade_check). Unknown is "Not checked", never a pass (#620). */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const H = require("../web/js/insights.js");

function page() {
  const ctx = { console, Date, Map, Set, Promise, document: { addEventListener() {} }, STATE: { data: {} },
    $: () => null, $$: () => [], icon: () => "", safeHref: String,
    esc: v => String(v ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`) };
  ctx.window = ctx; vm.createContext(ctx); require("./helpers/load-ui")(ctx);
  ctx.jsArg = s => JSON.stringify(String(s ?? "")); ctx.jsq = s => ctx.esc(ctx.jsArg(s));
  vm.runInContext(fs.readFileSync("web/js/views-cluster.js", "utf8"), ctx);
  return name => vm.runInContext(name, ctx);
}
const finding = (level, title) => ({ level, title, detail: `${title}, in detail`, source: "https://example.com/source" });

test("a pending restart appears once with an admin review, never a direct restart", () => {
  const run = page(), card = run("componentsCard");
  const reason = "Kernel 7.0.0-43-generic is pending on k3s-1. Compatibility after restart is unconfirmed.";
  const report = {installed_combination:{reason, restart_node:"k3s-1"}, components:[
    {name:"CDI",id:"cdi",installed:"v1.66.1",newest:"v1.67.0",behind:true,versions_note:reason}]};
  run("globalThis.can = () => true");
  const html = card(report, true);
  assert.equal(html.split(reason).length, 2);
  assert.match(html, /Check incomplete[\s\S]+nodePowerReview[\s\S]+Review restart[\s\S]+v1.67.0 held/);
  assert.doesNotMatch(html, /No matching test|nodePowerRun/);
  run("globalThis.can = () => false");
  assert.doesNotMatch(card(report,true), /nodePowerReview/);
});

test("a matching stack remains eligible across Homestead releases without offering a downgrade", () => {
  const run = page(), eligibility = run("combinationEligibility");
  const spec = {homestead:"2.9.1-dev.27", topology:"three-server-ha", kernel_package_version:"7.0.0-38.38",
    host:{os:"ubuntu",release:"26.04",arch:"amd64",kernel:"7.0.0-38-generic",sysctls:{}}, parts:{"kube-vip":"0.11.2"}};
  assert.equal(eligibility({...spec,id:"test",homestead:"2.9.1-dev.26"},{spec}), "");
  assert.match(eligibility({...spec,id:"test",parts:{"kube-vip":"0.11.1"}},{spec}), /downgrade kube-vip/);
  for (const [key, prefix] of [["k3s", "v1.37.3+k3s"], ["rke2", "v1.37.3+rke2r"]]) {
    const version = n => ({...spec,parts:{[key]:prefix+n}});
    assert.match(eligibility({...version(2),id:"test"}, {spec:version(10)}), /downgrade/);
    assert.equal(eligibility({...version(10),id:"test"}, {spec:version(2)}), "");
  }
});

test("a move through a missing test shows the CI versions and offers no apply action", async () => {
  const run = page();
  const spec = {homestead:"2.9.1", topology:"single-node", parts:{cdi:"v1.67.0"}, host:{kernel:"7.0.0-44-generic",sysctls:{}}};
  run("globalThis.loading = {}; $ = () => loading; modalIsOpen = () => true; modal = (_, html) => { globalThis.rendered = html }");
  const plan = {status:"needs-tests", reason:"An intermediate combination needs a test.",
    steps:[{part:"cdi",from:"v1.66.1",to:"v1.67.0",combination:null,spec}]};
  run(`api = async () => (${JSON.stringify(plan)})`);
  await run("showCombinationPath()");
  assert.match(run("rendered"), /Untested combination[\s\S]*Versions after this step/);
  assert.match(run("rendered"), /v1\.67\.0/);
  assert.doesNotMatch(run("rendered"), /Review first update|Apply update/);
});

test("a move across Homestead releases requires the exact kernel package", async () => {
  const run = page();
  const spec = {homestead:"2.9.1-dev.26", topology:"three-server-ha", parts:{k3s:"v1.37.3+k3s1"}, host:{kernel:"7.0.0-44",sysctls:{}}};
  const installed = {spec,move:{status:"unavailable",reason:"No tested set is published for Homestead 2.9.1-dev.26."}};
  run(`STATE.data.components = {installed_combination:${JSON.stringify(installed)}}; STATE.data.validated = {settings:{platform:"validated"}}`);
  const catalogue = run("combinationCatalogue")([{...spec, homestead:"2.9.1-dev.24",id:"old",upgrades_from:[]}]);
  assert.match(catalogue, /did not record the exact kernel package/);
  const pinned = {...spec,kernel_package_version:"7.0.0-44.44"};
  assert.equal(run("combinationEligibility")({...pinned, id:"new", homestead:"2.9.1-dev.24"}, {spec:pinned}), "");
  assert.doesNotMatch(catalogue, /Plan a move/);
  const status = run("combinationMoveStatus");
  assert.match(status(installed), /No tested set is published/);
  assert.doesNotMatch(status(installed), /showCombinationPath/);
  const route = {status:"needs-tests",target_id:"new",steps:2,untested:1};
  assert.match(status({run:"current",move:route}), /2 updates · 1 untested/);
  assert.doesNotMatch(status({move:{...route,status:"separate-review",reason:"Review Longhorn separately."}}), /showCombinationPath/);
  assert.doesNotMatch(run("componentRow")({id:"cdi",name:"CDI",installed:"v1.66.1",error:"Timeout"}), /up to date/);
});

test("a paused move shows the step that needs attention and links to its child job", () => {
  const run = page();
  run("$ = () => ({})");
  run(fs.readFileSync("web/js/operations.js", "utf8"));
  run('STATE.data.operations = [{id:"child"}]');
  const job = {id:"parent",kind:"combination-move",status:"running",cancellable:true,move:{
    child:"child", phase:"paused",completed:1,steps:[{name:"CDI",from:"v1",to:"v2",tested:false},{name:"Multus",from:"v3",to:"v4",tested:true}]}};
  const html = run("operationCard")(job);
  assert.match(html,/Paused[\s\S]*CDI[\s\S]*Health checks passed[\s\S]*Multus[\s\S]*Needs attention/);
  assert.match(html,/View component update/);
  assert.match(html,/Cancel remaining steps/);
  assert.match(run("combinationMoveStatus")({},job),/Step 2 of 2 · Multus/);
});

test("the upgrade timeline shows the current installer, step log and platform progress", () => {
  const run = page();
  run("$ = () => ({})");
  run(fs.readFileSync("web/js/operations.js", "utf8"));
  const child = {id:"child",kind:"os-rollout",status:"running",upgrade_stage:"Installing",progress:0,
    message:"Installing updates on k3s-3. Its latest output is in the job's Log, under Jobs."};
  run("STATE.data.operations = []").push(child);
  const job = {id:"parent",kind:"combination-move",status:"running",message:"Waiting for the kernel upgrade in Jobs.",
    move:{phase:"waiting",child:"child",completed:0,steps:[{name:"Restart k3s-3",from:"1",to:"2",tested:true}]}};
  for (const html of [run("operationCard")(job), run("combinationMoveStatus")({},job)]) {
    assert.match(html,/Installing updates on k3s-3\./);
    assert.doesNotMatch(html,/under Jobs|Waiting for the kernel|0%/);
  }
  assert.match(run("moveProgress")(job),/data-step-log="child"[\s\S]*Live log/);
  Object.assign(child,{kind:"platform-upgrade",upgrade_stage:null,progress:35,message:"Waiting for <agents>"});
  assert.match(run("moveProgress")(job),/Updating · 35%[\s\S]*Waiting for &#60;agents&#62;/);
  job.move.checking = true;
  job.message = "Waiting for storage recovery.";
  assert.doesNotMatch(run("moveProgress")(job),/35%|agents/);
  child.status = "succeeded";
  assert.match(run("moveProgress")(job),/Checking health[\s\S]*Waiting for storage recovery[\s\S]*Live log/);
  job.move.phase = "paused";
  assert.doesNotMatch(run("moveProgress")(job),/data-step-log/);
});

test("the active step shows the specific health wait once, including during a host rollout", () => {
  const run = page();
  run("$ = () => ({})");
  run(fs.readFileSync("web/js/operations.js", "utf8"));
  run('STATE.data.operations = [{id:"child",status:"running"}]');
  const job = {id:"parent",kind:"combination-move",status:"running", message:"Waiting for lab/nas-data (42%) <check>",
    move:{checking:true,child:"child",phase:"waiting",completed:0,steps:[
      {name:"k3s",from:"v1",to:"v2",tested:true},{name:"Multus",from:"v3",to:"v4",tested:true}]}};
  for (const html of [run("operationCard")(job),run("combinationMoveStatus")({},job)]) {
    assert.match(html,/Checking health[\s\S]*lab\/nas-data \(42%\)/);
    assert.doesNotMatch(html,/<check>/);
    assert.equal(html.split("nas-data").length,2);
  }
  Object.assign(job.move,{phase:"observing",completed:1,checking:false,child:null});
  job.message = "23 hours left";
  assert.match(run("moveProgress")(job),/Monitoring first host[\s\S]*23 hours left[\s\S]*Multus[\s\S]*Waiting/);
});

test("storage checks and cleanup are visible before the restart timeline", () => {
  const run = page();
  run("$ = () => ({})");
  run(fs.readFileSync("web/js/operations.js", "utf8"));
  run('STATE.data.operations = [{id:"prep",status:"running"}]');
  const job = {id:"move",kind:"combination-move",status:"running",message:"Checking nas-data",
    move:{phase:"preparing",preparation:"snapshot",child:"prep",completed:0,
      steps:[{name:"Restart node",from:"v1",to:"v2",tested:true}]}};
  const html = run("operationCard")(job);
  assert.match(html,/Before step 1[\s\S]*Checking copies[\s\S]*View storage checks[\s\S]*Restart node/);
  assert.doesNotMatch(html,/0 of 1 steps complete/);
  for (const status of ["cancelled", "failed"]) {
    const stopped = run("moveProgress")({...job, status, move:{...job.move, phase:status}});
    assert.match(stopped,/View storage checks/);
    assert.doesNotMatch(stopped,/Checking copies before the first restart/);
  }
  job.status = "succeeded";
  Object.assign(job.move,{phase:"done",preparation:"done",completed:1,child:null,cleanup:{names:["one"]}});
  assert.match(run("moveProgress")(job),/Review snapshot cleanup[\s\S]*Restart node/);
});

test("only admins can review a running wait, and skipping requires a second click", async () => {
  const run = page();
  run('$=()=>({}); can=()=>true; fmtNextHtml=()=>"Wed 01:43"');
  run(fs.readFileSync("web/js/operations.js", "utf8"));
  const job = {id:"move",kind:"combination-move",status:"running",message:"15 hours left",
    move:{phase:"observing",completed:1,monitoring_until:200,steps:[
      {name:"Restart one",from:"1",to:"2",tested:true},{name:"Restart two",from:"1",to:"2",tested:true}]}};
  const render = run("operationCard");
  assert.match(render(job),/Monitoring until Wed 01:43[\s\S]*Skip remaining wait/);
  for (const phase of ["waiting","ready","paused"]) {
    assert.doesNotMatch(render({...job,move:{...job.move,phase}}),/Skip remaining wait/);
  }
  run("can=()=>false");
  assert.doesNotMatch(render(job),/Skip remaining wait/);
  run(`can=()=>true; globalThis.sent=[]; globalThis.box={}; globalThis.confirmButton={};
    $=id=>id==="#moveRecovery"?box:confirmButton;
    childModal=()=>{};
    combinationMoveRequest=async(action,body)=>{
      sent.push({action,body});
      if(action==="skip-wait") throw Error("New storage alert");
      return {expires:150,token:"checked",host:"one",until:200,next_host:"two",recovered:[],
        steps:[{name:"Restart two",from:"1",to:"2"}],security:[],downtime:[{host:"two",claim:"lab/test"}]};
    }`);
  await run('reviewMoveRecovery("move",true)');
  assert.deepEqual(JSON.parse(run("JSON.stringify(sent)")), [{action:"skip-wait/review",body:{id:"move"}}]);
  assert.match(run("box.innerHTML"),/two may restart immediately[\s\S]*Wed 01:43[\s\S]*lab\/test[\s\S]*Keep monitoring[\s\S]*Skip wait and continue/);
  await run("Promise.all([confirmButton.onclick(),confirmButton.onclick()])");
  assert.equal(run("sent.length"),2);
  assert.deepEqual(JSON.parse(run("JSON.stringify(sent[1])")), {action:"skip-wait",body:{id:"move",expires:150,token:"checked",confirm:true}});
  assert.match(run("box.innerHTML"),/New storage alert[\s\S]*Check again/);
  assert.doesNotMatch(run("box.innerHTML"),/Skip wait and continue/);
});

test("the bell separates the cluster plan and grouped host security fixes without counting them twice", () => {
  const run = page();
  run(fs.readFileSync("web/js/homestead-update.js", "utf8"));
  run(`homesteadUpdates=()=>({waiting:[]});
    globalThis.plural=(n,s)=>n+" "+s+(n===1?"":"s");
    globalThis.badge={classList:{toggle(){}}};
    $=id=>id==="#bell"?{classList:{toggle(){}},querySelector:()=>null}:id==="#bellPop"?{cloneNode:()=>({})}:id==="#bellCount"?badge:null;
    morph=(_,next)=>{ globalThis.notification=next.innerHTML };
    globalThis.PWA_ALERTS={report:{cluster_update:{title:"Tested cluster update available",checked:100},
      active:[{key:"hostos:a:security"},{key:"hostos:b:security"},{key:"hostos:c:security",acknowledged:true}]}};
    paintBell()`);
  assert.equal(run("badge.textContent"),2);
  assert.match(run("notification"),/settingsHostUpdates.*Security updates on 2 hosts/);
  assert.match(run("notification"),/settingsComponents.*Tested cluster update available/);
  assert.doesNotMatch(run("notification"),/active alert/);
  run('STATE.data.operations=[{kind:"combination-move",status:"running"}]; paintBell()');
  assert.equal(run("badge.textContent"),1);
  assert.doesNotMatch(run("notification"),/settingsComponents/);
  run('STATE.data.operations=[{kind:"combination-move",status:"succeeded",finished_at:"2026-12-15T10:30:00Z"}]; paintBell()');
  assert.doesNotMatch(run("notification"),/settingsComponents/);
  run("STATE.data.operations=[]; paintBell()");
  assert.equal(run("badge.textContent"),1);
  assert.doesNotMatch(run("notification"),/settingsComponents/);
  assert.match(run("notification"),/Security updates on 2 hosts/);
  run('PWA_ALERTS.report.cluster_update={title:"New offer",checked:200}; paintBell()');
  assert.match(run("notification"),/New offer/);
  run(`STATE.data.validated={}; STATE.data.kernelUpdates={hosts:{}};
    STATE.data.components={strategy:"validated",checked:250};
    PWA_ALERTS.report.cluster_update.strategy="validated";
    nextValidatedUpdate({spec:{}},[],[],null,STATE.data.components)`);
  assert.doesNotMatch(run("notification"),/New offer/);
  run('PWA_ALERTS.report.cluster_update.checked=300; paintBell()');
  assert.match(run("notification"),/New offer/);
  run('PWA_ALERTS.report.cluster_update={strategy:"latest",title:"Stable offer",checked:200}; paintBell()');
  assert.match(run("notification"),/Stable offer/);
  run('STATE.data.components={strategy:"latest",checked:250}; can=()=>true; stableOffers.set(STATE.data.components,{latest:null}); stableUpgradeStatus(STATE.data.components)');
  assert.doesNotMatch(run("notification"),/Stable offer/);
});

test("a paused first host gets a fresh review in Jobs and Updates, with a separate confirmation", async () => {
  const run = page();
  run("$ = () => ({}); can = () => true");
  run(fs.readFileSync("web/js/operations.js", "utf8"));
  const job = {id:"paused",kind:"combination-move",status:"running",message:"Review the first host.",
    move:{phase:"paused",completed:1,review_recovery:true,steps:[
      {name:"Restart one",from:"1",to:"2",tested:true},{name:"Restart two",from:"1",to:"2",tested:true}]}};
  run(fs.readFileSync("web/js/homestead-update.js", "utf8"));
  run(`STATE.data.operations=[${JSON.stringify(job)}];
    homesteadUpdates=()=>({waiting:[]});
    $=id=>id==="#bell"?{classList:{toggle(){}},querySelector:()=>null}:id==="#bellPop"?{cloneNode:()=>({})}:null;
    morph=(_,next)=>{ globalThis.notification=next.innerHTML }; paintBell()`);
  assert.match(run("notification"),/Needs attention[\s\S]*Upgrade paused/);
  assert.doesNotMatch(run("notification"),/Running now/);
  for (const html of [run("operationCard")(job), run("combinationMoveStatus")({},job)]) {
    assert.match(html,/Review and continue/);
    assert.doesNotMatch(html,/Paused at step 2/);
  }
  run("can = () => false");
  assert.doesNotMatch(run("operationCard")(job),/Review and continue/);
  run(`globalThis.sent=[]; globalThis.box={}; globalThis.confirmButton={};
    $=id=>id==="#moveRecovery"?box:confirmButton;
    childModal=()=>{};
    combinationMoveRequest=async(action,body)=>{
      sent.push({action,body});
      if(action==="resume") throw Error("Storage changed");
      return {id:"paused",expires:200,token:"checked",host:"one",until:0,recovered:["nas-data","<disk>"],
        steps:[{name:"Restart two",from:"1",to:"2"}],security:["two has 9 security updates"],downtime:[{host:"two",claim:"lab/test"}]};
    }`);
  await run('reviewMoveRecovery("paused")');
  assert.equal(run("sent.length"),1);
  assert.match(run("box.innerHTML"),/Storage has recovered[\s\S]*nas-data[\s\S]*Continue upgrade/);
  assert.match(run("box.innerHTML"),/lab\/test on two.*Already offline/);
  assert.doesNotMatch(run("box.innerHTML"),/<disk>/);
  await run("confirmButton.onclick()");
  assert.deepEqual(JSON.parse(run("JSON.stringify(sent[1])")), {action:"resume",body:{id:"paused",expires:200,token:"checked",confirm:true}});
  assert.match(run("box.innerHTML"),/Storage changed[\s\S]*Check again/);
  assert.doesNotMatch(run("box.innerHTML"),/Continue upgrade/);
});

test("release review identifies the updated host, the immediate next step and final checks", () => {
  const run = page();
  run('$=()=>({}); can=()=>true');
  run(fs.readFileSync("web/js/operations.js", "utf8"));
  const steps = ["k3s-2","k3s-1","k3s-3"].map(host => ({name:"Restart "+host,from:"1",to:"2",tested:false}));
  const html = run("operationCard")({id:"release",kind:"combination-move",status:"running",message:"Review health.",
    move:{phase:"paused",completed:1,review_recovery:true,release_review:true,steps}});
  assert.match(html,/Review and continue[\s\S]*k3s-2[\s\S]*Health checks passed[\s\S]*k3s-1[\s\S]*Review needed[\s\S]*k3s-3[\s\S]*Waiting/);
  assert.doesNotMatch(html,/monitoring paused/i);
  const review = {release_review:true,release:"dev.44",finished:steps.slice(0,2).map(s=>s.name),steps:steps.slice(2),downtime:[]};
  const details = run("moveRecoveryDetails");
  assert.match(details(review),/dev.44[\s\S]*k3s-2[\s\S]*k3s-1[\s\S]*immediately[\s\S]*k3s-3/);
  assert.match(details({...review,steps:[]}),/final health check/);
  assert.doesNotMatch(details({...review,monitor:true}),/immediately/);
});

test("controller recovery keeps CDI complete and reviews only k3s and Multus", () => {
  const run = page();
  run('$=()=>({}); can=()=>true');
  run(fs.readFileSync("web/js/operations.js", "utf8"));
  const steps = ["CDI","k3s","Multus"].map(name => ({name,from:"1",to:"2",tested:false}));
  const job = {id:"controller",kind:"combination-move",status:"running",message:"Check the controller.",
    move:{phase:"paused",completed:1,review_recovery:true,controller_review:true,steps}};
  const html = run("operationCard")(job);
  assert.match(html,/Kubernetes update paused[\s\S]*Review and continue[\s\S]*CDI[\s\S]*Health checks passed[\s\S]*k3s[\s\S]*Needs attention[\s\S]*Multus[\s\S]*Waiting/);
  const details = run("moveRecoveryDetails")({controller_review:true,finished:["CDI"],steps:steps.slice(1),downtime:[]});
  assert.match(details,/Upgrade controller verified[\s\S]*CDI[\s\S]*won’t run again[\s\S]*k3s one host at a time[\s\S]*Multus/);
  assert.doesNotMatch(html + details,/monitoring|undefined|restart and storage approvals/i);
  run('can=()=>false');
  assert.doesNotMatch(run("operationCard")(job),/Review and continue/);
});

test("a recovered probe puts the review on the first host and leaves the next host waiting", () => {
  const run = page();
  run('$=()=>({}); can=()=>true; fmtNextHtml=()=>"Wed 01:43"');
  run(fs.readFileSync("web/js/operations.js", "utf8"));
  const steps = ["k3s-2","k3s-1"].map(host => ({name:"Restart "+host,from:"1",to:"2",tested:false}));
  const html = run("operationCard")({id:"probe",kind:"combination-move",status:"running",
    message:"The node probe on k3s-2 was unavailable during monitoring.",
    move:{phase:"paused",completed:1,review_recovery:true,steps}});
  assert.match(html,/Review and continue[\s\S]*k3s-2[\s\S]*Monitoring paused[\s\S]*k3s-1[\s\S]*Waiting/);
  assert.doesNotMatch(html,/Paused at step 2|Needs attention|Skip remaining wait/);
  const details = run("moveRecoveryDetails")({host:"k3s-2",steps:steps.slice(1),probe_ready:true,
    until:Date.now() / 1000 + 3600, recovered:[], security:[], downtime:[]});
  assert.match(details,/Node probe ready on k3s-2[\s\S]*Wed 01:43[\s\S]*Restart k3s-1 next/);
});

test("the review shows risks before approval and only asks for an exception on untested steps", async () => {
  const run = page();
  run(`globalThis.loading = {}; $ = () => loading; modalIsOpen = () => true;
       modal = (_, html) => { globalThis.rendered = html };
       globalThis.plan = {id:"review", checksum:"hash", target_pin:{install_run:"https://github.com/homestead-lab/homestead/actions/runs/1234"},
         steps:[{part:"cdi", from:"v1", to:"v2", combination:null}, {part:"multus", from:"v3", to:"v4", combination:"signed"}]};
       api = async () => plan`);
  await run("reviewCombinationMove('signed')");
  const html = run("rendered");
  assert.match(html, /1 untested step[\s\S]*View final test/);
  assert.match(html, /CDI[\s\S]*Untested combination[\s\S]*Disk imports in progress may restart[\s\S]*Multus[\s\S]*Tested together/);
  assert.match(html, /Completed updates stay in place[\s\S]*comboMoveConsent[\s\S]*id="comboMoveStart"[^>]*disabled/);
  run("plan.steps[0].combination = 'also-signed'");
  await run("reviewCombinationMove('signed')");
  assert.doesNotMatch(run("rendered"), /comboMoveConsent|Untested combination|id="comboMoveStart"[^>]*disabled/);
  assert.match(run("rendered"), /Start this move/);
});

test("the review names the apps each host's restart stops", async () => {
  const run = page();
  run(`globalThis.loading = {}; $ = () => loading; modalIsOpen = () => true;
       modal = (_, html) => { globalThis.rendered = html };
       globalThis.plan = {id:"review", checksum:"hash", target_pin:{},
         steps:[{part:"multus", from:"v3", to:"v4", combination:"signed"}],
         will_stop:{"node-b":{names:["lab/recorder"], text:"These apps stop while the host restarts: lab/recorder."}}};
       api = async () => plan`);
  await run("reviewCombinationMove('signed')");
  assert.match(run("rendered"), /node-b[\s\S]*These apps stop while the host restarts: lab\/recorder\./);
  run("delete plan.will_stop");
  await run("reviewCombinationMove('signed')");
  assert.doesNotMatch(run("rendered"), /These apps stop/);
});

test("Settings and the combination browser never show unrelated CI failures", async () => {
  const run = page();
  run(`globalThis.card = {}; $ = () => card; modal = (_, html) => card.innerHTML = html;
    api = async () => ({settings:{platform:"validated",host:"validated"},generated:"2026-12-13",source:"downloaded",
      rehearsal:{latest:{date:"2026-12-14",outcome:"failure",reasons:["Single host — CI diagnostic"]}},
      platform_results:{k3s:[{status:"bad",version:"failed-build",reason:"CI diagnostic"}]}})`);
  await run("validatedVersionsPaint()");
  const hidden = /Latest Homestead test|Latest test run|Did not pass|CI diagnostic|failed-build|simulated low disk/;
  assert.doesNotMatch(run("card.innerHTML"), hidden);
  run("browseTestedCombinations()");
  assert.doesNotMatch(run("card.innerHTML"), hidden);
});

test("Settings names the list the tested sets come from when it is not the version list (#1895)", async () => {
  const run = page();
  run(`globalThis.card = {}; $ = () => card;
    answer = {settings:{platform:"validated",host:"validated"},generated:"2026-12-20T00:00:00Z",source:"built-in",
      combinations_generated:"2026-12-17T08:00:39Z",combinations:[],platform_results:{}};
    api = async () => answer`);
  await run("validatedVersionsPaint()");
  assert.match(run("card.innerHTML"), /Version list · 2026-12-20 · built into this release/);
  assert.match(run("card.innerHTML"), /Tested combinations · 2026-12-17 · downloaded/);
  for (const same of ["answer.generated", "null", "undefined"]) {
    run(`answer.combinations_generated = ${same}`);
    await run("validatedVersionsPaint()");
    assert.doesNotMatch(run("card.innerHTML"), /Tested combinations ·/);
  }
});

test("Validated only offers one planned destination and ignores untested upstream releases", () => {
  const run = page(), card = run("componentsCard");
  const spec = {parts:{k3s:"v1", cdi:"v1.66"},host:{kernel:"k",sysctls:{}},topology:"three-server-ha"};
  const target = {...spec,id:"next",parts:{k3s:"v2", cdi:"v1.67"}};
  run(`STATE.data.validated = {settings:{platform:"validated"},combinations:[${JSON.stringify(target)}]};
    STATE.data.kernelUpdates = {hosts:{one:{kernel_update:{reason:"CI has not published a signed kernel upgrade."}}}}`);
  const report = {installed_combination:{spec,run:"installed",move:{status:"current"}},
    components:[{id:"cdi", name:"CDI", installed:"v1.66",behind:true,newest:"v1.99",versions_note:"CI diagnostic"}]};
  const current = card(report,true);
  assert.match(current,/No newer tested update/);
  assert.doesNotMatch(current,/CI |v1\.99|Review update|componentUpgrade|No matching test/);
  report.installed_combination.move = {status:"needs-tests",target_id:"next",steps:2,untested:1};
  const next = card(report,true);
  assert.match(next,/Tested update available[\s\S]*k3s v2 · CDI v1\.67[\s\S]*1 untested step[\s\S]*reviewCombinationMove/);
  assert.doesNotMatch(next,/No newer|startCombinationMove|v1\.99/);
  report.installed_combination = {waiting_for:"host-a",reason:"host-a must be Ready to verify its running versions."};
  const paused = card(report,true);
  assert.match(paused,/Update check paused[\s\S]*Check again when host-a is back online/);
  report.installed_combination = {no_catalogue:true,reason:"No signed combination has been published for this cluster."};
  assert.match(card(report,true),/No newer tested update/);
  assert.doesNotMatch(paused,/No newer|reviewCombinationMove/);
  run('STATE.data.validated.settings.platform = "custom"');
  assert.match(card(report,true),/Available updates/);
});

test("mixed kernels show which hosts differ, what to do and only a real signed offer", () => {
  const run = page(), card = run("componentsCard");
  const kernel = {"k3s-1":"7.0.0-43-generic","k3s-3":"7.0.0-38-generic","k3s-2":"7.0.0-38-generic"};
  const hosts = Object.fromEntries(Object.entries(kernel).map(([name,k]) => [name,{kernel:k,kernel_update:{no_match:true,reason:"held"}}]));
  const report = {installed_combination:{host_differences:{kernel},reason:"Hosts differ."},
    components:[{name:"Longhorn",id:"longhorn",installed:"v1.13.0",installed_validation:{status:"unknown"}}],
    pairs:[finding("info","Unknown compatibility"),{status:"outside",title:"Known risk"}]};
  report.pairs[0].status = "unchecked";
  run(`STATE.data.validated = {settings:{platform:"validated"}}; STATE.data.kernelUpdates = {hosts:${JSON.stringify(hosts)}}`);
  const html = card(report,true);
  assert.match(html,/No newer tested update[\s\S]*k3s-1[\s\S]*7.0.0-43-generic[\s\S]*k3s-2, k3s-3[\s\S]*7.0.0-38-generic/);
  assert.match(html,/Keep the current versions/);
  assert.match(html,/Known risk/);
  assert.match(html,/lhV2Upgrade/);
  assert.doesNotMatch(html,/osUpdatesReview|Unknown compatibility|No test result|Hosts differ/);
  report.installed_combination.newer_set = {id:"candidate",kernel:"7.0.0-48-generic",changes:{cdi:"v1.67.0",multus:"4.3.214"},requires_disk_check:true};
  const preview = card(report,true);
  assert.match(preview,/Newer tested set[\s\S]*7.0.0-48-generic · CDI v1.67.0 · Multus 4.3.214[\s\S]*reviewCombinationMove[\s\S]*Move to tested set/);
  assert.doesNotMatch(preview,/osUpdatesReview|componentUpgrade|startCombinationMove|No newer/);
  run('STATE.data.kernelUpdates.hosts["k3s-3"].kernel = "old"');
  assert.doesNotMatch(card(report,true), /No newer tested update/);
  run('STATE.data.kernelUpdates.hosts["k3s-3"].kernel = "7.0.0-38-generic"; STATE.data.kernelUpdates.checking = {running:true}');
  assert.match(card(report,true), /Checking for tested updates/);
  run('STATE.data.kernelUpdates.checking = {}; STATE.data.kernelUpdates.hosts["k3s-2"].kernel_update = {from:"7.0.0-38-generic",kernel:"7.0.0-43-generic",source_id:"a",target_id:"b"}');
  assert.match(card(report,true), /Tested kernel update available[\s\S]*osUpdatesReview/);
  assert.doesNotMatch(card(report,true), /Upgrade unavailable/);
  report.installed_combination.host_differences.arch = {"<host>":"amd64","k3s-2":"<arm64>"};
  const blocked = card(report,true);
  assert.match(blocked,/Update check paused[\s\S]*CPU architecture/);
  assert.doesNotMatch(blocked,/<host>|<arm64>|osUpdatesReview|No newer/);
});

test("a direct offer uses the component review and an ongoing job replaces the action", () => {
  const run = page(), card = run("componentsCard");
  run('STATE.data.validated = {settings:{platform:"validated"},combinations:[{id:"new",parts:{cdi:"v2"}}]}');
  const report = {components:[{id:"cdi", name:"CDI", installed:"v1", next:"v2", tested_upgrade:{combination:"new"}}],
    installed_combination:{move:{status:"direct",steps:1,target_id:"new"}}};
  assert.match(card(report,true),/CDI v2[\s\S]*componentUpgrade/);
  run('STATE.data.operations = [{id:"one",kind:"platform-upgrade",status:"running",title:"Upgrade CDI to v2"}]');
  const active = card(report,true);
  assert.match(active,/Update in progress[\s\S]*View job/);
  assert.doesNotMatch(active,/Review update/);
});

test("a signed Longhorn warning opens storage review and describes the recovery separately", () => {
  const run = page(), card = run("componentsCard");
  const spec = {parts:{longhorn:"v1.13.0"}, host:{kernel:"7"},topology:"three-server-ha"};
  const target = {...spec,parts:{longhorn:"v1.13.1"},id:"next",install_run:"install",rolling_run:"roll",recovery_seconds:42};
  const offer = {storage_review:"inventory",disk_count:6,combination:"next",install_run:"install",rolling_run:"roll"};
  run(`STATE.data.validated = {settings:{platform:"validated"},combinations:[${JSON.stringify(target)}]}`);
  const report = {components:[{id:"longhorn",name:"Longhorn",installed:"v1.13.0",next:"v1.13.1",tested_upgrade:offer}],
    installed_combination:{spec,move:{status:"unavailable"},conditional:[{target,reason:"Review separately."}]}};
  const html = card(report,true);
  assert.match(html,/Longhorn update available[\s\S]*componentUpgrade[\s\S]*Review Longhorn/);
  assert.doesNotMatch(html,/No newer tested|reviewCombinationMove/);
  const details = run("platformCombinationReview")(offer,spec);
  assert.match(details,/42 seconds[\s\S]*6 disks[\s\S]*upgrade itself was not tested/);
  assert.doesNotMatch(details,/passed a fresh install/);
  assert.equal(run("platformCombinationReview")({...offer,rolling_run:"another"},spec),"");
});

test("a disk requirement blocks a tested offer until the cluster has enough space", () => {
  const run = page(), card = run("componentsCard");
  run('STATE.data.validated = {settings:{platform:"validated"}}');
  const item = {target:{id:"next",rolling_run:"proof",parts:{cdi:"v2"}},disk_check:{state:"low",reason:"Free 8 GiB."}};
  const report = {installed_combination:{move:{status:"unavailable"},conditional:[item]}};
  assert.match(card(report,true),/Free 8 GiB/);
  assert.doesNotMatch(card(report,true),/No newer|reviewCombinationMove/);
  item.disk_check = {state:"ready",count:3};
  assert.match(card(report,true),/CDI v2[\s\S]*reviewCombinationMove[\s\S]*Review update and disk space/);
});

test("a signed kernel offer or a live error takes priority over an empty platform plan", () => {
  const run = page(), card = run("componentsCard");
  const report = {components:[],installed_combination:{move:{status:"current"}}};
  run(`STATE.data.validated = {settings:{platform:"validated"}};
    STATE.data.kernelUpdates = {hosts:{one:{kernel_update:{from:"k1",kernel:"k2",source_id:"a",target_id:"b"}}}}`);
  assert.match(card(report,true),/Tested kernel update available[\s\S]*osUpdatesReview/);
  run('STATE.data.kernelUpdateError = true; STATE.data.kernelUpdates = null');
  assert.match(card(report,true), /Update check incomplete/);
  assert.doesNotMatch(card(report,true), /No newer tested update/);
});

test("validated sets show local storage requirements, evidence links and a guarded review", () => {
  const run = page();
  const target = {id:"guarded", topology:"three-server-ha",host:{os:"ubuntu",release:"26.04",arch:"amd64",kernel:"7.0.0-48-generic"},
    kernel_package_version:"7.0.0-48.48",homestead:"2.9.0",parts:{k3s:"v1.37.3+k3s1"},blocked_volumes:["rwx"],recovery_seconds:129,
    install_run:"https://github.com/homestead-lab/homestead/actions/runs/42",rolling_run:"https://github.com/homestead-lab/homestead/actions/runs/43",
    upgrades_from:[], tested:"2026-12-13"};
  const installed = {spec:target,move:{status:"unavailable",reason:"No tests"},conditional:[{target,disk_count:3}]};
  const offer = run("conditionalOffer")(installed);
  assert.match(offer,/Validated update/);
  assert.match(offer,/This cluster[\s\S]*Enough space/);
  assert.match(offer,/<details[^>]*data-disclosure="test-guarded">\s*<summary>Storage requirements[\s\S]*free space/);
  assert.doesNotMatch(offer,/simulated low disk space|2m 9s/);
  assert.doesNotMatch(offer,/ui-callout warn|This cluster needs more/);
  const local = run("localDiskStatus");
  assert.equal(local(null),"");
  assert.match(local({state:"low",reason:"disk3 needs 5 GiB more free space."}),/ui-callout warn[\s\S]*This cluster[\s\S]*disk3 needs 5 GiB/);
  assert.doesNotMatch(local({state:"unknown",reason:"No readings"}),/ui-callout warn|Enough space|needs more disk space/);
  assert.match(offer,/runs\/42[\s\S]*runs\/43/);
  assert.match(offer,/Review update/);
  assert.equal(run("combinationMoveStatus")(installed), "");
  run(`STATE.data.components = {installed_combination:${JSON.stringify(installed)}}; STATE.data.validated = {settings:{platform:"validated"}}`);
  const html = run("combinationCatalogue")([target]);
  assert.match(html,/Validated/);
  assert.match(html,/reviewCombinationMove/);
  assert.doesNotMatch(html,/showCombinationPath|Conditional set/);
  run('STATE.data.components.installed_combination.conditional[0].disk_check = {state:"low",reason:"disk3 needs 5 GiB more free space."}');
  const blocked = run("combinationCatalogue")([target]);
  assert.match(blocked,/disk3 needs 5 GiB/);
  assert.doesNotMatch(blocked,/reviewCombinationMove/);
});

test("conditional updates show recovery evidence and need their own consent", async () => {
  const run = page();
  const target = {id:"conditional", topology:"three-server-ha",host:{os:"ubuntu",release:"26.04",arch:"amd64",kernel:"7.0.0-48-generic"},
    homestead:"2.9.0",parts:{k3s:"v1.37.3+k3s1"},blocked_volumes:["rwx"],recovery_seconds:121};
  const offer = run("conditionalOffer");
  assert.match(offer({conditional:[{target,disk_count:6}]}), /Conditional set[\s\S]*Enough space[\s\S]*Storage requirements[\s\S]*Review conditional update/);
  const held = offer({conditional:[{target,reason:"Need 20 GiB more space."}]});
  assert.match(held,/Need 20 GiB/);
  assert.doesNotMatch(held,/Review conditional update/);
  run(`globalThis.result = {}; globalThis.disk = {checked:false}; globalThis.button = {};
    globalThis.sent = []; $ = id => id === "#comboMoveResult" ? result : disk;
    api = async (path, options) => { sent.push(JSON.parse(options.body)); return {operation:"conditional"} };
    toast = () => {}; closeModal = () => {}; clusterComponentsPaint = () => {};`);
  await run('startCombinationMove(button,"move","hash",false,true)');
  assert.equal(run("sent.length"), 0);
  await run('disk.checked=true; startCombinationMove(button,"move","hash",false,true)');
  assert.equal(run("sent[0].accept_disk_risk"), true);
});

test("Custom compares stable and tested versions and submits only the selected changes for review", async () => {
  const run = page();
  run(`globalThis.nodes = {}; globalThis.mode = {value:"latest"};
    $ = id => id.startsWith("input") ? mode : (nodes[id] ||= {});
    $$ = () => [{dataset:{upgradePart:"cdi"},value:"1"}];
    modalIsOpen = () => true; modal = (_, html) => {globalThis.rendered = html};
    globalThis.choices = {installed:{cdi:"v1.66.1",longhorn:"v1.13.0"},versions:{cdi:["v1.67.0"]},
      current:["7.0.0-43-generic","7.0.0-43.43"],kernels:[],tested:null,
      latest:{parts:{cdi:"v1.67.0",longhorn:"v1.13.0"},kernel:["7.0.0-43-generic","7.0.0-43.43"],tested_id:""}};
    globalThis.sent=[]; api = async (_,o) => {
      const body = JSON.parse(o.body); sent.push(body);
      return body.choices ? choices : {id:"review",checksum:"pin",target_pin:{untested:true},
        steps:[{part:"cdi",from:"v1.66.1",to:"v1.67.0",combination:null}]};
    }`);
  await run("openClusterUpgrade()");
  assert.match(run("rendered"), /Latest stable versions[\s\S]*value="tested"[^>]*disabled[\s\S]*Choose individual versions/);
  assert.match(run("nodes['#clusterUpgradeSummary'].innerHTML"), /v1.67.0/);
  run("mode.value='select';clusterUpgradeChanged()");
  assert.match(run("nodes['#clusterUpgradeFields'].innerHTML"), /Keep v1.66.1/);
  await run("reviewClusterUpgrade()");
  assert.equal(run("sent[1].custom.parts.longhorn"),"v1.13.0");
  assert.equal(run("sent[1].custom.parts.cdi"),"v1.67.0");
  assert.match(run("rendered"), /Untested destination[\s\S]*comboDestination[\s\S]*comboMoveStart[^>]*disabled/);
  assert.doesNotMatch(run("rendered"), /comboMoveConsent|Validated only stays on/);
  run("globalThis.button={};toast=closeModal=clusterComponentsPaint=()=>{}");
  const start = 'startCombinationMove(button,"review","pin",false,false,false,false,true)';
  await run(start);
  assert.equal(run("sent.length"), 2);
  run("nodes['#comboDestination'].checked=true");
  await run(start);
  assert.equal(run("sent[2].accept_destination && sent[2].accept_untested"), true);
});

test("upgrade shows cleanup and capacity before the later approvals, with readable steps", () => {
  const run = page();
  const html = run("combinationRestartIssues")([
    {node:"node-b",checks:[{kind:"drain-replica-data",text:"13 directories need review.",names:["pvc-123"]},
      {kind:"one-copy-left",remaining:{vol:"lab/store"}}]},
    {node:"Storage",kind:"disk-space",reason:"Free 80 GiB on node-c"}
  ],"target",{downtime:{host:{disk:{claim:"lab/stopped"}}},remaining:{other:{vol:"lab/store"}}});
  assert.match(html,/2 issues[\s\S]*13 directories[\s\S]*Review cleanup[\s\S]*80 GiB[\s\S]*Approval needed later/);
  assert.match(html,/lab\/stopped[\s\S]*1 volume will temporarily/);
  assert.doesNotMatch(html,/pvc-123|Tick or remove|comboMoveStart/);
  const steps = run("combinationBlockedSteps")([{node:"host",part:"kernel",from:"old",to:"new"},{part:"cdi",from:"1",to:"2"}]);
  assert.match(steps,/1\. Restart host[\s\S]*old → new[\s\S]*2\. CDI[\s\S]*1 → 2/);
});

test("cleanup names the volume, escapes names and only offers verified directories", () => {
  const html = page()("replicaCleanupRows")([{name:"<id>",claim:"lab/<a>",copies:2},
    {name:"test",claim:"lab/b",why:"Keep this data for recovery."}]);
  assert.match(html,/copyReview0[\s\S]*2 healthy copies[\s\S]*lab\/b[\s\S]*Keep this data/);
  assert.doesNotMatch(html,/<a>|<id>|copyReview1| checked/);
});

test("restart review separates idle disks from active volumes and links to the exact copy settings", () => {
  const issues = page()("combinationRestartIssues");
  const disk = (claim, detached) => ({ storage:{claim, copies_wanted:1, detached, state: detached ? "detached" : "attached"} });
  const html = issues([{node:"k3s-2",checks:[disk("lab/store",false)]},
    {node:"k3s-3",checks:[disk("lab/vm-disk",true),{text:"A second issue <unread>"}]}]);
  assert.match(html,/Longhorn prevents a restart/);
  assert.match(html,/lab\/store[\s\S]*In use[\s\S]*interrupt access/);
  assert.match(html,/lab\/vm-disk[\s\S]*Detached[\s\S]*start the VM/);
  assert.equal(html.split("Review copies").length-1,2);
  assert.match(html,/volume:.*vm-disk/);
  assert.match(html,/A second issue/);
  assert.doesNotMatch(html,/<unread>|startCombinationMove|accept_one_remaining/);
  const mixed = issues([{node:"k3s-3",checks:[
    {...disk("lab/vm-disk",true),downtime:{claim:"lab/vm-disk"}},{text:"A rebuild is still running"}
  ]}]);
  assert.match(mixed,/lab\/vm-disk[\s\S]*approve temporary downtime/);
  assert.match(mixed,/A rebuild is still running/);
  assert.doesNotMatch(mixed,/Review copies|Set Copies|start the VM|extra copy/);
});

test("downtime review names the host, explains the cluster rule and requires its own confirmation", async () => {
  const run = page();
  const html = run("combinationDowntimeReview")({
    "k3s-2":{a:{claim:"lab/homestead-objectstore",workload:"Deployment/lab/homestead-objectstore"}},
    "k3s-3":{b:{claim:"lab/w11-test-disk"}}
  });
  assert.match(html,/lab\/homestead-objectstore.*k3s-2[\s\S]*Backup storage pauses/);
  assert.match(html,/lab\/w11-test-disk.*k3s-3[\s\S]*Disk already detached/);
  assert.match(html,/across the cluster[\s\S]*comboDowntime/);
  run(`globalThis.sent=[]; globalThis.result={}; globalThis.button={}; globalThis.allow={checked:false};
    $=id=>id==="#comboMoveResult"?result:id==="#comboDowntime"?allow:{checked:true};
    api=async(path,opts)=>{sent.push(JSON.parse(opts.body));throw Error('stopped')}`);
  await run('startCombinationMove(button,"review","check",false,false,true,true,false,true)');
  assert.equal(run("sent.length"),0);
  await run('allow.checked=true;startCombinationMove(button,"review","check",false,false,true,true,false,true)');
  assert.equal(run("sent[0].accept_downtime"),true);
});

test("storage review estimates bytes, defaults to existing snapshots and requires explicit permission to take new ones", async () => {
  const run = page();
  const html = run("moveStorageReview")({volumes:[
    {namespace:"lab",claim:"media",head:4*2**30,unchecked:2**30,check:true,snapshot:true},
    {namespace:"lab",claim:"data",head:2**30,unchecked:0,check:false,snapshot:true}]});
  assert.match(html,/value="check"[\s\S]*value="snapshot"[\s\S]*value="skip"/);
  assert.match(html,/1.0 GiB to read per copy/);
  assert.match(html,/6.0 GiB to read per copy/);
  assert.match(html,/Reduce copying after restarts[\s\S]*skip copying unchanged data[\s\S]*A snapshot captures data/);
  assert.match(html,/Read 5.0 GiB per copy including 4.0 GiB of recent changes/);
  assert.match(html,/upgrade starts automatically after checks pass/);
  assert.doesNotMatch(html,/Recommended|New snapshot ·/);
  assert.match(html,/No cleanup is needed/);
  assert.match(html,/each copy keeps the old blocks/);
  assert.match(html,/Jobs → completed upgrade → Review snapshot cleanup/);
  assert.match(html,/Create and keep 2 one-time snapshots/);
  run(`globalThis.sent=[]; globalThis.els={"#comboPreparation":{value:"check"},"#comboSnapshotConsent":{checked:false},
    "#comboMoveStart":{},"#comboRestarts":{checked:true},"#comboMoveResult":{}};
    $=id=>els[id]; api=async(_,opts)=>{sent.push(JSON.parse(opts.body));throw Error("done")};
    globalThis.start=()=>startCombinationMove(els["#comboMoveStart"],"id","pin",false,false,true,false,false,false,true);`);
  await run("moveConsentChanged(); start()");
  assert.equal(run("sent[0].preparation"),"check");
  assert.equal(run("sent[0].create_snapshot"),undefined);
  await run('els["#comboPreparation"].value="snapshot"; moveConsentChanged(); start()');
  assert.equal(run("sent.length"),1);
  await run('els["#comboSnapshotConsent"].checked=true; moveConsentChanged(); start()');
  assert.equal(run("sent[1].create_snapshot"),true);
  await run('els["#comboPreparation"].value="skip"; moveConsentChanged(); start()');
  assert.equal(run("sent[2].preparation"),"skip");
  assert.equal(run("sent[2].create_snapshot"),undefined);
});

test("rolling reviews name each host, require restart approval and withhold Start when blocked", async () => {
  const run = page();
  run(`globalThis.loading = {}; $ = () => loading; modalIsOpen = () => true;
    modal = (_, html) => { globalThis.rendered = html };
    globalThis.plan = {id:"review",checksum:"pin",target_pin:{},steps:[
      {part:"kernel",node:"k3s-1",from:"7.0.0-43",to:"7.0.0-48",combination:null}]};
    api = async () => plan`);
  await run("reviewCombinationMove('candidate')");
  assert.match(run("rendered"), /Restart k3s-1[\s\S]*Untested upgrade[\s\S]*comboRestarts[\s\S]*comboMoveConsent[\s\S]*comboMoveStart[^>]*disabled/);
  await run('plan.first_host={name:"k3s-1",wait:86400};reviewCombinationMove("candidate")');
  assert.match(run("rendered"), /checks k3s-1 for 24 hours before updating the next host/);
  await run('plan.remaining={"k3s-1":{"pvc-1":"lab/media"}};reviewCombinationMove("candidate")');
  assert.match(run("rendered"),/lab\/media[\s\S]*second failure[\s\S]*comboOneCopy/);
  await run('plan.blocked = [{node:"k3s-1",reason:"Wait for storage"}];reviewCombinationMove("candidate")');
  assert.match(run("rendered"), /Wait for storage[\s\S]*Check again/);
  assert.doesNotMatch(run("rendered"), /comboMoveStart|startCombinationMove/);
  run(`globalThis.sent=[]; globalThis.result={}; globalThis.button={};
    globalThis.restart={checked:false}; $ = id => id==="#comboMoveResult" ? result : id==="#comboRestarts" ? restart : {checked:true};
    api = async (path,opts) => {sent.push(JSON.parse(opts.body));throw Error("stopped")}`);
  await run('startCombinationMove(button,"review","pin",true,true,true)');
  assert.equal(run("sent.length"),0);
  await run('restart.checked=true;startCombinationMove(button,"review","pin",true,true,true)');
  assert.equal(run("sent[0].accept_restarts"),true);
});

test("starting a move with an untested step requires consent tied to the reviewed plan", async () => {
  const run = page();
  run(`globalThis.result = {}; globalThis.consent = {checked:false}; globalThis.button = {};
    globalThis.sent = []; $ = id => id === "#comboMoveResult" ? result : consent;
    api = async (path, options) => { sent.push([path,JSON.parse(options.body)]); return {operation:"move-1"} };
    toast = () => {}; closeModal = () => {}; clusterComponentsPaint = () => {};`);
  await run('startCombinationMove(button,"move-1","proof",true)');
  assert.equal(run("sent.length"), 0);
  assert.match(run("result.textContent"), /Confirm the untested steps/);
  run("consent.checked = true");
  await run('startCombinationMove(button,"move-1","proof",true)');
  assert.deepEqual(JSON.parse(run("JSON.stringify(sent)")), [["/api/cluster/components/move/start",
    {id:"move-1",checksum:"proof",confirm:true,accept_untested:true}]]);
});
const check = (verdict, findings) => ({ to: "v1.37.1+k3s1", verdict, findings, checked: "2026-10-23" });
const row = c => ({ id: "cluster", name: "k3s", installed: "v1.36.4+k3s1", newest: "v1.37.1+k3s1", next: "v1.37.1+k3s1",
  behind: true, how: "suc", ...c });

test("Latest stable shows one reachable plan, hides individual prompts and keeps failed checks distinct", async () => {
  const run = page();
  run(`globalThis.host={}; globalThis.counter=0; $ = () => host; can = () => true;
    globalThis.report=STATE.data.components={strategy:"latest",installed_combination:{},components:[
      {id:"cdi",name:"CDI",installed:"v1.66.1",next:"v1.66.2",behind:true,how:"helmchart"}]};
    globalThis.result={installed:{cdi:"v1.66.1"},current:["abi","1"],latest:{kernel:["abi","1"],parts:{cdi:"v1.67.0"}}};
    api = async (_,o) => {counter++; if(!JSON.parse(o.body).latest)throw Error("wrong request");return result}`);
  await run("checkStableUpgrade()");
  await run("checkStableUpgrade()");
  assert.equal(run("counter"),1);
  const html = run("componentsCard(report,true)");
  assert.match(html,/Stable cluster upgrade available[\s\S]*v1.67.0[\s\S]*reviewStableUpgrade/);
  for (const view of [html,run("componentsCard(report)")]) assert.doesNotMatch(view,/v1.66.2|componentUpgrade\(|openClusterUpgrade/);
  run('stableOffers.set(report,{latest:null})');
  assert.match(run("componentsCard(report,true)"),/No newer stable cluster upgrade/);
  run('stableOffers.set(report,{error:"No common kernel"})');
  assert.match(run("componentsCard(report,true)"),/Upgrade check paused[\s\S]*No common kernel/);
  assert.doesNotMatch(run("componentsCard(report,true)"),/reviewStableUpgrade|No newer stable/);
  run('STATE.data.validated={settings:{platform:"custom",host:"any"},strategy:"custom"}');
  assert.match(run("componentsCard(report,true)"),/openClusterUpgrade[\s\S]*componentUpgrade/);
});

test("the Updates settings use one policy and confirm custom before enabling it", async () => {
  const run = page();
  run("globalThis.card = {}; $ = () => card; globalThis.api = async () => ({settings:{platform:'validated',host:'any'},generated:'2026-12-10',source:'built-in'})");
  await run("validatedVersionsPaint()");
  const html = run("card.innerHTML");
  assert.match(html, /aria-pressed="true"[^>]*>Validated only/);
  assert.match(html, /aria-pressed="false"[^>]*>Custom/);
  assert.match(html, /Cluster upgrade strategy[\s\S]*aria-pressed="false"[^>]*>Latest stable/);
  assert.doesNotMatch(html, /name="vv_host"|Newest kernels/);
  assert.match(html, /kernel and platform versions tested together/);
  assert.match(html, /Kernel updates also require a test that restarts one host at a time/);
  run('globalThis.modal = (_, html) => card.innerHTML = html; api = () => { throw Error("Custom saved before confirmation") }; chooseVersionPolicy("custom")');
  assert.match(run("card.innerHTML"), /Keep validated only/);
  assert.match(run("card.innerHTML"), /Allow custom versions/);
  assert.match(run("card.innerHTML"), /interrupt apps, VMs or storage/);
  run('chooseVersionPolicy("latest")');
  assert.match(run("card.innerHTML"), /Use latest stable/);
  run(`api = async () => ({strategy:'latest',settings:{platform:'custom',host:'any'},generated:'2026-12-13'})`);
  await run("validatedVersionsPaint()");
  assert.match(run("card.innerHTML"), /aria-pressed="true"[^>]*>Latest stable/);
  assert.match(run("card.innerHTML"), /may not have been tested together/);
});

test("catalogue distinguishes identical component versions on different kernels and only lists outgoing signed tests", () => {
  const run = page(), link = "https://github.com/homestead-lab/homestead/actions/runs/1234";
  const base = {id:"old", tested:"2026-12-11", install_run:link, homestead:"2.9.1", topology:"three-server-ha",
    parts:{k3s:"v1", "kube-vip":"0.11.1"}, host:{os:"ubuntu",release:"26.04",arch:"amd64",kernel:"7.0.0-44",sysctls:{"kernel.example":"0"}},
    upgrades_from:[]};
  const next = {...base,id:"new",parts:{...base.parts,"kube-vip":"0.11.2"},upgrades_from:[{id:"old",run:link}]};
  const other = {...base,id:"other",host:{...base.host,kernel:"7.0.0-45"}};
  run("STATE.data.validated = " + JSON.stringify({combinations:[base, next, other]}));
  const browse = run("combinationCatalogue"), review = run("platformCombinationReview");
  const html = browse([base,next,other],"old");
  assert.match(html,/Three k3s servers/);
  assert.match(html,/kernel.example = 0/);
  assert.match(html,/Tested together/);
  assert.match(html,/View install and app tests/);
  assert.match(html,/Upgrade tested/);
  assert.match(browse([base,next,other],"other"),/No passing upgrade test/);
  const offer = {source_id:"observed-live-fingerprint",combination:"new",install_run:link};
  const targetOnly = review(offer, base);
  assert.match(targetOnly,/Installed[\s\S]+After update[\s\S]+0.11.1[\s\S]+0.11.2/);
  assert.match(targetOnly,/Tested together[\s\S]+No passing upgrade test/);
  assert.doesNotMatch(targetOnly,/Upgrade tested|Custom update/);
  assert.match(review({...offer, run:link,upgrade_source:"old"}, base), /Upgrade tested/);
  assert.equal(review({...offer, run:link,upgrade_source:"other"}, base),"");
  assert.equal(review({...offer, install_run:link + "5"}, base),"");
  assert.equal(review(offer, null),"");
  assert.equal(run("rollingKernelReview")("old","new",link),"", "a platform upgrade or install run cannot authorize a rolling kernel review");
  const kernelTarget = {...other,kernel_upgrades_from:[{id:"old",run:link,from_version:"44.1",to_version:"45.1"}],kernel_package_version:"45.1"};
  run("STATE.data.validated.combinations = " + JSON.stringify([base,kernelTarget]));
  assert.match(run("rollingKernelReview")("old","other",link), /Rolling upgrade tested[\s\S]+44\.1[\s\S]+45\.1/);
  assert.doesNotMatch(browse([]),/Signed combination|Tested together/);
});

test("a component row separates tested combinations and migration evidence from held updates", () => {
  const reason = page()("componentReason");
  const install = "https://github.com/homestead-lab/homestead/actions/runs/1234", upgrade = install + "5";
  assert.match(reason(row({tested_upgrade:{install_run:install,run:upgrade}})), /1234">Tested together[\s\S]+12345">Upgrade tested/);
  const targetOnly = reason(row({tested_upgrade:{install_run:install}}));
  assert.match(targetOnly,/Tested together[\s\S]+No passing upgrade test published/);
  assert.doesNotMatch(targetOnly,/held|Upgrade tested/);
  const held = reason(row({next:"",versions_note:"No tested upgrade path matches this cluster.",held:[{version:"v1.37.1",status:"untested"}]}));
  assert.match(held, /No tested upgrade path/);
  assert.doesNotMatch(held, /not tested yet/);
});

test("a Settings kernel offer groups hosts and an empty Custom offer cannot create an action", () => {
  const run = page(), card = run("componentsCard");
  const install = {spec:{parts:{k3s:"v1"},topology:"three-server-ha",homestead:"2.9.1",
    host:{os:"ubuntu",release:"26.04",arch:"amd64",kernel:"7.0.0-44",sysctls:{}}},reason:"No signed test matches."};
  const offer = {kernel:"7.0.0-45",from:"7.0.0-44",source_id:"a",target_id:"b",version:"45.1"};
  const hosts = {one:{kernel_update:offer}, two:{kernel_update:offer}, three:{kernel_update:{reason:"No signed kernel upgrade.",pending_package:"linux-image-7.0.0-45-generic"}},
    four:{kernel_update:{reason:"No signed kernel upgrade."}}};
  run("STATE.data.kernelUpdates = " + JSON.stringify({hosts}));
  const html = card({components:[],installed_combination:install}, true);
  assert.match(html,/No matching test/);
  assert.match(html,/Roll one host at a time/);
  assert.match(html,/osUpdatesReview\(\[&#34;one&#34;,&#34;two&#34;\]\)|osUpdatesReview\(\[&quot;one&quot;,&quot;two&quot;\]\)/);
  assert.match(html,/Kernel held/);
  assert.match(html,/No tested upgrade available/);
  assert.equal((html.match(/Kernel held/g)||[]).length,1);
  run("STATE.data.kernelUpdates = {hosts:{one:{kernel_update:{}}}}");
  assert.doesNotMatch(card({components:[],installed_combination:install}, true), /Review kernel update|Kernel held/);
});

test("the upgrade sends the exact source and target IDs from the review", async () => {
  const run = page();
  run('globalThis.sent = []; globalThis.api = async (path, opts) => {if(opts) sent.push(JSON.parse(opts.body)); return {components:[]}}; globalThis.toast = () => {}');
  await run('componentUpgradeGo("cdi", "v1.67.0", {source_id:"source",target_id:"destination"})');
  assert.deepEqual(JSON.parse(run("JSON.stringify(sent)")), [{component:"cdi",to:"v1.67.0",source_id:"source",target_id:"destination"}]);
});

test("test details distinguish recorded, mixed and missing versions", () => {
  const compare = page()("platformTestComparison");
  const entry = {installed_with:{k3s:"v1.37.1+k3s1", multus:"v4.3.118"}, test_environment:{kernel:"7.0.0-44-generic"}};
  const report = {distribution:"k3s", components:[row({nodes:{a:"v1.36.1+k3s1", b:"v1.37.1+k3s1"}}), {id:"cdi", name:"CDI", installed:"v1.67.0"}]};
  const html = compare(entry, report, [{kernel:"7.0.0-43-generic"}]);
  assert.match(html, /v1\.36\.1\+k3s1, v1\.37\.1\+k3s1/);
  assert.match(html, /multus.*?v4\.3\.118.*?Not reported/);
  assert.match(html, /CDI.*?Not recorded.*?v1\.67\.0/);
  assert.match(html, /7\.0\.0-44-generic.*?7\.0\.0-43-generic/);
  assert.equal((html.match(/>Different</g) || []).length, 2);
  assert.match(compare({}, null, []), /no recorded platform inventory/);
  assert.doesNotMatch(html, /Passed|Verified/);
});

test("the optional version browser includes only confirmed individual test results", () => {
  const results = page()("platformTestResults");
  const rows = [{version:"inconclusive",status:"untested",inconclusive:true},{version:"bad-version",status:"bad"}];
  assert.equal(results({Multus:rows, RKE2:[]}), "");
  const html = results({Multus:[...rows,{version:"v4.3.118",status:"validated"}]});
  assert.match(html, /v4\.3\.118[\s\S]*Compare versions/);
  assert.doesNotMatch(html, /inconclusive|bad-version/);
});

test("one release service failure is shown once with every affected component", () => {
  const card = page()("componentsCard");
  const data = {components:["CDI","Multus"].map(name => row({id:name.toLowerCase(), name, next:null, behind:false, error:"Service <offline>"}))};
  for (const settings of [true,false]) {
    const html = card(data, settings);
    assert.match(html, /Check again for CDI, Multus/);
    assert.equal(html.split("Service &#60;offline&#62;").length, 2);
    assert.doesNotMatch(html, /up to date|<offline>/);
  }
});

test("an upgradable row says the verdict and its top finding when it asks for attention", () => {
  const card = page()("componentsCard");
  const blocked = card({ components: [row({ check: check("blocked", [finding("info", "Fine"), finding("block", "KubeVirt 1.9 is not tested on Kubernetes 1.37")]) })] });
  assert.match(blocked, /ui-chip warn[^"]*">Confirmation required</);
  assert.match(blocked, /KubeVirt 1\.9 is not tested on Kubernetes 1\.37/);
  const clear = check("clear", [finding("info", "Fine")]);
  assert.doesNotMatch(card({ components: [row({ check: clear })] }), /No known breaks</, "a reassuring verdict stays off the row");
  assert.match(page()("componentCheckSection")(clear), /ui-chip ok[^"]*">No known breaks</, "the review always shows it");
});

test("a problem already true and left as it is reads as no new problems, with its own level", () => {
  const f = finding("already", "KubeVirt 1.9 is already untested on Kubernetes 1.37, and this upgrade does not change that");
  const unchanged = { ...check("unchanged", [f]), to: "v1.37.2+k3s1" };
  const html = page()("componentCheckSection")(unchanged);
  assert.match(html, /ui-chip ok[^"]*">No new problems</);
  assert.match(html, /Nothing in Homestead(?:'|&#39;)s table gets worse with v1\.37\.2\./);
  assert.doesNotMatch(html, /Worth checking|Read first/);
  const section = page()("componentCheckSection")(unchanged);
  assert.match(section, /ui-chip neutral[^"]*">Already true</);
  assert.doesNotMatch(section, /cmp_check_ack/);
  const mixed = page()("componentsCard")({ components: [row({ check: check("check", [f, finding("warn", "Something new")]) })] });
  assert.match(mixed, /Something new/);
  assert.doesNotMatch(mixed, /gets worse/);
});

test("a check with nothing checked reads as not checked, never as a pass", () => {
  const html = page()("componentCheckSection")(check("unchecked", []));
  assert.match(html, />Not checked</);
  assert.doesNotMatch(html, /ui-chip ok/);
  assert.doesNotMatch(page()("componentsCard")({ components: [row({ check: check("unchecked", []) })] }), /No known breaks/);
});

test("manifest installs offer explicit management even when their version is current", () => {
  const card = page()("componentsCard");
  const c = row({id:'cdi',name:'CDI',how:'manual',next:'',behind:false,can_manage:true});
  const html = card({components:[c]});
  assert.match(html, /Enable upgrades/);
  assert.match(html, /componentManageOperator/);
  assert.doesNotMatch(card({components:[{...c,can_manage:false}]}), /Enable upgrades/);
});

test("the review lists every finding with its source, and asks for a tick only when blocked", () => {
  const section = page()("componentCheckSection");
  const blocked = section(check("blocked", [finding("block", "Outside"), finding("info", "Fine")]));
  assert.match(blocked, /Outside/);
  assert.match(blocked, /Fine/);
  assert.match(blocked, /href="https:\/\/example\.com\/source"/);
  assert.match(blocked, /id="cmp_check_ack"/);
  assert.equal(blocked.split(">Outside<").length, 2, "show the finding title just once");
  assert.doesNotMatch(blocked, />Blocks</);
  assert.match(blocked, /Continue with this update despite the compatibility risk/);
  assert.doesNotMatch(section(check("blocked", [finding("block","Outside")]), {allowConfirmation:false}), /cmp_check_ack/);
  assert.match(blocked, /2026-10-23/);
  assert.doesNotMatch(section(check("check", [finding("warn", "Read first")])), /cmp_check_ack/);
  assert.equal(section(undefined), "", "no check, no section");
});

test("the card shows the pair running now", () => {
  const html = page()("componentsCard")({ components: [row({})], pairs: [
    { id: "kubevirt-kubernetes", status: "outside", title: "KubeVirt 1.9 on Kubernetes 1.37", detail: "d", source: "https://example.com/m" }] });
  assert.match(html, /KubeVirt 1\.9 on Kubernetes 1\.37/);
  assert.match(html, /ui-chip warn[^"]*">Not tested together</);
  assert.match(html, />COMPATIBILITY</);
});

test("the Updates insight lists a pair outside the matrix, or past Kubernetes' end of life, and nothing else", () => {
  const pair = (status, title) => ({ id: "kubevirt-kubernetes", status, title, detail: "d" });
  const rows = H.pairRows({ pairs: [pair("outside", "A"), pair("eol", "B"), pair("supported", "C"), pair("unchecked", "D")] });
  assert.deepEqual(rows.map(r => [r.title, r.severity]), [["A", "medium"], ["B", "low"]]);
  assert.deepEqual(H.pairRows(null), []);
});
