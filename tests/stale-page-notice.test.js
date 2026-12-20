"use strict";
/* Old data says so (#1797). When the page's refreshes keep failing, the page
   used to keep its last data with no mark: after three failed refreshes in a
   row one band under the header says since when the page has not updated, and
   the next refresh that works takes it away. The real api() and refresh() run
   here, with fetch and the page in fakes; the browser group (pages-live,
   tests/integration/navigation-aborts-reads.mjs) runs it in Chromium. */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

const app = fs.readFileSync("web/js/app.js", "utf8");
const coreApi = fs.readFileSync("web/js/core-api.js", "utf8");
const html = fs.readFileSync("web/index.html", "utf8");

function element(id) {
  const classes = new Set();
  let html = "";
  const el = {
    id, attrs: {}, dataset: {}, writes: 0,
    get className() { return [...classes].join(" "); },
    set className(value) { classes.clear(); for (const c of String(value).split(/\s+/).filter(Boolean)) classes.add(c); el.writes++; },
    classList: {
      contains: c => classes.has(c),
      add: c => { if (!classes.has(c)) { classes.add(c); el.writes++; } },
      remove: c => { if (classes.has(c)) { classes.delete(c); el.writes++; } },
      toggle: (c, on = !classes.has(c)) => { on ? el.classList.add(c) : el.classList.remove(c); return on; },
    },
    get innerHTML() { return html; },
    set innerHTML(value) { html = String(value); el.writes++; },
    get textContent() { return html.replace(/<[^>]*>/g, ""); },
    setAttribute(name, value) { el.attrs[name] = String(value); },
    getAttribute(name) { return name in el.attrs ? el.attrs[name] : null; },
  };
  return el;
}
let page;

/* A page whose view reads one thing, the way Volumes does: a read that fails
   is kept to itself (the page keeps what it had), so the refresh "works". */
function world({ swallow = true } = {}) {
  let now = 1_000_000;
  const views = element("views"), gate = element("gate"), band = element("staleNotice");
  gate.classList.add("hidden");
  // As index.html draws it: empty and hidden.
  band.className = "setup-return hidden"; band.setAttribute("role", "alert"); band.writes = 0;
  page = { nodes: { views, gate, staleNotice: band } };
  let answer = () => Promise.resolve({ ok: true, status: 200, headers: { get: k => k === "content-type" ? "application/json" : null }, json: async () => ({}) });
  const view = async () => { const read = api("/api/volumes"); await (swallow ? read.catch(() => null) : read); };
  const ctx = {
    STATE: { view: "volumes", data: {} }, VIEWS: { volumes: ["Volumes", view, true] },
    $: sel => page.nodes[sel.replace(/^#/, "")] || null,
    V: () => views,
    Date: { now: () => now },
    fetch: (path, opts) => answer(path, opts),
    toast: () => { }, go: () => { },
    esc: s => String(s), jsArg: s => JSON.stringify(String(s)),
    fmtClock: at => `clock(${at})`,
    UI: { button: (label, onclick) => `<button onclick='${onclick}'>${label}</button>` },
    AbortController, AbortSignal, Promise, setTimeout, clearTimeout, DOMException, Error, Object, String, JSON,
  };
  ctx.window = ctx; ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(coreApi, ctx);
  ctx.window.NAV_TOKEN = 1;
  vm.runInContext(between(app, "/* A page load still running", "/* The main refresh loop"), ctx);
  // The view is defined outside the context: it calls the context's api().
  const api = (...args) => ctx.api(...args);
  return {
    ctx, views,
    notice: () => page.nodes.staleNotice,
    shown: () => !page.nodes.staleNotice.classList.contains("hidden"),
    later: ms => { now += ms; },
    now: () => now,
    answers: fn => { answer = fn; },
    refresh: (...args) => ctx.refresh(...args),
  };
}
const unreachable = () => Promise.reject(new TypeError("Failed to fetch"));
const jsonError = status => () => Promise.resolve({ ok: false, status, statusText: "Error",
  headers: { get: k => k === "content-type" ? "application/json" : null }, json: async () => ({ error: "The cluster's API server did not answer" }) });
const gatewayPage = status => () => Promise.resolve({ ok: false, status, statusText: "Bad Gateway",
  headers: { get: k => k === "content-type" ? "text/html" : null }, text: async () => "<html>Bad gateway</html>" });

async function failTimes(w, n) { for (let i = 0; i < n; i++) { w.later(15000); await w.refresh(); } }

test("the band is in the page from the start, empty and hidden, so its first words are read out", () => {
  const tag = html.match(/<aside id="staleNotice"[^>]*>[^<]*<\/aside>/)?.[0] || "";
  assert.match(tag, /role="alert"/);
  assert.match(tag, /class="setup-return hidden"/);
  assert.match(tag, /><\/aside>$/, "nothing in it until it is needed");
});

test("two refreshes with no answer show nothing; the third shows one notice saying since when", async () => {
  const w = world();
  await w.refresh();
  const fresh = w.now();
  w.answers(unreachable);
  await failTimes(w, 2);
  assert.equal(w.shown(), false, "two failures are not yet worth a notice");
  await failTimes(w, 1);
  assert.equal(w.shown(), true);
  assert.match(w.notice().textContent, new RegExp(`No answer from Homestead since clock\\(${fresh}\\)`));
  assert.equal(w.notice().getAttribute("role"), "alert", "read out once when it appears");
  assert.match(w.notice().innerHTML, /onclick='refresh\(true\)'>Try again</);
});

test("the next refresh that works takes the notice away", async () => {
  const w = world();
  await w.refresh();
  w.answers(unreachable);
  await failTimes(w, 3);
  assert.equal(w.shown(), true);
  w.answers(() => Promise.resolve({ ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => ({}) }));
  w.later(15000); await w.refresh();
  assert.equal(w.shown(), false);
  // And the count starts again: two more failures are not enough.
  w.answers(unreachable);
  await failTimes(w, 2);
  assert.equal(w.shown(), false);
});

test("an idle page is not repainted: more failures, or refreshes that work, write nothing", async () => {
  const w = world();
  for (let i = 0; i < 5; i++) { w.later(15000); await w.refresh(); }
  assert.equal(w.notice().writes, 0, "refreshes that work never touch the band");
  w.answers(unreachable);
  await failTimes(w, 3);
  assert.equal(w.shown(), true);
  const writes = w.notice().writes;
  await failTimes(w, 6);
  assert.equal(w.notice().writes, writes, "the notice is written once, not on every failed refresh");
  assert.equal(w.views.writes, 0, "the page itself is never touched");
});

test("Homestead answering with an error: the page could not be refreshed", async () => {
  const w = world({ swallow: false });
  await w.refresh();
  const fresh = w.now();
  w.answers(jsonError(500));
  await failTimes(w, 3);
  assert.equal(w.shown(), true);
  assert.match(w.notice().textContent, new RegExp(`This page could not be refreshed since clock\\(${fresh}\\)`));
});

test("a proxy's error page in place of Homestead's answer is no answer", async () => {
  for (const status of [502, 503, 504]) {
    const w = world();
    await w.refresh();
    w.answers(gatewayPage(status));
    await failTimes(w, 3);
    assert.match(w.notice()?.textContent || "", /No answer from Homestead/, `HTTP ${status}`);
  }
});

test("a click, a kept read or a dialog's own read with no answer during a refresh does not count", async () => {
  const w = world(), others = [];
  const ok = () => Promise.resolve({ ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => ({}) });
  w.answers(path => {
    if (path !== "/api/volumes") return unreachable();
    // Started while the page's read runs: they see the refresh under way.
    others.push(w.ctx.api("/api/hosts/restart", { method: "POST" }).catch(() => null),
      w.ctx.api("/api/operations", { keep: true }).catch(() => null),
      w.ctx.api("/api/nodes/impact", { signal: new AbortController().signal }).catch(() => null));
    return ok();
  });
  await failTimes(w, 4);
  await Promise.all(others);
  assert.equal(others.length, 12, "each refresh had three other reads with no answer");
  assert.equal(w.shown(), false, "the refreshes themselves worked");
});

test("a read cancelled on purpose is not a failure", async () => {
  const w = world();
  w.answers(() => Promise.reject(new DOMException("The user aborted a request.", "AbortError")));
  await failTimes(w, 4);
  assert.equal(w.shown(), false);
});

test("a refresh that times out counts as no answer", async () => {
  const w = world();
  w.answers(() => new Promise(() => { }));
  for (let i = 0; i < 3; i++) {
    const tick = new AbortController();
    const running = w.refresh(false, tick.signal);
    tick.abort(new DOMException("The read took too long", "TimeoutError"));
    await running;
  }
  assert.equal(w.shown(), true);
  assert.match(w.notice().textContent, /No answer from Homestead/);
});

test("a refresh skipped (one already running, the page still loading) counts neither way", async () => {
  const w = world();
  w.answers(unreachable);
  await failTimes(w, 2);
  w.ctx.STATE.loadingFor = w.ctx.window.NAV_TOKEN; w.ctx.STATE.loadingSince = w.now();
  for (let i = 0; i < 3; i++) assert.equal(await w.refresh(), false);
  w.ctx.STATE.loadingFor = null;
  assert.equal(w.shown(), false, "skipped ticks are not failures");
  await failTimes(w, 1);
  assert.equal(w.shown(), true, "nor do they reset the count");
});

test("failures of a page since left do not count for the page shown now", async () => {
  const w = world();
  w.answers(unreachable);
  await failTimes(w, 2);
  w.ctx.window.NAV_TOKEN++;
  await failTimes(w, 2);
  assert.equal(w.shown(), false, "the new page has failed twice, not four times");
});

test("answers from before, served because new ones were not ready in time, count as refreshes that did not work", async () => {
  const w = world();
  await w.refresh();
  const fresh = w.now();
  w.answers(() => Promise.resolve({ ok: true, status: 200, json: async () => ({}),
    headers: { get: k => (k === "content-type" ? "application/json" : k === "x-homestead-old" ? "1" : null) } }));
  await failTimes(w, 3);
  assert.equal(w.shown(), true, "an answer from before is not a refresh that worked");
  assert.match(w.notice().textContent, new RegExp(`This page could not be refreshed since clock\\(${fresh}\\)`));
  assert.match(w.notice().textContent, /The page shows what was read then/);
});
