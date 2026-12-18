"use strict";
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

/* The OS updates dialog's rows and its review (#1174): real ui.js and
   host-os.js over a stand-in for the page, answering as the server does. */
function setup({ report = {}, previews = {}, role = "admin", start = null, inventory = [] } = {}) {
  const sent = [], toasts = [], steps = [], reads = [], timers = [];
  const fields = { "#mbody": { innerHTML: "" }, "#osu_status": { innerHTML: "" }, "#osu_hosts": { innerHTML: "" }, "#osu_run": { innerHTML: "" },
    "#settingsHostUpdates": { innerHTML: "" }, "#osu_picked": { hidden: true, textContent: "" } };
  const picks = [];
  const c = { console, URLSearchParams, Map, Intl, Date, Math,
    paintPart: (host, html) => { if (host && host.innerHTML !== html) host.innerHTML = html; },   // the real one morphs; the markup it ends on is the same
    document: { addEventListener() {}, getElementById: id => fields["#" + id] || null, querySelectorAll: () => [] },
    $: s => fields[s] || null, $$: s => s === "input[data-osu-pick]" ? picks : (fields[s] ? [fields[s]] : []),
    esc: s => String(s).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;"),
    can: need => need !== "admin" || role === "admin",
    icon: () => "", tip: () => "", fmtAgo: s => `${Math.round(s)}s ago`, fmtUp: s => `${Math.round(s)}s`, sizeText: x => `${x}`,
    modal: (title, body) => {
      steps.push(`modal ${title}`); fields["#mbody"].innerHTML = body;
      if (/osuReviewLoading/.test(body)) fields["#osuReviewLoading"] = {};
    },
    childModal: (title, body) => {
      steps.push(`child ${title}`); fields["#mbody"].innerHTML = body;
      if (/osuReviewLoading/.test(body)) fields["#osuReviewLoading"] = {};
    },
    modalBack: () => steps.push("back"), closeModal: () => steps.push("close"), toast: (m, kind) => toasts.push([kind, m]),
    ask: async () => true, setTimeout: fn => { timers.push(fn); return timers.length; }, clearTimeout() {},
    noteOperation: op => steps.push(`job ${op.id}`),
    api: async (path, options) => {
      reads.push(path);
      if (path === "/api/nodes") return inventory;
      if (path.startsWith("/api/os-updates/preview")) {
        const names = new URLSearchParams(path.split("?")[1]).getAll("node");
        const answer = typeof previews === "function" ? previews(names) : previews;
        if (answer instanceof Error) throw answer;
        return answer;
      }
      if (path === "/api/os-updates/start") {
        sent.push(JSON.parse(options.body));
        const reply = start && start(JSON.parse(options.body));
        if (reply instanceof Error) throw reply;
        return reply || { ok: true, detail: "Updating", operation: { id: "job-1" } };
      }
      if (path === "/api/os-updates/settings") { sent.push(JSON.parse(options.body)); return { ok: true }; }
      if (path.split("?")[0] === "/api/os-updates") return typeof report === "function" ? report() : report;
      throw new Error("unexpected " + path);
    } };
  c.window = c;
  vm.createContext(c); require("./helpers/core-text")(c);
  c.jsArg = s => JSON.stringify(String(s ?? "")); c.jsq = s => c.esc(c.jsArg(s));
  vm.runInContext(fs.readFileSync("web/js/ui.js", "utf8"), c);
  vm.runInContext(fs.readFileSync("web/js/host-os.js", "utf8"), c);
  return { c, fields, sent, toasts, steps, reads, picks, timers, html: () => fields["#mbody"].innerHTML };
}

const pkg = (name, security = false) => ({ name, security });
const HOSTS = {
  "node-a": { os: "Ubuntu", updates: [pkg("linux-image-6.8", true), pkg("curl")], security: 1, reboot: false, auto: { tool: "unattended-upgrades", on: true } },
  "node-b": { os: "Ubuntu", updates: [], security: 0, reboot: true, auto: {} },
  "node-c": { os: "Ubuntu", updates: [], security: 0, reboot: false, auto: {} },
  "node-d": { os: "Ubuntu", updates: [pkg("vim")], security: 0, reboot: false, auto: {}, upgrading: true },
};
const report = (extra = {}) => ({ applies: true, every_s: 21600, checking: {}, hosts: HOSTS, last: null, rollout: null,
  settings: { schedule: { enabled: false, days: ["sun"], hour: 3 }, reboot: "when-needed", one_copy: false, manage: "ubuntu" }, ...extra });
const running = { id: "os-1", status: "running", nodes: ["node-a", "node-c"], index: 0, node: { name: "node-a" }, message: "node-a: installing", results: [] };
test("Host updates offers direct security review only to admins when available", async () => {
  const paint = async (extra = {}, role = "admin", moving = false) => {
    const t = setup({ report:report(extra), role });
    t.c.currentCombinationMove = () => moving;
    await t.c.osUpdatesCardPaint();
    return t.fields["#settingsHostUpdates"].innerHTML;
  };
  const html = await paint();
  assert.match(html, /Review security updates/);
  assert.match(html, /reviewSecurityUpdates/);
  assert.match(html, /only if required and safety checks pass/);
  assert.match(await paint({}, "admin", true), /Wait for the cluster upgrade/);
  assert.match(await paint({}, "viewer"), /Ask an administrator/);
  for (const extra of [{rollout:running}, {hosts:{"node-c":HOSTS["node-c"]}}]) {
    assert.doesNotMatch(await paint(extra), /reviewSecurityUpdates/);
  }
});

const previewHost = (node, extra = {}) => ({ node, ready: true, updates: [pkg("curl")], security: 0, reboot: false, reboot_for: "", at: 1,
  homestead_here: false, restart_refusal: "", restart_unread: "", busy: "", ...extra });
const preview = (hosts, extra = {}) => ({ hosts, restart_policy: "when-needed", one_copy: false, blocked: "", review_token: "tok", ...extra });
// The cell of one host's row in the painted table.
const row = (html, name) => (html.split("<tr>").find(tr => tr.includes(`<b>${name}</b>`)) || "").split("</tr>")[0];
const button = (html, id) => (html.match(new RegExp(`<button[^>]*id="${id}"[^>]*>`)) || [""])[0];

async function opened(options = {}) {
  const t = setup({ report: report(options.state), ...options });
  await t.c.window.osUpdates();
  return t;
}
async function reviewed(answer, options = {}) {
  const t = setup({ report: report(), previews: answer, ...options });
  await t.c.window.osUpdatesReview(answer.hosts ? answer.hosts.map(h => h.node) : ["node-a"]);
  return t;
}
function reviewGo(t) {
  t.fields["#osu_review_go"] = { disabled: false, textContent: "" };
  t.fields["#osu_review_restart"] = { value: t.restart || "when-needed" };
  return t.c.window.osUpdatesReviewedApply();
}

test("each row offers what it can: Update…, Restart… or nothing", async () => {
  const t = await opened();
  const a = row(t.html(), "node-a"), b = row(t.html(), "node-b"), c = row(t.html(), "node-c");
  assert.match(a, />Update…</);
  assert.match(a, /osUpdatesReview\(\[&quot;node-a&quot;\]\)/);
  assert.match(b, />Restart host…</);
  assert.match(b, /nodePowerReview\(&quot;node-b&quot;,&quot;reboot&quot;\)/, "the Host actions review");
  assert.doesNotMatch(c, /class="btn/, "nothing to do");
  assert.doesNotMatch(row(t.html(), "node-d"), /class="btn/, "already installing");
  assert.match(row(t.html(), "node-d"), /installing now/);
});

test("the Host page's Install opens the OS updates review for that host (#1319)", async () => {
  const t = setup({ report: report(), previews: preview([previewHost("node-a")]) });
  const body = t.c.hostOsBody("node-a", { ...HOSTS["node-a"], at: 1 });
  const install = (body.match(/<button[^>]*>Install 2 updates…<\/button>/) || [""])[0];
  assert.match(install, /onclick="osUpdatesReview\(\[&quot;node-a&quot;\]\)"/, "the review, with its holds and run check");
  assert.equal(t.c.window.hostOsUpgrade, undefined, "no install path of its own");
  vm.runInContext(install.match(/onclick="([^"]*)"/)[1].replaceAll("&quot;", '"'), t.c);
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(t.reads.some(path => path.startsWith("/api/os-updates/preview") && path.includes("node=node-a")), t.reads.join(", "));
});

test("a host's name links to its page", async () => {
  const t = await opened();
  assert.match(row(t.html(), "node-c"), /<button type="button" class="linkish"[^>]*closeModal\(\);nodeDetail\(&quot;node-c&quot;\)/);
});

test("only hosts with updates waiting can be ticked", async () => {
  const t = await opened();
  assert.match(row(t.html(), "node-a"), /<input[^>]*data-osu-pick="node-a"/);
  for (const name of ["node-b", "node-c", "node-d"]) assert.doesNotMatch(row(t.html(), name), /data-osu-pick/, name);
});

test("a viewer's controls are the ones the role hides; the table and links stay", async () => {
  const t = await opened({ role: "viewer" });
  const a = row(t.html(), "node-a");
  assert.match(a, /<label[^>]*data-need="admin"[^>]*><input[^>]*data-osu-pick/);
  assert.match(a, /<button[^>]*data-need="admin"[^>]*>Update…/);
  assert.match(row(t.html(), "node-b"), /<button[^>]*data-need="admin"[^>]*>Restart host…/);
  assert.match(button(t.html(), "osu_picked"), /data-need="admin"/);
  assert.match(a, /nodeDetail/);
  assert.doesNotMatch(a.match(/<button type="button" class="linkish"[^>]*>/)[0], /data-need/);
});

test("during a run no row has a button or a tick box: updating now, next", async () => {
  const t = await opened({ state: { rollout: running } });
  const html = t.html();
  assert.doesNotMatch(html.split("</table>")[0], /data-osu-pick|class="btn/);
  assert.match(row(html, "node-a"), /updating now/);
  assert.match(row(html, "node-c"), /next/);
  assert.doesNotMatch(row(html, "node-b"), /updating now|next</);
  assert.doesNotMatch(html, /id="osu_picked"/);
});

test("a host already done in this run says nothing; one left out when stopping is not next", async () => {
  const later = { ...running, index: 1, node: { name: "node-c" }, nodes: ["node-a", "node-c", "node-b"] };
  const t = await opened({ state: { rollout: later } });
  assert.doesNotMatch(row(t.html(), "node-a"), /updating now|next</);
  assert.match(row(t.html(), "node-c"), /updating now/);
  assert.match(row(t.html(), "node-b"), /next</);
  const stopping = await opened({ state: { rollout: { ...later, stop: true } } });
  assert.doesNotMatch(row(stopping.html(), "node-b"), /next</);
});

test("a run keeps the rows up to date as it follows", async () => {
  let state = report({ rollout: running });
  const t = setup({ report: () => state });
  await t.c.window.osUpdates();
  state = report({ rollout: { ...running, index: 1, node: { name: "node-c" } } });
  await t.timers.pop()();
  assert.match(row(t.fields["#osu_hosts"].innerHTML, "node-c"), /updating now/);
  state = report({ rollout: { ...running, status: "succeeded", index: 2, results: [] } });
  await t.timers.pop()();
  assert.match(row(t.fields["#osu_hosts"].innerHTML, "node-b"), />Restart host…</, "the buttons are back");
});

test("the Settings card's table stays a table", async () => {
  const t = setup({ report: report() });
  await t.c.window.osUpdatesCardPaint();
  const html = t.fields["#settingsHostUpdates"].innerHTML;
  assert.match(html, /<b>node-a<\/b>/, "painted, not its error");
  assert.doesNotMatch(html, /data-osu-pick|osUpdatesReview|nodePowerReview|nodeDetail/);
});

test("ticking a host shows the button with how many", async () => {
  const t = await opened();
  assert.match(button(t.html(), "osu_picked"), /\bhidden\b/, "nothing ticked");
  t.picks.push({ checked: true, dataset: { osuPick: "node-a" } }, { checked: false, dataset: { osuPick: "node-d" } });
  t.c.window.osUpdatesPicked();
  assert.equal(t.fields["#osu_picked"].hidden, false);
  assert.equal(t.fields["#osu_picked"].textContent, "Update 1 selected host…");
  t.picks[1].checked = true;
  t.c.window.osUpdatesPicked();
  assert.equal(t.fields["#osu_picked"].textContent, "Update 2 selected hosts…");
  t.picks[0].checked = t.picks[1].checked = false;
  t.c.window.osUpdatesPicked();
  assert.equal(t.fields["#osu_picked"].hidden, true);
});

test("the ticked hosts go to one review", async () => {
  const t = await opened({ previews: names => preview(names.map(n => previewHost(n))) });
  t.picks.push({ checked: true, dataset: { osuPick: "node-a" } }, { checked: false, dataset: { osuPick: "node-c" } }, { checked: true, dataset: { osuPick: "node-d" } });
  await t.c.window.osUpdatesReviewPicked();
  assert.deepEqual(t.reads.filter(r => r.includes("preview")), ["/api/os-updates/preview?node=node-a&node=node-d"]);
  assert.ok(t.steps.includes("child Update 2 hosts"));
});

test("one host's review says what installs and what the checks say today", async () => {
  const t = await reviewed(preview([previewHost("node-a", { updates: [pkg("linux-image-6.8", true), pkg("curl")], security: 1 })]));
  const html = t.html();
  assert.ok(t.steps.includes("child Update node-a"));
  assert.match(html, /<b>node-a<\/b>/);
  assert.match(html, /2 waiting/);
  assert.match(html, /1 security/);
  assert.match(html, /likely/, "a kernel update is in the list");
  assert.match(html, /Restart checks passed/);
  assert.match(button(html, "osu_review_go"), /Update node-a|osUpdatesReviewedApply/);
  assert.match(html, />Update node-a</);
  assert.doesNotMatch(html, /Homestead runs|runs on this host/);
});

test("the review lists the apps an automatic restart will stop", async () => {
  const t = await reviewed(preview([previewHost("node-a", { reboot: true, will_stop: ["home/recorder", "printing/printer"] })]));
  assert.match(t.html(), /These apps stop while the host restarts: home\/recorder, printing\/printer/);
  const quiet = await reviewed(preview([previewHost("node-a", { reboot: true })]));
  assert.doesNotMatch(quiet.html(), /These apps stop while the host restarts/, "nothing marked, nothing said");
});

test("each host of several says its own apps that will stop", async () => {
  const t = await reviewed(preview([previewHost("node-a", { reboot: true, will_stop: ["home/recorder"] }), previewHost("node-b", { reboot: true })]));
  assert.equal((t.html().match(/These apps stop while the host restarts/g) || []).length, 1);
});

test("a pending kernel keeps storage warnings visible without recommending a manual restart", async () => {
  const t = await reviewed(preview([previewHost("node-a", { reboot: true, restart_refusal: "Pending kernel",
    restart_reasons: [{ kind: "pending-kernel", text: "Another kernel is installed." },
      { kind: "storage", text: "A volume has one copy." }] })]));
  const html = t.html();
  assert.match(html, /Automatic restart paused on node-a/);
  assert.match(html, /A volume has one copy/);
  assert.match(html, /Review the pending kernel/);
  assert.doesNotMatch(html, /Manual restart required/);
});

test("a pending kernel outranks the one-copy question in the host's verdict", async () => {
  const t = await reviewed(preview([previewHost("node-a", { reboot: true, restart_refusal: "Pending kernel", one_copy_ask: true,
    restart_reasons: [{ kind: "pending-kernel", text: "Another kernel is installed." },
      { kind: "one-copy-left", text: "1 volume would have one healthy copy left." }] })]));
  const html = t.html();
  assert.match(html, /Automatic restart paused on node-a/);
  assert.doesNotMatch(html, /leaves volumes on one healthy copy until it is back/);
  assert.match(html, /Review the pending kernel/);
});

test("a restart the checks would refuse: the review offers no restart, and says the row will", async () => {
  const t = await reviewed(preview([previewHost("node-a", { restart_refusal: "Something would keep this host from draining: 3 orphan records." })]));
  const html = t.html();
  assert.match(html, /Manual restart required if prompted on node-a\./);
  assert.doesNotMatch(html, /today/);
  // An older server sends no parts: its one sentence, as before.
  assert.match(html, /3 orphan records\./);
  assert.doesNotMatch(html, /3 orphan records\.\./);
  assert.match(html, /After the updates install, press Restart host… on this host(&#39;|&#x27;|')s row to review and restart it\./);
  assert.doesNotMatch(html, /…\./, "no full stop straight after the ellipsis");
  assert.doesNotMatch(html, /nodePowerReview|nodeActions/, "a restart before installing would be the wrong order");
  assert.equal((html.match(/<button/g) || []).length, 2, "go and cancel");
  assert.doesNotMatch(button(html, "osu_review_go"), /\bdisabled\b/, "the update itself goes ahead");
});

test("what may clear by itself says it may wait first, not that it won't restart", async () => {
  const hosts = [previewHost("node-a", { restart_refusal: "Something would keep this host from draining: engines still listed", restart_may_clear: true })];
  const t = await reviewed(preview(hosts));
  assert.match(t.html(), /A restart on node-a may wait up to 15 minutes\./);
  assert.match(t.html(), /engines still listed/);
  assert.doesNotMatch(t.html(), /will not restart/);
  const several = await reviewed(preview([...hosts, previewHost("node-b")]));
  assert.match(several.html(), /may wait up to 15 minutes/);
});

test("a window that may still run says so; one that was lost says skipped", async () => {
  const blip = { why: "Homestead could not start it (HTTP 503)", first: 1, last_try: 1, blip: true };
  const t = await opened({ state: { window_skip: blip } });
  assert.match(t.html(), /The window has not started yet, because Homestead could not start it \(HTTP 503\)/);
  assert.match(t.html(), /checks again/);
  assert.doesNotMatch(t.html(), /Window skipped/);
  const lost = await opened({ state: { window_skip: { ...blip, blip: false } } });
  assert.match(lost.html(), /The window was skipped because Homestead could not start it/);
});

test("checks that could not be read are not called a refusal", async () => {
  const t = await reviewed(preview([previewHost("node-a", { restart_unread: "no route to host" })]));
  assert.match(t.html(), /could not be read/);
  assert.match(t.html(), /no route to host/);
  assert.doesNotMatch(t.html(), /Restart checks passed|will not do it by itself/);
});

test("Homestead's own host is allowed, with the note", async () => {
  const one = await reviewed(preview([previewHost("node-a", { homestead_here: true })]));
  assert.match(one.html(), /runs on this host/);
  // #1319: it marks the leader's host, so it says so; another copy's host is not marked.
  assert.match(one.html(), /Homestead(&#39;|&#x27;|')s leader/);
  assert.match(one.html(), /This page may go offline briefly during restart/);
  assert.match(one.html(), /Updates continue/);
  assert.doesNotMatch(one.html(), /It is updated last/);
  assert.doesNotMatch(button(one.html(), "osu_review_go"), /\bdisabled\b/);
  const two = await reviewed(preview([previewHost("node-b"), previewHost("node-a", { homestead_here: true })]));
  assert.match(two.html(), /It is updated last/);
});

test("the restart choice starts from the setting and is sent for this run", async () => {
  const on = await reviewed(preview([previewHost("node-a")]));
  assert.match(on.html(), /<option value="when-needed" selected>/);
  const off = await reviewed(preview([previewHost("node-a")], { restart_policy: "never" }));
  assert.match(off.html(), /<option value="never" selected>/);
  off.restart = "never";
  await reviewGo(off);
  assert.deepEqual(off.sent, [{ nodes: ["node-a"], restart: "never", review_token: "tok" }]);
  assert.ok(off.steps.includes("job job-1"));
  assert.deepEqual(off.toasts, [["ok", "Updating"]]);
});

test("several hosts: one review, each with its count and verdict, in the order they would run", async () => {
  const t = await reviewed(preview([previewHost("node-b", { updates: [pkg("vim"), pkg("sudo", true)], security: 1 }),
    previewHost("node-a", { homestead_here: true, restart_refusal: "some workloads have no other host to run on" })]));
  const html = t.html();
  assert.ok(t.steps.includes("child Update 2 hosts"));
  assert.ok(html.indexOf("node-b") < html.indexOf("node-a"), "the server's order");
  assert.match(html, /<b>node-b<\/b>, then <b>node-a<\/b>/);
  assert.match(html, /<h4>node-b<\/h4>/);
  assert.match(html, /<h4>node-a<\/h4>/);
  assert.match(html, /2 waiting/);
  assert.match(html, /Restart checks passed/);
  assert.match(html, /Some workloads have no other host to run on/);
  assert.match(html, />Update 2 hosts</);
  assert.equal((html.match(/id="osu_review_restart"/g) || []).length, 1, "one choice for the run");
  await reviewGo(t);
  assert.deepEqual(t.sent[0].nodes, ["node-b", "node-a"]);
});

test("a review has one notice at most: several hosts' verdicts are plain lines", async () => {
  const notices = html => (html.match(/class="ui-callout /g) || []).length;
  const hosts = [previewHost("node-b"), previewHost("node-a", { restart_refusal: "no other host" })];
  assert.equal(notices((await reviewed(preview(hosts))).html()), 0);
  assert.equal(notices((await reviewed(preview(hosts, { blocked: "An OS update is running" }))).html()), 1);
  assert.equal(notices((await reviewed(preview([hosts[1]]))).html()), 1);
  assert.equal(notices((await reviewed(preview([hosts[1]], { blocked: "An OS update is running" }))).html()), 1);
});

test("the dialog's rows leave the next check to the Settings card", async () => {
  const hosts = { "node-a": { ...HOSTS["node-a"], at: Date.now() / 1000 - 60 } };
  const t = await opened({ state: { hosts } });
  assert.match(row(t.html(), "node-a"), /read /);
  assert.doesNotMatch(row(t.html(), "node-a"), /next check/);
  const card = setup({ report: report({ hosts }) });
  await card.c.window.osUpdatesCardPaint();
  assert.match(card.fields["#settingsHostUpdates"].innerHTML, /next check/);
});

test("when it can't start, the review says why and its button stays off", async () => {
  const t = setup({ previews: preview([previewHost("node-a", { busy: "node-a has a job running: SMART test" })], { blocked: "node-a has a job running: SMART test" }) });
  t.fields["#osu_review_go"] = { disabled: false };   // the button render() drew
  await t.c.window.osUpdatesReview(["node-a"]);
  assert.match(t.html(), /node-a has a job running: SMART test/);
  assert.equal(t.fields["#osu_review_go"].disabled, true);
  await t.c.window.osUpdatesReviewedApply();
  assert.equal(t.sent.length, 0, "a click that slips through sends nothing");
});

test("a review out of date is shown again, fresh, and nothing started", async () => {
  let reads = 0;
  const stale = Object.assign(new Error("Something changed since this was reviewed; review it again"), { status: 409 });
  const t = await reviewed(preview([previewHost("node-a")]), {
    previews: () => { reads += 1; return preview([previewHost("node-a", { updates: reads > 1 ? [pkg("a"), pkg("b"), pkg("c")] : [pkg("a")] })], { review_token: `tok${reads}` }); },
    start: () => stale });
  await reviewGo(t);
  assert.equal(reads, 2, "read again");
  assert.match(t.html(), /3 waiting/);
  assert.match(t.html(), /Packages changed on node-a/);
  assert.match(t.html(), /nothing started/);
  assert.equal(t.toasts.length, 0);
  assert.equal(t.steps.filter(s => s.startsWith("job")).length, 0);
  assert.equal(t.steps.filter(s => s.startsWith("child")).length, 1, "the same dialog, not another on top");
  assert.equal(t.steps.filter(s => s === "close").length, 0);
});

test("a refusal when sending says so and reads the review again; a review is sent once", async () => {
  let reads = 0;
  const t = await reviewed(preview([previewHost("node-a")]), {
    previews: () => { reads += 1; return preview([previewHost("node-a")], reads > 1 ? { blocked: "An OS update is running already" } : {}); },
    start: () => Object.assign(new Error("An OS update is running already"), { status: 400 }) });
  await reviewGo(t);
  assert.ok(t.toasts.some(([kind, m]) => kind === "bad" && /running already/.test(m)));
  assert.equal(reads, 2);
  assert.match(t.html(), /running already/);
  await t.c.window.osUpdatesReviewedApply();
  assert.equal(t.sent.length, 1);
});

test("a redraw keeps the person's restart choice, whichever way it went", async () => {
  const stale = Object.assign(new Error("review it again"), { status: 409 }), refused = Object.assign(new Error("no"), { status: 400 });
  for (const [setting, chosen, other] of [["when-needed", "never", "when-needed"], ["never", "when-needed", "never"]]) {
    for (const error of [stale, refused]) {
      const t = await reviewed(preview([previewHost("node-a")], { restart_policy: setting }), { start: () => error });
      assert.match(t.html(), new RegExp(`<option value="${setting}" selected>`), "it starts from the setting");
      t.restart = chosen;
      await reviewGo(t);
      assert.match(t.html(), new RegExp(`<option value="${chosen}" selected>`), `${chosen} kept after a ${error.status}`);
      assert.doesNotMatch(t.html(), new RegExp(`<option value="${other}" selected>`));
      await t.c.window.osUpdatesReviewedApply();
      assert.equal(t.sent.at(-1).restart, chosen, "and it is what is sent next");
    }
  }
});

test("a review opened afresh starts from the setting again", async () => {
  const t = await reviewed(preview([previewHost("node-a")]), { start: () => Object.assign(new Error("again"), { status: 409 }) });
  t.restart = "never";
  await reviewGo(t);
  delete t.fields["#osu_review_go"]; delete t.fields["#osu_review_restart"];    // Cancel: the review has gone
  await t.c.window.osUpdatesReview(["node-a"]);
  assert.match(t.html(), /<option value="when-needed" selected>/);
});

test("a host with updates and a restart waiting offers both", async () => {
  const hosts = { "node-a": { ...HOSTS["node-a"], reboot: true } };
  const r = { id: "os-2", status: "succeeded", reason: "asked-hosts", nodes: ["node-a"], message: "x",
    results: [{ node: "node-a", ok: true, note: "updates installed; restart not done: no other host", restart_needed: true }] };
  const t = await opened({ state: { hosts, rollout: r } });
  const a = row(t.html(), "node-a");
  assert.match(a, />Update…</);
  assert.match(a, />Restart host…</);
  assert.match(a, /nodePowerReview\(&quot;node-a&quot;/);
  assert.match(a, /no other host/);
  assert.doesNotMatch(row((await opened({ state: { hosts, rollout: running } })).html(), "node-a"), />Restart host…</, "not during a run");
});

test("Update every host submits only the explicit host list with its reviewed token", async () => {
  const t = await opened({inventory:[{name:"node-a"},{name:"node-b"}], previews:preview([previewHost("node-a"),previewHost("node-b")])});
  await t.c.window.osUpdatesStart();
  assert.match(t.html(), /one at a time/);
  assert.match(t.html(), /Prepare storage for faster restarts/);
  assert.match(t.html(), /restartPrep\(\[&quot;node-a&quot;,&quot;node-b&quot;\]\)/);
  assert.equal(t.sent.length, 0);
  await reviewGo(t);
  assert.deepEqual(t.sent,[{nodes:["node-a","node-b"],restart:"when-needed",review_token:"tok"}]);
});

test("Update every host refuses a missing host list or an incomplete package inventory", async () => {
  for (const inventory of [[],{unread:"API busy"},[{name:"a"},{name:"b"}]]) {
    const t = await opened({inventory,previews:preview([previewHost("a"),previewHost("b",{at:0})])});
    await t.c.window.osUpdatesStart();
    assert.match(t.html(), /full host list could not be read|Package information is missing/);
    assert.doesNotMatch(t.html(), /id="osu_review_go"/);
    assert.equal(t.sent.length,0);
  }
});

test("recovery distinguishes a signed upgrade from a standalone-tested Custom fallback", async () => {
  const t = setup(), base = {kernel:"7.0.0-43-generic",kernel_status:{status:"bad",mode:"validated"},custom_kernel_fallback:"7.0.0-38-generic"};
  const text = t.c.hostKernelRecovery("node-a",base);
  assert.match(text,/Review update policy/);
  assert.match(text,/boot menu/);
  assert.doesNotMatch(text,/hostOsBootValidated/);
  const custom = t.c.hostKernelRecovery("node-a",{...base,kernel_status:{status:"bad",mode:"any"},kernel_fallback:base.custom_kernel_fallback});
  assert.match(custom,/individual kernel results/);
  assert.doesNotMatch(custom,/signed upgrade test covers/);
  const valid = t.c.hostKernelRecovery("node-a",{...base,kernel_update:{kernel:"7.0.0-44-generic"}, kernel_fallback:"7.0.0-44-generic"});
  assert.match(valid,/signed upgrade test covers/);
  const writes = [];
  t.c.ask=async()=>true; t.c.api=async(path,opts)=>{writes.push([path,JSON.parse(opts.body)]);return {detail:"Staged"};};t.c.nodePowerReview=()=>{};
  await t.c.hostOsBootValidated("node-a",base.custom_kernel_fallback,"custom");
  assert.deepEqual(writes,[["/api/node/kernel/boot-validated",{node:"node-a",kernel:base.custom_kernel_fallback,mode:"custom"}]]);
});

test("a preview that fails says so in the dialog", async () => {
  const t = setup({ previews: () => new Error("HTTP 500") });
  await t.c.window.osUpdatesReview(["node-a"]);
  assert.match(t.html(), /could not be checked/);
  assert.match(t.html(), /HTTP 500/);
});

test("Last run after a smaller run is one line naming its hosts; after every host it stays as it was", async () => {
  const smaller = await opened({ state: { rollout: { id: "os-2", status: "succeeded", reason: "asked-hosts", nodes: ["node-a", "node-c"], message: "2 hosts done; 1 restarted", results: [] } } });
  assert.match(smaller.fields["#mbody"].innerHTML, /Last run: node-a, node-c, succeeded/);
  assert.match(smaller.html(), /2 hosts done; 1 restarted/);
  assert.doesNotMatch(smaller.html().match(/Last run[\s\S]*?<\/div>/)[0], /<br>/, "one line");
  const every = await opened({ state: { rollout: { id: "os-3", status: "succeeded", reason: "asked", nodes: ["node-a", "node-b", "node-c"], message: "3 hosts done", results: [] } } });
  assert.match(every.html(), /<b>Last run succeeded<\/b>/);
  const card = setup({ report: report({ rollout: { id: "os-2", status: "failed", reason: "asked-hosts", nodes: ["node-a"], message: "1 host done", results: [] } }) });
  await card.c.window.osUpdatesCardPaint();
  assert.match(card.fields["#settingsHostUpdates"].innerHTML, /Last run: node-a, failed/);
});

test("a refused restart's reason shows under the host, and the row offers Restart…", async () => {
  const t = await opened({ state: { rollout: { id: "os-2", status: "succeeded", reason: "asked-hosts", nodes: ["node-b"], message: "x",
    results: [{ node: "node-b", ok: true, note: "updates installed; restart not done: Something would keep this host from draining: 3 orphan records", restart_needed: true }] } } });
  const b = row(t.html(), "node-b");
  assert.match(t.html(), /Last update left a restart pending/);
  assert.doesNotMatch(b, /up to date/i);
  assert.match(b, /Something would keep this host from draining: 3 orphan records/);
  assert.doesNotMatch(b, /updates installed; restart not done/);
  assert.match(b, />Restart host…</);
});

test("a reason from the last run goes once the host has been restarted", async () => {
  const hosts = { ...HOSTS, "node-b": { ...HOSTS["node-b"], reboot: false } };
  const t = await opened({ state: { hosts, rollout: { id: "os-2", status: "succeeded", reason: "asked-hosts", nodes: ["node-b"], message: "x",
    results: [{ node: "node-b", ok: true, note: "updates installed; restart not done: 3 orphan records", restart_needed: true }] } } });
  assert.doesNotMatch(row(t.html(), "node-b"), /orphan records/);
});

test("a hold that keeps failing is said during the run; a moment's Busy is not", async () => {
  const noted = await opened({ state: { rollout: { ...running, hold_failed: { "node-b": { since: 1, error: "Busy", noted: true } } } } });
  assert.match(noted.html(), /Automatic updates could not be held on node-b/);
  assert.match(noted.html(), /Busy/);
  const brief = await opened({ state: { rollout: { ...running, hold_failed: { "node-b": { since: 1, error: "Busy" } } } } });
  assert.doesNotMatch(brief.html(), /could not be held/);
});

test("a skipped window is said beside Last run, or alone; not over a run going", async () => {
  const window_skip = { why: "Prepare disk is in the way (Finish disk preparation)", first: 1, last_try: 1 };
  const last = { id: "os-2", status: "succeeded", reason: "asked", nodes: ["node-a"], message: "1 host done", results: [] };
  const beside = await opened({ state: { window_skip, rollout: last } });
  assert.match(beside.html(), /Last run succeeded[\s\S]*The window was skipped because Prepare disk is in the way \(Finish disk preparation\)/);
  assert.equal((beside.html().match(/class="(?:note|ui-callout) /g) || []).length, 1, "one notice");
  const alone = await opened({ state: { window_skip } });
  assert.match(alone.html(), /The window was skipped because/);
  const going = await opened({ state: { window_skip, rollout: running } });
  assert.doesNotMatch(going.html(), /Window skipped/);
  for (const rollout of [last, null]) {
    const card = setup({ report: report({ window_skip, rollout }) });
    await card.c.window.osUpdatesCardPaint();
    assert.match(card.fields["#settingsHostUpdates"].innerHTML, /The window was skipped because Prepare disk/);
  }
});

test("while a host waits for its restart, Stop is offered, a run of one included, and follows the wait", async () => {
  const one = { ...running, nodes: ["node-a"] };
  const waiting = { ...one, node: { name: "node-a", waiting: true } };
  const t = await opened({ state: { rollout: waiting } });
  assert.match(t.html(), /Stop and leave this host/);
  let state = report({ rollout: one });
  const f = setup({ report: () => state });
  await f.c.window.osUpdates();
  assert.doesNotMatch(f.html(), /Stop/);
  state = report({ rollout: waiting });
  await f.timers.pop()();
  assert.match(f.fields["#osu_run"].innerHTML, /Stop and leave this host/, "appears as the wait starts");
});

test("once the wait is over and the restart is under way, the wait's Stop has gone", async () => {
  // The node as test_os_rollout_hosts' test_a_cleared_wait_leaves_no_trace_in_restarting pins it.
  const node = { name: "node-a", attempts: 1, copies_since: 1000, cordoned_before: false, op: "op-node-a", security: 0, since: 1020, updates: 2 };
  const one = await opened({ state: { rollout: { ...running, nodes: ["node-a"], phase: "restarting", node } } });
  assert.doesNotMatch(one.html(), /Stop and leave this host/);
  assert.doesNotMatch(one.html(), /Stop after this host/, "a run of one has nothing to stop after");
  const two = await opened({ state: { rollout: { ...running, phase: "restarting", node } } });
  assert.doesNotMatch(two.html(), /Stop and leave this host/);
  assert.match(two.html(), /Stop after this host/);
  let state = report({ rollout: { ...running, nodes: ["node-a"], node: { ...node, waiting: true } } });
  const f = setup({ report: () => state });
  await f.c.window.osUpdates();
  state = report({ rollout: { ...running, nodes: ["node-a"], phase: "restarting", node } });
  await f.timers.pop()();
  assert.doesNotMatch(f.fields["#osu_run"].innerHTML, /Stop/, "and the button goes as the wait ends");
});

test("a run of one has nothing to stop after, and says its host", async () => {
  const one = await opened({ state: { rollout: { ...running, nodes: ["node-a"] } } });
  assert.doesNotMatch(one.html(), /Stop after this host/);
  assert.match(one.html(), /Updating node-a/);
  const two = await opened({ state: { rollout: running } });
  assert.match(two.html(), /Stop after this host/);
});

test("Update every host stays, and finishing while stopping still reads as finished", async () => {
  const t = await opened();
  assert.match(t.html(), />Update every host now</);
  t.c.api = async () => { throw new Error("No OS update is running"); };
  await t.c.window.osUpdatesStop();
  assert.deepEqual(t.toasts[0], ["ok", "The update had already finished"]);
});

test("a host name is escaped wherever it is shown", async () => {
  const name = 'a"<b>';
  const t = await opened({ state: { hosts: { [name]: { ...HOSTS["node-a"] } } } });
  assert.doesNotMatch(t.html(), /data-osu-pick="a"/);
  const r = await reviewed(preview([previewHost(name)]));
  assert.doesNotMatch(r.html(), /<b>a"<b>/);
});

/* #1494: the verdict answers "After installing", one line per reason, names
   behind a disclosure, and the next step on its own line. */
const SETTING = "Restart a host when every volume keeps a healthy copy on another host";
const REASONS = [
  { kind: "drain-engine-orphans", text: "2 Longhorn orphan records keep this host from draining.", count: 2,
    names: ["2 Longhorn orphan records on node-a for volumes pvc-1, pvc-2, now running on node-b"],
    clears: "Tick or remove them in this host's Restart host… review. An automatic restart cannot." },
  { kind: "single-copy", text: "5 volumes have their only healthy copy on this host.", count: 5, names: ["apps/uploads", "apps/db", "data/metrics", "data/dumps"],
    clears: "It would be offline while the host restarts, so an update never does that. Restart the host from Host actions." },
  { kind: "host-data", text: "1 pod keeps data on this host itself.", count: 1, names: ["dev/builder-0 (/srv/cache)"],
    clears: "Only a person can accept that, in this host's Restart host… review." },
];
const REFUSAL = "Something would keep this host from draining: 2 Longhorn orphan records on node-a for volumes pvc-1, pvc-2, now running on node-b; "
  + "a volume has its only healthy copy on this host: apps/uploads, apps/db, data/metrics, data/dumps; pods keep data on this host itself: "
  + "dev/builder-0 (/srv/cache)";
const verdictOf = html => between(html, '<div class="osu-verdict">', null);
const words = html => html.replace(/<[^>]*>/g, " ").replace(/&#39;|&#x27;/g, "'").replace(/&quot;/g, '"').replace(/\s+/g, " ");
// What shows before the notice or a disclosure is opened.
const closedText = html => words(html.replace(/<div class="ui-callout-body">[\s\S]*?<\/div><\/details>/g, "</details>")
  .replace(/<details class="ui-more"[\s\S]*?<\/details>/g, ""));

test("one host: the verdict answers the choice, under it, a line per reason, and the next step", async () => {
  const t = await reviewed(preview([previewHost("node-a", { restart_refusal: REFUSAL, restart_reasons: REASONS })]));
  const html = t.html();
  const title = "Manual restart required if prompted on node-a.";
  assert.ok(html.indexOf('id="osu_review_restart"') < html.indexOf(title), "under After installing");
  assert.ok(html.indexOf(title) < html.indexOf('id="osu_review_go"'), "before the button");
  assert.equal((html.match(/class="osu-verdict"/g) || []).length, 1);
  assert.equal((html.match(/class="ui-callout /g) || []).length, 1, "one notice");
  const verdict = verdictOf(html);
  // Closed, the bar: the title, how many reasons, the first one's count, and the next step.
  const closed = closedText(verdict);
  assert.match(closed, /Manual restart required if prompted on node-a\./);
  assert.match(verdict, /aria-label="3 concerns"/);
  assert.match(closed, /2 Longhorn orphan records keep this host from draining\./);
  assert.match(closed, /After the updates install, press Restart host… on this host's row to review and restart it\./);
  assert.doesNotMatch(closed, /apps\/uploads|dev\/builder-0|pvc-1/, "names wait until it is opened");
  // Opened: a line each, what clears it, then the names.
  const lines = verdict.match(/<li class="ui-issue">[\s\S]*?<\/li>/g) || [];
  assert.equal(lines.length, 3, "a line each");
  assert.match(words(lines[0]), /keep this host from draining\. Tick or remove them in this host's Restart host… review\. An automatic restart cannot\. 2 Longhorn orphan records on node-a for volumes pvc-1, pvc-2, now running on node-b\./);
  assert.match(words(lines[1]), /^ ?5 volumes have their only healthy copy on this host\. It would be offline while the host restarts, so an update never does that\. Restart the host from Host actions\. The first 4: apps\/uploads, apps\/db, data\/metrics, data\/dumps\./);
  assert.match(words(lines[2]), /1 pod keeps data on this host itself\. Only a person can accept that, in this host's Restart host… review\. dev\/builder-0 \(\/srv\/cache\)\./);
  assert.match(lines[1], /<span class="ui-issue-short">5 volumes have their only healthy copy on this host\.<\/span>/, "the count is the short line");
  assert.doesNotMatch(verdict, /Restart a host when every volume/, "no setting allows an only copy (#1696)");
  assert.doesNotMatch(html, /…\./);
  assert.doesNotMatch(html, /today/);
});

test("one host: choosing Do not restart hides the verdict", async () => {
  const t = await reviewed(preview([previewHost("node-a", { restart_refusal: REFUSAL, restart_reasons: REASONS })]));
  const box = { hidden: false };
  t.fields[".osu-verdict"] = box;
  t.fields["#osu_review_restart"] = { value: "never" };
  t.c.window.osUpdatesReviewRestart();
  assert.equal(box.hidden, true);
  t.fields["#osu_review_restart"].value = "when-needed";
  t.c.window.osUpdatesReviewRestart();
  assert.equal(box.hidden, false);
});

test("several hosts: each host's verdict stays in its own section, the reasons behind More", async () => {
  const t = await reviewed(preview([previewHost("node-b"), previewHost("node-a", { restart_refusal: REFUSAL, restart_reasons: REASONS })]));
  const html = t.html();
  assert.equal((html.match(/class="ui-callout /g) || []).length, 0);
  const a = between(html, "<h4>node-a</h4>", 'id="osu_review_restart"');
  assert.match(closedText(a), /Manual restart required if prompted on node-a\./);
  assert.match(a, /<summary>The 3 reasons, and what to do<\/summary>/);
  assert.equal((a.match(/<li class="osu-reason">/g) || []).length, 3);
  assert.match(words(a), /5 volumes have their only healthy copy on this host\. It would be offline while the host restarts/);
  assert.match(words(a), /After the updates install, press Restart host… on this host's row to review and restart it\./);
  assert.doesNotMatch(closedText(a), /5 volumes|apps\/uploads|After the updates install/, "behind More: the review stays short");
  const b = between(html, "<h4>node-b</h4>", "<h4>node-a</h4>");
  assert.match(b, /Restart checks passed/);
  assert.doesNotMatch(b, /osu-reason/);
});

test("reasons that may clear by themselves: the may-wait title, its lines, and what happens if they don't", async () => {
  const reasons = [{ kind: "drain-engines-elsewhere", text: "This host's Longhorn instance-manager still lists engines that run on another host.", count: null,
    names: ["node-a's Longhorn instance-manager still lists engine vol-x-e-0, which no longer runs on node-a"], clears: "This may clear by itself within minutes." }];
  const t = await reviewed(preview([previewHost("node-a", { restart_refusal: "Something would keep this host from draining: engines", restart_may_clear: true, restart_reasons: reasons })]));
  const shown = words(verdictOf(t.html()));
  assert.match(shown, /A restart on node-a may wait up to 15 minutes\./);
  assert.match(shown, /still lists engines that run on another host\. This may clear by itself within minutes\./);
  assert.match(shown, /This can clear by itself\. If it does not, press Restart host… on this host's row after the updates install\./);
  assert.doesNotMatch(shown, /will not restart/);
});

test("names and reasons from the cluster are escaped", async () => {
  const reasons = [{ kind: "host-data", text: "1 pod <i>keeps</i> data on this host itself.", count: 1, names: ['apps/<img src=x onerror="1">'],
    clears: "Turning on <b>it</b> accepts this." }];
  for (const several of [false, true]) {
    const hosts = [previewHost("node-a", { restart_refusal: "pods keep data", restart_reasons: reasons })];
    const html = (await reviewed(preview(several ? [previewHost("node-b"), ...hosts] : hosts))).html();
    assert.doesNotMatch(html, /<img src=x|<i>keeps|<b>it<\/b>/);
    assert.match(html, /apps\/&lt;img src=x onerror=&quot;1&quot;&gt;/);
    assert.match(html, /Turning on &lt;b&gt;it&lt;\/b&gt; accepts this\./);
  }
});

test("a drain blocker's rows are sentences each, not a list joined by commas", async () => {
  const reasons = [{ kind: "drain-stuck-pod", text: "2 pods are still stopping long after they should have, which keeps this host from draining.", count: 2,
    names: ["Pod apps/a on node-a has been terminating past its grace period", "Pod apps/b on node-a has been terminating past its grace period, and its volumes could not be checked"],
    clears: "Tick or remove them in this host's Restart host… review. An automatic restart cannot." }];
  const html = (await reviewed(preview([previewHost("node-a", { restart_refusal: "stuck", restart_reasons: reasons })]))).html();
  assert.match(words(html), /grace period\. Pod apps\/b on node-a has been terminating past its grace period, and its volumes could not be checked\./);
  assert.doesNotMatch(html, /grace period, Pod/);
});

test("several hosts from an older server: each host's one sentence behind More", async () => {
  const t = await reviewed(preview([previewHost("node-b"), previewHost("node-a", { restart_refusal: "some workloads have no other host to run on" })]));
  const a = between(t.html(), "<h4>node-a</h4>", 'id="osu_review_restart"');
  assert.match(closedText(a), /Manual restart required if prompted on node-a\./);
  assert.match(a, /<summary>Why, and what to do<\/summary>/);
  assert.match(words(a), /Some workloads have no other host to run on\. After the updates install, press Restart host…/);
  assert.equal((t.html().match(/class="ui-callout /g) || []).length, 0);
});

test("one host while the run can't start: the verdict is plain lines under the choice, the notice is the block", async () => {
  const t = await reviewed(preview([previewHost("node-a", { restart_refusal: REFUSAL, restart_reasons: REASONS })], { blocked: "An OS update is running" }));
  const html = t.html();
  assert.equal((html.match(/class="ui-callout /g) || []).length, 1, "only the block");
  const verdict = verdictOf(html);
  assert.ok(html.indexOf('id="osu_review_restart"') < html.indexOf('<div class="osu-verdict">'));
  assert.match(closedText(verdict), /Manual restart required if prompted on node-a\./);
  assert.match(verdict, /<summary>The 3 reasons, and what to do<\/summary>/);
  assert.match(button(html, "osu_review_go"), /\bdisabled\b/);
});

/* The first host of a run of several and how long the others wait for it (#1652). */
const SETTINGS = { schedule: { enabled: false, days: ["sun"], hour: 3 }, reboot: "when-needed", one_copy: false, manage: "ubuntu" };
const select = (html, id) => (html.match(new RegExp(`<select[^>]*id="${id}"[^>]*>([\\s\\S]*?)</select>`)) || ["", ""])[1];
const options = html => [...html.matchAll(/<option value="([^"]*)"([^>]*)>([^<]*)</g)].map(([, value, attrs, text]) => [value, /selected/.test(attrs), text]);

test("the settings offer a first host, never the leader's, and the wait before the other hosts", async () => {
  const t = await opened({ state: { canary_choices: ["node-b", "node-c"], settings: { ...SETTINGS, canary: "node-c", soak_h: 6 } } });
  assert.deepEqual(options(select(t.html(), "osu_canary")),
    [["", false, "Automatic (fewest apps)"], ["node-b", false, "node-b"], ["node-c", true, "node-c"]]);
  assert.deepEqual(options(select(t.html(), "osu_soak")),
    [["0", false, "No wait"], ["1", false, "1 h"], ["6", true, "6 h"], ["12", false, "12 h"], ["24", false, "24 h"], ["48", false, "48 h"]]);
  assert.match(t.html(), /<label for="osu_canary">First host/);
  assert.match(t.html(), /<label for="osu_soak">Wait before the other hosts/);
  assert.ok(t.reads.includes("/api/os-updates?choices=1"), "the settings ask for the hosts they may offer");
});

test("by default the settings say automatic and a day", async () => {
  const t = await opened({ state: { canary_choices: ["node-b"], settings: SETTINGS } });
  assert.deepEqual(options(select(t.html(), "osu_canary"))[0], ["", true, "Automatic (fewest apps)"]);
  assert.deepEqual(options(select(t.html(), "osu_soak")).find(o => o[1]), ["24", true, "24 h"]);
});

test("a saved first host that cannot go first now is still shown, and said", async () => {
  const t = await opened({ state: { canary_choices: ["node-b"], settings: { ...SETTINGS, canary: "node-a", soak_h: 24 } } });
  assert.deepEqual(options(select(t.html(), "osu_canary")).find(o => o[1]), ["node-a", true, "node-a (cannot go first now)"]);
});

test("saving sends the first host and the wait", async () => {
  const t = await opened({ state: { canary_choices: ["node-b", "node-c"], settings: SETTINGS } });
  Object.assign(t.fields, { "#osu_manage": { value: "homestead" }, "#osu_reboot": { value: "when-needed" }, "#osu_one_copy": { checked: false }, "#osu_host_data": { checked: false },
    "#osu_on": { checked: false }, "#osu_hour": { value: "3" }, "#osu_canary": { value: "node-b" }, "#osu_soak": { value: "12" } });
  await t.c.window.osUpdatesSave();
  assert.deepEqual([t.sent[0].canary, t.sent[0].soak_h], ["node-b", 12]);
});

test("no wait is shown as saved and sent as 0, not a day", async () => {
  const t = await opened({ state: { canary_choices: ["node-b"], settings: { ...SETTINGS, soak_h: 0 } } });
  assert.deepEqual(options(select(t.html(), "osu_soak")).find(o => o[1]), ["0", true, "No wait"]);
  Object.assign(t.fields, { "#osu_manage": { value: "homestead" }, "#osu_reboot": { value: "when-needed" }, "#osu_one_copy": { checked: false }, "#osu_host_data": { checked: false },
    "#osu_on": { checked: false }, "#osu_hour": { value: "3" }, "#osu_canary": { value: "" }, "#osu_soak": { value: "0" } });
  await t.c.window.osUpdatesSave();
  assert.strictEqual(t.sent[0].soak_h, 0);
});

const firstHost = (extra = {}) => ({ name: "node-b", chosen: "node-b", auto: "node-c", fallback: "", choices: ["node-b", "node-c"], ...extra });
const three = () => [previewHost("node-b"), previewHost("node-c"), previewHost("node-a", { homestead_here: true })];

test("the review of several hosts offers this run's first host, starting from the setting", async () => {
  const t = await reviewed(preview(three(), { first_host: firstHost(), soak_s: 6 * 3600 }));
  assert.deepEqual(options(select(t.html(), "osu_review_first")),
    [["", false, "Automatic (fewest apps): node-c"], ["node-b", true, "node-b"], ["node-c", false, "node-c"]]);
  assert.doesNotMatch(select(t.html(), "osu_review_first"), /node-a/, "the leader's host is never offered");
  t.fields["#osu_review_first"] = { value: "node-c" };
  await reviewGo(t);
  assert.equal(t.sent[0].canary, "node-c", "this run's own choice");
});

test("choosing another first host reorders the run as it would go", async () => {
  const t = await reviewed(preview(three(), { first_host: firstHost(), soak_s: 86400 }));
  assert.match(t.html(), /<b>node-b<\/b>, then <b>node-c<\/b>, then <b>node-a<\/b>/);
  t.fields["#osu_review_first"] = { value: "node-c" };
  t.fields["#osu_review_order"] = { innerHTML: "" };
  t.c.window.osUpdatesReviewFirst();
  assert.equal(t.fields["#osu_review_order"].innerHTML, "<b>node-c</b>, then <b>node-b</b>, then <b>node-a</b>");
  t.fields["#osu_review_first"] = { value: "" };
  t.c.window.osUpdatesReviewFirst();
  assert.equal(t.fields["#osu_review_order"].innerHTML, "<b>node-c</b>, then <b>node-b</b>, then <b>node-a</b>", "automatic: its host");
});

test("a saved first host that is not used: automatic is chosen, and the review says why", async () => {
  const fallback = "node-d, the first host in the settings, is not part of this update. node-c goes first instead.";
  const t = await reviewed(preview(three(), { first_host: firstHost({ name: "node-c", chosen: "node-d", fallback }), soak_s: 86400 }));
  assert.deepEqual(options(select(t.html(), "osu_review_first")).find(o => o[1]), ["", true, "Automatic (fewest apps): node-c"]);
  assert.ok(t.html().includes(fallback));
});

test("one host has no first host to choose, and sends none", async () => {
  const t = await reviewed(preview([previewHost("node-b")], { first_host: firstHost({ name: "", choices: [] }) }));
  assert.doesNotMatch(t.html(), /osu_review_first/);
  await reviewGo(t);
  assert.equal("canary" in t.sent[0], false);
});

test("continuing counts the stopped run's own wait", async () => {
  const t = await reviewed(preview(three()));
  const html = t.c.osUpdatesContinueHtml({ ...preview(three()), canary: "node-b", credit_s: 3600, soak_s: 6 * 3600, stopped: "" });
  assert.match(html, /watches it for 5 h more, as it has already run its updates for 1 h/);
  const day = t.c.osUpdatesContinueHtml({ ...preview(three()), canary: "node-b", credit_s: 0, stopped: "" });
  assert.match(day, /watches it for a day/, "a run saved before the wait could be chosen");
  const six = t.c.osUpdatesContinueHtml({ ...preview(three()), canary: "node-b", credit_s: 0, soak_s: 6 * 3600, stopped: "" });
  assert.match(six, /watches it for 6 h,/);
  const none = t.c.osUpdatesContinueHtml({ ...preview(three()), canary: "node-b", credit_s: 0, soak_s: 0, stopped: "" });
  assert.match(none, /checks it once more, and then/, "no wait is not read as a day");
  assert.doesNotMatch(none, /a day|already run its updates/);
});


/* #1696: one-copy restarts. The setting says what it covers; a host whose only
   hold is the one-copy question is asked about in its review, and a run that
   left hosts for it offers the two answers. */
const ONE_COPY = [{ kind: "one-copy-left", text: "2 volumes would have one healthy copy left, on another host, until this host is back.",
  count: 2, names: ["apps/uploads", "data/db-dumps"],
  clears: `They stay available. Allow this time, or turn on "${SETTING}" under Settings on the OS updates card.` }];
const asking = (node, extra = {}) => previewHost(node, { reboot: true, restart_refusal: "restarting leaves a volume with one healthy copy until the host is back: apps/uploads, data/db-dumps",
  restart_reasons: ONE_COPY, one_copy_ask: true, ...extra });

test("the setting is the one-copy restart, shown as saved and sent under its new name", async () => {
  const t = await opened({ state: { canary_choices: [], settings: { ...SETTINGS, one_copy: true } } });
  assert.match(t.html(), /<input type="checkbox" id="osu_one_copy" checked> Restart a host when every volume keeps a healthy copy on another host/);
  assert.doesNotMatch(t.html(), /only healthy copy there|osu_single/);
  Object.assign(t.fields, { "#osu_manage": { value: "homestead" }, "#osu_reboot": { value: "when-needed" }, "#osu_one_copy": { checked: true }, "#osu_host_data": { checked: false },
    "#osu_on": { checked: false }, "#osu_hour": { value: "3" }, "#osu_canary": { value: "" }, "#osu_soak": { value: "24" } });
  await t.c.window.osUpdatesSave();
  assert.equal(t.sent[0].one_copy, true);
  assert.equal("single_copy" in t.sent[0], false);
});

test("apps that keep data on the host have their own setting, off unless saved on (#1696)", async () => {
  const off = await opened({ state: { canary_choices: [], settings: SETTINGS } });
  assert.match(off.html(), /<input type="checkbox" id="osu_host_data" > Restart hosts with apps that keep data on the host/);
  const t = await opened({ state: { canary_choices: [], settings: { ...SETTINGS, host_data: true } } });
  assert.match(t.html(), /<input type="checkbox" id="osu_host_data" checked> Restart hosts with apps that keep data on the host/);
  Object.assign(t.fields, { "#osu_manage": { value: "homestead" }, "#osu_reboot": { value: "when-needed" }, "#osu_one_copy": { checked: false },
    "#osu_host_data": { checked: true }, "#osu_on": { checked: false }, "#osu_hour": { value: "3" }, "#osu_canary": { value: "" }, "#osu_soak": { value: "24" } });
  await t.c.window.osUpdatesSave();
  assert.deepEqual([t.sent[0].one_copy, t.sent[0].host_data], [false, true]);
});

test("a host held only by the one-copy question is asked about in its review, with where the setting is", async () => {
  const t = await reviewed(preview([asking("node-b"), previewHost("node-c")]));
  const html = t.html();
  assert.deepEqual(options(select(html, "osu_review_one_copy")),
    [["", true, "Leave it unrestarted"], ["once", false, "Allow this time"], ["always", false, "Always allow"]]);
  assert.match(words(html), /One-copy restarts Leave it unrestarted Allow this time Always allow/);
  assert.match(words(html), /Restarting node-b leaves volumes on one healthy copy until it is back\./);
  assert.match(words(html), /Allow it below\. The setting is under Settings on the OS updates card\./);
  assert.ok(html.indexOf('id="osu_review_restart"') < html.indexOf('id="osu_review_one_copy"'), "under After installing");
});

test("the answer is sent only when given, and never for a run that restarts nothing", async () => {
  for (const [answer, restart, want] of [["once", "when-needed", "once"], ["always", "when-needed", "always"], ["", "when-needed", undefined], ["once", "never", undefined]]) {
    const t = await reviewed(preview([asking("node-b")]));
    Object.assign(t.fields, { "#osu_review_go": { disabled: false, textContent: "" }, "#osu_review_restart": { value: restart },
      "#osu_review_one_copy": { value: answer } });
    await t.c.window.osUpdatesReviewedApply();
    assert.equal(t.sent[0].one_copy, want, `${answer} with ${restart}`);
  }
});

test("no question without a host to ask about, or with the setting on", async () => {
  for (const answer of [preview([previewHost("node-b")]), preview([asking("node-b")], { one_copy: true })]) {
    const t = await reviewed(answer);
    assert.doesNotMatch(t.html(), /osu_review_one_copy/);
  }
});

test("choosing Do not restart hides the question too", async () => {
  const t = await reviewed(preview([asking("node-b")]));
  const box = { hidden: false };
  t.fields[".osu-one-copy"] = box;
  t.fields["#osu_review_restart"] = { value: "never" };
  t.c.window.osUpdatesReviewRestart();
  assert.equal(box.hidden, true);
});

test("a run that left hosts for the question offers Allow this time and Always allow, each opening their review", async () => {
  const left = { id: "os-3", status: "succeeded", reason: "schedule", nodes: ["node-b", "node-c"], results: [
    { node: "node-b", ok: true, restart_needed: true, one_copy: ["apps/uploads"], note: "updates installed, but not restarted" },
    { node: "node-c", ok: true, note: "updates installed" }],
    message: "2 hosts done; 0 restarted; node-b needs a restart: allow one-copy restarts under Settings on the OS updates card, or restart it from Host actions" };
  const t = await opened({ state: { rollout: left }, previews: preview([asking("node-b")]) });
  const actions = t.html().split('id="osu_run"')[1];
  assert.match(actions, /onclick="osUpdatesAllowOneCopy\(&quot;once&quot;,\[&quot;node-b&quot;\]\)"[^>]*>Allow this time…/);
  assert.match(actions, /onclick="osUpdatesAllowOneCopy\(&quot;always&quot;,\[&quot;node-b&quot;\]\)"[^>]*>Always allow…/);
  assert.match(words(t.html()), /[Nn]ode-b needs a restart: allow one-copy restarts under Settings on the OS updates card/);
  await t.c.window.osUpdatesAllowOneCopy("always", ["node-b"]);
  assert.deepEqual(options(select(t.html(), "osu_review_one_copy")).find(o => o[1]), ["always", true, "Always allow"]);
  await t.c.window.osUpdatesReview(["node-b"]);
  assert.deepEqual(options(select(t.html(), "osu_review_one_copy")).find(o => o[1]), ["", true, "Leave it unrestarted"], "a plain review asks afresh");
  const none = await opened({ state: { rollout: { ...left, results: [left.results[1]] } } });
  assert.doesNotMatch(none.html(), /Allow this time/);
});

test("a host waiting for copies to rebuild says so, not 15 minutes", async () => {
  const t = await reviewed(preview([previewHost("node-a", { restart_refusal: "a copy is rebuilding: apps/uploads (40%)", restart_may_clear: true,
    restart_reasons: [{ kind: "rebuilding", text: "1 volume has a copy rebuilding.", count: 1, names: ["apps/uploads (40%)"],
      clears: "Homestead waits until the rebuild has finished, then checks again." }] })]));
  assert.match(words(t.html()), /A restart on node-a waits for copies to finish rebuilding\./);
  assert.doesNotMatch(t.html(), /15 minutes/);
});

test("beside the weekly window, Settings says a kernel update installs in it without a review of each run", async () => {
  // W2 item 1 (11-4), option A: the tested set is the review for scheduled runs, and the dialog says so.
  const t = await opened({ state: { settings: { schedule: { enabled: true, days: ["sun"], hour: 3 }, reboot: "when-needed", one_copy: false, manage: "homestead" } } });
  const windowFields = between(t.html(), 'id="osu_window"', 'id="osu_reboot"');
  assert.match(words(windowFields), /Kernel updates install in the window too, with no review of each run\. Under Validated only, only tested kernels install\./);
});

test("security review replaces a stale approval in place and never broadens or replays it", async () => {
  const offered = (token, names) => preview([previewHost("node-a", {
    updates:names.map(n=>pkg(n,true)), security:names.length,
  })], {security_only:true, review_token:token, restart_policy:"never"});
  const changed = offered("new", ["openssl","curl"]);
  const conflict = Object.assign(new Error("Expired"), {status:409, body:{preview:changed}});
  const t = setup({report:report(), previews:offered("old", ["openssl"]), start:body=>body.review_token==="old" ? conflict : null});
  await t.c.reviewSecurityUpdates();
  assert.match(t.html(), /Install security updates/);
  assert.doesNotMatch(t.html(), /osu_review_restart|osu_review_one_copy|storage preparation/);
  assert.ok(t.reads.includes("/api/os-updates/preview?node=node-a&scope=security"));
  t.fields["#osu_review_go"] = {disabled:false};
  await t.c.osUpdatesReviewedApply();
  assert.deepEqual(t.sent,[{nodes:["node-a"],scope:"security",restart:"never",review_token:"old"}]);
  assert.equal(t.reads.filter(url=>url.includes("preview")).length,1);
  assert.match(t.html(), /Packages changed on node-a/);
  assert.match(t.html(), /2 security updates/);
  assert.equal(t.toasts.length,0);
  await t.c.osUpdatesReviewedApply();
  assert.equal(t.sent[1].review_token,"new");
  assert.ok(t.steps.includes("job job-1"));
});

test("security reviews never substitute a full OS update or another host", async () => {
  for (const offer of [preview([previewHost("node-a")]), preview([previewHost("node-b")], {security_only:true})]) {
    const t = setup({report:report(),previews:offer});
    await t.c.reviewSecurityUpdates("node-a");
    assert.doesNotMatch(t.html(), /osu_review_go/);
    await t.c.osUpdatesReviewedApply();
    assert.equal(t.sent.length,0);
  }
});
