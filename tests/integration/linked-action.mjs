// An action stays with the cluster it was started on (#1909). With real clicks
// and a real Back: a question is closed, a drain reaches the host it cordoned,
// a dialog that is read too late does not open for another cluster, and the
// page says what became of it. The last part is the dashboard's own question.
import assert from "node:assert/strict";
import {chromium} from "playwright";
const base = process.env.HOMESTEAD_URL || "http://127.0.0.1:4176";
const LINKED = "b2c0de";  // the demo's Branch office
const browser = await chromium.launch({headless: true});
const errors = [];

// Every request the app makes, from the first on, and the cluster it names. Wrapped
// around the demo's own fetch, which is set while the page loads.
const watch = () => {
  window.__sent = [];
  window.__held = {};  // path: a promise of the answer to give in place of the demo's
  let current = window.fetch;
  const noted = real => async (input, init) => {
    const url = new URL(typeof input === "string" ? input : input.url, location.origin);
    if (url.pathname.startsWith("/api/")) window.__sent.push(`${init?.method || "GET"} ${url.pathname}${url.search} ${init?.headers?.["X-Homestead-Cluster"] || "this cluster"}`);
    const answer = await real(input, init);
    return await window.__held[url.pathname] || answer;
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
const toasts = page => page.evaluate(() => [...document.querySelectorAll("#toast .tst")].map(t => `${t.classList.contains("bad") ? "red " : ""}${t.textContent}`));

try {
  for (const width of [1440, 390]) {
    const {context, page} = await open(width, "all");
    const from = async () => {
      await page.goto(`${base}/nodes?demo=1`, {waitUntil: "load"});
      await page.waitForSelector(`#views [data-cluster="${LINKED}"]`);
      await page.evaluate(id => { document.querySelector(`#views [data-cluster="${id}"]`).dispatchEvent(new MouseEvent("click", {bubbles: true})); nodeDetail("branch-node1"); }, LINKED);
      await page.waitForSelector("#nodePage");
      await page.evaluate(() => { window.__sent.length = 0; });
    };
    const section = title => page.locator("#nodePage button:visible", {hasText: new RegExp(`^${title}`)}).first().click();
    const posts = () => page.evaluate(() => [...new Set(window.__sent.filter(x => x.startsWith("POST")))]);
    const list = () => page.waitForFunction(() => !document.querySelector("#nodePage") && document.querySelector("#views [data-cluster]"));

    // A question: Back answers it with Cancel, so there is no yes left to press.
    await from();
    await section("Storage");
    await page.locator("#nodePage button:visible", {hasText: /^Name$/}).first().click();
    await page.locator(".askdlg input").fill("Media");
    await page.goBack();
    await list();
    assert.equal(await page.locator(".askdlg").count(), 0, "the question is closed");
    await page.keyboard.press("Enter");
    assert.deepEqual(await posts(), [], `${width} px: a question left with Back sends nothing`);
    // Answered on its page, it still acts there.
    await page.goForward();
    await page.waitForSelector("#nodePage");
    // A phone comes back to the section that was open.
    if (!await page.locator("#nodePage button:visible", {hasText: /^Name$/}).count()) await section("Storage");
    await page.locator("#nodePage button:visible", {hasText: /^Name$/}).first().click();
    await page.locator(".askdlg input").fill("Media");
    await page.locator(".askdlg [data-a=yes]").click();
    await page.waitForFunction(() => window.__sent.some(x => x.startsWith("POST /api/disks/name")));
    assert.deepEqual(await posts(), [`POST /api/disks/name ${LINKED}`]);

    // Drain host: Back while the cordon is answered.
    await from();
    await page.evaluate(() => { window.__held["/api/node/cordon"] = new Promise(done => { window.__answer = done; }); });
    await page.locator("button:visible", {hasText: "Host actions"}).or(page.locator("#phonePrimary:visible")).first().click();
    await page.locator("#mbody button", {hasText: /^Drain host$/}).click();
    const allow = page.locator("#ev_allow");
    await page.locator("#ev_go").waitFor();
    if (await allow.count()) await allow.check();
    await page.locator("#ev_go").click();
    await page.waitForFunction(() => window.__sent.some(x => x.startsWith("POST /api/node/cordon")));
    await page.goBack();
    await list();
    // The demo refuses to cordon a linked cluster's host.
    await page.evaluate(() => window.__answer(new Response("{}", {status: 200, headers: {"Content-Type": "application/json"}})));
    await page.waitForFunction(() => window.__sent.some(x => x.startsWith("POST /api/node/drain")));
    assert.deepEqual(await posts(), [`POST /api/node/cordon ${LINKED}`, `POST /api/node/drain ${LINKED}`], `${width} px: cordon and drain reach one cluster`);

    // The hardware dialog, saved on its page.
    await from();
    await section("Hardware");
    await page.locator("#nodePage button:visible", {hasText: /^Define$/}).first().click();
    await page.locator("#mbody button", {hasText: /^Save$/}).click();
    await page.waitForFunction(() => window.__sent.some(x => x.startsWith("POST /api/node/hardware")));
    assert.deepEqual(await posts(), [`POST /api/node/hardware ${LINKED}`], `${width} px: Hardware`);

    await context.close();
    console.log(`${width} px: a question, a drain and the hardware dialog keep to one cluster`);
  }

  // A write answered after another host's page was opened: its page refreshes, and nothing is said to have failed.
  {
    const {context, page} = await open(1440, "all");
    await page.goto(`${base}/nodes?demo=1`, {waitUntil: "load"});
    await page.waitForSelector(`#views [data-cluster="${LINKED}"]`);
    const own = await page.evaluate(async () => (await api("/api/nodes", {home: true}))[0].name);
    await page.evaluate(name => nodeDetail(name), own);
    await page.waitForSelector("#nodePage");
    await page.locator("#nav a[data-view=nodes]").click();
    await page.locator(`#views [data-cluster="${LINKED}"] .host-open`).first().click();
    await page.waitForSelector("#nodePage");
    await page.evaluate(() => { window.__held["/api/node/cordon"] = new Promise(done => { window.__answer = done; }); });
    await page.locator("button:visible", {hasText: "Host actions"}).first().click();
    await page.locator("#mbody button", {hasText: /^Cordon host$/}).click();
    const sure = page.locator(".askdlg:visible [data-a=yes]");
    if (await sure.waitFor({timeout: 700}).then(() => true, () => false)) await sure.click();
    await page.waitForFunction(() => window.__sent.some(x => x.startsWith("POST /api/node/cordon")));
    await page.goBack();
    await page.goBack();
    await page.waitForFunction(name => document.querySelector("#nodePage") && document.querySelector("#title").textContent === name, own);
    await page.evaluate(() => { window.__sent.length = 0; window.__answer(new Response("{}", {status: 200, headers: {"Content-Type": "application/json"}})); });
    await page.waitForFunction(() => window.__sent.some(x => x.startsWith("GET /api/node?")));
    assert.deepEqual([...new Set(await page.evaluate(() => window.__sent.filter(x => x.startsWith("GET /api/node?"))))], [`GET /api/node?name=${own} this cluster`], "the open page's own refresh");
    const said = await toasts(page);
    assert.ok(said.some(t => /cordoned/.test(t)), said.join());
    assert.ok(!said.some(t => /^red |meanwhile/.test(t)), said.join());
    await context.close();
    console.log("a cordon answered on another host's page: that page refreshes, and nothing is said to have failed");
  }

  // The ⋯ of a linked host, then a click on the title while its checks are read.
  for (const width of [1440, 800]) {
    const {context, page} = await open(width, "all");
    await page.goto(`${base}/nodes?demo=1`, {waitUntil: "load"});
    const more = page.locator(`#views [data-cluster="${LINKED}"] button[aria-label^="More actions for"]`).first();
    await more.waitFor();
    await page.evaluate(() => { window.__held["/api/quorum"] = new Promise(done => { window.__answer = done; }); window.__sent.length = 0; });
    await more.click();
    await page.waitForFunction(() => window.__sent.some(x => x.startsWith("GET /api/quorum")));
    await page.locator("#title").click();
    await page.evaluate(() => { const answer = window.__answer; delete window.__held["/api/quorum"]; answer(new Response("{}", {status: 200, headers: {"Content-Type": "application/json"}})); });
    await page.waitForFunction(() => [...document.querySelectorAll("#toast .tst")].some(t => /The earlier choice was not opened/.test(t.textContent)));
    assert.ok(!(await toasts(page)).some(t => t.startsWith("red ")), "not in red");
    assert.equal(await page.locator("#modal:not(.hidden)").count(), 0, `${width} px: Host actions does not open for this cluster`);
    await more.click();
    await page.locator("#mbody button", {hasText: /^(Cordon|Uncordon) host$/}).waitFor();
    assert.equal(await page.evaluate(() => fleetHeld()), LINKED, "chosen again, it opens for its own");
    await context.close();
    console.log(`${width} px: Host actions read too late does not open for another cluster`);
  }

  // Back twice from an unsaved dashboard: the address is the page shown, also with one cluster.
  {
    const {context, page} = await open(1440, "one");
    await page.goto(`${base}/nodes?demo=1`, {waitUntil: "load"});
    await page.waitForSelector(".host-open");
    await page.locator("#nav a[data-view=workloads]").click();
    await page.waitForFunction(() => STATE.view === "workloads");
    await page.locator("#nav a[data-view=dash]").click();
    await page.locator("button:visible", {hasText: "Edit dashboard"}).first().click();
    await page.waitForSelector(".dashboard-edit-toolbar");
    await page.evaluate(() => Dashboard.remove(document.querySelector("[data-dash-drag]").dataset.dashDrag));
    await page.goBack();
    await page.locator(".askdlg").waitFor();
    await page.goBack();
    await page.waitForFunction(() => location.pathname === "/nodes" && document.querySelectorAll(".askdlg").length === 1);
    await page.locator(".askdlg [data-a=yes]").click();
    await page.waitForFunction(() => STATE.view === "nodes");
    assert.equal(new URL(page.url()).pathname, "/nodes", "a reload shows the same page");
    await context.close();
    console.log("Back twice from an unsaved dashboard leaves the address of the page shown");
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
