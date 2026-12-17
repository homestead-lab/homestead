"""The direct host power helper runs where Homestead runs (#1698).

It used to be created in the namespace lab whatever the install, so on an
install without lab, Restart and Shut down drained the host and then failed at
the last step with a 404. The hand-off helper already used Homestead's own
namespace; the direct one now does too.
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import homestead_lifecycle as L  # noqa: E402,F401  (loads homestead_node_actions in order)
import homestead_node_actions as NODE_ACTIONS  # noqa: E402
import homestead_self as SELF  # noqa: E402


class PowerHelperNamespaceTests(unittest.TestCase):
    def send(self, namespace):
        self.addCleanup(SELF.bind, SELF.kget, SELF.ksend, SELF.NS, SELF.VERSION, SELF.DATA_DIR)
        SELF.bind(SELF.kget, SELF.ksend, namespace, SELF.VERSION, SELF.DATA_DIR)
        posted, reports = [], []

        def ksend(method, path, body):
            posted.append((method, path, body))
            return {"metadata": {"uid": "u-1", "name": body["metadata"]["name"],
                                 "namespace": body["metadata"]["namespace"]}}

        with mock.patch.object(NODE_ACTIONS.L, "ksend", side_effect=ksend), \
                mock.patch.object(NODE_ACTIONS.L, "_bust"):
            result = NODE_ACTIONS._send_power("node-a", "reboot", [], {}, lambda *a, **kw: reports.append(kw))
        return result, posted, reports

    def test_the_helper_is_created_in_homesteads_own_namespace(self):
        result, posted, reports = self.send("homestead")
        self.assertTrue(result["ok"])
        self.assertEqual([("POST", "/api/v1/namespaces/homestead/pods")], [(m, p) for m, p, _ in posted])
        self.assertEqual("homestead", posted[0][2]["metadata"]["namespace"])
        recorded = next(r for r in reports if "helper_pod" in r)
        self.assertEqual("homestead", recorded["helper_namespace"],
                         "a restart looks for the helper where it was made")

    def test_a_manifest_install_in_lab_is_unchanged(self):
        _, posted, reports = self.send("lab")
        self.assertEqual("/api/v1/namespaces/lab/pods", posted[0][1])
        self.assertEqual("lab", next(r for r in reports if "helper_pod" in r)["helper_namespace"])


if __name__ == "__main__":
    unittest.main()
