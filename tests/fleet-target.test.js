"use strict";

/* In the view of all clusters, an action taken on another cluster's row - or
   in a dialog or menu opened from it - goes to that cluster; anything done on
   the page itself afterwards goes to this one (#598). */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

// An element that knows which of the given selectors it sits inside.
function element(inside = [], extra = {}) {
  return { closest: selector => selector.split(",").map(s => s.trim()).some(s => inside.includes(s)) ? { dataset: extra.dataset || {} } : null,
    ...extra };
}

function setup() {
  let onClick = null;
  const modal = { classList: { contains: name => name === "hidden" ? !ctx.dialogOpen : false } };
  const ctx = { console, URLSearchParams, STATE: { view: "workloads", data: {} }, dialogOpen: false,
    document: { addEventListener(kind, fn) { if (kind === "click") onClick = fn; } },
    $: id => (id === "#modal" ? modal : null), toast() {}, esc: String, jsq: String, jsArg: String,
    localStorage: { getItem: () => null, setItem() {} }, location: { pathname: "/hosts", search: "", href: "https://h/hosts" } };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync("web/js/fleet.js", "utf8"), ctx);
  ctx.FLEET.view = { self: "home", linked: true, members: [] };
  const click = target => onClick({ target });
  const rowOf = cluster => element(["[data-cluster]", "#app", "#views"], { dataset: { cluster } });
  const save = () => ctx.fleetRoute("/api/settings", { method: "POST", headers: {} }).opts.headers?.["X-Homestead-Cluster"] || "";
  // The browser keeps href and search in step.
  const goTo = href => { ctx.location.href = href; ctx.location.search = new URL(href).search; };
  return { ctx, click, rowOf, save, goTo };
}

test("a row's cluster carries into the dialog opened from it", () => {
  const t = setup();
  t.click(t.rowOf("branch"));
  t.ctx.dialogOpen = true;
  t.click(element(["#modal", "#app"]));
  assert.equal(t.save(), "branch");
});

test("a confirmation, a row's menu or a suggestion list keeps the row's cluster", () => {
  const t = setup();
  t.click(t.rowOf("branch"));
  t.click(element([".askdlg"]));
  assert.equal(t.save(), "branch");
  t.click(element([".suggest-pop"]));
  assert.equal(t.save(), "branch");
  // The "…" menu is moved out of its row; it still belongs to that row.
  t.click(t.rowOf("home"));
  t.click(element([".actionmenu-portal"], { closest(selector) {
    if (selector.includes(".actionmenu-portal")) return { owner: t.rowOf("branch") };
    return null;
  } }));
  assert.equal(t.save(), "branch");
});

test("after a row on another cluster, the phone's bottom bar, search or a page button act here", () => {
  for (const place of ["#bottombar", "#searchwrap", "#views", "#crumb"]) {
    const t = setup();
    t.click(t.rowOf("branch"));
    t.click(element([place, "#app"]));
    assert.equal(t.save(), "", `a click in ${place} acts on this cluster`);
  }
});

test("moving to another page without a click (Back, a link) acts here", () => {
  const t = setup();
  t.click(t.rowOf("branch"));
  t.ctx.STATE.view = "settings";
  assert.equal(t.save(), "");
});

test("the sidebar and the cluster switch still act here, as before", () => {
  const t = setup();
  t.click(t.rowOf("branch"));
  t.click(element(["#nav", "#app"]));
  assert.equal(t.save(), "");
});

test("a page opened from another cluster's row - a host's own page - acts on that cluster", () => {
  const t = setup();
  t.ctx.STATE.view = "nodes";
  t.click(t.rowOf("branch"));                       // a host card on cluster B opens that host's page
  t.goTo("https://h/hosts?node=b1");  // same view, its own address
  t.click(element(["#views", "#app"]));             // Host actions, Terminal, a section tab
  assert.equal(t.save(), "branch");
  t.click(element(["#crumb", "#app"]));             // back to the list by the breadcrumb
  assert.equal(t.save(), "");
});

test("back on the list, a page button acts here again", () => {
  const t = setup();
  t.ctx.STATE.view = "nodes";
  t.click(t.rowOf("branch"));
  t.click(element(["#views", "#app"]));             // still the list: New, Balance hosts
  assert.equal(t.save(), "");
});

test("the job tray acts here, not on the last row's cluster", () => {
  const t = setup();
  t.click(t.rowOf("branch"));
  t.click(element(["#jobTray", "#app"]));
  assert.equal(t.save(), "");
});

test("an address rewritten on the same page is not another page: a button on it still acts here (#1905)", () => {
  // A search typed, changed or cleared rewrites the whole address, and so does closing Edit or Logs:
  // a filter, a hash or a trailing slash it held when the row was clicked may be gone.
  for (const [at, now] of [["https://h/volumes", "https://h/volumes?q=media"], ["https://h/volumes?q=me", "https://h/volumes?q=media"],
    ["https://h/volumes?q=media", "https://h/volumes"], ["https://h/containers?q=a&group=lab", "https://h/containers?group=lab"],
    ["https://h/containers?ns=lab&workload=web", "https://h/containers?q=a"], ["https://h/containers?ns=lab&workload=web", "https://h/containers"],
    ["https://h/volumes#card", "https://h/volumes?q=media"], ["https://h/volumes/", "https://h/volumes?q=media"],
    ["https://h/containers", "https://h/containers?panel=edit&ns=lab&workload=web"]]) {
    const t = setup();
    t.goTo(at);
    t.click(t.rowOf("branch"));
    t.goTo(now);
    t.click(element(["#views", "#app"]));
    assert.equal(t.save(), "", `${at}, then ${now}`);
  }
});

test("Enter on a search result ends the hold, as a click on it does (#1905)", async () => {
  const t = setup(), opened = [];
  t.ctx.STATE.view = "nodes";
  t.click(t.rowOf("branch"));
  t.goTo("https://h/hosts?node=b1");
  Object.assign(t.ctx, { searchHits: [{ open: { type: "node", name: "a1" } }], searchClose() {}, go() {}, nodeDetail: name => opened.push([name, t.save()]) });
  vm.runInContext(between(fs.readFileSync("web/js/app.js", "utf8"), "async function searchOpen(", "async function globalSearch("), t.ctx);
  await t.ctx.searchOpen(0);
  assert.deepEqual(opened, [["a1", ""]], "this cluster's host opens, held by no other");
  t.goTo("https://h/hosts?node=a1");
  t.click(element(["#views", "#app"]));
  assert.equal(t.save(), "");
});

test("Enter on a search result closes an open dialog before the hold ends (#1905)", async () => {
  // Closing the files of a linked volume's snapshot tells that cluster to remove its temporary copy.
  const t = setup(), closed = [];
  t.click(t.rowOf("branch"));
  t.ctx.dialogOpen = true;
  Object.assign(t.ctx, { searchHits: [{ open: { type: "page", view: "events" } }], searchClose() {}, go: view => closed.push(["go", view, t.save()]),
    closeModal: updateRoute => { closed.push(["closed", updateRoute, t.save()]); t.ctx.dialogOpen = false; } });
  vm.runInContext(between(fs.readFileSync("web/js/app.js", "utf8"), "async function searchOpen(", "async function globalSearch("), t.ctx);
  await t.ctx.searchOpen(0);
  assert.deepEqual(closed, [["closed", false, "branch"], ["go", "events", ""]]);
});

test("a search on another cluster's own page keeps that cluster (#1905)", () => {
  const t = setup();
  t.ctx.STATE.view = "nodes";
  t.click(t.rowOf("branch"));
  t.goTo("https://h/hosts?node=b1&q=disk");
  t.click(element(["#views", "#app"]));
  assert.equal(t.save(), "branch");
});
