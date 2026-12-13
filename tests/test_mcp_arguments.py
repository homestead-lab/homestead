"""An agent's tool arguments are checked against what the tool says it takes (#1709).

Language-model clients often send "false" as text, one name where a list is
asked for, or null for an argument they do not use. Homestead checked only the
argument names, so text "false" read as yes and did the reverse of what the
agent asked. Now a wrong type is refused before anything runs, and null is
refused too: an agent leaves out an argument it does not mean to give."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster
from test_mcp import Base, key, TOOLS, REQUESTS, MCP


def setUpModule():
    unittest.enterModuleContext(no_cluster())


STORAGE = key(["read", "storage:manage"], role="operator")
CONTAINERS = key(["read", "containers:manage", "containers:control"], role="operator")


class Refusing(Base):
    def refused(self, name, args, k, *words):
        with mock.patch.object(TOOLS, "call", return_value={"ok": True}) as call:
            result = self.call(name, args, k)
        self.assertTrue(result["isError"], result)
        text = json.loads(result["content"][0]["text"])["error"]
        for word in words:
            self.assertIn(word, text)
        self.assertFalse(call.called, "nothing runs when an argument has the wrong type")
        return text


class WrongTypesAreRefused(Refusing):
    def test_text_false_does_not_put_volumes_in_a_backup_group(self):
        """#1709: enabled "false" added the volumes instead of taking them out."""
        text = self.refused("assign_backups", {"volumes": ["pvc-a"], "name": "cameras", "enabled": "false"},
                            STORAGE, "enabled", "true or false")
        self.assertIn('"false"', text)

    def test_one_name_where_a_list_is_asked_for_is_refused(self):
        """#1709: volumes "pvc-a" was tried letter by letter."""
        self.refused("assign_backups", {"volumes": "pvc-a", "name": "cameras"}, STORAGE, "volumes", "list")

    def test_a_list_with_something_other_than_names_is_refused(self):
        self.refused("assign_backups", {"volumes": ["pvc-a", 7], "name": "cameras"}, STORAGE, "volumes[1]", "text")

    def test_text_false_does_not_dismiss_every_finished_job(self):
        """#1709: all "false" took every finished job off the list."""
        self.refused("dismiss_job", {"id": "op-1", "all": "false"}, CONTAINERS, "all", "true or false")

    def test_text_false_does_not_accept_a_capacity_review(self):
        """#1709: confirm_capacity "false" read as true and accepted the review's warnings."""
        self.refused("update_container_image", {"namespace": "lab", "name": "web", "capacity_token": "t1",
                                                "confirm_capacity": "false"}, CONTAINERS, "confirm_capacity")

    def test_a_number_sent_as_text_or_as_true_is_refused(self):
        self.refused("scale_container", {"namespace": "lab", "name": "web", "replicas": "3"}, CONTAINERS,
                     "replicas", "whole number")
        self.refused("scale_container", {"namespace": "lab", "name": "web", "replicas": True}, CONTAINERS,
                     "replicas", "whole number")

    def test_a_number_outside_its_range_is_refused(self):
        self.refused("scale_container", {"namespace": "lab", "name": "web", "replicas": 500}, CONTAINERS,
                     "replicas", "100")
        self.refused("create_volume", {"namespace": "lab", "name": "data", "size_gb": 0}, STORAGE, "size_gb", "more than 0")

    def test_a_value_outside_its_choices_is_refused(self):
        self.refused("assign_backups", {"volumes": ["pvc-a"], "name": "cameras", "kind": "everything"}, STORAGE,
                     "kind", "group", "job")

    def test_a_missing_required_argument_is_refused(self):
        self.refused("assign_backups", {"volumes": ["pvc-a"]}, STORAGE, "name")

    def test_a_wrong_type_inside_a_list_of_objects_is_refused(self):
        self.refused("preview_container_rebalance", {"picks": [{"id": "lab/web"}]}, key(), "picks[0]", "to")
        self.refused("preview_container_rebalance", {"picks": [{"id": "lab/web", "to": "n1", "x": 1}]}, key(),
                     "picks[0]", "x")

    def test_a_destructive_tool_with_a_wrong_type_files_no_request(self):
        before = REQUESTS.pending_count()
        self.refused("run_container_command", {"namespace": "lab", "name": "web", "container": "web", "argv": "ls -la"}, CONTAINERS,
                     "argv", "list")
        self.assertEqual(before, REQUESTS.pending_count(), "no request is filed for a person")

    def test_following_a_request_needs_its_id_as_text(self):
        result = self.call("get_agent_request", {"id": 12}, CONTAINERS)
        self.assertTrue(result["isError"])
        self.assertIn("id must be text, not the number 12", json.loads(result["content"][0]["text"])["error"])

    def test_a_number_that_is_not_finite_is_refused(self):
        for value in (float("nan"), float("inf")):
            self.refused("create_volume", {"namespace": "lab", "name": "data", "size_gb": value}, STORAGE,
                         "size_gb must be a number")

    def test_an_address_with_spaces_around_it_is_an_address(self):
        """The IPAM routes strip spaces, so the check does too."""
        import homestead_mcp_args as ARGS
        self.assertEqual({"ip": " 192.0.2.10 "}, ARGS.check({"ip": " 192.0.2.10 "}, TOOLS.BY_NAME["get_ip_record"].schema))
        with self.assertRaisesRegex(ARGS.ArgumentError, "ip must be an IPv4 address"):
            ARGS.check({"ip": " 192.0.2.300 "}, TOOLS.BY_NAME["get_ip_record"].schema)

    def test_an_address_a_length_and_a_form_are_checked(self):
        k = key(["read", "network:manage"], role="operator")
        self.refused("get_ip_record", {"ip": "192.0.2.300"}, k, "ip", "IPv4 address")
        self.refused("save_ip_record", {"settings": {"ip": "192.0.2.10", "name": "a" * 61}}, k,
                     "settings.name", "at most 60 characters")
        self.refused("save_ip_record", {"settings": {"ip": "192.0.2.10"}, "revision": "old"}, k, "revision", "form")


class RightTypesStillRun(Base):
    def test_real_false_takes_volumes_out_of_a_group(self):
        with mock.patch.object(TOOLS, "call", return_value={"ok": True}) as call:
            result = self.call("assign_backups", {"volumes": ["pvc-a"], "name": "cameras", "enabled": False}, STORAGE)
        self.assertFalse(result["isError"], result)
        self.assertEqual({"volumes": ["pvc-a"], "name": "cameras", "enabled": False}, call.call_args[1]["body"])

    def test_a_whole_number_sent_as_a_decimal_is_a_whole_number(self):
        with mock.patch.object(TOOLS, "call", return_value={"ok": True}) as call:
            result = self.call("scale_container", {"namespace": "lab", "name": "web", "replicas": 2.0}, CONTAINERS)
        self.assertFalse(result["isError"], result)
        replicas = call.call_args[1]["body"]["replicas"]
        self.assertEqual((2, int), (replicas, type(replicas)), "handed on as a whole number")


class NullIsRefused(Refusing):
    """Null is never a value: an agent leaves out an argument it does not mean to give (#1709)."""

    def test_null_for_an_optional_argument_is_refused(self):
        """enabled null removed the volumes, the opposite of the tool's default (add)."""
        self.refused("assign_backups", {"volumes": ["pvc-a"], "name": "cameras", "enabled": None}, STORAGE,
                     "enabled must be true or false, not null")

    def test_null_for_a_required_argument_is_refused(self):
        self.refused("assign_backups", {"volumes": ["pvc-a"], "name": None}, STORAGE, "name must be text, not null")

    def test_null_inside_an_argument_is_refused(self):
        self.refused("preview_container_rebalance", {"picks": [{"id": "lab/web", "to": None}]}, key(),
                     "picks[0].to must be text, not null")
        self.refused("assign_backups", {"volumes": ["pvc-a", None], "name": "cameras"}, STORAGE,
                     "volumes[1] must be text, not null")


class EmptyResultsAreFailures(Base):
    def test_a_backup_group_change_that_changed_no_volume_is_an_error(self):
        """#1709: every volume failed and the agent was told ok."""
        answer = {"ok": False, "updated": [], "failed": ["pvc-gone: not found"],
                  "error": "No volume was changed. pvc-gone: not found"}
        with mock.patch.object(TOOLS, "call", return_value=answer):
            result = self.call("assign_backups", {"volumes": ["pvc-gone"], "name": "cameras"}, STORAGE)
        self.assertTrue(result["isError"])
        self.assertIn("No volume was changed. pvc-gone", result["content"][0]["text"])


class EverySchemaIsChecked(unittest.TestCase):
    def test_every_tool_uses_only_what_the_check_understands(self):
        """A keyword the check does not know would leave that argument unchecked."""
        import homestead_mcp_args as ARGS
        schemas = [(t.name, t.schema) for t in TOOLS.TOOLS] + [(MCP.FOLLOW["name"], MCP.FOLLOW["inputSchema"])]
        for name, schema in schemas:
            with self.subTest(tool=name):
                self.assertEqual([], ARGS.unknown_keywords(schema))


if __name__ == "__main__":
    unittest.main()
