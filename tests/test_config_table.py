"""The Configuration table in docs/reference.md lists every setting Homestead reads
from its environment, with the default the code uses (#1698),
and the chart can set each of them."""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "server"))
import render_chart  # noqa: E402

READ = re.compile(r'(?:os\.environ\.get\(|os\.environ\[|os\.getenv\()\s*"([A-Z0-9_]+)"')
# Read from the environment, but not a setting a person makes:
NOT_SETTINGS = {
    "HOSTNAME": "Kubernetes sets it to the pod's name",
    "KUBERNETES_SERVICE_HOST": "Kubernetes' own",
    "KUBERNETES_SERVICE_PORT": "Kubernetes' own",
    "KUBERNETES_SERVICE_PORT_HTTPS": "Kubernetes' own",
    "HOMESTEAD_VERSION": "the image sets it",
    "NODEPROBE_SCRIPTS": "where the image keeps the probe's scripts",
    "ZYPP_CONF": "read on a host by a script Homestead sends, not by Homestead",
}


def table():
    text = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")
    section = text.split("\n## Configuration\n", 1)[1].split("\n## ", 1)[0]
    rows = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 3 and cells[0].startswith("`"):
            for name in re.findall(r"`([A-Z0-9_]+)`", cells[0]):
                rows[name] = cells[1]
    return rows


class ConfigurationTableTests(unittest.TestCase):
    def test_every_setting_the_server_reads_is_in_the_table(self):
        read = set()
        for path in (ROOT / "server").glob("*.py"):
            read |= set(READ.findall(path.read_text(encoding="utf-8")))
        missing = sorted(read - set(table()) - set(NOT_SETTINGS))
        self.assertEqual([], missing, "add them to docs/reference.md, Configuration")

    def test_the_files_helper_defaults_are_the_codes(self):
        import homestead_files as FILES
        rows = table()
        self.assertEqual(f"`{FILES.SESSION_SECONDS}`", rows["FILES_SESSION_SECONDS"])
        self.assertEqual(f"`{FILES.IDLE_SECONDS}`", rows["FILES_IDLE_SECONDS"])

    def test_the_chart_can_set_any_of_them(self):
        files = render_chart.files(render_chart.version())
        self.assertIn("\nextraEnv: []\n", files["values.yaml"])
        deployment = files["templates/homestead.yaml"]
        self.assertIn("toYaml .Values.extraEnv", deployment)
        self.assertIn("{{- fail", deployment.split("extraEnv", 1)[1])

    def test_extra_env_refuses_exactly_what_the_chart_and_the_image_set(self):
        """A name the chart sets twice would fight its own value; the refusal
        list has to follow the env list when either changes."""
        deployment = render_chart.files(render_chart.version())["templates/homestead.yaml"]
        container = deployment.split("        - name: homestead\n", 1)[1]
        env = container.split("          env:\n", 1)[1].split("          ports:", 1)[0]
        chart_sets = set(re.findall(r"^            - name: ([A-Z0-9_]+)$", env, re.M))
        refused = set(re.findall(r'"([A-Z0-9_]+)"', re.search(r"\$fixed := list ([^}]*)", deployment).group(1)))
        self.assertIn("HOMESTEAD_HELM_RELEASE", chart_sets)
        self.assertEqual(chart_sets | {"HOMESTEAD_VERSION", "NODEPROBE_SCRIPTS"}, refused)


if __name__ == "__main__":
    unittest.main()
