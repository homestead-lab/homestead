// A tooltip can be reached from the keyboard (deep sweep 13-7), in real Chromium: an element with a tip
// and no stop of its own gets one, and focus shows the tooltip. The marks are written only when they
// change, so an idle page queues no mutation records (a write of the same value still queues one, so
// the code watching for repaints once rewrote every mark on every frame). A refresh keeps the focus
// on a marked element, and one stop covers a strip rather than each of its days.
import assert from "node:assert/strict";
import { chromium } from "playwright";
const base = process.env.HOMESTEAD_URL || "http://127.0.0.1:4173";
const browser = await chromium.launch({ headless: true });
try {
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));

  await page.goto(`${base}/nodes?demo=1`, { waitUntil: "networkidle" });
  await page.locator("#views [data-tip-reach]").first().waitFor({ state: "attached" });
  await page.evaluate(() => { window.__loopTimer?.stop(); });
  await page.waitForTimeout(500);

  const reach = await page.evaluate(() => {
    const marked = [...document.querySelectorAll("#views [data-tip-reach]")];
    const nested = marked.filter(el => el.parentElement?.closest("[data-tip-reach]")).length;
    const el = marked.find(e => e.offsetParent && !e.closest("button,a[href]"));
    el.focus();
    const bubble = document.getElementById("uiTooltip");
    return { count: marked.length, nested, tabindex: el.getAttribute("tabindex"), focused: document.activeElement === el,
      shown: !!bubble && !bubble.hidden, tip: bubble?.textContent, expected: el.dataset.tip || el.getAttribute("title"),
      labelled: el.hasAttribute("aria-label"), words: !!el.textContent.trim() };
  });
  const idle = await page.evaluate(() => new Promise(done => {
    let records = 0;
    const watch = new MutationObserver(list => { records += list.length; });
    watch.observe(document.body, { subtree: true, attributes: true, attributeFilter: ["tabindex", "aria-label", "role", "data-tip-reach"] });
    setTimeout(() => { watch.disconnect(); done(records); }, 1000);
  }));
  assert.equal(idle, 0, `an idle page queues no mark writes (${idle} in 1 s)`);

  assert.ok(reach.count > 0, "the Hosts page has tooltips that got a stop");
  assert.equal(reach.tabindex, "0");
  assert.ok(reach.focused && reach.shown, `focus shows the tooltip: ${JSON.stringify(reach)}`);
  assert.equal(reach.tip, reach.expected);
  assert.equal(reach.labelled, !reach.words, "a label only where there are no words to read");
  assert.equal(reach.nested, 0, "one stop per strip or row, not one inside another");


  await page.goto(`${base}/timeline?demo=1`, { waitUntil: "networkidle" });
  await page.locator("#views [data-tip-reach]").first().waitFor({ state: "attached" });
  await page.evaluate(() => { window.__loopTimer?.stop(); });
  const kept = await page.evaluate(async () => {
    const el = [...document.querySelectorAll("#views [data-tip-reach]")].find(e => e.offsetParent && !e.closest("button,a[href]"));
    el.focus();
    const tip = el.dataset.tip || el.getAttribute("title") || el.getAttribute("aria-label");
    for (let i = 0; i < 3; i++) { await refresh(true); await new Promise(r => setTimeout(r, 120)); }
    return { focused: document.activeElement === el, tabindex: el.getAttribute("tabindex"), tip, connected: el.isConnected };
  });
  assert.deepEqual({ focused: kept.focused, tabindex: kept.tabindex, connected: kept.connected }, { focused: true, tabindex: "0", connected: true }, `focus survives refresh: ${JSON.stringify(kept)}`);
  assert.deepEqual(errors, []);
} finally { await browser.close(); }
console.log("tooltip reach: ok");
