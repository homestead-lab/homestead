# Homestead reference

Every part of Homestead in detail: installing, each page and what it does,
security, and how releases are made. The [README](../README.md) is the
overview; the [wiki](https://github.com/homestead-lab/homestead/wiki) is the guided
tour, from building a cluster to each page in turn.

## One line: install and node doctor

**k3s is preferred for home self-hosting and is the most widely tested platform
with Homestead.** Choose it for a new home setup; RKE2 and Harvester are supported
alternatives. The [k3s guide](wiki/Installing-on-k3s.md) walks through the recommended route.

With only two machines, prefer [two linked single-node clusters](wiki/Linked-clusters.md#two-machines-at-home)
for independent operation, or add a [third voting k3s server](wiki/Installing-on-k3s.md#using-a-small-third-server).
Two embedded-etcd servers require both votes; a worker adds no vote. Linking
clusters supplies shared management, not automatic failover.

On a bare Linux machine (x86-64 or 64-bit ARM - old PCs, mini PCs, VMs), or on
a Harvester host, or on any node of a cluster:

```bash
curl -sfL https://raw.githubusercontent.com/homestead-lab/homestead/main/scripts/install.sh | sudo sh
```

It says what it found on the machine and offers what fits, as menus. A machine
without `whiptail` or `dialog` - minimal and cloud images often have neither -
gets `whiptail` from its own package manager first; `--text` keeps to plain
prompts instead:

![The installer's menu](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-tui-menu.png)

- **Install Homestead.** It checks the machine first: memory, disk, the
  internet, ports, the hostname, the clock, the firewall, hardware
  virtualisation, and whether the address is from DHCP. Then it asks:
  - on a **bare machine**, whether to start a new cluster - **k3s**, light
    and quick, or **RKE2**, full upstream Kubernetes as Harvester runs it - or
    join one as a server or a worker (it tells k3s from RKE2 by itself), which
    address the others reach this machine on, and whether to add Longhorn and
    KubeVirt;
  - on a **Harvester host**, which address Homestead answers on and which
    storage class holds its data;
  - on a **k3s or RKE2 server**, whether to add Longhorn and Homestead to it.

  Before anything changes, the **installation summary** shows the settings and
  the version of each component - k3s or RKE2, Longhorn, KubeVirt, CDI and
  Homestead - defaulting to each one's current recommended release. Selecting
  a component lists its releases, retrieved live from k3s's and RKE2's release
  channels and from GitHub, or takes a version typed in. The installation
  then runs with a progress bar (the full log goes to
  `/var/log/homestead-install.log`) and ends with Homestead's address and the
  details for joining the next node.

  ![The installation summary](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-tui-ready.png)
- **Check node health.** The node doctor looks at the host:
  - the Kubernetes service, disk and inodes, memory, the clock;
  - iSCSI and multipath, which Longhorn needs;
  - certificates, and containerd.

  Where kubectl reaches the cluster, it looks there too: the API, etcd, this
  node and the others, failing or stuck pods, Longhorn volumes, DNS,
  Homestead, and the age of the newest etcd snapshot. It lists the results
  by severity; selecting one shows the details and offers its fix, asking
  before every change.
- **Clean up** unused images, the journal, failed pods and old snapshots;
  **take an etcd snapshot**; **restore the cluster from one** (on a k3s
  server, after typing RESTORE).

For scripts and cron: `--report` prints the health check and exits 0, 1 or 2;
`--fix-safe` applies the fixes marked safe; `--dry-run` shows the commands and
changes nothing. An install can be unattended with its answers given ahead
(`HS_ROLE=new HS_DIST=rke2 HS_NODE_IP=... HS_YES=1`), with versions pinned by
`HS_K8S_VERSION`, `HS_LONGHORN_VERSION`, `HS_KUBEVIRT_VERSION`, `HS_CDI_VERSION`
and `HS_VERSION`; `--help` lists them.
Underneath, k3s and RKE2 installs come from
[`scripts/bootstrap-k3s.sh`](../scripts/bootstrap-k3s.sh) (`--rke2` for RKE2),
whose direct server and add-ons modes require `HS_VERSION_POLICY=custom`. Direct joins require the exact running distribution release. The
[k3s guide](https://github.com/homestead-lab/homestead/wiki/Installing-on-k3s) and the
[RKE2 guide](https://github.com/homestead-lab/homestead/wiki/Installing-on-RKE2) walk
through all of it.

**Addresses on k3s.** k3s's built-in ServiceLB publishes each app on every
node's own address, each on its own port. For an address per app, as
Harvester gives, Homestead installs **kube-vip**, and for a VM's or
container's own LAN address, **Multus**. The installer requests both in a
`homestead-install` ConfigMap in Homestead's manifest; Homestead's leader
installs whatever is missing through the Helm controller after startup, at
tested chart versions (kube-vip 0.11.1 / v1.2.3, Multus v4.3.102), and
records the result in `/data/baseline.json`, so a component removed later is
not reinstalled. Opt out with `--no-kube-vip` / `--no-multus` (installer:
`HS_KUBEVIP=no`, `HS_MULTUS=no`), or pin with `--kube-vip-version` /
`--multus-version`. An older installation shows **Required components not
installed** under **Settings → Hardware and storage → Add-ons** and on **Networking**.
kube-vip runs beside ServiceLB and takes only the Services given a VIP.

**On a cluster you already run** - kubeadm, Talos, a managed one, or a k3s or
RKE2 cluster you would rather not run the installer on - use Helm or the
manifest below. **Settings → Hardware and storage → Add-ons** then installs Longhorn and
KubeVirt (with CDI) where they are missing, through the Helm controller k3s and
RKE2 run, and the pages that need one offer the same install.

## Highlights

| Area | Capability |
|---|---|
| **Dashboard** | Cluster CPU/RAM/network/disk telemetry, transition-aware health, top consumers, configurable warnings, and 90 days of history with node availability, recorded with no browser open |
| **MQTT** | Cluster and node stats to an MQTT broker with Home Assistant discovery |
| **Containers** | Guided App Store and image deployment, Docker Compose import, independent or sidecar pods, guarded Kubernetes workload rename, edit/move/logs/console, autostart, LAN port and exposure editing, one storage picker for new and existing containers, hardware passthrough, update checks, monitored rollout with live image-pull state, rollback, groups with folding dividers and a filter per group, a card or row layout, reservations suggested from a week of use and set for many apps at once, and priority tiers |
| **Placement** | One choice for the whole cluster - Kubernetes' default, spread by capacity, or hot-spare standby hosts kept by a soft taint - containers moved back when a host returns (suggested, or in the update window), and a forecast of whether the other hosts have room if each one fails |
| **Helm** | Every Helm release in the cluster with its values, notes, history and objects; charts found on Artifact Hub and installed, upgraded and uninstalled through the Helm controller k3s and RKE2 ship |
| **App Store** | The Community Applications catalogue laid out as Unraid shows it - monthly spotlights, recently added, trending and top performing - with a full page per app, from the public feed or one you set |
| **Virtual machines** | Create from a Harvester image, a download or an imported disk - on Harvester, or on k3s and RKE2 with KubeVirt installed from Settings - power actions, live migration between hosts, a console (the VM's screen or its serial port), and a k3s cluster made of VMs, with KubeVirt inside if asked |
| **Portal** | A page of tiles for every web interface - containers picked from their exposed ports with their logos, and the router, switches, access points and NAS around them - in sections, with a live reachability dot |
| **Architecture** | VIP → workload → Longhorn volume → replica dependency view, one card per controller, with containers and VMs separated, scheduled jobs in a collapsed lane that counts failed last runs, Homestead helper pods hidden, and unreferenced volumes behind a disconnected-data switch |
| **Networking** | Service, ClusterIP, VIP, ingress, listener ownership, orphaned-listener release, endpoint health and guided collision-free exposure; IP address management per subnet with scanning, device categories, bulk edits, CSV export and UniFi sync |
| **Cluster** | k3s, RKE2 or Harvester version, control-plane and etcd quorum, node pressure, critical services, certificate requests, adding a host (k3s and RKE2 join commands, or a guide to Harvester's installer), and removing hosts - including ones that are dead for good |
| **Linked clusters** | Link several Homesteads and manage them all from any one - only one need be reachable - with a switch in the top bar, an All clusters view of containers, VMs, nodes and volumes together, consoles and every action relayed, and roles kept across clusters; requests between clusters are signed with a shared key and no password is stored (docs/multi-cluster.md) |
| **Between clusters** | Browse another Homestead cluster, check the two releases can talk, and move its containers and VMs here through shared backup storage - from the destination, or with Move to cluster from the workload's own menu |
| **Storage** | RWO/RWX volume creation, growth and guarded deletion, file browsing and editing, storage-class inventory and creation, usage, health, snapshots, backups and recurring jobs |
| **Hardware** | Host device browser and reusable mappings for iGPU, Coral, USB/PCIe and other devices |
| **Import** | Docker Compose files checked as you type, Unraid/Docker workload and appdata import, several folders across several volumes, measured sizing with a per-volume capacity preflight, byte-weighted progress, named failures, editable seed configuration |
| **Resources** | Every kind the cluster serves, custom resources included, with the API server's own columns; any object as YAML with its events, edited, deleted or created from YAML - what a Headlamp user reaches for |
| **Administration** | Direct URLs/breadcrumbs, persistent activity tray with cancel and roll back for every job, viewer/operator/admin roles, namespaces for your apps, appearance, thresholds and version details, and a configuration backup - settings, users, VIPs, IP addresses, shares and more in a passphrase-encrypted file - restored part by part |
| **App & alerts** | Installable on phones and desktops over HTTPS, with push notifications for outages, degraded storage and workloads, failed jobs, joining hosts and image updates |

## Install with Helm

Each release publishes a chart to GitHub's registry, with the node probe
included (switch it off with `nodeprobe.enabled=false`):

```bash
helm install homestead oci://ghcr.io/homestead-lab/charts/homestead -n homestead --create-namespace --set service.loadBalancerIP=192.0.2.242
```

On k3s with its built-in ServiceLB there is no address to choose - Homestead
answers on every node's own address - and storage defaults to the cluster's
class (`local-path`, or Longhorn once installed):

```bash
helm install homestead oci://ghcr.io/homestead-lab/charts/homestead -n homestead --create-namespace --set service.kubeVip=false
```

Homestead runs in its own namespace and deploys apps, shares and the probe to
`lab` (`workloadNamespace.name`), creating it if needed and keeping it if the
chart is ever uninstalled - as it keeps its own data volume. Values worth
knowing: `service.loadBalancerIP` (with `service.kubeVip`, on by default for
Harvester), `persistence.storageClass` and `storageClass` (empty: the
cluster's default), `cloudflareAccess.*`. `helm show values
oci://ghcr.io/homestead-lab/charts/homestead` lists them all. The chart is made
from the same manifests as `deploy/` by `scripts/render_chart.py`, so both
install the same thing; there is one Homestead per cluster.

## Installing with the manifest

On k3s the [one-line install](#one-line-install-and-node-doctor) does all of this for
you. This is applying `deploy/deploy.yaml` yourself - on Harvester, RKE2, or a
k3s or other cluster you already run.

### 1. Check storage

Homestead keeps its settings, history and cache on a 2 GiB volume - Longhorn
and ReadWriteMany by default. A tightly scoped init container assigns that
volume to Homestead's non-root UID on first start; the application container
itself remains non-root with a read-only root filesystem. Confirm the
StorageClass used in `deploy/deploy.yaml` exists:

```bash
kubectl get storageclass
```

The supplied manifest uses `longhorn`, the class Longhorn makes itself.
Without Longhorn - k3s's `local-path`, say - change `storageClassName` (and
the `STORAGE_CLASS` value) to that class and the claim to `ReadWriteOnce`;
otherwise the data claim stays Pending and Homestead never starts
(`kubectl describe pvc -n lab` shows why). The k3s script does both.

Longhorn's `longhorn` class asks for three copies. On a cluster with exactly
one host (one Kubernetes node and one Longhorn node) the leader lowers
Homestead's own data volume to one copy once Longhorn says another cannot be
placed and none is being rebuilt, so it reads healthy; no other volume, class
or Longhorn setting is changed. Once a second host can hold a copy,
`longhorn-r2` ("Longhorn, two copies") is the class to move Homestead's data
onto: **Settings > About > Redundancy** offers **Keep two copies**, which
makes it and opens the move. On k3s and RKE2 Homestead raises its own
volume's copies in place as hosts join.

App volumes on that one host read degraded for the same reason, and are
yours, so Homestead only offers: **Cluster > Health** lists them ("N volumes
ask for more copies than this cluster has hosts"), and an admin's
**Match copies to hosts** review lowers each listed volume to one copy. The
count each asked for is kept on it as `homestead.io/one-host-copies`, and
once a second host can hold copies the same row offers to put them back.
Neither changes a class or a Longhorn setting, so volumes made later ask for
their class's count and appear in the offer too. The dashboard banner, the
alert, the MQTT sensor **Volumes Short of Hosts** and the installer's doctor
say why such a volume is degraded.

**Cluster > Health** also names what storage leaves behind (it changes
nothing by itself):

- **Released volumes:** a volume whose claim was deleted while its class keeps
  the data (reclaim policy Retain), CDI's import scratch for one. Longhorn keeps
  its whole size allocated on each host with a copy until it is deleted. The
  row says how many there are, what they hold and on which hosts; its list
  gives each one's last claim, class, size and when it was released, and opens
  the reviewed delete for a Longhorn volume (admin), or **Remove old copy** for
  the original a storage-class change kept. Volumes of other drivers are named
  only: delete them with that storage's own tools. The delete is asked for by
  the volume's PV. When an app was deployed again with the same claim name, its
  review sets the Released volume beside the one the claim uses now (PV name and
  UID, phase, claim UID, Longhorn volume, what uses it), refuses unless they are
  plainly different volumes, and is confirmed by the Released volume's name; the
  delete is pinned to that PV's name, UID and version and never changes the
  current one. Such an app's card and details say how many old volumes of its
  claims still hold space, and how much, with the reviewed delete.
- **Stale iSCSI sessions:** when a host is lost while a Longhorn engine runs on
  it, the instance-manager is replaced, and the host keeps its iSCSI session to
  the old address once it comes back. A later attach of that volume on the host
  can fail in a loop (iscsiadm exit 32 on logout). The node probe lists each
  host's sessions from its read-only `/sys`, and a session to a Longhorn target
  whose address no instance-manager pod has now is named on its host, with the
  commands that end it there (`iscsiadm` logout, or removing the stale disk and
  record) or a restart of that host. Homestead runs nothing on the host for this.

A claim's class cannot change. On a cluster installed from an older manifest
that said `longhorn-r2`, check the claim first:

```bash
kubectl -n lab get pvc homestead-data
```

Only if its STATUS is `Pending` does it hold nothing: then
`kubectl -n lab delete pvc homestead-data` and apply again (or create
`longhorn-r2` first). **Never delete a `Bound` claim: that can lose
Homestead's data.** A Bound claim keeps its class and keeps working, and
in-app updates change only the image; to apply the manifest again over it,
set `storageClassName` back to the claim's class first.

### 2. Configure and install

Review these values in `deploy/deploy.yaml` before applying it:

- `image`: published image/tag to run;
- `storageClassName`: Longhorn StorageClass;
- `LB_IP` and `kube-vip.io/loadbalancerIPs`: Homestead's LAN address (with
  MetalLB, keep `LB_IP` and drop the kube-vip annotation; on k3s's ServiceLB
  drop both - Homestead answers on the nodes' own addresses);
- `DEFAULT_NS`: default namespace for newly created workloads.

Then install and wait for readiness:

```bash
kubectl apply -f deploy/deploy.yaml
kubectl -n lab rollout status deployment/homestead --timeout=5m
kubectl -n lab get deployment/homestead pvc/homestead-data service/homestead
```

Everything a new install creates is called `homestead`: the Deployment and its
containers, the ServiceAccount and roles, the `homestead-data` claim, the
Service, the ConfigMaps and Secrets it writes, and the `homestead.io/*`
annotation domain.

Open the Service address on port `8088`. The first visit creates the initial
administrator, with the one-time setup code from the Secret `homestead-setup`
in Homestead's namespace (the Helm notes give the command; `setupCode` sets it
ahead). Authentication is stored in a Kubernetes Secret, independently of the
container and Longhorn volume.

For a private fork/package, add an `imagePullSecrets` entry to the Deployment
and create a `docker-registry` secret using a classic GitHub token with only
`read:packages`. GitHub documents this in
[Working with the Container registry](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry).

### 3. Node telemetry and drive health

Kubernetes does not expose physical temperatures, host device inventory,
per-disk throughput, or SMART health. Homestead installs the node probe
automatically. To install it manually after an explicit opt-out:

```bash
kubectl apply -f deploy/nodeprobe.yaml
kubectl -n lab rollout status daemonset/homestead-nodeprobe --timeout=5m
```

The ordinary telemetry container mounts `/sys`, `/proc`, and `/dev` read-only,
drops all capabilities, runs as a non-root user, and uses a read-only root
filesystem. An isolated `smart` sidecar runs `smartctl` against physical host
drives. Because generic Kubernetes cannot grant an unknown, changing set of
block devices individually, that sidecar alone is privileged; it still has no
host PID, IPC, or network namespace, uses a read-only root filesystem, and
accepts test requests only when they carry a short-lived signature from the
Homestead backend. Remove the sidecar if SMART access is not wanted—the normal
temperature, device, and throughput telemetry keeps working.

Node detail shows drive identity, capacity, temperature, SMART health, error
counters, power-on hours, and per-disk read/write MB/s. Administrators can run
short or extended self-tests after an explicit confirmation; tests and their
progress remain in Activity through browser refreshes and Homestead restarts.
Settings → Monitoring controls temperature and media-error warnings.
USB/SATA bridges and virtual disks that do not expose SMART are labelled as
unsupported instead of being treated as failed drives.

Homestead works without either probe container. When the SMART sidecar is not
installed or cannot read a drive, the UI reports that state without degrading
the whole cluster.

### Guided setup

Open the book icon to work through setup. **LAN networks** under Access opens
Networking; **SMB** under Storage and backups opens its server settings and network
shares. These optional admin steps can be skipped for the cluster and revisited.
Completion is observed from a configured LAN attachment or an installed, enabled
SMB server; it does not prove client connectivity. Next advances without marking
a step complete, and Return to setup brings you back after configuring it.

### Import qcow2 and vmdk VM disks

Virtual machines → Import → **A disk image from a URL** uses KubeVirt CDI to stream an HTTP(S) disk image into a
new Longhorn PVC. CDI auto-detects and converts common QEMU formats including
qcow2, vmdk, raw, vdi, vhd, and vhdx. Homestead checks both the DataVolume and
PVC name before starting and never overwrites an existing disk. Optional
SHA-256/SHA-512 verification, CDI credential Secrets, and private-CA ConfigMaps
are supported.

Download/conversion progress survives page refreshes and Homestead restarts in
the Activity tray. When the DataVolume reaches `Succeeded`, choose **Create VM**
to attach that exact disk without another copy. An imported RWO disk already
referenced by a VM is not offered for a second attachment. Source URLs (which
may contain signed query parameters) are intentionally excluded from Homestead's
inventory and operation-history responses; Kubernetes administrators can still
read the source from the DataVolume itself.

URL disk imports and Unraid VM imports reclaim their own CDI staging and
scratch volumes, including work space provisioned by a `Retain` storage class.
The job stays active while Kubernetes finalizers and Longhorn finish removal;
its ownership record survives a Homestead restart. Completed VM disks keep
their selected storage policy. If disk copying succeeds but VM creation fails,
the completed disks are kept so you can create the VM from them.

An import cannot be retried with the same disk names until its cleanup finishes.
Homestead preserves storage if another workload uses it or ownership changes.
Volumes left by older imports without ownership records need a separate review
in **Volumes**; upgrading does not automatically delete them.

CDI must be installed in the cluster. Harvester includes it, and the supplied
RBAC permits Homestead to create and monitor DataVolumes while ordinary HTTP
credentials remain in namespace-scoped Kubernetes Secrets.

## App Store

The App Store reads the Community Applications catalogue - the templates behind
Unraid's Apps tab - and lists what can run as a container here. Plugins,
language packs and templates the catalogue has blacklisted, deprecated or
hidden are Unraid's own and are left out, so the listings match what Unraid
shows.

It opens on a front page laid out as Community Applications lays it out:

- **Spotlight** - the app the Unraid team picks each month, newest first, with
  the month and why it was picked;
- **Recently added** - the newest templates, in the order the feed added them;
- **Top trending** - the apps rising fastest in downloads;
- **Top performing** - the feed's best performers overall.

Each section has a page of its own, and search covers the whole catalogue.
Clicking an app opens its full page: the whole description, its maintainer and
whether the container is official, links to its project, support thread,
registry, read-me, video and Discord, the spotlight note, any comment from the
catalogue's moderators, what it requires, screenshots, and when it was added and
last updated. The same page shows Homestead's own review of the template - the
storage, network, dependency and hardware questions it will ask - before you
choose **Configure & deploy**.

### From template to workload

Homestead translates each template into Kubernetes ports, environment
variables, device hints, and explicit storage choices. Its compatibility
analyser is application-agnostic: port/protocol patterns determine network
intent, path and description semantics distinguish config/data/media/cache,
variable metadata identifies secrets, options, and external dependencies, and
requests for container-runtime sockets are blocked for a Kubernetes-specific
design. These rules apply to every catalogue image rather than a list of named
apps.

Public catalogue password defaults are discarded and regenerated locally.
Secret values are masked in manifest previews. Template option lists become
select controls, and the same storage, network, dependency, and hardware review
is used whether deployment begins in App Store or directly from Deploy. An image
given without a tag is deployed as `:latest`, which is what Docker would pull;
the form shows the fully resolved registry, repository and tag without rewriting
the template. This also disambiguates legitimate names such as the
`openspeedtest/latest` repository, whose default pull ends in `latest:latest`.
Plex, Pi-hole, and Nextcloud are release validation examples, not special-case
profiles.

### Choosing the catalogue

**Settings → Connections → App Store catalogue** points the App Store at any feed in the
Community Applications format - a mirror, or your own list of templates - and
**Use Community Applications** goes back to the public one. The App Store says
which feed it is reading. `COMMUNITY_CATALOG_URL` sets the default for a whole
deployment.

### Community catalogue data notice

The catalogue adapter reads the public Community Applications feed from
`Squidly271/AppFeed` at runtime, unless another feed is set; catalogue content
is not bundled into the Homestead image or repository. Requests identify
Homestead and results are cached for six hours. Homestead links to and credits
the upstream source, links each app to its own project and support pages, and
does not use Unraid logos or imply endorsement.

As of 20 September 2026, GitHub reports no declared repository license for the
`AppFeed` repository. The Community Applications plugin source contains GPLv2
headers, but that alone does not establish a license for generated feed metadata,
listing descriptions, or icons. Operators redistributing or commercially hosting
the catalogue should obtain permission from its maintainers/Lime Technology or
configure a feed whose reuse terms are explicit.

## Helm

**Helm** lists every Helm release in the cluster - chart and app version,
status, revision, when it last changed - whoever installed it. Helm keeps each
revision in a Secret of its own, and that record is the same whether a person,
Rancher, Fleet or RKE2 ran Helm, so reading it misses nothing. A release opens
to the values it was installed with, the chart's notes, its history and the
objects it made. The platform's own releases (Harvester, Rancher, Longhorn and
the like) are hidden until asked for.

**Install chart** searches Artifact Hub, shows the chart's versions and its
default values beside yours, and installs it as a `HelmChart` object for the
Helm controller RKE2 already runs: Homestead carries no Helm of its own, and a
chart it installed is an ordinary object anyone can see with kubectl. Changing
the version or values of such a release upgrades it; uninstalling removes the
object and the controller removes what the chart made. A repository can also be
entered by hand, including an `oci://` registry. Releases installed some other
way are shown, not changed - whatever installed them would change them back.
Installing, upgrading and uninstalling are admin actions, followed in the job
tray.

## Resources

Homestead's own pages cover what a homelab mostly does; **Cluster → Resources**
covers the rest, for anyone used to Headlamp, Lens or kubectl. It lists every
kind the API server serves - built in, Harvester's, Longhorn's, KubeVirt's and
any custom resource - grouped as Headlamp groups them (Workloads, Network,
Storage, Configuration, Access, Cluster, Custom resources). Each kind is listed
with the columns the API server itself prints for it, the ones `kubectl get`
shows, so a custom resource gets its own columns too. An object opens as YAML,
without the server's bookkeeping (managed fields, last-applied), with its
recent events, and a pod with its logs.

Admins can edit an object's YAML and save it - saved as a replace carrying the
version it was read at, so a change made elsewhere meanwhile is refused rather
than overwritten - delete one after typing its name, or create objects from
pasted YAML, several documents at once. Secrets are listed with their keys;
their values are sent only when an admin asks to reveal them. To serve this,
Homestead's role reads every kind and can change any; that was already
possible through its permission to extend its own role, and is now stated
plainly in `deploy/rbac.yaml`.

## Networking and virtual IPs

Networking reconciles Kubernetes Services, EndpointSlices, Ingresses, node
addresses, kube-vip status, and Harvester IP pools in one view. It shows the
live path from each VIP and listener through its Service to ready pod endpoints,
including the owning node and a direct access link where the protocol is
browser-friendly.

The **Address map** (`homestead_vips.py`) groups every address by the node
answering for it: the node's own addresses, and each VIP whose kube-vip lease
that node holds (per Service, the shared `kube-vip.io/leaseName` lease, or
`plndr-svcs-lock`). An address is reachable only when a node announces it and
its Services carry it in `status.loadBalancer.ingress`, which kube-proxy builds
its rules from. States: working, not reachable (announced, not carried), no
node answers (endpoints ready, not announced), nothing running, port taken
(ServiceLB). On k3s 1.26.2 and later, where ServiceLB runs beside kube-vip
(and on RKE2 with ServiceLB on), ServiceLB empties the status of the kube-vip
Services too, although they carry kube-vip's `loadBalancerClass`: on every
change to a Service's EndpointSlices (a pod restart, a rollout) and on every
resync, every 10 hours, each time with an `UnAvailableLoadBalancer` event.
kube-vip (read up to 1.2.4) writes a Service's status only when it takes the
Service or wins its lease, so it does not write it back. The leader looks every
5 seconds, with a full pass every 30, and writes the missing status back where
a live lease shows a node answering, logs it, and shows it on the page.
Meanwhile new connections to some ports of the address can fail: about 2
seconds, measured at one resync. An address still unreachable after five
minutes raises an alert. Node cards and the Architecture view show the same
placement.

**Expose workload** creates either a cluster-only Service or a LAN-facing
LoadBalancer Service. Automatic allocation chooses an unused IPv4 address from
a visible Harvester IP pool; shared allocation reuses Homestead's VIP only when
the protocol/port tuple is free; manual allocation validates the address and
warns when it is outside the configured pools. Every flow shows a review plan
and collision check before Kubernetes is changed. Homestead deliberately
reconciles the pool against live Services and node addresses because a manually
requested kube-vip address may not be reflected in an IPPool's reported free
count.

The supplied RBAC is read-only for EndpointSlices, Ingresses, and Harvester IP
pools. Service creation uses the existing Service permission and copies the
selected Deployment's selector from the server rather than trusting browser
input.

### Virtual IPs

kube-vip announces whatever address a Service asks for, and a plain Harvester
install has nothing handing addresses out. **Networking → Virtual IPs →
＋ Add virtual IP** keeps addresses for Homestead to give to Services - one, or a
range of up to 64, with a label saying what they are for. Keep them outside
your router's DHCP range. Automatic VIPs come from these first, then from any
Harvester IP pool, and the **Specific virtual IP** picker on Deploy, Import and
elsewhere lists them by label. Node addresses and addresses already recorded
as a device under IP addresses are refused, and a VIP can be let go only while
nothing uses it. They appear under IP addresses as VIPs too.

The first network share installs Samba, and asks which address it answers on;
Settings → Hardware and storage → Add-ons manages the SMB server afterwards. Samba is put in place
before anything of the share is made, so a share that cannot be served leaves
nothing behind.

### Workload firewall policies

**Networking → Firewall** manages Kubernetes NetworkPolicies for individual
workloads. Admins can use presets, choose allowed IP ranges or namespace peers,
set inbound/outbound ports, and review affected pods and overlapping policies
before applying. Viewer and operator roles can inspect policies. Editing and
removal use resource identity and revision checks; externally managed or
unsupported policies are inspect-only.

Enforcement depends on the network provider and must be verified with real
traffic. Host traffic and VM LAN/Multus interfaces require separate firewalls.
See [the firewall guide](wiki/Networking.md#workload-firewall) for policy
semantics, DNS exceptions, and backup scope.

### IP addresses

Networking's **IP addresses** section keeps, per subnet, what lives at each
address: a name, the MAC, how it gets the address (static, DHCP reservation,
DHCP, held for later, network gear), a device category (router or firewall,
switch, access point, server, NAS, IoT, CCTV, printer, computer, phone, TV or
media, other) shown as an icon, an owner, tags and notes. What the cluster
uses - node addresses, load balancer VIPs, Harvester's VIP pools - is merged
in live and cannot be edited here. Each subnet shows how much is used, its DHCP
range, and the next addresses free for static use outside DHCP and the VIP
pools. A static address or a VIP inside the DHCP range is flagged, as is a
Harvester VIP pool overlapping it: the DHCP server may hand those addresses to
something else.

**Scan now** probes every address in the subnet from Homestead's pod with TCP
connections to common ports - a refused connection proves a host as well as
an accepted one - and adds reverse DNS; a host that answers but is not
documented is flagged. Tick addresses to set a category, kind, tag or owner on
all of them at once, or forget them. The runs of free addresses between
documented ones show as dividers that open to list each free address, with
how much of the run is inside the DHCP range, and any one can be documented
from there. **Export CSV** downloads the subnet; **Import CSV** documents
addresses from a spreadsheet (a template is offered): a blank cell leaves what
is recorded, unknown columns are skipped so an export imports back, and every
row is checked before anything is written.

**UniFi** is optional: without it the tab works from scans and what you write,
and shows nothing of UniFi. Connected under **Settings → Connections → UniFi
Network**, it brings in what a UniFi Network controller knows, read-only: its
clients and devices with their MACs, the reserved (fixed) IPs even for clients
that are offline, and its networks, whose DHCP range, gateway and VLAN fill in
a matching subnet or are offered as new ones. UniFi's nickname and hostname
for each client are kept beside the name you give an address, never over it.
UniFi devices get a category from their model (switches, access points,
gateways, cameras). It uses an API key from the console (Settings → Control
Plane → Integrations), kept in the `homestead-unifi` Secret; reservations and
networks come from the controller's classic API, and the sync says so if the
key is not allowed there. **Disconnect** deletes the key and hides everything
UniFi supplied. The rest lives in the `homestead-ipam` ConfigMap.

## Cluster health and node onboarding

System → **Cluster** separates platform health from application health. It
shows the k3s, RKE2 or Harvester version, control-plane readiness, etcd
quorum and failure margin, node roles and pressure conditions, observed core
services, certificate-signing requests, and platform warning events from the
last 24 hours. Partial RBAC or API availability is reported per section instead
of hiding the rest of the page.

### Adding a host

On **k3s and RKE2**, **Add a host** on the Cluster page gives the commands to
run on the new machine - one for a worker, one for another server - with this
cluster's server address and version filled in, and where on a server to find
the join token (Homestead never reads it). A machine made with the k3s script
joins with the script's `agent` or `join`.

On **Harvester**, **Add a host** is a guide to Harvester's own installer.
An unattended install needs the new machine's install disk and network card
named in advance, and those are only known once the machine is in front of
you, so you choose them in the installer; the guide covers the rest:

1. **The ISO** - a direct link to the Harvester release this cluster runs, for
   its CPU architecture, with its checksums. Write it to a USB stick (Rufus in
   DD mode, or balenaEtcher) or mount it from the server's BMC.
2. **The cluster token** - Homestead never reads or stores it. The guide gives
   the two commands that print it on a management node, with that node's
   address filled in.
3. **Each installer screen** - join an existing cluster, the node role (with
   how many management nodes the cluster already has), disks, hostname (the
   next free name), management network, and the values Homestead reads from the
   cluster: its VIP, NTP servers and proxy.
4. **Watching it join** - the new host appears in the guide as soon as
   Harvester registers it, and again when it is Ready.

### Removing a host

**Remove from cluster** (host actions, or the cleanup list on the Cluster page)
checks first: a Ready node is refused, because a running node registers itself
again - on the host come draining it and k3s's uninstall script
(`k3s-agent-uninstall.sh`, or `k3s-uninstall.sh` on a server), RKE2's
`rke2-uninstall.sh`, or on Harvester maintenance mode and its RKE2 uninstall;
the page gives the right one. Removing
the last control-plane node, or one without which etcd loses quorum, is refused;
volumes with no healthy copy on another host must be given up explicitly. A copy
counts only when Longhorn has it whole, its host is in the cluster and Ready, and
Longhorn reports that host and the disk with the copy as Ready. One still being
rebuilt, on a host that is also down, or on a failed disk does not. A host or
disk that only takes no new copies still counts. The review
says why each one does not count. A host that is down may come back, so waiting
for it is safer than accepting the loss. When the hosts, the disks or the volume copies
cannot be read, or Longhorn does not give the state this depends on, the check fails instead of showing that nothing is lost. It
then follows the platform's order: Longhorn stops scheduling there, the
Kubernetes node is deleted (k3s and RKE2 drop its etcd membership), then - on
Harvester - its Cluster API machine, then Longhorn's node record once no
replicas are listed on it.

A host that is **gone for good** - dead and never coming back - can be removed
that way too. Nothing then waits on it: the pods and VMs still bound to it are
force-stopped so they start on other hosts, its volume attachments are
released so those volumes can attach elsewhere, the replica records Longhorn
keeps for it are deleted so it rebuilds them from the remaining copies, and a
Cluster API machine whose deletion hangs on the missing host has its finalizers
cleared. The copies are read again just before their records are deleted. The
record of a volume with no healthy copy on another host is kept, and so is one
Longhorn refuses to delete: the removal still finishes, and its log names them.

A saved disk job on the host - a V2 disk preparation, a storage allocation,
Longhorn runtime maintenance, a disk retire still running, or a V2 cleanup with
a row for it - is named in the check. Such a job holds the host's disks, and
most of these can't be cancelled once started (a disk retire can be rolled
back early), so the standard removal is refused while one is saved: a host
that may come back keeps its job's chance to resume. Gone for good removes it
only once the person ticks that the job stays, and will keep blocking Longhorn
upgrades, shutdown and OS rollouts until it ends: a V2 disk preparation,
storage allocation or runtime maintenance until you end it from Jobs once the
host is removed; a disk retire until it fails by itself once Longhorn's record
of the host is deleted; a V2 cleanup until its next round refuses on the
changed hosts, lets go of the hosts it cordoned and fails - or, if it staged a
RAM release on another host, until that host has restarted. The job is not changed, and
the removal's log says so. The check is made
again under the job lock when the removal starts, and the lock is held until
the node is deleted, so a job that checks the host when it starts cannot be
saved in between.

The Cluster page also lists leftovers - machines with no node or stuck
deleting, Longhorn nodes with no host - to delete, or force, one at a time.

Certificate monitoring is read-only. The supplied ClusterRole may list
Kubernetes certificate-signing requests but cannot approve them, and Homestead
never returns CSR bodies, issued certificates, or private keys to the browser.

### Harvester releases and upgrades

The Cluster page lists what there is to upgrade to: the newest stable Harvester
release and the newest test build (release candidates and development builds
newer than that), each with its release notes, from Harvester's GitHub
releases checked at most hourly. A version this cluster's Harvester itself
lists is marked **offered by Harvester** - only those get an Upgrade button in
Harvester's dashboard, often a few days after release; a test build never
does.

Homestead does not start upgrades: one rewrites every host, and that belongs
in Harvester's own dashboard. It follows one instead. While an upgrade runs,
the card shows each stage - upgrade image, package repository, node
preparation, system services, nodes - and each host's state, and the last
upgrade stays shown once it has finished or failed. With notifications on,
an upgrade starting, finishing or failing is announced, as is a new stable
release (under Updates). Reading this needs the `versions` and `upgrades`
resources in `harvesterhci.io`, which Homestead's permissions include.

## Publishing through a Cloudflare Tunnel

Homestead can deploy, delete, open shells in and power off anything in the
cluster, so treat a published hostname as a way into the whole cluster:

- **Put Cloudflare Access in front**, with an allow policy for named people and
  a second factor. Homestead's own sign-in stays on as the second lock.
- **Set `CF_ACCESS_TEAM_DOMAIN` and `CF_ACCESS_AUD`** on the Deployment. Homestead
  then checks Access's signature on every request that came through Cloudflare
  and refuses the rest, so an Access bypass rule or a policy on the wrong
  hostname does not quietly publish it.
- **Point the tunnel at the Service inside the cluster** -
  `http://homestead.lab.svc:8088` with the supplied manifest - not at the LAN
  VIP, and run `cloudflared` in the cluster.
- **Finish setup on the LAN first.** Creating the first administrator is refused
  through the tunnel.

Every response forbids framing and scripts from elsewhere, sessions are signed and
`Secure` behind TLS, requests over 8 MB are refused, and sign-in attempts are
limited per account and per person: the one (or the service token) in the
verified Access token, not the address Cloudflare reports.

## Long-term stats

The Dashboard's charts cover the last hour, sampled every thirty seconds and
saved in a small `history-live.json` buffer on the data volume. They survive
Homestead restarting and are shared by its replicas. Its **Over time** card covers up to
ninety days: cluster CPU and RAM (average and peak), network in and out,
workload pods, and each node's availability - the share of samples it was
Ready - with its average CPU and RAM. Homestead records a sample every five
minutes whether or not a browser is open (the leading replica does, in the
background), keeps them for two days, and keeps hourly averages and peaks for
ninety, in `history.json` on its data volume - a few hundred kilobytes at most.
Longer ranges include the current hour's average and peak as samples arrive.
The live charts keep refreshing while longer history loads; a failed history
request keeps the existing charts and retries on the next refresh.
It answers "was it busy last week?" and "has a node been dropping out?";
Harvester's own monitoring (Prometheus and Grafana) is there for anything
deeper.

Each container's CPU and memory is read from metrics-server every five
minutes as well, by the leading replica, and kept as a small histogram a day
for fourteen days in `usage.json`; Edit suggests reservations from the last
seven (see [Containers](wiki/Containers.md)).

## MQTT and Home Assistant

**Settings → Monitoring** publishes cluster and node stats to an MQTT broker, with
Home Assistant discovery: nodes ready, volumes degraded or faulted, pods
running and failing, VMs, cluster health, CPU and RAM for the cluster, and for
each node its CPU, RAM, network in and out, pods, VMs, workloads and status.
The topics are `harvester/cluster/state` and `harvester/node/<node>/state`
by default, and the entity names and unique ids stay the same from release to
release, so Home Assistant keeps its entities and their history. Availability follows Homestead: the broker marks the entities unavailable
if Homestead stops without saying goodbye. MQTT 3.1.1 is spoken directly, with
optional username, password (kept in a Secret) and TLS, and only the leading
replica publishes. **Test connection** checks the broker, and **What is
published** shows the messages.

## Installing the app and getting notifications

Opened over HTTPS — through a Cloudflare Tunnel, or a reverse proxy with a
certificate — Homestead can be installed as an app, and can notify each device
when something needs you, even with Homestead closed. Browsers offer neither on
a plain-HTTP LAN address; Settings says so there instead.

1. Open Homestead's `https://` address. Chrome and Edge offer **Install app** in
   Settings; on iPhone and iPad (iOS 16.4 or later), tap Share → **Add to Home
   Screen** and open Homestead from the Home Screen, since iOS delivers
   notifications only to installed web apps.
2. In **Settings → Personal → Notifications on this device**, choose **Turn on
   notifications** and pick what this device hears about:

| Kind | What it covers |
|---|---|
| Outages | a node not Ready, a volume faulted, a drive failing SMART |
| Degraded | a volume rebuilding a replica, a workload not ready after its start-up grace |
| Failed jobs | anything in the activity tray that ends in failure |
| Hosts joining | a new host registering with the cluster, and becoming Ready |
| Image updates | a newer image for a workload (off by default; checked twice a day) |
| AI agents | an AI agent is waiting for someone to approve a request |

A problem is announced once it has lasted a minute, so restarts and rollouts do
not buzz a phone, and announced again when it is over; the second notification
replaces the first. **Send a test** checks the whole path.

How it works: pushes carry nothing. Encrypting a payload needs a crypto library
Homestead does not have, so Homestead sends an empty push signed with its VAPID
key (kept in `DATA_DIR`), and the app's service worker then fetches what
happened over its own signed-in connection. Nothing about the cluster passes
through Google's, Mozilla's or Apple's push service. If the session has expired,
the notification just says to open Homestead and sign in. Signing out on a
device stops its notifications; so does removing its user.

Homestead needs to reach the push services on the internet (for example
`fcm.googleapis.com`, `updates.push.services.mozilla.com`, `web.push.apple.com`,
`*.notify.windows.com`); it POSTs only to those hosts. Behind Cloudflare Access,
the manifest and icons are served without Access's signature so the browser can
install the app; if installation still fails, add an Access **Bypass** policy for
`/manifest.webmanifest` and `/icons/*`.

## AI agents (MCP)

Homestead has an MCP server at `POST /mcp` (Streamable HTTP, stateless JSON-RPC)
so agents such as Claude Code can manage the cluster. It is off by default: an
administrator turns on **AI agents (MCP)** in Settings → Users and access, and `/mcp`
answers `404` while it is off.

It is reached only with an [API key](wiki/API.md) made with **Allow AI agents
(MCP)** ticked, in the `Authorization: Bearer` header. Besides `read`,
`containers:control` and `vms:control`, MCP keys can hold `logs:read`,
`containers:manage`, `vms:manage` and `storage:manage`; the tools a key sees
follow its scopes, and it acts as an operator at most. Changes are previewed
before they are applied. Deletes, snapshot reverts, restores, backup deletes,
storage class changes and changes that need an administrator become requests,
shown in the bell, pushed to devices (the "AI agents" notification kind) and
approved on the `/agents` page; they expire after 30 minutes. Every key call is
audited for 30 days.

The [AI agents](wiki/AI-agents.md) page has the tool list, how to connect a
client, and troubleshooting.

## Homestead's own health

**Settings → Homestead** shows whether the parts that work in the background are
working, refreshed every 15 seconds while it is open: how quickly the
Kubernetes API answers, each copy of Homestead and which one leads, every
background task (live charts, alerts, long-term stats, app usage history,
rebalance after a host returns, hardware detection, cluster moves) with when it last did its work and its last error, the node
probe (nodes running it, reporting, and with drive health), SMB status, the
permissions check, backup storage and MQTT. A background task that keeps
failing (three rounds in a row, two for a task that runs every half hour or
less often, for at least 5 minutes) or stops also raises
an alert (**Homestead tasks**, in [notifications](notifications.md)), critical
for Jobs and Alerts; a hung Alerts task cannot raise its own, and is handed
over instead (see Redundancy). At
start-up the permissions check, the node probe upgrade and the update
strategy are tried again, from 30 seconds apart up to 10 minutes apart, until
the Kubernetes API answers. SMB can be switched off from Settings → Hardware and storage → Add-ons -
shares stop being served, and their volumes, settings and passwords are kept -
and on again, which installs it if the cluster has none.

A VM whose disk has waited to start downloading for more than three minutes
says why, from CDI's importer pod and the claims it waits on.

## Redundancy: more than one Homestead

**Settings → Homestead → Copies** sets how many copies of Homestead run, one
to three. With two or more, spread over different nodes where the scheduler
can, a node failure leaves another copy already answering: the Service drops
the dead one, and nothing waits for Kubernetes to start a replacement.

The copies share the RWX data volume. Work that must happen once - raising
alerts and sending push notifications, advancing moves between clusters - is
done by a leader, elected with a Kubernetes Lease (`homestead-leader`) the
way Kubernetes' own controllers elect theirs; if the leader's node dies the
lease runs out and another copy takes over within about fifteen seconds, and
a copy shutting down hands it over at once. A leader whose Alerts or Jobs
task hangs - has not finished a round, failed or not, for ten of its periods
and at least 5 minutes - hands it over too; with one copy it takes it back
about fifteen seconds later. A task that finishes its rounds but fails them
keeps the lease, since another copy would fail the same way; its alert says so. Files on the data volume that are
read and written back - job records, alert history, push subscriptions,
moves - are changed under a lock every copy honours (an `flock` on the shared
volume, which Longhorn's NFS-backed RWX volumes carry between pods), and
written through temporary files of their own. Sign-ins are signed tokens, so
any copy accepts them. Updates roll one copy at a time, so an update no
longer takes Homestead away either: a copy that is stopping leaves the Service
first, answering for 5 more seconds while a new copy takes over, then takes no
new request and finishes the ones in flight (up to 20 seconds) before it exits,
all inside the pod's 30 seconds. With one copy that is replaced rather than
rolled (the Recreate strategy), it does not wait the 5 seconds.

Job-history writes require a working shared filesystem lock; lock failures do
not fall back to a process-local lock. On Linux, Homestead flushes the file and
its replacement directory entry before acknowledging the journal write. A corrupt,
unreadable or unexpectedly missing job store stops job changes instead of being
treated as an empty queue. The persistent `.operations-v2-initialized.json` marker
distinguishes a new installation from a lost `operations-v2.json` file.

New jobs use `operations-v2.json`, isolated from the `operations.json` file used
by older releases. This stops old pollers, history pruning and **Clear finished**
from overwriting newer recovery records during an upgrade. The current UI reads
both stores; existing jobs stay in their original store rather than being moved
away from a worker that may still be running. Progress on a new job does not
rewrite unchanged legacy history. Duplicate identities across the stores fail
closed instead of choosing one copy. These are separate job histories, not one
cross-file transaction.

Finish upgrading every Homestead replica before making VM changes. An older
replica still has its old API behavior and cannot display or manage new jobs.
Downgrading does not cancel newer operations: retain both stores and upgrade
again to inspect those jobs. Do not copy newer records into the legacy file or
delete either history to force a retry. Verify mixed-version behavior on a
disposable deployment before relying on a rolling upgrade with active jobs.

If job-history access fails, restore the data-volume connection and permissions
first. Preserve `operations-v2.json` and `operations.json`, their initialization markers, the
`vm-power-approvals.json` ledger and `.vm-power-approvals-initialized.json` marker,
and any temporary files for recovery; do not delete them to make a failed action retry. Inspect the
actual cluster resources before restoring a consistent backup of the job store.
These checks protect the journal, but do not make Kubernetes mutations atomic or
prove cross-node locking/failover on a particular storage backend. Validate that
behavior on disposable resources before relying on a custom RWX backend.

VM capacity reviews include launcher network devices (`tun`/`vhost-net`),
Multus-annotated device pools and registered binding helpers. Two interfaces or
VMs using the same finite device pool each need an allocation. Missing devices,
unregistered bindings, unresolved SR-IOV requirements and disallowed passthrough
resources cannot be waived with the memory-warning checkbox. Network definitions
and hook dependencies are bound to their Kubernetes UID/version and rechecked.

The estimate also includes console, container-disk, filesystem and hook helpers,
their configured support-container requests/limits, and known probe/passthrough/
TPM/SEV overhead. Unbounded hooks remain visible as warnings. These are planning
estimates, not an exact renderer for every KubeVirt version or a resource
reservation. Physical CNI/bridge/link readiness and injected helpers still require
separate validation. NUMA locality requires the opt-in checks described below;
dynamic resource claims and unverified NUMA device locality are blocked.
Explicit memory-pressure overrides remain available; hardware blockers do not.

High-vCPU VMs also receive a CPU/thread/process RAM allowance, including graphics
and Guaranteed-QoS headroom; it is not written as a memory request or limit.
Supplemental IO-thread CPU and isolated-emulator parity are included. The observed
KubeVirt version selects the verified 1.6–1.9 CPU rule; older, vendor, unknown or
changing versions use an explicitly labelled conservative IO-thread allowance.
A target version alone is not evidence of the running renderer. Configuration
identity/version changes invalidate approval. Actual launcher behavior still needs
validation on the installed KubeVirt version; a preflight is not a reservation.

Persistent TPM/EFI and active changed-block-tracking state can require a separate
KubeVirt-managed filesystem PVC. Reviews discover legacy names and labelled
claims, require this VM's controller UID, bind the PVC/PV identities and include
volume topology and other writers in placement. Missing state reported by an
existing instance, mismatched owners, ambiguous claims, lost volumes and unfinished
migration handoffs block the action. Homestead never adopts or deletes these
claims as part of admission. Fresh-state reviews show the observed storage-class/
profile choice and warn that initialization is not recovery; a stopped VM's full
history cannot be inferred from its current status. The planned claim is only a
placement placeholder: KubeVirt provisions it, and provisioning is not guaranteed.
Starting or editing an existing stopped VM with no state PVC requires a separate
fresh-state acknowledgement and its exact typed name, independently of memory
overrides. The job records that consent; it never claims the old state was
recovered. Known missing state on a running instance and ownership/binding
conflicts remain non-overridable. No state volume is deleted or adopted.

Automatic backup-tracking selectors use the VM's outer labels OR its namespace
labels. Namespace identity/version is bound to the review, and VM label changes
cannot skip admission as cosmetic edits. The observed KubeVirt version and feature
gates determine known persistent-state/backup defaults; unknown builds are called
out. Resume checks the existing instance, not future-instance selectors. Selecting
backup tracking does not configure a backup target or prove recoverability.

Reviewed VM creation and edits record a job before creating or changing images,
login Secrets, claims or the VM. Each resource write has a durable intent and an
acknowledged UID/version receipt; the journal contains no cloud-init, credentials
or request bodies. A completed save means Kubernetes acknowledged the configuration,
not that the guest or its applications are ready. Consumed create/edit approvals
share the permanently retained `vm-power-approvals.json` ledger despite its historical
filename. Replaying an approval cannot send the same change again.

For an interrupted or uncertain save, open **Recent jobs → Inspect save outcome**.
An admin can compare recorded and current resource identities, then type the VM
name and acknowledge the possible late effect to resolve tracking as **unknown**.
This is blocked while a dispatcher is active and requires a fresh review if an
observed identity/version changes. It does not delete partial resources, retry a
save, adopt replacement resources, or prove an earlier request failed. Resources
remain for inspection; Kubernetes may still apply an earlier request late. The
old approval stays consumed, and a new change requires its own review. Until
inspection resolves tracking, another reviewed save/start/restart/resume for that
VM is blocked; emergency stop remains available independently.

New k3s clusters default to the Ubuntu 26.04.1 LTS minimal amd64 cloud image,
using Canonical's released `20260827` build with UEFI firmware. The browser and
API use the same default; cached images remain available for explicit selection.
An existing Ubuntu image does not override the default merely because of its name.
Other image URLs and Harvester image choices retain their existing boot defaults.

New reviewed k3s VM batches use the same journal across all their resource writes.
**Check batch outcome** lists every planned VM (including ones never sent),
plus the image, Secret and claim targets that were attempted. Confirm the batch
name, not a single VM's name. Inspection takes the dispatcher's shared lock and
rechecks resource identities/versions; it cannot resolve a batch while a sender
is active. Earlier accepted writes and uncertain targets are retained without
cleanup, automatic resume or replay. A fresh batch or individual reviewed VM
action cannot overlap an unresolved batch target. Legacy jobs remain tracking-only
and are not given invented receipts or automatic deletion rights.

New batches install a small Python readiness probe through cloud-init. KubeVirt
runs it through the QEMU guest agent; it is a **readiness** probe, never a liveness
probe that restarts a guest. Every server queries its local k3s API using its own
CA and client certificate. Credentials stay inside the guest: no exported
kubeconfig, additional listener, SSH connection or unverified HTTP callback.

The bootstrap check verifies the planned node names, firmware UUIDs, LAN addresses,
roles, Ready conditions and fresh node leases, plus the requested Homestead,
Longhorn and optional KubeVirt/CDI components. A config-bound completion marker
stays in each guest. Afterwards the probe checks its own identity and active k3s
service; servers also check their local API, own Ready condition and fresh lease.
This avoids permanently locking the cluster to its original workers/add-ons.
Completion means bootstrap checks passed on every guest and those local readiness
checks pass—not that every component remains healthy forever or failover was tested.

The parent verifies each created VM UID, owned instance, pinned probe/firmware
settings and original cloud-init Secret UID/content hash through the host Kubernetes
API. Its guest agent must be connected and the instance Running, Ready and not
paused, with a fresh host heartbeat. Operation records contain only public settings,
hashes and identity receipts, never the bootstrap Secret or guest credentials.
Missing guest-agent/Python support, failed installation, unavailable observations or
changed identities cannot become success merely because a TCP port answers. Check
the job and guest console (`/var/log/homestead-k3s.log`) if verification times out.

These checks trust the host control plane and guest root; they are not remote
attestation or proof against a compromised guest. They verify installation and
current local readiness, not future HA or safe simultaneous host failures. Use
ongoing cluster health monitoring and a disposable failover rehearsal for those.
Older reviewed batches without the probe contract remain explicitly unverified
until inspection or timeout. Resolving tracking never proves installation succeeded,
deletes resources or frees IP records; guest installation may continue.

Copies on different nodes all mount Homestead's data claim, so more than one
copy needs a claim every node can mount: ReadWriteMany on a class Longhorn
serves through its share manager. A migratable class - Harvester's own, or a
`longhorn-r2` someone made migratable - gives a VM-disk volume only one node
can mount, and a copy on a second node would wait forever. Redundancy says so
and offers **Move data**.
Choose the destination class, prepare the new volume, then review and confirm
the downtime. Host choices and capacity details are available under Details.
Local-path and unknown storage drivers use single-node RWO; a known shareable
driver such as non-migratable Longhorn can use RWX.

Copies of the data itself are Longhorn's. `data_copies` in
`GET /api/self/health` and `GET /api/self/replicas` says how many Homestead's
data volume has and whether the cluster can keep two: `can-keep-two` once it
has one copy and two hosts Longhorn stores on have room for its size
(`rising` on k3s and RKE2, which raise it in place within a minute;
`single-host`, `ok`, `n/a` on Harvester and other storage, or `unknown` with
an `error` when something could not be read, which Cluster Health and
Redundancy show). Then Cluster Health and Redundancy offer **Keep two
copies**: `POST /api/self/data/two-copies` (admin) makes `longhorn-r2` - two
copies on different hosts (`replicaSoftAntiAffinity: disabled`), not
migratable, Retain - when the cluster has none, refuses an existing one that
keeps fewer than two copies, is migratable, lets copies share a host, has a
`nodeSelector` or is not Longhorn's, and starts nothing. The page then opens
**Move data** with `longhorn-r2` picked, and the move is prepared and
confirmed as above. When the data's own class already keeps two copies
(`action: "raise"`), the call instead raises the volume to two copies in
place: no move and no outage.

An independent helper stops Homestead, waits for its pods to release the source,
copies and verifies the files and metadata, releases the copy mounts, then starts
Homestead on the new claim. Progress stays at the same address; no extra VIP or
login is needed in the browser that confirmed the move. Completion checks the
actual application's readiness. Temporary helpers are removed by recorded UID;
**both data claims are kept** until you choose to remove an unused one.

If preparation is interrupted **before handoff**, the original mount is verified
and the recovery screen offers **Keep original volume** to an authenticated admin.
This permanently abandons that preparation; it is not a rollback after copying.
Once handoff is acknowledged, unknown writes, worker loss or failed checks hold
the move for inspection. Do not start the old copy, delete the handoff ConfigMap
or remove data-move receipts to bypass a hold. Uncertain helper creation/deletion
also needs inspection; a successful data move does not prove cleanup succeeded.
An expired administrator session during pre-handoff recovery requires cluster
administrator assistance rather than allowing a status token to change data.

Finish upgrading all replicas before a move and take a backup first. The flow
does not force-detach volumes or fence an unreachable host; local-path storage
does not become highly available by moving it. External writers and manual
cluster changes are outside Homestead's write barrier. A rollout that stalls shows
why - a volume that will not attach or mount, or a pod that cannot be placed -
beside the pod.

## Updating Homestead

Homestead appears in its own Containers page. **Check images** compares the running
digest with GHCR, and a newer stable semver tag is suggested when one exists.
Installing the update pins the selected manifest digest, watches Deployment and
pod readiness, and keeps the previous digest for one-click rollback. The UI
automatically reconnects while Homestead replaces itself.

Available updates and registry-check failures also appear in the global header
without repeated alert noise. Settings → Container image update policy supports
notify-only, explicit operator approval, or a UTC maintenance window. These
rules are enforced by the server, every rollout still requires acknowledgement,
and semantic-version discovery never silently crosses a major release. Image
pulls, updates, and rollbacks remain visible in the persistent Activity tray
through browser refreshes and Homestead restarts.

Every job has **Log**: each step it has taken, with the time, and - where
there is one - the output of what does its work, following along while it
runs: an import's or storage move's copy, a Helm or backup run, a rollout's
newest pod (its events and log), CDI's importer, and each node's console as a
k3s cluster installs itself.

Workload renames are separately reviewed, name-only jobs. They wait for the
original pods to terminate and recheck placement before starting the replacement.
Service addresses, volumes and existing service-selector labels are preserved.
Failures retain resources without automatic rollback or replay; inspect both
names before starting either. Admin recovery only acknowledges the outcome and
stops tracking. See [renaming a workload](https://github.com/homestead-lab/homestead/wiki/Containers#renaming-a-workload)
for the supported ownership, autoscaler and readiness boundaries.

Jobs that can be cancelled offer **Cancel**. It first says what cancelling would
do: what is put back, what stays as it is, and anything Kubernetes cannot take
back. Where it can, a cancel rolls back - a deploy is removed, an update or
edit returns to the version before it, a volume move starts everything again
on its untouched original, a restore or disk import deletes its half-filled claim. Where what is
done cannot be undone, it stops the rest (an image cleanup keeps the nodes it
already cleaned). A step that must not be interrupted, such as a volume swap,
is refused until it has finished, and the few things Kubernetes cannot take
back once asked, such as a volume deletion, are only no longer tracked.
Cancelling something that deletes VMs or stops a volume move needs an admin.

A V2 disk preparation, a storage allocation or Longhorn runtime maintenance
whose host was removed can never finish: each pins its host's identity and
refuses to step on another. Such a job offers admins **End: host removed**. Its
review reads the host afresh and goes ahead only when Kubernetes no longer has
the node the job pinned (gone, or a host of that name with a new identity) and,
where the job pinned Longhorn's record of the host, Longhorn no longer has that
either; a host that is only down, or a read that failed, is not enough. It lists
what the job may have left on the machine - a partly erased disk, a partly
grown volume, the runtime maintenance's boot unit that runs before k3s - and
what ending it releases. Ending it needs the host's name typed: the job is
marked failed, ended because its host was removed, and stops holding back
Longhorn upgrades, shutdown, OS rollouts, V2 cleanup and the volumes it moved.
Its helper Job is deleted if it is still the one the job created. Nothing on
the machine is changed; if the same machine comes back without a reinstall,
clear what the review listed first. The ended record can be dismissed.

k3s VM-batch cancellation **only stops tracking**: VMs, disks, Secrets and IP
records stay in place, and guest installation may continue. Older jobs have no
creation-identity receipts; a matching name or label is not proof that a VM still
belongs to the original job. Homestead therefore never uses that legacy shortcut
to delete a cluster with its disks. Use each VM's separate deletion/impact review
when you deliberately want to remove resources.

If Homestead restarts during a cancel, the leader runs that cancel again by itself,
with what you chose, and the job says so. What it deletes is only what its first run
saw, so a new object under the same name stays, and the job says so. An update or
Helm upgrade is put back only if what you reviewed is still what is there. It is not
run again, and the job says why and waits for you to press **Cancel** again, when:
cancelling would now do something other than what you reviewed; you reviewed it over
an hour ago; it has already been run again twice; or it is a kind that could undo a
change made since (promoting a host, retiring a disk, moving or rebalancing a
volume's copies, swapping a restored volume, aborting a disk self-test, older storage
moves). If at that point it can't be cancelled at all, the job goes back to what it
was doing, and says why.

Pressing **Cancel** while a cancel is still running on any Homestead pod is refused,
and the refusal names the pod. A cancel still running after ten minutes says the same
on the job. If one has hung, restarting that pod is the way out: the leader then runs
the cancel again, or the job waits for you, for the reasons above.

Failed batches offer **Review retained resources**, not **Clean up**. An admin
must confirm the cluster name and acknowledge that stopping tracking removes
nothing and does not verify readiness. The job remains failed; its history records
who stopped tracking. Until that review, **Dismiss**, **Clear finished** and
history pruning preserve the recovery details. After acknowledgement, the record
can be cleared, so save details you still need. Provisioning that may still be
in flight cannot be stopped through this tracking action.

Host **Restart host** and **Shut down** keep progress in Recent jobs. Its log includes
the confirmed power helper's events and output. A failed or lost browser reply
requires a fresh host review, not a repeat of the previous request. A helper in
image-pull backoff may still start later: inspect it before sending anything else.
Missing creation receipts and replacement helpers are not treated as the original.

A verified single-host cluster offers normal **Restart host** and **Shut down** as a
planned whole-cluster outage, without a forced override. Type the host name and
acknowledge that applications, storage and Homestead go offline; shutdown also
requires console or physical access to power it on again. This path leaves
scheduling unchanged and sends the host's systemd power request without evicting
pods. Running VMs, active data helpers and incomplete inventories still block it.
A sole etcd member with worker nodes does not qualify. Topology, identity and
reviewed impacts are rechecked before submission. Unattended OS rollouts cannot
approve this outage.

On multi-host clusters, Longhorn instance-manager budgets may allow zero disruptions before maintenance
starts. The review explains that Homestead will cordon the host, evict workload
pods first, and wait up to two minutes for Longhorn to permit storage pod eviction.
It uses the Kubernetes Eviction API throughout; it does not delete these pods or
change their budgets. A refusal or timeout sends no power and leaves the host
cordoned. Inspect Longhorn volume replicas, pod events and Recent jobs before
reviewing again. Other zero-disruption budgets, stale budget status and ambiguous
ownership still block the review.

Before sending power, Homestead checks quorum, VMs, remaining pods and the
reviewed volumes again, including volumes whose local replicas were evicted.
Expected degradation from stopping a local replica is allowed only while the
reviewed healthy copies on other Ready hosts remain available.

An administrator may override the quorum, VM, disruption-budget and inventory
checks (`force: true`, after a review made with `force=1`). A forced action skips
cordon and drain and is still refused when power control is off, the host is not
Ready, a helper is active, or the host's identity or boot ID changed.

A reboot is observed through the same Node identity returning Ready with a changed
boot ID, followed by affected Longhorn health checks. After a multi-host drain
the host stays cordoned; a planned single-host outage leaves scheduling unchanged.
Neither verifies application recovery.
For shutdown, [NotReady is not proof of physical power-off](https://kubernetes.io/docs/reference/node/node-status/).
After ten minutes without confirmation the job reports that shutdown could not
be verified. Check the host console or physical power; no automatic retry is sent.

Reviewed VM **Start**, **Restart** and **Resume** first record a durable power
intent. Each approval is consumed once under the shared job-store lock; repeating
the HTTP request does not send power again. A job records whether KubeVirt
accepted, explicitly refused, or returned an uncertain response. Accepted jobs
follow the reviewed VM identity and the expected VM-instance identity until it
is Running, Ready and not paused. This is VM readiness, not a guest application
health check or an atomic Kubernetes capacity reservation.

Before dispatch, cancellation fences the dispatcher and sends no power. After
acceptance, cancellation only stops tracking; it cannot undo the accepted request.
An in-flight request cannot be cancelled or automatically replayed.
Inspect **Recent jobs → Log** and the VM; **Stop** and **Force stop** remain
available even when capacity checks or job storage are unavailable. Recovery of
an uncertain dispatch uses **Check outcome** in its job, available to admins.
The review checks the per-job shared dispatcher lock, current VM/instance
identity and queued power changes. A live dispatcher, deleting resources,
unverified ownership or queued changes prevents resolution. After inspecting the
current state, an admin must type the VM name and acknowledge that Kubernetes
could still apply the original request late. Resolving changes only the tracking
record: the original outcome remains unknown, no retry/rollback is sent, and any
future power action needs its own review. The inspection and admin identity are
kept in the journal. Do not delete journal or lock files to unblock a request.
Power receipts cannot be dismissed while needed for recovery or while
their approval is valid, including through **Clear finished**.
After display history expires or is cleared, a compact approval fingerprint and
job ID remain permanently in the separate ledger. This prevents clock rollback
or a slower replica from making a consumed approval usable again. No approval
tokens or VM configuration are stored in that ledger. Missing or invalid
established approval history blocks new reviewed power actions; it is not reset
automatically. Back up both histories together. A partial write can consume an
approval before a visible job is saved; that is not evidence power was sent and
does not justify retrying the same approval. Inspect the VM and recover storage
before requesting a fresh review.

### Permissions look after themselves

The in-app update (the top bar's **Homestead** button, or **Settings → Updates**) replaces Homestead's image, and a new release can need
permissions the old one did not. Homestead carries its manifest inside the image
and, on start, makes its own ClusterRole exactly what that release describes -
adding what new features need and dropping what nothing uses any more - so an
upgrade needs no `kubectl`. Rules added to that role by hand do not survive
this; give anything extra its own role and binding.
**Settings → Homestead → About this installation → Permissions** says what it last did.
Until it has, features that need a new permission say so - priority tiers, for
one, need to create PriorityClasses.

That needs the right to edit its own role, which an older install does not
have yet. Grant it once, wherever you use `kubectl` (a Rancher
**Kubectl Shell** will do):

```bash
kubectl apply -f https://raw.githubusercontent.com/homestead-lab/homestead/v2.10.2-dev.4/deploy/rbac.yaml
```

`deploy/rbac.yaml` holds only the permissions - the ServiceAccount, roles and
bindings from `deploy/deploy.yaml` - so it leaves your Deployment, Service,
address and storage alone. Settings shows this command whenever Homestead finds
it cannot update its role.

Command-line deployment is also available:

```bash
TAG=2.10.2-dev.4 HOST=rancher@your-harvester-node ./scripts/deploy.sh
```

## Image update behaviour

- Public Docker Hub and OCI registries are checked anonymously.
- Private registries use only the workload's referenced `imagePullSecrets` (or
  its ServiceAccount pull secrets). Credentials never enter API responses or
  update-history files.
- Mutable tags such as `latest` are compared by digest.
- Stable `v1.2.3`/`1.2.3` images can move to the newest stable version in the
  same major release. Pre-releases and major-version jumps are not automatic.
- Multi-architecture index digests and their platform-specific child digests
  are treated as the same release, avoiding false update notifications.
- Rollback restores the exact previous digest rather than trusting a mutable tag.
- Homestead itself and its helpers (SMB, NFS, the object store) are counted
  apart: `report.updates`/`errors` cover apps, `report.homestead` Homestead's
  parts, which are updated from the top bar and Settings → Updates.

## KubeVirt and CDI upgrades

**Settings → Updates → Platform versions** upgrades both the Helm installations
made in the web interface and upstream manifest installations made by the host
installer. New installer runs record which method they used. Older manifest
installations offer **Enable upgrades**, including when CDI is already current.
This checks the installation and records consent; upgrading to a new version is
a separate action. Existing VM disks and the complete KubeVirt/CDI configuration
are kept.

Helm, Flux, Argo CD, OLM and other operator owners are not taken over. Custom
operator images or pinned registries/versions keep their existing upgrade
method. Every control-plane host must be ready to check for old active
auto-deploy files. Manifest updates use the upstream release, check every
object's identity and ownership, and dry-run the complete change before applying
it without forced conflicts. A conflict or partial failure stops the update and
requires inspection before retrying. Harvester continues to upgrade its bundled
components itself.

## Image cache cleanup

Image Cache groups kubelet aliases by digest and labels images retained by a
running pod, a container scaled to zero or a scheduled job (which start from
it), a workload waiting for its pods (a suspended Job or one between retries,
a DaemonSet that matches no node, a Deployment or StatefulSet whose status does
not show every pod it wants), a stopped VM or a VM pool or VM replica set
scaled to zero (their container disks), a Harvester VM template version or a
KubeVirt VM snapshot (the container disks they boot from), a CDI DataVolume or
DataImportCron that pulls a registry image through the node
(`pullMethod: node`), or the immediate managed-update rollback. A record that
says which images are in use but cannot be read - a malformed rollback note or
template, or one of the optional lists the role may not read - keeps every
image, labelled *not readable* with the record it names, until it is fixed. Each
kept image's row also carries `kind` (the record's kind), `label` and `detail`
(the reason in plain words: *running*, *roll back*, *Job paused*, *Job waiting*, *scaled to zero*, *no
pods yet*, *scheduled job*, *stopped VM*, *VM pool at zero*, *VM template*, *VM snapshot*, *disk
import*, *scheduled import*); `reason` keeps the coarse word clean-up uses. A
disk import from an OpenShift image stream (`registry.imageStream` with
`pullMethod: node` and no `url`) is not read - Homestead asks for no
`image.openshift.io` permission, as it does not target OpenShift - so it keeps
every image, labelled *image stream not read*, until the import is gone. That
read is read-only `get` and `list` on `pool.kubevirt.io` `virtualmachinepools`,
`kubevirt.io` `virtualmachineinstancereplicasets`, `harvesterhci.io`
`virtualmachinetemplateversions`, `snapshot.kubevirt.io`
`virtualmachinesnapshotcontents` and `cdi.kubevirt.io` `dataimportcrons`. These
optional groups are read at the version API discovery prefers; a group counts as
not installed only when discovery says so. While a record is unreadable,
automatic clean-up keeps each image's "unused since" date rather than starting
it again. The Volumes page's check of what uses a claim reads the same way:
read-only `get` and `list` on `replicationcontrollers`, beside the Jobs, Pods
and ReplicaSets Homestead already lists. Admins can remove an
unreferenced application digest from selected nodes after an impact preview and
typed confirmation. The backend rechecks live references immediately before
starting one short-lived cleanup pod per node; active, stopped, scheduled,
rollback, and recognized Harvester/Kubernetes platform images are refused. Cleanup pods mount only the
host RKE2 `crictl` binary and containerd socket, run as root without Linux
capabilities or privilege escalation, and report progress through Activity.
Kubernetes Node status exposes only each node's fifty largest cached images, so
Homestead asks each node's containerd for all of them - whenever its last answer
is more than fifteen minutes old - and keeps that answer on its data volume,
where every replica reads it and it survives a restart. Images pulled since the
last scan are added from what Kubernetes reports.

## Safe volume deletion

Volume deletion is available only to administrators and always starts with a
fresh impact preview. Homestead checks pods and workload controllers, VM disk
references, live Longhorn attachment, replica count, written data, snapshots,
external backups, and the PV reclaim policy. Any workload reference or active
attachment blocks deletion; Homestead never stops or rewrites a workload as a
side effect of deleting storage.

After a claim is detached and unreferenced, the administrator explicitly
chooses between deleting the PVC while forcing its PV to `Retain`, or permanently
deleting the PVC and backing Longhorn data with the PV policy set to `Delete`.
The exact claim name must be typed before either action. System namespaces and
Homestead's own `homestead-data` claim are protected, and the supplied RBAC grants
only the additional PV `patch` permission required to make the chosen reclaim
behavior deterministic.

## Data protection

Data Protection drives Longhorn's own recurring jobs rather than a scheduler of
Homestead's: a job has a task (snapshot, backup, trim, cleanup), a schedule, how
many to keep, and the volume groups it covers, and Longhorn runs it. A volume
joins a group, or a single job, by a label; a volume is in `default` while it
has no other group or job.

Schedules are chosen as shapes - every few minutes or hours, every day, chosen
weekdays, monthly - and written to cron for you; anything else stays editable
as cron. Longhorn keeps time in UTC, so schedules are set in UTC and the editor
shows the next three runs in your own time. Each job shows when it runs next,
when it last ran and whether that run failed, and **Run now** starts it at once
from the schedule Longhorn made, tracked in the job tray.

`/api/lh/overview` also carries `clashes` for the coming week
(`homestead_schedule_clashes`): pairs of jobs where a trim or a backup starts
with a backup on a shared volume - `clash` in the same minute, `close` within
30 minutes - with the volumes, the times of each pair (UTC epoch seconds) and
how often it happens. Snapshots and cleanups never clash. The Dashboard's
health suggestions turn a clash into a finding, and **Schedules › This week**
(`/schedules/week`) lists every run in the next seven days by day: these jobs,
CronJobs, power schedules, the host OS update window and the maintenance
window, naming each source it could not read. The page itself marks as close
a host OS update window (from the hour it opens, when it may restart hosts;
naming the hosts with a copy of the volume, from `/api/volumes`) or an app's
power stop that falls within a backup of its volumes; a backup runs as long as
its last run took, or 30 minutes. These never reach the Dashboard.

**Plans** set up a policy in one go - snapshots (hourly kept for a day, daily
kept for a week), snapshots and backups (adding daily and weekly backups to
the backup target), or housekeeping (a weekly snapshot cleanup; no trim job,
since Homestead trims attached volumes itself) - for
whichever group you pick. The jobs a plan makes are ordinary jobs afterwards.

Any volume's snapshots and backups are also a click away on Volumes: take one
now, back up now, or restore.

The weekly trim is Homestead's own: once a week, Saturday at 04:00 UTC unless
moved, a `weekly-trim` job trims every attached Longhorn volume through
Longhorn's `trimFilesystem` action, one at a time, and skips detached volumes
and VM disks (Block volumes), naming them. A shared (ReadWriteMany) volume is
trimmed on its host instead: Longhorn stops a shared volume's trim after one
minute, which is too short for a large volume on hard disks, so Homestead runs
`fstrim` through the volume's share-manager mount itself, in 4 GiB sections,
over as many job steps as it takes. **Trim now** on a shared volume starts the
same job for that one volume. **Housekeeping** shows the last
result, **Run now**, **Change time** and the switch (`GET /api/weekly-trim`,
`POST /api/weekly-trim/run` for operators, `POST /api/weekly-trim/settings`
with `enabled`, or `weekday` 0-6 from Monday and `hour` 0-23 in UTC, for
admins). `/api/lh/overview` lists the trim under `homestead_jobs`, and its
clashes count it; This week shows it as Homestead's. The Longhorn `RecurringJob`
`homestead-weekly-trim` earlier releases made is removed once if unchanged; a
changed one is kept as yours and Homestead's own trim stays off.

## Restore a Longhorn backup

Completed backups have a **Restore** action in Data Protection. Homestead always
restores into a newly named PVC: it checks the namespace and destination name
first, refuses to overwrite an existing claim, and enforces a capacity at least
as large as the backed-up volume. RWO and RWX claims are supported, with an
explicit replica count.

The restore uses Longhorn's documented CSI `fromBackup` StorageClass parameter.
Homestead creates a deterministic, reusable restore class derived from the
backup URL and selected replica count, then submits an ordinary PVC to the
Longhorn CSI provisioner. It never fabricates a PV or mutates the source volume
or backup. The Activity tray persists the operation and reports provisioning,
per-replica restore percentage, replica-health waiting, and actionable Longhorn
errors across browser or Homestead restarts. See the
[Longhorn StorageClass parameters](https://longhorn.io/docs/1.12.1/references/storage-class-parameters/)
reference for the underlying mechanism.

### Restore into an app

**Restore into app** (#743) does the swap the restore otherwise leaves to you,
as one job, `restore-swap`, for a Deployment that alone uses the backed-up
claim. The backup is restored into a new claim exactly as above while the app
keeps running; then the Deployment is scaled to 0, the template volume that
mounted the old claim is pointed at the new one with a JSON patch that first
tests the Deployment's `metadata.generation` and the old `claimName` (an edit
made meanwhile makes Kubernetes refuse it, and the app starts again
unchanged), the replicas are put back, and the app is watched as an automatic
update is: ready within 10 minutes, then an answer from its uptime check
within 5 (or ready for 2 minutes with no check). Each step is checkpointed
before it writes, so a restart carries on without repeating one. Both claims'
uids are checked before the app is pointed at either.

Once it was ready, a failed check must last 60 seconds before the app is
swapped back. Swapping back retries a passing error for up to 10 minutes, then
starts the app again. The review is `GET /api/restore-swap/plan` (viewer); the
start is `POST /api/restore-swap` (admin), carrying the review's digest - a
stale review gets a 409 with a fresh plan. While the job runs, a storage-class
move, a snapshot revert, a restore under either claim's name and a volume
delete refuse its claims.

The claim the app left is its previous volume: `GET /api/volumes/previous`
(viewer), `POST /api/volumes/previous/keep` (operator to keep, admin to let it
expire), `POST /api/volumes/previous/swap-back` (admin), and
`POST /api/volumes/previous/settings` (admin) for `restore_swap.keep_days` -
default 7, 0 for until deleted, otherwise 1 to 90. Which claims these are is
Homestead's own record, `previous-volumes.json` on its data volume, keyed by
namespace, name and uid; the `homestead.io/previous-volume` label and
annotations on the claim only mirror it. The leader checks them hourly: it
stamps a reminder (an info alert) a day before the expiry and deletes no
sooner than 24 hours after it, through the same reviewed delete a person
uses (`delete_data`), re-checking the record, Keep and running jobs under the
jobs' lock right before. A PV set to `Retain` is never deleted: the alert says
so instead. The new claim keeps the old claim's `volumeMode` and, if it grew
after the backup, its size; the review refuses access modes a restore cannot
make. Settings never saved mean the 7-day default; settings
that cannot be read right now mean nothing is deleted that hour.

## Moving workloads between clusters

A container or VM can move from one Harvester cluster to another when both run
Homestead. The destination does the work: it asks the other Homestead for the
workload's definition directly, and reads its volumes from the Longhorn backups
the other cluster wrote, so the source never holds credentials for the
destination.

1. **Give the source cluster backup storage.** Its card here offers **Set it
   up** once the cluster is added (it uses the admin account you gave), or on
   that cluster Data Protection ▸ **Set up storage** does the same: it runs
   an S3 server (RustFS - MinIO's images are no longer published) on a Longhorn
   volume, creates the bucket, and points Longhorn's backups at it. Homestead
   keeps it on the RustFS release it pins (1.0.0), as it does its SMB and NFS
   servers: an older RustFS moves on by its image alone, keeping its keys,
   volume and address; a MinIO store, or one turned off, is left as it is.
   It needs a LAN address the other cluster can read from, and by default shares
   the source's shared address - the one its apps share - answering on port
   9000 there (on k3s, the nodes' own addresses). The address belongs to the
   source cluster and the destination only connects to it. An address of its
   own - one of the source's VIPs or a free IP-pool address - can be chosen
   instead, and a store already running keeps the address it has. It shares
   fate with the cluster it protects: it is for moving workloads, not for your
   only copy of anything.
2. **Link the two.** Settings ▸ Linked clusters ▸ **Link a cluster** takes the
   other Homestead's address (for example `http://192.0.2.242:8088`) and an
   admin account there, used once; the clusters then sign their requests to
   each other with a shared key (see docs/multi-cluster.md). Its card under
   **Moving workloads** shows the other Homestead's release and whether the two can
   move workloads between them - and which side to update if not; different
   releases that speak the same move protocol work together.
3. **Browse and move.** **Browse workloads** lists what the other cluster runs,
   with the reason anything cannot move (for example a ConfigMap, Secret or
   host folder, which Homestead did not write and cannot rebuild). A passed-through
   device such as `/dev/dri` travels, with a note that this cluster needs a host
   that has it. Each cluster's card lists what a move still needs, with the fix
   beside each step, and the move review offers the same fixes. **Move to this
   cluster** reviews the namespace, address and storage here, and lists every
   blocker and warning from both clusters before anything stops.

The move stops the workload there, backs up its volumes, restores them here,
creates the workload and starts it, following each step in Activity. If the two
clusters use different backup targets, this cluster's Longhorn target is pointed
at the source's bucket, and the review says so first. The move survives a
restart of either Homestead and has no timeout that would abandon a large
volume. The original stays on the source, stopped, until you remove it, so it
can be put back at any point.

## Importing from Unraid

An Unraid container usually maps several host folders, and they do not all
belong in the same place: appdata wants a small replicated claim, recordings or
media want a large one. An import can therefore fill **several volumes at
once** — define the volumes, then point each folder at the one it belongs to.
A folder sharing a volume with others is copied into its own subdirectory; a
folder that has a volume to itself takes its root. Either way it is mounted
back at the path the container expects, through `subPath`, and the workload
ends up with one volume entry per claim rather than one per folder. Each folder
is **Copy** (its files come across), **Mount empty** (the volume is mounted at
that path with nothing copied - new recordings on a new volume, the old ones
left behind) or **Leave out**.

App Store installs lay an app out the same way: the paths an Unraid template
maps into appdata share one `<app>-appdata` volume, each in a folder named
after its path, sized for all of them. Media stays for you to point at a
library, and cache stays scratch space. Any storage row in the deploy wizard or
the container editor has a **Folder in volume** field, so the same layout can
be built by hand: define a new volume on the first mapping, then choose
**Reuse new volume in this form** on another mapping and select its name.
The volume does not need to exist yet. Each mapping keeps its own mount path,
folder and read-only setting; the original mapping supplies the size, storage
class and access mode, and deployment creates the claim once. For example,
mount `config` at `/config` and `data` at `/data` from the same new appdata volume.
Typing the same new volume name into two rows also shares that claim.

The container editor can also restructure storage after the fact — combine two
volumes into folders of one, split a folder out to a volume of its own, or
rename a folder. When a path moves, the editor offers to bring its data: the
save is applied with the container stopped, a job copies each old location to
its new one (keeping owners and times), and the container starts again. A new
volume, copied into or started empty, is owned as the old location was: a new
volume is root's, and an app that runs as its own user could not write to it. The old
volumes are never deleted. Source-only mounts are read-only; a move into another
folder of the same volume necessarily writes that volume. Existing destination
files can be overwritten, so pointing paths back is not a guaranteed undo.
Take a backup first. Progress and logs are in **Recent jobs**.

The reviewed move records intent before editing or submitting a copy Job, waits
for the original pods to exit, and checks helper placement before copying. After
the confirmed Job completes and releases its pods, placement is checked again
before restarting. Completion waits for Deployment readiness, not merely an
accepted restart request. Workload/PVC/backing-volume identities and the held
configuration must still match. Other observed consumers of either claim block
the handoff. Capacity warnings can be acknowledged; hard placement blockers cannot.

A restart resumes confirmed observation steps, never an uncertain write. Failed
or ambiguous steps retain volumes and copy Jobs without automatic rollback.
**Check outcome** can release a verified inactive copy's hold after admin
confirmation, without changing replicas or mappings; review data before starting.
Missing creation receipts require manual Kubernetes inspection. Initial edits
span multiple objects and can partially apply. This is not a backup, free-space
guarantee, distributed storage lock or proof of application consistency. Legacy
jobs lacking receipts stop for inspection; upgrade every Homestead replica first.

The same RAM-backed volume is offered wherever storage is chosen — the deploy
wizard, the container editor and the import form all share one picker — so an
app that wants a cache in memory can have one without being imported first.

A tmpfs mount is not copied at all. On Unraid, Frigate's `/tmp/cache` is a RAM
disk that starts empty every boot, so it imports as a memory-backed `emptyDir`
of the same size rather than as a claim full of last week's cache: the same
speed and the same volatility, capped so it cannot eat a node's memory. They
used to be dropped silently, leaving the container to write cache onto its own
filesystem.

Measure sizes runs `du` on the source under a per-folder timeout, fills in each
volume's size from what is actually there, and lets the copy report progress in
bytes rather than folder counts. The capacity check is per volume, so a 500 GiB
recordings claim never excuses appdata that will not fit.

The copy preserves ownership and permissions by number, so an imported app
finds its appdata exactly as it left it on the source. Ownership can be
overridden during an import, for a container that should run as a different
user here than it did there. For appdata imported by an older release, which
arrived owned by root, Volumes has an **Ownership** action that hands an
existing claim to a user, filled in from whatever mounts the volume — PUID and
PGID first, then a container or pod security context — so the number is never
a guess.

## Importing a Docker Compose file

Import ▸ **Docker Compose** (also on the Deploy page) takes a pasted
`docker-compose.yml` in the same editor Volumes uses for files, and checks it as
you type. Problems are underlined on the line they are about, and each service
shows what it will become before anything is created. A `.env` file pasted
under Variables fills `${NAME}`, `${NAME:-default}` and the other forms Compose
understands.

Each service becomes its own workload, created in `depends_on` order:

- a named volume becomes a new Longhorn claim of that name, or uses the claim
  already there; one that several services mount is created as shared (RWX);
- a host folder such as `./config` becomes a new claim too, because a pod can
  land on any node. Its current contents are not copied; Import ▸ Container
  source brings data across;
- `tmpfs` and `shm_size` become RAM disks, and devices are matched to hardware
  features;
- a service other services reach by name, such as a database, gets an address
  inside the cluster so that name keeps working;
- `entrypoint`, `command`, `working_dir`, a numeric `user` and `cap_add` carry
  across. Reservations become requests; memory limits are carried across.

Some things are refused outright: `build` without an `image`, the Docker socket,
`secrets`/`configs`, and a device no hardware feature covers. Docker-only
settings such as `labels` and `logging` are listed as left out. **Edit in form**
opens one service in the Deploy form to change anything first; **Create
workloads** reviews all services together against shared capacity, declared host
ports and checked storage/placement constraints. The API checks again before
creating anything and before each later service, including earlier Deployments
whose pods have not appeared yet. A later failure stops the batch and names what
was already made, without deleting workloads or volumes. The example placement
is not a scheduler reservation; unknown metrics and conservative RAM estimates
require acknowledgement. An incomplete bounded search requires splitting the
batch. See the [batch review and recovery guide](https://github.com/homestead-lab/homestead/wiki/Importing#batch-capacity-review).

## Editing files on a volume

A claim's contents are only reachable from a pod that mounts it, so Volumes ▸
Files starts a short-lived helper pod, lists directories through it and opens
text files in an editor. The pod gives itself a thirty-minute deadline and is
removed when the browser is closed, because while it runs it holds the claim —
which also means a ReadWriteOnce volume cannot be browsed until the workload
using it is stopped, and the error says so.

Saving is two steps: the content is written to a temporary file, its length is
compared with what was sent, and only a complete write replaces the original,
with the previous contents kept alongside as `<name>.homestead-bak`. JSON is
parsed and YAML is checked for tab indentation before a save; either complaint
can be overridden, because it is your file. Binary files and anything above
1 MB are listed but not editable, and no path can address anything outside the
volume.

Files open in Monaco — the editor from VS Code — with highlighting for YAML,
JSON, INI, XML, shell, Markdown and the rest of what turns up in appdata, plus
JSON validation as you type and Ctrl/Cmd+S to save. It is the one third-party
library in the browser UI, vendored at `web/vendor/monaco` as a trimmed 4.5 MB
subset of the 14 MB distribution, fetched only when a file is opened and never
on page load. If it cannot load at all the editor falls back to a plain
textarea, which saves through exactly the same path.

`server/homestead_files.py` holds the server side, reusing the exec WebSocket the
console already speaks.

## Disks

Each node card lists every disk on the host - the system disk, the disks
Longhorn stores data on, and any nothing uses yet - with each Longhorn disk's
use. A node's page has **Disks**, and **Volumes** and **Settings → Hardware and storage**
open every node's at once. On Harvester a disk it has found and not been given
has **Add to Longhorn**: Harvester formats it (erasing it first, if you say so,
when it already holds a filesystem) and hands it to Longhorn, as its own UI
does. Elsewhere, mount the disk on the host and give Longhorn the folder, or
the raw device for the V2 engine. A Longhorn disk can stop taking new
replicas, have its replicas moved off, and be removed once it is empty; its
files stay on the disk. Which physical disk holds which folder comes from the
node probe, which reads the host's mount table.

Hardware features - a Coral, a Zigbee stick - are checked on every host every
20 seconds, so one plugged in later is found and labelled without a restart;
**Rescan hosts** in Settings → Hardware and storage checks at once.

### A failed drive

A Longhorn disk that is not ready says why in words - Harvester no longer
finding the drive, or nothing mounted at its folder because the drive is dead
or was missing at boot - and raises an alert. **Replace failed disk** reviews
each volume that had a copy on it (rebuilds elsewhere, waits for the new
drive, or only copy), then as a resumable job stops new replicas on the disk,
deletes its failed replicas where a healthy copy exists elsewhere, takes the
disk out of Longhorn (through Harvester where it runs) and clears Harvester's
record of the dead drive, ready for **Add to Longhorn** on the new one. A
volume's only copy is kept, and the disk with it, unless given up by typing
the disk's name: a drive that is merely unplugged comes back with its data.
Off Harvester, Add to Longhorn gives the commands to mount a drive with
`nofail`, so a host starts without a dead drive rather than stopping at an
emergency shell, and with its empty folder locked so nothing lands on the
system disk in its place.

## Longhorn allocation

Longhorn books a replica's full size on a disk when it places it, however
little the volume holds, and a disk takes no new replica once that allocation
reaches its size times the over-provisioning percentage - or once less than
the minimal-available share of it is physically free. Past that, new volumes
come up a copy short, rebuilds wait and expansions are refused; nothing
already placed moves. **Volumes** shows each node's allocation against that
limit, the room left for a replica, and the largest new volume that still
fits with one, two or three copies - each copy needs a different node, so the
tightest node decides. The dashboard names a node past 80%, and it raises a
notification like any other health problem.

**Settings → Hardware and storage** sets over-provisioning and minimal free space, with a
live preview of what each node's limit becomes, and switches Longhorn's V2
(SPDK) data engine on or off - on Harvester through Harvester's own setting,
which prepares each host - showing which nodes are ready for it.

## Changing a volume's storage class

Kubernetes cannot change a volume's class, so **Change storage class** on a
volume copies it instead, and the copy takes the original's name - so the
containers, VMs, shares and backups that use it by name need no change. The
review first lists everything that uses it and what happens to each, the room
the new copy needs (checked against Longhorn's per-node limit for the new
class's number of copies), how much data moves and roughly how long it stops
things for. Then, as a job you can watch or leave:

1. everything using the volume stops - containers, stateful sets, cron jobs,
   VMs - and how each was running is recorded;
2. a volume the same size is made on the new class;
3. the data is copied and checked: files with rsync, owners, permissions, ACLs,
   extended attributes and links kept, then compared by checksum; a VM disk
   block for block, skipping empty space, then compared byte for byte;
4. both volumes are set to keep their data, the original is released, and a
   volume of the original name is bound to the copy;
5. everything starts again the way it was.

New moves keep a durable record before each write. If a step fails or its outcome
cannot be verified, the move holds its data and workload state for review; it does
not automatically roll back, delete the copy or repeat the request. **Review storage
move** in Recent jobs offers Pause or Continue when safe. Fresh capacity checks run
before copying, cutover and restart; warning-free checks proceed, capacity warnings
need acknowledgement and hard placement/storage blockers cannot be overridden.
The original is kept as an **old copy** on Volumes until you remove it, so both
copies take room until then. A VM on a DataVolume is switched to
the plain volume, as a moved VM is; a DaemonSet, a bare pod, or a volume a
StatefulSet's template made cannot be stopped or recreated safely, and is
said so up front. Homestead's own data moves from Settings › Redundancy.
Held moves have administrator-reviewed actions: resume and return-to-original
until the switch to the new volume, then resume forward only; see
[Homestead data move recovery](data-move-recovery.md). A failed preparation, or
a move whose setup stopped before recording its control record, can be closed
with Close recovery once what it made is gone.

Completed destination preparations can be archived from Move data or Jobs.
Archiving hides the record while retaining both volumes and their creation
receipts; it never copies or deletes data. Preparations for an earlier source
volume are labelled as historical, and a preparation for the current data
volume says that Homestead now uses it. Running and recovery jobs remain
visible, and Move data names the jobs that block another preparation.
**Review batch outcome** on a failed k3s blocker opens its retained-resource
review directly. Inspect the listed VMs, type the batch name and acknowledge
the unknown outcome to **Stop tracking batch**. This releases its preparation
block without deleting or stopping VMs, disks or Secrets, retrying the batch,
or claiming that guest verification passed. Reopen Move data for a fresh check.

Finish upgrading every Homestead replica before starting a move. Homestead verifies
capability records against the live pod UID and container runtime ID of processes
sharing its data claim. Its own update/restart/replica changes are blocked while
a move is unfinished or needs recovery. Jobs created by older versions retain
their original engine; they are not silently converted. These checks do not fence
external administrators, manually forced downgrades, or storage controllers.
See the [storage recovery guidance](wiki/Storage.md#when-a-storage-move-needs-review)
before changing retained resources manually.

## Storage classes

A StorageClass is the recipe Longhorn follows when it creates a volume.
Kubernetes fixes a class at creation — its parameters, provisioner and reclaim
policy cannot be edited afterwards — so Homestead offers create, make-default
and delete rather than an edit button that would silently do nothing. Deleting
a class is refused while any claim still references it, and volumes already
built from it keep working and keep their data.

Setup → Default storage suggests classes with one, two or three replicas,
plus SSD and HDD tag selectors. Review a suggestion to adjust its name,
replicas, placement, tags or default status before creating it. These recipes
use Longhorn V1, allow expansion, keep data when a claim is deleted and leave
VM live migration off. Tagged recipes use up to the suggested replica count,
limited by eligible tagged hosts; missing tags and insufficient hosts are
shown explicitly. A matching existing class can be reused as the default.

A volume that is not healthy says why, taken from Longhorn's own conditions:
most often that a replica cannot be scheduled because no node has room for it.
A volume that is merely rebuilding says so too, along with the fact that it is
readable and writable meanwhile, because "degraded" on its own reads like an
emergency when usually it is not.

Choosing an existing claim shows what Longhorn knows about it — its access
mode, size, replica health and the node it is currently attached to — because
`Bound` says nothing about whether a second pod on another node can mount it.
Two cases are called out by name: a ReadWriteOnce claim already attached
elsewhere cannot attach twice, and a claim from a migratable class answers a
second node by starting a live migration rather than attaching, which the CSI
driver will not filesystem-mount while it is in flight.

One parameter decides whether a class can back a volume several hosts
mount. A class with `migratable: true` is made so a VM disk can live-migrate
between hosts: its volume attaches to one host at a time, which is fine for
one pod there. A pod on a second host makes Longhorn start a live migration
instead of attaching, and the CSI driver refuses that filesystem mount, so a
ReadWriteMany claim created on such a class binds happily and then strands
the second host's pod in `ContainerCreating`. Homestead therefore refuses ReadWriteMany claims on a
migratable class, naming the classes that would work, and the storage picker
narrows its class list as soon as RWX is chosen. Harvester's reserved internal
classes are never offered.

A deletion is refused while something would break: a running pod, or a
controller that still references the claim even at zero replicas, since it
would start one day and find nothing. A Job that has finished, and the pod it
left behind, are listed but do not block - the copy job from an import used to
trap the volume it had just filled. Homestead removes its own finished jobs
before deleting the claim, because Kubernetes can otherwise hold the PVC in
Terminating while one exists. A transfer can also be cleared from Import
directly: a running copy is cancelled, a failed or finished one is removed.
Because a failed import usually leaves a stopped workload and a half-filled
volume behind, removing it offers to delete those too — the volume only when
that import created it, since a claim it merely copied into belongs to
whatever was using it before.

### Longhorn V2

A storage class can be made on Longhorn's V2 data engine (SPDK), which targets
lower latency and higher throughput, with dedicated CPU and memory costs.
V1 is the simpler starting point for a small home lab. See
[V2 support and considerations](wiki/Storage.md#longhorn-v2-support-and-considerations)
for version requirements, ARM caveats and selective-activation limitations.
The class table has an Engine column, a V2
volume is tagged on Volumes, and the storage classes card says whether V2 is on
and how many nodes can hold its volumes: each needs a disk given to Longhorn as
a block device and usually 2 GiB of hugepages. Creating a V2 class says so when
it could not schedule yet. **Settings > Hardware and storage > Longhorn > Set up
Longhorn V2** checks the installed memory requirement, prepares Linux k3s/rke2
hosts through reviewed jobs, and verifies Kubernetes capacity before enabling.
Any required reboot goes through the existing host maintenance review. Saved
jobs, live logs and observed instance-manager readiness show progress. Disks
and a V2 storage class remain separate reviewed steps. On Harvester, Homestead
changes Harvester's `longhorn-v2-data-engine-enabled` setting; Harvester owns
host preparation and restarts. See [the setup workflow](wiki/Storage.md#what-the-v2-engine-needs).

**Settings → Updates → Platform versions** also reviews Longhorn V2 live and offline
upgrades. Live upgrade requires a 1.12.2+ source, Kubernetes 1.34+, and healthy
replicas on at least two eligible hosts. The status view shows each host and offers
pause/resume and timeout controls. See [V2 upgrades](wiki/Storage.md#upgrading-longhorn-v2).

## Network shares

Network Shares manages the `homestead-smb` Deployment and Longhorn-backed claims
without replacing their data; the first share installs Samba if the cluster
has none, at an address of its own on port 445. A new share either creates its own
Longhorn claim or publishes a volume that already exists — including one a
container is using — optionally narrowed to a single folder inside it, so
appdata can be reached from Windows without copying it. Two shares on one claim
mount it once and differ only by folder. A share can be grown in place, switched
between guest and private access, assigned a username, and made read-only or
read/write. Longhorn/Kubernetes claims cannot shrink, so the editor shows the
live PVC request as its minimum size; a borrowed volume is resized from
Volumes instead, never by the share. Size-only changes do not restart Samba;
access-policy changes use the Activity tray to follow the rolling restart.

Samba serves every share from one pod with the Recreate strategy, because its
claims are mostly ReadWriteOnce. A share whose volume cannot be mounted would
therefore take every working share down with it, so a change is guarded: the
claim must be Bound and mountable before the Deployment is written, and if the
pod does not become ready the previous shares are restored and the change is
refused with the mount error. The guard only reverts when Samba was serving
beforehand, so a repair still applies to an already-broken Samba. With two
copies of Homestead, the other copy can change the shares while a change waits
to start. The previous shares are then not put back over that change, and the
refusal says so.

A password belongs to the Samba account, not to one share, because Samba keeps
a single password per user. A second private share for an existing username
therefore reuses that account's password when the field is left blank —
Homestead never shows a stored password back, so it cannot ask you to retype
one — and setting a new password changes it for every share using that
account, which the editor says before you save. Passwords that disagreed about
the same account used to fail validation on every later change, including
changes to unrelated shares.

Share metadata is stored in the `homestead-shares` ConfigMap. Passwords are stored
separately in the `homestead-share-credentials` Kubernetes Secret and are never
returned by the Homestead API. The first successful share edit transparently
migrates credentials from older Homestead ConfigMaps and the existing Samba
arguments. Removing a share keeps its PVC and data. An older `samba` Deployment
and Service are migrated to `homestead-smb`, retaining the SMB address when
possible. Its container, mounts, image and on/off state are managed from
Settings → Hardware and storage → Add-ons and Network Shares; ordinary workload edit,
update and delete actions are blocked. Removing the SMB server leaves the
share inventory, credentials, every PVC and their data intact.
Homestead compares its live mappings with the saved share list and repairs drift.
Rejected Kubernetes updates restore the prior share settings, so a failed share
cannot linger in the inventory and collide with the next attempt.

NFSv4 is an optional **separate container**, `homestead-nfs`, under Settings →
Cluster → Add-ons. Choose exports per share in Network Shares; each requires a
Bound RWX claim and an explicit allowed IPv4 client or CIDR. Exports default
to read-only with root squashing. A dedicated VIP preserves client IPs for the
allowlist, and clients mount `<VIP>:/<share>` over TCP 2049. NFS needs host
`nfs`/`nfsd` kernel support and `SYS_ADMIN` in its container. Longhorn RWX
claims are NFS-backed, so serving them adds a re-export layer. Removing or
stopping `homestead-nfs` never removes the SMB server or any PVC. Test a
disposable RWX share and client mount before using it for important data.
Recovery checks show standby hosts, control-plane quorum and actual healthy
replica hosts. Stable export IDs and a readiness check protect ordinary file
access during server replacement. Linux NFS re-export does not provide normal
lock recovery: do not use this gateway for VM disks or databases that need it.
The independent SMB and NFS pods keep separate VIPs for correct Local traffic
routing after a host failure; the protocols themselves can share one address
when served by a combined pod. See [NFS recovery](../docs/wiki/Network-shares.md#recovery-when-a-host-fails).

## Namespaces

A Harvester cluster holds dozens of namespaces that belong to Harvester,
Rancher, Longhorn and Kubernetes - several named after generated IDs - and none
of them is a place for an app. Every namespace picker in Homestead (Deploy,
Import, Compose, Volumes, Data Protection) offers only yours. A namespace is
treated as the platform's by name (`kube-*`, `cattle-*`, `harvester-*`,
`longhorn-*`, `fleet-*` and the like), by the IDs Rancher generates (`p-xxxxx`,
`u-xxxxx`, `user-xxxxx`), or by the annotation Rancher sets on the namespaces it
considers its own.

**Settings → Hardware and storage → Namespaces** lists yours with what each holds - apps, stateful
sets, volumes and VMs - and how many platform namespaces are hidden. An admin
can create a namespace there, and delete one only when it is empty and its name
is typed; `default`, the namespace new workloads go to (`DEFAULT_NS`), and the
one Homestead runs in are kept. A namespace that Homestead created is labelled
`homestead.io/managed`.

## Portal

**Portal** is one page of links to everything with a management page: the
apps in the cluster, and the router, switches, access points and NAS around
it. Links sit in sections, each a tile with its icon and address, and a dot
says whether its host answers on its port right now - a TCP connection rather
than a page load, so a login screen or a self-signed certificate still counts.
The search box filters them.

Links are edited from the Portal page or **the Portal page** (admins
only). **From containers** lists every exposed port of every container at the
address it listens on, ready to tick. An icon is a built-in device glyph
(router, switch, access point, firewall, NAS, server, printer, camera, UPS),
a container's own logo - which follows the app if its logo changes - or an
image from a public URL, fetched and cached the way workload logos are. Links
are kept in the `homestead-portal` ConfigMap and are readable by every signed-in
user, so passwords are refused in addresses.

## Virtual machines

Each VM shows what it is actually doing - KubeVirt's own status: Running,
Stopped, Starting, Paused, or an error such as ErrorUnschedulable with its
reason - and offers what fits: Start a stopped VM; Shut down, Restart, Pause
or open the Console of a running one; stop one stuck starting; Force off one
that will not shut down. Harvester's run strategy is honoured, not the older
`running` flag. A VM opens to its disks (volume, size, class, boot order),
network interfaces (network, MAC, addresses), guest OS as its guest agent
reports it, conditions and events. A VM whose disk is still downloading
shows how far CDI has got, and one whose disk could not be made says why.
A previous `CrashLoopBackOff` clears to **Stopped** after a Halted or Manual
VM is confirmed off (or an older VM has `running: false`), with **Start**
available again. Automatic retries, queued power requests and unfinished
shutdowns keep the warning. Conditions and events remain available; disk
failures still show their reason.

**Edit** covers what the VM is made of. General: CPU cores, memory, run
strategy, description, and a host to keep it on. Disks: boot order, bus,
growing a disk, detaching one (its volume is kept), adding a disk or a CD-ROM
from a Harvester image or a download, and - for a disk that was never made,
say because its URL was refused - a new source. Network: model, network (the
pod network or any Multus attachment), MAC, adding and removing interfaces.
Cloud-init: user and network data, inline or in the secret Harvester keeps
them in. **Edit YAML** opens the VM in the Resources editor for anything
else. Changes apply at the next boot, or at once with a restart.

**Delete** asks for the VM's name and can take its disks with
it, marked for removal the way Harvester's own UI does; disks that are kept
are released from the VM first, so Kubernetes does not delete them with it.

**New VM** makes the boot disk the way the cluster does. On Harvester it is a
shared block volume declared the way Harvester's UI declares it, so the VM can
live-migrate, and a disk from a Harvester image lives on that image's own
class. On k3s, RKE2 or any other cluster with KubeVirt, a new disk lands on
the class you pick - Homestead's default class to begin with - and CDI picks the
access mode that class supports, so local-path works; such a VM stays on the
host its disk is on. Without CDI, a VM starts from a blank disk KubeVirt
formats itself, and downloading or importing an image asks for CDI first.

## VM console

A running VM's card has **Console**, with two views. **Screen** is the VM's
display over VNC, drawn by noVNC in the page and scaled to fit, with
Ctrl+Alt+Del, full screen, and **Type text** to send a password or a long
command key by key, since a VM has no clipboard to paste into. **Serial** is
the VM's first serial port in the same terminal view as container consoles,
for a VM that boots without a display. Both are KubeVirt subresources that
Homestead proxies, so the browser never holds the service-account token; like
container consoles they are for operators, and each session's start and end
are audited while what is typed and shown is not recorded. noVNC is vendored
under `web/vendor/novnc` and loaded only when a console opens.

## Privileges, VPNs and the main port

Some containers need more of their host than the defaults allow. A VPN client
(transmission-openvpn, gluetun and the like) opens a tunnel device and adds
routes - without that it stops at "RTNETLINK answers: Operation not
permitted". Deploy, Edit and Import each have **Privileges**: **VPN tunnel**
mounts `/dev/net/tun` and grants `NET_ADMIN`, which is all a VPN needs;
**Extra capabilities** adds others by name; **Privileged** gives everything,
as Unraid's Privileged does, and is a last resort. They are filled in for you
from an Unraid template's Privileged flag and extra parameters
(`--cap-add`, `--device=/dev/net/tun`), and from Docker's own settings on an
import.

A container listening on several ports can pick its **Main port** from its ⋯
menu - usually its web UI - and its card links to that one first.

## When a node fails

Each container chooses what happens when its host stops answering: move to
another host 15 seconds (new containers' default) or 90 seconds after
Kubernetes marks the host not ready, which takes about a minute; wait for its
host to come back (for hardware-bound apps); or Kubernetes' default, five
minutes after that mark. A time set outside Homestead is shown and kept.
**If a host fails** on Containers sets every container in one list; each
editor has it under *Placement*. The choice is the pod's tolerations
for the unreachable and not-ready taints, so it shows for containers made
elsewhere too. A moved container's single-host volume follows it only if Longhorn releases
it from the failed host: its *Pod Deletion Policy When Node is Down* set to
delete both kinds of pod. Homestead's leader sets this once on clusters still
at Longhorn's default, and marks the setting so that any later choice is kept;
on Harvester, Harvester manages it. **Allow apps with storage to move off a
failed host** in Settings > Hardware and storage changes it, and the
*held-volumes* alert lists the volumes still attached to a host three minutes
after it stopped responding.

Kubernetes never moves a container back once its host returns. **Settings >
Placement > When a host comes back** can raise an alert offering the moves, or
make them in the update window, leaving apps whose backup job is due where
they are (see [Settings](wiki/Settings.md#when-a-host-comes-back)).

## Container groups

Homestead's own containers - Homestead itself, the Samba that serves shares,
and the backup storage moves go through - sit in a **Homestead** group of
their own, unless you put them in another.

Workloads can be gathered into groups - Media, Home, Monitoring, whatever suits
- from **Group** in a container's menu, or **Groups** on the Containers page to
tick several and move them at once. Containers then shows each group under a
divider that folds, ungrouped workloads last, and a chip per group shows that
one alone; the search box matches group names too. Sorting a column sorts
within each group. A group is the `homestead.io/group` annotation on each
Deployment, so it needs no list of its own and exists while something is in it.

## Placement rules

Placement for the whole cluster - Kubernetes' default, spread by capacity, or
hot-spare standby hosts - is one choice in **Settings → Placement**, beside
moving containers back when a host returns and a forecast of the room left if
each host fails ([Settings](wiki/Settings.md#how-hosts-share-the-work)). What
follows is placement app by app.

Start and deployment reviews show **Launch host** above the capacity estimates.
Required hosts are pins; preferred hosts allow failover. With automatic placement,
Kubernetes chooses from the eligible hosts when the workload launches. Per-host
memory projections do not mean that a host has already been selected. Resuming
a paused VM identifies the host of its existing launcher.

A container's editor has a **Placement** step - also reached from
**Placement** in its menu - at the three levels there are. The containers in
one pod always run together on one node; that is what a pod is, so to run one
apart it becomes a workload of its own. The workload's copies can be spread
across nodes or kept near a preferred node. And the workload can be kept with
or apart from other workloads. Each rule is a preference or a requirement:

- **Spread instances** puts its own instances on different nodes, so losing a
  host does not take every copy;
- **Run on the same node as** keeps it with another workload, for apps that
  talk constantly or share a device;
- **Keep off the node of** keeps it away from one, for two DNS servers or two
  apps that would compete for a disk.

They become pod affinity terms matched on each workload's own selector. A
preference steers the scheduler and still lets the pod start anywhere; a
requirement leaves it pending rather than break the rule. The editor warns
when a rule cannot be met - more required-apart instances than nodes, or
instances spread across nodes that share a single-node volume. The rules are
recorded in `homestead.io/placement`, so an edit replaces only the terms
Homestead wrote and leaves any added by hand or by a chart.

## Start order

An app can **start after** other apps: a database before the app that uses
it, say. The setting is the `homestead.io/starts-after` annotation on its
Deployment. The apps it names can be Deployments or StatefulSets. From it Homestead renders a start gate, a small init container
(`homestead-start-gate`) that is always first in the pod. It waits until each
app it names answers on its Service's TCP port, then exits, and only then do
the app's own containers start. A Service routes only to pods that are ready,
so an app that answers is an app that is ready. The gate reads no Kubernetes
API and needs no extra permission, so it works with Homestead down.

Because the gate is part of the pod, the order holds for every new pod of the
app: a cold boot after a power cut, a host reboot or drain, a rollout, a Flux
reconcile once the lines are committed, and a scale-up, as well as the starts
Homestead makes. It does not cover a container restarting inside a pod that is
already running, or an app it needs going away later.

Homestead itself orders only **scheduled** starts: when several apps' power
schedules start them in the same minute, the ones others start after go first.
Every other start (outage actions, apps given back after maintenance, starting
several apps by hand) is left to the gate, which does the waiting.

- **Waiting:** up to a timeout between 30 s and 60 min (5 min by default).
  After it the app either starts anyway (the default; an alert says it started
  without that app) or keeps waiting (an alert says so). A rollout waiting that
  long can pass Kubernetes' progress deadline (600 s by default) and show as
  not progressing; it carries on once the gate opens.
- **Refused when saved:** a loop between apps (in any namespace), more than 10
  apps, Homestead itself, its helpers and system apps as the one that waits
  (they can be waited for), an app with no Service and TCP port that can show
  it is ready (ExternalName, no selector or `publishNotReadyAddresses`), a port
  not on that Service, and a pod without cluster DNS: `dnsPolicy` `Default` or
  `None`, or host networking without `ClusterFirstWithHostNet`.
- **What changes:** saving, changing or clearing it restarts the app once;
  saving the same setting again restarts nothing. An unrelated edit keeps it as
  it is, even when an app it waits for has since been removed (an alert names
  that app). The gate runs Homestead's own image, of the release that wrote it,
  and keeps that image until its setting changes, so upgrading Homestead
  restarts no gated app. The first gate saved pre-pulls the image to every host
  that does not have it, so a cold boot without internet can still start a
  rescheduled app.
- **Flux and Argo CD:** an app they apply is never written. Edit shows the
  annotation and the gate as lines to commit (for a HelmRelease, as chart
  values, or a post-renderer patch when the chart takes no extra init
  containers).
- **Automatic updates:** new pods that are waiting in their gate are not
  rolled back. They get the gate's timeout on top of the usual 10 minutes;
  after that the job fails, and says so, without rolling back.
- **API:** `GET /api/workloads/starts-after?ns=&name=` (viewer) gives the
  setting, the gate's state, who applies the app and the apps to choose from
  (`candidates`: `{ns, app, kind, stopped, services}`, Deployments and
  StatefulSets), and `hint`: the rules worth adding (below), each
  `{ns, app, service, port, provides}`.
  `POST /api/workloads/starts-after` (operator) saves `{ns, name, after:
  [{ns, app, service, port}], timeout, on_timeout}`, with Edit's checks;
  with `"lines": true` it saves nothing and answers `{git}`, the lines to
  commit for that setting. Edit's save (`POST /api/edit`) takes the same
  object as `starts_after`. Both take `"restore_gate": true` to render a gate
  changed outside Homestead from the setting again: the same setting saved
  again without it is no change. The Apps list's rows carry
  `starts_after`, `start_gate`, `start_wait` and `start_hint`
  (`{ns, app, provides}` only); a start plan carries `waits_for`, and
  `waits_for_error` when that could not be read.
- **Hints:** an app whose settings or ConfigMaps name a database, cache or
  broker it has no rule for (the links Architecture draws, see "Links
  between apps" in `docs/security.md`) gets a hint on its row, in its status
  card and in its details. It is offered only for a Deployment that can
  wait, a target that is the only app behind its Service, is not stopped and
  does not use the app in turn, and a rule that passes every check above on
  a fresh read and fits under the 10-app limit. None is offered while the
  links, the StatefulSets or the Services cannot be read, or when the links
  were last read more than two minutes ago. Edit's form uses only links
  already read, never a new reading. For an operator the row's button opens
  Edit at Placement, where the hinted app comes first in Starts after's
  list; nothing is filled in, and only Edit's save writes, after its
  review.

## Workload logos

Container create, edit, import, and App Store flows accept an optional public
HTTP(S) raster-image URL. Before changing the workload, Homestead validates the
destination, blocks private/link-local address resolution and credentialed
URLs, limits the response to 256 KiB, and stores the verified image by content
hash under `$DATA_DIR/icons`. Deployments keep both the same-origin cached URL
and the original source annotation, so cards do not depend on the remote host
and the source remains editable. SVG is deliberately not accepted. Cached
content-addressed image paths are public so browser image loads do not depend
on session cookies; workload data and original source annotations remain
authenticated.

## Configuration

With the Helm chart, a setting that has no chart value of its own is set in
`extraEnv`, for example `--set 'extraEnv[0].name=SESSION_TTL_HOURS' --set-string 'extraEnv[0].value=24'` (quoted, so zsh leaves the brackets alone).

| Environment variable | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | HTTP listen port |
| `WEBROOT` | `/web` | bundled static UI directory |
| `DATA_DIR` | `/data` | persistent operation history, audit, and workload-icon cache directory |
| `DEFAULT_NS` | `lab` | namespace for new workloads |
| `SMB_NAMESPACE` | `lab` | namespace containing the managed Samba deployment |
| `SAMBA_UID`, `SAMBA_GID` | `100`, `101` | the user and group Samba uses on shared volumes (the chart's `samba.uid` and `samba.gid`) |
| `SAMBA_IMAGE` | `dperson/samba:latest` | image Samba is installed from when the first share is created |
| `NFS_IMAGE` | `pedroetb/nfs-server:v2.4.0` | image used by the optional NFSv4 server |
| `STORAGE_CLASS` | `longhorn-r2` | default StorageClass for new volumes, VM disks, moves and the object store while it exists and is usable; else the class the cluster marks as default, else the first of `longhorn-r2`, `harvester-longhorn`, `longhorn` (the manifest sets `longhorn`; the chart leaves it empty) |
| `LB_IP` | empty | shared kube-vip address |
| `SESSION_TTL_HOURS` | `12` | idle window for an ordinary session |
| `SESSION_REMEMBER_DAYS` | `30` | idle window when "keep me signed in" is ticked |
| `SESSION_MAX_DAYS` | `90` | hard limit on a session's age, however active |
| `ENABLE_NODE_POWER` | `true` | Guarded, admin-only reboot/shutdown; set `false` to disable |
| `COMMUNITY_CATALOG_URL` | AppFeed | the App Store's default catalogue feed; Settings can override it |
| `FILES_IMAGE` | Homestead's own image | image of the helper pod that browses and edits files on a volume |
| `FILES_SESSION_SECONDS` | `14400` | how long that helper pod may live (4 hours) |
| `FILES_IDLE_SECONDS` | `60` | how long that helper pod stays after the last action in the file manager |
| `ALLOWED_HOSTNAMES` | empty | the only hostnames Homestead answers to, separated by commas; empty answers every name. IP addresses, `localhost`, the Service's own names and the health checks always work. List every name people, linked clusters and API clients use |
| `CF_ACCESS_TEAM_DOMAIN`, `CF_ACCESS_AUD` | empty | require Cloudflare Access's signature on requests through a tunnel |
| `HOMESTEAD_HELM_RELEASE` | empty | the Helm release Homestead was installed as; the chart sets it, so Settings gives the release's `helm upgrade` for permissions instead of `deploy/rbac.yaml` |
| `HOMESTEAD_NODEPROBE_AUTO_INSTALL` | `true` | install the node probe at start; `false` leaves it to Cluster → Add-ons (the chart's `nodeprobe.enabled`) |
| `REGISTRY_AUTH_HOSTS` | empty | comma-separated sign-in servers trusted with registry credentials, for a registry whose sign-in server is on another host |
| `PUSH_CONTACT` | project URL | the `mailto:` or `https:` contact push services see in Homestead's VAPID token |

## Local verification

The production image contains no build tools. CI performs the checks before the
image is published:

```bash
python -m pip install --only-binary=:all: --require-hashes -r requirements-topology.txt
python -m pip install --only-binary=:all: --require-hashes -r requirements-test.txt   # test-only, not in the image
python -m unittest discover -s tests -v
for file in web/js/*.js web/sw.js; do node --check "$file"; done
node --test tests/*.test.js
docker build --build-arg VERSION=dev -t homestead:dev .
```

Use Python 3.12. The allocation collector's tests need the pinned gRPC/Protocol
Buffers packages above; the ordinary telemetry probe still runs on the standard
library alone. Linux CI exercises a temporary fake kubelet Unix socket without
contacting a cluster. Those transport tests are skipped on Windows.

The PodResources collector is opt-in under **Cluster → Add-ons → Node probe →
VM placement checks** (administrator only). It adds a root sidecar with all Linux
capabilities dropped, a read-only filesystem, the existing dedicated kubelet
`pod-resources` directory, and the host boot-ID file. No broad kubelet tree,
account key, or Kubernetes API token is supplied to that sidecar. Requests and
responses use a separate authentication Secret; traffic is authenticated, not
encrypted, and requires a trusted cluster network. The configured socket directory
must already exist on every probe node; custom kubelet roots need their own path.

Enable, disable and path changes restart probe pods, not workload containers or
VMs. The collector requests 32 MiB and has a 96 MiB limit per node. Disabling
removes only its sidecar and dedicated mounts; it does not delete any workload
PVC or authentication Secret. The latter remains owned by the probe DaemonSet.
Changing configuration requires a fresh probe UID/resource-version read and
never overwrites an unmanaged sidecar or foreign authentication Secret.

Enabling checks first reviews every current probe node's capacity. RAM warnings
can be acknowledged separately; hard request shortfalls and incomplete rollout
inventory cannot. Existing opted-in helpers follow Homestead image upgrades when
capacity allows. Otherwise the settings dialog explains the pending update;
**Save settings** performs a fresh review. **Check hosts** shows per-host evidence
status, not just whether the helper process is running.

NUMA admission authenticates fresh PodResources readings against the current probe,
host UID/boot ID, physical topology and kubelet configuration. It accounts for
assigned exclusive CPUs, memory-manager allocations, hugepage reservations and
pending workloads together on each NUMA cell. Joint VM reviews debit each proposed
placement and recheck before later writes. Policy or dependency changes invalidate
the approval; resume of an existing UID-owned launcher is not a new allocation.

Supported locality checks require Static CPU and memory managers; multi-NUMA hosts
also need pod-scoped `single-numa-node` topology policy. Supported kubelet version
shapes are upstream 1.28–1.36 and their k3s/RKE2 builds, with the known PodResources
v1 schema. Unknown fields/builds, missing evidence, unsupported dynamic resource
claims and unverified device-local NUMA placement fail closed with an explanation.
Homestead does not change kubelet policy. An example fit does not pin the VM,
reserve resources, prove guest readiness or guarantee failover. Concurrent starts,
webhooks and actual vendor launchers still require disposable-cluster validation.

## Security notes

Passwords use PBKDF2-HMAC-SHA256 with per-user salts in the `homestead-auth`
Secret. Sessions are HMAC-signed, `HttpOnly`, `SameSite=Strict` cookies and all
mutations require a custom anti-CSRF header. Roles are enforced server-side.
Every response carries a Content Security Policy that forbids framing and
scripts from elsewhere; sign-in attempts are limited per address and per
account; request bodies over 8 MB are refused.

### Drive health

Each drive carries a verdict — healthy, needs attention, critical, or not
reported — drawn from its SMART counters against the thresholds in **Settings → Monitoring → Drive health**, not from the drive's own overall-health bit, which reads
PASSED until failure is imminent. Where a drive reports a measure of remaining
life it is shown as a percentage: NVMe endurance used, a SATA SSD's life-left
attribute, or failing both, how close the worst pre-failure attribute sits to
its manufacturer threshold. A drive that reports no such figure shows nothing
rather than a made-up number.

The probe's scripts travel inside the Homestead image. On start, Homestead
compares them with the ones the installed probe is running and replaces them if
they differ, restarting the DaemonSet — so upgrading Homestead upgrades the
probe, with no manifest to re-apply. It updates whichever name the probe already
has. The leader installs a missing probe automatically, including on existing
clusters, and retries unsuccessful installations. An explicit installer opt-out
or removal after successful installation is preserved. Administrators can retry
from **Settings → Hardware and storage → Add-ons**. **Settings → Homestead**
still shows what the last check decided. `kubectl apply -f
deploy/nodeprobe.yaml` still works for anyone who prefers it.

`deploy/nodeprobe.yaml` is generated from `server/homestead_probe.py` and the
scripts in `server/probe/`, so the manifest applied by hand and the objects
Homestead installs itself are the same objects. Run
`python scripts/render_nodeprobe.py` after changing either; a test fails if they
disagree.

### Naming an installation

The line under the Homestead wordmark, and the footer on a phone, show whatever
**Settings → Homestead → About this installation → Site name** is set to, alongside the
running version. It starts blank, in which case only the version is shown.

### Sessions

A session has two clocks. The **idle window** is how long it survives with
nothing happening, and it restarts whenever the session is used — so nobody is
signed out in the middle of a task. The **absolute window** is how long a
session may live at all, and it does not restart, so a cookie copied off a
machine stops working whatever the holder does with it.

| | idle | absolute |
| --- | --- | --- |
| ordinary sign-in | 12 hours | 90 days |
| "keep me signed in" | 30 days | 90 days |

The cookie is refreshed once a session passes the halfway point of its idle
window, so an open browser is not handed a new one on every request. `Secure`
is set when the request arrived over TLS, directly or through a proxy that sets
`X-Forwarded-Proto`; it is left off over plain HTTP, where a `Secure` cookie
would never be sent back.

Long sessions are safe because they stay revocable. Every token carries the
account's version number, checked against the stored record on each request, so
changing a password or using **Sign out everywhere** invalidates every session
for that account immediately, on every device. The role is re-read from the
store rather than trusted from the token, so a demotion takes effect at once
rather than at the next sign-in.

Homestead's ClusterRole lets it update that role itself (with Kubernetes'
`escalate` verb), so each release can bring the permissions it needs. That is,
in effect, cluster-admin; so is starting privileged pods with host access, which
the node probe, image cleanup and node power already do. The right is limited
by name to Homestead's own role and binding.

Interactive container consoles require operator access. The supplied manifest
grants `pods/exec` only through the `homestead-console` Role in the `lab`
namespace—not through the cluster-wide role. The proxy independently restricts
sessions to `DEFAULT_NS`, validates the exact running pod and application
container, checks the browser origin, and keeps the service-account token on the
server. Session start/stop metadata is written to
`$DATA_DIR/console-audit.jsonl`; terminal input and output are not recorded.

The supplied Service is plain HTTP. Put it behind TLS before exposing Homestead
outside a trusted LAN - see [Publishing through a Cloudflare
Tunnel](#publishing-through-a-cloudflare-tunnel). Host power control is disabled
by default because it requires a short-lived privileged helper pod.

## Repository layout

```text
Dockerfile                    production container image
server/server.py              stdlib HTTP server and Kubernetes API client
server/homestead_*.py         feature modules: updates, networking, storage, imports
server/homestead_names.py     the names Homestead writes, and the ones it still reads
web/                          browser UI, no build step
web/vendor/monaco/            vendored Monaco editor subset (see its README)
web/assets/                   Homestead SVG identity
web/icons/                    installed-app icons (from scripts/render_icons.py)
web/sw.js, manifest.webmanifest  the installable app's service worker and manifest
deploy/deploy.yaml            namespace, RBAC, Longhorn PVC, Deployment, Service
deploy/nodeprobe.yaml         automatically installed per-node telemetry and device inventory
deploy/rbac.yaml              Homestead's permissions alone, for existing installs
charts/homestead/             the Helm chart (from scripts/render_chart.py)
.github/workflows/ci.yml      tests and container build validation
.github/workflows/release.yml multi-architecture GHCR and screenshot release pipeline
scripts/deploy.sh             deploy a published image through an RKE2 host
scripts/render_nodeprobe.py   regenerate deploy/nodeprobe.yaml from the probe's source
scripts/render_icons.py       regenerate web/icons/ from the mark's geometry
scripts/bump_version.py       move every file that names the release to a new version
scripts/render_rbac.py        regenerate deploy/rbac.yaml, the permissions alone
scripts/render_chart.py       regenerate charts/homestead from the manifests
scripts/render_route_roles.py regenerate docs/route-roles.md, which role each route needs
scripts/capture_screenshots.mjs  the release screenshots, from demo data
scripts/capture_mobile.mjs    the README's phone pictures, in phone frames
scripts/audit_dialogs.mjs     every dialog, desktop and phone, checked against docs/design.md
scripts/audit_pages.mjs       every page, desktop and phone, checked against docs/design.md
web/js/ui.js                  the components dialogs are built from (docs/design.md)
docs/wiki/                    the wiki's pages, published by .github/workflows/wiki.yml
```

## Container releases

Every `vMAJOR.MINOR.PATCH` tag runs the full test suite and publishes an
`amd64`/`arm64` image to GitHub Container Registry with SBOM and provenance.
For a release such as `v2.10.0`, the workflow publishes:

```text
ghcr.io/homestead-lab/homestead:2.10.0
ghcr.io/homestead-lab/homestead:2.10
ghcr.io/homestead-lab/homestead:2
ghcr.io/homestead-lab/homestead:latest
ghcr.io/homestead-lab/homestead:prod
ghcr.io/homestead-lab/homestead:prod-sha-<short-commit>
```

The workflow authenticates with its short-lived `GITHUB_TOKEN`; no registry
password is stored in the repository. Create and publish a release with:

```bash
git tag v2.10.0
git push origin v2.10.0
```

The official Homestead package is public and can be pulled without registry credentials.
The OCI source label in the image links releases back to this repository.

Each tagged release also launches Homestead against deterministic demo data,
captures every page and the main dialogs in headless Chromium
(`scripts/capture_screenshots.mjs`), and attaches them to the GitHub release.
It also takes the main pages at a phone's size and draws them in phone frames
on a gradient (`scripts/capture_mobile.mjs`): the README's main image and phone
gallery. The README's pictures and every picture in the wiki link to the
latest release's, so they follow it; no live cluster data or credentials are
used.
The wiki itself is written in `docs/wiki` and published by
`.github/workflows/wiki.yml` whenever it changes on `main`.
