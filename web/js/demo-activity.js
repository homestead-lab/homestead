/* The demo's answers for activity: /api/operations*, /api/events, /api/alerts*, changes, the
   timeline, logs, history, monitoring, the flow, the overview, diagnostics, expiry, the audit log,
   log alerts. Loaded after demo.js (see there). */
(function (D) {
  if (!D) return;
  const { scenario, nodes, demoNodeIps, pod, demoState, network, responses, ago, demoKeys } = D;
  const history = {
    cpu: [18,21,19,26,24,31,27,29,33,30,35,28,31,27,29,32,30,27,26,27,25,28,27,27],
    mem: [47,48,49,50,50,51,52,52,53,54,54,55,55,55,56,56,57,58,57,58,59,59,60,61],
    net_rx: [8,12,10,16,14,25,19,31,22,18,30,21,26,24,38,29,20,34,28,25,33,29,31,36],
    net_tx: [3,4,5,6,5,8,7,12,9,7,11,8,9,10,15,11,8,13,9,10,12,11,13,15],
  };
  Object.assign(responses, {
    "/api/overview": { age_s: 4, health: "healthy", health_state: "healthy", health_summary: "All cluster services are healthy", health_issues: [],
      cpu_pct: 27.2, cpu_used: 5.4, cpu_cap: 20, mem_pct: 54.0, mem_used_gb: 25.2, mem_cap_gb: 46.8,
      nodes_ready: 3, nodes_total: 3, workload_pods: 16, system_pods: 116, lb_ip: "192.0.2.242", nodes,
      top_cpu: [{ name: "frigate", ns: "lab", nodes: ["harvester-node2"], cpu: .84 }, { name: "home-assistant", ns: "lab", nodes: ["harvester-node1"], cpu: .31 }, { name: "paperless", ns: "lab", nodes: ["harvester-node3"], cpu: .18 }],
      top_mem: [{ name: "frigate", ns: "lab", nodes: ["harvester-node2"], mem_mb: 1840 }, { name: "home-assistant", ns: "lab", nodes: ["harvester-node1"], mem_mb: 738 }, { name: "paperless", ns: "lab", nodes: ["harvester-node3"], mem_mb: 512 }] },
    "/api/history": history,
    "/api/onboard/guide": { version: "1.4.1", arch: "amd64",
      iso: "https://releases.rancher.com/harvester/v1.4.1/harvester-v1.4.1-amd64.iso",
      checksums: "https://releases.rancher.com/harvester/v1.4.1/harvester-v1.4.1-amd64.sha512",
      vip: "192.0.2.240", ntp: ["0.suse.pool.ntp.org"], proxy: "", hostname: "harvester-node4",
      nodes: [{ name: "harvester-node1", ip: "192.0.2.210", ready: true, management: true },
        { name: "harvester-node2", ip: "192.0.2.211", ready: true, management: true },
        { name: "harvester-node3", ip: "192.0.2.212", ready: true, management: true }],
      management_count: 3, token_file: "/etc/rancher/rancherd/config.yaml",
      token_command: "sudo grep '^token:' /etc/rancher/rancherd/config.yaml", token_host: "192.0.2.210" },
    "/api/events": () => ({ total: 3, limited: false, events: [
      { obj: "frigate-7d9f8c6b5-x2abc", ns: "lab", kind: "Pod", type: "Normal", reason: "Pulled",
        msg: "Successfully pulled image \"ghcr.io/blakeblackshear/frigate:stable\" in 12.4s", count: 1,
        time: new Date(Date.now() - 4 * 60e3).toISOString() },
      { obj: "arr-dashboard-data", ns: "lab", kind: "PersistentVolumeClaim", type: "Warning", reason: "ProvisioningFailed",
        msg: "failed to provision volume with StorageClass \"longhorn-r2\": no disk space to create the replicas required: 1 of 2 replicas scheduled on nodes with enough free space",
        count: 14, time: new Date(Date.now() - 11 * 60e3).toISOString() },
      { obj: "home-assistant", ns: "lab", kind: "Deployment", type: "Normal", reason: "ScalingReplicaSet",
        msg: "Scaled up replica set home-assistant-6c8d9 to 1", count: 1, time: new Date(Date.now() - 20 * 60e3).toISOString() }] }),
    // A finished batch plus one still running, which is the case the clear
    // button exists for and the one it must not touch.
    "/api/operations": () => (window.__demoOps ??= [
      { id: "op1", kind: "import", title: "Import frigate", status: "succeeded", progress: 100,
        message: "copied 3 folders", started_at: new Date(Date.now() - 9e5).toISOString(),
        finished_at: new Date(Date.now() - 6e5).toISOString(), href: "/import",
        resource: { kind: "Job", name: "frigate", namespace: "lab" } },
      { id: "op2", kind: "image-pull", title: "Pull plex", status: "failed", progress: 40,
        message: "registry returned HTTP 429", started_at: new Date(Date.now() - 6e5).toISOString(),
        finished_at: new Date(Date.now() - 5e5).toISOString(), href: "/image-cache",
        resource: { kind: "Image", name: "plex", namespace: "lab" } },
      { id: "op3", kind: "image-update", title: "Update home-assistant", status: "running", progress: 62, cancellable: true,
        message: "rolling out", started_at: new Date(Date.now() - 6e4).toISOString(),
        href: "/containers?q=home-assistant", resource: { kind: "Deployment", name: "home-assistant", namespace: "lab" } },
      { id: "op4", kind: "reclass", title: "Move paperless-data to longhorn-r3", status: "running", progress: 41, cancellable: false, storage_recovery: true,
        message: "Copying 52% at 96.4MB/s", started_at: new Date(Date.now() - 3e5).toISOString(),
        href: "/volumes?q=paperless-data", resource: { kind: "PersistentVolumeClaim", name: "paperless-data", namespace: "lab" },
        copy: { percent: 52, speed: "96.4MB/s", verifying: false },
        steps: [["stop", "Stop what uses it", "done"], ["create", "Make the new volume", "done"], ["copy", "Copy the data", "active"],
          ["verify", "Check the copy", "todo"], ["swap", "Swap the new volume in", "todo"], ["start", "Start everything again", "todo"]]
          .map(([id, label, state]) => ({ id, label, state })) },
      { id: "op5", kind: "k3s-cluster", title: "k3s cluster k3s-lab", status: "running", progress: 60, cancellable: true,
        message: "VMs running. Installing k3s on k3s-lab-server-1 (192.0.2.60), which takes a few minutes.",
        started_at: new Date(Date.now() - 4e5).toISOString(), href: "/vms",
        resource: { kind: "VirtualMachine", name: "k3s-lab-server-1", namespace: "lab" } },
    ]),
    // What cancelling each running job above would do, as the server says it.
    "/api/operations/storage-recovery/preview": (url, init) => {
      const id=JSON.parse(init.body).id, state=window.__demoStorageState || "running";
      if (id === "demo-file-recovery") {
        const op = (window.__demoOps || []).find(o => o.id === id);
        const pending = op?.status === "running";
        return {tokens:pending ? {continue:"demo-cutover"} : {}, plan:{id,claim:op?.resource.name,phase:"stop",status:op?.status,
          awaiting_cutover:pending,can_continue:pending,can_pause:false,can_retry:false,can_rollback:false,can_finish:false,
          warnings:["Continuing pauses writers for the final checksum and switch."],blockers:[],
          resources:[{resource:{name:op.resource.name+"-recovery",kind:"PersistentVolumeClaim"},receipt:"accepted",relationship:"same identity"}],workloads:[{kind:"Deployment",name:"frigate"},{kind:"Deployment",name:"homestead-smb"}],
          message:op?.message,from_class:"longhorn-r2",to_class:"longhorn-ssd"}};
      }
      const held=state==="ready", uncertain=state==="uncertain", running=state==="running";
      return {tokens:held?{continue:"demo-storage-ready",retry:"demo-storage-ready",rollback:"demo-storage-rollback"}:running?{pause:"demo-storage-running"}:{},plan:{
        id,claim:"paperless-data",namespace:"lab",phase:"copy",status:running?"running":"failed",from_class:"longhorn-r2",to_class:"longhorn-r3",
        can_continue:held,can_retry:held,can_finish:false,can_rollback:held,can_pause:running,requires_confirmation:true,
        rollback:{next_write:held?{step:"rollback-restart:paperless",method:"PUT",target:{kind:"Deployment",name:"paperless"}}:null,message:"",
          blockers:held?[]:running?["Pause the move before rolling it back."]:["An API request has no confirmed outcome. Inspect its Kubernetes audit trail and retained resources; this screen cannot safely retry or adopt it."]},
        message:uncertain?"The response to the copy job request was lost.":held?"Copy volume created. Review current capacity before starting the copy.":"Copying and checking data; the original remains protected.",
        blockers:uncertain?["The copy request has no confirmed outcome. Inspect the Kubernetes audit trail and retained resources; this screen cannot safely retry it."]:[],
        warnings:["Apps and VMs may restart. Data stays in place. Homestead will not repeat a request with an unknown outcome.",...(held?["Projected RAM on lab-node-2 is above its configured warning threshold."]:[])],
        workloads:[{kind:"Deployment",name:"paperless"}],
        resources:[{resource:{kind:"Deployment",name:"paperless"},receipt:"accepted",relationship:"same identity"},
          {resource:{kind:"PersistentVolumeClaim",name:"paperless-data-reclass"},receipt:"accepted",relationship:"same identity"},
          ...(uncertain?[{resource:{kind:"Job",name:"paperless-data-reclass-copy"},receipt:"uncertain",relationship:"identity unproven"}]:[])],
        next_write:held?{step:"copy-job",method:"POST",target:{kind:"Job",name:"paperless-data-reclass-copy"}}:null}};
    },
    "/api/operations/storage-recovery/act": (url, init) => {
      const b=JSON.parse(init.body), state=window.__demoStorageState || "running";
      if (b.id === "demo-file-recovery") {
        const op = (window.__demoOps || []).find(o => o.id === b.id);
        if (op?.status !== "running" || b.action !== "continue" || !b.confirm_capacity || b.capacity_token !== "demo-cutover") throw new Error("Review the write pause first");
        Object.assign(op,{status:"succeeded",progress:100,storage_recovery:false,message:"Files verified. Apps are running on the replacement. The original is kept."});
        op.steps.forEach(s => { s.state = "done"; });
        return {ok:true,detail:op.message};
      }
      const token={continue:"demo-storage-ready",retry:"demo-storage-ready",rollback:"demo-storage-rollback",pause:"demo-storage-running"}[b.action];
      if(!b.confirm_capacity || !token || b.capacity_token!==token || state!==(b.action==="pause"?"running":"ready")) throw new Error("Refresh the storage review first");
      window.__demoStorageState=b.action==="pause"?"ready":"running";
      return {ok:true,detail:b.action==="pause"?"Move paused; data and running copy jobs retained":
        b.action==="rollback"?"Move queued to roll back onto the original volume with fresh safety checks":"Move queued to continue with fresh safety checks"};
    },
    "/api/operations/power-recovery/preview": (url, init) => {
      const id=JSON.parse(init.body).id, op=(window.__demoOps || []).find(row=>row.id===id);
      if (!op?.power_recovery) throw new Error("This job has no uncertain power outcome");
      const blocked=!!op.demo_dispatching;
      return {capacity_token:blocked?null:"demo-recovery-review",plan:{id,blocked,requires_confirmation:true,
        blockers:blocked?["A Homestead dispatcher is still active. Wait before resolving this job."]:[],
        resource:{...op.resource,original_uid:"demo-original-vm"},action:"restart",dispatch_phase:"uncertain",confirm:op.resource.name,
        observed:{vm:{uid:"demo-original-vm"},instance:{uid:"demo-current-instance"},same_vm:true,run_strategy:"RerunOnFailure",
          vm_status:"Running",instance_phase:"Running",ready:true,paused:false,queued_changes:0},
        warnings:["Tracking only: no VM, disk, Secret or restart policy is changed.",
          "The local dispatcher is inactive, but Kubernetes may still apply the old request late. A running guest does not prove which request caused it.",
          "Resolving this record permits a new, separately reviewed action. The original outcome stays unknown; nothing is retried."]}};
    },
    "/api/operations/power-recovery/resolve": (url, init) => {
      const body=JSON.parse(init.body), op=(window.__demoOps || []).find(row=>row.id===body.id);
      if (!op?.power_recovery || op.demo_dispatching || body.capacity_token!=="demo-recovery-review" || body.confirm!==op.resource.name || !body.confirm_capacity || !body.acknowledge_unknown)
        throw new Error("Review the uncertain outcome and confirm the VM name first");
      Object.assign(op,{status:"failed",power_recovery:false,cancellable:false,dismissible:false,
        message:"Admin accepted an unknown power outcome after checking it. Nothing was retried or rolled back. A late effect is still possible.",finished_at:new Date().toISOString()});
      return {ok:true,detail:"Tracking resolved as unknown, and nothing was sent to the cluster",operation:op};
    },
    "/api/operations/host-gone/preview": (url, init) => {
      const id=JSON.parse(init.body).id, op=(window.__demoOps || []).find(row=>row.id===id);
      if (!op?.host_gone_endable) throw new Error("There is no disk job left by a removed host with this id to end");
      const node=op.resource?.name || "node-c";
      return {capacity_token:"demo-host-gone-review",plan:{id,kind:op.kind,node,phase:"preparing",blocked:false,blockers:[],
        evidence:{node:"missing",longhorn:"missing"},requires_confirmation:true,confirm:node,
        left_on_host:["/dev/sdb (serial DEMO123, /dev/disk/by-id/ata-DEMO) may be partly erased: the erase helper may have started on it."],
        left_in_cluster:["Helper Job homestead-disk-v2-demo in lab, pinned to the removed host, is deleted when the job is ended, only if it is still the same Job."],
        released:["Longhorn upgrades, cluster shutdown and OS rollouts, which this job holds back cluster-wide.",
          `Disk and host jobs on a host named ${node}.`,"Starting V2 cleanup (disabling Longhorn V2).",
          "Storage jobs on the volumes it moved to other hosts: pvc-demo-photos."],
        warnings:["Nothing on the host is changed. Homestead records the end and, if it is still the same Job, deletes the helper Job listed below. Cancelling stays refused.",
          "The job's record stays in Jobs, with what it did, until it is dismissed."]}};
    },
    "/api/operations/host-gone/resolve": (url, init) => {
      const body=JSON.parse(init.body), op=(window.__demoOps || []).find(row=>row.id===body.id);
      const node=op?.resource?.name || "node-c";
      if (!op?.host_gone_endable || body.capacity_token!=="demo-host-gone-review" || body.confirm!==node || !body.confirm_capacity || !body.acknowledge_host_gone)
        throw new Error("Type the host's name and confirm that nothing on the host is changed. Nothing was ended.");
      Object.assign(op,{status:"failed",host_gone_endable:false,cancellable:false,dismissible:true,finished_at:new Date().toISOString(),
        message:`Ended, because its host ${node} was removed. Nothing on the host was changed. The record lists what may remain there.`});
      return {ok:true,detail:`Ended. ${node}'s job no longer holds anything back; nothing on the host was changed.`,operation:op};
    },
    "/api/operations/vm-recovery/preview": (url, init) => {
      const id=JSON.parse(init.body).id, op=(window.__demoOps || []).find(row=>row.id===id);
      if (!op?.mutation_recovery) throw new Error("This job has no incomplete save");
      if (op.kind === "import-create") return {capacity_token:op.demo_dispatching?null:"demo-vm-recovery",plan:{id,blocked:!!op.demo_dispatching,
        blockers:op.demo_dispatching?["The import dispatcher is active. Wait before inspecting its outcome."]:[],requires_confirmation:true,
        resource:op.resource,action:op.kind,dispatch_phase:"failed",confirm:op.resource.name,
        resources:[{resource:{kind:"PersistentVolumeClaim",namespace:"lab",name:"photos-data"},last_write:"accepted",relationship:"same identity",expected:{uid:"demo-volume"},current:{uid:"demo-volume"}},
          {resource:{kind:"Deployment",namespace:"lab",name:"photos"},last_write:"uncertain",relationship:"identity unproven",current:{uid:"demo-app"}},
          {resource:{kind:"Job",namespace:"lab",name:"homestead-import-photos"},last_write:"not dispatched",relationship:"not found"}],
        warnings:["All data and resources are retained. This does not retry the import or remove its app-start hold.","Inspect partial files before any new review. A sent request may still finish late."]}};
      const batch=op.kind==="k3s-cluster", name=batch?op.batch_name:op.resource.name;
      return {capacity_token:op.demo_dispatching?null:"demo-vm-recovery",plan:{id,blocked:!!op.demo_dispatching,requires_confirmation:true,
        blockers:op.demo_dispatching?["The VM configuration dispatcher is active; wait before inspecting its outcome."]:[],
        resource:{...op.resource,name},action:op.kind,dispatch_phase:"failed",confirm:name,
        resources:[{resource:{apiVersion:"kubevirt.io/v1",kind:"VirtualMachine",namespace:op.resource.namespace,name:op.resource.name},
          current:{uid:"demo-vm-identity"},expected:{uid:"demo-vm-identity"},relationship:"same identity",last_write:"uncertain"},
          {resource:{apiVersion:"v1",kind:"Secret",namespace:op.resource.namespace,name:op.resource.name+"-login"},
          current:{uid:"demo-secret-identity"},expected:{uid:"demo-secret-identity"},relationship:"same identity",last_write:"accepted"},
          ...(batch?[{resource:{apiVersion:"kubevirt.io/v1",kind:"VirtualMachine",namespace:op.resource.namespace,name:name+"-agent-1"},
            current:null,expected:null,relationship:"not found",last_write:"not dispatched"}]:[])],
        warnings:["All VM, disk, image and Secret resources are retained. No retry, rollback or deletion is sent.",
          "The earlier request may still take effect late. Accepted receipts do not prove a complete save or guest health.",
          "Resolving releases this tracking block, but the old approval stays consumed. A new action requires a fresh review."]}};
    },
    "/api/operations/vm-recovery/resolve": (url, init) => {
      const body=JSON.parse(init.body),op=(window.__demoOps || []).find(row=>row.id===body.id);
      if (!op?.mutation_recovery || op.demo_dispatching || body.capacity_token!=="demo-vm-recovery" || body.confirm!==(op.kind==="k3s-cluster"?op.batch_name:op.resource.name) || !body.confirm_capacity || !body.acknowledge_unknown)
        throw new Error("Review the retained resources and confirm the VM name first");
      Object.assign(op,{status:"failed",mutation_recovery:false,cancellable:false,dismissible:false,
        message:"Admin checked the unfinished VM save, and its outcome is still unknown. The resources are kept. Nothing was retried or rolled back.",finished_at:new Date().toISOString()});
      if(op.kind==="k3s-cluster")op.tracking_stopped=true;
      return {ok:true,detail:"Tracking resolved as unknown, and nothing was sent to the cluster",operation:op};
    },
    "/api/operations/vm-recovery/removal-preview": (url, init) => {
      const id=JSON.parse(init.body).id, op=(window.__demoOps || []).find(row=>row.id===id);
      if (!op?.mutation_recovery || op.kind !== "vm-create") throw new Error("This job has nothing to remove. Only a failed VM create that kept what it made can be reviewed here.");
      const {namespace, name} = op.resource, made = (kind, apiVersion, object) => ({resource:{apiVersion,kind,namespace,name:object},
        current:{uid:`demo-${object}`,resourceVersion:"1"},last_write:"accepted",relationship:"Created by this attempt",remove:true,holds:false});
      return {capacity_token:"demo-vm-removal",plan:{id,blocked:false,blockers:[],requires_confirmation:true,confirm:name,
        resource:{namespace,name},action:"vm-create-removal",
        resources:[{...made("VirtualMachine","kubevirt.io/v1",name),last_write:"uncertain"},made("PersistentVolumeClaim","v1",`${name}-disk`),
          made("Secret","v1",`${name}-cloudinit`),
          {resource:{apiVersion:"v1",kind:"PersistentVolumeClaim",namespace,name:`${name}-rootdisk`},current:null,last_write:"not dispatched",
            relationship:"Goes with the VM",remove:false,holds:false,with_vm:true},
          {resource:{apiVersion:"v1",kind:"ConfigMap",namespace,name:`${name}-vbios`},current:{uid:"demo-rom",resourceVersion:"1"},
            last_write:"accepted",relationship:"Used by VM media",remove:false,holds:true}],
        warnings:[`The VM ${name} was created by this attempt, and it is removed with the rest. The data on its volumes is lost.`,
          "Only what this attempt created is removed: the object its create answered for, or a VM with this job's id. Anything else of that name stays.",
          "Disks made from the VM's own templates are not in this job's record. KubeVirt removes the ones the VM owns (Goes with the VM) with it, and Harvester keeps its template disks. Check Volumes once the VM is gone."]}};
    },
    "/api/operations/vm-recovery/remove": (url, init) => {
      const body=JSON.parse(init.body), op=(window.__demoOps || []).find(row=>row.id===body.id);
      if (!op?.mutation_recovery || op.kind !== "vm-create" || body.capacity_token !== "demo-vm-removal" || body.confirm !== op.resource.name)
        throw new Error("What this attempt created changed since the review, or the review expired. Nothing was removed. Review again.");
      // The ConfigMap another VM uses stays, so the job keeps its hold on the name.
      Object.assign(op,{status:"failed",finished_at:new Date().toISOString(),
        message:`Admin removed part of what this attempt created. Kept: ConfigMap ${op.resource.name}-vbios. Check them, then review again.`});
      return {ok:false,removed:3,detail:op.message,operation:op};
    },
    "/api/operations/cancel-plan": (url, init) => {
      const id = JSON.parse(init?.body || "{}").id;
      const op = (window.__demoOps || []).find(item => item.id === id) || {};
      const base = { id, kind: op.kind, title: op.title, status: op.status, progress: op.progress,
        message: op.message, resource: op.resource, can: true, why_not: "", severity: "high",
        confirm: "", needs: "operator", options: [] };
      if (op.kind === "image-queue") return {...base,mode:"stop",action:"Stop queue",severity:"low",
        undo:["Stops the queue before the next app starts."],keeps:["Updates already started can still finish."]};
      if (op.kind === "vm-power") return {...base,mode:"forget",action:"Stop tracking it",severity:"low",confirm:op.resource.name,
        can:op.cancellable,why_not:"An uncertain request cannot be forgotten",undo:[],
        keeps:["The accepted power request still runs in KubeVirt. Stopping tracking does not undo it.","Its approval stays consumed."]};
      if (op.kind === "k3s-cluster") return { ...base, mode: "forget", tracking_only:true, action: "Stop tracking it", needs: "admin",
        cleanup:op.status==="failed",severity:"low",confirm:"k3s-lab",undo:[],
        keeps:["This older job has no creation identity receipts. A matching name or label cannot prove it is the original VM; automatic cleanup is disabled.",
          "All VMs, disks, Secrets and IP-address records remain. Guest installation may continue.",
          "Inspect each VM separately before removing it. No addresses are freed and readiness is not verified.",
          "After this is accepted, the finished record can be cleared. Save any recovery details that are still needed."] };
      if (op.kind === "reclass") return { ...base, can: false, needs: "admin",
        why_not: "Use Review storage move to pause safely. Kept data is not rolled back or deleted." };
      return { ...base, mode: "rollback", action: "Cancel and put back",
        undo: ["home-assistant's home-assistant goes back to ghcr.io/home-assistant/home-assistant@sha256:4be1…"],
        keeps: ["home-assistant's pods restart once more, onto that image"] };
    },
    // A job's log: its steps, and for a k3s cluster each node's console.
    "/api/operations/log": url => {
      const op = (window.__demoOps || []).find(item => item.id === url.searchParams.get("id")) || {};
      const at = s => new Date(Date.now() - s * 1000).toISOString();
      const k3s = op.kind === "k3s-cluster";
      return { ...op,
        history: k3s ? [{ t: at(400), s: "queued", p: 0, m: "Starting 3 VMs" }, { t: at(380), s: "running", p: 10, m: "0 of 3 VMs running" },
          { t: at(300), s: "running", p: 36, m: "2 of 3 VMs running" }, { t: at(240), s: "running", p: 50, m: "3 of 3 VMs running" },
          { t: at(230), s: "running", p: 60, m: op.message }]
          : [{ t: at(120), s: "queued", p: 0, m: "Waiting for Kubernetes" }, { t: at(60), s: op.status, p: op.progress, m: op.message || op.status }],
        sources: k3s ? [
          { title: "k3s-lab-server-1 · server · 192.0.2.60", text: "[  OK  ] Started cloud-final.service - Cloud-init: Final Stage.\n[INFO]  Finding release for channel stable\n[INFO]  Using v1.33.4+k3s1 as release\n[INFO]  Downloading hash https://github.com/k3s-io/k3s/releases/download/v1.33.4+k3s1/sha256sum-amd64.txt\n[INFO]  Downloading binary https://github.com/k3s-io/k3s/releases/download/v1.33.4+k3s1/k3s\n[INFO]  Verifying binary download\n[INFO]  Installing k3s to /usr/local/bin/k3s\n[INFO]  systemd: Starting k3s\n==> waiting for the API server\n==> installing Longhorn (this takes a few minutes)", note: "" },
          { title: "k3s-lab-agent-1 · agent · 192.0.2.61", text: "[  OK  ] Started cloud-final.service - Cloud-init: Final Stage.\n[INFO]  Finding release for channel stable\n==> waiting for https://192.0.2.60:6443 to answer", note: "" },
          { title: "k3s-lab-agent-2 · agent · 192.0.2.62", text: "", note: "the VM is not running yet" }]
          : op.kind === "reclass" ? [{ title: "Copy and check", text: "==> copying 20.0 GiB\n  10,737,418,240  52%   96.40MB/s    0:01:50", note: "" }]
          : op.kind === "unraid-vm-import" ? [{ title: "Disk 1 · copy", kind:"disk-copy",
            progress:{percent:0,bytes:0,total_bytes:20000000000,bytes_per_second:null,eta_seconds:null},
            text: "curl: (22) The requested URL returned error: 413\n0.0% · 0.0 / 20.0 GiB · ETA estimating\nHSVM-FAILED Disk stream or CDI upload exited with status 22", note: "Saved before cleanup" },
            { title: "Disk 1 · CDI upload", text: "Upload rejected: No space left on device", note: "Saved before cleanup" }] : [] };
    },
    "/api/operations/cancel": (url, init) => {
      const id = JSON.parse(init?.body || "{}").id;
      const op = (window.__demoOps || []).find(item => item.id === id);
      if(op?.kind==="k3s-cluster") {
        if(JSON.parse(init.body).confirm!=="k3s-lab")throw new Error("Type k3s-lab to confirm");
        Object.assign(op,{status:op.status==="failed"?"failed":"cancelled",cancellable:false,cleanable:false,
          tracking_stopped:true,dismissible:true,finished_at:new Date().toISOString(),
          message:"Stopped tracking the guests' start-up. All VMs, disks, Secrets and IP address records are kept. Nothing was cleaned up, and readiness was not checked."});
        return {ok:true,id,detail:op.message,operation:op};
      }
      if (op) Object.assign(op, { status: "cancelled", cancellable: false, finished_at: new Date().toISOString(),
        message: op.kind === "vm-power" ? "Stopped tracking; KubeVirt is unchanged and the approval remains consumed"
          : "Cancelled and put back" });
      if (op?.image_queue) {
        op.message = "Queue stopped. Updates already started can still finish.";
        for (const row of op.image_queue) {
          if (row.phase === "waiting") row.phase = "not started";
          else if (row.phase === "submitted") row.phase = "check app";
        }
      }
      return { ok: true, id, detail: op?.message || "cancelled", operation: op };
    },
    "/api/operations/dismiss": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      const before = (window.__demoOps || []).length;
      window.__demoOps = (window.__demoOps || []).filter(op => op.dismissible === false || (body.all
        ? !["succeeded", "failed", "cancelled"].includes(op.status)
        : op.id !== body.id));
      const gone = before - window.__demoOps.length;
      return { ok: true, dismissed: gone, remaining: window.__demoOps.length,
        detail: gone ? `Cleared ${gone} finished job${gone === 1 ? "" : "s"}. 1 still running.`
          : "Nothing finished to clear." };
    },
    "/api/alerts/webhook": (url, init) => init?.method === "POST"
      ? { ok: true, detail: "Not saved in the demo", webhook: "", format: "generic", min_severity: "degraded", lan: false, last: null }
      : { webhook: "https://ntfy.example.com/(hidden)", format: "ntfy", min_severity: "degraded", lan: false,
          last: { at: Math.floor(Date.now() / 1000) - 3600, ok: true, sent: 1 } },
    "/api/alerts/webhook/test": { ok: true, detail: "ntfy took the test" },
    "/api/history/long": url => {
      const requested = new URL(url, location.origin).searchParams.get("range") || "24h";
      const spans = { "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "90d": 90 * 86400 };
      const range = Object.hasOwn(spans, requested) ? requested : "24h", span = spans[range];
      const step = range === "24h" ? 300 : 3600, points = span / step;
      const now = Math.floor(Date.now() / 1000 / step) * step;
      // Gentle trends across the selected window, rather than per-sample
      // sawtooth noise that overwhelms a phone-sized long-term chart. Anchor
      // values to timestamps so refreshing keeps previously shown buckets.
      const wave = (time, base, amp, cycles, offset = 0) => {
        const phase = time / span * cycles * 2 * Math.PI + offset;
        return +(base + amp * (Math.sin(phase) + 0.16 * Math.sin(phase * 0.37 + 0.8))).toFixed(2);
      };
      const t = Array.from({ length: points }, (_, i) => now - (points - 1 - i) * step);
      const cpu = t.map(time => wave(time, 18, 8, 3)), mem = t.map(time => wave(time, 42, 3, 1.5));
      return { range, step, t, samples: points, since: t[0], cpu, mem,
        rx: t.map(time => wave(time, 14, 9, 4)), tx: t.map(time => wave(time, 4, 2, 4, 0.4)), pods: t.map(() => 12),
        vol_bad: t.map((_, i) => (scenario !== "healthy" && i > points * 0.6 && i < points * 0.62 ? 1 : 0)), nodes_ready: t.map(() => 3), nodes_total: t.map(() => 3),
        cpu_max: Math.max(...cpu), mem_max: Math.max(...mem),
        nodes: [{ name: "harvester-node1", cpu: 21.4, mem: 44.1, availability: 100 }, { name: "harvester-node2", cpu: 17.9, mem: 39.8, availability: scenario === "healthy" ? 100 : 99.31 },
          { name: "harvester-node3", cpu: 12.2, mem: 35.0, availability: 100 }] };
    },
    // When it is down (uptime.js): saved as given; a test always lands.
    "/api/monitoring/actions": (url, init) => {
      const body = JSON.parse(init?.body || "{}"), a = body.actions;
      const said = [a?.restart && `restarted after ${a.restart.after_min} min down, at most ${a.restart.max} times`, a?.webhook && "its webhook called"].filter(Boolean);
      return { ok: true, actions: a || null, detail: `When ${body.name} is down: ${said.join(" and ") || "nothing is done"}` };
    },
    "/api/monitoring/actions/test": (url, init) => {
      const format = JSON.parse(init?.body || "{}").format;
      return { ok: true, detail: `${({ ntfy: "ntfy", gotify: "Gotify" })[format] || "The webhook"} took the test` };
    },
    // A pod's last lines, as text with Kubernetes' timestamps, as the server sends them.
    "/api/logs": url => {
      const pod = url.searchParams.get("pod") || "", at = ago => new Date(Date.now() - ago * 1000).toISOString();
      const lines = /paperless/.test(pod)
        ? [[620, "[INFO] Starting gunicorn 21.2.0"], [600, "[INFO] Listening at: http://0.0.0.0:8000"], [240, "gunicorn: worker timeout (pid 41)"],
          [175, "gunicorn: worker timeout (pid 44)"], [148, "redis: connection refused"]]
        : [[300, "Server started"], [120, "GET /health 200 3ms"], [60, "GET /health 200 2ms"], [5, "GET /health 200 2ms"]];
      return new Response(lines.map(([ago, line]) => `${at(ago)} ${line}`).join("\n") + "\n", { headers: { "Content-Type": "text/plain" } });
    },
    "/api/logs/search": url => {
      const q = url.searchParams.get("q") || "", only = url.searchParams.get("apps") || "", t = Date.now();
      const at = s => new Date(t - s * 1000).toISOString();
      const lines = [
        { at: at(42), ns: "lab", app: "frigate", pod: "frigate-7d9c6b5f4-x2kqp", container: "frigate", line: "[2026-10-07 09:41:18] frigate.video ERROR : front_door: Unable to read frames from ffmpeg process." },
        { at: at(95), ns: "lab", app: "paperless", pod: "paperless-5b7f8c9d6-mm4tz", container: "paperless", line: "[2026-10-07 09:40:25,301] [ERROR] [paperless.consumer] Error while consuming document scan_0412.pdf: timeout waiting for OCR" },
        { at: at(380), ns: "lab", app: "immich-server", pod: "immich-server-6c8d7f-p9wlr", container: "immich-server", line: "[Nest] 17 - ERROR [Microservices:JobService] Unable to run job handler (thumbnailGeneration): Error: Input file is missing" },
        { at: at(1250), ns: "lab", app: "frigate", pod: "frigate-7d9c6b5f4-x2kqp", container: "frigate", line: "[2026-10-07 09:20:30] watchdog.front_door INFO : No frames received from front_door in 20 seconds. Exiting ffmpeg..." },
        { at: at(2900), ns: "media", app: "jellyfin", pod: "jellyfin-0", container: "jellyfin", line: "[09:53:00] [WRN] [12] Emby.Server.Implementations.HttpServer.WebSocketManager: WS error: timeout" }];
      const needle = q.toLowerCase();
      const matches = lines.filter(r => (!only || `${r.ns}/${r.app}` === only) && r.line.toLowerCase().includes(needle));
      return { matches, total: matches.length, truncated: false, asked: only ? 1 : 14, skipped_pods: 0,
        errors: only ? [] : ["home-assistant (home-assistant-0): pod is being replaced"], capped: only ? [] : ["frigate"],
        window: url.searchParams.get("window") || "1h", searched_at: Math.round(t / 1000) };
    },
    // Change history (changes.js): an update by the demo user, a memory change
    // made outside Homestead, and a job of Homestead's own.
    "/api/changes": url => {
      const now = Date.now() / 1000, name = url.searchParams.get("name");
      const all = [
        { id: "c1", namespace: "lab", name: "frigate", at: now - 3600 * 2, source: "homestead", by: "demo", can_undo: true,
          changes: [{ field: "frigate: image", before: "ghcr.io/blakeblackshear/frigate:0.14.1", after: "ghcr.io/blakeblackshear/frigate:0.15.0" }] },
        { id: "c2", namespace: "lab", name: "paperless", at: now - 86400 * 1.2, source: "outside", by: "", can_undo: true,
          changes: [{ field: "app: memory max", before: "1Gi", after: "2Gi" }, { field: "app: env PAPERLESS_OCR_LANGUAGE", before: "eng", after: "eng+deu" }] },
        { id: "c3", namespace: "lab", name: "frigate", at: now - 86400 * 3, source: "homestead", by: "", can_undo: true,
          changes: [{ field: "Copies", before: "0", after: "1" }, { field: "frigate: env FRIGATE_RTSP_PASSWORD", before: "(hidden)", after: "(hidden, changed)" }] }];
      return { entries: name ? all.filter(e => e.name === name) : all };
    },
    "/api/changes/undo/preview": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      return { capacity_token: "demo-undo", capacity: { blocked: false, warnings: ["Demo: the pod stops before its replacement starts."] },
        changes: body.id === "c1" ? [{ field: "frigate: image", before: "ghcr.io/blakeblackshear/frigate:0.15.0", after: "ghcr.io/blakeblackshear/frigate:0.14.1" }]
          : [{ field: "app: memory max", before: "2Gi", after: "1Gi" }] };
    },
    // "Since you were last here" (#748): a weekend away - two updates, a host
    // rebooted for its OS update, a backup that failed and then ran, and an
    // app that restarted four times. "Incidents" also shows a source unread.
    "/api/timeline": url => {
      const now = Math.floor(Date.now() / 1000), asked = Number(url.searchParams.get("since")) || 0;
      const since = Math.max(asked || now - 2.6 * 86400, now - 30 * 86400);
      const e = (ago, kind, tone, text, extra = {}) => ({ at: Math.round(now - ago), kind, tone, app: "", host: "", text, href: "", ...extra });
      const app = name => ({ app: `lab/${name}`, href: `/containers?find=${name}` });
      const all = [
        e(3600 * 2, "change", "info", "frigate changed: frigate: image, by demo", app("frigate")),
        e(3600 * 2 - 40, "restart", "info", "frigate rolled out: Image update", app("frigate")),
        e(3600 * 9, "alert", "ok", "Scheduled job nightly-db-dump ran successfully", { href: "/schedules?find=lab/nightly-db-dump" }),
        e(3600 * 9 + 60, "schedule", "ok", "nightly-db-dump ran", { app: "lab/nightly-db-dump", href: "/schedules?find=lab/nightly-db-dump" }),
        e(3600 * 33, "schedule", "bad", "nightly-db-dump failed", { app: "lab/nightly-db-dump", href: "/schedules?find=lab/nightly-db-dump" }),
        e(3600 * 33 - 900, "alert", "warn", "Scheduled job nightly-db-dump failed", { href: "/schedules?find=lab/nightly-db-dump" }),
        // A restart carries the host its pod ran on (#871), so the Host menu has more than maintenance.
        // scripts/audit_pages.mjs "timeline-host" filters by this host.
        ...[14, 15.5, 17, 20].map(h => e(3600 * h, "restart", "warn", "paperless restarted: Ran out of memory (limit 1 GiB)",
          { ...app("paperless"), host: "harvester-node1" })),
        e(3600 * 26, "change", "info", "paperless changed: app: memory max, outside Homestead", app("paperless")),
        e(3600 * 40, "host", "info", "harvester-node2 went into maintenance (OS update), back after 6 min", { host: "harvester-node2", href: "/nodes?node=harvester-node2" }),
        e(3600 * 40 - 120, "alert", "warn", "harvester-node2 is not ready", { host: "harvester-node2", href: "/nodes?node=harvester-node2" }),
        e(3600 * 40 - 480, "alert", "ok", "harvester-node2 is ready again", { host: "harvester-node2", href: "/nodes?node=harvester-node2" }),
        e(3600 * 50, "change", "info", "home-assistant changed: home-assistant: image, by demo", app("home-assistant")),
        e(3600 * 50 - 30, "action", "info", "demo POST /api/workload/update", app("home-assistant")),
      ].filter(x => x.at > since && !(scenario === "incidents" && x.kind === "restart")).sort((a, b) => b.at - a.at);
      const counts = all.reduce((c, x) => ({ ...c, [x.kind]: (c[x.kind] || 0) + 1 }), {});
      const unread = scenario === "incidents" ? [{ source: "restarts", label: "App restarts",
        reason: "Homestead could not read restarts.json on its data volume (Permission denied), so it changed nothing; the saved data is kept" }] : [];
      return { since: Math.round(since), now, last_here: Math.round(now - 2.6 * 86400), clamped: asked > 0 && asked < now - 30 * 86400,
        entries: all, counts, more: 0, unread };
    },
    "/api/timeline/seen": () => ({ ok: true, since: Math.round(Date.now() / 1000 - 2.6 * 86400) }),
    // The summary push (#921): the demo person gets one on Sunday evenings; a
    // change lasts until the page reloads. Next is worked out in this browser's
    // own time, near enough for a demo (the server uses the chosen zone).
    "/api/timeline/summary": (url, init) => {
      const nextOf = s => {
        const at = new Date(); at.setMinutes(0, 0, 0); at.setHours(s.hour);
        while (at <= new Date() || (s.every === "weekly" && (at.getDay() + 6) % 7 !== s.day)) at.setDate(at.getDate() + 1);
        return Math.round(at / 1000);
      };
      if (init?.method === "POST") {
        const body = JSON.parse(init.body || "{}");
        demoState.summary = body.every === "off" ? { every: "off" } : { ...body, day: body.day ?? 0 };
      }
      const s = demoState.summary || { every: "weekly", day: 6, hour: 18, tz: "Europe/London", result: "sent to 2 devices" };
      if (s.every === "off") return s;
      const next = nextOf(s);
      return { ...s, next, sent_at: s.result ? next - 7 * 86400 + 40 : undefined };
    },
    // Quiet hours: the demo person has them every night from 23:00 to 07:00,
    // with two alerts held while they last; a change lasts until the page
    // reloads. Worked out in this browser's own time, near enough for a demo
    // (the server uses the chosen zone).
    "/api/alerts/quiet-hours": (url, init) => {
      const shown = s => {
        const now = Date.now() / 1000, at = (day, hhmm) => {
          const [h, m] = String(hhmm).split(":").map(Number), when = new Date();
          when.setDate(when.getDate() + day); when.setHours(h, m, 0, 0);
          return Math.round(when / 1000);
        };
        let until = null, next = null, ended = null;
        for (let day = -1; s.on && day <= 7; day++) {
          const start = at(day, s.start), end = at(day + (s.end <= s.start ? 1 : 0), s.end);
          if (!s.days.includes((new Date(start * 1000).getDay() + 6) % 7)) continue;
          if (start <= now && now < end) until = end;
          else if (start > now && next === null) next = start;
          else if (end <= now) ended = end;
        }
        return { on: !!s.on, start: s.start, end: s.end, days: s.days, tz: s.tz, quiet_now: until !== null, until,
          next, held: until !== null ? s.held || 0 : 0,
          sent_at: ended && ended + 60, result: ended ? "sent to 2 devices" : "" };
      };
      const old = demoState.quietHours || { on: true, start: "23:00", end: "07:00", days: [0, 1, 2, 3, 4, 5, 6], tz: "Europe/London", held: 2 };
      if (init?.method !== "POST") return shown(old);
      const body = JSON.parse(init.body || "{}"), before = shown(old);
      // Refused as the server refuses them, with its words.
      if (body.on) {
        if (!Array.isArray(body.days) || !body.days.length) throw new Error("Choose at least one day.");
        if (body.start === body.end) throw new Error("Quiet hours need a start and an end that differ.");
        try { new Intl.DateTimeFormat("en", { timeZone: body.tz }); } catch { throw new Error(`The time zone ${body.tz} is not one Homestead knows.`); }
      }
      // Saved again unchanged, nothing is sent (as on the server).
      if (body.on === old.on && (!body.on || ["start", "end", "tz"].every(k => body[k] === old[k]) && String(body.days) === String(old.days)))
        return { ...before, releasing: 0 };
      demoState.quietHours = body.on ? { ...body, held: 0 } : { ...old, on: false, held: 0 };
      return { ...shown(demoState.quietHours), releasing: before.held };
    },
    "/api/changes/undo": (url, init) => ({ ok: true, detail: `${JSON.parse(init?.body || "{}").name} is back to its settings from before that change; its pods are being replaced` }),
    "/api/flow": {
      nodes: nodes.map((n, i) => ({ id: `n:${n.name}`, name: n.name, copies: i === 0
        ? [{ vid: "v:home", vol: "home-assistant", running: true }, { vid: "v:paperless", vol: "paperless-data", running: true }]
        : i === 1 ? [{ vid: "v:frigate", vol: "frigate-config", running: true }, { vid: "v:home", vol: "home-assistant", running: true }]
        : [{ vid: "v:paperless", vol: "paperless-data", running: true }, { vid: "v:frigate", vol: "frigate-config", running: true },
          { vid: "v:ubuntu", vol: "ubuntu-2404", running: true }, { vid: "v:router", vol: "router-disk", running: false },
          { vid: "v:orphan", vol: "paperless-old-copy", running: false }],
        ips: [demoNodeIps[n.name]], vips: network.addresses.nodes[i].vips })),
      volumes: [{ id: "v:frigate", name: "frigate-config", replicas: 2, size_gb: 20, robustness: "healthy", attached: "harvester-node2" },
        { id: "v:home", name: "home-assistant", replicas: 2, size_gb: 10, robustness: "healthy", attached: "harvester-node1" },
        { id: "v:paperless", name: "paperless-data", replicas: 2, size_gb: 100, robustness: "healthy", attached: "harvester-node3" },
        { id: "v:ubuntu", name: "ubuntu-2404", replicas: 1, size_gb: 40, robustness: "healthy", attached: "harvester-node3" },
        { id: "v:router", name: "router-disk", replicas: 1, size_gb: 16, robustness: "unknown", attached: "" },
        { id: "v:orphan", name: "paperless-old-copy", replicas: 1, size_gb: 100, robustness: "unknown", attached: "" }],
      workloads: [{ id: "w:lab/frigate", name: "frigate", ns: "lab", kind: "container", node: "harvester-node2", hardware: ["igpu", "coral_usb"], uptime: 472221, cpu: .84, mem_mb: 1840, claims: [{ pvc: "frigate-config", vid: "v:frigate" }], ports: [{ name: "web", port: 5000, vip: "192.0.2.214" }],
          // Found in its settings, with no Starts after rule: a dotted "uses" arrow.
          uses: [{ id: "w:lab/mosquitto", provides: "broker" }] },
        { id: "w:lab/home-assistant", name: "home-assistant", ns: "lab", kind: "container", node: "harvester-node1", hardware: [], uptime: 912400, cpu: .31, mem_mb: 738, claims: [{ pvc: "home-assistant", vid: "v:home" }], ports: [{ name: "web", port: 8123, vip: "192.0.2.215" }],
          after: [{ id: "w:lab/postgres", committed: true }], uses: [{ id: "w:lab/mosquitto", provides: "broker" }] },
        { id: "w:lab/paperless", name: "paperless", ns: "lab", kind: "container", node: "harvester-node3", hardware: [], uptime: 220190, cpu: .18, mem_mb: 512, claims: [{ pvc: "paperless-data", vid: "v:paperless" }], ports: [{ name: "web", port: 8000, vip: "192.0.2.216" }],
          // Also found in its settings: drawn once, as Starts after.
          after: [{ id: "w:lab/postgres", committed: true }], uses: [{ id: "w:lab/postgres", provides: "database" }] },
        { id: "w:lab/mosquitto", name: "mosquitto", ns: "lab", kind: "container", node: "harvester-node1", hardware: [], uptime: 912000, cpu: .02, mem_mb: 18, claims: [], ports: [] },
        // Stopped in these fixtures, as the Apps list has it; the healthy scenario starts it.
        { id: "w:lab/postgres", name: "postgres", ns: "lab", kind: "container", node: "", hardware: [], uptime: 0, cpu: 0, mem_mb: 0, claims: [], ports: [] },
        { id: "w:vm-ubuntu", name: "ubuntu", ns: "lab", kind: "vm", node: "harvester-node3", running: true, state: "Running", ip: "192.0.2.61", hardware: [], uptime: 86400, cpu: .22, mem_mb: 1540, claims: [{ pvc: "ubuntu-2404", vid: "v:ubuntu" }], ports: [{ name: "ssh", port: 22, vip: "192.0.2.217" }] },
        { id: "w:vm-router", name: "router", ns: "lab", kind: "vm", node: "", running: false, state: "Stopped", ip: "", hardware: [], uptime: 0, cpu: 0, mem_mb: 0, claims: [{ pvc: "router-disk", vid: "v:router" }], ports: [] }],
      // A nightly backup per app, as a cluster with ReadWriteOnce volumes has:
      // one failed last night, so the collapsed lane still says so.
      jobs: [{ id: "j:lab/backup-frigate", name: "backup-frigate", ns: "lab", schedule: "15 2 * * *", time_zone: "", suspended: false,
          last_run: new Date(Date.now() - 9 * 3600e3).toISOString(), last_success: "", running: 0, last_failed: true, claims: [{ pvc: "frigate-config", vid: "v:frigate" }] },
        { id: "j:lab/backup-home-assistant", name: "backup-home-assistant", ns: "lab", schedule: "0 2 * * *", time_zone: "", suspended: false,
          last_run: new Date(Date.now() - 9.2 * 3600e3).toISOString(), last_success: new Date(Date.now() - 9.2 * 3600e3 + 40e3).toISOString(),
          running: 0, last_failed: false, claims: [{ pvc: "home-assistant", vid: "v:home" }] },
        { id: "j:lab/backup-paperless", name: "backup-paperless", ns: "lab", schedule: "30 2 * * *", time_zone: "", suspended: false,
          last_run: new Date(Date.now() - 8.7 * 3600e3).toISOString(), last_success: new Date(Date.now() - 8.7 * 3600e3 + 52e3).toISOString(),
          running: 0, last_failed: false, claims: [{ pvc: "paperless-data", vid: "v:paperless" }] }],
      vips: [{ id: "i:192.0.2.214", ip: "192.0.2.214", kind: "vip", node: "harvester-node1", state: "ok", ports: [{ app: "frigate", port: 5000 }] },
        { id: "i:192.0.2.215", ip: "192.0.2.215", kind: "vip", node: "harvester-node1", state: "ok", ports: [{ app: "home-assistant", port: 8123 }] },
        { id: "i:192.0.2.216", ip: "192.0.2.216", kind: "vip", node: "harvester-node1", state: "ok", ports: [{ app: "paperless", port: 8000 }] },
        { id: "i:192.0.2.217", ip: "192.0.2.217", kind: "vip", node: "harvester-node3", state: "ok", ports: [{ app: "ubuntu", port: 22 }] }],
      uses_state: "read",
    },
  });

  const diagnosticDemoId = "0123456789abcdef0123456789abcdef";
  const diagnosticReports = [{ id: diagnosticDemoId, title: "Container restart fails", comment: "Restart did not return the container to Ready.",
    version: "2.8.294-dev.3", created: Date.now() / 1000, updated: Date.now() / 1000, expires: Date.now() / 1000 + 86400,
    status: "ready", truncated: false, events: [{ kind: "click", at: 8000, action: "restart", target: "button:2" },
      { kind: "request", at: 9000, method: "POST", path: "/api/restart", status: 503, duration: 824 }],
    sources: { "homestead.log": "workload=frigate host=harvester-node1 address=192.0.2.207" },
    manifest: [{ source: "homestead.log", state: "included" }, { source: "homestead-previous.log", state: "unavailable" }] }];
  responses["/api/diagnostics"] = () => diagnosticReports.map(row => ({ ...row, events: row.events.length }));
  responses["/api/diagnostics/start"] = (url, init) => {
    const input = JSON.parse(init.body || "{}");
    const row = { ...structuredClone(diagnosticReports[0]), id: crypto.randomUUID().replaceAll("-", ""), title: input.package ? "Logs package" : "Bug report",
      comment: "", status: input.package ? "draft" : "recording", created: Date.now() / 1000, events: [] };
    diagnosticReports.push(row); return { ...row, events: 0 };
  };
  responses["/api/diagnostics/report"] = url => {
    const row = structuredClone(diagnosticReports.find(row => row.id === url.searchParams.get("id")) || diagnosticReports[0]);
    row.format = url.searchParams.get("format") || "anonymised";
    if (row.format === "anonymised") row.sources = { "homestead.log": "workload=<identifier-1> host=<identifier-2> address=<identifier-3>" };
    return row;
  };
  for (const path of ["events", "stop", "draft", "prepare", "delete"]) responses[`/api/diagnostics/${path}`] = (url, init) => {
    const input = JSON.parse(init.body || "{}"), row = diagnosticReports.find(row => row.id === input.id);
    if (!row) return { error: "Report not found" };
    if (path === "events") { if (input.batch > (row.lastBatch || 0)) row.events.push(...input.events); row.lastBatch = input.batch; return { batch: input.batch, status: row.status }; }
    if (path === "delete") { diagnosticReports.splice(diagnosticReports.indexOf(row), 1); return { ok: true }; }
    if (path === "stop") row.status = "draft";
    if (path === "draft" || path === "prepare") { row.title = input.title || "Bug report"; row.comment = input.comment || ""; }
    if (path === "prepare") row.status = "ready";
    return { ...row, events: row.events.length };
  };
  responses["/api/diagnostics/issue"] = () => ({ title: "Container restart fails", body: "### What happened\nRestart did not return the container to Ready.\n\n### Diagnostics\nHomestead demo. Identifiers anonymised. No logs attached.", url: "https://github.com/homestead-lab/homestead/issues/new?title=Container%20restart%20fails", comment_shortened: false });
  // Certificates and keys that expire (homestead_expiry). Dates are relative to now.
  const expiryNow = () => Date.now() / 1000;
  const expiryState = (days, renews, overdue) => days <= 0 ? "expired" : renews ? "renews" : days <= 7 ? "critical"
    : days <= 21 || overdue ? "warn" : "ok";
  const expiryRow = (kind, namespace, name, days, { renews = false, overdue = false, note = "" } = {}) => ({ kind, namespace, name,
    not_after: Math.round(expiryNow() + days * 86400), days_left: Math.trunc(days), state: expiryState(days, renews, overdue),
    note, renews, overdue });
  responses["/api/expiry"] = () => {
    const items = [
      expiryRow("tls-secret", "media", "photos-tls", 5.4),
      expiryRow("certificate", "apps", "wiki-example-com", 48.2, { overdue: true, note: "Renewal is overdue: cert-manager has not renewed it" }),
      expiryRow("tls-secret", "lab", "mqtt-broker-tls", -3.1),
      expiryRow("tls-secret", "lab", "printer-tls", 16.6),
      expiryRow("certificate", "lab", "homestead-example-com", 61.3, { renews: true, note: "cert-manager renews it" }),
      expiryRow("certificate", "monitoring", "grafana-internal", 290, { renews: true, note: "cert-manager renews it" }),
      expiryRow("api-server", "", "Kubernetes API server", 350.2, { note: "k3s and RKE2 renew it when the server restarts close to its expiry" }),
      expiryRow("webhook-ca", "", "virt-api-validator", 4.7, { renews: true, note: "Its operator rotates it (it lives 7 days)" }),
      expiryRow("webhook-ca", "", "cdi-api-validate", 1.3, { renews: true, note: "Its operator rotates it (it lives 2 days)" }),
      expiryRow("webhook-ca", "", "longhorn-webhook-validator", 3632),
      expiryRow("tls-secret", "data", "postgres-server-tls", 3412),
      { ...expiryRow("tls-secret", "lab", "old-import", 0), not_after: null, days_left: null, state: "unknown",
        note: "Homestead could not read the certificate in tls.crt" },
    ];
    const order = ["expired", "critical", "warn", "unknown", "ok", "renews"];
    items.sort((a, b) => (order.indexOf(a.state) - order.indexOf(b.state)) || ((a.not_after ?? 1e12) - (b.not_after ?? 1e12)));
    return { checked_at: Math.round(expiryNow() - 1260), items, counts: Object.fromEntries(order.map(s => [s, items.filter(r => r.state === s).length])),
      errors: {}, partial: false, stale: false, max_secrets: 2000, warn_days: 21, critical_days: 7 };
  };
  responses["/api/expiry/keys"] = () => ({ warn_days: 21, critical_days: 7, items: [
    ...demoKeys.keys.map(k => ({ ...expiryRow("api-key", "", k.name, (k.expires - expiryNow()) / 86400), owner: k.owner })),
    { ...expiryRow("fleet-key", "", "Linked-cluster key", 0), not_after: null, days_left: null, state: "no-expiry",
      note: "It has no expiry. It changes when a cluster is unlinked." }] });
  // Events › Audit (#738): the change log and the agent log together, filtered
  // and paged as homestead_audit_view does it.
  const demoChanges = [
    { at: ago(1), who: "demo", via: "browser", addr: "192.0.2.20", what: "POST /api/workload/scale", target: "lab/Deployment/frigate", result: "ok", code: 200 },
    { at: ago(15), who: "alex", via: "browser", addr: "198.51.100.18", what: "POST /api/workload/restart", target: "media/Deployment/jellyfin", result: "ok", code: 200 },
    { at: ago(22), who: "alex", via: "browser", addr: "198.51.100.18", what: "POST /api/settings", result: "refused", code: 403 },
    { at: ago(95), who: "demo", via: "browser", addr: "192.0.2.20", what: "POST /api/snapshots/delete", target: "lab/snap-0412", result: "ok", code: 200 },
    { at: ago(140), who: "demo", via: "key", addr: "192.0.2.20", what: "POST /api/v1/workloads/restart", target: "home/Deployment/home-assistant", result: "ok", code: 200 },
    { at: ago(305), who: "demo", via: "mcp", addr: "198.51.100.7", what: "restore_backup", result: "error", code: 200 },
    { at: ago(720), who: "", via: "none", addr: "203.0.113.7", what: "audit-suppressed", result: "note", detail: "27 more refused requests from 203.0.113.7 in the 60 s since 07:12:03: on stdout, not kept here" },
  ].map(row => ({ source: "changes", ...row }));
  responses["/api/audit/log"] = url => {
    const query = new URL(url, location.origin).searchParams;
    const source = query.get("source") || "", person = (query.get("person") || "").trim().toLowerCase();
    const limit = Math.max(1, Math.min(500, Number(query.get("limit")) || 100)), offset = Math.max(0, Number(query.get("offset")) || 0);
    const agents = responses["/api/agents/audit"].calls.map(c => ({ source: "agents", at: c.at, who: c.owner, via: c.via, addr: c.addr,
      what: c.action, key: c.name, result: c.outcome, detail: c.detail }));
    const rows = [...(source === "agents" ? [] : demoChanges), ...(source === "changes" ? [] : agents)]
      .filter(row => !person || row.who.toLowerCase() === person).sort((a, b) => b.at - a.at);
    return { rows: rows.slice(offset, offset + limit), offset, limit, more: rows.length > offset + limit, partial: false };
  };
  responses["/api/alerts"] = {devices:[],log:[],agents:{enabled:true,pending:2},
    // Held while Homestead restarts a host (homestead_restart_hold): one closed line per host.
    expected:scenario === "healthy" ? [] : [{host:"harvester-node1",alerts:[
      {key:"disks:harvester-node1:disk-1",severity:"critical",category:"outage",title:"Longhorn disk is not ready on harvester-node1",body:"Longhorn reports that it is not ready (/var/lib/longhorn). Check the volume copies, because apps depend on healthy copies.",href:"/nodes?node=harvester-node1&section=storage",since:Math.round(Date.now()/1000)-240},
      {key:"capacity:harvester-node1",severity:"degraded",category:"degraded",title:"Longhorn scheduling is blocked on harvester-node1",body:"The host is not ready in Longhorn",href:"/volumes",since:Math.round(Date.now()/1000)-230}]}],
    active:scenario === "healthy" ? [] : [
    {key:"health:Disk:harvester-node2/sda",version:"demo-drive-24",severity:"degraded",category:"degraded",title:"Drive harvester-node2/sda needs watching",body:"24 reallocated sectors",href:"/nodes",acknowledged:false},
    {key:"health:Node:harvester-node3",version:"demo-node-down",severity:"critical",category:"outage",title:"Host harvester-node3 is not ready",body:"Kubernetes reports NotReady. Review this host.",href:"/nodes",acknowledged:false},
    {key:"audit:filling-fast",version:"demo-audit-fast",severity:"degraded",category:"degraded",title:"The audit log is filling fast",body:"audit.jsonl filled 10 MiB in 12 minutes: something may be flooding Homestead with requests, and older lines on the data volume are being replaced. The pod log keeps every line.",href:"/settings?tab=about",acknowledged:false}
  ]};
  // The sidebar pill's verdict rides on the alerts (#940): the overview's, as read.
  Object.defineProperty(responses["/api/alerts"], "health", {enumerable:true, get() {
    const ov = responses["/api/overview"], issues = ov.health_issues || [], critical = issues.filter(i => i.severity === "critical").length;
    return {state: ov.health_state || ov.health, summary: ov.health_summary || "", critical, degraded: issues.length - critical,
      as_of: Math.round(Date.now() - ov.age_s * 1000) / 1000, age_s: ov.age_s};
  }});
  responses["/api/alerts/acknowledge"] = (url,opts) => {const body=JSON.parse(opts.body || "{}");const row=responses["/api/alerts"].active.find(a=>a.key===body.key && a.version===body.version);if(!row)throw new Error("This alert changed. Refresh and review its current state.");row.acknowledged=!body.undo;return {ok:true};};
  // Log alerts (logalerts.js): counts per minute for the last hour. Front
  // door's rule is over its threshold now; Paperless's is quiet; Jellyfin's
  // app could not be read this minute, so it is not counted (never zero).
  // Ids are the server's; a name may not repeat the query, as on the server.
  // Not in the bell: the bell's own checks count the demo's two alerts.
  {
    const minute = Math.floor(Date.now() / 60000);
    const hour = shape => Array.from({ length: 60 }, (_, i) => [minute - 59 + i, shape(i)]);
    const noise = i => [2, 0, 1, 3, 1, 0, 2, 4, 1, 0][i % 10];
    const ok = { state: "ok", detail: "" };
    const rules = [
      { id: "la-0d3f5a9b2c71", name: "Front door camera errors", apps: ["lab/frigate"], query: "Unable to read frames", regex: false, case: false,
        threshold: 10, window: 1, severity: "degraded", status: ok, counts: hour(i => i > 52 ? 14 + (i % 3) * 6 : i > 30 && i < 35 ? 8 + i % 4 : noise(i)) },
      { id: "la-5e8a1c4f7b20", name: "Paperless OCR timeouts", apps: ["lab/paperless"], query: "timeout waiting for OCR", regex: false, case: false,
        threshold: 3, window: 5, severity: "info", status: ok, counts: hour(i => i === 12 || i === 41 ? 1 : 0) },
      { id: "la-9b6e2d0a3f15", name: "Jellyfin server errors", apps: ["media/jellyfin"], query: "\" 5\\d\\d ", regex: true, case: false,
        threshold: 20, window: 5, severity: "degraded", status: { state: "unread", detail: "could not read jellyfin" }, counts: hour(i => i === 59 ? null : noise(i) * 2) }];
    const refuse = message => { throw new Error(message); };
    const check = body => {
      const name = String(body.name || "").trim(), query = String(body.query || "").trim();
      if (!name || name.length > 60) refuse("give the alert a name of at most 60 characters");
      if (!(body.apps || []).length) refuse("choose the app (or up to five apps) to watch");
      if (!query) refuse("type something to search for");
      if (query.length >= 3 && name.toLowerCase().includes(query.toLowerCase())) refuse("the name may not repeat the search text: alert names reach lock screens and config backups");
      if (!(Number(body.threshold) >= 1)) refuse("the threshold is a number of lines, from 1");
      return { name, apps: body.apps, query: body.query, regex: !!body.regex, case: !!body.case,
        threshold: Number(body.threshold), window: [1, 5, 15].includes(Number(body.window)) ? Number(body.window) : 1, severity: body.severity || "degraded" };
    };
    responses["/api/logalerts"] = (url, init) => {
      if ((init?.method || "GET") === "GET") return { rules, every: 60, max_rules: 20, max_apps: 5, counted_at: Math.round(Date.now() / 1000) - 20 };
      const body = JSON.parse(init.body || "{}"), rule = check(body);
      if (body.id !== undefined) {
        const old = rules.find(r => r.id === body.id) || refuse("that log alert no longer exists; refresh and try again");
        Object.assign(old, rule);
        return old;
      }
      if (rules.length >= 20) refuse("at most 20 log alerts");
      const made = { ...rule, id: `la-${Math.random().toString(16).slice(2, 14).padEnd(12, "0")}`, counts: [], status: { state: "waiting", detail: "" } };
      rules.push(made);
      return made;
    };
    responses["/api/logalerts/delete"] = (url, init) => {
      const at = rules.findIndex(r => r.id === JSON.parse(init.body || "{}").id);
      if (at < 0) refuse("that log alert no longer exists; refresh and try again");
      rules.splice(at, 1);
      return { ok: true };
    };
    responses["/api/logalerts/pause"] = (url, init) => {
      const body = JSON.parse(init.body || "{}");
      const rule = rules.find(r => r.id === body.id) || refuse("that log alert no longer exists; refresh and try again");
      if (typeof body.paused !== "boolean") refuse("say whether to pause the log alert or resume it");
      rule.paused = body.paused;
      rule.status = body.paused ? { state: "paused", detail: "" } : { state: "waiting", detail: "" };
      return { ok: true, paused: body.paused };
    };
    responses["/api/logalerts/preview"] = (url, init) => {
      const body = JSON.parse(init.body || "{}"), rule = check(body), app = rule.apps[0];
      const rate = app.endsWith("/frigate") ? 1 : app.endsWith("/paperless") ? 0.15 : 0.4;
      const counts = hour(i => Math.round((i > 52 ? 16 : i > 30 && i < 35 ? 9 : noise(i)) * rate));
      const over = counts.filter((_, m) => counts.slice(Math.max(0, m - rule.window + 1), m + 1).reduce((a, c) => a + c[1], 0) > rule.threshold).length;
      return { counts, over_minutes: over, unread: [], capped: [] };
    };
  }
  // End of log alerts.
})(window.__homesteadDemo);
