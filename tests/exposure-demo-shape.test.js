"use strict";

/* The demo's answer for GET /api/network/exposure has the server's shape: the
   same sheet tests/test_exposure.py holds build()'s answer to
   (tests/fixtures/exposure-answer-shape.json), so the two cannot drift apart. */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const DEMO = require("./helpers/demo-source");

const sheet = JSON.parse(fs.readFileSync("tests/fixtures/exposure-answer-shape.json", "utf8"));
const keys = o => Object.keys(o).sort();

async function demoAnswer() {
  const ctx = { URL, URLSearchParams, Response, console, structuredClone, btoa,
    crypto: { randomUUID: () => "00000000-0000-4000-8000-000000000000" },
    setTimeout: () => 0, clearTimeout() {}, can: () => true,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    location: { search: "?demo=1", origin: "https://demo.example.com" },
    document: { body: null, addEventListener() {} },
    fetch: async () => { throw new Error("demo must never reach a real cluster"); } };
  ctx.window = ctx;
  DEMO.run(vm.createContext(ctx));
  return JSON.parse(JSON.stringify(await (await ctx.fetch("/api/network/exposure")).json()));
}

test("the demo's exposure answer has the server's keys and values", async () => {
  const a = await demoAnswer();
  assert.deepEqual(keys(a), [...sheet.answer].sort());
  assert.ok(a.apps.length > 0);
  for (const r of a.apps) {
    assert.deepEqual(keys(r), [...sheet.app].sort(), r.name);
    assert.deepEqual(keys(r.firewall), [...sheet.firewall].sort(), r.name);
    assert.ok(sheet.values.group.includes(r.group), r.name);
    assert.ok(sheet.values.orphan.includes(r.orphan), r.name);
    assert.ok(sheet.values["firewall.state"].includes(r.firewall.state), r.name);
    for (const p of r.paths) {
      assert.deepEqual(keys(p), [...sheet.path].sort(), `${r.name} ${p.kind}`);
      assert.deepEqual(keys(p.via), [...sheet.via].sort(), `${r.name} ${p.kind}`);
      assert.ok(sheet.values["path.kind"].includes(p.kind), p.kind);
      assert.ok(sheet.values["path.funnel"].includes(p.funnel), `${r.name} ${p.kind} ${p.funnel}`);
    }
  }
  for (const u of a.unread) {
    assert.deepEqual(keys(u), [...sheet.unread].sort());
    assert.ok(sheet.values["unread.source"].includes(u.source));
  }
  for (const n of a.not_read) {
    assert.deepEqual(keys(n), [...sheet.not_read].sort());
    assert.ok(sheet.values["not_read.reason"].includes(n.reason));
    assert.ok(sheet.values["not_read.group"].includes(n.group));
  }
  for (const c of a.connectors) {
    assert.deepEqual(keys(c), [...sheet.connector].sort());
    assert.ok(sheet.values["connector.state"].includes(c.state));
    assert.ok(sheet.values["connector.tunnel"].includes(c.tunnel));
    assert.ok(sheet.values["connector.kind"].includes(c.kind));
  }
});

test("the demo's Service row with no app read is unmatched, as the server says when policies exist", async () => {
  const a = await demoAnswer();
  const old = a.apps.find(r => r.name === "sonarr-old");
  assert.equal(old.orphan, "none");
  assert.equal(old.firewall.state, "unmatched");
});

test("the demo shows apps whose only doubt is a tunnel, as the server groups them", async () => {
  const a = await demoAnswer();
  assert.ok(a.connectors.length > 0);
  assert.deepEqual([a.unread, a.not_read], [[], []]);
  // With a tunnel and no other doubt the server never sends "cluster" or "unknown".
  assert.deepEqual(a.apps.filter(r => ["cluster", "unknown"].includes(r.group)), []);
  assert.deepEqual(a.apps.filter(r => r.group === "tunnel").map(r => r.name).sort(), ["edge-tunnel", "postgres"]);
  assert.ok(a.apps.find(r => r.name === "postgres").paths.some(p => p.kind === "cluster_address"));
});

test("the demo shows Tailscale paths with and without a port on every host, and one that Funnel opens to the internet", async () => {
  const a = await demoAnswer();
  const withKind = kind => a.apps.filter(r => r.paths.some(p => p.kind === kind)).map(r => r.group);
  assert.deepEqual([withKind("tailnet"), withKind("funnel")], [["lan", "tailnet"], ["internet"]]);
  const both = a.apps.find(r => r.group === "lan" && r.paths.some(p => p.kind === "tailnet"));
  assert.deepEqual(both.paths.map(p => p.kind), ["node_port", "tailnet"]);
});
