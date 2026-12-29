"""A VM's image address, for anyone but an admin, leads to the internet or the
home LAN, never into the cluster: not this host, a link-local or a cloud
metadata address (as webhooks), not the cluster's Service or pod ranges, the
API server's or the nodes' own addresses, nor a cluster name. Catalogue images,
Harvester's own images and the k3s cluster's default image are Homestead's
choice and are not checked. Through the routes' own handlers, on the shared
Kubernetes fake holding the cluster's ranges.
"""
import ipaddress
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import server  # noqa: F401  (binds the modules the routes use)
import homestead_host_access as HOSTACCESS
import homestead_outage as OUTAGE
import homestead_routes as ROUTES
import homestead_vms as VMS
import homestead_vmstore as VMSTORE
from fakes.kube import Kube, no_cluster

try:
    import homestead_image_address as IMAGE_ADDRESS
except ImportError:     # code from before the check (the revert check runs these tests there too)
    IMAGE_ADDRESS = None

NAMES = {"nas.example.com": ["192.0.2.10"], "images.example.com": ["198.51.100.7"],
         "sneaky.example.com": ["192.0.2.11", "127.0.0.1"], "metadata.example.com": ["169.254.169.254"],
         "inner.example.com": ["10.43.0.25"], "files": ["192.0.2.40"],
         "files.media.svc.cluster.local": ["10.43.0.30"], "slow.example.com": "slow"}
SERVICE_RANGE, POD_RANGE, NODE, API_SERVER = "10.43.0.0/16", "10.42.0.0/24", "192.0.2.54", "192.0.2.60"
SEARCH = "search lab.svc.cluster.local svc.cluster.local cluster.local example.com\nnameserver 10.43.0.10\n"


def setUpModule():
    unittest.enterModuleContext(no_cluster())


def resolve(host, port):
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        if NAMES.get(host) == "slow":
            time.sleep(1)
        if host not in NAMES or NAMES[host] == "slow":
            raise OSError("not found")
        return list(NAMES[host])


def node(args=None, pod_cidrs=(POD_RANGE,)):
    meta = {"name": "node-a", **({"annotations": {"k3s.io/node-args": json.dumps(args)}} if args else {})}
    return {"apiVersion": "v1", "kind": "Node", "metadata": meta, "spec": {"podCIDRs": list(pod_cidrs)},
            "status": {"addresses": [{"type": "InternalIP", "address": NODE}, {"type": "Hostname", "address": "node-a"}]}}


def cluster_objects(service_cidr=True, **node_options):
    objects = [node(**node_options),
               {"apiVersion": "v1", "kind": "Endpoints", "metadata": {"name": "kubernetes", "namespace": "default"},
                "subsets": [{"addresses": [{"ip": API_SERVER}], "ports": [{"port": 6443}]}]},
               {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "kubernetes", "namespace": "default"},
                "spec": {"clusterIPs": ["10.43.0.1"]}}]
    if service_cidr:
        objects.append({"apiVersion": "networking.k8s.io/v1", "kind": "ServiceCIDR", "metadata": {"name": "kubernetes"},
                        "spec": {"cidrs": [SERVICE_RANGE]}})
    return objects


def create(url, ns="lab", **extra):
    return {"namespace": ns, "name": "guest", "password": "test-only-password", "image_url": url, **extra}


def cluster(**extra):
    return {"namespace": "lab", "name": "kube", "servers": 1, "agents": 0, "network": "lan-bridge", **extra}


class VMImageAddressTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.resolv = os.path.join(folder.name, "resolv.conf")
        Path(self.resolv).write_text(SEARCH)
        patches = [mock.patch.object(OUTAGE, "_resolve", side_effect=resolve)]
        if IMAGE_ADDRESS:
            patches.append(mock.patch.object(IMAGE_ADDRESS, "RESOLV", self.resolv))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.kube = Kube(*cluster_objects())

    def answer(self, path, body, role):
        route = ROUTES.find("POST", path)
        with self.kube, HOSTACCESS.acting_as(role):
            return ROUTES.call(route, ROUTES.Request("POST", path, {}, dict(body), "someone", role))

    def refused(self, path, body, role, words, reads_cluster=True):
        before = len(self.kube.reads)
        with self.assertRaises(ValueError) as caught:
            self.answer(path, body, role)
        message = str(caught.exception)
        self.assertIn(words, message)
        if not reads_cluster:
            self.assertEqual(before, len(self.kube.reads), "refused before the cluster is asked anything")
        return message

    def goes_on(self, path, body, role):
        try:
            self.answer(path, body, role)
        except Exception as error:      # what the fake does not hold, or a later check
            for words in ("image address", "could not be found", "only an admin", "took longer"):
                self.assertNotIn(words, str(error))

    def test_operator_is_refused_this_host_link_local_and_metadata_addresses(self):
        for url in ("http://127.0.0.1/disk.img", "http://[::1]/disk.img", "http://169.254.169.254/latest/",
                    "http://[fe80::1]/disk.img", "http://0.0.0.0:9099/", "http://metadata.example.com/disk.img",
                    "http://sneaky.example.com/disk.img"):
            for path in ("/api/vm/create/preview", "/api/vm/create"):
                with self.subTest(url=url, path=path):
                    message = self.refused(path, create(url, mac="02:00:00:00:00:01"), "operator", "only an admin",
                                           reads_cluster=False)
                    self.assertIn("image address", message)

    def test_operator_is_refused_addresses_inside_the_cluster(self):
        for url, ns in (("http://10.43.0.1/disk.img", "lab"),          # a Service (the API server's)
                        ("http://10.42.0.15:8080/disk.img", "lab"),    # a pod
                        (f"http://{NODE}:10250/disk.img", "lab"),      # a node (its kubelet)
                        (f"https://{API_SERVER}:6443/disk.img", "lab"),
                        ("http://[::ffff:10.43.0.1]/disk.img", "lab"),
                        ("http://[64:ff9b::a2b:1]/disk.img", "lab"),   # 10.43.0.1 through NAT64
                        ("http://[2002:a2b:1::]/disk.img", "lab"),     # 10.43.0.1 as 6to4
                        ("http://[64:ff9b::c000:236]/disk.img", "lab"),  # the node, through NAT64
                        ("http://inner.example.com/disk.img", "lab"),  # a name that leads into the Service range
                        ("http://files/disk.img", "media")):           # the VM's namespace has a Service of that name
            for path in ("/api/vm/create/preview", "/api/vm/create"):
                with self.subTest(url=url, path=path):
                    self.refused(path, create(url, ns=ns, mac="02:00:00:00:00:01"), "operator",
                                 "only an admin can give a VM an image address inside the cluster")

    def test_cluster_names_are_refused_without_a_lookup(self):
        for url in ("http://kubernetes.default.svc/x", "http://longhorn-backend.longhorn-system.svc.cluster.local:9500/x",
                    "http://web.lab.svc/disk.img", "http://anything.cluster.local/disk.img", "http://WEB.LAB.SVC./x"):
            with self.subTest(url=url):
                self.refused("/api/vm/create/preview", create(url), "operator", "a name inside the cluster",
                             reads_cluster=False)

    def test_a_name_that_cannot_be_found_says_so(self):
        message = self.refused("/api/vm/create/preview", create("http://missing.example.com/disk.img"),
                               "operator", "missing.example.com could not be found", reads_cluster=False)
        self.assertIn("image address", message)

    def test_a_lookup_that_hangs_gives_up_quickly(self):
        with mock.patch.object(IMAGE_ADDRESS, "TIMEOUT", 0.2) if IMAGE_ADDRESS else mock.patch.dict({}):
            started = time.monotonic()
            self.refused("/api/vm/create/preview", create("http://slow.example.com/disk.img"), "operator",
                         "took longer than 0.2 s", reads_cluster=False)
            self.assertLess(time.monotonic() - started, 0.9)

    def test_operator_may_use_lan_and_internet_addresses(self):
        for url, ns in (("http://nas.example.com/images/disk.qcow2", "lab"), ("https://images.example.com/disk.img", "lab"),
                        ("http://192.0.2.20:8080/disk.img", "lab"), ("http://files/disk.img", "lab")):
            with self.subTest(url=url):
                self.goes_on("/api/vm/create/preview", create(url, ns=ns), "operator")

    def test_ranges_from_the_servers_flags_when_the_cluster_has_no_service_cidr_objects(self):
        args = ["server", "--service-cidr=10.45.0.0/16", "--cluster-cidr", "10.44.0.0/16"]
        self.kube = Kube(*cluster_objects(service_cidr=False, args=args, pod_cidrs=()))
        for url in ("http://10.45.0.9/disk.img", "http://10.44.3.4/disk.img"):
            with self.subTest(url=url):
                self.refused("/api/vm/create/preview", create(url), "operator", "inside the cluster")
        self.goes_on("/api/vm/create/preview", create("http://nas.example.com/disk.img"), "operator")

    def test_a_range_that_cannot_be_found_refuses_private_addresses(self):
        self.kube = Kube(*cluster_objects(service_cidr=False))
        message = self.refused("/api/vm/create/preview", create("http://nas.example.com/disk.img"), "operator",
                               "could not find the cluster's Service range")
        self.assertIn("only an admin", message)
        self.kube = Kube(*cluster_objects(pod_cidrs=()))
        self.refused("/api/vm/create/preview", create("http://192.0.2.20/disk.img"), "operator",
                     "could not find the cluster's pod range")

    def test_a_cluster_that_cannot_be_read_refuses(self):
        self.kube.fail("/api/v1/nodes", 500, times=5)
        self.refused("/api/vm/create/preview", create("http://nas.example.com/disk.img"), "operator",
                     "could not read the cluster's own addresses")

    def test_an_unknown_dns_domain_refuses_names_but_not_addresses(self):
        Path(self.resolv).write_text("nameserver 192.0.2.1\n")
        self.refused("/api/vm/create/preview", create("http://nas.example.com/disk.img"), "operator",
                     "give the image server's IP address", reads_cluster=False)
        self.goes_on("/api/vm/create/preview", create("http://192.0.2.20/disk.img"), "operator")

    def test_admin_may_use_any_address(self):
        for url in ("http://127.0.0.1/disk.img", "http://169.254.169.254/latest/", "http://missing.example.com/x.img",
                    "http://10.43.0.1/disk.img", "http://kubernetes.default.svc/x"):
            with self.subTest(url=url):
                self.goes_on("/api/vm/create/preview", create(url), "admin")

    def test_catalogue_images_are_not_checked(self):
        source = {"image_url": "http://127.0.0.1/catalogue.img", "min_gb": 10, "user": "guest"}
        with mock.patch.object(VMSTORE, "source_for", return_value=source):
            self.goes_on("/api/vm/create/preview", create("", store_id="example-os"), "operator")

    def test_harvester_images_are_not_checked(self):
        self.goes_on("/api/vm/create/preview", create("", image_id="default/image-example"), "operator")

    def test_k3s_cluster_image_address_is_checked_and_its_default_is_not(self):
        for path in ("/api/vm/k3s-cluster/plan", "/api/vm/k3s-cluster"):
            with self.subTest(path=path):
                self.refused(path, cluster(image_url="http://169.254.169.254/disk.img"), "operator", "only an admin",
                             reads_cluster=False)
                self.refused(path, cluster(image_url="http://10.43.0.1/disk.img"), "operator", "inside the cluster")
                self.goes_on(path, cluster(), "operator")
                self.goes_on(path, cluster(image_url="http://nas.example.com/disk.img"), "operator")

    def test_a_disk_added_from_an_address_in_an_edit_is_checked(self):
        vm = {"apiVersion": "kubevirt.io/v1", "kind": "VirtualMachine",
              "metadata": {"name": "guest", "namespace": "lab"},
              "spec": {"runStrategy": "Halted", "template": {"spec": {
                  "domain": {"cpu": {"cores": 1}, "memory": {"guest": "1Gi"}, "devices": {"disks": []}},
                  "volumes": []}}}}
        self.kube = Kube(*cluster_objects(), vm)
        platform = mock.patch.object(VMS, "platform", lambda: {"harvester": False, "cdi": True})
        platform.start()
        self.addCleanup(platform.stop)
        for path in ("/api/vm/edit/preview", "/api/vm/edit"):
            for url, words in (("http://169.254.169.254/latest/", "only an admin"),
                               ("http://10.43.0.1/disk.img", "inside the cluster"),
                               ("http://missing.example.com/disk.img", "could not be found")):
                with self.subTest(path=path, url=url):
                    self.refused(path, {"ns": "lab", "name": "guest",
                                        "add_disks": [{"kind": "disk", "size": "10Gi", "url": url}]}, "operator", words)
            self.goes_on(path, {"ns": "lab", "name": "guest",
                                "add_disks": [{"kind": "disk", "size": "10Gi", "url": "http://nas.example.com/disk.img"}]},
                         "operator")


if __name__ == "__main__":
    unittest.main()
