"""Data files say which format they are in, so a rolled-back Homestead
refuses a file a newer release wrote instead of misreading it (#1788).

A store registered in homestead_shared.FORMATS gets a top-level "format"
number from the shared writer. The shared reader hands the value back
without it, reads a file with no number (one an older release wrote) as
before, and refuses a file with a higher number than this release knows:
SHARED.Unreadable, and nothing is saved over the file."""
import contextlib
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_os_rollout as OS_ROLLOUT
import homestead_shared as SHARED
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes.kube import no_cluster

STORE = "os-rollout.json"


def setUpModule():
    unittest.enterModuleContext(no_cluster())


class Base(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.object(OS_ROLLOUT, "DATA_DIR", self.data))
        self.stack.enter_context(mock.patch("sys.stdout", new_callable=lambda: open(os.devnull, "w")))
        self.path = os.path.join(self.data, STORE)

    def put(self, value):
        text = json.dumps(value, indent=1, sort_keys=True)
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return text

    def raw(self):
        with open(self.path, encoding="utf-8") as handle:
            return handle.read()

    def newer(self):
        return self.put({"format": 1000, "settings": {"manage": "homestead"},
                         "rollout": {"status": "running", "node": {"name": "node-a"}}})


class TheWriterSaysTheFormat(Base):
    def test_a_registered_store_is_saved_with_its_format(self):
        OS_ROLLOUT.save_settings({"manage": "homestead"}, check_host=False)
        saved = json.loads(self.raw())
        self.assertEqual(SHARED.FORMATS[STORE], saved["format"])
        self.assertEqual("homestead", saved["settings"]["manage"])

    def test_the_format_is_not_part_of_what_a_reader_gets(self):
        OS_ROLLOUT.save_settings({"manage": "homestead"}, check_host=False)
        self.assertNotIn("format", OS_ROLLOUT._load())
        self.assertNotIn("format", SHARED.read_json(self.path, {}))

    def test_the_callers_value_is_left_as_it_was(self):
        value = {"settings": {}}
        SHARED.write_json(self.path, value)
        self.assertEqual({"settings": {}}, value)

    def test_an_unregistered_store_is_saved_as_it_is(self):
        other = os.path.join(self.data, "something-else.json")
        SHARED.write_json(other, {"a": 1})
        with open(other, encoding="utf-8") as handle:
            self.assertEqual({"a": 1}, json.load(handle))

    def test_a_save_that_changes_nothing_still_leaves_the_file(self):
        SHARED.write_json(self.path, {"settings": {}})
        self.assertIsNone(SHARED.write_json(self.path, {"settings": {}}))


class TheReaderKnowsTheFormat(Base):
    def test_a_file_from_before_formats_reads_as_before(self):
        self.put({"settings": {"manage": "homestead"}})
        self.assertEqual({"settings": {"manage": "homestead"}}, OS_ROLLOUT._load())
        self.assertEqual("homestead", OS_ROLLOUT.settings()["manage"])

    def test_this_releases_format_reads(self):
        self.put({"format": SHARED.FORMATS[STORE], "settings": {"manage": "homestead"}})
        self.assertEqual({"settings": {"manage": "homestead"}}, OS_ROLLOUT._load())

    def test_a_newer_format_is_refused_with_a_clear_message(self):
        self.newer()
        with self.assertRaises(SHARED.Unreadable) as raised:
            OS_ROLLOUT._load()
        message = str(raised.exception)
        self.assertIn(STORE, message)
        self.assertIn("saved by a newer Homestead release.", message)
        self.assertIn("changed nothing and kept the file.", message)

    def test_a_newer_format_is_refused_through_an_open_file_too(self):
        self.newer()
        with open(self.path, encoding="utf-8") as handle:
            with self.assertRaises(SHARED.Unreadable):
                SHARED.parse_json(handle, self.path, {})

    def test_a_format_that_is_not_a_number_is_refused(self):
        for value in ("2", None, True, 1.5, 0, -1, [1]):
            with self.subTest(value=value):
                self.put({"format": value, "settings": {}})
                with self.assertRaises(SHARED.Unreadable):
                    OS_ROLLOUT._load()

    def test_an_unregistered_store_keeps_a_format_field_of_its_own(self):
        other = os.path.join(self.data, "something-else.json")
        with open(other, "w", encoding="utf-8") as handle:
            json.dump({"format": 99, "a": 1}, handle)
        self.assertEqual({"format": 99, "a": 1}, SHARED.read_json(other, {}))


class ANewerFileIsNeverSavedOver(Base):
    def test_update_file_saves_nothing_and_does_not_call_the_change(self):
        text = self.newer()
        called = []
        with self.assertRaises(SHARED.Unreadable):
            SHARED.update_file(self.path, lambda value: called.append(value), threading.Lock(), {})
        self.assertEqual([], called)
        self.assertEqual(text, self.raw())

    def test_saving_os_update_settings_refuses_and_keeps_the_file(self):
        text = self.newer()
        with self.assertRaises(SHARED.Unreadable):
            OS_ROLLOUT.save_settings({"manage": "ubuntu"}, check_host=False)
        self.assertEqual(text, self.raw())

    def test_stop_refuses_and_keeps_the_file(self):
        text = self.newer()
        with self.assertRaises(SHARED.Unreadable):
            OS_ROLLOUT.stop()
        self.assertEqual(text, self.raw())

    def test_the_os_update_round_does_nothing_and_keeps_the_file(self):
        text = self.newer()
        # The module's own ways out to hosts and the cluster, each recording any use.
        host = mock.Mock()
        seams = {"kget": mock.Mock(return_value={"items": []}), "host_os": host, "reboot": mock.Mock(),
                 "operation": mock.Mock(return_value=None), "announce": mock.Mock()}
        with mock.patch.object(OS_ROLLOUT, "platform", lambda *a: {"distribution": "k3s"}), \
                mock.patch.multiple(OS_ROLLOUT, **seams):
            with self.assertRaises(SHARED.Unreadable):
                OS_ROLLOUT.tick()
        self.assertEqual([], host.mock_calls, "no host is read or changed from a file this release cannot read")
        for name in ("reboot", "announce"):
            self.assertFalse(seams[name].called, f"{name} ran from a file this release cannot read")
        self.assertEqual(text, self.raw())


if __name__ == "__main__":
    unittest.main()
