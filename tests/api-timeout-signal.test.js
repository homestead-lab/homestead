"use strict";
/* api()'s timeout holds when the caller also passes its own abort signal
   (deep sweep 20-9): the host maintenance progress read passes both, and
   waited 30 s instead of 10 s before "Still trying". */
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");

function load() {
  const seen = [];
  const ctx = { window: {}, AbortController, AbortSignal, Promise, setTimeout, clearTimeout,
    fetch: (path, opts) => { seen.push(opts.signal); return new Promise((_, fail) => {
      const stop = () => fail(Object.assign(new Error("aborted"), { name: "AbortError" }));
      if (opts.signal?.aborted) stop(); else opts.signal?.addEventListener("abort", stop);
    }); } };
  ctx.window = ctx; ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync("web/js/core-api.js", "utf8"), ctx);
  return { ctx, seen };
}

test("a caller's signal and a timeout: the request ends at the timeout", async () => {
  const { ctx, seen } = load();
  const mine = new AbortController();
  const how = await Promise.race([
    ctx.api("/api/operations", { keep: true, timeout: 50, signal: mine.signal }).then(() => "answered", e => e.message),
    new Promise(done => setTimeout(() => done("still waiting after 3 s"), 3000))]);
  assert.equal(how, "aborted", "ended by the timeout");
  assert.notEqual(seen[0], mine.signal, "a signal that also carries the timeout");
});

test("a caller's signal and a timeout: the caller can still stop it", async () => {
  const { ctx } = load();
  const mine = new AbortController();
  const pending = ctx.api("/api/operations", { keep: true, timeout: 60000, signal: mine.signal });
  mine.abort();
  await assert.rejects(pending, /aborted/);
});

/* A browser without AbortSignal.any still keeps both. */
async function withoutAny(timeout, abort) {
  const { ctx } = load();
  ctx.AbortSignal = { timeout: AbortSignal.timeout.bind(AbortSignal) };
  const mine = new AbortController();
  const pending = ctx.api("/api/operations", { keep: true, timeout, signal: mine.signal });
  if (abort) mine.abort();
  return Promise.race([pending.then(() => "answered", e => e.message),
    new Promise(done => setTimeout(() => done("still waiting after 3 s"), 3000))]);
}
test("without AbortSignal.any, the timeout still ends the request", async () => {
  assert.equal(await withoutAny(50, false), "aborted");
});
test("without AbortSignal.any, the caller can still stop it", async () => {
  assert.equal(await withoutAny(60000, true), "aborted");
});

test("without AbortSignal.any, the first signal to fire passes its reason on and both listeners come off", () => {
  const { ctx } = load();
  ctx.AbortSignal = { timeout: AbortSignal.timeout.bind(AbortSignal) };
  const one = new AbortController(), two = new AbortController();
  const added = [], removed = [];
  for (const [name, signal] of [["one", one.signal], ["two", two.signal]]) {
    const add = signal.addEventListener.bind(signal), remove = signal.removeEventListener.bind(signal);
    signal.addEventListener = (type, f, o) => { added.push(name); add(type, f, o); };
    signal.removeEventListener = (type, f, o) => { removed.push(name); remove(type, f, o); };
  }
  const both = ctx.eitherSignal(one.signal, two.signal);
  const reason = new DOMException("the read took too long", "TimeoutError");
  one.abort(reason);
  assert.equal(both.aborted, true);
  assert.equal(both.reason, reason, "a timeout stays a TimeoutError");
  assert.deepEqual(removed.sort(), added.sort(), "no listener is left on either signal");
});
