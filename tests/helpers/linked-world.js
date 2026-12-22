"use strict";

/* The whole app's scripts, as index.html loads them, over two linked clusters
   in the view of all of them (#1905): "home", the one signed in to, and
   "branch". fetch answers per cluster and keeps what was asked of which, so a
   test clicks a row and reads where each request went. The page is a stand-in:
   nothing is laid out, and an element is there when index.html or the test
   names it. */
const assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const between = require("./between");

const html = fs.readFileSync("web/index.html", "utf8");
const scripts = [...html.matchAll(/<script src="\/js\/([^"?]+)\?v=/g)].map(m => m[1])
  .filter(file => !/^demo/.test(file) && !/^(app|recorder|theme-init|mobile-refresh)\.js$/.test(file));
const appjs = fs.readFileSync("web/js/app.js", "utf8"), cut = (from, to) => between(appjs, from, to);
// The real refresh loop, without the rest of app.js, which starts the app.
const LOOP = cut("const LOAD_HOLDS_REFRESH_MS", "window.go = go;") + cut("async function refresh(", "window.refresh = refresh;")
  + cut("function startLoop()", "/* ---------------- nav");
// The pages that show every cluster's rows, so the ones a row can be held on.
const PAGES = { workloads: "viewWorkloads", vms: "viewVMs", nodes: "viewNodes", storage: "viewStorage", flow: "viewFlow" };

const site = (id, name) => ({ id, name, handle: id, self: id === "home" });
const HOME = site("home", "cluster-a"), BRANCH = site("branch", "cluster-b");

function anything() {
  const fn = function () { return anything(); };
  return new Proxy(fn, { get: (t, k) => k === Symbol.toPrimitive ? () => "" : k === Symbol.iterator ? function* () {} : k === "then" ? undefined : k in t ? t[k] : (t[k] = anything()),
    apply: () => anything(), construct: () => anything() });
}
function element(id, classes = []) {
  const set = new Set(classes);
  const own = { id, innerHTML: "", textContent: "", value: "", dataset: {}, children: [], childElementCount: 0, style: { setProperty() {} },
    classList: { contains: c => set.has(c), add: c => set.add(c), remove: c => set.delete(c), toggle: (c, on) => ((on ?? !set.has(c)) ? set.add(c) : set.delete(c)) },
    querySelectorAll: () => [], querySelector: () => null, getAttribute: () => null, hasAttribute: () => false, contains: () => false, closest: () => null };
  return new Proxy(own, { get: (t, k) => k in t ? t[k] : k === "then" || typeof k === "symbol" ? undefined : (t[k] = anything()), set: (t, k, v) => { t[k] = v; return true; } });
}

/* view: the page open. answers: { home: {path: body}, branch: {path: body} }.
   all: whether the page shows every cluster. ids: more elements to have. */
function linkedWorld(view, answers = {}, { all = true, linked = true, ids = [] } = {}) {
  let timer = 1;
  const timers = new Map(), callers = new Set(), sent = [], clicks = [], shown = [], els = {};
  const add = (id, classes) => (els[`#${id}`] ||= element(id, classes));
  for (const m of html.matchAll(/ id="([^"]+)"/g)) add(m[1], m[1] === "modal" || m[1] === "gate" ? ["hidden"] : []);
  ["mbody", "mtitle", "mtools", ...ids].forEach(id => add(id));
  els[".modalbox"] = element(".modalbox");
  const document = new Proxy({ querySelector: s => els[s] || null, querySelectorAll: () => [], getElementById: id => els[`#${id}`] || null, cookie: "", hidden: false,
    addEventListener(kind, fn, capture) { if (kind === "click" && capture) clicks.push(fn); if (kind === "visibilitychange") shown.push(fn); }, createElement: () => element("new") },
  { get: (t, k) => k in t ? t[k] : (t[k] = anything()) });
  const location = { pathname: `/${view}`, search: "", hash: "", href: `https://homestead.example.com/${view}`, protocol: "https:", host: "homestead.example.com", origin: "https://homestead.example.com" };
  const store = { getItem: key => (key === "homestead.fleet.mode" && all ? "all" : null), setItem() {}, removeItem() {} };
  const ctx = { console, document, location, navigator: anything(), history: anything(), screen: anything(), innerHeight: 900, innerWidth: 1400, localStorage: store,
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} }, matchMedia: () => ({ matches: false, addEventListener() {} }), setTimeout: (fn, ms) => { if (!ms) setImmediate(fn); else timers.set(++timer, { fn, ms }); return timer; }, clearTimeout: id => timers.delete(id),
    setInterval: () => 0, MutationObserver: class { observe() {} disconnect() {} }, ResizeObserver: class { observe() {} disconnect() {} }, IntersectionObserver: class { observe() {} disconnect() {} }, clearInterval() {}, requestAnimationFrame: () => 0, addEventListener() {}, removeEventListener() {}, AbortController, AbortSignal, URL, URLSearchParams,
    Map, Set, Promise, TextDecoder, TextEncoder, Intl, performance, structuredClone, crypto: globalThis.crypto, getComputedStyle: () => anything(), CSS: { escape: String },
    fetch: async (path, opts = {}) => {
      const named = opts.headers?.["X-Homestead-Cluster"] || "", cluster = named || "home", bare = path.split("?")[0];
      const byCaller = named && callers.has(path);
      sent.push({ path, bare, cluster, named, byCaller, method: opts.method || "GET", body: opts.body && JSON.parse(opts.body), opts });
      const tagged = (rows, whose) => (Array.isArray(rows) ? rows.map(row => ({ ...row, site: whose })) : []);
      const list = `/api/${bare.slice("/api/fleet/all/".length)}`;
      const body = bare.startsWith("/api/fleet/all/") ? [...tagged(answers.home?.[list], HOME), ...tagged(answers.branch?.[list], BRANCH)] : answers[cluster]?.[bare] ?? {};
      return { ok: true, status: 200, headers: { get: name => (name === "content-type" ? "application/json" : null) }, json: async () => structuredClone(body), text: async () => "" };
    } };
  ctx.window = ctx.self = ctx.globalThis = ctx;
  vm.createContext(ctx);
  for (const file of scripts) {
    // auth.js ends by signing in, which is not part of what is tested.
    const code = fs.readFileSync(`web/js/${file}`, "utf8").replace(/^(window\.)?boot\(\).*$/m, "");
    vm.runInContext(code, ctx, { filename: file });
  }
  const run = code => vm.runInContext(code, ctx);
  ctx.__view = linked ? { self: "home", linked: true, members: [{ ...HOME, reachable: true }, { ...BRANCH, reachable: true }] } : { self: "home", linked: false, members: [{ ...HOME, reachable: true }] };
  run(`FLEET.view = __view; STATE.view = ${JSON.stringify(view)}; STATE.platform = { longhorn: true, kubevirt: true }; ME = "someone"; noteRefresh = () => {};
    const VIEWS = { ${Object.entries(PAGES).map(([v, fn]) => `${v}: ["", ${fn}, true]`).join(", ")} };`);
  run(LOOP);
  // A page asks each cluster about its own rows by name; that is not a guess about whose a request is.
  const route = ctx.fleetRoute;
  ctx.fleetRoute = (path, opts) => { if (opts?.headers?.["X-Homestead-Cluster"]) callers.add(path); else callers.delete(path); return route(path, opts); };
  sent.length = 0;
  const click = target => clicks.forEach(fn => { try { fn({ target, preventDefault() {}, stopPropagation() {} }); } catch { /* another script's own listener: the stand-in page is not whole */ } });
  const rowOf = cluster => ({ closest: s => (s.includes("[data-cluster]") ? { dataset: { cluster } } : null) });
  return { ctx, run, sent, els, answers, location, click, shown,
    clickRow(cluster = "branch") { click(rowOf(cluster)); assert.equal(run("fleetTarget()"), cluster, "the row's cluster is held"); },
    // What waits five seconds or less, a page's poll among them, runs now.
    tick() { for (const [id, { fn, ms }] of [...timers]) if (ms <= 5000) { timers.delete(id); fn(); } },
    openDialog: () => els["#modal"].classList.remove("hidden"),
    where: bare => sent.filter(s => s.bare === bare).map(s => s.cluster),
    text: (id = "mbody") => String(els[`#${id}`].innerHTML).replace(/<[^>]+>/g, " ").replace(/\s+/g, " ") };
}
const settle = async () => { for (let i = 0; i < 40; i++) await new Promise(resolve => setImmediate(resolve)); };

module.exports = { linkedWorld, settle, PAGES, HOME, BRANCH };
