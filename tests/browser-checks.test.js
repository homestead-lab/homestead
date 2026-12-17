"use strict";

/* The browser checks run against whatever demo server HOMESTEAD_URL names,
   and each one is run somewhere, so none drifts from the UI unnoticed. */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");

const read = file => fs.readFileSync(file, "utf8");
const checks = fs.readdirSync("scripts").filter(f => /^(check|audit)_.*\.mjs$/.test(f)).map(f => `scripts/${f}`)
  .concat(fs.readdirSync("tests/integration").filter(f => f.endsWith(".mjs")).map(f => `tests/integration/${f}`));

test("ci_ui_checks.sh keeps a HOMESTEAD_URL that is already set", () => {
  assert.match(read("scripts/ci_ui_checks.sh"), /^export HOMESTEAD_URL="\$\{HOMESTEAD_URL:-http:\/\/127\.0\.0\.1:4173\}"$/m);
});

test("every Playwright install names one version, 1.63 or later", () => {
  // Before 1.63 (Chromium 153) a garbage collection could lose a settled
  // page.evaluate answer, which read as "Execution context was destroyed"
  // (tests/integration/evaluate-survives-gc.mjs). The CI cache key must follow.
  const places = [...fs.readdirSync(".github/workflows").map(f => `.github/workflows/${f}`), "scripts/ci_install_browser.sh", "CONTRIBUTING.md", "Dockerfile",
    ...fs.readdirSync("docs").filter(f => f.endsWith(".md")).map(f => `docs/${f}`)];
  const pins = places.flatMap(file => [...read(file).matchAll(/playwright(?:[@-]|:v)(\d+\.\d+\.\d+)/g)].map(m => `${file}: ${m[1]}`));
  const count = file => pins.filter(pin => pin.startsWith(`${file}: `)).length;
  // The two browser cache keys in ci.yml, the one install every job shares (scripts/ci_install_browser.sh), and the contributors' guide.
  assert.deepEqual([".github/workflows/ci.yml", ".github/workflows/demo.yml", ".github/workflows/release.yml", "scripts/ci_install_browser.sh", "CONTRIBUTING.md"].map(count),
    [2, 0, 0, 1, 1], pins.join("\n"));
  const unpinned = places.flatMap(file => read(file).split("\n").filter(line => /npm (install|i) .*\bplaywright\b(?![@-])/.test(line)).map(line => `${file}: ${line.trim()}`));
  assert.deepEqual(unpinned, [], "every install names its version");
  const versions = new Set(pins.map(pin => pin.split(": ")[1]));
  assert.equal(versions.size, 1, pins.join("\n"));
  const [major, minor] = [...versions][0].split(".").map(Number);
  assert.ok(major > 1 || minor >= 63, `Playwright ${[...versions][0]} loses evaluate answers to garbage collection`);
});

test("every browser check opens the demo at HOMESTEAD_URL", () => {
  const fixed = checks.filter(file => /goto\(\s*["'`]http:\/\/127\.0\.0\.1:\d+/.test(read(file)));
  assert.deepEqual(fixed, [], "read process.env.HOMESTEAD_URL, with the old address as the fallback");
});

test("no check acts on the app before its first page is open", () => {
  // The gate hides before afterAuth's first reads; the first page's go() then
  // closes any dialog a check has opened and abandons its reads (#891).
  // openAuditPage (scripts/audit_ready.mjs) waits for that page instead.
  // edit-after-first-page.mjs keeps the old wait on purpose, to show the race.
  // It catches the one-line waitForFunction shape every check used; a locator
  // wait on the gate (mobile-signin.mjs, which tests sign-in itself) passes.
  const early = checks.filter(file => file !== "tests/integration/edit-after-first-page.mjs")
    .filter(file => /waitForFunction\([^\n]*#gate['"]\)\??\.classList\.contains\(\s*['"]hidden/.test(read(file)));
  assert.deepEqual(early, [], "open the app with openAuditPage from scripts/audit_ready.mjs");
});

test("every check script is run by CI, a release, or another check", () => {
  const runners = ["scripts/ci_ui_checks.sh", ...fs.readdirSync(".github/workflows").map(f => `.github/workflows/${f}`)]
    .concat(checks).map(file => [file, read(file)]);
  const orphans = checks.filter(file => file.startsWith("scripts/check_")).filter(file =>
    !runners.some(([other, text]) => other !== file && text.includes(path.basename(file))));
  assert.deepEqual(orphans, []);
});

test("a dialog audit that sets its own jobs also owns them against the jobs poll", () => {
  // STATE.data.operations alone is swapped for the demo's jobs by the next poll
  // tick (#892, #934): the entry must set window.__demoOps too, which the demo
  // answers every jobs read from, and each entry starts with it reset.
  const source = read("scripts/audit_dialogs.mjs");
  const racing = source.split("\n").filter(line => /^\s*\["[^"]+",/.test(line) && /STATE\.data\.operations\s*=/.test(line) && !/window\.__demoOps\s*=/.test(line))
    .map(line => line.match(/\["([^"]+)"/)[1]);
  assert.deepEqual(racing, [], "write STATE.data.operations=window.__demoOps=[...]");
  assert.match(source, /for \(const \[name, view, \.\.\.steps\] of items\) \{\n\s*await page\.evaluate\(\(\) => \{[^\n]*delete window\.__demoOps;/,
    "each entry starts from the demo's own jobs");
});

test("the whole-dialog screenshot style lives in scripts/audit_ready.mjs only", () => {
  const copies = checks.filter(file => file !== "scripts/audit_ready.mjs" && /\.modalbox\s*\{\s*max-height\s*:\s*none/.test(read(file)));
  assert.deepEqual(copies, [], "use captureDialog");
});

test("every group in ci_ui_checks.sh is a CI matrix entry, and no check runs twice", () => {
  // Groups are balanced by moving checks between them (the 14 Dec balance): a
  // check left in two groups would run twice, and a group missing from the
  // matrix would never run.
  const script = read("scripts/ci_ui_checks.sh");
  const groups = [...script.matchAll(/^  ([a-z0-9|-]+)\)$/gm)].flatMap(m => m[1].split("|"));
  const matrix = read(".github/workflows/ci.yml").match(/group: \[([^\]]+)\]/)[1].split(",").map(g => g.trim());
  assert.deepEqual([...groups].sort(), [...matrix].sort());
  const runs = [...script.matchAll(/\bnode ((?:scripts|tests\/integration)\/[\w.-]+\.mjs)/g)].map(m => m[1]);
  const twice = runs.filter((file, i) => runs.indexOf(file) !== i);
  assert.deepEqual(twice, [], "each check belongs to exactly one group");
});
