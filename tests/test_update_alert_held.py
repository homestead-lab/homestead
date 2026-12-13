"""An app's Update available alert is held while its check fails, not dropped
and raised again (#1732): a registry error or timeout on one re-check used to
give a second push for the same update."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_alerts as alerts
from rebind import keep_bound


def checked(name="web", digest="sha256:a"):
    return {"ns": "lab", "name": name, "available": True,
            "images": [{"available": True, "remote_digest": digest, "candidate_tag": "1.2"}]}


def failed(name="web"):
    return {"ns": "lab", "name": name, "available": False,
            "images": [{"container": "web", "available": False, "error": "HTTP 503"}]}


def up_to_date(name="web"):
    return {"ns": "lab", "name": name, "available": False, "images": [{"container": "web", "available": False}]}


class HeldUpdateAlertTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        keep_bound(self, alerts)
        alerts.bind(folder.name)
        self.now = 1_000_000.0
        alerts.observe({"updates": []}, self.now)     # watched before: what it finds next is news

    def look(self, *workloads):
        self.now += 3600
        return alerts.observe({"updates": alerts.update_facts({"workloads": list(workloads)})}, self.now)

    def test_a_check_that_failed_once_does_not_raise_the_same_update_again(self):
        self.assertEqual(["Update available: web"], [e["title"] for e in self.look(checked())])
        self.assertEqual([], self.look(failed()))
        self.assertEqual([], self.look(checked()), "the same update: no second push")

    def test_an_app_found_up_to_date_lets_its_update_go(self):
        self.look(checked())
        self.look(up_to_date())
        self.assertEqual(["Update available: web"], [e["title"] for e in self.look(checked())])

    def test_another_apps_failed_check_holds_nothing_of_this_one(self):
        self.look(checked("web"), checked("db"))
        self.look(up_to_date("web"), failed("db"))
        self.assertEqual(["Update available: web"], [e["title"] for e in self.look(checked("web"), checked("db"))])


if __name__ == "__main__":
    unittest.main()
