"use strict";

/* Settings › About: the Permissions cell. When Homestead cannot keep its own
   role, it shows the one step that fits how it was installed. deploy/rbac.yaml
   names lab/homestead, so on a Helm install (or any install outside lab)
   applying it takes Homestead's permissions away: the server then sends the
   Helm upgrade, or only a note, and the cell must show what it was sent. */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const between = require("./helpers/between");

const source = fs.readFileSync("web/js/views-settings.js", "utf8");
const part = between(source, "const PERMISSION_WORDS = ", "/* Every settings save goes through here");

function cell(state) {
  const ctx = {
    esc: s => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;"),
    can: role => role === "admin", tip: text => `<span class="tip">${text}</span>`,
  };
  vm.createContext(ctx);
  vm.runInContext(`${part}\nthis.permissionsCell = permissionsCell;`, ctx);
  return ctx.permissionsCell(state);
}

test("a manifest install in lab is shown the kubectl command", () => {
  const html = cell({ state: "manual", detail: "", command: "kubectl apply -f https://example.com/deploy/rbac.yaml" });
  assert.match(html, /wherever you use kubectl/);
  assert.match(html, /<pre class="onboard-args">kubectl apply -f https:\/\/example\.com\/deploy\/rbac\.yaml<\/pre>/);
});

test("a Helm install is shown the server's note with the helm upgrade, not the kubectl wording", () => {
  const html = cell({ state: "manual", detail: "", command: "helm upgrade homestead oci://example.com/homestead -n homestead",
    command_note: "Homestead was installed with Helm. Run once, wherever you use Helm." });
  assert.match(html, /wherever you use Helm/);
  assert.doesNotMatch(html, /wherever you use kubectl/);
  assert.match(html, /<pre class="onboard-args">helm upgrade homestead /);
});

test("an install with no safe command is shown the note and no command to copy", () => {
  const html = cell({ state: "manual", detail: "", command: "",
    command_note: "Homestead runs in homestead, and deploy/rbac.yaml names lab." });
  assert.match(html, /deploy\/rbac\.yaml names lab/);
  assert.doesNotMatch(html, /<pre/);
  assert.doesNotMatch(html, /Copy/);
});
