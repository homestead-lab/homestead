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

// The shutdown rule (homestead_ups_rule.py) on the cards.
const RULE_ON = { on: true, phase: "counting", hold: "", left: 240, seconds: 60, countdown: true, blocker_count: 0 };

test("rule off: the battery notice says Homestead does not shut the cluster down by itself", () => {
  const { ctx, callouts } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "battery", read_at: 995, battery_since: 900,
    rule: { on: false, phase: "idle" } } }, 1000);
  assert.deepEqual(callouts, [["bad", "The cluster runs on battery"]]);
  assert.match(html, /Homestead does not shut the cluster down by itself/);
});

test("counting: a local clock time estimated in the browser, and a cancel for admins", () => {
  const { ctx, callouts } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "battery", read_at: 1000, battery_since: 900, rule: RULE_ON } }, 1005);
  assert.deepEqual(callouts, [["bad", "The cluster runs on battery"]]);
  assert.match(html, /The cluster shutdown starts at about clock\(1240\) unless power returns\./);
  assert.doesNotMatch(html, /does not shut the cluster down by itself/);
});

test("blocked: a count of checks only, never the review's words", () => {
  const { ctx, callouts } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "battery", read_at: 1000,
    rule: { ...RULE_ON, phase: "held", hold: "blocked", blocker_count: 2, blockers: ["node-a secret"] } } }, 1000);
  assert.deepEqual(callouts, [["bad", "The UPS shutdown cannot start"]]);
  assert.match(html, /blocked by 2 checks\. Homestead checks again every 30 seconds and never forces the shutdown\./);
  assert.doesNotMatch(html, /node-a secret/);
});

test("silence during a countdown: the time is still counted, nothing starts without a reading", () => {
  let { ctx, callouts } = load();
  let html = ctx.upsClusterCardHtml({ ...SET, status: { state: "unreachable", fails: 3, read_at: 900, error: "x",
    rule: { ...RULE_ON, phase: "held", hold: "silent", reason: "The UPS cannot be read" } } }, 1000);
  assert.deepEqual(callouts, [["bad", "The UPS cannot be read during the countdown"]]);
  assert.match(html, /The UPS cannot be read\. The time on battery is still counted\. The shutdown starts only on a fresh battery reading\./);
  // OL OB or CAL: the count itself waits.
  ({ ctx, callouts } = load());
  html = ctx.upsClusterCardHtml({ ...SET, status: { state: "battery", read_at: 1000, flags: ["OB", "OL"],
    rule: { ...RULE_ON, phase: "held", hold: "ambiguous", reason: "The UPS reports mains and battery at once (OL OB)" } } }, 1000);
  assert.deepEqual(callouts, [["bad", "The UPS shutdown countdown is on hold"]]);
  assert.match(html, /Nothing starts without a fresh battery reading\./);
});

test("a countdown whose UPS reads keep failing says so", () => {
  const { ctx } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "battery", read_at: 1000,
    rule: { ...RULE_ON, phase: "counting", left: 120, reads_failing: true } } }, 1000);
  assert.match(html, /starts at about clock\(1120\) unless power returns\. UPS reads keep failing\./);
});

test("started, cancelled and a UPS with no runtime are said plainly", () => {
  let { ctx, callouts } = load();
  ctx.upsClusterCardHtml({ ...SET, status: { state: "battery", read_at: 1000, rule: { ...RULE_ON, phase: "started" } } }, 1000);
  assert.deepEqual(callouts, [["bad", "The cluster is shutting down"]]);
  ({ ctx, callouts } = load());
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "battery", read_at: 1000,
    rule: { ...RULE_ON, phase: "held", hold: "cancelled", countdown: false, no_runtime: true } } }, 1000);
  assert.match(html, /cancelled for this power cut/);
  assert.match(html, /It counts again after three fresh mains readings in a row\./);
  assert.doesNotMatch(html, /without a reading/, "a cancel holds through any silence (D3)");
  assert.match(html, /The UPS reports no runtime/);
});

test("the rule row: nothing without a UPS, Turn on when off, Edit rule and Turn off when on", () => {
  const { ctx, actions } = load();
  assert.equal(ctx.upsRuleRowHtml({ configured: false }, { on: true }), "");
  ctx.upsRuleRowHtml(SET, { on: false, after_minutes: 5, runtime_below_minutes: 15 });
  assert.deepEqual(actions.map(a => a.label), ["Turn on", "Practise UPS shutdown"]);
  actions.length = 0;
  const html = ctx.upsRuleRowHtml(SET, { on: true, after_minutes: 5, runtime_below_minutes: 0 });
  assert.deepEqual(actions.map(a => a.label), ["Edit rule", "Turn off", "Practise UPS shutdown"]);
  assert.match(html, /After 5 minutes on battery\./);
  assert.doesNotMatch(html, /low battery|FSD/);
  assert.match(ctx.upsRuleRowHtml(SET, { on: true, after_minutes: 5, runtime_below_minutes: 15 }),
    /After 5 minutes on battery, or below 15 minutes of runtime\./);
  actions.length = 0;
  assert.match(ctx.upsRuleRowHtml(SET, { unreadable: true }), /could not be read/);
});

test("a mark with no shutdown behind it: said plainly, with Shut down cluster for admins", () => {
  const { ctx, callouts } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "battery", read_at: 1000,
    rule: { ...RULE_ON, phase: "held", hold: "unstarted", countdown: false } } }, 1000);
  assert.deepEqual(callouts, [["bad", "The UPS rule could not shut the cluster down"]]);
  assert.match(html, /The UPS rule could not shut the cluster down in this power cut\. Shut it down by hand\./);
});

test("a plan that changed before the start is not a blocker", () => {
  const { ctx, callouts } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "battery", read_at: 1000,
    rule: { ...RULE_ON, phase: "held", hold: "changed", blocker_count: 0 } } }, 1000);
  assert.deepEqual(callouts, [["bad", "The cluster runs on battery"]]);
  assert.match(html, /The plan changed\. Homestead reviews it again in 30 seconds\./);
  assert.doesNotMatch(html, /blocked by/);
});

test("a disk change the shutdown waits for is said with the two minutes, and can be cancelled", () => {
  const { ctx, callouts } = load();
  const html = ctx.upsClusterCardHtml({ ...SET, status: { state: "battery", read_at: 1000,
    rule: { ...RULE_ON, phase: "held", hold: "disk", blocker_count: 0 } } }, 1000);
  assert.deepEqual(callouts, [["bad", "The cluster runs on battery"]]);
  assert.match(html, /A disk is being changed\. The cluster shutdown starts when that ends, and after 2 minutes at the latest\./);
  assert.doesNotMatch(html, /blocked by/);
});

test("the rule row when its settings could not be read now, and Practise for admins either way", () => {
  const { ctx, actions } = load();
  const html = ctx.upsRuleRowHtml(SET, { failed: true });
  assert.match(html, /could not be read now/);
  assert.doesNotMatch(html, /Saving the rule repairs them/);
  actions.length = 0;
  ctx.upsRuleRowHtml(SET, { on: false, after_minutes: 5, runtime_below_minutes: 0 });
  assert.deepEqual(actions.map(a => [a.label, a.need]), [["Turn on", "admin"], ["Practise UPS shutdown", "admin"]]);
  actions.length = 0;
  ctx.upsRuleRowHtml(SET, { on: true, after_minutes: 5, runtime_below_minutes: 0 });
  assert.deepEqual(actions.map(a => a.label), ["Edit rule", "Turn off", "Practise UPS shutdown"]);
});

function dialog(status, rule = { on: false, after_minutes: 5, runtime_below_minutes: 0 }, plan = { ready: true, blockers: [], nodes: [{}, {}], pods: 4, volumes: 2 }) {
  const t = load(), shown = [];
  Object.assign(t.ctx, { modal: (title, html) => shown.push([title, html]), toast: () => {},
    api: async () => plan });
  t.ctx.STATE.data.ups = { ...SET, status };
  t.ctx.STATE.data.upsRule = rule;
  return t.ctx.upsRuleOpen().then(() => shown[0]);
}

test("turning it on shows the runtime the UPS reports now, the driver, and how long a shutdown takes", async () => {
  const [title, html] = await dialog({ state: "mains", runtime: 720, read_at: 1, driver: "usbhid-ups" });
  assert.equal(title, "Turn on UPS shutdown");
  assert.match(html, /Runtime now: About 12 min/);
  assert.match(html, /UPS driver: usbhid-ups/);
  assert.match(html, /id="ups_runtime"[^>]*value="0"/, "the runtime limit is off by default");
  assert.match(html, /A shutdown can take up to 30 minutes/);
  assert.match(html, /Low battery \(LB\) and a forced shutdown \(FSD\) never start it/);
  assert.doesNotMatch(html, /last resort|at once/);
  assert.doesNotMatch(html, /the countdown starts at the turn-on/, "on mains there is no countdown to start");
});

test("turning it on while the UPS is on battery says the countdown starts then", async () => {
  const [, html] = await dialog({ state: "battery", runtime: 720, read_at: 1 });
  assert.match(html, /The UPS is on battery now, so the countdown starts at the turn-on, unless this power cut's shutdown was cancelled or started\./, "D4, marks survive the rule being off");
});

test("editing the rule does not say the countdown starts now", async () => {
  const [title, html] = await dialog({ state: "mains", runtime: 720, read_at: 1 }, { on: true, after_minutes: 5, runtime_below_minutes: 0 });
  assert.equal(title, "Edit UPS shutdown");
  const [, onBattery] = await dialog({ state: "battery", runtime: 720, read_at: 1 }, { on: true, after_minutes: 5, runtime_below_minutes: 0 });
  assert.doesNotMatch(html + onBattery, /the countdown starts at the turn-on/);
});

test("a UPS that reports no runtime: the dialog says the runtime limit cannot work and offers none", async () => {
  const [, html] = await dialog({ state: "mains", runtime: null, read_at: 1, driver: "usbhid-ups" });
  assert.doesNotMatch(html, /id="ups_runtime"/);
  assert.match(html, /The UPS reports no runtime, so a runtime limit cannot work\./);
});

test("NUT's test driver is warned about plainly before the rule is turned on", async () => {
  const [, html] = await dialog({ state: "mains", runtime: 720, read_at: 1, driver: "dummy-ups" });
  assert.match(html, /UPS driver: dummy-ups, a test driver, not a real UPS/);
});

// Practise UPS shutdown (homestead_ups_practice.py).
function practise(rule, answer) {
  const t = load(), shown = [], posted = [];
  Object.assign(t.ctx, { modal: (title, html) => shown.push([title, html]), toast: () => {}, $: () => ({ value: "time" }),
    api: async (path, init) => { posted.push([path, JSON.parse(init.body)]); return answer; } });
  t.ctx.STATE.data.ups = { ...SET, status: { state: "mains" } };
  t.ctx.STATE.data.upsRule = rule;
  return { ...t, shown, posted };
}

test("the practice dialog offers the triggers that are set, and says nothing powers off", () => {
  let t = practise({ on: false, after_minutes: 5, runtime_below_minutes: 0 });
  t.ctx.upsPractiseOpen();
  let [title, html] = t.shown[0];
  assert.equal(title, "Practise UPS shutdown");
  assert.match(html, /Nothing powers off/);
  assert.match(html, /<option value="time">On battery for 5 minutes<\/option>/);
  assert.doesNotMatch(html, /value="runtime"/);
  assert.doesNotMatch(html, /value="low-battery"|value="fsd"/, "low battery and FSD never start the shutdown");
  assert.match(html, /Practice: /, "it says phones get the alert, marked as practice");
  assert.match(html, /Admins get the alert/, "admins only (D1)");
  assert.match(html, /Quiet hours hold its push\./, "not critical (D1)");
  t = practise({ on: true, after_minutes: 5, runtime_below_minutes: 15 });
  t.ctx.upsPractiseOpen();
  assert.match(t.shown[0][1], /<option value="runtime">Runtime below 15 minutes<\/option>/);
});

test("a press that reaches a copy that does not lead is said in the dialog, to press again", async () => {
  const t = load(), shown = [], toasts = [], note = { innerHTML: "" };
  let answer = Object.assign(new Error("This copy of Homestead does not lead the cluster, so it cannot run a practice. Try again in a moment."),
    { status: 503, body: { retry: true } });
  Object.assign(t.ctx, { modal: (title, html) => shown.push([title, html]), toast: (...a) => toasts.push(a),
    $: sel => sel === "#ups_practise_note" ? note : { value: "time" },
    api: async () => { if (answer instanceof Error) throw answer; return answer; } });
  t.ctx.STATE.data.ups = { ...SET, status: { state: "mains" } };
  t.ctx.STATE.data.upsRule = { on: false, after_minutes: 5, runtime_below_minutes: 0 };
  t.ctx.upsPractiseOpen();
  assert.match(shown[0][1], /<div id="ups_practise_note"><\/div>/);
  await t.ctx.upsPractiseRun();
  assert.equal(shown.length, 1, "the dialog stays, with its button, for the next press");
  assert.deepEqual(toasts, []);
  assert.deepEqual(t.callouts.at(-1), ["warn", "The practice run did not start"]);
  assert.match(note.innerHTML, /does not lead the cluster, so it cannot run a practice\. Try again in a moment\./);
  // The next press reaches the leading copy.
  answer = { ok: true, outcome: "start", words: "The shutdown would start now.", reason: "On battery for 5 minutes", after: 300,
    plan: { hosts: 1, apps: 1, volumes: 1, vms: 0 }, blockers: [], reading: { state: "mains", flags: ["OL"] } };
  await t.ctx.upsPractiseRun();
  assert.match(shown.at(-1)[1], /The practice run is over/);
  // Any other refusal is a toast, as before.
  answer = Object.assign(new Error("Set up the UPS before a practice run."), { status: 400, body: {} });
  await t.ctx.upsPractiseRun();
  assert.deepEqual(toasts, [["Set up the UPS before a practice run.", "bad"]]);
});

test("a practice run that would start shows the plan and what the rule sees now", async () => {
  const t = practise({ on: false, after_minutes: 5, runtime_below_minutes: 0 },
    { ok: true, outcome: "start", words: "The shutdown would start now.", reason: "On battery for 5 minutes", after: 300,
      plan: { hosts: 3, apps: 12, volumes: 4, vms: 1 }, blockers: [],
      reading: { state: "mains", runtime: 720, charge: 100, flags: ["OL"], driver: "dummy-ups" } });
  await t.ctx.upsPractiseRun();
  assert.deepEqual(t.posted, [["/api/ups/practice", { trigger: "time" }]]);
  const [, html] = t.shown.at(-1);
  assert.deepEqual(t.callouts.at(-1), ["ok", "The shutdown would start now"]);
  assert.match(html, /On battery for 5 minutes, 5 minutes into the made-up power cut/);
  assert.match(html, /Hosts: 3/);
  assert.match(html, /Runtime now: About 12 min/);
  assert.match(html, /UPS driver: dummy-ups, a test driver, not a real UPS/);
  assert.match(html, /Nothing was shut down/);
});

test("a practice run that would be blocked lists the checks, for the admin who ran it", async () => {
  const t = practise({ on: false, after_minutes: 5, runtime_below_minutes: 0 },
    { ok: true, outcome: "blocked", words: "The shutdown would be blocked by 2 checks.", reason: "", after: 0,
      plan: null, blockers: ["Finish or recover job: Move app", "Host node-a is not ready"],
      reading: { error: "The UPS could not be read. The connection failed (OSError)." } });
  await t.ctx.upsPractiseRun();
  const [, html] = t.shown.at(-1);
  assert.deepEqual(t.callouts.at(-1), ["bad", "The shutdown would be blocked by 2 checks"]);
  assert.match(html, /<li>Finish or recover job: Move app<\/li>/);
  assert.match(html, /The UPS could not be read\. The connection failed \(OSError\)\./);
});

// The second review: what a person consents to, always visible.
const BLOCKED = { ready: false, blockers: ["Finish or recover job: Move app"], nodes: [{}], pods: 1, volumes: 1 };
for (const [name, plan] of [["ready", undefined], ["blocked", BLOCKED]]) {
  test(`turning it on (${name}): the outage, a shutdown cut short, and the UPS's status words, always shown`, async () => {
    const [, html] = await dialog({ state: "mains", runtime: 720, read_at: 1, driver: "usbhid-ups", flags: ["CHRG", "OL"] },
      undefined, plan);
    assert.match(html, /the whole cluster goes offline/i);
    assert.match(html, /hosts stay off until/);
    assert.match(html, /An empty battery during a shutdown leaves the hosts cordoned/);
    assert.match(html, /Status words: CHRG OL/);
    assert.doesNotMatch(html, /<details/, "nothing a person consents to is folded away");
  });
}

test("the Settings row says, always, what the rule cannot do", () => {
  const { ctx } = load();
  for (const rule of [{ on: false, after_minutes: 5, runtime_below_minutes: 0 }, { on: true, after_minutes: 5, runtime_below_minutes: 0 }]) {
    const html = ctx.upsRuleRowHtml(SET, rule);
    assert.match(html, /Power coming back does not stop a started shutdown\./);
    assert.match(html, /only while Homestead runs and reaches the cluster and the NUT server/);
    assert.match(html, /A UPS self-test counts as on battery\./);
  }
});

test("editing with no runtime reported now keeps the saved runtime limit and says why", async () => {
  const t = load(), shown = [], posted = [];
  Object.assign(t.ctx, { modal: (title, html) => shown.push(html), toast: () => {}, closeModal: () => {}, setTimeout: () => {},
    $: sel => sel === "#ups_after" ? { value: "6" } : null,
    api: async (path, init) => { if (init) posted.push(JSON.parse(init.body)); return { ready: true, blockers: [], nodes: [] }; } });
  t.ctx.STATE.data.ups = { ...SET, status: { state: "battery", runtime: null } };
  t.ctx.STATE.data.upsRule = { on: true, after_minutes: 5, runtime_below_minutes: 15 };
  await t.ctx.upsRuleOpen();
  assert.match(shown[0], /Below minutes of runtime: 15/);
  assert.match(shown[0], /The UPS reports no runtime now, so the limit stays as saved\./);
  await t.ctx.upsRuleSave();
  assert.deepEqual(posted.at(-1), { on: true, after_minutes: 6, ack: false });
});

test("the card: a shutdown cancelled by an admin, a record that cannot be read, a held runtime limit, LB on mains", () => {
  let { ctx, callouts } = load();
  let html = ctx.upsClusterCardHtml({ ...SET, status: { state: "battery", read_at: 1000,
    rule: { ...RULE_ON, phase: "held", hold: "cancelled", countdown: false, reason: "An admin cancelled the cluster shutdown of this power cut" } } }, 1000);
  assert.match(html, /An admin cancelled the cluster shutdown of this power cut\./);
  ({ ctx, callouts } = load());
  html = ctx.upsClusterCardHtml({ ...SET, status: { state: "battery", read_at: 1000,
    rule: { ...RULE_ON, phase: "held", hold: "journal", countdown: false } } }, 1000);
  assert.deepEqual(callouts, [["bad", "The UPS shutdown's state cannot be read"]]);
  ({ ctx } = load());
  html = ctx.upsClusterCardHtml({ ...SET, status: { state: "mains", read_at: 1000, flags: ["LB", "OL"],
    rule: { on: true, phase: "idle", runtime_held: true, lb_on_mains: true } } }, 1000);
  assert.match(html, /On mains, the UPS reported less runtime than the runtime limit\. This happens while the battery recharges after a power cut/);
  assert.match(html, /The runtime trigger is off until the UPS reports clearly more than the limit on mains\./);
  assert.match(html, /The UPS reports low battery while on mains\. The battery may need replacing\./);
  assert.doesNotMatch(html, /any power cut/);
  assert.match(html, /Status words: LB OL/);
});

test("Cancel UPS shutdown says when the power cut ends, and its other button keeps the countdown", async () => {
  const t = load(); let asked, options;
  Object.assign(t.ctx, { ask: async (text, opts) => { asked = text; options = opts; return false; } });
  await t.ctx.upsCancel();
  assert.match(asked, /The power cut ends after three fresh mains readings in a row\./);
  assert.doesNotMatch(asked, /without a reading/, "a cancel holds through any silence (D3)");
  assert.equal(options.ok, "Cancel UPS shutdown");
  assert.equal(options.cancel, "Keep countdown", "not a second Cancel next to Cancel UPS shutdown (N4)");
});

test("the practice result says low battery on mains when it saw it", async () => {
  const t = practise({ on: false, after_minutes: 5, runtime_below_minutes: 0 },
    { ok: true, outcome: "start", words: "The shutdown would start now.", reason: "On battery for 5 minutes", after: 300,
      plan: { hosts: 1, apps: 1, volumes: 1, vms: 0 }, blockers: [], lb_on_mains: true,
      lb_words: "The UPS reports low battery while on mains. The battery may need replacing.",
      reading: { state: "mains", runtime: 720, charge: 100, flags: ["LB", "OL"], driver: "usbhid-ups" } });
  await t.ctx.upsPractiseRun();
  assert.match(t.shown.at(-1)[1], /The UPS reports low battery while on mains/);
});

test("a time limit the battery may not reach is warned about in the dialog, against a fresh mains reading only", async () => {
  const warned = /The battery may run out before the time limit\. The UPS reports about 10 minutes of runtime on mains, and the limit is 30 minutes on battery\./;
  const rule = { on: true, after_minutes: 30, runtime_below_minutes: 0 };
  let [, html] = await dialog({ state: "mains", runtime: 600, read_at: 1 }, rule);
  assert.match(html, warned);
  [, html] = await dialog({ state: "mains", runtime: 600, read_at: 1 }, { ...rule, after_minutes: 9 });
  assert.doesNotMatch(html, /may run out/);
  for (const status of [{ state: "battery", runtime: 600, read_at: 1 }, { state: "mains", runtime: 600, read_at: 1, stale: true },
    { state: "mains", runtime: null, read_at: 1 }]) {
    [, html] = await dialog(status, rule);
    assert.doesNotMatch(html, /may run out/, JSON.stringify(status));
  }
});

test("the dialog's warning follows the minutes typed", () => {
  const t = load(), box = { innerHTML: "" };
  Object.assign(t.ctx, { $: sel => sel === "#ups_after_note" ? box : sel === "#ups_after" ? { value: "12" } : null });
  t.ctx.STATE.data.ups = { ...SET, status: { state: "mains", runtime: 720, read_at: 1 } };
  t.ctx.upsAfterNoteRefresh();
  assert.match(box.innerHTML, /about 12 minutes of runtime on mains, and the limit is 12 minutes on battery\./);
  t.ctx.$ = sel => sel === "#ups_after_note" ? box : sel === "#ups_after" ? { value: "11" } : null;
  t.ctx.upsAfterNoteRefresh();
  assert.equal(box.innerHTML, "");
});

test("a save the server warns about is saved and the warning is shown", async () => {
  const t = load(), toasts = [];
  let closed = 0;
  Object.assign(t.ctx, { toast: (...a) => toasts.push(a), closeModal: () => { closed += 1; }, setTimeout: () => {},
    $: sel => sel === "#ups_after" ? { value: "30" } : null,
    api: async () => ({ ok: true, warning: "The battery may run out before the time limit. The UPS reports about 10 minutes of runtime on mains, and the limit is 30 minutes on battery." }) });
  t.ctx.STATE.data.upsRule = { on: true, after_minutes: 5, runtime_below_minutes: 0 };
  await t.ctx.upsRuleSave();
  assert.equal(closed, 1);
  assert.deepEqual(toasts, [["UPS rule saved. The battery may run out before the time limit. The UPS reports about 10 minutes of runtime on mains, and the limit is 30 minutes on battery.", "warn"]]);
});

test("editing the rule while the UPS is on battery says a changed limit restarts the count", async () => {
  const on = { on: true, after_minutes: 5, runtime_below_minutes: 0 };
  let [, html] = await dialog({ state: "battery", runtime: 720, read_at: 1 }, on);
  assert.match(html, /The UPS is on battery now\. Saving a changed limit restarts this power cut's count from zero\./);
  [, html] = await dialog({ state: "mains", runtime: 720, read_at: 1 }, on);
  assert.doesNotMatch(html, /restarts this power cut's count/);
  [, html] = await dialog({ state: "battery", runtime: 720, read_at: 1 });
  assert.doesNotMatch(html, /restarts this power cut's count/, "a turn-on says its own line");
});

test("a one-minute limit is warned about in the singular", () => {
  const { ctx } = load();
  assert.match(ctx.upsTimeLimitWarning({ state: "mains", runtime: 50 }, 1), /about 1 minute of runtime on mains, and the limit is 1 minute on battery\.$/);
});
