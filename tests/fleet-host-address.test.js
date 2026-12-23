"use strict";

/* A linked host's page names its cluster in its address (#1909): a reload,
   Back, Forward, a bookmark and a copied link give the same host, and a
   cluster that is not known or gives no answer never becomes this one. The
   app's own go, applyDeepLink and address code run here, over two clusters
   that each have a host named node-a and an app named web. */
const test = require("node:test"), assert = require("node:assert/strict");
const { at, onHost, settle, PAGE } = require("./helpers/linked-app");

const LINKED = "/nodes?node=node-a&cluster=branch";

test("a linked host's page opened by its address is that cluster's, whichever view is on", async () => {
  for (const all of [true, false]) {
    const t = at(LINKED, { all });
    await t.load();
    assert.deepEqual(t.drawn(), ["os-branch cluster-b"], "its own answer, and whose it is");
    assert.deepEqual(t.asked(), ["branch"]);
    assert.equal(await t.cordon(), "branch");
    assert.match(t.ctx.document.title, /node-a · cluster-b/);
    t.click(PAGE);
    assert.equal(await t.cordon(), "branch");
  }
});

test("without a cluster, or with this one's id, the host is this cluster's", async () => {
  for (const address of ["/nodes?node=node-a", "/nodes?node=node-a&cluster=home"]) {
    const t = at(address);
    await t.load();
    assert.deepEqual(t.drawn(), ["os-home "], address);
    assert.equal(await t.cordon(), "home");
  }
});

test("Back, a click on the title, Forward: the linked host's page acts on its own cluster (#1909)", async () => {
  const t = at("/nodes");
  t.run('VIEWS.nodes[1] = async () => { const page = fleetPage(); if (page) return nodePage(page.node); }');
  await t.load();
  t.clickRow("branch");
  t.ctx.nodeDetail("node-a");
  await settle();
  assert.equal(t.location.pathname + t.location.search, LINKED);
  assert.deepEqual(t.drawn(), ["os-branch cluster-b"]);
  await t.back();
  t.click(PAGE);
  assert.equal(await t.cordon(), "home", "the list is this cluster's");
  await t.forward();
  assert.deepEqual(t.drawn(), ["os-branch cluster-b"]);
  assert.equal(await t.cordon(), "branch");
  await t.back();
  assert.equal(await t.cordon(), "home", "and nothing stays held on the list");
});

test("Hardware on a linked host's row opens that host's Hardware, by its address", async () => {
  const t = at("/nodes");
  await t.load();
  t.clickRow("branch");
  t.ctx.openHostHardware("node-a");
  await settle();
  assert.deepEqual(Object.fromEntries(new URLSearchParams(t.location.search)), { node: "node-a", cluster: "branch", section: "hardware" });
  assert.equal(await t.cordon(), "branch");
});

test("a cluster that is not linked is said, and nothing is asked of or sent to this one", async () => {
  for (const address of ["/nodes?node=node-a&cluster=gone", "/nodes?node=node-a&cluster=", "/nodes?node=node-a&cluster=branch&cluster=home",
    `/nodes?node=node-a&cluster=${encodeURIComponent('"><img src=x onerror=alert(1)>')}`, "/nodes?node=node-a&cluster=gone&section=hostos&panel=restart", "/nodes?node=node-a&cluster=__proto__"]) {
    const t = at(address);
    t.unread();
    await t.load();
    const html = t.shown();
    assert.match(html, /The cluster in this address is not linked/, address);
    assert.match(html, /go\(&#39;nodes&#39;\)|go\('nodes'\)/, "with the way back");
    assert.doesNotMatch(html, /onerror|gone/, "what the address says is not shown");
    assert.deepEqual(t.drawn(), []);
    assert.deepEqual(t.sent.filter(s => s.bare !== "/api/fleet"), [], address);
    await assert.rejects(t.cordon(), /not linked/);
    assert.throws(() => t.ctx.fleetSocketUrl("wss://homestead.example.com/api/node/shell"), /not linked/);
    assert.deepEqual(t.sent, []);
  }
});

test("clusters that could not be read at the start are read again, and never taken as unlinked", async () => {
  const t = at(LINKED, { readable: false });
  t.unread();
  await t.load();
  assert.match(t.shown(), /The linked clusters could not be read/);
  assert.deepEqual(t.asked(), []);
  const later = at(LINKED);
  later.run("FLEET.view = null");
  await later.load();
  assert.deepEqual(later.asked(), ["branch"], "read again, the page opens");
  const gone = at(LINKED, { known: false });
  gone.unread();
  await gone.load();
  assert.match(gone.shown(), /is not linked/);
  assert.deepEqual(gone.asked(), []);
});

test("a cluster that gives no answer, or refuses, is named, and its host is not looked for here", async () => {
  for (const [refuse, words] of [[{ status: 502, error: "cluster-b did not answer", unreachable: true }, /cluster-b could not be reached[^]*did not answer/],
    [{ status: 403, error: "The viewer role cannot do this" }, /could not be read from cluster-b[^]*viewer role/]]) {
    const t = at(LINKED + "&section=hostos&panel=restart", { refuse });
    t.unread();
    await t.load();
    assert.match(t.shown(), words);
    assert.deepEqual([...new Set(t.sent.map(s => s.cluster))], ["branch"]);
    assert.deepEqual(t.sent.filter(s => s.bare !== "/api/node"), [], "and no dialog of the host opens");
  }
});

test("a refresh that fails leaves the linked host's page as it is", async () => {
  const t = at(LINKED);
  await t.load();
  const fetch = t.ctx.fetch;
  t.ctx.fetch = async (path, opts) => ({ ...await fetch(path, opts), ok: false, status: 502, json: async () => ({ error: "no answer", unreachable: true }) });
  t.shown();
  await assert.rejects(t.ctx.nodePage("node-a"), /no answer/);
  assert.equal(t.shown(), "");
});

test("a link to a host says whose it is, also outside its card and from a page relayed from another cluster", () => {
  const t = at("/nodes");
  t.run("STATE.view = 'nodes'; go = (view, options) => { window.__to = HomesteadRouter.urlFor(view, options.params); }");
  const to = code => { t.run(code); return t.run("window.__to"); };
  const row = id => ({ name: "node-a", status: "NotReady", site: { id, name: id, self: id === "home" } });
  t.ctx.__rows = [row("home"), row("branch")];
  const links = [...t.run("hostsSummary(__rows)").matchAll(/nodeDetail\([^)]*\)/g)].map(m => m[0].replace(/&quot;|&#39;/g, "'"));
  assert.deepEqual([...new Set(links.map(to))], ["/nodes?node=node-a", LINKED]);
  const relayed = at("/nodes", { via: "gateway" });
  relayed.run("STATE.view = 'nodes'; go = (view, options) => { window.__to = HomesteadRouter.urlFor(view, options.params); }; nodeDetail('node-a')");
  assert.equal(relayed.run("window.__to"), "/nodes?node=node-a&cluster=home", "a link copied there is not the other cluster's host");
});

test("this cluster's host, found from a linked host's page, opens as this cluster's", async () => {
  const t = at(LINKED);
  await t.load();
  t.run("searchHits = [{ open: { type: 'node', name: 'node-a' } }]");
  t.els["#modal"].classList.add("hidden");
  await t.ctx.searchOpen(0);
  await settle();
  assert.equal(t.location.search, "?node=node-a");
  assert.deepEqual(t.asked(), ["branch", "home"]);
});

test("what a dialog sends as it closes on Back or Forward goes to the cluster of the page left", async () => {
  const t = at("/nodes");
  const closes = () => t.run("closeModal = window.closeModal = () => { api('/api/files/release', { method: 'POST', body: '{}' }); }");
  await t.load();
  t.clickRow("branch");
  t.ctx.nodeDetail("node-a");
  await settle();
  closes();
  await t.back();
  assert.equal(t.sent.filter(s => s.bare === "/api/files/release")[0].cluster, "branch");
  t.sent.length = 0;
  await t.forward();
  assert.equal(t.sent.filter(s => s.bare === "/api/files/release")[0].cluster, "home");
});

test("the bell opened while a linked host's page loads stays this cluster's", async () => {
  const t = at(LINKED), loading = t.load();
  t.click({ closest: s => (s.split(", ").includes("#bell") ? {} : null) });
  await loading;
  assert.equal(await t.cordon(), "home");
  t.click(PAGE);
  assert.equal(await t.cordon(), "branch");
});

test("a dialog over a linked host's page keeps the page's address", async () => {
  const t = at(LINKED);
  await t.load();
  t.run("setModalRoute({ panel: 'logs', ns: 'lab', workload: 'web' }, 'web logs')");
  assert.equal(await t.cordon(), "branch");
  t.run("clearModalRoute()");
  assert.equal(t.location.search, "?node=node-a&cluster=branch");
});

test("an app's dialog in the address opens on its own cluster after a reload, or not at all", async () => {
  const opened = async address => {
    const t = at(address);
    t.run("wlEdit = (ns, name) => { window.__edit = fleetHeld() || 'home'; }");
    await t.load();
    return [t.run("window.__edit"), t.location.search];
  };
  const t = at("/containers");
  await t.load();
  t.clickRow("branch");
  t.run("setModalRoute({ panel: 'edit', ns: 'lab', workload: 'web' }, 'web')");
  const address = t.location.pathname + t.location.search;
  assert.match(address, /cluster=branch/);
  assert.equal((await opened(address))[0], "branch");
  assert.equal((await opened("/containers?panel=edit&ns=lab&workload=web"))[0], "home");
  assert.deepEqual(await opened("/containers?panel=edit&ns=lab&workload=web&cluster=gone"), [undefined, ""]);
  // An app that is not in the list: nothing opens, and no cluster is held for what comes next.
  const missing = at("/containers?panel=logs&ns=lab&workload=other&cluster=branch");
  await missing.load();
  assert.equal(missing.run("fleetHeld()"), "");
});

test("in the view of one cluster an address with a linked cluster's app or volume opens nothing, and says why", async () => {
  for (const address of ["/containers?panel=edit&ns=lab&workload=web&cluster=branch", "/containers?panel=logs&ns=lab&workload=web&cluster=branch"]) {
    const t = at(address, { all: false }), said = [];
    t.ctx.toast = words => said.push(words);
    t.run("wlEdit = wlLogs = () => { window.__edit = true; }");
    await t.load();
    assert.equal(t.run("window.__edit"), undefined, address);
    assert.match(said.join(), /on another cluster\. Choose All clusters/);
    assert.equal(t.run("fleetHeld()"), "");
    assert.equal(t.location.search, "");
  }
});

test("an address whose item is gone leaves the dialog a person opened meanwhile on its cluster", async () => {
  for (const end of ["", "&cluster=branch"]) {
    const t = at(`/containers?panel=logs&ns=lab&workload=gone${end}`);
    const loading = t.load();
    t.clickRow("branch");
    await loading;
    assert.equal(t.run("fleetHeld()"), "branch", end || "no cluster named");
  }
});

/* On Back the address changes first, and with it whose page is open. */
test("Drain host left with Back between its two requests drains the host it cordoned", async () => {
  const t = await onHost(), real = t.ctx.fetch;
  let answer;
  const wait = new Promise(resolve => { answer = resolve; });
  t.ctx.fetch = async (url, opts) => { const reply = await real(url, opts); if (url === "/api/node/cordon") await wait; return reply; };
  t.answers.branch["/api/node/drain"] = { evicted: [] };
  const running = t.ctx.doEvacuate("node-a");
  await settle();
  await t.back();
  answer();
  await running;
  assert.deepEqual(t.where("/api/node/drain"), ["branch"]);
});

test("an action started from an address whose cluster is not known sends nothing", async () => {
  const t = at("/nodes?node=node-a&cluster=gone");
  t.unread();
  await t.load();
  await assert.rejects(t.ctx.fleetAction()("/api/node/cordon", { method: "POST" }), /not linked/);
});
