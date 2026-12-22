"use strict";

/* A value put into an inline handler must reach the handler exactly as it
   was, whatever it holds: the browser decodes the attribute's entities first,
   then runs the handler as JavaScript. */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const between = require("./helpers/between");

const context = { window: {}, console, document: { addEventListener() {} } };
vm.createContext(context);
const core = require("./helpers/core-source")();
const { isDemoFile } = require("./helpers/demo-source");
vm.runInContext(between(core, null, "/* Put text on the clipboard.") + "; this.esc = esc; this.jsq = jsq; this.jsArg = jsArg;", context);

// What a browser does to a double-quoted attribute value before running it.
const decode = s => s.replace(/&(amp|lt|gt|quot|#39);/g, (_, e) => ({ amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'" }[e]));

const HOSTILE = ["plain", "o'brien", 'say "hi"', "');alert(1);//", '");alert(1);//', "back\\slash\\", "</script><img src=x onerror=alert(1)>",
  "line\nbreak", "&#39;already&quot;", "${`template`}", " sep"];

test("a value in an inline handler arrives unchanged", () => {
  for (const value of HOSTILE) {
    const attribute = `fn(${context.jsq(value)})`;
    assert.ok(!attribute.includes('"'), `the attribute cannot end early: ${attribute}`);
    let got;
    new Function("fn", decode(attribute))(v => { got = v; });
    assert.equal(got, value);
  }
});

test("handler text for UI.button is escaped once, by UI.button", () => {
  for (const value of HOSTILE) {
    const attribute = context.esc(`fn(${context.jsArg(value)})`);
    let got;
    new Function("fn", decode(attribute))(v => { got = v; });
    assert.equal(got, value);
  }
});

test("no inline handler puts a value inside a quoted string by hand", () => {
  const files = fs.readdirSync("web/js").filter(f => f.endsWith(".js") && !isDemoFile(f));
  const offenders = [];
  for (const file of files) {
    fs.readFileSync(`web/js/${file}`, "utf8").split("\n").forEach((line, n) => {
      // A value inside a quoted string in a handler: '...${value}...'.
      if ((/on[a-z]+="/.test(line) && /'[^'",()]*\$\{(?!jsq|jsArg)[^}]*\}[^'",()]*'/.test(line)) || /'\$\{esc\(/.test(line))
        offenders.push(`${file}:${n + 1}`);
    });
  }
  assert.deepEqual(offenders, [], "use jsq() (or jsArg() inside UI.button) for values in handlers");
});

/* The shared menus and action bars put a handler into onclick as given; a
   value passed through jsq() must still arrive unchanged - escaped once. */
test("actionBar and moreMenu pass a jsq() value through unchanged", () => {
  const ui = { ...context, icon: () => "", STATE: {} };
  vm.createContext(ui);
  vm.runInContext("var esc = this.esc, jsq = this.jsq, icon = this.icon;", ui);
  vm.runInContext(fs.readFileSync("web/js/ui.js", "utf8"), ui);
  for (const value of HOSTILE) {
    const item = { label: "Go", run: `fn(${ui.jsq(value)})` };
    for (const html of [ui.actionBar([item]), ui.actionBar([{ label: "a", run: "x()" }, { label: "b", run: "x()" }, item]), ui.moreMenu([item])]) {
      const attribute = html.match(/onclick="([^"]*fn\([^"]*)"/)[1];
      let got;
      new Function("fn", decode(attribute).replace("this.closest('details').open=false;", ""))(v => { got = v; });
      assert.equal(got, value, html);
    }
  }
});

/* Every page file's own short escape (diagrams.js has one, as it also runs on
   its own) takes the same five characters as esc(), so a value can stand in
   either kind of quotes. */
test("a page's own escape covers the same characters as esc()", () => {
  const found = [];
  for (const file of fs.readdirSync("web/js").filter(f => f.endsWith(".js") && !isDemoFile(f)))
    for (const [whole, set] of fs.readFileSync(`web/js/${file}`, "utf8").matchAll(/\.replace\(\/\[([^\]]*)\]\/g,\s*\w+\s*=>\s*\(\{[^}]*&amp;[^}]*\}/g)) {
      found.push(file);
      for (const c of `&<>"'`) assert.ok(set.includes(c) && whole.includes({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]), `${file}: ${c}`);
    }
  assert.ok(found.includes("diagrams.js"), "the check reads diagrams.js");
});
