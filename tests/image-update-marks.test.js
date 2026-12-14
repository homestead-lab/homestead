"use strict";
// Image update marks in the Apps list (#TBD-image-update-checks): a tag whose
// newer versions cannot be told apart gets a quiet "i", not a failed check.
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");

function load() {
  const c = { scheduleTag: () => "", autoUpdateTag: () => "", remoteRow: () => false, can: () => true, window: {}, console, URLSearchParams, Map, Set, Date, document: { addEventListener() {} },
    $: () => null, $$: () => [], esc: s => String(s ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;"),
    STATE: { data: {} }, tip: t => `<span class="tip">${t}</span>`, icon: () => "" };
  vm.createContext(c);
  c.jsArg = s => JSON.stringify(String(s ?? "")); c.jsq = s => c.esc(c.jsArg(s));
  for (const f of ["web/js/ui.js", ...require("./helpers/workloads-source").paths(), ...require("./helpers/lifecycle-source").files(), ...require("./helpers/storage-source").files()])
    vm.runInContext(fs.readFileSync(f, "utf8"), c);
  return c;
}

const app = { ns: "lab", name: "demo", desired: 1, ready: 1 };

test("an app whose tag is not followed gets a quiet i with the reason on hover", () => {
  const html = load().workloadStateTags(app, { images: [{ container: "main", not_followed: true, error: "" }] }, { row: true });
  assert.match(html, /class="tip unchecked-tip"[^>]*data-tip="Only new builds of this tag are checked\. Homestead cannot tell which tags of this image are newer versions\.">i<\/span>/);
  assert.doesNotMatch(html, /check failed/);
});

test("an app whose tag is followed gets no mark", () => {
  const html = load().workloadStateTags(app, { images: [{ container: "main", error: "" }] }, { row: true });
  assert.doesNotMatch(html, /newer versions/);
  assert.equal(load().notFollowedMark(null), "");
});
