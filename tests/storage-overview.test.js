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
  assert.equal(c.fileEstimate,20);
  assert.equal(c.extra,10);
  const html=scope.storageSpacePanel(c);
  assert.match(html,/Scheduled snapshots hold 8 GiB/);
  assert.match(html,/Files across copies/);
  assert.match(html,/Other or unmeasured/);
  assert.match(html,/Review a/);
  assert.match(scope.storageSpacePanel(st.disks[0]),/Free at least 0.1 GiB/);
});

test("data in the oldest layer still counts as files, even when every byte is in a snapshot",()=>{
  const media={...first,filesystem:{used_gb:564.4,capacity_gb:983.2},space_bytes:{head:0,snapshots:581.65*gib}};
  const big=node=>({...disk(node,100),capacity_bytes:1000*gib});
  const c=scope.storageDiskRows({disks:[big("a"),big("b")]},[media]).cluster;
  assert.equal(c.fileEstimate,1128.8);
  assert.equal(c.extra,34.5);
  const html=scope.storageSpacePanel(c);
  assert.match(html,/57.4% full · 564.4 GiB of 983.2 GiB/);
  assert.match(html,/1,163.3 GiB on disk/);
  assert.match(html,/34.5 GiB other volume data/);
  assert.equal(c.fileEstimate+c.extra+c.other,c.used);
});

test("volume bars measure filesystem capacity even on a single disk, independent of other rows",()=>{
  const frigate={...first,filesystem:{used_gb:355.6,capacity_gb:491.1},space_bytes:{head:359*gib,snapshots:220*gib}};
  const st=scope.storageDiskRows({disks:[disk("a",10),disk("b",10)]},[frigate]);
  for (const panel of [st.cluster,...st.disks]) {
    const html=scope.storageSpacePanel(panel);
    assert.match(html,/card flat space-panel/);
    assert.match(html,/72.4% full · 355.6 GiB of 491.1 GiB/);
    assert.match(html,/space-usage[\s\S]*?width:72.41%/);
  }
});

test("unknown capacity has no invented gauge and a previous reading stays labelled",()=>{
  for(const fs of [null,{used_gb:6,capacity_gb:0},{used_gb:12,capacity_gb:10},{used_gb:0,capacity_gb:10}]){
    const v={...first,filesystem:null,last_filesystem:fs};
    const html=scope.storageSpacePanel(scope.storageDiskRows({disks:[disk("a",50),disk("b",50)]},[v]).cluster);
    if(fs?.used_gb===0) assert.match(html,/Last seen · 0.0% full/);
    else assert.doesNotMatch(html,/space-meter mini|% full/);
  }
});

test("a local copy estimate overrun does not erase the cluster breakdown",()=>{
  const st=scope.storageDiskRows({disks:[disk("a",86),disk("b",60)]},[first]);
  assert.equal(st.cluster.other,24);
  assert.doesNotMatch(scope.storageSpacePanel(st.cluster),/Usage readings differ/);
  assert.match(scope.storageSpacePanel(st.disks.find(d=>d.node==="a")),/exceed measured usage by 1 GiB/);
});

test("old and inconsistent file readings cannot become overhead estimates",()=>{
  for(const filesystem of [null,{used_gb:18}]) {
    const v={...first,filesystem,last_filesystem:{used_gb:1}};
    const c=scope.storageDiskRows({disks:[disk("a",50),disk("b",50)]},[v]).cluster;
    assert.equal(c.unsplit,30);
    assert.equal(c.extra,0);
    assert.equal(c.fileEstimate,0);
  }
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
  const v={...first,copies:[copy("a")],space_bytes:null,filesystem:null};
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
  const v={...first,site:{id:"east"},copies:[copy("a")],space_bytes:null,filesystem:null};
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
