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

REAL_SHARE = UPS._share     # the Loop tests patch it; one test puts it back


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


class Loop(unittest.TestCase):
    CFG = {"host": "192.0.2.10", "port": 3493, "ups": "rack"}

    def setUp(self):
        UPS.reset()
        self.beats = []
        self.share = mock.patch.object(UPS, "_share").start()
        self.load = mock.patch.object(UPS, "load", return_value=dict(self.CFG)).start()
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(UPS.reset)

    def round(self, now, answer, leading=True):
        def read(cfg):
            if isinstance(answer, Exception):
                raise answer
            return UPS.reading(answer)
        return UPS.step(now, leading=leading, read=read, beat=lambda *a, **k: self.beats.append((a, k)))

    def slow_round(self, now, answer, seconds):
        """A round whose read takes `seconds` (a name lookup that hangs, say)."""
        ticks = iter([0.0, float(seconds)])
        return UPS.step(now, leading=True, read=lambda cfg: UPS.reading(answer),
                        beat=lambda *a, **k: None, clock=lambda: next(ticks))

    def test_a_reading_is_stamped_when_the_read_finished_and_the_round_when_it_began(self):
        status = self.slow_round(1000, {"ups.status": "OL"}, 40)
        self.assertEqual((status["read_at"], status["round_at"]), (1040, 1000))

    def test_a_slow_loop_on_battery_still_raises_the_battery_alert(self):
        # 40 s reads: the next reading lands 50 s after this one, past STALE_AFTER.
        self.slow_round(1000, {"ups.status": "OB DISCHRG", "battery.charge": "80"}, 40)
        facts = UPS.alert_facts(now=1090)
        battery = [f for f in facts if f.get("key") == "ups:on-battery"]
        self.assertEqual(len(battery), 1, facts)
        self.assertEqual((battery[0]["severity"], battery[0]["urgent"]), ("critical", True))
        self.assertIn("The last reading is 50 seconds old.", battery[0]["body"])
        late = [f for f in facts if f.get("key") == "ups:not-reachable"]
        self.assertEqual(late[0]["title"], "UPS readings are late")
        self.assertNotIn({"unknown_prefix": "ups:"}, facts)

    def test_a_slow_loop_on_mains_warns_that_readings_are_late_and_holds_the_battery_alert(self):
        self.slow_round(1000, {"ups.status": "OL"}, 40)
        late, held = UPS.alert_facts(now=1090)
        self.assertEqual((late["key"], late["severity"], late["title"]),
                         ("ups:not-reachable", "degraded", "UPS readings are late"))
        self.assertIn("50 seconds", late["body"])
        self.assertLessEqual(len(late["body"]), 240)
        self.assertEqual(held, {"unknown_key": "ups:on-battery"})

    def test_a_slow_loop_on_battery_raises_through_the_alert_store(self):
        import tempfile
        import homestead_alerts as ALERTS
        with tempfile.TemporaryDirectory() as data, mock.patch.object(ALERTS, "DATA_DIR", data):
            self.slow_round(1000, {"ups.status": "OB"}, 40)
            fresh = ALERTS.observe({"ups": UPS.alert_facts(now=1090)}, now=1090)
        self.assertIn(("ups:on-battery", "raised"), [(e["key"], e["phase"]) for e in fresh])

    def test_a_standby_copy_reads_nothing_and_does_not_beat(self):
        status = self.round(1000, RuntimeError("must not read"), leading=False)
        self.assertEqual((status["state"], self.beats), ("standby", []))
        self.share.assert_not_called()

    def test_no_ups_set_up_is_off_and_still_beats(self):
        self.load.return_value = {"host": "", "port": 3493, "ups": "ups"}
        self.assertEqual(self.round(1000, RuntimeError("must not read"))["state"], "off")
        self.assertEqual(self.beats, [(("ups", 10, None), {"leader_only": True})])

    def test_a_good_reading_is_kept_with_its_values(self):
        status = self.round(1000, {"ups.status": "OL CHRG", "battery.charge": "97", "battery.runtime": "1500",
                                   "ups.load": "20", "device.model": "Smart-UPS 1500", "driver.name": "usbhid-ups"})
        self.assertEqual({k: status[k] for k in ("state", "charge", "runtime", "load", "model", "driver", "flags",
                                                 "read_at", "fails")},
                         {"state": "mains", "charge": 97.0, "runtime": 1500.0, "load": 20.0, "model": "Smart-UPS 1500",
                          "driver": "usbhid-ups", "flags": ["CHRG", "OL"], "read_at": 1000, "fails": 0})
        self.share.assert_called()

    def test_three_failed_reads_make_it_not_reachable(self):
        self.round(1000, {"ups.status": "OL", "battery.charge": "100"})
        for now, fails in ((1010, 1), (1020, 2)):
            status = self.round(now, OSError("connection refused"))
            self.assertEqual((status["state"], status["fails"]), ("mains", fails))
        status = self.round(1030, OSError("connection refused"))
        self.assertEqual(status["state"], "unreachable")
        # Fixed words by class and the type, never the exception's own text.
        self.assertEqual(status["error"], "The UPS could not be read. The connection failed (OSError).")
        self.assertEqual(status["read_at"], 1000)
        # The UPS's silence is the NUT side's: the round ran, so it beats healthy.
        self.assertEqual({b[0][2] for b in self.beats}, {None})

    def test_silence_from_the_start_never_shows_a_power_state(self):
        for now in (1000, 1010):
            self.assertEqual(self.round(now, UPS.NutError("cut"))["state"], "starting")
        self.assertEqual(self.round(1020, UPS.NutError("cut"))["state"], "unreachable")

    def test_a_reading_with_no_status_is_never_mains_or_battery(self):
        self.round(1000, {"ups.status": "OB"})
        for now in (1010, 1020, 1030):
            status = self.round(now, {"battery.charge": "50"})
        self.assertEqual(status["state"], "no-status")
        self.assertEqual(status["error"], "The UPS reports no power state.")
        self.assertEqual(status["read_at"], 1000)

    def test_an_answer_after_silence_is_read_again(self):
        for now in (1000, 1010, 1020):
            self.round(now, OSError("refused"))
        status = self.round(1030, {"ups.status": "OL"})
        self.assertEqual((status["state"], status["fails"], status["error"]), ("mains", 0, ""))

    def test_battery_since_is_set_once_and_cleared_on_mains(self):
        self.round(1000, {"ups.status": "OB"})
        self.assertEqual(self.round(1010, {"ups.status": "OB"})["battery_since"], 1000)
        self.assertEqual(self.round(1020, {"ups.status": "OL"})["battery_since"], 0)

    def test_on_battery_since_starts_again_after_a_gap_in_readings(self):
        self.round(1000, {"ups.status": "OB"})
        for now in (1010, 1020, 1030):
            status = self.round(now, OSError("refused"))
        self.assertEqual((status["state"], status["battery_since"]), ("unreachable", 0))
        # Two hours of silence, in which mains may have come back and a second cut begun.
        self.assertEqual(self.round(8200, {"ups.status": "OB"})["battery_since"], 8200)

    def ticked(self, now, mono, answer):
        """A round at wall time `now` and monotonic time `mono` (a read that takes no time)."""
        ticks = iter([mono, mono])
        return UPS.step(now, leading=True, read=lambda cfg: UPS.reading(answer),
                        beat=lambda *a, **k: None, clock=lambda: next(ticks))

    def test_on_battery_for_is_measured_on_the_monotonic_clock_whatever_the_wall_clock_does(self):
        self.ticked(1000, 0, {"ups.status": "OL"})
        status = self.ticked(1010, 10, {"ups.status": "OB"})
        self.assertEqual((status["battery_for"], status["battery_since"]), (0, 1010))
        # NTP steps the wall clock 3 h forward during the cut: 60 s have passed.
        jumped = 1010 + 3 * 3600
        status = self.ticked(jumped, 70, {"ups.status": "OB"})
        self.assertEqual((status["battery_for"], status["battery_since"]), (60, 1010))
        self.assertEqual(UPS.alert_facts(now=jumped + 5)[0]["body"], "On battery for 1 minute.")
        # And back 3 h: 190 s have passed.
        status = self.ticked(800, 200, {"ups.status": "OB"})
        self.assertEqual(status["battery_for"], 190)
        self.assertEqual(UPS.alert_facts(now=805)[0]["body"], "On battery for 3 minutes.")
        self.assertIsNone(self.ticked(810, 210, {"ups.status": "OL"})["battery_for"])

    def test_on_battery_for_is_shared_with_the_other_copies(self):
        with mock.patch.object(UPS, "_share", REAL_SHARE), mock.patch.object(UPS.LEADER_STATE, "put") as put:
            self.ticked(1000, 0, {"ups.status": "OL"})
            self.ticked(1010, 10, {"ups.status": "OB"})
            self.ticked(1020, 20, {"ups.status": "OB"})
        self.assertEqual(put.call_args.args[1]["battery_for"], 10)

    def test_a_copy_whose_first_reading_is_battery_does_not_claim_when_the_cut_began(self):
        status = self.ticked(1000, 0, {"ups.status": "OB"})
        self.assertTrue(status["battery_partial"])
        self.ticked(1100, 100, {"ups.status": "OB"})
        self.assertEqual(UPS.alert_facts(now=1105)[0]["body"], "On battery. Readings have shown it for 1 minute.")
        self.ticked(1110, 110, {"ups.status": "OL"})
        self.assertFalse(self.ticked(1120, 120, {"ups.status": "OB"})["battery_partial"])

    def test_figures_end_with_the_power_state(self):
        self.round(1000, {"ups.status": "OB", "battery.charge": "80", "battery.runtime": "900", "ups.load": "30"})
        for now in (1010, 1020):
            status = self.round(now, OSError("refused"))
            self.assertEqual(status["charge"], 80.0)
        status = self.round(1030, OSError("refused"))
        self.assertEqual((status["charge"], status["runtime"], status["load"]), (None, None, None))
        for now in (1040, 1050, 1060):
            status = self.round(now, {"ups.status": "OFF", "battery.charge": "50"})
        self.assertEqual((status["state"], status["charge"]), ("no-status", None))

    def test_back_on_battery_after_a_gap_says_so(self):
        self.round(1000, {"ups.status": "OB"})
        for now in (1010, 1020, 1030):
            self.round(now, OSError("refused"))
        status = self.round(1100, {"ups.status": "OB"})
        self.assertEqual((status["battery_since"], status["battery_gap"]), (1100, True))
        [fact] = UPS.alert_facts(now=1105)
        self.assertEqual(fact["body"], "On battery again after a gap in readings, for under a minute.")
        self.assertFalse(self.round(1110, {"ups.status": "OL"})["battery_gap"])

    def test_a_gap_while_on_mains_or_a_failed_read_or_two_is_no_gap_in_a_power_cut(self):
        self.round(1000, {"ups.status": "OL"})
        for now in (1010, 1020, 1030):
            self.round(now, OSError("refused"))
        self.assertFalse(self.round(1100, {"ups.status": "OB"})["battery_gap"])
        for now in (1110, 1120):
            self.round(now, OSError("refused"))
        self.assertFalse(self.round(1130, {"ups.status": "OB"})["battery_gap"])

    def test_a_removal_during_a_read_is_not_undone_by_that_read(self):
        # round_at is the round's start: a removal saved while the round's
        # read was running is later, so the round's battery fact is old news.
        # The round begins at 1000, its read finishes at 1010, and the removal
        # is saved at 1005, strictly between: every time here is given, none read.
        import tempfile
        import homestead_alerts as ALERTS
        ticks = iter([0.0, 10.0])
        with tempfile.TemporaryDirectory() as data, mock.patch.object(ALERTS, "DATA_DIR", data), \
             Kube(stored_map(json.dumps(self.CFG))), \
             mock.patch.object(UPS.LEADER_STATE, "get", return_value=(None, 0)):
            def read(cfg):
                with mock.patch.object(ALERTS, "time", mock.Mock(time=lambda: 1005.0)):
                    UPS.save({"host": ""})
                return UPS.reading({"ups.status": "OB"})
            status = UPS.step(1000, leading=True, read=read, beat=lambda *a, **k: None, clock=lambda: next(ticks))
            self.assertEqual((status["state"], status["round_at"], status["read_at"]), ("battery", 1000, 1010))
            [fact] = UPS.alert_facts(now=1011)
            self.assertEqual(fact["collected"], 1000)
            self.assertEqual(ALERTS.observe({"ups": [fact]}, now=1011), [])

    def test_a_copy_that_stops_leading_keeps_nothing(self):
        # Also what happens when the API server stops answering for over
        # ~10 s: the lease is lost, no copy leads, and nobody reads the UPS.
        self.round(1000, {"ups.status": "OB", "battery.charge": "80"})
        status = self.round(1010, RuntimeError("must not read"), leading=False)
        self.assertEqual({k: status[k] for k in ("state", "battery_since", "battery_for", "charge", "read_at")},
                         {"state": "standby", "battery_since": 0, "battery_for": None, "charge": None, "read_at": 0})
        self.assertIsNone(UPS._last["cfg"])
        self.assertEqual(UPS.alert_facts(now=1015), [{"unknown_prefix": "ups:"}])

    def test_a_follower_says_how_old_a_dead_leaders_share_is_whatever_its_state(self):
        self.round(1000, RuntimeError("x"), leading=False)
        for state in ("unreachable", "off", "mains"):
            shared = {**UPS.STATUS, "state": state, "read_at": 900}
            with mock.patch.object(UPS.LEADER_STATE, "get", return_value=(shared, 900)):
                self.assertEqual(UPS.shown_status(now=1000)["shared_age"], 100, state)
            with mock.patch.object(UPS.LEADER_STATE, "get", return_value=(shared, 975)):
                self.assertIsNone(UPS.shown_status(now=1000)["shared_age"], state)
        self.round(1010, {"ups.status": "OL"})
        self.assertIsNone(UPS.shown_status(now=1012)["shared_age"])

    def test_a_failed_read_or_two_keeps_on_battery_since(self):
        self.round(1000, {"ups.status": "OB"})
        for now in (1010, 1020):
            self.assertEqual(self.round(now, OSError("refused"))["battery_since"], 1000)
        self.assertEqual(self.round(1030, {"ups.status": "OB"})["battery_since"], 1000)

    def test_readings_with_no_power_state_keep_their_status_words(self):
        self.round(1000, {"ups.status": "OL"})
        for now in (1010, 1020, 1030):
            status = self.round(now, {"ups.status": "WAIT"})
        self.assertEqual((status["state"], status["flags"]), ("no-status", ["WAIT"]))
        self.assertIn("waiting for its driver", UPS.alert_facts(now=1035)[0]["body"])

    def test_no_power_state_also_starts_on_battery_since_again(self):
        self.round(1000, {"ups.status": "OB"})
        for now in (1010, 1020, 1030):
            status = self.round(now, {"ups.status": "OFF"})
        self.assertEqual((status["state"], status["battery_since"]), ("no-status", 0))

    def test_new_settings_start_again_from_no_reading(self):
        self.round(1000, {"ups.status": "OB"})
        self.load.return_value = {**self.CFG, "host": "192.0.2.11"}
        status = self.round(1010, OSError("refused"))
        self.assertEqual((status["state"], status["battery_since"], status["fails"]), ("starting", 0, 1))

    def test_settings_that_cannot_be_read_are_unread_and_beat_an_error(self):
        self.load.side_effect = UPS.Unreadable("The UPS settings could not be read")
        status = self.round(1000, RuntimeError("must not read"))
        self.assertEqual(status["state"], "unread")
        self.assertIn("could not be read", status["error"])
        self.assertIsNotNone(self.beats[0][0][2])

    def test_while_the_api_server_cannot_answer_the_ups_is_still_read_with_the_last_settings(self):
        self.round(1000, {"ups.status": "OB"})
        for broken in (OSError("the API server cannot answer"), ValueError("Expecting value: line 1 column 1")):
            self.load.side_effect = broken
            for now in (1010, 1020, 1030, 1040):
                status = self.round(now, {"ups.status": "OB"})
                self.assertEqual((status["state"], status["battery_since"], status["fails"]), ("battery", 1000, 0))
        # Homestead's own read failed: its health says so; the UPS alert does not.
        self.assertTrue(all(b[0][2] is not None for b in self.beats[1:]))
        self.assertEqual([f["key"] for f in UPS.alert_facts(now=1045)], ["ups:on-battery"])

    def test_with_no_settings_read_yet_an_api_server_that_cannot_answer_is_unread_after_three_rounds(self):
        self.load.side_effect = OSError("the API server cannot answer")
        for now in (1000, 1010):
            self.assertEqual(self.round(now, RuntimeError("must not read"))["state"], "starting")
        status = self.round(1020, RuntimeError("must not read"))
        self.assertEqual(status["state"], "unread")
        self.assertIn("The UPS settings could not be read", status["error"])

    def test_a_garbled_answer_is_not_a_broken_record(self):
        self.round(1000, {"ups.status": "OB"})
        self.load.side_effect = ValueError("Expecting value: line 1 column 1")
        status = self.round(1010, {"ups.status": "OB"})
        self.assertNotEqual(status["state"], "unread")
        self.assertEqual(status["battery_since"], 1000)

    def test_a_standby_copy_shows_the_leaders_fresh_status(self):
        self.round(1000, RuntimeError("x"), leading=False)
        with mock.patch.object(UPS.LEADER_STATE, "get", return_value=({**UPS.STATUS, "state": "battery", "read_at": 985}, 990)):
            self.assertEqual(UPS.shown_status(now=1000)["state"], "battery")
        with mock.patch.object(UPS.LEADER_STATE, "get", return_value=(None, 0)):
            self.assertEqual(UPS.shown_status(now=1000)["state"], "standby")

    def test_a_standby_copy_takes_old_from_the_leader_and_the_share_age_only(self):
        self.round(1000, RuntimeError("x"), leading=False)
        # Read 100 s ago, shared 25 s ago, not old for the leader: not old here either.
        shared = {**UPS.STATUS, "state": "mains", "read_at": 900, "stale": False}
        with mock.patch.object(UPS.LEADER_STATE, "get", return_value=(shared, 975)):
            self.assertFalse(UPS.shown_status(now=1000)["stale"])
        # The leader has not shared for 100 s: old.
        with mock.patch.object(UPS.LEADER_STATE, "get", return_value=(shared, 900)):
            self.assertTrue(UPS.shown_status(now=1000)["stale"])
        # The leader said its reading was old.
        with mock.patch.object(UPS.LEADER_STATE, "get", return_value=({**shared, "stale": True}, 995)):
            self.assertTrue(UPS.shown_status(now=1000)["stale"])

    def test_the_leader_shares_whether_its_reading_is_old(self):
        with mock.patch.object(UPS, "_share", REAL_SHARE), mock.patch.object(UPS.LEADER_STATE, "put") as put:
            self.round(1000, {"ups.status": "OL"})
            self.assertIs(put.call_args.args[1]["stale"], False)
            with UPS._lock:
                UPS.STATUS["read_at"] = 900
            UPS._share(1000)
            self.assertIs(put.call_args.args[1]["stale"], True)
            self.assertNotEqual(put.call_args_list[0].kwargs["key"], put.call_args.kwargs["key"])

    def test_public_says_whether_a_ups_is_set_up_and_shows_unreadable_settings(self):
        self.round(1000, {"ups.status": "OL"})
        self.assertEqual({k: v for k, v in UPS.public().items() if k != "status"},
                         {**self.CFG, "configured": True})
        self.assertEqual(UPS.public()["status"]["state"], "mains")
        self.load.side_effect = UPS.Unreadable("The UPS settings could not be read (ups.json is not a JSON object).")
        shown = UPS.public()
        self.assertEqual((shown["configured"], shown["status"]["state"]), (True, "unread"))

    def test_routes_roles_and_wiring(self):
        import homestead_routes as ROUTER
        import homestead_self_health as HEALTH
        import server
        self.assertIn("homestead_ups", ROUTER.MODULES)
        self.assertEqual({k: v[0] for k, v in UPS.ROUTES.items()},
                         {("GET", "/api/ups"): "viewer", ("POST", "/api/ups"): "admin", ("POST", "/api/ups/test"): "admin"})
        self.assertEqual(HEALTH.LOOP_WORDS["ups"], "UPS readings")
        self.assertIn("UPS.start(self_data_activity)", inspect.getsource(server.OVERVIEW_ROUTES._alerts_loop))

    def test_start_runs_one_thread_however_often_it_is_called(self):
        started = []
        with mock.patch.object(UPS.threading, "Thread") as thread:
            thread.return_value.start.side_effect = lambda: started.append(1)
            with mock.patch.object(UPS, "_started", []):
                UPS.start()
                UPS.start()
        self.assertEqual((thread.call_count, started), (1, [1]))
        self.assertEqual(thread.call_args.kwargs["name"], "ups")


class Alerts(unittest.TestCase):
    def setUp(self):
        UPS.reset()
        self.addCleanup(UPS.reset)

    def status(self, **values):
        UPS.STATUS.update({"state": "mains", "fails": 0, "flags": [], "charge": None, "runtime": None,
                           "battery_since": 0, "error": "", "read_at": 995, **values})

    def test_on_battery_is_an_urgent_critical_outage_alert(self):
        self.status(state="battery", flags=["OB"], charge=71.0, runtime=720.0, battery_since=820, battery_for=180)
        [fact] = UPS.alert_facts(now=1000)
        self.assertEqual({k: fact[k] for k in ("key", "category", "severity", "urgent", "title", "body", "href", "signals", "resolved")},
                         {"key": "ups:on-battery", "category": "outage", "severity": "critical", "urgent": True,
                          "title": "The UPS is on battery",
                          "body": "On battery for 3 minutes. Charge 71%. About 12 minutes of runtime left.",
                          "href": "/system/cluster#clusterUps", "signals": {"low_battery": 0},
                          "resolved": "The UPS is back on mains power"})

    def test_low_battery_makes_it_worse(self):
        self.status(state="battery", flags=["LB", "OB"], battery_since=990, battery_for=10)
        [fact] = UPS.alert_facts(now=1000)
        self.assertEqual(fact["signals"], {"low_battery": 1})
        self.assertEqual(fact["body"], "On battery for under a minute.")

    def test_one_minute_and_little_runtime_are_said_plainly(self):
        self.status(state="battery", flags=["OB"], battery_since=930, battery_for=70, runtime=40.0)
        self.assertEqual(UPS.alert_facts(now=1000)[0]["body"], "On battery for 1 minute. Under a minute of runtime left.")

    def test_one_or_two_failed_reads_hold_everything(self):
        for state in ("battery", "mains"):
            self.status(state=state, fails=2)
            self.assertEqual(UPS.alert_facts(now=1000), [{"unknown_prefix": "ups:"}])

    def test_no_reading_yet_holds_everything(self):
        for state in ("starting", "standby"):
            self.status(state=state)
            self.assertEqual(UPS.alert_facts(now=1000), [{"unknown_prefix": "ups:"}], state)

    def test_silence_holds_the_battery_alert_and_warns_after_three_reads(self):
        self.status(state="unreachable", fails=3, error="192.0.2.10:3493 did not finish its answer within 5 seconds.")
        warning, held = UPS.alert_facts(now=1000)
        self.assertEqual(held, {"unknown_key": "ups:on-battery"})
        self.assertEqual((warning["key"], warning["category"], warning["severity"], warning["title"], warning["href"]),
                         ("ups:not-reachable", "degraded", "degraded", "The UPS could not be read", "/system/cluster#clusterUps"))
        self.assertEqual(warning["body"], "192.0.2.10:3493 did not finish its answer within 5 seconds. "
                                          "Homestead cannot tell whether the cluster runs on mains or on battery.")
        self.assertNotIn("urgent", warning)

    def test_a_ups_waiting_for_its_driver_says_so(self):
        self.status(state="no-status", fails=3, flags=["WAIT"], error=UPS.NO_POWER_STATE)
        warning, held = UPS.alert_facts(now=1000)
        self.assertEqual((warning["title"], warning["body"]), (
            "The UPS reports no power state",
            "The NUT server is waiting for its driver. Homestead treats the power state as unknown."))
        self.status(state="no-status", fails=3, flags=[], error=UPS.NO_POWER_STATE)
        self.assertIn("without OL or OB", UPS.alert_facts(now=1000)[0]["body"])

    def test_no_power_state_is_its_own_warning_and_holds_the_battery_alert(self):
        self.status(state="no-status", fails=3, error=UPS.NO_POWER_STATE)
        warning, held = UPS.alert_facts(now=1000)
        self.assertEqual(held, {"unknown_key": "ups:on-battery"})
        self.assertEqual((warning["key"], warning["title"]), ("ups:not-reachable", "The UPS reports no power state"))

    def test_unreadable_settings_warn_and_hold_the_battery_alert(self):
        self.status(state="unread", error="The UPS settings could not be read (ups.json is not a JSON object).")
        warning, held = UPS.alert_facts(now=1000)
        self.assertEqual(held, {"unknown_key": "ups:on-battery"})
        self.assertEqual((warning["key"], warning["severity"], warning["title"]),
                         ("ups:not-reachable", "degraded", "The UPS settings could not be read"))
        self.assertIn("ups.json is not a JSON object", warning["body"])
        self.assertLessEqual(len(warning["body"]), 240)

    def test_unreadable_settings_raise_the_warning_through_the_alert_store(self):
        import tempfile
        import homestead_alerts as ALERTS
        with tempfile.TemporaryDirectory() as data, mock.patch.object(ALERTS, "DATA_DIR", data):
            self.status(state="unread", error="The UPS settings could not be read (ups.json is not a JSON object).")
            raised = []
            for now in (1000, 1040, 1080):
                raised += [(e["key"], e["phase"]) for e in ALERTS.observe({"ups": UPS.alert_facts(now=now)}, now=now)]
            self.assertEqual(raised, [("ups:not-reachable", "raised")])

    def test_texts_keep_to_the_alert_limits(self):
        self.status(state="unreachable", fails=3, error="x" * 1000)
        warning, _ = UPS.alert_facts(now=1000)
        self.assertLessEqual(len(warning["body"]), 240)
        self.status(state="battery", flags=["OB"], battery_since=1, battery_for=999000, charge=100.0, runtime=99999.0, read_at=999990)
        [fact] = UPS.alert_facts(now=999999)
        self.assertLessEqual(len(fact["body"]), 240)
        self.assertLessEqual(len(fact["title"]), 100)

    def test_a_reading_older_than_three_rounds_is_late_and_never_silent(self):
        self.status(state="mains", read_at=1000 - 3 * UPS.EVERY - 1)
        self.assertEqual([f.get("key", f.get("unknown_key")) for f in UPS.alert_facts(now=1000)],
                         ["ups:not-reachable", "ups:on-battery"])
        self.status(state="battery", flags=["OB"], read_at=1000 - 3 * UPS.EVERY - 1)
        self.assertEqual(sorted(f["key"] for f in UPS.alert_facts(now=1000)), ["ups:not-reachable", "ups:on-battery"])
        for state in ("battery", "mains"):
            self.status(state=state, flags=["OB"], read_at=1000 - 3 * UPS.EVERY)
            self.assertNotIn("ups:not-reachable", [f.get("key") for f in UPS.alert_facts(now=1000)], state)

    def test_the_status_shown_says_when_its_reading_is_old(self):
        self.status(state="mains", read_at=900)
        self.assertTrue(UPS.shown_status(now=1000)["stale"])
        self.assertFalse(UPS.shown_status(now=920)["stale"])
        self.status(state="unreachable", fails=3, read_at=900)
        self.assertFalse(UPS.shown_status(now=1000)["stale"])

    def test_a_late_reading_shows_no_figures(self):
        self.status(state="mains", read_at=900, charge=100.0, runtime=900.0, load=20.0)
        shown = UPS.shown_status(now=1000)
        self.assertEqual((shown["stale"], shown["charge"], shown["runtime"], shown["load"]), (True, None, None, None))
        self.assertEqual(UPS.shown_status(now=905)["charge"], 100.0)

    def test_a_late_reading_says_how_old_it_is_in_minutes_once_it_is_long(self):
        self.status(state="battery", flags=["OB"], read_at=400, battery_for=60)
        battery, late = UPS.alert_facts(now=1000)
        self.assertIn("The last reading is 10 minutes old.", battery["body"])
        self.assertIn("The last UPS reading is 10 minutes old.", late["body"])
        self.status(state="battery", flags=["OB"], read_at=955, battery_for=60)
        self.assertIn("The last reading is 45 seconds old.", UPS.alert_facts(now=1000)[0]["body"])

    def test_mains_and_no_ups_raise_nothing(self):
        self.status(state="mains")
        self.assertEqual(UPS.alert_facts(now=1000), [])
        self.status(state="off")
        self.assertEqual(UPS.alert_facts(now=1000), [])

    def test_the_alert_store_raises_battery_on_the_first_look_and_holds_it_through_silence(self):
        import tempfile
        import homestead_alerts as ALERTS
        with tempfile.TemporaryDirectory() as data, mock.patch.object(ALERTS, "DATA_DIR", data):
            self.status(state="battery", flags=["OB"], battery_since=990)
            fresh = ALERTS.observe({"ups": UPS.alert_facts(now=1000)}, now=1000)
            self.assertEqual([(e["key"], e["phase"]) for e in fresh], [("ups:on-battery", "raised")])
            # Silence long after: the battery alert is held, not cleared, and a warning waits the usual hold.
            self.status(state="unreachable", fails=3, error="no answer")
            for now in (1100, 1300):
                fresh = ALERTS.observe({"ups": UPS.alert_facts(now=now)}, now=now)
                self.assertNotIn(("ups:on-battery", "resolved"), [(e["key"], e["phase"]) for e in fresh])
            self.assertIn(("ups:not-reachable", "raised"), [(e["key"], e["phase"]) for e in fresh])

    def test_removing_the_ups_ends_its_alerts_without_saying_power_came_back(self):
        import tempfile
        import homestead_alerts as ALERTS
        t = time.time()
        with tempfile.TemporaryDirectory() as data, mock.patch.object(ALERTS, "DATA_DIR", data), \
             Kube(stored_map(json.dumps({"host": "192.0.2.10", "ups": "rack"}))), \
             mock.patch.object(UPS.LEADER_STATE, "get", return_value=(None, 0)):
            self.status(state="battery", flags=["OB"], battery_since=t - 100, read_at=t - 1, round_at=t - 1)
            fresh = ALERTS.observe({"ups": UPS.alert_facts(now=t)}, now=t)
            self.assertEqual([(e["key"], e["phase"]) for e in fresh], [("ups:on-battery", "raised")])
            UPS.save({"host": ""})
            ended = ALERTS._load()["log"][-1]
            self.assertEqual((ended["key"], ended["phase"], ended["title"]),
                             ("ups:on-battery", "resolved", "The UPS was removed"))
            # The leader's last status, read before the removal, is not news.
            seen = []
            for later in (t + 1, t + 100, t + 300):
                seen += ALERTS.observe({"ups": UPS.alert_facts(now=later)}, now=later)
            self.assertEqual(seen, [])
            self.assertNotIn("ups:on-battery", ALERTS._load()["active"])

    def test_the_review_link_is_the_one_constant_href(self):
        self.status(state="battery", flags=["OB"])
        self.assertEqual(UPS.alert_facts(now=1000)[0]["href"], "/system/cluster#clusterUps")

    def test_its_alerts_are_a_source(self):
        import server
        self.assertIn('take("ups", UPS.alert_facts)', inspect.getsource(server.OVERVIEW_ROUTES._alert_sources))


class Numbers(unittest.TestCase):
    """Values a NUT server may send that Python reads as numbers but a page
    or an alert body cannot use: never a lost power cut, never bad JSON."""
    CFG = {"host": "nut.example.com", "port": 0, "ups": "rack"}

    def setUp(self):
        UPS.reset()
        self.addCleanup(UPS.reset)
        mock.patch.object(UPS, "_share").start()
        self.addCleanup(mock.patch.stopall)

    def battery_round(self, values):
        with FakeUpsd("rack", {"ups.status": "OB DISCHRG", **values}) as fake, \
             mock.patch.object(UPS, "checked_addresses", return_value=["127.0.0.1"]), \
             mock.patch.object(UPS, "load", return_value={**self.CFG, "port": fake.port}):
            return UPS.step(1000, leading=True, beat=lambda *a, **k: None)

    def test_odd_numbers_over_a_real_socket_still_raise_the_battery_alert_and_stay_valid_json(self):
        for odd in ("nan", "inf", "-inf", "1e999", "1e300", "-5"):
            for name in ("battery.runtime", "battery.charge", "ups.load"):
                with self.subTest(name=name, value=odd):
                    UPS.reset()
                    status = self.battery_round({name: odd})
                    self.assertEqual(status["state"], "battery")
                    [fact] = UPS.alert_facts(now=1005)
                    self.assertEqual(fact["key"], "ups:on-battery")
                    self.assertLessEqual(len(fact["body"]), 240)
                    self.assertIsNone(status[{"battery.runtime": "runtime", "battery.charge": "charge",
                                              "ups.load": "load"}[name]])
                    self.assertNotIn("Under a minute of runtime left", fact["body"])
                    with mock.patch.object(UPS, "load", return_value=dict(self.CFG)), \
                         mock.patch.object(UPS.LEADER_STATE, "get", return_value=(None, 0)):
                        json.dumps(UPS.public(), allow_nan=False)

    def test_numbers_out_of_range_are_unknown_not_an_edge(self):
        got = UPS.reading({"ups.status": "OB", "battery.charge": "150", "ups.load": "-3",
                           "battery.runtime": "-60"})
        self.assertEqual((got["charge"], got["load"], got["runtime"]), (None, None, None))
        self.assertIsNone(UPS.reading({"battery.runtime": "1e300"})["runtime"])
        self.assertIsNone(UPS.reading({"battery.runtime": str(UPS.MAX_RUNTIME + 1)})["runtime"])
        # A little over 100% is a UPS rounding: it reads as full.
        got = UPS.reading({"battery.charge": "104.5", "ups.load": "105"})
        self.assertEqual((got["charge"], got["load"]), (100.0, 105.0))
        self.assertIsNone(UPS.reading({"battery.charge": "105.1"})["charge"])
        got = UPS.reading({"battery.charge": "0", "battery.runtime": "0", "ups.load": "100"})
        self.assertEqual((got["charge"], got["runtime"], got["load"]), (0.0, 0.0, 100.0))
        for odd in ("nan", "inf", "-inf", "1e999"):
            self.assertIsNone(UPS.reading({"battery.charge": odd})["charge"], odd)

    def test_an_overload_is_reported_not_hidden(self):
        self.assertEqual(UPS.reading({"ups.status": "OL OVER", "ups.load": "110"})["load"], 110.0)
        self.assertEqual(UPS.reading({"ups.load": "200"})["load"], 200.0)
        self.assertIsNone(UPS.reading({"ups.load": "200.5"})["load"])

    def test_status_words_are_capped_and_the_power_flags_kept(self):
        junk = " ".join(f"JUNK{i:03d}" + "X" * 40 for i in range(500))
        got = UPS.reading({"ups.status": f"{junk} OB LB"})
        self.assertEqual(got["power"], "battery")
        self.assertLessEqual(len(got["flags"]), 16)
        self.assertTrue(all(len(flag) <= 16 for flag in got["flags"]))
        self.assertTrue({"OB", "LB"} <= set(got["flags"]), got["flags"])

    def test_the_battery_body_never_raises(self):
        for runtime in (float("nan"), float("inf"), -1.0, 1e300):
            body = UPS._battery_body({"battery_for": 60, "charge": float("nan"), "runtime": runtime}, 1000)
            self.assertTrue(body.startswith("On battery for 1 minute."), body)
        # The duration is battery_for alone: the wall clock's start is not used.
        for battery_for in (None, float("nan"), -5, "x"):
            self.assertEqual(UPS._battery_body({"battery_since": 2000, "battery_for": battery_for}, 1000),
                             "On battery for under a minute.", battery_for)


MARKER = "MARKER-ups-5d2b-private-words"


def _api_error(code=503):
    """An API server's error whose message and body carry the marker, as an
    answer naming an object or a path would."""
    import io
    import urllib.error
    return urllib.error.HTTPError(f"https://192.0.2.1/api/v1/{MARKER}", code, f"Unavailable {MARKER}", {},
                                  io.BytesIO(MARKER.encode()))


class _BrokenSocket:
    """A connection that opens and then breaks during the read."""

    def __init__(self, error):
        self.error = error

    def getpeername(self):
        return ("192.0.2.10", 3493)

    def sendall(self, data):
        pass

    def settimeout(self, seconds):
        pass

    def recv(self, size):
        raise self.error

    def close(self):
        pass


class ErrorTextStaysOnTheServer(unittest.TestCase):
    """An exception's text can carry names, paths and API answers. Viewers read
    GET /api/ups, the leader's shared status, the alerts and their pushes and
    Homestead's health, and the module's log lines are read by whoever reads
    the log: none of them carries it. They get a fixed sentence by error
    class, the error's type and, for an HTTP error, its status code. The
    module's own sentences (the NUT client's, the address guard's) stay."""

    CFG = {"host": "192.0.2.10", "port": 3493, "ups": "rack"}

    def setUp(self):
        import tempfile
        import homestead_alerts as ALERTS
        UPS.reset()
        self.addCleanup(UPS.reset)
        self.addCleanup(mock.patch.stopall)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        mock.patch.object(ALERTS, "DATA_DIR", folder.name).start()
        self.enterContext(mock.patch.object(UPS, "_tests", []))
        self.beats = []

    def rounds(self, count, load=None, read=None, checked=("192.0.2.10",)):
        """count rounds on the leader with these settings; read None is the
        real read over the (patched) connection."""
        load = load if load is not None else dict(self.CFG)
        kwargs = {"side_effect": load} if isinstance(load, Exception) else {"return_value": load}
        with mock.patch.object(UPS, "load", **kwargs), \
             mock.patch.object(UPS, "checked_addresses", return_value=list(checked)):
            for i in range(count):
                UPS.step(1000 + 10 * i, leading=True, read=read,
                         beat=lambda *a, **k: self.beats.append(a[2] if len(a) > 2 else None))

    def seen(self, run, load=None):
        """Everything a viewer can read after run(), and the module's log."""
        import contextlib
        import io
        import homestead_alerts as ALERTS
        out = io.StringIO()
        with mock.patch.object(UPS.LEADER_STATE, "put") as put, contextlib.redirect_stdout(out):
            run()
            UPS._share(1_000_100)
        facts = UPS.alert_facts(now=1_000_100)
        pushed = ALERTS.observe({"ups": facts}, now=1_000_100)
        load = load if load is not None else dict(self.CFG)
        kwargs = {"side_effect": load} if isinstance(load, Exception) else {"return_value": load}
        with mock.patch.object(UPS, "load", **kwargs), \
             mock.patch.object(UPS.LEADER_STATE, "get", return_value=(None, 0)):
            try:
                answer = json.dumps(UPS.ROUTES[("GET", "/api/ups")][1](None), default=str)
            except Exception as failed:     # what the server would answer with: its words
                answer = f"{type(failed).__name__}: {failed}"
        return {"GET /api/ups": answer, "status": json.dumps(UPS.STATUS, default=str),
                "shared": json.dumps([c.args for c in put.call_args_list], default=str),
                "facts": json.dumps(facts), "pushed": json.dumps(pushed),
                "health": json.dumps([str(b) for b in self.beats if b is not None]), "log": out.getvalue()}

    def assert_hidden(self, seen, *, kind=None):
        for where, text in seen.items():
            self.assertNotIn(MARKER, text, where)
        if kind:
            self.assertIn(kind, UPS.STATUS["error"])

    def test_a_settings_read_that_fails_says_only_what_failed(self):
        for error, kind in ((_api_error(), "HTTPError 503"), (OSError(MARKER), "OSError"),
                            (RuntimeError(MARKER), "RuntimeError"), (ValueError(MARKER), "ValueError")):
            UPS.reset()
            self.beats = []
            seen = self.seen(lambda: self.rounds(3, load=error), load=error)
            self.assertEqual(UPS.STATUS["state"], "unread", kind)
            self.assertTrue(UPS.STATUS["error"].startswith("The UPS settings could not be read."), UPS.STATUS["error"])
            self.assert_hidden(seen, kind=kind)
            self.assertIn(kind, seen["GET /api/ups"])

    def test_a_settings_read_that_fails_while_watching_keeps_its_words_out_of_health(self):
        self.rounds(1, read=lambda cfg: UPS.reading({"ups.status": "OL"}))
        seen = self.seen(lambda: self.rounds(2, load=_api_error(), read=lambda cfg: UPS.reading({"ups.status": "OL"})))
        self.assertEqual(UPS.STATUS["state"], "mains")
        self.assertTrue(any("HTTPError 503" in str(b) for b in self.beats), self.beats)
        self.assert_hidden(seen)

    def test_a_settings_write_that_fails_says_only_what_failed(self):
        good = json.dumps({"host": "192.0.2.10", "ups": "rack"})
        for error, kind in ((_api_error(), "HTTPError 503"), (OSError(MARKER), "OSError"),
                            (RuntimeError(MARKER), "RuntimeError"), (ValueError(MARKER), "ValueError")):
            for body in ({"host": "192.0.2.11", "ups": "rack"}, {"host": ""}):
                with Kube(stored_map(good)), mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["192.0.2.11"]), \
                     mock.patch.object(UPS.KUBE, "update_json", side_effect=error):
                    with self.assertRaises(Exception) as caught:
                        UPS.ROUTES[("POST", "/api/ups")][1](mock.Mock(body=body))
                self.assertNotIn(MARKER, str(caught.exception), (kind, body))
                self.assertIn(kind, str(caught.exception), body)
                self.assertTrue(str(caught.exception).startswith("The UPS settings could not be saved."), caught.exception)

    def connected(self, error):
        return mock.patch.object(UPS.OUTAGE, "_connect", side_effect=error)

    def test_a_connection_that_fails_says_only_what_failed(self):
        for error, kind in ((ConnectionRefusedError(MARKER), "ConnectionRefusedError"),
                            (TimeoutError(MARKER), "TimeoutError"), (OSError(MARKER), "OSError"),
                            (socket.gaierror(MARKER), "gaierror")):
            UPS.reset()
            self.beats = []
            with self.connected(error):
                seen = self.seen(lambda: self.rounds(3))
            self.assertEqual(UPS.STATUS["state"], "unreachable", kind)
            self.assertTrue(UPS.STATUS["error"].startswith("The UPS could not be read."), UPS.STATUS["error"])
            self.assert_hidden(seen, kind=kind)

    def test_a_read_that_breaks_off_says_only_what_failed(self):
        with mock.patch.object(UPS.OUTAGE, "_connect", return_value=_BrokenSocket(ConnectionResetError(MARKER))):
            seen = self.seen(lambda: self.rounds(3))
        self.assertEqual(UPS.STATUS["state"], "unreachable")
        self.assert_hidden(seen, kind="ConnectionResetError")

    def test_a_name_lookup_that_fails_says_only_what_failed(self):
        cfg = {**self.CFG, "host": "nut.example.com"}
        for error, words in ((OSError(MARKER), "nut.example.com could not be found"),
                             (socket.gaierror(MARKER), "nut.example.com could not be found"),
                             (RuntimeError(MARKER), "RuntimeError")):
            UPS.reset()
            with mock.patch.object(UPS.OUTAGE, "_resolve", side_effect=error), mock.patch.object(UPS, "load", return_value=cfg):
                seen = self.seen(lambda: [UPS.step(1000 + 10 * i, leading=True, beat=lambda *a, **k: None)
                                          for i in range(3)], load=cfg)
            self.assertEqual(UPS.STATUS["state"], "unreachable")
            self.assert_hidden(seen, kind=words)

    def test_an_unexpected_error_inside_a_round_says_only_its_kind(self):
        def run():
            with mock.patch.object(UPS, "_share", side_effect=RuntimeError(MARKER)):
                self.rounds(1, read=lambda cfg: UPS.reading({"ups.status": "OL"}))
        seen = self.seen(run)
        self.assert_hidden(seen)
        self.assertIn("RuntimeError", seen["log"])
        self.assertTrue(any("RuntimeError" in str(b) for b in self.beats), self.beats)

    def test_the_loop_logs_only_the_kind_of_what_failed(self):
        import contextlib
        import io

        class Stop(BaseException):
            pass

        @contextlib.contextmanager
        def activity():
            raise RuntimeError(MARKER)
            yield

        out = io.StringIO()
        with mock.patch.object(UPS._wake, "wait", side_effect=Stop), contextlib.redirect_stdout(out):
            with self.assertRaises(Stop):
                UPS.run(activity)
        self.assertNotIn(MARKER, out.getvalue())
        self.assertIn("RuntimeError", out.getvalue())

    def test_a_hostile_err_line_reaches_no_viewer(self):
        for err in (f"{MARKER}", f"DATA-STALE-{MARKER}", f"EVIL {MARKER}", f"ACCESS-DENIED {MARKER}"):
            UPS.reset()
            with FakeUpsd("rack", {}, err=err) as fake:
                seen = self.seen(lambda: self.rounds(3, load={**self.CFG, "port": fake.port}, checked=("127.0.0.1",)))
            self.assertEqual(UPS.STATUS["state"], "unreachable", err)
            self.assert_hidden(seen)
            self.assertTrue(UPS.STATUS["error"].startswith("The NUT server"), UPS.STATUS["error"])

    def test_an_err_code_is_named_only_when_it_looks_like_one(self):
        for err, words in (("SOME-NEW-CODE", "an error Homestead does not know (ERR SOME-NEW-CODE)."),
                           ("lower-case", "an error Homestead does not know."),
                           ("A" * 41, "an error Homestead does not know."),
                           ("DATA-STALE trailing words", "no fresh data from the UPS."),
                           ("UNKNOWN-UPS", "has no UPS named rack.")):
            with FakeUpsd("rack", {}, err=err) as fake:
                with self.assertRaises(UPS.NutError) as caught:
                    UPS.list_vars(["127.0.0.1"], fake.port, "rack")
            self.assertTrue(str(caught.exception).endswith(words), (err, str(caught.exception)))
            self.assertNotIn("lower-case", str(caught.exception))

    def test_test_connection_keeps_its_own_words_and_never_an_exceptions(self):
        with self.connected(ConnectionRefusedError(MARKER)), \
             mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["192.0.2.10"]):
            with self.assertRaises(ValueError) as caught:
                UPS.test(dict(self.CFG))
        said = str(caught.exception)
        self.assertNotIn(MARKER, said)
        self.assertTrue(said.startswith("192.0.2.10:3493 could not be reached."), said)
        self.assertIn("ConnectionRefusedError", said)
        # The module's own sentence is shown whole.
        with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["169.254.169.254"]):
            with self.assertRaisesRegex(ValueError, "never reads a UPS there"):
                UPS.test(dict(self.CFG))
        own = UPS.NutError("192.0.2.10:3493 did not finish its answer within 5 seconds.")
        with mock.patch.object(UPS.OUTAGE, "_resolve", return_value=["192.0.2.10"]), \
             mock.patch.object(UPS, "list_vars", side_effect=own):
            with self.assertRaises(UPS.NutError) as caught:
                UPS.test(dict(self.CFG))
        self.assertEqual(str(caught.exception), "192.0.2.10:3493 did not finish its answer within 5 seconds.")

    def test_no_exception_is_put_into_words_outside_one_helper(self):
        # Every name an except clause binds may only go to the one helper that
        # puts errors into words (_said), to _kind (type and status code), or
        # to type(), isinstance() or getattr(); a bare `raise name` is fine.
        tree = ast.parse(inspect.getsource(UPS))
        allowed = {"_said", "_kind", "type", "isinstance", "getattr"}
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        found = []
        for handler in (n for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler) and n.name):
            for node in (n for part in handler.body for n in ast.walk(part)):
                if isinstance(node, ast.Name) and node.id == handler.name:
                    parent = parents[node]
                    ok = (isinstance(parent, ast.Call) and isinstance(parent.func, ast.Name)
                          and parent.func.id in allowed and node in parent.args) or \
                         (isinstance(parent, ast.Raise) and parent.exc is node)
                    if not ok:
                        found.append(f"line {node.lineno}: {ast.unparse(parent)[:80]}")
        self.assertEqual(found, [])
        # And no str() or formatting of an exception anywhere but _said.
        helper = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_said")
        rest = inspect.getsource(UPS).replace(ast.get_source_segment(inspect.getsource(UPS), helper), "")
        self.assertNotRegex(rest, r"str\((error|failed|again|e)\)|repr\((error|e)\)|\{(error|failed|e)[!:}]|\.args\b")


if __name__ == "__main__":
    unittest.main()
