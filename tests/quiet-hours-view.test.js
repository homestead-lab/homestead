// The quiet hours setting in Settings > Personal: one card, one dialog.
"use strict";
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

const core = require("./helpers/core-source")();
const NOW = 1_790_000_000;
const PATH = "/api/alerts/quiet-hours";
// What the server gives for a person who never set quiet hours.
const NEVER = { on: false, start: null, end: null, days: [], tz: null, quiet_now: false, until: null, next: null,
  held: 0, sent_at: null, result: "" };

function setup(answer, { fail = "", fields = {}, checked = [], answerPost = null, postFails = "" } = {}) {
  const out = { calls: [], posts: [], toasts: [], closed: 0 };
  const els = {};
  const el = id => els[id] ??= { innerHTML: "", value: fields[id] ?? "", hidden: false, disabled: false, textContent: "", attrs: {},
    setAttribute(name, value) { this.attrs[name] = String(value); }, removeAttribute(name) { delete this.attrs[name]; } };
  const ctx = { console, Date, Map, Set, Promise, JSON, Math, URLSearchParams, Number, String, Array, Object, Intl,
    document: { addEventListener() {}, hidden: false }, STATE: { data: {}, view: "settings" }, ME: "alice",
    esc: x => String(x ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;"),
    toast: (text, tone) => out.toasts.push([text, tone]), icon: () => "",
    $: sel => el(sel.replace(/^#/, "")),
    $$: sel => sel === "input[name=qh_day]:checked" ? checked.map(v => ({ value: String(v), checked: true })) : [],
    closeModal: () => { out.closed++; },
    modal: (title, html) => { out.modal = { title, html }; },
    api: async (path, opts) => {
      if (opts?.method === "POST") {
        const body = JSON.parse(opts.body);
        out.posts.push([path, body]);
        if (postFails) throw new Error(postFails);
        return answerPost || { ...NEVER, ...body, releasing: 0 };
      }
      out.calls.push(path);
      if (fail) throw new Error(fail);
      return answer;
    } };
  ctx.window = ctx;
  vm.createContext(ctx);
  require("./helpers/load-ui")(ctx);
  ctx.jsArg = s => JSON.stringify(String(s ?? "")); ctx.jsq = s => ctx.esc(ctx.jsArg(s));
  vm.runInContext(between(core, "const fmtUp", "const upChipHtml"), ctx);
  vm.runInContext(between(core, "const plural", "/* A Kubernetes state"), ctx);
  vm.runInContext(fs.readFileSync("web/js/quiet-hours.js", "utf8"), ctx);
  return { ctx, out, els, Q: vm.runInContext("QuietHours", ctx) };
}

test("the card is a Settings card in Personal with the standard head", () => {
  const { Q } = setup(NEVER);
  const html = Q.card();
  assert.match(html, /data-tab="device"/);
  assert.match(html, /settings-card-head/);
  assert.match(html, /Quiet hours/);
  assert.match(html, />Change quiet hours</);
  assert.match(html, /quietEdit\(\)/);
});

test("off and on read as one line, with the held count and the agent caveat", async () => {
  let { Q, els } = setup(NEVER);
  await Q.paint();
  assert.match(els.quietRows.innerHTML, />Off</);
  assert.match(els.quietRows.innerHTML, /Every alert pushes as it happens\./);
  ({ Q, els } = setup({ ...NEVER, on: true, start: "23:00", end: "07:00", days: [0, 1, 2, 3, 4, 5, 6], tz: "Europe/London",
    quiet_now: true, until: NOW + 3600, held: 3 }));
  await Q.paint();
  assert.match(els.quietRows.innerHTML, /23:00 to 07:00, every day \(Europe\/London\)/);
  assert.match(els.quietRows.innerHTML, /Quiet now\. 3 alerts held until [^·]+ · AI agent requests that arrive during quiet hours can expire unseen\./);
});

test("by day the card says when quiet hours next start, and how the last push of held alerts went", async () => {
  const { Q, els } = setup({ ...NEVER, on: true, start: "23:00", end: "07:00", days: [4], tz: "UTC",
    next: NOW + 3600, sent_at: NOW - 3600, result: "sent to 2 devices" });
  await Q.paint();
  assert.match(els.quietRows.innerHTML, /Starts again [^·.]+ · Last push of held alerts [^·]+, sent to 2 devices · AI agent/);
  assert.doesNotMatch(els.quietRows.innerHTML, /Next from/);
  assert.doesNotMatch(els.quietRows.innerHTML, /Quiet now/);
});

test("a setting that has never pushed held alerts says when it starts, not when it starts again", async () => {
  const { Q, els } = setup({ ...NEVER, on: true, start: "23:00", end: "07:00", days: [4], tz: "UTC", next: NOW + 3600 });
  await Q.paint();
  assert.match(els.quietRows.innerHTML, /Starts [^·.]+ · AI agent/);
  assert.doesNotMatch(els.quietRows.innerHTML, /Starts again/);
});

test("a zone the server no longer knows asks for another, as the summary card does", async () => {
  const { Q, els } = setup({ ...NEVER, on: true, start: "23:00", end: "07:00", days: [0], tz: "Mars/Olympus" });
  await Q.paint();
  assert.match(els.quietRows.innerHTML, /Homestead does not recognise this time zone\. Choose another\./);
  assert.doesNotMatch(els.quietRows.innerHTML, /Starts again/);
});

test("days read as every day, weekdays, weekends or their names", () => {
  const { Q } = setup(NEVER);
  const base = { on: true, start: "22:30", end: "06:30", tz: "UTC" };
  assert.equal(Q.words({ ...base, days: [0, 1, 2, 3, 4, 5, 6] }), "22:30 to 06:30, every day (UTC)");
  assert.match(Q.words({ ...base, days: [0, 1, 2, 3, 4] }), /, weekdays \(/);
  assert.match(Q.words({ ...base, days: [5, 6] }), /, weekends \(/);
  assert.match(Q.words({ ...base, days: [2, 0] }), /, Mon, Wed \(/);
  assert.equal(Q.words({ ...base, on: false }), "Off");
});

test("a setting that could not be read is said, never shown as Off", async () => {
  const { Q, els } = setup(null, { fail: "Homestead could not read quiet-hours.json" });
  await Q.paint();
  assert.match(els.quietRows.innerHTML, /The quiet hours setting could not be read/);
  assert.match(els.quietRows.innerHTML, /Homestead could not read quiet-hours\.json/);
  assert.match(els.quietRows.innerHTML, /QuietHours\.paint\(\)/);
  assert.doesNotMatch(els.quietRows.innerHTML, />Off</);
  assert.equal(els.quietChange.disabled, true);
});

test("Change opens the dialog with the saved choice, and Save sends the times, days and zone", async () => {
  const { Q, ctx, out } = setup({ ...NEVER, on: true, start: "23:00", end: "07:00", days: [4], tz: "Europe/London" },
    { fields: { qh_on: "on", qh_start: "22:30", qh_end: "06:45", qh_tz: " Europe/Paris " }, checked: [5, 4] });
  await Q.paint();
  ctx.quietEdit();
  assert.equal(out.modal.title, "Quiet hours");
  assert.match(out.modal.html, /<option value="on" selected>On</);
  assert.match(out.modal.html, /<input[^>]*id="qh_start"[^>]*value="23:00"/);
  assert.match(out.modal.html, /<input[^>]*id="qh_end"[^>]*value="07:00"/);
  assert.match(out.modal.html, /name="qh_day" value="4" checked/);
  assert.doesNotMatch(out.modal.html, /name="qh_day" value="0" checked/);
  assert.match(out.modal.html, /<input id="qh_tz"[^>]*list="qh_tz_list"[^>]*value="Europe\/London"/);
  assert.match(out.modal.html, /<datalist id="qh_tz_list">/);
  assert.match(out.modal.html, />Save quiet hours</);
  // The agent caveat is said once in the dialog, as small print.
  assert.equal(out.modal.html.split("AI agent requests that arrive during quiet hours can expire unseen.").length, 2);
  await ctx.quietSave();
  assert.deepEqual(out.posts, [[PATH, { on: true, start: "22:30", end: "06:45", days: [4, 5], tz: "Europe/Paris" }]]);
  assert.equal(out.closed, 1);
  assert.deepEqual(out.toasts.at(-1), ["Quiet hours saved", "ok"]);
});

test("never set, the dialog offers 23:00 to 07:00 every day in this browser's zone, with the times hidden while Off", async () => {
  const { Q, ctx, out } = setup(NEVER);
  await Q.paint();
  ctx.quietEdit();
  assert.match(out.modal.html, /<option value="off" selected>Off</);
  assert.match(out.modal.html, /<div id="qh_fields" hidden>/);
  assert.match(out.modal.html, /id="qh_start"[^>]*value="23:00"/);
  assert.match(out.modal.html, /id="qh_end"[^>]*value="07:00"/);
  for (let d = 0; d < 7; d++) assert.match(out.modal.html, new RegExp(`name="qh_day" value="${d}" checked`));
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  assert.match(out.modal.html, new RegExp(`id="qh_tz"[^>]*value="${zone.replaceAll("/", "\\/")}"`));
  // Off to On shows the times, by keyboard as by pointer: a select's change.
  assert.match(out.modal.html, /<select id="qh_on" onchange="quietOnChanged\(\)">/);
  ctx.$("#qh_on").value = "on";
  ctx.quietOnChanged();
  assert.equal(ctx.$("#qh_fields").hidden, false);
});

test("turned off, the dialog offers the times saved before", async () => {
  const { Q, ctx, out } = setup({ ...NEVER, on: false, start: "22:00", end: "06:30", days: [5, 6], tz: "UTC" });
  await Q.paint();
  ctx.quietEdit();
  assert.match(out.modal.html, /id="qh_start"[^>]*value="22:00"/);
  assert.match(out.modal.html, /name="qh_day" value="6" checked/);
  assert.doesNotMatch(out.modal.html, /name="qh_day" value="0" checked/);
});

test("Off sends only off, and releasing held alerts is said", async () => {
  const { Q, ctx, out } = setup({ ...NEVER, on: true, start: "23:00", end: "07:00", days: [0], tz: "UTC" },
    { fields: { qh_on: "off" }, answerPost: { ...NEVER, on: false, releasing: 2 } });
  await Q.paint(); ctx.quietEdit(); await ctx.quietSave();
  assert.deepEqual(out.posts, [[PATH, { on: false }]]);
  assert.deepEqual(out.toasts.at(-1), ["Quiet hours off. Held alerts are sent within about 20 seconds.", "ok"]);
});

test("a change with alerts held says when they are sent", async () => {
  const { Q, ctx, out } = setup({ ...NEVER, on: true, start: "23:00", end: "07:00", days: [0], tz: "UTC" },
    { fields: { qh_on: "on", qh_start: "22:00", qh_end: "07:00", qh_tz: "UTC" }, checked: [0],
      answerPost: { ...NEVER, on: true, start: "22:00", end: "07:00", days: [0], tz: "UTC", releasing: 1 } });
  await Q.paint(); ctx.quietEdit(); await ctx.quietSave();
  assert.deepEqual(out.toasts.at(-1), ["Quiet hours saved. Held alerts are sent within about 20 seconds.", "ok"]);
});

test("a refused save keeps the dialog and says why", async () => {
  const { Q, ctx, out } = setup(NEVER, { fields: { qh_on: "on", qh_start: "07:00", qh_end: "07:00", qh_tz: "UTC" },
    checked: [0], postFails: "Quiet hours need a start and an end that differ." });
  await Q.paint(); ctx.quietEdit();
  const button = { disabled: false };
  await ctx.quietSave(button);
  assert.equal(out.closed, 0);
  assert.equal(button.disabled, false);
  assert.deepEqual(out.toasts.at(-1), ["Quiet hours need a start and an end that differ.", "bad"]);
});

test("a refusal is shown whole inside the dialog, above its buttons, and cleared on the next try", async () => {
  const said = "Quiet hours were not saved: the alert log could not be read. Try again in a minute.";
  const { Q, ctx, els, out } = setup(NEVER, { fields: { qh_on: "on", qh_start: "23:00", qh_end: "07:00", qh_tz: "UTC" },
    checked: [0], postFails: said });
  await Q.paint(); ctx.quietEdit();
  assert.match(out.modal.html, /<div id="qh_refused"><\/div>[\s\S]*Save quiet hours/);
  await ctx.quietSave();
  assert.equal(out.closed, 0);
  // Every word of it, not only its first sentence: the way out is in the second.
  assert.match(els.qh_refused.innerHTML, /Quiet hours were not saved: the alert log could not be read\. Try again in a minute\./);
  assert.match(els.qh_refused.innerHTML, /callout/);
  // The next try starts clean, and a save that works closes the dialog.
  ctx.api = async (path, opts) => opts?.method === "POST" ? { ...NEVER, on: true, releasing: 0 } : NEVER;
  await ctx.quietSave();
  assert.equal(els.qh_refused.innerHTML, "");
  assert.equal(out.closed, 1);
});

test("a refusal with < and \" in it is shown escaped inside the dialog", async () => {
  const { Q, ctx, els } = setup(NEVER, { fields: { qh_on: "on", qh_start: "23:00", qh_end: "07:00", qh_tz: "UTC" },
    checked: [0], postFails: 'The time zone x<img src=x onerror="alert(1)"> is not one Homestead knows.' });
  await Q.paint(); ctx.quietEdit(); await ctx.quietSave();
  assert.doesNotMatch(els.qh_refused.innerHTML, /<img/);
  assert.match(els.qh_refused.innerHTML, /x&lt;img/);
});

test("Change stays disabled until the setting has been read, and does nothing before", async () => {
  const { Q, ctx, out } = setup({ ...NEVER, on: true, start: "23:00", end: "07:00", days: [0], tz: "UTC" });
  assert.match(Q.card(), /<button[^>]*id="quietChange"[^>]*disabled/);
  ctx.quietEdit();
  assert.equal(out.modal, undefined, "a dialog opened on a setting not read yet would offer Off and overwrite it");
  await Q.paint();
  assert.equal(ctx.$("#quietChange").disabled, false);
  ctx.quietEdit();
  assert.match(out.modal.html, /<option value="on" selected>On</);
});

test("a read that fails after one that worked opens no dialog on the old answer", async () => {
  const { Q, ctx, out } = setup({ ...NEVER, on: true, start: "23:00", end: "07:00", days: [0], tz: "UTC" });
  await Q.paint();
  ctx.api = async () => { throw new Error("Homestead could not read quiet-hours.json"); };
  await Q.paint();
  ctx.quietEdit();
  assert.equal(out.modal, undefined);
});

test("times on the card are in the quiet hours' own zone, not the browser's", async () => {
  const zone = "Asia/Tokyo"; // UTC+9 all year; the tests run in UTC or a zone that differs from it at NOW
  const clock = at => new Intl.DateTimeFormat("en-GB", { timeZone: zone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date(at * 1000));
  const local = at => new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date(at * 1000));
  const until = NOW + 3 * 3600 + 17 * 60;
  const { Q, els } = setup({ ...NEVER, on: true, start: "23:00", end: "07:00", days: [0, 1, 2, 3, 4, 5, 6], tz: zone,
    quiet_now: true, until, held: 1, sent_at: NOW - 3600 });
  await Q.paint();
  const html = els.quietRows.innerHTML;
  assert.match(html, new RegExp(`held until [^·]*${clock(until)}`));
  assert.match(html, new RegExp(`Last push of held alerts [^·]*${clock(NOW - 3600)}`));
  if (local(until) !== clock(until)) assert.doesNotMatch(html, new RegExp(`held until [^·]*${local(until)}`));
  assert.match(html, /\(Asia\/Tokyo\)/);
});

test("a zone the browser cannot format still shows the times, in the browser's own form", async () => {
  const { Q, els } = setup({ ...NEVER, on: true, start: "23:00", end: "07:00", days: [0], tz: "Mars/Olympus", next: NOW + 60 });
  await Q.paint();
  assert.match(els.quietRows.innerHTML, /Starts (?!again)\S/);
});

test("Save is disabled while no day is chosen, and says why without hover", async () => {
  const { Q, ctx, els, out } = setup({ ...NEVER, on: true, start: "23:00", end: "07:00", days: [0], tz: "UTC" },
    { fields: { qh_on: "on", qh_start: "23:00", qh_end: "07:00", qh_tz: "UTC" }, checked: [] });
  await Q.paint(); ctx.quietEdit();
  assert.match(out.modal.html, /name="qh_day"[^>]*onchange="quietDaysChanged\(\)"/);
  assert.match(out.modal.html, /id="qh_save"/);
  assert.match(out.modal.html, /<div id="qh_no_day"[^>]*hidden[^>]*>Choose at least one day\.<\/div>/);
  ctx.quietDaysChanged();
  assert.equal(els.qh_save.disabled, true);
  // The disabled button names its reason to a screen reader too.
  assert.equal(els.qh_save.attrs["aria-describedby"], "qh_no_day");
  assert.equal(els.qh_no_day.hidden, false);
  await ctx.quietSave();
  assert.deepEqual(out.posts, [], "nothing is sent while no day is chosen");
  // Off needs no day.
  els.qh_on.value = "off";
  ctx.quietOnChanged();
  assert.equal(els.qh_save.disabled, false);
  assert.equal(els.qh_no_day.hidden, true);
  assert.equal(els.qh_save.attrs["aria-describedby"], undefined);
});

test("a day chosen again enables Save", async () => {
  const { Q, ctx, els } = setup({ ...NEVER, on: true, start: "23:00", end: "07:00", days: [0], tz: "UTC" },
    { fields: { qh_on: "on" }, checked: [3] });
  await Q.paint(); ctx.quietEdit();
  ctx.$("#qh_save").disabled = true; ctx.$("#qh_no_day").hidden = false;
  ctx.quietDaysChanged();
  assert.equal(els.qh_save.disabled, false);
  assert.equal(els.qh_save.attrs["aria-describedby"], undefined);
  assert.equal(els.qh_no_day.hidden, true);
});

test("server text with < and \" is shown escaped: the zone, the result and an error", async () => {
  const bad = 'x<img src=x onerror="alert(1)">';
  let { Q, ctx, els, out } = setup({ ...NEVER, on: true, start: "23:00", end: "07:00", days: [0], tz: bad,
    next: NOW + 60, sent_at: NOW - 60, result: bad });
  await Q.paint();
  assert.doesNotMatch(els.quietRows.innerHTML, /<img/);
  assert.match(els.quietRows.innerHTML, /x&lt;img src=x onerror=&quot;alert\(1\)&quot;>/);
  ctx.quietEdit();
  assert.doesNotMatch(out.modal.html, /<img/);
  ({ Q, els } = setup(null, { fail: bad }));
  await Q.paint();
  assert.doesNotMatch(els.quietRows.innerHTML, /<img/);
  assert.match(els.quietRows.innerHTML, /x&lt;img/);
});

// The demo refuses what the server refuses, with the server's words, and gives next as the server does.
function demo() {
  const DEMO = require("./helpers/demo-source");
  const ctx = { URL, URLSearchParams, Response, console, structuredClone, btoa,
    crypto: { randomUUID: () => "00000000-0000-4000-8000-000000000000" },
    setTimeout: () => 0, clearTimeout() {}, can: () => true,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    location: { search: "?demo=1", origin: "https://demo.example.com" },
    HOMESTEAD_DEMO: false, document: { body: null, addEventListener() {} },
    fetch: async () => { throw new Error("demo must never reach a real cluster"); } };
  ctx.window = ctx;
  vm.createContext(ctx);
  DEMO.run(ctx);
  const post = async body => (await ctx.fetch(PATH, { method: "POST", body: JSON.stringify(body) })).json();
  const get = async () => (await ctx.fetch(PATH)).json();
  return { post, get };
}

test("the demo refuses no day, a start equal to the end, and an unknown zone, as the server does", async () => {
  const { post } = demo();
  const on = { on: true, start: "23:00", end: "07:00", days: [0], tz: "UTC" };
  await assert.rejects(post({ ...on, days: [] }), /Choose at least one day\./);
  await assert.rejects(post({ ...on, start: "07:00", end: "07:00" }), /Quiet hours need a start and an end that differ\./);
  await assert.rejects(post({ ...on, tz: "Mars/Olympus" }), /The time zone Mars\/Olympus is not one Homestead knows\./);
  const saved = await post(on);
  assert.equal(saved.on, true);
});

test("the demo gives the next start whether or not quiet hours are on now", async () => {
  const { post, get } = demo();
  // Every day, a window covering now (it starts a minute ago, ends in two hours) and one that does not.
  const two = n => String(n).padStart(2, "0"), hm = d => `${two(d.getHours())}:${two(d.getMinutes())}`;
  const now = new Date(), start = new Date(now - 60 * 1000), end = new Date(+now + 2 * 3600 * 1000);
  await post({ on: true, start: hm(start), end: hm(end), days: [0, 1, 2, 3, 4, 5, 6], tz: "UTC" });
  const quiet = await get();
  if (start.getDate() === now.getDate() && end.getDate() === now.getDate()) assert.equal(quiet.quiet_now, true);
  assert.equal(typeof quiet.next, "number");
  assert.ok(quiet.next > Date.now() / 1000);
});
