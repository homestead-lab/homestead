"""The package transaction filters the resolver, even when the host has never had a periodic kernel hold."""
import configparser
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_os_package_policy as policy


class Commands(unittest.TestCase):
    def test_a_missing_edge_is_only_a_hold_with_an_observed_newer_image(self):
        reason = {"reason":"No signed upgrade."}
        def seen(names):
            facts = {"package_manager":"apt", "kernel":"7.0.0-44-generic", "updates":[{"name":name} for name in names]}
            return policy.kernel_observation(facts, reason)
        self.assertEqual(reason, seen(["curl","linux-headers-7.0.0-45-generic","linux-image-7.0.0-43-generic",
                                      "linux-image-7.0.0-48-lowlatency","linux-image-7.0.0-44-generic","linux-image-generic"]))
        target = seen(["linux-image-7.0.0-45-generic","linux-image-unsigned-7.0.0-100-generic:amd64"])
        self.assertEqual(("7.0.0-44-generic","7.0.0-100-generic"), (target["from"],target["pending_kernel"]))
        self.assertEqual(reason,policy.kernel_observation({"package_manager":"dnf","updates":[{"name":"kernel-headers.x86_64"}]},reason))
        self.assertEqual("kernel-core.x86_64", policy.kernel_observation({"package_manager":"dnf","updates":[{"name":"kernel-core.x86_64"}]},reason)["pending_package"])
        self.assertEqual({},policy.kernel_observation({},{}))

    def test_custom_preserves_existing_manager_commands(self):
        for manager, command in policy.UPGRADE.items():
            self.assertEqual(command, policy.upgrade_command(manager, validated=False))
        with self.assertRaises(ValueError):
            policy.upgrade_command("other", validated=True)

    def test_dnf_filter_is_part_of_the_actual_transaction(self):
        self.assertEqual(["dnf", "-y", "--exclude=kernel", "--exclude=kernel-*", "--exclude=rke2",
                          "--exclude=rke2-*", "--exclude=k3s", "upgrade", "--refresh"],
                         shlex.split(policy.upgrade_command("dnf", validated=True)))
        self.assertTrue(policy.kernel_package("dnf", "kernel-core.x86_64"))
        self.assertTrue(policy.kernel_package("zypper", "kernel-default"))
        self.assertTrue(policy.kernel_package("apt", "linux-image-unsigned-6.15.0-foo:amd64"))
        for manager in ("apt", "dnf", "zypper"):
            self.assertFalse(policy.kernel_package(manager, "openssl"))

    def test_zypper_filters_dependencies_with_private_locks_preserving_other_host_settings(self):
        command = policy.upgrade_command("zypper", validated=True)
        tokens = shlex.split(command)
        self.assertEqual(["zypper", "--non-interactive", "refresh", "&&", "python3", "-c"], tokens[:-1])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            locks = root / "locks"
            locks.write_text("type: package\nsolvable_name: site-package\nmatch_type: exact\n")
            primary = root / "zypp.conf"
            primary.write_text(f"[main]\nlocksfile.path={locks}\ngpgcheck=on\n")
            def update(args, env):
                self.assertEqual(["zypper", "--non-interactive", "--no-refresh", "update", "--no-force-resolution"], args)
                cfg = configparser.ConfigParser()
                cfg.read(env["ZYPP_CONF"])
                private = Path(cfg["main"]["locksfile.path"])
                self.assertNotEqual(private, locks)
                self.assertTrue(cfg["main"].getboolean("gpgcheck"))
                self.assertTrue(cfg["main"].getboolean("locksfile.apply"))
                self.assertIn(locks.read_text(), private.read_text())
                self.assertIn("solvable_name: kernel-*\nmatch_type: glob\n", private.read_text())
                return 8
            before = locks.read_text(), primary.read_text()
            with patch.dict(os.environ, ZYPP_CONF=str(primary)), patch.object(subprocess, "call", side_effect=update):
                with self.assertRaises(SystemExit) as stopped:
                    exec(tokens[-1], {})
            self.assertEqual(8, stopped.exception.code)
            self.assertEqual(before, (locks.read_text(), primary.read_text()))


@unittest.skipUnless(shutil.which("apt-get") and os.name == "posix", "requires a Debian-family apt resolver")
class AptSolver(unittest.TestCase):
    def test_fresh_solver_holds_new_abi_and_its_dependencies_without_holding_openssl(self):
        # A private file: repository, private installed status, and simulation: no real packages installed or downloaded.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for directory in ("repo", "lists/partial", "cache/archives/partial", "empty", "bin"):
                (root / directory).mkdir(parents=True)
            (root / "sources.list").write_text(f"deb [trusted=yes] file:{root}/repo ./\n")
            base = ("Package: {name}\nVersion: {version}\nArchitecture: all\nMaintainer: Fixture <test@example.org>\n"
                    "Description: test package\n")
            installed = ("openssl", "linux-image-1-example", "linux-generic", "site-hold")
            (root / "status").write_text("".join(base.format(name=n, version="1") + "Status: install ok installed\n\n" for n in installed))
            release = {"openssl": "", "linux-image-2-example": "", "linux-generic": "linux-image-2-example",
                       "linux-image-1-example": "", "site-hold": ""}
            (root / "repo/Packages").write_text("".join(base.format(name=n, version="2")
                + (f"Depends: {dep}\n" if dep else "") + f"Filename: ./{n}.deb\nSize: 1\nSHA256: " + "f"*64 + "\n\n"
                for n, dep in release.items()))
            (root / "preferences").write_text("Package: site-hold\nPin: version *\nPin-Priority: -1\n")
            cfg = root / "apt.conf"
            cfg.write_text(f'Dir::State::status "{root}/status";\nDir::State::lists "{root}/lists";\n'
                           f'Dir::Cache "{root}/cache";\nDir::Etc::preferences "{root}/preferences";\n'
                           f'Dir::Etc::sourcelist "{root}/sources.list";\nDir::Etc::parts "{root}/empty";\n'
                           f'Dir::Etc::preferencesparts "{root}/empty";\nDir::Etc::sourceparts "{root}/empty";\n'
                           f'Dir::State::extended_states "{root}/extended_states";\nAcquire::Languages "none";\n')
            native = shlex.quote(shutil.which("apt-get"))
            driver = root / "bin/apt-get"
            driver.write_text(f'#!/bin/sh\ncase " $* " in *" upgrade "*) exec {native} -s "$@";; esac\nexec {native} "$@"\n')
            driver.chmod(0o755)
            env = dict(os.environ, APT_CONFIG=str(cfg), PATH=f"{root}/bin:" + os.environ["PATH"], LC_ALL="C")
            def packages(validated):
                result = subprocess.run(["sh", "-c", policy.upgrade_command("apt", validated=validated)], env=env,
                                        text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                self.assertEqual(0, result.returncode, result.stdout)
                return {line.split()[1] for line in result.stdout.splitlines() if line.startswith("Inst ")}
            self.assertTrue({"openssl", "linux-generic", "linux-image-2-example"} <= packages(False))
            self.assertEqual({"openssl"}, packages(True))
            self.assertNotIn("linux-image", (root / "preferences").read_text())
