"""Who can reach what's own read-only rule (#TBD-exposure-map): the route
kinds the map counts are named, get and list only, in a rule of their own in
deploy.yaml, rbac.yaml and the chart, so the counts do not rest on the
Resources rule alone. The rule and this file go together: drop both and the
counts still work wherever the Resources rule stands. The expected rule is
built from homestead_exposure.ROUTE_KINDS, so a group or kind counted without
the rule fails here."""
import importlib.util
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import homestead_exposure as EXP

# The rule starts at its own comment; it is the rule lines that follow it.
MARKER = "# Who can reach what: counts the routes"
RULE_LINE = re.compile(r"\s+(- apiGroups: |resources: |verbs: )")
RULE = re.compile(r'- apiGroups: \[([^\]]*)\]\n\s+resources: \[([^\]]*)\]\n\s+verbs: \[([^\]]*)\]')


def granted(text):
    """{(group, kind)} the rule grants, and the verbs each of its parts has."""
    lines = text[text.index(MARKER):].splitlines()
    while lines and lines[0].lstrip().startswith("#"):
        lines.pop(0)
    block = []
    for line in lines:
        if not RULE_LINE.match(line):
            break
        block.append(line)
    pairs, verbs = set(), set()
    for groups, kinds, said in RULE.findall("\n".join(block)):
        verbs.add(tuple(v.strip() for v in said.split(",")))
        pairs |= {(g.strip().strip('"'), k.strip()) for g in groups.split(",") for k in kinds.split(",")}
    return pairs, verbs


class RouteCountRuleTest(unittest.TestCase):
    def expected(self):
        return {(group, kind) for group, kinds in EXP.ROUTE_KINDS.items() for kind in kinds}

    def test_deploy_yaml_names_exactly_the_route_kinds_counted_read_only(self):
        pairs, verbs = granted((ROOT / "deploy" / "deploy.yaml").read_text())
        self.assertEqual(pairs, self.expected())
        self.assertEqual(verbs, {("get", "list")})

    def test_rbac_yaml_and_the_chart_carry_it(self):
        spec = importlib.util.spec_from_file_location("render_rbac_for_test", ROOT / "scripts" / "render_rbac.py")
        render_rbac = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(render_rbac)
        rendered = (ROOT / "deploy" / "rbac.yaml").read_text()
        self.assertEqual(render_rbac.render(), rendered)
        for text in (rendered, (ROOT / "charts" / "homestead" / "templates" / "rbac.yaml").read_text()):
            self.assertEqual(granted(text), (self.expected(), {("get", "list")}))

    def test_the_rule_ends_at_its_last_rule_line_whatever_follows_it(self):
        text = (ROOT / "deploy" / "deploy.yaml").read_text()
        cut = text.index(MARKER)
        lines = text[cut:].splitlines(keepends=True)
        first = next(i for i, line in enumerate(lines) if not line.lstrip().startswith("#"))
        end = next(i for i in range(first, len(lines)) if not RULE_LINE.match(lines[i]))
        neighbour = '  # Another rule, with no comment of the expected kind.\n  - apiGroups: ["example.com"]\n' \
                    '    resources: [things]\n    verbs: [get]\n'
        moved = text[:cut] + "".join(lines[:end]) + neighbour + "".join(lines[end:])
        self.assertEqual(granted(moved), granted(text))
        self.assertEqual(granted(text)[0], self.expected())


if __name__ == "__main__":
    unittest.main()
