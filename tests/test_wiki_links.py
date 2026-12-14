"""The wiki and reference name places in the app and in each other that exist."""
import re, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
WIKI = DOCS / "wiki"
PAGES = sorted(WIKI.glob("*.md")) + [DOCS / "reference.md", DOCS / "design.md"]
SETTINGS_JS = (ROOT / "web" / "js" / "views-settings.js").read_text()
NETWORK_JS = (ROOT / "web" / "js" / "views-network.js").read_text()

# Names the page used before the 8 November renaming to virtual IPs.
OLD_NAMES = ("Workload VIPs", "Add VIP", "Add VIPs", "Specific VIP", "workload VIP")


def slug(heading):
    heading = re.sub(r"[`*_]|\[([^\]]*)\]\([^)]*\)", lambda m: m.group(1) or "", heading.strip().lower())
    return re.sub(r"\s", "-", re.sub(r"[^\w\s-]", "", heading))


def anchors(path):
    seen, found = {}, set()
    in_code = False
    for line in path.read_text().splitlines():
        if line.startswith("```"):
            in_code = not in_code
        match = None if in_code else re.match(r"#{1,6}\s+(.*?)\s*#*\s*$", line)
        if match:
            base = slug(match.group(1))
            count = seen.get(base, 0)
            seen[base] = count + 1
            found.add(base if not count else f"{base}-{count}")
    return found


def section_labels():
    block = SETTINGS_JS[SETTINGS_JS.index("const SETTINGS_SECTIONS"):]
    block = block[:block.index("];")]
    return set(re.findall(r'^\s*\["[a-z]+", "([^"]+)"', block, re.M)) | {"All settings"}


def network_labels():
    block = NETWORK_JS[NETWORK_JS.index("const NETWORK_SECTIONS"):]
    block = block[:block.index("];")]
    return set(re.findall(r'^\s*\["[a-z]+", "([^"]+)"', block, re.M))


def bold_paths(text, root):
    flat = re.sub(r"\s+", " ", text)
    for match in re.finditer(r"\*\*" + root + r" [→›] ([^*]+)\*\*", flat):
        yield re.split(r" [→›] ", match.group(1))[0].strip()


class WikiLinkTests(unittest.TestCase):
    def test_page_links_point_at_headings_that_exist(self):
        broken = []
        for page in sorted(WIKI.glob("*.md")):
            text = re.sub(r"```.*?```", "", page.read_text(), flags=re.S)
            for target in re.findall(r"\]\(([^)\s]+)\)", text):
                if "://" in target or target.startswith(("mailto:", "/")):
                    continue
                name, _, anchor = target.partition("#")
                other = page if not name else WIKI / (name + ".md")
                if name and not other.exists():
                    continue          # a missing page is another test's concern
                if anchor and anchor not in anchors(other):
                    broken.append(f"{page.name}: {target}")
        self.assertEqual([], broken)

    def test_settings_paths_start_with_a_section_of_the_settings_page(self):
        labels = section_labels()
        self.assertIn("Placement", labels)
        wrong = []
        for page in PAGES:
            for first in bold_paths(page.read_text(), "Settings"):
                if first not in labels:
                    wrong.append(f"{page.name}: Settings → {first}")
        self.assertEqual([], wrong)

    def test_networking_paths_start_with_a_section_of_the_networking_page(self):
        labels = network_labels()
        self.assertIn("Virtual IPs", labels)
        wrong = []
        for page in PAGES:
            for first in bold_paths(page.read_text(), "Networking"):
                if first not in labels:
                    wrong.append(f"{page.name}: Networking → {first}")
        self.assertEqual([], wrong)

    def test_the_old_virtual_ip_names_are_gone(self):
        found = [f"{page.name}: {name}" for page in PAGES for name in OLD_NAMES if name in page.read_text()]
        self.assertEqual([], found)


if __name__ == "__main__":
    unittest.main()
