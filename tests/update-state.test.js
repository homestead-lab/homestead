"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const state = require("../web/js/update-state.js");

test("an older cached registry report cannot replace a forced scan", () => {
  const forced = { checked_at: "2026-09-19T19:58:00Z", updates: 1 };
  const cached = { checked_at: "2026-09-19T19:57:00Z", updates: 0 };
  assert.equal(state.isStale(forced, cached), true);
  assert.equal(state.isStale(cached, forced), false);
});

test("missing or equal timestamps remain eligible", () => {
  const report = { checked_at: "2026-09-19T19:58:00Z" };
  assert.equal(state.isStale(report, report), false);
  assert.equal(state.isStale({}, report), false);
});

test("only workloads with available images can be staged", () => {
  const report = { workloads: [
    { ns: "lab", name: "plex", available: true },
    { ns: "lab", name: "frigate", available: false, images: [{ error: "registry unavailable" }] },
    { ns: "lab", name: "samba", available: true },
  ] };
  assert.deepEqual(state.availableWorkloads(report).map(item => item.name), ["plex", "samba"]);
});

test("control-plane updates are applied last without disturbing the selected order", () => {
  const selected = [
    { name: "homestead" },
    { name: "plex" },
    { name: "frigate" },
  ];
  assert.deepEqual(state.orderApply(selected).map(item => item.name), ["plex", "frigate", "homestead"]);
  assert.deepEqual(selected.map(item => item.name), ["homestead", "plex", "frigate"]);
});

test("linked clusters finish helpers and Homestead before updating this cluster", () => {
  const selected = [
    { name: "homestead", part: "self" },
    { name: "custom-dashboard", part: "self", cluster: "branch" },
    { name: "homestead-smb", part: "smb" },
    { name: "homestead-nfs", part: "nfs", cluster: "annex" },
    { name: "homestead-nfs", part: "nfs", cluster: "branch" },
    { name: "homestead", part: "self", cluster: "annex" },
  ];
  assert.deepEqual(state.orderApply(selected).map(item => [item.cluster || "here",item.name]), [
    ["branch","homestead-nfs"], ["branch","custom-dashboard"],
    ["annex","homestead-nfs"], ["annex","homestead"],
    ["here","homestead-smb"], ["here","homestead"],
  ]);
  assert.equal(selected[0].cluster,undefined,"the selected list is unchanged");
});

test("Homestead and its helpers are updated apart from apps, Homestead first", () => {
  const report = { workloads: [
    { ns: "lab", name: "homestead-nfs", homestead: "nfs", available: true },
    { ns: "lab", name: "plex", homestead: "", available: true },
    { ns: "lab", name: "homestead", homestead: "self", available: true },
    { ns: "lab", name: "homestead-objectstore", homestead: "objectstore", available: false },
  ] };
  assert.deepEqual(state.availableWorkloads(report).map(item => item.name), ["plex"]);
  assert.deepEqual(state.homesteadWorkloads(report).map(item => item.name), ["homestead", "homestead-nfs", "homestead-objectstore"]);
  assert.deepEqual(state.orderApply(state.homesteadWorkloads(report).filter(w => w.available)).map(item => item.name),
    ["homestead-nfs", "homestead"]);
});

test("an app something else updates keeps its notice but is not offered for update (#296)", () => {
  const report = { workloads: [
    { ns: "lab", name: "loki", available: true, managed: { by: "Flux", source: "Kustomization flux-system/apps", detected: true } },
    { ns: "lab", name: "radarr", available: true, managed: { by: "Renovate", source: "", detected: false } },
    { ns: "lab", name: "sonarr", available: true, managed: {} },
  ] };
  assert.deepEqual(state.availableWorkloads(report).map(w => w.name), ["sonarr"]);
});

// Check images and the badge count the same way (#TBD-image-update-checks):
// updates Flux or Argo CD make are said apart, never as "every image is up to date".
const managed = by => ({ by, detected: true });
const row = (name, extra = {}) => ({ ns: "lab", name, available: true, ...extra });

test("Check images names the updates Flux or Argo CD make beside the ones offered here", () => {
  const report = { errors: 0, workloads: [row("mine"), row("loki", { managed: managed("Flux") }), row("grafana", { managed: managed("Argo CD") })] };
  assert.deepEqual(state.checkImagesMessage(report), { text: "1 update available, and 2 more updated in Flux or Argo CD", tone: "ok" });
});

test("only updates made elsewhere is not every image is up to date", () => {
  const report = { errors: 0, workloads: [row("loki", { managed: managed("Flux") }), row("old", { available: false })] };
  assert.deepEqual(state.checkImagesMessage(report), { text: "no updates to make here. 1 is updated in Flux", tone: "ok" });
});

test("the plain cases read as before", () => {
  assert.deepEqual(state.checkImagesMessage({ errors: 0, workloads: [] }), { text: "every image is up to date", tone: "ok" });
  assert.deepEqual(state.checkImagesMessage({ errors: 2, workloads: [row("mine"), row("b")] }),
    { text: "2 updates available. 2 images could not be checked.", tone: "ok" });
  assert.deepEqual(state.checkImagesMessage({ errors: 1, workloads: [] }),
    { text: "no updates found; 1 image could not be checked", tone: "warn" });
  assert.deepEqual(state.checkImagesMessage({ errors: 1, workloads: [row("loki", { managed: managed("Flux") })] }),
    { text: "no updates to make here. 1 is updated in Flux. 1 image could not be checked.", tone: "warn" });
});

test("Homestead's own update is not an app's", () => {
  assert.equal(state.checkImagesMessage({ errors: 0, workloads: [row("homestead", { homestead: "self" })] }).text, "every image is up to date");
});
