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
