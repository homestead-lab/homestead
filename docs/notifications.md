# Alerts and PWA notifications

## Acknowledge a known condition

Open **All alerts** from the notification bell, or **Settings → This device →
Review alerts**. Review the condition and choose **Acknowledge**. Acknowledgement
belongs to the signed-in account and persists across its sessions and devices.
Other accounts still see their own unacknowledged alerts. **Undo** restores the
condition to the attention list.

For example, acknowledging 24 reallocated sectors suppresses that known drive
condition. A count of 25, a new pending-sector warning, a higher severity, or a
changed drive serial brings it back. It must persist for 60 seconds before a new
push is generated. The drive's health warning remains visible throughout.
Closing an operating-system notification does not acknowledge its condition.

Acknowledged conditions remain in a collapsed section. The app badge counts all
confirmed, unacknowledged conditions for the account, independently of which
notification categories a device subscribes to. Events such as failed jobs and
new releases are history, not conditions that can be acknowledged.

Acknowledgements store the observed severity and measurements. If a warning
improves but does not clear, its acknowledged baseline remains in force; it must
exceed that baseline or gain a new problem to return. Once a condition clears
for 60 seconds, a later recurrence is a new incident. Removing an account also
removes its acknowledgements. Submitting an acknowledgement from a stale review
returns a conflict so the user can review the current finding.

## Trigger rules

The leader evaluates sources every 20 seconds. Persistent conditions, worsening
and recovery require 60 seconds of observations. While Homestead restarts a host
(a restart or shutdown job, an OS update, a cluster shutdown), the conditions caused only by that
host being away are held, not raised: its Longhorn disks and scheduling, volumes
short of a copy on it, and apps that may only run on hosts that include it. The
Alerts list counts them on one line per host. Once the host is back, one still
present after 15 minutes is raised with the time it started; if the maintenance
runs out, they are raised at once. Maintenance a person declared, and Harvester's
maintenance mode, hold none of them. An unavailable source does not
resolve its conditions or count toward that confirmation period. Missing SMART
readings retain the last warning. Unchanged conditions do not repeat on a timer.
Two pushes are timed, and a person asks for each: the [summary push](#summary-push), and the push that ends
[quiet hours](#quiet-hours).

| Source | Initial condition or event | Worsening |
| --- | --- | --- |
| Host readiness | Kubernetes reports a host not Ready | A recurrence after confirmed recovery |
| Workload readiness | Existing health classifier reports a fault; normal rollout/startup transitions retain their grace period | Higher severity |
| Volume health | Longhorn reports degraded or faulted | Degraded becomes faulted |
| SMART | Configured drive thresholds are reached; defaults remain 1 reallocated (warning), 1 pending and 1 uncorrectable (critical) | Any increased sector or NVMe media-error count, new finding, higher severity, or changed reported drive serial |
| Drive temperature | Configured warning/critical threshold reached | Higher severity or the next 5°C band |
| Drive endurance/spares | Existing rated-life or available-spare rules report a warning | Each further percentage point lost, or higher severity |
| Backup protection | Covered recurring job failed, or configured backup jobs have no usable destination | Recurrence after confirmed recovery |
| Longhorn disk | Longhorn reports a disk not ready | Recurrence after confirmed recovery |
| Longhorn capacity | Existing allocation warning or blocked scheduling. A host with no Longhorn disks, or with new copies turned off by a setting on the host or every disk, is information, not a warning | Scheduling becomes blocked or allocation enters a higher 5-percentage-point band |
| Root filesystem | Host usage reaches 90%; root guard separately reports disabled replica placement | Host usage enters a higher 5-percentage-point band; guard recurrence after recovery |
| Host services | Failed systemd units reported | A newly failed unit |
| Host updates | Security updates, required restart, or automatic restarts without drain reported | Security-update count increases; other conditions recur after recovery |
| Service address | Address has no route | Recurrence after confirmed recovery |
| Homestead tasks | One of Homestead's own background tasks (as Settings > About > Homestead's health names them) is late, or keeps failing: three rounds in a row (two for a task that runs every half hour or less often), for at least 5 minutes. A round a data move holds back is not a failure. Critical for Jobs and Alerts, degraded for the rest; a hung Alerts task cannot raise its own alert, so for it the remedy is the hand-over: a leader whose Alerts or Jobs task has not finished a round for ten of its periods, and at least 5 minutes, hands the leader role to another copy | Recurrence after confirmed recovery |
| UPS on battery | The UPS a NUT server reports has OB (on battery) in `ups.status`; raised at once and pushed as critical. With the UPS shutdown rule on, it says when the cluster shutdown starts ("in about 4 minutes") or what the rule did. A UPS that cannot be read keeps it as it was; a battery reading over 30 seconds old still raises it; removing the UPS ends it as removed | Low battery (`LB`), after the usual 60-second hold |
| UPS not readable | Three reads in a row (about 30 seconds) with no answer, or with neither OL nor OB in `ups.status`; a last reading over 30 seconds old ("UPS readings are late"); or UPS settings that cannot be read | Recurrence after confirmed recovery |
| UPS shutdown started | The UPS shutdown rule started the cluster shutdown; critical, raised at once, so quiet hours never hold it. A fresh mains reading ends it, or the rule turned off; an admin cancelling the shutdown or a shutdown that did not run ends it too (the latter raises **UPS shutdown not started**) | Recurrence after confirmed recovery |
| UPS shutdown blocked | The UPS shutdown rule's limit is reached and the shutdown review is not ready; critical, raised at once. It gives the number of checks that block it, not what they say: an admin sees them on the Cluster page | More checks block it |
| UPS countdown on hold | During a UPS shutdown countdown, no fresh battery reading (three failed reads, or a reading over 30 seconds old), UPS reads that keep failing (two of the last five; it ends after five good reads in a row), or a reading the rule does not go by (OL with OB, a calibration); critical, raised at once. While the UPS cannot be read, the time on battery is still counted | Recurrence after confirmed recovery |
| UPS shutdown rule unreadable | The rule's stored settings are not settings, so it does not run | Recurrence after confirmed recovery |
| UPS shutdown not started | The UPS rule marked its start in this power cut, but no cluster shutdown runs for it: at once when the start failed on this copy; otherwise when, 5 minutes after the mark, no shutdown record of this cut exists, or the shutdown is still in its first step with no progress; or when the shutdown failed or passed its deadline. Critical, raised at once. The rule never tries again: a person shuts the cluster down by hand. A shutdown an admin cancelled is not this alert. A fresh mains reading ends it | Recurrence after confirmed recovery |
| UPS shutdown state unreadable | The record of the UPS rule's shutdown could not be read three looks in a row (about 90 seconds); the rule holds and starts nothing else | Recurrence after confirmed recovery |
| UPS runtime limit held | With the rule on, the UPS reports on mains no more runtime than the rule's runtime limit (a battery that recharges after a power cut, or an ageing one): the runtime trigger is off until a fresh mains reading reports more than the limit by a minute or a tenth of it, whichever is more, or the limit is saved again | Recurrence after confirmed recovery |
| UPS low battery on mains | With the rule on, the UPS reported low battery (`LB`) on a mains reading in the last hour: the battery may need replacing | Recurrence after confirmed recovery |
| UPS shutdown rule failing | With the rule on, its part of the UPS round failed three rounds in a row, so it cannot start the shutdown; Homestead's health gives the kind of error | Recurrence after confirmed recovery |
| UPS shutdown practice | **Practise UPS shutdown** raises what a real countdown would, with titles starting "Practice: " (on battery, and blocked with a count of checks), for admins only: in their bell and as a push to their devices. A warning, not critical, so quiet hours hold its push; raised at once, and ended when the practice run ends (or, if ending fails, at the UPS loop's next round). Other roles, the Timeline and the alert webhook do not get it | Each practice run |
| Shared files not locked | A store on the data volume (alerts, push, history and others) could not lock its file, so other copies of Homestead are not held off its changes; the change is still saved. It names the stores and the error, and ends when each locks again (or after an hour without another failure) | Recurrence after confirmed recovery |
| Failed job | A background operation fails | Once per operation |
| Previous volume | A volume an app was moved off by Restore into app will be deleted within a day (info, under Warnings); a note when it is deleted, or kept because something mounts it again | Clears when it is kept, mounted again or deleted |
| Scheduled job | A CronJob in any namespace: its last run failed (one that runs more than once an hour: no success for 30 minutes), or a run it was due to start has not started 15 minutes after its time (or its own starting deadline, if longer). Paused CronJobs and Longhorn's recurring jobs are not watched here. Runs that could not be read neither raise nor clear it | Recurrence after confirmed recovery |
| Joining host | New Kubernetes registration; subsequently Ready | Once per host identity and stage |
| Host back | A host takes work again and moving containers back would even the hosts out (Settings → Placement → When a host comes back: Suggest or In the update window) | Clears once nothing is worth moving, or a week after the host came back |
| Image update | A new eligible image candidate is discovered | Once per candidate identity |
| Harvester upgrade | New stable release or upgrade start/completion/failure | Once per release or upgrade stage |
| Audit log | `audit.jsonl` on the data volume filled 10 MiB in under an hour (read from the files, so any copy's writes count); clears once a fill is slow again, or a day after the fast one | Recurrence after confirmed recovery |
| Certificate expiry | A TLS Secret, webhook CA, cert-manager Certificate or the API server's certificate expires within 21 days (warning) or 7 days (critical), or has expired; a cert-manager renewal more than a day overdue. One that renews itself (cert-manager, or an operator's short-lived CA such as KubeVirt's and CDI's) alerts only once it has expired. Checked about hourly on the leader; a source that could not be read keeps its alerts | Inside 7 days, inside a day, expired |
| API key expiry | Homestead API keys made to last over 30 days expire within 21 days: one alert for all of them, with no key names or owners | Inside 7 days, inside a day |
| Alert checks | One or more of the checks above raised an error on every look for 10 minutes (a fault, or a permission missing after an upgrade): one warning, "Homestead cannot check some alerts", names them; their own alerts keep their last known state. Each failing check is also logged, the first time and then at most hourly. A component that is not installed (no Longhorn, say) is not a failure | Clears when every check reads again |

SMART findings for the same drive are combined, retaining every reason and the
highest severity. Drive identity uses its reported serial when available; without
a serial the host/device path is the available identity. Ordinary message-text
changes are not worsening signals. Numeric bands avoid temperature and capacity
notifications for every small fluctuation.

The first successful observation seeds existing **events** silently, avoiding
historical job/release floods. Existing **conditions** are still confirmed and
raised. The next eligible cluster update is an exception. Homestead announces
it on the first successful check and remembers the destination across restarts.
Each cluster checks its own **Validated only** or **Latest stable** strategy
every 12 hours. The notification opens **Settings → Updates** for review.
**Custom** has no automatic destination. Image checks run separately twice a day.

Host security fixes share one line in the bell, even when there
is no new cluster version. Every six hours Homestead reads each ready host’s
local package information. Open the line to review **Host updates**. Each
host also keeps its individual alert under **All alerts**.
An unchanged count stays quiet. A sustained increase can raise a new warning.
Validated only excludes held kernel packages from this count.
Health suggestions (such as two-member quorum or missing backup coverage) remain
read-only guidance; this change does not turn every suggestion into a push.

## Categories and destinations

Critical conditions, warnings, failed jobs and joining hosts are enabled by
default. Updates remain opt-in, per device. Critical raises and worsening request
high push urgency and interaction; operating systems control actual presentation.
Recovery notifications are silent and do not request interaction.

Notifications name the resource, state the observed problem, and point to a
relevant review screen: hosts/drives → Nodes, volumes/capacity → Volumes,
backup protection → Data protection, service addresses → Networking, image and
host updates → Settings / Updates, Harvester upgrade → Cluster, the audit log
filling fast → Settings / About, scheduled jobs → Schedules. Failed jobs keep
their operation destination. They never claim that replicas guarantee availability
or that disappearance of a warning proves a repair was performed.

## Delivery and wording

Notification titles are bounded to 100 characters and bodies to 240, with full
context in the app. More than three pending notifications become one summary,
critical conditions first. Pending history is coalesced to each condition's
latest outcome so an obsolete failure is not displayed after its recovery.

New workers confirm the delivery cursor only after the browser accepts all
notifications for display. A display failure leaves the cursor available for a
later delivery. This is at-least-once delivery: it does not promise automatic
retry or that a person read the notification. Installed older workers retain the
previous cursor protocol during upgrades.

A session failure asks the user to sign in. A connectivity failure says details
are unavailable; neither invents a cluster incident. Recovery wording describes
what is no longer reported, rather than claiming that a host restarted, a drive
was repaired, or an update was installed without evidence.

## Summary push

Push says when something starts, so a quiet week sends nothing. Each person
can ask for a summary as well: **Settings → Personal → Summary push**, Off (the
default), Daily, or Weekly on a chosen day, at a chosen hour of their time
zone (the browser's, unless they pick another). It is sent on a timer. Quiet
hours do not hold it.

At that hour the leader sends one push to each of that person's devices with
notifications on, whatever categories the device has chosen. It counts what the
Timeline recorded since the last summary, by kind, for that person's role (the
audit log only for admins): "Past day: 3 changes, 1 restart, nothing failed",
or "Past week: nothing happened". Tapping it opens the Timeline from where the
summary starts. It adds no record of its own. A source that could not be read
is named in it ("App restarts could not be read."), never counted as nothing,
and "nothing failed" is only said when every source was read. "Failed" counts
failed jobs and requests; alerts are counted as alerts. Each summary starts
where the last one ended, so nothing is counted twice. A summary is kept out
of the bell's list, the Timeline and the alert webhook, and the alert log
keeps only each person's latest one, so summaries never push alerts out of it.
Removing an account removes its setting.

It is sent once. The setting and the last time sent are kept per person in
`timeline-summary.json` on Homestead's data volume. The leader marks the
summary sent before it pushes, so a restart or another copy taking the lead
never sends it twice; a copy that stops between the two loses that one
summary instead. Times missed while Homestead was down send one late summary,
covering everything since the last, never one for each. Turning it on, or
changing it, starts from the next time, not at once. The hour follows the
person's time zone through daylight saving changes: an hour the clocks skip or
repeat still sends once that day. A person with no device set up for
notifications is sent nothing, and the card says so.

## Quiet hours

Each person can set quiet hours: a start and an end time, the days, and a time
zone (the browser's, unless another is chosen), under **Settings → Personal →
Quiet hours**. Hours that run past midnight belong to the day they start. During
them, pushes for alerts that are not critical wait. A critical alert, raised or
worse than before, still pushes at once, whatever its kind; its clear waits. An
AI agent request also waits, so it can expire unseen after 30 minutes. Only
kinds that one of the person's devices asks for wait and are counted.

Quiet hours hold from the moment they are saved, also when saved during their
own hours: alerts recorded before that were pushed as usual and are not held.
Saving the same setting again changes nothing. One rule decides what waits: a
line of the alert log waits when it is not critical (raised or worse), not a
person's own line (a test, a summary, the end of quiet hours), recorded after
quiet hours were turned on and before that night's end push, stamped in the
night (or up to five seconds before it starts), and of a kind one of the
person's devices asks for. That covers lines that come from no alert look too
(an OS update held, a log alert, a deleted log alert's clear). The leader
records every such line at each look, before anything is pushed, and once more
when the night ends, so a line from its last seconds is counted too. A device
asking what is new, on any copy of Homestead running this version, is never
handed a line the rule keeps, even one recorded since the last look. A critical alert takes earlier
lines of its own condition out of what is counted: it has been told already.

When quiet hours end, the leader sends one push to each of that person's
devices that asks for a kind of alert that was held, within about 20 seconds of
the end, from a round of its own: an alert look waits at most two seconds for
the file's lock, and only while both need `quiet-hours.json` at once; the look's
own write of the file comes on top of that. "3 alerts held during
quiet hours · 1 cleared", with the latest titles, newest first. Tapping it
opens the Timeline from the first alert held. A condition counts once, and one acknowledged before
the end is left out. Nothing held, nothing sent. A device woken during quiet
hours by a critical alert is shown that alert, if it is still open when the
device asks, and nothing held; one that asks only after the alert has cleared
is shown nothing, and the clear is counted in the end push. Afterwards a device
is never shown the held alerts one by one, and a device that asks for none of
the kinds held is not handed the end push either. Changing or turning
off quiet hours ends the night at that moment: what it holds, also a line no
look could record yet, is sent in one push within about 20 seconds, and the
hours go on under the new setting from the change. Each line held belongs to
its night, so a night that ends is sent for at the next quiet hours round,
within about 20 seconds, however short the gap before the next night.

Only the push waits. The bell, the app badge, the Timeline, the alert log, the
alert webhook, the summary push and a device's test push are unchanged. The
setting and what waits are kept per person in `quiet-hours.json` on
Homestead's data volume, so a restart or a leader change sends nothing early
and loses nothing held. As with the summary, the leader marks the push sent
before it pushes: a copy that stops between the two, or a push service that
refuses that push, loses that one push, and it is never sent twice.

When a look cannot record what waits, a later look holds and counts it. An
alert can then be told twice, once at night and once in the morning, never not
at all. While `quiet-hours.json` cannot be written (a read-only volume,
Homestead's data being moved) or another copy keeps it busy for more than two
seconds, critical alerts push as always, other alerts are not pushed, and the
"Quiet hours" check on Homestead's health can show failing. Once the
file can be written again, the next look holds everything from that night and
sends the end push, even after quiet hours ended. If that is only during the
next night, that push comes then, and the new night waits as usual. While the
file cannot be read, alerts push as they would without quiet hours, and asking
for the setting answers that it could not be read. While the alert log cannot
be read, turning quiet hours on or changing them is refused: "Quiet hours were
not saved: the alert log could not be read. Try again in a minute." Turning
them off works even while the alert log cannot be read; what they held is sent
once it can be read again. Turning them off is still refused while
`quiet-hours.json` itself cannot be read or written.
A person whose entry in the file is not as Homestead writes it gets every push
as without quiet hours, and the setting reads as off until it is saved again;
nobody else is affected.

What a look can still find is bounded. It goes back through the nights of the
last seven days, and only through the alert log's last 300 lines: a line that
left the log before any look recorded it is neither counted nor shown one by
one. Each condition held is kept once, by its latest line, so a condition that
changes all night never pushes another out of the count; at most the 300 most
recently changed conditions are counted. When the alert log
starts again (its file lost, so its numbers restart), the nights recorded
before match no new line and alerts push as without quiet hours until the next
look, which starts quiet hours afresh from there.

Start and end follow the time zone through daylight saving changes: a time the
clocks skip is the moment they change, a time they repeat is its first
occurrence, so a night ends once. A line stamped up to five seconds before the
start still waits, for a copy whose clock is a little behind the leader's. A
line stamped in the night but recorded after that night's end push was claimed
(a copy whose clock is behind, near the end) is pushed on its own instead of
counted. A time zone the server no longer knows counts as not quiet; what was
held for a night is still sent when that night was to end. Removing an account
removes its setting; if the file cannot be read at that moment, the account is
still removed and its account history says the setting was left. The leader
drops such a setting once one of its nights ends, so a new account of the same name
starts with none.

**Upgrade and rollback.** During a rolling update, a copy of an older version
ignores `quiet-hours.json`: until every copy is updated, an older copy can hand
a device an alert that waits, or a device can be woken with nothing to show.
After a rollback to an older version, the end-of-quiet-hours lines left in the
alert log show to every viewer until newer lines push them out. A later upgrade
sends one late end push for the nights of the last seven days.

## Outage webhooks

Push notifications reach the browsers and phones that subscribed. An app or VM
can also call a webhook of your own when it goes down, comes back, is restarted
or runs out of restarts, and when an automatic update of it finishes or is
rolled back: **Monitoring → the app or VM → When it is down → Call a webhook**.

**Format** says how the call is written:

| Format | What is sent | Address |
| --- | --- | --- |
| Generic JSON (the default) | A POST of JSON: `event`, `kind`, `namespace`, `name`, `state`, `since`, `error`, `detail`, `at`, and the sentence as `text`, `content` and `message`, which Slack, Discord and Home Assistant show as it is | The service's webhook address |
| ntfy | The sentence as the message, with `Title: Homestead`, `Priority` high when it goes down or runs out of restarts and default otherwise, and a tag | The topic, such as `https://ntfy.example.com/homestead`; an access token as `?auth=` |
| Gotify | JSON `title` (Homestead), `message` (the sentence) and `priority` (8 when it goes down or runs out of restarts, 5 otherwise) | `https://gotify.example.com/message?token=` and the application's token |

**What stays hidden.** Tokens can sit anywhere after the host: a password
before it, the path (an ntfy topic, a Slack, Discord, Telegram or Home
Assistant token), the query (`?token=`, `?auth=`) or the fragment. So once
saved, the address is only ever shown as its scheme, host and port, with the
rest as `(hidden)` - in the dialog, the app and VM lists, the Resources page,
errors and the record of the last call. Save or test the address as shown and
the kept address is used, but only while the scheme, host and port are
unchanged: change any of them and type the whole address again.

The whole address is kept in a Secret in the app's or VM's namespace,
`homestead-outage-app-<app>` (`homestead-outage-vm-<vm>` for a VM), not on the app
or VM itself, so someone who can read Deployments or VMs in Kubernetes - a
viewer on the Resources page too - never sees a token. The
`homestead.io/outage-actions` annotation keeps only the scheme, host and port,
and the Secret's name. An address with nothing after its host has nothing to
hide and stays on the annotation. Homestead reads the Secret only when it made
it for that webhook, and only while its scheme, host and port match the
annotation's; it is deleted with the app or VM. When the app or VM is deleted
outside Homestead, the leader deletes its Secret once it has been missing
for an hour, with no job on it (each delete is in the pod log and the audit
log). A webhook saved before this
release is moved into its Secret by Homestead after its next monitoring
round, and on its next save. An admin can **Reveal** the Secret on the
Resources page.

**Where a webhook may go.** Homestead looks up every address the host name
resolves to, checks them all, and calls them in turn until one answers - a
host with an IPv6 and an IPv4 address still gets the call when one of them
cannot be reached. All the tries share the ten-second limit, and an address
that answered is never called again for the same message. It never calls this host
(loopback), link-local or cloud metadata addresses. An IPv6 address that
carries an IPv4 one (NAT64, 6to4) is checked as the IPv4 address inside. A LAN or cluster address
(the RFC 1918 private ranges, 100.64.x, IPv6 unique local) - a self-hosted
ntfy or Gotify, say - needs an admin to tick **Allow a LAN address** for that
webhook. An operator can still change the rest of the dialog and keeps the
admin's allowance while the address stays the same; a new LAN address needs an
admin again. No webhook follows a redirect.

**Webhooks saved before this release** keep working. Before, a webhook could
reach a LAN address without anyone allowing it, so once, after the upgrade,
the leading copy of Homestead ticks **Allow a LAN address** for each webhook
saved the old way whose address resolves to a LAN or cluster address. That
covers ones saved from the dialog and by an AI agent alike. It grants only
the LAN: an address a webhook never reaches (loopback, link-local, cloud
metadata and the rest above) stays refused, and a public one is left as it
is. It works only from complete lists of apps and VMs: if either cannot be
read, it waits for the next round.

A name that does not resolve, or an allowance that cannot be saved, is tried
again every five minutes for a day after the first try. After that Homestead
stops and raises a warning for each webhook it left: **The outage webhook for
_app_ needs Allow a LAN address**. One whose address resolves both to the LAN
and to an address never reached gets **The outage webhook for _app_ needs a
new address** instead, since the allowance would not make it reachable. The
warning clears once an admin ticks Allow a LAN address or the webhook is
saved again. What was done, and when it first tried, is kept in the
ConfigMap `homestead-outage-carry`, in Homestead's namespace next to its settings, so a restart or
another copy taking the lead never runs it again.

Known limits of the carry-over:

- It runs once. A webhook in the old shape that arrives after it finished,
  say on an app moved or imported from a cluster on an older release, or an
  annotation that GitOps applies again, gets neither the allowance nor a
  warning. Open its Monitoring dialog and save it (an admin ticks Allow a LAN
  address if it needs one).
- GitOps that manages the `homestead.io/outage-actions` annotation can undo
  the `lan` it set; put `"lan":true` in the annotation kept in git.
- GitOps that keeps a whole webhook address, token and all, in that
  annotation puts it back after Homestead moves it into its Secret, and
  Homestead moves it again each time. Keep the annotation in git as Homestead
  writes it (the address up to its host, then `/(hidden)`, and `"secret"`)
  and the Secret wherever your other secrets live.
- A webhook whose name does not resolve when it is saved is saved as it is:
  it is checked again at each call, and a LAN address is then refused
  without the allowance. Saving it clears the warning above, so tick Allow a
  LAN address when it points at the LAN.

**Send a test** sends one call now, in the format chosen in the dialog, and
says how the service answered. Only an admin can send one, because it makes a
request from inside the cluster to the address typed; it may reach a LAN
address, and at most five a minute go out.

## Alert webhook

Alerts - a host not ready, a drive failing, a backup that failed, an app out
of restarts, and the rest above - can also go to one webhook of your own, such
as ntfy or Gotify: **Settings → Connections → Alert webhook** (admins only).
It is off until set, so nothing changes for anyone who does not set it.

Each alert is sent once, as it is raised, worsens or clears, under the same
trigger rules as push: an unchanged condition is not sent again. Unlike push,
it has no categories to choose and no acknowledgement: an alert someone
acknowledged in Homestead is still sent. **Send** chooses the alerts: critical
only, warnings and critical (the default), or everything, information too.
An alert that was sent is always followed by its clear, even if it eased below
that level first. Device tests are never sent. When more than 10 alerts arrive
at once, the first 10 are sent and one more call says how many were left out.
Calls go out one after another, in order, with `User-Agent: Homestead alerts`.

A call that does not go through (no answer, a timeout, a server error, a rate
limit, or an address or token the service does not take yet: 401, 403, 404)
is tried again on later rounds, at 1, 2, 4 and 8 minutes and then every 10,
for up to an hour after its alert was raised; at most 50 calls wait, and when
more pile up the oldest are dropped first. Newer alerts wait behind them, so
the order holds. Turning the webhook off, on again or to a new address starts
afresh: calls that waited for the one before are dropped, never sent to the
new address. A call the service refuses for what it is (400, 405, 411,
413, 414, 415 or 422) is dropped at once. Dropped calls are counted on the
card's last-call line, each with its reason: refused, not sent within an hour,
or more than 50 waiting. An alert counts as sent only once its call went
through, so a clear follows only an alert the service has; an alert that
clears while its own call is still waiting sends neither. Delivery is at
least once: a call that timed out after the service took it is sent again,
and so can a call in flight while another copy of Homestead becomes the
leader. Generic JSON carries `key` and `at`, so a receiver can drop repeats.
While calls have been tried and failed for 10 minutes, the bell says **The
alert webhook is not taking alerts**, with the last error and how many wait;
that alert is never sent to the webhook itself, and it clears at the next
call that goes through, once nothing is left to try, or when the webhook is
turned off.

| Format | What is sent |
| --- | --- |
| Generic JSON (the default) | A POST of JSON: `event` (`alert`), `phase` (raised, worsened or resolved), `severity`, `category`, `key`, `title`, `body`, `href`, `at`, and `title: body` as `text`, `content` and `message` |
| ntfy | The alert's body as the message (its title when it has none), its title as `Title`, `Priority` high for a critical alert, default for a warning or a cleared alert and low for information, and a tag |
| Gotify | JSON `title`, `message` and `priority` (8 critical, 5 a warning or a cleared alert, 2 information) |

The address works as an outage webhook's does (above): it is shown only up to
its host once saved, it never reaches this host, link-local or metadata
addresses, a LAN address needs **Allow a LAN address**, and no redirect is
followed. It is checked again at every call. **Send a test** shares the outage
webhooks' limit of five a minute. The setting is kept in `alert-webhook.json`
on Homestead's data volume, readable only by Homestead, and the last call's
result shows on the card.
