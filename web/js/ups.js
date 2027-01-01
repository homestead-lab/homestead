/* The UPS (homestead_ups.py): one UPS read from a NUT server. A card on the
   Cluster page once one is set up, and a card in Settings > Connections that
   sets it up. Homestead only reads the UPS; it sends it no commands. */

const UPS_STATES = {
  off: ["not set up", "neutral"], starting: ["waiting for a reading", "neutral"], standby: ["waiting for a reading", "neutral"],
  mains: ["on mains", "ok"], battery: ["on battery", "bad"], "no-status": ["no power state", "warn"],
  unreachable: ["not reachable", "warn"], unread: ["settings unreadable", "warn"],
};
/* [chip words, tone]. A state this page does not know is never shown as fine. */
function upsStateWords(status) {
  // A late battery reading is still a power cut; a late mains reading proves nothing.
  if (status?.stale && status.state !== "battery") return ["reading is old", "warn"];
  return UPS_STATES[status?.state] || UPS_STATES.starting;
}
window.upsStateWords = upsStateWords;

/* host:port, with an IPv6 address in brackets so its port stands apart. */
const upsWhere = (host, port) => String(host).includes(":") ? `[${host}]:${port}` : `${host}:${port}`;
const UPS_UNKNOWN = '<span class="tip unchecked-tip" tabindex="0" role="img" aria-label="The UPS reports no usable value: none, or one out of range" data-tip="The UPS reports no usable value: none, or one out of range">?</span>';
const upsValue = (value, show) => typeof value === "number" && isFinite(value) ? esc(show(value)) : UPS_UNKNOWN;
const upsRuntime = seconds => seconds < 60 ? "Under 1 min" : `About ${Math.round(seconds / 60)} min`;
/* " · driver X" when the reading names its NUT driver; NUT's test driver is said to be one. */
const upsDriver = s => !s?.driver ? ""
  : ` · driver ${esc(s.driver)}${s.driver === "dummy-ups" ? ", a test driver, not a real UPS" : ""}`;

/* The shutdown rule's part of the card (homestead_ups_rule.py), from the
   leader's view of it in status.rule; "" when the rule is off. The local clock
   time is an estimate made here: the server keeps seconds left, not a time. */
const UPS_SHOW_PROGRESS = () => UI.button("Show progress", "clusterShutdown()", { attrs: 'data-need="admin"' });
function upsRuleNotice(s, now) {
  const r = s.rule || {};
  if (!r.on) return "";
  const cancel = UI.button("Cancel UPS shutdown", "upsCancel()", { kind: "danger", attrs: 'data-need="admin"' });
  if (r.hold === "unstarted") {
    // A start was marked, but no shutdown runs for it: never retried, so a person acts.
    return UI.callout("bad", "The UPS rule could not shut the cluster down",
      "The UPS rule could not shut the cluster down in this power cut. Shut it down by hand.",
      { actions: UI.button("Shut down cluster", "clusterShutdown()", { kind: "danger", attrs: 'data-need="admin"' }) });
  }
  if (r.phase === "started" || r.hold === "started") {
    return UI.callout("bad", "The cluster is shutting down", "Started by the UPS rule.", { actions: UPS_SHOW_PROGRESS() });
  }
  if (r.hold === "journal" && !r.countdown) {
    // The mark's shutdown cannot be looked at: held as it is, never started again.
    return UI.callout("bad", "The UPS shutdown's state cannot be read",
      "The cluster shutdown's record could not be read. Homestead looks again every 30 seconds and starts no other shutdown.",
      { actions: UPS_SHOW_PROGRESS() });
  }
  if (r.hold === "running") {
    return UI.callout("bad", "The cluster runs on battery", "A cluster shutdown is already running.", { actions: UPS_SHOW_PROGRESS() });
  }
  if (r.hold === "cancelled") {
    return UI.callout("bad", "The cluster runs on battery",
      `${esc(String(r.reason || "The UPS shutdown is cancelled for this power cut").replace(/\.$/, ""))}. It counts again after three fresh mains readings in a row.`);
  }
  if (r.hold === "blocked") {
    // A count only: viewers read this status. Check shutdown (admins) shows what blocks it.
    const n = Math.max(1, +r.blocker_count || 0);
    return UI.callout("bad", "The UPS shutdown cannot start",
      `The cluster shutdown is blocked by ${n === 1 ? "1 check" : `${esc(n)} checks`}. Homestead checks again every 30 seconds and never forces the shutdown.`,
      { actions: UI.button("Check shutdown", "clusterShutdown()", { attrs: 'data-need="admin"' }) + cancel });
  }
  if (r.hold === "disk") {
    return UI.callout("bad", "The cluster runs on battery",
      "A disk is being changed. The cluster shutdown starts when that ends, and after 2 minutes at the latest.", { actions: cancel });
  }
  if (r.hold === "changed") {
    return UI.callout("bad", "The cluster runs on battery", "The plan changed. Homestead reviews it again in 30 seconds.",
      { actions: cancel });
  }
  if (r.countdown && (r.phase === "held" || s.stale)) {
    const why = s.stale ? "The last UPS reading is late" : String(r.reason || "The UPS cannot be read").replace(/\.$/, "");
    // Silence is still time on battery (homestead_ups_rule.decide); OL OB and CAL pause the count.
    if (s.stale || r.hold === "silent") {
      return UI.callout("bad", "The UPS cannot be read during the countdown",
        `${esc(why)}. The time on battery is still counted. The shutdown starts only on a fresh battery reading.`, { actions: cancel });
    }
    return UI.callout("bad", "The UPS shutdown countdown is on hold",
      `${esc(why)}. Nothing starts without a fresh battery reading.`, { actions: cancel });
  }
  if (s.state === "battery" && r.phase === "counting" && typeof r.left === "number") {
    const at = (s.read_at || now) + r.left;
    return UI.callout("bad", "The cluster runs on battery",
      `The cluster shutdown starts at about ${esc(fmtClock(at))} unless power returns.${r.reads_failing ? " UPS reads keep failing." : ""}`,
      { actions: cancel });
  }
  return "";
}

/* The rule's warnings that hold while on mains too (homestead_ups_rule.facts
   raises them as alerts): a runtime limit the UPS does not meet on mains now, and low
   battery reported on mains. Fixed words, the same as the alerts'. */
function upsRuleWarnings(r) {
  if (!r?.on) return "";
  return (r.runtime_held ? '<p class="dim small">On mains, the UPS reported less runtime than the runtime limit. This happens while the battery recharges after a power cut, or with an ageing battery. The runtime trigger is off until the UPS reports clearly more than the limit on mains.</p>' : "") +
    (r.lb_on_mains ? '<p class="dim small">The UPS reports low battery while on mains. The battery may need replacing.</p>' : "");
}

function upsNotice(s, now) {
  const rule = upsRuleNotice(s, now);
  if (rule) return rule;
  if (s.state === "battery") {
    const late = s.stale ? ` The last reading is ${Math.round(now - (s.read_at || 0))} seconds old.` : "";
    // With the rule on and nothing above to say, the rule is waiting for its next reading.
    const by = s.rule?.on ? "The UPS rule waits for the next reading." : "Homestead does not shut the cluster down by itself.";
    return UI.callout("bad", "The cluster runs on battery",
      `On battery since ${esc(fmtClock(s.battery_since))}. ${by}${late}`,
      { actions: UI.button("Shut down cluster", "clusterShutdown()", { kind: "danger", attrs: 'data-need="admin"' }) });
  }
  if (s.stale) {
    return UI.callout("warn", "The last UPS reading is old",
      "No reading came in time. Homestead treats the power state as unknown until the next reading.");
  }
  if (s.state === "unreachable") {
    return UI.callout("warn", "The UPS could not be read",
      `${esc(s.error || "")} Homestead cannot tell whether the cluster runs on mains or on battery.`);
  }
  if (s.state === "no-status") {
    return UI.callout("warn", "The UPS reports no power state",
      "The NUT server answered without OL or OB in ups.status. Homestead treats the power state as unknown.");
  }
  if (s.state === "unread") return UI.callout("warn", "The UPS settings could not be read", esc(s.error || ""));
  return "";
}

/* The Cluster page's card: "" until a UPS is set up, so a cluster without one
   keeps the page as it is. Values are shown only from a reading with a power
   state; after silence only when it was last read. */
function upsClusterCardHtml(report, now = Date.now() / 1000) {
  if (!report?.configured) return "";
  const s = report.status || {}, [label, tone] = upsStateWords(s);
  const powered = s.state === "battery" || (s.state === "mains" && !s.stale);
  const last = s.read_at ? ["Last read", esc(fmtAgo(Math.max(1, now - s.read_at))), "clock"] : null;
  const facts = powered ? UI.facts([
    ["Charge", upsValue(s.charge, v => `${Math.round(v)}%`), "power"],
    ["Runtime left", upsValue(s.runtime, upsRuntime), "clock"],
    ["Load", upsValue(s.load, v => `${Math.round(v)}%`), "pulse"],
    s.state === "battery" && s.battery_since ? ["On battery since", esc(fmtClock(s.battery_since)), "clock"] : null,
    last,
    s.flags?.length ? ["Status words", esc(s.flags.join(" ")), "chip"] : null,
    s.model ? ["Model", esc(s.model), "chip"] : null]) : last ? UI.facts([last]) : "";
  const shared = s.shared_age ? `<p class="dim small">Shared by the leading copy ${esc(fmtAgo(s.shared_age))}.</p>` : "";
  const waiting = !powered && !s.stale && !["unreachable", "no-status", "unread"].includes(s.state)
    ? '<p class="dim small">Waiting for the first reading.</p>' : "";
  // The rule's runtime limit needs a runtime; a UPS without one would turn it off unsaid.
  const noRuntime = s.rule?.on && s.rule.no_runtime
    ? '<p class="dim small">The UPS reports no runtime, so the runtime limit of the UPS rule cannot start the shutdown.</p>' : "";
  return `<section class="card flat cluster-wide">${UI.moduleHeader("UPS power", report.host ? `${esc(report.ups)} on ${esc(report.host)}${upsDriver(s)}` : "", UI.chip(label, tone))}
    ${upsNotice(s, now)}${shared}${waiting}${noRuntime}${upsRuleWarnings(s.rule)}${facts}</section>`;
}
window.upsClusterCardHtml = upsClusterCardHtml;

async function upsClusterPaint() {
  let report;
  try { report = await api("/api/ups"); } catch (e) { return; }   // keeps what it last drew
  STATE.data.ups = report;
  STATE.data.upsHtml = upsClusterCardHtml(report);
  const box = $("#clusterUps");
  if (box) box.innerHTML = STATE.data.upsHtml;
  if (window.applyRole) applyRole();
}
window.upsClusterPaint = upsClusterPaint;

/* Settings > Connections. */
function upsSettingsCardHtml(report, now = Date.now() / 1000) {
  const s = report.status || {};
  const head = UI.moduleHeader("UPS", "Reads the power state of one UPS from a NUT server. Homestead sends the UPS no commands.", "");
  if (!report.configured) {
    return head + serviceRow("No UPS", UI.chip("not set up", "neutral"),
      "Optional. Shows the UPS on the Cluster page and raises an alert when it runs on battery.",
      actionBar([{ label: "Connect UPS", run: "upsConfigure()", need: "admin", pri: true }]));
  }
  const [label, tone] = upsStateWords(s);
  const detail = ["unreachable", "no-status", "unread"].includes(s.state) && s.error ? esc(s.error)
    : s.read_at ? `Last read ${esc(fmtAgo(Math.max(1, now - s.read_at)))}${upsDriver(s)}` : "Waiting for the first reading.";
  return head + serviceRow(report.host ? `${esc(report.ups)} on ${esc(upsWhere(report.host, report.port))}` : "UPS settings", UI.chip(label, tone), detail,
    actionBar([{ label: "Edit settings", run: "upsConfigure()", need: "admin" },
      { label: "Remove UPS", run: "upsRemove()", need: "admin", danger: true }]));
}
window.upsSettingsCardHtml = upsSettingsCardHtml;

async function upsSettingsPaint() {
  const host = $("#upsCard");
  if (!host) return;
  let report, rule;
  try { report = await api("/api/ups"); } catch (e) { host.innerHTML = UI.callout("bad", "The UPS settings could not be read", esc(e.message)); return; }
  // A read that failed now is not settings that cannot be read: the row says which.
  try { rule = await api("/api/ups/rule"); } catch (e) { rule = { failed: true }; }
  STATE.data.ups = report;
  STATE.data.upsRule = rule;
  host.innerHTML = upsSettingsCardHtml(report) + upsRuleRowHtml(report, rule);
}

/* The shutdown rule's row under the UPS: "" until a UPS is set up. */
const upsRuleWords = r => r.runtime_below_minutes
  ? `After ${r.after_minutes} minutes on battery, or below ${r.runtime_below_minutes} minutes of runtime.`
  : `After ${r.after_minutes} minutes on battery.`;
/* What a person consents to that the turn-on dialog has no room for: always
   shown on the row, whether the rule is on or off. */
const UPS_RULE_LIMITS = " Power coming back does not stop a started shutdown. It works only while Homestead runs and reaches the cluster and the NUT server. A UPS self-test counts as on battery.";
function upsRuleRowHtml(report, rule) {
  if (!report?.configured) return "";
  const r = rule || {}, name = "Cluster shutdown on battery";
  // A practice run works whether the rule is on or off: it never shuts anything down.
  const practise = { label: "Practise UPS shutdown", run: "upsPractiseOpen()", need: "admin" };
  if (r.failed) {
    return serviceRow(name, UI.chip("not read", "warn"), "The rule's settings could not be read now. Refresh the page to try again.", "");
  }
  if (r.unreadable) {
    return serviceRow(name, UI.chip("settings unreadable", "warn"), "The rule's settings could not be read, so it does not run. Saving the rule repairs them.",
      actionBar([{ label: "Edit rule", run: "upsRuleOpen()", need: "admin" }]));
  }
  if (!r.on) {
    return serviceRow(name, UI.chip("off", "neutral"), "Optional. Runs the cluster shutdown by itself in a power cut." + UPS_RULE_LIMITS,
      actionBar([{ label: "Turn on", run: "upsRuleOpen()", need: "admin", pri: true }, practise]));
  }
  const runtime = r.runtime_below_minutes && report.status?.rule?.no_runtime ? " The UPS reports no runtime, so the runtime limit cannot apply." : "";
  return serviceRow(name, UI.chip("on", "ok"), esc(upsRuleWords(r)) + runtime + UPS_RULE_LIMITS + upsRuleWarnings(report.status?.rule),
    actionBar([{ label: "Edit rule", run: "upsRuleOpen()", need: "admin" }, { label: "Turn off", run: "upsRuleOff()", need: "admin" }, practise]));
}
window.upsRuleRowHtml = upsRuleRowHtml;

/* What the rule would see of the UPS now: its runtime on mains (a runtime
   limit must stay below it, homestead_ups_rule._check_runtime_limit), or
   null when it reports none; its status words; and its NUT driver. */
const upsRuntimeNow = s => typeof s?.runtime === "number" && isFinite(s.runtime) && s.runtime > 0 ? s.runtime : null;
const upsDriverFact = s => s?.driver
  ? ["UPS driver", `${esc(s.driver)}${s.driver === "dummy-ups" ? ", a test driver, not a real UPS" : ""}`] : null;
const upsFlagsFact = s => ["Status words", s?.flags?.length ? esc(s.flags.join(" ")) : "none"];
/* A time limit the battery may not reach (homestead_ups_rule._time_limit_warning, the
   same words): only against a fresh mains reading, whose runtime is a full battery's. */
const upsMinutes = n => n === 1 ? "1 minute" : `${n} minutes`;
function upsTimeLimitWarning(s, minutes) {
  const runtime = s?.state === "mains" && !s.stale ? upsRuntimeNow(s) : null;
  if (runtime === null || !(minutes * 60 >= runtime)) return "";
  return `The battery may run out before the time limit. The UPS reports about ${upsMinutes(Math.max(1, Math.round(runtime / 60)))} of runtime on mains, and the limit is ${upsMinutes(minutes)} on battery.`;
}
window.upsTimeLimitWarning = upsTimeLimitWarning;
const upsAfterNote = (s, minutes) => { const w = upsTimeLimitWarning(s, minutes); return w ? `<p class="dim small">${esc(w)}</p>` : ""; };
window.upsAfterNoteRefresh = () => {
  const box = $("#ups_after_note");
  if (box) box.innerHTML = upsAfterNote(STATE.data.ups?.status || {}, +($("#ups_after")?.value || 0));
};
/* Turn on or edit: what the shutdown does, the plan it would run now (as the
   Shut down cluster review reads it), what the UPS reports now and the limits.
   Each paragraph's first sentence is what a person consents to; the rest
   (shown on a tap) is the detail. Turning on asks for the tick. */
window.upsRuleOpen = async () => {
  const r = STATE.data.upsRule || {}, on = !!r.on && !r.unreadable;
  const s = STATE.data.ups?.status || {}, runtime = upsRuntimeNow(s);
  // No runtime reported now: a saved limit stays as saved, never turned off unsaid.
  const kept = runtime === null && r.runtime_below_minutes > 0 ? r.runtime_below_minutes : null;
  let plan;
  try { plan = await api("/api/cluster/shutdown/plan"); } catch (e) { toast(e.message, "bad"); return; }
  const blockers = plan.blockers || [], n = blockers.length;
  modal(on ? "Edit UPS shutdown" : "Turn on UPS shutdown",
    UI.lead("In a power cut the whole cluster goes offline: apps stop and the hosts stay off until turned on.") +
    (plan.ready
      ? UI.callout("warn", "Power coming back does not stop a started shutdown", "It runs to its end.")
      : UI.callout("bad", n === 1 ? "One thing blocks the shutdown now" : `${n} things block the shutdown now`,
        `<ul class="ui-list">${blockers.map(b => `<li>${esc(b)}</li>`).join("")}</ul>`)) +
    UI.facts([["Hosts", esc((plan.nodes || []).length)], ["Apps", esc(plan.pods ?? 0)], ["Volumes", esc(plan.volumes ?? 0)],
      upsFlagsFact(s), ["Runtime now", runtime === null ? "not reported" : esc(upsRuntime(runtime))], upsDriverFact(s),
      kept === null ? null : ["Below minutes of runtime", esc(kept)]]) +
    UI.fields(
      UI.field("Minutes on battery", `<input id="ups_after" type="number" min="1" max="120" value="${esc(r.after_minutes ?? 5)}" oninput="upsAfterNoteRefresh()">`),
      runtime === null ? "" : UI.field("Below minutes of runtime", `<input id="ups_runtime" type="number" min="0" max="120" value="${esc(r.runtime_below_minutes ?? 0)}">`,
        { tipHtml: ` ${tip("0 turns this limit off. Set it below the runtime the UPS reports now.")}` })) +
    (runtime === null ? `<p class="dim small">${kept === null ? "The UPS reports no runtime, so a runtime limit cannot work."
      : "The UPS reports no runtime now, so the limit stays as saved."}</p>` : "") +
    `<div id="ups_after_note">${upsAfterNote(s, +(r.after_minutes ?? 5))}</div>` +
    // A changed limit counts this power cut again (homestead_ups_rule.fingerprint): said when it applies.
    (on && s.state === "battery" ? '<p class="dim small">The UPS is on battery now. Saving a changed limit restarts this power cut\'s count from zero.</p>' : "") +
    '<p class="dim small">A shutdown can take up to 30 minutes, all on battery. Set the time so the battery lasts through it. Low battery (LB) and a forced shutdown (FSD) never start it. A UPS reports them too late.</p>' +
    // What a shutdown cut short leaves (docs/wiki/Cluster-shutdown.md, Starting again).
    '<p class="dim small">An empty battery during a shutdown leaves the hosts cordoned until someone recovers them. Once power returns, uncordon a host from a control-plane console so Homestead can start, then open Shut down cluster and recover scheduling.</p>' +
    // A turn-on mid-cut counts from zero (homestead_ups_rule.save_rule): said when it applies.
    (on ? "" : (s.state === "battery" ? '<p class="dim small">The UPS is on battery now, so the countdown starts at the turn-on, unless this power cut\'s shutdown was cancelled or started.</p>' : "") +
      UI.ack("ups_ack", "The cluster shuts down by itself")) +
    UI.actions(UI.cancel() + UI.button(on ? "Save rule" : "Turn on UPS shutdown", "upsRuleSave()", { kind: "pri" })));
};
window.upsRuleSave = async () => {
  const r = STATE.data.upsRule || {}, on = !!r.on && !r.unreadable;
  if (!on && !$("#ups_ack")?.checked) { toast("Tick the box to turn on the rule", "bad"); return; }
  // A limit not shown (no runtime reported now) is left out, so the saved one stays.
  const field = $("#ups_runtime");
  const body = { on: true, after_minutes: +($("#ups_after")?.value || 5),
    ...(field ? { runtime_below_minutes: +(field.value || 0) } : {}), ack: !on };
  try {
    const got = await api("/api/ups/rule", upsInit(body));
    // Saved either way; a time limit the battery may not reach is said (homestead_ups_rule.save_rule).
    if (got?.warning) toast(`${on ? "UPS rule saved" : "UPS shutdown turned on"}. ${got.warning}`, "warn");
    else toast(on ? "UPS rule saved" : "UPS shutdown turned on", "ok");
    closeModal(); upsRepaint();
  } catch (e) { toast(e.message, "bad"); }
};
window.upsRuleOff = async () => {
  try { await api("/api/ups/rule", upsInit({ on: false })); toast("UPS shutdown turned off", "ok"); upsRepaint(); }
  catch (e) { toast(e.message, "bad"); }
};
window.upsCancel = async () => {
  if (!(await ask("The cluster does not shut down by itself for the rest of this power cut. The power cut ends after three fresh mains readings in a row.",
    { title: "Cancel UPS shutdown", ok: "Cancel UPS shutdown", cancel: "Keep countdown", danger: true }))) return;
  try { await api("/api/ups/cancel", upsInit({})); toast("UPS shutdown cancelled for this power cut", "ok"); upsRepaint(); }
  catch (e) { toast(e.message, "bad"); }
};
window.upsSettingsPaint = upsSettingsPaint;

/* Practise UPS shutdown (homestead_ups_practice.py): the rule's own code
   against a made-up power cut, stopping where the shutdown would start. The
   triggers offered are the ones set; the result is for the admin who ran it. */
const upsPractiseOptions = r => [["time", `On battery for ${r.after_minutes ?? 5} minutes`],
  r.runtime_below_minutes ? ["runtime", `Runtime below ${r.runtime_below_minutes} minutes`] : null].filter(Boolean);
window.upsPractiseOpen = () => {
  const options = upsPractiseOptions(STATE.data.upsRule || {})
    .map(([value, label]) => `<option value="${esc(value)}">${esc(label)}</option>`).join("");
  modal("Practise UPS shutdown",
    UI.lead("Runs the UPS rule against a made-up power cut and stops where the shutdown would start. Nothing powers off.") +
    UI.fields(UI.field("What to practise", `<select id="ups_practise">${options}</select>`)) +
    '<div id="ups_practise_note"></div>' +
    '<p class="dim small">Admins get the alert a power cut raises, in the bell and as a push, starting "Practice: ". Quiet hours hold its push. It ends with the run. The alert webhook does not get it.</p>' +
    UI.actions(UI.cancel() + UI.button("Practise UPS shutdown", "upsPractiseRun()", { kind: "pri" })));
};
const upsAfter = s => s < 60 ? `${Math.round(s)} seconds` : `${Math.round(s / 60)} minutes`;
window.upsPractiseRun = async () => {
  const what = $("#ups_practise")?.value || "time";
  let got;
  const before = $("#ups_practise_note");
  if (before) before.innerHTML = "";
  try { got = await api("/api/ups/practice", upsInit({ trigger: what })); }
  catch (e) {
    // A copy that does not lead (homestead_ups_practice.NOT_LEADING): said in
    // the dialog, which stays open so the next press can reach the leader.
    const note = e.status === 503 && e.body?.retry ? $("#ups_practise_note") : null;
    if (note) note.innerHTML = UI.callout("warn", "The practice run did not start", esc(e.message));
    else toast(e.message, "bad");
    return;
  }
  const blockers = got.blockers || [], seen = got.reading || {}, runtime = upsRuntimeNow(seen);
  const heading = String(got.words || "").replace(/\.$/, "");
  const notice = got.outcome === "start"
    ? UI.callout("ok", heading, `${esc(got.reason)}, ${esc(upsAfter(got.after || 0))} into the made-up power cut.`)
    : got.outcome === "blocked"
      ? UI.callout("bad", heading, `<ul class="ui-list">${blockers.map(b => `<li>${esc(b)}</li>`).join("")}</ul>`)
      : UI.callout("warn", "The shutdown would not start", esc(got.words));
  const plan = got.plan ? UI.facts([["Hosts", esc(got.plan.hosts)], ["Apps", esc(got.plan.apps)], ["Volumes", esc(got.plan.volumes)]]) : "";
  const now = seen.error ? `<p class="dim small">${esc(seen.error)}</p>`
    : UI.facts([["UPS now", esc(seen.state || "no power state")], ["Runtime now", runtime === null ? "not reported" : esc(upsRuntime(runtime))],
      ["Charge", typeof seen.charge === "number" ? `${esc(Math.round(seen.charge))}%` : "not reported"], upsDriverFact(seen),
      ["Status words", esc((seen.flags || []).join(" ") || "none")]]);
  const lb = got.lb_on_mains ? `<p class="dim small">${esc(got.lb_words)}</p>` : "";
  modal("Practise UPS shutdown", UI.lead("The practice run is over. Nothing was shut down.") + notice + plan + now + lb +
    UI.actions(UI.cancel("Close")));
};

/* Its fields, in a dialog. Works before anything was read (the dialog audit). */
window.upsConfigure = () => {
  const u = STATE.data.ups || {};
  modal("UPS connection", UI.lead("Reads the UPS through its NUT server. Homestead only reads values and never sends the UPS a command.") +
    UI.fields(
      UI.field("NUT server", `<input id="ups_host" class="mono" value="${esc(u.host || "")}" placeholder="192.0.2.10" autocomplete="off">`,
        { tipHtml: ` ${tip("The machine that runs upsd. An IP address works best, because the cluster cannot look up .local names.")}` }),
      UI.field("Port", `<input id="ups_port" type="number" min="1" max="65535" value="${esc(u.port || 3493)}">`),
      UI.field("UPS name", `<input id="ups_name" class="mono" value="${esc(u.configured ? u.ups : "")}" placeholder="ups" autocomplete="off">`,
        { tipHtml: ` ${tip("The name in the NUT server's ups.conf, as in upsc ups@192.0.2.10.")}` })) +
    UI.more("How Homestead reads the UPS", `<p class="dim xs">Homestead asks the NUT server for the UPS's values every 10 seconds, with no username or password. The NUT server must listen on its network address, not only on 127.0.0.1. Homestead never reaches this host, a link-local or a cloud metadata address.</p>`) +
    UI.actions(UI.cancel() + UI.button("Save UPS", "upsSave()", { kind: "pri" }), UI.button("Test connection", "upsTest()")));
};
const upsBody = () => ({ host: ($("#ups_host")?.value || "").trim(), port: +($("#ups_port")?.value || 3493),
  ups: ($("#ups_name")?.value || "").trim() || "ups" });
window.upsBody = upsBody;
const upsInit = body => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const upsRepaint = () => setTimeout(() => { upsSettingsPaint(); if ($("#clusterUps")) upsClusterPaint(); }, 800);
window.upsSave = async () => {
  const body = upsBody();
  if (!body.host) { toast("Enter the NUT server's address first", "bad"); return; }
  try { await api("/api/ups", upsInit(body)); toast("UPS settings saved", "ok"); closeModal(); upsRepaint(); }
  catch (e) { toast(e.message, "bad"); }
};
window.upsTest = async () => {
  const body = upsBody();
  if (!body.host) { toast("Enter the NUT server's address first", "bad"); return; }
  try { const r = await api("/api/ups/test", upsInit(body)); toast(r.detail, "ok"); }
  catch (e) { toast(e.message, "bad"); }
};
window.upsRemove = async () => {
  if (!(await ask("Homestead stops reading the UPS. The UPS card and its alerts go away.",
    { title: "Remove UPS", ok: "Remove UPS", danger: true }))) return;
  try { await api("/api/ups", upsInit({ host: "" })); toast("UPS removed", "ok"); upsRepaint(); }
  catch (e) { toast(e.message, "bad"); }
};
