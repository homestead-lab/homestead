/* The demo's answers for storage: /api/volumes*, /api/storage*, Longhorn (/api/lh/*,
   /api/longhorn/*), disks, shares, snapshot files, weekly trim, restore tests, files, Homestead's
   own data (/api/self/*, /api/homestead/*). Loaded after demo.js (see there). */
(function (D) {
  if (!D) return;
  const { live, scenario, DEMO_RELEASE, nodes, demoDisks, demoState, storage, volumes, deployOptions, responses } = D;
  const demoV2Region = (force=false) => (force || window.__demoDiskV2Region) ? {
    mountpoint:'/var/lib/longhorn',stable_device:'/dev/disk/by-id/dm-uuid-LVM-example-storage-volume',
    layout:{path:'/dev/nvme0n1',kind:'disk',size_bytes:2147483648000,children:[
      {path:'/dev/nvme0n1p1',kind:'part',start_bytes:1048576,size_bytes:1073741824,mountpoint:'/boot/efi',children:[]},
      {path:'/dev/nvme0n1p2',kind:'part',start_bytes:1074790400,size_bytes:2146408857600,children:[
        {path:'/dev/dm-0',kind:'lvm',size_bytes:214748364800,mountpoint:'/',children:[]},
        {path:'/dev/dm-1',kind:'lvm',size_bytes:1073741824000,mountpoint:'/var/lib/longhorn',children:[]}
      ]}
    ]}
  } : {};
  const DEMO_TRIM_FAILURE = "Longhorn could not trim it: engine is not running.";

  /* Copies of Homestead's data (#731). The demo's data is on longhorn-r2 with
     two copies; window.__demoDataCopies = true shows the one-copy cluster that
     can now keep two, for the checks and screenshots of that offer, and
     "unknown" a read that failed (#620). */
  const demoDataCopies = () => window.__demoDataCopies === "unknown"
    ? { state: "unknown", error: "Longhorn's nodes could not be read", claim: "homestead-data", storage_class: "longhorn", copies: 1 }
    : window.__demoDataCopies
    ? { state: "can-keep-two", claim: "homestead-data", storage_class: "longhorn", copies: 1, storage_hosts: 2, room_hosts: 2, size_gb: 2,
      r2: window.__demoTwoCopiesMade
        ? { exists: true, replicas: 2, migratable: false, longhorn: true, usable: true, why: "" }
        : { exists: false, replicas: 0, migratable: false, longhorn: false, usable: true, why: "" } }
    : { state: "ok", claim: "homestead-data", storage_class: "longhorn-r2", copies: 2, storage_hosts: 3, room_hosts: 3, size_gb: 2, r2: null };
  // The weekly trim's slot (#927): Saturday 04:00 UTC unless moved; Monday is 0.
  const DEMO_TRIM_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
  const demoTrimSlot = () => demoState.weeklyTrimSlot || { weekday: 5, hour: 4 };
  const demoTrimNext = () => {
    const { weekday, hour } = demoTrimSlot(), now = Date.now(), today = Math.floor(now / 86400000) * 86400000;
    for (let day = 0; day < 8; day++) {
      const at = today + day * 86400000 + hour * 3600000;
      if ((new Date(at).getUTCDay() + 6) % 7 === weekday && at > now) return at / 1000;
    }
    return 0;
  };
  const shares = [
    { name: "media", pvc: "share-media", path: "/shares/media", size_gb: 250,
      actual_size_gb: 250, pvc_status: "Bound", access_modes: ["ReadWriteMany"],
      nfs_clients: "192.0.2.0/24", nfs_read_only: true, user: "lab", public: true,
      read_only: false, has_password: false, recycle: true, recycle_days: 30, created: "2026-09-18 22:26" },
    { name: "secure", pvc: "share-secure", path: "/shares/secure", size_gb: 20,
      actual_size_gb: 20, pvc_status: "Bound", user: "lab", public: false, owned: true,
      read_only: true, has_password: true, recycle: true, recycle_days: 0, created: "2026-09-18 22:39" },
    { name: "photos", pvc: "frigate-config", path: "/shares/photos", sub_path: "clips",
      size_gb: 20, actual_size_gb: 20, pvc_status: "Bound", user: "lab", public: false,
      owned: false, read_only: true, has_password: true, recycle: false, recycle_days: 0, created: "2026-09-19 08:12" },
  ];
  const lhBackups = [{ name: "backup-demo-frigate-20260919", volume: "pvc-demo-frigate",
    state: "Completed", progress: 100, size_mb: 1842.6, volume_size_gb: 20,
    created: "2026-09-19T02:14:32Z", error: "", target: "default", restorable: true }];
  // The demo's deliberate schedule clash: weekly-trim starts with nightly-backup
  // at the next Saturday 02:00 UTC, on both of the default group's volumes.
  const demoSaturday = (() => {
    const now = Date.now(), today = Math.floor(now / 86400000) * 86400000;
    for (let day = 0; day < 8; day++) {
      const at = today + day * 86400000 + 2 * 3600000;
      if (new Date(at).getUTCDay() === 6 && at > now) return at / 1000;
    }
    return 0;
  })();
  const lhOverview = {
    total: 3, protected: 2, backed_up: 2, unprotected: ["homeassistant-config"], groups: ["critical", "default", "media"],
    group_rows: [{ name: "critical", volumes: ["pvc-demo-frigate"], jobs: ["hourly-snapshot"] },
      { name: "default", volumes: ["pvc-demo-frigate", "pvc-demo-scratch"], jobs: ["nightly-backup", "weekly-trim"] },
      { name: "media", volumes: ["pvc-demo-hass"], jobs: ["media-weekly-trim"] }],
    target: { configured: true, available: true, name: "default",
      url: "s3://homestead-backups@us-east-1/", reason: "", interval: "5m",
      secret: "homestead-backup-credentials" },
    tasks: { snapshot: "Snapshot — point-in-time, stored on the volume",
      backup: "Backup — snapshot then upload to the backup target",
      "snapshot-cleanup": "Cleanup — purge system snapshots",
      "filesystem-trim": "Trim — reclaim space the guest has freed" },
    jobs: [{ name: "nightly-backup", task: "backup", cron: "0 2 * * *", retain: 7,
      concurrency: 1, groups: ["default"], covers: 2,
      volumes: ["pvc-demo-frigate", "pvc-demo-scratch"], desc: "Nightly external backup",
      last_run: "2026-05-11T02:00:00Z", last_success: "2026-05-11T02:04:12Z", running: 0, last_failed: false },
      { name: "hourly-snapshot", task: "snapshot", cron: "0 * * * *", retain: 24,
      concurrency: 2, groups: ["critical"], covers: 1, volumes: ["pvc-demo-frigate"],
      desc: "Snapshot — point-in-time, stored on the volume", last_run: "", last_success: "", running: 0, last_failed: false },
      { name: "media-weekly-trim", task: "filesystem-trim", cron: "0 4 * * 6", retain: 0,
      concurrency: 1, groups: ["media"], covers: 1, volumes: ["pvc-demo-hass"],
      desc: "Trim — reclaim space the guest has freed", last_run: "", last_success: "", running: 0, last_failed: false },
      { name: "weekly-trim", task: "filesystem-trim", cron: "0 2 * * 6", retain: 0,
      concurrency: 1, groups: ["default"], covers: 2, volumes: ["pvc-demo-frigate", "pvc-demo-scratch"],
      desc: "Trim — reclaim space the guest has freed", last_run: "", last_success: "", running: 0, last_failed: false }],
    clashes: [{ severity: "clash", jobs: [{ name: "nightly-backup", task: "backup" }, { name: "weekly-trim", task: "filesystem-trim" }],
      volumes: ["pvc-demo-frigate", "pvc-demo-scratch"], times: [[demoSaturday, demoSaturday]], count: 1, gap_min: 0 }],
    volumes: [
      { name: "pvc-demo-frigate", pvc: "frigate-config", namespace: "lab", size_gb: 20,
        robustness: "healthy", state: "attached", labels: {}, jobs: [], groups: ["critical", "default"],
        last_backup: lhBackups[0].name, last_backup_at: lhBackups[0].created,
        protected_by: ["hourly-snapshot", "nightly-backup"], snapshotted: true, backed_up: true },
      { name: "pvc-demo-scratch", pvc: "scratch-test", namespace: "lab", size_gb: 5,
        robustness: "healthy", state: "detached", labels: {}, jobs: [], groups: ["default"],
        last_backup: "", last_backup_at: "", protected_by: ["nightly-backup"], snapshotted: false, backed_up: true },
      { name: "pvc-demo-hass", pvc: "homeassistant-config", namespace: "lab", size_gb: 2,
        robustness: "healthy", state: "attached", labels: {}, jobs: [], groups: ["media"],
        last_backup: "", last_backup_at: "", protected_by: [], snapshotted: false, backed_up: false },
    ],
  };
  const lhBackupVolumes = [
    { name: "pvc-demo-frigate", id: "pvc-demo-frigate", pvc: "frigate-config", exists: true,
      last_backup: lhBackups[0].name, last_backup_at: lhBackups[0].created, size_mb: 1842.6, count: 1, target: "default" },
    { name: "pvc-demo-paperless", id: "pvc-demo-paperless", pvc: "paperless-data", exists: false,
      last_backup: "backup-demo-paperless-20260901", last_backup_at: "2026-09-01T02:31:07Z", size_mb: 3420.2, count: 6, target: "default" },
  ];

  const restorePlan = url => {
    const ns = url.searchParams.get("ns") || "";
    const name = url.searchParams.get("name") || "";
    const conflict = name === "frigate-config" ? { kind: "PersistentVolumeClaim", name,
      message: `PVC ${ns}/${name} already exists. Choose a new name.` } : null;
    return { backup: lhBackups[0].name, source_volume: "pvc-demo-frigate",
      created: lhBackups[0].created, backup_size_mb: lhBackups[0].size_mb,
      volume_size_bytes: 21474836480, minimum_size_gb: 20,
      suggested_name: "pvc-demo-frigate-restore", namespace: ns, pvc_name: name,
      conflict, ready: !conflict, target: "default", storage_class: "longhorn-r2",
      storage_classes: ["longhorn-r2", "longhorn-fast"], refused_classes: {} };
  };
  const volumeDeletePlan = url => {
    const name = url.searchParams.get("name") || "scratch-test", released = url.searchParams.get("pv");
    // A Released volume whose claim name an app uses again (#932): its review
    // sets it beside the volume the claim uses now.
    if (released) return {
      orphan: true, released: true, namespace: "lab", name, confirm: released, uid: `demo-${released}`, resource_version: "42",
      phase: "Claim name in use again", requested_storage: "10Gi", consumers: [], warnings: [], inventory_complete: true,
      current: { claim_uid: "demo-claim-now", phase: "Bound", pv: `pvc-demo-${name}`, pv_uid: "demo-pv-now", longhorn: `pvc-demo-${name}`,
        consumers: [{ kind: "Deployment", name: "frigate", namespace: "lab", active: true, mounts: [] }] },
      pv: { name: released, uid: "demo-pv-released", phase: "Released", claim_uid: "demo-claim-before", longhorn: released, reclaim_policy: "Retain" },
      longhorn: { name: released, state: "detached", attached_node: "", replicas: 2, actual_gb: 6.4 },
      snapshots: { count: 0 }, backups: { count: 1 }, blocked: false, blocking_reasons: [],
      actions: { detach: { complete: true }, delete_claim: { enabled: false }, delete_data: { enabled: true } },
    };
    const attached = name === "frigate-config";
    return {
      namespace: "lab", name, uid: `demo-${name}`, resource_version: "42", phase: "Bound",
      storage_class: "longhorn-r2", access_modes: ["ReadWriteOnce"],
      requested_storage: attached ? "20Gi" : "5Gi",
      pv: { name: `pvc-demo-${name}`, reclaim_policy: "Delete", driver: "driver.longhorn.io" },
      longhorn: { name: `pvc-demo-${name}`, state: attached ? "attached" : "detached",
        robustness: attached ? "healthy" : "unknown", attached_node: attached ? "harvester-node2" : "",
        replicas: 2, actual_bytes: attached ? 4080218931 : 214748364, actual_gb: attached ? 3.8 : 0.2 },
      consumers: attached ? [
        { kind: "Pod", name: "frigate-7d8f6d4c9-demo", namespace: "lab", active: true,
          detail: "Running on harvester-node2", mounts: [{ container: "frigate", container_kind: "app", path: "/config", read_only: false }] },
        { kind: "Deployment", name: "frigate", namespace: "lab", active: true,
          detail: "1 desired replica", mounts: [{ container: "frigate", container_kind: "app", path: "/config", read_only: false }] },
      ] : [{ kind: "Job", name: "homestead-import-frigate", namespace: "lab", active: false,
        detail: "not running", mounts: [{ container: "copy", container_kind: "app", path: "/appdata" }] }],
      active_consumers: attached ? 2 : 0,
      snapshots: { count: attached ? 3 : 1, names: ["daily"] },
      backups: { count: 1, names: ["nightly"] },
      data_present: true, inventory_complete: true, warnings: [],
      blocked: attached,
      blocking_reasons: attached ? [
        "Remove this volume from the settings of the apps, scheduled jobs or VMs listed below. Stopping them alone will not remove the link.",
        "Longhorn still reports the volume attached to harvester-node2",
      ] : [],
      stale_consumers: attached ? [] : [{ kind: "Job", name: "homestead-import-frigate", namespace: "lab",
        active: false, detail: "not running", mounts: [{ container: "copy", path: "/appdata" }] }],
      removable_jobs: attached ? [] : ["homestead-import-frigate"],
      actions: {
        detach: { complete: !attached, description: "Stop/unmount consumers while keeping the claim and all data." },
        delete_claim: { enabled: !attached, description: "Delete the PVC and retain backing data." },
        delete_data: { enabled: !attached, description: "Delete the PVC and backing data." },
      },
    };
  };
  Object.assign(responses, {
    "/api/storage": storage, "/api/volumes": volumes,
    // A host's own OS, as the leader reads it on k3s and RKE2 (host-os.js).
    // Homestead's own services, on node addresses until put on a virtual IP (views-network.js).
    "/api/self/address": { on_vip: false, url: "", shared_vip: "192.0.2.242", components: [
      { id: "web", label: "Homestead's web page", namespace: "lab", workload: "homestead", present: true, vip: "", vip_service: "",
        node_addresses: ["192.0.2.207", "192.0.2.208"], ports: [{ name: "http", port: 8088, target_port: 8080, protocol: "TCP" }] },
      { id: "objectstore", label: "Backup storage (S3)", namespace: "lab", workload: "homestead-objectstore", present: true, vip: "192.0.2.242", vip_service: "homestead-objectstore",
        node_addresses: [], ports: [{ name: "s3", port: 9000, target_port: "s3", protocol: "TCP" }, { name: "console", port: 9001, target_port: "console", protocol: "TCP" }] },
      { id: "smb", label: "Network shares (SMB)", namespace: "lab", workload: "homestead-smb", present: true, vip: "", vip_service: "",
        node_addresses: ["192.0.2.207"], ports: [{ name: "smb", port: 445, target_port: 445, protocol: "TCP" }] }] },
    "/api/self/address/plan": { vip: "192.0.2.242", steps: [
      { id: "web", label: "Homestead's web page", action: "add", detail: "8088 on 192.0.2.242, as homestead-vip" },
      { id: "objectstore", label: "Backup storage (S3)", action: "kept", detail: "already on 192.0.2.242" },
      { id: "smb", label: "Network shares (SMB)", action: "add", detail: "445 on 192.0.2.242, as homestead-smb-vip" }] },
    "/api/volumes/edit-options": url => {
      const volume = volumes.find(v => v.namespace === (url.searchParams.get("ns") || "lab") && v.pvc_name === url.searchParams.get("name"));
      return { can_expand: true, requested_gb: Math.ceil(volume?.size_gb || 5), storage_class: volume?.storage_class || "longhorn", reason: "" };
    },
    "/api/volumes/delete-plan": volumeDeletePlan,
    "/api/snapshot-files/plan": url => ({volume:url.searchParams.get('volume'), snapshot:url.searchParams.get('snapshot'), namespace:'lab', claim:'frigate-config', storage_class:'longhorn', size:'10737418240', method:window.__demoSnapshotV2 ? 'linked-clone' : 'full-copy', engine:window.__demoSnapshotV2 ? 'v2' : 'v1', review_token:'demo'}),
    "/api/snapshot-files/start": (url, opts) => {
      const body = JSON.parse(opts.body || '{}');
      return window.__demoSnapshotFiles = {namespace:'lab', session:'homestead-snapshot-files-' + body.request_id, state:'preparing', stage:'clone', percent:42,
        expires:Math.floor(Date.now() / 1000) + 1800, source:{claim:'frigate-config', snapshot:body.snapshot, created:'2026-10-18T03:00:00Z',
        method:window.__demoSnapshotV2 ? 'linked-clone' : 'full-copy'}, message:'Preparing the chosen snapshot. The live volume stays online.'};
    },
    "/api/snapshot-files/status": () => ({...window.__demoSnapshotFiles, state:window.__demoSnapshotWaiting ? 'preparing' : 'ready'}),
    "/api/snapshot-files/list": url => ({path:url.searchParams.get('path') || '', read_only:true, entries:[
      {name:'config',kind:'dir',size:0,mode:'755',uid:1000,gid:1000,modified:1791500000,editable:false},
      {name:'frigate.db',kind:'file',size:5242880,mode:'644',uid:1000,gid:1000,modified:1791500000,editable:false},
      {name:'config.yml',kind:'file',size:4100,mode:'644',uid:1000,gid:1000,modified:1791500000,editable:false}]}),
    "/api/snapshot-files/close": {state:'closing'},
    // A restore's review: the live volume (the file manager's demo) has
    // config.yml and frigate.db, so those are replaced and the rest added.
    "/api/snapshot-files/restore/plan": (url, opts) => {
      const body = JSON.parse(opts?.body || '{}'), live = {'config.yml':4210, 'frigate.db':5242880};
      const names = (body.paths || []).map(p => p.split('/').pop());
      return {ready:true, blockers:[], adds:names.filter(n => !(n in live)),
        replaces:names.filter(n => n in live).map(n => ({path:n, live:{size:live[n], modified:1791600000}, snapshot:{size:n === 'config.yml' ? 4100 : live[n], modified:1791500000}})),
        skipped:[], in_use:['frigate'], warning:'frigate is running and using this volume; it sees these files change while it runs. For a database, stop it first.',
        session_ends_at:window.__demoSnapshotFiles?.expires || Math.floor(Date.now() / 1000) + 1800, snapshot:'daily-snapshot', review_token:'0123456789abcdef0123'};
    },
    "/api/snapshot-files/restore": (url, opts) => {
      const count = (JSON.parse(opts?.body || '{}').paths || []).length;
      return {ok:true, job:{id:'demo-restore', status:'done', bytes:4100, from:'snapshot daily-snapshot', to:'frigate-config',
        title:`Restore ${count} file${count === 1 ? '' : 's'} from snapshot daily-snapshot`}};
    },
    "/api/files/read": url => ({ path: url.searchParams.get("path") || "notes.txt", size: 96,
      content: "detectors:\n  coral:\n    type: edgetpu\n\nmqtt:\n  host: mqtt\n" }),
    "/api/files/write": { ok: true, path: "config/config.yml", bytes: 96,
      message: "Saved config/config.yml (96 bytes). The previous contents are kept as config.yml.homestead-bak" },
    "/api/files/close": { ok: true, stopped: true },
    // The file manager (filemanager.js): a volume's folders with owners and
    // permissions; every change answers as done, nothing is kept.
    "/api/files/entries": url => {
      const path = url.searchParams.get("path") || "", pvc = url.searchParams.get("pvc") || "frigate-config";
      const at = 1791600000, entry = (name, kind, size, mode, user = "app", extra = {}) =>
        ({ name, kind, size, mode, uid: user === "root" ? 0 : 1000, gid: user === "root" ? 0 : 1000, user, group: user, modified: at - size % 86400, editable: kind === "file" && size <= 1048576, ...extra });
      const rows = path === "config"
        ? [entry("config.yml", "file", 4210, "644"), entry("secrets.yaml", "file", 180, "600"), entry("model_cache", "dir", 4096, "755")]
        : path ? [entry("readme.txt", "file", 96, "644")]
        : [entry("config", "dir", 4096, "755"), entry("clips", "dir", 4096, "775"), entry("recordings", "dir", 4096, "775", "root"),
          entry("frigate.db", "file", 5242880, "644"), entry("notes.txt", "file", 96, "644"), entry("latest.mp4", "link", 24, "777", "root")];
      return { path, entries: rows, truncated: false, volume: pvc, namespace: url.searchParams.get("namespace") || "lab" };
    },
    "/api/files/keepalive": { ok: true, running: true, idle_seconds: 60 },
    "/api/files/folder": { ok: true }, "/api/files/rename": { ok: true }, "/api/files/delete": { ok: true },
    "/api/files/mode": { ok: true }, "/api/files/owner": { ok: true },
    "/api/files/upload": (url, init) => { const b = JSON.parse(init?.body || "{}"); return { ok: true, token: "0123456789abcdef", received: (b.offset || 0) + Math.floor((b.data || "").length * 3 / 4), done: !!b.final }; },
    "/api/files/transfer": { ok: true, done: true },
    "/api/volumes/ownership": { uid: 1000, gid: 1000, known: true, workload: "frigate",
      image: "ghcr.io/blakeblackshear/frigate:stable", source: "PUID/PGID on frigate" },
    "/api/volumes/chown": { ok: true, job: "homestead-chown-frigate-config", uid: 1883, gid: 1883,
      message: "Setting ownership of frigate-config to 1883:1883" },
    // Homestead's weekly trim among the schedules, on its slot (#927).
    "/api/lh/overview": () => ({ ...lhOverview, homestead_jobs: demoState.weeklyTrimOn === false ? [] : [{
      name: "Homestead weekly trim", task: "filesystem-trim", homestead: true,
      cron: `0 ${demoTrimSlot().hour} * * ${(demoTrimSlot().weekday + 1) % 7}`, volumes: ["pvc-demo-frigate", "pvc-demo-hass"] }] }),
    "/api/lh/job/run": (url, init) => ({ ok: true, job: `${JSON.parse(init?.body || "{}").name}-now-000001`, namespace: "longhorn-system" }),
    "/api/lh/snapshot-progress": {known: true, active: false, percent: null, replicas: [], errors: []},
    "/api/lh/snapshots": [{ name: "homestead-1758765600-a1b2c3", volume: "pvc-demo", created: new Date(Date.now() - 86400000).toISOString(),
        size_mb: 212.4, ready: true, user_created: false, source: "system", children: ["volume-head"] },
      { name: "homestead-1758679200-d4e5f6", volume: "pvc-demo", created: new Date(Date.now() - 2 * 86400000).toISOString(),
        size_mb: 48.1, ready: true, user_created: true, source: "user" }],
    "/api/lh/snapshot/revert/plan": { volume: "pvc-demo", snapshot: "homestead-1758765600-a1b2c3", namespace: "lab", claim: "paperless-data",
      created: new Date(Date.now() - 86400000).toISOString(), ready: true, blockers: [],
      consumers: [{ kind: "Deployment", name: "paperless", replicas: 1, running: true }], review_token: "demo" },
    "/api/lh/snapshot/revert": { ok: true, detail: "Rolling back: what uses it stops first, then starts again" },
    "/api/lh/backups": lhBackups, "/api/lh/backupvolumes": lhBackupVolumes,
    "/api/lh/group": (url, init) => ({ ok: true, name: JSON.parse(init?.body || "{}").name, added: [], removed: [],
      left_default: [], back_to_default: [], kept_in_default: [] }),
    "/api/lh/group/delete": { ok: true, back_to_default: ["homeassistant-config"], idle_jobs: ["media-weekly-trim"] },
    "/api/lh/backup/delete": { ok: true },
    // The review before one backup is deleted (the demo volume has one restorable backup).
    "/api/lh/backup/delete-plan": url => {
      const name = url.searchParams.get("name") || "", found = lhBackups.find(b => b.name === name) || lhBackups[0];
      const left = lhBackups.filter(b => b.restorable && b.volume === found.volume && b.name !== found.name).length;
      return { name, uid: `demo-${name}`, volume: found.volume, volume_exists: true, state: found.state, created: found.created,
        restorable: !!found.restorable, restorable_left: left, last_restorable: !!found.restorable && !left, blockers: [] };
    },
    // Take snapshot and Back up now, from the Snapshots dialog or a volume's sidebar.
    "/api/lh/snapshot": { ok: true }, "/api/lh/backup": { ok: true },
    "/api/lh/restore/plan": restorePlan,
    "/api/lh/restore": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      return { ok: true, backup: body.backup || lhBackups[0].name,
        namespace: body.namespace || "lab", name: body.name || "pvc-demo-frigate-restore",
        size_gb: body.size_gb || 20,
        message: `Restore of ${body.backup || lhBackups[0].name} into ${body.namespace || "lab"}/${body.name || "pvc-demo-frigate-restore"} started` };
    },
    "/api/storageclasses": ["harvester-longhorn", "longhorn", "longhorn-r2"],
    "/api/storage/classes": [
      { name: "harvester-longhorn", provisioner: "driver.longhorn.io", engine: "v1", replicas: "3", migratable: true,
        expandable: true, reclaim: "Delete", default: true, internal: false, in_use: 2 },
      { name: "longhorn", provisioner: "driver.longhorn.io", engine: "v1", replicas: "3", migratable: false,
        encrypted: true, expandable: true, reclaim: "Delete", default: false, internal: false, in_use: 0 },
      { name: "longhorn-r2", provisioner: "driver.longhorn.io", engine: "v1", replicas: "2", migratable: true,
        expandable: true, reclaim: "Retain", default: false, internal: false, in_use: 7,
        homestead_default: true, homestead_reason: "install" },
      { name: "longhorn-ssd", provisioner: "driver.longhorn.io", engine: "v1", replicas: "2", migratable: false,
        expandable: true, reclaim: "Delete", default: false, internal: false, in_use: 1, disk_tags: ["ssd"], node_tags: [] },
      { name: "longhorn-static", provisioner: "driver.longhorn.io", engine: "v1", replicas: "", migratable: false,
        expandable: false, reclaim: "Delete", default: false, internal: true, in_use: 0 },
      { name: "longhorn-v2", provisioner: "driver.longhorn.io", engine: "v2", replicas: "2", migratable: false,
        expandable: true, reclaim: "Delete", default: false, internal: false, in_use: 1 },
    ],
    "/api/storage/v2": { enabled: true, harvester_setting: true, ready_nodes: 2, total_nodes: 3, nodes: [
      { name: "harvester-node1", block_disks: 1, hugepages_mb: 2048, ready: true, missing: [], missing_modules: [],
        checks: { cpu: true, modules: true, hugepages: true, disk: true } },
      { name: "harvester-node2", block_disks: 1, hugepages_mb: 2048, ready: true, missing: [], missing_modules: [],
        checks: { cpu: true, modules: true, hugepages: true, disk: true } },
      { name: "harvester-node3", block_disks: 0, hugepages_mb: 2048, ready: false, missing: ["a V2 (block) disk"], missing_modules: [],
        checks: { cpu: true, modules: true, hugepages: true, disk: false } }],
      distribution: "harvester", longhorn_version: "v1.8.1", longhorn_ok: true },
    "/api/shares": shares,
    "/api/shares/users": [{ user: "lab", has_password: true, shares: ["secure"] },
      { user: "backup", has_password: true, shares: [] }],
    "/api/shares/users/delete": { ok: true, message: "Unused SMB user removed" },
    "/api/shares/server": { installed: true, enabled: true, desired: 1, ready: 1,
      name: "homestead-smb", address: "192.0.2.245", shares: 3,
      served_shares: ["media", "photos", "secure"], in_sync: true, image: "dperson/samba:latest" },
    "/api/shares/nfs/server": { installed: true, enabled: true, desired: 1, ready: 1,
      name: "homestead-nfs", address: "192.0.2.246", exports: ["media"], image: "pedroetb/nfs-server:v2.4.0",
      recovery: { level: "limited", detail: "What reconnect recovery needs was checked. Lock recovery is not supported.",
        eligible_hosts: ["harvester-node1", "harvester-node2", "harvester-node3"], blockers: [],
        warnings: ["Longhorn RWX re-exports do not support NFS lock recovery. Use this gateway for ordinary files."], lock_recovery: false } },
    "/api/shares/options": { namespace: "lab", samba_installed: true, node: "harvester-node2",
      pvcs: volumes.map(v => ({ name: v.pvc_name, size: `${v.size_gb}Gi`, status: "Bound",
        access_modes: v.access_modes, storage_class: v.storage_class,
        robustness: v.robustness, node: v.node, migratable: v.storage_class === "longhorn-r2",
        workloads: v.attached || [] })),
      storage_classes: ["harvester-longhorn", "longhorn", "longhorn-r2"],
      shared_storage_classes: ["longhorn"], storage_class_facts: deployOptions.storage_class_facts },
    "/api/shares/locks": (url, init) => {
      const body = JSON.parse(init?.body || "{}"), now = Math.floor(Date.now()/1000);
      const report = window.__demoSMBLocks ||= {automatic:false, locks:[], checked:now};
      if (body.action === "automatic") report.automatic = body.enabled;
      if (body.action === "restore") {
        const row = report.locks.find(item => item.id === body.id);
        if (row) { report.last = {...row, at:now, verified:true}; report.locks = report.locks.filter(item => item !== row); }
      }
      if (body.action) report.checked = now;
      return report;
    },
    "/api/shares/recycle": { name: "media", recycle: true, recycle_days: 30, bytes: 4831838208, gb: 4.5, files: 12,
      folder: "/shares/media/.deleted" },
    "/api/shares/recycle/empty": { ok: true, detail: "emptied the recycle bin of media: 4.5 GiB in 12 files" },
    "/api/shares/edit": { ok: true, shares, deployment_updated: true,
      message: "Share secure updated. Samba is restarting." },
    "/api/volumes/reclass/plan": (_url, init) => {
      const b = JSON.parse(init?.body || "{}"), recovery = b.recovery === true;
      const allowed = !recovery || b.target === "longhorn-ssd";
      return { ok: allowed, blockers: allowed ? [] : ["Choose longhorn-ssd for the independent destination disks."],
      capacity_token:"demo-reclass-review", namespace: b.namespace || "lab", claim: b.claim || "frigate-config",
      warnings: ["If a step cannot be verified, the move pauses for review. Data is kept; there is no automatic retry or rollback."], from_class: "longhorn-r2", to_class: b.target || "longhorn-r3", volume_mode: "Filesystem", access_modes: [recovery ? "ReadWriteMany" : "ReadWriteOnce"],
      recovery, eligible_disks: recovery && allowed ? [{host:"harvester-node2",disk:"ssd"},{host:"harvester-node3",disk:"ssd"}] : [],
      consumers: [{ kind: "Deployment", name: "frigate", replicas: 1, running: true }, { kind: "Deployment", name: "homestead-smb", replicas: 1, running: true }],
      space: { size_gb: 20, used_gb: 6.4, replicas: recovery ? 2 : 3, allocated_gb: recovery ? 40 : 60, written_gb: recovery ? 12.8 : 19.2, longhorn: true, room_gb: 36.8 },
      minutes: 3, downtime: true };
    },
    "/api/volumes/reclass/start": (_url, init) => {
      const b = JSON.parse(init?.body || "{}");
      if (!b.recovery) return {ok:true, operation:{id:"op4"}};
      if (b.target !== "longhorn-ssd" || !b.confirm_capacity || b.capacity_token !== "demo-reclass-review") throw new Error("Review the recovery destination first");
      const op = {id:"demo-file-recovery", kind:"reclass", title:"Recover " + b.claim, resource:{kind:"PersistentVolumeClaim", namespace:b.namespace, name:b.claim},
        status:"running", progress:40, storage_recovery:true, message:"Online copy ready. Review the write pause for final sync and cutover.",
        steps:[{id:"seed",label:"Copy readable files online",state:"done"},{id:"review",label:"Review the write pause",state:"active"}]};
      const history = window.__demoOps ??= responses["/api/operations"]();
      const existing = history.find(o => o.id === op.id);
      if (existing) Object.assign(existing, op); else history.unshift(op);
      return {ok:true, operation:op};
    },
    "/api/self/health": () => {
      const now = Date.now() / 1000;
      return { version: DEMO_RELEASE, leader: true, identity: "homestead-6d9f-abcde",
        api: { ok: true, ms: 38 },
        replicas: { desired: 1, pods: [{ name: "homestead-6d9f-abcde", node: "harvester-node1", ready: true, leader: true, this: true }] },
        loops: [{ name: "sampler", label: "Live charts", state: "ok", last_ok: now - 12, error: "", every: 30 },
          { name: "alerts", label: "Alerts and notifications", state: "ok", last_ok: now - 8, error: "", every: 20 },
          { name: "history", label: "Long-term stats", state: "ok", last_ok: now - 140, error: "", every: 300 },
          { name: "hardware", label: "Hardware detection", state: "ok", last_ok: now - 12, error: "", every: 20 },
          { name: "expiry", label: "Certificate expiry check", state: "ok", last_ok: now - 1260, error: "", every: 3600 },
          { name: "moves", label: "Cluster moves", state: "failing", last_ok: now - 900, error: "could not reach branch: timed out", every: 10 }],
        probe: { installed: true, desired: 3, ready: 3, reporting: 3, smart: 2, state: "current", detail: "homestead-nodeprobe is running this release's scripts" },
        samba: { installed: true, enabled: true, desired: 1, ready: 1, name: "homestead-smb",
          address: "192.0.2.245", shares: 3, served_shares: ["media", "photos", "secure"],
          in_sync: true, image: "dperson/samba:latest" },
        permissions: { state: "current", detail: "Homestead's permissions match this release" },
        backups: { deployed: true, ready: true, endpoint: "http://192.0.2.244:9000" },
        addresses: { lb_ip: "192.0.2.242", problem: "", clashes: [], platform: ["192.0.2.210"] },
        mqtt: { state: "publishing", detail: "publishing to 192.0.2.177:1883 every 60s", error: "", last_publish: now - 20 },
        data_copies: demoDataCopies() };
    },
    "/api/self/samba": { ok: true, detail: "Samba is stopping. The shares, their volumes and passwords are kept." },
    "/api/self/nfs": { ok: true, detail: "NFS stopped. Exports, shares and every volume were kept." },
    "/api/self/probes": { state: "current", detail: "They match this release's manifest.", differences: [] },
    "/api/shares/nfs": { ok: true, detail: "NFS export saved" },
    "/api/volumes/other": [{ namespace: "lab", name: "scratch-cache", volume: "pvc-demo-local", storage_class: "local-path",
      phase: "Bound", access_modes: ["ReadWriteOnce"], size: "5Gi", reason: "" }],
    "/api/volumes/old-copies": [{ pv: "pvc-7f3a9c1e-2b44-4d1b-9a55-0c1f2e3d4a5b", was: "lab/mosquitto-appdata",
      storage_class: "longhorn-r2", size: "10Gi", since: "2026-09-24T12:00:00Z" }],
    "/api/volumes/old-copies/remove": { ok: true, detail: "removing the old copy" },
    "/api/longhorn/v2/upgrade": url => {
      const state=window.__demoV2UpgradeState || 'ready', running=['running','failed'].includes(state), blocked=state==='blocked';
      // The upgrade check's demo (window.__demoUpgradeCheck) goes from v1.12.0 to v1.12.1.
      return {installed:running?'v1.13.0':window.__demoUpgradeCheck?'v1.12.0':'v1.12.2',target:url?.searchParams?.get('to') || 'v1.13.0',v2_volumes:4,harvester:false,live_ready:!blocked,
        offline_ready:false,live_blockers:blocked?['disk-data: needs healthy RW replicas on at least two eligible hosts.','Upgrade Kubernetes to 1.34 or newer on every host first.']:[],
        offline_blockers:[...(blocked?['Upgrade Kubernetes to 1.34 or newer on every host first.']:[]),'Stop workloads, detach V2 volumes and wait for replicas to stop.'],
        upgrade:{enabled:running,timeout:60,current_node:state==='running'?'node-2':'',active:state==='running',pending:running,nodes:running?[
          {node:'node-1',state:'completed',stage:'completed',error:'',retries:0},
          {node:'node-2',state:state==='failed'?'failed':'in-progress',stage:state==='failed'?'failed':'waiting-for-healthy-volumes',error:state==='failed'?'Not enough space to rebuild a replica':'',retries:state==='failed'?5:0},
          {node:'node-3',state:'pending',stage:'pending',error:'',retries:0}]:[]}};
    },
    "/api/longhorn/v2/upgrade/review": () => ({capacity_token:'demo-v2-upgrade-review'}),
    "/api/longhorn/v2/upgrade/settings": () => ({ok:true,detail:'V2 upgrade settings updated in this demo'}),
    // The numbers from a real two-disk-heavy cluster: node1 is nearly full.
    "/api/longhorn/capacity": { node_down: "delete-both-statefulset-and-deployment-pod", rwx_fast_failover: true, replenish_wait: 3600, replenish_choices: [600, 3600, 21600, 86400], rebuild_limit: 2, over_provisioning: 100, minimal_available: 25, recovery_minimum: 0, warn_pct: 80, crit_pct: 95,
      largest: { 1: 236.3, 2: 36.8, 3: 17.8 },
      nodes: [
        { name: "harvester-node1", size_gb: 116.8, allocated_gb: 99, limit_gb: 116.8, used_gb: 26.3, pct: 84.8, room_gb: 17.8, physical_room_gb: 61.3, level: "warn", blocked: "",
          disks: [{ id: "d1", size_gb: 116.8, allocated_gb: 99, limit_gb: 116.8, used_gb: 26.3, room_gb: 17.8, pct: 84.8, blocked: "" }] },
        { name: "harvester-node2", size_gb: 396.5, allocated_gb: 160.2, limit_gb: 396.5, used_gb: 14.8, pct: 40.4, room_gb: 236.3, physical_room_gb: 282.6, level: "ok", blocked: "",
          disks: [{ id: "d1", size_gb: 396.5, allocated_gb: 160.2, limit_gb: 396.5, used_gb: 14.8, room_gb: 236.3, pct: 40.4, blocked: "" }] },
        { name: "harvester-node3", size_gb: 116.8, allocated_gb: 80, limit_gb: 116.8, used_gb: 21.1, pct: 68.5, room_gb: 36.8, physical_room_gb: 66.5, level: "ok", blocked: "",
          disks: [{ id: "d1", size_gb: 116.8, allocated_gb: 80, limit_gb: 116.8, used_gb: 21.1, room_gb: 36.8, pct: 68.5, blocked: "" }] }],
      orphan_auto_removal: { setting: "orphan-resource-auto-deletion", said: "Longhorn does not remove records of leftover processes or leftover volume data by itself." },
      v2: { enabled: false, harvester_setting: false, ready_nodes: 0, total_nodes: 3,
        nodes: ["harvester-node1", "harvester-node2", "harvester-node3"].map(name => ({ name, ready: false, block_disks: 0, hugepages_mb: 0,
          missing: ["a V2 (block) disk", "2 GiB of hugepages (has 0 MiB)"] })) } },
    "/api/disks/allocation/review": (url,init) => {
      const body=JSON.parse(init?.body||'{}'),gib=1073741824,free=window.__demoAllocationNoFree?0:64;
      const areas=[['os','Host OS','/',64,28],['longhorn','Longhorn','/var/lib/longhorn',128,72]].map(([role,name,mountpoint,size,used],i)=>({role,name,mountpoint,size_bytes:size*gib,fs_bytes:size*gib,used_bytes:used*gib,reserved_bytes:2*gib,minimum_bytes:size*gib,filesystem:'ext4',device:`/dev/dm-${i}`,stable_device:`/dev/disk/by-id/dm-uuid-LVM-example-volume-group-${role}-logical-volume`,fs_uuid:`example-filesystem-${role}`}));
      const role=body.role||'os',target=(body.size_gib||80)*gib,selected=areas.find(a=>a.role===role);
      return {node:body.node||'node-1',vg:'system-vg',total_bytes:(192+free)*gib,extent_bytes:4194304,free_bytes:free*gib,areas,role,
        size_gib:body.size_gib??null,target_bytes:target,remaining_bytes:free*gib-target+selected.size_bytes,request_id:'c'.repeat(24),capacity_token:'demo-allocation'};
    },
    "/api/disks/allocation/start":()=>{window.__demoAllocationState='growing';return responses['/api/disks/allocation/status']();},
    "/api/disks/allocation/status":()=>{
      const state=window.__demoAllocationState||'growing',done=state==='complete',failed=state==='failed';
      return {id:'demo-allocation',kind:'disk-allocation',node:'node-1',phase:state,status:done?'succeeded':failed?'failed':'running',role:'os',mountpoint:'/',device:'/dev/dm-0',target_bytes:80*1073741824,progress:done?100:50,
        message:done?'Logical volume and filesystem reached the approved size.':failed?'Filesystem growth stopped after the logical volume grew.':'Growing the logical volume and mounted filesystem; existing files are retained.',cancellable:false,dismissible:done};
    },
    "/api/disks/allocation/recheck":()=>{
      const plan=responses['/api/disks/allocation/review'](null,{body:'{}'}),area={...plan.areas[0],size_bytes:80*1073741824};
      return {...plan,area,operation_id:'demo-allocation',action:'finish-filesystem',request_id:'d'.repeat(24),capacity_token:'demo-finish'};
    },
    "/api/disks/allocation/finish":()=>{window.__demoAllocationState='complete';return responses['/api/disks/allocation/status']();},
    "/api/disks/runtime/review": () => ({...demoV2Region(true),node:'host-1',disk:'disk-data',device:'/dev/dm-1',stable_device:'/dev/disk/by-id/dm-uuid-LVM-example-group-longhorn-volume',size_bytes:1000*1073741824,runtime_bytes:134217728,available_bytes:64*1073741824,destination:'/var/lib/homestead/longhorn-runtime/example-maintenance/active',retained:'/mnt/homestead-retired-example-maintenance',request_id:'a'.repeat(24),capacity_token:'demo-runtime'}),
    "/api/disks/runtime/start": () => {window.__demoRuntimePhase='staged';return responses['/api/disks/runtime/status']();},
    "/api/disks/runtime/status": () => ({...responses['/api/disks/runtime/review'](),id:'demo-runtime',kind:'longhorn-runtime',phase:window.__demoRuntimePhase||'relocated',status:window.__demoRuntimePhase==='retired'?'succeeded':'running',message:window.__demoRuntimePhase==='staged'?'Restart through host maintenance to move runtime.':'Runtime moved; original files and a separate archive are retained.'}),
    "/api/disks/runtime/retirement-review": () => ({...responses['/api/disks/runtime/review'](),id:'demo-runtime',action:'retire-runtime'}),
    "/api/disks/runtime/retire": () => {window.__demoRuntimePhase='retire-staged';return responses['/api/disks/runtime/status']();},
    "/api/disks/runtime/recheck": () => responses['/api/disks/runtime/status'](),
    "/api/disks/v2/plan": (url,init) => {
      const body=JSON.parse(init?.body||'{}');
      return {...demoV2Region(),node:body.node||'node-1',disk:body.disk||'disk-data',device:window.__demoDiskV2Region?'/dev/dm-1':'/dev/sdb',region_kind:window.__demoDiskV2Region?'lvm':'disk',protected_parents:window.__demoDiskV2Region?['/dev/nvme0n1p3','/dev/nvme0n1']:[],size_bytes:1073741824000,
        request_id:'a'.repeat(24),capacity_token:'demo-evacuate',volumes:[{volume:'volume-media',size_bytes:107374182400,replicas:3,destination:'node-1 / spare-v1'}],
        blockers:window.__demoDiskV2State==='blocked'?['No other eligible V1 disk has room. Add a spare V1 disk on this host or another eligible V1 host.']:[]};
    },
    "/api/disks/v2/start": () => {window.__demoDiskV2State='evacuating';return responses['/api/disks/v2/status']();},
    "/api/disks/v2/status": () => {
      const phase=window.__demoDiskV2State||'awaiting-erase',done=phase==='complete',failed=phase==='failed';
      return {id:'demo-disk-v2',kind:'disk-v2-convert',title:'Prepare /dev/sdb for V2',node:'node-1',disk:'disk-data',device:'/dev/sdb',
        phase,status:done?'succeeded':failed?'failed':'running',progress:done?100:phase==='evacuating'?35:phase==='awaiting-erase'?70:80,
        message:done?'The V2 block disk is ready.':failed?'Preparation helper failed. Inspect the saved log.':phase==='awaiting-erase'?'Replicas are healthy elsewhere. Review the device erase to continue.':phase==='evacuating'?'Longhorn is moving replicas to other V1 disks.':'Preparing the evacuated device.',
        remaining:phase==='evacuating'?1:0,needs_erase_review:phase==='awaiting-erase',cancellable:['evacuating','awaiting-erase'].includes(phase),dismissible:done,
        volumes:[{volume:'volume-media',size_bytes:107374182400,replicas:3,destination:'node-1 / spare-v1'}]};
    },
    "/api/disks/v2/prepare-review": () => ({...demoV2Region(),region_kind:window.__demoDiskV2Region?'lvm':'disk',protected_parents:window.__demoDiskV2Region?['/dev/nvme0n1p3','/dev/nvme0n1']:[],operation_id:'demo-disk-v2',node:'node-1',device:window.__demoDiskV2Region?'/dev/dm-1':'/dev/sdb',size_bytes:1073741824000,request_id:'b'.repeat(24),capacity_token:'demo-prepare'}),
    "/api/disks/v2/prepare": () => {window.__demoDiskV2State='preparing';return responses['/api/disks/v2/status']();},
    "/api/longhorn/v2/plan": () => {
      const state=window.__demoV2State || 'missing', harvester=state==='harvester';
      const configured=['reboot','ready','enabled','complete'].includes(state), capacity=['ready','enabled','complete'].includes(state)?2048:0;
      const nodes=['k3s-test','k3s-server-2','k3s-server-3'].map((node,i)=>({node, required_mib:2048,target_pages:1024,
        review_token:'host-review-'+i,capacity_mib:capacity,allocatable_mib:capacity,configured,
        can_prepare:!harvester&&!configured&&state!=='running',needs_reboot:state==='reboot',engine_ready:state==='complete',
        problems:configured&&capacity?[]:[capacity?'':'Kubernetes reports 0 MiB capacity; V2 needs 2048 MiB',configured?'':'Run host preparation to verify tools and persistent configuration'].filter(Boolean),
        job:state==='missing'||harvester?null:{name:'homestead-v2-demo-'+i,state:state==='running'?'running':state==='failed'?'failed':'succeeded'}}));
      return {namespace:'lab',enabled:['enabled','complete'].includes(state),harvester,harvester_requested:false,
        distribution:harvester?'harvester':'k3s',required_mib:2048,nodes,review_token:'enable-review',
        blockers:harvester?[]:nodes.flatMap(n=>n.problems.map(p=>n.node+': '+p)),can_enable:harvester||state==='ready',engine_ready:state==='complete'};
    },
    "/api/longhorn/v2/prepare": () => {window.__demoV2State='running';return {operation:{id:'demo-v2',kind:'longhorn-v2-prepare',title:'Prepare Longhorn V2',status:'running',progress:25,message:'Preparing host prerequisites'}};},
    "/api/longhorn/v2/enable": () => {window.__demoV2State='enabled';return {ok:true};},
    "/api/longhorn/v2/cleanup": (url,init) => {
      const rows=[{node:'node-1',baseline:256,owned_pages:1024,phase:'prepared'},
        {node:'node-2',baseline:1024,owned_pages:0,phase:'retained',reason:'No ownership record. Existing hugepages are retained.'}];
      if(init?.method==='POST')return {id:'demo-v2-cleanup',kind:'longhorn-v2-cleanup',status:'running',phase:'stopping',nodes:rows};
      return {enabled:true,request_id:'demo-review',capacity_token:'demo-cleanup',nodes:rows};
    },
    "/api/longhorn/v2/cleanup/status": () => ({id:'demo-v2-cleanup',kind:'longhorn-v2-cleanup',status:'running',phase:'restart-required',message:'V2 stopped. Review the host restart to release owned RAM.',nodes:[
      {node:'node-1',baseline:256,owned_pages:1024,phase:'restart-required'},
      {node:'node-2',baseline:1024,owned_pages:0,phase:'retained',reason:'No ownership record. Existing hugepages are retained.'}]}),
    "/api/longhorn/v2/cleanup/recheck": () => ({ok:true}),
    "/api/longhorn/settings": (_url, init) => {
      const change = JSON.parse(init.body);
      for (const key of ["over_provisioning","minimal_available","recovery_minimum","rebuild_limit","replenish_wait","node_down","rwx_fast_failover"])
        if (key in change) responses["/api/longhorn/capacity"][key] = change[key];
      return {ok:true, ...responses["/api/longhorn/capacity"]};
    },
    "/api/longhorn/replica-cleanup/setting": (_url, init) => {
      const {enabled} = JSON.parse(init.body);
      demoState.cleanupVerifiedReplicas = enabled;
      return {enabled};
    },
    "/api/longhorn/replica-cleanup": (_url, init) => {
      const {node, confirm, records} = JSON.parse(init.body);
      if (confirm) {
        demoState.replicaCleanupDone = true;
        return {requested: records.length};
      }
      return {rows: demoState.replicaCleanupDone ? [] : [{node, name:"demo-orphan", claim:"lab/paperless",
        uid:"demo-copy", resourceVersion:"1", copies:2, token:"demo"}]};
    },
    "/api/longhorn/offline-rebuilding": (_url, init) => {
      if (init?.body) demoState.offlineRebuild = JSON.parse(init.body).enabled;
      return {supported:true, enabled:!!demoState.offlineRebuild, cleanup_verified_replicas:!!demoState.cleanupVerifiedReplicas,
        short:[{name:"pvc-demo-nextcloud",claim:"lab/nextcloud-data",whole:1,wanted:2,hosts:["node-2"],offline:"ignored"}]};
    },
    // Consistent snapshots (fs-freeze.js): off, with a VM disk, a shared volume
    // and a V2 volume Longhorn cannot freeze. window.__demoFsFreezeOldKernel
    // adds a host on kernel 5.15; window.__demoFsFreezeUnsupported is Longhorn 1.6.
    "/api/longhorn/fs-freeze": (url, init) => {
      if (init?.method === "POST") {
        demoState.fsFreezeOn = !!JSON.parse(init.body || "{}").enabled;
        demoState.fsFreezeChanged = Math.floor(Date.now() / 1000);
        return { ok: true, enabled: demoState.fsFreezeOn, detail: demoState.fsFreezeOn
          ? "Longhorn now freezes each volume's filesystem for its snapshots and backups"
          : "Longhorn no longer freezes filesystems for snapshots, except on volumes set to always" };
      }
      if (window.__demoFsFreezeUnsupported) return { supported: false, version: "v1.6.2", volumes: [],
        why: "Longhorn v1.6.2 cannot freeze filesystems for snapshots: Longhorn 1.7 added it." };
      const on = !!demoState.fsFreezeOn, modes = demoState.fsFreezeModes || (demoState.fsFreezeModes = { "pvc-demo-scratch": "disabled" });
      const syncWhy = { Block: "A block volume, such as a VM disk: there is no filesystem to freeze, so Longhorn syncs it instead",
        rwx: "A shared (RWX) volume: Longhorn's share manager holds its filesystem, so Longhorn syncs it instead" };
      const volumes = [
        ["pvc-demo-paperless", "lab/paperless-data", "v1", "rwo", "Filesystem"], ["pvc-demo-nextcloud", "lab/nextcloud-data", "v1", "rwo", "Filesystem"],
        ["pvc-demo-hass", "lab/homeassistant-config", "v1", "rwo", "Filesystem"], ["pvc-demo-frigate", "lab/frigate-config", "v1", "rwo", "Filesystem"],
        ["pvc-demo-media", "lab/jellyfin-media", "v1", "rwx", "Filesystem"], ["pvc-demo-vm-disk", "lab/windows-disk-0", "v1", "rwo", "Block"],
        ["pvc-demo-fast", "lab/arr-dashboard-data", "v2", "rwo", "Filesystem"], ["pvc-demo-scratch", "lab/scratch", "v1", "rwo", "Filesystem"],
      ].map(([name, claim, engine, access, volumeMode]) => {
        const mode = modes[name] || "ignored", effective = mode === "enabled" || (mode === "ignored" && on);
        const whenOn = engine === "v2" ? "no" : volumeMode === "Block" || access === "rwx" ? "sync" : "yes";
        const whyOn = engine === "v2" ? "A V2 volume: Longhorn never freezes these" : syncWhy[volumeMode] || syncWhy[access] || "";
        const attached = name !== "pvc-demo-frigate";   // the demo has one volume nothing mounts
        const shown = effective || engine === "v2";
        const later = shown && whenOn === "yes" && !attached;
        return { name, claim, mode, engine, access, volume_mode: volumeMode, when_on: whenOn, attached, freezes: later ? "later" : shown ? whenOn : "no",
          changed: mode === "ignored" ? null : { who: "admin", at: Math.floor(Date.now() / 1000) - 3 * 86400 },
          why: later ? "Not attached: Longhorn only syncs it until an app uses it, then freezes it" : shown ? whyOn : mode === "disabled" ? "Set to never freeze" : "Follows the cluster, which is off" };
      });
      return { supported: true, version: "v1.13.0", enabled: on, value: JSON.stringify({ v1: String(on) }), unknown_value: false,
        from_chart: false, changed: demoState.fsFreezeChanged ? { who: "admin", at: demoState.fsFreezeChanged } : null,
        old_kernels: window.__demoFsFreezeOldKernel ? [{ host: "harvester-node3", kernel: "5.15.0-91-generic" }] : [],
        volumes, counts: { total: volumes.length, freezing: volumes.filter(v => v.freezes === "yes").length } };
    },
    "/api/longhorn/fs-freeze/volume": (url, init) => {
      const { volume, mode } = JSON.parse(init?.body || "{}");
      (demoState.fsFreezeModes = demoState.fsFreezeModes || { "pvc-demo-scratch": "disabled" })[volume] = mode;
      const said = { ignored: "follows the cluster setting", enabled: "is always frozen for snapshots", disabled: "is never frozen for snapshots" }[mode];
      return { ok: true, volume, mode, detail: `${volume} ${said}` };
    },
    "/api/longhorn/rebalance/plan": url => {
      const exclude = (url.searchParams.get("exclude") || "").split(",").filter(Boolean);
      const all = [{ volume: "pvc-demo-frigate", claim: "lab/frigate-recordings", app: "lab/frigate", from: "harvester-node2", to: "harvester-node1", size_gb: 120, attached: true },
        { volume: "pvc-demo-media", claim: "lab/jellyfin-media", app: "lab/jellyfin", from: "harvester-node3", to: "harvester-node1", size_gb: 64, attached: true },
        { volume: "pvc-demo-nextcloud", claim: "lab/nextcloud-data", app: "lab/nextcloud", from: "harvester-node2", to: "harvester-node1", size_gb: 38, attached: false }];
      // Home Assistant's config follows it to node3 when its move is in the plan.
      if ((url.searchParams.get("follow") || "").split(",").includes("lab/home-assistant:harvester-node3"))
        all.unshift({ volume: "pvc-demo-ha", claim: "lab/home-assistant-config", app: "lab/home-assistant", from: "harvester-node1", to: "harvester-node3", size_gb: 2, attached: true, follows: "lab/home-assistant" });
      const moves = all.filter(m => !exclude.includes(m.app)), moved = n => moves.filter(m => m.from === n).reduce((s, m) => s + m.size_gb, 0);
      return { moves, apps: all.map(m => m.app), excluded: exclude, review_token: "demo-rebalance-" + exclude.join("."),
        hosts: [["harvester-node1", 40], ["harvester-node2", 410], ["harvester-node3", 380]].map(([name, gb]) => ({ name, before_gb: gb,
          after_gb: gb - moved(name) + moves.filter(m => m.to === name).reduce((s, m) => s + m.size_gb, 0), capacity_gb: 900, takes: true })),
        skipped: [{ claim: "lab/nas-backup", why: "its copies are being rebuilt or changed" }] };
    },
    "/api/longhorn/rebalance": { operation: { id: "demo-rebalance", kind: "volume-rebalance", title: "Rebalance 3 volume copies", status: "running", progress: 0, message: "Starting with the first copy", cancellable: true } },
    // A volume's copies onto disks by tag: one copy on node2's HDD, and
    // NVMe disks on node1 and node3 to move it to.
    "/api/longhorn/copies/plan": url => {
      const tags = (url.searchParams.get("disk_tags") || "").split(",").filter(Boolean);
      const copies = [{ replica: "r-1", host: "harvester-node2", disk: "disk-hdd", path: "/mnt/hdd", tags: ["hdd"], whole: true, moves: !!tags.length && !tags.every(t => t === "hdd") },
        { replica: "r-2", host: "harvester-node1", disk: "default-disk", path: "/var/lib/harvester/defaultdisk", tags: ["nvme", "ssd"], whole: true, moves: !!tags.length && !tags.every(t => ["nvme", "ssd"].includes(t)) }];
      const targets = tags.length ? [{ host: "harvester-node1", disk: "default-disk", path: "/var/lib/harvester/defaultdisk", tags: ["nvme", "ssd"], fits: true, room_gb: 612 },
        { host: "harvester-node3", disk: "nvme-2", path: "/mnt/nvme1", tags: ["nvme"], fits: true, room_gb: 880 }].filter(t => tags.every(x => t.tags.includes(x))) : [];
      const moves = copies.filter(c => c.moves).length;
      const blockers = !tags.length ? ["Select a disk or host tag to check possible destinations."]
        : !targets.length ? [`No available disk matches disk tags ${tags.join(", ")}. Select different tags or check the disk settings.`] : !moves ? ["Every copy is on a disk with those tags already"] : [];
      return { volume: url.searchParams.get("volume"), claim: "lab/frigate-recordings", size_gb: 120, used_gb: 86, state: "attached", attached_to: "harvester-node1",
        copies, wanted: 2, disk_tags: tags, node_tags: [], current: { disk_tags: [], node_tags: [] }, choices: { disk_tags: ["hdd", "nvme", "ssd"], node_tags: ["rack-a"] },
        targets, moves, blockers, needs_destination: !tags.length, warnings: [], ok: !blockers.length, review_token: "demo-copies-" + tags.join(".") };
    },
    "/api/longhorn/copies/move": { operation: { id: "demo-copy-move", kind: "volume-copy-move", title: "Move lab/frigate-recordings to disks tagged nvme", status: "running", progress: 0, message: "Moving 1 copy, one at a time", cancellable: true } },
    "/api/volumes/rename-plan": (_url, init) => {
      const b=JSON.parse(init.body), v=volumes.find(row=>row.namespace===b.namespace && row.pvc_name===b.claim);
      if (!v || !b.new_name || volumes.some(row=>row.namespace===b.namespace && row.pvc_name===b.new_name)) throw Error("Choose an unused claim name.");
      return {...b,pv:v.name,apps:(v.attached || []).map(name=>({name,replicas:1})),
        interrupted_shares:(v.attached || []).includes("homestead-smb") ? shares.map(s=>s.name) : [],
        shares:shares.filter(s=>s.pvc===b.claim).map(s=>s.name),token:"demo-rename-"+v.name+"-"+b.new_name};
    },
    "/api/volumes/rename": (_url, init) => {
      const b=JSON.parse(init.body), v=volumes.find(row=>row.namespace===b.namespace && row.pvc_name===b.claim);
      if (!v || b.acknowledge !== true || b.confirm!==b.namespace+"/"+b.new_name || b.token!=="demo-rename-"+v.name+"-"+b.new_name ||
          volumes.some(row=>row.namespace===b.namespace && row.pvc_name===b.new_name)) throw Error("Review the current claim first.");
      v.pvc_name=b.new_name;
      for (const share of shares) if (share.pvc===b.claim) share.pvc=b.new_name;
      return {id:"demo-rename-"+v.name,kind:"volume-rename",title:"Rename "+b.claim,status:"succeeded",progress:100,message:"Claim renamed",href:"/volumes"};
    },
    "/api/longhorn/repair-plan": (_url, init) => {
      const b = JSON.parse(init.body), row = volumes.find(v => v.name === b.volume);
      if (!row || row.state !== "detached" || row.replicas !== 1) throw new Error("Choose a detached single-copy original.");
      const plan = {action:b.action, volume:row.name, claim:row.namespace+"/"+row.pvc_name, host:"harvester-node1"};
      if (b.action === "block") throw new Error("The demo has no host disk read error to inspect.");
      return {...plan, actual:row.actual_gb * 2**30, floor:20, allowed:true, capacity_token:"demo-offline-"+row.name,
        disks:[{host:"harvester-node3",disk:"data",usable:80*2**30,short:0,logical_short:0,fits:true}]};
    },
    "/api/longhorn/repair-apply": (_url, init) => {
      const b = JSON.parse(init.body), row = volumes.find(v => v.name === b.volume);
      if (b.action !== "rebuild" || row?.state !== "detached" || row.replicas !== 1 || b.capacity_token !== "demo-offline-"+row.name ||
          b.confirm !== row.namespace+"/"+row.pvc_name || b.acknowledge !== true) throw new Error("Review this original again.");
      row.replicas = 2; row.copies_short = {whole:1,wanted:2};
      return {ok:true,detail:"Requested a second replica for the demo original."};
    },
    "/api/longhorn/retry-plan": (_url, init) => {
      const b = JSON.parse(init.body), row = volumes.find(v => v.name === b.volume);
      if (!row) throw new Error("Volume not found");
      return {kept: row.rebuild_pause?.kept || row.copies.filter(c => c.whole || c.healthy).length,
        desired: row.rebuild_pause?.desired || row.replicas, pending: !!row.rebuild_pause?.pending,
        incomplete: row.rebuild ? ["demo-rebuilding"] : [], capacity_token: "demo-retry"};
    },
    "/api/longhorn/retry-control": (_url, init) => {
      const b = JSON.parse(init.body), row = volumes.find(v => v.name === b.volume);
      if (!row || b.capacity_token !== "demo-retry") throw new Error("Review this volume first");
      if (b.action === "pause") {
        const kept = row.copies.filter(c => c.whole || c.healthy).length;
        row.rebuild_pause = {kept, desired:row.replicas, pending:!!row.rebuild};
        if (!row.rebuild_pause.pending) row.replicas = kept;
      } else if (b.action === "resume" && row.rebuild_pause) {
        row.replicas = row.rebuild_pause.desired; delete row.rebuild_pause;
      }
      return {ok:true, detail:"Rebuild retry settings updated."};
    },
    "/api/longhorn/rebuild": { ok: true, detail: "Longhorn is rebuilding lab/nextcloud-data while it is detached" },
    "/api/disks": { harvester: true, nodes: demoDisks, disk_tags: ["hdd", "nvme", "ssd"], all_node_tags: ["rack-a"],
      node_tags: { "harvester-node1": ["rack-a"], "harvester-node2": [], "harvester-node3": ["rack-a"] } },
    "/api/disks/tags": (url, init) => ({ ok: true, detail: `tagged ${JSON.parse(init?.body || "{}").tags.join(", ")}` }),
    "/api/disks/node-tags": (url, init) => ({ ok: true, detail: `tagged ${JSON.parse(init?.body || "{}").tags.join(", ")}` }),
    "/api/disks/inspect": (url, init) => {
      const device = JSON.parse(init.body).device;
      return { device, size_gb: 931.5, partitions: [], mounts: [], fstype: device.endsWith("c") ? "" : "ext4", uuid: "",
        by_id: "/dev/disk/by-id/ata-WDC_WD10EZEX-00BN5A0_WD-WCC3F0123456", longhorn: device.endsWith("c") ? null : '{"diskName":"disk-1","diskUUID":"8f1c"}',
        replicas: device.endsWith("c") ? 0 : 3, entries: 2, tools: ["mkfs.ext4", "mkfs.xfs", "wipefs", "chattr", "findmnt"],
        error: "", system: false, state: device.endsWith("c") ? "blank" : "longhorn", mount_point: `/mnt/${device.split("/").pop()}`,
        choices: device.endsWith("c") ? ["format"] : ["import", "erase"],
        identity: { by_id: "/dev/disk/by-id/ata-WDC_WD10EZEX-00BN5A0_WD-WCC3F0123456", size_gb: 931.5,
          fstype: device.endsWith("c") ? "" : "ext4", uuid: "" } };
    },
    "/api/disks/setup": { ok: true, path: "/mnt/sdc", tags: ["hdd"], detail: "/dev/sdc is formatted and mounted at /mnt/sdc. Longhorn is adding it on harvester-node3, tagged hdd." },
    "/api/disks/os-space": { root: "/dev/mapper/ubuntu--vg-ubuntu--lv", root_free_gb: 71.2, vg: "ubuntu-vg", size_gb: 235.4, free_gb: 135.4,
      lvs: { "ubuntu-lv": 100 }, pvs: ["/dev/sda3"], tools: ["lvcreate", "mkfs.ext4", "chattr", "findmnt"], lvm_tools: true,
      reserve_gb: 24, usable_gb: 111, exists: false, taken: { v1: false, v2: false }, mount_point: "/mnt/longhorn-os",
      regions: [{ disk: "sdb", start: 419432448, sectors: 1534019584, sector: 512, size_gb: 731 }],
      lvm_problems: { v1: "", v2: "" }, problem: "" },
    "/api/disks/os-space/use": { ok: true, path: "/mnt/longhorn-os", tags: ["os"], detail: "A 111 GiB volume in ubuntu-vg is mounted at /mnt/longhorn-os. Longhorn is adding it on node-1, tagged os." },
    "/api/disks/add": { ok: true, detail: "Harvester is wiping and adding /dev/sdb on harvester-node1 to Longhorn" },
    "/api/disks/scheduling": { ok: true, detail: "done" }, "/api/disks/evict": { ok: true, detail: "moving replicas off" },
    "/api/disks/remove": { ok: true, detail: "released" },
    "/api/disks/retire/plan": { node: "harvester-node3", disk: "bd-node3-sdb", path: "/var/lib/harvester/extra-disks/7f2c",
      problem: "failed to get disk config", harvester_device: { name: "bd-node3-sdb", path: "/dev/sdb", state: "Inactive" }, only_copies: 1,
      volumes: [
        { replica: "r1", volume: "pvc-scratch", claim: "lab/scratch-test", copies: 1, healthy_elsewhere: 0, outcome: "only-copy",
          why: "its only copy was on this disk: reconnect the drive, or restore it from a backup" },
        { replica: "r2", volume: "pvc-demo-frigate", claim: "lab/frigate-config", copies: 3, healthy_elsewhere: 2, outcome: "waits",
          why: "every other node already has a copy: it rebuilds on harvester-node3 once a new disk is added there" },
        { replica: "r3", volume: "pvc-demo-rebuild", claim: "lab/jellyfin-config", copies: 2, healthy_elsewhere: 1, outcome: "elsewhere",
          why: "rebuilds on harvester-node2 from its healthy copy" }] },
    "/api/disks/retire": { ok: true, operation: { id: "op-retire" } },
    "/api/self/replicas": (url, init) => init?.method === "POST"
      ? { ok: true, desired: JSON.parse(init.body || "{}").replicas, detail: "Homestead runs as 2 copies, spread over different nodes" }
      : { desired: 1, max: 3, leader: "homestead-6f9c-a1", spread_nodes: 1, pods: [
        { name: "homestead-6f9c-a1", node: "harvester-node1", ready: true, leader: true, this: true, terminating: false }],
        data: window.__demoDataCopies
          ? { pvc: "homestead-data", storage_class: "longhorn", access_modes: ["ReadWriteMany"], size: "2Gi", shareable: true, reason: "",
            candidates: ["longhorn"], classes: window.__demoTwoCopiesMade ? [{ name: "longhorn-r2", shareable: true }] : [] }
          : { pvc: "homestead-data", storage_class: "longhorn-r2", access_modes: ["ReadWriteMany"], size: "2Gi", shareable: false,
          reason: "homestead-data is on longhorn-r2, a migratable class: Longhorn gives it a VM-disk volume that only one node can mount, so a copy on a second node would never start",
          candidates: ["longhorn"], classes: [{ name: "longhorn", shareable: true }] },
        data_copies: demoDataCopies() },
    // Match copies to hosts (#841): the demo has two hosts, so nothing is
    // offered unless a check asks for the one-host ("lower") or "raise" offer.
    "/api/longhorn/one-host-copies": (url, init) => {
      const offer = window.__demoOneHostCopies;
      if (init?.method === "POST") {
        const { action, volumes = [] } = JSON.parse(init.body || "{}");
        window.__demoOneHostCopies = "";
        return { ok: true, changed: volumes.map(v => v.volume), message: action === "raise"
          ? `${volumes.length} volumes have copies back; Longhorn is making them`
          : `${volumes.length} volumes now keep one copy, as this host can hold. The count each asked for is kept on it` };
      }
      const rows = [{ volume: "pvc-demo-frigate", claim: "frigate-config", namespace: "lab", app: "lab/frigate" },
        { volume: "pvc-demo-paperless", claim: "paperless-data", namespace: "lab", app: "lab/paperless" },
        { volume: "pvc-demo-immich", claim: "immich-library-with-a-long-descriptive-name", namespace: "media", app: "media/immich" }];
      if (offer === "lower") return { state: "lower", hosts: 1, volumes: rows.map(r => ({ ...r, from: 3, to: 1 })) };
      if (offer === "raise") return { state: "raise", hosts: 2, volumes: rows.map(r => ({ ...r, from: 1, to: 2 })) };
      return { state: "none", hosts: 2, volumes: [] };
    },
    "/api/storage/share-recovery/review": (url, init) => ({
      label: JSON.parse(init.body).volume, healthy: true,
    }),
    "/api/storage/share-recovery": () => ({requested: false}),
    // What storage leaves behind (#932): none in the demo unless a check asks
    // for Released volumes ("released") or a stale session ("iscsi"), or both.
    "/api/storage/leftovers": () => {
      const ask = String(window.__demoLeftovers || ""), GiB = 1024 ** 3;
      const kept = (pv, namespace, claim, size, hosts, extra = {}) => ({ pv, namespace, claim, class: "longhorn-migratable", policy: "Retain",
        size: `${size}Gi`, size_bytes: size * GiB, released_at: new Date(Date.now() - 12 * 86400000).toISOString(),
        driver: "driver.longhorn.io", longhorn: pv, hosts, allocated_bytes: size * GiB * hosts.length, old_copy: false, ...extra });
      return {
        released: { state: "ok", volumes: (ask.includes("released") ? [
          kept("pvc-demo-scratch-1", "vm-imports", "prime-demo-disk-with-a-long-descriptive-name-scratch", 42, ["node-1", "node-2"]),
          kept("pvc-demo-scratch-2", "vm-imports", "prime-demo-disk-2-scratch", 20, ["node-2"]),
          kept("pvc-demo-old-notes", "lab", "notes-data", 5, ["node-1"], { class: "longhorn", old_copy: true }),
          kept("pv-demo-nfs", "media", "archive", 100, [], { class: "nfs", driver: "nfs.csi.k8s.io", longhorn: "", allocated_bytes: 100 * GiB })] : [])
          // An app deployed again with its old claim name ("reused"): the old volume shows on its card.
          .concat(ask.includes("reused") ? [kept("pvc-demo-frigate-before", "lab", "frigate-config", 10, ["node-1", "node-2"],
            { class: "longhorn-r2", claim_reused: true })] : []) },
        iscsi: { state: "ok", hosts: ask.includes("iscsi") ? [{ node: "node-2", sessions: [
          { sid: 67, target: "iqn.2019-10.io.longhorn:pvc-demo-notes", volume: "pvc-demo-notes", pv: "pvc-demo-notes", namespace: "lab", claim: "notes-data",
            state: "FAILED", address: "192.0.2.40", port: 3260, disks: ["sdj"] },
          { sid: 71, target: "iqn.2019-10.io.longhorn:pvc-demo-spool", volume: "pvc-demo-spool", pv: "pvc-demo-spool", namespace: "lab", claim: "spool-data",
            state: "LOGGED_IN", address: "192.0.2.40", port: 3260, disks: ["sds"] }] }] : [] },
      };
    },
    "/api/self/data/two-copies": () => {
      const created = !window.__demoTwoCopiesMade;
      window.__demoTwoCopiesMade = true;
      return { ok: true, storage_class: "longhorn-r2", created,
        message: (created ? "longhorn-r2 created: two copies on different hosts. " : "") + "Review the move of Homestead's data onto longhorn-r2; Homestead stops briefly while it is copied" };
    },
    "/api/self/data/prepare": (url, init) => {
      if (init?.method === "POST") {
        window.__demoDataPrepared = true;
        return { operation: { id: "demo-data-prepare", title: "Prepare Homestead data volume", kind: "self-data-prepare", status: "succeeded", progress: 100, href: "/settings" }, destination: "homestead-data-prepared" };
      }
      let blocker;
      if (window.__demoDataBatchRecovery) {
        window.__demoOps ||= [];
        blocker = window.__demoOps.find(op => op.id === "data-batch-recovery");
        if (!blocker) {
          blocker = {id:"data-batch-recovery",title:"k3s cluster k3s-demo",kind:"k3s-cluster",batch_name:"k3s-demo",
            status:"failed",progress:10,mutation_recovery:true,recovery:true,dismissible:false,href:"/vms?find=k3s-demo",
            resource:{namespace:"lab",name:"k3s-demo-server-1"},message:"The guest check timed out (0 of 1 ready). The resources are kept. Check the batch outcome."};
          window.__demoOps.push(blocker);
        }
      }
      return { source: "homestead-data", classes: window.__demoDataCopies
          ? (window.__demoTwoCopiesMade ? [{ name: "longhorn-r2", shareable: true }] : [])
          : [{ name: "longhorn", shareable: true }], execution_ready: false,
        blocking_jobs: blocker?.mutation_recovery ? [blocker] : [],
        nodes: [{ name: "harvester-node1", ready: true }, { name: "harvester-node2", ready: true }],
        preparations: window.__demoDataPrepared ? [{ id: "demo-data-prepare", operation: "a".repeat(24), destination: "homestead-data-prepared", node: "harvester-node1", status: "succeeded", progress: 100, prepared: true, archivable: true,
          message: "Destination prepared. Review the move when ready for downtime." }] : [] };
    },
    "/api/self/data/prepare/archive/preview": (url, init) => ({ id: JSON.parse(init.body).id,
      destination: "homestead-data-prepared", source: "homestead-data", capacity_token: "demo-only",
      detail: "Hides this finished preparation from Move data and Jobs. Both volumes are kept. No data is copied or deleted." }),
    "/api/self/data/prepare/archive": () => { window.__demoDataPrepared = false; return {ok: true}; },
    "/api/self/data/prepare/preview": { size: "2Gi", storage_class: "longhorn", capacity_token: "demo-only", capacity: {
      blocked: false, warnings: ["Storage capacity is not reserved until provisioning completes."], candidates: [] } },
    "/api/self/data/move/preview": { capacity_token: "demo-only", downtime: "Homestead will be unavailable while data is copied and checked. Both volumes are retained.",
      stages: ["Start move coordinator", "Copy and verify", "Restart Homestead"].map((label, i) => ({ label, detail: i ? "Conditional on stopping Homestead first. Capacity is checked again before acting." : "Starts alongside Homestead.", capacity: { blocked: false, warnings: [], candidates: [] } })) },
    "/api/self/data/move": { ok: true, detail: "Copying homestead-data to homestead-data-shared on longhorn. Homestead restarts on it when it is done." },
    // Homestead's own data (views-settings.js), shaped like a real volume.
    "/api/homestead/data": () => {
      const KB = 1024, MB = 1024 ** 2;
      return { pressure_pct: 80, total: 1.3 * MB, last_at: Date.now() / 1000 - 3600 * 5,
        last: { freed: 8 * KB, notes: ["removed 1 file an interrupted write left"], pressure: false },
        volume: { size: 1.9 * 1024 ** 3, used: 1.4 * MB, free: 1.9 * 1024 ** 3 - 1.4 * MB, pct: 0.1 },
        stores: [
          { label: "Logos", size: 544 * KB, files: 38, kept: "while something uses them, then 30 days" },
          { label: "Long-term stats", size: 180 * KB, files: 2, kept: "live for an hour, five-minutely for 2 days, hourly for 90 days" },
          { label: "Alerts", size: 108 * KB, files: 1, kept: "what is active, and recent alerts" },
          { label: "Change history", size: 96 * KB, files: 1, kept: "50 changes per app, for 180 days" },
          { label: "Image update history", size: 56 * KB, files: 1, kept: "365 days, at most 5000 entries" },
          { label: "Jobs", size: 40 * KB, files: 1, kept: "the last 100 jobs" },
          { label: "Monitoring history", size: 12 * KB, files: 1, kept: "hour by hour for 30 days" },
          { label: "Settings and other state", size: 150 * KB, files: 24, kept: "as long as it is needed" }] };
    },
    "/api/homestead/data/tidy": () => ({ ok: true, freed: 0, notes: [], detail: "Nothing to tidy", report: null }),
    // The storage forecast (homestead_forecast.py): frigate's config filling in
    // eleven days, a disk in six weeks, the pool steady.
    "/api/storage/forecast": () => {
      const GB = 1024 ** 3, day = n => new Date(Date.now() + n * 86400000).toISOString().slice(0, 10);
      return { warn_days: 14, show_days: 60, min_days: 7, rows: [
        { key: "volume:pvc-demo-frigate", kind: "volume", label: "frigate-config", namespace: "lab", volume: "pvc-demo-frigate", used: 15.6 * GB, capacity: 20 * GB, pct: 78, days: 30, days_left: 11.2, per_day: 0.39 * GB, why: "", full_on: day(11) },
        { key: "disk:harvester-node2:disk-1", kind: "disk", label: "harvester-node2 · /var/lib/harvester/defaultdisk", node: "harvester-node2", used: 610 * GB, capacity: 930 * GB, pct: 65.6, days: 30, days_left: 44.8, per_day: 7.1 * GB, why: "", full_on: day(45) },
        { key: "pool", kind: "pool", label: "Longhorn storage, all hosts", used: 1400 * GB, capacity: 2790 * GB, pct: 50.2, days: 30, days_left: null, per_day: 0.2 * GB, why: "not growing", full_on: "" }] };
    },
    // Homestead's weekly trim (views-protect.js, #591): last Saturday's run, one detached volume skipped.
    "/api/weekly-trim": () => {
      // Last Saturday 04:00 UTC, as homestead_weekly_trim.last_slot.
      const now = Date.now() / 1000, today = new Date();
      let slot = Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate() - (today.getUTCDay() + 1) % 7, 4) / 1000;
      if (slot > now) slot -= 7 * 86400;
      const { weekday, hour } = demoTrimSlot();
      // A camera's recordings, left out by an admin (they are rewritten all the time).
      const leftOut = Object.entries(demoState.trimLeftOut || { "pvc-demo-recordings": "lab/frigate-recordings" }).map(([volume, pvc]) => ({ volume, pvc }));
      return { enabled: demoState.weeklyTrimOn !== false, next: new Date(demoTrimNext() * 1000).toISOString(), running: false, theirs: "",
        weekday, hour, left_out: leftOut, last: { slot, at: slot + 95, why: "weekly", trimmed: ["pvc-demo-paperless", ...(scenario === "healthy" ? ["pvc-demo-frigate"] : [])], unconfirmed: [],
          // The incidents and critical scenarios: one attached volume failed to trim (#749).
          failed: scenario === "healthy" ? [] : [{ volume: "pvc-demo-frigate", pvc: "lab/frigate-config", message: DEMO_TRIM_FAILURE }],
          skipped: [{ volume: "pvc-demo-oldapp", pvc: "lab/oldapp-data", why: "detached" },
            ...leftOut.map(row => ({ ...row, why: "left out" }))] } };
    },
    // On or off, or the slot moved (#927), as homestead_weekly_trim.settings.
    "/api/weekly-trim/settings": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      if ("enabled" in body) demoState.weeklyTrimOn = !!body.enabled;
      if ("weekday" in body || "hour" in body) demoState.weeklyTrimSlot = { weekday: body.weekday, hour: body.hour };
      const on = demoState.weeklyTrimOn !== false, { weekday, hour } = demoTrimSlot();
      return { ok: true, enabled: on, weekday, hour,
        detail: on ? `Attached volumes are trimmed every ${DEMO_TRIM_DAYS[weekday]} at ${String(hour).padStart(2, "0")}:00 UTC` : "The weekly trim is off; Run now still trims every attached volume" };
    },
    // One volume left out of the weekly trim, or put back, as homestead_weekly_trim.leave_out.
    "/api/weekly-trim/leave-out": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      demoState.trimLeftOut = { ...(demoState.trimLeftOut || { "pvc-demo-recordings": "lab/frigate-recordings" }) };
      const name = demoState.trimLeftOut[body.volume] || body.volume;
      if (body.left_out) demoState.trimLeftOut[body.volume] = body.volume; else delete demoState.trimLeftOut[body.volume];
      return { ok: true, volume: body.volume, left_out: !!body.left_out,
        detail: body.left_out ? `${name} is left out of the weekly trim; Trim now still trims it` : `${name} is trimmed weekly again` };
    },
    "/api/weekly-trim/run": () => ({ ok: true, operation: { id: "demo-weekly-trim", kind: "weekly-trim", status: "queued" } }),
    // Restore tests (views-protect.js): one passed, one failed, one never tested.
    "/api/restore-tests": () => {
      const now = Date.now() / 1000;
      return { enabled: !!demoState.restoreTestsOn, every_days: 30, apps: [
        { ns: "lab", name: "paperless", icon: "", running: false, due: false, without: [],
          restores: [{ claim: "paperless-data", backup: "backup-7f3a91", created: "2026-10-06T02:00:00Z", size_gb: 20 }],
          last: { at: now - 3 * 86400, ok: true, seconds: 412, message: "Restore test passed: the copy on the restored data became ready and answered on port 8000. Restored paperless-data from backup-7f3a91." } },
        { ns: "lab", name: "frigate", icon: "", running: false, due: true, without: [{ claim: "frigate-media", why: "not a Longhorn volume" }],
          restores: [{ claim: "frigate-config", backup: "backup-2c81d0", created: "2026-10-05T02:00:00Z", size_gb: 20 }],
          last: { at: now - 9 * 86400, ok: false, seconds: 980, message: "Restore test failed: the copy on the restored data did not become ready (frigate: CrashLoopBackOff). Restored frigate-config from backup-2c81d0." } },
        { ns: "lab", name: "home-assistant", icon: "", running: false, due: true, without: [], last: null,
          restores: [{ claim: "home-assistant-config", backup: "backup-91be44", created: "2026-10-06T02:00:00Z", size_gb: 10 }] }] };
    },
    "/api/restore-tests/settings": (url, init) => {
      const on = !!JSON.parse(init?.body || "{}").enabled;
      demoState.restoreTestsOn = on;
      return { ok: true, enabled: on, detail: on ? "Apps with backups are restore-tested monthly" : "Monthly restore tests are off" };
    },
    "/api/restore-tests/run": () => ({ ok: true, operation: { id: "demo-restore-test", kind: "restore-test", status: "queued" } }),
    // Restore into an app (views-protect.js, #743): frigate's config volume from
    // its backup; window.__demoRestoreGitops shows the Flux-managed review.
    "/api/restore-swap/plan": url => {
      const flux = !!window.__demoRestoreGitops;
      window.__demoRestoreGitops = false;    // the audit's Flux review is shown once
      const late = !!window.__demoRestoreLateClass;    // the same, for a class a restore cannot use
      window.__demoRestoreLateClass = false;
      const lateWhy = "longhorn-late makes a volume only once an app mounts it, and a restore has to finish before anything mounts it";
      return { app: { namespace: "lab", name: "frigate", kind: "Deployment", replicas: 1 }, claim: "frigate-config",
        mount: { volume: "config", containers: [{ name: "frigate", path: "/config" }] },
        backup: lhBackups[0].name, created: lhBackups[0].created, new_claim: "frigate-config-restore",
        storage_class: late ? "longhorn-late" : url.searchParams.get("storage_class") || "longhorn-r2", storage_classes: ["longhorn-r2", "longhorn-fast"],
        refused_classes: late ? { "longhorn-late": lateWhy } : {}, size_gb: 20, minimum_size_gb: 20,
        steps: ["restore", "stop", "swap", "start", "watch"], check: "uptime", keep_days: demoState.keepDays ?? 7,
        expires_preview: new Date(Date.now() + 7 * 86400000).toISOString().slice(0, 10),
        managed: flux ? { by: "Flux", source: "Kustomization flux-system/apps", detected: true } : {},
        notices: flux ? ["frigate is applied by Flux (Kustomization flux-system/apps): its next sync puts frigate-config back. Change the claim where Flux reads it too."] : [],
        blockers: late ? [`${lateWhy}; choose another storage class`] : [], digest: "demo-restore-swap", ready: !late };
    },
    "/api/restore-swap": () => ({ ok: true, name: "frigate-config-restore", detail: "Restoring into frigate-config-restore. frigate keeps running until the data is ready.",
      operation: { id: "demo-restore-swap", kind: "restore-swap", status: "queued" } }),
    // Previous volumes: one expiring in 6 days, one reminded (goes tomorrow), one kept.
    "/api/volumes/previous": () => {
      const now = Date.now() / 1000, day = 86400, kept = demoState.previousKept || {};
      const row = (name, app, current, at, reminded, reason) => ({ namespace: "lab", name, app, replaced_by: current, replaced_at: Math.round(at),
        expires_at: kept[name] ? null : Math.round(Math.max(at + 7 * day, reminded ? reminded + day : 0)), reminded_at: reminded ? Math.round(reminded) : null,
        kept: !!kept[name], reason, size: "20Gi", storage_class: "longhorn-r2", volume: `pvc-demo-${name}`, uid: `demo-${name}`,
        in_use: false, can_swap_back: true, managed: "", digest: `demo-${name}` });
      if (!("paperless-data-old" in kept)) kept["paperless-data-old"] = true;
      demoState.previousKept = kept;
      return { keep_days: demoState.keepDays ?? 7, volumes: [
        row("frigate-config", "frigate", "frigate-config-restore", now - day, null, "restored"),
        row("home-assistant-config", "home-assistant", "home-assistant-config-restore", now - 6.5 * day, now - 2 * 3600, "restored"),
        row("paperless-data-old", "paperless", "paperless-data", now - 20 * day, null, "not-started")] };
    },
    "/api/volumes/previous/keep": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      demoState.previousKept = { ...(demoState.previousKept || {}), [body.name]: !!body.keep };
      return { ok: true, name: body.name, kept: !!body.keep, detail: body.keep ? `${body.name} is kept until someone deletes it` : `${body.name} expires again, with a reminder the day before` };
    },
    "/api/volumes/previous/swap-back": (url, init) => ({ ok: true, detail: `Swapping back to ${JSON.parse(init?.body || "{}").name}`,
      operation: { id: "demo-swap-back", kind: "restore-swap", status: "queued" } }),
    "/api/volumes/previous/settings": (url, init) => {
      const days = +JSON.parse(init?.body || "{}").keep_days;
      demoState.keepDays = days;
      return { ok: true, keep_days: days, detail: days ? `Previous volumes are kept ${days} days` : "Previous volumes are kept until deleted" };
    },
  });
  const snaps = responses["/api/lh/snapshots"];
  for (const row of volumes) row.ready_snapshot_count = snaps.filter(s => s.ready).length;
  if (scenario === "incidents") {
    const volume = volumes.find(row => row.name === "pvc-demo-frigate");
    const current = snaps[1], keep = snaps[0];
    volume.ready_snapshot_count = 1;
    volume.snapshot_queue = {items: [{name: "previous-week", state: "Complete"},
      {name: current.name, created: current.created, state: "Removing"}], keep: keep.name};
    volume.snapshot_cleanup = {known: true, active: true, percent: 47, errors: []};
    const idle = responses["/api/lh/snapshot-progress"];
    responses["/api/lh/snapshot-progress"] = url => url.searchParams.get("volume") === volume.name
      ? {...volume.snapshot_cleanup, queue: volume.snapshot_queue} : idle;
    responses["/api/lh/snapshots"] = url => url.searchParams.get("volume") === volume.name
      ? [{...keep, volume: volume.name}, {...current, volume: volume.name, deleting: true}] : snaps;
  }
})(window.__homesteadDemo);
