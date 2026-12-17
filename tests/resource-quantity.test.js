"use strict";

/* CPU and memory in the units the rest of Homestead shows (#311): a number
   and a unit, typed amounts understood, slips refused, and the Kubernetes
   quantity the form sends kept as the form always read it. */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const between = require("./helpers/between");

const ui = fs.readFileSync("web/js/ui.js", "utf8");
const ctx = { text: s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])),
  document: { addEventListener() {} }, CSS: { escape: s => s } };
vm.createContext(ctx);
vm.runInContext(between(ui, "const MEMORY_UNITS", "const quantityUpdate") + "\nthis.parseMemory = parseMemory; this.parseCpu = parseCpu; this.quantity = quantity;", ctx);
const plain = value => JSON.parse(JSON.stringify(value));

test("memory: a number with MiB or GiB, and friendly spellings", () => {
  assert.deepEqual(plain(ctx.parseMemory("390", "Mi")), { value: "390Mi", mib: 390, said: "= 390 MiB" });
  assert.deepEqual(plain(ctx.parseMemory("1", "Gi")), { value: "1Gi", mib: 1024, said: "= 1 GiB" });
  assert.equal(ctx.parseMemory("1.5 GB", "Mi").value, "1536Mi");
  assert.equal(ctx.parseMemory("1.5 GB", "Mi").said, "= 1.5 GiB (1536 MiB)");
  assert.equal(ctx.parseMemory("512Mi", "Gi").value, "512Mi");
  assert.equal(ctx.parseMemory("", "Mi").value, "");
});

test("memory: the slips Kubernetes would take are refused, saying why", () => {
  assert.match(ctx.parseMemory("390m", "Mi").error, /thousandths of a byte/);
  assert.match(ctx.parseMemory("lots", "Mi").error, /Enter a number/);
  assert.match(ctx.parseMemory("5 parsecs", "Mi").error, /not a memory unit/);
});

test("CPU: a share of one core, or cores, sent as millicores", () => {
  assert.deepEqual(plain(ctx.parseCpu("5", "%")), { value: "50m", millicores: 50, said: "= 5% of one core (50m)" });
  assert.equal(ctx.parseCpu("1.5", "cores").value, "1500m");
  assert.equal(ctx.parseCpu("250m", "%").value, "250m");
  assert.equal(ctx.parseCpu("2 cores", "%").said, "= 2 cores (2000m)");
  assert.match(ctx.parseCpu("0.01", "%").error, /at least 1m/);
});

test("a saved quantity opens in friendly units, its Kubernetes value kept for the form", () => {
  const memory = ctx.quantity("memory", "e_mem_0", "390Mi", { usage: "the app uses about 611 MB now" });
  assert.match(memory, /class="qty-text mono"[^>]*value="390"/);
  assert.match(memory, /<option value="Mi" selected>MiB<\/option>/);
  assert.match(memory, /<input type="hidden" id="e_mem_0" value="390Mi">/);
  assert.match(memory, /= 390 MiB<\/span><span class="qty-usage">the app uses about 611 MB now/);
  assert.match(ctx.quantity("memory", "m", "2Gi"), /value="2"[\s\S]*<option value="Gi" selected>/);
  const cpu = ctx.quantity("cpu", "d_cpu", "50m");
  assert.match(cpu, /value="5"[\s\S]*<option value="%" selected>% of a core/);
  assert.match(ctx.quantity("cpu", "c", "2"), /value="2"[\s\S]*<option value="cores" selected>/);
});

test("every form that sets these uses it, and a maximum is checked against its reservation", () => {
  for (const file of [...require("./helpers/workloads-source").paths(), ...require("./helpers/lifecycle-source").files()]) {
    const source = fs.readFileSync(file, "utf8");
    assert.doesNotMatch(source, /placeholder="128Mi"|placeholder="50m"|e\.g\. 1Gi"/, file);
  }
  const deploy = require("./helpers/workloads-source")();
  assert.match(deploy, /UI\.quantity\("memory", "d_mem_limit", [^)]*reserved: "d_mem"/);
});

/* An amount read from the cluster keeps its Kubernetes meaning: 500M is
   500,000,000 bytes (about 477 MiB), not 500 MiB, and a box left alone sends
   it back as read, even when Memory reserved changes and the maximum is
   checked again. Typed amounts are still read the friendly way. */
const form = values => {
  const nodes = {}, boxes = [];
  const doc = { addEventListener() {}, activeElement: null, getElementById: id => nodes[id] || null,
    querySelectorAll: selector => boxes.filter(box => selector === `.qty[data-reserved="${box.dataset.reserved}"]`) };
  const live = { text: ctx.text, document: doc, CSS: { escape: s => s }, Event: class { constructor(type) { this.type = type; } } };
  vm.createContext(live);
  vm.runInContext(between(ui, "const MEMORY_UNITS", "/* Review, then apply") + "\nthis.quantity = quantity; this.quantityUpdate = quantityUpdate;", live);
  for (const [id, value, reserved] of values) {
    const html = live.quantity("memory", id, value, { reserved });
    const input = { value: html.match(/class="qty-text mono"[^>]*value="([^"]*)"/)[1] };
    const select = { value: html.match(/<option value="(\w+)" selected>/)[1] };
    nodes[id] = { value: html.match(/<input type="hidden" id="[^"]*" value="([^"]*)"/)[1], dispatchEvent() {} };
    nodes[id + "_said"] = { innerHTML: html.match(/class="qty-read"[^>]*>([^<]*)</)[1] };
    const dataset = Object.fromEntries([...html.match(/<div class="qty"[^>]*>/)[0].matchAll(/data-(\w+)="([^"]*)"/g)].map(([, k, v]) => [k, v]));
    boxes.push({ dataset, input, select,
      querySelector: s => s === ".qty-text" ? input : select, classList: { bad: false, toggle(_, on) { this.bad = on; } } });
  }
  return { nodes, boxes, update: box => live.quantityUpdate(box) };
};

test("a decimal amount read from the cluster opens as what it is, and is sent back unchanged", () => {
  const { nodes, boxes, update } = form([["e_mem_0", "256Mi"], ["e_mem_limit_0", "500M", "e_mem_0"]]);
  const [reserved, max] = boxes;
  assert.equal(max.input.value, "477");
  assert.equal(max.select.value, "Mi");
  assert.equal(nodes.e_mem_limit_0_said.innerHTML, "= 477 MiB");
  reserved.input.value = "300";
  update(reserved);
  assert.equal(nodes.e_mem_0.value, "300Mi");
  assert.equal(nodes.e_mem_limit_0.value, "500M", "Memory max was not touched, so it is sent as read");
  update(max);
  assert.equal(nodes.e_mem_limit_0.value, "500M");
  assert.equal(form([["m", "1G"]]).boxes[0].input.value, "954");
  assert.equal(form([["m", "268435456"]]).boxes[0].input.value, "256", "plain bytes, as Docker gives them");
});

test("a maximum is checked against a decimal reservation by its real size", () => {
  const { nodes, boxes, update } = form([["e_mem_0", "500M"], ["e_mem_limit_0", "480Mi", "e_mem_0"]]);
  update(boxes[1]);
  assert.equal(boxes[1].classList.bad, false, "480 MiB is above 500M (about 477 MiB)");
  assert.equal(nodes.e_mem_0.value, "500M");
});

test("a decimal unit a person types is still read as MiB or GiB, and an edited amount is sent as typed", () => {
  const { nodes, boxes, update } = form([["e_mem_limit_0", "500M"]]);
  boxes[0].input.value = "390M";
  update(boxes[0]);
  assert.equal(nodes.e_mem_limit_0.value, "390Mi");
  boxes[0].input.value = "477"; boxes[0].select.value = "Gi";
  update(boxes[0]);
  assert.equal(nodes.e_mem_limit_0.value, "477Gi");
});
