"""The repair review names one original, binds evidence, and refuses a stale or unsafe write."""
import contextlib
import errno
import hashlib
import json
import os
import struct
import copy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_lhrebuild as LHREBUILD
import homestead_offline_block as BLOCK
import homestead_offline_repair as R

G = 2**30


def obj(name, spec, status=None):
    return {"metadata":{"name":name, "uid":"uid-" + name, "generation":1, "resourceVersion":"33"},
            "spec":spec, "status":status or {}}


class Review(unittest.TestCase):
    def setUp(self):
        self.vol = obj("old", {"numberOfReplicas":1, "dataEngine":"v1", "size":str(500*G), "offlineRebuilding":"ignored",
                               "replicaSoftAntiAffinity":"ignored", "diskSelector":["hdd"]},
                       {"state":"detached", "robustness":"unknown", "actualSize":str(432*G),
                        "kubernetesStatus":{"pvcName":"archive","namespace":"lab"}})
        self.rep = obj("r", {"volumeName":"old","active":True,"healthyAt":"2025-08-01","diskPath":"/mnt/disk","diskID":"s",
                             "dataDirectoryName":"old-abc123","nodeID":"source","desireState":"stopped"}, {"currentState":"stopped"})
        self.engine = obj("e", {"volumeName":"old","desireState":"stopped"}, {"currentState":"stopped"})
        cond = [{"type":k,"status":"True"} for k in ("Ready","Schedulable")]
        def node(name, diskid, available):
            return obj(name, {"allowScheduling":True,"disks":{"hdd":{"allowScheduling":True,"tags":["hdd"],
                       "storageReserved":0,"path":"/mnt/disk"}}}, {"conditions":cond, "diskStatus":{"hdd":{
                        "diskUUID":diskid,"conditions":cond,"storageAvailable":available*G,"storageMaximum":2700*G,"storageScheduled":2000*G}}})
        self.source, self.target = node("source","s",1100), node("target","t",1000)
        self.va = obj("va", {"attachmentTickets":{}})
        self.pods = []
        self.objs = {"/api/v1/namespaces/lab/persistentvolumeclaims/archive":obj("archive",{"volumeName":"pv"},{"phase":"Bound"}),
                     "/api/v1/persistentvolumes/pv":obj("pv",{"claimRef":{"uid":"uid-archive"},
                       "csi":{"driver":"driver.longhorn.io","volumeHandle":"old"}},{"phase":"Bound"}),
                     "/api/v1/namespaces/lab/pods":{"items":self.pods},
                     R.LH+"/volumes/old":self.vol,R.LH+"/volumeattachments/old":self.va,
                     R.LH+"/nodes/source":self.source,R.LH+"/nodes":{"items":[self.source,self.target]},
                     R.LH+"/replicas?labelSelector=longhornvolume%3Dold":{"items":[self.rep]},
                     R.LH+"/engines?labelSelector=longhornvolume%3Dold":{"items":[self.engine]},
                     R.LH+"/settings/storage-minimal-available-percentage":{"value":"20"},
                     R.LH+"/settings/storage-over-provisioning-percentage":{"value":"300"},
                     R.LH+"/settings/replica-zone-soft-anti-affinity":{"value":"true"},
                     R.LH+"/settings/allow-empty-node-selector-volume":{"value":"true"}}
        self.objs["/api/v1/persistentvolumes"] = {"items":[self.objs["/api/v1/persistentvolumes/pv"]]}
        self.cfg={"action":"rebuild","volume":"old"}
        self.send=Mock()
        self.enterContext(patch.object(R.GUARD,"volume",return_value=contextlib.nullcontext()))
        self.enterContext(patch.object(R.REVIEW,"_key",return_value=b"offline"))
    def call(self, cfg, actor="admin", apply=False):
        return R.handle(cfg,actor,self.objs.__getitem__,self.send,apply)
    def confirmed(self,cfg):
        p=self.call(cfg)
        return {**cfg, "confirm":p["claim"], "acknowledge":True, "capacity_token":p["capacity_token"],
                "fingerprint":p.get("fingerprint")}

    def test_does_not_pool_disks_and_reports_both_physical_and_logical_limits(self):
        target=self.target["status"]["diskStatus"]["hdd"]
        target.update(storageAvailable=900*G,storageScheduled=8000*G)
        self.objs[R.LH+"/nodes"]["items"].append(copy.deepcopy(self.target))
        p=self.call(self.cfg)
        self.assertFalse(p["allowed"])
        self.assertNotIn("capacity_token",p)
        self.assertEqual((72*G+1,400*G),(p["disks"][0]["short"],p["disks"][0]["logical_short"]))
        self.send.assert_not_called()

    def test_only_original_is_written_and_reviews_are_actor_and_identity_bound(self):
        cfg=self.confirmed(self.cfg)
        for change in ({"confirm":"lab/other"},{"acknowledge":False}):
            with self.assertRaises(ValueError): self.call({**cfg,**change},apply=True)
        with self.assertRaises(ValueError): self.call(cfg,"other-admin",True)
        self.vol["metadata"]["uid"]="new"
        with self.assertRaises(ValueError): self.call(cfg,apply=True)
        self.send.assert_not_called()
        self.call(self.confirmed(self.cfg),apply=True)
        self.send.assert_called_once()
        _,path,body=self.send.call_args.args
        self.assertEqual(path,R.LH+"/volumes/old")
        self.assertEqual(body["metadata"],{"resourceVersion":"33","annotations":{R.NATIVE_REPAIR:"new"}})
        self.assertEqual(body["spec"],{"numberOfReplicas":2,"replicaSoftAntiAffinity":"disabled","offlineRebuilding":"enabled"})

    def test_zone_policy_is_checked_again_on_apply(self):
        cfg=self.confirmed(self.cfg)
        self.objs[R.LH+"/settings/replica-zone-soft-anti-affinity"]["value"]="false"
        plan=self.call(self.cfg)
        self.assertFalse(plan["allowed"])
        self.assertTrue(plan["disks"][0]["same_zone"])
        with self.assertRaises(ValueError): self.call(cfg,apply=True)
        self.target["status"]["zone"]="zone-b"
        self.assertTrue(self.call(self.cfg)["allowed"])
        self.vol["spec"]["replicaZoneSoftAntiAffinity"]="enabled"
        self.target["status"]["zone"]=""
        self.assertTrue(self.call(self.cfg)["allowed"])
        self.send.assert_not_called()

    def test_capacity_drop_or_new_attachment_after_review_stops_apply(self):
        cfg=self.confirmed(self.cfg)
        with patch.dict(self.target["status"]["diskStatus"]["hdd"],storageAvailable=950*G), self.assertRaises(ValueError):
            self.call(cfg,apply=True)
        self.va["spec"]["attachmentTickets"]["client"]={}
        with self.assertRaises(ValueError): self.call(cfg,apply=True)
        self.send.assert_not_called()

    def test_retained_original_confirms_pv_identity_when_claim_name_was_reused(self):
        pv=self.objs["/api/v1/persistentvolumes/pv"]
        pv["metadata"]["annotations"]={R.NAMES.key("reclass-old"):"lab/archive"}
        pv["spec"].update(claimRef={"namespace":"lab","name":"archive","uid":"previous"},persistentVolumeReclaimPolicy="Retain")
        pv["status"]["phase"]="Released"
        cfg=self.confirmed({**self.cfg,"retained":"pv"})
        self.assertEqual("PV/pv",cfg["confirm"])
        with self.assertRaises(ValueError): self.call({**cfg,"confirm":"lab/archive"},apply=True)
        replacement=copy.deepcopy(pv)
        replacement["metadata"]["uid"]="different"
        self.objs["/api/v1/persistentvolumes"]["items"].append(replacement)
        with self.assertRaises(ValueError): self.call(cfg,apply=True)
        self.send.assert_not_called()

    def test_uncertain_replica_or_active_consumer_is_refused(self):
        cfg=self.confirmed(self.cfg)
        for spec in ({"failedAt":"now"},{"active":False},{"desireState":"running"}):
            with patch.dict(self.rep["spec"],spec),self.assertRaises(ValueError): self.call(cfg,apply=True)
        self.pods.append(obj("client",{"volumes":[{"persistentVolumeClaim":{"claimName":"archive"}}]},{"phase":"Pending"}))
        with self.assertRaises(ValueError): self.call(cfg,apply=True)
        self.send.assert_not_called()

    def test_block_review_rechecks_pinned_host_evidence_and_rejects_input_changes(self):
        cfg={"action":"block","volume":"old","snapshot":"volume-snap-first.img","device":"sda","block":400,"sector":3000}
        with patch.object(R,"inspect_host",return_value={"fingerprint":"a"*64,"checksum":"b"*64,"views":3,"readable":False}) as host:
            approved=self.confirmed(cfg)
            host.assert_called_once()
            for change in ({"block":401},{"fingerprint":"b"*64},{"snapshot":"../etc/passwd"},{"device":"sda;sh"}):
                with self.assertRaises(ValueError): self.call({**approved,**change},apply=True)
            self.assertEqual(host.call_count,1)
            self.call(approved,apply=True)
            self.assertEqual(host.call_args.args[-1],"a"*64)
        self.send.assert_not_called()

    def test_slow_preview_releases_operation_guard_but_executing_write_holds_it(self):
        cfg={"action":"block","volume":"old","snapshot":"volume-snap-first.img","device":"sda","block":400,"sector":3000}
        held=[]
        @contextlib.contextmanager
        def guard(*_):
            held.append(True)
            try: yield
            finally: held.pop()
        def host(pin, config, approved=None):
            self.assertEqual(bool(approved),bool(held))
            return {"fingerprint":"a"*64,"checksum":"b"*64,"views":3,"readable":bool(approved)}
        with patch.object(R.GUARD,"volume",guard), patch.object(R,"inspect_host",host):
            self.call(self.confirmed(cfg),apply=True)

    def test_repaired_block_can_be_read_without_another_write(self):
        cfg={"action":"block","volume":"old","snapshot":"volume-snap-first.img","device":"sda","block":400,"sector":3000}
        with patch.object(R,"inspect_host",return_value={"checksum":"b"*64,"views":3,"readable":True}):
            p=self.call(cfg)
        self.assertFalse(p["allowed"])
        self.assertNotIn("capacity_token",p)

    def test_both_routes_require_admin(self):
        for suffix in ("plan","apply"):
            self.assertEqual("admin",LHREBUILD.ROUTES["POST",f"/api/longhorn/repair-{suffix}"][0])


@unittest.skipUnless(shutil.which("mke2fs") and shutil.which("debugfs"),"requires e2fsprogs")
class FilesystemProof(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "linux", "requires Linux file leases, FIEMAP and direct I/O")
    def test_inspect_then_zero_one_sector_and_compare_full_window(self):
        import fcntl
        # /tmp can be tmpfs, which has no physical extent map for this rehearsal.
        with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp, contextlib.ExitStack() as stack:
            root=Path(tmp)
            size=64*2**20
            base="volume-snap-fixture.img"
            head="volume-head-001.img"
            for layer,parent in [(base,""),(head,base)]:
                with (root/layer).open("wb") as f: f.truncate(size)
                (root/(layer+".meta")).write_text(json.dumps({"Parent":parent}))
            meta={"Size":size,"Head":head,"Parent":base,"SectorSize":512,"Dirty":False,"Rebuilding":False,
                  "Error":"","BackingFilePath":""}
            meta_file=root/"volume.meta"
            meta_file.write_text(json.dumps(meta))
            subprocess.run(["mke2fs","-q","-t","ext4","-b","4096","-F",str(root/base)],check=True)
            block=12000
            pos=block*BLOCK.BLOCK
            with (root/base).open("r+b", buffering=0) as f:
                f.seek(pos-4096)
                f.write(b"A"*4096+b"X"*4096+b"B"*4096)
                os.fsync(f.fileno())
                mapping=bytearray(struct.pack("=QQIIII",pos,4096,1,0,1,0)+bytes(56))
                fcntl.ioctl(f,0xc020660b,mapping,True)
                logical,physical,_=struct.unpack_from("=QQQ",mapping,32)
            sector=(physical+pos-logical)//512
            config={"snapshot":base,"device":"demo","block":block,"sector":sector,"size":size}
            stack.enter_context(patch.object(BLOCK,"host_directory",return_value=(root,root.stat().st_dev)))
            read,write=os.preadv,os.pwritev
            writes=[]
            unreadable={pos}
            ino=(root/base).stat().st_ino
            def inject(fd,buffers,offset):
                if os.fstat(fd).st_ino==ino and offset in unreadable and not writes:
                    raise OSError(errno.EIO,"fixture media error")
                return read(fd,buffers,offset)
            def capture(fd,buffers,offset):
                writes.append((os.fstat(fd).st_ino,offset,len(buffers[0])))
                return write(fd,buffers,offset)
            stack.enter_context(patch.object(os,"preadv",side_effect=inject))
            stack.enter_context(patch.object(os,"pwritev",side_effect=capture))
            for key in meta:
                meta_file.write_text(json.dumps({k:v for k,v in meta.items() if k!=key}))
                with self.subTest(missing=key), self.assertRaises(ValueError): BLOCK.run(config)
            for change in ({"BackingFileName":"external-base"},{"Dirty":None},{"Parent":""},{"SectorSize":8192}):
                meta_file.write_text(json.dumps({**meta,**change}))
                with self.assertRaises(ValueError): BLOCK.run(config)
            meta_file.write_text(json.dumps(meta))
            base_meta=root/(base+".meta")
            for invalid_parent in (None, False, [], 0):
                base_meta.write_text(json.dumps({"Parent":invalid_parent}))
                with self.assertRaisesRegex(ValueError,"Invalid parent"): BLOCK.run(config)
            base_meta.write_text(json.dumps({"Parent":""}))
            p=BLOCK.run(config)
            self.assertFalse(p["readable"])
            self.assertEqual(2,p["views"])
            unreadable.add(pos + 4096)
            for approval in (None, p["fingerprint"]):
                with self.assertRaisesRegex(ValueError, f"block {block+1}.*No block was written"):
                    BLOCK.run(config, approval)
            self.assertEqual([],writes)
            unreadable.remove(pos + 4096)
            with self.assertRaisesRegex(ValueError,"changed"): BLOCK.run(config,"0"*64)
            with self.assertRaisesRegex(ValueError,"sector"): BLOCK.run({**config,"sector":sector+8},p["fingerprint"])
            self.assertEqual([],writes)
            result=BLOCK.run(config,p["fingerprint"])
            self.assertEqual([(ino,pos,4096)],writes)
            with (root/base).open("rb") as f:
                f.seek(pos-4096)
                self.assertEqual(b"A"*4096+bytes(4096)+b"B"*4096,f.read(3*4096))
                f.seek((block//512)*512*4096)
                self.assertEqual(hashlib.sha256(f.read(2**21)).hexdigest(),result["checksum"])
            self.assertEqual(p["checksum"],result["checksum"])
            self.assertTrue(BLOCK.run(config)["readable"])
            with self.assertRaisesRegex(ValueError,"became readable"): BLOCK.run(config,p["fingerprint"])
            self.assertEqual(1,len(writes))

    def test_real_bitmap_proves_free_block_and_refuses_allocated_or_corrupt_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            image=Path(tmp)/"disk"
            with image.open("wb") as f: f.truncate(64*2**20)
            subprocess.run(["mke2fs","-q","-t","ext4","-b","4096","-F",str(image)],check=True)
            with image.open("rb") as f:
                def read(n):
                    f.seek(n*4096)
                    return f.read(4096)
                free=12000
                answer=subprocess.check_output(["debugfs","-R",f"testb {free}",str(image)],stderr=subprocess.DEVNULL,text=True)
                self.assertIn("not in use",answer)
                BLOCK.free_in_view(read,free,image.stat().st_size)
                with self.assertRaisesRegex(ValueError,"allocated"): BLOCK.free_in_view(read,1,image.stat().st_size)
                def corrupted(n):
                    b=bytearray(read(n))
                    if n==1: b[2]^=1
                    return b
                with self.assertRaisesRegex(ValueError,"block group"): BLOCK.free_in_view(corrupted,free,image.stat().st_size)
