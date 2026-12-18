/* The demo's answers for apps: /api/workloads*, /api/workload/*, containers, compose, deploy, the
   App Store, edit, image updates, Helm, logos, GitOps, namespaces, resources, the portal,
   schedules. Loaded after demo.js (see there). */
(function (D) {
  if (!D) return;
  const { DEMO_RELEASE, demoGitops, workloads, place, deployOptions, demoStartsAfter, demoManaged, demoStartsHint, responses, ago } = D;
  // Deploy's YAML for git (#920): a new app as its Deployment, Service and a
  // claim; a container added to an app as the patch. The secret is named only.
  function demoDeployYaml(body, app, container, joining) {
    const ns = body.namespace || "lab", image = body.image || "example/app:1";
    const env = "        env:\n        - name: ADMIN_PASSWORD\n          valueFrom:\n            secretKeyRef:\n" +
      `              name: ${app}-env\n              key: ${container}.ADMIN_PASSWORD`;
    const head = `apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: ${app}\n  namespace: ${ns}\n`;
    const claim = `apiVersion: v1\nkind: PersistentVolumeClaim\nmetadata:\n  name: ${container}-config\n  namespace: ${ns}\n` +
      `  labels:\n    homestead.io/managed: "true"\nspec:\n  accessModes:\n  - ReadWriteOnce\n  storageClassName: longhorn-r2\n` +
      "  resources:\n    requests:\n      storage: 5Gi\n";
    const secret = { name: `${app}-env`, keys: [`${container}.ADMIN_PASSWORD`] };
    // As the server says it: a non-root user the deploy names is sure, root none; one only the
    // image would name is a "may". A LAN address is sure.
    const fresh = (body.volumes || []).some(v => v.type === "pvc" && v.create && v.path && !v.read_only);
    const user = body.run_as_user === "" || body.run_as_user == null ? null : Number(body.run_as_user);
    const owner = fresh && !body.privileged && !(body.env || {}).PUID && user !== 0;
    const deploy_adds = joining ? [] : [...(owner ? [{ what: "a volume-owner init container", certain: user !== null }] : []),
      ...(body.network_mode === "lan" ? [{ what: "a LAN network attachment", certain: true }] : [])];
    if (joining) return { yaml_file: `${app}-patch.yaml`, secret, deploy_adds, yaml: `${head}  annotations:\n    homestead.io/env-secret: ${app}-env\n` +
      `spec:\n  template:\n    spec:\n      containers:\n      - name: ${container}\n        image: ${image}\n${env}\n---\n${claim}` };
    return { yaml_file: `${app}.yaml`, secret, deploy_adds, yaml: `${head}  labels:\n    app: ${app}\n    homestead.io/managed: "true"\n` +
      `  annotations:\n    homestead.io/env-secret: ${app}-env\nspec:\n  replicas: 1\n  selector:\n    matchLabels:\n      app: ${app}\n` +
      `  template:\n    metadata:\n      labels:\n        app: ${app}\n    spec:\n      containers:\n      - name: ${container}\n` +
      `        image: ${image}\n${env}\n---\napiVersion: v1\nkind: Service\nmetadata:\n  name: ${app}\n  namespace: ${ns}\n` +
      `spec:\n  type: LoadBalancer\n  selector:\n    app: ${app}\n  ports:\n  - name: p8080-tcp\n    port: 8080\n    targetPort: 8080\n` +
      `    protocol: TCP\n---\n${claim}` };
  }

  let portalLinks = [
    { id: "demo0", title: "Home Assistant", url: "http://192.0.2.215:8123", section: "Home", icon: "workload:lab/home-assistant", note: "", shown: { kind: "letter" } },
    { id: "demo1", title: "Frigate", url: "http://192.0.2.214:5000", section: "Home", icon: "workload:lab/frigate", note: "cameras", shown: { kind: "letter" } },
    { id: "demo2", title: "Gateway", url: "https://192.0.2.1", section: "Network", icon: "builtin:router", note: "UniFi gateway", shown: { kind: "builtin", src: "router" } },
    { id: "demo3", title: "Core switch", url: "http://192.0.2.2", section: "Network", icon: "builtin:switch", note: "", shown: { kind: "builtin", src: "switch" } },
    { id: "demo4", title: "Office AP", url: "http://192.0.2.3", section: "Network", icon: "builtin:wifi", note: "", shown: { kind: "builtin", src: "wifi" } },
    { id: "demo5", title: "NAS-01", url: "http://192.0.2.10", section: "Storage", icon: "builtin:nas", note: "Unraid", shown: { kind: "builtin", src: "nas" } },
  ];
  // A logo the demo can show without fetching anything: the app's initial on a colour.
  // base64, as an older Homestead sent a picture inside a row: a saved demo logo stays drawn.
  const demoLogo = (letter, hue) => `data:image/svg+xml;base64,${btoa(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="hsl(${hue} 52% 42%)"/><text x="32" y="43" font-family="sans-serif" font-size="30" font-weight="700" fill="#fff" text-anchor="middle">${letter}</text></svg>`)}`;
  const demoLogoCatalogue = () => workloads.filter(w => !w.platform && (w.images || [])[0]).flatMap((w, i) => [
    { name: w.name.replace(/(^|-)([a-z])/g, (_, dash, c) => (dash ? " " : "") + c.toUpperCase()), icon: demoLogo(w.name[0].toUpperCase(), (i * 47) % 360), repo: w.images[0], key: `${w.name}|${w.images[0]}` },
    { name: `${w.name}-alt`, icon: demoLogo(w.name[0].toUpperCase(), (i * 47 + 180) % 360), repo: `example/${w.name}-alt`, key: `${w.name}-alt|example` }]);
  // Reconcile now (#742): when each Flux object was last asked to apply.
  const demoReconciled = {};
  // The edit as YAML for git (#735): the demo shows the containers' image and memory as sent.
  const demoEditYaml = body => body.workload_name && body.workload_name !== body.name ? "" : [
    "apiVersion: apps/v1", "kind: Deployment", "metadata:", `  name: ${body.name}`, `  namespace: ${body.ns || "lab"}`,
    "spec:", "  template:", "    spec:", "      containers:",
    ...(body.containers || []).flatMap(c => [`      - name: ${c.name || c.original_name}`,
      ...(c.image ? [`        image: ${c.image}`] : []),
      ...(c.memory ? ["        resources:", "          requests:", `            memory: ${c.memory}`] : [])])].join("\n");
  // The server's default feed, so the App Store's notice reads as it does on a cluster.
  const demoStoreSource = { url: "https://raw.githubusercontent.com/Squidly271/AppFeed/master/applicationFeed.json", default: true };
  const demoApp = { name: "Frigate", repo: "ghcr.io/blakeblackshear/frigate:stable", icon: "", cat: "HomeAutomation",
    desc: "Network video recorder with local AI object detection.", downloads: 24800000, stars: 42000,
    trending: 7.8, top_trending: 5.4, top_performing: 7.8, first_seen: 1640995200,
    maintainer: "blakeblackshear", official: true, categories: ["HomeAutomation", "Security"],
    spotlight: { date: 1785556800, month: "Aug 2026", reason: "Local AI object detection for every camera.", who: "Homestead demo" },
    deploy: {
      name: "frigate", image: "ghcr.io/blakeblackshear/frigate:stable", icon: "",
      ports: [{ container: 8971, host: 8971, expose: true, protocol: "TCP" },
              { container: 8555, host: 8555, expose: true, protocol: "TCP" },
              { container: 8555, host: 8555, expose: true, protocol: "UDP" }],
      env: { FRIGATE_RTSP_PASSWORD: "change-me", LIBVA_DRIVER_NAME: "iHD" },
      env_meta: [{ key: "FRIGATE_RTSP_PASSWORD", label: "Frigate RTSP password", required: true, masked: true }],
      volumes: [{ path: "/config", source: "frigate-data", type: "pvc", create: true, size_gb: 5,
        access_mode: "ReadWriteOnce", label: "Config path", required: true, template_source: "/mnt/user/appdata/frigate" },
        { path: "/media/frigate", source: "frigate-data2", type: "pvc", create: true, size_gb: 5,
          access_mode: "ReadWriteOnce", label: "Media path", required: true, template_source: "/mnt/user/Media/frigate" }],
      template_devices: [{ host_path: "/dev/bus/usb", container_path: "/dev/bus/usb", label: "Coral TPU" },
                         { host_path: "/dev/dri/renderD128", container_path: "/dev/dri/renderD128", label: "iGPU" }],
      app_profile: { family: "frigate", level: "guided", label: "Hardware review", notes: [
        "Imported device paths match the reusable Coral TPU and iGPU hardware features.",
        "Choose existing storage for retained recordings or create a suitably sized Longhorn claim.",
      ], dependencies: [] },
    } };
  const demoGitLines = after => `metadata:\n  annotations:\n    homestead.io/starts-after: ${JSON.stringify(JSON.stringify({ after, on_timeout: "start", timeout: 300 }))}\n`
    + "spec:\n  template:\n    spec:\n      initContainers:   # first, before any others\n        - name: homestead-start-gate\n"
    + `          image: "ghcr.io/homestead-lab/homestead:${DEMO_RELEASE}"\n`
    + `          env: [{"name": "HS_AFTER", "value": "${after.map(a => `${a.service}.${a.ns}.svc:${a.port}`).join(" ")}"}, …]\n`;
  // The stopped apps a start of ns/name would wait for, as the server's start plan says.
  const demoWaitsFor = (ns, name) => (demoStartsAfter[`${ns}/${name}`] || []).filter(app => !workloads.find(w => w.ns === "lab" && w.name === app)?.desired);
  Object.assign(responses, {
    // A logo is kept as it is in the demo; nothing is fetched (core-privileges.js logoReady).
    "/api/logo-fit/keep": (url, init) => ({ icon: JSON.parse(init?.body || "{}").url || "" }),
    "/api/namespaces": ["default", "lab", "monitoring"],
    "/api/namespaces/manage": { default: "lab", system_hidden: 31, namespaces: [
      { name: "default", created: "2026-01-04T10:00:00Z", protected: "Kubernetes' own default namespace", deployments: 0, statefulsets: 0, volumes: 0, vms: 0, empty: true },
      { name: "lab", created: "2026-01-04T10:20:00Z", protected: "new workloads go here by default", deployments: 12, statefulsets: 0, volumes: 11, vms: 1, empty: false },
      { name: "monitoring", created: "2026-03-11T08:00:00Z", homestead: true, protected: "", deployments: 0, statefulsets: 0, volumes: 0, vms: 0, empty: true }] },
    "/api/deploy/options": deployOptions,
    "/api/appstore": url => (url.searchParams.get("q") || !["", "home"].includes(url.searchParams.get("sort") || "")
      ? { total: 1, apps: [demoApp], sort: url.searchParams.get("sort") || "search", spotlight: null, source: demoStoreSource }
      : { total: 1, sort: "home", sections: { spotlight: [demoApp], recent: [demoApp], trending: [demoApp], popular: [demoApp] }, source: demoStoreSource }),
    "/api/appstore/app": () => Object.assign({}, demoApp, {
      overview: ["Frigate is a complete, local network video recorder with realtime AI object detection for IP cameras.", "",
        "Uses OpenCV and TensorFlow to detect people, cars and more, locally.", "Integrates with Home Assistant."].join("\n"),
      links: { project: "https://frigate.video", support: "https://github.com/blakeblackshear/frigate/discussions",
        registry: "https://github.com/blakeblackshear/frigate/pkgs/container/frigate" },
      screenshots: [], comment: "", requires: "", license: "MIT" }),
    "/api/preview": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      const joining = body.target_mode === "existing";
      const workloadName = body.workload_name || body.name;
      const containerName = body.container_name || body.name;
      // Placement chosen in Deploy (#844), as the server writes it: a preferred
      // host, and a pod (anti-)affinity term for each rule.
      const place = joining ? {} : body.placement || {}, host = joining ? "" : body.node || "";
      const term = (mode, app) => {
        const rule = { labelSelector: { matchLabels: { app: app.name } }, namespaces: [app.ns || body.namespace], topologyKey: "kubernetes.io/hostname" };
        return mode === "require" ? ["requiredDuringSchedulingIgnoredDuringExecution", rule] : ["preferredDuringSchedulingIgnoredDuringExecution", { weight: 100, podAffinityTerm: rule }];
      };
      const affinity = {};
      const add = (kind, mode, app) => { const [slot, item] = term(mode, app); ((affinity[kind] ||= {})[slot] ||= []).push(item); };
      if (place.spread) add("podAntiAffinity", place.spread, { name: workloadName });
      (place.with || []).forEach(row => add("podAffinity", row.mode, row));
      (place.apart || []).forEach(row => add("podAntiAffinity", row.mode, row));
      if (host) affinity.nodeAffinity = { preferredDuringSchedulingIgnoredDuringExecution: [{ weight: 100,
        preference: { matchExpressions: [{ key: "kubernetes.io/hostname", operator: "In", values: [host] }] } }] };
      const candidate = name => ({ name, eligible: true, metrics_available: true, used_gb: 6,
        projected_gb: 6.5, capacity_gb: 16, projected_percent: 40.6, reservations_known: true, reserved_gb: 4, request_slots: 1 });
      return { deployment: { apiVersion: "apps/v1", kind: "Deployment",
          metadata: { name: joining ? body.target_workload : workloadName, namespace: body.namespace },
          spec: { template: { spec: { containers: [{ name: containerName, image: body.image }],
            ...(Object.keys(affinity).length ? { affinity } : {}),
            ...(!joining && ["critical", "low"].includes(body.priority) ? { priorityClassName: "homestead-" + body.priority } : {}) } } } },
        service: null, capacity: { additional: 1, pod_request_gb: 0.25, pod_memory_gb: 0.5,
          pod_cpu_request_percent: 10, blocked: false, requires_confirmation: joining,
          ...(joining ? { rollout: { strategy: "Recreate", replicas: 1, ownership_known: true, owned_pods: ["demo-pod"], release_request_gb: 0.25 } } : {}),
          ...(host ? { placement: { pinned: null, preferred: host, resident: null } } : {}),
          warnings: joining ? ["Recreate stops old pods before replacements start; every container will be unavailable during the restart"] : [],
          candidates: [...new Set(["harvester-node1", ...(host ? [host] : [])])].map(candidate) },
        capacity_token: "demo-review", impact: { mode: joining ? "existing" : "new", workload: joining ? body.target_workload : workloadName,
          message: joining ? "Saving updates the Deployment template and restarts every container in its pods." : "Creates a new independently managed Deployment." },
        // YAML for git (#920), as the server writes it: a new app whole, or the patch that adds a container.
        ...demoDeployYaml(body, joining ? body.target_workload : workloadName, containerName, joining) };
    },
    "/api/images": () => ({ distinct: 6, protected: 5, retained: 5, complete: true, scanning: [],
      node_names: ["harvester-node1", "harvester-node2", "harvester-node3"],
      nodes: [{ node: "harvester-node1", total_gb: 14.2, count: 38, scanned_at: Date.now() / 1000 - 240 },
        { node: "harvester-node2", total_gb: 11.9, count: 31, scanned_at: Date.now() / 1000 - 240 },
        { node: "harvester-node3", total_gb: 9.4, count: 27, scanned_at: Date.now() / 1000 - 250 }],
      pulls: [{ name: "homestead-pull-frigate-3f9a1c2e", image: "ghcr.io/blakeblackshear/frigate:0.18.0-rc1",
        desired: 3, ready: 1, complete: false }],
      pulls_finished: [],
      images: [
        { name: "ghcr.io/blakeblackshear/frigate:stable", names: [], digest: "sha256:" + "a".repeat(64),
          size_mb: 2480, nodes: ["harvester-node2"], system: false, protected: true,
          retained_by: [{ reason: "active", kind: "Pod", why: "running", label: "running", detail: "A running container uses it.",
            namespace: "lab", workload: "frigate", container: "frigate" }] },
        { name: "ghcr.io/home-assistant/home-assistant:stable", names: [], digest: "sha256:" + "b".repeat(64),
          size_mb: 1720, nodes: ["harvester-node1", "harvester-node3"], system: false, protected: true,
          retained_by: [{ reason: "rollback", kind: "Deployment", why: "rollback", label: "roll back",
            detail: "Kept so Roll back can return to it.", namespace: "lab", workload: "home-assistant", container: "home-assistant" }] },
        // A container scaled to zero still starts from its image.
        { name: "ghcr.io/esphome/esphome:2025.9.0", names: [], digest: "sha256:" + "e".repeat(64),
          size_mb: 612, nodes: ["harvester-node1"], system: false, protected: true,
          retained_by: [{ reason: "stopped", kind: "Deployment", why: "scaled-to-zero", label: "scaled to zero",
            detail: "The app is scaled to zero and starts from it.", namespace: "lab", workload: "esphome", container: "esphome" }] },
        // A paused Job, a VM template and a disk import keep images too; each says which.
        { name: "registry.example.com/tools/db-migrate:4", names: [], digest: "sha256:" + "d".repeat(64),
          size_mb: 188, nodes: ["harvester-node2"], system: false, protected: true,
          retained_by: [{ reason: "stopped", kind: "Job", why: "job-paused", label: "Job paused",
            detail: "A suspended Job starts from it when it is resumed.", namespace: "lab", workload: "db-migrate", container: "migrate" }] },
        { name: "quay.io/containerdisks/fedora:41", names: [], digest: "sha256:" + "f".repeat(64),
          size_mb: 520, nodes: ["harvester-node1", "harvester-node3"], system: false, protected: true,
          retained_by: [{ reason: "stopped", kind: "VirtualMachineTemplateVersion", why: "vm-template", label: "VM template",
              detail: "A VM template starts new machines from it.", namespace: "lab", workload: "fedora-template-v1", container: "rootdisk" },
            { reason: "stopped", kind: "DataVolume", why: "disk-import", label: "disk import",
              detail: "A disk import pulls it through the host's container runtime.", namespace: "lab", workload: "fedora-root", container: "registry" }] },
        { name: "docker.io/library/redis:7.2", names: [], digest: "sha256:" + "c".repeat(64),
          size_mb: 41, nodes: ["harvester-node1", "harvester-node2", "harvester-node3"],
          system: false, protected: false, retained_by: [] }] }),
    // Unused images: redis above, nothing keeps it (homestead_image_cleanup).
    "/api/images/cleanup-auto": { auto: true, after_days: 14, every_seconds: 3600,
      last: { at: Math.floor(Date.now() / 1000) - 2400, after_days: 14, removed: 2, freed_mb: 1384, names: [], skipped: [] } },
    "/api/images/cleanup-unused/preview": () => ({ count: 1, freed_mb: 123, complete: true, token: "demo",
      hosts: ["harvester-node1", "harvester-node2", "harvester-node3"],
      images: [{ digest: "sha256:" + "c".repeat(64), name: "docker.io/library/redis:7.2", size_mb: 41,
        nodes: ["harvester-node1", "harvester-node2", "harvester-node3"], unused_since: Math.floor(Date.now() / 1000) - 9 * 86400 }] }),
    "/api/images/cleanup-unused": { ok: true, removed: 1, skipped: [], freed_mb: 123, detail: "Cleaning 1 unused image from 3 hosts" },
    // Harvester's VM images: kept once, copied to the nodes their disks run on.
    "/api/images/vm": { harvester: true, note: "", images: [
      { name: "image-4f2a1c", namespace: "lab", display: "noble-server-cloudimg-amd64.img", source: "cloud-images.ubuntu.com",
        size_mb: 598.2, virtual_size_gb: 3.5, state: "ready", progress: 100, message: "", storage_class: "longhorn-image-4f2a1c",
        nodes: ["harvester-node1", "harvester-node2"], copies: 2, disks: ["lab/pihole-disk", "lab/k3s-lab-server-1-disk"],
        used_by: ["lab/pihole", "lab/k3s-lab-server-1"], deleting: false },
      { name: "image-9b07e3", namespace: "lab", display: "debian-12-genericcloud-amd64.qcow2", source: "cloud.debian.org",
        size_mb: 412.7, virtual_size_gb: 2, state: "ready", progress: 100, message: "", storage_class: "longhorn-image-9b07e3",
        nodes: ["harvester-node3"], copies: 1, disks: [], used_by: [], deleting: false },
      { name: "image-c1d8e0", namespace: "lab", display: "haos_ova-16.2.qcow2", source: "github.com",
        size_mb: 0, virtual_size_gb: 0, state: "downloading", progress: 42, message: "", storage_class: "",
        nodes: [], copies: 0, disks: [], used_by: [], deleting: false }] },
    "/api/images/vm/delete": { ok: true, detail: "debian-12-genericcloud-amd64.qcow2 is being deleted, with its copies on 1 node" },
    "/api/images/prepull": { ok: true, daemonset: "homestead-pull-redis-7b0d4e19",
      nodes: ["harvester-node1", "harvester-node3"], skipped: ["harvester-node2"],
      message: "Downloading onto 2 hosts. Skipped harvester-node2 (cordoned or not ready)" },
    "/api/images/prepull/stop": { ok: true, message: "Pre-pull homestead-pull-frigate-3f9a1c2e stopped" },
    "/api/images/scan": { ok: true, nodes: ["harvester-node1", "harvester-node2", "harvester-node3"], detail: "asking containerd on 3 nodes for every image" },
    "/api/images/forget-rollback": { ok: true, detail: "home-assistant no longer keeps its previous image, so it can be cleaned up now" },
    "/api/compose/preview": () => ({ capacity_token: "demo-compose-review", capacity: {
      status: "fits", blocked: false, requires_confirmation: true, pods: 3,
      services: ["broker", "db", "webserver"].map(name => ({ name, replicas: 1, pod_request_gb: 0.25, pod_memory_gb: 0.5, pod_cpu_request_percent: 10 })),
      nodes: [], example: [], warnings: ["Demo batch preview; no workloads are created."], reasons: []
    } }),
    "/api/compose/parse": () => ({ ok: true, project: "paperless", errors: [], warnings: [],
      variables: { used: ["DB_PASSWORD"], missing: [] }, order: ["broker", "db", "webserver"],
      services: [
        { name: "broker", source_name: "broker", line: 4, image: "docker.io/library/redis:7", errors: [], warnings: [],
          notes: [{ line: 4, message: "webserver reaches it by name, so it gets an address inside the cluster on port 6379, its usual port" }],
          summary: { ports: ["6379→6379/tcp"], lan: false, network: "internal", env: 0, hardware: [], command: "",
            volumes: [{ path: "/data", kind: "new-rwo", source: "redisdata", template_source: "" }] },
          config: { name: "broker", workload_name: "broker", container_name: "broker", image: "docker.io/library/redis:7",
            namespace: "lab", replicas: 1, cpu: "50m", memory: "128Mi", network_mode: "internal", vip_mode: "shared",
            ports: [{ container: 6379, host: 6379, protocol: "TCP", expose: true }], env: {}, hardware: [], template_devices: [],
            volumes: [{ path: "/data", source: "redisdata", kind: "new-rwo", type: "pvc", create: true, size_gb: 5, access_mode: "ReadWriteOnce" }] } },
        { name: "db", source_name: "db", line: 9, image: "docker.io/library/postgres:16", errors: [], warnings: [],
          notes: [{ line: 9, message: "webserver reaches it by name, so it gets an address inside the cluster on port 5432, its usual port" }],
          summary: { ports: ["5432→5432/tcp"], lan: false, network: "internal", env: 3, hardware: [], command: "",
            volumes: [{ path: "/var/lib/postgresql/data", kind: "new-rwo", source: "pgdata", template_source: "" }] },
          config: { name: "db", workload_name: "db", container_name: "db", image: "docker.io/library/postgres:16",
            namespace: "lab", replicas: 1, cpu: "50m", memory: "128Mi", network_mode: "internal", vip_mode: "shared",
            ports: [{ container: 5432, host: 5432, protocol: "TCP", expose: true }], hardware: [], template_devices: [],
            env: { POSTGRES_DB: "paperless", POSTGRES_USER: "paperless", POSTGRES_PASSWORD: "paperless" },
            volumes: [{ path: "/var/lib/postgresql/data", source: "pgdata", kind: "new-rwo", type: "pvc", create: true, size_gb: 5, access_mode: "ReadWriteOnce" }] } },
        { name: "webserver", source_name: "webserver", line: 18, image: "ghcr.io/paperless-ngx/paperless-ngx:latest", errors: [],
          warnings: [{ line: 26, message: "set TZ in environment (for example TZ: Europe/London) for the local time zone" }],
          notes: [{ line: 27, message: "./consume becomes the new volume webserver-consume. Its current contents are not copied. Import › Container source can bring them across" }],
          summary: { ports: ["8000→8000/tcp"], lan: true, network: "loadbalancer", env: 3, hardware: [], command: "",
            volumes: [{ path: "/usr/src/paperless/data", kind: "new-rwo", source: "data", template_source: "" },
              { path: "/usr/src/paperless/consume", kind: "new-rwo", source: "webserver-consume", template_source: "./consume" }] },
          config: { name: "webserver", workload_name: "webserver", container_name: "webserver",
            image: "ghcr.io/paperless-ngx/paperless-ngx:latest", namespace: "lab", replicas: 1, cpu: "50m", memory: "128Mi",
            network_mode: "loadbalancer", vip_mode: "shared", hardware: [], template_devices: [],
            ports: [{ container: 8000, host: 8000, protocol: "TCP", expose: true }],
            env: { PAPERLESS_REDIS: "redis://broker:6379", PAPERLESS_DBHOST: "db", USERMAP_UID: "1000" },
            volumes: [{ path: "/usr/src/paperless/data", source: "data", kind: "new-rwo", type: "pvc", create: true, size_gb: 5, access_mode: "ReadWriteOnce" },
              { path: "/usr/src/paperless/consume", source: "webserver-consume", kind: "new-rwo", type: "pvc", create: true, size_gb: 5,
                access_mode: "ReadWriteOnce", template_source: "./consume", template_origin: "Compose" }],
            app_profile: { label: "Imported from Docker Compose", level: "review", intent: "compose",
              notes: ["./consume becomes the new volume webserver-consume. Its current contents are not copied. Import › Container source can bring them across"] } } }] }),
    "/api/compose/apply": { ok: true, created: ["broker", "db", "webserver"] },
    // Every namespace's CronJobs (#739): one app backup failing every night.
    "/api/schedules": [
      { name: "nightly-db-dump", ns: "lab", schedule: "0 3 * * *", time_zone: "Etc/UTC", image: "docker.io/library/postgres:16",
        command: "pg_dumpall -h db -U paperless > /backup/all.sql", last: "2026-09-22T03:00:04Z", suspend: false, active: 0,
        managed: true, managed_by: "", generation: 3, owner: "homestead", runnable: true, editable: true,
        result: "ok", result_at: "2026-09-22T03:01:12Z", result_reason: "", last_success: "2026-09-22T03:01:12Z",
        missed: false, next_run: "", claims: ["db-backup"] },
      { name: "prune-recordings-older-than-thirty-days", ns: "lab", schedule: "*/30 * * * *",
        image: "ghcr.io/example/long-image-name-for-cleanup-tasks:2026.09.1", command: "find /media -mtime +30 -delete",
        last: "2026-09-22T13:30:00Z", suspend: true, active: 0, managed: true, managed_by: "", generation: 7,
        owner: "homestead", runnable: true, editable: true, result: "ok", result_at: "2026-09-22T13:30:20Z",
        result_reason: "", last_success: "2026-09-22T13:30:20Z", missed: false, next_run: "", claims: [] },
      { name: "restic-backup", ns: "lab", schedule: "15 2 * * *", time_zone: "Etc/UTC", image: "docker.io/restic/restic:0.17.3",
        command: "restic backup /data", last: "2026-09-22T02:15:02Z", suspend: false, active: 0,
        managed: false, managed_by: "Helm", generation: 1, owner: "", runnable: true, editable: false,
        result: "ok", result_at: "2026-09-22T02:19:40Z", result_reason: "", last_success: "2026-09-22T02:19:40Z",
        missed: false, next_run: "", claims: ["restic-cache"] },
      // Other namespaces: health only - no image, command or volumes.
      { name: "backup-photos", ns: "media", schedule: "30 2 * * *", time_zone: "Europe/London",
        last: "2026-09-22T01:30:00Z", created: "2026-03-02T10:00:00Z", suspend: false, active: 0,
        managed: false, managed_by: "", owner: "", runnable: false, editable: false,
        result: "failed", result_at: "2026-09-22T01:34:51Z", result_reason: "BackoffLimitExceeded",
        last_success: "2026-09-19T01:31:07Z", missed: false, next_run: "" },
      // Due at 04:00 and never started (#919): its State says "did not run".
      { name: "frigate-export", ns: "lab", schedule: "0 4 * * *", time_zone: "Etc/UTC", image: "docker.io/library/alpine:3.20",
        command: "tar czf /config/export.tgz /config/db", last: "2026-09-21T04:00:02Z", suspend: false, active: 0,
        managed: true, managed_by: "", generation: 2, owner: "homestead", runnable: true, editable: true,
        result: "ok", result_at: "2026-09-21T04:00:40Z", result_reason: "", last_success: "2026-09-21T04:00:40Z",
        missed: true, next_run: "", claims: ["frigate-config"] },
      // The CronJob Longhorn keeps for its nightly backup: System on Schedules, and This week lists it once, as the backup.
      { name: "nightly-backup", ns: "longhorn-system", schedule: "0 2 * * *", last: "2026-09-22T02:00:00Z", created: "2026-03-01T10:00:00Z",
        suspend: false, active: 0, managed: false, managed_by: "", owner: "longhorn", runnable: false, editable: false,
        result: "ok", result_at: "2026-09-22T02:06:10Z", result_reason: "", last_success: "2026-09-22T02:06:10Z", missed: false, next_run: "" },
      { name: "export-config", ns: "automation", schedule: "45 3 * * *", time_zone: "Europe/London",
        last: "2026-09-22T02:45:00Z", created: "2026-04-11T09:00:00Z", suspend: false, active: 0,
        managed: false, managed_by: "", owner: "flux", runnable: false, editable: false,
        result: "ok", result_at: "2026-09-22T02:45:31Z", result_reason: "", last_success: "2026-09-22T02:45:31Z",
        missed: false, next_run: "" }],
    "/api/image-updates/progress": { ns: "lab", name: "plex", uid: "demo-rollout", phase: "progressing", desired: 1,
      replicas: 1, updated: 1, ready: 0, available: 0, unavailable: 1, generation: 4,
      observed_generation: 4, problems: [], can_rollback: true,
      pull: { state: "pulling", image: "ghcr.io/hotio/plex:latest", node: "harvester-node1",
        seconds: 135, pod: "plex-5cc965d5f7-d7x7b" },
      pods: [{ name: "plex-5cc965d5f7-d7x7b", phase: "Pending", node: "harvester-node1",
        waiting: [{ container: "plex", reason: "ContainerCreating", message: "" }],
        pull: { state: "pulling", image: "ghcr.io/hotio/plex:latest", seconds: 135 } }],
      images: { plex: "ghcr.io/hotio/plex:latest" } },
    "/api/workloads": workloads,
    // Starting a StatefulSet's stuck pod elsewhere (#441): a ready review, then a job that walks the real stages.
    // A blocked review: ?set-restart=blocked, or window.__demoSetRestartBlocked (the dialog audit).
    "/api/statefulset/restart-elsewhere/plan": url => {
      const q = url.searchParams, since = Math.floor(Date.now() / 1000) - 1800;
      if (window.__demoSetRestartBlocked || new URLSearchParams(location.search).get("set-restart") === "blocked")
        return { ready: false, blockers: [
          `data-${q.get("name")}-0: its volume pvc-demo-set-data has no healthy copy on another host.`,
          `${q.get("name")}-0: volume logs is hostPath, which Homestead can't check`] };
      return { ready: true, blockers: [], node: q.get("node"), down_since: new Date((since - 60) * 1000).toISOString(), down_seconds: 1860,
        last_heard: new Date(since * 1000).toISOString(), set: { ns: q.get("ns"), name: q.get("name"), wait_mode: true },
        pods: [{ name: `${q.get("name")}-0`, uid: "demo-pod-uid", terminating: false }],
        volumes: [{ pvc: `data-${q.get("name")}-0`, volume: "pvc-demo-set-data", copy_on: "harvester-node1" }], review_token: "demo-set-restart" };
    },
    "/api/statefulset/restart-elsewhere": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      const note = `; Kubernetes can take about 6 minutes to release the volume from ${body.node}`;
      const op = { id: "demo-set-restart-" + Date.now(), kind: "set-restart", title: `Start ${body.name} on another host`, status: "running",
        progress: 10, message: `${body.name}-0: deleted${note}`, started_at: new Date().toISOString(), finished_at: "",
        href: "/nodes", resource: { kind: "StatefulSet", name: body.name, namespace: body.ns } };
      (window.__demoOps ??= responses["/api/operations"]()).unshift(op);
      [[40, "scheduled on harvester-node1"], [70, `attaching volume${note}`]].forEach(([progress, message], i) =>
        setTimeout(() => Object.assign(op, { progress, message: `${body.name}-0: ${message}` }), (i + 1) * 2500));
      setTimeout(() => Object.assign(op, { status: "succeeded", progress: 100, finished_at: new Date().toISOString(),
        message: `Ready on another host: ${body.name}-0 on harvester-node1` }), 7500);
      return op;
    },
    // Starting a stopped app that only just fits: one host near its memory
    // warning, one ruled out by placement.
    "/api/workloads/start-plan": url => ({ namespace: url.searchParams.get("ns"), name: url.searchParams.get("name"),
      current: 0, requested: 1, additional: 1, pod_memory_gb: 1.5, pod_request_gb: 0.5, pod_cpu_request_percent: 25,
      reservations_known: true, resource_slots: 3, topology_status: "not-needed", unbounded: [], warning_percent: 88,
      warnings: ["projected RAM reaches 91% (warning at 88%)"], requires_confirmation: true, blocked: false,
      waits_for: demoWaitsFor(url.searchParams.get("ns"), url.searchParams.get("name")),
      candidates: [
        { name: "harvester-node1", eligible: true, reasons: [], used_gb: 12.6, capacity_gb: 15.6, projected_gb: 14.2, projected_percent: 91,
          metrics_available: true, warnings: ["projected RAM reaches 91% (warning at 88%)"], reservations_known: true,
          reserved_gb: 9.8, allocatable_gb: 15.1, reserved_cpu_percent: 42, request_slots: 2, max_additional_pods: 2, projected_pods: 1 },
        { name: "harvester-node2", eligible: true, reasons: [], used_gb: 8.4, capacity_gb: 15.6, projected_gb: 9.9, projected_percent: 63,
          metrics_available: true, warnings: [], reservations_known: true, reserved_gb: 6.1, allocatable_gb: 15.1,
          reserved_cpu_percent: 31, request_slots: 1, max_additional_pods: 1, projected_pods: 0 },
        { name: "harvester-node3", eligible: false, reasons: ["does not match the node selector (hardware: coral)"], used_gb: 5.2,
          capacity_gb: 7.7, projected_gb: 5.2, projected_percent: 68, metrics_available: true, warnings: [], reservations_known: true,
          reserved_gb: 3.0, allocatable_gb: 7.3, reserved_cpu_percent: 18, request_slots: 0, max_additional_pods: 0, projected_pods: 0 },
      ] }),
    "/api/workload": url => {
      const name = url.searchParams.get("name") || "frigate";
      const found = workloads.find(item => item.name === name) || workloads[0];
      const base = found.pods[0]?.containers || [{ name: found.name, image: found.images[0] }];
      const source = found.name === "home-assistant" ? base.concat([{ name: "mqtt-sidecar", image: "eclipse-mosquitto:2" }]) : base;
      const containers = source.map((container, index) => ({ original_name: container.name, name: container.name,
        image: container.image || found.images[index] || found.images[0], cpu: index ? "20m" : "50m", memory: index ? "64Mi" : "128Mi",
        env: index ? { LOG_LEVEL: "info" } : {}, env_refs: index ? [] : [{ name: "APP_TOKEN", source: "Secret homestead-demo · token" }],
        ports: index ? [{ name: "mqtt", container: 1883, protocol: "TCP", host: 1883, expose: false }]
          : [{ name: "web", container: 8123, protocol: "TCP", host: 8123, expose: true }],
        hardware: index ? [] : (found.hardware || []), volumes: index ? [] : [{ name: "config",
          source: `${found.name}-config`, path: "/config", read_only: false, kind: "existing",
          value: `${found.name}-config`, managed: false }],
        // A week of recorded use: the app outgrew what it reserves, and its
        // sidecar has only a few hours so far.
        usage: index ? { days: 1, hours: 3, samples: 40, rounds: 40, window_days: 7, since: "", cpu_p95_m: 3, cpu_max_m: 6, mem_p95_mi: 21, mem_max_mi: 24,
            why: "A suggestion needs a day of readings; 3 hours so far." }
          : { days: 7, hours: 168, samples: 2016, rounds: 2016, window_days: 7, since: "", cpu_p95_m: 118, cpu_max_m: 640, mem_p95_mi: 412, mem_max_mi: 598,
            suggest: { cpu: "180m", memory: "528Mi", capped: [], cpu_now_m: 50, memory_now_mi: 128, cpu_change: "raise", memory_change: "raise", lowers: false, differs: true } },
        // frigate peaked at 598 of its 640 MiB Memory max and ran out of memory
        // twice at it: Edit offers 640 x 1.5 = 960 MiB, under its audited hardware step.
        ...(found.name === "frigate" && !index
          ? { memory_limit: "640Mi", limit_advice: { memory: "960Mi", memory_mi: 960, limit_mi: 640, peak_mi: 598, kills: 2, at_least: false, days: 7 } }
          : { limit_advice: null }) }));
      return { ns: found.ns, name: found.name, container_name: containers[0].name,
        pod_volumes: [{ name: "config", kind: "pvc", source: `${found.name}-config` }], has_service: true,
        pod_hostname: found.name === "frigate" ? "frigate-core" : "", image: found.images[0], replicas: found.desired,
        cpu: "50m", memory: "128Mi", env: {}, ports: [], hardware: found.hardware || [], icon: "", node: found.nodes[0] || "",
        priority: found.group === "Home" ? "group" : "normal", priority_group: found.group && found.group !== "Homestead" ? found.group : "",
        priority_group_tier: found.group_tier ?? "", priority_class: found.name === "home-assistant" ? "homestead-critical" : "",
        seed_configs: [], volumes: containers[0].volumes, containers };
    },
    "/api/portal": (url, init) => {
      if (init?.method === "POST") {
        const body = JSON.parse(init.body || "{}");
        portalLinks = (body.links || []).map((link, i) => ({ ...link, id: link.id || `demo${i}`,
          shown: link.icon.startsWith("builtin:") ? { kind: "builtin", src: link.icon.slice(8) } : { kind: "letter" } }));
        return { ok: true, links: portalLinks, version: "1" };
      }
      return { links: portalLinks, icons: ["router", "switch", "wifi", "firewall", "nas", "server", "printer", "camera", "ups", "globe"], version: "1" };
    },
    "/api/helm": [
      { name: "grafana", namespace: "monitoring", chart: "grafana", chart_version: "8.5.2", app_version: "11.3.0", status: "deployed",
        revision: 3, updated: new Date(Date.now() - 86400000 * 2).toISOString(), managed: "homestead", system: false, icon: "" },
      { name: "cert-manager", namespace: "cert-manager", chart: "cert-manager", chart_version: "v1.16.1", app_version: "v1.16.1",
        status: "deployed", revision: 1, updated: new Date(Date.now() - 86400000 * 30).toISOString(), managed: "", system: false, icon: "" },
      { name: "immich", namespace: "media", chart: "immich", chart_version: "0.9.3", app_version: "v1.119.0", status: "pending-install",
        revision: 0, updated: "", managed: "homestead", system: false, icon: "" },
      { name: "rancher-monitoring", namespace: "cattle-monitoring-system", chart: "rancher-monitoring", chart_version: "103.1.1",
        app_version: "45.31.1", status: "deployed", revision: 2, updated: new Date(Date.now() - 86400000 * 90).toISOString(), managed: "", system: true, icon: "" }],
    "/api/helm/release": () => ({ name: "grafana", namespace: "monitoring", chart: "grafana", chart_version: "8.5.2", app_version: "11.3.0",
      status: "deployed", revision: 3, managed: "homestead", system: false, description: "The leading tool for querying and visualizing time series and metrics.",
      notes: "1. Get your 'admin' user password by running:\n   kubectl get secret --namespace monitoring grafana -o jsonpath=\"{.data.admin-password}\" | base64 --decode",
      values: "persistence:\n  enabled: true\n  size: 10Gi\nservice:\n  type: LoadBalancer",
      history: [3, 2, 1].map(revision => ({ revision, status: revision === 3 ? "deployed" : "superseded", chart_version: `8.${revision + 2}.0`,
        app_version: "11.3.0", updated: new Date(Date.now() - 86400000 * (5 - revision)).toISOString(), description: revision === 1 ? "Install complete" : "Upgrade complete" })),
      objects: [["ServiceAccount", "grafana"], ["Secret", "grafana"], ["ConfigMap", "grafana"], ["PersistentVolumeClaim", "grafana"],
        ["Service", "grafana"], ["Deployment", "grafana"]].map(([kind, name]) => ({ kind, name, namespace: "monitoring" })),
      source: { repo: "https://grafana.github.io/helm-charts", chart: "grafana", version: "8.5.2", generation: 3,
        values: "persistence:\n  enabled: true\n  size: 10Gi\nservice:\n  type: LoadBalancer\n" } }),
    "/api/helm/search": [
      { name: "grafana", version: "8.5.2", app_version: "11.3.0", description: "The leading tool for querying and visualizing time series and metrics.",
        repo: "https://grafana.github.io/helm-charts", repo_name: "grafana", publisher: "Grafana", verified: true, official: true, logo: "" },
      { name: "grafana-operator", version: "5.15.1", app_version: "v5.15.1", description: "Helm chart for the Grafana Operator",
        repo: "https://grafana.github.io/helm-charts", repo_name: "grafana", publisher: "Grafana", verified: true, official: false, logo: "" }],
    "/api/helm/chart": { name: "grafana", version: "8.5.2", versions: ["8.5.2", "8.5.1", "8.4.0"], repo: "https://grafana.github.io/helm-charts",
      values: "replicas: 1\npersistence:\n  enabled: false\n  size: 10Gi\nservice:\n  type: ClusterIP\n  port: 80\n", readme_url: "https://artifacthub.io/packages/helm/grafana/grafana" },
    "/api/helm/install": { ok: true, name: "grafana", detail: "grafana is being installed as grafana in lab by the Helm controller" },
    "/api/workloads/rebalance/review": (url, init) => {
      const picks = JSON.parse(init?.body || "{}").picks || [];
      const rows = picks.map((p, i) => ({ id: p.id, from: "harvester-node1", to: p.to, cpu_m: 250, mem_mb: 512, reserves: true,
        why: p.to === "harvester-node1" ? "it already runs on harvester-node1" : i >= 10 ? "at most 10 at a time" : "" }));
      const moves = rows.filter(r => !r.why).map(r => ({ id: r.id, from: r.from, to: r.to }));
      return { rows, moves, blocked: !moves.length, review_token: moves.length ? "demo-moves" : "",
        hosts: [...new Set(moves.map(m => m.to))].map(name => ({ name, eligible: true, metrics_available: true, used_gb: 9, capacity_gb: 32,
          projected_gb: 9 + moves.filter(m => m.to === name).length * 0.5, projected_percent: 30, over: false })) };
    },
    "/api/workloads/rebalance/plan": url => {
      const exclude = (url.searchParams.get("exclude") || "").split(",").filter(Boolean);
      const all = [{ ns: "lab", name: "frigate", id: "lab/frigate", from: "harvester-node2", to: "harvester-node1", cpu_m: 1400, mem_gb: 1.8, near: true },
        { ns: "lab", name: "home-assistant", id: "lab/home-assistant", from: "harvester-node2", to: "harvester-node3", cpu_m: 310, mem_gb: 0.74, near: false }];
      // A chained pair: what Frigate is kept apart from leaves node1 first.
      all.unshift({ ns: "lab", name: "mosquitto", id: "lab/mosquitto", from: "harvester-node1", to: "harvester-node3", cpu_m: 40, mem_gb: 0.1, near: false,
        note: "makes room on harvester-node1 for lab/frigate, which is kept apart from it" });
      all[1].note = "after lab/mosquitto leaves harvester-node1";
      const moves = all.filter(m => !exclude.includes(m.id)), off = id => exclude.includes(id);
      return { moves, apps: all.map(m => m.id), excluded: exclude, metrics: true, review_token: "demo-crebalance-" + exclude.join("."),
        hosts: [{ name: "harvester-node1", takes: true, cpu_before: 22, cpu_after: off("lab/frigate") ? 22 : 40, mem_before: 44, mem_after: off("lab/frigate") ? 44 : 55 },
          { name: "harvester-node2", takes: true, cpu_before: 78, cpu_after: 78 - (off("lab/frigate") ? 0 : 18) - (off("lab/home-assistant") ? 0 : 4), mem_before: 81, mem_after: 81 - (off("lab/frigate") ? 0 : 11) - (off("lab/home-assistant") ? 0 : 5) },
          { name: "harvester-node3", takes: true, cpu_before: 16, cpu_after: off("lab/home-assistant") ? 16 : 20, mem_before: 35, mem_after: off("lab/home-assistant") ? 35 : 40 }],
        skipped: [{ id: "lab/plex", why: "it is pinned to its host" }, { id: "lab/immich", why: "it runs more than one copy, which the scheduler spreads itself" },
          { id: "lab/zigbee2mqtt", why: "no other host it may run on (harvester-node1: no USB devices present; harvester-node3: no USB devices present)" },
          { id: "lab/paperless", why: "to harvester-node3 the hosts would be 31 points apart, now 33 - a restart needs 3" },
          { id: "3 small apps", why: "each uses too little CPU and memory to shift a host: lab/ddns, lab/homepage, lab/uptime" }] };
    },
    "/api/workloads/rebalance": { operation: { id: "demo-crebalance", kind: "container-rebalance", title: "Rebalance 2 containers", status: "running", progress: 0, message: "Starting with the first container", cancellable: true } },
    "/api/workloads/priority/plan": url => {
      const picks = Object.fromEntries((url.searchParams.get("chosen") || "").split(",").filter(x => x.includes("=")).map(x => x.split("=")));
      const own = { group: "", follows: false, source: "own", status: "in_line" };
      const rows = [
        { ...own, id: "lab/home-assistant", current: "critical", wanted: "critical", suggested: "critical", why: "looks like home automation, a password manager, a database, DNS or a tunnel",
          group: "Home", follows: true, source: "group" },
        { ...own, id: "lab/frigate", current: "normal", wanted: "critical", suggested: "", why: "", group: "Home", follows: true, source: "group", status: "restart" },
        { ...own, id: "lab/vaultwarden", current: "critical", wanted: "critical", suggested: "critical", why: "looks like home automation, a password manager, a database, DNS or a tunnel" },
        { ...own, id: "lab/paperless", current: "normal", wanted: "normal", suggested: "", why: "" },
        { ...own, id: "ci/actions-runner", current: "normal", wanted: "normal", suggested: "low", why: "looks like batch or CI work" },
        { ...own, id: "media/jellyfin", current: "normal", wanted: "normal", suggested: "", why: "", managed: "Flux", note: "Flux applies it (Kustomization flux-system/apps). Set priorityClassName there." },
        { ...own, id: "vm:lab/windows-desktop", kind: "vm", current: "normal", wanted: "normal", suggested: "", why: "" },
        { ...own, id: "sts:lab/postgres", kind: "sts", current: "normal", wanted: "normal", suggested: "critical",
          why: "looks like home automation, a password manager, a database, DNS or a tunnel" }];
      const order = ["critical", "normal", "low"];
      const apps = rows.map(r => {
        const [ns, name] = r.id.replace(/^(vm|sts):/, "").split("/");
        const fallback = r.status === "restart" ? r.wanted : r.suggested && r.current === "normal" && !r.managed && r.source === "own" ? r.suggested : r.current;
        const tier = r.managed ? r.current : (picks[r.id] || fallback);
        return { ns, name, kind: "app", managed: "", restarts: r.kind !== "vm", ...r, tier, follow: r.follows && tier === r.wanted };
      }).sort((a, b) => (a.status === "in_line") - (b.status === "in_line") || order.indexOf(a.current) - order.indexOf(b.current) || a.id.localeCompare(b.id));
      const changes = apps.filter(a => a.tier !== a.current);
      return { apps, groups: [{ name: "Home", tier: "critical", apps: 2 }], changes: changes.length, max: 50,
        review_token: "demo-priority-" + changes.map(a => a.id + a.tier).join("."), warnings: [],
        skipped: [{ id: "lab/unifi", why: "it uses the class unifi-high, which Homestead does not keep; it is left alone" }] };
    },
    "/api/workloads/priority": { operation: { id: "demo-priority", kind: "set-priority", title: "Set the priority tier of 2 apps", status: "running", progress: 0, message: "Making the priority classes", cancellable: true } },
    "/api/workloads/requests/plan": url => {
      const change = (container, cpu_now, memory_now, cpu, memory, p95c, p95m, maxm) => ({ container, cpu_now, memory_now, cpu, memory,
        cpu_now_m: parseInt(cpu_now, 10) || 0, memory_now_mi: parseInt(memory_now, 10) || 0, from_limit: [],
        capped: [], missing: !cpu_now && !memory_now, lowers: false, cpu_p95_m: p95c, mem_p95_mi: p95m, mem_max_mi: maxm, days: 7, hours: 168 });
      const apps = [
        { id: "lab/paperless", kind: "app", ns: "lab", name: "paperless", replicas: 1, rolls: true, missing: true, changes: [change("paperless", "", "", "65m", "480Mi", 42, 380, 512)] },
        { id: "lab/home-assistant", kind: "app", ns: "lab", name: "home-assistant", replicas: 1, rolls: true, missing: true,
          changes: [change("home-assistant", "", "", "120m", "848Mi", 78, 676, 790), change("mqtt-sidecar", "", "", "10m", "32Mi", 3, 21, 24)] },
        // A StatefulSet is listed but never ticked by default.
        { id: "sts:lab/postgres", kind: "sts", ns: "lab", name: "postgres", replicas: 1, rolls: true, missing: true, changes: [change("postgres", "", "", "90m", "640Mi", 60, 500, 560)] },
        { id: "lab/frigate", kind: "app", ns: "lab", name: "frigate", replicas: 1, rolls: true, missing: false, changes: [change("frigate", "50m", "128Mi", "180m", "528Mi", 118, 412, 598)] }];
      const asked = url.searchParams.get("chosen"), chosen = asked === null ? apps.filter(a => a.missing && a.kind === "app").map(a => a.id) : asked.split(",").filter(Boolean);
      // What the ticked rows reserve before and after, once per copy (homestead_requests._totals).
      const totals = { cpu_now_m: 0, cpu_m: 0, memory_now_mi: 0, memory_mi: 0 };
      for (const a of apps.filter(a => chosen.includes(a.id))) for (const c of a.changes) {
        totals.cpu_m += a.replicas * parseInt(c.cpu, 10); totals.cpu_now_m += a.replicas * c.cpu_now_m;
        totals.memory_mi += a.replicas * parseInt(c.memory, 10); totals.memory_now_mi += a.replicas * c.memory_now_mi;
      }
      return { apps: apps.map(a => ({ ...a, chosen: chosen.includes(a.id) })), max: 50, totals, review_token: "demo-requests-" + chosen.join("."),
        skipped: [{ id: "media/jellyfin", why: "Flux applies it (Kustomization flux-system/apps) and would undo the change at its next sync; commit this instead",
            yaml: "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: jellyfin\n  namespace: media\nspec:\n  template:\n    spec:\n      containers:\n      - name: jellyfin\n        resources:\n          requests:\n            cpu: 240m\n            memory: 1104Mi" },
          { id: "lab/unifi", why: "A suggestion needs a day of readings; 8 hours so far." }] };
    },
    "/api/workloads/requests": { operation: { id: "demo-requests", kind: "set-requests", title: "Set reservations on 2 apps", status: "running", progress: 0, message: "Starting with the first app", cancellable: true } },
    "/api/workloads/failover": { ok: true, changed: ["paperless"], detail: "1 container changed and restarting" },
    "/api/resources/kinds": [
      ["Workloads", "", "v1", "pods", "Pod", true], ["Workloads", "apps", "v1", "deployments", "Deployment", true],
      ["Workloads", "apps", "v1", "statefulsets", "StatefulSet", true], ["Workloads", "apps", "v1", "daemonsets", "DaemonSet", true],
      ["Workloads", "batch", "v1", "jobs", "Job", true], ["Workloads", "batch", "v1", "cronjobs", "CronJob", true],
      ["Network", "", "v1", "services", "Service", true], ["Network", "networking.k8s.io", "v1", "ingresses", "Ingress", true],
      ["Storage", "", "v1", "persistentvolumeclaims", "PersistentVolumeClaim", true], ["Storage", "storage.k8s.io", "v1", "storageclasses", "StorageClass", false],
      ["Configuration", "", "v1", "configmaps", "ConfigMap", true], ["Configuration", "", "v1", "secrets", "Secret", true],
      ["Access", "", "v1", "serviceaccounts", "ServiceAccount", true], ["Access", "rbac.authorization.k8s.io", "v1", "clusterroles", "ClusterRole", false],
      ["Cluster", "", "v1", "nodes", "Node", false], ["Cluster", "", "v1", "namespaces", "Namespace", false],
      ["Cluster", "apiextensions.k8s.io", "v1", "customresourcedefinitions", "CustomResourceDefinition", false],
      ["Custom resources", "longhorn.io", "v1beta2", "volumes", "Volume", true], ["Custom resources", "kubevirt.io", "v1", "virtualmachines", "VirtualMachine", true],
      ["Custom resources", "harvesterhci.io", "v1beta1", "settings", "Setting", false],
    ].map(([category, group, version, resource, kind, namespaced]) => ({ category, group, version, resource, kind, namespaced, verbs: ["get", "list"], short: [] })),
    "/api/resources/list": url => {
      const resource = url.searchParams.get("resource");
      if (resource === "namespaces") return { columns: [{ name: "Name" }], rows: ["default", "lab", "longhorn-system", "harvester-system"].map(name => ({ name, namespace: "", cells: [name] })) };
      if (resource === "pods") return { columns: [{ name: "Name", description: "" }, { name: "Ready", description: "" }, { name: "Status", description: "" }, { name: "Restarts", description: "" }, { name: "Age", description: "" }],
        rows: [["frigate-7d8f6d4c9-demo", "1/1", "Running", 0, "5d"], ["home-assistant-6b9c-demo", "2/2", "Running", 1, "10d"], ["paperless-5c8d-demo", "1/1", "Running", 0, "2d"]]
          .map(([name, ...rest]) => ({ name, namespace: "lab", cells: [name, ...rest] })) };
      return { columns: [{ name: "Name", description: "" }, { name: "Age", description: "" }], rows: [{ name: "example", namespace: "lab", cells: ["example", "3d"] }] };
    },
    "/api/resources/object": url => ({ secret_hidden: false, object: { metadata: { uid: "u1" } },
      yaml: `apiVersion: v1\nkind: Pod\nmetadata:\n  name: ${url.searchParams.get("name")}\n  namespace: lab\n  labels:\n    app: frigate\n  resourceVersion: "48121"\nspec:\n  containers:\n  - name: frigate\n    image: ghcr.io/blakeblackshear/frigate:stable\n    ports:\n    - containerPort: 5000\nstatus:\n  phase: Running\n` }),
    "/api/resources/events": [{ type: "Normal", reason: "Pulled", message: "Container image already present on machine", count: 1, last: new Date().toISOString() }],
    // App links carry the app's Answering state, as the server's portal_status gives it.
    "/api/portal/status": () => Object.fromEntries(portalLinks.map((link, i) => [link.id,
      link.icon === "workload:lab/home-assistant" ? { up: true, ms: 2840, state: "slow", source: "monitoring", error: "", code: 200 }
        : link.icon === "workload:lab/frigate" ? { up: true, ms: 38, state: "up", source: "monitoring", error: "", code: 200 }
        : i === 3 ? { up: false, ms: null } : { up: true, ms: 3 + i }])),
    "/api/portal/candidates": [
      { title: "frigate", ns: "lab", name: "frigate", url: "http://192.0.2.214:5000", port: 5000, port_name: "http", icon: "workload:lab/frigate", has_logo: false, group: "Home" },
      { title: "home-assistant", ns: "lab", name: "home-assistant", url: "http://192.0.2.215:8123", port: 8123, port_name: "", icon: "workload:lab/home-assistant", has_logo: false, group: "Home" },
      { title: "paperless", ns: "lab", name: "paperless", url: "http://192.0.2.216:8000", port: 8000, port_name: "", icon: "workload:lab/paperless", has_logo: false, group: "" }],
    "/api/image-updates/mode": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      const w = workloads.find(x => x.ns === body.ns && x.name === body.name);
      if (w) w.update_mode = body.mode;
      return { ok: true, mode: body.mode, detail: body.mode === "auto" ? `${body.name} updates itself in the maintenance window` : `${body.name} waits to be updated manually` };
    },
    // Whether an app may stop while its host restarts (host-restart-app.js).
    "/api/workloads/host-restart": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      const w = workloads.find(x => x.ns === body.ns && x.name === body.name);
      if (w) w.host_restart = body.stop ? "stop" : "";
      return { ok: true, stop: !!body.stop, detail: body.stop ? `${body.name} may stop while its host restarts` : `${body.name} waits for a person before its host restarts` };
    },
    // Logos (logos.js): a small catalogue drawn from the demo's own apps.
    // Most match their image; paperless matches by name only; the last has none.
    "/api/logos": url => {
      const w = workloads.find(x => x.ns === url.searchParams.get("ns") && x.name === url.searchParams.get("name")) || {};
      const q = (url.searchParams.get("q") ?? w.name ?? "").toLowerCase();
      const own = demoLogoCatalogue().filter(t => t.repo === (w.images || [])[0]).map(t => ({ ...t, match: "image" }));
      const named = demoLogoCatalogue().filter(t => q && t.name.toLowerCase().includes(q) && !own.some(o => o.icon === t.icon)).map(t => ({ ...t, match: "name" }));
      return { tiles: [...own, ...named], images: w.images || [] };
    },
    "/api/logos/missing": () => ({ apps: workloads.filter(w => !w.icon && !w.logo_skipped && !w.platform && !w.self && !w.homestead && !w.managed_smb && !w.managed_nfs)
      .map((w, i, rows) => {
        const t = demoLogoCatalogue().find(c => c.repo === w.images[0]);
        const suggestion = i === rows.length - 1 ? null : w.name === "paperless" ? { ...t, name: "Paperless-ngx", match: "name" } : t ? { ...t, match: "image" } : null;
        return { ns: w.ns, name: w.name, images: w.images, suggestion };
      }).sort((a, b) => ({ image: 0, name: 1 }[a.suggestion?.match] ?? 2) - ({ image: 0, name: 1 }[b.suggestion?.match] ?? 2)) }),
    // Search logs (logsearch.js): lines from three apps, one of which wrote
    // more than is read at once, and a pod that could not be read.
    "/api/container/diagnostics": url => ({
      ns: url.searchParams.get("ns"), name: url.searchParams.get("name"), desired: 1,
      pod: "example-server-abc-123", container: "server", pods: [{ name: "example-server-abc-123", uid: "demo-pod", node: "node-1", phase: "Running",
        containers: [{ name: "server", kind: "app", ready: false, restarts: 7, image: "example/server:1",
          state: { waiting: { reason: "CrashLoopBackOff" } }, last_state: { terminated: { reason: "Error", exitCode: 1 } } }] }],
      logs: { previous: { text: "Server exited: configuration could not be loaded." }, current: { text: "Preparing server…" } },
      // #740: what the leader kept - OOM-killed twice overnight, after an image update.
      restart_history: (() => {
        const at = h => new Date(Date.now() - h * 3600e3).toISOString().replace(/\.\d+Z$/, "Z");
        return { since: Math.round(Date.now() / 1000) - 12 * 86400, records: [
          { at: at(2), kind: "restart", reason: "Ran out of memory", detail: "limit 512 MiB", pod: "example-server-abc-123",
            container: "server", count: 1, total: 7, exit_code: 137, finished_at: at(2),
            log_tail: "Loading index…\nIndex loaded: 1.9 GB\nWarming cache…" },
          { at: at(7), kind: "restart", reason: "Ran out of memory", detail: "limit 512 MiB", pod: "example-server-abc-123",
            container: "server", count: 1, total: 6, exit_code: 137, finished_at: at(7),
            log_tail: "Loading index…\nIndex loaded: 1.8 GB" },
          { at: at(30), kind: "rollout", reason: "Updated to example/server:1", detail: "", pod: "example-server-abc-123" }] };
      })() }),
    "/api/container/command/preview": (url, init) => ({ settings: JSON.parse(init.body), review_token: "demo-command",
      summary: { limit: "Requires timeout in the image. Sends TERM, then KILL after 2 seconds; detached children may survive." } }),
    "/api/container/command": { exit_code: 0, stdout: "Linux example-server 6.12.0 x86_64\n", stderr: "", truncated: false, timed_out: false },
    "/api/workloads/logo": (url, init) => {
      const items = JSON.parse(init?.body || "{}").items || [];
      for (const item of items) {
        const w = workloads.find(x => x.ns === item.ns && x.name === item.name);
        if (!w) continue;
        if (item.skip) w.logo_skipped = true; else w.icon = item.icon || "";
      }
      const saved = items.filter(i => i.icon && !i.skip).length, skipped = items.filter(i => i.skip).length;
      return { ok: true, done: items.length, failed: [], detail: [saved && `${saved} logo${saved === 1 ? "" : "s"} saved`, skipped && `${skipped} left without one`].filter(Boolean).join(", ") || "logo removed" };
    },
    "/api/workloads/group": (url, init) => {
      const body = JSON.parse(init?.body || "{}"), group = String(body.group || "").trim();
      return { ok: true, group, detail: `${(body.items || []).length} moved` };
    },
    "/api/workloads/group-tier": (url, init) => {
      const body = JSON.parse(init?.body || "{}"), group = String(body.group || "").trim(), tier = body.tier === "none" ? "" : String(body.tier || "");
      workloads.filter(w => w.group === group).forEach(w => { w.group_tier = tier; });
      return { ok: true, group, tier, follow: 2, restart: 1, git: 0,
        detail: `${group} ${tier ? `is ${tier}` : "has no tier"} now: 2 apps follow it; 1 needs a restart. Nothing restarts now: start it from Priority tiers…` };
    },
    // Is Flux applying it (#742): one Kustomization failing, so the Cluster page and paperless's details show it.
    "/api/gitops": () => {
      const ago = minutes => new Date(Date.now() - minutes * 60000).toISOString();
      // Reconcile now: the demo's Flux takes a request at once; apps still fails, as its Secret is still missing.
      const asked = row => demoReconciled[row.id] ? { ...row, requested: demoReconciled[row.id], handled: demoReconciled[row.id], tried: demoReconciled[row.id] }
        : { ...row, requested: "", handled: "" };
      const report = { summary: "2 Kustomizations, 1 HelmRelease: 1 not ready",
        apps: { "lab/paperless": "Kustomization flux-system/apps", "monitoring/loki": "Kustomization flux-system/monitoring" },
        objects: [
          { id: "Kustomization flux-system/apps", kind: "Kustomization", namespace: "flux-system", name: "apps", ready: false, suspended: false,
            revision: "main@4f1c2d9", tried: ago(3), since: ago(95), interval: "10m",
            message: "Secret/lab/paperless-env not found: kustomize build failed" },
          { id: "Kustomization flux-system/monitoring", kind: "Kustomization", namespace: "flux-system", name: "monitoring", ready: true, suspended: false,
            revision: "main@4f1c2d9", tried: ago(6), since: ago(2000), interval: "10m", message: "Applied revision: main@sha1:4f1c2d9" },
          { id: "HelmRelease dev/actions-runner", kind: "HelmRelease", namespace: "dev", name: "actions-runner", ready: true, suspended: false,
            revision: "runner-chart 0.15.0", tried: ago(40), since: ago(9000), interval: "30m", message: "Helm upgrade succeeded" }] };
      return { ...report, objects: report.objects.map(asked) };
    },
    "/api/gitops/reconcile": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      const id = { "lab/paperless": "Kustomization flux-system/apps", "monitoring/loki": "Kustomization flux-system/monitoring" }[`${body.ns}/${body.name}`];
      if (!id) return new Response(JSON.stringify({ error: `Flux does not apply ${body.ns}/${body.name}` }),
        { status: 400, headers: { "Content-Type": "application/json" } });
      demoReconciled[id] = new Date().toISOString();
      return { ok: true, id, requested: demoReconciled[id] };
    },
    "/api/edit/preview": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      // Starts after (#746): a loop is refused, as the server refuses it.
      const back = (body.starts_after?.after || []).find(a => (demoStartsAfter[`${a.ns}/${a.app}`] || []).includes(body.name));
      if (back) return new Response(JSON.stringify({ error: `a cycle: ${body.name} → ${back.app} → ${body.name}` }),
        { status: 400, headers: { "Content-Type": "application/json" } });
      const rename = body.workload_name && body.workload_name !== body.name;
      // The values stored in the app's Secret that the save deletes: those the form showed and no longer sends, and
      // a removed container's (window.__demoStoredValues: {container: [names]}). __demoSecretUnread: not readable.
      const stored = (container, name) => ({ key: `${container}.${name}`, container, name, value_kept: false });
      const secretRemoved = rename ? [] : window.__demoSecretUnread ? null : [
        ...(body.containers || []).flatMap(c => (c.secret_env || []).filter(n => !(n in (c.env || {}))).map(n => stored(c.name, n))),
        ...(body.remove_containers || []).flatMap(c => (window.__demoStoredValues?.[c] || []).map(n => stored(c, n)))];
      return { capacity_token: "demo-review", managed: demoGitops(body), yaml: (body.containers || []).length ? demoEditYaml(body) : "", secret_removed: secretRemoved,
        ...(secretRemoved?.length ? { secret_removed_token: "demo-removal" } : {}), capacity: {
      blocked: false, requires_confirmation: true, additional: 1,
      candidates: [
        { name: "harvester-node2", eligible: true, reasons: [], used_gb: 8.4, capacity_gb: 15.6, projected_gb: 10.9, projected_percent: 70,
          metrics_available: true, warnings: [], reservations_known: true, reserved_gb: 6.1, allocatable_gb: 15.1, reserved_cpu_percent: 31,
          request_slots: 2, projected_pods: 1 },
        { name: "harvester-node1", eligible: true, reasons: [], used_gb: 12.6, capacity_gb: 15.6, projected_gb: 12.6, projected_percent: 81,
          metrics_available: true, warnings: [], reservations_known: true, reserved_gb: 9.8, allocatable_gb: 15.1, reserved_cpu_percent: 42,
          request_slots: 1, projected_pods: 0 },
        { name: "harvester-node3", eligible: false, reasons: ["does not have the Google Coral USB this workload asks for"] },
      ],
      pod_request_gb: 0.5, pod_memory_gb: 1, pod_cpu_request_percent: 10,
      ...(rename ? { rename: { from: body.name, to: body.workload_name } } : {}),
      ...((body.containers || []).some(c => (c.volumes || []).some(v => v.copy_from)) ? {
        copy_helper: { blocked: false, requires_confirmation: true, additional: 1, candidates: [],
          pod_request_gb: 0.0625, pod_memory_gb: 0.25, pod_cpu_request_percent: 10, warnings: ["Demo placement snapshot; rechecked before copying."] }
      } : {}),
      warnings: [rename ? "Old pods stop before the replacement starts. A failed or uncertain step keeps resources for inspection, without automatic rollback." : "Editing restarts all containers in the pod. This is a demo capacity snapshot."],
      rollout: { strategy: "Recreate", replicas: 1, ownership_known: true, owned_pods: [], release_request_gb: 0.5, max_surge: 0, max_unavailable: 1 }
    } }; },
    // Starts after (#746): Edit's block, and its own save.
    "/api/workloads/starts-after": (url, init) => {
      const ports = { postgres: [5432], frigate: [5000, 8554], mosquitto: [1883] };
      if (init?.method === "POST") {
        const body = JSON.parse(init.body || "{}");
        const picked = (body.after || []).map(a => ({ ns: a.ns || "lab", app: a.app, service: a.service || a.app, port: a.port || ports[a.app]?.[0] || 80 }));
        return body.lines ? { git: demoGitLines(picked) } : { ok: true, restarts: true };
      }
      const ns = url.searchParams.get("ns"), name = url.searchParams.get("name"), by = demoManaged[`${ns}/${name}`] || null;
      const after = (demoStartsAfter[`${ns}/${name}`] || []).map(app => ({ ns: "lab", app, service: app, port: ports[app]?.[0] || 80 }));
      // The hint, as the server sends it: none for an app its rules already name.
      const hint = (demoStartsHint[`${ns}/${name}`] || []).filter(h => !after.some(a => a.ns === h.ns && a.app === h.app));
      return { after, timeout: 300, on_timeout: "start", unreadable: false, managed_by: by, hint,
        gate: !after.length ? "none" : by ? "not-committed" : "rendered", git: by && after.length ? demoGitLines(after) : "",
        candidates: [...workloads.filter(w => !(w.ns === ns && w.name === name) && (w.self || !w.homestead)).map(w => ({ ns: w.ns, app: w.name,
          kind: "Deployment", stopped: !w.desired, services: [{ name: w.name, ports: ports[w.name] || (w.ports || []).map(p => p.port) }] })),
          // A StatefulSet can be waited for too (most databases and brokers run as one).
          { ns: "lab", app: "mosquitto", kind: "StatefulSet", stopped: false, services: [{ name: "mosquitto", ports: [1883] }] }] };
    },
    "/api/edit": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      return { ok: true, name: body.workload_name || body.name, renamed: body.workload_name && body.workload_name !== body.name,
        renamed_from: body.name };
    },
    // Paced so the progress readout is visible rather than a flash.
    "/api/image-updates/preview": (url, init) => {
      const body = JSON.parse(init?.body || "{}");
      const review = {capacity_token: "demo-image-review", action: body.action || "update",
        // As the server sends them: images pinned to their digests, which
        // carry no tag, and the releases Homestead tracks for them beside.
        images: [{container: body.name, before: "ghcr.io/example/app@sha256:" + "a".repeat(64),
          after: "ghcr.io/example/app@sha256:" + "b".repeat(64), before_tag: "1.0.0", after_tag: "1.1.0",
          rollback: "ghcr.io/example/app@sha256:" + "a".repeat(64)}],
        capacity: {blocked: false, requires_confirmation: true, additional: 1,
          pod_request_gb: 0.5, pod_memory_gb: 2, pod_cpu_request_percent: 10,
          candidates: [{name: "h-node1", eligible: true, metrics_available: true,
            used_gb: 12, projected_gb: 14, capacity_gb: 16, projected_percent: 87.5,
            reservations_known: true, reserved_gb: 5, request_slots: 4}],
          warnings: ["Recreate stops all old pods before replacements start; all containers in this workload will be unavailable during the restart", "projected RAM reaches 91% (warning at 88%)"],
          rollout: {strategy: "Recreate", replicas: 1, ownership_known: true, owned_pods: ["app-old"], release_request_gb: 0.5, max_surge: 0, max_unavailable: 1}}};
      if (window.__demoImageReviewCordoned) {
        window.__demoImageReviewCordoned = false;
        review.capacity.blocked = true;
        review.capacity.candidates = [{...review.capacity.candidates[0], name:"node-1", eligible:false, reasons:["cordoned"]}];
        review.capacity.warnings = ["no ready host satisfies this workload's placement requirements",
          "no scheduling order fits all requested replicas. The observed pod affinity and topology spread rules rule it out",
          "updated pod estimates include every container, not only the added container",
          "post-stop capacity assumes old pods have fully terminated and released ports and volumes; termination and storage detach are not guaranteed",
          "memory is not limited for data-permissions"];
      }
      if (!review.capacity.blocked && review.action === "update" && body.approved && !body.version && body.name !== "homestead") {
        review.queue_review = {key: body.name, token: "demo-queue-review"};
      }
      return review;
    },
    "/api/image-updates/queue": (url, init) => {
      const {items} = JSON.parse(init.body);
      // Scenarios can project a copy of the list. Update the underlying jobs.
      if (!window.__demoOps) responses["/api/operations"]();
      const jobs = window.__demoOps;
      const rows = items.map(({ns, name}) => ({ns, name, phase:"waiting"}));
      const operation = {id:"apps-" + Date.now(), kind:"image-queue", title:`Update ${rows.length} apps`,
        resource:{kind:"Containers"}, href:"/containers", image_queue:rows, started_at:new Date().toISOString(),
        status:"running", cancellable:true, progress:0};
      jobs.unshift(operation);
      const advance = index => {
        if (operation.status !== "running") return;
        if (index) rows[index - 1].phase = "ready";
        operation.progress = Math.floor(index * 100 / rows.length);
        if (index === rows.length) {
          Object.assign(operation, {status:"succeeded", cancellable:false, finished_at:new Date().toISOString(),
            message:`All ${rows.length} apps are up to date.`});
          return;
        }
        rows[index].phase = "submitted";
        operation.message = `Waiting for ${rows[index].name} to be ready.`;
        setTimeout(() => advance(index + 1), 6000);
      };
      advance(0);
      return {operation};
    },
    // What's in an update, from the two images' labels and configs. Env by name only.
    "/api/image-updates/notes": (url, init) => {
      const {ns, name} = JSON.parse(init?.body || "{}");
      const none = {ports: {added: [], removed: []}, volumes: {added: [], removed: []},
        env: {added: [], removed: [], changed: [], set_by_app: []}, user: null, build_env_changed: 0, none: true};
      const images = {
        // A new build behind the same "stable" tag: a port, a volume, settings and the user changed with it.
        frigate: [{container: "frigate", from_tag: "stable", to_tag: "stable", from_version: "0.16.1", to_version: "0.16.2",
          source: "https://github.com/example/frigate",
          links: {release: "https://github.com/example/frigate/releases?q=0.16.2&expanded=true",
            compare: "https://github.com/example/frigate/compare/4be1d2c09a7e...9c0f31aa52d8", project: "https://frigate.example.com/"},
          changes: {ports: {added: ["8971/tcp"], removed: []}, volumes: {added: ["/media/frigate/exports"], removed: []},
            env: {added: ["FRIGATE_AUTH"], removed: ["FRIGATE_LEGACY_UI"], changed: ["LIBVA_DRIVER_NAME", "TZ"], set_by_app: ["TZ"]},
            user: {was: "root", now: "1000"}, build_env_changed: 3, none: false}}],
        // Homestead's own: same settings, only build details moved.
        homestead: [{container: "homestead", from_tag: "2.8.331", to_tag: DEMO_RELEASE, from_version: "2.8.331", to_version: DEMO_RELEASE,
          source: "https://github.com/example/homestead",
          links: {release: `https://github.com/example/homestead/releases?q=${DEMO_RELEASE}&expanded=true`},
          changes: {...none, build_env_changed: 1}}],
      }[name];
      // Others: an image that carries no labels.
      return {ns, name, images: images || [{container: name, from_tag: "1.0.0", to_tag: "1.1.0", from_version: "1.0.0",
        to_version: "1.1.0", source: "", links: {}, changes: none}]};
    },
    "/api/image-updates/apply": {uid: "demo-rollout", generation: 4, phase: "progressing", desired: 1, ready: 0},
    "/api/image-updates/rollback": {uid: "demo-rollout", generation: 4, phase: "progressing", desired: 1, ready: 0},
    // An administrator marking an app as updated elsewhere, or clearing it;
    // with "here", an admin setting Flux's or Argo CD's marks aside, or not (#1796).
    "/api/image-updates/managed": (url, init) => {
      const body = JSON.parse(init?.body || "{}"), by = String(body.by || "").trim();
      const row = (responses["/api/image-updates"].workloads || []).find(w => w.ns === body.ns && w.name === body.name);
      if (row && "here" in body) {
        const detected = row.managed?.detected ? row.managed : row.overridden || {};
        [row.managed, row.overridden] = body.here ? [{}, detected] : [detected, {}];
        return {ok: true, ns: body.ns, name: body.name, managed: row.managed, overridden: row.overridden};
      }
      if (row) row.managed = by ? {by, source: "", detected: false} : {};
      return {ok: true, ns: body.ns, name: body.name, managed: row?.managed || {}};
    },
    "/api/image-updates/scan-progress": () => {
      const at = (window.__demoScan = (window.__demoScan || 0) + 1);
      const total = 8, done = Math.min(total, at * 2);
      return { running: done < total, done, total, updates: Math.floor(done / 3),
        current: ["frigate", "home-assistant", "paperless", "homestead-smb"][at % 4],
        started_at: 0, finished_at: 0, elapsed: at * 0.5 };
    },
    "/api/image-updates": { checked_at: new Date().toISOString(), updates: 2, managed_updates: 1, errors: 1, homestead: { updates: 1, errors: 0 },
      policy: { policy: "approval_required", allows_install: true, reason: "Explicit operator approval is required before rollout." },
      workloads: [{ ns: "lab", name: "frigate", available: true, can_rollback: true,
        images: [{ container: "frigate", deployed: "ghcr.io/blakeblackshear/frigate:stable", candidate: "ghcr.io/blakeblackshear/frigate:stable", candidate_tag: "stable", remote_digest: "sha256:abc", available: true }] },
      { ns: "lab", name: "home-assistant", available: true, can_rollback: false,
        images: [{ container: "home-assistant", deployed: "ghcr.io/home-assistant/home-assistant:2026.8", candidate: "ghcr.io/home-assistant/home-assistant:2026.9", candidate_tag: "2026.9", remote_digest: "sha256:def", available: true }] },
      // Homestead's own release, offered on the top bar and under Settings › Updates.
      { ns: "lab", name: "homestead", homestead: "self", available: true, can_rollback: true,
        images: [{ container: "homestead", deployed: `ghcr.io/homestead-lab/homestead:${typeof HOMESTEAD_VERSION === "string" ? HOMESTEAD_VERSION : DEMO_RELEASE}`, candidate: "ghcr.io/homestead-lab/homestead:2.10.0", candidate_tag: "2.10.0", remote_digest: "sha256:ghi", available: true }] },
      // Deployed by Flux from git: its update is a notice, made in git (#296).
      { ns: "monitoring", name: "loki", available: true, can_rollback: false,
        managed: { by: "Flux", source: "Kustomization flux-system/monitoring", detected: true },
        yaml: "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: loki\n  namespace: monitoring\nspec:\n  template:\n    spec:\n      containers:\n      - name: loki\n        image: grafana/loki:3.5.0",
        images: [{ container: "loki", deployed: "grafana/loki:3.4.2", candidate: "grafana/loki:3.5.0", candidate_tag: "3.5.0", remote_digest: "sha256:aaa", available: true }] },
      { ns: "lab", name: "paperless", available: false, can_rollback: false,
        images: [{ container: "paperless", deployed: "registry.lan/paperless-ngx:2.11", candidate: "registry.lan/paperless-ngx:2.11", available: false, error: "registry authentication required" }] }] },
  });
})(window.__homesteadDemo);
