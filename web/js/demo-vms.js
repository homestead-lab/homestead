/* The demo's answers for virtual machines: /api/vm/*, /api/vms*, /api/vm-disks/*, /api/vmimages.
   Loaded after demo.js (see there). */
(function (D) {
  if (!D) return;
  const { nodes, demoPlatform, demoVms, responses } = D;
  const vmDisks = [
    { namespace: "lab", name: "ubuntu-2404", pvc: "ubuntu-2404", phase: "Succeeded",
      progress: 100, capacity: "40Gi", storage_class: "longhorn-r2",
      access_modes: ["ReadWriteOnce"], message: "", in_use: false, used_by: [] },
    { namespace: "lab", name: "router-migration", pvc: "router-migration", phase: "ImportInProgress",
      progress: 63.4, capacity: "16Gi", storage_class: "longhorn-r2",
      access_modes: ["ReadWriteOnce"], message: "", in_use: false, used_by: [] },
  ];
  Object.assign(responses, {
    "/api/vm-disks": vmDisks,
    "/api/vm-disks/import-plan": url => {
      const namespace = url.searchParams.get("ns") || "lab";
      const name = url.searchParams.get("name") || "";
      const conflict = vmDisks.some(d => d.namespace === namespace && d.name === name);
      return { namespace, name, ready: !conflict,
        conflicts: conflict ? [{ kind: "DataVolume", name }] : [],
        message: conflict ? `${namespace}/${name} already exists; choose a new disk name` : "Ready to create a new CDI DataVolume and PVC" };
    },
    "/api/vm-disks/import": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      return { ok: true, namespace: body.namespace || "lab", name: body.name,
        pvc: body.name, size_gb: body.size_gb,
        message: `CDI import into ${body.namespace || "lab"}/${body.name} started` };
    },
    "/api/vm-disks/remove-plan": (url, init) => {
      const { namespace = "lab", name = "" } = JSON.parse(init?.body || "{}");
      const disk = vmDisks.find(d => d.namespace === namespace && d.name === name) || {};
      const finished = disk.phase === "Succeeded";
      return { namespace, name, uid: `demo-${name}`, phase: disk.phase, finished, capacity: disk.capacity, storage_class: disk.storage_class,
        blocking: window.__demoVmDiskBlocked ? ["An import is still working on it. Wait for it to end, then review this again: this kind of import can't be cancelled yet"] : [],
        goes: [`DataVolume ${name} (${disk.capacity}) and the data on it`, `Its claim ${name}`, `Volume pvc-${name}`], confirm: name,
        note: finished ? "This disk is finished: a VM can still be made from it with Create VM. Removing it deletes it for good. The source isn't touched."
          : "This removes the disk, its claim and what CDI made for it, along with the data copied so far. The source isn't touched." };
    },
    "/api/vm-disks/remove": (url, init) => {
      const { namespace = "lab", name = "" } = JSON.parse(init?.body || "{}");
      const at = vmDisks.findIndex(d => d.namespace === namespace && d.name === name);
      if (at >= 0) vmDisks.splice(at, 1);
      return { ok: true, namespace, name, message: `Removing disk ${name}`,
        operation: { id: "demo-disk-remove", kind: "vm-disk-remove", title: `Remove disk ${name}`, status: "running", progress: 3, message: "Removing the disk", href: "/vms/import" } };
    },
    "/api/vms/import-unraid/room": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      const needed = Math.round((body.disks || []).reduce((t, d) => t + Math.max(d.virtual / 2 ** 30 * 1.06, d.virtual / 2 ** 30 + 0.25), 0) * 10) / 10;
      const free = 412.6, sc = body.storage_class || "longhorn-r2";
      return needed > free
        ? { storage_class: sc, needed_gb: needed, free_gb: free, copies: 2, level: "bad", warnings: [],
            blockers: [`Not enough room on ${sc}: these disks need ${needed} GiB (${Math.round(needed * 20) / 10} GiB with its 2 copies), and it can still place ${free} GiB. Free some space, add a disk, or leave a disk out`] }
        : { storage_class: sc, needed_gb: needed, free_gb: free, copies: 2, level: "ok", blockers: [], warnings: [] };
    },
    "/api/vms/import-unraid": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      return { ok: true, operation: { id: "demo-uvm", kind: "unraid-vm-import", title: `Import ${body.vm} from ${body.source}`,
        status: "running", progress: 3, message: `Copying from ${body.source}`, href: "/vms/import" } };
    },
    "/api/vmimages": [],
    "/api/vms": demoVms,
    "/api/vm": url => {
      const v = demoVms.find(x => x.name === url.searchParams.get("name")) || demoVms[0];
      const unmade = v.status === "ErrorUnschedulable";
      return { ...v, node_selector: "", cloud_init: { user_data: `#cloud-config
hostname: ${v.name}
ssh_pwauth: true
`, network_data: "", source: "secret" },
        disks: v.disks.map(d => ({ ...d, made: !unmade || d.kind !== "disk", template: unmade && d.kind === "disk" ? "datavolume" : "",
          source: unmade && d.kind === "disk" ? { url: "ubuntu-26.04-minimal-cloudimg-amd64.img" } : {}, template_size: unmade ? "40Gi" : "" })),
        guest: { prettyName: v.os, kernelRelease: v.status === "Running" ? "6.8.0-45-generic" : "" },
        conditions: v.status === "Running" ? [{ type: "Ready", status: "True", reason: "", message: "" }, { type: "LiveMigratable", status: "True", reason: "", message: "" }]
          : [{ type: "Ready", status: "False", reason: v.problem ? "Unschedulable" : "", message: v.problem }],
        events: [{ type: "Normal", reason: "SuccessfulCreate", message: `Created virtual machine pod virt-launcher-${v.name}-x7k2p`, count: 1, last: new Date().toISOString() }],
        hardware: { cpu: { sockets: 1, cores: v.cores || 2, threads: 1, model: "host-model", dedicated: false, isolate_emulator: false },
          firmware: "bios", secure_boot: false, efi_persistent: false, tpm: "off", machine: "q35", hyperv: false, kvm_hidden: false,
          timezone: "", graphics: true, serial: true, tablet: false, rng: false, balloon: true, sound: false, hugepages: "",
          eviction: "LiveMigrate" } };
    },
    // The ISO library: two folders on the demo's shares, one ISO ready and in use.
    "/api/vm/isos": {
      folders: [{ share: "media", path: "isos" }, { share: "backups", path: "installers/windows" }],
      files: [{ share: "media", folder: "isos", name: "debian-13.1.0-amd64-netinst.iso", path: "isos/debian-13.1.0-amd64-netinst.iso",
          size: 783286272, volume: "iso-debian-13-1-0-amd64-netinst-3f2a9c1d", state: "ready" },
        { share: "media", folder: "isos", name: "ubuntu-24.04.3-live-server-amd64.iso", path: "isos/ubuntu-24.04.3-live-server-amd64.iso",
          size: 3213064192, volume: "iso-ubuntu-24-04-3-live-server-amd64-7b1e0a44", state: "copying" },
        { share: "backups", folder: "installers/windows", name: "Win11_24H2_EnglishInternational_x64.iso",
          path: "installers/windows/Win11_24H2_EnglishInternational_x64.iso", size: 5819484160, volume: "", state: "" },
        { share: "backups", folder: "installers/windows", name: "virtio-win-0.1.271.iso",
          path: "installers/windows/virtio-win-0.1.271.iso", size: 739246080, volume: "", state: "" }],
      problems: [],
      volumes: [{ name: "iso-debian-13-1-0-amd64-netinst-3f2a9c1d", namespace: "lab", file: "debian-13.1.0-amd64-netinst.iso",
          source: "media/isos/debian-13.1.0-amd64-netinst.iso", size: 783286272, state: "ready", problem: "", used_by: ["router"], rwx: true },
        { name: "iso-ubuntu-24-04-3-live-server-amd64-7b1e0a44", namespace: "lab", file: "ubuntu-24.04.3-live-server-amd64.iso",
          source: "media/isos/ubuntu-24.04.3-live-server-amd64.iso", size: 3213064192, state: "copying", problem: "", used_by: [], rwx: true },
        { name: "iso-alpine-3-20-3-x86-64-5c2d7e10", namespace: "lab", file: "alpine-3.20.3-x86_64.iso", source: "media/isos/alpine-3.20.3-x86_64.iso",
          size: 219152384, state: "ready", problem: "", used_by: [], rwx: true, unused_since: Math.floor(Date.now() / 1000) - 5 * 86400 }],
      keep_days: 7,
      shares: [{ name: "media", pvc: "share-media", sub_path: "" }, { name: "backups", pvc: "share-backups", sub_path: "" }] },
    "/api/vm/isos/browse": url => ({ share: url.searchParams.get("share"), path: url.searchParams.get("path") || "",
      folders: url.searchParams.get("path") ? [] : ["isos", "installers", "photos"], isos: url.searchParams.get("path") === "isos" ? 2 : 0 }),
    "/api/vm/isos/prepare": { ok: true, name: "iso-win11", detail: "Copying Win11_24H2_EnglishInternational_x64.iso into a volume. It can go in a CD-ROM drive once it is ready." },
    "/api/vm/isos/delete": { ok: true, detail: "The ISO's volume deleted; the file on the share is kept" },
    "/api/vm/isos/keep": { ok: true, keep_days: 7, detail: "ISO copies no VM uses are removed after 7 days" },
    "/api/vm/isos/folders": { ok: true, folders: [], detail: "ISO folders saved" },
    "/api/vm/power/preview": (url, init) => {
      const body = JSON.parse(init.body), v = demoVms.find(x => x.name === body.name) || demoVms[0];
      const guest = parseFloat(v.memory) || 4;
      const policy = v.run_strategy || "Halted";
      return {capacity_token:"demo-vm-power-review", capacity:{blocked:false, requires_confirmation:true,
        additional:1, pod_request_gb:guest, pod_memory_gb:guest + 0.25, pod_cpu_request_percent:20,
        placement:{pinned:null,preferred:null,resident:body.action === "unpause" ? v.node || "homestead-01" : null},
        vm:{action:body.action, guest_memory_gb:guest, request_is_lower_bound:body.action !== "unpause",
          policy_before:policy, policy_after:body.action === "start" && policy === "Halted" ? "Always" : policy},
        warnings:["Demo estimates only: launcher overhead, storage attachment and actual guest readiness need live checks."],
        candidates:[{name:v.node || "homestead-01", eligible:true, metrics_available:true, used_gb:10, capacity_gb:32,
          projected_gb:10 + guest + 0.25, projected_percent:Math.round((10 + guest + 0.25) / 32 * 100),
          reservations_known:true, reserved_gb:8, request_slots:1}]}};
    },
    "/api/vm/power": (url, init) => {
      const body=JSON.parse(init.body);
      if (!["start","restart","unpause"].includes(body.action)) return {ok:true,detail:`${body.name}: ${body.action} requested`};
      const operation={id:`demo-power-${Date.now()}`,kind:"vm-power",title:`${body.action} VM ${body.name}`,
        resource:{kind:"VirtualMachine",namespace:body.ns,name:body.name},href:"/vms",status:"running",progress:25,
        message:"KubeVirt accepted the request. Waiting for the VM instance to become ready.",
        started_at:new Date().toISOString(),cancellable:true,dismissible:false};
      (window.__demoOps ??=[]).unshift(operation);
      return {ok:true,detail:`Power request accepted for ${body.name}. Follow its job to see when it is ready.`,operation};
    },
    "/api/vm/edit": { ok: true, detail: "saved. No Restart request was sent." },
    "/api/vm/edit/preview": (url, init) => {
      const b = JSON.parse(init.body || "{}"), memory = parseFloat(b.memory) || 4;
      return {capacity_token:"demo-vm-edit", volumes:[], capacity:{blocked:false, blockers:[], requires_confirmation:true,
        additional:1, pod_request_gb:memory, pod_memory_gb:memory+0.25, pod_cpu_request_percent:20,
        warnings:["Template changes may take effect immediately through KubeVirt. Save sends no Restart request.", "If saving fails, inspect retained disks and Secrets before retrying."],
        candidates:[{name:"harvester-node1",eligible:true,metrics_available:true,used_gb:8,capacity_gb:32,projected_gb:8+memory+0.25,
          projected_percent:Math.round((8+memory+0.25)/32*100),reservations_known:true,reserved_gb:6,request_slots:1}],
        vm:{action:"edit", admission_needed:true, guest_memory_gb:memory, request_is_lower_bound:true,
          policy_before:"RerunOnFailure", policy_after:b.run_strategy || "RerunOnFailure"}}};
    },
    "/api/vm/delete": { ok: true, detail: "deleted. Its disks are kept." },
    "/api/vm/create-options": demoPlatform === "harvester"
      ? { harvester: true, cdi: true, distribution: "harvester", default_class: "longhorn-r2",
          storage_classes: ["harvester-longhorn", "longhorn-r2", "longhorn-r3"],
          storage_class_facts: { "harvester-longhorn": { replicas: "3" }, "longhorn-r2": { replicas: "2", default: true }, "longhorn-r3": { replicas: "3" } },
          images: [{ namespace: "default", name: "image-ubuntu", display: "ubuntu-24.04-server-cloudimg-amd64.img", size_gb: 3.5, storage_class: "longhorn-image-ubuntu" }],
          store: [{ id: "ubuntu-24.04", distro: "Ubuntu", name: "Ubuntu 24.04 LTS", variant: "Server", user: "ubuntu", min_gb: 10, kept: true, ready: true },
            { id: "ubuntu-24.04-minimal", distro: "Ubuntu", name: "Ubuntu 24.04 LTS", variant: "Minimal", user: "ubuntu", min_gb: 10, kept: false, ready: false },
            { id: "fedora", distro: "Fedora", name: "Fedora Cloud", variant: "Base", user: "fedora", min_gb: 10, kept: false, ready: false }],
          network_details: [{ name: "default/vlan1", type: "bridge", vlan: 1, bridge: "mgmt-br", kind: "L2VlanNetwork", lan: true }],
          vm_network_options: { harvester: true, cluster_networks: ["mgmt"] },
          subnets: [{ cidr: "192.0.2.0/24", name: "LAN", gateway: "192.0.2.1", dhcp_start: "192.0.2.100", dhcp_end: "192.0.2.199",
            free: ["192.0.2.60", "192.0.2.61", "192.0.2.62", "192.0.2.63", "192.0.2.64", "192.0.2.65"] }],
          networks: ["pod", "default/vlan1", "default/vlan20-iot"], nodes: ["harvester-node1", "harvester-node2", "harvester-node3"],
          cpu_models: ["Cascadelake-Server", "Skylake-Client-IBRS", "Skylake-Server"], kubevirt_gates: ["VMPersistentState"],
          isos: [{ name: "iso-debian-13-1-0-amd64-netinst-3f2a9c1d", file: "debian-13.1.0-amd64-netinst.iso" }],
          hardware_base: { cpu: { sockets: 1, cores: 1, threads: 1, model: "", dedicated: false, isolate_emulator: false }, firmware: "bios", secure_boot: false, efi_persistent: false, tpm: "off", machine: "", hyperv: false, kvm_hidden: false, timezone: "", graphics: true, serial: true, tablet: false, rng: false, balloon: true, sound: false, hugepages: "", eviction: "LiveMigrate" } }
      : { harvester: false, cdi: false, distribution: "k3s", default_class: "local-path", storage_classes: ["local-path"],
          storage_class_facts: { "local-path": { default: true } }, images: [], networks: ["pod"], nodes: ["node-1"],
          network_details: [], hardware_base: { cpu: { sockets: 1, cores: 1, threads: 1, model: "", dedicated: false, isolate_emulator: false }, firmware: "bios", secure_boot: false, efi_persistent: false, tpm: "off", machine: "", hyperv: false, kvm_hidden: false, timezone: "", graphics: true, serial: true, tablet: false, rng: false, balloon: true, sound: false, hugepages: "", eviction: "" },
          vm_network_options: { harvester: false, cluster_networks: [], multus: true, macvtap: true,
            interfaces: [{ name: "eth0", kind: "nic", master: "", nodes: ["node-1"], everywhere: true },
              { name: "cni0", kind: "bridge", master: "", nodes: ["node-1"], everywhere: true }] } },
    "/api/vm/create/preview": (url, init) => {
      const body=JSON.parse(init.body), memory=parseFloat(body.memory)||2;
      return {config:{...body,mac:body.mac||"52:54:00:12:34:56"},capacity_token:"demo-vm-create-review",
        volumes:body.disk_import ? [] : [{name:`${body.name}-disk`,size:`${body.disk_gb||20}Gi`,access_mode:"ReadWriteMany",volume_mode:"Block",storage_class:body.storage_class||"longhorn"}],
        capacity:{blocked:false,requires_confirmation:true,additional:1,pod_request_gb:memory,pod_memory_gb:memory+0.25,pod_cpu_request_percent:20,
          vm:{action:"create",guest_memory_gb:memory,request_is_lower_bound:true},
          warnings:["Demo: storage provisioning and image importer overhead need live checks. Partial resources are retained if creation stops."],
          candidates:[{name:"harvester-node1",eligible:true,metrics_available:true,used_gb:8,capacity_gb:32,projected_gb:8+memory+0.25,
            projected_percent:Math.round((8+memory+0.25)/32*100),reservations_known:true,reserved_gb:6,request_slots:1}]}};
    },
    "/api/vm/create": { ok: true, vm: "demo", datavolume: "demo-disk" },
    "/api/vm/store": (() => {
      const now = Math.floor(Date.now() / 1000), H = demoPlatform === "harvester";
      const row = (id, distro, name, variant, about, user, mb, extra = {}) => ({ id, distro, name, variant, about, user, min_gb: 10,
        available: true, arch: "amd64", size: mb * 1024 * 1024, kept: false, auto: false, versions: [], ready: !H ? true : false, update: false, ...extra });
      const here = (image, days, extra = {}) => ({ image, added: now - days * 86400, ready: true, failed: false, progress: 100, display: image, ...extra });
      return { harvester: H, arch: "amd64", note: H ? "" : "CDI fills each VM's disk straight from the publisher, so a new VM always starts from the newest build and there is nothing to keep.",
        own: H ? [{ image: "default/image-win", display: "win2022-eval.qcow2", ready: true, failed: false, progress: 100, size_gb: 11.2, created: now - 86400 * 40, from: "nas.local" }] : [],
        images: [
          row("ubuntu-24.04", "Ubuntu", "Ubuntu 24.04 LTS", "Server", "The standard server image", "ubuntu", 597,
            H ? { kept: true, auto: true, ready: true, update: true, versions: [here("default/image-7f3a2c", 3)] } : {}),
          row("ubuntu-24.04-minimal", "Ubuntu", "Ubuntu 24.04 LTS", "Minimal", "Smaller, with fewer packages and no manuals, for a server set up by hand", "ubuntu", 252),
          row("ubuntu-22.04", "Ubuntu", "Ubuntu 22.04 LTS", "Server", "The standard server image", "ubuntu", 701),
          row("debian-13", "Debian", "Debian 13 (trixie)", "Cloud", "A kernel slimmed for VMs - the usual choice", "debian", 325,
            H ? { kept: true, auto: true, versions: [{ image: "default/image-91bd0e", added: now, ready: false, failed: false, progress: 42 }] } : {}),
          row("debian-13-generic", "Debian", "Debian 13 (trixie)", "Generic", "The full kernel with every driver - for hardware passed through to the VM", "debian", 413),
          row("fedora", "Fedora", "Fedora Cloud", "Base", "The newest Fedora release's cloud image", "fedora", 541),
          row("rocky-10", "Rocky Linux", "Rocky Linux 10", "Base", "The standard cloud image", "rocky", 520),
          row("rocky-10-lvm", "Rocky Linux", "Rocky Linux 10", "LVM", "Its disk under LVM, to grow or split later", "rocky", 519),
          row("alpine", "Alpine", "Alpine Linux", "Cloud-init", "Tiny - musl and OpenRC rather than glibc and systemd", "alpine", 148)] };
    })(),
    "/api/vm/store/keep": { ok: true, detail: "Fedora Cloud is downloading as a Harvester image. It keeps itself up to date." },
    "/api/vm/store/refresh": { ok: true, updated: ["Ubuntu 24.04 LTS"], tidied: [] },
    "/api/vm/k3s-cluster/plan": (url, init) => {
      const cfg = JSON.parse(init.body || "{}"), count = (+cfg.servers || 1) + (+cfg.agents || 0);
      const memory = (parseFloat(cfg.memory) || 4) / (String(cfg.memory).endsWith("Mi") ? 1024 : 1);
      const upper = 8 + count * (memory + Math.max(0.25, memory * 0.05));
      const nodes = Array.from({length:count}, (_,i) => ({name:`${cfg.name}-${i < cfg.servers ? "server" : "agent"}-${i < cfg.servers ? i+1 : i-cfg.servers+1}`,
        role:i < cfg.servers ? "server" : "agent", address:cfg.addresses?.[i] || `192.0.2.${20+i}`, problem:""}));
      return {name:cfg.name, setup:cfg.setup, first:nodes[0].address, url:`http://${nodes[0].address}:8088`, ok:true, nodes,
        config:{...cfg,review_id:"demo-review",macs:Object.fromEntries(nodes.map((n,i)=>[n.name,`52:54:00:11:22:${String(i+10).padStart(2,"0")}`]))}, capacity_token:"demo-batch",
        capacity:{status:"fits",blocked:false,vm_count:count,warnings:["Snapshot only: placement is not reserved. Partial VMs, disks and Secrets are retained after failure.","Guest quorum does not guarantee independent physical hosts or storage."],
          nodes:[{name:"harvester-node1",baseline_gb:8,upper_gb:Math.round(upper*100)/100,upper_percent:Math.round(upper/32*100),metrics_available:true}],
          example:nodes.map(n=>({service:n.name,host:"harvester-node1"})),blockers:[],reasons:[]}};
    },
    "/api/vm/k3s-cluster": { ok: true, operation: { id: "op-k3s" } },
    "/api/vms/monitoring": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      const v = demoVms.find(x => x.ns === body.ns && x.name === body.name);
      const value = body.mode === "auto" ? "" : body.mode === "off" ? "off" : `${body.mode}:${body.port}${body.mode === "http" ? body.path || "/" : ""}`;
      if (v) v.monitoring = value;
      return { ok: true, detail: `${body.name} is ${value === "" ? "checked automatically" : value === "off" ? "not monitored" : `checked at ${value}`}` };
    },
    "/api/vms/logo": (url, init) => {
      const items = JSON.parse(init?.body || "{}").items || [];
      for (const item of items) {
        const v = demoVms.find(x => x.ns === item.ns && x.name === item.name);
        if (!v) continue;
        v.icon = item.icon || "";
        v.has_logo = !!item.icon;
        v.logo_os_set = !!item.os;
        if (item.os) v.os_logo = item.os;
      }
      return { ok: true, done: items.length, failed: [], detail: items.some(i => i.icon || i.os) ? "1 logo saved" : "back to its OS's logo" };
    },
  });
})(window.__homesteadDemo);
