"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const updateState = require("../web/js/update-state.js");

function setup({blocked = false, fail = "", missing = false, capacity = null, advance = 0, again = null, failApply = null} = {}) {
  // advance: ms the clock moves on at each progress read, as a long rollout does.
  // again(body, preview): what a second review of the same app answers instead.
  // failApply(body): an error to answer an apply with, or nothing.
  const clock = {now: 1_800_000_000_000};
  class FakeDate extends Date { static now() { return clock.now; } }
  const reviewed = new Map();
  const sent = [], fields = {"#imageCapacityApprove": {checked:false}, "#imageCapacityApply": {},
    "#modal": {classList:{contains:()=>false}}};
  const ctx = {console, URLSearchParams, Map, Date: FakeDate, Promise, encodeURIComponent,
    document:{addEventListener(){},getElementById:id=>fields["#"+id]||null}, STATE:{data:{}}, HomesteadUpdateState:updateState,
    $:id=>fields[id], $$:()=>[], esc:s=>String(s).replaceAll("<","&lt;"),
    toast:()=>{}, setTimeout:cb=>cb(),
    modal:(_title,body)=>{
      delete fields["#imageReviewLoading"]; delete fields["#imageQueue"];
      if(body.includes('id="imageReviewLoading"')) fields["#imageReviewLoading"]={};
      if(body.includes('id="imageQueue"')) fields["#imageQueue"]={innerHTML:""};
      fields["#mbody"]={innerHTML:body};
    },
    api:async (path, options)=>{
      const body = options?.body ? JSON.parse(options.body) : null;
      sent.push({path,body});
      if(path.endsWith("/preview")) {
        const count = (reviewed.get(body.name) || 0) + 1;
        reviewed.set(body.name, count);
        const preview = {capacity: missing ? null : capacity || {blocked, warnings:["High RAM"], candidates:[]},
          capacity_token:"signed-"+body.name+(count > 1 ? "-"+count : ""),images:[{container:"app",before:"old",after:"new@digest",rollback:"old@digest"}]};
        return count > 1 && again ? again(body, preview) : preview;
      }
      if(path.includes("/progress")) {
        clock.now += advance;
        if(fail==="contact") throw new Error("connection lost");
        // A dropped connection twice (no answer, so no status), then answers.
        if(fail==="blip" && sent.filter(s=>s.path.includes("/progress")).length<=2) throw new TypeError("Failed to fetch");
        if(fail==="refused") throw Object.assign(new Error("your role (viewer) cannot do this"), {status:403});
        return {uid: fail==="replacement" ? "different" : "workload-uid",generation:4,phase:fail==="rollout" ? "failed" : "ready",ready:1,desired:1};
      }
      if(fail==="apply") throw new Error("changed target");
      const refused = failApply?.(body);
      if(refused) throw new Error(refused);
      return {uid:"workload-uid",generation:4,phase:"starting",ready:0,desired:1};
    }};
  ctx.window=ctx;
  vm.createContext(ctx); require("./helpers/core-text")(ctx);
  vm.runInContext(fs.readFileSync("web/js/metrics-utils.js", "utf8"), ctx);
  ctx.jsArg = s => JSON.stringify(String(s ?? "")); ctx.jsq = s => (ctx.esc || String)(ctx.jsArg(s));
  vm.runInContext(fs.readFileSync("web/js/ui.js", "utf8"), ctx);
  vm.runInContext(require("./helpers/workloads-source")(),ctx);
  return {ctx,fields,sent,clock};
}

// Model only the part replaced on each selection. The app list stays mounted.
function inlineReview(options) {
  const t = setup(options), {ctx, fields} = t;
  const picks = ["web", "db"].map(name => {
    const actual = {replaceChildren() { this.innerHTML = ""; }}, candidate = {};
    const row = {querySelector: key => key === ".update-exact" ? actual : candidate};
    return {checked:true, dataset:{ns:"lab", name}, closest:()=>row, actual};
  });
  let html = "";
  fields["#imageInlineReview"] = {
    dataset:{policy:"Manual"},
    set innerHTML(body) {
      html = body;
      for (const id of ["imageReviewLoading", "imageCapacityApprove", "imageCapacityApply"]) {
        if (body.includes(`id="${id}"`)) fields["#"+id] = {checked:false};
        else delete fields["#"+id];
      }
    }
  };
  fields["#mbody"] = {innerHTML:"Keep the choices"};
  ctx.document.querySelectorAll = () => picks;
  ctx.$$ = () => picks.filter(b => b.checked);
  return {...t, picks, html:()=>html};
}

test("image checks show the active app and a disabled update action until review and approval", async () => {
  const {ctx,fields,html,sent,picks} = inlineReview();
  const api = ctx.api;
  const steps = [];
  ctx.api = (...args) => {
    steps.push(fields["#imageReviewLoading"].textContent);
    assert.match(html(), /role="status"[\s\S]*class="spin2"[\s\S]*Checking images/);
    assert.match(html(), /<button [^>]*disabled[^>]*>Update 2 apps<\/button>/);
    assert.doesNotMatch(html(), /imageReviewedApply|imageCapacityApprove/);
    assert.equal(ctx.imageReviewReady(), false);
    return api(...args);
  };
  await ctx.syncImageUpdateSelection(true);
  assert.deepEqual(steps, ["· 1 of 2 · web", "· 2 of 2 · db"]);
  assert.equal(fields["#imageReviewLoading"], undefined);
  assert.equal(ctx.imageReviewReady(), false);
  fields["#imageCapacityApprove"].checked = true;
  assert.equal(ctx.imageReviewReady(), true);
  ctx.api = api;
  picks[0].checked = false;
  const next = ctx.syncImageUpdateSelection(true);
  assert.match(html(), /<button [^>]*disabled[^>]*>Update app<\/button>/);
  assert.equal(fields["#imageReviewLoading"].textContent, "· db");
  await next;
  assert.equal(ctx.imageReviewReady(), false);
  assert.equal(sent.some(r => r.path.endsWith("/apply")), false);
});

function backgroundReview() {
  const t = inlineReview(), {ctx, sent} = t;
  const api = ctx.api;
  ctx.api = async (path, options) => {
    if (path.endsWith("/queue")) {
      sent.push({path, body: JSON.parse(options.body)});
      return {operation: {id:"batch"}};
    }
    const preview = await api(path, options);
    return {...preview, queue_review:{key:preview.capacity_token, token:"signed"}};
  };
  return t;
}

test("one approved batch opens Jobs without client rollout calls or a second submission", async () => {
  const {ctx, sent, fields, html} = backgroundReview();
  const opened = [];
  ctx.openJob = id => opened.push(id);
  await ctx.syncImageUpdateSelection(true);
  assert.match(html(), /in Jobs.*close this page/);
  assert.doesNotMatch(html(), /so does closing/);
  fields["#imageCapacityApprove"].checked = true;
  await Promise.all([ctx.imageReviewedApply(), ctx.imageReviewedApply()]);
  assert.deepEqual(opened, ["batch"]);
  assert.deepEqual(sent.map(r=>r.path), ["preview","preview","queue"].map(p=>"/api/image-updates/"+p));
  assert.deepEqual(sent.at(-1).body.items.map(row=>[row.name,row.queue_review.key,row.confirm_capacity]),
    [["web","signed-web",true],["db","signed-db",true]]);
});

test("a lost start response does not fall back to browser updates", async () => {
  const {ctx, sent, fields} = backgroundReview();
  await ctx.syncImageUpdateSelection(true);
  fields["#imageCapacityApprove"].checked = true;
  ctx.api = async path => { sent.push({path}); throw new Error("lost"); };
  await ctx.imageReviewedApply();
  assert.match(fields["#mbody"].innerHTML, /Check Jobs before trying again/);
  assert.deepEqual(sent.slice(2).map(r=>r.path), ["/api/image-updates/queue"]);
});

test("a fresh review names the host that triggered a memory warning during overlap", () => {
  const {ctx} = setup();
  const warnings = ["projected RAM reaches 90.3% (warning at 90%)", "less than 1.5 GiB host reserve remains"];
  const capacity = {warnings, candidates:[{name:"other"}],
    rollout:{overlap:{candidates:[{name:"host-a", warnings}]}}};
  const messages = ctx.groupedConcerns([{config:{name:"web"}, preview:{capacity}}]);
  assert.match(messages[0], /host-a may reach 90.3% memory use/);
  assert.match(messages[1], /host-a may have less than 1.5 GiB/);
  assert.doesNotMatch(messages.join(" "), /other/);
});

test("Jobs explains a memory wait without reporting a failed update", () => {
  const {ctx, fields} = setup();
  fields["#jobSummary"] = {};
  ctx.icon = () => "";
  vm.runInContext(fs.readFileSync("web/js/operations.js","utf8"),ctx);
  const card = ctx.operationCard({id:"q",kind:"image-queue",title:"Update 2 apps",status:"running",
    message:"host-a may reach 90.3% memory use",image_queue:[
      {name:"web",ns:"lab",phase:"memory"},{name:"db",ns:"lab",phase:"waiting"}]});
  assert.match(card,/Waiting for memory/);
  assert.match(card,/host-a may reach 90.3%/);
  assert.doesNotMatch(card,/Update failed|Review remaining apps/);
});

test("Jobs shows per-app results and reviews only apps never started", async () => {
  const {ctx, fields} = setup();
  fields["#jobSummary"] = {};
  ctx.icon = () => "";
  vm.runInContext(fs.readFileSync("web/js/operations.js","utf8"),ctx);
  const job = {id:"q",kind:"image-queue",title:"Update 3 apps",status:"failed",image_queue:[
    {name:"web",ns:"lab",phase:"ready"},{name:"db",ns:"lab",phase:"failed"},
    {name:"other",ns:"lab",phase:"not started"}]};
  ctx.STATE.data.operations = [job];
  const card = ctx.operationCard(job);
  assert.match(card,/web[\s\S]*Updated[\s\S]*db[\s\S]*Update failed[\s\S]*other[\s\S]*Not started/);
  assert.match(card,/Review remaining apps/);
  let reviewed;
  ctx.reviewImageActions = rows => { reviewed = rows; };
  await ctx.reviewRemainingApps("q");
  assert.deepEqual(JSON.parse(JSON.stringify(reviewed)), [{ns:"lab", name:"other"}]);
});

test("inline image selection resets approval and sends only the final reviewed app once", async () => {
  const {ctx,fields,picks,sent,html} = inlineReview();
  await ctx.syncImageUpdateSelection();
  assert.match(html(), /Update 2 apps/);
  assert.match(html(), /High RAM/);
  assert.match(picks[0].actual.innerHTML, /upd-change/);
  assert.equal(fields["#mbody"].innerHTML, "Keep the choices");
  fields["#imageCapacityApprove"].checked = true;
  picks[0].checked = false;
  assert.equal(ctx.imageReviewReady(), false, "even before the event handler the selection must match");
  const changed = ctx.syncImageUpdateSelection();
  assert.equal(ctx.imageReviewReady(), false);
  await changed;
  assert.equal(picks[0].actual.innerHTML, "");
  assert.equal(fields["#imageCapacityApprove"].checked, false);
  await ctx.imageReviewedApply();
  assert.equal(sent.filter(r => r.path.endsWith("/apply")).length, 0);
  fields["#imageCapacityApprove"].checked = true;
  await Promise.all([ctx.imageReviewedApply(), ctx.imageReviewedApply()]);
  assert.deepEqual(sent.filter(r => r.path.endsWith("/apply")).map(r => r.body.capacity_token), ["signed-db-2"]);
});

test("an old inline review cannot replace a newer selection or resurrect a cleared one", async () => {
  const {ctx,picks,html,fields} = inlineReview();
  const api = ctx.api;
  let release;
  ctx.api = (...args) => new Promise(resolve => { release = () => resolve(api(...args)); });
  const slow = ctx.syncImageUpdateSelection(true);
  ctx.api = api;
  picks[0].checked = false;
  await ctx.syncImageUpdateSelection(true);
  const shown = html();
  release();
  await slow;
  assert.equal(html(), shown);
  assert.equal(picks[0].actual.innerHTML, "");
  ctx.api = () => new Promise(resolve => { release = resolve; });
  const other = ctx.syncImageUpdateSelection(true);
  await ctx.toggleImageUpdateSelection(false);
  release({});
  await other;
  assert.match(html(), /Select an app/);
  assert.equal(fields["#imageCapacityApply"], undefined);
  assert.equal(ctx.imageReviewReady(), false);
});

test("an inline timeout leaves the app list intact and allows deselection without approving anything", async () => {
  const {ctx,picks,fields,html,sent} = inlineReview();
  const api = ctx.api;
  ctx.api = async (path, options) => {
    if (JSON.parse(options.body).name === "db") throw Object.assign(new Error("Registry timed out"), {body:{image_check_failed:true}});
    return api(path, options);
  };
  await ctx.syncImageUpdateSelection(true);
  assert.match(html(), /lab\/db/);
  assert.match(html(), /Retry check/);
  assert.equal(fields["#imageCapacityApply"], undefined);
  assert.equal(fields["#mbody"].innerHTML, "Keep the choices");
  picks[1].checked = false;
  await ctx.syncImageUpdateSelection();
  assert.match(html(), /Update app/);
  assert.equal(ctx.imageReviewReady(), false);
  assert.equal(sent.some(r => r.path.endsWith("/apply")), false);
});

test("single update requires preview and acknowledgement; exact token is submitted",async()=>{
  const t=setup();
  await t.ctx.imageUpdateReview("lab","app");
  assert.match(t.fields["#mbody"].innerHTML,/High RAM/);
  assert.match(t.fields["#mbody"].innerHTML,/new@digest/);
  await t.ctx.imageReviewedApply();
  assert.equal(t.sent.filter(s=>s.path.endsWith("/apply")).length,0);
  t.fields["#imageCapacityApprove"].checked=true;
  await t.ctx.imageReviewedApply();
  const applied=t.sent.find(s=>s.path.endsWith("/apply")).body;
  assert.equal(applied.capacity_token,"signed-app");
  assert.equal(applied.confirm_capacity,true);
  await t.ctx.imageReviewedApply();
  assert.equal(t.sent.filter(s=>s.path.endsWith("/apply")).length,1,"consumed review cannot be replayed");
});

test("routine rollout estimates stay in details while actual memory risks remain visible", async () => {
  const warnings = [
    "updated pod estimates include every container, not only the added container",
    "post-stop capacity assumes old pods have fully terminated and released ports and volumes; termination and storage detach are not guaranteed",
    "live RAM still includes old pods; it is not subtracted from the conservative projection",
    "RollingUpdate permits 1 extra pod(s) and 0 unavailable replica(s); terminating pods can extend the overlap",
    "intermediate rolling-update placement and readiness are not fully simulated; a fitting first pod is not a completion guarantee",
  ];
  for (const extra of [[], ["memory is not limited for data-permissions"], ["projected RAM reaches 95% (warning at 88%)"]]) {
    const t = setup({capacity: {blocked:false, warnings:[...warnings, ...extra], candidates:[],
      rollout:{strategy:"RollingUpdate", replicas:1, ownership_known:true, owned_pods:["old-pod"], release_request_gb:0.1, max_surge:1, max_unavailable:0}}});
    await t.ctx.imageUpdateReview("lab", "homestead");
    const html = t.fields["#mbody"].innerHTML;
    const visible = html.split('<details')[0];
    assert.doesNotMatch(visible, /post-stop capacity|updated pod estimates|live RAM still|intermediate rolling|RollingUpdate permits/);
    assert.match(html, /Capacity becomes available after the old copies stop/);
    assert.match(html, /Homestead is briefly unavailable/);
    // One app is named at the top, its change beside it: no row, no flag to point at the notice.
    assert.equal(visible.includes("upd-flag"), false);
    assert.match(visible, /ui-head-name">homestead<\/span>/);
    // An update does not change whether a container has a memory limit.
    if (extra[0]?.startsWith("memory")) {
      assert.doesNotMatch(visible, /No memory limit/);
      assert.match(html, /No memory limit is set for data-permissions/);
    }
    if (extra[0]?.startsWith("projected")) assert.match(visible, /projected RAM reaches 95%/);
    assert.equal(t.ctx.imageReviewReady(), false, "restart acknowledgement remains required");
  }
});
test("a host folder and a Recreate restart are Details, so an ordinary update asks only to restart", async () => {
  const t = setup({capacity: {blocked:false, candidates:[], warnings:[
    "hostPath contents are node-local and their data availability is unverified",
    "Recreate stops all old pods before replacements start; all containers in this workload will be unavailable during the restart"],
    rollout:{strategy:"Recreate", replicas:1, ownership_known:true, owned_pods:["old-pod"], release_request_gb:0.1, max_surge:0, max_unavailable:1}}});
  await t.ctx.imageUpdateReview("lab", "immich-stack");
  const html = t.fields["#mbody"].innerHTML, visible = html.split('<details class="ui-more"')[0];
  assert.doesNotMatch(visible, /Check first|hostPath|Recreate stops|upd-flag/);
  assert.match(html, /hostPath contents are node-local/, "still said, in Details");
  assert.match(html, /Restart it now/);
  assert.doesNotMatch(html, /Update despite the warnings/);
});
test("blocked or missing plans cannot be forced through with a checkbox",async()=>{
  for(const options of [{blocked:true},{missing:true}]){
    const t=setup(options);
    await t.ctx.imageUpdateReview("lab","app");
    t.fields["#imageCapacityApprove"].checked=true;
    await t.ctx.imageReviewedApply();
    assert.equal(t.sent.filter(s=>s.path.endsWith("/apply")).length,0);
  }
});
test("rollback uses the same reviewed token flow",async()=>{
  const t=setup();
  await t.ctx.imageRollback("lab","app");
  assert.equal(t.sent[0].body.action,"rollback");
  t.fields["#imageCapacityApprove"].checked=true;
  await t.ctx.imageReviewedApply();
  assert.equal(t.sent.find(s=>s.path.endsWith("/rollback")).body.capacity_token,"signed-app");
});
test("batch waits for readiness, updates Homestead last and stops on any uncertainty",async()=>{
  for(const fail of ["","apply","rollout","contact","replacement"]){
    const t=setup({fail});
    await t.ctx.reviewImageActions([{ns:"lab",name:"homestead"},{ns:"lab",name:"app"}]);
    t.fields["#imageCapacityApprove"].checked=true;
    await t.ctx.imageReviewedApply();
    const applies=t.sent.filter(s=>s.path.endsWith("/apply"));
    assert.equal(applies[0].body.name,"app");
    assert.equal(applies.length,fail ? 1 : 2);
    if(!fail){
      const firstProgress=t.sent.findIndex(s=>s.path.includes("/progress"));
      const secondApply=t.sent.findIndex(s=>s.path.endsWith("/apply")&&s.body.name==="homestead");
      assert.ok(firstProgress<secondApply);
    } else assert.match(t.fields["#imageQueue"].innerHTML,/not started/);
  }
});

test("a dropped connection while an app updates is asked again; an answer that refuses still stops the queue",async()=>{
  // home-assistant-core: the browser lost its connection mid-pull and the
  // queue called a finished update failed.
  for(const [fail, applies] of [["blip", 2], ["refused", 1], ["contact", 1]]){
    const t=setup({fail});
    await t.ctx.reviewImageActions([{ns:"lab",name:"app"},{ns:"lab",name:"other"}]);
    t.fields["#imageCapacityApprove"].checked=true;
    await t.ctx.imageReviewedApply();
    assert.equal(t.sent.filter(s=>s.path.endsWith("/apply")).length, applies, fail);
    const html=t.fields["#imageQueue"].innerHTML;
    if(fail==="blip") assert.doesNotMatch(html, /failed|not started/);
    if(fail==="refused") assert.match(html, /cannot do this/);
    if(fail==="contact") assert.match(html, /Homestead stopped responding while app updated/);
  }
});

test("a change outside the pod template does not stop the queue; an outside change to it does", () => {
  const { ctx } = setup();
  const accepted = { uid: "u", generation: 22, rollout_at: "2026-09-30T06:33:03Z", images: { homestead: "img@sha256:new" } };
  // Homestead, started after its own update, set its rollout strategy: generation 23, same pods.
  assert.equal(ctx.rolloutChanged(accepted, { ...accepted, generation: 23 }), false);
  assert.equal(ctx.rolloutChanged(accepted, { ...accepted }), false);
  assert.equal(ctx.rolloutChanged(accepted, { ...accepted, uid: "other" }), true, "replaced");
  assert.equal(ctx.rolloutChanged(accepted, { ...accepted, generation: 23, rollout_at: "2026-09-30T06:40:00Z" }), true, "another update");
  assert.equal(ctx.rolloutChanged(accepted, { ...accepted, generation: 23, images: { homestead: "img@sha256:other" } }), true, "image edited");
  // An older Homestead that does not report the stamp: strict, as before.
  assert.equal(ctx.rolloutChanged({ ...accepted, rollout_at: undefined }, { ...accepted, generation: 23 }), true);
});

function cordonedPlan() {
  return {blocked:true, requires_confirmation:true, candidates:[{name:"node-1",eligible:false,reasons:["cordoned"]}],
    warnings:["no ready host satisfies this workload's placement requirements",
      "no scheduling order fits all requested replicas under the observed pod affinity and topology spread rules",
      "updated pod estimates include every container, not only the added container",
      "memory is not limited for data-permissions"],
    rollout:{strategy:"RollingUpdate",replicas:1,ownership_known:true,owned_pods:["old-pod"],release_request_gb:.1,max_surge:1,max_unavailable:0,start_blocked:true}};
}
test("a cordoned single host leads with one actionable error and keeps the review blocked", async () => {
  const t=setup({capacity:cordonedPlan()});
  await t.ctx.imageUpdateReview("lab","homestead");
  const html=t.fields["#mbody"].innerHTML, visible=html.split('<details')[0];
  assert.match(visible,/Update blocked/);
  assert.match(visible,/The only host is cordoned\. Uncordon it before updating\./);
  assert.doesNotMatch(visible,/scheduling order|placement requirements|data-permissions|updated pod estimates|Resolve the placement/);
  assert.doesNotMatch(html.match(/<details[^>]*>/)[0],/\bopen\b/,"Details starts collapsed even when blocked");
  assert.match(html,/The estimate includes every container/);
  assert.match(html,/No memory limit is set for data-permissions/);
  t.fields["#imageCapacityApprove"].checked=true;
  await t.ctx.imageReviewedApply();
  assert.equal(t.sent.filter(row=>row.path.endsWith('/apply')).length,0);
});
test("shared cordon blockers are grouped once and unrelated app warnings stay in Details", () => {
  const {ctx}=setup();
  const blocked=cordonedPlan();
  const shared=ctx.groupedConcerns([{config:{name:"homestead",clusterName:"Site A"},preview:{capacity:blocked}},
    {config:{name:"homestead",clusterName:"Site B"},preview:{capacity:blocked}}]);
  assert.equal(shared.length,1);
  assert.match(shared[0],/all 2 updates/);
  const mixed=ctx.groupedConcerns([{config:{name:"homestead",clusterName:"Site A"},preview:{capacity:blocked}},
    {config:{name:"app"},preview:{capacity:{blocked:false,warnings:["projected RAM reaches 95%"]}}}]);
  assert.equal(mixed.length,1);
  assert.match(mixed[0],/Site A · homestead/);
  assert.doesNotMatch(mixed[0],/projected RAM/);
});
test("cordon summaries distinguish all-host, mixed-host and healthy-host cases", () => {
  const {ctx}=setup(), plan=cordonedPlan();
  plan.candidates.push({name:"node-2",eligible:false,reasons:["cordoned"]});
  assert.match(ctx.imagePlacementBlocker(plan),/^All hosts are cordoned/);
  plan.candidates[1]={name:"node-2",eligible:false,reasons:["missing label pool=fast"]};
  assert.doesNotMatch(ctx.imagePlacementBlocker(plan),/cordoned/);
  plan.candidates=[{name:"node-1",eligible:false,reasons:["node is NotReady"]}];
  assert.match(ctx.imagePlacementBlocker(plan),/^The only host is not ready/);
  plan.candidates=[{name:"node-1",eligible:true,reasons:[]}];
  assert.match(ctx.imagePlacementBlocker(plan),/^A replacement pod cannot fit/);
});


test("download percentages represent known bytes; old ready pods cannot claim completion",()=>{
 const {ctx}=setup(), s={phase:"updating",generation:5,observed_generation:5,ready:1,desired:1,updated:0};
 const waiting=ctx.rolloutMarkup(s);assert.doesNotMatch(waiting,/aria-valuenow=/);
 const downloading=ctx.rolloutMarkup({...s,pull:{state:"pulling",percent:42,total_bytes:1024,seconds:2}});
 assert.match(downloading,/aria-valuenow="42"/);assert.match(downloading,/Downloading image/);
 const done=ctx.rolloutMarkup({...s,phase:"ready",updated:1});assert.match(done,/aria-valuenow="100"/);
 const failed=ctx.rolloutMarkup({...s,phase:"failed"});assert.match(failed,/Update needs attention/);assert.doesNotMatch(failed,/role="progressbar"/);
});

test("readiness describes what Kubernetes is waiting for throughout the rollout", () => {
  const {ctx} = setup();
  const base = {phase:"progressing", generation:4, observed_generation:4, desired:2, updated:2, replicas:2, ready:1};
  const words = change => ctx.rolloutStages({...base, ...change}).list[2].detailHtml;
  assert.match(words({observed_generation:3}), /start the rollout/);
  assert.match(words({updated:0, ready:2}), /new copies to start/);
  assert.match(words({replicas:3, ready:2}), /new version to become ready/);
  assert.match(words({replicas:3, ready:3}), /old copies to stop/);
  assert.equal(words({}), "1 of 2 updated copies ready.");
  assert.match(words({ready:2}), /confirm the new version is available/);
  assert.equal(words({phase:"ready", ready:2}), "The updated version is ready.");
  assert.match(words({phase:"failed"}), /problem with the rollout/);
  assert.match(words({desired:0}), /all copies to stop/);
  assert.match(words({desired:0, phase:"ready"}), /scaled to zero/);
});

test("the review shows what is in the update beside it, and a rollback does not", async () => {
  const t = setup(), asked = [];
  t.ctx.updateNotesInto = (el, configs) => asked.push(configs.map(c => `${c.ns}/${c.name}`).join(" "));
  await t.ctx.reviewImageActions([{ns: "lab", name: "app"}, {ns: "lab", name: "db"}]);
  assert.deepEqual(asked, ["lab/app lab/db"]);
  assert.match(t.fields["#mbody"].innerHTML, /<div id="updNotes"><\/div>/);
  await t.ctx.imageRollback("lab", "app");
  assert.equal(asked.length, 1);
  assert.doesNotMatch(t.fields["#mbody"].innerHTML, /updNotes/);
});

test("an app the queue reaches more than 5 minutes after the review is checked again and uses the fresh token", async () => {
  const t = setup({advance: 6 * 60 * 1000});
  await t.ctx.reviewImageActions([{ns:"lab",name:"app"},{ns:"lab",name:"other"}]);
  t.fields["#imageCapacityApprove"].checked = true;
  await t.ctx.imageReviewedApply();
  const applies = t.sent.filter(s => s.path.endsWith("/apply"));
  assert.deepEqual(applies.map(s => s.body.capacity_token), ["signed-app", "signed-other-2"]);
  // The first app went straight on: its review was new.
  assert.equal(t.sent.filter(s => s.path.endsWith("/preview") && s.body.name === "app").length, 1);
  assert.doesNotMatch(t.fields["#imageQueue"].innerHTML, /failed|not started/);
});

test("an app whose fresh review differs stops the queue and says what changed", async () => {
  const cases = [
    [(body, p) => ({...p, images:[{container:"app",before:"old",after:"newer@sha256:0123456789abcdef",rollback:"old@digest"}]}), /changed since the review\. Its new image is now newer/],
    [(body, p) => ({...p, capacity:{blocked:false, warnings:["High RAM", "projected RAM reaches 97% (warning at 88%)"], candidates:[]}}), /changed since the review\. A new warning: /],
    [(body, p) => ({...p, capacity:{blocked:true, warnings:[], candidates:[]}}), /changed since the review\. No host can take this update/],
  ];
  for (const [again, said] of cases) {
    const t = setup({advance: 6 * 60 * 1000, again});
    await t.ctx.reviewImageActions([{ns:"lab",name:"app"},{ns:"lab",name:"other"}]);
    t.fields["#imageCapacityApprove"].checked = true;
    await t.ctx.imageReviewedApply();
    assert.deepEqual(t.sent.filter(s => s.path.endsWith("/apply")).map(s => s.body.name), ["app"]);
    assert.match(t.fields["#imageQueue"].innerHTML, said);
  }
});

test("reviewChanged names only what the person did not see", () => {
  const t = setup();
  const base = {capacity_token:"x", capacity:{blocked:false, warnings:["High RAM"], candidates:[]}, images:[{container:"app", after:"a@d"}]};
  assert.equal(t.ctx.reviewChanged(base, {...base, capacity_token:"y"}), "");
  assert.match(t.ctx.reviewChanged(base, {...base, capacity_token:""}), /could not be checked again/);
});

test("a warning whose live figures moved is not a new warning (immich-stack, Nov 2026)", () => {
  const t = setup();
  const review = (...warnings) => ({capacity_token:"x", capacity:{blocked:false, warnings, candidates:[]},
    images:[{container:"redis", after:"r@d"}, {container:"immich-db", after:"p@d"}]});
  const before = review("projected RAM reaches 89.2% (warning at 88%)");
  assert.equal(t.ctx.reviewChanged(before, review("projected RAM reaches 89.4% (warning at 88%)")), "");
  assert.match(t.ctx.reviewChanged(before, review("projected RAM reaches 89.4% (warning at 88%)", "less than 6.3 GiB host reserve remains")),
    /^A new warning: less than 6\.3 GiB host reserve remains\.$/);
});

test("a stopped queue counts each app once and offers Skip only on the failure that stopped it", async () => {
  const t = setup({failApply: body => ["app", "other"].includes(body.name) ? "Placement or memory needs a fresh review" : ""});
  await t.ctx.reviewImageActions([{ns:"lab",name:"app"},{ns:"lab",name:"other"},{ns:"lab",name:"third"}]);
  t.fields["#imageCapacityApprove"].checked = true;
  await t.ctx.imageReviewedApply();
  let html = t.fields["#imageQueue"].innerHTML;
  assert.match(html, /3 apps · 1 failed · 2 not started/);
  assert.equal((html.match(/Skip and continue/g) || []).length, 1);
  await t.ctx.imageQueueSkip();
  html = t.fields["#imageQueue"].innerHTML;
  assert.match(html, /3 apps · 2 failed · 1 not started/);
  assert.equal((html.match(/Skip and continue with 1 more/g) || []).length, 1, "only the newest failure can be skipped");
  // An app the queue never started has no ready count of its own to show.
  assert.doesNotMatch(html, /0\/1 ready/);
});
