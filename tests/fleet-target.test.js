"use strict";

/* In the view of all clusters, an action taken on another cluster's row - or
   in a dialog or menu opened from it - goes to that cluster; anything done on
   the page itself afterwards goes to this one (#598). */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

// An element that knows which of the given selectors it sits inside. index.html has all of these in .main but the sidebar's.
function element(inside = [], extra = {}) {
  if (inside.some(s => ["#views", "#searchwrap", "#searchbtn", "#pagebar", "#phonePrimary", "#refresh", "#title", "#staleNotice", "#crumb", "#bell", "#bottombar"].includes(s))) inside = [...inside, ".main"];
  if (inside.includes("#nav")) inside = [...inside, ".side"];
  return { closest: selector => selector.split(",").map(s => s.trim()).some(s => inside.includes(s)) ? { dataset: extra.dataset || {} } : null,
    ...extra };
}

function setup() {
  let onClick = null;
  const modal = { classList: { contains: name => name === "hidden" ? !ctx.dialogOpen : false } };
  const ctx = { console, URLSearchParams, STATE: { view: "workloads", data: {} }, dialogOpen: false,
    document: { addEventListener(kind, fn) { if (kind === "click") onClick = fn; } },
    $: id => (id === "#modal" ? modal : null), toast() {}, esc: String, jsq: String, jsArg: String,
    localStorage: { getItem: () => null, setItem() {} }, location: { pathname: "/hosts", search: "", href: "https://h/nodes" } };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync("web/js/fleet.js", "utf8"), ctx);
  ctx.FLEET.view = { self: "home", linked: true, members: [{ id: "home", self: true, name: "cluster-a" }, { id: "branch", name: "cluster-b" }] };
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
  // The free addresses of an address field, and a download's link, which a script adds to the page and clicks.
  for (const place of [".ipam-pop", "a[download]"]) {
    t.click(element([place]));
    assert.equal(t.save(), "branch", place);
  }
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

/* What is put straight into the page's body is in no row, dialog or page, so
   a click in it would end the hold and the next save go to this cluster. */
test("whatever is added to the page's body is known to fleet.js", () => {
  const KNOWN = {
    "auth.js": [2, "", "a sentence and Reload or Sign in, which load the page again"], "config-backup.js": [1, "a[download]"], "core-modal.js": [1, ".askdlg"],
    "core-tooltips-sort.js": [2, "#uiTooltip", "", "the hover card, which takes its row's data-cluster (core-tooltips-sort.js)"], "core.js": [1, "", "a text field for copying, never clicked"],
    "dashboard.js": [1, "", "the widget being dragged, on a page with no rows"],
    "details-panel.js": [1, "", "the details panel names its item's cluster itself (data-cluster); its backdrop closes it"],
    "filemanager.js": [1, "a[download]"], "fleet.js": [1, ".fleet-menu"], "gitops.js": [1, "a[download]"], "ipam-picker.js": [1, ".ipam-pop"],
    "passthrough.js": [1, "a[download]"], "troubleshooting.js": [1, "a[download]"], "ui.js": [3, ".actionmenu-portal", ".suggest-pop", "", "Back to top"] };
  const fleet = fs.readFileSync("web/js/fleet.js", "utf8"), lists = [...fleet.matchAll(/^const FLEET_(?:FLOATING|ASIDE) = "(.*)";$/gm)].flatMap(m => m[1].split(", "));
  const found = {};
  for (const file of fs.readdirSync("web/js").filter(f => f.endsWith(".js") && !f.startsWith("demo"))) {
    const n = [...fs.readFileSync(`web/js/${file}`, "utf8").matchAll(/document\.body\.(?:append|appendChild|prepend|insertBefore|insertAdjacent\w+)\(/g)].length;
    if (n) found[file] = n;
  }
  assert.deepEqual(found, Object.fromEntries(Object.entries(KNOWN).map(([file, [n]]) => [file, n])),
    "say in fleet.js (FLEET_FLOATING or FLEET_ASIDE) whose cluster a click in the new element is about, then name it here");
  for (const [file, [, ...places]] of Object.entries(KNOWN)) for (const place of places.filter(p => /^\S+$/.test(p))) assert.ok(lists.includes(place), `${file}: ${place}`);
});

test("moving to another page without a click (Back, a link) acts here", () => {
  const t = setup();
  t.click(t.rowOf("branch"));
  t.ctx.fleetLetGo();  // every page change, in go() (fleet-host-address.test.js)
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
  t.goTo("https://h/nodes?node=b1&cluster=branch");  // same view, its own address
  t.click(element(["#views", "#app"]));             // Host actions, Terminal, a section tab
  assert.equal(t.save(), "branch");
  t.click(element(["#crumb", "#app"]));             // back to the list by the breadcrumb
  assert.equal(t.save(), "");
});

test("a linked host's page keeps its cluster for its buttons in the top bar, and after the sidebar or the menu was opened", () => {
  for (const [page, held] of [["https://h/nodes?node=b1&cluster=branch", "branch"], ["https://h/nodes", ""]]) {
    for (const place of ["#pagebar", "#phonePrimary", "#refresh", "#title", "#staleNotice", ".signin-lapsed", ".backtop", "#navscrim", "#uiCard"]) {
      const t = setup();
      t.ctx.STATE.view = "nodes";
      t.click(t.rowOf("branch"));
      t.goTo(page);
      t.click(element([place]));
      assert.equal(t.save(), held, `${place} at ${page}`);
    }
    for (const place of [".side", "#nav", "#bottombar", "#crumb", ".fleet-menu"]) {
      const t = setup();
      t.ctx.STATE.view = "nodes";
      t.click(t.rowOf("branch"));
      t.goTo(page);
      t.click(element([place]));
      assert.equal(t.save(), "", `${place} at ${page} is this cluster's`);
      t.click(element(["#views"]));
      assert.equal(t.save(), held, `the page's own button after ${place} at ${page}`);
    }
  }
});

test("a tapped notification is about this cluster, and a linked host's page under it keeps its own", () => {
  for (const [page, held] of [["https://h/nodes?node=b1&cluster=branch", "branch"], ["https://h/nodes", ""]]) {
    const t = setup();
    t.ctx.STATE.view = "nodes";
    t.click(t.rowOf("branch"));
    t.goTo(page);
    t.ctx.fleetHere();
    assert.equal(t.save(), "");
    t.click(element(["#views"]));
    assert.equal(t.save(), held, page);
  }
  assert.match(fs.readFileSync("web/js/pwa.js", "utf8"), /fleetHere\?\.\(\);\s*window\.openOperation\(event\.data\.href\)/);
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
  t.goTo("https://h/nodes?node=b1&cluster=branch");
  Object.assign(t.ctx, { searchHits: [{ open: { type: "node", name: "a1" } }], searchClose() {}, go() {}, nodeDetail: (name, fromRoute, cluster) => opened.push([name, t.ctx.fleetAddress(cluster)]) });
  vm.runInContext(between(fs.readFileSync("web/js/app.js", "utf8"), "async function searchOpen(", "async function globalSearch("), t.ctx);
  await t.ctx.searchOpen(0);
  assert.deepEqual(opened, [["a1", ""]], "this cluster's host opens, held by no other");
  t.goTo("https://h/nodes?node=a1");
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
  t.goTo("https://h/nodes?node=b1&cluster=branch&q=disk");
  t.click(element(["#views", "#app"]));
  assert.equal(t.save(), "branch");
});

test("a click in the search field on another cluster's host page keeps that cluster; on the list it does not (#1905)", () => {
  for (const [now, held] of [["https://h/nodes?node=b1&cluster=branch", "branch"], ["https://h/nodes", ""]]) for (const place of ["#searchwrap", "#searchbtn"]) {
    const t = setup();
    t.ctx.STATE.view = "nodes";
    t.click(t.rowOf("branch"));
    t.goTo(now);
    t.click(element([place, "#app"]));
    assert.equal(t.save(), held, `${place} at ${now}`);
  }
});
