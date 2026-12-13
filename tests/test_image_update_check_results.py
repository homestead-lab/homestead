"""What one app's image check says when the registry answers oddly, and how the
report counts it (#TBD-image-update-checks)."""
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_updates as updates
import homestead_update_registry as REGISTRY
import homestead_update_checks as checks
sys.path.insert(0, str(Path(__file__).resolve().parent))
from rebind import keep_bound

RUNNING = "sha256:" + "a" * 64
REBUILT = "sha256:" + "b" * 64


def deployment(image, selector=None, labels=None, name="demo"):
    return {"metadata": {"name": name, "namespace": "lab", "annotations": {}},
            "spec": {"replicas": 1, "selector": selector if selector is not None else {"matchLabels": {"app": name}},
                     "template": {"metadata": {"labels": labels or {"app": name}},
                                  "spec": {"containers": [{"name": "main", "image": image}]}}}}


def pod(labels, digest=RUNNING, name="demo-1"):
    return {"metadata": {"name": name, "namespace": "lab", "labels": labels},
            "status": {"phase": "Running", "containerStatuses": [
                {"name": "main", "state": {"running": {}}, "imageID": "repo@" + digest}]}}


class CheckTests(unittest.TestCase):
    def setUp(self):
        keep_bound(self, updates)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

        def get(path):
            if "/serviceaccounts/" in path:
                return {"imagePullSecrets": []}
            raise AssertionError(path)
        updates.bind(get, lambda *a, **k: {}, "lab", self.tmp.name)
        self.enterContext(mock.patch.object(updates, "CHANNEL", lambda: "prod"))
        self.enterContext(mock.patch.object(updates, "PART", lambda ns, name: ""))
        REGISTRY._CACHE.clear()
        self.addCleanup(REGISTRY._CACHE.clear)

    def check(self, image, tags=None, remote=RUNNING, pods=None, dep=None):
        def listing(*args, **kwargs):
            if isinstance(tags, BaseException):
                raise tags
            return tags or []
        manifests = []
        def manifest(ref, *args, **kwargs):
            manifests.append(ref)
            return {"digest": remote(ref) if callable(remote) else remote, "children": []}
        dep = dep or deployment(image)
        with mock.patch.object(REGISTRY, "registry_tags", listing), \
                mock.patch.object(REGISTRY, "manifest_info", manifest):
            result = checks._check_deployment(dep, [pod({"app": "demo"})] if pods is None else pods, persist=False)
        result["manifests"] = manifests
        return result


class TagShapeMark(CheckTests):
    def test_a_numbered_tag_no_rule_follows_is_marked_not_followed(self):
        image = self.check("example/app:2023-12-01", ["2023-12-01", "2024-06-01"])["images"][0]
        self.assertTrue(image["not_followed"])
        self.assertEqual("", image["error"], "not a failed check")
        self.assertFalse(image["available"])

    def test_versions_and_rolling_tags_are_not_marked(self):
        for tag in ("16.4-alpine", "latest", "16"):
            image = self.check("example/app:" + tag, ["16.4-alpine"])["images"][0]
            self.assertNotIn("not_followed", image, tag)

    def test_a_suffixed_version_is_offered_its_newer_version(self):
        result = self.check("postgres:16.4-alpine", ["16.4-alpine", "16.5-alpine", "17.0-alpine"], remote=REBUILT)
        self.assertTrue(result["available"])
        self.assertEqual("16.5-alpine", result["images"][0]["candidate_tag"])


if __name__ == "__main__":
    unittest.main()
