// "Since you were last here" (#748): the dashboard card and the Timeline page.
"use strict";
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

const core = require("./helpers/core-source")();
const NOW = 1_790_000_000;

const entry = (at, kind, tone, text, extra = {}) => ({ at: NOW - at, kind, tone, text, app: "", host: "", href: "/containers?q=x", ...extra });
const DATA = {
  since: NOW - 2 * 86400, now: NOW, last_here: NOW - 2 * 86400, clamped: false, more: 0,
  entries: [entry(100, "alert", "ok", "Scheduled job backup ran successfully"),
            entry(900, "schedule", "bad", "backup failed", { app: "apps/backup" }),
            entry(1800, "restart", "warn", "game restarted: Ran out of memory (limit 512 MiB)", { app: "apps/game" }),
            entry(3600, "change", "info", "game changed: Image, by alice", { app: "apps/game" }),
            entry(4000, "host", "info", "node-2 went into maintenance (OS update), back after 7 min", { host: "node-2" }),
            entry(5000, "restart", "warn", "game restarted: Crashed", { app: "apps/game" }),
            entry(6000, "change", "info", "wiki changed: Copies, outside Homestead", { app: "apps/wiki" })],
  counts: { alert: 1, schedule: 1, restart: 2, change: 2, host: 1 },
  unread: [{ source: "audit", label: "Audit log", reason: "shown to admins only", admin_only: true },
           { source: "restarts", label: "App restarts", reason: "Homestead could not read restarts.json <b>" }],
};

function setup(data = DATA, { fail = "" } = {}) {
  const out = { calls: [], posts: [] };
  const ctx = { console, Date, Map, Set, Promise, JSON, Math, URLSearchParams, Number, String, Array, Object,
    document: { addEventListener() {}, hidden: false }, STATE: { data: {}, view: "timeline" }, ME: "alice",
    esc: x => String(x ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;"),
    paint: html => { out.html = html; }, toast: () => {}, $: () => null, $$: () => [], icon: () => "",
    api: async (path, opts) => {
      if (opts) { out.posts.push(path); return { ok: true }; }
      out.calls.push(path);
      if (fail) throw new Error(fail);
      // A chosen range answers differently, so the card and the page can be told apart.
      if (path.includes("since=")) return { ...JSON.parse(JSON.stringify(data)), entries: [], counts: {} };
      return JSON.parse(JSON.stringify(data));
    } };
  ctx.window = ctx;
  vm.createContext(ctx);
  require("./helpers/load-ui")(ctx);
  ctx.jsArg = s => JSON.stringify(String(s ?? "")); ctx.jsq = s => ctx.esc(ctx.jsArg(s));
  vm.runInContext(between(core, "const fmtUp", "const upChipHtml"), ctx);
  vm.runInContext(fs.readFileSync("web/js/timeline.js", "utf8"), ctx);
  return { ctx, out };
}

test("the card counts by kind and lists the five that matter most, worst first", async () => {
  const { ctx } = setup();
  const T = vm.runInContext("Timeline", ctx);
  assert.deepEqual(Array.from(T.top(DATA.entries), e => e.text), [
    "backup failed", "game restarted: Ran out of memory (limit 512 MiB)", "game restarted: Crashed",
    "game changed: Image, by alice", "node-2 went into maintenance (OS update), back after 7 min"]);
  await T.load();
  const html = T.widget({ width: 6 });
  assert.match(html, /2 restarts/);
  assert.match(html, /1 scheduled job/);
  assert.match(html, /ui-chip/);
  assert.doesNotMatch(html, /class="(?:pill|tag)\b/);
  assert.equal((html.match(/class="tl-item/g) || []).length, 5);
});

test("a source that could not be read is said, not left out", async () => {
  const { ctx } = setup();
  const T = vm.runInContext("Timeline", ctx);
  await T.load();
  const html = T.widget({ width: 6 });
  assert.match(html, /Homestead could not read App restarts/);
  assert.match(html, /restarts\.json &lt;b>/, "the reason is escaped");
  assert.match(html, /Audit log: shown to admins only/);
});

test("a timeline that could not be read says so, with the reason", async () => {
  const { ctx } = setup(DATA, { fail: "Homestead is not answering" });
  const T = vm.runInContext("Timeline", ctx);
  await T.load();
  assert.match(T.widget({}), /The timeline could not be read/);
  assert.match(T.widget({}), /Homestead is not answering/);
});

test("nothing since then is said in words", async () => {
  const { ctx } = setup({ ...DATA, entries: [], counts: {}, unread: [] });
  const T = vm.runInContext("Timeline", ctx);
  await T.load();
  assert.match(T.widget({}), /Nothing happened since/);
});

test("the page filters by kind, app and host", async () => {
  const { ctx, out } = setup();
  const T = vm.runInContext("Timeline", ctx);
  assert.deepEqual(T.filter(DATA.entries, { kind: "restart" }).length, 2);
  assert.deepEqual(T.filter(DATA.entries, { app: "apps/game" }).length, 3);
  assert.deepEqual(T.filter(DATA.entries, { host: "node-2" }).length, 1);
  await ctx.viewTimeline();
  assert.equal((out.html.match(/<tr class="tl-row/g) || []).length, 7);
  ctx.timelineFilter("app", "apps/game");
  assert.equal((out.html.match(/<tr class="tl-row/g) || []).length, 3);
  assert.match(out.html, /Homestead could not read App restarts/);
});

test("the page's range asks for that window; since you were last here asks for none", async () => {
  const { ctx, out } = setup();
  await ctx.viewTimeline();
  assert.equal(out.calls.at(-1), "/api/timeline");
  await ctx.timelineRange("week");
  assert.match(out.calls.at(-1), /^\/api\/timeline\?since=\d+$/);
});

test("being here is noted at most once every five minutes", async () => {
  const { ctx, out } = setup();
  const T = vm.runInContext("Timeline", ctx);
  await T.markSeen(1_000_000);
  await T.markSeen(1_000_000 + 60_000);
  await T.markSeen(1_000_000 + 5 * 60_000 + 1);
  assert.deepEqual(out.posts, ["/api/timeline/seen", "/api/timeline/seen"]);
  ctx.ME = null;
  await T.markSeen(1_000_000 + 20 * 60_000);
  assert.equal(out.posts.length, 2, "signed out: nothing to note");
});

test("the admins-only note comes from the server's flag, not its words", async () => {
  const { ctx } = setup({ ...DATA, unread: [{ source: "audit", label: "Audit log", reason: "nur für Admins", admin_only: true }] });
  const T = vm.runInContext("Timeline", ctx);
  await T.load();
  assert.doesNotMatch(T.widget({}), /could not read Audit log/);
});

test("labels are escaped once", async () => {
  const { ctx, out } = setup({ ...DATA, unread: [{ source: "x", label: "Apps & VMs", reason: "r" }] });
  await ctx.viewTimeline();
  assert.match(out.html, /Homestead could not read Apps &amp; VMs/);
  assert.doesNotMatch(out.html, /&amp;amp;/);
});

test("the page's range does not change what the card shows", async () => {
  const { ctx } = setup();
  const T = vm.runInContext("Timeline", ctx);
  await T.load();
  const card = T.widget({});
  await ctx.viewTimeline();
  await ctx.timelineRange("month");
  assert.equal(T.widget({}), card);
});

test("being here is noted as soon as Homestead starts, then on a timer", async () => {
  const { ctx, out } = setup();
  const T = vm.runInContext("Timeline", ctx);
  const timers = [];
  T.start({ setTimeout: (fn, ms) => timers.push(["once", ms, fn]), setInterval: (fn, ms) => timers.push(["every", ms, fn]),
    document: { addEventListener: () => {} } });
  assert.deepEqual(timers.map(([kind]) => kind), ["once", "every"]);
  assert.ok(timers[0][1] <= 5000);
  await timers[0][2]();
  assert.deepEqual(out.posts, ["/api/timeline/seen"]);
});

test("on a phone the app or host stays apart from the sentence, and the range fits", async () => {
  const { ctx, out } = setup();
  await ctx.viewTimeline();
  assert.match(out.html, /game restarted: Crashed<span class="dim xs"> · apps\/game<\/span>/);
  assert.match(out.html, />Since last visit</);
});

// #871: the page refreshes itself; a filter chosen on it lasts until the page is opened again.
const rows = html => (html.match(/<tr class="tl-row/g) || []).length;

test("a refresh keeps the kind, app and host chosen", async () => {
  const { ctx, out } = setup();
  ctx.NAV_TOKEN = 1;
  await ctx.viewTimeline();
  ctx.timelineFilter("kind", "restart");
  ctx.timelineFilter("app", "apps/game");
  assert.equal(rows(out.html), 2);
  await ctx.viewTimeline();                  // the refresh loop calls the view again, same page
  assert.equal(rows(out.html), 2);
  assert.match(out.html, /<option value="apps\/game" selected>/);
});

test("opening the page again starts with every event", async () => {
  const { ctx, out } = setup();
  ctx.NAV_TOKEN = 1;
  await ctx.viewTimeline();
  ctx.timelineFilter("kind", "restart");
  ctx.NAV_TOKEN = 2;                         // go() counts every navigation
  await ctx.viewTimeline();
  assert.equal(rows(out.html), 7);
});

test("a range change keeps the filter, and a choice the new window lacks stays shown", async () => {
  const { ctx, out } = setup();
  ctx.NAV_TOKEN = 1;
  await ctx.viewTimeline();
  ctx.timelineFilter("host", "node-2");
  await ctx.timelineRange("week");           // this window answers with no entries
  assert.match(out.html, /<option value="node-2" selected>/);
  assert.equal(rows(out.html), 0);
  await ctx.viewTimeline();                  // and the refresh after it keeps both
  assert.match(out.html, /<option value="node-2" selected>/);
  assert.match(out.calls.at(-1), /^\/api\/timeline\?since=\d+$/);
});

test("a menu with nothing to choose besides All is not shown", async () => {
  const noHosts = { ...DATA, entries: DATA.entries.filter(e => !e.host), counts: { ...DATA.counts, host: 0 } };
  const { ctx, out } = setup(noHosts);
  ctx.NAV_TOKEN = 1;
  await ctx.viewTimeline();
  assert.doesNotMatch(out.html, /aria-label="Host"/);
  assert.match(out.html, /aria-label="App"/);
  const bare = { ...DATA, entries: DATA.entries.map(e => ({ ...e, app: "", host: "" })) };
  const second = setup(bare);
  await second.ctx.viewTimeline();
  assert.doesNotMatch(second.out.html, /aria-label="(?:App|Host)"/);
});

test("an event with an app and a host shows both", async () => {
  const withHost = { ...DATA, entries: [entry(100, "restart", "warn", "game restarted: Crashed", { app: "apps/game", host: "node-1" })] };
  const { ctx, out } = setup(withHost);
  await ctx.viewTimeline();
  assert.match(out.html, /game restarted: Crashed<span class="dim xs"> · apps\/game · node-1<\/span>/);
  ctx.timelineFilter("host", "node-1");
  assert.equal(rows(out.html), 1);
});
