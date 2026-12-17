/* Homestead's own configuration: backed up to a file sealed with a
   passphrase, and restored part by part. The server keeps neither the file
   nor the passphrase. Settings › About. */

function configCardHtml() {
  return `${UI.moduleHeader(`Configuration backup`, `Settings, users, virtual IPs, IP addresses, shares and the rest, in a file encrypted with a passphrase you choose.
        Apps, VMs and their data are not in it: volume backups under Data protection hold those.`, `${UI.button("Restore", "configRestore()", { attrs: 'data-need="admin"' })}
        ${UI.button("Back up", "configBackup()", { kind: "pri", attrs: 'data-need="admin"' })}`)}`;
}
window.configCardHtml = configCardHtml;

// What no part holds: said under the part list, as the wiki does.
const CONFIG_NOT_INCLUDED = "Not in a backup: apps, VMs and their data (volume backups hold those), linked clusters, "
  + "storage jobs, alert history, push subscriptions and records of previous volumes.";

const CONFIG_STATE_WORDS = { same: ["same as now", ""], differs: ["differs from now", "warn"], empty: ["nothing in it", ""],
  unknown: ["not known here", "bad"] };

function configPartRow(part, { checked, disabled, chip = "", note = "" }) {
  return `<li><label class="cfg-part${disabled ? " off" : ""}" title="${esc(part.detail || "")}">
    <input type="checkbox" data-part="${esc(part.id)}" ${checked ? "checked" : ""} ${disabled ? "disabled" : ""} onchange="configPartsChanged()">
    <span class="cfg-part-text"><b>${esc(part.label)}</b>${chip}<span class="ui-help">${esc(part.detail || "")}</span>
      ${note ? `<span class="cfg-part-note">${esc(note)}</span>` : ""}</span></label></li>`;
}

const configChosen = () => $$(".cfg-parts input[data-part]:checked").map(x => x.dataset.part);

window.configPartsChanged = () => {
  const count = configChosen().length;
  const go = $("#cfgGo");
  if (go) {
    go.disabled = !count;
    go.textContent = go.dataset.verb + (window.__configRestore ? ` ${count} part${count === 1 ? "" : "s"}` : "");
  }
  const warn = $("#cfgUsersWarn");
  if (warn) warn.hidden = !configChosen().includes("users");
};

/* ---------------------------------------------------------------- backup */
window.configBackup = async () => {
  window.__configRestore = null;
  modal("Back up configuration", '<div class="empty"><span class="spin2"></span> Reading what is set up…</div>', true);
  let parts;
  try { parts = await api("/api/config/parts"); }
  catch (e) { $("#mbody").innerHTML = UI.callout("bad", "The configuration could not be read.", esc(e.message)) + UI.actions(UI.cancel("Close")); return; }
  $("#mbody").innerHTML = `<div class="ui-stack">
    ${UI.lead("Saves the chosen parts to a file on this device, encrypted with a passphrase. Keep the passphrase safe. Without it, nobody can read the file.")}
    <ul class="cfg-parts compact">${parts.map(p => configPartRow(p, { checked: p.present && p.backup_default !== false, disabled: !p.present,
      chip: p.present ? "" : ` ${UI.chip("nothing set up")}`, note: p.present && p.backup_default === false ? p.caution : "" })).join("")}</ul>
    <p class="ui-help" id="cfgNotIncluded">${esc(CONFIG_NOT_INCLUDED)}</p>
    ${UI.fields(
      UI.field("Passphrase", '<input id="cfgPass" type="password" autocomplete="new-password" minlength="8">', { help: "At least 8 characters." }),
      UI.field("Passphrase again", '<input id="cfgPass2" type="password" autocomplete="new-password">'))}
    ${UI.more("What the file holds", `<p>The chosen parts as Homestead keeps them, password hashes and keys included, sealed so only
      the passphrase opens it and any change to it is noticed. Linked clusters are not in it: after a restore, link them again.</p>`)}
    ${UI.actions(UI.cancel() + UI.button("Download backup", "configBackupGo()", { kind: "pri", id: "cfgGo", attrs: 'data-verb="Download backup"' }))}
  </div>`;
};

window.configBackupGo = async () => {
  const parts = configChosen(), pass = $("#cfgPass").value;
  if (!parts.length) return toast("Choose at least one part", "bad");
  if (pass.length < 8) return toast("The passphrase needs at least 8 characters", "bad");
  if (pass !== $("#cfgPass2").value) return toast("The two passphrases differ", "bad");
  const go = $("#cfgGo");
  go.disabled = true; go.textContent = "Sealing…";
  try {
    const doc = await api("/api/config/backup", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ parts, passphrase: pass }) });
    const name = `homestead-config-${(doc.site || "homestead").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "")}-${(doc.created || "").slice(0, 10)}.json`;
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" }));
    link.download = name;
    document.body.appendChild(link); link.click(); link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 5000);
    toast(`Saved ${name}`, "ok");
    closeModal();
  } catch (e) {
    toast(e.message, "bad");
    go.disabled = false; go.textContent = "Download backup";
  }
};

/* ---------------------------------------------------------------- restore */
window.configRestore = () => {
  window.__configRestore = null;
  modal("Restore configuration", `<div class="ui-stack">
    ${UI.lead("Choose a configuration backup and its passphrase. Nothing changes until the parts to restore are chosen.")}
    ${UI.fields(
      UI.field("Backup file", '<input id="cfgFile" type="file" accept=".json,application/json">', { wide: true }),
      UI.field("Passphrase", '<input id="cfgPass" type="password" autocomplete="current-password">', { wide: true }))}
    ${UI.actions(UI.cancel() + UI.button("Read backup", "configRestoreRead()", { kind: "pri", id: "cfgRead" }))}
  </div>`);
};

window.configRestoreRead = async () => {
  const file = $("#cfgFile").files?.[0], pass = $("#cfgPass").value;
  if (!file) return toast("Choose the backup file", "bad");
  let doc;
  try { doc = JSON.parse(await file.text()); }
  catch (e) { return toast("That file is not a Homestead configuration backup", "bad"); }
  const read = $("#cfgRead");
  read.disabled = true; read.textContent = "Reading…";
  try {
    const result = await api("/api/config/inspect", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file: doc, passphrase: pass }) });
    window.__configRestore = { doc, pass };
    configRestoreParts(result);
  } catch (e) {
    toast(e.message, "bad");
    read.disabled = false; read.textContent = "Read backup";
  }
};

/* The parts a backup holds, each against what is here now. */
window.configRestoreParts = result => {
  window.__configRestore ||= { doc: null, pass: "" };
  const made = result.created ? fmtAt(result.created) : "";
  childModal("Restore configuration", `<div class="ui-stack">
    ${UI.facts([["From", esc(result.site || "a Homestead")], ["Made", esc(made || "—")], ["With", `Homestead v${esc(result.homestead || "?")}`]])}
    <ul class="cfg-parts">${result.parts.map(p => {
      const [word, tone] = CONFIG_STATE_WORDS[p.state] || CONFIG_STATE_WORDS.unknown;
      return configPartRow(p, { checked: p.restorable && p.default !== false && p.state === "differs", disabled: !p.restorable,
        chip: ` ${UI.chip(word, tone)}`, note: p.caution || "" });
    }).join("")}</ul>
    <div id="cfgUsersWarn" hidden>${UI.callout("warn", "Restoring users signs everyone out.", "Every account and password becomes the backup's. Sign in again with one of those.")}</div>
    ${UI.more("What a restore does", `<p>Each chosen part is put back as the backup holds it; parts left unticked stay as they are,
      and nothing is deleted. Settings apply straight away; shares, MQTT and IP addresses within a minute. Linked clusters are not in backups.</p>`)}
    ${UI.actions(UI.button("Back", "modalBack()", { attrs: 'data-dialog-dismiss="true"' }) + UI.button("Restore", "configRestoreGo()", { kind: "pri", id: "cfgGo", attrs: 'data-verb="Restore"' }))}
  </div>`);
  configPartsChanged();
};

window.configRestoreGo = async () => {
  const parts = configChosen(), state = window.__configRestore;
  if (!parts.length || !state?.doc) return;
  if (parts.includes("users") && !(await ask("Restore users and roles?" + String.fromCharCode(10, 10)
      + "Every account and password is replaced with the backup's, and everyone, including the current user, signs in again with those.", { title: "Restore users and roles", ok: "Restore users", danger: true }))) return;
  const go = $("#cfgGo");
  go.disabled = true; go.textContent = "Restoring…";
  try {
    const result = await api("/api/config/restore", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file: state.doc, passphrase: state.pass, parts }) });
    window.__configRestore = null;
    if (result.ok === false) return configRestoreResult(result);
    toast(result.detail, "ok");
    closeModal();
    if (parts.includes("users")) setTimeout(() => window.location.reload(), 1200);
    else { resetPaint(); configRefreshSettings(); }
  } catch (e) {
    toast(e.message, "bad");
    go.disabled = false; configPartsChanged();
  }
};

/* A restore that stopped part way, or whose caches could not be cleared:
   what happened to each part, so nothing restored goes unnoticed. */
const CONFIG_RESULT_WORDS = { restored: ["Restored", "ok"], failed: ["Failed", "bad"], not_started: ["Not started", "todo"],
  skipped: ["Nothing in the backup", "skip"], refused: ["Not restored", "bad"] };

window.configRestoreResult = result => {
  const rows = result.parts || [];
  const failed = rows.some(p => p.state === "failed"), refused = rows.some(p => p.state === "refused");
  // A users write that failed may still have been applied (a lost reply), so
  // it leads to signing in again too.
  const usersRow = rows.find(p => p.id === "users");
  const users = usersRow && ["restored", "failed"].includes(usersRow.state);
  modal("Restore configuration", `<div class="ui-stack">
    ${UI.callout("bad", failed ? "The restore stopped part way" : refused ? "Some parts were not restored"
      : "The restore finished with an error", esc(result.detail || ""))}
    ${UI.checklist(rows.map(p => {
      const [word, state] = CONFIG_RESULT_WORDS[p.state] || CONFIG_RESULT_WORDS.not_started;
      return { state, title: `${p.label}: ${word}`, detailHtml: p.detail ? esc(p.detail) : "" };
    }))}
    ${users ? UI.lead(usersRow.state === "restored" ? "Everyone must sign in again." : "Everyone may need to sign in again.") : ""}
    ${UI.actions(users ? UI.button("Reload to sign in", "configRestoreSignIn()", { kind: "pri" }) : UI.cancel("Close"))}
  </div>`);
  if (!users) { resetPaint(); configRefreshSettings(); }
};

window.configRestoreSignIn = () => window.location.reload();

function configRefreshSettings() {
  if (STATE.view === "settings" && window.viewSettings) viewSettings();
}
