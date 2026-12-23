/* Networking > Who can reach what: every path from outside the cluster into
   each app that Homestead can see, how it knows, and the firewall rules that
   select the app. Read only: the server lists Services, Ingresses, firewall
   rules and the apps themselves, and changes nothing.

   The server decides each app's group (homestead_exposure.group_for()):
   this page shows the group it is sent, and shows a group it does not know
   as Not known. What makes apps Not known (a read that failed, routes not
   read, a tunnel) is said in full once, in the one notice; a Not known row
   names it short. Nothing here says an app has no sign-in in front of it;
   Homestead cannot see that. */

// What Homestead does not see, said on the groups whose apps it found no path to.
const REACH_UNSEEN = "A proxy app, a tunnel found by no known image name, or one running on a host can also reach these apps. Homestead does not see those.";
// Each group: its heading and its line, from the answer.
const REACH_GROUPS = {
  internet: [() => "Internet", () => "A tunnel route or Tailscale Funnel sends requests from the internet to these apps."],
  lan: [() => "LAN", () => "Devices on the LAN can connect to these apps. The internet can too if the router forwards their ports."],
  tailnet: [() => "Tailscale network", () => "Devices on the Tailscale network can connect to these apps when its access rules allow it."],
  unknown: [() => "Not known", () => "No path from outside was found, but some sources were not read. These apps may be reachable."],
  tunnel: [d => `No path found besides the ${reachTunnels(d).length > 1 ? "tunnels" : "tunnel"}`, d => reachTunnelLine(d)],
  cluster: [() => "No outside path found", () => `Homestead found no path from outside the cluster to these apps. It counts the routes of Traefik, Gateway API, Contour, Istio, Kong, OpenShift and APISIX without reading them, and does not look at any other ingress controller's own routes. Tunnels are found only by the image names cloudflared, tailscale, ngrok and newt, and only in the cluster. ${REACH_UNSEEN}`],
};
const REACH_TUNNEL_CAVEAT = "A tunnel in this cluster may also publish them.";
const REACH_ROUTE_CAVEAT = "A tunnel or route that Homestead does not read may also publish them.";
// API groups whose routes Homestead counts (it never reads them), in words.
const REACH_ROUTE_GROUP = { "traefik.io": "Traefik IngressRoutes", "traefik.containo.us": "Traefik IngressRoutes",
  "gateway.networking.k8s.io": "Gateway API routes", "projectcontour.io": "Contour HTTPProxies",
  "networking.istio.io": "Istio Gateways", "configuration.konghq.com": "Kong TCP and UDP ingresses",
  "route.openshift.io": "OpenShift Routes", "apisix.apache.org": "APISIX routes" };
// Which reason wins when two groups give the same words (Traefik's two groups).
const REACH_REASON_WEIGHT = { routes: 3, failed: 2, refused: 1 };
// The server's names for what it reads, in words.
const REACH_SOURCE = { deployments: "Deployments", statefulsets: "StatefulSets", daemonsets: "DaemonSets",
  virtualmachines: "VMs", services: "Services", ingresses: "Ingresses", networkpolicies: "Firewall rules",
  discovery: "The list of APIs the cluster serves" };
// The line under a row's name; the Kubernetes kind is its tip.
const REACH_KIND = { Deployment: "App", StatefulSet: "App", DaemonSet: "App on each host", VirtualMachine: "VM" };
const REACH_ORPHAN = { none: "Service, no Deployment, StatefulSet, DaemonSet or VM matches",
  not_known: "Service, app not known", manual: "Service with no selector" };
const REACH_NOT_READ = ["Tailscale Serve and Funnel set up without an Ingress", "any other ingress controller's own routes",
  "pods that no Deployment, StatefulSet, DaemonSet or VM starts"];

// "8080/TCP" shows as 8080; another protocol keeps its name.
const reachPort = port => String(port).replace(/\/TCP$/, "");
const reachNumbers = ports => ports.map(reachPort).join(", ");
// An IPv6 address with a port is written in brackets.
const reachHostPort = (address, port) => `${address.includes(":") ? `[${address}]` : address}:${port}`;
const reachAt = p => p.ports.length ? p.ports.map(port => reachHostPort(p.address, reachPort(port))).join(", ") : p.address;
const reachOnHost = (p, any) => p.ports.length ? `${p.ports.length === 1 ? "Port" : "Ports"} ${reachNumbers(p.ports)} on ${any}` : "";

const reachFunnel = p => p.funnel === "not_known" ? " · Funnel to the internet not known" : "";
// The Tailscale operator serves an Ingress under its own name: a rule's host is not the address.
const reachTailscaleIngress = p => `${p.address || "Address pending"}${p.path}`;

/* Each kind of path: what it says, and the quiet line naming the object
   Homestead read to know it. */
const REACH_PATH = {
  load_balancer: { main: p => p.address ? reachAt(p) : "Address pending", how: p => `Service ${p.via.name} · load balancer address` },
  external_ip: { main: p => reachAt(p), how: p => `Service ${p.via.name} · external address` },
  node_port: { main: p => reachOnHost(p, "every host"), how: p => `Service ${p.via.name} · NodePort` },
  host_port: { main: p => reachOnHost(p, p.address || "its host"), how: p => `${p.via.name} · host port` },
  // The ports an app declares are the known ones; on the host's network it can open any.
  host_network: { main: () => "Any port on its host",
    how: p => `${p.via.name} · host network${p.ports.length ? ` · known ${p.ports.length === 1 ? "port" : "ports"} ${reachNumbers(p.ports)}` : ""}` },
  lan_address: { main: p => `${p.address} on ${p.network}`, how: p => `${p.via.name} · own LAN address` },
  lan_network: { main: p => `On LAN network ${p.network}`, how: p => `${p.via.name} · extra network card` },
  ingress: { main: p => `${p.host === "*" ? "Any host name" : p.host}${p.path}`,
    how: p => `Ingress ${p.via.name} · ${p.address || "address pending"}` },
  tailnet: { main: p => p.address ? reachAt(p) : reachOnHost(p, "a Tailscale address") || "A Tailscale address",
    how: p => `Service ${p.via.name} · Tailscale` },
  tailnet_ingress: { main: reachTailscaleIngress, how: p => `Ingress ${p.via.name} · Tailscale${reachFunnel(p)}` },
  funnel: { main: reachTailscaleIngress, how: p => `Ingress ${p.via.name} · Tailscale Funnel` },
  cluster_address: { main: p => p.address ? `Cluster address ${reachAt(p)}` : "No single cluster address",
    how: p => `Service ${p.via.name}` },
};
const REACH_PATH_OTHER = { main: p => p.host || p.address || p.kind, how: p => `${p.via.kind} ${p.via.name}` };

const REACH_FIREWALL = {
  open: () => "No firewall rule limits inbound traffic",
  unread: () => "Could not be read",
  unmatched: () => "A firewall rule could not be matched",
  limited: f => `Selected by ${plural(f.policies.length, "firewall rule")}`,
  allows_all: () => "A firewall rule allows all inbound traffic",
};
const REACH_NOT_COVERED = { host_network: "Firewall rules do not cover the host network.",
  lan: "Firewall rules do not cover LAN network cards." };

// The groups of apps with a path from outside the cluster.
const REACH_OUTSIDE = ["internet", "lan", "tailnet"];
const reachKey = r => `${r.kind}/${r.namespace}/${r.name}`;
const reachList = words => words.length > 1 ? `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}` : words.join("");
// The server's group, or Not known for a group this page does not know.
const reachGroupOf = r => REACH_GROUPS[r.group] ? r.group : "unknown";
// Every tunnel connector in the cluster, named: "lab/edge-tunnel (cloudflared)".
const reachTunnels = d => (d.connectors || []).map(c => `${c.namespace}/${c.name} (${c.tunnel})`);
const reachTunnelSentence = names => names.length === 1
  ? `Tunnel ${names[0]} runs in this cluster and may publish them.`
  : `Tunnels ${reachList(names)} run in this cluster and may publish them.`;
// The route kinds not read, in words, once each: [{ words, reason, error }].
const reachRouteKinds = d => {
  const seen = new Map();
  for (const n of d.not_read || []) {
    const words = REACH_ROUTE_GROUP[n.group] || n.group;
    // A kind with routes outweighs the same kind not counted under its other group.
    if (!seen.has(words) || (REACH_REASON_WEIGHT[n.reason] || 0) > (REACH_REASON_WEIGHT[seen.get(words).reason] || 0))
      seen.set(words, { words, reason: n.reason, error: n.error || "" });
  }
  return [...seen.values()];
};
// Sources that can hide a path in: everything but the firewall rules.
const reachUnreadPaths = d => (d.unread || []).filter(u => u.source !== "networkpolicies");
// A route kind not read, in full: once in the notice, with the error when there is one.
const REACH_ROUTE_SAID = { routes: w => `${w} exist, and Homestead does not read them.`,
  failed: w => `${w} could not be counted.`, refused: w => `Homestead may not count ${w}.` };
// "Firewall rules could not be read" when they are all that failed: the paths are complete then.
const reachUnreadWords = d => reachUnreadPaths(d).length ? "Some sources could not be read" : "Firewall rules could not be read";

// The tunnel group's line: what was found, the tunnels named once, and what is not seen.
function reachTunnelLine(d) {
  return `Homestead found no path from the LAN to these apps. ${reachTunnelSentence(reachTunnels(d))} ${REACH_UNSEEN}`;
}

/* What makes an app with no path found Not known, each named short for its
   row (the notice says each in full): a source that could not be read, a
   route kind not read, a tunnel. soft is true when the only cause is a
   refused count: that is information, not a warning. */
function reachDoubts(d) {
  const failed = reachUnreadPaths(d).map(u => REACH_SOURCE[u.source] || u.source);
  const kinds = reachRouteKinds(d), tunnels = reachTunnels(d);
  const names = [...failed, ...kinds.map(k => k.words), ...tunnels];
  return { text: reachList(names), soft: !failed.length && !tunnels.length && kinds.every(k => k.reason === "refused") && kinds.length > 0 };
}

/* The rows the page shows: system apps only when asked for (Homestead itself
   always), narrowed by the search on namespace, name, address or host name. */
function reachVisible(d) {
  return (d.apps || []).filter(r => !r.system || r.self || STATE.networkSystem);
}
function reachRows(d) {
  const q = (STATE.q || "").toLowerCase();
  return reachVisible(d).filter(r => !q || [`${r.namespace}/${r.name}`, ...r.paths.flatMap(p => [p.address, p.host])]
    .some(v => String(v || "").toLowerCase().includes(q)));
}

/* The summary's head: how many apps were found reachable. It never says an
   app cannot be reached: some paths are not read at all. With system apps
   hidden it speaks of the apps shown only. */
function reachHead(rows, d) {
  const reachable = rows.filter(r => REACH_OUTSIDE.includes(r.group)).length;
  if (reachable) return `${plural(reachable, "app")} can be reached from outside the cluster.`;
  return (d.apps || []).length > rows.length ? "Homestead found no path from outside the cluster to the apps shown."
    : "Homestead found no path from outside the cluster.";
}

/* The section's line in the Networking list, over the apps shown. It never
   says nothing can be reached after a read that failed, and says "among the
   apps shown" while system apps are hidden. */
function reachLine(d) {
  if (d?.error) return "Could not be read";
  const rows = reachVisible(d), count = test => rows.filter(test).length;
  const reachable = count(r => REACH_OUTSIDE.includes(r.group));
  const unknown = count(r => reachGroupOf(r) === "unknown"), tunnel = count(r => reachGroupOf(r) === "tunnel");
  const said = [reachable && `${reachable} reachable from outside`, unknown && `${unknown} not known`,
    tunnel && `${tunnel} with no path found besides the ${reachTunnels(d).length > 1 ? "tunnels" : "tunnel"}`].filter(Boolean).join(" · ");
  const unread = (d.unread || []).length ? reachUnreadWords(d) : "";
  if (said) return said + (unread ? ` · ${unread.replace(" could not be read", " not read").toLowerCase()}` : "");
  if (unread) return unread;
  return (d.apps || []).length > rows.length ? "No outside path found among the apps shown" : "No outside path found";
}

/* What Overview and the summary point out: an app that answers on every
   host's address or on its host's own, found by chance today. One item per
   app, system apps left out; a stopped app stays, marked. One item when the
   section, or any source that can hide a path, could not be read. */
const REACH_ATTENTION = {
  node_port: [p => `${p.ports.length === 1 ? "port" : "ports"} ${reachNumbers(p.ports)} on every host`,
    "The Service opens this port on every host's address. Check that this is meant."],
  host_port: [p => `${p.ports.length === 1 ? "port" : "ports"} ${reachNumbers(p.ports)} on its host`,
    "The app takes this port on its host's own address. Check that this is meant."],
  host_network: [() => "uses the host's network", "The app can use any port on its host's own addresses, outside the firewall rules."],
};
// The chip a row needing attention carries, by its first such path.
const REACH_CHIP = { node_port: "On every host", host_port: "Host port", host_network: "Host network" };
// A stopped app listens on nothing; only a NodePort still opens on every host.
const reachConcern = r => r.system ? null
  : r.paths.find(x => REACH_ATTENTION[x.kind] && (!r.stopped || x.kind === "node_port")) || null;
function reachAttention(d) {
  if (!d) return [];
  if (d.error) return [{ kind: "reach", section: "reach", what: "Who can reach what could not be read", why: d.error, where: "" }];
  const missed = [...new Set(reachUnreadPaths(d).map(u => REACH_SOURCE[u.source] || u.source))];
  const partial = missed.length ? [{ kind: "reach", section: "reach", what: "Who can reach what could not be read in full",
    why: `${reachList(missed)} could not be read.`, where: "" }] : [];
  return partial.concat((d.apps || []).flatMap(r => {
    const p = reachConcern(r);
    if (!p) return [];
    const [what, why] = REACH_ATTENTION[p.kind];
    // A stopped app's NodePort still opens the port on every host; it stays listed.
    return [{ kind: "reach", section: "reach", what: `${r.namespace}/${r.name} · ${what(p)}${r.stopped ? " (stopped)" : ""}`, why,
      where: `[data-reach="${reachKey(r)}"]` }];
  }));
}

/* A row that needs attention gets a chip and its reason (design.md, a row of
   a resource list). */
function reachFlag(r, d) {
  const p = reachConcern(r);
  if (p) return `${UI.chip(REACH_CHIP[p.kind], "warn")}${UI.reason(esc(REACH_ATTENTION[p.kind][1]), { under: true })}`;
  if (reachGroupOf(r) !== "unknown") return "";
  const doubt = reachDoubts(d);
  return `${UI.chip("Not known", doubt.soft ? "info" : "warn")}${doubt.text ? UI.reason(esc(doubt.text), { under: true }) : ""}`;
}

function reachName(r, d) {
  const what = r.kind === "Service" ? REACH_ORPHAN[r.orphan] || "Service" : REACH_KIND[r.kind] || r.kind;
  return `<div data-reach="${esc(reachKey(r))}"><b>${esc(r.name)}</b>
    <div class="dim small">${esc(r.namespace)} · <span data-tip="${esc(r.kind)}">${esc(what)}</span>${r.self ? " · Homestead itself" : ""}${r.stopped ? " · stopped" : ""}</div>
    ${reachFlag(r, d)}</div>`;
}

function reachPaths(r) {
  if (!r.paths.length) return `<span class="dim">None found</span>`;
  return r.paths.map(p => {
    const said = REACH_PATH[p.kind] || REACH_PATH_OTHER;
    return `<div><span class="mono small">${esc(said.main(p))}</span><div class="dim xs">${esc(said.how(p))}</div></div>`;
  }).join("");
}

function reachFirewall(f) {
  const lines = [`<div>${esc((REACH_FIREWALL[f.state] || REACH_FIREWALL.unmatched)(f))}</div>`];
  if (f.state === "allows_all") {
    // The rules that let everything in come first; the others after.
    const allowing = f.allowing || [], others = f.policies.filter(name => !allowing.includes(name));
    if (allowing.length) lines.push(`<div class="dim xs">${esc(allowing.join(", "))}</div>`);
    if (others.length) lines.push(`<div class="dim xs">${esc(`Also selected by ${others.join(", ")}`)}</div>`);
  } else if (f.state === "limited" && f.policies.length) lines.push(`<div class="dim xs">${esc(f.policies.join(", "))}</div>`);
  for (const gap of f.not_covered || []) lines.push(`<div class="dim xs">${esc(REACH_NOT_COVERED[gap] || "")}</div>`);
  return lines.join("");
}

function reachActions(r) {
  return actionBar([r.kind === "Service"
    ? { label: "Show service", plain: true, run: `networkShow('services',${jsq(`tr[data-svc="${r.namespace}/${r.name}"]`)})` }
    : { label: "Show firewall rules", plain: true, run: "networkTab('firewall')" }], { shown: 1 });
}

/* The one notice above the groups, as a list, each thing said in full once:
   what could not be read, the route kinds not read, and the tunnels when no
   group line names them (rows is what the search leaves: a tunnel group the
   search empties names nothing). A failed read or count is a warning; the
   rest alone is information. */
function reachNotice(d, rows) {
  const unread = d.unread || [], routes = reachRouteKinds(d), tunnels = reachTunnels(d);
  const named = rows.some(r => reachGroupOf(r) === "tunnel");
  const lines = [
    ...unread.map(u => `<li><b>${esc(`${REACH_SOURCE[u.source] || u.source} could not be read.`)}</b> ${esc(u.error)}</li>`),
    ...routes.map(k => `<li>${esc(`${(REACH_ROUTE_SAID[k.reason] || REACH_ROUTE_SAID.failed)(k.words)} ${k.error}`.trim())}</li>`),
    ...(tunnels.length && !named ? [`<li>${esc(reachTunnelSentence(tunnels).replace(/ them\.$/, " apps."))}</li>`] : [])];
  if (!lines.length) return "";
  const broken = routes.some(k => k.reason === "failed");
  const title = unread.length ? (reachUnreadPaths(d).length ? "Some sources could not be read, so this list is incomplete" : reachUnreadWords(d))
    : broken ? "Some routes into apps could not be counted"
    : routes.length ? "Some routes into apps are not read"
    : `${plural(tunnels.length, "tunnel")} in this cluster may publish apps`;
  return UI.callout(unread.length || broken ? "warn" : "info", title, `<ul>${lines.join("")}</ul>`);
}

function reachGroupsHtml(rows, d) {
  return Object.entries(REACH_GROUPS).map(([key, [heading, said]]) => {
    const inGroup = rows.filter(r => reachGroupOf(r) === key);
    if (!inGroup.length) return "";
    const caveat = !["lan", "tailnet"].includes(key) ? "" : reachRouteKinds(d).length ? ` ${REACH_ROUTE_CAVEAT}`
      : reachTunnels(d).length ? ` ${REACH_TUNNEL_CAVEAT}` : "";
    return `<div data-reach-group="${key}">${UI.section(heading(d), `<div class="dim small">${esc(said(d) + caveat)}</div>
      ${UI.table([{ label: "App" }, { label: "Paths in" }, { label: "Firewall" }, { label: "" }],
        inGroup.map(r => [reachName(r, d), reachPaths(r), reachFirewall(r.firewall), reachActions(r)]))}`)}</div>`;
  }).join("");
}

function reachGuide() {
  return UI.guide("Where this comes from", `<p>Homestead reads Services, Ingresses, firewall rules and each app's settings: host ports, the host network and LAN addresses. It changes nothing and sends no request outside the cluster.</p>
    <p>Homestead cannot see the router, so it does not know which ports the router forwards from the internet.</p>
    <p>A load balancer Service normally also opens its ports on every host's address, as a NodePort Service does. For a load balancer, these are listed only when its class is named tailscale.</p>
    <p>A Service or an Ingress of the class named tailscale is shown on the Tailscale network, as is a Service marked tailscale.com/expose. Funnel is read from an Ingress only.</p>
    <p>Tunnels are found by their image's name: cloudflared, tailscale, ngrok and newt. A tunnel scaled to 0 still counts.</p>
    <p>Not read: ${esc(reachList(REACH_NOT_READ))}. Routes of Traefik, Gateway API, Contour, Istio, Kong, OpenShift and APISIX are counted, not read. When one exists or a count fails, apps with no other path are listed under Not known.</p>
    <p>Only Kubernetes NetworkPolicies are read as firewall rules. Cilium and Calico policies are not. Firewall rules filter traffic only when the network plugin enforces them. Homestead has not tested that here.</p>`);
}

function reachSummary(rows, d) {
  const count = group => rows.filter(r => reachGroupOf(r) === group).length;
  const internet = count("internet"), tailnet = count("tailnet"), unknown = count("unknown"), tunnel = count("tunnel");
  return UI.summary({ head: `<b>${esc(reachHead(rows, d))}</b>`, parts: [
    internet ? { text: `${internet} from the internet`, note: true } : null,
    tailnet ? { text: `${tailnet} from the Tailscale network`, note: true } : null,
    unknown ? { text: `${unknown} not known`, tone: reachDoubts(d).soft ? "" : "warn", run: `networkShow('reach',${jsq('[data-reach-group="unknown"]')})` } : null,
    // Information, not a warning: no path from the LAN was found.
    tunnel ? { text: `${tunnel} with no path found besides the ${reachTunnels(d).length > 1 ? "tunnels" : "tunnel"}`,
      run: `networkShow('reach',${jsq('[data-reach-group="tunnel"]')})` } : null,
    (d.unread || []).length ? { text: reachUnreadWords(d), tone: "warn" } : null,
    ...reachAttention(d).filter(item => item.where).map(item => ({ text: item.what, tone: "warn", tip: item.why, run: `networkShow('reach',${jsq(item.where)})` }))] });
}

async function viewReach() {
  const menu = moreMenu([{ label: `${STATE.networkSystem ? "Hide" : "Show"} system apps`, icon: "layers", run: "networkToggleSystem()" }]);
  let d;
  try {
    d = await api("/api/network/exposure");
  } catch (e) {
    STATE.data.exposure = { error: e.message };
    return networkPage("reach", UI.callout("bad", "Who can reach what could not be read", esc(e.message)), { actions: menu });
  }
  STATE.data.exposure = d;
  const rows = reachRows(d);
  networkPage("reach", `${reachNotice(d, rows)}
    ${reachGroupsHtml(rows, d) || `<div class="ui-empty">${esc(STATE.q ? "Nothing matches." : "Homestead found no app.")}</div>`}
    ${reachGuide()}`, { actions: menu, summary: reachSummary(reachVisible(d), d) });
}

window.viewReach = viewReach;
window.reachRows = reachRows;
window.reachHead = reachHead;
window.reachLine = reachLine;
window.reachAttention = reachAttention;
