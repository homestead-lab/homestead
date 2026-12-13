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


def http_error(code):
    return urllib.error.HTTPError("https://registry.example.com/v2/x/tags/list", code, "no", {"Retry-After": "0"}, None)


class TagListFailures(CheckTests):
    """A failed tag list was read as "no newer version", kept for 12 hours."""

    def test_a_server_error_on_the_tag_list_is_a_failed_check_not_up_to_date(self):
        result = self.check("nginx:1.27.0", http_error(503))
        image = result["images"][0]
        self.assertIn("HTTP 503", image["error"])
        self.assertTrue(image["error"].endswith(". Only new builds of this tag were checked."), image["error"])
        self.assertFalse(image["available"])
        report = checks._summary([dict(result, homestead="")])
        self.assertEqual(1, report["errors"], "counted under could not be checked")
        self.assertEqual(0, report["rate_limited"])

    def test_a_refused_tag_list_says_so(self):
        for code in (401, 403):
            image = self.check("nginx:1.27.0", http_error(code))["images"][0]
            self.assertIn("refused", image["error"], code)

    def test_an_unreadable_tag_list_says_why(self):
        image = self.check("nginx:1.27.0", ValueError("The image has too many tags to read"))["images"][0]
        self.assertIn("too many tags to read", image["error"])

    def test_a_new_build_of_the_same_tag_is_still_found(self):
        result = self.check("nginx:1.27.0", http_error(503), remote=REBUILT)
        self.assertTrue(result["available"])
        self.assertEqual(["nginx:1.27.0"], result["manifests"])
        self.assertIn("HTTP 503", result["images"][0]["error"])

    def test_a_rolling_tag_does_not_ask_for_the_tag_list_at_all(self):
        # latest, stable, 16: only new builds of the tag count, so the list
        # is never read, and its failure is neither an error nor a delay.
        for tag in ("latest", "stable", "16", "16-alpine", "2023-12-01"):
            for failure in (http_error(503), http_error(429)):
                result = self.check(f"example/app:{tag}", failure, remote=REBUILT)
                image = result["images"][0]
                self.assertEqual("", image["error"], (tag, failure.code))
                self.assertNotIn("rate_limited", image, (tag, failure.code))
                self.assertTrue(result["available"], "the new build is still found")

    def test_a_rate_limited_tag_list_is_a_check_put_off_with_the_last_answer(self):
        last = {"workloads": [{"ns": "lab", "name": "demo", "images": [
            {"container": "main", "available": True, "candidate_tag": "1.28.0", "candidate": "nginx:1.28.0"}]}]}
        with mock.patch.dict(checks._LATEST, {"report": last}):
            result = self.check("nginx:1.27.0", http_error(429))
        image = result["images"][0]
        self.assertEqual("", image["error"])
        self.assertTrue(image["rate_limited"] and image["unchecked"] and image["stale"])
        self.assertTrue(image["available"], "the update the last scan found stays")
        report = checks._summary([dict(result, homestead="")])
        self.assertEqual(checks.RETRY_RATE_LIMITED, checks._fresh_for(report))


class UpdateCounts(unittest.TestCase):
    """The badge said 1 while Check images said every image is up to date."""

    def row(self, name, available, managed=None, homestead=""):
        return {"ns": "lab", "name": name, "available": available, "homestead": homestead,
                "managed": managed or {}, "images": [{"container": "main", "available": available, "error": ""}]}

    def test_updates_count_what_homestead_offers_and_flux_or_argo_apart(self):
        report = checks._summary([
            self.row("mine", True),
            self.row("flux-app", True, {"by": "Flux", "detected": True}),
            self.row("argo-app", True, {"by": "Argo CD", "detected": True}),
            self.row("quiet-flux", False, {"by": "Flux", "detected": True}),
            self.row("homestead", True, homestead="self"),
        ], channel="prod")
        self.assertEqual(1, report["updates"])
        self.assertEqual(2, report["managed_updates"])
        self.assertEqual(1, report["homestead"]["updates"])

    def test_scan_progress_counts_the_same_way(self):
        rows = [self.row("mine", True), self.row("flux-app", True, {"by": "Flux", "detected": True})]
        for row in rows:
            row.pop("homestead")
        def check(dep, pods, force, channel=None):
            return next(r for r in rows if r["name"] == dep["metadata"]["name"])
        deps = [{"metadata": {"namespace": "lab", "name": r["name"]}} for r in rows]
        notes = []
        with mock.patch.object(updates, "kget", lambda path: {"items": deps if "deployments" in path else []}, create=True), \
                mock.patch.object(updates, "_managed_smb", lambda *a: False, create=True), \
                mock.patch.object(updates, "PART", lambda ns, name: "", create=True), \
                mock.patch.object(updates, "CHANNEL", lambda: "prod", create=True), \
                mock.patch.object(checks, "_check_deployment", check), \
                mock.patch.object(checks, "_scan_note", lambda **f: notes.append(f)):
            report = checks.scan()
        self.assertEqual(1, max(n.get("updates", 0) for n in notes))
        self.assertEqual(1, report["updates"])


class SelectorExpressionsInChecks(CheckTests):
    """An expressions-only selector matched every pod in the namespace, so the
    running digest could come from another app's container of the same name."""

    def test_the_running_digest_comes_from_the_apps_own_pod(self):
        dep = deployment("example/app:1.0.0", selector={"matchExpressions": [
            {"key": "app", "operator": "In", "values": ["demo"]}, {"key": "canary", "operator": "DoesNotExist"}]})
        other = pod({"app": "other"}, digest=REBUILT, name="other-1")
        canary = pod({"app": "demo", "canary": "yes"}, digest=REBUILT, name="demo-canary")
        result = self.check("example/app:1.0.0", ["1.0.0"], remote=RUNNING, dep=dep,
                            pods=[other, canary, pod({"app": "demo"})])
        self.assertEqual(RUNNING, result["images"][0]["current_digest"])
        self.assertFalse(result["available"])

    def test_an_empty_selector_owns_no_pods(self):
        dep = deployment("example/app:1.0.0", selector={})
        result = self.check("example/app:1.0.0", ["1.0.0"], dep=dep, pods=[pod({"app": "other"}, digest=REBUILT)])
        self.assertEqual("", result["images"][0]["current_digest"])
        self.assertTrue(result["images"][0].get("unchecked"), "nothing of its own runs yet")


if __name__ == "__main__":
    unittest.main()
