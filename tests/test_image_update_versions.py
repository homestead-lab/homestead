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


if __name__ == "__main__":
    unittest.main()
