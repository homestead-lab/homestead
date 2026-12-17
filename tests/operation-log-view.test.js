"use strict";
const test = require('node:test'), assert = require('node:assert/strict'), vm = require('node:vm'), fs = require('node:fs');
function setup(status='running') {
  let frame={status,progress:20,history:[{t:'2026-01-01T12:00:00Z',s:status,p:20,m:'Copying'}],sources:[{
    title:'Disk 1 · test-disk · copy',pod:'copy-pod',kind:'disk-copy',text:'20.0% · ETA 1m 20s',
    progress:{percent:20,bytes:200000000,total_bytes:1000000000,bytes_per_second:10000000,eta_seconds:80}}]};
  const fields={'#jobSummary':{},'#modal':{classList:{contains:()=>false}},'.modalbox':{scrollTop:40}};
  let steps, pres=[], tick;
  fields['#oplogBody']={_html:'',get innerHTML(){return this._html},set innerHTML(html){this._html=html;
    steps={scrollHeight:800,scrollTop:0};pres=frame.sources.map(s=>({dataset:{source:JSON.stringify([s.pod||'',s.title])},scrollHeight:1000,scrollTop:0}));
    fields['.modalbox'].scrollTop=0;}};
  const ctx={console,Date,Math,Number,Map,STATE:{data:{operations:[]}},encodeURIComponent,
    esc:s=>String(s??'').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;'),
    $:s=>s==='#oplogBody .oplog-steps'?steps:fields[s], $$:()=>pres,
    modal:()=>{fields['#oplogFollow']={checked:true};fields['#oplogState']={}},
    setTimeout:fn=>{tick=fn;return 1},clearTimeout:()=>{},setInterval:()=>1,clearInterval:()=>{},api:async()=>frame};ctx.window=ctx;
  vm.createContext(ctx);vm.runInContext(fs.readFileSync('web/js/ui.js','utf8'),ctx);vm.runInContext(fs.readFileSync('web/js/core-format.js','utf8'),ctx);vm.runInContext(fs.readFileSync('web/js/operations.js','utf8'),ctx);ctx.renderOperations=()=>{};
  return {ctx,fields,steps:()=>steps,pres:()=>pres,tick:()=>tick,frame:value=>{frame=value},getFrame:()=>frame};
}
test('inline upgrade log reads only the selected step, follows output and stops on collapse', async () => {
  const t=setup(), requests=[], status={}, output={textContent:"",scrollHeight:200,clientHeight:200,scrollTop:0};
  const panel={dataset:{stepLog:"step 3"},open:true,isConnected:true,querySelector:s=>s==="small"?status:output};
  const data={...t.getFrame(),id:"step 3",sources:[{title:"Installer",text:"<script>unsafe()</script>"}]};
  t.ctx.api=async url=>{requests.push(url);return data;};
  t.ctx.toggleMoveLog(panel);
  await panel.stepPoll.first;
  assert.deepEqual(requests,["/api/operations/log?id=step%203"]);
  assert.match(output.textContent,/Copying[\s\S]*Installer[\s\S]*<script>/);
  assert.equal(output.innerHTML,undefined);
  assert.equal(output.scrollTop,200);
  output.scrollTop=10;output.scrollHeight=400;
  data.sources[0].text="new line";
  await t.tick()();
  assert.match(output.textContent,/new line/);
  assert.equal(output.scrollTop,10);
  panel.open=false;
  t.ctx.toggleMoveLog(panel);
  assert.equal(panel.stepPoll.stopped,true);
});

test('live log follows health checks after restart and stops before another host',async()=>{
  const t=setup(),requests=[],status={},output={textContent:""};
  const panel={dataset:{stepLog:"restart",stepParent:"upgrade"},open:true,isConnected:true,querySelector:s=>s==="small"?status:output};
  const child={id:"restart",status:"succeeded",finished_at:"2026-01-01T12:01:00Z",history:[{m:"Restart done"}]};
  const move={id:"upgrade",status:"running",move:{phase:"waiting",child:"restart"},history:[
    {t:"2026-01-01T11:59:00Z",m:"Previous host"},
    {t:"2026-01-01T12:02:00Z",m:"Checking copies"}]};
  t.ctx.api=async url=>{requests.push(url);return url.endsWith("restart")?child:move;};
  t.ctx.toggleMoveLog(panel);
  await panel.stepPoll.first;
  assert.match(output.textContent,/Restart done[\s\S]*Checking copies/);
  assert.doesNotMatch(output.textContent,/Previous host/);
  move.history.push({t:"2026-01-01T12:03:00Z",m:"Copy rebuild 70%"});
  await t.tick()();
  assert.match(output.textContent,/Copy rebuild 70%/);
  assert.equal(requests.filter(r=>r.endsWith("restart")).length,1);
  move.move.child="other";
  move.history.push({t:"2026-01-01T12:04:00Z",m:"Next host"});
  await t.tick()();
  assert.equal(panel.stepPoll.stopped,true);
  assert.doesNotMatch(output.textContent,/Next host/);
});

test('a late log cannot replace a new step and a read failure can recover',async()=>{
  const t=setup(),status={},output={textContent:""};
  const panel={dataset:{stepLog:"old"},open:true,isConnected:true,querySelector:s=>s==="small"?status:output};
  let finish;
  t.ctx.api=()=>new Promise(resolve=>{finish=resolve;});
  t.ctx.toggleMoveLog(panel);
  const old=panel.stepPoll;
  panel.dataset.stepLog="new";
  finish({id:"old",history:[{m:"wrong host"}]});
  await old.first;
  assert.equal(output.textContent,"");
  t.ctx.api=async()=>{throw Error("offline");};
  t.ctx.toggleMoveLog(panel);
  await panel.stepPoll.first;
  assert.match(status.textContent,/Retrying/);
  t.ctx.api=async()=>({id:"new",status:"succeeded",sources:[{note:"Output restricted"}]});
  await t.tick()();
  assert.equal(output.textContent,"Output restricted");
  assert.equal(panel.stepPoll.stopped,true);
});

test('Follow latest moves both steps and source output to the bottom after every repaint',async()=>{
  const t=setup();await t.ctx.operationLog('import');
  assert.equal(t.steps().scrollTop,800);assert.equal(t.pres()[0].scrollTop,1000);
  t.steps().scrollTop=0;await t.tick()();assert.equal(t.steps().scrollTop,800);
  assert.match(t.fields['#oplogBody'].innerHTML,/20\.0%.*ETA 1m 20s/s);
  assert.match(t.fields['#oplogBody'].innerHTML,/oplog-copy/);
});
test('an unchanged job log keeps its nodes, and a selection pauses new output',async()=>{
  const t=setup();await t.ctx.operationLog('import');
  const original=t.pres()[0];
  await t.tick()();
  assert.equal(t.pres()[0],original);
  t.ctx.getSelection=()=>({isCollapsed:false,containsNode:()=>true});
  t.getFrame().progress=80;
  await t.tick()();
  assert.equal(t.pres()[0],original);
  assert.match(t.fields['#oplogState'].textContent,/paused/);
  t.ctx.getSelection=()=>null;
  await t.tick()();
  assert.notEqual(t.pres()[0],original);
});
test('Pausing follow preserves steps, output identity and outer dialog position',async()=>{
  const t=setup();await t.ctx.operationLog('import');t.fields['#oplogFollow'].checked=false;
  t.steps().scrollTop=52;t.pres()[0].scrollTop=75;t.fields['.modalbox'].scrollTop=90;
  t.frame({...t.getFrame(),sources:[{title:'New events',text:'event'},...t.getFrame().sources]});await t.tick()();
  assert.equal(t.steps().scrollTop,52);assert.equal(t.pres()[0].scrollTop,0);assert.equal(t.pres()[1].scrollTop,75);
  assert.equal(t.fields['.modalbox'].scrollTop,90);
  t.fields['#oplogFollow'].checked=true;t.fields['#oplogFollow'].onchange();assert.equal(t.steps().scrollTop,800);
});
test('Finished jobs do not start polling and failed copies have no live ETA',async()=>{
  const t=setup('failed');await t.ctx.operationLog('import');assert.equal(t.tick(),undefined);
  assert.match(t.fields['#oplogBody'].innerHTML,/Copy stopped/);
  assert.doesNotMatch(t.ctx.operationCopyProgress({percent:20,eta_seconds:80},false),/ETA/);
  assert.match(t.ctx.operationCopyProgress({percent:100},true),/waiting for CDI/);
  assert.match(t.ctx.operationCopyProgress({percent:3,eta_seconds:null},true),/Estimating time left/);
});
test('whole-percentage progress cannot imply measured zero speed or an accurate ETA',()=>{
  const {ctx}=setup();
  const progress={percent:36,bytes:360000000,total_bytes:1000000000,coarse:true,bytes_per_second:0,eta_seconds:80};
  const html=ctx.operationCopyProgress(progress,true);
  assert.match(html,/~36\.0%/);
  assert.match(html,/~0\.3 \/ 0\.9 GiB/, "360 of 1000 million bytes is 0.3 of 0.9 GiB");
  assert.match(html,/Speed and time left unavailable \(progress in 1% steps\)/);
  assert.doesNotMatch(html,/MB\/s|ETA 1m/);
  assert.match(ctx.operationCopyProgress({...progress,percent:100},true),/waiting for CDI/);
  assert.match(ctx.operationCopyProgress(progress,false),/Copy stopped/);
});
test('Events and output from the same pod retain separate scroll positions',async()=>{
  const t=setup();t.frame({...t.getFrame(),sources:[...t.getFrame().sources,{title:'Pod events',pod:'copy-pod',text:'event'}]});
  await t.ctx.operationLog('import');t.fields['#oplogFollow'].checked=false;
  t.pres()[0].scrollTop=30;t.pres()[1].scrollTop=80;await t.tick()();
  assert.equal(t.pres()[0].scrollTop,30);assert.equal(t.pres()[1].scrollTop,80);
});
test('A late response from a previous job cannot replace the new job log',async()=>{
  const t=setup();const original=t.ctx.api;let resolve;
  t.ctx.api=path=>path.endsWith('id=old')?new Promise(r=>resolve=r):original(path);
  const pending=t.ctx.operationLog('old');await t.ctx.operationLog('new');
  const html=t.fields['#oplogBody'].innerHTML;resolve({status:'failed',message:'old error',sources:[]});await pending;
  assert.equal(t.fields['#oplogBody'].innerHTML,html);
});
