// Demo-only browser check (#486): a dialog takes focus when it opens, keeps
// Tab inside it, keeps focus and says what changed when it redraws, gives
// focus back when it closes, and its ✕ is a named button.
import assert from "node:assert/strict";
import { chromium } from "playwright";
const base = process.env.HOMESTEAD_URL || "http://127.0.0.1:4173";

const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.goto(`${base}/networking?demo=1&tab=vips`, { waitUntil: "networkidle" });
  const inDialog = () => page.evaluate(() => !!document.activeElement?.closest(".modalbox"));

  // Open a dialog from a button the keyboard reached.
  const opener = page.getByRole("button", { name: /Add virtual IP/ }).first();
  await opener.focus();
  const openerId = await opener.evaluate(el => { el.dataset.focusCheck = "opener"; return el.outerHTML.slice(0, 60); });
  await opener.press("Enter");
  await page.locator('#modal:not(.hidden) [role="dialog"][aria-modal="true"][aria-labelledby~="mtitle"]').waitFor();
  assert.equal(await inDialog(), true, `focus moves into the dialog opened by ${openerId}`);

  // Tab and Shift+Tab stay inside.
  for (let i = 0; i < 25; i++) { await page.keyboard.press("Tab"); assert.equal(await inDialog(), true, `Tab ${i + 1} stays in the dialog`); }
  for (let i = 0; i < 25; i++) { await page.keyboard.press("Shift+Tab"); assert.equal(await inDialog(), true, `Shift+Tab ${i + 1} stays in the dialog`); }

  // The ✕ is a button named Close, and closing gives focus back.
  const close = page.getByRole("button", { name: "Close", exact: true }).first();
  assert.equal(await close.evaluate(el => el.tagName), "BUTTON");
  await page.keyboard.press("Escape");
  await page.locator("#modal.hidden").waitFor({ state: "attached" });
  assert.equal(await page.evaluate(() => document.activeElement?.dataset?.focusCheck), "opener", "focus returns to the opener");

  // Toasts are announced; an error stays until it is dismissed or the
  // person acts again, and never takes a click meant for what is under it.
  assert.equal(await page.locator("#toast").getAttribute("aria-live"), "polite");
  await page.evaluate(() => toast("Could not save: timed out", "bad"));
  await page.waitForTimeout(4600);
  const error = page.locator('#toast [role="alert"]');
  assert.equal(await error.count(), 1, "the error is still there after the usual 4.2 s");
  await error.getByRole("button", { name: "Dismiss" }).click();
  assert.equal(await error.count(), 0);
  await page.evaluate(() => toast("Could not save: timed out", "bad"));
  const text = await error.locator("span").boundingBox();
  assert.equal(await page.evaluate(({ x, y }) => !!document.elementFromPoint(x, y)?.closest("#toast"), { x: text.x + text.width / 2, y: text.y + text.height / 2 }), false,
    "a click on the toast's text reaches what is under it");
  await page.mouse.click(10, 300);
  assert.equal(await error.count(), 0, "the next click elsewhere clears the error");

  // A dialog that redraws its body keeps focus inside it: on the redrawn
  // Try again, else on the title; a new heading is read out politely.
  await page.evaluate(() => modal("Ports · host-a", UI.error("timed out", { retry: "void 0", dialog: true })));
  await page.getByRole("button", { name: "Try again" }).focus();
  await page.evaluate(() => { document.getElementById("mbody").innerHTML = UI.error("timed out", { retry: "void 0", dialog: true }); });
  assert.equal(await page.evaluate(() => document.activeElement?.closest("#mbody") && document.activeElement.textContent.trim()), "Try again",
    "focus stays on the redrawn Try again");
  await page.evaluate(() => { document.getElementById("mbody").innerHTML = "<h3>Open ports</h3><p>22, 443</p>"; });
  assert.equal(await page.evaluate(() => document.activeElement?.id), "mtitle", "with the button gone, focus is on the title");
  const status = page.locator('#modal [role="status"][aria-live="polite"]');
  await page.waitForFunction(() => document.querySelector('#modal [role="status"]')?.textContent === "Open ports");
  assert.equal(await status.evaluate(el => !el.closest("#mbody") && el.getClientRects().length > 0 && el.getBoundingClientRect().width <= 1), true,
    "the status line sits in the dialog, outside the body, out of sight");
  await page.evaluate(() => { document.getElementById("mbody").innerHTML = '<h3>Ready<span hidden>old text</span><span aria-hidden="true">icon</span></h3>'; });
  await page.waitForFunction(() => document.getElementById("mstatus").textContent === "Ready");
  await page.evaluate(() => { document.getElementById("mbody").innerHTML = UI.callout("warn","Failed","Check again"); });
  await page.waitForFunction(() => !document.getElementById("mstatus").textContent);
  await page.evaluate(() => {
    STATE.data.ipam = {subnets:["A","B"].map((name,i) => ({name,cidr:"192.0."+i+".0/24"}))};
    ipamSubnets();
  });
  const remove = page.locator("#is_rows").getByRole("button", { name: "Remove" });
  await remove.nth(1).press("Enter");
  assert.equal(await page.evaluate(() => document.activeElement.id), "mtitle");
  await page.keyboard.press("Enter");
  assert.equal(await remove.count(), 1, "Enter never removes the other subnet");
  await page.evaluate(() => modal("Ports · host-a", ""));
  // A text field redrawn while a person types keeps the caret where it was.
  const field = '<input id="testCaret" value="hello">';
  await page.evaluate(html => { document.getElementById("mbody").innerHTML = html; }, field);
  await page.locator("#testCaret").focus();
  await page.keyboard.press("End");
  await page.evaluate(html => { document.getElementById("mbody").innerHTML = html; }, field);
  await page.keyboard.type("XY");
  assert.equal(await page.locator("#testCaret").inputValue(), "helloXY", "typing goes on after the redraw where it was");
  await page.evaluate(() => closeModal());     // typed text would make Escape ask first
  await page.locator("#modal.hidden").waitFor({ state: "attached" });
  assert.equal(await status.textContent(), "", "closing clears it");
  assert.deepEqual(errors, []);

  // ask() and askText() fit their box: the button bar reached 4px past each
  // side of it, so every confirm had a horizontal scrollbar (#833).
  for (const [width, height] of [[1280, 900], [390, 844]]) {
    const sized = await browser.newPage({ viewport: { width, height } });
    const sizedErrors = [];
    sized.on("pageerror", error => sizedErrors.push(error.message));
    await sized.goto(`${base}/?demo=1`, { waitUntil: "networkidle" });
    for (const open of ['ask("Discard your changes to Add a host?", { title: "Unsaved changes", ok: "Discard changes", cancel: "Keep editing", danger: true })',
      'askText("Name the snapshot", "nightly", { title: "Take a snapshot" })']) {
      await sized.evaluate(`void ${open}`);   // not awaited: ask() resolves only once answered
      const box = sized.locator(".askbox");
      await box.waitFor();
      const { scroll, client } = await box.evaluate(el => ({ scroll: el.scrollWidth, client: el.clientWidth }));
      assert.ok(scroll <= client, `${open.split("(")[0]}() at ${width}px scrolls sideways: ${scroll} > ${client}`);
      await sized.keyboard.press("Escape");
      await box.waitFor({ state: "detached" });
    }
    // A disabled action explains the next required step. Following the
    // shortcut must never grant consent or edit a field on the user's behalf.
    await sized.evaluate(() => modal("Review changes", UI.sectionForm("testReview", [
      {key:"overview", title:"Summary", html:UI.callout("warn","Optional warning","Read before continuing")
        + '<div style="display:none"><input required></div>'},
      {key:"confirm", title:"Risks", html:UI.more("Details", UI.ack("testConsent","Allow the restart",
        {onchange:"document.getElementById('testApply').disabled=!this.checked"}))}
    ], UI.button("Apply", "", {kind:"pri", id:"testApply", disabled:true}), {always:true})));
    const shortcut = sized.locator("#mbody .dialog-requirement");
    await shortcut.waitFor();
    assert.match(await shortcut.innerText(), /Risks/);
    await sized.evaluate(() => toast("A background check failed", "bad"));
    const banner = await sized.locator("#toast [role=alert]").boundingBox();
    const footer = await sized.locator("#mbody .stepper-foot").boundingBox();
    assert.ok(banner.y + banner.height <= footer.y || banner.x >= footer.x + footer.width
      || banner.y >= footer.y + footer.height, "a notification leaves the dialog actions visible");
    await shortcut.press("Enter");
    const consent = sized.locator("#testConsent");
    await consent.waitFor();
    assert.ok(await consent.evaluate(el => document.activeElement === el && !el.checked));
    assert.ok(await sized.locator("#testApply").isDisabled());
    await consent.check();
    await shortcut.waitFor({state:"detached"});
    assert.ok(await sized.locator("#testApply").isEnabled());
    assert.equal(await sized.locator("#mtools select").count(),0,"no second navigator beside a section rail");
    // A long legacy dialog, and a redraw, exercise the shared shell without
    // requiring any specific feature to opt into it.
    await sized.evaluate(() => {
      const help = '<p class="ui-help">Keep the same volume name when moving it. The original remains available for recovery after the copy has completed.</p>';
      modal("Volume settings", '<div class="sec">Destination</div><input id="testDraft" value="draft">' + help
        + '<div class="sec">Storage</div>' + help + '<div style="height:120vh"></div>'
        + UI.more("Checks", "More information") + UI.actions(UI.cancel()));
    });
    const jump = sized.getByRole("combobox", {name:"Jump to section"});
    await jump.waitFor();
    const help = sized.locator("#mtools button");
    await help.waitFor();
    assert.equal(await sized.locator("#mbody .ui-prose-more:visible").count(),0);
    await help.click();
    assert.equal(await sized.locator("#mbody .ui-prose-rest:visible").count(),2);
    await help.click();
    await jump.selectOption({label:"Checks"});
    assert.ok(await sized.locator("#mbody details").evaluate(el => el.open && el.contains(document.activeElement)));
    assert.equal(await sized.locator("#testDraft").inputValue(),"draft");
    await sized.evaluate(() => { document.getElementById("mbody").innerHTML = UI.lead("Ready"); });
    await sized.locator("#mtools").waitFor({state:"hidden"});
    assert.deepEqual(sizedErrors, [], `no page errors at ${width}px`);
    await sized.close();
  }
  console.log("Dialog focus, redraws, prompts, notifications, consent, section navigation and detail controls passed at desktop and phone widths.");
} finally { await browser.close(); }
