import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import server
import homestead_share_servers as SERVERS
import homestead_shared as SHARED
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster


def setUpModule():
    # No cluster here: a read on the way to what a test checks fails at once, as on CI,
    # instead of looking the API server's name up (tests/fakes/kube.py no_cluster).
    unittest.enterModuleContext(no_cluster())


class SambaSwitchTests(unittest.TestCase):
    def test_off_stops_serving_and_keeps_everything(self):
        sent = []
        dep = {"metadata": {"name": server.SMB_NAME}, "spec": {"replicas": 1, "template": {"spec": {"containers": [{"image": "dperson/samba"}]}}}, "status": {"readyReplicas": 1}}
        with mock.patch.object(SERVERS, "kget", lambda path, **k: dep if path.endswith(f"/deployments/{server.SMB_NAME}") else {}), \
                mock.patch.object(SERVERS, "ksend", lambda *a, **k: sent.append(a)), \
                mock.patch.object(server.SHARES, "list_shares", lambda: [1, 2]):
            result = SERVERS.set_samba(False)
        self.assertEqual(("PATCH", f"/apis/apps/v1/namespaces/{server.SMB_NAMESPACE}/deployments/{server.SMB_NAME}",
                          {"spec": {"replicas": 0}}), sent[0])
        self.assertIn("kept", result["detail"])

    def test_on_installs_samba_with_the_shares_already_defined(self):
        def missing(path, **k):
            raise urllib.error.HTTPError(path, 404, "missing", None, None)
        applied = []
        with mock.patch.object(SERVERS, "kget", missing), \
                mock.patch.object(SERVERS, "install_samba", lambda address="": {"metadata": {"name": server.SMB_NAME}}), \
                mock.patch.object(server.SHARES, "list_shares", lambda: []), \
                mock.patch.object(server.SHARES, "_state", lambda: ([{"name": "media"}], {"media": {}}, None, None, None)), \
                mock.patch.object(server.SHARES, "apply_samba", lambda rows, creds, dep=None: applied.append(rows)):
            result = SERVERS.set_samba(True)
        self.assertEqual([[{"name": "media"}]], applied)
        self.assertIn("1 share", result["detail"])


class HeartbeatTests(unittest.TestCase):
    def setUp(self):
        # The leader shares its beats through a file under homestead_shared.DIR
        # (/data, which a non-root runner cannot write): give it a folder of its own.
        data = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(SHARED, "DIR", data))
        self.saved = dict(server.HEART)
        server.HEART.clear()

    def tearDown(self):
        server.HEART.clear()
        server.HEART.update(self.saved)

    def test_each_task_says_whether_it_is_working(self):
        # The leader-only tasks beat on the leader, which shares them (#621).
        with mock.patch.object(server.LEADER, "is_leader", lambda: True):
            server.beat("sampler", 30)
            server.beat("alerts", 20, leader_only=True)
            server.beat("hardware", 30, RuntimeError("probe timed out"), leader_only=True)
        server.HEART["history"] = {"every": 30, "leader_only": True, "last_ok": time.time() - 3600, "error": "", "error_at": 0}
        with mock.patch.object(server.KUBE_HELPERS, "kget", lambda path, **k: {}), \
                mock.patch.object(server.LEADER, "is_leader", lambda: True), \
                mock.patch.object(server.SELF_HEALTH, "replicas_now", lambda: {"desired": 1, "pods": []}), \
                mock.patch.object(server.NODES, "node_temps", lambda: {}), \
                mock.patch.object(SERVERS, "samba_state", lambda: {"installed": False}), \
                mock.patch.object(server.OBJECTS, "status", lambda: {}):
            health = server.SELF_HEALTH.report()
        states = {row["name"]: row["state"] for row in health["loops"]}
        self.assertEqual({"sampler": "ok", "alerts": "ok", "hardware": "failing", "history": "late", "moves": "starting", "samba": "starting", "vips": "starting", "baseline": "starting", "host-fixes": "starting", "host-console": "starting", "storage-pending": "starting", "os-updates": "starting", "uptime": "starting", "outage-actions": "starting", "auto-updates": "starting", "restore-tests": "starting", "forecast": "starting", "usage": "starting", "recovery": "starting", "changes": "starting", "housekeeping": "starting", "expiry": "starting", "schedules": "starting", "unifi": "starting", "jobs": "starting", "quiet-hours": "starting", "ups": "starting"}, states)
        self.assertEqual("probe timed out", next(r for r in health["loops"] if r["name"] == "hardware")["error"])
        with mock.patch.object(server.KUBE_HELPERS, "kget", lambda path, **k: {}), \
                mock.patch.object(server.LEADER, "is_leader", lambda: False), \
                mock.patch.object(server.SELF_HEALTH, "replicas_now", lambda: {}), \
                mock.patch.object(server.NODES, "node_temps", lambda: {}), \
                mock.patch.object(SERVERS, "samba_state", lambda: {}), \
                mock.patch.object(server.OBJECTS, "status", lambda: {}):
            with mock.patch.object(server.SELF_HEALTH.HEARTBEATS, "leader_beats", lambda: {}):
                standby = {r["name"]: r["state"] for r in server.SELF_HEALTH.report()["loops"]}
            # The leader shares its beats: another copy shows them rather than standby.
            shared = {r["name"]: r["state"] for r in server.SELF_HEALTH.report()["loops"]}
        self.assertEqual("standby", standby["alerts"], "the leader's work is not this copy's to do")
        self.assertEqual(("ok", "failing"), (shared["alerts"], shared["hardware"]))


if __name__ == "__main__":
    unittest.main()
