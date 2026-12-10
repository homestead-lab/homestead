"""scripts/install.sh: the one-line installer and node doctor, run with
--dry-run and answers given ahead, so what it would do can be checked
without a machine to install on. The doctor runs against stand-ins for
systemctl, k3s and the rest."""
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "install.sh"
DEFAULT_VERSION = re.search(r'^VERSION = "([^"]+)"', (ROOT / "server" / "homestead_version.py").read_text(encoding="utf-8"), re.M).group(1)
SH = shutil.which("dash") or shutil.which("sh")


def run(args, env=None, path_extra=None, *, tested=False, script_text=None):
    text = script_text if script_text is not None else SCRIPT.read_text(encoding="utf-8").replace("\r\n", "\n")
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp, "install.sh")
        script.write_text(text, encoding="utf-8", newline="\n")
        full = dict(os.environ, **(env or {}))
        if not tested:
            full.setdefault("HS_VERSION_POLICY", "custom")
        if full.get("HS_ROLE") in ("server", "agent", "tiebreaker"):
            suffix = "rke2r1" if full.get("HS_DIST") == "rke2" else "k3s1"
            full.setdefault("HS_K8S_VERSION", "v1.33.4+" + suffix)
        full.pop("KUBECONFIG", None)
        if path_extra:
            full["PATH"] = path_extra + os.pathsep + full["PATH"]
        result = subprocess.run([SH, str(script), *args], capture_output=True, text=True, env=full,
                                stdin=subprocess.DEVNULL, timeout=120)
        return result.returncode, re.sub(r"(?:/[^\s]+)?/homestead\.[A-Za-z0-9]+", "/tmp/homestead-private", result.stdout + result.stderr)


@unittest.skipUnless(SH, "no POSIX shell here")
class InstallerTests(unittest.TestCase):
    def test_console_defaults_on_and_can_be_disabled(self):
        env = {"HS_ROLE": "agent", "HS_NODE_IP": "192.0.2.11", "HS_SERVER": "192.0.2.10",
               "HS_TOKEN": "example-token", "HS_YES": "1", "HS_LONGHORN_DATA_PATH": "/mnt/longhorn-os"}
        code, out = run(["--dry-run", "--skip-checks"], env)
        self.assertEqual(0, code, out)
        self.assertIn("install-console.sh enable", out)
        code, out = run(["--dry-run", "--skip-checks"], dict(env, HS_CONSOLE="no"))
        self.assertEqual(0, code, out)
        self.assertIn("install-console.sh disable", out)
        self.assertNotIn("scripts/host-console.py", out)

    def test_console_can_be_configured_without_installing_a_cluster(self):
        for flag, action in (("--console", "enable"), ("--no-console", "disable")):
            code, out = run(["--dry-run", flag])
            self.assertEqual(0, code, out)
            self.assertIn("install-console.sh " + action, out)
            self.assertNotIn("bootstrap-k3s.sh", out)

    def test_it_is_plain_posix_shell(self):
        text = SCRIPT.read_text(encoding="utf-8").replace("\r\n", "\n")
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False, newline="\n", encoding="utf-8") as f:
            f.write(text)
        try:
            self.assertEqual(0, subprocess.run([SH, "-n", f.name]).returncode)
        finally:
            os.unlink(f.name)

    def test_a_new_cluster_runs_bootstrap_with_the_answers(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "new", "HS_NODE_IP": "10.0.0.5",
                                                          "HS_LONGHORN": "no", "HS_KUBEVIRT": "yes", "HS_YES": "1"})
        self.assertIn(f"+ sh /tmp/homestead-private/bootstrap-k3s.sh server --node-ip 10.0.0.5 --no-longhorn --kubevirt --homestead-version {DEFAULT_VERSION}", out)
        self.assertIn("http://10.0.0.5:8088", out)

    def test_joining_as_a_worker(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "agent", "HS_NODE_IP": "10.0.0.6",
                                                          "HS_SERVER": "10.0.0.5", "HS_TOKEN": "K10example::server:secret", "HS_YES": "1",
                                                          "HS_LONGHORN_DATA_PATH": "/mnt/longhorn-os"})
        self.assertIn("+ sh /tmp/homestead-private/bootstrap-k3s.sh agent https://10.0.0.5:6443 [token hidden] --node-ip 10.0.0.6", out)
        self.assertNotIn("K10example", out, "the cluster token is never shown or logged")
        self.assertIn("--longhorn-data-path /mnt/longhorn-os", out)

    def test_join_without_a_storage_path_asks_instead_of_guessing(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "agent", "HS_NODE_IP": "192.0.2.6",
                                                          "HS_SERVER": "192.0.2.5", "HS_TOKEN": "example-token", "HS_YES": "1"})
        self.assertNotEqual(0, code)
        self.assertIn("HS_LONGHORN_DATA_PATH", out)
        self.assertNotIn("bootstrap-k3s.sh agent", out)

    def test_custom_join_storage_stops_before_installing(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "agent", "HS_NODE_IP": "192.0.2.6",
                       "HS_SERVER": "192.0.2.5", "HS_TOKEN": "example-token", "HS_YES": "1",
                       "HS_LONGHORN_DATA_PATH": "/custom/data"})
        self.assertNotEqual(0, code)
        self.assertIn("Custom storage folders need manual setup", out)
        self.assertNotIn("bootstrap-k3s.sh agent", out)

    def test_joining_as_a_tiebreaker(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "tiebreaker", "HS_NODE_IP": "192.0.2.6",
                                                          "HS_SERVER": "192.0.2.5", "HS_TOKEN": "K10example::server:secret", "HS_YES": "1"})
        self.assertIn("+ sh /tmp/homestead-private/bootstrap-k3s.sh join https://192.0.2.5:6443 [token hidden] --node-ip 192.0.2.6", out)
        self.assertIn("--node-ip 192.0.2.6 --tiebreaker", out)
        self.assertNotIn("--longhorn-volume", out, "a tiebreaker holds no Longhorn data")

    def test_check_only_runs_the_checks_for_the_role_and_installs_nothing(self):
        bin_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, bin_dir, ignore_errors=True)
        stand_in(bin_dir, "curl", "exit 0")
        stand_in(bin_dir, "dd", "echo '819200 bytes copied, 0.4 s, 2 MB/s' >&2")
        code, out = run(["--check"], {"HS_ROLE": "tiebreaker"}, path_extra=bin_dir)
        self.assertIn("System Checks", out)
        self.assertIn("Disk syncs in", out)
        self.assertNotIn("bootstrap-k3s.sh", out)
        self.assertEqual(1, code, "the stand-in curl cannot reach the internet, so a check fails and it says so")

    def test_ref_needs_a_release(self):
        code, out = run(["--dry-run", "--ref"])
        self.assertEqual(2, code, out)
        self.assertIn("Option --ref needs a release", out)

    def test_a_new_rke2_cluster_always_has_longhorn(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "new", "HS_DIST": "rke2", "HS_NODE_IP": "10.0.0.5",
                                                          "HS_LONGHORN": "no", "HS_KUBEVIRT": "no", "HS_YES": "1"})
        self.assertIn("+ sh /tmp/homestead-private/bootstrap-k3s.sh server --node-ip 10.0.0.5 --rke2", out)
        self.assertNotIn("--no-longhorn", out, "RKE2 has no storage of its own")

    def test_joining_an_rke2_cluster_uses_its_supervisor_port(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "server", "HS_DIST": "rke2", "HS_NODE_IP": "10.0.0.6",
                                                          "HS_SERVER": "10.0.0.5", "HS_TOKEN": "example-token", "HS_YES": "1",
                                                          "HS_LONGHORN_DATA_PATH": "/var/lib/longhorn"})
        self.assertIn("+ sh /tmp/homestead-private/bootstrap-k3s.sh join https://10.0.0.5:9345 [token hidden] --node-ip 10.0.0.6 --rke2", out)
        self.assertIn("--longhorn-data-path /var/lib/longhorn", out)

    def test_a_work_folder_whose_name_holds_short_letters_still_reads_as_the_work_folder(self):
        """The installer hides every copy of the token, so a token that can be
        part of mktemp's random letters ("tok" in homestead.Ab12tokm, about 1 run
        in 40 000) would cut the folder's name: these tests use one with a dash."""
        bin_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, bin_dir, ignore_errors=True)
        work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        stand_in(bin_dir, "mktemp", 'd="$TMPDIR/homestead.Ab12tokm"; mkdir -p "$d" && echo "$d"')
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "server", "HS_DIST": "rke2", "HS_NODE_IP": "10.0.0.6",
                                                          "HS_SERVER": "10.0.0.5", "HS_TOKEN": "example-token", "HS_YES": "1",
                                                          "HS_LONGHORN_DATA_PATH": "/var/lib/longhorn", "TMPDIR": work},
                        path_extra=bin_dir)
        self.assertIn("+ sh /tmp/homestead-private/bootstrap-k3s.sh join https://10.0.0.5:9345 [token hidden] --node-ip 10.0.0.6 --rke2", out)

    def test_every_token_here_has_a_character_mktemp_never_picks(self):
        """The cause above, for the whole file: a token of letters and digits
        only can turn up in the work folder's random suffix."""
        tokens = re.findall(r'"HS_TOKEN": "([^"]*)"', Path(__file__).read_text(encoding="utf-8"))
        self.assertTrue(tokens)
        self.assertEqual([], [t for t in tokens if re.fullmatch(r"[A-Za-z0-9]*", t)])

    def test_an_unknown_kubernetes_is_refused(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "new", "HS_DIST": "k0s", "HS_NODE_IP": "10.0.0.5", "HS_YES": "1"})
        self.assertNotEqual(0, code)
        self.assertIn("Set HS_DIST to k3s or rke2", out)

    def test_versions_set_ahead_are_pinned(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "new", "HS_DIST": "rke2", "HS_NODE_IP": "10.0.0.5",
                                                          "HS_KUBEVIRT": "yes", "HS_K8S_VERSION": "v1.33.4+rke2r1",
                                                          "HS_LONGHORN_VERSION": "v1.9.1", "HS_KUBEVIRT_VERSION": "v1.6.0",
                                                          "HS_CDI_VERSION": "v1.62.0", "HS_VERSION": "2.8.180", "HS_YES": "1"})
        self.assertIn("server --node-ip 10.0.0.5 --kubevirt --rke2 --rke2-version v1.33.4+rke2r1 --longhorn-version v1.9.1"
                      " --kubevirt-version v1.6.0 --cdi-version v1.62.0 --homestead-version 2.8.180", out)

    def test_a_joining_node_takes_the_version_given(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "agent", "HS_NODE_IP": "10.0.0.6", "HS_SERVER": "10.0.0.5",
                                                          "HS_TOKEN": "example-token", "HS_K8S_VERSION": "v1.32.8+k3s1", "HS_YES": "1",
                                                          "HS_LONGHORN_DATA_PATH": "/mnt/longhorn-os"})
        self.assertIn("agent https://10.0.0.5:6443 [token hidden] --node-ip 10.0.0.6 --k3s-version v1.32.8+k3s1", out)

    def test_custom_pins_homestead_to_the_installer_release_without_lookups(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "new", "HS_NODE_IP": "10.0.0.5", "HS_LONGHORN": "yes",
                                                          "HS_KUBEVIRT": "no", "HS_YES": "1"})
        self.assertIn(f"+ sh /tmp/homestead-private/bootstrap-k3s.sh server --node-ip 10.0.0.5 --homestead-version {DEFAULT_VERSION}\n", out)
        self.assertNotIn("--k3s-version", out)
        self.assertNotIn("Retrieving release information", out)

    def test_kube_vip_and_multus_can_be_left_out_or_pinned(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "new", "HS_NODE_IP": "10.0.0.5", "HS_LONGHORN": "yes",
                                                          "HS_KUBEVIRT": "no", "HS_KUBEVIP": "no",
                                                          "HS_MULTUS_VERSION": "v4.3.101", "HS_YES": "1"})
        self.assertIn(f"+ sh /tmp/homestead-private/bootstrap-k3s.sh server --node-ip 10.0.0.5 --homestead-version {DEFAULT_VERSION} --no-kube-vip --multus-version v4.3.101", out)

    def test_summary_declined_changes_nothing(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "new", "HS_NODE_IP": "10.0.0.5", "HS_LONGHORN": "yes",
                                                          "HS_KUBEVIRT": "no", "HS_YES": "no"})
        self.assertNotEqual(0, code)
        self.assertIn("Installation cancelled. No changes were made.", out)
        self.assertNotIn("bootstrap-k3s.sh server", out)

    def test_harvester_gets_the_manifest_with_its_address_and_class(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "harvester", "HS_VIP": "192.0.2.250",
                                                          "HS_CLASS": "harvester-longhorn", "HS_YES": "1"})
        self.assertIn("s/192\\.0\\.2\\.242/192.0.2.250/g", out)
        # #731: anchored on the two class lines, for this manifest (longhorn) and older ones (longhorn-r2).
        self.assertIn("s/storageClassName: longhorn\\(-r2\\)\\{0,1\\}$/storageClassName: harvester-longhorn/", out)
        self.assertIn('s/value: "longhorn\\(-r2\\)\\{0,1\\}"$/value: "harvester-longhorn"/', out)
        self.assertNotIn("s/longhorn-r2/", out)
        self.assertIn("apply -f /tmp/homestead-private/deploy.yaml", out)

    def test_a_setup_code_set_ahead_must_have_the_codes_format(self):
        """#737: HS_SETUP_CODE is checked before anything is installed."""
        for bad in ("password", "ABCD-EFGH-J", "ABCD-EFGH-JU"):
            with self.subTest(bad=bad):
                code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "new", "HS_NODE_IP": "10.0.0.5",
                                                                  "HS_LONGHORN": "no", "HS_KUBEVIRT": "no", "HS_YES": "1",
                                                                  "HS_SETUP_CODE": bad})
                self.assertNotEqual(0, code)
                self.assertIn("HS_SETUP_CODE", out)
                self.assertNotIn("bootstrap-k3s.sh server", out)

    def test_a_setup_code_set_ahead_is_applied_and_never_shown_in_the_commands(self):
        for env in ({"HS_ROLE": "new", "HS_NODE_IP": "10.0.0.5", "HS_LONGHORN": "no", "HS_KUBEVIRT": "no"},
                    {"HS_ROLE": "harvester", "HS_VIP": "192.0.2.250", "HS_CLASS": "harvester-longhorn"}):
            with self.subTest(role=env["HS_ROLE"]):
                code, out = run(["--dry-run", "--skip-checks"], dict(env, HS_YES="1", HS_SETUP_CODE="k7qf-2m9x-h4"))
                self.assertEqual(0, code, out)
                self.assertIn("apply the Secret lab/homestead-setup with HS_SETUP_CODE", out)
                self.assertNotIn("K7QF", out.upper())

    def test_the_end_of_an_install_says_where_the_setup_code_is(self):
        for env in ({"HS_ROLE": "new", "HS_NODE_IP": "10.0.0.5", "HS_LONGHORN": "no", "HS_KUBEVIRT": "no"},
                    {"HS_ROLE": "harvester", "HS_VIP": "192.0.2.250", "HS_CLASS": "harvester-longhorn"}):
            with self.subTest(role=env["HS_ROLE"]):
                code, out = run(["--dry-run", "--skip-checks"], dict(env, HS_YES="1"))
                self.assertEqual(0, code, out)
                self.assertIn("Setup code:", out)
                self.assertIn("get secret homestead-setup -o jsonpath='{.data.code}' | base64 -d", out)
                self.assertNotIn("apply the Secret lab/homestead-setup", out)

    def test_bootstrap_says_how_to_show_the_setup_code_but_never_prints_it(self):
        """Its output goes to /var/log/homestead-install.log under install.sh's
        menus, and with HS_SETUP_CODE the code it could read is about to be
        replaced: only install.sh's closing message, which is not logged, shows it."""
        text = (ROOT / "scripts" / "bootstrap-k3s.sh").read_text(encoding="utf-8")
        tail = text[text.index('say "Homestead is running'):]
        self.assertIn("Setup code:", tail)
        self.assertIn("get secret homestead-setup -o jsonpath='{.data.code}' | base64 -d", tail)
        self.assertNotRegex(tail, r"\$\([^)]*get secret homestead-setup")

    def test_recorded_install_only_prints_the_setup_code_retrieval_command(self):
        code, output = functions('''
            DRY=0
            reading_secret() { echo read >> "$WORK_TMP/requested"; echo U0VDUkVU; }
            setup_code_line reading_secret
            test ! -e "$WORK_TMP/requested"
        ''', {"HS_HIDE_SETUP_CODE": "yes"})
        self.assertEqual(code, 0, output)
        self.assertIn("get secret homestead-setup", output)
        self.assertNotIn("SECRET", output)

    def test_a_question_with_no_terminal_and_no_answer_says_which_to_give(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "agent", "HS_NODE_IP": "10.0.0.6", "HS_YES": "1"})
        self.assertNotEqual(0, code)
        self.assertIn("HS_SERVER", out)


@unittest.skipUnless(SH and os.name == "posix", "needs a POSIX system")
class NodeProbeKeptTests(unittest.TestCase):
    """#1279: installing again on a running cluster keeps its earlier "no node
    probe" (homestead-install survives a reinstall that keeps Homestead's data)."""

    def reinstall(self, kept, env=None, person=False, status=0):
        """Installing Homestead on a running k3s without it (a dry run), whose
        homestead-install says node-probe: kept ("" for no ConfigMap). The
        summary is printed instead of shown; person: a terminal is there and
        every question is answered with Enter (its default); status: the
        read's exit status (1: the API did not answer)."""
        bin_dir = self.cluster(kept, status)
        terminal = "TTY=/dev/null; interactive() { true; }" if person else "interactive() { false; }"
        return functions(terminal + "\nsummary() { printf '%s\\n' \"$1\"; }\nDIST=k3s; ROLE=addons; add_to_cluster",
                         {"HS_VERSION_POLICY": "custom", **(env or {})}, path_extra=bin_dir)

    def cluster(self, kept, status=0):
        """A stand-in k3s for a running cluster without Homestead."""
        bin_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, bin_dir, ignore_errors=True)
        stand_in(bin_dir, "k3s", 'case "$*" in\n'
                 '  *"get deployment homestead"*) exit 1 ;;\n'
                 '  *"get configmap homestead-install"*) printf %s "' + kept + '"; exit ' + str(status) + ' ;;\n'
                 'esac\nexit 0')
        return bin_dir

    def test_a_cluster_that_cannot_be_asked_stops_the_install(self):
        for person in (True, False):
            code, out = self.reinstall("", person=person, status=1)
            self.assertNotEqual(0, code, out)
            self.assertNotIn("bootstrap-k3s.sh", out)
            self.assertIn("HS_NODEPROBE", out)
        code, out = self.reinstall("", {"HS_NODEPROBE": "no"}, status=1)
        self.assertEqual(0, code, out)
        self.assertIn(" --no-node-probe", self.bootstrap_line(out))

    def test_a_new_cluster_over_a_running_one_says_the_kept_choice(self):
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "new", "HS_NODE_IP": "10.0.0.5",
                                                          "HS_LONGHORN": "no", "HS_KUBEVIRT": "no", "HS_YES": "1"},
                        path_extra=self.cluster("no"))
        self.assertEqual(0, code, out)
        self.assertNotIn("node-probe", out)
        self.assertIn("kube-vip, Multus are installed", out)

    def bootstrap_line(self, out):
        line = next((l for l in out.splitlines() if "bootstrap-k3s.sh addons" in l), None)
        self.assertIsNotNone(line, out)
        return line

    def test_an_unattended_reinstall_keeps_a_cluster_without_the_probe_without_it(self):
        code, out = self.reinstall("no")
        self.assertEqual(0, code, out)
        self.assertNotIn(" --node-probe", self.bootstrap_line(out))
        self.assertIn("Node probe           Not installed (kept from this cluster)", out)
        self.assertNotIn("and the node probe are installed", out)

    def test_hs_nodeprobe_yes_still_puts_it_back(self):
        code, out = self.reinstall("no", {"HS_NODEPROBE": "yes"})
        self.assertEqual(0, code, out)
        self.assertIn(" --node-probe", self.bootstrap_line(out))
        self.assertNotIn("--no-node-probe", out)
        self.assertIn("Node probe           Installed by Homestead\n", out)

    def test_hs_nodeprobe_no_is_said_to_bootstrap(self):
        code, out = self.reinstall("", {"HS_NODEPROBE": "no"})
        self.assertEqual(0, code, out)
        self.assertIn(" --no-node-probe", self.bootstrap_line(out))
        self.assertIn("Node probe           Not installed\n", out)

    def test_without_an_earlier_choice_the_probe_is_installed(self):
        code, out = self.reinstall("")
        self.assertEqual(0, code, out)
        self.assertNotIn("node-probe", self.bootstrap_line(out))
        self.assertIn("and the node probe are installed", out)
        code, out = run(["--dry-run", "--skip-checks"], {"HS_ROLE": "new", "HS_NODE_IP": "10.0.0.5",
                                                          "HS_LONGHORN": "no", "HS_KUBEVIRT": "no", "HS_YES": "1"})
        self.assertEqual(0, code, out)
        self.assertNotIn("node-probe", out)
        self.assertIn("and the node probe are installed", out)

    def test_a_person_is_offered_the_earlier_choice(self):
        code, out = self.reinstall("no", person=True)
        self.assertEqual(0, code, out)
        self.assertIn(" --no-node-probe", self.bootstrap_line(out))
        self.assertIn("Node probe           Not installed (kept from this cluster)", out)
        code, out = self.reinstall("", person=True)
        self.assertEqual(0, code, out)
        self.assertIn(" --node-probe", self.bootstrap_line(out))
        self.assertIn("Node probe           Installed by Homestead\n", out)


@unittest.skipUnless(SH and sys.platform != "win32", "package-manager stand-ins need POSIX")
class MenuBootstrapTests(unittest.TestCase):
    """Run the actual startup over stdin, without root or real package changes."""

    def startup(self, manager="apt-get", behavior="success", args=(), extra_env=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / manager
            pkg.write_text("""#!/bin/sh
printf '%s %s\\n' "$(basename "$0")" "$*" >> "$TEST_CALLS"
# A slow machine: each package call takes this long.
[ -n "${TEST_DELAY:-}" ] && sleep "$TEST_DELAY"
printf 'repository progress\\n'
printf 'package diagnostic\\n' >&2
case "$TEST_BEHAVIOR" in
  fail) exit 42 ;;
  retry)
    if [ ! -e "$TEST_RETRIED" ]; then
      touch "$TEST_RETRIED"
      exit 100
    fi ;;
  hang) trap '' TERM; sleep 10 ;;
esac
# A package hook trying to read input must see EOF, not installer source.
cat > "$TEST_CONSUMED"
touch "$TEST_INSTALLED"
""", encoding="utf-8")
            pkg.chmod(0o755)
            real_timeout = shutil.which("timeout")
            if not real_timeout:
                self.skipTest("timeout is unavailable")
            # Only the hang case needs a short deadline; others get room to
            # finish on a busy machine (three package calls on the retry path).
            deadline = "-k 0.1 0.2" if behavior == "hang" else "-k 1 20"
            timer = root / "timeout"
            timer.write_text(f"""#!/bin/sh
[ "$1 $2 $3" = '-k 10 120' ] || exit 99
shift 3
exec '{real_timeout}' {deadline} "$@"
""", encoding="utf-8")
            timer.chmod(0o755)
            script = SCRIPT.read_text(encoding="utf-8").split("# Boxes are as tall", 1)[0]
            script = script.replace("TTY=/dev/tty", 'TTY="$TEST_TTY"')
            # A regular file stands in for the terminal; preserve successive writes.
            script = script.replace('> "$TTY"', '>> "$TTY"')
            # Control discovery, never the bootstrap under test. Other host
            # package managers must not become an accidental fallback.
            script = script.replace("# HS_UI=", """interactive() { return 0; }
id() { echo 0; }
have() {
  case "$1" in
    whiptail) [ -f "$TEST_INSTALLED" ] ;;
    dialog) [ "${TEST_DIALOG:-0}" = 1 ] ;;
    timeout) [ "${TEST_NO_TIMEOUT:-0}" = 0 ] ;;
    apt-get|dnf|yum|zypper|apk) [ "$1" = "$TEST_MANAGER" ] ;;
    *) command -v "$1" >/dev/null 2>&1 ;;
  esac
}
# HS_UI=""")
            # More than a shell input buffer remains when the package command
            # runs. Reading stdin here used to eat the remainder of curl | sh.
            script += "\n" + "# remaining installer source\n" * 4096
            script += "printf 'INSTALLER_CONTINUES:%s\\n' \"$UI\"\n"
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], TERM="xterm",
                       HS_UI="", HS_VERSION_POLICY="custom", SUDO_USER="", TEST_MANAGER=manager, TEST_BEHAVIOR=behavior,
                       TEST_TTY=str(root / "terminal"), TEST_CALLS=str(root / "calls"),
                       TEST_INSTALLED=str(root / "installed"), TEST_CONSUMED=str(root / "consumed"),
                       TEST_RETRIED=str(root / "retried"))
            env.update(extra_env or {})
            if behavior == "installed":
                (root / "installed").touch()
            result = subprocess.run([SH, "-s", "--", *args], input=script, text=True,
                                    capture_output=True, env=env, timeout=30)
            def read(name):
                path = root / name
                return path.read_text() if path.exists() else ""
            return result, read("terminal"), read("calls"), read("consumed")

    def test_package_output_is_visible_and_hooks_cannot_eat_the_piped_installer(self):
        for manager in ("apt-get", "dnf", "yum", "zypper", "apk"):
            with self.subTest(manager=manager):
                result, terminal, calls, consumed = self.startup(manager)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("INSTALLER_CONTINUES:whiptail", result.stdout)
                self.assertIn("repository progress", terminal)
                self.assertIn("package diagnostic", terminal)
                self.assertIn("opening the installer", terminal)
                self.assertIn(manager, calls)
                self.assertEqual("", consumed)

    def test_failed_package_install_continues_in_text_mode_with_diagnostics(self):
        result, terminal, calls, _ = self.startup(behavior="fail")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("INSTALLER_CONTINUES:text", result.stdout)
        self.assertIn("failed (exit 42)", terminal)
        self.assertIn("package diagnostic", terminal)
        self.assertNotIn("opening the installer", terminal)

    def test_stalled_package_does_not_block_installer_and_falls_back_to_text(self):
        result, terminal, calls, _ = self.startup(behavior="hang")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("INSTALLER_CONTINUES:text", result.stdout)
        self.assertIn("timed out", terminal)
        self.assertEqual(1, len(calls.splitlines()), "do not retry after a timeout")

    def test_apt_can_refresh_stale_indexes_and_retry(self):
        result, terminal, calls, _ = self.startup(behavior="retry", extra_env={"TEST_DELAY": "0.1"})
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("INSTALLER_CONTINUES:whiptail", result.stdout)
        commands = calls.splitlines()
        self.assertEqual(3, len(commands))
        self.assertTrue(commands[0].endswith("install -y whiptail"))
        self.assertTrue(commands[1].endswith("update"))
        self.assertTrue(commands[2].endswith("install -y whiptail"))

    def test_text_report_dry_run_and_existing_menus_do_not_install_packages(self):
        cases = [(("--text",), {}, "success", "text"),
                 (("--report",), {}, "success", "text"),
                 (("--fix-safe",), {}, "success", "text"),
                 (("--dry-run",), {}, "success", "text"),
                 ((), {"HS_UI": "text"}, "success", "text"),
                 ((), {}, "installed", "whiptail"),
                 ((), {"TEST_DIALOG": "1"}, "success", "dialog")]
        for args, env, behavior, ui in cases:
            with self.subTest(args=args, env=env, behavior=behavior):
                result, terminal, calls, _ = self.startup(args=args, extra_env=env, behavior=behavior)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("INSTALLER_CONTINUES:" + ui, result.stdout)
                self.assertEqual("", calls)

    def test_missing_timeout_or_package_manager_uses_text_without_installing(self):
        for env in ({"TEST_NO_TIMEOUT": "1"}, {"TEST_MANAGER": "none"}):
            with self.subTest(env=env):
                result, terminal, calls, _ = self.startup(extra_env=env)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("INSTALLER_CONTINUES:text", result.stdout)
                self.assertIn("text prompts", terminal)
                self.assertEqual("", calls)


@unittest.skipUnless(SH and sys.platform != "win32", "terminal stand-ins need POSIX")
class TerminalSizeTests(unittest.TestCase):
    def test_nested_piped_menu_queries_size_without_changing_terminal_settings(self):
        self.check_rows("40", 0, "40")

    def test_missing_tput_failed_query_or_invalid_dimensions_use_24_rows(self):
        for value, status in (("", 127), ("99", 1), ("0", 0), ("-1", 0), ("bad", 0)):
            with self.subTest(value=value, status=status):
                self.check_rows(value, status, "24")

    def check_rows(self, value, status, expected):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, content in {
                "tput": '#!/bin/sh\n[ "$1" = lines ] || exit 1\ncat >/dev/null\nprintf "%s\\n" "$TEST_ROWS"\nexit "$TEST_STATUS"\n',
                "stty": '#!/bin/sh\ntouch "$TEST_STTY_CALLED"\nexit 1\n',
            }.items():
                path = root / name
                path.write_text(content, encoding="utf-8")
                path.chmod(0o755)
            source = SCRIPT.read_text(encoding="utf-8")
            function = source[source.index("term_rows() {"):source.index("text_lines() {")]
            script = 'TTY=/dev/null\n' + function
            script += 'menu() { rows=$(term_rows); printf "ROWS:%s\\n" "$rows"; }\npick=$(menu)\n'
            script += '# remaining source\n' * 4096 + 'printf "%s\\n" "$pick"\n'
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                       TEST_ROWS=value, TEST_STATUS=str(status), TEST_STTY_CALLED=str(root / "called"))
            result = subprocess.run([SH, "-s"], input=script, capture_output=True,
                                    text=True, env=env, timeout=5)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual("ROWS:" + expected + "\n", result.stdout)
            self.assertFalse((root / "called").exists(), "size queries must not change terminal settings")


@unittest.skipUnless(SH and sys.platform != "win32", "PTY handoff needs POSIX")
class TerminalHandoffTests(unittest.TestCase):
    def startup(self, args=(), env=None, prompt=True):
        import pty
        import select
        import time
        master, slave = pty.openpty()
        process = None
        try:
            source = SCRIPT.read_text(encoding="utf-8").split("# Boxes are as tall", 1)[0]
            source = source.replace("TTY=/dev/tty", 'TTY="$TEST_TTY"')
            source += "\nprintf 'STARTUP_COMPLETE\\n'\n"
            full = dict(os.environ, SUDO_USER="rancher", HS_ROLE="", HS_UI="text",
                        TERM="xterm", TEST_TTY=os.ttyname(slave))
            full.update(env or {})
            process = subprocess.Popen([SH, "-s", "--", *args], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=full)
            process.stdin.write(source)
            process.stdin.close()
            process.stdin = None
            seen = b""
            if prompt:
                deadline = time.monotonic() + 3
                while b"Press Enter" not in seen and time.monotonic() < deadline:
                    if select.select([master], [], [], 0.1)[0]:
                        seen += os.read(master, 4096)
                self.assertIn(b"Press Enter to open Homestead setup", seen)
                self.assertIsNone(process.poll(), "must wait for the terminal, not read script input")
                os.write(master, b"\n")
            out, err = process.communicate(timeout=5)
            self.assertEqual(0, process.returncode, err)
            self.assertIn("STARTUP_COMPLETE", out)
            if not prompt:
                self.assertFalse(select.select([master], [], [], 0)[0], "unattended mode must not prompt")
        finally:
            if process is not None and process.poll() is None:
                process.kill()
                process.communicate()
            os.close(master)
            os.close(slave)

    def test_piped_sudo_reads_the_terminal_before_opening_the_interface(self):
        self.startup()

    def test_reports_and_unattended_installs_do_not_wait_for_enter(self):
        for args, env in [(("--report",), {}), (("--fix-safe",), {}),
                          ((), {"HS_ROLE": "agent"}), ((), {"SUDO_USER": ""})]:
            with self.subTest(args=args, env=env):
                self.startup(args=args, env=env, prompt=False)


@unittest.skipUnless(SH and sys.platform != "win32", "cluster fixtures need POSIX")
class ClusterOverviewTests(unittest.TestCase):
    def overview(self, mode="running", again=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            kubectl = root / "kubectl"
            kubectl.write_text("""#!/bin/sh
printf '%s\\n' "$*" >> "$TEST_CALLS"
[ "$1" = --request-timeout=3s ] || exit 98
shift
case "$*" in
  'config view '*) echo 'https://127.0.0.1:6443' ;;
  'get nodes '*)
    [ "$TEST_MODE" != unreachable ] || exit 1
    if [ "$TEST_MODE" = many ]; then
      for n in 1 2 3 4 5 6 7 8; do printf 'node%s|198.51.100.20%s|True|v1.34.1+k3s1\\n' "$n" "$n"; done
      exit 0
    fi
    printf 'node1|192.0.2.108|True|v1.34.1+k3s1\\nnode2|192.0.2.109|False|v1.33.5+k3s1\\n' ;;
  '-n longhorn-system get daemonset '*)
    [ "$TEST_MODE" != denied ] || exit 1
    [ "$TEST_MODE" != absent ] || exit 0
    echo 'longhorn-manager|longhornio/longhorn-manager:v1.9.2|1|2' ;;
  '-n lab get deployment '*)
    [ "$TEST_MODE" != denied ] || exit 1
    [ "$TEST_MODE" != absent ] || exit 0
    if [ "$TEST_MODE" = digest ]; then
      echo 'homestead|ghcr.io/homestead-lab/homestead@sha256:1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234|1|1'
    else echo 'homestead|ghcr.io/homestead-lab/homestead:2.8.199|1|1'; fi ;;
  'get services '*)
    [ "$TEST_MODE" != denied ] || exit 1
    [ "$TEST_MODE" != absent ] || exit 0
    printf 'lab/homestead|192.0.2.242 | \\nlab/nas-data||192.0.2.243 \\nlab/pending|| \\n' ;;
  *) exit 99 ;;
esac
""", encoding="utf-8")
            kubectl.chmod(0o755)
            script = SCRIPT.read_text(encoding="utf-8")
            script = script.split("# Main-menu discovery", 1)[1].split("# ------------------------------------------------------------------ findings", 1)[0]
            script = "# Main-menu discovery" + script
            script += """
have() { command -v "$1" >/dev/null 2>&1; }
hostname() { echo node1; }
default_ip() { echo 192.0.2.108; }
term_rows() { echo 24; }
os_name() { echo Ubuntu; }
msg() { printf '%s\\n' "$2"; }
KIND=k3s-server; KC=kubectl; UI=text; here='k3s server node'
[ "$TEST_MODE" != worker ] || { KIND=k3s-agent; KC=''; }
cluster_overview
"""
            if again:
                script += "TEST_MODE=unreachable; export TEST_MODE; cluster_overview\n"
            if mode == "many":
                script += 'prepare_overview; n=1; while [ "$n" -le "$CLUSTER_PAGES" ]; do CLUSTER_PAGE=$n; echo PAGE; main_overview; n=$((n+1)); done\n'
            script += 'main_overview; echo DETAILS; cluster_details; printf "PRESENT=%s\\n" "$HOMESTEAD_PRESENT"\n'
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                       TEST_MODE=mode, TEST_CALLS=str(root / "calls"))
            result = subprocess.run([SH, "-s"], input=script, text=True, env=env,
                                    capture_output=True, timeout=10)
            self.assertEqual(0, result.returncode, result.stderr)
            calls = (root / "calls").read_text() if (root / "calls").exists() else ""
            return result.stdout, calls

    def test_main_menu_shows_live_members_versions_component_readiness_and_vips(self):
        out, calls = self.overview()
        summary, details = out.split("DETAILS", 1)
        for expected in ("192.0.2.108", "node2", "v1.34.1+k3s1", "v1.33.5+k3s1",
                         "not ready (1/2); longhorn-manager:v1.9.2", "ready (1/1); homestead:2.8.199",
                         "192.0.2.242", "127.0.0.1:6443"):
            self.assertIn(expected, summary)
        self.assertTrue(all(len(line) <= 80 for line in summary.splitlines()))
        self.assertIn("node2  192.0.2.109  NotReady", details)
        self.assertIn("192.0.2.243 (requested; pending)", details)
        self.assertIn("lab/pending  pending address", details)
        self.assertIn("PRESENT=yes", details)
        self.assertEqual(5, len(calls.splitlines()))
        self.assertNotIn("--raw", calls)

    def test_long_member_lists_can_be_paged_without_losing_addresses(self):
        out, _ = self.overview("many")
        summary = out.split("DETAILS", 1)[0]
        self.assertGreaterEqual(summary.count("PAGE"), 2)
        for n in range(1, 9):
            self.assertIn(f"198.51.100.20{n}", summary)
        self.assertNotIn("...", summary)
        self.assertTrue(all(len(line) <= 80 for line in summary.splitlines()))

    def test_addresses_wrap_and_remain_available_in_full(self):
        out, _ = self.overview()
        summary = out.split("DETAILS", 1)[0]
        self.assertIn("192.0.2.243", summary)
        self.assertIn("pending address", summary)
        self.assertNotIn("...", summary)
        self.assertTrue(all(len(line) <= 80 for line in summary.splitlines()))

    def test_digest_pinned_image_keeps_readiness_visible_on_the_main_menu(self):
        out, _ = self.overview("digest")
        summary = out.split("DETAILS", 1)[0]
        self.assertIn("Homestead   ready (1/1); homestead@sha256:1234567890ab", summary)
        self.assertIn("digest pinned", summary)
        self.assertNotIn("1234567890abcdef1234567890abcdef", summary)

    def test_absent_components_are_distinct_from_forbidden_queries(self):
        absent, _ = self.overview("absent")
        self.assertIn("Longhorn    not installed", absent)
        self.assertIn("Homestead   not installed", absent)
        self.assertIn("PRESENT=no", absent)
        self.assertIn("no LoadBalancer services", absent)
        denied, _ = self.overview("denied")
        self.assertIn("Longhorn    unavailable", denied)
        self.assertIn("Homestead   unavailable", denied)
        self.assertIn("VIPs        unavailable", denied)
        self.assertIn("PRESENT=unknown", denied)
        self.assertNotIn("not installed", denied)

    def test_failed_api_stops_followup_queries_and_clears_previous_status(self):
        out, calls = self.overview("unreachable")
        self.assertEqual(2, len(calls.splitlines()))
        self.assertIn("Cluster API unavailable or access denied", out)
        self.assertIn("PRESENT=unknown", out)
        out, _ = self.overview(again=True)
        self.assertNotIn("node2", out)
        self.assertNotIn("2.8.199", out)
        self.assertIn("Homestead   unavailable", out)

    def test_worker_without_credentials_keeps_a_useful_menu_without_querying(self):
        out, calls = self.overview("worker")
        self.assertEqual("", calls)
        self.assertIn("192.0.2.108", out)
        self.assertIn("require server-node credentials", out)
        self.assertIn("PRESENT=unknown", out)


STUBS = {
    "systemctl": """#!/bin/sh
case "$1" in
  is-active) [ "$3" = k3s ] || [ "$2" = k3s ] || [ "$3" = iscsid ] ;;
  list-unit-files) [ "$2" = k3s.service ] && echo "k3s.service enabled enabled" ;;
  *) exit 0 ;;
esac""",
    "timedatectl": "#!/bin/sh\necho yes",
    "hostname": "#!/bin/sh\necho node1",
    "df": """#!/bin/sh
echo "Filesystem 1024-blocks Used Available Capacity Mounted"
echo "/dev/sda1 100 50 50 50% /" """,
    "journalctl": "#!/bin/sh\nexit 0",
    "k3s": """#!/bin/sh
[ "$1" = kubectl ] && shift
case "$*" in
  "get --raw /readyz"|"get --raw /readyz/etcd") echo ok ;;
  "get node node1 -o jsonpath"*) echo "True true" ;;
  "get nodes --no-headers") echo "node1 Ready control-plane 1d v1.31" ;;
  "get pods -A --no-headers")
    echo "lab plex-1 0/1 CrashLoopBackOff 5 1h"
    echo "lab web-1 1/1 Running 0 1h" ;;
  "get pods -A --field-selector=status.phase=Failed --no-headers")
    echo "lab old-1 0/1 Evicted 0 1d"; echo "lab old-2 0/1 Evicted 0 1d" ;;
  *"-n lab get deploy homestead"*) case "$*" in *jsonpath*) echo 1 ;; *) echo found ;; esac ;;
  *"get crd"*) exit 1 ;;
  *"coredns"*) case "$*" in *jsonpath*) echo 1 ;; *) echo found ;; esac ;;
  *) exit 0 ;;
esac""",
}


@unittest.skipUnless(SH and sys.platform != "win32", "the stand-ins are shell scripts on PATH")
class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.bin = tempfile.mkdtemp()
        for name, text in STUBS.items():
            path = Path(self.bin, name)
            path.write_text(text + "\n", encoding="utf-8", newline="\n")
            path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def tearDown(self):
        shutil.rmtree(self.bin, ignore_errors=True)

    def test_the_report_names_what_is_wrong_and_exits_to_match(self):
        code, out = run(["--report", "--dry-run"], path_extra=self.bin)
        self.assertIn("node1 (k3s-server)", out)
        self.assertIn("[WARN] Node node1 is cordoned (fix available)", out)
        self.assertIn("[WARN] Failing pods: 1", out)
        self.assertIn("[WARN] Failed pods: 2 (fix available)", out)
        self.assertIn("[ OK ] k3s service is running", out)
        self.assertIn("[ OK ] Homestead is running", out)
        self.assertEqual(1, code, "warnings, no failures")

    def test_fix_safe_uncordons_and_clears_failed_pods_but_leaves_the_rest(self):
        code, out = run(["--fix-safe", "--dry-run"], path_extra=self.bin)
        self.assertIn("+ k3s kubectl uncordon node1", out)
        self.assertIn("+ k3s kubectl delete pods -A --field-selector=status.phase=Failed", out)
        self.assertNotIn("delete pod plex-1", out, "restarting failing pods is asked, never automatic")

    def longhorn(self, rows, nodes="node1 Ready control-plane 1d v1.31", lh_nodes="node1 true true\\n"):
        """The k3s stand-in with Longhorn installed: its volumes as name,
        robustness and the Scheduled condition's reason, and Longhorn's node
        records."""
        text = STUBS["k3s"].replace('  *"get crd"*) exit 1 ;;',
                                    '  *"get crd"*) exit 0 ;;\n  *"get volumes.longhorn.io"*) printf "%b" "' + rows + '" ;;'
                                    '\n  *"get nodes.longhorn.io"*) printf "%b" "' + lh_nodes + '" ;;')
        text = text.replace('"get nodes --no-headers") echo "node1 Ready control-plane 1d v1.31" ;;',
                            '"get nodes --no-headers") printf "%b" "' + nodes + '\\n" ;;')
        Path(self.bin, "k3s").write_text(text + "\n", encoding="utf-8", newline="\n")
        # The findings themselves, with their details: the report shows titles only.
        code, out = functions('KC="k3s kubectl"; NODE=node1; KIND=k3s-server; SERVICE=k3s; FOUND="$TMPDIR/found"; '
                              ': > "$FOUND"; check_cluster; cat "$FOUND"', path_extra=self.bin)
        return out.replace("|warn|", "\n[WARN] ").replace("|ok|", "\n[ OK ] ")

    def test_one_host_says_why_its_volumes_read_degraded_and_points_to_the_offer(self):
        out = self.longhorn("pvc-a degraded ReplicaSchedulingFailure\\npvc-b healthy <none>\\n")
        self.assertIn("[WARN] Longhorn volumes ask for more copies than this host can hold", out)
        self.assertIn("pvc-a (degraded: more copies than hosts)", out)
        self.assertIn("This cluster has one host", out)
        self.assertIn("Match copies to hosts", out)
        self.assertNotIn("rebuild automatically", out)

    def test_one_node_with_two_longhorn_records_is_not_one_host(self):
        # #809's test: one Kubernetes node and one Longhorn node record.
        out = self.longhorn("pvc-a degraded ReplicaSchedulingFailure\\n", lh_nodes="node1 true true\\nnode2 true true\\n")
        self.assertIn("pvc-a (degraded)", out)
        self.assertNotIn("Match copies to hosts", out)

    def test_otherwise_the_longhorn_check_is_as_before(self):
        out = self.longhorn("pvc-a degraded ReplicaSchedulingFailure\\n",
                            nodes="node1 Ready control-plane 1d v1.31\\nnode2 Ready <none> 1d v1.31")
        self.assertIn("[WARN] Longhorn volumes are not healthy", out)
        self.assertIn("pvc-a (degraded)", out)
        self.assertNotIn("Match copies to hosts", out)
        out = self.longhorn("pvc-a degraded <none>\\npvc-b faulted <none>\\n")
        self.assertIn("pvc-a (degraded)\npvc-b (faulted)", out)
        self.assertIn("rebuild automatically", out)
        self.assertNotIn("Match copies to hosts", out)

    def homestead_down(self, seen):
        """The k3s stand-in with Homestead not ready, its data claim on the
        Longhorn volume pvc-data, which reads as seen ("state robustness")."""
        text = STUBS["k3s"].replace(
            '  *"-n lab get deploy homestead"*) case "$*" in *jsonpath*) echo 1 ;; *) echo found ;; esac ;;\n  *"get crd"*) exit 1 ;;',
            '  *"-n lab get deploy homestead -o jsonpath={.status.readyReplicas}"*) echo "" ;;\n'
            '  *"-n lab get deploy homestead -o jsonpath={.spec.template"*) echo homestead-data ;;\n'
            '  *"-n lab get deploy homestead -o jsonpath={.spec.replicas}"*) echo 2 ;;\n'
            '  *"-n lab get deploy homestead"*) echo found ;;\n'
            '  *"-n lab get pvc homestead-data"*) echo pvc-data ;;\n'
            '  *"get crd"*) exit 0 ;;\n'
            '  *"get volumes.longhorn.io pvc-data"*) echo "' + seen + '" ;;\n'
            '  *"get settings.longhorn.io"*) echo 25 ;;')
        self.assertNotEqual(STUBS["k3s"], text)
        Path(self.bin, "k3s").write_text(text + "\n", encoding="utf-8", newline="\n")

    def test_a_faulted_data_volume_is_named_and_its_fix_runs_only_after_a_yes(self):
        self.homestead_down("detached faulted")
        code, out = functions('KC="k3s kubectl"; NODE=node1; KIND=k3s-server; SERVICE=k3s; FOUND="$TMPDIR/found"; '
                              ': > "$FOUND"; check_cluster; cat "$FOUND"', path_extra=self.bin)
        self.assertIn("homestead-data|bad|Homestead cannot start: its data volume is faulted|", out)
        self.assertIn("below Longhorn's minimal free space (25%) takes none", out)
        self.assertIn("lowers the minimal free space to 10% until the volume is back, and then sets it to 25% again", out)
        self.assertTrue(out.rstrip().endswith("fix_salvage_threshold|no"), "never one of the safe fixes")
        code, out = functions('KC="k3s kubectl"; HS_DATA_PV=pvc-data; fix_salvage_threshold', path_extra=self.bin)
        self.assertIn('+ k3s kubectl -n longhorn-system patch settings.longhorn.io storage-minimal-available-percentage --type merge -p {"value":"10"}', out)
        self.assertIn('+ k3s kubectl -n longhorn-system patch settings.longhorn.io storage-minimal-available-percentage --type merge -p {"value":"25"}', out)

    def test_a_stuck_data_volume_is_detached_and_homestead_started_with_its_copies(self):
        self.homestead_down("attaching unknown")
        code, out = functions('KC="k3s kubectl"; NODE=node1; KIND=k3s-server; SERVICE=k3s; FOUND="$TMPDIR/found"; '
                              ': > "$FOUND"; check_cluster; doctor_report', path_extra=self.bin)
        self.assertIn("[FAIL] Homestead cannot start: its data volume is stuck after a restart (fix available)", out)
        self.assertIn("    Its data volume pvc-data (homestead-data) is attaching with its health unknown", out,
                      "an unattended report prints the fix's commands")
        code, out = functions('KC="k3s kubectl"; HS_DATA_PV=pvc-data; fix_reattach_homestead', path_extra=self.bin)
        self.assertIn("+ k3s kubectl -n lab scale deployment/homestead --replicas=0", out)
        self.assertIn("+ k3s kubectl -n lab scale deployment/homestead --replicas=2", out)

    def test_attached_with_its_health_unknown_is_stuck_but_a_stopped_homestead_is_not(self):
        """k3s, 18 November 2026: attached, unknown, no engine running. A
        detached volume's health is always unknown, which is a stopped Homestead."""
        check = ('KC="k3s kubectl"; NODE=node1; KIND=k3s-server; SERVICE=k3s; FOUND="$TMPDIR/found"; '
                 ': > "$FOUND"; check_cluster; cat "$FOUND"')
        self.homestead_down("attached unknown")
        code, out = functions(check, path_extra=self.bin)
        self.assertIn("homestead-data|bad|Homestead cannot start: its data volume is stuck after a restart|", out)
        self.assertIn("The node probe's watchdog does this by itself once per boot", out)
        self.assertIn("--force --grace-period=0", out)
        self.homestead_down("detached unknown")
        code, out = functions(check, path_extra=self.bin)
        self.assertNotIn("homestead-data|", out)

    def test_a_vm_host_with_apparmors_restriction_on_is_told_and_its_fix_asks_first(self):
        # Ahead of the stand-in's other node reads, which would answer first.
        text = STUBS["k3s"].replace('case "$*" in\n', 'case "$*" in\n  *"kubevirt\\.io/schedulable"*) echo true ;;\n', 1)
        self.assertNotEqual(STUBS["k3s"], text)
        Path(self.bin, "k3s").write_text(text + "\n", encoding="utf-8", newline="\n")
        check = ('KC="k3s kubectl"; NODE=node1; FOUND="$TMPDIR/found"; APPARMOR_SETTING="$TMPDIR/setting"; '
                 'echo {} > "$APPARMOR_SETTING"; : > "$FOUND"; check_apparmor; cat "$FOUND"')
        code, out = functions(check.format(1), path_extra=self.bin)
        self.assertIn("apparmor|warn|VMs may not start on this kernel|", out)
        self.assertIn("Ubuntu 7.0.0-43", out)
        self.assertTrue(out.rstrip().endswith("fix_apparmor|no"), "never one of the safe fixes")
        code, out = functions(check.format(0), path_extra=self.bin)
        self.assertIn("apparmor|ok|AppArmor lets VMs start|", out)
        code, out = functions('fix_apparmor', path_extra=self.bin)
        self.assertIn("91-homestead-apparmor.conf", out)
        self.assertIn("+ sysctl -q -w kernel.apparmor_restrict_unprivileged_unconfined=0", out)

    def test_a_one_host_cluster_with_a_faulted_volume_says_both(self):
        out = self.longhorn("pvc-a degraded ReplicaSchedulingFailure\\npvc-b faulted <none>\\n")
        self.assertIn("[WARN] Longhorn volumes are not healthy", out)
        self.assertIn("pvc-a (degraded: more copies than hosts)\npvc-b (faulted)", out)
        self.assertIn("Match copies to hosts", out)
        self.assertIn("restored from a backup", out)


def functions(snippet, env=None, path_extra=None):
    """The installer's functions without its main program, then snippet, as a dry run."""
    text = SCRIPT.read_text(encoding="utf-8").replace("\r\n", "\n")
    text = text.split("# ------------------------------------------------------------------ start", 1)[0]
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp, "functions.sh")
        script.write_text(text + "\n" + snippet + "\n", encoding="utf-8", newline="\n")
        full = dict(os.environ, HS_UI="text", TMPDIR=tmp, **(env or {}))
        full.pop("KUBECONFIG", None)
        if path_extra:
            full["PATH"] = path_extra + os.pathsep + full["PATH"]
        result = subprocess.run([SH, str(script), "--dry-run"], capture_output=True, text=True, env=full,
                                stdin=subprocess.DEVNULL, timeout=60)
        return result.returncode, result.stdout + result.stderr


def stand_in(directory, name, body):
    path = Path(directory, name)
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@unittest.skipUnless(SH and os.name == "posix", "needs a POSIX system")
class InstallerFixTests(unittest.TestCase):
    def test_a_token_is_hidden_wherever_a_command_line_is_shown(self):
        code, out = functions('SECRET="a.b*c"; hide "join x a.b*c y a.b*c"; echo; hide "no secret here"')
        self.assertEqual("join x [token hidden] y [token hidden]\nno secret here", out.strip())

    def test_logs_are_readable_by_root_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp, "install.log")
            log.write_text("old\n")
            log.chmod(0o644)
            fresh = Path(tmp, "doctor.log")
            functions(f'private_log "{log}"; private_log "{fresh}"')
            self.assertEqual(0o600, stat.S_IMODE(log.stat().st_mode))
            self.assertEqual(0o600, stat.S_IMODE(fresh.stat().st_mode))

    @unittest.skipUnless(shutil.which("pgrep"), "needs pgrep")
    def test_an_interrupt_stops_the_install_step_and_everything_it_started(self):
        code, out = functions('''
            sh -c 'sleep 30 & sleep 30; wait' &
            job=$!; sleep 1
            children=$(pgrep -P "$job" | tr '\\n' ' ')
            [ -n "$children" ] || echo "no children seen"
            stop_tree "$job"; sleep 1
            # A stopped child whose parent is gone waits as a zombie until PID 1
            # reaps it, and kill -0 still finds a zombie. In a container whose
            # PID 1 is the test's python, nothing reaps it: stopped all the same.
            for pid in $job $children; do
              kill -0 "$pid" 2>/dev/null && [ "$(ps -o stat= -p "$pid" | cut -c1)" != Z ] && echo "still running: $pid"
            done
            echo checked''')
        self.assertIn("checked", out)
        self.assertNotIn("no children seen", out)
        self.assertNotIn("still running", out)

    def test_a_cancelled_question_stops_the_installation(self):
        with tempfile.TemporaryDirectory() as bin_dir:
            # The address box is cancelled: whiptail exits 1.
            stand_in(bin_dir, "whiptail", 'case "$*" in *"Homestead and Apps Address"*) exit 1 ;; esac; exit 0')
            code, out = functions('''
                UI=whiptail; BOX=whiptail; TTY=/dev/null; interactive() { true; }
                pick_vip
                echo "still installing with VIP=[$VIP]"''', path_extra=bin_dir)
        self.assertNotEqual(0, code, out)
        self.assertIn("Installation cancelled", out)
        self.assertNotIn("still installing", out)

    def test_a_typo_in_a_text_menu_asks_again(self):
        import pty
        master, slave = pty.openpty()
        try:
            os.write(master, b"7\nx\n2\n")
            code, out = functions('''
                TTY="$TEST_TTY"; interactive() { true; }
                pick=$(choose HS_NOPE "Mode" "Pick one" a "First" b "Second") || exit
                echo "picked [$pick]"''', env={"TEST_TTY": os.ttyname(slave)})
        finally:
            os.close(master)
            os.close(slave)
        self.assertIn("picked [b]", out)

    def test_restore_warns_about_other_servers_when_the_cluster_cannot_be_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "server/db/snapshots").mkdir(parents=True)
            Path(tmp, "server/db/snapshots/etcd-snapshot-1").write_text("x")
            code, out = functions(f'''
                KIND=k3s-server; DATA="{tmp}"
                kc() {{ return 1; }}
                menu() {{ echo etcd-snapshot-1; }}
                typed() {{ printf '%s\\n' "$2"; return 1; }}
                restore''')
        self.assertIn("could not be asked how many server nodes", out)
        self.assertNotIn("integer expression", out)

    def test_the_clock_fix_enables_chrony_by_its_real_unit_name(self):
        with tempfile.TemporaryDirectory() as bin_dir:
            stand_in(bin_dir, "systemctl", '''case "$*" in
  "list-unit-files chrony.service") echo "chrony.service enabled enabled" ;;
  "list-unit-files chronyd.service") echo "chronyd.service alias -" ;;
esac''')
            code, out = functions("fix_clock", path_extra=bin_dir)
        self.assertIn("+ systemctl enable --now chrony", out)
        self.assertNotIn("chronyd", out)

    def test_safe_fixes_run_each_fix_once(self):
        code, out = functions('''
            SERVICE=k3s; sleep() { :; }
            found service bad "k3s service is not running" "" fix_restart yes
            found certs warn "Certificates expire in 30 days" "" fix_restart yes
            safe_fixes''')
        self.assertEqual(1, out.count("+ systemctl restart k3s"), out)

    def test_coredns_is_checked_on_rke2_under_its_own_name(self):
        code, out = functions('''
            KC=stub; KIND=rke2-server; NODE=node1; DATA=/nonexistent
            kc() { case "$*" in
              "get --raw /readyz"|"get --raw /readyz/etcd") return 0 ;;
              "get node node1 "*) echo "True " ;;
              "-n kube-system get deploy rke2-coredns-rke2-coredns") return 0 ;;
              "-n kube-system get deploy rke2-coredns-rke2-coredns -o jsonpath="*) echo "" ;;
              *) return 1 ;; esac; }
            check_cluster
            grep "^dns|" "$FOUND"
            fix=$(grep "^dns|" "$FOUND" | cut -d"|" -f5); $fix''')
        self.assertIn("dns|bad|CoreDNS is not ready", out)
        self.assertIn("rollout restart deployment/rke2-coredns-rke2-coredns", out)



FIO_OUT = """  fsync/fdatasync/sync_file_range:
    sync (usec): min=530, max=21000, avg=1300.12, stdev=800.1
    sync percentiles (usec):
     |  1.00th=[  578],  5.00th=[  603], 10.00th=[  619], 20.00th=[  652],
     | 99.00th=[ 14222], 99.50th=[16712], 99.90th=[20055], 99.95th=[21000],
"""


@unittest.skipUnless(SH and os.name == "posix", "needs a POSIX system")
class SmallServerCheckTests(unittest.TestCase):
    def checks(self, overrides):
        code, out = functions(overrides + '\nsmall_server_checks\nprintf "%s\\n" "$REPORT"; echo "FAILED=$FAILED"')
        self.assertEqual(0, code, out)
        return out

    HEALTHY = ('etcd_sync_ms() { echo 2; }\ncgroup_memory() { true; }\nvxlan_available() { true; }\n'
               'swap_on() { false; }\npi_throttled() { echo ""; }\nis_pi() { false; }\n')

    def test_a_healthy_small_server_passes_every_check(self):
        out = self.checks(self.HEALTHY)
        self.assertIn("PASS  Disk syncs in 2 ms", out)
        self.assertIn("FAILED=0", out)

    def test_a_slow_disk_warns_with_what_etcd_needs(self):
        out = self.checks(self.HEALTHY + 'etcd_sync_ms() { echo 38; }\n')
        self.assertIn("WARN  Disk syncs in 38 ms", out)
        self.assertIn("under 10 ms", out)

    def test_no_memory_cgroup_fails_and_names_the_pi_fix(self):
        out = self.checks(self.HEALTHY + 'cgroup_memory() { false; }\nis_pi() { true; }\n')
        self.assertIn("FAIL  The memory cgroup controller is off", out)
        self.assertIn("cgroup_enable=memory cgroup_memory=1", out)
        self.assertIn("FAILED=1", out)

    def test_no_vxlan_fails(self):
        self.assertIn("FAIL  The vxlan kernel module", self.checks(self.HEALTHY + 'vxlan_available() { false; }\n'))

    def test_swap_warns(self):
        self.assertIn("WARN  Swap is on", self.checks(self.HEALTHY + 'swap_on() { true; }\n'))

    def test_a_throttled_pi_warns_with_what_the_bits_mean(self):
        out = self.checks(self.HEALTHY + 'is_pi() { true; }\npi_throttled() { echo 0x50005; }\n')
        self.assertIn("WARN  This Raspberry Pi reports 0x50005", out)
        self.assertIn("under-voltage now", out)

    def test_fio_output_reads_as_its_99th_percentile(self):
        code, out = functions(f"printf '%s' '{FIO_OUT}' | fio_p99_ms")
        self.assertEqual("14", out.strip())

    def test_dd_output_reads_as_its_average_write(self):
        code, out = functions("echo '819200 bytes (819 kB, 800 KiB) copied, 1.2 s, 683 kB/s' | dd_avg_ms 200")
        self.assertEqual("6", out.strip())

    def test_a_temperature_cap_is_named_and_not_blamed_on_power(self):
        out = self.checks(self.HEALTHY + 'is_pi() { true; }\npi_throttled() { echo 0x80008; }\n')
        self.assertIn("soft temperature limit now", out)
        self.assertIn("soft temperature limit since boot", out)
        self.assertNotIn("power supply", out)

    def test_the_disk_test_reads_dd_and_fio_in_the_c_locale(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("LC_ALL=C dd if=/dev/zero", text)
        self.assertIn("LC_ALL=C fio --name=homestead-etcd-check", text)

    def test_an_unmeasured_disk_warns_rather_than_passing(self):
        self.assertIn("WARN  Disk sync time could not be measured", self.checks(self.HEALTHY + 'etcd_sync_ms() { echo ""; }\n'))


if __name__ == "__main__":
    unittest.main()
