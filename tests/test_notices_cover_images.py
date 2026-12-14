"""THIRD_PARTY_NOTICES.md names every image Homestead starts in a cluster."""
import ast, re, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOTICES = (ROOT / "THIRD_PARTY_NOTICES.md").read_text()

# A registry reference with a tag, as a whole string literal in server code.
TAGGED = re.compile(r"^(?:(?:[a-z0-9-]+\.)+[a-z]+/|[a-z0-9_.-]+/)?[a-z0-9_.-]+(?:/[a-z0-9_.-]+)*:(?:v?\d[\w.-]*|latest)$")
# An image constant without a tag: IMAGE = "repo/name", SAMBA_IMAGE = os.environ.get("X", "repo/name:tag"), MINIO = "...".
CONSTANT = re.compile(r'^(?:[A-Z]+_)?(?:IMAGE|MINIO) *= *(?:os\.environ\.get\("[A-Z_]+", *)?"([^"]+)"', re.M)
# Images the server names without a constant of that kind.
NAMED_IN_CODE = ("rancher/k3s-upgrade", "rancher/rke2-upgrade")
# Homestead's own images, host:port or time-shaped strings and the sample references in form hints are not third-party images.
OWN = ("ghcr.io/homestead-lab/", "ghcr.io/wjcloudy/")
NOT_IMAGES = {"postgres:16", "nginx:1.2"}


def images_in_server_code():
    found = {}
    for path in sorted((ROOT / "server").glob("*.py")):
        text = path.read_text()
        for ref in CONSTANT.findall(text):
            found.setdefault(ref, path.name)
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and TAGGED.match(node.value) \
                    and not re.match(r"^[\d:]+$", node.value):
                found.setdefault(node.value, path.name)
    return {ref: file for ref, file in found.items()
            if not ref.startswith(OWN) and ref not in NOT_IMAGES and "svc:" not in ref
            and not re.match(r"^[0-9a-f]{4}:[0-9a-f]{4}$", ref) and not re.match(r"^\d+:\d+$", ref)}


def named(repo):
    """The notices name the repository in code quotes, possibly behind a registry host."""
    return re.search(r"`(?:[\w.-]+/)*" + re.escape(repo) + r"[`:]", NOTICES) is not None


def repository(ref):
    name = ref.split(":")[0]
    return name[len("docker.io/library/"):] if name.startswith("docker.io/library/") else name


class NoticesNameEveryImageTests(unittest.TestCase):
    def test_every_image_the_server_starts_is_in_the_notices(self):
        refs = images_in_server_code()
        self.assertGreaterEqual(len(refs), 6, "the scan found too few images; it needs updating")
        missing = sorted(f"{ref} ({file})" for ref, file in refs.items()
                         if not named(repository(ref)))
        self.assertEqual([], missing, "name each image, its use and its licence in THIRD_PARTY_NOTICES.md")

    def test_the_images_found_without_a_tag_are_named_too(self):
        for repo in NAMED_IN_CODE:
            with self.subTest(repo=repo):
                self.assertIn(repo, (ROOT / "server" / "homestead_components.py").read_text())
                self.assertTrue(named(repo))

    def test_the_notices_name_the_chart_publishers(self):
        for repo in ("https://charts.longhorn.io", "https://kube-vip.github.io/helm-charts", "https://rke2-charts.rancher.io"):
            with self.subTest(repo=repo):
                self.assertIn(repo, (ROOT / "server" / "homestead_addons.py").read_text())
                self.assertIn(repo, NOTICES)


if __name__ == "__main__":
    unittest.main()
