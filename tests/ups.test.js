"use strict";
// The UPS card on the Cluster page and in Settings > Connections (web/js/ups.js).
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");

function load() {
  const actions = [], callouts = [];
  const ctx = { STATE: { data: {} }, esc: v => String(v ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`) };
  ctx.window = ctx;
  vm.createContext(ctx);
  // The real UI.chip draws the state chips; the rest of UI is stubbed below.
  vm.runInContext(fs.readFileSync("web/js/ui.js", "utf8"), ctx);
  Object.assign(ctx, { fmtAgo: s => `${Math.round(s)}s ago`, fmtClock: v => `clock(${v})`,
    tip: text => `<tip>${text}</tip>`,
    serviceRow: (title, pill, detail, bar) => `<row>${title}|${pill}|${detail}|${bar}</row>`,
    actionBar: rows => { const kept = rows.filter(Boolean); actions.push(...kept); return kept.map(r => `[${r.label}]`).join(""); } });
  Object.assign(ctx.UI, { moduleHeader: (t, s, a = "") => `<h>${t}</h><p>${s}</p>${a}`,
    facts: rows => rows.filter(Boolean).map(([k, v]) => `<f>${k}: ${v}</f>`).join(""),
    callout: (tone, title, body) => { callouts.push([tone, title]); return `<c ${tone}>${title}: ${body}</c>`; } });
  vm.runInContext(fs.readFileSync("web/js/ups.js", "utf8"), ctx);
  return { ctx, actions, callouts };
}

const SET = { configured: true, host: "192.0.2.10", port: 3493, ups: "rack" };

test("no card on the Cluster page until a UPS is set up", () => {
  const { ctx } = load();
  assert.equal(ctx.upsClusterCardHtml({ configured: false, status: { state: "off" } }), "");
  assert.equal(ctx.upsClusterCardHtml(undefined), "");
});

test("on battery: a bad notice, the charge, the runtime and when it began", () => {
  const { ctx, callouts } = load();
  const html = ctx.upsClusterCardHtml({ ...SET,
    status: { state: "battery", charge: 71, runtime: 720, load: 20, battery_since: 820, read_at: 995, flags: ["OB"] } }, 1000);
  assert.deepEqual(callouts, [["bad", "The cluster runs on battery"]]);
  assert.match(html, /Charge: 71%/);
  assert.match(html, /Runtime left: About 12 min/);
  assert.match(html, /On battery since: clock\(820\)/);
  assert.match(html, /<span class="ui-chip bad">on battery/);
  assert.match(html, /Homestead does not shut the cluster down by itself/);
});

test("on mains: no notice, an ok chip, and no 'on battery since'", () => {
  const { ctx, callouts } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "mains", charge: 100, runtime: 1800, read_at: 995 } }, 1000);
  assert.deepEqual(callouts, []);
  assert.match(html, /<span class="ui-chip ok">on mains/);
  assert.doesNotMatch(html, /On battery since/);
});

test("silence is never mains: not reachable, with a warning and no mains chip or values", () => {
  const { ctx, callouts } = load();
  const html = ctx.upsClusterCardHtml({ ...SET,
    status: { state: "unreachable", fails: 3, charge: 100, error: "192.0.2.10:3493 did not finish its answer within 5 seconds.", read_at: 900 } }, 1000);
  assert.deepEqual(callouts, [["warn", "The UPS could not be read"]]);
  assert.match(html, /<span class="ui-chip warn">not reachable/);
  assert.doesNotMatch(html, /ui-chip ok/);
  assert.doesNotMatch(html, /Charge:/);
  assert.match(html, /Last read: 100s ago/);
});

test("an old reading is a warning, never mains or battery", () => {
  const { ctx, callouts } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "mains", stale: true, charge: 100, read_at: 900 } }, 1000);
  assert.deepEqual(callouts, [["warn", "The last UPS reading is old"]]);
  assert.match(html, /<span class="ui-chip warn">reading is old/);
  assert.doesNotMatch(html, /ui-chip ok|Charge:/);
  assert.match(html, /Last read: 100s ago/);
  const row = ctx.upsSettingsCardHtml({ ...SET, status: { state: "mains", stale: true, read_at: 900 } }, 1000);
  assert.match(row, /<span class="ui-chip warn">reading is old/);
});

test("a late battery reading still shows the cluster on battery, and says the reading is late", () => {
  const { ctx, callouts } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "battery", stale: true, charge: null, battery_since: 800, read_at: 900 } }, 1000);
  assert.deepEqual(callouts, [["bad", "The cluster runs on battery"]]);
  assert.match(html, /<span class="ui-chip bad">on battery/);
  assert.match(html, /The last reading is 100 seconds old\./);
  // The server sends no figures with a late reading: they are not current.
  assert.match(html, /Charge: <span class="tip unchecked-tip"/);
});

test("a share from a leading copy that stopped says how old it is", () => {
  const { ctx } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "unreachable", fails: 3, error: "x", shared_age: 100 } }, 1000);
  assert.match(html, /Shared by the leading copy 100s ago\./);
  assert.doesNotMatch(ctx.upsClusterCardHtml({ ...SET, status: { state: "mains", read_at: 995 } }, 1000), /Shared by/);
});

test("the cards name the NUT driver, and say plainly that dummy-ups is a test driver", () => {
  const { ctx } = load();
  const real = { ...SET, status: { state: "mains", driver: "usbhid-ups", read_at: 990 } };
  assert.match(ctx.upsClusterCardHtml(real, 1000), /<p>rack on 192\.0\.2\.10 · driver usbhid-ups<\/p>/);
  assert.match(ctx.upsSettingsCardHtml(real, 1000), /\|Last read 10s ago · driver usbhid-ups\|/);
  const dummy = { ...SET, status: { state: "mains", driver: "dummy-ups", read_at: 990 } };
  assert.match(ctx.upsClusterCardHtml(dummy, 1000), /<p>rack on 192\.0\.2\.10 · driver dummy-ups, a test driver, not a real UPS<\/p>/);
  assert.match(ctx.upsSettingsCardHtml(dummy, 1000), /Last read 10s ago · driver dummy-ups, a test driver, not a real UPS\|/);
  // No driver reported: nothing is added.
  assert.match(ctx.upsClusterCardHtml({ ...SET, status: { state: "mains", read_at: 990 } }, 1000), /<p>rack on 192\.0\.2\.10<\/p>/);
  assert.doesNotMatch(ctx.upsClusterCardHtml({ ...SET, status: { state: "mains", driver: "<b>x</b>", read_at: 990 } }, 1000), /<b>x/);
});

test("a reading with no power state is a warning, never mains or battery", () => {
  const { ctx, callouts } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "no-status", fails: 3, read_at: 0 } }, 1000);
  assert.deepEqual(callouts, [["warn", "The UPS reports no power state"]]);
  assert.match(html, /<span class="ui-chip warn">no power state/);
});

test("before the first reading the card waits and shows no values", () => {
  const { ctx, callouts } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "starting", fails: 1 } }, 1000);
  assert.deepEqual(callouts, []);
  assert.match(html, /Waiting for the first reading/);
  assert.match(html, /waiting for a reading/);
});

test("a value the UPS does not report is the dashed mark, not a number", () => {
  const { ctx } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "mains", charge: null, runtime: 900, read_at: 995 } }, 1000);
  assert.match(html, /Charge: <span class="tip unchecked-tip"[^>]*data-tip="The UPS reports no usable value: none, or one out of range"/);
  assert.match(html, /Runtime left: About 15 min/);
});

test("the names a NUT server sends are escaped", () => {
  const { ctx } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, ups: "<b>x</b>", status: { state: "mains", model: "<img src=x>", read_at: 995 } }, 1000);
  assert.doesNotMatch(html, /<img|<b>x/);
});

test("the Settings card offers Connect UPS, then Edit settings and Remove UPS, to admins", () => {
  const { ctx, actions } = load();
  const none = ctx.upsSettingsCardHtml({ configured: false, status: { state: "off" } }, 1000);
  assert.match(none, /No UPS\|<span class="ui-chip neutral">not set up/);
  assert.deepEqual(actions.map(a => [a.label, a.need]), [["Connect UPS", "admin"]]);
  actions.length = 0;
  const set = ctx.upsSettingsCardHtml({ ...SET, status: { state: "mains", read_at: 990 } }, 1000);
  assert.match(set, /rack on 192\.0\.2\.10:3493\|<span class="ui-chip ok">on mains<\/span>\|Last read 10s ago/);
  assert.deepEqual(actions.map(a => [a.label, a.need]), [["Edit settings", "admin"], ["Remove UPS", "admin"]]);
});

test("an IPv6 NUT server is shown with brackets before its port", () => {
  const { ctx } = load();
  const row = ctx.upsSettingsCardHtml({ ...SET, host: "fd00::5", status: { state: "mains", read_at: 990 } }, 1000);
  assert.match(row, /rack on \[fd00::5\]:3493\|/);
});

test("unreadable settings name no empty host", () => {
  const { ctx } = load();
  const report = { configured: true, host: "", port: 3493, ups: "ups", status: { state: "unread", error: "The UPS settings could not be read." } };
  const card = ctx.upsClusterCardHtml(report, 1000), row = ctx.upsSettingsCardHtml(report, 1000);
  assert.doesNotMatch(card, / on <|ups on \s*</);
  assert.match(row, /^[\s\S]*<row>UPS settings\|/);
});

test("the Settings card shows why a read failed", () => {
  const { ctx } = load();
  const html = ctx.upsSettingsCardHtml({ ...SET, status: { state: "unread", error: "The UPS settings could not be read." } }, 1000);
  assert.match(html, /settings unreadable<\/span>\|The UPS settings could not be read\./);
});

test("every state has its words, and an unknown one is not shown as fine", () => {
  const { ctx } = load();
  const words = Object.fromEntries(["off", "starting", "standby", "mains", "battery", "no-status", "unreachable", "unread", "???"]
    .map(state => [state, [...ctx.upsStateWords({ state })]]));
  assert.deepEqual(words, {
    off: ["not set up", "neutral"], starting: ["waiting for a reading", "neutral"], standby: ["waiting for a reading", "neutral"],
    mains: ["on mains", "ok"], battery: ["on battery", "bad"], "no-status": ["no power state", "warn"],
    unreachable: ["not reachable", "warn"], unread: ["settings unreadable", "warn"], "???": ["waiting for a reading", "neutral"] });
});

test("the Cluster page has the slot and paints it; Connections loads the card; the page loads the file", () => {
  const cluster = fs.readFileSync("web/js/views-cluster.js", "utf8");
  assert.match(cluster, /<div id="clusterUps">/);
  assert.match(cluster, /upsClusterPaint\(\);/);
  const settings = fs.readFileSync("web/js/views-settings.js", "utf8");
  assert.match(settings, /\["connections", "Connections", "UniFi, MQTT, UPS, alert webhook, App Store"/);
  assert.match(settings, /id:`upsCard`/);
  assert.match(settings, /upsSettingsPaint\(\)/);
  assert.match(fs.readFileSync("web/index.html", "utf8"), /<script src="\/js\/ups\.js\?v=page" defer><\/script>/);
  assert.match(fs.readFileSync("scripts/audit_dialogs.mjs", "utf8"), /\["ups-configure", "settings", "settingsTab\('connections'\)", "upsConfigure\(\)"\]/);
});
