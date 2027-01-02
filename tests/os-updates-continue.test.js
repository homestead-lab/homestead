"use strict";
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");

/* Continue an OS update that stopped after its first host: real ui.js and
   host-os.js over a stand-in for the page, answering as the server does
   (homestead_os_rollout.continue_preview and continue_asked). */
function setup({ review, apply = null } = {}) {
  const sent = [], toasts = [], steps = [], reads = [];
  const fields = { "#mbody": { innerHTML: "" }, "#osu_status": { innerHTML: "" }, "#osu_hosts": { innerHTML: "" }, "#osu_run": { innerHTML: "" },
    "#settingsHostUpdates": { innerHTML: "" } };
  const c = { console, URLSearchParams, Map, Intl, Date, Math, STATE: { data: {}, platform: {} },
    document: { addEventListener() {}, getElementById: id => fields["#" + id] || null },
    $: s => fields[s] || null, $$: s => (fields[s] ? [fields[s]] : []),
    esc: s => String(s).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;"),
    can: () => true, icon: () => "", tip: () => "", fmtAgo: s => `${Math.round(s)}s ago`,
    modal: (title, body) => { steps.push(`modal ${title}`); fields["#mbody"].innerHTML = body; },
    childModal: (title, body) => { steps.push(`child ${title}`); fields["#mbody"].innerHTML = body; },
    modalBack: () => steps.push("back"), closeModal: () => steps.push("close"), toast: (m, kind) => toasts.push([kind, m]),
    noteOperation: op => steps.push(`job ${op.id}`),
    api: async (path, options) => {
      reads.push(`${options?.method || "GET"} ${path}`);
      if (path === "/api/os-updates/continue" && options?.method === "POST") {
        sent.push(JSON.parse(options.body));
        const reply = apply && apply(JSON.parse(options.body));
        if (reply instanceof Error) throw reply;
        return reply || { ok: true, detail: "Continuing the update with node-b. Follow it under Jobs.", operation: { id: "job-2" } };
      }
      if (path === "/api/os-updates/continue") return review;
      if (path.split("?")[0] === "/api/os-updates") return { applies: false };
      throw new Error("unexpected " + path);
    } };
  c.window = c;
  vm.createContext(c); require("./helpers/core-text")(c);
  c.jsArg = s => JSON.stringify(String(s ?? "")); c.jsq = s => c.esc(c.jsArg(s));
  vm.runInContext(fs.readFileSync("web/js/ui.js", "utf8"), c);
  vm.runInContext(fs.readFileSync("web/js/host-os.js", "utf8"), c);
  return { c, fields, sent, toasts, steps, reads, html: () => fields["#mbody"].innerHTML };
}

const host = (node, extra = {}) => ({ node, ready: true, updates: [], security: 0, reboot: false, reboot_for: "", homestead_here: false,
  restart_refusal: "", restart_reasons: [], restart_may_clear: false, restart_unread: "", busy: "", ...extra });
const review = (first = {}, extra = {}) => ({ blocked: "", review_token: "tok", continues: "os-1", canary: "node-b", credit_s: 0,
  stopped: "node-b was updated first but not restarted, so the update stopped there.", restart_policy: "when-needed",
  hosts: [host("node-b", first), host("node-c", { updates: [{ name: "vim" }] }), host("node-a", { homestead_here: true })], ...extra });
const stoppedRun = { id: "os-1", status: "stopped", canary: "node-b", canary_unrestarted: true, nodes: ["node-b", "node-c", "node-a"] };

test("Jobs and OS updates expose the current timer to admins and require confirmation", async () => {
  const {c, fields, sent, toasts} = setup();
  fields["#jobSummary"] = {};
  vm.runInContext(fs.readFileSync("web/js/operations.js", "utf8"), c);
  c.fmtNextHtml = () => "Friday 09:00";
  c.refreshOperations = () => {};
  const monitor = {id:"os-1", first:"node-b", next:"node-c", token:"bound", until:Date.now()/1000+100, restart:"never", unrestarted:true};
  const job = {id:"job", kind:"os-rollout", status:"running", title:"OS update", os_monitoring:monitor};
  const status = () => c.osUpdatesStatusHtml({rollout:{...job, nodes:stoppedRun.nodes}});
  assert.match(c.operationCard(job), /Monitoring until Friday 09:00[\s\S]*Skip remaining wait/);
  // A running OS update offers no Cancel in the job list; the wait can still be skipped there.
  assert.match(c.operationCard({...job, cancellable:false}), /Skip remaining wait/);
  assert.match(status(), /Skip remaining wait/);
  for (const patch of [{status:"cancelled"}, {kind:"host-os"}, {os_monitoring:null},
    {os_monitoring:{...monitor,until:1}}]) assert.doesNotMatch(c.operationCard({...job,...patch}), /Skip remaining wait/);
  c.can = role => role !== "admin";
  assert.doesNotMatch(c.operationCard(job) + status(), /Skip remaining wait/);
  c.api = async (path, options) => {sent.push([path,options.method,JSON.parse(options.body)]); return {detail:"Checking again"};};
  let approve = false;
  c.ask = async (message, options) => {
    assert.match(message,/node-b still needs a restart[\s\S]*node-c[\s\S]*will not restart automatically/);
    assert.equal(options.cancel, "Keep monitoring");
    return approve;
  };
  c.can = () => true;
  await c.skipOsWait(monitor);
  assert.equal(sent.length, 0);
  approve = true;
  await c.skipOsWait(monitor);
  assert.deepEqual(sent, [["/api/os-updates/skip-wait","POST",{id:"os-1",token:"bound",confirm:true}]]);
  assert.deepEqual(toasts, [["ok","Checking again"]]);
  c.api = async () => {throw Error("Storage still rebuilding");};
  await c.skipOsWait(monitor);
  assert.deepEqual(toasts.at(-1), ["bad","Storage still rebuilding"]);
});

test("a run stopped after its first host offers Continue; any other run does not", () => {
  const { c } = setup();
  const actions = vm.runInContext("osUpdatesRunActions", c);
  assert.match(actions(null, { rollout: stoppedRun }), /Continue the update…/);
  assert.match(actions(null, { rollout: { ...stoppedRun, canary_unrestarted: false, canary_failed: "x" } }), /Continue the update…/);
  for (const rollout of [{ ...stoppedRun, status: "succeeded" }, { ...stoppedRun, canary_unrestarted: false }, null]) {
    assert.doesNotMatch(actions(null, { rollout }), /Continue/);
  }
});

test("the review says what continuing does, with the time already run counted", async () => {
  const { c, html } = setup({ review: review({ reboot: true }) });
  await c.osUpdatesContinue();
  assert.match(html(), /stopped after <b>node-b<\/b>\. Continuing restarts it first, then watches it for a day, and then updates <b>node-c<\/b>, then <b>node-a<\/b>/);
  const credited = setup({ review: review({}, { credit_s: 10 * 3600 }) });
  await credited.c.osUpdatesContinue();
  assert.match(credited.html(), /watches it for 14 h more, as it has already run its updates for 10 h/);
  const done = setup({ review: review({}, { credit_s: 24 * 3600 }) });
  await done.c.osUpdatesContinue();
  assert.match(done.html(), /checks it once more, as it has already run its updates for a day/);
});

test("a first host an update cannot restart is said first, Continue waits, and Restart host… is offered", async () => {
  const held = review({ reboot: true, restart_refusal: "Something would keep this host from draining: apps/app-0" });
  const { c, html } = setup({ review: held });
  await c.osUpdatesContinue();
  assert.match(html(), /An update cannot restart node-b yet, so continuing now would stop again\./);
  assert.match(html(), /nodePowerReview\(&quot;node-b&quot;,&quot;reboot&quot;\)/);
  assert.match(html(), /id="osu_continue_go"[^>]*disabled|disabled[^>]*id="osu_continue_go"/);
  const never = setup({ review: review({ reboot: true, restart_refusal: "x" }, { restart_policy: "never" }) });
  await never.c.osUpdatesContinue();
  assert.doesNotMatch(never.html(), /cannot restart node-b yet|restarts it first/, "restarts set to never: none is said or held");
  const clears = setup({ review: review({ reboot: true, restart_refusal: "being removed", restart_may_clear: true }) });
  await clears.c.osUpdatesContinue();
  assert.doesNotMatch(clears.html(), /cannot restart node-b yet/, "what clears by itself is waited for by the run");
});

test("Continue sends the review it showed and follows the new job", async () => {
  const { c, fields, sent, steps, toasts } = setup({ review: review() });
  await c.osUpdatesContinue();
  fields["#osu_continue_go"] = { disabled: false, textContent: "" };
  await c.osUpdatesContinueApply();
  assert.deepEqual(sent, [{ review_token: "tok", continues: "os-1" }]);
  assert.ok(steps.includes("job job-2"));
  assert.deepEqual(toasts, [["ok", "Continuing the update with node-b. Follow it under Jobs."]]);
});

test("a review that no longer holds is read again", async () => {
  const { c, fields, reads, toasts } = setup({ review: review(), apply: () => new Error("Something changed since this was reviewed. Review it again.") });
  await c.osUpdatesContinue();
  fields["#osu_continue_go"] = { disabled: false, textContent: "" };
  await c.osUpdatesContinueApply();
  assert.equal(toasts[0][0], "bad");
  assert.equal(reads.filter(r => r === "GET /api/os-updates/continue").length, 2, "read again, not sent twice");
});


test("a first host held only by the one-copy question is asked about, and Continue sends the answer (#1696)", async () => {
  const asks = review({ reboot: true, one_copy_ask: true, restart_refusal: "restarting leaves a volume with one healthy copy until the host is back: apps/uploads",
    restart_reasons: [{ kind: "one-copy-left", text: "1 volume would have one healthy copy left, on another host, until this host is back.", count: 1,
      names: ["apps/uploads"], clears: "It stays available." }] });
  const { c, fields, sent, html } = setup({ review: asks });
  await c.osUpdatesContinue();
  assert.doesNotMatch(html(), /cannot restart node-b yet/, "the question is answered here");
  assert.match(html(), /id="osu_continue_go"[^>]*disabled|disabled[^>]*id="osu_continue_go"/, "no answer picked yet");
  const options = [...(html().match(/<select id="osu_review_one_copy"[^>]*>([\s\S]*?)<\/select>/) || ["", ""])[1].matchAll(/<option value="([^"]*)"([^>]*)>/g)];
  assert.deepEqual(options.map(m => m[1]), ["", "once", "always"], "leaving it would stop the run again at once");
  assert.match(options[0][2], /selected/, "nothing preselected");
  assert.match(options[0][2], /disabled/, "the placeholder is no answer");
  assert.match(html(), /The setting is under Settings on the OS updates card\./);
  fields["#osu_continue_go"] = { disabled: true, textContent: "" };
  c.osuOneCopyPicked({ value: "" });
  assert.equal(fields["#osu_continue_go"].disabled, true);
  c.osuOneCopyPicked({ value: "once" });
  assert.equal(fields["#osu_continue_go"].disabled, false, "an answer picked: Continue can go");
  fields["#osu_review_one_copy"] = { value: "once" };
  await c.osUpdatesContinueApply();
  assert.deepEqual(sent, [{ review_token: "tok", continues: "os-1", one_copy: "once" }]);
});
