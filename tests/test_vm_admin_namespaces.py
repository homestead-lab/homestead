"""VMs in system namespaces, and Homestead's own, are for admins, as apps are.

Every route that creates, changes, starts, stops or moves a VM answers an
operator (a person, an API key or an MCP tool) the same way for a system
namespace: refused, in the preview and at save, before anything is read from
or written to the cluster. An admin, and an operator in an apps' namespace,
go on as before. Through the routes' own handlers, as the server answers them.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import server  # noqa: F401  (binds the modules the routes use)
import homestead_host_access as HOSTACCESS
import homestead_routes as ROUTES
import homestead_vm_server as VM_SERVER
from fakes.kube import no_cluster, no_cluster_reads


def setUpModule():
    # No cluster: a request that gets past the check fails at once, and is counted.
    unittest.enterModuleContext(no_cluster())


SYSTEM = "kube-system"


def requests(ns, name="guest"):
    """(method, path, body) of every VM route that takes a namespace."""
    vm = {"ns": ns, "name": name}
    cluster = {"namespace": ns, "name": name, "servers": 1, "agents": 0, "network": "lan-bridge"}
    create = {"namespace": ns, "name": name, "password": "test-only-password", "memory": "2Gi"}
    return [
        ("POST", "/api/vm/create/preview", create),
        ("POST", "/api/vm/create", {**create, "mac": "02:00:00:00:00:01"}),
        ("POST", "/api/vm/edit/preview", {**vm, "cores": 2}),
        ("POST", "/api/vm/edit", {**vm, "cores": 2}),
        ("POST", "/api/vm/power/preview", {**vm, "action": "start"}),
        ("POST", "/api/vm/power", {**vm, "action": "start"}),
        ("POST", "/api/vm/power", {**vm, "action": "stop"}),
        ("POST", "/api/vm/power", {**vm, "action": "force-stop"}),
        ("POST", "/api/vm/migrate", vm),
        ("POST", "/api/vms/logo", {"items": [{**vm, "os": ""}]}),
        ("POST", "/api/vms/monitoring", {**vm, "mode": "off"}),
        ("POST", "/api/power-schedules/set", {**vm, "kind": "vm", "schedule": None}),
        ("POST", "/api/vm/k3s-cluster/plan", cluster),
        ("POST", "/api/vm/k3s-cluster", cluster),
    ]


def answer(method, path, body, role):
    route = ROUTES.find(method, path)
    assert route is not None, path
    with HOSTACCESS.acting_as(role):
        return ROUTES.call(route, ROUTES.Request(method, path, {}, dict(body), "someone", role))


class VMNamespaceRoleTests(unittest.TestCase):
    def refused(self, method, path, body, role, words):
        before = len(no_cluster_reads())
        with self.assertRaises(HOSTACCESS.Refused) as caught:
            answer(method, path, body, role)
        self.assertIn("only an admin", str(caught.exception))
        self.assertIn(words, str(caught.exception))
        # Refused before the cluster was asked anything, so nothing was written either.
        self.assertEqual(before, len(no_cluster_reads()), path)

    def goes_on(self, method, path, body, role):
        """Not refused for its namespace: it goes on to the cluster (none here)."""
        try:
            answer(method, path, body, role)
        except Exception as error:      # the missing cluster, or a later check
            self.assertNotIn("only an admin", str(error), path)

    def test_operator_is_refused_every_vm_route_in_a_system_namespace(self):
        for method, path, body in requests(SYSTEM):
            with self.subTest(path=path, action=body.get("action")):
                self.refused(method, path, body, "operator", SYSTEM)

    def test_other_system_namespaces_are_refused_too(self):
        for ns in ("longhorn-system", "kubevirt", "harvester-system", "cdi"):
            for method, path, body in requests(ns)[:2]:
                with self.subTest(ns=ns, path=path):
                    self.refused(method, path, body, "operator", ns)

    def test_operator_is_refused_homesteads_own_vm_names(self):
        for name in ("homestead", "homestead-guest"):
            for method, path, body in requests("lab", name):
                with self.subTest(name=name, path=path, action=body.get("action")):
                    self.refused(method, path, body, "operator", name)

    def test_admin_goes_on_in_a_system_namespace(self):
        for method, path, body in requests(SYSTEM):
            with self.subTest(path=path, action=body.get("action")):
                self.goes_on(method, path, body, "admin")

    def test_operator_goes_on_in_an_apps_namespace(self):
        for ns in ("lab", "media"):
            for method, path, body in requests(ns):
                with self.subTest(ns=ns, path=path, action=body.get("action")):
                    self.goes_on(method, path, body, "operator")

    def test_api_key_power_is_refused_in_a_system_namespace(self):
        # /api/v1 and MQTT power a VM through this, as the operator an API key acts as.
        for action in ("start", "stop", "restart", "force-off", "reset"):
            before = len(no_cluster_reads())
            with self.subTest(action=action), HOSTACCESS.acting_as("operator"):
                with self.assertRaisesRegex(HOSTACCESS.Refused, "only an admin"):
                    VM_SERVER.api_vm_power(SYSTEM, "guest", action)
                self.assertEqual(before, len(no_cluster_reads()))

    def test_work_with_no_person_behind_it_is_not_checked(self):
        # Jobs already started and Homestead's own loops run with no request role.
        self.assertIsNone(HOSTACCESS.role())
        HOSTACCESS.require_vm_target(SYSTEM, "guest")
        HOSTACCESS.require_vm_target("lab", "homestead-guest")


if __name__ == "__main__":
    unittest.main()
