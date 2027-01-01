# Shut down the whole cluster

Open **Cluster → More → Shut down cluster** as an admin. Review the hosts,
storage and blockers, then type **SHUT DOWN CLUSTER**. This is an outage for
every application, including Homestead. It does not turn hosts back on.

Before starting, stop running VMs gracefully, finish other jobs and arrange
console or physical access. Every host must be Ready and support systemd power
control. Homestead must have one replica and host power control enabled.

The job verifies an independent helper on every host before cordoning anything.
It then cordons every host and evicts application pods, respecting disruption
budgets and each pod's termination grace period. With every host cordoned, a
budget that refuses an eviction can never be met again - no host is left to
start a replacement (KubeVirt's virt-controller is one) - so after 30 seconds
that pod is stopped with an ordinary graceful delete instead, as
`kubectl drain --disable-eviction` would. Admission webhook backends, Kubernetes and Longhorn system
pods, DaemonSets and static pods stay until host shutdown. Controllers and
persistent volumes are retained; emptyDir contents are lost during eviction.

Progress can be reopened from Jobs or the Cluster menu. While hosts drain it
shows how many of the reviewed pods have stopped, and each one still stopping
with its host and what it waits for. Homestead stays online
until the other applications have drained. An independent coordinator then
evicts Homestead and waits for every reviewed Longhorn volume to detach.
It commits power requests only after those checks pass. Host-side systemd
timers request power-off after 30 seconds, with Homestead's host last at 90
seconds. This final stage continues without Homestead or a working Kubernetes
API after each helper has received the commit. A helper that misses the
30-second commit window does not power off later.

Disconnection and NotReady are **not proof of power-off**. Check host consoles
or physical power. An API interruption can leave some hosts on; do not assume
that all helpers received the final request. Inspect their logs and the journal.

## Blocked drains and cancellation

You can cancel until the final power handoff. A blocked drain gets up to ten
minutes; Longhorn detachment gets up to five. If either fails, no power commit
is issued, and the coordinator restores the original scheduling where possible.
Applications can then restart, and the VMs it shut down are started again.
Shutdown never deletes a disruption budget, force-deletes a pod (skipping its
grace period), stops a VM by killing its launcher, or deletes a volume.

If the coordinator itself fails or the API is unavailable, scheduling may remain
cordoned. The journal is retained even when submission has an uncertain outcome:

```sh
kubectl -n lab get secret homestead-cluster-shutdown -o jsonpath={.data.state} | base64 -d
kubectl -n lab get pods -l homestead.io/task=cluster-shutdown
kubectl -n lab logs <helper-pod> -c shutdown
```

Use your Homestead namespace if it differs from `lab`. Do not delete the journal
to retry a shutdown: pending helpers may still exist. The UI refuses another
shutdown until recovery releases the journal.

The authoritative journal is a Kubernetes Secret. Its approved image, host
identities, readiness and final power commit require Secret access; ConfigMap
writers cannot authorize shutdown helpers. Secret write access in Homestead's
namespace is privileged, just like access to its account Secret. No additional
RBAC permissions are needed by this change.

An older preview's ConfigMap journal is never migrated automatically. If one is
found without the Secret journal, inspect the original run from a cluster console,
wait for its helper deadlines and verify that all helpers have terminated before
retiring that old journal. Do not treat editing its phase as recovery.

## In a power cut

With a UPS set up and its rule turned on (**Settings → Connections → UPS →
Cluster shutdown on battery**, off by default; [details](Settings#cluster-shutdown-on-battery)),
Homestead starts this shutdown by itself when a power cut reaches the rule's
limit. No person confirms it: it is the same review, checks and start as the
**Shut down cluster** button, and the review must be ready. The job in
Activity reads "Shut down cluster · started by the UPS rule".

What the rule never does:

- **It never starts from silence.** Only a fresh battery reading starts it.
  The time on battery is real time since the power cut began, counted while
  the last fresh reading said on battery: a UPS that stops answering, a late
  reading or a reading with no power state does not stop the count, and the
  shutdown starts at the next fresh battery reading once the limit has
  passed. After three or more failed reads in a row, it waits for two fresh
  battery readings in a row. Reads that keep failing (two of the last five) raise a critical
  alert. `OL` together with `OB`, or a calibration (`CAL`), holds the count
  where it is and raises a critical alert. Three fresh mains readings in a
  row (about 30 seconds) end the power cut; a battery reading between them
  keeps the same cut and its count.
- **It never starts on one reading.** The time on battery and a runtime
  below the limit each need two battery readings in a row.
- **It never starts on low battery or a forced shutdown.** A UPS usually
  reports low battery (`LB`) or a forced shutdown (`FSD`) with a minute or
  two of battery left, less than most shutdowns take. Only the time limit
  and the runtime limit start it.
- **It never forces a blocked plan.** When the review is not ready (a job
  running, a host not Ready, a faulted volume), nothing starts: a critical
  alert gives how many checks block it, the Cluster page shows what they are
  to admins, and the review runs again every 30 seconds. A disk being set up
  or erased is the one exception (next). A saved disk job (a V2 preparation,
  a storage allocation or runtime maintenance) blocks it for as long as it
  runs, and one that failed until it has been recovered. So does the start
  of a host's OS update.
- **It waits for a disk change at most 2 minutes.** When a disk is being set
  up, erased or given free space at the limit, the shutdown starts once that
  ends. After 2 minutes on battery it goes ahead anyway, and its progress and
  its job name the disk change that was still running: check that disk when
  the hosts are back, as it may be half set up. Another disk change, or a
  restart of Homestead, does not start the 2 minutes again. When the UPS
  reports low battery (`LB`) or a forced shutdown (`FSD`) at or past the
  limit, it does not wait. Everything else that blocks the review still does.
  A shutdown a person starts is refused while a disk change runs, however
  long that takes.
- **It starts the shutdown at most once in a power cut**, and never tries
  again. When it starts, a critical alert says **The UPS rule started the
  cluster shutdown**; quiet hours never hold it. If no shutdown runs for its
  start (the start failed, or the shutdown failed, stayed in its first step
  with no progress for 5 minutes, or passed its deadline), a critical alert
  says **The UPS rule could not shut the cluster down**: shut it down by
  hand. Either alert ends with a fresh mains reading. The rule itself holds
  until three fresh mains readings in a row, however long the UPS is silent
  meanwhile, so a mains blip never lets it start again in the same cut. If the shutdown's record
  cannot be read, the rule holds, starts nothing else, and warns after three
  looks (about 90 seconds).
- **It sends the UPS no command.** Homestead only reads the UPS.

**Cancel UPS shutdown** holds the rule for the rest of the power cut,
until three fresh mains readings in a row, however long the UPS is
silent meanwhile. A countdown that was not cancelled ends the same way. A
silence does not end it: when the UPS answers on battery again, the silence
counts as time on battery. A silence longer than the runtime the UPS last
reported on battery, after which the UPS reports clearly more runtime than
before (by a minute or a tenth of it, whichever is more), starts the count
again from zero: the battery could not have lasted that long and has
recharged, so mains came back unseen. A silence longer than that runtime plus
30 minutes starts it again whatever the UPS reports. A UPS that reports no
runtime gets the time limit plus 30 minutes as the bound instead. These
bounds assume that no power cut stays unseen longer than the time limit plus
the 30 minutes a cluster shutdown is given. For a UPS with no runtime whose
battery lasts longer than that, a longer silence starts the count again, so
the shutdown starts late. A silence also ends a cancel, or a start whose
shutdown never ran. A wall clock set back starts the count again from zero
too. An admin who cancels the rule's shutdown from
**Shut down cluster** has cancelled the power cut's shutdown too: the card
says so, with no alert. **Remove UPS** forgets a cancel, and the mark of a
start, along with the countdown.

Turning the rule on during a power cut counts from then: the countdown
starts at zero, unless this power cut's shutdown was already cancelled or started: turning
the rule off and on again keeps that. Saving a changed limit during a power
cut also counts from zero; the dialog says so while the UPS is on battery.
Nothing is counted while the rule is off.

Once the shutdown has started, power coming back does not stop it: cancel it
here until the power handover, as for any shutdown.

### Leave the battery enough time

A shutdown can take up to 30 minutes (its deadline): it stops the VMs,
drains the apps (up to ten minutes), waits for the volumes to detach (up to
five), and only then turns the hosts off. All of it runs on battery. Set the
time limit, and the runtime limit if set, so the battery lasts through the
whole shutdown. Low battery comes too late for that, which is why it never
starts the shutdown. A time limit at or above the runtime the UPS reports on
mains is saved, with a warning: the battery may run out before the limit.

If the battery runs out before the power handover, the hosts lose power
still cordoned, and the recovery helper that would bring the apps back was
never created. A plain power loss comes back by itself; a shutdown cut short
does not. Once power returns, follow **Starting again** below: uncordon a
host from a control-plane console so Homestead can start, then recover
scheduling from **Shut down cluster**.

The shutdown's helpers run Homestead's image on every host. A host that has
never run it pulls it, and in a power cut the internet is often down: then
the shutdown fails, and the rule says it could not shut the cluster down.

Do not also run NUT's `upsmon` as a secondary on the cluster hosts: it would
power a host off by itself on low battery, under Homestead's drain. This
rests on how NUT's `upsmon` behaves; Homestead does not check for it.

Limits to know:

- The rule runs only while a copy of Homestead leads, which needs the
  cluster's API server. If the API server stops answering, nobody watches the
  UPS.
- It knows only what one NUT server says. The NUT server, and every switch
  between it and the cluster, must be on the UPS too: if the NUT server goes
  down first, the countdown holds and no shutdown starts.
- The time on battery is real time, but the shutdown starts only on a fresh
  battery reading: when the UPS cannot be read at the limit, it starts at the
  first battery reading after it.
- A UPS self-test switches to battery for a short time, and counts as on
  battery: keep the time limit longer than a self-test.
- An old battery may report low battery (`LB`) even on mains. It may not
  last until the limit in a power cut. The card and an alert say when the UPS
  reports low battery on mains. The battery may need replacing.
- A UPS that reports no runtime never meets the runtime limit; only the time
  on battery starts the shutdown. When the UPS reports on mains no more
  runtime than the limit (a battery that recharges after a power cut, or an
  ageing one), the runtime limit is held, with a warning, until a mains
  reading reports more than the limit by a minute or a tenth of it,
  whichever is more, or the limit is saved again.

These rest on how UPSes and NUT usually behave, not on anything Homestead
checks: what a self-test, an old battery and low battery look like.

### Try it without powering anything off

**Practise UPS shutdown** (admins, **Settings → Connections → UPS**) runs the
rule's own code against a made-up power cut, whether the rule is on or off.
Pick what to practise: the time on battery or the runtime limit (when set). In a few seconds of made-up readings it goes
through the same count, the same records (kept apart from the real
countdown) and the real, read-only shutdown review of this cluster, and
stops where the rule would start the shutdown. It then says **The shutdown
would start now**, with the hosts, apps and volumes it would stop, or how
many checks would block it and what they are.

It also reads the UPS once and shows what the rule sees now: on mains or on
battery, the runtime and charge it reports, its status words and its NUT
driver. That is how to check a UPS before relying on the rule: whether it
reports a runtime at all, how much on mains, and whether it reports low
battery on mains.

Admins get the alert a power cut raises, in the bell and as a push, with
titles starting "Practice: ". It is a warning, not critical, so quiet hours
hold its push. It ends with the run, and is not in the Timeline. Other roles
and the alert webhook do not get it. A practice never starts the
shutdown, and never touches the real countdown or its alerts. It runs on the
leading copy of Homestead, one at a time and at most 4 an hour, and refuses
while the UPS is on battery, a countdown runs or a shutdown record exists.
With more than one copy of Homestead, a press may reach a copy that does not
lead: the dialog then says the practice run did not start, and pressing
again in a moment may reach the leading copy.

**Who turns the hosts on again.** The hosts power off and stay off. If the
battery then runs out and mains returns later, hosts set to always power on
after a power loss (a BIOS setting) start by themselves; with "last state",
a host that was powered off stays off. If mains returns after the hosts are
off but before the battery is empty, the hosts never lose power, so they
stay off until something cycles the UPS's power (for example the NUT
primary's `upsmon`, with an outlet off-delay and on-delay) or a person turns
them on. Homestead does not do this. What the BIOS settings do rests on
general knowledge of them, not on anything Homestead checks.

## Starting again

Power the hosts on through their consoles or power buttons. **Homestead comes
back by itself**: just before power was committed, the shutdown left a small
recovery helper (no volumes, tolerating the cordons). It starts with the hosts,
and once every original host is Ready on a new boot it recovers scheduling as
it was before the shutdown, starts again the VMs the shutdown stopped and
Homestead's copies, and removes itself. Homestead then starts on the uncordoned
hosts - a few minutes after the last host is Ready.

If a host stays off, the helper waits for it. To start without it, use
`kubectl uncordon <host>` on a suitable host from a control-plane console so
Homestead can start, then open **Cluster → More → Shut down cluster → Recover
scheduling** once the helper deadline has passed (up to 33 minutes from the
original request). Recovery by hand requires all original hosts to be Ready, all
shutdown helpers to have terminated, and (after a power handoff) every host to
have a new boot ID. If a host stayed on, inspect it and restart it through its
console before recovery. Either way, recovery restores only scheduling that was
allowed before shutdown, and never replays the power request.

Sign-in, password changes and session revocation remain available during shutdown
and recovery. Login attempt limits still persist across restarts; ordinary
workload and Secret edits remain held by the shutdown guard.

Inspect application and storage health. A recovered
job means scheduling was restored, not that physical shutdown was verified.

A failed shutdown that never committed power can be recovered sooner, once its
helpers have all terminated. Recovery never uncordons an unrelated host cordon.
