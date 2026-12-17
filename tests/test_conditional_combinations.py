"""No automatic upgrade from a failed run. Only one signed, reviewed destination."""
import copy
import datetime
import unittest
from unittest.mock import patch

from test_combination_provenance import Github, KEY, provenance, signed
from test_rolling_kernel import PACKAGES, proof
from test_tested_combinations import FIXTURE, REVISION, RUN, ci
import homestead_conditional as policy


def outcome():
    path = ci.proof_trial(FIXTURE, "k3s-ha3", PACKAGES)
    trial = ci.install_plan({}, path["target"], path["kernel"]["to_version"])
    result = proof(path, "fresh")
    result.update(trial=trial, attempt=1)
    checks = result["guests"]["pressure"]["checks"]
    readers = {k:dict(reader=f"pressure-{k}-reader", verified=True, detail="original marker matched")
               for k in ("rwo", "rwx")}
    checks[0].update(passed=False, seconds=810, before_restart=readers, volumes=copy.deepcopy(readers),
                     detail="readers to verify their original volume markers did not happen within 10 minutes")
    checks[0]["volumes"]["rwx"].update(verified=False, detail="container not found")
    checks.append(dict(check="pressure-relief", passed=True, restored_free_space_floor="25",
                       elapsed_seconds=129, volumes=readers))
    return result


class Evidence(unittest.TestCase):
    def setUp(self):
        self.result = outcome()
        self.trial = self.result["trial"]
        self.row = ci.conditional_record(self.result, self.trial, RUN, REVISION)
        self.before = signed({"generated":"2020-01-01T00:00:00Z"})
        self.after = ci.append_conditional(self.before, self.row)
        api = Github(self.trial, "2026-12-13")
        api.run["conclusion"] = "failure"
        api.add(20, "combination-diagnostics-1-fresh", "combination-receipt.json", self.result)
        self.api = api

    def verify(self, result):
        provenance.check_publication(self.before, result, key=KEY, rehearsals=provenance.Rehearsals(self.api.get))

    def test_signed_separately_and_no_install_offer(self):
        self.verify(self.after)
        self.assertFalse(ci.combinations.rows(self.after))
        self.assertIsNone(ci.combinations.installed_record(self.after, self.row))
        self.assertFalse(ci.combinations.latest_install(self.after, self.row["parts"], self.row["host"],
                         self.row["topology"], self.row["homestead"], kernel_package_version=self.row["kernel_package_version"]))
        with self.assertRaises(ValueError):
            ci.validate_receipt(self.result, self.trial, "fresh", RUN, REVISION)
        self.assertEqual([self.row], ci.combinations.rows(policy.scoped(self.after, self.row["id"])))
        with self.assertRaises(ValueError):
            ci.append_conditional(self.after, self.row)
        with self.assertRaises(ValueError):
            self.verify(dict(self.after, conditional_combinations=[dict(self.row, recovery_seconds=1)]))
        self.api.run["head_branch"] = "untrusted"
        with self.assertRaises(ValueError):
            self.verify(self.after)

    def test_cannot_erase_failure_or_reuse_its_run_as_a_pass(self):
        self.before = signed(self.after)
        newer = dict(self.after, generated="2099-01-01T00:00:00Z")
        with self.assertRaises(ValueError):
            self.verify(dict(newer, conditional_combinations=[]))
        with self.assertRaises(ValueError):
            self.verify(dict(newer, conditional_combinations=[dict(self.row, recovery_seconds=1)]))
        self.verify(dict(newer, conditional_combinations=[dict(self.row, withdrawn=True)]))
        with self.assertRaises(ValueError):
            provenance.Rehearsals(self.api.get).load(RUN)

    def test_no_action_until_all_disks_and_the_running_kernel_match(self):
        data = inventory()
        live = copy.deepcopy(self.row)
        live["parts"]["cdi"] = "v1.66.0"
        def offer():
            result, = policy.offers(self.after, live, {}, data.__getitem__,
                                    lambda *_: {"steps":[{"part":"cdi"}]}, lambda _: "")
            return result
        self.assertEqual(3, offer()["disk_count"])
        data[policy.LH+"nodes"]["items"][1]["status"]["diskStatus"]["data"]["storageAvailable"] = 0
        self.assertNotIn("disk_count", offer())
        self.assertIn("more free space", offer()["reason"])
        live["kernel_package_version"] += ".1"
        self.assertIn("kernel package", offer()["reason"])

    def test_reject_partial_or_different_failures(self):
        for change in (lambda r: r.update(build="checkout"), lambda r:r.update(control="pressure"),
                       lambda r:r["guests"]["smoke"]["checks"][0].update(passed=False),
                       lambda r:r["guests"]["pressure"].update(pressure_nodes=[]),
                       lambda r:r["guests"]["pressure"]["checks"][0].update(seconds=599),
                       lambda r:r["guests"]["pressure"]["checks"][0]["volumes"]["rwx"].update(detail="marker contents differ"),
                       lambda r:r["guests"]["pressure"]["checks"][1].update(restored_free_space_floor="99"),
                       lambda r:r["guests"]["pressure"]["checks"][1]["volumes"]["rwo"].update(verified=False)):
            broken = copy.deepcopy(self.result)
            change(broken)
            with self.assertRaises(ValueError):
                ci.conditional_record(broken, self.trial, RUN, REVISION)


class Compatibility(unittest.TestCase):
    def setUp(self):
        result = outcome()
        result["run"] = RUN + "1"
        self.row = ci.conditional_record(result, result["trial"], RUN + "1", REVISION)
        self.before = signed({"generated": "2020-01-01T00:00:00Z", "conditional_combinations": [self.row]})
        with patch.object(ci.candidates, "host_packages", return_value=PACKAGES):
            self.plan = ci.scheduled_trial(self.before, "auto", datetime.date(2026, 12, 15), "", "auto")
        self.proof = proof(self.plan, "upgrade")
        self.proof.update(attempt=1)
        self.proof["guests"].pop("pressure")
        for step in self.proof["guests"]["smoke"]["kernel_roll"]:
            step["homestead_pod"] = "pod/homestead-example"
        self.date = "2026-12-13"
        self.api = Github(result["trial"], self.date)
        self.api.plan["trial"] = self.plan
        self.api.add(20, "combination-diagnostics-1-upgrade", "combination-receipt.json", self.proof)

    def verify(self, before, after):
        provenance.check_publication(before, after, key=KEY, rehearsals=provenance.Rehearsals(self.api.get))

    def proposal(self):
        evidence = ci.rolling_evidence(self.row, self.proof, self.plan, RUN, REVISION, self.date)
        return ci.append_warning(self.before, evidence)

    def test_only_paired_signed_results_count_and_never_approve_unattended_or_kernel_changes(self):
        self.assertEqual(self.row["id"], self.plan["warning_id"])
        self.assertFalse(list(policy.validated(self.before)))
        after = self.proposal()
        self.verify(self.before, after)
        self.assertEqual([self.row], ci.combinations.check_conditional(after))
        self.assertFalse(ci.combinations.rows(after))
        self.assertIsNone(ci.warning_trial(after, 0))
        validated, = policy.validated(after)
        self.assertTrue(ci.combinations.matches_installed(after, validated, dict(self.row, homestead="2.9.1-dev.27")))
        self.assertFalse(ci.combinations.matches_installed(after, validated, dict(self.row, kernel_package_version="9.9")))
        self.assertEqual(RUN, validated["rolling_run"])
        self.assertEqual([validated], ci.combinations.rows(policy.scoped(after, self.row["id"])))
        self.assertEqual([], list(policy.validated(dict(after, conditional_combinations=[dict(self.row, withdrawn=True)]))))
        with self.assertRaises(ValueError):
            self.verify(signed(after), dict(after, generated="2099-01-01T00:00:00Z", validated_with_storage_warning=[]))
        self.api.run["head_branch"] = "feature"
        with self.assertRaises(ValueError):
            self.verify(self.before, after)

    def test_storage_offer_requires_independent_proof_and_an_exact_supported_destination(self):
        import homestead_components as components
        document = self.proposal()
        observed = dict(self.row, parts=dict(self.row["parts"], longhorn="v1.12.2"))
        versions = ["v1.13.0"]
        def check(doc=document, source=observed, releases=versions, how="helmchart"):
            row = {"how": how, "held": []}
            return policy.review_longhorn(doc, source, releases, components.next_step, inventory().__getitem__, row)[0]
        self.assertEqual(check(), versions[0])
        self.assertIsNone(check(self.before))
        self.assertIsNone(check(releases=[]))
        self.assertIsNone(check(how="manual"))
        self.assertIsNone(check(dict(document, conditional_combinations=[dict(self.row, withdrawn=True)])))
        self.assertIsNone(check(dict(document, platform={"longhorn":[{"status":"bad","version":versions[0]}]})))
        self.assertIsNone(ci.combinations.transition(document, observed, "longhorn", versions[0]))
        for change in (dict(parts=dict(observed["parts"], cdi="v1.67.0")),
                       dict(parts=dict(observed["parts"], longhorn="v1.11.2")),
                       dict(topology="single-node"), dict(kernel_package_version="1.2.3")):
            self.assertIsNone(check(source=dict(observed, **change)))

    def test_longhorn_review_rechecks_storage_and_requires_confirmation_before_dispatch(self):
        import homestead_components as components
        import homestead_lhv2_upgrade as v2
        from test_components import Cluster, LH_VERSION_SETTING, helmchart
        env = Cluster(self, {"distribution":"k3s","longhorn":True}, dict(LH_VERSION_SETTING, value="v1.12.2"),
                      helmchart("longhorn"))
        observed = dict(self.row, parts=dict(self.row["parts"], longhorn="v1.12.2"))
        data, document = inventory(), self.proposal()
        get = components.kget
        self.enterContext(patch.object(components, "kget", lambda path, *a, **kw: data[path] if path in data else get(path,*a,**kw)))
        self.enterContext(patch.object(components.VALIDATED, "settings", return_value={"platform":"validated"}))
        self.enterContext(patch.object(components.VALIDATED, "combination_catalog", return_value=document))
        self.enterContext(patch.object(components.LIVE_COMBINATION, "current", return_value=observed))
        self.enterContext(patch.object(components, "releases", side_effect=lambda key, **kw: ([self.row["parts"][key]], "")))
        guard = self.enterContext(patch.object(v2, "require_upgrade"))
        def storage():
            return next(r for r in components.report()["components"] if r["id"] == "longhorn")
        offer = storage()["tested_upgrade"]
        self.assertEqual(offer["disk_count"], 3)
        review = dict(source_id=offer["source_id"], target_id=offer["combination"], storage_review=offer["storage_review"],
                      accept_storage_warning=True, v2_mode="live", confirm_backup=True)
        def apply(options):
            components.upgrade("longhorn", "v1.13.0", options)
        for key in review:
            with self.subTest(key=key), self.assertRaises(ValueError):
                apply({k:v for k,v in review.items() if k != key})
        disk = data[policy.LH + "nodes"]["items"][-1]["status"]["diskStatus"]["data"]
        with patch.dict(disk, diskUUID="replacement"), self.assertRaises(ValueError):
            apply(review)
        with patch.dict(disk, storageAvailable=policy.GIB):
            self.assertFalse(storage()["next"])
            with self.assertRaises(ValueError):
                apply(review)
        with patch.dict(observed, kernel_package_version="1.2.3"), self.assertRaises(ValueError):
            apply(review)
        with patch.dict(document, validated_with_storage_warning=[]), self.assertRaises(ValueError):
            apply(review)
        self.assertFalse(env.helm_calls)
        disk["storageAvailable"] += policy.GIB
        apply(review)
        guard.assert_called_with("v1.13.0", "live")
        self.assertEqual(env.helm_calls, [{"namespace":"longhorn-system", "name":"longhorn", "version":"1.13.0"}])

    def test_ordinary_failures_missing_app_and_mismatched_evidence_never_qualify(self):
        after = self.proposal()
        for edit in (lambda r: r.update(control="ordinary"), lambda r: r.update(build="checkout"),
                     lambda r: r.update(attempt=2), lambda r: r["guests"]["smoke"]["kernel_roll"].pop(),
                     lambda r: r["guests"]["smoke"]["kernel_roll"][1].pop("homestead_pod"),
                     lambda r: r["guests"]["smoke"]["checks"][0].update(passed=False)):
            altered = copy.deepcopy(self.proof)
            edit(altered)
            self.api.entries[20] = ("combination-receipt.json", altered)
            with self.assertRaises(ValueError):
                self.verify(self.before, after)
        for wrong in (dict(self.row, kernel_package_version="9.9"), dict(self.row, parts=self.row["parts"] | {"cdi":"v1.0.0"})):
            with self.assertRaises(ValueError):
                ci.rolling_evidence(wrong, self.proof, self.plan, RUN, REVISION, self.date)

    def test_same_versions_on_one_host_keep_their_real_origin_and_need_an_independent_review(self):
        self.assertFalse(list(policy.shared_platforms(self.before)))
        after = self.proposal()
        row, = policy.shared_platforms(after)
        self.assertEqual(("single-node", ci.combinations.HA, self.row["id"]),
                         (row["topology"], row["tested_topology"], row["evidence_id"]))
        self.assertNotEqual(row["id"], self.row["id"])
        self.assertFalse(row["kernel_upgrades_from"])
        self.assertFalse(ci.combinations.installed_record(after, row))
        self.assertIs(after, policy.scoped(after, row["id"], ci.combinations.HA))
        self.assertIs(after, policy.scoped(after, self.row["id"], "single-node"))
        scoped = policy.scoped(after, row["id"], "single-node")
        self.assertEqual(row, ci.combinations.installed_record(scoped, row))
        self.assertFalse(ci.combinations.installed_record(scoped, dict(row, kernel_package_version="10.0")))
        self.assertFalse(list(policy.shared_platforms(dict(after, conditional_combinations=[dict(self.row, withdrawn=True)]))))
        self.assertFalse(list(policy.shared_platforms(dict(after, static_combinations=[dict(row, withdrawn=True)]))))
        self.assertFalse(list(policy.shared_platforms(dict(after, static_combinations=[row]))))


def inventory():
    hosts, storage = [], []
    for name in ("one","two","three"):
        meta = dict(name=name)
        hosts.append(dict(metadata=meta,status=dict(conditions=[dict(type="Ready",status="True"),dict(type="DiskPressure",status="False")])))
        config = dict(allowScheduling=True,storageReserved=0)
        disk = dict(diskUUID=name,storageMaximum=100*policy.GIB,storageAvailable=35*policy.GIB,
                    conditions=[dict(type="Ready",status="True"),dict(type="Schedulable",status="True")])
        storage.append(dict(metadata=meta,spec=dict(allowScheduling=True,disks={"data":config}),status=dict(diskStatus={"data":disk})))
    return {"/api/v1/nodes":dict(items=hosts),policy.LH+"nodes":dict(items=storage),
            policy.LH+"settings/storage-minimal-available-percentage":dict(value="25")}


class Headroom(unittest.TestCase):
    def test_only_measured_shortfall_or_real_pressure_is_a_local_warning(self):
        data = inventory()
        def check():
            return policy.disk_check(data.__getitem__, ci.combinations.HA)
        self.assertEqual({"state":"ready", "count":3}, check())
        disk = data[policy.LH+"nodes"]["items"][1]["status"]["diskStatus"]["data"]
        disk["conditions"][1]["status"] = "False"
        self.assertEqual("unknown", check()["state"])
        disk["storageAvailable"] = 29 * policy.GIB
        self.assertEqual("low", check()["state"])
        self.assertIn("two / data needs 6 GiB", check()["reason"])
        disk["storageAvailable"] = None
        self.assertEqual("unknown", check()["state"])
        data["/api/v1/nodes"]["items"][0]["status"]["conditions"][1]["status"] = "True"
        self.assertEqual("low", check()["state"])

    def test_all_disks_including_unrelated_host_and_unknown_readings_block(self):
        data = inventory()
        baseline = policy.headroom(data.__getitem__)
        self.assertEqual(3,len(baseline))
        for changes in ({"storageAvailable":35*policy.GIB-1},{"storageAvailable":None},{"storageMaximum":0},
                        {"diskUUID":"new"},{"conditions":[]},{"storageAvailable":True},
                        {"storageMaximum":1000*policy.GIB,"storageAvailable":299*policy.GIB}):
            changed = copy.deepcopy(data)
            changed[policy.LH+"nodes"]["items"][-1]["status"]["diskStatus"]["data"].update(changes)
            with self.assertRaises(ValueError):
                policy.headroom(changed.__getitem__,baseline)
        data[policy.LH+"nodes"]["items"].pop()
        with self.assertRaises(ValueError):
            policy.headroom(data.__getitem__)

    def test_capacity_over_reserve_and_large_disks(self):
        data = inventory()
        first = data[policy.LH+"nodes"]["items"][0]
        first["spec"]["disks"]["data"]["storageReserved"] = 40*policy.GIB
        with self.assertRaisesRegex(ValueError, "15 GiB"):
            policy.headroom(data.__getitem__)
        first["status"]["diskStatus"]["data"]["storageAvailable"] = 51*policy.GIB
        baseline = policy.headroom(data.__getitem__)
        first["status"]["diskStatus"]["data"]["storageAvailable"] += policy.GIB
        self.assertTrue(policy.headroom(data.__getitem__,baseline))
        data["/api/v1/nodes"]["items"][0]["status"]["conditions"][1]["status"]="Unknown"
        with self.assertRaises(ValueError):
            policy.headroom(data.__getitem__)
