"""The UPS: a read-only NUT client, its settings, its loop and its alerts."""
import ast
import inspect
import json
import os
import socket
import socketserver
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import homestead_ups as UPS  # noqa: E402


def _quoted(value):
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


class FakeUpsd:
    """A real upsd stand-in on 127.0.0.1 (an ephemeral port) for LIST VAR and
    LOGOUT. It answers from a dict in pieces of `chunk` bytes, `delay` seconds
    apart; `hang` sends the start of the answer and never its END, `cut` sends
    the start and closes the connection, `flood` sends that many bytes of VAR
    lines, and `err` answers ERR <err>. `raw` is every byte the client sent and
    `lines` the lines in it."""

    def __init__(self, ups, variables, *, chunk=4096, delay=0.0, hang=False, cut=False, flood=0, err=None):
        self.ups, self.variables = ups, variables
        self.chunk, self.delay, self.hang, self.cut, self.flood, self.err = chunk, delay, hang, cut, flood, err
        self.raw, self.lines = b"", []
        self._done = threading.Event()

    def _answer(self, ups):
        if self.err:
            return f"ERR {self.err}\n".encode()
        head = f"BEGIN LIST VAR {ups}\n".encode()
        body = b"".join(f"VAR {ups} {name} {_quoted(value)}\n".encode() for name, value in self.variables.items())
        if self.flood:
            line = f'VAR {ups} ups.filler "{"x" * 200}"\n'.encode()
            body += line * (self.flood // len(line) + 1)
        if self.hang or self.cut:
            return head + body
        return head + body + f"END LIST VAR {ups}\n".encode()

    def _send(self, conn, data):
        for start in range(0, len(data), self.chunk):
            conn.sendall(data[start:start + self.chunk])
            if self.delay:
                time.sleep(self.delay)

    def __enter__(self):
        fake = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                reader = self.request.makefile("rb")
                try:
                    while True:
                        line = reader.readline(4096)
                        if not line:
                            return
                        fake.raw += line
                        text = line.decode().rstrip("\n")
                        fake.lines.append(text)
                        if text == "LOGOUT":
                            self.request.sendall(b"OK Goodbye\n")
                            return
                        if text.startswith("LIST VAR "):
                            fake._send(self.request, fake._answer(text[len("LIST VAR "):]))
                            if fake.cut:
                                return
                            if fake.hang:
                                fake._done.wait(10)
                                return
                        else:
                            self.request.sendall(b"ERR UNKNOWN-COMMAND\n")
                except OSError:
                    return
                finally:
                    reader.close()

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self._done.set()
        self.server.shutdown()
        self.server.server_close()   # joins the handler threads
        self.thread.join(5)


ASKED = b"LIST VAR rack\nLOGOUT\n"


class Protocol(unittest.TestCase):
    def test_list_vars_reads_a_whole_answer_sent_a_byte_at_a_time(self):
        with FakeUpsd("rack", {"ups.status": "OB DISCHRG", "battery.charge": "71",
                               "device.model": 'Back "UPS" 700'}, chunk=1) as fake:
            got = UPS.list_vars(["127.0.0.1"], fake.port, "rack")
        self.assertEqual(got["ups.status"], "OB DISCHRG")
        self.assertEqual(got["battery.charge"], "71")
        self.assertEqual(got["device.model"], 'Back "UPS" 700')
        self.assertEqual(fake.lines, ["LIST VAR rack", "LOGOUT"])

    def test_it_sends_exactly_list_var_and_logout_and_nothing_else(self):
        with FakeUpsd("rack", {"ups.status": "OL"}) as fake:
            UPS.list_vars(["127.0.0.1"], fake.port, "rack")
        self.assertEqual(fake.raw, ASKED)

    def test_a_slow_answer_inside_the_deadline_is_read(self):
        with FakeUpsd("rack", {"ups.status": "OL", "battery.charge": "100"}, chunk=8, delay=0.02) as fake:
            got = UPS.list_vars(["127.0.0.1"], fake.port, "rack", timeout=3)
        self.assertEqual(got, {"ups.status": "OL", "battery.charge": "100"})
        self.assertEqual(fake.raw, ASKED)

    def test_an_answer_that_never_ends_stops_at_the_deadline(self):
        with FakeUpsd("rack", {"ups.status": "OL"}, hang=True) as fake:
            started = time.monotonic()
            with self.assertRaisesRegex(UPS.NutError, "did not finish its answer within 0.5 seconds"):
                UPS.list_vars(["127.0.0.1"], fake.port, "rack", timeout=0.5)
            self.assertLess(time.monotonic() - started, 2.0)

    def test_a_slow_trickle_cannot_stretch_the_deadline(self):
        # Every piece arrives well inside a receive's own timeout; the whole
        # answer does not arrive inside the read's one deadline.
        with FakeUpsd("rack", {"ups.status": "OL", "battery.charge": "100"}, chunk=1, delay=0.05) as fake:
            started = time.monotonic()
            with self.assertRaises(UPS.NutError):
                UPS.list_vars(["127.0.0.1"], fake.port, "rack", timeout=0.5)
            self.assertLess(time.monotonic() - started, 2.0)

    def test_an_answer_cut_off_is_refused_and_never_a_reading(self):
        with FakeUpsd("rack", {"ups.status": "OB"}, cut=True) as fake:
            with self.assertRaisesRegex(UPS.NutError, "closed the connection before its answer ended"):
                UPS.list_vars(["127.0.0.1"], fake.port, "rack")

    def test_an_answer_over_the_cap_is_refused(self):
        with FakeUpsd("rack", {}, flood=UPS.MAX_ANSWER + 1) as fake:
            with self.assertRaisesRegex(UPS.NutError, "over 64 KiB"):
                UPS.list_vars(["127.0.0.1"], fake.port, "rack")

    def test_an_unknown_ups_names_the_ups_and_still_says_only_list_var_and_logout(self):
        with FakeUpsd("rack", {}, err="UNKNOWN-UPS") as fake:
            with self.assertRaisesRegex(UPS.NutError, "The NUT server has no UPS named rack"):
                UPS.list_vars(["127.0.0.1"], fake.port, "rack")
        self.assertEqual(fake.raw, ASKED)

    def test_err_answers_are_put_in_words(self):
        for code, words in (("ACCESS-DENIED", "refused the read"), ("DATA-STALE", "no fresh data"),
                            ("DRIVER-NOT-CONNECTED", "driver is not running"),
                            ("FOO", r"an error Homestead does not know \(ERR FOO\)")):
            with FakeUpsd("rack", {}, err=code) as fake:
                with self.assertRaisesRegex(UPS.NutError, words):
                    UPS.list_vars(["127.0.0.1"], fake.port, "rack")

    def test_a_closed_port_is_a_connection_error(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with self.assertRaises(OSError):
            UPS.list_vars(["127.0.0.1"], port, "rack", timeout=1)

    def test_a_name_that_would_add_a_protocol_line_never_reaches_the_socket(self):
        with mock.patch.object(UPS.OUTAGE, "_connect") as connect:
            for name in ("rack\nINSTCMD rack load.off", "rack FSD", ""):
                with self.assertRaises(UPS.NutError):
                    UPS.list_vars(["127.0.0.1"], 3493, name)
        connect.assert_not_called()

    def test_parse_list_var_refuses_a_cut_answer_and_another_ups(self):
        good = ["BEGIN LIST VAR rack", 'VAR rack ups.status "OL"', "END LIST VAR rack"]
        self.assertEqual(UPS.parse_list_var("rack", good), {"ups.status": "OL"})
        with self.assertRaises(UPS.NutError):
            UPS.parse_list_var("rack", good[:-1])
        with self.assertRaises(UPS.NutError):
            UPS.parse_list_var("other", good)
        with self.assertRaises(UPS.NutError):
            UPS.parse_list_var("rack", [good[0], "VAR rack ups.status OL", good[2]])

    def test_the_module_holds_no_command_that_changes_the_ups(self):
        # Every string the code (not a docstring) holds: none is a command
        # that signs in or changes the UPS (NUT's network protocol).
        tree = ast.parse(inspect.getsource(UPS))
        docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                      if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and node.body
                      and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
        held = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
                and isinstance(node.value, (str, bytes)) and id(node) not in docstrings]
        for text in held:
            text = text.decode() if isinstance(text, bytes) else text
            if text == "FSD":       # a status word read from ups.status (KNOWN_FLAGS), never sent
                continue
            for command in ("INSTCMD", "SET ", "FSD", "LOGIN", "USERNAME", "PASSWORD", "PRIMARY", "MASTER"):
                self.assertNotIn(command, text.upper() if command != "FSD" else text, (command, text))


# Recorded from a real upsd (NUT 2.8.5, the dummy-ups driver, on 2 Dec 2026):
# the whole LIST VAR answer for a UPS on mains, and one line with escapes.
# Only the bytes upsd sent; LOGOUT's "OK Goodbye" is not part of the answer.
REAL_UPSD_MAINS = (
    'BEGIN LIST VAR ups\n'
    'VAR ups battery.charge "100"\n'
    'VAR ups battery.runtime "3600"\n'
    'VAR ups device.mfr "Dummy Manufacturer"\n'
    'VAR ups device.model "Smart Rack 1500  test"\n'
    'VAR ups device.type "ups"\n'
    'VAR ups driver.debug "0"\n'
    'VAR ups driver.flag.allow_killpower "0"\n'
    'VAR ups driver.name "dummy-ups"\n'
    'VAR ups driver.parameter.mode "dummy-once"\n'
    'VAR ups driver.parameter.pollinterval "1"\n'
    'VAR ups driver.parameter.port "/var/lib/nutcheck/ups.dev"\n'
    'VAR ups driver.parameter.synchronous "auto"\n'
    'VAR ups driver.state "updateinfo"\n'
    'VAR ups driver.version "2.8.5"\n'
    'VAR ups driver.version.internal "0.25"\n'
    'VAR ups ups.load "20"\n'
    'VAR ups ups.mfr "Dummy Manufacturer"\n'
    'VAR ups ups.model "Smart Rack 1500  test"\n'
    'VAR ups ups.status "OL"\n'
    'END LIST VAR ups\n')
REAL_UPSD_ESCAPED_LINE = 'VAR ups ups.model "Smart \\"Rack\\" 1500 \\\\ test"'


class RealUpsd(unittest.TestCase):
    """The parser on what a real upsd sent, so the fake's format stays anchored."""

    def test_a_real_answer_on_mains_parses_as_the_real_check_read_it(self):
        lines = REAL_UPSD_MAINS.split("\n")
        variables = UPS.parse_list_var("ups", lines)
        self.assertEqual(len(variables), 19)
        self.assertEqual(UPS.reading(variables), {"power": "mains", "flags": ["OL"], "charge": 100.0, "runtime": 3600.0,
                                                 "load": 20.0, "model": "Smart Rack 1500  test", "driver": "dummy-ups"})

    def test_a_real_escaped_value_is_unescaped(self):
        self.assertEqual(REAL_UPSD_ESCAPED_LINE, r'VAR ups ups.model "Smart \"Rack\" 1500 \\ test"')
        got = UPS.parse_list_var("ups", ["BEGIN LIST VAR ups", REAL_UPSD_ESCAPED_LINE, "END LIST VAR ups"])
        self.assertEqual(got, {"ups.model": 'Smart "Rack" 1500 \\ test'})

    def test_a_real_answer_over_the_fake_socket_reads_the_same(self):
        variables = UPS.parse_list_var("ups", REAL_UPSD_MAINS.split("\n"))
        with FakeUpsd("ups", variables, chunk=7) as fake:
            self.assertEqual(UPS.list_vars(["127.0.0.1"], fake.port, "ups"), variables)


class Reading(unittest.TestCase):
    def test_a_driver_with_no_status_is_waiting_or_empty_never_a_power_state(self):
        # Real upsd 2.8.5 never leaves ups.status out: a driver that gives
        # none is served as "WAIT", or "" from the driver core.
        for status, flags in (("WAIT", ["WAIT"]), ("", [])):
            got = UPS.reading({"ups.status": status})
            self.assertEqual((got["power"], got["flags"]), (None, flags), status)
        self.assertIn("WAIT", UPS.KNOWN_FLAGS)

    def test_a_number_at_the_top_of_its_range_is_a_float(self):
        got = UPS.reading({"battery.charge": "104.5"})
        self.assertIs(type(got["charge"]), float)
        self.assertIs(type(UPS.reading({"battery.charge": "100"})["charge"]), float)

    def test_the_driver_is_named_only_when_it_looks_like_a_driver_name(self):
        # driver.name says which NUT driver serves the UPS: dummy-ups is a test
        # driver, and the card names it so it is not taken for a real UPS.
        for sent, kept in (("usbhid-ups", "usbhid-ups"), ("dummy-ups", "dummy-ups"), ("snmp_ups", "snmp_ups"),
                           ("", ""), ("a b", ""), ("<img src=x>", ""), ("x" * 41, "")):
            self.assertEqual(UPS.reading({"ups.status": "OL", "driver.name": sent})["driver"], kept, sent)
        self.assertEqual(UPS.reading({"ups.status": "OL"})["driver"], "")

    def test_reading_counts_ob_as_battery_and_ol_as_mains_and_nothing_else(self):
        self.assertEqual(UPS.reading({"ups.status": "OB DISCHRG"})["power"], "battery")
        self.assertEqual(UPS.reading({"ups.status": "OL CHRG"})["power"], "mains")
        self.assertEqual(UPS.reading({"ups.status": "OL OB"})["power"], "battery")
        for status in ("", "OFF", "ALARM", "BYPASS", "LB", "FSD"):
            self.assertIsNone(UPS.reading({"ups.status": status})["power"], status)
        self.assertIsNone(UPS.reading({})["power"])

    def test_numbers_that_are_not_numbers_are_unknown(self):
        got = UPS.reading({"ups.status": "OL", "battery.charge": "n/a", "battery.runtime": "900"})
        self.assertEqual((got["charge"], got["runtime"], got["load"]), (None, 900.0, None))
        self.assertEqual(UPS.reading({"ups.status": "OL LB"})["flags"], ["LB", "OL"])


from fakes.kube import Kube  # noqa: E402
STORE = "/api/v1/namespaces/lab/configmaps/homestead-ups"


def stored_map(text):
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "homestead-ups", "namespace": "lab"},
            "data": {"ups.json": text}}


class Settings(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(UPS, "_tests", []))

    def alerts_in_a_temporary_folder(self):
        import tempfile
        import homestead_alerts as ALERTS
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(mock.patch.object(ALERTS, "DATA_DIR", folder.name))

    def test_clean_refuses_a_name_that_would_add_a_protocol_line(self):
        for name in ("ups\nINSTCMD ups load.off", "ups name", "", "a" * 65, "-ups"):
            with self.assertRaisesRegex(ValueError, "letters, numbers, dots"):
                UPS.clean({"host": "192.0.2.10", "ups": name})

    def test_clean_refuses_a_host_with_spaces_or_line_breaks(self):
        for host in ("192.0.2.10\nLIST", "nut server", "a" * 254):
            with self.assertRaisesRegex(ValueError, "host name or IP address"):
                UPS.clean({"host": host})

    def test_clean_keeps_the_port_in_range_and_defaults_it(self):
        for port in (0, 65536, "x"):
            with self.assertRaisesRegex(ValueError, "between 1 and 65535"):
                UPS.clean({"host": "192.0.2.10", "port": port})
        self.assertEqual(UPS.clean({"host": "192.0.2.10"})["port"], 3493)

    def test_an_ipv6_address_may_be_written_in_brackets(self):
        self.assertEqual(UPS.clean({"host": "[fd00::5]"})["host"], "fd00::5")
        self.assertEqual(UPS.clean({"host": "fd00::5"})["host"], "fd00::5")
        for host in ("[fd00::5", "fd00::5]", "[[fd00::5]]"):
            with self.assertRaisesRegex(ValueError, "host name or IP address"):
                UPS.clean({"host": host})

    def test_an_ipv6_address_and_its_port_are_told_apart(self):
        with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["fd00::5"]), \
             mock.patch.object(UPS, "list_vars", return_value={"ups.status": "OL"}):
            self.assertTrue(UPS.test({"host": "fd00::5", "ups": "rack"})["detail"].startswith("[fd00::5]:3493 answered."))
        self.assertEqual(UPS._where("192.0.2.10", 3493), "192.0.2.10:3493")

    def test_an_empty_host_means_no_ups(self):
        self.assertEqual(UPS.clean({"host": ""}), {"host": "", "port": 3493, "ups": "ups"})
        self.assertEqual(UPS.clean(None), {"host": "", "port": 3493, "ups": "ups"})

    def test_checked_addresses_refuse_this_host_link_local_and_metadata(self):
        for ip in ("127.0.0.1", "169.254.169.254", "::1", "fe80::1", "224.0.0.1"):
            with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=[ip]):
                with self.assertRaisesRegex(UPS.OUTAGE.Refused, "never reads a UPS there"):
                    UPS.checked_addresses("nut.example.com", 3493)

    def test_one_bad_address_among_good_ones_refuses_them_all(self):
        with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["192.0.2.10", "127.0.0.1"]):
            with self.assertRaises(UPS.OUTAGE.Refused):
                UPS.checked_addresses("nut.example.com", 3493)

    def test_checked_addresses_allow_a_lan_and_a_public_address(self):
        with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["192.0.2.10"]):
            self.assertEqual(UPS.checked_addresses("nut.example.com", 3493), ["192.0.2.10"])
        with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["198.51.100.7"]):
            self.assertEqual(UPS.checked_addresses("nut.example.com", 3493), ["198.51.100.7"])

    def test_a_name_that_cannot_be_found_asks_for_the_address(self):
        for found in (OSError("no such name"), []):
            kwargs = {"side_effect": found} if isinstance(found, Exception) else {"return_value": found}
            with mock.patch.object(UPS.OUTAGE, "_resolve", **kwargs):
                with self.assertRaisesRegex(UPS.NutError, "could not be found. Enter the NUT server's IP address"):
                    UPS.checked_addresses("nut.example.com", 3493)

    def test_every_read_checks_the_address_again(self):
        with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["127.0.0.1"]), \
             mock.patch.object(UPS, "list_vars") as asked:
            with self.assertRaises(UPS.OUTAGE.Refused):
                UPS.read_ups({"host": "nut.example.com", "port": 3493, "ups": "ups"})
        asked.assert_not_called()

    def test_a_read_connects_only_to_the_addresses_it_checked(self):
        with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["192.0.2.10", "192.0.2.11"]), \
             mock.patch.object(UPS, "list_vars", return_value={"ups.status": "OL"}) as asked:
            UPS.read_ups({"host": "nut.example.com", "port": 3493, "ups": "ups"})
        asked.assert_called_once_with(["192.0.2.10", "192.0.2.11"], 3493, "ups")

    def test_a_read_over_a_real_socket_gives_the_power_state(self):
        # The test's own seam: the guard refuses loopback for a real read, so
        # this test hands read_ups the fake's address as the checked one.
        with FakeUpsd("rack", {"ups.status": "OB DISCHRG", "battery.charge": "71"}) as fake, \
             mock.patch.object(UPS, "checked_addresses", return_value=["127.0.0.1"]):
            got = UPS.read_ups({"host": "nut.example.com", "port": fake.port, "ups": "rack"})
        self.assertEqual((got["power"], got["charge"]), ("battery", 71.0))
        self.assertEqual(fake.raw, ASKED)

    def test_load_is_defaults_without_a_map_and_refuses_settings_that_are_not_an_object(self):
        with Kube():
            self.assertEqual(UPS.load(), {"host": "", "port": 3493, "ups": "ups"})
        with Kube(stored_map("[1]")):
            with self.assertRaisesRegex(ValueError, "The UPS settings could not be read"):
                UPS.load()

    def test_a_record_that_is_not_settings_is_unreadable_and_nothing_else_is(self):
        for text in ("[1]", "{not json", json.dumps({"host": "192.0.2.10", "port": "x"})):
            with Kube(stored_map(text)):
                with self.assertRaises(UPS.Unreadable, msg=text):
                    UPS.load()
        with Kube(), mock.patch.object(UPS.KUBE, "get_optional", side_effect=ValueError("Expecting value")):
            with self.assertRaises(ValueError) as caught:
                UPS.load()
        self.assertNotIsInstance(caught.exception, UPS.Unreadable)

    def test_removing_the_ups_does_not_write_over_a_save_made_meanwhile(self):
        self.alerts_in_a_temporary_folder()
        with Kube(stored_map("[1]")) as kube, \
             mock.patch.object(UPS, "_record_broken", side_effect=[True, False]):
            with self.assertRaises(ValueError):
                UPS.save({"host": ""})
            self.assertEqual(kube.object(STORE)["data"]["ups.json"], "[1]")

    def test_removing_the_ups_never_writes_over_a_good_record_on_a_garbled_answer(self):
        self.alerts_in_a_temporary_folder()
        good = json.dumps({"host": "192.0.2.10", "ups": "rack", "later": 1})
        with Kube(stored_map(good)) as kube, \
             mock.patch.object(UPS.KUBE, "update_json", side_effect=ValueError("Expecting value")) as write:
            with self.assertRaises(ValueError):
                UPS.save({"host": ""})
            self.assertEqual(kube.object(STORE)["data"]["ups.json"], good)
        self.assertEqual(write.call_count, 1)

    def test_load_refuses_stored_settings_a_read_could_not_use(self):
        with Kube(stored_map(json.dumps({"host": "192.0.2.10", "ups": "ups\nINSTCMD ups load.off"}))):
            with self.assertRaisesRegex(ValueError, "letters, numbers, dots"):
                UPS.load()

    def test_save_keeps_keys_it_does_not_own_and_refuses_unreadable_settings(self):
        with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["192.0.2.10"]):
            with Kube(stored_map(json.dumps({"host": "", "later": 1}))) as kube:
                saved = UPS.save({"host": "192.0.2.10", "ups": "rack"})
                stored = json.loads(kube.object(STORE)["data"]["ups.json"])
                self.assertEqual((stored["host"], stored["ups"], stored["later"]), ("192.0.2.10", "rack", 1))
                self.assertEqual((saved["ok"], saved["config"]["configured"]), (True, True))
            with Kube(stored_map("[1]")):
                with self.assertRaisesRegex(ValueError, "The UPS settings could not be read"):
                    UPS.save({"host": "192.0.2.10"})

    def test_save_refuses_an_address_homestead_never_reaches_and_writes_nothing(self):
        with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["169.254.169.254"]), Kube() as kube:
            with self.assertRaisesRegex(ValueError, "never reads a UPS there"):
                UPS.save({"host": "nut.example.com"})
            self.assertIsNone(kube.object(STORE))

    def test_removing_the_ups_repairs_a_record_that_is_not_settings(self):
        self.alerts_in_a_temporary_folder()
        for broken in ("[1]", "{not json"):
            with Kube(stored_map(broken)) as kube:
                UPS.save({"host": ""})
                self.assertEqual(json.loads(kube.object(STORE)["data"]["ups.json"])["host"], "", broken)
                self.assertEqual(UPS.load()["host"], "")

    def test_removing_the_ups_saves_no_host(self):
        self.alerts_in_a_temporary_folder()
        with Kube(stored_map(json.dumps({"host": "192.0.2.10", "ups": "rack"}))) as kube:
            UPS.save({"host": ""})
            self.assertEqual(json.loads(kube.object(STORE)["data"]["ups.json"])["host"], "")

    def test_test_connection_says_the_power_state(self):
        with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["192.0.2.10"]), \
             mock.patch.object(UPS, "list_vars", return_value={"ups.status": "OL", "battery.charge": "100"}):
            self.assertEqual(UPS.test({"host": "192.0.2.10", "ups": "rack"}),
                             {"ok": True, "detail": "192.0.2.10:3493 answered. The UPS is on mains power, at 100% charge."})

    def test_test_connection_says_no_power_state_rather_than_mains(self):
        with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["192.0.2.10"]), \
             mock.patch.object(UPS, "list_vars", return_value={"ups.status": "OFF"}):
            self.assertEqual(UPS.test({"host": "192.0.2.10", "ups": "rack"})["detail"],
                             "192.0.2.10:3493 answered. The UPS reports no power state.")

    def test_test_connection_is_limited_to_five_a_minute(self):
        with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["192.0.2.10"]), \
             mock.patch.object(UPS, "list_vars", return_value={"ups.status": "OL"}) as asked:
            for _ in range(UPS.TEST_LIMIT):
                self.assertTrue(UPS.test({"host": "192.0.2.10", "ups": "rack", "port": 3493})["ok"])
            refused = UPS.test({"host": "192.0.2.10", "ups": "rack", "port": 3494})
            self.assertEqual(refused.code, 429)
            self.assertIn("At most 5 tests a minute", refused.body["error"])
            self.assertEqual(asked.call_count, UPS.TEST_LIMIT)
            with mock.patch.object(UPS.time, "time", return_value=UPS.time.time() + UPS.TEST_WINDOW + 1):
                self.assertTrue(UPS.test({"host": "192.0.2.10", "ups": "rack"})["ok"])

    def test_test_connection_failures_are_plain_errors(self):
        with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["192.0.2.10"]), \
             mock.patch.object(UPS, "list_vars", side_effect=ConnectionRefusedError("Connection refused")):
            with self.assertRaisesRegex(ValueError, "192.0.2.10:3493 could not be reached"):
                UPS.test({"host": "192.0.2.10", "ups": "rack"})
        with self.assertRaisesRegex(ValueError, "Enter the NUT server's address first"):
            UPS.test({"host": ""})


if __name__ == "__main__":
    unittest.main()
