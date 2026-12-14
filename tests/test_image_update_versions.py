"""Which newer tag an app's image update offers (#TBD-image-update-checks)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_update_registry as REGISTRY


def newer(current, tags):
    return REGISTRY.newer_version(current, tags)


class YearNumberedVersions(unittest.TestCase):
    """Home Assistant and Pi-hole number releases by year: 2025.12.4 then 2026.1.0."""

    def test_the_next_years_release_is_offered(self):
        self.assertEqual("2026.1.0", newer("2025.12.4", ["2025.12.3", "2025.12.4", "2026.1.0"]))

    def test_the_newest_release_of_any_later_year_is_offered(self):
        tags = ["2025.12.4", "2026.1.0", "2026.12.2", "2027.1.1", "2026.12.10"]
        self.assertEqual("2027.1.1", newer("2025.12.4", tags))

    def test_a_later_release_in_the_same_year_still_counts(self):
        self.assertEqual("2025.12.5", newer("2025.12.4", ["2025.12.5", "2025.11.9"]))

    def test_an_older_year_is_never_offered(self):
        self.assertIsNone(newer("2025.12.4", ["2024.12.9", "2025.1.0"]))

    def test_a_major_version_is_still_never_crossed(self):
        self.assertEqual("1.10.0", newer("1.9.0", ["1.10.0", "2.0.0", "1000.0.0"]))
        self.assertIsNone(newer("999.1.0", ["1000.0.0", "2026.1.0"]))

    def test_an_old_small_numbered_tag_does_not_count_as_a_year(self):
        # Home Assistant's repository still holds 0.118.5 beside its years.
        self.assertIsNone(newer("2025.12.4", ["0.118.5", "2025.12.4"]))


class TagShapes(unittest.TestCase):
    """Tags other than a bare X.Y.Z were read as "up to date" without a look."""

    def test_a_suffix_is_followed_within_the_same_suffix(self):
        tags = ["16.4-alpine", "16.5-alpine", "16.6", "16.7-bookworm", "17.0-alpine"]
        self.assertEqual("16.5-alpine", newer("16.4-alpine", tags))

    def test_an_architecture_suffix_stays_on_its_architecture(self):
        tags = ["1.2.4-amd64", "1.2.5-arm64", "1.2.5"]
        self.assertEqual("1.2.4-amd64", newer("1.2.3-amd64", tags))

    def test_two_part_tags_follow_two_part_tags(self):
        self.assertEqual("1.4", newer("1.2", ["1.3", "1.4", "1.4.1", "2.0"]))

    def test_four_part_tags_follow_four_part_tags(self):
        self.assertEqual("v1.2.4.0", newer("v1.2.3.4", ["v1.2.3.5", "v1.2.4.0", "1.2.5"]))

    def test_a_build_counter_orders_after_the_version(self):
        tags = ["4.0.14.2939-ls294", "4.0.14.2939-ls300", "4.0.15.2941-ls301", "4.0.15.2941"]
        self.assertEqual("4.0.15.2941-ls301", newer("4.0.14.2939-ls294", tags))
        self.assertEqual("3.20.3-r2", newer("3.20.3-r1", ["3.20.3-r2", "3.20.3-r10x"]))
        self.assertEqual("1.2.3-10", newer("1.2.3-9", ["1.2.3-10", "1.2.3-8"]))

    def test_a_release_candidate_moves_on_to_its_release(self):
        self.assertEqual("1.3.0", newer("1.3.0-rc1", ["1.2.9", "1.3.0-rc1", "1.3.0"]))
        self.assertEqual("1.3.1", newer("1.3.0-rc1", ["1.3.0", "1.3.1", "1.4.0-rc1"]))

    def test_a_release_candidate_moves_to_a_later_candidate_of_the_same_version(self):
        self.assertEqual("1.3.0-rc2", newer("1.3.0-rc1", ["1.3.0-rc2", "1.3.0-beta5", "1.4.0-rc1"]))
        self.assertEqual("2026.1.0b3", newer("2026.1.0b2", ["2026.1.0b3", "2026.1.0b1"]))

    def test_a_release_is_never_moved_to_a_pre_release(self):
        tags = ["1.10.0-rc1", "1.9.1-beta.2", "2026.2.0b0"]
        self.assertIsNone(newer("1.9.0", tags))
        self.assertIsNone(newer("2026.1.3", tags))

    def test_a_suffix_starting_like_a_pre_release_is_a_suffix(self):
        self.assertEqual("1.2.4-alpine", newer("1.2.3-alpine", ["1.2.4-alpine", "1.2.4-amd64"]))
        self.assertEqual("16.7-bookworm", newer("16.6-bookworm", ["16.7-bookworm", "16.7"]))

    def test_rolling_and_unknown_shapes_offer_nothing(self):
        for tag in ("latest", "16", "16-alpine", "sha-1a2b3c", "2023-12-01", "version-1.2"):
            self.assertIsNone(newer(tag, ["16.1", "17", "2024-01-01", "version-1.3", "1.2.4"]), tag)


class FollowedShapes(unittest.TestCase):
    """A numbered tag that no rule follows is said, so "up to date" is not read as checked."""

    def test_numbered_tags_with_no_rule_are_not_followed(self):
        for tag in ("2023-12-01", "sha-1a2b3c4", "version-1.2", "1.2.3+build5", "python3.12-slim",
                    "20231201", "19991231-alpine"):
            self.assertFalse(REGISTRY.followed_shape(tag), tag)

    def test_versions_and_rolling_names_are(self):
        for tag in ("1.2.3", "v1.2", "16.4-alpine", "1.3.0-rc1", "latest", "stable", "16", "16-alpine", "1000", "30231201"):
            self.assertTrue(REGISTRY.followed_shape(tag), tag)


if __name__ == "__main__":
    unittest.main()
