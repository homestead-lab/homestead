# Troubleshooting

Start with **Settings → Homestead**: it shows which background parts of Homestead are
working and the last error of any that are not. The job tray (bottom right)
keeps every job's steps and errors across restarts.

## Node doctor

On any node of a k3s, RKE2, Harvester or plain Kubernetes cluster:

```bash
curl -sfL https://raw.githubusercontent.com/homestead-lab/homestead/main/scripts/install.sh | sudo sh
```

Select **Check node health**. It looks at:

- **The host:** the Kubernetes service, disk and inodes, memory, the clock,
  `iscsid` and multipath (Longhorn needs one, and is broken by the other),
  certificate expiry, containerd.
- **The cluster,** where kubectl reaches it (a server): the API, etcd, this
  node (Ready, cordoned?), the other nodes, pods failing or stuck terminating,
  failed pods left behind, Longhorn volumes, CoreDNS, Homestead, and how old
  the newest etcd snapshot is.

![The node doctor](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-tui-doctor.png)

The results are listed by severity: `[FAIL]`, `[WARN]`, then `[ OK ]`.
Selecting one shows what is wrong and why it matters, and offers its fix,
asking first.

![A finding and its fix](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-tui-doctor-fix.png)

The fixes restart a stopped service (which also renews
certificates due within 90 days), turn on time sync or `iscsid`, uncordon the
node, delete failed pods, force-delete pods stuck on a node that is gone,
restart CoreDNS or Homestead, blacklist Longhorn's devices from multipath, or
clean up a full disk. **Apply all safe fixes** applies the safe ones
together.

The main menu also has **Clean up disk space** (unused images, the journal to
200 MB, failed pods, etcd snapshots beyond the ten most recent), **Take an etcd
snapshot**, and on a k3s server **Restore from an etcd snapshot**. That
stops k3s, resets the cluster to the snapshot you choose - after you type
RESTORE - and starts it again. Everything since that moment is lost, but
volumes' data is not in the snapshot; Longhorn keeps that.

`--report` prints the results and exits 0 (healthy), 1 (warnings) or 2
(failures), for cron. `--fix-safe` applies the safe fixes with no
questions. Every fix is written to `/var/log/homestead-doctor.log`.

## Homestead

**The page says "Waiting for the cluster".** Homestead cannot read its user
store from Kubernetes - usually the API server is restarting (an upgrade, a host
rebooting). It retries by itself; the page comes back when the API does.

**A message ends in "(ref" and six letters and digits, or says "Something went
wrong".** Homestead hit an error it did not expect. Its log has a line starting
`error ref=` with the same reference, followed by the details
(`kubectl logs` on the Homestead pod). Give the reference and those lines when
you ask for help. "Homestead could not reach the cluster API (ref ...)", or a
host, means the network or that machine did not answer: try again once it is
back.

**Homestead does not start, and its log says `Homestead did not start: ... is
"..."`.** A number setting in its Deployment (such as `SESSION_TTL_HOURS`)
holds something that is not a whole number of at least 1, for example `12h` or
`0`. Set it to a number, such as `12`, or remove it to use the default.

**Through a Cloudflare tunnel, Homestead shows Cloudflare's "502 Bad gateway ·
Host Error" while other apps work.** The browser is set to show another
linked cluster (the switch in the top bar), and that cluster isn't answering
this one. Cloudflare swaps Homestead's own "is not answering · Back to this
cluster" page for its error page. Open `/api/fleet/home` on the same address
to come back to this cluster. Since 2.8.253, a cluster choice this Homestead
doesn't know, such as one left over from a Homestead that used to answer at
the address, is forgotten by itself. The "not answering" page is served as a
503, which Cloudflare shows as it is.

**An update is stuck with "invalid controller count".** Longhorn refuses a
second pod mounting Homestead's data volume on a migratable class while the old
pod still has it. Note the number of copies, scale to zero, let the volume
detach, then scale back to that number, at least 1 (`lab` for the manifest
install, the release's namespace for Helm):

```bash
kubectl -n lab get deployment/homestead -o jsonpath='{.spec.replicas}{"\n"}'
kubectl -n lab scale deployment/homestead --replicas=0
kubectl -n longhorn-system get volumes.longhorn.io  # wait until it is detached
kubectl -n lab scale deployment/homestead --replicas=<number>
```

Current releases replace Homestead with the Recreate strategy, which avoids
this.

**Homestead does not start after an update.** With one copy, the old Homestead
stops before the new one starts, so a release that fails to start leaves no
page to undo the update from. Kubernetes keeps the release that ran before.
First keep the failed pod's log and events for the report. The failed pod is
the newest one listed (`lab` for the manifest install, the release's namespace
for Helm):

```bash
kubectl -n lab get pods -l app=homestead --sort-by=.metadata.creationTimestamp
kubectl -n lab logs <pod> --previous > homestead-start.log   # no previous container: run it without --previous
kubectl -n lab describe pod <pod> >> homestead-start.log     # an image that cannot be pulled shows here
```

Then put the earlier release back:

```bash
kubectl -n lab rollout undo deployment/homestead
kubectl -n lab rollout status deployment/homestead --timeout=5m
```

This undoes an update made from the page on any install, Helm included. For
an update made with `helm upgrade`, roll the release back instead, so Helm's
record matches what runs (with no revision, `helm rollback` goes to the one
before):

```bash
helm -n <namespace> history <release>
helm -n <namespace> rollback <release>
```

With two copies (Redundancy), the old copy keeps running until a new one is
ready, so the page stays up; the same commands undo the update.

After the undo, settings the failed release saved stay as they are. The
earlier release puts back its own permissions and node probe scripts as it
starts. Updates may offer the failed release again: leave it until a fixed
release is out. The update review also warns before a release older than the
running one.

**Settings says Homestead cannot update its role.** Grant it once, as shown
there. For the manifest install in `lab`, that is:

```bash
kubectl apply -f https://raw.githubusercontent.com/homestead-lab/homestead/v<version>/deploy/rbac.yaml
```

That file names the `lab` namespace. On a Helm install, or any install in another
namespace, do not apply it as it is: it would move Homestead's role to an account
Homestead does not run as, and take its permissions away. Settings shows the step
that fits your install: for Helm, the `helm upgrade` of your release to this
version's chart (see [Updating Homestead](Installing-Homestead#updating-homestead)).

**"Your sign-in has expired" behind Cloudflare Access.** When an access gate in
front of Homestead (Cloudflare Access with Google, say) lets a session lapse,
the page's requests are sent to the sign-in page instead, which a page cannot
follow. Homestead notices, says so, and reloads the page once - a navigation the
gate can take through the sign-in and back. If that keeps failing, it asks you
to sign in rather than reloading in a loop. The installed app (PWA) does the
same.

**Who changed this, and when?** Every change is one JSON line in the Homestead
pods' log (`kubectl logs` on them, the lines starting `{"v":1`) and in
`audit.jsonl` on Homestead's data volume. See
[Settings › Homestead › Homestead's health › Audit log](Settings#audit-log).

### Homestead does not come back after a restart

A host restarted without a drain (a power cut, a plain `reboot`) can leave
Homestead's data volume down, and Homestead waits on its mount. The host's
console then says "Homestead cannot start: its data volume is faulted" or "is
stuck after a restart". Run **Check node health** on a server node: it finds the
case below and offers its fix, which runs only after you agree. Run unattended
(`install.sh doctor report`), it prints the commands instead.

**Its data volume is faulted.** Longhorn marked its copies failed, and brings
such a volume back by itself (auto-salvage) only from a copy on a disk that
takes new copies. A disk below Longhorn's minimal free space (25% by default)
takes none, so the volume stays down. The node probe reports which disk blocks recovery while Homestead is offline.
Longhorn requires a schedulable replica disk for automatic and manual salvage. By hand, free space on that disk, or lower the
minimal free space until the volume is back and then set it back:

```bash
kubectl -n longhorn-system patch settings.longhorn.io storage-minimal-available-percentage --type merge -p '{"value":"10"}'
kubectl -n longhorn-system get volumes.longhorn.io   # wait until it is no longer faulted
kubectl -n longhorn-system patch settings.longhorn.io storage-minimal-available-percentage --type merge -p '{"value":"25"}'
```

**Its data volume is stuck attaching or detaching, or its health is unknown.**
Longhorn can keep its engine or a copy in that state until whatever uses the
volume lets go. Longhorn may still list the volume as attached even though its
engine is not running, because the instance manager that came back with the
host runs none. The node probe's watchdog handles that case by itself, once
per boot. If the volume stays attached with no running engine for five
minutes, the probe on that host stops Homestead and waits for the volume to
detach. If Homestead's pods are still there after a minute, it removes them
outright. Then it starts Homestead again with the number of copies it had.
Whatever happens, Homestead is started again within ten minutes, and an alert
says what was done. When the watchdog has nothing to look after, **Settings →
Homestead → Node probe version** says so, and why. By hand, note the number
of copies, stop Homestead, wait for the volume to detach, and start that number
again, at least 1. Remove pods left from before the restart if they hold the
volume (`lab` for the manifest install, the release's namespace for Helm):

```bash
kubectl -n lab get deployment/homestead -o jsonpath='{.spec.replicas}{"\n"}'
kubectl -n lab scale deployment/homestead --replicas=0
kubectl -n lab get pods -l app=homestead            # any left after a minute:
kubectl -n lab delete pod <name> --force --grace-period=0
kubectl -n longhorn-system get volumes.longhorn.io  # wait until it is detached
kubectl -n lab scale deployment/homestead --replicas=<number>
```

For this, the node probe has its own account, `homestead-nodeprobe`, with a
Role in Homestead's namespace. The Role lets it read and scale Homestead's
Deployment, and read and remove pods there. Kubernetes cannot limit removing
pods to Homestead's own, so the watchdog checks each pod's owner before it
removes it. The account and its Role ship with Homestead, and Homestead never
creates or changes them itself. An installation from before 2.8.335 gets them
by applying Homestead's permissions file once, and the probe then switches to
its own account within a few minutes (the manifest install in `lab`; Settings
shows the step for other installs, and for Helm it is the release's upgrade):

```bash
kubectl apply -f https://raw.githubusercontent.com/homestead-lab/homestead/v<version>/deploy/rbac.yaml
```

To keep this from happening again, Homestead warns before a restart when a
volume would not come back on its own ("After an unclean restart, ... will not
come back on its own"), and flags its own data when it is a shared volume with
one copy of Homestead, or not on the system disk. Each warning names the move
that fixes it.

## Monitoring Homestead itself

Homestead answers these addresses for monitors. None of them needs the page.

| Address | Who may ask | Says |
|---|---|---|
| `/healthz` | anyone | `{"ok": true}` while the process answers. The pod's liveness probe uses it. |
| `/readyz` | anyone | `{"ready": true}` (200) or `{"ready": false}` (503) |
| `/metrics` | an API key, or anyone signed in; off until turned on | Homestead's own health in the Prometheus text format |

**`/readyz`** is ready when the Kubernetes API answered within the last 30
seconds and Homestead could write to its data volume. It says nothing else, so
it is safe to leave open. Which check failed is in `/metrics`
(`homestead_ready_check`); Settings → Homestead shows the API check too.
It checks the API at most every 10 seconds and the volume at most every 30, so
an uptime checker can ask as often as it likes. During a move of Homestead's own
data it answers as `/healthz` does, and its write to the volume goes through
the same fence as every other write, so it never writes while the move holds
the volume. Point an uptime checker at it:

```text
https://homestead.example.com/readyz    expect: HTTP 200
```

The pod's readiness probe asks `/readyz?check=data`. It answers the same way,
but only the data volume counts:

- A copy that can't write its data volume leaves the Service, 20 to 50 seconds after
  the fault began. One failed write doesn't: it is tried again at the next probe.
- A Kubernetes API outage doesn't count, so the page stays up and can say the API
  is down.
- During a move of Homestead's own data it answers as `/healthz` does.
- A lock file Homestead can't verify counts as ready, although every change is
  refused and a move can't start: the page is the only thing that shows why.

Liveness stays on `/healthz`, and how that answers depends on the fault, because
`/healthz` also reads a small file on the volume:

| What the volume does | `/healthz` | `/readyz?check=data` | What happens |
|---|---|---|---|
| Refuses writes: read-only, or full | 200 | 503 | Leaves the Service. No restart |
| Gives I/O errors on reads | 503 | 503 | Leaves the Service, and the pod restarts after about a minute |
| Hangs on reads | times out | times out | The same |
| Reads fine, but a write hangs | 200 | 503 after a minute | Leaves the Service after about 90 seconds. No restart |

**Every copy shares one data volume.** So when that volume fails or fills up,
every copy leaves the Service together and the whole address stops answering,
rather than one copy dropping out or a page that can't save. Only a fault in one
copy's own mount leaves the others serving, and there are others only if you run
more than one copy; the shipped manifest runs one. If the address stops answering,
look from the cluster, not the browser:

```bash
kubectl -n <namespace> get pods -l app=homestead           # READY 0/1, and RESTARTS climbing if reads fail too
kubectl -n <namespace> get events --field-selector reason=Unhealthy --sort-by=.lastTimestamp
kubectl -n <namespace> get pvc homestead-data              # and the volume's own state, in your storage system
kubectl -n <namespace> port-forward deploy/homestead 8080  # then ask /healthz and /readyz?check=data, as in the table
```

This probe comes with the manifest, not the image: an install keeps asking
`/healthz` until its manifest is applied again. A data move accepts either.
**Settings → Homestead → About this installation → Health checks** says when
Homestead's checks differ from its release's, and gives the one fix that suits
how it was installed: a `kubectl patch`, a `helm upgrade`, or the values to set
where Flux or Argo CD reads them. Homestead restarts once the fix is applied.

**`/metrics`** is off until an admin turns it on in Settings → Homestead
(*Metrics for Prometheus*). It always needs an
[API key](API#making-a-key) sent as a bearer token, or a signed-in browser;
without either it answers 401. With one, it answers 404 while off. Any key will
do: it needs the `read` scope, and every key includes it. It gives:

- the version (`homestead_build_info`), whether this copy is ready and each
  `/readyz` check (`homestead_ready`, `homestead_ready_check`), and how long the
  Kubernetes API took to answer the last time it did
  (`homestead_kube_api_seconds`). `/metrics` checks the API itself but never
  writes to the data volume: the volume check is the last one `/readyz` made,
  whichever way it was asked, so with a manifest whose readiness probe asks it
  that check is there once the probe has run. Until something has asked `/readyz`,
  `homestead_ready` and that check are left out;
- whether this copy leads, and how many copies are wanted and ready;
- when each background task last finished well
  (`homestead_loop_last_ok_timestamp_seconds`) and its state
  (`homestead_loop_state`);
- jobs by state, open alerts by severity, hosts and apps by state, and when the
  newest backup finished (`homestead_backup_last_success_timestamp_seconds`);
- counters of what failed since this copy started: jobs by kind
  (`homestead_jobs_failed_total`), Kubernetes API requests by HTTP status, `none`
  when there was no answer (`homestead_kube_api_errors_total`), and alerts and
  app webhooks or push notifications that could not be sent, by channel
  (`homestead_notifications_failed_total`: `alert_webhook`, `app_webhook`,
  `push`). Also every answer this copy sent, by class
  (`homestead_http_responses_total`: `2xx`, `4xx`, `5xx` and so on);
- the memory this copy uses (`homestead_process_resident_bytes`);
- `homestead_metrics_source_up`: 0 for any of these that could not be read
  this time, which are then left out.

Times are Unix timestamps: in a query, `time() - x` is the age. No app, host,
namespace or volume names appear, only counts. The answer is rebuilt at most
every 10 seconds. A counter starts again at 0 when Homestead restarts, which
Prometheus's `increase()` and `rate()` allow for: for example,
`increase(homestead_jobs_failed_total[1h]) > 0` for a job that failed in the
last hour. Every kind of job, `none` and the usual Kubernetes codes are there
at 0 from the start, so such a rule sees the first failure too.

Each copy of Homestead answers for itself: whether it leads, its own background
tasks, its own readiness, its counters and its memory. The cluster's figures
are the same from any copy. Scrape through the Service for one view of the
cluster, or each pod for each copy; the counters are only right per pod. A
Prometheus scrape config, with the key in a file:

```yaml
scrape_configs:
  - job_name: homestead
    scheme: https
    metrics_path: /metrics
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/homestead-key
    static_configs:
      - targets: ["homestead.example.com"]
```

Behind Cloudflare Access, give the scraper an Access service token as well, or
scrape from inside the network.

## Containers

**A VPN container logs `RTNETLINK answers: Operation not permitted`.** It needs
the tunnel device: **Edit → Privileges → VPN tunnel**. See
[Containers](Containers#privileges).

**A container is stuck in ContainerCreating.** Its row says why. The usual
causes:
- a ReadWriteOnce volume already attached on another host - stop the other user,
  or make the volume shareable;
- an RWX volume on a migratable class - see [Storage](Storage#storage-classes);
- a hardware feature no host has.

**A container stays Pending, "unscheduled".** Its card says why the scheduler
cannot place it: not enough free memory or CPU on any node, pinned to a host
that cannot take it, or a port taken. On k3s, an app on the **host network**
with a LoadBalancer Service of its own blocks itself: ServiceLB holds the
Service's ports on every node, the same ports the app needs there. It needs no
Service - it answers on the node itself - so remove the Service under
**Networking**. Moving such an app to k3s leaves the Service behind.

**Apps restarted during the night after a host was down.** That is the job
*Rebalance N containers after host came back*, from **Settings → Placement →
When a host comes back → In the update window**: it moves containers back onto
the returned host. Set it to **Suggest** or **No** to stop it.

**A `homestead.io/standby` taint comes back within a minute of removing it.**
Homestead keeps standby hosts tainted while **Settings → Placement → How hosts
share the work** is **Hot spare** with that host ticked. Untick the host there,
or choose another way to share the work; Homestead then removes the taint itself.

**A low-tier app stays Pending after a host failed.** Low apps wait for room
and evict nothing. Give it a higher tier (Edit → Placement → **When the cluster
is short of room**), or free some room.

**Setting a priority tier says Homestead may not make priority classes yet.**
Its permissions are from an earlier version. **Settings → Homestead → About
this installation → Permissions** gives the one `kubectl` command that brings
them up to date.

**Set reservations from use stopped part way.** One app did not run again
within ten minutes for each turn of its restart; the job names it and what it
reserved before, and the apps after it were not changed. That app keeps its new
reservation: look at its events, and if the reservation is why (its new pod
waits for room, say), set what it had back in **Edit**. Then review again: apps
already changed are not offered again. A skipped app's reason is in the job
too - no host it may run on with room, say, or a reservation changed by hand
since the review.

**Edit shows no suggested reservation.** It needs a day of readings, and
metrics-server (k3s and RKE2 have it). **Settings → Homestead** shows **App
usage history** with when it last read use and its last error.

**A container runs but its image could not be checked.** Open **Image updates**
to see the reason. If the registry is unavailable or rate limiting requests,
wait and try **Check now** later. For an authentication error, check the
registry credentials. These warnings stay out of the notification bell.
Available updates and failed rollouts still appear there.
If the whole check fails, the dialog says why. A check of many images can take a
minute: some registries list thousands of tags.

### An app Flux applies restarted twice

`kubectl rollout restart` on an app Flux's Kustomization applies restarts it twice:
Flux takes `kubectl`'s mark off at its next sync, which changes the pod template.
Use **Restart** in Homestead, whose mark Flux keeps.

## Storage

**New volumes come up degraded, or growing one is refused.** Longhorn has run out
of allocation on a node - see [Longhorn allocation](Storage#longhorn-allocation).
Add a disk, remove old copies, or raise over-provisioning in **Settings → Hardware and storage**.

**A volume is degraded for hours.** Its row says why - usually a copy that
cannot be placed because too few hosts have room.

**A drive died.** Volumes keep running on their other copies. The node's
disk shows as failed with the reason; **Replace failed disk** lets go of it so
volumes can rebuild, then add the new drive. See
[Storage](Storage#when-a-drive-fails).

**A k3s machine stops at an emergency shell after a drive died.** Its
`/etc/fstab` line for the drive lacks `nofail`. At the emergency prompt, run
`nano /etc/fstab`, add `nofail` to that line's options (after `defaults,`),
save, and `reboot`. The machine starts without the drive, and Homestead shows
the disk as failed.

## Networking

**"No free address"** when exposing an app or making a share. Nothing is
handing out addresses: add some under **Networking → Virtual IPs**. See
[Networking](Networking#add-default-and-choose-virtual-ips).

**New hosts cannot join, though the dashboard works.** Something else is on the
cluster's own address - the VIP hosts join through on port 9345. Homestead
names any app using it on **Networking** and in **Settings → Homestead →
Addresses**; give each an address of its own (**Edit → Network**). If
Homestead's own shared address (`LB_IP` on its Deployment) is the cluster's
address, change it to a free one. Homestead no longer offers the cluster's
address, or one another program owns, anywhere it asks for one.

**An app's address does not answer.** **Networking → Address map**
states each address's condition:

- **not reachable** - a node answers for it (ping works) but its Service does
  not carry it, so the ports are refused. Homestead records the address for
  kube-vip within 30 seconds and says so above the cards; if it persists, an
  alert is raised.
- **no node answers** - its apps are running but the load balancer is not
  announcing it: check that kube-vip is running and that the Service has its
  load balancer class.
- **nothing running** - no pod behind it is ready, so no node announces it.
- **port taken** - ServiceLB could not publish the Service on the nodes'
  addresses because another Service holds the port.

On Harvester, also check the address is not given out by your router's DHCP.

**kube-vip or Multus is missing on k3s or RKE2.** **Settings → Hardware and storage →
Add-ons** and **Networking** show **Required components not installed** with
**Install components**. A new installation gets both after Homestead starts;
the job tray shows the progress.

## VMs

**On k3s, a VM's disk is refused: "cannot get access mode from StorageProfile
local-path".** CDI knows nothing of k3s's `local-path` class. From 2.8.154
Homestead spells out the access mode for such a class; delete the VM with its
disk and create it again.

**A VM waits at "Provisioning" or "ImportScheduled".** The VM's card says why
after three minutes - most often the image URL is wrong or unreachable from the
cluster, or its volume cannot be scheduled. **Edit → Disks** can give a failed
disk a new source.

**A VM from a downloaded image stays Unschedulable: "pod has unbound
immediate PersistentVolumeClaims".** Releases before 2.8.132 guessed the name
of the storage class Harvester makes for a downloaded image, and newer
Harvester names it differently. Delete the VM with its disk and create it
again: the image is already downloaded, so it is quick.

**A VM start fails at once: "The VM crashed while starting".** The start job
stops on KubeVirt's first crash and shows its reason, with the full QEMU
message in the job's log. "QEMU was refused permission to signal its own
threads" is a kernel's AppArmor change (Ubuntu's 7.0.0-43, November 2026). It
happens while `kernel.apparmor_restrict_unprivileged_unconfined` is 1, which
Ubuntu sets. Homestead sets it to 0 on k3s and RKE2 hosts that run VMs, once,
in `/etc/sysctl.d/91-homestead-apparmor.conf`, and **Check node health** offers
the same fix. Booting the host's previous kernel works too. A start sets the VM
back to stay off, as it was before.

### GPU passthrough

For initial setup and vBIOS capture, follow [GPU passthrough](GPU-passthrough).

**The VM runs, but the physical monitor stays blank.** Work through these
checks in order:

1. Connect the monitor to the GPU assigned to the VM, select the correct input,
   and check the cable. A motherboard video port belongs to different hardware.
2. On the GPU's host, **Hardware → Devices for VMs → Refresh devices** should
   show IOMMU on and the card handed to VMs. Confirm the VM's **Passthrough**
   tab contains that GPU resource and that it started on a host offering it.
3. In **VM → Edit → Hardware → Display and devices**, set **Display** to
   **Passed-through GPU only**. This selects UEFI and removes the virtual
   display. Save and restart the VM; adding the GPU alone does not choose its boot
   display. A BIOS-installed guest may need a UEFI bootloader repair.
4. If the card needs an explicit ROM, capture it on the host and select the
   downloaded file beside the GPU in **Edit → Passthrough**. Use a ROM from the
   actual card that supports UEFI, then restart the VM. Output that disappears
   when the guest OS takes over also needs the guest's GPU driver checked.

With physical GPU output selected, a blank or unavailable **Screen** (VNC)
console is expected. Use **Serial** if the guest is configured for it, or an
existing guest SSH/remote-desktop connection. Changing back to **Web console
(virtual display)** restores the virtual display at the next start; UEFI stays
enabled. With several GPUs, Homestead does not select a specific connector.

**"GPU ROM reading failed" or the ROM cannot be read.** Stop VMs using the card's
IOMMU group and give the card to VMs before capture. Homestead refuses to detach
an active host display driver during capture. Current releases wake an idle,
runtime-suspended VFIO GPU for the read and restore its power policy afterwards.
Older releases could fail on these cards even when the ROM existed in sysfs.
Update Homestead and try again. If the card still exposes no readable ROM,
upload a dump from that card instead; see
[ROM requirements](Virtual-machines#a-gpus-rom-vbios).

**Only PCI IDs appear in the VM device picker.** Inspect or refresh the host
under **Hardware → Devices for VMs**, then reopen VM Edit. Homestead retains
the inspected model names; the PCI resource ID still identifies what the VM
requests. See [passthrough setup](Virtual-machines#pci-and-usb-passthrough).

**"Device ... is in use by VM ...".** Multiple stopped configurations may use
the same device, but starting requires a free physical allocation. Stop the
named holder and wait for its instance to release the device, or choose another
available resource/host. A stable running VM can keep its own GPU and USB devices
when editing. If an older release reports that VM as its own conflict, update
Homestead and reopen the edit. A **stable, verified resident launcher** error
can still occur during startup, shutdown or migration: wait, refresh, and
review again. See [device sharing rules](Virtual-machines#several-vms-configured-for-the-same-device).

## Moves between clusters

**The backup storage card says "no LAN address".** The S3 server on the source
needs an address on your LAN - one of the source cluster's VIPs. Pick one on the
card, and Homestead checks that the destination can reach it.

**A VM move fails with "no default storageClass found for backingImage".**
Harvester sets up a restored image from a storage class, and releases before
2.8.122 left it to use the cluster's default - which this cluster did not
have. Update Homestead here and **Retry**; it now names a Longhorn class
itself.

**A move failed at "backup".** Update the source cluster's Homestead, then
**Retry** - a failed step picks up where it stopped.

## Asking for help

[Open an issue](https://github.com/homestead-lab/homestead/issues) with the
Homestead version (Settings → Homestead), the cluster type, the job's steps from
the job tray, and any `error ref=` lines from Homestead's log.
