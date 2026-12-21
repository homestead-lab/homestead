"""Host OS updates are installed through OS updates only (the run with its review,
first-host check and Stop), or through a reviewed upgrade. No other address
installs them on one host."""
import http.client
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_routes as ROUTER
from test_delete_dispatch import CSRF, Served, setUpModule  # noqa: F401  (no cluster here)

OLD = "/api/node/os/upgrade"


class OneHostAddress(Served):
    role = "admin"

    def post(self, path, body):
        client = http.client.HTTPConnection(*self.address, timeout=5)
        try:
            data = json.dumps(body)
            client.request("POST", path, body=data, headers={**CSRF, "Content-Type": "application/json"})
            response = client.getresponse()
            return response.status, json.loads(response.read() or b"null")
        finally:
            client.close()

    def test_no_route_answers_it(self):
        status, body = self.post(OLD, {"node": "node-a"})
        # As any address no module declares (test_delete_dispatch.UndeclaredDeletes).
        self.assertEqual((403, {"error": "this route has no declared authorization policy"}), (status, body))
        self.assertIsNone(ROUTER.find("POST", OLD))

    def test_the_other_host_os_addresses_stay(self):
        for method, path in (("POST", "/api/node/os/check"), ("GET", "/api/node/os"), ("POST", "/api/os-updates/check")):
            with self.subTest(path=path):
                self.assertIsNotNone(ROUTER.find(method, path))


if __name__ == "__main__":
    unittest.main()
