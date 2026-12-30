"use strict";
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");

function demo() {
  const nodes = {}, requests = [];
  const volume = {claim:"app", node:"host", volume:"data", namespace:"lab", token:"version",
    actions:["check","snapshot"], head:5*2**30, unchecked:3*2**30, margin:17*2**30, total:1};
  const plan = {node:"host",volumes:[volume, {claim:"private<disk>",actions:[],reason:"Excluded by policy."}]};
  const c = { console, esc:s=>String(s).replaceAll("<","&lt;"), jsArg:JSON.stringify, document:{addEventListener(){}},
    $:s=>nodes[s], childModal:()=>{nodes["#prep_list"]={};}, pushModal(){},
    modal:(title,html)=>{nodes["#prep_review"]={innerHTML:html}; nodes["#prep_start"]={};},
    api:async (url,opts)=>{requests.push([url,opts]);return opts ? {operation:{id:"queued"}} : plan;} };
  c.window=c;
  vm.createContext(c);
  for (const file of ["ui","restart-prep"]) vm.runInContext(fs.readFileSync("web/js/"+file+".js","utf8"),c);
  return {c,nodes,requests,plan};
}

test("cleanup only offers this completed move's remaining snapshots and sends no writes",async()=>{
  const {c,nodes,requests,plan}=demo();
  const job={id:"move",status:"running",move:{cleanup:{hosts:["host","b"],names:["restart-abc"]}}};
  c.STATE={data:{operations:[job]}};
  plan.volumes[0].saved=["restart-abc","restart-not-ours"];
  nodes["#prep_cleanup"]={};
  await c.reviewMoveCleanup("move");
  assert.equal(requests.length,0);
  job.status="succeeded";
  await c.reviewMoveCleanup("move");
  assert.match(nodes["#prep_cleanup"].innerHTML,/restart-abc/);
  assert.doesNotMatch(nodes["#prep_cleanup"].innerHTML,/restart-not-ours/);
  assert.equal(requests.length,1);
  assert.equal(requests[0][1],undefined);
});

test("single volume preparation offers cleanup instead of stacking another restart snapshot",async()=>{
  const {c,nodes,requests,plan}=demo();
  plan.volumes[0].saved=["restart-existing"];
  await c.restartPrep("host");
  assert.match(nodes["#prep_list"].innerHTML,/Review cleanup/);
  assert.match(nodes["#prep_list"].innerHTML,/Check existing snapshots/);
  assert.doesNotMatch(nodes["#prep_list"].innerHTML,/Include recent changes/);
  c.reviewPrep(0,"snapshot");
  assert.equal(nodes["#prep_review"],undefined);
  assert.equal(requests.length,1);
});

test("snapshot requires consent and double clicks submit one scoped job",async()=>{
  const {c,nodes,requests}=demo();
  await c.restartPrep("host");
  assert.match(nodes["#prep_list"].innerHTML,/private&lt;disk>/);
  assert.match(nodes["#prep_list"].innerHTML,/Reduce copying after restart[\s\S]*A snapshot captures[\s\S]*won’t restart any hosts/);
  c.reviewPrep(0,"snapshot");
  assert.match(nodes["#prep_review"].innerHTML,/one-time|keep this snapshot/);
  assert.match(nodes["#prep_review"].innerHTML,/Data to read per copy[\s\S]*8.0 GiB[\s\S]*Recent changes included[\s\S]*5.0 GiB/);
  assert.match(nodes["#prep_review"].innerHTML,/Restart it separately/);
  await c.submitPrep();
  assert.equal(requests.length,1);
  nodes["#prep_allow"]={checked:true};
  await Promise.all([c.submitPrep(),c.submitPrep()]);
  assert.equal(requests.length,2);
  assert.equal(requests[1][0],"/api/lh/restart-prep");
  assert.deepEqual(JSON.parse(requests[1][1].body),{node:"host",volume:"data",action:"snapshot",token:"version",create_snapshot:true});
  assert.match(nodes["#prep_review"].innerHTML,/View job/);
});

test("excluded volumes have no action and checks do not authorize a new snapshot",async()=>{
  const {c,nodes,requests}=demo();
  await c.restartPrep("host");
  c.reviewPrep(1,"snapshot");
  assert.equal(nodes["#prep_review"],undefined);
  c.reviewPrep(0,"check");
  await c.submitPrep();
  assert.equal(JSON.parse(requests[1][1].body).create_snapshot,false);
});

test("rolling review scopes consent to eligible shared volumes and never re-snapshots a prepared volume", async()=>{
  const {c,nodes,requests,plan}=demo();
  plan.node=["b","host"];
  plan.volumes.push({...plan.volumes[0],node:"b",volume:"old",saved:["restart-1"]});
  await c.restartPrep(["b","host"]);
  assert.equal(requests[0][0],"/api/lh/restart-prep?node=b&node=host");
  c.reviewPrepQueue(true);
  assert.match(nodes["#prep_review"].innerHTML,/keep 1 one-time snapshot/);
  await c.submitPrep();
  assert.equal(requests.length,1);
  nodes["#prep_allow"]={checked:true};
  await c.submitPrep();
  const body=JSON.parse(requests[1][1].body);
  assert.equal(body.create_snapshot,true);
  assert.deepEqual(body.items.map(i=>[i.volume,i.node,i.action]),[["data","host","snapshot"],["old","b","check"]]);
});

test("the existing-only queue never authorizes creating a snapshot",async()=>{
  const {c,requests}=demo();
  await c.restartPrep("host");
  c.reviewPrepQueue(false);
  await c.submitPrep();
  const body=JSON.parse(requests[1][1].body);
  assert.equal(body.create_snapshot,false);
  assert.deepEqual(body.items.map(i=>i.action),["check"]);
});

test("a late answer cannot overwrite a different dialog",async()=>{
  const {c,nodes,plan}=demo();
  let finish;
  c.api=()=>new Promise(resolve=>{finish=resolve;});
  const loading=c.restartPrep("host");
  nodes["#prep_list"]={innerHTML:"another host"};
  finish(plan);
  await loading;
  assert.equal(nodes["#prep_list"].innerHTML,"another host");
});

test("a running check links to its job and cannot start a second check",async()=>{
  const {c,nodes,plan}=demo();
  plan.active={title:"Checking disk",message:"Still checking",id:"abc"};
  await c.restartPrep("host");
  assert.match(nodes["#prep_list"].innerHTML,/View job/);
  assert.doesNotMatch(nodes["#prep_list"].innerHTML,/Include recent changes/);
  c.reviewPrep(0,"snapshot");
  assert.equal(nodes["#prep_review"],undefined);
});
