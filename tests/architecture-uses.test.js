// The Architecture page's "uses" links: an app whose settings or ConfigMaps
// name another app's Service. The page never claims the list is complete.
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");

function load() {
  const ctx = { console, Date, Map, Set, Promise, document: { addEventListener() {} }, STATE: { data: {} },
    esc: x => String(x).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;"),
    tip: t => `<span class="tip">${t}</span>`,
    clusterAttr: () => "", fmtAgo: () => "5 h ago", localTime: at => at.toISOString() };
  ctx.window = ctx;
  vm.createContext(ctx);
  require("./helpers/load-time")(ctx);
  vm.runInContext(fs.readFileSync("web/js/ui.js", "utf8"), ctx);
  vm.runInContext(fs.readFileSync("web/js/cron.js", "utf8"), ctx);
  ctx.CRON = ctx.window.CRON || ctx.CRON;
  for (const file of ["web/js/views-protect.js", ...require("./helpers/storage-source").files()]) vm.runInContext(fs.readFileSync(file, "utf8"), ctx);
  return ctx;
}

test("uses links skip pairs already drawn as Starts after", () => {
  const c = load();
  const links = c.archUseLinks([{ id: "w:lab/a", after: [{ id: "w:lab/db", committed: true }], uses: [{ id: "w:lab/db" }, { id: "w:lab/mq" }] },
    { id: "w:lab/b" }]);
  assert.deepEqual(JSON.parse(JSON.stringify(links)), [["w:lab/a", "w:lab/mq", "uses"]]);
  assert.equal(c.archAppToApp("uses"), true);
  assert.equal(c.archAppToApp("starts-after"), true);
  assert.equal(c.archAppToApp("starts-after pending"), true);
  assert.equal(c.archAppToApp("mount"), false);
  assert.equal(c.archAppToApp("access"), false);
});

test("tracing an app lights the app it uses, and not that app's volumes", () => {
  const c = load();
  c.STATE.data.alinks = [["w:lab/a", "w:lab/mq", "uses"], ["w:lab/a", "v:x", "mount"], ["w:lab/mq", "v:y", "mount"]];
  const keep = c.archRelated("w:lab/a");
  assert.ok(keep.has("w:lab/mq") && keep.has("v:x"));
  assert.ok(!keep.has("v:y"));
  const back = c.archRelated("w:lab/mq");
  assert.ok(back.has("w:lab/a") && back.has("v:y"));
  assert.ok(!back.has("v:x"));
});

test("per cluster: ids are prefixed and the worst state wins", () => {
  const c = load();
  const cluster = (id, extra) => ({ site: { id }, workloads: [], volumes: [], nodes: [], vips: [], jobs: [], ...extra });
  const g = c.architectureData({ clusters: [
    cluster("a", { uses_state: "partial", workloads: [{ id: "w:lab/x", claims: [], uses: [{ id: "w:lab/y" }] }] }),
    cluster("b")] });
  assert.equal(g.workloads[0].uses[0].id, "w:a/lab/y");
  assert.equal(g.uses_state, "partial");
  assert.equal(c.architectureData({ clusters: [cluster("a"), cluster("b", { uses_state: "read" })] }).uses_state, "read",
    "a member that sends no state counts as read");
  assert.equal(c.architectureData({ clusters: [cluster("a", { uses_state: "partial" }), cluster("b", { uses_state: "unread" })] }).uses_state,
    "unread");
});

test("the legend says where links come from, and never that the list is complete", () => {
  const c = load();
  assert.match(c.archUsesLegend("read"), /uses: links found in settings and ConfigMaps/);
  assert.match(c.archUsesLegend("read"), /Secrets are not read, so a link kept in a Secret is not shown\./);
  assert.doesNotMatch(c.archUsesLegend("read"), /Some ConfigMaps could not be read/);
  assert.match(c.archUsesLegend("partial"), /Some ConfigMaps could not be read, so their links are not shown\./);
  assert.match(c.archUsesLegend("unread"), /uses: links could not be read/);
  assert.match(c.archUsesLegend("unread"), /Refresh to try again\./);
  for (const s of ["read", "partial", "unread"]) assert.doesNotMatch(c.archUsesLegend(s), /\b(all|every|complete)\b/i);
});

test("the card names what it uses that has no Starts after arrow", () => {
  const c = load();
  const ws = [{ id: "w:lab/a", name: "a", after: [{ id: "w:lab/db" }], uses: [{ id: "w:lab/db" }, { id: "w:lab/mq" }] },
    { id: "w:lab/db", name: "db" }, { id: "w:lab/mq", name: "mosquitto" }];
  assert.equal(c.archUsesText(ws[0], ws), "uses mosquitto");
  assert.equal(c.archUsesText(ws[1], ws), "");
  assert.equal(c.archUsesText({ id: "w:lab/z", uses: [{ id: "w:lab/gone" }] }, ws), "uses gone", "a card not drawn: its name");
});
