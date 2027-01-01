"use strict";

/* Networking > Who can reach what: each app's paths from the LAN and the
   internet, how Homestead knows, and its firewall rules. A read that failed
   is named and never shown as "nothing there"; an app is never placed inside
   the cluster on a source that was not read. */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const between = require("./helpers/between");

const path = (kind, reach, via, more = {}) => ({ kind, reach, address: "", ports: [], host: "", path: "", network: "",
  signin: "", funnel: "", via, ...more });
const appRow = (name, group, paths, more = {}) => ({ kind: "Deployment", namespace: "lab", name, system: false, self: false,
  stopped: false, orphan: "", group, paths, firewall: { state: "open", policies: [], allowing: [], not_covered: [] }, ...more });
const lanRow = (name, more = {}) => appRow(name, "lan", [path("load_balancer", "lan", { kind: "Service", name: `lab/${name}` },
  { address: "192.0.2.10", ports: ["8080/TCP"] })], more);
const nodePortRow = (name, port) => appRow(name, "lan", [path("node_port", "lan", { kind: "Service", name: `lab/${name}` },
  { ports: [`${port}/TCP`] })]);
const hostNetRow = (name, more = {}) => appRow(name, "lan", [path("host_network", "lan", { kind: "App", name: `lab/${name}` },
  { ports: ["8123/TCP"] })], { firewall: { state: "open", policies: [], not_covered: ["host_network"] }, ...more });
const sysHostNetRow = name => hostNetRow(name, { namespace: "kube-system", system: true });
const TAILNET = path("tailnet", "tailnet", { kind: "Service", name: "lab/photos" },
  { address: "photos.example.ts.net", ports: ["80/TCP"] });
const FUNNEL = path("funnel", "internet", { kind: "Ingress", name: "lab/photos" }, { address: "photos.example.ts.net", host: "*", path: "/" });
const unknownRow = name => appRow(name, "unknown", []);
const tunnelRow = name => appRow(name, "tunnel", []);
const clusterRow = name => appRow(name, "cluster", [path("cluster_address", "cluster", { kind: "Service", name: `lab/${name}` },
  { address: "10.43.0.10", ports: ["5432/TCP"] })]);
const answer = ({ apps = [], unread = [], connectors = [], not_read = [] } = {}) => ({ apps, unread, not_read, connectors, unmatched_routes: [] });
const connector = (name, state = "not_read") => ({ namespace: "lab", name, kind: "Deployment", tunnel: "cloudflared", state,
  routes: 0, error: "" });

function view(reply, state = {}) {
  const out = { calls: [] };
  const ctx = { console, STATE: { data: {}, q: "", networkSystem: false, ...state }, document: { addEventListener() {} },
    $: () => null, $$: () => [], icon: () => "", tip: () => "",
    esc: v => String(v ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`),
    plural: (n, word, many = word + "s") => `${n} ${Number(n) === 1 ? word : many}`,
    api: async p => { out.calls.push(p); if (reply instanceof Error) throw reply; return reply; },
    moreMenu: items => items.filter(Boolean).map(i => `<button onclick="${i.run}">${i.label}</button>`).join(""),
    actionBar: items => items.filter(Boolean).map(i => `<button onclick="${i.run}">${i.label}</button>`).join(""),
    networkPage: (key, html, opts = {}) => { out.key = key; out.html = html; out.summary = opts.summary || ""; out.actions = opts.actions || ""; } };
  ctx.window = ctx; vm.createContext(ctx); require("./helpers/load-ui")(ctx);
  ctx.jsArg = s => JSON.stringify(String(s ?? "")); ctx.jsq = s => ctx.esc(ctx.jsArg(s));
  vm.runInContext(fs.readFileSync("web/js/views-network-reach.js", "utf8"), ctx);
  return { ctx, out };
}
const text = html => html.replace(/<[^>]+>/g, " ").replace(/&#39;/g, "'").replace(/\s+/g, " ");
const groups = html => [...html.matchAll(/data-reach-group="(\w+)"/g)].map(m => m[1]);
async function shown(reply, state) {
  const { ctx, out } = view(reply, state);
  await vm.runInContext("viewReach()", ctx);
  return { ctx, out, all: text(out.html + " " + out.summary) };
}

test("the section opens from ?tab=reach and asks the server once", async () => {
  const { out } = await shown(answer({ apps: [lanRow("web")] }));
  assert.deepEqual(out.calls, ["/api/network/exposure"]);
  assert.equal(out.key, "reach");
});

test("apps are grouped LAN, Not known, No outside path found, in that order", async () => {
  const { out, all } = await shown(answer({ apps: [clusterRow("db"), unknownRow("old"), lanRow("web")] }));
  assert.deepEqual(groups(out.html), ["lan", "unknown", "cluster"]);
  assert.match(all, /LAN Devices on the LAN can connect to these apps\. The internet can too if the router forwards their ports\./);
  assert.match(all, /Not known No path from outside was found, but some sources were not read\. These apps may be reachable\./);
  assert.match(all, /No outside path found Homestead found no path from outside the cluster to these apps\. It counts the routes of Traefik, Gateway API, Contour, Istio, Kong, OpenShift and APISIX without reading them, and does not look at any other ingress controller's own routes\. Tunnels are found only by the image names cloudflared, tailscale, ngrok and newt, and only in the cluster\. A proxy app, a tunnel found by no known image name, or one running on a host can also reach these apps\. Homestead does not see those\./);
});

test("internet comes first", async () => {
  // An internet path comes from a tunnel's route, so the answer names that tunnel.
  const tunnel = path("tunnel", "internet", { kind: "Tunnel", name: "lab/edge-tunnel" }, { host: "docs.example.com" });
  const { out } = await shown(answer({ apps: [lanRow("web"), appRow("paperless", "internet", [tunnel])],
    connectors: [connector("edge-tunnel", "read")] }));
  assert.deepEqual(groups(out.html), ["internet", "lan"]);
});

test("the page shows the group the server sent, and a group it does not know as Not known", async () => {
  // A tunnel and no other doubt, yet the server said unknown: the page does not move the row.
  const kept = await shown(answer({ apps: [unknownRow("db")], connectors: [connector("edge-tunnel")] }));
  assert.deepEqual(groups(kept.out.html), ["unknown"]);
  const later = await shown(answer({ apps: [appRow("db", "somewhere-new", [])] }));
  assert.deepEqual(groups(later.out.html), ["unknown"]);
  assert.match(later.all, /Not known/);
});

test("a group with no rows is not shown", async () => {
  const { out } = await shown(answer({ apps: [lanRow("web")] }));
  assert.deepEqual(groups(out.html), ["lan"]);
  assert.doesNotMatch(out.html, /data-reach-group="internet"/);
});

test("system apps are hidden until asked for, and Homestead itself always shows", async () => {
  const apps = [lanRow("traefik", { namespace: "kube-system", system: true }), lanRow("homestead", { self: true })];
  const hidden = await shown(answer({ apps }));
  assert.doesNotMatch(text(hidden.out.html), /traefik/);
  assert.match(text(hidden.out.html), /homestead/);
  assert.match(hidden.out.actions, /Show system apps/);
  const all = await shown(answer({ apps }), { networkSystem: true });
  assert.match(text(all.out.html), /traefik/);
  assert.match(all.out.actions, /Hide system apps/);
});

test("the search narrows rows by name, namespace, address or host name", async () => {
  const apps = [lanRow("web"), appRow("docs", "lan", [path("ingress", "lan", { kind: "Ingress", name: "lab/docs" },
    { host: "docs.example.com", path: "/" })]), clusterRow("db")];
  const { ctx } = view(answer({ apps }));
  const names = q => { ctx.STATE.q = q; return vm.runInContext("reachRows", ctx)(answer({ apps })).map(r => r.name); };
  assert.deepEqual(names("docs.example"), ["docs"]);
  assert.deepEqual(names("192.0.2.10"), ["web"]);
  assert.deepEqual(names("LAB/D"), ["docs", "db"]);
});

test("each path says how Homestead knows", async () => {
  const apps = [lanRow("web"), nodePortRow("np", 30080), hostNetRow("ha"), clusterRow("db"),
    appRow("cam", "lan", [path("lan_address", "lan", { kind: "App", name: "lab/cam" }, { address: "192.0.2.70", network: "lab/vlan20" })]),
    appRow("nvr", "lan", [path("lan_network", "lan", { kind: "App", name: "lab/nvr" }, { network: "lab/vlan30" })]),
    appRow("hp", "lan", [path("host_port", "lan", { kind: "App", name: "lab/hp" }, { ports: ["18080/TCP"] })]),
    appRow("pend", "lan", [path("load_balancer", "lan", { kind: "Service", name: "lab/pend" }, { ports: ["80/TCP"] })]),
    appRow("ext", "lan", [path("external_ip", "lan", { kind: "Service", name: "lab/ext" }, { address: "192.0.2.12", ports: ["53/UDP"] })]),
    appRow("docs", "lan", [path("ingress", "lan", { kind: "Ingress", name: "lab/docs" }, { host: "docs.example.com", path: "/", address: "192.0.2.30" }),
      path("ingress", "lan", { kind: "Ingress", name: "lab/all" }, { host: "*" })])];
  const { all } = await shown(answer({ apps }));
  for (const words of ["192.0.2.10:8080", "Service lab/web · load balancer address", "Port 30080 on every host",
    "Service lab/np · NodePort", "Any port on its host", "lab/ha · host network · known port 8123", "Cluster address 10.43.0.10:5432",
    "Service lab/db", "192.0.2.70 on lab/vlan20", "lab/cam · own LAN address", "On LAN network lab/vlan30",
    "lab/nvr · extra network card", "Port 18080 on its host", "lab/hp · host port", "Address pending",
    "192.0.2.12:53/UDP", "Service lab/ext · external address", "docs.example.com/", "Ingress lab/docs · 192.0.2.30",
    "Any host name", "Ingress lab/all · address pending"]) {
    assert.ok(all.includes(words), `missing: ${words}`);
  }
});

test("an app on the host network can use any port, and the ports it declares are the known ones", async () => {
  const onHost = (name, ports, more = []) => appRow(name, "lan", [path("host_network", "lan", { kind: "App", name: `lab/${name}` }, { ports }), ...more]);
  const none = (await shown(answer({ apps: [onHost("agent", [])] }))).all;
  assert.match(none, /Any port on its host lab\/agent · host network No firewall/);
  // Beside another path: each keeps its own ports.
  const { all } = await shown(answer({ apps: [onHost("dns", ["53/TCP", "53/UDP", "8080/TCP"], [TAILNET])] }));
  assert.match(all, /Any port on its host lab\/dns · host network · known ports 53, 53\/UDP, 8080 photos\.example\.ts\.net:80/);
  assert.doesNotMatch(all, /Ports? 53[^<]* on its host/);
});

test("the row names what it is, and a Service row whether its app is known", async () => {
  const apps = [lanRow("web"), lanRow("agent", { kind: "DaemonSet" }), lanRow("guest", { kind: "VirtualMachine" }),
    lanRow("old", { kind: "Service", orphan: "none" }), lanRow("pg", { kind: "Service", orphan: "not_known" }),
    lanRow("nas", { kind: "Service", orphan: "manual" }), lanRow("off", { stopped: true })];
  const { out, all } = await shown(answer({ apps }));
  assert.match(all, /App on each host/);
  assert.match(all, /Service, no Deployment, StatefulSet, DaemonSet or VM matches/);
  assert.match(all, /Service with no selector/);
  assert.match(all, /lab · App · stopped/);
  assert.doesNotMatch(all, /no app found/);
  assert.match(all, /Service, app not known/);
  assert.match(out.html, /data-reach="VirtualMachine\/lab\/guest"/);
  assert.match(out.html, /networkShow\('services',&#34;tr\[data-svc=\\&#34;lab\/old\\&#34;\]&#34;\)/);
  assert.match(all, /Show firewall rules/);
  assert.match(all, /Show service/);
});

test("a failed read is named and never read as nothing", async () => {
  const { all } = await shown(answer({ apps: [unknownRow("db")], unread: [{ source: "ingresses", error: "HTTP Error 403: Forbidden" }] }));
  assert.match(all, /Some sources could not be read, so this list is incomplete/);
  assert.match(all, /Ingresses could not be read/);
  assert.match(all, /HTTP Error 403: Forbidden/);
  assert.doesNotMatch(all, /nothing exposed|no app can be reached|not protected|no sign-in/i);
});

test("the section's own read failing says so, with no groups", async () => {
  const { out, all } = await shown(new Error("HTTP 503"));
  assert.match(all, /Who can reach what could not be read/);
  assert.match(all, /HTTP 503/);
  assert.deepEqual(groups(out.html), []);
});

test("the head never claims more than was found", () => {
  const { ctx } = view(answer());
  const head = vm.runInContext("reachHead", ctx);
  assert.equal(head([], answer({})), "Homestead found no path from outside the cluster.");
  assert.equal(head([lanRow("web")], answer({})), "1 app can be reached from outside the cluster.");
  assert.equal(head([lanRow("a"), lanRow("b"), clusterRow("c")], answer({})), "2 apps can be reached from outside the cluster.");
  assert.doesNotMatch(head([], answer({ unread: [{ source: "services", error: "x" }] })), /no app/i);
});

test("the summary links the Not known group and names unread sources", async () => {
  const { out } = await shown(answer({ apps: [lanRow("web"), unknownRow("db")], unread: [{ source: "services", error: "x" }] }));
  const said = text(out.summary);
  assert.match(said, /1 app can be reached from outside the cluster\./);
  assert.match(said, /1 not known/);
  assert.match(said, /Some sources could not be read/);
  assert.match(out.summary, /networkShow\('reach',&#34;\[data-reach-group=\\&#34;unknown\\&#34;\]&#34;\)/);
});

/* Each cause is said in full once, in the one notice; a Not known row
   carries the chip and the cause's short name only. */
test("each cause is said in full once, in the notice, and a Not known row names it short", async () => {
  const { out, all } = await shown(answer({ apps: [unknownRow("db"), unknownRow("cache")], connectors: [connector("edge-tunnel")],
    unread: [{ source: "ingresses", error: "Kubernetes answered HTTP 403 (HTTPError)." }],
    not_read: [{ group: "traefik.io", reason: "routes", error: "" }] }));
  const notice = text(between(out.html, null, "data-reach-group")), rows = text(between(out.html, "data-reach-group", null));
  for (const words of ["Ingresses could not be read. Kubernetes answered HTTP 403 (HTTPError).",
    "Traefik IngressRoutes exist, and Homestead does not read them.",
    "Tunnel lab/edge-tunnel (cloudflared) runs in this cluster and may publish apps."]) {
    assert.ok(notice.includes(words), words);
  }
  assert.equal((out.html.match(/<li class="ui-issue"/g) || []).length, 3);
  assert.equal((out.html.match(/class="ui-callout (?:info|ok|warn|bad)\b/g) || []).length, 1);
  // The rows: the chip and the short names, never a sentence the notice says.
  assert.equal(rows.split("Not known Ingresses, Traefik IngressRoutes and lab/edge-tunnel (cloudflared)").length - 1, 2);
  assert.doesNotMatch(rows.split("Where this comes from")[0], /could not be read|exist, and Homestead|runs in this cluster/);
  assert.ok(all.includes("Ingresses could not be read."));
});

test("a tunnel in the cluster with no app left to it is named once in the notice, with the LAN caveat", async () => {
  for (const state of ["not_read", "read"]) {
    const { all } = await shown(answer({ apps: [lanRow("web")], connectors: [connector("edge-tunnel", state)] }));
    assert.equal(all.split("lab/edge-tunnel").length - 1, 1, state);
    assert.match(all, /1 tunnel in this cluster may publish apps Tunnel lab\/edge-tunnel \(cloudflared\) runs in this cluster and may publish apps\./);
    assert.match(all, /A tunnel in this cluster may also publish them\./);
  }
});

/* A cluster with a tunnel run by token: its routes can never be read, so
   every app with no LAN path is in doubt for that one reason. The server
   groups them apart; the page gives the group one line, and no warning per
   row. */
test("the tunnel group has one line naming the tunnel and what is not seen, and no chip per row", async () => {
  const { out, all } = await shown(answer({ apps: [lanRow("web"), tunnelRow("db"), tunnelRow("cache")],
    connectors: [connector("edge-tunnel")] }));
  assert.deepEqual(groups(out.html), ["lan", "tunnel"]);
  assert.match(all, /No path found besides the tunnel Homestead found no path from the LAN to these apps\. Tunnel lab\/edge-tunnel \(cloudflared\) runs in this cluster and may publish them\. A proxy app, a tunnel found by no known image name, or one running on a host can also reach these apps\. Homestead does not see those\./);
  // The tunnel is named once on the page, in the group's line: no notice, no reason per row.
  assert.equal(all.split("lab/edge-tunnel").length - 1, 1);
  assert.equal((out.html.match(/class="ui-callout /g) || []).length, 0);
  assert.equal((out.html.match(/class="ui-chip /g) || []).length, 0);
  assert.doesNotMatch(all.split("Where this comes from")[0], /Not known/);
});

test("several tunnels are named in the one group line, under a plural heading", async () => {
  const other = Object.assign(connector("vpn"), { tunnel: "tailscale" });
  const { all } = await shown(answer({ apps: [tunnelRow("db")], connectors: [connector("edge-tunnel"), other] }));
  assert.match(all, /No path found besides the tunnels Homestead found no path from the LAN to these apps\. Tunnels lab\/edge-tunnel \(cloudflared\) and lab\/vpn \(tailscale\) run in this cluster and may publish them\./);
});

test("a search that hides the whole tunnel group leaves the tunnel named in the notice", async () => {
  const d = answer({ apps: [lanRow("web"), tunnelRow("db")], connectors: [connector("edge-tunnel")] });
  const { out, all } = await shown(d, { q: "web" });
  assert.deepEqual(groups(out.html), ["lan"]);
  assert.equal(all.split("lab/edge-tunnel").length - 1, 1);
  assert.match(all, /Tunnel lab\/edge-tunnel \(cloudflared\) runs in this cluster and may publish apps\./);
});

test("with no tunnel and no doubt, No outside path found is shown", async () => {
  const { out } = await shown(answer({ apps: [lanRow("web"), clusterRow("db")] }));
  assert.deepEqual(groups(out.html), ["lan", "cluster"]);
});

test("the summary and the section line count the tunnel group apart from Not known, as information", async () => {
  const d = answer({ apps: [lanRow("web"), tunnelRow("db"), tunnelRow("cache")], connectors: [connector("edge-tunnel")] });
  const { ctx, out } = await shown(d);
  const said = text(out.summary);
  assert.match(said, /2 with no path found besides the tunnel/);
  assert.doesNotMatch(said, /not known/);
  assert.doesNotMatch(out.summary, /sum-warn/);
  assert.match(out.summary, /networkShow\('reach',&#34;\[data-reach-group=\\&#34;tunnel\\&#34;\]&#34;\)/);
  assert.equal(vm.runInContext("reachLine", ctx)(d), "1 reachable from outside · 2 with no path found besides the tunnel");
  const two = [connector("edge-tunnel"), Object.assign(connector("vpn"), { tunnel: "tailscale" })];
  assert.equal(vm.runInContext("reachLine", ctx)(answer({ apps: [tunnelRow("db")], connectors: two })),
    "1 with no path found besides the tunnels");
  assert.equal(vm.runInContext("reachAttention", ctx)(d).length, 0);
});

test("a tunnel's name is escaped in the group line", async () => {
  const bad = "<img src=x onerror=alert(1)>";
  const edge = connector(`edge${bad}`);
  const { out, all } = await shown(answer({ apps: [tunnelRow("db")], connectors: [edge] }));
  assert.deepEqual(groups(out.html), ["tunnel"]);
  assert.doesNotMatch(out.html, /<img/);
  assert.match(out.html, /Tunnel lab\/edge&#60;img src=x onerror=alert\(1\)&#62; \(cloudflared\) runs in this cluster/);
  assert.match(all, /may publish them/);
});

test("with a failed read and a tunnel the page still shows one notice", async () => {
  const { out, all } = await shown(answer({ apps: [unknownRow("db")], connectors: [connector("edge-tunnel")],
    unread: [{ source: "services", error: "x" }] }));
  assert.equal((out.html.match(/class="ui-callout (?:info|ok|warn|bad)\b/g) || []).length, 1);
  assert.equal(all.split("Tunnel lab/edge-tunnel (cloudflared) runs in this cluster and may publish apps.").length - 1, 1);
  assert.match(all, /Services could not be read\./);
});

test("only the firewall rules failing says so, not that the list is incomplete", async () => {
  const d = answer({ apps: [lanRow("web"), clusterRow("db")], unread: [{ source: "networkpolicies", error: "x" }] });
  const { ctx, all } = await shown(d);
  assert.match(all, /Firewall rules could not be read Firewall rules could not be read\. x/);
  assert.doesNotMatch(all, /incomplete|Some sources/);
  assert.equal(vm.runInContext("reachLine", ctx)(d), "1 reachable from outside · firewall rules not read");
});

test("firewall words: limited, open, unread, unmatched, not covered", async () => {
  const fw = (name, firewall) => lanRow(name, { firewall: { policies: [], not_covered: [], ...firewall } });
  const { all } = await shown(answer({ apps: [fw("a", { state: "limited", policies: ["lab/fw-a", "lab/deny"] }),
    fw("b", { state: "open" }), fw("c", { state: "unread" }), fw("d", { state: "unmatched" }),
    fw("e", { state: "open", not_covered: ["host_network", "lan"] }),
    fw("f", { state: "allows_all", policies: ["lab/all", "lab/fw-f"], allowing: ["lab/all"] })] }));
  for (const words of ["Selected by 2 firewall rules", "lab/fw-a, lab/deny", "No firewall rule limits inbound traffic",
    "Could not be read", "A firewall rule could not be matched", "Firewall rules do not cover the host network.",
    "Firewall rules do not cover LAN network cards.", "A firewall rule allows all inbound traffic lab/all Also selected by lab/fw-f"]) {
    assert.ok(all.includes(words), `missing: ${words}`);
  }
  // One name for the thing: firewall rules.
  assert.doesNotMatch(all.split("Where this comes from")[0], /polic(y|ies)|limited by/i);
});

test("the guide says what is read and what is not", async () => {
  const { all } = await shown(answer({ apps: [lanRow("web")] }));
  assert.match(all, /Where this comes from/);
  assert.match(all, /Not read: Tailscale Serve and Funnel set up without an Ingress, any other ingress controller's own routes and pods that no Deployment, StatefulSet, DaemonSet or VM starts\./);
  assert.match(all, /Routes of Traefik, Gateway API, Contour, Istio, Kong, OpenShift and APISIX are counted, not read\. When one exists or a count fails, apps with no other path are listed under Not known\./);
  assert.doesNotMatch(all, /Envoy Gateway|are served, and Homestead does not look/);
  assert.match(all, /Tunnels are found by their image's name: cloudflared, tailscale, ngrok and newt\. A tunnel scaled to 0 still counts\./);
  assert.match(all, /Only Kubernetes NetworkPolicies are read as firewall rules\. Cilium and Calico policies are not\./);
  assert.match(all, /A load balancer Service normally also opens its ports on every host's address, as a NodePort Service does\. For a load balancer, these are listed only when its class is named tailscale\./);
});

test("no screen text says you, no sign-in, or workload", async () => {
  const apps = [lanRow("web"), hostNetRow("ha"), unknownRow("db"), lanRow("old", { kind: "Service", orphan: "none" })];
  const { all } = await shown(answer({ apps, connectors: [connector("edge-tunnel")], unread: [{ source: "ingresses", error: "x" }] }));
  assert.doesNotMatch(all, /\byou(r)?\b|no sign-in|workload|nothing exposed/i);
});

test("the section line counts what was found and never says none after a failed read", () => {
  const { ctx } = view(answer());
  const line = vm.runInContext("reachLine", ctx);
  assert.equal(line(answer({ apps: [lanRow("a"), lanRow("b"), lanRow("c"), unknownRow("d")] })), "3 reachable from outside · 1 not known");
  assert.equal(line(answer({ unread: [{ source: "services", error: "x" }] })), "Some sources could not be read");
  assert.equal(line(answer({ unread: [{ source: "networkpolicies", error: "x" }] })), "Firewall rules could not be read");
  assert.equal(line(answer({ apps: [clusterRow("db")] })), "No outside path found");
  // A hidden system app may have a path: the line speaks of the apps shown.
  assert.equal(line(answer({ apps: [lanRow("traefik", { namespace: "kube-system", system: true })] })),
    "No outside path found among the apps shown");
  assert.equal(line({ error: "HTTP 503" }), "Could not be read");
  assert.equal(line(answer({ apps: [lanRow("a")], unread: [{ source: "ingresses", error: "x" }] })),
    "1 reachable from outside · some sources not read");
});

test("Networking lists the section, opens it by ?tab=reach and loads its file", () => {
  const network = fs.readFileSync("web/js/views-network.js", "utf8");
  assert.match(network, /\["reach", "Who can reach what", "Protection", "users", "Which apps the LAN and the internet can reach, and how Homestead knows"\],\n\s+\["firewall"/);
  assert.match(network, /if \(key === "reach"\) return viewReach\(\);/);
  assert.match(fs.readFileSync("web/index.html", "utf8"), /<script src="\/js\/views-network-reach\.js\?v=page" defer><\/script>/);
  assert.match(fs.readFileSync("scripts/audit_pages.mjs", "utf8"), /\["network-reach", "network", "networkTab\('reach'\)"\]/);
});

test("an app on a NodePort, a host port or the host network is an attention item in Who can reach what", () => {
  const { ctx } = view(answer());
  const attention = vm.runInContext("reachAttention", ctx);
  const hostPort = appRow("web", "lan", [path("host_port", "lan", { kind: "App", name: "lab/web" }, { ports: ["18080/TCP"] })]);
  const items = attention(answer({ apps: [nodePortRow("paperless", 30800), hostNetRow("home-assistant"), hostPort, lanRow("plain"),
    sysHostNetRow("svclb")] }));
  assert.deepEqual(JSON.parse(JSON.stringify(items.map(i => [i.kind, i.section, i.what]))), [
    ["reach", "reach", "lab/paperless · port 30800 on every host"],
    ["reach", "reach", "lab/home-assistant · uses the host's network"],
    ["reach", "reach", "lab/web · port 18080 on its host"]]);
  assert.equal(items[0].where, '[data-reach="Deployment/lab/paperless"]');
  assert.equal(items[0].why, "The Service opens this port on every host's address. Check that this is meant.");
  assert.equal(items[1].why, "The app can use any port on its host's own addresses, outside the firewall rules.");
  assert.equal(items[2].why, "The app takes this port on its host's own address. Check that this is meant.");
});

test("an app with several such paths is one item, and several ports are counted", () => {
  const { ctx } = view(answer());
  const both = appRow("nvr", "lan", [path("node_port", "lan", { kind: "Service", name: "lab/nvr" }, { ports: ["30080/TCP", "30443/TCP"] }),
    path("host_port", "lan", { kind: "App", name: "lab/nvr" }, { ports: ["18080/TCP"] })]);
  const items = vm.runInContext("reachAttention", ctx)(answer({ apps: [both] }));
  assert.deepEqual(JSON.parse(JSON.stringify(items.map(i => i.what))), ["lab/nvr · ports 30080, 30443 on every host"]);
});

test("a failed read is one attention item, not silence", () => {
  const { ctx } = view(answer());
  const attention = vm.runInContext("reachAttention", ctx);
  assert.deepEqual(JSON.parse(JSON.stringify(attention({ error: "HTTP 503" }).map(i => [i.what, i.why]))),
    [["Who can reach what could not be read", "HTTP 503"]]);
  assert.equal(attention(undefined).length, 0);
});

test("the section's summary names each attention item and opens its row", async () => {
  const { out } = await shown(answer({ apps: [nodePortRow("paperless", 30800)] }));
  assert.match(text(out.summary), /lab\/paperless · port 30800 on every host/);
  assert.match(out.summary, /networkShow\('reach',&#34;\[data-reach=\\&#34;Deployment\/lab\/paperless\\&#34;\]&#34;\)/);
});

test("Networking's Overview reads the map beside the network and lists what it gives", async () => {
  const network = fs.readFileSync("web/js/views-network.js", "utf8");
  const run = async exposure => {
    const calls = [];
    const ctx = { console, STATE: { data: {} }, document: { addEventListener() {} }, CSS: { escape: s => String(s) },
      $: () => null, $$: () => [], icon: () => "", esc: v => String(v ?? ""), plural: (n, w) => `${n} ${w}`,
      jsArg: s => JSON.stringify(String(s ?? "")), moreMenu: () => "", actionBar: () => "",
      api: async p => {
        calls.push(p);
        if (p !== "/api/network/exposure") return { summary: {} };
        if (exposure instanceof Error) throw exposure;
        return exposure;
      } };
    ctx.window = ctx; vm.createContext(ctx);
    vm.runInContext(network, ctx);
    Object.assign(ctx, { networkTab: () => "overview", networkOverviewHtml: () => "", networkSummary: () => "",
      selfAddressPaint() {}, networkPage: () => {},
      reachAttention: d => d.error ? [{ section: "reach", what: d.error }] : [{ section: "reach" }] });
    await vm.runInContext("viewNetworking()", ctx);
    return { ctx, calls, items: JSON.parse(JSON.stringify(vm.runInContext("networkAttentionAll()", ctx))) };
  };
  const got = await run({ apps: [] });
  assert.ok(got.calls.includes("/api/network/exposure"));
  assert.deepEqual(JSON.parse(JSON.stringify(got.ctx.STATE.data.exposure)), { apps: [] });
  assert.deepEqual(got.items.map(i => i.section), ["reach"]);
  const failed = await run(new Error("HTTP 503"));
  assert.deepEqual(JSON.parse(JSON.stringify(failed.ctx.STATE.data.exposure)), { error: "HTTP 503" });
  assert.deepEqual(failed.items.map(i => i.what), ["HTTP 503"]);
});

test("part of the map not read is one attention item, and firewall rules alone are not", () => {
  const { ctx } = view(answer());
  const attention = vm.runInContext("reachAttention", ctx);
  const items = JSON.parse(JSON.stringify(attention(answer({ apps: [lanRow("web")],
    unread: [{ source: "services", error: "x" }, { source: "ingresses", error: "y" }] }))));
  assert.deepEqual(items.map(i => [i.what, i.why, i.where]),
    [["Who can reach what could not be read in full", "Services and Ingresses could not be read.", ""]]);
  assert.equal(attention(answer({ unread: [{ source: "networkpolicies", error: "x" }] })).length, 0);
});

test("a stopped app stays an attention item, marked stopped", () => {
  const { ctx } = view(answer());
  const off = nodePortRow("off", 30080);
  off.stopped = true;
  assert.deepEqual(JSON.parse(JSON.stringify(vm.runInContext("reachAttention", ctx)(answer({ apps: [off] })).map(i => i.what))),
    ["lab/off · port 30080 on every host (stopped)"]);
});

test("a served route kind Homestead does not read is named once, with the LAN caveat", async () => {
  const { out, all } = await shown(answer({ apps: [lanRow("web"), unknownRow("db")], not_read: [
    { group: "traefik.io", reason: "routes", error: "" }, { group: "traefik.containo.us", reason: "routes", error: "" },
    { group: "gateway.networking.k8s.io", reason: "refused", error: "HTTP Error 403: Forbidden" }] }));
  assert.match(all, /Some routes into apps are not read/);
  assert.equal(all.split("Traefik IngressRoutes exist, and Homestead does not read them.").length - 1, 1);
  assert.match(all, /Homestead may not count Gateway API routes\. HTTP Error 403: Forbidden/);
  assert.match(all, /A tunnel or route that Homestead does not read may also publish them\./);
  assert.equal((out.html.match(/class="ui-callout (?:info|ok|warn|bad)\b/g) || []).length, 1);
});

test("a failed discovery read is named in words", async () => {
  const { all } = await shown(answer({ apps: [unknownRow("db")], unread: [{ source: "discovery", error: "HTTP Error 403" }] }));
  assert.match(all, /The list of APIs the cluster serves could not be read/);
});

test("warnings are a list, so the notice is a summary bar", async () => {
  const { out } = await shown(answer({ apps: [unknownRow("db")], connectors: [connector("edge-tunnel")],
    unread: [{ source: "services", error: "x" }] }));
  assert.match(out.html, /<details class="ui-notice"/);
  assert.match(out.html, /<ul class="ui-list ui-issues">/);
  assert.equal((out.html.match(/<li class="ui-issue"/g) || []).length, 2);
  assert.doesNotMatch(out.html, /<div><b>Services could not be read/);
});

test("rows that need attention carry a chip and a reason", async () => {
  const { out, all } = await shown(answer({ apps: [nodePortRow("np", 30080), hostNetRow("ha"), unknownRow("db"), lanRow("web")],
    connectors: [connector("edge-tunnel")], unread: [{ source: "services", error: "x" }] }));
  assert.match(all, /On every host .*The Service opens this port on every host's address/);
  assert.match(all, /Host network .*The app can use any port on its host's own addresses/);
  assert.match(all, /Not known Services and lab\/edge-tunnel \(cloudflared\)/);
  assert.equal((out.html.match(/class="ui-chip warn/g) || []).length, 3);
});

test("an IPv6 address with a port is written in brackets", async () => {
  const v6 = appRow("v6", "lan", [path("load_balancer", "lan", { kind: "Service", name: "lab/v6" },
    { address: "2001:db8::10", ports: ["8080/TCP"] })]);
  const { all } = await shown(answer({ apps: [v6] }));
  assert.match(all, /\[2001:db8::10\]:8080/);
});

test("a Not known row names its cause", async () => {
  const causes = await shown(answer({ apps: [unknownRow("db")], unread: [{ source: "ingresses", error: "x" }],
    not_read: [{ group: "traefik.io", reason: "routes", error: "" }] }));
  assert.match(causes.all, /Not known Ingresses and Traefik IngressRoutes/);
  assert.equal((causes.out.html.match(/class="ui-chip warn/g) || []).length, 1);
});

test("a row whose only doubt is routes not counted gets an info note, not a warning", async () => {
  const { out, all } = await shown(answer({ apps: [unknownRow("db")],
    not_read: [{ group: "gateway.networking.k8s.io", reason: "refused", error: "HTTP Error 403" }] }));
  assert.match(all, /Homestead may not count Gateway API routes\. HTTP Error 403/);
  assert.match(all, /Not known Gateway API routes/);
  assert.equal((out.html.match(/class="ui-chip warn/g) || []).length, 0);
  assert.equal((out.html.match(/class="ui-chip info/g) || []).length, 1);
  assert.doesNotMatch(out.summary, /sum-warn[^>]*>1 not known/);
});

test("a count that failed is a warning, unlike one refused", async () => {
  const { out, all } = await shown(answer({ apps: [unknownRow("db")],
    not_read: [{ group: "traefik.io", reason: "failed", error: "timed out" }] }));
  assert.match(all, /Traefik IngressRoutes could not be counted\./);
  assert.match(all, /Some routes into apps could not be counted/);
  assert.match(out.html, /class="ui-callout warn/);
  assert.equal((out.html.match(/class="ui-chip warn/g) || []).length, 1);
});

test("another controller's routes that exist are named like Traefik's", async () => {
  const { out, all } = await shown(answer({ apps: [unknownRow("db")], not_read: [
    { group: "networking.istio.io", reason: "routes", error: "" }, { group: "configuration.konghq.com", reason: "refused", error: "HTTP 403" }] }));
  assert.match(all, /Istio Gateways exist, and Homestead does not read them\./);
  assert.match(all, /Homestead may not count Kong TCP and UDP ingresses\. HTTP 403/);
  assert.match(all, /Not known Istio Gateways and Kong TCP and UDP ingresses/);
  assert.equal((out.html.match(/class="ui-chip warn/g) || []).length, 1);
});

test("a failed count with no unread list in the answer still draws one warning", async () => {
  const d = answer({ apps: [unknownRow("db")], not_read: [{ group: "projectcontour.io", reason: "failed", error: "timed out" }] });
  delete d.unread;
  const { out, all } = await shown(d);
  assert.match(all, /Some routes into apps could not be counted/);
  assert.match(all, /Contour HTTPProxies could not be counted\. timed out/);
  assert.equal((out.html.match(/class="ui-callout (?:info|ok|warn|bad)\b/g) || []).length, 1);
});

test("a stopped app's host port or host network is no attention item; its NodePort is", () => {
  const { ctx } = view(answer());
  const stop = r => Object.assign(r, { stopped: true });
  const hostPort = appRow("hp", "lan", [path("host_port", "lan", { kind: "App", name: "lab/hp" }, { ports: ["18080/TCP"] })]);
  const both = appRow("both", "lan", [path("host_network", "lan", { kind: "App", name: "lab/both" }, { ports: ["8123/TCP"] }),
    path("node_port", "lan", { kind: "Service", name: "lab/both" }, { ports: ["30123/TCP"] })]);
  const items = vm.runInContext("reachAttention", ctx)(answer({ apps: [stop(hostNetRow("hn")), stop(hostPort), stop(both)] }));
  assert.deepEqual(JSON.parse(JSON.stringify(items.map(i => i.what))), ["lab/both · port 30123 on every host (stopped)"]);
});

test("names and errors from the cluster are escaped in the notice and the reasons", async () => {
  const bad = "<img src=x onerror=alert(1)>";
  const edge = connector(`edge${bad}`);
  edge.namespace = `lab${bad}`;
  const { out } = await shown(answer({ apps: [unknownRow("db")], connectors: [edge],
    unread: [{ source: `x${bad}`, error: `HTTP ${bad}` }],
    not_read: [{ group: `g${bad}.example.com`, reason: "failed", error: `boom ${bad}` }] }));
  assert.doesNotMatch(out.html, /<img/);
  assert.match(out.html, /&#60;img src=x onerror=alert\(1\)&#62;/);
});

test("an app kind that could not be read is the named cause of Not known, in the notice and on Overview", async () => {
  const pg = unknownRow("pg", { kind: "StatefulSet" });
  const d = answer({ apps: [pg], unread: [{ source: "deployments", error: "HTTP Error 403: Forbidden" }] });
  const { out, all } = await shown(d);
  assert.match(all, /Not known Deployments/);
  assert.match(all, /Deployments could not be read\. HTTP Error 403: Forbidden/);
  assert.match(all, /Some sources could not be read, so this list is incomplete/);
  assert.equal((out.html.match(/class="ui-chip warn/g) || []).length, 1);
  const { ctx } = view(answer());
  const items = JSON.parse(JSON.stringify(vm.runInContext("reachAttention", ctx)(d)));
  assert.deepEqual(items.map(i => [i.what, i.why]), [["Who can reach what could not be read in full", "Deployments could not be read."]]);
});

test("the page has words for every value the server's shape sheet allows", () => {
  const sheet = JSON.parse(fs.readFileSync("tests/fixtures/exposure-answer-shape.json", "utf8"));
  const { ctx } = view(answer());
  const keys = name => Object.keys(vm.runInContext(name, ctx)).sort();
  assert.deepEqual(keys("REACH_SOURCE"), [...sheet.values["unread.source"]].sort());
  assert.deepEqual(keys("REACH_ROUTE_GROUP"), [...sheet.values["not_read.group"]].sort());
  assert.deepEqual([...keys("REACH_PATH"), "tunnel"].sort(), [...sheet.values["path.kind"]].sort());
  assert.deepEqual(keys("REACH_GROUPS"), [...sheet.values.group].sort());
  for (const kind of sheet.values["connector.kind"]) assert.ok(keys("REACH_KIND").includes(kind), kind);
  assert.deepEqual(keys("REACH_FIREWALL"), [...sheet.values["firewall.state"]].sort());
  assert.deepEqual(keys("REACH_ORPHAN"), sheet.values.orphan.filter(Boolean).sort());
});

test("an app on the tailnet has its own group, after the LAN, and only an Ingress says when Funnel is not known", async () => {
  const pending = appRow("wiki", "tailnet", [Object.assign({}, TAILNET, { address: "", via: { kind: "Service", name: "lab/wiki" } })]);
  const inner = appRow("notes", "tailnet", [path("tailnet_ingress", "tailnet", { kind: "Ingress", name: "lab/notes" },
    { address: "notes.example.ts.net", host: "*", path: "/app", funnel: "not_known" })]);
  const { ctx, out, all } = await shown(answer({ apps: [clusterRow("db"), pending, inner, appRow("photos", "tailnet", [TAILNET]), lanRow("web")] }));
  assert.deepEqual(groups(out.html), ["lan", "tailnet", "cluster"]);
  assert.match(all, /Tailscale network Devices on the Tailscale network can connect to these apps when its access rules allow it\./);
  assert.doesNotMatch(all.split("Where this comes from")[0], /may connect there|on every host/);
  for (const words of ["photos.example.ts.net:80", "Service lab/photos · Tailscale ",
    "Port 80 on a Tailscale address", "notes.example.ts.net/app", "Ingress lab/notes · Tailscale · Funnel to the internet not known"]) assert.ok(all.includes(words), words);
  assert.doesNotMatch(all, /load balancer address · |Service lab\/\w+ · Tailscale · Funnel/);
  assert.match(text(out.summary), /4 apps can be reached from outside the cluster\..*3 from the Tailscale network/);
  assert.equal(vm.runInContext("reachLine", ctx)(answer({ apps: [pending] })), "1 reachable from outside");
});

test("Funnel puts an app under Internet, and a mixed app lists every path", async () => {
  const mixed = appRow("photos", "internet", [FUNNEL, lanRow("photos").paths[0], TAILNET]);
  const { out, all } = await shown(answer({ apps: [mixed] }));
  assert.deepEqual(groups(out.html), ["internet"]);
  assert.match(all, /Internet A tunnel route or Tailscale Funnel sends requests from the internet to these apps\./);
  for (const words of ["photos.example.ts.net/ ", "Ingress lab/photos · Tailscale Funnel", "192.0.2.10:8080",
    "photos.example.ts.net:80"]) assert.ok(all.includes(words), words);
});

test("the tailnet group carries the same caveat as the LAN for routes and tunnels not read", async () => {
  const { all } = await shown(answer({ apps: [appRow("photos", "tailnet", [TAILNET])], connectors: [connector("edge-tunnel")] }));
  assert.match(all, /access rules allow it\. A tunnel in this cluster may also publish them\./);
});

test("a Tailscale Service with a port on every host is under LAN with both paths, and needs attention", async () => {
  const both = appRow("photos", "lan", [path("node_port", "lan", { kind: "Service", name: "lab/photos" }, { ports: ["31080/TCP"] }), TAILNET]);
  const { out, all } = await shown(answer({ apps: [both] }));
  assert.deepEqual(groups(out.html), ["lan"]);
  for (const words of ["Port 31080 on every host", "photos.example.ts.net:80",
    "The Service opens this port on every host's address. Check that this is meant."]) assert.ok(all.includes(words), words);
});
