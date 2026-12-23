// All clusters (#1905): while a linked cluster's row is held and a dialog is
// open, nothing the page or the checks behind it read goes to that cluster,
// and the page of a linked host reads its cards from its own cluster. The
// clock is moved on, so every timer of the app fires: a new background read
// that does not say it is the page's own ({ home: true }) is found here.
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
  await page.clock.install();
  await page.goto(`${base}/?demo=1`, {waitUntil: "load"});
  await page.waitForSelector(".dashboard-widget");
  await page.waitForFunction(() => window.fleetAll?.());
  // Where api() sends each request, and whether the caller named the cluster itself,
  // as a page does when it asks each cluster about its own rows.
  await page.evaluate(() => {
    window.__sent = [];
    const real = window.fleetRoute;
    window.fleetRoute = (path, opts) => {
      const to = real(path, opts), named = opts?.headers?.["X-Homestead-Cluster"];
      window.__sent.push({path, method: opts?.method || "GET", cluster: to.opts?.headers?.["X-Homestead-Cluster"] || "", named: !!named});
      return to;
    };
  });
  const sent = () => page.evaluate(() => window.__sent.splice(0));

  for (const view of ["workloads", "vms", "nodes", "storage", "flow"]) {
    await page.evaluate(v => { closeModal(); go(v); }, view);
    await page.waitForSelector(`#views [data-cluster="${LINKED}"]`);
    await page.clock.runFor(1000);
    // The row is held, and a dialog that reads nothing stands in for the row's own.
    await page.evaluate(id => {
      document.querySelector(`#views [data-cluster="${id}"]`).dispatchEvent(new MouseEvent("click", {bubbles: true}));
      closeDetails();
      modal("A linked row's dialog", "<p>Open</p>");
    }, LINKED);
    assert.equal(await page.evaluate(() => fleetTarget()), LINKED, `${view}: the row's cluster is held`);
    await sent();
    for (let i = 0; i < 16; i++) await page.clock.runFor(20000);  // over five minutes, a step at a time so reads can answer
    await page.evaluate(() => { document.dispatchEvent(new Event("visibilitychange")); });
    await page.clock.runFor(1000);
    const all = await sent();
    assert.equal(await page.evaluate(() => fleetTarget()), LINKED, `${view}: still held at the end`);
    const wrong = [...new Set(all.filter(r => r.cluster === LINKED && !r.named).map(r => `${r.method} ${r.path}`))];
    assert.deepEqual(wrong, [], `${view}: read by the page, sent to the linked cluster`);
    const read = new Set(all.map(r => r.path.split("?")[0]));
    for (const path of ["/api/alerts", "/api/operations"]) assert.ok(read.has(path), `${view}: ${path} ran while the row was held`);
    assert.ok(read.has({workloads: "/api/workloads", vms: "/api/vms", nodes: "/api/nodes", storage: "/api/volumes", flow: "/api/flow"}[view]), `${view}: the page refreshed`);
    console.log(`${view}: ${all.length} requests, none to the linked cluster (${read.size} kinds)`);
  }

  // A linked host's own page, and Host actions on it.
  await page.evaluate(() => { closeModal(); go("nodes"); });
  const card = page.locator(`#views [data-cluster="${LINKED}"]`).first();
  await card.waitFor();
  await page.clock.runFor(1000);
  await sent();
  await card.locator(".host-open").click();
  await page.waitForSelector("#nodePage");
  await page.click("#globalSearch");  // the search field is part of the host's page, not a way out of it
  assert.equal(await page.evaluate(() => fleetTarget()), LINKED, "a click in the search field keeps the host's cluster");
  // The bell is this cluster's; the next click in the page is the linked host's again.
  await page.locator("#bell > summary").click();
  assert.equal(await page.evaluate(() => fleetTarget()), "", "the bell acts on this cluster");
  await page.keyboard.press("Escape");
  await page.click("#nodeSummary");
  assert.equal(await page.evaluate(() => fleetTarget()), LINKED, "the page's own controls act on the host's cluster");
  await page.clock.runFor(2000);
  await page.waitForFunction(() => window.__sent.some(r => r.path === "/api/hardware/features"));
  await page.evaluate(() => { const node = document.querySelector("#nodePage").dataset.node; return Promise.all([nodeDisksPaint(node), nodeUptimePaint({name: node, status: "Ready"}), nodeActions(node)]); });
  const host = (await sent()).filter(r => ["/api/disks", "/api/nodes/uptime", "/api/hardware/features", "/api/quorum", "/api/node"].includes(r.path.split("?")[0]) && !r.named);
  for (const path of ["/api/disks", "/api/nodes/uptime", "/api/hardware/features", "/api/quorum", "/api/node"]) {
    const reads = host.filter(r => r.path.split("?")[0] === path);
    assert.ok(reads.length, `${path} was read`);
    assert.deepEqual([...new Set(reads.map(r => r.cluster))], [LINKED], `${path} is the linked host's`);
  }

  // A search result says whose it is; a click on a linked host opens and holds it (#1906).
  await page.evaluate(() => { closeModal(); go("nodes"); });
  await page.waitForSelector(`#views [data-cluster="${LINKED}"]`);
  await page.click("#globalSearch");
  await page.keyboard.type("branch-node2");
  await page.clock.runFor(1000);
  const result = page.locator("#searchResults .sresult", {hasText: "branch-node2"}).first();
  assert.match(await result.innerText(), /Branch office/);
  await sent();
  await result.click();
  await page.waitForFunction(() => new URL(location.href).searchParams.get("node") === "branch-node2");
  assert.equal(await page.evaluate(() => fleetTarget()), LINKED, "the result's cluster is held");
  assert.deepEqual((await sent()).filter(r => r.path.startsWith("/api/node?")).map(r => r.cluster), [LINKED]);

  // An app searched from another page is this cluster's, though a linked one has its name too.
  const name = await page.evaluate(async () => (await api("/api/workloads")).find(w => !w.platform && !w.self).name);
  for (const how of ["Enter", "a click"]) {
    await page.evaluate(() => { closeModal(); go("shares"); });
    await page.evaluate(() => { STATE.data.wl = null; });
    await page.fill("#globalSearch", "");
    await page.click("#globalSearch");
    await page.keyboard.type(name);
    await page.clock.runFor(1000);
    const found = page.locator("#searchResults .sresult").first();
    await found.waitFor();
    assert.match(await found.innerText(), new RegExp(name));
    await page.evaluate(() => { const real = window.__mark ||= window.highlightInPage; window.__marked = null;
      window.highlightInPage = (n, tries, cluster) => { window.__marked ??= [n, cluster]; return real(n, tries, cluster); }; });
    if (how === "Enter") await page.keyboard.press("Enter"); else await found.click();
    await page.waitForFunction(() => window.__marked);
    assert.deepEqual(await page.evaluate(() => [window.__marked, FLEET.view.self]).then(([[n, cluster], self]) => [n, cluster === self]), [name, true], `${how}: this cluster's ${name} is marked`);
    assert.equal(await page.evaluate(() => fleetTarget()), "", `${how}: and no linked cluster is held`);
  }

  assert.deepEqual(errors, []);
  console.log("a linked host's page and its actions read their own cluster");
  await context.close();

  /* Real clicks on a linked host's page. Its buttons are in the top bar on a computer, in the page on
     a tablet, and the main one is the top bar's ＋ on a phone (core-paint.js): each acts on its cluster. */
  const start = async (path, width) => {
    const context = await browser.newContext({viewport: {width, height: 900}});
    await context.addInitScript(() => localStorage.setItem("homestead.fleet.mode", "all"));
    const page = await context.newPage();
    page.on("pageerror", e => errors.push(e.message));
    await page.goto(`${base}${path}?demo=1`, {waitUntil: "load"});
    await page.waitForFunction(() => window.fleetAll?.());
    await page.evaluate(() => {
      window.__posts = [];
      const real = window.fleetRoute;
      window.fleetRoute = (path, opts) => {
        const to = real(path, opts);
        if ((opts?.method || "GET") !== "GET") window.__posts.push(`${path} ${to.opts?.headers?.["X-Homestead-Cluster"] || "this cluster"}`);
        return to;
      };
    });
    const posted = path => page.waitForFunction(p => window.__posts.some(x => x.startsWith(p)), path).then(() => page.evaluate(p => window.__posts.splice(0).filter(x => x.startsWith(p)), path));
    return {context, page, posted};
  };
  for (const width of [1440, 800, 390]) {
    const {context, page, posted} = await start("/hosts", width);
    const open = async () => {
      await page.evaluate(() => { closeModal(); go("nodes"); });
      // A phone compares the hosts: the linked one is chosen, then opened.
      if (width < 561) await page.locator(`#views [data-cluster="${LINKED}"] .comparison-select`).first().click();
      await page.locator(width < 561 ? ".node-comparison-detail button:visible" : `#views [data-cluster="${LINKED}"] .host-open`, width < 561 ? {hasText: "Open host"} : {}).first().click();
      await page.waitForSelector("#nodePage");
      await page.waitForFunction(() => !document.querySelector("#nodeUptime .spin2"));
    };
    const cordon = async after => {
      const button = page.locator('button:visible', {hasText: "Host actions"}).or(page.locator("#phonePrimary:visible")).first();
      await button.click();
      await page.locator("#mbody button", {hasText: /^(Cordon|Uncordon) host$/}).click();
      const go = page.locator(".askdlg:visible button.pri, .askdlg:visible button.danger").first();
      if (await go.waitFor({timeout: 700}).then(() => true, () => false)) await go.click();
      assert.deepEqual(await posted("/api/node/cordon"), [`/api/node/cordon ${LINKED}`], `${width} px, ${after}: Host actions, then Cordon host`);
      await page.evaluate(() => closeModal());
    };
    await open();
    await cordon("the page just opened");
    // What is around the page does not turn its buttons to this cluster.
    if (width === 1440) { await page.locator("#nav .navlbl").first().click(); await cordon("a click in the sidebar"); }
    else {
      await page.locator("#hamburger").click();
      await page.locator("#navscrim").click({position: {x: width - 40, y: 450}});
      await cordon("the menu opened and closed");
      if (await page.locator("#refresh").isVisible()) {
        await page.locator("#refresh").click();
        await cordon("Refresh");
      }
    }
    await page.locator("#title").click();
    await cordon("a click on the title");
    await open();
    if (!await page.locator("button:visible", {hasText: /^Terminal$/}).count()) await page.locator(".phead summary:visible").first().click();
    await page.locator("button:visible", {hasText: /^Terminal$/}).first().click();
    assert.deepEqual(await posted("/api/node/shell/prepare"), [`/api/node/shell/prepare ${LINKED}`], `${width} px: Terminal`);
    await page.evaluate(() => closeModal());

    // The list's own bar while a linked row is held is about this cluster.
    for (const view of ["workloads", "vms", "nodes", "storage"]) {
      await page.evaluate(v => go(v), view);
      await page.waitForSelector(`#views [data-cluster="${LINKED}"]`);
      const bar = page.locator("#pagebar button:visible, .phead .page-actions button:visible, #phonePrimary:visible").first();
      if (!await bar.count()) continue;
      await page.evaluate(id => { document.querySelector(`#views [data-cluster="${id}"]`).dispatchEvent(new MouseEvent("click", {bubbles: true})); closeDetails(); closeModal(); }, LINKED);
      assert.equal(await page.evaluate(() => fleetTarget()), LINKED);
      await bar.click();
      assert.equal(await page.evaluate(() => fleetTarget()), "", `${width} px, ${view}: the page's own button`);
    }
    await context.close();
    console.log(`${width} px: a linked host's buttons act on its cluster, a list's own on this one`);
  }

  /* A download's link and the list of free addresses sit straight in the page's body, outside the
     dialog that opened them. The dialog's next request is still its row's. */
  {
    const {context, page, posted} = await start("/volumes", 1440);
    const menu = async item => {
      const row = page.locator(`#views tr[data-cluster="${LINKED}"], #views .wlcard[data-cluster="${LINKED}"]`).first();
      await row.locator("details.actionmenu summary").first().click();
      await page.locator(".actionmenu-portal button:visible", {hasText: item}).first().click();
    };
    await menu("Browse files");
    await page.locator(".askdlg button", {hasText: "Open files"}).click();  // an app is using it
    for (const round of ["first", "second"]) {
      await page.locator("#fm_pane0 .fm-row[data-name='notes.txt'] input[type=checkbox]").check();
      const download = page.waitForEvent("download");
      await page.locator("#fm_actions button:visible", {hasText: "Download"}).click();
      assert.equal(new URL((await download).url()).searchParams.get("hs_cluster"), LINKED, `the ${round} download is the linked volume's`);
      await page.locator("#fm_actions button:visible", {hasText: /^Delete$/}).click();
      await page.locator(".askdlg button", {hasText: "Delete files"}).click();
      assert.deepEqual(await posted("/api/files/delete"), [`/api/files/delete ${LINKED}`], `Download, then Delete, ${round} time`);
      await page.waitForFunction(() => !document.querySelector("#fm_pane0 .fm-row.on"));
    }
    await page.evaluate(() => { closeModal(); go("workloads"); });
    await page.waitForSelector(`#views [data-cluster="${LINKED}"]`);
    await menu(/^Edit/);
    await page.locator("#e_steps-tab-address").click();
    await page.locator("#e_net").selectOption("loadbalancer");
    await page.locator("#e_vip_mode").selectOption("manual");
    await page.locator("#e_lb_pick").selectOption("__typed");
    await page.locator("#e_vip_wrap .ipam-btn").click();
    await page.locator(".ipam-pop button[data-ip]").first().click();
    assert.match(await page.locator("#e_lb_ip").inputValue(), /^\d+\.\d+\.\d+\.\d+$/);
    await page.locator("#e_save").click();
    assert.deepEqual(await posted("/api/edit/preview"), [`/api/edit/preview ${LINKED}`], "an address picked, then Review changes");
    await context.close();
    console.log("a download and a picked address leave the dialog on its row's cluster");
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
