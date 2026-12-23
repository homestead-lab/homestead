"use strict";

/* Platform versions: the header pill has to agree with the rows under it. */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");

function card(report) {
  const ctx = { console, Date, Map, Set, Promise, document: { addEventListener() {} }, STATE: { data: {} },
    $: () => null, $$: () => [], icon: () => "", safeHref: String, safeUrl: String,
    esc: v => String(v ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`) };
  ctx.window = ctx; vm.createContext(ctx); require("./helpers/load-ui")(ctx);
  ctx.jsArg = s => JSON.stringify(String(s ?? "")); ctx.jsq = s => ctx.esc(ctx.jsArg(s));
  vm.runInContext(fs.readFileSync("web/js/views-cluster.js", "utf8"), ctx);
  const html = vm.runInContext("componentsCard", ctx)(report);
  return { html, pill: (html.match(/<span class="ui-chip [^"]*">([^<]*)<\/span>/) || [])[1] };
}
const part = (id, fields) => ({ id, name: id, installed: "v1.0.0", newest: "v1.0.0", next: "", behind: false, ...fields });

test("parts that Harvester upgrades and that are behind don't read as up to date", () => {
  const { pill } = card({ harvester: true, components: [
    part("longhorn", { newest: "v1.9.1", behind: true, how: "harvester" }),
    part("kubevirt", { newest: "v1.6.0", behind: true, how: "harvester" }),
    part("cdi", { newest: "v1.62.0", behind: true, how: "harvester" })] });
  assert.notEqual(pill, "up to date");
  assert.match(pill, /3 newer.*Harvester/);
});

test("a part installed outside Homestead that is behind says who upgrades it", () => {
  const { pill } = card({ components: [part("multus", { newest: "v4.2.0", behind: true, how: "manual" })] });
  assert.match(pill, /1 newer.*outside Homestead/);
});

test("an upgrade Homestead can start still leads", () => {
  const { pill } = card({ components: [part("longhorn", { newest: "v1.9.1", next: "v1.9.1", behind: true, how: "helmchart" }),
    part("multus", { newest: "v4.2.0", behind: true, how: "manual" })] });
  assert.equal(pill, "1 update");
});

test("nothing behind reads as up to date", () => {
  assert.equal(card({ components: [part("longhorn", { how: "helmchart" })] }).pill, "up to date");
});

test("every release-notes link has the same label", () => {
  const { html } = card({ components: [part("longhorn", { how: "helmchart", notes_url: "https://example.com/a" }),
    part("kubevirt", { how: "helmchart", notes_url: "https://example.com/b" })] });
  assert.doesNotMatch(html, />Notes</);
  assert.equal((html.match(/Release notes/g) || []).length, 2);
});


test("up to date is independent of the test verdict for the installed version", () => {
  const render = result => card({components: [part("cdi", {how: "helmchart", installed_validation: result})]}).html;
  assert.match(render({status: "untested"}), /up to date[\s\S]*Installed version · No test result yet/);
  const run = "https://github.com/homestead-lab/homestead/actions/runs/1234";
  const inconclusive = render({status: "untested", inconclusive: true, reason: "Node checks failed", evidence: run});
  assert.match(inconclusive, /Installed version · Test inconclusive · Node checks failed/);
  assert.ok(inconclusive.includes(`href="${run}"`));
  const passed = render({status: "validated", evidence: run});
  assert.match(passed, /Installed version · Passed Homestead tests/);
  assert.ok(passed.includes(`href="${run}"`));
  const fixed = render({status: "bad", reason: "Disk import failed", workaround_available: true});
  assert.match(fixed, /Known issue · workaround available · Disk import failed/);
  assert.doesNotMatch(fixed, /Passed Homestead tests/);
});

function confirmationNote(confirmation, settings = { platform: "validated", host: "validated" }) {
  const ctx = { console, Date, Map, Set, Promise, document: { addEventListener() {} }, STATE: { data: {} },
    $: () => null, $$: () => [], icon: () => "", safeHref: String, safeUrl: String,
    esc: v => String(v ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`) };
  ctx.window = ctx; vm.createContext(ctx); require("./helpers/load-ui")(ctx);
  ctx.jsArg = s => JSON.stringify(s); ctx.jsq = s => ctx.esc(ctx.jsArg(s));
  vm.runInContext(fs.readFileSync("web/js/views-cluster.js", "utf8"), ctx);
  return vm.runInContext("validatedConfirmationNote", ctx)({ confirmation, settings });
}

test("a version list not confirmed this month says why new updates wait, and an admin can tick to go on", () => {
  assert.equal(confirmationNote({ ok: true, confirmed: 1800000000, reason: "", allowed: null }), "");
  assert.equal(confirmationNote(undefined), "", "an older server sends no confirmation");
  const reason = "Homestead last confirmed its tested-versions list 31 days ago, on 2027-01-15.";
  const waiting = confirmationNote({ ok: false, confirmed: 1800000000, reason, allowed: null });
  assert.match(waiting, /New updates wait for a confirmed version list/);
  assert.ok(waiting.includes("31 days ago"));
  assert.match(waiting, /<input type="checkbox" id="validatedGoOn" data-need="admin" onchange="validatedGoOn\(this\.checked, 1800000000\)">/);
  const allowed = confirmationNote({ ok: false, confirmed: 1800000000, reason,
    allowed: { by: "ada", at: 1802678400, until: 1805270400 } });
  assert.match(allowed, /New updates are allowed with an unconfirmed version list/);
  assert.match(allowed, /Allowed by ada until 2027-03-17\./);
  assert.match(allowed, /id="validatedGoOn" checked data-need="admin"/);
});

test("before the first download the note offers no tick, since it would start nothing", () => {
  const reason = "Tested updates wait until Homestead has downloaded its tested-versions list.";
  const note = confirmationNote({ ok: false, can_allow: false, confirmed: 1800000000, reason, allowed: null });
  assert.ok(note.includes(reason));
  assert.doesNotMatch(note, /validatedGoOn|type="checkbox"/);
});

test("with Custom versions the note says only new tested clusters wait, and does not warn about updates", () => {
  const custom = { platform: "custom", host: "any" };
  const note = confirmationNote({ ok: false, can_allow: true, confirmed: 1800000000, reason: "31 days ago.", allowed: null }, custom);
  assert.doesNotMatch(note, /New updates wait|ui-callout/);
  assert.match(note, /<details[^>]*>.*New tested VM clusters wait for a confirmed version list/s);
  assert.match(note, /id="validatedGoOn"/, "the tick a new tested cluster needs stays within reach");
  assert.equal(confirmationNote({ ok: true, confirmed: 1800000000, reason: "", allowed: null }, custom), "");
});
