"use strict";
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const scope = vm.createContext({esc:String,jsq:JSON.stringify,UI:{callout:(_kind,title,body)=>title+body}});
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
