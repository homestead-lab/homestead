/* Homestead core: the shared tooltip, row actions and table sorting. A classic script, loaded right after core.js (#911). */
/* ---------------- shared, viewport-safe tooltips ---------------- */
let tooltipOwner = null;
function tooltipTarget(node) {
  return node instanceof Element ? node.closest("[data-tip],[title]") : null;
}
function hideTooltip(owner) {
  if (owner && owner !== tooltipOwner) return;
  const bubble = $("#uiTooltip");
  if (bubble) bubble.hidden = true;
  if (tooltipOwner) tooltipOwner.removeAttribute("aria-describedby");
  tooltipOwner = null;
}
function showTooltip(owner) {
  if (!owner) return;
  const nativeTitle = owner.getAttribute("title");
  if (nativeTitle && !owner.dataset.tip) owner.dataset.tip = nativeTitle;
  if (nativeTitle) owner.removeAttribute("title");
  const message = owner.dataset.tip;
  if (!message) return;

  let bubble = $("#uiTooltip");
  if (!bubble) {
    bubble = document.createElement("div");
    bubble.id = "uiTooltip";
    bubble.className = "uitooltip";
    bubble.setAttribute("role", "tooltip");
    document.body.appendChild(bubble);
  }
  hideTooltip();
  tooltipOwner = owner;
  owner.setAttribute("aria-describedby", "uiTooltip");
  if (!owner.getAttribute("aria-label") && owner.matches(".iconbtn")) owner.setAttribute("aria-label", message);
  bubble.textContent = message;
  bubble.hidden = false;

  const rect = owner.getBoundingClientRect();
  const gap = 9;
  const margin = 10;
  const width = bubble.offsetWidth;
  const height = bubble.offsetHeight;
  const left = Math.max(margin, Math.min(rect.left + rect.width / 2 - width / 2, window.innerWidth - width - margin));
  const above = rect.top - height - gap;
  const top = above >= margin ? above : Math.min(window.innerHeight - height - margin, rect.bottom + gap);
  bubble.style.left = Math.round(left) + "px";
  bubble.style.top = Math.round(Math.max(margin, top)) + "px";
}
/* ---------------- hover cards ---------------- */
// design.md "Hover cards": an element marked data-card="kind|key" shows a card
// that HOVER_CARDS[kind](key, element) builds, when the pointer rests on it,
// when it takes keyboard focus, or when it is tapped on a phone. The card is
// built only then, never for every row, and stays while the pointer is over it
// so its link can be clicked. With no builder, or nothing built, the element's
// plain tooltip (data-tip) is shown instead.
const HOVER_CARDS = {};
const CARD_DELAY = 350;
const CARD_LINGER = 220;
let cardOwner = null;
let cardTimer = 0;
let cardHideTimer = 0;
function cardTarget(node) {
  const owner = node instanceof Element ? node.closest("[data-card]") : null;
  return owner && HOVER_CARDS[String(owner.dataset.card).split("|")[0]] ? owner : null;
}
function cardFor(owner) {
  const [kind, ...key] = String(owner?.dataset.card || "").split("|");
  try { return HOVER_CARDS[kind] ? HOVER_CARDS[kind](key.join("|"), owner) || "" : ""; } catch (e) { return ""; }
}
function hideCard(owner) {
  if (owner && owner !== cardOwner) return;
  clearTimeout(cardTimer); clearTimeout(cardHideTimer);
  const el = $("#uiCard");
  if (el) el.hidden = true;
  if (cardOwner) cardOwner.removeAttribute("aria-describedby");
  cardOwner = null;
}
function lingerCard() { clearTimeout(cardHideTimer); cardHideTimer = setTimeout(() => hideCard(), CARD_LINGER); }
function showCard(owner) {
  clearTimeout(cardTimer); clearTimeout(cardHideTimer);
  const html = cardFor(owner);
  if (!html) { showTooltip(owner); return false; }
  hideTooltip();
  let el = $("#uiCard");
  if (!el) {
    el = document.createElement("div");
    el.id = "uiCard";
    el.className = "uicard";
    el.setAttribute("role", "dialog");
    el.addEventListener("pointerenter", () => clearTimeout(cardHideTimer));
    el.addEventListener("pointerleave", lingerCard);
    document.body.appendChild(el);
  }
  cardOwner = owner;
  // A link in the card is about its element's cluster, as a click in its row is (fleet.js).
  const cluster = owner.closest("[data-cluster]")?.dataset.cluster;
  if (cluster) el.dataset.cluster = cluster; else delete el.dataset.cluster;
  owner.setAttribute("aria-describedby", "uiCard");
  el.setAttribute("aria-label", owner.getAttribute("aria-label") || owner.textContent.trim().slice(0, 80) || "Details");
  el.innerHTML = html;
  el.hidden = false;
  // Under the element where there is room, above it where there is not.
  const rect = owner.getBoundingClientRect(), gap = 8, margin = 10;
  const width = el.offsetWidth, height = el.offsetHeight;
  const left = Math.max(margin, Math.min(rect.left, window.innerWidth - width - margin));
  const below = rect.bottom + gap;
  const top = below + height <= window.innerHeight - margin ? below : Math.max(margin, rect.top - height - gap);
  el.style.left = Math.round(left) + "px";
  el.style.top = Math.round(top) + "px";
  return true;
}
// A repaint or a new page can remove the element a tooltip belongs to, and no
// browser then says the pointer left it; Firefox does not say focus left it
// either. So the tooltip goes as soon as anything notices its element is gone (#834).
function dropOrphanTooltip() {
  if (tooltipOwner && !tooltipOwner.isConnected) hideTooltip();
  if (cardOwner && !cardOwner.isConnected) hideCard();
}
window.dropOrphanTooltip = dropOrphanTooltip;
window.HOVER_CARDS = HOVER_CARDS;
window.showCard = showCard;
window.hideCard = hideCard;
// A phone has no hover, and a touch ends with a pointerout as the finger lifts, so
// touches are handled on pointerdown alone. A tap on something that opens a page,
// a sidebar or a menu does that, with no tooltip naming it; a press and hold
// shows its card instead. A tap on a status or a figure that does nothing else
// shows its card or tooltip, which stays until the next tap elsewhere.
const CARD_HOLD = 450;
const TAP_ACTION = "button:not(:disabled),a[href],[onclick],[role=button],summary,select,input,textarea";
let lastTouch = -Infinity;
let holdTimer = 0;
let holdFrom = null;
let heldCard = null;
const tapActs = el => !!el?.closest(TAP_ACTION);
const touchedRecently = () => performance.now() - lastTouch < 800;
function endHold() { clearTimeout(holdTimer); holdFrom = null; }
function touchDown(e, card) {
  lastTouch = performance.now();
  heldCard = null;
  endHold();
  if (tooltipOwner && !tooltipOwner.contains(e.target)) hideTooltip();
  if (card) {
    if (card === cardOwner) return;
    if (!tapActs(card)) { showCard(card); return; }
    holdFrom = [e.clientX, e.clientY];
    holdTimer = setTimeout(() => { holdFrom = null; if (card.isConnected && showCard(card)) heldCard = card; }, CARD_HOLD);
    return;
  }
  const owner = tooltipTarget(e.target);
  if (owner && !tapActs(owner)) showTooltip(owner);
}
document.addEventListener("pointerover", e => {
  dropOrphanTooltip();
  if (e.pointerType === "touch") return;
  const card = cardTarget(e.target);
  if (card) {
    if (card === cardOwner) { clearTimeout(cardHideTimer); return; }
    if (!card.contains(e.relatedTarget)) { clearTimeout(cardTimer); cardTimer = setTimeout(() => card.isConnected && showCard(card), e.pointerType === "touch" ? 0 : CARD_DELAY); }
    return;
  }
  const owner = tooltipTarget(e.target);
  if (owner && !owner.contains(e.relatedTarget)) showTooltip(owner);
});
document.addEventListener("pointermove", e => {
  dropOrphanTooltip();
  if (holdFrom && Math.hypot(e.clientX - holdFrom[0], e.clientY - holdFrom[1]) > 10) endHold();
}, { passive: true });
document.addEventListener("pointerup", endHold);
document.addEventListener("pointercancel", endHold);
// The tap that ends a press and hold only showed the card, so the row's own
// action does not run as well.
document.addEventListener("click", e => {
  if (heldCard && heldCard.contains(e.target)) { e.preventDefault(); e.stopImmediatePropagation(); }
  heldCard = null;
}, true);
document.addEventListener("contextmenu", e => { if (touchedRecently() && cardTarget(e.target)) e.preventDefault(); });
document.addEventListener("pointerout", e => {
  dropOrphanTooltip();
  if (e.pointerType === "touch") return;
  const card = cardTarget(e.target);
  if (card && !card.contains(e.relatedTarget)) {
    clearTimeout(cardTimer);
    if (card === cardOwner && !$("#uiCard")?.contains(e.relatedTarget)) lingerCard();
  }
  if (tooltipOwner && tooltipOwner.contains(e.target) && !tooltipOwner.contains(e.relatedTarget)) hideTooltip(tooltipOwner);
});
// A tap anywhere but the card or its element closes the card.
document.addEventListener("pointerdown", e => {
  const inside = $("#uiCard")?.contains(e.target);
  const card = cardTarget(e.target);
  if (cardOwner && !inside && card !== cardOwner) hideCard();
  if (e.pointerType === "touch" && !inside) touchDown(e, card);
});
document.addEventListener("keydown", e => { if (e.key === "Escape" && cardOwner) hideCard(); });
document.addEventListener("focusin", e => {
  if ($("#uiCard")?.contains(e.target)) { clearTimeout(cardHideTimer); return; }
  // Focus that follows a tap was handled by the tap.
  if (touchedRecently()) return;
  const card = cardTarget(e.target);
  if (card) { showCard(card); return; }
  showTooltip(tooltipTarget(e.target));
});
document.addEventListener("focusout", e => {
  if (cardOwner && (cardOwner.contains(e.target) || $("#uiCard")?.contains(e.target))) lingerCard();
  if (tooltipOwner && tooltipOwner.contains(e.target)) hideTooltip(tooltipOwner);
});
window.addEventListener("scroll", () => { hideTooltip(); hideCard(); }, true);
window.addEventListener("resize", () => { hideTooltip(); hideCard(); });

/* ---------------- keyboard reach for tooltips (deep sweep 13-7) ---------------- */
// A tooltip on text, a time or a bar of uptime sits on an element with no tab stop, so a keyboard
// or screen-reader user never reaches it. Every such element gets a tab stop here, in one place, so
// the roughly 125 that exist and the ones added later are all reachable. Focus already shows the
// tooltip (focusin above) and points aria-describedby at it, so an element with words of its own
// needs nothing more, and one without words (a day of uptime) gets the tip as its label, as an image.
// One stop per row: an element inside one that has a stop gets none (a strip, not each of its days).
// An element that is, sits in or holds a control is left alone: the control is the stop.
// paintWatcher and the observer below only ever write what differs, so a quiet page stays quiet,
// and core-paint.js's syncAttrs keeps these marks through a repaint (the page's own markup has none).
const REACH_NATIVE = new Set(["A", "BUTTON", "INPUT", "SELECT", "TEXTAREA", "SUMMARY", "IFRAME", "AUDIO", "VIDEO"]);
const REACH_ROLES = new Set(["button", "link", "menuitem", "tab", "checkbox", "radio", "switch", "option", "textbox", "combobox", "slider"]);
const REACH_GENERIC = new Set(["SPAN", "DIV", "I", "B", "EM", "STRONG", "SMALL", "P", "CODE", "TIME"]);
const REACH_SKIP = new Set(["HTML", "HEAD", "BODY", "TITLE", "META", "LINK", "STYLE", "SCRIPT", "TABLE", "TBODY", "THEAD", "TR"]);
// Whether a reader can already tab to it: what the tap code treats as acting (TAP_ACTION) and the roles that act.
// A tabindex this code set (data-tip-reach) is not a reason to leave the element alone.
function takesFocus(el, ours = false) {
  // A tabindex other than the "0" this code writes is the page's own (a -1 stays -1).
  if ((el.hasAttribute("tabindex") && !(ours && el.getAttribute("tabindex") === "0")) || el.hasAttribute("contenteditable") || el.hasAttribute("onclick")) return true;
  if (REACH_ROLES.has(el.getAttribute("role"))) return true;
  const name = el.nodeName.toUpperCase();
  if (name === "A") return el.hasAttribute("href");
  return REACH_NATIVE.has(name);
}
function holdsFocusable(el) {
  return [...(el.childNodes || [])].some(kid => kid.nodeType === 1 && (takesFocus(kid, kid.hasAttribute("data-tip-reach")) || holdsFocusable(kid)));
}
// Inside a control or an element with a stop of its own (ours included: the outer one wins).
function insideFocusable(el) {
  for (let n = el.parentNode; n && n.nodeType === 1; n = n.parentNode) if (takesFocus(n)) return true;
  return false;
}
function hiddenFromReaders(el) {
  for (let n = el; n && n.nodeType === 1; n = n.parentNode) if (n.getAttribute("aria-hidden") === "true" || n.hasAttribute("hidden")) return true;
  return false;
}
// Set an attribute only when it differs: a write of the same value still queues a mutation record.
function putAttr(el, name, value) { if (el.getAttribute(name) !== value) el.setAttribute(name, value); }
function dropAttr(el, name) { if (el.hasAttribute(name)) el.removeAttribute(name); }
function unreachTooltip(el) {
  const own = el.getAttribute("data-tip-reach");
  if (own === null) return;
  if (own && el.getAttribute("aria-label") === own) dropAttr(el, "aria-label");
  if (own && el.getAttribute("role") === "img") dropAttr(el, "role");
  if (el.getAttribute("tabindex") === "0") dropAttr(el, "tabindex");
  dropAttr(el, "data-tip-reach");
}
function reachTooltip(el) {
  const tip = String(el.getAttribute("data-tip") || el.getAttribute("title") || "").trim();
  const name = el.nodeName.toUpperCase();
  const skip = !tip || REACH_SKIP.has(name) || el.id === "uiTooltip" || el.id === "uiCard" || hiddenFromReaders(el)
    || takesFocus(el, el.hasAttribute("data-tip-reach")) || insideFocusable(el) || holdsFocusable(el);
  if (skip) return unreachTooltip(el);
  const own = el.getAttribute("data-tip-reach");
  const wordless = !(el.textContent || "").trim();
  if (wordless) {
    if (!el.hasAttribute("aria-label") || el.getAttribute("aria-label") === own) putAttr(el, "aria-label", tip);
    if (!el.hasAttribute("role") && REACH_GENERIC.has(name)) putAttr(el, "role", "img");
  } else if (own) {
    if (el.getAttribute("aria-label") === own) dropAttr(el, "aria-label");
    if (el.getAttribute("role") === "img") dropAttr(el, "role");
  }
  putAttr(el, "tabindex", "0");
  putAttr(el, "data-tip-reach", wordless ? tip : "");
  // Its parts go back to the row's one stop (they may have been reached before this one was).
  el.querySelectorAll("[data-tip-reach]").forEach(unreachTooltip);
}
function reachTooltips(root = document) {
  if (!root || typeof root.querySelectorAll !== "function") return;
  if (root.nodeType === 1 && (root.hasAttribute("data-tip") || root.hasAttribute("title") || root.hasAttribute("data-tip-reach"))) reachTooltip(root);
  // First what was marked and may have lost its tip, so its parts are free to be reached below.
  root.querySelectorAll("[data-tip-reach]").forEach(reachTooltip);
  root.querySelectorAll("[data-tip]").forEach(reachTooltip);
  root.querySelectorAll("[title]").forEach(reachTooltip);
}
window.reachTooltips = reachTooltips;
// Run on what a paint or a dialog adds (or a morph strips), once per frame, over the changed parts only.
if (typeof MutationObserver === "function" && typeof document !== "undefined" && document.body) {
  const pending = new Set();
  let queued = false;
  const flush = () => { queued = false; const roots = [...pending]; pending.clear(); roots.forEach(root => root.isConnected && reachTooltips(root)); };
  const later = typeof requestAnimationFrame === "function" ? requestAnimationFrame : fn => setTimeout(fn, 16);
  new MutationObserver(records => {
    records.forEach(r => {
      if (r.type === "childList") {
        r.addedNodes.forEach(n => { if (n.nodeType === 1) pending.add(n); });
        // Words added to or taken from a wordless element change what it needs.
        if (r.target.nodeType === 1) pending.add(r.target);
      } else if (r.target.nodeType === 1) pending.add(r.target);
    });
    if (pending.size && !queued) { queued = true; later(flush); }
  }).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["data-tip", "title", "tabindex", "aria-label", "aria-hidden", "hidden"] });
  reachTooltips(document.body);
}

const ACTION_ICONS = [
  [/^logs?\b/, "log"], [/^console\b/, "console"], [/^edit\b/, "edit"], [/^(move|migrate)\b/, "move"],
  [/^(restart|reboot)\b/, "restart"], [/^(delete|remove)\b/, "trash"],
  [/^start\b/, "play"], [/^(stop|shut down)\b/, "stop"],
  [/^rollback\b/, "rollback"], [/^update\b/, "update"],
];
function enhanceActions(root = document) {
  labelStackTables(root);
  sortTables(root);
  $$("button.btn", root).forEach(button => {
    // A row's one labelled action is its words alone (design.md "Resource list").
    if ($(".btnicon", button) || button.dataset.plain) return;
    const label = button.textContent.trim().replace(/^[＋↻←]+\s*/, "").toLowerCase();
    const match = ACTION_ICONS.find(([pattern]) => pattern.test(label));
    if (match) button.insertAdjacentHTML("afterbegin", icon(match[1]));
  });
}
window.enhanceActions = enhanceActions;

/* A table marked "stack" turns each row into a small card on a phone, and each
   cell needs its column's name to make sense on its own there. The headings
   already say it, so each cell is labelled from them rather than by hand. */
function labelStackTables(root = document) {
  $$("table.stack", root).forEach(table => {
    const heads = $$("thead th", table).map(th => th.textContent.trim());
    const rows = $$("tbody tr", table).map(row => {
      let column = 0;
      return [...row.children].map(cell => {
        const span = +cell.getAttribute("colspan") || 1, at = column;
        column += span;
        return [cell, span, at];
      });
    });
    // On a phone cells sit two to a line; a long one - a message, a path -
    // takes the whole line rather than wrapping to a word a line. Decided
    // for the column, not the cell, so every card in the list is laid out
    // alike: one long value would otherwise move its row's fields around.
    const wide = new Set();
    // Its words as they read: chips side by side are separate words, not one.
    const words = cell => { const parts = [], walk = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT); let n;
      while ((n = walk.nextNode())) if (n.textContent.trim()) parts.push(n.textContent.trim());
      return parts.join(" "); };
    rows.flat().forEach(([cell, span, at]) => {
      const text = words(cell);
      if (span === 1 && at > 0 && (text.length > 34 || (text.length > 18 && !/\s/.test(text)))) wide.add(at);
    });
    rows.flat().forEach(([cell, span, at]) => {
      if (span === 1 && !cell.hasAttribute("data-label")) cell.dataset.label = heads[at] || "";
      if (span === 1 && wide.has(at)) cell.dataset.wide = "";
    });
    // A card's actions - a Remove, a Snapshots, a "..." - sit beside its
    // title on a phone rather than on a line of their own, when they fit:
    // the title keeps their width clear (--acts), estimated from the labels.
    rows.forEach(cells => {
      const last = cells[cells.length - 1];
      if (!last || cells.length < 2) return;
      const [cell, span] = last;
      if (span !== 1 || cell.dataset.label !== "") return;
      const controls = [...cell.querySelectorAll("button, a.btn, .btn, details.actionmenu > summary")].filter(c => !c.closest(".actionmenu-pop"));
      const loose = [...cell.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
      if (!controls.length || controls.length > 3 || loose) return;
      const width = controls.reduce((sum, c) => {
        const text = c.textContent.trim().replace(/^[＋↻←]+\s*/, "");
        return sum + (text ? text.length * 7.2 + 28 : 34) + (c.querySelector("svg") || /^(delete|remove|edit|logs?|console|move|restart|start|stop|update|rollback)/i.test(text) ? 18 : 0);
      }, 0) + (controls.length - 1) * 8;
      if (width > 200) return;
      cell.dataset.top = "";
      cell.parentElement.style.setProperty("--acts", `${Math.ceil(width)}px`);
    });
  });
}

/* A table marked data-sort="<name>" sorts by whichever heading the reader
   clicks, and remembers it per table in this browser. Rows are put in order as
   each render is built, before it is compared with the page, so a live refresh
   keeps the reader's order instead of shuffling back. A cell's data-sort gives
   the value to compare when its text is not it (a ratio, a size in bytes). */
const SORT_UNITS = { "": 1, "%": 1, b: 1, kb: 1e3, mb: 1e6, gb: 1e9, tb: 1e12, kib: 1024, mib: 1024 ** 2,
  gib: 1024 ** 3, tib: 1024 ** 4 };
function sortState(name) {
  try { return JSON.parse(localStorage.getItem(`homestead.sort.${name}`) || "null"); } catch (e) { return null; }
}
function sortValue(cell) {
  if (!cell) return null;
  const given = cell.dataset.sort;
  const text = (given ?? cell.textContent).trim();
  if (!text || text === "—") return null;
  if (given !== undefined && given !== "" && Number.isFinite(+given)) return +given;
  const size = text.match(/^(-?\d+(?:[.,]\d+)?)\s*(%|[kmgt]i?b|b)?(?:\s|$)/i);
  if (size) return parseFloat(size[1].replace(",", ".")) * (SORT_UNITS[(size[2] || "").toLowerCase()] || 1);
  return text.toLowerCase();
}
function sortRows(table) {
  const state = sortState(table.dataset.sort);
  const heads = $$("thead th", table);
  heads.forEach((th, index) => {
    if (!th.textContent.trim() || th.hasAttribute("data-nosort")) return;
    th.classList.add("sortable");
    // A tab stop at every width (deep sweep 13-5): the Sort by menu is shown on phones only.
    // An attribute, not a button inside: a paint does not watch attributes (core-paint.js).
    th.setAttribute("tabindex", "0");
    th.dataset.col = index;
    th.setAttribute("aria-sort", state && state.col === index ? (state.dir > 0 ? "ascending" : "descending") : "none");
  });
  sortBar(table, heads, state);
  if (!state || !heads[state.col]) return;
  // A table in sections (a heading body, then its rows) sorts each on its own.
  [...table.tBodies].filter(body => !body.classList.contains("grouphead")).forEach(body => sortBody(body, heads, state));
}
function firstDataRow(table) {
  const width = $$("thead th", table).length;
  for (const body of table.tBodies) for (const row of body.rows) if (row.cells.length === width) return row;
  return null;
}
function sortBody(body, heads, state) {
  const rows = [...body.rows];
  const keyed = rows.filter(row => !row.dataset.detailFor && row.cells.length === heads.length);
  const rest = rows.filter(row => row.cells.length !== heads.length && !row.dataset.detailFor);
  const details = new Map(rows.filter(row => row.dataset.detailFor).map(row => [row.dataset.detailFor, row]));
  keyed.map((row, at) => ({ row, at, value: sortValue(row.cells[state.col]) }))
    .sort((a, b) => {
      // Empty cells go last whichever way the column is sorted.
      if (a.value === null || b.value === null) return (a.value === null) - (b.value === null) || a.at - b.at;
      const order = typeof a.value === "number" && typeof b.value === "number" ? a.value - b.value
        : String(a.value).localeCompare(String(b.value), undefined, { numeric: true });
      return order * state.dir || a.at - b.at;
    })
    .concat(rest.map(row => ({ row })))
    .forEach(({ row }) => {
      body.appendChild(row);
      const detail = details.get(row.dataset.rowKey);
      if (detail) body.appendChild(detail);
    });
}
/* On a phone a stacked table has no headings to click, so it gets a menu. */
function sortBar(table, heads, state) {
  if (!table.classList.contains("stack")) return;
  const wrap = table.closest(".card") || table.parentElement;
  // A Settings card is a grid item its section shows or hides, so the menu
  // goes inside the card, above the table, and is hidden with it.
  const anchor = wrap.parentElement?.classList.contains("settings-grid") ? (table.closest(".tblwrap") || table) : wrap;
  const collection = table.closest("[data-collection]");
  const target = table.dataset.sortControls;
  const selector = target ? `[data-sort-controls="${CSS.escape(target)}"].sortbar` : "";
  // A collection can put the standard sort controls inside its Options
  // menu. An open menu is portalled out of the collection into the page.
  let bar = target && (collection?.querySelector(selector) ||
    (collection?.isConnected && document.querySelector(`.actionmenu-portal ${selector}`)));
  bar ||= anchor.previousElementSibling;
  if (!bar || !bar.classList.contains("sortbar")) {
    bar = document.createElement("div");
    bar.className = "sortbar";
    anchor.before(bar);
  }
  const options = heads.map((th, index) => th.classList.contains("sortable")
    ? `<option value="${index}" ${state && state.col === index ? "selected" : ""}>${esc(th.textContent.replace(/[↑↓]/g, "").trim())}</option>` : "").join("");
  bar.innerHTML = `<label>Sort by <select data-sort-for="${esc(table.dataset.sort)}">
      <option value="" ${state ? "" : "selected"}>as listed</option>${options}</select></label>
    ${state ? `<button class="btn sm" data-sort-flip="${esc(table.dataset.sort)}">${state.dir > 0 ? "↑ ascending" : "↓ descending"}</button>` : ""}`;
}
function saveSort(name, state) {
  try {
    if (state) localStorage.setItem(`homestead.sort.${name}`, JSON.stringify(state));
    else localStorage.removeItem(`homestead.sort.${name}`);
  } catch (e) { /* this visit only */ }
  const table = document.querySelector(`table[data-sort="${CSS.escape(name)}"]`);
  if (table) { if (!state) refresh(true); else sortRows(table); }
}
document.addEventListener("change", event => {
  const select = event.target.closest("select[data-sort-for]");
  if (!select) return;
  const col = select.value === "" ? null : +select.value;
  const table = document.querySelector(`table[data-sort="${CSS.escape(select.dataset.sortFor)}"]`);
  const numeric = col !== null && table && typeof sortValue(firstDataRow(table)?.cells[col]) === "number";
  saveSort(select.dataset.sortFor, col === null ? null : { col, dir: numeric ? -1 : 1 });
});
document.addEventListener("click", event => {
  const flip = event.target.closest("[data-sort-flip]");
  if (!flip) return;
  const current = sortState(flip.dataset.sortFlip);
  if (current) saveSort(flip.dataset.sortFlip, { col: current.col, dir: -current.dir });
});
function sortTables(root = document) {
  $$("table[data-sort]", root).forEach(sortRows);
}
document.addEventListener("click", event => {
  const th = event.target.closest("table[data-sort] th.sortable");
  if (!th) return;
  const table = th.closest("table");
  const col = +th.dataset.col, current = sortState(table.dataset.sort);
  // Numbers read best biggest first; names from A.
  const firstRow = firstDataRow(table);
  const numeric = typeof sortValue(firstRow?.cells[col]) === "number";
  const dir = current && current.col === col ? -current.dir : numeric ? -1 : 1;
  saveSort(table.dataset.sort, { col, dir });
});

/* Enter or Space on a focused sortable heading sorts as a click does. */
document.addEventListener("keydown", event => {
  if (event.key !== "Enter" && event.key !== " ") return;
  const th = event.target?.closest?.("table[data-sort] th.sortable");
  if (!th || th !== event.target) return;
  event.preventDefault();
  th.click();
});

// Node only (tests): the same names, for require(). The browser has no `module`.
if (typeof module === "object" && module.exports) module.exports = {
  tooltipOwner, tooltipTarget, hideTooltip, showTooltip, HOVER_CARDS, CARD_DELAY, CARD_LINGER, cardOwner, cardTimer, cardHideTimer,
  cardTarget, cardFor, hideCard, lingerCard, showCard, dropOrphanTooltip, CARD_HOLD, TAP_ACTION, lastTouch, holdTimer,
  holdFrom, heldCard, tapActs, touchedRecently, endHold, touchDown,
  REACH_NATIVE, REACH_ROLES, REACH_GENERIC, REACH_SKIP, takesFocus,
  holdsFocusable, insideFocusable, hiddenFromReaders, putAttr, dropAttr, unreachTooltip, reachTooltip, reachTooltips, ACTION_ICONS, enhanceActions,
  labelStackTables, SORT_UNITS, sortState, sortValue, sortRows, firstDataRow, sortBody, sortBar, saveSort,
  sortTables
};
