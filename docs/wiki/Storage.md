# Storage

**Volumes** lists every volume in the cluster - Kubernetes calls them
persistent volume claims - with its size, how full it is, who uses it, and
what Longhorn thinks of it.

![Volumes](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-volumes.jpg)

## When a new app copy cannot connect

An app can keep serving requests while its replacement cannot connect to shared
storage. Open **Cluster → Health** and review the affected volume. Homestead
checks the Longhorn file server during app updates and managed host and platform
upgrades. A new transmit timeout on the host network also holds managed host
and platform upgrades for five minutes. Check the affected host's network ports.

Allow Longhorn to recover first. If the file server stays stuck, an administrator
can review a restart. Homestead offers this only for a specific stalled failover
on a Longhorn V1 shared volume. It needs ready hosts and at least two complete
copies on separate hosts. A temporary host helper checks the running engine.

Pause writes and verify a separate, current backup yourself. Homestead asks you
to confirm the backup and type the volume name. It checks again before asking
Longhorn to replace this volume's file server. Apps can briefly lose access,
including Homestead if it uses that volume. Reconnect and select **Check again**.
Check the original job and running app version before starting another update.
Kubernetes may already have completed it.

## When storage fills up

Usage alerts say a volume is full now; the **forecast** on the Volumes page says
it will be, while there is time to act - "frigate-media is full in about 18
days". Homestead keeps a figure a day for each volume's filesystem, each
Longhorn disk and the pool as a whole, for 90 days, and draws a straight line
through the last 30. It lists what fills within 60 days, alerts at 14 days and
calls it critical within 3. There is no estimate until it has a week of figures,
nor when usage is flat, shrinking, or too irregular for a line to mean anything.

## When a rebuild keeps starting over

The **Copies** column shows the current attempt's progress. Open the volume to see where the new copy is being built and when Longhorn last reported a problem. Keep the hosts online until the rebuild finishes. A new attempt can start at zero while the timer continues from when the volume first lost a copy.

Homestead groups a short burst of timeout warnings and the connection closing on the same copy into one rebuild issue. Details show the original warning count when warnings were grouped. These counts cover the issues Homestead observed during the current loss of redundancy. A warning can occur before any data is copied.

For a Longhorn V1 replica fault, search the Homestead application logs for `longhorn_replica_fault`. Allow up to two minutes. The entry identifies the volume, copy and host. If the engine still has the matching trace, `failed_request_ms` measures the entire failed operation. Replies during that wait show that the connection could still carry messages. They cannot rule out intermittent packet loss.

The node probe samples physical disks and the default network interface once a second. Homestead keeps three minutes of counters in memory and summarizes the 20 seconds before a fault and five seconds after it. Look for a busy disk with a growing queue, periods without completed reads or writes, and changes in network error or link counters. The highest interval average includes other users of that disk. Missing readings mean the evidence was unavailable. A host move, log rotation or a probe restart can leave gaps.

Repeated failures with only one complete copy raise a critical Cluster Health issue. Review the host and disk holding that copy. If a rebuild repeatedly fails reading a snapshot, preserve the source and its snapshot chain. Recover current files onto independent healthy storage or restore a verified external backup into a new volume. Verify the recovered files and any copy errors before switching workloads. A fresh file-level copy can avoid unreadable blocks belonging only to snapshot history.

After two recorded rebuild failures during the current loss of redundancy, an administrator can open the volume menu and choose **Pause rebuild retries**. Review how many complete copies will remain. If a rebuild is running, **Pause pending** lets it finish. Homestead lowers the target between attempts only while the reviewed complete copies remain. If the rebuild succeeds, Homestead clears the pending request and keeps all copies. Homestead saves the original copy target on that volume. **Retries paused** stays visible even when Longhorn reports the reduced target as healthy. Choose **Resume rebuild retries** to restore the saved target. A pause with one complete copy leaves the data dependent on that disk.

For a shared Longhorn V1 filesystem, choose **Recover volume** and select a storage class restricted to independent disks on at least two hosts. The review lists eligible hosts and affected workloads. Homestead copies files with the original mounted read-only while apps keep running. Under **Recent jobs**, choose **Review write pause** when the online copy finishes. Confirm when the listed workloads can stop. Homestead then syncs changes, compares file contents by checksum and checks ownership, permissions, ACLs and extended attributes. A file read error or a difference holds the job for inspection. After verification, the replacement takes the original claim name and the workloads restart. The original volume and its snapshot history remain available under **Old copies**. The replacement contains the current filesystem.

### Rename a volume claim

From **Volumes**, choose **Rename volume** and enter an unused claim name in the same namespace. The review names the apps that will go offline, the apps that will stay stopped, and every file share that will be interrupted. Finish file transfers first. Type the full new name to start. Your files stay on the same disk, and shares return at their usual addresses when the file server is ready.

Homestead protects the existing disk with Retain, reserves the destination name, pauses its writers and binds the same PV directly to the destination claim. The job updates the mounts and managed share definitions, restores the reviewed replica counts, and waits for the apps to become Ready. **Recent jobs** shows the current step and explains a pause. If a controller or the binding changes unexpectedly, the job pauses. A step that waits for 15 minutes times out and keeps its recovery record. Check the named resource, then use **Resume** in Recent jobs to continue from that step. The original reclaim policy is restored after verification.

The workflow supports standalone Longhorn claims used by Deployments. Controller-owned claims, VMs, active Jobs, autoscaled apps and unsupported consumers need their owner to coordinate the change. Update external manifests and clients that refer to the old claim name. The backing volume ID and the share names stay the same.

### Offline repair of a retained original

An administrator can open **Repair offline volume** on a detached, single-copy V1 claim, or **Review offline repair** under **Old copies**. The review identifies the backing volume. A retained PV uses its own name for confirmation, even if the production replacement has inherited the old claim name.

**Check rebuild space** compares the complete snapshot-chain footprint with each eligible disk's free space above Longhorn's reserve. It checks the provisioned size separately against the disk's scheduling limit. Space must fit on one other host. The review shows the shortfall and rechecks it at confirmation. **Start offline rebuild** sets this original's target to two replicas on separate hosts and enables Longhorn's per-volume offline rebuild. Track progress under **Volumes**. Longhorn may retry or wait for placement. A rebuild reads the entire source chain and writes a new replica, which can increase I/O latency for other workloads on those disks.

**Inspect a disk read error** is a separate, read-only diagnosis. Enter the host disk name and 512-byte sector from the kernel error, the base snapshot filename and its logical 4 KiB block. Sector mapping requires a whole, unstacked host disk formatted with ext4. The host checks its physical mapping and the guest's ext4 allocation in every snapshot view and directly reads the surrounding 2 MiB. A readable block returns its checksum. An unreadable free block offers a separate permanent repair only after all checks pass. Verify an independent recovery copy, acknowledge the risk, and type the exact original claim or PV shown. Homestead rechecks the evidence, writes zeros to one block, flushes it and compares the full range again. Each confirmation covers one 4 KiB block. An additional unreadable block in the 2 MiB range stops the repair before the write. The expected checksum comes from the 511 readable blocks in the original range plus zeros for the reviewed block. A matching readback verifies this write. Historical contents require separate backup evidence. Rebuild the full replica separately to exercise the remaining snapshot data.

The block helper supports a linear, unencrypted V1 chain with 4 KiB, checksummed ext4 on a whole host disk. Partitioned or stacked host devices, allocated blocks, unclean or unsupported filesystem views and existing snapshot checksums require manual investigation. If a request loses its response, inspect the range again before deciding what to do.

## Reading the table

The **Usage** column separates three different measurements (GiB = 1,024³ bytes):

- **Files** and its bar: fresh filesystem usage from kubelet, against the
  filesystem's capacity. Formatting can make that capacity slightly smaller
  than the provisioned device. Shared observations are never summed.
- **Last measured** shows a saved reading for a detached volume. Homestead
  checks that the reading belongs to the same volume and claim. It can use
  a dated storage history reading for up to 90 days. Opening Volumes leaves
  stopped apps and disks alone. The live bar returns when the filesystem
  reports usage again. If there is no matching reading, the row shows the
  provisioned size. Block devices only show the provisioned size.
- **Provisioned**: the logical size requested for the volume.
- **Longhorn footprint**: allocated blocks including snapshots and untrimmed
  blocks, not a sum across replicas. It can legitimately exceed the provisioned
  size, for example after an expansion snapshot. It is not used for the files bar.

Review snapshots and recovery needs before choosing cleanup; Homestead does not
automatically delete recovery points to bring the footprint below the volume size.
See Longhorn's [space consumption guide](https://longhorn.io/kb/space-consumption-guideline/).

| Badge | Means |
|---|---|
| **RWO** / **RWX** | one host can mount it (ReadWriteOnce), or many at once (ReadWriteMany, served by Longhorn over NFS) |
| **×3**, **×2** | how many copies Longhorn keeps. **×1** is orange: one failed disk loses that volume; so is a count with a copy it cannot place |
| **on k3s: nvme0n1 + OS disk** | where each copy is: its host and disk - the device a disk Homestead set up is named after, **OS disk** for the system drive (its default folder, or its free space). A copy that is not running is orange. Hover for the whole story |
| **V1** / **V2** | Longhorn's data engine - V1 is the standard one; V2 (SPDK) is faster, with more to set up |
| healthy / degraded / faulted | degraded usually means a copy is being rebuilt, and the volume still works meanwhile; the row says why |

When nothing is using a volume right now, **Attached to** says why - which is
what tells you whether its data is wanted:

| Shows | Means |
|---|---|
| **nextcloud · stopped** | a container, VM or job is set up to use it and is stopped; its data waits for the next start |
| **orphaned** | nothing refers to it at all - no container, VM or job. If its data is not wanted, it can be deleted |
| **no claim** | its claim is gone and the volume was kept: an old copy from a storage class change, or a claim deleted with its data retained |

**Show N unused** at the top lists just the orphaned and unclaimed ones - the
place to look when freeing space.

A volume opens to its usage over time, snapshots and backups, and what mounts
it. From the row:

- **Grow** - volumes can grow, never shrink. Most apps see the new size
  without a restart. The claim must be bound and its StorageClass must allow
  expansion. Edit checks these before enabling the size field. Replica count
  can still be changed when expansion is unavailable.
  If an older Homestead release removed a restored volume's class, an admin
  can use **Repair resize support** in Edit. Homestead checks the bound
  Longhorn volumes and recreates their class before you resize. It does not
  change the volume size or copy its data. Restore cleanup keeps classes
  while any claim or retained backing volume references them. VM disk and
  share edits use the same expansion checks; a disk with an expansion
  pending cannot be reduced to its old reported capacity.
- **Files** - a two-pane file manager: browse, upload, download (a folder as
  a zip), rename, delete, permissions and owners, copy or move to the other
  pane (another volume too), and edit text files in the same editor VS Code
  uses. A helper pod mounts the volume on the host it is attached to, so a
  volume an app is using opens while the app runs, and edits change its live
  files; only a ReadWriteOncePod volume, which one pod alone may mount, needs
  its app stopped first. The helper stops a minute after you stop working in
  the manager (the next action starts it again) and after 4 hours at most.
  Closing the manager with its button, X, Escape or navigation stops it at
  once; closing the tab sends a cleanup request when the browser permits it.
  Homestead removes expired pod objects when the cluster API is available.
  Saves keep the old file as `<name>.homestead-bak`.
- **Ownership** - hand the files to the user an app runs as (read from its
  PUID/PGID), for data imported as root by an older release.
- **Snapshots** - **Take snapshot now** and **Back up now**, and the volume's
  list of both - see [Data protection](Data-protection). A snapshot's
  **Browse files** opens it in the file manager, read-only, beside the live
  volume, to download files from it or restore them into the volume after a
  review of what they replace.
- **Change storage class** - below.
- **Delete** - refused while anything uses it. Then you choose: keep the data
  (the volume is released but its disk kept) or delete it for good, after
  typing its name.

If the PVC is already gone, **Delete** inspects the exact retained Longhorn
volume instead of failing on the missing claim. It checks PV ownership,
workload references, CSI attachments and Longhorn attachment tickets. Only
detached, unclaimed backing data can be removed, with a fresh identity check
and exact-name confirmation. A Released PV is handed to CSI's normal Delete
reclaim policy; finalizers are never forced. External backups are kept.

## Upgrading Longhorn V2

Open **Settings → Updates → Platform versions** (also on **Cluster**) and choose
Longhorn's **Upgrade** or **V2 upgrade status**. The upgrade dialog checks hosts,
Kubernetes versions, volume health and actual RW replica placement before starting.

**Live** upgrades keep V2 volumes attached. Longhorn 1.13 requires Kubernetes 1.34+
and a source installation of Longhorn 1.12.2 or later, including its V2 instance
managers. Each affected volume needs healthy replicas on at least two eligible
hosts, with running V2 instance managers and schedulable block disks. Single-host,
ublk and sharded configurations use **Offline**: stop workloads, detach V2 volumes
and wait for their replicas to stop. Homestead does not stop workloads for you.

Back up the volumes and leave space for replica rebuilding. After the manager
rollout completes, Homestead enables Longhorn's V2 rolling controller for a live
upgrade and follows each host through engine relocation, instance-manager update,
engine restoration and volume recovery. Success requires ready V2 pods on the new
image and healthy volumes. V1 volumes retain Longhorn's existing engine-upgrade policy.

**V2 upgrade status** offers pause/resume and the host timeout (normally 60 minutes).
Pausing allows the current host to finish; it does not roll back versions. Enabling
live upgrades also applies to later manager upgrades. The timeout does not apply
while waiting for healthy volumes. Volume expansion and VM live migration using
V2 disks are blocked until every host upgrade finishes, including paused or failed upgrades. Resolve failed replica
recovery or full disks before resuming. Homestead leaves resetting an exhausted
retry controller to Longhorn's manual recovery procedure. Harvester-managed
Longhorn is upgraded through Harvester.

See [Longhorn's V2 upgrade guide](https://longhorn.io/docs/1.13.0/deploy/upgrade/v2-instance-upgrade/).

## Storage classes

A storage class is the recipe for new volumes: how many copies, which engine,
whether VM disks on it can live-migrate. The **Storage classes** card, under
**Settings → Hardware and storage** beside Longhorn's own settings (and from
**Volumes ⋯ → Storage classes**), creates them and picks the default. Kubernetes cannot edit a class once made, so change
means create a new one.

**Copies go on** decides where a class's copies may be. **Different hosts**
(Longhorn's default) puts each on a host of its own, so a host or a disk can
fail; with fewer hosts than copies, the rest are never placed and the volume
runs a copy short. **Different disks** lets copies share a host but never a
disk (Longhorn's `replicaSoftAntiAffinity` on, `replicaDiskSoftAntiAffinity`
off): on a one-host cluster with two drives, a failed drive is survived, a
failed host is not. It is offered first on a one-host cluster, and the
dialog counts the hosts or disks that can hold the copies as you choose.

New classes keep a volume's data when its claim is deleted (**Retain**): the
volume stays on **Volumes** marked **no claim**, to reuse or delete there.
Choose **Delete** for a class whose data is disposable.

One trap worth knowing: a **migratable** class (Harvester's default,
`harvester-longhorn`) makes VM disks that can move between hosts, and a shared
(RWX) volume on it can still only be mounted by one host. Homestead refuses RWX
on such a class and offers ones that work.

### Classes for some disks - SSDs, say

Tag the disks first (below), then choose **Only on disks tagged** - `ssd`, say -
when making a class, and Longhorn puts that class's replicas only on disks with
every tag chosen. **Only on nodes tagged** narrows it to nodes with a tag too.
The form says which nodes can hold its replicas as you choose, and warns when
they are fewer than its replicas (volumes would run a copy short) or none (they
would not start). The class table shows each class's tags.

## Disks

Each node's card lists every disk on the host: the system disk, the disks
Longhorn uses, and any nothing uses yet. **Disks** (on Volumes, on a node, or in
Settings → Hardware and storage) opens them all.

![Disks](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-disks.jpg)

- **Add to Longhorn** (Harvester) - Harvester formats the disk (wiping it first
  if you say so) and gives it to Longhorn, as its own UI does.
- On k3s and other clusters, mount the disk on the host (an `/etc/fstab` line)
  and give Longhorn the folder - or the raw device, for the V2 engine.
- A Longhorn disk can stop taking new copies, have them moved elsewhere
  (**Move copies off**), and be taken away once empty (**Remove from
  Longhorn**). Its files stay on the disk.
- **Add tags** on a Longhorn disk labels it - `ssd`, `nvme`, `hdd`, anything -
  for storage classes to choose by, and **Host tags** does the same for a
  whole node. On Harvester, a disk Harvester added keeps its tags on its block
  device, as Harvester's dashboard does, because Harvester writes the Longhorn
  disk from it and would undo tags set on Longhorn alone.

### Prepare an existing V1 disk for V2

After setting up V2 on the host, open its **Storage** section. On a healthy
V1 disk, choose **… > Prepare for V2**. An administrator completes two
separate reviews:

1. **Evacuate V1.** Homestead checks volume health, full replica sizes, free
   space, tags and placement rules. Confirm disabling new replicas and moving
   existing ones off. Longhorn chooses their destinations. The filesystem
   remains mounted; this approval does not allow an erase.
2. **Review erase.** Continue only after Longhorn has removed the old replicas
   and their replacements are healthy and writable. Check the host and
   device, type its exact name, and confirm erasing it. Homestead removes the
   V1 entry, unmounts the filesystem normally, removes its fstab entry and
   clears its signatures. It registers the device using its stable hardware
   ID and waits for Longhorn to report a ready, schedulable V2 block disk.

Other **V1** disks need room for these replicas. V2 space cannot receive them.
With three replicas across three hosts, clearing a host's only V1 disk
requires a spare V1 disk on that host or another eligible V1 host. The review
checks capacity; it does not reserve it while evacuation runs.

This guided preparation supports dedicated ext4 or XFS filesystems on whole
disks, individual partitions, and ordinary single-segment linear LVM volumes.
A partition or logical volume can share its physical disk with the OS, provided
it is a separate Longhorn filesystem. Homestead reuses that region at its
existing size; it does not repartition, shrink filesystems or remove LVM metadata.
The review identifies the exact region to erase. Subdevices use the AIO driver,
which leaves the physical controller under Linux control. Root, boot, swap,
shared mounts, nested storage, thin pools and complex LVM layouts are refused.
The installer can mount its dedicated Longhorn LV at `/var/lib/longhorn`.
Longhorn also keeps runtime files there, including engine binaries, sockets,
metadata and logs. **That layout cannot be converted while runtime storage
still shares the filesystem.** Homestead names the entries blocking review.
For a supported installer LV, **Runtime maintenance** offers the separate
move and retirement workflow below. Changing **Default Data Path** alone does not relocate those runtime
paths ([Longhorn host paths](https://longhorn.io/docs/1.13.0/deploy/install/)).
Remaining replica, backing-image, lost+found or other files also block erasing.
See [Longhorn block disk drivers](https://longhorn.io/docs/1.13.0/nodes-and-volumes/nodes/multidisk/). Harvester manages its own disks. Resolve backing-image copies
before starting, and attach affected volumes so their writable replicas can
be checked.

Open **V2 preparation** on the disk or its saved task in **Jobs** to return.
You can stop evacuation before approving the erase; replacement replicas
remain and the old disk stays disabled for new replicas. A preparation
helper continues through a Homestead restart. Successful helpers are removed;
their output stays in the task log. A failed or missing helper is never
automatically recreated. Keep the task and inspect its log, the device and
the host receipt in `/var/lib/homestead/disk-v2` before recovering partial
changes; unresolved tasks cannot be dismissed.

Erasing is blocked while another V1 store registration uses the same filesystem,
including an alias or nested folder. Backing-image claims, orphan records,
remaining replica directories and unknown files also block it. Move the data,
or delete it through its normal reviewed action and wait for cleanup; preparation
never deletes volumes to make room. A tracked volume disappearing during
evacuation requires a new review rather than being treated as a successful move.
Immediately before unmounting, the helper makes the filesystem read-only and
checks its contents again. If this final check fails, it keeps the filesystem
read-only for inspection and does not erase it. The task log explains the blocker.

Preparing a physical disk does not convert its volumes. Create a V2 storage
class, then use **Change storage class** on each volume you want to move.
That copies the volume and stops its workloads for the copy.

### Move runtime off a legacy installer LV

Older installations put both Longhorn replicas and its runtime files on the LV
mounted at `/var/lib/longhorn`. Runtime is shared by V1 and V2. New installations
keep runtime on the OS and replicas on `/mnt/longhorn-os`; an existing mount is
never changed by an upgrade.

On the legacy store, open **… → Runtime maintenance**, or **Review runtime move**
from its blocked V2 review. This supports a dedicated, ordinary linear LV in the
OS's single-PV volume group, an ext4 or XFS OS filesystem, Python 3.11 or newer,
and one K3s server or agent service. Other layouts require manual maintenance.
The disk diagram identifies the selected LV and the OS and sibling regions to keep.

1. Move every replica and backing image elsewhere, or remove it through its normal
   separately reviewed action. Wait for cleanup and healthy replacement copies.
   Other registered stores on the same filesystem, residual data, unfinished
   storage jobs, unknown files and automatic default-disk creation block review.
2. Review **Move runtime**. Homestead checks room on the OS filesystem for an active
   copy, a separate archive and 5 GiB remaining. It disables the V1 disk and rebinds
   its existing registration to a protected retained mount. Scheduling stays off.
   This step saves a boot worker and a required K3s startup dependency; it does not
   remove the original files or restart the host.
3. Use **Review host restart**. During the restart, before K3s starts, the worker
   checks device identities, mounts and process use, makes the source read-only,
   and copies and verifies supported runtime files. Runtime goes under
   `/var/lib/homestead/longhorn-runtime/<operation>/active` on the OS, with a separate
   `archive` beside it. A persistent bind mount keeps the fixed `/var/lib/longhorn`
   path. The original LV remains read-only at `/mnt/homestead-retired-<operation>`.
4. Once the host returns, **Review retirement** verifies the retained source and
   archive again. Type the exact device and confirm removal of only the verified
   archived originals. A second separately reviewed restart performs this removal
   before K3s starts. The filesystem, LV boundary, disk configuration and archive
   remain; this action does not format the LV or delete volume data.
5. After retirement succeeds, **Prepare for V2** opens the ordinary evacuation and
   erase reviews for that retained registration. All existing V2 safety checks still
   apply. It is only this separate erase approval that clears filesystem signatures
   and registers the raw LV as a V2 disk. Volumes are converted separately.

A single-host cluster is unavailable during each restart. On a multi-host cluster,
finish one host's runtime workflow before starting another. Each restart still
uses host maintenance's workload, capacity and quorum review; moving runtime never
automatically restarts a host. Resolve other host and
storage maintenance first; do not change its LVM layout, mounts or disk registration
while this job is open. Both the active runtime and its archive consume OS space;
normal runtime growth continues there after the move.

If an inspection or verification fails, the worker blocks K3s startup and preserves
its last durable phase. It never treats an interrupted copy as success or switches
back to an old runtime copy after activation. Open the saved job in **Jobs** and use
**Recheck outcome** when the host is reachable. If Kubernetes cannot start, inspect
`RECOVERY.txt`, `state.json`, `failure.txt` and `journalctl -u homestead-longhorn-runtime`
from the host console. Keep the original LV, archive and startup dependency.
For an **unarmed** job that never started copying, `RECOVERY.txt` provides a local
`recover-staging` command. It verifies the original writable mount, fstab, receipt,
worker and protected retained placeholder before releasing only Homestead's exact
startup dependency. It leaves the disk disabled and all data intact. After explicitly
starting K3s, **Recheck outcome** restores and verifies staging. This recovery is
refused once copying starts, if Kubernetes is running, or if any checked identity
or configuration differs. Interrupted staging can also be repaired directly by
**Recheck outcome** while Homestead remains reachable; no missing helper is silently
redispatched in the background.
Fix the recorded cause and retry the recorded phase; never clear a recovery hold
by deleting the receipt or forcing an erase. Interrupted retirement resumes only
when every remaining file still matches its archive. Unknown files, unreadable
process state, private mounts or open files block removal.

## When a drive fails

A volume keeps running on its other copies when a drive dies, and Longhorn
starts rebuilding the lost copies on other nodes after about ten minutes -
**Volumes** shows each rebuild's progress. What it cannot do alone is let go
of the dead disk: it keeps the disk, and the failed copies it held, until told
otherwise. A volume that already has a copy on every other node then has
nowhere to rebuild until that node has a working disk again.

The failed disk shows on its node, and in **Disks**, with what happened in
words - *Harvester no longer finds this drive*, or *nothing is mounted at
/mnt/disk2* - and an alert goes out. **Replace failed disk** reviews every
volume that had a copy on it:

| Outcome | Means |
|---|---|
| **rebuilds elsewhere** | another node has room and no copy yet: it rebuilds there now |
| **waits for the new disk** | every other node already has a copy: it rebuilds on this node once the new drive is added |
| **only copy** | a single-copy volume that lived on this disk |

Then, as a job you can follow and carry on if interrupted: new copies stop
going to the disk, its failed copies are let go of (only where a healthy copy
exists elsewhere), the disk is taken out of Longhorn - on Harvester, released
the way Harvester's own UI does it - and Harvester's record of the dead drive
is cleared. Add the new drive with **Add to Longhorn** and the waiting copies
rebuild onto it.

**Only copies are never given up unless you say so.** A drive that is only
unplugged, or not mounted, comes back with its data - reconnect it instead.
If it is truly dead, restore those volumes from a backup (Data protection), or
tick *Give it up* and type the disk's name.

### Booting with a dead or missing drive

- **Harvester** mounts the drives it manages itself, so a host starts without
  one; the disk shows as failed, as above.
- **k3s and other Linux** mount Longhorn's drives from `/etc/fstab`. A plain
  line there makes the host wait for the drive and stop at an emergency shell
  when it never appears. **Add to Longhorn** mounts a drive the safe way, as
  below: `nofail` so the host starts without it, and the empty folder locked
  (`chattr +i`) so nothing is written onto the system disk in its place -
  Longhorn marks the disk failed instead.

### Adding a disk on k3s or RKE2

**Add to Longhorn** on an unused disk sets it up from Homestead, as Harvester
does on Harvester. It first looks at the disk on its host, changing nothing:
its size and stable name, its partitions and filesystem, whether it is the
system disk or mounted, and - mounting it read-only for a moment, without
replaying a journal - whether it already holds Longhorn's data. Then it offers
only what is safe for what it found:

- **Format the disk** (a blank disk) - ext4 or XFS, typed to confirm;
- **Keep its Longhorn data** (a disk from before, V1) - mounted as it is, with
  no format. Replicas that belonged to another cluster show in Longhorn as
  orphaned data; volumes come back from their backups;
- **Erase and format the disk** (a disk holding anything else) - typed to confirm;
- the **V2 engine** is given the raw device by its `/dev/disk/by-id` name.

Before it changes anything, Homestead looks at the disk again and compares it
with the one you reviewed: its stable name, size and filesystem. Device names
such as `/dev/sdb` can move to another drive after a restart or when a drive is
plugged in. If the disk at that name has changed since you reviewed it, nothing
is changed and the dialog asks you to check it again. When an attempt fails, the
dialog looks at the disk again and shows it as it is now.

A disk is erased, formatted or given raw to the V2 engine only when it has a
name of its own under `/dev/disk/by-id`: its model and serial number, or its
WWN. Two blank drives of the same size otherwise look the same, so a drive
that took the reviewed one's name could be erased in its place. Homestead
refuses such a disk and says it cannot be identified safely. Give the drive a
serial number (for a virtual disk, in the virtual machine's disk settings), or
set it up on the host by hand. Keeping a disk's Longhorn data writes nothing to
it, so that still works without one: its filesystem UUID tells it apart.
A V2 disk added by hand (**Add a disk**) is taken only by its `/dev/disk/by-id`
name, or a partition by its `/dev/disk/by-partuuid` name. A kernel name such as
`/dev/sdb` is refused.

A disk something else holds open is found first, rather than failing in
`wipefs` as "Device or resource busy". `multipathd`, which Ubuntu Server runs,
claims plain SATA and SAS disks as maps of its own: setting such a disk up
releases the map and adds that disk's WWID to the blacklist in
`/etc/multipath.conf` (a copy is kept), so `multipathd` leaves that one disk
alone. A disk in a RAID array or an encrypted volume is refused, naming what
holds it.

A disk from an earlier install, such as an old Ubuntu drive with its
`ubuntu-vg`, which the host may have switched on at boot, offers **Wipe and
prepare it**. You confirm by typing the device path. Homestead switches the
old volume groups off and removes them, wipes the LVM labels, filesystem
signatures and partition table, has the host re-read the disk, and looks at it
again. It formats the disk only once it's blank. The wipe is refused, with
each reason listed, when:

- anything on the disk is mounted or used as swap
- one of its volumes is open
- its volume group is the one the running system's root is on, matched by
  UUID because the old drive and the system can both call theirs `ubuntu-vg`
- the volume group also spans another disk, which wiping this one would break

The system disk, and a disk that is mounted, are refused. A V1 disk is mounted
at `/mnt/<device>`: the folder is locked while empty, fstab names the
filesystem by UUID with `nofail` (a copy of fstab is kept first as
`/etc/fstab.homestead-backup`), and the mount is checked to be that disk before
Longhorn is told. A failed, empty Longhorn entry for the same folder - left by
adding the folder before the disk was mounted - is cleared first. The work is
done by a short-lived privileged helper on that host, admins only.

**Use free space** on the system disk gives Longhorn space nothing else
uses, from one of two places:

- **The system's LVM volume group**, when it has room (Ubuntu Server gives its
  root volume 100 GB and leaves the rest free). For V1, a logical volume
  `<group>/longhorn`, formatted ext4 and mounted at `/mnt/longhorn-os` the same
  safe way; for V2, `<group>/longhorn-v2`, given to the V2 engine raw. A tenth
  of the group (at least 10 GB) stays unallocated for the system to grow into.
- **Unallocated space on a GPT disk** - past its last partition, where an
  installer was told to leave some. A new partition is made there while the
  system runs: the partition table is saved to `/var/lib/homestead` first, the
  space is checked free again right before the write, the table gets one more
  entry without the disk being re-read, and only the new partition is shown to
  the kernel - nothing mounted is touched. For V1 it is formatted ext4 and
  mounted at `/mnt/<disk>-longhorn`; for V2 it is given raw by its PARTUUID.
  Typing the disk's name confirms it.

What Homestead never does is shrink or move a partition or filesystem of a
running system: ext4 cannot shrink while mounted and XFS cannot shrink at all.
Making room that way needs a rescue boot. MBR disks are not partitioned either
(four entries, often one of them extended).

On the system's drive a copy there shares the drive with the system's own
Longhorn folder, so pair it with another drive or host for redundancy.

One disk change runs on a host at a time. While a disk is set up, erased or
given free space there, another disk change on that host, or starting a V2
preparation, storage allocation or runtime maintenance there, is refused at
once and names what is running. So is restarting, updating, promoting or
removing that host, shutting down the cluster, upgrading Longhorn,
Kubernetes or Harvester, and turning V2 off. A combination move waits for it
instead. An OS rollout waits for it up to 15 minutes before it restarts that
host, then leaves the restart to you. While a host restarts, is promoted or
updates on its own, no disk is set up there, and none on any host while the
cluster shuts down, Longhorn, Kubernetes or Harvester is upgraded or a V2
clean-up runs. An OS rollout installing updates on a host does not stop a disk
from being set up there. In a power cut, the
[UPS rule's shutdown](Cluster-shutdown#in-a-power-cut) waits for a disk change
at most 2 minutes. Other jobs start and stop as
usual. V2 disks added by their stable name show on the drive
they are on once the host's node probe has been updated with Homestead.

### Room for the system

New installations use `/mnt/longhorn-os` for replica data and keep runtime
files at `/var/lib/longhorn` on the OS. Older installations often share
`/var/lib/longhorn` for both. Without a dedicated data volume, the replica
folder shares the system's root filesystem. Longhorn keeps 30% of that
filesystem out of its sums, but that only decides where *new* copies go:
copies already there, and their snapshots, keep growing. Three things keep the
system's space the system's:

- **A volume of its own.** Where the system is on LVM with room, the installer
  mounts a logical volume at `/mnt/longhorn-os` for new clusters. Replicas
  cannot fill the OS filesystem; runtime files remain on the OS. Joining
  hosts match the existing cluster's storage path. Existing layouts are
  preserved. Space left out stays free for the system or V2. If allocation
  starts but formatting or mounting fails, installation stops for inspection.
- **A capped journal.** The systemd journal is capped at 1 GB on every host
  (journald's own default is up to 4 GB), unless a cap is set already.
- **A floor.** When a root filesystem holding a Longhorn disk falls under 15%
  free (never under 10 GB), Homestead stops Longhorn placing new copies there,
  and says so as an alert; above 20% (15 GB) it may again. Copies already there
  stay: **Move copies off** moves them, or give Longhorn a volume of its own.

### Disk tags

New disks are tagged by what they are: **ssd** (SSD or NVMe) or **hdd**. The
disk the system runs from is tagged **os** only - so a class choosing `ssd`
does not place replicas on the system disk. Disks already in Longhorn with no
tags get the same once; a tag you change or remove afterwards is yours and is
not put back.

## Longhorn allocation

Longhorn books a copy's full size on a disk when it places it, however little
the volume holds. A disk takes no new copy once those bookings reach its size ×
the **over-provisioning** percentage, or once too little of it is actually
free. After that, new volumes come up a copy short, rebuilds wait and growing a
volume is refused - nothing already placed moves.

**Volumes** shows each node's allocation against that limit, and an
**empty-volume allocation limit** for one, two or three copies. This is a logical
upper bound, not a guarantee that an existing volume's replica can rebuild there.
The separate **physical rebuild budget** is free space above Longhorn's
minimum-free-space reserve on the best eligible disk, not the sum of spare space
across disks. A rebuild's existing block/snapshot footprint must fit below that
budget as well as meeting the logical allocation, tags and placement rules.
Over-provisioning increases allocation headroom, not physical free space.
The dashboard names a node past 80%, and a notification goes out.

**Settings → Hardware and storage** sets over-provisioning and the minimum free space, with a
preview of each node's new limit, and turns the V2 engine on or off.

## Longhorn V2 support and considerations

Homestead supports Longhorn's **V2 data engine (SPDK)** alongside V1, including
host preparation, V2 storage classes, block-disk setup and upgrade status.
**V1 is the simpler starting point for a small home lab.** Consider V2 when your
storage hosts have dedicated disks and CPU/memory headroom, and the workload
benefits from it. V2 targets lower latency and higher throughput; it is not a
promise of lower CPU use or better performance on every machine.

### Version and hardware support

Homestead's setup accepts Longhorn 1.8 or newer, but that is an integration
minimum, not a statement that every release has the same V2 maturity. Upstream
marks V2 generally available from **Longhorn 1.12.0**. Use the requirements and
release notes for the version actually installed, including Harvester's bundled
version when applicable.

For **Longhorn 1.13.0**, the upstream installation guide specifies:

| Item | Plan for |
|---|---|
| Kubernetes / kernel | Kubernetes 1.34+; Linux kernel 6.7+ for the documented NVMe/TCP path |
| CPU architecture | AMD64 with SSE4.2, or ARM64; compatible device drivers are also required |
| Memory | Normally 2 GiB of 2 MiB hugepages per V2 node, in addition to OS and workload memory |
| CPU budget | Dedicated capacity for each V2 instance manager; polling mode can keep a core busy even at low application load |
| Kernel modules | `vfio_pci`, `uio_pci_generic`, `nvme_tcp` |
| Storage | Dedicated raw block devices; local NVMe is recommended for performance |

See [installation requirements](https://longhorn.io/docs/1.13.0/deploy/install/)
and [resource planning](https://longhorn.io/docs/1.13.0/best-practices/).
These are version-specific requirements, not an instruction to upgrade every
cluster to 1.13.0. Homestead reads the installed memory settings, including
supported alternatives to hugepages; changing that setting does not remove
the engine's actual memory needs.

### Power use, ARM and small quorum nodes

Polling is the default. Longhorn 1.13's full interrupt mode can reduce idle CPU
use, with a latency trade-off under load; changing it requires V2 volumes to be
detached. Check measured power draw and application latency before choosing it
for an always-on home server.

ARM64 support has a specific 1.13 caveat: upstream reports possible stuck I/O
with NVMe-driver node disks and two or more SPDK CPU cores, and recommends
AIO-backed disks as a workaround. UBLK remains experimental, with a kernel 6.17
panic warning. See the [version's important notes](https://longhorn.io/docs/1.13.0/important-notes/)
before choosing a driver or frontend. A Pi suitable for etcd is not automatically
a suitable V2 storage host.

Longhorn supports [selective V2 activation](https://longhorn.io/docs/1.13.0/advanced-resources/v2-data-engine/selective-v2-data-engine-activation/):
the Kubernetes node label `node.longhorn.io/disable-v2-data-engine: "true"`
excludes that node from V2. Workloads using V2 volumes must also stay on
V2-enabled nodes. This does not by itself exclude ordinary apps or V1 replicas.

**Current Homestead limitation:** the guided V2 setup checks every registered
Longhorn node and does not exempt nodes with that exclusion label. A small
quorum-only node can therefore block guided enablement. Selective activation
needs upstream Longhorn configuration and verification; do not reserve large
amounts of memory on a small node just to clear the wizard. Keep V1 if you need
the simpler guided route. See [the small third-server design](Installing-on-k3s#using-a-small-third-server).

### Disks, migration and recovery

V1 and V2 can coexist, but enabling V2 does not convert existing volumes or
filesystem disks. Homestead's guided V2 disk preparation also supports dedicated partitions
and linear LVM volumes with AIO. Check IOMMU grouping for the SPDK NVMe driver; a device that cannot be
isolated may need the upstream AIO path instead. Never hand over an OS disk or
a device still carrying wanted data.

Back up first, create a V2 class, and try a disposable workload. Check attachment,
snapshots, backup/restore, expansion and any VM migration you need against the
installed release. Then use [Change storage class](#changing-a-volumes-storage-class)
for the reviewed copy-and-swap workflow, with downtime and room for both copies.
[Prepare an existing V1 disk for V2](#prepare-an-existing-v1-disk-for-v2) first
evacuates its replicas, then separately reviews erasing it; it is not an in-place
volume conversion.

Control-plane quorum, storage replica count and V2 upgrade eligibility are
separate. A third server with no storage does not add a third data copy or make
a single storage host eligible for live V2 upgrades. Keep independent backups
and follow [the live/offline upgrade rules](#upgrading-longhorn-v2).

### What the V2 engine needs

Open **Settings > Hardware and storage > Longhorn > Set up Longhorn V2**.
The dialog checks the installed Longhorn requirement and each host before
allowing enablement. Administrators can also open it from **What each host needs**.

1. **Prepare hosts.** Review and confirm one host at a time. On Linux k3s/rke2,
   a saved Kubernetes Job installs `nvme-cli` if needed, loads and persists
   `vfio_pci`, `uio_pci_generic` and `nvme_tcp`, and reserves 2 MiB hugepages.
   The usual requirement is 2048 MiB per host; newer Longhorn memory settings
   and the ordinary-memory option are respected. Existing larger reservations
   and other pods' hugepage requests are preserved. Package repositories must
   be reachable; unsupported operating systems require manual preparation.
2. **Verify capacity.** Live status and **Task log** show progress. Configuration
   saved is not the same as Kubernetes seeing the new capacity. If it remains
   zero, **Review reboot** opens the existing drain, quorum and storage review.
   Reboot one host at a time. A single-node reboot interrupts Homestead and
   its workloads; reopen setup when it returns. After reboot, verify the host
   and allow scheduling from its node page when appropriate.
3. **Enable V2.** Confirm its ongoing CPU and memory costs after all host checks
   pass. The dialog follows observed V2 instance-manager readiness. Longhorn's
   admission checks still apply if the cluster changes during the request.
4. **Choose disks and a storage class.** Add suitable block disks through the
   existing disk review, then create a V2 storage class. Preparing hosts does
   not format disks or change existing volumes' data engines.

Host tasks continue when the dialog closes or Homestead restarts. Failed tasks
retain their logs and partial configuration; review before retrying. Cancelling
tracking cannot undo installed packages or reserved memory, so these tasks have
no cancel action. Preparation jobs and their logs expire after seven days;
recheck setup if preparation is older than this.

On Harvester, the enable review uses Harvester's own setting. Harvester owns
host preparation and required restarts; Homestead observes its progress rather
than running generic host jobs. V2 needs Longhorn 1.8 or newer. It cannot be
disabled while V2 volumes or block disks remain.

### Disable V2 and recover its resources

Open **Settings > Hardware and storage > Longhorn > Disable V2**. First move
V2 volumes to V1 and remove the empty V2 disk registrations. The review lists
each host's recoverable memory and explains reservations that must stay.
Confirming it reads every host once more, which can take a minute or two on
slow hosts. Other jobs go on meanwhile. If a host, a V2 volume, the V2 setting
or another job changed since the review, nothing starts, and the message says
what to look at before you review it again.

Homestead disables the engine and waits for its instance managers to stop,
releasing their polling CPU and process memory. For hugepages, new host
preparations record the original pool and the additional reservation. Cleanup
preserves that original pool and refuses changes if another workload needs the
extra pages, host identity or configuration changed, or ownership is uncertain.
Older preparations have no ownership record: their hugepages remain reserved.
Shared hugepage policies and multiple NUMA nodes require manual review.

Eligible hosts are cordoned, and only Homestead's hugepage boot setting is
restored. **Review restart** opens the normal workload, quorum and storage
checks; cleanup never restarts hosts automatically or shrinks the live pool.
Restart one host at a time. The saved job verifies both host memory and
Kubernetes capacity after restart. Then allow scheduling from the host page.
On a single-host cluster, the restart interrupts Homestead and its workloads.

Disks, packages, drivers and CPU isolation settings are left in place. Return
through **Jobs** or **Review V2 resource cleanup** while V2 is off. Harvester
continues to manage its own host resources through its existing V2 setting.

## Changing a volume's storage class

Kubernetes cannot change a volume's class, so **Change storage class** makes a
copy on the new class and swaps it in under the original's name - every
container, VM, share and backup job that uses it by name carries on unchanged.

![Change storage class](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-storage-class-change.jpg)

The review lists affected workloads, the new volume's size, replica allocation
and estimated destination room. The room counts only the disks and hosts the
new class's tags allow, of its data engine, with one host for each copy (copies
may share a host when Longhorn's replica soft anti-affinity is on). A move that
does not fit there is refused before anything stops. Both copies use space
until you remove the old one. Unknown capacity is labelled unknown, not free
space. Approve the downtime and warnings once, then choose **Move volume**.

The initial confirmation expires after ten minutes and is bound to your account,
the PVC/PV identities, destination class and affected workload versions. A changed
selection or resource needs a new review. Incomplete/paginated inventory and API
errors block the review; absent optional VM/Longhorn APIs are accepted only when
API discovery confirms they are not installed. Opening this review reads job
history without advancing jobs. A queued move rechecks its initial inventory
before stopping workloads, and duplicate queued moves of the same volume are blocked.

Keep backups: preflight is not an atomic storage/scheduler reservation. After a
lost Start response, check **Recent jobs**; the dialog does not repeat the request,
and its approval cannot be consumed twice. The durable workflow for new moves:

1. everything using the volume stops, and how each was running is noted;
2. a volume the same size is made on the new class;
3. the data is copied and checked - files with rsync (owners, permissions,
   ACLs, links kept) then compared by checksum; a VM disk block by block, then
   compared byte for byte;
4. the original is released and the copy takes its name, and joins the
   original's backup schedules (its groups and its own jobs);
5. everything starts again as it was.

![Storage class change in progress](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-storage-class-progress.jpg)

New moves record each request's intent before sending it and verify its resource
identity afterwards. A lost or unverified reply is not retried or adopted by name.
Copy completion requires the completed copy Job and checksum evidence from its
own pod; unavailable log progress is shown as unavailable, not zero percent.
Cutover reserves the new PV for the original claim name, preserves the original
PV with Retain, and waits for the replacement claim's exact binding. Fresh joint
placement checks run before cutover and restart. Warning-free checks continue;
capacity warnings require review, and hard blockers cannot be overridden.

After success, the original remains an **old copy** until explicitly removed.
During a move or recovery hold, Homestead protects the claims, backing volumes,
copy-verification Job and snapshot operations against conflicting changes.
Unresolved storage jobs survive history cleanup. Live host-loss, CSI-controller
and shared-filesystem failure rehearsals remain necessary before claiming HA.

### When a storage move needs review

Use **Recent jobs → Review storage move**. Pause stops further Homestead steps,
but an already accepted copy Job can keep running. Continue rechecks identities,
capacity and current placement; it does not undo data or replay an uncertain write.
If the outcome is unknown, the screen remains inspection-only:

1. Keep both copies, the copy Job, and Homestead's persistent job history. Do not
   clear finalizers, force-detach storage, edit the journal, or delete resources
   merely to make a request retry.
2. Inspect the retained-resource details, exact UIDs, Kubernetes events and API
   audit records. Check the actual PVC/PV binding and which copy workloads use;
   names, Running status, and a disconnected node alone are not sufficient proof.
3. Before manual recovery, establish that no old workload, copy helper or pending
   API request can still write. An unreachable writer requires actual fencing by
   the cluster/storage operator. If that cannot be established, leave the hold in
   place and seek storage-administrator help rather than guessing which copy wins.
4. Recover or restore verified data under a separately reviewed procedure. There
   is currently no automatic acknowledgement or adoption of unknown API outcomes;
   the retained job cannot safely be dismissed just because resources look correct.

Homestead must have its data PVC mounted at its configured data directory. Every
running process with writable access to that claim must report the supported
storage protocol from the same Homestead version. Registration happens on each
replica, normally within 20 seconds of startup; old-container records cannot
authorize replacements. Finish the rollout before starting a move. Homestead's
own update, restart and replica changes are interlocked while a move is unfinished
or needs recovery. Jobs from older releases keep their original engine and recovery
behavior. Externally forced downgrades, manual cluster changes, and external
controllers are outside these internal guards; do not force an upgrade to bypass
a recovery hold without an administrator-approved recovery plan.

## Adjust the installer OS and Longhorn allocation

On a host's system disk, choose **Adjust allocation**. Homestead can grow the
existing OS or installer-created `longhorn` logical volume using unallocated
space in its LVM volume group. The filesystem stays mounted and files remain
in place. Normal ext4 and XFS filesystems are supported on ordinary linear LVs
in a single local physical volume; thin pools, snapshots, RAID, network devices,
external XFS log/realtime devices and ambiguous layouts are refused.

The current/proposed bars show **logical allocation**, not physical partition
positions. Review the mount folder, filesystem UUID, stable logical-volume
identity, live used space, filesystem reserve and remaining unallocated space.
The minimum offered online size is the existing LV size: the control cannot
reduce either filesystem. Unused space *inside* the OS or Longhorn filesystem
cannot be used to expand the other LV until it is safely reclaimed separately.

Growth first extends the selected LV to an absolute number of extents, then
grows its filesystem and verifies both sizes. The other LVs and partition table
are retained. A short-lived review binds host boot, LV/VG/PV identities,
filesystem identity and allocation geometry. The one-shot helper repeats the
inspection under a Homestead operation lock for the volume group immediately
before changing it. Growth runs in a private mount namespace and uses pinned
device/filesystem references so later host mount changes cannot redirect it.
Concurrent Homestead disk preparation and host maintenance are blocked while
the saved allocation job remains unresolved. **Do not run external LVM changes
during adjustment**, including renaming logical volumes or volume groups.
Homestead's operation lock does not fence external administration; LVM still
selects the logical volume by its verified name when extending it.

If a helper fails, use **Jobs → Storage allocation → Recheck outcome**. Recheck
reads the original helper and current allocation. If the LV already reached its
approved size but the filesystem did not, it offers a separate **Finish
filesystem growth** review. That operation allocates no more extents. A missing
or altered helper, changed identity or unexpected allocation needs administrator
inspection; Homestead does not replay an uncertain change. Keep its saved job
and host receipts under `/var/lib/homestead/allocation` until resolved.

### Reclaiming space and changing physical partitions

This online feature does not shrink, erase, move or recreate an existing LV or
partition. Shrinking a mounted ext4 root filesystem is not supported: it needs
an offline rescue environment, verified backups and a filesystem-specific
maintenance procedure. Homestead does not support shrinking XFS.

Reducing an existing Longhorn allocation needs a separate evacuation/recreate
workflow. Every V1 store on that filesystem (including aliases and nested
paths), replicas, backing images, orphaned data and temporary/import files must
be accounted for and moved to verified healthy copies or deliberately deleted
through their normal approved workflows. The filesystem must then be proven
unused and empty before an erase can be reviewed. Disabling scheduling or an
empty Kubernetes list is insufficient. That destructive reclaim workflow is
**not implemented by Adjust allocation**; it never erases data to make room.

The underlying tools support the selected growth operations:
[LVM lvextend](https://man7.org/linux/man-pages/man8/lvextend.8.html),
[ext4 resize2fs](https://man7.org/linux/man-pages/man8/resize2fs.8.html) and
[XFS online growth](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/7/html/storage_administration_guide/xfsgrow).

## Without Longhorn

On a cluster whose storage is k3s's local-path or another provisioner, volumes
still work - create, grow, browse, delete - but copies, snapshots, backups,
allocation and moves need Longhorn. **Helm** can install Longhorn.
