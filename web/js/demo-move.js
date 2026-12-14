/* The demo's answers for moves and linked clusters: /api/move/*, /api/fleet/*, the object store,
   imports, sources. Loaded after demo.js (see there). */
(function (D) {
  if (!D) return;
  const { DEMO_RELEASE, nodes, demoVms, demoGitops, workloads, hardware, volumes, responses } = D;
  Object.assign(responses, {
    // An Unraid server's VMs, as homestead_unraid_vms.plan() maps them.
    "/api/sources/vms": (url, init) => {
      const disk = (path, gb, format, bus, usedGb) => ({ index: 0, path, target: "hdc", unraid_bus: bus, bus: bus === "ide" ? "sata" : bus,
        format, virtual: gb * 2 ** 30, size: format === "raw" ? gb * 2 ** 30 : usedGb * 2 ** 30, used: usedGb * 2 ** 30, size_gb: gb, found: true });
      const vm = (name, state, os, cores, memory, firmware, disks, nic, extra = {}) => ({
        // A VM is picked by its id: its name on Unraid, as the server's plan says.
        id: name, name, slug: name.toLowerCase().replace(/[^a-z0-9]+/g, "-"), state, shut_off: state === "shut off", os, cores, memory, firmware,
        secure_boot: false, tpm: false, hyperv: false, cpu_model: "host-passthrough", machine: "pc-q35-9.2",
        disks: disks.map((d, index) => ({ ...d, index })), nic: { bridge: "br0", model: "virtio-net", nic_model: "virtio", ...nic },
        dropped: [], notes: [], ready: true, problem: "", ...extra });
      return { source: JSON.parse(init?.body || "{}").name || "unraid", virsh: true, vms: [
        vm("home-assistant", "shut off", "linux", 2, "4Gi", "uefi", [disk("/mnt/user/domains/home-assistant/haos_ova-16.2.qcow2", 32, "qcow2", "virtio", 6)],
          { mac: "52:54:00:4b:21:9e" }),
        vm("ubuntu-dev", "shut off", "ubuntu", 4, "6Gi", "bios", [disk("/mnt/user/domains/ubuntu-dev/vdisk1.img", 40, "raw", "virtio", 11)],
          { mac: "52:54:00:18:c3:5d" }),
        vm("win11-desk", "running", "windows11", 4, "8Gi", "uefi",
          [disk("/mnt/user/domains/win11-desk/vdisk1.img", 80, "raw", "sata", 18), disk("/mnt/user/domains/win11-desk/vdisk2.img", 100, "qcow2", "virtio", 2)],
          { mac: "52:54:00:3a:1c:07" },
          { tpm: true, hyperv: true,
            dropped: [{ what: "GPU or PCI device", detail: "0000:01:00.0", hardware: true, reason: "passthrough is tied to Unraid's hardware; add it from Homestead's hardware devices in Edit VM" },
              { what: "CD-ROM", detail: "virtio-win-0.1.262.iso", reason: "an ISO is only needed to install. Add one in Edit VM if it is still needed." },
              { what: "CPU pinning", detail: "vcpupin", reason: "Unraid's own tuning for its cores; the core count comes across" }],
            notes: ["its TPM comes across as a new one - Unraid keeps the old one's contents - so BitLocker, if it is on, asks once for its recovery key"] }),
      ] };
    },
    "/api/sources/vms/shutdown": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      return { ok: true, message: `Asked ${body.source} to shut ${body.vm} down. It shows as shut off once the guest has stopped.` };
    },
    // Two linked clusters (branch answers, dr-site is off) and staging, added for
    // moves before linking existed.
    "/api/move/clusters": [
      { name: "branch", label: "Branch office", url: "http://192.0.2.250:8088", user: "", fleet: true, id: "b2c0de" },
      { name: "dr-site", label: "DR site", url: "http://192.0.2.251:8088", user: "", fleet: true, id: "c3beef" },
      { name: "staging", url: "http://192.0.2.252:8088", user: "admin", added: "2026-05-02 18:40" }],
    "/api/move/clusters/check": (url, init) => {
      const name = JSON.parse(init?.body || "{}").name;
      if (name === "dr-site") return { name, version: "", protocol: null, local_version: DEMO_RELEASE, local_protocol: 1,
        state: "unreachable", message: "could not reach dr-site: no answer from http://192.0.2.251:8088" };
      if (name === "staging") return { name, version: "2.8.190", protocol: 1, local_version: DEMO_RELEASE,
        local_protocol: 1, state: "differs", compatible: true,
        message: `staging runs 2.8.190 and this one ${DEMO_RELEASE}. Moves work between them, and this Homestead is the newer of the two.` };
      return { name, version: DEMO_RELEASE, protocol: 1, local_version: DEMO_RELEASE, local_protocol: 1,
        state: "same", compatible: true, message: `Both run Homestead ${DEMO_RELEASE}.` };
    },
    "/api/move/clusters/add": [], "/api/move/clusters/remove": [],
    // branch is ready to move from; staging has no backup storage yet.
    "/api/move/clusters/readiness": (url, init) => JSON.parse(init?.body || "{}").name === "dr-site"
      ? { version: { state: "unreachable", message: "could not reach dr-site" }, storage: {}, target: {}, ready: false }
      : JSON.parse(init?.body || "{}").name === "staging"
      ? { version: { compatible: true }, storage: { deployed: false }, target: { configured: false, error: "no backup target" }, ready: false,
          shared_vip: "192.0.2.245", free_vips: [{ ip: "192.0.2.246", label: "spare", from: "vips" }, { ip: "192.0.2.230", label: "", from: "pool" }] }
      : { version: { compatible: true }, storage: { deployed: true, ready: true, reachable_off_cluster: true },
          target: { configured: true, reachable_off_cluster: true, answers: true, url: "s3://homestead-backups@us-east-1/",
            endpoint: "http://192.0.2.250:9000" }, ready: true },
    "/api/move/clusters/storage": { ok: true, detail: "backup storage is starting on staging at http://192.0.2.244:9000" },
    "/api/move/inventory": { namespace: "lab", movable: 2, workloads: [] },
    "/api/move/remote": { cluster: "branch", url: "http://192.0.2.250:8088",
      namespace: "lab", version: DEMO_RELEASE, protocol: 1, movable: 2, workloads: [
        { name: "frigate", namespace: "lab", kind: "container", image: "ghcr.io/blakeblackshear/frigate:stable",
          replicas: 1, running: true, containers: ["frigate"], hardware: ["igpu"],
          ports: [{ container: 5000, protocol: "TCP" }], movable: true, blockers: [],
          volumes: [{ claim: "frigate-config", path: "/config", sub_path: "", read_only: false,
            size_gb: 10, storage_class: "longhorn-r2", access_modes: ["ReadWriteOnce"] }] },
        { name: "mosquitto", namespace: "lab", kind: "container", image: "eclipse-mosquitto:2",
          replicas: 1, running: false, containers: ["mosquitto"], hardware: [],
          ports: [{ container: 1883, protocol: "TCP" }], movable: true, blockers: [],
          volumes: [{ claim: "mosquitto-appdata", path: "/mosquitto/data", sub_path: "", read_only: false,
            size_gb: 10, storage_class: "longhorn-r2", access_modes: ["ReadWriteOnce"] }] },
        { name: "legacy-app", namespace: "lab", kind: "container", image: "legacy:1",
          replicas: 1, running: true, containers: ["legacy-app"], hardware: [], ports: [],
          movable: false, blockers: ["/etc/app comes from a configMap Homestead did not create"],
          volumes: [] }],
      vms: [{ name: "home-assistant-os", namespace: "lab", kind: "vm", running: true, cores: 2,
        memory: "4Gi", replicas: 1, containers: [], ports: [], hardware: [], movable: true, blockers: [],
        warnings: ["uses the lab/vlan20 network, which must exist on the destination"],
        volumes: [{ claim: "haos-disk-0", path: "rootdisk", sub_path: "", read_only: false,
          size_gb: 32, storage_class: "longhorn-haos", access_modes: ["ReadWriteMany"] }] }],
      volumes: [
        { name: "frigate-config", namespace: "lab", kind: "volume", size_gb: 10, storage_class: "longhorn-r2",
          access_modes: ["ReadWriteOnce"], volume_mode: "Filesystem", used_by: ["frigate"], movable: false,
          blockers: ["in use by frigate; stop it, or move it instead, which brings this volume with it"], warnings: [] },
        { name: "media-archive", namespace: "lab", kind: "volume", size_gb: 500, storage_class: "longhorn-r2",
          access_modes: ["ReadWriteOnce"], volume_mode: "Filesystem", used_by: [], movable: true, blockers: [], warnings: [] },
        { name: "mosquitto-appdata", namespace: "lab", kind: "volume", size_gb: 10, storage_class: "longhorn-r2",
          access_modes: ["ReadWriteOnce"], volume_mode: "Filesystem", used_by: ["mosquitto"], movable: true, blockers: [],
          warnings: ["mosquitto uses it and stays here, stopped"] }] },
    // One path, two questions: where this can move within the cluster (GET),
    // and what bringing it from another cluster involves (POST).
    "/api/move/hello": { protocol: 1, namespace: "lab", capabilities: ["copy-source-lease", "copy-destination"] },
    "/api/move/plan": (url, init) => (init?.method || "GET") !== "GET" && JSON.parse(init.body || "{}").cluster === "dr-site"
      ? { ok: false, blockers: ["dr-site: this cluster has no Longhorn backup target; set up backup storage under Data protection first"],
          warnings: [], claims: [], fixes: [{ kind: "source-storage", cluster: "dr-site" }] }
      : (init?.method || "GET") === "GET" ? {
      current: "harvester-node2", recommended: "harvester-node1",
      requirements: { devices: [{ id: "igpu", label: "Intel/AMD iGPU" }], features: ["igpu"], labels: {}, resources: {} },
      candidates: [
        { name: "harvester-node2", ok: true, current: true, pods_wl: 3, score: 71, cpu_after: 42, mem_after: 54,
          hardware: { igpu: true, coral_usb: true }, temp_c: 34, why: [] },
        { name: "harvester-node1", ok: true, current: false, pods_wl: 2, score: 88, cpu_after: 31, mem_after: 66,
          hardware: { igpu: true }, temp_c: 39, why: [] },
        { name: "harvester-node3", ok: false, current: false, pods_wl: 1, score: 0, cpu_after: 24, mem_after: 49,
          hardware: {}, temp_c: 36, why: ["no Intel/AMD iGPU on this host"] }] } : (() => {
      const body = JSON.parse(init.body || "{}"), isVm = body.kind === "vm", copy = body.transfer_mode === "copy";
      const hardware = isVm && body.name === "gpu-desktop", mapping = body.host_devices?.display;
      const deviceReady = !hardware || mapping && "resource" in mapping;
      return {
      ok: !!deviceReady, blockers: deviceReady ? [] : ["Choose a destination device or Leave out for display"], cluster: body.cluster || "branch", kind: body.kind || "container", name: body.name || "frigate",
      host_devices: hardware ? [{name:"display",resource:"example.test/source-gpu",gpu:true,rom:true}] : [],
      device_resources: hardware ? [{resource:"homestead.io/pci-10de-1e87",label:"10DE:1E87",kind:"pci",nodes:["harvester-node1"]}] : [],
      device_hosts: hardware && mapping?.resource ? ["harvester-node1"] : [],
      transfer_mode: copy ? "copy" : "move",
      storage_class: body.storage_class || "longhorn-r2", storage_classes: ["longhorn-r2", "longhorn-r3"],
      all_storage_classes: ["longhorn-r2", "longhorn-r3", "local-path"],
      namespace: body.namespace || "lab", joined: false, will_run: !copy, addresses: isVm ? [] : ["frigate on 192.0.2.242"],
      warnings: [...(copy && isVm ? ["The VM copy gets new MAC addresses and a firmware UUID. Review guest static IP and network settings before starting it"] : []),
        "this cluster's Longhorn backup target changes for this transfer. It moves from (none) to s3://homestead-backups@us-east-1/, then returns to its previous setting; backups already written to the old one stay there"],
      claims: [{ claim: isVm ? "haos-disk-0" : "frigate-config", size_gb: isVm ? 32 : 10, access_mode: isVm ? "ReadWriteMany" : "ReadWriteOnce",
        volume_mode: isVm ? "Block" : "Filesystem", backing_image: "" }], total_gb: isVm ? 32 : 10 };
      })(),
    "/api/move/start": { id: "d1", status: "running" },
    "/api/move/moves/retry": { ok: true }, "/api/move/moves/abandon": { ok: true },
    // A copy to another cluster whose record is gone there: win-dev stays held here.
    "/api/move/holds": () => ({
      holds: [{ kind: "vm", namespace: "lab", name: "win-dev", uid: "win-dev-uid", transfer_id: "8ef45685f537",
        kept_running: true, copy: true, backups: 3, since: Date.now() / 1000 - 7 * 3600 }],
      leftovers: [{ transfer_id: "0d91293d1979", source_uid: "gpu-ssd-w11-uid", kind: "vm", namespace: "lab",
        name: "gpu-ssd-w11", backups: 2, snapshots: 2, deleting: 0 }] }),
    "/api/move/holds/release": { ok: true, complete: true, pending: [], retained: [], detail: "win-dev kept running throughout the copy" },
    "/api/move/holds/tidy": { ok: true, complete: true, pending: [], retained: [], detail: "Removed what the transfer left here" },
    "/api/move/moves/finish": { ok: true, message: "mosquitto is here now. Removed workload mosquitto on branch" },
    "/api/move/moves": () => [
      { id: "d2", cluster: "branch", kind: "container", name: "grafana", source_namespace: "lab",
        namespace: "lab", status: "failed", phase: "joining", phase_index: 0, source_stopped: false,
        phases: ["joining", "quiescing", "backing-up", "syncing", "restoring", "creating", "starting", "done"],
        progress: 1, message: "this cluster cannot reach branch's backup storage at http://192.0.2.108:9000. Give it an address this cluster can reach - branch's Migration button under Linked clusters - then retry",
        source_removed: false, created_at: new Date(Date.now() - 2 * 60e3).toISOString(), claims: [] },
      { id: "d1", cluster: "branch", kind: "container", name: "frigate", source_namespace: "lab",
        namespace: "lab", status: "running", phase: "restoring", phase_index: 4,
        phases: ["joining", "quiescing", "backing-up", "syncing", "restoring", "creating", "starting", "done"],
        progress: 71, message: "Restoring 1 volume here: 54%", source_removed: false,
        created_at: new Date(Date.now() - 8 * 60e3).toISOString(), claims: [] },
      { id: "d0", cluster: "branch", kind: "container", name: "mosquitto", source_namespace: "lab",
        namespace: "lab", status: "succeeded", phase: "done", phase_index: 7,
        phases: ["joining", "quiescing", "backing-up", "syncing", "restoring", "creating", "starting", "done"],
        progress: 100, message: "mosquitto is running here. It stays stopped on branch until it is removed there.",
        source_removed: false, created_at: new Date(Date.now() - 50 * 60e3).toISOString(), claims: [] }],
    "/api/objectstore": { deployed: true, ready: true, endpoint: "http://192.0.2.244:9000",
      reachable_off_cluster: true, bucket: "homestead-backups", size_gb: 100,
      backup_url: "s3://homestead-backups@us-east-1/",
      longhorn: { pointed: true, state: "complete", detail: "Longhorn backs up to this store" },
      image: "quay.io/minio/minio:RELEASE.2024-09-22T00-33-43Z" },
    "/api/objectstore/deploy": { ok: true, endpoint: "http://192.0.2.244:9000",
      bucket: "homestead-backups", access_key: "homestead" },
    "/api/objectstore/longhorn": { url: "s3://homestead-backups@us-east-1/",
      secret: "homestead-backup-credentials", endpoint: "http://192.0.2.244:9000",
      reachable_off_cluster: true, detail: "Longhorn will back up here" },
    "/api/objectstore/remove": { ok: true, detail: "object storage removed" },
    "/api/move/clusters/target": { pending: true, detail: "Backup target switch queued. Homestead tries again when the storage is ready." },
    "/api/sources": (url, init) => {
      const source={name:"unraid",host:"192.0.2.10",port:22,user:"root",kind:"unraid",base_path:"/mnt/user/appdata",ssh_trust:{fingerprint:"SHA256:demo-previous-key"}};
      return init?.method === "POST" ? {ok:true,sources:[{...source,...JSON.parse(init.body),password:undefined,ssh_trust:undefined}]} : [source];
    },
    "/api/sources/scan": (url, init) => ({name:JSON.parse(init.body).name,key:"ssh-ed25519 DEMO-ONLY-PUBLIC-KEY",algorithm:"ssh-ed25519",
      fingerprint:"SHA256:DEMOonly4xWbYyR7bTfSYJyaJs6vzc87vQY8Gk5kCbo",connection:{host:"192.0.2.10",port:22},
      changed:!!window.__demoSourceKeyChanged,previous:window.__demoSourceKeyChanged?"SHA256:demo-previous-key":"",capacity_token:"demo-source-review"}),
    "/api/sources/trust": {ok:true},
    "/api/sources/containers": { containers: [{ name: "media-server", image: "example/media-server:latest", state: "running" }] },
    "/api/sources/browse": { entries: ["media-server", "home-automation"] },
    "/api/sources/inspect": { name: "media-server", image: "example/media-server:latest", remote_path: "/mnt/user/appdata/media-server",
      source_container_id:"a".repeat(64), source_running:true,
      mount_path: "/config", ports: [{ container: 8096, host: 8096, protocol: "TCP", expose: true }],
      env: { PUID: "1000", PGID: "1000" }, hardware: [], network_mode: "loadbalancer",
      guessed_path: false, shm_mb: 512,
      command: ["/init"], args: ["media-server", "--port", "8096"], working_dir: "/app",
      user: "1000:1000", run_as_user: 1000, run_as_group: 1000,
      mounts: [{ source: "/mnt/user/appdata/media-server", path: "/config", type: "bind" },
        { source: "/mnt/user/appdata/media-server/transcode", path: "/transcode", type: "bind" },
        { source: "/mnt/user/media", path: "/media", type: "bind" },
        { source: "", path: "/tmp/cache", type: "tmpfs", size_mb: 1000 }] },
    "/api/import/preview": (url, init) => {
      const cfg = JSON.parse(init?.body || "{}");
      const capacity = {blocked:false, requires_confirmation:true, additional:1,
        pod_request_gb:.25, pod_cpu_request_percent:5, pod_memory_gb:1,
        warnings:["Projected RAM reaches 91% on lab-node-1. This capacity warning may be overridden."],
        candidates:[{name:"lab-node-1",eligible:true,used_gb:6.3,capacity_gb:8,projected_gb:7.3,projected_percent:91,
          metrics_available:true,reservations_known:true,reserved_gb:5,request_slots:8,reasons:[],warnings:[]}]};
      return {capacity:{blocked:false,requires_confirmation:true,warnings:[
        "Imported files may replace existing files. Stop the source application or use a consistent backup.",
        "The application stays stopped. Review its start after the copy completes."]},
        capacity_token:"demo-import-review",volumes:cfg.volumes || [],
        phases:[{title:"Copy files",capacity:{...capacity,pod_request_gb:.12,pod_memory_gb:.5}},
          {title:"Imported application",capacity}]};
    },
    "/api/import": { ok: true, job: "homestead-import-media-server", pvc: "media-server-appdata",
      deployment: "media-server", note: "Deployment created stopped. Start it once the copy job finishes." },
    "/api/imports/delete": { ok: true, message: "Import removed", removed: [] },
    "/api/imports/cleanup-plan": (url, init) => {
      if (JSON.parse(init.body).name === "homestead-import-photos") return {journalled:true,known:true,volumes:[]};
      if (JSON.parse(init.body).name === "homestead-import-notes") return {journalled:true,known:true,removable:true,workload:"notes",services:["notes"],volumes:[{name:"notes-appdata",created:true}]};
      const name = JSON.parse(init?.body || "{}").name || "";
      return name.includes("obsidian")
        ? { job: name, namespace: "lab", workload: "obsidian", volume: "obsidian-appdata",
            volume_created: true, known: true,
            volumes: [{ name: "obsidian-appdata", created: true },
                      { name: "obsidian-vault", created: true }] }
        : { job: name, namespace: "lab", workload: "plex", volume: "plexmedia",
            volume_created: false, known: true,
            volumes: [{ name: "plexmedia", created: false },
                      { name: "plex-config", created: true }] };
    },
    "/api/sources/measure": { total_bytes: 9663676416, complete: false, suggested_gb: 12,
      timeout_seconds: 25, missing: ["/mnt/user/appdata/media-server/old-config"], paths: [
        { path: "/mnt/user/appdata/media-server", bytes: 1073741824, measured: true,
          exists: true, timed_out: false, gross_bytes: 9663676416 },
        { path: "/mnt/user/appdata/media-server/transcode", bytes: 8589934592, measured: true,
          exists: true, timed_out: false },
        { path: "/mnt/user/appdata/media-server/old-config", bytes: null, measured: false,
          exists: false, timed_out: false },
        { path: "/mnt/user/media", bytes: null, measured: false, exists: true,
          timed_out: true } ] },
    "/api/imports": [
      { name: "homestead-import-plex", app: "plex", state: "running", start: "2026-09-21T08:40:00Z",
        active: 1, succeeded: 0, failed: 0, step: 2, steps: 4, folder: "transcode",
        detail: "nas-01:/mnt/user/appdata/plex/transcode -> /transcode",
        step_percent: 50, percent: 37.5, rate: "22.10MB/s" },
      { name: "homestead-import-obsidian", app: "obsidian", state: "failed", percent: 12,
        start: "2026-09-21T07:55:00Z", active: 0, succeeded: 0, failed: 1, step: 1, steps: 3,
        folder: "config", step_percent: 36, rate: "", error: "ran out of space on the volume",
        error_detail: 'rsync: [receiver] write failed on "/appdata/home-assistant_v2.db": No space left on device (28)' },
      { name: "homestead-import-krusader", app: "binhex-krusader", state: "done", percent: 100,
        start: "2026-09-21T08:12:00Z", end: "2026-09-21T08:19:00Z", active: 0, succeeded: 1, failed: 0 },
    ],
    "/api/move/preview": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      return { capacity_token: "demo-host-move", managed: demoGitops(body), capacity: {
        blocked: false, requires_confirmation: true, additional: 1, candidates: [],
        pod_request_gb: 0.5, pod_memory_gb: 1, pod_cpu_request_percent: 10,
        warnings: ["Demo snapshot: all containers stop before replacements start. Placement is not reserved."],
        rollout: { strategy: "Recreate", replicas: 1, ownership_known: true, owned_pods: [], release_request_gb: 0.5, max_surge: 0, max_unavailable: 1 },
        move: { node: body.node || null, mode: body.node ? body.pin ? "pinned" : "preferred" : "unpinned", target: null }
      } };
    },
    "/api/move": { ok: true },
  });
  /* Linked clusters: this one, a branch office that answers, a DR site that is off,
     and a lab this one is still asking for its summary (#1083). */
  const demoSites = [
    { id: "a1f00d", handle: "main-site", name: "Main site", url: "http://192.0.2.242:8088", self: true, version: "2.8.200", reachable: true, compatible: true, error: "", checking: false, answered: true },
    { id: "b2c0de", handle: "branch", name: "Branch office", url: "http://192.0.2.250:8088", self: false, version: "2.8.200", reachable: true, compatible: true, error: "", checking: false, answered: true },
    { id: "c3beef", handle: "dr-site", name: "DR site", url: "http://192.0.2.251:8088", self: false, version: "", reachable: false, compatible: true,
      error: "no answer from http://192.0.2.251:8088", checking: false, answered: true },
    { id: "d4ab1e", handle: "lab", name: "Lab", url: "http://192.0.2.253:8088", self: false, version: "", reachable: false, compatible: true,
      checking: true, answered: false, error: "still checking" }];
  const siteTag = id => { const s = demoSites.find(x => x.id === id); return { id: s.id, name: s.name, handle: s.handle, self: s.self }; };
  const branchNodes = ["branch-node1", "branch-node2"];
  const branchWorkloads = [
    { ...workloads[0], name: "jellyfin", group: "", nodes: [branchNodes[0]], icon: "", images: ["jellyfin/jellyfin:10.9.11"], cpu: 0.41, mem_mb: 1210, ports: [{ port: 8096, ip: "192.0.2.250" }] },
    { ...workloads[0], name: "unifi", group: "", nodes: [branchNodes[1]], icon: "", images: ["jacobalberty/unifi:v8.4"], cpu: 0.06, mem_mb: 690, ports: [{ port: 8443, ip: "192.0.2.250" }] }];
  const mine = rows => rows.map(row => ({ ...row, site: siteTag("a1f00d") }));
  const branch = rows => rows.map(row => ({ ...row, site: siteTag("b2c0de") }));
  Object.assign(responses, {
    "/api/fleet": { self: "a1f00d", protocol: 1, linked: true, members: demoSites, via: "", via_id: "",
      address: "http://192.0.2.242:8088", suggested_address: "http://192.0.2.242:8088" },
    "/api/fleet/switch": { ok: true }, "/api/fleet/address": { ok: true, missed: [] },
    "/api/fleet/join": { ok: true, member: { name: "DR site" }, missed: [] },
    "/api/fleet/remove": { ok: true, told: true, missed: [] },
    "/api/objectstore/transfers": (url, init) => init?.method === "POST"
      ? { allowed: JSON.parse(init.body || "{}").allow, deployed: true, detail: JSON.parse(init.body || "{}").allow ? "moves out are on" : "moves out are off: backup storage is stopped, its volume kept" }
      : { allowed: true, deployed: true, ready: true, stopped: false, endpoint: "http://192.0.2.242:9000", reachable_off_cluster: true,
          size_gb: 100, backups_here: true },
    "/api/move/clusters/transfers": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      if (body.allow !== undefined) return { allowed: body.allow, deployed: true, detail: body.allow ? "moves out are on" : "moves out are off" };
      return body.name === "branch" ? { allowed: true, deployed: true, ready: true, stopped: false, endpoint: "http://192.0.2.250:9000",
          reachable_off_cluster: true, size_gb: 100, backups_here: true }
        : { allowed: false, deployed: false, ready: false, stopped: false };
    },
    "/api/fleet/legacy": [{ name: "staging", url: "http://192.0.2.252:8088", user: "admin", added: "2026-05-02 18:40", linked_as: null }],
    "/api/fleet/link-legacy": { ok: true, member: { name: "Staging" }, missed: [] }, "/api/fleet/leave": { ok: true, missed: [] },
    "/api/fleet/all/flow": () => ({clusters:[{...responses["/api/flow"],site:siteTag("a1f00d")},{...responses["/api/flow"],site:siteTag("b2c0de")}],missing:[{id:"c3beef",name:"DR site",error:"not answering",state:"not answering"},{id:"d4ab1e",name:"Lab",error:"has not answered yet",state:"waiting"}]}),
    "/api/fleet/all/workloads": () => [...mine(workloads), ...branch(branchWorkloads)],
    "/api/fleet/all/nodes": () => [...mine(nodes), ...branch(branchNodes.map((name, i) => ({ ...nodes[i], name })))],
    "/api/fleet/all/vms": () => [...mine(demoVms), ...branch([{ ...demoVms[0], name: "pfsense", node: branchNodes[0], ip: "192.0.2.1", ips: ["192.0.2.1"] }])],
    "/api/fleet/all/volumes": () => [...mine(volumes), ...branch(volumes.slice(0, 2).map((v, i) => ({ ...v, name: `pvc-branch-${i}`, pvc_name: ["jellyfin-config", "unifi-data"][i] })))],
  });
  Object.assign(D, { demoSites });
})(window.__homesteadDemo);
