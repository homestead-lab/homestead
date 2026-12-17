# Data protection

When setting up backup storage or changing its address, Homestead saves the
requested Longhorn target switch and retries while the store starts. Progress
and the last error appear on Data protection and in the linked cluster's
migration controls. The request survives a Homestead restart. After ten minutes
it stops retrying and offers **Retry backup target change**; **Storage settings** lets
you correct the address and port. Retrying the target switch does not redeploy
the store. Homestead verifies the actual S3 endpoint, as well as the bucket URL,
before showing that Longhorn is pointed at the store.

## Snapshot timeline and cleanup

The snapshot dialog shows local creation times, relative ages, and separate
**User**, **Scheduled** (identified by recurring-job labels), and **System**
checkpoints. Unknown sources stay unknown. The timeline is chronological, not
a claim that snapshots form a single dependency chain after rollback.
**Volume Head** is live data and has no snapshot-delete action.

Deleting a recovery point or cleaning up a system checkpoint requires an impact
review and exact-name confirmation. A persistent job follows the request,
Longhorn merge/purge progress and verified disappearance from the snapshot and
engine inventories. It survives refresh/restart, reports errors and offers
**Resume job** after a timeout; removal cannot be cancelled or undone. Reported
purge percentages are Longhorn's, not estimates of bytes reclaimed.

**Volumes** shows the percentage for the current merge. Select it to see which
snapshots have removal requests. For a serial cleanup, its runner can publish
the ordered plan in the Longhorn volume annotation
`homestead.io/snapshot-cleanup-queue`. Its JSON value looks like
`{"remove":["first","second"],"keep":"latest","paused":false}`.
Use existing snapshot names, in the order the runner will process them. The
runner sets `paused` when it stops and removes the annotation after the run.
This annotation is read-only to Homestead. The runner owns the deletions.
Homestead counts a snapshot as complete once it has disappeared from both the
snapshot inventory and the volume's engines. Without a published plan, future
requests held by external scripts become visible as each request reaches Longhorn.

Longhorn can retain a removed snapshot while it is the direct parent of Volume
Head. The job explains this wait: taking a fresh snapshot creates a boundary
that can allow merging to finish. Homestead never creates one automatically,
force-detaches the volume, or strips finalizers. Purge may clean other already
removed/eligible system checkpoints on the same volume. Shared blocks can remain,
so snapshot size is not a guarantee of space freed. See the
[Longhorn snapshot controller](https://github.com/longhorn/longhorn-manager/blob/v1.12.1/controller/snapshot_controller.go).

**Data protection** runs Longhorn's own recurring jobs - snapshots, backups,
trims and cleanups - so they keep running whether or not Homestead is.

![Data protection](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-data-protection.jpg)

## Snapshots or backups?

- A **snapshot** is a point in time kept *inside* the volume, on the same disks.
  It is instant and cheap, and undoes a bad update or a deleted file - but it
  dies with the volume.
- A **backup** is a copy *outside* the cluster, on backup storage (S3 or NFS).
  It survives losing the volume, the host, or the cluster.

Have both.

## Setting it up

1. **Backup storage.** Point Longhorn at somewhere to keep backups - an S3
   bucket (a NAS running MinIO, RustFS or Garage; Backblaze B2; AWS) or an NFS
   share, with **Backup target** here. For S3, type the access key, secret key
   and - for anything but AWS - the endpoint, and Homestead keeps them in a
   Secret for Longhorn. If that Secret goes missing, the target card says so.
   On Harvester it is saved as Harvester's own **backup-target** setting, the
   same one its dashboard sets. Harvester passes it to Longhorn and uses it
   for VM backups, and would reset one set in Longhorn alone. Harvester takes
   NFS or S3, and writes to the top of an S3 bucket (`s3://bucket@region`).

   **Set up storage** here instead runs an S3 server in the cluster, on a
   Longhorn volume, and points Longhorn at it. That is meant for
   [moving workloads](Moving-between-clusters) - it lives and dies with the
   cluster it protects, so it is not a backup of anything by itself.

   The built-in RustFS store also checks the backup objects it already holds,
   even when no transfer is running. Homestead uses a slow daily object scan and
   hourly capacity accounting to reduce idle HDD reads from retained backups.
   Integrity checks remain enabled; usage figures can take longer to catch up. Existing stores receive missing settings when Longhorn has no
   active backup, restore or transfer artifacts; explicit environment overrides
   are preserved. A first scan of a store with no usage cache can start sooner.
   See [RustFS scanner controls](https://github.com/rustfs/rustfs/blob/1.0.0/docs/operations/scanner-runtime-controls.md).

   Temporary transfer backups are removed after a successful transfer or
   cancellation. Transfers completed before ownership tracking was added can
   leave old artifacts: verify the destination restored every disk before
   removing them through Longhorn. Homestead does not infer ownership from a
   backup's name and delete it automatically.

2. **Pick a plan.** **Plans** set up a policy in one go:
   - *Snapshots*: hourly, kept for a day; daily, kept for a week;
   - *Snapshots and backups*: those, plus daily and weekly backups;
   - *Housekeeping*: a weekly snapshot cleanup. It makes no trim job:
     Homestead trims attached volumes itself (see below), and a Longhorn trim
     job for `default` would switch that off.

   The jobs a plan makes are ordinary jobs afterwards, to change as you like.
   A plan for `default` makes jobs with plain names (`daily-snapshot`); a plan
   for another group names them after it (`media-daily-snapshot`), so it never
   takes over the jobs protecting everything else.
3. **Choose the volumes.** A job covers volume *groups*. Every volume with no
   other group is in `default`; put some in a group of their own to give them
   a different plan.

## Groups

**＋ New group** asks for a name, the volumes in it (filter by name or
namespace), the jobs that protect it, and - if you like - a plan to set up for
it. **Edit** on a group changes any of those, its name included; **Delete**
takes it off its volumes and out of its jobs, and keeps every snapshot and
backup already taken.

Longhorn puts a volume in `default` only while it has no other group or job,
and leaves it there when it joins one - so it would get both groups' jobs.
Joining a group here takes a volume out of `default` unless you untick **Take
volumes out of default**. A volume that leaves its only group goes back to
`default`; one with no other group cannot leave `default`, because Longhorn
would put it straight back.

**Protect** on a volume shows its groups and the jobs set on it directly,
and can put it in a new group. When a claim carries Longhorn's
`recurring-job.longhorn.io/source` label, Longhorn copies the claim's groups
onto the volume, so Homestead changes the claim as well.

**Coverage** counts volumes a snapshot or backup job covers - a trim or a
cleanup keeps no copy - and how many of them are backed up off the cluster.
**Protected by** in the volume list names those jobs, and says *nothing* for a
volume none of them covers.

## Jobs

A job has a task, a schedule, how many to keep, and the groups it covers.
Trims and cleanups keep nothing, so they have no count.
Schedules are picked as shapes - every few hours, daily, weekdays, monthly -
and written to cron for you. Longhorn keeps time in UTC; the editor shows the
next three runs in your own time. **Run now** starts one at once.

Longhorn's snapshots and backups work wherever an app runs, since Longhorn
takes them from the volume, not from the app's host - so they do not hold an
app in place. A CronJob of your own that mounts an app's volume - a nightly
database dump, say - keeps that app where it is when containers move back
after a host returns, in the update window or automatically, if it runs while the rebalance may
still be going ([Settings](Settings#when-a-host-comes-back)).

### Weekly trim, by default

Files deleted inside a volume leave their space allocated in Longhorn until
the filesystem is trimmed. Media, databases and VM disks can hold far more
than their files use. So Homestead trims **every attached volume** itself,
once a week: Saturdays at 04:00 UTC unless you move it, one volume at a time,
as a job in the job tray.

- Longhorn trims a volume only while it's attached. A detached volume (a
  stopped app's) is skipped and named; the first weekly run that finds it
  attached trims it.
- A VM disk has no filesystem Longhorn can trim, so it is skipped and named
  too.
- A volume already short of a copy (degraded, often rebuilding one) or
  faulted is skipped and named, and tried the next week: a trim's I/O on top
  of a rebuild can push over the copy that is still good.
- An admin can leave a volume out: **Leave out of the weekly trim** on its
  snapshot panel. It suits a volume an app keeps rewriting, such as camera
  recordings, where the space is reused anyway and a long trim on a spinning
  disk can make a copy stop answering. Housekeeping lists what is left out,
  each with **Trim weekly again**; **Trim now** still trims it. A failed trim
  of a volume left out since is no longer raised.
- The job ends with what it did: "Trimmed 12 volumes, skipped 4 (3 detached,
  1 VM disk)", then which volume failed and Longhorn's answer, if any.
- If an attached volume fails to trim, the Dashboard says so, naming the
  volume and Longhorn's answer, until the next run trims it. Skipped volumes
  never raise anything.
- **Data protection › Housekeeping** shows the last run, **Run now** (trims
  every attached volume now) and the switch that turns the weekly trim off.
- **Change time** there moves the trim to another weekday and hour (UTC), for
  a cluster whose backups run on Saturday mornings. A time that has already
  passed this week takes effect next week. **This week** lists the trim under
  **System**, and a backup starting with it on a volume is a clash.
- A single volume's snapshot panel has **Trim now**.
- If you have a trim job of your own for the default group, Homestead's
  doesn't run as well. Housekeeping names it; delete it to hand the trim back
  to Homestead. Earlier releases' *Housekeeping* plan made one, `weekly-trim`.

Earlier releases made a Longhorn recurring job, **homestead-weekly-trim**,
for this. Homestead removes it once, if it is as Homestead left it. If you
changed its schedule or groups, it is yours: it stays, and Homestead's own
weekly trim is off; to use Homestead's instead, delete that job and turn the
weekly trim on under Housekeeping. If you had deleted it, Homestead's weekly
trim starts off; turn it on there. After the update, Homestead's first run is
the next one on its slot.

### Clashes, and the week ahead

Longhorn does not stagger its jobs. Two backups of a volume at once, or a
trim while a volume is backed up, slow each other down and can fail. So
Homestead looks at the coming week: a trim or a backup that starts in the
same minute as a backup on a volume they share is a **clash**, and one that
starts within half an hour of it is **close**. A snapshot during a backup is
fine, and is not reported. A host OS update window that may restart hosts, or
an app's scheduled stop, while a backup of its volumes runs is also **close**
("host node-2 may restart during backup nightly", "app db stops during its
backup nightly"): a backup runs as long as its last run took, or half an hour.
Only clashes reach the Dashboard.

A clash shows on the Dashboard's health suggestions ("1 schedule clash this
week"), and its **Review** opens **Containers › Schedules › This week**: every
run in the next seven days, in your own time - Longhorn's jobs, CronJobs, power
schedules, the host OS update window, and the maintenance window when something
uses it - in one table: **When**, **Kind**, **What**, **App or host** and
**Open**. **Today** shows the rest of today, **7 days** the week. The kind
buttons (Backups, Snapshots, Trims, CronJobs, Power, OS updates, App updates,
System) count the runs of each kind; **System** is what Homestead and Longhorn
run for themselves, such as the weekly trim, or the maintenance window when it
only balances hosts. The **App** and **Host** menus show when a run names one:
a run names the app it touches only when it touches one app (a backup of one
app's volumes, a CronJob mounting one app's claim), and a host only when every
copy of its volumes is on that host; otherwise it names none rather than guess.
A CronJob in another namespace shows "—" with a tip that Homestead can't see
which app it touches, and with an app chosen a line counts such runs. When the
apps list or the volumes' copies cannot be read, every run is still listed and
one line per source says what that costs: no run names its app, or its host;
whether an app's power stop falls in its backup was not checked (then the page
says "No clash found", not "No clashes this week"); or, when apps may update in
the maintenance window, that the window may be missing.
The kind and the range are in the page's address, so a link or a reload shows
the same; the App and Host choices last while the browser tab stays open, here
and on Schedules. A job that runs more than six times a day is one "All day"
line. Above the table, one line counts the runs and the clashes, and at most
one callout says what needs you: the clashes, and anything Homestead could not
read, a schedule included, so a quiet week is never one it did not see. When Longhorn's recurring jobs cannot be read,
This week says so instead of "No clashes this week", and Data protection says
so above its coverage, which it leaves unknown. To fix a clash, move one of
the two jobs here.

A snapshot or backup job whose last run failed, or backup jobs with no
backup target (or one that cannot be reached), make the cluster
**degraded** on the Dashboard and raise an alert. Its **Review** button leads
here.

## Consistent snapshots

A snapshot taken while an app writes is **crash-consistent**: it holds the
volume as a sudden power cut would have left it. Longhorn syncs the volume
first, but a write can still land between the sync and the snapshot. Apps
recover from that, as they do from a power cut, but a half-written file can
end up in the copy.

Longhorn 1.7 and later can do better. For the moment of each snapshot it
**freezes the volume's filesystem**, takes the snapshot and thaws it. Writes
wait, usually for under a second, and the snapshot holds the files as they
were at one instant. Every backup is made from a snapshot, so backups are
consistent too. It covers Longhorn's own scheduled jobs as well as
Homestead's snapshots, backups and the snapshots taken before an automatic
update.

**Consistent snapshots** on **Data protection** shows whether it is on, and
what each volume does:

- **Freeze filesystems for snapshots** turns it on or off for the cluster
  (Longhorn's `freeze-filesystem-for-snapshot` setting). An admin reviews the
  change first. It stays off until you turn it on: Homestead doesn't turn it
  on by itself, on new clusters or on existing ones.
- **Per volume**, a volume can follow the cluster, always freeze or never
  freeze (its `freezeFilesystemForSnapshot`).
- Some volumes are never frozen. Block volumes, such as VM disks, and shared
  (RWX) volumes have no filesystem on the host to freeze, so Longhorn syncs
  them instead. V2 volumes are never frozen.
- A volume that isn't attached shows **freezes once attached**: while nothing
  mounts it, Longhorn only syncs it, and it freezes once an app uses it. A
  volume still being created, attaching or detaching counts as not attached.
- An agent can read all of this with `get_filesystem_freeze`. It can ask for
  a change with `set_filesystem_freeze`, but the change waits for an admin to
  approve it in Homestead, and the request names any host on kernel 5.17 or
  older ([AI agents](AI-agents)).

The trade-offs:

- Writes pause while the filesystem is frozen. Under very heavy writing, the
  freeze itself can take longer.
- If a freeze fails, Longhorn fails that snapshot rather than take it
  unfrozen. The job or the snapshot says so.
- Longhorn ships it off because on kernel 5.17 or older, a volume that fails
  in the middle of a freeze can leave its filesystem stuck until the host
  restarts. The section names any Longhorn host on such a kernel, and turning
  it on then needs an extra tick; setting one volume to always freeze asks
  first. Longhorn recommends ext4 or XFS.
- If Longhorn's chart sets the value too, applying the chart again puts the
  chart's value back. The section says so when that's the case.

Each change carries the `homestead.io/changedBy` mark
([What Homestead changes](What-Homestead-changes)), and the section says who
made the setting and each override what it is, or that it was changed
outside Homestead. On Longhorn older than 1.7 the section says the freeze
isn't available.

A database still does best with its own dump or checkpoint. A frozen
filesystem has no half-written files, but a database may still hold work in
memory; it recovers from that as it would from a power cut.

## Restore tests

A backup that has never been restored is a hope. A restore test restores an
app's newest completed backup of each of its Longhorn volumes into new volumes,
starts a copy of the app on them and checks that it becomes ready and answers on
its ports. Then everything it made is removed, whatever happened, and the result
is shown beside the app: when, how long it took, and why it failed if it did. A
failed test raises an alert.

The copy cannot touch anything real. It runs beside the app under labels of its
own, so no Service sends it traffic; a network policy lets in only Homestead's
check and lets out only DNS; it gets no host network, LAN attachment, host ports,
passthrough devices or service-account token; and every volume that is not a
restored one - a share, a host folder, a volume with no backup - is replaced by
an empty one. A copy of an app that runs privileged runs privileged too, and its
result says so.

**Data Protection › Restore tests** lists every app with Longhorn volumes, what a
test would restore and its last result. **Test now** runs one (admin); an AI
agent can ask for one with `run_restore_test`, and an administrator approves it,
or it starts at once for a key an administrator set to act without approval.
**Test each app every 30 days** - off until you turn it on - tests the app longest untested,
one at a time, outside the maintenance window, and only when Longhorn has room
for the restored volumes.

If Kubernetes refuses the copy - an admission policy, a quota, a field it does
not allow - the test fails at once with Kubernetes' reason, removes its restored
volumes, and the next test can run. If the copy can't be made for another
reason (no answer from the cluster), the test keeps trying for 10 minutes, then
fails the same way. A running test can be cancelled from **Jobs** (admin): its
copy, fence and restored volumes are removed, the app is not touched, and no
result is recorded on it. If one of them can't be removed straight away, the
job keeps trying to remove it and the test does not carry on. Kubernetes'
reason is shown with any password in an address masked.

## Restoring

**Backups** lists every volume the backup target holds backups of, including
volumes that have since been deleted - which is when you most need them.
**Backups** on a row lists them, each with **Restore** and **✕** (delete it
from the backup target; it cannot be restored afterwards).

A completed backup has **Restore**. It always restores into a **new** volume -
it never overwrites one - using the configured Longhorn storage class you
choose. Its replica count and other provisioning settings come from that class,
and the PVC keeps the same class after restoring. A class that makes its volume
only once an app mounts it (WaitForFirstConsumer) is not offered, and the review
says so: a restore has to finish before anything mounts its volume. The backup
is imported through a retained CSI snapshot; cleanup removes import metadata,
never the backup.
A larger destination restores at the original size first, then expands after
the data is healthy. Its class must allow expansion. If filesystem resizing
needs a mount, the job says that it will finish when the volume is next used.
Point the app at the restored volume (**Edit** on its container), or
restore under the original name once the old volume is deleted - or let
**Restore into app** do it.

### Restore into app

When the backed-up volume is used by one Deployment, its backups also have
**Restore into app**. The review shows the app, where the volume is mounted,
the steps, and how long the old volume will be kept. If the app mounts other
volumes too, it says so: only the chosen one is restored, so a database and
its files may no longer match. Homestead then:

1. restores the backup into a new volume, while the app keeps running - Block
   or Filesystem as the old one is, at its size if it grew after the backup;
2. stops the app;
3. points only the mount that used the old volume at the new one - and only
   if nothing else changed the app while it was stopped - and puts the new
   volume in the old one's backup schedules (its groups and its own jobs),
   which the old one keeps too. The job's result names them;
4. starts the app;
5. waits until it is ready and answers its uptime check (or stays ready for
   two minutes when it has no check).

**Swapping back on its own.** If the app does not come up on the restored data
- not ready within 10 minutes, or no answer within 5 minutes of being ready -
Homestead **swaps it back** to the volume it ran on, and the job fails saying
why. Once it was ready, a failed check must last **60 seconds** before it
counts: one pod restarting, or a scale by hand, does not move the app's data.
If swapping back itself meets an error, it is tried again for up to 10
minutes; after that the app is started again, and the job says which volume it
points at (or, if even that fails, that it is stopped and how to start it).
The restored volume is then kept for you to look at. A failure before the swap
starts the app again unchanged, and cancelling after the swap is a swap back.

A StatefulSet, a DaemonSet, a volume more than one app uses, a pod that
belongs to nothing Homestead can stop, and Homestead's own data cannot be
restored this way yet: restore into a new volume instead. An app Flux or
Argo CD applies needs the notice accepted, because its next sync puts the old
volume back. A volume on a class that makes its volume only once an app mounts
it cannot start until you choose another class in the review.

While a restore into an app runs, the volumes it uses are held: changing the
storage class of either, rolling either back to a snapshot, restoring another
backup under either name, and deleting either are refused until it finishes.

### Previous volumes

The volume an app was moved off is its **previous volume**, listed under
**Previous volumes** on this page with **Swap back**, **Keep** and **Delete**.
**Swap back** is the same job the other way round, with its own review.

**Keep for**, beside the list (admin), sets how long they are kept: **7 days**
by default, 1 to 90 days, or **until deleted** (0). Choosing a shorter time
asks first and says how many become due. Then:

- a day before a previous volume goes, an alert (Warnings) says it will be
  deleted tomorrow;
- nothing is deleted less than **24 hours** after that alert - even after
  Keep for was shortened, or the cluster was off past the date;
- **Keep** (operator) stops the expiry until someone deletes it; **Let it
  expire** (admin) starts it again, with a new day's notice;
- a previous volume something mounts again is no longer kept for deletion,
  and an alert says so;
- one a job is using, or a Keep or Swap back made a moment before, is never
  deleted. A Keep pressed while the deletion is under way waits for it, then
  says the volume is no longer a previous volume.

If Homestead's settings have **never been saved**, the 7-day default applies.
If they **cannot be read** when the hourly check runs (the cluster does not
answer, or the saved value is not valid), nothing is deleted that hour; it
tries again the next.

Homestead keeps its own record of which volumes these are, by name and uid; a
label on a claim alone never makes one expire, and a claim made again under
the same name is never taken. An expired volume is deleted the way **Delete**
does it, data included - except one whose volume is set to **Retain**, which
Homestead leaves alone; its alert says it could not be deleted, and why (as it
does for one still attached). If Flux or an **Edit** puts the app back on its
previous volume, the volume it left is kept as the previous one instead.
Backups of either volume are never touched.

### Rolling back to a snapshot

The snapshot dialog refreshes the timeline and Longhorn cleanup status every four
seconds while open. During purge it shows the slowest active replica's percentage.
This is volume-wide merge/purge work, not a percentage for an individual snapshot,
and includes cleanup started outside Homestead. Missing status is shown as unknown,
not completed. A snapshot marked for removal may still await a new head boundary.

Deletion started in Homestead also creates a persistent cleanup job in Recent jobs.
An external deletion does not retroactively create a Homestead job; its live Longhorn
progress is still visible in the snapshot dialog.

**Snapshots** on a volume lists them, each with **Roll back**, which puts the
volume back as it was then. Longhorn only reverts a volume nothing is using,
so Homestead:

1. stops what uses it (containers, VMs, scheduled jobs), noting how each ran
   and marking it (`homestead.io/held-for-power`);
2. waits for the volume to detach, then attaches it in maintenance mode;
3. keeps the present state as a snapshot of its own (`before-rollback-…`),
   so rolling forward again is one more **Roll back**;
4. reverts to the snapshot, detaches, and starts everything again as it was.

An app edited, scaled or replaced after you opened **Roll back** is not
stopped. Before the job starts you are told which one and asked to open the
rollback again; once it has started, the rollback does not go ahead, that app
is left as it is, and whatever had stopped starts again. Any write to the app's
settings counts. On a Deployment, and only there, so does a new or changed
annotation, as Kubernetes gives a Deployment a new generation for that: if the
rollback is refused for one, open it again.

The job tray follows each step. If the volume will not let go, nothing is
changed and everything starts again, except an app whose own pod is still
on the volume: that one is left stopped, named in the job. Homestead's own data cannot be rolled
back from Homestead, as that would stop it part-way.

A StatefulSet whose `persistentVolumeClaimRetentionPolicy` has `whenScaled:
Delete` cannot be rolled back until that is `Retain`: stopping it would delete
the claim being rolled back. Every other stop Homestead makes of a StatefulSet
checks the same setting. A storage move refuses such an app, as a rollback
does. A host restart, shutdown or maintenance never stops it to wait for the
host: it moves to another host, which keeps its volumes. When there is no other
host, the restart or shutdown is refused until the setting is `Retain`. Force
still sends it: a forced restart stops nothing first, so the app goes down with
the host and keeps its volumes.

Something that uses the volume and is already gone when the rollback stops
it (Flux or Helm removed it) is left gone, and the rollback carries on with
the rest. Before Homestead starts an app again it checks that the app is the
same one it stopped, still uses the same claim on the same volume, is not
held by a copy or an import, still fits on the hosts, and that no pod (a
terminating one included) is still on the claim. If any of that is in doubt,
or the start keeps failing, the app stays stopped: after five minutes the job
ends and names each app left stopped, why, and how to start it from
Homestead, for example **Containers → app → Start with 2 replicas**.

Rolling back and **Trim now** go through Longhorn's own API
(`longhorn-backend`, port 9500). Homestead checks that it answers before it
stops anything, and refuses with the reason if it does not. If Longhorn's API
fails part-way, before the revert, the job ends there: the volume is let go
and everything starts again; the message says whether the revert may have
happened and names the `before-rollback-…` snapshot. A brief connection failure
is tried again, up to three times, a few seconds apart. If the revert itself
gets no answer, Homestead waits until Longhorn's engine shows whether it
happened. If that cannot be told, the volume stays in maintenance mode and the
app stays stopped, so it never starts on a half-reverted volume; the job says
what to check and how to let go of the volume. Once the revert has been sent, **Cancel** is refused until it is confirmed. Longhorn 1.13's chart fences
its manager in with network policies; where any policy does, Homestead keeps a
narrow policy of its own beside them ([What Homestead changes](What-Homestead-changes)).
