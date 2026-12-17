import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_host_bridge as BRIDGE
import homestead_hostrun as HOSTRUN
sys.path.insert(0, str(Path(__file__).resolve().parent))
from rebind import keep_bound
import netplan_stand_in as STAND_IN

try:
    import yaml
except ImportError:  # the rewrite runs on the host, where netplan brings it
    yaml = None

K3S = """IFACE enp1s0
MAC 18:60:24:f5:e5:09
PHYSICAL
ADDR 192.0.2.108/32 static
ADDR 192.0.2.109/24 dhcp
GW 192.0.2.1
NETPLAN
NETWORKD
SYSTEMDRUN
PYYAML
DEFINED /etc/netplan/00-installer-config.yaml enp1s0
SERVICE k3s
END"""


class Host:
    def __init__(self, answers, held_by=""):
        self.answers, self.scripts = answers, []
        self.held_by, self.holds, self.let_go_of, self.changes = held_by, [], [], []

    def hold(self, node, what, seconds=60, holder=""):
        if self.held_by:
            raise HOSTRUN.Busy(f"another change is running on {node}: {self.held_by}")
        self.holds.append((node, what, seconds))
        return "this-replica/1"

    def let_go(self, node, holder):
        self.let_go_of.append((node, holder))

    def run(self, node, script, timeout=60, change="", holder=""):
        self.scripts.append(script)
        if change:
            self.changes.append((change, holder))
        for marker, out in self.answers:
            if marker in script:
                return out, ""
        return "", ""


class LookTests(unittest.TestCase):
    def test_the_hosts_own_address_is_carried_not_a_vip_beside_it(self):
        facts = BRIDGE.parse(K3S)
        self.assertEqual(("enp1s0", "192.0.2.109/24", True, ""), (facts["interface"], facts["primary"], facts["dhcp"], BRIDGE.problem(facts)))

    def test_what_is_not_converted(self):
        cases = {"ISBRIDGE": "a bridge already", "BOND": "plain wired", "EXISTS": "br0 in /etc/netplan already", "NM": "systemd-networkd",
                 "ARMED": "still waiting", "FLANNELIFACE": "flannel-iface"}
        for flag, words in cases.items():
            with self.subTest(flag=flag):
                self.assertIn(words, BRIDGE.problem(BRIDGE.parse(K3S.replace("END", flag + "\nEND"))))
        self.assertIn("not set up in /etc/netplan", BRIDGE.problem(BRIDGE.parse(K3S.replace("DEFINED", "X"))))
        self.assertIn("did not finish", BRIDGE.problem(BRIDGE.parse(K3S.replace("END", ""))))


class LeftoverBridgeTests(unittest.TestCase):
    """A br0 netplan does not set up: made by the bridge plug-in for a VM on
    a LAN network on br0 that ran here, or left by a rollback, which did not
    delete it. Every later move was refused: "the host has a br0 already"
    (#1703)."""

    def setUp(self):
        keep_bound(self, BRIDGE)

    def look(self, lines, kget=lambda path: {"items": []}):
        BRIDGE.bind(Host([(BRIDGE.INSPECT_SCRIPT, K3S.replace("END", lines + "\nEND"))]), kget, lambda *a, **k: None)
        return BRIDGE.inspect("k3s")

    def test_an_empty_one_is_replaced_and_review_says_so(self):
        facts = self.look("BREMPTY")
        self.assertEqual(("", True), (facts["problem"], facts["replaces_empty_bridge"]))
        self.assertFalse(self.look("")["replaces_empty_bridge"])

    def test_one_netplan_sets_up_is_refused(self):
        facts = self.look("BREMPTY\nEXISTS")
        self.assertEqual(("the host has a br0 in /etc/netplan already", False), (facts["problem"], facts["replaces_empty_bridge"]))

    def test_one_with_ports_is_refused_naming_what_is_on_it(self):
        self.assertIn("the host has a br0 already, which netplan does not set up, with veth1a2b, tap0 in it",
                      self.look("BRPORTS veth1a2b tap0 ")["problem"])
        nad = {"metadata": {"namespace": "default", "name": "lan-br"}, "spec": {"config": '{"type": "bridge", "bridge": "br0"}'}}
        launcher = {"metadata": {"namespace": "default", "name": "virt-launcher-web-x1", "labels": {"kubevirt.io/domain": "web"},
                                 "annotations": {"k8s.v1.cni.cncf.io/networks": "lan-br"}},
                    "spec": {"nodeName": "k3s"}, "status": {"phase": "Running"}}
        facts = self.look("BRPORTS veth1a2b", lambda path: {"items": [nad]} if "network-attachment" in path else {"items": [launcher]})
        self.assertIn("the host has a br0 already, which netplan does not set up, with the LAN network of VM default/web on it. "
                      "Move them to another host or stop them, delete br0", facts["problem"])


# CI installs PyYAML (requirements-test.txt), so there a missing one fails rather than skips.
@unittest.skipIf(yaml is None and os.environ.get("CI", "").lower() not in ("true", "1"), "PyYAML is not installed here")
class RewriteTests(unittest.TestCase):
    """The Python the host runs, run here on netplan files like Ubuntu's."""

    def rewrite(self, text, key="enp1s0"):
        script = BRIDGE.convert_script({"file": "FILE", "netplan_id": key, "mac": "18:60:24:f5:e5:09"}, "x")
        code = re.search(r"<<'PY'\n(.*?)\nPY\n", script, re.S).group(1)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "00-installer-config.yaml")
            Path(path).write_text(text)
            subprocess.run([sys.executable, "-c", code, path, key, "br0", "18:60:24:f5:e5:09"], check=True)
            return yaml.safe_load(Path(path).read_text())["network"]

    def test_dhcp_moves_to_the_bridge_with_the_nics_mac(self):
        net = self.rewrite("network:\n  version: 2\n  ethernets:\n    enp1s0:\n      dhcp4: true\n")
        self.assertEqual({"dhcp4": False, "dhcp6": False}, net["ethernets"]["enp1s0"])
        br = net["bridges"]["br0"]
        self.assertEqual((True, ["enp1s0"], "18:60:24:f5:e5:09", "mac"),
                         (br["dhcp4"], br["interfaces"], br["macaddress"], br["dhcp-identifier"]))
        self.assertEqual({"stp": False, "forward-delay": 0}, br["parameters"])

    def test_a_static_address_moves_with_its_routes_and_dns_and_a_renamed_nic_is_named_by_its_id(self):
        net = self.rewrite("""network:
  version: 2
  ethernets:
    lan:
      match: {macaddress: "18:60:24:f5:e5:09"}
      set-name: enp1s0
      addresses: [192.0.2.109/24]
      routes: [{to: default, via: 192.0.2.1}]
      nameservers: {addresses: [192.0.2.1]}
""", key="lan")
        eth, br = net["ethernets"]["lan"], net["bridges"]["br0"]
        self.assertEqual(({"macaddress": "18:60:24:f5:e5:09"}, "enp1s0"), (eth["match"], eth["set-name"]), "the NIC keeps its naming")
        self.assertNotIn("addresses", eth)
        self.assertEqual((["192.0.2.109/24"], ["lan"]), (br["addresses"], br["interfaces"]))
        self.assertEqual([{"to": "default", "via": "192.0.2.1"}], br["routes"])
        self.assertNotIn("dhcp-identifier", br, "a static address asks no DHCP")


class ScriptTests(unittest.TestCase):
    def test_the_rollback_is_armed_before_anything_is_applied_and_the_old_files_are_kept(self):
        script = BRIDGE.convert_script({"file": "/etc/netplan/00-installer-config.yaml", "netplan_id": "enp1s0",
                                        "mac": "18:60:24:f5:e5:09"}, "20260929-120000")
        backup = "/var/lib/homestead/netplan-20260929-120000"
        self.assertLess(script.index(f"cp -a /etc/netplan/. {backup}/"), script.index("python3 -"))
        self.assertLess(script.index("netplan generate"), script.index("--unit=homestead-bridge-rollback"))
        self.assertLess(script.index("--unit=homestead-bridge-rollback"), script.index("--unit=homestead-bridge-apply"))
        self.assertIn(f"--on-active={BRIDGE.ROLLBACK_SECONDS}", script)
        self.assertNotIn("netplan apply\n", script.split("--unit=homestead-bridge-rollback")[0], "nothing applied before the rollback is armed")


INSTALLER_NETPLAN = "network:\n  version: 2\n  ethernets:\n    enp1s0:\n      dhcp4: true\n"


@unittest.skipIf(yaml is None and os.environ.get("CI", "").lower() not in ("true", "1"), "PyYAML is not installed here")
class ConvertScriptOnAStandInTests(unittest.TestCase):
    """The whole conversion script, run by sh against a stand-in root
    (tests/netplan_stand_in.py): until its OK line, a failure leaves the old
    netplan and nothing armed (#1703)."""

    def convert(self, replace_empty=False, **failure):
        script = BRIDGE.convert_script({"file": "/etc/netplan/00-installer-config.yaml", "netplan_id": "enp1s0",
                                        "mac": "18:60:24:f5:e5:09", "replace_empty": replace_empty}, "1")
        out, root = STAND_IN.run(script, {"00-installer-config.yaml": INSTALLER_NETPLAN}, **failure)
        self.addCleanup(STAND_IN.clean, root)
        return out, root

    def test_a_good_conversion_arms_the_rollback_before_the_apply(self):
        out, root = self.convert()
        self.assertIn("OK ", out)
        self.assertIn("br0", root.netplan()["00-installer-config.yaml"])
        log = root.log()
        self.assertLess(log.index("systemctl reset-failed homestead-bridge-rollback.service"), log.index("--unit=homestead-bridge-rollback"))
        self.assertLess(log.index("--unit=homestead-bridge-rollback"), log.index("--unit=homestead-bridge-apply"))
        self.assertTrue(all("--collect" in line for line in log.splitlines() if line.startswith("systemd-run")))
        rollback = next(line for line in log.splitlines() if "--unit=homestead-bridge-rollback" in line)
        self.assertIn(f"touch {root.path}{BRIDGE.ROLLED_BACK};", rollback)

    def test_the_rollback_deletes_the_br0_it_made(self):
        # As the bond's deletes bond0: netplan apply with the old files left br0
        # behind, empty, and every later move was refused (#1703).
        _, root = self.convert()
        rollback = next(line for line in root.log().splitlines() if "--unit=homestead-bridge-rollback" in line)
        self.assertTrue(rollback.endswith("ip link delete br0 2>/dev/null; netplan apply"), rollback)

    def test_an_empty_br0_the_review_saw_is_deleted_first(self):
        out, root = self.convert(replace_empty=True, sys_net=("br0/brif",))
        self.assertIn("OK ", out)
        self.assertIn("ip link delete br0", root.log())
        self.assertIn("br0", root.netplan()["00-installer-config.yaml"])

    def test_a_later_failure_after_the_empty_br0_went_says_so(self):
        out, root = self.convert(replace_empty=True, sys_net=("br0/brif",), fail_unit="homestead-bridge-apply")
        self.assertIn("REMOVED br0", out)
        self.assertIn("ERR the change could not be scheduled; the old configuration is back", out)

    def test_a_done_set_before_the_script_does_not_silence_a_failure(self):
        out, root = self.convert(fail_unit="homestead-bridge-apply", env={"DONE": "1"})
        self.assertIn("ERR the change could not be scheduled; the old configuration is back", out)
        self.assertEqual({"00-installer-config.yaml": INSTALLER_NETPLAN}, root.netplan())

    def test_old_files_that_cannot_be_put_back_are_still_reported(self):
        out, root = self.convert(fail_unit="homestead-bridge-apply", fail_restore=True)
        self.assertIn("ERR the change could not be scheduled; the old configuration could not be put back, so copy it "
                      "back from " + root.path + "/var/lib/homestead/netplan-1 by hand", out)

    def test_a_br0_that_is_not_empty_or_not_reviewed_is_left_and_refused(self):
        for replace_empty, ports in ((True, ("br0/brif/veth1a2b",)), (False, ("br0/brif",))):
            with self.subTest(replace_empty=replace_empty):
                out, root = self.convert(replace_empty=replace_empty, sys_net=ports)
                self.assertIn("ERR the host has a br0 already", out)
                self.assertNotIn("ip link delete", root.log())
                self.assertEqual({"00-installer-config.yaml": INSTALLER_NETPLAN}, root.netplan())

    def test_a_rollback_that_cannot_be_armed_leaves_the_old_netplan(self):
        out, root = self.convert(fail_unit="homestead-bridge-rollback")
        self.assertIn("ERR the rollback could not be set up; the old configuration is back", out)
        self.assertEqual({"00-installer-config.yaml": INSTALLER_NETPLAN}, root.netplan())
        self.assertNotIn("--unit=homestead-bridge-apply", root.log())

    def test_an_apply_that_cannot_be_scheduled_disarms_the_rollback(self):
        out, root = self.convert(fail_unit="homestead-bridge-apply")
        self.assertIn("ERR the change could not be scheduled; the old configuration is back", out)
        self.assertEqual({"00-installer-config.yaml": INSTALLER_NETPLAN}, root.netplan())
        self.assertIn("systemctl stop homestead-bridge-rollback.timer", root.log())


class Ops:
    def __init__(self):
        self.started = []

    def start(self, kind, title, resource, href, ref, message=""):
        self.started.append(ref)
        return {"id": "op1"}


class HostLeaseTests(unittest.TestCase):
    """The move into the bridge holds its host until the job ends (#597)."""
    GOOD = [(BRIDGE.INSPECT_SCRIPT, K3S), ("python3 -", "OK /var/lib/homestead/netplan-x\n"),
            ("CONFIRMED", "CONFIRMED\n"), ("ip -4", "ADDR\nPORT\nROUTE\nGATEWAY\nARMED\n")]

    def setUp(self):
        keep_bound(self, BRIDGE)

    def bind(self, host):
        BRIDGE.bind(host, lambda path: {"items": [{}]} if "nodes" in path else {"items": []}, lambda *a, **k: None)

    def test_the_host_is_held_from_the_move_until_the_job_ends(self):
        host, ops = Host(self.GOOD), Ops()
        self.bind(host)
        BRIDGE.start("k3s", ops)
        ref = ops.started[0]
        self.assertEqual([("k3s", "Move k3s's enp1s0 into br0")], [h[:2] for h in host.holds])
        self.assertGreater(host.holds[0][2], BRIDGE.ROLLBACK_SECONDS)
        self.assertEqual([], host.let_go_of)
        item = {"ref": ref}
        BRIDGE.status(item, now=ref["since"] + 20)
        self.assertEqual({"this-replica/1"}, {holder for _, holder in host.changes})
        self.assertEqual("succeeded", BRIDGE.status(item, now=ref["since"] + 21)[0])
        self.assertEqual([("k3s", "this-replica/1")], host.let_go_of)

    def test_stopping_tracking_the_job_lets_go_of_the_host_at_once(self):
        host, ops = Host(self.GOOD), Ops()
        self.bind(host)
        BRIDGE.start("k3s", ops)
        item = {"kind": "host-bridge", "ref": ops.started[0]}
        BRIDGE.register(BRIDGE.OPS)  # its canceller is added by register (#622)
        plan, run = BRIDGE.OPS.CANCELLERS["host-bridge"]
        self.assertTrue(any("puts its old network back" in line for line in plan(item)["keeps"]))
        self.assertIn("Other changes on k3s can start", run(item, {}))
        self.assertEqual([("k3s", "this-replica/1")], host.let_go_of)

    def test_an_interface_a_vms_lan_network_uses_is_not_moved(self):
        # In a VM the kernel refused it ("Device or resource busy") and the
        # host had no address for the whole 240 s, until its rollback (#1703).
        nad = {"metadata": {"namespace": "default", "name": "lan-vms",
                            "annotations": {"k8s.v1.cni.cncf.io/resourceName": "macvtap.network.kubevirt.io/enp1s0"}},
               "spec": {"config": '{"type": "macvtap"}'}}
        launcher = {"metadata": {"namespace": "default", "name": "virt-launcher-web-x1", "labels": {"kubevirt.io/domain": "web"},
                                 "annotations": {"k8s.v1.cni.cncf.io/networks": '[{"name": "lan-vms", "namespace": "default"}]'}},
                    "spec": {"nodeName": "k3s"}, "status": {"phase": "Running"}}
        host = Host(self.GOOD)
        BRIDGE.bind(host, lambda path: {"items": [nad]} if "network-attachment" in path else
                    {"items": [launcher]} if "/pods" in path else {"items": [{}]}, lambda *a, **k: None)
        with self.assertRaisesRegex(ValueError, "k3s: enp1s0 carries the LAN network of VM default/web on k3s. "
                                                "The kernel cannot put enp1s0 in br0 while they use it"):
            BRIDGE.start("k3s", Ops())
        self.assertEqual([], host.changes)
        self.assertEqual([], host.holds)

    def test_a_macvlan_with_no_master_counts_on_the_interface_moved(self):
        nad = {"metadata": {"namespace": "media", "name": "plain"}, "spec": {"config": '{"type": "macvlan"}'}}
        app = {"metadata": {"namespace": "media", "name": "player-1", "annotations": {"k8s.v1.cni.cncf.io/networks": "plain"}},
               "spec": {"nodeName": "k3s"}, "status": {"phase": "Running"}}
        host = Host(self.GOOD)
        BRIDGE.bind(host, lambda path: {"items": [nad]} if "network-attachment" in path else
                    {"items": [app]} if "/pods" in path else {"items": [{}]}, lambda *a, **k: None)
        with self.assertRaisesRegex(ValueError, "k3s: enp1s0 carries the LAN network of app media/player-1 on k3s"):
            BRIDGE.start("k3s", Ops())
        self.assertEqual([], host.changes)

    def test_a_failure_after_an_empty_br0_was_deleted_says_only_that_changed(self):
        host = Host([(BRIDGE.INSPECT_SCRIPT, K3S.replace("END", "BREMPTY\nEND")),
                     ("python3 -", "REMOVED br0\nERR the change could not be scheduled; the old configuration is back\n")])
        self.bind(host)
        with self.assertRaisesRegex(ValueError, "^k3s was not moved into br0: the change could not be scheduled; the old "
                                                "configuration is back. Only the empty br0, which netplan did not set up, "
                                                "was deleted; nothing else changed.$"):
            BRIDGE.start("k3s", Ops())

    def test_another_change_on_the_host_refuses_the_move_before_anything_changes(self):
        host = Host(self.GOOD, held_by="Install 3 updates on k3s")
        self.bind(host)
        with self.assertRaisesRegex(ValueError, "another change is running on k3s: Install 3 updates on k3s"):
            BRIDGE.start("k3s", Ops())
        self.assertFalse(host.changes)


class TimedOutStartTests(unittest.TestCase):
    """A move script still running at its limit may be mid-change: the job
    keeps the host held and needs attention, rather than letting go."""

    def setUp(self):
        keep_bound(self, BRIDGE)

    def start_timed_out(self):
        import homestead_pod_exec as POD_EXEC
        host, messages = Host(HostLeaseTests.GOOD), []
        real = host.run

        def run(node, script, timeout=60, change="", holder=""):
            if "python3 -" in script and change:
                raise POD_EXEC.ExecTimeout("The script on k3s did not finish within 120 seconds", "", "", 120)
            return real(node, script, timeout, change, holder)

        host.run = run
        ops = Ops()
        started = ops.start
        ops.start = lambda kind, title, resource, href, ref, message="": (messages.append(message),
                                                                          started(kind, title, resource, href, ref, message))[1]
        BRIDGE.bind(host, lambda path: {"items": [{}]} if "nodes" in path else {"items": []}, lambda *a, **k: None)
        op = BRIDGE.start("k3s", ops)
        return host, ops, messages, op

    def test_a_timed_out_move_keeps_the_host_held_and_needs_attention(self):
        host, ops, messages, op = self.start_timed_out()
        self.assertEqual([], host.let_go_of)
        ref = ops.started[0]
        self.assertEqual(("unconfirmed", "this-replica/1"), (ref["stage"], ref["lease"]))
        self.assertTrue(op.get("unconfirmed"))
        for message in (messages[0], BRIDGE.status({"ref": ref}, now=ref["since"] + 3600)[2]):
            self.assertIn("needs attention", message)
            self.assertIn("did not finish within 120 seconds", message)
            self.assertIn("cannot tell whether", message)
        self.assertEqual([], host.let_go_of)
        self.assertGreaterEqual(len(host.holds), 2)

    def test_a_hold_that_cannot_be_renewed_is_said_so(self):
        host, ops, _, _ = self.start_timed_out()
        ref = ops.started[0][2] if isinstance(ops.started[0], tuple) else ops.started[0]

        def refused(node, what, seconds=60, holder=""):
            raise RuntimeError("the API server did not answer")

        host.hold = refused
        message = BRIDGE.status({"ref": ref}, now=ref["since"] + 3600)[2]
        self.assertNotIn("k3s stays held", message)
        self.assertIn("could not renew its hold on k3s", message)
        self.assertIn("the API server did not answer", message)
        host.hold = lambda node, what, seconds=60, holder="": "this-replica/1"
        message = BRIDGE.status({"ref": ref}, now=ref["since"] + 7200)[2]
        self.assertIn("k3s stays held", message, "renewed again: held again")

    def test_the_cancel_review_of_an_unconfirmed_job_claims_nothing_about_the_host(self):
        _, ops, _, _ = self.start_timed_out()
        keeps = " ".join(BRIDGE.cancel_plan({"kind": "host-bridge", "ref": ops.started[0]})["keeps"])
        self.assertIn("cannot tell how far the change got on k3s", keeps)
        self.assertIn("Check its network first", keeps)
        self.assertNotIn("carries on", keeps)

    def test_a_restart_that_times_out_may_have_been_scheduled_and_is_not_asked_again(self):
        import homestead_pod_exec as POD_EXEC
        host, ops = Host(HostLeaseTests.GOOD), Ops()
        BRIDGE.bind(host, lambda path: {"items": [{}, {}]} if "nodes" in path else {"items": []}, lambda *a, **k: None)
        BRIDGE.start("k3s", ops)
        ref = dict(ops.started[0], stage="confirmed", services=["k3s"])
        restarts = []

        def run(node, script, timeout=60, change="", holder=""):
            restarts.append(script)
            raise POD_EXEC.ExecTimeout("The script on k3s did not finish within 45 seconds", "", "", 45)

        host.run = run
        self.assertEqual("running", BRIDGE.status({"ref": ref}, now=ref["since"] + 10)[0])
        self.assertEqual("restarting", ref["stage"])
        self.assertEqual(1, len(restarts))

    def test_cancelling_the_unconfirmed_job_lets_go_of_the_host(self):
        host, ops, _, _ = self.start_timed_out()
        item = {"kind": "host-bridge", "ref": ops.started[0]}
        BRIDGE.register(BRIDGE.OPS)
        BRIDGE.OPS.CANCELLERS["host-bridge"][1](item, {})
        self.assertEqual([("k3s", "this-replica/1")], host.let_go_of)


class JobTests(unittest.TestCase):
    def setUp(self):
        keep_bound(self, BRIDGE)
        self.deleted = []
        self.nodes = 1
        self.item = {"ref": {"node": "k3s", "interface": "enp1s0", "address": "192.0.2.109/24", "bridge": "br0",
                             "backup": "/var/lib/homestead/netplan-x", "stage": "applied", "since": 1000, "services": ["k3s"]}}

    def bind(self, host):
        pods = {"items": [{"metadata": {"name": "kube-vip-abcde"}}, {"metadata": {"name": "coredns-1"}}]}
        BRIDGE.bind(host, lambda path: pods if "pods" in path else {"items": [{}] * self.nodes},
                    lambda method, path, body=None, **k: self.deleted.append(path))

    def test_it_is_confirmed_only_when_the_host_is_up_on_the_bridge(self):
        host = Host([("ip -4 -o addr", "ADDR\nPORT\nROUTE\nARMED\nEND")])
        self.bind(host)
        status, _, message = BRIDGE.status(self.item, now=1030)
        self.assertEqual("running", status)
        self.assertIn("the gateway answering", message)
        self.assertFalse(any("systemctl stop" in s for s in host.scripts), "not confirmed while anything is missing")
        host.answers = [("ip -4 -o addr", "ADDR\nPORT\nROUTE\nGATEWAY\nARMED\nEND"), ("systemctl stop", "CONFIRMED")]
        status, _, message = BRIDGE.status(self.item, now=1040)
        self.assertEqual(("running", "confirmed"), (status, self.item["ref"]["stage"]))
        status, _, message = BRIDGE.status(self.item, now=1045)
        self.assertEqual("succeeded", status)
        self.assertEqual(["/api/v1/namespaces/kube-system/pods/kube-vip-abcde"], self.deleted, "kube-vip starts again on br0")

    def test_a_host_that_never_answers_puts_itself_back(self):
        self.bind(Host([]))
        self.assertEqual("running", BRIDGE.status(self.item, now=1100)[0])
        status, _, message = BRIDGE.status(self.item, now=1000 + BRIDGE.ROLLBACK_SECONDS + 61)
        self.assertEqual("failed", status)
        self.assertIn("put its old network back by itself", message)

    def test_more_than_one_host_restarts_k3s_for_flannel(self):
        host = Host([("systemctl restart", "OK")])
        self.nodes = 3
        self.bind(host)
        self.item["ref"]["stage"] = "confirmed"
        status, _, message = BRIDGE.status(self.item, now=2000)
        self.assertEqual(("running", "restarting"), (status, self.item["ref"]["stage"]))
        self.assertIn("systemctl restart k3s", host.scripts[-1])


if __name__ == "__main__":
    unittest.main()
