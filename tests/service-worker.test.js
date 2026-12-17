const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

/* Runs web/sw.js against a stand-in for the browser's service worker scope. */
function worker({ pending, subscription = { endpoint: "https://fcm.googleapis.com/x" }, windows = [], displayError = false, showing = [] }) {
  const handlers = {};
  const shown = [];
  const fetched = [];
  const opened = [];
  const self = {
    location: new URL("https://home.example.com/"),
    addEventListener: (type, fn) => { handlers[type] = fn; },
    registration: {
      pushManager: { getSubscription: async () => subscription },
      showNotification: async (title, options) => { if(displayError)throw new Error("display failed");shown.push({ title, ...options }); },
      // What is in the notification shade already.
      getNotifications: async () => showing,
    },
    clients: {
      matchAll: async () => windows,
      openWindow: async url => { opened.push(url); },
      claim: async () => {},
    },
    skipWaiting: async () => {},
    navigator: {},
  };
  const context = {
    self, URL, Response, Promise, JSON, atob, Uint8Array,
    caches: { open: async () => ({ add: async () => {}, put: async () => {} }), keys: async () => [], match: async () => null },
    fetch: async (url, options) => {
      fetched.push({ url, options });
      return pending(url, options);
    },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "..", "web", "sw.js"), "utf8"), context);
  const fire = async (type, extra = {}) => {
    let done;
    const event = { waitUntil: p => { done = p; }, ...extra };
    handlers[type](event);
    await done;
  };
  return { fire, shown, fetched, opened };
}

const answer = body => async () => ({ ok: true, status: 200, json: async () => body });

test("ordinary icons and vendor paths bypass the worker, only server-confirmed immutable files are saved", async () => {
  let saved = 0, policy = "no-cache";
  const sw = worker({pending:async () => ({ok:true,type:"basic",headers:{get:()=>policy},clone(){saved++;}})});
  async function get(path) {
    let response;
    await sw.fire("fetch",{request:{method:"GET",url:"https://home.example.com"+path},respondWith:p=>{response=p;}});
    await response;
  }
  await get("/icons/logo.png"); await get("/vendor/font.woff2");
  assert.equal(sw.fetched.length,0);
  await get("/icons/logo.png?v=old");
  assert.equal(saved,0);
  policy="public, max-age=31536000, immutable";
  await get("/icons/logo.png?v=current"); await get("/vendor/@current/font.js"); await get("/assets/name.0123456789.svg");
  assert.equal(saved,3);
});

test("a push shows what Homestead says happened", async () => {
  const sw = worker({ pending: answer({ active: 1, alerts: [
    { key: "health:Node:h1", title: "Node h1 is down", body: "node is NotReady", severity: "critical",
      phase: "raised", href: "/nodes", at: 100 }] }) });
  await sw.fire("push");

  assert.equal(sw.shown.length, 1);
  assert.equal(sw.shown[0].title, "Node h1 is down");
  assert.equal(sw.shown[0].tag, "health:Node:h1", "its resolution replaces it");
  assert.equal(sw.shown[0].requireInteraction, true, "an outage stays until seen");
  assert.equal(sw.shown[0].data.href, "/nodes");
  const call = sw.fetched[0];
  assert.equal(call.url, "/api/alerts/pending");
  assert.equal(call.options.headers["X-Homestead-Auth"], "1");
  assert.equal(JSON.parse(call.options.body).endpoint, "https://fcm.googleapis.com/x");
});

test("many at once become one summary", async () => {
  const alerts = Array.from({ length: 5 }, (_, i) => ({ key: `k${i}`, title: `Alert ${i}`, severity: "degraded", phase: "raised" }));
  const sw = worker({ pending: answer({ alerts }) });
  await sw.fire("push");

  assert.equal(sw.shown.length, 1);
  assert.equal(sw.shown[0].title, "5 Homestead notifications");
});

test("signed out, it still says to look", async () => {
  const sw = worker({ pending: async () => ({ ok: false, status: 401, json: async () => ({}) }) });
  await sw.fire("push");

  assert.equal(sw.shown.length, 1);
  assert.match(sw.shown[0].body, /sign in/);
});

test("nothing new, nothing shown", async () => {
  const sw = worker({ pending: answer({ alerts: [] }) });
  await sw.fire("push");
  assert.equal(sw.shown.length, 0);
});

test("a tap opens the page, or tells the open app where to go", async () => {
  const notification = { data: { href: "/containers?panel=web" }, close() {} };
  const fresh = worker({ pending: answer({}) });
  await fresh.fire("notificationclick", { notification });
  assert.deepEqual(fresh.opened, ["/containers?panel=web"]);

  const messages = [];
  const open = { url: "https://home.example.com/", postMessage: m => messages.push(m), focus: async () => {} };
  const running = worker({ pending: answer({}), windows: [open] });
  await running.fire("notificationclick", { notification });
  assert.deepEqual(JSON.parse(JSON.stringify(messages)), [{ type: "homestead-open", href: "/containers?panel=web" }]);
  assert.deepEqual(running.opened, []);
});

test("a notification cannot send the app to another site", async () => {
  const sw = worker({ pending: answer({}) });
  await sw.fire("notificationclick", { notification: { data: { href: "https://evil.example/" }, close() {} } });
  assert.deepEqual(sw.opened, []);
});


test("delivery is confirmed only after notifications display successfully",async()=>{
 const payload={known:true,latest:7,alerts:[{key:"disk",title:"Drive needs attention",severity:"critical",phase:"worsened"}]};
 const good=worker({pending:answer(payload)});await good.fire("push");
 assert.equal(good.fetched.at(-1).url,"/api/alerts/delivered");assert.equal(JSON.parse(good.fetched.at(-1).options.body).latest,7);
 const failed=worker({pending:answer(payload),displayError:true});await assert.rejects(failed.fire("push"),/display failed/);
 assert.equal(failed.fetched.length,1);assert.equal(good.shown[0].requireInteraction,true);
});
test("recovery is quiet and never requests persistent attention",async()=>{
 const sw=worker({pending:answer({alerts:[{key:"disk",title:"Drive warnings cleared",severity:"critical",phase:"resolved"}]})});
 await sw.fire("push");assert.equal(sw.shown[0].silent,true);assert.equal(sw.shown[0].renotify,false);assert.equal(sw.shown[0].requireInteraction,false);
});
test("connectivity failure does not claim a new cluster incident",async()=>{
 const sw=worker({pending:async()=>{throw new Error("offline");}});await sw.fire("push");
 assert.equal(sw.shown[0].title,"Homestead notification details unavailable");assert.equal(sw.shown[0].renotify,false);assert.doesNotMatch(sw.shown[0].body,/Something changed/);
});
test("a second alert while one shows becomes one summary, so Android does not bundle them under its own icon", async () => {
  const closed = [];
  const earlier = { tag: "health:Node:h1", title: "Node h1 is down", close: () => closed.push("health:Node:h1") };
  const sw = worker({ showing: [earlier], pending: answer({ alerts: [{ key: "disk", title: "Drive needs attention", severity: "degraded", phase: "raised" }] }) });
  await sw.fire("push");
  assert.equal(sw.shown.length, 1);
  assert.equal(sw.shown[0].title, "2 Homestead notifications");
  assert.equal(sw.shown[0].tag, "homestead-summary");
  assert.match(sw.shown[0].body, /Drive needs attention · Node h1 is down/);
  assert.equal(sw.shown[0].badge, "/icons/badge-96.png");
  assert.deepEqual(closed, ["health:Node:h1"]);
  // The summary remembers what it holds, so the next push adds to it.
  const next = worker({ showing: [{ tag: "homestead-summary", title: "2 Homestead notifications", data: sw.shown[0].data, close() {} }],
    pending: answer({ alerts: [{ key: "vip", title: "Address conflict", severity: "degraded", phase: "raised" }] }) });
  await next.fire("push");
  assert.equal(next.shown[0].title, "3 Homestead notifications");
});

test("an update to the one alert showing stays that alert", async () => {
  const sw = worker({ showing: [{ tag: "disk", title: "Drive needs attention", close() { throw new Error("not closed"); } }],
    pending: answer({ alerts: [{ key: "disk", title: "Drive warnings cleared", severity: "degraded", phase: "resolved" }] }) });
  await sw.fire("push");
  assert.equal(sw.shown[0].tag, "disk");
});

test("summaries prioritize critical conditions and bound lock-screen text",async()=>{
 const alerts=Array.from({length:6},(_,i)=>({key:String(i),title:i===0?"Critical disk":"x".repeat(200),severity:i===0?"critical":"degraded",phase:"raised",at:i}));
 const sw=worker({pending:answer({alerts})});await sw.fire("push");
 assert.match(sw.shown[0].body,/^Critical disk/);assert.ok(sw.shown[0].body.length<=300);assert.equal(sw.shown[0].data.href,"/settings?tab=device");
});

/* A stand-in for one Cache: requests kept by their full URL, as the browser keys them. */
function store(urls) {
  const kept = new Map(urls.map(url => [url, "old"]));
  const key = request => typeof request === "string" ? new URL(request, "https://home.example.com/").href : request.url;
  return {
    kept,
    keys: async () => [...kept.keys()].map(url => new Request(url)),
    delete: async request => kept.delete(key(request)),
    put: async (request, response) => { kept.set(key(request), response); },
    match: async request => kept.get(key(request)),
    add: async () => {},
  };
}

/* Loads web/sw.js with one cache, then makes a page load that the server answers with html. */
async function navigate(cache, html, { ok = true, type = "basic", contentType = "text/html; charset=utf-8", offline = false } = {}) {
  const handlers = {};
  const self = { location: new URL("https://home.example.com/"), addEventListener: (type, fn) => { handlers[type] = fn; },
    registration: {}, clients: { claim: async () => {} }, skipWaiting: async () => {}, navigator: {} };
  const page = () => ({ ok, type, status: ok ? 200 : 500, headers: new Headers({ "Content-Type": contentType }), clone: page, text: async () => html });
  const context = { self, URL, Response, Request, Headers, Promise, JSON, atob, Uint8Array,
    caches: { open: async () => cache, keys: async () => [], match: async request => cache.match(request) },
    fetch: async () => { if (offline) throw new TypeError("Failed to fetch"); return page(); } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "..", "web", "sw.js"), "utf8"), context);
  const pending = [];
  let answered;
  handlers.fetch({ request: { method: "GET", mode: "navigate", url: "https://home.example.com/settings" },
    respondWith: p => { answered = p; }, waitUntil: p => { pending.push(p); } });
  await answered.catch(() => {});
  await Promise.all(pending);
  for (let i = 0; i < 5; i++) await new Promise(resolve => setImmediate(resolve));
  return [...cache.kept.keys()].map(url => url.replace("https://home.example.com", "")).sort();
}

/* The release this sw.js says, as bump_version.py writes it. */
const RELEASE = /const VERSION = "([^"]+)"/.exec(fs.readFileSync(path.join(__dirname, "..", "web", "sw.js"), "utf8"))[1];

test("a page load keeps only the files of the build that page names", async () => {
  const cache = store([
    `https://home.example.com/assets/homestead-mark.svg?v=${RELEASE}`,
    "https://home.example.com/js/core.js?v=c111111111111", "https://home.example.com/style.css?v=c111111111111",
    "https://home.example.com/vendor/@c111111111111/xterm/xterm.js",
    "https://home.example.com/js/core.js?v=c222222222222", "https://home.example.com/vendor/@c222222222222/xterm/xterm.js",
    "https://home.example.com/icons/icon-192.png", "https://home.example.com/vendor/fonts/Inter.0123456789.woff2",
  ]);
  const left = await navigate(cache, '<script src="/js/core.js?v=c222222222222"></script>');
  // The sign-in mark is named by the release even on other builds (auth.js), so it stays.
  assert.deepEqual(left, ["/", `/assets/homestead-mark.svg?v=${RELEASE}`, "/icons/icon-192.png", "/js/core.js?v=c222222222222",
    "/vendor/@c222222222222/xterm/xterm.js", "/vendor/fonts/Inter.0123456789.woff2"]);
});

test("a page that names no build leaves the cache as it was", async () => {
  const cache = store(["https://home.example.com/js/core.js?v=c111111111111"]);
  const left = await navigate(cache, "<p>Signing in</p>");
  assert.deepEqual(left, ["/", "/js/core.js?v=c111111111111"]);
});

test("only an html page is read for its build", async () => {
  const cache = store(["https://home.example.com/js/core.js?v=c111111111111"]);
  const left = await navigate(cache, '<script src="/js/core.js?v=c222222222222"></script>', { contentType: "text/plain" });
  assert.deepEqual(left, ["/", "/js/core.js?v=c111111111111"]);
});

test("a failed, offline or other-site page load leaves the cache as it was", async () => {
  const html = '<script src="/js/core.js?v=c222222222222"></script>';
  for (const how of [{ ok: false }, { type: "opaqueredirect" }, { offline: true }]) {
    const cache = store(["https://home.example.com/js/core.js?v=c111111111111"]);
    const left = await navigate(cache, html, how);
    assert.deepEqual(left, ["/js/core.js?v=c111111111111"], JSON.stringify(how));
  }
});
