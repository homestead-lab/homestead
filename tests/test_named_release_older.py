"""An admin can name the Homestead release to install (#1077). One older than
the release running goes back in time: the review says so, and names what may
not carry back, before anything changes (#1787)."""
import unittest
from unittest import mock

import test_image_update_capacity as capacity
import homestead_updates as updates
import homestead_update_registry as REGISTRY


class NamedReleaseOlderTests(unittest.TestCase):
    get = capacity.ImageUpdateCapacityTests.get
    check = capacity.ImageUpdateCapacityTests.check
    call = capacity.ImageUpdateCapacityTests.call

    def setUp(self):
        capacity.ImageUpdateCapacityTests.setUp(self)
        for patch in (mock.patch.object(updates, "PART", lambda ns, name: "self"),
                      mock.patch.object(updates, "VERSION", lambda: "2.9.1"),
                      mock.patch.object(REGISTRY, "_secret_credentials", return_value={}),
                      mock.patch.object(REGISTRY, "manifest_digest", return_value=self.digest)):
            patch.start()
            self.addCleanup(patch.stop)

    def preview(self, version):
        result, send, job = self.call("/api/image-updates/preview", {**self.body, "version": version})
        self.assertEqual(200, result[0], result)
        send.assert_not_called()
        job.assert_not_called()
        return result[1]

    def older_warnings(self, answer):
        return [w for w in answer["capacity"]["warnings"] if "older than" in w]

    def test_an_older_release_is_named_as_older_with_what_may_not_carry_back(self):
        answer = self.preview("2.8.334")
        self.assertEqual({"running": "2.9.1", "chosen": "2.8.334"}, answer["older"])
        [warning] = self.older_warnings(answer)
        self.assertIn("v2.8.334 is older than the running v2.9.1", warning)
        self.assertIn("may stop working", warning)
        for words in ("Settings", "permissions", "node probe"):
            self.assertIn(words, warning, "it names what may not carry back")
        self.assertTrue(answer["capacity"]["requires_confirmation"])

    def test_a_release_named_with_a_leading_v_is_named_once(self):
        """The page strips the v; the API takes it too (REGISTRY.RELEASE)."""
        answer = self.preview("v2.8.334")
        self.assertEqual({"running": "2.9.1", "chosen": "2.8.334"}, answer["older"])
        [warning] = self.older_warnings(answer)
        self.assertNotIn("vv", warning)

    def test_a_preview_of_the_running_release_counts_as_older(self):
        """2.9.1-dev.3 came before 2.9.1 (REGISTRY.release_key)."""
        self.assertEqual({"running": "2.9.1", "chosen": "2.9.1-dev.3"}, self.preview("2.9.1-dev.3")["older"])

    def test_a_newer_or_the_same_release_has_no_warning(self):
        for version in ("2.9.2", "2.9.2-dev.1", "2.9.1"):
            with self.subTest(version=version):
                answer = self.preview(version)
                self.assertNotIn("older", answer)
                self.assertEqual([], self.older_warnings(answer))

    def test_no_warning_when_the_running_release_is_not_known(self):
        """A build not from a release tag has no place in time to compare."""
        with mock.patch.object(updates, "VERSION", lambda: "dev"):
            answer = self.preview("2.8.334")
        self.assertNotIn("older", answer)
        self.assertEqual([], self.older_warnings(answer))

    def test_an_update_the_check_found_has_no_warning(self):
        result, _, _ = self.call("/api/image-updates/preview", self.body)
        self.assertEqual(200, result[0], result)
        self.assertNotIn("older", result[1])
        self.assertEqual([], self.older_warnings(result[1]))


if __name__ == "__main__":
    unittest.main()
