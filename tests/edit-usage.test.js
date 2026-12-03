"use strict";
// What Edit says about a container's recorded use, and the reservation it suggests.
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");

function setup() {
  const ctx = { console, URLSearchParams, Map, Set, Date, Promise, encodeURIComponent, clearTimeout, Event, CSS: { escape: s => s },
    plural: (n, word, many = word + "s") => `${n} ${Number(n) === 1 ? word : many}`,
    document: { addEventListener() {}, querySelector: () => null }, STATE: { data: {} }, $: () => null, $$: () => [], toast: () => {}, tip: t => t,
    esc: value => String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])) };
  ctx.window = ctx; vm.createContext(ctx); require("./helpers/load-ui")(ctx); ctx.jsq = value => ctx.esc(JSON.stringify(value));
  for (const file of ["web/js/metrics-utils.js", ...require("./helpers/lifecycle-source").files()]) vm.runInContext(fs.readFileSync(file, "utf8"), ctx);
  // Top-level consts are not properties of the context; read them by name.
  ctx.editSpan = vm.runInContext("editSpan", ctx);
  return ctx;
}

const week = suggest => ({ days: 7, hours: 168, samples: 2016, rounds: 2016, cpu_p95_m: 118, cpu_max_m: 640, mem_p95_mi: 412, mem_max_mi: 598,
  suggest: { cpu: "180m", memory: "528Mi", capped: [], cpu_now_m: 200, memory_now_mi: 128, differs: true, ...suggest } });

test("a few hours of use are said in hours, not as a day", () => {
  const ctx = setup();
  assert.equal(ctx.editSpan({ days: 2, hours: 3 }), "3 hours");
  assert.equal(ctx.editSpan({ days: 7, hours: 168 }), "7 days");
  assert.match(ctx.editUsageWords({ ...week(), days: 2, hours: 3 }, "cpu"), /over 3 hours/);
});

test("one resource coming down and the other going up are said apart", () => {
  const html = setup().editUsageSuggestion(week({ cpu_change: "lower", memory_change: "raise", lowers: true }), 0);
  assert.match(html, /lower CPU to <b>18%<\/b> \(now 20%\)/);
  assert.match(html, /raise memory to <b>[^<]+<\/b> \(now [^)]+\)/);
  assert.doesNotMatch(html, /lower the reservation/);
});

test("a resource already close to its use is kept as it is", () => {
  const html = setup().editUsageSuggestion(week({ cpu_change: "keep", memory_change: "raise" }), 0);
  assert.match(html, /CPU stays at <b>20%<\/b>/);
});

test("a container reserving nothing is told so", () => {
  const html = setup().editUsageSuggestion(week({ cpu_now_m: 0, memory_now_mi: 0, cpu_change: "raise", memory_change: "raise" }), 0);
  assert.match(html, /raise CPU to <b>18%<\/b> \(none reserved now\)/);
});

// Memory max advice: a line under the field, with its own Use suggested. The value
// leads, so the first sentence always carries it.
const kills = extra => ({ memory: "960Mi", memory_mi: 960, limit_mi: 640, peak_mi: 598, kills: 2, at_least: false, days: 7, ...extra });
const near = extra => ({ memory: "752Mi", memory_mi: 752, limit_mi: 640, peak_mi: 590, kills: 0, at_least: false, days: 7, ...extra });
const shown = html => html.replace(/<span class="ui-prose-rest" hidden>.*?<\/span>/s, "").replace(/<[^>]+>/g, "").replace(/\s+/g, " ").trim();

test("stops at the memory max: the value first, then the stops", () => {
  const html = setup().editLimitAdvice(kills(), 0, 0);
  assert.match(html, /<span class="ui-help"><b>960 MiB<\/b>: 2 out-of-memory stops in 7 days\.<\/span>/);
  assert.match(html, /onclick="editUseSuggestedLimit\(0,&quot;960Mi&quot;\)">Use suggested<\/button>/);
});
test("a record of several restarts makes the count a lower bound", () => {
  assert.match(setup().editLimitAdvice(kills({ kills: 1, at_least: true }), 0, 0), /<b>960 MiB<\/b>: at least 1 out-of-memory stop in 7 days\./);
});
test("a peak near the memory max is said with the peak, never as a share of the maximum", () => {
  const ctx = setup();
  assert.match(ctx.editLimitAdvice(near(), 1, 0), /<b>752 MiB<\/b>: peak 590 MiB in 7 days\./);
  // A peak from before the limit was lowered is above it: still a true sentence.
  const html = ctx.editLimitAdvice(near({ memory: "2304Mi", memory_mi: 2304, limit_mi: 1024, peak_mi: 1843 }), 0, 0);
  assert.match(html, /<b>2\.3 GiB<\/b>: peak 1\.8 GiB in 7 days\./);
  assert.doesNotMatch(html, /maximum/);
});
test("an unread restart record is said", () => {
  assert.match(setup().editLimitAdvice(near({ kills: null }), 0, 0), /in 7 days\. The restart record could not be read\./);
});
test("stops with no readings still offer half as much again", () => {
  const html = setup().editLimitAdvice(kills({ memory: "768Mi", memory_mi: 768, limit_mi: 512, peak_mi: null, kills: 3 }), 0, 0);
  assert.match(html, /<b>768 MiB<\/b>: 3 out-of-memory stops in 7 days\./);
  assert.match(html, /Use suggested/);
});
test("stops at a limit the form does not set are named, with no value", () => {
  // True whether the limit came from elsewhere or Memory max was cleared in Edit since.
  const html = setup().editLimitAdvice({ kills: 2, at_least: false, days: 7, outside: "512 MiB" }, 0, 0);
  assert.match(html, /It ran out of memory 2 times in 7 days, at a limit of 512 MiB\. Memory max sets none now\./);
  assert.doesNotMatch(html, /this form does not set/);
  assert.doesNotMatch(html, /Use suggested/);
});
test("the suggestion is held at the largest host's memory", () => {
  const html = setup().editLimitAdvice(kills({ memory: "9216Mi", memory_mi: 9216, limit_mi: 6144, peak_mi: 5000, kills: 1 }), 0, 8192);
  assert.match(html, /<b>8 GiB<\/b>: 1 out-of-memory stop in 7 days\. Held at the largest host's memory\./);
  assert.match(html, /editUseSuggestedLimit\(0,&quot;8192Mi&quot;\)/);
});
test("a memory max already at the largest host's memory gets no value", () => {
  const html = setup().editLimitAdvice(kills({ memory: "9216Mi", memory_mi: 9216, limit_mi: 6144, peak_mi: 5000, kills: 1 }), 0, 6150);
  assert.match(html, /It ran out of memory 1 time in 7 days\. Memory max is already at least the largest host's memory\./);
  assert.doesNotMatch(html, /Use suggested/);
});
test("the largest host is the largest schedulable one, in whole steps of 16 MiB", () => {
  const ctx = setup();
  assert.equal(ctx.editLargestHostMiB([{ schedulable: true, allocatable: { memory: "16264708Ki" } },
    { schedulable: false, allocatable: { memory: "64Gi" } }, { allocatable: { memory: "8Gi" } }]), 15872);
  assert.equal(ctx.editLargestHostMiB([{ schedulable: true }]), 0, "unknown: no cap");
  assert.equal(ctx.editLargestHostMiB(undefined), 0);
  assert.deepEqual(["8Gi", "16264708Ki", "8G", "536870912", "1.5Gi", "junk"].map(ctx.editQuantityMiB),
    [8192, 15883.50390625, 7629.39453125, 512, 1536, null]);
});
test("the longest line keeps its value in the sentence the dialog shows before More", () => {
  const ctx = setup();
  vm.runInContext(fs.readFileSync("web/js/core-modal.js", "utf8"), ctx);
  const html = ctx.editLimitAdvice(kills({ memory: "12288Mi", memory_mi: 12288, limit_mi: 10240, peak_mi: 10100, kills: 12, at_least: true }), 0, 11264);
  const prose = { dataset: {}, innerHTML: html.match(/<span class="ui-help">(.*?)<\/span>/s)[1], closest: () => null, matches: () => false, querySelector: () => null };
  prose.textContent = prose.innerHTML.replace(/<[^>]+>/g, "");
  const unread = ctx.editLimitAdvice(near({ memory: "12288Mi", memory_mi: 12288, limit_mi: 10240, peak_mi: 10100, kills: null }), 0, 11264);
  const prose2 = { dataset: {}, innerHTML: unread.match(/<span class="ui-help">(.*?)<\/span>/s)[1], closest: () => null, matches: () => false, querySelector: () => null };
  prose2.textContent = prose2.innerHTML.replace(/<[^>]+>/g, "");
  assert.ok(prose2.textContent.length > 100, `long enough to be folded: ${prose2.textContent}`);
  ctx.condenseDialogProse({ querySelectorAll: () => [prose, prose2] });
  // The stops line is short enough to show whole; the longest is folded after its first sentence.
  assert.equal(shown(prose.innerHTML), "11 GiB: at least 12 out-of-memory stops in 7 days. Held at the largest host's memory.");
  assert.match(prose2.innerHTML, /ui-prose-more/, "folded");
  assert.equal(shown(prose2.innerHTML), "11 GiB: peak 9.9 GiB in 7 days. More");
});
test("no advice draws nothing", () => assert.equal(setup().editLimitAdvice(null, 0, 0), ""));
test("the Memory max field of each container has its advice under it", () => {
  const ctx = setup();
  ctx.hardwareChoices = () => ""; ctx.privilegeFields = () => "";      // other parts of the step
  const html = vm.runInContext("editContainerPanel", ctx)({ name: "app", image: "nginx", memory_limit: "640Mi", limit_advice: kills() }, 3, "hardware");
  const field = html.indexOf("Memory max (optional)"), advice = html.indexOf("editUseSuggestedLimit(3,");
  assert.ok(field >= 0 && advice > field, "the advice follows the Memory max field");
  assert.match(html, /data-advice-for="e_mem_limit_3" data-limit-mi="640"/);
});
test("Use suggested fills Memory max and nothing else", () => {
  const ctx = setup(), asked = [], input = { value: "", events: [], dispatchEvent(e) { this.events.push(e.type); } };
  ctx.document.querySelector = sel => { asked.push(sel); return { querySelector: () => input }; };
  ctx.editUseSuggestedLimit(0, "768Mi");
  assert.deepEqual(asked, ['.qty[data-target="e_mem_limit_0"]']);
  assert.equal(input.value, "768Mi");
  assert.deepEqual(input.events, ["input", "focusout"]);
});
test("the advice hides once Memory max no longer holds the limit it was worked out for", () => {
  const ctx = setup(), line = { dataset: { limitMi: "640" }, hidden: false }, asked = [];
  ctx.document.querySelector = sel => { asked.push(sel); return line; };
  ctx.editLimitAdviceFollow({ id: "e_mem_limit_2", value: "960Mi" });
  assert.deepEqual([asked[0], line.hidden], ['[data-advice-for="e_mem_limit_2"]', true]);
  ctx.editLimitAdviceFollow({ id: "e_mem_limit_2", value: "640Mi" });
  assert.equal(line.hidden, false);
  ctx.editLimitAdviceFollow({ id: "e_mem_2", value: "960Mi" });
  assert.equal(asked.length, 2, "another field is not followed");
});
// The hardware step's word budget (design.md, Verbosity budget) with the Memory max
// advice shown: the use and the reservation are said in fewer words, nothing lost.
test("use beside a field is said briefly, with its span and peak in the tooltip", () => {
  const html = setup().editUsageWords(week(), "memory");
  assert.equal(shown(html), "usually up to 412 MiB, peak 598 MiB");
  assert.match(html, /data-tip="95% of readings over 7 days were at or under 412 MiB\. The highest was 598 MiB\."/);
});
test("the reservation suggestion names its span and says on screen that saving restarts the app", () => {
  const html = setup().editUsageSuggestion(week({ cpu_change: "raise", memory_change: "raise" }), 0);
  // A consequence is never only in a tooltip: a tap on a button never shows it (design.md).
  assert.match(shown(html), /^From 7 days of use: raise CPU to 18% \(now 20%\), raise memory to [^.]+\. Saving restarts the app\. Use suggested$/);
  assert.doesNotMatch(html, /data-tip="[^"]*Saving restarts/);
});
