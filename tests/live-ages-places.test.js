"use strict";

/* The other places an age is written on a page that may get no answer: the
   host's temperature line, the probe's warning, the Dashboard's notice that the
   charts are old. Their own words stay escaped; the age counts on. And an age
   counts from when the data was read, not from a repaint of data already held. */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");
const core = require("./helpers/core-source")();

function context() {
  const c = { document: { addEventListener() {}, querySelector() { return null; } }, FLEET: { view: {} }, icon: () => "",
    clusterAttr: () => "", clusterTag: () => "", fleetAll: () => false, Diagram: null, HOVER_CARDS: {},
    meter: () => "", sev: () => "", hardwareTags: () => "", remoteRow: () => "", sizePair: (used, cap) => `${used}/${cap} GB`, ratePair: (rx, tx) => [`↓${rx}`, `↑${tx}`] };
  c.window = c; vm.createContext(c);
  vm.runInContext(between(core, null, "/* Put text on the clipboard."), c);
  require("./helpers/core-text")(c);
  c.fmtAgo = sec => `${Math.floor(sec / 60)}m ago`;
  for (const file of ["metrics-utils.js", "ui.js", "views-overview.js"]) vm.runInContext(fs.readFileSync(`web/js/${file}`, "utf8"), c);
  return c;
}
const host = { name: "host-2", status: "Ready", schedulable: true, roles: ["worker"], cpu_pct: 12, cpu_cap: 4, mem_pct: 40,
  mem_used_gb: 6, mem_cap_gb: 16, fs_pct: 30, fs_used_gb: 30, fs_cap_gb: 100, rx_mbps: 1, tx_mbps: 1, pods: 9, disks: [], workloads: [] };

test("the temperature line's probe age counts on, and the sensor's name stays escaped", () => {
  const c = context(), readAt = Date.now() - 100_000;
  const extra = c.nodeTemp({ ...host, temps: { cpu_c: 30, max_c: 40, max_source: "<img src=x onerror=1>", disks: [] },
    probe: { state: "stale", age_s: 30, readAt } }).extra;
  assert.match(extra, /data-live-age="probe"/);
  assert.ok(extra.includes(`data-read-at="${readAt}"`));
  assert.match(extra, /last reading 2 min ago/);               // 30 s when read, 100 s held since
  assert.match(extra, /max 40°C, &lt;img src=x onerror=1&gt;/);
  assert.doesNotMatch(extra, /<img/);
});

test("every page that writes the temperature line takes it as markup, not as text to escape", () => {
  const source = fs.readFileSync("web/js/views-overview.js", "utf8");
  assert.doesNotMatch(source, /esc\(\s*(?:t|nodeTemp\(n\)|temp)\.extra\s*\)/);
  assert.doesNotMatch(source, /esc\(temp\.text \+ \(temp\.extra/);
  const c = context(), html = c.dashboardNodes([{ ...host, temps: { cpu_c: 30, max_c: 40, max_source: "<b>x</b>", disks: [] },
    probe: { state: "stale", age_s: 30 } }]);
  assert.match(html, /data-live-age="probe"/);
  assert.match(html, /max 40°C, &lt;b&gt;x&lt;\/b&gt;/);
  assert.doesNotMatch(html, /<b>x<\/b>/);
});

test("the probe's warning has no age to freeze, and a host name holding markup stays escaped", () => {
  const c = context(), n = { ...host, name: "<i>h</i>", temps: { cpu_c: 30, max_c: 30, disks: [] },
    probe: { state: "unreachable", misses: 4, last_ok: true, age_s: 500 } };
  assert.equal(c.nodeHealth(n).issues[0], "The probe on <i>h</i> has not responded the last 4 times.");
  const html = c.nodeAttention(n);
  assert.match(html, /&lt;i&gt;h&lt;\/i&gt;/);
  assert.doesNotMatch(html, /<i>h<\/i>/);
  assert.doesNotMatch(html, /last reading is/);
});

test("the notice that the charts are old counts on, in the lead and in the list, and escapes its other words", () => {
  const c = context(), held = { age_s: 400, readAt: Date.now() - 60_000 };
  const titleHtml = `Charts last sampled ${c.liveAge("sampled", held)}`;
  const lead = c.dashboardAlert([{ title: "Charts last sampled 6m ago", titleHtml, text: "Check <b>Live charts</b>." }]);
  assert.match(lead, /data-live-age="sampled"/);
  assert.match(lead, /Charts last sampled <span data-live-age="sampled"[^>]*>7m ago<\/span>/);
  const listed = c.dashboardAlert([{ health: true, tone: "warn", title: "Cluster is degraded", text: "<u>one</u>" },
    { title: "Charts last sampled 6m ago", titleHtml, text: "Check <b>Live charts</b>." }]);
  assert.match(listed, /ui-issue-short">Charts last sampled <span data-live-age="sampled"/);
  assert.match(listed, /Check &lt;b&gt;Live charts&lt;\/b&gt;\./);
  assert.doesNotMatch(listed, /<b>Live charts/);
  assert.match(listed, /&lt;u&gt;one&lt;\/u&gt;/);
});

test("the Dashboard builds that notice from the history's own read time", () => {
  const source = fs.readFileSync("web/js/views-overview.js", "utf8");
  assert.match(between(source, "async function viewDash", "historyPaint();"), /liveAge\("sampled", \{ age_s: sampleAgeAtRead, readAt: H\.readAt \}\)/);
});

test("an age counts from when the data was read, not from a repaint of data held since", () => {
  const c = context(), o = { age_s: 4, readAt: Date.now() - 125_000 };
  assert.match(c.dashboardAge(o), /updated 2m ago/);
  assert.match(c.dashboardAge({ age_s: 4 }), /updated just now/);   // a copy that lost its read time starts now
});

test("api() stamps when an answer was read on it and on each part that has an age, out of sight", () => {
  const ctx = { window: {} }; ctx.window = ctx; vm.createContext(ctx);
  vm.runInContext(fs.readFileSync("web/js/core-api.js", "utf8"), ctx);
  const stampReadTimes = ctx.stampReadTimes;
  assert.equal(typeof stampReadTimes, "function");
  const body = { age_s: 3, nodes: [{ name: "a", probe: { age_s: 40 } }, { name: "b", probe: { state: "waiting" } }], big: [1, 2, 3] };
  const before = JSON.stringify(body);
  stampReadTimes(body, 12345);
  assert.equal(body.readAt, 12345);
  assert.equal(body.nodes[0].probe.readAt, 12345);
  assert.equal(body.nodes[1].probe.readAt, undefined);          // no age, nothing to count
  assert.equal(JSON.stringify(body), before);                    // not enumerable: not in a copy or a save
  assert.deepEqual(Object.keys(body.nodes[0].probe), ["age_s"]);
  assert.equal({ ...body }.readAt, undefined);
});
