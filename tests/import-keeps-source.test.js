"use strict";

/* A container import keeps what the container ran with on the source:
   its command and user (shown, not editable), and every mount it had. */
const test = require("node:test"), assert = require("node:assert/strict");
const vm = require("node:vm");

function lifecycle() {
  const shown = {};
  const ctx = { console, URLSearchParams, Map, Date, Promise, encodeURIComponent, Set,
    document: { addEventListener() {} }, STATE: { data: { importNamespaces: ["lab"] } },
    $: () => null, $$: () => [], esc: v => String(v ?? "").replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;"),
    toast() {}, icon: () => "", tip: () => "",
    modal: (title, html) => { shown.title = title; shown.html = html; },
    childModal: (title, html) => { shown.title = title; shown.html = html; }, defaultNamespace: () => "lab" };
  ctx.window = ctx; vm.createContext(ctx); require("./helpers/load-ui")(ctx);
  ctx.jsArg = s => JSON.stringify(String(s ?? "")); ctx.jsq = s => ctx.esc(ctx.jsArg(s));
  vm.runInContext(require("./helpers/lifecycle-source")(), ctx);
  Object.assign(ctx, { vipChoices: () => "", hardwareChoices: () => "", privilegeFields: () => "",
    nodeAddressesOnly: () => [], nodeAddressOption: () => "" });
  ctx.api = async path => path.startsWith("/api/deploy/options") ? { pvcs: [], storage_classes: ["longhorn-r2"] } : [];
  return { ctx, shown };
}

async function form(cfg) {
  const { ctx, shown } = lifecycle();
  try { await ctx.importSetup("unraid", "app", { image: "example/app:1", ...cfg }); } catch (e) { /* only the form matters here */ }
  return shown.html || "";
}

test("the source's command, working folder and user are shown and cannot be edited", async () => {
  const html = await form({ command: ["cloudflared"], args: ["tunnel", "run", "--token", "a b"],
    working_dir: "/srv", user: "99:100", run_as_user: 99, run_as_group: 100 });
  assert.match(html, /<label>Command<\/label><input[^>]*value="cloudflared tunnel run --token 'a b'"[^>]*disabled>/);
  assert.match(html, /<label>Working folder<\/label><input[^>]*value="\/srv"[^>]*disabled>/);
  assert.match(html, /<label>Runs as user<\/label><input[^>]*value="99:100"[^>]*disabled>/);
  assert.match(html, /copied from the source and cannot be changed here/);
});

test("a user name is named as not carried over", async () => {
  const html = await form({ user: "nobody", run_as_user: null });
  assert.match(html, /runs it as nobody, a user name\. Only numeric users carry over/);
  assert.doesNotMatch(html, /Runs as user/);
});

test("a container that sets nothing shows no command section", async () => {
  assert.doesNotMatch(await form({}), /Command and user/);
});

test("the import sends the command and numeric user exactly as read", () => {
  const { ctx } = lifecycle();
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.importRunSettings({ command: ["cloudflared"], args: ["tunnel", "run"],
    working_dir: "/srv", user: "99:100", run_as_user: 99, run_as_group: 100 }))),
    { command: ["cloudflared"], args: ["tunnel", "run"], working_dir: "/srv", run_as_user: 99, run_as_group: 100 });
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.importRunSettings({ command: [], args: [], working_dir: "", user: "nobody",
    run_as_user: null, run_as_group: null }))), {});
});

test("one host folder mounted at two container paths keeps both rows", () => {
  const { ctx } = lifecycle();
  const rows = ctx.importMappingRows({ remote_path: "/mnt/user/appdata/arr", mount_path: "/config", mounts: [
    { source: "/mnt/user/appdata/arr", path: "/config", type: "bind" },
    { source: "/mnt/user/media", path: "/media", type: "bind" },
    { source: "/mnt/user/media", path: "/data", type: "bind" }] }, { base_path: "/mnt/user/appdata" });
  assert.deepEqual(rows.map(row => `${row.remote_path} ${row.mount_path}`),
    ["/mnt/user/appdata/arr /config", "/mnt/user/media /media", "/mnt/user/media /data"]);
});

/* A small stand-in for the Storage step's rows: each row answers $(".class", row). */
function storageStep(maps, volumes) {
  const field = value => ({ value, checked: true, placeholder: "", textContent: "", innerHTML: "", disabled: false,
    classList: { toggle() {} } });
  const row = (fields, dataset = {}) => ({ dataset, fields: Object.fromEntries(Object.entries(fields).map(([k, v]) => [k, field(v)])) });
  const mapRows = maps.map(map => row({ ".imm-remote": map.remote, ".imm-mount": map.mount, ".imm-folder": "",
    ".imm-pvc": map.pvc || "", ".imm-mode": map.mode || "copy", ".imm-size": "" }, map.file ? { file: "1" } : {}));
  const volumeRows = volumes.map(volume => row({ ".imv-name": volume.name, ".imv-kind": "new",
    ".imv-size": "10", ".imv-class": "" }));
  const { ctx } = lifecycle();
  Object.assign(ctx, {
    setTimeout: () => 0, bytesText: n => `${n} B`,
    $: (selector, root) => root ? root.fields[selector] || null : null,
    $$: selector => selector === "#im_maps .im-map" ? mapRows : selector === "#im_volumes .im-volume" ? volumeRows : [] });
  return { ctx, mapRows, volumeRows };
}

test("the form sends a single-file row as a file", () => {
  const { ctx } = storageStep([{ remote: "/mnt/user/appdata/app", mount: "/config", pvc: "app-appdata" },
    { remote: "/mnt/user/appdata/app/config.yml", mount: "/app/config.yml", pvc: "app-appdata", file: true }], []);
  assert.deepEqual(ctx.importMappings().map(row => [row.mount_path, !!row.file]),
    [["/config", false], ["/app/config.yml", true]]);
});

test("a folder mounted at two paths is sized once for its volume", async () => {
  const gib = 1024 ** 3;
  const { ctx, volumeRows } = storageStep([
    { remote: "/mnt/user/media", mount: "/media", pvc: "app-media" },
    { remote: "/mnt/user/media", mount: "/data", pvc: "app-media" }], [{ name: "app-media" }]);
  ctx.api = async () => ({ paths: [{ path: "/mnt/user/media", measured: true, bytes: 100 * gib, exists: true }],
    total_bytes: 100 * gib, complete: true, missing: [] });
  await ctx.imMeasure("unraid");
  assert.equal(volumeRows[0].fields[".imv-size"].value, Math.round(100 * 1.25) + 1, "126 GiB, not 251");
});

test("the capacity check counts a folder mounted at two paths once", () => {
  const { ctx } = lifecycle();
  const rows = [{ remote_path: "/mnt/user/media", mount_path: "/media", bytes: 4, copy: true },
    { remote_path: "/mnt/user/media", mount_path: "/data", bytes: 4, copy: true },
    { remote_path: "/mnt/user/other", mount_path: "/other", bytes: 2, copy: true }];
  assert.equal(ctx.importOncePerFolder(rows).reduce((sum, row) => sum + row.bytes, 0), 6);
});

test("a single-file mount is offered as a file to copy or leave out, never to mount empty", () => {
  const { ctx } = lifecycle();
  const rows = ctx.importMappingRows({ mounts: [
    { source: "/mnt/user/appdata/app", path: "/config", type: "bind", file: false },
    { source: "/mnt/user/appdata/app/config.yml", path: "/app/config.yml", type: "bind", file: true }] },
    { base_path: "/mnt/user/appdata" });
  assert.deepEqual(rows.map(row => [row.mount_path, !!row.file, row.include]),
    [["/config", false, true], ["/app/config.yml", true, true]]);
  const file = ctx.importMappingRow(rows[1]), folder = ctx.importMappingRow(rows[0]);
  assert.match(file, /data-file="1"/);
  assert.match(file, /Source file on the host/);
  assert.doesNotMatch(file, /Mount empty/);
  assert.match(folder, /Mount empty/);
  assert.doesNotMatch(folder, /data-file/);
});
