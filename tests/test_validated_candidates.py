"""The daily workflow's candidates and how their results are recorded (#1348, 5.5)."""
import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import validated_candidates as CANDIDATES
sys.path.insert(0, str(ROOT / "tests" / "integration"))
import validation_platform as runner

PACKAGES = gzip.compress(b"""Package: linux-image-7.0.0-43-generic
Version: 7.0.0-43.43

Package: linux-image-7.0.0-44-generic
Version: 7.0.0-44.44

Package: linux-image-unsigned-7.0.0-44-generic
Version: 7.0.0-44.44

Package: curl
Version: 8.0

Package: apparmor
Version: 5.0.1-1ubuntu1

Package: linux-firmware
Version: 20261101-1
""")


def fetch(url, headers=None):
    if "archive.ubuntu.com" in url:
        return PACKAGES
    if url.endswith("index.yaml"):
        name = "rke2-multus" if "rke2-charts" in url else "kube-vip"
        return (f"entries:\n  {name}:\n    - appVersion: 4.2.0\n      dependencies:\n"
                "        - name: whereabouts\n          version: 0.9.4\n      version: v4.3.102\n"
                "    - version: v4.4.0-rc1\n  other-chart:\n  - version: 9.9.9\n").encode()
    if "example/future-csi" in url:
        return json.dumps([{"tag_name": "2.0.0-rc1"}, {"tag_name": "2.0.0", "draft": True}, {"tag_name": "1.9.3"}]).encode()
    if "rancher/rke2" in url:
        return json.dumps([{"tag_name": "v1.37.1+rke2r1"}, {"tag_name": "v1.40.0+k3s1"}]).encode()
    if "k3s-io/k3s" in url:
        return json.dumps([{"tag_name": "v1.37.1+k3s1"}, {"tag_name": "v1.38.0-rc1+k3s1", "prerelease": True}]).encode()
    return json.dumps([{"tag_name": "v1.9.3"}, {"tag_name": "v1.9.2"}]).encode()


class FindTests(unittest.TestCase):
    def test_a_future_registered_component_enters_the_daily_matrix_by_default(self):
        parts = CANDIDATES.PARTS
        future = parts.Part("Future CSI", "future-csi", "example/future-csi", "HS_FUTURE_VERSION", "future",
                            ("volumes",))
        with mock.patch.dict(parts.REGISTRY, {"future-csi": future}):
            self.assertIs(future, parts.require_managed("future-csi", "future-csi"))
            found = CANDIDATES.find(fetch=fetch, document={"platform": {}, "host": {}})
            self.assertEqual(set(parts.REGISTRY), {c["part"] for c in found if c["kind"] == "platform"})
            row, = [c for c in found if c.get("part") == "future-csi"]
            self.assertEqual("1.9.3", row["version"])
            with mock.patch.dict(runner.OBSERVERS, {"future": mock.Mock()}), \
                 mock.patch.dict(runner.WORKLOAD_CHECKS, {"volumes": ("longhorn", "future-csi")}):
                self.assertEqual("HS_FUTURE_VERSION=1.9.3", runner.pin("future-csi=" + row["version"]))
            self.assertEqual("platform_addons", parts.section("future-csi"))

    def test_the_newest_versions_the_list_does_not_name(self):
        document = json.loads((ROOT / "data" / "validated-versions.json").read_text())
        found = CANDIDATES.find(limit=20, fetch=fetch, document=document)
        kernels = [c["kernel"] for c in found if "kernel" in c]
        self.assertEqual(["linux-image-7.0.0-44-generic=7.0.0-44.44"], kernels, "7.0.0-43 is listed (bad) already")
        platform = {c["part"]: c["version"] for c in found if c["kind"] == "platform"}
        self.assertEqual("v1.37.1+k3s1", platform["k3s"], "no release candidates")
        self.assertEqual("v1.9.3", platform["kubevirt"])
        self.assertEqual("v1.37.1+rke2r1", platform["rke2"])
        self.assertEqual("v4.3.102", platform["multus"], "the offered chart version, not its appVersion")
        all_new = CANDIDATES.find(fetch=fetch, document={"host": {}, "platform": {}})
        self.assertEqual(set(CANDIDATES.PARTS.NAMES), {c["part"] for c in all_new if "part" in c})
        self.assertEqual(len(CANDIDATES.PARTS.REGISTRY) + len(CANDIDATES.HOST_PACKAGES) + 2, len(all_new))
        self.assertEqual(3, len(CANDIDATES.find(limit=3, fetch=fetch, document=document)))
        self.assertEqual({c["host_package"] for c in found if "host_package" in c},
                         {"apparmor=5.0.1-1ubuntu1", "linux-firmware=20261101-1"})


class RecordTests(unittest.TestCase):
    def test_incomplete_results_cannot_change_the_signed_list_source(self):
        candidate = {"kind": "platform", "part": "cdi", "version": "v1.9.3"}
        with tempfile.TemporaryDirectory() as folder:
            data, result = Path(folder, "list.json"), Path(folder, "result.json")
            data.write_text("{}")
            with mock.patch.object(CANDIDATES, "DATA", data):
                for rows, expected in [([], [candidate]), ([{"check": "install", "passed": True}], [candidate]),
                                       ([{"check": "install", "passed": False}], [candidate, {"part": "k3s"}])]:
                    result.write_text(json.dumps({"checks": rows, "candidate": candidate}))
                    with self.assertRaises(ValueError):
                        CANDIDATES.record([result], expected=expected)
                    self.assertEqual("{}", data.read_text())
                result.write_text(json.dumps({"candidate": candidate, "checks": [
                    {"check": "install", "passed": False, "inconclusive": True}]}))
                self.assertIn("no verdict", CANDIDATES.record([result], expected=[candidate])[0])
                self.assertEqual("{}", data.read_text())

    def test_multus_requires_the_deployed_chart_both_times_and_a_working_network(self):
        candidate = {"kind": "platform", "part": "multus", "version": "4.3.214"}
        rows = [{"check": name, "passed": True} for name in (
            "install", "homestead", "volumes", "vm", "console", "node-probe", "cdi-import", "backup-restore")]
        for name in ("unclean-restart", "disk-pressure-restart"):
            rows.append({"check": name, "passed": True, "volumes": {mode: {"verified": True} for mode in ("rwo", "rwx")}})
        proof = {"part": "multus", "observed_version": "4.3.214", "passed": True}
        rows += [dict(proof, check=name) for name in ("platform-version", "platform-version-pressure")]
        environment = {"kernel": "7.0.0-44-generic", "architecture": "x86_64", "os": "Ubuntu 26.04", "sysctls": {}}
        rows.append({"check": "platform-inventory", "passed": True, "test_environment": environment,
                     "installed_with": {"k3s": "v1.37.1+k3s1", "multus": "4.3.214"}})
        rows.append(dict(rows[-1], check="platform-inventory-pressure"))
        rows.append({"check": "platform-network", "passed": True, "part": "multus"})
        with tempfile.TemporaryDirectory() as directory:
            data, result = Path(directory, "versions.json"), Path(directory, "result.json")
            data.write_text("{}")
            def record(checks):
                result.write_text(json.dumps({"candidate": candidate, "checks": checks, "run": "https://example.test/run"}))
                return CANDIDATES.record([result], expected=[candidate], data=data)
            with self.assertRaisesRegex(ValueError, "installed candidate"):
                record([dict(r, observed_version="4.3.2") if r["check"] == "platform-version" else r for r in rows])
            different_kernel = [dict(r, test_environment={**environment, "kernel": "other"})
                                if r["check"] == "platform-inventory-pressure" else r for r in rows]
            self.assertIn("no verdict", record(different_kernel)[0])
            failed = [dict(r, passed=False) if r["check"] == "platform-network" else r for r in different_kernel]
            self.assertIn("no verdict", record(failed)[0])
            self.assertEqual({}, json.loads(data.read_text()))
            with self.assertRaisesRegex(ValueError, "functional network test"):
                record(rows[:-1])
            with self.assertRaisesRegex(ValueError, "original markers"):
                record([dict(r, volumes={}) if r["check"] == "unclean-restart" else r for r in rows])
            self.assertEqual("{}", data.read_text())
            record(rows)
            entry = json.loads(data.read_text())["platform_addons"]["multus"][0]
            self.assertEqual("validated", entry["status"])
            self.assertEqual("v1.37.1+k3s1", entry["installed_with"]["k3s"])
            self.assertEqual(environment, entry["test_environment"])

    def test_platform_failures_are_attributed_only_to_the_candidates_own_checks(self):
        run = "https://github.com/homestead-lab/homestead/actions/runs/12345"
        candidate = {"kind": "platform", "part": "cdi", "version": "v1.9.3"}
        identity = [{"check": name, "part": "cdi", "observed_version": "v1.9.3", "passed": True}
                    for name in ("platform-version", "platform-version-pressure")]
        unrelated = [{"check": "node-probe", "passed": False, "affects": ["nodeprobe"]},
                     {"check": "disk-pressure-restart", "passed": False, "affects": ["longhorn"]}]
        with tempfile.TemporaryDirectory() as folder:
            data, result = Path(folder, "list.json"), Path(folder, "result.json")
            data.write_text("{}")
            def record(success):
                rows = identity + unrelated + [{"check": "cdi-import", "passed": success, "affects": ["cdi"]}]
                result.write_text(json.dumps({"run": run, "passed": False, "checks": rows, "candidate": candidate}))
                CANDIDATES.record([result], expected=[candidate], data=data)
                return json.loads(data.read_text())

            document = record(True)
            entry, = document["platform"]["cdi"]
            self.assertEqual(("untested", True, run), (entry["status"], entry["inconclusive"], entry["evidence"]))
            self.assertIn("disk-pressure-restart", entry["reason"])
            self.assertNotIn("affects", entry)
            self.assertIn(("cdi", "v1.9.3"), [(row.get("part"), row["version"])
                                              for row in CANDIDATES.find(fetch=fetch, document=document)])
            entry, = record(False)["platform"]["cdi"]
            self.assertEqual(("bad", "cdi-import failed", ["cdi"]), (entry["status"], entry["reason"], entry["affects"]))
            self.assertEqual(entry, record(True)["platform"]["cdi"][0])

    def test_macvtap_without_a_working_multus_provider_is_inconclusive(self):
        version = "v0.13.2"
        candidate = {"kind": "platform", "part": "macvtap", "version": version}
        identity = [{"check": name, "part": "macvtap", "passed": True, "observed_version": version}
                    for name in ("platform-version", "platform-version-pressure")]
        with tempfile.TemporaryDirectory() as directory:
            data, result = Path(directory, "versions.json"), Path(directory, "result.json")
            data.write_text("{}")
            def record(rows):
                result.write_text(json.dumps({"candidate": candidate, "checks": identity + rows, "run": "https://example.test/1"}))
                CANDIDATES.record([result], data=data, expected=[candidate])
            blocked = {"check": "platform-network", "part": "macvtap", "passed": False, "inconclusive": True, "blocked_by": "multus"}
            record([blocked, {"check": "platform-network-prerequisite", "part": "multus", "passed": False, "inconclusive": True}])
            entry, = json.loads(data.read_text())["platform_addons"]["macvtap"]
            self.assertEqual("untested", entry["status"])
            self.assertTrue(entry["inconclusive"])
            self.assertIn("blocked by multus", entry["reason"])
            with self.assertRaisesRegex(ValueError, "working multus"):
                record([{"check": "platform-network", "part": "macvtap", "passed": True}])
            # A genuine device failure after the provider passed is attributed to macvtap.
            record([{"check": "platform-network-prerequisite", "part": "multus", "required_by": "macvtap",
                     "observed_version": "v4.3.118", "passed": True},
                    {"check": "platform-network", "part": "macvtap", "passed": False}])
            entry, = json.loads(data.read_text())["platform_addons"]["macvtap"]
            self.assertEqual("bad", entry["status"])

    def test_passed_is_validated_and_failed_is_bad_with_what_it_affects(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        data = Path(folder.name, "list.json")
        data.write_text((ROOT / "data" / "validated-versions.json").read_text())
        good = Path(folder.name, "good.json")
        good.write_text(json.dumps({"run": "https://example.com/run/1", "checks": [{"check": "vm", "passed": True}],
                                    "candidate": {"kind": "host", "key": "ubuntu-26.04-amd64", "title": "kernel 7.0.0-44.44",
                                                  "package": "linux-image-7.0.0-44-generic", "version": "7.0.0-44.44"}}))
        bad = Path(folder.name, "bad.json")
        bad.write_text(json.dumps({"run": "https://example.com/run/2",
                                   "checks": [{"check": name, "part": "kubevirt", "observed_version": "v1.9.3", "passed": True}
                                              for name in ("platform-version", "platform-version-pressure")] +
                                              [{"check": "vm", "passed": False, "affects": ["kubevirt"]}],
                                   "candidate": {"kind": "platform", "part": "kubevirt", "version": "v1.9.3", "title": "kubevirt v1.9.3"}}))
        with mock.patch.object(CANDIDATES, "DATA", data):
            summary = CANDIDATES.record([good, bad], now=1_900_000_000)
        self.assertEqual(["kernel 7.0.0-44.44: validated", "kubevirt v1.9.3: bad"], summary)
        document = json.loads(data.read_text())
        kernel = next(e for e in document["host"]["ubuntu-26.04-amd64"] if e["version"] == "7.0.0-44.44")
        self.assertEqual(("validated", "https://example.com/run/1"), (kernel["status"], kernel["evidence"]))
        self.assertEqual(["gpu-passthrough", "real-disks"], kernel["not_covered"])
        broken = document["platform"]["kubevirt"][-1]
        self.assertEqual(("bad", ["kubevirt"], "vm failed"), (broken["status"], broken["affects"], broken["reason"]))
        self.assertEqual("2030-03-17T17:46:40Z", document["generated"])


if __name__ == "__main__":
    unittest.main()
