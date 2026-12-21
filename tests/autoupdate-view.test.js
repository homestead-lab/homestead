"use strict";
// An app's Updates dialog says how its last automatic update ended (homestead_autoupdate.py).
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");

function dialog(status, message) {
  let shown = "";
  const c = { window: {}, console, document: { addEventListener() {} }, $: () => null, $$: () => [], tip: t => t,
    esc: s => String(s ?? "").replaceAll("<", "&lt;"), modal: (title, html) => { shown = html; },
    STATE: { data: { wl: [{ ns: "lab", name: "web", update_mode: "auto" }], operations: [{ kind: "auto-update", status, message,
      started_at: "2026-12-20T10:00:00Z", auto_update: { namespace: "lab", name: "web" } }] } } };
  vm.createContext(c);
  c.jsArg = s => JSON.stringify(String(s ?? "")); c.jsq = s => c.esc(c.jsArg(s));
  for (const f of ["web/js/ui.js", "web/js/autoupdate.js"]) vm.runInContext(fs.readFileSync(f, "utf8"), c);
  c.window.wlUpdateMode("lab", "web");
  return shown;
}

test("an automatic update that ended because the app was stopped is not shown as under way", () => {
  const html = dialog("cancelled", "Nothing was updated: web is stopped");
  assert.match(html, /Last automatic update: stopped · Nothing was updated: web is stopped/);
  assert.doesNotMatch(html, /under way/);
});

test("one still going is under way, and a finished one worked", () => {
  assert.match(dialog("running", "Waiting"), /Last automatic update: under way/);
  assert.match(dialog("succeeded", "Updated"), /Last automatic update: worked/);
});
