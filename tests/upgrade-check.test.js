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

test("test cluster failures keep recovery details visible and escape profile and diagnostic text", () => {
  const status = page()("rehearsalStatus");
  const latest = {outcome:"failure",date:"2026-12-11",run:"javascript:bad",reasons:["<profile> — Low disk space. Both files verified after 2m 28s. <script>"]};
  const result = status({latest});
  const normal_profile = {topology:"three-server-ha",homestead:"2.9.0",parts:{k3s:"v1.37.3+k3s1",longhorn:"v1.13.0"},
    host:{os:"ubuntu",release:"26.04",arch:"amd64",kernel:"7.0.0-48-generic"},kernel_package_version:"7.0.0-48.48"};
  const mixed = status({latest:{...latest,outcome:"failure",normal_profile}});
  assert.match(mixed,/Apps and restart with enough space[\s\S]*Passed[\s\S]*low disk space[\s\S]*Failed/);
  assert.match(mixed,/Versions in this test[\s\S]*7.0.0-48.48[\s\S]*v1.13.0/);
  assert.doesNotMatch(mixed,/Plan a move|Apply update/);
  assert.doesNotMatch(result,/Apps and restart with enough space/);
  assert.match(result,/Did not pass[\s\S]*separate test cluster[\s\S]*Low disk space\.<\/div><div>Both files verified after 2m 28s/);
  assert.doesNotMatch(result,/<profile>|<script>|javascript:bad/);
  assert.match(status({latest:{...latest,outcome:"success",reasons:[]}}), /Passed/);
});

test("validated sets keep the storage failure, both test links and a guarded review", () => {
  const run = page();
  const target = {id:"guarded", topology:"three-server-ha",host:{os:"ubuntu",release:"26.04",arch:"amd64",kernel:"7.0.0-48-generic"},
    kernel_package_version:"7.0.0-48.48",homestead:"2.9.0",parts:{k3s:"v1.37.3+k3s1"},blocked_volumes:["rwx"],recovery_seconds:129,
    install_run:"https://github.com/homestead-lab/homestead/actions/runs/42",rolling_run:"https://github.com/homestead-lab/homestead/actions/runs/43",
    upgrades_from:[], tested:"2026-12-13"};
  const installed = {spec:target,move:{status:"unavailable",reason:"No tests"},conditional:[{target,disk_count:3}]};
  const offer = run("conditionalOffer")(installed);
  assert.match(offer,/Validated update/);
  assert.match(offer,/This cluster[\s\S]*Enough space/);
  assert.match(offer,/<details[^>]*data-disclosure="test-guarded">\s*<summary>Homestead test results[\s\S]*separate three-host cluster[\s\S]*simulated low disk space[\s\S]*2m 9s/);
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
  assert.match(offer({conditional:[{target,disk_count:6}]}), /Conditional set[\s\S]*Enough space[\s\S]*2m 1s[\s\S]*Review conditional update/);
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

test("the Updates settings use one policy and confirm custom before enabling it", async () => {
  const run = page();
  run("globalThis.card = {}; $ = () => card; globalThis.api = async () => ({settings:{platform:'validated',host:'any'},generated:'2026-12-10',source:'built-in'})");
  await run("validatedVersionsPaint()");
  const html = run("card.innerHTML");
  assert.match(html, /aria-pressed="true"[^>]*>Validated only/);
  assert.match(html, /aria-pressed="false"[^>]*>Custom/);
  assert.doesNotMatch(html, /name="vv_host"|Newest kernels/);
  assert.match(html, /checks that the new versions work together/);
  assert.match(html, /Kernel updates also need a test that restarts one host at a time/);
  run('globalThis.modal = (_, html) => card.innerHTML = html; api = () => { throw Error("Custom saved before confirmation") }; chooseVersionPolicy("custom")');
  assert.match(run("card.innerHTML"), /Keep validated only/);
  assert.match(run("card.innerHTML"), /Allow custom versions/);
  assert.match(run("card.innerHTML"), /interrupt apps, VMs or storage/);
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

test("an inconclusive test stays distinguishable from a passing or untested entry", () => {
  const html = page()("platformTestResults")({Multus:[{version:"v4.3.118",status:"untested",inconclusive:true}], RKE2:[]});
  assert.match(html, /Inconclusive/);
  assert.match(html, /No test result yet/);
  assert.match(html, /Compare versions/);
  assert.doesNotMatch(html, />Passed</);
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
