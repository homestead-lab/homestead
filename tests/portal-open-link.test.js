"use strict";
/* A portal link's Open button in its hover card opens the link as it is
   (deep sweep 21-F3): ?a=1&b=2 opened ?a=1&amp;b=2, because the address was
   escaped for HTML and then escaped again for the handler. */
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

// What a browser does to a double-quoted attribute value before running it.
const decode = s => s.replace(/&(amp|lt|gt|quot|#39);/g, (_, e) => ({ amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'" }[e]));
const URL_WITH_QUERY = "https://nas.example.com/admin?a=1&b=2";

function card(url) {
  const c = { window: {}, console, Map, Set, URL, document: { addEventListener() {} }, HOVER_CARDS: {} };
  vm.createContext(c);
  vm.runInContext(between(require("./helpers/core-source")(), null, "/* Put text on the clipboard.") + "; this.esc = esc; this.jsq = jsq; this.jsArg = jsArg;", c);
  require("./helpers/load-ui")(c);
  c.icon = () => ""; c.tip = t => t;
  c.link = { id: "a1", title: "NAS", url, note: "" };
  vm.runInContext("STATE.data.portal = { links: [link] }; STATE.data.portalStatus = {};", c);
  vm.runInContext(fs.readFileSync("web/js/views-portal.js", "utf8"), c);
  return c.HOVER_CARDS["portal-link"]("a1");
}
const opened = html => {
  const handler = html.match(/<button type="button" class="linkish" onclick="([^"]*)"/);
  assert.ok(handler, html);
  let got;
  new Function("window", decode(handler[1]))({ open: url => { got = url; } });
  return got;
};

test("the hover card's Open opens a link with & in its query unchanged", () => {
  assert.equal(opened(card(URL_WITH_QUERY)), URL_WITH_QUERY);
});

test("a link that is not http(s) still opens nothing", () => {
  assert.equal(opened(card("javascript:alert(1)")), "#");
});

test("an address that only looks like it stays on this site opens nothing", () => {
  const c = { window: {}, console, Map, Set, URL, document: { addEventListener() {} } };
  vm.createContext(c);
  vm.runInContext(between(require("./helpers/core-source")(), null, "/* Put text on the clipboard.") + "; this.safeUrl = safeUrl;", c);
  assert.equal(c.safeUrl("/settings"), "/settings");
  assert.equal(c.safeUrl("//evil.example"), "#");
  assert.equal(c.safeUrl("/\\evil.example"), "#");
  assert.equal(c.safeUrl("/\t/evil.example"), "#");
  assert.equal(c.safeUrl("/\n/evil.example"), "#");
});
