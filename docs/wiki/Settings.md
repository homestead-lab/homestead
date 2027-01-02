# Settings

Settings has ten sections: nine that change the cluster for everyone, and
**You**, which is yours and this browser's. The desktop top bar's gear opens
**You**; on a phone, open Settings from **More** or your account icon.

| Section | What is there |
|---|---|
| **Homestead** | its version and site name, its own health, how many copies run and where its data lives, configuration backup |
| **Updates** | Homestead's releases (and linked clusters' in the same update); platform versions; host OS updates and schedules; the container image update policy and its update window |
| **Placement** | How hosts share the work - Kubernetes' default, spread by capacity, or a hot spare; whether the other hosts have room if one fails; and whether containers move back when a host returns |
| **Monitoring** | when bars and node cards turn amber or red; drive health |
| **Hardware and storage** | hardware features (a Coral, an iGPU, a Zigbee stick) and **Rescan**; add-ons - the node probe, SMB and NFS shares, and Longhorn, KubeVirt, Multus and kube-vip where the cluster lacks them; Longhorn over-provisioning, minimum free space, replica rebuilds, whether apps with storage may move off a failed host and the V2 engine; storage classes; namespaces |
| **Linked clusters** | other Homesteads managed from this one, and moving workloads between them |
| **Connections** | UniFi Network; MQTT and Home Assistant - stats, and power control for the containers and VMs you pick; a UPS read from a NUT server (see [UPS](#ups)); the alert webhook (alerts to ntfy, Gotify or any webhook, see [Alerts and PWA notifications](https://github.com/homestead-lab/homestead/blob/main/docs/notifications.md#alert-webhook)); the App Store catalogue |
| **Users and access** | users and their roles, and [API keys](API) |
| **Troubleshooting** | bug reports and logs |
| **Personal** | appearance, date and time, notifications on this device, your summary push, quiet hours, refresh rate, your password and signing out |

A section saves once: change what you like and a bar at its foot offers
**Save** and **Discard**. Leaving the section or the page with changes not
saved asks first. Settings with many fields - MQTT, UniFi, the update window,
the App Store catalogue - open in a dialog of their own.

![Settings - Cluster](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-settings-cluster.jpg)

**Personal → Date and time** follows the browser’s date order and clock by default.
Choose day first, month first or ISO dates and a 12-hour or 24-hour clock
independently. Weekday and month names stay in English. The example updates
immediately. These choices apply only in this browser and leave schedules unchanged.

## Refresh on a phone

The top bar's refresh button updates the current page without reloading the
app. In an installed app, pull down at the top of the page until **Release to
refresh** appears, then let go. Ordinary browser tabs keep their browser's
pull-to-refresh. Tables with their own scrolling, editors and consoles keep
their gestures. App refresh pauses while a dialog or form page is open, or
settings have changes not saved.

For a full reload, choose **More → Reload app**. Unsaved settings, open dialogs
and form pages ask before reloading; a full reload disconnects open consoles.

## Setup guide

Open the guide from the book icon in the top bar or **Settings → Homestead**,
including after setup is complete. Each step explains its check. **Configuration
found** means settings or resources exist; it does not confirm successful
backups, imports or connection health. Appearance requires your confirmation.
**Next** moves through the guide without completing a step. When you visit a
configuration page, **Return to setup** brings you back to the current step.

The book icon stays available on real clusters and in the demo. It pulses until
you choose **Finish guide** or **Don’t show again**. These choices are saved for
your account and do not change the checks. **Show reminders again** starts the
reminder again. The guide has no dashboard shortcut or node-probe step: Homestead
installs the node probe automatically, unless installation was explicitly declined.

**Access → HTTPS and remote access → Set up a Cloudflare Tunnel** opens six
steps: account and domain, tunnel token, connector deployment, access policy,
hostname route and browser testing. A Cloudflare account and a domain on
Cloudflare are required. The Free plan is sufficient; domain registration and
renewal are separate costs. The guide links to Cloudflare's
[domain setup](https://developers.cloudflare.com/dns/zone-setups/full-setup/setup/),
[tunnel instructions](https://developers.cloudflare.com/tunnel/get-started/)
and [Access instructions](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/).

The connector's route uses Homestead's cluster Service DNS name and Service
port. Configure Access for specific users before publishing the hostname.
Open the HTTPS address and sign in to test an Access-protected route; the
server's address check cannot sign in through Cloudflare Access. Only the
guide position is remembered in the browser tab, not account details or tokens.

## Add-ons

On k3s and RKE2, **Settings → Hardware and storage → Add-ons** installs what the cluster
lacks, through the Helm controller both distributions run - so each is an
ordinary HelmChart afterwards, on the Helm page. The node probe is offered here
on Harvester too:

- **Node probe** - host hardware inventory, `/dev/kvm`, temperatures, physical
  disks, SMART health and per-disk throughput. Its row also removes the probe
  when it is no longer wanted.
- **Longhorn** - volumes, snapshots and backups. It keeps one copy of each
  volume per node, up to three. Each node needs open-iscsi and an NFS client
  first (the k3s script installs them).
- **KubeVirt** - virtual machines, with CDI to fill their disks from images:
  the newest release of each. The card says which nodes have hardware
  virtualisation. A new install allows software fallback unless every probed
  node exposes `/dev/kvm`; an existing install offers **Allow software
  fallback** when VMs otherwise cannot be scheduled. Emulated VMs run slowly.
- **Multus** - second networks for pods, which
  [LAN networks](Networking#lan-networks) need, so a container or VM can
  have an address of its own on your LAN. It comes from the `rke2-multus`
  chart RKE2 uses, set up with k3s's own CNI folders on k3s. Apps already
  running are left as they are. While installation is still pending, its row
  shows one pasteable SSH command for the HelmChart, installer pod and job log,
  using the correct kubectl and kubeconfig paths for k3s or RKE2.

- **kube-vip** - VIPs for apps, as Harvester has: a container can have a LAN
  address of its own from **Networking → Virtual IPs**. On k3s it runs beside
  ServiceLB and takes only the Services given a VIP. It announces addresses
  on the interface each node's default route uses.

kube-vip and Multus are required components on k3s and RKE2: a new
installation gets both after Homestead starts, at tested chart versions
(kube-vip 0.11.1, which is kube-vip v1.2.3; Multus v4.3.102). When either is
missing, **Required components not installed** at the top of Add-ons, and on
Networking, installs it. Their chart versions are listed and upgraded under
**System → Cluster → Platform versions**.

A page or form that needs one offers the same install. Harvester has the
storage, VM and network add-ons built in, so its card shows only the node probe.

## Automatic updates

In **Settings → Updates → Automatic updates**, choose either option or both.
Both start off. **Save schedule** shows the window and restart policy for confirmation.

- **Security updates** installs security fixes on Ubuntu and Debian hosts with
  APT and Python APT bindings. Homestead pauses unattended upgrades while this
  option is on. Kernel and Kubernetes packages stay separate. A package that
  needs other changes waits for manual review.
- **Cluster updates** requires **Validated only**. Each component step needs
  a tested combination. Kernel changes need a signed rolling test for the
  installed versions. Storage upgrades, temporary downtime, reduced redundancy
  and untested steps need your review.

If both are on, security updates go first. Homestead uses the existing UTC
maintenance window for new steps. Work in progress, including a necessary
restart and health checks, can finish after it closes. Hosts update one at a
time. Monitoring continues between windows. With a weekly window and 24 hours
of monitoring, the next host may wait a week. Choose a daily window to finish
sooner.

Choose **Preview schedule** to see an example on a calendar before saving.
The numbered bars show the order of host updates in each UTC window. Stripes
show first-host monitoring. Change **Time per host** to see how a longer
restart or health check could push the next step to a later window.
The preview uses your current choices and never starts an update.

**Jobs** shows progress. Review a stopped update before continuing. Turning
off a schedule prevents new steps and leaves work already started to finish.
The previous host update policy applies again when you turn off security
updates. To replace an existing weekly OS schedule, first turn it off in
**All updates & settings**. The first-host monitoring time is also used for
manually started host updates.

## Host updates

From the bell, select **Security updates**. You can also choose **Review security updates**
under **Settings → Updates → Host updates**. Expand a host to see the package names.
**Install security updates** starts a job immediately, one host at a time, with the
configured first-host monitoring period. Track progress in **Jobs**.

This manual action installs only security fixes on Ubuntu and Debian with APT and
Python APT bindings. Kernel upgrades and host restarts need separate approval.
If a restart is needed, review it in **Hosts** before returning to the remaining fixes.
If package names change, check the revised list before approving again.

**Settings → Updates → Host updates** lists each host's pending packages,
security updates, restart needs and automatic-update status, with progress
for a running update. **All updates & settings** opens the same controls as
**Nodes → OS updates**: choose who installs updates, set the weekly window,
configure restarts, or review an update of one host, several or every host. Only
administrators can change these settings or start an update. Opening Settings
or refreshing its status installs nothing.

A run in the weekly window installs kernel updates too, with no review of each
run. Under **Validated only**, only tested kernels install. An update started
from **OS updates** shows the kernel in its review first.

**Restart a host when every volume keeps a healthy copy on another host** lets
an update restart a host whose volumes keep one healthy copy elsewhere until it
is back. They stay available while it restarts. Off by default. With it off,
the review of an update asks, **Allow this time** or **Always allow**, and a run
with nobody there skips that host's restart, goes on, and raises an alert. No
setting lets an update restart a host that holds a volume's only healthy copy,
or a volume that keeps one copy: restart that host from **Host actions**. A
reviewed cluster upgrade can approve that downtime for the volumes its review
lists, for that upgrade only.

**Restart hosts with apps that keep data on the host** lets an update restart a
host whose apps keep data on the host's own disk, such as a local-path volume.
Such an app is away while the host restarts. Off by default. With it off, a run
skips that host's restart and says which setting allows it.

An app with no other host it can run on stops while its host restarts, so a
run with nobody there skips that restart. An app marked **may stop while its
host restarts** (`homestead.io/host-restart: stop` on its Deployment, or **Host
restarts** on the app's page) lets the update stop it, restart the host and start
it again. See
[Several hosts, or all of them](Dashboard-and-nodes#several-hosts-or-all-of-them).

These two settings replaced **Restart a host even when a volume has its only
healthy copy there**, which allowed both. A cluster that had it on has both on. See
[Several hosts, or all of them](Dashboard-and-nodes#several-hosts-or-all-of-them).

An update of more than one host starts with one of them, the canary. By
default it is the host with the fewest apps that is not running Homestead's
leader. **First host** in the settings names another host, and the review of an
update can choose one for that update only. The host running Homestead's leader
is never offered. A saved first host that is not part of the update, is not
Ready or now runs Homestead's leader is not used: the host with the fewest apps
goes first, and the review says why. Once the first host is updated and
restarted, the run waits, checking that the host is Ready, that Longhorn's
manager, KubeVirt's handler and the node probe on it are Ready, and that
nothing on it keeps crashing. **Wait before the other hosts** sets how long: no
wait, or 1, 6, 12, 24 or 48 hours, 24 by default. With **No wait** the other
hosts follow as soon as the first host passes those checks, still one at a time.
The first host is then checked once, right after its restart, so a problem that
starts later is not caught. A run keeps the wait it started with. If those
checks keep passing and no new degraded or critical alert is raised in that
time, the other hosts follow, one at a time. A host's waiting security updates
do not count: new ones are published all the time, and they are what the run
installs. Nor does an expiry alert raised before the wait that grows more
urgent as its date comes closer; one raised during the wait still counts. If a
check fails, the run stops and the other hosts keep what they run.

During a host OS update, an administrator can open **Jobs**, select the
running OS update and choose **Skip remaining wait…**. The same action is in
the OS update dialog. Review which host comes next and whether hosts may
restart. **Skip wait and continue** checks the first host and alerts again.
An unfinished storage repair still holds up the update. A problem that appears
later could affect more hosts. The saved wait for future updates stays the same.

During a managed cluster upgrade, an administrator can open **Jobs**, select
the running upgrade and choose **Skip remaining wait…** under the first host.
Review the next restart and any downtime. **Keep monitoring** leaves the timer
alone. **Skip wait and continue** repeats the health and alert checks. If they
pass, the next host may restart immediately. A problem that appears later
could affect more hosts. This choice applies only to this upgrade. It cannot
clear a paused job or bypass a storage repair.

When Homestead replaces its node probe, monitoring allows up to two minutes
for the new probe to start. Other hosts wait. If monitoring pauses, open
**Jobs → Review and continue** once the probe is ready. Homestead checks the
probe, alerts, storage and remaining restarts again. Confirming resumes the
original observation period without repeating the first restart.

A volume that is degraded, with a copy missing or rebuilding, is something a
restart causes and Longhorn repairs. It stops the run only if it is still
degraded six hours after its alert was raised, or is degraded again after
Longhorn repaired it. At the end of the wait, the run waits for a repair still
in progress. A faulted volume stops the run at once.
If the canary needs a restart that could not be done, the run stops straight
away rather than wait on what the host ran before, and says what held it.

In an OS update with restarts set to **Never**, the first host still waits
before the others follow. It runs the updates it installed only after a manual
restart, so its job says **installed, not restarted**. If its check stops the
update, the alert says so too.

A run that stopped after its first host raises an alert that links to OS
updates, where **Continue the update…** finishes it. Its review reads each host
again: what would hold each restart now, and how long the first host has
already run its updates. Continuing restarts the first host if it still needs
that, keeps the stopped run's first host and wait, counts the time the first
host has already run towards that wait, and then updates the
hosts the run left alone. When only a person can accept what holds the first
host's restart, the review says so and offers **Restart host…** for it instead.

Before restarting a host, an update removes the Longhorn orphan records the
**Restart host…** review offers to remove: those whose engine already runs on
another host (see [Dashboard and nodes](Dashboard-and-nodes)). The update then
waits up to 15 minutes while Longhorn cleans up, and restarts the host. Records
for a volume's data copy are never removed.

On Harvester, the card links to Cluster because the hosts' operating system
is upgraded with Harvester.

## Validated versions

In **Settings → Updates**, **Validated only** applies to the host kernel and the
managed platform together. **Kernel & platform updates** shows the next tested
update for this cluster. Choose **Review update** to see what would change.
If there is no eligible update, the card says **No newer tested update**.
Hosts running different kernels are grouped by version. A tested kernel
upgrade takes priority. When a newer set needs an untested upgrade on
three Ubuntu servers, choose **Move to tested set** to review the steps.
Opening the review makes no changes.

Homestead lists the hosts to restart and the platform updates in order.
Resolve any restart or storage issues and check again. Confirm the restarts,
the untested steps and any disk space warning before starting. This approval
applies only to the listed steps. **Validated only** stays on.

If a restart would leave a volume with one healthy copy on another host,
review the affected volumes and confirm the temporary risk separately.
A second failure could cause data loss. The move cannot restart a host
that holds the last healthy copy.

Homestead installs the selected kernel package and restarts one host at a
time using the usual drain checks. A host already running the exact package
is skipped. The next host waits for the expected kernel, healthy apps and
VMs, and all storage copies to recover. Platform updates follow the last
restart. Follow progress in **Jobs**. Cancelling stops remaining steps.
Completed changes stay in place and a submitted job can still finish.
If a host is unavailable, bring it back online and choose **Check now**.
Expand **Installed versions** to check the current versions. Under **Update
policy**, expand **Tested versions** to browse the signed list.

The installer selects a passing combination for the chosen components and host.
**Tested together** means CI installed that exact set and exercised it. For
example, when you select a CDI update, Homestead substitutes the proposed CDI
version and keeps your installed k3s, KubeVirt, Multus, storage, other networking
components and kernel in the comparison. **Validated only** allows that
platform update when the resulting set matches an eligible signed entry.
**Upgrade tested** links to an additional run that completed the move from your
starting set. At **Apply**, Homestead reads the cluster again. A changed version
or withdrawn result sends you back to review. Missing evidence for the resulting
set holds the update. Other eligible OS fixes can proceed.

When several updates are needed to reach a tested set, choose **Review update**
or select a destination in **Browse tested combinations**. Your starting set
can be tested or untested. Homestead prefers a route through tested sets.
The review shows each version change, its expected impact and any untested
steps. An administrator must explicitly allow those steps for this move.
**Validated only** stays on for other updates. Longhorn upgrades have a
separate review for storage and backup choices.

Opening a review makes no changes. When the review offers **Reduce copying
after restarts?**, you can check existing snapshots, include recent changes
or skip the check. If you choose to check, **Start upgrade** runs the checks
first and continues automatically once they pass. Follow
each step in **Jobs**. Homestead checks the versions and cluster health before
continuing. After a platform update step, it waits up to 20 minutes for apps,
virtual machines, hosts and Longhorn volumes to recover before it pauses. A
change since the review, such as a replaced app or host, or a faulted Longhorn
volume, pauses the move at once. After a host restart it waits for the host to
recover, as above. If the move pauses, open **Needs attention** in Jobs and choose
**View component update** to see the individual update, if one started.
If an alert paused monitoring of the first host, choose **Review and continue**.
Homestead checks whether the alert cleared, the storage copies recovered and
the remaining upgrades still match the approved plan. Pending security packages
appear separately under **Host updates**. Opening the review changes nothing.

**Continue upgrade** repeats the checks and keeps the original monitoring
deadline. If that time has passed and all checks pass, the next host can
restart immediately. The first host stays on its new kernel.

If the plan changed, its approval expired or Homestead cannot confirm which
step finished, choose **Cancel remaining steps**. Completed changes stay in
place and any update already underway can finish. Resolve the problem and
review a fresh plan from the installed versions.

For a three-server kernel upgrade, CI changes one server at a time. It verifies
that the two surviving servers can commit and read a Kubernetes object, checks
the running kernel package after reboot and reads the original files from both
Longhorn volumes. The signed result names both kernel revisions. The host
update review shows which servers will move. The existing restart, drain,
volume-health and canary checks still apply.

The **Helm** page links to the same review for managed chart upgrades.
An administrator chooses the **Cluster upgrade strategy** in Settings → Updates.

Every 12 hours, Homestead checks for the next cluster upgrade under **Validated
only** or **Latest stable**. A new destination appears in the notification bell.
Enable **Updates** under Personal notifications for push alerts on this device.
The check never installs an update or restarts a host. Homestead remembers the
choice for the cluster. Every six hours, a separate check reads security
updates from each ready host’s local package lists. The alert opens that
host’s package review, even if no cluster upgrade is available.

- **Validated only** offers a tested destination for the installed cluster.
- **Latest stable** shows one coordinated upgrade when the latest supported
  stable versions are reachable. If they are already installed, no upgrade is
  offered. A failed check explains what to resolve before reviewing an update.
- **Custom** keeps individual controls and the optional cluster wizard.

Latest stable and Custom allow untested combinations and let the host package
manager choose kernels for ordinary OS updates. Both block known-bad releases.
Changing the strategy starts no upgrades. Existing Custom installations keep
their individual controls. Mixed preferences migrate to **Validated only**.

In **Validated only**, select **Review Longhorn** for a storage update. If the
three-host set carries a low-space warning, Homestead requires a separate
successful rolling test and checks free space on every disk. Confirm the
warning and choose the storage upgrade method. Homestead checks the installed
versions and disks again before starting. Review again if either has changed.

In **Custom**, select **Upgrade cluster** to compare the latest stable releases
with the latest reachable tested combination, or choose individual versions.
The wizard keeps Longhorn at its installed version. Use the separate Longhorn
review for storage upgrades. On three Ubuntu servers it offers a rolling kernel
update when every host can run the same package. It skips hosts already there.

When several hosts need a new kernel, the review shows which host goes first
and how long Homestead will monitor it before continuing. The host update
settings control both choices. Even with a zero-hour wait, the first host
must pass its checks. A critical alert can pause the remaining steps.
Homestead keeps Ubuntu automatic updates paused between these restarts.

Before a scheduled or requested host restart, Homestead checks that it can
pause automatic updates on the other hosts. If a pause fails, the restart
stops and Host updates names the affected host. Check its automatic update
settings, then review the restart again.

In **Validated only**, ordinary security fixes can still install when a kernel
is waiting to start. Homestead leaves the host online if the pending kernel
was staged outside this update. For a kernel it staged, Homestead rechecks
the signed upgrade, installed package and GRUB boot choice before restarting.

Review the affected hosts, restarts and component changes before starting.
An untested destination needs explicit approval. Homestead checks health
between changes and stops if a check fails. Review a fresh plan to continue
from the installed versions. An approved Custom upgrade stays in Custom mode.

The **Host OS** section also reports known kernel issues and workarounds. For
example, on Ubuntu 26.04 the AppArmor setting
`kernel.apparmor_restrict_unprivileged_unconfined` affects KubeVirt on kernel
7.0.0-43. In **Validated only**, rolling upgrades require evidence for the whole combination, even
when CI has tested a kernel separately.

## Homestead updates

**Release channel** chooses **Prod · stable** (the default) or **Dev · preview**
for this cluster. Admins can change it; the choice is saved immediately and
checks for that channel's newest release in the current major version.
Changing channel installs nothing: review and accept the offered release
under the normal update policy. Returning to Prod can offer an older stable
version. Dev uses numbered prereleases such as `2.8.291-dev.1`; app and helper
images keep their own update policies. Each linked cluster keeps its own
channel, so set it on that cluster before including it in a fleet update.

Homestead's own release, and the helpers it runs beside it - the SMB and NFS
servers and the object store moves use - are updated apart from your apps.
When one is waiting, a **Homestead** button with the new version appears on
the top bar; it and **About › Homestead updates** show the release you run,
the one on offer with a link to what's new, and each helper's image. **Update**
opens the same reviewed rollout an app gets, helpers first and Homestead last;
the page reconnects when Homestead is back. **Check now** asks the registries
again. How updates are approved is set under **Updates**.

**Install a release…** (admin) puts Homestead on a release you name, such as
`2.8.334` or `2.8.334-dev.1`, through the same review. It is for when Homestead
cannot offer the release itself - its release check failing, say. When the
registry cannot be read either, the release is installed by its tag rather than
an exact build: the cluster pulls it and checks it, and if the tag does not
exist the new pod waits while the old one keeps serving.

**Linked clusters** are listed below this one's parts, each with the version
it runs and whether an update is waiting, asked through this Homestead's
relay. Tick **Include** on the ones to update as well: the same review then
covers them, each rollout checked and applied on its own cluster, the linked
clusters first and this Homestead last, since the others are reached through
it. A Homestead restarting mid-update is waited for rather than counted as a
failure. Nothing is ticked by default. Keeping every linked Homestead on one
release keeps moves between them working. A cluster that is not answering is
shown, not offered; one older than 2.8.220 is recognised by its `homestead`
Deployment.

A notification about a new Homestead release links here: `/settings?tab=about`
opens this tab, as `?tab=` does for any of them.

## How hosts share the work

**Placement → How hosts share the work** is one choice for the whole cluster,
offered in the setup guide once two hosts take work. A host with a hard taint
of its own - a tiebreaker kept only for etcd votes, say - takes no apps and is
not counted:

- **Kubernetes default** - apps are placed as Kubernetes places them; placement
  is set app by app, in Edit.
- **Spread by capacity** - each app goes to the host with most room left, so a
  32 GB host carries about twice a 16 GB one. The scheduler already does this,
  but by what apps *reserve*: an app that reserves nothing is placed as if it
  used nothing. The setting says how many apps reserve nothing and links to
  **Set reservations from use**. Choosing it changes no app.
- **Hot spare** - the standby hosts you tick take apps only when the others
  cannot. Homestead gives each the taint `homestead.io/standby=true:PreferNoSchedule`:
  the scheduler avoids it while another host has room and uses it when none
  has. No app changes, so it works for apps Flux, Argo CD or Helm apply.
  Homestead keeps the taints in step with the setting every minute: it adds
  its own and removes any taint with the key `homestead.io/standby`, leaves
  every other taint alone, and never makes standby the last host taking work.
  Balance hosts always moves apps off standby hosts first - as far as the
  other hosts stay under 90% full - and never onto them, and weighs how even
  the main hosts are without the standby ones. Ticking a host moves nothing
  by itself: apps already on it stay until Balance hosts moves them, which the
  setting offers. A host that refuses the taint is shown as not marked yet,
  with why, and tried again every minute; a standby host coming back is no
  reason to move anything, since nothing moves onto it.

The taint is soft on purpose: a hard `NoSchedule` would also keep DaemonSets -
Longhorn's, Homestead's probe - from rolling out on that host. Choosing either
of the last two turns on **Suggest** under *When a host comes back* if it was
off, visibly, since apps that moved while a host was away only come back that way.

## If a host fails

**Placement → If a host fails** takes each host in turn as failed and says
whether the others have room for what it runs - for example *If node2
fails, node1 would have 13.7 of 15 GiB of memory reserved; 3 low-tier apps
would wait for room or be evicted.* A host whose CPU runs out first is
described by its CPU instead. Each host is marked **fits**, **tight** (a host
that takes some of the apps left 90% full or more), **apps wait**, **no host
left**, or **unknown** when its preview could not be worked out. **Details** opens
that host's *If this host goes down* preview, which shows the same forecast
under **Room on the other hosts**: each remaining host's memory reserved now
and after the move, and what would wait.

The apps and VMs that would move are placed - not those that stop anyway
(pinned, on host-local storage, or using hardware only that host has), nor
those set to wait for their host to come back. A StatefulSet's pod needs room
only when the preview says it moves - when **Allow apps with storage to move off a failed host** is on; one that waits until its pod is deleted, or
couldn't be checked, needs none, and the sentence says how many wait and how many
couldn't be checked: *1 app waits until its pod is deleted and 1 app couldn't
be checked; If this host goes down says why.* When StatefulSets couldn't be
read, the sentence ends *StatefulSets couldn't be read, so they aren't
counted.* Pods the
preview does not list - a platform app's - are counted as needing room on a
host their own rules and its taints allow, should they be started elsewhere,
except a StatefulSet's. A bare pod no controller owns does not move. They are
placed the way the scheduler would: critical first,
then normal, then low, largest first, each on an allowed host with room for it
beside what is already there - the one with the most room left. Only when no
host has room does an app evict lower tiers: a critical app may evict normal
and low ones, a normal app low ones, on the host where the fewest apps must
go; low apps wait and evict nothing. Only what apps *reserve* counts, so an
app that reserves nothing fits anywhere on paper: the card and the dialog say
how many of those there are, since the figures are then a floor. Counts are of
apps, not of their copies.
Apps already Pending, with no host, are counted apart: they wait whichever
host fails. It is a forecast, not the scheduler - it does not weigh affinity
between apps or the order pods restart in. The card is worked out when
Placement is opened, and at most once a minute.

## When a host comes back

While a host is down or drained, its containers start on the others, and
Kubernetes never moves them back. **Placement → When a host comes back** says
what Homestead does once the host takes work again - Ready, and not cordoned,
after it has been seen working before (a new host finishing joining is not
"back"):

- **No** - nothing. **Balance hosts** on Nodes, or **Rebalance containers…** in
  Containers' menu, moves them when you choose.
- **Suggest** - an alert under *Hosts joining* (a notification category on by
  default) says the host is back and how many containers the rebalance would
  move. Nothing moves until someone reviews it in Balance hosts.
- **In the update window** - the same alert, then the rebalance runs by itself
  in each opening of the update window, as the job a person would start,
  titled *Rebalance N containers after host came back*. It does not start while
  another job moves or restarts apps or changes hosts - an OS rollout or a
  host's update, host power or a k3s change, a rebalance, a manual move, an
  automatic or manual image update, reservations being set, a volume restore
  or storage-class move, a VM migration, among others - and neither an
  automatic update nor a scheduled OS rollout starts while it runs. The check
  and the start are one step, so two that become due the same minute do not
  both start. The window is used whatever the image update policy, notify
  only included. The run can go on after the window closes: each move waits up
  to ten minutes for its container to start.

- **Automatically** - no window: the moves run by themselves once the host has
  settled. See [below](#moving-back-automatically).

Apps a tool applies: under **Spread by capacity**, the run also moves apps Flux
applies, by restarting them. It writes no placement, so the scheduler picks the
host, and a Flux sync keeps Homestead's restart mark. If one lands back where it
was, the run stops and says so. If a sync does take the mark off, the app restarts
a second time; Homestead notices within two hours of the restart, raises an alert
and leaves Flux's apps out of moves back. Under Kubernetes' default and Hot spare,
Flux's apps are left out. Apps Argo CD applies, and any with an *Updated elsewhere*
mark, are always left out: nothing has tested a restart under Argo CD yet. Move
those by hand, or in Git. A move by hand leaves a host preference on them that their
syncs keep, until someone clears it in Edit, which restarts the app.

An app a restart can't move stays where it is, with why: it prefers its own host,
or a host other than the one that came back (a preference a person set is never
touched; one Balance hosts left is cleared in the restart), reservations favour its
host, the likely host has no copy of its volumes, it starts a new copy before
stopping the old on a volume that attaches to one host, or it is paused or
mid-rollout. On a cluster that has used Move or Balance hosts for a while, that can
be about half of the apps Flux applies. Settings lists them; Balance hosts can still
move them by hand.

In a window or automatic run, whatever applies it, an app keeps a host preference
someone set: it moves only by a restart, to a returned host it prefers, under Spread
by capacity. An app whose volume has a copy still being rebuilt stays too. In the
window, apps Flux applies wait for the next opening while a copy is rebuilt on the
returned host or another host is away, and Settings says so; a run stops before a
restart if a host leaves or the choice changes. Nothing in `flux-system` ever moves.

In the window, an app is left where it is when a scheduled job (a CronJob)
mounts its volume and is running, or runs while the rebalance may still be
going - before the window closes, or within ten minutes a move for each
container it would move - or has a schedule Homestead cannot read: the job has
to run on the app's host while the volume is attached there. A CronJob without
a time zone of its own runs on its controller's host clock - on k3s often
local time - so Homestead allows for every clock its last run is consistent
with, an hour either way in case the clocks have changed since. An app left
where it is moves at the next opening.

Only moves worth a restart are made, with the same checks as Balance hosts. A
returned host is remembered until the rebalance finds nothing worth moving,
and for a week at most; the alert clears then, and Balance hosts shows anything that
could still move.

### Moving back automatically

The first move starts within about 20 minutes of a host's return: 15 steady, and
up to 5 for the plan. It moves one container at a time, and the job shows in Jobs as
*Rebalance N containers after host came back*. Nothing starts while:

- a returned host has been Ready and not cordoned for under 15 minutes (a flap
  starts the count again), or Longhorn is rebuilding a copy on it, or a copy on it
  has failed on an attached, degraded volume;
- Longhorn can't be read: the Settings health row shows the error;
- any other host that has worked is away, however long ago it left; the alert
  names it, and the returned host is forgotten after a week as above;
- another job that moves or restarts apps or changes hosts is running, or the last
  automatic run ended under 15 minutes ago;
- the CPU and memory figures aren't current.

Then each app stays where it is if it is **critical**, or its tier can't be read,
until the next opening of the update window (with no days set, until you move it); if
a scheduled job on its volume is running or runs within the run; if it moved
automatically in the last 24 hours; or if a restart can't move it, as above. A
restart may start on another host than planned, which counts as moved; starting again on its own host stops the run.

Settings shows what it is waiting for, and the alert under *Hosts joining* says what
is moving, what waits and what is left out. Once a look has passed all of this and
finds nothing to move, that return is done: no more plans and no more runs for it, so
a reboot doesn't turn into a week of rebalancing, and the alert clears. Settings keeps
its list of apps left out for the week.

**Stop rebalancing** in Jobs lets the current restart finish and moves nothing more.
A stop, a failed run, or a run whose job has gone from Jobs stays stopped until an
admin presses **Resume** here, or someone changes the choice. A run that ends because a host
left, the choice changed or another job started isn't a stop: it goes on when things
settle. To keep one app put, pin it, or give it an *Updated elsewhere* mark.

## Homestead's own health

**About** shows whether the parts of Homestead that work in the background are
working, refreshed every 15 seconds:

![Settings - About](https://github.com/homestead-lab/homestead/releases/latest/download/homestead-settings-health.jpg)

- how fast the Kubernetes API answers;
- each copy of Homestead, and which one leads;
- each background task - live charts, alerts, long-term stats, app usage
  history, rebalance after a host returns, hardware detection, moves - with
  when it last worked and its last error;
- the node probe: how many hosts run it, report, and have drive health;
- **Samba** - running, and on which address. Switch it off here (shares stop
  being served; volumes, settings and passwords are kept) and on again, which
  installs it if needed;
- the permissions check, backup storage and MQTT;
- **Metrics for Prometheus** - off until an admin turns it on here. On,
  `/metrics` gives the same health in the Prometheus text format to anyone with
  an API key, or signed in. See
  [Monitoring Homestead itself](Troubleshooting#monitoring-homestead-itself).

## Homestead's data

**Settings › Homestead › Homestead's data** shows what Homestead keeps on its own
volume - monitoring and stats history, change history, the storage forecast,
app usage, hosts coming back, jobs, logs, logos and so on - each store's size and how long it keeps things,
and how full the volume is. Each store trims itself; once a day Homestead also
trims its logs to a year (and 5,000 entries), removes logos nothing has used for
30 days, and removes leftovers of interrupted writes. Past 80% full it keeps half
as much of its logs, removes unused logos at once and raises an alert naming the
largest stores. **Clean up now** does the daily tidy at once (admin). Homestead
writes a file only when what it holds has changed.

## Namespaces

**Settings › Hardware and storage › Namespaces** lists the namespaces your apps
can go in - Harvester's, Rancher's and Kubernetes' own are hidden - with what each
holds. **Create** makes one, and Deploy offers it at once; **Delete** removes an
empty one: no apps, stateful sets, daemon sets, scheduled jobs, running pods,
volumes, VMs or VM disks. If Homestead can't read one of those just then, it
says so and doesn't offer Delete, rather than taking "couldn't read" for "none".

One is the **default for new apps**: `lab`, unless another was chosen when
Homestead was installed (`workloadNamespace.name` in the Helm chart, `DEFAULT_NS`
in the manifest). Deploy starts with it selected. Homestead also keeps its own
settings, the network shares and the node probe there, so the default is not
changed from the page: moving those on a running cluster would leave them behind.
To keep your apps somewhere else, create a namespace and pick it in Deploy.

Three are marked **Kept** and cannot be deleted from here: the default (new apps
go there, and so does Homestead's own state), the namespace Homestead itself runs
in, and Kubernetes' own `default`.

## Audit log

Every request that changes something - a scale, a delete, a new user, a linked
cluster, an AI agent's change - writes one line: who, how they came in (browser,
API key, MCP, a linked Homestead), what, the target, the result and how long it
took. Opening a console or a host shell writes one line when it ends.

```json
{"v":1,"at":"2026-10-21T09:14:03.512Z","replica":"homestead-6d9f-abcde","via":"browser","user":"ada","role":"operator","addr":"192.0.2.10","method":"POST","path":"/api/workload/scale","target":{"ns":"lab","kind":"Deployment","name":"app-1"},"status":200,"ms":142}
```

- **What Homestead deletes on its own** writes a line too, with `"via":"leader"`,
  `"user":"homestead"` and an `event`, but no `addr`, `target`, `status` or `ms`:
  `outage-secret-swept` when the Secret of an outage webhook is deleted because
  its app or VM was deleted outside Homestead an hour before (`"for"` names it,
  `"detail"` says for how long it was missing).
- **The pod log always has every line**, for Loki, Vector or anything else that
  reads pod logs.
- **Lines are in the order they were written, not the order the requests came
  in:** a request's line is written after its answer is sent, and `at` is when
  the line was written, so two requests a few milliseconds apart can appear
  swapped.
- **`audit.jsonl` on Homestead's data volume** keeps them across restarts: two
  files of 10 MiB at most (about 60,000 lines). **Settings › Homestead › Homestead's health › Audit log**
  turns that off (admin); the pod log keeps writing.
- So that a flood of refused requests cannot push real changes out of those two
  files, the file keeps every success and every real server error, but limits
  refusals (4xx, a busy server's 503 to someone not signed in, and an AI
  agent's refused tool call). Each minute it keeps the first refusal from each
  person, or from each address for requests with no user (an IPv6 address
  counts by its /64), up to 50 such firsts; then at most 5 more from each, and
  120 in all (one ceiling for requests with no user, another for signed-in
  people). One line says how many it left out. Those lines are written when the
  minute is over, on the next request, so a pod that stops first loses them.
- With two copies of Homestead on a shared (ReadWriteMany, NFS) data volume,
  lines appended by both at the same moment can overwrite each other in
  `audit.jsonl`; the pod logs keep them all.
- If `audit.jsonl` fills 10 MiB in under an hour, something may be flooding
  Homestead with requests: the bell says so ("The audit log is filling fast"),
  and the pod log has a line about it too.
- If the volume is full, a line that could not be written is counted and the
  next line that fits says how many were lost; a line cut short is followed by
  an `audit-line-truncated` line, so a reader can skip it. Nothing already
  written is ever cut back.
- An AI agent's refused call with a bad key, or for a tool that does not
  exist, has no line here; the agent audit records it.
- Never written: passwords, setup codes, API keys, cookies, request bodies
  (only the target's namespace, kind and name) and query strings.
- Sign-ins are in the [sign-in history](#sign-in-history), and what AI agents
  asked for, with their arguments, in the agent audit.

Admins read it under **Events → Audit**, together with the agent audit (every
call an API key made, on `/api/v1` and `/mcp`): one list, newest first, each
row saying which log it came from, who, what and how it ended. Filter it by log
or by person; **Older** and **Newer** move 100 rows at a time. The two files
stay apart: an agent's arguments are shown only on the **AI agent requests** page.
Each page reads the logs from their newest end, so a full log stays quick; when
a filter matches little, only the newest 20,000 lines of each log are searched,
and the page says so. A change an AI agent made through `/mcp` appears in both
logs, once as the request and once as the agent's call.

## Sign-in history

Every sign-in to Homestead, failed attempt, sign-out, password change and
change to an account is kept, with the address and device it came from.
Admins read it under **Events → Sign-ins**, filtered by what happened, by
user, by time, or by any text; **Settings → Users and access** links each person to
their own. A failed attempt records the name tried, never the password. The
most recent 5,000 entries are kept.

## Configuration backup

**Settings → Homestead → Configuration backup** saves Homestead's own setup to a
file on your device: settings, users and roles, hardware features, VIPs, IP
addresses, MQTT, Portal, network shares and SMB users, import sources, the VM
image store, the UPS, alerts (the alert webhook, log alerts and each person's
quiet hours), OS update settings, the weekly trim, the ISO library's folders,
whether hosts have the console and the platform version policy. Pick which
parts to include. **Backup target** (where volume backups go, with every access
key it uses) is included only when ticked.

The file holds password hashes and keys, so it is always encrypted with a
passphrase you choose - at least 8 characters - which Homestead does not keep.
Without it the file cannot be read, and any change to the file is noticed.

**Restore** reads a backup with its passphrase and lists each part it holds,
saying whether it is the same as now or differs. Tick the parts to bring back;
the rest stay as they are, and nothing is deleted. **Users and roles** is left
unticked unless you choose it: restoring it replaces every account and
password with the backup's and signs everyone out.

A restore checks every chosen part before it writes anything: a backup that
holds a value this Homestead does not accept (one made by a newer release,
say) is refused, and nothing changes. A part that needs something Homestead
cannot read now is not restored, and the result says why; the other parts go
ahead. Alerts waits as a whole (its webhook and log alerts too) while the alert
log cannot be read, since its quiet hours need it; the weekly trim waits while
Longhorn's volumes cannot be read. A part whose current copy cannot be read is written anyway, since a
restore is how a damaged copy is repaired; the result says it could not have
been put back had its write failed. The UPS shutdown rule comes back turned
off; turn it on again under UPS. The OS update first host comes back even
when it is not a host here or now runs Homestead's leader; until you choose
another, an update starts with the host with the fewest apps. The OS update rollout under way, the weekly
trim's results and held alerts are not settings, and stay as they are.

Not in a backup: workloads and their data (volume backups under Data
protection hold those), linked clusters - link them again after restoring onto
a new install - and Homestead's own records: storage jobs, alert history, push
subscriptions and records of previous volumes.

If Homestead finds a stored setting it does not accept (after going back to an
older release, or a hand edit of its settings ConfigMap), Settings names it and
uses that setting's default; every other setting stays as stored. Saving
another section keeps the stored value, so a release that accepts it uses it
again. **Use the default** beside it saves the default in its place.

## Redundancy

**About → Redundancy** runs one to three copies of Homestead. With two or more,
on different hosts, a host failing leaves another copy already answering, and
updates roll one copy at a time.

More than one copy needs Homestead's data on a volume every host can mount - a
shareable (RWX) Longhorn class. On a migratable class (Harvester's default)
Redundancy says so and offers **Move data**, which copies it to a shareable class
and restarts Homestead once onto it.

One copy of Homestead needs no shared volume, and is safer without one: a
shared volume is served by a share-manager pod, which a restart without a drain
can leave down, and Homestead with it. When Homestead's data is shared while one
copy runs, or its only copy is not on the system disk, Redundancy says so and
offers the move that fixes it. **Use a volume one host mounts** opens **Move
data** with **Mounted by one host at a time** chosen, on the class the data is
on now or another.

A new k3s install keeps Homestead's data on `local-path`, on the system disk,
even with Longhorn: Homestead then starts whatever state Longhorn is in. Once a
second host can keep a Longhorn copy of it, Homestead moves its data to
`longhorn-r2`, two copies on different hosts, by itself: the same move a person
makes here, at a quiet moment with no jobs running and no OS update rollout. It
is unavailable for about a minute while the data is copied and it restarts, and
an alert says before and after what it did. The `local-path` volume is kept.
A move that fails is said with its reason and tried again six hours later,
three times at most. It moves only data it found on `local-path` while the
cluster had one host, and only once: data a person puts on `local-path` later
stays there.

Homestead's data can also have more than one copy itself. On a one-host
Longhorn cluster it keeps one. Once two hosts Longhorn stores on have room for
another, Redundancy (and Cluster Health) says "Homestead's data has one copy;
this cluster can now keep two" and offers **Keep two copies**: it makes
`longhorn-r2` - two copies on different hosts, not migratable, kept when
deleted - if the cluster has none, and opens **Move data** with it picked. You
still prepare and confirm the move; Homestead stops briefly while its data is
copied. An existing `longhorn-r2` that keeps fewer than two copies, is
migratable, lets copies share a host, keeps them only on tagged hosts or is
not Longhorn's is not used, and Redundancy says why. When its data is already
on such a two-copy class and only kept one copy on a one-host cluster,
**Keep two copies** raises it to two in place instead: no move, no outage. On
k3s and RKE2 Homestead raises its data's copies in place as hosts join, so
nothing is offered there. If the copies cannot be read, Redundancy and
Cluster Health say so, with the reason.

On the development branch, after a data move succeeds or recovery verifies
Homestead back on its original volume, **Jobs → Dismiss** or **Clear finished**
can hide its completed entry.
Both data volumes, the saved log and required recovery records are retained.
A move that still needs recovery cannot be cleared. See
[storage move recovery](Storage#when-a-storage-move-needs-review).

## MQTT and Home Assistant

Under **Connections**, **MQTT** publishes cluster and node stats to a broker,
with Home Assistant discovery: nodes ready, volumes degraded, pods, VMs, CPU and
memory per node. The entity ids stay the same from release to release, so Home
Assistant keeps its entities and history. **Test connection** checks the broker.

### Power control

Once a broker is set up, an admin can **Turn on** power control and pick the
containers and VMs Home Assistant may control. Each one becomes a device in
Home Assistant, under the cluster's:

| Entity | Container | VM |
|---|---|---|
| **Power** switch | starts it, or stops it (scales it to 0) | starts it, or shuts it down |
| **Restart** button | restarts its pods | restarts it |
| **Force off** button | - | turns it off at once, like pulling the plug |
| **Reset** button | - | resets it at once, without shutting down |

Homestead listens on `<base>/control/<app or vm>/<namespace>/<name>/<power,
restart, force_off or reset>` and publishes each one's state, ON or OFF, to
`.../state`. Only what is picked is listened to. Homestead's own containers
and those in system namespaces cannot be picked.

A command goes through the same checks as the app's buttons, made as an
operator would make it: a VM that would not fit is not started. At most one
command every 10 seconds reaches one item, and 20 a minute in all; a retained
command message is never acted on. Each command, carried out or refused, is
listed under **AI agents** > **Recent calls** as Home Assistant (MQTT).

Anything that can publish to the broker can send these commands. Give the
broker a username and password, TLS, and an ACL so only Home Assistant can
publish to `<base>/control/#`. Homestead warns on the card until it signs in
over TLS. **Turn off** removes the switches and buttons from Home Assistant
and stops listening, and keeps what was picked for next time. The same
actions are on the [API](API) for scripts.

MQTT packets have a size limit: Homestead takes at most 64 KiB in one packet,
far more than a command needs. A larger one is refused before it is read, the
MQTT card shows its size, and Homestead reconnects after a pause that grows to
5 minutes; saving the MQTT settings ends the pause. Set the broker's own limit
too, alongside the ACL above. On Mosquitto 2.x, `max_packet_size 65536` limits
the whole packet, so nothing larger reaches Homestead. `message_size_limit`
limits only the payload (the topic comes on top), so with it pick a value a
little under 64 KiB, such as 60000. If the card keeps showing a refused packet,
a retained message on a `<base>/control/...` topic is the usual reason: the
broker sends it again on every reconnect. Clear it on the broker (publish an
empty retained message to that topic), then save the MQTT settings to
reconnect at once.

With [linked clusters](Linked-clusters), each Homestead has its own
MQTT settings and controls only its own containers and VMs: picking a cluster
from the top bar shows that cluster's MQTT card and its own list. If two
clusters use the same broker, give each its own base topic; the base topic is
then part of each power control entity's id, so they don't overwrite each
other in Home Assistant.

## UPS

Under **Connections**, **UPS** reads one UPS from a NUT server (the machine
that runs `upsd`, usually the one the UPS's USB cable is plugged into).
**Connect UPS** asks for the NUT server's address, its port (3493) and the UPS
name from its `ups.conf`, as in `upsc ups@192.0.2.10`. An IP address works
best: the cluster cannot look up `.local` names. **Test connection** reads the
UPS once and says whether it is on mains power or on battery; it can be used
5 times a minute.

Homestead only reads. Every 10 seconds the leading copy asks the NUT server
for the UPS's values, with no username or password, and sends the UPS no
command. The NUT server must listen on its network address, not only on
127.0.0.1 (`LISTEN` in `upsd.conf`). Homestead never reaches this host, a
link-local or a cloud metadata address; it checks the address on save and on
every read.

Once a UPS is set up, the **Cluster** page shows a **UPS power** card: on mains
or on battery, the charge, the runtime left, the load and when it was last
read. The card names the NUT driver the UPS reports; `dummy-ups` is NUT's test
driver, and the card says it is not a real UPS. New settings are read within 10
seconds. A value the UPS does not report is shown as `?`, and so is a value out
of its range; after three failed reads
in a row, or with a late reading, no figures are shown. **On battery since**
counts battery readings in a row: it starts again after three failed reads in
a row, or when another copy of Homestead takes over the reading. How long the
UPS has been on battery is measured on a clock that NTP cannot step. A reading
over 30 seconds old is late: a late battery reading still counts as on battery,
and a late mains reading counts as no power state. Two alerts come with it:

| Alert | When |
|---|---|
| **The UPS is on battery** | the UPS reports OB (on battery); critical, raised at once. Low battery makes it worse, and that is sent about a minute after the UPS reports it |
| **The UPS could not be read** | three reads in a row (about 30 seconds) with no answer, or with neither OL nor OB in `ups.status`; also **UPS readings are late** (the last reading is over 30 seconds old) and **The UPS settings could not be read** |

A UPS that cannot be read is never taken as on mains or on battery: a battery
alert already raised stays until the UPS answers again. If one read of the UPS
settings fails or comes back garbled while this copy still leads, Homestead
keeps reading the UPS with the last settings it read. Only the leading copy of
Homestead reads the UPS and raises alerts. With no leading copy, which
includes the cluster's API server not answering for more than about 10
seconds, nobody reads the UPS and no UPS alert is raised. **Remove UPS** ends
the UPS alerts as removed and turns the shutdown rule off. Unless the rule
below is on, Homestead does not shut the cluster down by itself; on battery,
the card offers **Shut down cluster**, the same review as the Cluster page's
menu. The UPS settings are
kept in the ConfigMap `homestead-ups`. They are not in the
[configuration backup](#configuration-backup) yet.

### Cluster shutdown on battery

Off by default. With a UPS set up, **Turn on** shows what the shutdown does
(the whole cluster goes offline and the hosts stay off until turned on), the
plan it would run now (the same review as **Shut down cluster**), what the UPS
reports now (its status words, runtime and NUT driver), the limits and a box
to tick. The row in Settings says, whether the rule is on or off, that power
coming back does not stop a started shutdown, that the rule works only while
Homestead runs and reaches the cluster and the NUT server, and that a UPS
self-test counts as on battery. In a power cut the rule then starts the
shutdown, with no person present:

- after **N minutes on battery** (5; 1 to 120): real time from the first
  battery reading, through failed reads, until three fresh mains readings in
  a row end the power cut. A silence longer than the runtime the UPS last
  reported on battery starts the count again when the UPS then reports clearly
  more runtime than before, and always past that runtime plus 30 minutes
  (with no runtime: past the time limit plus 30 minutes, so a battery that
  lasts longer than that starts the shutdown late after a long silence). The
  start itself needs a fresh battery reading, and two in a row after three
  failed reads in a row. A
  limit at or above the runtime the UPS reports on mains is saved, with a
  warning;
- when the UPS reports **less than M minutes of runtime**: off by default
  (0). It counts only after a minute on battery and on two readings in a row
  below the limit, so a short blip never meets it. The limit must be below
  the runtime the UPS reports on mains: one that reports 12 minutes cannot
  have a limit of 15. When the UPS later reports no more than the limit on
  mains (as while the battery recharges after a power cut), the runtime
  trigger is held, with a warning, until a mains reading reports more than
  the limit by a minute or a tenth of it, whichever is more, or the limit is
  saved again. A UPS that reports no runtime (or 0) never meets it; editing
  the rule then keeps the saved limit.

Low battery (`LB`) and a forced shutdown (`FSD`) never start it: a UPS
usually reports them with a minute or two of battery left. A disk being set up
or erased when a limit is reached holds the shutdown for 2 minutes at most, and
not at all when the UPS then reports one of those two.

A shutdown can take up to 30 minutes, all on battery, so the time limit must
leave the battery enough for it. The Cluster page card shows the countdown,
and the on-battery alert says when the cluster shutdown starts ("in about 4
minutes"). **Cancel UPS shutdown** (admins) holds it for the rest of this
power cut, until three fresh mains readings in a row; **Remove UPS** forgets a cancel.
Turning the rule on during a power cut counts from then, unless this power
cut's shutdown was already cancelled or started.
**Practise UPS shutdown** (admins) runs the rule against a made-up power cut
and stops before anything changes. What the rule does, what it never does
and how to practise it are in
[Shut down the whole cluster](Cluster-shutdown#in-a-power-cut). The rule's
settings are `rule.json`, the countdown is `countdown.json` and a practice
run's record is `practice.json`, all in the ConfigMap `homestead-ups`.

## Notifications

Opened over HTTPS, Homestead can be installed as an app and send push
notifications - outages, degraded storage and workloads, failed jobs, hosts
joining, image updates - even while closed. **This device → Turn on
notifications**. Pushes carry nothing: the app fetches what happened over its own
signed-in connection. On iPhone, add Homestead to the Home Screen first.

A push tells you when something starts. To hear how a quiet day or week went
as well, set **Personal → Summary push**: Off (the default), Daily, or Weekly on a
day you choose, at an hour of your time zone. At that time each of your
devices with notifications on gets one push counting what the Timeline
recorded, such as "Past week: 3 changes, 1 restart, nothing failed", and
tapping it opens the Timeline from there. It is yours alone: everyone sets
their own, and it counts what your role can see. How it is sent:
[Summary push](https://github.com/homestead-lab/homestead/blob/main/docs/notifications.md#summary-push).

**Personal → Quiet hours** holds pushes for alerts that are not critical
between two times, on chosen days, in a chosen time zone. Critical alerts
still push at once. Within about 20 seconds of the end, one push lists what
was held, each condition once, and tapping it opens the Timeline. Each person
sets their own, for all of their devices. AI agent requests that arrive during
quiet hours can expire unseen. Changing or turning off quiet hours while
alerts are held sends them in one push within about 20 seconds. The bell and the Timeline show held
alerts all along. How they work:
[Quiet hours](https://github.com/homestead-lab/homestead/blob/main/docs/notifications.md#quiet-hours).

To get the same alerts in ntfy, Gotify or any webhook, an admin sets
**Connections → Alert webhook**: its format, the address, which alerts
(critical only, warnings and critical, or everything) and, for a self-hosted
service on the home network, **Allow a LAN address**.

Browsers allow neither on a plain-HTTP address; see
[Installing Homestead](Installing-Homestead#reaching-it-from-outside).

### How a combination earns a recommendation

Each day Homestead checks the latest stable components together on three k3s hosts. It skips an unchanged set after a successful run. A new set must pass a fresh installation and rolling kernel checks before maintainers can review it for the signed list. If storage recovers only after the test restores free space, Homestead records that failure separately. Offering the set with a storage warning requires another successful rolling test in a different run.

Homestead runs its automated tests on separate test clusters. The daily schedule gives two of every three discovery slots to three-host k3s and one to single-host RKE2. The one-host k3s test remains available on request. Each test uses a published Homestead release, an Ubuntu kernel and exact versions of the managed components. The installer test checks workloads and reads the original files after an ordinary power cut and a separate restart with simulated low disk space. On three-host k3s, all three hosts must return with their original identities.

Single-host k3s can use a matching three-host result for a reviewed platform update. **Tested on three hosts** identifies the source. The kernel package, operating system, required settings and component versions must match. A direct one-host result takes priority. Restarting your only host interrupts service. Kernel upgrade paths and unattended installations still require evidence for your own host layout.

The test record shows which Homestead release ran the checks. Updating Homestead alone keeps the platform result when the kernel package, operating system, architecture, required settings, host layout and all platform versions still match. Older records without an exact kernel package apply only to the Homestead release that ran the test.

CI can publish a passing fresh installation independently of the paths that reach it. It samples current releases and sets that differ by one component, and maintainers can request an exact set. Separate upgrade rehearsals can add evidence for a particular move. A maintainer reviews the evidence before a passing combination appears in the signed list.

Settings uses the signed list to offer the next update for this cluster. The project keeps individual test failures and recovery times in GitHub Actions.

### Restarting a host with a single copy

During a reviewed cluster upgrade, **one copy remaining** means another host keeps the volume available. A second failure during that time could cause data loss.

**Temporary downtime** means the host being restarted holds the only copy. The review lists the host and each affected volume. A detached disk can stay offline. Leave its VM or app stopped. Homestead can also pause its own backup storage when no backups, restores or transfers are active. Other running apps need a second copy or must be stopped first. If the only copy fails, data may be lost.

Approval applies to the listed disks for this upgrade only. Homestead checks that the copies have stopped, temporarily changes Longhorn’s cluster-wide drain rule from `block-if-contains-last-replica` to `allow-if-replica-is-stopped`, then restores the original rule before sending the restart. Avoid other maintenance during this window. If the rule cannot be restored, the restart stops and Jobs shows recovery progress. Homestead starts the backup storage it paused when its host returns and checks health before continuing.

### Disk space on this cluster and Homestead test results

**This cluster** uses your hosts’ storage readings. A low-space warning identifies a host reporting disk pressure or a disk that needs more space. If a reading is missing, Homestead holds the update until it can verify the disks.

Some tested sets require extra free space on every storage disk. **Storage requirements** explains why. The review checks the disks on your cluster and asks you to accept the risk before starting. Homestead checks the available space again before each step.

Choose **Review update** to check the disks and confirm the risk. This validates the destination on the same kernel package. Changing kernels requires a separately tested upgrade path. Automatic updates and unattended installs skip sets with storage warnings.

### Conditional updates

On three k3s servers a **Conditional set** means the workload checks and normal restart passed, but one or both volumes stayed offline during the ten-minute low-space test. Both original files had to match after the normal reserve was restored. The signed record keeps the failed run and recovery time. The set is excluded from automatic updates, unattended installs and kernel approvals.

Under **Validated only**, use **Review conditional update** to review a supported platform move on the same kernel package. Each Longhorn disk must be healthy, available and have extra space above its reserve. Homestead requires the larger of 10 GiB and 5% of disk capacity above the larger of the configured disk reservation and cluster free-space floor. It checks every disk before review, before starting and throughout the move. Missing readings, changed disks or low space stop the move.

Confirm the low-space restart risk for this move only. Untested intermediate steps require a separate confirmation. Keep monitoring free space after the move. An unexpected restart with full disks could still leave volumes offline.

Changes to the validator have their own release checks. CI installs the stack, upgrades it, and reboots three servers one at a time. During each reboot the other two must agree on a new write. Before the next reboot, both test volumes must have their original contents and all their copies.

CI also checks that the validator can recognize a storage failure. A failed pressure check always excludes a combination from the fully tested list. A **Tested** label in Homestead always links to a passing rehearsal of the published versions.
