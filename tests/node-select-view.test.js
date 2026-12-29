"use strict";
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
function setup() {
  let html = ""; const calls = [], focused = [];
  const c = { console, Set, Map, Promise, document: { addEventListener() {} }, STATE: { data: {} },
    $: selector => ({ set innerHTML(v) { html = v; }, get innerHTML() { return html; }, focus() { focused.push(selector); } }), $$: () => [],
    esc: v => String(v ?? "").replaceAll("<", "&lt;"), moveSeveral: (ids, to) => calls.push([ids, to]), toast() {} };
  c.window = c; vm.createContext(c);
  c.jsArg = s => JSON.stringify(String(s ?? "")); c.jsq = s => (c.esc || String)(c.jsArg(s));
  for (const f of ["web/js/ui.js", "web/js/views-overview.js"]) vm.runInContext(fs.readFileSync(f, "utf8"), c);
  return { c, calls, focused, html: () => html };
}
const NODE = { name: "k2", workloads: ["ha", "plex"], workload_ids: ["lab/ha", "media/plex"] };

test("Hardware opens on the chosen host and only exposes supported, editable BIOS controls", () => {
  const {c} = setup();
  c.go = (view, {params}) => assert.deepEqual([view, params.node, params.section], ["nodes", "k2", "hardware"]);
  c.openHostHardware("k2");
  const n = {...NODE, uid:"u", boot_id:"b", status:"Ready"};
  assert.equal(c.hpPowerCard(n), "");
  n.temps = {hp_power:{settings:{"Runtime Power Management":"Enable","Secure Boot":"Disable"}}};
  assert.doesNotMatch(c.hpPowerCard(n), /Secure Boot|reviewHpPower/);
  n.temps.hp_power.editable = true;
  assert.match(c.hpPowerCard(n), /data-need="admin".*reviewHpPower/);
  assert.doesNotMatch(c.hpPowerCard({...n,schedulable:false}), /reviewHpPower/);
  assert.doesNotMatch(c.hpPowerCard({...n,status:"NotReady"}), /reviewHpPower/);
});

test("a late probe fills Hardware only for the same host and boot and refreshes role checks", () => {
  const {c} = setup(), slot = {}, n = {...NODE, uid:"u", boot_id:"b", status:"Ready"};
  c.nodeRemember(n);
  c.$ = id => id === "#nodeHpPower" ? slot : null;
  let roles = 0;
  c.applyRole = () => roles++;
  c.paintPart = (target, html) => {target.innerHTML = html;};
  const probe = {...n, temps:{hp_power:{editable:true, settings:{"SATA Power Management":"Enable"}}}};
  c.refreshHpPower({...probe, uid:"other"});
  c.refreshHpPower({...probe, boot_id:"other"});
  assert.equal(roles, 0);
  c.refreshHpPower(probe);
  assert.match(slot.innerHTML, /HP BIOS power settings/);
  assert.match(slot.innerHTML, /reviewHpPower/);
  c.refreshHpPower(probe);
  assert.equal(roles, 1);
  c.refreshHpPower({...probe, schedulable:false});
  assert.doesNotMatch(slot.innerHTML, /reviewHpPower/);
  c.refreshHpPower(n);
  assert.equal(slot.innerHTML, "");
});

test("AC recovery requires a changed setting and a fresh host confirmation", async () => {
  const {c} = setup(), setting = "After Power Loss", button = {}, input = {value:"k2", dataset:{typedExpect:"k2"}};
  const n = {...NODE,uid:"u",boot_id:"b",status:"Ready",temps:{hp_power:{
    editable:true,settings:{[setting]:"Power On", Hyperthreading:"Enable", "Clear TPM":"Enable"}}}};
  const card = c.hpPowerCard(n);
  assert.match(card, /AC power recovery/);
  assert.doesNotMatch(card, /Clear TPM|Change Hyper-Threading/);
  c.nodeRemember(n);
  c.$ = id => id === "#hpSave" ? button : id === "#hpConfirm" ? input : null;
  const reviews = [], sent = [];
  c.modal = (_, body) => reviews.push(body);
  c.closeModal = () => {};
  c.api = async (_, opts) => {sent.push(JSON.parse(opts.body)); return {...sent[0],saved:true};};
  c.reviewHpPower("k2","Hyperthreading");
  assert.equal(reviews.length, 0);
  c.reviewHpPower("k2",setting);
  assert.match(reviews[0], /Restore previous state/);
  await c.saveHpPower();
  assert.equal(sent.length, 0);
  c.pickHpPower("Previous State");
  assert.equal(input.value, "");
  assert.ok(button.disabled);
  input.value = "k2";
  c.checkHpPower();
  assert.equal(button.disabled, false);
  await c.saveHpPower();
  assert.equal(sent[0].value,"Previous State");
  assert.equal(sent[0].old,"Power On");
});

test("only a matching firmware readback updates the displayed value and next review", async () => {
  for (const node of ["other", "k2"]) {
    const {c} = setup(), setting = "SATA Power Management";
    const settings = {[setting]:"Enable"}, state = {}, button = {};
    c.nodeRemember({...NODE,uid:"u",boot_id:"b",status:"Ready",temps:{hp_power:{editable:true,settings}}});
    const confirm = {value:"wrong",dataset:{typedExpect:"k2"}};
    c.$ = id => id === "#hpSave" ? button : id === "#hpConfirm" ? confirm : id === "#nodePage" ? {dataset:{node:"k2"}} : state;
    c.modal = c.closeModal = () => {};
    const sent = [];
    c.api = async (_, opts) => {
      const body = JSON.parse(opts.body);
      sent.push(body);
      return {saved:true,node,setting,value:body.value};
    };
    c.reviewHpPower("k2", setting);
    await c.saveHpPower();
    assert.equal(sent.length, 0);
    confirm.value = "k2";
    await Promise.all([c.saveHpPower(), c.saveHpPower()]);
    assert.equal(sent.length, 1);
    assert.equal(sent[0].old, "Enable");
    if (node === "other") {
      assert.equal(settings[setting], "Enable");
      assert.equal(state.innerHTML, undefined);
    } else {
      assert.match(state.innerHTML, /Disabled/);
      c.reviewHpPower("k2", setting);
      await c.saveHpPower();
      assert.equal(sent[1].old, "Disable");
      assert.equal(sent[1].value, "Enable");
    }
  }
});

test("chips move one at a time until Select is on", () => {
  const t = setup();
  const card = t.c.nodeWorkloadChips(NODE);
  assert.match(card, /moveWorkload\("ha","lab"\)/);
  assert.doesNotMatch(card, /type="checkbox"/);
});

test("in select mode the chips stay buttons, pressed when selected, and Move selected opens the review with them", () => {
  const t = setup();
  t.c.nodeSelect("k2", true);
  t.c.nodePick("k2", "media/plex", true);
  const card = t.c.nodeWorkloadChips(NODE);
  assert.doesNotMatch(card, /type="checkbox"/);
  assert.match(card, /<button type="button" class="tag movable"[^>]*aria-pressed="true"[^>]*data-id="media\/plex"/);
  assert.match(card, /<button type="button" class="tag movable"[^>]*aria-pressed="false"[^>]*data-id="lab\/ha"/);
  assert.doesNotMatch(card, /moveWorkload/, "a click selects, it does not move");
  assert.doesNotMatch(card, /⇄/);
  assert.match(card, /1 selected/);
  t.c.nodeMoveSelected("k2");
  // The array comes from the page's own context: compare its contents.
  assert.equal(JSON.stringify(t.calls), JSON.stringify([[["media/plex"], ""]]));
});

test("a click toggles a chip, and focus stays on it after the card is redrawn", () => {
  const t = setup();
  t.c.nodeRemember(NODE);
  t.c.nodeSelect("k2", true);
  t.c.nodeToggle("k2", "lab/ha");
  assert.match(t.html(), /aria-pressed="true"[^>]*data-id="lab\/ha"/);
  assert.match(t.html(), /1 selected/);
  assert.match(t.focused.at(-1), /data-id="lab\/ha"/);
  t.c.nodeToggle("k2", "lab/ha");
  assert.match(t.html(), /aria-pressed="false"[^>]*data-id="lab\/ha"/);
  assert.match(t.html(), /0 selected/);
});

test("outside select mode no chip is pressed", () => {
  const t = setup();
  assert.doesNotMatch(t.c.nodeWorkloadChips(NODE), /aria-pressed/);
});

test("Escape in the card ends select mode, but not while a dialog is open", () => {
  const t = setup();
  t.c.nodeRemember(NODE);
  const press = () => { const e = { key: "Escape", prevented: false, preventDefault() { this.prevented = true; }, stopPropagation() {} }; t.c.nodeChipsKey(e, "k2"); return e; };
  t.c.nodeSelect("k2", true);
  t.c.modalIsOpen = () => true;
  assert.equal(press().prevented, false);
  assert.match(t.html(), /selected/);
  t.c.modalIsOpen = () => false;
  assert.equal(press().prevented, true);
  assert.doesNotMatch(t.html(), /selected/);
  assert.match(t.html(), /moveWorkload/);
  assert.match(t.focused.at(-1), /nodeSelect/, "focus lands on Select, not the top of the page");
});

test("Select all ticks every app on the host", () => {
  const t = setup();
  t.c.nodeSelect("k2", true);
  t.c.nodePickAll("k2", true, NODE.workload_ids);
  assert.match(t.c.nodeWorkloadChips(NODE), /2 selected/);
});

test("select mode works on a host page loaded directly, with no host list", () => {
  const t = setup();
  t.c.nodeRemember(NODE);
  t.c.nodeSelect("k2", true);
  assert.match(t.html(), /aria-pressed="false"/);
});
