"""A number setting with a typo stops Homestead with one line naming it (#1733),
not a crash loop whose log says only "invalid literal for int()"."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER))
import homestead_env as ENV


def start(module, **env):
    """Import module in a fresh Python with env set: (exit code, stderr)."""
    run = subprocess.run([sys.executable, "-c", f"import {module}"], cwd=SERVER, capture_output=True, text=True,
                         env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **env}, timeout=60)
    return run.returncode, run.stderr


class NumberSettings(unittest.TestCase):
    def test_a_session_length_with_a_unit_typed_stops_with_one_line_naming_it(self):
        code, err = start("homestead_auth", SESSION_TTL_HOURS="12h")
        self.assertEqual(1, code)
        self.assertEqual(['Homestead did not start: SESSION_TTL_HOURS is "12h". '
                          'It must be a whole number of hours, at least 1, such as 12.'], err.strip().splitlines())

    def test_each_number_setting_names_itself(self):
        for module, name in (("homestead_auth", "SESSION_REMEMBER_DAYS"), ("homestead_auth", "SESSION_MAX_DAYS"),
                             ("homestead_files", "FILES_SESSION_SECONDS"), ("homestead_files", "FILES_IDLE_SECONDS")):
            with self.subTest(name=name):
                code, err = start(module, **{name: "ten"})
                self.assertEqual(1, code)
                self.assertNotIn("Traceback", err)
                self.assertTrue(err.startswith(f'Homestead did not start: {name} is "ten".'), err)

    def test_a_good_value_and_an_unset_one_start(self):
        self.assertEqual((0, ""), start("homestead_auth", SESSION_TTL_HOURS="8"))
        env = {k: v for k, v in os.environ.items() if k != "SESSION_TTL_HOURS"}
        run = subprocess.run([sys.executable, "-c", "import homestead_auth as A; print(A.SESSION_TTL)"], cwd=SERVER,
                             capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual("43200", run.stdout.strip())

    def test_the_value_read(self):
        self.assertEqual(7, ENV.number("EXAMPLE_N", 3, "days", {"EXAMPLE_N": " 7 "}))
        self.assertEqual(3, ENV.number("EXAMPLE_N", 3, "days", {}))
        self.assertEqual(3, ENV.number("EXAMPLE_N", 3, "days", {"EXAMPLE_N": ""}))
        for bad in ("-1", "1.5", "7d", "0x10", "0"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit) as stop:
                ENV.number("EXAMPLE_N", 3, "days", {"EXAMPLE_N": bad})
            self.assertEqual(f'Homestead did not start: EXAMPLE_N is "{bad}". '
                             'It must be a whole number of days, at least 1, such as 3.', str(stop.exception))


    def test_a_session_length_of_zero_stops_homestead(self):
        code, err = start("homestead_auth", SESSION_TTL_HOURS="0")
        self.assertEqual(1, code)
        self.assertEqual(['Homestead did not start: SESSION_TTL_HOURS is "0". '
                          'It must be a whole number of hours, at least 1, such as 12.'], err.strip().splitlines())

    def test_a_value_holding_a_line_break_still_stops_with_one_line(self):
        with self.assertRaises(SystemExit) as stop:
            ENV.number("EXAMPLE_N", 3, "days", {"EXAMPLE_N": "7\nFAKE LOG LINE\x1b[2J"})
        self.assertEqual(['Homestead did not start: EXAMPLE_N is "7?FAKE LOG LINE?[2J". '
                          'It must be a whole number of days, at least 1, such as 3.'], str(stop.exception).splitlines())

    def test_a_caller_may_allow_zero(self):
        self.assertEqual(0, ENV.number("EXAMPLE_N", 3, "days", {"EXAMPLE_N": "0"}, minimum=0))

    def test_a_port_above_65535_stops_homestead_naming_the_range(self):
        self.assertEqual(65535, ENV.number("PORT", 8080, environ={"PORT": "65535"}, minimum=0, maximum=65535))
        with self.assertRaises(SystemExit) as stop:
            ENV.number("PORT", 8080, environ={"PORT": "70000"}, minimum=0, maximum=65535)
        self.assertEqual('Homestead did not start: PORT is "70000". It must be a whole number, from 0 to 65535, '
                         'such as 8080.', str(stop.exception))

if __name__ == "__main__":
    unittest.main()
