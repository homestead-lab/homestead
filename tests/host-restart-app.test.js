"use strict";
// An app's "may stop while its host restarts" switch (homestead.io/host-restart: stop).
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");

function load({ wl = [], imageUpdateMap = {}, answer = null } = {}) {
  const sent = [], toasts = [], steps = [];
  const fields = { "#mbody": { innerHTML: "", querySelector: () => null } };
  const c = { window: {}, console, URLSearchParams, Map, Set, document: { addEventListener() {} },
    $: s => fields[s] || null, $$: () => [], esc: s => String(s ?? "").replaceAll("<", "&lt;").replaceAll('"', "&quot;"), tip: t => t,
    STATE: { data: { wl, imageUpdateMap }, view: "" },
    modal: (title, body) => { steps.push(`modal ${title}`); fields["#mbody"].innerHTML = body; },
    closeModal: () => steps.push("close"), toast: (m, kind) => toasts.push([kind, m]),
    api: async (path, options) => { sent.push([path, JSON.parse(options.body)]); return answer || { ok: true, stop: true, detail: "Saved" }; } };
  c.window = c;
  vm.createContext(c);
  c.jsArg = s => JSON.stringify(String(s ?? "")); c.jsq = s => c.esc(c.jsArg(s));
  for (const f of ["web/js/ui.js", "web/js/host-restart-app.js"]) vm.runInContext(fs.readFileSync(f, "utf8"), c);
  return { c, fields, sent, toasts, steps, html: () => fields["#mbody"].innerHTML };
}

test("the switch opens with the app's own setting and saves the other", async () => {
  const t = load({ wl: [{ ns: "home", name: "recorder", host_restart: "" }] });
  t.c.wlHostRestart("home", "recorder");
  assert.ok(t.steps.includes("modal Host restarts · recorder"));
  assert.match(t.html(), /value="ask" checked/);
  assert.match(t.html(), /Stop while its host restarts/);
  assert.match(t.html(), /id="hr_go"[^>]*data-need="admin"|data-need="admin"[^>]*id="hr_go"/, "an administrator's, as Restart host is");
  t.fields["#hr_go"] = { dataset: { ns: "home", name: "recorder" }, disabled: false };
  t.fields["#mbody input[name=hr_mode]:checked"] = { value: "stop" };
  await t.c.hostRestartSave();
  assert.deepEqual(t.sent, [["/api/workloads/host-restart", { ns: "home", name: "recorder", stop: true }]]);
  assert.equal(t.c.STATE.data.wl[0].host_restart, "stop", "the list shows it at once");
});

test("a marked app opens marked", () => {
  const t = load({ wl: [{ ns: "home", name: "recorder", host_restart: "stop" }] });
  t.c.wlHostRestart("home", "recorder");
  assert.match(t.html(), /value="stop" checked/);
});

test("an app git applies is set in git, with the line to add", () => {
  const t = load({ wl: [{ ns: "home", name: "synced" }],
    imageUpdateMap: { "home/synced": { managed: { by: "Flux", source: "Kustomization flux-system/apps", detected: true } } } });
  t.c.wlHostRestart("home", "synced");
  assert.match(t.html(), /Set it in git/);
  assert.match(t.html(), /homestead\.io\/host-restart: stop/);
  assert.doesNotMatch(t.html(), /id="hr_go"/, "nothing to save here");
});
