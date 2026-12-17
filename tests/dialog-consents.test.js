"use strict";
/* scripts/dialog_consents.mjs, the audit's check that a section form's main
   button never waits on a tick or typed name hidden in one section (#1705).
   Run on the small test DOM; the browser groups run it on every real dialog. */
const test = require("node:test"), assert = require("node:assert/strict");
const { el } = require("./helpers/mini-dom");
const load = import("../scripts/dialog_consents.mjs");

// A section form as UI.sectionForm draws it in always mode: panes, the confirmation area, the footer.
const form = ({ pane = [], notice = [], disabled = true } = {}) => el("div", {}, el("div", { class: "stepper dialog-rail section-editor" },
  el("div", { class: "stepper-pane", "data-key": "summary" }),
  el("div", { class: "stepper-pane", "data-key": "drain", hidden: "" }, ...pane),
  el("div", { class: "dialog-rail-notice" }, ...notice),
  el("div", { class: "ui-actions stepper-foot" }, el("div", { class: "ui-actions-end" },
    el("button", { class: "btn danger", id: "go", ...(disabled ? { disabled: "" } : {}) })))));
const tick = id => el("label", { class: "ui-ack" }, el("input", { type: "checkbox", id, onchange: "ready()" }));
const typed = (id, button) => el("input", { id, "data-typed-expect": "host1", ...(button ? { "data-typed-button": button } : {}) });

test("a tick or typed name the main button waits on, inside a section, is reported", async () => {
  const { hiddenConsents } = await load;
  assert.deepEqual(hiddenConsents(form({ pane: [tick("risk_0"), typed("name")] })), ["#risk_0 in drain", "#name in drain"]);
  assert.deepEqual(hiddenConsents(form({ pane: [typed("name", "go")] })), ["#name in drain"], "typed for the main button");
});

test("the confirmation area, an enabled button and another button's typed name are not", async () => {
  const { hiddenConsents } = await load;
  assert.deepEqual(hiddenConsents(form({ notice: [tick("risks"), typed("name")] })), []);
  assert.deepEqual(hiddenConsents(form({ pane: [tick("risk_0")], disabled: false })), []);
  assert.deepEqual(hiddenConsents(form({ pane: [typed("delete_name", "delete_go")] })), [], "a typed name for another button in the section");
  // A field to fill in and a tick that gates nothing are the hint's, not this check's.
  assert.deepEqual(hiddenConsents(form({ pane: [el("input", { id: "reason", required: "" }), el("label", { class: "ui-ack" }, el("input", { type: "checkbox", id: "opt" }))] })), []);
});
