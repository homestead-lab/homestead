// All clusters (#1905): after a linked cluster's row is clicked and its details
// closed, typing a search does not make the page's own controls act on that
// cluster. Real clicks and keys, on the pages whose address holds the search,
// in a window wide enough to show the search field.
import assert from "node:assert/strict";
import {chromium} from "playwright";
const base = process.env.HOMESTEAD_URL || "http://127.0.0.1:4176";
const LINKED = "b2c0de";  // the demo's linked cluster, Branch office
const browser = await chromium.launch({headless: true});

try {
  const context = await browser.newContext({viewport: {width: 1440, height: 900}});
  await context.addInitScript(() => localStorage.setItem("homestead.fleet.mode", "all"));
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.goto(`${base}/?demo=1`, {waitUntil: "load"});
  await page.waitForSelector(".dashboard-widget");
  await page.waitForFunction(() => window.fleetAll?.());
  // Every request, with the cluster it names ("" is the one signed in to).
  await page.evaluate(() => {
    window.__sent = [];
    const real = window.fetch;
    window.fetch = (input, init) => {
      const headers = new Headers(init?.headers || {});
      window.__sent.push({path: String(input), method: init?.method || "GET", cluster: headers.get("X-Homestead-Cluster") || "", body: init?.body || ""});
      return real(input, init);
    };
  });
  const sent = part => page.evaluate(p => window.__sent.filter(r => r.path.startsWith(p)), part);
  const forget = () => page.evaluate(() => { window.__sent.length = 0; });

  // A linked row, its details closed, then a search typed.
  const linkedRowThenSearch = async (view, text) => {
    await page.evaluate(v => { closeModal(); $("#globalSearch").value = ""; $("#globalSearch").dispatchEvent(new Event("input")); go(v); }, view);
    await page.locator(`#views [data-cluster="${LINKED}"] :is(.vol-open, .wl-open)`).first().click();
    await page.waitForSelector("#detailsPanel.open");
    assert.equal(await page.evaluate(() => FLEET.target), LINKED, "the row's cluster is held");
    await page.keyboard.press("Escape");
    await page.waitForFunction(() => !document.querySelector("#detailsPanel.open"));
    await page.keyboard.press("/");
    await page.keyboard.type(text);
    await page.waitForFunction(q => new URL(location.href).searchParams.get("q") === q, text);
    await page.waitForSelector("#searchResults:not(.hidden)");  // it opens a moment after the last key
    await page.keyboard.press("Escape");
    assert.equal(await page.evaluate(() => FLEET.target), LINKED, "typing alone does not end the hold, so the next click decides");
    await forget();
  };

  // Volumes: Delete under Other volumes, which lists this cluster's only.
  await linkedRowThenSearch("storage", "s");
  const menu = page.locator('summary[aria-label="Actions for scratch-cache"]');
  await menu.scrollIntoViewIfNeeded();
  await page.waitForTimeout(300);  // a scroll closes an open menu, so it ends first
  await menu.click();
  await page.locator(".actionmenu-portal button", {hasText: "Delete"}).click();
  await page.waitForSelector("#vd_confirm");
  const review = await sent("/api/volumes/delete-plan");
  assert.equal(review.length, 1);
  assert.equal(review[0].cluster, "", "the review is read from this cluster");
  await page.locator('input[name="vd_action"][value="delete_data"]').check();
  await page.fill("#vd_confirm", "scratch-cache");
  await page.click("#vd_go");
  await page.waitForFunction(() => window.__sent.some(r => r.path === "/api/volumes/delete"));
  const deleted = await sent("/api/volumes/delete");
  const post = deleted.find(r => r.method === "POST");
  assert.equal(JSON.parse(post.body).name, "scratch-cache");
  assert.equal(post.cluster, "", "the deletion goes to this cluster");

  // Containers: Tier… in this cluster's heading.
  await linkedRowThenSearch("workloads", "e");
  await page.locator("#views .wgroup-headrow button", {hasText: "Tier…"}).first().click();
  await page.waitForSelector("#gtGo");
  await page.selectOption("#gt_tier", "low");
  await page.click("#gtGo");
  await page.waitForFunction(() => window.__sent.some(r => r.path === "/api/workloads/group-tier"));
  const tier = [...await sent("/api/workloads/priority/plan"), ...await sent("/api/workloads/group-tier")];
  assert.equal(tier.length, 2, JSON.stringify(tier));
  for (const r of tier) assert.equal(r.cluster, "", `${r.method} ${r.path} goes to this cluster`);

  // The other way round: the row itself still acts on its own cluster, search or not.
  await page.evaluate(() => closeModal());
  await linkedRowThenSearch("storage", "s");
  await page.evaluate(() => { $("#globalSearch").value = ""; $("#globalSearch").dispatchEvent(new Event("input")); });
  await page.locator(`#views [data-cluster="${LINKED}"] .vol-open`).first().click();
  await page.waitForSelector("#detailsPanel.open");
  await page.locator("#detailsPanel .details-actions button").first().click();
  assert.equal(await page.evaluate(() => fleetRoute("/api/volumes/delete", {method: "POST"}).opts.headers["X-Homestead-Cluster"]), LINKED);

  // An address with more in it, as the start-order alert's link has, is rewritten by closing Edit.
  await page.goto(`${base}/containers?demo=1&ns=lab&workload=plex`, {waitUntil: "load"});
  await page.locator(`#views [data-cluster="${LINKED}"] .wl-open`).first().click();
  await page.waitForSelector("#detailsPanel.open");
  await page.locator("#detailsPanel .details-actions details > summary").first().click();
  await page.locator(".actionmenu-portal button", {hasText: /^\s*Edit/}).first().click();
  await page.waitForFunction(() => new URL(location.href).searchParams.get("panel") === "edit");
  await page.click("#mclose");
  await page.waitForFunction(() => document.querySelector("#modal").classList.contains("hidden") && !location.search.includes("workload="));
  await page.keyboard.press("Escape");  // the row's details are still open under it
  await page.waitForFunction(() => !document.querySelector("#detailsPanel.open"));
  assert.equal(await page.evaluate(() => fleetTarget()), LINKED, "closing the dialog leaves it to the next click");
  await page.locator("#views .wgroup-headrow button", {hasText: "Tier…"}).first().click();
  assert.equal(await page.evaluate(() => fleetTarget()), "", "a button in the page acts on this cluster");

  // Enter on a search result opens this cluster's item, after a linked host's page.
  await page.goto(`${base}/nodes?demo=1`, {waitUntil: "load"});
  await page.locator(`#views [data-cluster="${LINKED}"] .host-open`).first().click();
  await page.waitForFunction(() => new URL(location.href).searchParams.get("node"));
  assert.equal(await page.evaluate(() => fleetTarget()), LINKED, "a linked host's page is its cluster's");
  await page.goBack();
  await page.waitForFunction(() => !new URL(location.href).searchParams.get("node"));
  await page.keyboard.press("/");
  await page.keyboard.type("harvester-node1");
  await page.waitForSelector("#searchResults:not(.hidden) .sresult");
  await page.keyboard.press("Enter");
  await page.waitForFunction(() => new URL(location.href).searchParams.get("node") === "harvester-node1");
  assert.equal(await page.evaluate(() => fleetTarget()), "", "this cluster's host is not held by the linked one");

  // What closing a dialog sends still goes to its row's cluster. The demo prepares no snapshot
  // copy, so a session is put in place; the page closes it itself.
  await page.evaluate(v => { closeModal(); go(v); }, "storage");
  await page.locator(`#views [data-cluster="${LINKED}"] .vol-open`).first().click();
  await page.waitForSelector("#detailsPanel.open");
  await page.evaluate(() => {
    window.__closed = [];
    const real = window.fetch;
    window.fetch = (input, init) => { window.__closed.push([String(input), new Headers(init?.headers || {}).get("X-Homestead-Cluster") || ""]); return real(input, init); };
    modal("Snapshot files", "<p>Open</p>");
    snapshotFilesSession = {namespace: "lab", session: "demo"};
    const input = $("#globalSearch"); input.focus(); input.value = "harvester-node1"; input.dispatchEvent(new Event("input"));
  });
  await page.waitForSelector("#searchResults:not(.hidden) .sresult");
  await page.evaluate(() => $("#globalSearch").dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true, cancelable: true})));
  await page.waitForFunction(() => window.__closed.some(([path]) => path === "/api/snapshot-files/close"));
  const [, whose] = await page.evaluate(() => window.__closed.find(([path]) => path === "/api/snapshot-files/close"));
  assert.equal(whose, LINKED, "the snapshot's files are closed on the volume's cluster");

  assert.deepEqual(errors, []);
  console.log("linked row, then a search: the page's own controls act on this cluster");
} finally {
  await browser.close();
}
