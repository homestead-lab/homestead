import hashlib
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import homestead_smb_locks as locks
import homestead_smb_sessions as sessions
import homestead_share_servers as servers

PROCS = """Samba version 4.12.2
PID     Username     Group        Machine                                   Protocol Version  Encryption           Signing
----------------------------------------------------------------------
42575   lab     lab     10.42.2.0 (ipv4:10.42.2.0:54094)          SMB3_11     -   partial(AES-128-CMAC)
"""
HEADER = """===LOCKS===
Locked files:
Pid          User(ID)   DenyMode   Access      R/W        Oplock           SharePath   Name   Time
--------------------------------------------------------------------------------------------------
"""
ROOT = "42575   100 DENY_ALL  0x100080   RDONLY     NONE    /shares/share   .   Tue Dec 29 12:01:27 2026\n"
WRITE = "42575   100 DENY_ALL  0x17019f   RDWR    LEASE(RWH)    /shares/nas-backup   private file.txt   Tue Dec 29 12:01:27 2026\n"
NAT = ("tcp 6 86385 ESTABLISHED src=192.0.2.93 dst=192.0.2.200 sport=62871 dport=445 "
       "src=10.42.0.85 dst=10.42.2.0 sport=445 dport=54094 [ASSURED] mark=0 use=1")


def parse(lines=ROOT, processes=PROCS, identity="pod1"):
    return sessions.parse((processes + HEADER + lines + "===END===\n").encode(), identity, {"share", "nas-backup"})


class Detection(unittest.TestCase):
    def test_only_top_folder(self):
        self.assertEqual(parse(WRITE + ROOT.replace("DENY_ALL", "DENY_NONE")), [])
        self.assertEqual(parse(ROOT.replace("   .   ", "   sub folder   ")), [])
        self.assertEqual(parse(ROOT.replace("   .   ", "   ./test   ")), [])
        self.assertEqual(parse(ROOT.replace("/shares/share", "/shares/other")), [])
        self.assertEqual(parse(ROOT.replace("/shares/share", "/shares/-help")), [])
        self.assertTrue(parse()[0]["safe"])
        self.assertNotIn("private", str(parse(ROOT + WRITE)))

    def test_uncertain_access_never_safe(self):
        for change in [ROOT + WRITE, ROOT.replace("RDONLY", "RDWR"), ROOT.replace("NONE", "LEASE(R)"),
                       ROOT.replace("0x100080", "0x100081"), ROOT + WRITE.replace("RDWR", "RDONLY")]:
            self.assertFalse(parse(change)[0]["safe"])
        self.assertFalse(parse(processes=PROCS + PROCS)[0]["safe"])
        self.assertFalse(parse(processes=PROCS.replace("42575", "19"))[0]["safe"])
        self.assertTrue(parse(ROOT + WRITE.replace("42575", "43"))[0]["safe"])
        with self.assertRaises(ValueError):
            parse(ROOT + "unrecognized output\n")
        with self.assertRaises(ValueError):
            sessions.parse((PROCS + HEADER + ROOT).encode(), "pod", {"share"})

    def test_lock_bound_to_pod_client_and_time(self):
        token = parse()[0]["id"]
        for rows in [parse(identity="pod2"), parse(processes=PROCS.replace("54094", "33333")),
                     parse(ROOT.replace("12:01", "12:02"))]:
            self.assertNotEqual(rows[0]["id"], token)

    def test_original_address_requires_both_halves(self):
        def match(lines):
            return sessions._origin(lines, "10.42.0.85", "10.42.2.0", "54094", "192.0.2.200")
        self.assertEqual(match(NAT), "192.0.2.93")
        for part in ["54094", "10.42.0.85", "10.42.2.0", "192.0.2.200", "ESTABLISHED"]:
            self.assertFalse(match(NAT.replace(part, "other")))
        self.assertFalse(match(NAT + "\n" + NAT.replace(".93 ", ".14 ")))

    def test_resolves_address_book_only_for_matching_device(self):
        nodes = {"items": [{"metadata": {"name": "node"}, "spec": {"podCIDR": "10.42.2.0/24"},
                            "status": {"addresses": []}}]}
        svc = {"metadata": {"annotations": {"kube-vip.io/vipHost": "node"}},
               "status": {"loadBalancer": {"ingress": [{"ip": "192.0.2.200"}]}}}
        rows = parse()
        with patch.object(sessions.HOST, "run", return_value=sessions.EXEC.Output(NAT, "", 0)), \
                patch.object(sessions.IPAM, "records", return_value={"name": "Laptop"}):
            sessions.devices(lambda path: nodes if path.endswith("nodes") else svc, "lab", "smb", "10.42.0.85", rows)
        self.assertEqual(rows[0]["device"], "Laptop (192.0.2.93)")

    def test_admin_only(self):
        for method in ("GET", "POST"):
            self.assertEqual(servers.ROUTES[method, "/api/shares/locks"][0], "admin")

    @patch.object(servers, "samba_state", return_value={"in_sync": False})
    @patch.object(servers.SMB_LOCKS, "action")
    def test_unsynced_server_allows_turning_off_only(self, action, state):
        with self.assertRaises(ValueError):
            servers._lock_action({"action": "restore", "confirm": True, "id": "old"})
        action.assert_not_called()
        servers._lock_action({"action": "automatic", "enabled": False, "confirm": True})
        action.assert_called_once()

    @unittest.skipIf(os.name == "nt", "Samba runs in a Linux container")
    def test_final_guard_rejects_a_new_writer_before_close(self):
        script = """
cat() { echo smbd; }
smbstatus() {
    if test "$1" = -p; then printf %s "$PROCS"; else printf %s "$LOCKS"; fi
}
smbcontrol() { echo "target:$*"; }
""" + sessions.CLOSE
        digest = hashlib.sha256((PROCS + HEADER + ROOT + "===END===\n").encode()).hexdigest()
        for extra in ("", WRITE):
            env = dict(os.environ, PROCS=PROCS, LOCKS=HEADER.split("\n", 1)[1] + ROOT + extra)
            result = subprocess.run(["sh", "-c", script, "guard", "42575", "share", digest],
                                    capture_output=True, text=True, env=env)
            self.assertEqual(result.returncode, 75 if extra else 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "" if extra else "target:42575 close-share share")


class Recovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        def mock(module, name, *args, **kwargs):
            p = patch.object(module, name, *args, **kwargs)
            self.addCleanup(p.stop)
            return p.start()
        mock(locks.SHARED, "DIR", temp.name)
        self.leader = mock(locks.LEADER, "is_leader", return_value=True)
        self.clock = mock(locks, "time")
        self.clock.time.return_value = 100000
        self.alerts = mock(locks, "ALERTS")
        self.report = mock(sessions, "snapshot")
        self.release = mock(sessions, "release")
        self.client = mock(sessions, "devices")
        self.rows = parse()
        self.rows[0]["device"] = "Laptop"
        self.report.return_value = (self.rows, "target", "10.42.0.85")
        self.restore = {"action": "restore", "id": self.rows[0]["id"], "confirm": True}

    def tick(self, delta=0):
        self.clock.time.return_value += delta
        locks.tick(None, "lab", "smb", True)

    def enable(self):
        locks.action(None, "lab", "smb", {"action": "automatic", "enabled": True, "confirm": True})

    def test_default_detection_and_manual_confirmation(self):
        self.tick()
        self.tick(130)
        self.release.assert_not_called()
        self.assertTrue(locks.view()["locks"][0]["persistent"])
        for body in [dict(self.restore, confirm=False), dict(self.restore, pid="123"), dict(self.restore, id="old")]:
            with self.assertRaises(ValueError):
                locks.action(None, "lab", "smb", body)
        self.report.return_value = (parse(ROOT + WRITE), "target", "ip")
        with self.assertRaises(ValueError):
            locks.action(None, "lab", "smb", self.restore)
        self.release.assert_not_called()

    def test_automatic_only_after_safe_period_and_verify(self):
        self.enable()
        self.tick()
        self.tick(60)
        self.release.assert_not_called()
        self.report.side_effect = [self.report.return_value, self.report.return_value, ([], "target", "ip")]
        self.tick(60)
        self.release.assert_called_once()
        self.assertTrue(locks.view()["last"]["verified"])
        self.assertFalse(locks.view()["locks"])
        self.alerts.note.assert_called_once()
        self.report.side_effect = None
        self.report.return_value = (parse(ROOT.replace("12:01", "12:09")), "target", "ip")
        self.report.return_value[0][0]["device"] = "Laptop"
        self.tick(60)
        self.tick(120)
        self.release.assert_called_once()

    def test_gap_failed_sample_unsafe_or_unknown_client(self):
        self.enable()
        self.tick()
        self.tick(200)
        self.report.side_effect = ValueError()
        self.tick(60)
        self.assertTrue(locks.view()["warning"])
        self.report.side_effect = None
        self.tick(60)
        self.report.return_value = (parse(ROOT + WRITE), "target", "ip")
        self.tick(60)
        self.report.return_value = (self.rows, "target", "ip")
        self.tick(60)
        self.report.return_value = (parse(identity="unknown"), "target", "ip")
        self.tick(60)
        self.tick(120)
        self.release.assert_not_called()

    def test_lost_leadership(self):
        self.enable()
        self.tick()
        self.leader.side_effect = [True, False]
        self.tick(125)
        self.release.assert_not_called()

    def test_manual_release_must_verify(self):
        self.tick()
        with self.assertRaises(ValueError):
            locks.action(None, "lab", "smb", self.restore)
        self.assertFalse(locks.view()["last"]["verified"])
        self.assertFalse(locks.view()["locks"])
