# Dashboard and nodes

## Dashboard

The Dashboard is the cluster at a glance: CPU, memory, network and disk for the
whole cluster, what is unhealthy right now, and the containers and VMs using the
most.

![Dashboard](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-dashboard.jpg)

- **Health** changes only on a real change - a node going not-Ready, a volume
  degrading, a workload failing to start - and a problem shows once it has
  lasted a minute, so a rollout or restart does not flash red.
- **Over time** covers ninety days: cluster CPU and memory (average and peak),
  network, pods, and how much of the time each node was Ready. Homestead
  records it every five minutes whether or not a browser is open.
- A node whose Longhorn disks are nearly fully allocated is named here - see
  [Storage](Storage#longhorn-allocation).

Warning levels (temperatures, disk errors, CPU and memory) are set in
**Settings → Monitoring**.

### Since you were last here

**Dashboard → Timeline** answers "what happened while I was away?" in one list:
apps changed (and by whom, or outside Homestead), apps that restarted and why,
scheduled jobs that ran, failed or did not run, alerts raised and cleared, and
hosts that went into maintenance. Admins also see who did what, from the audit
log. Each line links to where the detail lives; filter by kind, app or host, or
pick 24 hours, 7 days or 30 days instead of your last visit.

Add the **Since you were last here** card to the Dashboard (**Edit**) for the
counts and the five lines that matter most.

- "Last here" is when you last had Homestead open, kept on the server for your
  account, so it is the same on your phone and laptop. Thirty minutes without
  Homestead open ends a visit; a refresh keeps the same list.
- The timeline reads what Homestead already records and adds nothing new. A
  record it could not read is named ("Could not read App restarts"), never left
  out as if nothing had happened.
- It shows names, times and Homestead's own words: never a setting's value, a
  job's output, a log line, an address or a key.

## Nodes

**Nodes** has a card per host: its role, CPU, memory, pods, temperature and
every disk on it - the system disk, the disks Longhorn stores data on (with
how full each is), and any disk nothing uses yet. **Addresses** lists the
node's own IP and each VIP it currently answers for; those VIPs move to
another node if it goes down. [Networking](Networking#address-map) shows
the same addresses with the ports and apps on each.

![Nodes](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-nodes.jpg)

Clicking a node opens it: its hardware, the pods and VMs on it, per-disk read
and write speed, and each drive's health.

Each disk on the card goes by its name, or by its device name if it has none.
Its tags say what it is: **system**, **Longhorn**, both, or what else uses it.

- A Longhorn folder on the system drive, such as Longhorn's default
  `/var/lib/longhorn`, is counted on that drive's line. That includes a system
  installed on LVM, as Ubuntu Server does, where it used to show as a separate
  "Longhorn" disk.
- Hovering the name shows the device, the model and the Longhorn folders on it.
- To name a drive, open the node and choose **Name** (or **Rename**) beside it
  in the drive list. The name is kept by the drive's serial number, so it
  follows the drive to another port. Clearing it goes back to the device name.

### Host OS

On k3s and RKE2 the hosts are ordinary Linux machines, so Homestead looks after
their OS as Harvester does its own. The leader reads each host every six
hours, through the same short-lived helper disk set-up uses, and the node's
**Host OS** card shows:

- the distribution, kernel, and how full the root filesystem is;
- updates waiting, and which are security fixes, from the package lists the
  host keeps (Ubuntu refreshes them daily; **Check now** refreshes them first);
- whether it needs a restart to finish an update, and any failed services;
- whether its clock is synchronised.

**Install N updates…** opens the OS updates review for this host, the same one
as a row's **Update…** in **Nodes → OS updates** (below): it holds automatic
updates while the run goes, waits while another run is on, and says what the
restart checks would say. The host's own package manager (apt, dnf or zypper)
installs the updates, followed in the job tray; workloads keep running. Security updates, a restart needed, failed services and a root
filesystem over 90% are also [notifications](Settings#notifications), and the node's card shows a
**host OS** chip.

#### Several hosts, or all of them

**Nodes → OS updates**, also available through **Settings → Updates → Host updates → All updates & settings**, updates every host, one at a time - now, or in a weekly
window (days and an hour, in your browser's time zone). Each Ready host in
turn, the one Homestead's leader runs on last, refreshes its package lists and
installs what is waiting. When an update needs a restart, the host gets the
same review as **Host actions**; if nothing stops it, it is cordoned, drained
through disruption budgets, restarted, and uncordoned once it is Ready and its
Longhorn volumes are healthy. Only then is the next host touched.

- A restart the review refuses - running VMs, the cluster's only etcd member,
  a volume whose only healthy copy is on that host, a volume that keeps one
  copy, apps that keep data on the host, or anything that would keep the host from
  draining - is skipped: the
  host keeps its updates and is listed as needing a restart, with the reason,
  and the run goes on. An update never restarts a host that holds a volume's
  only healthy copy, as that volume would be offline until the host is back.
  The review's **Before draining** ticks are a person's
  to make, so a host with one waits, in **Update every host** and the weekly
  window too. Its row then offers **Restart…**, which opens the Host actions
  review.
- **One-copy restarts.** On a cluster whose volumes keep two copies, restarting
  a host leaves each of its volumes on one healthy copy, on another host, until
  the host is back and Longhorn rebuilds the other. The volumes stay available.
  With the setting **Restart a host when every volume keeps a healthy copy on
  another host** off, the review of an update asks first: **Allow this time**,
  or **Always allow**, which turns the setting on. The setting is under
  **Settings** on the OS updates card. A run with nobody there, such as the
  weekly window, installs that host's updates, skips its restart and goes on to
  the other hosts. The first host of a run is no exception: it counts as done,
  and the other hosts follow without the wait. The run ends with "*host* needs a restart: allow one-copy restarts
  under Settings on the OS updates card, or restart it from Host actions", and
  raises an alert that links to OS updates. There, **Allow this time…** and
  **Always allow…** open the review of those hosts with that answer chosen.
- **Apps that can only run on one host.** An app with no other host it can
  run on, such as one that needs a USB device on that host, has to stop while
  the host restarts. A run with nobody there skips that host's restart, as a
  person has to accept the stop. Mark an app **may stop while its host
  restarts** to accept it ahead of time: the annotation
  `homestead.io/host-restart: stop` on its Deployment, or **Host restarts** on
  the app's page (administrators), which writes the same annotation. Only the
  value `stop` counts. For an app that Flux or Argo CD applies, set the
  annotation in git. A StatefulSet moves while another host is Ready, so the mark
  changes nothing for it. When every app that would have to stop is marked, an
  update stops them, restarts the host and starts them again. The review of the
  update lists them ("These apps stop while the host restarts"), and the job and
  the Timeline name them. The **Restart
  host…** review shows them set to stop and wait. The mark covers nothing else:
  VMs, volume copies, data on the host and drain checks stop a restart as before,
  and an app that can move still moves.
- **Apps that keep data on the host.** Such an app is away while its host
  restarts. The setting **Restart hosts with apps that keep data on the host**,
  under **Settings** on the OS updates card, lets an update restart that host.
  With it off, the run skips the restart and its note names the setting.
- A copy rebuilding is waited for until it has finished, up to 4 hours, and
  the run says which volume and how far it has got. The hosts restarted before
  leave their copies rebuilding, so the next host waits for them. A volume with
  fewer healthy copies than it wants gets up to 15 minutes for Longhorn to start
  rebuilding. A volume that wants more copies than there are hosts to store
  them never gets them, so that is not waited for: it is judged by the healthy
  copies a restart leaves on other hosts, like any other volume. Nothing else
  about copies is waited for: when nothing can change, the run decides at once.
- What may clear by itself gets up to 15 minutes first: a check that could not
  read, engines Longhorn still lists on a host they have left, and orphan
  records being removed.
- A failed install stops the run before the next host.
- **Stop after this host** finishes the host in hand first. A host waiting for its
  restart isn't restarted: the run ends at once, and that host keeps what it
  installed and waits for you.
- The run is kept on disk, so it carries on if Homestead itself is moved off a
  host it drains; a restart cut short that way is tried once more.
- **Restarts: Never** installs updates without restarting anything.
- A run whose job can't be made - another job refuses it, say - does not start.
  A weekly window that is skipped this way raises an alert, says **Window skipped
  because…** beside **Last run**, naming the job, and looks again every 5 minutes
  while its hour lasts.

**One host, or a few.** Each row offers **Update…** when updates wait and
**Restart…** when a restart does, both when both do, and the host's name opens
its page. Tick
several hosts to update them together, with one review; Homestead's own host
still goes last. The review shows what would install, whether a restart is
likely and what the restart checks say today, before anything starts. It starts
from the **Restarts** setting and can change it for this run. A host the checks
would refuse still installs, then waits. On the host Homestead runs on, the page
can stop answering for a few minutes while the update carries on. A host with
another job running, or Balance hosts moving containers, can't start until that
ends. While a run goes, rows offer nothing and say **updating now** or **next**;
there is one run at a time. **Last run** then names the hosts it covered.

**Ubuntu's automatic updates.** Each host's Host OS card says whether
`unattended-upgrades` is on, and whether it restarts the host by itself
(`Automatic-Reboot`) - which it does without a drain, and which is an alert.
Homestead holds it off on every Ready host while any update runs, with
`/etc/apt/apt.conf.d/99-homestead-hold`, and removes that file after. A hold that
keeps failing is shown in the dialog and raises an alert; Homestead keeps trying and
the run goes on. Choose
**Who installs updates: Homestead** to keep it off for good, and let the
weekly window install updates instead.

The node's **Disks** card draws each disk's partition table to scale - each
partition's size, filesystem and mount, what is on it (LVM, RAID) and space
left unallocated.

![Node detail](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-node-detail.jpg)

### Uptime

Each node card says how long the host has been up since it last booted, and
how much of the last 30 days it was Ready. A node's page has more:

- the share of the last **24 hours, 7, 30 and 90 days** it was up;
- a strip of the last 90 days, one bar a day: green is fully up, amber lost
  a little, red lost more than 1%;
- each **outage** (when it went down and for how long) and each **reboot**.

Homestead checks every node every five minutes and keeps those checks for two
days, then keeps hourly summaries for 90 days. So an outage in the last two
days is timed to five minutes; an older one is shown as "about" a length.
Reboots are noticed when a node's boot ID changes, so a quick reboot counts
even if the node was never seen as down. The host's own uptime comes from the
[node probe](#the-node-probe); without the probe, the card shows how long the
node has been Ready.

#### Planned maintenance

Downtime Homestead causes itself is recorded as **maintenance**, apart from
outages:

- a **Restart host** or **Shut down** from Host actions, from the moment power is
  sent (the cordon and drain before it are not counted: the host is still up);
- an **OS update**'s restart, which goes through the same steps;
- a planned **cluster shutdown**, for every host, until the cluster is back;
- time a Harvester host spends in **Harvester's maintenance mode**.

The node card shows the share of the last 30 days outside maintenance and,
when there was some, how much ("100% · 6m maintenance"), so a 100% never
hides it; its tip gives the share the host was Ready. A node's page shows both
shares for each window, paints a day with maintenance striped grey, and its
log says "maintenance: OS update" with how long it took. A reboot inside
maintenance shows as **rebooted (planned)**; one Homestead didn't cause shows
as **unexpected reboot**. While a host is in maintenance, its "not ready"
alert waits.

During a restart, shutdown or OS update Homestead runs, or a cluster shutdown,
the alerts that only follow from the host being away wait too: its Longhorn
disks not ready, Longhorn scheduling blocked on it, a volume short of a copy
that is on that host, and an app that may only run on hosts that include it.
They are not raised or sent. The Alerts list shows them on one line, such as
"Expected while node-a restarts · 9", which opens the list. Once the
maintenance is over, each one has 15 minutes to clear by itself. One that is
still there is then raised as usual, with its full severity and the time it
started. If the maintenance runs out, they are raised at once. An alert with
another cause is raised as before, such as a volume faulted with all its copies
on other hosts. So is one whose cause Homestead cannot show from what it reads.
Maintenance a person declares, and Harvester's maintenance mode, hold none of these
alerts: only the host's own "not ready" alert waits.

#### Declaring maintenance yourself

For a drive swap or an upgrade, **Host actions › Maintenance** puts a host in
maintenance for as long as you say, with a reason. It gets the same review as a
reboot: quorum, VMs, Longhorn copies, disruption budgets. Homestead then cordons
and drains the host, stopping what you chose to have wait, and marks it **in
maintenance**, on its card, its page and the dashboard. The time counts from
when the drain has finished.

- **It sends no power.** Reboot and Shut down stay in Host actions, and the
  host stays cordoned through them.
- **How long:** 1, 2, 4 or 8 hours, or "until I end it", which is at most 24
  hours. **Extend** moves the end later, to at most 24 hours from now.
- **While it's open:** the host's uptime counts it as maintenance, and its "not
  ready" alert stays quiet. An OS update of every host leaves it alone and lists
  it as skipped.
- **Apps it moves:** from the start of the drain until ten minutes after the
  maintenance opens, an app that doesn't answer shows **In maintenance** and
  isn't counted against it. The apps that waited get the same ten minutes after
  End, as that's when they start. An app that was already down stays down, and
  one that breaks after those ten minutes is an outage.
- **When it runs out:** the host stays cordoned, and any downtime from then on
  is an outage. If the host is down, a critical alert says the maintenance ran
  out with the host down. If it's up and apps are still stopped waiting for it,
  a plain alert says so, because a stopped app reads as stopped and nothing else
  would. With nothing stopped, it raises no alert. Extending after that starts a
  new maintenance from now, and the gap stays an outage.
- **End maintenance** allows scheduling again, unless the host was cordoned
  before, and starts what waited. On a host that's down it's allowed, and its
  downtime is an outage from then on. If the host was replaced under the same
  name, its cordon is left alone. If End can't finish, its time still stands and
  the host says **maintenance not finished**: ask End again, which is safe to
  repeat.
- **Cordon, Uncordon, Drain and Move** stay offered during maintenance.
  Uncordoning doesn't end it.
- **On a cluster's only host** there's nowhere to drain to: nothing is cordoned
  or stopped, and it only records the maintenance, once you've acknowledged
  that what you do next takes the whole cluster with it.

A host must be Ready to declare it, and there's no force: fix what stops the
review, or cordon by hand. It isn't a cluster-wide mode, and on Harvester, its
own maintenance mode is still read as it always was.

Maintenance ends when the host is back on a new boot. If it isn't back within
the job's own limit (ten minutes for a reboot), the rest is an outage and the
alert is raised straight away. A host still not back half an hour after
Homestead is running again after a cluster shutdown counts as down from then
on, and an open maintenance whose job is gone (after restoring a backup, say)
ends six hours after it started. Nothing is recorded for downtime before this
was added, and the share the host was Ready is never changed.

From a node you can:

- **Cordon** it (no new pods) and **drain** it (move what runs there elsewhere),
  before maintenance. A host held cordoned by a cluster upgrade, a cluster
  shutdown or a Longhorn V2 clean-up names that job on its page, and says
  whether the job is still running or has ended. When an upgrade or a V2
  clean-up has ended, check the job, then uncordon the host. When a cluster
  shutdown has ended, use **Uncordon hosts** in the job. A restart, shutdown or
  maintenance marks its cordon too, and an OS update holds the host through its
  restart. A restart, shutdown or cluster upgrade that ends asking you to check
  a host leaves it cordoned for you: it stays cordoned even when another job
  that also held it ends, until you press **Uncordon host**. Making a host a
  server, and a V2 clean-up that finished, leave no mark, so the page shows
  plain "cordoned" for them.
  **Cordon host**, **Uncordon host**, **Move apps off**, **Drain host** and the
  host page's **Move everything off** clear the marks of a cluster upgrade, a
  cluster shutdown and a Longhorn V2 clean-up on the host. So when a cluster
  shutdown or a V2 clean-up ends, it leaves the host as the person set it. A
  cluster upgrade that fails, is stopped or runs out of time leaves a host
  cordoned, and names it, once a person has pressed **Cordon host** on it;
  when that host's own upgrade succeeds, the system upgrade controller
  uncordons it, as before. After the other actions, a cluster upgrade that has
  not ended can still take the host back and uncordon it at its end, when the
  cordon was made while its upgrade ran on that host.
- open its **Disks** and give a new disk to Longhorn - see [Storage](Storage#disks);
- run a **SMART self-test** on a drive (short or extended), followed in the job
  tray;
- reboot or shut it down, with an administrator's reviewed confirmation.

### Restarting a host with the only copy of backup storage

**Restart host** can offer to pause Homestead’s backup service for one restart,
even when the service runs on another host. Backups and restores are unavailable
until the host returns. If its disk fails, you could lose the backups on it.
Wait for active transfers and host updates to finish before reviewing the restart.

Confirm the pause separately from the risk to other volumes. Homestead stops
the service and checks that its disk has detached. During the drain, Longhorn
temporarily allows stopped copies across the cluster. Homestead must restore
the original rule before sending the restart. It starts the service again when
the host returns. Follow the restart in **Jobs**.

For an unused disk with just one copy, the restart review can instead offer
to leave that disk offline. Keep its app or VM stopped until the host returns.
Homestead verifies the disk is unused and detached before temporarily allowing
stopped copies during the drain. The original rule must be restored before restart.

### If this host goes down

**If this host goes down** in a host's actions works out, before anything
happens, what an outage of that host would do: which apps and VMs move and to
which hosts, which wait for it (their failover setting), which stop until it is
back (nowhere else can run them - the hardware they use, their placement, or
volumes with no copy elsewhere), which Longhorn volumes would be unavailable or
run with fewer copies, and which addresses move. Each line says why. **Room on
the other hosts** then says whether the hosts left have the memory and CPU for
what moves, by what apps reserve and their [priority tier](Containers#priority-tiers),
and which apps would wait; **Settings → Placement → If a host fails** has the
same for every host at once ([Settings](Settings#if-a-host-fails)). It is a
forecast from what Homestead knows now, not a promise: Kubernetes decides at the
time, with what is free then.

A **StatefulSet** - how most databases run - has a line of its own, saying how
many of its copies are on the host. Kubernetes never starts a StatefulSet's
pod on another host while the old one might still run, so it:

- **stops** when it may only run on that host, its volume is stored there
  (`local-path`), its only healthy Longhorn copy is there, or no other host
  can run it;
- **waits** for the host to come back when its failover setting is to wait,
  as an app's does: its pod never leaves the host, so nothing deletes it;
- **waits until its pod is deleted** - by hand - when Longhorn's **Pods on a
  failed node** setting does not cover StatefulSets, or a volume it uses is
  not on Longhorn. When Longhorn is installed and every volume is on
  Longhorn, the line links to the setting (**Settings → Hardware and
  storage → Longhorn storage**);
- **moves** after its failover setting's delay - 15 or 90 seconds, or
  Kubernetes' default of 5 minutes, counted from when Kubernetes marks the host
  as not ready, about a minute after it stops answering - when that setting does delete them and every volume it uses is on Longhorn, with a
  healthy copy elsewhere.

A line that **couldn't be checked** means Homestead couldn't read where its
volumes are stored, or Longhorn's setting; it is not counted as moving.

An app or a VM whose volume is stored on the host (`local-path`) stops with it
too.

### Terminal

**Terminal** on a node's page opens a root shell on that host, as SSH would
give it: its own files, tools and login shell. It needs the **admin** role.
Full-screen tools work (`top`, `vi`, `less`), and copy and paste work as in any
terminal. Homestead starts a small helper pod on the node (busybox, with the
host's process and network namespaces) and enters the host from it; it
serves every open session on that node and is deleted when the last one
closes, or after eight hours at most. Each session's start and end are written
to the console audit log with the node's name; what is typed is not recorded.
A node that is not Ready cannot run the helper, so it has no terminal.

### Reviewed host maintenance

Host power control is enabled by default from v2.8.167. Set
`ENABLE_NODE_POWER=false` on Homestead to disable it; an existing explicit
opt-out is preserved on image updates. Enabling the feature does not reboot
anything or bypass its admin-only access, confirmations or safety blockers.

Reboot and shutdown first show quorum, affected workloads, VMs, Longhorn copies,
disruption budgets and local/external storage used by pods being drained.
Unmanaged pods, unavailable inventories and blocking or stale disruption budgets
stop the action. The eviction API is authoritative; a positive budget is not a
promise that every eviction will succeed. Homestead never force-deletes pods to
bypass it. The same helper policy applies to host reboot/shutdown and cluster
shutdown. Verified image-pull progress watchers and image-cache scans are evicted
without a replacement controller: only their reports are lost. Their read-only
runtime mounts do not count as application data. They are not started on cordoned
hosts. Progress checks also clean up abandoned pull watchers; after a Homestead
restart, the idle timer starts on the first check instead of resetting forever.

Active host commands, source probes, image removal, imports/copies, ownership
changes, volume moves, host preparation and earlier power/shutdown helpers block
with guidance to finish or recover their operation first, including helpers with
Job controllers. Close host shells, file browsers and snapshot browsers before
maintenance: they can have commands, file changes or clone mounts in use. Other
unmanaged pods still block. See Kubernetes' [disruption-budget reference](https://kubernetes.io/docs/reference/kubernetes-api/policy/pod-disruption-budget-v1/).

Drain deletes `emptyDir` data. Host-local PVCs and paths do not follow a pod to
another host. External NFS/CSI availability is not proven by the replica check.
These risks require explicit acknowledgement. Longhorn surviving copies are
counted on distinct Ready hosts, not duplicate replicas on one host. Remaining
host capacity, static pods/DaemonSets and all external dependencies are not fully
simulated; this is not a complete failover guarantee.

The job is recorded **before cordon**, with phases for cordoning, draining,
post-drain verification, helper submission and observation. System workload pods
are drained too; static pods and DaemonSets remain. Pod UID preconditions prevent
evicting a replacement under a reused name. Before power, Homestead rechecks
quorum, VMs, replicas and remaining pods. A changed risk or incomplete drain
leaves the host cordoned, with no power command sent.

**Before draining.** The review also lists what would keep the drain from
finishing, before anything is cordoned:

- Longhorn orphan records on the host. A record for an engine that already runs
  on another host keeps a leftover engine process on this host's
  instance-manager, so Longhorn won't let it go. **Remove orphan records**
  (admins) lists each one with its engine and where the engine runs; each is
  checked again before it is removed, and the review then runs again. Records
  for leftover volume data require a separate check. In the cluster upgrade
  review, choose **Review cleanup** to see the volumes and select old copies.
  Deleting a directory permanently removes its contents. If the original
  volume cannot be verified, keep the directory for recovery.

  Under **Settings → Hardware and storage**, admins can enable **Automatically
  clean up unused copies**. This defaults to off. Homestead waits at least an
  hour after discovery, then requires 15 minutes of healthy checks. It checks
  that the original claim still owns the disk, no replica uses the directory,
  and all requested copies are healthy on separate hosts (at least two).
  Detached volumes, single copies, paused repairs and incomplete checks are
  skipped. The leader requests at most one deletion per minute and records
  each request in the audit log. This leaves Longhorn's own policy unchanged.

  A removed record stays, shown as being removed, until Longhorn has cleaned
  up after it; review again a minute later. Each row also says whether
  Longhorn removes such records by itself on this cluster, read from Longhorn's
  `orphan-resource-auto-deletion` setting (`orphan-auto-deletion` before
  Longhorn 1.9). Homestead shows the setting, also under Settings, Hardware and
  storage, and does not change it. When the setting cannot be read, the row
  says Homestead cannot tell. An OS update removes the engine records itself
  before it restarts a host, with the same checks.
- Engines the host's instance-manager still lists that run elsewhere, or have
  no engine record.
- Pods stuck terminating more than 15 minutes past their grace period, and
  volumes still attached to the host that no pod there uses.
- What Homestead couldn't check ("Homestead couldn't check …"), never left out.

Tick one to drain anyway: the normal cordon and drain still run.
A forced restart sends no drain and doesn't ask.

**Reduce copying after a restart.** Apps on other hosts can keep changing files
while a host is offline. Checking copies before the restart can help the returning
host reuse data that still matches. A snapshot records data at a point in time
so Longhorn can compare copies while apps keep running. The optional checks can
take hours and slow other work. The estimate shows how much data each copy
needs to read. Actual space used depends on how much data changes.

**During a managed cluster upgrade**, choose how to check storage in the upgrade
review. Homestead prepares eligible volumes once before the first restart.
Once checks pass, the upgrade continues automatically. Skipping preparation
leaves the normal health checks in place. After the final checks pass, open
**Jobs → completed upgrade → Review snapshot cleanup** to review any new snapshots.

**For a standalone restart**, choose **Prepare for restart** from the normal
restart review. An admin can also prepare several hosts together from Host
updates. The check leaves the hosts running. You start the restart separately.

- **Check existing snapshots** checks saved data without creating a new snapshot.
- **Include recent changes** is offered when at least 1 GiB has changed and each
  disk has room above its reserve. It freezes those changes for checking.
  As writes continue, older blocks still take up space. Volumes in the
  `no-scheduled-snapshots` group are excluded.
- Follow **Jobs** until the checks finish, then review the host again.
  New writes, snapshot merges and a missing or replaced copy can still
  require a long rebuild. A completed check cannot guarantee a fast restart.
- Keep a one-time snapshot through all planned restarts. Once all copies
  are healthy, open **Prepare for restart** again and select **Review cleanup**.
  Removal is a separate confirmation. An interrupted job leaves the snapshot
  on the volume for review.

Shared volumes appear once. Checks run one volume at a time, even if you close
the dialog. A change to the reviewed copies stops the queue. Longhorn V1 fast
rebuilding and snapshot integrity checks must be enabled for the volume.
Homestead respects the volume override or, if it inherits its setting, the
cluster policy.

**During the drain.** When a disruption budget refuses an eviction because its
other copies are not yet healthy, or because Kubernetes hasn't yet counted an
eviction it just allowed, the drain keeps trying for up to 5 minutes and says
which budget it waits for. A budget with nothing pending stops the drain at
once, naming it. For Longhorn's instance-manager the
drain waits while its engines leave the host (up to 5 minutes), and stops early,
naming the orphan records or engines that keep it there, once only those are
left.

**Single-host clusters.** Normal **Restart host** and **Shut down** use a planned
whole-cluster outage. Type the host name and acknowledge that all applications,
storage and Homestead will go offline. To start a shut-down host again you need
console or physical access. Homestead leaves scheduling unchanged and asks the
host's systemd for power control without cordoning or evicting pods. Running VMs,
active data operations and incomplete inventory still block the request. A sole
etcd member with additional worker nodes still needs quorum protection. The full
node inventory and reviewed impacts are checked again before power is sent;
unattended OS updates cannot approve this outage.

**Override.** Other stops can be overridden by an administrator: quorum on a
multi-host cluster, running VMs, disruption budgets and inventories that cannot
be read. Tick **Override** in the power review for a forced review that lists
what the override means. A forced reboot or shutdown sends no cordon or drain:
the host's own systemd stops everything in order, as its power button would,
and pods start again when it is back, with nothing left cordoned. It is still
refused when power control is off, the host is not Ready, an earlier helper is
active, or the host's identity or boot ID changed since the review.

Interrupted pre-power work times out without automatically resuming. The helper
identity is saved before submission; an uncertain submission is observed, never
automatically resent. An existing active helper blocks another request. A new
boot ID verifies a reboot even if polling missed NotReady. A reboot that stays
down times out after ten minutes; volume recovery has a separate thirty-minute
wait. NotReady alone cannot prove physical shutdown. No automatic uncordon is
performed after a multi-host drain: inspect the node, workloads and storage before
using **Uncordon**. A planned single-host outage leaves scheduling unchanged.

If this host runs Homestead itself, draining can interrupt the request. Inspect
the persisted job after Homestead returns before retrying. Disposable-host
rehearsal remains necessary before relying on unattended maintenance.

The updated ClusterRole includes read-only `policy/poddisruptionbudgets` access.
Homestead normally reconciles this automatically on startup. If **Settings → Homestead → About this installation → Permissions** reports that it cannot update its role,
apply the release's `deploy/rbac.yaml` or perform a Helm upgrade. Power review
blocks safely until the permission is available; see [updating](Installing-Homestead#updating-homestead).

## The node probe

Kubernetes knows nothing of temperatures, USB devices, which physical disk is
which, or drive health. The node probe - a small DaemonSet, one pod per host -
reads them. Homestead installs it automatically, including on existing clusters,
unless installation was explicitly declined. **Settings → Homestead** reports
its health. Administrators can retry from **Settings → Hardware and storage → Add-ons**.

It has two parts:

- **Telemetry**: read-only, non-root, no capabilities. Temperatures, network ports, host
  devices, disks and mounts, per-disk throughput.
- **SMART**: a separate container that runs `smartctl`, which needs the raw
  drives and so runs privileged. It accepts only requests signed by Homestead.
  Delete that container from the DaemonSet if you do not want drive health;
  everything else keeps working.

Homestead keeps the probe's scripts up to date itself when it updates.

### Network ports

A host's **Network** section shows each of its network ports, read from the
host by the probe: whether it has link, the speed and duplex it negotiated,
its MTU and driver, and the errors and flaps (link lost or regained) it
counted over the last hour. A picture draws the ports as they connect: each
port's cable, green with its speed or red with none, the bond it is in
(violet, the active member solid and a backup dashed), the bridge, and what
it all carries - the host's address, its VIPs and any LAN networks.
**Networking → Ports and uplinks** lists every host's uplink and ports together.

A port matters by what it carries: a spare with no cable raises nothing.
These raise an alert:

| Condition | When |
|---|---|
| No link | A port that carries the host's address or a LAN network has no carrier |
| Bond members missing | A bond member has no link; critical when none is left |
| Switch not aggregating | An 802.3ad bond has had no LACP partner for two minutes |
| Slower than before | A port negotiated a lower speed than it ran at in the last month, or than its bond peers |
| Errors | 100 or more receive and transmit errors within the hour |
| Flaps | 3 or more link changes within the hour |

The same LAN network on different MTUs on different hosts is shown, not
alerted. Counts start again when a host restarts. Nothing here changes a
host's network.

### Drive health

Each drive is **healthy**, **needs attention**, **critical** or **not
reported**, judged from its SMART counters against **Settings → Monitoring →
Drive health policy** - not from the drive's own PASSED/FAILED flag, which
says PASSED until failure is close. Where a drive reports how much life it
has left (NVMe endurance, an SSD's life-left attribute) it is shown as a
percentage. USB bridges and virtual disks that hide SMART are shown as
unsupported, not failed.

## Hardware

Open **Hosts → Hardware** on the host card or choose **Open hardware** from
its **…** menu. On a phone, select the host in the comparison first.

On supported HP hosts, **HP BIOS power settings** shows settings the host
firmware reports. Under **Startup and recovery**, choose what happens when
AC power returns after an outage. **Turn on** starts the host automatically,
**Stay off** leaves it off and **Restore previous state** starts it only if it
was running before the outage. Startup delay, Wake on LAN, S5 power saving
and Fast Boot appear where supported. S5 power saving may prevent network wake.

**Performance and power** includes Turbo Boost, PCI Express, runtime power
management, extended idle states and SATA. CPU virtualization, device
virtualization and Hyper-Threading are view only. Changing them can affect
VM availability or host capacity.

An administrator can change one setting at a time after
confirming the host name. Password-protected settings are read-only. Saving
does not restart the host. Plan a managed restart to apply the change.
If network or disk access is lost, restoring the setting may require physical
access to BIOS Setup.

After an update the power controls appear when the host probe reports again.
The read-only MCP tool `list_nodes` and `GET /api/v1/nodes` include `hp_power`.
It lists the detected values and which settings an administrator can review for a
change in Hardware. A null value means no supported settings were reported.

**Settings → Hardware and storage** names devices on your hosts - a Coral TPU, a Zigbee
stick, an Intel iGPU - as hardware features containers can ask for. Hosts are
checked every 20 seconds, so a device plugged in later is found without a
restart; **Rescan hosts** checks at once. A container given a feature is kept
on a host that has it. See [Containers](Containers#hardware).

## Cluster

Open **System → Cluster → Health** to see recommendations, with critical
issues first. Expand a row under **System checks** to see individual hosts,
service copies, voting hosts, certificate requests or the last day's warnings.
**Unknown** means Homestead could not verify the result.

If a host has gone offline, open **Voting hosts** before restarting another.
The cluster needs a majority of votes to save changes. **Host cleanup**
lists offline hosts and resources left behind after a removal.

![Cluster](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-cluster.jpg)

- **Add a host** walks through adding a machine, for the cluster you have:
  Harvester's installer screens, or k3s/RKE2's join command, and shows the new
  host arriving.
- **More → Remove a host** takes out a host that has failed
  or is being retired - on Harvester, k3s, RKE2 or plain Kubernetes. It lists
  the hosts, failed ones first, and checks before anything changes: etcd
  quorum, volumes with no healthy copy on another host (named by claim and the
  apps using them, with the reason another copy does not count: it is still being
  rebuilt, its host is also down and may come back, or its disk has failed),
  volumes kept on the host itself (k3s's `local-path`), and apps pinned
  to it. Anything lost must be ticked as accepted. **It is gone for good**
  also force-stops what it held, lets pinned apps run elsewhere, and makes
  its local volumes again empty, so their apps can start on another host.
  A saved disk job on the host (disk preparation, storage allocation, runtime
  maintenance, a disk retire or V2 cleanup) refuses the standard removal; gone
  for good asks you to tick that the job stays, and keeps blocking Longhorn
  upgrades, shutdown and OS rollouts until it ends. A disk preparation,
  storage allocation or runtime maintenance is ended from Jobs once the host is
  removed (**End job for removed host** on the job, for admins: it checks the host is
  really gone, lists what the job may have left on the machine, and changes
  nothing there); a disk retire fails by itself once Longhorn's record of the
  host is deleted; a V2 cleanup ends on its next round, or, if it staged a RAM
  release on another host, once that host has restarted.
  It also deletes the k3s/RKE2 node password, so a rebuilt host of the same
  name can join. Afterwards it lists anything still left over, each with a
  button. On plain Kubernetes, remove its etcd member yourself with
  `etcdctl member remove`, as the check says.
- On Harvester, the newest Harvester releases are listed. A version Harvester
  offers can be upgraded to from here (type the version to confirm), as its
  own dashboard's Upgrade button does. Either way, the upgrade is followed
  stage by stage and node by node.

### Platform versions

On k3s and RKE2, choose **Updates** beside **System checks** to open
**Settings → Updates**. This page uses your selected update strategy.
On Harvester, platform versions remain on the Cluster page.
The version list includes the cluster itself
(k3s or RKE2), Longhorn, KubeVirt, CDI, and the network components kube-vip
and Multus. For each it shows the version
running and the newest release, with a link to the release notes. Homestead
checks for releases twice a day; **Check** asks now.

Where Homestead can upgrade something, it offers the next version. Each
project supports going **one minor version at a time**: first the newest
patch of the minor you are on, then the newest of the next minor. A further
step is offered once that one is done.

- **k3s and RKE2** are upgraded by Rancher's system-upgrade-controller.
  Homestead installs it the first time. The servers are cordoned and upgraded
  one at a time, then the agents. The job tray shows how many nodes are done.
  Cancelling stops any further node being upgraded. However the upgrade ends -
  done, cancelled, failed, or with no further node done in 45 minutes - its
  Plans are removed, so nothing carries it on unseen, and each host its own
  upgrade jobs cordoned is uncordoned. Homestead marks a host
  (`homestead.io/upgrade-cordon`) only when its cordon was made while that
  host's upgrade job ran, and uncordons only a host that still carries the
  mark, is Ready, and has no other host job on it. A host cordoned before
  the upgrade, or by anyone else, stays as it is. **Cordon host** on the Hosts
  page makes the cordon a person's: an upgrade that fails, is stopped or runs
  out of time leaves that host cordoned and names it (when the host's own
  upgrade succeeds, the system upgrade controller uncordons it, as before).
  **Uncordon host**, **Move apps off**, **Drain host** and **Move everything
  off** clear the mark, but until the upgrade ends it can take back a host
  cordoned while its upgrade ran there. A host not yet safe is waited
  for up to 15 minutes; then the job ends, naming each host left cordoned and
  why. Inspect it and use **Uncordon** once it is safe.
- **Longhorn, KubeVirt and CDI** that Homestead installed (Settings > Hardware and storage >
  Add-ons) move on through their HelmChart. Installed another way, they are
  shown with their notes: upgrade them the way they were installed.
- **kube-vip and Multus** that Homestead installed are listed by chart
  version, with the version the chart runs (kube-vip chart 0.11.1 is kube-vip
  v1.2.3), and upgraded one minor chart version at a time. The chart's values -
  kube-vip's settings, Multus's CNI paths - are kept.
- **On Harvester**, Longhorn, KubeVirt, kube-vip and Multus come with Harvester
  and are upgraded with it, so they are shown but not upgraded apart from it.

### Devices for VMs

For a complete walkthrough from host preparation to the guest's first boot,
see [GPU passthrough](GPU-passthrough).

Under a host's **Hardware → Devices for VMs**, **Look at its devices** reads
PCI and USB hardware once. The last complete inspection is retained when you
leave the page or reload Homestead; its timestamp is shown. **Refresh devices**
reads the host again. This display is a snapshot, and PCI handoffs still check
the host before changing its drivers.

PCI devices are listed together under their **IOMMU group**, including GPU
audio functions and PCI bridges. Each group explains how many devices move
together. On k3s/RKE2, the other functions move to vfio-pci with the selected
device; PCI bridges stay with the host. A group containing the host's network
or a disk in use cannot be handed over. On Harvester, its controller manages
the individual device claims.

The host's boot GPU is marked **boot display**. Giving it to VMs removes the
host's local screen output. Hardware preparation and vBIOS capture require an
administrator; VM attachment is configured separately in the VM's
**Passthrough** tab.

For a GPU, **Capture vBIOS** downloads a ROM after checking that its host driver
is detached and no active VM uses its IOMMU group. An idle VFIO card is woken
temporarily if needed, then its original power policy is restored. The capture
does not upload the ROM into a VM: choose the downloaded file beside the GPU
in **VM → Edit → Passthrough**. See
[GPU ROMs](Virtual-machines#a-gpus-rom-vbios) and
[first boot on a physical GPU](Virtual-machines#first-boot-on-a-physical-gpu).
