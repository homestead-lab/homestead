"""A host job that ends telling a person to check its host leaves the cordon to them.

Restart and Shut down cordon the host and take that cordon off when it is
back. When the host is not back in time, the job ends saying it stays
cordoned and to check the host: its mark on the Node then becomes
person:<job id> (homestead_cordon.leave_for_person), so another job holding
the same host never uncordons it at its own end. Only a person does, on the
Hosts page.

Through the routes, the job store and the job's resolver, on the fake API
server; the other job is one more host-holding job in the store."""
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_cordon as CORDON
import homestead_lifecycle as LC
import homestead_operations as OPS
import homestead_power as POWER
from test_power_stop_uncordon import NODE, Case, req

DRAINED = {"evicted": [], "skipped": []}
OTHER = "op-other"


class LeftForPersonTests(Case):
    def setUp(self):
        super().setUp()
        # What the drain and the recheck read is not what these tests are about.
        self.enterContext(mock.patch.object(POWER, "recheck_after_drain", lambda plan: None))
        # The other job's own progress is not what these tests are about.
        self.enterContext(mock.patch.dict(OPS.RESOLVERS, {"host-os": lambda item: ("running", 10, "Installing updates")}))

    def sent(self, action="reboot"):
        item = self.send(action=action, drain=lambda *a, **k: DRAINED)
        self.assertEqual("observing", item["ref"]["phase"], item["message"])
        self.assertEqual({f"node-power:{item['id']}"}, CORDON.holders(self.kube.object(NODE)))
        return item

    def other_job_holds_the_host_too(self):
        """Another host-holding job, started while the power job runs, joins its cordon."""
        with OPS.transaction() as t:
            t.items.append({"id": OTHER, "kind": "host-os", "status": "running", "title": "Update node-a",
                            "resource": {"kind": "Node", "name": "node-a"}, "ref": {"node": "node-a"}})
            t.save(t.items)
        self.assertTrue(CORDON.cordon("node-a", "host-os", OTHER).done)

    def not_back_in_time(self, item):
        """The host stays down past the job's ten minutes, and the jobs loop looks."""
        found = self.kube.object(NODE)
        found["status"]["conditions"] = [{"type": "Ready", "status": "Unknown"}]
        self.kube.add(found)
        with OPS.transaction() as t:
            for i in t.items:
                if i["id"] == item["id"]:
                    i["ref"]["started_epoch"] = time.time() - 700
            t.save(t.items)
        for _ in range(3):
            OPS.list_operations(wait=False)
        return next(i for i in OPS.stored() if i["id"] == item["id"])

    def person(self, cordon=True):
        """The Hosts page's Cordon (or Uncordon): the person's own route."""
        LC.ROUTES[("POST", "/api/node/cordon")][1](req({"node": "node-a", "cordon": cordon}))

    def test_a_restart_whose_host_does_not_come_back_leaves_it_for_a_person(self):
        item = self.sent()
        self.other_job_holds_the_host_too()
        item = self.not_back_in_time(item)
        self.assertEqual("failed", item["status"])
        self.assertTrue(item["message"].startswith("The host did not become ready within 10 minutes. Check the host. "
                                                   "It stays cordoned"), item["message"])
        self.assertEqual({f"person:{item['id']}", f"host-os:{OTHER}"}, CORDON.holders(self.kube.object(NODE)))
        # The other job ends: it lets go, and the host stays cordoned for the person.
        self.assertEqual(CORDON.Outcome(False, "node-a", CORDON.FOR_PERSON), CORDON.release("node-a", "host-os", OTHER))
        self.assertTrue(self.cordoned())
        self.assertEqual({f"person:{item['id']}"}, CORDON.holders(self.kube.object(NODE)))
        # A person gives it back on the Hosts page.
        self.person(False)
        self.assertFalse(self.cordoned())
        self.assertEqual(set(), CORDON.holders(self.kube.object(NODE)))

    def test_a_shutdown_that_cannot_be_confirmed_leaves_its_host_for_a_person(self):
        item = self.not_back_in_time(self.sent(action="poweroff"))
        self.assertEqual("failed", item["status"])
        self.assertTrue(item["message"].startswith("The shutdown could not be confirmed"), item["message"])
        self.assertIn("It stays cordoned", item["message"])
        self.assertEqual({f"person:{item['id']}"}, CORDON.holders(self.kube.object(NODE)))
        self.assertEqual(CORDON.Outcome(False, "node-a", CORDON.PERSON), CORDON.cordon("node-a", "host-os", OTHER),
                         "no later job takes it over")

    # Every failure in POWER.LEFT_FOR_PERSON, so a reworded message cannot unwire one unseen.

    def looks(self, item, times=1):
        for _ in range(times):
            OPS.list_operations(wait=False)
        return next(i for i in OPS.stored() if i["id"] == item["id"])

    def left_for_person(self, item, opening):
        self.assertEqual("failed", item["status"], item["message"])
        self.assertTrue(item["message"].startswith(opening), item["message"])
        self.assertIn("stays cordoned", item["message"], "the job's words say so")
        self.assertTrue(self.cordoned())
        self.assertEqual({f"person:{item['id']}"}, CORDON.holders(self.kube.object(NODE)))

    def ready(self, status):
        found = self.kube.object(NODE)
        found["status"]["conditions"] = [{"type": "Ready", "status": status}]
        self.kube.add(found)

    def test_a_host_ready_again_after_a_shutdown_was_asked_for_is_left_for_a_person(self):
        item = self.sent(action="poweroff")
        self.ready("Unknown")
        self.looks(item)
        self.ready("True")      # the same boot: it never went off
        self.left_for_person(self.looks(item, 3), "The host became ready again after the shutdown was requested")

    def test_a_restart_never_confirmed_within_ten_minutes_is_left_for_a_person(self):
        item = self.sent()
        with OPS.transaction() as t:
            for i in t.items:
                if i["id"] == item["id"]:
                    i["ref"]["started_epoch"] = time.time() - 700
            t.save(t.items)
        self.left_for_person(self.looks(item, 3), "The restart or shutdown was not confirmed within 10 minutes")

    def test_a_restart_whose_power_helper_was_replaced_is_left_for_a_person(self):
        item = self.sent()
        ref = item["ref"]
        path = f"/api/v1/namespaces/{ref['helper_namespace']}/pods/{ref['helper_pod']}"
        helper = self.kube.object(path)
        self.assertIsNotNone(helper, "the job started its power helper")
        helper["metadata"]["uid"] = "another-uid"
        self.kube.add(helper)
        self.left_for_person(self.looks(item, 3), "The power helper was replaced")

    def test_a_restart_whose_power_helper_failed_is_left_for_a_person(self):
        item = self.sent()
        ref = item["ref"]
        path = f"/api/v1/namespaces/{ref['helper_namespace']}/pods/{ref['helper_pod']}"
        helper = self.kube.object(path)
        helper["status"] = {"phase": "Failed"}
        self.kube.add(helper)
        self.left_for_person(self.looks(item, 3), "The host's power helper failed")

    def back_with_volumes(self, item):
        """The host is back on a new boot, with a volume of its own, half an hour on."""
        with OPS.transaction() as t:
            for i in t.items:
                if i["id"] == item["id"]:
                    i["ref"].update(volumes=["pvc-data"], returned_at=time.time() - 1900)
            t.save(t.items)
        found = self.kube.object(NODE)
        found["status"]["nodeInfo"]["bootID"] = "boot-2"
        self.kube.add(found)

    def test_a_restart_whose_volumes_are_not_back_in_half_an_hour_is_left_for_a_person(self):
        item = self.sent()
        self.back_with_volumes(item)
        self.kube.add({"apiVersion": "longhorn.io/v1beta2", "kind": "Volume",
                       "metadata": {"name": "pvc-data", "namespace": "longhorn-system"},
                       "status": {"state": "attached", "robustness": "faulted",
                                  "kubernetesStatus": {"namespace": "apps", "pvcName": "data"}}})
        item = self.looks(item, 3)
        self.left_for_person(item, "Host rebooted, but these volumes did not become available within 30 minutes: apps/data")
        self.assertIn("It stays cordoned: check its volumes, then uncordon it on the Hosts page", item["message"])

    def test_a_restart_on_a_host_cordoned_before_it_keeps_the_old_words_and_hands_nothing_over(self):
        self.cordon_by_hand()
        item = self.send(drain=lambda *a, **k: DRAINED)
        self.assertEqual("observing", item["ref"]["phase"], item["message"])
        self.assertEqual(set(), CORDON.holders(self.kube.object(NODE)), "the person's cordon carries no job's mark")
        self.back_with_volumes(item)
        self.kube.add({"apiVersion": "longhorn.io/v1beta2", "kind": "Volume",
                       "metadata": {"name": "pvc-data", "namespace": "longhorn-system"},
                       "status": {"state": "attached", "robustness": "faulted",
                                  "kubernetesStatus": {"namespace": "apps", "pvcName": "data"}}})
        item = self.looks(item, 3)
        self.assertEqual("failed", item["status"], item["message"])
        self.assertTrue(item["message"].startswith("Host rebooted, but these volumes did not become available within 30 minutes"),
                        item["message"])
        self.assertIn("It stays cordoned, as it was before", item["message"])
        self.assertNotIn("check its volumes, then uncordon it", item["message"])
        self.assertTrue(self.cordoned())
        self.assertEqual(set(), CORDON.holders(self.kube.object(NODE)), "nothing is handed over")

    def test_a_restart_whose_longhorn_health_cannot_be_read_in_half_an_hour_is_left_for_a_person(self):
        item = self.sent()
        self.back_with_volumes(item)
        self.kube.fail(f"{POWER.LH}/volumes", 404, times=20, method="GET")
        item = self.looks(item, 3)
        self.left_for_person(item, "Host rebooted, but Longhorn health could not be verified within 30 minutes")
        self.assertIn("It stays cordoned: check its volumes, then uncordon it on the Hosts page", item["message"])

    def test_a_cordon_a_person_took_over_during_the_job_stays_theirs(self):
        item = self.sent()
        self.person()
        item = self.not_back_in_time(item)
        self.assertEqual("failed", item["status"])
        self.assertTrue(self.cordoned())
        self.assertEqual(set(), CORDON.holders(self.kube.object(NODE)), "the person's cordon carries no job's mark")


if __name__ == "__main__":
    unittest.main()
