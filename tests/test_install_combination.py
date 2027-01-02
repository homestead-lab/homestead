"""Run the one-file installer's signed selection and host/cluster gates."""
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import zipfile

from test_install_script import DEFAULT_VERSION, ROOT, SCRIPT, SH, functions, run, stand_in

sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "server"))
import bundle_install_selector as bundle
import homestead_catalog_signature as signature
import homestead_combinations as combinations
import homestead_ed25519 as ed25519
import install_combination as selector

HOST = {"os": "ubuntu", "release": "26.04", "arch": "amd64", "kernel": "7.0.0-44-generic",
        "sysctls": {selector.APPARMOR: "0"}}
PINS = {"k3s": "v1.36.1+k3s1", "longhorn": "v1.9.1", "kubevirt": "v1.6.0", "cdi": "v1.62.0",
        "kube-vip": "0.11.1", "multus": "v4.3.118", "macvtap": "v0.13.2"}
ENV = {"HS_ROLE": "new", "HS_NODE_IP": "192.0.2.50", "HS_LONGHORN": "yes", "HS_KUBEVIRT": "yes",
       "HS_YES": "1"}


class InstallerCombinationTests(unittest.TestCase):
    def setUp(self):
        self.secret = bytes(range(32))
        self.public = ed25519.public_key(self.secret).hex()
        self.row = {"parts": PINS, "host": HOST, "topology": "single-node", "homestead": DEFAULT_VERSION,
                    "tested": "2026-12-10", "install_run": "https://github.com/homestead-lab/homestead/actions/runs/1",
                    "upgrades_from": []}
        self.row["id"] = combinations.identity(self.row)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "signed.json"
        self.doc = {"generated": "2026-12-10T00:00:00Z", "combinations": [self.row]}
        self.sign()

    def sign(self):
        self.doc["signature"] = base64.b64encode(ed25519.sign(self.secret, signature.canonical(self.doc))).decode()
        self.path.write_text(json.dumps(self.doc))

    def test_embedded_selector_matches_release_sources(self):
        payload = SCRIPT.read_text(encoding="utf-8").split(bundle.START)[1].split(bundle.END)[0]
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(payload))) as archive:
            self.assertEqual(set(bundle.SOURCES), set(archive.namelist()))
            for name, source in bundle.SOURCES.items():
                self.assertEqual(source.read_text(encoding="utf-8"), archive.read(name).decode(),
                                 "Run python scripts/bundle_install_selector.py")

    def test_selection_requires_signature_and_exact_profile(self):
        with mock.patch.object(signature, "PUBLIC_KEY", self.public), mock.patch.object(selector, "observed_host", return_value=HOST):
            self.assertEqual((self.row, self.doc["generated"]), selector.selection(self.path, PINS, "single-node", DEFAULT_VERSION))
            with self.assertRaisesRegex(ValueError, "No signed tested combination"):
                selector.selection(self.path, {"k3s"}, "single-node", DEFAULT_VERSION)
            self.doc["combinations"][0]["withdrawn"] = True
            self.path.write_text(json.dumps(self.doc))
            with self.assertRaisesRegex(ValueError, "signature"):
                selector.selection(self.path, PINS, "single-node", DEFAULT_VERSION)

    def test_the_list_age_is_counted_from_its_date_and_named_past_thirty_days(self):
        dated = selector.calendar.timegm(time.strptime("2026-12-10T00:00:00Z", "%Y-%m-%dT%H:%M:%SZ"))
        self.assertEqual((29, ""), selector.list_age("2026-12-10T00:00:00Z", now=dated + 29 * 86400 + 60))
        days, warning = selector.list_age("2026-12-10T00:00:00Z", now=dated + 31 * 86400 + 60)
        self.assertEqual(31, days)
        for words in ("31 days old", "2026-12-10", "github.com"):
            self.assertIn(words, warning)
        days, warning = selector.list_age("2026-12-10T00:00:00Z", now=dated - 3 * 86400)
        self.assertEqual(0, days)
        self.assertIn("clock", warning, "a clock behind the list's date says so")

    @unittest.skipUnless(SH, "POSIX shell required")
    def test_installer_output_at_29_and_31_days(self):
        script = self.installer_fixture()
        env = dict(ENV, HS_VALIDATED_CATALOG=str(self.path))
        for days, warned in ((29, False), (31, True)):
            with self.subTest(days=days):
                # An hour into the day, so the whole days are exactly these.
                self.doc["generated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400 - 3600))
                self.sign()
                code, output = run(["--dry-run", "--skip-checks"], env, tested=True, script_text=script)
                self.assertEqual(code, 0, output)
                self.assertIn(f"Age {days} days", output)
                self.assertIn("bootstrap-k3s.sh server", output, "unattended, it goes on")
                self.assertEqual(warned, f"tested-versions list is {days} days old" in output, output)

    @unittest.skipUnless(SH, "POSIX shell required")
    def test_an_old_list_asks_by_hand_and_goes_on_unattended(self):
        setup = ('printf \'Combination x\\nWarning The tested-versions list is 31 days old.\\n\' > "$WORK_TMP/combination"\n'
                 'choose() { echo "asked: $3" >&2; printf %s "$ANSWER"; }\n')
        local = {"HS_VALIDATED_CATALOG": "/tmp/list.json"}
        by_hand = setup + 'interactive() { return 0; }\nold_list && echo WENT-ON'
        code, output = functions(by_hand, {**local, "ANSWER": "stop"})
        self.assertNotEqual(code, 0, output)
        self.assertIn("asked: The tested-versions list is 31 days old.", output)
        self.assertNotIn("WENT-ON", output)
        code, output = functions(by_hand, {**local, "ANSWER": "go"})
        self.assertEqual((0, True), (code, "WENT-ON" in output), output)
        unattended = setup + 'interactive() { return 1; }\nold_list && echo WENT-ON'
        code, output = functions(unattended, {**local, "ANSWER": "stop"})
        self.assertEqual(0, code, output)
        self.assertIn("31 days old", output)
        self.assertNotIn("asked", output)
        self.assertIn("WENT-ON", output)
        code, output = functions(unattended, {**local, "HS_OLD_LIST": "stop"})
        self.assertNotEqual(code, 0, "HS_OLD_LIST=stop stops an unattended install")
        fresh = 'printf \'Combination x\\n\' > "$WORK_TMP/combination"\ninteractive() { return 0; }\nold_list && echo WENT-ON'
        code, output = functions(fresh, local)
        self.assertEqual(0, code, output)
        self.assertNotIn("asked", output)
        self.assertNotIn("days old", output)
        self.assertIn("WENT-ON", output)

    @unittest.skipUnless(SH, "POSIX shell required")
    def test_a_list_just_downloaded_shows_its_age_and_goes_on_without_asking(self):
        self.doc["generated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 40 * 86400 - 3600))
        self.sign()
        with tempfile.TemporaryDirectory() as tools:
            # A download that returns this list.
            stand_in(tools, "curl", f'while [ $# -gt 0 ]; do [ "$1" = -o ] && cp "{self.path}" "$2"; shift; done')
            script = self.installer_fixture()
            text = script if isinstance(script, str) else Path(script).read_text()
            snippet = (f'DIST=k3s; longhorn=yes; kubevirt=yes; REF=v{DEFAULT_VERSION}; EXPLICIT_REF=""\n'
                       'interactive() { return 0; }\nchoose() { echo "asked: $1" >&2; printf %s tested; }\n'
                       'new_version_policy; echo "WENT-ON $version_policy"')
            with mock.patch("test_install_script.SCRIPT", Path(tools, "install.sh")):
                Path(tools, "install.sh").write_text(text)
                code, output = functions(snippet, {"HS_OLD_LIST": "stop"}, path_extra=tools)
        self.assertEqual(0, code, output)
        self.assertIn("WENT-ON tested", output)
        self.assertIn("Age 40 days", output)
        self.assertNotIn("asked: HS_OLD_LIST", output)
        self.assertNotIn("days old", output, "there is no newer list to download")

    @unittest.skipUnless(SH, "POSIX shell required")
    def test_a_clock_behind_the_list_is_said_and_only_a_local_file_is_asked_about(self):
        snippet = ('printf \'Combination x\\nClock The list is dated later than the clock on this host.\\n\' > "$WORK_TMP/combination"\n'
                   'choose() { echo "asked: $1" >&2; printf go; }\n'
                   'interactive() { [ "$BY_HAND" = yes ]; }\nold_list && echo WENT-ON')
        local = {"HS_VALIDATED_CATALOG": "/tmp/list.json"}
        for env, asked in (({**local, "BY_HAND": "yes"}, True), ({"BY_HAND": "yes"}, False),
                           ({"BY_HAND": "no", "HS_OLD_LIST": "stop"}, False)):
            with self.subTest(env=env):
                code, output = functions(snippet, {"HS_YES": "", **env})
                self.assertEqual(0, code, output)
                self.assertIn("later than the clock on this host", output)
                self.assertIn("WENT-ON", output)
                self.assertEqual(asked, "asked: HS_OLD_LIST" in output, output)

    @unittest.skipUnless(SH, "POSIX shell required")
    def test_custom_versions_are_offered_before_the_question_about_an_old_list(self):
        setup = ('tested_versions() { printf \'Combination x\\nWarning The list is 31 days old.\\n\' > "$WORK_TMP/combination"; }\n'
                 'interactive() { return 0; }\n'
                 'choose() { echo "asked: $1" >&2; case "$1" in HS_VERSION_POLICY) printf %s "$POLICY" ;; *) printf go ;; esac; }\n'
                 'new_version_policy; echo "WENT-ON $version_policy"')
        local = {"HS_VALIDATED_CATALOG": "/tmp/list.json"}
        code, output = functions(setup, {**local, "POLICY": "custom"})
        self.assertEqual(0, code, output)
        self.assertIn("WENT-ON custom", output)
        self.assertNotIn("asked: HS_OLD_LIST", output, "Custom versions do not use the list")
        code, output = functions(setup.replace("new_version_policy;", "set_version() { :; }; new_version_policy;"),
                                 {**local, "POLICY": "tested"})
        self.assertEqual(0, code, output)
        self.assertLess(output.index("asked: HS_VERSION_POLICY"), output.index("asked: HS_OLD_LIST"), output)

    @unittest.skipUnless(SH, "POSIX shell required")
    def test_default_rejects_untrusted_list_before_bootstrap(self):
        code, output = run(["--dry-run", "--skip-checks"], dict(ENV, HS_VALIDATED_CATALOG=str(self.path)), tested=True)
        self.assertNotEqual(code, 0, output)
        self.assertIn("signature", output)
        self.assertIn("HS_VERSION_POLICY=custom", output)
        self.assertNotIn("bootstrap-k3s.sh server", output)

    def installer_fixture(self, host=HOST):
        # A disposable release uses the test key and known host facts. The actual
        # shell, signature check, combination selector and bootstrap arguments run.
        with tempfile.TemporaryDirectory() as tmp:
            sources = dict(bundle.SOURCES)
            for name, old, new in (("homestead_catalog_signature.py", signature.PUBLIC_KEY, self.public),
                                   ("__main__.py", "host = observed_host(document)", "host = " + repr(host))):
                path = Path(tmp) / name
                path.write_text(sources[name].read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
                sources[name] = path
            with mock.patch.object(bundle, "SOURCES", sources):
                before, rest = SCRIPT.read_text(encoding="utf-8").split(bundle.START)
                _, after = rest.split(bundle.END)
                return before + bundle.START + bundle.bundle() + bundle.END + after

    def test_kernel_package_probe_requires_installed_package_and_completed_boot(self):
        installed = subprocess.CompletedProcess([], 0, "installed 7.0.0-44.44.1")
        with mock.patch.object(Path, "exists", return_value=False), mock.patch.object(subprocess, "run", return_value=installed) as query:
            self.assertEqual("7.0.0-44.44.1", selector.running_package(HOST["kernel"]))
            self.assertEqual("linux-image-" + HOST["kernel"], query.call_args.args[0][-1])
            query.return_value = subprocess.CompletedProcess([], 0, "config-files 7.0.0-44.44.1")
            self.assertEqual("", selector.running_package(HOST["kernel"]))
            query.side_effect = FileNotFoundError()
            self.assertEqual("", selector.running_package(HOST["kernel"]))
        with mock.patch.object(Path, "exists", return_value=True), mock.patch.object(subprocess, "run") as query:
            self.assertEqual("", selector.running_package(HOST["kernel"]))
            query.assert_not_called()

    @unittest.skipUnless(SH, "POSIX shell required")
    def test_offline_guest_preflight_checks_exact_kernel_revision_for_single_and_ha(self):
        version = "7.0.0-44.44.1"
        for topology in ("single-node", combinations.HA):
            row = dict(self.row, topology=topology, kernel_package_version=version)
            row["id"] = combinations.identity(row)
            self.doc = {"generated": self.doc["generated"], combinations.section(topology): [row]}
            self.sign()
            env = dict(ENV, HS_TOPOLOGY=topology, HS_COMBINATION_ID=row["id"], HS_VALIDATED_CATALOG=str(self.path))
            for revision in (version, "7.0.0-44.44.2", ""):
                with self.subTest(topology=topology, revision=revision):
                    script = self.installer_fixture(dict(HOST, kernel_package_version=revision))
                    code, output = run(["--check-combination"], env, tested=True, script_text=script)
                    if revision == version:
                        self.assertEqual(0, code, output)
                        self.assertIn(row["id"], output)
                    else:
                        self.assertNotEqual(0, code, output)
                        self.assertIn("No signed tested combination", output)
                        self.assertNotIn("bootstrap-k3s.sh server", output)
            # The wizard and discovery can enumerate this row before a guest supplies its observed revision.
            self.assertEqual(row, combinations.latest_install(self.doc, PINS, HOST, topology, DEFAULT_VERSION))

    @unittest.skipUnless(SH, "POSIX shell required")
    def test_offline_installer_prefers_the_complete_newer_set_after_an_older_set_is_retested(self):
        revision = "7.0.0-44.44"
        newer = dict(self.row, kernel_package_version=revision)
        older = dict(newer, parts=PINS | {"cdi": "v1.61.0", "multus": "v4.3.116"}, tested="2026-12-11")
        older["id"] = combinations.identity(older)
        self.doc = {"generated": "2026-12-11T00:00:00Z", combinations.STATIC: [newer, older]}
        self.sign()
        script = self.installer_fixture(dict(HOST, kernel_package_version=revision))
        code, output = run(["--check-combination"], dict(ENV, HS_VALIDATED_CATALOG=str(self.path)), tested=True, script_text=script)
        self.assertEqual(0, code, output)
        self.assertIn(newer["id"], output)
        self.assertNotIn(older["id"], output)

    @unittest.skipUnless(SH, "POSIX shell required")
    def test_trusted_release_passes_all_seven_pins_to_bootstrap(self):
        script = self.installer_fixture()
        env = dict(ENV, HS_VALIDATED_CATALOG=str(self.path))
        code, output = run(["--dry-run", "--skip-checks"], env, tested=True, script_text=script)
        self.assertEqual(code, 0, output)
        self.assertIn(self.row["id"], output)
        self.assertIn(self.row["install_run"], output)
        self.assertIn("Latest match in the signed file", output)
        self.assertIn(self.doc["generated"], output)
        for name, pin in PINS.items():
            self.assertIn(f"--{name}-version {pin}", output)
        code, output = run(["--check-combination"], dict(env, HS_COMBINATION_ID=self.row["id"]), tested=True, script_text=script)
        self.assertEqual(code, 0, output)
        self.assertIn("Combination " + self.row["id"], output)
        self.assertNotIn("bootstrap-k3s.sh", output)
        code, output = run(["--check-combination"], dict(env, HS_COMBINATION_ID="0" * 64), tested=True, script_text=script)
        self.assertNotEqual(code, 0)
        self.assertIn("differs from the reviewed combination", output)
        code, output = run(["--dry-run", "--skip-checks"], dict(env, HS_CDI_VERSION="v1.60.0"), tested=True, script_text=script)
        self.assertNotEqual(code, 0)
        self.assertNotIn("bootstrap-k3s.sh server", output)
        self.assertIn("differs from the tested version", output)

    @unittest.skipUnless(SH, "POSIX shell required")
    def test_exact_platform_proof_preserves_requested_release(self):
        revision = "7.0.0-44.44.1"
        self.row["kernel_package_version"] = revision
        self.sign()
        script = self.installer_fixture(dict(HOST, kernel_package_version=revision))
        env = dict(ENV, HOMESTEAD_REF="", HS_VERSION="", HS_VALIDATED_CATALOG=str(self.path))
        for pin in ("", "3.0.1"):
            code, output = run(["--dry-run", "--skip-checks"], dict(env, HS_VERSION=pin), tested=True,
                               script_text=script.replace("HOMESTEAD_REF:-v" + DEFAULT_VERSION, "HOMESTEAD_REF:-v3.0.0"))
            self.assertEqual(code, 0, output)
            self.assertIn("--homestead-version " + (pin or "3.0.0"), output)
            self.assertIn(self.row["id"], output)

    @unittest.skipUnless(SH, "POSIX shell required")
    def test_unpinned_installer_uses_attested_homestead_from_its_channel(self):
        rows = []
        for version in ("2.8.7", "2.8.9", "2.9.0-dev.2"):
            row = {**self.row, "homestead": version}
            row["id"] = combinations.identity(row)
            rows.append(row)
        self.doc["combinations"] = rows
        self.sign()
        # This released installer is newer than every verified stable release.
        script = self.installer_fixture().replace("HOMESTEAD_REF:-v" + DEFAULT_VERSION, "HOMESTEAD_REF:-v2.8.10")
        env = dict(ENV, HOMESTEAD_REF="", HS_VERSION="", HS_VALIDATED_CATALOG=str(self.path))
        code, output = run(["--dry-run", "--skip-checks"], env, tested=True, script_text=script)
        self.assertEqual(code, 0, output)
        self.assertIn("Homestead 2.8.9", output)
        self.assertIn("/v2.8.9/scripts/bootstrap-k3s.sh", output)
        self.assertIn("--homestead-version 2.8.9", output)
        for changes, args, expected in (({"HS_VERSION": "2.8.7"}, [], "2.8.7"),
                                        ({}, ["--ref", "v2.8.7"], "2.8.7"),
                                        ({"HOMESTEAD_REF": "v2.8.7"}, [], "2.8.7"),
                                        ({}, ["--ref", "dev"], "2.9.0-dev.2")):
            with self.subTest(changes=changes, args=args):
                code, output = run(["--check-combination", *args], {**env, **changes}, tested=True, script_text=script)
                self.assertEqual(code, 0, output)
                self.assertIn("Homestead " + expected, output)
        for changes, args in (({"HS_VERSION": "2.8.10"}, []), ({}, ["--ref", "v2.8.10"]),
                              ({"HS_VERSION": "2.8.7"}, ["--ref", "v2.8.9"])):
            code, output = run(["--check-combination", *args], {**env, **changes}, tested=True, script_text=script)
            self.assertNotEqual(code, 0, output)
            self.assertNotIn("Combination ", output)
        self.doc["combinations"] = rows[-1:]
        self.sign()
        code, output = run(["--check-combination"], env, tested=True, script_text=script)
        self.assertNotEqual(code, 0, output)
        self.assertIn("stable channel", output)

    @unittest.skipUnless(SH, "POSIX shell required")
    def test_join_requires_existing_cluster_release(self):
        env = dict(ENV, HS_ROLE="agent", HS_SERVER="192.0.2.5", HS_TOKEN="cluster-token", HS_K8S_VERSION="",
                   HS_LONGHORN_DATA_PATH="/mnt/longhorn-os")
        code, output = run(["--dry-run", "--skip-checks"], env, tested=True)
        self.assertNotEqual(code, 0)
        self.assertIn("HS_K8S_VERSION", output)
        self.assertNotIn("bootstrap-k3s.sh agent", output)

    @unittest.skipUnless(SH, "POSIX shell required")
    def test_join_selects_reported_version_and_rejects_conflicting_pin(self):
        snippet = '''
            cluster_version() { echo v1.33.4+rke2r1; }
            DIST=rke2; DRY=0
            pin_join_version
            version_args k8s
        '''
        code, output = functions(snippet)
        self.assertEqual(code, 0, output)
        self.assertIn("--rke2-version v1.33.4+rke2r1", output)
        code, output = functions(snippet, {"HS_K8S_VERSION": "v1.34.0+rke2r1"})
        self.assertNotEqual(code, 0)
        self.assertIn("differs from the existing server version", output)

    @unittest.skipUnless(SH, "POSIX shell required")
    def test_direct_bootstrap_and_existing_addons_require_custom(self):
        # Stop at the first host check: this fixture can never run an installation.
        bootstrap = (ROOT / "scripts/bootstrap-k3s.sh").read_text().split('[ "$(id -u)"', 1)[0]
        for mode in ("server", "addons"):
            result = subprocess.run([SH, "-s", "--", mode], input=bootstrap, text=True,
                                    capture_output=True, env={**os.environ, "HS_VERSION_POLICY": "tested"})
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("HS_VERSION_POLICY=custom", result.stderr)
        code, message = functions("k3s() { return 1; }; add_to_cluster", {"HS_YES": "1", "HS_VERSION_POLICY": "tested"})
        self.assertNotEqual(code, 0)
        self.assertIn("requires explicit Custom", message)
