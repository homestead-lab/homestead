/* A section form whose main button waits (#1705): the ticks and the typed name
   it waits for go in the confirmation area, which stays in view whichever
   section is open, never inside one section. Fields to fill in are left out:
   the dialog hint names them and their section. A typed name that enables
   another button (data-typed-button) is that button's, not the main one's.

   Self-contained, as scripts/audit_dialogs.mjs passes it to page.evaluate; it
   walks the tree by hand so tests/dialog-consents.test.js can run it on
   tests/helpers/mini-dom.js. Returns "#id in <section key>" for each, at most 4. */
export function hiddenConsents(body) {
  const kids = node => [...node.childNodes].filter(n => n.nodeType === 1);
  const all = (node, out = []) => { for (const k of kids(node)) { out.push(k); all(k, out); } return out; };
  const has = (node, name) => (node.getAttribute("class") || "").split(/\s+/).includes(name);
  const found = [];
  for (const form of all(body).filter(e => has(e, "stepper") && has(e, "section-editor"))) {
    const foot = kids(form).find(e => has(e, "ui-actions"));
    const main = foot && all(foot).find(e => e.nodeName === "BUTTON" && (has(e, "pri") || has(e, "danger")) && e.hasAttribute("disabled"));
    if (!main) continue;
    for (const pane of kids(form).filter(e => has(e, "stepper-pane"))) {
      for (const e of all(pane)) {
        if (e.nodeName !== "INPUT") continue;
        const tick = e.hasAttribute("data-required-ack") || (e.hasAttribute("onchange") && !!e.closest(".ui-ack"));
        const typed = e.hasAttribute("data-typed-expect")
          && (!e.getAttribute("data-typed-button") || e.getAttribute("data-typed-button") === main.getAttribute("id"));
        if (tick || typed) found.push(`#${e.getAttribute("id")} in ${pane.getAttribute("data-key")}`);
      }
    }
  }
  return found.slice(0, 4);
}
