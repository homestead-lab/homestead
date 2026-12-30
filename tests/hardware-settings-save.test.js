"use strict";

const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");

function form() {
  const controls = [], sent = [];
  const card = {querySelectorAll: () => controls};
  const dirty = new Set();
  const page = { STATE:{settingsDirty:dirty}, settingsDirtyPaint() {},
    $: id => id === "#lhSettingsCard" ? card : controls.find(el => "#" + el.id === id),
    api: async (path, init) => {
      const body = JSON.parse(init.body);
      sent.push([path, body]);
      if (path === page.fail) throw new Error("Offline");
      return {ok:true,...body};
    }};
  function edit(id, initial, value) {
    const box = typeof value === "boolean";
    const el = {id, dataset:{saved:String(initial)}, type:box ? "checkbox" : "number",
      checked:box && value, value:String(value), reportValidity:() => true, disabled:false};
    if (initial !== value) dirty.add("lh:" + id);
    controls.push(el);
    return el;
  }
  page.window = page;
  vm.runInNewContext(fs.readFileSync("web/js/views-storage-allocation.js","utf8"),page);
  return {page,edit,dirty,sent};
}

test("a storage save sends just the changed limit and never replays an untouched policy",async () => {
  const {page,edit,sent} = form();
  edit("lh_over",100,100);
  edit("lh_min",25,20);
  edit("lh_offline",true,true);
  edit("lh_cleanup",false,false);
  await page.lhSettingsSave();
  assert.deepEqual(sent,[["/api/longhorn/settings",{minimal_available:20}]]);
});

test("recovery reserve is opt-in and never changes the ordinary limit",async () => {
  const {page,edit,sent} = form();
  edit("lh_min",20,20);
  edit("lh_recovery",0,5);
  await page.lhSettingsSave();
  assert.deepEqual(sent,[["/api/longhorn/settings",{recovery_minimum:5}]]);
});

test("cleanup alone has a single write and a specific confirmed result",async () => {
  const {page,edit,sent} = form();
  edit("lh_cleanup",true,false);
  assert.equal(await page.lhSettingsSave(),"Automatic cleanup disabled");
  assert.deepEqual(sent,[["/api/longhorn/replica-cleanup/setting",{enabled:false}]]);
});

test("a partial save retains only unconfirmed changes and retries only those",async () => {
  const {page,edit,dirty,sent} = form();
  edit("lh_offline",false,true);
  const cleanup = edit("lh_cleanup",false,true);
  page.fail = "/api/longhorn/replica-cleanup/setting";
  await assert.rejects(page.lhSettingsSave(),/1 storage change saved.*Offline/);
  assert.deepEqual([...dirty],["lh:lh_cleanup"]);
  assert.equal(cleanup.disabled,false);
  page.fail = "";
  await page.lhSettingsSave();
  assert.equal(dirty.size,0);
  assert.deepEqual(sent.map(([path]) => path),["/api/longhorn/offline-rebuilding",
    "/api/longhorn/replica-cleanup/setting","/api/longhorn/replica-cleanup/setting"]);
});

test("an invalid number prevents any write, including a separate cleanup request",async () => {
  const {page,edit,sent} = form();
  edit("lh_cleanup",false,true);
  edit("lh_min",25,"").reportValidity = () => false;
  await assert.rejects(page.lhSettingsSave(),/highlighted storage setting/);
  assert.deepEqual(sent,[]);
});
