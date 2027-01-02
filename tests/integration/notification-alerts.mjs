import assert from "node:assert/strict";
import {chromium} from "playwright";
import {mkdir} from "node:fs/promises";
const base=process.env.HOMESTEAD_URL || "http://127.0.0.1:4176",out=process.env.ALERT_SCREENSHOTS || "release-assets/alert-review";await mkdir(out,{recursive:true});
async function checkHostAlertReviews(page) {
  await page.evaluate(() => {
    const original = window.api;
    window.hostAlertWrites = [];
    window.api = (path, options) => {
      if (path === "/api/alerts") return Promise.resolve({active:[
        {key:"hostos:harvester-node1:security", title:"Security updates for the first host", severity:"degraded",
          href:"/nodes?node=harvester-node1&section=hostos&panel=package-updates"},
        {key:"hostos:harvester-node2:reboot", title:"Restart the second host", severity:"info",
          href:"/nodes?node=harvester-node2&section=hostos&panel=restart"}
      ]});
      if (options?.method === "POST" && ["/api/os-updates/start","/api/node/power"].includes(path)) {
        window.hostAlertWrites.push(path);
        throw Error("Review attempted a host change");
      }
      return original(path, options);
    };
  });
  for (const [alert, title, form, host] of [
    ["Security updates for the first host", "Security updates · harvester-node1", "#osu_review_go", "harvester-node1"],
    ["Restart the second host", "Restart", "#pw_confirm", "harvester-node2"]
  ]) {
    await page.evaluate(() => pwaAlertsDialog());
    await page.locator("#pwaAlertsDialog .ui-insight-row").filter({hasText:alert}).getByRole("button",{name:"Review",exact:true}).click();
    await page.locator(form).waitFor();
    const shown = await page.locator("#mtitle").textContent();
    assert.ok(shown.includes(title) && shown.includes(host), shown);
    assert.equal(new URL(page.url()).searchParams.get("node"), host);
    assert.equal(new URL(page.url()).searchParams.has("panel"), false);
    await page.evaluate(() => closeModal());
  }
  assert.deepEqual(await page.evaluate(() => window.hostAlertWrites), []);
}

const browser=await chromium.launch({headless:true});
try{for(const width of [1440,390,320])for(const theme of ["dark","light"]){
 const context=await browser.newContext({viewport:{width,height:1000}}),page=await context.newPage(),errors=[];page.on("pageerror",e=>errors.push(e.message));
 await page.goto(`${base}/?demo=1&demo-scenario=incidents`);await page.waitForSelector(".dashboard-widget");
 await page.evaluate(async theme=>{SET.theme=theme;applySettings();await pwaAlertsDialog();},theme);
 await page.waitForSelector("#pwaAlertsDialog .ui-insight-row");assert.equal(await page.locator('#pwaAlertsDialog > .ui-insight-list .ui-insight-row').count(),3);
 // Held while a host restarts: one closed line, apart from the raised alerts.
 assert.equal(await page.locator('#pwaAlertsDialog details[data-disclosure^="alerts-expected:"]:not([open])').count(),1);
 await page.locator('#pwaAlertsDialog .ui-insight-row',{hasText:'24 reallocated'}).getByRole('button',{name:'Acknowledge',exact:true}).click();await page.waitForFunction(()=>document.querySelector('#pwaAlertsDialog details[data-disclosure="alerts-acknowledged"]')?.textContent.includes('24 reallocated'));
 assert.equal(await page.locator('#pwaAlertsDialog > .ui-insight-list .ui-insight-row').count(),2);
 await page.locator('#pwaAlertsDialog details[data-disclosure="alerts-acknowledged"] > summary').click();await page.waitForTimeout(180);
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
 await page.locator('.modalbox').screenshot({path:`${out}/acknowledged-${theme}-${width}.png`});
 await page.getByRole('button',{name:'Undo',exact:true}).click();await page.waitForFunction(()=>document.querySelectorAll('#pwaAlertsDialog > .ui-insight-list .ui-insight-row').length===3);
 await page.locator('.ui-actions').getByRole('button',{name:'Close',exact:true}).click();await page.evaluate(()=>{settingsTab('device');go('settings');});
 await page.getByRole('button',{name:'Review alerts',exact:true}).waitFor();await page.getByRole('button',{name:'Review alerts',exact:true}).click();
 await page.waitForSelector('#pwaAlertsDialog .ui-insight-row');
 if (theme === "dark" && width !== 320) await checkHostAlertReviews(page);
 await page.evaluate(()=>{stopAuthenticatedWork();});
 assert.equal(await page.evaluate(()=>PWA_ALERTS.report),null,'signout clears account alerts');
 assert.deepEqual(errors,[]);console.log(`Alert acknowledgement passed ${width}px ${theme}`);await context.close();
}}finally{await browser.close();}
