/* Homestead core: how times, counts and Kubernetes states are written. A classic script, loaded right after core.js (#911). */
/* Under a minute is said, not "0m" (deep sweep 20-6). 0 and a missing value
   are a dash: the server sends 0 for a time it does not know. */
const fmtUp = sec => {
  if (!sec || sec < 0) return "—";
  if (sec < 60) return "under a minute";
  const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60);
  if (d) return h ? `${d}d ${h}h` : `${d}d`;
  if (h) return m ? `${h}h ${m}m` : `${h}h`;
  return `${m}m`;
};
// A time a little ahead of this browser's clock (up to 5 minutes) is just now
// too; further ahead, the clocks disagree and no age is said.
const fmtAgo = sec => !sec || sec <= -300 ? "—" : sec < 60 ? "just now" : fmtUp(sec) + " ago";
/* One way to write a time (#503). An API time is ISO text, epoch seconds or
   milliseconds. It is shown in the reader's own time, without seconds, with
   the year only when it isn't this year, and its UTC value on hover. */
const asDate = v => { const at = v instanceof Date ? v : typeof v === "number" ? new Date(v < 1e12 ? v * 1000 : v) : v ? new Date(v) : null; return at && !isNaN(at) ? at : null; };
const ageSecs = v => { const at = asDate(v); return at ? Math.max(0, Math.floor((Date.now() - at.getTime()) / 1000)) : 0; };
/* Use English words but keep the browser's date order and clock independent.
   A preference only changes presentation, never a schedule or its time zone. */
function regionalTime(locale) {
  const format = new Intl.DateTimeFormat(locale, { calendar: "gregory", year: "numeric", month: "numeric", day: "numeric", hour: "numeric" });
  const first = format.formatToParts(new Date()).find(p => ["day","month","year"].includes(p.type))?.type;
  return { date: first === "year" ? "iso" : first === "month" ? "month" : "day",
    clock: format.resolvedOptions().hour12 ? "12" : "24" };
}
const timeDefaults = regionalTime(typeof navigator === "undefined" ? "en-GB" : undefined);
const timePreferences = () => {
  const prefs = typeof SET === "undefined" ? {} : SET;
  return { date: ["day","month","iso"].includes(prefs.dateOrder) ? prefs.dateOrder : timeDefaults.date,
    clock: ["12","24"].includes(prefs.clockFormat) ? prefs.clockFormat : timeDefaults.clock };
};
function displayDay(at, { weekday = false, zone = "", short = false } = {}) {
  const {date} = timePreferences();
  const tz = zone ? {timeZone: zone} : {};
  const iso = date === "iso";
  const year = d => zone ? d.toLocaleDateString("en-GB", {year:"numeric", ...tz}) : d.getFullYear();
  if (iso) {
    const key = at.toLocaleDateString("sv-SE", {year:"numeric",month:"2-digit",day:"2-digit",...tz});
    return weekday ? at.toLocaleDateString("en-GB", {weekday:"short", ...tz}) + " " + key : key;
  }
  return at.toLocaleDateString(date === "month" ? "en-US" : "en-GB", {day:"numeric", month:"short",
    ...(!short && year(at) !== year(new Date()) ? {year:"numeric"} : {}), ...(weekday ? {weekday:"short"} : {}), ...tz});
}
function displayClock(at, seconds = false, zone = "") {
  return at.toLocaleTimeString("en-US", {hour:"2-digit", minute:"2-digit", ...(seconds ? {second:"2-digit"} : {}),
    hourCycle:timePreferences().clock === "12" ? "h12" : "h23", ...(zone ? {timeZone:zone} : {})});
}
const fmtAt = (v, { weekday = false, zone = "", compact = false } = {}) => {
  const at = asDate(v);
  if (!at) return "";
  // A narrow local file column shows the year instead of the clock for older entries.
  if (compact && !zone && at.getFullYear() !== new Date().getFullYear()) return at.toLocaleDateString("sv-SE");
  if (zone) try { return displayDay(at, {weekday, zone}) + ", " + displayClock(at, false, zone); }
  catch { /* Unknown zone. Fall back to the browser's time for both parts. */ }
  return displayDay(at, {weekday}) + ", " + displayClock(at);
};
const fmtDay = v => { const at = asDate(v); return at ? displayDay(at) : ""; };
const fmtLogClock = v => { const at = asDate(v); return at ? displayClock(at, true) : ""; };
const fmtLogAt = v => { const at = asDate(v); if (!at) return "";
  return (new Date().toDateString() === at.toDateString() ? "" : displayDay(at) + ", ") + fmtLogClock(at); };
/* A forecast day is a calendar key, independent of the viewer's time zone. */
const fmtDayKey = day => { const at = new Date(`${day}T00:00:00Z`); return isNaN(at) ? day : displayDay(at, {zone:"UTC",short:true}); };
const fmtClock = v => { const at = asDate(v); return at ? displayClock(at) : ""; };
const utcTip = at => at.toISOString().replace("T", " ").replace(/\.\d+Z$/, " UTC");
/* A past time and how long ago: "22 Sep, 05:00 · 6h 2m ago". */
const fmtWhenHtml = v => {
  const at = asDate(v);
  if (!at) return "—";
  const ago = ageSecs(at) >= 60 ? ` · ${fmtAgo(ageSecs(at))}` : "";
  return `<span data-tip="${esc(utcTip(at))}">${esc(fmtAt(at) + ago)}</span>`;
};
/* A time to come, such as a next run: "Tue 22 Sep, 05:00". */
const fmtNextHtml = v => { const at = asDate(v); return at ? `<span data-tip="${esc(utcTip(at))}">${esc(fmtAt(at, { weekday: true }))}</span>` : "—"; };
/* Said once on a page or dialog that shows times to come in local time. */
const yourZone = () => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"; } catch { return "UTC"; } };
const zoneLine = () => `Times use this browser's time zone (${yourZone()})`;
const upChipHtml = sec => `<span class="uptime"><span class="ld"></span>${sec > 0 && sec < 60 ? "&lt;1m" : fmtUp(sec)}</span>`;
const svcUrl = (ip, port) => `${[443, 8443, 9443].includes(+port) ? "https" : "http"}://${ip}:${port}`;
window.openSvc = (ip, port) => window.open(svcUrl(ip, port), "_blank", "noopener");
/* A count in words: plural(1, "pod") is "1 pod", plural(3, "pod") "3 pods". */
const plural = (n, word, many = word + "s") => `${n} ${Number(n) === 1 ? word : many}`;
/* A Kubernetes state as people write it: "NotReady" is "Not ready". Callers
   keep the raw state in a tooltip. */
const STATE_WORDS = { ErrorUnschedulable: "No host can run it", ErrImagePull: "Image cannot be downloaded",
  ImagePullBackOff: "Image cannot be downloaded" };
const stateWords = state => STATE_WORDS[state] || String(state ?? "").replace(/([a-z])([A-Z])/g, "$1 $2")
  .replace(/ (.*)$/, (all, rest) => " " + rest.toLowerCase());

// Node only (tests): the same names, for require(). The browser has no `module`.
if (typeof module === "object" && module.exports) module.exports = {
  fmtUp, fmtAgo, asDate, ageSecs, regionalTime, timeDefaults, timePreferences, displayDay, displayClock, fmtAt, fmtDay, fmtLogClock, fmtLogAt, fmtDayKey, fmtClock, utcTip, fmtWhenHtml, fmtNextHtml, yourZone,
  zoneLine, upChipHtml, svcUrl, plural, STATE_WORDS, stateWords
};
