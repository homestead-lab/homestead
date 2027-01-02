"use strict";
const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
function setup({cleanup=true,mode="forget",copy=false,blocked=false,named=false,kind="k3s-cluster",tracking=true,plan={}}={}) {
  const elements={};
  for(const id of ["jobTray","jobSummary","jobClear","jobList","oc_go","oc_confirm"])
    elements[`#${id}`]={innerHTML:"",value:"",disabled:true,classList:{add(){},remove(){},toggle(){}},setAttribute(){}};
  elements["#oc_confirm"].dataset={typedExpect:"k3s-lab"};
  const ack={checked:false,dataset:{cancelOption:"ack"}};
  elements["[data-cancel-option='ack']"]=ack;
  const calls=[],modal={};
  const job={id:"old",kind,status:"failed",title:"Legacy build",progress:20,
    tracking_only:tracking,cleanable:true,dismissible:false,cancellable:false};
  const ctx={Date,URL,console,STATE:{data:{operations:[job]}},ME:null,$:id=>elements[id],esc:String,icon:()=>"",
    setTimeout(){},clearTimeout(){},can:()=>true,toast(){},closeModal(){},document:{querySelectorAll:()=>copy?[ack]:[],getElementById:id=>elements[`#${id}`]||null},
    modal:(title,body,wide,context)=>Object.assign(modal,{title,body,context}),api:async(path,options)=>{
      calls.push({path,body:JSON.parse(options.body)});
      if(path.endsWith("cancel-plan"))return {id:"old",title:"Legacy build",mode,cleanup,can:!blocked,severity:"low",
        ...(copy?{copy_recovery:true,lead:"Release the hold only; no app is started and no data is deleted.",why_not:"Copy is still active."}:{}),
        action:named?"Let replicas back":mode==="forget"?"Stop tracking it":"Cancel and put back",cleanup_says_action:named,needs:"admin",confirm:"k3s-lab",
        undo:mode==="forget"?[]:["Deletes owned resources"],keeps:["All VMs, disks, Secrets and IP-address records remain"],options:[],...plan};
      return {operation:{...job,cleanable:false,dismissible:true,tracking_stopped:true}};
    }};
  ctx.window=ctx;vm.createContext(ctx); require("./helpers/load-ui")(ctx);ctx.jsArg=s=>JSON.stringify(String(s??""));ctx.jsq=s=>(ctx.esc||String)(ctx.jsArg(s));vm.runInContext(fs.readFileSync("web/js/operations.js","utf8"),ctx);
  return {ctx,elements,calls,modal};
}
test("retained failed k3s jobs have a review action and cannot be cleared silently",()=>{
  const t=setup();t.ctx.renderOperations();
  assert.match(t.elements["#jobList"].innerHTML,/Review kept resources/);
  assert.doesNotMatch(t.elements["#jobList"].innerHTML,/>Clean up<|dismissOperation\(/);
  assert.equal(t.elements["#jobClear"].hidden,true);
});
test("failed tracking-only confirmation does not claim cleanup and requires the name",async()=>{
  const t=setup();await t.ctx.cancelOperation("old");
  assert.match(t.modal.title,/Stop tracking/);
  assert.equal(t.modal.context,"operation-review");
  assert.match(t.modal.body,/Nothing is deleted or stopped in the cluster/);
  assert.match(t.modal.body,/All VMs, disks, Secrets and IP-address records remain/);
  assert.match(t.modal.body,/Keep tracking/);
  assert.doesNotMatch(t.modal.body,/Remove what it created|Cleaning up removes/);
  await t.ctx.cancelOperationGo("old");assert.equal(t.calls.length,1);
  t.elements["#oc_confirm"].value="k3s-lab";t.ctx.cancelOperationGate();
  assert.equal(t.elements["#oc_go"].disabled,false);
  await t.ctx.cancelOperationGo("old");assert.equal(t.calls.length,2);
  assert.equal(t.calls[1].body.confirm,"k3s-lab");
  assert.equal(t.ctx.STATE.data.operations[0].status,"failed");
  assert.equal(t.ctx.STATE.data.operations[0].dismissible,true);
});
test("actual destructive cleanup plans still say what they remove",async()=>{
  const t=setup({mode:"rollback"});await t.ctx.cancelOperation("old");
  assert.match(t.modal.title,/Clean up/);assert.match(t.modal.body,/Remove what it created/);
});
test("a cleanup that says its own action does not claim to remove anything",async()=>{
  const t=setup({mode:"rollback",named:true});await t.ctx.cancelOperation("old");
  assert.match(t.modal.title,/Clean up/);assert.match(t.modal.body,/Let replicas back/);
  assert.doesNotMatch(t.modal.body,/Remove what it created|What cleaning up removes/);
});
test("a failed Helm upgrade's review says it puts settings back, in its title, lead and button",async()=>{
  const lead="This upgrade failed. Putting back returns the chart's version and values; the job stays in the list as failed";
  const t=setup({mode:"rollback",named:true,plan:{review_title:"Put back earlier settings",action:"Put back earlier settings",lead,confirm:""}});
  await t.ctx.cancelOperation("old");
  assert.equal(t.modal.title,"Put back earlier settings · Legacy build");
  assert.match(t.modal.body,/Putting back returns the chart's version and values/);
  assert.match(t.modal.body,/What it restores/);
  assert.match(t.modal.body,/>Put back earlier settings<\/button>/);
  assert.doesNotMatch(t.modal.body,/Remove what it created|Cleaning up removes|What cleaning up removes/);
});

test("a failed disk retire's Clean up does not read as removing anything",()=>{
  const t=setup({kind:"disk-retire",tracking:false});t.ctx.renderOperations();
  const html=t.elements["#jobList"].innerHTML;
  assert.match(html,/>Clean up</);
  assert.match(html,/Shows what it restores/);
  assert.doesNotMatch(html,/what cleaning up removes|btn sm danger/);
});
test("a failed Helm upgrade's Clean up says it puts back, and is not red",()=>{
  const t=setup({kind:"helm",tracking:false});t.ctx.renderOperations();
  const html=t.elements["#jobList"].innerHTML;
  assert.match(html,/>Clean up</);
  assert.match(html,/Shows what it restores/);
  assert.doesNotMatch(html,/what cleaning up removes|btn sm danger/);
});
test("another kind's Clean up still warns",()=>{
  const t=setup({tracking:false});t.ctx.renderOperations();
  const html=t.elements["#jobList"].innerHTML;
  assert.match(html,/what cleaning up removes/);assert.match(html,/btn sm danger/);
});

test("copy recovery needs typed name AND partial-data acknowledgement without promising rollback",async()=>{
  const t=setup({copy:true});await t.ctx.cancelOperation("old");
  assert.match(t.modal.title,/Check storage copy/);
  assert.match(t.modal.body,/Release the hold only/);
  assert.doesNotMatch(t.modal.body,/Cleaning up removes|What continues/);
  t.elements["#oc_confirm"].value="k3s-lab";t.ctx.cancelOperationGate();
  assert.equal(t.elements["#oc_go"].disabled,true);
  await t.ctx.cancelOperationGo("old");assert.equal(t.calls.length,1);
  t.elements["[data-cancel-option='ack']"].checked=true;t.ctx.cancelOperationGate();
  assert.equal(t.elements["#oc_go"].disabled,false);
  await t.ctx.cancelOperationGo("old");assert.equal(t.calls[1].body.options.ack,true);
});

test("active copy recovery has no submit button",async()=>{
  const t=setup({copy:true,blocked:true});await t.ctx.cancelOperation("old");
  assert.match(t.modal.body,/paused copy cannot be released yet/);
  assert.doesNotMatch(t.modal.body,/id="oc_go"/);
});

test("a review that could not be read says so in neutral words and offers Try again while the job can be reviewed",async()=>{
  const t=setup();
  t.ctx.api=async()=>{throw new Error("Homestead could not read this import, so nothing was cancelled or deleted.");};
  await t.ctx.cancelOperation("old");
  assert.equal(t.modal.title,"Review · Legacy build");
  assert.match(t.modal.body,/could not read what this would do/);
  assert.doesNotMatch(t.modal.body,/Nothing was cancelled<|Cancel job/, "the title does not claim what the review was for");
  assert.match(t.modal.body,/nothing was cancelled or deleted/, "the server's own words are shown");
  assert.match(t.modal.body.replaceAll("&quot;",'"'),/onclick="cancelOperation\("old"\)"[^>]*data-dialog-retry/);
});
test("no Try again for a job that has ended meanwhile",async()=>{
  const t=setup();
  t.ctx.STATE.data.operations[0].cleanable=false;t.ctx.STATE.data.operations[0].cancellable=false;
  t.ctx.api=async()=>{throw new Error("it has cancelled already, so there is nothing left to cancel");};
  await t.ctx.cancelOperation("old");
  assert.match(t.modal.body,/nothing left to cancel/);
  assert.doesNotMatch(t.modal.body,/Try again|data-dialog-retry/);
});
