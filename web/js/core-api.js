/* Homestead core: the API client: api(), mustRead() and the aborts of a left page's reads. A classic script, loaded right after core.js (#911). */
/* ---------------- fetch ---------------- */
/* Every navigation bumps this. A view builds its page across several awaits,
   so a slow one could still be waiting when you move on - and then paint its
   answer over the page you actually asked for, leaving the URL, the title and
   the body disagreeing. A read whose answer arrives after you have navigated
   away is for a page nobody is looking at, so it is abandoned rather than
   returned. Writes are never abandoned: their result has to be reported.
   An abandoned read never settles, so nothing of the page left runs on. Each
   gets a promise of its own that nothing else holds: the frames awaiting it,
   and the page data they keep, are then freed with it. One shared promise
   would hold every abandoned page for the rest of the visit. */
window.NAV_TOKEN = 0;
const abandoned = () => new Promise(() => { });

/* Dropping a late answer is not enough: the request itself keeps one of the
   browser's six connections to Homestead busy until the cluster answers, and
   the next page's reads queue behind it. So each page visit has an
   AbortController, and leaving the page cancels the reads it started (#705). */
let pageReads = { token: -1, controller: null };
function pageReadSignal() {
  if (typeof AbortController === "undefined") return null;
  if (pageReads.token !== window.NAV_TOKEN) {
    pageReads.controller?.abort();
    pageReads = { token: window.NAV_TOKEN, controller: new AbortController() };
  }
  return pageReads.controller.signal;
}
/* Called when the page changes: cancels what the page being left is reading. */
function abortPageReads() {
  if (pageReads.token !== window.NAV_TOKEN) { pageReads.controller?.abort(); pageReads = { token: -1, controller: null }; }
}
window.abortPageReads = abortPageReads;

/* A signal that aborts when either does: AbortSignal.any, or by hand in a
   browser without it (Chrome before 116, Firefox before 124, Safari before 17.4). */
function eitherSignal(one, two) {
  if (AbortSignal.any) return AbortSignal.any([one, two]);
  const both = new AbortController();
  const fired = one.aborted ? one : two.aborted ? two : null;
  if (fired) { both.abort(fired.reason); return both.signal; }
  // The first to fire passes its reason on (a timeout stays a TimeoutError)
  // and takes both listeners off, so a long-lived page signal keeps none.
  const stop = event => {
    for (const signal of [one, two]) signal.removeEventListener("abort", stop);
    both.abort(event.target.reason);
  };
  for (const signal of [one, two]) signal.addEventListener("abort", stop);
  return both.signal;
}

async function api(path, opts) {
  // `keep` marks a read whose answer matters after the page changes.
  const readOnly = (!opts || !opts.method || opts.method === "GET") && !opts?.keep;
  const startedAt = window.NAV_TOKEN;
  // A page's own read is cancelled when the page is left; a caller's own
  // signal, a `keep` read and a write are left alone.
  let page = readOnly && !opts?.signal ? pageReadSignal() : null;
  const refresh = typeof STATE !== "undefined" && STATE.refreshRead;
  // Only a read joined to the refresh under way counts for it (#1797): a
  // click, a kept read or a background poll is not the page's refresh.
  const joined = page && refresh?.signal && refresh.page === startedAt ? refresh : null;
  if (joined) page = eitherSignal(page, refresh.signal);
  // `timeout` (ms) gives up on a request nothing will answer: a host that went
  // down mid-request leaves its connection open, and the browser waits on it
  // long after Homestead is back. With a caller's own signal both hold (deep
  // sweep 20-9).
  if (opts?.timeout && typeof AbortSignal !== "undefined" && AbortSignal.timeout) {
    const timeout = AbortSignal.timeout(opts.timeout), other = opts.signal || page;
    opts = { ...opts, signal: other ? eitherSignal(timeout, other) : timeout };
  } else if (page) opts = { ...opts, signal: page };
  // Linked clusters: which one this goes to, and whose a later step is (fleet.js).
  const asked = window.fleetAsked?.(opts);
  if (window.fleetRoute) ({ path, opts } = window.fleetRoute(path, opts || {}));
  const diagnostic = window.HomesteadRecorder?.request(path, opts);
  if (diagnostic) opts = { ...opts, headers: { ...opts?.headers, ...diagnostic.headers } };
  let r;
  try { r = await fetch(path, opts); }
  catch (error) {
    const left = readOnly && startedAt !== window.NAV_TOKEN;
    if (!left) window.fleetAnswered?.(asked);
    diagnostic?.done(0, undefined, left && error?.name === "AbortError");
    // A connection that broke after you left the page is for a page nobody is
    // looking at too: dropped like a late answer, so its error is not shown on
    // the page you went to.
    if (left) return abandoned();
    // No answer, even when the page keeps the error to itself: the refresh
    // under way failed (#1797). A read cancelled on purpose is not that.
    if (joined && error?.name !== "AbortError") joined.unanswered = true;
    throw error;
  }
  // A proxy's error page in place of Homestead's answer (Homestead's own are JSON).
  if (joined && [502, 503, 504].includes(r.status) && !(r.headers.get("content-type") || "").includes("json")) joined.unanswered = true;
  // An answer from before, served because a new one was not ready in time: the refresh did not work.
  if (joined && r.headers.get("x-homestead-old") === "1") joined.old = true;
  const missing = r.headers.get("x-homestead-fleet-missing");
  if (missing && window.fleetNoteMissing) window.fleetNoteMissing(missing);
  const ct = r.headers.get("content-type") || "";
  let b;
  try { b = ct.includes("json") ? await r.json() : await r.text(); }
  catch (error) {
    const left = readOnly && startedAt !== window.NAV_TOKEN;
    diagnostic?.done(r.status, undefined, left && error?.name === "AbortError");
    // Cancelled while its answer was still arriving, because you left the page.
    if (left) return abandoned();
    throw error;
  }
  if (!readOnly || startedAt === window.NAV_TOKEN) window.fleetAnswered?.(asked, r.ok);
  diagnostic?.done(r.status, b?.operation?.id);
  stampReadTimes(b);
  if (readOnly && startedAt !== window.NAV_TOKEN) return abandoned();
  if (!r.ok) throw Object.assign(new Error((b && b.error) || r.statusText), { status: r.status, body: b });
  window.fleetNote?.(b, opts);   // which cluster it is from, for what is kept
  if (b && b.operation && window.noteOperation) window.noteOperation(b.operation);
  return b;
}

/* When an answer was read goes with it (liveAge, views-overview.js): the answer
   itself and each part of it that says how old it is (an `age_s`) get a
   non-enumerable `readAt`, so an age counts on from the read and not from a
   later repaint of the same data. The walk is shallow and capped; a copy of an
   object made by spreading it has no `readAt`, and its age then counts from
   the repaint. */
function stampReadTimes(b, at = Date.now()) {
  let seen = 0;
  const walk = (value, depth) => {
    if (!value || typeof value !== "object" || depth > 4 || ++seen > 5000) return;
    if (Array.isArray(value)) { if (value.length && typeof value[0] === "object") value.forEach(v => walk(v, depth + 1)); return; }
    if ((depth === 0 || typeof value.age_s === "number") && Object.isExtensible(value) && !("readAt" in value))
      Object.defineProperty(value, "readAt", { value: at, enumerable: false, configurable: true });
    for (const key in value) walk(value[key], depth + 1);
  };
  walk(b, 0);
}

/* A read the caller cannot do without. Its failure says what could not be
   read, so the page shows that rather than a form built on a guess (#620). */
function mustRead(path, what, opts) {
  return api(path, opts).catch(e => { throw Object.assign(new Error(`Homestead could not read ${what}. ${e.message}`), { status: e.status }); });
}

/* A write that is already on its way is not sent again (deep sweep 13-3): a
   double click on Back up now made two backups. `key` names the action and
   what it acts on, so the same button for another volume still runs. The
   button pressed (the click that called the handler) shows it is working
   until the answer. */
const WRITES_RUNNING = new Set();
async function inFlight(key, run, button = globalThis.event?.target?.closest?.("button")) {
  if (WRITES_RUNNING.has(key)) return undefined;
  WRITES_RUNNING.add(key);
  if (button) { button.disabled = true; button.setAttribute("aria-busy", "true"); }
  try { return await run(); }
  finally {
    WRITES_RUNNING.delete(key);
    if (button) { button.disabled = false; button.removeAttribute("aria-busy"); }
  }
}
window.inFlight = inFlight;

// Node only (tests): the same names, for require(). The browser has no `module`.
if (typeof module === "object" && module.exports) module.exports = {
  abandoned, pageReads, pageReadSignal, abortPageReads, eitherSignal, api, stampReadTimes, mustRead, WRITES_RUNNING, inFlight
};
