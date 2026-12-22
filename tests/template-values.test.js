"use strict";
/* What a page puts into its HTML is escaped, or comes from a helper that
   returns HTML and says so in its name (...Html). helpers/template-values.js
   finds the values that are neither. LISTED holds the ones that were there when
   this check was written, each looked at, under the reason it is safe; a value
   put in at several places stands as ["value", places]. The list only gets
   shorter: a new value is escaped with esc() - or, when it is a number, put
   through Number() - and a case that has gone is taken off. A figure another
   cluster, a host's probe or an app can have written is never listed.
   An entry under "HTML already" is trusted as a whole: nothing here looks inside
   it. So each value in it has to be escaped where that HTML is made, also in a
   text without a tag of its own; who adds or changes one reads that code. */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");
const { spawnSync } = require("node:child_process");
const { isDemoFile } = require("./helpers/demo-source");

const CUT = 80;                                        // a listed value is its first 80 characters
const MOST_LISTED = 264;                               // places, over all reasons
const LISTED = [
  ["The page's own words: a fixed name, key, class or true/false that Homestead's own code chooses, never text from outside.", {
    "app-form.js": ["kind"],
    "core-charts.js": ["p.c"],
    "core.js": [["cls", 2]],
    "dashboard-custom.js": [["tag", 2]],
    "dashboard.js": [["item.id", 3], "w.description", ["widgets[item.id].title", 4]],
    "filemanager.js": ["pane.state"],
    "fleet.js": ["checked"],
    "host-os.js": ["k"],
    "host-ports.js": ["columns > each.className"],
    "insights.js": ["id", ["r.tone", 2]],
    "logos.js": [["field", 2], "onpick"],
    "longhorn-v2-upgrade.js": ["'Host' > className", "'Stage' > className"],
    "operations.js": ["\"Last request\" > className", "\"Now\" > className", "\"Resource\" > className"],
    "ui.js": [["cls", 2], "columns[i]?.className", ["kind", 2], "options > groups.each.tone", "shape", ["state", 2], "t", "tone(kind)"],
    "views-cluster.js": [["columns > each.className", 2]],
    "views-ipam.js": ["Object.keys(IPAM_CATEGORIES)", "Object.keys(IPAM_KIND_LABELS)", "f.level", ["k", 4]],
    "views-lifecycle-edit-pod.js": ["id", "value"],
    "views-lifecycle-import.js": ["value"],
    "views-network-reach.js": ["key"],
    "views-overview.js": ["label", "label.toUpperCase()"],
    "views-portal.js": ["key"],
    "views-resources.js": ["reveal"],
    "views-storage-flow.js": ["cls", "type"],
    "views-storage-volumes.js": ["what"],
    "views-vms.js": ["cls", "kind", "v"],
    "views-workloads-store.js": ["mode"],
    "vm-console.js": ["id"],
    "volume-picker.js": ["emptyLabel", "k", "unavailable"],
    "welcome.js": ["id", "r.id", "s"],
  }],
  ["HTML already, escaped where it is made: the function, the caller of the component or the page it was read back from.", {
    "core-modal.js": [["h", 3], "head.innerHTML"],
    "core-paint.js": ["snapshot"],
    "fleet.js": ["title"],
    "host-os.js": ["UI.dialog({shape:\"info\", body:schedulePreviewHtml(options)})"],
    "longhorn-v2-upgrade.js": ["view.input.details"],
    "onboard.js": ["section.innerHTML.replace(/<h4>[\\s\\S]*?<\\/h4>/, \"\")"],
    "ui.js": ["attrs", "body", "g.parts > each.0", "g.parts > each.1", "named", "note.innerHTML", "options > cancelHtml", "options > noticeHtml", "r.values > each",
      "rows > each.each", "spec.body", "spec.details"],
    "uptime.js": ["said"],
    "views-lifecycle-edit-pod.js": ["{ basics, hardware: access, environment, storage, placement: running, address, m"],
    "views-lifecycle-import.js": ["UI.dialog({ shape: \"review\", subject: { kind: kind === \"vm\" ? \"VM\" : kind === \"v",
      "api(\"/api/move/moves\").then(movesHtml, e => movesUnreadHtml(e.message))", ["b", 2], "host.innerHTML", ["t", 2]],
    "views-lifecycle-vms.js": ["startReview(review.capacity, { what: \"Creates\", kind: \"VM\", name: cfg.name, wher"],
    "views-overview.js": [["STATE.data.restartNotice", 2], ["actions", 2], "l", "nodeCordonWords(n, true)", "sections > each.2", "v"],
    "views-vms.js": ["UI.dialog({ shape: \"review\", subject: { kind: \"VM\", name: frozen.name, where: fr",
      "startReview(plan, { what, name: frozen.name, extra: `${downtime}${policy}${guest",
      "startReview(plan, { what: \"Saves\", kind: \"VM\", name: frozen.name, where: frozen."],
    "views-workloads-balance.js": ["[restarting ? `Changes the tier of ${and(count(restarting - sets, \"app\"), count("],
    "views-workloads-deploy.js": ["UI.dialog({ shape: \"review\", subject: joining ? { kind: \"App\", name: c.target_wo",
      "{ basics: ` ${DCFG.app_profile ? `<div class=\"app-profile ${esc(DCFG.app_profile"],
    "views-workloads-list.js": ["startReview(plan, { what: `Starts ${pods}`.trim(), name, where: ns, ackId: \"wl_c"],
    "views-workloads-store.js": ["storeMetric(app, mode)"],
    "views-workloads-updates.js": ["UI.dialog({ shape: \"watch\", subject: { name: items.length > 3 ? `${items.slice(0", ["review", 2], "rolloutMarkup(lastState)",
      "rolloutMarkup(s)"],
  }],
  ["A menu entry's handler, built by the function that makes the menu, with jsq() around every value.", {
    "details-panel.js": ["spec.actions(key) > each.run"],
    "ui.js": ["item.run", "p.run"],
    "views-workloads-details.js": ["workloadMenuItems(w, update, off) > each.run"],
    "views-workloads-list.js": ["workloadActionItems(w, update, off) > rest.each.run", "workloadMenuItems(w, update, off) > 0.run",
      "workloadMenuItems(w, update, off) > rest.each.run"],
    "welcome.js": ["a.run"],
  }],
  ["Cleaned another way first: held to a pattern, encoded, reduced to letters and digits, or drawn only through the custom widget's own filter.", {
    "auth.js": ["review", ["version", 2]],
    "dashboard-custom.js": ["String(source).slice(0,limit)"],
    "ui.js": [["id", 2]],
    "views-agents.js": ["url"],
    "views-ipam.js": ["ipNum(row.ip)"],
    "views-vms.js": ["uvmId(s.name)"],
  }],
  ["A count or a number the page works out itself, or words made from one.", {
    "compose.js": ["plural(plan.pods, \"planned pod\")", "plural(s.replicas, \"pod\")"],
    "core-modal.js": ["seq"],
    "cron.js": [["n", 2]],
    "dashboard.js": ["cells[i].column", ["item.height", 4], ["item.width", 2], "width"],
    "filemanager.js": [["FM.active", 2], ["index", 12]],
    "fleet.js": ["age"],
    "host-os.js": ["hosts"],
    "insights.js": ["s.active", "s.stopped", "settings.height"],
    "longhorn-v2-upgrade.js": ["timeout"],
    "schedule-week.js": ["n", "runs"],
    "timeline.js": ["counts[k]"],
    "ui.js": ["spec.steps.current"],
    "uptime.js": ["s.down", "s.slow", "s.up"],
    "views-cluster.js": ["all"],
    "views-ipam.js": ["s.used"],
    "views-lifecycle-edit-pod.js": ["index"],
    "views-lifecycle-import.js": [["i", 2]],
    "views-overview.js": [["id", 3]],
    "views-protect.js": ["h", ["n", 2], "trimHour(h)", "trimHour(slot.hour)"],
    "views-settings.js": [["n", 2]],
    "views-storage-allocation.js": ["w"],
    "views-storage-volume-details.js": ["count", ["gibText(st.avail_gb)", 2], "gibText(st.cap_gb)", ["label", 2]],
    "views-vms.js": ["d.index"],
    "views-workloads-balance.js": [["plan.max", 2]],
  }],
  ["A figure about this cluster, on a page that asks only this one, which Homestead's server makes with int(), round(), len(), sum() or a fixed number, or which Kubernetes only keeps as a number.", {
    "compose.js": ["n.baseline_gb", "n.upper_gb", "n.upper_percent", "s.pod_cpu_request_percent", "s.pod_memory_gb", "s.pod_request_gb"],
    "longhorn-v2-upgrade.js": ["r.v2_volumes", "u.timeout", "view.report.upgrade.timeout"],
    "platform.js": ["smb.shares"],
    "pwa.js": ["status.failures"],
    "troubleshooting.js": ["row.events"],
    "views-cluster.js": ["prep.excluded", "route.untested"],
    "views-expiry.js": ["d.critical_days", "d.warn_days"],
    "views-helm.js": ["h.revision", "r.revision"],
    "views-ipam.js": ["n.vlan", "row.scan.ports", "s.vlan", "subnet.vlan"],
    "views-lifecycle-images.js": ["d.distinct", "d.protected", "i.size_mb", "i.virtual_size_gb", "n.count", "n.total_gb", "pull.desired", "pull.ready",
      ["review.count", 2]],
    "views-lifecycle-import.js": ["[row.backups && `${row.backups} backup${row.backups === 1 ? \"\" : \"s\"}`, row.snap"],
    "views-network.js": ["data.summary.app_services", "data.summary.listeners", "data.summary.vips", "l.port", "ports.counts?.ports", "row.ready_endpoints"],
    "views-protect.js": ["b.count", "d.every_days", "store.port", ["store.size_gb", 2]],
    "views-settings.js": ["inv.system_hidden", "overview.nodes_ready", "overview.nodes_total", "pair.critical", "pair.warning", "r.spread_nodes", "s.files",
      "smart.pending_replace", "smart.reallocated_warning", "smart.uncorrectable_critical"],
    "views-stats.js": ["m.interval", "m.port", "m.sensors?.cluster", "m.sensors?.node"],
    "views-vms.js": ["vm.cores"],
  }],
];

const HELPER = path.join(__dirname, "helpers", "template-values.js");
const start = (flags, sources) => spawnSync(process.execPath, [...flags, HELPER], { input: JSON.stringify(sources), encoding: "utf8", maxBuffer: 64 * 1024 * 1024 });
/* What to say when the reader gave no answer. Its parser is inside Node, so a
   new Node can take it away (3), or the flag that reaches it (9). */
const nodeChanged = run => run.status === 3 ? run.stderr.trim()
  : run.status === 9 ? `Node changed, not the page: ${process.version} does not take the flags tests/template-values.test.js reads the pages with.` : "";
function look(sources) {
  const run = start(["--stack-size=4000", "--expose-internals"], sources);
  if (run.status !== 0) assert.fail(nodeChanged(run) || `the reader did not finish:\n${(run.stderr || String(run.error)).slice(0, 2000)}`);
  return JSON.parse(run.stdout);
}
const pages = () => fs.readdirSync("web/js").filter(f => f.endsWith(".js") && !isDemoFile(f)).sort()
  .map(file => ({ file, text: fs.readFileSync(`web/js/${file}`, "utf8") }));
let read;
const whole = () => read ??= look(pages());
const planted = text => look([{ file: "planted.js", text: `const esc = s => String(s).replace(/[&<>"']/g, c => MAP[c]);\n${text}` }]);
const keys = (file, value) => `${file}: ${value.slice(0, CUT)}`;
// The listed values with the number of places each is put in.
const listing = () => LISTED.flatMap(([, files]) => Object.entries(files).flatMap(([file, values]) => values.map(v => Array.isArray(v) ? [keys(file, v[0]), v[1]] : [keys(file, v), 1])));
// Every place of a value that has more places than the list gives it.
function unlisted(found, listed) {
  const places = Map.groupBy(found, f => keys(f.file, f.value));
  return [...places].filter(([key, at]) => at.length > (listed.get(key) || 0)).flatMap(([key, at]) =>
    at.map(f => `${f.file}:${f.line}: ${f.value}${listed.has(key) ? ` (${listed.get(key)} listed, ${at.length} here)` : ""}`));
}

test("every value put into HTML is escaped, comes from a ...Html helper, or is listed as safe", () => {
  const { templates, found } = whole();
  assert.ok(templates > 3000, `the check read the pages' templates (${templates})`);
  assert.deepEqual(unlisted(found, new Map(listing())), [], "escape it with esc(), put a number through Number(), or end the name of a helper that returns HTML in Html");
});

test("the list only gets shorter", () => {
  const now = Map.groupBy(whole().found, f => keys(f.file, f.value)), all = listing(), places = all.reduce((n, [, count]) => n + count, 0);
  assert.deepEqual(all.filter(([key, count]) => (now.get(key)?.length || 0) < count).map(([key, count]) => `${key} (${count} listed, ${now.get(key)?.length || 0} here)`), [],
    "this case has gone: take it off the list, or lower its number");
  assert.equal(new Set(all.map(([key]) => key)).size, all.length, "a case is listed once");
  assert.ok(places <= MOST_LISTED, `${places} places listed, at most ${MOST_LISTED}: fix the new case instead of listing it`);
  for (const [why] of LISTED) assert.ok(why.length > 40, "each reason says why it is safe");
});

test("no value is escaped twice", () => {
  assert.deepEqual(whole().twice.map(f => `${f.file}:${f.line}: ${f.value}`), [], "it is HTML already: put it in as it is, or give the plain text");
});

test("the check finds a value nobody escaped, however it gets there", () => {
  const cases = {
    "straight in": ["window.a = row => `<b>${row.name}</b>`;", "row.name"],
    "in an attribute": ["window.a = row => `<b title=\"${row.name}\">x</b>`;", "row.name"],
    "through a name": ["window.a = row => { const label = `${row.name} is up`; return `<b>${label}</b>`; };", "label"],
    "through a plain helper": ["const label = row => row.name || 'none';\nwindow.a = row => `<b>${label(row)}</b>`;", "label(row)"],
    "through a list": ["window.a = rows => `<ul>${rows.map(r => r.name).join(', ')}</ul>`;", "r.name"],
    "put into the page directly": ["window.a = (box, row) => { box.innerHTML = row.name; };", "row.name"],
    "joined to HTML": ["window.a = row => '<b>' + row.name + '</b>';", "row.name"],
    "as a helper's HTML": ["const nameHtml = row => row.name;", "row.name"],
    "in a field called size": ["window.a = row => `<b>${row.size}</b>`;", "row.size"],
    "checked as a number after its use": ["window.a = row => { const n = row.n; const h = `<b>${n}</b>`; if (typeof n !== 'number') return ''; return h; };", "n"],
    "checked as a number, and used either way": ["window.a = row => { const n = row.n; if (typeof n !== 'number') warn(); return `<b>${n}</b>`; };", "n"],
    "where another name is checked": ["window.a = row => { const n = row.n, m = row.m; if (typeof m !== 'number') return ''; return `<b>${n}</b>`; };", "n"],
    "a parameter set again after the check": ["window.a = (n, row) => { if (typeof n !== 'number') return ''; n = row.name; return `<b>${n}</b>`; };", "n"],
    "set again by a loop": ["window.a = (n, rows) => { if (typeof n !== 'number') return ''; for (n of rows) add(`<b>${n}</b>`); };", "n"],
    "declared empty and set after the check": ["let n;\nwindow.a = row => { if (typeof n !== 'number') return ''; n = row.name; return `<b>${n}</b>`; };", "n"],
    "set again after the check": ["window.a = row => { let n = row.n; if (typeof n !== 'number') return ''; n = row.name; return `<b>${n}</b>`; };", "n"],
    "with an escape that misses a quote": ["const e = s => String(s).replace(/[&<>\"]/g, c => MAP[c]);\nwindow.a = row => `<b>${e(row.name)}</b>`;", "e(row.name)"],
  };
  for (const [what, [text, value]] of Object.entries(cases))
    assert.ok(planted(text).found.some(f => f.value === value), `${what}: ${JSON.stringify(planted(text).found)}`);
});

test("the check reads the text given to a dialog and to a page", () => {
  for (const [call, plain] of [["modal('Title', row.name)", "modal"], ["childModal('Title', row.name)", "childModal"], ["paint(row.name)", "paint"],
    ["paintPart(box, row.name)", "paintPart"], ["window.modal('Title', row.name)", "modal"]]) {
    assert.ok(planted(`window.a = (box, row) => { ${call}; };`).found.some(f => f.value === "row.name"), call);
    assert.deepEqual(planted(`window.a = (box, row) => { ${call.replace(/row\.name/, "esc(row.name)")}; };`).found, [], `${plain} with the text escaped`);
  }
  assert.deepEqual(planted("window.a = row => { const paint = words => { document.title = words; }; paint(row.name); };").found, [], "a page's own function of that name");
});

test("a second place for a listed value is a new case", () => {
  const found = planted("window.a = row => `<b>${row.name}</b>`;\nwindow.b = row => `<i>${row.name}</i>`;").found, key = "planted.js: row.name";
  assert.equal(found.length, 2);
  assert.deepEqual(unlisted(found, new Map([[key, 2]])), []);
  assert.deepEqual(unlisted(found, new Map([[key, 1]])), ["planted.js:2: row.name (1 listed, 2 here)", "planted.js:3: row.name (1 listed, 2 here)"]);
});

test("a Node without the parser says that Node changed, in one sentence", () => {
  const without = start([], []), odd = start(["--no-such-flag-here"], []);
  assert.equal(without.status, 3, without.stderr);
  for (const run of [without, odd]) {
    assert.match(nodeChanged(run), /^Node changed, not the page: [^\n]+\.$/);
  }
  const { parserProblem } = require("./helpers/template-values");
  assert.match(parserProblem(() => () => ({ type: "Program", body: [] })), /^Node changed, not the page: [^\n]+ answers in another shape [^\n]+\.$/);
});

test("the check leaves an escaped value, a number and an ...Html helper alone", () => {
  for (const text of ["window.a = row => `<b>${esc(row.name)}</b>`;", "window.a = rows => `<b>${rows.length} of ${Number(rows[0].n)}</b>`;",
    "const nameHtml = row => `<i>${esc(row.name)}</i>`;\nwindow.a = row => `<b>${nameHtml(row)}</b>`;",
    "window.a = rows => `<ul>${rows.map(r => `<li>${esc(r.name)}</li>`).join('')}</ul>`;", "window.a = on => `<b class=\"${on ? 'ok' : 'bad'}\">x</b>`;",
    "window.a = row => { const n = row.n; if (typeof n !== 'number') return ''; return `<b>${n}</b>`; };",
    "window.a = n => { if (typeof n !== 'number') return ''; return `<b>${n}</b>`; };"])
    assert.deepEqual(planted(text).found, [], text);
});

test("the check finds a value escaped twice", () => {
  for (const text of ["const nameHtml = row => esc(row.name);\nwindow.a = row => `<b>${esc(nameHtml(row))}</b>`;",
    "window.a = row => { const label = row.name ? esc(row.name) : 'none'; return `<b>${esc(label)}</b>`; };"])
    assert.equal(planted(text).twice.length, 1, text);
  assert.deepEqual(planted("window.a = row => { const label = row.name || 'none'; return `<b>${esc(label)}</b>`; };").twice, []);
});

/* These helpers return HTML and were renamed to say so. A branch written before
   that merges cleanly and then calls a name that is not there, or a test of it
   looks for one. */
test("the helpers that return HTML are called by their ...Html names", () => {
  const names = ["imageShort", "imageTitle", "fmtWhen", "fmtNext", "upChip", "agentValue"], old = new RegExp(`\\b(${names.join("|")})\\b`, "g"), left = [];
  const files = ["web/js", "tests", "tests/helpers"].flatMap(dir => fs.readdirSync(dir).filter(f => f.endsWith(".js")).map(f => `${dir}/${f}`)).filter(f => f !== "tests/template-values.test.js");
  for (const file of files)
    fs.readFileSync(file, "utf8").split("\n").forEach((line, i) => { for (const [name] of line.matchAll(old)) left.push(`${file}:${i + 1}: ${name} is now ${name}Html`); });
  assert.deepEqual(left, []);
});
