"use strict";
// Deleting one backup (#TBD-backup-delete-checks): a review that says what is
// lost and asks for the name, instead of a yes/no on the name alone.
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const seen = require("./helpers/seen");
const src = fs.readFileSync("web/js/views-protect.js", "utf8");

const PLAN = { name: "backup-7f3a91", uid: "uid-7f3a91", volume: "pvc-demo-frigate", volume_exists: true, state: "Completed",
  created: "2026-12-01T02:30:00Z", restorable: true, restorable_left: 3, last_restorable: false, blockers: [] };
async function review(plan = PLAN) {
  const titles = [], posted = [], toasts = [], body = { innerHTML: "" };
  const confirm = { value: "" }, go = { disabled: true };
  const ctx = { document: { addEventListener() {} }, STATE: { data: {} }, setTimeout: () => 0, clearTimeout() {},
    esc: s => String(s ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;"),
    childModal: title => titles.push(title), modal: title => titles.push(title), closeModal() {}, modalBack() {}, lhBackupList() {},
    $: id => ({ "#mbody": body, "#bd_confirm": confirm, "#bd_go": go })[id] || null,
    tip: t => t, icon: () => "", jsArg: s => JSON.stringify(String(s)), fmtWhenHtml: s => `<span>${s}</span>`,
    toast: (text, kind) => toasts.push([text, kind]),
    api: async (path, opts) => { if (opts) { posted.push([path, JSON.parse(opts.body)]); return { ok: true }; } return plan; } };
  ctx.jsq = s => ctx.esc(ctx.jsArg(s)); ctx.window = ctx;
  vm.createContext(ctx); require("./helpers/load-ui")(ctx);
  vm.runInContext(src, ctx);
  await ctx.lhBackupDel(plan.name, plan.volume, "frigate-config");
  return { ctx, html: () => body.innerHTML, titles, posted, toasts, confirm, go };
}

test("Delete backup opens a review naming the volume and the restorable backups left", async () => {
  const r = await review();
  assert.deepEqual(r.titles, ["Delete backup"]);
  const words = seen(r.html());
  assert.match(words, /Volume frigate-config/);
  assert.match(r.html(), /data-tip="Longhorn volume pvc-demo-frigate"/);
  assert.match(r.html(), /onclick="modalBack\(\)">Back</, "Back returns to the backup list");
  assert.doesNotMatch(r.html(), /closeModal/);
  assert.match(words, /Restorable backups left 3/);
  assert.doesNotMatch(words, /last restorable backup/);
  assert.match(r.html(), /id="bd_confirm"/);
  assert.match(r.html(), /id="bd_go"[^>]*disabled/);
});

test("the last restorable backup is said in red, and a deleted volume's is the only copy left", async () => {
  let r = await review({ ...PLAN, restorable_left: 0, last_restorable: true });
  assert.match(r.html(), /ui-callout[^"]*bad[\s\S]*This is the last restorable backup of frigate-config/);
  r = await review({ ...PLAN, restorable_left: 0, last_restorable: true, volume_exists: false });
  assert.match(seen(r.html()), /frigate-config was deleted\. This backup is the only copy of its data left\./);
});

test("a backup a restore is reading cannot be deleted from the review", async () => {
  const r = await review({ ...PLAN, blockers: ["A restore into restored-data is still reading this backup."] });
  assert.match(seen(r.html()), /A restore into restored-data is still reading this backup\./);
  assert.doesNotMatch(r.html(), /bd_go|bd_confirm/);
});

test("the delete sends the reviewed backup's identity and the typed name, and only the exact name", async () => {
  const r = await review();
  r.confirm.value = "backup-7f3a9";
  await r.ctx.lhBackupDeleteGo();
  assert.deepEqual(r.posted, []);
  r.confirm.value = "backup-7f3a91";
  await r.ctx.lhBackupDeleteGo();
  assert.deepEqual(r.posted, [["/api/lh/backup/delete", { name: "backup-7f3a91", uid: "uid-7f3a91", confirmation: "backup-7f3a91" }]]);
  assert.deepEqual(r.toasts, [["Backup deleted", "ok"]]);
});

// Deleting a schedule says which volumes it leaves with no backup schedule.
async function deleteSchedule(name, jobs) {
  const asked = [];
  const ctx = { document: { addEventListener() {} }, setTimeout: () => 0, clearTimeout() {},
    STATE: { data: { lh: { jobs, volumes: [{ name: "pvc-a", pvc: "frigate-config" }, { name: "pvc-b", pvc: "paperless-data" },
      { name: "pvc-c", pvc: "notes" }] } } },
    esc: s => String(s ?? ""), $: () => null, tip: t => t, icon: () => "", jsArg: s => JSON.stringify(String(s)),
    ask: async text => { asked.push(text); return false; }, toast() {}, api: async () => ({}) };
  ctx.jsq = s => ctx.esc(ctx.jsArg(s)); ctx.window = ctx;
  vm.createContext(ctx); require("./helpers/load-ui")(ctx);
  vm.runInContext(src, ctx);
  await ctx.lhJobDel(name);
  return asked[0];
}

test("deleting a backup schedule names the volumes no other backup schedule covers", async () => {
  const text = await deleteSchedule("daily-backup", [
    { name: "daily-backup", task: "backup", volumes: ["pvc-a", "pvc-b", "pvc-c"] },
    { name: "weekly-backup", task: "backup", volumes: ["pvc-b"] },
    { name: "hourly-snapshot", task: "snapshot", volumes: ["pvc-a", "pvc-c"] }]);
  assert.match(text, /These volumes will have no backup schedule: frigate-config, notes\./);
  assert.doesNotMatch(text, /paperless-data/);
});

test("deleting a schedule that leaves every volume covered, or a snapshot schedule, adds nothing", async () => {
  for (const [name, jobs] of [
    ["daily-backup", [{ name: "daily-backup", task: "backup", volumes: ["pvc-a"] }, { name: "other", task: "backup-force-create", volumes: ["pvc-a"] }]],
    ["hourly-snapshot", [{ name: "hourly-snapshot", task: "snapshot", volumes: ["pvc-a"] }]]]) {
    assert.doesNotMatch(await deleteSchedule(name, jobs), /no backup schedule/);
  }
});

// Unhealthy lists volumes whose copies are in trouble, not every stopped app's
// volume: Longhorn reports a detached volume's robustness as unknown.
test("the Unhealthy filter leaves out a resting detached volume and keeps a faulted one", () => {
  const ctx = { document: { addEventListener() {} }, STATE: { data: {} }, esc: String, window: {} };
  ctx.window = ctx; vm.createContext(ctx); require("./helpers/load-ui")(ctx); vm.runInContext(src, ctx);
  const unhealthy = v => vm.runInContext("protectMatches", ctx)(v, { show: "unhealthy", group: "", q: "" });
  assert.equal(unhealthy({ state: "detached", robustness: "unknown" }), false);
  assert.equal(unhealthy({ state: "attached", robustness: "healthy" }), false);
  assert.equal(unhealthy({ state: "detached", robustness: "faulted" }), true);
  assert.equal(unhealthy({ state: "attached", robustness: "degraded" }), true);
  assert.equal(unhealthy({ state: "attached", robustness: "unknown" }), true);
});

// Backup and snapshot sizes are scaled like every other size, not raw MiB.
test("backup and snapshot sizes read as scaled sizes in Data protection and the volume panel", () => {
  const ctx = { document: { addEventListener() {} }, STATE: { data: {} }, esc: String, icon: () => "", jsq: JSON.stringify,
    actionBar: () => "" };
  ctx.window = ctx; vm.createContext(ctx); require("./helpers/load-ui")(ctx);
  for (const file of ["web/js/core-format.js", "web/js/metrics-utils.js"]) vm.runInContext(fs.readFileSync(file, "utf8"), ctx);
  vm.runInContext(src, ctx);
  vm.runInContext(fs.readFileSync("web/js/views-storage-volume-details.js", "utf8"), ctx);
  const backup = { name: "b-1", state: "Completed", size_mb: 512000, created: "2026-12-01T02:30:00Z", restorable: true };
  const snap = { name: "s-1", source: "user", ready: true, size_mb: 1536, created: "2026-12-01T02:30:00Z" };
  const table = vm.runInContext("backupTable", ctx)([backup], "pvc-a", "a");
  const timeline = vm.runInContext("snapshotTimeline", ctx)([snap], "pvc-a", "a");
  const list = vm.runInContext("volumeBackupList", ctx)([backup], "pvc-a", "a");
  for (const [html, want] of [[table, "500 GiB"], [timeline, "1.5 GiB"], [list, "500 GiB"]]) {
    assert.ok(seen(html).includes(want), seen(html));
    assert.doesNotMatch(html, /MiB/);
  }
});

// fmtWhenHtml() already gives HTML (a time with its UTC value on hover); escaping
// it again showed the span tag as text. These run the real fmtWhenHtml.
function realTimes() {
  const ctx = { document: { addEventListener() {} }, STATE: { data: {} }, HOVER_CARDS: {}, CRON: { describe: () => "Every day at 02:30" },
    esc: s => String(s ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;"),
    icon: () => "", tip: t => t, jsArg: s => JSON.stringify(String(s)), toast() {}, modal() {}, closeModal() {} };
  ctx.jsq = s => ctx.esc(ctx.jsArg(s)); ctx.window = ctx;
  vm.createContext(ctx); require("./helpers/load-ui")(ctx);
  for (const file of ["web/js/core-format.js", "web/js/views-protect.js", "web/js/views-protect-volumes.js"])
    vm.runInContext(fs.readFileSync(file, "utf8"), ctx);
  return ctx;
}

test("the backup hover card shows the last run as a time, not as markup", () => {
  const ctx = realTimes();
  ctx.STATE.data.lh = { volumes: [{ name: "pvc-a", pvc: "frigate-config", last_backup_at: "2026-12-01T02:30:00Z" }],
    jobs: [{ name: "daily-backup", task: "backup", cron: "30 2 * * *", retain: 7, volumes: ["pvc-a"], last_run: "2026-12-01T02:30:00Z" }],
    target: { url: "s3://bucket@region" } };
  const card = ctx.HOVER_CARDS["protect-backup"]("pvc-a");
  assert.doesNotMatch(card, /&lt;span/);
  assert.match(card, /<span data-tip="2026-12-01 02:30:00 UTC">/);
});

test("Restore into shows when the backup was taken as a time, not as markup", async () => {
  const ctx = realTimes(), body = { innerHTML: "" };
  ctx.$ = id => (id === "#mbody" ? body : null);
  ctx.api = async () => ({ app: { namespace: "lab", name: "frigate", kind: "Deployment", replicas: 1 }, claim: "frigate-config",
    mount: { volume: "config", containers: [] }, backup: "b-1", created: "2026-12-01T02:30:00Z", new_claim: "frigate-config-restore",
    storage_class: "longhorn-r2", storage_classes: ["longhorn-r2"], refused_classes: {}, size_gb: 20, minimum_size_gb: 20,
    check: "ready", keep_days: 7, managed: {}, notices: [], blockers: [], digest: "d", ready: true });
  await ctx.lhRestoreInto("b-1");
  assert.doesNotMatch(body.innerHTML, /&lt;span/);
  assert.match(body.innerHTML, /<span data-tip="2026-12-01 02:30:00 UTC">/);
});
