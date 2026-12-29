"use strict";
/* LAN networks that could not be read are said to be unread: not "There is no LAN network yet" with a Create button,
   in New VM, New k3s cluster, an app's LAN address or Networking, and the unread answer is not kept as the list. */
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

const WHY = "Homestead could not read the LAN networks. Try again in a moment.";
const UNREAD = { network_details: [], vm_network_options: { harvester: false, multus: true, unread: WHY } };
const BRIDGE = { name: "lab/lan", type: "bridge", lan: true, vms: true, containers: true };
const WHOLE = { network_details: [BRIDGE], vm_network_options: { harvester: false, multus: true, unread: "" } };

function page(answer) {
  const host = { innerHTML: "" };
  const ctx = { console, esc: v => String(v ?? ""), jsq: v => JSON.stringify(v), tip: () => "", plural: (n, w) => `${n} ${w}s`,
    vmAddressFields: () => "", networkHostBridgesHtml: () => "", $: key => (key === "#netVmNets" ? host : null), reads: 0 };
  ctx.api = async () => { ctx.reads++; if (answer instanceof Error) throw answer; return answer; };
  ctx.window = ctx; vm.createContext(ctx);
  require("./helpers/load-ui")(ctx);
  const lifecycle = fs.readFileSync("web/js/views-lifecycle-vms.js", "utf8");
  vm.runInContext(between(lifecycle, "function vmLanNetworks(", "/* A VM network, made here"), ctx);
  const actions = fs.readFileSync("web/js/views-workloads-actions.js", "utf8");
  vm.runInContext(between(actions, "async function containerLanFields(", "function containerLanRead("), ctx);
  const network = fs.readFileSync("web/js/views-network.js", "utf8");
  vm.runInContext(between(network, "async function networkVmNetsPaint(", "/* Off Harvester:"), ctx);
  vm.runInContext(between(network, "function networkVmNetsList(", null), ctx);
  vm.runInContext("this.vmNetworkNote = vmNetworkNote; this.containerLanFields = containerLanFields;"
    + " this.networkVmNetsPaint = networkVmNetsPaint;", ctx);
  return { ctx, host };
}

test("New VM and New k3s cluster say the LAN networks could not be read, and offer no Create", () => {
  const { ctx } = page(UNREAD);
  const html = ctx.vmNetworkNote(UNREAD, true);
  assert.ok(html.includes(`<b>No LAN network can be chosen now.</b> ${WHY}`), "one sentence, then the reason, said once");
  assert.ok(html.includes(WHY));
  assert.doesNotMatch(html, /no LAN network|Create LAN network/);
  assert.match(ctx.vmNetworkNote({ network_details: [], vm_network_options: { unread: "" } }, true), /There is no LAN network yet/);
});

test("An app's LAN address says the networks could not be read, and does not keep that answer", async () => {
  const { ctx } = page(UNREAD);
  ctx.__vmCreateOptions = undefined;
  const html = await ctx.containerLanFields("w");
  assert.ok(html.includes(`<b>No LAN network can be chosen now.</b> ${WHY}`));
  assert.doesNotMatch(html, /no LAN network|Create LAN network/);
  assert.equal(ctx.__vmCreateOptions, undefined, "an unread answer is not kept as the options");
  ctx.__vmCreateOptions = UNREAD;
  await ctx.containerLanFields("w");
  assert.equal(ctx.reads, 2, "unread options kept by another form are read again");
});

test("Networking keeps the last whole list when the networks could not be read, and says so", async () => {
  const { ctx, host } = page(UNREAD);
  ctx.__vmCreateOptions = WHOLE;
  await ctx.networkVmNetsPaint();
  assert.match(host.innerHTML, /lab\/lan/);
  assert.match(host.innerHTML, /The LAN networks could not be read/);
  assert.equal(ctx.__vmCreateOptions, WHOLE, "the whole list is not replaced by an unread one");
  ctx.__vmCreateOptions = undefined;
  await ctx.networkVmNetsPaint();
  assert.match(host.innerHTML, /The LAN networks could not be read/);
  assert.doesNotMatch(host.innerHTML, /There are no LAN networks yet/);
});

test("Edit VM's new network card says the LAN networks could not be read, not only the pod network silently", () => {
  const { ctx } = page(UNREAD);
  const vms = fs.readFileSync("web/js/views-vms.js", "utf8");
  vm.runInContext(between(vms, "const VM_BUSES", "/* Where a disk's contents"), ctx);
  vm.runInContext(between(vms, "window.vmAddNic =", "/* What the edit form would send"), ctx);
  let added = "";
  ctx.$ = key => (key === "#ve_nics" ? { insertAdjacentHTML: (_, html) => { added += html; } } : null);
  ctx.toast = () => {};
  ctx.__vmEdit = { o: { networks: ["pod"], ...UNREAD } };
  ctx.vmAddNic();
  assert.match(added, /pod network/);
  assert.ok(added.includes(`Only the pod network can be chosen now. ${WHY}`), "one sentence, then the reason, said once");
  assert.ok(added.includes(WHY));
  added = "";
  ctx.__vmEdit = { o: { networks: ["pod", "lab/lan"], ...WHOLE } };
  ctx.vmAddNic();
  assert.match(added, /lab\/lan/);
  assert.doesNotMatch(added, /could not read|can be chosen now/);
});
