"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const updateState = require("../web/js/update-state.js");
const settle = () => new Promise(resolve => setImmediate(resolve));
function world(realChecks = false) {
  const sent = [];
  const fields = { "#imageCapacityApprove": { checked: false }, "#imageCapacityApply": { disabled: true }, "#modal": { classList: { contains: () => false } } };
  const ctx = { console, URLSearchParams, Map, Date, Promise, encodeURIComponent,
    document: { addEventListener() {}, getElementById: id => fields["#" + id] || null }, STATE: { data: {} }, HomesteadUpdateState: updateState,
    $: id => fields[id], $$: () => [], esc: s => String(s).replaceAll("<", "&lt;"),
    toast() {}, setTimeout: cb => cb(),
    modal: (title, body) => {
      delete fields["#imageReviewLoading"]; delete fields["#imageQueue"]; delete fields["#imageUpdatesLoading"];
      if (body.includes('id="imageUpdatesLoading"')) fields["#imageUpdatesLoading"] = {};
      if (body.includes('id="imageReviewLoading"')) fields["#imageReviewLoading"] = {};
      if (body.includes('id="imageQueue"')) fields["#imageQueue"] = { innerHTML: "" };
      fields["#mbody"] = { _html: body, get innerHTML() { return this._html; }, set innerHTML(v) { this._html = v; } };
    },
    api: async (path, options) => {
      const body = options?.body ? JSON.parse(options.body) : null; sent.push({ path, body });
      if (path.endsWith("/preview")) return {
        capacity: { blocked: false, warnings: [], candidates: [] },
        capacity_token: "signed-" + body.name,
        images: [{ container: "app", before: "old", after: "new@digest", rollback: "old@digest" }]
      };
      return { uid: "workload-uid", generation: 4, phase: "starting", ready: 0, desired: 1 };
    } };
  ctx.window = ctx; vm.createContext(ctx); require("./helpers/core-text")(ctx);
  vm.runInContext(fs.readFileSync("web/js/metrics-utils.js", "utf8"), ctx);
  ctx.jsArg = s => JSON.stringify(String(s ?? "")); ctx.jsq = s => (ctx.esc || String)(ctx.jsArg(s));
  vm.runInContext(fs.readFileSync("web/js/ui.js", "utf8"), ctx);
  vm.runInContext(require("./helpers/workloads-source")(), ctx);
  if (!realChecks) ctx.loadImageUpdates = async () => null;
  ctx.renderWorkloads = () => {};
  return { ctx, fields, sent };
}

test("a throttled registry stays in Image updates and never lights the bell", async () => {
  const {ctx, fields} = world(true);
  const toasts = [], labels = {}, flags = {};
  vm.runInContext(fs.readFileSync("web/js/homestead-update.js", "utf8"), ctx);
  ctx.homesteadUpdates = () => ({ waiting: [] });
  ctx.paintHomesteadNotice = null;
  ctx.icon = () => "";
  ctx.plural = (n, name) => n + " " + name + (n === 1 ? "" : "s");
  ctx.toast = (msg, kind) => toasts.push(kind);
  ctx.morph = (host, next) => { host.innerHTML = next.innerHTML; };
  fields["#bell"] = { classList: { toggle: (name, on) => { flags[name] = on; } },
    querySelector: () => ({ setAttribute: (name, value) => { labels[name] = value; } }) };
  fields["#bellCount"] = { classList: { toggle() {} } };
  const pop = fields["#bellPop"] = { cloneNode: () => ({}) };
  ctx.api = async () => ({ updates: 0, errors: 1, workloads: [
    {ns:"lab", name:"app", images:[{container:"app", error:"429 Too many requests <detail>"}]}] });
  await ctx.loadImageUpdates();
  await ctx.loadImageUpdates();
  assert.deepEqual(toasts, ["warn"]);
  assert.equal(flags["has-news"], false);
  assert.equal(labels["aria-label"], "Notifications: Nothing needs attention");
  assert.match(pop.innerHTML, /Nothing needs attention/);
  await ctx.imageUpdateCenter();
  const html = fields["#mbody"].innerHTML;
  assert.match(html, /image-check-warning.*429 Too many requests &lt;detail>/);
  assert.match(html, /warn[^>]*>Check unavailable/);
  assert.doesNotMatch(html, /<detail>|updateerror|class="update-select"/);
  ctx.STATE.data.operations = [{id:"app", title:"Update app", status:"failed"}];
  ctx.paintUpdateBadge(2, 1);
  assert.equal(fields["#bellCount"].textContent, 3);
  assert.match(pop.innerHTML, /2 container updates.*Update app failed/);
  assert.doesNotMatch(pop.innerHTML + labels["data-tip"], /check|429/);
});

test("unavailable Homestead images never produce a false up-to-date message here or on a linked cluster", async () => {
  const {ctx} = world(true), toasts = [];
  vm.runInContext(fs.readFileSync("web/js/homestead-update.js", "utf8"), ctx);
  ctx.FLEET = {view:{linked:true, members:[{id:"remote", name:"Remote", reachable:true}]}};
  ctx.toast = (msg, kind) => toasts.push([msg, kind]);
  ctx.api = async () => ({workloads:[{homestead:"self", images:[{error:"Registry timeout"}]}]});
  await ctx.homesteadUpdateCheck();
  assert.equal(toasts.length, 1);
  assert.equal(toasts[0][1], "warn");
  assert.doesNotMatch(toasts[0][0], /up to date/i);
  assert.match(ctx.fleetUpdateRows(), /Check unavailable/);
});

test("muted registry warnings and manual checks do not create duplicate messages", async () => {
  const {ctx} = world(true), toasts = [];
  ctx.toast = (msg, kind) => toasts.push(kind);
  ctx.STATE.data.appSettings = {updates:{notify_failures:false}};
  ctx.api = async () => ({updates:0,errors:1,workloads:[]});
  await ctx.loadImageUpdates();
  ctx.STATE.data.appSettings.updates.notify_failures = true;
  ctx.api = async () => ({updates:0,errors:2,workloads:[]});
  await ctx.loadImageUpdates(true);
  ctx.api = async () => { throw new Error("Unavailable"); };
  await ctx.loadImageUpdates();
  assert.deepEqual(toasts, []);
  await ctx.loadImageUpdates(true);
  assert.deepEqual(toasts, ["warn"]);
});

async function completedUpdate(closeEarly) {
  const w = world();
  let hidden = false, current = false, refreshes = 0, release;
  const gate = new Promise(resolve => { release = resolve; });
  const report = available => ({ channel: "dev", checked_at: "2026-11-08T12:00:00Z",
    updates: available ? 1 : 0, workloads: [{ ns: "lab", name: "app", available,
      images: [{ container: "app", available }] }] });
  w.ctx.STATE.data.imageUpdates = report(true);
  w.fields["#modal"].classList.contains = () => hidden;
  w.ctx.loadImageUpdates = async () => {
    refreshes++;
    return w.ctx.STATE.data.imageUpdates = report(!current);
  };
  const original = w.ctx.api;
  w.ctx.api = async (path, options) => {
    if (path.endsWith("/preview") && current) throw new Error("no image update is currently available");
    if (path.includes("/progress")) {
      await gate;
      if (closeEarly) return {uid: "workload-uid", generation: 4, phase: "starting", ready: 0, desired: 1};
      return {uid: "workload-uid", generation: 4, phase: "ready", ready: 1, desired: 1};
    }
    return original(path, options);
  };
  await w.ctx.imageUpdateReview("lab", "app");
  w.fields["#imageCapacityApprove"].checked = true;
  const running = w.ctx.imageReviewedApply();
  await settle();
  assert.equal(w.sent.filter(x => x.path.endsWith("/apply")).length, 1);
  if (closeEarly) hidden = true;
  release();
  current = true;
  await running;
  await settle();
  return {w, report, refreshes, reopen: () => { hidden = false; }};
}

test("a registry timeout names the app and offers a fresh review without starting anything", async () => {
  for (const retryAll of [true, false]) {
    const w = world(), original = w.ctx.api, seen = [];
    w.fields["#imageReviewRetry"] = {};
    w.fields["#imageReviewOthers"] = {};
    let fail = true;
    w.ctx.api = async (path, opts) => {
      const name = JSON.parse(opts.body).name;
      seen.push(name);
      if (name === "piper" && fail) {
        fail = false;
        throw Object.assign(new Error("The image registry timed out while checking lab/piper."), {body:{image_check_failed:true}});
      }
      return original(path, opts);
    };
    const names = ["n8n", "piper", "prowlarr"];
    await w.ctx.reviewImageActions(names.map(name => ({ns:"lab", name})));
    assert.match(w.fields["#mbody"].innerHTML, /timed out.*lab\/piper[\s\S]*Review 2 other apps[\s\S]*Retry check/);
    assert.doesNotMatch(w.fields["#mbody"].innerHTML, /no longer available|imageCapacityApply/);
    assert.equal(w.ctx.imageReviewReady(), false);
    assert.deepEqual(seen, ["n8n", "piper"]);
    await w.fields[retryAll ? "#imageReviewRetry" : "#imageReviewOthers"].onclick();
    assert.deepEqual(seen.slice(2), retryAll ? names : ["n8n", "prowlarr"]);
    assert.match(w.fields["#mbody"].innerHTML, retryAll ? /Update 3 apps/ : /Update 2 apps/);
    assert.equal(w.ctx.imageReviewReady(), false);
    assert.ok(w.sent.every(x => x.path.endsWith("/preview")));
  }
});

test("a single timeout and a linked Homestead review only offer retry, never a partial release", async () => {
  for (const items of [[{ns:"lab", name:"piper"}],
    [{cluster:"other", ns:"lab", name:"helper", part:"nfs"}, {cluster:"other", ns:"lab", name:"homestead", part:"self"}]]) {
    const w = world();
    w.fields["#imageReviewRetry"] = {};
    w.ctx.api = async () => {
      throw Object.assign(new Error("Registry timed out <details>"), {body:{image_check_failed:true}});
    };
    await w.ctx.reviewImageActions(items);
    assert.match(w.fields["#mbody"].innerHTML, /Registry timed out[\s\S]*Retry check/);
    assert.doesNotMatch(w.fields["#mbody"].innerHTML, /imageReviewOthers|<details>|imageCapacityApply/);
  }
});

test("keeping rollout progress open refreshes a completed update", async () => {
  const {w, refreshes} = await completedUpdate(false);
  assert.equal(refreshes, 1);
  assert.equal(w.ctx.STATE.data.imageUpdates.updates, 0);
});

test("closing rollout progress before ready does not leave a completed update selected", async () => {
  const {w, reopen} = await completedUpdate(true);
  reopen();
  // Reproduce the next review: the server knows it is current, but the browser kept the old candidate.
  await w.ctx.imageUpdateReview("lab", "app");
  assert.equal(w.sent.filter(x => x.path.endsWith("/apply")).length, 1, "review cannot apply the update again");
  assert.equal(w.ctx.STATE.data.imageUpdates.updates, 0,
    "the completed update must leave the browser candidate list after review discovers it is current");
  assert.match(w.fields["#mbody"].innerHTML, /The selected update is no longer available/);
  assert.match(w.fields["#mbody"].innerHTML, /No update was started by this review/);
});


test("opening updates replaces a cached candidate with the current server report", async () => {
  const w = world();
  w.ctx.STATE.data.imageUpdates = { updates: 1, workloads: [{ns: "lab", name: "app", available: true}] };
  let reads = 0;
  w.ctx.loadImageUpdates = async (force, quiet) => {
    assert.equal(force, false, "opening does not force a registry scan");
    reads++;
    return w.ctx.STATE.data.imageUpdates = { updates: 0, workloads: [] };
  };
  await w.ctx.imageUpdateCenter();
  assert.equal(reads, 1);
  assert.match(w.fields["#mbody"].innerHTML, /Images are current/);
  assert.doesNotMatch(w.fields["#mbody"].innerHTML, /imageInlineReview|imageCapacityApply/);
});

test("viewers and a closed update window see the offer without requesting a review", async () => {
  for (const operator of [true, false]) {
    const w = world();
    w.ctx.can = () => operator;
    w.ctx.loadImageUpdates = async () => ({
      workloads: [{ns:"lab", name:"esphome", available:true}],
      policy: {allows_install:!operator, reason:"Wait for the maintenance window."}
    });
    await w.ctx.imageUpdateCenter();
    const html = w.fields["#mbody"].innerHTML;
    assert.match(html, /esphome/);
    assert.match(html, operator ? /maintenance window/ : /operator or admin/);
    assert.doesNotMatch(html, /imageInlineReview|imageCapacityApply|class="update-select"/);
    assert.equal(w.sent.length, 0);
  }
});

test("a late update report does not replace another dialog", async () => {
  const w = world();
  let release;
  w.ctx.loadImageUpdates = () => new Promise(resolve => { release = resolve; });
  const opening = w.ctx.imageUpdateCenter();
  w.ctx.modal("Another dialog", "Keep this content");
  release({ updates: 0, workloads: [] });
  await opening;
  assert.equal(w.fields["#mbody"].innerHTML, "Keep this content");
});

test("a failed report read does not offer a cached update", async () => {
  const w = world();
  w.ctx.STATE.data.imageUpdates = { updates: 1, workloads: [{available: true}] };
  await w.ctx.imageUpdateCenter();
  assert.match(w.fields["#mbody"].innerHTML, /could not be read/);
  assert.doesNotMatch(w.fields["#mbody"].innerHTML, /imageInlineReview|imageCapacityApply/);
});

test("a check that fails says why, and does not blame the registries", async () => {
  const { ctx, fields } = world(true);
  ctx.api = async () => { throw new Error("The cluster's API server did not answer in time <b>."); };
  await ctx.imageUpdateCenter(true);
  assert.match(fields["#mbody"].innerHTML, /The check did not finish/);
  assert.match(fields["#mbody"].innerHTML, /The cluster's API server did not answer in time &lt;b>\./);
  assert.match(fields["#mbody"].innerHTML, /imageUpdateCenter\(true\)/);
  assert.doesNotMatch(fields["#mbody"].innerHTML, /registries could not be checked/);
});

test("opening Image updates without an answer says the list could not be read", async () => {
  const { ctx, fields } = world(true);
  ctx.api = async () => { throw new Error(""); };
  await ctx.imageUpdateCenter();
  assert.match(fields["#mbody"].innerHTML, /Image updates could not be read/);
  assert.match(fields["#mbody"].innerHTML, /Homestead did not answer\. Try again in a moment\./);
});
