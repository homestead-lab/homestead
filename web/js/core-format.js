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
/* Dates are written in English whatever language the browser is set to: the sentences around them are English, so
   "Sa., 13. Dez." would mix two languages in one line. British order (day, month), 24-hour clock. Drop this
   when the UI is translated and the browser's language can be followed. */
const DATE_LOCALE = "en-GB";
const thisYear = at => at.getFullYear() === new Date().getFullYear() ? {} : { year: "numeric" };
/* zone: a time in a named zone the page shows beside it (quiet hours), on a
   24-hour clock; a zone this browser does not know gives the reader's own time. */
const fmtAt = (v, { weekday = false, zone = "" } = {}) => { const at = asDate(v);
  if (!at) return "";
  const parts = { ...(weekday ? { weekday: "short" } : {}), day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", ...thisYear(at) };
  if (zone) try { return at.toLocaleString(DATE_LOCALE, { ...parts, timeZone: zone, hourCycle: "h23" }); } catch { /* the reader's own time */ }
  return at.toLocaleString(DATE_LOCALE, parts); };
const fmtDay = v => { const at = asDate(v); return at ? at.toLocaleDateString(DATE_LOCALE, { day: "numeric", month: "short", ...thisYear(at) }) : ""; };
/* A log line's time, to the second: "09:41:58". */
const fmtLogClock = v => { const at = asDate(v); return at ? at.toLocaleTimeString(DATE_LOCALE, { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }) : ""; };
/* A log search hit: the time alone when it is today, else the day and the time, to the second. */
const fmtLogAt = v => { const at = asDate(v); if (!at) return "";
  return new Date().toDateString() === at.toDateString() ? fmtLogClock(at)
    : at.toLocaleString(DATE_LOCALE, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }); };
/* A calendar day key ("2026-12-13", UTC) as "13 Dec"; a key that is not a day is returned as it came. */
const fmtDayKey = day => { const at = new Date(`${day}T00:00:00Z`); return isNaN(at) ? day : at.toLocaleDateString(DATE_LOCALE, { day: "numeric", month: "short", timeZone: "UTC" }); };
const fmtClock = v => { const at = asDate(v); return at ? at.toLocaleTimeString(DATE_LOCALE, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }) : ""; };
const utcTip = at => at.toISOString().replace("T", " ").replace(/\.\d+Z$/, " UTC");
/* A past time and how long ago: "22 Sep, 05:00 · 6h 2m ago". */
const fmtWhen = v => {
  const at = asDate(v);
  if (!at) return "—";
  const ago = ageSecs(at) >= 60 ? ` · ${fmtAgo(ageSecs(at))}` : "";
  return `<span data-tip="${esc(utcTip(at))}">${esc(fmtAt(at) + ago)}</span>`;
};
/* A time to come, such as a next run: "Tue 22 Sep, 05:00". */
const fmtNext = v => { const at = asDate(v); return at ? `<span data-tip="${esc(utcTip(at))}">${esc(fmtAt(at, { weekday: true }))}</span>` : "—"; };
/* Said once on a page or dialog that shows times to come in local time. */
const yourZone = () => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"; } catch { return "UTC"; } };
const zoneLine = () => `Times use this browser's time zone (${yourZone()})`;
const upChip = sec => `<span class="uptime"><span class="ld"></span>${sec > 0 && sec < 60 ? "&lt;1m" : fmtUp(sec)}</span>`;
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
  fmtUp, fmtAgo, asDate, ageSecs, DATE_LOCALE, thisYear, fmtAt, fmtDay, fmtLogClock, fmtLogAt, fmtDayKey, fmtClock, utcTip, fmtWhen, fmtNext, yourZone,
  zoneLine, upChip, svcUrl, plural, STATE_WORDS, stateWords
};
