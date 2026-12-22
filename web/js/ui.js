/* Shared application components.

   Every dialog is built from these, so they all read the same way and all
   work on a phone. docs/design.md says when to use which; in short:

     UI.lead        the one or two sentences that open a dialog
     UI.callout     the one thing that needs attention - at most one per dialog
     UI.section     a titled group of content
     UI.facts       label and value pairs
     UI.checklist   checks and their results
     UI.steps       a numbered guide, or where a long job has got to
     UI.progress    a bar for work under way
     UI.meter       how full something is, now and after a change
     UI.table       rows of items; on a phone each row becomes a card
     UI.more        detail most people do not need, behind a disclosure
     UI.ack         the confirmation a risky action needs
     UI.fields      a grid of form fields, one column on a phone
     UI.field       one labelled form control, with help beneath
     UI.quantity    a CPU or memory amount, with its unit
     UI.chip        a short status label: tone from one set, size "slim" in dense rows
     UI.button      a button
     UI.actions     one footer: dismissal left, primary action last on the right
     UI.sectionForm section rail, phone selector, mounted panes and footer
     UI.masterDetail grouped list and a selected detail, stacked on phones
     UI.reviewFlow  review, then apply: the state behind a review dialog (no HTML)
     UI.dialog      a whole dialog from one spec, in one of five shapes (below)
     UI.head        what a dialog acts on, for its header, in a body not built by UI.dialog

   and for pages:

     UI.pageHeader  page title, summary and actions
     UI.moduleHeader shared card title, summary and actions
     UI.settingsCard Settings topic, save scope and content
     UI.workspace   section navigation and responsive page content
     UI.stats       a row of stat cards: a figure each, two to a row on a phone
     UI.guide       how a page works, collapsed - in place of notes at its top

   Each returns HTML, escaped where it takes plain text: arguments named
   *Html are inserted as they are. */
/* The first visible control in some HTML, given an id when it has none, so a
   label can name it: returns [html, id], or [html, ""] with no control. */
let CONTROL_IDS = 0;
function withControlId(html) {
  const s = String(html ?? "");
  const tag = [...s.matchAll(/<(input|select|textarea)\b[^>]*>/g)].map(m => m[0]).find(t => !/\stype="?hidden/.test(t));
  if (!tag) return [s, ""];
  const has = tag.match(/\sid="([^"]+)"/);
  if (has) return [s, has[1]];
  const id = `field-c${++CONTROL_IDS}`;
  return [s.replace(tag, tag.replace(/^<(input|select|textarea)\b/, `<$1 id="${id}"`)), id];
}

const UI = (() => {
  const text = value => esc(value ?? "");
  const TONES = new Set(["info", "ok", "warn", "bad"]);
  const TONE_ALIASES = { good: "ok", crit: "bad", danger: "bad" };
  const tone = value => (TONES.has(value) ? value : TONE_ALIASES[value] || "info");
  const TONE_ICON = { info: "info", ok: "check", warn: "alert", bad: "alert" };
  const svg = name => `<svg class="ui-icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;

  /* Who did something, as Homestead records it, in words. A person relayed by a
     linked Homestead is fleet:<handle>:<name>, that Homestead's own call
     fleet:<handle>, an API key api-key:<name>, and an agent request run on
     approval approving:<key>:<name>. Plain text: escape it where it is shown.
     A name may come from a linked Homestead, so it is read at most WHO_DEPTH
     levels deep (the rest is shown as recorded), and reading it never throws:
     the server's homestead_fleet.words follows the same rules. */
  const WHO_DEPTH = 3;
  const fleetName = handle => (typeof FLEET !== "undefined" && FLEET.view?.members || []).find(m => m.handle === handle)?.name || handle;
  const whoAt = (s, depth) => {
    if (depth >= WHO_DEPTH) return s;
    const rest = s.slice(s.indexOf(":") + 1), cut = rest.indexOf(":");
    if (s.startsWith("api-key:")) return `API key ${rest}`;
    if (s.startsWith("approving:") && cut > 0) return `${whoAt(rest.slice(cut + 1), depth + 1)} approving ${rest.slice(0, cut)}`;
    if (!s.startsWith("fleet:")) return s;
    return cut < 0 || cut === rest.length - 1 ? fleetName(cut < 0 ? rest : rest.slice(0, cut))
      : `${whoAt(rest.slice(cut + 1), depth + 1)} (via ${fleetName(rest.slice(0, cut))})`;
  };
  const who = name => {
    const s = String(name ?? "");
    try { return whoAt(s, 0); } catch { return s; }
  };

  /* The opening sentences: what this dialog does, plainly. */
  const lead = html => `<p class="ui-lead">${html}</p>`;

  /* A warning or an error reads as one short line; the rest waits behind
     More (design.md, Notices). The short line is the first sentence: the
     text up to the first ". " or "; " outside a tag, once the whole is
     longer than SHORT_CHARS. It works on HTML, so escaped names and inline
     markup survive, and on {short, more} from the server as it is. */
  const SHORT_CHARS = 90;
  const visible = html => String(html ?? "").replace(/<[^>]*>/g, "").replace(/&[#\w]+;/g, "x").replace(/\s+/g, " ").trim();
  const ABBREVIATED = /(?:\be\.g|\bi\.e|\betc|\bvs|\bapprox|\bincl|\bNo|\bv\d+(?:\.\d+)*)$/i;
  const capital = html => html.replace(/^([a-z])/, c => c.toUpperCase());
  const splitIssue = html => {
    const s = String(html ?? "").trim();
    if (visible(s).length <= SHORT_CHARS) return [s, ""];
    let depth = 0;
    for (let i = 0; i < s.length; i++) {
      const c = s[i];
      if (c === "<") {
        const end = s.indexOf(">", i);
        if (end < 0) break;
        const tag = s.slice(i, end + 1);
        if (tag.startsWith("</")) depth = Math.max(0, depth - 1);
        else if (!/\/>$|^<(?:br|img|input|hr|wbr)\b/i.test(tag)) depth++;
        i = end;
        continue;
      }
      if (depth || (c !== "." && c !== ";") || !/\s/.test(s[i + 1] || "")) continue;
      const before = s.slice(0, i);
      if (c === ";" && /&[#\w]+$/.test(before)) continue;
      if (c === "." && (ABBREVIATED.test(before) || !/^\s+["'(<0-9A-Z]/.test(s.slice(i + 1)))) continue;
      if (visible(before).length < 20) continue;
      const rest = s.slice(i + 1).trim();
      if (!visible(rest)) return [s, ""];
      return [`${before}.`, c === ";" ? capital(rest) : rest];
    }
    return [s, ""];
  };
  const issueParts = item => item && typeof item === "object"
    ? [text(item.short), text(item.more || "")]
    : splitIssue(item);
  /* A body that is only text, paragraphs or one plain list becomes concerns;
     anything with controls or structure of its own is left as written. */
  const BLOCK = /<(?:div|table|ol|button|input|select|textarea|details|pre|section|form|label|dl|figure|h\d)\b/i;
  const issuesOf = bodyHtml => {
    const s = String(bodyHtml ?? "").trim();
    if (!s || BLOCK.test(s) || /class="ui-issues?[\s"]/.test(s)) return null;
    const list = s.match(/^<ul\b[^>]*>([\s\S]*)<\/ul>$/i);
    if (list && !/<ul\b/i.test(list[1]) && !/<p\b/i.test(list[1])) {
      const items = list[1].split(/<\/li>\s*/i).map(part => part.replace(/^\s*<li\b[^>]*>/i, "").trim()).filter(Boolean);
      if (items.every(item => !/<li\b/i.test(item))) return { tag: "li", items };
      return null;
    }
    if (/<(?:ul|li)\b/i.test(s)) return null;
    if (/^<p\b/i.test(s)) {
      const items = s.split(/<\/p>\s*/i).map(part => part.replace(/^\s*<p\b[^>]*>/i, "").trim()).filter(Boolean);
      return items.some(item => /<p\b/i.test(item)) ? null : { tag: "p", items };
    }
    return /<p\b/i.test(s) ? null : { tag: "p", items: [s] };
  };
  /* A warning or an error is a summary bar (design.md, Notices): its
     heading - its own title, or "2 things to check" - and its first short
     line; opened, every concern in full. A bar with only one short line has
     nothing to open. The buttons that fix it stay under the bar, and a body
     with controls of its own stays open. Information and checks that passed
     read in full. parts: [[short, more]] as HTML, or null for such a body. */
  let NOTICE_KEYS = 0;
  const titleHtml = title => title && typeof title === "object" ? String(title.html ?? "") : text(title);
  const GENERIC = new Set(["", "Check first"]);
  const count = (n, tone) => tone === "bad" ? `${n} problem${n === 1 ? "" : "s"}` : `${n} warning${n === 1 ? "" : "s"}`;
  const lineHtml = ([short, more], tag) => `<${tag} class="ui-issue"><span class="ui-issue-short">${short}</span>${more ? `<span class="ui-issue-more"> ${more}</span>` : ""}</${tag}>`;
  const noticeInner = (t, title, parts, bodyHtml, groups) => {
    const heading = titleHtml(title);
    if (t !== "warn" && t !== "bad") {
      const body = parts ? (parts.length > 1 ? `<ul class="ui-list">${parts.map(p => lineHtml(p, "li")).join("")}</ul>` : lineHtml(parts[0], "p")) : bodyHtml;
      return `${heading ? `<b>${heading}</b>` : ""}${body ? `<div class="ui-callout-body">${body}</div>` : ""}`;
    }
    if (!parts) return `${heading ? `<b>${heading}</b>` : ""}${bodyHtml ? `<div class="ui-callout-body">${bodyHtml}</div>` : ""}`;
    let [head, headMore] = issueParts(heading), lines = parts;
    // No title of its own: one concern is its own heading; several are counted.
    if (!visible(head) || (t === "warn" && GENERIC.has(visible(head)) && lines.length)) {
      if (lines.length === 1) { [head, headMore] = lines[0]; lines = []; }
      else head = count(lines.length, t);
    }
    // A title of its own over several concerns says how many are inside.
    const counted = /^\d+ (warnings?|problems?)$/.test(visible(head));
    const tally = groups ? `<span class="ui-issue-counts">${groups.map(g => `<span class="${g.tone}">${text(g.count)}</span>`).join("")}</span>`
      : lines.length > 1 && !counted ? `<span class="ui-notice-count" aria-label="${lines.length} concerns">${lines.length}</span>` : "";
    const opens = !!headMore || lines.length > 1 || lines.some(([, more]) => more);
    // Nothing to open: the same bar, its one line read whole beside the heading.
    if (!opens) return `<div class="ui-notice-line ui-notice-whole"><b class="ui-notice-head">${head}</b>${lines.length ? `<span class="ui-notice-first ui-issue-short">${lines[0][0]}</span>` : ""}</div>`;
    const key = `notice:${visible(head).slice(0, 60) || ++NOTICE_KEYS}`;
    const list = groups ? groups.map(g => `<div class="ui-issue-group ${g.tone}"><strong>${text(g.label)}</strong>
      <ul class="ui-list ui-issues">${g.parts.map(p => lineHtml(p, "li")).join("")}</ul></div>`).join("")
      : lines.length > 1 ? `<ul class="ui-list ui-issues">${lines.map(p => lineHtml(p, "li")).join("")}</ul>` : lines.length ? lineHtml(lines[0], "p") : "";
    return `<details class="ui-notice" data-disclosure="${text(key)}"><summary><span class="ui-notice-line"><b class="ui-notice-head">${head}</b>${tally}`
      + `${lines.length ? `<span class="ui-notice-first">${lines[0][0]}</span>` : ""}</span><span class="ui-notice-chev" aria-hidden="true"></span></summary>`
      + `<div class="ui-callout-body">${headMore ? `<p class="ui-issue">${headMore}</p>` : ""}${list}</div></details>`;
  };
  const noticeBox = (kind, title, parts, bodyHtml, { className = "", id = "", attrs = "", actions = "", groups = null } = {}) => {
    const t = tone(kind);
    return `<div class="ui-callout ${t}${className ? ` ${text(className)}` : ""}"${id ? ` id="${text(id)}"` : ""} role="${t === "bad" || t === "warn" ? "alert" : "note"}"${attrs ? ` ${attrs}` : ""}>
      <span class="ui-callout-icon">${svg(TONE_ICON[t])}</span>
      <div>${noticeInner(t, title, parts, bodyHtml, groups)}${actions ? `<div class="ui-callout-actions">${actions}</div>` : ""}</div>
    </div>`;
  };

  /* One notice. tone: info | ok | warn | bad. Use warn and bad only for real
     risk; information that is merely useful is info, or goes in UI.more.
     A warning or an error is a summary bar (noticeInner). title is plain
     text, or {html} when it carries markup of its own; className, id and
     attrs go on the notice; actions is the HTML of the buttons that fix it,
     kept apart from the lines so they stay short. */
  const callout = (kind, title, bodyHtml = "", options = {}) => {
    const t = tone(kind), warning = t === "warn" || t === "bad";
    const found = warning ? issuesOf(bodyHtml) : null;
    // A title alone is a notice with no lines: its own first sentence heads it.
    const parts = found ? found.items.map(splitIssue) : warning && !String(bodyHtml ?? "").trim() ? [] : null;
    return noticeBox(t, title, parts, bodyHtml, options);
  };

  /* Several concerns as one notice (design.md: one per dialog): the worst
     tone, a line each. items: [[tone, text or {short, more}], ...]; "" when
     there are none. */
  const notices = (items, title = "", options = {}) => {
    const rows = (items || []).filter(([, said]) => said && (typeof said !== "object" || said.short));
    if (!rows.length) return "";
    // A failure reported in a status view need not prevent an action. Only
    // the review that owns the decision can identify a required change.
    const seen = new Set(), groups = [];
    for (const tone of ["bad", "warn", "info"]) {
      const parts = [];
      for (const [level, said] of rows) {
        if ((level === "bad" || level === "warn" ? level : "info") !== tone) continue;
        const pair = issueParts(typeof said === "object" ? said : text(said));
        const key = JSON.stringify(pair);
        if (seen.has(key)) continue;
        seen.add(key);
        parts.push(pair);
      }
      if (!parts.length) continue;
      const label = tone === "bad" ? (options.blocked ? "Required changes" : "Errors") : tone === "warn" ? "Warnings" : "Information";
      const unit = tone === "bad" ? (options.blocked ? "required" : "error") : tone === "warn" ? "warning" : "note";
      groups.push({ tone, parts, label, count: `${parts.length} ${unit}${parts.length === 1 || unit === "required" ? "" : "s"}` });
    }
    const mixed = groups.length > 1;
    const heading = mixed && GENERIC.has(title) ? (options.blocked ? "Action blocked" : "Review findings") : title;
    return noticeBox(groups[0].tone, heading, groups.flatMap(g => g.parts), "", {...options, groups:mixed ? groups : null});
  };

  const section = (title, bodyHtml, asideHtml = "") => `<section class="ui-section">
    ${title || asideHtml ? `<header><h4>${text(title)}</h4>${asideHtml ? `<div class="ui-section-aside">${asideHtml}</div>` : ""}</header>` : ""}
    ${bodyHtml}</section>`;

  /* Every fact carries an icon for what it is, so a panel of values can be
     scanned by shape: an address, a size, memory, a host. The icon comes from
     the label, the first pattern that matches; a third item in a pair names
     one instead. The order matters: "Host failure" is a risk before it is a
     host, "Last backup" a backup before it is a time. */
  const FACT_ICONS = [
    [/temperature|temp\b|°/i, "thermo"],
    [/memory|\bram\b/i, "memory"],
    [/fail|risk|error|problem|warning|blocked/i, "alert"],
    [/snapshot/i, "snapshot"],
    [/migration|\bmove/i, "move"],
    [/guest os|operating system|\bos\b/i, "vm"],
    [/strategy|restart|autostart/i, "power"],
    [/kernel|driver|firmware/i, "layers"],
    [/^access\b|access mode/i, "link"],
    [/backup|protect|restore|kept|retention|recycle/i, "shield"],
    [/\bcpu|vcpu|cores?\b/i, "chip"],
    [/hardware|gpu|device|usb|passthrough/i, "chip"],
    [/path|url|link|endpoint|nfs|smb|windows/i, "link"],
    [/address|\bip\b|virtual ip|\bvip|network|interface|subnet|gateway|dns|mac\b|route|vlan|bridge/i, "network"],
    [/\bports?\b|answers on/i, "port"],
    [/disk|volume|storage|space|capacity|free|filesystem|cop(y|ies)|replica|class\b|footprint/i, "disk"],
    [/^size$|^sizes?\b|each vm/i, "box"],
    [/\bvms?\b|machine/i, "vm"],
    [/host|node|server|placement/i, "node"],
    [/image|version|release|chart|kubernetes|harvester|homestead/i, "layers"],
    [/uptime|state|status|health|ready|running|\bcheck\b|probe|monitor/i, "pulse"],
    [/schedule|when|time|last|next|ago|date|created|expires|since|updated|taken|tried|checked/i, "clock"],
    [/user|owner|account|role|\bby\b|guests?/i, "user"],
    [/apps?\b|workload|container|pod|service/i, "box"],
    [/log|event|activity/i, "log"],
    [/update/i, "update"],
    [/power/i, "power"],
    [/source|from|import|migration/i, "import"],
    [/namespace|group|scope|site|name/i, "list"],
  ];
  const factIcon = (label, chosen = "") => chosen || (FACT_ICONS.find(([re]) => re.test(String(label || ""))) || [0, "info"])[1];
  const factIconSvg = (label, chosen = "") => `<svg class="ui-fact-icon" aria-hidden="true"><use href="#i-${factIcon(label, chosen)}"/></svg>`;
  /* [[label, valueHtml, icon?], ...] - values are HTML so they can carry chips.
     icons: false leaves the icons out, for the few tiles under a details
     sidebar's section heading, where the heading already says what they are. */
  const facts = (pairs, { rows = false, icons = !rows } = {}) => `<dl class="ui-facts${icons ? "" : " plain"}${rows ? " ui-fact-rows" : ""}">${pairs.filter(Boolean).map(([label, valueHtml, chosen]) =>
    `<div><dt>${icons ? factIconSvg(label, chosen) : ""}${text(label)}</dt><dd>${valueHtml}</dd></div>`).join("")}</dl>`;

  /* The summary line (design.md "What needs a person is in the summary line"):
     how things stand (headHtml), then what needs a person, set apart by dots.
     A part is { text, run?, tone?, note?, tip?, className? }: with run - an
     onclick already escaped for an attribute, as jsq gives it - a link; with
     note, quiet words; otherwise words in its tone. The text is plain. A phone
     shows `narrow` ({ head?, parts? }) when given, otherwise the same line. */
  const summaryPart = p => {
    if (!p) return "";
    const tip = p.tip ? ` data-tip="${text(p.tip)}"` : "";
    const cls = [p.run ? "linkish sum-link" : p.note ? "sum-note" : "", p.tone ? `sum-${p.tone}` : "", p.className || ""].filter(Boolean).join(" ");
    return p.run ? `<button type="button" class="${cls}" onclick="${p.run}"${tip}>${text(p.text)}</button>`
      : `<span class="${cls}"${tip}>${text(p.text)}</span>`;
  };
  const summaryJoin = (headHtml, parts) => {
    const shown = (parts || []).filter(Boolean).map(summaryPart);
    return `${headHtml}${shown.length ? `${headHtml ? " " : ""}${shown.join(SUM_DOT)}` : ""}`;
  };
  const summary = ({ head = "", parts = [], narrow = null } = {}) =>
    `<span class="sum-wide">${summaryJoin(head, parts)}</span><span class="sum-narrow">${summaryJoin(narrow?.head ?? head, narrow?.parts ?? parts)}</span>`;

  /* A short reason in quiet words: beside a chip (a row's status) or, with
     under, below a value ("1 copy is missing." under the copies). bodyHtml is
     HTML: escape what goes in. card names the hover card it opens. */
  const reason = (bodyHtml, { under = false, card = "" } = {}) => {
    const attrs = `class="ui-reason${under ? " under" : ""} xs"${card ? ` data-card="${text(card)}"` : ""}`;
    return under ? `<div ${attrs}>${bodyHtml}</div>` : `<span ${attrs}>${bodyHtml}</span>`;
  };

  /* A short list of records, each a title and a line under it, then its chip
     and its actions: a volume's backups in its sidebar. rows: [{ title, mono?,
     detail?, noteHtml?, chipHtml?, actionsHtml? }]; title and detail are text. */
  const list = (rows, { empty = "Nothing to show." } = {}) => (rows || []).length
    ? `<div class="ui-list">${rows.map(r => `<div class="ui-list-row"><div class="ui-list-main"><b class="${r.mono ? "mono small" : "small"}">${text(r.title)}</b>`
      + `${r.detail ? `<span class="dim xs">${text(r.detail)}</span>` : ""}${r.noteHtml || ""}</div>${r.chipHtml || ""}${r.actionsHtml || ""}</div>`).join("")}</div>`
    : `<div class="ui-empty">${text(empty)}</div>`;

  /* What happened to something, newest first: [{ at, title, detail?, tone? }].
     at is a date, ISO text or epoch seconds or milliseconds; the title and
     detail are plain text. */
  const activity = (rows, { empty = "Nothing has been recorded yet." } = {}) => {
    const when = v => typeof asDate === "function" ? asDate(v) : null;
    const sorted = (rows || []).filter(Boolean).map(r => ({ ...r, when: when(r.at) }))
      .sort((a, b) => (b.when?.getTime() || 0) - (a.when?.getTime() || 0));
    return sorted.length ? `<ol class="ui-activity">${sorted.map(r => `<li${r.tone ? ` class="${tone(r.tone)}"` : ""}><i aria-hidden="true"></i>`
      + `<div><b>${text(r.title)}</b>${r.detail ? `<span>${text(r.detail)}</span>` : ""}</div>`
      + `${r.when ? `<time datetime="${r.when.toISOString()}">${text(typeof fmtAt === "function" ? fmtAt(r.when) : r.when.toISOString())}</time>` : ""}</li>`).join("")}</ol>`
      : `<div class="ui-empty">${text(empty)}</div>`;
  };

  /* A log's last lines as the log shows them, each Kubernetes timestamp cut
     to the local time of day: [09:41:58] gunicorn: worker timeout. */
  const logTail = (raw, lines = 0) => {
    const all = String(raw || "").replace(/\s+$/, "").split(/\r?\n/);
    const clock = at => (typeof fmtLogClock === "function" && fmtLogClock(at)) || at;
    const shown = (lines ? all.slice(-lines) : all).map(line => line.replace(/^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z) /, (_, at) => `[${clock(at)}] `));
    return `<pre class="ui-log">${text(shown.join(String.fromCharCode(10)))}</pre>`;
  };
  /* A hover card (design.md "Hover cards"): what a hover over a status, a
     figure or a name shows. A title and its chip, a few facts with their
     icons, a small chart or strip where the trend matters, and one link to
     the next step. Built when the pointer arrives (cardFor), never per row. */
  const card = ({ title, chipHtml = "", rows = [], chartHtml = "", link = null } = {}) =>
    `<div class="ui-card-head"><b>${text(title)}</b>${chipHtml}</div>`
    + (chartHtml ? `<div class="ui-card-chart">${chartHtml}</div>` : "")
    + (rows.length ? `<dl class="ui-card-rows">${rows.filter(Boolean).map(([label, valueHtml, chosen]) =>
      `<div><dt>${factIconSvg(label, chosen)}${text(label)}</dt><dd>${valueHtml}</dd></div>`).join("")}</dl>` : "")
    + (link ? `<div class="ui-card-link"><button type="button" class="linkish" onclick="${text(link.onclick || "")}">${text(link.label)} ›</button></div>` : "");
  /* A small trend for a card: values over time, the last one marked; a dashed
     projection and a dashed limit line when given. */
  const spark = (values, { project = null, limit = null, label = "" } = {}) => {
    const vals = (values || []).map(Number).filter(Number.isFinite);
    if (vals.length < 2) return "";
    const w = 290, h = 54, n = vals.length + (project === null ? 0 : 6);
    const max = Math.max(...vals, project ?? 0, limit ?? 0) * 1.08 || 1;
    const x = i => (i / (n - 1)) * w, y = v => h - 4 - (v / max) * (h - 8);
    const line = vals.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
    const last = vals.length - 1;
    return `<svg class="ui-spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="${text(label)}">`
      + (limit === null ? "" : `<line class="limit" x1="0" x2="${w}" y1="${y(limit).toFixed(1)}" y2="${y(limit).toFixed(1)}"/>`)
      + `<path class="area" d="${line}L${x(last).toFixed(1)},${h}L0,${h}Z"/><path class="line" d="${line}"/>`
      + (project === null ? "" : `<path class="project" d="M${x(last).toFixed(1)},${y(vals[last]).toFixed(1)}L${w},${y(project).toFixed(1)}"/>`)
      + `<circle cx="${x(last).toFixed(1)}" cy="${y(vals[last]).toFixed(1)}" r="3"/></svg>`;
  };
  /* Days in a row, each up, warn, down, maint or unknown: the uptime strip a card shows. */
  const strip = (days, label = "") => `<div class="uptime-strip mini ui-card-strip" role="img" aria-label="${text(label)}">${(days || []).map(d =>
    `<i class="${{ up: "uptime-ok", warn: "uptime-warn", down: "uptime-bad", maint: "uptime-maint" }[d] || ""}"></i>`).join("")}</div>`;
  /* A page's .about-grid items (<div><span>label</span><b>value</b></div>)
     get the same icons as UI.facts, added to the markup before it is painted. */
  const withFactIcons = html => {
    const source = String(html || "");
    if (!source.includes("about-grid")) return source;
    let out = "", from = 0;
    for (let start = source.indexOf('class="about-grid', from); start !== -1; start = source.indexOf('class="about-grid', from)) {
      const open = source.lastIndexOf("<div", start);
      let depth = 0, i = open, end = source.length;
      const tag = /<\/?div\b/g;
      tag.lastIndex = open;
      for (let m = tag.exec(source); m; m = tag.exec(source)) {
        depth += m[0] === "<div" ? 1 : -1;
        if (depth === 0) { end = source.indexOf(">", m.index) + 1; break; }
      }
      out += source.slice(from, open) + source.slice(open, end).replace(/(<div(?: class="[^"]*")?>\s*<span>)(?!<svg)([^<]{1,60})(<\/span>)/g,
        (all, before, label, after) => `${before}${factIconSvg(label.trim())}${label}${after}`);
      from = end;
    }
    return out + source.slice(from);
  };

  /* [{ state: ok|warn|bad|todo|run|skip, title, detailHtml }] */
  const STATE_ICON = { ok: "check", warn: "alert", bad: "x", todo: "", run: "", skip: "" };
  const checklist = items => `<ul class="ui-checklist">${items.filter(Boolean).map(item => {
    const state = item.state || "todo";
    return `<li class="${state}"><span class="ui-check-mark">${state === "run" ? '<span class="spin2"></span>' : STATE_ICON[state] ? svg(STATE_ICON[state]) : ""}</span>
      <div><div class="ui-check-title">${text(item.title)}</div>${item.detailHtml ? `<div class="ui-check-detail">${item.detailHtml}</div>` : ""}</div></li>`;
  }).join("")}</ul>`;

  /* [{ title, detailHtml }] and the index of the current step; steps before it
     are done. current = -1 shows a plain numbered guide. */
  /* Where a job or a stepped form has got to: a track across the top, the
     current step and its detail under it, with a bar when the step has a
     measure. Other steps' detail is on hover. */
  const track = (list, current = 0, { value = null, label = "", unit = "Step" } = {}) => {
    const finished = current >= list.length, now = list[current] || {};
    const measured = !finished && value !== null && value !== undefined;
    const stateOf = (step, i) => step.state || (i < current ? "done" : i === current ? "current" : "todo");
    const failed = list.some((step, i) => stateOf(step, i) === "failed");
    // Past eight, the labels would not fit: each segment names itself on hover.
    const dense = list.length > 8;
    return `<div class="ui-track${dense ? " dense" : ""}"><ol class="ui-track-bar" aria-label="${text(unit)}s">${list.map((step, i) => {
      const state = stateOf(step, i);
      const said = [step.title, i !== current && step.detailHtml ? String(step.detailHtml).replace(/<[^>]*>/g, "") : ""].filter(Boolean).join(": ");
      const tip = (dense || (step.detailHtml && i !== current)) && said ? ` title="${text(said)}"` : "";
      return `<li class="${state}"${i === current ? ' aria-current="step"' : ""}${tip}><i${state === "current" && measured ? ` style="--p:${Math.max(0, Math.min(100, value))}%"` : ""}></i>`
        + `<span>${state === "done" ? svg("check") : state === "failed" ? svg("x") : ""}${text(step.title)}</span></li>`;
    }).join("")}</ol><div class="ui-track-now"${failed ? ""
      // Under way is a progressbar; its value only when it is measured, or done.
      : ` role="progressbar" aria-valuemin="0" aria-valuemax="100"${measured || finished ? ` aria-valuenow="${finished ? 100 : Math.round(Math.max(0, Math.min(100, value)))}"` : ""} aria-label="${text(finished ? "Done" : now.title || unit)}"`}><div class="ui-track-head">`
      + (finished ? `<b>${failed ? "Stopped" : "Done"}</b>` : `<span class="ui-track-count">${text(unit)} ${current + 1} of ${list.length}</span><b>${text(now.title || "")}</b>`)
      + `${measured ? `<span class="ui-track-value">${Math.round(value)}%</span>` : ""}</div>`
      + `${!finished && (now.detailHtml || label) ? `<div class="ui-track-detail">${now.detailHtml || ""}${now.detailHtml && label ? " · " : ""}${text(label)}</div>` : ""}</div></div>`;
  };
  /* A numbered guide (no current step), or a job's progress (a track). */
  const steps = (list, current = -1) => current >= 0 ? track(list, current) : `<ol class="ui-steps guide">${list.map((step, i) => {
    const state = current < 0 ? "" : i < current ? "done" : i === current ? "current" : "todo";
    return `<li class="${state}"><span class="ui-step-num">${state === "done" ? svg("check") : i + 1}</span>
      <div><div class="ui-step-title">${text(step.title)}${step.asideHtml || ""}</div>${step.detailHtml ? `<div class="ui-step-detail">${step.detailHtml}</div>` : ""}</div></li>`;
  }).join("")}</ol>`;

  /* A bar for work under way: value 0-100, or null while it is unknown. */
  const progress = (value, { label = "", detail = "", kind = "info" } = {}) => {
    const known = value !== null && value !== undefined && Number.isFinite(Number(value));
    const pct = known ? Math.max(0, Math.min(100, Number(value))) : 0;
    return `<div class="ui-progress ${tone(kind)}${known ? "" : " unknown"}">
      ${label || known ? `<div class="ui-progress-head"><span>${text(label)}</span>${known ? `<b>${Math.round(pct)}%</b>` : ""}</div>` : ""}
      <div class="ui-bar" role="progressbar" aria-label="${text(label || "Progress")}" ${known ? `aria-valuenow="${Math.round(pct)}"` : ""} aria-valuemin="0" aria-valuemax="100"><i style="width:${known ? pct : 35}%"></i></div>
      ${detail ? `<div class="ui-progress-detail">${text(detail)}</div>` : ""}</div>`;
  };

  /* How full something is: now, and after the change (the lighter part).
     Past warnAt the change turns amber; past 100 red. */
  const meter = ({ now = 0, after = null, warnAt = 85, label = "" } = {}) => {
    const clamp = v => Math.max(0, Math.min(100, Number(v) || 0));
    const peak = after === null ? now : after;
    const kind = peak >= 100 ? "bad" : peak >= warnAt ? "warn" : "ok";
    return `<div class="ui-meter ${kind}" role="meter" aria-valuenow="${Math.round(peak)}" aria-valuemin="0" aria-valuemax="100"${label ? ` aria-label="${text(label)}"` : ""}>
      ${after !== null && clamp(after) < clamp(now)
        // Going down: what stays, then the part given up, struck through.
        ? `<i class="now" style="width:${clamp(after)}%"></i><i class="freed" style="left:${clamp(after)}%;width:${clamp(now) - clamp(after)}%"></i>`
        : `<i class="now" style="width:${clamp(now)}%"></i>
      ${after !== null ? `<i class="after" style="left:${clamp(now)}%;width:${Math.max(0, clamp(after) - clamp(now))}%"></i>` : ""}`}
      <b class="mark" style="left:${clamp(warnAt)}%"></b></div>`;
  };

  /* columns: [{ label, className }]; rows: [[cellHtml, ...]]. Each cell
     carries its column's label, which a phone shows beside it. */
  const table = (columns, rows, { empty = "Nothing to show." } = {}) => rows.length
    ? `<div class="ui-table-wrap"><table class="ui-table stack"><thead><tr>${columns.map(c => `<th class="${c.className || ""}">${text(c.label)}</th>`).join("")}</tr></thead>
      <tbody>${rows.map(row => `<tr>${row.map((cell, i) => `<td class="${columns[i]?.className || ""}" data-label="${text(columns[i]?.label || "")}">${cell}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`
    : `<div class="ui-empty">${text(empty)}</div>`;

  const more = (summary, bodyHtml, open = false, key = summary) => `<details class="ui-more" data-disclosure="${text(key)}"${open ? " open" : ""}>
    <summary>${text(summary)}</summary><div class="ui-more-body">${bodyHtml}</div></details>`;

  /* The one checkbox a risky action needs. Keep the sentence short: what the
     person accepts, not everything that could happen. */
  // attrs: extra attributes for the checkbox, escaped by the caller.
  const ack = (id, sentence, { onchange = "", attrs = "" } = {}) => `<label class="ui-ack">
    <input type="checkbox" id="${text(id)}"${attrs ? ` ${attrs.trim()}` : ""}${onchange ? ` onchange="${text(onchange)}"` : ""}><span>${text(sentence)}</span></label>`;

  const fields = (...html) => `<div class="ui-fields">${html.join("")}</div>`;
  /* The typed confirmation before an action that can't be undone (#489):
     the exact text to type, and the button (by id, drawn disabled by the
     dialog) enabled only when it matches; typedConfirmMatches(id) checks it
     again on submit. */
  // A dialog whose button waits on more than this field passes no button and
  // its own oninput, and checks typedConfirmMatches(id) in its readiness.
  const typedConfirm = ({ id, expect, button = "", oninput = "", help = "" }) => `<div class="f ui-typed">
    <label for="${text(id)}">Type <b class="mono">${text(expect)}</b> to confirm</label>
    <input id="${text(id)}" autocomplete="off" autocapitalize="none" spellcheck="false" placeholder="${text(expect)}"
      data-typed-expect="${text(expect)}"${button ? ` data-typed-button="${text(button)}"` : ""}${oninput ? ` oninput="${text(oninput)}"` : ""}>${help ? `<div class="ui-help">${text(help)}</div>` : ""}</div>`;
  const field = (label, controlHtml, { help = "", tipHtml = "", wide = false } = {}) => {
    const [html, id] = withControlId(controlHtml);
    return `<div class="ui-field${wide ? " wide" : ""}">
    <label${id ? ` for="${text(id)}"` : ""}>${text(label)}${tipHtml}</label>${html}${help ? `<div class="ui-help">${text(help)}</div>` : ""}</div>`;
  };

  const statusDot = kind => `<i class="ui-status-dot ${["ok","bad","warn","info","neutral"].includes(kind)?kind:"neutral"}" aria-hidden="true"></i>`;
  const insightList = rows => `<div class="ui-insight-list">${rows.map(r=>`<div class="ui-insight-row">${statusDot(r.tone)}<div><b>${text(r.title)}</b><small>${text(r.detail)}</small>${r.moreHtml || ""}</div><div class="ui-insight-action">${r.label ? chip(r.label,r.tone) : ""}${r.actionsHtml || (r.onclick?button(r.action || "Review",r.onclick):"")}</div></div>`).join("")}</div>`;

  // #543: one tone set for every chip; med, crit and low are the older names.
  const CHIP_TONES = new Set(["ok", "warn", "bad", "info", "hw", "link", "neutral"]);
  const CHIP_ALIASES = { med: "warn", crit: "bad", low: "neutral" };
  const chip = (label, tone = "", { size = "", tip = "" } = {}) => {
    const kind = Object.hasOwn(CHIP_ALIASES, tone) ? CHIP_ALIASES[tone] : CHIP_TONES.has(tone) ? tone : "";
    // A tip works by keyboard focus too (design.md), as tip() and host-ports' chips do.
    const tipped = tip ? ` tabindex="0" aria-label="${text(`${label}: ${tip}`)}" data-tip="${text(tip)}"` : "";
    return `<span class="ui-chip ${kind}${size === "slim" ? " slim" : ""}"${tipped}>${text(label)}</span>`;
  };

  /* kind: pri | danger | "" ; attrs are extra attributes, already escaped. */
  const button = (label, onclick, { kind = "", icon: iconName = "", id = "", attrs = "", disabled = false } = {}) =>
    `<button type="button" class="btn${kind ? ` ${kind}` : ""}"${id ? ` id="${text(id)}"` : ""} onclick="${text(onclick)}"${disabled ? " disabled" : ""} ${attrs}>${iconName ? icon(iconName) : ""}${text(label)}</button>`;

  /* The dialog's buttons. Pass the primary (or dangerous) button last; extra
     buttons that are not the main choice go in `start`, on the left. */
  const actions = (buttonsHtml, startHtml = "", { className = "", attrs = "" } = {}) => {
    if (typeof startHtml !== "string") startHtml = "";     // HTML for the left, never a flag
    // Existing callers may include Cancel among their actions. Move only explicitly
    // marked dismissals, preserving their original handler and keyboard order.
    const dismissals = [];
    const endHtml = buttonsHtml.replace(/<button\b[^>]*\bdata-dialog-dismiss="true"[^>]*>[\s\S]*?<\/button>/g, html => { dismissals.push(html); return ""; });
    const start = dismissals.join("") + startHtml;
    return `<div class="ui-actions${className ? ` ${text(className)}` : ""}" ${attrs}>
      ${start ? `<div class="ui-actions-start">${start}</div>` : ""}<div class="ui-actions-end">${endHtml}</div></div>`;
  };
  /* A failed load: what went wrong and Try again, never an empty list. In a
     dialog it brings its footer, so Close still works (#507). */
  const error = (err, { retry = "", title = "This could not be loaded", dialog = false } = {}) => {
    const again = retry ? button("Try again", retry, { icon: "refresh", kind: dialog ? "pri" : "", attrs: dialog ? "data-dialog-retry" : "" }) : "";
    const box = callout("bad", title, `<p>${text(err?.message || err || "Something went wrong.")}</p>`);
    if (dialog) return box + actions(cancel("Close") + again);
    return `<div class="ui-error">${box}${again ? `<div class="ui-error-actions">${again}</div>` : ""}</div>`;
  };
  /* Nothing here: one sentence, and the next step when there is one. */
  const empty = (sentence, { action = "" } = {}) => `<div class="ui-empty">${text(sentence)}${action ? `<div class="ui-empty-action">${action}</div>` : ""}</div>`;
  const cancel = (label = "Cancel") => button(label, "closeModal()", { attrs: 'data-dialog-dismiss="true"' });

  /* [{ title, value, unit, sub, tone, wide, tipHtml }]: tone ok | warn | bad | info
     tints the card; wide spans a whole row. */
  const stats = cards => `<div class="ui-stats">${cards.filter(Boolean).map(c => {
    const glow = { ok: "glow g-ok", warn: "glow g-warn", bad: "glow g-bad", info: "glow g-info" }[c.tone] || "flat";
    return `<div class="card ${glow} ui-stat${c.wide ? " statwide" : ""}"><div class="ctitle">${text(c.title)}${c.tipHtml || ""}</div>
      ${c.value !== undefined ? `<div class="bignum">${text(c.value)}${c.unit ? `<span class="unit">${text(c.unit)}</span>` : ""}</div>` : ""}
      ${c.bodyHtml || ""}${c.sub ? `<div class="csub">${text(c.sub)}</div>` : ""}</div>`;
  }).join("")}</div>`;

  /* How a page works, for whoever needs it: closed until opened. */
  const guide = (summary, bodyHtml) => `<details class="ui-guide"><summary>${text(summary)}</summary><div class="ui-guide-body">${bodyHtml}</div></details>`;

  /* Page and module headings use explicit HTML slots, like section/facts.
     Escape data at the call site; IDs and option labels are plain text. */
  const pageHeader = (titleHtml, descriptionHtml = "", actionsHtml = "", { extraHtml = "", descriptionAttrs = "", actionsClass = "", mobileSummary = "show" } = {}) =>
    `<div class="phead"><div><h2>${titleHtml}</h2>${descriptionHtml || descriptionAttrs ? `<p${mobileSummary === "omit" ? ' class="page-summary-optional"' : ""} ${descriptionAttrs}>${descriptionHtml}</p>` : ""}${extraHtml}</div>${actionsHtml ? `<div class="row page-actions${actionsClass ? ` ${text(actionsClass)}` : ""}">${actionsHtml}</div>` : ""}</div>`;
  const moduleHeader = (titleHtml, descriptionHtml = "", actionsHtml = "", { extraHtml = "", actionsClass = "" } = {}) =>
    `<div class="settings-card-head"><div><div class="ctitle">${titleHtml}</div>${descriptionHtml ? `<div class="csub">${descriptionHtml}</div>` : ""}${extraHtml}</div>${actionsHtml ? `<div class="row module-actions${actionsClass ? ` ${text(actionsClass)}` : ""}">${actionsHtml}</div>` : ""}</div>`;
  const settingsCard = (bodyHtml, { tab, id = "", save = "", wide = true, hidden = false } = {}) =>
    `<section class="card flat${wide ? " settings-wide" : ""}" data-tab="${text(tab)}"${id ? ` id="${text(id)}"` : ""}${save ? ` data-save="${text(save)}"` : ""}${hidden ? " hidden" : ""}>${bodyHtml}</section>`;
  const settingsGrid = (bodyHtml, tab) => `<div class="settings-grid" data-tab="${text(tab)}">${bodyHtml}</div>`;
  const saveBar = ({ id, messageId, save, discard, hidden = true }) =>
    `<div class="savebar" id="${text(id)}"${hidden ? " hidden" : ""}><span id="${text(messageId)}" role="status"></span>${button("Discard", discard)}${button("Save", save, {kind:"pri"})}</div>`;
  const collectionHeader = (controlsHtml, summaryHtml) => `<div class="collection-mobile-head"><div class="collection-mobile-toolbar">${controlsHtml}</div><div class="collection-mobile-summary">${summaryHtml}</div></div>`;
  const workspace = (navigationHtml, bodyHtml, { id = "", open = false, backLabel = "", back = "", currentLabel = "", guide = false, pickerHtml = "", contentId = "" } = {}) =>
    `<div class="settings-layout${guide ? " setup-layout" : ""}"${id ? ` id="${text(id)}"` : ""}${guide ? "" : ` data-open="${open ? 1 : 0}"`}>${pickerHtml}${navigationHtml}<div class="settings-main"${contentId ? ` id="${text(contentId)}"` : ""}>${backLabel ? `<nav class="workspace-location" aria-label="Section navigation"><button type="button" class="settings-back" onclick="${text(back)}">‹ ${text(backLabel)}</button><span class="workspace-current" aria-current="location">${text(currentLabel)}</span></nav>` : ""}${bodyHtml}</div></div>`;
  const workspaceNav = (items, { label, selected, onSelect, guide = false } = {}) =>
    `<nav class="settings-nav${guide ? " setup-nav" : ""}"${guide ? "" : ' role="tablist" aria-orientation="vertical"'} aria-label="${text(label)}">${items.map((item, i) =>
      `${item.group && item.group !== items[i - 1]?.group ? `<div class="${guide ? "setup-chapter" : "settings-nav-group"}">${text(item.group)}</div>` : ""}<button type="button"${guide ? "" : ` role="tab" aria-selected="${item.key === selected}" tabindex="${item.key === selected ? 0 : -1}"`} data-${guide ? "step" : "tab"}="${text(item.key)}" class="${guide ? "setup-step" : ""}${item.key === selected ? " on" : ""}"${guide && item.key === selected ? ' aria-current="step"' : ""}${item.ariaLabel ? ` aria-label="${text(item.ariaLabel)}"` : ""} onclick="${text(`UI.navigateWorkspace(this, () => ${onSelect(item.key)})`)}">${item.markerHtml || ""}${item.icon ? `<svg class="settings-nav-icon" aria-hidden="true"><use href="#i-${text(item.icon)}"/></svg>` : ""}<span>${guide ? text(item.label) : `<b>${text(item.label)}</b>${item.descriptionHtml ? `<small>${item.descriptionHtml}</small>` : ""}`}</span>${guide ? "" : '<i aria-hidden="true">›</i>'}</button>`).join("")}</nav>`;
  const navigateWorkspace = async (button, run) => {
    const nav = button.closest(".settings-nav"), label = nav?.getAttribute("aria-label");
    const key = button.dataset.tab ?? button.dataset.step;
    const restoreFocus = document.activeElement === button;
    await run();
    if (!restoreFocus) return;
    const current = [...document.querySelectorAll(".settings-nav")].find(el => el.getAttribute("aria-label") === label);
    const selected = [...(current?.querySelectorAll("button.on") || [])].find(el => (el.dataset.tab ?? el.dataset.step) === key);
    if (selected?.getClientRects().length) selected.focus({preventScroll:true});
    else current?.closest(".settings-layout")?.querySelector(".settings-back")?.focus({preventScroll:true});
  };
  const selectWorkspace = (root, key, { gridSelector = "", paneSelector = "" } = {}) => {
    if (!root) return;
    root.dataset.open = key ? "1" : "0";
    if (!key) {
      root.querySelector('.settings-nav button.on')?.focus({preventScroll:true});
      return;
    }
    const current = root.querySelector('.workspace-current');
    if (current) current.textContent = [...root.querySelectorAll('.settings-nav [data-tab]')].find(item => item.dataset.tab === key)?.querySelector('b')?.textContent || '';
    if (gridSelector) { const grid = root.querySelector(gridSelector); if (grid) grid.dataset.tab = key; }
    if (paneSelector) root.querySelectorAll(paneSelector).forEach(pane => { pane.hidden = pane.dataset.pane !== key; });
    root.querySelectorAll('.settings-nav [data-tab]').forEach(item => {
      const selected = item.dataset.tab === key;
      item.classList.toggle("on", selected); item.setAttribute("aria-selected", String(selected)); item.tabIndex = selected ? 0 : -1;
    });
  };


  /* A CPU or memory amount, in the units the rest of Homestead shows (#311):
     memory as a number with MiB or GiB, CPU as a percentage of one core or
     cores. Typed amounts are understood ("390M", "1.5G", "1Gi", "50m"),
     and the line under the field says what was understood, or why not. The
     Kubernetes quantity the form sends is kept in a hidden input with the
     id the form reads, so nothing that reads it changes. An amount read from
     the cluster keeps its Kubernetes meaning (500M is 500,000,000 bytes, a
     plain number is bytes) and is sent back as read until it is changed. */
  const MEMORY_UNITS = { Mi: ["mi", "mib", "mb", "m", "megabyte", "megabytes"], Gi: ["gi", "gib", "gb", "g", "gigabyte", "gigabytes"],
    Ki: ["ki", "kib", "kb", "k"], Ti: ["ti", "tib", "tb", "t"] };
  const MIB = { Ki: 1 / 1024, Mi: 1, Gi: 1024, Ti: 1024 * 1024 };
  const KUBE_BYTES = { "": 1, k: 1e3, M: 1e6, G: 1e9, T: 1e12, Ki: 1024, Mi: 1024 ** 2, Gi: 1024 ** 3, Ti: 1024 ** 4 };
  const kubeMib = value => {
    const match = String(value ?? "").trim().match(/^(\d+(?:\.\d+)?)(k|M|G|T|[KMGT]i)?$/);
    return match ? Number(match[1]) * KUBE_BYTES[match[2] || ""] / 1024 ** 2 : null;
  };
  const parseMemory = (raw, unit = "Mi") => {
    const text = String(raw ?? "").trim();
    if (!text) return { value: "", mib: null, said: "" };
    const match = text.match(/^(\d+(?:\.\d+)?)\s*([a-zA-Z]*)$/);
    if (!match) return { error: "Enter a number, such as 390 or 1.5" };
    const number = Number(match[1]), suffix = match[2];
    if (suffix === "m") return { error: "A lowercase m means thousandths of a byte in Kubernetes. For megabytes, choose MiB." };
    const found = suffix ? Object.keys(MEMORY_UNITS).find(key => MEMORY_UNITS[key].includes(suffix.toLowerCase())) : unit;
    if (!found) return { error: `${suffix} is not a memory unit. Choose MiB or GiB.` };
    const mib = number * MIB[found];
    if (mib <= 0) return { error: "Enter more than zero" };
    const whole = Number.isInteger(mib / 1024) && mib >= 1024;
    const value = whole ? `${mib / 1024}Gi` : `${Math.max(1, Math.round(mib))}Mi`;
    const said = whole ? `= ${mib / 1024} GiB` : mib >= 1024 ? `= ${+(mib / 1024).toFixed(2)} GiB (${Math.round(mib)} MiB)` : `= ${Math.round(mib)} MiB`;
    return { value, mib: whole ? mib : Math.max(1, Math.round(mib)), said };
  };
  const parseCpu = (raw, unit = "%") => {
    const text = String(raw ?? "").trim();
    if (!text) return { value: "", millicores: null, said: "" };
    const match = text.match(/^(\d+(?:\.\d+)?)\s*(%|m|cores?|cpus?)?$/i);
    if (!match) return { error: "Enter a number, as a percentage of one core or as cores" };
    const number = Number(match[1]), suffix = (match[2] || "").toLowerCase();
    const how = suffix === "%" ? "%" : suffix === "m" ? "m" : suffix ? "cores" : unit;
    const millicores = Math.round(how === "%" ? number * 10 : how === "m" ? number : number * 1000);
    if (millicores < 1) return { error: "Enter at least 1m (0.1% of a core)" };
    const share = millicores >= 1000 ? `${+(millicores / 1000).toFixed(2)} core${millicores === 1000 ? "" : "s"}` : `${+(millicores / 10).toFixed(1)}% of one core`;
    return { value: `${millicores}m`, millicores, said: `= ${share} (${millicores}m)` };
  };
  const quantityShown = (kind, value) => {
    const text = String(value ?? "").trim();
    if (kind === "memory") {
      const m = text.match(/^(\d+(?:\.\d+)?)(Mi|Gi)$/);
      if (m) return [m[1], m[2]];
      const mib = kubeMib(text) ?? parseMemory(text, "Mi").mib;
      return mib ? (mib >= 1024 && Number.isInteger(mib / 1024) ? [String(mib / 1024), "Gi"] : [String(Math.max(1, Math.round(mib))), "Mi"]) : [text, "Mi"];
    }
    const parsed = parseCpu(text, "cores");
    if (!parsed.millicores) return [text, "%"];
    return parsed.millicores >= 1000 && parsed.millicores % 500 === 0 ? [String(parsed.millicores / 1000), "cores"] : [String(+(parsed.millicores / 10).toFixed(1)), "%"];
  };
  /* kind: memory | cpu. id: the hidden input the form reads. opts:
     placeholder, label (for screen readers), usage (HTML said beside it),
     reserved (the id of the memory reserved field a maximum is checked against). */
  const quantity = (kind, id, value = "", { placeholder = "", label = "", usage = "", reserved = "" } = {}) => {
    const [shown, unit] = value ? quantityShown(kind, value) : ["", kind === "memory" ? "Mi" : "%"];
    const units = kind === "memory" ? [["Mi", "MiB"], ["Gi", "GiB"]] : [["%", "% of a core"], ["cores", "cores"]];
    const said = value ? (kind === "memory" ? parseMemory(shown, unit) : parseCpu(shown, unit)).said || "" : "";
    return `<div class="qty" data-kind="${text(kind)}" data-target="${text(id)}"${kind === "memory" && value ? ` data-read="${text(value)}"` : ""}${reserved ? ` data-reserved="${text(reserved)}"` : ""}>
      <input class="qty-text mono" type="text" inputmode="decimal" autocomplete="off" value="${text(shown)}" placeholder="${text(placeholder)}" aria-label="${text(label || kind)}">
      <select class="qty-unit" aria-label="${text(label ? label + " unit" : "unit")}">${units.map(([v, l]) => `<option value="${text(v)}"${v === unit ? " selected" : ""}>${text(l)}</option>`).join("")}</select>
      <input type="hidden" id="${text(id)}" value="${text(value)}"></div>
      <div class="ui-help qty-said"><span class="qty-read" id="${text(id)}_said">${text(said)}</span>${usage ? `<span class="qty-usage">${usage}</span>` : ""}</div>`;
  };
  const quantityUpdate = box => {
    const kind = box.dataset.kind, input = box.querySelector(".qty-text"), select = box.querySelector(".qty-unit");
    const hidden = document.getElementById(box.dataset.target), said = document.getElementById(box.dataset.target + "_said");
    let parsed = kind === "memory" ? parseMemory(input.value, select.value) : parseCpu(input.value, select.value);
    // An amount read from the cluster and left alone is sent as read: 500M stays 500M.
    const read = box.dataset.read;
    if (read && !parsed.error && quantityShown(kind, read).join() === [input.value.trim(), select.value].join()) parsed = { ...parsed, value: read, mib: kubeMib(read) ?? parsed.mib };
    // A unit typed into the box moves into the picker.
    const typed = input.value.trim().match(/^(\d+(?:\.\d+)?)\s*([a-zA-Z%]+)$/);
    if (typed && !parsed.error) {
      const [number, unit] = quantityShown(kind, parsed.value);
      if (document.activeElement !== input) { input.value = number; select.value = unit; }
    }
    let warn = parsed.error || "";
    if (!warn && kind === "memory" && box.dataset.reserved && parsed.mib) {
      const held = document.getElementById(box.dataset.reserved)?.value || "";
      const floor = kubeMib(held) ?? parseMemory(held, "Mi").mib;
      if (floor && parsed.mib < floor) warn = "Below Memory reserved. Kubernetes refuses a maximum lower than the reservation.";
    }
    box.classList.toggle("bad", !!warn);
    if (hidden) {
      hidden.value = parsed.error ? input.value.trim() : parsed.value;
      hidden.dispatchEvent(new Event("input", { bubbles: true }));
    }
    if (said) said.innerHTML = warn ? `<span class="qty-warn">${text(warn)}</span>` : text(parsed.said || "");
    // A maximum checked against this reservation is checked again.
    if (kind === "memory" && !box.dataset.reserved) document.querySelectorAll(`.qty[data-reserved="${CSS.escape(box.dataset.target)}"]`).forEach(quantityUpdate);
  };
  /* Review, then apply (#619): a dialog previews a change, shows it, may ask
     for an acknowledgement, and sends it once. The flow keeps what each such
     dialog used to keep for itself; the view keeps its words.
       preview(input)  fetches the review and checks it; throws when unusable
       loading(input)  shows the dialog while the preview is fetched
       live(input)     whether that dialog is still open
       render(review, input), failed(error, input)  show the outcome
       blocked(review) true when the review allows nothing to be sent
       ack, button     ids of the tickbox, there only when something must be
                       accepted, and of the button that sends. A tickbox that is
                       missing counts as not ticked (#1317)
       ackWhen(review) false when this review has no tickbox to accept (default
                       true), so the missing one is not read as unticked
       check(review)   any further condition, such as a typed name
       apply(review)   sends it; after() runs once that settles
       conflict(error, review)  given a 409 from apply() (the server says
                       the review is out of date), once nothing is being
                       sent, so it can open a fresh review. A view that
                       wants this lets 409s out of its apply(); without
                       conflict() a 409 is an error like any other, and so
                       is one that comes back after the review left the
                       screen (its send button is gone or replaced), so
                       conflict() never draws over another dialog.
     A newer open() or back() drops a preview still on its way; a review is
     used up before it is sent, so an error or a lost reply never resends it;
     no review opens while one is being sent, and back() then returns false.
     Unlike the components above it returns no HTML: render() writes the
     dialog. */
  const reviewFlow = ({ preview, loading = () => {}, live = () => true, render, failed = () => {},
    blocked = () => false, ack = "", ackWhen = () => true, button = "", check = () => true, apply, after = () => {}, conflict = null }) => {
    let sequence = 0, current = null, busy = false;
    const byId = id => (id && document.getElementById(id)) || null;
    const flow = {
      get review() { return current; },
      get busy() { return busy; },
      async open(input) {
        if (busy) return;
        current = null;
        const mine = ++sequence;
        loading(input);
        try {
          const review = await preview(input);
          if (mine !== sequence || !live(input)) return;
          current = review;
          render(review, input);
        } catch (error) {
          if (mine !== sequence || !live(input)) return;
          current = null;
          failed(error, input);
        }
      },
      ready() {
        const box = byId(ack), go = byId(button);
        const stopped = !!(current && !busy && blocked(current));
        const needsAck = !!(current && !busy && !stopped && ack && ackWhen(current) && !box?.checked);
        const ok = !!(current && !busy && !stopped && !needsAck && check(current));
        if (go) {
          go.disabled = !ok;
          if (go.dataset) {
            go.dataset.reviewState = !current || busy ? "pending" : stopped ? "blocked" : needsAck ? "confirm" : ok ? "ready" : "incomplete";
            go.dataset.reviewAck = needsAck ? ack : "";
          }
        }
        return ok;
      },
      async apply() {
        if (!flow.ready()) return;
        const review = current, shown = byId(button);
        current = null; // one shot, including errors and lost responses
        busy = true;
        let outdated = null;
        try { return await apply(review); }
        catch (error) { if (!conflict || error?.status !== 409 || byId(button) !== shown) throw error; outdated = error; }
        finally { busy = false; after(); }
        return conflict(outdated, review);
      },
      back() {
        if (busy) return false;
        current = null; ++sequence;
        return true;
      },
    };
    return flow;
  };
  /* A dialog that follows something (a container's logs, a job, a rollout)
     reads it again and again (#983). setInterval did that whether or not the
     tab was visible, and started each read on time even while the last one
     was still waiting on a slow cluster, until those reads held most of the
     browser's six connections to Homestead. A poll reads, waits for the
     answer, then waits `ms` before the next; reads nothing while the tab is
     hidden and once at once when it is shown again. `read` gets an
     AbortSignal to pass to api(); returning false ends the poll. Closing the
     dialog stops its polls and cancels the read still running (stopPolls,
     from closeModal); `dialog: false` is for a poll that is not a dialog's.
     `later` waits `ms` before the first read. The read is also told why it
     runs, as its second argument: "start", "tick", "show" (the tab came
     back) or "now". `readOnShow: false` reads nothing on the tab coming back
     and waits a whole `ms` instead (a slow check, not a view).
     A read that never answers (a connection left half open while Homestead
     restarts, say) would hold the poll for good, the dialog frozen on its
     last answer. So a read is given up after 5 intervals or 30 s, whichever
     is longer: its signal aborts with a TimeoutError, the dialog shows the
     failure as it shows any other, and the poll carries on.
     pollCancelled(signal) says the read was cancelled on purpose (the dialog
     closed, another pod picked): its answer or error is not shown.
     `page: true` is a page's poll (a list that follows a job, say): closing
     a dialog leaves it, and leaving the page stops it and cancels its read
     (stopPagePolls, from go()). The poll hands api() its own signal, so the
     page's own read cancel (abortPageReads) never reaches it; without this a
     page poll would go on reading the page left behind. Its read is also
     given the page's own signal (pageReadSignal), so a change of section that
     does not go through go() (Network's tabs abandon the page's reads by
     NAV_TOKEN) cancels its read at once too, and the poll then ends. A page
     redrawn without leaving it (the refresh loop) is not left: the page's
     owner keeps one handle and stops it before starting another, or each
     redraw adds a poll.
     `background: true` reads on in a hidden tab, every `ms` as when shown, and
     reads nothing extra when the tab comes back: for a dialog that follows a
     long operation that can go wrong (a cluster shutdown, an OS update run),
     so its state is current the moment someone looks.
     `first` settles once the first read has ended (answered, failed or
     cancelled) or the poll has stopped before it: an opener that waited for
     its first read before a poll (a busy flag held until then) still can. */
  const polls = new Set(), pagePolls = new Set();
  const navToken = () => typeof window !== "undefined" ? window.NAV_TOKEN : undefined;
  function poll(read, ms, { later = false, dialog = true, readOnShow = true, page = false, background = false } = {}) {
    const doc = typeof document !== "undefined" ? document : null;
    const hidden = () => !background && (doc?.visibilityState === "hidden" || doc?.hidden === true);
    const visit = navToken(), left = () => page && navToken() !== visit;
    const pageSignal = page && typeof pageReadSignal === "function" ? pageReadSignal() : null;
    let timer = null, running = null, again = false, stopped = false, firstDone;
    const first = new Promise(resolve => { firstDone = resolve; });
    const wait = () => { clearTimeout(timer); timer = stopped || hidden() ? null : setTimeout(run, ms); };
    async function run(why = "tick") {
      clearTimeout(timer); timer = null;
      if (stopped) return;
      if (left()) return handle.stop();
      if (running) { again = true; return; }
      if (hidden()) return;
      const mine = running = typeof AbortController === "function" ? new AbortController() : { signal: undefined, abort() {} };
      let result, limit = null;
      const signal = pageSignal && mine.signal && typeof AbortSignal !== "undefined" && typeof AbortSignal.any === "function" ? AbortSignal.any([mine.signal, pageSignal]) : mine.signal;
      const given = new Promise((_, fail) => {
        // A cancelled read ends now, even one that does not listen to its signal.
        signal?.addEventListener?.("abort", () => fail(signal.reason), { once: true });
        limit = setTimeout(() => {
          const late = timedOut(Math.max(5 * ms, 30000));
          mine.abort(late); fail(late);
        }, Math.max(5 * ms, 30000));
      });
      given.catch(() => { /* raced below */ });
      try { result = await Promise.race([read(signal, why), given]); } catch (_) { /* a failed read is the poll's own to show; the next one tries again */ }
      finally { clearTimeout(limit); firstDone(); }
      if (running === mine) running = null;
      if (stopped || left()) return handle.stop();
      if (result === false) return handle.stop();
      if (again) { again = false; return run("show"); }
      wait();
    }
    // readOnShow: false is for a slow check that a tab coming back is no reason
    // to repeat: it waits a whole interval from the return instead.
    const shown = () => { if (hidden()) return; if (readOnShow) run("show"); else if (!running && !timer) wait(); };
    const handle = {
      stop() {
        if (stopped) return;
        stopped = true; clearTimeout(timer); timer = null;
        running?.abort(); running = null;
        doc?.removeEventListener?.("visibilitychange", shown);
        polls.delete(handle); pagePolls.delete(handle);
        firstDone();
      },
      // Read now, or straight after the read still running (a new pod picked).
      now() { run("now"); },
      // Cancel the read running and read again at once (another pod picked).
      restart() { if (running) { running.abort(); again = true; } else run(); },
      get stopped() { return stopped; },
      first,
    };
    if (!background) doc?.addEventListener?.("visibilitychange", shown);
    if (page) pagePolls.add(handle);
    else if (dialog) polls.add(handle);
    if (later) wait(); else run("start");
    return handle;
  }
  function stopPolls() { [...polls].forEach(p => p.stop()); }
  function stopPagePolls() { [...pagePolls].forEach(p => p.stop()); }
  function timedOut(after) {
    const message = `No response in ${Math.round(after / 1000)} s`;
    if (typeof DOMException === "function") return new DOMException(message, "TimeoutError");
    return Object.assign(new Error(message), { name: "TimeoutError" });
  }
  const pollCancelled = signal => !!signal?.aborted && signal.reason?.name !== "TimeoutError";

  if (typeof document !== "undefined" && document.addEventListener) {
    document.addEventListener("input", event => { const box = event.target.closest?.(".qty"); if (box && !event.target.matches('input[type="hidden"]')) quantityUpdate(box); });
    document.addEventListener("change", event => { const box = event.target.closest?.(".qty"); if (box && !event.target.matches('input[type="hidden"]')) quantityUpdate(box); });
    document.addEventListener("focusout", event => { const box = event.target.closest?.(".qty"); if (box) quantityUpdate(box); });
  }

  /* The dialog engine (design.md, Dialog shapes). Every dialog is one of
     five shapes, built from one spec, so they read the same way:

       review   before something happens: what, where, the one notice, the
                objects, Details, the tick when there is something to accept,
                and a button named for the result
       form     a change to fill in: its fields, then Save or Next
       watch    a job under way: where it has got to, what it is doing now
       confirm  one question with a yes and a no
       info     something to read, and Close

     spec:
       shape     one of the five
       subject   what the dialog asks about or edits, shown in its header
                 under the title: { kind, name, where, status: [label, tone],
                 chips: [[label, tone]], change: [was, now] }
       lead      the one sentence, as HTML
       steps     { list: [{ title, detailHtml }], current } - a multi-step job
                 or form, as a track; progress then fills its current step
       progress  { value, label } - a bar for work under way
       issues    [[tone, text or {short, more}]] - the one notice, short lines
       issuesTitle, issueActions   its title and the buttons that fix it
       body      the content, as HTML: fields, objects, a host table
       details   HTML, or [{ summary, html, open, key }] - behind disclosures
       ack       { id, sentence, onchange } - asked only for a review or a
                 confirm, and only when there is a warning to accept or an
                 interruption the action always causes
       actions   { dismiss: label or { label, onclick }, primary: { label,
                 onclick, id, danger, disabled }, start: HTML }
     Returns HTML for modal() or #mbody; UI.openDialog(title, spec) opens it. */
  const SHAPES = new Set(["review", "form", "watch", "confirm", "info"]);
  const DISMISS = { review: "Cancel", form: "Cancel", confirm: "Cancel", watch: "Close", info: "Close" };
  /* What the dialog acts on, for its header: the object, its kind and
     where it is, its state and the change. In a dialog the header shows it
     under the title (syncDialogHead); the body keeps it as a template, so it
     travels with the body and is never on the page twice. */
  const subjectHtml = subject => {
    if (!subject) return "";
    const chips = [...(subject.status ? [subject.status] : []), ...(subject.chips || [])].filter(Boolean)
      .map(([label, t]) => chip(label, t, { size: "slim" })).join("");
    const where = [subject.kind, subject.where].filter(Boolean).map(text).join(" · ");
    const change = subject.change ? `<span class="ui-head-change"><code>${text(subject.change[0])}</code><span aria-hidden="true">→</span><code>${text(subject.change[1])}</code></span>` : "";
    return `<template class="ui-dialog-head"><span class="ui-head-name">${text(subject.name)}</span>`
      + `${where ? `<span class="ui-head-where">${where}</span>` : ""}${chips ? `<span class="ui-head-chips">${chips}</span>` : ""}${change}</template>`;
  };
  const detailsHtml = details => {
    if (!details) return "";
    if (typeof details === "string") return more("Details", details);
    return details.filter(Boolean).map(d => more(d.summary, d.html, !!d.open, d.key || d.summary)).join("");
  };
  const dialog = (spec = {}) => {
    const shape = SHAPES.has(spec.shape) ? spec.shape : "info";
    const issues = (spec.issues || []).filter(([, said]) => said);
    const blocked = issues.some(([t]) => t === "bad");
    const warned = issues.some(([t]) => t === "warn");
    const title = spec.issuesTitle || (blocked ? ({ review: "This cannot go ahead", confirm: "This cannot go ahead" }[shape] || "Something is wrong") : warned ? "Check first" : "");
    const act = spec.actions || {};
    const dismissed = act.dismiss === undefined ? DISMISS[shape] : act.dismiss;
    const dismissButton = !dismissed ? "" : typeof dismissed === "string" ? cancel(dismissed)
      : button(dismissed.label, dismissed.onclick || "closeModal()", { attrs: 'data-dialog-dismiss="true"' });
    const p = act.primary;
    // A blocked review or confirm offers nothing to press but the way out.
    const primary = p && !(blocked && (shape === "review" || shape === "confirm"))
      ? button(p.label, p.onclick, { kind: p.danger ? "danger" : "pri", id: p.id || "", disabled: !!p.disabled, attrs: p.attrs || "" }) : "";
    const asks = spec.ack && !blocked && (shape === "review" || shape === "confirm");
    const stopped = blocked && (shape === "review" || shape === "confirm");
    const findings = issues.length ? notices(issues, title, {actions:spec.issueActions || "", blocked:stopped}) : "";
    return `<div class="ui-dialog ui-dialog-${shape} ui-stack">`
      + subjectHtml(spec.subject)
      + (stopped ? findings : "")
      + (spec.lead ? lead(spec.lead) : "")
      + (spec.steps ? track(spec.steps.list || [], spec.steps.current ?? 0, { ...(spec.progress || {}), unit: spec.steps.unit || "Step" }) : "")
      + (spec.progress && !spec.steps ? progress(spec.progress.value ?? null, spec.progress) : "")
      + (stopped ? "" : findings)
      + (spec.body || "")
      + detailsHtml(spec.details)
      + (asks ? ack(spec.ack.id, spec.ack.sentence, { onchange: spec.ack.onchange || "" }) : "")
      + (dismissButton || primary || act.start ? actions(`${dismissButton}${primary}`, act.start || "") : "")
      + `</div>`;
  };
  const openDialog = (title, spec, { wide = false, context = "", child = false } = {}) =>
    (child && typeof childModal === "function" ? childModal : modal)(title, dialog(spec), wide, context);

  return { factIcon, withFactIcons, card, spark, strip, dialog, openDialog, head: subjectHtml, track, lead, callout, notices, splitIssue, SHORT_CHARS, section, facts, activity, logTail, summary, summaryPart, reason, list, checklist, steps, progress, meter, table, more, ack,
    fields, field, typedConfirm, chip, button, actions, cancel, error, empty, stats, guide,
    pageHeader, moduleHeader, settingsCard, settingsGrid, saveBar, collectionHeader, workspace, workspaceNav, selectWorkspace, navigateWorkspace,
    sectionForm: dialogSectionForm, sectionNavigation: dialogSectionNavigation,
    statusDot, insightList, selectSection: selectDialogSection, masterDetail: dialogMasterDetail,
    quantity, parseMemory, parseCpu, who, reviewFlow, poll, stopPolls, stopPagePolls, pollCancelled };
})();
window.UI = UI;

/* Dialogs written before these components still have their buttons in a row
   somewhere in the body - sometimes with notes below them. The row of
   buttons that ends the dialog (Cancel, Close or a primary action) is moved
   to the end and styled as its actions, so every dialog closes the same way. */
function normaliseDialogActions(body) {
  if (!body) return;
  const footer = [...body.children].find(el => el.classList.contains("ui-actions"));
  if (footer && footer !== body.lastElementChild) body.appendChild(footer);
  if (body.querySelector(".ui-actions")) return;
  const rows = [...body.children].filter(el => el.matches(".row, .modalactions") && el.children.length
    && [...el.children].every(child => child.matches("button, .btn, a.btn"))
    && [...el.children].some(child => child.matches(".pri, .danger") || /^(cancel|close|done)$/i.test(child.textContent.trim())));
  const row = rows[rows.length - 1];
  if (!row) return;
  row.removeAttribute("style");
  row.classList.remove("row", "modalactions");
  row.classList.add("ui-actions", "legacy");
  body.appendChild(row);
}
window.normaliseDialogActions = normaliseDialogActions;

/* One explanation box at most. A dialog's first plain note stays where it
   is; any further ones fold into a single "How this works" at its foot.
   Warnings, errors, good news and notes with controls in them are left
   alone - they need to be seen, or used. */
function foldDialogNotes(body) {
  if (!body) return;
  const panes = body.querySelectorAll(".stepper-pane");
  if (panes.length) { panes.forEach(foldDialogNotes); return; }
  const plain = [...body.querySelectorAll(".note")].filter(note => !note.matches(".warn, .bad, .good, .crit, .dependency-danger")
    && !note.id && !note.hidden && !note.closest(".dialog-more, .ui-more, [hidden]")
    && !note.querySelector("button, input, select, textarea, a[onclick], .btn") && note.textContent.trim());
  if (plain.length < 2) return;
  let more = body.querySelector(":scope > details.dialog-more");
  if (!more) {
    more = document.createElement("details");
    more.className = "ui-more dialog-more";
    more.innerHTML = '<summary>How this works</summary><div class="ui-more-body"></div>';
    const actions = body.querySelector(":scope > .ui-actions, :scope .stepper-foot");
    if (actions) actions.parentNode.insertBefore(more, actions); else body.appendChild(more);
  }
  const into = more.querySelector(".ui-more-body");
  plain.slice(1).forEach(note => { const p = document.createElement("p"); p.innerHTML = note.innerHTML; into.appendChild(p); note.remove(); });
}
window.foldDialogNotes = foldDialogNotes;
// Dialogs that draw their body again later (a check finishing, a step
// moving on) get the same treatment.
if (typeof MutationObserver === "function" && typeof document.querySelector === "function") {
  const body = document.querySelector("#mbody");
  if (body) new MutationObserver(() => { normaliseDialogActions(body); foldDialogNotes(body); restoreDialogDisclosures(body); }).observe(body, { childList: true, subtree: true });
}

/* A page header's ⋯: the actions besides its main one. Each item is
   { label, run, icon?, need?, tip?, danger? }. run goes into the onclick
   attribute as it is: pass values through jsq(), as every handler does. Falsy
   items are left out, and
   with none left there is no menu. A header shows one main button and this
   beside it, so it fits on one line at any width. */
function menuItems(items) {
  return (items || []).filter(Boolean).map(item => `<button type="button"${item.need ? ` data-need="${esc(item.need)}"` : ""}${item.tip ? ` title="${esc(item.tip)}"` : ""}${item.danger ? ' class="danger"' : ""}
      onclick="this.closest('details').open=false;${item.run}">${item.icon ? icon(item.icon) : ""}${esc(item.label)}</button>`).join("");
}
function moreMenu(items, label = "More actions", summaryClass = "btn") {
  const rows = (items || []).filter(Boolean);
  if (!rows.length) return "";
  const dots = summaryClass === "btn";
  return `<details class="actionmenu headmenu"><summary class="${summaryClass}"${dots ? ` aria-label="${esc(label)}"` : ""}>${dots ? "⋯" : esc(label)}</summary>
    <div class="actionmenu-pop">${menuItems(rows)}</div></details>`;
}
/* Collection preferences share the action menu's placement, dismissal and
   role checks. Controls stay inside it rather than adding toolbar rows. */
function listOptions(controls, items) {
  return `<details class="actionmenu headmenu list-options"><summary class="btn" aria-label="List options"><span class="list-options-label">Options</span>${icon("sliders")}</summary>
    <div class="actionmenu-pop list-options-pop">${controls}${menuItems(items)}</div></details>`;
}
/* The dot between the things a summary line points to (design.md "Summary line"). */
const SUM_DOT = ' <span class="dim sum-dot" aria-hidden="true">·</span> ';
if (typeof window !== "undefined") window.SUM_DOT = SUM_DOT;
/* The top of a page: one line saying how things stand, and the numbers
   behind it a tap away. Items are HTML; the detail stays open across the
   page's own refreshes until closed. */
function summaryLine(id, items, detail, label = "Details") {
  const open = !!(STATE.sumOpen || {})[id];
  return `<div class="sumline">${(items || []).filter(Boolean).map(item => `<span class="sumitem">${item}</span>`).join("")}
    ${detail ? `<button type="button" class="sumtoggle" aria-expanded="${open}" aria-controls="sum-${id}" onclick="summaryToggle(${jsq(id)},this)">${esc(label)}<span class="chev" aria-hidden="true">▾</span></button>` : ""}</div>
    ${detail ? `<div class="sumdetail" id="sum-${id}"${open ? "" : " hidden"}>${detail}</div>` : ""}`;
}
function summaryToggle(id, button) {
  STATE.sumOpen = STATE.sumOpen || {};
  const open = !STATE.sumOpen[id];
  STATE.sumOpen[id] = open;
  const detail = document.getElementById(`sum-${id}`);
  if (detail) detail.hidden = !open;
  if (button) button.setAttribute("aria-expanded", String(open));
}
if (typeof window !== "undefined") { window.summaryLine = summaryLine; window.summaryToggle = summaryToggle; }

/* A card's or a row's buttons: the first `shown` as buttons, the rest in the
   same ⋯ menu the page headers use, so every card and row reads the same way
   and none runs onto a second line. Items as for moreMenu, plus pri; plain,
   a button that shows its label without its icon; and group: the menu puts a
   heading over each run of items with a new group. */
function actionBar(items, { shown = 2, label = "More actions", iconOnly = false } = {}) {
  const rows = (items || []).filter(Boolean);
  const button = item => `<button type="button" class="btn sm${iconOnly ? " iconic" : ""}${item.pri ? " pri" : ""}${item.danger ? " danger" : ""}"${item.need ? ` data-need="${esc(item.need)}"` : ""}${item.tip ? ` title="${esc(item.tip)}"` : ""}${item.ariaLabel ? ` aria-label="${esc(item.ariaLabel)}"` : ""}${item.disabled ? " disabled" : ""}${item.plain ? ' data-plain="true"' : ""}
    onclick="${item.run}">${item.icon ? icon(item.icon) : ""}${iconOnly && item.icon ? `<span class="sr-only">${esc(item.label)}</span>` : esc(item.label)}</button>`;
  const rest = rows.slice(shown);
  const heading = (item, i) => item.group && item.group !== rest[i - 1]?.group ? `<div class="actionmenu-group" aria-hidden="true">${esc(item.group)}</div>` : "";
  return `<div class="actionbar">${rows.slice(0, shown).map(button).join("")}${rest.length ? `<details class="actionmenu"><summary class="btn sm" aria-label="${esc(label)}">⋯</summary>
    <div class="actionmenu-pop">${rest.map((item, i) => `${heading(item, i)}<button type="button"${item.need ? ` data-need="${esc(item.need)}"` : ""}${item.tip ? ` title="${esc(item.tip)}"` : ""}${item.danger ? ' class="danger"' : ""}${item.disabled ? " disabled" : ""}
      onclick="this.closest('details').open=false;${item.run}">${item.icon ? icon(item.icon) : ""}${esc(item.label)}</button>`).join("")}</div></details>` : ""}</div>`;
}
if (typeof window !== "undefined") window.actionBar = actionBar;

/* A setting: its label and one line of help on the left, its control on
   the right - a switch, a number and its unit, a choice, a short text. */
function settingRow(label, help, control) {
  // The control is named by the setting's label, which stays a <b> so it looks the same.
  const [html, id] = withControlId(control);
  const named = id ? html.replace(/<(input|select|textarea)\b/, `<$1 aria-labelledby="${id}-label"`) : html;
  return `<div class="srow"><div class="srow-l"><b${id ? ` id="${id}-label"` : ""}>${label}</b>${help ? `<small>${help}</small>` : ""}</div><div class="srow-c">${named}</div></div>`;
}
/* Something Homestead runs or talks to: its name and state, what it is doing,
   and its buttons (an actionBar) - its settings open in a dialog. */
function serviceRow(name, state, detail, actions) {
  return `<div class="svcrow"><div class="svcrow-l"><b>${name}</b>${state ? ` ${state}` : ""}${detail ? `<small>${detail}</small>` : ""}</div>${actions || ""}</div>`;
}
if (typeof window !== "undefined") { window.settingRow = settingRow; window.serviceRow = serviceRow; }

/* Shared navigation for section forms and externally managed setup guides.
   Handlers are JavaScript, escaped here once; keys and titles are plain text. */
/* A section the form cannot set yet says when, in a tab and the phone picker. */
const laterWords = later => later.charAt(0).toLowerCase() + later.slice(1);
function dialogSectionNavigation(id, sections, { current = 0, always = false, onSelect = key => `UI.selectSection(${jsArg(id)},${jsArg(key)})`, onChange = `UI.selectSection(${jsArg(id)},this.value)`, guide = false } = {}) {
  const label = always ? "Section" : "Step";
  const keyOf = (section, i) => String(section.key ?? i);
  return `<label class="dialog-section-picker">${label}<select id="${esc(id)}_section" aria-label="${label}" onchange="${esc(onChange)}">${sections.map((section, i) => `<option value="${esc(keyOf(section, i))}"${i === current ? " selected" : ""}>${esc(section.title)}${section.later ? ` · ${esc(laterWords(section.later))}` : always ? "" : ` · ${i + 1} of ${sections.length}`}</option>`).join("")}</select></label>
    <div class="stepper-head" ${guide ? 'aria-label="Setup steps"' : `role="tablist" aria-label="${always ? "Sections" : "Steps"}" aria-orientation="vertical"`}>${sections.map((section, i) => {
      const key = keyOf(section, i), selected = i === current;
      // Greyed, but it still opens (its pane says why), so it is named, not disabled.
      const later = section.later ? ` data-later aria-label="${esc(`${section.title}, ${laterWords(section.later)}`)}"` : "";
      return `<button type="button" ${guide ? (selected ? 'aria-current="step"' : '') : `role="tab" id="${esc(id)}-tab-${esc(key)}" aria-controls="${esc(id)}-pane-${esc(key)}" aria-selected="${selected}" tabindex="${selected ? 0 : -1}"`} class="stepper-chip${selected ? " on" : ""}${section.later ? " later" : ""}"${later} data-i="${i}" data-key="${esc(key)}" onclick="${esc(onSelect(key))}">${esc(section.title)}${section.later ? `<small>${esc(section.later)}</small>` : ""}</button>`;
    }).join("")}</div>`;
}

/* All panes stay mounted, preserving unsaved fields when moving between sections.
   Create forms advance with Next; editors expose their save/review on every section. */
function dialogSectionForm(id, sections, finishHtml, { always = false, noticeHtml = "", cancelHtml = UI.cancel(), page = false } = {}) {
  const list = sections.filter(Boolean);
  if (!list.length) throw new Error("A section form needs at least one section");
  return `<div class="stepper dialog-rail${always ? " section-editor" : ""}${page ? " section-page" : ""}" id="${esc(id)}" data-step="0">
    ${dialogSectionNavigation(id, list, { always })}
    ${list.map((section, i) => {
      const key = String(section.key ?? i);
      return `<div class="stepper-pane" role="tabpanel" aria-labelledby="${esc(id)}-tab-${esc(key)}" id="${esc(id)}-pane-${esc(key)}" data-i="${i}" data-key="${esc(key)}"${section.later ? " data-later" : ""}${i ? " hidden" : ""}>${section.lead ? UI.lead(esc(section.lead)) : ""}${section.html}</div>`;
    }).join("")}
    ${noticeHtml ? `<div class="dialog-rail-notice">${noticeHtml}</div>` : ""}
    ${UI.actions((always ? finishHtml : `<span data-finish${list.length > 1 ? " hidden" : ""}>${finishHtml}</span>`) +
      (!always && list.length > 1 ? UI.button("Next", `stepGo(${jsArg(id)},1,true)`, {kind:"pri",attrs:"data-next"}) : ""),
      cancelHtml + (always ? "" : UI.button("Back", `stepGo(${jsArg(id)},-1,true)`, {attrs: 'data-dialog-dismiss="true" data-back hidden'})), {className:"stepper-foot"})}
  </div>`;
}
function selectDialogSection(id, key) {
  const root = document.getElementById(id);
  const panes = [...(root?.querySelectorAll(":scope > .stepper-pane") || [])];
  const index = panes.findIndex(pane => pane.dataset.key === String(key));
  if (index >= 0) stepGo(id, index);
}
// Compatibility for existing create/edit callers; layout lives in sectionForm.
function stepper(id, sections, finishHtml, options) {
  return UI.sectionForm(id, sections, finishHtml, options);
}

/* A grouped list and one selected detail, stacked on phones. Domain actions and
   polling stay with the caller; this owns navigation and disclosure structure. */
function dialogMasterDetail(groups, selectedKey, detailHtml, { label = "Items", detailLabel = "Selected item", onSelect } = {}) {
  const rows = items => items.map(item => `<button type="button"${String(item.key) === String(selectedKey) ? ' aria-current="true"' : ''} onclick="${esc(onSelect(item.key))}"><span>${item.tone ? UI.statusDot(item.tone) : ""}${esc(item.title)}</span>${item.detail ? `<small${item.attention ? ' class="needs-attention"' : ''}>${esc(item.detail)}</small>` : ""}</button>`).join("");
  return `<div class="dialog-rail dialog-master-detail"><nav class="dialog-master-nav" aria-label="${esc(label)}">${groups.filter(group => group.items.length).map(group =>
    group.collapsed ? UI.more(group.title, rows(group.items), group.items.some(item => String(item.key) === String(selectedKey)), group.key) : UI.section(group.title, rows(group.items))).join("")}</nav>
    <section class="dialog-master-content" aria-label="${esc(detailLabel)}">${detailHtml}</section></div>`;
}
function stepGo(id, to, relative) {
  const root = document.getElementById(id);
  if (!root) return;
  const panes = [...root.querySelectorAll(":scope > .stepper-pane")], chips = [...root.querySelectorAll(".stepper-chip")];
  let next = Math.max(0, Math.min(panes.length - 1, relative ? +root.dataset.step + to : to));
  // Next and Back step over a section that can only be set later; a tab still opens it.
  if (relative && to) while (panes[next]?.dataset.later !== undefined && next + Math.sign(to) >= 0 && next + Math.sign(to) < panes.length) next += Math.sign(to);
  // A step can hold the form until it is answered: data-guard names a
  // function given the step being left, which returns false to stay.
  const guard = root.dataset.guard && window[root.dataset.guard];
  if (guard && next > +(root.dataset.step || 0) && guard(+(root.dataset.step || 0)) === false) return;
  root.dataset.step = next;
  panes.forEach((pane, i) => { pane.hidden = i !== next; });
  chips.forEach((chip, i) => { chip.classList.toggle("on", i === next); chip.setAttribute("aria-selected", String(i === next)); chip.tabIndex = i === next ? 0 : -1; });
  const last = next === panes.length - 1, nextButton = root.querySelector("[data-next]");
  const back = root.querySelector("[data-back]"); if (back) back.hidden = !next;
  const picker = root.querySelector(".dialog-section-picker select"); if (picker) picker.value = panes[next]?.dataset.key ?? String(next);
  if (nextButton) { nextButton.hidden = last; if (!last) nextButton.textContent = "Next"; }
  const finish = root.querySelector("[data-finish]");
  if (finish) finish.hidden = !last;
  const chip = chips[next], head = chip?.parentElement;
  if (head && head.scrollWidth > head.clientWidth) {
    const item = chip.getBoundingClientRect(), strip = head.getBoundingClientRect();
    if (item.left < strip.left) head.scrollLeft -= strip.left - item.left;
    else if (item.right > strip.right) head.scrollLeft += item.right - strip.right;
  }
  const body = root.closest("#mbody") || root.closest(".modalbox");
  if (body) { body.scrollTop = 0; const dialog = body.closest(".modalbox"); if (dialog) dialog.scrollTop = 0; }
}
if (typeof window !== "undefined") { window.stepper = stepper; window.stepGo = stepGo; }

/* A main button that opens a choice - ＋ Import and its kinds. */
const menuButton = (label, items) => moreMenu(items, label, "btn pri");
if (typeof window !== "undefined") { window.moreMenu = moreMenu; window.menuButton = menuButton; }

/* A "…" menu opens against the screen, not its row: below its button when
   there is room, above when not. A card's overflow still clips a
   fixed box inside it - the card, not the screen, is what it is placed in -
   so an open menu moves to the page itself, in an open <details> of its own
   so its items' this.closest('details').open=false still closes it, and goes
   back when it closes. One open menu at a time; a click elsewhere, a scroll
   or Escape closes it. */
if (typeof document !== "undefined" && typeof document.addEventListener === "function"
    && typeof window !== "undefined" && typeof window.addEventListener === "function") {
  const place = (button, pop) => {
    const at = button.getBoundingClientRect();
    pop.style.position = "fixed";
    pop.style.bottom = "auto";
    pop.style.right = "auto";
    const width = pop.offsetWidth, height = pop.offsetHeight;
    const below = at.bottom + 6 + height <= window.innerHeight - 8;
    pop.style.top = `${below ? at.bottom + 6 : Math.max(8, at.top - 6 - height)}px`;
    pop.style.left = `${Math.max(8, Math.min(at.right - width, window.innerWidth - width - 8))}px`;
  };
  const lift = details => {
    const pop = details.querySelector(":scope > .actionmenu-pop"), button = details.querySelector("summary");
    if (!pop || !button) return;
    const shell = document.createElement("details");
    shell.className = "actionmenu-portal";
    shell.appendChild(document.createElement("summary"));
    shell.appendChild(pop);
    shell.open = true;
    shell.owner = details;
    details.shell = shell;
    document.body.appendChild(shell);
    place(button, pop);
  };
  const lower = details => {
    const shell = details.shell;
    if (!shell) return;
    details.shell = null;
    const pop = shell.querySelector(".actionmenu-pop");
    if (pop && details.isConnected) {
      ["position", "top", "left", "right", "bottom"].forEach(key => { pop.style[key] = ""; });
      details.appendChild(pop);
    }
    shell.remove();
    if (details.open) details.open = false;
  };
  window.closeActionMenu = details => lower(details.owner || details);
  // A page repaint can take a row away with its menu open.
  const sweep = () => document.querySelectorAll("details.actionmenu-portal").forEach(shell => {
    if (!shell.owner?.isConnected || !shell.owner.open) { if (shell.owner) shell.owner.shell = null; shell.remove(); }
  });
  document.addEventListener("click", event => {
    const summary = event.target.closest?.("#mbody details[data-disclosure] > summary");
    if (summary) dialogDisclosureState.set(dialogDisclosureKey(summary.parentElement), !summary.parentElement.open);
  });
  document.addEventListener("toggle", event => {
    const details = event.target;
    if (details.matches?.("details.actionmenu-portal")) {
      if (!details.open && details.owner) lower(details.owner);
      return;
    }
    if (!details.matches?.("details.actionmenu")) return;
    if (!details.open) return lower(details);
    document.querySelectorAll("details.actionmenu[open]").forEach(other => { if (other !== details) other.open = false; });
    sweep();
    if (!details.shell) lift(details);
  }, true);
  document.addEventListener("click", event => {
    const path = event.composedPath();
    document.querySelectorAll("details.actionmenu[open]").forEach(d => {
      // A control can redraw itself while this click is still bubbling
      // (sorting does). Its original event path still belongs to the menu.
      if (!d.contains(event.target) && !d.shell?.contains(event.target) && !path.includes(d) && !path.includes(d.shell)) d.open = false;
    });
  });
  // Escape closes an open menu, not the dialog around it.
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    const open = document.querySelectorAll("details.actionmenu[open]");
    if (!open.length) return;
    event.stopPropagation();
    open.forEach(d => { d.open = false; });
  }, true); // before the page's own Escape, which closes the dialog
  window.addEventListener("scroll", event => {
    if (event.target?.closest?.(".actionmenu-portal")) return;
    document.querySelectorAll("details.actionmenu[open]").forEach(d => { d.open = false; });
  }, { passive: true, capture: true });
  setInterval(sweep, 1000);
}

/* A small comparison keeps items as columns, so the same metric lines up.
   Four columns fit on a phone; larger comparisons scroll within the matrix.
   Like UI.table, headings are text and values are already escaped HTML. */
function comparisonTable(columns, rows, caption) {
  return `<div class="tblwrap comparison-scroll" role="region" aria-label="${esc(caption)}"${columns.length > 4 ? ' tabindex="0"' : ""}><table class="tbl stack comparison-table" style="--comparison-columns:${columns.length}">
    <caption class="sr-only">${esc(caption)}</caption><thead><tr><th scope="col">Host</th>
    ${columns.map(c => `<th scope="col"${c.selected ? ' class="selected"' : ''}${c.attrs || ""}>${c.html}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(r => `<tr${r.phone === false ? ' class="comparison-extra"' : ''}><th scope="row">${esc(r.label)}</th>
      ${r.values.map((v, i) => `<td${columns[i].selected ? ' class="selected"' : ''}${columns[i].attrs || ""}>${v}</td>`).join("")}</tr>`).join("")}</tbody>
    </table></div>`;
}

/* Disclosures survive polling within a dialog. New dialogs reset this memory;
   the dialog stack keeps the original DOM and its disclosure state. */
let dialogDisclosureState = new Map();
const restoredDialogDisclosures = new WeakSet();
window.resetDialogDisclosures = () => { dialogDisclosureState = new Map(); };
function dialogDisclosureKey(detail) {
  return `${detail.closest("[data-operation], .stepper-pane")?.dataset.operation || detail.closest(".stepper-pane")?.id || ""}:${detail.dataset.disclosure}`;
}
function restoreDialogDisclosures(body) {
  body?.querySelectorAll("details[data-disclosure]").forEach(detail => {
    if (restoredDialogDisclosures.has(detail)) return;
    restoredDialogDisclosures.add(detail);
    const key = dialogDisclosureKey(detail);
    if (dialogDisclosureState.has(key)) detail.open = dialogDisclosureState.get(key);
  });
}
/* A field that needs fixing: the reason under it, the field marked invalid,
   shown and focused. The note goes once the field changes. */
window.fieldError = (field, message) => {
  if (typeof field === "string") field = document.querySelector(field);
  if (!field) return toast(message, "bad");
  const id = `${field.id || "field"}-error`;
  let note = document.getElementById(id);
  if (!note) {
    note = document.createElement("div");
    note.id = id; note.className = "ui-field-error"; note.setAttribute("role", "alert");
    (field.closest(".f, .ui-field") || field.parentElement).appendChild(note);
  }
  note.textContent = message;
  field.setAttribute("aria-invalid", "true");
  field.setAttribute("aria-describedby", id);
  field.addEventListener("input", () => { note.remove(); field.removeAttribute("aria-invalid"); field.removeAttribute("aria-describedby"); }, { once: true });
  window.revealDialogField(field);
};
window.revealDialogField = field => {
  if (typeof field === "string") field = document.querySelector(field);
  if (!field) return;
  const pane = field.closest(".stepper-pane");
  if (pane) stepGo(pane.closest(".stepper").id, Number(pane.dataset.i));
  for (let parent = field.parentElement; parent; parent = parent.parentElement) {
    if (parent.matches("details")) parent.open = true;
  }
  field.scrollIntoView({ block: "nearest" }); field.focus();
};
if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("click", event => {
    const summary = event.target.closest?.("#mbody details[data-disclosure] > summary");
    if (summary) dialogDisclosureState.set(dialogDisclosureKey(summary.parentElement), !summary.parentElement.open);
  });
  document.addEventListener("toggle", event => {
    const detail = event.target;
    if (detail.matches?.("#mbody details[data-disclosure]"))
      dialogDisclosureState.set(dialogDisclosureKey(detail), detail.open);
  }, true);
  document.addEventListener("keydown", event => {
    const tab = event.target.closest?.('.dialog-rail [role="tab"], .settings-nav [role="tab"]');
    if (!tab || !["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const tabs = [...tab.parentElement.querySelectorAll('[role="tab"]')], current = tabs.indexOf(tab);
    const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 : (current + (event.key === "ArrowDown" ? 1 : -1) + tabs.length) % tabs.length;
    tabs[next].focus(); tabs[next].click();
  });
  document.addEventListener("invalid", event => {
    if (event.target.closest?.("#mbody")) window.revealDialogField(event.target);
  }, true);
}

/* Suggestions for a text field. A <datalist> list is drawn by the browser,
   which places and sizes it as it likes: offset from its field, narrower
   than it, and spilling out of a dialog (#290). So every input with a
   list= shows the same suggestions in a list of ours instead - under the
   field, its width, kept inside the dialog, and above the field when there
   is no room below. The <datalist> stays the source, read when the list
   opens, so a page that fills it later needs nothing more. */
if (typeof document !== "undefined" && typeof document.addEventListener === "function"
    && typeof window !== "undefined" && typeof window.addEventListener === "function") {
  let pop = null, field = null, active = -1, shown = [], picking = false;
  const upgrade = input => {
    if (!input?.matches?.("input[list]")) return input?.dataset?.suggest ? input : null;
    input.dataset.suggest = input.getAttribute("list");
    input.removeAttribute("list");
    input.setAttribute("autocomplete", "off");
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    return input;
  };
  const choices = input => {
    const list = document.getElementById(input.dataset.suggest || "");
    const all = [...new Set([...(list?.options || [])].map(option => option.value).filter(Boolean))];
    const typed = input.value.trim().toLowerCase();
    return typed ? all.filter(value => value.toLowerCase().includes(typed) && value.toLowerCase() !== typed) : all;
  };
  const place = () => {
    if (!pop || !field?.isConnected) return close();
    const at = field.getBoundingClientRect();
    const box = field.closest(".modalbox")?.getBoundingClientRect() || { top: 0, bottom: window.innerHeight };
    const top = Math.max(8, box.top + 8), bottom = Math.min(window.innerHeight - 8, box.bottom - 8);
    pop.style.left = `${at.left}px`;
    pop.style.width = `${at.width}px`;
    pop.style.maxHeight = "";
    const wanted = Math.min(pop.scrollHeight, 240), below = bottom - at.bottom - 4, above = at.top - top - 4;
    const up = wanted > below && above > below;
    const room = Math.max(80, up ? above : below);
    pop.style.maxHeight = `${Math.min(240, room)}px`;
    pop.style.top = `${up ? at.top - 4 - Math.min(wanted, room) : at.bottom + 4}px`;
    pop.dataset.side = up ? "above" : "below";
  };
  const mark = index => {
    active = index;
    [...(pop?.children || [])].forEach((item, i) => item.setAttribute("aria-selected", String(i === index)));
    const item = pop?.children[index];
    if (item) { field.setAttribute("aria-activedescendant", item.id); item.scrollIntoView({ block: "nearest" }); }
    else field?.removeAttribute("aria-activedescendant");
  };
  const close = () => {
    pop?.remove();
    pop = null; shown = []; active = -1;
    if (field) { field.setAttribute("aria-expanded", "false"); field.removeAttribute("aria-activedescendant"); field.removeAttribute("aria-controls"); }
    field = null;
  };
  const open = input => {
    const found = choices(input);
    if (!found.length || field !== input) close();
    if (!found.length) return;
    field = input;
    shown = found;
    if (!pop) {
      pop = document.createElement("ul");
      pop.className = "suggest-pop";
      pop.id = "suggestPop";
      pop.setAttribute("role", "listbox");
      // Pressing an item must not take focus from the field first.
      pop.addEventListener("mousedown", event => event.preventDefault());
      pop.addEventListener("click", event => {
        const item = event.target.closest("li");
        if (item) pick(+item.dataset.index);
      });
      document.body.appendChild(pop);
    }
    pop.replaceChildren(...shown.map((value, i) => {
      const item = document.createElement("li");
      item.id = `suggestPop${i}`;
      item.dataset.index = String(i);
      item.setAttribute("role", "option");
      item.setAttribute("aria-selected", "false");
      item.textContent = value;
      return item;
    }));
    input.setAttribute("aria-expanded", "true");
    input.setAttribute("aria-controls", pop.id);
    active = -1;
    place();
  };
  const pick = index => {
    const input = field, value = shown[index];
    if (!input || value === undefined) return;
    input.value = value;
    close();
    // Tell the page, without opening the list again on its own input event.
    picking = true;
    try {
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
    } finally { picking = false; }
  };
  // Before the browser can show its own list: on the press, and on focus by keyboard.
  document.addEventListener("pointerdown", event => upgrade(event.target), true);
  document.addEventListener("focusin", event => upgrade(event.target), true);
  document.addEventListener("click", event => {
    const input = upgrade(event.target);
    if (input) open(input);
    else if (pop && !pop.contains(event.target)) close();
  });
  document.addEventListener("input", event => {
    if (!picking && event.target?.dataset?.suggest && event.target === document.activeElement) open(event.target);
  });
  document.addEventListener("focusout", event => { if (event.target === field) close(); });
  document.addEventListener("keydown", event => {
    const input = upgrade(event.target);
    if (!input) return;
    const isOpen = pop && field === input;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!isOpen) { open(input); if (pop) mark(event.key === "ArrowDown" ? 0 : shown.length - 1); return; }
      mark((active + (event.key === "ArrowDown" ? 1 : -1) + shown.length) % shown.length);
    } else if (event.key === "Enter" && isOpen && active >= 0) {
      event.preventDefault();
      pick(active);
    } else if (event.key === "Escape" && isOpen) {
      // Close the list, not the dialog around it.
      event.preventDefault(); event.stopPropagation();
      close();
    } else if (event.key === "Tab" && isOpen) close();
  }, true); // before the page's own Escape, which closes the dialog
  window.addEventListener("resize", place);
  window.addEventListener("scroll", event => { if (event.target !== pop) place(); }, { passive: true, capture: true });
}

/* Labels name their fields (#505). A hand-written field block - a <label>
   and then its control, as in <div class="f"> - is linked as it is drawn:
   the control gets an id when it has none and the label a for, so a screen
   reader reads the label and clicking it focuses the field. */
function linkFieldLabels(root) {
  for (const label of root.querySelectorAll?.("label:not([for]):not([data-wraps])") || []) {
    if (label.querySelector("input, select, textarea")) { label.dataset.wraps = "1"; continue; }
    const control = [...(label.parentElement?.querySelectorAll("input:not([type=hidden]), select, textarea") || [])]
      .find(e => !e.labels?.length && !e.getAttribute("aria-label") && (label.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING));
    if (!control) continue;
    if (!control.id) control.id = `field-${++linkFieldLabels.next}`;
    label.htmlFor = control.id;
  }
}
linkFieldLabels.next = 0;
if (typeof window !== "undefined") window.linkFieldLabels = linkFieldLabels;
if (typeof document !== "undefined" && typeof MutationObserver === "function" && document.documentElement) {
  let queued = false;
  new MutationObserver(() => {
    if (queued) return;
    queued = true;
    queueMicrotask(() => { queued = false; linkFieldLabels(document); });
  }).observe(document.documentElement, { childList: true, subtree: true });
}

// Looked up the way the dialogs' own code does, with core.js's $ when it is there.
const typedField = id => typeof $ === "function" ? $(`#${id}`) : document.getElementById(id);
const typedConfirmOk = input => !!input && input.value.trim() === input.dataset.typedExpect;
function typedConfirmSync(input) {
  const button = input.dataset.typedButton && typedField(input.dataset.typedButton);
  if (button) button.disabled = !typedConfirmOk(input);
}
function typedConfirmKey(event) {
  if (event.key === "Enter" && event.target?.dataset?.typedExpect !== undefined && !typedConfirmOk(event.target)) {
    event.preventDefault(); event.stopPropagation();
  }
}
const typedConfirmMatches = id => typedConfirmOk(typedField(id));
if (typeof window !== "undefined") Object.assign(window, { typedConfirmSync, typedConfirmKey, typedConfirmMatches });
if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("input", event => { if (event.target?.dataset?.typedExpect !== undefined) typedConfirmSync(event.target); });
  document.addEventListener("keydown", typedConfirmKey, true);
}

/* The rows of one cluster, in a list that may hold every cluster's: two
   clusters can each have an app, a VM or a host of one name (#1906). A dialog
   finds its row with fleetRow: the held row's cluster's, or with none held this
   one's; fleetRows is that cluster's part of the list. They are here, not in
   fleet.js, because the dialogs of every page use them: without fleet.js, or
   linked clusters, a row is found by its name and namespace alone. */
const rowCluster = row => (row?.site && !row.site.self ? row.site.id : "");
const heldCluster = () => (typeof window !== "undefined" && window.fleetHeld?.()) || "";
function fleetRows(list, cluster = heldCluster()) { return (list || []).filter(row => rowCluster(row) === cluster); }
function fleetRow(list, name, ns = null, cluster = heldCluster()) {
  return (list || []).find(row => row.name === name && (ns === null || row.ns === ns) && rowCluster(row) === cluster) || null;
}
// A hover card says whose it is by its element.
function fleetOfElement(el) {
  const id = el?.closest?.("[data-cluster]")?.dataset.cluster || "";
  return id === window.FLEET?.view?.self ? "" : id;
}
// One cluster's hosts as last read, or the Dashboard's when that list has none of them.
function fleetHosts(cluster = heldCluster()) {
  const kept = fleetRows(STATE.data.nodes, cluster);
  return kept.length ? kept : fleetRows(STATE.data.ov?.nodes, cluster);
}
/* The hosts a dialog read, kept for the next one: a linked cluster's go beside
   this one's, marked as its own, never in their place. */
function fleetKeepNodes(nodes) {
  const id = heldCluster(), name = window.FLEET?.view?.members?.find(m => m.id === id)?.name || id;
  STATE.data.nodes = !id ? nodes : [...(STATE.data.nodes || []).filter(row => rowCluster(row) !== id), ...nodes.map(n => ({ ...n, site: { id, name, self: false } }))];
}
/* What the held row's cluster runs on. This cluster's is kept (loadPlatform);
   a linked one's is read here, once, and {} when it could not be. */
async function fleetPlatform() {
  const cluster = heldCluster();
  if (!cluster) return (typeof STATE !== "undefined" && STATE.platform) || {};
  try { return FLEET.platforms[cluster] ||= await api("/api/platform"); } catch (e) { return {}; }
}
function fleetPlatformRead() { const cluster = heldCluster(); return (cluster ? FLEET.platforms[cluster] : STATE.platform) || {}; }
// The row is not in the list any more: nothing to change, and no defaults to save over it.
function rowGone(title, name) {
  modal(title, UI.callout("warn", `${name} was not found`, "It is not in the list last read, so there is nothing here to change.") + UI.actions(UI.cancel("Close")));
}
if (typeof window !== "undefined") Object.assign(window, { fleetRows, fleetRow, fleetOfElement, fleetHosts, fleetKeepNodes, fleetPlatform, fleetPlatformRead, rowGone });

/* Keyboard reach (#487). Older markup opens things from a tr, span, div or
   a link without an href, which Tab skips: each gets a tab stop (and a
   button role, except a table row, which stays a row) and Enter or Space
   clicks it. An icon-only button takes its name from its tooltip. New
   markup uses <button>; tests/keyboard-reach.test.js keeps the old kind
   from growing. */
const REACH_TAGS = new Set(["TR", "SPAN", "DIV", "LI", "TD", "B", "SECTION", "ARTICLE"]);
function keyboardReach(el) {
  const tag = el.tagName;
  const clickOnly = el.hasAttribute("onclick") && (REACH_TAGS.has(tag) || (tag === "A" && !el.hasAttribute("href")));
  if (clickOnly && !el.hasAttribute("tabindex")) {
    el.setAttribute("tabindex", "0");
    if (tag !== "TR" && !el.hasAttribute("role")) el.setAttribute("role", "button");
  }
  if ((tag === "BUTTON" || el.getAttribute("role") === "button") && !String(el.textContent || "").trim() && !el.hasAttribute("aria-label")) {
    const name = el.getAttribute("data-tip") || el.getAttribute("title");
    if (name) el.setAttribute("aria-label", name);
  }
}
if (typeof window !== "undefined") window.keyboardReach = keyboardReach;
if (typeof document !== "undefined" && typeof MutationObserver === "function" && document.documentElement) {
  const reachAll = () => document.querySelectorAll("[onclick], button:not([aria-label])").forEach(keyboardReach);
  let reachQueued = false;
  new MutationObserver(() => {
    if (reachQueued) return;
    reachQueued = true;
    queueMicrotask(() => { reachQueued = false; reachAll(); });
  }).observe(document.documentElement, { childList: true, subtree: true });
  document.addEventListener("keydown", event => {
    const el = event.target;
    if ((event.key !== "Enter" && event.key !== " ") || !el?.hasAttribute?.("onclick")) return;
    if (!REACH_TAGS.has(el.tagName) && !(el.tagName === "A" && !el.hasAttribute("href"))) return;
    event.preventDefault();   // Space would scroll the page
    el.click();
  });
}

/* Back to top (#292): on any page, once it is scrolled more than a screen
   and a half down, a small button bottom-right takes it back to the top -
   smoothly, or at once where motion is reduced. The page scrolls the
   window in a browser and .main in the installed app. */
if (typeof document !== "undefined" && typeof document.addEventListener === "function"
    && typeof window !== "undefined" && typeof window.addEventListener === "function") {
  let button = null, pending = false;
  const scroller = () => document.documentElement.dataset.display === "standalone"
    ? document.querySelector(".main") : document.scrollingElement;
  const update = () => {
    pending = false;
    const page = scroller();
    if (!page) return;
    const show = page.scrollTop > page.clientHeight * 1.5;
    if (show && !button) {
      button = document.createElement("button");
      button.type = "button";
      button.className = "backtop";
      button.setAttribute("aria-label", "Back to top");
      button.title = "Back to top";
      button.innerHTML = '<svg aria-hidden="true"><use href="#i-chevron-down"/></svg>';
      button.addEventListener("click", () => {
        const still = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
        scroller()?.scrollTo({ top: 0, behavior: still ? "auto" : "smooth" });
      });
      document.body.appendChild(button);
    }
    button?.classList.toggle("on", show);
  };
  // Keep the shortcut in the sticky header, clear of confirmations and actions.
  let dialogButton = null;
  const updateDialog = () => {
    const box = document.querySelector("#modal:not(.hidden) .modalbox");
    const header = box?.querySelector(".modalhead");
    const show = !!header && box.scrollTop > box.clientHeight * 1.2;
    if (show && (!dialogButton || dialogButton.parentElement !== header)) {
      dialogButton?.remove();
      dialogButton = document.createElement("button");
      dialogButton.type = "button";
      dialogButton.className = "backtop dialog-backtop";
      dialogButton.setAttribute("aria-label", "Back to the top of this dialog");
      dialogButton.title = "Back to top";
      dialogButton.innerHTML = '<svg aria-hidden="true"><use href="#i-chevron-down"/></svg>';
      dialogButton.addEventListener("click", () => {
        const still = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
        const box = dialogButton.closest(".modalbox");
        box?.scrollTo({ top: 0, behavior: still ? "auto" : "smooth" });
        // Where a smooth scroll does not run (a hidden tab, some engines), go at once.
        setTimeout(() => { if (box && box.scrollTop > 0) box.scrollTop = 0; }, 700);
      });
      header.insertBefore(dialogButton, header.querySelector("#mclose"));
    }
    dialogButton?.classList.toggle("on", show);
  };
  const soon = () => { if (!pending) { pending = true; setTimeout(() => { update(); updateDialog(); }, 60); } };
  window.addEventListener("scroll", soon, { passive: true, capture: true });
  window.addEventListener("resize", soon);
}
