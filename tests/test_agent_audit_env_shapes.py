"""The AI agents' audit log hides every environment variable's value, in
each shape a caller may send env or environment in: a mapping, a
Kubernetes-style list of name/value items, or a Compose-style list of
NAME=value texts. Names stay readable; values never reach the log."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster
from test_mcp import AUDIT, TOOLS, Base, key

VALUE = "short-" + "value-1"
# An address with a login in it, built in pieces.
ADDRESS = "postgres://" + "app" + ":" + VALUE + "@db.example.com/app?ssl=1"


def setUpModule():
    unittest.enterModuleContext(no_cluster())


class EnvShapes(unittest.TestCase):
    def test_a_mapping_keeps_names_and_hides_values(self):
        self.assertEqual({"env": {"DB_URL": "(hidden)"}}, AUDIT.redact({"env": {"DB_URL": VALUE}}))

    def test_a_list_of_name_and_value_items_keeps_names_and_hides_values(self):
        sent = {"env": [{"name": "DB_URL", "value": VALUE},
                        {"name": "API_HOST", "valueFrom": {"secretKeyRef": {"name": "app", "key": "host"}}}]}
        self.assertEqual({"env": [{"name": "DB_URL", "value": "(hidden)"},
                                  {"name": "API_HOST", "valueFrom": "(hidden)"}]}, AUDIT.redact(sent))

    def test_a_list_of_name_equals_value_texts_keeps_names_and_hides_values(self):
        sent = {"environment": [f"DB_URL={VALUE}", "EMPTY="]}
        self.assertEqual({"environment": ["DB_URL=(hidden)", "EMPTY=(hidden)"]}, AUDIT.redact(sent))

    def test_a_name_that_is_not_a_variable_name_is_hidden_whole(self):
        sent = {"env": [{"name": "X=" + VALUE, "value": "v"}, {"name": ADDRESS}, ADDRESS, "=" + VALUE,
                        "A B=" + VALUE, "9X=" + VALUE]}
        self.assertEqual({"env": ["(hidden)"] * 6}, AUDIT.redact(sent))

    def test_variable_names_with_dots_and_dashes_are_kept(self):
        sent = {"env": ["app.mode=" + VALUE, {"name": "_my-var", "value": VALUE}]}
        self.assertEqual({"env": ["app.mode=(hidden)", {"name": "_my-var", "value": "(hidden)"}]},
                         AUDIT.redact(sent))

    def test_a_mapping_keeps_any_name_as_before(self):
        self.assertEqual({"env": {"X=odd name": "(hidden)"}}, AUDIT.redact({"env": {"X=odd name": VALUE}}))

    def test_any_other_item_in_the_list_is_hidden_whole(self):
        sent = {"env": [VALUE, 42, ["DB_URL", VALUE], {"value": VALUE}]}
        self.assertEqual({"env": ["(hidden)"] * 4}, AUDIT.redact(sent))

    def test_any_other_value_under_env_is_hidden_whole(self):
        for sent in (VALUE, 42, True):
            with self.subTest(sent=sent):
                self.assertEqual({"env": "(hidden)"}, AUDIT.redact({"env": sent}))
        self.assertEqual({"env": None, "environment": ""}, AUDIT.redact({"env": None, "environment": ""}))

    def test_a_long_list_is_cut_like_a_mapping(self):
        sent = {"env": [{"name": f"V{n}", "value": VALUE} for n in range(100)]}
        self.assertEqual(60, len(AUDIT.redact(sent)["env"]))

    def test_nested_env_lists_are_hidden_too(self):
        sent = {"settings": {"containers": [{"name": "web", "env": [f"DB_URL={VALUE}"]}]}}
        self.assertEqual({"settings": {"containers": [{"name": "web", "env": ["DB_URL=(hidden)"]}]}},
                         AUDIT.redact(sent))


class EnvListThroughTheTool(Base):
    def test_a_deploy_preview_with_a_list_env_is_recorded_without_its_values(self):
        settings = {"name": "web", "image": "nginx", "env": [{"name": "DB_URL", "value": VALUE}]}
        with mock.patch.object(TOOLS, "call", return_value={"ok": True}):
            result = self.call("preview_deploy", {"settings": settings}, key(["read", "containers:manage"], role="operator"))
        self.assertFalse(result["isError"], result)
        rows = AUDIT.recent()
        self.assertEqual([{"name": "DB_URL", "value": "(hidden)"}], rows[0]["args"]["settings"]["env"])
        self.assertNotIn(VALUE, str(rows))


if __name__ == "__main__":
    unittest.main()
