/* Homestead Containers: the list itself, its cards and rows, the start review and Scale (#911). One of the scripts views-workloads.js was split into; they share the page's globals and load in the order index.html lists them. */
function renderWorkloads() {
  const q = STATE.q.toLowerCase();
  // Every linked cluster at once: each cluster is a group, with its chip.
  const everything = (STATE.data.wl || []).map(w => fleetAll() && w.site ? { ...w, group: w.site.name } : w);
  const platform = everything.filter(w => w.platform);
  const all = platformShown() ? everything : everything.filter(w => !w.platform);
  // A chip for a group that has since emptied would hide everything.
  const saved = workloadGroupPrefs().pick;
  const group = saved === NO_GROUP ? (all.some(w => !w.group) ? saved : "") : workloadGroupNames(all).includes(saved) ? saved : "";
  const rows = all.filter(x => !q || x.name.includes(q) || x.ns.includes(q) || (x.group || "").toLowerCase().includes(q) ||
    x.images.join(" ").toLowerCase().includes(q) || x.nodes.join(" ").includes(q))
    .filter(x => !group || (group === NO_GROUP ? !x.group : x.group === group));
  const report = STATE.data.imageUpdates;
  // Platform containers move on with the part they belong to, not one by one.
  const platformKeys = new Set(platform.map(w => `${w.ns}/${w.name}`));
  const updateCount = (report?.workloads || []).filter(w => w.available && !platformKeys.has(`${w.ns}/${w.name}`)).length;
  const updateErrors = report?.errors || 0;
  const unchecked = (report?.workloads || []).filter(w => w.unchecked && !w.homestead).length;
  const layout = viewLayout("containers");
  const items = [{ label: "Check for image updates", icon: "refresh", run: "checkImageUpdates()", tip: "Check the registries for newer images" },
    { label: "Manage groups", icon: "list", run: "manageWorkloadGroups()", need: "operator" },
    { label: "If a host fails", icon: "node", run: "wlFailover()", tip: "What each container does when its host fails: move, or wait for the host to return" },
    { label: "Rebalance containers…", icon: "move", run: "containerRebalance()", need: "operator", tip: "Move containers so hosts carry similar CPU and memory" },
    { label: "Move several…", icon: "move", run: "moveSeveral()", need: "operator", tip: "Tick containers and move them to a chosen host, reviewed together" },
    { label: "Set reservations from use…", icon: "sliders", run: "reservationsReview()", need: "operator", tip: "Reserve CPU and memory for apps from what they used over the last week" },
    { label: "Priority tiers…", icon: "list", run: "priorityReview()", need: "operator", tip: "Which apps are placed first when a host fails and the others are short of room" },
    { label: "Logos for apps without one", icon: "logo", run: "logoFixup()", need: "operator", tip: "Find logos in the app store for apps that have none" },
    { label: "Change history", icon: "clock", run: "wlHistory()", tip: "Every app's changes: who, when and what" },
    { label: "Search logs", icon: "search", run: "logSearch()", tip: "Find a line in every app's recent logs" },
    { label: "Log alerts", icon: "bell", run: "logAlerts()", tip: "Saved log searches that raise an alert when they match too many lines" },
    { label: "Power schedules", icon: "clock", run: "schedulesOverview()", tip: "Apps and VMs that stop and start on their own" }];
  // The layout is a choice in ⋯, so the summary line keeps the group picker company alone.
  const layoutItem = { label: layout === "rows" ? "Show as cards" : "Show as rows", icon: layout === "rows" ? "dash" : "list",
    run: `setViewLayout('containers','renderWorkloads',${jsq(layout === "rows" ? "cards" : "rows")})` };
  const summary = workloadSummary(rows, { q, group, updateCount, updateErrors, unchecked });
  const deploy = '<button class="btn pri" data-need="operator" onclick="go(\'deploy\')">＋ Deploy</button>';
  paint(`<div class="containers-page collection-page" data-collection="containers">${UI.pageHeader(`Containers`,
      summary + metricsNotice(STATE.data.wl),
      `<span class="dim xs scanprogress" id="scanprogress"></span>
      ${moreMenu(platform.length ? [layoutItem, ...items, { label: `${platformShown() ? "Hide" : "Show"} ${platform.length} platform container${platform.length === 1 ? "" : "s"}`, icon: "layers", run: "togglePlatformContainers()",
        tip: "Homestead and its helpers, updated under Settings › Updates, and components such as KubeVirt and CDI, which their own operators run" }] : [layoutItem, ...items])}
      ${deploy}`, {extraHtml:`${all.length ? workloadGroupBar(all, group) : ""}`})}
    ${UI.collectionHeader(`${workloadGroupSelect(all, group)}${workloadListOptions(platform, layout, items)}${deploy}`, `<span>${summary}</span>`)}

    ${uptimeUnreadNote()}
    ${rows.length ? workloadSections(rows, layout, group)
      : `<div class="empty">${q || group ? "Nothing matches that search." : "No apps have been deployed yet."}</div>`}</div>`);
}

/* The page's one line (design.md "Summary line"): how many apps run as they
   should, each one that does not as a link to its details, and the updates
   waiting. A search or a group says what is shown. */
function workloadSummary(rows, { q = "", group = "", updateCount = 0, updateErrors = 0, unchecked = 0 } = {}) {
  const running = rows.filter(w => w.desired > 0), stopped = rows.length - running.length;
  const troubled = rows.map(w => [w, workloadProblem(w)]).filter(([, p]) => p);
  const fine = running.filter(w => !workloadProblem(w)).length;
  const scope = `${q ? ` matching “${esc(q)}”` : ""}${group ? ` in ${esc(group === NO_GROUP ? "no group" : group)}` : ""}`;
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const head = !rows.length ? `No apps${scope}.`
    : !running.length ? `${rows.length === 1 ? "The app" : `All ${rows.length} apps`}${scope} ${rows.length === 1 ? "is" : "are"} stopped.`
    : fine === rows.length ? `${rows.length === 1 ? "The app" : `All ${rows.length} apps`}${scope} ${rows.length === 1 ? "is" : "are"} running normally.`
    : `${fine} of ${plural(rows.length, "app", "apps")}${scope} ${fine === 1 ? "is" : "are"} running normally.`;
  const apps = [...troubled.slice(0, 3).map(([w, p]) => ({ text: `${w.name} ${p.word}`, tone: p.tone, run: `openDetails('app',${jsq(workloadRowKey(w))})` })),
    troubled.length > 3 && { text: `${troubled.length - 3} more`, note: true }];
  // The sentence, then each thing to look at, set apart by a dot. A phone says
  // the sentence without "normally" and the apps in trouble, nothing more.
  return UI.summary({ head: `<b>${head}</b>`, parts: [...apps,
    stopped && running.length && { text: `${plural(stopped, "app is", "apps are")} stopped`, note: true },
    updateCount && { text: `${updateCount === 1 ? "An update is" : "Updates are"} ready for ${plural(updateCount, "app", "apps")}`, tone: "info", run: "imageUpdateCenter()" },
    updateErrors && { text: `${plural(updateErrors, "image", "images")} could not be checked`, tone: "warn", className: "sum-checks", run: "imageUpdateCenter()", tip: "Open Image updates for details or try again later." },
    unchecked && { text: `${plural(unchecked, "image has", "images have")} not been checked yet`, note: true, tip: "Stopped or still starting, so not yet compared with their registries. They are marked ? in the list." },
  ], narrow: { head: `<b>${head.replace(" running normally.", " running.")}</b>`, parts: apps } });
}

/* An image with no tag is Docker's latest; saying so is clearer than leaving it off. */
function imageLabel(ref) {
  if (!ref || ref.includes("@")) return ref || "";
  return ref.split("/").pop().includes(":") ? ref : `${ref}:latest`;
}

/* The part of an image people judge an update by: its name and tag, or the
   start of its digest. The full reference goes in a title beside it. */
function imageShortLabel(ref) {
  const label = imageLabel(ref), name = label.split("/").pop();
  const pinned = name.match(/^(.*@sha256:)([0-9a-f]+)$/);
  return pinned ? `${pinned[1]}${pinned[2].slice(0, 12)}${pinned[2].length > 12 ? "…" : ""}` : name;
}
const imageTitleHtml = images => esc((images || []).map(imageLabel).join(" · "));
const imageShortHtml = images => (images || []).map(i => esc(imageShortLabel(i))).join(" · ");

/* Show what containerd will resolve without changing what the user entered. */
function imagePullRef(ref) {
  const tagged = imageLabel((ref || "").trim());
  if (!tagged) return "";
  const first = tagged.split("/")[0];
  const hasRegistry = tagged.includes("/") && (first.includes(".") || first.includes(":") || first === "localhost");
  if (hasRegistry) return tagged;
  return `docker.io/${tagged.includes("/") ? tagged : `library/${tagged}`}`;
}
function imagePullNote(ref) {
  const pull = imagePullRef(ref);
  if (!pull) return "";
  const leaf = pull.split("/").pop();
  const split = leaf.lastIndexOf(":");
  const repositoryLeaf = split >= 0 ? leaf.slice(0, split) : leaf;
  const tag = split >= 0 ? leaf.slice(split + 1) : "";
  const repeated = repositoryLeaf && repositoryLeaf === tag
    ? ` The repository is named <b>${esc(repositoryLeaf)}</b>, and the final <b>:${esc(tag)}</b> is its tag.` : "";
  return `Downloads <span class="mono">${esc(pull)}</span>.${repeated}`;
}

/* What a platform container belongs to, and where that is upgraded. */
function platformTag(w) {
  if (w.homestead) return `<span class="pill slim info" data-tip="Part of Homestead, which keeps it up to date. It is updated with Homestead under Settings › Updates, not as an app." onclick="homesteadPartManage('self')" style="cursor:pointer">Homestead</span>`;
  return `<span class="pill slim info" data-tip="Part of ${esc(w.platform)}, run by its operator, which undoes any change made here. It is upgraded with ${esc(w.platform)} under System → Cluster → Platform versions." onclick="go('cluster')" style="cursor:pointer">${esc(w.platform)}</span>`;
}

function workloadLogoAction(w, group) {
  if (w.managed_smb || w.managed_nfs || w.homestead === "self" || w.homestead === "objectstore" || w.platform) return null;
  return { label: "Change logo", icon: "logo", need: "operator", group, ariaLabel: `Change logo for ${w.name}`,
    run: `wlLogo(${jsq(w.ns)},${jsq(w.name)})` };
}
function workloadLogoButton(w) {
  const action = workloadLogoAction(w);
  if (!action || !window.can?.(action.need)) return "";
  return `<button type="button" class="wl-logo" data-need="${action.need}" aria-label="${esc(action.ariaLabel)}"
    data-tip="Change logo" onclick="${action.run}">${appAvatar(w.name, w.icon)}${icon("edit")}</button>`;
}
/* The same actions for a card and a row: a row shows them as icons. */
function workloadActions(w, update, off, compact = false) {
  return actionBar(workloadActionItems(w, update, off), {label:`More actions for ${w.name}`,iconOnly:compact});
}
/* Every action an app has, in order: the details sidebar offers them all. */
function workloadActionItems(w, update, off) {
  const ns = jsq(w.ns), name = jsq(w.name);
  const item = (label, run, iconName, options = {}) => ({label, run, icon:iconName, ariaLabel:`${label} ${w.name}`, ...options});
  const bar = items => items.filter(Boolean);
  const logs = item("Logs", `wlLogs(${ns},${jsq(w.pods?.[0]?.name || "")},${name})`, "log", {tip:"View the container's live logs"});
  const restart = item("Restart", `wlRestart(${ns},${name})`, "restart", {need:"operator",tip:"Restart every copy of the app"});
  if (w.managed_smb || w.managed_nfs) return bar([logs, item("Network Shares", "go('shares')", "edit")]);
  if (w.homestead === "self" || w.homestead === "objectstore") return bar([logs, restart,
    item(w.homestead === "self" ? "Settings" : "Migration", `homesteadPartManage(${jsq(w.homestead)})`, "gear")]);
  if (w.platform) return bar([logs, restart]);
  return bar([
    update?.available && !updateOwner(update) && item("Update", `imageUpdateReview(${ns},${name})`, "update", {pri:true,need:"operator"}),
    logs,
    // Not the magnifying glass: Search logs has that, in the same menu.
    item("Diagnostics", `wlDiagnostics(${ns},${name})`, "bug", {tip:"Why it stopped, its previous logs, and commands to run after review"}),
    off ? item("Start", `wlScale(${ns},${name},1)`, "play", {need:"operator"}) : restart,
    !off && item("Stop", w.self ? `wlStopSelf(${ns},${name})` : `wlScale(${ns},${name},0)`, "stop", {need:"operator"}),
    item("Console", `wlConsole(${ns},${name})`, "console", {need:"operator",tip:"Open a recorded shell in a running container"}),
    item("Edit", `wlEdit(${ns},${name})`, "edit", {need:"operator"}),
    workloadLogoAction(w),
    // Reconcile now (#742): only for an app Flux applies, and only for an admin.
    gitopsReconcileItem(w),
    FLEET.view?.linked && !w.self && item("Move to cluster", `moveToCluster('container',${name},${jsq(w.site?.handle || "")},'move',${jsq(w.ns)})`, "move", {need:"admin"}),
    FLEET.view?.linked && !w.self && item("Copy to cluster", `moveToCluster('container',${name},${jsq(w.site?.handle || "")},'copy',${jsq(w.ns)})`, "copy", {need:"admin"}),
    (w.ports || []).length > 1 && item("Main port", `wlPrimaryPort(${ns},${name})`, "ext"),
    item("Placement", `wlPlacement(${ns},${name})`, "node"),
    item("Group", `wlGroup(${ns},${name})`, "list", {need:"operator"}),
    item("Monitoring", `wlMonitoring(${ns},${name})`, "pulse", {tip:"Whether it responds at its address, checked every minute"}),
    item("History", `wlHistory(${ns},${name})`, "clock", {tip:"Who changed it, when and what, with Undo"}),
    item("Search logs", `logSearch(${ns},${name})`, "search", {tip:"Find a line in its recent logs"}),
    !w.self && item("Schedule", `wlSchedule(${ns},${name})`, "clock", {need:"operator",tip:"Stop and start it at set times"}),
    !updateOwner(update) && item("Updates", `wlUpdateMode(${ns},${name})`, "update", {need:"operator",tip:"Update it manually, or let it update automatically in the maintenance window"}),
    !w.self && item("Host restarts", `wlHostRestart(${ns},${name})`, "restart", {need:"admin",tip:"Whether an OS update may stop it while its host restarts"}),
    item("Move", `moveWorkload(${name},${ns})`, "move", {need:"operator"}),
    update?.can_rollback && item("Rollback", `imageRollback(${ns},${name})`, "rollback", {need:"operator"}),
    item("Delete", `wlDelete(${ns},${name})`, "trash", {danger:true,need:"operator"})
  ]);
}
/* A row's actions (design.md "Resource list"): one labelled action that fits
   the app's state, then ⋯ with the actions people reach for, grouped by
   purpose. Everything else is in the details sidebar, a click on the row away. */
function workloadRowActions(w, update, off) {
  const [main, ...rest] = workloadMenuItems(w, update, off) || workloadActionItems(w, update, off);
  // The row's button shows its label alone, and its icon only where a narrow table has no room for words.
  return actionBar([main && { ...main, plain: true }, ...rest], {label:`More actions for ${w.name}`, shown:1});
}
/* The sidebar's actions: the row's main one, then Restart (or Start), then
   Open app - or the logs when opening the app is the main one - as buttons;
   the rest of the row's, then every other action the app has, in ⋯. */
function workloadDetailActions(w, update, off) {
  const first = workloadMenuItems(w, update, off), all = workloadActionItems(w, update, off);
  if (!first) return all;
  const main = first[0], power = first.find(i => i.label === "Restart app" || i.label === "Start app");
  const third = first.find(i => i !== main && i.label === "Open app") || first.find(i => i !== main && i.label === "Open logs");
  const lead = [main, power, third].filter((item, n, list) => item && list.indexOf(item) === n);
  const runs = new Set(first.map(i => i.run));
  return [...lead, ...first.filter(i => !lead.includes(i)), ...all.filter(i => !runs.has(i.run)).map(i => ({ ...i, pri: false, group: "More" }))];
}
/* The row's curated actions, its main one first; null for an app Homestead
   runs for itself, a managed share or a platform part, which keep their own short list. */
function workloadMenuItems(w, update, off) {
  const ns = jsq(w.ns), name = jsq(w.name);
  const item = (label, run, iconName, options = {}) => ({label, run, icon:iconName, ariaLabel:`${label} ${w.name}`, ...options});
  const port = (w.ports || []).find(p => p.primary && p.ip) || (w.ports || []).find(p => p.ip);
  const troubled = !off && !!workloadProblem(w);
  const openApp = port && item("Open app", `openSvc(${jsq(port.ip)},${port.port})`, "ext", {group:"Use", tip:`Open ${svcUrl(port.ip, port.port)}`});
  const logs = item("Open logs", `wlLogs(${ns},${jsq(w.pods?.[0]?.name || "")},${name})`, "log", {group:"Use"});
  if (w.managed_smb || w.managed_nfs || w.homestead === "self" || w.homestead === "objectstore" || w.platform) return null;
  const canUpdate = update?.available && !updateOwner(update);
  const items = [
    openApp, logs,
    item("Open console", `wlConsole(${ns},${name})`, "console", {need:"operator", group:"Use"}),
    item("Diagnostics", `wlDiagnostics(${ns},${name})`, "bug", {group:"Use"}),
    canUpdate && item("Update image", `imageUpdateReview(${ns},${name})`, "update", {need:"operator", group:"Change"}),
    item("Edit settings", `wlEdit(${ns},${name})`, "edit", {need:"operator", group:"Change"}),
    workloadLogoAction(w, "Change"),
    off ? item("Start app", `wlScale(${ns},${name},1)`, "play", {need:"operator", group:"Change"})
      : item("Restart app", `wlRestart(${ns},${name})`, "restart", {need:"operator", group:"Change"}),
    !off && item("Stop app", w.self ? `wlStopSelf(${ns},${name})` : `wlScale(${ns},${name},0)`, "stop", {need:"operator", group:"Change"}),
    item("Move app…", `moveWorkload(${name},${ns})`, "move", {need:"operator", group:"Change"}),
    update?.can_rollback && item("Roll back image", `imageRollback(${ns},${name})`, "rollback", {need:"operator", group:"Change"}),
    item("Delete app…", `wlDelete(${ns},${name})`, "trash", {danger:true, need:"operator", group:"Remove"}),
  ].filter(Boolean);
  // The main action: the update when there is one, the logs when it is in
  // trouble, Start when it is stopped, otherwise the app itself.
  const main = (canUpdate && items.find(i => i.label === "Update image")) || (troubled && logs)
    || (off && items.find(i => i.label === "Start app")) || openApp || logs;
  return [main, ...items.filter(i => i !== main)];
}
/* What is wrong with an app, if anything: {tone, chip, word, line, detail}.
   The line is a short sentence in plain words for the row; the detail is the
   check's own result, for the hover card. Stopped on purpose is not a problem. */
function workloadProblem(w) {
  const blocked = workloadBlocked(w);
  if (blocked) return { tone: "bad", chip: "Blocked", word: "is blocked", line: blocked };
  if (w.desired === 0) return null;
  const answer = typeof answerOf === "function" ? answerOf(w) : null;
  if (answer?.state === "down") return { tone: "bad", chip: "Down", word: "is down",
    line: answer.last?.code ? "The web check fails." : "Its address does not answer.", detail: answerDetail(answer) };
  if (w.ready < w.desired) {
    const pull = workloadPull(w);
    if (pull) return { tone: "warn", chip: `Downloading ${Math.min(100, pull.percent || 0)}%`, word: "is downloading its image", line: `Downloading ${pull.image || "its image"}.` };
    return { tone: w.ready ? "warn" : "bad", chip: `${w.ready}/${w.desired}`, word: w.ready ? "is partly ready" : "is not ready",
      line: `${w.ready} of ${w.desired} cop${w.desired === 1 ? "y is" : "ies are"} ready.` };
  }
  const ms = answer?.last?.ms;
  if (answer?.state === "slow") return { tone: "warn", chip: "Slow", word: "is slow",
    line: Number.isFinite(ms) ? `Responses take ${(ms / 1000).toFixed(1)} seconds.` : "It responds slowly.", detail: answerDetail(answer) };
  return null;
}

/* Starts after (#746): names in words, and a time in seconds or minutes. */
const startsWords = names => { const list = [...names]; return list.length < 2 ? list.join("") : `${list.slice(0, -1).join(", ")} and ${list.at(-1)}`; };
const startsSpan = seconds => seconds < 60 ? `${Math.max(0, Math.round(seconds))} s` : `${Math.round(seconds / 6) / 10} min`;
/* What a row says about the apps it starts after: {chip, tone, line} while
   it waits, when it started without an app, or when
   its gate or setting is not as saved; null when there is nothing to say. */
function startWaitText(w, now = Date.now() / 1000) {
  const setting = w.start_setting || {}, wait = w.start_wait || {}, timeout = setting.timeout;
  const said = line => ({ chip: "", tone: "", line });
  // #620: a setting the server could not work out is "could not read", never none.
  if (w.start_note) return said("Its Starts after setting could not be read");
  if (w.start_unreadable) return said("Its Starts after setting cannot be read. Set it again in Edit.");
  if (wait.waiting_for?.length) {
    const so = timeout ? `${startsSpan(now - wait.since)} of ${startsSpan(timeout)}` : `${startsSpan(now - wait.since)} so far`;
    return { chip: "Waiting", tone: "warn", line: `Waiting for ${startsWords(wait.waiting_for)} (${so})` };
  }
  if (wait.started_without?.length) {
    const names = startsWords(wait.started_without);
    return said(`Started without ${names} at ${fmtClock(wait.at)}, because ${names} ${wait.started_without.length > 1 ? "were" : "was"} not ready${timeout ? ` after ${startsSpan(timeout)}` : ""}`);
  }
  if (w.start_gate === "missing" && setting.managed) return said("Its start order is not committed yet. Commit the lines shown in Edit.");
  if (w.start_gate === "differs" || w.start_gate === "missing") return said("Its start order does not match its setting. Restore it in Edit → Placement.");
  return null;
}
/* The apps it starts after, the ones that no longer exist marked. */
function startsAfterNames(w) {
  const after = w.start_setting?.after;
  return after ? after.map(a => `${a.app}${a.gone ? " (gone)" : ""}`).join(", ") : (w.starts_after || []).join(", ");
}
/* Start's lead: the stopped apps a start of this one would wait for, or
   that it could not check (#620). */
function startWaitsLine(name, waits, timeout, onTimeout = "start", error = "") {
  if (error) return ` ${error[0].toUpperCase()}${error.slice(1)}.`;
  if (!waits?.length) return "";
  const many = waits.length > 1;
  const until = onTimeout === "wait" ? `until ${many ? "they are" : "it is"} up` : timeout ? `up to ${startsSpan(timeout)}` : "before it starts";
  return ` ${startsWords(waits)} ${many ? "are" : "is"} stopped, so ${name} waits for ${many ? "them" : "it"} ${until}.`;
}
/* The app's details: Starts after, and what its start is waiting on. */
function startsAfterFact(w) {
  const names = startsAfterNames(w), said = startWaitText(w)?.line || startsHintLine(w);
  if (!names && !said) return "";
  return `<div class="wl-detail-starts"><span>Starts after</span><b>${esc(names || "—")}</b>${said ? `<div class="dim xs">${esc(said)}</div>` : ""}</div>`;
}
const startWaitChip = w => { const said = startWaitText(w); return said?.chip ? UI.chip(said.chip, said.tone, { size: "slim", tip: said.line }) : ""; };
window.startWaitText = startWaitText;
/* The Starts after hint: a database, cache or broker the app uses (found in
   its settings and ConfigMaps) with no rule for it. Advice, so neutral. */
function startsHintText(hints) {
  const many = (hints || []).length > 1;
  return `Uses ${startsWords((hints || []).map(h => h.app))}. After a cluster restart, this app can start before ${many ? "them" : "it"}.`;
}
/* The hint's sentence for the row's status card and the details; none while
   the app waits, which they say instead. */
const startsHintLine = w => w.start_hint?.length && !startWaitText(w) ? startsHintText(w.start_hint) : "";
/* The row's chip: "No start order" when the app has no Starts after setting,
   else how many are missing. For a role that may edit, a button that opens
   Edit at Placement, named for what it leads to; it has no tip of its own,
   as the row's status card, where it sits, gives the reason. A viewer gets
   the plain chip. None for a linked cluster's app, whose Edit is its own
   Homestead's. */
function startHintChip(w) {
  if (!w.start_hint?.length || (typeof remoteRow === "function" && remoteRow(w))) return "";
  const some = (w.starts_after || []).length || w.start_setting;
  const chip = UI.chip(some ? `Start order: ${w.start_hint.length} missing` : "No start order", "neutral", { size: "slim" });
  if (typeof can === "function" && !can("operator")) return chip;
  return `<button type="button" class="start-hint" aria-label="${esc(`Add start order for ${startsWords(w.start_hint.map(h => h.app))}`)}" onclick="startsHintOpen(${jsq(w.ns)},${jsq(w.name)})">${chip}</button>`;
}
/* Opens the app's Edit at Placement, with focus on Starts after's own add
   button; the hinted app is first in its list. It writes and fills in
   nothing: the person adds the app, reviews and saves as for any change, and
   for an app Flux or Argo CD applies uses Show the lines to commit. */
window.startsHintOpen = async (ns, name) => {
  await window.wlEdit(ns, name);
  document.getElementById("e_steps-tab-placement")?.click();
  document.getElementById("e_starts_add")?.focus();
};

/* A workload's state tags, the same in a row and a card so the two can't
   drift: its schedule, how it updates, who updates it, and an update waiting.
   A row whose own Update button is shown says the update there, not twice,
   and leaves how it updates and a host preference to the hover card on its name. */
function workloadStateTags(w, update, { row = false } = {}) {
  const owner = updateOwner(update);
  const button = row && update?.available && !owner && (typeof can !== "function" || can("operator"));
  // The hint: rows only, and not on a phone (rows stay compact; the status card and the details show it there).
  const hint = row && !startWaitChip(w) && startHintChip(w);
  return `${startWaitChip(w)}${hint ? `<span class="hide-sm">${hint}</span>` : ""}${scheduleTag(w)}${row ? "" : autoUpdateTag(w)}${owner ? updateOwnerPill(update, row)
    : update?.available && !button ? UI.chip("update available", "warn") : ""}${uncheckedMark(update)}${notFollowedMark(update)}`;
}

function workloadCard(w) {
      const ok = w.ready === w.desired && w.desired > 0, off = w.desired === 0;
      const update = w.platform || w.managed_smb || w.managed_nfs || remoteRow(w) ? null : workloadUpdate(w.ns, w.name);
      const updateError = update?.images?.find(x => x.error);
  return `<div class="wcard card flat" data-mkey="${esc(workloadRowKey(w))}"${clusterAttr(w)}>
        <div class="between whead">
          <div class="row" style="gap:10px;min-width:0">
            ${workloadLogoButton(w) || appAvatar(w.name, w.icon)}
            <div class="wtitle"><div style="font-weight:680">${esc(w.name)}</div>
              <div class="dim xs">${esc(w.ns)} · ${w.managed_smb || w.managed_nfs ? esc(w.nodes.join(", ") || "unscheduled") : `<span class="nodelink"
                onclick="moveWorkload(${jsq(w.name)},${jsq(w.ns)})">${esc(w.nodes.join(", ") || "unscheduled")}</span>`}</div></div>
          </div>
          <div class="row">${w.platform ? platformTag(w) : ""}${w.managed_smb || w.managed_nfs ? UI.chip(`managed ${w.managed_nfs ? "NFS" : "SMB"}`, "info", { size: "slim", tip: "Managed by Homestead under Network shares" }) : ""}${workloadStateTags(w, update)}
          ${updateError ? `<span class="tip warn-tip" tabindex="0" role="img" aria-label="Registry check unavailable. ${esc(updateError.error)}" data-tip="Registry check unavailable. ${esc(updateError.error)}">!</span>` : ""}
          ${UI.chip(`${w.ready}/${w.desired}`, ok ? "ok" : off ? "neutral" : "bad")}</div>
        </div>
        <div class="wmeta">
          <div><div class="dim xs">UPTIME</div>${w.uptime ? upChipHtml(w.uptime) : '<span class="dim">—</span>'}</div>
          <div><div class="dim xs" data-tip="Current use. 100% is one fully used CPU core.">CPU</div><div class="mono small">${workloadCpuPercent(w.cpu)}</div></div>
          <div><div class="dim xs" data-tip="Memory in use now">RAM</div><div class="mono small">${workloadMemory(w.mem_mb)}</div></div>
          <div><div class="dim xs">ACCESS</div><div class="waccess">${accessPorts(w.ports)}</div></div>
        </div>
        <div class="dim xs mono wimg"><span class="wimage-name" title="${imageTitleHtml(w.images)}">${imageShortHtml(w.images)}</span>
          <span class="wimage-hardware">${hardwareTags(w.hardware || (w.gpu ? ["igpu"] : []), w.site)}</span></div>
        ${answerCardRow(w)}
        ${workloadReleasedRow(w)}
        ${workloadPull(w) ? pullBar(workloadPull(w)) : ""}
        ${workloadBlocked(w) ? `<div class="wblocked" title="${esc(workloadBlocked(w))}">${esc(workloadBlocked(w))}</div>` : ""}
        <div class="wfoot">
          ${workloadHierarchy(w)}
          <div class="row wacts">
          ${workloadActions(w, update, off)}
          </div>
        </div></div>`;
}

/* One line per workload: for a long list, or anyone who would rather scan than browse. */
function workloadTable(rows, sections = null, folded = new Set()) {
  // Grouped, each group is a body of its own under a heading body, so sorting
  // orders the rows within each group rather than mixing them.
  const bodies = sections ? sections.map(([name, members]) => {
    const shut = folded.has(name || NO_GROUP);
    return `<tbody class="grouphead"><tr><td colspan="6">${workloadGroupHead(name, members, shut)}</td></tr></tbody>
      <tbody${shut ? " hidden" : ""}>${workloadTableRows(members)}</tbody>`;
  }).join("") : `<tbody>${workloadTableRows(rows)}</tbody>`;
  return `<div class="card flat pad0 wltable-wrap"><table class="tbl dense stack compact wltable" data-sort="containers" data-sort-controls="containers"><thead><tr>
    <th>App</th><th>Status</th><th>CPU</th><th>Memory</th><th class="wl-access">Access</th><th data-nosort>Actions</th></tr></thead>
    ${bodies}</table></div>`;
}

/* An image not yet compared with its registry is one quiet mark, its reason
   on hover; the page subtitle gives the count. */
function uncheckedMark(update) {
  if (!update?.unchecked) return "";
  const tip = update.images?.some(i => i.rate_limited)
    ? "Image not checked yet, because its registry asked Homestead to slow down. It is checked again within half an hour."
    : update.images?.some(i => i.starting)
    ? "Image not checked yet, because it is still starting. It is compared with the registry once it runs."
    : "Image not checked yet, because it is stopped and has not run here. It is compared with the registry once it has run.";
  return `<span class="tip unchecked-tip" tabindex="0" role="img" aria-label="${tip}" data-tip="${tip}">?</span>`;
}

/* A numbered tag whose newer versions cannot be told apart (2023-12-01): only
   new builds of it are checked. A quiet mark, so "up to date" is not read as
   "no newer version"; not a failed check. */
function notFollowedMark(update) {
  if (!update?.images?.some(i => i.not_followed)) return "";
  const tip = "Only new builds of this tag are checked. Homestead cannot tell which tags of this image are newer versions.";
  return `<span class="tip unchecked-tip" tabindex="0" role="img" aria-label="${tip}" data-tip="${tip}">i</span>`;
}

/* A container's volume, on the Volumes page: filtered to it, with the
   page's own "Showing matches" bar to clear it again. */
window.openWorkloadVolume = claim => {
  STATE.q = claim;
  const search = $("#globalSearch");
  if (search) search.value = claim;
  go("storage", { keepSearch: true });
};

const workloadRowKey = w => JSON.stringify([w.site?.id || "", w.ns, w.name]);
/* A row's status in words (design.md "Resource list"): a problem is a chip and
   a plain reason beside it; a healthy app says Running, its copies when it has
   more than one, and an update waiting for it. */
function workloadStatusWords(w, update, problem = workloadProblem(w)) {
  if (problem) return `${UI.chip(problem.chip, problem.tone, { size: "slim" })}${UI.reason(esc(problem.line))}`;
  if (w.desired === 0) return '<span class="wl-state dim">Stopped</span>';
  const ready = update?.available && !updateOwner(update) ? UI.reason("Update ready") : "";
  return `<span class="wl-state dim">Running${w.desired > 1 ? `, ${esc(w.desired)} copies` : ""}</span>${ready}`;
}
/* One line per app (design.md "Resource list"): its name, how it is, what it
   uses, its address and one labelled action. A problem colours the row's edge
   and says why in a sentence. A click on the name opens the details sidebar,
   and a pause on the name or the status shows a hover card. */
function workloadTableRows(rows) {
  return rows.map(w => {
    const off = w.desired === 0;
    const key = workloadRowKey(w);
    const logo = workloadLogoButton(w);
    const update = w.platform || w.managed_smb || w.managed_nfs || remoteRow(w) ? null : workloadUpdate(w.ns, w.name);
    const updateError = update?.images?.find(x => x.error), problem = workloadProblem(w);
    const quiet = off && !update?.unchecked && !updateError && !update?.available && !problem;
    const hardware = hardwareTags(w.hardware || (w.gpu ? ["igpu"] : []), w.site);
    return `<tr class="wl-row${off ? " wl-off" : ""}${quiet ? " wl-quiet" : ""}${problem ? ` wl-problem ${problem.tone}` : ""}" data-row-key="${esc(key)}" data-mkey="row:${esc(key)}"${clusterAttr(w)}>
      <td class="wl-name" data-sort="${esc(w.name)}"><span class="wl-identity">${logo}<button type="button" class="wl-open" data-card="app|${esc(key)}" aria-label="Open details for ${esc(w.name)}"
        onclick="openDetails('app',${jsq(key)})">${logo ? "" : appAvatar(w.name, w.icon)}<span class="wtitle"><b>${esc(w.name)}</b> ${clusterTag(w)}</span></button></span>
        <div class="wl-row-meta dim xs">${w.platform ? `${platformTag(w)} ` : ""}${w.managed_smb || w.managed_nfs ? `${UI.chip(`managed ${w.managed_nfs ? "NFS" : "SMB"}`, "info", { size: "slim" })} ` : ""}${esc(w.ns)} · ${esc(off ? "stopped" : (w.nodes || []).join(", ") || "unscheduled")}${hardware ? ` <span class="wl-hardware">${hardware}</span>` : ""}</div></td>
      <td class="wl-status" data-status data-sort="${off ? -1 : problem ? 0 : 1}"><div class="row wl-state-tags" data-card="app-status|${esc(key)}">
        ${workloadStatusWords(w, update, problem)}
        ${workloadStateTags(w, update, { row: true })}
        ${updateError ? `<span class="tip warn-tip" tabindex="0" role="img" aria-label="Registry check unavailable. ${esc(updateError.error)}" data-tip="Registry check unavailable. ${esc(updateError.error)}">!</span>` : ""}</div></td>
      <td class="mono small nowrap wl-cpu" data-sort="${off ? "" : esc(w.cpu)}" data-tip="Current use. 100% is one fully used CPU core.">${off ? "—" : workloadCpuPercent(w.cpu)}</td>
      <td class="mono small nowrap wl-ram" data-sort="${off ? "" : esc(w.mem_mb)}">${off ? "—" : workloadMemory(w.mem_mb)}</td>
      <td class="wl-access" data-sm-hide><div class="waccess">${accessPorts(w.ports)}</div></td>
      <td class="wl-actions" data-actions><div class="wacts">${workloadRowActions(w, update, off)}</div></td>
    </tr>`;
  }).join("");
}


function accessPorts(ports) {
  // null: the Services couldn't be read, which is not "no listeners".
  if (ports === null) return `<span class="dim" data-tip="Its services could not be read just now, so its ports are not known.">Not read</span>`;
  const rows = ports || [];
  if (!rows.length) return '<span class="dim">—</span>';
  const shown = rows.slice(0, 2);
  // A narrow card has room for one port, a wide one for two; each size gets
  // its own "+N" so the count is right whichever one is showing.
  const more = (from, kind) => rows.length > from
    ? `<span class="tag more ${kind}" data-tip="Also listening on ${esc(rows.slice(from).map(p => p.port).join(", "))}">+${rows.length - from}</span>` : "";
  return shown.map((p, i) => (p.ip
    ? `<button type="button" class="plink${i ? " second" : ""}" title="Open ${esc(svcUrl(p.ip, p.port))}" aria-label="Open port ${esc(p.port)}" onclick="openSvc(${jsq(p.ip)},${Number(p.port)})">${esc(p.port)}<svg class="ext" width="9" height="9" aria-hidden="true"><use href="#i-ext"/></svg></button>`
    : `<span class="tag${i ? " second" : ""}">${esc(p.port)}</span>`)).join("") +
    more(1, "more-narrow") + more(2, "more-wide");
}

/* Where a workload's pods would go, host by host: memory now and after the
   start, what the scheduler has already reserved, and why a host is out.
   Shared by the start review and anything else that places pods. */
function capacityPlacementHtml(plan) {
  const placement = plan.placement || {}, hosts = (plan.candidates || []).filter(host => host.eligible);
  const resident = placement.resident || plan.vm?.resident_node;
  let title, detail;
  if (resident) {
    title = `Resumes on ${resident}`;
    detail = "The paused VM stays on its current host.";
  } else if (placement.pinned) {
    title = `Required host: ${placement.pinned}`;
    detail = "This app is tied to this host. It cannot start on another host.";
  } else if (placement.preferred) {
    const available = hosts.some(host => host.name === placement.preferred);
    title = `${available ? "Preferred host" : "Preferred host currently unavailable"}: ${placement.preferred}`;
    detail = "Kubernetes can choose another suitable host if needed.";
  } else if (hosts.length === 1) {
    title = `Only suitable host: ${hosts[0].name}`;
    detail = "Kubernetes can start it on this host if these rules still allow it at start-up.";
  } else {
    title = hosts.length ? "Host chosen at start-up" : "Host not determined";
    detail = hosts.length ? "Kubernetes chooses from the suitable hosts below when the app starts." : "This review has not confirmed any suitable host.";
  }
  if (plan.blocked) detail += " It cannot start until the problems below are resolved.";
  const names = hosts.length > 1 || placement.preferred ? `<p>Suitable hosts: <b>${hosts.map(host => esc(host.name)).join(", ") || "none"}</b>.</p>` : "";
  return `<div class="capacity-placement">${UI.section("Host", `<b>${esc(title)}</b><p class="ui-help">${esc(detail)}</p>${names}`)}</div>`;
}
window.capacityPlacementHtml = capacityPlacementHtml;

function capacityHosts(candidates, { unavailable = "Current memory use unavailable", reserved = "Already reserved", placement = {} } = {}) {
  const eligible = candidates.filter(x => x.eligible);
  const rejected = candidates.filter(x => !x.eligible);
  const memory = host => {
    if (!host.metrics_available || ![host.projected_percent,host.projected_gb,host.capacity_gb,host.used_gb].every(Number.isFinite) || host.capacity_gb <= 0) return `<span class="ui-help">${esc(unavailable)}</span>`;
    const now = host.capacity_gb ? host.used_gb / host.capacity_gb * 100 : 0;
    return `${UI.meter({ now, after: host.projected_percent, label: `${host.name} memory` })}
      <span class="sub">${esc(host.projected_gb)} of ${esc(host.capacity_gb)} GiB after start · ${esc(host.projected_percent)}%</span>`;
  };
  const about = host => `<span class="mono">${esc(host.name)}</span><span class="sub">${host.metrics_available && Number.isFinite(host.used_gb) ? `Memory in use ${esc(host.used_gb)} GiB` : esc(unavailable)}${host.reservations_known && Number.isFinite(host.reserved_gb)
    ? ` · ${esc(reserved)}: ${esc(host.reserved_gb)}${Number.isFinite(host.allocatable_gb) ? ` of ${esc(host.allocatable_gb)}` : ""} GiB memory${Number.isFinite(host.reserved_cpu_percent) ? ` · ${esc(host.reserved_cpu_percent)}% CPU` : ""}`
    : " · Reservations unavailable."}</span>`;
  const status = host => (placement.resident === host.name ? UI.chip("Current host", "info")
    : placement.pinned === host.name ? UI.chip("Required", "info")
    : placement.preferred === host.name ? UI.chip("Preferred", "info") : UI.chip("Suitable", ""))
    + (host.warnings?.length ? UI.chip("Warning", "warn") : "");
  let html = "";
  if (eligible.length) html += UI.section("Hosts that can run it", UI.table(
    [{ label: "Host" }, { label: "Memory", className: "grow" }, { label: "" }],
    eligible.map(host => [about(host), memory(host), status(host)])));
  if (rejected.length) html += UI.section("Hosts that cannot run it", UI.table(
    [{ label: "Host" }, { label: "Why" }],
    rejected.map(host => [`<span class="mono">${esc(host.name)}</span>`, esc((host.reasons || []).join(" · ") || "not suitable")])));
  return html;
}
window.capacityHosts = capacityHosts;

/* The review before something starts - a container's pods or a VM: one
   sentence on what starts where, a warning only when there is one, each host
   with the memory it would be left with, and one tickbox to accept a
   warning. How it was worked out stays under Details. */
/* Each host with the memory it would be left with, and why a host is out. */
function capacityHostTable(plan) {
  const placement = plan.placement || {}, hosts = plan.candidates || [];
  const memory = host => !host.metrics_available || host.projected_percent == null
    ? '<span class="ui-help">Memory use unknown</span>'
    : `${UI.meter({ now: host.capacity_gb ? host.used_gb / host.capacity_gb * 100 : 0, after: host.projected_percent, label: `${host.name} memory` })}
       <span class="sub">${esc(host.projected_gb)} of ${esc(host.capacity_gb)} GiB after · ${esc(host.projected_percent)}%</span>`;
  const tag = host => placement.resident === host.name ? UI.chip("current host", "info")
    : placement.pinned === host.name ? UI.chip("required", "info")
    : placement.preferred === host.name ? UI.chip("preferred", "info") : "";
  return UI.table([{ label: "Host" }, { label: "Memory after it starts", className: "grow" }], [
    ...hosts.filter(host => host.eligible).map(host => [`<span class="mono">${esc(host.name)}</span> ${tag(host)}`, memory(host)]),
    ...hosts.filter(host => !host.eligible).map(host => [`<span class="mono">${esc(host.name)}</span>`,
      `<span class="ui-help">Cannot run here: ${esc(hostReasonWords(host, plan))}</span>`])]);
}

/* Why a host is out, in words: the scheduler's "memory request exceeds
   remaining scheduler capacity" says how much is left when that is known. */
const HOST_MEMORY = /memory request exceeds remaining scheduler capacity/;
function hostReasonWords(host, plan) {
  const reasons = host.reasons || [];
  const left = Number(host.allocatable_gb) - Number(host.reserved_gb);
  return reasons.map(reason => !HOST_MEMORY.test(reason) ? reason
    : Number.isFinite(left) && host.allocatable_gb != null && host.reserved_gb != null
      ? `not enough memory: ${Math.max(0, Math.round(left * 10) / 10)} of ${host.allocatable_gb} GiB is left, and it reserves ${plan.pod_request_gb ?? "?"} GiB`
      : "not enough memory left").join(" · ") || "not suitable";
}
window.hostReasonWords = hostReasonWords;

/* The one reason a blocked start has when every host is out for lack of
   memory: the scheduler's and the spread rules' lines then only repeat it. */
const SCHEDULER_ECHO = [/^no ready host satisfies this workload's placement requirements$/, /^no scheduling order fits all requested replicas/];
function noRoomLine(plan) {
  const hosts = plan.candidates || [];
  if (!hosts.length || hosts.some(host => host.eligible)) return "";
  return hosts.every(host => (host.reasons || []).some(reason => HOST_MEMORY.test(reason)))
    ? `No host has ${plan.pod_request_gb == null ? "enough memory" : plan.pod_request_gb + " GiB of memory"} available. Free memory or reduce the requested amount.` : "";
}
window.capacityHostTable = capacityHostTable;

/* The acknowledgement a review asks for, from what it does: "Restarts" asks
   "Restart it anyway", never "Start it anyway". */
const reviewAck = what => `${String(what || "Starts").split(" ")[0].replace(/s$/, "")} it anyway`;
window.reviewAck = reviewAck;
/* What a start review asks to be accepted; it draws the tickbox only when there is something (#1317). */
function startProblems(plan, warnings = []) {
  const { concerns } = capacityNotes(plan);
  const noRoom = noRoomLine(plan);
  // With every host out, the scheduler's and the spread rules' lines only repeat why.
  const echo = w => noRoom && SCHEDULER_ECHO.some(re => re.test(w));
  const topology = noRoom ? ""
    : plan.topology_status === "blocked" ? "Its placement and spread rules do not allow all its copies to fit."
    : plan.topology_status && !["fits", "not-needed"].includes(plan.topology_status) ? "Its placement and spread rules have not been checked." : "";
  const unbounded = (plan.unbounded || []).filter(name => name !== VM_LAUNCHER);
  return [...new Set([...(noRoom ? [noRoom] : []), ...(plan.blockers || []), ...concerns.filter(w => !echo(w)),
    ...(unbounded.length ? [`${unbounded.join(", ")} ${unbounded.length === 1 ? "has" : "have"} no memory limit, so it could use more than estimated`] : []),
    ...(topology ? [topology] : []), ...warnings])];
}
/* The VM launcher's own estimate (homestead_vm_resources) is never limited:
   Details says so ("VM launcher memory is not explicitly limited"). */
const VM_LAUNCHER = "vm-launcher-estimate";
/* What only explains the estimate: under Details, never a problem to accept. */
function startCaveats(plan) {
  return capacityNotes(plan).caveats;
}
window.startReviewAsks = (plan, warnings = []) => startProblems(plan, warnings).length > 0;
/* The review before a container or VM starts, is created or saved
   (design.md, Reviews): a whole UI.dialog review. The header names it; the
   lead says what happens and where; one notice; the objects; the hosts with
   room; Details; a tick only when there is something to accept; the
   caller's buttons. actions is UI.dialog's (a blocked review offers only
   the way out); more is HTML shown after the objects (a fresh-state check). */
function startReview(plan, { what = "Starts", name, kind = "", where: place = "", extra = "", ackId, onAck = "", details = "", objects = "", more = "", warnings = [], actions = { dismiss: false } }) {
  const caveats = startCaveats(plan);
  const placement = plan.placement || {}, hosts = plan.candidates || [];
  const ok = hosts.filter(host => host.eligible);
  const fixed = placement.resident || placement.pinned || plan.vm?.resident_node;
  const where = fixed ? ` on <b>${esc(fixed)}</b>`
    : ok.length === 1 ? ` on <b>${esc(ok[0].name)}</b>, the only host that can run it`
    : placement.preferred && ok.some(host => host.name === placement.preferred) ? ` on <b>${esc(placement.preferred)}</b> if it can, or another host`
    : ok.length ? ` on one of ${ok.length} hosts` : "";
  const problems = startProblems(plan, warnings);
  // Keep optional warnings separate from the facts preventing this start.
  const stops = new Set([noRoomLine(plan), ...(plan.blockers || [])].filter(Boolean));
  if (plan.blocked && !stops.size) stops.add("Check the storage, memory and host requirements.");
  const verb = reviewAck(what).split(" ")[0].toLowerCase();
  const reservations = ok.filter(host => host.reservations_known).map(host =>
    `<li>${esc(host.name)}: already reserved ${esc(host.reserved_gb)} of ${esc(host.allocatable_gb ?? "?")} GiB memory · ${esc(host.reserved_cpu_percent ?? "?")}% CPU${host.request_slots != null ? ` · room for ${esc(host.request_slots)} more` : ""}</li>`)
    .concat(ok.filter(host => !host.reservations_known).map(host => `<li>${esc(host.name)}: reservations unavailable</li>`));
  return UI.dialog({ shape: "review",
    subject: { kind: kind || (plan.vm ? "VM" : "App"), name, where: place },
    lead: plan.blocked ? "" : `${esc(what)} it${where}.${extra}`,
    issues: plan.blocked ? [...Array.from(stops, p => ["bad", p]), ...problems.filter(p => !stops.has(p)).map(p => ["warn", p])]
      : problems.map(p => ["warn", p]),
    issuesTitle: plan.blocked ? `Cannot ${verb}` : "",
    body: `${objects}${more}${hosts.length ? UI.section(ok.length ? "Hosts with room" : "Hosts", capacityHostTable(plan)) : ""}`,
    details: `${UI.facts([
        [plan.vm ? "VM reserves" : `Each copy reserves`, `${esc(plan.pod_request_gb ?? "?")} GiB memory${plan.vm?.request_is_lower_bound ? " at least" : ""} · ${esc(plan.pod_cpu_request_percent ?? "?")}% CPU`],
        ["Memory estimate", plan.pod_memory_gb ? `${esc(plan.pod_memory_gb)} GiB${plan.vm ? " with its launcher" : " per copy"}` : "Unknown"],
        plan.additional > 1 ? ["Copies starting", esc(plan.additional)] : null])}
      ${reservations.length ? `<ul class="ui-list">${reservations.join("")}</ul>` : ""}
      ${caveats.length ? `<ul class="ui-list">${caveats.map(c => `<li>${esc(c)}</li>`).join("")}</ul>` : ""}
      ${details}
      <p class="ui-help">Memory after it starts is the higher of current use and what is already reserved, plus this estimate. It is a snapshot and does not reserve anything. Other apps starting can still change which host it runs on. Homestead checks again before anything starts.</p>`,
    ack: problems.length ? { id: ackId, sentence: reviewAck(what), onchange: onAck } : null,
    actions });
}
window.startReview = startReview;

window.wlScale = async (ns, name, n) => {
  if (n > 0) {
    try {
      const plan = await api(`/api/workloads/start-plan?${new URLSearchParams({ ns, name, replicas: n })}`);
      // Starts after (#746): the apps it starts after that are stopped, which it would wait for.
      const waits = plan.waits_for || [];
      if (plan.requires_confirmation || plan.blocked || waits.length || plan.waits_for_error) {
        const pods = plan.additional > 1 ? `${plan.additional} copies of` : "";
        const row = waits.length ? fleetRow(STATE.data.wl, name, ns) : null, setting = row?.start_setting;
        modal(`Start · ${name}`, startReview(plan, { what: `Starts ${pods}`.trim(), name, where: ns, ackId: "wl_capacity_ok",
          extra: esc(startWaitsLine(name, waits, setting?.timeout, setting?.on_timeout, plan.waits_for_error)),
          actions: { dismiss: plan.blocked ? "Close" : "Cancel",
            primary: { label: "Start app", onclick: `wlScaleGo(${jsArg(ns)},${jsArg(name)},${n},${!!plan.requires_confirmation},true)` } } }));
        return;
      }
    } catch (e) { return toast(`The hosts' memory could not be checked. ${e.message}`, "bad"); }
  }
  // Stopping is asked first: whatever it serves goes away until it is started.
  if (!n && !(await ask(`Stop ${name}? It stops, and what it serves is unavailable until it is started again. Its data and settings are kept.`, { title: "Stop app", ok: "Stop app" }))) return;
  return wlScaleGo(ns, name, n, false);
};
window.wlScaleGo = async (ns, name, n, confirmed = false, reviewed = false) => {
  if (confirmed && $("#wl_capacity_ok") && !$("#wl_capacity_ok").checked) return toast("Tick Start it anyway to accept the warnings", "bad");
  try {
    await api("/api/scale", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ns, name, replicas: n, confirm_capacity: confirmed }) });
    if (confirmed || reviewed) closeModal();
    toast(`${name} ${n ? "started" : "stopped"}`, "ok"); setTimeout(() => refresh(true), 900);
  } catch (e) { toast(e.message, "bad"); }
};

// Node only (tests): the same names, for require(). The browser has no `module`.
if (typeof module === "object" && module.exports) module.exports = {
  renderWorkloads, workloadSummary, imageLabel, imageShortLabel, imageTitleHtml, imageShortHtml, imagePullRef, imagePullNote, platformTag, workloadLogoAction, workloadLogoButton, workloadActions, workloadActionItems, workloadRowActions, workloadDetailActions, workloadMenuItems, workloadProblem, startsWords, startsSpan, startWaitText, startsAfterNames, startWaitsLine, startsAfterFact, startWaitChip, startsHintText, startsHintLine, startHintChip, workloadStateTags, workloadCard, workloadTable, uncheckedMark, notFollowedMark, workloadRowKey, workloadStatusWords, workloadTableRows, accessPorts, capacityPlacementHtml, capacityHosts, capacityHostTable, HOST_MEMORY, hostReasonWords, SCHEDULER_ECHO, noRoomLine, reviewAck, startProblems, VM_LAUNCHER, startCaveats, startReview
};
