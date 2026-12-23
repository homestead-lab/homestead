// The sign-in history shows an address Cloudflare reported as that.
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");

function row(entry) {
  const ctx = { console, Date, Map, Set, Promise, document: { addEventListener() {} }, STATE: { q: "", data: {}, eventsTab: "signins" },
    esc: x => String(x), clusterAttr: () => "", fmtAgo: () => "5 h ago", fmtAt: () => "then", localTime: at => at.toISOString() };
  ctx.window = ctx;
  ctx.can = () => true;
  vm.createContext(ctx);
  require("./helpers/load-time")(ctx);
  for (const file of ["web/js/ui.js", "web/js/cron.js", "web/js/views-protect.js", ...require("./helpers/storage-source").files()]) {
    vm.runInContext(fs.readFileSync(file, "utf8"), ctx);
  }
  const entries = { at: 1, event: "signin", user: "alex", ok: true, detail: "", device: "Safari on iOS", ...entry };
  const matches = q => { ctx.STATE.q = q; return ctx.eventMatches(entries); };
  return { html: ctx.eventRowHtml(entries), matches };
}

test("a reported address stands beside the connection's own", () => {
  const { html, matches } = row({ ip: "203.0.113.24", peer: "198.51.100.7", via: "Cloudflare" });
  assert.match(html, /203\.0\.113\.24<\/span>.*Safari on iOS · reported by Cloudflare, connection from 198\.51\.100\.7/);
  assert.equal(matches("198.51.100.7"), true);
});

test("a row without one reads as before", () => {
  assert.match(row({ ip: "192.0.2.4", via: "" }).html, /<span class="dim xs">Safari on iOS<\/span>/);
  assert.match(row({ ip: "192.0.2.4", via: "Cloudflare" }).html, /Safari on iOS · via Cloudflare</);
});
