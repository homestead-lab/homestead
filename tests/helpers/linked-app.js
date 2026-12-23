"use strict";

/* The app at an address, with its own navigation (go, applyDeepLink, Back and
   Forward), over the two linked clusters of linked-world.js. Each has a host
   named node-a and an app named web (#1909). */
const fs = require("node:fs");
const between = require("./between");
const { linkedWorld, settle } = require("./linked-world");

const appjs = fs.readFileSync("web/js/app.js", "utf8");
const APP = between(appjs, "const FILTERABLE_VIEWS", "/* A page load still running") + between(appjs, "async function searchOpen(", "async function globalSearch(")
  + 'window.addEventListener("popstate"' + between(appjs, 'window.addEventListener("popstate"', "function openNav()").slice('window.addEventListener("popstate"'.length);
const answers = whose => ({ "/api/node": { name: "node-a", status: "Ready", roles: ["worker"], schedulable: true, workloads: [], vms: 0, disks: [], pods_wl: 0, pods_sys: 0, info: {}, conditions: [], os: `os-${whose}` },
  "/api/hardware/features": [], "/api/workloads": [{ ns: "lab", name: "web", images: [] }], "/api/nodes": [{ name: "node-a", status: "Ready", roles: [], disks: [], workloads: [] }] });

/* The app at an address, as after a reload. all: the view of all clusters. member: what the linked cluster's answer to /api/node is. */
function at(address, { all = true, refuse = null, known = true, readable = true, via = "" } = {}) {
  const t = linkedWorld("dash", { home: answers("home"), branch: answers("branch") }, { all, ids: ["nodePage", "crumb", "fleetSlot"] });
  const entries = [], handlers = {};
  let now = -1;
  const move = url => { const u = new URL(url, "https://homestead.example.com"); Object.assign(t.location, { href: u.href, pathname: u.pathname, search: u.search, hash: u.hash }); };
  const put = url => { entries[now] = new URL(url, t.location.href).href; move(entries[now]); };
  t.ctx.history = { state: null, pushState(s, _, url) { entries.length = ++now; put(url); }, replaceState(s, _, url) { put(url); } };
  t.ctx.addEventListener = (kind, fn) => { handlers[kind] = fn; };
  t.ctx.history.pushState(null, "", address);
  t.run(`var networkFilterTimer, searchHits = []; var searchClose = () => {}, closeNav = () => {}, staleRefreshReset = () => {}, pagePlaceholder = () => {}, resetPaint = () => {}, highlightInPage = () => {};
    window.closeDetails = null; window.setupNavigation = null; STATE.q = ""; window.scrollPageTop = () => {}; loadHardwareFeatures = async () => [];
    var shown = [], drawn = []; nodePageDraw = n => { drawn.push(n.os + " " + (window.fleetPageTag?.() || "").replace(/<[^>]+>/g, "")); };
    paint = html => shown.push(html); VIEWS.dash = ["", async () => {}, true]; VIEWS.workloads[1] = async () => {}; ${APP}`);
  const real = t.ctx.fetch, members = t.run("FLEET.view");
  if (via) members.via_id = via;
  t.answers.home["/api/fleet"] = members;
  if (!known) t.answers.home["/api/fleet"] = { ...members, members: members.members.filter(m => m.self) };
  if (!known || !readable) t.run("FLEET.view = null");
  t.ctx.fetch = async (path, opts) => {
    const answer = await real(path, opts), bad = body => ({ ...answer, ok: false, status: body.status, json: async () => body });
    if (!readable && path === "/api/fleet") return bad({ status: 502, error: "no answer" });
    return refuse && path.startsWith("/api/node?") ? bad(refuse) : answer;
  };
  const nodes = t.els["#nodePage"];
  const load = async () => { t.ctx.document.title = ""; t.run('go(HomesteadRouter.resolve(location.pathname).view, { history: false, fromLocation: true })'); await settle(); };
  const step = async by => { now += by; move(entries[now]); handlers.popstate({}); await settle(); };
  return { ...t, entries, load, back: () => step(-1), forward: () => step(1), drawn: () => [...t.run("drawn.splice(0)")], shown: () => t.run("shown.splice(0).join('')"),
    unread() { delete t.els["#nodePage"]; }, nodes, asked: () => t.where("/api/node"), cordon: async () => { t.sent.length = 0; await t.ctx.api("/api/node/cordon", { method: "POST", body: "{}" }); return t.sent.map(s => s.cluster).join(); } };
}
/* A click on something of the page that is in no row: its title, say. */
const PAGE = { closest: s => (s.split(", ").includes(".main") ? {} : null) };
/* The linked cluster's host page, opened from its row. */
const onHost = async () => {
  const t = at("/nodes");
  await t.load();
  t.clickRow("branch");
  t.ctx.nodeDetail("node-a");
  await settle();
  t.sent.length = 0;
  return t;
};

module.exports = { at, onHost, settle, PAGE };
