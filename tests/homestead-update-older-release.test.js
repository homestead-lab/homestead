"use strict";
// Installing a named Homestead release older than the running one (#1787): the
// server's review names it as older (homestead_update_rollouts.older_release_warning,
// tests/test_named_release_older.py). The review dialog shows that warning in its
// notes, and Install stays off until the warnings are accepted.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const updateState = require("../web/js/update-state.js");

const OLDER = "v2.8.334 is older than the running v2.9.1. Going back is not tested. Settings and records saved since "
  + "may be ignored or rewritten. The older release puts back its own permissions and node probe scripts, so features "
  + "added since may stop working.";

function setup(warnings) {
  const sent = [], fields = {"#imageCapacityApprove": {checked: false}, "#imageCapacityApply": {},
    "#modal": {classList: {contains: () => false}}};
  const ctx = {console, URLSearchParams, Map, Date, Promise, encodeURIComponent,
    document: {addEventListener() {}, getElementById: id => fields["#" + id] || null}, STATE: {data: {}},
    HomesteadUpdateState: updateState, $: id => fields[id], $$: () => [], esc: s => String(s).replaceAll("<", "&lt;"),
    toast: () => {}, setTimeout: cb => cb(), sessionStorage: {setItem() {}, removeItem() {}},
    modal: (_title, body) => {
      delete fields["#imageReviewLoading"]; delete fields["#imageQueue"];
      if (body.includes('id="imageReviewLoading"')) fields["#imageReviewLoading"] = {};
      if (body.includes('id="imageQueue"')) fields["#imageQueue"] = {innerHTML: ""};
      fields["#mbody"] = {innerHTML: body};
    },
    api: async (path, options) => {
      const body = options?.body ? JSON.parse(options.body) : null;
      sent.push({path, body});
      if (path.endsWith("/preview")) return {capacity: {blocked: false, warnings, candidates: [], requires_confirmation: true},
        capacity_token: "signed", action: "update",
        images: [{container: "homestead", before: "example/homestead@sha256:a", after: "example/homestead@sha256:b",
          before_tag: "2.9.1", after_tag: "2.8.334", rollback: "example/homestead@sha256:a"}],
        ...(warnings.includes(OLDER) ? {older: {running: "2.9.1", chosen: "2.8.334"}} : {})};
      if (path.includes("/progress")) return {uid: "uid", generation: 4, phase: "ready", ready: 1, desired: 1};
      return {uid: "uid", generation: 4, phase: "starting", ready: 0, desired: 1};
    }};
  ctx.window = ctx;
  vm.createContext(ctx); require("./helpers/core-text")(ctx);
  vm.runInContext(fs.readFileSync("web/js/metrics-utils.js", "utf8"), ctx);
  ctx.jsArg = s => JSON.stringify(String(s ?? "")); ctx.jsq = s => (ctx.esc || String)(ctx.jsArg(s));
  vm.runInContext(fs.readFileSync("web/js/ui.js", "utf8"), ctx);
  vm.runInContext(require("./helpers/workloads-source")(), ctx);
  return {ctx, fields, sent};
}
const named = {ns: "lab", name: "homestead", part: "self", version: "2.8.334"};

test("an older release shows the server's warning and installs only once the warnings are accepted", async () => {
  const t = setup([OLDER]);
  await t.ctx.reviewImageActions([named]);
  assert.equal(t.sent[0].body.version, "2.8.334", "the review asks for the named release");
  const html = t.fields["#mbody"].innerHTML;
  assert.match(html, /v2\.8\.334 is older than the running v2\.9\.1/, "the warning is a note, not hidden as routine");
  assert.match(html, /permissions and node probe scripts/);
  assert.match(html, /Update despite the warnings/);
  await t.ctx.imageReviewedApply();
  assert.equal(t.sent.filter(s => s.path.endsWith("/apply")).length, 0, "nothing installs before the warnings are accepted");
  t.fields["#imageCapacityApprove"].checked = true;
  await t.ctx.imageReviewedApply();
  assert.equal(t.sent.filter(s => s.path.endsWith("/apply")).length, 1);
});
