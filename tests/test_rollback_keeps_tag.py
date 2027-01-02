"""A rolled-back app goes on following the tag it had, its first update included.
The real check, update and roll-back on the shared fake API; only the registry's
answers are stand-ins."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_auth as AUTH
import homestead_kube as K
import homestead_update_checks as CHECKS
import homestead_update_registry as REGISTRY
import homestead_update_rollouts as ROLLOUTS
import homestead_updates as UPDATES
from rebind import keep_bound
from test_job_cancel import Store

DEP = "/apis/apps/v1/namespaces/lab/deployments/web"
POD = "/api/v1/namespaces/lab/pods/web-1"
IMAGE = "registry.example.com/web"
OLD, NEW, NEWER = ("sha256:" + c * 64 for c in "abc")


class RollBack(Store):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(AUTH._store_cache))
        keep_bound(self, UPDATES)
        UPDATES.bind(K.kget, K.ksend, "lab", self.tmp.name)
        self.tags = {"latest": OLD}
        self.enterContext(mock.patch.object(REGISTRY, "manifest_info", lambda ref, *a, **k: {
            "digest": ref.split("@")[1] if "@" in ref else self.tags[ref.rsplit(":", 1)[1]], "children": []}))
        self.enterContext(mock.patch.object(REGISTRY, "registry_tags", lambda *a, **k: list(self.tags)))
        self.enterContext(mock.patch.object(REGISTRY, "_secret_credentials", lambda *a, **k: {}))

    def app(self, image, annotations=None, init=None):
        spec = {"containers": [{"name": "app", "image": image}]}
        if init:
            spec["initContainers"] = [{"name": "prepare", "image": init}]
        self.kube.add({"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {
            "namespace": "lab", "name": "web", "uid": "dep-web", "annotations": annotations or {}},
            "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "web"}},
                     "template": {"metadata": {"labels": {"app": "web"}}, "spec": spec}},
            "status": {"replicas": 1}})
        self.kube.add({"apiVersion": "apps/v1", "kind": "ReplicaSet", "metadata": {
            "namespace": "lab", "name": "web-rs", "uid": "rs-web", "labels": {"app": "web"}, "ownerReferences": [
                {"apiVersion": "apps/v1", "kind": "Deployment", "name": "web", "uid": "dep-web", "controller": True}]},
            "spec": {}})
        self.runs(OLD)

    def runs(self, digest):
        """One pod, running the Deployment's image on this digest."""
        spec = K.kget(DEP)["spec"]["template"]["spec"]
        row = lambda c: {"name": c["name"], "imageID": f"{IMAGE}@{digest}", "state": {"running": {}}}
        self.kube.discard(POD)
        self.kube.add({"apiVersion": "v1", "kind": "Pod", "metadata": {
            "namespace": "lab", "name": "web-1", "uid": f"pod-{digest[-3:]}", "labels": {"app": "web"}, "ownerReferences": [
                {"apiVersion": "apps/v1", "kind": "ReplicaSet", "name": "web-rs", "uid": "rs-web", "controller": True}]},
            "spec": spec, "status": {"phase": "Running", "containerStatuses": [row(c) for c in spec["containers"]],
                                     "initContainerStatuses": [row(c) for c in spec.get("initContainers") or []]}})

    def check(self):
        return CHECKS._check_deployment(K.kget(DEP), K.kget("/api/v1/pods")["items"], True, persist=False)["images"][0]

    def update(self, digest):
        ROLLOUTS.commit_prepared(ROLLOUTS.prepare_update("lab", "web"))
        self.runs(digest)

    def roll_back(self, digest=OLD):
        ROLLOUTS.commit_prepared(ROLLOUTS.prepare_rollback("lab", "web"))
        self.runs(digest)
        self.assertIn(digest, K.kget(DEP)["spec"]["template"]["spec"]["containers"][0]["image"])

    def forget(self):
        """The records as a roll-back by an earlier version left them."""
        dep = K.kget(DEP)
        K.ksend("PATCH", DEP, {"metadata": {"annotations": {UPDATES.TRACKED: "{}"}}}, "application/merge-patch+json")
        return dep

    def edit(self, image):
        K.ksend("PATCH", DEP, {"spec": {"template": {"spec": {"containers": [{"name": "app", "image": image}]}}}},
                "application/strategic-merge-patch+json")

    def follows(self, tag, digest):
        image = self.check()
        self.assertEqual((f"{IMAGE}:{tag}", True, digest, ""),
                         (image["candidate"], image["available"], image["remote_digest"], image["error"]))


class FirstUpdate(RollBack):
    def test_it_is_offered_the_same_update_and_newer_ones_after_a_roll_back(self):
        self.app(f"{IMAGE}:latest")
        self.tags["latest"] = NEW
        self.follows("latest", NEW)
        self.update(NEW)
        self.roll_back()
        self.follows("latest", NEW)
        self.tags["latest"] = NEWER
        self.follows("latest", NEWER)
        self.update(NEWER)
        self.assertFalse(self.check()["available"])

    def test_it_follows_the_version_it_had_not_the_one_it_was_rolled_back_from(self):
        self.app(f"{IMAGE}:1.2.0")
        self.tags = {"1.2.0": OLD, "1.3.0": NEW}
        self.update(NEW)
        self.roll_back()
        self.assertEqual(f"{IMAGE}:1.2.0", self.check()["source"])
        self.follows("1.3.0", NEW)

    def test_a_tag_pinned_with_its_digest_is_followed_again(self):
        self.app(f"{IMAGE}:stable@{OLD}")
        self.tags["stable"] = NEW
        self.update(NEW)
        self.roll_back()
        self.follows("stable", NEW)

    def test_an_init_container_on_the_same_image_keeps_its_tag_too(self):
        self.app(f"{IMAGE}:latest", init=f"{IMAGE}:latest")
        self.tags["latest"] = NEW
        self.update(NEW)
        self.roll_back()
        saved = json.loads(K.kget(DEP)["metadata"]["annotations"][UPDATES.TRACKED])
        self.assertEqual({"app": f"{IMAGE}:latest", "prepare": f"{IMAGE}:latest"}, saved)

    def test_a_container_the_update_leaves_alone_gets_no_record(self):
        # With one, a digest someone pins it to later would be taken for Homestead's own.
        self.app(f"{IMAGE}:latest", init="registry.example.com/tools:stable")
        self.tags["latest"] = NEW
        self.update(NEW)
        self.roll_back()
        self.assertEqual({"app": f"{IMAGE}:latest"}, json.loads(K.kget(DEP)["metadata"]["annotations"][UPDATES.TRACKED]))

    def test_rolling_back_the_roll_back_still_works(self):
        self.app(f"{IMAGE}:latest")
        self.tags["latest"] = NEW
        self.update(NEW)
        self.roll_back()
        self.roll_back(NEW)
        self.assertFalse(self.check()["available"])
        self.tags["latest"] = NEWER
        self.follows("latest", NEWER)


class TagAlreadyLost(RollBack):
    """Rolled back by an earlier version, which left the app with no tag."""

    def lost(self, before="latest", after="latest"):
        self.app(f"{IMAGE}:{before}")
        self.tags = {before: OLD}
        self.tags[after] = NEW
        self.update(NEW)
        self.roll_back()
        self.forget()

    def says_how(self, *words):
        image = self.check()
        self.assertFalse(image["available"])
        for word in ("no tag", "Edit", IMAGE, *words):
            self.assertIn(word, image["error"])

    def test_a_tag_that_is_not_a_version_is_taken_from_the_roll_back_s_own_records(self):
        self.lost()
        self.follows("latest", NEW)
        self.update(NEW)
        self.assertEqual(f"{IMAGE}:latest", json.loads(K.kget(DEP)["metadata"]["annotations"][UPDATES.TRACKED])["app"])

    def test_a_version_is_not_guessed_as_the_record_names_the_one_rolled_back_from(self):
        self.lost("1.2.0", "1.3.0")
        self.says_how("1.3.0")

    def test_an_image_someone_pinned_since_is_not_given_a_tag(self):
        self.lost()
        self.edit(f"{IMAGE}@{NEWER}")
        self.runs(NEWER)
        self.says_how()

    def test_without_the_history_there_is_no_proof(self):
        self.lost()
        (Path(self.tmp.name) / "image-update-history.jsonl").unlink()
        self.says_how()

    def test_a_damaged_history_line_is_no_proof_and_no_error(self):
        self.lost()
        with open(Path(self.tmp.name) / "image-update-history.jsonl", "a", encoding="utf-8") as handle:
            handle.write('{"at": "2026\\n[]\\n')
        self.follows("latest", NEW)

    def test_another_app_s_roll_back_proves_nothing(self):
        self.app(f"{IMAGE}@{OLD}")
        ROLLOUTS._history({"action": "rollback", "namespace": "lab", "deployment": "other", "after": {"app": f"{IMAGE}@{OLD}"}})
        self.says_how()

    def test_setting_the_tag_as_the_message_says_brings_updates_back(self):
        self.lost("1.2.0", "1.3.0")
        self.edit(f"{IMAGE}:1.2.0")
        self.follows("1.3.0", NEW)


if __name__ == "__main__":
    unittest.main()
