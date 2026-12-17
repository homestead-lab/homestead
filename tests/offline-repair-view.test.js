const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");

function world() {
  const calls = [], fields = {}, w = {
    console, $:id => fields[id], esc:s => String(s), toast(){}, refresh(){},
    modal() { fields["#modal"] = {classList:{contains:()=>false}}; fields["#offlineRepair"] = {innerHTML:""}; },
    async api(url,opts) {
      const b = JSON.parse(opts.body); calls.push({url,b});
      if (url.endsWith("apply")) return {detail:"Requested."};
      return {volume:b.volume, action:b.action, claim:"lab/archive", allowed:true, capacity_token:"signed", actual:1024, floor:20, disks:[]};
    }
  };
  w.window=w; vm.createContext(w);
  for (const file of ["ui","views-storage-repair"]) vm.runInContext(fs.readFileSync("web/js/"+file+".js","utf8"),w);
  w.volumeOfflineRepair("old","Archive");
  return {w,fields,calls};
}

test("rebuild requires its own warning and exact original identity and submits only once", async()=>{
  const {w,fields,calls}=world();
  await w.offlineRepairPreview("rebuild");
  fields["#repairAck"]={checked:false}; fields["#repairClaim"]={value:"lab/archive",dataset:{typedExpect:"lab/archive"}};
  await w.offlineRepairApply();
  fields["#repairAck"].checked=true; fields["#repairClaim"].value="lab/replacement";
  await w.offlineRepairApply();
  assert.equal(calls.length,1);
  fields["#repairClaim"].value="lab/archive";
  await Promise.all([w.offlineRepairApply(),w.offlineRepairApply()]);
  assert.equal(calls.length,2);
  assert.equal(calls[1].b.volume,"old");
  assert.equal(calls[1].b.capacity_token,"signed");
});

test("a closed or reopened review ignores a late inspection", async()=>{
  const {w,fields}=world();
  let finish;
  w.api=()=>new Promise(resolve=>{finish=resolve;});
  const reading=w.offlineRepairPreview("rebuild");
  w.volumeOfflineRepair("other","Other");
  const current=fields["#offlineRepair"].innerHTML;
  finish({volume:"old",action:"rebuild",claim:"lab/archive",allowed:true,capacity_token:"old",disks:[]});
  await reading;
  assert.equal(fields["#offlineRepair"].innerHTML,current);
  assert.equal(w.offlineRepairReady(),false);
});

test("readable blocks and insufficient capacity have no write confirmation", async()=>{
  const {w,fields}=world();
  w.api=async()=>({volume:"old",action:"rebuild",claim:"lab/archive",actual:432*2**30,floor:20,allowed:false,
    disks:[{host:"node3",disk:"hdd",usable:360*2**30,short:72*2**30,logical_short:0,fits:false}]});
  await w.offlineRepairPreview("rebuild");
  assert.match(fields["#offlineRepair"].innerHTML,/72.00 GiB more free space/);
  assert.doesNotMatch(fields["#offlineRepair"].innerHTML,/id="repairGo"/);
  w.volumeOfflineRepair("old","Archive");
  for(const [id,value] of Object.entries({repairSnapshot:"volume-snap-base.img",repairDevice:"sda",repairBlock:"0",repairSector:"64"})) fields["#"+id]={value};
  w.api=async()=>({volume:"old",action:"block",claim:"lab/archive",allowed:false,readable:true,views:2,checksum:"abc"});
  await w.offlineRepairPreview("block");
  assert.match(fields["#offlineRepair"].innerHTML,/block is readable/);
  assert.doesNotMatch(fields["#offlineRepair"].innerHTML,/id="repairGo"/);
});
