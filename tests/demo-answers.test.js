"use strict";
// Every path the demo answers, in every scenario, on both demos and every
// platform: an answer that names something its file cannot see (a fixture left
// behind in another demo file) fails only when it is asked, so ask them all.
const test = require("node:test"), assert = require("node:assert/strict");
const vm = require("node:vm");
const DEMO = require("./helpers/demo-source");

// The paths the demo answers, read as tests/test_api_contract.py demo_paths() reads them.
function paths() {
  const text = DEMO(), keys = new Set();
  for (const m of text.matchAll(/(?:^|[{,])\s*"(\/api\/[^"]+)"\s*:/gm)) keys.add(m[1]);
  for (const m of text.matchAll(/responses\["(\/api\/[^"]+)"\]\s*=(?!=)/g)) keys.add(m[1]);
  return [...keys].sort();
}
function demo({ scenario = "", live = false, platform = "" } = {}) {
  const search = (live ? [] : ["demo=1"]).concat(scenario ? [`demo-scenario=${scenario}`] : [], platform ? [`platform=${platform}`] : []);
  const ctx = { URL, URLSearchParams, Response, console, structuredClone, btoa,
    crypto: { randomUUID: () => "00000000-0000-4000-8000-000000000000" },
    setTimeout: () => 0, clearTimeout() {}, can: () => true,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    location: { search: search.length ? "?" + search.join("&") : "", origin: "https://demo.example.com" },
    HOMESTEAD_DEMO: live, document: { body: null, addEventListener() {} },
    fetch: async () => { throw new Error("demo must never reach a real cluster"); } };
  ctx.window = ctx;
  return DEMO.run(vm.createContext(ctx));
}

test("the demo files load in index.html's order, the scenarios last", () => {
  const files = DEMO.files();
  assert.equal(files[0], "demo.js", "demo.js installs the demo's fetch: the other files only add answers to it");
  if (files.length > 1) assert.equal(files.at(-1), "demo-scenarios.js", "the scenarios change answers the other files make");
  assert.equal(new Set(files).size, files.length, "a demo file tagged twice");
});

test("with the demo off, the demo files set nothing on the page", () => {
  const fetch = async () => "the page's own";
  const ctx = { URL, URLSearchParams, location: { search: "", origin: "https://example.com" }, fetch };
  ctx.window = ctx;
  const before = Object.keys(ctx);
  DEMO.run(vm.createContext(ctx));
  assert.deepEqual(Object.keys(ctx), before);
  assert.equal(ctx.fetch, fetch);
});

test("every demo answer can be asked for in every scenario, demo and platform without a missing name", async () => {
  const all = paths();
  assert.ok(all.length > 400, `only ${all.length} demo paths read`);
  const missing = [];
  for (const scenario of ["", "incidents", "critical"]) for (const live of [false, true]) for (const platform of ["", "k3s", "kubevirt"]) {
    const ctx = demo({ scenario, live, platform });
    for (const path of all) for (const init of [undefined, { method: "POST", body: "{}" }]) {
      try {
        const answer = await ctx.fetch(path, init);
        await answer.text();
      } catch (error) {
        if (error?.name === "ReferenceError") missing.push(`${scenario || "healthy"} live=${live} ${platform || "harvester"} ${init ? "POST" : "GET"} ${path}: ${error.message}`);
      }
    }
  }
  assert.deepEqual(missing, []);
});
