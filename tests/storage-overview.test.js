"use strict";
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const scope = vm.createContext({esc:String,jsq:JSON.stringify,volumeKey:v=>v.site ? v.site.id+"/"+v.name : v.name,UI:{callout:(_kind,title,body)=>title+body}});
vm.runInContext(fs.readFileSync(path.join(__dirname,"../web/js/views-storage-overview.js"),"utf8"),scope);
const gib = 1024 ** 3;
const disk = (node,free) => ({node, path:"/data", disk_id:node,capacity_bytes:100*gib,free_bytes:free*gib});
const copy = node => ({node,whole:true,disk_id:node});
const first = {name:"v1",pvc_name:"files",namespace:"lab",filesystem:{used_gb:10},actual_gb:15,
  copies:[copy("a"),copy("b")],space_bytes:{head:5*gib,snapshots:10*gib,system:6*gib,scheduled:4*gib,merging:3*gib}};

test("counts physical copies once, keeps per-disk limits, and never adds file usage or subsets",()=>{
  const st = scope.storageDiskRows({minimum_free_pct:20,disks:[disk("b",75),disk("a",20)]},[first]);
  const c=st.cluster;
  assert.equal(c.capacity,200);
  assert.equal(c.free,95);
  assert.equal(c.risks.length,1);
  assert.equal(c.risks[0].node,"a");
  assert.equal(c.floor,null);
  assert.equal(c.other,75);
  assert.equal(c.rows.length,1);
  assert.equal(c.rows[0].amount,30);
  assert.equal(c.snapshots,20);
  assert.equal(c.normal,10);
  const html=scope.storageSpacePanel(c);
  assert.match(html,/Scheduled snapshots hold 8 GiB/);
  assert.match(html,/Current writes/);
  assert.match(html,/Other or unmeasured/);
  assert.match(html,/Review a/);
  assert.match(scope.storageSpacePanel(st.disks[0]),/Free at least 0.1 GiB/);
});

test("cannot assign physical data to a failed copy or a different disk",()=>{
  const st=scope.storageDiskRows({disks:[disk("a",60),disk("a",60),disk("b",50)]},[
    {...first,copies:[copy("a"),{...copy("b"),rebuilding:true},{...copy("a"),disk_id:"other"}]},
    {...first,name:"v2",robustness:"faulted"}]);
  assert.equal(st.duplicates,true);
  assert.equal(st.missing,1);
  assert.equal(st.cluster.rows[0].partial,true);
  assert.equal(st.cluster.rows[0].amount,15);
  assert.equal(st.cluster.rows[1].amount,null);
  assert.equal(st.cluster.used,90);
  assert.equal(st.cluster.other,75);
  assert.equal(st.disks[0].floor,null);
});

test("unavailable measurements and conflicting readings stay visible",()=>{
  const v={...first,copies:[copy("a")],space_bytes:null};
  const st=scope.storageDiskRows({disks:[disk("a",99),{...disk("b",0),free_bytes:null}]},[v]);
  assert.equal(st.cluster.known,false);
  assert.equal(st.cluster.other,null);
  assert.equal(st.cluster.unsplit,15);
  assert.match(scope.storageSpacePanel(st.disks[0]),/Usage readings differ/);
});

test("groups distinct partitions by physical drive within each host, keeping the low-space target",()=>{
  const inventory = {nodes:{
    a:[{device:"sda",kind:"SSD",longhorn:[{path:"/data/",filesystem_key:"sda1"},{path:"/archive",filesystem_key:"sda2"}]},
       {device:"nvme0n1",kind:"NVMe",longhorn:[{path:"/root",filesystem_key:"dm-0"}]}],
    b:[{device:"sda",kind:"HDD",longhorn:[{path:"/data",filesystem_key:"sda1"}]}]
  }};
  const st = scope.storageDiskRows({minimum_free_pct:20,disks:[
    disk("b",50),disk("a",50),{...disk("a",30),disk_id:"fast",path:"/root"},
    {...disk("a",10),disk_id:"partition",path:"/archive"}
  ]},[first],inventory);
  const html = scope.storageDriveList(st.disks,st.cluster);
  assert.equal(st.cluster.capacity,400);
  assert.equal(st.cluster.risks[0].path,"/archive");
  assert.match(html,/selectStorageDisk\(0\)[\s\S]*?\/archive/);
  assert.equal((html.match(/class="space-host"/g)||[]).length,2);
  assert.equal((html.match(/class="space-icon"/g)||[]).length,3);
  assert.match(html,/>SSD<[\s\S]*>NVMe<[\s\S]*>HDD</);
  assert.notEqual(scope.storageDriveIcon("SSD"),scope.storageDriveIcon("HDD"));
});

test("two folders on one filesystem keep both copy identities and just one capacity",()=>{
  const inventory={nodes:{a:[{device:"sda",kind:"SSD",longhorn:[
    {path:"/data",filesystem_key:"sda1"},{path:"/backup",filesystem_key:"sda1"}]}]}};
  const disks=[disk("a",60),{...disk("a",60),path:"/backup",disk_id:"two"}];
  const volumes=[{...first,copies:[copy("a")]},{...first,name:"two",copies:[{...copy("a"),disk_id:"two",path:"/backup"}]}];
  const st=scope.storageDiskRows({disks},volumes,inventory);
  assert.equal(st.cluster.capacity,100);
  assert.equal(st.cluster.free,60);
  assert.equal(st.cluster.rows.length,2);
  assert.equal(st.missing,0);
  disks[1].free_bytes=0;
  const conflict=scope.storageDiskRows({disks},volumes,inventory);
  assert.equal(conflict.cluster.known,false);
  assert.equal(conflict.duplicates,true);
});

test("unknown drive type stays unknown and striped volumes have explicit labels and sidebar actions",()=>{
  const v={...first,site:{id:"east"},copies:[copy("a")],space_bytes:null};
  const st=scope.storageDiskRows({disks:[disk("a",20)]},[v],null);
  assert.doesNotMatch(scope.storageDriveList(st.disks,st.cluster),/HDD|NVMe|SSD/);
  for(const item of [st.cluster,st.disks[0]]){
    const html=scope.storageSpacePanel(item);
    assert.match(html,/Total only/);
    assert.match(html,/Snapshot breakdown unavailable/);
    assert.doesNotMatch(html,/without a split|openOperation/);
    assert.match(html,/openDetails\('volume',"east\/v1",'overview'\)/);
    assert.match(html,/openDetails\('volume',"east\/v1",'snapshots'\)/);
  }
});
