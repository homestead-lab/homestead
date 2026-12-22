"""Who can reach what (#TBD-exposure-map): the paths from outside the cluster
into each app, worked out from what the Kubernetes API says, and every read
that failed named instead of read as "nothing there".

build() is pure and is tested on plain API-shaped dicts. The fixtures fill in
what a real API server would (a Service's type, protocol, cluster IP and
allocated node ports, a load balancer's status); the shared fake fills in none
of that, so the reader tests set it too."""
import contextlib
import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_exposure as EXP
import homestead_firewall as FIREWALL
import homestead_network_state as STATE
import homestead_routes as ROUTES_MOD
from fakes.kube import Kube


def dep(name, ns="lab", labels=None, kind="Deployment", containers=None, annotations=None, **pod):
    labels = labels or {"app": name}
    meta = {"name": name, "namespace": ns}
    if annotations:
        meta["annotations"] = dict(annotations)
    return {"apiVersion": "apps/v1", "kind": kind, "metadata": meta,
            "spec": {"selector": {"matchLabels": dict(labels)},
                     "template": {"metadata": {"labels": dict(labels)},
                                  "spec": {"containers": containers or [{"name": "c", "image": "example/app:1"}], **pod}}}}


def vm(name, ns="lab", labels=None, networks=(("default", {"pod": {}}),)):
    return {"apiVersion": "kubevirt.io/v1", "kind": "VirtualMachine", "metadata": {"name": name, "namespace": ns},
            "spec": {"template": {"metadata": {"labels": dict(labels or {})},
                                  "spec": {"domain": {"devices": {}},
                                           "networks": [{"name": n, **v} for n, v in networks]}}}}


def svc(name, ns="lab", type="ClusterIP", selector=None, ports=((80, 8080, None),),
        lb=(), external=(), cluster_ip="10.43.0.10", lb_class="", annotations=None):
    """ports: (port, targetPort, nodePort). As the API server answers: a NodePort or
    LoadBalancer Service has a nodePort on every port, ExternalName has no cluster IP."""
    spec = {"type": type}
    if selector is not None:
        spec["selector"] = dict(selector)
    if type != "ExternalName":
        spec["clusterIP"] = cluster_ip
        spec["ports"] = [{"name": f"p{port}", "port": port, "targetPort": target, "protocol": "TCP",
                          **({"nodePort": node} if node else {})} for port, target, node in ports]
    else:
        spec["externalName"] = "db.example.com"
    if external:
        spec["externalIPs"] = list(external)
    if lb_class:
        spec["loadBalancerClass"] = lb_class
    status = {"loadBalancer": {"ingress": [row if isinstance(row, dict) else {"ip": row} for row in lb]} if lb else {}}
    meta = {"name": name, "namespace": ns, **({"annotations": dict(annotations)} if annotations else {})}
    return {"apiVersion": "v1", "kind": "Service", "metadata": meta,
            "spec": spec, "status": status}


def ing(name, host, service, port=80, ns="lab", address="192.0.2.30", path="/", default_backend=False):
    backend = {"service": {"name": service, "port": {"name": port} if isinstance(port, str) else {"number": port}}}
    spec = {"ingressClassName": "traefik"}
    if default_backend:
        spec["defaultBackend"] = backend
    else:
        spec["rules"] = [{"host": host, "http": {"paths": [{"path": path, "pathType": "Prefix", "backend": backend}]}}]
    return {"apiVersion": "networking.k8s.io/v1", "kind": "Ingress", "metadata": {"name": name, "namespace": ns},
            "spec": spec, "status": {"loadBalancer": {"ingress": [{"ip": address}] if address else []}}}


def ts_ing(name, service, annotations=None, address="web.example.ts.net", path="/"):
    """An Ingress of the Tailscale operator's class: no rule host, and a name in its status."""
    ingress = ing(name, None, service, path=path)
    ingress["spec"]["ingressClassName"] = "tailscale"
    del ingress["spec"]["rules"][0]["host"]
    ingress["metadata"]["annotations"] = dict(annotations or {})
    ingress["status"] = {"loadBalancer": {"ingress": [{"hostname": address}] if address else []}}
    return ingress


def pol(name, selector, ns="lab", types=("Ingress",), ingress=None):
    spec = {"podSelector": selector}
    if types is not None:
        spec["policyTypes"] = list(types)
    if ingress is not None:
        spec["ingress"] = ingress
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
            "metadata": {"name": name, "namespace": ns}, "spec": spec}


def objects(**lists):
    return {kind: list(lists.get(kind, [])) for kind in EXP.OBJECT_KINDS}


def run(objs, unread=(), tunnels=None, not_read=()):
    return EXP.build(objs, [{"source": s, "error": "HTTP Error 403: Forbidden"} for s in unread],
                     tunnels=tunnels, not_read=not_read, system_namespaces={"kube-system"}, own=("lab", "homestead"))


def row(answer, name, kind=None):
    found = [r for r in answer["apps"] if r["name"] == name and (kind is None or r["kind"] == kind)]
    assert len(found) == 1, f"{len(found)} rows named {name} ({kind}): {answer['apps']}"
    return found[0]


def kinds(r):
    return [(p["kind"], p["address"], p["ports"]) for p in r["paths"]]


class BuildTest(unittest.TestCase):
    def test_a_load_balancer_service_puts_its_app_on_the_lan(self):
        a = run(objects(deployments=[dep("web")], services=[svc("web", type="LoadBalancer", selector={"app": "web"},
                ports=((8080, 8080, 31080),), lb=("192.0.2.10",))]))
        web = row(a, "web")
        self.assertEqual(web["group"], "lan")
        self.assertEqual(kinds(web), [("load_balancer", "192.0.2.10", ["8080/TCP"])])
        self.assertEqual(web["paths"][0]["via"], {"kind": "Service", "name": "lab/web"})

    def test_a_load_balancer_without_an_address_is_pending_on_the_lan(self):
        a = run(objects(deployments=[dep("web")], services=[svc("web", type="LoadBalancer", selector={"app": "web"},
                ports=((80, 8080, 31080),))]))
        self.assertEqual(kinds(row(a, "web")), [("load_balancer", "", ["80/TCP"])])
        self.assertEqual(row(a, "web")["group"], "lan")

    def test_a_node_port_service_shows_its_port_and_load_balancer_node_ports_are_not_listed(self):
        a = run(objects(deployments=[dep("np"), dep("lb")], services=[
            svc("np", type="NodePort", selector={"app": "np"}, ports=((80, 8080, 30080),)),
            svc("lb", type="LoadBalancer", selector={"app": "lb"}, ports=((80, 8080, 31999),), lb=("192.0.2.11",))]))
        self.assertEqual(kinds(row(a, "np")), [("node_port", "", ["30080/TCP"])])
        self.assertNotIn("node_port", [p["kind"] for p in row(a, "lb")["paths"]])

    def test_external_ips_on_a_cluster_ip_service_are_a_lan_path(self):
        a = run(objects(deployments=[dep("web")], services=[svc("web", selector={"app": "web"}, external=("192.0.2.12",))]))
        self.assertEqual([p["kind"] for p in row(a, "web")["paths"]], ["external_ip"])
        self.assertEqual(row(a, "web")["group"], "lan")

    def test_a_cluster_ip_only_app_has_no_outside_path_when_everything_was_read(self):
        a = run(objects(deployments=[dep("db")], services=[svc("db", selector={"app": "db"}, ports=((5432, 5432, None),))]))
        self.assertEqual(row(a, "db")["group"], "cluster")
        self.assertEqual(kinds(row(a, "db")), [("cluster_address", "10.43.0.10", ["5432/TCP"])])

    def test_a_service_given_without_type_or_protocol_is_a_cluster_ip_on_tcp(self):
        s = svc("db", selector={"app": "db"}, ports=((5432, 5432, None),))
        del s["spec"]["type"]
        del s["spec"]["ports"][0]["protocol"]
        a = run(objects(deployments=[dep("db")], services=[s]))
        self.assertEqual(kinds(row(a, "db")), [("cluster_address", "10.43.0.10", ["5432/TCP"])])

    def test_no_outside_path_and_ingresses_unread_is_not_known(self):
        a = run(objects(deployments=[dep("db")], services=[svc("db", selector={"app": "db"})]), unread=("ingresses",))
        self.assertEqual(row(a, "db")["group"], "unknown")
        self.assertEqual(a["unread"], [{"source": "ingresses", "error": "HTTP Error 403: Forbidden"}])

    def test_no_outside_path_and_services_unread_is_not_known(self):
        a = run(objects(deployments=[dep("db")]), unread=("services",))
        self.assertEqual(row(a, "db")["group"], "unknown")

    def test_an_app_kind_not_read_makes_no_path_apps_not_known(self):
        # A tunnel or a host-network app of the kind not read would be unseen.
        for kind in ("deployments", "statefulsets", "daemonsets", "virtualmachines"):
            with self.subTest(kind=kind):
                a = run(objects(statefulsets=[dep("pg", kind="StatefulSet")], services=[svc("pg", selector={"app": "pg"})]),
                        unread=(kind,))
                self.assertEqual(row(a, "pg", "StatefulSet")["group"], "unknown")

    def test_a_lan_path_stays_lan_when_something_else_was_not_read(self):
        a = run(objects(deployments=[dep("web")], services=[svc("web", type="LoadBalancer", selector={"app": "web"}, lb=("192.0.2.10",))]),
                unread=("ingresses",))
        self.assertEqual(row(a, "web")["group"], "lan")

    def test_a_tunnel_connector_and_no_other_doubt_puts_no_path_apps_in_the_tunnel_group(self):
        tunnel = dep("edge", containers=[{"name": "c", "image": "docker.io/cloudflare/cloudflared:2026.11.0"}])
        a = run(objects(deployments=[tunnel, dep("db"), dep("web")], services=[svc("db", selector={"app": "db"}),
                svc("web", type="LoadBalancer", selector={"app": "web"}, lb=("192.0.2.10",))]))
        self.assertEqual((row(a, "db")["group"], row(a, "edge")["group"], row(a, "web")["group"]), ("tunnel", "tunnel", "lan"))
        self.assertEqual(a["connectors"], [{"namespace": "lab", "name": "edge", "kind": "Deployment", "tunnel": "cloudflared",
                                            "state": "not_read", "routes": 0, "error": ""}])
        self.assertEqual(a["unmatched_routes"], [])

    def test_a_tunnel_and_any_other_doubt_keep_no_path_apps_not_known(self):
        tunnel = dep("edge", containers=[{"name": "c", "image": "cloudflare/cloudflared:1"}])
        objs = objects(deployments=[tunnel, dep("db")], services=[svc("db", selector={"app": "db"})])
        for unread in ("ingresses", "services", "statefulsets", "virtualmachines"):
            with self.subTest(unread=unread):
                self.assertEqual(row(run(objs, unread=(unread,)), "db")["group"], "unknown")

    def test_a_stopped_tunnel_connector_still_counts(self):
        tunnel = dep("edge", containers=[{"name": "c", "image": "cloudflare/cloudflared:1"}])
        tunnel["spec"]["replicas"] = 0
        a = run(objects(deployments=[tunnel, dep("db")], services=[svc("db", selector={"app": "db"})]))
        self.assertEqual((row(a, "db")["group"], row(a, "edge")["stopped"]), ("tunnel", True))

    def test_a_tailscale_container_is_a_connector_too(self):
        ts = dep("ts", kind="StatefulSet", containers=[{"name": "c", "image": "ghcr.io/tailscale/tailscale:v1.80"}])
        a = run(objects(statefulsets=[ts]))
        self.assertEqual([(c["name"], c["kind"], c["tunnel"], c["state"]) for c in a["connectors"]],
                         [("ts", "StatefulSet", "tailscale", "not_read")])

    def test_a_connector_whose_routes_were_read_still_keeps_no_path_apps_out_of_no_outside_path(self):
        # Its routes are what its config says; the running tunnel can carry more.
        tunnel = dep("edge", containers=[{"name": "c", "image": "cloudflare/cloudflared:2026.11.0"}])
        a = run(objects(deployments=[tunnel, dep("db")], services=[svc("db", selector={"app": "db"})]),
                tunnels={("lab", "edge", "Deployment"): {"state": "read", "error": "", "routes": []}})
        self.assertEqual(row(a, "db")["group"], "tunnel")
        self.assertEqual((a["connectors"][0]["state"], a["connectors"][0]["routes"]), ("read", 0))

    def test_connectors_of_one_name_and_two_kinds_keep_their_own_state(self):
        image = [{"name": "c", "image": "cloudflare/cloudflared:1"}]
        a = run(objects(deployments=[dep("edge", containers=image)], daemonsets=[dep("edge", kind="DaemonSet", containers=image)]),
                tunnels={("lab", "edge", "DaemonSet"): {"state": "read", "error": "", "routes": [{}]}})
        self.assertEqual([(c["kind"], c["state"], c["routes"]) for c in a["connectors"]],
                         [("DaemonSet", "read", 1), ("Deployment", "not_read", 0)])

    def test_no_cluster_read_at_all_and_no_connector_is_an_empty_answer(self):
        self.assertEqual(run(objects()), {"apps": [], "unread": [], "not_read": [], "connectors": [], "unmatched_routes": []})

    def test_host_port_and_host_network_are_lan_paths(self):
        hp = dep("hp", containers=[{"name": "c", "image": "i", "ports": [{"containerPort": 8080, "hostPort": 18080}]}])
        hn = dep("hn", containers=[{"name": "c", "image": "i", "ports": [{"containerPort": 8123}]}], hostNetwork=True)
        a = run(objects(deployments=[hp, hn]))
        self.assertEqual(kinds(row(a, "hp")), [("host_port", "", ["18080/TCP"])])
        self.assertEqual(kinds(row(a, "hn")), [("host_network", "", ["8123/TCP"])])
        self.assertEqual((row(a, "hp")["group"], row(a, "hn")["group"]), ("lan", "lan"))

    def test_the_host_network_with_no_declared_port_is_still_a_path(self):
        a = run(objects(daemonsets=[dep("agent", kind="DaemonSet", hostNetwork=True)]))
        self.assertEqual(kinds(row(a, "agent")), [("host_network", "", [])])

    def test_homesteads_lan_address_is_one_lan_path_not_two(self):
        lan = {"network": "lab/vlan20", "address": "192.0.2.70", "prefix": 24, "gateway": ""}
        d = dep("cam", annotations={"homestead.io/lan": json.dumps(lan)})
        d["spec"]["template"]["metadata"]["annotations"] = {"k8s.v1.cni.cncf.io/networks": "lab/cam-lan"}
        a = run(objects(deployments=[d]))
        self.assertEqual([(p["kind"], p["address"], p["network"]) for p in row(a, "cam")["paths"]],
                         [("lan_address", "192.0.2.70", "lab/vlan20")])

    def test_an_extra_network_card_is_named_in_either_annotation_form(self):
        listed = dep("cam")
        listed["spec"]["template"]["metadata"]["annotations"] = {
            "k8s.v1.cni.cncf.io/networks": json.dumps([{"name": "cam-lan", "namespace": "lab", "interface": "lan0"}])}
        plain = dep("nvr")
        plain["spec"]["template"]["metadata"]["annotations"] = {"k8s.v1.cni.cncf.io/networks": "vlan30@eth1, other/vlan40"}
        a = run(objects(deployments=[listed, plain]))
        self.assertEqual([(p["kind"], p["network"]) for p in row(a, "cam")["paths"]], [("lan_network", "lab/cam-lan")])
        self.assertEqual([(p["kind"], p["network"]) for p in row(a, "nvr")["paths"]],
                         [("lan_network", "lab/vlan30"), ("lan_network", "other/vlan40")])
        self.assertEqual(row(a, "nvr")["group"], "lan")

    def test_a_vm_lan_network_and_its_services_are_matched_by_its_stable_label(self):
        v = vm("guest", networks=(("default", {"pod": {}}), ("lan", {"multus": {"networkName": "lab/vlan20"}})))
        a = run(objects(virtualmachines=[v], services=[svc("guest-ssh", type="LoadBalancer",
                selector={"vm.kubevirt.io/name": "guest"}, ports=((22, 22, 32022),), lb=("192.0.2.13",))]))
        g = row(a, "guest", "VirtualMachine")
        self.assertEqual(sorted(p["kind"] for p in g["paths"]), ["lan_network", "load_balancer"])

    def test_statefulsets_and_daemonsets_are_apps_too(self):
        a = run(objects(statefulsets=[dep("pg", kind="StatefulSet")], daemonsets=[dep("agent", kind="DaemonSet")],
                services=[svc("pg", type="LoadBalancer", selector={"app": "pg"}, lb=("192.0.2.14",))]))
        self.assertEqual(row(a, "pg", "StatefulSet")["group"], "lan")
        self.assertEqual(row(a, "agent", "DaemonSet")["group"], "cluster")

    def test_a_service_selects_only_apps_in_its_own_namespace(self):
        a = run(objects(deployments=[dep("web"), dep("web", ns="apps")],
                services=[svc("web", type="LoadBalancer", selector={"app": "web"}, lb=("192.0.2.10",))]))
        groups = {(r["namespace"], r["kind"]): r["group"] for r in a["apps"] if r["name"] == "web"}
        self.assertEqual(groups, {("lab", "Deployment"): "lan", ("apps", "Deployment"): "cluster"})

    def test_an_ingress_puts_its_backend_app_on_the_lan_never_the_internet(self):
        a = run(objects(deployments=[dep("web")], services=[svc("web", selector={"app": "web"})],
                ingresses=[ing("web", "web.example.com", "web")]))
        paths = row(a, "web")["paths"]
        ingress = [p for p in paths if p["kind"] == "ingress"][0]
        self.assertEqual((ingress["reach"], ingress["host"], ingress["path"], ingress["address"]),
                         ("lan", "web.example.com", "/", "192.0.2.30"))
        self.assertEqual(ingress["via"], {"kind": "Ingress", "name": "lab/web"})
        self.assertEqual(row(a, "web")["group"], "lan")

    def test_an_ingress_default_backend_and_a_named_port_still_match(self):
        a = run(objects(deployments=[dep("web")], services=[svc("web", selector={"app": "web"})],
                ingresses=[ing("web", "", "web", port="http", default_backend=True)]))
        self.assertEqual([p["host"] for p in row(a, "web")["paths"] if p["kind"] == "ingress"], ["*"])

    def test_an_ingress_to_a_missing_service_makes_no_row(self):
        a = run(objects(ingresses=[ing("old", "old.example.com", "gone")]))
        self.assertEqual(a["apps"], [])

    def test_a_service_matching_no_read_app_gets_its_own_row(self):
        a = run(objects(services=[svc("printer", type="LoadBalancer", selector={"app": "gone"}, lb=("192.0.2.15",)),
                                  svc("ext", type="ExternalName")]))
        r = row(a, "printer", "Service")
        self.assertEqual((r["group"], r["orphan"]), ("lan", "none"))
        self.assertEqual([x["name"] for x in a["apps"] if x["name"] == "ext"], [])

    def test_a_service_with_no_selector_gets_its_own_row(self):
        a = run(objects(services=[svc("nas", type="LoadBalancer", lb=("192.0.2.17",))]))
        # Its endpoints are set by hand (or by something Homestead does not read): not "no app".
        self.assertEqual((row(a, "nas", "Service")["orphan"], row(a, "nas", "Service")["group"]), ("manual", "lan"))

    def test_an_ingress_to_a_service_with_no_app_lands_on_that_service_row(self):
        a = run(objects(services=[svc("nas", selector={"app": "gone"})], ingresses=[ing("nas", "nas.example.com", "nas")]))
        self.assertEqual(sorted(p["kind"] for p in row(a, "nas", "Service")["paths"]), ["cluster_address", "ingress"])

    def test_an_unread_app_kind_turns_service_rows_into_app_not_known(self):
        a = run(objects(services=[svc("pg", type="LoadBalancer", selector={"app": "pg"}, lb=("192.0.2.14",))]), unread=("statefulsets",))
        self.assertEqual(row(a, "pg", "Service")["orphan"], "not_known")

    def test_app_rows_have_no_orphan_mark(self):
        self.assertEqual(row(run(objects(deployments=[dep("web")])), "web")["orphan"], "")

    def test_system_rows_are_marked_and_homestead_itself_is_not(self):
        a = run(objects(deployments=[dep("traefik", ns="kube-system"), dep("homestead")]))
        self.assertEqual((row(a, "traefik")["system"], row(a, "homestead")["system"], row(a, "homestead")["self"]), (True, False, True))
        self.assertEqual(row(a, "traefik")["self"], False)

    def test_rows_come_in_group_order_then_namespace_and_name(self):
        a = run(objects(deployments=[dep("b"), dep("a"), dep("c", ns="apps")],
                services=[svc("b", type="LoadBalancer", selector={"app": "b"}, lb=("192.0.2.16",))]))
        self.assertEqual([(x["group"], x["namespace"], x["name"]) for x in a["apps"]],
                         [("lan", "lab", "b"), ("cluster", "apps", "c"), ("cluster", "lab", "a")])

    def test_a_row_carries_only_the_answer_fields(self):
        r = row(run(objects(deployments=[dep("web")])), "web")
        self.assertEqual(sorted(r), ["firewall", "group", "kind", "name", "namespace", "orphan", "paths", "self", "stopped", "system"])

    def test_every_path_has_the_same_fields(self):
        v = vm("guest", networks=(("lan", {"multus": {"networkName": "lab/vlan20"}}),))
        a = run(objects(deployments=[dep("web"), dep("hn", hostNetwork=True)], virtualmachines=[v],
                services=[svc("web", type="NodePort", selector={"app": "web"}, ports=((80, 80, 30080),))],
                ingresses=[ing("web", "web.example.com", "web")]))
        for r in a["apps"]:
            for p in r["paths"]:
                with self.subTest(row=r["name"], kind=p["kind"]):
                    self.assertEqual(sorted(p), ["address", "funnel", "host", "kind", "network", "path", "ports", "reach", "signin", "via"])
                    self.assertEqual(p["reach"], EXP.REACH[p["kind"]])

    def test_group_for_puts_internet_first_then_lan_then_the_tailnet_then_doubt_then_the_tunnel(self):
        self.assertEqual(EXP.group_for([{"reach": "lan"}, {"reach": "internet"}], True, True), "internet")
        self.assertEqual(EXP.group_for([{"reach": "cluster"}, {"reach": "lan"}], True, True), "lan")
        self.assertEqual(EXP.group_for([{"reach": "tailnet"}, {"reach": "lan"}], True, True), "lan")
        self.assertEqual(EXP.group_for([{"reach": "cluster"}, {"reach": "tailnet"}], True, True), "tailnet")
        self.assertEqual(EXP.group_for([{"reach": "cluster"}], True, True), "unknown")
        self.assertEqual(EXP.group_for([{"reach": "cluster"}], False, True), "tunnel")
        self.assertEqual(EXP.group_for([], False, False), "cluster")
        self.assertEqual(EXP.GROUPS, ("internet", "lan", "tailnet", "unknown", "tunnel", "cluster"))


class TailscaleTest(unittest.TestCase):
    """The Tailscale operator's documented markings: load balancer class
    tailscale, Ingress class tailscale, and the tailscale.com/ annotations."""
    # What the operator writes to a Service's status: the name, then the same proxy's address.
    STATUS = ({"hostname": "web.example.ts.net"}, {"ip": "198.51.100.5"})

    def web(self, *services, ingresses=(), **more):
        return row(run(objects(deployments=[dep("web")], services=services, ingresses=ingresses), **more), "web")

    def said(self, r):
        return [(p["kind"], p["reach"], p["address"], p["funnel"]) for p in r["paths"]]

    def lb(self, ports=((80, 8080, None),), **more):
        """With no node port on any port: allocateLoadBalancerNodePorts is false."""
        service = svc("web", type="LoadBalancer", selector={"app": "web"}, ports=ports, **more)
        if not any(node for _, _, node in ports):
            service["spec"]["allocateLoadBalancerNodePorts"] = False
        return service

    def test_a_tailscale_load_balancer_with_a_node_port_is_on_the_lan_with_both_paths(self):
        r = self.web(self.lb(ports=((80, 8080, 31080),), lb=self.STATUS, lb_class="tailscale"))
        self.assertEqual(r["group"], "lan")
        self.assertEqual(kinds(r), [("node_port", "", ["31080/TCP"]), ("tailnet", "web.example.ts.net", ["80/TCP"])])
        self.assertEqual([p["via"] for p in r["paths"]], [{"kind": "Service", "name": "lab/web"}] * 2)

    def test_only_the_ports_that_have_a_node_port_are_listed_on_every_host(self):
        r = self.web(self.lb(ports=((80, 8080, None), (443, 8443, 31443), (9000, 9000, None)), lb=self.STATUS, lb_class="tailscale"))
        self.assertEqual((r["group"], kinds(r)), ("lan", [("node_port", "", ["31443/TCP"]),
                                                          ("tailnet", "web.example.ts.net", ["80/TCP", "443/TCP", "9000/TCP"])]))

    def test_a_tailscale_load_balancer_without_node_ports_is_one_tailnet_path(self):
        r = self.web(self.lb(lb=self.STATUS, lb_class="tailscale"))
        self.assertEqual(r["group"], "tailnet")
        self.assertEqual(self.said(r), [("tailnet", "tailnet", "web.example.ts.net", "")])
        self.assertEqual((r["paths"][0]["ports"], r["paths"][0]["via"]), (["80/TCP"], {"kind": "Service", "name": "lab/web"}))

    def test_a_tailscale_load_balancer_with_no_address_yet_is_still_on_the_tailnet(self):
        r = self.web(self.lb(lb_class="tailscale"))
        self.assertEqual((r["group"], self.said(r)), ("tailnet", [("tailnet", "tailnet", "", "")]))

    def test_any_other_load_balancer_class_stays_on_the_lan(self):
        for name in ("", "kube-vip.io/kube-vip-class", "example.com/tailscale", "Tailscale"):
            with self.subTest(lb_class=name):
                r = self.web(self.lb(ports=((80, 8080, 31080),), lb=("192.0.2.10",), lb_class=name))
                self.assertEqual((r["group"], self.said(r)), ("lan", [("load_balancer", "lan", "192.0.2.10", "")]))

    def test_the_expose_annotation_puts_a_service_of_any_type_on_the_tailnet_too(self):
        expose = {"tailscale.com/expose": "true"}
        r = self.web(svc("web", selector={"app": "web"}, annotations=expose))
        self.assertEqual((r["group"], self.said(r)), ("tailnet", [("tailnet", "tailnet", "", "")]))
        r = self.web(self.lb(lb=("192.0.2.10",), annotations=expose))
        self.assertEqual((r["group"], [p["kind"] for p in r["paths"]]), ("lan", ["load_balancer", "tailnet"]))
        r = self.web(self.lb(lb=self.STATUS, lb_class="tailscale", annotations=expose))
        self.assertEqual(self.said(r), [("tailnet", "tailnet", "web.example.ts.net", "")])

    def test_an_expose_annotation_that_is_not_true_or_on_a_headless_service_is_no_path(self):
        for value, ip in (("false", "10.43.0.10"), ("yes", "10.43.0.10"), ("true", "None")):
            with self.subTest(value=value, ip=ip):
                r = self.web(svc("web", selector={"app": "web"}, cluster_ip=ip, annotations={"tailscale.com/expose": value}))
                self.assertEqual((r["group"], [p["kind"] for p in r["paths"]]), ("cluster", ["cluster_address"]))

    def test_the_external_address_of_a_tailscale_service_is_still_a_lan_path(self):
        r = self.web(self.lb(lb=self.STATUS, lb_class="tailscale", external=("192.0.2.12",)))
        self.assertEqual((r["group"], [p["kind"] for p in r["paths"]]), ("lan", ["external_ip", "tailnet"]))

    def test_a_tailscale_ingress_is_a_tailnet_path(self):
        for annotations in ({}, {"tailscale.com/funnel": "false"}, {"tailscale.com/proxy-group": "edge"}):
            with self.subTest(annotations=annotations):
                r = self.web(svc("web", selector={"app": "web"}), ingresses=[ts_ing("web", "web", annotations)])
                self.assertEqual(r["group"], "tailnet")
                self.assertEqual(self.said(r)[0], ("tailnet_ingress", "tailnet", "web.example.ts.net", ""))
                self.assertEqual(r["paths"][0]["via"], {"kind": "Ingress", "name": "lab/web"})

    def test_a_tailscale_ingress_with_funnel_is_an_internet_path(self):
        r = self.web(svc("web", selector={"app": "web"}), ingresses=[ts_ing("web", "web", {"tailscale.com/funnel": "true"})])
        self.assertEqual((r["group"], self.said(r)[0]), ("internet", ("funnel", "internet", "web.example.ts.net", "")))

    def test_funnel_that_cannot_be_read_from_the_ingress_is_not_known(self):
        for annotations in ({"tailscale.com/funnel": "true", "tailscale.com/proxy-group": "edge"}, {"tailscale.com/funnel": "on"}):
            with self.subTest(annotations=annotations):
                r = self.web(svc("web", selector={"app": "web"}), ingresses=[ts_ing("web", "web", annotations)])
                self.assertEqual((r["group"], self.said(r)[0]),
                                 ("tailnet", ("tailnet_ingress", "tailnet", "web.example.ts.net", "not_known")))

    def test_the_funnel_annotation_counts_only_on_an_ingress_of_the_tailscale_class(self):
        other = ing("web", "web.example.com", "web")
        other["metadata"]["annotations"] = {"tailscale.com/funnel": "true"}
        r = self.web(svc("web", selector={"app": "web"}), ingresses=[other])
        self.assertEqual((r["group"], self.said(r)[0]), ("lan", ("ingress", "lan", "192.0.2.30", "")))
        r = self.web(self.lb(lb=self.STATUS, lb_class="tailscale", annotations={"tailscale.com/funnel": "true"}))
        self.assertEqual((r["group"], self.said(r)), ("tailnet", [("tailnet", "tailnet", "web.example.ts.net", "")]))

    def test_a_default_backend_of_a_tailscale_ingress_counts(self):
        ingress = ts_ing("web", "web", {"tailscale.com/funnel": "true"})
        ingress["spec"]["defaultBackend"] = ingress["spec"].pop("rules")[0]["http"]["paths"][0]["backend"]
        r = self.web(svc("web", selector={"app": "web"}), ingresses=[ingress])
        self.assertEqual((r["group"], r["paths"][0]["kind"]), ("internet", "funnel"))

    def test_an_app_with_mixed_paths_is_in_the_group_of_its_farthest_and_lists_them_all(self):
        tailnet, lan = self.lb(lb=self.STATUS, lb_class="tailscale"), svc("lan", type="NodePort", selector={"app": "web"},
                                                                         ports=((80, 8080, 30080),))
        r = self.web(tailnet, lan)
        self.assertEqual((r["group"], [p["kind"] for p in r["paths"]]), ("lan", ["node_port", "tailnet"]))
        r = self.web(tailnet, lan, ingresses=[ts_ing("web", "web", {"tailscale.com/funnel": "true"})])
        self.assertEqual((r["group"], [p["kind"] for p in r["paths"]]), ("internet", ["funnel", "node_port", "tailnet"]))

    def test_a_tailnet_path_stays_when_something_else_was_not_read(self):
        r = self.web(self.lb(lb=self.STATUS, lb_class="tailscale"), unread=("ingresses",))
        self.assertEqual(r["group"], "tailnet")


class RouteKindsAndTunnelsTest(unittest.TestCase):
    """What Homestead does not read must not read as "no path"."""

    def test_a_tunnel_is_found_by_its_image_name_from_any_registry(self):
        images = {"cf": "ghcr.io/example/cloudflared:2025.1", "cf2": "registry.example.com:5000/mirror/cloudflared@sha256:00",
                  "ts": "tailscale/tailscale:v1.80", "ng": "ngrok/ngrok:3", "nw": "docker.io/fosrl/newt:1.2",
                  "plain": "example/cloudflare-ddns:1", "web": "example/app:1", "cf3": "example/cloudflared-arm64:1",
                  "exp": "example/tailscale-exporter:1", "exp2": "example/cloudflared-exporter:2", "other": "example/my-ngrok:1"}
        deps = [dep(name, containers=[{"name": "c", "image": image}]) for name, image in images.items()]
        a = run(objects(deployments=deps))
        self.assertEqual({c["name"]: c["tunnel"] for c in a["connectors"]},
                         {"cf": "cloudflared", "cf2": "cloudflared", "cf3": "cloudflared", "ts": "tailscale", "ng": "ngrok",
                          "nw": "newt"})

    def test_a_tunnel_in_an_init_container_counts(self):
        d = dep("edge")
        d["spec"]["template"]["spec"]["initContainers"] = [{"name": "t", "image": "cloudflare/cloudflared:1", "restartPolicy": "Always"}]
        self.assertEqual([c["name"] for c in run(objects(deployments=[d]))["connectors"]], ["edge"])


class ServiceRowAndStoppedTest(unittest.TestCase):
    def test_a_selector_that_matches_nothing_read_is_none_and_no_selector_is_manual(self):
        a = run(objects(services=[svc("old", selector={"app": "gone"}), svc("nas")]))
        self.assertEqual((row(a, "old", "Service")["orphan"], row(a, "nas", "Service")["orphan"]), ("none", "manual"))

    def test_the_api_servers_own_service_is_a_system_row(self):
        a = run(objects(services=[svc("kubernetes", ns="default", ports=((443, 6443, None),))]))
        self.assertEqual((row(a, "kubernetes", "Service")["orphan"], row(a, "kubernetes", "Service")["system"]), ("manual", True))

    def test_no_selector_stays_manual_when_an_app_kind_was_not_read(self):
        a = run(objects(services=[svc("nas"), svc("pg", selector={"app": "pg"})]), unread=("statefulsets",))
        self.assertEqual((row(a, "nas", "Service")["orphan"], row(a, "pg", "Service")["orphan"]), ("manual", "not_known"))

    def test_an_app_scaled_to_zero_or_a_stopped_vm_is_marked_stopped(self):
        zero = dep("zero", hostNetwork=True)
        zero["spec"]["replicas"] = 0
        sts = dep("pg", kind="StatefulSet")
        sts["spec"]["replicas"] = 0
        off, halted, on = vm("off"), vm("halted"), vm("on")
        off["spec"]["running"] = False
        halted["spec"]["runStrategy"] = "Halted"
        on["spec"]["running"] = True
        a = run(objects(deployments=[zero, dep("up")], statefulsets=[sts], daemonsets=[dep("agent", kind="DaemonSet")],
                        virtualmachines=[off, halted, on]))
        self.assertEqual({r["name"]: r["stopped"] for r in a["apps"]},
                         {"zero": True, "up": False, "pg": True, "agent": False, "off": True, "halted": True, "on": False})
        # Still listed with its paths: it answers again when it starts.
        self.assertEqual(row(a, "zero")["group"], "lan")


class AnswerShapeTest(unittest.TestCase):
    """The demo's answer (web/js/demo-network.js) is checked against the same
    sheet by tests/exposure-demo-shape.test.js, so the two cannot drift apart."""

    def test_the_answer_matches_the_shape_sheet(self):
        sheet = json.loads((Path(__file__).resolve().parent / "fixtures" / "exposure-answer-shape.json").read_text())
        tunnel = dep("edge", containers=[{"name": "c", "image": "cloudflare/cloudflared:1"}])
        v = vm("guest", networks=(("lan", {"multus": {"networkName": "lab/vlan20"}}),))
        a = run(objects(deployments=[dep("web"), dep("hn", hostNetwork=True), tunnel], virtualmachines=[v],
                        services=[svc("web", type="NodePort", selector={"app": "web"}, ports=((80, 80, 30080),)),
                                  svc("tail", type="LoadBalancer", selector={"app": "web"}, lb_class="tailscale"),
                                  svc("old", selector={"app": "gone"})],
                        ingresses=[ing("web", "web.example.com", "web"), ts_ing("pub", "web", {"tailscale.com/funnel": "true"})],
                        networkpolicies=[pol("fw", {"matchLabels": {"app": "web"}})]),
                unread=("ingresses",), not_read=[{"group": "traefik.io", "reason": "routes", "error": ""}])
        self.assertEqual(sorted(a), sorted(sheet["answer"]))
        for r in a["apps"]:
            self.assertEqual(sorted(r), sorted(sheet["app"]))
            self.assertEqual(sorted(r["firewall"]), sorted(sheet["firewall"]))
            self.assertIn(r["group"], sheet["values"]["group"])
            self.assertIn(r["orphan"], sheet["values"]["orphan"])
            self.assertIn(r["firewall"]["state"], sheet["values"]["firewall.state"])
            for p in r["paths"]:
                self.assertEqual(sorted(p), sorted(sheet["path"]))
                self.assertEqual(sorted(p["via"]), sorted(sheet["via"]))
                self.assertIn(p["funnel"], sheet["values"]["path.funnel"])
        for c in a["connectors"]:
            self.assertEqual(sorted(c), sorted(sheet["connector"]))
            self.assertIn(c["kind"], sheet["values"]["connector.kind"])
        for u in a["unread"]:
            self.assertEqual(sorted(u), sorted(sheet["unread"]))
            self.assertIn(u["source"], sheet["values"]["unread.source"])
        for n in a["not_read"]:
            self.assertEqual(sorted(n), sorted(sheet["not_read"]))
            self.assertIn(n["reason"], sheet["values"]["not_read.reason"])
            self.assertIn(n["group"], sheet["values"]["not_read.group"])
        self.assertEqual(sorted(sheet["values"]["path.kind"]), sorted(EXP.REACH))
        self.assertEqual(sheet["values"]["group"], list(EXP.GROUPS))

    def test_the_sheets_value_sets_are_the_modules(self):
        sheet = json.loads((Path(__file__).resolve().parent / "fixtures" / "exposure-answer-shape.json").read_text())
        self.assertEqual(sorted(sheet["values"]["firewall.state"]), sorted(EXP.FIREWALL_STATES))
        self.assertEqual(sorted(sheet["values"]["orphan"]), sorted(EXP.ORPHANS))
        self.assertEqual(sorted(sheet["values"]["path.funnel"]), sorted(EXP.FUNNEL))
        self.assertEqual(sorted(sheet["values"]["connector.tunnel"]), sorted(EXP.TUNNEL_NAMES))
        self.assertEqual(sorted(sheet["values"]["connector.state"]), sorted(EXP.CONNECTOR_STATES))
        self.assertEqual(sorted(sheet["values"]["connector.kind"]), sorted(EXP.CONNECTOR_KINDS))
        self.assertEqual(sorted(sheet["values"]["not_read.reason"]), sorted(EXP.NOT_READ_REASONS))
        self.assertEqual(sorted(sheet["values"]["not_read.group"]), sorted(EXP.ROUTE_GROUPS))
        self.assertEqual(sorted(sheet["values"]["unread.source"]), sorted(EXP.UNREAD_SOURCES))

    def test_every_tunnel_group_answer_matches_the_sheet(self):
        sheet = json.loads((Path(__file__).resolve().parent / "fixtures" / "exposure-answer-shape.json").read_text())
        tunnel = dep("edge", kind="DaemonSet", containers=[{"name": "c", "image": "cloudflare/cloudflared:1"}])
        a = run(objects(daemonsets=[tunnel], deployments=[dep("db")]), unread=("networkpolicies",))
        self.assertEqual({r["group"] for r in a["apps"]}, {"tunnel"})
        self.assertIn("tunnel", sheet["values"]["group"])
        self.assertEqual([c["kind"] for c in a["connectors"]], ["DaemonSet"])


class FirewallTest(unittest.TestCase):
    def test_a_policy_selecting_the_app_that_restricts_inbound_limits_it(self):
        a = run(objects(deployments=[dep("web")], networkpolicies=[pol("fw-web", {"matchLabels": {"app": "web"}})]))
        self.assertEqual(row(a, "web")["firewall"], {"state": "limited", "policies": ["lab/fw-web"], "allowing": [], "not_covered": []})

    def test_an_empty_selector_selects_every_app_in_its_namespace_only(self):
        a = run(objects(deployments=[dep("web"), dep("db", ns="apps")], networkpolicies=[pol("deny", {})]))
        self.assertEqual((row(a, "web")["firewall"]["state"], row(a, "db")["firewall"]["state"]), ("limited", "open"))

    def test_an_outbound_only_policy_does_not_limit_inbound(self):
        a = run(objects(deployments=[dep("web")], networkpolicies=[pol("out", {"matchLabels": {"app": "web"}}, types=("Egress",))]))
        self.assertEqual(row(a, "web")["firewall"]["state"], "open")

    def test_policy_types_absent_counts_ingress_rules(self):
        p = pol("old", {"matchLabels": {"app": "web"}}, types=None, ingress=[{"from": [{"ipBlock": {"cidr": "192.0.2.0/24"}}]}])
        self.assertEqual(row(run(objects(deployments=[dep("web")], networkpolicies=[p])), "web")["firewall"]["state"], "limited")

    def test_policies_unread_is_said_on_every_row_and_moves_no_group(self):
        a = run(objects(deployments=[dep("db")], services=[svc("db", selector={"app": "db"})]), unread=("networkpolicies",))
        self.assertEqual((row(a, "db")["firewall"]["state"], row(a, "db")["group"]), ("unread", "cluster"))
        # Firewall rules hide no path: with a tunnel they leave it the only doubt.
        tunnel = dep("edge", containers=[{"name": "c", "image": "cloudflare/cloudflared:1"}])
        a = run(objects(deployments=[tunnel, dep("db")]), unread=("networkpolicies",))
        self.assertEqual(row(a, "db")["group"], "tunnel")

    def test_the_host_network_and_lan_cards_are_outside_every_firewall_rule(self):
        hp = dep("hp", containers=[{"name": "c", "image": "i", "ports": [{"containerPort": 8080, "hostPort": 18080}]}])
        hn = dep("hn", hostNetwork=True)
        cam = dep("cam", annotations={"homestead.io/lan": json.dumps({"network": "lab/vlan20", "address": "192.0.2.70", "prefix": 24, "gateway": ""})})
        guest = vm("guest", networks=(("lan", {"multus": {"networkName": "lab/vlan20"}}),))
        a = run(objects(deployments=[hp, hn, cam], virtualmachines=[guest], networkpolicies=[pol("deny", {})]))
        self.assertEqual({r["name"]: r["firewall"]["not_covered"] for r in a["apps"]},
                         {"hp": [], "hn": ["host_network"], "cam": ["lan"], "guest": ["lan"]})

    def test_a_selector_homestead_cannot_read_is_unmatched_not_open(self):
        p = pol("odd", {"matchExpressions": [{"key": "app", "operator": "Gt", "values": ["1"]}]})
        self.assertEqual(row(run(objects(deployments=[dep("web")], networkpolicies=[p])), "web")["firewall"]["state"], "unmatched")

    def test_a_limiting_policy_wins_over_one_that_could_not_be_matched(self):
        odd = pol("odd", {"matchExpressions": [{"key": "app", "operator": "Gt", "values": ["1"]}]})
        a = run(objects(deployments=[dep("web")], networkpolicies=[odd, pol("fw-web", {"matchLabels": {"app": "web"}})]))
        self.assertEqual(row(a, "web")["firewall"], {"state": "limited", "policies": ["lab/fw-web"], "allowing": [], "not_covered": []})

    def test_policies_are_named_in_order(self):
        a = run(objects(deployments=[dep("web")], networkpolicies=[pol("b", {}), pol("a", {"matchLabels": {"app": "web"}})]))
        self.assertEqual(row(a, "web")["firewall"]["policies"], ["lab/a", "lab/b"])

    def test_a_vm_is_selected_by_its_stable_label(self):
        a = run(objects(virtualmachines=[vm("guest")],
                        networkpolicies=[pol("fw-guest", {"matchLabels": {"vm.kubevirt.io/name": "guest"}})]))
        self.assertEqual(row(a, "guest")["firewall"]["state"], "limited")

    def test_a_policy_that_allows_every_inbound_connection_does_not_limit(self):
        everything = pol("all", {}, ingress=[{}])
        a = run(objects(deployments=[dep("web")], networkpolicies=[everything]))
        self.assertEqual(row(a, "web")["firewall"], {"state": "allows_all", "policies": ["lab/all"], "allowing": ["lab/all"], "not_covered": []})

    def test_an_address_block_of_the_whole_internet_allows_all_unless_it_has_exceptions(self):
        for cidr in ("0.0.0.0/0", "::/0"):
            with self.subTest(cidr=cidr):
                p = pol("wide", {}, ingress=[{"from": [{"ipBlock": {"cidr": cidr}}]}])
                self.assertEqual(row(run(objects(deployments=[dep("web")], networkpolicies=[p])), "web")["firewall"]["state"],
                                 "allows_all")
        cut = pol("cut", {}, ingress=[{"from": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": ["192.0.2.0/24"]}}]}])
        ports = pol("ports", {}, ingress=[{"ports": [{"port": 443, "protocol": "TCP"}]}])
        a = run(objects(deployments=[dep("web"), dep("db", ns="apps")], networkpolicies=[cut, ports]))
        self.assertEqual(row(a, "web")["firewall"]["state"], "limited")

    def test_one_policy_that_allows_everything_outweighs_one_that_limits(self):
        a = run(objects(deployments=[dep("web")], networkpolicies=[pol("all", {}, ingress=[{}]),
                                                                    pol("fw-web", {"matchLabels": {"app": "web"}})]))
        self.assertEqual(row(a, "web")["firewall"], {"state": "allows_all", "policies": ["lab/all", "lab/fw-web"], "allowing": ["lab/all"], "not_covered": []})

    def test_a_service_with_no_selector_gets_no_verdict_about_pods(self):
        nas = svc("nas", type="LoadBalancer", lb=("192.0.2.17",))
        deny = run(objects(services=[nas], networkpolicies=[pol("deny", {})]))
        self.assertEqual(row(deny, "nas", "Service")["firewall"], {"state": "unmatched", "policies": [], "allowing": [],
                                                                    "not_covered": []})
        everything = run(objects(services=[nas], networkpolicies=[pol("all", {}, ingress=[{}])]))
        self.assertEqual(row(everything, "nas", "Service")["firewall"]["state"], "unmatched")
        self.assertEqual(row(run(objects(services=[nas])), "nas", "Service")["firewall"]["state"], "open")

    def test_the_rules_that_allow_everything_are_named(self):
        a = run(objects(deployments=[dep("web")], networkpolicies=[pol("fw-web", {"matchLabels": {"app": "web"}}),
                                                                    pol("all", {}, ingress=[{}])]))
        self.assertEqual(row(a, "web")["firewall"]["allowing"], ["lab/all"])

    def test_a_service_row_is_limited_only_by_a_policy_its_selector_proves(self):
        lan = svc("printer", type="LoadBalancer", selector={"app": "gone"}, lb=("192.0.2.15",))
        limited = run(objects(services=[lan], networkpolicies=[pol("fw", {"matchLabels": {"app": "gone"}})]))
        self.assertEqual(row(limited, "printer")["firewall"]["state"], "limited")
        # Its pods may carry more labels than the selector names: another policy may select them.
        other = run(objects(services=[lan], networkpolicies=[pol("fw", {"matchLabels": {"tier": "front"}})]))
        self.assertEqual(row(other, "printer")["firewall"]["state"], "unmatched")
        none = run(objects(services=[lan]))
        self.assertEqual(row(none, "printer")["firewall"]["state"], "open")


# /apis as a real API server answers it: every version a group serves, the
# preferred one named. Gateway API with its experimental CRDs prefers v1, but
# TCPRoute, TLSRoute and UDPRoute exist only at v1alpha2.
def _group(name, *versions):
    listed = [{"groupVersion": f"{name}/{v}", "version": v} for v in versions]
    return {"name": name, "versions": listed, "preferredVersion": listed[0]}


DISCOVERY_ANSWER = {"kind": "APIGroupList", "apiVersion": "v1", "groups": [
    _group("apps", "v1"), _group("networking.k8s.io", "v1"), _group("traefik.io", "v1alpha1"),
    _group("gateway.networking.k8s.io", "v1", "v1beta1", "v1alpha2")]}


def _resources(group_version, *names):
    """/apis/<group>/<version> as a real API server answers it: an APIResourceList,
    with each kind's status subresource beside it."""
    rows = []
    for name in names:
        kind = name[:-1].title()
        rows.append({"name": name, "singularName": name[:-1], "namespaced": True, "kind": kind,
                     "verbs": ["delete", "deletecollection", "get", "list", "patch", "create", "update", "watch"]})
        rows.append({"name": f"{name}/status", "singularName": "", "namespaced": True, "kind": kind,
                     "verbs": ["get", "patch", "update"]})
    return {"kind": "APIResourceList", "apiVersion": "v1", "groupVersion": group_version, "resources": rows}


RESOURCE_LISTS = {
    "/apis/traefik.io/v1alpha1": _resources("traefik.io/v1alpha1", "ingressroutes", "ingressroutetcps",
                                            "ingressrouteudps", "middlewares"),
    "/apis/gateway.networking.k8s.io/v1": _resources("gateway.networking.k8s.io/v1", "gatewayclasses", "gateways",
                                                     "httproutes", "grpcroutes"),
    "/apis/gateway.networking.k8s.io/v1beta1": _resources("gateway.networking.k8s.io/v1beta1", "httproutes",
                                                          "referencegrants"),
    "/apis/gateway.networking.k8s.io/v1alpha2": _resources("gateway.networking.k8s.io/v1alpha2", "grpcroutes",
                                                           "tcproutes", "tlsroutes", "udproutes"),
}


class RouteCountTest(unittest.TestCase):
    """route_counts(): API discovery and the route kinds Homestead counts and
    does not read, as a real API server answers them. A route, or a count
    that could not be made, keeps apps with no path found out of "cluster"."""

    def counts(self, *objs, fail=(), discovery=None, lists=None, fake_discovery=False, groups=()):
        """(unread, not_read) from route_counts(), discovery and resource lists as a
        real API server gives them: traefik.io at v1alpha1, Gateway API at v1,
        v1beta1 and v1alpha2."""
        with Kube(*objs, groups=groups, absent_groups=("kubevirt.io",)) as kube:
            if not fake_discovery:
                kube.react("GET", "/apis", lambda method, path, body: discovery or DISCOVERY_ANSWER)
                for where, answer in {**RESOURCE_LISTS, **(lists or {})}.items():
                    kube.react("GET", where, lambda method, path, body, answer=answer: answer)
            for path, code in fail:
                kube.fail(path, code)
            self.kube = kube
            return EXP.route_counts()

    def counted(self):
        return sorted(p for p, _ in self.kube.reads if "?limit=1" in p)

    def test_a_route_kind_in_doubt_makes_no_path_apps_not_known(self):
        objs = objects(deployments=[dep("db"), dep("web")], services=[svc("db", selector={"app": "db"}),
                       svc("web", type="LoadBalancer", selector={"app": "web"}, lb=("192.0.2.10",))])
        for reason in EXP.NOT_READ_REASONS:
            with self.subTest(reason=reason):
                a = run(objs, not_read=[{"group": "traefik.io", "reason": reason, "error": ""},
                                        {"group": "gateway.networking.k8s.io", "reason": "refused", "error": "x"}])
                self.assertEqual((row(a, "db")["group"], row(a, "web")["group"]), ("unknown", "lan"))
                self.assertEqual([n["group"] for n in a["not_read"]], ["gateway.networking.k8s.io", "traefik.io"])

    def test_a_tunnel_and_a_route_kind_in_doubt_keep_no_path_apps_not_known(self):
        tunnel = dep("edge", containers=[{"name": "c", "image": "cloudflare/cloudflared:1"}])
        objs = objects(deployments=[tunnel, dep("db")], services=[svc("db", selector={"app": "db"})])
        for reason in EXP.NOT_READ_REASONS:
            with self.subTest(reason=reason):
                a = run(objs, not_read=[{"group": "traefik.io", "reason": reason, "error": ""}])
                self.assertEqual(row(a, "db")["group"], "unknown")

    def test_a_failed_discovery_read_is_unread_and_unsure(self):
        tunnel = dep("edge", containers=[{"name": "c", "image": "cloudflare/cloudflared:1"}])
        for apps in ([dep("db")], [tunnel, dep("db")]):
            with self.subTest(tunnel=len(apps) > 1):
                self.assertEqual(row(run(objects(deployments=apps), unread=("discovery",)), "db")["group"], "unknown")

    def test_route_groups_served_with_no_routes_are_no_doubt(self):
        self.assertEqual(self.counts(), ([], []))
        # Each kind once, at the first version (preferred first) whose resource list names it;
        # a status subresource is no kind; a kind no version lists is not asked.
        self.assertEqual(self.counted(), ["/apis/gateway.networking.k8s.io/v1/grpcroutes?limit=1",
                                          "/apis/gateway.networking.k8s.io/v1/httproutes?limit=1",
                                          "/apis/gateway.networking.k8s.io/v1alpha2/tcproutes?limit=1",
                                          "/apis/gateway.networking.k8s.io/v1alpha2/tlsroutes?limit=1",
                                          "/apis/gateway.networking.k8s.io/v1alpha2/udproutes?limit=1",
                                          "/apis/traefik.io/v1alpha1/ingressroutes?limit=1",
                                          "/apis/traefik.io/v1alpha1/ingressroutetcps?limit=1",
                                          "/apis/traefik.io/v1alpha1/ingressrouteudps?limit=1"])
        self.assertEqual(sorted(p for p, _ in self.kube.reads if p in RESOURCE_LISTS), sorted(RESOURCE_LISTS))
        self.assertEqual([p for p, _ in self.kube.reads].count(EXP.DISCOVERY), 1)
        self.assertEqual(self.kube.writes, [])

    def test_a_tcproute_served_only_at_an_older_version_is_counted(self):
        route = {"apiVersion": "gateway.networking.k8s.io/v1alpha2", "kind": "TCPRoute",
                 "metadata": {"name": "db", "namespace": "lab"},
                 "spec": {"rules": [{"backendRefs": [{"name": "db", "port": 5432}]}]}}
        # As the API server answers: TCPRoute is not served at v1 (the fake keeps no versions).
        _, not_read = self.counts(route, fail=[("/apis/gateway.networking.k8s.io/v1/tcproutes", 404)])
        self.assertEqual(not_read, [{"group": "gateway.networking.k8s.io", "reason": "routes", "error": ""}])

    def test_one_route_of_a_kind_homestead_does_not_read_is_a_doubt(self):
        route = {"apiVersion": "traefik.io/v1alpha1", "kind": "IngressRouteTCP", "metadata": {"name": "db", "namespace": "lab"},
                 "spec": {"routes": [{"match": "HostSNI(`*`)", "services": [{"name": "db", "port": 5432}]}]}}
        self.assertEqual(self.counts(route), ([], [{"group": "traefik.io", "reason": "routes", "error": ""}]))

    def test_a_count_refused_is_refused_and_one_that_failed_is_failed(self):
        _, not_read = self.counts(fail=[("/apis/gateway.networking.k8s.io/v1/httproutes", 403),
                                        ("/apis/traefik.io/v1alpha1/ingressroutes", TimeoutError("timed out"))])
        self.assertEqual(sorted((n["group"], n["reason"], n["error"]) for n in not_read),
                         [("gateway.networking.k8s.io", "refused", "Kubernetes answered HTTP 403 (HTTPError)."),
                          ("traefik.io", "failed", "Kubernetes did not answer in time (TimeoutError).")])

    def test_a_resource_list_that_cannot_be_read_fails_the_group(self):
        _, not_read = self.counts(fail=[("/apis/gateway.networking.k8s.io/v1alpha2", 500)])
        self.assertEqual([(n["group"], n["reason"]) for n in not_read], [("gateway.networking.k8s.io", "failed")])
        self.assertEqual([p for p in self.counted() if "gateway" in p], [])

    def test_a_group_with_no_version_said_fails(self):
        _, not_read = self.counts(fake_discovery=True, groups=("traefik.io",))   # the fake's discovery names no version
        self.assertEqual([(n["group"], n["reason"]) for n in not_read], [("traefik.io", "failed")])

    def test_counts_and_resource_lists_use_the_short_timeout(self):
        real = EXP.KUBE.kget
        with mock.patch.object(EXP.KUBE, "kget", side_effect=real) as kget:
            self.counts()
        short = [c for c in kget.call_args_list if "?limit=1" in c.args[0] or c.args[0] in RESOURCE_LISTS]
        self.assertEqual(len(short), 12)
        self.assertEqual({c.args[1] if len(c.args) > 1 else c.kwargs.get("timeout") for c in short}, {EXP.KUBE.OBJECT_TIMEOUT})

    def test_discovery_and_the_counts_share_one_time_budget(self):
        """Once the budget is spent, what is left is failed for its group (so
        apps with no path found are Not known), and nothing more is asked."""
        now = [0.0]
        real = EXP.KUBE.kget

        def slow(path, timeout=None, *rest):
            if path in RESOURCE_LISTS or "?limit=1" in path:
                self.assertLessEqual(timeout, EXP.KUBE.OBJECT_TIMEOUT)
                self.assertGreater(timeout, 0)
                now[0] += 4   # each count or resource list takes 4 s
            return real(path, timeout, *rest)
        with mock.patch.object(EXP, "clock", lambda: now[0]), mock.patch.object(EXP.KUBE, "kget", side_effect=slow):
            unread, not_read = self.counts()
        self.assertEqual(EXP.COUNT_SECONDS, 10)
        # Gateway API (first in order): its resource lists take 12 s; Traefik is never asked.
        self.assertEqual((unread, [(n["group"], n["reason"], n["error"]) for n in not_read]),
                         ([], [("gateway.networking.k8s.io", "failed", EXP.OUT_OF_TIME),
                               ("traefik.io", "failed", EXP.OUT_OF_TIME)]))
        self.assertEqual([p for p, _ in self.kube.reads if "traefik" in p], [])

    ISTIO = dict(DISCOVERY_ANSWER, groups=DISCOVERY_ANSWER["groups"] + [_group("networking.istio.io", "v1", "v1beta1")])
    ISTIO_LISTS = {"/apis/networking.istio.io/v1": _resources("networking.istio.io/v1", "gateways", "virtualservices",
                                                              "destinationrules"),
                   "/apis/networking.istio.io/v1beta1": _resources("networking.istio.io/v1beta1", "gateways", "sidecars")}

    def test_istio_installed_with_no_gateway_is_no_doubt(self):
        # Mesh-only routing (a VirtualService) publishes nothing outside; only a Gateway does.
        mesh = {"apiVersion": "networking.istio.io/v1", "kind": "VirtualService", "metadata": {"name": "db", "namespace": "lab"},
                "spec": {"hosts": ["db"], "tcp": [{"route": [{"destination": {"host": "db"}}]}]}}
        self.assertEqual(self.counts(mesh, discovery=self.ISTIO, lists=self.ISTIO_LISTS), ([], []))
        self.assertIn("/apis/networking.istio.io/v1/gateways?limit=1", self.counted())
        self.assertNotIn("/apis/networking.istio.io/v1/virtualservices?limit=1", self.counted())

    def test_one_istio_gateway_is_a_doubt(self):
        gateway = {"apiVersion": "networking.istio.io/v1", "kind": "Gateway", "metadata": {"name": "edge", "namespace": "lab"},
                   "spec": {"servers": [{"port": {"number": 443, "protocol": "HTTPS"}, "hosts": ["*.example.com"]}]}}
        _, not_read = self.counts(gateway, discovery=self.ISTIO, lists=self.ISTIO_LISTS)
        self.assertEqual(not_read, [{"group": "networking.istio.io", "reason": "routes", "error": ""}])

    def test_envoy_gateway_served_is_no_doubt_of_its_own(self):
        # Envoy Gateway routes through Gateway API, which is counted; its own group holds no route kind.
        envoy = dict(DISCOVERY_ANSWER, groups=DISCOVERY_ANSWER["groups"] + [_group("gateway.envoyproxy.io", "v1alpha1")])
        self.assertEqual(self.counts(discovery=envoy), ([], []))
        self.assertEqual([p for p, _ in self.kube.reads if "envoyproxy" in p], [])

    def test_an_empty_page_that_says_more_follow_counts_as_routes(self):
        for meta in ({"continue": "next"}, {"remainingItemCount": 3}):
            with self.subTest(meta=meta):
                page = lambda method, path, body, meta=meta: {"kind": "IngressRouteList", "apiVersion": "traefik.io/v1alpha1",
                                                              "metadata": meta, "items": []}
                with Kube(absent_groups=("kubevirt.io",)) as kube:
                    kube.react("GET", "/apis", lambda method, path, body: DISCOVERY_ANSWER)
                    for where, answer in RESOURCE_LISTS.items():
                        kube.react("GET", where, lambda method, path, body, answer=answer: answer)
                    kube.react("GET", "/apis/traefik.io/v1alpha1/ingressroutes", page)
                    _, not_read = EXP.route_counts()
                self.assertEqual(not_read, [{"group": "traefik.io", "reason": "routes", "error": ""}])

    def test_the_counted_kinds_per_group(self):
        self.assertEqual(EXP.ROUTE_KINDS["projectcontour.io"], ("httpproxies",))
        self.assertEqual(EXP.ROUTE_KINDS["networking.istio.io"], ("gateways",))
        self.assertEqual(EXP.ROUTE_KINDS["configuration.konghq.com"], ("tcpingresses", "udpingresses"))
        self.assertEqual(EXP.ROUTE_KINDS["route.openshift.io"], ("routes",))
        self.assertEqual(EXP.ROUTE_KINDS["apisix.apache.org"], ("apisixroutes",))
        self.assertNotIn("gateway.envoyproxy.io", EXP.ROUTE_KINDS)
        self.assertFalse(hasattr(EXP, "SERVED_ONLY_GROUPS"))
        self.assertNotIn("served", EXP.NOT_READ_REASONS)

    def test_a_refused_discovery_read_is_named_and_nothing_is_counted(self):
        self.assertEqual(self.counts(fail=[("/apis", 403)]),
                         ([{"source": "discovery", "error": "Kubernetes answered HTTP 403 (HTTPError)."}], []))
        self.assertEqual(self.counted(), [])

    MARK = "secret-marker-7f3a"

    def test_no_error_text_from_discovery_or_a_count_reaches_the_answer_or_the_log(self):
        """A failed read is told as a fixed sentence, the error's type and an
        HTTP status: never the error's own text, which a viewer could read."""
        for where in [EXP.DISCOVERY] + list(RESOURCE_LISTS) + ["/apis/traefik.io/v1alpha1/ingressroutes"]:
            for error in (_http(where, self.MARK), RuntimeError(self.MARK), TimeoutError(self.MARK)):
                with self.subTest(where=where, error=type(error).__name__):
                    log = io.StringIO()
                    with contextlib.redirect_stdout(log):
                        unread, not_read = self.counts(fail=[(where, error)])
                    self.assertTrue(unread or not_read, where)
                    self.assertNotIn(self.MARK, json.dumps([unread, not_read]) + log.getvalue())


def _http(path, text):
    """An HTTP error whose reason and body carry text, as a proxy's could."""
    return urllib.error.HTTPError(path, 403, text, {}, io.BytesIO(text.encode()))


class ReadTest(unittest.TestCase):
    """exposure() on the shared fake: the lists first, each on its own, a failed
    one named; then discovery and the route counts."""

    def setUp(self):
        for patch in (mock.patch.object(FIREWALL, "NS", "lab"),
                      mock.patch.object(STATE, "SYSTEM_NAMESPACES", {"kube-system"})):
            patch.start()
            self.addCleanup(patch.stop)

    def answer(self, *objs, fail=(), react=(), absent=("kubevirt.io",)):
        with Kube(*objs, absent_groups=absent) as kube:
            for path, code in fail:
                kube.fail(path, code)
            for path, answer in react:
                kube.react("GET", path, answer)
            self.kube = kube
            return EXP.exposure()

    def routes(self, *extra, fail=()):
        """exposure() with discovery and resource lists as a real API server gives them."""
        with Kube(dep("db"), svc("db", selector={"app": "db"}), *extra, absent_groups=("kubevirt.io",)) as kube:
            kube.react("GET", "/apis", lambda method, path, body: DISCOVERY_ANSWER)
            for where, answer in RESOURCE_LISTS.items():
                kube.react("GET", where, lambda method, path, body, answer=answer: answer)
            for path, code in fail:
                kube.fail(path, code)
            self.kube = kube
            return EXP.exposure()

    def test_everything_read_gives_the_join(self):
        a = self.answer(dep("web"), svc("web", type="LoadBalancer", selector={"app": "web"}, ports=((80, 8080, 31080),),
                        lb=("192.0.2.10",)), dep("homestead"), dep("traefik", ns="kube-system"),
                        ing("web", "web.example.com", "web"), pol("fw-web", {"matchLabels": {"app": "web"}}))
        self.assertEqual(a["unread"], [])
        web = row(a, "web")
        self.assertEqual((web["group"], sorted(p["kind"] for p in web["paths"]), web["firewall"]["state"]),
                         ("lan", ["ingress", "load_balancer"], "limited"))
        self.assertEqual((row(a, "homestead")["self"], row(a, "traefik")["system"]), (True, True))

    def test_ingresses_refused_are_named_and_never_read_as_none(self):
        a = self.answer(dep("web"), svc("web", selector={"app": "web"}),
                        fail=[("/apis/networking.k8s.io/v1/ingresses", 403)])
        self.assertEqual(a["unread"], [{"source": "ingresses", "error": "Kubernetes answered HTTP 403 (HTTPError)."}])
        self.assertEqual(row(a, "web")["group"], "unknown")
        self.assertEqual(self.kube.writes, [])

    def test_a_list_cut_short_is_unread(self):
        cut = lambda method, path, body: {"kind": "ServiceList", "apiVersion": "v1", "items": [],
                                          "metadata": {"continue": "x"}}
        a = self.answer(dep("web"), react=[("/api/v1/services", cut)])
        self.assertEqual([u["source"] for u in a["unread"]], ["services"])
        self.assertEqual(row(a, "web")["group"], "unknown")

    def test_a_timed_out_read_is_unread(self):
        a = self.answer(dep("web"), fail=[("/apis/apps/v1/statefulsets", TimeoutError("timed out"))])
        self.assertEqual(a["unread"], [{"source": "statefulsets", "error": "Kubernetes did not answer in time (TimeoutError)."}])

    MARK = "secret-marker-7f3a"

    def test_no_error_text_from_a_list_reaches_the_answer_or_the_log(self):
        """A failed read is told as a fixed sentence, the error's type and an
        HTTP status: never the error's own text, which a viewer could read."""
        for source, (where, _) in EXP.LISTS.items():
            for error in (_http(where, self.MARK), RuntimeError(self.MARK), TimeoutError(self.MARK)):
                with self.subTest(where=where, error=type(error).__name__):
                    log = io.StringIO()
                    with contextlib.redirect_stdout(log):
                        a = self.answer(dep("web"), fail=[(where, error)], absent=())
                    self.assertIn(source, [u["source"] for u in a["unread"]])
                    self.assertNotIn(self.MARK, json.dumps(a) + log.getvalue())
        broken = self.answer(dep("web"), fail=[("/api/v1/services", RuntimeError(self.MARK))])
        self.assertEqual(broken["unread"], [{"source": "services", "error": "The read failed (RuntimeError)."}])

    def test_the_lists_are_read_before_discovery_and_the_route_counts(self):
        self.routes()
        read = [p for p, _ in self.kube.reads]
        last_list = max(read.index(p) for p, _ in EXP.LISTS.values())
        counts = [i for i, p in enumerate(read) if p in RESOURCE_LISTS or "?limit=1" in p]
        self.assertEqual(len(counts), 12)
        self.assertLess(last_list, min(counts))
        self.assertEqual(read[last_list + 1:].count(EXP.DISCOVERY), 1)

    def test_a_route_counted_makes_a_no_path_app_not_known(self):
        route = {"apiVersion": "traefik.io/v1alpha1", "kind": "IngressRouteTCP", "metadata": {"name": "db", "namespace": "lab"},
                 "spec": {"routes": [{"match": "HostSNI(`*`)", "services": [{"name": "db", "port": 5432}]}]}}
        a = self.routes(route)
        self.assertEqual((a["not_read"], row(a, "db")["group"]), ([{"group": "traefik.io", "reason": "routes", "error": ""}], "unknown"))
        b = self.routes()
        self.assertEqual((b["not_read"], row(b, "db")["group"]), ([], "cluster"))

    def test_a_refused_app_kind_marks_service_rows_app_not_known(self):
        a = self.answer(svc("pg", type="LoadBalancer", selector={"app": "pg"}, lb=("192.0.2.14",)),
                        fail=[("/apis/apps/v1/statefulsets", 403)])
        self.assertEqual(row(a, "pg", "Service")["orphan"], "not_known")

    def test_no_kubevirt_is_no_vms_not_a_failed_read(self):
        a = self.answer(dep("web"), svc("web", selector={"app": "web"}))
        self.assertEqual((a["unread"], a["not_read"], row(a, "web")["group"]), ([], [], "cluster"))

    def test_deployments_refused_make_a_statefulset_with_no_path_not_known(self):
        a = self.answer(dep("pg", kind="StatefulSet"), svc("pg", selector={"app": "pg"}),
                        fail=[("/apis/apps/v1/deployments", 403)])
        self.assertEqual([u["source"] for u in a["unread"]], ["deployments"])
        self.assertEqual(row(a, "pg", "StatefulSet")["group"], "unknown")

    def test_a_refused_discovery_read_is_named_and_makes_no_path_apps_not_known(self):
        # KubeVirt installed, so the VM list does not ask discovery itself first.
        a = self.answer(dep("db"), svc("db", selector={"app": "db"}), fail=[("/apis", 403)], absent=())
        self.assertEqual([u["source"] for u in a["unread"]], ["discovery"])
        self.assertEqual(row(a, "db")["group"], "unknown")

    def test_vms_are_read_when_kubevirt_is_there(self):
        a = self.answer(vm("guest"), absent=())
        self.assertEqual([(r["kind"], r["name"]) for r in a["apps"]], [("VirtualMachine", "guest")])

    def test_it_reads_the_seven_lists_no_secret_no_log_and_writes_nothing(self):
        self.answer(dep("web"), svc("web", selector={"app": "web"}), vm("guest"), absent=())
        read = [path for path, _ in self.kube.reads]
        self.assertEqual(sorted(set(read)), sorted([EXP.DISCOVERY] + [path for path, _ in EXP.LISTS.values()]))
        self.assertEqual([p for p in read if "/secrets" in p or p.endswith("/log") or "/pods" in p], [])
        self.assertEqual(self.kube.writes, [])

    def test_the_route_is_for_viewers_and_its_module_is_listed(self):
        self.assertIn("homestead_exposure", ROUTES_MOD.MODULES)
        self.assertEqual(EXP.ROUTES[("GET", "/api/network/exposure")][0], "viewer")

    def test_the_route_answers_the_map(self):
        with Kube(dep("web"), absent_groups=("kubevirt.io",)):
            a = EXP.ROUTES[("GET", "/api/network/exposure")][1](None)
        self.assertEqual([r["name"] for r in a["apps"]], ["web"])


if __name__ == "__main__":
    unittest.main()
