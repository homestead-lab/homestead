"""What the Dockerfile copies has to survive .dockerignore.

A path excluded there fails the build rather than the tests, so it only
shows up in CI after a tag has already been pushed.
"""
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def ignore_rules():
    rules = []
    for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            rules.append(line)
    return rules


def excluded(path, rules):
    """Docker's last-match-wins, for the plain prefix patterns this repo uses."""
    verdict = False
    for rule in rules:
        negate = rule.startswith("!")
        pattern = rule.lstrip("!")
        if path == pattern or path.startswith(pattern.rstrip("/") + "/"):
            verdict = not negate
    return verdict


def external_bases(dockerfile):
    """Each FROM that names an image from a registry, not scratch or an earlier stage."""
    stages, bases = set(), []
    for line in dockerfile.splitlines():
        match = re.match(r"FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?\s*$", line.strip(), re.IGNORECASE)
        if not match:
            continue
        image, stage = match.group(1), match.group(2)
        if image != "scratch" and image.lower() not in stages:
            bases.append(image)
        if stage:
            stages.add(stage.lower())
    return bases


class ImageContentTests(unittest.TestCase):
    def test_every_base_image_has_a_readable_tag_and_a_digest(self):
        bases = external_bases((ROOT / "Dockerfile").read_text(encoding="utf-8"))
        self.assertTrue(bases, "the Dockerfile builds on nothing?")
        for base in bases:
            with self.subTest(base=base):
                self.assertRegex(base.rsplit("/", 1)[-1], r"^[^:@]+:[\w.-]+@sha256:[0-9a-f]{64}$")

    def test_every_copied_path_reaches_the_build(self):
        rules = ignore_rules()
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        sources = []
        for line in dockerfile.splitlines():
            match = re.match(r"COPY (?:--\S+ )*(.+)", line.strip())
            if not match:
                continue
            parts = match.group(1).split()
            sources.extend(parts[:-1])          # the last argument is the destination
        self.assertTrue(sources, "the Dockerfile copies nothing?")
        for source in sources:
            with self.subTest(source=source):
                self.assertFalse(excluded(source, rules),
                                 f"{source} is copied by the Dockerfile but "
                                 ".dockerignore keeps it out of the build")

    def test_the_probe_scripts_are_in_the_image(self):
        """Without them an upgrade cannot carry the probe forward, and the
        install button has nothing to install."""
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

        self.assertIn("server/probe/*.py", dockerfile)
        self.assertFalse(excluded("server/probe/*.py", ignore_rules()))
        self.assertTrue((ROOT / "server" / "probe" / "probe.py").exists())
        self.assertTrue((ROOT / "server" / "probe" / "smart.py").exists())

    def test_runtime_code_does_not_import_the_removed_database_driver(self):
        import ast
        paths = [*(ROOT / "server").glob("*.py"), *(ROOT / "server/probe").glob("*.py"),
                 ROOT / "scripts/host-console.py"]
        for path in paths:
            source = path.read_text(encoding="utf-8")
            if "sqlite3" not in source:
                continue
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                    for name in names:
                        self.assertNotIn(name.split(".")[0], ("sqlite3", "_sqlite3"), str(path))


    def test_the_image_carries_homesteads_modules_compiled(self):
        """The image writes no bytecode at runtime (PYTHONDONTWRITEBYTECODE), so
        without compiled files every start compiles every module again: about
        1.9 s against 0.5 s on two cores (#1749). They are compiled after the
        server modules are copied, and before the image drops to its own user."""
        lines = [line.strip() for line in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()]
        copied = next(i for i, line in enumerate(lines) if re.match(r"COPY (?:--\S+ )*server/\*\.py /srv/$", line))
        compiled = [i for i, line in enumerate(lines) if re.fullmatch(r"RUN python -m compileall -q -l /srv", line)]
        user = next(i for i, line in enumerate(lines) if line.startswith("USER "))
        self.assertEqual(1, len(compiled), "one compileall of /srv's own modules")
        self.assertTrue(copied < compiled[0] < user, (copied, compiled, user))
        self.assertIn("PYTHONDONTWRITEBYTECODE=1", "\n".join(lines))

if __name__ == "__main__":
    unittest.main()
