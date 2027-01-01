"use strict";
/* A Multus whose status could not be read is said to be unread: nothing offers to install it on that guess. */
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");

const WHY = "Homestead could not read whether Multus is installed. Try again in a moment.";
const multus = over => ({ installed: false, ready: false, installing: false, unread: false, state: "absent",
  detail: "Multus is not installed", issues: [], repairable: false, diagnostic_command: "sudo k3s kubectl", ...over });
const UNREAD = multus({ unread: true, state: "unknown", detail: "Cannot read Multus status; check API access and permissions" });
const baseline = (over, missing = []) => ({ applies: true, distribution: "k3s", install_blocked: "", missing,
  parts: [{ id: "multus", name: "Multus", why: "LAN addresses", installed: false, missing: false, unread: "", ...over }] });

function page(answers) {
  const card = { hidden: true, innerHTML: "" }, body = { innerHTML: "" };
  const there = { installed: true, installing: false };
  const all = { "/api/self/health": { unread: "timed out" }, "/api/shares/nfs/server": { error: "timed out" }, "/api/host-console": null,
    ...answers, "/api/addons": { distribution: "k3s", helm_controller: true, install_blocked: "", kvm: {}, longhorn: there,
      kubevirt: there, kube_vip: there, ...answers["/api/addons"] } };
  const ctx = { console, STATE: { data: {} }, $: key => ({ "#addonsCard": card, "#mbody": body })[key] || null, $$: () => [],
    esc: v => String(v ?? ""), jsq: v => JSON.stringify(v), can: () => true, modal: (_title, html) => { body.innerHTML = html; },
    guideCopy: text => `<pre>${text}</pre>`, actionBar: () => "", toast() {}, api: async path => all[path] };
  ctx.window = ctx; vm.createContext(ctx);
  require("./helpers/load-ui")(ctx);
  vm.runInContext(fs.readFileSync("web/js/platform.js", "utf8"), ctx);
  return { ctx, card, body };
}

test("Add-ons offers no Install for a Multus it could not read, and a way to read it again", async () => {
  const { ctx, card } = page({ "/api/addons": { multus: UNREAD }, "/api/platform/baseline": baseline({ unread: WHY }) });
  await ctx.addonsPaint();
  assert.match(card.innerHTML, /<b>Multus<\/b> <span class="ui-chip bad">status unavailable/);
  assert.match(card.innerHTML, /Cannot read Multus status/);
  assert.match(card.innerHTML, /onclick="addonsPaint\(\)">Try again/);
  assert.doesNotMatch(card.innerHTML, /addonInstall\("multus"\)|Install Multus|baselineInstall|not installed yet/);
});

test("an unread Multus does not ask for another version policy", async () => {
  const { ctx, card } = page({ "/api/addons": { multus: UNREAD, install_blocked: "No signed test." }, "/api/platform/baseline": baseline({ unread: WHY }) });
  await ctx.addonsPaint();
  assert.doesNotMatch(card.innerHTML, /needs Custom versions/);
});

test("Add-ons still offers Install for a Multus that was read and is not there, and Repair where that is known", async () => {
  let t = page({ "/api/addons": { multus: multus() }, "/api/platform/baseline": baseline({ missing: true }, ["multus"]) });
  await t.ctx.addonsPaint();
  assert.match(t.card.innerHTML, /addonInstall\("multus"\)">Install Multus/);
  assert.match(t.card.innerHTML, /baselineInstall\(\)/);
  t = page({ "/api/addons": { multus: { ...UNREAD, repairable: true, state: "configuration-error" } }, "/api/platform/baseline": baseline({ unread: WHY }) });
  await t.ctx.addonsPaint();
  assert.match(t.card.innerHTML, /multusRepair\(\)/);
});

test("Networking and the install dialog say Multus was not read, not that nothing is missing", async () => {
  const { ctx, body } = page({ "/api/platform/baseline": baseline({ unread: WHY }) });
  const html = ctx.baselineHtml(baseline({ unread: WHY }), "network", false);
  assert.match(html, /The required components could not be checked/);
  assert.ok(html.includes(WHY));
  assert.doesNotMatch(html, /baselineInstall/);
  await ctx.baselineInstall();
  assert.ok(body.innerHTML.includes(WHY));
  assert.doesNotMatch(body.innerHTML, /All required components are installed/);
});

test("Install titles a Multus it could not read as not checked, not as not installed", async () => {
  const result = { innerHTML: "" }, go = { disabled: false, textContent: "" }, toasts = [];
  const t = page({});
  const why = `Multus could not be checked, so it was not installed: ${WHY}`;
  t.ctx.api = async () => ({ ok: false, detail: why, results: [{ id: "multus", ok: false, held: true, unread: true, detail: WHY }] });
  t.ctx.$ = key => ({ "#bl_result": result, "#bl_go": go })[key] || null;
  t.ctx.toast = (text, kind) => toasts.push([text, kind]);
  await t.ctx.baselineInstallGo();
  assert.match(result.innerHTML, /multus: not checked/);
  assert.doesNotMatch(result.innerHTML, /not installed<|All required components are installed/);
  assert.deepEqual(toasts, [[why, "bad"]]);
});

test("Install titles a component waiting for CPU as waiting, not as not checked", async () => {
  const result = { innerHTML: "" }, go = { disabled: false, textContent: "" };
  const t = page({});
  const wait = "multus is waiting: n1 has 0m CPU unrequested.";
  t.ctx.api = async () => ({ ok: false, detail: `Multus was not installed now: ${wait}`,
    results: [{ id: "multus", ok: false, held: true, unread: false, detail: wait }] });
  t.ctx.$ = key => ({ "#bl_result": result, "#bl_go": go })[key] || null;
  await t.ctx.baselineInstallGo();
  assert.match(result.innerHTML, /multus: waiting/);
  assert.doesNotMatch(result.innerHTML, /not checked/);
});
