// The node probe is read in the background (#705): a host shows at once, says
// it is waiting for its probe, keeps its last readings when a read is missed,
// and names a probe that has missed three in a row.
import assert from "node:assert/strict";
import {chromium} from "playwright";
const base = process.env.HOMESTEAD_URL || "http://127.0.0.1:4176";
const browser = await chromium.launch({headless: true});
try {
  for (const width of [1440, 390]) {
    const context = await browser.newContext({viewport: {width, height: 1000}}), page = await context.newPage(), errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.goto(`${base}/?demo=1`);
    await page.locator('[data-widget="nodes"]').waitFor();
    // These steps paint the pages themselves; the refresh tick would paint over them.
    await page.evaluate(() => window.__loopTimer?.stop());
    await page.evaluate(async () => {
      const original = window.api, seed = structuredClone(STATE.data.ov.nodes[0]);
      const host = (name, probe, temps) => ({...structuredClone(seed), name, probe, temps, disk_issues: []});
      const nodes = [
        host("node-a", {state: "waiting", misses: 0, last_ok: null, age_s: null}, null),
        host("node-b", {state: "stale", misses: 1, last_ok: 1, age_s: 45}, {...seed.temps, cpu_c: 44, max_c: 95, max_source: "CPU package", disks: []}),
        host("node-c", {state: "unreachable", misses: 3, last_ok: 1, age_s: 600}, {...seed.temps, cpu_c: 51, max_c: 96, max_source: "CPU package", disks: []}),
      ];
      window.__probeNodes = nodes;
      window.api = async (path, opts) => {
        const answer = await original(path, opts);
        if (path === "/api/nodes") return nodes;
        if (path === "/api/overview") return {...answer, nodes, nodes_total: 3};
        return answer;
      };
      await viewDash();
    });
    const card = name => page.locator(".node-compact-host", {has: page.getByRole("button", {name, exact: true})});
    assert.match(await card("node-a").innerText(), /CPU temp\s*waiting for the probe/);
    assert.match(await card("node-b").innerText(), /44°C · max 95°C, CPU package · last reading 45 s ago/);
    assert.match(await card("node-c").innerText(), /Probe not responding/);
    assert.match(await card("node-c").locator(".node-compact-warning").innerText(),
      /^The probe on node-c has not responded the last 3 times\.$/, "the warning keeps no age of its own: the line beside it counts");
    assert.match(await card("node-c").innerText(), /51°C · max 96°C, CPU package · last reading 10 min ago/, "the last values stay, with their age");
    // The probe's warning is not a drive warning.
    assert.equal(await page.evaluate(() => nodeStorageLine(window.__probeNodes[2], 1, 0)), "1 drive");
    // Health: a stale reading still raises a temperature insight; an unreachable probe's old one does not.
    await page.evaluate(() => HealthInsights.open("health"));
    await page.waitForFunction(() => document.querySelector("#clusterHealth")?.textContent.includes("node-b: maximum 95°C"));
    assert.doesNotMatch(await page.locator("#clusterHealth").textContent(), /node-c: maximum/);
    assert.match(await page.locator("#clusterHealth").textContent(), /Highest temperature 95°C \(node-b/, "not node-c's old 96°C");
    await page.evaluate(() => closeModal());

    // No answer from Homestead: the probe's age goes on counting by the browser's clock when a refresh
    // fails, moves only that text (the same nodes, focus kept), and writes nothing when its words are unchanged.
    const counted = await page.evaluate(async () => {
      if (STATE.view !== "dash") await go("dash");
      await viewDash();                             // the Dashboard as the first step painted it
      const card = [...document.querySelectorAll(".node-compact-host")].find(c => c.innerText.includes("node-b"));
      const span = card.querySelector('[data-live-age="probe"]');
      const before = span.textContent;
      const name = card.querySelector("button.linkish");
      name.focus();
      const realFetch = window.fetch, realNow = Date.now;
      let writes = [], ticks = 0;
      const realTick = window.paintLiveAges;
      window.paintLiveAges = () => { ticks++; return realTick(); };   // each failed refresh must reach the tick
      const watch = new MutationObserver(list => writes.push(...list));
      watch.observe(document.querySelector("#views"), {subtree: true, childList: true, characterData: true, attributes: true});
      try {
        window.fetch = () => Promise.reject(new TypeError("Failed to fetch"));
        Date.now = () => realNow() + 120_000;
        const worked = await refresh(true);
        await new Promise(done => setTimeout(done, 100));
        const moved = {worked, before, after: span.textContent, same: card.querySelector('[data-live-age="probe"]') === span,
          focused: document.activeElement === name, wrote: writes.length, firstTicks: ticks};
        writes = [];
        await refresh(true);                       // a second failed tick, no time passing
        await new Promise(done => setTimeout(done, 100));
        moved.quiet = writes.length === 0;
        moved.secondTicks = ticks - moved.firstTicks;
        return moved;
      } finally { watch.disconnect(); window.paintLiveAges = realTick; window.fetch = realFetch; Date.now = realNow; }
    });
    assert.equal(counted.worked, false, "the refresh got no answer");
    assert.equal(counted.before, "last reading 45 s ago");
    assert.equal(counted.after, "last reading 3 min ago", "the age counted on with no answer");
    assert.ok(counted.same && counted.focused, "the same node, with focus kept");
    assert.ok(counted.firstTicks === 1 && counted.secondTicks === 1, `each failed refresh reached the tick once (${JSON.stringify(counted)})`);
    assert.ok(counted.wrote > 0 && counted.quiet, `a changed age is written, an unchanged one is not (${JSON.stringify(counted)})`);

    // Hosts as cards: the temperature line waits, and a PROBE line gives the age.
    await page.evaluate(async () => { localStorage.setItem("homestead.layout.nodes", "cards"); await viewNodes(); });
    await page.waitForFunction(() => document.querySelector(".phead h2")?.innerText.trim() === "Hosts");
    const hosts = await page.locator("#views").innerText();
    assert.match(hosts, /TEMP\s*waiting for the probe/);
    assert.match(hosts, /PROBE\s*last reading 45 s ago/);
    assert.match(hosts, /PROBE\s*not answering · last reading 10 min ago/);
    // Hosts compared in rows: the same words in the temperature row.
    await page.evaluate(async () => { localStorage.setItem("homestead.layout.nodes", "rows"); await viewNodes(); });
    await page.waitForFunction(() => document.querySelector(".node-comparison"));
    const rows = await page.locator("#views").innerText();
    assert.match(rows, /waiting for the probe/);
    // The table's notes are hidden on a phone, as all of its notes are.
    if (width > 600) assert.match(rows, /last reading 45 s ago/);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true);
    assert.deepEqual(errors, []);
    console.log(`Node probe states passed at ${width}px`);
    await context.close();
  }
} finally {
  await browser.close();
}
