"use strict";
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");

test("managed add-on actions explain the tested policy and link to the actual setting", async () => {
  const calls = [], dialogs = [];
  const reason = "No signed test covers adding components to an existing cluster.";
  const box = {innerHTML: ""};
  const baseline = {applies: true, missing: ["multus"], parts: [{id: "multus", name: "Multus", missing: true}],
    distribution: "k3s", install_blocked: reason};
  const ctx = {STATE: {platform: {distribution: "k3s"}}, esc: String, can: () => true, $: () => box, platformName: () => "k3s",
    modal: (title, html) => dialogs.push(html), jsq: JSON.stringify, api: async path => {
      calls.push(path);
      return path === "/api/platform/baseline" ? baseline : {install_blocked: reason};
    }};
  ctx.window = ctx;
  vm.createContext(ctx);
  require("./helpers/load-ui")(ctx);
  vm.runInContext(fs.readFileSync("web/js/platform.js", "utf8"), ctx);
  await ctx.addonInstall("longhorn");
  assert.deepEqual(calls, ["/api/addons"]);
  assert.match(dialogs[0], /No signed test/);
  assert.match(dialogs[0], /settings\?tab=updates#validatedVersionsCard/);
  await ctx.baselineInstall();
  assert.deepEqual(calls, ["/api/addons", "/api/platform/baseline"]);
  assert.match(box.innerHTML, /Review version policy/);
  assert.doesNotMatch(box.innerHTML, /baselineInstallGo/);
  const network = ctx.baselineHtml(baseline, "network");
  assert.match(network, /Review version policy/);
  assert.doesNotMatch(network, /onclick="baselineInstall\(\)"/);
  assert.match(ctx.baselineHtml({...baseline, install_blocked: ""}, "network"), /Install components/);
});
