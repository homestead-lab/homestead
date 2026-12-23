// A linked host's page names its cluster in its address (#1909). With real
// clicks: Back, the title, Forward and a reload keep the page and its Host
// actions on that cluster; a copied link opens it in a new tab, whichever view
// is on; a cluster that is not linked, or is off, is said and never replaced by this one.
import assert from "node:assert/strict";
import {chromium} from "playwright";
const base = process.env.HOMESTEAD_URL || "http://127.0.0.1:4176";
const LINKED = "b2c0de", OFF = "c3beef";  // the demo's Branch office, and the DR site that is off
const browser = await chromium.launch({headless: true});
const errors = [];

// Every request the app makes, from the first on, and the cluster it names. Wrapped
// around the demo's own fetch, which is set while the page loads.
const watch = () => {
  window.__sent = [];
  let current = window.fetch;
  const noted = real => (input, init) => {
    const url = new URL(typeof input === "string" ? input : input.url, location.origin);
    if (url.pathname.startsWith("/api/")) window.__sent.push(`${init?.method || "GET"} ${url.pathname}${url.search} ${init?.headers?.["X-Homestead-Cluster"] || "this cluster"}`);
    return real(input, init);
  };
  Object.defineProperty(window, "fetch", {configurable: true, get: () => current, set: fn => { current = noted(fn); }});
};
const open = async (width, mode) => {
  const context = await browser.newContext({viewport: {width, height: 900}});
  await context.addInitScript(m => localStorage.setItem("homestead.fleet.mode", m), mode);
  await context.addInitScript(watch);
  const page = await context.newPage();
  page.on("pageerror", e => errors.push(e.message));
  return {context, page};
};
// The app wraps fetch more than once, so a request can be noted twice: its kinds count.
const sent = (page, part) => page.evaluate(p => [...new Set(window.__sent.filter(x => x.includes(p)))], part);
const cordon = async (page, whose, after) => {
  await page.evaluate(() => { window.__sent.length = 0; });
  await page.locator("button:visible", {hasText: "Host actions"}).or(page.locator("#phonePrimary:visible")).first().click();
  await page.locator("#mbody button", {hasText: /^(Cordon|Uncordon) host$/}).click();
  const sure = page.locator(".askdlg:visible button.pri, .askdlg:visible button.danger").first();
  if (await sure.waitFor({timeout: 700}).then(() => true, () => false)) await sure.click();
  await page.waitForFunction(() => window.__sent.some(x => x.startsWith("POST /api/node/cordon")));
  assert.deepEqual(await sent(page, "POST /api/node/cordon"), [`POST /api/node/cordon ${whose}`], after);
  await page.evaluate(() => closeModal(false));
};
const named = async (page, after) => {
  await page.waitForSelector("#nodePage");
  assert.equal(new URL(page.url()).searchParams.get("cluster"), LINKED, after);
  assert.ok(await page.locator("#views .cluster-tag:visible", {hasText: "Branch office"}).count(), `${after}: the page says whose the host is`);
  assert.match(await page.title(), /branch-node1 · Branch office/, after);
};

try {
  for (const width of [1440, 800, 390]) {
    const {context, page} = await open(width, "all");
    await page.goto(`${base}/nodes?demo=1`, {waitUntil: "load"});
    const row = page.locator(`#views [data-cluster="${LINKED}"]`).first();
    await row.waitFor();
    if (width < 561) {  // a phone compares the hosts: the linked one is chosen, then opened
      await page.locator(`#views [data-cluster="${LINKED}"] .comparison-select`).first().click();
      await page.locator(".node-comparison-detail button:visible", {hasText: "Open host"}).first().click();
    } else await row.locator(".host-open").click();
    await named(page, `${width} px, opened`);
    const address = page.url();
    await page.goBack();
    await page.waitForFunction(() => !document.querySelector("#nodePage"));
    await page.locator("#title").click();
    await page.goForward();
    await named(page, `${width} px, Forward`);
    await cordon(page, LINKED, `${width} px: Back, the title, Forward, then Cordon host`);

    await page.evaluate(() => { window.__sent.length = 0; });
    await page.reload({waitUntil: "load"});
    await named(page, `${width} px, reloaded`);
    assert.deepEqual([...new Set((await sent(page, "/api/node?")).map(x => x.split(" ").slice(2).join(" ")))], [LINKED], "the reload asks only the host's cluster for it");
    await cordon(page, LINKED, `${width} px: reloaded, then Cordon host`);

    const link = await context.newPage();
    link.on("pageerror", e => errors.push(e.message));
    await link.goto(address, {waitUntil: "load"});
    await named(link, `${width} px, a copied link in a new tab`);
    await cordon(link, LINKED, `${width} px: a copied link, then Cordon host`);
    await context.close();
    console.log(`${width} px: Back, Forward, a reload and a copied link keep the linked host's cluster`);
  }

  // The view of one cluster: the same address is the same page.
  {
    const {context, page} = await open(1440, "one");
    await page.goto(`${base}/nodes?demo=1&node=branch-node1&cluster=${LINKED}`, {waitUntil: "load"});
    await named(page, "the view of one cluster");
    await cordon(page, LINKED, "the view of one cluster");
    // A host of this cluster needs no name, and an address from before still opens it.
    const own = await page.evaluate(async () => (await api("/api/nodes", {home: true}))[0].name);
    await page.goto(`${base}/nodes?demo=1&node=${own}`, {waitUntil: "load"});
    await page.waitForSelector("#nodePage");
    assert.equal(await page.locator("#views .cluster-tag").count(), 0);
    await cordon(page, "this cluster", "an address without a cluster");

    // Not linked, and off: said, with the way back, and this cluster's host of that name not asked for.
    for (const [cluster, words] of [["f00d00", /The cluster in this address is not linked/], [OFF, /DR site could not be reached/]]) {
      await page.goto(`${base}/nodes?demo=1&node=${own}&cluster=${cluster}&section=hostos&panel=restart`, {waitUntil: "load"});
      await page.waitForSelector("#nodeUnread");
      assert.match(await page.locator("#nodeUnread").innerText(), words);
      // The address has been followed to its end once the tab names the host.
      await page.waitForFunction(n => document.title.includes(n), own);
      const here = (await page.evaluate(() => window.__sent)).filter(x => /\/api\/(node|disks|os-|power|quorum|hardware)/.test(x) && x.endsWith("this cluster"));
      assert.deepEqual(here, [], `${cluster}: nothing of the host is asked of this cluster`);
      assert.equal(await page.locator("#modal:not(.hidden)").count(), 0, "and no dialog opens");
      assert.equal(await page.locator("button:visible", {hasText: "Host actions"}).count(), 0);
      await page.locator("#nodeUnread button", {hasText: "Back to Hosts"}).click();
      await page.waitForFunction(() => !new URL(location.href).searchParams.has("node") && !document.querySelector("#nodeUnread"));
    }
    // From a page that names an unknown cluster, a search and the sidebar still work.
    await page.goto(`${base}/nodes?demo=1&node=${own}&cluster=f00d00`, {waitUntil: "load"});
    await page.waitForSelector("#nodeUnread");
    await page.click("#globalSearch");
    await page.keyboard.type(own);
    const hit = page.locator("#searchResults .sresult", {hasText: own}).first();
    await hit.click();
    await page.waitForSelector("#nodePage");
    assert.equal(new URL(page.url()).searchParams.has("cluster"), false);
    await cordon(page, "this cluster", "a host found from there");
    await context.close();
    console.log("a cluster that is not linked or is off is said, and nothing is sent here instead");
  }

  // The sidebar leads to this cluster's page, and Back to the linked host's.
  for (const width of [1440, 390]) {
    const {context, page} = await open(width, "all");
    await page.goto(`${base}/nodes?demo=1&node=branch-node1&cluster=${LINKED}`, {waitUntil: "load"});
    await named(page, `${width} px, opened by its address`);
    if (width < 900) await page.locator("#hamburger").click();
    await page.locator("#nav a[data-view=nodes]").click();
    await page.waitForFunction(() => !document.querySelector("#nodePage") && document.querySelector("#views [data-cluster]"));
    assert.equal(await page.evaluate(() => fleetHeld()), "", "the list holds no cluster");
    await page.goBack();
    await named(page, `${width} px, back from the sidebar's page`);
    await cordon(page, LINKED, `${width} px: the sidebar, Back, then Cordon host`);
    await context.close();
  }

  // The card shown for a host's disks is outside its row: a click on its link opens the row's host.
  {
    const {context, page} = await open(1440, "all");
    await page.goto(`${base}/nodes?demo=1`, {waitUntil: "load"});
    const disks = page.locator(`#views [data-cluster="${LINKED}"] [data-card^="host-disks"]`).first();
    await disks.evaluate(el => el.scrollIntoView({block: "center", behavior: "instant"}));
    // A scroll closes the card, and is told to the page before the frame after it.
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    await disks.evaluate(el => { showCard(el); });
    await page.locator("#uiCard button", {hasText: "Open the host's storage"}).click();
    await named(page, "the card's link");
    await context.close();
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
