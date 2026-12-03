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

function upsNotice(s, now) {
  if (s.state === "battery") {
    const late = s.stale ? ` The last reading is ${Math.round(now - (s.read_at || 0))} seconds old.` : "";
    return UI.callout("bad", "The cluster runs on battery",
      `On battery since ${esc(fmtClock(s.battery_since))}. Homestead does not shut the cluster down by itself.${late}`,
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
    s.model ? ["Model", esc(s.model), "chip"] : null]) : last ? UI.facts([last]) : "";
  const shared = s.shared_age ? `<p class="dim small">Shared by the leading copy ${esc(fmtAgo(s.shared_age))}.</p>` : "";
  const waiting = !powered && !s.stale && !["unreachable", "no-status", "unread"].includes(s.state)
    ? '<p class="dim small">Waiting for the first reading.</p>' : "";
  return `<section class="card flat cluster-wide">${UI.moduleHeader("UPS power", report.host ? `${esc(report.ups)} on ${esc(report.host)}${upsDriver(s)}` : "", UI.chip(label, tone))}
    ${upsNotice(s, now)}${shared}${waiting}${facts}</section>`;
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
  let report;
  try { report = await api("/api/ups"); } catch (e) { host.innerHTML = UI.callout("bad", "The UPS settings could not be read", esc(e.message)); return; }
  STATE.data.ups = report;
  host.innerHTML = upsSettingsCardHtml(report);
}
window.upsSettingsPaint = upsSettingsPaint;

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
