"use strict";
// Set reservations from use: how the review shows StatefulSets beside apps.
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");

function setup() {
  const ctx = { console, URLSearchParams, Map, Set, Date, Promise, encodeURIComponent, clearTimeout,
    document: { addEventListener() {} }, STATE: { data: {} }, $: () => null, $$: () => [], toast: () => {}, tip: t => t,
    esc: value => String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])) };
  ctx.window = ctx; vm.createContext(ctx); require("./helpers/load-ui")(ctx); ctx.jsq = value => ctx.esc(JSON.stringify(value));
  for (const file of ["web/js/core-format.js", "web/js/metrics-utils.js", ...require("./helpers/lifecycle-source").files(),
    "web/js/views-workloads-balance.js"]) vm.runInContext(fs.readFileSync(file, "utf8"), ctx);
  // Top-level consts are not properties of the context; read them by name.
  for (const name of ["RESERVE", "RESERVE_STS_NOTE", "reserveName", "reserveCores"]) ctx[name] = vm.runInContext(name, ctx);
  return ctx;
}

const sts = (extra = {}) => ({ id: "sts:lab/postgres", kind: "sts", ns: "lab", name: "postgres", replicas: 2, rolls: true, missing: true, chosen: false,
  changes: [{ container: "app", cpu: "100m", memory: "512Mi", cpu_now_m: 0, memory_now_mi: 0, from_limit: [], capped: [], lowers: false,
    cpu_p95_m: 60, mem_p95_mi: 400, mem_max_mi: 450, days: 7, hours: 168 }], ...extra });
const app = (extra = {}) => ({ ...sts(), id: "lab/paperless", kind: "app", name: "paperless", replicas: 1, rolls: true, ...extra });
const plan = (apps, skipped = []) => ({ apps, skipped, max: 50, review_token: "t" });

test("a StatefulSet row shows its name, a chip and why it is not ticked", () => {
  const c = setup(); c.RESERVE.chosen = new Set();
  const html = c.reservationsHtml(plan([sts()]));
  assert.match(html, /<span class="mono">lab\/postgres<\/span>/);
  assert.doesNotMatch(html, />sts:lab\/postgres</);
  assert.match(html, /StatefulSet/);
  assert.match(html, /It restarts one copy at a time and often holds a database, so it is not ticked by default\./);
  // Its checkbox still names the row by its id.
  assert.match(html, /reservationsItem\(&quot;sts:lab\/postgres&quot;,this\.checked\)/);
});

test("one that waits for its copies to be deleted says when it takes the reservation", () => {
  const c = setup(); c.RESERVE.chosen = new Set();
  assert.match(c.reservationsHtml(plan([sts({ rolls: false })])),
    /It takes the new reservation when its copies next start\. Homestead does not restart them\./);
});

test("a stopped StatefulSet says it takes the reservation when it next starts", () => {
  const c = setup(); c.RESERVE.chosen = new Set();
  const html = c.reservationsHtml(plan([sts({ replicas: 0 })]));
  assert.match(html, /Stopped\. It uses the new reservation when it next starts\./);
  assert.doesNotMatch(html, /It restarts one copy at a time/);
});

test("the lead and the acknowledgement count StatefulSets apart", () => {
  const c = setup();
  c.RESERVE.chosen = new Set(["lab/paperless", "sts:lab/postgres"]);
  const html = c.reservationsHtml(plan([app(), sts()]));
  assert.match(html, /Sets what 1 app and 1 StatefulSet reserve from their use over the last week\. Each restarts once, one at a time, and a StatefulSet one copy at a time\./);
  assert.match(html, /Restart 1 app and 1 StatefulSet now/);
});

test("a ticked StatefulSet that waits for its copies to be deleted is not said to restart", () => {
  const c = setup();
  c.RESERVE.chosen = new Set(["lab/paperless", "sts:lab/postgres", "sts:lab/redis"]);
  const html = c.reservationsHtml(plan([app(), sts({ rolls: false }), sts({ id: "sts:lab/redis", name: "redis" })]));
  assert.match(html, /Sets what 1 app and 2 StatefulSets reserve from their use over the last week\. 1 app and 1 StatefulSet restart once, one at a time, and a StatefulSet one copy at a time\. 1 StatefulSet takes its new reservation when its copies next start\./);
  assert.match(html, /Restart 1 app and 1 StatefulSet now/);
  c.RESERVE.chosen = new Set(["sts:lab/postgres"]);
  const alone = c.reservationsHtml(plan([sts({ rolls: false })]));
  assert.match(alone, /Sets what 1 StatefulSet reserves from its use over the last week\. 1 StatefulSet takes its new reservation when its copies next start\./);
  assert.match(alone, /Set the reservations/);
  assert.doesNotMatch(alone, /<span>Restart/);
});

test("with no StatefulSet ticked the lead and the acknowledgement are as before", () => {
  const c = setup();
  c.RESERVE.chosen = new Set(["lab/paperless", "lab/web"]);
  const html = c.reservationsHtml(plan([app(), app({ id: "lab/web", name: "web" }), sts()]));
  assert.match(html, /Sets what 2 apps reserve from their use over the last week\. Each restarts once, one at a time\./);
  assert.match(html, /Restart these 2 apps now/);
});

test("StatefulSets left out are named as people read them", () => {
  const c = setup(); c.RESERVE.chosen = new Set();
  const html = c.reservationsHtml(plan([], [{ id: "sts:media/db", why: "Flux applies it.", yaml: "kind: StatefulSet" },
    { id: "sts:lab/cache", why: "A suggestion needs a day of readings." }]));
  assert.match(html, /<span class="mono">media\/db<\/span> \(StatefulSet\): Flux applies it\./);
  assert.match(html, /<span class="mono">lab\/cache<\/span> \(StatefulSet\): A suggestion needs/);
  assert.deepEqual({ ...c.reserveName("sts:lab/cache") }, { name: "lab/cache", sts: true });
  assert.deepEqual({ ...c.reserveName("lab/web") }, { name: "lab/web", sts: false });
});

test("the toast counts StatefulSets apart", async () => {
  const c = setup(), toasts = [];
  c.RESERVE.plan = plan([app({ chosen: true }), sts({ chosen: true }), sts({ id: "sts:lab/redis", name: "redis", chosen: true })]);
  c.$ = sel => sel === "#reserveRestart" ? { checked: true } : null;
  c.api = async () => ({});
  c.closeModal = () => {};
  c.toast = (text, tone) => toasts.push([text, tone]);
  await c.reservationsStart();
  assert.deepEqual(toasts, [["Setting reservations on 1 app and 2 StatefulSets. Progress is shown in Jobs.", "ok"]]);
});

test("a ticked stopped StatefulSet is said to take it when it next starts, not its copies", () => {
  const c = setup();
  c.RESERVE.chosen = new Set(["lab/paperless", "sts:lab/postgres"]);
  const html = c.reservationsHtml(plan([app(), sts({ replicas: 0 })]));
  assert.match(html, /Sets what 1 app and 1 StatefulSet reserve from their use over the last week\. 1 app restarts once\. 1 StatefulSet is stopped and takes its new reservation when it next starts\./);
  assert.doesNotMatch(html, /copies next start/);
  c.RESERVE.chosen = new Set(["sts:lab/postgres", "sts:lab/redis"]);
  assert.match(c.reservationsHtml(plan([sts({ replicas: 0 }), sts({ id: "sts:lab/redis", name: "redis", replicas: 0 })])),
    /2 StatefulSets are stopped and take their new reservation when they next start\./);
});

test("the restart wording is one across the dialog: next start, never next restart", () => {
  const c = setup();
  c.RESERVE.chosen = new Set(["sts:lab/postgres"]);
  const html = c.reservationsHtml(plan([sts({ rolls: false })]));
  assert.doesNotMatch(html, /next restart/);
  assert.match(html, /If an app does not come back within ten minutes, or ten minutes a copy for a StatefulSet, the job stops/);
});

const ZERO = { cpu_now_m: 0, cpu_m: 0, memory_now_mi: 0, memory_mi: 0 };

test("the ticked apps' total is two facts, before and after", () => {
  const c = setup(); c.RESERVE.chosen = new Set(["lab/paperless"]);
  const html = c.reservationsHtml({ ...plan([app({ chosen: true })]),
    totals: { cpu_now_m: 50, cpu_m: 300, memory_now_mi: 128, memory_mi: 1200 } });
  assert.match(html, /CPU reserved<\/dt><dd>0\.3 cores \(now 0\.05 cores\)<\/dd>/);
  assert.match(html, /Memory reserved<\/dt><dd>1\.2 GiB \(now 128 MiB\)<\/dd>/);
  // Right after the lead.
  assert.ok(html.indexOf("CPU reserved") > html.indexOf("Sets what 1 app") && html.indexOf("CPU reserved") < html.indexOf("Apps · 1"));
});

test("nothing ticked shows no total", () => {
  const c = setup(); c.RESERVE.chosen = new Set();
  assert.doesNotMatch(c.reservationsHtml({ ...plan([sts()]), totals: ZERO }), /CPU reserved/);
  // Not even a stale total from the last plan.
  assert.doesNotMatch(c.reservationsHtml({ ...plan([sts()]), totals: { ...ZERO, cpu_m: 100 } }), /CPU reserved/);
});

test("a run over its limit, or totals of nothing, show no total", () => {
  const c = setup(); c.RESERVE.chosen = new Set(["lab/paperless", "lab/web"]);
  const two = [app({ chosen: true }), app({ id: "lab/web", name: "web", chosen: true })];
  assert.doesNotMatch(c.reservationsHtml({ ...plan(two), max: 1, totals: { ...ZERO, cpu_m: 100 } }), /CPU reserved/);
  assert.doesNotMatch(c.reservationsHtml({ ...plan(two), totals: ZERO }), /CPU reserved/);
  assert.equal(c.reserveTotals(undefined), "");
});

test("a container reserving nothing now says none", () => {
  assert.match(setup().reserveTotals({ cpu_now_m: 0, cpu_m: 195, memory_now_mi: 0, memory_mi: 1360 }), /0\.2 cores \(now none\)/);
});

test("a total's CPU is said in cores, one core in the singular", () => {
  const c = setup(), cpu = m => c.reserveTotals({ cpu_now_m: 0, cpu_m: m, memory_now_mi: 0, memory_mi: 64 }).match(/CPU reserved<\/dt><dd>([^(]+) \(/)[1];
  assert.deepEqual([3, 50, 195, 1000, 1500, 12345].map(cpu), ["0.01 cores", "0.05 cores", "0.2 cores", "1 core", "1.5 cores", "12 cores"]);
  assert.equal(c.reserveCores(0), "0 cores");
});

test("a stopped StatefulSet adds nothing, so the line under the totals leaves it out", () => {
  const c = setup(); c.RESERVE.chosen = new Set(["lab/paperless", "sts:lab/postgres", "sts:lab/redis"]);
  const totals = { cpu_now_m: 0, cpu_m: 200, memory_now_mi: 0, memory_mi: 1024 };
  const html = c.reservationsHtml({ ...plan([app({ chosen: true }), sts({ rolls: false, chosen: true }),
    sts({ id: "sts:lab/redis", name: "redis", replicas: 0, chosen: true })]), totals });
  assert.match(html, /The totals include 1 StatefulSet that takes/);
  c.RESERVE.chosen = new Set(["lab/paperless", "sts:lab/redis"]);
  assert.doesNotMatch(c.reservationsHtml({ ...plan([app({ chosen: true }), sts({ id: "sts:lab/redis", name: "redis", replicas: 0, chosen: true })]), totals }),
    /The totals include/);
});

test("a ticked StatefulSet that takes the reservation later is said under the totals", () => {
  const c = setup(); c.RESERVE.chosen = new Set(["lab/paperless", "sts:lab/postgres"]);
  const html = c.reservationsHtml({ ...plan([app({ chosen: true }), sts({ rolls: false, chosen: true })]),
    totals: { cpu_now_m: 0, cpu_m: 200, memory_now_mi: 0, memory_mi: 1024 } });
  assert.match(html, /<\/dl><p class="sub">The totals include 1 StatefulSet that takes the new reservation when its copies next start\.<\/p>/);
  c.RESERVE.chosen = new Set(["lab/paperless"]);
  assert.doesNotMatch(c.reservationsHtml({ ...plan([app({ chosen: true })]), totals: { cpu_now_m: 0, cpu_m: 200, memory_now_mi: 0, memory_mi: 1024 } }),
    /The totals include/);
});

test("the totals are said to count only the containers the run changes", () => {
  const c = setup(); c.RESERVE.chosen = new Set(["lab/paperless"]);
  const html = c.reservationsHtml({ ...plan([app({ chosen: true })]), totals: { ...ZERO, cpu_m: 100 } });
  assert.match(html, /The totals count the containers the run changes, once per copy\. A stopped app adds nothing\./);
});
