"""Moves every place that names Homestead's release to a new version.

    python scripts/bump_version.py 2.8.80

The release is named in server/homestead_version.py, the manifests, the version line
under the page's wordmark, the service worker and a test; this changes all of them, then
regenerates the files made from the manifest. The page names its own files ?v=page: the
server puts the running build's name there as it serves it (and build_demo_site.py for
the demo), so a release no longer rewrites those.
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = ("README.md", "docs/reference.md", "deploy/deploy.yaml", "server/homestead_version.py", "scripts/install.sh", "tests/test_deploy.py", "web/index.html",
         "web/js/auth.js", "web/js/core.js", "web/js/demo.js", "web/sw.js")
GENERATED = ("scripts/render_nodeprobe.py", "scripts/render_rbac.py", "scripts/render_chart.py")


def current():
    source = (ROOT / "server" / "homestead_version.py").read_text(encoding="utf-8")
    return re.search(r'^VERSION = "(\d+\.\d+\.\d+(?:-dev\.\d+)?)"', source, re.M).group(1)


def main(new):
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-dev\.[1-9]\d*)?", new):
        sys.exit("give the new version as MAJOR.MINOR.PATCH or MAJOR.MINOR.PATCH-dev.N")
    old = current()
    # A stable version is also the prefix of its previews. Historical preview
    # references must not acquire a second suffix when stable moves to Dev.
    pattern = re.compile(re.escape(old) + r"(?![\d]|-dev\.)")
    for name in FILES:
        path = ROOT / name
        text = path.read_text(encoding="utf-8")
        path.write_text(pattern.sub(new, text), encoding="utf-8", newline="")
    for script in GENERATED:
        subprocess.run([sys.executable, str(ROOT / script)], check=True, stdout=subprocess.DEVNULL)
    print(f"{old} -> {new}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "")
