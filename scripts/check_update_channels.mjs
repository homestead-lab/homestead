// Channel selection saves the preference and checks for a release, without
// installing anything. Check both settings and the dialog at phone width too.
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { chromium } from "playwright";

const output = "release-assets/pages";
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ headless: true });
try {
  for (const width of [1440, 375]) for (const theme of ["dark", "light"]) {
    const page = await browser.newPage({ viewport: { width, height: 1000 } });
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.addInitScript(theme => {
      localStorage.setItem("homestead.settings", JSON.stringify({ theme, motion: "off", refresh: 60 }));
    }, theme);
    await page.goto((process.env.HOMESTEAD_URL || "http://127.0.0.1:4173") + "/?demo=1", { waitUntil: "networkidle" });
    await page.evaluate(() => { settingsTab("updates"); go("settings"); });
    const automatic = page.locator("#automaticUpdates");
    await automatic.waitFor({state:"visible"});
    for (const [key, summary] of [["","Automatic updates are off"], ["security","Security updates only"],
      ["cluster","Security first, then cluster updates"], ["security","Tested cluster updates only"],
      ["security","Security first, then cluster updates"]]) {
      if (key) await automatic.locator(`label.toggle:has(#automatic_${key})`).click();
      assert.ok((await automatic.innerText()).includes(summary));
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 2), false);
    }
    await automatic.screenshot({ path: `${output}/automatic-updates-${width}-${theme}.png` });
    await automatic.locator("#previewAutomatic").click();
    const calendar = page.locator("#mbody .sc-preview");
    await calendar.waitFor({state:"visible"});
    assert.ok(await calendar.locator(".sc-row").count() >= 3);
    assert.ok(await calendar.locator(".sc-bar.sc-monitor").count() >= 2);
    assert.equal(await calendar.evaluate(el => el.scrollWidth > el.clientWidth + 1), false);
    const first = calendar.locator(".sc-lane time").first();
    const initial = await first.innerText();
    await calendar.locator(".sc-duration").selectOption("45");
    assert.notEqual(await first.innerText(), initial);
    await page.keyboard.press("Escape");
    await calendar.waitFor({state:"hidden"});
    assert.equal(await page.evaluate(() => !!window.__demoAutomatic), false);
    assert.ok(await automatic.locator("#automatic_cluster").isChecked());
    await automatic.locator("#saveAutomatic").click();
    await page.getByRole("button", {name:"Save schedule", exact:true}).last().click();
    await page.waitForFunction(() => window.__demoAutomatic?.security && window.__demoAutomatic?.cluster);
    await automatic.locator("#automaticSave").waitFor({state:"hidden"});
    const picker = page.locator("#homesteadUpdateCard select[aria-label='Homestead release channel']");
    await picker.waitFor();
    assert.equal(await picker.inputValue(), "prod");
    await page.evaluate(() => {
      window.channelCalls = [];
      const realApi = api;
      window.api = async (path, opts) => { channelCalls.push(path); return realApi(path, opts); };
    });
    await picker.selectOption("dev");
    await page.waitForFunction(() => STATE.data.appSettings?.updates?.channel === "dev" && STATE.data.imageUpdates?.channel === "dev" && !HOMESTEAD_CHANNEL_SAVING);
    const {candidate_tag: offer, deployed} = await page.evaluate(() => STATE.data.imageUpdates.workloads.find(w => w.homestead === "self").images[0]);
    assert.match(offer, /^\d+\.\d+\.\d+-dev\.[1-9]\d*$/);
    assert.notEqual(offer, deployed.split(":").at(-1));
    assert.ok((await page.locator("#homesteadUpdateCard").innerText()).includes(`Update to ${offer}`));
    assert.equal(await picker.inputValue(), "dev");
    assert.ok(!(await page.evaluate(() => channelCalls)).some(path => /\/(apply|rollback)$/.test(path)));
    await page.addStyleTag({ content: "#jobTray,#toast{display:none!important}" });
    await picker.scrollIntoViewIfNeeded();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 2);
    assert.equal(overflow, false, `settings overflow at ${width}/${theme}`);
    await page.screenshot({ path: `${output}/update-channel-${width}-${theme}.png`, fullPage: true });
    await picker.selectOption("prod");
    await page.waitForFunction(() => STATE.data.imageUpdates?.channel === "prod" && !HOMESTEAD_CHANNEL_SAVING);
    await page.evaluate(() => homesteadUpdateDialog());
    const modalPicker = page.locator("#hsUpdateBody select[aria-label='Homestead release channel']");
    await modalPicker.waitFor();
    // Linked clusters: one list, each tickbox beside its own cluster's name,
    // and the button saying which clusters it updates.
    await page.waitForFunction(() => document.querySelectorAll("#hsUpdateBody .hs-cluster").length >= 3);
    const rows = await page.locator("#hsUpdateBody .hs-cluster").evaluateAll(els => els.map(el => {
      const box = el.querySelector("input")?.getBoundingClientRect(), name = el.querySelector(".hs-cluster-name b").getBoundingClientRect();
      return { name: el.querySelector(".hs-cluster-name b").textContent, left: box && box.right <= name.left, level: box && Math.abs(box.top - name.top) < 14 };
    }));
    for (const row of rows) assert.ok(row.left && row.level, `the tickbox sits beside ${row.name} at ${width}px`);
    const button = () => page.locator("#hsUpdateBody .ui-actions-end .btn.pri").textContent();
    assert.match(await button(), /^Update to /);
    await page.locator("#hsUpdateBody .hs-cluster", { hasText: "Branch office" }).locator("input").check();
    assert.equal(await button(), "Update 2 clusters");
    await page.locator("#hsUpdateBody .hs-cluster", { hasText: "Branch office" }).locator("input").uncheck();
    assert.equal(await modalPicker.inputValue(), "prod");
    await modalPicker.selectOption("dev");
    await page.waitForFunction(() => STATE.data.imageUpdates?.channel === "dev" && !HOMESTEAD_CHANNEL_SAVING);
    assert.equal(await modalPicker.inputValue(), "dev");
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 2), false);
    assert.deepEqual(errors, [], `page errors at ${width}/${theme}`);
    await page.close();
    console.log(`Update channels passed at ${width}px, ${theme}`);
  }
} finally { await browser.close(); }
