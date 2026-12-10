// The Dashboard shows one warning (#506): a degraded cluster, chart history
// that could not load and a layout that could not refresh are one UI.callout,
// with its icon and role="alert", not a banner and two warning boxes. Saved
// history that fails shows as the Over time card's error state.
import assert from 'node:assert/strict';
import {chromium} from 'playwright';
import {mkdir} from 'node:fs/promises';
const base=process.env.HOMESTEAD_URL || 'http://127.0.0.1:4173',out=process.env.DASH_WARNING_SCREENSHOTS || 'release-assets/dashboard-warning';
await mkdir(out,{recursive:true});const browser=await chromium.launch({headless:true});
try{for(const width of [1440,390]){
 const page=await browser.newPage({viewport:{width,height:1000}}),errors=[];page.on('pageerror',e=>errors.push(e.message));
 await page.goto(`${base}/?demo=1&demo-scenario=critical`);await page.locator('[data-widget="nodes"]').waitFor();
 await page.evaluate(async()=>{
  window.__loopTimer?.stop();const original=window.api;
  window.api=async(path,opts)=>{
   if(path==='/api/history'||path.startsWith('/api/history/long'))throw new Error('history store unreachable');
   if(path==='/api/auth/preferences/dashboard')throw new Error('preferences unreachable');
   return original(path,opts);
  };Dashboard.invalidate();await Dashboard.load();await viewDash();await historyPaint({fresh:true});
 });
 const views=page.locator('#views');
 await views.locator('.dash-alert').waitFor();
 assert.equal(await views.locator('.clusteralert, .note.warn').count(),0,'no hand-built banner or warning boxes');
 const alerts=views.locator('.ui-callout.warn, .ui-callout.bad').filter({hasNot:page.locator('#historyCard *')});
 assert.equal(await views.locator('.dash-alert .ui-callout').count(),1,'one callout');
 assert.equal(await alerts.evaluateAll(els=>els.filter(el=>!el.closest('#historyCard')).length),1,'the page shows one warning');
 const callout=views.locator('.dash-alert .ui-callout');
 assert.equal(await callout.getAttribute('role'),'alert');
 assert.equal(await callout.locator('.ui-callout-icon').count(),1);
 // The banner is a summary bar: every concern is in it, open or closed.
 assert.equal(await callout.locator('.ui-notice, .ui-notice-whole').count()>0,true,'a summary bar');
 const said=await callout.textContent();
 assert.match(said,/Cluster needs attention/);assert.match(said,/history/i);assert.match(said,/layout/i);
 await page.locator('#historyCard .ui-error, #historyCard .history-error').first().waitFor();
 assert.equal(await page.locator('#historyCard .note.warn').count(),0,'the Over time card shows its own error state');
 await page.screenshot({path:`${out}/dashboard-warning-${width}.png`});
 await callout.getByRole('button',{name:'Review'}).click();await page.locator('#clusterHealth').waitFor();
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
 // The disk holding the last copy belongs in the visible headline, including on a phone.
 const headline='archive rebuild failed 33 times. Its only complete copy is on source/sda, which reports 1 pending sector.';
 await page.evaluate(async title=>{
   const read=window.api;
   const failure={headline:title,count:33,advice:'Preserve the snapshot chain.',reason:'read error'};
   const detail='Current attempt 51%. Preserve the snapshot chain. Latest error: read error';
   window.api=async(path,opts)=>{
     const data=await read(path,opts);
     if(path==='/api/overview')return {...data,health:'critical',health_issues:[{kind:'Volume',name:'archive',severity:'critical',rebuild_failed:true,headline:title,detail,reason:title+' '+detail,retry_pct:51}]};
     if(path==='/api/volumes')return [{...data[0],pvc_name:'archive',rebuild_failure:failure,rebuild:{pct:51,replicas:1},restore:null}];
     if(path==='/api/alerts')return {...data,active:[{key:'health:Volume:archive',title,body:detail,severity:'critical'}]};
     return data;
   };
   await go('dash');
 },headline);
 await callout.getByText(headline,{exact:true}).waitFor();
 await callout.getByText('Current attempt 51%',{exact:true}).waitFor();
 await page.evaluate(()=>go('storage'));
 const copies=page.locator('.voltable .volcopies');
 await copies.getByText(headline,{exact:false}).first().waitFor();
 assert.match(await copies.innerText(),/Current attempt 51%/);
 await page.getByRole('button',{name:'Open details for archive'}).click();
 await page.getByRole('alert').getByText(headline,{exact:true}).waitFor();
 await page.evaluate(()=>pwaAlertsDialog());
 await page.locator('#pwaAlertsDialog').getByText(headline,{exact:true}).waitFor();
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
 assert.deepEqual(errors,[]);await page.close();console.log(`Dashboard one warning passed at ${width}px`);
}}finally{await browser.close();}
