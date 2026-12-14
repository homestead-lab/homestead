"""Every store Homestead keeps is in a configuration backup part, or named as
not configuration with a reason (homestead_config_parts.NOT_CONFIGURATION),
so a new setting cannot be left out of the backup without anyone deciding."""
import re
import sys
import unittest
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER))
import homestead_config_parts as PARTS
import homestead_names as NAMES

OBJECT_KEY = re.compile(r"""object_name\(\s*['"]([a-z0-9-]+)['"]""")
FILE_NAME = re.compile(r"""['"]([A-Za-z0-9._-]+\.jsonl?)['"]""")
# A name a module writes outright: CONFIGMAP = "…", JOIN_SECRET = "…", any
# constant NAME = "homestead-…" (a prefix ending in "-" is not a name), and
# a path written out, configmaps/homestead-… or secrets/homestead-….
LITERAL = re.compile(r"""^\s*[A-Z_]*(?:CONFIGMAP|SECRET|_MAP|CONFIG|_CM)\s*=\s*['"]([a-z0-9-]+)['"]"""
                     r"""|^\s*[A-Z_]+\s*=\s*['"](homestead-[a-z0-9-]*[a-z0-9])['"]"""
                     r"""|(?:configmaps|secrets)/(homestead-[a-z0-9-]*[a-z0-9])(?![a-z0-9-])""", re.M)


def found(pattern):
    names = set()
    for path in sorted(SERVER.rglob("*.py")):
        for match in pattern.findall(path.read_text(encoding="utf-8")):
            names.update([match] if isinstance(match, str) else [m for m in match if m])
    return names


class ConfigPartsCoverTests(unittest.TestCase):
    def setUp(self):
        self.parts = PARTS.parts("lab", "lab", NAMES.object_name("settings"))
        self.in_parts = {name for p in self.parts for _, _, name in p.get("objects") or []}

    def test_every_homestead_object_is_in_a_part_or_named_as_not_configuration(self):
        placed = {key for key in found(OBJECT_KEY)
                  if NAMES.object_name(key) in self.in_parts or key in PARTS.PIECE_STORES["objects"]
                  or key in PARTS.NOT_CONFIGURATION["objects"]}
        self.assertEqual(set(), found(OBJECT_KEY) - placed,
                         "put it in a part (homestead_config_parts), or in NOT_CONFIGURATION with the reason")

    def test_every_object_a_module_names_outright_is_in_a_part_or_named_as_not_configuration(self):
        literals = found(LITERAL)
        for name in ("homestead-iso-library", "homestead-install", "homestead-allocation-auth",
                     "homestead-cluster-shutdown", "homestead-clusters"):
            self.assertIn(name, literals, "the scan sees names written as constants and as paths")
        placed = {name for name in literals if name in self.in_parts or name in PARTS.PIECE_STORES["literals"]
                  or name in PARTS.NOT_CONFIGURATION["literals"]}
        self.assertEqual(set(), literals - placed,
                         "put it in a part (homestead_config_parts), or in NOT_CONFIGURATION with the reason")

    def test_every_data_file_is_in_a_part_or_named_as_not_configuration(self):
        placed = set(PARTS.PIECE_STORES["files"]) | set(PARTS.NOT_CONFIGURATION["files"])
        self.assertEqual(set(), found(FILE_NAME) - placed,
                         "put it in a part (homestead_config_parts), or in NOT_CONFIGURATION with the reason")

    def test_nothing_is_named_that_homestead_no_longer_keeps(self):
        arriving = set(PARTS.ARRIVING)
        self.assertEqual(set(), set(PARTS.NOT_CONFIGURATION["objects"]) - found(OBJECT_KEY) - arriving)
        self.assertEqual(set(), set(PARTS.NOT_CONFIGURATION["files"]) - found(FILE_NAME) - arriving)
        self.assertEqual(set(), set(PARTS.PIECE_STORES["files"]) - found(FILE_NAME) - arriving)
        self.assertEqual(set(), (set(PARTS.NOT_CONFIGURATION["literals"]) | set(PARTS.PIECE_STORES["literals"]))
                         - found(LITERAL) - arriving)

    def test_a_name_still_arriving_is_placed_and_names_its_pull_request(self):
        listed = set()
        for stores in (PARTS.NOT_CONFIGURATION, PARTS.PIECE_STORES):
            for kind in ("objects", "literals", "files"):
                listed |= set(stores[kind])
        for name, request in PARTS.ARRIVING.items():
            self.assertIn(name, listed, "an arriving name is placed like any other")
            self.assertRegex(request, r"^#[0-9]+$", name)

    def test_a_store_is_in_a_part_or_not_configuration_never_both(self):
        self.assertEqual(set(), set(PARTS.PIECE_STORES["files"]) & set(PARTS.NOT_CONFIGURATION["files"]))
        both = {key for key in PARTS.NOT_CONFIGURATION["objects"] if NAMES.object_name(key) in self.in_parts}
        self.assertEqual(set(), both | (set(PARTS.PIECE_STORES["objects"]) & set(PARTS.NOT_CONFIGURATION["objects"])))

    def test_every_reason_is_said(self):
        for kind in ("objects", "literals", "files"):
            for name, reason in PARTS.NOT_CONFIGURATION[kind].items():
                self.assertTrue(reason, name)

    def test_each_piece_store_names_a_part(self):
        labels = {p["label"] for p in self.parts}
        for kind in ("objects", "literals", "files"):
            for name, label in PARTS.PIECE_STORES[kind].items():
                self.assertIn(label, labels, name)


if __name__ == "__main__":
    unittest.main()
