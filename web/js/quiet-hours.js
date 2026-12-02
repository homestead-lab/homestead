/* Quiet hours: Settings > Personal. Each person sets them for all of their own
   devices. During them, pushes for alerts that are not critical wait, and one
   push lists what waited when they end. The server keeps them per person
   (/api/alerts/quiet-hours, homestead_quiet_hours.py). */
const QuietHours = (() => {
  const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const ALL = [0, 1, 2, 3, 4, 5, 6];
  const AGENTS = "AI agent requests that arrive during quiet hours can expire unseen.";
  const state = { setting: null, error: "" };

  const sameDays = (days, want) => days.length === want.length && want.every(d => days.includes(d));
  function span(days) {
    const d = [...new Set(days || [])].sort((a, b) => a - b);
    if (sameDays(d, ALL)) return "every day";
    if (sameDays(d, [0, 1, 2, 3, 4])) return "weekdays";
    if (sameDays(d, [5, 6])) return "weekends";
    return d.map(n => DAYS[n] || "?").join(", ");
  }

  // The card's value: one line.
  const words = s => !s || !s.on ? "Off" : `${s.start} to ${s.end}, ${span(s.days)} (${s.tz})`;

  /* A time in the quiet hours' own zone, the one the line beside it names, on a
     24-hour clock like the From and Until times (fmtAt falls back to the
     browser's own time for a zone it cannot format). */
  const at = (value, s) => fmtAt(value, { zone: s.tz });

  function help(s) {
    if (!s.on) return ["Every alert pushes as it happens."];
    const parts = [];
    if (s.quiet_now) parts.push(s.held ? `Quiet now. ${plural(s.held, "alert")} held until ${at(s.until, s)}` : `Quiet now until ${at(s.until, s)}`);
    // "again" only once quiet hours are known to have held something (a push of held alerts).
    else if (s.next) parts.push(`${s.sent_at ? "Starts again" : "Starts"} ${at(s.next, s)}`);
    // On, not quiet and no next start: the server no longer knows the zone.
    else parts.push("Homestead does not recognise this time zone. Choose another.");
    if (s.sent_at) parts.push(`Last push of held alerts ${at(s.sent_at, s)}${s.result ? `, ${s.result}` : ""}`);
    parts.push(AGENTS);
    return parts;
  }

  function card() {
    return UI.settingsCard(`${UI.moduleHeader("Quiet hours", "Critical alerts push at once. Other alerts wait for one push when quiet hours end.",
      UI.button("Change quiet hours", "quietEdit()", { id: "quietChange", disabled: true }))}
      <div class="srows" id="quietRows"><div class="empty small"><span class="spin2"></span></div></div>`, { tab: "device", id: "quietCard" });
  }

  async function paint() {
    try {
      state.setting = await api("/api/alerts/quiet-hours");
      state.error = "";
    } catch (e) {
      state.error = e?.message || String(e);
    }
    const rows = $("#quietRows");
    if (!rows) return;
    const change = $("#quietChange");
    if (state.error) {
      // Unread is not Off (#620): say so, and offer nothing that would act on a guess.
      rows.innerHTML = UI.callout("warn", "The quiet hours setting could not be read", esc(state.error)) + UI.button("Try again", "QuietHours.paint()");
      if (change) change.disabled = true;
      return;
    }
    if (change) change.disabled = false;
    const s = state.setting || { on: false };
    rows.innerHTML = settingRow("Quiet hours", esc(help(s).join(" · ")), `<b id="quietValue">${esc(words(s))}</b>`);
  }

  function edit() {
    // Not read (yet, or this time): a dialog would offer Off and overwrite the setting.
    if (!state.setting || state.error) return;
    // Off still carries the times saved last, so they are offered again.
    const s = state.setting;
    const days = s.days && s.days.length ? s.days : ALL;
    const zone = s.tz || yourZone();
    let zones = [];
    try { zones = Intl.supportedValuesOf ? Intl.supportedValuesOf("timeZone") : []; } catch { zones = []; }
    zones = [...new Set([zone, "UTC", ...zones])].sort();
    const option = (value, label) => `<option value="${value}"${(s.on ? "on" : "off") === value ? " selected" : ""}>${label}</option>`;
    const chips = DAYS.map((d, i) => `<label class="sched-day"><input type="checkbox" name="qh_day" value="${i}"${days.includes(i) ? " checked" : ""} onchange="quietDaysChanged()"><span>${d}</span></label>`).join("");
    modal("Quiet hours", UI.lead("Critical alerts push at once. Other alerts wait, then arrive as one push when quiet hours end.") +
      UI.field("Quiet hours", `<select id="qh_on" onchange="quietOnChanged()">${option("off", "Off")}${option("on", "On")}</select>`) +
      `<div id="qh_fields"${s.on ? "" : " hidden"}>` +
      UI.fields(
        UI.field("From", `<input id="qh_start" type="time" value="${esc(s.start || "23:00")}">`),
        UI.field("Until", `<input id="qh_end" type="time" value="${esc(s.end || "07:00")}">`)) +
      UI.field("Days", `<div class="sched-days">${chips}</div>`, { help: "Hours that run past midnight belong to the day they start." }) +
      `<div id="qh_no_day" class="dim xs" aria-live="polite" hidden>Choose at least one day.</div>` +
      // Typed, with the browser's zones offered: a list of all of them would be 400 names.
      UI.field("Time zone", `<input id="qh_tz" type="text" maxlength="64" autocomplete="off" spellcheck="false" list="qh_tz_list" value="${esc(zone)}">
        <datalist id="qh_tz_list">${zones.map(z => `<option value="${esc(z)}"></option>`).join("")}</datalist>`) +
      `<div class="dim xs">${AGENTS}</div></div>` +
      // A refusal, whole, where the person looks: by the button they pressed.
      `<div id="qh_refused"></div>` +
      UI.actions(UI.cancel() + UI.button("Save quiet hours", "quietSave(this)", { kind: "pri", id: "qh_save" })));
  }

  // On with no day chosen cannot be saved: Save waits, and the reason shows beside the days.
  const noDay = () => $("#qh_on").value === "on" && !$$("input[name=qh_day]:checked").length;
  function daysChanged() {
    const none = noDay(), save = $("#qh_save"), why = $("#qh_no_day");
    if (save) {
      save.disabled = none;
      // The reason is linked to the disabled button, for a screen reader as for the eye.
      if (none) save.setAttribute("aria-describedby", "qh_no_day"); else save.removeAttribute("aria-describedby");
    }
    if (why) why.hidden = !none;
  }

  function onChanged() {
    const fields = $("#qh_fields");
    if (fields) fields.hidden = $("#qh_on").value !== "on";
    daysChanged();
  }

  async function save(button) {
    if (noDay()) return daysChanged();
    const on = $("#qh_on").value === "on";
    const body = on ? { on: true, start: $("#qh_start").value, end: $("#qh_end").value,
      days: $$("input[name=qh_day]:checked").map(i => +i.value).sort((a, b) => a - b), tz: $("#qh_tz").value.trim() } : { on: false };
    if (button) button.disabled = true;
    const refused = $("#qh_refused");
    if (refused) refused.innerHTML = "";
    try {
      const saved = await api("/api/alerts/quiet-hours", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      state.setting = saved;
      closeModal();
      toast(`${on ? "Quiet hours saved" : "Quiet hours off"}${saved?.releasing > 0 ? ". Held alerts are sent within about 20 seconds." : ""}`, "ok");
      paint();
    } catch (e) {
      // Refused: the dialog stays, with what was chosen in it, and says why in
      // full above its buttons (a toast goes at the next key press).
      const said = e?.message || String(e);
      if (refused) refused.innerHTML = UI.callout("bad", said);
      toast(said, "bad");
      if (button) button.disabled = false;
    }
  }

  return { card, paint, edit, save, words, state, onChanged, daysChanged };
})();

window.QuietHours = QuietHours;
window.quietEdit = () => QuietHours.edit();
window.quietSave = button => QuietHours.save(button);
window.quietOnChanged = () => QuietHours.onChanged();
window.quietDaysChanged = () => QuietHours.daysChanged();
