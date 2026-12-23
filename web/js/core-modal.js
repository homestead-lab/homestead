/* Homestead core: toasts, the dialog stack, ask() and askText(). A classic script, loaded right after core.js (#911). */
/* ---------------- toast / modal ---------------- */
/* A toast is announced (#486): a failure as an alert, which stays until it
   is dismissed or a newer failure replaces it, so a person who looked away
   still sees why; anything else politely, for a few seconds. */
function toast(msg, kind = "") {
  if (kind === "bad" && globalThis.fleetRefusal?.(msg)) return;   // said in its own words (fleet.js)
  const box = $("#toast");
  if (kind === "bad") [...box.children].filter(old => old.dataset.stays).forEach(old => old.remove());
  const d = document.createElement("div");
  d.className = "tst " + kind;
  if (kind === "bad") {
    d.setAttribute("role", "alert");
    d.dataset.stays = "1";
    const text = document.createElement("span"); text.textContent = msg;
    const close = document.createElement("button");
    close.setAttribute("type", "button"); close.setAttribute("aria-label", "Dismiss"); close.className = "tst-close"; close.textContent = "×";
    close.addEventListener("click", () => d.remove());
    // It stays while the person looks away, and goes at their next action:
    // toasts sit where a dialog's main button is, so it must not stay on top.
    // Typing and Tab are not that action: a keyboard user fixing the cause
    // still reads it, and Tab reaches Dismiss. Enter and Escape are.
    const leave = event => {
      if (box.contains(event.target)) return;
      if (event.type === "keydown" && event.key !== "Enter" && event.key !== "Escape") return;
      d.remove();
      document.removeEventListener("pointerdown", leave, true);
      document.removeEventListener("keydown", leave, true);
    };
    document.addEventListener("pointerdown", leave, true);
    document.addEventListener("keydown", leave, true);
    d.appendChild(text); d.appendChild(close);
  } else {
    d.setAttribute("role", "status"); d.textContent = msg;
    setTimeout(() => d.remove(), 4200);
  }
  box.appendChild(d);
  liftToasts();
}
/* Toasts and the job tray share the bottom-right corner, so toasts stand on
   top of the tray - however tall it is, open or closed - rather than over it. */
function liftToasts() {
  const tray = $("#jobTray");
  const height = tray && !tray.classList.contains("hidden") ? tray.getBoundingClientRect().height : 0;
  document.documentElement.style.setProperty("--tray-lift", height ? `${Math.ceil(height) + 8}px` : "4px");
  const box = $("#toast");
  if (!box?.childElementCount) return;
  // A sheet on a phone can fill the screen. Keep the active footer and
  // its shortcut clear, even when a notification arrived before the sheet.
  const footer = $("#modal:not(.hidden)") && [...document.querySelectorAll("#mbody .ui-actions")].reverse()
    .find(el => el.getClientRects().length && !el.closest(".ui-callout"));
  const edge = footer && footer.getBoundingClientRect();
  const lift = edge && edge.top > 0 && edge.top < window.innerHeight
    && edge.bottom > window.innerHeight - box.getBoundingClientRect().height - 18
    && edge.right >= box.getBoundingClientRect().left ? Math.max(footer.offsetHeight, window.innerHeight - edge.top) : 0;
  box.style.setProperty("--dialog-lift", Math.ceil(lift) + "px");
}
if (window.ResizeObserver && $("#jobTray")) {
  new ResizeObserver(liftToasts).observe($("#jobTray"));
  new MutationObserver(liftToasts).observe($("#jobTray"), { attributes: true, attributeFilter: ["class"] });
}
// Late reads must not overwrite a different dialog, including a reopened copy.
function modal(t, h, wide, contextClass = "") {
  window.fleetStay?.();   // not for a linked cluster's action whose page was left (fleet.js)
  window.dialogRevision = (window.dialogRevision || 0) + 1;
  const opening = !modalIsOpen(), retitled = $("#mtitle").textContent !== t;
  if (opening) MODAL_OPENER = document.activeElement;
  if (contextClass !== "volume-files" && window.fileManagerDismiss) window.fileManagerDismiss();
  window.resetDialogDisclosures?.();
  $("#mtools")?.replaceChildren?.();
  window.__modalGuard = null;   // each modal decides for itself what is at stake
  MODAL_EDITS = new Map();
  setModalTitle(t);
  $("#mbody").innerHTML = window.UI?.withFactIcons ? UI.withFactIcons(h) : h;
  enhanceActions($("#mbody"));
  if (window.normaliseDialogActions) normaliseDialogActions($("#mbody"));
  $(".modalbox").classList.toggle("wide", !!wide);
  $(".modalbox").classList.toggle("node-detail-modal", contextClass === "node-detail-modal");
  $(".modalbox").dataset.context = contextClass || "";
  $("#modal").classList.toggle("node-detail-view", contextClass === "node-detail-modal");
  $("#modal").classList.remove("hidden");
  paintModalBack();
  syncDialogHead();
  if (opening || retitled) {
    // The shared box can retain the previous dialog's scroll position.
    $(".modalbox").scrollTop = 0;
    focusModal();
  }
}

/* Every dialog is drawn by the dialog engine (design.md, Dialog shapes).

   Its header names what it acts on: the title becomes the line above, saying
   what happens, and the object sits large under it. A UI.dialog subject
   says so in the body - kind, where, state, change - and travels with the
   body through the dialog stack and any redraw; a title written "Verb ·
   object" ("Delete volume · media") says it otherwise. The title's text is
   kept whole, so the stack and the back button read it as before.

   Its shape - review, form, watch, confirm or info - is UI.dialog's, or read
   from what the dialog holds, and is kept on the box (data-shape) whenever
   its body changes. */
function setModalTitle(t) {
  const title = $("#mtitle"), cut = String(t).indexOf(" · ");
  title.textContent = t;
  if (cut < 0) return;
  title.innerHTML = `<span class="mt-verb">${esc(String(t).slice(0, cut))}</span><span class="mt-object"> · ${esc(String(t).slice(cut + 3))}</span>`;
}
function dialogShape(body) {
  const built = body.querySelector(".ui-dialog");
  if (built) return (built.className.match(/ui-dialog-(review|form|watch|confirm|info)\b/) || [])[1] || "info";
  if (body.querySelector(".ui-track, .ui-progress, [role=progressbar]")) return "watch";
  if (body.querySelector(".ui-ack, .ui-typed")) return "review";
  if (body.querySelector(".ui-actions-end .btn.danger")) return "confirm";
  if (body.querySelector('input:not([type=hidden]):not([type=checkbox]):not([type=radio]), select, textarea')) return "form";
  if (body.querySelector(".ui-actions-end .btn.pri")) return "review";
  return "info";
}
function syncDialogHead() {
  const slot = $("#msubject"), box = $(".modalbox"), body = $("#mbody");
  if (!slot || !box || !body) return;
  const head = body.querySelector(".ui-dialog-head"), object = $("#mtitle")?.querySelector(".mt-object");
  let html = head ? head.innerHTML : "";
  if (!head && object) {
    const [name, ...where] = object.textContent.replace(/^ · /, "").split(" · ");
    html = `<span class="ui-head-name">${esc(name)}</span>${where.length ? `<span class="ui-head-where">${esc(where.join(" · "))}</span>` : ""}`;
  }
  if (slot.innerHTML !== html) slot.innerHTML = html;
  slot.hidden = !html;
  box.classList.toggle("titled", !!html);
  box.dataset.shape = dialogShape(body);
  condenseDialogProse(body);
  modalHeadHeight();
}

/* Explanations read short (design.md, Verbosity budget): a lead or help
   paragraph of more than PROSE_CHARS shows its first sentence, and an
   inline More shows the rest in place. Nothing is removed. A paragraph with
   controls of its own, inside a notice (a summary bar already) or Details,
   or marked data-whole, is left as it is; so are a review's lead and plain
   sentences, which state what will happen. */
const PROSE_CHARS = 100;
const PROSE = "p, .ui-help, small, span.small, div.dim, div.dim.xs, div.dim.small, .ui-step-detail, .ui-track-detail";
function condenseDialogProse(body) {
  if (!body || !window.UI?.splitIssue) return;
  // A review or a confirmation states what will happen in its lead and its
  // plain sentences, so only its secondary text (help, small print) is cut.
  const stating = ["review", "confirm"].includes($(".modalbox")?.dataset.shape);
  for (const p of body.querySelectorAll(PROSE)) {
    if (p.dataset.prose || p.dataset.whole !== undefined || p.closest(".ui-callout, details, .ui-dialog-head, pre, table, .askdlg")) continue;
    if (stating && (p.matches(".ui-lead") || (p.matches("p") && !p.matches(".dim, .muted, .small, .ui-help")))) continue;
    p.dataset.prose = "1";
    if (p.querySelector("input, select, textarea, button, a.btn, details, ul, ol, table, pre, p, div")) continue;
    if (p.textContent.replace(/\s+/g, " ").trim().length <= PROSE_CHARS) continue;
    const [first, rest] = UI.splitIssue(p.innerHTML.trim());
    if (!rest) continue;
    p.innerHTML = `${first}<span class="ui-prose-rest" hidden> ${rest}</span> <button type="button" class="ui-prose-more" aria-expanded="false"
      onclick="const r=this.previousElementSibling,o=r.hidden;r.hidden=!o;this.setAttribute('aria-expanded',o);this.textContent=o?'Less':'More'">More</button>`;
  }
}
if (typeof MutationObserver === "function" && $("#mbody")) new MutationObserver(() => {
  syncDialogHead();
  keepDialogFocus();
  // Capture the opening content before a quick response can replace it in
  // the same animation frame. Only subsequent changes should be announced.
  if (modalIsOpen() && $("#mstatus") && MODAL_HEARD.title !== $("#mtitle").textContent) announceDialogNews($("#mbody"));
}).observe($("#mbody"), { childList: true, subtree: true });

/* Build the same outline for older markup and UI.dialog. Leave controls
   in their original forms, including unsaved fields and live job output.
   Existing section rails already supply navigation and retain their state. */
function dialogOutline(body) {
  const tools = $("#mtools"), box = body.closest(".modalbox");
  if (!tools || !box) return;
  const shown = el => !el.closest("[hidden],.hidden,[inert],[aria-hidden=true]") && el.getClientRects().length;
  const destinations = [];
  const seen = new Set();
  function add(label, target) {
    const name = label.replace(/\s+/g, " ").trim();
    if (!name || seen.has(name)) return;
    seen.add(name);
    destinations.push({name, target});
  }
  if (!body.querySelector(".stepper, .dialog-master-nav")) {
    const parts = body.querySelectorAll("h2,h3,h4,.sec,.ui-callout,.ui-fields,.ui-facts,.ui-typed,.ui-ack,details.ui-more>summary,.ui-track,.ui-progress");
    for (const part of parts) {
      const parent = part.matches("summary") ? part.parentElement.parentElement : part.parentElement;
      if (!shown(part) || part.closest("table,pre,.ui-actions,.monaco-editor") || parent.closest("details, .ui-callout")) continue;
      if (part.matches(".ui-callout")) {
        if (part.matches(".bad,.warn")) add(part.matches(".bad") ? "Issues" : "Warnings", part);
      } else if (part.matches(".ui-typed,.ui-ack")) add("Confirmation", part);
      else if (part.matches(".ui-track,.ui-progress")) add("Progress", part);
      else if (part.matches(".ui-facts,.ui-fields")) {
        if (!part.closest(".ui-section")) add(part.matches(".ui-facts") ? "Summary" : "Settings", part);
      } else add(part.textContent, part);
    }
  }
  let select = tools.querySelector("select");
  if (destinations.length >= 2 && box.scrollHeight > box.clientHeight + 24) {
    if (!select) {
      select = document.createElement("select");
      select.setAttribute("aria-label","Jump to section");
      select.setAttribute("aria-controls","mbody");
      tools.prepend(select);
    }
    const titles = ["Sections", ...destinations.map(d => d.name)];
    if (titles.length !== select.length || titles.some((title,i) => select.options[i].text !== title)) {
      select.replaceChildren(...titles.map((title, i) => new Option(title, String(i))));
    }
    select.onchange = () => {
      const part = destinations[select.selectedIndex - 1]?.target;
      select.selectedIndex = 0;
      if (!part || !body.contains(part)) return;
      if (part.matches("summary")) part.parentElement.open = true;
      if (!part.matches("summary,[tabindex]")) part.tabIndex = -1;
      part.focus({preventScroll:true});
      part.scrollIntoView({block:"start"});
    };
  } else select?.remove();

  // Keep each explanation with its field. Replace scattered More buttons
  // with one switch only when several paragraphs have supporting copy.
  const explanations = [...body.querySelectorAll(".ui-prose-more")].filter(button =>
    shown(button.parentElement) && !button.closest("details:not([open])"));
  let help = tools.querySelector("button");
  if (explanations.length > 1) {
    if (!help) {
      help = document.createElement("button");
      help.type = "button";
      help.setAttribute("aria-controls","mbody");
      help.setAttribute("aria-expanded","false");
      tools.appendChild(help);
    }
    const display = open => {
      help.setAttribute("aria-expanded",String(open));
      const text = open ? "Less detail" : "More detail";
      if (help.textContent !== text) help.textContent = text;
      for (const button of explanations) {
        if (!button.hidden) button.hidden = true;
        if (button.previousElementSibling.hidden === open) button.previousElementSibling.hidden = !open;
      }
    };
    help.onclick = () => display(help.getAttribute("aria-expanded") !== "true");
    display(help.getAttribute("aria-expanded") === "true");
  } else {
    help?.remove();
    for (const button of explanations) {
      if (!button.hidden) continue;
      button.hidden = false;
      button.setAttribute("aria-expanded", String(!button.previousElementSibling.hidden));
      button.textContent = button.previousElementSibling.hidden ? "More" : "Less";
    }
  }
  tools.hidden = !tools.childElementCount;
  modalHeadHeight();
}

/* Explain a disabled action using its actual requirements. A warning by
   itself never blocks an action. This helper only navigates to existing
   controls and never selects, submits or grants approval. */
function dialogRequirement(body, action) {
  const scope = action.closest(".ui-dialog, .stepper") || body;
  const available = el => {
    if (el.closest(".hidden, [hidden]:not(.stepper-pane), [data-later], [inert], [aria-hidden=true]")) return false;
    for (let node = el; node && node !== body; node = node.parentElement) {
      if (node.dataset.need && window.can && !can(node.dataset.need)) return false;
      if (!node.matches(".stepper-pane[hidden]") && getComputedStyle(node).display === "none") return false;
    }
    return true;
  };
  const first = (selector, accept = () => true) => [...scope.querySelectorAll(selector)].find(el => available(el) && accept(el));
  const state = action.dataset.reviewState;
  if (state === "pending" || action.getAttribute("aria-busy") === "true") return null;
  const problem = first(".ui-callout.bad, [data-review-problem]");
  if (state === "blocked") return problem ? [problem, "Review required changes"] : null;
  const invalid = first('[aria-invalid="true"]:not(:disabled)');
  if (invalid) return [invalid, "Check highlighted field"];
  const missing = first("input[required], textarea[required], select[required]", el => el.willValidate && !el.validity.valid);
  if (missing) return [missing, missing.validity.valueMissing ? "Complete required field" : "Check field value"];
  const consent = first('input[type="checkbox"]:not(:checked):not(:disabled)', el =>
    action.dataset.reviewAck ? el.id === action.dataset.reviewAck
      : el.hasAttribute("data-required-ack") || (el.closest(".ui-ack") && el.hasAttribute("onchange")));
  const typed = first("input[data-typed-expect]:not(:disabled)", el =>
    (!el.dataset.typedButton || el.dataset.typedButton === action.id) && el.value.trim() !== el.dataset.typedExpect);
  // Follow the form in reading order when both confirmations are required.
  if (consent && (!typed || (consent.compareDocumentPosition(typed) & Node.DOCUMENT_POSITION_FOLLOWING)))
    return [consent, "Review confirmation"];
  if (typed) return [typed, typed.value ? "Check confirmation text" : "Enter confirmation"];
  return problem ? [problem, "Review issue"] : null;
}

function syncDialogRequirement(body) {
  const footers = body.querySelectorAll(".ui-actions");
  for (const footer of footers) {
    const action = [...footer.querySelectorAll("button.pri, button.danger")].find(button =>
      button.closest(".ui-actions") === footer && !button.closest(".hidden, [hidden], [data-dialog-dismiss]")
      && button.getClientRects().length && (!button.dataset.need || !window.can || can(button.dataset.need)));
    const requirement = action?.disabled && dialogRequirement(body, action);
    const box = body.closest(".modalbox");
    let link = footer.querySelector(":scope > .dialog-requirement");
    // Keep shortcuts for hidden sections and long forms. Avoid a second prompt beside an already visible field.
    if (!requirement || (box && box.scrollHeight <= box.clientHeight && requirement[0].getClientRects().length
        && !requirement[0].closest("details:not([open]), .stepper-pane[hidden]") && !requirement[0].querySelector("details:not([open])"))) {
      link?.remove();
      continue;
    }
    const [target, label] = requirement;
    const pane = target.closest(".stepper-pane");
    const section = pane?.hidden && document.getElementById(pane.getAttribute("aria-labelledby"))?.textContent.trim();
    const words = section ? label + " · " + section : label;
    if (!link) {
      link = document.createElement("button");
      link.type = "button";
      link.className = "dialog-requirement";
      footer.prepend(link);
    }
    if (link.textContent !== words) link.textContent = words;
    link.onclick = () => {
      if (!action.disabled || !body.contains(target)) return;
      const issue = target.querySelector("details.ui-notice");
      if (issue) issue.open = true;
      if (!target.matches("input,select,textarea,button,[tabindex]")) target.tabIndex = -1;
      window.revealDialogField(target);
      target.scrollIntoView({block:"center"});
    };
  }
}

if (typeof MutationObserver === "function" && typeof requestAnimationFrame === "function" && $("#mbody")) {
  const body = $("#mbody");
  let pending = false;
  const refresh = () => {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => {
      pending = false;
      if (modalIsOpen()) {
        syncDialogRequirement(body);
        dialogOutline(body);
        announceDialogNews(body);
        if ($("#toast")?.childElementCount) liftToasts();
      }
    });
  };
  new MutationObserver(refresh).observe(body, {childList:true, subtree:true, attributes:true,
    attributeFilter:["disabled", "hidden", "class", "aria-invalid", "data-review-state", "data-review-ack", "required", "aria-busy"]});
  for (const event of ["input", "change", "toggle"]) body.addEventListener(event, refresh, true);
  window.addEventListener("resize", refresh);
  // The opening animation scales the box, so measure again at its final size.
  body.closest(".modalbox")?.addEventListener("animationend", event => {
    if (event.target === event.currentTarget) refresh();
  });
  if (window.ResizeObserver && $("#toast")) new ResizeObserver(liftToasts).observe($("#toast"));
}

/* Focus in a dialog (#486): opening one moves focus into it - its first
   field, or its title on a touch screen, where a field would raise the
   keyboard - Tab stays inside it, and closing gives focus back to what
   opened it. */
let MODAL_OPENER = null;
const MODAL_FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';
function focusModal() {
  const touch = window.matchMedia?.("(pointer: coarse)").matches;
  const field = touch ? null : [...$("#mbody").querySelectorAll("input:not([type=hidden]):not([disabled]), select:not([disabled]), textarea:not([disabled])")]
    .find(el => el.offsetParent);
  (field || $("#mtitle")).focus({ preventScroll: true });
}
const restoreFocus = el => { if (el?.isConnected && typeof el.focus === "function") el.focus({ preventScroll: true }); };
document.addEventListener("keydown", event => {
  if (event.key !== "Tab" || !modalIsOpen() || document.querySelector(".askdlg")) return;
  const box = $(".modalbox"), items = [...box.querySelectorAll(MODAL_FOCUSABLE)].filter(el => el.offsetParent);
  if (!items.length) return;
  const first = items[0], last = items.at(-1), here = document.activeElement;
  if (!box.contains(here)) { event.preventDefault(); (event.shiftKey ? last : first).focus(); }
  else if (event.shiftKey && (here === first || here === $("#mtitle"))) { event.preventDefault(); last.focus(); }
  else if (!event.shiftKey && here === last) { event.preventDefault(); first.focus(); }
});
/* A dialog that redraws keeps focus and says what changed. Many dialogs
   rewrite their body - a Try again, a Check again, a read that arrives - and
   a rewrite that removes the focused control drops focus to the page. Focus
   goes back only to a uniquely identified control or an explicit retry
   of the same read, else to the title. A new notice or heading in the same dialog is
   read out through a polite status line; a warning or error notice is an
   alert, which the browser reads out itself, and a new dialog's title is read
   when it takes focus. */
let MODAL_FOCUS = null;
let MODAL_HEARD = { title: null, news: "" };
const dialogShown = el => !el.closest('[hidden], .hidden, [inert], [aria-hidden="true"]') && el.getClientRects().length > 0;
function dialogWords(el) {
  if (!el || !dialogShown(el)) return "";
  // textContent also includes collapsed details and text hidden by CSS.
  const read = node => node.nodeType === 3 ? node.nodeValue :
    node.nodeType === 1 && dialogShown(node) ? [...node.childNodes].map(read).join(" ") : "";
  return (el.childNodes ? read(el) : el.textContent).replace(/\s+/g, " ").trim();
}
function keepDialogFocus() {
  const lost = MODAL_FOCUS, here = document.activeElement;
  if (!lost || lost.isConnected || !modalIsOpen() || document.querySelector(".askdlg")) return;
  MODAL_FOCUS = null;
  if (here && here !== document.body && here !== document.documentElement) return;
  // A removed row may leave just one other "Remove". Never transfer focus by label.
  const retry = lost.hasAttribute("data-dialog-retry") && lost.getAttribute("onclick");
  const candidates = [...$("#mbody").querySelectorAll(lost.tagName.toLowerCase())].filter(el =>
    lost.id ? el.id === lost.id : retry && el.hasAttribute("data-dialog-retry") && el.getAttribute("onclick") === retry);
  const again = candidates.length === 1 && candidates[0];
  if (!again || again.disabled || again.type !== lost.type || !dialogShown(again)
      || again.getAttribute("aria-disabled") === "true" || again.getAttribute("onclick") !== lost.getAttribute("onclick")) {
    $("#mtitle").focus({ preventScroll: true });
    return;
  }
  again.focus({ preventScroll: true });
  if (document.activeElement !== again) $("#mtitle").focus({ preventScroll: true });
  // A field redrawn while a person types keeps the caret where it was, or at the end when its text changed.
  if (again && typeof again.setSelectionRange === "function" && typeof again.value === "string") {
    const kept = again.value === lost.value && Number.isInteger(lost.selectionStart), end = again.value.length;
    try { again.setSelectionRange(kept ? lost.selectionStart : end, kept ? lost.selectionEnd : end); } catch (_) { /* a field with no caret (number, email) */ }
  }
}
function dialogNews(body) {
  const first = selector => [...body.querySelectorAll(selector)].find(dialogShown);
  const part = first(".ui-callout") || first("h2, h3, h4, .sec");
  if (!part || part.closest('[role="alert"], [role="status"], [aria-live]')) return "";
  // A notice's title and text are separate sentences: "Last run succeeded. 3 hosts done", not "…succeeded3 hosts".
  const head = part.matches(".ui-callout") && dialogWords(part.querySelector("b")), rest = head && dialogWords(part.querySelector(".ui-callout-body"));
  return rest ? `${head}${/[.!?:]$/.test(head) ? "" : "."} ${rest}` : dialogWords(part);
}
function announceDialogNews(body) {
  const title = $("#mtitle").textContent, news = dialogNews(body), heard = MODAL_HEARD;
  MODAL_HEARD = { title, news };
  const status = $("#mstatus");
  if (!status) return;
  if (heard.title !== title || !news) {
    if (status.textContent) status.textContent = "";
  } else if (news !== heard.news) status.textContent = news;
}
if ($("#mbody")) $("#mbody").addEventListener("focusin", event => { MODAL_FOCUS = event.target; });
if ($(".modalbox") && !$("#mstatus") && typeof document.createElement === "function") {
  const status = document.createElement("div");
  status.id = "mstatus";
  status.className = "sr-only";
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  status.setAttribute("aria-atomic", "true");
  $(".modalbox").appendChild(status);
}

/* What a person has changed in the open dialog (#459). A field's value is
   noted when a person first reaches for it - after any code has filled it
   in - so only their own edits count, and a field put back as it was is not
   a change. A change with nothing noted before it (autofill) counts. */
let MODAL_EDITS = new Map();
const MODAL_UNKNOWN = Symbol("unknown");
function fieldValue(field) {
  if (field.type === "checkbox" || field.type === "radio") return field.checked;
  if (field.multiple) return [...field.selectedOptions].map(option => option.value).join("\n");
  return field.value;
}
function noteModalField(event) {
  const field = event.target;
  if (!event.isTrusted || !field?.matches?.("input, textarea, select") || MODAL_EDITS.has(field)) return;
  const changed = event.type === "input" || event.type === "change";
  const toggle = field.type === "checkbox" || field.type === "radio";
  MODAL_EDITS.set(field, !changed ? fieldValue(field) : toggle ? !field.checked : MODAL_UNKNOWN);
}
const modalChanged = () => [...MODAL_EDITS].some(([field, start]) => fieldValue(field) !== start);
if ($("#mbody")) for (const type of ["focusin", "pointerdown", "keydown", "input", "change"]) $("#mbody").addEventListener(type, noteModalField, true);

/* A dialog's section rail sticks below its header, not under it (#374): the
   header's height, which a long title can change, is kept as --modalhead-h. */
function modalHeadHeight() {
  const box = $(".modalbox"), head = box?.querySelector(".modalhead");
  if (box && head) box.style.setProperty("--modalhead-h", `${head.offsetHeight}px`);
}
if (typeof window !== "undefined" && typeof window.addEventListener === "function") window.addEventListener("resize", () => modalHeadHeight());

/* Dialogs opened from dialogs - a drive from its host, a feature from the
   hardware list - sit on top of the one they came from. Closing one goes back
   a level, with the dialog underneath as it was left: scrolled, half-filled,
   its address restored. Code that finishes a job calls closeModal, which
   closes the whole stack. */
const MODAL_STACK = [];
const modalIsOpen = () => !$("#modal").classList.contains("hidden");

function pushModal(onReturn) {
  if (!modalIsOpen()) return false;
  const body = $("#mbody"), fragment = document.createDocumentFragment();
  const scroll = $(".modalbox").scrollTop;     // the box scrolls, not its body
  while (body.firstChild) fragment.appendChild(body.firstChild);
  MODAL_STACK.push({ title: $("#mtitle").textContent, fragment, scroll, focus: document.activeElement,
    wide: $(".modalbox").classList.contains("wide"), context: $(".modalbox").dataset.context || "",
    guard: window.__modalGuard, edits: MODAL_EDITS, url: window.location.pathname + window.location.search,
    route: STATE.modalRoute, detail: STATE.modalDetail, onReturn });
  return true;
}

/* Opens a dialog on top of the current one; with none open, it is a dialog.
   The same title again is the same dialog redrawing, not a new level. */
function childModal(t, h, wide, contextClass = "") {
  const deeper = modalIsOpen() && $("#mtitle").textContent !== t;
  if (deeper) pushModal();
  modal(t, h, wide, contextClass);
  if (deeper) $(".modalbox").scrollTop = 0;
}

function modalBack() {
  if (window.fileManagerDismiss) window.fileManagerDismiss();
  if (window.snapshotFilesDismiss) window.snapshotFilesDismiss();
  const back = MODAL_STACK.pop();
  if (!back) return closeModal();
  modal(back.title, "", back.wide, back.context);
  $("#mbody").replaceChildren(back.fragment);
  $(".modalbox").scrollTop = back.scroll;
  restoreFocus(back.focus);
  window.__modalGuard = back.guard;
  MODAL_EDITS = back.edits;
  if (back.url !== window.location.pathname + window.location.search) {
    window.history.replaceState(window.history.state, "", back.url);
  }
  STATE.modalRoute = back.route;
  STATE.modalDetail = back.detail;
  if (window.renderBreadcrumb) renderBreadcrumb(STATE.view, STATE.modalDetail);
  if (back.onReturn) back.onReturn();
}

function paintModalBack() {
  const button = $("#mback");
  if (!button) return;
  const under = MODAL_STACK[MODAL_STACK.length - 1];
  button.hidden = !under;
  if (under) {
    button.querySelector("span").textContent = under.title;
    button.title = `Back to ${under.title}`;
  }
}
window.childModal = childModal;

/* Some pages come as cards or as rows. Which is the reader's choice, kept per
   browser and per page; nothing about it is worth a round trip. */
/* Lists start as rows; nodes compare their metrics in columns. A choice
   made with the switch is kept. */
const LAYOUT_DEFAULT = { containers: "rows", vms: "rows", nodes: "cards" };
/* phone: the layout a phone falls back to when none was chosen, as Hosts keeps its comparison there. */
function viewLayout(page, { phone = "" } = {}) {
  const small = phone && typeof matchMedia === "function" && matchMedia("(max-width: 560px)").matches;
  const fallback = small ? phone : LAYOUT_DEFAULT[page] || "cards";
  try {
    const chosen = localStorage.getItem(`homestead.layout.${page}`);
    return chosen === "rows" || chosen === "cards" ? chosen : fallback;
  } catch (e) { return fallback; }
}
window.setViewLayout = (page, redraw, layout, {preservePaint = false} = {}) => {
  try { localStorage.setItem(`homestead.layout.${page}`, layout); } catch (e) { /* this visit only */ }
  if (!preservePaint) resetPaint();
  if (typeof window[redraw] === "function") window[redraw]();
};
window.modalBack = modalBack;
// The dialog header's back button (#906: a listener, not an inline handler).
globalThis.document?.getElementById?.("mback")?.addEventListener?.("click", () => modalBack());
window.pushModal = pushModal;
/* Homestead's own confirm and prompt, in place of the browser's: a browser
   can silence its dialogs for a page, and an installed app window may not
   show them at all - then a button seemed to do nothing. These open above
   any dialog already open, leave it as it is, and resolve to the answer:
   ask() to true or false, askText() to the text or null. Escape cancels;
   Enter in the text field answers, and on a button does what that button
   says, so Enter on a focused Cancel cancels. Tab stays inside. `typed`
   (deleting data, CONTRIBUTING) is the name to type before the main button
   answers. */
function askDialog(message, { title = "", ok = "", cancel = "", danger = false, input = null, typed = "" } = {}) {
  if (window.fleetMoved?.()) return Promise.resolve(input ? null : false);
  return new Promise(resolve => {
    const layer = document.createElement("div");
    layer.className = "askdlg";
    layer.setAttribute("role", "dialog");
    layer.setAttribute("aria-modal", "true");
    const risky = !!danger;
    const seq = askDialog.seq = (askDialog.seq || 0) + 1;
    layer.setAttribute("aria-label", title || ok || (input ? "Enter a value" : "Confirm action"));
    // The confirm shape. A question is short and every sentence of it counts
    // (an unread check is said in it), so it is read whole.
    layer.innerHTML = `<div class="askbox ui-dialog ui-dialog-confirm">${title ? `<h3>${esc(title)}</h3>` : ""}<div class="askmsg"></div>
      ${input ? `<input class="askin mono" autocomplete="off">` : ""}
      ${typed ? UI.typedConfirm({ id: `askTyped${seq}`, expect: typed, button: `askYes${seq}` }) : ""}
      ${UI.actions(`<button data-dialog-dismiss="true" class="btn" data-a="no">${esc(cancel || "Cancel")}</button>
        <button${typed ? ` id="askYes${seq}"` : ""} class="btn ${risky ? "danger" : "pri"}" data-a="yes"${typed ? " disabled" : ""}>${esc(ok || (input ? "OK" : "Continue"))}</button>`, "", {className:'askbtns'})}</div>`;
    const paragraphs = String(message).split(/\n\s*\n/);
    layer.querySelector(".askmsg").innerHTML = paragraphs.map(words => `<p>${esc(words)}</p>`).join("");
    const field = layer.querySelector(".askin");
    const name = typed ? layer.querySelector("input[data-typed-expect]") : null;
    const named = () => !name || name.value.trim() === name.dataset.typedExpect;
    if (field) {
      field.setAttribute("aria-label", input.placeholder || title || String(message));
      field.value = input.value || "";
      field.placeholder = input.placeholder || "";
    }
    const before = document.activeElement;
    const done = answer => {
      if (answer && !named()) return;
      document.removeEventListener("keydown", key, true);
      layer.remove();
      if (before?.isConnected && typeof before.focus === "function") before.focus({ preventScroll: true });
      resolve(input ? (answer ? field.value : null) : answer);
    };
    const key = event => {
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); done(false); }
      else if (event.key === "Tab") {
        // The dialog's own trap stands aside while a confirmation is open.
        const items = [...layer.querySelectorAll("button:not([disabled]), input:not([disabled])")];
        const here = document.activeElement, first = items[0], last = items.at(-1);
        if (!first) return;
        if (!layer.contains(here)) { event.preventDefault(); (event.shiftKey ? last : first).focus(); }
        else if (event.shiftKey && here === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && here === last) { event.preventDefault(); first.focus(); }
      } else if (event.key === "Enter") {
        // Enter that picks an input-method candidate (Japanese, Chinese,
        // Korean) is not an answer.
        if (event.isComposing || event.keyCode === 229) return;
        // A focused button is pressed by the browser, and its click answers:
        // only the dialog behind must not see the key.
        if (event.target?.closest?.("button") && layer.contains(event.target)) { event.stopPropagation(); return; }
        if (field || name || layer.contains(event.target)) { event.preventDefault(); event.stopPropagation(); done(true); }
      }
    };
    layer.addEventListener("click", event => {
      const a = event.target.closest("[data-a]")?.dataset.a;
      if (a) done(a === "yes");
      else if (event.target === layer) done(false);
    });
    document.addEventListener("keydown", key, true);
    document.body.appendChild(layer);
    (field || name || layer.querySelector('[data-a="yes"]')).focus();
  });
}
/* A question is about the page it was asked on: leaving the page answers every open one with Cancel (go). */
window.askCancel = () => document.querySelectorAll('.askdlg [data-a="no"]').forEach(button => button.click());
window.ask = (message, options = {}) => askDialog(message, options);
window.askText = (message, value = "", options = {}) => askDialog(message, { ...options, input: { value, placeholder: options.placeholder } });

/* The X and Escape are the only ways a person dismisses a modal, and either can
   land on unsaved work, so both ask a modal that has something at stake first:
   one whose own guard says so, or, without one, one with changes typed in it.
   Code that closes a modal after finishing its job calls closeModal directly. */
async function dismissModal() {
  const guard = window.__modalGuard;
  if (typeof guard === "function") {
    const question = guard();
    if (question && !(await ask(question, { title: "Unsaved changes", ok: "Discard changes", danger: true }))) return;
  } else if (modalIsOpen() && modalChanged()) {
    const discard = await ask(`Discard the changes to ${$("#mtitle").textContent}?`,
      { title: "Unsaved changes", ok: "Discard changes", cancel: "Keep editing", danger: true });
    if (!discard) return;
  }
  if (MODAL_STACK.length) return modalBack();
  closeModal();
}
function closeModal(updateRoute = true) {
  window.dialogRevision = (window.dialogRevision || 0) + 1;
  if (window.fileManagerDismiss) window.fileManagerDismiss();
  if (window.snapshotFilesDismiss) window.snapshotFilesDismiss();
  if (window.selfDataClose) window.selfDataClose();
  if (window.vmConsoleDismiss) window.vmConsoleDismiss();
  window.__modalGuard = null;
  MODAL_EDITS = new Map();
  MODAL_STACK.length = 0;
  MODAL_FOCUS = null;
  MODAL_HEARD = { title: null, news: "" };
  if ($("#mstatus")) $("#mstatus").textContent = "";
  paintModalBack();
  $("#modal").classList.add("hidden");
  const opener = MODAL_OPENER; MODAL_OPENER = null; restoreFocus(opener);
  // Its polls (logs, a job, a rollout) stop, and the read each has running is cancelled (#983).
  window.UI?.stopPolls?.();
  window.__logTimer = null; window.__updateTimer = null; window.__reclassTimer = null;
  if (window.__consoleSocket) { window.__consoleSocket.close(); window.__consoleSocket = null; }
  if (window.__consoleResize) { window.__consoleResize.disconnect(); window.__consoleResize = null; }
  // A node's terminal: closing it ends the session, and its helper goes.
  if (window.__nodeSocket) { window.__nodeSocket.close(); window.__nodeSocket = null; }
  if (window.__nodeTermResize) { window.__nodeTermResize.disconnect(); window.__nodeTermResize = null; }
  if (window.__nodeTerm) { try { window.__nodeTerm.dispose(); } catch (_) { /* already gone */ } window.__nodeTerm = null; }
  if (updateRoute && window.clearModalRoute) window.clearModalRoute();
  // Something a dialog did changed the page behind it (a rollout finished): show it now.
  if (window.__repaintAfterModal) { const repaint = window.__repaintAfterModal; window.__repaintAfterModal = null; try { repaint(); } catch (_) { /* the next refresh shows it */ } }
}

// Node only (tests): the same names, for require(). The browser has no `module`.
if (typeof module === "object" && module.exports) module.exports = {
  toast, liftToasts, modal, setModalTitle, dialogShape, syncDialogHead, PROSE_CHARS, PROSE, condenseDialogProse, dialogOutline, dialogRequirement, syncDialogRequirement,
  MODAL_OPENER, MODAL_FOCUSABLE, focusModal, restoreFocus, MODAL_FOCUS, MODAL_HEARD, dialogShown, dialogWords, keepDialogFocus, dialogNews, announceDialogNews, MODAL_EDITS, MODAL_UNKNOWN,
  fieldValue, noteModalField, modalChanged, modalHeadHeight, MODAL_STACK, modalIsOpen, pushModal, childModal,
  modalBack, paintModalBack, LAYOUT_DEFAULT, viewLayout, askDialog, dismissModal, closeModal
};
